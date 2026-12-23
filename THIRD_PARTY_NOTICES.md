# 上游项目、构建依赖与许可说明

PlayShelf 是 NAS 商店服务及 Web 界面。当前安装实现通过本地 HTTP API 调用原版 PS5Upload Engine，百度操作调用 `bdpan`，可选通过官方 `fnos-cli` 调用飞牛上的百度网盘应用，压缩包处理调用 7-Zip；没有把这些上游程序改称本项目自有实现。本 Git 仓库不提交上游二进制、网盘凭据、游戏文件或运行时封面缓存。

## 直接使用的组件

| 项目 | 当前使用方式／版本 | 来源及许可 |
|---|---|---|
| **PS5Upload** | Linux x64 Engine **12.6.30**，与商店同容器；负责 PS5 配对、传输、安装、库存、图标及管理 API。PS5 上仍需单独加载匹配的 Helper／payload。 | [项目](https://github.com/phantomptr/ps5upload)、[固定版本发布](https://github.com/phantomptr/ps5upload/releases/tag/v12.6.30)、[对应源码](https://github.com/phantomptr/ps5upload/tree/v12.6.30)。项目自身为 GPL-3.0-or-later；第三方组件另有许可，详见 [上游许可清单](https://github.com/phantomptr/ps5upload/blob/v12.6.30/LICENSES/README.md)，其中包含从 chiaki-ng 移植的 AGPL-3.0 代码。 |
| **百度网盘 bdpan** | 官方安装器 **3.8.4**，构建时指定安装 CLI **3.9.0**；用于授权、目录、分享转存及下载。安装器版本与 CLI 版本不同。 | [官方项目](https://github.com/baidu-netdisk/bdpan-storage)、[所依据的安装脚本](https://github.com/baidu-netdisk/bdpan-storage/blob/68cf5c7ba3246036ca350af96d4123de459c22b3/skills/baidu-drive/scripts/install.sh)。该 Skill 仓库标注 [Apache-2.0](https://github.com/baidu-netdisk/bdpan-storage/blob/68cf5c7ba3246036ca350af96d4123de459c22b3/LICENSE)；这不等于确认另行下载的 CLI 二进制也适用同一许可。CLI 及百度服务使用条件以官方分发说明与账号协议为准。 |
| **飞牛 fnOS CLI** | **0.6.2** Linux x64 原生程序，镜像路径 `/opt/fnos-cli/fnos-cli`；用于可选的飞牛百度网盘下载通道。运行时不需要 Node.js。飞牛系统、已授权的官方百度网盘应用及其服务不打包进镜像。 | [官方项目](https://github.com/fnnas-labs/fnos-cli-skill)、[固定版本发布](https://github.com/fnnas-labs/fnos-cli-skill/releases/tag/v0.6.2)、[发布清单](https://github.com/fnnas-labs/fnos-cli-skill/blob/v0.6.2/release.json)。官方固定发布包 `fnnas-labs-fnos-cli-0.6.2.tgz` 中的 `package/LICENSE` 标明 MIT，版权方为 Guangzhou TR Intelligent Manufacturing Technology Co., Ltd.；保留在镜像 `/usr/local/share/licenses/playshelf-third-party/fnos-cli/LICENSE`。百度网盘及 NAS 会员权益仍以官方应用和服务协议为准。 |
| **7-Zip** | **26.06** Linux x64 静态 `7zzs`，在镜像内命名为 `7zz`；归档列表、完整性测试、解压。 | [官方网站](https://www.7-zip.org/)、[固定发布](https://github.com/ip7z/7zip/releases/tag/26.06)。随包 `License.txt` 列明 LGPL-2.1-or-later，以及部分代码的 unRAR 限制、BSD-2-Clause、BSD-3-Clause。原许可文件保留在镜像 `/usr/local/share/licenses/7zip/License.txt`。 |
| **zxing-cpp** | **3.2.0** Python CPython 3.12 abi3 / manylinux x86_64 wheel；二维码图片识别。 | [项目](https://github.com/zxing-cpp/zxing-cpp)、[PyPI 固定版本](https://pypi.org/project/zxing-cpp/3.2.0/)、[Apache-2.0 许可](https://github.com/zxing-cpp/zxing-cpp/blob/v3.2.0/LICENSE)。wheel 的原始元数据及其随附许可证与模块一起解包到 `/opt/store-python`。 |
| **Pillow** | Ubuntu `python3-pil`，用于图片解码、缩放与重编码。 | [项目](https://github.com/python-pillow/Pillow)、[许可](https://github.com/python-pillow/Pillow/blob/main/LICENSE)。Pillow／PIL 许可信息及相关依赖，以安装版本的 `/usr/share/doc` 版权文件为准。 |
| **librsvg** | Ubuntu `librsvg2-bin` 提供 `rsvg-convert`，在 NAS 上将二维码的静态 SVG 图形渲染成 PNG。 | [项目文档](https://gnome.pages.gitlab.gnome.org/librsvg/)。发行版版权及许可文本随包提供。 |
| **Python、SQLite、Ubuntu 系统库** | Ubuntu **24.04**、Python **3.12** 标准库（含 SQLite）、`ca-certificates`、`libgcc-s1`、`libstdc++6`。 | 来自 Ubuntu 软件包；对应许可与版权文本保留在镜像 `/usr/share/doc/<包名>/copyright` 等发行版路径。APT 安全更新会改变具体软件包修订号。 |

PS5Upload 的许可索引包括完整上游发行项目的组件，也包含本商店没有调用的功能。PlayShelf 未复制其桌面 Web UI 或 Noto 字体，也不使用单独的 `ps5upload-unrar`；本商店归档处理使用上表中的 7-Zip。

## 安装包完整性校验器

镜像中的 `/usr/local/bin/playshelf-verify-fih` 调用 PS5Upload 的 `ps5upload-fpkg` 流式校验函数，读取支持该校验的 PS5 安装包并核对块摘要。PlayShelf 还用 Python 检查包尾 SI 元数据中所有 ZIP 成员的 CRC。命令行适配代码随源码包提供，位于 `scripts/playshelf_verify_fih.rs`。校验器链接的 PS5Upload 代码采用 GPL-3.0-or-later。[PS5Upload 固定版本源码](https://github.com/phantomptr/ps5upload/tree/3c06c6a944f486e0ca7c6186070f3bfe09780012/engine/crates/ps5upload-fpkg)

Docker 构建阶段使用 Rust 1.95.0，先核验上游提交、工作区的 AVA1 子模块提交和原始 `engine/Cargo.lock` 的 SHA-256，再应用随源码包提供的 `scripts/ps5upload-fused-verify.patch`，最后用 `cargo build --locked` 编译。该补丁在保留各项校验的前提下，把 PFS、CRC32C 和整文件 MD5/SHA-256 合并到一次顺序读取，并把锁文件已有的 `md-5` 0.11.0 加入校验器的直接依赖。原版安装引擎不受此补丁影响。运行镜像包含校验器、PS5Upload 许可和已下载 Rust 依赖提供的许可文本，后者位于 `/usr/local/share/licenses/playshelf-third-party/fih-crates/`。[上游锁文件](https://github.com/phantomptr/ps5upload/blob/3c06c6a944f486e0ca7c6186070f3bfe09780012/engine/Cargo.lock)

## 构建来源与完整性

运行 `python3 scripts/prepare_build.py`，从上述官方发布位置准备 `build/`。脚本逐文件校验固定 SHA-256、使用正常 HTTPS 证书校验，已有文件摘要不符即停止；不会自动替换为最新版本，也不会运行下载得到的程序。`--verify-only` 可离线复查。

主要二进制的固定摘要也写在 `Dockerfile` 中；更换版本需同步核对来源、摘要、API 兼容性和回归测试。百度临时转存查询故障的自动重试规则还绑定已验证 CLI 的摘要，不能只替换安装器版本便视为兼容。

`build/licenses/` 保存下载的 PS5Upload 根许可／`LICENSES` 文本、bdpan-storage 的仓库许可、zxing-cpp 许可和 fnOS CLI 许可；7-Zip 的许可从已核验的官方归档提取。fnOS CLI 的许可仅从固定 tag 的官方发布包中提取 `package/LICENSE`，不执行 npm 安装或包内代码；原生程序的压缩包和解压后文件分别校验 SHA-256。它们在构建镜像时随组件复制。`build/` 不进入 Git。

镜像的 CA 证书来自 Ubuntu 官方 `ca-certificates` 软件包，并通过 APT 的发行版签名校验安装；不导出或复制构建机、开发者电脑或 NAS 的系统信任根。准备脚本的 `--ca-bundle` 只控制该次下载的 HTTPS 信任校验，不将所指定证书复制进镜像。

PlayShelf v0.3.0 的 [Docker Hub 镜像](https://hub.docker.com/r/gengqq002/playshelf) 为 `gengqq002/playshelf:0.3.0`，支持 Linux amd64。镜像在 `/usr/local/share/playshelf/source.tar.gz` 附带本项目该版本的源码包，在 `/opt/playshelf-deploy/deploy.tar.gz` 附带部署文件。也可从 [GitHub Releases](https://github.com/gengqq002/playshelf/releases/tag/v0.3.0) 获取这两个文件。

本项目源码包不包含上游二进制的完整源码。上游固定版本源码入口列在上表，随镜像提供的许可位于 `/usr/local/share/licenses/` 和发行版 `/usr/share/doc/`。发布者仍需按每个上游组件的实际许可履行对应源码、版权声明及其他分发义务；不能把 PlayShelf 源码包当作所有第三方组件的对应源码。本清单不替代上游完整发行说明。

## 参考项目和外部服务

- [百度网盘 Go SDK](https://github.com/baidu-netdisk/baidu-drive-sdk-go)：参考转存前目录检查的行为；商店本身不链接该 Go SDK。
- [OpenList](https://github.com/OpenListTeam/OpenList)：参考百度变形 MD5 值的处理背景（[对应修复](https://github.com/OpenListTeam/OpenList/commit/061227173225c9f2d8801b6429cb1bee3d68bc32)）；本项目没有把 OpenList 当作运行依赖。
- [Dockge](https://github.com/louislam/dockge)：可选的 Docker Compose 管理界面；不打包进商店镜像。
- [奥德标计划](https://2468c.com/)：当前资源解析适配对象和默认站点。属于外部内容来源，不是软件依赖或关联方；用户可修改／删除配置。运行时取得的介绍、封面和网盘链接保留原来源，相关内容权利属于其各自权利人。

Web 界面使用原生 JavaScript、CSS 和内联 SVG 路径，没有 npm／CDN 图标库或字体下载。字体名称仅为操作系统字体后备，不在仓库或容器中分发这些字体。运行时游戏图标来自用户 PS5，封面来自所配置资源站；均缓存在用户 NAS 数据目录，不作为源码资产发布。

本清单仅说明第三方来源与许可，不为 PlayShelf 自有代码额外授予开源许可证。
