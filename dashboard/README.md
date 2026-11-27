# Dashboard

当前版本提供只读 HTTP API，但尚未包含 Node-RED 流或生产级看板。

后续接入时必须：

- 不直接暴露 Node-RED 管理端口；
- 通过反向代理增加认证和 TLS；
- 只调用只读 API，不直接访问 SQLite；
- 对告警确认、配置修改和远程抓拍操作做 RBAC 与审计。
