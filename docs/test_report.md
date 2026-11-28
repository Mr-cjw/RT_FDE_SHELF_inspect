# 测试报告

> 当前只记录软件单元/集成测试。硬件性能与精度数据尚未实测，不得把下列测试结果当作模型验收结果。


## 2026-11-28 GitHub Actions 交付流水线

- Workflow：`ci`，成功运行 `46154655825`
- 运行地址：https://github.com/Mr-cjw/RT_FDE_SHELF_inspect/actions/runs/46154655825
- `test (3.11)`：通过
- `test (3.12)`：通过，包含 Ruff、92 项测试、ONNX Runtime 契约和 CLI smoke
- `mqtt`：通过，包含真实 Mosquitto 发布/订阅和 TLS/mTLS smoke
- `container`：通过，包含 Compose 配置、镜像构建、`/readyz`/看板 smoke、
  签名离线包生成、SHA256 与 Ed25519 验签
- Artifact：`rt-fde-shelf-inspect-offline-25`，约 `166621463` 字节
- CI 使用每次运行临时生成的 Ed25519 密钥；该密钥只用于验证流水线，不是生产信任根

## 2026-11-28 2/4 路 RTSP、MQTT 补发与故障注入

- 2 路：90 秒，aggregate `9.741 FPS`，cam-01 `5.011 FPS`，cam-02 `4.730 FPS`
- 4 路：240 秒，`4019` 帧，aggregate `19.394 FPS`，单路约 `4.689–5.001 FPS`
- 2 路/4 路 `/readyz` 采样均为 100% ready；4 路最大队列深度 1
- 4 路容器内存峰值 `110694 KiB`；2 路 `76615 KiB`
- MQTT 断线：2 路场景累积 2 个事件，4 路场景累积 4 个事件；恢复 broker 后
  backfill 覆盖全部摄像头，outbox pending 最终为 0
- 截图硬配额：配置 `102400` 字节；4 路场景 `146` 个 alarm event 最终只保留
  `4` 张截图，磁盘 `102351` 字节，配额淘汰生效
- 进程重启：4 路场景重启前 6 个 incident、重启后 6 个，ready 恢复约 `5302 ms`
- 服务退出码均为 0
- 边界：合成 VP8 流和 Mock 检测周期注入，不是 YOLO 精度、真实摄像头画质或 NPU 性能数据

## 2026-11-28 合成 RTSP 30 分钟软件闭环

- 环境：Docker 镜像内 Python 3.12、OpenCV、GStreamer RTSP Server 1.28.2、Mosquitto 2
- 链路：合成 VP8 RTSP → OpenCV 解码 → Mock 检测注入 → 时序状态机 → JPEG 截图
  → SQLite incident/outbox → Mosquitto → 只读 API
- 时长：`1800` 秒，30 秒采样一次，共 `49` 个采样点
- 帧数：`8946`，服务正常退出，`/readyz` 采样 `49/49` 为 ready
- 事件：生成 `1` 个 incident、`1` 张可解码的 `640×480` JPEG 截图、MQTT 收到
  `incident_opened`，outbox pending 为 `0`
- 断流恢复：停止 RTSP 源后 `4031 ms` 检测到不 ready；重启后 `9110 ms` 恢复，
  camera `reconnects=1`
- 容器内存：`60876–63047 KiB`，中位数 `61962 KiB`；最大采集队列深度 `1`
- 结论：验证了无硬件条件下的 RTSP 采集、状态机、截图、持久化、MQTT 和 API 软件链路
- 签名离线包：160 MiB，56 个文件 SHA256 通过，Ed25519 验签通过
- 边界：检测框由 Mock 注入，不能作为 YOLO 精度、真实摄像头画质、NPU 性能或门店验收证据

## 2026-11-28 真实 Compose 升级与自动回滚演练

- 环境：Docker Engine + Docker Compose v5.8.1，本机 x86_64
- 方式：`scripts/rehearse_compose_update.py` 构建真实镜像、生成 Ed25519 签名 release、
  启动本地 HTTP 下载源和 Compose 服务，再通过 `DeviceUpdateAgent` 完成更新
- 健康升级：`0.1.1-rehearsal` 约 `1981 ms` 切换并恢复 `/readyz`
- 故障注入：`0.1.2-rehearsal` 使用错误 API 端口，健康检查失败
- 自动回滚：故障注入到旧版本恢复约 `29977 ms`，包含配置的 25 秒健康等待窗口
- 回滚后 `current` 指向健康版本，`.env` 镜像 tag 恢复，`/readyz` config hash 与升级前一致
- 回滚命令失败会明确报错，不再把“回滚失败”误报成“已回滚”
- 签名离线包重新生成并验证：160 MiB，53 个文件 SHA256 通过，Ed25519 验签通过
- 结论：验证了软件级容器更新和恢复链路；不计入目标硬件升级 SLA，也未验证数据库迁移失败场景

## 2026-11-28 Sprint 5 控制面与设备更新执行记录

