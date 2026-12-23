"""Restore older Heavy delivery layouts for host compatibility tests."""
from dataclasses import replace

from test_worker_workflow_contracts import _workflow


def nested_heavy():
    workflow = _workflow("heavy")
    workers = dict(workflow.workers)
    root = workers["root"]
    workers["root"] = replace(root, required_review=None, dispatch_acceptance="", owner_stages={},
                              can_spawn=["frontend_part", "backend_lead", "delivery_lead"])
    return replace(workflow, workers=workers)


def legacy_heavy():
    workflow = nested_heavy()
    workers = dict(workflow.workers)
    root, delivery = workers["root"], workers["delivery_lead"]
    workers["root"] = replace(root, required_review="final_verify",
                              can_spawn=[*root.can_spawn, "final_verify", "installed_verify"])
    workers["delivery_lead"] = replace(delivery, required_review=None, can_spawn=[
        child for child in delivery.can_spawn if child != "final_verify"])
    final = workers["final_verify"]
    workers["final_verify"] = replace(final, tools=[
        tool for tool in final.tools if tool not in ("freeze_installer", "verify_installed")])
    return replace(workflow, workers=workers)
