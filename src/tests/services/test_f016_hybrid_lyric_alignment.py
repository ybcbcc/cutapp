from __future__ import annotations

import io
import sys
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from core.model_cache import MODEL_CACHE_ENV
from features.song_alignment.services.hybrid_aligner import (
    AlignedCue,
    AlignmentQualityError,
    HybridAlignmentResult,
    LrcLine,
    OpenAIWhisperProvider,
    WhisperBaseline,
    WhisperChar,
    _as_whisper_chars,
    _global_whisper_mapping,
    align_lrc,
    build_ctc_summary,
    build_hybrid_cues,
    build_preview_cues,
    build_whisper_baseline,
    character_intervals,
    cue_weight,
    energy_voice_end,
    make_lrc_blocks,
    merge_short_chunks,
    parse_lrc_bytes,
    split_lyric_text,
)


def test_lrc_parser_preserves_windows_multi_timestamps_encoding_and_filters_credits() -> None:
    content = (
        "[ar:陈奕迅]\n"
        "[00:01.00][00:02.00]爱情转移\n"
        "[00:04.00]作词：林夕\n"
        "[00:06.00]我把这陈年风褛\n"
        "[00:09.00]TW-A53-00-00205\n"
    ).encode("gb18030")

    lines = parse_lrc_bytes(content, audio_duration=12.0)

    assert [(line.start, line.end, line.text) for line in lines] == [
        (1.0, 2.0, "爱情转移"),
        (2.0, 6.0, "爱情转移"),
        (6.0, 12.0, "我把这陈年风褛"),
    ]


def test_lrc_parser_applies_global_offset_regardless_of_tag_position() -> None:
    lines = parse_lrc_bytes(
        b"[00:01.00]A\n[offset:+500]\n[00:02.00]B\n",
        audio_duration=4.0,
    )

    assert [(line.start, line.end, line.text) for line in lines] == [
        (1.5, 2.5, "A"),
        (2.5, 4.0, "B"),
    ]


def test_lrc_credit_filter_is_anchored_and_keeps_ordinary_lyric_prose() -> None:
    content = (
        "[ti:夜空中最亮的星]\n"
        "[ar:逃跑计划]\n"
        "[00:01.00]词曲：某某\n"
        "[00:02.00]ISRC: CN-Z01-26-00001\n"
        "[00:03.00]© 2026 Example Music\n"
        "[00:03.50]版权编号：EXAMPLE-2026\n"
        "[00:04.00]夜空中最亮的星 - 逃跑计划\n"
        "[00:05.00]这段词曲写给你\n"
        "[00:06.00]我听见和声在远方\n"
        "[00:07.00]等发行后的春天\n"
    ).encode()

    lines = parse_lrc_bytes(content, audio_duration=9.0)

    assert [line.text for line in lines] == [
        "这段词曲写给你",
        "我听见和声在远方",
        "等发行后的春天",
    ]


def test_semantic_splitter_preserves_dictionary_and_custom_phrase_boundaries() -> None:
    assert split_lyric_text("爱情转移") == ["爱情转移"]
    assert split_lyric_text("我看见天空") == ["我看见天空"]
    assert split_lyric_text("与你再相逢的时候") == ["与你", "再相逢的时候"]
    assert split_lyric_text("夜空中最亮的星") == ["夜空中", "最亮的星"]
    assert split_lyric_text("不堪回首生死之交") == ["不堪回首", "生死之交"]
    assert split_lyric_text("HelloWorld2026") == ["HelloWorld2026"]
    assert cue_weight("AB中") == pytest.approx(2.1)


def test_whisper_payload_without_explicit_timestamps_is_rejected() -> None:
    assert _as_whisper_chars({"text": "ABCDE"}, audio_duration=4.0) == []
    assert _as_whisper_chars([{"text": "ABCDE"}], audio_duration=4.0) == []


