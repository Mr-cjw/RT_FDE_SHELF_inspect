# 最小中心控制面

## 定位

当前控制面是 FDE 试点版设备注册、版本目录和灰度分配服务，不是完整生产 SaaS。

已实现：

- 设备注册和一次性设备 token；
- 设备 token 哈希存储、设备撤销；
- 设备心跳、当前版本和健康摘要；
- 发布版本元数据和 Ed25519 manifest 验签；
- 按设备 ring 分配升级版本；
- 管理操作审计和远端地址记录；
- 设备端一次性 check-update 客户端。

尚未实现：

- release bundle 上传、分块下载和断点续传；
- 设备端自动下载、安装、健康检查和回滚编排；
- 多副本、HA、数据库备份中心；
- 管理 UI、SSO 和 RBAC；
- 设备 token 与 X.509 身份的自动绑定。

## 启动

```bash
export SHELF_CONTROL_ADMIN_TOKEN="$(openssl rand -hex 32)"
export SHELF_CONTROL_RELEASE_PUBLIC_KEY=/secure/release-public.pem

shelf-control-plane serve \
  --db ./data/control/control.sqlite3 \
  --host 127.0.0.1 \
  --port 8090 \
  --require-signed-releases
```

Docker Compose 可选 profile：

```bash
docker compose --profile control-plane up -d
```

控制面只应通过可信内网、VPN 或 TLS 反向代理访问。API 使用 Bearer token，
Base64/哈希不能替代传输加密。

## 管理端 API

### 注册设备

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/devices \
  -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"device_id":"edge-001","site_id":"store-001","name":"Edge 1","ring":"pilot"}'
```

返回的 `device_token` 只展示一次，必须存到设备安全配置中。

### 发布版本

发布前先生成签名 manifest。发布 API 只验证 manifest 签名，不代替设备侧完整
文件 SHA256 校验。

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/releases \
  -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"version":"0.2.0","manifest":{...},"download_url":"https://internal/releases/0.2.0.tar.gz"}'
```

### 创建灰度

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/rollouts \
  -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"release_version":"0.2.0","rings":["pilot"]}'
```

新的 active rollout 会替换旧的 active rollout。当前没有百分比灰度和排期。

### 审计

```bash
curl -sS "http://127.0.0.1:8090/api/v1/admin/audit?limit=100" \
  -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN"
```

## 设备端检查

```bash
export SHELF_DEVICE_TOKEN="<registration response>"
shelf-control-plane check-update \
  --url http://127.0.0.1:8090 \
  --current-version 0.1.0 \
  --health-json '{"ready":true,"frames":120}'
```

设备检测到 update 后，当前版本还不会自动下载或安装；下一阶段接入签名包下载、
设备侧验签、健康检查和回滚编排。
