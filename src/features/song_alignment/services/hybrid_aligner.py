from __future__ import annotations

import io
import math
import re
import statistics
import threading
import wave
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

import jieba
from opencc import OpenCC

from core.model_cache import whisper_cache_dir


SAMPLE_RATE = 16_000
DEFAULT_WHISPER_MODEL = "small"
MIN_WHISPER_COVERAGE = 0.80
MIN_CTC_GLOBAL_POSTERIOR_RATIO = 2.0
MIN_CTC_LINE_POSTERIOR_RATIO = 1.5
MIN_CTC_LINE_TARGET_COVERAGE = 0.80
MAX_DP_CHARS = 6
CUSTOM_PHRASES_PATH = Path(__file__).resolve().parents[1] / "custom_phrases.txt"
LRC_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
LRC_OFFSET_RE = re.compile(r"^\s*\[offset:\s*([+-]?\d+)\s*\]\s*$", re.IGNORECASE)
LRC_METADATA_RE = re.compile(
    r"^\[(?:ar|al|ti|au|by|offset|re|ve|length|id):",
    re.IGNORECASE,
)
LRC_NAMED_METADATA_RE = re.compile(r"^\[(ar|ti):\s*(.*?)\]\s*$", re.IGNORECASE)
PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:《》“”\"'（）()\[\]【】<>·…—\-_/\\]+")
CREDIT_CODE_RE = re.compile(r"^[A-Z]{2}-[A-Z0-9]{3}-\d{2}-\d{5}$", re.IGNORECASE)
CREDIT_PREFIX_RE = re.compile(
    r"^(?:作?词|作?曲|词曲|编曲|制作人|监制|混音|母带|录音|和声|发行|版权(?:编号)?)\s*[:：]",
    re.IGNORECASE,
)
CREDIT_ENGLISH_PREFIX_RE = re.compile(
    r"^(?:producer|author|composer|arranger|isrc|production|recorded at|"
    r"engineered by|mixed by|keyboards|programming|percussion|copyright|op|sp)"
    r"\s*[:：]",
    re.IGNORECASE,
)
CREDIT_ENGLISH_PHRASE_RE = re.compile(r"^(?:produced by|released on)\b", re.IGNORECASE)
CREDIT_NOTICE_RE = re.compile(r"^(?:版权所有|版权声明)|^[℗©]", re.IGNORECASE)
_TRADITIONAL_TO_SIMPLIFIED = OpenCC("t2s")
jieba.setLogLevel(20)

# Generic lexical hints only. Song-specific vocabulary belongs in the editable
# custom_phrases.txt asset beside this feature package.
FALLBACK_PHRASES = {
    "不堪回首",
    "生死之交",
    "促膝",
    "邂逅",
    "通宵",
}
BAD_CHUNKS = {
    "东西今",
    "生只",
    "遇作",
    "心魔",
    "摩大",
    "戴手",
    "关连者",
}
WEAK_START = set("的了着过到与和也又已")
WEAK_END = set("的着与和也又已再作")
_EXTERNAL_PHRASES: set[str] | None = None
_WHISPER_RUNTIME_LOCK = threading.RLock()


@dataclass(frozen=True)
class LrcLine:
    """One timestamped lyric line before display segmentation."""

    index: int
    start: float
    end: float
    text: str


@dataclass(frozen=True)
class WhisperChar:
    char: str
    start: float
    end: float
    probability: float = 0.35


@dataclass(frozen=True)
class AlignedCue:
    line_num: int
    original_line_num: int
    text: str
    start_time: float
    end_time: float
    source: str

    @property
    def duration(self) -> float:
        return max(0.0, self.end_time - self.start_time)

    def as_tuple(self) -> tuple[int, str, float, float]:
        return (self.line_num, self.text, self.start_time, self.end_time)


@dataclass(frozen=True)
class HybridAlignmentResult:
    cues: tuple[AlignedCue, ...]
    engine: str
    diagnostics: Mapping[str, Any] = field(default_factory=dict)

    @property
    def aligned_lines(self) -> list[tuple[int, str, float, float]]:
        """Compatibility view consumed by ``build_instrumental_timeline``."""

        return [cue.as_tuple() for cue in self.cues]

    def public_summary(self) -> dict[str, Any]:
        selection = dict(self.diagnostics.get("selection") or {})
        return {
            "engine": self.engine,
            "cue_count": len(self.cues),
            "ctc_quality": dict(self.diagnostics.get("ctc_summary") or {}),
            "whisper_coverage": float(self.diagnostics.get("whisper_coverage") or 0.0),
            "selection": selection,
            "warnings": list(self.diagnostics.get("warnings") or []),
        }


@dataclass(frozen=True)
class WhisperBaseline:
    cues_by_line: Mapping[int, tuple[AlignedCue, ...]]
    coverage: float
    mapped_characters: int
    total_characters: int
    line_coverages: Mapping[int, float] = field(default_factory=dict)
    line_mapped_characters: Mapping[int, int] = field(default_factory=dict)
    line_total_characters: Mapping[int, int] = field(default_factory=dict)
    median_temporal_error: float = 0.0
    temporal_quality_passed: bool = True


class WhisperProvider(Protocol):
    def transcribe(self, wav_bytes: bytes) -> object:
        """Return Whisper-style chunks/segments or a sequence of ``WhisperChar``."""


CTCRunner = Callable[[Sequence[LrcLine], bytes], Mapping[str, Any]]


class AlignmentQualityError(RuntimeError):
    """Raised when an available alignment model returns an unsafe result."""


def normalize_text(text: str) -> str:
    cleaned = PUNCT_RE.sub("", str(text or ""))
    return _TRADITIONAL_TO_SIMPLIFIED.convert(cleaned).upper()


def is_credit(text: str) -> bool:
    stripped = str(text or "").strip()
    return bool(
        CREDIT_CODE_RE.fullmatch(stripped)
        or CREDIT_PREFIX_RE.match(stripped)
        or CREDIT_ENGLISH_PREFIX_RE.match(stripped)
        or CREDIT_ENGLISH_PHRASE_RE.match(stripped)
        or CREDIT_NOTICE_RE.match(stripped)
    )


def _is_title_artist_credit(text: str, metadata: Mapping[str, str]) -> bool:
    title = normalize_text(metadata.get("ti", ""))
    artist = normalize_text(metadata.get("ar", ""))
    candidate = normalize_text(text)
    if not title or not artist or not candidate.startswith(title):
        return False
    artist_position = candidate.find(artist, len(title))
    return artist_position >= len(title) and artist_position - len(title) <= 3


def decode_lrc_bytes(data: bytes) -> str:
    if not data.strip():
        raise ValueError("LRC 文件为空")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("歌词不是可识别的 LRC 文本")


def _timestamp_seconds(match: re.Match[str]) -> float:
    minute = int(match.group(1))
    second = float(match.group(2).replace(":", "."))
    return round(minute * 60 + second, 3)


