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
- 只读管理看板；
- admin/operator/viewer 三角色 token；
- 设备端一次性 check-update 客户端；
- 签名 release 下载、SHA256/Ed25519 校验、安全解包；
- 版本目录 staging、`current` 原子切换、健康钩子和失败回滚。

尚未实现：

- release bundle 上传、并行分块下载；单流 HTTP Range 断点续传已实现；
- 常驻更新 agent、定时轮询、灰度百分比和排期；
- 容器镜像加载/Compose 重启的通用编排；
- 多副本、HA、数据库备份中心；
- 管理 UI、SSO 和 RBAC；
- 设备 token 与 X.509 身份的自动绑定。

## 管理看板

控制面根路径提供离线只读看板：

```text
http://127.0.0.1:8090/
```

输入 admin、operator 或 viewer token 后，可查看设备、签名版本、rollout 和审计记录。

## 角色权限

| 角色 | 读取 | 注册/撤销设备 | 提交 release | 创建 rollout | 审批 release |
|---|---:|---:|---:|---:|---:|
| viewer | ✅ | ❌ | ❌ | ❌ | ❌ |
| operator | ✅ | ✅ | ✅ | ✅ | ❌ |
| admin | ✅ | ✅ | ✅ | ✅ | ✅ |

operator 提交的 release 进入 `pending_approval`，必须由 admin 审批后才能创建
rollout。admin 自己提交的 release 直接进入 `approved`，用于紧急维护。

### 双人审批

可以通过命名身份让两个不同 admin 分别审批：

```bash
export SHELF_CONTROL_ADMIN_IDENTITIES="alice@platform:token-a,bob@platform:token-b"
export SHELF_CONTROL_OPERATOR_IDENTITIES="ops-a@platform:token-ops"
export SHELF_CONTROL_REQUIRED_APPROVALS=2
export SHELF_CONTROL_APPROVAL_GROUP=platform
export SHELF_CONTROL_APPROVAL_TIMEOUT_SEC=86400
```

当 `required_approvals=2` 时：

1. operator 提交 release；
2. alice 审批，状态仍为 `pending_approval`；
3. alice 重复审批不会重复计数；
4. bob 审批后自动进入 `approved`；
5. 此时才允许创建 rollout。

命名身份格式为 `name@group:token`，无组时也可写 `name:token`。审批时要求
admin 的 group 与 release 的 `approval_group` 一致；超过
`approval_deadline_ms` 的待审批 release 会转为 `expired`。

待审批 release 的提交人可以撤回：

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/releases/0.2.0/withdraw   -H "Authorization: Bearer $SHELF_CONTROL_OPERATOR_TOKEN"   -H "Content-Type: application/json" -d '{}'
```

正式 SSO、审批组管理和审批通知仍待后续；当前已提供本地用户、PBKDF2
密码哈希、会话 token 哈希、会话过期和登录限速。

## 本地用户与登录

环境变量 token 仍然保留，适合服务间调用和应急运维。日常管理可使用本地用户：

```bash
export SHELF_USER_PASSWORD="replace-with-a-long-password"

shelf-control-plane user add   --db ./data/control/control.sqlite3   --username alice   --role admin   --group platform

shelf-control-plane user list --db ./data/control/control.sqlite3
shelf-control-plane user disable --db ./data/control/control.sqlite3 --username alice
shelf-control-plane user reset-password --db ./data/control/control.sqlite3 --username alice
```

登录：

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/auth/login   -H "Content-Type: application/json"   -d '{"username":"alice","password":"..."}'
```

返回的 `session_token` 可用于 Bearer 鉴权。会话 token 哈希存储，默认 8 小时过期；
连续登录失败默认 5 次后锁定 5 分钟。退出接口：

```text
POST /api/v1/auth/logout
GET  /api/v1/auth/me
```

控制面看板已支持用户名/密码登录，也可继续直接输入环境变量 token。

## 启动

```bash
export SHELF_CONTROL_ADMIN_TOKEN="$(openssl rand -hex 32)"
export SHELF_CONTROL_OPERATOR_TOKEN="$(openssl rand -hex 32)"
export SHELF_CONTROL_VIEWER_TOKEN="$(openssl rand -hex 32)"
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

operator 提交后会进入待审批状态：

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/releases   -H "Authorization: Bearer $SHELF_CONTROL_OPERATOR_TOKEN"   -H "Content-Type: application/json"   -d '{"version":"0.2.0","manifest":{...},"download_url":"https://internal/releases/0.2.0.tar.gz"}'
```

