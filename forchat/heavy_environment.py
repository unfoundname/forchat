"""Route trusted command readiness blockers to Heavy's environment owner."""
from pathlib import Path


def _request_key(recipient, delivery, toolchain, cwd, reason, inputs_sha256):
    return recipient, delivery, toolchain, reason, inputs_sha256 or cwd


def attach_environment_routing(runtime):
    if "environment" not in runtime.wf.workers:
        return
    routed = {
        _request_key(row["recipient"], row["recipient_delivery"], row["toolchain"], row["cwd"],
                     row["reason"], row.get("inputs_sha256"))
        for row in runtime.log.iter_events() if row["type"] == "environment_blocker_routed"
    }

    def notify(worker, blocker, call_event, diagnostic):
        with runtime._lock:
            active = [item for item in runtime.workers.values()
                      if item.id != worker.id and item.status in {"queued", "pending", "running"}
                      and item.report is None]
            owner = next((item for item in runtime.workers.values()
                          if item.template == "environment"), None)
            recipient = next((item for item in active if item is owner), None)
            if recipient is None:
                recipient = next((item for item in active if item.template == "delivery_lead"), None)
            if recipient is None:
                recipient = next((item for item in active if item.parent_id is None), None)
            if recipient is None:
                return "请把上述环境阻塞交原 owner:environment；条件未变化时，重复该命令无法解阻。"
            workspace = runtime.workspace.root
            directory = Path(blocker["cwd"])
            if not directory.is_relative_to(workspace):
                return ""
            cwd = directory.relative_to(workspace).as_posix()
            toolchain, reason = blocker["tool"], blocker["reason"]
            inputs_sha256 = blocker.get("inputs_sha256")
            key = _request_key(recipient.id, recipient.delivery, toolchain, cwd, reason, inputs_sha256)
            if key in routed:
                return f"这项环境阻塞已告知 {recipient.id}。请等工具或冻结输入就绪，再复验原命令。"

            if recipient is owner:
                action = "请核对该工作树的冻结环境输入，准备受管环境或交回明确阻塞。"
            elif owner is not None:
                action = f"请用实际候选和依赖输入续派原环境负责人 {owner.id}，推进其它就绪任务。"
            else:
                action = "请派一个 owner:environment，集中确认工具链和锁文件，推进其它就绪任务。"
            message = (f"宿主检测到 {worker.id} 第 {worker.delivery} 轮的环境阻塞。"
                       f"工具链 {toolchain}，工作目录 {cwd}，原因 {reason}，"
                       f"调用 {call_event.get('tool_call_id') or '见运行日志'}。"
                       f"\n{diagnostic[:480]}\n{action}")
            runtime._queue_input(recipient, message, sender="environment-diagnostic")
            runtime.log.append("environment_blocker_routed", worker_id=worker.id, delivery=worker.delivery,
                               tool_call_id=call_event.get("tool_call_id"), recipient=recipient.id,
                               recipient_delivery=recipient.delivery, toolchain=toolchain, cwd=cwd,
                               reason=reason, inputs_sha256=inputs_sha256)
            routed.add(key)
            return f"环境阻塞已告知 {recipient.id}。请等工具或冻结输入就绪，再复验原命令。"

    runtime.on_environment_blocker = notify
