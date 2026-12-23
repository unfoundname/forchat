"""A missing file is visible to the caller, but must not erase sibling reads."""
import json

from test_program_tools import run_program


def test_program_keeps_available_data_and_explains_missing_paths(tmp_path):
    code = """rows = parallel([tools.read(path=p) for p in ['a.txt','bb.txt','b.txt']])
inspect([r.text.splitlines()[-1] for r in rows if r.complete])
"""
    rt, seen = run_program(tmp_path, code)
    msg, = [m["content"] for m in seen[-1][0] if m["role"] == "tool"]
    assert "export class A" in msg and "export class B" in msg
    assert "缺失" in msg and "bb.txt" in msg and "b.txt" in msg
    reads = [e for e in rt.log.iter_events("tools") if e["type"]=="tool_result" and e["tool"]=="read"]
    assert len(reads) == 3
    missing, = [r for r in reads if r["tool_execution"]!="ok"]
    assert missing["value"]["state"] == "missing" and not missing["value"]["complete"]
    assert "b.txt" in missing["value"]["suggestions"]
    assert "private intermediate" not in json.dumps(seen[-1][0])


def test_program_never_treats_a_denial_as_a_missing_file(tmp_path):
    rt, seen = run_program(tmp_path, "inspect([r.text for r in parallel([tools.read(path=p) for p in ['a.txt','../outside']])])")
    msg, = [m["content"] for m in seen[-1][0] if m["role"] == "tool"]
    assert "错误" in msg and "export class A" not in msg
    assert not rt.log.query(type="program_finished")[0]["passed"]


def test_program_filter_can_mix_regex_predicates_and_literal_includes(tmp_path):
    code = """for p in ['a.txt', 'b.txt']:
 s=tools.read(path=p).text
 inspect([line for line in s.splitlines() if p.includes('b.') or any(bool(re.search(word,line)) for word in ['class', 'export'])])
"""
    rt, seen = run_program(tmp_path, code)
    msg, = [m["content"] for m in seen[-1][0] if m["role"] == "tool"]
    assert "class A" in msg and "class B" in msg and msg.count("private intermediate") == 1
    assert rt.log.query(type="program_finished")[0]["passed"]
