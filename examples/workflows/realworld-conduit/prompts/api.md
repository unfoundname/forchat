# Conduit API 服务

读冻结的 `spec.md`。按既定 SQL 模型和 RealWorld JSON 接口开发，交付工作区的 `server.py` 和 `api.py`。用 Python 标准库提供同源静态页面与 JSON API，按文档启动接口接入 SQLite。保持文件所有权，前端和数据 worker 按同一约定并行交付。

实现时逐项处理请求、授权、事务和错误响应，校对所有响应包裹结构与 HTTP 状态。保持源文件简单，尽快写出两个能一起运行的完整文件。结束时调用 `report`，首轮完整交付用 PASS，artifacts 包含 `server.py` 和 `api.py`。返修只改失败证据指向的文件。只修好了部分单元时，用 FAIL 记录实际变更并让协调 worker 触发复验。
