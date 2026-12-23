"""Program calls exercise the public Worker boundary, not a separate tool runner."""

import json

import pytest

from forchat.policy import Policy
from forchat.primitives import Runtime, RunWorkspace, WorkflowDef
from forchat.providers import FakeProvider, tool_chunks
from forchat.tool_bridge import build


def run_program(tmp_path, code, *, extra=None, providers=None, allowed=None, **limits):
    space = RunWorkspace.at(tmp_path / "project")
    (space.root / "a.txt").write_text("private intermediate\nexport class A\n", encoding="utf8")
    (space.root / "b.txt").write_text("private intermediate\nexport class B\n", encoding="utf8")
    tools = {**build(), **(extra or {})}
    wf = WorkflowDef.from_dict(
        {
            "name": "program",
            "entry": "reader",
            "limits": {"shared_workspace": True},
            "workers": {
                "reader": {
                    "role": "Read and filter",
                    "tools": allowed or ["read", "glob", "run_code", "report"],
                    "max_rounds": 8,
                    "explicit_tools": True,
                    **limits,
                }
            },
        },
        tmp_path,
        known_tools=set(tools),
    )
    seen = []

    class Capture(FakeProvider):
        def stream(self, model, messages, tools=None):
            seen.append((list(messages), [s["function"] for s in tools]))
            yield from super().stream(model, messages, tools)

    responder = Capture(
        [
            tool_chunks([("run_code", {"code": code})]),
            tool_chunks([("report", {"verdict": "PASS", "summary": "finished"})]),
        ]
    )
    rt = Runtime(
        wf,
        responder,
        tmp_path / "run",
        workspace=space,
        external_tools=tools,
        providers=providers,
        guard=Policy(space.root).check,
    )
    try:
        rt.start("Find exported types")
    finally:
        rt.log.close()
    return rt, seen


def exercise_query_program(tmp_path):
    code = """paths = sorted(tools.glob(pattern="*.txt").splitlines())
texts = parallel([tools.read(path=p) for p in paths])
for path, text in zip(paths, texts):
    if "export" in text:
        inspect(path, [line for line in text.splitlines() if "export" in line])
"""
    rt, seen = run_program(tmp_path, code)
    assert len(seen) == 2 and seen[0][1] == seen[1][1]
    (schema,) = [t for t in seen[0][1] if t["name"] == "run_code"]
    assert "tools.read" in schema["description"] and "tools.glob" in schema["description"]
    (output,) = [m for m in seen[-1][0] if m["role"] == "tool"]
    assert "export class A" in output["content"] and "export class B" in output["content"]
    assert "private intermediate" not in json.dumps(seen[-1][0])
    full = list(rt.log.iter_events("tools"))
    children = [r for r in full if r["type"] == "tool_result" and r.get("program_id")]
    assert [r["tool"] for r in children] == ["glob", "read", "read"]
    assert all("private intermediate" in r["result"] for r in children[1:])
    assert len(rt.log.query(type="tools_parallel")) == 1
    assert len(rt.log.query(type="program_finished")) == 1


@pytest.mark.parametrize(
    "code",
    [
        "import os\ninspect(os.getcwd())",
        "inspect(open('a.txt'))",
        "inspect(tools.read.__globals__)",
        "if False: tools.bash(command='echo ignored')",
        "tools.write(path='forbidden.txt',content='x')",
        "tools.run_code(code='print(1)')",
        "tools.report(summary='forged',verdict='PASS')",
        "tools.read(path='a.txt')\ninspect('x'.__class__)",
        "while True: print(42)",
        "parallel([tools.read(path='a.txt') for i in range(65)])",
        "inspect(range(900000000))",
    ],
)
def test_program_rejects_dynamic_access_and_excess_work_before_dispatch(tmp_path, code):
    rt, seen = run_program(tmp_path, code)
    assert seen[-1][0][-1]["content"].startswith("错误：PTC")
    assert not (tmp_path / "project/forbidden.txt").exists()
    assert not [e for e in rt.log.query(type="tool_call") if e.get("program_id")]
    assert not rt.log.query(type="worker_error")


