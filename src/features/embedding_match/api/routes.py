import os
import shutil
import json
import uuid
import threading
import datetime
from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from typing import Any, List, Dict, Tuple
from urllib.parse import quote, unquote

from fastapi import APIRouter, File, Form, UploadFile
from fastapi.responses import JSONResponse, FileResponse
from core.paths import OUTPUT_ROOT

from ..services.matching import index_videos, LyricLine, embed_model_info
from ..services.editor import make_segment, concat_segments, duration_of, video_info, trim_video_inplace
from features.video_analysis.services.analyzer import analyze_video_vision
from ..services.semantic_analysis_service import analyze_line_queries, require_ark_lyrics_config
from ..services.tag_indexer import (
    TagIndexer,
    get_analysis_data_root,
    iter_analysis_json_files,
)

router = APIRouter()

_TAG_INDEXER = None
_MAX_SCOPED_TAG_INDEXERS = 4
_MAX_SCOPED_INDEX_DIRS = 12
_SCOPED_TAG_INDEXERS: OrderedDict[str, tuple[str, TagIndexer]] = OrderedDict()
_INDEX_LOCK = threading.RLock()
_TRIM_LOCK = threading.Lock()


def _analysis_files_for_videos(video_items: List[object]) -> List[Path]:
    paths: List[Path] = []
    seen: set[str] = set()
    for item in video_items:
        raw_path = str(getattr(item, "path", "") or "").strip()
        if not raw_path:
            continue
        video_path = Path(raw_path).resolve()
        filename = f"{video_path.stem}.json"
        candidates = [video_path.parent / "json" / filename]
        if video_path.parent.name.lower() == "video":
            candidates.insert(0, video_path.parent.parent / "json" / filename)
        analysis_path = next((path for path in candidates if path.is_file()), candidates[0])
        key = os.path.normcase(str(analysis_path.resolve()))
        if key not in seen:
            seen.add(key)
            paths.append(analysis_path)
    return paths


def _analysis_data_signature(paths: List[Path]) -> str:
    entries = []
    for path in paths:
        normalized = os.path.normcase(str(path.resolve()))
        try:
            stat = path.stat()
            entries.append(f"{normalized}\0{stat.st_size}\0{stat.st_mtime_ns}")
        except OSError:
            entries.append(f"{normalized}\0missing")
    return sha256("\n".join(entries).encode("utf-8")).hexdigest()


def _prune_scoped_index_dirs(active_key: str) -> None:
    cache_root = (OUTPUT_ROOT / "embedding_indexes").resolve()
    if not cache_root.is_dir():
        return
    entries = []
    for path in cache_root.iterdir():
        name = path.name
        if (
            not path.is_dir()
            or path.is_symlink()
            or len(name) != 16
            or any(character not in "0123456789abcdef" for character in name)
            or name == active_key
        ):
            continue
        try:
            entries.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    entries.sort(key=lambda item: item[0], reverse=True)
    keep_count = max(0, _MAX_SCOPED_INDEX_DIRS - 1)
    for _, path in entries[keep_count:]:
        try:
            resolved = path.resolve()
            if resolved.parent == cache_root:
                shutil.rmtree(resolved)
        except OSError:
            continue


def _clear_scoped_tag_indexers() -> None:
    with _INDEX_LOCK:
        _SCOPED_TAG_INDEXERS.clear()


class _ScopedVideoMap(dict):
    def __init__(self, values: Dict[str, object], analysis_files: List[Path]) -> None:
        super().__init__(values)
        self.analysis_files = analysis_files


