from __future__ import annotations

import io
import json
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from urllib.request import Request

import pytest

from features.song_alignment.services import song_fetcher
from features.song_alignment.services.song_fetcher import (
    DownloadedSong,
    SongCandidate,
    SongFetchError,
    SongMediaResponseError,
    SongRemoteError,
    _looks_like_error_page,
    candidate_output_paths,
    download_candidate,
    extract_plain_lyrics,
    normalize,
    ranked_songs,
    safe_filename,
    search_all,
    search_source,
)


class _Headers:
    def __init__(
        self,
        content_type: str,
        *,
        set_cookies: tuple[str, ...] = (),
    ) -> None:
        self.content_type = content_type
        self.set_cookies = set_cookies

    def get_content_type(self) -> str:
        return self.content_type

    def get_content_charset(self) -> str:
        return "utf-8"

    def get_all(self, name: str):
        return list(self.set_cookies) if name.lower() == "set-cookie" else []

    def get(self, name: str, default=None):
        if name.lower() == "content-type":
            return self.content_type
        if name.lower() == "set-cookie" and self.set_cookies:
            return self.set_cookies[0]
        return default


class _Response(io.BytesIO):
    def __init__(
        self,
        data: bytes,
        content_type: str,
        *,
        set_cookies: tuple[str, ...] = (),
        final_url: str = "",
    ) -> None:
        super().__init__(data)
        self.headers = _Headers(content_type, set_cookies=set_cookies)
        self.final_url = final_url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

    def geturl(self) -> str:
        return self.final_url


def _song(name: str, artist: str, source: str = "netease", song_id: str = "1") -> SongCandidate:
    slug = f"{source}-{song_id}"
    return SongCandidate(
        source=source,
        song_id=song_id,
        name=name,
        artist=artist,
        audio_url=f"https://example.test/{slug}.mp3",
        lrc_url=f"https://example.test/{slug}.lrc",
    )


def test_ranking_prefers_exact_song_and_artist() -> None:
    candidates = [
        _song("童年", "卓依婷"),
        _song("童年", "罗大佑", "qq"),
        _song("童年 (Live)", "罗大佑"),
    ]

    ranked = ranked_songs(candidates, "童年", "罗大佑")

    assert (ranked[0].name, ranked[0].artist) == ("童年", "罗大佑")
    assert normalize("Ａ.B C") == "abc"


def test_safe_filename_handles_windows_reserved_characters() -> None:
    assert safe_filename('A<B>:C/"D"') == "A_B__C__D_"
    assert safe_filename("CON") == "_CON"


def test_empty_search_is_rejected_before_network_access() -> None:
    with pytest.raises(SongFetchError, match="请输入歌曲名"):
        search_all("   ")


def test_auto_search_queries_sources_concurrently_but_returns_source_order(monkeypatch) -> None:
    barrier = threading.Barrier(len(song_fetcher.SOURCE_ORDER))

    def fake_search(query, source, timeout=30.0, cookie=None, *, opener=None):
        barrier.wait(timeout=3)
        return [_song(query, "测试歌手", source, source)]

    monkeypatch.setattr(song_fetcher, "search_source", fake_search)

    songs, errors = search_all("并发歌曲", source="auto")

    assert errors == []
    assert [song.source for song in songs] == list(song_fetcher.SOURCE_ORDER)


def test_resolve_candidate_revalidates_selected_title_and_artist(monkeypatch) -> None:
    selected = _song("正确歌名", "错误歌手", "qq", "chosen")
    monkeypatch.setattr(song_fetcher, "search_source", lambda *args, **kwargs: [selected])

    with pytest.raises(SongFetchError, match="不匹配"):
        song_fetcher.resolve_candidate(
            query="正确歌名",
            artist="正确歌手",
            source="qq",
            song_id="chosen",
        )

    exact = _song("正确歌名", "正确歌手", "qq", "chosen")
    monkeypatch.setattr(song_fetcher, "search_source", lambda *args, **kwargs: [exact])
    assert (
        song_fetcher.resolve_candidate(
            query="正确歌名",
            artist="正确歌手",
            source="qq",
            song_id="chosen",
        )
        == exact
    )


