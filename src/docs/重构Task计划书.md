# 项目重构 Task 计划书

## 1. 文档定位

本文档用于把《重构架构文档》和《重构计划文档》拆成可以执行、评审、验收的任务清单。它不是新的架构方案，而是重构落地时的任务台账。

建议执行方式：

- 每次只领取 1 到 3 个强相关 task。
- 每个 task 独立提交，避免把公共层、业务迁移、接口调整混在一个变更里。
- 每个 task 都要满足对应验收标准，再进入下一批。
- 旧 API、旧 CLI、旧输出 JSON 格式默认保持兼容。

## 2. 任务编号规则

| 前缀 | 含义 | 示例 |
| --- | --- | --- |
| `R` | 基线、风险和回归保护 | `R-001` |
| `C` | core 公共基础层 | `C-001` |
| `T` | tasking 后台任务框架 | `T-001` |
| `M` | metadata、文件移动和数据仓储 | `M-001` |
| `A` | AI、媒体和模型能力 | `A-001` |
| `F` | features 功能模块迁移 | `F-001` |
| `L` | CLI 和批处理脚本 | `L-001` |
| `W` | Web 模板和 API 路径 | `W-001` |
| `Q` | 测试、质量和文档收尾 | `Q-001` |

优先级定义：

| 优先级 | 含义 |
| --- | --- |
| `P0` | 第一轮必须完成，后续 task 的地基 |
| `P1` | 第二轮重点完成，直接减少重复代码 |
| `P2` | 中期治理，收益明显但依赖前置结构 |
| `P3` | 后期优化，适合结构稳定后处理 |

## 3. 总体执行路线

```text
R：建立基线和冒烟测试
-> C：抽 core 常量、路径、JSON、路径安全
-> T：统一后台任务框架
-> M：统一 metadata、文件移动、输出 JSON 更新
-> A：统一 AI client、媒体工具、模型 provider
-> F：业务模块迁移到 features/
-> L：CLI 和 runner 收敛
-> W：模板和 API 路径治理
-> Q：测试、依赖、README、开发文档收尾
```

## 3.1 当前进度（refactor/project-structure，截止 2026-07-10）

截至 2026-07-10，本分支已推进到 `Q-008`。

- 已落地：`R-001` 到 `R-006`、`C-001` 到 `C-008`、`T-001` 到 `T-008`、`M-001` 到 `M-007`、`A-001` 到 `A-008`、`F-001` 到 `F-012`、`L-001` 到 `L-008`、`W-001` 到 `W-006`、`Q-001` 到 `Q-008`。
- 本轮完成：将 `src/requirements.txt` 改为兼容聚合入口，新增 `src/requirements-base.txt`、`src/requirements-web.txt`、`src/requirements-video.txt`、`src/requirements-ai.txt`、`src/requirements-dev.txt`；README、GIT_GUIDE 和新增 feature 指南同步说明分组安装和新增依赖维护规则。
- 兼容入口：旧安装命令 `python -m pip install -r src\requirements.txt` 继续可用，并覆盖原运行时依赖；测试/开发环境可安装 `src\requirements-dev.txt`。
- 测试状态：相关回归 `python -m pytest src\tests\test_q008_requirements_split.py src\tests\test_q006_readme.py src\tests\test_q007_feature_guide.py -q -p no:cacheprovider --basetemp .pytest_tmp_q008_docs_final` 通过，结果为 `10 passed`；全量冒烟 `python -m pytest src\tests -q -p no:cacheprovider --basetemp .pytest_tmp_full_final_audit` 通过，结果为 `249 passed`。
- 下一建议任务：重构计划书中的 task 已全部推进完成，最终审计通过，可进入提交前整理。

## 4. R 类任务：基线与回归保护

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `R-001` | `P0` | 建立 API 路径清单 | `src/docs/` | 无 | 文档列出现有页面路径、API 路径、旧接口兼容要求 |
| `R-002` | `P0` | 建立 CLI 参数清单 | `src/docs/` | 无 | 文档列出根目录主要 CLI 的入口、参数、输出结果 |
| `R-003` | `P0` | 添加 app import 冒烟测试 | `src/tests/` | 无 | `app` 可导入，所有 router 注册不报错 |
| `R-004` | `P0` | 添加 CLI help 冒烟测试 | `src/tests/` | 无 | `ai_video_review_cli.py --help`、`video_clustering_cli.py --help` 可运行 |
| `R-005` | `P0` | 记录关键输出 JSON 格式 | `src/docs/` | 无 | 覆盖 `review_result.json`、`failed_files.json`、聚类 summary、`metadata.json` |
| `R-006` | `P1` | 修复或标记 `tmp_cluster_repair.py` | `src/tmp_cluster_repair.py`、`src/docs/` | 无 | 文件可解析，或文档标记废弃并说明原因 |

