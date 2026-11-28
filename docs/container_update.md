# 容器级更新 Hook

## 定位

`DeviceUpdateAgent` 负责下载、验签、安全解包和文件版本切换。
`ContainerUpdateHook` 负责把已验证的 release 镜像和配置应用到 Docker Compose。

```text
update-once
  → 下载/验签/解包 release
  → 切换 current
  → container_hook apply
      → docker load
      → 更新 .env 的 image tag / config / weights
      → docker compose up -d --force-recreate shelf-inspect
      → 等待 /readyz
```

## 使用内置容器 hook

```bash
export SHELF_DEVICE_TOKEN="<control-plane token>"
export SHELF_RELEASE_PUBLIC_KEY=/secure/release-public.pem

shelf-control-plane update-once \
  --url http://control-plane:8090 \
  --current-version 0.1.0 \
  --state-dir /opt/RT_FDE_SHELF_inspect/data/updates \
  --container-install-dir /opt/RT_FDE_SHELF_inspect \
  --container-health-url http://127.0.0.1:8080/readyz
```

要求：

- 执行 updater 的身份有 Docker socket/Compose 权限；
- release 包内包含 `images/*.tar`、`config/`、`weights/` 和 `release.env`；
- 安装目录存在 `.env` 和 `docker/docker-compose.yml`；
- `.env` 中已有 `SHELF_API_TOKEN`；
- `SHELF_IMAGE_TAG`、`SHELF_CONFIG_DIR`、`SHELF_WEIGHTS_DIR` 会被更新；
- 健康检查失败时恢复旧 environment 并重新拉起旧镜像。

## 安全边界

- updater 需要较高 Docker 权限，不能与面向门店的 API 进程共用权限；
- 仅接受已经由 DeviceUpdateAgent 验证过的 release；
- 不执行任意 shell 字符串，Docker 命令使用参数列表；
- `.env` 和回滚备份权限为 `0600`；
- 更新锁文件避免两个 updater 同时切换；
- 当前不负责 Docker Compose 插件安装、镜像清理、证书更新和数据库迁移。

## 手动验证

可在测试环境直接调用模块：

```bash
SHELF_RELEASE_DIR=/opt/.../releases/0.2.0 \
SHELF_RELEASE_VERSION=0.2.0 \
python -m shelf_inspect.ops_agent.container_hook apply \
  --install-dir /opt/RT_FDE_SHELF_inspect \
  --health-url http://127.0.0.1:8080/readyz
```

## 回滚

DeviceUpdateAgent 在健康检查失败后会恢复旧 `current`，随后调用：

```bash
python -m shelf_inspect.ops_agent.container_hook rollback \
  --install-dir /opt/RT_FDE_SHELF_inspect \
  --health-url http://127.0.0.1:8080/readyz
```

hook 恢复 `.update-backup.env` 并重新拉起旧版本容器。


## 自动化升级/回滚演练

需要 Docker Engine 和 Docker Compose Plugin。脚本会构建真实镜像、生成签名 release、
启动临时 HTTP 下载源和 Compose 服务，然后执行一次健康升级和一次故障回滚：

```bash
PYTHONPATH=src python3 scripts/rehearse_compose_update.py
```

演练内容：

1. 启动旧版本并等待 `/readyz`；
2. 通过 `DeviceUpdateAgent` 下载、验签、解包并切换到健康版本；
3. 发布一个 API 端口错误的版本，触发健康检查失败；
4. 自动恢复旧 `current`、旧 `.env` 镜像和旧 Compose 服务；
5. 校验回滚后的 config hash，并清理临时 Compose 项目。

当前本地记录：健康升级约 2.0 秒；故障注入到自动恢复约 30.0 秒（含 25 秒健康等待）。
该结果只证明软件更新链路，不代表目标硬件的升级 SLA。
