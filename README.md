![无界画布 · Boundless Canvas｜让创意，不止于边界。](docs/assets/boundless-canvas.jpg)

# 无界画布 · Boundless Canvas

无界画布是一个可以自己部署的 AI 影像创作平台。上传首帧，选好模型，写下镜头怎么动、想听到什么声音，就能生成第一段视频。把它放上无限画布，从同一帧试拍不同分支，再选出喜欢的镜头，排成故事并导出。

支持 MiniMax H3、H3 Time 和兼容的视频接口。可以使用站内显卡、管理员共享的接口，或在管理员允许后接入自己的服务商。

[![FastAI · MiniMax H3 参考价每秒 0.08 元，点击注册](docs/assets/fastai-banner.png)](https://www.fastaitoken.com/register?aff=R77459FR9JU6&utm=video)

本项目使用 [FastAI](https://www.fastaitoken.com/register?aff=R77459FR9JU6&utm=video) 调试视频接口，录屏中的两段列车视频由 MiniMax H3 Time 生成。

## 完整操作录屏

https://github.com/user-attachments/assets/f8628ac0-dbfe-48d3-bb9a-ca83527ce2eb

[在浏览器中单独播放](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4)　[下载原画质 WebM（约 76 MB）](https://raw.githubusercontent.com/zi-fei-yu-2020/boundless-canvas/a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.webm)

全长 13 分 29 秒，无声。录屏保留了更名前的界面，当前界面见下方截图。以下章节链接会在独立播放器中打开。

[00:51 创作页生成](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4#t=51)　[05:42 用户管理](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4#t=342)　[07:08 个人接口与画布续拍](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/boundless-canvas@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4#t=428)

[快速开始](#快速开始)　[登录与注册](#登录与注册)　[创作页](#创作页)　[画布续拍](#画布续拍)　[我的配置](#我的配置)　[管理后台](#管理后台)　[部署指南](deploy/README.md)　[版本发布](https://github.com/zi-fei-yu-2020/boundless-canvas/releases)

## 快速开始

**从 h3-video 升级**请先看[数据卷迁移说明](deploy/README.md#从旧版升级)，保留原来的账号、接口和作品。首次安装可直接克隆仓库。

```sh
git clone https://github.com/zi-fei-yu-2020/boundless-canvas.git
cd boundless-canvas
```

### Windows 本地预览

安装 Python 3.12 和 Python 启动器后，在项目根目录打开 PowerShell，运行以下命令。

```powershell
powershell -ExecutionPolicy Bypass -File .\run_local.ps1
```

首次启动会创建虚拟环境并安装依赖。在浏览器中打开以下地址。

```text
http://127.0.0.1:18017
```

测试用户名和随机密码保存在 `work/local/config.json` 中。标有 `"admin": true` 的账号可以进入管理后台。

### Docker Compose

在项目根目录执行以下命令。已有配置时跳过复制步骤，保留原有的 `.env` 和 `config.json`。

```sh
cp deploy/compose.env.example .env
cp deploy/gateway_config.example.json config.json
```

**先修改 `config.json` 中的管理员密码**，长度为 8 到 128 个字符。示例密码无法启动服务。保存后拉取镜像并启动。

```sh
docker compose pull
docker compose up -d --no-build
```

容器启动后，在浏览器中打开以下地址。

```text
http://127.0.0.1:18117
```

使用 `config.json` 中的用户名和密码登录。公网部署、HTTPS、数据卷备份和升级步骤见 [部署指南](deploy/README.md)。

两种启动方式默认都用模拟后端，可以先体验上传、生成和导出。要生成真实视频，请配置视频接口，或按部署指南接入 Colab 或已有的 ComfyUI。

## 登录与注册

使用用户名和密码登录。点击密码框右侧的眼睛图标即可查看或隐藏密码。

![电脑端登录页，密码框右侧有眼睛图标](docs/screenshots/sign-in.png)

**手机注册**　默认开放注册，无需邀请码。注册后会进入「我的配置」。新注册的用户默认没有站内显卡和共享接口权限。

<p align="center">
  <img src="docs/screenshots/register-mobile.png" width="300" alt="手机注册页，填写用户名和密码后注册并登录">
</p>

## 创作页

上传首帧，写下动作、运镜和声音要求，选择时长、分辨率和出片方式。生成后可以在作品列表里播放、下载或继续编辑。

![创作页左侧选择首帧、时长和出片方式，右侧展示作品](docs/screenshots/create.png)

## 画布续拍

1. 新建画布，上传首帧图片，或从作品中添加已生成的视频。
2. 选中视频，点击「接着拍」，用尾帧衔接下一段。想保留原片并尝试其他效果，可以选「换个版本」。
3. 把要保留的片段加入下方的故事条，拖动调整顺序。连起来预览后，将故事导出为一个视频文件。

![画布上从列车首帧连接到两段视频，下方故事条按顺序排列两段视频](docs/screenshots/board.png)

## 我的配置

登录后在「我的配置」选择默认出片方式。创作和画布里可以为单次任务切换。生成失败时，系统不会自动改用其他账户付费。

| 方式 | 使用条件 | 任务处理 |
|---|---|---|
| 站内显卡 | 管理员开启显卡并授权 | 站内排队，一次处理一条 |
| 共享接口 | 管理员配置并启用接口，给用户授权 | 直接提交，使用管理员的服务商账户 |
| 个人接口 | 管理员允许用户自配，用户保存自己的接口 | 直接提交，使用自己的服务商账户 |

共享和个人接口都不占用站内显卡队列，也没有站内接口并发上限。服务商可能限流。三种方式都计入每日额度，每 5 秒计 1 条，不满 5 秒向上取整。例如 6 秒和 10 秒都计 2 条。

### 添加个人接口

使用演示中的服务时，可先[注册 FastAI](https://www.fastaitoken.com/register?aff=R77459FR9JU6&utm=video)，再在「我的配置」中填写站点地址 `https://www.fastaitoken.com` 和自己的 API 密钥。

每个账号可以保存一个个人接口。填写兼容视频网关的公网 HTTPS 地址和密钥，选择 MiniMax H3、MiniMax H3 Time，或从网关读取支持的 MiniMax 图生视频模型。保存时会测试连接，并将个人接口设为默认。网关未提供模型列表时，测试只能验证密钥，模型是否可用以实际生成为准。

![电脑端我的配置，左侧选择出片方式，右侧设置个人接口和模型](docs/screenshots/my-config.png)

**手机端配置**　出片方式和接口表单上下排列。更换网关地址时要重新填写密钥。个人接口有任务运行时，需等任务结束后再修改或删除。

<p align="center">
  <img src="docs/screenshots/my-config-mobile.png" width="300" alt="手机端我的配置，出片方式下方是视频接口、密钥和模型表单">
</p>

### 管理员关闭自配后

普通用户只能使用已获授权的站内显卡和共享接口。如果原来默认使用个人接口，需要重新选择。已提交的任务继续执行，个人接口配置仍加密保存，重新开放后可继续使用。

![关闭个人接口后，普通用户可在已获授权的显卡和共享接口之间选择](docs/screenshots/config-closed.png)

## 管理后台

管理员在「管理」中配置共享接口、查看任务和控制站内显卡。「怎么出片」里的「允许用户自配接口」默认关闭，开启后所有普通用户都可以添加个人接口。该开关不影响管理员自己的个人接口。

![管理概览，显示共享接口、显卡开关、个人接口开关和全站任务](docs/screenshots/admin-overview.png)

### 用户管理

进入「管理 → 用户管理」可以添加用户、搜索账号、筛选权限或关闭注册。关闭注册后，已有用户仍可登录，管理员也能继续添加账号。管理员身份在 `config.json` 中指定，网页上无法修改或删除管理员。

![用户管理页，包含注册开关、添加用户、搜索和权限筛选](docs/screenshots/users.png)

点击「编辑」可以分别授权显卡和共享接口、设置每日额度或停用账号。默认额度取自 `limits.daily`，未配置时为 10，编辑时留空表示不限。授权变更适用于新任务。

![编辑用户的密码、每日额度、显卡和共享接口权限](docs/screenshots/user-edit.png)

停用账号会注销已有登录。重置密码会清除该用户的个人接口和默认选择。删除前需等任务结束，删除后保留已有作品和画布，原用户名不能再次注册。

### 手机管理

左图为管理概览，右图为用户管理。点击图片可以查看原图。

<p align="center">
  <img src="docs/screenshots/admin-mobile.png" width="44%" alt="手机管理概览，可检查接口、调整出片开关和查看任务">
  <img src="docs/screenshots/users-mobile.png" width="44%" alt="手机用户管理，可设置注册开关并编辑用户">
</p>

## 生成参数与费用

**视频接口**　时长和分辨率取决于模型。系统根据裁剪后的首帧选择模型支持的接近比例，输出尺寸以生成结果为准。页面金额为预估，实际扣费以服务商为准。断线后系统不会自动重复下单。已有服务商任务号时，重启后会继续查询结果。取消站内任务不保证服务商停止计费。

**站内显卡**　使用真实显卡时，可连接已有的 ComfyUI，或用 Colab 运行 ComfyUI 和 MiniMax H3。横图、竖图和方图会自动选择方向，最多可添加 8 张参考图。

| 档位 | 横图 / 方图 | 说明 |
|---|---|---|
| 标准 | 1344 × 768 / 768 × 768 | 20 步 |
| 均衡 | 与标准相同 | 8 步，有参考图时为 4 步 |
| 快速 | 864 × 480 / 640 × 640 | 适合预览 |

Colab 实例运行期间会消耗计算单元，新实例还需下载约 60 GB 模型。用完后请在管理页关闭实例并确认已释放。使用前可查阅 [Colab FAQ](https://research.google.com/colaboratory/faq.html) 和 [MiniMax H3 许可证](https://huggingface.co/MiniMaxAI/MiniMax-H3/raw/main/LICENSE)。

## 视频接口对接

以下路径由服务端向视频服务商请求。普通用户只需在「我的配置」中填写地址、密钥和模型。

<details>
<summary>视频网关协议、首帧与参考图请求示例</summary>

填写服务商提供的站点地址，例如 `https://www.fastaitoken.com`。程序会为该站点选择视频域名。读取模型能力后，先上传图片，再提交生成请求，最后按任务号查询进度。

```http
GET  {地址}/api/v1/models
POST {地址}/api/v1/uploads
POST {地址}/v1/videos/generations
GET  {地址}/v1/videos/{任务号}
```

单张首帧的示例请求如下，图片地址取自上传结果。

```json
{
  "model": "minimax-h3-time",
  "prompt": "镜头跟随红色列车穿过山谷",
  "images": ["https://example.com/first-frame.jpg"],
  "mode": "first_last_frame",
  "duration": 5,
  "ratio": "16:9",
  "resolution": "768p"
}
```

使用参考图时，模型需要支持 `omni`。将 `mode` 改为 `omni`，在 `images` 的首帧地址后依次追加参考图地址。网关的 `progress` 按 0 到 100 表示。

</details>

<details>
<summary>共享接口的简单协议和异步返回示例</summary>

管理员还可以配置简单协议的共享接口。默认通过 `Authorization: Bearer <密钥>` 认证，也可选 `X-API-Key`。

```http
POST {地址}/v1/videos
Content-Type: application/json
```

```json
{
  "model": "配置了模型名时才发送此字段",
  "prompt": "镜头跟随红色列车穿过山谷",
  "seconds": 5,
  "width": 1344,
  "height": 768,
  "seed": 1,
  "image": "首帧的 base64 字符串，不含 data: 前缀",
  "refs": ["参考图的 base64 字符串"]
}
```

服务商可以直接返回视频，也可以先返回任务号。异步任务通过 `GET {地址}/v1/videos/{任务号}` 查询。以下每行代表一次独立的响应。

```jsonl
{"id": "任务号"}
{"status": "queued", "progress": 0.4}
{"status": "succeeded", "video_url": "https://example.com/video.mp4"}
{"status": "failed", "error": "失败原因"}
```

`progress` 的范围是 0 到 1。成功状态支持 `succeeded`、`success`、`completed` 和 `done`，结果提供 `video_b64` 或 `video_url`。下载成片时仅对同源地址发送接口密钥。

测试连接时会查询一个不存在的任务，返回 404 和 JSON 表示接口可达，必要时还会检查 `GET {地址}/health`。

</details>

## 开发与发布

- [服务端](src/) 的入口为 `gateway.py`，本地预览用 `dev_server.py`。视频接口在 `channels.py` 和 `personal.py`，画布在 `boards.py`。
- [前端页面](src/web/) 的样式和脚本分别位于 `static/css/` 和 `static/js/`。修改文案后可用 [字体脚本](scripts/build_font.py) 更新字形，详见 [字体授权](src/web/static/font/OFL.txt)。
- [测试](tests/) 在仓库根目录运行 `python -m pytest tests -q`，依赖安装见 [部署指南](deploy/README.md)。[演示录像](docs/demo/) 和 [页面截图](docs/screenshots/) 存在 `docs/`。
- `work/` 保存本机配置和验证数据，默认预览实例在 `work/local/`，可用 `H3_DEV_HOME` 指定独立实例。该目录不进入 Git 和 Docker 镜像。

每次推送到 `main`，[发布工作流](.github/workflows/image.yml) 会构建 `ghcr.io/zi-fei-yu-2020/boundless-canvas` 镜像，递增版本号并更新 `latest`。在 [Releases](https://github.com/zi-fei-yu-2020/boundless-canvas/releases) 可以查看各版更新记录、镜像拉取命令和部署说明。
