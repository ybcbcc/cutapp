from typing import Optional, List, Dict
from pathlib import Path
import uuid
import subprocess
from urllib.parse import quote
from fastapi import APIRouter, UploadFile, File, Form
from fastapi.responses import JSONResponse, FileResponse
from ..services.aligner import align, model_dir
from ..services.hybrid_aligner import align_lrc
from ..services.vocal_separator import VocalSeparationError, separate_vocals
from ..services.beat_gap_filler import (
    DEFAULT_BEATS_PER_SEGMENT,
    DEFAULT_MIN_GAP_SECONDS,
    build_instrumental_timeline,
)
from ..services.song_fetcher import (
    LRC_TIMESTAMP_TEXT_RE,
    SONG_DOWNLOAD_ROOT,
    SongFetchError,
    decode_lrc_bytes,
    download_candidate_with_retry,
    extract_plain_lyrics,
    ranked_songs,
    read_lrc_plain_lyrics,
    resolve_candidate,
    search_all,
    song_score,
)
from core.fs.jsonio import atomic_write_json
from core.fs.path_safety import is_subpath
from core.media.ffmpeg import get_ffmpeg_exe

router = APIRouter()


def convert_mp3_path_to_wav_bytes(mp3_path: str | Path) -> bytes:
    source_path = Path(mp3_path).resolve()
    if not source_path.is_file():
        raise SongFetchError("MP3 文件不存在")
    wav_path = source_path.with_name(f".{source_path.stem}.{uuid.uuid4().hex}.align.wav")
    try:
        cmd = [
            get_ffmpeg_exe(),
            "-y",
            "-i",
            str(source_path),
            "-ar",
            "16000",
            "-ac",
            "1",
            str(wav_path),
        ]
        subprocess.run(cmd, check=True, capture_output=True)
        return wav_path.read_bytes()
    finally:
        wav_path.unlink(missing_ok=True)


def _downloaded_file_url(path: Path) -> str:
    return f"/api/song/downloaded_file?path={quote(str(path.resolve()))}"


def _lyrics_from_upload(data: bytes, filename: str | None) -> str:
    content, _lrc_bytes = _alignment_input_from_upload(data, filename)
    return content


def _alignment_input_from_upload(
    data: bytes,
    filename: str | None,
) -> tuple[str, bytes | None]:
    decoded = decode_lrc_bytes(data)
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".lrc" or LRC_TIMESTAMP_TEXT_RE.search(decoded):
        return extract_plain_lyrics(decoded), data
    return decoded.strip(), None


def build_alignment_payload(
    wav_bytes: bytes,
    lyrics_text: str,
    *,
    lrc_bytes: bytes | None = None,
    vocal_wav_bytes: bytes | None = None,
    fill_instrumental: bool = True,
    min_gap_seconds: float = DEFAULT_MIN_GAP_SECONDS,
    beats_per_segment: int = DEFAULT_BEATS_PER_SEGMENT,
    include_outro: bool = True,
) -> Dict[str, object]:
    alignment_summary: dict[str, object] | None = None
    if lrc_bytes is not None:
        hybrid = align_lrc(wav_bytes, lrc_bytes, vocal_wav_bytes=vocal_wav_bytes)
        aligned_lines = hybrid.aligned_lines
        alignment_summary = hybrid.public_summary()
    else:
        aligned_lines = align(wav_bytes, lyrics_text)
    timeline = build_instrumental_timeline(
        aligned_lines,
        wav_bytes,
        enabled=fill_instrumental,
        min_gap_seconds=min_gap_seconds,
        beats_per_segment=beats_per_segment,
        include_outro=include_outro,
    )
    payload: Dict[str, object] = {"lines": timeline.lines, "coverage": timeline.coverage}
    if alignment_summary is not None:
        payload["alignment"] = alignment_summary
    return payload


