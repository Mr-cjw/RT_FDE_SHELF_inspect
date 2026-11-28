# 配置参考

所有配置均为 JSON，启动时严格校验。密钥不要直接提交到仓库。

## app_config.json

| 字段 | 说明 |
|---|---|
| `site_id` | 门店/站点 ID，写入事件 |
| `data_dir` | 数据目录，Docker 中挂载到 `/app/data` |
| `api.host` | API 监听地址，默认仅回环 |
| `api.port` | API 端口 |
| `api.token_env` | Bearer token 的环境变量名 |
| `runtime.heartbeat_timeout_ms` | 首帧/最近帧心跳超时 |
| `runtime.outbox_interval_ms` | outbox 扫描周期 |
| `runtime.config_reload_interval_ms` | 配置热加载检查周期，最小 500ms |
| `screenshot.enabled` | 是否在告警打开时保存截图 |
| `screenshot.jpeg_quality` | JPEG 质量 1–100 |
| `screenshot.max_age_ms` | 截图最长保留时间 |
| `screenshot.max_bytes` | 截图目录硬配额；超限时淘汰最旧图片，可能包括尚未同步的图片 |

## camera_config.json

- `cameras[].source.type`: `mock`、`rtsp`、`usb`、`file`；其中 `file` 用于本地视频回放测试。
- `cameras[].rois[].polygon`: 至少三个归一化 `[x,y]` 点；
- ROI 按摄像头独立命名，`camera_id/roi_id` 是告警事件唯一键的一部分；
- 当前 ROI 评估使用检测框中心点落入多边形的方式。

## alarm_config.json

| 字段 | 说明 |
|---|---|
| `confirm_ms` | 空位持续多久后告警 |
| `recover_ms` | 恢复正常持续多久后关闭 incident |
| `alarm_cooldown_ms` | 关闭后再次告警的最小间隔 |
| `min_confidence` | 低于该值的观测视为 UNKNOWN |
| `unknown_reset_ms` | 持续未知多久取消 SUSPECT |

`overrides` 使用 `camera_id/roi_id` 作为 key，支持局部覆盖默认策略；覆盖项会自动继承未填写的默认字段。

## backend_config.json

- `backend_type`: `mock`、`onnx`、`rknn`、`cann`；
- `manifest_path`: 模型清单路径；硬件 profile 默认开启 `strict_manifest`；
- `class_names`: 当前约定包含 `product` 和 `empty_slot`；
- `input`: 尺寸、layout、颜色顺序、归一化参数；
- `postprocess`: 置信度、IoU、最大检测数；
- `options`: 后端专有参数，例如 ONNX providers、RKNN core mask、CANN adapter module。
- Mock 后端在图像源没有逐帧检测元数据时，可通过
  `options.synthetic_detections` 注入固定测试检测框，或通过
  `options.synthetic_cycle` 按 `duration_ms` 周期切换检测结果。两项只用于
  RTSP/OpenCV 软件在环测试，不得用于准确率验收。

## scheduler_config.json

当前实现是准入控制，不是硬件抢占。高优先级检测调用始终可提交；低优先级任务在 NPU、内存、磁盘或队列阈值超限时被拒绝。

| 字段 | 说明 |
|---|---|
| `camera_queue_size` | 每路摄像头最新帧队列上限；超限丢弃最旧帧 |
| `resource_probe_interval_ms` | 资源探针刷新周期 |
| `high_priority_queue_size` | 高优先级任务预留上限 |
| `low_priority_queue_size` | 低优先级任务队列上限 |

`npu_util=null` 表示运行时没有可用的 NPU 负载探针。当前不伪造该指标，接入厂商 API 后才能做真实 NPU 阈值控制。

## mqtt_config.json

- 默认关闭；
- `username_env`/`password_env` 从环境变量读取；
- `outbox_ttl_ms`：超过 TTL 的事件不再逐条补发，而是合并成一条状态摘要；
- `summary_topic`：离线摘要发布主题；
- `outbox_retention_ms`：已发送和已过期 outbox 记录的保留周期；
- `tls_enabled`：启用 TLS；
- `ca_certs`：CA 证书路径；
- `certfile` / `keyfile`：客户端证书和私钥，成对配置即启用 mTLS；
- `tls_insecure`：是否跳过主机名校验，生产环境必须保持 `false`；
- 事件先进入 SQLite outbox，连接成功后才标记已发送。

## ops_config.json

- `state_dir`: 快照与发布状态目录；
- `require_signed_release`: 默认开启；
- `healthcheck_timeout_ms`: 发布健康检查超时；
- `allowed_release_hosts`: 预留的发布来源白名单。
