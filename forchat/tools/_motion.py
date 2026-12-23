"""Timed visual evidence for a declarative interaction on an existing browser page."""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from uuid import uuid4

from ..atomic_file import write_atomic_bytes, write_atomic_text
from .image_montage import compose_montage


_NUMERIC = {"x", "y", "width", "height", "opacity", "border_width", "border_top_width",
            "border_right_width", "border_bottom_width", "border_left_width", "outline_width"}
_STROKE_APPEARANCE = {
    f"{edge}_{field}"
    for edge in ("border_top", "border_right", "border_bottom", "border_left", "outline")
    for field in ("color", "style")
}
_EXACT = {**dict.fromkeys(_STROKE_APPEARANCE, str), "box_shadow": str, "focus_visible": bool}
_EVENTS = {"click": "click", "hover": "pointerover"}
_CAPTURE_MAP = "__forchatMotionCaptures"
_MAX_SAMPLE_LAG_MS = 100

# Measure on the browser's clock, independently of how long transferring each PNG takes.
_ARM = """({key, mapName, selector, trigger, eventType, offsets, watched, strokes}) => {
  const targets = document.querySelectorAll(selector);
  const triggers = document.querySelectorAll(trigger);
  if (targets.length !== 1 || triggers.length !== 1) {
    throw new Error('Motion target and trigger must each match exactly one element.');
  }
  const read = () => {
    const matches = document.querySelectorAll(selector);
    if (matches.length !== 1) return null;
    const element = matches[0];
    const {x, y, width, height} = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    const widthForStyle = (kind, value) => ['none', 'hidden'].includes(kind) ? 0 : parseFloat(value);
    const borders = [
      widthForStyle(style.borderTopStyle, style.borderTopWidth),
      widthForStyle(style.borderRightStyle, style.borderRightWidth),
      widthForStyle(style.borderBottomStyle, style.borderBottomWidth),
      widthForStyle(style.borderLeftStyle, style.borderLeftWidth)
    ];
    return {
      x, y, width, height, opacity: Number(style.opacity),
      border_width: Math.max(...borders),
      border_top_width: borders[0], border_right_width: borders[1],
      border_bottom_width: borders[2], border_left_width: borders[3],
      outline_width: widthForStyle(style.outlineStyle, style.outlineWidth),
      box_shadow: style.boxShadow, focus_visible: element.matches(':focus-visible'),
      ...Object.fromEntries(strokes.map(([name, css]) => [name, style.getPropertyValue(css)]))
    };
  };
  const state = {start: null, samples: {}, timeline: [], animationFrame: null};
  state.samples.before = {actual_ms: null, value: read()};
  let next = 0;
  const sample = () => {
    const elapsed = performance.now() - state.start;
    const due = next < offsets.length && elapsed >= offsets[next][1];
    const value = due || watched.length ? read() : null;
    if (watched.length) {
      const values = value && Object.fromEntries(watched.map(property => [property, value[property]]));
      state.timeline.push({actual_ms: elapsed, value: values});
    }
    while (next < offsets.length && elapsed >= offsets[next][1]) {
      state.samples[offsets[next][0]] = {actual_ms: elapsed, value};
      next += 1;
    }
    if (next < offsets.length) state.animationFrame = requestAnimationFrame(sample);
  };
  const listener = event => {
    if (!event.isTrusted || !event.composedPath().includes(triggers[0])) return;
    document.removeEventListener(eventType, listener, true);
    state.start = performance.now();
    state.animationFrame = requestAnimationFrame(sample);
  };
  state.dispose = () => {
    document.removeEventListener(eventType, listener, true);
    if (state.animationFrame !== null) cancelAnimationFrame(state.animationFrame);
  };
  (window[mapName] ??= new Map()).set(key, state);
  document.addEventListener(eventType, listener, true);
}"""

_ELAPSED = """([mapName, key]) => {
  const start = window[mapName]?.get(key)?.start;
  return start == null ? null : performance.now() - start;
}"""

_READ = """([mapName, key]) => new Promise(resolve => requestAnimationFrame(() => {
  const state = window[mapName]?.get(key);
  resolve({samples: state?.samples ?? {}, timeline: state?.timeline ?? []});
}))"""

_DISPOSE = """([mapName, key]) => {
  window[mapName]?.get(key)?.dispose();
  window[mapName]?.delete(key);
}"""


