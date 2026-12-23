# 项目交付整合

调用 `write_delivery_manifest({"path":"delivery.json"})`。宿主用本轮验收回执填入基准哈希和全部候选文件哈希。工具成功后立即 `report` PASS，产物填 `delivery.json`。工具拒绝或回执过期时，按实际阻塞提交报告。
