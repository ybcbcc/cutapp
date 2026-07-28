# Git 提交指南

## 应提交

- `src/`、`android-app/` 中的源码与资源；
- `scripts/`、`deploy.cmd`、`start.cmd`；
- `requirements/` 中的部署依赖锁，以及开发用的
  `src/requirements*.txt` 分组依赖；
- README、测试、规范和示例配置；
- `releases/CutPilot-lan-1.0.8.apk` 及其 SHA-256 校验文件。

## 不应提交

- `.env`、API Key、Cookie、SSH 私钥、证书和 Android 签名文件；
- `.venv/`、`.cache/`、`.runtime/`、Gradle 缓存和构建目录；
- 模型权重、Hugging Face snapshots、Torch / EasyOCR 缓存；
- 用户素材、上传文件、运行输出、索引、数据库和日志；
- Remote APK、临时压缩包、备份文件。

模型不使用 Git LFS。本项目的模型提供器会把缺失权重下载到
`.cache/models/`；也可以运行 `scripts/download_models.py` 预下载。

开发者手动安装兼容运行依赖和测试依赖时分别使用：

```powershell
python -m pip install -r src\requirements.txt
python -m pip install -r src\requirements-dev.txt
```

提交前至少执行：

```powershell
git status --short --ignored
git diff --check
.\deploy.cmd -PlanOnly -Device cpu
```

确认没有意外提交的凭据、绝对路径、大文件或生成物后再提交。