def get_tag_indexer(data_paths: List[str | Path] | None = None):
    global _TAG_INDEXER
    if data_paths is None:
        with _INDEX_LOCK:
            if _TAG_INDEXER is None:
                _TAG_INDEXER = TagIndexer(index_dir=".")
                _TAG_INDEXER.build_index(str(get_analysis_data_root()))
            return _TAG_INDEXER

    resolved_by_key = {
        os.path.normcase(str(Path(path).resolve())): Path(path).resolve()
        for path in data_paths
    }
    paths = [resolved_by_key[key] for key in sorted(resolved_by_key)]
    signature = _analysis_data_signature(paths)
    with _INDEX_LOCK:
        model_name = str(embed_model_info().get("name") or "unknown")
        scope_payload = "\n".join(
            [model_name, *(os.path.normcase(str(path)) for path in paths)]
        )
        key = sha256(scope_payload.encode("utf-8")).hexdigest()[:16]
        cached_entry = _SCOPED_TAG_INDEXERS.get(key)
        if cached_entry is not None and cached_entry[0] == signature:
            _SCOPED_TAG_INDEXERS.move_to_end(key)
            return cached_entry[1]
        index_dir = OUTPUT_ROOT / "embedding_indexes" / key
        index_dir.mkdir(parents=True, exist_ok=True)
        indexer = TagIndexer(index_dir=str(index_dir))
        indexer.build_index(paths)
        _SCOPED_TAG_INDEXERS[key] = (signature, indexer)
        _SCOPED_TAG_INDEXERS.move_to_end(key)
        while len(_SCOPED_TAG_INDEXERS) > _MAX_SCOPED_TAG_INDEXERS:
            _SCOPED_TAG_INDEXERS.popitem(last=False)
        _prune_scoped_index_dirs(key)
        return indexer


def _collect_video_items(dir_path: str, selected_sources: List[str]) -> List:
    base = Path(dir_path)
    items = []
    if not selected_sources:
        return index_videos(dir_path, recursive=False)
    for src in selected_sources:
        if src == ".":
            items.extend(index_videos(str(base), recursive=False))
            continue
        sub = base / src
        if sub.exists():
            items.extend(index_videos(str(sub), recursive=True))
    return items


def _load_analysis_metadata() -> Tuple[Dict[str, Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    output_dir = get_analysis_data_root()
    by_path: Dict[str, Dict[str, Any]] = {}
    by_name: Dict[str, List[Dict[str, Any]]] = {}
    if not output_dir.exists():
        return by_path, by_name
    for json_path in iter_analysis_json_files(output_dir):
        try:
            content = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        file_path = str(content.get("file_path") or "").strip()
        if not file_path:
            continue
        entry = {
            "analysis_json": str(json_path),
            "duration": content.get("duration"),
        }
        try:
            key = str(Path(file_path).resolve())
        except Exception:
            key = file_path
        by_path[key] = entry
        by_name.setdefault(Path(file_path).name, []).append(entry)
    return by_path, by_name


def _analysis_json_path_for_video(video_path: Path) -> Path:
    return video_path.parent / "json" / f"{video_path.stem}.json"


def _match_by_queries(
    lines: List[Dict],
    line_queries: Dict[int, Dict[str, str]],
    video_map: Dict[str, object],
    exclude: set,
    top_k: int,
) -> Dict[int, Dict[str, object]]:
    indexer = get_tag_indexer(getattr(video_map, "analysis_files", None))
    out: Dict[int, Dict[str, object]] = {}
    for ln_data in lines:
        line_num = int(ln_data.get("line_num", 0))
        text = str(ln_data.get("text", ""))
        query_info = line_queries.get(line_num) or {"type": "emotion", "keyword": text}
        category = query_info["type"]
        keyword = query_info["keyword"]
        matched_items = []
        file_scores: Dict[str, float] = {}
        search_results = indexer.search(keyword, category=category, top_k=top_k)
        for _, score, files in search_results:
            for fpath in files:
                if fpath in exclude:
                    continue
                target_path = None
                if fpath in video_map:
                    target_path = fpath
                else:
                    fname = Path(fpath).name
                    for vp in video_map:
                        if Path(vp).name == fname:
                            target_path = vp
                            break
                if target_path:
                    file_scores[target_path] = max(file_scores.get(target_path, 0.0), score)
        for fpath, score in sorted(file_scores.items(), key=lambda x: x[1], reverse=True)[:top_k]:
            matched_items.append({
                "path": fpath,
                "name": Path(fpath).name,
                "score": float(score),
                "url": f"/api/embedding/video?path={quote(fpath)}"
            })
        out[line_num] = {"items": matched_items, "query": f"[{category}] {keyword}"}
    return out


@router.get("/api/embedding/check_ai")
def api_embedding_check_ai() -> JSONResponse:
    try:
        test_lines = [
            {"line_num": 1, "text": "我看过的最美的落日", "start_time": 0.0, "end_time": 2.0},
            {"line_num": 2, "text": "是你陪我看海的样子", "start_time": 2.0, "end_time": 4.0},
        ]
        queries, raw_data = analyze_line_queries(test_lines)
        return JSONResponse({
            "ok": True,
            "message": "AI 检测成功",
            "queries": queries,
            "raw_data": raw_data,
        })
    except RuntimeError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"ok": False, "error": str(e)})