def _settings(scenario: dict) -> tuple[str, dict, list[int], int, list[dict]]:
    fields = {"id", "selector", "trigger", "sample_ms", "settled_ms", "assertions", "crop_selector"}
    if not isinstance(scenario, dict) or set(scenario) - fields:
        raise ValueError("Motion scenario contains unknown fields or is not an object")
    name = scenario.get("id")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        raise ValueError("Motion id must be a short ASCII file name")
    if any(not isinstance(scenario[key], str) or not scenario[key].strip()
           for key in ("selector", "crop_selector") if key in scenario) or "selector" not in scenario:
        raise ValueError("Motion requires a CSS selector and optionally a stable crop_selector")
    trigger = scenario.get("trigger")
    if (not isinstance(trigger, dict) or set(trigger) != {"type", "selector"}
            or not isinstance(trigger["type"], str) or trigger["type"] not in _EVENTS
            or not isinstance(trigger["selector"], str) or not trigger["selector"].strip()):
        raise ValueError("Motion trigger requires type click/hover and a CSS selector")
    samples, settled = scenario.get("sample_ms"), scenario.get("settled_ms")
    if (type(settled) is not int or not 1 <= settled <= 5000 or not isinstance(samples, list)
            or not 1 <= len(samples) <= 8 or any(type(ms) is not int or not 0 <= ms < settled for ms in samples)
            or samples != sorted(set(samples))):
        raise ValueError("Motion requires 1–8 strictly increasing integer sample offsets before settled_ms (max 5000)")
    assertions = scenario.get("assertions")
    if not isinstance(assertions, list) or not 1 <= len(assertions) <= 30:
        raise ValueError("Motion requires 1–30 assertions")
    for rule in assertions:
        if not isinstance(rule, dict) or set(rule) - {"at", "property", "min", "max", "equals"}:
            raise ValueError("Motion assertion requires an offset and a property expectation")
        at = rule.get("at")
        if at not in ("before", "after", "throughout") and (type(at) is not int or at not in samples):
            raise ValueError("Motion assertion offset must be before, after, throughout or a declared sample offset")
        prop = rule.get("property")
        if not isinstance(prop, str) or prop not in _NUMERIC and prop not in _EXACT:
            raise ValueError(f"Unknown motion property: {prop!r}")
        limits = [rule[key] for key in ("min", "max") if key in rule]
        if prop in _EXACT:
            if limits or type(rule.get("equals")) is not _EXACT[prop]:
                raise ValueError(f"Motion assertion for {prop} requires an equals value of type {_EXACT[prop].__name__}")
        elif "equals" in rule:
            expected = rule["equals"]
            if limits or type(expected) not in (int, float) or not -1e9 <= expected <= 1e9:
                raise ValueError(f"Motion assertion for {prop} requires a finite numeric equals or min/max bounds")
        elif (not limits
              or any(type(bound) not in (int, float) or not -1e9 <= bound <= 1e9 for bound in limits)
              or limits != sorted(limits)):
            raise ValueError("Motion assertion requires at least one finite bound and min <= max")
    return name, trigger, samples, settled, assertions


def _crop(page, selector: str | None) -> dict | None:
    if selector is None:
        return None
    locator = page.locator(selector)
    if locator.count() != 1:
        raise ValueError("Motion crop must match exactly one stable visible element")
    box = locator.bounding_box(timeout=5000)
    if not box:
        raise ValueError("Motion crop has no visible boundaries")
    viewport = page.evaluate("() => ({width: innerWidth, height: innerHeight})")
    left = max(0, math.floor(box["x"]))
    top = max(0, math.floor(box["y"]))
    width = min(viewport["width"], math.ceil(box["x"] + box["width"])) - left
    height = min(viewport["height"], math.ceil(box["y"] + box["height"])) - top
    if width <= 0 or height <= 0:
        raise ValueError("Motion crop is outside the viewport")
    return {"x": left, "y": top, "width": width, "height": height}


def _frame(page, directory: Path, name: str, key: list[str], clip: dict | None) -> dict:
    started = page.evaluate(_ELAPSED, key)
    data = page.screenshot(clip=clip, animations="allow", timeout=6000)
    finished = page.evaluate(_ELAPSED, key)
    filename = f"{name}.png"
    write_atomic_bytes(directory / filename, data)
    return {"at": name, "file": filename, "sha256": hashlib.sha256(data).hexdigest(),
            "captured_between_ms": [started, finished] if started is not None else None}


def _failures(assertions: list[dict], measurements: dict, timeline: list[dict]) -> list[str]:
    failures = []
    for rule in assertions:
        at, prop = str(rule["at"]), rule["property"]
        rows = timeline if at == "throughout" else [measurements.get(at, {})]
        for row in rows:
            value = (row.get("value") or {}).get(prop)
            if "equals" in rule:
                failed = value != rule["equals"]
                expected = repr(rule["equals"])
            else:
                low, high = rule.get("min"), rule.get("max")
                failed = value is None or low is not None and value < low or high is not None and value > high
                expected = f"min={low}, max={high}"
            if failed:
                when = f" at {row['actual_ms']:.1f} ms" if at == "throughout" else ""
                failures.append(f"{at} {prop}{when}: observed {value!r}, expected {expected}")
                break
    return failures