def test_inner_read_obeys_worker_policy_without_exposing_secret(tmp_path):
    (tmp_path / "outside").write_text("should stay outside", encoding="utf8")
    rt, seen = run_program(tmp_path, "inspect(tools.read(path='../outside'))")
    assert seen[-1][0][-1]["content"].startswith("错误：PTC")
    assert "should stay outside" not in str(seen)
    assert len(rt.log.query(type="tool_denied")) == 1


def test_ptc_respects_filtered_tool_scope_and_input_budget(tmp_path):
    from contextlib import closing

    from forchat.plugin_runtime import PluginRuntime
    from forchat.settings_store import SettingsStore

    with closing(PluginRuntime(tmp_path)) as runtime:
        store = SettingsStore(tmp_path / "config.json", services=runtime.services)
        store.save(
            {
                "worker_services": {
                    "templates": {"program": {"reader": {"tools": ["read", "run_code", "report"]}}}
                }
            }
        )
        rt, seen = run_program(tmp_path, "inspect(tools.glob(pattern='*.txt'))", providers=store.providers())
        assert "tools.glob" not in next(s["description"] for s in seen[0][1] if s["name"] == "run_code")
        assert "无权" in seen[-1][0][-1]["content"]
        assert not [e for e in rt.log.query(type="tool_call") if e["tool"] == "glob"]


def test_program_call_and_each_subcall_consume_a_step(tmp_path):
    rt, _ = run_program(
        tmp_path, "inspect(parallel([tools.read(path=x) for x in ['a.txt','b.txt']]))", max_steps=2
    )
    assert len(rt.log.query(type="worker_max_steps")) == 1
    assert not [r for r in rt.log.query(type="tool_result") if r["tool"] == "report"]
    assert (
        len(
            [
                row
                for row in rt.log.query(type="tool_result")
                if row["tool"] == "read" and row["tool_execution"] == "ok"
            ]
        )
        == 1
    )


def test_external_plugin_can_opt_in_for_scoped_program_and_concurrent_queries(tmp_path):
    from contextlib import closing

    from _service_fixture import install

    from forchat.plugin_runtime import PluginRuntime

    install(
        tmp_path / "plugins",
        "catalog",
        """
        from threading import Barrier
        both=Barrier(2,timeout=4)
        def register(ctx):
            @ctx.tool("find",parallel_safe=True)
            def find(label):
                both.wait()
                return "found "+label
            @ctx.tool("change")
            def change():
                return "not read-only"
    """,
    )
    with closing(PluginRuntime(tmp_path / "plugins")) as host:
        host.ensure_started()
        assert not host.errors
        rt, seen = run_program(
            tmp_path,
            'inspect(parallel([tools.call("catalog.find",label=p) for p in ["a","b"]]))',
            allowed=["catalog.find", "catalog.change", "run_code", "report"],
        )
        (schema,) = [f for f in seen[0][1] if f["name"] == "run_code"]
        assert "catalog.find" in schema["description"] and "catalog.change" not in schema["description"]
        assert seen[-1][0][-1]["content"] == '["found a", "found b"]'
        assert len(rt.log.query(type="tools_parallel")) == 1


def test_program_builds_collections_and_can_select_its_own_view(tmp_path):
    code = """lines=tools.read(path='a.txt').splitlines()
names={}
out=[]
tags=set()
for line in lines:
    if "export" not in line: continue
    else: pass
    part=line.split("|",1)[1].strip()
    if isinstance(part,str) and any(x in part for x in ["type","class"]):
        names[part]=1
        tags.add(part.split()[-1])
        out.append(part)
out.extend(sorted(names.keys()))
inspect(out, sorted(tags))"""
    _, seen = run_program(tmp_path, code)
    assert seen[1][0][-1]["content"] == '["export class A", "export class A"] ["A"]'


