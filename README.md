# 让图动起来

上传一张图，写一句话，得到一段带声音的视频。用户可自行注册，管理员可以设置每日额度和出片权限。做好的视频留在作品里，也能在画布上接成一条故事。

出片有两条路。用自己的显卡时要排队，一次一条。共享接口和个人接口都能直接提交，显卡关闭时也能用。

[![点击播放完整录屏，了解如何从首帧生成视频并在画布中续拍](docs/screenshots/create.png)](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/h3-video@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4)

[▶ 在线播放完整录屏](https://cdn.jsdelivr.net/gh/zi-fei-yu-2020/h3-video@a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.mp4) · 13 分 29 秒 · 无声　[下载原画质 WebM（约 76 MB）](https://raw.githubusercontent.com/zi-fei-yu-2020/h3-video/a0bec76a74ab7ee641c5abf659ba9f01ccb7eea6/docs/demo/site-tour.webm)

录屏展示了注册登录、用户管理和接口配置的完整流程。创作页先用共享接口生成第一段视频，再在画布中用个人接口从尾帧续拍，最后将两段视频合并导出。

## 页面

| 页面 | 谁能进 | 做什么 |
|---|---|---|
| 创作 | 登录用户 | 放图、写要求、选时长和分辨率，看进度、播放、下载 |
| 画布 | 登录用户 | 从一张图分出几段，接着拍，排好以后连成一条 |
| 我的配置 | 登录用户 | 查看显卡和共享接口，添加个人视频网关，选择默认出片方式 |
| 管理 | 管理员 | 看今天的概况和所有人的任务，配置外部接口，决定用不用显卡 |
| 用户管理 | 管理员 | 开关注册、增删用户、停用账号、重置密码、配置每日额度和出片权限 |
| 登录 / 注册 | 公开 | 使用用户名和密码登录或注册 |

## 注册和授权

初次使用时，管理员用 `config.json` 中的 `name` 和 `password` 登录。进入「管理 → 用户管理」(`/admin/users`) 即可管理普通用户。管理员身份由配置文件中的 `"admin": true` 指定，网页上不能修改或删除管理员。

- 注册默认开放，无需邀请码。管理员关闭注册后，已有用户仍可登录，管理员仍能添加新账号。
- 新账号默认没有站内显卡或共享接口权限。注册后进入「我的配置」查看可用的出片方式。
- 「管理 → 怎么出片 → 允许用户自配接口」默认关闭。开启后，所有普通用户可添加自己的视频网关。关闭后，用户只能使用已授权的显卡和共享接口，管理员自己的个人接口不受影响。
- 点击用户旁的「编辑」，可单独开放站内显卡、共享接口，或同时开放两者。全站开关和个人授权都已开启时才能使用相应资源。授权变更作用于新提交的任务，已受理的任务继续执行。
- 每日额度默认按 `limits.daily` 设置，未指定时为 10。每条视频按 5 秒向上取整，个人接口、共享接口和显卡都计入。管理员可将额度留空，表示不限。
- 停用会注销已有登录，重新启用后用户可再次登录。重置密码会清除用户的个人接口和默认选择。删除账号还会保留旧作品、画布并锁定用户名。请等待排队和生成中的任务结束后再删除。

## 界面

登录之后是创作页。左边做一条，右边是已经做好的作品。

![创作页：选好图、写好要求，可以看到时长和预估](docs/screenshots/create.png)

「我的配置」可选择默认出片方式。管理员开启自配后，右侧会显示个人接口表单。[查看关闭时的界面](docs/screenshots/config-closed.png) · [查看手机布局](docs/screenshots/my-config-mobile.png)

![我的配置，选择默认出片方式和个人 MiniMax 视频接口](docs/screenshots/my-config.png)

管理页上面是接口和开关，下面是所有人的任务。密钥只留在这台服务器上，页面里也只显示末尾几位。[查看手机布局](docs/screenshots/admin-mobile.png)

![管理页：接口、显卡和个人接口开关、任务列表](docs/screenshots/admin-overview.png)

在用户列表里搜索用户名，或按状态和权限筛选。[查看手机布局](docs/screenshots/users-mobile.png) · [编辑用户权限](docs/screenshots/user-edit.png)

![用户管理和注册开关](docs/screenshots/users.png)

画布把一段视频和它的来历排开。底下的故事条可以调整顺序、连起来看，再导出成一条。

![画布：两段接成一个故事，可以下载成片](docs/screenshots/board.png)

![登录页](docs/screenshots/sign-in.png)

[查看手机注册页面](docs/screenshots/register-mobile.png)

## 两条出片的路

两条路可以同时留着，做的时候选一条。管理页的开关能把显卡整个关掉。

**用显卡。** 网站自己不跑模型。默认向 Google Colab 申请显卡，在上面跑 ComfyUI 和 MiniMax H3。已经有自己的显卡和 ComfyUI 时，改成直接连那一台。一次做一条，大家轮着来，页面上能看到前面还有几条、大概还要多久。

**使用视频接口**

共享接口和个人接口都直接提交，不受站内显卡排队人数或接口并发数限制。每日额度照常计算，服务商也可能限流。共享接口使用管理员的服务商账户，个人接口使用自己的账户。

登录后打开「我的配置」(`/my-config`)。点击已开放的显卡或共享接口即可设为默认。管理员开启「允许用户自配接口」后，每个用户还可以添加一个个人接口。填写兼容下方视频网关协议的公网 HTTPS 地址和密钥，选择 MiniMax H3、H3 Time 或从网关读取支持的 MiniMax 图生视频模型。保存时会验证连接并设为默认，无需提交视频。如果网关未提供模型列表，只能验证密钥，预设模型是否可用要以实际生成为准。

关闭自配后，已保存的个人接口和密钥仍加密保留，进行中的任务会继续完成。原本默认使用个人接口的用户需要重新选择出片方式。再次开启后可以继续使用原有配置。

默认方式随账号保存。创作和画布中可临时切换，生成失败不会自动换用其他账户付费。个人接口有任务在做时，等任务结束后再更改或删除。更换网关地址需重填密钥。

走接口时，时长和分辨率按模型来，画面比例跟着原图。页面上的金额是按公开标价做的预估，真实扣费以服务商为准。提交只发一次，断了也不自动重试，免得扣两次。对方一般没有取消接口，已经提交的任务取消了也可能照样扣费。重启网站不会把正在做的任务再交一遍，只会接着把成片取回来。

### 视频网关

地址填服务商给你的站点即可，例如 `https://www.fastaitoken.com`。程序会改走它的视频域名。先传图，再提交，然后每 5 秒查一次：

```http
GET  {地址}/api/v1/models
POST {地址}/api/v1/uploads
POST {地址}/v1/videos/generations
GET  {地址}/v1/videos/{任务号}
```

```json
{
  "model": "minimax-h3-time",
  "prompt": "要求",
  "images": ["首帧地址", "参考图地址"],
  "mode": "first_last_frame",
  "duration": 5,
  "ratio": "16:9",
  "resolution": "768p"
}
```

有参考图时 `mode` 用 `omni`。`progress` 是 0 到 100。时长、分辨率、参考图数量超出模型范围时，提交前就会拦下。

### 简单约定

管理员还可以添加按下面约定搭建的共享接口。密钥放在 `Authorization: Bearer`，也可以改成 `X-API-Key`。

```http
POST {地址}/v1/videos
Content-Type: application/json
```

```json
{
  "model": "填了模型名才有这一项",
  "prompt": "要求",
  "seconds": 5,
  "width": 1344,
  "height": 768,
  "seed": 1,
  "image": "底图的 base64，没有 data: 前缀",
  "refs": ["参考图的 base64"]
}
```

做完了就直接返回视频。否则返回任务号，网站再来查 `GET {地址}/v1/videos/{任务号}`：

```json
{"id": "任务号"}
{"status": "queued", "progress": 0.4}
{"status": "succeeded", "video_url": "https://..."}
{"status": "failed", "error": "原因"}
```

`progress` 是 0 到 1。做成时 `status` 用 `succeeded`（也认 `success`、`completed`、`done`），并带上 `video_b64` 或 `video_url`。测试连接时会查一个不存在的任务，返回 404 和一段 JSON 就算通；没有的话再看 `GET {地址}/health`。成片地址和接口在同一个网站时，下载才会带上密钥。

## 显卡上的画质

走显卡时才有这三档。走接口时不显示它们，改成模型自己的时长和分辨率。

| 档位 | 画面 | 说明 |
|---|---|---|
| 标准 | 1344×768 或 768×768 | 20 步，动作更细 |
| 省时 | 和标准一样大 | 8 步（有参考图则 4 步），更快 |
| 快速 | 864×480 或 640×640 | 先看效果 |

横图、竖图、方图按原图比例自动选。10 秒按 2 条每天的额度算。参考图最多 8 张，用来固定人物、衣服和道具。

## 项目目录

| 路径 | 用途 |
|---|---|
| [src/](src/) | 服务端。生产入口 `gateway.py`，本地入口 `dev_server.py`，视频接口在 `channels.py` 和 `personal.py`，画布在 `boards.py` |
| [src/web/](src/web/) | 六个页面。样式和脚本分别放在 `static/css/`、`static/js/`，字体和示例图放在 `static/font/`、`static/sample/` |
| [tests/](tests/) | 自动化测试，在仓库根目录运行 `python -m pytest tests -q` |
| [scripts/](scripts/) | 开发工具。修改界面文案后可用 `python scripts/build_font.py` 更新字体子集 |
| [deploy/](deploy/README.md) | 管理员配置、Compose 环境变量、systemd 和 Caddy 模板及部署步骤 |
| [docs/](docs/) | `demo/` 存演示录像，`screenshots/` 存当前截图，`notes/` 存技术记录 |
| [.github/workflows/](.github/workflows/) | 推送到 `main` 后构建和发布镜像 |
| `work/` | 本机运行数据和验证材料，Git 和 Docker 均忽略。默认实例在 `local/`，独立实例由 `H3_DEV_HOME` 指定 |

首次使用 Compose 时，从 `deploy/` 复制示例文件，生成仓库根目录下的 `.env` 和 `config.json`。已有实例继续使用原配置。

## 本地先看一眼

不需要显卡，出来的是模拟视频：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_local.ps1
```

打开 http://127.0.0.1:18017 。本地测试账号的用户名和随机密码在第一次运行时写进 `work/local/config.json`，这个目录不要提交。

## 部署

服务器用 systemd，或者用 Docker Compose。步骤、环境变量和反向代理示例在 [deploy/README.md](deploy/README.md)。

每次推送到 `main`，GitHub Actions 会构建并发布 `ghcr.io/zi-fei-yu-2020/h3-video` 镜像。版本从 `0.0.1` 开始递增，`latest` 指向最新镜像。发布成功后，[Releases](https://github.com/zi-fei-yu-2020/h3-video/releases) 会自动列出对应版本的更新记录、镜像拉取命令和部署说明。

## 使用前要知道

- 用显卡时，开着就一直扣 Colab 计算单元。用完在管理页关掉。
- 每次新开一台 Colab，都要重新下载大约 60 GB 模型。
- Colab 和 MiniMax H3 都有使用限制，见 [Colab FAQ](https://research.google.com/colaboratory/faq.html) 和 [H3 许可证](https://huggingface.co/MiniMaxAI/MiniMax-H3/raw/main/LICENSE)。
- 网页字体是思源黑体，授权见 `src/web/static/font/OFL.txt`。
