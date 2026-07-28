from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence


AlignedLine = tuple[int, str, float, float]

DEFAULT_MIN_GAP_SECONDS = 2.0
DEFAULT_BEATS_PER_SEGMENT = 4
DEFAULT_FALLBACK_SEGMENT_SECONDS = 2.0
MIN_CARD_SEGMENT_SECONDS = 0.5

GAP_LABELS = {
    "intro": "前奏卡点",
    "interlude": "间奏卡点",
    "outro": "尾奏卡点",
}


@dataclass(frozen=True)
class AudioBeatAnalysis:
    duration: float
    bpm: float
    beat_times: tuple[float, ...]
    detector: str = "librosa"
    warning: str | None = None


@dataclass(frozen=True)
class TimelineResult:
    lines: list[dict]
    coverage: dict


BeatAnalyzer = Callable[[bytes], AudioBeatAnalysis]


def _as_scalar(value) -> float:
    try:
        if hasattr(value, "reshape"):
            flattened = value.reshape(-1)
            return float(flattened[0]) if len(flattened) else 0.0
        if isinstance(value, (list, tuple)):
            return float(value[0]) if value else 0.0
        return float(value)
    except Exception:
        return 0.0


def analyze_wav_beats(wav_bytes: bytes) -> AudioBeatAnalysis:
    """Read WAV bytes and detect global beat timestamps without importing audio ML at module load."""
    if not wav_bytes:
        return AudioBeatAnalysis(0.0, 0.0, (), warning="没有可用于节拍检测的音频数据")

    try:
        import numpy as np
        import soundfile as sf

        with io.BytesIO(wav_bytes) as buffer:
            audio, sample_rate = sf.read(buffer, always_2d=False)

        samples = np.asarray(audio, dtype=np.float32)
        if samples.ndim > 1:
            samples = samples.mean(axis=1)
        samples = np.nan_to_num(samples, copy=False)
        duration = float(len(samples) / sample_rate) if sample_rate else 0.0
    except Exception as exc:
        return AudioBeatAnalysis(
            0.0,
            0.0,
            (),
            detector="fixed_interval_fallback",
            warning=f"音频读取失败，无法检测节拍: {exc}",
        )

    if not len(samples) or sample_rate <= 0:
        return AudioBeatAnalysis(duration, 0.0, (), warning="音频内容为空，无法检测节拍")

    try:
        import librosa

        tempo, detected = librosa.beat.beat_track(
            y=samples,
            sr=sample_rate,
            units="time",
        )
        beat_times = tuple(
            round(float(value), 6)
            for value in detected
            if 0.0 <= float(value) <= duration
        )
        return AudioBeatAnalysis(
            duration=duration,
            bpm=max(0.0, _as_scalar(tempo)),
            beat_times=beat_times,
        )
    except Exception as exc:
        # Alignment remains useful even when optional beat analysis fails. The
        # caller will fall back to fixed-length cards while preserving coverage.
        return AudioBeatAnalysis(
            duration=duration,
            bpm=0.0,
            beat_times=(),
            detector="fixed_interval_fallback",
            warning=f"节拍检测失败，已按固定时长补全: {exc}",
        )


def find_uncovered_gaps(
    aligned_lines: Sequence[AlignedLine],
    audio_duration: float,
    *,
    min_gap_seconds: float = DEFAULT_MIN_GAP_SECONDS,
    include_outro: bool = True,
) -> list[dict]:
    """Find intro, interlude, and optional outro ranges not covered by lyrics."""
    duration = max(0.0, float(audio_duration))
    threshold = max(0.1, float(min_gap_seconds))
    ordered = sorted(
        aligned_lines,
        key=lambda item: (max(0.0, float(item[2])), max(0.0, float(item[3]))),
    )
    if not ordered or duration <= 0:
        return []

    gaps: list[dict] = []
    cursor = 0.0
    covered_count = 0
    for _line_num, _text, raw_start, raw_end in ordered:
        start = min(duration, max(0.0, float(raw_start)))
        end = min(duration, max(start, float(raw_end)))
        if start - cursor >= threshold:
            gaps.append(
                {
                    "gap_type": "intro" if covered_count == 0 else "interlude",
                    "start_time": round(cursor, 3),
                    "end_time": round(start, 3),
                    "duration": round(start - cursor, 3),
                }
            )
        cursor = max(cursor, end)
        covered_count += 1

    if include_outro and duration - cursor >= threshold:
        gaps.append(
            {
                "gap_type": "outro",
                "start_time": round(cursor, 3),
                "end_time": round(duration, 3),
                "duration": round(duration - cursor, 3),
            }
        )
    return gaps


