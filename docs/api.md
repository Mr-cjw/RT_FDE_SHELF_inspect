# HTTP API

默认地址：`http://127.0.0.1:8080`

## GET /

返回内置只读看板 HTML。看板不加载外部 CDN；数据请求仍需 token。

## 鉴权

非回环地址必须设置 `SHELF_API_TOKEN`，请求头：

```http
Authorization: Bearer <token>
```

`/healthz` 不需要鉴权，供容器健康检查使用。

## GET /healthz

返回进程和存储计数：

```json
{
  "status": "ok",
  "store": {
    "path": "/app/data/shelf.sqlite3",
    "incidents": 1,
    "outbox_pending": 2,
    "images": 0,
    "schema_version": 2
  }
}
```

## GET /readyz

需要鉴权。返回后端状态、最近帧心跳、摄像头连接状态、配置哈希、模型版本和 outbox 数量。至少一路摄像头连接且心跳正常时 `ready=true`；部分摄像头断开时 `degraded=true`。`ready=false` 时返回 503。

典型摄像头状态：

```json
{
  "cameras": {
    "cam-01": {
      "connected": true,
      "frames": 120,
      "frames_inferred": 118,
      "frames_dropped": 2,
      "queue_depth": 0,
      "reconnects": 1,
      "last_error": null,
      "last_frame_at_ms": 1795770813123
    }
  },
  "config_reload": {
    "enabled": true,
    "active_hash": "8bc11e9ece6db877",
    "last_attempt_at_ms": 1795770813000,
    "last_success_at_ms": 1795770813000,
    "last_error": null
  },
  "resources": {
    "npu_util": null,
    "memory_util": 0.42,
    "disk_util": 0.31,
    "queue_depth": 0,
    "queue_limit": 2
  }
}
```

## GET /api/v1/incidents?limit=50

需要鉴权，返回最近的 incident 记录，`limit` 范围为 1–500。

## GET /api/v1/summary

需要鉴权，返回服务状态和存储健康摘要。

## 当前未提供

- 实时视频流；
- 远程抓拍；
- 告警确认/关闭写接口；
- 配置热更新；
- 设备注册和 OTA。