@router.post("/api/embedding/upload_lyrics")
def api_embedding_upload_lyrics(file: UploadFile = File(...)) -> JSONResponse:
    data = file.file.read()
    payload = json.loads(data.decode("utf-8"))
    items = payload.get("lines") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return JSONResponse(status_code=400, content={"error": "歌词 JSON 必须是数组或包含 lines 数组"})

    passthrough_fields = (
        "original_line_num",
        "segment_type",
        "gap_type",
        "is_instrumental",
        "beat_count",
        "beat_times",
        "split_source",
        "bpm",
    )
    lines = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        start_time = float(item.get("start_time", 0.0))
        end_time = max(start_time, float(item.get("end_time", start_time)))
        normalized = {
            "line_num": int(item.get("line_num", index)),
            "text": str(item.get("text", "")),
            "start_time": start_time,
            "end_time": end_time,
        }
        for field in passthrough_fields:
            if field in item:
                normalized[field] = item[field]
        lines.append(normalized)

    tmp = Path.cwd() / "outputs" / "embedding" / f"embedding_lyrics_{uuid.uuid4().hex}.json"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(lines, ensure_ascii=False, indent=2), encoding="utf-8")
    return JSONResponse({"lines": lines})


@router.post("/api/embedding/list_sources")
def api_embedding_list_sources(dir: str = Form(...)) -> JSONResponse:
    base = Path(dir)
    if not base.exists() or not base.is_dir():
        return JSONResponse(status_code=400, content={"error": "目录不存在"})
    sources = []
    for p in base.iterdir():
        if p.is_dir():
            sources.append(p.name)
    has_video = any(p.is_file() and p.suffix.lower() in {".mp4", ".avi", ".mov"} for p in base.iterdir())
    if has_video:
        sources.insert(0, ".")
    return JSONResponse({"sources": sources})


@router.post("/api/embedding/list_videos")
def api_embedding_list_videos(dir: str = Form(...), sources_json: str = Form("[]")) -> JSONResponse:
    selected_sources = json.loads(sources_json)
    items = _collect_video_items(dir, selected_sources)
    meta_by_path, meta_by_name = _load_analysis_metadata()
    seen = set()
    payload = []
    for it in items:
        if it.path not in seen:
            seen.add(it.path)
            try:
                resolved_path = str(Path(it.path).resolve())
            except Exception:
                resolved_path = it.path
            meta = meta_by_path.get(resolved_path)
            if meta is None:
                name_matches = meta_by_name.get(Path(it.path).name) or []
                meta = name_matches[0] if len(name_matches) == 1 else None
            payload.append({
                "path": it.path,
                "name": Path(it.path).name,
                "description": it.description,
                "url": f"/api/embedding/video?path={quote(it.path)}",
                "duration": meta.get("duration") if isinstance(meta, dict) else None,
                "analysis_json": meta.get("analysis_json") if isinstance(meta, dict) else None,
            })
    return JSONResponse({"count": len(payload), "items": payload})


@router.post("/api/embedding/match")
def api_embedding_match(
    dir: str = Form(...),
    k: int = Form(3),
    lines_json: str = Form(...),
    exclude_json: str = Form("[]"),
    sources_json: str = Form("[]"),
) -> JSONResponse:
    try:
        selected_sources = json.loads(sources_json)
        items = _collect_video_items(dir, selected_sources)
        if not items:
            return JSONResponse(status_code=400, content={"error": "未找到可用视频素材"})
        exclude = set(json.loads(exclude_json or "[]"))
        video_map = _ScopedVideoMap(
            {it.path: it for it in items},
            _analysis_files_for_videos(items),
        )
        lines = json.loads(lines_json)
        if not lines:
            return JSONResponse(status_code=400, content={"error": "歌词内容为空"})
        queries, raw_data = analyze_line_queries(lines)
        out = _match_by_queries(lines, queries, video_map, exclude, int(k))

        return JSONResponse({"matches": out, "raw_data": raw_data})
    except RuntimeError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/api/embedding/match_line")