def _timeline_failure(timeline: list[dict], settled: int) -> str | None:
    times = [row["actual_ms"] for row in timeline]
    if not times or times[-1] < settled:
        return "No continuous browser measurements through the settled frame"
    gap = max(end - start for start, end in zip([0, *times], times))
    if gap > _MAX_SAMPLE_LAG_MS:
        return f"Animation measurement gap of {gap:.1f} ms exceeds {_MAX_SAMPLE_LAG_MS} ms"
    return None


def capture_motion(page, scenario: dict, evidence_dir: str | Path) -> dict:
    """Trigger one interaction, save measured frames and evaluate declared ranges.

    The caller owns browser setup, URL authorization and the evidence directory.
    Every call writes a fresh scenario subdirectory, leaving older evidence intact.
    """
    name, trigger, samples, settled, assertions = _settings(scenario)
    clip = _crop(page, scenario.get("crop_selector"))
    base = Path(evidence_dir).resolve()
    target = base / name
    target.mkdir(parents=True, exist_ok=False)
    offsets = [(str(ms), ms) for ms in samples] + [("after", settled)]
    # Each process frame must belong to its own sampling window. A late screenshot
    # can show the settled state even when the browser measured the transition on time.
    frame_deadlines = {
        str(ms): min(ms + _MAX_SAMPLE_LAG_MS, next_ms)
        for ms, next_ms in zip(samples, [*samples[1:], settled])
    }
    watched = sorted({rule["property"] for rule in assertions if rule["at"] == "throughout"})
    strokes = sorted({rule["property"] for rule in assertions} & _STROKE_APPEARANCE)
    key = [_CAPTURE_MAP, uuid4().hex]
    page.evaluate(_ARM, {"mapName": key[0], "key": key[1], "selector": scenario["selector"],
                         "trigger": trigger["selector"], "eventType": _EVENTS[trigger["type"]],
                         "offsets": offsets, "watched": watched,
                         "strokes": [(name, name.replace("_", "-")) for name in strokes]})
    failures = []
    capture_issues = []
    try:
        frames = [_frame(page, target, "before", key, clip)]
        action = getattr(page.locator(trigger["selector"]), trigger["type"])
        action(timeout=5000)
        for label, offset in offsets:
            elapsed = page.evaluate(_ELAPSED, key)
            if elapsed is None:
                failures.append("Trigger event was not observed in the original document")
                break
            if elapsed < offset:
                page.wait_for_timeout(offset - elapsed)
            frame = _frame(page, target, label, key, clip)
            frames.append(frame)
            deadline = frame_deadlines.get(label)
            if deadline is not None:
                interval = frame["captured_between_ms"]
                if not interval or interval[1] is None or interval[1] > deadline:
                    capture_issues.append(
                        f"{label} ms: PNG capture interval {interval} could not establish "
                        f"a frame within {offset}–{deadline} ms"
                    )
        captured = page.evaluate(_READ, key)
    finally:
        if not page.is_closed():
            page.evaluate(_DISPOSE, key)

    measurements, timeline = captured["samples"], captured["timeline"]
    for label, offset in offsets:
        actual = measurements.get(label, {}).get("actual_ms")
        if actual is None or actual > offset + _MAX_SAMPLE_LAG_MS:
            failures.append(f"{label}: expected a browser measurement by {offset + _MAX_SAMPLE_LAG_MS} ms, got {actual}")
    if watched and (problem := _timeline_failure(timeline, settled)):
        failures.append(problem)
    failures.extend(_failures(assertions, measurements, timeline))
    montage = target / "montage.png"
    labels = []
    for frame in frames:
        taken = frame["captured_between_ms"]
        suffix = f" ({taken[0]:.0f}-{taken[1]:.0f} ms)" if taken and taken[1] is not None else ""
        labels.append(frame["at"] + suffix)
    compose_montage([target / frame["file"] for frame in frames], montage,
                    columns=3, width=360, labels=labels, max_cell_height=440)
    result = {
        "id": name, "passed": not (failures or capture_issues), "failures": failures,
        "capture_issues": capture_issues, "frames": frames,
        "measurements": measurements, "scenario": scenario, "url": page.url,
        "viewport": page.viewport_size, "crop": clip,
        "timeline_count": len(timeline),
        "max_sample_lag_ms": _MAX_SAMPLE_LAG_MS,
        "montage": montage.name, "montage_sha256": hashlib.sha256(montage.read_bytes()).hexdigest(),
    }
    evidence = target / "motion.json"
    write_atomic_text(evidence, json.dumps({**result, "timeline": timeline}, ensure_ascii=False, indent=2) + "\n")
    return {**result, "montage": str(montage), "evidence": str(evidence)}
