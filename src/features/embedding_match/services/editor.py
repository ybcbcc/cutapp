import subprocess
import json
import uuid
import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from core.media.ffmpeg import get_ffmpeg_exe, get_ffprobe_exe


def _ffprobe() -> str:
    return get_ffprobe_exe()


def duration_of(path: str) -> float:
    try:
        info = video_info(path)
        s_dur = float(info.get("stream_duration") or 0.0)
        f_dur = float(info.get("format_duration") or 0.0)
        nf = int(info.get("nb_read_frames") or info.get("nb_frames") or 0)
        afr = str(info.get("avg_frame_rate") or "")
        fps = 0.0
        if afr and "/" in afr:
            a, b = afr.split("/", 1)
            try:
                fps = float(a) / float(b) if float(b) != 0 else 0.0
            except Exception:
                fps = 0.0
        elif afr:
            try:
                fps = float(afr)
            except Exception:
                fps = 0.0

        if s_dur > 0.05 and s_dur < 60.0 * 60.0 * 6.0:
            return s_dur
        if nf > 0 and fps > 0:
            d = nf / fps
            if d > 0.05 and d < 60.0 * 60.0 * 6.0:
                return d
        if f_dur > 0.05 and f_dur < 60.0 * 60.0 * 6.0:
            return f_dur
        return 0.0
    except Exception:
        return 0.0


def video_info(path: str) -> Dict[str, Any]:
    cmd = [
        _ffprobe(),
        "-v", "error",
        "-count_frames",
        "-select_streams", "v:0",
        "-show_entries", "format=duration:stream=duration,duration_ts,start_time,nb_frames,nb_read_frames,r_frame_rate,avg_frame_rate,time_base",
        "-of", "json",
        path,
    ]
    out: Dict[str, Any] = {"path": path}
    try:
        r = subprocess.run(cmd, capture_output=True, text=False, check=True)
        raw = r.stdout.decode("utf-8", errors="ignore").strip()
        data = json.loads(raw) if raw else {}
        fmt = data.get("format") or {}
        streams = data.get("streams") or []
        st = streams[0] if streams else {}
        out["format_duration"] = float(fmt.get("duration") or 0.0)
        out["stream_duration"] = float(st.get("duration") or 0.0)
        out["duration_ts"] = int(st.get("duration_ts") or 0)
        out["start_time"] = str(st.get("start_time") or "")
        out["nb_frames"] = int(st.get("nb_frames") or 0)
        out["nb_read_frames"] = int(st.get("nb_read_frames") or 0)
        out["r_frame_rate"] = str(st.get("r_frame_rate") or "")
        out["avg_frame_rate"] = str(st.get("avg_frame_rate") or "")
        out["time_base"] = str(st.get("time_base") or "")
        return out
    except Exception as e:
        out["error"] = str(e)
        return out


def has_audio_stream(path: str) -> bool:
    cmd = [_ffprobe(), "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=index", "-of", "csv=p=0", path]
    try:
        r = subprocess.run(cmd, capture_output=True, text=False, check=True)
        out = r.stdout.decode("utf-8", errors="ignore").strip()
        return bool(out)
    except Exception:
        return False


def _atempo_chain(speed: float) -> List[float]:
    s = speed
    chain: List[float] = []
    while s > 2.0:
        chain.append(2.0)
        s /= 2.0
    while s < 0.5:
        chain.append(0.5)
        s /= 0.5
    chain.append(s)
    return chain


def make_segment(src: str, out: str, speed: float = 1.0, duration_limit: float = 0.0) -> Tuple[bool, str]:
    # Normalize every segment to the same video-only format so concat is reliable.
    vf = (
        f"setpts={(1.0/speed):.6f}*PTS,"
        "fps=30,"
        "scale=1920:1080:force_original_aspect_ratio=decrease,"
        "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,"
        "format=yuv420p"
    )
    ff = get_ffmpeg_exe()
    args = [ff, "-y", "-i", src, "-an", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"]
    if duration_limit > 0:
        args.extend(["-t", f"{duration_limit:.3f}"])
    args.append(out)
    r = subprocess.run(args, capture_output=True, text=False)
    ok = r.returncode == 0 and Path(out).exists()
    err = r.stderr.decode("utf-8", errors="ignore") if r.stderr else ""
    return ok, err


def concat_segments(seg_paths: List[str], out_path: str) -> Tuple[bool, str]:
    if not seg_paths:
        return False, "没有可用于拼接的片段"
    tmp = Path(out_path).with_suffix(".list.txt")
    tmp.write_text("\n".join([f"file '{Path(p).as_posix()}'" for p in seg_paths]), encoding="utf-8")
    ff = get_ffmpeg_exe()
    cmd = [
        ff, "-y", "-f", "concat", "-safe", "0", "-i", str(tmp),
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
        out_path
    ]
    r = subprocess.run(cmd, capture_output=True, text=False)
    ok = r.returncode == 0 and Path(out_path).exists()
    err = r.stderr.decode("utf-8", errors="ignore") if r.stderr else ""
    return ok, err


def trim_video_inplace(path: str, start: float, end: float) -> Tuple[bool, str, str, float]:
    p = Path(path)
    if not p.exists() or not p.is_file():
        return False, "文件不存在", "", 0.0
    start = float(start)
    end = float(end)
    if start < 0:
        start = 0.0
    if end <= start + 0.05:
        return False, "裁剪区间不合法", "", 0.0

    ff = get_ffmpeg_exe()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    tmp = p.with_name(f"{p.stem}.__trim_tmp__{uuid.uuid4().hex}{p.suffix}")
    backup = p.with_name(f"{p.name}.bak_{stamp}")

    args = [ff, "-y", "-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", str(p)]
    if has_audio_stream(str(p)):
        args.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k"])
    else:
        args.extend(["-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"])
    args.append(str(tmp))
    r = subprocess.run(args, capture_output=True, text=False)
    ok = r.returncode == 0 and tmp.exists()
    err = r.stderr.decode("utf-8", errors="ignore") if r.stderr else ""
    if not ok:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return False, err or "裁剪失败", "", 0.0

    new_d = duration_of(str(tmp))
    if new_d <= 0.05:
        try:
            tmp.unlink()
        except Exception:
            pass
        return False, "裁剪结果时长异常", "", 0.0

    try:
        p.replace(backup)
        tmp.replace(p)
    except Exception as e:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        try:
            if backup.exists() and not p.exists():
                backup.replace(p)
        except Exception:
            pass
        return False, str(e), "", 0.0

    return True, "", str(backup), float(new_d)