@router.post("/api/song/align")
async def api_song_align(
    wav: Optional[UploadFile] = File(None),
    mp3: Optional[UploadFile] = File(None),
    txt: Optional[UploadFile] = File(None),
    lyrics: Optional[str] = Form(None),
    export: Optional[bool] = Form(False),
    fill_instrumental: bool = Form(True),
    min_gap_seconds: float = Form(DEFAULT_MIN_GAP_SECONDS),
    beats_per_segment: int = Form(DEFAULT_BEATS_PER_SEGMENT),
    include_outro: bool = Form(True),
) -> JSONResponse:
    if not wav and not mp3 and not lyrics and not txt:
        return JSONResponse(status_code=400, content={"error": "缺少音频或歌词输入"})
    wav_bytes = await wav.read() if wav else None
    if (mp3 is not None) and (wav_bytes is None):
        data = await mp3.read()
        work = Path.cwd() / "outputs" / "lyrics"
        work.mkdir(parents=True, exist_ok=True)
        mp3p = work / f"song_align_{uuid.uuid4().hex}.mp3"
        wavp = work / f"song_align_{uuid.uuid4().hex}.wav"
        mp3p.write_bytes(data)
        exe = get_ffmpeg_exe()
        cmd = [exe, "-y", "-i", str(mp3p), "-ar", "16000", "-ac", "1", str(wavp)]
        subprocess.run(cmd, check=True, capture_output=True)
        wav_bytes = wavp.read_bytes()
    lrc_bytes: bytes | None = None
    if txt:
        try:
            content, lrc_bytes = _alignment_input_from_upload(await txt.read(), txt.filename)
        except SongFetchError as exc:
            return JSONResponse(status_code=400, content={"error": str(exc)})
    else:
        content = (lyrics or "").strip()
        if content and LRC_TIMESTAMP_TEXT_RE.search(content):
            lrc_bytes = content.encode("utf-8")
            try:
                content = extract_plain_lyrics(content)
            except SongFetchError as exc:
                return JSONResponse(status_code=400, content={"error": str(exc)})
    if not content:
        return JSONResponse(status_code=400, content={"error": "歌词内容为空"})
    resp = build_alignment_payload(
        wav_bytes or b"",
        content,
        lrc_bytes=lrc_bytes,
        fill_instrumental=fill_instrumental,
        min_gap_seconds=min_gap_seconds,
        beats_per_segment=beats_per_segment,
        include_outro=include_outro,
    )
    if export:
        outdir = Path.cwd() / "outputs" / "lyrics"
        outdir.mkdir(parents=True, exist_ok=True)
        outp = outdir / f"song_align_{uuid.uuid4().hex}.json"
        outp.write_text(
            __import__("json").dumps(resp["lines"], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        resp["path"] = str(outp)
        resp["url"] = f"/api/song/file?path={str(outp)}"
    return JSONResponse(resp)


@router.post("/api/song/search")
def api_song_search(
    query: str = Form(...),
    artist: Optional[str] = Form(None),
    source: str = Form("auto"),
    limit: int = Form(20),
    timeout: float = Form(20.0),
) -> JSONResponse:
    try:
        clean_query = str(query or "").strip()
        clean_artist = str(artist or "").strip() or None
        songs, errors = search_all(
            clean_query,
            source=source,
            timeout=timeout,
        )
        ranked = ranked_songs(songs, clean_query, clean_artist)
        max_items = min(50, max(1, int(limit)))
        items = [
            song.to_public_dict(score=song_score(song, clean_query, clean_artist))
            for song in ranked[:max_items]
        ]
        return JSONResponse(
            {
                "query": clean_query,
                "artist": clean_artist,
                "source": source,
                "items": items,
                "errors": errors,
            }
        )
    except SongFetchError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})


