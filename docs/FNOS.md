# 飞牛官方百度下载通道

飞牛运行官方百度网盘应用，PlayShelf 继续使用原百度 CLI 浏览分享和转存；下载阶段可交给飞牛应用。解压、安装及任务记录仍由 PlayShelf 管理。普通百度 SVIP 与 NAS 专属会员分开显示，NAS 会员未开通也可验证功能，不承诺下载速度。

依赖：支持官方 OAuth 网关的 fnOS、已登录的官方百度应用，以及与 PlayShelf **相同账号、相同共享存储**。当前设备验证版本为 fnOS 1.2.1010、百度应用 0.3.5、fnos-cli 0.6.2。

## 授权

在“网盘管理”保存飞牛地址（例如 `http://192.168.1.20:5666`）和飞牛下载目录，点击授权并在官方页面授予百度应用与文件访问权限，再把一次性授权码填回商店。凭据由官方 CLI 持久保存在 `/state/fnos-auth`，商店不收集飞牛密码。

在飞牛的百度应用中登录部署者自己的百度账号，然后点击“检测并绑定当前百度账号”。账号与 CLI 不通用：使用现有分享资源入口时，百度 CLI 也须授权同一个百度账号，文件实际下载由所选通道执行。

也可在容器手动授权。两步必须使用相同的主机、用户、配置目录和连接参数。下列地址是示例，应改为自己的飞牛地址。

```sh
docker compose exec -e FNOS_CLI_CONFIG_DIR=/state/fnos-auth -e FNOS_CLI_SESSION_STORAGE=ask-file store \
  /opt/fnos-cli/fnos-cli --host 192.168.1.20 --port 5666 --scheme http --allow-insecure-http \
  login --authorize-only --agent-name codex

# 用户在返回的链接完成授权后，在同一环境交换一次性 code。
docker compose exec -e FNOS_CLI_CONFIG_DIR=/state/fnos-auth -e FNOS_CLI_SESSION_STORAGE=ask-file store \
  /opt/fnos-cli/fnos-cli --host 192.168.1.20 --port 5666 --scheme http --allow-insecure-http \
  login --code '<用户主动提供的一次性 code>'
```

授权需包含 `trim.baidu_netdisk.all` 和文件读写权限。检查 `token_persisted`、`refresh_token_persisted` 均为 true，再运行 `baidu-netdisk status` 核验。不要复制网页 Cookie、密码或旧 token 到商店。HTTP 参数仅适用于明确选择的可信局域网；HTTPS 应使用受信任证书。

首次部署时，官方 CLI 若无法使用安全凭据存储，可能要求交互确认 `ask-file` 存储方式。Web 会明确提示并停止，不会擅自回答。请在可信 NAS 终端按上面的官方流程完成该存储确认，再回到网页检测；后续授权复用已选择的存储方式。

## 共享目录

`/downloads/.fnos-staging` 必须与 `FNOS_REMOTE_ROOT` 指向同一块共享存储中的专用目录。映射地址应是飞牛可接受的 `/volN/...`，不能填写 SMB URL。

百度应用 0.3.5 在本次设备上拒绝直接向远程 NFS 的 `/vol02/...` 下载，返回 2105；可在飞牛个人目录创建**新的空目录**，将专用共享暂存目录 bind 挂载到该入口后验证。不得覆盖已有用户文件夹，也不能仅凭 SSH 可以写入就认定百度应用可写。

准备好共享目录后，在“网盘管理”点击“验证共享目录”。商店在已有的 `/downloads/.fnos-staging` 创建随机标记，并通过飞牛文件接口确认它出现在配置的下载目录。目录不存在时不会自动创建替代路径；核验失败不会启用下载。此检查验证路径对应关系，不等于百度应用已经获得写权限，首次使用仍应在百度应用完成小文件下载确认。

环境变量：

| 变量 | 用途 |
|---|---|
| `FNOS_HOST`、`FNOS_PORT`、`FNOS_SCHEME` | 飞牛连接地址 |
| `FNOS_ALLOW_HTTP=1` | 明确允许局域网 HTTP |
| `FNOS_REMOTE_ROOT` | 对应 `/downloads/.fnos-staging` 的飞牛专用目录 |
| `FNOS_MAPPING_ID` | 32 位映射标识；用于发现挂载丢失 |
| `FNOS_BAIDU_UK` | `status` 返回的已确认百度账号 UK，防止账号切换后混用文件 |

共享挂载应由 NAS 开机服务恢复。服务须等待真实远程挂载就绪、核验标记，且只挂载到专用空目录；挂载失败应停止，不能自动改成下载到飞牛系统盘。修改配置前先等现有 PS5 安装结束，再更新容器。

## 任务与恢复

“网盘管理”显示飞牛授权、NAS 会员及目录映射状态。只有连接与映射检测通过，才能选择飞牛为百度默认下载方式。Web 配置优先于初始环境变量，重启后保留。每个新任务保存所用通道，切换默认值不会改变已有任务。

排队或下载中的任务会锁住相应账号与飞牛连接配置；授权进行中暂停接收新的下载任务。失败任务保留文件，但若期间更换了账号或连接，不能直接重试混用旧下载记录。取消商店授权会话不会注销账号或撤销已生成的官方链接；如需撤销权限，请使用官方账号管理。

每个文件有独立暂存目录。提交下载前先保存意图；请求超时后先查询并核对目标目录、来源和大小，不能盲目重复提交。进度来自飞牛任务的 `currentSize`，预分配文件的长度不代表已下载字节数。确认远端完成后才交接到商店任务目录并校验、解压。

百度应用 0.3.5 的完成计数可能遗漏最后一块。只有父子任务均确认完成、最终普通文件大小一致，才将下载阶段置为 100%；随后仍执行文件校验和归档完整性检查。

授权失效、共享挂载丢失或无法唯一确认远端任务时保留文件并报告问题。暂存中的远端任务不能作为普通缓存随意删除。

参考：[官方 CLI 与技能](https://github.com/fnnas-labs/fnos-cli-skill)、[OAuth](https://github.com/fnnas-labs/fnos-cli-skill/blob/main/skills/fnos-cli/reference/oauth.md)、[百度模块](https://github.com/fnnas-labs/fnos-cli-skill/blob/main/skills/fnos-cli/reference/baidu-netdisk.md)。
