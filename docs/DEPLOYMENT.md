# Docker 与 Dockge 部署

## 1. 前置条件

- Linux `amd64` NAS，Docker Engine 和 Docker Compose v2；Dockge 是可选管理界面。当前固定二进制和 wheel 未验证 ARM64，不能只改 `platform` 就视为支持。
- NAS 上有 Python 3.10+（准备构建材料，需支持 xz 解压）、Git、可用 HTTPS 网络。镜像构建需要访问上游发行包、PyPI 和 Ubuntu 软件源。
- 足够的下载空间：压缩包分卷和解压后的安装包可能同时存在，另留校验／暂存空间。建议先用较小的自有安装包验证全流程。
- PS5 已配置可运行的 PS5Upload Helper，NAS 到主机的 Helper 连接、主机到 NAS 的安装包回读连接均可达。PS5 不需要访问互联网。

本容器同时启动 PlayShelf Python 服务和原版 PS5Upload Engine。百度 CLI、7-Zip、Pillow、ZXing-C++ 都包含在构建结果中，不需要额外下载器、数据库或 PS5Upload 容器。具体版本与来源见 [第三方项目说明](../THIRD_PARTY_NOTICES.md)。

## 2. 获取源码与准备目录

```sh
git clone https://github.com/gengqq002/playshelf.git
cd playshelf
cp .env.example .env
mkdir -p data/state data/downloads data/bdpan
```

私有仓库先通过你的 GitHub 账号配置 Git 认证，不要把 GitHub Token 写进克隆 URL 或 Compose。编辑 `.env`，至少设置 NAS 和 PS5 的实际局域网地址。

| 变量 | 说明 | 默认值 |
|---|---|---|
| `NAS_IP` | NAS 的实际局域网 IPv4；绑定 Web／Engine 端口，也是 PS5 取包地址 | 必填 |
| `PS5_ADDR` | PS5 Helper 所在的主机局域网地址 | 必填 |
| `WEB_PORT` | 宿主 Web 端口 | `7080` |
| `ENGINE_PORT` | 宿主安装包服务端口；容器内 Engine 固定 `19113` | `19113` |
| `STATE_DIR` | SQLite、设置、访问密钥、封面与 Engine 身份目录 | `./data/state` |
| `DOWNLOAD_DIR` | 安装包、分卷、解压文件及引擎暂存目录 | `./data/downloads` |
| `BDPAN_DIR` | 百度 CLI 独立授权目录 | `./data/bdpan` |
| `TZ` | 容器时区 | `Asia/Shanghai` |
| `IMAGE_TAG` | 本机构建的镜像标签 | `local` |

Compose 使用宿主目录绑定，目录缺失时不会自动创建；自定义路径必须先创建并赋予容器可用的读写权限。默认镜像以 root 运行，没有适配 `PUID`／`PGID` 环境变量；不要照搬其他镜像的权限参数。授权和状态目录应由 NAS 管理员专用，避免共享给普通 SMB 用户。

`.env` 和数据目录不进入 Git。克隆到不同路径后，相对目录以 Compose 项目目录为基准。

`PS5_ADDR` 只用于初始化新状态目录的主机地址。已有部署更换主机地址时，需在商店设置中修改；执行下方配对命令前，也应让 `.env` 的地址与实际目标一致。

## 3. 准备构建材料并启动

```sh
python3 scripts/prepare_build.py
python3 scripts/prepare_build.py --verify-only
docker compose config --quiet
docker compose build store
docker compose up -d store
docker compose ps
docker compose logs --tail 100 store
```

准备脚本下载固定版本并核对 SHA-256，产物在已忽略的 `build/` 中。构建用 CA 集合默认从 Python 可用的系统信任根导出；需要自定义可信 CA 时使用 `--ca-bundle <证书文件>`，不要关闭 TLS 校验。脚本也可在 Windows 上准备这些 Linux 构建材料，随后把完整源码与 `build/` 复制到 NAS。仓库不包含游戏包、上游大二进制或百度授权文件。

目前没有发布 PlayShelf 镜像，必须先构建。固定二进制校验值不代表整个镜像逐字节可重复：Ubuntu 软件包会随安全更新变化。启动后的 `/api/health` 是商店进程存活检查，不等于百度授权有效或 PS5 已连接。

### 端口与网络

| 方向 | 用途 |
|---|---|
| 浏览器 → `NAS_IP:WEB_PORT` | PlayShelf Web UI 和鉴权 API |
| PS5 → `NAS_IP:ENGINE_PORT` | PS5Upload 提供安装包内容 |
| 容器商店 → `127.0.0.1:19113` | 同容器 Engine 管理 API |
| NAS → PS5 Helper | 主机状态、传输及管理；当前上游 AVA1 Helper 默认 TCP `9120` |