def test_openai_whisper_provider_uses_validated_small_model_parameters() -> None:
    wav = io.BytesIO()
    with wave.open(wav, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(b"\x00\x00" * 160)

    captured = {}

    class FakeModel:
        def transcribe(self, audio, **kwargs):
            captured["sample_count"] = len(audio)
            captured["kwargs"] = kwargs
            return {"segments": []}

    provider = OpenAIWhisperProvider()
    provider._load_model = lambda: FakeModel()

    result = provider.transcribe(wav.getvalue())

    assert result == {"segments": []}
    assert provider.model_name == "small"
    assert captured["sample_count"] == 160
    assert captured["kwargs"] == {
        "language": "Chinese",
        "task": "transcribe",
        "word_timestamps": True,
        "condition_on_previous_text": False,
        "beam_size": 5,
        "best_of": 5,
        "verbose": False,
        "fp16": False,
    }


def test_openai_whisper_provider_serializes_load_and_transcribe_across_threads(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(MODEL_CACHE_ENV, str(tmp_path))
    wav = io.BytesIO()
    with wave.open(wav, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(b"\x00\x00" * 160)

    provider = OpenAIWhisperProvider()
    state_lock = threading.Lock()
    state = {
        "loads": 0,
        "active_transcribes": 0,
        "maximum_concurrent_transcribes": 0,
    }

    class FakeModel:
        def transcribe(self, _audio, **_kwargs):
            with state_lock:
                state["active_transcribes"] += 1
                state["maximum_concurrent_transcribes"] = max(
                    state["maximum_concurrent_transcribes"],
                    state["active_transcribes"],
                )
            time.sleep(0.02)
            with state_lock:
                state["active_transcribes"] -= 1
            return {"segments": []}

    fake_model = FakeModel()

    def fake_whisper_load_model(model_name, **kwargs):
        assert model_name == "small"
        assert kwargs == {
            "device": "cpu",
            "download_root": str(tmp_path / "whisper"),
        }
        time.sleep(0.02)
        with state_lock:
            state["loads"] += 1
        return fake_model

    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
    )
    monkeypatch.setitem(
        sys.modules, "whisper", SimpleNamespace(load_model=fake_whisper_load_model)
    )
    wav_bytes = wav.getvalue()

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(provider.transcribe, [wav_bytes] * 4))

    assert results == [
        {"segments": []},
        {"segments": []},
        {"segments": []},
        {"segments": []},
    ]
    assert state["loads"] == 1
    assert state["maximum_concurrent_transcribes"] == 1


def test_whisper_replace_spans_count_as_mapped_with_weaker_confidence() -> None:
    lines = [LrcLine(index=0, start=1.0, end=4.0, text="ABCDE")]
    whisper_chars = [
        WhisperChar(char, 1.0 + index * 0.5, 1.4 + index * 0.5, 0.8)
        for index, char in enumerate("AXYZE")
    ]

    mapping = _global_whisper_mapping(list("ABCDE"), whisper_chars)
    baseline = build_whisper_baseline(lines, whisper_chars)

    assert set(mapping) == set(range(5))
    assert mapping[0].probability == pytest.approx(0.8)
    assert mapping[1].probability == pytest.approx(0.8 * 0.42)
    assert mapping[2].probability == pytest.approx(0.8 * 0.42)
    assert mapping[3].probability == pytest.approx(0.8 * 0.42)
    assert mapping[4].probability == pytest.approx(0.8)
    assert baseline.mapped_characters == 5
    assert baseline.total_characters == 5
    assert baseline.coverage == pytest.approx(1.0)
    assert baseline.line_coverages[0] == pytest.approx(1.0)


def test_love_like_tide_reference_beam_transcript_maps_above_quality_gate() -> None:
    lrc_text = (
        "不问你为何流眼泪不在乎你心里还有谁且让我给你安慰"
        "不论结局是喜是悲走过千山万水在我心里你永远是那么美"
        "YEAHYEAH既然爱了就不后悔再多的苦我也愿意背"
        "我的爱如潮水爱如潮水将我向你推紧紧跟随"
        "爱如潮水它将你我包围我再也不愿见你在深夜里买醉"
        "不愿别的男人见识你的妩媚你该知道这样会让我心碎"
        "答应我你从此不在深夜里徘徊不要轻易尝试放纵的滋味"
        "你可知道这样会让我心碎既然爱了就无怨无悔"
        "再多的苦我也愿意背我的爱如潮水爱如潮水将我向你推"
        "紧紧跟随爱如潮水它将你我包围"
        "我再也不愿见你在深夜里买醉不愿别的男人见识你的妩媚"
        "你该知道这样会让我心碎答应我你从此不在深夜里徘徊"
        "不要轻易尝试放纵的滋味你可知道这样会让我心碎"
        "我再也不愿见你在深夜里买醉不愿别的男人见识你的妩媚"
        "你该知道这样会让我心碎答应我你从此不在深夜里徘徊"
        "不要轻易尝试放纵的滋味你可知道这样会让我心碎"
    )
    asr_text = (
        "词不问你为何流眼泪不在乎你心里还有谁却让我给你安慰"
        "不论结局是喜是悲走过千山万水在我心里你永远是那么美"
        "既然爱了就不后悔再多的苦我也愿意背我的爱如潮水"
        "爱如潮水将我向你推静静跟随爱如潮水它将你我包围"
        "我再也不愿见你在深夜里埋醉不愿别的男人坚持你的抚慰"
        "你该知道这样会让我心碎答应我你从此不再深夜里徘徊"
        "不要轻易尝试放纵的滋味你可知道这样会让我心碎ZITHERP"
        "既然安了就无怨无悔再多的苦我也愿一杯我的爱如潮水"
        "爱如潮水将我向你推紧紧跟随爱如潮水它将你我防卫"
        "我再也不愿见你在深夜里埋醉不愿别的男人见识你的父妹"
        "你该知道这样会让我心灰答应我已从此不在深夜里徘徊"
        "不要轻易尝试放纵的滋味你可知道这样会让我心碎"
        "我再也不愿见你在深夜里埋醉不愿别的男人见识你的父妹"
        "你可知道这样会让我心碎答应我你从此不再深夜里徘徊"
        "不要轻易尝试放纵的滋味你可知道这样会让我心碎词"
    )
    whisper_chars = [
        WhisperChar(char, index * 0.1, index * 0.1 + 0.08, 0.8)
        for index, char in enumerate(asr_text)
    ]

    mapping = _global_whisper_mapping(list(lrc_text), whisper_chars)

    assert len(lrc_text) == 363
    assert len(asr_text) == 364
    assert len(mapping) == 355
    assert len(mapping) / len(lrc_text) == pytest.approx(0.977961, abs=1e-6)


def test_preview_is_proportional_and_merges_chunks_that_would_flash() -> None:
    line = LrcLine(index=0, start=2.0, end=2.8, text="爱情转移")

    preview = build_preview_cues([line], minimum_duration=0.55)

    assert [(cue.text, cue.start_time, cue.end_time) for cue in preview] == [
        ("爱情转移", 2.0, 2.8)
    ]
    assert merge_short_chunks(["爱", "情", "转移"], 0.9, minimum_duration=0.55) == ["爱情转移"]


def test_lrc_blocks_respect_local_line_and_span_limits() -> None:
    lines = [
        LrcLine(index=index, start=float(index * 5), end=float(index * 5 + 4), text=str(index))
        for index in range(7)
    ]

    blocks = make_lrc_blocks(lines, max_lines=3, max_span=11.0)

    assert [[line.index for line in block] for block in blocks] == [[0, 1, 2], [3, 4, 5], [6]]


def test_blank_time_is_redistributed_between_character_centers() -> None:
    intervals = character_intervals([1.15, 2.05], line_start=1.0, line_end=2.8)

    assert intervals[0][0] == 1.0
    assert intervals[0][1] == intervals[1][0]
    assert intervals[1][1] == 2.8
    assert intervals[0][1] == pytest.approx(1.6)


def test_energy_tail_stops_at_sustained_silence() -> None:
    step = 0.02
    levels = [-70.0] * 50 + [-20.0] * 50 + [-70.0] * 50

    end, details = energy_voice_end(
        {"levels": levels, "frame_seconds": step, "duration": 3.0},
        line_start=1.0,
        last_anchor=1.5,
        maximum_end=2.8,
    )

    assert end is not None
    assert 1.95 <= end <= 2.05
    assert details["reason"] == "sustained_silence"


def _fallback_baseline(line: LrcLine) -> WhisperBaseline:
    cue = AlignedCue(
        line_num=0,
        original_line_num=1,
        text=line.text,
        start_time=1.1,
        end_time=2.1,
        source="whisper_baseline",
    )
    return WhisperBaseline(
        cues_by_line={0: (cue,)},
        coverage=1.0,
        mapped_characters=len(line.text),
        total_characters=len(line.text),
    )


def test_global_and_per_line_ctc_quality_gates_fall_back_to_whisper() -> None:
    line = LrcLine(index=0, start=1.0, end=3.0, text="你好")
    preview = build_preview_cues([line])
    baseline = _fallback_baseline(line)
    global_failure = {
        "summary": {"quality_passed": False, "uniform_log_probability": -8.0},
        "lines": [],
        "characters": [],
    }

    cues, selection = build_hybrid_cues(
        [line],
        global_failure,
        whisper_baseline=baseline,
        preview_cues=preview,
        energy=None,
    )

    assert selection["selected_engine"] == "whisper_global_fallback"
    assert cues[0].source == "whisper_global_fallback"

    per_line_failure = {
        "summary": {
            "quality_passed": True,
            "all_lines_aligned": True,
            "geometric_posterior_ratio_to_uniform": 2.5,
            "uniform_log_probability": -8.0,
        },
        "lines": [
            {
                "index": 0,
                "status": "aligned",
                "start": 1.2,
                "end": 2.0,
                "mean_score": -8.0,
            }
        ],
        "characters": [
            {"line_index": 0, "char_index": 0, "start": 1.2, "end": 1.3, "score": -8.0},
            {"line_index": 0, "char_index": 1, "start": 1.8, "end": 1.9, "score": -8.0},
        ],
    }
    cues, selection = build_hybrid_cues(
        [line],
        per_line_failure,
        whisper_baseline=baseline,
        preview_cues=preview,
        energy={},
        line_ratio_threshold=1.5,
    )
    assert selection["selected_engine"] == "ctc_whisper_energy_hybrid"
    assert selection["ctc_lines"] == 0
    assert selection["whisper_lines"] == 1
    assert cues[0].source == "whisper_line_fallback"


def test_ctc_summary_compares_posterior_with_uniform_baseline() -> None:
    lines = [{"status": "aligned"}, {"status": "aligned"}]
    characters = [{"score": -2.0}, {"score": -2.0}]

    summary = build_ctc_summary(lines, characters, vocab_size=100)

    assert summary["uniform_log_probability"] == pytest.approx(-4.60517)
    assert summary["geometric_posterior_ratio_to_uniform"] > 13
    assert summary["quality_passed"] is True


def test_partial_global_ctc_quality_fails_and_uses_full_whisper_baseline() -> None:
    lines = [
        LrcLine(index=0, start=0.0, end=2.0, text="AB"),
        LrcLine(index=1, start=2.0, end=4.0, text="CD"),
        LrcLine(index=2, start=4.0, end=6.0, text="EF"),
    ]
    line_results = [
        {"index": 0, "text": "AB", "status": "aligned", "aligned_chars": 2, "mean_score": -1.0, "start": 0.2, "end": 1.2},
        {"index": 1, "text": "CD", "status": "aligned", "aligned_chars": 2, "mean_score": -1.0, "start": 2.2, "end": 3.2},
        {"index": 2, "text": "EF", "status": "lrc_fallback", "aligned_chars": 0, "mean_score": -20.0, "start": 4.0, "end": 6.0},
    ]
    characters = [
        {"line_index": 0, "char_index": 0, "start": 0.2, "end": 0.3, "score": -1.0},
        {"line_index": 0, "char_index": 1, "start": 1.1, "end": 1.2, "score": -1.0},
        {"line_index": 1, "char_index": 0, "start": 2.2, "end": 2.3, "score": -1.0},
        {"line_index": 1, "char_index": 1, "start": 3.1, "end": 3.2, "score": -1.0},
    ]
    summary = build_ctc_summary(line_results, characters, vocab_size=100)
    baseline = WhisperBaseline(
        cues_by_line={
            line.index: (
                AlignedCue(0, line.index + 1, line.text, line.start, line.end, "whisper_baseline"),
            )
            for line in lines
        },
        coverage=1.0,
        mapped_characters=6,
        total_characters=6,
    )

    cues, selection = build_hybrid_cues(
        lines,
        {"summary": summary, "lines": line_results, "characters": characters},
        whisper_baseline=baseline,
        preview_cues=build_preview_cues(lines),
        energy=None,
    )

    assert summary["line_coverage"] == pytest.approx(2 / 3, abs=0.0001)
    assert summary["character_coverage"] == pytest.approx(2 / 3, abs=0.0001)
    assert summary["quality_passed"] is False
    assert selection["selected_engine"] == "whisper_global_fallback"
    assert selection["ctc_lines"] == 0
    assert selection["whisper_lines"] == 3
    assert all(cue.source == "whisper_global_fallback" for cue in cues)


def test_per_line_missing_boundary_anchor_and_low_oov_coverage_use_whisper() -> None:
    line = LrcLine(index=0, start=1.0, end=3.0, text="ABCD")
    baseline = WhisperBaseline(
        cues_by_line={0: (AlignedCue(0, 1, "ABCD", 1.1, 2.5, "whisper_baseline"),)},
        coverage=1.0,
        mapped_characters=4,
        total_characters=4,
    )
    payload = {
        "summary": {
            "quality_passed": True,
            "all_lines_aligned": True,
            "geometric_posterior_ratio_to_uniform": 2.5,
            "uniform_log_probability": -8.0,
        },
        "lines": [
            {
                "index": 0,
                "status": "aligned",
                "start": 1.1,
                "end": 2.0,
                "mean_score": -1.0,
                "dropped_oov": "CD",
            }
        ],
        "characters": [
            {"line_index": 0, "char_index": 0, "start": 1.1, "end": 1.2, "score": -1.0},
            {"line_index": 0, "char_index": 1, "start": 1.4, "end": 1.5, "score": -1.0},
        ],
    }

    cues, selection = build_hybrid_cues(
        [line],
        payload,
        whisper_baseline=baseline,
        preview_cues=build_preview_cues([line]),
        energy={},
    )

    assert selection["selected_engine"] == "ctc_whisper_energy_hybrid"
    assert selection["ctc_lines"] == 0
    assert selection["whisper_lines"] == 1
    assert [cue.source for cue in cues] == ["whisper_line_fallback"]


def test_overlap_trim_preserves_minimum_previous_duration() -> None:
    line = LrcLine(index=0, start=1.0, end=3.0, text="AB")
    baseline = WhisperBaseline(
        cues_by_line={
            0: (
                AlignedCue(0, 1, "A", 1.0, 2.0, "whisper_baseline"),
                AlignedCue(0, 1, "B", 1.05, 2.5, "whisper_baseline"),
            )
        },
        coverage=1.0,
        mapped_characters=2,
        total_characters=2,
    )

    cues, _selection = build_hybrid_cues(
        [line],
        {"summary": {"quality_passed": False}},
        whisper_baseline=baseline,
        preview_cues=build_preview_cues([line]),
        energy=None,
    )

    assert cues[0].end_time == pytest.approx(1.12)
    assert cues[0].duration == pytest.approx(0.12)
    assert cues[1].start_time == pytest.approx(1.05)


def test_poor_empty_and_unavailable_whisper_are_hard_failures() -> None:
    class PoorWhisper:
        def transcribe(self, _wav_bytes):
            return [WhisperChar("A", 1.0, 1.2, 0.9)]

    class UnavailableWhisper:
        def transcribe(self, _wav_bytes):
            raise RuntimeError("model unavailable")

    class EmptyWhisper:
        def transcribe(self, _wav_bytes):
            return []

    def failed_ctc(_lines, _wav_bytes):
        return {
            "summary": {"quality_passed": False, "uniform_log_probability": -8.0},
            "lines": [],
            "characters": [],
        }

    with pytest.raises(AlignmentQualityError, match="required 80.0%"):
        align_lrc(
            b"fake-wav",
            b"[00:01.00]ABCDE",
            audio_duration=4.0,
            whisper_provider=PoorWhisper(),
            ctc_runner=failed_ctc,
            whisper_coverage_threshold=0.1,
        )

    with pytest.raises(AlignmentQualityError, match="0.0%"):
        align_lrc(
            b"fake-wav",
            b"[00:01.00]ABCDE",
            audio_duration=4.0,
            whisper_provider=EmptyWhisper(),
            ctc_runner=failed_ctc,
        )

    with pytest.raises(AlignmentQualityError, match="model unavailable"):
        align_lrc(
            b"fake-wav",
            b"[00:01.00]ABCDE",
            audio_duration=4.0,
            whisper_provider=UnavailableWhisper(),
            ctc_runner=failed_ctc,
        )


def test_manual_phrase_boundaries_survive_preview_whisper_and_ctc_paths() -> None:
    line = LrcLine(index=0, start=1.0, end=4.0, text="ABCDE")
    segments = {"1": ["A", "BC", "DE"]}
    preview = build_preview_cues([line], segments_by_line=segments)
    whisper = build_whisper_baseline(
        [line],
        [
            WhisperChar(char, 1.0 + index * 0.5, 1.4 + index * 0.5, 0.95)
            for index, char in enumerate(line.text)
        ],
        segments_by_line=segments,
    )
    characters = [
        {
            "line_index": 0,
            "char_index": index,
            "start": 1.0 + index * 0.5,
            "end": 1.4 + index * 0.5,
            "score": -1.0,
        }
        for index in range(len(line.text))
    ]
    ctc_lines = [
        {
            "index": 0,
            "text": line.text,
            "status": "aligned",
            "aligned_chars": len(line.text),
            "start": 1.0,
            "end": 3.4,
            "mean_score": -1.0,
            "dropped_oov": "",
        }
    ]
    summary = build_ctc_summary(ctc_lines, characters, vocab_size=100)
    ctc_cues, selection = build_hybrid_cues(
        [line],
        {"summary": summary, "lines": ctc_lines, "characters": characters},
        whisper_baseline=whisper,
        preview_cues=preview,
        energy={},
        segments_by_line=segments,
    )

    assert [cue.text for cue in preview] == ["A", "BC", "DE"]
    assert [cue.text for cue in whisper.cues_by_line[0]] == ["A", "BC", "DE"]
    assert selection["ctc_lines"] == 1
    assert [cue.text for cue in ctc_cues] == ["A", "BC", "DE"]

    class FakeWhisper:
        def transcribe(self, _wav_bytes):
            return [
                WhisperChar(char, 1.0 + index * 0.5, 1.4 + index * 0.5, 0.95)
                for index, char in enumerate(line.text)
            ]

    result = align_lrc(
        b"fake-wav",
        b"[00:01.00]ABCDE",
        audio_duration=4.0,
        whisper_provider=FakeWhisper(),
        ctc_runner=lambda _lines, _wav: {
            "summary": {"quality_passed": False, "uniform_log_probability": -8.0},
            "lines": [],
            "characters": [],
        },
        segments_by_line=segments,
    )
    assert [cue.text for cue in result.cues] == ["A", "BC", "DE"]


def test_align_lrc_facade_uses_injected_whisper_and_ctc_without_loading_models() -> None:
    lyric = "爱情转移"

    class FakeWhisper:
        def transcribe(self, _wav_bytes):
            return [
                WhisperChar(char, 1.0 + index * 0.5, 1.4 + index * 0.5, 0.95)
                for index, char in enumerate(lyric)
            ]

    def failed_ctc(_lines, _wav_bytes):
        return {
            "summary": {
                "quality_passed": False,
                "uniform_log_probability": -8.0,
                "geometric_posterior_ratio_to_uniform": 0.5,
            },
            "lines": [],
            "characters": [],
        }

    result = align_lrc(
        b"fake-wav",
        f"[00:01.00]{lyric}".encode(),
        audio_duration=4.0,
        whisper_provider=FakeWhisper(),
        ctc_runner=failed_ctc,
    )

    assert result.engine == "whisper_global_fallback"
    assert "".join(cue.text for cue in result.cues) == lyric
    assert result.aligned_lines == [cue.as_tuple() for cue in result.cues]
    assert result.diagnostics["ctc_input"] is None
    assert all(cue.source != "lrc_proportional_preview" for cue in result.cues)


def test_align_lrc_routes_vocal_stem_to_whisper_and_ctc() -> None:
    captured = {}

    class FakeWhisper:
        def transcribe(self, wav_bytes):
            captured["whisper"] = wav_bytes
            return [WhisperChar("爱", 1.0, 1.4, 0.9)]

    def fake_ctc(_lines, wav_bytes):
        captured["ctc"] = wav_bytes
        return {
            "summary": {"quality_passed": False, "uniform_log_probability": -8.0},
            "lines": [],
            "characters": [],
        }

    align_lrc(
        b"original-mix",
        "[00:01.00]爱".encode(),
        vocal_wav_bytes=b"vocal-stem",
        audio_duration=2.0,
        whisper_provider=FakeWhisper(),
        ctc_runner=fake_ctc,
    )

    assert captured == {"whisper": b"original-mix", "ctc": b"vocal-stem"}


def test_song_alignment_payload_routes_raw_lrc_to_hybrid_facade(monkeypatch) -> None:
    from features.song_alignment.api import routes

    raw_lrc = "[00:01.00]爱情转移".encode()
    fake_result = HybridAlignmentResult(
        cues=(
            AlignedCue(1, 1, "爱情", 1.0, 2.0, "whisper_global_fallback"),
            AlignedCue(2, 1, "转移", 2.0, 3.0, "whisper_global_fallback"),
        ),
        engine="whisper_global_fallback",
        diagnostics={"selection": {"selected_engine": "whisper_global_fallback"}},
    )
    captured = {}

    def fake_align_lrc(wav_bytes, lrc_bytes, **kwargs):
        captured["inputs"] = (wav_bytes, lrc_bytes, kwargs)
        return fake_result

    def fake_timeline(lines, wav, **kwargs):
        captured["lines"] = lines
        return SimpleNamespace(lines=[{"line_num": 1}], coverage={"gap_count": 0})

    monkeypatch.setattr(routes, "align_lrc", fake_align_lrc)
    monkeypatch.setattr(routes, "build_instrumental_timeline", fake_timeline)

    payload = routes.build_alignment_payload(b"wav", "爱情转移", lrc_bytes=raw_lrc)

    assert captured["inputs"] == (b"wav", raw_lrc, {"vocal_wav_bytes": None})
    assert captured["lines"] == fake_result.aligned_lines
    assert payload["alignment"]["engine"] == "whisper_global_fallback"


def test_plain_text_alignment_keeps_legacy_aligner(monkeypatch) -> None:
    from features.song_alignment.api import routes

    monkeypatch.setattr(routes, "align", lambda wav, text: [(1, text, 0.0, 2.0)])
    monkeypatch.setattr(
        routes,
        "align_lrc",
        lambda *_args, **_kwargs: pytest.fail("plain TXT must not invoke hybrid LRC alignment"),
    )
    monkeypatch.setattr(
        routes,
        "build_instrumental_timeline",
        lambda lines, wav, **kwargs: SimpleNamespace(lines=[{"line_num": 1}], coverage={}),
    )

    payload = routes.build_alignment_payload(b"wav", "普通文本")

    assert payload == {"lines": [{"line_num": 1}], "coverage": {}}
