# 新增 Feature 开发指南

本文档说明在当前重构结构下如何新增或迁移一个业务功能模块。目标是让新功能默认进入 `features/`，公共能力进入 `core/`，旧 API、页面路径和 CLI 入口按需保留兼容。

## 1. 适用范围

新增或迁移功能时优先使用本指南：

- 新增一个完整业务功能，例如新的素材处理、视频分析、批处理任务。
- 将旧 `src/api/<legacy_feature>/` 中的业务代码迁移到 `src/features/<feature>/`。
- 给已有 feature 增加 API、schema、service、repository 或页面入口。

不适合放入 feature 的内容：

- 跨多个业务模块共用的文件操作、路径安全、JSON、AI client、媒体工具、任务框架，应进入 `src/core/`。
- 浏览器端公共请求 helper 应进入 `src/web/static/`。
- CLI 公共逻辑应进入 `src/cli/shared/`。

## 2. 命名规则

- 新 feature 使用正确英文名，例如 `video_analysis`、`material_delete`。
- 历史拼写如 `vedio_*` 只作为旧兼容入口保留，不再用于新包名。
- API 路径默认保持历史兼容；新增路径时使用 kebab-case，例如 `/new-feature/status`。
- 页面路径集中维护在 `src/web/pages.py`，页面模板放在 `src/templates/`。

## 3. 推荐目录结构

```text
src/features/<feature_name>/
├── __init__.py
├── api/
│   ├── __init__.py
│   └── routes.py
├── schemas/
│   ├── __init__.py
│   └── requests.py
├── services/
│   ├── __init__.py
│   └── <feature_name>_service.py
├── repositories/
│   ├── __init__.py
│   └── <feature_name>_repository.py
└── domain/
    ├── __init__.py
    └── models.py
```

目录职责：

| 目录 | 职责 |
| --- | --- |
| `api/` | FastAPI router、请求校验后的 HTTP 错误映射、后台任务接入 |
| `schemas/` | Pydantic 请求/响应模型，避免把 schema 散落在 route 文件中 |
| `services/` | 业务编排、任务生命周期、调用 core 工具或 repository |
| `repositories/` | 读写 metadata、输出 JSON、索引文件或 feature 私有存储 |
| `domain/` | 与框架无关的领域模型、枚举、纯计算逻辑 |

小功能可以先只建 `api/` 与 `services/`，但如果出现持久化读写或跨接口复用的请求结构，应尽早补齐 `schemas/` 与 `repositories/`。

## 4. Feature 描述模板

`src/features/<feature_name>/__init__.py`

```python
from __future__ import annotations

from features import FeatureDescriptor


FEATURE = FeatureDescriptor(
    name="new_feature",
    legacy_package="api.old_feature",
    api_prefixes=("/new-feature",),
    description="Describe the feature and its compatibility surface.",
)


__all__ = ["FEATURE"]
```

约定：

- `name` 必须与 feature 包名一致。
- `legacy_package` 没有旧入口时可设为 `None`。
- `api_prefixes` 写出对外可见的主要 API 前缀。
- `description` 说明业务职责和兼容面，不写实现细节。

## 5. Schema 模板

`src/features/<feature_name>/schemas/requests.py`

```python
from __future__ import annotations

from pydantic import BaseModel, Field


class StartNewFeatureRequest(BaseModel):
    source_dir: str = Field(..., description="Input directory")
    output_dir: str = Field(..., description="Output directory")
    dry_run: bool = Field(False, description="Validate without writing files")


class NewFeatureDecisionRequest(BaseModel):
    task_id: str = Field(..., description="Task id returned by /start")
    keep_failed_items: bool = Field(False, description="Whether to keep failed items")


__all__ = [
    "NewFeatureDecisionRequest",
    "StartNewFeatureRequest",
]
```

约定：

- schema 文件只描述数据形状，不直接访问文件系统、不调用 service。
- 字段名保持历史 API 兼容；新增字段提供默认值，降低破坏性。
- 如果响应结构稳定且被多个测试或模块复用，可以新增 `responses.py`。

