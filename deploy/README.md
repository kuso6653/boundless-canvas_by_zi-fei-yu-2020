# 无界画布部署指南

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

## 从旧版升级

从 `h3-video` 的 Docker Compose 部署升级到无界画布时，请先确认没有运行中的生成或导出任务。**不要执行 `docker compose down -v`**。保留旧目录和镜像，使用独立的新目录，方便回退。

1. 在旧项目目录查看原卷名。记下挂载到 `/var/lib/h3-video` 的那一行。若使用宿主机目录挂载，请在新配置中保留原来的绝对路径。

   ```bash
   docker inspect --format '{{range .Mounts}}{{println .Destination .Name .Source}}{{end}}' "$(docker compose ps -q h3-video)"
   ```

2. 在旁边克隆新仓库，将原来的 `.env`、`config.json` 复制到新目录，保留文件权限。仅在新目录的 `.env` 中更新容器路径，保留其余配置。若有反向代理，把覆盖文件中的服务名改为 `boundless-canvas`，保留原端口绑定。

   ```dotenv
   H3_CONFIG=/etc/boundless-canvas/config.json
   H3_DATA=/var/lib/boundless-canvas
   H3_COLAB_TOKEN=/var/lib/boundless-canvas/colab-token.json
   ```

3. 在新目录运行以下命令。默认目录名下的新卷是 `boundless-canvas_data`。如果设置了 Compose 项目名，请通过 `docker compose config --volumes` 和 `docker volume ls` 核对实际卷名。

   ```bash
   docker compose config --quiet
   docker compose pull
   docker compose create --no-build
   ```

4. 在旧目录执行 `docker compose stop h3-video`，备份整个旧卷和配置文件。下例适用于 Linux 本机 Docker 命名卷，将卷名替换为第一步确认的实际名称。先确认新卷为空，再从只读旧卷复制，最后逐文件比对。任何一步报错都应先停止升级。

   ```bash
   set -e
   old=h3-video_h3data
   new=boundless-canvas_data
   docker volume inspect "$old" "$new" >/dev/null
   docker run --rm --network none \
     --mount "type=volume,src=$old,dst=/old,readonly" \
     --mount "type=volume,src=$new,dst=/new" \
     ghcr.io/zi-fei-yu-2020/boundless-canvas:0.1.0 \
     sh -ec 'test -f /old/secret.key && test -z "$(ls -A /new)" || exit 1
             cp -a /old/. /new/
             diff -qr /old /new'
   ```

5. 在新目录运行 `docker compose up -d --no-build --wait`。检查 `/health`，登录核对作品、画布和接口。为便于回退，保留已停止的旧服务和旧卷。若要回退，先停止新服务并备份新卷，再回旧目录执行 `docker compose start h3-video`。切换后写入新卷的数据不会自动同步到旧卷。

已有 systemd 部署可沿用原来的用户、目录和服务名。环境变量仍使用 `H3_*` 前缀。

## Docker Compose

以下命令在仓库根目录执行。镜像里已经装了 Colab 用的依赖。只用外部接口或模拟时，把 `.env` 里的 `H3_BACKEND` 留成 `mock` 即可。已有配置的实例直接从第 2 步开始。

1. 准备配置文件和环境变量。复制后请将 `config.json` 中的 `password` 改为 8 到 128 位的管理员密码。

   ```bash
   cp deploy/gateway_config.example.json config.json
   cp deploy/compose.env.example .env
   ```

   用浏览器直接打开 `http://` 时，`.env` 里要保留 `H3_INSECURE_COOKIE=1`。放到 HTTPS 域名后面以后，删掉这一项。

2. 启动。镜像在代码推到 `main` 时自动发布到 GitHub，镜像名为 `ghcr.io/zi-fei-yu-2020/boundless-canvas`，从 `v0.1.0` 起自动递增补丁版本，`latest` 指向最新一版。服务器直接拉，不用自己构建：

   ```bash
   docker compose pull
   docker compose up -d --no-build
   ```

   打开 http://127.0.0.1:18117 。默认项目的数据在 `boundless-canvas_data` 卷里，共享接口保存在 `channels.json`。个人接口和默认选择加密保存在 `personal-channels.json`，自动生成的加密密钥在 `personal.key`。迁移时请完整保留数据卷，限制访问权限，能读取这两个文件的人可以解密配置。重置用户密码后，用户需要重新设置个人接口和默认选择。要固定某一版时，在 `.env` 中加入 `CANVAS_VERSION=0.1.0`，版本号不带 `v`。

3. 要用 Colab 时，把 `.env` 的 `H3_BACKEND` 改成 `colab`，再进容器做一次授权（只要一次）：

   ```bash
   docker compose exec boundless-canvas python src/colab_backend.py login
   ```

   `check` 看余额，`stop` 关掉网站开的显卡。授权文件在数据卷的 `colab-token.json`。

4. 前面有自己的域名时，用宿主机上的 Caddy 反代 `127.0.0.1:18117`，示例见 `Caddyfile.example`。

代码推到 `main` 后，等 GitHub 上的「发布镜像」跑完，再到服务器执行 `docker compose pull && docker compose up -d --no-build`。只改 `config.json` 不用拉镜像，大约 1 秒内生效。本机没有那份镜像时，`docker compose up -d --build` 仍会在本地构建。

## 装到 Ubuntu 上

下面的命令在仓库根目录执行。路径可以自己改。

1. 建用户和目录，把 `src/` 里的内容放到 `/opt/boundless-canvas/app`：

   ```bash
   sudo useradd --system --home-dir /var/lib/boundless-canvas --shell /usr/sbin/nologin canvas
   sudo mkdir -p /opt/boundless-canvas /etc/boundless-canvas
   sudo cp -r src /opt/boundless-canvas/app
   sudo install -d -o canvas -g canvas -m 700 /var/lib/boundless-canvas /var/lib/boundless-canvas/site
   sudo python3 -m venv /opt/boundless-canvas/venv
   sudo /opt/boundless-canvas/venv/bin/pip install -r requirements.txt -r requirements-colab.txt
   ```

2. 准备配置文件。复制后请将 `/etc/boundless-canvas/config.json` 中的 `password` 改为 8 到 128 位的管理员密码。

   ```bash
   sudo cp deploy/gateway_config.example.json /etc/boundless-canvas/config.json
   sudo cp deploy/boundless-canvas.env.example /etc/boundless-canvas/boundless-canvas.env
   sudo chown root:canvas /etc/boundless-canvas/*
   sudo chmod 640 /etc/boundless-canvas/*
   ```

3. 授权自己的 Google 账号，账号里要有 Colab 计算单元：

   ```bash
   sudo -u canvas env H3_DATA=/var/lib/boundless-canvas/site H3_COLAB_TOKEN=/var/lib/boundless-canvas/colab-token.json /opt/boundless-canvas/venv/bin/python /opt/boundless-canvas/app/colab_backend.py login
   ```

   把 `login` 换成 `check` 可以看余额和正在运行的显卡，换成 `stop` 可以关掉网站开的显卡。

4. 把 `deploy/boundless-canvas.service.example` 放到 `/etc/systemd/system/boundless-canvas.service`，然后：

   ```bash
   sudo systemctl daemon-reload
   sudo systemctl enable --now boundless-canvas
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