## 5. C 类任务：core 公共基础层

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `C-001` | `P0` | 新建 `core` 包骨架 | `src/core/` | `R-003` | 新包可 import，不影响旧服务启动 |
| `C-002` | `P0` | 抽取项目路径常量 | `src/core/paths.py` | `C-001` | 提供 `PROJECT_ROOT`、`SRC_ROOT`、`DATA_ROOT`、`OUTPUT_ROOT` |
| `C-003` | `P0` | 抽取通用常量 | `src/core/constants.py` | `C-001` | 统一 `VIDEO_EXTENSIONS`、`NETWORK_RETRY_KEYWORDS` |
| `C-004` | `P0` | 抽取 JSON 读写工具 | `src/core/fs/jsonio.py` | `C-001` | 提供 `read_json`、`write_json`、`atomic_write_json`，有单测 |
| `C-005` | `P0` | 抽取路径安全工具 | `src/core/fs/path_safety.py` | `C-001` | 提供 `normalize_video_path`、`is_subpath`，覆盖跨盘路径测试 |
| `C-006` | `P1` | 抽取唯一文件路径工具 | `src/core/fs/file_ops.py` | `C-004` | 提供唯一文件名、唯一目录、move/link/copy fallback |
| `C-007` | `P1` | 抽取视频扫描工具 | `src/core/fs/video_scanner.py` | `C-003` | 支持递归、非递归、排除目录和扩展名过滤 |
| `C-008` | `P1` | 替换第一批重复常量 | 低风险模块 | `C-002`、`C-003` | 至少 3 个模块不再定义私有视频扩展名或项目根路径 |

第一批建议替换模块：

- `src/api/mp4_flatten_move/services/move_service.py`
- `src/api/subtitle_detection/services/detector.py`
- `balanced_ai_video_review_runner.py`
- `global_network_retry_runner.py`

## 6. T 类任务：后台任务框架

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `T-001` | `P0` | 新建 tasking 包骨架 | `src/core/tasking/` | `C-001` | 新增 task models、store、base service |
| `T-002` | `P0` | 实现线程安全任务仓库 | `src/core/tasking/manager.py` | `T-001` | 支持 create、get、update、append log，带单测 |
| `T-003` | `P1` | 实现任务异常保护器 | `src/core/tasking/service.py` | `T-002` | 统一设置 failed、finished_at、duration_seconds |
| `T-004` | `P1` | 迁移 `mp4_flatten_move` 到 tasking | `src/api/mp4_flatten_move/` | `T-003` | API 返回字段保持不变，页面轮询不变 |
| `T-005` | `P1` | 迁移 `cluster_review` 到 tasking | `src/api/cluster_review/` | `T-004` | 删除本地 `_append_log`、`_update_task` 重复逻辑 |
| `T-006` | `P1` | 迁移 `ai_video_review.score_removal` 到 tasking | `src/api/ai_video_review/` | `T-005` | 评分移除任务状态和结果接口兼容 |
| `T-007` | `P2` | 迁移 `video_clustering` 到 tasking | `src/api/video_clustering/` | `T-006` | 缺失特征等待决策状态兼容 |
| `T-008` | `P2` | 迁移 `ai_video_review.review` 到 tasking | `src/api/ai_video_review/` | `T-007` | 断点续跑和任务日志不回归 |

