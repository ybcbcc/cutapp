"""Services for the subtitle detection feature."""

from .detector import SubtitleDetector
from .easyocr_provider import EasyOCRProvider

__all__ = [
    "EasyOCRProvider",
    "SubtitleDetector",
]
