# crawlerbot（简体中文）

简要说明。完整技术文档为英文：[README.md](README.md)、[INSTALL.md](INSTALL.md)
与 [docs/README.md](docs/README.md)。

- **Python 3.12 应用**（`bot.py` 与 FastAPI 面板 `web_ui.py`）运行于 rootless
  Podman Compose；SimpleX Chat/SimpleXMQ 从固定源码快照构建。
- **存储**：crawlerbot 默认使用 Python `sqlite3`（没有应用层 SQLCipher
  加密，请使用主机/卷加密保护数据库文件）。SimpleX CLI 配置使用支持
  SQLCipher 的 SQLite 构建。PostgreSQL 为可选后端（`postgres` 配置档，独立
  数据库与最小权限角色）。
- **网络**：所有 SimpleX 流量强制经由 Tor（fail-closed、内部网络）。安装和
  首次镜像构建需要单独的互联网访问（GitHub、Hackage/Cabal、GHCup、apt）。
- **社区（群组与频道）**：验证的社区类型、加入身份矩阵
  （`member`/`observer`/`contributor`）、每个社区多个链接、
  `type:`/`role:` 搜索过滤，以及可获取时的频道订阅者计数。
- **受管链接**：稳定的 frontend 联系地址、文本/二维码导出、显式撤销/轮换；
  社区可复用链接仅通过官方 SimpleX 操作并在操作员授权后创建。频道
  Contributor 链接需要额外的明确贡献者同意。
- **隐私**：默认关闭 OSINT 成员索引、可配置保留期限但有已记录的缺口
  （默认 Compose 配置下 captcha 行/答案与 frontend 临时导出不会自动清理）、
  导出使用显式字段白名单，无遥测/外部 CDN。
- **语言**：`en-US`、`es-ES`、`ru-RU`、`zh-Hans`（`/language`）。

启动：`./setup.sh`。请参阅 [INSTALL.md](INSTALL.md) 了解环境要求、首次构建
注意事项，以及**如何正确启用面板认证**（当前 Compose 文件本身不会挂载密码；
未配置密码时，本地反向代理或 SSH 隧道也会被视为 loopback 并免认证；不要在
未启用认证和 TLS 的情况下暴露面板）。

主要指南：[机器人](docs/user-guide/bot.md)、
[面板](docs/user-guide/dashboard.md)、
[运维](docs/administration/operations.md)、
[配置](docs/reference/configuration.md)、
[PostgreSQL](docs/administration/postgresql.md)、
[迁移](docs/administration/migration.md)、
[链接与邀请](docs/administration/invitations.md)、
[安全](docs/security/README.md)、
[隐私](docs/security/privacy.md) 与
[开发](docs/development/README.md)。
