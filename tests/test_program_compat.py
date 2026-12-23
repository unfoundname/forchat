"""Regression forms observed in long-running Workers; no direct host object access."""

import json

import pytest

from forchat.primitives.tool_program import ProgramError, ToolProgram


def test_project_queries_support_pure_set_operations_and_skip_unused_imports():
    program = ToolProgram(set(),lambda _:[],lambda:False)
    assert json.loads(program.run("import pathlib\ninspect(sorted({1,2} | {2,3}.union({3,4})))")) == [1,2,3,4]
    for source in ("import os\nprint(os.getcwd())", "import pathlib\ninspect(pathlib.Path('.'))",
                   "inspect(2 | 1)"):
        with pytest.raises(ProgramError):
            ToolProgram(set(),lambda _:[],lambda:False).run(source)


def test_single_underscore_in_query_unpacking_does_not_open_private_attributes():
    code = "for _, title in enumerate(['first','second']):\n    inspect(title)"
    assert ToolProgram(set(),lambda _:[],lambda:False).run(code).splitlines() == ["first", "second"]
    for source in ("_secret = 7", "x = 1\ninspect(x._hidden)"):
        with pytest.raises(ProgramError):
            ToolProgram(set(),lambda _:[],lambda:False).run(source)


def test_non_query_tool_error_lists_grants_and_next_action():
    with pytest.raises(ProgramError, match="inspect.*read.*程序外"):
        ToolProgram({"read"}, lambda items:[], lambda:False).run('tools.inspect(view="status")')


def test_regex_on_a_large_existing_tool_result_remains_bounded():
    pytest.importorskip("regex")
    from forchat.primitives.program_data import namespace_call

    text = "x" * 190_000 + " marker"
    assert namespace_call("re", "findall", ["marker", text]) == ["marker"]
    with pytest.raises(ProgramError, match="过大|超时"):
        namespace_call("re", "findall", ["x", text])


def test_data_inspection_uses_only_strings_and_static_query_targets():
    requests = []

    def invoke(items):
        requests.extend(items)
        return ["line one\nline two" for _ in items]

    result = ToolProgram({"read"}, invoke, lambda: False).run("""
import tools
import json as _j
opts=[dict(path=p,offset=1,limit=2) for p in ["a.txt","b.txt"]]
texts=parallel([tools.read(**kw) for kw in opts])
t=texts[0]
inspect([type(t).__name__,type(t.splitlines()),_j.loads('{"age":50}')["age"]])
inspect(t.splitlines().__str__())
inspect("page %d-%d" % (1,2))
inspect(read(path="a.txt").splitlines()[0])
""")
    assert requests == [("read", {"path": p, "offset": 1, "limit": 2}) for p in ("a.txt", "b.txt")] + [
        ("read", {"path": "a.txt"})
    ]
    header, lines, page, first = result.splitlines()
    assert json.loads(header) == ["str", "list", 50]
    assert lines == "['line one', 'line two']" and page == "page 1-2" and first == "line one"


@pytest.mark.parametrize(
    "source",
    [
        "inspect(type(1).__bases__)",
        "inspect(type(1).__name__.__class__)",
        "inspect(type('X',(),{}))",
        "tools.write(**dict(path='x'))",
        "tools.call(**dict(name='read',path='x'))",
        "tools.read(path='x',**dict(path='y'))",
        "import subprocess\ninspect(subprocess.run('x'))",
        "inspect('%9999999999s' % 'x')",
        "inspect('%s' % ('x','y'))",
    ],
)
def test_compat_syntax_cannot_escape_or_expand_without_bounds(source):
    with pytest.raises(ProgramError):
        ToolProgram({"read"}, lambda _: pytest.fail("forbidden request"), lambda: False).run(source)


def test_json_read_auto_completes_only_a_proven_first_page():
    rows = [str(i) + "," for i in range(1, 302)]
    rows[0] = "[1,"
    rows[-1] = "301]"
    body = "".join(f"{i:>4} | {line}\n" for i, line in enumerate(rows, 1))
    first = (
        "".join(body.splitlines(keepends=True)[:300])
        + "\n...（共 301 行，本次显示 1-300；用 offset/limit 继续读）"
    )
    calls = []

    def invoke(call):
        calls.extend(call)
        return [body if "limit" in call[0][1] else first]

    tool = ToolProgram({"read"}, invoke, lambda: False)
    assert tool.run('r=tools.read(path="result.json")\ninspect(len(loads(r)))') == "301"
    assert calls == [("read", {"path": "result.json"}), ("read", {"path": "result.json", "limit": 301})]
    with pytest.raises(ProgramError, match="变化"):
        ToolProgram(
            {"read"},
            lambda _: [first] if not _[0][1].get("limit") else [body.replace("[1,", "[2,")],
            lambda: False,
        ).run('import json\ninspect(json.loads(tools.read(path="result.json")))')


