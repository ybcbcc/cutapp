
import os
from pathlib import Path
from typing import Any, Dict, List
import ffmpeg

from core.constants import VIDEO_EXTENSIONS
from core.fs.video_scanner import scan_video_files
from core.media.ffmpeg import get_ffmpeg_exe

os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

ffmpeg_path = get_ffmpeg_exe()
if ffmpeg_path:
    ffmpeg_dir = os.path.dirname(ffmpeg_path)
    os.environ["PATH"] += os.pathsep + ffmpeg_dir

try:
    from transnetv2_pytorch import TransNetV2
    MODEL_AVAILABLE = True
except ImportError:
    MODEL_AVAILABLE = False
    print("TransNetV2 not found")


def get_video_files(folder_path: str) -> List[Path]:
    """Recursively find video files while skipping output folders."""
    return scan_video_files(
        folder_path,
        extensions=VIDEO_EXTENSIONS,
        exclude_dir_names={"output"},
        resolve=False,
        sort=False,
    )

def split_video(video_path: str, scenes: List[Dict[str, Any]], output_dir: Path, base_name: str, start_idx: int) -> int:
    current_idx = start_idx
    output_dir.mkdir(parents=True, exist_ok=True)

    for scene in scenes:
        try:
            start_time = float(scene["start_time"])
            end_time = float(scene["end_time"])
        except Exception:
            print(f"Skipping invalid scene: {scene}")
            continue

        if end_time <= start_time:
            print(f"Skipping invalid interval: {start_time}-{end_time}")
            continue

        duration = end_time - start_time
        if duration < 0.1:
            print(f"Skipping too short segment: {duration:.3f}s")
            continue

        output_filename = f"{base_name}-{current_idx:04d}.mp4"
        output_path = output_dir / output_filename

        try:
            (
                ffmpeg
                .input(str(video_path), ss=start_time, t=duration)
                .output(str(output_path), vcodec="libx264", acodec="aac", preset="ultrafast", crf=23, loglevel="error")
                .overwrite_output()
                .run()
            )
            print(f"Generated: {output_path} ({duration:.2f}s)")
            current_idx += 1
        except ffmpeg.Error as e:
            print(f"Error splitting {video_path} at {start_time}: {e}")

    return current_idx

def process_folder(folder_path: str) -> dict:
    if not MODEL_AVAILABLE:
        return {"status": "error", "message": "TransNetV2 module not installed or failed to load."}
        
    folder = Path(folder_path)
    if not folder.exists():
        return {"status": "error", "message": f"Folder not found: {folder_path}"}
        
    # Output folder
    output_dir = folder / "output"
    if not output_dir.exists():
        output_dir.mkdir(parents=True, exist_ok=True)
        
    # Base name from folder name
    folder_name = folder.name
    
    videos = get_video_files(str(folder))
    print(f"Found {len(videos)} videos in {folder_path}")
    
    if not videos:
        return {"status": "warning", "message": f"No video files found in {folder_path}. Extensions checked: {VIDEO_EXTENSIONS}"}
        
    # Initialize model
    print("Loading TransNetV2 model...")
    model = TransNetV2()
    
    global_idx = 1
    processed_count = 0
    
    for video in videos:
        if "output" in video.parts:
            continue

        print(f"Processing: {video}")
        try:
            video_path_str = str(video)
            scenes = model.detect_scenes(video_path_str, threshold=0.5)
            if scenes:
                global_idx = split_video(video_path_str, scenes, output_dir, folder_name, global_idx)
                processed_count += 1
            else:
                print(f"No scenes detected in {video}")
                
        except Exception as e:
            print(f"Failed to process {video}: {e}")
            import traceback
            traceback.print_exc()
            
    return {
        "status": "success", 
        "message": f"Processed {processed_count} videos.", 
        "output_dir": str(output_dir),
        "total_segments": global_idx - 1
    }
