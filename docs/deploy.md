# 部署手册

## 1. 适用范围

当前仓库提供可运行的 Mock/ONNX 业务基线，以及 RKNN/CANN 的适配器边界。硬件后端只有在目标设备完成预检、模型转换和验收测试后，才能声明“支持”。

## 2. 前置条件

- Linux，推荐 Ubuntu 22.04/24.04；
- Docker Engine + Docker Compose Plugin；
- 至少 4 GiB 内存、8 GiB 可用磁盘；实际规格以模型和摄像头数量实测为准；
- 摄像头通过 RTSP/USB 可达；
- 设备时间已同步，否则事件时间戳和排查记录会失真。

## 3. PC 验证

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
./scripts/check.sh
```

启动 Mock 服务：

```bash
shelf-inspect serve
curl http://127.0.0.1:8080/healthz
```

## 4. Docker 验证

```bash
cp .env.example .env
# 修改 SHELF_API_TOKEN 和 MQTT 凭据
sed -i "s/^SHELF_UID=.*/SHELF_UID=$(id -u)/" .env
sed -i "s/^SHELF_GID=.*/SHELF_GID=$(id -g)/" .env
mkdir -p data
docker compose --env-file .env -f docker/docker-compose.yml up -d --build
docker compose --env-file .env -f docker/docker-compose.yml ps
set -a
. ./.env
set +a
curl http://127.0.0.1:8080/readyz \
  -H "Authorization: Bearer $SHELF_API_TOKEN"
```

当前 Compose 使用 host 网络和只读根文件系统。数据写入 `./data/`。
浏览器打开 `http://127.0.0.1:8080/` 可查看内置只读看板；启用 token 时在页面中输入 token。

## 5. 模型准备与校验

```bash
cp weights/model_manifest.example.json weights/shelf-model.json
python scripts/export_yolo_onnx.py \
  --weights /path/to/shelf.pt \
  --output weights/shelf.onnx \
  --manifest weights/shelf-model.json \
  --model-version shelf-yolov8n-2026.11.28 \
  --license to-be-reviewed
shelf-inspect check --profile onnx_pc --load-backend
```

`onnx_pc`、`rk3588` 和 `ascend310b` profile 默认启用严格模型清单校验。模型版本、格式、类别表、输入尺寸或 SHA256 不一致时，后端拒绝加载。

运行时可热加载 `alarm_config.json`、`scheduler_config.json` 中的阈值和
`screenshot` 的质量/保留参数。摄像头、模型、MQTT、API 或
`camera_queue_size` 变更会拒绝热加载，必须重启服务。失败原因会出现在
`/readyz` 的 `config_reload.last_error`。

## 6. 摄像头配置

1. 在 `config/camera_config.json` 中设置 `source.type` 为 `rtsp` 或 `usb`；
2. RTSP 密码建议使用环境变量占位符，不写入 Git；
3. 在画面中按归一化坐标绘制 ROI 多边形；
4. 执行 `shelf-inspect check`；
5. 启动后用 `/readyz` 检查首帧心跳。

```json
{
  "type": "rtsp",
  "uri": "rtsp://user:${RTSP_PASSWORD}@192.168.1.20/stream1"
}
```

无摄像头时可使用本地视频回放：

```json
{
  "type": "file",
  "uri": "/data/samples/shelf-demo.mp4"
}
```

## 7. 后端切换

```bash
# PC ONNX
shelf-inspect check --profile onnx_pc --load-backend

# RK3588
shelf-inspect check --profile rk3588 --load-backend

# 昇腾，需要集成商提供 adapter_module
shelf-inspect check --profile ascend310b --load-backend
```

`backend_type` 只是选择适配器，不代表驱动、模型和镜像可以无感迁移。切换前必须核对：

- CPU 架构；
- Runtime/Toolkit 版本；
- 模型格式；
- 设备节点和容器挂载；
- 预处理/后处理契约；
- 目标硬件实测记录。

## 8. 离线安装包

`scripts/package_offline.sh` 生成包含镜像、配置、脚本和文档的发布包。发布与安装必须使用同一版本，并在 `SHA256SUMS` 校验通过后加载镜像。

```bash
SHELF_RELEASE_PRIVATE_KEY=/secure/release-private.pem \
  ./scripts/package_offline.sh 0.1.0

SHELF_RELEASE_PUBLIC_KEY=/secure/release-public.pem \
  ./scripts/install_offline.sh dist/rt-fde-shelf-inspect-0.1.0-offline.tar.gz mock
```

签名包会写入 `manifest.json` 和 `SHELF_SIGNED=1`。安装器自动要求公证公钥；
公钥必须从可信渠道预置，私钥不得进入发布包、镜像或 Git。

脚本当前用于本地试点，尚未接管系统驱动安装和硬件厂商运行时部署。

## 9. 启动后检查

