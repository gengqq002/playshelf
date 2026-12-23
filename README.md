# PlayShelf · PS5 NAS 商店

在浏览器中配置自己的网盘账号、选择资源，由 NAS 下载、解压，再通过 PS5Upload 安装到 PS5。下载与安装服务运行在同一个 Docker 容器，电脑关闭后任务仍可继续。

```text
资源站 / 百度分享 → NAS 下载与解压 → PS5Upload Engine → PS5 Helper → 主机存储
                          ↑
                   浏览器查看任务与管理缓存
```

[Docker Hub 镜像](https://hub.docker.com/r/gengqq002/playshelf) · [v0.3.0 部署包](https://github.com/gengqq002/playshelf/releases/tag/v0.3.0) · [Docker 与 Dockge 安装指南](docs/DEPLOYMENT.md) · [使用说明](docs/USAGE.md)

## Dockge 快速安装

**[复制 Dockge 配置](https://github.com/gengqq002/playshelf/blob/main/compose.dockge.yaml)** · [查看纯文本](https://raw.githubusercontent.com/gengqq002/playshelf/main/compose.dockge.yaml)

适用于全新的 Linux x86-64 NAS 项目，使用常规 rootful Docker 和 Compose v2。镜像固定为 `0.3.0`，无需 `.env` 或预建目录。

1. 在 Dockge 新建 `playshelf`，将上面的配置全文粘贴到 Compose 编辑器。
2. **只需改 `nas-ip`**。将示例 `192.168.1.10` 换成 PS5 能访问的 NAS 局域网 IPv4，保留 `&nas-ip`。如果系统盘空间小，先把 `downloads` 改为大容量磁盘上的专用目录。点击部署。
3. 打开 Dockge 中 `store` 的容器终端，执行 `cat /state/admin-token`。在浏览器访问 `http://<NAS地址>:7080`，输入本次安装独立生成的密钥。
4. 在“网盘管理”授权自己的账号。要安装到 PS5，先让主机运行兼容的 PS5Upload Helper，再到“主机游戏 → 连接 PS5”检测并配对。

端口冲突、共享目录和备份见[部署指南第 8 节](docs/DEPLOYMENT.md#8-使用-dockge)。仅在可信局域网使用。给他人安装时，请分享上面的公开链接，保留自己的密钥和数据目录。

## 功能

- **资源库**：新站首次全量扫描，之后每日增量检测，可选每 7／14／30 天全量复查。搜索与同步可收录百度、夸克、115、HTTP(S) 直链、磁力链接与种子，支持 SVG 二维码。封面缓存在 NAS，同款游戏聚合显示，PKG／FPKG 单独标记。
- **百度下载与安装计划**：在同一分享中跨目录选择原始安装包或整组分卷，确认游戏本体、升级补丁和 DLC 分类，按本体 → 补丁 → DLC 下载并安装；也可仅下载到 NAS。
- **网盘管理**：部署者可在 Web 授权自己的百度账号、配置飞牛连接及默认下载方式；展示授权有效期、连接状态、容量和会员信息。百度／夸克／115 分别列出可用及待接入通道，不把未适配客户端显示为可用。
- **我的网盘资源**。在游戏资源库切换到“我的网盘 · PS5”，可浏览百度 CLI 账号的 `/apps/bdpan/PS5` 或飞牛百度账号的 `/PS5`，并将其中的安装包或整组分卷下载到 NAS，也可选择下载后安装。[使用说明](docs/USAGE.md)
- **飞牛下载通道**。从分享页选取资源时，商店用百度 CLI 浏览分享，飞牛用其绑定的百度账号将所选文件保存到网盘的 `/我的资源`，再下载到共享目录。两个账号可以不同。已有任务重试时沿用原通道。[飞牛接入指南](docs/FNOS.md)
- **NAS 解压**：支持 RAR、ZIP、7z 及识别的分卷组；支持解压密码、完整性检查，以及 DLC 归档内多个安装包的选择和逐包处理。
- **任务进度**：按游戏计划展示各组件，分别显示下载、文件校验、解压、传输和安装状态；前置安装未核验时显示等待原因。可识别的百度临时错误自动有限重试并保留完整分卷。
- **主机管理**：通过 Web 连接向导检测 Helper、配对并保存 PS5 地址；读取状态、空间、已安装条目和图标，调用 PS5Upload 的卸载与文件管理功能。
- **缓存管理**：手动预览清理，安装核验成功后默认保留 24 小时，届时删除该任务的分卷、所选解压包和空任务目录，保留任务记录。多包归档须全部核验成功后才统一进入清理。可改保留时间或禁用清理；已有完成任务可在预览后确认应用新策略。

Linux NAS 在同一次任务执行中，可复用未变化文件的校验结果，包括解压时同步计算的 MD5／SHA-256，以及同组分卷已完成的完整归档 CRC 检查，减少逐包处理时重复读盘。重启、重试或文件变化后重新校验；主机安装核验均保留，详见 [校验说明](docs/USAGE.md#密码与文件校验)。

## 命令行部署

适用 Linux `amd64`（x86-64）NAS、Docker Engine 和 Compose v2。镜像内置 Web 商店、SQLite、下载工具、解压工具及 PS5Upload Engine。PS5 端需运行兼容的 PS5Upload Helper。NAS 可联网，PS5 只需局域网互通。

推荐固定版本 `docker.io/gengqq002/playshelf:0.3.0`。跟随最新版可选 `docker.io/gengqq002/playshelf:latest`。以下命令适用于常规 rootful Docker，请在 NAS 的 root 终端执行。使用 Dockge 时先进入实际的 stacks 根目录。

**1. 创建新目录并取出部署文件。** 也可从 [GitHub Release](https://github.com/gengqq002/playshelf/releases/tag/v0.3.0) 下载 `deploy.tar.gz` 解压到空目录，直接从复制 `.env.example` 继续。

```sh
mkdir playshelf && cd playshelf
docker pull docker.io/gengqq002/playshelf:0.3.0
docker run --rm --entrypoint cat docker.io/gengqq002/playshelf:0.3.0 \
  /opt/playshelf-deploy/deploy.tar.gz | tar -xz
cp .env.example .env
```

**2. 编辑 `.env`。** 把 `NAS_IP` 改为 PS5 可访问的 NAS 局域网 IPv4，保留 `IMAGE_TAG=0.3.0`，`PS5_ADDR` 可留空。浏览器使用 NAS 的 TCP 7080，PS5 从 NAS 的 TCP 19113 读取安装包。为压缩分卷和解压结果预留空间。

**3. 创建目录并启动。** 默认路径如下，自定义目录请相应修改。百度授权目录须归容器运行用户所有，权限设为 `0700`。使用 Dockge 时，创建目录后扫描并启动该项目即可。

```sh
mkdir -p data/state data/downloads data/bdpan
chmod 700 data/state data/bdpan
docker compose config --quiet
docker compose up -d store
docker compose ps
```

**4. 登录并连接设备。** 从项目目录读取本次安装独立生成的访问密钥。

```sh
docker compose exec store cat /state/admin-token
```

打开 `http://<NAS_IP>:7080`，输入密钥。在“主机游戏 → 连接 PS5”填写主机 IP，点击“检测连接”，按需发起配对并输入 PS5 显示的六位码，待就绪后点击“保存并使用此主机”。在“网盘管理 → 授权百度账号”生成链接，使用自己的账号完成百度网页授权，再回商店点击“已在百度完成授权，检查一次”。

从 Git 仓库部署公共镜像时，使用 `compose.release.yaml` 并在 `.env` 明确设置 `IMAGE_TAG=0.3.0`。仓库根目录的 `compose.yaml` 用于本地构建。升级旧版时请同时检查镜像仓库地址。[部署与升级指南](docs/DEPLOYMENT.md)

## 依赖与引用

| 组件 | 本项目用途 | 当前构建版本 |
|---|---|---|
| [PS5Upload](https://github.com/phantomptr/ps5upload) | 原版 Engine、主机 Helper 协议、安装与主机管理 | Engine 12.6.30 |
| [百度网盘 bdpan-storage](https://github.com/baidu-netdisk/bdpan-storage) | 官方 CLI 的授权、分享转存、下载 | CLI 3.9.0；协议参数对应 Skill 1.7.8 |
| [飞牛 fnos-cli](https://github.com/fnnas-labs/fnos-cli-skill) | 可选的飞牛授权、百度应用下载与进度查询 | 0.6.2 |
| [7-Zip](https://www.7-zip.org/) | 压缩包检查与解压 | 26.06 |
| [ZXing-C++](https://github.com/zxing-cpp/zxing-cpp) | 二维码识别 | Python wheel 3.2.0 |
| [Pillow](https://python-pillow.github.io/) | 封面、主机图标解码及缓存 | Ubuntu 24.04 的 `python3-pil` |
| [Python](https://www.python.org/)／[Ubuntu](https://ubuntu.com/) | Web 后端、SQLite、进程管理和基础运行环境 | Python 3.12／Ubuntu 24.04 |
| [Dockge](https://github.com/louislam/dockge) | 可选的 Compose 部署管理界面 | 使用宿主已有安装 |

前端使用原生 HTML／CSS／JavaScript，没有 Node.js 运行时或 npm 构建步骤；SQLite 包含在 Python 标准库中，无需额外数据库容器。上游关系、许可证和二进制来源详见 **[第三方项目说明](THIRD_PARTY_NOTICES.md)**。本仓库没有把上游 Engine 或 CLI 声称为自有源码。

## 当前边界

- 商店内下载与安装支持百度 CLI 或飞牛百度应用。夸克、115、文件直链、磁力链接和种子可在资源库收藏，由浏览器或对应客户端下载。会员权益及实际速度由对应官方通道／服务端决定，不保证与桌面客户端相同。
- 最终安装格式为 PKG／FPKG；压缩包只是运输格式。文件夹版、exFAT、磁盘镜像、VPK、嵌套压缩包不作为安装输入。
- 本体／补丁／DLC 安装计划目前用于同一百度分享的跨目录选择；“我的网盘 · PS5”沿用单项提交。目录名仅辅助分类，安装前核对真实包元数据，本体和补丁须匹配 Title ID；DLC 可能使用独立 Title ID，不据此声称已证明所属游戏。
- 实机验证覆盖 PS4 本体复用、升级补丁、多 DLC 安装及缓存清理，也覆盖一组 PS5 双 DLC 归档逐包安装到 M.2。PS5 仅解锁型 DLC 和游戏内解锁状态仍待验证。证据不足时商店保留缓存并提示处理。
- 安装位置沿用主机／PS5Upload 的现有选择，完成后显示实际路径；已有 M.2 安装验证，**没有逐任务选盘功能**。
- 下载、解压、校验及传输显示真实进度；现有 Engine 不提供独立安装百分比，因此安装阶段显示状态与核验结果。
- 资源站支持奥德标、大饼妙妙屋 PS5 目录及标准 WordPress 模板。同步范围取决于站点的公开链接或可访问目录，其他网站可能需要适配器。
- 当前用于局域网部署，不应把商店或 Engine 管理接口直接发布到公网。安装核验不等于游戏启动验收。

## 开发检查

源码构建和发布步骤见 [部署指南](docs/DEPLOYMENT.md#10-从源码构建可选) 与 [发布说明](docs/RELEASE.md)。可用不挂载生产数据的独立容器运行回归：

```sh
docker run --rm --network none \
  -v "$PWD/tests:/app/tests:ro" -v "$PWD/scripts:/app/scripts:ro" \
  -e PYTHONPATH=/app:/opt/store-python \
  docker.io/gengqq002/playshelf:0.3.0 python3 -m unittest discover -s /app/tests -v
node --check web/app.js
```

自定义 `IMAGE_TAG` 时替换上面的镜像标签。本地直接运行 Python 测试需先安装 Pillow，二维码相关功能还需 ZXing-C++；完整归档检查使用镜像中的 7-Zip。Node.js 只用于开发时检查前端语法，服务运行不需要它。生产凭据、下载文件、运行日志和私人验收记录不进入仓库。
