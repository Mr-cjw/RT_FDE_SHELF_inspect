# 升级与回滚

## 当前已实现

- 发布清单 `manifest.json` 的 SHA256 文件校验；
- Ed25519 签名和安装器验签；
- 禁止 `..` 和绝对路径逃逸；
- 发布目录快照；
- `current` 符号链接的原子切换；
- 健康检查失败时恢复上一版本。

签名流程：

```bash
SHELF_RELEASE_PRIVATE_KEY=/secure/private.pem \
  ./scripts/package_offline.sh 0.2.0

SHELF_RELEASE_PUBLIC_KEY=/secure/public.pem \
  ./scripts/install_offline.sh dist/rt-fde-shelf-inspect-0.2.0-offline.tar.gz onnx_pc
```

安装器会在加载镜像后调用镜像内的
`shelf-inspect release verify`，验证失败即停止安装。

代码入口：

```python
from shelf_inspect.ops_agent import ReleaseManager, verify_manifest
```

## 发布包建议格式

```text
release/
  manifest.json
  config/
  weights/
  src/
```

`manifest.json` 示例：

```json
{
  "version": "0.2.0",
  "files": {
    "config/backend_config.json": "<sha256>",
    "weights/shelf.onnx": "<sha256>"
  },
  "signature": "<base64-ed25519-signature>"
}
```

签名内容为去掉 `signature` 后的规范化 JSON；公钥必须通过可信渠道预置，不能和发布包一起下发。

## 尚未实现

- 中心 OTA 控制面、设备注册、灰度和版本下发；
- 通用数据库 schema 迁移框架；当前仅实现了 v1→v2 的增量迁移（outbox 过期字段）；
- 数据库 schema 回滚；
- 断点续传和增量差分；
- 发布失败时自动回滚应用、模型、配置和数据库的组合事务；
- 远程一键回滚。

因此 README 不把“自动 OTA”标为已实现。现场升级前必须：

1. 用 `scripts/backup.sh` 做快照；
2. 在目标硬件做新版本 smoke test；
3. 记录旧版本镜像、模型和配置；
4. 确认 SQLite 迁移兼容性；当前启动会自动把 v1 outbox 增量迁移为 v2；
5. 验证失败后的手工回滚路径。

离线安装器不会覆盖已有的 `config/`；新版本默认配置会放在
`config.new/`，现场人员确认 schema、ROI 和阈值后再合并。`weights/`、脚本、
Compose 和文档会随发布包更新，升级前仍应执行备份。