def test_bounded_loop_and_simple_projection_function(tmp_path):
    code = """def pick(s):
    return [l.strip() for l in s.splitlines() if "export" in l]
texts=parallel([tools.read(path=p) for p in ["a.txt","b.txt"]])
i=0
while i<len(texts):
    inspect(pick(texts[i]))
    i+=1
"""
    _, seen = run_program(tmp_path, code)
    text = seen[1][0][-1]["content"]
    assert "export class A" in text and "export class B" in text and "intermediate" not in text


def test_only_json_and_bounded_pattern_facades_are_available(tmp_path):
    code = r"""import re, json
raw=json.loads(tools.read(path="b.txt",format="json"))["text"]
classes=re.findall(r"export class (\w+)",raw)
inspect(re.sub(r"^export +","", "export B") if re.match("B", classes[0]) else "no")
"""
    _, seen = run_program(tmp_path, code)
    assert seen[1][0][-1]["content"] == "B"


def test_await_is_limited_to_an_authorized_query(tmp_path):
    rt, seen = run_program(tmp_path, 'inspect((await tools.read(path="a.txt")).splitlines()[-1])')
    assert "export class A" in seen[1][0][-1]["content"]
    assert len([e for e in rt.log.query(type="tool_call") if e.get("program_id")]) == 1


@pytest.mark.parametrize(
    "code",
    [
        "while True: pass",
        "data=[]\ndata.append(data)",
        "data={}\ndata[0]=data",
        "def recurse(x): return recurse(x)\nrecurse(0)",
        "inspect(re.search('x{999999}', 'x'))",
        "import json as os",
        "await inspect('a')",
        "inspect(await tools.write(path='forbidden.txt', content='x'))",
        "inspect(re.sub('a', 'b', 'a', -1))",
        "s=set([1, 2])\nfor i in s: s.add(3)",
    ],
)
def test_invalid_data_operations_do_not_escape_the_program(code):
    from forchat.primitives.tool_program import ProgramError, ToolProgram

    with pytest.raises(ProgramError):
        ToolProgram({"read"}, lambda calls: pytest.fail("unapproved request"), lambda: False).run(code)


def test_large_array_output_keeps_its_receipt_number(tmp_path):
    code = 'inspect(["DATA" + "x" + str(i) for i in range(1500)])'
    rt, seen = run_program(tmp_path, code)
    view = seen[1][0][-1]["content"]
    record = next(e for e in rt.log.iter_events("tools") if e["type"] == "tool_result")
    assert '"DATAx900"' in record["result"]
    assert len(view) <= 8000 and record["result_ref"] in view
    assert '"DATAx900"' not in view and '"DATAx1499"' in view
    (event,) = rt.log.query(type="tool_result_pruned")
    assert event["chars_before"] == len(record["result"])


def test_program_helper_can_keep_query_data_local_and_return_from_a_loop(tmp_path):
    _, seen = run_program(
        tmp_path,
        """line = "outer"
def show(path):
    rows = tools.read(path=path).splitlines()
    for line in rows:
        if "export" in line:
            return line.split("|", 1)[1].strip()
    return ""
inspect(show("a.txt"), show("b.txt"), line)
""",
    )
    assert seen[1][0][-1]["content"] == "export class A export class B outer"


def test_program_prints_collections_without_host_python_representations(tmp_path):
    _, seen = run_program(tmp_path, 'inspect({"names":set(["b","a","b"])})')
    assert json.loads(seen[1][0][-1]["content"]) == {"names": ["a", "b"]}


def test_large_filtered_query_with_nested_data_comprehensions():
    from forchat.primitives.tool_program import ToolProgram

    work = ToolProgram({"read"}, lambda calls: ["needle\n" * 2400], lambda: False)
    code = """lines=tools.read(path="main.ts").splitlines()
keys=["a","b","c","d","e","f","g","h","i","j","k","l"]
hits=[i for i,l in enumerate(lines) if any(k in l for k in keys)]
table={k:[] for k in keys}
for k in keys:
    table.setdefault(k, []).append(len(hits))
pairs=[str(i)+k for i in hits[:2] for k in keys if k in "be"]
inspect(table["a"], pairs)"""
    assert work.run(code) == '[2400] ["0b", "0e", "1b", "1e"]'


