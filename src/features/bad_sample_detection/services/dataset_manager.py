
import json
import hashlib
import numpy as np
import pickle
import os
import shutil
import datetime
from pathlib import Path

class DatasetManager:
    def __init__(self, data_dir="data"):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        
        self.metadata_file = self.data_dir / "metadata.json"
        self.embeddings_file = self.data_dir / "embeddings.pkl"
        
        self.metadata = self._load_metadata()
        self.embeddings = self._load_embeddings()
        self._migrate_legacy_clip_ids()

    def _normalize_video_path(self, video_path):
        return str(Path(video_path).resolve()).lower()

    def make_clip_id(self, video_path):
        normalized_path = self._normalize_video_path(video_path)
        return hashlib.sha1(normalized_path.encode("utf-8")).hexdigest()[:16]

    def _load_metadata(self):
        if self.metadata_file.exists():
            try:
                with open(self.metadata_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, ValueError) as e:
                print(f"Warning: Failed to load metadata ({e}). Starting with empty metadata.")
                return {}
        return {}

    def reload_metadata(self):
        self.metadata = self._load_metadata()
        return self.metadata

    def _load_embeddings(self):
        if self.embeddings_file.exists():
            try:
                with open(self.embeddings_file, "rb") as f:
                    return pickle.load(f)
            except (EOFError, pickle.UnpicklingError) as e:
                print(f"Warning: Failed to load embeddings ({e}). Starting with empty embeddings.")
                return {}
        return {}

    def reload_embeddings(self):
        self.embeddings = self._load_embeddings()
        return self.embeddings

    def _merge_metadata_record(self, current, incoming, clip_id):
        if current is None:
            merged = dict(incoming)
            merged["clip_id"] = clip_id
            merged["id_version"] = 2
            return merged

        merged = dict(current)
        incoming_status = incoming.get("status", "unlabeled")
        current_status = current.get("status", "unlabeled")

        if current_status == "unlabeled" and incoming_status != "unlabeled":
            merged["status"] = incoming_status

        if merged.get("prediction") is None and incoming.get("prediction") is not None:
            merged["prediction"] = incoming.get("prediction")

        if not merged.get("video_path") and incoming.get("video_path"):
            merged["video_path"] = incoming.get("video_path")

        merged["clip_id"] = clip_id
        merged["id_version"] = 2
        return merged

    def _migrate_legacy_clip_ids(self):
        migrated_metadata = {}
        migrated_embeddings = {}
        changed = False

        for old_clip_id, meta in self.metadata.items():
            video_path = meta.get("video_path")
            if not video_path:
                migrated_metadata[old_clip_id] = dict(meta)
                continue

            new_clip_id = self.make_clip_id(video_path)
            if old_clip_id != new_clip_id or meta.get("id_version") != 2 or meta.get("clip_id") != new_clip_id:
                changed = True

            merged_meta = self._merge_metadata_record(
                migrated_metadata.get(new_clip_id),
                meta,
                new_clip_id
            )
            migrated_metadata[new_clip_id] = merged_meta

            embedding = self.embeddings.get(old_clip_id)
            if embedding is not None:
                if new_clip_id not in migrated_embeddings or len(migrated_embeddings[new_clip_id]) != 517:
                    migrated_embeddings[new_clip_id] = embedding

        for clip_id, embedding in self.embeddings.items():
            if clip_id not in migrated_embeddings and clip_id in migrated_metadata:
                migrated_embeddings[clip_id] = embedding

        if changed:
            self.metadata = migrated_metadata
            self.embeddings = migrated_embeddings
            self.save_metadata()
            self.save_embeddings()
            print("Migrated legacy clip IDs to path-based stable IDs.")

    def _atomic_write_json(self, filename: Path, data):
        filename = Path(filename)
        tmp = filename.with_suffix(filename.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, filename)

    def save_metadata(self, backup_suffix=None):
        filename = self.metadata_file
        if backup_suffix:
            filename = self.data_dir / f"metadata_{backup_suffix}.json"
        self._atomic_write_json(filename, self.metadata)

    def backup_metadata_with_timestamp(self, reason="label"):
        try:
            if not self.metadata_file.exists():
                return None

            history_dir = self.data_dir / "metadata_history"
            history_dir.mkdir(parents=True, exist_ok=True)

            ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            safe_reason = str(reason).strip().replace(" ", "_") or "backup"
            dest = history_dir / f"metadata_{safe_reason}_{ts}.json"
            shutil.copy2(self.metadata_file, dest)
            return dest
        except Exception as e:
            print(f"Warning: Failed to backup metadata ({e}).")
            return None

    def save_metadata_with_timestamp_backup(self, reason="label"):
        self.save_metadata()
        self.backup_metadata_with_timestamp(reason=reason)

    def save_embeddings(self, backup_suffix=None):
        filename = self.embeddings_file
        if backup_suffix:
            filename = self.data_dir / f"embeddings_{backup_suffix}.pkl"
            
        with open(filename, "wb") as f:
            pickle.dump(self.embeddings, f)

    def add_sample(self, clip_id, video_path, embedding, status="unlabeled"):
        clip_id = clip_id or self.make_clip_id(video_path)
        self.metadata[clip_id] = {
            "clip_id": clip_id,
            "video_path": str(video_path),
            "status": status,  # unlabeled, good, bad
            "prediction": None,
            "confidence": None,
            "id_version": 2
        }
        self.embeddings[clip_id] = embedding
        # Auto-save or manual save? Let's manual save for batch processing.

    def get_unlabeled_samples(self):
        return [k for k, v in self.metadata.items() if v["status"] == "unlabeled"]

    def get_labeled_samples(self):
        """
        Returns (embeddings, labels)
        Only includes explicitly labeled good/bad samples for training.
        """
        keys = [k for k, v in self.metadata.items() if v["status"] in ["good", "bad"]]
        if not keys:
            return None, None
            
        # Filter out keys that don't have embeddings (shouldn't happen but safe to check)
        keys = [k for k in keys if k in self.embeddings]
        
        # Get list of embeddings
        raw_embeddings = [self.embeddings[k] for k in keys]
        
        # Check for inhomogeneous shapes - STRICTLY enforce 517
        valid_indices = [i for i, e in enumerate(raw_embeddings) if e.shape == (517,)]
        if len(valid_indices) < len(raw_embeddings):
            print(f"Warning: Dropping {len(raw_embeddings) - len(valid_indices)} samples with non-517 dimensions.")
            keys = [keys[i] for i in valid_indices]
            raw_embeddings = [raw_embeddings[i] for i in valid_indices]
            
        embeddings = np.array(raw_embeddings)
        # good -> 0, bad -> 1
        labels = np.array([0 if self.metadata[k]["status"] == "good" else 1 for k in keys])
        return embeddings, labels

    def update_status(self, clip_id, status):
        if clip_id in self.metadata:
            current = self.metadata[clip_id].get("status")
            if current != status:
                self.metadata[clip_id]["status"] = status
                self.save_metadata_with_timestamp_backup(reason="label")

    def update_prediction(self, clip_id, probability):
        if clip_id in self.metadata:
            self.metadata[clip_id]["prediction"] = float(probability)
            
