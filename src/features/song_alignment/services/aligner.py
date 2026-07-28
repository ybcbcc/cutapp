from typing import List, Tuple

from .wav2vec2_provider import get_wav2vec2_provider


def model_dir() -> str:
    return get_wav2vec2_provider().model_dir()


def _read_lyrics_lines(txt: str) -> List[str]:
    return [ln.strip() for ln in txt.splitlines() if ln.strip()]


def _load_model():
    runtime = get_wav2vec2_provider().load_model()
    return runtime.processor, runtime.model


def _prepare_waveform(wav_bytes: bytes):
    return get_wav2vec2_provider().prepare_waveform(wav_bytes)


def _tokens_for_text(lines: List[str], processor):
    tokens = []
    clean_text = ""
    char_map = []
    for line_idx, line in enumerate(lines):
        for ch in line:
            token_ids = processor.tokenizer(ch, add_special_tokens=False).input_ids
            if token_ids:
                tokens.extend(token_ids)
                clean_text += ch
                char_map.append(line_idx)
    return tokens, clean_text, char_map


def _fallback_even_lines(lines: List[str], total_seconds: float | None = None) -> List[Tuple[int, str, float, float]]:
    per = 2.0 if total_seconds is None else max(0.1, total_seconds / len(lines))
    out = []
    current = 0.0
    for index, text in enumerate(lines, start=1):
        start = current
        end = current + per
        out.append((index, text, round(start, 3), round(end, 3)))
        current = end
    return out


def align(data_wav: bytes, txt: str) -> List[Tuple[int, str, float, float]]:
    lines = _read_lyrics_lines(txt)
    if not lines:
        return []
    if not data_wav:
        return _fallback_even_lines(lines)

    provider = get_wav2vec2_provider()
    runtime = provider.load_model()
    processor = runtime.processor
    model = runtime.model
    torch = provider.torch()
    forced_align = provider.torchaudio_functional()

    waveform, sample_rate = provider.prepare_waveform(data_wav)
    inputs = processor(waveform, sampling_rate=16000, return_tensors="pt", padding=True)
    input_values = inputs.input_values.to(runtime.device)
    with torch.no_grad():
        logits = model(input_values).logits
    emissions = torch.log_softmax(logits, dim=-1)[0].cpu().detach()
    tok_ids, clean_text, char_map = _tokens_for_text(lines, processor)
    if not tok_ids or not clean_text:
        total_seconds = waveform.shape[0] / sample_rate
        return _fallback_even_lines(lines, total_seconds)

    targets = torch.tensor(tok_ids, dtype=torch.int32)
    blank_id = 0
    if hasattr(model.config, "pad_token_id") and model.config.pad_token_id is not None:
        blank_id = model.config.pad_token_id
    try:
        aligned_tokens, scores = forced_align.forced_align(
            emissions.unsqueeze(0),
            targets.unsqueeze(0),
            input_lengths=torch.tensor([emissions.shape[0]]),
            target_lengths=torch.tensor([targets.shape[0]]),
            blank=blank_id,
        )
        spans = forced_align.merge_tokens(aligned_tokens[0], scores[0])
    except Exception:
        total_seconds = waveform.shape[0] / sample_rate
        return _fallback_even_lines(lines, total_seconds)

    ratio = waveform.shape[0] / emissions.shape[0] / sample_rate
    out_json = []
    current_line_idx = -1
    line_start_time = 0.0
    line_text = ""
    prev_end_time = 0.0
    for index, span in enumerate(spans):
        if index >= len(char_map):
            break
        line_idx = char_map[index]
        char = clean_text[index]
        start_time = span.start * ratio
        end_time = span.end * ratio
        if line_idx != current_line_idx:
            if current_line_idx != -1:
                out_json.append((current_line_idx + 1, line_text, round(line_start_time, 2), round(prev_end_time, 2)))
            current_line_idx = line_idx
            line_start_time = start_time
            line_text = ""
        line_text += char
        prev_end_time = end_time
    if current_line_idx != -1:
        out_json.append((current_line_idx + 1, line_text, round(line_start_time, 2), round(prev_end_time, 2)))
    return out_json
