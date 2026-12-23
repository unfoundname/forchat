# 官方参考 Workflow：minimal

这是 ForChat 的第一个官方参考 workflow，也是市场里的 starter 示例。

## 它做什么

```text
root
  ├─ 派发 coder 实现一个小任务
  ├─ coder 完成后 hook 自动派发 reviewer
  └─ root 汇总结构化 report
```

这是一条**可验收的最小闭环**，不是业务模板。

## 输入

```json
{
  "goal": "把最小系统跑通：一个 coder 写一个 hello 函数，一个 reviewer 审查"
}
```

示例文件：

```text
examples/workflows/minimal/example.input.json
```

## 输出

- root 的结构化 `report`；
- coder / reviewer 的子报告；
- 运行事件流和应用数据目录下 `.runs/minimal-acceptance-<id>/` 的产物。

## 验收

```powershell
python examples/workflows/minimal/acceptance.py
python -m forchat --check examples/workflows/minimal/workflow.json
```

第一条使用 FakeProvider，不联网、不需要 key，验证：

```text
3 个 worker
root status = done
root report 非空
```

## 成功/失败

成功时：

```text
workers=3
root_status=done
report=...
```

失败时检查：

- `acceptance.py` 退出码；
- 应用数据目录下 `.runs/minimal-acceptance-<id>/events.jsonl`；
- `worker_error` / `tool_error` 事件；
- root 的 `unresolved`。

## 为什么它适合做参考

- 有真实 spawn / report / hook；
- 有子 worker；
- 有确定性 FakeProvider 验收；
- 体积小，容易定位失败；
- 不绑定任何业务领域。