def parse_lrc_bytes(data: bytes, *, audio_duration: float | None = None) -> list[LrcLine]:
    """Decode LRC while preserving timestamp windows and repeated time tags.

    Multiple timestamps on one physical line receive the same lyric text. When
    providers return two translations at the same timestamp, the first usable
    line wins so the following line cannot receive a zero-duration window.
    """

    text = decode_lrc_bytes(data)
    raw_lines = text.replace("\ufeff", "").splitlines()
    offset_seconds = 0.0
    metadata: dict[str, str] = {}
    for raw_line in raw_lines:
        stripped = raw_line.strip()
        named_match = LRC_NAMED_METADATA_RE.match(stripped)
        if named_match:
            metadata[named_match.group(1).casefold()] = named_match.group(2).strip()
        offset_match = LRC_OFFSET_RE.match(stripped)
        if offset_match:
            offset_seconds = int(offset_match.group(1)) / 1000.0

    entries: dict[float, str] = {}
    for raw_line in raw_lines:
        line = raw_line.strip()
        if not line or LRC_METADATA_RE.match(line):
            continue
        matches = list(LRC_TIMESTAMP_RE.finditer(line))
        if not matches:
            continue
        lyric = LRC_TIMESTAMP_RE.sub("", line).strip().lstrip(":").strip()
        if not lyric or is_credit(lyric) or _is_title_artist_credit(lyric, metadata):
            continue
        for match in matches:
            timestamp = max(0.0, _timestamp_seconds(match) + offset_seconds)
            entries.setdefault(round(timestamp, 3), lyric)

    ordered = sorted(entries.items())
    lines: list[LrcLine] = []
    for index, (start, lyric) in enumerate(ordered):
        if index + 1 < len(ordered):
            end = ordered[index + 1][0]
        elif audio_duration is not None and float(audio_duration) > start:
            end = float(audio_duration)
        else:
            end = start + 5.0
        if end <= start:
            continue
        lines.append(
            LrcLine(
                index=len(lines),
                start=round(start, 3),
                end=round(max(start + 0.2, end), 3),
                text=lyric,
            )
        )
    if not lines:
        raise ValueError("LRC 中没有可用于对齐的歌词正文")
    return lines


def cue_weight(text: str) -> float:
    weight = 0.0
    for char in str(text or ""):
        if char.isspace():
            continue
        weight += 0.55 if ord(char) < 128 else 1.0
    return max(0.5, weight)


def _split_weighted_piece(piece: str) -> list[str]:
    """Split mixed-script text into roughly 2-3 Chinese-character units."""

    if cue_weight(piece) <= 3.0:
        return [piece]
    chunks: list[str] = []
    current = ""
    current_weight = 0.0
    for char in piece:
        char_weight = 0.55 if ord(char) < 128 else 1.0
        if current and current_weight + char_weight > 3.0 and current_weight >= 2.0:
            chunks.append(current)
            current = ""
            current_weight = 0.0
        current += char
        current_weight += char_weight
    if current:
        chunks.append(current)
    if len(chunks) > 1 and cue_weight(chunks[-1]) < 1.5:
        chunks[-2:] = [chunks[-2] + chunks[-1]]
    return chunks


def load_external_phrases() -> set[str]:
    global _EXTERNAL_PHRASES
    if _EXTERNAL_PHRASES is not None:
        return _EXTERNAL_PHRASES

    phrases = set(FALLBACK_PHRASES)
    if CUSTOM_PHRASES_PATH.exists():
        for raw_line in CUSTOM_PHRASES_PATH.read_text(encoding="utf-8-sig").splitlines():
            phrase = normalize_text(raw_line.split("#", 1)[0].strip())
            if phrase:
                phrases.add(phrase)

    for phrase in phrases:
        jieba.add_word(phrase, freq=200_000)
    _EXTERNAL_PHRASES = phrases
    return phrases


def dictionary_candidates(piece: str) -> tuple[list[tuple[int, int]], set[str], set[str]]:
    spans: list[tuple[int, int]] = []
    weak_words: set[str] = set()
    strong_words: set[str] = set()

    for word, start, end in jieba.tokenize(piece, mode="default"):
        word = normalize_text(word)
        if len(word) >= 2 and end > start:
            spans.append((start, end))
            weak_words.add(word)

    for phrase in load_external_phrases():
        if len(phrase) < 2 or len(phrase) > len(piece):
            continue
        start = piece.find(phrase)
        while start != -1:
            spans.append((start, start + len(phrase)))
            strong_words.add(phrase)
            start = piece.find(phrase, start + 1)

    return spans, weak_words, strong_words


def boundary_inside_protected(boundary: int, spans: list[tuple[int, int]]) -> bool:
    return any(start < boundary < end for start, end in spans)


def chunk_score(
    piece: str,
    start: int,
    end: int,
    spans: list[tuple[int, int]],
    weak_words: set[str],
    strong_words: set[str],
) -> float:
    chunk = piece[start:end]
    length = end - start
    if chunk in BAD_CHUNKS:
        return 999.0

    if length == 1:
        score = 0.7 if len(piece) == 1 else 8.0
    elif length == 2:
        score = 0.70
    elif length == 3:
        score = 0.25
    elif length == 4:
        score = 0.15
    elif length == 5:
        score = 0.45
    else:
        score = 1.00

    score += 0.75
    if chunk in strong_words:
        score -= 2.40 if length <= 5 else 1.70
    elif chunk in weak_words:
        score -= 0.65
    if start and boundary_inside_protected(start, spans):
        score += 6.0
    if end < len(piece) and boundary_inside_protected(end, spans):
        score += 6.0
    if chunk and chunk[0] in WEAK_START and chunk not in strong_words and chunk not in weak_words:
        score += 1.35
    if chunk and chunk[-1] in WEAK_END and chunk not in strong_words and chunk not in weak_words:
        score += 1.10
    return score


def split_piece(piece: str) -> list[str]:
    if not piece:
        return []
    if re.fullmatch(r"[A-Za-z0-9:/.'&(), -]+", piece):
        return [piece]
    if len(piece) <= 3:
        return [piece]

    spans, weak_words, strong_words = dictionary_candidates(piece)
    best: list[tuple[float, list[str]]] = [
        (math.inf, []) for _ in range(len(piece) + 1)
    ]
    best[0] = (0.0, [])
    for start in range(len(piece)):
        if math.isinf(best[start][0]):
            continue
        max_end = min(len(piece), start + MAX_DP_CHARS)
        for end in range(start + 1, max_end + 1):
            score = best[start][0] + chunk_score(
                piece,
                start,
                end,
                spans,
                weak_words,
                strong_words,
            )
            if score < best[end][0]:
                best[end] = (score, [*best[start][1], piece[start:end]])
    return best[-1][1] or [piece]

def split_lyric_text(text: str) -> list[str]:
    pieces = re.findall(r"[^\s，。！？、；：,.!?;:]+", str(text or ""))
    chunks: list[str] = []
    for piece in pieces:
        chunks.extend(split_piece(piece))
    return chunks or [str(text)]


def merge_short_chunks(
    chunks: Sequence[str],
    duration: float,
    *,
    minimum_duration: float = 0.55,
) -> list[str]:
    merged = [str(chunk) for chunk in chunks if str(chunk)]
    if not merged:
        return []
    target_count = max(1, int(max(0.0, float(duration)) / max(0.05, minimum_duration)))
    while len(merged) > target_count:
        index = min(
            range(len(merged) - 1),
            key=lambda item: cue_weight(merged[item]) + cue_weight(merged[item + 1]),
        )
        merged[index : index + 2] = [merged[index] + merged[index + 1]]
    return merged


def _chunks_for_line(
    line: LrcLine,
    segments_by_line: Mapping[int, Sequence[str]] | None,
) -> tuple[list[str], bool]:
    if segments_by_line is None:
        return split_lyric_text(line.text), False

    raw_segments: Sequence[str] | None = segments_by_line.get(line.index + 1)
    if raw_segments is None:
        for key, value in segments_by_line.items():
            if str(key) == str(line.index + 1):
                raw_segments = value
                break
    if raw_segments is None:
        return split_lyric_text(line.text), False
    if isinstance(raw_segments, (str, bytes, bytearray)):
        raise ValueError(f"segments_by_line[{line.index + 1}] must be a sequence of phrases")

    chunks = [str(segment).strip() for segment in raw_segments]
    if not chunks or any(not chunk for chunk in chunks):
        raise ValueError(f"segments_by_line[{line.index + 1}] contains an empty phrase")
    if normalize_text("".join(chunks)) != normalize_text(line.text):
        raise ValueError(f"segments_by_line[{line.index + 1}] does not reconstruct the LRC line")
    return chunks, True


