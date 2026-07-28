# CutAPP

CutAPP 是一套本地视频素材整理与 AI 辅助剪辑工具。本仓库已将电脑端源码、
Android 控制端源码和当前 Android 版本统一整理，并把模型、虚拟环境、缓存、
用户素材、运行结果及私密配置移出版本控制。

当前包含：

- `src/`：Python / FastAPI 电脑端；
- `android-app/`：CutPilot Android 1.0.8（versionCode 9）源码；
- `releases/CutPilot-lan-1.0.8.apk`：可公开分发的 LAN 安装包；
- `deploy.cmd`：Windows x64 CPU / NVIDIA GPU 一键部署；
- `start.cmd`：部署后的统一启动入口。

## 一键部署

支持 Windows 10/11 x64。首次部署需要网络连接，建议预留至少 15 GB 空间。
GPU 模式目前支持装有可用驱动的 NVIDIA 显卡；AMD 或 Intel 显卡会使用 CPU
模式。

从 GitHub 拉取项目后，双击项目根目录的 `deploy.cmd`。脚本会自动：

1. 检测 CPU 或 NVIDIA GPU；
2. 查找 Python 3.10 x64，缺失时通过 `winget` 安装；
3. 创建项目独立的 `.venv`；
4. 从 PyTorch 官方源安装 CPU 或 CUDA 12.6 版本；
5. 安装锁定依赖并准备 FFmpeg / FFprobe；
6. 将模型下载到 `.cache/models`，而不是源码目录；
7. 创建默认 `media/` 素材目录和本机 `.env`；
8. 验证推理设备、依赖、媒体工具和 Web 服务。

也可以在终端中明确选择部署方式：

```powershell
.\deploy.cmd                  # 自动选择 CPU / NVIDIA GPU
.\deploy.cmd -Device cpu      # 强制 CPU
.\deploy.cmd -Device gpu      # 强制 NVIDIA GPU
.\deploy.cmd -SkipModels      # 暂不预下载模型，使用时按需下载
.\deploy.cmd -Recreate        # 重建本项目的虚拟环境
```

`-SkipModels` 适合先快速安装。之后首次使用对应功能时仍需要联网下载模型。
所有下载内容都保存在被 Git 忽略的 `.cache/models/` 中。

## 配置与启动

部署不会覆盖已有 `.env`。第一次部署会从 `.env.example` 创建一份本机
`.env`；基础浏览和本地处理可以直接启动，需要远端 AI 或付费音乐接口时，
再填写相应的 API Key。

本机使用：

```powershell
.\start.cmd
```

浏览器打开 <http://127.0.0.1:8000>。

可信局域网内连接手机：

```powershell
.\start.cmd -HostAddress 0.0.0.0
```

启动窗口会显示本次使用的手机配对码。若 Windows 防火墙尚未放行，可用
管理员 PowerShell 运行：

```powershell
.\allow_lan_firewall.ps1
```

请勿将这个开发服务直接暴露到公网。

## Android APP

可安装文件：

```text
releases/CutPilot-lan-1.0.8.apk
```

SHA-256：

```text
5AA93044765A3E83DFEC762BF035C93EAB955D37E32DC4658B199F4667503EC4
```

该 APK 来自本仓库的 1.0.8 LAN 源码，使用 Android 调试签名，适合个人侧载。
需要 Android 10 或更高版本。启动电脑端的 LAN 模式后，在 APP 中填写：

```text
http://<电脑的局域网 IP>:8000
```

如需自行构建，准备 JDK 17 和 Android SDK 36：

```powershell
Set-Location android-app
.\gradlew.bat --no-daemon :app:assembleLanDebug
```

远程 SSH flavor 仅供个人自建；其服务器信息和凭据不在仓库中。具体配置和
安全边界见 `android-app/README.md`。

## 目录与数据边界

```text
CutAPP/
├─ src/                    电脑端源码
├─ android-app/            Android 1.0.8 源码
├─ releases/               可公开的 LAN APK 与校验值
├─ requirements/           锁定依赖
├─ scripts/                部署、启动、模型下载和安装验证
├─ media/                  本机素材（部署后创建，不提交）
├─ .cache/models/          自动下载模型（不提交）
├─ .runtime/               本机部署状态（不提交）
├─ deploy.cmd
└─ start.cmd
```

以下内容不会进入 Git：

- 模型权重、Hugging Face / Torch / EasyOCR 缓存；
- `.venv`、Gradle 缓存和 Android 构建目录；
- 素材、上传文件、输出、索引、数据库和日志；
- `.env`、API Key、SSH 私钥、证书、签名文件；
- Remote APK、临时包和历史备份。

## 验证

只查看部署计划，不修改系统：

```powershell
.\deploy.cmd -PlanOnly -Device cpu
```

运行 Python 测试：

```powershell
.\.venv\Scripts\python.exe -m pytest src\tests -q
```

验证发布 APK：

```powershell
Get-FileHash .\releases\CutPilot-lan-1.0.8.apk -Algorithm SHA256
```

安全说明见 `SECURITY.md`。历史 Remote APK 曾包含部署专用 SSH 私钥；该 APK
和凭据均已从本项目排除，公开仓库前仍应在原服务器端吊销并轮换旧密钥。

