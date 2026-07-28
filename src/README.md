# 视频素材处理服务

这是一个基于 FastAPI 的视频素材处理项目，当前已按重构计划拆分为 `app`、`web`、`api`、`features`、`core`、`cli` 和 `tests` 等层次。旧的页面路径、API 路径和根目录 CLI 脚本会继续保留，新代码优先放到 `features/`、`core/`、`cli/` 中。

## 快速启动

公开仓库的推荐方式是在根目录双击 `deploy.cmd`，由脚本自动选择 CPU 或
NVIDIA GPU、安装锁定依赖并验证环境；部署后使用 `start.cmd` 启动。下面的
命令保留给开发者手动创建环境时使用。

推荐从仓库根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r src\requirements.txt
python -m uvicorn app:app --reload --app-dir src --host 127.0.0.1 --port 8000
```

也可以进入 `src/` 后启动兼容入口或新包入口：

```powershell
cd src
python -m uvicorn app:app --reload --host 127.0.0.1 --port 8000
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

启动后访问：

- 首页导航：http://127.0.0.1:8000/
- OpenAPI 文档：http://127.0.0.1:8000/docs
- 静态资源示例：http://127.0.0.1:8000/static/api_client.js

停止服务时在运行窗口按 `Ctrl+C`。

## 依赖文件

默认运行时安装继续使用兼容入口：

```powershell
python -m pip install -r src\requirements.txt
```

当前依赖已按用途拆分：

| 文件 | 用途 |
| --- | --- |
| `src/requirements-base.txt` | 通用数据、配置和进度工具 |
| `src/requirements-web.txt` | FastAPI、Uvicorn、表单上传和 Pydantic |
| `src/requirements-video.txt` | ffmpeg、OpenCV、Pillow、镜头分割等视频处理依赖 |
| `src/requirements-ai.txt` | Transformers、Torch、OCR、音频对齐、聚类等 AI/ML 依赖 |
| `src/requirements-dev.txt` | 测试和开发依赖，内部包含完整运行时依赖 |
| `src/requirements.txt` | 兼容聚合入口，包含 base、web、video、ai |

只运行测试或开发时，建议安装：

```powershell
python -m pip install -r src\requirements-dev.txt
```

## 环境变量

AI 相关功能需要在仓库根目录或 `src/` 下准备 `.env` 文件。当前会由 `src/app/main.py` 调用 `load_dotenv()` 自动加载。

```properties
ARK_MODEL_ID=ark-code-latest
ARK_API_KEY=
ARK_BASE_URL=https://ark.cn-beijing.volces.com/api/coding/v3
ARK_PROTOCOL=responses
# 可选，语义匹配模型名，默认 hfl/chinese-bert-wwm
EMBEDDING_MODEL_NAME=hfl/chinese-bert-wwm
# 明月浩空付费音乐 API 密钥（也可放入 src/service_data/myhkw_open_api_key.txt）
MYHKW_OPEN_API_KEY=
```

`.env`、虚拟环境、模型权重、`src/data/`、`src/outputs/` 等本地内容不应提交。

## 当前入口

应用入口：

- `src/app.py`：旧兼容入口，继续支持 `uvicorn app:app`。
- `src/app/main.py`：新 FastAPI app 入口，负责环境初始化、日志过滤、静态资源挂载和路由注册。
- `src/app/router_registry.py`：统一注册页面 router 和 legacy API adapter。

Web 层：

- `src/web/pages.py`：页面路径、模板文件和 endpoint 名集中配置。
- `src/web/static/api_client.js`：模板共享请求 helper，模板侧使用 `window.AppApi.request`。
- `src/templates/`：HTML 模板。

页面路径：