def build_preview_cues(
    lines: Sequence[LrcLine],
    *,
    minimum_duration: float = 0.55,
    segments_by_line: Mapping[int, Sequence[str]] | None = None,
) -> list[AlignedCue]:
    cues: list[AlignedCue] = []
    for line in lines:
        duration = max(0.2, line.end - line.start)
        chunks, manual = _chunks_for_line(line, segments_by_line)
        if not manual:
            chunks = merge_short_chunks(
                chunks,
                duration,
                minimum_duration=minimum_duration,
            )
        weights = [cue_weight(chunk) for chunk in chunks]
        total_weight = sum(weights) or 1.0
        consumed = 0.0
        for chunk, weight in zip(chunks, weights):
            start = line.start + duration * consumed / total_weight
            consumed += weight
            end = line.start + duration * consumed / total_weight
            cues.append(
                AlignedCue(
                    line_num=len(cues) + 1,
                    original_line_num=line.index + 1,
                    text=chunk,
                    start_time=round(start, 3),
                    end_time=round(end, 3),
                    source="lrc_proportional_preview",
                )
            )
    return cues


def make_lrc_blocks(
    lines: Sequence[LrcLine],
    *,
    max_lines: int = 6,
    max_span: float = 28.0,
) -> list[list[LrcLine]]:
    blocks: list[list[LrcLine]] = []
    current: list[LrcLine] = []
    for line in lines:
        exceeds_lines = len(current) >= max(1, int(max_lines))
        exceeds_span = bool(current) and line.start - current[0].start > max(1.0, float(max_span))
        if current and (exceeds_lines or exceeds_span):
            blocks.append(current)
            current = []
        current.append(line)
    if current:
        blocks.append(current)
    return blocks


def _wav_duration_seconds(wav_bytes: bytes) -> float | None:
    if not wav_bytes:
        return None
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as handle:
            rate = handle.getframerate()
            return handle.getnframes() / rate if rate > 0 else None
    except (EOFError, OSError, wave.Error):
        try:
            import soundfile as sf

            info = sf.info(io.BytesIO(wav_bytes))
            return float(info.duration)
        except Exception:
            return None


def _as_whisper_chars(payload: object, *, audio_duration: float) -> list[WhisperChar]:
    del audio_duration
    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, bytearray)):
        result: list[WhisperChar] = []
        for item in payload:
            if isinstance(item, WhisperChar):
                if item.end > item.start:
                    result.append(item)
            elif isinstance(item, Mapping):
                if item.get("start") is None or item.get("end") is None:
                    continue
                text = normalize_text(str(item.get("char") or item.get("text") or item.get("word") or ""))
                if not text:
                    continue
                try:
                    start = float(item["start"])
                    end = float(item["end"])
                except (TypeError, ValueError):
                    continue
                if end <= start:
                    continue
                probability = float(item.get("probability") or item.get("score") or 0.35)
                step = (end - start) / len(text)
                result.extend(
                    WhisperChar(char, start + index * step, start + (index + 1) * step, probability)
                    for index, char in enumerate(text)
                )
        return result
    if not isinstance(payload, Mapping):
        return []

    timed_items: list[Mapping[str, Any]] = []
    chunks = payload.get("chunks")
    if isinstance(chunks, list):
        for chunk in chunks:
            if not isinstance(chunk, Mapping):
                continue
            timestamp = chunk.get("timestamp") or chunk.get("timestamps")
            if isinstance(timestamp, (list, tuple)) and len(timestamp) == 2:
                timed_items.append(
                    {
                        "text": chunk.get("text", ""),
                        "start": timestamp[0],
                        "end": timestamp[1],
                        "probability": chunk.get("score", 0.35),
                    }
                )
    segments = payload.get("segments")
    if isinstance(segments, list):
        for segment in segments:
            if not isinstance(segment, Mapping):
                continue
            words = segment.get("words")
            if isinstance(words, list) and words:
                for word in words:
                    if not isinstance(word, Mapping):
                        continue
                    timed_word = dict(word)
                    if timed_word.get("start") is None:
                        timed_word["start"] = segment.get("start")
                    if timed_word.get("end") is None:
                        timed_word["end"] = segment.get("end")
                    timed_items.append(timed_word)
            else:
                timed_items.append(segment)

    result: list[WhisperChar] = []
    for item in timed_items:
        text = normalize_text(str(item.get("word") or item.get("text") or ""))
        if not text:
            continue
        if item.get("start") is None or item.get("end") is None:
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        probability = float(item.get("probability") or item.get("score") or 0.35)
        step = (end - start) / len(text)
        result.extend(
            WhisperChar(char, start + index * step, start + (index + 1) * step, probability)
            for index, char in enumerate(text)
        )
    return result


class OpenAIWhisperProvider:
    """Lazy OpenAI Whisper provider matching the validated desktop workflow."""

    def __init__(self, model_name: str | None = None, cache_dir: str | Path | None = None) -> None:
        configured = str(model_name or DEFAULT_WHISPER_MODEL)
        if configured.startswith("openai/whisper-"):
            configured = configured.removeprefix("openai/whisper-")
        self.model_name = configured
        self.cache_dir = Path(cache_dir) if cache_dir else whisper_cache_dir()
        self._model = None
        self._device = "cpu"

    def _load_model_unlocked(self):
        if self._model is not None:
            return self._model
        import torch
        import whisper

        self._device = "cuda" if torch.cuda.is_available() else "cpu"
        kwargs: dict[str, Any] = {"device": self._device}
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        kwargs["download_root"] = str(self.cache_dir)
        self._model = whisper.load_model(self.model_name, **kwargs)
        return self._model

    def _load_model(self):
        with _WHISPER_RUNTIME_LOCK:
            return self._load_model_unlocked()

    def _transcribe_unlocked(self, wav_bytes: bytes) -> object:
        import soundfile as sf

        audio, sample_rate = sf.read(io.BytesIO(wav_bytes), dtype="float32")
        if getattr(audio, "ndim", 1) > 1:
            audio = audio.mean(axis=1)
        if int(sample_rate) != SAMPLE_RATE:
            import torch
            import torchaudio

            audio = torchaudio.functional.resample(
                torch.as_tensor(audio), int(sample_rate), SAMPLE_RATE
            ).numpy()
        model = self._load_model()
        return model.transcribe(
            audio,
            language="Chinese",
            task="transcribe",
            word_timestamps=True,
            condition_on_previous_text=False,
            beam_size=5,
            best_of=5,
            verbose=False,
            fp16=self._device == "cuda",
        )

    def transcribe(self, wav_bytes: bytes) -> object:
        with _WHISPER_RUNTIME_LOCK:
            return self._transcribe_unlocked(wav_bytes)


TransformersWhisperProvider = OpenAIWhisperProvider
_DEFAULT_WHISPER_PROVIDER: OpenAIWhisperProvider | None = None


def get_whisper_provider() -> OpenAIWhisperProvider:
    global _DEFAULT_WHISPER_PROVIDER
    with _WHISPER_RUNTIME_LOCK:
        if _DEFAULT_WHISPER_PROVIDER is None:
            _DEFAULT_WHISPER_PROVIDER = OpenAIWhisperProvider()
        return _DEFAULT_WHISPER_PROVIDER


def reset_whisper_provider(provider: OpenAIWhisperProvider | None = None) -> None:
    global _DEFAULT_WHISPER_PROVIDER
    with _WHISPER_RUNTIME_LOCK:
        _DEFAULT_WHISPER_PROVIDER = provider


