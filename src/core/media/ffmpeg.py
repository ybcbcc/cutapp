from __future__ import annotations

import importlib
import re
import subprocess
from pathlib import Path
from typing import List, Tuple


def get_ffmpeg_exe() -> str:
    mod = importlib.import_module("imageio_ffmpeg")
    return mod.get_ffmpeg_exe()


def get_ffprobe_exe() -> str:
    ffmpeg_path = Path(get_ffmpeg_exe())
    for name in ("ffprobe.exe", "ffprobe"):
        candidate = ffmpeg_path.with_name(name)
        if candidate.exists():
            return str(candidate)
    return "ffprobe"


def extract_frames(
    video_path: str,
    output_dir: str,
    interval_sec: float = 1.0,
    width: int = 640,
) -> List[Tuple[str, float]]:
    vp = Path(video_path)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    exec_path = get_ffmpeg_exe()
    fps_value = 1.0 / max(interval_sec, 1e-6)
    pattern = str(out / "frame_%05d.jpg")
    vf = f"fps={fps_value},scale={width}:-2"
    cmd = [exec_path, "-y", "-i", str(vp), "-vf", vf, "-q:v", "2", pattern]
    subprocess.run(cmd, check=True, capture_output=True)

    frames: List[Tuple[str, float]] = []
    index = 1
    while True:
        frame_path = out / f"frame_{index:05d}.jpg"
        if not frame_path.exists():
            break
        frames.append((str(frame_path), (index - 1) * interval_sec))
        index += 1
    return frames


def get_video_duration(video_path: str) -> float:
    ffprobe_path = get_ffprobe_exe()
    if ffprobe_path:
        cmd = [
            ffprobe_path,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            video_path,
        ]
        try:
            result = subprocess.run(cmd, capture_output=True, text=False, check=True)
            output = result.stdout.decode("utf-8", errors="ignore").strip()
            return float(output)
        except Exception:
            pass

    ffmpeg_path = get_ffmpeg_exe()
    result = subprocess.run([ffmpeg_path, "-i", video_path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False)
    stderr_text = result.stderr.decode("utf-8", errors="ignore")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", stderr_text)
    if match:
        hours, minutes, seconds = match.groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return 0.0


__all__ = [
    "extract_frames",
    "get_ffmpeg_exe",
    "get_ffprobe_exe",
    "get_video_duration",
]
