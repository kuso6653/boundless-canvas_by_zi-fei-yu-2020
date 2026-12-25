# 让图动起来

上传一张图，写一句希望它怎么动，生成 5 秒或 10 秒、带声音的视频。模型是开源的 MiniMax H3。

给小范围的人用：要登录，可以邀请朋友，有每天条数。做好的视频留在作品列表里，也能在画布上把几段接成一条。

用显卡出片时，一次只能做一条，所以要排队。改成地址和密钥以后，不使用显卡，也不排队，提交后直接开始。显卡开没开，只在管理页给管理员看。

## 页面

| 页面 | 谁能进 | 做什么 |
|---|---|---|
| 创作 | 登录用户 | 放图、写要求、选画质和时长，看进度、播放和下载 |
| 画布 | 登录用户 | 把几段视频接成一个故事，也可以从某一帧接着拍 |
| 管理 | 管理员 | 决定用不用显卡、配置外部视频接口、邀请和管理朋友 |
| 登录 / 邀请 | 公开 | 口令登录，或用管理员发的链接加入 |

管理员在 `config.json` 里把 `"admin"` 设为 `true`。普通用户进不了管理页，也看不到显卡状态。

## 界面

登录之后是创作页。

![创作页](docs/screenshots/studio.png)

管理页用来关掉显卡、填写视频接口的地址和密钥。

![管理页](docs/screenshots/admin.png)

## 两条出片的路

在管理页用一个开关选。

**用显卡。** 网站自己不跑模型。默认向 Google Colab 申请显卡，在上面跑 ComfyUI 和 H3。已经有自己的显卡和 ComfyUI 时，改成直接连那一台。一次做一条，大家轮着来，页面上能看到前面还有几条、大概还要多久。

**用地址和密钥。** 关掉「使用显卡」之后，创作只走你填的接口。提交后直接开始，不排队，页面上也不出现显卡。密钥只写在服务器的数据目录里。

接口约定（地址末尾不要斜杠）：

```http
POST {地址}/v1/videos
Authorization: Bearer {密钥}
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

密钥也可以改成放在 `X-API-Key`。做完了就直接返回视频，否则返回任务号，网站再来查：

```json
{"id": "任务号"}
```

```http
GET {地址}/v1/videos/{任务号}
```

```json
{"status": "queued", "progress": 0.4}
{"status": "succeeded", "video_url": "https://..."}
{"status": "failed", "error": "原因"}
```

`progress` 是 0 到 1。做成时 `status` 用 `succeeded`（也认 `success`、`completed`、`done`），并带上 `video_b64` 或 `video_url`。视频地址如果还在同一个站点下，下载时会带上密钥。管理页的「测试连接」访问 `GET {地址}/health`，没有这个路径也可以。

## 画质

| 档位 | 画面 | 说明 |
|---|---|---|
| 标准 | 1344×768 或 768×768 | 20 步，动作更细 |
| 省时 | 和标准一样大 | 8 步（有参考图则 4 步），更快 |
| 快速 | 864×480 或 640×640 | 先看效果 |

横图、竖图、方图按原图比例自动选。10 秒按 2 条每天的额度算。参考图最多 8 张，用来固定人物、衣服和道具。

## 本地先看一眼

不需要显卡，出来的是模拟视频：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_local.ps1
```

打开 http://127.0.0.1:18017 。登录口令在第一次运行时写进 `work/local/config.json`。

## 部署

服务器用 systemd，或者用 Docker Compose。步骤、环境变量和反向代理示例在 [deploy/README.md](deploy/README.md)。

## 使用前要知道

- 用显卡时，开着就一直扣 Colab 计算单元。用完在管理页关掉。
- 每次新开一台 Colab，都要重新下载大约 60 GB 模型。
- Colab 和 MiniMax H3 都有使用限制，见 [Colab FAQ](https://research.google.com/colaboratory/faq.html) 和 [H3 许可证](https://huggingface.co/MiniMaxAI/MiniMax-H3/raw/main/LICENSE)。
- 网页字体是思源黑体，授权见 `src/web/static/font/OFL.txt`。