def api_embedding_match_line(
    dir: str = Form(...),
    k: int = Form(3),
    text: str = Form(...),
    exclude_json: str = Form("[]"),
    sources_json: str = Form("[]"),
    lines_json: str = Form("[]"),
    query: str = Form(None),
) -> JSONResponse:
    try:
        selected_sources = json.loads(sources_json)
        items = _collect_video_items(dir, selected_sources)
        if not items:
            return JSONResponse(status_code=400, content={"error": "未找到可用视频素材"})
        exclude = set(json.loads(exclude_json or "[]"))
        video_map = _ScopedVideoMap(
            {it.path: it for it in items},
            _analysis_files_for_videos(items),
        )
        
        # 使用传入的 lines_json 作为上下文
        all_lines = json.loads(lines_json or "[]")
        if not all_lines:
            all_lines = [{"line_num": 1, "text": text, "start_time": 0.0, "end_time": 1.0}]
            target_line_num = 1
        else:
            target_line_num = -1
            for ln in all_lines:
                if str(ln.get("text", "")).strip() == text.strip():
                    target_line_num = int(ln.get("line_num", 0))
                    break
            if target_line_num == -1:
                target_line_num = max([int(l.get("line_num", 0)) for l in all_lines] + [0]) + 1
                all_lines.append({"line_num": target_line_num, "text": text, "start_time": 0.0, "end_time": 1.0})

        raw_data = {}
        if query:
            # 手动调整模式：不走 AI，直接解析 query
            category = "emotion"
            keyword = query.strip()
            if keyword.startswith("[") and "]" in keyword:
                idx = keyword.find("]")
                cat_part = keyword[1:idx].lower()
                if cat_part in {"object", "action", "emotion"}:
                    category = cat_part
                    keyword = keyword[idx+1:].strip()
            
            queries = {target_line_num: {"type": category, "keyword": keyword}}
            raw_data = {"note": "Manual query used", "query": query}
        else:
            # AI 模式
            queries, raw_data = analyze_line_queries(all_lines)

        out = _match_by_queries(all_lines, queries, video_map, exclude, int(k))

        
        payload = out.get(target_line_num) or {"items": [], "query": f"[emotion] {text}"}
        payload["raw_data"] = raw_data
        return JSONResponse(payload)
    except RuntimeError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/embedding/video")
def api_embedding_video(path: str) -> FileResponse:
    rp = unquote(path)
    ext = Path(rp).suffix.lower()
    mt = "video/mp4" if ext == ".mp4" else ("video/x-msvideo" if ext == ".avi" else "video/quicktime")
    return FileResponse(rp, media_type=mt)


@router.get("/api/embedding/file")
def api_embedding_file(path: str) -> FileResponse:
    rp = unquote(path)
    return FileResponse(rp)


