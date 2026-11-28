# 设备证书生命周期

当前提供离线本地 CA 和客户端证书管理，用于 MQTT mTLS 设备身份。

> CA 私钥、设备私钥和 CRL 都不应提交 Git，也不应随公开镜像和公共发布包分发。
> 私有状态默认位于 `data/pki/`，该目录已被 `.gitignore` 排除。

## 初始化 CA

```bash
shelf-control-plane cert init-ca \
  --state-dir ./data/pki \
  --common-name "Shelf Device CA" \
  --days 3650
```

生成：

```text
data/pki/ca/ca.key
data/pki/ca/ca.crt
data/pki/ca/crl.pem
data/pki/registry.json
```

`ca.key` 和 registry 权限为 `0600`。

## 签发设备证书

```bash
shelf-control-plane cert issue \
  --state-dir ./data/pki \
  --device-id edge-001 \
  --days 365
```

生成：

```text
data/pki/devices/edge-001/client.key
data/pki/devices/edge-001/client.crt
```

证书为 clientAuth，CN 为设备 ID。轮换同一设备证书时，旧 serial 自动进入 CRL。

## 撤销

```bash
shelf-control-plane cert revoke \
  --state-dir ./data/pki \
  --device-id edge-001 \
  --reason "device retired"
```

撤销后重新生成 `ca/crl.pem`。Mosquitto broker 需要配置：

```conf
cafile /mosquitto/certs/ca.crt
certfile /mosquitto/certs/server.crt
keyfile /mosquitto/certs/server.key
crlfile /mosquitto/certs/crl.pem
require_certificate true
use_identity_as_username true
```

## 查看状态

```bash
shelf-control-plane cert status --state-dir ./data/pki --device-id edge-001
shelf-control-plane cert list --state-dir ./data/pki
```

当前未实现中心化证书 API、自动续期和证书吊销在线分发；试点阶段通过受控文件
同步或设备管理系统下发。
