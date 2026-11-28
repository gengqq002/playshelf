# Docker 与 Dockge 部署

## 1. 前置条件

- Linux `amd64` NAS、Docker Engine 和 Docker Compose v2；Dockge 可选。ARM64 尚未适配。
- NAS 可访问 GHCR、资源站和所用网盘。PS5 可禁止访问外网，但需要与 NAS 在局域网内互通。
- PS5 已能加载兼容的 PS5Upload Helper。商店不会安装漏洞环境或修改主机自动启动配置。
- 足够的磁盘空间：分卷和解压后的 PKG／FPKG 会同时占用空间。

公共镜像包含 PlayShelf、原版 PS5Upload Engine、百度 CLI、fnOS CLI、7-Zip、Pillow 和 ZXing-C++。无需额外数据库或 PS5Upload 容器。飞牛下载方式需要另一台运行官方百度应用的飞牛设备，相关系统和应用不包含在镜像内。

## 2. 取得部署文件

v0.1.3 镜像为 `ghcr.io/gengqq002/playshelf:0.1.3`。源码仓库与镜像均公开，普通安装无需登录 GitHub，也不需要 Git、Python 或本地构建。

在 NAS 上的新空目录执行：

```sh
mkdir playshelf && cd playshelf
docker pull ghcr.io/gengqq002/playshelf:0.1.3
docker run --rm --entrypoint cat ghcr.io/gengqq002/playshelf:0.1.3 \
  /opt/playshelf-deploy/deploy.tar.gz | tar -xz
cp .env.example .env
```

部署包包含 `compose.yaml`、`.env.example` 和说明文档。该 Compose 直接拉取公共镜像，没有 `build:`；不要与源码目录中用于本地构建的 `compose.yaml` 混淆。示例命令适用于 NAS 的 Linux shell。

## 3. 配置目录并启动

编辑 `.env`，填写本机 NAS 地址和持久化目录。保持 `IMAGE_TAG=0.1.3` 可固定本次版本。

| 变量 | 用途 | 默认／要求 |
|---|---|---|
| `NAS_IP` | NAS 的实际局域网 IPv4，绑定端口并告知 PS5 取包地址 | 必填，替换示例值 |
| `PS5_ADDR` | 可选的首次初始化主机地址 | 建议留空，通过 Web 设置 |
| `WEB_PORT` | 浏览器访问端口 | `7080` |
| `ENGINE_PORT` | PS5 访问 NAS 安装包的端口 | `19113` |
| `STATE_DIR` | 数据库、访问密钥、设置、封面和 Engine 身份 | `./data/state` |
| `DOWNLOAD_DIR` | 分卷、安装包、解压结果及暂存目录 | `./data/downloads` |
| `BDPAN_DIR` | 该安装者自己的百度 CLI 授权目录 | `./data/bdpan` |
| `IMAGE_TAG` | 公共镜像版本标签 | `0.1.3` |
| `TZ` | 容器时区 | `Asia/Shanghai` |

```sh
# 自定义路径时，改为创建 .env 中填写的实际目录。
mkdir -p data/state data/downloads data/bdpan
chmod 700 data/state data/bdpan
docker compose config --quiet
docker compose up -d store
docker compose ps
```

Compose 不会代为创建缺失的宿主绑定目录。默认容器以 root 运行，当前不支持 `PUID`／`PGID`。状态与授权目录应保留在安装者自己的 NAS，不共享给其他使用者。下载目录需要读写、重命名和清理权限。

`/api/health` 仅代表商店进程存活；PS5 就绪和网盘授权分别以页面检测为准。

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

先通过“主机游戏 → 连接 PS5”完成第 6 节，再到“网盘管理”授权。商店设置中的默认保留时间只影响新任务；已有安装完成任务可在存储管理预览后确认应用新策略。新清理时间已到期的任务会在后续清理周期处理，确认前请核对预览。

## 5. 百度网盘授权

在“网盘管理”选择百度 CLI 授权，阅读并确认官方提示，打开官方链接，用自己的百度账号完成授权，再回商店点击“已在百度完成授权，检查一次”。百度 CLI 流程不需要输入一次性授权码。凭据由 CLI 保存在独立的 `/bdpan-config` 挂载目录，页面不返回 Token、Cookie 或凭据文件内容。