def _interpolate_anchors(
    count: int,
    known: Mapping[int, Mapping[str, float]],
    fallback_start: float,
    fallback_end: float,
) -> list[dict[str, float]]:
    if count <= 0:
        return []
    duration = max(0.2, fallback_end - fallback_start)
    step = duration / count
    anchors = [
        {"start": fallback_start + step * index, "end": fallback_start + step * (index + 1), "score": -20.0}
        for index in range(count)
    ]
    positions = sorted(index for index in known if 0 <= index < count)
    for index in positions:
        anchors[index] = dict(known[index])
    for index in range(count):
        if index in known:
            continue
        left = next((position for position in reversed(positions) if position < index), None)
        right = next((position for position in positions if position > index), None)
        if left is not None and right is not None:
            ratio = (index - left) / (right - left)
            left_value = known[left]
            right_value = known[right]
            anchors[index] = {
                "start": float(left_value["start"]) + (float(right_value["start"]) - float(left_value["start"])) * ratio,
                "end": float(left_value["end"]) + (float(right_value["end"]) - float(left_value["end"])) * ratio,
                "score": min(float(left_value.get("score", -20.0)), float(right_value.get("score", -20.0))),
            }
        elif left is not None:
            left_value = known[left]
            local_step = max(0.04, float(left_value["end"]) - float(left_value["start"]))
            start = float(left_value["end"]) + local_step * (index - left - 1)
            anchors[index] = {"start": start, "end": start + local_step, "score": float(left_value.get("score", -20.0))}
        elif right is not None:
            right_value = known[right]
            local_step = max(0.04, float(right_value["end"]) - float(right_value["start"]))
            end = float(right_value["start"]) - local_step * (right - index - 1)
            anchors[index] = {"start": end - local_step, "end": end, "score": float(right_value.get("score", -20.0))}
    return anchors


def anchor_centers(anchors: Sequence[Mapping[str, float]]) -> list[float]:
    centers: list[float] = []
    for anchor in anchors:
        center = (float(anchor["start"]) + float(anchor["end"])) / 2.0
        if centers:
            center = max(centers[-1] + 0.015, center)
        centers.append(center)
    return centers


def character_intervals(
    centers: Sequence[float],
    *,
    line_start: float,
    line_end: float,
) -> list[tuple[float, float]]:
    if not centers:
        return []
    boundaries = [float(line_start)]
    boundaries.extend((left + right) / 2.0 for left, right in zip(centers, centers[1:]))
    boundaries.append(max(float(line_end), float(line_start) + 0.02 * len(centers)))
    for index in range(1, len(boundaries)):
        boundaries[index] = max(boundaries[index - 1] + 0.02, boundaries[index])
    return [(boundaries[index], boundaries[index + 1]) for index in range(len(centers))]


def _timed_chunks(
    line: LrcLine,
    intervals: Sequence[tuple[float, float]],
    chunks: Sequence[str],
    *,
    source: str,
) -> list[AlignedCue]:
    cues: list[AlignedCue] = []
    cursor = 0
    for chunk in chunks:
        count = max(1, len(normalize_text(chunk)))
        selected = intervals[cursor : cursor + count]
        cursor += count
        if not selected:
            continue
        cues.append(
            AlignedCue(
                line_num=0,
                original_line_num=line.index + 1,
                text=chunk,
                start_time=float(selected[0][0]),
                end_time=float(selected[-1][1]),
                source=source,
            )
        )
    return cues


def merge_short_timed_cues(cues: Sequence[AlignedCue], minimum_duration: float) -> list[AlignedCue]:
    merged = list(cues)
    while len(merged) > 1:
        durations = [cue.duration for cue in merged]
        shortest = min(range(len(merged)), key=durations.__getitem__)
        if durations[shortest] >= minimum_duration:
            break
        if shortest == 0:
            left, right = 0, 1
        elif shortest == len(merged) - 1:
            left, right = shortest - 1, shortest
        else:
            previous_weight = cue_weight(merged[shortest - 1].text)
            following_weight = cue_weight(merged[shortest + 1].text)
            left, right = ((shortest - 1, shortest) if previous_weight <= following_weight else (shortest, shortest + 1))
        merged[left : right + 1] = [
            AlignedCue(
                line_num=0,
                original_line_num=merged[left].original_line_num,
                text=merged[left].text + merged[right].text,
                start_time=merged[left].start_time,
                end_time=merged[right].end_time,
                source=merged[left].source,
            )
        ]
    return merged



def _canonical_whisper_chars(
    whisper_chars: Sequence[WhisperChar],
) -> list[WhisperChar]:
    canonical: list[WhisperChar] = []
    for item in whisper_chars:
        text = normalize_text(item.char)
        if not text:
            continue
        step = max(0.01, item.end - item.start) / len(text)
        canonical.extend(
            WhisperChar(
                char,
                item.start + index * step,
                item.start + (index + 1) * step,
                item.probability,
            )
            for index, char in enumerate(text)
        )
    return canonical


def _global_whisper_mapping(
    lrc_characters: Sequence[str],
    whisper_chars: Sequence[WhisperChar],
) -> dict[int, WhisperChar]:
    """Map equal and replacement spans exactly as the validated desktop workflow."""

    canonical_asr = _canonical_whisper_chars(whisper_chars)
    asr_text = "".join(item.char for item in canonical_asr)
    mapping: dict[int, WhisperChar] = {}
    matcher = SequenceMatcher(None, "".join(lrc_characters), asr_text, autojunk=False)
    for tag, lrc_start, lrc_end, asr_start, asr_end in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(lrc_end - lrc_start):
                mapping[lrc_start + offset] = canonical_asr[asr_start + offset]
        elif tag == "replace" and asr_end > asr_start and lrc_end > lrc_start:
            lrc_count = lrc_end - lrc_start
            asr_count = asr_end - asr_start
            for offset in range(lrc_count):
                position = (offset + 0.5) / lrc_count
                asr_index = asr_start + min(
                    asr_count - 1, max(0, math.floor(position * asr_count))
                )
                source = canonical_asr[asr_index]
                mapping[lrc_start + offset] = WhisperChar(
                    source.char,
                    source.start,
                    source.end,
                    source.probability * 0.42,
                )
    return mapping

