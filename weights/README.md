# 模型目录

模型二进制不提交 Git。建议放置：

- `weights/shelf.onnx`
- `weights/shelf.rknn`
- `weights/shelf.om`

每个模型旁边应提供不可变版本清单。可从 `model_manifest.example.json` 复制：

```bash
cp weights/model_manifest.example.json weights/shelf-model.json
sha256sum weights/shelf.onnx
# 将实际 SHA256、模型版本和许可写入 weights/shelf-model.json
```

`config/profiles/onnx_pc.json`、`rk3588.json` 和 `ascend310b.json` 默认启用
`strict_manifest=true`。清单会校验：

- 后端格式；
- 模型版本；
- 类别表和输入尺寸；
- 模型文件 SHA256。

没有模型卡、许可证和实机测试记录的模型不得进入交付包。