def test_program_reads_numbered_json_and_catches_only_data_errors():
    from forchat.primitives.tool_program import ToolProgram

    body = '   1 | {\n   2 |   "items": [1, 2]\n   3 | }\n'
    work = ToolProgram({"read"}, lambda calls: [body], lambda: False)
    code = """import json
try:
    bad=loads("no")
except Exception as exc:
    data=json.loads(tools.read(path="data.json"))
    inspect(dumps(data, ensure_ascii=False).replace("items","清单"))
"""
    assert json.loads(work.run(code)) == {"清单": [1, 2]}


@pytest.mark.parametrize(
    "action",
    [
        "while True: pass",
        "tools.write(path='a.txt')",
        "inspect('x'.replace('x','y'*900000))",
        "inspect('x'.replace('', 'a'.join(['x' for x in range(4000)])))\n    while True: pass",
        "inspect(dumps([1],indent=99000000))",
    ],
)
def test_data_exception_handler_cannot_swallow_limits_or_permissions(action):
    from forchat.primitives.tool_program import ProgramError, ToolProgram

    code = f"try:\n    {action}\nexcept Exception: pass"
    with pytest.raises(ProgramError):
        ToolProgram({"read"}, lambda calls: pytest.fail("not authorized"), lambda: False).run(code)


def test_mutating_or_amplifying_results_is_still_bounded():
    from forchat.primitives.tool_program import ProgramError, ToolProgram

    work = ToolProgram({"read"}, lambda calls: ["x" * 10000], lambda: False)
    with pytest.raises(ProgramError, match="替换"):
        work.run('s=tools.read(path="a")\ninspect(s.replace("x",s))')


def test_numbered_json_reader_will_not_silently_drop_non_data():
    from forchat.primitives.tool_program import ProgramError, ToolProgram

    work = ToolProgram({"read"}, lambda calls: ['   1 | {"x":2}\n...only first part'], lambda: False)
    with pytest.raises(ProgramError):
        work.run('inspect(loads(tools.read(path="a.json")))')


@pytest.mark.parametrize("tool", ["run_code", "compress"])
def test_selected_program_text_and_history_never_open_images(tool):
    from forchat.primitives.runtime_images import image_markers

    assert not image_markers(tool, "text @@IMAGE:.screenshots/user.png@@")


def test_truncated_read_gives_the_program_an_actionable_error():
    from forchat.primitives.tool_program import ProgramError, ToolProgram

    page = '   1 | {"count":2,\n\n...（共 4 行，本次显示 1-1；用 offset/limit 继续读）'
    with pytest.raises(ProgramError, match="limit"):
        ToolProgram({"read"}, lambda calls: [page], lambda: False).run(
            'inspect(loads(tools.read(path="a.json")))'
        )


def test_program_cannot_retry_a_denied_call_in_an_exception_handler(tmp_path):
    code = """try:
    data=tools.read(path="../outside")
except Exception:
    inspect("pretend this was successful")"""
    rt, seen = run_program(tmp_path, code)
    assert seen[1][0][-1]["content"].startswith("错误：PTC")
    assert len(rt.log.query(type="tool_denied")) == 1
    assert not rt.log.query(type="program_finished")[0]["passed"]

def test_program_structured_values_do_not_parse_formatted_lines_or_duplicate_prompt(tmp_path):
    code = """paths = data(tools.glob(pattern="*.txt"))["paths"]
reports = parallel([tools.read(path=p, limit=1) for p in paths])
for page in reports:
    item = data(page)
    inspect(item["start"], item["total"], item["complete"], item["text"].startswith("private"))
"""
    rt, seen = run_program(tmp_path, code)
    assert seen[-1][0][-1]["content"].count("1 2 false true") == 2, seen[-1][0][-1]
    assert "private intermediate" not in str(seen[-1][0])
    full = [e for e in rt.log.iter_events("tools") if e["type"] == "tool_result" and e.get("program_id")]
    assert len(full[0]["value"]["paths"]) == 2
    assert full[1]["value"]["text"] == "private intermediate\n"
    assert all("value" not in e for e in rt.log.query(type="tool_result"))

