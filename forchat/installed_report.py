"""Publish a portable assertion index from real installed-app receipts."""
import html
import json
import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote

from .atomic_file import write_atomic_text
from .installed_delivery import digest, installed_case_matches, installer_digest
from .primitives import EventLog


def write_installed_report(directory: Path) -> Path:
    events=list(EventLog.iter_existing(directory, require_complete=True))
    cases=[e for e in events if e["type"]=="installed_case"]
    root=next((e["worker_id"] for e in events if e["type"]=="worker_created" and not e.get("parent")),None)
    terminal=next((e for e in reversed(events) if e["type"]=="report" and e["worker_id"]==root),{})
    def esc(v):
        return html.escape(str(v))
    content=['<!doctype html><meta charset="utf-8"><title>安装交付验收记录</title>',
             '<style>body{max-width:1080px;margin:32px auto;padding:0 24px;font:15px/1.65 system-ui;color:#25272b}'
             'summary{cursor:pointer;padding:8px 0;font-weight:600}article{padding:8px 16px;background:#f4f4f4;margin:6px 0}'
             'pre{white-space:pre-wrap;overflow-wrap:anywhere}img{max-width:100%;max-height:500px}</style>',
             '<h1>安装交付验收记录</h1>', '<p>'+esc(terminal.get("report",{}).get("summary","尚无最终签收"))+'</p>']
    if terminal.get("report",{}).get("verdict")=="PASS":
        manifest=next(e["manifest"] for e in reversed(events) if e["type"]=="installer_frozen")
        latest={event["case"]:event for event in cases if event["formal"]}
        if not latest or any(not event["ok"] or not installed_case_matches(event, manifest) for event in latest.values()):
            raise ValueError("正式回执未全部绑定已签安装件")
        source=Path(manifest["installer"])
        if installer_digest(source) != manifest["installer_sha256"]:
            raise ValueError("已验安装文件发生变化，须冻结新候选并复验")
        published=directory/"artifacts"/source.name
        if not published.is_file() or digest(published)!=manifest["installer_sha256"]:
            with NamedTemporaryFile(dir=published.parent,delete=False) as handle:
                temporary=Path(handle.name)
            try:
                shutil.copyfile(source,temporary)
                if digest(temporary)!=manifest["installer_sha256"]:
                    raise ValueError("发布副本与已验安装件不匹配")
                os.replace(temporary,published)
            finally:
                temporary.unlink(missing_ok=True)
        content.append('<p><a href="'+quote(published.name)+'">下载已验安装包</a>　SHA-256　<code>'+
                       esc(manifest["installer_sha256"])+'</code></p>')
    for event in cases:
        index=directory/event["path"]
        rec=json.loads(index.read_text(encoding="utf8"))
        title=f"{rec['case']} · {'正式' if rec['formal'] else '探查'} · {'通过' if rec['ok'] else '未通过'}"
        content.extend(['<details><summary>'+esc(title)+'</summary>',
                        '<p>安装件 SHA-256 <code>'+esc(rec['installer_sha256'])+'</code></p>'])
        if rec.get("error"):
            content.append('<pre>'+esc(rec["error"])+'</pre>')
        for s in rec["assertions"]:
            content.extend(['<article><b>'+esc(f"{s['visit']}.{s['step']}　{s.get('label',s['expected'].get('op',''))}　{s['status']}")+'</b>',
                            '<pre>'+esc(json.dumps(s['expected'],ensure_ascii=False))+'</pre>',
                            '<pre>'+esc(s.get('actual','未执行'))+'</pre>'])
            if s.get('screenshot'):
                shot=Path(s['screenshot'])
                if shot.parent==Path('artifacts'):
                    content.append('<details><summary>查看此步实拍</summary><img loading="lazy" src="'+quote(shot.name)+'"></details>')
            content.append('</article>')
        content.append('</details>')
    target=directory/'artifacts'/'installed-delivery.html'
    write_atomic_text(target,'\n'.join(content))
    return target
