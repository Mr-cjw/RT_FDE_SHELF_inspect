# RT_FDE_SHELF_inspect

![CI](https://github.com/Mr-cjw/RT_FDE_SHELF_inspect/actions/workflows/ci.yml/badge.svg)

面向便利店/生鲜门店试点的边缘货架巡检 **FDE 交付套件**。项目重点不是堆叠模型指标，而是把检测主链路、硬件抽象、离线事件队列、配置校验、可观测性和升级回滚边界做成可演进的工程底座。

> 当前版本是 **可运行的 MVP / 试点演示版**，不是已经完成三硬件量产验证的交付系统。能力状态见下方矩阵；未实测的指标不会写成已达标。

## 当前能力状态

| 能力 | 状态 | 说明 |
|---|---|---|
| 配置加载与校验 | 已实现 | JSON 配置、环境变量、profile 合并、ROI 与阈值检查 |
| 推理抽象层 | 已实现 | `mock / onnx / rknn / cann` 工厂与统一 Detection 契约 |
| Mock 推理链路 | 已实现 | 无模型即可跑通 ROI → 状态机 → SQLite → outbox |
| ONNX YOLOv8 适配 | 合成模型契约测试通过，真实模型未验证 | 需要安装 `.[onnx]` 并提供模型文件与模型清单 |
| RK3588 RKNN 适配 | 适配器已实现，未实机验证 | 需要目标板、RKNN Runtime 和 `.rknn` 模型 |
| 昇腾 CANN 适配 | 接口已实现，待厂商适配 | 通过 `adapter_module` 注入 OM 执行实现 |
| 时序状态机 | 已实现并单测 | 时间窗确认、恢复确认、冷却、低置信度保护 |
| SQLite 事件与 outbox | 已实现并单测 | WAL、幂等事件 ID、失败退避、在线备份 |
| 资源准入控制 | 已实现并单测 | 保障高优先级任务，低优先级按阈值拒绝 |
| 健康检查 API | 已实现 | `/healthz`、`/readyz`、事件查询、摄像头健康状态 |
| 告警截图与配额 | 已实现并单测 | 告警截图、SQLite 图片索引、按 TTL/配额清理 |
| 模型清单校验 | 已实现并单测 | 版本、格式、类别、输入尺寸和 SHA256 校验 |
| 视频接入 | Mock + 重连封装已实现 | RTSP/USB 断线退避重连已有单测；真实摄像头网络稳定性仍需现场验证 |
| RTSP 软件在环闭环 | 已实现并实测 | 30 分钟合成 VP8 RTSP → OpenCV → 状态机 → 截图/SQLite/MQTT/API；含断流恢复，不代表真实模型/画质验收 |
| 多路与故障注入 | 已实现并实测 | 2/4 路合成 RTSP、MQTT 断线补发、截图磁盘配额、进程重启数据保留 |
| 多路采集调度 | 已实现并单测 | 每路独立采集、有界最新帧队列、轮询推理和丢帧指标；实机吞吐待测 |
| 配置热加载 | 已实现并单测 | alarm、scheduler、截图质量/配额可热加载；摄像头/模型/MQTT 变更要求重启 |
| MQTT 离线 outbox | 已实现并集成测试 | TTL 合并摘要、失败退避、TLS/mTLS 和发送后清理 |
| VLM 协同 | 边界与 JSON 校验已实现 | 不内置 VLM 模型，默认关闭 |
| Docker MVP | 已实现 | 单服务、只读根文件系统、健康检查 |
| 签名发布包校验 | 已实现并实测 | Ed25519 签名、SHA256 清单、安装器验签、路径穿越防护 |
| 中心控制面 MVP | 已实现并单测 | 设备注册/撤销、双人审批、ring/百分比灰度、本地用户角色和写操作看板 |
| 设备证书生命周期 | 已实现并单测 | 本地 CA、客户端证书签发/轮换/撤销和 CRL |
| 设备自动更新 MVP | 已实现并单测 | 控制面分配、签名包下载、安全解包、原子切换、健康钩子和失败回滚 |
| 容器级更新 Hook | 已实现并实测 | Docker load、Compose recreate、ready 检查、env 备份和旧镜像回滚 |
| 常驻 OTA 服务 | 已实现并可单测 | 周期轮询、抖动/退避、Range 断点续传、下载验签、自动更新和回滚 |
| 并行分块下载 | 已实现并单测 | 支持多段 Range、分块断点续传和带宽限速，不支持 Range 时自动降级 |
| Compose 升级回滚演练 | 已实测 | 真实 Docker Compose 下完成健康升级、故障注入和自动恢复；不是目标硬件性能验收 |
| 内置只读看板 | 已实现 | 浏览器访问 `/`，支持 token 输入、自动刷新、摄像头/资源/事件展示 |
| Node-RED 看板 | 未实现 | 内置看板已覆盖最小运维视图，Node-RED 可作为后续扩展 |

## 1. 业务问题与边界

门店边缘巡检需要同时面对：

- RK3588、昇腾等异构硬件和不同 Runtime；
- 摄像头、网络、磁盘和 NPU 资源的现场不确定性；
- 商品/SKU 变化导致的模型迭代压力；
- 断网、重启、升级失败等运维问题；
- 顾客遮挡、光线变化、相机抖动造成的误报；
- 顾客影像、截图和难例数据的隐私约束。

本项目只承诺已经由代码和测试保证的边界：

1. 业务层只依赖统一的检测结果，不直接依赖厂商 SDK；
2. 明确的“空位”观测才进入状态机，推理失败或相机离线不等同于缺货；
3. 告警事件先本地落库，再进入 outbox 发送；
4. 低优先级任务在资源紧张时被拒绝，不伪装成硬件抢占；
5. 模型、配置和版本信息随事件持久化，便于现场追溯。

以下内容仍属于待验证或后续范围：

- 多 SKU 排面合规、错误商品识别、价签识别；
- 三硬件统一“即插即用”；
- 边缘 VLM 延迟和准确率承诺；
- 企业微信/飞书断网推送；
- 生产级中心化 OTA、授权远程抓拍和中心化多门店管理；
- 多路摄像头已改为独立采集线程和轮询推理，但真实 2/4 路 FPS、丢帧率和公平性仍需目标硬件实测。

## 2. 实际架构

```text
Mock / RTSP / USB / File Camera
        │
        ▼
Camera Workers ──► bounded latest-frame queues ──► round-robin inference
        │                    │
        │                    └─ drop oldest frame under backlog
        ▼
Inference Backend ──► Detection[]
  │ mock                 │
  │ ONNX                 └─ normalized xyxy + class + confidence
  │ RKNN
  │ CANN adapter
                  ▼
ROI Evaluator ──► per-ROI occupied / empty / unknown
        │
        ▼
Timestamp State Machine
NORMAL → SUSPECT → ALARM → RECOVERING → NORMAL
        │
        ▼
SQLite (WAL) ──► alarm_events / incidents
        └──────► outbox ──► MQTT (optional)
        │
        ▼
Read-only HTTP API / future dashboard
```

### 关键设计约束

- **只把显式观测送入状态机**：没有检测框、推理异常、相机断流时使用 `UNKNOWN`，不会直接触发缺货告警。
- **时间窗优先于帧数**：设备 FPS 会波动，确认/恢复窗口使用毫秒。
- **事件不可变**：每次告警开关生成独立 `event_id`，MQTT 消费端可以幂等去重。
- **背压可见**：每路队列有深度和丢帧计数；超过 TTL 的离线事件合并为状态摘要，不再逐条补发。
- **单一写者**：多个容器不应直接写同一个 SQLite；后续扩容应由存储服务统一持有数据库。
- **调度是准入控制**：当前实现不声称能进行 NPU 硬件级抢占。

## 3. 快速启动（不上硬件）

要求 Python 3.10+。

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
shelf-inspect check
shelf-inspect demo
```

Demo 会验证：

- 1 秒空位不会告警；
- 持续空位只打开一个 incident；
- 持续恢复后关闭同一个 incident；
- 事件写入 SQLite 和 outbox。

启动持续运行的服务：

```bash
shelf-inspect serve
# 浏览器打开 http://127.0.0.1:8080/
curl http://127.0.0.1:8080/healthz
curl http://127.0.0.1:8080/api/v1/incidents
```

默认 API 仅监听 `127.0.0.1`，适合本机调试。绑定非回环地址时必须设置 `SHELF_API_TOKEN`，否则服务拒绝启动。

## 4. Docker 启动

当前 Docker 配置默认使用 Mock 后端，主要用于验证编排、持久化和健康检查，不代表真实模型性能。

```bash
cp .env.example .env
# 修改 .env 中的 token、MQTT 凭据，并将 SHELF_UID/SHELF_GID
# 设置为 ./data 所有者的 uid/gid（可通过 id -u / id -g 获取）
mkdir -p data
docker compose --env-file .env -f docker/docker-compose.yml up -d --build
docker compose --env-file .env -f docker/docker-compose.yml ps
curl http://127.0.0.1:8080/healthz
```

说明：

- Compose 使用 Linux `host` 网络，方便边缘设备上的本地 API 和后续 MQTT 接入；
- 镜像包含 ONNX Runtime、OpenCV、MQTT 和签名校验依赖；
- `weights/` 以只读方式挂载，真实模型和模型清单必须一起提供；
- 根文件系统只读，`data/` 是唯一应用持久目录；
- `SHELF_API_TOKEN` 为空时，仅允许回环地址访问；
- 默认 MQTT 关闭，避免把匿名 broker 暴露在门店网络；
- 生产发布包用 `SHELF_RELEASE_PRIVATE_KEY` 签名，安装时通过
  `SHELF_RELEASE_PUBLIC_KEY` 验签；私钥不得随包分发。

## 5. ONNX 后端

安装可选依赖并准备 YOLOv8 ONNX 模型：

```bash
pip install -e '.[onnx]'
shelf-inspect check --profile onnx_pc --load-backend
shelf-inspect serve --profile onnx_pc
```

需要特别确认：

- 模型输出布局与 `config/backend_config.json` 的 `class_names` 一致；
- 输入尺寸、归一化、颜色顺序、NMS 阈值与导出模型一致；
- 必须通过后端契约测试后才能上线；
- 导出脚本依赖团队自行审核的 Ultralytics 版本，未加入默认依赖；
- 模型文件不进入 Git，放在 `weights/` 或挂载目录；
- 先复制 `weights/model_manifest.example.json`，填写真实版本和 SHA256；
- 硬件 profile 默认启用 `strict_manifest=true`，清单不匹配会拒绝启动。

导出示例：

```bash
python scripts/export_yolo_onnx.py \
  --weights /path/to/shelf.pt \
  --output weights/shelf.onnx \
  --manifest weights/shelf-model.json \
  --model-version shelf-yolov8n-2026.11.28 \
  --license to-be-reviewed
```

## 6. RKNN / CANN 状态

RK3588 适配器使用 `rknn-toolkit-lite2` 的 `RKNNLite`，但当前仓库**没有目标板实测记录**。必须完成：

- 驱动和 Runtime 版本匹配；
- `.rknn` 模型转换与算子检查；
- `/dev/rknpu` 设备挂载和权限；
- 真实相机、真实货架数据上的精度和稳定性测试。

CANN 后端不会伪造通用 Python 推理实现。它的 `adapter_module` 必须由集成商提供，模块暴露：

```python
def create_backend(config) -> BaseInfer:
    ...
```

未提供适配模块时，启动会明确失败，而不是静默返回空检测。

## 7. 配置

主要配置位于 `config/`：

| 文件 | 内容 |
|---|---|
| `app_config.json` | 站点、数据目录、API、心跳 |
| `camera_config.json` | 摄像头、FPS、ROI 多边形 |
| `alarm_config.json` | 确认/恢复/冷却/置信度 |
| `backend_config.json` | 后端、模型、预处理、后处理 |
| `scheduler_config.json` | 资源阈值和队列上限 |
| `mqtt_config.json` | broker、凭据环境变量、QoS |
| `ops_config.json` | 发布包和快照策略 |

截图、保留周期和磁盘配额配置在 `app_config.json` 的 `screenshot` 节；模型清单通过 `backend_config.json` / profile 的 `manifest_path` 指定。

- ROI 使用归一化坐标；
- 密钥和密码通过环境变量注入；
- 修改配置后先执行 `shelf-inspect check`；
- 周期热加载仅支持 alarm、scheduler（不含 camera_queue_size）和截图质量/配额；摄像头、模型、MQTT、API、运行时周期变更要求重启；
- JSON Schema 位于 `config/schemas/`，详细字段见 `docs/config_reference.md`。

## 8. 测试与验证

```bash
./scripts/check.sh
```

当前自动化测试共 92 项。ONNX 契约测试需要 ONNX Runtime；MQTT 集成测试需要设置 `SHELF_MQTT_TEST_HOST`。测试覆盖：

- 配置解析、profile 合并和 JSON Schema；
- 状态机短抖动、确认、恢复、冷却、未知观测和低置信度；
- ROI 判定；
- 调度准入；
- SQLite 事件、outbox 退避、备份和图片配额；
- 告警截图、图片索引和事件关联；
- RTSP/USB 断线退避重连；
- 合成 RTSP 视频源、真实 OpenCV 解码、Mock 检测注入、截图、MQTT 和 API 端到端链路；
- 2/4 路合成 RTSP 并发、MQTT 断线补发、截图硬配额和重启数据保留；
- 多路采集线程、有界队列、轮询公平性和丢帧指标；
- SQLite v1→v2 outbox 迁移、TTL 合并和发送后清理；
- 本地 Mosquitto 真实发布/订阅及 TLS/mTLS 集成测试；
- 断网 outbox 失败后联网补发实机演练；
- 可用 `./scripts/mqtt_smoke.sh` 启动临时 broker 并执行集成测试；
- ONNX 合成模型契约测试；
- 模型清单版本/SHA256 校验；
- MQTT TLS/mTLS、离线补发与 TTL 摘要；
- Ed25519 签名包生成和安装器验签；
- 配置热加载和需要重启的变更保护；
- 内置看板 HTML 和 API 鉴权；
- 控制面设备注册、token 哈希、撤销、心跳、ring/百分比灰度和审计；
- 设备更新下载、签名校验、安全解包、健康检查和回滚；
- 真实 Docker Compose 健康升级、故障注入和自动回滚演练；
- X.509 客户端证书签发、轮换、撤销和 CRL；
- 发布清单哈希与失败回滚；
- API 鉴权；
- VLM 输出 JSON 字段校验；
- CLI demo 和 check。

**尚未完成**：真实 YOLO 模型精度、真实摄像头 30 分钟浸泡、2/4 路真实吞吐、RK3588/310B FPS、8 小时稳定性、VLM 延迟、三硬件迁移测试。`scripts/soak_test.sh`、`scripts/rtsp_e2e_soak.py` 和 `scripts/multi_rtsp_fault_soak.py` 分别提供 Mock/ONNX、单路 RTSP 与多路故障注入入口。详见 `docs/test_report.md`。

## 9. 目录结构

```text
config/                 外置配置、硬件 profile、JSON Schema
src/shelf_inspect/
  capture/              视频源
  infer_backend/        推理抽象层和各后端适配器
  detector/             ROI 评估和时序状态机
  scheduler/            资源准入控制
  storage/              SQLite 事件、outbox、图片索引
  mqtt_client/          MQTT 发送和 outbox worker
  ops_agent/            发布清单校验、快照和原子切换
  vlm_agent/            可选 VLM 任务边界
  api/                  只读健康与事件 API
docker/                 Dockerfile 和 Compose
scripts/                preflight、检查、备份、离线安装脚本
docs/                   部署、排障、升级、验收和安全文档
tests/                  单元与接口测试
weights/                模型文件目录，不提交二进制
datasets/               数据集说明，不存放原图
```

## 10. 安全、隐私与许可

- MQTT 和本地设备证书已支持签发、轮换和撤销；生产环境仍需补齐中心化自动续期、吊销分发和密钥托管；
- API 查询需要 token 时通过 `Authorization: Bearer ...`；
- 截图、日志和难例可能包含顾客影像，必须配置保留周期、访问审计和隐私审查；
- 不建议在门店网络暴露 Docker、Node-RED 管理端口或匿名 MQTT；
- YOLOv8/Ultralytics 通常涉及 AGPL-3.0，闭源商业交付前必须核对具体版本许可证并取得必要授权；
- 第三方模型、CANN/RKNN Runtime 和权重文件分别有独立许可，详见 `THIRD_PARTY_NOTICES.md`；
- 当前仓库是试点/POC 工程，不应直接宣传为量产系统。

## 11. 文档

- [部署手册](docs/deploy.md)
- [配置参考](docs/config_reference.md)
- [故障排查](docs/trouble_shoot.md)
- [升级与回滚](docs/upgrade_rollback.md)
- [测试报告模板](docs/test_report.md)
- [现场验收清单](docs/acceptance_checklist.md)
- [安全与隐私](docs/security_privacy.md)
- [HTTP API](docs/api.md)
- [现场调研表](docs/site_survey.md)
- [模型卡模板](docs/model_card.md)
- [内置看板说明](dashboard/README.md)
- [最小中心控制面](docs/control_plane.md)
- [设备证书生命周期](docs/device_certificates.md)
- [容器级更新 Hook](docs/container_update.md)
- [交付路线图](docs/roadmap.md)

## 12. 许可证

项目代码使用 MIT License。模型、数据集、YOLO 框架、NPU Runtime 和第三方镜像的许可证需要单独审核，MIT 不代表这些资产也可商用分发。