def _fixed_interval_cuts(start: float, end: float, interval: float) -> list[float]:
    cuts: list[float] = []
    cursor = start + max(MIN_CARD_SEGMENT_SECONDS, interval)
    while cursor < end - MIN_CARD_SEGMENT_SECONDS:
        cuts.append(cursor)
        cursor += max(MIN_CARD_SEGMENT_SECONDS, interval)
    return cuts


def _merge_short_tail(points: list[float]) -> list[float]:
    if len(points) >= 3 and points[-1] - points[-2] < MIN_CARD_SEGMENT_SECONDS:
        points.pop(-2)
    return points


def split_gap_on_beats(
    start_time: float,
    end_time: float,
    beat_times: Iterable[float],
    *,
    beats_per_segment: int = DEFAULT_BEATS_PER_SEGMENT,
    fallback_segment_seconds: float = DEFAULT_FALLBACK_SEGMENT_SECONDS,
) -> list[dict]:
    """Split one uncovered range at every Nth detected beat."""
    start = max(0.0, float(start_time))
    end = max(start, float(end_time))
    if end - start <= 0:
        return []

    group_size = max(1, int(beats_per_segment))
    beats = sorted({float(value) for value in beat_times if start < float(value) < end})
    cuts = [
        beat
        for index, beat in enumerate(beats, start=1)
        if index % group_size == 0
        and beat - start >= MIN_CARD_SEGMENT_SECONDS
        and end - beat >= MIN_CARD_SEGMENT_SECONDS
    ]
    source = "beat"
    if not beats:
        cuts = _fixed_interval_cuts(start, end, fallback_segment_seconds)
        source = "fixed_interval"

    points = _merge_short_tail([start, *cuts, end])
    segments: list[dict] = []
    for segment_start, segment_end in zip(points, points[1:]):
        segment_beats = [beat for beat in beats if segment_start < beat <= segment_end]
        segments.append(
            {
                "start_time": round(segment_start, 3),
                "end_time": round(segment_end, 3),
                "duration": round(segment_end - segment_start, 3),
                "beat_count": len(segment_beats),
                "beat_times": [round(beat, 3) for beat in segment_beats],
                "split_source": source,
            }
        )
    return segments


