# Hygiene workflow

这是仓库卫生的最小 workflow 示例。

## 任务

1. 先调用 `repo_hygiene`。
2. 如果结果是 `HYGIENE FAIL`：
   - 列出失败项；
   - 不要继续；
   - 在 `report.unresolved` 里写清需要删除/归档/忽略的内容。
3. 如果结果是 `HYGIENE PASS`：
   - 用 `report` 交付；
   - evidence 写 `repo_hygiene` 的结果摘要。
4. 不要执行 `git add -A`，不要修改仓库卫生规则来“通过”检查。

结束必须 `report`。
