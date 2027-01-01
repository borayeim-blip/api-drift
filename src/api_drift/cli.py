"""API response shape snapshots and deterministic drift reports."""
from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Any

from . import __version__

MAX_BYTES = 5 * 1024 * 1024
MAX_DEPTH = 48
MAX_NODES = 100_000
MAX_CHANGES = 10_000
TYPES = {"null", "boolean", "number", "string", "object", "array"}
SNAPSHOT_FORMAT = "api-drift/v1"


class DriftError(Exception):
    """A safe diagnostic that never includes response values."""


def reject_constant(_: str) -> None:
    raise DriftError("Nonstandard JSON number")


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise DriftError("Duplicate JSON object key")
        result[key] = value
    return result


def read_json(path: str) -> Any:
    try:
        with (sys.stdin.buffer if path == "-" else open(path, "rb")) as stream:
            data = stream.read(MAX_BYTES + 1)
    except OSError:
        raise DriftError("Could not read input") from None
    if len(data) > MAX_BYTES:
        raise DriftError("Input exceeds 5 MiB limit")
    try:
        result = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (UnicodeError, ValueError, RecursionError):
        raise DriftError("Invalid or excessively nested JSON") from None
    validate_limits(result)
    return result


def validate_limits(value: Any) -> None:
    stack = [(value, 0)]
    count = 0
    while stack:
        current, depth = stack.pop()
        count += 1
        if count > MAX_NODES or depth > MAX_DEPTH:
            raise DriftError("Input exceeds node or nesting limit")
        if isinstance(current, dict):
            stack.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            stack.extend((item, depth + 1) for item in current)
        elif isinstance(current, float) and not math.isfinite(current):
            raise DriftError("Non-finite JSON number")


def infer(value: Any) -> dict[str, Any]:
    if value is None:
        return {"null": None}
    if isinstance(value, bool):
        return {"boolean": None}
    if isinstance(value, (int, float)):
        return {"number": None}
    if isinstance(value, str):
        return {"string": None}
    if isinstance(value, list):
        shape: dict[str, Any] = {}
        for item in value:
            shape = merge(shape, infer(item))
        return {"array": shape}
    if isinstance(value, dict):
        return {"object": {"properties": {key: infer(item) for key, item in value.items()}, "required": sorted(value)}}
    raise DriftError("Unsupported JSON value type")


