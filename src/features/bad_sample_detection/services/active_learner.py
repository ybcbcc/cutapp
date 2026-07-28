
import os
import glob
import numpy as np
from pathlib import Path
from tqdm import tqdm
import torch
import threading
import time
import os
import shutil
import datetime
from concurrent.futures import ThreadPoolExecutor

from .feature_extractor import FeatureExtractor
from .model_service import ClassifierService
from .dataset_manager import DatasetManager

class ActiveLearner:
    def __init__(self, data_dir="data", model_path="model.pth"):
        self.data_dir = Path(data_dir)
        self.dataset_manager = DatasetManager(data_dir=data_dir)
        # We need multiple extractors for multi-threading? 
        # Actually CLIP model inference is heavy, multiple threads on one GPU might not help much due to GIL and CUDA locking.
        # But video IO (cv2.VideoCapture) is I/O bound.
        # So we can use ThreadPool for IO and preprocessing, but model inference should be batched or locked.
        # For simplicity and safety with CLIP, let's use a lock for model inference.
        self.feature_extractor = FeatureExtractor()  # Loads CLIP
        self.model_lock = threading.Lock()
        
        # Updated input_dim to 517 (512 + 1 + 3 + 1)
        self.classifier = ClassifierService(model_path=model_path, input_dim=517)
        self.data_lock = threading.Lock() # Protect dataset_manager writes

    def _process_single_video(self, video_path):
        """
        Worker function for processing a single video safely.
        """
        try:
            clip_id = self.dataset_manager.make_clip_id(video_path)
            
            # 1. Check if already exists (Read-only check, safe without lock if dict is not modifying)
            # But metadata might be modified by other threads.
            # Python dict reads are atomic, but let's be safe.
            with self.data_lock:
                if clip_id in self.dataset_manager.metadata:
                    existing_emb = self.dataset_manager.embeddings.get(clip_id)
                    if existing_emb is not None and len(existing_emb) == 517:
                        return None # Skip
            
            # 2. Extract features (Heavy computation + IO)
            # process_video internally uses self.model.
            # We need to ensure thread safety for the model if it's not thread-safe.
            # PyTorch models are generally thread-safe for inference, but let's see.
            # FeatureExtractor uses self.model.get_image_features
            # The bottleneck is likely CV2 IO.
            
            # We pass the lock to feature_extractor or wrap the call?
            # Let's wrap the critical section inside FeatureExtractor or here.
            # Actually, let's allow parallel IO, but lock the GPU inference part if needed.
            # But FeatureExtractor.process_video does everything mixed.
            
            # For now, let's run process_video freely. If CLIP crashes, we add lock.
            # PyTorch `forward` is thread-safe on CUDA usually.
            with self.model_lock:
                embedding = self.feature_extractor.process_video(video_path)
            
            if embedding is not None:
                # 3. Write result (Critical section)
                with self.data_lock:
                    self.dataset_manager.add_sample(clip_id, video_path, embedding)
                    return 1 # Success count
                    
        except Exception as e:
            print(f"Error processing {video_path}: {e}")
            return None
        return 0

    def scan_and_extract(self, video_dir, max_workers=8):
        """
        Scan directory (recursively) for videos, extract embeddings for new ones using Multi-threading.
        Also cleans up metadata for files that no longer exist in the scanned directory.
        """
        with self.data_lock:
            self.dataset_manager.reload_metadata()
            self.dataset_manager.reload_embeddings()

        # Recursive glob for .mp4 files
        video_files = []
        for root, dirs, files in os.walk(video_dir):
            for file in files:
                if file.lower().endswith(".mp4"):
                    video_files.append(os.path.join(root, file))
        
        # 0. Sync: Clean up missing files (Garbage Collection)
        # Note: This logic assumes that if a file is in metadata AND matches the current scan directory pattern,
        # but is NOT in video_files, it should be deleted.
        # But we must be careful: video_dir might be just ONE of many directories user has.
        # We shouldn't delete metadata for files in OTHER directories.
        
        # So, we filter metadata to find entries that belong to THIS video_dir but are missing.
        # Check by path prefix?
        
        abs_video_dir = os.path.abspath(video_dir)
        print(f"Syncing metadata for directory (recursive): {abs_video_dir}")
        
        ids_to_remove = []
        # Create a set of normalized absolute paths for current files
        current_file_paths = {os.path.abspath(vp) for vp in video_files}
        
        with self.data_lock:
             for clip_id, meta in self.dataset_manager.metadata.items():
                 # Check if this clip belongs to the current directory being scanned
                 path = meta.get("video_path", "")
                 if not path: continue
                 
                 # Check if path is inside video_dir
                 # Simple string check or pathlib
                 try:
                     p = os.path.abspath(path)
                     # Check if p starts with abs_video_dir
                     if p.startswith(abs_video_dir):
                         # It belongs to this dir tree. Is it in current_file_paths?
                         if p not in current_file_paths:
                             # File is missing from disk!
                             if meta.get("status") != "deleted": # Don't remove if we already marked it deleted
                                 ids_to_remove.append(clip_id)
                 except:
                     pass
        
        if ids_to_remove:
            print(f"Found {len(ids_to_remove)} missing files in {video_dir}. Removing from database...")
            with self.data_lock:
                for cid in ids_to_remove:
                    if cid in self.dataset_manager.metadata:
                        del self.dataset_manager.metadata[cid]
                    if cid in self.dataset_manager.embeddings:
                        del self.dataset_manager.embeddings[cid]
                self.dataset_manager.save_metadata()
                self.dataset_manager.save_embeddings()
        
        # Optimize: Filter files BEFORE submitting to thread pool
        # This prevents flooding the thread pool with thousands of skipped tasks
        new_video_files = []
        skipped_count = 0
        
        print("Checking for existing embeddings...")
        for vp in video_files:
             clip_id = self.dataset_manager.make_clip_id(vp)
             # Check cache
             # The key issue is clip_id collision if multiple videos have same filename (stem) in different folders.
             # DatasetManager currently uses 'clip_id' (filename without extension) as key.
             # If you have E:\A\video1.mp4 and E:\B\video1.mp4, they collide!
             # This is a critical bug in DatasetManager design if filenames are not unique globally.
             
             # Assuming unique filenames for now, let's check why it skipped 0.
             # Maybe metadata is loaded but embeddings are missing/None/wrong dimension?
             # User said "Status Update: {'total_samples': 86679...}". So metadata has 86679 entries.
             # But "Skipped 0 existing". This means for ALL 142579 files, the condition below failed.
             
             if clip_id in self.dataset_manager.metadata:
                 existing_emb = self.dataset_manager.embeddings.get(clip_id)
                 # Debug: print failure reason for first few
                 # if skipped_count < 5 and (existing_emb is None or len(existing_emb) != 517):
                 #    print(f"Debug: {clip_id} exists but needs extraction. Emb: {type(existing_emb)} Len: {len(existing_emb) if existing_emb is not None else 'None'}")
                 
                 if existing_emb is not None and len(existing_emb) == 517:
                     skipped_count += 1
                     continue
             new_video_files.append(vp)
             
        print(f"Found {len(video_files)} videos. Skipped {skipped_count} existing. Processing {len(new_video_files)} new videos.")
        
        if not new_video_files:
            return 0
            
        new_count = 0
        
        # Use ThreadPoolExecutor for parallel processing
        # Adjust max_workers based on CPU/GPU capability. 4 is conservative.
        print(f"Starting parallel scan with {max_workers} workers...")
        
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            # Submit ONLY new tasks
            futures = [executor.submit(self._process_single_video, vp) for vp in new_video_files]
            
            # Monitor progress
            for i, future in tqdm(enumerate(futures), total=len(futures), desc="Extracting embeddings"):
                result = future.result()
                if result == 1:
                    new_count += 1
                    
                # Periodic save (Thread-safe due to data_lock)
                if i > 0 and i % 1000 == 0:
                    with self.data_lock:
                        # Save regular
                        self.dataset_manager.save_metadata()
                        self.dataset_manager.save_embeddings()
                        
                        # Save backup with timestamp (Breakpoint protection)
                        # We use simple rotation or timestamp. Let's use a rotation index based on count.
                        backup_idx = (i // 5000) % 3  # Keep 3 rolling backups
                        self.dataset_manager.save_metadata(backup_suffix=f"backup_{backup_idx}")
                        self.dataset_manager.save_embeddings(backup_suffix=f"backup_{backup_idx}")
        
        # Final save
        if new_count > 0:
            with self.data_lock:
                self.dataset_manager.save_metadata()
                self.dataset_manager.save_embeddings()
        
        return new_count

    def train_iteration(self, epochs=10):
        """
        Train the classifier on current labeled data.
        """
        with self.data_lock:
            self.dataset_manager.reload_metadata()
            self.dataset_manager.reload_embeddings()
        embeddings, labels = self.dataset_manager.get_labeled_samples()
        if embeddings is None or len(embeddings) < 10:
            print("Not enough labeled data to train (need at least 10 samples).")
            return False
            
        good_count = int(np.sum(labels == 0))
        bad_count = int(np.sum(labels == 1))
        print(f"Training on {len(embeddings)} samples... good={good_count}, bad={bad_count}")
        
        # Strictly use 517 dim, ignore others
        if embeddings.shape[1] != 517:
             print(f"Warning: Found data with dimension {embeddings.shape[1]}, but model expects 517.")
             print("Filtering to keep ONLY 517-dim samples...")
             
             valid_indices = [i for i, emb in enumerate(embeddings) if len(emb) == 517]
             if len(valid_indices) < len(embeddings):
                 print(f"Dropped {len(embeddings) - len(valid_indices)} samples (likely old 516-dim).")
                 embeddings = embeddings[valid_indices]
                 labels = labels[valid_indices]
                 
             if len(embeddings) < 10:
                 print("Not enough valid 517-dim samples. Please SCAN first to update embeddings.")
                 return False

        self.classifier.train(embeddings, labels, epochs=epochs)
        return True

    def predict_unlabeled(self):
        """
        Predict 'bad' probability for all unlabeled samples.
        """
        start_ts = time.time()
        with self.data_lock:
            self.dataset_manager.reload_metadata()
            self.dataset_manager.reload_embeddings()
        unlabeled_ids = self.dataset_manager.get_unlabeled_samples()
        if not unlabeled_ids:
            print("Prediction finished: no unlabeled samples.")
            return []

        valid_ids = []
        valid_embeddings = []
        missing_embedding = 0
        bad_dim = 0
        for uid in unlabeled_ids:
            embedding = self.dataset_manager.embeddings.get(uid)
            if embedding is None:
                missing_embedding += 1
                continue
            emb = np.asarray(embedding).reshape(-1)
            if emb.shape[0] != 517:
                bad_dim += 1
                continue
            valid_ids.append(uid)
            valid_embeddings.append(emb)

        if not valid_ids:
            print(
                f"Prediction finished: 0 valid samples (unlabeled={len(unlabeled_ids)}, "
                f"missing_embedding={missing_embedding}, bad_dim={bad_dim})."
            )
            return []

        print(
            f"Prediction started: unlabeled={len(unlabeled_ids)}, valid={len(valid_ids)}, "
            f"missing_embedding={missing_embedding}, bad_dim={bad_dim}."
        )
        probs = self.classifier.predict(valid_embeddings, batch_size=2048)

        with self.data_lock:
            for uid, prob in zip(valid_ids, probs):
                self.dataset_manager.metadata[uid]["prediction"] = float(prob)

            self.dataset_manager.save_metadata()

        elapsed = time.time() - start_ts
        print(
            f"Prediction finished: updated={len(valid_ids)} samples, "
            f"saved metadata.json, elapsed={elapsed:.2f}s."
        )
        return list(zip(valid_ids, probs))

    def _normalize_vec(self, v):
        v = np.asarray(v, dtype=np.float32).reshape(-1)
        if v.shape[0] < 512:
            return None
        v = v[:512]
        norm = np.linalg.norm(v)
        if norm < 1e-12:
            return None
        return v / norm

    def _pick_diverse_indices(self, candidate_indices, uids, needed, selected_uids, similarity_threshold=0.97):
        picked = []
        selected_vecs = []

        for uid in selected_uids:
            emb = self.dataset_manager.embeddings.get(uid)
            if emb is None:
                continue
            vec = self._normalize_vec(emb)
            if vec is not None:
                selected_vecs.append(vec)

        for idx in candidate_indices:
            if len(picked) >= needed:
                break

            uid = uids[idx]
            if uid in selected_uids:
                continue

            emb = self.dataset_manager.embeddings.get(uid)
            if emb is None:
                picked.append(idx)
                selected_uids.add(uid)
                continue

            vec = self._normalize_vec(emb)
            if vec is None:
                picked.append(idx)
                selected_uids.add(uid)
                continue

            if selected_vecs:
                sims = np.dot(np.stack(selected_vecs), vec)
                if float(np.max(sims)) >= similarity_threshold:
                    continue

            picked.append(idx)
            selected_uids.add(uid)
            selected_vecs.append(vec)

        return picked

    def get_candidates(self, n=10, strategy="mix", seed=None, max_prob=None):
        with self.data_lock:
            self.dataset_manager.reload_metadata()
            self.dataset_manager.reload_embeddings()

        unlabeled_ids = self.dataset_manager.get_unlabeled_samples()
        if not unlabeled_ids:
            return []

        uids = []
        probs = []
        paths = []
        pred_valid = []
        for uid in unlabeled_ids:
            meta = self.dataset_manager.metadata.get(uid)
            if not meta:
                continue
            prob = meta.get("prediction", None)
            if prob is None:
                pred_valid.append(False)
                prob = 0.0
            else:
                pred_valid.append(True)
            uids.append(uid)
            probs.append(float(prob))
            paths.append(meta.get("video_path"))

        if not uids:
            return []

        probs_arr = np.asarray(probs, dtype=np.float32)
        total = len(uids)
        n = int(min(max(1, n), total))

        if strategy == "low":
            threshold = 0.2 if max_prob is None else float(max_prob)
            threshold = float(max(0.0, min(1.0, threshold)))
            eligible = [i for i in range(total) if pred_valid[i] and float(probs_arr[i]) < threshold]
            if not eligible:
                return []

            eligible.sort(key=lambda i: float(probs_arr[i]))
            selected_uids = set()
            picked_indices = self._pick_diverse_indices(
                eligible,
                uids,
                min(n, len(eligible)),
                selected_uids,
                similarity_threshold=0.99
            )

            if len(picked_indices) < min(n, len(eligible)):
                for i in eligible:
                    if len(picked_indices) >= min(n, len(eligible)):
                        break
                    if uids[i] in selected_uids:
                        continue
                    picked_indices.append(i)
                    selected_uids.add(uids[i])

            picked_indices = picked_indices[:n]
            picked_indices.sort(key=lambda i: float(probs_arr[i]))
            return [(uids[i], float(probs_arr[i]), paths[i]) for i in picked_indices]

        if strategy == "top":
            top_idx = np.argsort(-probs_arr)[:n]
            return [(uids[i], float(probs_arr[i]), paths[i]) for i in top_idx]

        rng = np.random.default_rng(seed)
        sorted_idx = np.argsort(probs_arr)

        n_high = int(round(n * 0.4))
        n_uniform = int(round(n * 0.4))
        n_random = max(0, n - n_high - n_uniform)

        high_pool_size = min(total, max(n_high * 20, 200))
        high_pool_idx = sorted_idx[-high_pool_size:][::-1]

        selected_uids = set()
        picked_indices = []

        if n_high > 0:
            picked_indices.extend(
                self._pick_diverse_indices(
                    high_pool_idx,
                    uids,
                    n_high,
                    selected_uids
                )
            )

        if n_uniform > 0 and len(picked_indices) < n:
            ranks = np.linspace(0, total - 1, num=n_uniform, dtype=int)
            window = max(10, total // 200)
            uniform_candidates = []
            for r in ranks:
                left = max(0, r - window)
                right = min(total, r + window + 1)
                choices = sorted_idx[left:right]
                if len(choices) == 0:
                    continue
                uniform_candidates.append(int(rng.choice(choices)))

            rng.shuffle(uniform_candidates)
            need = min(n_uniform, n - len(picked_indices))
            picked_indices.extend(
                self._pick_diverse_indices(
                    uniform_candidates,
                    uids,
                    need,
                    selected_uids
                )
            )

        if n_random > 0 and len(picked_indices) < n:
            remaining = [i for i in range(total) if uids[i] not in selected_uids]
            rng.shuffle(remaining)
            need = min(n_random, n - len(picked_indices))
            picked_indices.extend(
                self._pick_diverse_indices(
                    remaining,
                    uids,
                    need,
                    selected_uids,
                    similarity_threshold=0.99
                )
            )

        if len(picked_indices) < n:
            remaining = [i for i in range(total) if uids[i] not in selected_uids]
            remaining_sorted = sorted(remaining, key=lambda i: float(probs_arr[i]), reverse=True)
            for i in remaining_sorted:
                if len(picked_indices) >= n:
                    break
                picked_indices.append(i)
                selected_uids.add(uids[i])

        picked_indices = picked_indices[:n]
        picked_indices.sort(key=lambda i: float(probs_arr[i]), reverse=True)
        return [(uids[i], float(probs_arr[i]), paths[i]) for i in picked_indices]

    def get_low_candidates_page(self, max_prob, page=1, page_size=50):
        with self.data_lock:
            self.dataset_manager.reload_metadata()
            self.dataset_manager.reload_embeddings()

        unlabeled_ids = self.dataset_manager.get_unlabeled_samples()
        if not unlabeled_ids:
            return [], 0

        threshold = float(max(0.0, min(1.0, float(max_prob))))
        page = int(page)
        page_size = int(page_size)
        if page < 1:
            page = 1
        if page_size < 1:
            page_size = 50

        items = []
        for uid in unlabeled_ids:
            meta = self.dataset_manager.metadata.get(uid)
            if not meta:
                continue
            prob = meta.get("prediction")
            if prob is None:
                continue
            p = float(prob)
            if p < threshold:
                items.append((uid, p, meta.get("video_path")))

        if not items:
            return [], 0

        items.sort(key=lambda x: x[1], reverse=True)
        total = len(items)
        start = (page - 1) * page_size
        if start >= total:
            return [], total
        end = min(total, start + page_size)
        return items[start:end], total

    def extract_low_candidates(self, max_prob, dest_dir, resolve_path_fn=None):
        start_ts = time.time()
        threshold = float(max(0.0, min(1.0, float(max_prob))))
        dest_dir = str(dest_dir)
        os.makedirs(dest_dir, exist_ok=True)

        with self.data_lock:
            self.dataset_manager.reload_metadata()

        eligible_map = {}
        unlabeled_ids = self.dataset_manager.get_unlabeled_samples()
        for uid in unlabeled_ids:
            meta = self.dataset_manager.metadata.get(uid)
            if not meta:
                continue
            prob = meta.get("prediction")
            if prob is None:
                continue
            p = float(prob)
            if p < threshold:
                eligible_map[uid] = (uid, p, meta.get("video_path"), "low")

        eligible = list(eligible_map.values())
        eligible.sort(key=lambda x: (x[1] is None, x[1] if x[1] is not None else 0.0))
        total = len(eligible)
        low_count = sum(1 for _, _, _, src in eligible if src == "low")
        print(
            f"Extract started: threshold={threshold:.6f}, total_candidates={total}, "
            f"low_candidates={low_count}, dest={dest_dir}"
        )

        copied = 0
        missing = 0
        errors = 0
        copied_low = 0
        copied_good = 0
        moved = 0
        updated_meta = 0
        for i, (uid, p, path, source) in enumerate(eligible, start=1):
            src = path
            if resolve_path_fn is not None:
                try:
                    src = resolve_path_fn(path)
                except Exception:
                    src = None

            if not src or not os.path.exists(src):
                missing += 1
                continue

            base = os.path.basename(src)
            name, ext = os.path.splitext(base)
            if not ext:
                ext = ".mp4"
            dst = os.path.join(dest_dir, base)
            if os.path.exists(dst):
                dst = os.path.join(dest_dir, f"{name}_{uid}{ext}")

            try:
                shutil.move(src, dst)
                moved += 1
                copied += 1
                with self.data_lock:
                    self.dataset_manager.reload_metadata()
                    if uid in self.dataset_manager.metadata:
                        self.dataset_manager.metadata[uid]["status"] = "deleted"
                        updated_meta += 1
            except Exception:
                errors += 1

            if i % 1000 == 0:
                print(f"Extract progress: {i}/{total}, copied={copied}, missing={missing}, errors={errors}")

        if updated_meta > 0:
            with self.data_lock:
                self.dataset_manager.save_metadata_with_timestamp_backup(reason="extract_move")

        elapsed = time.time() - start_ts
        print(
            f"Extract finished: threshold={threshold:.6f}, total={total}, copied={copied}, "
            f"copied_low={copied_low}, copied_good={copied_good}, missing={missing}, "
            f"errors={errors}, elapsed={elapsed:.2f}s, dest={dest_dir}"
        )
        return {
            "threshold": threshold,
            "total_candidates": total,
            "low_candidates": low_count,
            "copied": copied,
            "moved": moved,
            "updated_meta": updated_meta,
            "copied_low": copied_low,
            "copied_good": copied_good,
            "missing": missing,
            "errors": errors,
            "dest_dir": dest_dir,
            "elapsed_sec": elapsed
        }

    def extract_high_candidates(self, min_prob, dest_dir, resolve_path_fn=None):
        start_ts = time.time()
        threshold = float(max(0.0, min(1.0, float(min_prob))))
        dest_dir = str(dest_dir)
        os.makedirs(dest_dir, exist_ok=True)

        with self.data_lock:
            self.dataset_manager.reload_metadata()

        eligible_map = {}
        unlabeled_ids = self.dataset_manager.get_unlabeled_samples()
        for uid in unlabeled_ids:
            meta = self.dataset_manager.metadata.get(uid)
            if not meta:
                continue
            prob = meta.get("prediction")
            if prob is None:
                continue
            p = float(prob)
            if p > threshold:
                eligible_map[uid] = (uid, p, meta.get("video_path"), "high")

        eligible = list(eligible_map.values())
        eligible.sort(key=lambda x: (x[1] is None, -(x[1] if x[1] is not None else 0.0)))
        total = len(eligible)
        high_count = sum(1 for _, _, _, src in eligible if src == "high")
        print(
            f"Extract started: threshold={threshold:.6f}, total_candidates={total}, "
            f"high_candidates={high_count}, dest={dest_dir}"
        )

        copied = 0
        missing = 0
        errors = 0
        moved = 0
        updated_meta = 0
        for i, (uid, p, path, source) in enumerate(eligible, start=1):
            src = path
            if resolve_path_fn is not None:
                try:
                    src = resolve_path_fn(path)
                except Exception:
                    src = None

            if not src or not os.path.exists(src):
                missing += 1
                continue

            base = os.path.basename(src)
            name, ext = os.path.splitext(base)
            if not ext:
                ext = ".mp4"
            dst = os.path.join(dest_dir, base)
            if os.path.exists(dst):
                dst = os.path.join(dest_dir, f"{name}_{uid}{ext}")

            try:
                shutil.move(src, dst)
                moved += 1
                copied += 1
                with self.data_lock:
                    self.dataset_manager.reload_metadata()
                    if uid in self.dataset_manager.metadata:
                        self.dataset_manager.metadata[uid]["status"] = "deleted"
                        updated_meta += 1
            except Exception:
                errors += 1

            if i % 1000 == 0:
                print(f"Extract progress: {i}/{total}, copied={copied}, missing={missing}, errors={errors}")

        if updated_meta > 0:
            with self.data_lock:
                self.dataset_manager.save_metadata_with_timestamp_backup(reason="extract_move_high")

        elapsed = time.time() - start_ts
        print(
            f"Extract finished: threshold={threshold:.6f}, total={total}, copied={copied}, "
            f"missing={missing}, errors={errors}, elapsed={elapsed:.2f}s, dest={dest_dir}"
        )
        return {
            "threshold": threshold,
            "total_candidates": total,
            "high_candidates": high_count,
            "copied": copied,
            "moved": moved,
            "updated_meta": updated_meta,
            "missing": missing,
            "errors": errors,
            "dest_dir": dest_dir,
            "elapsed_sec": elapsed
        }

    def label_sample(self, clip_id, is_bad):
        status = "bad" if is_bad else "good"
        with self.data_lock:
            self.dataset_manager.reload_metadata()
            self.dataset_manager.update_status(clip_id, status)

    def label_samples(self, clip_ids, is_bad):
        status = "bad" if is_bad else "good"
        updated_count = 0

        with self.data_lock:
            self.dataset_manager.reload_metadata()
            for clip_id in clip_ids:
                if clip_id in self.dataset_manager.metadata:
                    current = self.dataset_manager.metadata[clip_id].get("status")
                    if current != status:
                        self.dataset_manager.metadata[clip_id]["status"] = status
                        updated_count += 1

            if updated_count > 0:
                self.dataset_manager.save_metadata_with_timestamp_backup(reason="label")

        return updated_count

    def label_review_batch(self, bad_clip_ids, good_clip_ids):
        updated_bad = 0
        updated_good = 0

        with self.data_lock:
            self.dataset_manager.reload_metadata()

            for clip_id in bad_clip_ids:
                if clip_id in self.dataset_manager.metadata:
                    current = self.dataset_manager.metadata[clip_id].get("status")
                    if current != "bad":
                        self.dataset_manager.metadata[clip_id]["status"] = "bad"
                        updated_bad += 1

            for clip_id in good_clip_ids:
                if clip_id in self.dataset_manager.metadata:
                    current = self.dataset_manager.metadata[clip_id].get("status")
                    if current != "good":
                        self.dataset_manager.metadata[clip_id]["status"] = "good"
                        updated_good += 1

            if updated_bad > 0 or updated_good > 0:
                self.dataset_manager.save_metadata_with_timestamp_backup(reason="label")

        return {
            "bad_count": updated_bad,
            "good_count": updated_good,
            "total_count": updated_bad + updated_good
        }
