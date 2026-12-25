# 让图动起来

上传一张图，写一句希望它怎么动，生成 5 秒或 10 秒、带声音的视频。模型是开源的 MiniMax H3。

给小范围的人用：要登录，可以邀请朋友，有每天条数、排队和预计时间。做好的视频留在作品列表里，也能在画布上把几段接成一条。

## 页面

| 页面 | 谁能进 | 做什么 |
|---|---|---|
| 创作 | 登录用户 | 放图、写要求、选画质和时长，看进度、播放和下载 |
| 画布 | 登录用户 | 把几段视频接成一个故事，也可以从某一帧接着拍 |
| 管理 | 管理员 | 开关显卡、配置外部视频接口、邀请和管理朋友、看所有人的任务 |
| 登录 / 邀请 | 公开 | 口令登录，或用管理员发的链接加入 |

管理员在 `config.json` 里把 `"admin"` 设为 `true`。普通用户看不到管理页。

## 两条出片的路

两条可以同时开着。创作时如果配了外部接口，页面上会多一个选择。

**显卡。** 网站自己不跑模型。默认向 Google Colab 申请显卡，在上面跑 ComfyUI 和 H3。已经有自己的显卡和 ComfyUI 时，改成直接连那一台。没有显卡也能用模拟模式看界面。

**外部接口。** 在管理页填写地址、密钥和可选的模型名。显卡没开的时候，选了接口的任务照样做。密钥只写在服务器的数据目录里，不会发给其他用户。

接口按这个约定对接（地址末尾不要斜杠）：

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
{"status": "succeeded", "video_b64": "..."}
{"status": "succeeded", "video_url": "https://..."}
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

`progress` 是 0 到 1。`status` 做成时用 `succeeded`（也认 `success`、`completed`、`done`）。视频地址如果还在同一个站点下，下载时会带上密钥。管理页的「测试连接」访问的是 `GET {地址}/health`，没有这个路径也可以，只要地址能打开。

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

- 显卡开着就一直扣 Colab 计算单元。用完在管理页关掉。
- 每次新开一台 Colab，都要重新下载大约 60 GB 模型。
- Colab 和 MiniMax H3 都有使用限制，见 [Colab FAQ](https://research.google.com/colaboratory/faq.html) 和 [H3 许可证](https://huggingface.co/MiniMaxAI/MiniMax-H3/raw/main/LICENSE)。
- 网页字体是思源黑体，授权见 `src/web/static/font/OFL.txt`。