- 测试收集：`92 tests`
- 全部测试覆盖通过：91 项 broker/本地测试 + 1 项 ONNX Runtime 契约测试（分环境执行）
- 本机 Python 3.14：`90 passed, 2 skipped`
- 控制面：
  - 管理端只读看板
  - admin/operator/viewer 三角色 token
  - viewer 只读、operator 设备和 rollout 管理、release 发布仅 admin
  - operator 提交 release 进入 pending_approval
  - admin 审批/拒绝 release，审批前 rollout 被阻断
  - 命名 admin 身份、双人审批和同一审批人重复审批去重
  - 审批组隔离、审批截止时间、提交人撤回和过期状态
  - 双人审批容器 smoke：operator 提交、alice 审批、bob 审批、rollout 创建
  - 控制面 schema v2 → v6 增量迁移，旧 release 自动视为 approved
  - 本地用户密码使用 PBKDF2 哈希，会话 token 哈希存储
  - 登录、会话访问、退出、过期和登录限速
  - 本地用户 CLI 创建/禁用
  - 看板设备注册、release 提交、审批/拒绝、撤回和 rollout 表单
  - 管理端注册设备并发放一次性 device token
  - token 哈希落库，不保存明文
  - 重复注册轮换 token，旧 token 立即失效
  - 设备心跳、版本变化、撤销和审计查询
  - Ed25519 release manifest 验签和 ring rollout 分配
  - Docker 容器内控制面健康、注册和审计 smoke test 通过
- 设备更新链：
  - 签名 release 函数下载
  - manifest SHA256/Ed25519 校验
  - tar 路径穿越、符号链接和大小上限保护
  - staging 与 `current` 原子切换
  - 健康检查失败恢复旧版本
  - 失败版本可重新下载重试
- 容器级更新 hook：
  - 签名 release 内镜像 tar 加载
  - `.env` image/config/weights 原子更新
  - Docker Compose force-recreate
  - 健康检查、环境备份和旧版本回滚
- 常驻更新 agent：
  - 周期轮询和 stop event
  - 成功周期重置 backoff
  - 失败指数退避
  - 健康状态心跳和更新后版本回报
  - 单流和多段 HTTP Range 断点续传
  - 并行分块下载、Range 降级和带宽限速
  - 控制面注册 → 签名发布 → 灰度 → 设备下载 → 切换 → 心跳的端到端测试
- 灰度：
  - ring + stable hash 百分比分桶
  - percentage=0 不分配，100 全量分配
- 设备证书：
  - 本地 CA 初始化
  - clientAuth 证书签发
  - 同设备证书轮换旧 serial 进入 CRL
  - 撤销后 CRL 包含新 serial
  - 容器内 `cert init-ca/issue/status/revoke` 通过
- Ruff：通过
- 待补：证书在线续期、SSO/细粒度 RBAC、目标硬件验收

## 2026-11-28 Sprint 5 自动化执行记录

- 测试收集：`58 tests`
- 完整环境（Python 3.12 + ONNX Runtime + Mosquitto）：`58 passed`
- 本机 Python 3.14：`56 passed, 2 skipped`（缺少 ONNX Runtime 和默认 broker 地址）
- MQTT TLS/mTLS：临时 CA、服务端证书和客户端证书下真实发布/订阅通过
- 签名发布包：Ed25519 `manifest.json` 生成和镜像内验签通过；51 个文件校验成功
- 安装器安全：签名包缺少公钥时拒绝安装
- 配置热加载：
  - alarm/scheduler/截图质量与配额热加载测试通过
  - 摄像头、backend、MQTT、API、runtime 和 camera_queue_size 变更被拒绝
  - 配置错误不影响当前服务运行
  - 运行中的服务修改 alarm 配置后，`/readyz` 的 config_hash 和
    `config_reload.last_success_at_ms` 发生变化，`last_error=null`
- 内置看板：`GET /` 返回离线 HTML，API 鉴权页面和自动刷新脚本纳入服务端
- Docker 最终镜像：`/healthz`、`/readyz`、`/` 看板均通过；schema v2、队列和热加载状态可见
- 签名离线包：`160 MiB`，`SHA256SUMS` 和 Ed25519 manifest 均校验通过

## 2026-11-28 Sprint 2 自动化执行记录

- 测试收集：`52 tests`
- 完整环境（Python 3.12 + ONNX Runtime + Mosquitto）：`52 passed`
- 本机 Python 3.14：`50 passed, 2 skipped`
  - 跳过 ONNX 契约测试（本机无 ONNX Runtime）
  - 跳过 MQTT broker 集成测试（默认未设置 broker 地址）
- ONNX 合成模型契约测试：已在 Python 3.12 + ONNX Runtime 容器中通过
- MQTT 真实 broker：
  - Eclipse Mosquitto 2.1.4
  - Paho QoS 1 发布/订阅通过
  - 断网阶段发布会失败并保留 outbox
  - 启动 broker 后下一次处理成功补发，event_id 一致
- 多路运行时：
  - 两路 Mock 摄像头启动、采集、轮询推理和清理通过
  - 有界队列丢最旧帧、轮询公平性通过