| 页面 | 路径 |
| --- | --- |
| 首页 | `/` |
| 视频分析 | `/video`、`/video_analysis` |
| 语义匹配与拼接 | `/embedding`、`/video_json_match` |
| 歌曲文本对齐 | `/song` |
| 素材清理 | `/delete`、`/vedio_delete`、`/video_delete` |
| 视频镜头分割 | `/segmentation`、`/video_segmentation` |
| 坏样本检测 | `/bad_sample_detection` |
| 硬字幕检测 | `/subtitle_detection` |
| 视频聚类 | `/video_clustering` |
| 聚类结果筛选 | `/cluster_review` |
| AI 视频评价 | `/ai_video_review` |
| MP4 扁平搬移 | `/mp4_flatten_move` |

## 当前目录结构

```text
src/
├── app/                  # FastAPI app 入口、静态资源挂载、统一 router 注册
├── app.py                # 旧 uvicorn app:app 兼容 wrapper
├── web/                  # 页面路由配置与浏览器端静态资源
├── templates/            # HTML 页面模板
├── api/                  # 旧 API 包与 legacy adapter，保留历史导入兼容
├── features/             # 新业务功能模块
├── core/                 # 跨功能公共能力：路径、JSON、文件、AI、媒体、任务、仓储
├── cli/                  # 新 CLI 命令与共享 runner 工具
├── tests/                # pytest 回归、API 冒烟、服务单测
├── docs/                 # 重构计划、架构文档、需求文档
├── requirements*.txt     # 分组依赖清单，requirements.txt 保持兼容聚合入口
├── data/                 # 本地数据目录，不提交
└── video_swiper_config.json
```

根目录脚本继续作为兼容入口保留，例如：

- `ai_video_review_cli.py`
- `video_clustering_cli.py`
- `balanced_ai_video_review_runner.py`
- `global_network_retry_runner.py`
- `batch_video_clustering_cli.py`

## 功能模块

| 新 feature | 旧兼容包 | 主要 API 前缀 | 说明 |
| --- | --- | --- | --- |
| `features.video_analysis` | `api.vedio_analysis` | `/api/video` | 视频抽帧、视觉分析、素材 JSON 更新 |
| `features.embedding_match` | `api.vedio_json_match` | `/api/embedding` | 歌词语义匹配、素材检索、视频拼接 |
| `features.song_alignment` | `api.song_txt_match` | `/api/song` | 在线搜索并下载歌曲/LRC、强制对齐，并按节拍补全纯音乐时间段 |
| `features.material_delete` | `api.vedio_delete` | `/api/delete`、`/api/video` | 素材预览、候选列表、删除与路径同步 |
| `features.video_segmentation` | `api.vedio_segmentation` | `/vedio_segmentation` | 使用 TransNetV2 做镜头检测和分割 |
| `features.bad_sample_detection` | `api.bad_sample_detection` | `/bad-sample-detection` | 坏样本主动学习、候选标注、模型训练 |
| `features.subtitle_detection` | `api.subtitle_detection` | `/subtitle-detection` | EasyOCR 硬字幕检测与移动 |
| `features.video_clustering` | `api.video_clustering` | `/video-clustering` | 基于特征向量的视频聚类整理 |
| `features.cluster_review` | `api.cluster_review` | `/cluster-review` | 聚类结果整类保留或废弃，并同步 metadata/outputs |
| `features.ai_video_review` | `api.ai_video_review` | `/ai-video-review` | AI 视频唯美评价与低分素材移除 |
| `features.mp4_flatten_move` | `api.mp4_flatten_move` | `/mp4-flatten-move` | 递归收集 MP4 到扁平输出目录并处理重名 |

### 在线获取歌曲与 LRC

歌曲文本对齐页支持通过明月浩空付费音乐 API 简化输入：

- 输入歌曲名和可选歌手名，跨网易云、QQ、酷狗、酷我搜索并按匹配度排序。
- 浏览器只提交来源和歌曲 ID；服务端重新确认候选，不接收客户端提供的任意下载 URL。
- 选中候选后可一键下载 MP3/LRC、提取纯歌词、转为对齐音频并生成完整时间轴 JSON。
- 文件固定保存到 src/outputs/song_downloads/{歌曲-歌手}/；重复处理会复用有效文件，也可手动勾选覆盖。
- 下载过程使用临时文件和大小/内容检查，防止错误页或不完整文件覆盖已有结果。
- 仅应获取你有权使用的内容；音频与歌词版权归相应平台和权利人所有。

