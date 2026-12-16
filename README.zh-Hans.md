# crawlerbot（简体中文）

快速说明。完整技术文档（英文）见 [README.md](README.md) 与 `docs/`。

- 默认使用 SQLite/SQLCipher；PostgreSQL 为可选后端（Compose 配置档
  `postgres`，独立数据库与最小权限角色）。SimpleX Chat 从固定源码快照构建，
  默认启用 SQLCipher，可选 `+client_postgres` 构建。
- 所有 SimpleX 流量强制经由 Tor，采用内部网络与故障关闭策略。
- 社区（群组与频道）：验证的社区类型、加入身份矩阵（`member`/`observer`/
  `contributor`）、每个社区多个链接、`type:`/`role:` 搜索过滤、频道订阅者
  计数以及群组/频道网页视图。
- 永久邀请：稳定的 frontend 联系地址、文本/二维码导出、显式撤销/轮换；
  社区可复用邀请链仅限获得明确发布授权且机器人为管理员/所有者时创建。
  频道贡献者链接需要额外的明确贡献者许可；冲突与更换绝不静默执行。
- 支持语言：`en-US`、`es-ES`、`ru-RU`、`zh-Hans`（`/language`）。
- 隐私：默认关闭 OSINT 成员索引、可配置保留期限、导出使用显式字段白名单，
  无遥测/外部 CDN。

启动：`./setup.sh`。另见 `docs/CONFIGURATION.md`、`docs/OPERATIONS.md`、
`docs/POSTGRESQL.md`、`docs/MIGRATION.md`、`docs/INVITATIONS.md`、
`docs/LOCALIZATION.md`、`docs/BUILDING.md`、`docs/SECURITY.md`、
`docs/PRIVACY.md`、`docs/DEVELOPMENT.md`。