## 7. M 类任务：metadata、文件移动和仓储

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `M-001` | `P1` | 新建 metadata repository | `src/core/repositories/metadata_repository.py` | `C-004`、`C-005` | 统一读取、保存、备份 `metadata.json` |
| `M-002` | `P1` | 新建输出 JSON repository | `src/core/repositories/output_video_repository.py` | `M-001` | 支持按 clip id 查找并更新 `outputs/video/*.json` |
| `M-003` | `P1` | 新建移动计划工具 | `src/core/fs/move_plan.py` | `C-006` | 支持 dry-run、冲突命名、失败收集 |
| `M-004` | `P1` | 替换评分移除 metadata 更新逻辑 | `score_removal_service.py` | `M-001`、`M-002` | 行为一致，重复函数减少 |
| `M-005` | `P1` | 替换聚类审核 metadata 更新逻辑 | `cluster_review/services/review_service.py` | `M-004` | 修复和移动后的 metadata 更新一致 |
| `M-006` | `P2` | 替换视频聚类输出 JSON 更新逻辑 | `video_clustering/services/clustering_service.py` | `M-005` | 缺失特征处理和 summary 文件不回归 |
| `M-007` | `P2` | 梳理 `vedio_delete` 的路径解析逻辑 | `vedio_delete/api/routes.py` | `M-001` | 预览、删除、候选列表路径兼容 |

## 8. A 类任务：AI、媒体和模型能力

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `A-001` | `P1` | 迁移 ffmpeg 工具到 `core/media` | `src/core/media/`、`src/utils/ffmpeg.py` | `C-001` | 旧 `utils.ffmpeg` 仍可导入 |
| `A-002` | `P1` | 新建 Ark AI client | `src/core/ai/ark_client.py` | `C-002` | 统一 `ARK_BASE_URL`、请求、错误处理 |
| `A-003` | `P1` | 抽取 AI 响应解析工具 | `src/core/ai/response_parser.py` | `A-002` | 统一去除 Markdown JSON 包裹 |
| `A-004` | `P2` | 迁移视频分析 AI 请求 | `vedio_analysis/services/` | `A-002` | `/api/video/analyze_path` 行为不变 |
| `A-005` | `P2` | 迁移 AI 视频评价请求 | `ai_video_review/services/review_service.py` | `A-004` | prompt 内容不变，请求体兼容 |
| `A-006` | `P2` | 迁移歌词语义分析请求 | `vedio_json_match/api/routes.py` | `A-005` | `/api/embedding/check_ai` 和 match_line 不回归 |
| `A-007` | `P2` | 封装 Wav2Vec2 模型 provider | `song_txt_match/services/` | `C-002` | 模型懒加载行为不变 |
| `A-008` | `P3` | 封装 EasyOCR 模型 provider | `subtitle_detection/services/` | `C-002` | 字幕检测懒加载和 GPU 参数可配置 |

## 9. F 类任务：features 功能模块迁移

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `F-001` | `P1` | 新建 `features` 包骨架 | `src/features/` | `C-001` | 新包可 import |
| `F-002` | `P1` | 迁移 `mp4_flatten_move` | `src/features/mp4_flatten_move/` | `T-004` | 旧 routes 只 re-export 新 router |
| `F-003` | `P2` | 迁移 `cluster_review` | `src/features/cluster_review/` | `M-005` | 旧 API 前缀 `/cluster-review` 保持 |
| `F-004` | `P2` | 迁移 `video_clustering` | `src/features/video_clustering/` | `T-007`、`M-006` | CLI 和 Web 共用同一 service |
| `F-005` | `P2` | 迁移 `ai_video_review` | `src/features/ai_video_review/` | `A-005` | 评价和评分移除都在同一 feature 下 |
| `F-006` | `P2` | 迁移 `subtitle_detection` | `src/features/subtitle_detection/` | `A-008` | 停止任务能力有明确状态语义 |
| `F-007` | `P2` | 迁移 `bad_sample_detection` | `src/features/bad_sample_detection/` | `M-001` | learner 单例封装到 provider |
| `F-008` | `P3` | 迁移 `video_analysis` | `src/features/video_analysis/` | `A-004` | 旧 `/api/video/...` 保持 |
| `F-009` | `P3` | 迁移 `embedding_match` | `src/features/embedding_match/` | `A-006` | 拆小 `vedio_json_match/api/routes.py` |
| `F-010` | `P3` | 迁移 `song_alignment` | `src/features/song_alignment/` | `A-007` | 旧 `/api/song/...` 保持 |
| `F-011` | `P3` | 迁移 `material_delete` | `src/features/material_delete/` | `M-007` | 旧 `/api/delete` 和 `/api/video` 保持 |
| `F-012` | `P3` | 迁移 `video_segmentation` | `src/features/video_segmentation/` | `A-001` | 旧 `/vedio_segmentation/start` 保持 |