def test_no_implicit_paging_for_strings_manual_limits_or_oversized_totals():
    page = "   1 | [\n...（共 999999 行，本次显示 1-1；用 offset/limit 继续读）"
    calls = []

    def invoke(items):
        calls.extend(items)
        return [page]

    with pytest.raises(ProgramError, match="limit"):
        ToolProgram({"read"}, invoke, lambda: False).run('inspect(loads(tools.read(path="data.json")))')
    assert len(calls) == 1
    with pytest.raises(ProgramError, match="limit"):
        ToolProgram(
            {"read"},
            lambda _: [page.replace("999999", "2")] if "offset" in _[0][1] else pytest.fail("extra read"),
            lambda: False,
        ).run('inspect(loads(tools.read(path="data.json",offset=1,limit=1)))')


def test_repeated_read_is_local_to_one_program_and_only_real_queries_count():
    seen = []

    def query(batch):
        seen.extend(batch)
        return [str(len(seen)) for _ in batch]

    code = """def take(p, limit=12):
    return tools.read(path=p)[:limit]
for i in range(96):
    a=take('data.txt')
inspect(a)"""
    for i in (1, 2):
        program = ToolProgram({"read"}, query, lambda: False)
        assert program.run(code) == str(i)
        assert len(seen) == i and program.calls == 1 and program.reused == 95


@pytest.mark.parametrize(
    "code",
    [
        "def query(path=tools.read(path='x')): return path",
        "def f(a=1): return f(a)\nf()",
        "def f(a=1): return a\ninspect(f(1,2))",
        "tools.call('write',**dict(path='a'))",
    ],
)
def test_helper_defaults_never_execute_code_or_grant_access(code):
    with pytest.raises(ProgramError):
        ToolProgram({"read"}, lambda _: pytest.fail("no external calls"), lambda: False).run(code)


def test_actionable_diagnostic_identifies_the_failing_statement():
    with pytest.raises(ProgramError, match="第 2 行"):
        ToolProgram(set(), lambda _: [None], lambda: False).run("items=[]\ninspect(items[0])")


def test_program_data_probe_reads_json_fields_not_host_attributes():
    from forchat.tool_output import ToolOutput

    value = ToolOutput("line",{"text":"payload", "total":14})
    program=ToolProgram({"read"}, lambda calls:[value for _ in calls],lambda:False)
    result=program.run("""
r = tools.read(path='a.ts')
inspect(hasattr(r,'text'), getattr(r,'text'), getattr(r,'total',0))
inspect(hasattr(r,'value'), getattr(r,'missing',42))
inspect(next((i for i in range(8) if i > 3),None))
""")
    assert result.splitlines()==["true payload 14", "false 42", "4"]
    for source in ("getattr('a','__class__')", "hasattr('x','__dict__')", "getattr('x','upper')"):
        with pytest.raises(ProgramError):
            ToolProgram(set(), lambda _: [],lambda:False).run(source)


def test_program_pattern_iteration_exposes_offsets_not_regex_objects():
    pytest.importorskip("regex")
    program=ToolProgram(set(),lambda _:[],lambda:False)
    reply=program.run("""
import re
pat=re.compile('(ab)',re.I)
for m in pat.finditer('aBab'):inspect(m.start(),m.end(1),m.group(1))
inspect(pat.search('XXab').start())
inspect(pat.findall('aB'))
""")
    assert reply.splitlines()==["0 2 aB","2 4 ab","2",'["aB"]']
    with pytest.raises(ProgramError):
        program.run("import re\nx=re.compile('(?R)')")
    with pytest.raises(ProgramError):
        program.run("import re\ninspect(re.compile('abc').__class__)")


def test_next_generator_only_reads_until_the_first_result():
    seen=[]
    def invoke(batch):
        seen.extend(batch)
        return ["a" for _ in batch]
    result=ToolProgram({"read"},invoke,lambda:False).run(
        "inspect(next((read(path=f) for f in ['a','b'] if f), 'missing'))")
    assert result=="a" and seen==[("read",{"path":"a"})]


def test_glob_import_uses_only_the_same_authorized_query():
    calls=[]
    def invoke(items):
        calls.extend(items)
        return ["a.txt"]
    source="import glob\ninspect(glob(pattern='*.txt'))"
    assert ToolProgram({"glob"},invoke,lambda:False).run(source)=="a.txt"
    assert calls==[("glob",{"pattern":"*.txt"})]
    with pytest.raises(ProgramError, match="tools.read"):
        ToolProgram({"read"},invoke,lambda:False).run(source)
    assert len(calls)==1