def build_whisper_baseline(
    lines: Sequence[LrcLine],
    whisper_chars: Sequence[WhisperChar],
    *,
    minimum_duration: float = 0.55,
    segments_by_line: Mapping[int, Sequence[str]] | None = None,
) -> WhisperBaseline:
    lrc_characters: list[str] = []
    owners: list[tuple[int, int]] = []
    for line in lines:
        for ordinal, char in enumerate(normalize_text(line.text)):
            lrc_characters.append(char)
            owners.append((line.index, ordinal))
    lrc_text = "".join(lrc_characters)
    mapping = _global_whisper_mapping(lrc_characters, whisper_chars)
    mapped_count = len(mapping)

    global_indices: dict[int, list[int]] = {line.index: [] for line in lines}
    for global_index, (line_index, _ordinal) in enumerate(owners):
        global_indices[line_index].append(global_index)

    line_total_characters = {
        line.index: len(global_indices[line.index]) for line in lines
    }
    line_mapped_characters = {
        line.index: sum(index in mapping for index in global_indices[line.index])
        for line in lines
    }
    line_coverages = {
        line.index: line_mapped_characters[line.index] / total
        if (total := line_total_characters[line.index])
        else 0.0
        for line in lines
    }

    line_by_index = {line.index: line for line in lines}
    temporal_errors = []
    for global_index, source in mapping.items():
        line = line_by_index[owners[global_index][0]]
        source_center = (source.start + source.end) / 2.0
        expected_center = (line.start + line.end) / 2.0
        temporal_errors.append(abs(source_center - expected_center))
    median_temporal_error = (
        statistics.median(temporal_errors) if temporal_errors else math.inf
    )
    temporal_quality_passed = median_temporal_error <= 8.0

    cues_by_line: dict[int, tuple[AlignedCue, ...]] = {}
    for line in lines:
        indices = global_indices[line.index]
        known: dict[int, dict[str, float]] = {}
        for local_index, global_index in enumerate(indices):
            source = mapping.get(global_index)
            if source is not None:
                known[local_index] = {
                    "start": source.start,
                    "end": source.end,
                    "score": math.log(max(1e-8, source.probability)),
                }
        anchors = _interpolate_anchors(len(indices), known, line.start, line.end)
        if known:
            confident = [anchor for anchor in anchors if float(anchor["score"]) > -10.0]
            line_start = min(float(item["start"]) for item in confident) if confident else line.start
            line_end = max(float(item["end"]) for item in confident) if confident else line.end
            original_duration = max(0.2, line.end - line.start)
            if (
                line_end <= line_start
                or abs(line_start - line.start) > max(3.2, original_duration * 1.2)
                or abs(line_end - line.end) > max(4.0, original_duration * 1.5)
            ):
                line_start, line_end = line.start, line.end
                anchors = _interpolate_anchors(len(indices), {}, line.start, line.end)
        else:
            line_start, line_end = line.start, line.end
        centers = anchor_centers(anchors)
        intervals = character_intervals(centers, line_start=line_start, line_end=line_end)
        chunks, manual = _chunks_for_line(line, segments_by_line)
        if not manual:
            chunks = merge_short_chunks(
                chunks,
                max(0.2, line_end - line_start),
                minimum_duration=minimum_duration,
            )
        timed = _timed_chunks(line, intervals, chunks, source="whisper_baseline")
        cues_by_line[line.index] = tuple(
            timed if manual else merge_short_timed_cues(timed, minimum_duration)
        )
    total = len(lrc_text)
    return WhisperBaseline(
        cues_by_line=cues_by_line,
        coverage=mapped_count / total if total else 0.0,
        mapped_characters=mapped_count,
        total_characters=total,
        line_coverages=line_coverages,
        line_mapped_characters=line_mapped_characters,
        line_total_characters=line_total_characters,
        median_temporal_error=median_temporal_error,
        temporal_quality_passed=temporal_quality_passed,
    )