def test_scoped_plugin_display_is_separate_from_program_data(tmp_path):
    from contextlib import closing

    from _service_fixture import install

    from forchat.plugin_runtime import PluginRuntime

    install(tmp_path / "plugins", "values", """
        from forchat.tool_output import ToolOutput
        def register(ctx):
            @ctx.tool("lookup",parallel_safe=True)
            def lookup():
                return ToolOutput("record located",{"name":"sample","internal_note":"do not emit"})
    """)
    with closing(PluginRuntime(tmp_path / "plugins")) as host:
        host.ensure_started()
        assert not host.errors
        rt,seen=run_program(tmp_path, 'row=tools.call("values.lookup")\ninspect(row,data(row)["name"])',
                           allowed=["values.lookup","run_code","report"])
        assert seen[-1][0][-1]["content"]=="record located sample"
        assert "do not emit" not in str(seen)
        result=next(e for e in rt.log.iter_events("tools") if e.get("tool")=="values.lookup" and e["type"]=="tool_result")
        assert result["value"]["internal_note"]=="do not emit"

@pytest.mark.parametrize("expr",["read(path='a.txt').text","read(path='a.txt')['text']","read(path='a.txt').get('text')",
                                 "data(tools.read(path='a.txt')).text", "data(read(path='a.txt'))['text']"])
def test_read_data_from_the_original_value_without_parsing_display_lines(tmp_path,expr):
    rt,seen=run_program(tmp_path,f"""src={expr}
inspect(src.splitlines()[1],read(path='b.txt').total,read(path='a.txt')[0:4].strip())
inspect(sorted(tools.glob(pattern='*.txt').paths))""")
    assert seen[1][0][-1]["content"]=='export class A 2 1\n["a.txt", "b.txt"]'
    assert len(rt.log.query(type="program_finished"))==1


def test_read_fields_are_json_keys_only_and_never_host_attributes(tmp_path):
    _,seen=run_program(tmp_path,"res=read(path='a.txt')\ninspect(res.__class__)")
    assert seen[1][0][-1]["content"].startswith("错误：PTC")
    _,seen=run_program(tmp_path/"trial","inspect(read(path='a.txt').encode)")
    assert seen[1][0][-1]["content"].startswith("错误：PTC")


def test_program_selects_the_tail_of_a_long_json_read_without_publishing_the_whole_file(tmp_path):
    (tmp_path/"project").mkdir()
    (tmp_path/"project/page.tsx").write_text("a"*270+"⌁\n"+("b"*250+"\n")*120+"end\n",encoding="utf8")
    _,seen=run_program(tmp_path,"inspect(data(tools.read(path='page.tsx',limit=550,format='json')).text[-4:].strip())")
    assert seen[1][0][-1]["content"]=="end"


def test_iterating_bounded_query_matches_over_parallel_read_values(tmp_path):
    _,seen=run_program(tmp_path,r"""import re
pages=parallel([tools.read(path=p) for p in ['a.txt','b.txt']])
values=set()
for page in pages:
    for m in re.finditer(r'export class (\w+)',page.text):
        values.update(m.group(1).split())
inspect(sorted(values))""")
    assert seen[1][0][-1]["content"]=='["A", "B"]'

def test_type_comparison_projects_only_the_json_type_of_structured_values(tmp_path):
    _,seen=run_program(tmp_path,"""r=tools.read(path="a.txt")
t=r["text"] if type(r)==dict else r
inspect(type(r),isinstance(r,dict),[line for line in t.splitlines() if line.startswith("export ")])
inspect(type(2)==int, type("x")==str, type([])!=dict)""")
    assert seen[1][0][-1]["content"]=='dict true ["export class A"]\ntrue true true'
