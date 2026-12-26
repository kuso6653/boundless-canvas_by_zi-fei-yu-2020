# 部署

网站是 FastAPI，前端不用打包。Python 在 3.12 上运行过。

```
浏览器 → Caddy → 网站 → 显卡（Colab 或已有的 ComfyUI）
                     ↘ 管理员共享的接口或用户自己的视频网关
```

图片、成片和排队记录都在网站这台机器上。

## 账号与登录

- 管理员和普通用户都用用户名与密码登录。初始管理员由 `config.json` 中带 `"admin": true` 的账号指定，`name` 是用户名，`password` 是密码。建议首次部署只配置管理员，其他账号在「管理 → 用户管理」中添加。
- 注册默认开放。若只允许管理员添加用户，请在对外开放站点前关闭「开放注册」。新注册用户默认没有显卡和共享接口权限，管理员可逐人授权。
- 「管理 → 怎么出片 → 允许用户自配接口」默认关闭。开启后，普通用户可使用自己的地址和密钥。关闭后，已有配置保留，普通用户仅可使用已授权的站内资源。该开关和显卡开关保存在数据卷的 `site.json`。
- 数据卷中的 `friends.json` 保存注册开关、普通账号的加盐密码摘要、权限和已注销的用户名。网页不会改写挂载的 `config.json`。请妥善保护含有管理员密码的配置文件，并和完整数据卷一起备份。

## Docker Compose

以下命令在仓库根目录执行。镜像里已经装了 Colab 用的依赖。只用外部接口或模拟时，把 `.env` 里的 `H3_BACKEND` 留成 `mock` 即可。已有配置的实例直接从第 2 步开始。

1. 准备配置文件和环境变量。复制后请将 `config.json` 中的 `password` 改为 8 到 128 位的管理员密码。

   ```bash
   cp deploy/gateway_config.example.json config.json
   cp deploy/compose.env.example .env
   ```

   用浏览器直接打开 `http://` 时，`.env` 里要保留 `H3_INSECURE_COOKIE=1`。放到 HTTPS 域名后面以后，删掉这一项。

2. 启动。镜像在代码推到 `main` 时自动发布到 GitHub，版本从 `v0.0.1` 起每次加一位，`latest` 指向最新一版。服务器直接拉，不用自己构建：

   ```bash
   docker compose pull
   docker compose up -d
   ```

   打开 http://127.0.0.1:18117 。数据在名为 `h3data` 的卷里，共享接口保存在 `channels.json`。个人接口和默认选择加密保存在 `personal-channels.json`，自动生成的加密密钥在 `personal.key`。迁移时请完整保留数据卷，限制访问权限，能读取这两个文件的人可以解密配置。重置用户密码后，用户需要重新设置个人接口和默认选择。要固定某一版时，把 `docker-compose.yml` 里的 `latest` 改成 `0.0.2` 这种号。

3. 要用 Colab 时，把 `.env` 的 `H3_BACKEND` 改成 `colab`，再进容器做一次授权（只要一次）：

   ```bash
   docker compose exec h3-video python src/colab_backend.py login
   ```

   `check` 看余额，`stop` 关掉网站开的显卡。授权文件在数据卷的 `colab-token.json`。

4. 前面有自己的域名时，用宿主机上的 Caddy 反代 `127.0.0.1:18117`，示例见 `Caddyfile.example`。

代码推到 `main` 后，等 GitHub 上的「发布镜像」跑完，再到服务器执行 `docker compose pull && docker compose up -d`。只改 `config.json` 不用拉镜像，大约 1 秒内生效。本机没有那份镜像时，`docker compose up -d --build` 仍会在本地构建。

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

2. 准备配置文件。复制后请将 `/etc/h3-video/config.json` 中的 `password` 改为 8 到 128 位的管理员密码。

   ```bash
   sudo cp deploy/gateway_config.example.json /etc/h3-video/config.json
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

已经有自己的显卡和 ComfyUI 时，设 `H3_BACKEND=comfy`、`H3_COMFY_HOST`、`H3_COMFY_DIR`，可以不用 Colab。共享接口在管理页添加。开放自配后，普通用户可在「我的配置」添加个人接口，仅支持公网 HTTPS 视频网关。生成、验证和下载都要求网关地址能直连，不使用系统代理。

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
