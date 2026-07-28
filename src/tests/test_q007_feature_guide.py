from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
GUIDE = PROJECT_ROOT / "src" / "docs" / "新增Feature开发指南.md"


def test_feature_guide_exists_and_describes_feature_structure():
    text = GUIDE.read_text(encoding="utf-8")

    assert "src/features/<feature_name>/" in text
    assert "FeatureDescriptor" in text
    assert "src/core/" in text
    assert "src/api/legacy/adapters.py" in text
    assert "src/web/pages.py" in text


def test_feature_guide_contains_required_code_templates():
    text = GUIDE.read_text(encoding="utf-8")

    for template in [
        "src/features/<feature_name>/api/routes.py",
        "src/features/<feature_name>/schemas/requests.py",
        "src/features/<feature_name>/services/new_feature_service.py",
        "src/features/<feature_name>/repositories/new_feature_repository.py",
    ]:
        assert template in text

    for code_marker in [
        "router = APIRouter(prefix=\"/new-feature\"",
        "class StartNewFeatureRequest(BaseModel):",
        "class NewFeatureService:",
        "class NewFeatureRepository:",
        "def create_task(self, request_data: dict) -> str:",
        "def get_status(task_id: Optional[str] = None):",
        "def get_result(task_id: Optional[str] = None):",
    ]:
        assert code_marker in text


def test_feature_guide_documents_compatibility_and_validation_checklist():
    text = GUIDE.read_text(encoding="utf-8")

    for rule in [
        "旧 import 路径必须继续可导入",
        "旧 router 对象与新 feature router 对象应指向同一个对象",
        "主要 status/result API 有冒烟测试",
        "src/docs/重构Task计划书.md",
        "python -m pytest src\\tests -q",
    ]:
        assert rule in text
