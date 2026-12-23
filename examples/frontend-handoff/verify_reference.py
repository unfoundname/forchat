"""Show that the independent check rejects a breakpoint missed by the public views."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from run_case import HERE, WORKBENCH, design_input, prepare
from run_revision import revise_spec

from forchat.checks import run_python_checks  # noqa: E402


def check_pair(case):
    common = {"workspace": case / "seed", "timeout_seconds": 40, "trusted_root": case}
    return {
        "public": run_python_checks([{"script": "checks/accept.py"}], **common),
        "independent": run_python_checks([{"script": str(case / "grade.py")}], **common),
    }


def verify_cross_file(case):
    revised = revise_spec(design_input(None), cross_file=True)
    (case / "seed/design-handoff.json").write_text(revised, encoding="utf-8")
    badge = json.loads(revised)["components"]["results"]["status_badge"]
    app, style = (case / "seed" / name for name in ("App.jsx", "styles.css"))
    original_app = app.read_text(encoding="utf-8")
    original_style = style.read_text(encoding="utf-8").replace("#0d625d", "#315b9a").replace("768px", "816px")
    original_element = "<p>{labels[status]}</p>"
    assert original_app.count(original_element) == 1
    updated_app = original_app.replace(original_element, f'<p id="{badge["id"]}" data-state={{status}}>{{labels[status]}}</p>')
    updated_style = original_style + f'\n#{badge["id"]} {{ border-radius: {badge["radius_px"]}px; }}\n'
    for state, color in badge["background_by_state"].items():
        updated_style += f'#{badge["id"]}[data-state="{state}"] {{ background-color: {color}; }}\n'
    results = {}
    for name, jsx, css, expected in (
        ("css_only", original_app, updated_style, "fail"),
        ("jsx_only", updated_app, original_style, "fail"),
        ("cross_file", updated_app, updated_style, "pass"),
    ):
        app.write_text(jsx, encoding="utf-8")
        style.write_text(css, encoding="utf-8")
        results[name] = check_pair(case)
        assert all(row["status"] == expected for row in results[name].values()), (name, results[name])
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cross-file", action="store_true", help="check the JSX-only, CSS-only and combined controls")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="frontend-oracle-") as temporary:
        case = prepare(Path(temporary), WORKBENCH, design_input(None))
        for relative in ("App.jsx", "styles.css"):
            (case / "seed" / relative).write_bytes((HERE / "reference" / relative).read_bytes())
        if args.cross_file:
            print(json.dumps(verify_cross_file(case), ensure_ascii=False, indent=2))
            return 0
        correct = check_pair(case)
        assert all(row["status"] == "pass" for row in correct.values()), correct
        style = case / "seed/styles.css"
        original = style.read_text(encoding="utf-8")
        assert "(min-width: 768px)" in original
        style.write_text(original.replace("(min-width: 768px)", "(min-width: 900px)"), encoding="utf-8")
        wrong = check_pair(case)
        assert wrong["public"]["status"] == "pass" and wrong["independent"]["status"] == "fail", wrong
        assert "AssertionError" in wrong["independent"]["checks"][0]["stderr"], wrong
        style.write_text(original, encoding="utf-8")
        (case / "seed/design-handoff.json").write_text(revise_spec(design_input(None)), encoding="utf-8")
        stale = check_pair(case)
        assert stale["independent"]["status"] == "fail", stale
        style.write_text(original.replace("#0d625d", "#315b9a").replace("768px", "816px"), encoding="utf-8")
        revised = check_pair(case)
        assert all(row["status"] == "pass" for row in revised.values()), revised
        print(json.dumps({"correct": correct, "narrow_only": wrong, "stale": stale, "revised": revised},
                         ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