@router.post("/api/song/download_align")
def api_song_download_align(
    query: str = Form(...),
    source: str = Form(...),
    song_id: str = Form(...),
    artist: Optional[str] = Form(None),
    overwrite: bool = Form(False),
    timeout: float = Form(60.0),
    fill_instrumental: bool = Form(True),
    min_gap_seconds: float = Form(DEFAULT_MIN_GAP_SECONDS),
    beats_per_segment: int = Form(DEFAULT_BEATS_PER_SEGMENT),
    include_outro: bool = Form(True),
) -> JSONResponse:
    try:
        clean_artist = str(artist or "").strip() or None
        candidate = resolve_candidate(
            query=str(query or "").strip(),
            artist=clean_artist,
            source=source,
            song_id=song_id,
            timeout=timeout,
        )
        downloaded = download_candidate_with_retry(
            candidate,
            timeout=timeout,
            overwrite=overwrite,
        )
        lrc_bytes = downloaded.lrc_path.read_bytes()
        lyrics_text = read_lrc_plain_lyrics(downloaded.lrc_path)
        wav_bytes = convert_mp3_path_to_wav_bytes(downloaded.mp3_path)
        vocal_wav_bytes = None
        separation_warning = None
        separation_engine = "original_mix_fallback"
        try:
            vocal_result = separate_vocals(downloaded.mp3_path)
            vocal_wav_bytes = vocal_result.path.read_bytes()
            separation_engine = vocal_result.engine
        except (OSError, VocalSeparationError) as exc:
            separation_warning = str(exc)
        response = build_alignment_payload(
            wav_bytes,
            lyrics_text,
            lrc_bytes=lrc_bytes,
            vocal_wav_bytes=vocal_wav_bytes,
            fill_instrumental=fill_instrumental,
            min_gap_seconds=min_gap_seconds,
            beats_per_segment=beats_per_segment,
            include_outro=include_outro,
        )
        alignment = response.setdefault("alignment", {})
        if isinstance(alignment, dict):
            alignment["vocal_separation"] = separation_engine
            if separation_warning:
                warnings = list(alignment.get("warnings") or [])
                warnings.append(separation_warning)
                alignment["warnings"] = warnings
        timeline_path = downloaded.mp3_path.with_suffix(".timeline.json")
        atomic_write_json(timeline_path, response["lines"])
        response["download"] = {
            **candidate.to_public_dict(),
            "mp3_path": str(downloaded.mp3_path),
            "lrc_path": str(downloaded.lrc_path),
            "timeline_path": str(timeline_path),
            "mp3_url": _downloaded_file_url(downloaded.mp3_path),
            "lrc_url": _downloaded_file_url(downloaded.lrc_path),
            "timeline_url": _downloaded_file_url(timeline_path),
            "mp3_size": downloaded.mp3_size,
            "lrc_size": downloaded.lrc_size,
            "reused": downloaded.reused,
        }
        return JSONResponse(response)
    except SongFetchError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="ignore")[-500:] if exc.stderr else str(exc)
        return JSONResponse(status_code=500, content={"error": f"音频转换失败: {detail}"})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"error": str(exc)})


@router.get("/api/song/downloaded_file")
def api_song_downloaded_file(path: str):
    try:
        requested = Path(path).resolve()
        root = SONG_DOWNLOAD_ROOT.resolve()
        if not is_subpath(requested, root):
            return JSONResponse(status_code=403, content={"error": "只能访问歌曲下载目录中的文件"})
        if not requested.is_file() or requested.suffix.lower() not in {".mp3", ".lrc", ".json"}:
            return JSONResponse(status_code=404, content={"error": "文件不存在"})
        media_types = {
            ".mp3": "audio/mpeg",
            ".lrc": "text/plain; charset=utf-8",
            ".json": "application/json",
        }
        return FileResponse(requested, media_type=media_types[requested.suffix.lower()], filename=requested.name)
    except Exception as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})


@router.get("/api/song/model")
def api_song_model() -> JSONResponse:
    return JSONResponse({"model": "wav2vec2-ctc+torchaudio.forced_align", "status": "ok", "path": model_dir()})

@router.post("/api/song/align_inputs")
async def api_song_align_inputs(
    dir: str = Form(...),
    fill_instrumental: bool = Form(True),
    min_gap_seconds: float = Form(DEFAULT_MIN_GAP_SECONDS),
    beats_per_segment: int = Form(DEFAULT_BEATS_PER_SEGMENT),
    include_outro: bool = Form(True),
) -> JSONResponse:
    base = Path(dir)
    if not base.exists() or not base.is_dir():
        return JSONResponse(status_code=400, content={"error": "目录不存在"})
    out = {}
    coverage = {}
    for p in base.iterdir():
        if p.suffix.lower() == ".wav":
            txtp = p.with_suffix(".txt")
            if not txtp.exists():
                continue
            wav_bytes = p.read_bytes()
            content = txtp.read_text(encoding="utf-8", errors="ignore")
            payload = build_alignment_payload(
                wav_bytes,
                content,
                fill_instrumental=fill_instrumental,
                min_gap_seconds=min_gap_seconds,
                beats_per_segment=beats_per_segment,
                include_outro=include_outro,
            )
            out[p.stem] = payload["lines"]
            coverage[p.stem] = payload["coverage"]
    return JSONResponse({"results": out, "coverage": coverage})


@router.get("/api/song/file")
def api_song_file(path: str) -> FileResponse:
    return FileResponse(path, media_type="application/json")


__all__ = [
    "api_song_align",
    "api_song_download_align",
    "api_song_downloaded_file",
    "api_song_search",
    "api_song_align_inputs",
    "api_song_file",
    "api_song_model",
    "build_alignment_payload",
    "convert_mp3_path_to_wav_bytes",
    "router",
]
