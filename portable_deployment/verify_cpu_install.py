from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    config_path = PROJECT_ROOT / ".runtime" / "deployment.json"
    verify_script = PROJECT_ROOT / "scripts" / "verify_install.py"
    if not config_path.is_file():
        raise RuntimeError("未找到部署配置，请先运行 deploy.cmd -Device cpu")
    if not verify_script.is_file():
        raise RuntimeError(f"缺少安装验证脚本：{verify_script}")

    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    if config.get("device") != "cpu":
        raise RuntimeError("当前部署不是 CPU 模式，请运行 deploy.cmd -Device cpu -Recreate")
    media = config.get("media") or {}
    command = [
        sys.executable,
        str(verify_script),
        "--project-root",
        str(PROJECT_ROOT),
        "--device",
        "cpu",
        "--ffmpeg",
        str(media.get("ffmpeg") or ""),
        "--ffprobe",
        str(media.get("ffprobe") or ""),
    ]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())