@router.post("/api/embedding/compose")
def api_embedding_compose(selections_json: str = Form(...), lines_json: str = Form(...)) -> JSONResponse:
    sels = json.loads(selections_json)
    lines = json.loads(lines_json)
    work = Path.cwd() / "outputs" / "compose" / ("embedding_ui_" + uuid.uuid4().hex)
    work.mkdir(parents=True, exist_ok=True)
    segs: List[str] = []
    line_errors: List[str] = []
    log_path = work / "compose_debug.log"
    src_info_cache: Dict[str, Dict[str, Any]] = {}
    def _log(msg: str) -> None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8", errors="ignore") as f:
                f.write(msg.rstrip() + "\n")
        except Exception:
            pass
    _log("compose_start")
    for it in lines:
        ln = LyricLine(int(it.get("line_num", 0)), str(it.get("text", "")), float(it.get("start_time", 0.0)), float(it.get("end_time", 0.0)))
        req_dur = max(0.1, ln.end_time - ln.start_time)
        arr = sels.get(str(ln.line_num)) or sels.get(int(ln.line_num)) or []
        if not arr:
            line_errors.append(f"第 {ln.line_num} 行未选择素材，无法拼接")
            _log(f"line={ln.line_num} status=skip reason=no_selection req_dur={req_dur:.3f} text={ln.text}")
            continue
        src_durs = [duration_of(p) for p in arr]
        total_src = sum(src_durs)
        if total_src <= 0:
            line_errors.append(f"第 {ln.line_num} 行素材时长读取失败")
            _log(f"line={ln.line_num} status=skip reason=duration_failed req_dur={req_dur:.3f} total_src={total_src:.3f} text={ln.text}")
            continue
        ratio = total_src / req_dur
        speed = 1.0
        mode = "scale"
        if ratio < 0.75:
            speed = 0.75
            mode = "scale"
        elif ratio <= 1.25:
            speed = ratio
            mode = "scale"
        else:
            speed = 1.25
            mode = "crop"
        cur_filled = 0.0
        chain: List[str] = []
        expected_total = 0.0
        actual_total = 0.0
        _log(f"line={ln.line_num} req_dur={req_dur:.3f} total_src={total_src:.3f} ratio={ratio:.6f} mode={mode} speed={speed:.6f} text={ln.text}")
        for i, p in enumerate(arr):
            outp = work / f"seg_{ln.line_num}_{i}.mp4"
            src_d = src_durs[i] if i < len(src_durs) else duration_of(p)
            p_key = str(Path(p).resolve()) if p else str(p)
            sinfo = src_info_cache.get(p_key)
            if sinfo is None:
                sinfo = video_info(p)
                src_info_cache[p_key] = sinfo
            _log(
                f"  srcinfo seg={i+1} src={Path(p).name} src_d={src_d:.3f} "
                f"f_dur={float(sinfo.get('format_duration') or 0.0):.3f} s_dur={float(sinfo.get('stream_duration') or 0.0):.3f} "
                f"nf={int(sinfo.get('nb_frames') or 0)} nrf={int(sinfo.get('nb_read_frames') or 0)} "
                f"rfr={sinfo.get('r_frame_rate','')} afr={sinfo.get('avg_frame_rate','')} tb={sinfo.get('time_base','')} "
                f"dts={int(sinfo.get('duration_ts') or 0)} st={sinfo.get('start_time','')}"
            )
            if mode == "scale":
                ok, err = make_segment(p, str(outp), speed=speed)
                if ok:
                    chain.append(str(outp))
                    out_d = duration_of(str(outp))
                    info = video_info(str(outp))
                    expected = (src_d / speed) if speed > 0 else 0.0
                    expected_total += expected
                    actual_total += out_d
                    _log(
                        f"  seg={i+1} src={Path(p).name} src_d={src_d:.3f} expected={expected:.3f} out_d={out_d:.3f} "
                        f"nf={info.get('nb_frames',0)} afr={info.get('avg_frame_rate','')} sdur={float(info.get('stream_duration') or 0.0):.3f} ok=1"
                    )
                else:
                    line_errors.append(f"第 {ln.line_num} 行第 {i + 1} 段生成失败: {Path(p).name} | {err[:180]}")
                    _log(f"  seg={i+1} src={Path(p).name} src_d={src_d:.3f} ok=0 err={err.replace(chr(10),' ')[:800]}")
            else:
                remaining = req_dur - cur_filled
                if remaining <= 0.001:
                    break
                out_d = src_d / speed
                take = min(out_d, remaining)
                ok, err = make_segment(p, str(outp), speed=speed, duration_limit=take)
                if ok:
                    chain.append(str(outp))
                    cur_filled += take
                    seg_out_d = duration_of(str(outp))
                    info = video_info(str(outp))
                    expected_total += take
                    actual_total += seg_out_d
                    _log(
                        f"  seg={i+1} src={Path(p).name} src_d={src_d:.3f} take={take:.3f} out_d={seg_out_d:.3f} "
                        f"nf={info.get('nb_frames',0)} afr={info.get('avg_frame_rate','')} sdur={float(info.get('stream_duration') or 0.0):.3f} ok=1"
                    )
                else:
                    line_errors.append(f"第 {ln.line_num} 行第 {i + 1} 段生成失败: {Path(p).name} | {err[:180]}")
                    _log(f"  seg={i+1} src={Path(p).name} src_d={src_d:.3f} take={take:.3f} ok=0 err={err.replace(chr(10),' ')[:800]}")
        if not chain:
            line_errors.append(f"第 {ln.line_num} 行没有成功生成任何片段")
            _log(f"line={ln.line_num} status=fail reason=no_segments expected_total={expected_total:.3f} actual_total={actual_total:.3f}")
            continue
        _log(f"line={ln.line_num} status=ok expected_total={expected_total:.3f} actual_total={actual_total:.3f} loss={(expected_total-actual_total):.3f}")
        segs.extend(chain)
    if line_errors:
        return JSONResponse(
            status_code=400,
            content={
                "error": "；".join(line_errors[:8]),
                "details": line_errors,
                "log_path": str(log_path),
                "log_url": f"/api/embedding/file?path={quote(str(log_path))}",
            },
        )
    if not segs:
        return JSONResponse(
            status_code=400,
            content={
                "error": "没有可用片段，无法拼接",
                "log_path": str(log_path),
                "log_url": f"/api/embedding/file?path={quote(str(log_path))}",
            },
        )
    outv = Path.cwd() / "outputs" / "compose" / f"embedding_ui_final_{uuid.uuid4().hex}.mp4"
    list_path = outv.with_suffix(".list.txt")
    ok, err = concat_segments(segs, str(outv))
    try:
        s = err or ""
        keys = (
            "non-monotonous",
            "dropp",
            "dup",
            "past duration",
            "invalid",
            "timestamp",
            "dts",
            "pts",
            "corrupt",
            "error",
            "impossible",
            "no such file",
            "could not",
            "error opening",
            "failed",
        )
        picked = []
        for line in s.splitlines():
            l = line.lower()
            if any(k in l for k in keys):
                picked.append(line.strip())
                if len(picked) >= 120:
                    break
        if picked:
            _log(f"concat_warn {(' | '.join(picked))[:1800]}")
        else:
            head = s.replace(chr(10), " ")[:900]
            tail = s.replace(chr(10), " ")[-900:] if len(s) > 900 else ""
            _log(f"concat_stderr_len={len(s)} head={head}")
            if tail:
                _log(f"concat_stderr_tail={tail}")
        try:
            if list_path.exists():
                list_lines = list_path.read_text(encoding="utf-8", errors="ignore").splitlines()
                _log(f"concat_list_path={str(list_path)} lines={len(list_lines)} last={list_lines[-1] if list_lines else ''}")
            else:
                _log(f"concat_list_path={str(list_path)} missing=1")
        except Exception:
            pass
    except Exception:
        pass
    if not ok:
        _log(f"compose_fail err={err.replace(chr(10),' ')[:1200]}")
        return JSONResponse(
            status_code=500,
            content={
                "error": err,
                "log_path": str(log_path),
                "log_url": f"/api/embedding/file?path={quote(str(log_path))}",
                "list_path": str(list_path),
                "list_url": f"/api/embedding/file?path={quote(str(list_path))}",
            },
        )
    final_d = duration_of(str(outv))
    finfo = video_info(str(outv))
    _log(
        f"compose_done seg_count={len(segs)} final_duration={final_d:.3f} "
        f"nf={finfo.get('nb_frames',0)} afr={finfo.get('avg_frame_rate','')} sdur={float(finfo.get('stream_duration') or 0.0):.3f} "
        f"out={str(outv)}"
    )
    return JSONResponse({
        "url": f"/api/embedding/file?path={quote(str(outv))}",
        "path": str(outv),
        "log_path": str(log_path),
        "log_url": f"/api/embedding/file?path={quote(str(log_path))}",
        "list_path": str(list_path),
        "list_url": f"/api/embedding/file?path={quote(str(list_path))}",
        "final_duration": final_d,
    })