def build_instrumental_timeline(
    aligned_lines: Sequence[AlignedLine],
    wav_bytes: bytes,
    *,
    enabled: bool = True,
    min_gap_seconds: float = DEFAULT_MIN_GAP_SECONDS,
    beats_per_segment: int = DEFAULT_BEATS_PER_SEGMENT,
    include_outro: bool = True,
    beat_analyzer: BeatAnalyzer = analyze_wav_beats,
) -> TimelineResult:
    """Merge lyric lines with beat-card segments for every meaningful uncovered range."""
    lyric_entries = [
        {
            "line_num": int(line_num),
            "original_line_num": int(line_num),
            "text": str(text),
            "start_time": round(max(0.0, float(start)), 3),
            "end_time": round(max(float(start), float(end)), 3),
            "segment_type": "lyric",
            "is_instrumental": False,
        }
        for line_num, text, start, end in aligned_lines
    ]
    if not enabled or not wav_bytes or not lyric_entries:
        return TimelineResult(
            lines=lyric_entries,
            coverage={
                "enabled": bool(enabled),
                "audio_duration": 0.0,
                "gap_count": 0,
                "generated_segments": 0,
                "uncovered_duration": 0.0,
                "gaps": [],
                "warning": None if wav_bytes else "没有音频，未执行节拍补全",
            },
        )

    fallback_duration = max((float(item[3]) for item in aligned_lines), default=0.0)
    try:
        analysis = beat_analyzer(wav_bytes)
    except Exception as exc:
        analysis = AudioBeatAnalysis(
            duration=fallback_duration,
            bpm=0.0,
            beat_times=(),
            detector="fixed_interval_fallback",
            warning=f"节拍检测失败，已按固定时长补全: {exc}",
        )
    if analysis.duration <= 0 and fallback_duration > 0:
        analysis = AudioBeatAnalysis(
            duration=fallback_duration,
            bpm=analysis.bpm,
            beat_times=analysis.beat_times,
            detector=analysis.detector,
            warning=analysis.warning or "无法读取音频总时长，尾奏可能无法识别",
        )

    gaps = find_uncovered_gaps(
        aligned_lines,
        analysis.duration,
        min_gap_seconds=min_gap_seconds,
        include_outro=include_outro,
    )
    instrumental_entries: list[dict] = []
    gap_type_counts: dict[str, int] = {"intro": 0, "interlude": 0, "outro": 0}
    gap_summaries: list[dict] = []

    for gap in gaps:
        gap_type = str(gap["gap_type"])
        split_segments = split_gap_on_beats(
            gap["start_time"],
            gap["end_time"],
            analysis.beat_times,
            beats_per_segment=beats_per_segment,
        )
        gap_summary = dict(gap)
        gap_summary["detected_beats"] = sum(segment["beat_count"] for segment in split_segments)
        gap_summary["generated_segments"] = len(split_segments)
        gap_summaries.append(gap_summary)

        for segment in split_segments:
            gap_type_counts[gap_type] += 1
            sequence = gap_type_counts[gap_type]
            instrumental_entries.append(
                {
                    "line_num": 0,
                    "original_line_num": None,
                    "text": f"[{GAP_LABELS[gap_type]} {sequence}]",
                    "start_time": segment["start_time"],
                    "end_time": segment["end_time"],
                    "segment_type": "instrumental",
                    "gap_type": gap_type,
                    "is_instrumental": True,
                    "beat_count": segment["beat_count"],
                    "beat_times": segment["beat_times"],
                    "split_source": segment["split_source"],
                    "bpm": round(analysis.bpm, 2),
                }
            )

    timeline = sorted(
        [*lyric_entries, *instrumental_entries],
        key=lambda item: (
            float(item["start_time"]),
            0 if item["segment_type"] == "instrumental" else 1,
            float(item["end_time"]),
        ),
    )
    for index, item in enumerate(timeline, start=1):
        item["line_num"] = index

    uncovered_duration = sum(float(gap["duration"]) for gap in gaps)
    return TimelineResult(
        lines=timeline,
        coverage={
            "enabled": True,
            "audio_duration": round(analysis.duration, 3),
            "bpm": round(analysis.bpm, 2),
            "detected_beats": len(analysis.beat_times),
            "beat_detector": analysis.detector,
            "min_gap_seconds": round(max(0.1, float(min_gap_seconds)), 3),
            "beats_per_segment": max(1, int(beats_per_segment)),
            "include_outro": bool(include_outro),
            "gap_count": len(gaps),
            "generated_segments": len(instrumental_entries),
            "uncovered_duration": round(uncovered_duration, 3),
            "coverage_ratio": round(
                max(0.0, 1.0 - uncovered_duration / analysis.duration), 4
            )
            if analysis.duration > 0
            else 0.0,
            "gaps": gap_summaries,
            "warning": analysis.warning,
        },
    )


__all__ = [
    "AlignedLine",
    "AudioBeatAnalysis",
    "BeatAnalyzer",
    "DEFAULT_BEATS_PER_SEGMENT",
    "DEFAULT_FALLBACK_SEGMENT_SECONDS",
    "DEFAULT_MIN_GAP_SECONDS",
    "GAP_LABELS",
    "TimelineResult",
    "analyze_wav_beats",
    "build_instrumental_timeline",
    "find_uncovered_gaps",
    "split_gap_on_beats",
]
