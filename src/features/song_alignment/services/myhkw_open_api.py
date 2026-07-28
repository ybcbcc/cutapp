from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen


API_ROOT = "https://myhkw.cn/open/music"
SEARCH_API_URL = f"{API_ROOT}/search"
LRC_API_URL = f"{API_ROOT}/lrc"
AUDIO_API_URL = f"{API_ROOT}/url"
API_KEY_ENV = "MYHKW_OPEN_API_KEY"
API_KEY_FILE_ENV = "MYHKW_OPEN_API_KEY_FILE"
MAX_API_RESPONSE_BYTES = 5 * 1024 * 1024
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
)

OpenUrl = Callable[..., object]
Sleep = Callable[[float], None]


class OpenMusicApiError(RuntimeError):
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class OpenMusicSong:
    source_type: str
    song_id: str
    name: str
    artist: str
    album: str = ""


@dataclass(frozen=True)
class OpenMusicConfig:
    api_key: str = field(repr=False, compare=False)


def _clean_api_key(value: object) -> str:
    key = str(value or "").strip()
    if not key:
        raise OpenMusicApiError("未配置明月浩空付费音乐 API 密钥")
    if len(key) > 512 or any(character.isspace() for character in key):
        raise OpenMusicApiError("明月浩空付费音乐 API 密钥格式无效")
    return key


def load_api_key(
    default_file: str | Path,
    *,
    environ: Mapping[str, str] | None = None,
) -> str:
    values = os.environ if environ is None else environ
    direct = str(values.get(API_KEY_ENV) or values.get("MYHKW_API_KEY") or "").strip()
    if direct:
        return _clean_api_key(direct)

    configured_file = str(values.get(API_KEY_FILE_ENV) or "").strip()
    key_path = Path(configured_file) if configured_file else Path(default_file)
    try:
        if not key_path.is_file():
            raise OpenMusicApiError("未配置明月浩空付费音乐 API 密钥")
        if key_path.stat().st_size > 4096:
            raise OpenMusicApiError("明月浩空付费音乐 API 密钥文件格式无效")
        return _clean_api_key(key_path.read_text(encoding="utf-8"))
    except OpenMusicApiError:
        raise
    except (OSError, UnicodeError) as exc:
        raise OpenMusicApiError("明月浩空付费音乐 API 密钥文件无法读取") from exc


def _normalize_timeout(timeout: float) -> float:
    try:
        value = float(timeout)
    except (TypeError, ValueError):
        value = 30.0
    return min(120.0, max(3.0, value))


def _response_content_type(response: object) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    get_content_type = getattr(headers, "get_content_type", None)
    if callable(get_content_type):
        return str(get_content_type() or "").casefold()
    try:
        return str(headers.get("Content-Type") or "").split(";", 1)[0].casefold()
    except Exception:
        return ""