@router.get("/api/embedding/model")
def api_embedding_model() -> JSONResponse:
    info = embed_model_info()
    return JSONResponse(info)


@router.get("/api/embedding/duration")
def api_embedding_duration(path: str) -> JSONResponse:
    rp = unquote(path)
    d = duration_of(rp)
    return JSONResponse({"duration": d})


@router.post("/api/embedding/delete_video")
def api_embedding_delete_video(path: str = Form(...)) -> JSONResponse:
    p = Path(path)
    if p.exists() and p.is_file():
        try:
            deleted_jsons: List[str] = []
            candidate_jsons = []
            primary_json = _analysis_json_path_for_video(p)
            if primary_json.exists():
                candidate_jsons.append(primary_json)
            resolved_video = str(p.resolve())
            for json_path in candidate_jsons:
                should_delete = False
                try:
                    content = json.loads(json_path.read_text(encoding="utf-8"))
                    mapped_video = content.get("file_path")
                    if mapped_video:
                        should_delete = str(Path(mapped_video).resolve()) == resolved_video
                    else:
                        should_delete = True
                except Exception:
                    should_delete = True
                if should_delete and json_path.exists():
                    json_path.unlink()
                    deleted_jsons.append(str(json_path))
            p.unlink()
            new_indexer = TagIndexer(index_dir=".")
            new_indexer.build_index(str(get_analysis_data_root()))
            global _TAG_INDEXER
            _TAG_INDEXER = new_indexer
            _clear_scoped_tag_indexers()
            return JSONResponse({"status": "ok", "deleted_jsons": deleted_jsons})
        except Exception as e:
            return JSONResponse(status_code=500, content={"error": str(e)})
    return JSONResponse(status_code=404, content={"error": "文件不存在"})