def _align_ctc_block(
    block: Sequence[LrcLine],
    waveform: Any,
    sample_rate: int,
    provider: Any,
    runtime: Any,
    *,
    padding: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    torch = provider.torch()
    functional = provider.torchaudio_functional()
    duration = float(waveform.numel()) / sample_rate
    window_start = max(0.0, block[0].start - padding)
    last_content_end = min(block[-1].end, block[-1].start + 12.0)
    window_end = min(duration, last_content_end + padding)
    sample_start = int(window_start * sample_rate)
    sample_end = max(sample_start + 1, int(window_end * sample_rate))
    audio = waveform[sample_start:sample_end]

    tokenizer = runtime.processor.tokenizer
    unknown_id = getattr(tokenizer, "unk_token_id", None)
    token_ids: list[int] = []
    token_meta: list[tuple[int, int, str]] = []
    dropped: list[dict[str, Any]] = []
    for line in block:
        for char_index, char in enumerate(normalize_text(line.text)):
            token_id = tokenizer.convert_tokens_to_ids(char)
            if token_id is None or token_id == unknown_id:
                dropped.append({"line_index": line.index, "char_index": char_index, "char": char})
                continue
            token_ids.append(int(token_id))
            token_meta.append((line.index, char_index, char))
    if not token_ids:
        raise RuntimeError("当前 LRC 窗口的歌词字符全部不在模型词表中")

    inputs = runtime.processor(audio.detach().cpu().numpy(), sampling_rate=sample_rate, return_tensors="pt")
    input_values = inputs.input_values.to(runtime.device)
    attention_mask = getattr(inputs, "attention_mask", None)
    if attention_mask is not None:
        attention_mask = attention_mask.to(runtime.device)
    with torch.inference_mode():
        logits = runtime.model(input_values, attention_mask=attention_mask).logits
    log_probs = logits.float().log_softmax(dim=-1).cpu()
    targets = torch.tensor([token_ids], dtype=torch.int64)
    blank_id = getattr(tokenizer, "pad_token_id", None)
    if blank_id is None:
        blank_id = getattr(runtime.model.config, "pad_token_id", 0) or 0
    paths, path_scores = functional.forced_align(log_probs, targets, blank=int(blank_id))
    spans = functional.merge_tokens(paths[0], path_scores[0], blank=int(blank_id))
    if len(spans) != len(token_meta):
        raise RuntimeError(f"CTC 字符跨度数量不一致：期望 {len(token_meta)}，实际 {len(spans)}")
    frame_seconds = (float(audio.numel()) / sample_rate) / int(log_probs.shape[1])
    characters = [
        {
            "line_index": line_index,
            "char_index": char_index,
            "char": char,
            "start": round(window_start + span.start * frame_seconds, 3),
            "end": round(window_start + span.end * frame_seconds, 3),
            "score": round(float(span.score), 5),
        }
        for span, (line_index, char_index, char) in zip(spans, token_meta)
    ]
    return characters, dropped, {
        "window_start": round(window_start, 3),
        "window_end": round(window_end, 3),
        "target_chars": len(token_ids),
        "frames": int(log_probs.shape[1]),
    }


def _ctc_line_results(
    lines: Sequence[LrcLine],
    characters: Sequence[Mapping[str, Any]],
    dropped: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    by_line: dict[int, list[Mapping[str, Any]]] = {line.index: [] for line in lines}
    for character in characters:
        by_line.setdefault(int(character["line_index"]), []).append(character)
    dropped_by_line: dict[int, list[str]] = {line.index: [] for line in lines}
    for item in dropped:
        dropped_by_line.setdefault(int(item["line_index"]), []).append(str(item["char"]))
    output: list[dict[str, Any]] = []
    for line in lines:
        aligned = sorted(by_line.get(line.index, []), key=lambda item: int(item["char_index"]))
        scores = [float(item["score"]) for item in aligned]
        output.append(
            {
                "index": line.index,
                "text": line.text,
                "lrc_start": line.start,
                "lrc_end": line.end,
                "start": float(aligned[0]["start"]) if aligned else line.start,
                "end": float(aligned[-1]["end"]) if aligned else line.end,
                "mean_score": sum(scores) / len(scores) if scores else -20.0,
                "aligned_chars": len(aligned),
                "dropped_oov": "".join(dropped_by_line.get(line.index, [])),
                "status": "aligned" if aligned else "lrc_fallback",
            }
        )
    return output


def build_ctc_summary(
    lines: Sequence[Mapping[str, Any]],
    characters: Sequence[Mapping[str, Any]],
    *,
    vocab_size: int,
    minimum_posterior_ratio: float = 2.0,
) -> dict[str, Any]:
    minimum_posterior_ratio = max(MIN_CTC_GLOBAL_POSTERIOR_RATIO, float(minimum_posterior_ratio))
    scores = [float(item["score"]) for item in characters]
    mean_score = sum(scores) / len(scores) if scores else -20.0
    uniform_log_probability = -math.log(max(2, int(vocab_size)))
    ratio = math.exp(mean_score - uniform_log_probability) if scores else 0.0
    aligned_count = sum(str(item.get("status")) == "aligned" for item in lines)
    line_count = len(lines)
    line_coverage = aligned_count / line_count if line_count else 0.0
    target_counts_by_line = {
        int(item.get("index", position)): max(
            len(normalize_text(str(item.get("text") or ""))),
            int(item.get("aligned_chars") or 0),
        )
        for position, item in enumerate(lines)
    }
    target_character_count = sum(target_counts_by_line.values())
    if target_character_count <= 0:
        target_character_count = len(characters)
    indexed_anchors: set[tuple[int, int]] = set()
    unindexed_anchors = 0
    for character in characters:
        try:
            line_index = int(character["line_index"])
            char_index = int(character["char_index"])
        except (KeyError, TypeError, ValueError):
            unindexed_anchors += 1
            continue
        target_count = target_counts_by_line.get(line_index, 0)
        if target_count <= 0 or 0 <= char_index < target_count:
            indexed_anchors.add((line_index, char_index))
    aligned_character_count = min(
        target_character_count,
        len(indexed_anchors) + unindexed_anchors,
    )
    character_coverage = (
        aligned_character_count / target_character_count
        if target_character_count
        else 0.0
    )
    return {
        "line_count": line_count,
        "aligned_line_count": aligned_count,
        "all_lines_aligned": bool(line_count and aligned_count == line_count),
        "line_coverage": round(line_coverage, 4),
        "target_character_count": target_character_count,
        "aligned_character_count": aligned_character_count,
        "character_coverage": round(character_coverage, 4),
        "mean_character_score": round(mean_score, 5),
        "uniform_log_probability": round(uniform_log_probability, 5),
        "geometric_posterior_ratio_to_uniform": round(ratio, 3),
        "minimum_posterior_ratio": float(minimum_posterior_ratio),
        "quality_passed": bool(
            line_count
            and aligned_count == line_count
            and ratio >= minimum_posterior_ratio
        ),
    }


def run_ctc_alignment(
    lines: Sequence[LrcLine],
    wav_bytes: bytes,
    *,
    provider: Any | None = None,
    padding: float = 1.5,
    max_lines: int = 6,
    max_span: float = 28.0,
    minimum_posterior_ratio: float = 2.0,
) -> dict[str, Any]:
    if provider is None:
        from .wav2vec2_provider import get_wav2vec2_provider

        provider = get_wav2vec2_provider()
    runtime = provider.load_model()
    runtime.model.eval()
    waveform, sample_rate = provider.prepare_waveform(wav_bytes)
    characters: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    blocks_output: list[dict[str, Any]] = []
    for block_index, block in enumerate(
        make_lrc_blocks(lines, max_lines=max_lines, max_span=max_span),
        start=1,
    ):
        try:
            block_characters, block_dropped, report = _align_ctc_block(
                block,
                waveform,
                sample_rate,
                provider,
                runtime,
                padding=padding,
            )
            characters.extend(block_characters)
            dropped.extend(block_dropped)
            report["status"] = "aligned"
        except Exception as exc:
            report = {"status": "failed", "error": str(exc)}
        report["block_index"] = block_index
        report["line_indexes"] = [line.index for line in block]
        blocks_output.append(report)
    line_output = _ctc_line_results(lines, characters, dropped)
    vocab_size = int(getattr(runtime.model.config, "vocab_size", 1))
    summary = build_ctc_summary(
        line_output,
        characters,
        vocab_size=vocab_size,
        minimum_posterior_ratio=minimum_posterior_ratio,
    )
    return {
        "engine": "wav2vec2_ctc_forced_align",
        "summary": summary,
        "blocks": blocks_output,
        "lines": line_output,
        "characters": characters,
        "dropped_oov": dropped,
    }


def build_energy_profile(wav_bytes: bytes, *, frame_seconds: float = 0.02) -> dict[str, Any]:
    import numpy as np
    import soundfile as sf

    audio, sample_rate = sf.read(io.BytesIO(wav_bytes), dtype="float32")
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1)
    if int(sample_rate) != SAMPLE_RATE:
        import torch
        import torchaudio

        audio = torchaudio.functional.resample(torch.as_tensor(audio), int(sample_rate), SAMPLE_RATE).numpy()
        sample_rate = SAMPLE_RATE
    frame_samples = max(1, round(int(sample_rate) * frame_seconds))
    levels: list[float] = []
    for start in range(0, len(audio), frame_samples):
        frame = audio[start : start + frame_samples]
        mean_square = float(np.mean(np.square(frame, dtype=np.float64))) if len(frame) else 0.0
        levels.append(10.0 * math.log10(max(mean_square, 1e-12)))
    return {
        "levels": levels,
        "frame_seconds": frame_seconds,
        "duration": len(audio) / int(sample_rate),
    }


def _percentile(values: Sequence[float], fraction: float) -> float:
    if not values:
        return -120.0
    ordered = sorted(float(value) for value in values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def energy_voice_end(
    energy: Mapping[str, Any],
    *,
    line_start: float,
    last_anchor: float,
    maximum_end: float,
    silence_seconds: float = 0.18,
) -> tuple[float | None, dict[str, Any]]:
    levels = [float(value) for value in energy.get("levels", [])]
    step = float(energy.get("frame_seconds") or 0.02)
    first_index = max(0, int(max(line_start, last_anchor - 1.2) / step))
    last_index = min(len(levels), math.ceil(maximum_end / step))
    window = levels[first_index:last_index]
    if len(window) < 4:
        return None, {"reason": "energy_window_too_short"}
    noise = _percentile(window, 0.18)
    active = _percentile(window, 0.82)
    dynamic_range = active - noise
    if dynamic_range < 7.0:
        return None, {"reason": "energy_dynamic_range_low", "noise_db": round(noise, 2), "active_db": round(active, 2)}
    threshold = noise + max(5.0, dynamic_range * 0.38)
    search_index = max(first_index, int((last_anchor + 0.18) / step))
    needed = max(2, math.ceil(silence_seconds / step))
    low_run = 0
    for index in range(search_index, last_index):
        if levels[index] < threshold:
            low_run += 1
            if low_run >= needed:
                silence_start = (index - low_run + 1) * step
                return max(last_anchor + 0.16, silence_start), {
                    "reason": "sustained_silence",
                    "noise_db": round(noise, 2),
                    "active_db": round(active, 2),
                    "threshold_db": round(threshold, 2),
                }
        else:
            low_run = 0
    return maximum_end, {
        "reason": "voice_until_maximum",
        "noise_db": round(noise, 2),
        "active_db": round(active, 2),
        "threshold_db": round(threshold, 2),
    }


def _heuristic_tail(centers: Sequence[float]) -> float:
    gaps = [right - left for left, right in zip(centers, centers[1:]) if 0.03 <= right - left <= 1.5]
    typical = statistics.median(gaps) if gaps else 0.32
    return min(1.25, max(0.38, typical * 1.6))


def _renumber_and_trim(cues: Sequence[AlignedCue]) -> list[AlignedCue]:
    ordered = sorted(cues, key=lambda cue: (cue.start_time, cue.end_time, cue.original_line_num))
    trimmed: list[AlignedCue] = []
    for position, cue in enumerate(ordered):
        next_start = (
            ordered[position + 1].start_time
            if position + 1 < len(ordered)
            else None
        )
        end = max(cue.start_time, cue.end_time)
        if next_start is not None and end > next_start:
            end = max(cue.start_time + 0.12, next_start)
        trimmed.append(
            AlignedCue(
                line_num=position + 1,
                original_line_num=cue.original_line_num,
                text=cue.text,
                start_time=round(cue.start_time, 3),
                end_time=round(max(cue.start_time, end), 3),
                source=cue.source,
            )
        )
    return trimmed


def build_hybrid_cues(
    lines: Sequence[LrcLine],
    ctc_payload: Mapping[str, Any] | None,
    *,
    whisper_baseline: WhisperBaseline | None,
    preview_cues: Sequence[AlignedCue],
    energy: Mapping[str, Any] | None,
    minimum_duration: float = 0.55,
    line_ratio_threshold: float = 1.5,
    whisper_coverage_threshold: float = 0.80,
    minimum_line_target_coverage: float = 0.80,
    segments_by_line: Mapping[int, Sequence[str]] | None = None,
) -> tuple[list[AlignedCue], dict[str, Any]]:
    del preview_cues
    whisper_coverage_threshold = max(MIN_WHISPER_COVERAGE, float(whisper_coverage_threshold))
    line_ratio_threshold = max(MIN_CTC_LINE_POSTERIOR_RATIO, float(line_ratio_threshold))
    minimum_line_target_coverage = max(MIN_CTC_LINE_TARGET_COVERAGE, float(minimum_line_target_coverage))
    if whisper_baseline is None:
        raise AlignmentQualityError("Whisper did not provide a timed alignment baseline")
    if whisper_baseline.coverage < whisper_coverage_threshold:
        raise AlignmentQualityError(
            "Whisper mapped coverage "
            f"{whisper_baseline.coverage:.1%} is below required "
            f"{whisper_coverage_threshold:.1%}"
        )

    def whisper_for_line(line: LrcLine, *, source: str) -> list[AlignedCue]:
        group = list(whisper_baseline.cues_by_line.get(line.index, ()))
        if not group:
            raise AlignmentQualityError(
                f"Whisper did not produce timed cues for line {line.index + 1}"
            )
        return [
            AlignedCue(
                line_num=cue.line_num,
                original_line_num=cue.original_line_num,
                text=cue.text,
                start_time=cue.start_time,
                end_time=cue.end_time,
                source=source,
            )
            for cue in group
        ]

    summary = dict((ctc_payload or {}).get("summary") or {})
    summary_ratio = float(summary.get("geometric_posterior_ratio_to_uniform") or 0.0)
    all_lines_aligned = bool(summary.get("all_lines_aligned"))
    global_quality = bool(
        summary.get("quality_passed")
        and all_lines_aligned
        and summary_ratio >= MIN_CTC_GLOBAL_POSTERIOR_RATIO
    )
    if not global_quality or energy is None:
        selected: list[AlignedCue] = []
        for line in lines:
            selected.extend(
                whisper_for_line(line, source="whisper_global_fallback")
            )
        reason = "ctc_quality_failed" if not global_quality else "energy_profile_unavailable"
        return _renumber_and_trim(selected), {
            "selected_engine": "whisper_global_fallback",
            "selection_reason": reason,
            "ctc_lines": 0,
            "whisper_lines": len(lines),
            "preview_lines": 0,
        }

    ctc_lines = {int(item["index"]): dict(item) for item in (ctc_payload or {}).get("lines", [])}
    characters_by_line: dict[int, list[dict[str, Any]]] = {}
    for character in (ctc_payload or {}).get("characters", []):
        characters_by_line.setdefault(int(character["line_index"]), []).append(dict(character))
    uniform = float(summary.get("uniform_log_probability", -8.0))
    selected_cues: list[AlignedCue] = []
    dropped_indexes_by_line: dict[int, set[int]] = {}
    for item in (ctc_payload or {}).get("dropped_oov", []):
        try:
            dropped_indexes_by_line.setdefault(int(item["line_index"]), set()).add(
                int(item["char_index"])
            )
        except (KeyError, TypeError, ValueError):
            continue
    ctc_count = 0
    whisper_count = 0
    preview_count = 0

    def fallback_for_line(line: LrcLine) -> tuple[list[AlignedCue], str]:
        return (
            whisper_for_line(line, source="whisper_line_fallback"),
            "whisper",
        )

    prepared_first_starts: dict[int, float] = {}
    for line in lines:
        chars = sorted(characters_by_line.get(line.index, []), key=lambda item: int(item["char_index"]))
        if chars:
            prepared_first_starts[line.index] = max(0.0, float(chars[0]["start"]) - 0.08)

    for position, line in enumerate(lines):
        result = ctc_lines.get(line.index, {})
        mean_score = float(result.get("mean_score", -20.0))
        line_ratio = math.exp(mean_score - uniform)
        characters = sorted(
            characters_by_line.get(line.index, []),
            key=lambda item: int(item["char_index"]),
        )
        target_count = len(normalize_text(line.text))
        anchor_indexes = {
            int(item["char_index"])
            for item in characters
            if 0 <= int(item["char_index"]) < target_count
        }
        target_coverage = len(anchor_indexes) / target_count if target_count else 0.0
        dropped_indexes = {
            index
            for index in dropped_indexes_by_line.get(line.index, set())
            if 0 <= index < target_count
        }
        raw_oov = result.get("dropped_oov") or ""
        if dropped_indexes:
            oov_count = len(dropped_indexes)
        else:
            if isinstance(raw_oov, Sequence) and not isinstance(
                raw_oov, (str, bytes, bytearray)
            ):
                oov_count = sum(len(normalize_text(str(item))) for item in raw_oov)
            else:
                oov_count = len(normalize_text(str(raw_oov)))
        in_vocab_coverage = (
            max(0, target_count - oov_count) / target_count
            if target_count
            else 0.0
        )
        in_vocab_indexes = set(range(target_count)) - dropped_indexes
        if dropped_indexes and in_vocab_indexes:
            required_boundaries = {min(in_vocab_indexes), max(in_vocab_indexes)}
        elif target_count:
            required_boundaries = {0, target_count - 1}
        else:
            required_boundaries = set()
        has_boundary_anchors = bool(
            required_boundaries and required_boundaries.issubset(anchor_indexes)
        )
        if (
            str(result.get("status")) != "aligned"
            or line_ratio < line_ratio_threshold
            or not characters
            or not has_boundary_anchors
            or target_coverage < minimum_line_target_coverage
            or in_vocab_coverage < minimum_line_target_coverage
        ):
            fallback, fallback_source = fallback_for_line(line)
            selected_cues.extend(fallback)
            whisper_count += int(fallback_source == "whisper")
            preview_count += int(fallback_source == "preview")
            continue

        known = {
            int(item["char_index"]): {
                "start": float(item["start"]),
                "end": float(item["end"]),
                "score": float(item["score"]),
            }
            for item in characters
        }
        count = len(normalize_text(line.text))
        anchors = _interpolate_anchors(
            count,
            known,
            float(result.get("start", line.start)),
            float(result.get("end", line.end)),
        )
        centers = anchor_centers(anchors)
        if not centers:
            fallback, fallback_source = fallback_for_line(line)
            selected_cues.extend(fallback)
            whisper_count += int(fallback_source == "whisper")
            preview_count += int(fallback_source == "preview")
            continue
        line_start = max(0.0, float(anchors[0]["start"]) - 0.08)
        maximum_end = line.end
        next_start = next(
            (prepared_first_starts[next_line.index] for next_line in lines[position + 1 :] if next_line.index in prepared_first_starts),
            None,
        )
        if next_start is not None:
            maximum_end = min(maximum_end, next_start - 0.06)
        if energy is not None:
            maximum_end = min(maximum_end, float(energy.get("duration") or maximum_end))
        if maximum_end - line_start < 0.3:
            fallback, fallback_source = fallback_for_line(line)
            selected_cues.extend(fallback)
            whisper_count += int(fallback_source == "whisper")
            preview_count += int(fallback_source == "preview")
            continue
        minimum_step = 0.015
        clamped_centers: list[float] = []
        for center_index, center in enumerate(centers):
            lower = line_start + 0.01 + center_index * minimum_step
            upper = maximum_end - 0.01 - (len(centers) - center_index - 1) * minimum_step
            if upper < lower:
                clamped_centers = []
                break
            clamped_centers.append(min(upper, max(lower, center)))
        if not clamped_centers:
            fallback, fallback_source = fallback_for_line(line)
            selected_cues.extend(fallback)
            whisper_count += int(fallback_source == "whisper")
            preview_count += int(fallback_source == "preview")
            continue
        centers = clamped_centers
        line_end = min(maximum_end, centers[-1] + _heuristic_tail(centers))
        if energy is not None:
            detected, _details = energy_voice_end(
                energy,
                line_start=line_start,
                last_anchor=float(anchors[-1]["end"]),
                maximum_end=maximum_end,
            )
            if detected is not None:
                line_end = detected
        line_end = max(line_start + 0.3, min(maximum_end, line_end))
        intervals = character_intervals(centers, line_start=line_start, line_end=line_end)
        chunks, manual = _chunks_for_line(line, segments_by_line)
        raw_timed = _timed_chunks(
            line,
            intervals,
            chunks,
            source="ctc_blank_redistributed",
        )
        timed = raw_timed if manual else merge_short_timed_cues(raw_timed, minimum_duration)
        if timed:
            selected_cues.extend(timed)
            ctc_count += 1
        else:
            fallback, fallback_source = fallback_for_line(line)
            selected_cues.extend(fallback)
            whisper_count += int(fallback_source == "whisper")
            preview_count += int(fallback_source == "preview")

    return _renumber_and_trim(selected_cues), {
        "selected_engine": "ctc_whisper_energy_hybrid",
        "ctc_lines": ctc_count,
        "whisper_lines": whisper_count,
        "preview_lines": preview_count,
    }


def align_lrc(
    wav_bytes: bytes,
    lrc_bytes: bytes,
    *,
    provider: Any | None = None,
    whisper_provider: WhisperProvider | bool | None = None,
    vocal_wav_bytes: bytes | None = None,
    audio_duration: float | None = None,
    ctc_runner: CTCRunner | None = None,
    minimum_duration: float = 0.55,
    global_posterior_ratio: float = 2.0,
    line_posterior_ratio: float = 1.5,
    whisper_coverage_threshold: float = 0.80,
    segments_by_line: Mapping[int, Sequence[str]] | None = None,
) -> HybridAlignmentResult:
    """Align timestamped LRC with a required Whisper baseline and vocal-stem CTC.

    Providers and the optional CTC runner are injectable so unit tests never load
    model runtimes. The validated Whisper baseline always uses the original mix;
    CTC and energy refinement run only against an explicitly supplied vocal stem.
    segments_by_line uses one-based original LRC line numbers (numeric string
    keys are also accepted) and preserves those phrase boundaries exactly.
    """

    whisper_coverage_threshold = max(MIN_WHISPER_COVERAGE, float(whisper_coverage_threshold))
    global_posterior_ratio = max(MIN_CTC_GLOBAL_POSTERIOR_RATIO, float(global_posterior_ratio))
    line_posterior_ratio = max(MIN_CTC_LINE_POSTERIOR_RATIO, float(line_posterior_ratio))
    warnings: list[str] = []
    resolved_duration = audio_duration if audio_duration is not None else _wav_duration_seconds(wav_bytes)
    lines = parse_lrc_bytes(lrc_bytes, audio_duration=resolved_duration)
    alignment_wav_bytes = vocal_wav_bytes

    whisper_baseline: WhisperBaseline | None = None
    whisper_was_explicitly_empty = False
    if wav_bytes and whisper_provider is not False:
        try:
            active_whisper = whisper_provider or get_whisper_provider()
            transcription = active_whisper.transcribe(wav_bytes)  # type: ignore[union-attr]
            whisper_chars = _as_whisper_chars(
                transcription,
                audio_duration=float(resolved_duration or lines[-1].end),
            )
            if whisper_chars:
                whisper_baseline = build_whisper_baseline(
                    lines,
                    whisper_chars,
                    minimum_duration=minimum_duration,
                    segments_by_line=segments_by_line,
                )
            else:
                whisper_was_explicitly_empty = True
                warnings.append("Whisper 未返回带时间的字符")
        except Exception as exc:
            warnings.append(f"Whisper 基线不可用：{exc}")

    if whisper_was_explicitly_empty:
        raise AlignmentQualityError(
            "Whisper mapped coverage 0.0% is below required "
            f"{whisper_coverage_threshold:.1%}"
        )
    if whisper_baseline is None:
        detail = warnings[-1] if warnings else "Whisper timed alignment baseline is unavailable"
        raise AlignmentQualityError(detail)
    if whisper_baseline.coverage < whisper_coverage_threshold:
        raise AlignmentQualityError(
            "Whisper mapped coverage "
            f"{whisper_baseline.coverage:.1%} is below required "
            f"{whisper_coverage_threshold:.1%}"
        )

    ctc_payload: Mapping[str, Any] | None = None
    if alignment_wav_bytes:
        try:
            if ctc_runner is not None:
                ctc_payload = ctc_runner(lines, alignment_wav_bytes)
            else:
                ctc_payload = run_ctc_alignment(
                    lines,
                    alignment_wav_bytes,
                    provider=provider,
                    minimum_posterior_ratio=global_posterior_ratio,
                )
        except Exception as exc:
            warnings.append(f"CTC 强制对齐不可用：{exc}")

    energy: Mapping[str, Any] | None = None
    if alignment_wav_bytes:
        try:
            energy = build_energy_profile(alignment_wav_bytes)
        except Exception as exc:
            warnings.append(f"人声能量检测不可用：{exc}")

    cues, selection = build_hybrid_cues(
        lines,
        ctc_payload,
        whisper_baseline=whisper_baseline,
        preview_cues=(),
        energy=energy,
        minimum_duration=minimum_duration,
        line_ratio_threshold=line_posterior_ratio,
        whisper_coverage_threshold=whisper_coverage_threshold,
        segments_by_line=segments_by_line,
    )
    engine = str(selection.get("selected_engine") or "whisper_global_fallback")
    return HybridAlignmentResult(
        cues=tuple(cues),
        engine=engine,
        diagnostics={
            "selection": selection,
            "ctc_summary": dict((ctc_payload or {}).get("summary") or {}),
            "whisper_input": "original_mix",
            "ctc_input": "vocal_stem" if alignment_wav_bytes else None,
            "whisper_coverage": whisper_baseline.coverage,
            "whisper_mapped_characters": whisper_baseline.mapped_characters,
            "whisper_total_characters": whisper_baseline.total_characters,
            "whisper_line_coverages": dict(
                whisper_baseline.line_coverages
            ),
            "whisper_median_temporal_error": whisper_baseline.median_temporal_error,
            "warnings": warnings,
            "lrc_line_count": len(lines),
        },
    )


__all__ = [
    "AlignedCue",
    "AlignmentQualityError",
    "HybridAlignmentResult",
    "LrcLine",
    "TransformersWhisperProvider",
    "OpenAIWhisperProvider",
    "WhisperBaseline",
    "WhisperChar",
    "WhisperProvider",
    "align_lrc",
    "anchor_centers",
    "build_ctc_summary",
    "build_energy_profile",
    "build_hybrid_cues",
    "build_preview_cues",
    "build_whisper_baseline",
    "character_intervals",
    "cue_weight",
    "decode_lrc_bytes",
    "energy_voice_end",
    "get_whisper_provider",
    "is_credit",
    "make_lrc_blocks",
    "merge_short_chunks",
    "merge_short_timed_cues",
    "normalize_text",
    "parse_lrc_bytes",
    "reset_whisper_provider",
    "run_ctc_alignment",
    "split_lyric_text",
    "split_piece",
]