## 10. L 类任务：CLI 与批处理脚本

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `L-001` | `P1` | 新建 `src/cli` 包骨架 | `src/cli/` | `C-001` | 新 CLI command 可 import |
| `L-002` | `P1` | 抽取 CLI JSON 报告工具 | `src/cli/shared/report_writer.py` | `C-004` | runner 不再重复 `json_load/json_dump` |
| `L-003` | `P1` | 抽取 worker 分桶工具 | `src/cli/shared/worker_partition.py` | `C-006` | balanced runner 和 retry runner 共用 |
| `L-004` | `P2` | 迁移 `ai_video_review_cli.py` | `src/cli/commands/ai_video_review.py` | `F-005` | 根目录脚本保留兼容入口 |
| `L-005` | `P2` | 迁移 `video_clustering_cli.py` | `src/cli/commands/video_clustering.py` | `F-004` | 根目录脚本保留兼容入口 |
| `L-006` | `P2` | 合并 balanced runner 公共逻辑 | `balanced_ai_video_review_runner.py` | `L-003` | 网络错误和汇总统计共用实现 |
| `L-007` | `P2` | 合并 network retry runner 公共逻辑 | `global_network_retry_runner.py` | `L-006` | retry item 扫描和 worker 输出合并可测 |
| `L-008` | `P3` | 梳理迁移类脚本 | `move_and_update_library.py` 等 | `M-001` | 明确保留、迁移或废弃状态 |

## 11. W 类任务：Web 模板和 API 路径

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `W-001` | `P1` | 新建统一路由注册器 | `src/app/router_registry.py` | `F-001` | `src/app.py` 注册逻辑变薄 |
| `W-002` | `P1` | 建立 app 包入口 | `src/app/main.py`、`src/app.py` | `W-001` | 旧 `uvicorn app:app` 可用，新 `app.main:app` 可用 |
| `W-003` | `P2` | 抽取页面路由配置 | `src/web/pages.py` | `W-002` | 页面路径和模板文件映射集中管理 |
| `W-004` | `P2` | 增加旧 API adapter 层 | `src/api/legacy/` | `F-002` | 老路径集中 re-export 或转发 |
| `W-005` | `P3` | 抽取模板公共 JS 请求封装 | `src/templates/` 或 `src/web/static/` | `W-004` | 新模板不直接散落大量 fetch 字符串 |
| `W-006` | `P3` | 增加 `video_*` 正确拼写页面别名 | 页面路由 | `W-003` | 旧 `vedio_*` 路径保持，新路径可访问 |

## 12. Q 类任务：测试、质量和文档

| ID | 优先级 | 任务 | 改动范围 | 依赖 | 验收标准 |
| --- | --- | --- | --- | --- | --- |
| `Q-001` | `P0` | 配置最小 pytest 结构 | `src/tests/` | `R-003` | 可运行 core 单测和 app 冒烟测试 |
| `Q-002` | `P1` | 为 core/fs 补单测 | `src/tests/core/` | `C-004`、`C-005` | 覆盖 JSON 原子写、子路径判断、唯一命名 |
| `Q-003` | `P1` | 为 tasking 补单测 | `src/tests/core/` | `T-002` | 覆盖并发 update、日志追加、失败收尾 |
| `Q-004` | `P2` | 为 metadata repository 补单测 | `src/tests/core/` | `M-001` | 覆盖备份、路径索引、路径更新 |
| `Q-005` | `P2` | 增加 API 冒烟测试 | `src/tests/api/` | `W-002` | 主要 status/result 接口可调用 |
| `Q-006` | `P2` | 更新 README 运行说明 | `src/README.md` | `W-002` | 启动方式、目录结构和模块说明同步 |
| `Q-007` | `P2` | 写开发者新增 feature 指南 | `src/docs/` | `F-002` | 包含 api/schema/service/repository 模板 |
| `Q-008` | `P3` | 拆分 requirements | `src/requirements*.txt` | 主要模块迁移完成 | 保留原 `requirements.txt` 兼容或说明迁移 |

## 13. 第一轮迭代建议

第一轮目标是打地基，不追求一次迁完。

### 13.1 第一轮任务包

