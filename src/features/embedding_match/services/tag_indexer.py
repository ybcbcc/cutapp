import json
import os
import pickle
import numpy as np
from pathlib import Path
from uuid import uuid4
from typing import Iterable, List, Dict, Set, Tuple

from core.paths import REPOSITORY_ROOT
from .matching import get_embedder


DEFAULT_LIBRARY_ROOT = Path(
    os.environ.get("LIBRARY_ROOT", str(REPOSITORY_ROOT / "media"))
)


def get_analysis_data_root() -> Path:
    return DEFAULT_LIBRARY_ROOT


def iter_analysis_json_files(data_dir: str | Path) -> Iterable[Path]:
    data_path = Path(data_dir)
    if not data_path.exists():
        return []
    if data_path.is_file():
        return [data_path] if data_path.suffix.lower() == ".json" else []
    if data_path.name.lower() == "video":
        return list(data_path.glob("*.json"))
    return [path for path in data_path.rglob("*.json") if path.parent.name.lower() == "json"]


class TagIndexer:
    def __init__(self, index_dir: str = "."):
        self.index_dir = Path(index_dir)
        self.object_index_path = self.index_dir / "object_index.pkl"
        self.emotion_index_path = self.index_dir / "emotion_index.pkl"
        self.action_index_path = self.index_dir / "action_index.pkl"
        self.embedder = get_embedder()
        self.object_tags: List[str] = []
        self.object_vectors: np.ndarray = None
        self.object_file_map: Dict[str, List[str]] = {}
        self.emotion_tags: List[str] = []
        self.emotion_vectors: np.ndarray = None
        self.emotion_file_map: Dict[str, List[str]] = {}
        self.action_tags: List[str] = []
        self.action_vectors: np.ndarray = None
        self.action_file_map: Dict[str, List[str]] = {}

    def build_index(self, data_dir: str | Path | Iterable[str | Path]):
        try:
            self.load_index()
        except Exception:
            pass
        old_object_tags = list(self.object_tags)
        old_emotion_tags = list(self.emotion_tags)
        old_action_tags = list(self.action_tags)
        old_object_vectors = self.object_vectors
        old_emotion_vectors = self.emotion_vectors
        old_action_vectors = self.action_vectors
        data_paths = (
            [Path(data_dir)]
            if isinstance(data_dir, (str, Path))
            else [Path(item) for item in data_dir]
        )
        unique_objects: Set[str] = set()
        unique_emotions: Set[str] = set()
        unique_actions: Set[str] = set()
        self.object_file_map = {}
        self.emotion_file_map = {}
        self.action_file_map = {}
        json_files: List[Path] = []
        seen_json_files: Set[str] = set()
        for data_path in data_paths:
            for json_file in iter_analysis_json_files(data_path):
                key = os.path.normcase(str(json_file.resolve()))
                if key not in seen_json_files:
                    seen_json_files.add(key)
                    json_files.append(json_file)
        for json_file in json_files:
            try:
                content = json.loads(json_file.read_text(encoding="utf-8"))
                video_path = content.get("file_path") or str(json_file)
                objects = []
                if isinstance(content.get("objects"), list):
                    objects = content.get("objects") or []
                elif isinstance(content.get("visual_tags"), dict) and isinstance(content["visual_tags"].get("objects"), list):
                    objects = content["visual_tags"].get("objects") or []
                persons = content.get("persons") if isinstance(content.get("persons"), list) else []
                combined_objects = list(objects) + list(persons)
                for obj in combined_objects:
                    if obj and isinstance(obj, str):
                        obj = obj.strip()
                        if not obj:
                            continue
                        unique_objects.add(obj)
                        self.object_file_map.setdefault(obj, []).append(video_path)
                emotions: List[str] = []
                if isinstance(content.get("emotion"), list):
                    emotions = content.get("emotion") or []
                elif isinstance(content.get("emotion_tags"), dict):
                    et = content.get("emotion_tags") or {}
                    main_emo = et.get("main")
                    sub_emo = et.get("sub")
                    emotions = [x for x in [main_emo, sub_emo] if x]
                for emo in emotions:
                    if emo and isinstance(emo, str):
                        e = emo.strip()
                        if not e:
                            continue
                        unique_emotions.add(e)
                        self.emotion_file_map.setdefault(e, []).append(video_path)
                actions: List[str] = []
                if isinstance(content.get("actions"), list):
                    actions = content.get("actions") or []
                elif isinstance(content.get("motion_features"), dict) and isinstance(content["motion_features"].get("actions"), list):
                    actions = content["motion_features"].get("actions") or []
                elif isinstance(content.get("raw_extraction"), dict) and isinstance(content["raw_extraction"].get("actions"), list):
                    actions = content["raw_extraction"].get("actions") or []
                for act in actions:
                    if act and isinstance(act, str):
                        a = act.strip()
                        if not a:
                            continue
                        unique_actions.add(a)
                        self.action_file_map.setdefault(a, []).append(video_path)
            except Exception:
                continue
        self.object_tags = sorted(list(unique_objects))
        self.emotion_tags = sorted(list(unique_emotions))
        self.action_tags = sorted(list(unique_actions))
        self.object_vectors = self._sync_vectors(self.object_tags, old_object_tags, old_object_vectors)
        self.emotion_vectors = self._sync_vectors(self.emotion_tags, old_emotion_tags, old_emotion_vectors)
        self.action_vectors = self._sync_vectors(self.action_tags, old_action_tags, old_action_vectors)
        self.save_index()

    def _sync_vectors(self, tags: List[str], old_tags: List[str], old_vectors: np.ndarray) -> np.ndarray:
        if not tags:
            return np.array([], dtype=np.float32)
        if old_vectors is None or not old_tags:
            return self._compute_vectors(tags)
        old_index = {t: i for i, t in enumerate(old_tags)}
        vecs: List[np.ndarray] = []
        for t in tags:
            i = old_index.get(t)
            if i is None:
                vecs.append(np.array(self.embedder.embed(t), dtype=np.float32))
            else:
                vecs.append(np.array(old_vectors[i], dtype=np.float32))
        return np.array(vecs, dtype=np.float32)

    def _compute_vectors(self, tags: List[str]) -> np.ndarray:
        if not tags:
            return np.array([], dtype=np.float32)
        vecs = []
        for tag in tags:
            vecs.append(self.embedder.embed(tag))
        return np.array(vecs, dtype=np.float32)

    def save_index(self):
        self._save_single_index(self.object_index_path, self.object_tags, self.object_vectors, self.object_file_map)
        self._save_single_index(self.emotion_index_path, self.emotion_tags, self.emotion_vectors, self.emotion_file_map)
        self._save_single_index(self.action_index_path, self.action_tags, self.action_vectors, self.action_file_map)

    def _save_single_index(self, path: Path, tags: List[str], vectors: np.ndarray, file_map: Dict[str, List[str]]):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        try:
            with open(temp_path, "wb") as f:
                pickle.dump({"tags": tags, "vectors": vectors, "file_map": file_map}, f)
            os.replace(temp_path, path)
        finally:
            if temp_path.exists():
                temp_path.unlink()

    def load_index(self):
        if self.object_index_path.exists():
            d = self._load_single_index(self.object_index_path)
            self.object_tags = d["tags"]
            self.object_vectors = d["vectors"]
            self.object_file_map = d.get("file_map", {})
        if self.emotion_index_path.exists():
            d = self._load_single_index(self.emotion_index_path)
            self.emotion_tags = d["tags"]
            self.emotion_vectors = d["vectors"]
            self.emotion_file_map = d.get("file_map", {})
        if self.action_index_path.exists():
            d = self._load_single_index(self.action_index_path)
            self.action_tags = d["tags"]
            self.action_vectors = d["vectors"]
            self.action_file_map = d.get("file_map", {})

    def _load_single_index(self, path: Path) -> Dict:
        with open(path, "rb") as f:
            return pickle.load(f)

    def search(self, query: str, category: str = "object", top_k: int = 5) -> List[Tuple[str, float, List[str]]]:
        if self.object_vectors is None:
            self.load_index()
        if category == "object":
            tags, vectors, file_map = self.object_tags, self.object_vectors, self.object_file_map
        elif category == "emotion":
            tags, vectors, file_map = self.emotion_tags, self.emotion_vectors, self.emotion_file_map
        elif category == "action":
            tags, vectors, file_map = self.action_tags, self.action_vectors, self.action_file_map
        else:
            raise ValueError("Category must be 'object', 'emotion', or 'action'")
        if vectors is None or len(vectors) == 0:
            return []
        query_vec = np.array(self.embedder.embed(query), dtype=np.float32)
        scores = np.dot(vectors, query_vec)
        top_indices = np.argsort(scores)[::-1][:top_k]
        results = []
        for idx in top_indices:
            tag = tags[idx]
            score = float(scores[idx])
            files = file_map.get(tag, [])
            results.append((tag, score, files))
        return results