def merge(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    result = dict(a)
    for kind, shape in b.items():
        if kind not in result:
            result[kind] = shape
        elif kind == "array":
            result[kind] = merge(result[kind], shape)
        elif kind == "object":
            left = result[kind]
            props = dict(left["properties"])
            for key, child in shape["properties"].items():
                props[key] = merge(props.get(key, {}), child)
            result[kind] = {"properties": props, "required": sorted(set(left["required"]) & set(shape["required"]))}
    return result


def make_snapshot(value: Any) -> dict[str, Any]:
    validate_limits(value)
    return {"format": SNAPSHOT_FORMAT, "schema": infer(value)}


def validate_schema(schema: Any, *, allow_empty: bool = False) -> None:
    if not isinstance(schema, dict) or not set(schema) <= TYPES or (not schema and not allow_empty):
        raise DriftError("Invalid snapshot schema")
    for kind, shape in schema.items():
        if kind == "array":
            validate_schema(shape, allow_empty=True)
        elif kind == "object":
            if not isinstance(shape, dict) or set(shape) != {"properties", "required"}:
                raise DriftError("Invalid snapshot object shape")
            props, required = shape["properties"], shape["required"]
            if not isinstance(props, dict) or not isinstance(required, list) or any(not isinstance(key, str) for key in required):
                raise DriftError("Invalid snapshot object properties")
            if len(set(required)) != len(required) or not set(required) <= set(props):
                raise DriftError("Invalid snapshot required keys")
            for child in props.values():
                validate_schema(child)
        elif shape is not None:
            raise DriftError("Invalid snapshot primitive shape")


def snapshot_schema(snapshot: Any) -> dict[str, Any]:
    validate_limits(snapshot)
    if not isinstance(snapshot, dict) or set(snapshot) != {"format", "schema"} or snapshot["format"] != SNAPSHOT_FORMAT:
        raise DriftError("Invalid snapshot format; use api-drift snapshot first")
    validate_schema(snapshot["schema"])
    return snapshot["schema"]


def pointer(path: str, key: str) -> str:
    return path + "/" + key.replace("~", "~0").replace("/", "~1")


def compare(a: dict[str, Any], b: dict[str, Any]) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []

    def emit(path: str, severity: str, kind: str, **extra: Any) -> None:
        if len(changes) >= MAX_CHANGES:
            raise DriftError("Comparison exceeds change limit")
        changes.append({"path": path, "severity": severity, "kind": kind, **extra})

    def walk(old: dict[str, Any], new: dict[str, Any], path: str) -> None:
        if not old and new:
            emit(path, "info", "array_items_observed", after=sorted(new))
            return
        if old and not new:
            emit(path, "info", "array_items_unobserved", before=sorted(old))
            return
        gone, added = sorted(set(old) - set(new)), sorted(set(new) - set(old))
        if gone or added:
            # A new response type could break existing consumers, even if the old
            # type is still observed. Removed alternatives are also drift.
            emit(path, "breaking", "types_changed", before=sorted(old), after=sorted(new))
        if "object" in old and "object" in new:
            left, right = old["object"], new["object"]
            p, q = left["properties"], right["properties"]
            for key in sorted(set(p) - set(q)):
                emit(pointer(path, key), "breaking", "key_removed")
            for key in sorted(set(q) - set(p)):
                emit(pointer(path, key), "nonbreaking", "key_added")
            for key in sorted(set(p) & set(q)):
                child_path = pointer(path, key)
                if key in left["required"] and key not in right["required"]:
                    emit(child_path, "breaking", "key_became_optional")
                elif key not in left["required"] and key in right["required"]:
                    emit(child_path, "info", "key_became_required")
                walk(p[key], q[key], child_path)
        if "array" in old and "array" in new:
            walk(old["array"], new["array"], path + "/*")

    walk(a, b, "")
    return changes


def report(changes: list[dict[str, Any]]) -> dict[str, Any]:
    counts = {name: sum(c["severity"] == name for c in changes) for name in ("breaking", "nonbreaking", "info")}
    return {"format": "api-drift-report/v1", "status": "breaking" if counts["breaking"] else "compatible_observed", "counts": counts, "changes": changes}


def markdown_escape(text: str) -> str:
    # Inline code via HTML with encoded characters; key names cannot inject markup.
    import html
    return html.escape(text, quote=True).replace("|", "&#124;").replace("\n", "&#10;").replace("\r", "&#13;").replace("`", "&#96;")


def format_report(result: dict[str, Any], output_format: str) -> str:
    if output_format == "json":
        return json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
    counts = result["counts"]
    lines = ["# API Drift report", "", f"Status: **{result['status']}**", "", f"Breaking: {counts['breaking']} | Nonbreaking: {counts['nonbreaking']} | Info: {counts['info']}", "", "| Severity | Path (JSON Pointer; `*` = array items) | Change | Observed types |", "| --- | --- | --- | --- |"]
    for change in result["changes"]:
        path = markdown_escape(change["path"] or "(root)")
        detail = " → ".join(", ".join(change[key]) for key in ("before", "after") if key in change)
        lines.append(f"| {change['severity']} | <code>{path}</code> | {change['kind']} | {detail} |")
    if not result["changes"]:
        lines.append("| — | — | No observed shape changes | — |")
    return "\n".join(lines) + "\n"


def write_output(path: str, content: str) -> None:
    try:
        if path == "-":
            sys.stdout.write(content)
        else:
            # Exclusive creation avoids accidental overwrite of response or baseline.
            with open(path, "x", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
    except OSError:
        raise DriftError("Could not create output (existing files are not overwritten)") from None


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Compare local JSON response shapes without storing values.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot", help="Infer and save a shape-only baseline")
    snap.add_argument("response", help="JSON response file or - for stdin")
    snap.add_argument("-o", "--output", default="-", help="Create output file (default stdout)")
    diff = sub.add_parser("compare", help="Compare a saved snapshot to a new response")
    diff.add_argument("baseline", help="Baseline snapshot file")
    diff.add_argument("current", help="Current JSON response file or - for stdin")
    diff.add_argument("--current-snapshot", action="store_true", help="Current is a saved snapshot, not a response")
    diff.add_argument("--format", choices=("json", "markdown"), default="json")
    diff.add_argument("-o", "--output", default="-")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            result = make_snapshot(read_json(args.response))
            validate_limits(result)
            content = json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2) + "\n"
            if len(content.encode("utf-8")) > MAX_BYTES:
                raise DriftError("Snapshot exceeds 5 MiB limit")
            write_output(args.output, content)
            return 0
        if args.baseline == args.current == "-":
            raise DriftError("Only one input may use stdin")
        old = snapshot_schema(read_json(args.baseline))
        data = read_json(args.current)
        new = snapshot_schema(data) if args.current_snapshot else infer(data)
        result = report(compare(old, new))
        write_output(args.output, format_report(result, args.format))
        return 1 if result["counts"]["breaking"] else 0
    except (DriftError, RecursionError) as exc:
        # Never print parser details or untrusted values/paths from file content.
        message = str(exc) if isinstance(exc, DriftError) else "Input exceeds nesting limit"
        print(f"api-drift: {message}", file=sys.stderr)
        return 2
