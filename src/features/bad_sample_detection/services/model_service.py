
import torch
import torch.nn as nn
import torch.optim as optim
from torch.utils.data import Dataset, DataLoader
import numpy as np
import os
import json
import pickle

class SimpleMLP(nn.Module):
    def __init__(self, input_dim=512, hidden_dim=128):
        super(SimpleMLP, self).__init__()
        self.fc1 = nn.Linear(input_dim, hidden_dim)
        self.relu = nn.ReLU()
        self.dropout = nn.Dropout(0.3)
        self.fc2 = nn.Linear(hidden_dim, 1)

    def forward(self, x):
        out = self.fc1(x)
        out = self.relu(out)
        out = self.dropout(out)
        out = self.fc2(out)
        return out

class EmbeddingDataset(Dataset):
    def __init__(self, embeddings, labels):
        """
        embeddings: numpy array of shape (N, input_dim)
        labels: numpy array of shape (N,)
        """
        self.embeddings = torch.tensor(embeddings, dtype=torch.float32)
        self.labels = torch.tensor(labels, dtype=torch.float32)

    def __len__(self):
        return len(self.embeddings)

    def __getitem__(self, idx):
        return self.embeddings[idx], self.labels[idx]

class ClassifierService:
    def __init__(self, model_path="model.pth", input_dim=517):
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        self.input_dim = input_dim
        self.model_path = model_path
        self.scaler_path = f"{model_path}.scaler.pkl"
        self.training_summary_path = f"{model_path}.training_summary.json"
        self.model = SimpleMLP(input_dim=input_dim).to(self.device)
        self.scaler_mean = None
        self.scaler_std = None
        
        if os.path.exists(model_path):
            try:
                self.load_model()
            except Exception as e:
                print(f"Failed to load model from {model_path}: {e}")
                print("Starting with a fresh model.")
        else:
            print(f"No existing model found at {model_path}, starting fresh.")

        if os.path.exists(self.scaler_path):
            try:
                self.load_scaler()
            except Exception as e:
                print(f"Failed to load scaler from {self.scaler_path}: {e}")
                print("Predictions will use raw embeddings until retraining.")

    def fit_scaler(self, embeddings):
        self.scaler_mean = embeddings.mean(axis=0)
        self.scaler_std = embeddings.std(axis=0)
        self.scaler_std[self.scaler_std < 1e-6] = 1.0

    def transform_embeddings(self, embeddings):
        embeddings = np.asarray(embeddings, dtype=np.float32)
        if self.scaler_mean is None or self.scaler_std is None:
            return embeddings
        return (embeddings - self.scaler_mean) / self.scaler_std

    def save_scaler(self):
        with open(self.scaler_path, "wb") as f:
            pickle.dump({
                "mean": self.scaler_mean,
                "std": self.scaler_std
            }, f)

    def load_scaler(self):
        with open(self.scaler_path, "rb") as f:
            data = pickle.load(f)
        self.scaler_mean = data["mean"]
        self.scaler_std = data["std"]

    def _train_val_split(self, embeddings, labels, val_ratio=0.2, seed=42):
        rng = np.random.default_rng(seed)
        labels = np.asarray(labels)

        train_indices = []
        val_indices = []

        for class_label in [0, 1]:
            class_indices = np.where(labels == class_label)[0]
            if len(class_indices) == 0:
                continue

            shuffled = np.array(class_indices, copy=True)
            rng.shuffle(shuffled)

            val_count = int(round(len(shuffled) * val_ratio))
            if len(shuffled) >= 2:
                val_count = max(1, min(len(shuffled) - 1, val_count))
            else:
                val_count = 0

            val_indices.extend(shuffled[:val_count].tolist())
            train_indices.extend(shuffled[val_count:].tolist())

        if not train_indices:
            train_indices = list(range(len(labels)))
            val_indices = []

        train_indices = np.array(train_indices, dtype=int)
        val_indices = np.array(val_indices, dtype=int)
        return (
            embeddings[train_indices],
            labels[train_indices],
            embeddings[val_indices] if len(val_indices) > 0 else None,
            labels[val_indices] if len(val_indices) > 0 else None,
        )

    def _compute_metrics(self, probs, labels, keep_threshold=0.2):
        probs = np.asarray(probs)
        labels = np.asarray(labels).astype(int)
        preds = (probs >= 0.5).astype(int)

        tp = int(np.sum((preds == 1) & (labels == 1)))
        fp = int(np.sum((preds == 1) & (labels == 0)))
        tn = int(np.sum((preds == 0) & (labels == 0)))
        fn = int(np.sum((preds == 0) & (labels == 1)))

        precision_bad = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall_bad = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        accuracy = (tp + tn) / len(labels) if len(labels) > 0 else 0.0

        keep_mask = probs < keep_threshold
        kept_count = int(np.sum(keep_mask))
        kept_bad_count = int(np.sum(labels[keep_mask] == 1)) if kept_count > 0 else 0
        kept_bad_rate = kept_bad_count / kept_count if kept_count > 0 else 0.0

        return {
            "accuracy": accuracy,
            "precision_bad": precision_bad,
            "recall_bad": recall_bad,
            "kept_count": kept_count,
            "kept_bad_count": kept_bad_count,
            "kept_bad_rate": kept_bad_rate,
        }

    def train(self, embeddings, labels, epochs=10, batch_size=32, lr=0.001):
        """
        Train the model on the provided embeddings and labels.
        embeddings: list or np.array of embeddings
        labels: list or np.array of labels (0 for good, 1 for bad)
        """
        embeddings = np.asarray(embeddings, dtype=np.float32)
        labels = np.asarray(labels, dtype=np.float32)

        train_embeddings, train_labels, val_embeddings, val_labels = self._train_val_split(embeddings, labels)
        self.fit_scaler(train_embeddings)

        train_embeddings = self.transform_embeddings(train_embeddings)
        if val_embeddings is not None:
            val_embeddings = self.transform_embeddings(val_embeddings)

        dataset = EmbeddingDataset(train_embeddings, train_labels)
        dataloader = DataLoader(dataset, batch_size=batch_size, shuffle=True)

        train_bad_count = int(np.sum(train_labels == 1))
        train_good_count = int(np.sum(train_labels == 0))
        good_weight = len(train_labels) / (2.0 * max(train_good_count, 1))
        bad_weight = len(train_labels) / (2.0 * max(train_bad_count, 1))

        print(f"Training label distribution -> good: {train_good_count}, bad: {train_bad_count}")
        if val_labels is not None:
            print(f"Validation samples: {len(val_labels)}")

        criterion = nn.BCEWithLogitsLoss(reduction='none')
        optimizer = optim.Adam(self.model.parameters(), lr=lr)

        best_metric = float('inf')
        best_summary = None

        for epoch in range(epochs):
            self.model.train()
            running_loss = 0.0
            for inputs, targets in dataloader:
                inputs, targets = inputs.to(self.device), targets.to(self.device).unsqueeze(1)

                optimizer.zero_grad()
                logits = self.model(inputs)
                sample_weights = torch.where(
                    targets > 0.5,
                    torch.full_like(targets, bad_weight),
                    torch.full_like(targets, good_weight)
                )
                loss = (criterion(logits, targets) * sample_weights).mean()
                loss.backward()
                optimizer.step()

                running_loss += loss.item() * inputs.size(0)

            train_loss = running_loss / len(dataset)
            eval_loss = train_loss
            metrics = {}

            if val_embeddings is not None and len(val_embeddings) > 0:
                self.model.eval()
                with torch.no_grad():
                    val_inputs = torch.tensor(val_embeddings, dtype=torch.float32).to(self.device)
                    val_targets = torch.tensor(val_labels, dtype=torch.float32).to(self.device).unsqueeze(1)
                    val_logits = self.model(val_inputs)
                    val_sample_weights = torch.where(
                        val_targets > 0.5,
                        torch.full_like(val_targets, bad_weight),
                        torch.full_like(val_targets, good_weight)
                    )
                    eval_loss = (criterion(val_logits, val_targets) * val_sample_weights).mean().item()
                    val_probs = torch.sigmoid(val_logits).cpu().numpy().flatten()
                    metrics = self._compute_metrics(val_probs, val_labels)
            else:
                self.model.eval()
                with torch.no_grad():
                    train_inputs = torch.tensor(train_embeddings, dtype=torch.float32).to(self.device)
                    train_probs = torch.sigmoid(self.model(train_inputs)).cpu().numpy().flatten()
                    metrics = self._compute_metrics(train_probs, train_labels)

            print(
                f"Epoch {epoch+1}/{epochs}, "
                f"TrainLoss: {train_loss:.4f}, "
                f"EvalLoss: {eval_loss:.4f}, "
                f"Acc: {metrics['accuracy']:.4f}, "
                f"BadPrecision: {metrics['precision_bad']:.4f}, "
                f"BadRecall: {metrics['recall_bad']:.4f}, "
                f"KeptBadRate@0.20: {metrics['kept_bad_rate']:.4f}, "
                f"KeptCount@0.20: {metrics['kept_count']}"
            )

            if eval_loss < best_metric:
                best_metric = eval_loss
                self.save_scaler()
                self.save_model()
                best_summary = {
                    "train_samples": int(len(train_labels)),
                    "val_samples": int(len(val_labels)) if val_labels is not None else 0,
                    "train_good_count": train_good_count,
                    "train_bad_count": train_bad_count,
                    "best_epoch": epoch + 1,
                    "train_loss": float(train_loss),
                    "eval_loss": float(eval_loss),
                    **{k: float(v) if isinstance(v, (int, float, np.floating)) else v for k, v in metrics.items()}
                }

        if best_summary is not None:
            with open(self.training_summary_path, "w", encoding="utf-8") as f:
                json.dump(best_summary, f, indent=2, ensure_ascii=False)
            print(f"Training summary saved to {self.training_summary_path}")

    def predict(self, embeddings, batch_size=4096):
        """
        Predict probability of being a 'bad' sample.
        Returns: numpy array of probabilities
        """
        self.model.eval()
        if isinstance(embeddings, list):
            embeddings = np.array(embeddings, dtype=np.float32)
        else:
            embeddings = np.asarray(embeddings, dtype=np.float32)

        embeddings = self.transform_embeddings(embeddings)
        predictions = []

        with torch.no_grad():
            for start in range(0, len(embeddings), batch_size):
                batch = embeddings[start:start + batch_size]
                inputs = torch.tensor(batch, dtype=torch.float32).to(self.device)
                outputs = torch.sigmoid(self.model(inputs))
                predictions.append(outputs.cpu().numpy().flatten())

        if not predictions:
            return np.array([], dtype=np.float32)
        return np.concatenate(predictions)

    def save_model(self):
        torch.save(self.model.state_dict(), self.model_path)
        print(f"Model saved to {self.model_path}")

    def load_model(self):
        self.model.load_state_dict(torch.load(self.model_path, map_location=self.device))
        print(f"Model loaded from {self.model_path}")

