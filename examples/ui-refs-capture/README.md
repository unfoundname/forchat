# UI 参考图交付回归

ForChat 用 catalog 中的 `ui_refs` 在本地固定站点采集参考。案例包含同版本的小图、待采集的宽视口和返回 HTTP 503 的入口。独立检查器核对已有图字节、宽视口原始像素、映射版本、失败入口及实际请求次数。

```powershell
$env:FORCHAT_MODEL = 'deepseek-flash'
python -X utf8 examples/ui-refs-capture/run_case.py --output .runs/ui-refs-capture
```

需要 Playwright 及 Edge 或 Chromium。对比时选用新目录，使用 `--baseline` 指向前一批结果的目录，并保持模型、视觉模式、端口和重复次数一致。摘要分别记录新图首次通过尺寸和黑边检查的时间，以及整个映射完成独立验收的时间。
