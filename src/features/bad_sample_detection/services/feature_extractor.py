
import cv2
import torch
import numpy as np
import subprocess
import json
from PIL import Image
from transformers import CLIPProcessor, CLIPModel

from core.model_cache import huggingface_cache_dir

class FeatureExtractor:
    def __init__(self, model_name="openai/clip-vit-base-patch32", device=None):
        self.device = device if device else ("cuda" if torch.cuda.is_available() else "cpu")
        print(f"Loading feature extractor model: {model_name} on {self.device}")
        
        if self.device == "cpu" and torch.cuda.is_available():
            print("Warning: CUDA is available but not used! Forcing CUDA...")
            self.device = "cuda"

        cache_dir = huggingface_cache_dir()
        cache_dir.mkdir(parents=True, exist_ok=True)
        self.model = CLIPModel.from_pretrained(
            model_name,
            cache_dir=str(cache_dir),
        ).to(self.device)
        self.processor = CLIPProcessor.from_pretrained(
            model_name,
            cache_dir=str(cache_dir),
        )
        self.model.eval()

    def extract_frame_embedding(self, frame):
        """
        Extract embedding for a single frame (numpy array from cv2).
        """
        # Ensure we are using GPU if available
        # self.device is already set in __init__
        
        # Convert BGR (OpenCV) to RGB
        image = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image_pil = Image.fromarray(image)
        
        # Move inputs to GPU immediately
        inputs = self.processor(images=image_pil, return_tensors="pt", padding=True)
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        
        with torch.no_grad():
            outputs = self.model.get_image_features(**inputs)
            
            # Normalize the embedding
            # Fix: Extract tensor from BaseModelOutputWithPooling if needed
            if hasattr(outputs, 'pooler_output'):
                features = outputs.pooler_output
            elif hasattr(outputs, 'image_embeds'):
                features = outputs.image_embeds
            else:
                # Fallback, maybe it is already a tensor
                features = outputs
                
            embedding = torch.nn.functional.normalize(features, p=2, dim=-1)
            
        return embedding.detach().cpu().numpy().flatten()

    def _compute_optical_flow_metrics(self, frame1, frame2):
        """
        Compute optical flow metrics between two frames.
        Returns: (motion_intensity, motion_direction_variance, motion_area_ratio)
        """
        # Convert to gray, but use GPU if possible?
        # OpenCV CUDA flow is different API. Here we stick to CPU flow for simplicity unless explicitly asked.
        # But user asked to "Force CPU -> GPU".
        # OpenCV Python builds usually don't have CUDA enabled by default.
        # But PyTorch is on GPU.
        # The embedding extraction IS on GPU (self.device).
        # The optical flow here is using cv2.calcOpticalFlowFarneback which is CPU only in standard opencv-python.
        # To use GPU flow, we need 'opencv-python-cuda' or custom build, which is rare.
        # OR we can use RAFT/FlowNet via PyTorch.
        # Given the constraints, let's keep CPU flow but ensure CLIP is GPU.
        
        # Wait, user said "现在的扫描并提取特征用的还是CPU，请强制修改".
        # My code: self.model.to(self.device). device is cuda.
        # So CLIP IS running on GPU.
        # Why user thinks it is CPU? Maybe Task Manager shows low GPU usage?
        # Or maybe the data loading (cv2.read) is the bottleneck.
        
        # Let's optimize: batch processing?
        # Current implementation processes one video at a time, 3 frames.
        # The overhead of moving data to GPU for just 3 frames is high.
        # But it IS using GPU.
        
        # Maybe user means "Optical Flow on GPU"?
        # Standard cv2 doesn't support GPU flow easily.
        
        # Let's double check the device initialization.
        # self.device = "cuda" if torch.cuda.is_available() else "cpu"
        # It prints "Loading ... on cuda".
        
        prev_gray = cv2.cvtColor(frame1, cv2.COLOR_BGR2GRAY)
        curr_gray = cv2.cvtColor(frame2, cv2.COLOR_BGR2GRAY)
        
        flow = cv2.calcOpticalFlowFarneback(prev_gray, curr_gray, None, 0.5, 3, 15, 3, 5, 1.2, 0)
        mag, ang = cv2.cartToPolar(flow[..., 0], flow[..., 1])
        
        motion_intensity = np.mean(mag)
        motion_direction_variance = np.var(ang)
        # Threshold for "active motion area" can be tuned, e.g., > 1.0 pixel movement
        motion_area_ratio = np.sum(mag > 1.0) / mag.size
        
        return motion_intensity, motion_direction_variance, motion_area_ratio

    def _get_video_duration_ffmpeg(self, video_path):
        """
        Get accurate video duration using ffprobe.
        """
        try:
            # Use ffprobe to get duration
            cmd = [
                'ffprobe', 
                '-v', 'error', 
                '-show_entries', 'format=duration', 
                '-of', 'default=noprint_wrappers=1:nokey=1', 
                video_path
            ]
            # Run command
            output = subprocess.check_output(cmd, stderr=subprocess.STDOUT)
            return float(output)
        except Exception as e:
            print(f"Error getting duration for {video_path}: {e}")
            return 0.0

    def process_video(self, video_path):
        """
        Extract features from video using 3 frames (start, middle, end).
        Returns concatenated feature vector:
        [ embedding_mean (512), embedding_std (1), motion_intensity (1), motion_direction_variance (1), motion_area_ratio (1) ]
        Total dim: 516
        """
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            print(f"Error opening video file: {video_path}")
            return None

        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if frame_count < 3:
            # Fallback for very short videos
            indices = [0] * 3
        else:
            indices = [0, frame_count // 2, max(0, frame_count - 1)]

        frames = []
        embeddings = []
        
        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ret, frame = cap.read()
            if ret:
                frames.append(frame)
                emb = self.extract_frame_embedding(frame)
                embeddings.append(emb)
        
        cap.release()
        
        if not embeddings:
            return None
            
        # 1. Embedding Features
        embeddings_np = np.array(embeddings)
        embedding_mean = np.mean(embeddings_np, axis=0)
        # Calculate standard deviation across the 3 frames for each dimension, then take mean across dimensions
        embedding_std_per_dim = np.std(embeddings_np, axis=0)
        embedding_std_scalar = np.mean(embedding_std_per_dim) 
        
        # 2. Optical Flow Features
        motion_metrics = []
        if len(frames) >= 2:
            # Calculate flow between frame 0->1 and 1->2 (if 3 frames)
            # Or just adjacent pairs if we had more. With 3 frames: 0->1, 1->2? 
            # Actually indices are [start, middle, end], which might be far apart.
            # Optical flow works best on adjacent frames. 
            # If we want "motion intensity", we should sample adjacent frames around the keypoints or just rely on the difference between these far-apart frames?
            # Far-apart frames optical flow is meaningless for "motion". It becomes "scene change".
            # To get valid motion, we should read (index, index+1).
            pass

        # Re-opening cap to read adjacent frames for optical flow
        # Strategy: Read (start, start+1), (middle, middle+1), (end-1, end)
        # To avoid re-opening, let's just use the 'frames' we have if they are close, 
        # but since we picked start/mid/end, they are likely far.
        # Let's adjust the reading strategy: Read 3 pairs.
        
        # Refined Strategy:
        # We need embedding for 3 frames (Start, Mid, End).
        # We need optical flow. Let's compute flow at Mid point.
        # So we read: Mid, Mid+1.
        # Or to be robust: Start, Start+1, Mid, Mid+1, End, End+1.
        # But that's 6 frames.
        # The user wants "judge motion intensity".
        # Let's compute flow at the Middle of the video.
        
        # Let's read: Mid, Mid+1.
        # And Start, End for embeddings.
        
        # Wait, user said "Extract video middle frame... now do start/mid/end 3 frames".
        # And "Compute optical flow...".
        # I will read pairs around the target indices to get flow.
        
        cap = cv2.VideoCapture(video_path)
        final_motion_metrics = []
        
        # We need 3 embeddings: Start, Mid, End.
        # We need motion features. Let's average motion from Start->Start+1, Mid->Mid+1, End-1->End.
        
        target_indices = [0, frame_count // 2, max(0, frame_count - 2)] # Adjusted for +1 reading
        
        # We need to collect embeddings for specific frames, and flow for pairs.
        # Let's simplify:
        # Frame A (0), Frame B (0+1) -> Flow1. Embedding A.
        # Frame C (Mid), Frame D (Mid+1) -> Flow2. Embedding C.
        # Frame E (End-1), Frame F (End) -> Flow3. Embedding F.
        
        # If video is too short, just duplicate.
        
        embeddings_list = []
        intensities = []
        directions = []
        areas = []

        for i, start_idx in enumerate(target_indices):
            cap.set(cv2.CAP_PROP_POS_FRAMES, start_idx)
            ret1, frame1 = cap.read()
            ret2, frame2 = cap.read()
            
            if ret1:
                # Embedding for the first frame of the pair
                emb = self.extract_frame_embedding(frame1)
                embeddings_list.append(emb)
                
                if ret2:
                    # Optical Flow
                    mi, mdv, mar = self._compute_optical_flow_metrics(frame1, frame2)
                    intensities.append(mi)
                    directions.append(mdv)
                    areas.append(mar)
                else:
                    # Fallback if no next frame (e.g. end of video)
                    intensities.append(0.0)
                    directions.append(0.0)
                    areas.append(0.0)
            else:
                # Failed to read
                pass
        
        cap.release()
        
        if not embeddings_list:
            return None
            
        # 1. Embedding Stats
        embeddings_np = np.array(embeddings_list)
        # User asked for "standard deviation of 3 frames embedding"
        embedding_mean = np.mean(embeddings_np, axis=0) # 512
        embedding_std_per_dim = np.std(embeddings_np, axis=0)
        embedding_std_scalar = np.mean(embedding_std_per_dim) # 1
        
        # 2. Motion Stats
        if intensities:
            motion_intensity = np.mean(intensities)
            motion_direction_variance = np.mean(directions)
            motion_area_ratio = np.mean(areas)
        else:
            motion_intensity = 0.0
            motion_direction_variance = 0.0
            motion_area_ratio = 0.0

        # 3. Fusion
        # [ embedding_mean (512), embedding_std (1), motion_intensity (1), motion_direction_variance (1), motion_area_ratio (1), duration (1) ]
        
        # Use ffmpeg for accurate duration (Strict)
        duration = self._get_video_duration_ffmpeg(video_path)
        if duration == 0.0:
             print(f"Critical Error: Failed to get duration for {video_path} using ffprobe.")
             return None # Skip this video if duration is unavailable
             
        feature_vector = np.concatenate([
            embedding_mean,
            [embedding_std_scalar],
            [motion_intensity],
            [motion_direction_variance],
            [motion_area_ratio],
            [duration]
        ])
        
        return feature_vector

if __name__ == "__main__":
    # Test
    extractor = FeatureExtractor()
    # print(extractor.process_video("test.mp4"))
