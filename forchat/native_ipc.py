"""Verify a frozen preload through native Electron, keeping the project backend in AppContainer."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from queue import Empty, Queue
from threading import Thread

from . import exec as processes
from . import subproc
from .atomic_file import read_regular_file
from .env_scrub import clean_environ
from .isolation import ProjectIsolation, exec_env, isolation_scope, workspace_scope
from .memory_job import close, create_owned_job

ASSETS = Path(__file__).parent / "check_assets"
CHANNEL = re.compile(r"[a-z][a-z0-9-]*:[a-z][a-z0-9-]*\Z")
MEMBER = re.compile(r"[a-zA-Z_$][a-zA-Z0-9_$]*(?:\.[a-zA-Z_$][a-zA-Z0-9_$]*)*\Z")


def validate_native_profile(profile):
    def member(value):
        return isinstance(value,str) and MEMBER.fullmatch(value) and not (
            set(value.split(".")) & {"prototype","constructor","__proto__"})
    if not isinstance(profile,dict):
        raise ValueError("缺少冻结的原生 IPC 契约")
    calls, topics = profile.get("calls"), profile.get("topics")
    if not isinstance(calls,list) or not 1 <= len(calls) <= 512 or any(
            not isinstance(c,dict) or not member(c.get("method")) or not CHANNEL.fullmatch(str(c.get("channel","")))
            for c in calls):
        raise ValueError("无效的原生 IPC 通道清单")
    if len({c["channel"] for c in calls}) != len(calls) or len({c["method"] for c in calls})!=len(calls):
        raise ValueError("IPC 通道与方法须唯一")
    if not isinstance(topics,list) or not 2 <= len(topics) <= 256 or any(not CHANNEL.fullmatch(str(t)) for t in topics) or len(set(topics))!=len(topics):
        raise ValueError("无效的事件清单")
    if not CHANNEL.fullmatch(str(profile.get("event_channel",""))) or not all(member(profile.get(k)) for k in ("global","subscribe","fence")):
        raise ValueError("无效的桥接入口")
    methods = {c["method"] for c in calls}
    invocations=profile.get("invocations")
    if not isinstance(invocations,list) or not 1<=len(invocations)<=256 or profile["fence"] not in methods:
        raise ValueError("必须声明真实业务调用")
    if "electron_version" in profile and not re.fullmatch(r"\d+\.\d+\.\d+",str(profile["electron_version"])):
        raise ValueError("无效的 Electron 版本")
    for case in invocations:
        if not isinstance(case,dict) or not isinstance(case.get("name"),str):
            raise ValueError("无效的业务断言")
        for step in [case]+([case["confirm"]] if "confirm" in case else []):
            if (not isinstance(step,dict) or step.get("method") not in methods or not isinstance(step.get("args",[]),list)
                    or not isinstance(step.get("expect"),list) or not step["expect"]
                    or any(not isinstance(t,dict) or not member(t.get("path")) or not set(t).intersection({"equals","saveAs","sameAs"}) for t in step["expect"])):
                raise ValueError("业务调用需要明确期望值")
    names=case_names(profile)
    if len(set(names))!=len(names):
        raise ValueError("原生 IPC 断言名称重复")
    return names


def case_names(profile):
    return (["route "+c["method"] for c in profile["calls"]]+[c["name"] for c in profile["invocations"]]
            +["event "+topic for topic in profile["topics"]])


def _lines(path):
    return [json.loads(line) for line in path.read_text("utf8").splitlines() if line] if path.is_file() else []


def _pump(backend, broker, directory, deadline):
    messages=Queue(maxsize=128)
    def read_backend():
        try:
            while line:=backend.stdout.readline(131073):
                if len(line) > 131072:
                    raise ValueError("IPC 回执超过上限")
                messages.put(json.loads(line))
        except (OSError,ValueError) as exc:
            messages.put({"transport_error":str(exc)})
    Thread(target=read_backend,daemon=True).start()
    with (directory/"requests.jsonl").open("rb") as source,(directory/"replies.jsonl").open("ab",buffering=0) as sink:
        while broker.poll() is None:
            if time.monotonic()>deadline:
                raise TimeoutError("原生 Electron 验收未在截止前完成")
            while True:
                offset=source.tell()
                line=source.readline(131073)
                if not line:
                    break
                if len(line) > 131072:
                    raise ValueError("IPC 请求超过上限")
                if not line.endswith(b"\n"):
                    source.seek(offset)
                    break
                backend.stdin.write(line)
                backend.stdin.flush()
            try:
                message=messages.get(timeout=.01)
                if not isinstance(message, dict) or "transport_error" in message:
                    raise ValueError("后台 IPC 帧不可读")
                sink.write(json.dumps(message,ensure_ascii=True).encode()+b"\n")
            except Empty:
                if backend.poll() not in (None,0):
                    raise RuntimeError(f"隔离的 IPC 主进程退出 {backend.returncode}")


def native_checks(src, node, plan, output, receipt, host_profile):
    from .frontend_candidate import project_path
    profile=host_profile
    expected=validate_native_profile(profile)
    spec=plan["ipc_probe"]
    adapter=project_path(src,spec["script"])
    if hashlib.sha256(adapter.read_bytes()).hexdigest()!=spec["sha256"] or sorted(expected)!=sorted(spec["names"]):
        raise ValueError("原生调用契约与绑定的候选探针不匹配")
    preload=project_path(src,profile["preload"])
    exe=Path(os.environ.get("FORCHAT_NATIVE_ELECTRON") or
             Path(__file__).resolve().parents[1]/"apps/desktop/node_modules/electron/dist/electron.exe").resolve(strict=True)
    if exe.is_relative_to(src.parent) or exe.name.lower()!="electron.exe":
        raise ValueError("原生 broker 需要宿主配置的独立 Electron 运行时")
    receipt.update(transport="ipcRenderer.invoke / ipcMain.handle; webContents.send / ipcRenderer.on",
                   backend_transport="AppContainer LOCAL named pipe",runtime_sha256=hashlib.sha256(exe.read_bytes()).hexdigest())
    relay=src/".forchat-ipc-relay.cjs"
    relay.write_bytes((ASSETS/"ipc_relay.cjs").read_bytes())
    built=src/".forchat-ipc-preload.cjs"
    with workspace_scope(src.parent),isolation_scope(ProjectIsolation(network="none",memory_mb=2048)):
        proc=subproc.run([str(node),"-e","const fs=require('fs'),ts=require('typescript');const js=ts.transpileModule("
            "fs.readFileSync(process.argv[1],'utf8'),{compilerOptions:{target:ts.ScriptTarget.ES2021,module:ts.ModuleKind.CommonJS}}).outputText;"
            "fs.writeFileSync(process.argv[2], '((exports,module)=>{'+js+'\\n})({}, {exports:{}});')",
            preload.relative_to(src).as_posix(),built.name],src,60)
    if proc.returncode:
        raise RuntimeError("编译候选 preload 失败："+proc.stderr[-1000:])
    blob=read_regular_file(built,4*1024*1024)
    if blob is None:
        raise ValueError("候选 preload 不是普通文件")
    receipt["preload_sha256"]=hashlib.sha256(blob).hexdigest()
    with tempfile.TemporaryDirectory(prefix="fc-native-broker-") as tmp:
        directory=Path(tmp)
        (directory/"package.json").write_text('{"name":"forchat-native-broker","version":"1.0.0","main":"main.cjs"}')
        (directory/"main.cjs").write_bytes((ASSETS/"native_ipc_main.cjs").read_bytes())
        (directory/"contract.json").write_text(json.dumps(profile,ensure_ascii=False),"utf8")
        (directory/"preload.cjs").write_bytes(blob)
        (directory/"index.html").write_text('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'"><title>IPC</title>')
        for name in ("requests.jsonl", "replies.jsonl"):
            (directory / name).touch()
        job = create_owned_job()
        backend = broker = None
        try:
            with (output/"backend.log").open("wb") as bl,(output/"electron.log").open("wb") as el:
                env=exec_env(ProjectIsolation(network="none"),clean_environ())
                env["FORCHAT_SANDBOX_WORKSPACE"]=str(src.parent)
                backend=processes.spawn([str(node),"--preserve-symlinks","--preserve-symlinks-main","-e",
                    "require(require('node:path').resolve(process.argv[1]))",relay.name,adapter.relative_to(src).as_posix()],
                    cwd=src,env=env,sandbox=True,run_job=job,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=bl,
                    text=False,encoding=None,errors=None)
                host_env=clean_environ()
                for key in ("NODE_OPTIONS","NODE_PATH","ELECTRON_RUN_AS_NODE","ELECTRON_RENDERER_URL"):
                    host_env.pop(key,None)
                broker=processes.spawn([str(exe),"--disable-gpu","--no-error-dialogs","--disable-breakpad",
                        "--disable-background-networking","--user-data-dir="+str(directory/"profile"),str(directory)],
                        cwd=directory,env=host_env,run_job=job,stdin=subprocess.DEVNULL,stdout=el,stderr=el)
                _pump(backend,broker,directory,time.monotonic()+135)
        finally:
            close(job)
            for child in (backend,broker):
                if child:
                    child.wait(timeout=10)
                    processes.release(child)
                    for pipe in (child.stdin,child.stdout):
                        if pipe:
                            pipe.close()
            receipt["phases"]=_lines(directory/"phases.jsonl")
            receipt["checks"]=_lines(directory/"rows.jsonl")
            receipt["broker_exit"]=None if broker is None else broker.returncode
    receipt["passed"]=(receipt["broker_exit"]==0 and bool(receipt["phases"]) and receipt["phases"][-1].get("stage")=="complete"
                       and sorted(c["ipc_case"] for c in receipt["checks"])==sorted(expected)
                       and all(c.get("passed") is True for c in receipt["checks"]))
