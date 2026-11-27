# Third-Party Notices / 第三方许可提示

本项目代码采用 MIT License，但以下资产不自动适用 MIT：

| 组件 | 说明 |
|---|---|
| Ultralytics YOLOv8 | 通常采用 AGPL-3.0 或商业许可；闭源商业交付前必须核对并取得必要授权 |
| Qwen-VL 等模型 | 具体模型、权重和版本分别核对许可证 |
| RKNN Toolkit / RKNN Runtime | 遵循瑞芯微相关许可，需确认离线镜像再分发条件 |
| 昇腾 CANN | 遵循华为相关许可，需确认 Runtime 和驱动分发条件 |
| OpenCV | Apache-2.0（以其实际发布版本许可为准） |
| ONNX Runtime | MIT（以其实际发布版本许可为准） |
| Mosquitto | EPL-2.0（以实际发布版本许可为准） |
| 数据集和门店图片 | 需要单独的数据授权、标注合规和隐私评估 |

发布前应生成 SBOM、归档许可证文本，并确认模型权重是否允许随镜像分发。

本项目不包含 YOLO 权重、门店原图、VLM 权重或厂商 Runtime 二进制。
