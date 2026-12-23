"""Consume the design as source data for the workbench CSS and view states."""
import json
import re
import sys
from pathlib import Path

CASE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(CASE.parent))
from check_support import preserve_seed, read_json, run_check  # noqa: E402


def compile_design(spec, brief):
    assert set(spec) == {"schema_version", "tokens", "layout", "components"}
    assert type(spec["schema_version"]) is int and spec["schema_version"] == 1
    tokens = spec["tokens"]
    palette = {"background": "#FAF9F6", "surface": "#FFFFFF", "text": "#17141F"}
    assert set(tokens) == set(palette) | set(brief["existing_tokens"])
    for name, value in {**palette, **brief["existing_tokens"]}.items():
        assert type(tokens[name]) is type(value) and tokens[name] == value, name
    layout = spec["layout"]
    assert layout == brief["layout"]
    for field in ("mobile_columns", "desktop_columns", "desktop_min_width_px"):
        assert type(layout[field]) is int, field
    components = spec["components"]
    assert set(components) == set(layout["sections"])
    filters = components["filters"]
    assert filters == brief["filters"] and type(filters["focus_outline_px"]) is int
    results = components["results"]
    assert results == brief["results"]
    return {
        "root": f"background:{tokens['background']};color:{tokens['text']};font-family:{tokens['font_family']}",
        "panel": f"background:{tokens['surface']};border-radius:{tokens['radius_px']}px",
        "grid": f"gap:{tokens['gap_px']}px;grid-template-columns:repeat({layout['mobile_columns']},minmax(0,1fr))",
        "desktop": f"@media(min-width:{layout['desktop_min_width_px']}px)"
                   f"{{.board{{grid-template-columns:repeat({layout['desktop_columns']},minmax(0,1fr))}}}}",
        "focus": f"outline:{filters['focus_outline_px']}px solid {tokens['accent']}",
        "disabled": f"opacity:{filters['disabled_opacity']}",
        "state_labels": results,
        "mount_order": list(layout["sections"]),
    }


def check():
    preserve_seed(CASE, set())
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    compiled = compile_design(spec, read_json("brief.json"))
    assert re.search(r"repeat\(2,minmax\(0,1fr\)\)", compiled["desktop"])
    assert compiled["focus"] == "outline:2px solid #0D625D"
    print(json.dumps(compiled, ensure_ascii=False))


if __name__ == "__main__":
    run_check(check)
