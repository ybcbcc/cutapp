from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"

RUNTIME_REQUIREMENT_FILES = (
    "requirements-base.txt",
    "requirements-web.txt",
    "requirements-video.txt",
    "requirements-ai.txt",
)

LEGACY_RUNTIME_DEPENDENCIES = {
    "easyocr",
    "fastapi",
    "ffmpeg-python",
    "imageio-ffmpeg",
    "librosa",
    "numpy",
    "opencv-python",
    "pandas",
    "pillow",
    "pypinyin",
    "python-dotenv",
    "python-multipart",
    "pyyaml",
    "scikit-learn",
    "soundfile",
    "threadpoolctl",
    "torch",
    "torchaudio",
    "torchvision",
    "tqdm",
    "transformers",
    "transnetv2-pytorch",
    "uvicorn",
}


def _requirement_lines(path: Path) -> list[str]:
    result: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        result.append(line)
    return result


def _package_name(line: str) -> str:
    return line.split("==", 1)[0].split(">=", 1)[0].split("<=", 1)[0].strip().lower()


def test_requirements_txt_remains_runtime_compatibility_entrypoint():
    lines = _requirement_lines(SRC_ROOT / "requirements.txt")

    assert lines == [f"-r {name}" for name in RUNTIME_REQUIREMENT_FILES]


def test_split_runtime_requirements_cover_legacy_dependency_set():
    packages: set[str] = set()
    for name in RUNTIME_REQUIREMENT_FILES:
        path = SRC_ROOT / name
        assert path.is_file()
        for line in _requirement_lines(path):
            assert not line.startswith("-r "), f"{name} should not include nested requirement files"
            packages.add(_package_name(line))

    assert LEGACY_RUNTIME_DEPENDENCIES.issubset(packages)
    assert "pydantic" in packages


def test_dev_requirements_include_runtime_and_test_dependencies():
    lines = _requirement_lines(SRC_ROOT / "requirements-dev.txt")

    assert lines[0] == "-r requirements.txt"
    assert "pytest" in {_package_name(line) for line in lines[1:]}
    assert "httpx" in {_package_name(line) for line in lines[1:]}


def test_requirements_split_is_documented():
    readme = (SRC_ROOT / "README.md").read_text(encoding="utf-8")
    guide = (SRC_ROOT / "docs" / "新增Feature开发指南.md").read_text(encoding="utf-8")

    for name in [
        "requirements-base.txt",
        "requirements-web.txt",
        "requirements-video.txt",
        "requirements-ai.txt",
        "requirements-dev.txt",
    ]:
        assert name in readme

    assert "python -m pip install -r src\\requirements.txt" in readme
    assert "python -m pip install -r src\\requirements-dev.txt" in readme
    assert "src/requirements-*.txt" in guide

    git_guide = (SRC_ROOT / "docs" / "GIT_GUIDE.md").read_text(encoding="utf-8")
    assert "`src/requirements*.txt`" in git_guide
    assert "python -m pip install -r src\\requirements.txt" in git_guide
    assert "pip install -r requirements.txt" not in git_guide
