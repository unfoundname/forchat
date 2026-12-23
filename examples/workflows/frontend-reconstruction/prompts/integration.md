# 交付已验收的文件

写入 `delivery.json`。JSON 顶层只能有 `baseline` 和 `files` 两个键。`baseline` 复制验收回执的基准哈希，`files` 复制回执中 `candidate_files` 的路径和 SHA-256 映射。保持通过验收的页面文件原样。写入成功后 report PASS，artifacts 包含 `delivery.json`。
