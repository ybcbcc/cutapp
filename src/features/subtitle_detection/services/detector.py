import concurrent.futures
import logging
import shutil
from pathlib import Path
from typing import Callable, Optional

from core.fs.video_scanner import scan_video_files
from .easyocr_provider import EasyOCRProvider, get_easyocr_provider


logger = logging.getLogger(__name__)


class SubtitleDetector:
    def __init__(self, provider: EasyOCRProvider | None = None):
        self.provider = provider or get_easyocr_provider()

    @property
    def reader(self):
        return self.provider.get_reader()

    def detect_subtitle(self, video_path: str, sample_count: int = 5) -> bool:
        """
        Detect if a video has hardcoded subtitles by checking the bottom part of frames.

        Args:
            video_path: Path to the video file.
            sample_count: Number of frames to sample.

        Returns:
            True if subtitles are detected, False otherwise.
        """
        try:
            import cv2

            cap = cv2.VideoCapture(video_path)
            if not cap.isOpened():
                logger.error(f"Failed to open video: {video_path}")
                return False

            total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if total_frames <= 0:
                total_frames = 100

            indices = [int(i * total_frames / (sample_count + 1)) for i in range(1, sample_count + 1)]
            detected_count = 0

            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                ret, frame = cap.read()
                if not ret:
                    continue

                height, _ = frame.shape[:2]
                roi = frame[int(height * 0.75):, :]
                results = self.reader.readtext(roi, detail=0)
                valid_text = [text for text in results if len(str(text).strip()) > 1]

                if valid_text:
                    detected_count += 1

            cap.release()
            return detected_count >= (sample_count * 0.3)

        except Exception as exc:
            logger.error(f"Error processing {video_path}: {exc}")
            return False


_detector = None


def get_detector():
    global _detector
    if _detector is None:
        _detector = SubtitleDetector()
    return _detector


def reset_detector(detector: SubtitleDetector | None = None) -> None:
    global _detector
    _detector = detector


def process_single_video(file_path: Path, output_path: Path, detector: SubtitleDetector) -> Optional[str]:
    """Process a single video file. Returns filename if moved, else None."""
    try:
        has_subtitle = detector.detect_subtitle(str(file_path))

        if has_subtitle:
            dest_path = output_path / file_path.name
            shutil.move(str(file_path), str(dest_path))
            logger.info(f"Moved {file_path.name} to {output_path}")
            return file_path.name

    except Exception as exc:
        logger.error(f"Error processing file {file_path}: {exc}")

    return None


def process_videos(
    input_dir: str,
    output_dir: str,
    update_status: Callable[[dict], None],
    max_workers: int = 4,
    should_stop: Callable[[], bool] | None = None,
):
    """Process all videos in input_dir using worker threads and honor graceful stop requests."""
    detector = get_detector()
    should_stop = should_stop or (lambda: False)

    input_path = Path(input_dir)
    output_path = Path(output_dir)

    if not input_path.exists():
        update_status({"status": "failed", "error": "Input directory does not exist"})
        return

    output_path.mkdir(parents=True, exist_ok=True)

    files = scan_video_files(input_path, recursive=False)
    total = len(files)
    processed = 0
    moved = 0

    update_status(
        {
            "status": "running",
            "total": total,
            "processed": 0,
            "moved": 0,
            "current_file": "Initializing...",
        }
    )

    if total == 0:
        update_status(
            {
                "status": "stopped" if should_stop() else "completed",
                "total": total,
                "processed": 0,
                "moved": 0,
                "current_file": "",
            }
        )
        return

    worker_count = max(1, int(max_workers or 1))
    file_iter = iter(files)
    future_to_file = {}

    def submit_next(executor) -> bool:
        if should_stop():
            return False
        try:
            file_path = next(file_iter)
        except StopIteration:
            return False
        future_to_file[executor.submit(process_single_video, file_path, output_path, detector)] = file_path
        return True

    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as executor:
        for _ in range(min(worker_count, total)):
            if not submit_next(executor):
                break

        while future_to_file:
            done, _ = concurrent.futures.wait(
                future_to_file,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )

            for future in done:
                file_path = future_to_file.pop(future)
                if future.cancelled():
                    continue
                processed += 1
                try:
                    result = future.result()
                    if result:
                        moved += 1
                except Exception as exc:
                    logger.error(f"Exception for {file_path}: {exc}")

                update_status(
                    {
                        "status": "stopping" if should_stop() else "running",
                        "total": total,
                        "processed": processed,
                        "moved": moved,
                        "current_file": f"Processing batch... ({processed}/{total})",
                    }
                )

            if should_stop():
                for pending_future in future_to_file:
                    pending_future.cancel()
                continue

            while len(future_to_file) < worker_count and submit_next(executor):
                pass

    update_status(
        {
            "status": "stopped" if should_stop() else "completed",
            "total": total,
            "processed": processed,
            "moved": moved,
            "current_file": "",
        }
    )