- `/healthz` 返回 200；
- `/readyz` 中 `backend_ready=true` 且最近帧心跳未超时；
- SQLite 文件位于 `data/shelf.sqlite3`；
- 告警截图位于 `data/screenshots/`，并登记到 SQLite，超过 TTL 或配额后清理；
- `/readyz` 中每台摄像头有 `connected`、`reconnects` 和 `last_error`；
- MQTT 关闭时 outbox 会累积但不会丢事件；启用 MQTT 后过期事件按 TTL 合并为摘要；
- `/readyz` 的 resources 节提供内存、磁盘、队列深度等运行指标；
- 日志中的 `config_hash`、`model_version` 与发布记录一致。

## 10. 可选控制面

```bash
SHELF_CONTROL_ADMIN_TOKEN="$(openssl rand -hex 32)" \
  docker compose --env-file .env --profile control-plane up -d
```

控制面默认监听 `8090`，数据写入 `data/control/`。必须通过可信内网、VPN 或 TLS
反向代理访问；不要直接暴露到公网。

## 11. MQTT 联调

```bash
docker run -d --name shelf-mqtt -p 127.0.0.1:1883:1883 \
  -v "$PWD/docker/mosquitto-test.conf:/mosquitto/config/mosquitto.conf:ro" \
  eclipse-mosquitto:2
SHELF_MQTT_TEST_HOST=127.0.0.1 SHELF_MQTT_TEST_PORT=1883 \
  PYTHONPATH=src python3 -m pytest -q tests/integration/test_mqtt_broker.py
```

该配置只用于测试，启用匿名访问，禁止用于门店生产环境。生产需要独立账号、ACL
和 TLS/mTLS。`outbox_ttl_ms` 控制超过多长时间的事件合并为状态摘要；
`outbox_retention_ms` 控制已发送/已过期记录保留时间。

TLS/mTLS 配置示例：

```json
{
  "tls_enabled": true,
  "ca_certs": "/app/certs/ca.crt",
  "certfile": "/app/certs/client.crt",
  "keyfile": "/app/certs/client.key",
  "tls_insecure": false
}
```

执行 `./scripts/mqtt_tls_smoke.sh` 可用临时 CA、服务端证书和客户端证书验证
mTLS 发布/订阅链路。

## 12. 浸泡测试

```bash
# Mock 软件稳定性测试
./scripts/soak_test.sh 1800

# 真实 ONNX 模型测试
./scripts/soak_test.sh 1800 onnx_pc
```

报告写入 `logs/soak-*/summary.json` 和 `samples.ndjson`。没有真实权重和摄像头时，只能证明进程、API、SQLite 和资源曲线稳定，不能证明模型精度。

## 13. 无硬件 RTSP 软件闭环

Ubuntu 主机安装 GStreamer RTSP Server 测试依赖：

```bash
sudo apt install gir1.2-gst-rtsp-server-1.0
```

运行合成 VP8 RTSP 源、Docker 服务、真实 OpenCV 解码、Mock 检测注入、
截图、SQLite、Mosquitto 和 API 的 30 分钟浸泡：

```bash
PYTHONPATH=src python3 scripts/rtsp_e2e_soak.py \
  --duration-sec 1800 \
  --outage-after-sec 300 \
  --sample-sec 30
```

脚本会执行一次 RTSP 断流并恢复，校验首帧、截图、MQTT 消息、outbox 清空、
重连次数、RSS 和队列深度；报告写入 `logs/rtsp-e2e-*/summary.json`。
结果只证明软件链路，不代表真实 YOLO 精度或摄像头画质。

独立调试 RTSP 测试源：

```bash
python3 scripts/rtsp_test_server.py --port 8554 --path /shelf
# rtsp://127.0.0.1:8554/shelf
```

离线包内运行同一脚本时可跳过源码构建，直接使用包内镜像：

```bash
PYTHONPATH=src python3 scripts/rtsp_e2e_soak.py \
  --skip-build --image rt-fde-shelf-inspect:0.1.0
```


## 14. 多路与故障注入

2 路/4 路合成 RTSP 并发测试会同时验证：

- 多路 OpenCV 采集和轮询推理；
- MQTT broker 中断时 outbox 累积，恢复后按原 event ID 补发；
- 截图磁盘硬配额；
- 服务容器重启后 SQLite incident/image 索引不丢失。

```bash
# 2 路短时验证
PYTHONPATH=src python3 scripts/multi_rtsp_fault_soak.py --cameras 2 --duration-sec 90

# 4 路压力验证
PYTHONPATH=src python3 scripts/multi_rtsp_fault_soak.py --cameras 4 --duration-sec 240
```

报告写入 `logs/multi-rtsp-*/summary.json`。检测仍由 Mock 周期注入，不代表真实
YOLO 精度或目标硬件吞吐。
