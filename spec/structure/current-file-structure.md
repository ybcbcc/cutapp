# 当前文件结构

本文只描述当前公开项目结构，不记录旧便携包的历史布局。

## 根目录

- `README.md`：克隆、部署、启动、APP 安装和数据边界说明。
- `deploy.cmd`：Windows x64 CPU / NVIDIA GPU 一键部署入口。
- `start.cmd`：部署后的本机或局域网启动入口。
- `allow_lan_firewall.ps1`：可信局域网访问所需的防火墙辅助脚本。
- `requirements/`：部署使用的锁定依赖和约束。
- `scripts/`：部署、启动、模型下载和安装验证实现。
- `*_cli.py`、`*_runner.py`：视频评价、聚类和批处理工具。
- `.env.example`：不含密钥的环境变量模板。
- `.gitignore`：模型、环境、素材、输出、凭据和构建产物规则。

## 电脑端源码 `src/`

- `src/app/`：FastAPI 应用装配、路由、手机配对和服务入口。
- `src/core/`：公共路径、文件、媒体、模型缓存、AI 客户端和任务基础设施。
- `src/features/`：视频分析、歌词对齐、语义匹配、手机工作流等业务模块。
- `src/web/`、`src/templates/`：浏览器端页面和静态资源。
- `src/tests/`：单元、接口和工作流测试。
- `src/requirements*.txt`：开发者使用的分组依赖入口。

## Android `android-app/`

- `app/src/main/`：两个 flavor 共用的 UI、WebView 和视频缓存。
- `app/src/lan/`：同一可信局域网的直接连接实现。
- `app/src/remote/`：可选的个人 SSH 隧道实现；公开源码不含服务器或凭据。
- `build_apk.ps1`：LAN / Remote 调试包构建与验证脚本。
- `app/build/`、`.gradle/`：本机生成，不提交。

## 发布文件 `releases/`

- `CutPilot-lan-1.0.8.apk`：由当前 LAN 源码生成的公开安全安装包。
- `SHA256SUMS.txt`：上述 APK 的 SHA-256。

## 兼容入口 `portable_deployment/`

该目录只保留旧命令名的轻量兼容入口，实际转交根目录当前部署与启动脚本；
不再包含 Python、wheelhouse、模型或 FFmpeg。

## 本机生成内容

以下内容不属于源码提交集：

- `.venv/`：本机 Python 环境；
- `.cache/models/`：自动下载的模型与框架缓存；
- `.runtime/`：部署检测结果；
- `media/`、`src/outputs/`、`outputs/`：用户素材和运行结果；
- `.env`、SSH 私钥、证书和 Android 签名材料；
- Android / Gradle 构建目录以及 Remote APK。

