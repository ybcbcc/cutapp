import json
import math
import re
import os
import threading
from pathlib import Path
from typing import List, Tuple, Dict, Optional

from core.model_cache import huggingface_cache_dir


class LyricLine:
    def __init__(self, line_num: int, text: str, start_time: float, end_time: float) -> None:
        self.line_num = line_num
        self.text = text
        self.start_time = float(start_time)
        self.end_time = float(end_time)

    @property
    def duration(self) -> float:
        return max(0.0, self.end_time - self.start_time)


class VideoItem:
    def __init__(self, path: str) -> None:
        self.path = path
        name = Path(path).stem
        name = re.sub(r"[_\\-]+", " ", name)
        self.description = name.strip()
        self._emb: Optional[List[float]] = None

    @property
    def embedding(self) -> Optional[List[float]]:
        return self._emb

    @embedding.setter
    def embedding(self, v: List[float]) -> None:
        self._emb = v


def _cos(a: List[float], b: List[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class ZhEmbedder:
    def __init__(self, name: str, device: str) -> None:
        from transformers import AutoModel, AutoTokenizer

        self.name = name
        self.device = device
        cache = _get_model_dir()
        cache.mkdir(parents=True, exist_ok=True)
        self.tok = AutoTokenizer.from_pretrained(name, local_files_only=False, cache_dir=str(cache))
        self.model = AutoModel.from_pretrained(name, local_files_only=False, cache_dir=str(cache))
        self.model.to(device)
        self.model.eval()

    def embed(self, text: str) -> List[float]:
        import torch

        with torch.no_grad():
            inputs = self.tok(text, return_tensors="pt", truncation=True, max_length=256)
            try:
                inputs = {k: v.to(self.device) for k, v in inputs.items()}
                out = self.model(**inputs)
            except Exception:
                self.model.to("cpu")
                self.device = "cpu"
                inputs = {k: v.to(self.device) for k, v in inputs.items()}
                out = self.model(**inputs)
            last = out.last_hidden_state
            mask = inputs.get("attention_mask")
            if mask is None:
                vec = last[:, 0, :]
            else:
                m = mask.unsqueeze(-1).type_as(last)
                sumed = (last * m).sum(dim=1)
                denom = m.sum(dim=1).clamp(min=1e-6)
                vec = sumed / denom
            v = vec.squeeze(0).detach().cpu().float().numpy().tolist()
            n = math.sqrt(sum(x * x for x in v))
            if n > 0:
                v = [x / n for x in v]
            return v


_EMBEDDER: Optional[ZhEmbedder] = None
_EMBEDDER_LOCK = threading.Lock()


def get_embedder() -> ZhEmbedder:
    import torch

    global _EMBEDDER
    if _EMBEDDER is not None:
        return _EMBEDDER
    with _EMBEDDER_LOCK:
        if _EMBEDDER is not None:
            return _EMBEDDER
        name = os.environ.get("EMBEDDING_MODEL_NAME") or "hfl/chinese-bert-wwm"
        device = "cuda" if torch.cuda.is_available() else "cpu"
        try:
            _EMBEDDER = ZhEmbedder(name, device)
            return _EMBEDDER
        except Exception:
            _EMBEDDER = ZhEmbedder("bert-base-chinese", device)
            return _EMBEDDER


def _get_model_dir() -> Path:
    return huggingface_cache_dir()

def embed_model_dir() -> str:
    return str(_get_model_dir())

def embed_model_info() -> Dict[str, str]:
    e = get_embedder()
    return {"name": e.name, "device": e.device, "path": embed_model_dir()}


def load_lyrics(json_path: str) -> List[LyricLine]:
    data = json.loads(Path(json_path).read_text(encoding="utf-8"))
    items: List[Tuple[int, str, float, float]] = []
    for it in data:
        ln = int(it.get("line_num", 0))
        tx = str(it.get("text", ""))
        st = float(it.get("start_time", 0.0))
        et = float(it.get("end_time", it.get("start_time", 0.0)))
        items.append((ln, tx, st, et))
    lines: List[LyricLine] = []
    for i, (ln, tx, st, et) in enumerate(items):
        if i + 1 < len(items):
            ne = float(items[i + 1][2])
        else:
            ne = et
        lines.append(LyricLine(ln, tx, st, ne))
    return lines


def index_videos(video_dir: str, recursive: bool = False) -> List[VideoItem]:
    items: List[VideoItem] = []
    p = Path(video_dir)
    if not p.exists() or not p.is_dir():
        return items
    iterator = p.rglob("*") if recursive else p.iterdir()
    for f in iterator:
        if f.is_file() and f.suffix.lower() in {".mp4", ".avi", ".mov"}:
            items.append(VideoItem(str(f)))
    return items


def top_k_for_line(line: LyricLine, videos: List[VideoItem], k: int) -> List[Tuple[VideoItem, float]]:
    emb = get_embedder()
    lv = emb.embed(line.text)
    scored: List[Tuple[VideoItem, float]] = []
    for vi in videos:
        if vi.embedding is None:
            vi.embedding = emb.embed(vi.description)
        s = _cos(lv, vi.embedding)
        scored.append((vi, s))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[: max(1, k)]


def match_all(lines: List[LyricLine], videos: List[VideoItem], k: int) -> Dict[int, List[Tuple[VideoItem, float]]]:
    res: Dict[int, List[Tuple[VideoItem, float]]] = {}
    for ln in lines:
        res[ln.line_num] = top_k_for_line(ln, videos, k)
    return res
