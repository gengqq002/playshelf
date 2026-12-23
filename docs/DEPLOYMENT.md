# Docker 与 Dockge 部署

**用 Dockge 新装**时，读完前置条件即可跳到[第 8 节](#8-使用-dockge)。第 2、3 节介绍需要 `.env` 的命令行方式，两种方式任选一种。

## 1. 前置条件

- Linux `amd64` NAS、Docker Engine 和 Docker Compose v2；Dockge 可选。ARM64 尚未适配。
- NAS 可访问 Docker Hub、使用的资源站和网盘。PS5 只需在局域网中与 NAS 双向互通。
- 安装到 PS5 时，主机需运行兼容的 PS5Upload Helper。只下载到 NAS 时可稍后再连接主机。
- 足够的磁盘空间：分卷和解压后的 PKG／FPKG 会同时占用空间。

公共镜像包含 PlayShelf、原版 PS5Upload Engine、百度 CLI、fnOS CLI、7-Zip、Pillow 和 ZXing-C++。无需额外数据库或 PS5Upload 容器。飞牛下载方式需要另一台运行官方百度应用的飞牛设备，相关系统和应用不包含在镜像内。

## 2. 取得部署文件

[Docker Hub](https://hub.docker.com/r/gengqq002/playshelf) 提供版本标签 `docker.io/gengqq002/playshelf:0.3.0` 和滚动标签 `docker.io/gengqq002/playshelf:latest`。以下示例固定 0.3.0，适用于常规 rootful Docker。请在 NAS 的 root 终端执行，所有命令均从同一个项目目录继续。

在存放项目的目录下创建新的 `playshelf` 文件夹。使用 Dockge 时，先进入它实际配置的 stacks 根目录。

```sh
mkdir playshelf && cd playshelf
```

任选一种方式获取 Compose 文件和环境变量模板。

**从镜像提取**

```sh
docker pull docker.io/gengqq002/playshelf:0.3.0
docker run --rm --entrypoint cat docker.io/gengqq002/playshelf:0.3.0 \
  /opt/playshelf-deploy/deploy.tar.gz | tar -xz
```

**从 GitHub Release 下载**

从 [v0.3.0 发布页](https://github.com/gengqq002/playshelf/releases/tag/v0.3.0) 取得 `deploy.tar.gz`，放进刚才创建的目录并运行 `tar -xzf deploy.tar.gz`。也可直接执行以下命令。

```sh
curl -fL -o deploy.tar.gz https://github.com/gengqq002/playshelf/releases/download/v0.3.0/deploy.tar.gz
tar -xzf deploy.tar.gz
```

两个入口提供相同的部署包，包含 `compose.yaml`、`.env.example` 和文档。启动时 Docker 会从 Docker Hub 拉取缺少的镜像。

**已有 Git 源码时**，将仓库中的 `compose.release.yaml` 复制到上述空目录并改名为 `compose.yaml`，同时复制 `.env.example`。在下一步显式设置 `IMAGE_TAG=0.3.0`。仓库根目录的 `compose.yaml` 含有 `build:`，供第 10 节本地构建使用。

## 3. 配置目录并启动

首次安装运行 `cp .env.example .env`，再编辑 `.env`。把 `NAS_IP` 改成 NAS 实际局域网地址，确认 `IMAGE_TAG=0.3.0` 和三个宿主目录。保留默认目录时，首次安装只需填写 NAS 地址。

| 变量 | 用途 | 默认／要求 |
|---|---|---|
| `NAS_IP` | NAS 的实际局域网 IPv4，绑定端口并告知 PS5 取包地址 | 必填，替换示例值 |
| `PS5_ADDR` | 可选的首次初始化主机地址 | 建议留空，通过 Web 设置 |
| `WEB_PORT` | 浏览器访问端口 | `7080` |
| `ENGINE_PORT` | PS5 访问 NAS 安装包的端口 | `19113` |
| `STATE_DIR` | 数据库、访问密钥、设置、封面和 Engine 身份 | `./data/state` |
| `DOWNLOAD_DIR` | 分卷、安装包、解压结果及暂存目录 | `./data/downloads` |
| `BDPAN_DIR` | 该安装者自己的百度 CLI 授权目录 | `./data/bdpan` |
| `IMAGE_TAG` | 公共镜像版本标签 | 推荐 `0.3.0`，可选 `latest` |
| `TZ` | 容器时区 | `Asia/Shanghai` |

**先创建宿主目录**。默认容器以 root 运行，暂不支持 `PUID`／`PGID`。`BDPAN_DIR` 必须由容器运行用户独占，目录权限为 `0700`。以下命令在空项目中以 root 创建目录。自定义路径时换成实际路径，下载目录须允许写入、重命名和删除。

```sh
mkdir -p data/state data/downloads data/bdpan
chmod 700 data/state data/bdpan
```

如果这些专用目录先前由普通用户创建，常规 rootful Docker 下请核对属主。仅对本次新建的两个本地私有目录执行 `chown root:root data/state data/bdpan`，再设置上述权限。使用用户命名空间时，按容器实际映射的 UID 配置。远程共享仅用于下载目录，见第 7 节。

接下来用 Compose 启动。使用 Dockge 时改由第 8 节启动同一个项目。

```sh
docker compose config --quiet
docker compose up -d store
docker compose ps
```

等待 `docker compose ps` 中的 `store` 显示 `healthy`。若未启动，执行 `docker compose logs --tail 80 store` 检查目录、端口和权限。`/api/health` 用于检查 Web 进程，主机和网盘分别在页面中检测。

### 端口与网络

| 方向 | 用途 |
|---|---|
| 浏览器 → `NAS_IP:WEB_PORT` | Web UI 与鉴权 API |
| PS5 → `NAS_IP:ENGINE_PORT` | 回读 NAS 上的安装包 |
| NAS → PS5 TCP `9120` | 当前 PS5Upload AVA1 Helper 的连接 |
| NAS → PS5 TCP `9021` | 载入 Helper 时使用的 ELF 加载器入口 |
| 商店 → 容器内 `127.0.0.1:19113` | Engine 管理 API |

`NAS_IP` 必须属于宿主且能被 PS5 访问，不能是容器桥接地址或回环地址。保留 Engine 管理 API 的 loopback 限制，无需通配允许地址。按 [PS5Upload 文档](https://github.com/phantomptr/ps5upload/blob/v12.6.30/engine/README.md) 检查网络；端口可达不等于可安装。

## 4. 首次登录商店

```sh
docker compose exec store cat /state/admin-token
```

打开 `http://<NAS_IP>:<WEB_PORT>`，输入这台 NAS 首次启动时生成的访问密钥。不同安装者使用自己的状态目录，密钥独立生成；不要复制开发者的数据库、授权文件或主机身份。密钥文件权限为 `600`，不要贴到公开日志或截图中。

需要安装到主机时，先连接 PS5，再授权网盘。只下载到 NAS 可直接进入第 6 节。

## 5. PS5 Helper 与 Web 配对

1. 按 [PS5Upload 固定版本说明](https://github.com/phantomptr/ps5upload/tree/v12.6.30) 在 PS5 加载兼容 Helper，已有自动加载配置可继续使用。
2. 打开“主机游戏 → 连接 PS5”，输入主机实际局域网 IP，点击“检测连接”。
3. Helper 响应后点击“发起配对”。已有配对可直接复用。若 PS5 显示六位码，在向导输入完整六位数字并点击“确认配对码”。
4. 再次检测连接，待主机就绪后点击“保存并使用此主机”。回到“主机游戏”核对设备状态和存储容量。

若主机未开放配对或拒绝新设备，通过主机端或已有受信任的 PS5Upload 客户端允许连接，再重试。不要删除现有身份解决配对失败。向导不重置身份或更改自动加载顺序。

Engine 身份保存在 `/state/ps5upload`。只在迁移自己的部署时备份并迁移；不要复制给其他安装者，也不要同时运行两个使用相同身份的 Engine。日常使用无需 Windows 安装端常驻。

## 6. 百度网盘授权

1. 打开“网盘管理”，点击“授权百度账号”。阅读并确认提示，点击“生成授权链接”。
2. 打开链接，用自己的账号在百度网页完成授权。返回商店点击“已在百度完成授权，检查一次”。百度 CLI 无需输入授权码。
3. 核对账号与服务端访问状态，选择“百度 CLI · NAS 下载”作为默认方式。凭据保存在独立的 `/bdpan-config` 挂载目录。
4. 进入“游戏资源库”，通过“添加资源”加入自己的百度分享，或从“我的网盘 · PS5”选择已有文件。用一个小文件测试“仅下载”，确认任务进度和 NAS 存储。需要安装时，选择对应的 PKG／FPKG 并在“下载任务”核对主机结果。[使用说明](USAGE.md)

已有授权可直接检测。授权到期时间、服务端访问状态和会员类型分开显示；网络失败不等于授权失效，普通 VIP／SVIP 也不能证明 NAS 专属权益可用。官方行为见 [百度认证指南](https://github.com/baidu-netdisk/bdpan-storage/blob/baidu-drive/v1.7.8/skills/baidu-drive/reference/authentication.md)。

使用飞牛时，填写地址和目录，通过一次性授权码完成飞牛 OAuth，绑定其百度应用内的账号，核验共享目录，再选为默认通道。浏览外部分享仍需授权百度 CLI，飞牛可用不同账号下载。默认通道只影响新任务。[飞牛接入指南](FNOS.md)

当前可用方式是百度 CLI 和飞牛百度应用；夸克、115 及 Windows 客户端保持待接入。会员权益与速度取决于实际通道和服务端，不承诺与桌面客户端一致。

### 手动授权备用方式

Web 授权不可用时，可在有 Git 的管理终端获取固定版本官方脚本：

```sh
git clone --depth 1 --branch baidu-drive/v1.7.8 \
  https://github.com/baidu-netdisk/bdpan-storage.git bdpan-storage
docker compose cp bdpan-storage/skills/baidu-drive store:/tmp/baidu-drive
docker compose exec store bash /tmp/baidu-drive/scripts/login.sh
```

若脚本要求确认，阅读提示后由安装者决定是否执行 `login.sh --confirmed`。浏览器授权成功后再次运行不带 `--confirmed` 的脚本领取凭据；单独运行 `whoami` 不会领取待授权凭据。不要在下载任务进行期间替换账号。

## 7. 本地、SMB 和 NFS 存储

`STATE_DIR` 和 `BDPAN_DIR` 建议用 NAS 本地可靠文件系统。`DOWNLOAD_DIR` 可用本地目录或宿主已挂载的 SMB／NFS 路径。

先在 NAS 建立远程挂载和开机挂载顺序，确认容量及文件操作正常，再创建专用下载目录，把宿主绝对路径写入 `.env`。不要直接填写 `smb://` 或 `nfs://` URL。

容器不执行远程登录与挂载，无需 `privileged`、Docker socket 或共享管理员密码。存储标记检查失败时修复挂载，不要删除标记绕过校验。更换下载盘前停机备份，保留目录结构、任务文件和隐藏标记；Web 下载子目录变更只影响新任务。

## 8. 使用 Dockge

### 新建项目

1. 在 Dockge 新建项目 `playshelf`，清空示例内容，将 [compose.dockge.yaml](https://github.com/gengqq002/playshelf/blob/main/compose.dockge.yaml) 全文粘贴到 Compose 编辑器。[纯文本链接](https://raw.githubusercontent.com/gengqq002/playshelf/main/compose.dockge.yaml)
2. 按下表修改文件开头 `x-settings` 中的值，保留 `&` 和 `*` 引用。无需另填环境变量。确认下载磁盘能同时容纳分卷和解压后的安装包，再点击“部署”。
3. 等 `store` 运行后，在该容器的终端执行 `cat /state/admin-token`。浏览器访问 `http://<NAS地址>:<web-port>`，输入密钥。按第 5、6 节配对 PS5、授权自己的百度网盘。只下载到 NAS 可跳过主机配对。
4. 在“资源站”检查预置站点及自动同步设置，按需停用。使用飞牛下载另见[共享目录与授权说明](FNOS.md)。

| 参数 | 是否必改 | 填写说明 |
|---|---|---|
| `nas-ip` | **必改** | 把 `192.168.1.10` 换成 NAS 自己的局域网 IPv4。两个端口及 PS5 取包地址会同步使用这个值。 |
| `web-port` | 可选 | 浏览器端口，默认 `7080`。修改后用新端口打开网页。 |
| `engine-port` | 可选 | PS5 取包端口，默认 `19113`。与网页端口不同，保留容器内的端口原值。 |
| `downloads` | 可选 | 默认 `./data/downloads`，相对于 Dockge 的项目目录。可改为宿主机上的专用绝对路径，例如 `/mnt/storage/playshelf/downloads`。 |

默认配置会自动创建本地目录。首次使用 SMB／NFS 时先按第 7 节挂载，确认可写，并将 `create_host_path` 改为 `false`，防止路径不存在时自动创建本地目录。只对可信局域网开放这两个端口。

项目下的 `./data/state` 保存数据库、密钥、主机身份与飞牛授权，`./data/bdpan` 保存百度 CLI 授权。启动时容器会将这两个专用目录的权限设为 `0700`，请保留默认路径，不要映射到已有公共目录。升级前备份项目配置与数据，保留原挂载路径。分享安装方法时只发公开模板。

### 接管已有项目

如果已按第 2、3 节准备好 `compose.yaml`、`.env` 和目录，在 Dockge 重新扫描 stacks，打开原项目并启动 `store`。保留原配置和数据，避免启动第二个实例共用同一数据库。

## 9. 升级、备份与恢复

等下载、传输及安装任务结束后停止服务，备份 `STATE_DIR`、`BDPAN_DIR`、`DOWNLOAD_DIR`、`compose.yaml` 和 `.env`。从 0.2.0 升级时，确认 Compose 的 `image` 已指向 `docker.io/gengqq002/playshelf:${IMAGE_TAG:-0.3.0}`，并将 `.env` 中的 `IMAGE_TAG` 改为 `0.3.0`。保留原有挂载目录与端口。

```sh
docker compose stop store
# 完成备份，再更新镜像地址与版本。
docker compose pull store
docker compose up -d store
docker compose ps
```

有部署格式变更时，先把新镜像部署包解压到临时空目录，比较说明和 Compose，再保留个人配置进行合并；不要覆盖生产 `.env`。

重启后自动重试仍使用原预算，其余中断任务保留记录供核对。安装提交后结果不明时使用“重新核验”，避免重复创建安装任务。回退前确认状态格式兼容，必要时恢复对应旧镜像的备份。

## 10. 从源码构建（可选）

源码可从[公开仓库](https://github.com/gengqq002/playshelf)取得。公共镜像也包含该版本审计后的本项目源码，可直接取出：

```sh
mkdir playshelf-source && cd playshelf-source
docker run --rm --entrypoint cat docker.io/gengqq002/playshelf:0.3.0 \
  /usr/local/share/playshelf/source.tar.gz | tar -xz
```

本地构建需要 Git、Python 3.10+（含 xz 支持），并可访问 Docker Hub、GitHub、Rust crates、官方发布源、PyPI 和 Ubuntu 软件源。取出的源码包没有 `.git`，先建立本地文件索引用于发布白名单检查，不需要 GitHub 登录或提交：

```sh
git init
git add .
python3 scripts/prepare_build.py
python3 scripts/prepare_build.py --verify-only
python3 scripts/make_release.py --version 0.3.0
cp .env.example .env
# 编辑 .env 并创建实际挂载目录。
mkdir -p data/state data/downloads data/bdpan
chmod 700 data/state data/bdpan
docker compose build store
docker compose up -d store
```

源码的 `compose.yaml` 用于本地构建，`compose.release.yaml` 用于公共镜像。`make_release.py` 生成 Dockerfile 所需的 `dist/source.tar.gz` 和 `dist/deploy.tar.gz`。上游固定下载逐文件校验 SHA-256。镜像 CA 来自 Ubuntu 官方包，不导出宿主信任根；`--ca-bundle` 如有使用，只作用于准备脚本的下载连接，不进入镜像。

源码包不含上游大二进制或运行数据。第三方来源见 [许可说明](../THIRD_PARTY_NOTICES.md)，发布流程见 [RELEASE.md](RELEASE.md)。Ubuntu 安全更新会改变包修订号，固定上游摘要不代表整张镜像逐字节可重复。

### 常见检查

| 现象 | 检查方向 |
|---|---|
| Compose 提示目录不存在 | 创建实际宿主目录；远程共享先挂载 |
| Web 无法打开 | NAS_IP、端口占用、防火墙、容器日志 |
| Web 显示 401 | 使用当前状态目录的访问密钥 |
| PS5 未就绪 | Helper、主机地址、配对状态及双向网络 |
| 百度授权目录权限错误 | 在容器内检查 `ls -ld /bdpan-config`，核对运行用户和 `0700` 权限 |
| 网盘检测失败 | 分别检查授权与服务连接，不直接注销 |
| 下载完成但等待安装 | 查看校验进度、具体阶段和主机状态 |
| 文件没有立即清理 | 核验结果、该任务保留策略、自动清理开关 |
