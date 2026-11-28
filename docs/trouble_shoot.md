# 故障排查

## 服务启动失败

1. 执行 `shelf-inspect check`；
2. 检查 `config/` 下七个 JSON 是否存在；
3. 检查 profile 中的模型路径；
4. 检查端口 8080 是否被占用；
5. 检查 `shelf-inspect serve --verbose` 日志。

## /healthz 正常但 /readyz 失败

`/healthz` 只表示进程存活，`/readyz` 还要求：

- 后端已加载；
- 最近一帧心跳未超时。

检查 `backend_error`、相机源和模型加载日志。

## RTSP 无画面

- 用 `ffplay` 或 OpenCV 单独测试 RTSP；
- 检查 H.264/H.265、分辨率、用户名密码和网络 ACL；
- 检查容器是否能访问摄像头所在网段；
- 确认宿主机和容器时间同步；
- 查看 `/readyz` 中该摄像头的 `last_error`、`reconnects` 和
  `next_attempt_in_ms`；
- 重连封装只负责按退避时间重新打开视频源，若底层 OpenCV 读取长时间阻塞，
  仍需在目标设备上验证超时参数和网络策略。

## MQTT 断连或 outbox 堆积

```bash
sqlite3 data/shelf.sqlite3 \
  "select count(*), min(created_at_ms), max(attempts) from outbox where sent_at_ms is null and expired_at_ms is null;"
sqlite3 data/shelf.sqlite3 \
  "select count(*), expire_reason from outbox where expired_at_ms is not null group by expire_reason;"
```

- 检查 broker 地址、用户名、端口；
- 查看 `last_error`；
- outbox 使用指数退避，恢复后会继续重试；
- 超过 `outbox_ttl_ms` 的旧事件会标记为 `ttl_expired`，并生成一条
  `offline_summary` 状态摘要；
- `outbox_retention_ms` 控制已发送/已过期记录的清理；
- 当前尚未实现 TLS，禁止将匿名 1883 端口暴露到不可信网络。

## 告警没有截图

- 确认 `app_config.json` 中 `screenshot.enabled=true`；
- 确认运行环境安装了 OpenCV；
- 查看告警事件 evidence 中是否有 `screenshot_error`；
- Mock 摄像头没有图像帧，因此不会生成截图；
- 截图保存失败不会阻断告警落库，但必须进入现场问题清单。

## 磁盘空间不足

- 告警截图流水线已接入，检查 `screenshot.max_bytes` 和 `screenshot.max_age_ms`；
- 优先执行 `scripts/backup.sh` 再做容量调整；
- 配置 SQLite 在线备份后再清理；
- 不要直接复制正在写入的 SQLite 主文件，使用 `scripts/backup.sh`。

## NPU 加载失败

RKNN：

```bash
ls -l /dev/rknpu
python3 -c "from rknnlite.api import RKNNLite; print('ok')"
```

CANN：

- 确认 CANN Toolkit 与驱动版本匹配；
- 确认 `adapter_module` 已实现并可在容器内导入；
- 检查 `/dev/davinci*` 权限和挂载。

## 告警误报

- 检查 ROI 是否覆盖了相邻货架；
- 检查模型是否把商品漏检成 `empty_slot`；
- 调整 `confirm_ms` 和 `min_confidence`；
- 当前状态机不能完全解决长时间顾客遮挡，需要可见性/遮挡门控或额外检测模型。