@router.post("/api/embedding/trim_video")
def api_embedding_trim_video(
    path: str = Form(...),
    start: float = Form(...),
    end: float = Form(...),
    interval: float = Form(0.5),
) -> JSONResponse:
    ai_config = require_ark_lyrics_config()
    model_id = ai_config.model_id
    api_key = ai_config.api_key
    vp = Path(path)
    if not vp.exists() or not vp.is_file():
        return JSONResponse(status_code=404, content={"error": "文件不存在"})
    if vp.suffix.lower() not in {".mp4", ".avi", ".mov"}:
        return JSONResponse(status_code=400, content={"error": "仅支持MP4/AVI/MOV"})

    with _TRIM_LOCK:
        ok, err, backup_path, new_duration = trim_video_inplace(str(vp), float(start), float(end))
        if not ok:
            return JSONResponse(status_code=400, content={"error": err or "裁剪失败"})

        try:
            vision_interval = float(interval) if interval and float(interval) > 0 else 0.5
        except Exception:
            vision_interval = 0.5
        try:
            analysis = analyze_video_vision(
                str(vp),
                model_id,
                api_key,
                ai_config.base_url,
                ai_config.protocol,
                interval=vision_interval,
            )
        except Exception as e:
            return JSONResponse(status_code=500, content={"error": f"裁剪成功但重分析失败: {str(e)}", "backup_path": backup_path})

        analysis["file_path"] = str(vp.resolve())
        output_dir = get_analysis_data_root()
        output_dir.mkdir(parents=True, exist_ok=True)
        analysis_json = _analysis_json_path_for_video(vp)
        analysis_json.parent.mkdir(parents=True, exist_ok=True)
        json_backup = ""
        if analysis_json.exists():
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            bak = analysis_json.with_name(f"{analysis_json.name}.bak_{stamp}")
            try:
                analysis_json.replace(bak)
                json_backup = str(bak)
            except Exception:
                json_backup = ""
        try:
            analysis_json.write_text(json.dumps(analysis, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            return JSONResponse(status_code=500, content={"error": f"裁剪成功但写入语义文件失败: {str(e)}", "backup_path": backup_path, "json_backup": json_backup})

        try:
            new_indexer = TagIndexer(index_dir=".")
            new_indexer.build_index(str(output_dir))
            global _TAG_INDEXER
            _TAG_INDEXER = new_indexer
            _clear_scoped_tag_indexers()
        except Exception as e:
            return JSONResponse(status_code=500, content={"error": f"裁剪成功但更新索引失败: {str(e)}", "backup_path": backup_path, "analysis_json": str(analysis_json)})

        return JSONResponse({
            "ok": True,
            "path": str(vp),
            "backup_path": backup_path,
            "duration": float(new_duration),
            "analysis_json": str(analysis_json),
            "json_backup": json_backup,
            "message": "裁剪成功，语义文件已更新，索引已更新",
        })
