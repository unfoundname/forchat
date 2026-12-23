"""Read case initialization scripts only from the exact candidate archive."""
from dataclasses import dataclass
import hashlib
from io import BytesIO
import re
import stat
from zipfile import BadZipFile, ZipFile


_LIMIT = 64 * 1024


@dataclass(frozen=True)
class CaseInitScript:
    sha256: str
    source: str


def validate_case_init_script(case):
    if "init_script" not in case:
        return
    script = case["init_script"]
    if not isinstance(script, dict) or set(script) != {"path", "sha256"}:
        raise ValueError(f"{case['id']}.init_script 需要 path 和 sha256")
    path, digest = script["path"], script["sha256"]
    if (not isinstance(path, str) or not 1 <= len(path) <= 256 or not path.endswith(".js")
            or any(c in path for c in "\\:\x00") or any(part in ("", ".", "..") for part in path.split("/"))):
        raise ValueError(f"{case['id']}.init_script.path 须为候选归档内的 .js 相对路径")
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError(f"{case['id']}.init_script.sha256 须为冻结脚本的 SHA-256")


def _script(archive, member):
    mode = stat.S_IFMT(member.external_attr >> 16)
    # Git ZIP uses DOS regular entries with no Unix mode for ordinary files.
    if (member.is_dir() or mode not in (0, stat.S_IFREG) or member.external_attr & 0x410
            or not 0 < member.file_size <= _LIMIT):
        raise ValueError(f"初始化脚本须为不超过 64 KiB 的普通 .js 文件：{member.filename}")
    try:
        with archive.open(member) as file:
            data = file.read(_LIMIT + 1)
        if len(data) != member.file_size:
            raise ValueError
        return CaseInitScript(hashlib.sha256(data).hexdigest(), data.decode("utf8"))
    except (BadZipFile, OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"初始化脚本无法从归档读取为 UTF-8：{member.filename}") from exc


def archived_case_init_scripts(data, cases):
    declarations = {case["id"]: case["init_script"] for case in cases if "init_script" in case}
    if not declarations:
        return {}
    wanted = {script["path"] for script in declarations.values()}
    sources = {}
    with ZipFile(BytesIO(data)) as archive:
        for member in archive.infolist():
            if member.filename in wanted:
                if member.filename in sources:
                    raise ValueError(f"候选归档重复声明初始化脚本：{member.filename}")
                sources[member.filename] = _script(archive, member)
    scripts = {}
    for case_id, declaration in declarations.items():
        path = declaration["path"]
        source = sources.get(path)
        if source is None:
            raise ValueError(f"{case_id}.init_script 不在候选提交的归档中：{path}")
        if source.sha256 != declaration["sha256"]:
            raise ValueError(f"{case_id}.init_script 哈希与冻结声明不符：{path}")
        scripts[case_id] = source
    return scripts