## 6. Repository 模板

`src/features/<feature_name>/repositories/new_feature_repository.py`

```python
from __future__ import annotations

from pathlib import Path
from typing import Any

from core.fs.jsonio import read_json, write_json
from core.fs.path_safety import resolve_path


class NewFeatureRepository:
    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = resolve_path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

    @property
    def state_file(self) -> Path:
        return self.root_dir / "new_feature_state.json"

    def load_state(self) -> dict[str, Any]:
        return read_json(self.state_file, default={})

    def save_state(self, state: dict[str, Any]) -> None:
        write_json(self.state_file, state)


__all__ = ["NewFeatureRepository"]
```

约定：

- 优先复用 `core.repositories.MetadataRepository`、`OutputVideoRepository`。
- JSON 读写使用 `core.fs.jsonio`，避免散落 `json.load/json.dump`。
- 路径校验使用 `core.fs.path_safety`，文件移动使用 `core.fs.file_ops`。
- repository 不返回 FastAPI `HTTPException`，错误交给 service 或 route 映射。

## 7. Service 模板

`src/features/<feature_name>/services/new_feature_service.py`

```python
from __future__ import annotations

from pathlib import Path
from typing import Optional

from core.fs.video_scanner import scan_video_files
from core.tasking import InMemoryTaskStore

from ..repositories.new_feature_repository import NewFeatureRepository


class NewFeatureService:
    def __init__(self, repository: NewFeatureRepository) -> None:
        self.repository = repository
        self._task_store = InMemoryTaskStore()

    @property
    def latest_task_id(self) -> Optional[str]:
        return self._task_store.latest_task_id

    def create_task(self, request_data: dict) -> str:
        task = {
            "status": "queued",
            "phase": "queued",
            "message": "Task created",
            "source_dir": str(request_data["source_dir"]).strip(),
            "output_dir": str(request_data["output_dir"]).strip(),
            "total_files": 0,
            "processed_files": 0,
            "failed_items": [],
            "logs": [],
            "progress_percent": 0.0,
        }
        return self._task_store.create_task(task)

    def get_task(self, task_id: str | None = None) -> dict | None:
        return self._task_store.get_task(task_id)

    def run_task(self, task_id: str) -> None:
        task = self.get_task(task_id)
        if not task:
            return

        source_dir = Path(task["source_dir"])
        files = scan_video_files(source_dir)
        self._task_store.update_task(
            task_id,
            status="completed",
            phase="completed",
            total_files=len(files),
            processed_files=len(files),
            progress_percent=100.0,
        )


__all__ = ["NewFeatureService"]
```

约定：

- 后台任务优先使用 `core.tasking.InMemoryTaskStore` 或已有 `core.tasking` service helper。
- service 可抛出 `ValueError`、`RuntimeError` 等业务异常，但不要依赖 FastAPI。
- 如果逻辑会写 metadata 或 outputs，应通过 repository 完成，便于单测。
- 长任务必须维护 `status`、`phase`、`message`、`progress_percent`、`failed_items` 等可观测字段。

## 8. API 模板

`src/features/<feature_name>/api/routes.py`

```python
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, HTTPException

from ..repositories.new_feature_repository import NewFeatureRepository
from ..schemas.requests import StartNewFeatureRequest
from ..services.new_feature_service import NewFeatureService


router = APIRouter(prefix="/new-feature", tags=["New Feature"])
service = NewFeatureService(NewFeatureRepository(Path("data") / "new_feature"))


@router.post("/start")
def start_task(request: StartNewFeatureRequest, background_tasks: BackgroundTasks):
    if not Path(request.source_dir).is_dir():
        raise HTTPException(status_code=400, detail="source_dir does not exist")

    task_id = service.create_task(request.model_dump())
    background_tasks.add_task(service.run_task, task_id)
    return {
        "message": "Task started",
        "task_id": task_id,
        "status": service.get_task(task_id),
    }


@router.get("/status")
def get_status(task_id: Optional[str] = None):
    task = service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.get("/result")
def get_result(task_id: Optional[str] = None):
    task = service.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task["status"] not in {"completed", "failed"}:
        raise HTTPException(status_code=400, detail="Task is not finished")
    return task


__all__ = [
    "get_result",
    "get_status",
    "router",
    "service",
    "start_task",
]
```