`NAS_IP` 必须是 PS5 可到达的宿主地址，不能填容器桥接地址或 `127.0.0.1`。更换外部 Engine 端口时，Compose 会同时设置包服务对外端口。保留 Engine 管理 API 的原有 loopback 限制；无需设置 `PS5UPLOAD_ALLOW_IP=*` 或公开管理接口。相关网络与访问限制见 [PS5Upload Engine 文档](https://github.com/phantomptr/ps5upload/blob/v12.6.30/engine/README.md) 和 [API 文档](https://github.com/phantomptr/ps5upload/blob/v12.6.30/API.md)。

## 4. 首次进入商店

```sh
docker compose exec store cat /state/admin-token
```

在浏览器打开 `http://<NAS_IP>:<WEB_PORT>`，输入上述密钥。密钥首次启动生成，保存在状态目录中的 `admin-token`，权限为 `600`；不要把它贴到 Issue、公开日志或截图中。静态页面可以打开不代表已经取得 API 访问权限。

商店设置允许调整新任务的下载相对子目录及保留时间，不能把 `smb://` 或 `nfs://` 地址直接当作容器本地路径。下载根目录由 Compose 挂载决定。

## 5. 百度网盘授权

先使用独立的 `BDPAN_DIR`。如迁移已有部署，只在确认旧服务停用后复用原授权目录；不要读取、修改或复制其 Token 到文档。可以在“网盘管理”点击百度授权，确认官方须知后打开授权链接，完成登录后返回商店等待检测；以下官方脚本保留为手动操作方式。

在源码目录取得固定版本的官方登录脚本并复制到运行容器：

```sh
git clone --depth 1 --branch baidu-drive/v1.7.8 \
  https://github.com/baidu-netdisk/bdpan-storage.git build/bdpan-storage
docker compose cp build/bdpan-storage/skills/baidu-drive store:/tmp/baidu-drive
docker compose exec store bash /tmp/baidu-drive/scripts/login.sh
```

若返回 `confirmation_required`，先阅读返回的授权说明；你确认在自己的可信 NAS 上授权后，再执行：

```sh
docker compose exec store bash /tmp/baidu-drive/scripts/login.sh --confirmed
```

使用返回的完整授权链接，在自己的浏览器完成百度登录。网页成功后再次运行不带 `--confirmed` 的脚本，领取并保存凭据：

```sh
docker compose exec store bash /tmp/baidu-drive/scripts/login.sh
docker compose exec store bdpan whoami --json --no-check-update \
  --auth-flow cli --skill-name baidu-drive --skill-version 1.7.8
```

以 `authenticated` 和 `has_valid_token` 同为 `true` 为准；`whoami` 本身不领取待授权凭据。网络异常时保留配置，稍后重试，不自动注销。`/tmp` 中脚本随容器重建消失，需要重新授权时再次复制即可；授权状态保存在持久化的 `/bdpan-config`。

授权完成后可进入商店侧栏“网盘管理”，查看当前账号并点击“立即检测”。页面分别显示访问令牌状态和服务端访问结果；令牌到期时间不是会员到期时间，NAS 专属会员也不能仅由普通 SVIP 字段确认。

完整行为以 [百度官方认证指南](https://github.com/baidu-netdisk/bdpan-storage/blob/baidu-drive/v1.7.8/skills/baidu-drive/reference/authentication.md) 为准。商店使用官方 CLI 的下载能力，不承诺会员速度与百度桌面客户端相同。

## 6. PS5 Helper 与首次配对

本仓库不安装或修改 PS5 的系统启动配置。先按 [PS5Upload 项目说明](https://github.com/phantomptr/ps5upload/tree/v12.6.30) 在主机启动兼容 Helper，再检查商店中的 PS5 是否“已就绪”。

新 NAS Engine 使用独立身份；已有主机可能直接接受连接，也可能需要授权／配对。以下调用限定在容器内 loopback，不开放额外远程管理入口。先开始配对：

```sh
docker compose exec -T store python3 - <<'PY'
import json, os, urllib.request
data = json.dumps({'addr': os.environ['PS5_ADDR']}).encode()
req = urllib.request.Request('http://127.0.0.1:19113/api/ava1/pairing/start',
    data=data, headers={'Content-Type': 'application/json'})
with urllib.request.urlopen(req, timeout=30) as response:
    print(response.read().decode())
PY
```

- `accepted`：已经接受，无需确认码。
- `code`：查看 PS5 屏幕显示的六位数字，执行下方命令输入。
- `closed`／`blocked`：先通过已有受信任的 PS5Upload 客户端允许新设备配对，再重试；不要清除主机现有身份。

```sh
docker compose exec store python3 -c 'import json,os,urllib.request; code=input("PS5 six-digit code: ").strip(); assert len(code)==6 and code.isascii() and code.isdigit(); req=urllib.request.Request("http://127.0.0.1:19113/api/ava1/pairing/confirm",data=json.dumps({"addr":os.environ["PS5_ADDR"],"code":code}).encode(),headers={"Content-Type":"application/json"}); print(urllib.request.urlopen(req,timeout=30).read().decode())'
```

上述端点与状态来自 [PS5Upload v12.6.30 的配对实现](https://github.com/phantomptr/ps5upload/blob/v12.6.30/engine/crates/ps5upload-engine/src/ava1_api.rs)。只有主机已就绪后再提交安装。

如果迁移已有 Engine 身份，应在停止旧端和 NAS 容器后，将原 Engine 数据目录的 `ava/` 安全迁入状态卷的 `ps5upload/ava/`，保留权限和备份。不要同时运行使用同一身份的两个 Engine。新部署优先独立配对，不需要 Windows 客户端长期在线。

## 7. 本地、SMB 和 NFS 存储

`STATE_DIR` 建议放 NAS 本地可靠文件系统，以保存 SQLite 和身份。`DOWNLOAD_DIR` 可以使用本地目录，也可以是宿主机已挂载的 SMB／NFS 路径。

1. 在 NAS 系统中先建立 SMB／NFS 挂载，并配置开机重新挂载及服务启动顺序。
2. 确认挂载成功、容量正确，创建独立的 PlayShelf 下载目录并测试读写、重命名和删除。
3. 将 `.env` 的 `DOWNLOAD_DIR` 设为这个**宿主绝对目录**，再启动容器。

容器不会自己执行 SMB／NFS 登录或挂载，不需要 `privileged`、Docker socket 或挂载管理员密码。NAS 挂载凭据由宿主管理。SMB／NFS 对权限、inode 和锁的行为各异，先用小文件验证；存储身份检查不匹配时停止使用旧任务，不要直接删除存储标记绕过检查。

更换下载盘前停机、备份，保留目录结构、隐藏标记和原任务文件；Web 修改子目录只影响新任务，旧任务保留原位置。

## 8. 用 Dockge 管理

1. 在 Dockge 的 stacks 目录建立 `playshelf` 项目目录，把**整个源码仓库**放到该目录。只有粘贴 Compose YAML 不足以构建，还需要 Dockerfile、源码和 `build/` 材料。
2. 在该目录复制并编辑 `.env`、创建持久化目录，运行 `python3 scripts/prepare_build.py`。
3. 让 Dockge 扫描并加载该 stack，在界面构建并启动 `store`。Docker／Compose 版本须支持当前长格式 bind mount 配置。
4. 在 Dockge 查看日志和容器健康；百度授权和密钥读取可在 NAS 终端按以上命令执行。

不要另开一个 Dockge stack 复用相同状态／身份／下载目录。部署不要求改动现有 PS5 自动加载顺序。

## 9. 升级、备份与恢复

状态、下载和百度授权是三个持久化目录。完整迁移应保留三者、`.env`、隐藏标记以及文件权限；仅保留数据库无法恢复已删除的安装包。

升级前让正在提交的 PS5 安装完成，检查任务页后停止服务并备份目录。不要在另一个电脑同时启动同身份 Engine。

```sh
docker compose stop store
# 使用 NAS 备份工具备份 STATE_DIR、BDPAN_DIR、DOWNLOAD_DIR 和 .env。
git pull --ff-only
python3 scripts/prepare_build.py
docker compose build store
docker compose up -d store
docker compose ps
```

重启后，符合条件的百度自动重试任务可恢复；其他中断任务会保留记录，检查后在任务页重试。已经提交安装但结果不明确时使用“重新核验”，不要重复创建安装任务。回退需保留原镜像，并核对状态格式兼容性，必要时同时恢复与旧镜像配套的备份。

### 常见检查

| 现象 | 检查方向 |
|---|---|
| Compose 报目录不存在 | 先创建 `.env` 所指定的宿主目录，远程共享先挂载 |
| Web 打不开 | `NAS_IP` 是否属于宿主、`WEB_PORT` 是否占用、NAS 防火墙、容器日志 |
| Web 可开但 401 | 使用当前状态目录生成的访问密钥 |
| PS5 未就绪 | Helper 是否启动、`PS5_ADDR`、局域网互通和配对 |
| 下载完成但取包失败 | PS5 能否访问 `NAS_IP:ENGINE_PORT`，不要填写 Docker 内部地址 |
| 下载和解压 100%，安装没开始 | 查看独立的文件校验进度，可能正在读取大安装包 |
| 百度授权未就绪 | 使用官方脚本完成凭据领取，再检查 `whoami`；不要公开配置文件 |
| 重启后显示中断 | 核对已有下载和安装结果，再按任务页允许的动作恢复 |

完整处理规则见 [使用说明](USAGE.md)。
