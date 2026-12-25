# 部署

网站是 FastAPI，前端不用打包。Python 在 3.12 上运行过。

```
浏览器 → Caddy → 网站 → 显卡（Colab 或已有的 ComfyUI）
                     ↘ 管理页里配置的外部视频接口
```

图片、成片和排队记录都在网站这台机器上。

## Docker Compose

适合先跑起来。镜像里已经装了 Colab 用的依赖；只用外部接口或模拟时，把 `.env` 里的 `H3_BACKEND` 留成 `mock` 即可。

1. 准备口令和环境变量。口令至少 8 位，不能用文件里的占位文字：

   ```bash
   cp gateway_config.example.json config.json
   cp .env.example .env
   ```

   用浏览器直接打开 `http://` 时，`.env` 里要保留 `H3_INSECURE_COOKIE=1`。放到 HTTPS 域名后面以后，删掉这一项。

2. 启动：

   ```bash
   docker compose up -d --build
   ```

   打开 http://127.0.0.1:18117 。数据在名为 `h3data` 的卷里，接口密钥也在里面（`channels.json`）。

3. 要用 Colab 时，把 `.env` 的 `H3_BACKEND` 改成 `colab`，再进容器做一次授权（只要一次）：

   ```bash
   docker compose exec h3-video python src/colab_backend.py login
   ```

   `check` 看余额，`stop` 关掉网站开的显卡。授权文件在数据卷的 `colab-token.json`。

4. 前面有自己的域名时，用宿主机上的 Caddy 反代 `127.0.0.1:18117`，示例见 `Caddyfile.example`。

改代码后要重新 `docker compose up -d --build`。只改 `config.json` 不用重建，大约 1 秒内生效。

## 装到 Ubuntu 上

下面的命令在仓库根目录执行。路径可以自己改。

1. 建用户和目录，把 `src/` 里的内容放到 `/opt/h3-video/app`：

   ```bash
   sudo useradd --system --home-dir /var/lib/h3-video --shell /usr/sbin/nologin h3video
   sudo mkdir -p /opt/h3-video /etc/h3-video
   sudo cp -r src /opt/h3-video/app
   sudo install -d -o h3video -g h3video -m 700 /var/lib/h3-video /var/lib/h3-video/site
   sudo python3 -m venv /opt/h3-video/venv
   sudo /opt/h3-video/venv/bin/pip install -r requirements.txt -r requirements-colab.txt
   ```

2. 放配置。`config.json` 里的口令至少 8 位，互不相同；占位文字不改，程序不会启动：

   ```bash
   sudo cp gateway_config.example.json /etc/h3-video/config.json
   sudo cp deploy/h3-video.env.example /etc/h3-video/h3-video.env
   sudo chown root:h3video /etc/h3-video/*
   sudo chmod 640 /etc/h3-video/*
   ```

3. 授权自己的 Google 账号，账号里要有 Colab 计算单元：

   ```bash
   sudo -u h3video env H3_DATA=/var/lib/h3-video/site H3_COLAB_TOKEN=/var/lib/h3-video/colab-token.json /opt/h3-video/venv/bin/python /opt/h3-video/app/colab_backend.py login
   ```

   把 `login` 换成 `check` 可以看余额和正在运行的显卡，换成 `stop` 可以关掉网站开的显卡。

4. 把 `deploy/h3-video.service.example` 放到 `/etc/systemd/system/h3-video.service`，然后：

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now h3-video
   ```

5. 参考 `deploy/Caddyfile.example` 配好域名和 HTTPS。网站默认只在 HTTPS 下能登录。

已经有自己的显卡和 ComfyUI 时，设 `H3_BACKEND=comfy`、`H3_COMFY_HOST`、`H3_COMFY_DIR`，可以不用 Colab。外部接口不用改环境变量，登录管理页添加。

## 使用前要知道

- 显卡开着就一直扣计算单元。默认每天最多 50 单元、单次最长 6 小时，在环境变量里改。用完记得在管理页点「关闭显卡」，再用 `check` 核对。
- A100 经常没有空位，可能要等很久。
- 每次新开显卡都要重新安装并下载约 60 GB 模型，要等几分钟。
- 正常重启网站会关掉正在用的显卡。
- Colab 对用途有限制，见 https://research.google.com/colaboratory/faq.html 。
- MiniMax H3 的许可证有地区和用途限制，使用前先看 https://huggingface.co/MiniMaxAI/MiniMax-H3/raw/main/LICENSE 。

## 测试

```bash
pip install pytest httpx aiohttp
python -m pytest tests -q
```