约定：

- route 负责 HTTP 层校验和异常码，业务逻辑放 service。
- 新增主要任务型 API 时，应至少提供 `/status`；有最终结果时提供 `/result`。
- 不要在 route 文件里实现复杂文件移动、模型推理、metadata 更新。

## 9. 路由注册

没有旧 API 包的新 feature，可以在 `src/app/router_registry.py` 加 `RouterSpec`：

```python
ROUTER_SPECS: tuple[AppRouterSpec, ...] = (
    RouterSpec("pages", "api.pages"),
    RouterSpec("new_feature", "features.new_feature.api.routes"),
    *iter_legacy_adapters(),
)
```

迁移旧 API 包时，优先在 `src/api/legacy/adapters.py` 增加 adapter：

```python
LegacyApiAdapter(
    name="old_feature",
    legacy_package="api.old_feature",
    legacy_routes_module="api.old_feature.api.routes",
    feature_routes_module="features.new_feature.api.routes",
)
```

同时让旧模块 re-export 新模块：

```python
"""Compatibility wrapper for the migrated new feature routes."""

from features.new_feature.api.routes import router, service, start_task, get_status, get_result

__all__ = ["get_result", "get_status", "router", "service", "start_task"]
```

约定：

- 旧 import 路径必须继续可导入。
- 旧 router 对象与新 feature router 对象应指向同一个对象。
- 对外 API 路径、响应字段和历史 JSON 字段含义默认保持不变。

## 10. 页面接入

如果 feature 有页面：

1. 在 `src/templates/` 新增模板。
2. 在 `src/web/pages.py` 增加 `PageRoute`。
3. 模板里通过 `/static/api_client.js` 使用 `window.AppApi.request`，不要直接散落 `fetch(`。
4. 如果是纠正历史 `vedio_*` 命名，只新增正确拼写别名，旧路径继续保留。

示例：

```python
PageRoute("/new_feature", "new_feature.html", "new_feature_page")
```

## 11. 测试清单

新增或迁移 feature 时至少补以下测试：

| 测试类型 | 建议位置 | 覆盖点 |
| --- | --- | --- |
| feature 描述 | `src/tests/services/test_<feature>_feature.py` | `FEATURE.name`、`legacy_package`、`api_prefixes` |
| service 单测 | `src/tests/services/` 或 `src/tests/core/` | 业务分支、失败项、输出 JSON、metadata 更新 |
| repository 单测 | `src/tests/core/` 或 `src/tests/services/` | 读写、备份、路径更新、冲突处理 |
| API 冒烟 | `src/tests/api/` | `/status`、`/result`、主要错误码 |
| app 注册 | `src/tests/test_app_import.py` 或专用测试 | 路由出现在 `app.routes` |
| 旧兼容 | `src/tests/test_w004_legacy_api_adapters.py` 或 feature 测试 | 旧模块 re-export 新 router |

常用命令：

```powershell
python -m pytest src\tests\services\test_<feature>_feature.py -q
python -m pytest src\tests\api\test_q005_api_smoke.py -q
python -m pytest src\tests -q
```

## 12. 完成前检查

提交前逐项确认：

- 新业务代码位于 `src/features/<feature_name>/`。
- 跨模块公共能力已放入 `src/core/`，没有复制粘贴新的底层工具。
- 旧 API/CLI/页面入口仍可导入或访问。
- 主要 status/result API 有冒烟测试。
- 新增第三方依赖已写入对应 `src/requirements-*.txt` 分组；默认运行时依赖仍通过 `src/requirements.txt` 聚合。
- metadata、outputs、模型缓存、用户素材和本地配置不进入版本控制。
- `src/docs/重构Task计划书.md` 已记录本轮完成内容和测试结果。