def _read_bounded(response: object) -> bytes:
    try:
        body = response.read(MAX_API_RESPONSE_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        raise OpenMusicApiError("付费音乐接口响应读取失败", retryable=True) from exc
    if len(body) > MAX_API_RESPONSE_BYTES:
        raise OpenMusicApiError("付费音乐接口响应超过大小限制")
    return body


def _decode_json_response(response: object) -> dict:
    body = _read_bounded(response)
    content_type = _response_content_type(response)
    stripped = body.lstrip().lower()
    if (
        "text/html" in content_type
        or stripped.startswith(b"<!doctype html")
        or stripped.startswith(b"<html")
    ):
        raise OpenMusicApiError("付费音乐接口返回了 HTML，接口协议可能已变更")
    try:
        payload = json.loads(body.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenMusicApiError("付费音乐接口返回了无法识别的 JSON") from exc
    if not isinstance(payload, dict):
        raise OpenMusicApiError("付费音乐接口返回的数据结构无效")
    return payload


def _upstream_message(payload: dict, fallback: str) -> str:
    value = payload.get("msg") or payload.get("message") or payload.get("error")
    text = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    return (text[:240] if text else fallback)


def _require_success(payload: dict, operation: str) -> object:
    if payload.get("code") in (1, "1"):
        return payload.get("data")
    message = _upstream_message(payload, f"{operation}失败")
    auth_markers = ("key", "密钥", "授权", "权限", "到期", "过期")
    auth_failure = any(marker.casefold() in message.casefold() for marker in auth_markers)
    if auth_failure:
        raise OpenMusicApiError("付费音乐 API 密钥未获授权或已失效")
    raise OpenMusicApiError(f"{operation}失败：{message}")


def _post_json(
    endpoint: str,
    form: Mapping[str, object],
    *,
    timeout: float,
    opener: OpenUrl | None,
    sleeper: Sleep | None = None,
    max_attempts: int = 3,
) -> dict:
    request_body = urlencode(
        {name: str(value) for name, value in form.items()}
    ).encode("utf-8")
    open_url = opener or urlopen
    sleep = sleeper or time.sleep
    attempts = max(1, min(3, int(max_attempts)))
    last_error: OpenMusicApiError | None = None

    for attempt in range(attempts):
        request = Request(
            endpoint,
            data=request_body,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            },
            method="POST",
        )
        try:
            with open_url(request, timeout=_normalize_timeout(timeout)) as response:
                return _decode_json_response(response)
        except HTTPError as exc:
            status = int(getattr(exc, "code", 0) or 0)
            if status in (401, 403):
                raise OpenMusicApiError("付费音乐 API 密钥未获授权或已失效") from exc
            retryable = status == 429 or 500 <= status <= 599
            last_error = OpenMusicApiError(
                f"付费音乐接口暂时不可用（HTTP {status or '未知'}）",
                retryable=retryable,
            )
            if not retryable:
                raise last_error from exc
        except (URLError, TimeoutError, OSError) as exc:
            last_error = OpenMusicApiError(
                "付费音乐接口连接失败",
                retryable=True,
            )
        except OpenMusicApiError:
            raise

        if attempt + 1 < attempts:
            sleep((0.3, 0.8)[min(attempt, 1)])

    assert last_error is not None
    raise last_error


def _plain_text(value: object) -> str:
    text = str(value or "").strip()
    if "<" in text:
        text = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    return text


def search_songs(
    name: str,
    source_type: str,
    config: OpenMusicConfig,
    *,
    timeout: float = 30.0,
    page: int = 1,
    limit: int = 50,
    opener: OpenUrl | None = None,
) -> list[OpenMusicSong]:
    clean_name = str(name or "").strip()
    if not clean_name:
        raise OpenMusicApiError("请输入歌曲名")
    source_type = str(source_type or "").strip()
    if not source_type:
        raise OpenMusicApiError("音乐来源不能为空")
    page = max(1, min(1000, int(page)))
    limit = max(1, min(50, int(limit)))
    payload = _post_json(
        SEARCH_API_URL,
        {
            "key": _clean_api_key(config.api_key),
            "name": clean_name[:200],
            "type": source_type,
            "page": page,
            "limit": limit,
            "format": 1,
        },
        timeout=timeout,
        opener=opener,
    )
    data = _require_success(payload, "歌曲搜索")
    if not isinstance(data, list):
        raise OpenMusicApiError("歌曲搜索返回的数据结构无效")

    songs: list[OpenMusicSong] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        item_type = str(item.get("type") or "").strip()
        if item_type != source_type:
            continue
        song_id = str(item.get("id") or item.get("song_id") or "").strip()
        song_name = _plain_text(item.get("name") or item.get("songname"))
        artist = _plain_text(item.get("artist") or item.get("artist_name"))
        album = _plain_text(item.get("album"))
        if not (song_id and song_name and artist):
            continue
        songs.append(
            OpenMusicSong(
                source_type=item_type,
                song_id=song_id,
                name=song_name,
                artist=artist,
                album=album,
            )
        )
    return songs


def _validated_media_url(value: object) -> str:
    url = str(value or "").strip()
    try:
        parsed = urlparse(url)
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise OpenMusicApiError("歌曲地址格式无效") from exc
    if (
        parsed.scheme.casefold() != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port not in (None, 443)
    ):
        raise OpenMusicApiError("歌曲地址不是安全的 HTTPS 地址")
    host = str(parsed.hostname).rstrip(".").casefold()
    if host == "localhost" or host.endswith(".localhost"):
        raise OpenMusicApiError("歌曲地址指向了无效主机")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise OpenMusicApiError("歌曲地址不能使用 IP 直连")
    return url


def resolve_audio_url(
    song_id: str,
    source_type: str,
    config: OpenMusicConfig,
    *,
    timeout: float = 30.0,
    opener: OpenUrl | None = None,
) -> str:
    payload = _post_json(
        AUDIO_API_URL,
        {
            "key": _clean_api_key(config.api_key),
            "id": str(song_id or "").strip(),
            "type": str(source_type or "").strip(),
        },
        timeout=timeout,
        opener=opener,
    )
    data = _require_success(payload, "歌曲地址获取")
    if isinstance(data, dict):
        data = data.get("url")
    return _validated_media_url(data)


def fetch_lrc_text(
    song_id: str,
    source_type: str,
    config: OpenMusicConfig,
    *,
    timeout: float = 30.0,
    translation: bool = False,
    opener: OpenUrl | None = None,
) -> str:
    payload = _post_json(
        LRC_API_URL,
        {
            "key": _clean_api_key(config.api_key),
            "id": str(song_id or "").strip(),
            "type": str(source_type or "").strip(),
            "t": 1 if translation else 0,
        },
        timeout=timeout,
        opener=opener,
    )
    data = _require_success(payload, "歌词获取")
    if isinstance(data, dict):
        data = data.get("lrc") or data.get("lyrics") or data.get("content")
    text = str(data or "").replace("\r\n", "\n").strip()
    if not text:
        raise OpenMusicApiError("歌词接口没有返回可用的 LRC")
    if len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise OpenMusicApiError("歌词接口响应超过大小限制")
    return text + ("\n" if not text.endswith("\n") else "")


__all__ = [
    "API_KEY_ENV",
    "API_KEY_FILE_ENV",
    "API_ROOT",
    "AUDIO_API_URL",
    "LRC_API_URL",
    "OpenMusicApiError",
    "OpenMusicConfig",
    "OpenMusicSong",
    "SEARCH_API_URL",
    "fetch_lrc_text",
    "load_api_key",
    "resolve_audio_url",
    "search_songs",
]
