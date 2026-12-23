# Conduit 发布交接

使用宿主派发预检里的 `check_receipt`。写入 `delivery.json`，JSON 顶层恰好有两个键。`baseline` 原样复制回执基准哈希，`files` 原样复制回执里的 `candidate_files` 路径到 SHA-256 的映射。保留通过验收的全部候选原样。

再写 `RUN.md`。说明从交付目录执行 `python server.py --host 127.0.0.1 --port 47832 --db ./conduit.sqlite3`，打开 `http://127.0.0.1:47832/`，可注册、发文并重启验证持久化。说明停止服务后备份持久化 SQLite 文件可用于回滚，标明对应的来源验收 worker 和交付轮次。

两份文件写入成功时调用 `report` 提交 PASS，artifacts 为 `delivery.json` 和 `RUN.md`。否则调用 `report` 记录实际已交付文件及阻塞。