admin 审批或拒绝：

```bash
curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/releases/0.2.0/approve   -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN"   -H "Content-Type: application/json"   -d '{"note":"pilot approved"}'

curl -sS -X POST http://127.0.0.1:8090/api/v1/admin/releases/0.2.0/reject   -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN"   -H "Content-Type: application/json"   -d '{"note":"validation failed"}'
```

审批前 rollout 创建会被拒绝。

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

新的 active rollout 会替换旧的 active rollout。`percentage` 为可选字段，
范围 0–100；设备使用 `sha256(rollout_id:device_id)` 做稳定分桶，百分比之外
的设备不会收到该版本。

```json
{"release_version":"0.2.0","rings":["pilot"],"percentage":10}
```

当前没有按时间窗口自动扩容的排期功能。

### 审计

```bash
curl -sS "http://127.0.0.1:8090/api/v1/admin/audit?limit=100" \
  -H "Authorization: Bearer $SHELF_CONTROL_ADMIN_TOKEN"
```

## 常驻更新 Agent

```bash
export SHELF_CONTROL_URL=http://127.0.0.1:8090
export SHELF_DEVICE_TOKEN="<device token>"
export SHELF_RELEASE_PUBLIC_KEY=/secure/release-public.pem
export SHELF_CURRENT_VERSION=0.1.0

shelf-control-plane agent \
  --url "$SHELF_CONTROL_URL" \
  --current-version "$SHELF_CURRENT_VERSION" \
  --state-dir /opt/RT_FDE_SHELF_inspect/data/updates \
  --container-install-dir /opt/RT_FDE_SHELF_inspect \
  --container-health-url http://127.0.0.1:8080/readyz
```

systemd 模板位于 `deploy/systemd/shelf-update-agent.service`。环境文件示例：

```bash
SHELF_CONTROL_URL=http://control-plane:8090
SHELF_DEVICE_TOKEN=replace-me
SHELF_RELEASE_PUBLIC_KEY=/etc/rt-fde/release-public.pem
SHELF_CURRENT_VERSION=0.1.0
```

Agent 会周期轮询、失败指数退避，并在设备端完成下载、验签、切换、健康检查和
自动回滚。它需要 Docker socket 或等效 Compose 权限，应与 web API 进程隔离运行。

## 设备端检查

```bash
export SHELF_DEVICE_TOKEN="<registration response>"
shelf-control-plane check-update \
  --url http://127.0.0.1:8090 \
  --current-version 0.1.0 \
  --health-json '{"ready":true,"frames":120}'
```

## 一次性自动更新

```bash
export SHELF_DEVICE_TOKEN="<registration response>"
export SHELF_RELEASE_PUBLIC_KEY=/secure/release-public.pem

shelf-control-plane update-once \
  --url http://127.0.0.1:8090 \
  --current-version 0.1.0 \
  --state-dir ./data/updates \
  --healthcheck-command "/opt/shelf/restart-and-check.sh" \
  --rollback-command "/opt/shelf/restart-previous.sh"
```

执行链路：

```text
check-update
  → 下载 release tar.gz（支持多段 Range、断点续传和带宽限速）
  → 检查下载/解包大小
  → 拒绝绝对路径、..、符号链接和设备文件
  → 校验 manifest Ed25519 签名和所有文件 SHA256
  → staging 到 releases/<version>
  → 原子切换 current 符号链接
  → 执行 healthcheck command
  → 成功写 state.json / 失败恢复上次 current 并执行 rollback command
  → 向控制面回报新版本
```

健康检查命令和回滚命令通过参数列表执行，不经过 shell；命令环境包含：

- `SHELF_RELEASE_DIR`
- `SHELF_RELEASE_VERSION`
- `SHELF_CURRENT_LINK`

下载参数：

```bash
--download-concurrency 4
--min-parallel-download-bytes 8388608
--bandwidth-limit-bps 1048576
```

服务端不支持 Range 时会自动降级为单流下载。`--bandwidth-limit-bps 0` 表示不限速。

当前 agent 负责版本文件目录和 `current` 链接。传入 `--container-install-dir`
后会调用内置容器 hook 完成 Docker 镜像加载、Compose 重启、健康检查和回滚；
详见 [容器级更新 Hook](container_update.md)。自定义启动方式仍可使用
`--healthcheck-command` / `--rollback-command`。