def test_resolve_candidate_requires_selected_artist(monkeypatch) -> None:
    selected = _song("正确歌名", "正确歌手", "qq", "chosen")
    monkeypatch.setattr(song_fetcher, "search_source", lambda *args, **kwargs: [selected])

    with pytest.raises(SongFetchError, match="歌名和歌手"):
        song_fetcher.resolve_candidate(
            query="正确歌名",
            artist=None,
            source="qq",
            song_id="chosen",
        )


def test_search_source_uses_paid_post_and_keeps_key_out_of_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api_key = "unit-test-paid-key"
    monkeypatch.setenv("MYHKW_OPEN_API_KEY", api_key)
    payload = {
        "code": 1,
        "msg": "获取成功",
        "data": [
            {
                "type": "wy",
                "id": "109530",
                "name": "<em>童</em>年",
                "artist": "罗大佑",
                "album": "之乎者也",
                "pic_id": "ignored",
            }
        ],
    }
    captured = []

    def opener(request, timeout):
        captured.append((request, timeout))
        return _Response(json.dumps(payload).encode("utf-8"), "application/json")

    songs = search_source("童年", "netease", timeout=8, opener=opener)

    assert len(songs) == 1
    assert songs[0].name == "童年"
    assert songs[0].artist == "罗大佑"
    assert songs[0].album == "之乎者也"
    assert songs[0].audio_url == ""
    assert songs[0].lrc_url == ""
    assert "audio_url" not in songs[0].to_public_dict()
    assert "session_cookie" not in songs[0].to_public_dict()
    assert api_key not in repr(songs[0])
    request, timeout = captured[0]
    assert request.full_url == song_fetcher.SEARCH_API_URL
    assert request.method == "POST"
    assert api_key not in request.full_url
    form = parse_qs(request.data.decode("utf-8"))
    assert form == {
        "key": [api_key],
        "name": ["童年"],
        "type": ["wy"],
        "page": ["1"],
        "limit": ["50"],
        "format": ["1"],
    }
    assert timeout == 8.0


