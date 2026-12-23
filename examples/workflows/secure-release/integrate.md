# 写入版本签收清单

调用 write_delivery_manifest，path 填 delivery.json。宿主根据派发时校验的候选验收回执生成清单。写入成功后提交 PASS，artifacts 为 ["delivery.json"]。工具拒绝时报告实际错误。