### 歌词空白区间与节拍卡点补全

歌曲文本对齐页默认启用纯音乐区间补全：

- 对齐完成后比较音频总时长与每句歌词的开始/结束时间。
- 默认把大于等于 2 秒的未覆盖区间识别为前奏、间奏或尾奏；普通短暂停顿不会生成片段。
- 使用 Librosa 检测节拍，默认每 4 拍生成一个可编辑的纯音乐卡点段；检测失败时降级为每 2 秒分段。
- 导出的 JSON 会包含 segment_type、gap_type、beat_count、beat_times 和 bpm 等字段。
- 语义匹配页会保留这些字段，并为纯音乐片段使用内置的开场、转场或收尾检索词，不额外调用歌词语义 AI。

页面可调整最短空白秒数、每段拍数，也可以关闭尾奏或全部纯音乐补全。

## CLI 用法

查看兼容脚本帮助：

```powershell
python ai_video_review_cli.py --help
python video_clustering_cli.py --help
```

查看新命令模块帮助：

```powershell
python src\cli\commands\ai_video_review.py --help
python src\cli\commands\video_clustering.py --help
```

CLI 的公共能力位于 `src/cli/shared/`，包括 JSON 报告写入、worker 分片、网络重试结果归并和评价汇总统计。

## 测试与质量检查

从仓库根目录运行。新环境请先安装 `src\requirements-dev.txt`：

```powershell
python -m pip install -r src\requirements-dev.txt
python -m pytest
python -m pytest src\tests\api\test_q005_api_smoke.py -q
```

当前 `pytest.ini` 已设置：

- `testpaths = src/tests`
- `pythonpath = src`
- `addopts = -ra`

在 Codex 沙箱中运行测试时，可使用无缓存形式减少生成物：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -m pytest src\tests -q -p no:cacheprovider --basetemp .pytest_tmp_full
```

## 模型与本地缓存

- Ark 视觉/语义请求依赖 `ARK_MODEL_ID` 和 `ARK_API_KEY`。
- 语义匹配默认使用 `hfl/chinese-bert-wwm`，可通过 `EMBEDDING_MODEL_NAME` 改写。
- 歌词对齐默认使用 `jonatasgrosman/wav2vec2-large-xlsr-53-chinese-zh-cn`。
- 视频镜头分割依赖 `transnetv2-pytorch`。
- 硬字幕检测依赖 `easyocr`。
- 坏样本检测会在 `src/data/bad_samples/` 维护 metadata、模型和中间数据。

BERT、Wav2Vec2、Whisper、CLIP、EasyOCR 和 Demucs 等可下载权重不进入
源码仓库，统一保存在根目录 `.cache/models/`。一键部署会预下载完整模型；
也可以使用 `deploy.cmd -SkipModels` 后在首次使用时按需下载，或手动执行：

```powershell
.\.venv\Scripts\python.exe scripts\download_models.py --profile full
```

可通过 `CUTAPP_MODEL_CACHE_DIR` 修改缓存根目录。

## 开发约定

- 新业务代码优先进入 `src/features/<feature>/api`、`services`、`repositories` 或 `domain`。
- 跨 feature 的公共能力放到 `src/core/`，不要复制到具体业务模块。
- 旧 `src/api/*` 包保留兼容导入，尽量 re-export 或通过 `src/api/legacy/adapters.py` 指向新 feature router。
- 页面路径集中维护在 `src/web/pages.py`，模板请求统一使用 `/static/api_client.js` 暴露的 `window.AppApi`。
- 新增第三方依赖时同步更新对应 `src/requirements-*.txt` 分组；默认运行时依赖继续通过 `src/requirements.txt` 聚合。
- 修改后至少运行相关测试；涉及共享层、路由注册或兼容入口时运行 `python -m pytest src\tests`。