@pytest.mark.parametrize(
    ("source", "api_type"),
    list(song_fetcher.SOURCE_API_TYPES.items()),
)
def test_search_source_maps_all_paid_source_codes(
    source: str,
    api_type: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MYHKW_OPEN_API_KEY", "unit-test-paid-key")
    requests = []
    payload = {
        "code": "1",
        "data": [
            {
                "type": api_type,
                "id": f"{api_type}-1",
                "name": "测试歌曲",
                "artist": "测试歌手",
                "album": "",
            }
        ],
    }

    def opener(request, timeout):
        requests.append(request)
        return _Response(json.dumps(payload).encode(), "application/json")

    songs = search_source("测试歌曲", source, opener=opener)

    assert len(songs) == 1
    assert parse_qs(requests[0].data.decode())["type"] == [api_type]
    assert songs[0].song_id == f"{api_type}-1"
    assert songs[0].source == source


def test_search_source_reports_html_protocol_response_clearly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MYHKW_OPEN_API_KEY", "unit-test-paid-key")

    def opener(request, timeout):
        return _Response(b"<!doctype html><html>home</html>", "text/html")

    with pytest.raises(SongFetchError, match="HTML.*协议"):
        search_source("童年", "netease", opener=opener)


def test_search_source_rejects_mismatched_provider_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MYHKW_OPEN_API_KEY", "unit-test-paid-key")
    payload = {
        "code": 1,
        "data": [
            {
                "type": "qq",
                "id": "109530",
                "name": "童年",
                "artist": "罗大佑",
            }
        ],
    }

    def opener(request, timeout):
        return _Response(json.dumps(payload).encode(), "application/json")

    assert search_source("童年", "netease", opener=opener) == []


def test_search_source_requires_key_before_network(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("MYHKW_OPEN_API_KEY", raising=False)
    monkeypatch.delenv("MYHKW_API_KEY", raising=False)
    monkeypatch.delenv("MYHKW_OPEN_API_KEY_FILE", raising=False)
    monkeypatch.setattr(song_fetcher, "MYHKW_API_KEY_FILE", tmp_path / "missing")

    def opener(*_args, **_kwargs):
        raise AssertionError("network must not be called")

    with pytest.raises(SongFetchError, match="未配置.*密钥"):
        search_source("童年", "netease", opener=opener)


def test_media_redirect_strips_session_credentials_from_another_origin() -> None:
    request = Request(
        "https://s.myhkw.cn/api/url?song=1",
        headers={
            "Authorization": "Bearer private",
            "Cookie": "myhkid=private-session",
            "Referer": "https://s.myhkw.cn/search.html",
        },
    )
    redirected = song_fetcher._CrossOriginSafeRedirectHandler().redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://m802.music.126.net/song.mp3",
    )

    assert redirected is not None
    headers = {name.casefold(): value for name, value in redirected.header_items()}
    assert "authorization" not in headers
    assert "cookie" not in headers
    assert headers["referer"] == "https://s.myhkw.cn/search.html"


def test_same_origin_redirect_keeps_session_cookie() -> None:
    request = Request(
        "https://s.myhkw.cn/api/url?song=1",
        headers={"Cookie": "myhkid=current-session"},
    )
    redirected = song_fetcher._CrossOriginSafeRedirectHandler().redirect_request(
        request,
        None,
        302,
        "Found",
        {},
        "https://s.myhkw.cn/player/song.mp3",
    )

    assert redirected is not None
    assert redirected.get_header("Cookie") == "myhkid=current-session"


def test_lrc_parser_removes_timestamps_metadata_and_consecutive_duplicates() -> None:
    content = "\n".join(
        [
            "[ar:罗大佑]",
            "[ti:童年]",
            "[00:16.00]池塘边的榕树上",
            "[00:16.00]By the banyan tree",
            "[00:20.00][00:21.00]知了在声声叫着夏天",
            "[00:25.00]知了在声声叫着夏天",
        ]
    )

    assert extract_plain_lyrics(content) == "池塘边的榕树上\n知了在声声叫着夏天"


def test_lrc_parser_rejects_metadata_only_file() -> None:
    with pytest.raises(SongFetchError, match="歌词正文"):
        extract_plain_lyrics("[ar:test]\n[ti:test]")


def test_download_candidate_is_atomic_and_reuses_valid_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(song_fetcher, "validate_audio_file", lambda path: None)
    song = replace(
        _song("童年", "罗大佑"),
        session_cookie="PHPSESSID=fresh-session",
    )
    mp3_data = b"ID3" + b"a" * 2048
    lrc_data = "[00:16.00]池塘边的榕树上".encode("utf-8")
    calls = []

    def opener(request, timeout):
        calls.append(request)
        if request.full_url.endswith(".mp3"):
            return _Response(mp3_data, "audio/mpeg")
        return _Response(lrc_data, "text/plain")

    downloaded = download_candidate(
        song,
        output_root=tmp_path,
        cookie="PHPSESSID=stale-environment",
        opener=opener,
    )

    assert downloaded.mp3_path.read_bytes() == mp3_data
    assert downloaded.lrc_path.read_bytes() == lrc_data
    assert downloaded.reused is False
    assert not list(downloaded.mp3_path.parent.glob("*.part"))
    assert all(
        request.get_header("Cookie") == "PHPSESSID=fresh-session"
        for request in calls
    )
    identity = song_fetcher.candidate_identity_path(song, tmp_path).read_text(encoding="utf-8")
    assert "fresh-session" not in identity
    assert "session_cookie" not in identity

    reused = download_candidate(
        song,
        output_root=tmp_path,
        cookie="PHPSESSID=stale-environment",
        opener=opener,
    )
    assert reused.reused is True
    assert len(calls) == 2


def test_cache_without_identity_sidecar_self_heals_without_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(song_fetcher, "validate_audio_file", lambda path: None)
    song = _song("童年", "罗大佑")
    mp3_path, lrc_path = candidate_output_paths(song, tmp_path)
    mp3_path.parent.mkdir(parents=True)
    mp3_path.write_bytes(b"ID3" + b"old" * 700)
    lrc_path.write_text("[00:01.00]旧歌词", encoding="utf-8")
    new_mp3 = b"ID3" + b"new" * 700
    new_lrc = "[00:01.00]新歌词".encode("utf-8")

    def opener(request, timeout):
        if request.full_url.endswith(".mp3"):
            return _Response(new_mp3, "audio/mpeg")
        return _Response(new_lrc, "text/plain")

    downloaded = download_candidate(song, output_root=tmp_path, opener=opener)

    assert downloaded.reused is False
    assert mp3_path.read_bytes() == new_mp3
    assert lrc_path.read_bytes() == new_lrc
    identity_path = song_fetcher.candidate_identity_path(song, tmp_path)
    assert json.loads(identity_path.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "source": song.source,
        "song_id": song.song_id,
        "name": song.name,
        "artist": song.artist,
    }


def test_cache_identity_requires_exact_original_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(song_fetcher, "validate_audio_file", lambda path: None)
    song = _song("童年", "罗大佑")
    mp3_data = b"ID3" + b"a" * 2048
    lrc_data = "[00:01.00]池塘边的榕树上".encode("utf-8")

    def opener(request, timeout):
        return _Response(
            mp3_data if request.full_url.endswith(".mp3") else lrc_data,
            "audio/mpeg" if request.full_url.endswith(".mp3") else "text/plain",
        )

    first = download_candidate(song, output_root=tmp_path, opener=opener)
    identity_path = song_fetcher.candidate_identity_path(song, tmp_path)
    payload = json.loads(identity_path.read_text(encoding="utf-8"))
    payload["artist"] = "罗大佑 "
    identity_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    calls: list[str] = []

    def refreshing_opener(request, timeout):
        calls.append(request.full_url)
        return opener(request, timeout)

    second = download_candidate(song, output_root=tmp_path, opener=refreshing_opener)

    assert first.reused is False
    assert second.reused is False
    assert len(calls) == 2
    assert json.loads(identity_path.read_text(encoding="utf-8"))["artist"] == "罗大佑"


def test_bundle_commit_failure_restores_old_mp3_lrc_and_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(song_fetcher, "validate_audio_file", lambda path: None)
    song = _song("童年", "罗大佑")
    old_mp3 = b"ID3" + b"old" * 700
    old_lrc = "[00:01.00]旧歌词".encode("utf-8")
    new_mp3 = b"ID3" + b"new" * 700
    new_lrc = "[00:01.00]新歌词".encode("utf-8")
    phase = {"new": False}

    def opener(request, timeout):
        current_mp3 = new_mp3 if phase["new"] else old_mp3
        current_lrc = new_lrc if phase["new"] else old_lrc
        return _Response(
            current_mp3 if request.full_url.endswith(".mp3") else current_lrc,
            "audio/mpeg" if request.full_url.endswith(".mp3") else "text/plain",
        )

    downloaded = download_candidate(song, output_root=tmp_path, opener=opener)
    identity_path = song_fetcher.candidate_identity_path(song, tmp_path)
    old_identity = identity_path.read_bytes()
    real_replace = song_fetcher.os.replace
    replace_calls = {"count": 0}

    def fail_second_install(source, destination):
        replace_calls["count"] += 1
        if replace_calls["count"] == 5:
            raise OSError("injected lrc commit failure")
        return real_replace(source, destination)

    phase["new"] = True
    monkeypatch.setattr(song_fetcher.os, "replace", fail_second_install)
    with pytest.raises(SongFetchError, match="旧缓存已完整恢复"):
        download_candidate(
            song,
            output_root=tmp_path,
            opener=opener,
            overwrite=True,
        )

    assert downloaded.mp3_path.read_bytes() == old_mp3
    assert downloaded.lrc_path.read_bytes() == old_lrc
    assert identity_path.read_bytes() == old_identity
    assert not list(downloaded.mp3_path.parent.glob("*.part"))
    assert not list(downloaded.mp3_path.parent.glob("*.bak"))


def test_lrc_download_requires_a_timed_line_with_lyric_body() -> None:
    invalid_payloads = (
        "这只是普通文本".encode("utf-8"),
        b"<html><body>provider error</body></html>",
        "[ar:歌手]\n[ti:歌名]\n没有时间标签".encode("utf-8"),
        "[00:01.00]<html>error</html>".encode("utf-8"),
        "[00:99.00]无效秒数".encode("utf-8"),
    )
    for payload in invalid_payloads:
        with pytest.raises(SongMediaResponseError):
            song_fetcher.validate_lrc_bytes(payload, "text/plain")

    assert "[00:01.00]有效歌词" in song_fetcher.validate_lrc_bytes(
        "[ar:歌手]\n[00:01.00]有效歌词".encode("utf-8")
    )

def test_html_mp3_raises_replaceable_media_error_and_cleans_temp_files(tmp_path: Path) -> None:
    song = _song("童年", "罗大佑")

    def opener(request, timeout):
        return _Response(b"<!doctype html><title>expired</title>", "text/html")

    with pytest.raises(SongMediaResponseError) as caught:
        download_candidate(song, output_root=tmp_path, opener=opener)

    assert caught.value.kind == "MP3"
    assert not list(tmp_path.rglob("*.part"))


@pytest.mark.parametrize(
    "final_url",
    (
        "https://myhkw.cn/player/err.mp3",
        "https://s.myhkw.cn/api/tts?id=temporary-warning",
    ),
)
def test_upstream_authorization_warning_audio_is_rejected_before_cache(
    tmp_path: Path,
    final_url: str,
) -> None:
    warning_audio = b"ID3" + b"a" * 4096
    response = _Response(
        warning_audio,
        "audio/mpeg",
        final_url=final_url,
    )
    temp_path = tmp_path / "warning.part"

    with pytest.raises(SongMediaResponseError, match="未授权提示音") as caught:
        song_fetcher.download_to_temp(
            "https://s.myhkw.cn/api/url?song=1&type=wy&id=test&sign=test",
            temp_path,
            "MP3",
            opener=lambda request, timeout: response,
        )

    assert caught.value.kind == "MP3"
    assert not temp_path.exists()


def test_external_audio_cdn_is_not_mistaken_for_authorization_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(song_fetcher, "validate_audio_file", lambda path: None)
    audio = b"ID3" + b"a" * 4096
    response = _Response(
        audio,
        "audio/mpeg",
        final_url="https://aqqmusic.tc.qq.com/M800002lEM9l142qf2.mp3",
    )
    temp_path = tmp_path / "song.part"

    size = song_fetcher.download_to_temp(
        "https://s.myhkw.cn/api/url?song=1&type=qq&id=test&sign=test",
        temp_path,
        "MP3",
        opener=lambda request, timeout: response,
    )

    assert size == len(audio)
    assert temp_path.read_bytes() == audio


def test_lrc_failure_placeholder_is_replaceable_and_cleans_audio_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(song_fetcher, "validate_audio_file", lambda path: None)
    song = _song("红色高跟鞋", "蔡健雅")
    mp3_data = b"ID3" + b"a" * 2048

    def opener(request, timeout):
        if request.full_url.endswith(".mp3"):
            return _Response(mp3_data, "audio/mpeg")
        return _Response("获取失败".encode("utf-8"), "text/plain")

    with pytest.raises(SongMediaResponseError) as caught:
        download_candidate(song, output_root=tmp_path, opener=opener)

    assert caught.value.kind == "LRC"
    assert not list(tmp_path.rglob("*.part"))


def test_remote_failure_refreshes_same_selected_identity_before_retry(
    tmp_path: Path,
) -> None:
    selected = _song("红色高跟鞋", "蔡健雅", "netease", "selected")
    refreshed = SongCandidate(
        source=selected.source,
        song_id=selected.song_id,
        name=selected.name,
        artist=selected.artist,
        audio_url="https://example.test/refreshed.mp3",
        lrc_url="https://example.test/refreshed.lrc",
    )
    attempts: list[SongCandidate] = []
    refresh_requests: list[dict] = []
    sleeps: list[float] = []

    def resolver(**kwargs):
        refresh_requests.append(kwargs)
        return refreshed

    def downloader(candidate, **kwargs):
        attempts.append(candidate)
        if len(attempts) == 1:
            raise SongMediaResponseError(
                "MP3 地址返回了错误页面（text/html）",
                kind="MP3",
                content_type="text/html",
            )
        return DownloadedSong(
            refreshed,
            tmp_path / "song.mp3",
            tmp_path / "song.lrc",
            2048,
            30,
        )

    downloaded = song_fetcher.download_candidate_with_retry(
        selected,
        output_root=tmp_path,
        max_attempts=3,
        retry_delays=(0.25, 0.5),
        resolver=resolver,
        downloader=downloader,
        sleeper=sleeps.append,
    )

    assert [(item.source, item.song_id) for item in attempts] == [
        ("netease", "selected"),
        ("netease", "selected"),
    ]
    assert attempts[1].audio_url == refreshed.audio_url
    assert refresh_requests[0]["query"] == selected.name
    assert refresh_requests[0]["artist"] == selected.artist
    assert refresh_requests[0]["source"] == selected.source
    assert refresh_requests[0]["song_id"] == selected.song_id
    assert sleeps == [0.25]
    assert downloaded.attempts == 2
    assert downloaded.candidate == selected


def test_default_retry_budget_handles_four_transient_authorization_warnings(
    tmp_path: Path,
) -> None:
    selected = _song("test song", "test artist", "netease", "selected")
    attempts: list[int] = []
    refreshes: list[dict] = []
    sleeps: list[float] = []

    def resolver(**kwargs):
        refreshes.append(kwargs)
        return replace(
            selected,
            audio_url=f"https://example.test/refreshed-{len(refreshes)}.mp3",
        )

    def downloader(candidate, **kwargs):
        attempts.append(len(attempts) + 1)
        if len(attempts) < 5:
            raise SongMediaResponseError(
                "upstream authorization warning audio",
                kind="MP3",
                content_type="audio/mpeg",
            )
        return DownloadedSong(
            candidate,
            tmp_path / "song.mp3",
            tmp_path / "song.lrc",
            2048,
            30,
        )

    downloaded = song_fetcher.download_candidate_with_retry(
        selected,
        output_root=tmp_path,
        resolver=resolver,
        downloader=downloader,
        sleeper=sleeps.append,
    )

    assert attempts == [1, 2, 3, 4, 5]
    assert len(refreshes) == 4
    assert sleeps == [0.35, 0.8, 1.5, 2.5]
    assert downloaded.attempts == 5


def test_retry_is_bounded_and_never_changes_provider(
    tmp_path: Path,
) -> None:
    selected = _song("红色高跟鞋", "蔡健雅", "netease", "selected")
    refreshed = SongCandidate(
        source=selected.source,
        song_id=selected.song_id,
        name=selected.name,
        artist=selected.artist,
        audio_url="https://example.test/refreshed.mp3",
        lrc_url="https://example.test/refreshed.lrc",
    )
    attempts: list[tuple[str, str]] = []
    refreshes: list[dict] = []
    sleeps: list[float] = []

    def resolver(**kwargs):
        refreshes.append(kwargs)
        return refreshed

    def downloader(candidate, **kwargs):
        attempts.append((candidate.source, candidate.song_id))
        raise SongRemoteError("MP3 下载连接超时")

    with pytest.raises(SongFetchError) as caught:
        song_fetcher.download_candidate_with_retry(
            selected,
            output_root=tmp_path,
            max_attempts=3,
            retry_delays=(0.1, 0.2),
            resolver=resolver,
            downloader=downloader,
            sleeper=sleeps.append,
        )

    assert "连续 3 次下载失败" in str(caught.value)
    assert "同一版本" in str(caught.value)
    assert attempts == [
        ("netease", "selected"),
        ("netease", "selected"),
        ("netease", "selected"),
    ]
    assert len(refreshes) == 2
    assert sleeps == [0.1, 0.2]


def test_local_download_error_does_not_retry_or_refresh(
    tmp_path: Path,
) -> None:
    selected = _song("红色高跟鞋", "蔡健雅")
    sleeps: list[float] = []

    def downloader(candidate, **kwargs):
        raise SongFetchError("已有不完整的同名下载文件")

    def unexpected_resolver(**kwargs):
        pytest.fail("local file errors must not trigger a remote refresh")

    with pytest.raises(SongFetchError, match="不完整"):
        song_fetcher.download_candidate_with_retry(
            selected,
            output_root=tmp_path,
            downloader=downloader,
            resolver=unexpected_resolver,
            sleeper=sleeps.append,
        )

    assert sleeps == []


def test_refreshed_candidate_must_keep_the_exact_selected_identity(tmp_path: Path) -> None:
    selected = _song("红色高跟鞋", "蔡健雅", "netease", "selected")
    wrong_source = _song("红色高跟鞋", "蔡健雅", "qq", "selected")
    attempts: list[SongCandidate] = []

    def downloader(candidate, **kwargs):
        attempts.append(candidate)
        raise SongMediaResponseError("MP3 错误页面", kind="MP3")

    with pytest.raises(SongFetchError, match="不同版本"):
        song_fetcher.download_candidate_with_retry(
            selected,
            output_root=tmp_path,
            max_attempts=2,
            retry_delays=(0,),
            resolver=lambda **kwargs: wrong_source,
            downloader=downloader,
            sleeper=lambda delay: None,
        )

    assert attempts == [selected]


def test_refreshed_title_or_artist_must_remain_byte_exact(tmp_path: Path) -> None:
    selected = _song("红色高跟鞋", "蔡健雅", "netease", "selected")
    changed = SongCandidate(
        source=selected.source,
        song_id=selected.song_id,
        name=selected.name + " ",
        artist=selected.artist,
        audio_url="https://example.test/refreshed.mp3",
        lrc_url="https://example.test/refreshed.lrc",
    )

    with pytest.raises(SongFetchError, match="不同版本"):
        song_fetcher.download_candidate_with_retry(
            selected,
            output_root=tmp_path,
            max_attempts=2,
            retry_delays=(0,),
            resolver=lambda **kwargs: changed,
            downloader=lambda candidate, **kwargs: (_ for _ in ()).throw(
                SongMediaResponseError("expired", kind="MP3")
            ),
            sleeper=lambda delay: None,
        )

def test_candidate_paths_stay_under_configured_output_root(tmp_path: Path) -> None:
    song = _song("A/B", "C:D")
    mp3_path, lrc_path = candidate_output_paths(song, tmp_path)

    assert mp3_path.parent.parent == tmp_path.resolve()
    assert mp3_path.parent.name.startswith("A_B-C_D--netease-1-")
    assert mp3_path.name == "A_B-C_D.mp3"
    assert lrc_path.name == "A_B-C_D.lrc"


def test_same_title_artist_different_song_identity_never_share_cache_paths(
    tmp_path: Path,
) -> None:
    first = _song("??", "???", "netease", "109530")
    other_source = _song("??", "???", "qq", "109530")
    other_song_id = _song("??", "???", "netease", "different-id")

    first_paths = candidate_output_paths(first, tmp_path)
    source_paths = candidate_output_paths(other_source, tmp_path)
    song_id_paths = candidate_output_paths(other_song_id, tmp_path)

    assert first_paths[0].parent != source_paths[0].parent
    assert first_paths[0].parent != song_id_paths[0].parent
    assert source_paths[0].parent != song_id_paths[0].parent


def test_error_page_detection_uses_body_before_content_type() -> None:
    assert _looks_like_error_page(b"[00:01.000] lyric", "text/html", "LRC") is False
    assert _looks_like_error_page(b"ID3" + b"a" * 64, "text/html", "MP3") is False
    assert _looks_like_error_page(b"<!doctype html><title>Error</title>", "text/html", "LRC") is True
    assert _looks_like_error_page(b"error", "text/html", "MP3") is True
    assert _looks_like_error_page("获取失败".encode(), "text/plain", "MP3") is True


def test_validate_audio_file_requires_an_ffprobe_audio_stream(tmp_path: Path) -> None:
    audio_path = tmp_path / "song.mp3"
    audio_path.write_bytes(b"ID3" + b"a" * 2048)
    commands: list[list[str]] = []

    def audio_runner(command, **kwargs):
        commands.append(command)
        return SimpleNamespace(
            returncode=0,
            stdout=b'{"streams":[{"codec_type":"audio"}]}',
        )

    song_fetcher.validate_audio_file(audio_path, probe_runner=audio_runner)

    def no_audio_runner(command, **kwargs):
        return SimpleNamespace(returncode=0, stdout=b'{"streams":[]}')

    with pytest.raises(SongMediaResponseError, match="没有有效音轨"):
        song_fetcher.validate_audio_file(audio_path, probe_runner=no_audio_runner)

    assert "-select_streams" in commands[0]
    assert "a:0" in commands[0]


def test_ffprobe_invalid_json_is_a_local_non_retryable_error(tmp_path: Path) -> None:
    audio_path = tmp_path / "song.mp3"
    audio_path.write_bytes(b"ID3" + b"a" * 2048)

    def malformed_runner(command, **kwargs):
        return SimpleNamespace(returncode=0, stdout=b"not-json")

    with pytest.raises(SongFetchError, match="无法识别") as caught:
        song_fetcher.validate_audio_file(audio_path, probe_runner=malformed_runner)

    assert not isinstance(caught.value, SongRemoteError)

def test_incomplete_content_length_is_a_retryable_remote_error(tmp_path: Path) -> None:
    data = b"ID3" + b"a" * 2048
    response = _Response(data, "audio/mpeg")
    response.headers = SimpleNamespace(
        get_content_type=lambda: "audio/mpeg",
        get=lambda name: str(len(data) + 10) if name == "Content-Length" else None,
    )
    temp_path = tmp_path / "song.part"

    with pytest.raises(SongRemoteError, match="下载不完整"):
        song_fetcher.download_to_temp(
            "https://example.test/song.mp3",
            temp_path,
            "MP3",
            opener=lambda request, timeout: response,
        )

    assert not temp_path.exists()


def test_audio_lyric_coverage_rejects_preview(tmp_path: Path) -> None:
    audio_path = tmp_path / "preview.mp3"
    lrc_path = tmp_path / "full.lrc"
    audio_path.write_bytes(b"audio")
    lrc_path.write_text(
        "[00:01.00]第一句\n[04:40.00]最后一句\n",
        encoding="utf-8",
    )
    runner = lambda *args, **kwargs: SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"format": {"duration": "28.0"}}).encode(),
    )

    with pytest.raises(SongFetchError, match="试听片段"):
        song_fetcher.validate_audio_lyric_coverage(
            audio_path,
            lrc_path,
            probe_runner=runner,
        )


def test_audio_lyric_coverage_accepts_full_song(tmp_path: Path) -> None:
    audio_path = tmp_path / "full.mp3"
    lrc_path = tmp_path / "full.lrc"
    audio_path.write_bytes(b"audio")
    lrc_path.write_text(
        "[00:01.00]第一句\n[04:40.00]最后一句\n",
        encoding="utf-8",
    )
    runner = lambda *args, **kwargs: SimpleNamespace(
        returncode=0,
        stdout=json.dumps({"format": {"duration": "290.0"}}).encode(),
    )

    song_fetcher.validate_audio_lyric_coverage(
        audio_path,
        lrc_path,
        probe_runner=runner,
    )
