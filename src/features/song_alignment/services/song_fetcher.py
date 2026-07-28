from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.media.ffmpeg import get_ffprobe_exe
from core.paths import OUTPUT_ROOT
from .myhkw_open_api import (
    SEARCH_API_URL,
    OpenMusicApiError,
    OpenMusicConfig,
    fetch_lrc_text,
    load_api_key,
    resolve_audio_url,
    search_songs,
)


BASE_URL = "https://myhkw.cn/"
SEARCH_PAGE_URL = BASE_URL
SONG_DOWNLOAD_ROOT = OUTPUT_ROOT / "song_downloads"
MYHKW_API_KEY_FILE = Path(__file__).resolve().parents[3] / "service_data" / "myhkw_open_api_key.txt"
SOURCE_LABELS = {
    "netease": "网易云音乐",
    "qq": "QQ音乐",
    "kugou": "酷狗音乐",
    "kuwo": "酷我音乐",
}
SOURCE_API_TYPES = {
    "netease": "wy",
    "qq": "qq",
    "kugou": "kg",
    "kuwo": "kw",
}
SOURCE_ORDER = tuple(SOURCE_LABELS)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
)
VARIANT_WORDS = ("live", "dj", "remix", "cover", "伴奏", "纯音乐", "翻唱", "童声版")
INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
LRC_TIMESTAMP_TEXT_RE = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]")
LRC_METADATA_RE = re.compile(r"^\[(?:ar|al|ti|au|by|offset|re|ve):", re.IGNORECASE)
LRC_FAILURE_MESSAGES = frozenset({
    "获取失败",
    "歌词获取失败",
    "获取歌词失败",
    "暂无歌词",
    "暂无该歌词",
    "无歌词",
})
LRC_VALID_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):([0-5]?\d)(?:[.:](\d{1,3}))?\]")

MAX_AUDIO_BYTES = 100 * 1024 * 1024
MAX_LRC_BYTES = 2 * 1024 * 1024
MAX_SEARCH_PAGE_BYTES = 2 * 1024 * 1024
MAX_SEARCH_RESPONSE_BYTES = 5 * 1024 * 1024
MIN_AUDIO_BYTES = 1024
UPSTREAM_WARNING_MEDIA_PATHS = frozenset({
    "/api/tts",
    "/player/err.mp3",
})

OpenUrl = Callable[..., object]
_DOWNLOAD_LOCKS_GUARD = threading.Lock()
_DOWNLOAD_LOCKS: dict[str, threading.Lock] = {}


