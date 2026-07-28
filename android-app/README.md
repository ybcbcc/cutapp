# CutPilot Android 控制端

当前源码版本为 `1.0.8`（`versionCode 9`），包含两个 flavor：

- `lan`：推荐公开发布，直接连接同一可信局域网中的工作站，不包含 SSH 依赖或凭据。
- `remote`：供个人自建 SSH 隧道使用；公开源码默认未配置，不包含固定主机、用户、私钥或 `known_hosts`。

APP 采用轻量原生安全壳：Android 负责工作站连接、受限 WebView、系统返回、全屏视频与下载队列；AI 分析和视频渲染继续由电脑完成。这样后端工作流升级后，手机控制界面可以同步更新，无需每次重新发布 APK。

## Android Studio 构建

要求：

- Android Studio 可使用的 JDK 17；
- Android SDK 36；
- 首次同步 Gradle 时允许联网下载构建依赖。

直接在 Android Studio 中打开 `android-app/`，等待 Gradle Sync 完成，选择 `app` 配置后运行即可。也可以在 PowerShell 中执行：

```powershell
cd android-app
.\build_apk.ps1 -Flavor Lan
```

LAN 调试 APK 会输出到：

```text
android-app/app/build/outputs/apk/lan/debug/app-lan-debug.apk
```

构建脚本不会向 `releases/` 复制文件。当前工程使用调试签名，适合个人侧载。长期分发时请使用安全保存的正式签名，签名文件与密码不得提交到仓库。

## Remote 私人构建

Remote flavor 使用 Maven Central 的 `com.github.mwiede:jsch:0.2.16`，不依赖仓库内 JAR。未配置时仍可编译，但运行后会明确提示公网版尚未配置，并且不会连接任何旧服务器。

构建私人 Remote APK 前，可在本机设置：

| 环境变量 | 用途 | 默认值 |
| --- | --- | --- |
| `CUTPILOT_REMOTE_SSH_HOST` | SSH 主机 | 必填 |
| `CUTPILOT_REMOTE_SSH_PORT` | SSH 端口 | `22` |
| `CUTPILOT_REMOTE_SSH_USER` | SSH 用户 | 必填 |
| `CUTPILOT_REMOTE_PRIVATE_KEY_FILE` | 本机私钥文件绝对路径 | 必填 |
| `CUTPILOT_REMOTE_KNOWN_HOSTS_FILE` | 本机 `known_hosts` 绝对路径 | 必填 |
| `CUTPILOT_REMOTE_LOCAL_PORT` | 手机本地转发端口 | `18010` |
| `CUTPILOT_REMOTE_SERVICE_HOST` | SSH 主机看到的服务地址 | `127.0.0.1` |
| `CUTPILOT_REMOTE_SERVICE_PORT` | SSH 主机看到的服务端口 | `8000` |

然后运行 `.\build_apk.ps1 -Flavor Remote`。也可使用同名 Gradle 属性，例如 `-PcutpilotRemoteSshHost=...`；不要把真实值写入项目的 `gradle.properties`。

Remote 构建强制校验 `known_hosts`。私钥只从构建机器读取，但会进入自定义 APK，因此 Remote APK 只能作为个人私有产物，绝不能上传到公开仓库或 Release。应使用权限最小、可吊销且不与管理密钥复用的专用密钥。任何曾被打入旧 APK 的密钥都应在服务器端吊销并轮换。

## 电脑端启动

首次使用时，在仓库根目录运行一键部署：

```powershell
.\deploy.cmd
```

然后启动可信局域网模式：

```powershell
.\start.cmd -HostAddress 0.0.0.0
```

启动窗口会显示电脑地址和本次的 6 位配对码。手机与电脑连接同一 WiFi 后：

1. 在 APP 连接页填写 `http://<电脑局域网IP>:8000`；
2. 在控制台输入启动窗口显示的配对码；
3. 搜索歌曲并选择版本；
4. 填写电脑上的视频素材库目录；
5. 点击“生成视频”。

如果无法连接，请确认 Windows 网络配置为“专用网络”。仍被防火墙拦截时，以管理员身份运行：

```powershell
.\allow_lan_firewall.ps1
```

同一 WiFi 模式使用局域网 HTTP，请只在可信网络中使用。配对码会保护远程 API，但不能替代 HTTPS 的传输加密。

## 工程结构

- `MainActivity.java`：工作站连接、WebView 安全边界、返回键、全屏视频和系统下载。
- `ServerUrl.java`：规范化服务器地址，并阻止账号密码、查询参数与跨服务器导航。
- `InkWaveView.java`：连接页的音视频节奏标识。
- `res/layout/activity_main.xml`：适配手机、横屏、平板及系统字体缩放的连接页。
- `network_security_config.xml`：允许用户明确填写的局域网 HTTP 地址。