已有授权可直接检测。授权到期时间、服务端访问状态和会员类型分开显示；网络失败不等于授权失效，普通 VIP／SVIP 也不能证明 NAS 专属权益可用。官方行为见 [百度认证指南](https://github.com/baidu-netdisk/bdpan-storage/blob/baidu-drive/v1.7.8/skills/baidu-drive/reference/authentication.md)。

选择飞牛时，配置地址和目录，完成飞牛 OAuth，绑定其百度应用中已登录的账号，核验共享目录后再选择为默认通道。飞牛 OAuth 需要一次性授权码，详见 [飞牛接入](FNOS.md)。默认方式只影响新任务；排队或下载中的任务会阻止修改正在使用的账号和连接。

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

## 6. PS5 Helper 与 Web 配对

1. 按 [PS5Upload 固定版本说明](https://github.com/phantomptr/ps5upload/tree/v12.6.30) 在 PS5 加载兼容 Helper，已有自动加载配置可继续使用。
2. 打开“主机游戏 → 连接 PS5”，输入主机实际局域网 IP，执行连接检测。
3. Helper 正常响应后发起配对；已接受的身份直接复用。若 PS5 显示六位码，在向导输入并确认。
4. 再次检测安装就绪状态，成功后保存连接。端口可达或配对成功不会被单独当作安装就绪。

若主机未开放配对或拒绝新设备，通过主机端或已有受信任的 PS5Upload 客户端允许连接，再重试。不要删除现有身份解决配对失败。向导不重置身份或更改自动加载顺序。

Engine 身份保存在 `/state/ps5upload`。只在迁移自己的部署时备份并迁移；不要复制给其他安装者，也不要同时运行两个使用相同身份的 Engine。日常使用无需 Windows 安装端常驻。

## 7. 本地、SMB 和 NFS 存储

`STATE_DIR` 和 `BDPAN_DIR` 建议用 NAS 本地可靠文件系统。`DOWNLOAD_DIR` 可用本地目录或宿主已挂载的 SMB／NFS 路径。

先在 NAS 建立远程挂载和开机挂载顺序，确认容量及文件操作正常，再创建专用下载目录，把宿主绝对路径写入 `.env`。不要直接填写 `smb://` 或 `nfs://` URL。

容器不执行远程登录与挂载，无需 `privileged`、Docker socket 或共享管理员密码。存储标记检查失败时修复挂载，不要删除标记绕过校验。更换下载盘前停机备份，保留目录结构、任务文件和隐藏标记；Web 下载子目录变更只影响新任务。

## 8. 使用 Dockge

在 Dockge stacks 下新建 `playshelf` 目录，执行第 2 节取出部署包，编辑 `.env` 并创建三个数据目录。让 Dockge 扫描该 stack 后直接拉取、启动 `store`，不需要构建镜像或复制整个源码仓库。

在 NAS 终端读取首次访问密钥，后续连接和授权使用 Web。不要用另一 stack 复用同一状态、身份或下载目录。

## 9. 升级、备份与恢复

升级前等待正在提交的 PS5 安装完成，检查任务页后停止服务，备份自己的 `STATE_DIR`、`BDPAN_DIR`、`DOWNLOAD_DIR` 和 `.env`。仅保留数据库不能恢复已删除的包。

```sh
docker compose stop store
# 用 NAS 工具备份上述目录，随后在 .env 修改 IMAGE_TAG。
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
docker run --rm --entrypoint cat ghcr.io/gengqq002/playshelf:0.1.3 \
  /usr/local/share/playshelf/source.tar.gz | tar -xz
```

本地构建需要 Git、Python 3.10+（含 xz 支持），并可访问官方发布源、PyPI 和 Ubuntu 软件源。取出的源码包没有 `.git`，先建立本地文件索引用于发布白名单检查，不需要 GitHub 登录或提交：

```sh
git init
git add .
python3 scripts/prepare_build.py
python3 scripts/prepare_build.py --verify-only
python3 scripts/make_release.py --version 0.1.3
cp .env.example .env
# 编辑 .env 并创建实际挂载目录。
mkdir -p data/state data/downloads data/bdpan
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
| 网盘检测失败 | 分别检查授权与服务连接，不直接注销 |
| 下载完成但等待安装 | 查看校验进度、具体阶段和主机状态 |
| 文件没有立即清理 | 核验结果、该任务保留策略、自动清理开关 |
