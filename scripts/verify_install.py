from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any


EXPECTED_VERSIONS = {
    "torch": "2.7.1",
    "torchvision": "0.22.1",
    "torchaudio": "2.7.1",
}

REQUIRED_IMPORTS = (
    "fastapi",
    "uvicorn",
    "torch",
    "torchvision",
    "torchaudio",
    "transformers",
    "whisper",
    "easyocr",
    "demucs",
    "transnetv2_pytorch",
    "cv2",
    "ffmpeg",
    "imageio_ffmpeg",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Verify a deployed CutAPP environment.")
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--device", choices=("cpu", "gpu"), required=True)
    parser.add_argument("--model-cache", type=Path, required=True)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--ffprobe", type=Path, required=True)
    return parser.parse_args()


def base_version(value: str) -> str:
    return value.split("+", 1)[0]


def verify_python() -> dict[str, Any]:
    version = platform.python_version()
    if sys.version_info[:2] != (3, 10):
        raise RuntimeError(f"CPython 3.10 is required; found {version}.")
    if platform.architecture()[0] != "64bit":
        raise RuntimeError("A 64-bit Python interpreter is required.")
    return {"version": version, "architecture": platform.architecture()[0]}


def import_dependencies() -> dict[str, Any]:
    imported: dict[str, Any] = {}
    for module_name in REQUIRED_IMPORTS:
        imported[module_name] = importlib.import_module(module_name)
    return imported


def verify_torch(imported: dict[str, Any], device: str) -> dict[str, Any]:
    torch = imported["torch"]
    torchvision = imported["torchvision"]
    torchaudio = imported["torchaudio"]
    versions = {
        "torch": str(torch.__version__),
        "torchvision": str(torchvision.__version__),
        "torchaudio": str(torchaudio.__version__),
    }
    for package, expected in EXPECTED_VERSIONS.items():
        actual = base_version(versions[package])
        if actual != expected:
            raise RuntimeError(
                f"{package} {expected} is required; found {versions[package]}."
            )

    cuda_runtime = str(torch.version.cuda or "")
    cuda_available = bool(torch.cuda.is_available())
    result: dict[str, Any] = {
        **versions,
        "cuda_runtime": cuda_runtime or None,
        "cuda_available": cuda_available,
    }

    if device == "cpu":
        if cuda_runtime:
            raise RuntimeError(
                f"CPU deployment has a CUDA PyTorch wheel ({cuda_runtime}). "
                "Run deploy.cmd -Device cpu -Recreate."
            )
        if cuda_available:
            raise RuntimeError("CPU deployment unexpectedly reports CUDA as available.")
    else:
        if not cuda_runtime.startswith("12.6"):
            raise RuntimeError(
                f"GPU deployment requires the CUDA 12.6 wheel; found {cuda_runtime or 'CPU'}."
            )
        if not cuda_available:
            raise RuntimeError(
                "The CUDA 12.6 wheel is installed, but PyTorch cannot use the NVIDIA GPU. "
                "Update the NVIDIA driver and redeploy."
            )
        result["gpu_name"] = str(torch.cuda.get_device_name(0))

    return result


def verify_media_tool(path: Path, name: str) -> str:
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise RuntimeError(f"{name} is missing: {resolved}")
    completed = subprocess.run(
        [str(resolved), "-version"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=20,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"{name} validation failed with exit code {completed.returncode}.")
    first_line = completed.stdout.splitlines()[0] if completed.stdout else str(resolved)
    return first_line


def verify_application(project_root: Path) -> dict[str, Any]:
    source_root = project_root / "src"
    if not source_root.is_dir():
        raise RuntimeError(f"Application source directory is missing: {source_root}")
    sys.path.insert(0, str(source_root))
    app_module = importlib.import_module("app.main")
    application = app_module.app
    routes = sorted(
        {
            str(route.path)
            for route in application.routes
            if getattr(route, "path", None)
        }
    )
    if len(routes) < 5:
        raise RuntimeError("FastAPI loaded, but the expected application routes are missing.")
    if "/mobile" not in routes:
        raise RuntimeError("FastAPI did not register the /mobile route.")
    return {"route_count": len(routes), "sample_routes": routes[:12]}


def main() -> int:
    args = parse_args()
    project_root = args.project_root.expanduser().resolve()
    model_cache = args.model_cache.expanduser().resolve()
    try:
        if not model_cache.is_dir():
            raise RuntimeError(f"Model cache directory is missing: {model_cache}")
        python_state = verify_python()
        imported = import_dependencies()
        torch_state = verify_torch(imported, args.device)
        ffmpeg_state = verify_media_tool(args.ffmpeg, "ffmpeg")
        ffprobe_state = verify_media_tool(args.ffprobe, "ffprobe")
        app_state = verify_application(project_root)
    except Exception as exc:
        print(f"INSTALL VERIFICATION FAILED: {exc}", file=sys.stderr)
        return 1

    result = {
        "status": "ok",
        "project_root": str(project_root),
        "model_cache": str(model_cache),
        "device": args.device,
        "python": python_state,
        "torch": torch_state,
        "media": {"ffmpeg": ffmpeg_state, "ffprobe": ffprobe_state},
        "application": app_state,
    }
    print(json.dumps(result, ensure_ascii=True, indent=2))
    print("CutAPP installation verification passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
