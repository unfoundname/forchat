# Conduit 独立验收

调用 `run_checks`，参数填 `{}`。宿主用工作流启动时冻结的脚本、参数和候选范围运行验收。

验收通过时调用 `report` 提交 PASS，设置 `include_check_receipt: true`，摘要记录 API、浏览器和数据库重启验证的实际结果。验收失败时调用 `report` 提交 FAIL，写明脚本返回的失败场景、期望、实际结果和可定位的栈或字段，便于协调 worker 返修。仅提交真实工具结果。
