# 模型目录

模型二进制不提交 Git。建议放置：

- `weights/shelf.onnx`
- `weights/shelf.rknn`
- `weights/shelf.om`

每个模型旁边应提供不可变版本清单：

```json
{
  "model_version": "shelf-yolov8s-2026.11.01",
  "format": "onnx",
  "input_shape": [1, 3, 640, 640],
  "class_names": ["product", "empty_slot"],
  "sha256": "<hash>",
  "calibration_dataset": "calib-2026.10",
  "license": "to-be-reviewed"
}
```

没有模型卡、许可证和实机测试记录的模型不得进入交付包。