| 顺序 | Task | 说明 |
| --- | --- | --- |
| 1 | `R-003`、`Q-001` | 先保证 app import 和测试骨架 |
| 2 | `C-001`、`C-002`、`C-003` | 建立 core 包、路径和常量 |
| 3 | `C-004`、`C-005`、`Q-002` | JSON 和路径安全工具加测试 |
| 4 | `C-006`、`C-007` | 文件操作和视频扫描 |
| 5 | `T-001`、`T-002`、`Q-003` | 后台任务 store 最小实现 |
| 6 | `T-004` | 以 `mp4_flatten_move` 做首个迁移试点 |
| 7 | `W-001`、`W-002` | app 入口和 router registry 轻量整理 |

### 13.2 第一轮不做

- 不重命名 `vedio_*` 包。
- 不改已有 API 路径。
- 不拆 `requirements.txt`。
- 不迁移 `vedio_json_match` 大文件。
- 不调整 AI prompt 内容。

### 13.3 第一轮验收

- `python -m pytest src/tests` 可运行。
- `uvicorn app:app --reload` 仍可启动。
- `/mp4_flatten_move` 页面可打开。
- `/mp4-flatten-move/start`、`/status`、`/result` 行为兼容。
- 新增 core 工具被至少一个真实业务模块使用。

## 14. 第二轮迭代建议

第二轮目标是消掉最明显的重复实现。

### 14.1 第二轮任务包

| 顺序 | Task | 说明 |
| --- | --- | --- |
| 1 | `T-005`、`T-006` | 迁移聚类审核和评分移除任务框架 |
| 2 | `M-001`、`M-002`、`M-003` | 建立 metadata、输出 JSON、移动计划 |
| 3 | `M-004`、`M-005` | 替换两处重复 metadata 逻辑 |
| 4 | `F-001`、`F-002`、`F-003` | 建立 features 并迁移两个试点模块 |
| 5 | `A-001`、`A-002`、`A-003` | 建立 media 和 AI client 基础 |

### 14.2 第二轮验收

- `cluster_review`、`score_removal` 不再各自维护完整任务框架。
- metadata 备份和路径更新通过 repository 完成。
- `features/` 下至少有两个可运行模块。
- 旧路由仍保持兼容。

## 15. 第三轮迭代建议

第三轮目标是迁移复杂业务和 CLI。

### 15.1 第三轮任务包

| 顺序 | Task | 说明 |
| --- | --- | --- |
| 1 | `T-007`、`M-006`、`F-004` | 迁移视频聚类 |
| 2 | `A-005`、`F-005` | 迁移 AI 视频评价 |
| 3 | `L-001` 到 `L-007` | 收敛 CLI 和 runner |
| 4 | `A-006`、`F-009` | 拆语义匹配大路由 |
| 5 | `Q-005`、`Q-006`、`Q-007` | API 测试和文档收尾 |

## 16. 单个 task 的完成定义

每个 task 完成时至少满足：

- 代码能 import。
- 相关旧入口仍可用。
- 有对应测试或明确说明为什么暂不补测试。
- 没有引入新的重复常量和私有底层工具。
- 没有改变历史输出 JSON 字段含义。
- 文档中记录新的模块位置或兼容入口。

涉及文件移动或删除的 task 还必须满足：

- 移动前有路径安全检查。
- 文件名冲突有确定规则。
- 失败项会被记录，不静默吞掉。
- 原子写 JSON，避免中途失败破坏历史数据。

涉及 AI 请求的 task 还必须满足：

- prompt 内容不因重构被改写。
- 请求体结构保持兼容。
- 环境变量缺失时错误信息明确。
- 网络错误分类复用统一实现。

## 17. 建议看板列

```text
Backlog
Ready
In Progress
Code Review
Testing
Done
Blocked
```

每个 task 卡片建议包含：

- Task ID。
- 目标。
- 改动文件。
- 兼容要求。
- 验收命令。
- 风险备注。

## 18. 当前最适合开工的 5 个 task

如果现在开始第一批重构，建议从这 5 个开始：

| 顺序 | Task | 理由 |
| --- | --- | --- |
| 1 | `C-001` | 建立所有后续重构的包结构 |
| 2 | `C-002` | 项目根路径现在重复很多，收益稳定 |
| 3 | `C-003` | 视频扩展名和网络重试关键字重复明显 |
| 4 | `C-004` | JSON 读写散落且影响 metadata 安全 |
| 5 | `C-005` | 文件移动和目录安全依赖它 |

这 5 个 task 基本不触碰业务流程，是最小风险的起点。