class _CrossOriginSafeRedirectHandler(HTTPRedirectHandler):
    """Prevent session credentials from following media redirects to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        old_url = urlparse(req.full_url)
        new_url = urlparse(urljoin(req.full_url, newurl))
        old_origin = (
            old_url.scheme.casefold(),
            str(old_url.hostname or "").casefold(),
            old_url.port,
        )
        new_origin = (
            new_url.scheme.casefold(),
            str(new_url.hostname or "").casefold(),
            new_url.port,
        )
        if old_origin != new_origin:
            for header_name in (
                "Authorization",
                "Cookie",
                "Cookie2",
                "Proxy-Authorization",
            ):
                redirected.remove_header(header_name)
        return redirected


_DEFAULT_URL_OPENER = build_opener(_CrossOriginSafeRedirectHandler()).open



class SongFetchError(RuntimeError):
    """A user-facing remote song search or download error."""


class SongRemoteError(SongFetchError):
    """A retryable failure while talking to the remote song service."""


class SongMediaResponseError(SongRemoteError):
    """A media URL returned a non-media response and may be safely replaced."""

    def __init__(self, message: str, *, kind: str, content_type: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.content_type = content_type


@dataclass(frozen=True)
class SongCandidate:
    source: str
    song_id: str
    name: str
    artist: str
    audio_url: str
    lrc_url: str
    link: str = ""
    album: str = ""
    session_cookie: str = field(default="", repr=False, compare=False)

    @classmethod
    def from_api(
        cls,
        source: str,
        item: object,
        *,
        player_id: str = "",
        session_cookie: str = "",
        canonical_audio_url: str = "",
    ) -> "SongCandidate | None":
        if not isinstance(item, dict):
            return None
        song_id = str(item.get("id") or item.get("song_id") or "").strip()
        name = str(item.get("name") or item.get("songname") or "").strip()
        artist = str(item.get("artist") or item.get("artist_name") or "").strip()
        expected_api_type = SOURCE_API_TYPES.get(source, "")
        api_type = str(item.get("type") or expected_api_type).strip()
        if expected_api_type and api_type != expected_api_type:
            return None
        audio_url = _safe_remote_url(canonical_audio_url)
        if not audio_url:
            audio_url = _safe_remote_url(str(item.get("url") or "").strip())
        lrc_url = _safe_remote_url(str(item.get("lrc") or "").strip())
        if not (song_id and name and artist):
            return None
        return cls(
            source=source,
            song_id=song_id,
            name=name,
            artist=artist,
            audio_url=audio_url,
            lrc_url=lrc_url,
            link=str(item.get("link") or ""),
            album=str(item.get("album") or "").strip(),
            session_cookie=session_cookie,
        )

    def to_public_dict(self, *, score: float | None = None) -> dict:
        item = {
            "source": self.source,
            "source_label": SOURCE_LABELS.get(self.source, self.source),
            "song_id": self.song_id,
            "name": self.name,
            "artist": self.artist,
            "link": self.link,
        }
        if score is not None:
            item["score"] = round(float(score), 3)
        return item


@dataclass(frozen=True)
class DownloadedSong:
    candidate: SongCandidate
    mp3_path: Path
    lrc_path: Path
    mp3_size: int
    lrc_size: int
    reused: bool = False
    attempts: int = 1


def _safe_remote_url(value: str) -> str:
    if not value:
        return ""
    absolute = urljoin(BASE_URL, value)
    parsed = urlparse(absolute)
    return absolute if parsed.scheme in {"http", "https"} and parsed.netloc else ""


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return "".join(ch for ch in value if ch.isalnum())


def safe_filename(value: str, fallback: str = "song") -> str:
    value = unicodedata.normalize("NFKC", value).strip()
    value = INVALID_FILENAME_RE.sub("_", value)
    value = re.sub(r"\s+", " ", value).rstrip(". ")
    reserved_names = {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
    if value.upper() in reserved_names:
        value = f"_{value}"
    return (value or fallback)[:180].rstrip(". ")


def request_headers(
    cookie: str | None = None,
    *,
    json_response: bool = False,
    referer: str = SEARCH_PAGE_URL,
) -> dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": referer,
        "Accept": "application/json" if json_response else "*/*",
    }
    if json_response:
        headers["X-Requested-With"] = "XMLHttpRequest"
    if cookie:
        headers["Cookie"] = cookie
    return headers


def _get_opener(opener: OpenUrl | None) -> OpenUrl:
    return opener or _DEFAULT_URL_OPENER


def normalize_timeout(timeout: float) -> float:
    try:
        value = float(timeout)
    except Exception:
        value = 30.0
    return min(120.0, max(3.0, value))


def _open_music_config() -> OpenMusicConfig:
    try:
        return OpenMusicConfig(api_key=load_api_key(MYHKW_API_KEY_FILE))
    except OpenMusicApiError as exc:
        raise SongFetchError(str(exc)) from exc


def _raise_open_music_error(exc: OpenMusicApiError) -> None:
    if exc.retryable:
        raise SongRemoteError(str(exc)) from exc
    raise SongFetchError(str(exc)) from exc


def search_source(
    query: str,
    source: str,
    timeout: float = 30.0,
    cookie: str | None = None,
    *,
    opener: OpenUrl | None = None,
) -> list[SongCandidate]:
    clean_query = str(query or "").strip()
    if not clean_query:
        raise SongFetchError("请输入歌曲名")
    if source not in SOURCE_LABELS:
        raise SongFetchError(f"不支持的音乐源: {source}")

    try:
        paid_songs = search_songs(
            clean_query,
            SOURCE_API_TYPES[source],
            _open_music_config(),
            timeout=timeout,
            limit=50,
            opener=_get_opener(opener),
        )
    except OpenMusicApiError as exc:
        try:
            _raise_open_music_error(exc)
        except SongFetchError as mapped:
            raise type(mapped)(f"{SOURCE_LABELS[source]}：{mapped}") from exc

    return [
        SongCandidate(
            source=source,
            song_id=item.song_id,
            name=item.name,
            artist=item.artist,
            audio_url="",
            lrc_url="",
            album=item.album,
        )
        for item in paid_songs
    ]


def song_score(song: SongCandidate, query: str, artist: str | None) -> float:
    query_norm = normalize(query)
    name_norm = normalize(song.name)
    artist_norm = normalize(song.artist)
    combined_norm = name_norm + artist_norm
    score = 0.0

    if name_norm == query_norm:
        score += 120
    elif query_norm and query_norm in name_norm:
        score += 80
    elif name_norm and name_norm in query_norm:
        score += 65
    score += 35 * SequenceMatcher(None, query_norm, name_norm).ratio()

    if combined_norm == query_norm:
        score += 130
    elif query_norm and query_norm in combined_norm:
        score += 75
    score += 25 * SequenceMatcher(None, query_norm, combined_norm).ratio()

    if artist:
        wanted_artist = normalize(artist)
        if artist_norm == wanted_artist:
            score += 120
        elif wanted_artist and (wanted_artist in artist_norm or artist_norm in wanted_artist):
            score += 75
        else:
            score += 25 * SequenceMatcher(None, wanted_artist, artist_norm).ratio()

    query_text = unicodedata.normalize("NFKC", query).casefold()
    name_text = unicodedata.normalize("NFKC", song.name).casefold()
    if any(word in name_text and word not in query_text for word in VARIANT_WORDS):
        score -= 40

    score -= SOURCE_ORDER.index(song.source) * 0.01
    return score


def ranked_songs(
    songs: Iterable[SongCandidate],
    query: str,
    artist: str | None,
) -> list[SongCandidate]:
    return sorted(songs, key=lambda song: song_score(song, query, artist), reverse=True)


def search_all(
    query: str,
    source: str = "auto",
    timeout: float = 30.0,
    cookie: str | None = None,
    *,
    opener: OpenUrl | None = None,
) -> tuple[list[SongCandidate], list[str]]:
    if not str(query or "").strip():
        raise SongFetchError("请输入歌曲名")
    if source != "auto" and source not in SOURCE_LABELS:
        raise SongFetchError(f"不支持的音乐源: {source}")
    sources: Sequence[str] = SOURCE_ORDER if source == "auto" else (source,)
    songs: list[SongCandidate] = []
    errors: list[str] = []
    if len(sources) == 1:
        current_source = sources[0]
        try:
            songs.extend(
                search_source(
                    query,
                    current_source,
                    timeout,
                    cookie,
                    opener=opener,
                )
            )
        except SongFetchError as exc:
            errors.append(str(exc))
        return songs, errors

    # Submit every configured provider together, then consume futures in
    # SOURCE_ORDER so response ranking and error reporting remain deterministic.
    with ThreadPoolExecutor(max_workers=len(sources), thread_name_prefix="song-search") as executor:
        futures = [
            executor.submit(
                search_source,
                query,
                current_source,
                timeout,
                cookie,
                opener=opener,
            )
            for current_source in sources
        ]
        for future in futures:
            try:
                songs.extend(future.result())
            except SongFetchError as exc:
                errors.append(str(exc))
    return songs, errors


def resolve_candidate(
    *,
    query: str,
    artist: str | None,
    source: str,
    song_id: str,
    timeout: float = 30.0,
    cookie: str | None = None,
    opener: OpenUrl | None = None,
) -> SongCandidate:
    expected_artist = str(artist or "").strip()
    if not expected_artist:
        raise SongFetchError("必须同时确认歌名和歌手，请重新搜索并选择准确版本")
    candidates = search_source(query, source, timeout, cookie, opener=opener)
    for candidate in candidates:
        if candidate.song_id != str(song_id):
            continue
        title_matches = normalize(candidate.name) == normalize(query)
        artist_matches = normalize(candidate.artist) == normalize(expected_artist)
        if not title_matches or not artist_matches:
            raise SongFetchError("候选歌曲与当前歌名或歌手不匹配，请重新搜索后再试")
        return candidate
    raise SongFetchError("候选歌曲已经失效，请重新搜索后再试")


def _looks_like_audio_prefix(prefix: bytes) -> bool:
    if prefix.startswith((b"ID3", b"fLaC", b"OggS")):
        return True
    if len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"WAVE":
        return True
    if len(prefix) >= 8 and prefix[4:8] == b"ftyp":
        return True
    scan_limit = min(max(0, len(prefix) - 1), 32)
    return any(
        prefix[index] == 0xFF and prefix[index + 1] & 0xE0 == 0xE0
        for index in range(scan_limit)
    )


def _decode_response_prefix(prefix: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return prefix.decode(encoding)
        except UnicodeDecodeError:
            continue
    return prefix.decode("utf-8", errors="replace")


def _looks_like_error_page(prefix: bytes, content_type: str, kind: str) -> bool:
    if kind == "MP3" and _looks_like_audio_prefix(prefix):
        return False
    stripped = prefix.lstrip().lower()
    if (
        stripped.startswith(b"<!doctype html")
        or stripped.startswith(b"<html")
        or stripped.startswith(b"{")
        or stripped.startswith(b"[") and "application/json" in content_type
    ):
        return True
    message = _decode_response_prefix(prefix).strip()
    if normalize(message) in {normalize(value) for value in LRC_FAILURE_MESSAGES}:
        return True
    return kind == "MP3" and (
        content_type.startswith("text/") or "application/json" in content_type
    )


def _response_content_type(response: object) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    get_content_type = getattr(headers, "get_content_type", None)
    if callable(get_content_type):
        return str(get_content_type()).casefold()
    try:
        return str(headers.get("Content-Type") or "").split(";", 1)[0].casefold()
    except Exception:
        return ""


def _response_final_url(response: object) -> str:
    geturl = getattr(response, "geturl", None)
    if not callable(geturl):
        return ""
    try:
        return str(geturl() or "").strip()
    except (AttributeError, TypeError, ValueError):
        return ""


def _looks_like_upstream_warning_media_url(value: str) -> bool:
    try:
        parsed = urlparse(str(value or "").strip())
    except (TypeError, ValueError):
        return False
    host = str(parsed.hostname or "").rstrip(".").casefold()
    if host != "myhkw.cn" and not host.endswith(".myhkw.cn"):
        return False
    path = unquote(parsed.path or "/").rstrip("/").casefold() or "/"
    return path in UPSTREAM_WARNING_MEDIA_PATHS or path.startswith("/api/tts/")


def _response_content_length(response: object) -> int | None:
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        raw_value = headers.get("Content-Length")
        value = int(raw_value)
    except (AttributeError, TypeError, ValueError):
        return None
    return value if value >= 0 else None


def validate_audio_file(
    path: str | Path,
    *,
    probe_runner: Callable[..., object] | None = None,
) -> None:
    """Require ffprobe to find a real audio stream in a downloaded file."""

    audio_path = Path(path)
    if not audio_path.is_file():
        raise SongFetchError("MP3 临时文件不存在，无法校验音轨")
    try:
        ffprobe_exe = get_ffprobe_exe()
    except (ImportError, OSError, RuntimeError) as exc:
        raise SongFetchError(f"无法定位 ffprobe：{exc}") from exc
    command = [
        ffprobe_exe,
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_type",
        "-of",
        "json",
        str(audio_path),
    ]
    runner = probe_runner or subprocess.run
    try:
        result = runner(command, capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise SongFetchError("缺少 ffprobe，无法校验下载歌曲的真实音轨") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise SongFetchError(f"ffprobe 音轨校验无法执行：{exc}") from exc

    try:
        returncode = int(getattr(result, "returncode", 1))
    except (TypeError, ValueError) as exc:
        raise SongFetchError("ffprobe 返回了无效的执行状态") from exc
    if returncode != 0:
        raise SongMediaResponseError(
            "MP3 地址没有返回可解析的音频文件",
            kind="MP3",
        )
    raw_stdout = getattr(result, "stdout", b"")
    stdout = (
        raw_stdout.decode("utf-8", errors="replace")
        if isinstance(raw_stdout, bytes)
        else str(raw_stdout or "")
    )
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise SongFetchError("MP3 音轨校验返回了无法识别的结果") from exc
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        raise SongFetchError("ffprobe 音轨校验结果缺少 streams 列表")
    if not any(
        isinstance(stream, dict) and stream.get("codec_type") == "audio"
        for stream in streams
    ):
        raise SongMediaResponseError("MP3 文件中没有有效音轨", kind="MP3")


def validate_lrc_bytes(data: bytes, content_type: str = "") -> str:
    """Validate that an LRC response contains lyrics instead of a provider placeholder."""

    try:
        text = decode_lrc_bytes(data)
        lyrics = extract_plain_lyrics(text)
        timed_lyrics: list[str] = []
        for raw_line in text.replace("\ufeff", "").splitlines():
            if not LRC_VALID_TIMESTAMP_RE.search(raw_line):
                continue
            body = LRC_TIMESTAMP_TEXT_RE.sub("", raw_line).strip()
            if body and not body.startswith(("<", "{", "[")):
                timed_lyrics.append(body)
        if not timed_lyrics:
            raise SongFetchError("LRC 中没有带有效时间标签的歌词正文")

    except SongFetchError as exc:
        raise SongMediaResponseError(
            "LRC 地址没有返回可用的歌词内容",
            kind="LRC",
            content_type=content_type,
        ) from exc
    if normalize(lyrics) in {normalize(message) for message in LRC_FAILURE_MESSAGES}:
        raise SongMediaResponseError(
            f"LRC 地址返回了错误内容（{lyrics.strip()}）",
            kind="LRC",
            content_type=content_type,
        )
    return text


def _last_lrc_timestamp_seconds(data: bytes) -> float:
    text = validate_lrc_bytes(data)
    latest = 0.0
    for match in LRC_VALID_TIMESTAMP_RE.finditer(text):
        minute = int(match.group(1))
        second = int(match.group(2))
        fraction_text = match.group(3) or ""
        fraction = int(fraction_text) / (10 ** len(fraction_text)) if fraction_text else 0.0
        latest = max(latest, minute * 60 + second + fraction)
    return latest


def _audio_duration_seconds(
    path: str | Path,
    *,
    probe_runner: Callable[..., object] | None = None,
) -> float:
    try:
        ffprobe_exe = get_ffprobe_exe()
    except (ImportError, OSError, RuntimeError) as exc:
        raise SongFetchError(f"无法定位 ffprobe：{exc}") from exc
    runner = probe_runner or subprocess.run
    try:
        result = runner(
            [
                ffprobe_exe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(Path(path)),
            ],
            capture_output=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SongFetchError("缺少 ffprobe，无法确认歌曲是否为完整版本") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise SongFetchError("ffprobe 无法确认歌曲是否为完整版本") from exc
    if int(getattr(result, "returncode", 1)) != 0:
        raise SongFetchError("下载的歌曲不是可解析的音频文件")
    raw_stdout = getattr(result, "stdout", b"")
    stdout = (
        raw_stdout.decode("utf-8", errors="replace")
        if isinstance(raw_stdout, bytes)
        else str(raw_stdout or "")
    )
    try:
        duration = float(json.loads(stdout)["format"]["duration"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise SongFetchError("ffprobe 没有返回有效的歌曲时长") from exc
    if duration <= 0:
        raise SongFetchError("下载的歌曲时长无效")
    return duration


def validate_audio_lyric_coverage(
    audio_path: str | Path,
    lrc_path: str | Path,
    *,
    probe_runner: Callable[..., object] | None = None,
) -> None:
    try:
        lyric_data = Path(lrc_path).read_bytes()
    except OSError as exc:
        raise SongFetchError(f"LRC 临时文件读取失败：{exc}") from exc
    lyric_end = _last_lrc_timestamp_seconds(lyric_data)
    duration = _audio_duration_seconds(audio_path, probe_runner=probe_runner)
    if (
        lyric_end >= 30.0
        and duration + 15.0 < lyric_end
        and duration / lyric_end < 0.85
    ):
        raise SongFetchError(
            "歌曲接口只返回了试听片段，请选择同名歌曲的其他来源"
        )


def _read_remote_chunk(response: object, size: int, kind: str) -> bytes:
    try:
        return response.read(size)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise SongRemoteError(f"{kind} 下载连接中断：{exc}") from exc


def _write_local_chunk(output: object, data: bytes, kind: str) -> None:
    try:
        output.write(data)
    except OSError as exc:
        raise SongFetchError(f"{kind} 临时文件写入失败：{exc}") from exc


def _open_remote_response(request: Request, timeout: float, opener: OpenUrl | None) -> object:
    try:
        return _get_opener(opener)(request, timeout=normalize_timeout(timeout))
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise SongRemoteError(f"远端下载请求失败：{exc}") from exc


def download_to_temp(
    url: str,
    temp_path: Path,
    kind: str,
    timeout: float = 60.0,
    cookie: str | None = None,
    *,
    opener: OpenUrl | None = None,
) -> int:
    if kind not in {"MP3", "LRC"}:
        raise ValueError(kind)
    safe_url = _safe_remote_url(url)
    if not safe_url:
        raise SongMediaResponseError(f"{kind} 下载地址无效", kind=kind)
    max_bytes = MAX_AUDIO_BYTES if kind == "MP3" else MAX_LRC_BYTES
    request = Request(safe_url, headers=request_headers(cookie), method="GET")

    try:
        response = _open_remote_response(request, timeout, opener)
        try:
            output = temp_path.open("wb")
        except OSError as exc:
            raise SongFetchError(f"{kind} 临时文件无法创建：{exc}") from exc
        with response, output:
            content_type = _response_content_type(response)
            content_length = _response_content_length(response)
            final_url = _response_final_url(response)
            if kind == "MP3" and _looks_like_upstream_warning_media_url(final_url):
                raise SongMediaResponseError(
                    "上游把歌曲地址重定向到了未授权提示音，正在刷新搜索会话并重新获取歌曲",
                    kind=kind,
                    content_type=content_type,
                )
            prefix = _read_remote_chunk(response, 4096, kind)
            if _looks_like_error_page(prefix, content_type, kind):
                raise SongMediaResponseError(
                    f"{kind} 地址返回了错误页面（{content_type or 'unknown'}）",
                    kind=kind,
                    content_type=content_type,
                )
            _write_local_chunk(output, prefix, kind)
            total = len(prefix)
            while True:
                chunk = _read_remote_chunk(response, 1024 * 1024, kind)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise SongMediaResponseError(
                        f"{kind} 响应超过允许的大小限制",
                        kind=kind,
                        content_type=content_type,
                    )
                _write_local_chunk(output, chunk, kind)
            if content_length is not None and total != content_length:
                raise SongRemoteError(
                    f"{kind} 下载不完整：预期 {content_length} 字节，实际 {total} 字节"
                )
    except SongFetchError:
        temp_path.unlink(missing_ok=True)
        raise
    except OSError as exc:
        temp_path.unlink(missing_ok=True)
        raise SongFetchError(f"{kind} 临时文件处理失败：{exc}") from exc

    if kind == "MP3" and total < MIN_AUDIO_BYTES:
        temp_path.unlink(missing_ok=True)
        raise SongMediaResponseError(
            "MP3 响应过小，服务端没有返回有效音频",
            kind="MP3",
            content_type=content_type,
        )
    if kind == "MP3":
        try:
            validate_audio_file(temp_path)
        except SongFetchError:
            temp_path.unlink(missing_ok=True)
            raise
    if kind == "LRC":
        try:
            data = temp_path.read_bytes()
            validate_lrc_bytes(data, content_type)
        except OSError as exc:
            temp_path.unlink(missing_ok=True)
            raise SongFetchError(f"LRC 临时文件读取失败：{exc}") from exc
        except SongFetchError:
            temp_path.unlink(missing_ok=True)
            raise
    return total


def candidate_output_paths(
    candidate: SongCandidate,
    output_root: str | Path = SONG_DOWNLOAD_ROOT,
) -> tuple[Path, Path]:
    stem = safe_filename(f"{candidate.name}-{candidate.artist}")
    identity_label = safe_filename(
        f"{candidate.source}-{candidate.song_id}",
        fallback="song-identity",
    )[:80]
    identity_digest = hashlib.sha256(
        "\0".join(
            (
                candidate.source,
                candidate.song_id,
                candidate.name,
                candidate.artist,
            )
        ).encode("utf-8")
    ).hexdigest()[:16]
    destination = (
        Path(output_root).expanduser().resolve()
        / f"{stem}--{identity_label}-{identity_digest}"
    )
    return destination / f"{stem}.mp3", destination / f"{stem}.lrc"


def candidate_identity_path(
    candidate: SongCandidate,
    output_root: str | Path = SONG_DOWNLOAD_ROOT,
) -> Path:
    mp3_path, _ = candidate_output_paths(candidate, output_root)
    return mp3_path.with_suffix(".identity.json")


def _candidate_identity_document(candidate: SongCandidate) -> dict[str, object]:
    return {
        "schema_version": 1,
        "source": candidate.source,
        "song_id": candidate.song_id,
        "name": candidate.name,
        "artist": candidate.artist,
    }


def _identity_sidecar_matches(path: Path, candidate: SongCandidate) -> bool:
    if not path.is_file():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return False
    return isinstance(payload, dict) and payload == _candidate_identity_document(candidate)


def _valid_existing_bundle(
    candidate: SongCandidate,
    mp3_path: Path,
    lrc_path: Path,
    identity_path: Path,
) -> bool:
    if not _identity_sidecar_matches(identity_path, candidate):
        return False
    if not mp3_path.is_file() or not lrc_path.is_file():
        return False
    if mp3_path.stat().st_size < MIN_AUDIO_BYTES or lrc_path.stat().st_size <= 0:
        return False
    try:
        validate_audio_file(mp3_path)
        validate_lrc_bytes(lrc_path.read_bytes())
        return True
    except SongMediaResponseError:
        return False


def _download_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(str(path.resolve()))
    with _DOWNLOAD_LOCKS_GUARD:
        lock = _DOWNLOAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DOWNLOAD_LOCKS[key] = lock
        return lock


def _write_identity_temp(path: Path, candidate: SongCandidate) -> None:
    content = json.dumps(
        _candidate_identity_document(candidate),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"
    try:
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise SongFetchError(f"歌曲身份临时文件写入失败：{exc}") from exc


def _paid_source_type(candidate: SongCandidate) -> str:
    source_type = SOURCE_API_TYPES.get(candidate.source, "")
    if not source_type:
        raise SongFetchError(f"不支持的音乐源: {candidate.source}")
    return source_type


def _resolve_paid_audio_url(
    candidate: SongCandidate,
    timeout: float,
    opener: OpenUrl | None,
) -> str:
    try:
        return resolve_audio_url(
            candidate.song_id,
            _paid_source_type(candidate),
            _open_music_config(),
            timeout=timeout,
            opener=_get_opener(opener),
        )
    except OpenMusicApiError as exc:
        _raise_open_music_error(exc)
        raise AssertionError("unreachable")


def _fetch_paid_lrc_text(
    candidate: SongCandidate,
    timeout: float,
    opener: OpenUrl | None,
) -> str:
    try:
        return fetch_lrc_text(
            candidate.song_id,
            _paid_source_type(candidate),
            _open_music_config(),
            timeout=timeout,
            translation=False,
            opener=_get_opener(opener),
        )
    except OpenMusicApiError as exc:
        _raise_open_music_error(exc)
        raise AssertionError("unreachable")


def _write_lrc_text_temp(text: str, temp_path: Path) -> int:
    data = str(text or "").encode("utf-8")
    if len(data) > MAX_LRC_BYTES:
        raise SongMediaResponseError("LRC 响应超过允许的大小限制", kind="LRC")
    validate_lrc_bytes(data, "text/plain")
    try:
        temp_path.write_bytes(data)
    except OSError as exc:
        raise SongFetchError(f"LRC 临时文件写入失败：{exc}") from exc
    return len(data)


def _transactional_replace_bundle(files: Sequence[tuple[Path, Path]]) -> None:
    backup_token = f".{uuid.uuid4().hex}.bak"
    backups: list[tuple[Path, Path]] = []
    installed: list[Path] = []
    try:
        for _, destination in files:
            if destination.exists():
                backup = destination.with_name(destination.name + backup_token)
                os.replace(destination, backup)
                backups.append((destination, backup))
        for temporary, destination in files:
            os.replace(temporary, destination)
            installed.append(destination)
    except OSError as exc:
        original_destinations = {destination for destination, _ in backups}
        rollback_errors: list[str] = []
        for destination in reversed(installed):
            if destination in original_destinations:
                continue
            try:
                destination.unlink(missing_ok=True)
            except OSError as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        for destination, backup in reversed(backups):
            try:
                os.replace(backup, destination)
            except OSError as rollback_exc:
                rollback_errors.append(str(rollback_exc))
        if rollback_errors:
            raise SongFetchError(
                "歌曲缓存事务提交失败，且旧缓存回滚失败：" + "；".join(rollback_errors)
            ) from exc
        raise SongFetchError("歌曲缓存事务提交失败，旧缓存已完整恢复") from exc
    else:
        for _, backup in backups:
            try:
                backup.unlink(missing_ok=True)
            except OSError:
                pass


def download_candidate(
    candidate: SongCandidate,
    *,
    output_root: str | Path = SONG_DOWNLOAD_ROOT,
    timeout: float = 60.0,
    cookie: str | None = None,
    overwrite: bool = False,
    opener: OpenUrl | None = None,
) -> DownloadedSong:
    mp3_path, lrc_path = candidate_output_paths(candidate, output_root)
    identity_path = candidate_identity_path(candidate, output_root)
    try:
        mp3_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise SongFetchError(f"歌曲缓存目录无法创建：{exc}") from exc

    with _download_lock(mp3_path):
        if not overwrite and _valid_existing_bundle(
            candidate,
            mp3_path,
            lrc_path,
            identity_path,
        ):
            return DownloadedSong(
                candidate=candidate,
                mp3_path=mp3_path,
                lrc_path=lrc_path,
                mp3_size=mp3_path.stat().st_size,
                lrc_size=lrc_path.stat().st_size,
                reused=True,
            )

        token = f".{uuid.uuid4().hex}.part"
        mp3_temp = mp3_path.with_name(mp3_path.name + token)
        lrc_temp = lrc_path.with_name(lrc_path.name + token)
        identity_temp = identity_path.with_name(identity_path.name + token)
        effective_cookie = candidate.session_cookie or cookie
        paid_candidate = not candidate.audio_url or not candidate.lrc_url
        try:
            audio_url = candidate.audio_url or _resolve_paid_audio_url(
                candidate,
                timeout,
                opener,
            )
            mp3_size = download_to_temp(
                audio_url,
                mp3_temp,
                "MP3",
                timeout,
                effective_cookie,
                opener=opener,
            )
            if candidate.lrc_url:
                lrc_size = download_to_temp(
                    candidate.lrc_url,
                    lrc_temp,
                    "LRC",
                    timeout,
                    effective_cookie,
                    opener=opener,
                )
            else:
                lrc_size = _write_lrc_text_temp(
                    _fetch_paid_lrc_text(candidate, timeout, opener),
                    lrc_temp,
                )
            if paid_candidate:
                validate_audio_lyric_coverage(mp3_temp, lrc_temp)
            _write_identity_temp(identity_temp, candidate)
            _transactional_replace_bundle(
                (
                    (mp3_temp, mp3_path),
                    (lrc_temp, lrc_path),
                    (identity_temp, identity_path),
                )
            )
        except Exception:
            mp3_temp.unlink(missing_ok=True)
            lrc_temp.unlink(missing_ok=True)
            identity_temp.unlink(missing_ok=True)
            raise
        return DownloadedSong(
            candidate=candidate,
            mp3_path=mp3_path,
            lrc_path=lrc_path,
            mp3_size=mp3_size,
            lrc_size=lrc_size,
        )


def _candidate_identity(candidate: SongCandidate) -> tuple[str, str, str, str]:
    return (
        candidate.source,
        candidate.song_id,
        candidate.name,
        candidate.artist,
    )


def _retry_delay(delays: Sequence[float], retry_index: int) -> float:
    if not delays:
        return 0.0
    try:
        value = float(delays[min(max(0, retry_index), len(delays) - 1)])
    except (TypeError, ValueError):
        return 0.0
    return min(10.0, max(0.0, value))


def download_candidate_with_retry(
    selected: SongCandidate,
    *,
    output_root: str | Path = SONG_DOWNLOAD_ROOT,
    timeout: float = 60.0,
    cookie: str | None = None,
    overwrite: bool = False,
    max_attempts: int = 5,
    retry_delays: Sequence[float] = (0.35, 0.8, 1.5, 2.5),
    opener: OpenUrl | None = None,
    resolver: Callable[..., SongCandidate] | None = None,
    downloader: Callable[..., DownloadedSong] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> DownloadedSong:
    """Retry one exact song identity with a freshly resolved signed URL."""

    try:
        attempt_limit = max(1, min(5, int(max_attempts)))
    except (TypeError, ValueError):
        attempt_limit = 3

    expected_identity = _candidate_identity(selected)
    current = selected
    resolve_fn = resolver or resolve_candidate
    download_fn = downloader or download_candidate
    sleep_fn = sleeper or time.sleep
    failures: list[str] = []
    last_error: SongFetchError | None = None

    for attempt in range(1, attempt_limit + 1):
        if attempt > 1:
            delay = _retry_delay(retry_delays, attempt - 2)
            if delay:
                sleep_fn(delay)
            try:
                current = resolve_fn(
                    query=selected.name,
                    artist=selected.artist,
                    source=selected.source,
                    song_id=selected.song_id,
                    timeout=timeout,
                    cookie=cookie,
                    opener=opener,
                )
            except SongFetchError as exc:
                last_error = exc
                failures.append(f"第 {attempt} 次刷新下载地址失败：{exc}")
                continue
            if _candidate_identity(current) != expected_identity:
                raise SongFetchError(
                    "歌曲下载地址刷新返回了不同版本，已停止下载以保护当前选择"
                )
        try:
            downloaded = download_fn(
                current,
                output_root=output_root,
                timeout=timeout,
                cookie=cookie,
                overwrite=overwrite,
                opener=opener,
            )
        except SongRemoteError as exc:
            last_error = exc
            failures.append(f"第 {attempt} 次下载失败：{exc}")
            continue
        if _candidate_identity(downloaded.candidate) != expected_identity:
            raise SongFetchError("下载结果与所选歌曲版本不一致，已拒绝使用")
        return replace(downloaded, candidate=selected, attempts=attempt)

    detail_text = "；".join(failures[-3:]) or "远端服务未返回有效媒体"
    source_label = SOURCE_LABELS.get(selected.source, selected.source)
    raise SongFetchError(
        f"所选歌曲在 {source_label} 连续 {attempt_limit} 次下载失败，"
        f"全程保持同一版本（song_id={selected.song_id}）：{detail_text}"
    ) from last_error


def decode_lrc_bytes(data: bytes) -> str:
    if not data.strip():
        raise SongFetchError("LRC 文件为空")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise SongFetchError("歌词不是可识别的 LRC 文本")


def extract_plain_lyrics(lrc_text: str) -> str:
    lines: list[str] = []
    seen_previous = ""
    seen_timestamps: set[str] = set()
    for raw_line in str(lrc_text or "").replace("\ufeff", "").splitlines():
        line = raw_line.strip()
        if not line or LRC_METADATA_RE.match(line):
            continue
        timestamp_matches = LRC_TIMESTAMP_TEXT_RE.findall(line)
        if timestamp_matches:
            if any(timestamp in seen_timestamps for timestamp in timestamp_matches):
                continue
            seen_timestamps.update(timestamp_matches)
            line = LRC_TIMESTAMP_TEXT_RE.sub("", line).strip()
        elif line.startswith("[") and "]" in line:
            continue
        if not line or line == seen_previous:
            continue
        lines.append(line)
        seen_previous = line
    if not lines:
        raise SongFetchError("LRC 中没有可用于对齐的歌词正文")
    return "\n".join(lines)


def read_lrc_plain_lyrics(path: str | Path) -> str:
    lrc_path = Path(path)
    if not lrc_path.is_file():
        raise SongFetchError("LRC 文件不存在")
    return extract_plain_lyrics(decode_lrc_bytes(lrc_path.read_bytes()))


def environment_cookie() -> str | None:
    """Legacy compatibility shim; the paid API no longer uses browser cookies."""

    return None


__all__ = [
    "BASE_URL",
    "DownloadedSong",
    "MAX_AUDIO_BYTES",
    "MAX_LRC_BYTES",
    "MYHKW_API_KEY_FILE",
    "SONG_DOWNLOAD_ROOT",
    "SOURCE_LABELS",
    "SOURCE_API_TYPES",
    "SOURCE_ORDER",
    "SEARCH_API_URL",
    "SEARCH_PAGE_URL",
    "SongCandidate",
    "SongFetchError",
    "SongMediaResponseError",
    "SongRemoteError",
    "candidate_output_paths",
    "candidate_identity_path",
    "decode_lrc_bytes",
    "download_candidate",
    "download_candidate_with_retry",
    "download_to_temp",
    "environment_cookie",
    "extract_plain_lyrics",
    "normalize",
    "ranked_songs",
    "read_lrc_plain_lyrics",
    "request_headers",
    "resolve_candidate",
    "safe_filename",
    "search_all",
    "search_source",
    "song_score",
    "validate_audio_file",
    "validate_audio_lyric_coverage",
    "validate_lrc_bytes",
]
