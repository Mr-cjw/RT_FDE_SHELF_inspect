# Dashboard

当前内置一个离线只读看板，由 API 服务直接提供：

```text
http://127.0.0.1:8080/
```

功能：

- 查看 `/readyz` 状态、摄像头队列、丢帧和资源指标；
- 查看 recent incidents；
- 在页面中输入 API token，token 只保存在浏览器 sessionStorage；
- 每 5 秒刷新；
- 不加载任何外部 CDN 资源。

Node-RED 仍可作为后续扩展，但不是当前最小交付的依赖。接入 Node-RED 时必须：

- 不直接暴露 Node-RED 管理端口；
- 通过反向代理增加认证和 TLS；
- 只调用只读 API，不直接访问 SQLite；
- 对告警确认、配置修改和远程抓拍操作做 RBAC 与审计。