- SQLite：
  - schema v1 → v2 迁移通过
  - outbox 过期合并摘要、摘要不递归合并、发送后保留清理通过
- Ruff：发现并修复 1 个未使用导入，最终检查通过
- Docker 镜像：构建成功，容器 `/healthz`、`/readyz` 正常；返回 schema v2、摄像头队列和资源指标
- 离线包：`159 MiB`，内部 `SHA256SUMS` 校验通过，包含镜像、weights、Dockerfile、测试 broker 配置和安装/健康/备份/日志脚本
- 待补：真实 2/4 路摄像头吞吐、真实摄像头 30 分钟持续浸泡、真实模型精度和 RK3588/310B 数据

## 2026-11-28 Sprint 1 自动化执行记录

- 全量测试：`42 passed`
- 说明：测试在 Python 3.12 容器中安装 `.[dev]` 后执行，包含 ONNX Runtime 契约测试
- 本地 Python 3.14：`41 passed, 1 skipped`（本机未安装 ONNX Runtime）
- Ruff 静态检查：通过
- Docker 镜像：包含 ONNX Runtime、OpenCV、MQTT 和 crypto extras，构建成功；镜像约 663 MiB
- 容器 smoke test：`/healthz`、`/readyz` 正常，摄像头健康字段可见
- 离线包：`159 MiB`，内部 `SHA256SUMS` 校验通过，包含模型清单模板、weights 挂载目录和全部运维脚本
- 浸泡测试入口：Mock 5 秒快速验证通过（`5 samples`，进程正常退出，最大 RSS 约 29 MiB）
- ONNX 契约测试：使用运行时生成的常量输出 YOLO ONNX 模型，验证预处理、输出转置、NMS 输入和 Detection 契约
- 新增验证：
  - 模型清单版本/格式/类别/输入尺寸/SHA256；
  - RTSP/USB 断线退避重连状态机；
  - 告警截图文件、SQLite 图片索引和事件关联；
  - 摄像头连接状态对 `/readyz` 的影响；
  - `file` 视频回放源和 OpenCV 画面读取；
  - 截图硬磁盘配额清理。
- 未执行：真实 YOLO 权重、真实摄像头 30 分钟浸泡、RK3588、昇腾 310B、VLM 延迟

## 2026-11-27 软件基线记录

- 日期：2026-11-27
- Python：3.14.4（本地）/ 3.12（Docker 镜像）
- 单元与接口测试：29 passed（当时基线）
- 静态检查：ruff passed
- Docker 镜像：`docker build -f docker/Dockerfile -t rt-fde-shelf-inspect:test .` 成功
- 容器 smoke test：Mock 后端启动成功，`/healthz` 与 `/readyz` 返回正常
- 离线包：`package_offline.sh` 生成 49 MiB 发布包，内部 `SHA256SUMS` 校验通过
- 未执行：Docker Compose 启动（当前执行环境未安装 Compose 插件）
- 未执行：RK3588、昇腾 310B、真实摄像头、真实 YOLO/VLM 模型
- 已知限制：当前 runtime 为单线程顺序读取多路视频源，尚未做多路吞吐和公平性优化

## 软件测试

执行：

```bash
./scripts/check.sh
```

覆盖范围：

- 配置解析、profile 合并、JSON Schema 和重复 ID 拒绝；
- 模型清单版本、格式、类别、输入尺寸和 SHA256；
- 状态机短抖动、告警确认、恢复确认、冷却、未知观测和低置信度；
- ROI 中心点判定；
- 资源准入；
- SQLite 事件、outbox 退避、在线备份和图片配额；
- 告警截图与事件关联；
- RTSP/USB 断线退避重连；
- ONNX 后端合成模型契约测试；
- 发布清单哈希、路径逃逸和健康检查回滚；
- API token 鉴权和 `/readyz` 摄像头健康；
- VLM JSON 输出校验；
- CLI check/demo。

## 待补实测

| 项目 | 测量条件 | 目标/结论 |
|---|---|---|
| 单路检测 FPS | 指定硬件/分辨率/模型，持续 30 分钟 | 待测 |
| 告警端到端 p95 | 空位出现到 MQTT/HTTP 落库，含 confirm_ms | 待测 |
| 事件级召回率 | 固定盲测集，缺货 incident 口径 | 待测 |
| 事件级误报率 | 正常货架小时或相机日口径 | 待测 |
| 多路并发 | 2/4/8 路，记录降帧与丢弃策略 | 待测 |
| 持续稳定性 | 连续 8 小时/24 小时，无 OOM、磁盘打满 | 待测 |
| VLM 延迟 | 模型版本、图片分辨率、输出 token 数、是否冷启动 | 待测 |
| 目标硬件升级回滚 | 失败注入、恢复时间、数据完整性 | 软件 Compose 演练已通过，目标硬件待测 |

## 测试环境模板

- 硬件型号/序列号：
- OS/内核：
- 驱动/Runtime 版本：
- 模型/配置哈希：
- 摄像头型号、分辨率、编码：
- 数据集/场景和样本量：
- 测试日期与执行人：
