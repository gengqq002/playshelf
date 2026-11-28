# PlayShelf · PS5 NAS 商店

在浏览器中配置自己的网盘账号、选择资源，由 NAS 下载、解压，再通过 PS5Upload 安装到 PS5。下载与安装服务运行在同一个 Docker 容器，电脑关闭后任务仍可继续。

```text
资源站 / 百度分享 → NAS 下载与解压 → PS5Upload Engine → PS5 Helper → 主机存储
                          ↑
                   浏览器查看任务与管理缓存
```

## 功能

- **资源库**：新站首次全量扫描，之后每日增量检测，可选每 7／14／30 天全量复查。搜索与同步可收录百度、夸克、115、HTTP(S) 直链、磁力链接与种子，支持 SVG 二维码。封面缓存在 NAS，同款游戏聚合显示，PKG／FPKG 单独标记。
- **百度下载**：浏览分享目录、选择原始安装包或整组分卷，支持跨目录多选本体、更新和 DLC 加入下载队列。
- **网盘管理**：部署者可在 Web 授权自己的百度账号、配置飞牛连接及默认下载方式；展示授权有效期、连接状态、容量和会员信息。百度／夸克／115 分别列出可用及待接入通道，不把未适配客户端显示为可用。
- **飞牛下载通道**：可连接飞牛官方百度应用，分别显示 NAS 会员与目录映射状态；验证共享目录后用于新任务下载，原有任务继续沿用创建时的引擎。见 [飞牛接入指南](docs/FNOS.md)。
- **NAS 解压**：支持 RAR、ZIP、7z 及识别的分卷组；解压密码、完整性检查、多个安装包选择。
- **任务进度**：分别显示下载、文件校验、解压、传输和安装状态；可识别的百度临时错误自动有限重试并保留完整分卷。
- **主机管理**：通过 Web 连接向导检测 Helper、配对并保存 PS5 地址；读取状态、空间、已安装条目和图标，调用 PS5Upload 的卸载与文件管理功能。
- **缓存管理**：手动预览清理，安装核验成功后默认保留 24 小时，可改保留时间或禁用清理。默认保留策略只影响新任务；已有完成任务可在预览后确认应用新策略。

Linux NAS 在同一次任务执行中，可复用未变化文件的校验结果，包括解压时同步计算的 MD5／SHA-256，减少重复读盘。重启或重新执行任务仍会重新校验；适用的完整归档测试（`7z t`）和主机安装核验均保留，详见 [校验说明](docs/USAGE.md#密码与文件校验)。

## 部署

v0.2.0 的公共镜像为 `ghcr.io/gengqq002/playshelf:0.2.0`，目标平台为 Linux `amd64` NAS。使用 Docker Engine 与 Docker Compose v2，也可由 Dockge 管理；ARM64 尚未适配。

在 NAS 新建空目录，从镜像取出部署文件：

```sh
mkdir playshelf && cd playshelf
docker pull ghcr.io/gengqq002/playshelf:0.2.0
docker run --rm --entrypoint cat ghcr.io/gengqq002/playshelf:0.2.0 \
  /opt/playshelf-deploy/deploy.tar.gz | tar -xz
cp .env.example .env
# 编辑 .env：填写本机 NAS_IP，确认三个持久化目录；PS5_ADDR 可留空。
mkdir -p data/state data/downloads data/bdpan
docker compose config --quiet
docker compose up -d store
```

以上 `mkdir` 对应默认目录；使用自定义目录时先创建实际目录。源码仓库与 Docker 镜像均公开，普通安装无需登录 GitHub，也不需要 Git、Python 或本地构建。部署文件使用公共镜像，不包含 `build:`。

启动后访问 `http://<NAS_IP>:<WEB_PORT>`，默认 Web 端口为 `7080`。首次访问密钥通过 NAS 终端读取：

```sh
docker compose exec store cat /state/admin-token
```

进入“主机游戏 → 连接 PS5”，填写主机地址，检测 Helper，按提示输入 PS5 屏幕上的六位配对码，确认就绪后保存。然后在“网盘管理”授权自己的账号、选择下载方式。

首次授权、PS5 Helper、SMB／NFS、Dockge 和升级方法见 **[Docker 部署指南](docs/DEPLOYMENT.md)**。日常操作见 **[使用说明](docs/USAGE.md)**。镜像内还提供审计过的源码包 `/usr/local/share/playshelf/source.tar.gz`；分发与隐私检查见 **[发布说明](docs/RELEASE.md)**。不要把自己的生产状态目录或网盘授权目录打包给其他安装者。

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
- 多选支持批量下载；**尚不支持本体／更新／DLC 批量自动安装**。单个任务沿用现有安装流程。
- 安装位置沿用主机／PS5Upload 的现有选择，完成后显示实际路径；已有 M.2 安装验证，**没有逐任务选盘功能**。
- 下载、解压、校验及传输显示真实进度；现有 Engine 不提供独立安装百分比，因此安装阶段显示状态与核验结果。
- 资源站以奥德标及标准 WordPress 搜索模板为当前适配范围。全站同步遵循可发现的公开链接，不保证发现孤立文章；其他网站可能需要适配器。
- PS5 必须运行兼容的 PS5Upload Helper。PS5 可限制外网，但 NAS 需要访问上游构建源、资源站和百度网盘；两者必须能在局域网互通。
- 当前用于局域网部署，不应把商店或 Engine 管理接口直接发布到公网。安装核验不等于游戏启动验收。

## 开发检查

源码构建和发布步骤见 [部署指南](docs/DEPLOYMENT.md#10-从源码构建可选) 与 [发布说明](docs/RELEASE.md)。可用不挂载生产数据的独立容器运行回归：

```sh
docker run --rm --network none \
  -v "$PWD/tests:/app/tests:ro" -v "$PWD/scripts:/app/scripts:ro" \
  -e PYTHONPATH=/app:/opt/store-python \
  ghcr.io/gengqq002/playshelf:0.2.0 python3 -m unittest discover -s /app/tests -v
node --check web/app.js
```

自定义 `IMAGE_TAG` 时替换上面的镜像标签。本地直接运行 Python 测试需先安装 Pillow，二维码相关功能还需 ZXing-C++；完整归档检查使用镜像中的 7-Zip。Node.js 只用于开发时检查前端语法，服务运行不需要它。生产凭据、下载文件、运行日志和私人验收记录不进入仓库。
