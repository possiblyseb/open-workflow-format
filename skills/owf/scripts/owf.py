#!/usr/bin/env python3
# Copyright 2026 The Open Workflow Format contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Validate, preflight, and step through Open Workflow Format (OWF) v0.1 workflows.

This tool does the deterministic parts of OWF so that an agent does not have to
judge them: static validation, connector matching, reference resolution, output
schema checks, assert checks, known conversions, and the run record. It never
calls a connector and never calls a model. The agent does the steps; this tool
says what the next step is and whether its output passed.

Usage:
    owf.py validate PATH [PATH ...] [--json] [--strict]
    owf.py requirements PATH [PATH ...]
    owf.py preflight PATH [PATH ...] --inventory FILE [--bind ID=SERVER ...]
    owf.py init DIR [--title TITLE]
    owf.py new BUNDLE NAME [--title TITLE]
    owf.py start WORKFLOW [--inputs JSON | --inputs-file FILE] [--input NAME=VALUE ...]
                          [--dry-run] [--runner ACTOR] [--allow-deprecated]
    owf.py next RUN
    owf.py record RUN STEP (--output JSON | --output-file FILE | --output-text TEXT
                           | --output-text-file FILE | --error MESSAGE)
                           [--judge JSON] [--approved-by ACTOR]
    owf.py finish RUN [--judge JSON]
    owf.py status RUN
    owf.py convert NAME [--in FILE] [--out FILE] [--options JSON]

Exit status:
    0  success (valid, preflight passed, step passed, run succeeded)
    1  the workflow, the preflight, the step, or the run failed
    2  usage or setup problem

Needs Python 3.9 or later and PyYAML.
"""

from __future__ import annotations

import argparse
import ast
import csv
import hashlib
import io
import json
import math
import re
import secrets
import shlex
import shutil
import sys
import urllib.parse
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:
    print("owf.py needs PyYAML. Install it with: pip install pyyaml", file=sys.stderr)
    sys.exit(2)

OWF_VERSION = "0.1"
ID_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$")
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s{0,3}(```+|~~~+)")
REF_RE = re.compile(r"\$\$\{|\$\{([^{}]*)\}")
WHOLE_REF_RE = re.compile(r"^\$\{([^{}]*)\}$")

INPUT_TYPES = ("string", "integer", "number", "boolean", "date", "timestamp", "object", "array")
KINDS = ("mcp", "cli", "host")
ACTION_KEYS = ("tool", "command", "prompt", "convert")
EFFECTS = ("none", "read", "write")
TOP_KEYS = {"x-owf-version", "x-owf-inputs", "x-owf-connectors", "x-owf-steps", "x-owf-success"}
STEP_KEYS = {
    "id", "title", "tool", "command", "prompt", "convert", "connector", "args", "input",
    "options", "effect", "approval", "when", "needs", "output_schema", "checks", "on_fail",
    "retries", "idempotent", "for_each", "max_items",
}
INPUT_KEYS = {"name", "type", "required", "default", "enum", "description"}
CONNECTOR_KEYS = {"id", "kind", "title", "optional", "match", "tools", "command", "capability", "fallback"}
SCHEMA_KEYWORDS = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum", "pattern",
}
SCHEMA_ANNOTATIONS = {"title", "description", "$schema", "$id", "default", "examples", "format"}
SCHEMA_TYPES = ("string", "number", "integer", "boolean", "object", "array", "null")
RUN_NAMES = ("id", "started_at", "date")
BASE_ROOTS = ("inputs", "steps", "run")
LOOP_ROOTS = ("item", "index")


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def emit(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def die(message: str, code: int = 2) -> None:
    print(f"owf: {message}", file=sys.stderr)
    sys.exit(code)


def norm(name: Any) -> str:
    """Normalize a server or tool name for comparison (SPEC 6.5)."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def as_list(value: Any) -> list:
    if value is None or value == "":
        return []
    return value if isinstance(value, list) else [value]


def to_plain(value: Any) -> Any:
    """Make a YAML value JSON-compatible: dates become strings, keys become strings."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_plain(v) for v in value]
    return value


class _Loader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys (OKF 4)."""


def _construct_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        try:
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark)
            seen.add(key)
        except TypeError:
            pass
    return yaml.SafeLoader.construct_mapping(loader, node, deep=True)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_yaml(text: str) -> Any:
    return to_plain(yaml.load(text, Loader=_Loader))


def split_frontmatter(text: str) -> tuple[str | None, str]:
    text = text.lstrip("\ufeff")
    lines = text.split("\n")
    if not lines or lines[0].rstrip("\r") != "---":
        return None, text
    for i in range(1, len(lines)):
        if lines[i].rstrip("\r") == "---":
            return "\n".join(lines[1:i]), "\n".join(lines[i + 1:])
    return None, text


def body_section(body: str, heading: str) -> str | None:
    """Return the content under a heading (SPEC 4.1), or None when no heading matches."""
    want = " ".join(str(heading).split()).casefold()
    lines = body.split("\n")
    in_fence = False
    start = level = None
    for i, line in enumerate(lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING_RE.match(line)
        if not m:
            continue
        if start is None:
            if " ".join(m.group(2).split()).casefold() == want:
                start, level = i + 1, len(m.group(1))
        elif len(m.group(1)) <= level:
            return "\n".join(lines[start:i]).strip()
    if start is None:
        return None
    return "\n".join(lines[start:]).strip()


def find_bundle_root(path: Path) -> Path:
    """The nearest ancestor with an index.md that has frontmatter; else the top index.md."""
    start = (path if path.is_dir() else path.parent).resolve()
    cur, top_index = start, None
    while True:
        idx = cur / "index.md"
        if idx.is_file():
            try:
                fm, _ = split_frontmatter(idx.read_text(encoding="utf-8"))
            except OSError:
                fm = None
            if fm is not None:
                return cur
            top_index = cur
        if (cur / ".git").exists() or cur.parent == cur:
            break
        cur = cur.parent
    return top_index or start


def resolve_path(value: str, doc_path: Path, root: Path) -> Path | None:
    """Resolve a path by the OKF section 6 rules. None when it is external."""
    if SCHEME_RE.match(value):
        return None
    value = urllib.parse.unquote(value.split("#", 1)[0])
    target = (root / value.lstrip("/")) if value.startswith("/") else (doc_path.parent / value)
    target = target.resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return None
    return target


def parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    if DATE_RE.match(value):
        try:
            return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    if DATETIME_RE.match(value):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
        except ValueError:
            return None
    return None


# --------------------------------------------------------------------------- #
# Expressions (SPEC 9.2)
# --------------------------------------------------------------------------- #

class ExprError(Exception):
    pass


class _Missing:
    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "<missing>"


MISSING = _Missing()
_LITERAL_NAMES = {"true": True, "True": True, "false": False, "False": False, "null": None, "None": None}
_CMP = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn)
_BIN = (ast.Add, ast.Sub, ast.Mult, ast.Div)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_of(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, int):
        return "integer"
    if isinstance(v, float):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "unknown"


def _need(cond: bool, message: str) -> None:
    if not cond:
        raise ExprError(message)


def _f_len(x: Any) -> int:
    _need(isinstance(x, (str, list, dict)), "len() needs a string, list, or mapping")
    return len(x)


def _f_matches(s: Any, pattern: Any) -> bool:
    _need(isinstance(s, str) and isinstance(pattern, str), "matches() needs two strings")
    try:
        return re.search(pattern, s) is not None
    except re.error as exc:
        raise ExprError(f"bad pattern in matches(): {exc}") from exc


def _f_contains(x: Any, y: Any) -> bool:
    if isinstance(x, str):
        _need(isinstance(y, str), "contains() on a string needs a string")
        return y in x
    _need(isinstance(x, (list, dict)), "contains() needs a string, list, or mapping")
    return any(_eq(i, y) for i in x) if isinstance(x, list) else y in x


def _f_starts(s: Any, p: Any) -> bool:
    _need(isinstance(s, str) and isinstance(p, str), "starts_with() needs two strings")
    return s.startswith(p)


def _f_ends(s: Any, p: Any) -> bool:
    _need(isinstance(s, str) and isinstance(p, str), "ends_with() needs two strings")
    return s.endswith(p)


def _f_case(fn: str):
    def inner(s: Any) -> str:
        _need(isinstance(s, str), f"{fn}() needs a string")
        return getattr(s, fn)()
    return inner


def _f_agg(name: str, fn):
    def inner(xs: Any) -> Any:
        _need(isinstance(xs, list) and all(_is_num(x) for x in xs), f"{name}() needs a list of numbers")
        _need(bool(xs) or name == "sum", f"{name}() of an empty list")
        return fn(xs)
    return inner


def _f_pluck(xs: Any, key: Any) -> list:
    _need(isinstance(xs, list) and isinstance(key, str), "pluck() needs a list and a key")
    out = []
    for i, item in enumerate(xs):
        _need(isinstance(item, dict) and key in item, f"pluck(): item {i} has no key {key!r}")
        out.append(item[key])
    return out


FUNCS = {
    "len": (_f_len, 1), "matches": (_f_matches, 2), "contains": (_f_contains, 2),
    "starts_with": (_f_starts, 2), "ends_with": (_f_ends, 2), "type_of": (_type_of, 1),
    "lower": (_f_case("lower"), 1), "upper": (_f_case("upper"), 1),
    "sum": (_f_agg("sum", math.fsum), 1), "min": (_f_agg("min", min), 1),
    "max": (_f_agg("max", max), 1), "pluck": (_f_pluck, 2), "exists": (None, 1),
}


def _eq(a: Any, b: Any) -> bool:
    if _is_num(a) and _is_num(b):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _check_node(node: ast.AST) -> None:
    if isinstance(node, ast.Constant):
        _need(node.value is None or isinstance(node.value, (str, int, float, bool)), "unsupported literal")
    elif isinstance(node, ast.Name):
        pass
    elif isinstance(node, ast.Attribute):
        _check_node(node.value)
    elif isinstance(node, ast.Subscript):
        _check_node(node.value)
        key = node.slice
        ok = isinstance(key, ast.Constant) and isinstance(key.value, (int, str)) and not isinstance(key.value, bool)
        ok = ok or (isinstance(key, ast.UnaryOp) and isinstance(key.op, ast.USub)
                    and isinstance(key.operand, ast.Constant) and isinstance(key.operand.value, int))
        _need(ok, "an index must be a number or a quoted key")
    elif isinstance(node, (ast.List, ast.Tuple)):
        for el in node.elts:
            _check_node(el)
    elif isinstance(node, ast.UnaryOp):
        _need(isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)), "unsupported operator")
        _check_node(node.operand)
    elif isinstance(node, ast.BoolOp):
        for v in node.values:
            _check_node(v)
    elif isinstance(node, ast.BinOp):
        _need(isinstance(node.op, _BIN), "unsupported operator")
        _check_node(node.left)
        _check_node(node.right)
    elif isinstance(node, ast.Compare):
        _need(all(isinstance(op, _CMP) for op in node.ops), "unsupported comparison")
        _check_node(node.left)
        for c in node.comparators:
            _check_node(c)
    elif isinstance(node, ast.Call):
        _need(isinstance(node.func, ast.Name), "only named functions can be called")
        _need(node.func.id in FUNCS, f"unknown function {node.func.id}()")
        _need(not node.keywords, "keyword arguments are not supported")
        _need(len(node.args) == FUNCS[node.func.id][1],
              f"{node.func.id}() takes {FUNCS[node.func.id][1]} argument(s)")
        for a in node.args:
            _need(not isinstance(a, ast.Starred), "unsupported argument")
            _check_node(a)
    else:
        raise ExprError(f"unsupported syntax: {type(node).__name__}")


def parse_expr(src: Any) -> ast.Expression:
    _need(isinstance(src, str) and src.strip() != "", "an expression must be a non-empty string")
    try:
        tree = ast.parse(src.strip(), mode="eval")
    except SyntaxError as exc:
        raise ExprError(f"does not parse: {exc.msg}") from exc
    _check_node(tree.body)
    return tree


def expr_usage(tree: ast.Expression) -> dict[str, set]:
    """Root names, step ids, and input names that an expression uses."""
    roots, steps, inputs, run = set(), set(), set(), set()
    func_nodes = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and id(n) not in func_nodes and n.id not in _LITERAL_NAMES:
            roots.add(n.id)
        base = key = None
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name):
            base, key = n.value.id, n.attr
        elif (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name)
              and isinstance(n.slice, ast.Constant) and isinstance(n.slice.value, str)):
            base, key = n.value.id, n.slice.value
        if base == "steps":
            steps.add(key)
        elif base == "inputs":
            inputs.add(key)
        elif base == "run":
            run.add(key)
    return {"roots": roots, "steps": steps, "inputs": inputs, "run": run}


def _get(base: Any, key: Any) -> Any:
    if isinstance(base, dict) and isinstance(key, str):
        return base.get(key, MISSING)
    if isinstance(base, list) and isinstance(key, int) and not isinstance(key, bool):
        return base[key] if -len(base) <= key < len(base) else MISSING
    return MISSING


def _ev(n: ast.AST, ctx: dict) -> Any:
    if isinstance(n, ast.Constant):
        return n.value
    if isinstance(n, ast.Name):
        if n.id in _LITERAL_NAMES:
            return _LITERAL_NAMES[n.id]
        if n.id in ctx:
            return ctx[n.id]
        raise ExprError(f"unknown name {n.id!r}")
    if isinstance(n, ast.Attribute):
        return _get(_ev(n.value, ctx), n.attr)
    if isinstance(n, ast.Subscript):
        return _get(_ev(n.value, ctx), ast.literal_eval(n.slice))
    if isinstance(n, (ast.List, ast.Tuple)):
        vals = [_ev(e, ctx) for e in n.elts]
        _need(all(v is not MISSING for v in vals), "a list item does not resolve")
        return vals
    if isinstance(n, ast.UnaryOp):
        v = _ev(n.operand, ctx)
        if isinstance(n.op, ast.Not):
            return not bool(v)
        _need(_is_num(v), "unary minus needs a number")
        return -v if isinstance(n.op, ast.USub) else v
    if isinstance(n, ast.BoolOp):
        if isinstance(n.op, ast.And):
            return all(bool(_ev(v, ctx)) for v in n.values)
        return any(bool(_ev(v, ctx)) for v in n.values)
    if isinstance(n, ast.BinOp):
        a, b = _ev(n.left, ctx), _ev(n.right, ctx)
        _need(a is not MISSING and b is not MISSING, "a value in the arithmetic does not resolve")
        if isinstance(n.op, ast.Add) and ((isinstance(a, str) and isinstance(b, str))
                                           or (isinstance(a, list) and isinstance(b, list))):
            return a + b
        _need(_is_num(a) and _is_num(b), "arithmetic needs numbers")
        if isinstance(n.op, ast.Add):
            return a + b
        if isinstance(n.op, ast.Sub):
            return a - b
        if isinstance(n.op, ast.Mult):
            return a * b
        _need(b != 0, "division by zero")
        return a / b
    if isinstance(n, ast.Compare):
        left = _ev(n.left, ctx)
        for op, comp in zip(n.ops, n.comparators):
            right = _ev(comp, ctx)
            if left is MISSING or right is MISSING:
                return False
            if isinstance(op, ast.Eq):
                ok = _eq(left, right)
            elif isinstance(op, ast.NotEq):
                ok = not _eq(left, right)
            elif isinstance(op, (ast.In, ast.NotIn)):
                found = _f_contains(right, left)
                ok = found if isinstance(op, ast.In) else not found
            else:
                same = (_is_num(left) and _is_num(right)) or (isinstance(left, str) and isinstance(right, str))
                _need(same, "an order comparison needs two numbers or two strings")
                ok = {ast.Lt: left < right, ast.LtE: left <= right,
                      ast.Gt: left > right, ast.GtE: left >= right}[type(op)]
            if not ok:
                return False
            left = right
        return True
    if isinstance(n, ast.Call):
        name = n.func.id
        args = [_ev(a, ctx) for a in n.args]
        if name == "exists":
            return args[0] is not MISSING and args[0] is not None
        _need(all(a is not MISSING for a in args), f"an argument of {name}() does not resolve")
        return FUNCS[name][0](*args)
    raise ExprError(f"unsupported syntax: {type(n).__name__}")


def eval_expr(src: str, ctx: dict) -> Any:
    try:
        return _ev(parse_expr(src).body, ctx)
    except ExprError:
        raise
    except Exception as exc:  # defensive: an expression must never crash the tool
        raise ExprError(str(exc)) from exc


# --------------------------------------------------------------------------- #
# References (SPEC 8)
# --------------------------------------------------------------------------- #

class ResolveError(Exception):
    pass


def iter_refs(value: Any):
    """Yield the source text of each ${...} reference in a value."""
    if isinstance(value, str):
        for m in REF_RE.finditer(value):
            if m.group(1) is not None:
                yield m.group(1).strip()
    elif isinstance(value, dict):
        for v in value.values():
            yield from iter_refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from iter_refs(v)


def parse_ref(src: str, roots: tuple = BASE_ROOTS) -> ast.Expression:
    tree = parse_expr(src)
    node = tree.body
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        node = node.value
    _need(isinstance(node, ast.Name), "a reference must be a path such as steps.fetch.output")
    if node.id in LOOP_ROOTS and node.id not in roots:
        raise ExprError("'item' and 'index' exist only in a step that has for_each")
    _need(node.id in roots, f"a reference must start with {', '.join(roots)} (not {node.id!r})")
    return tree


def _ref_value(src: str, ctx: dict) -> Any:
    try:
        value = _ev(parse_ref(src, tuple(ctx)).body, ctx)
    except ExprError as exc:
        raise ResolveError(f"${{{src}}}: {exc}") from exc
    if value is MISSING:
        raise ResolveError(f"${{{src}}} does not resolve")
    return value


def _as_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def resolve(value: Any, ctx: dict, quote: bool = False) -> Any:
    """Replace references in a value. With quote=True, quote each substitution for the shell."""
    if isinstance(value, str):
        whole = WHOLE_REF_RE.match(value)
        if whole and not quote:
            return _ref_value(whole.group(1).strip(), ctx)

        def sub(m: re.Match) -> str:
            if m.group(1) is None:
                return "${"
            text = _as_text(_ref_value(m.group(1).strip(), ctx))
            return shlex.quote(text) if quote else text
        return REF_RE.sub(sub, value)
    if isinstance(value, dict):
        return {k: resolve(v, ctx, quote) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, ctx, quote) for v in value]
    return value


# --------------------------------------------------------------------------- #
# Output schemas (SPEC 9.1)
# --------------------------------------------------------------------------- #

def schema_static(schema: Any, where: str, out: list) -> None:
    if not isinstance(schema, dict):
        out.append(("error", "E052", f"{where}: a schema must be a mapping"))
        return
    for key in schema:
        if key not in SCHEMA_KEYWORDS and key not in SCHEMA_ANNOTATIONS and not str(key).startswith("x-"):
            out.append(("warning", "W120", f"{where}: schema keyword {key!r} is outside the OWF subset and is ignored"))
    for t in as_list(schema.get("type")):
        if t not in SCHEMA_TYPES:
            out.append(("error", "E052", f"{where}: {t!r} is not a JSON Schema type"))
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            out.append(("error", "E052", f"{where}: 'properties' must be a mapping"))
        else:
            for name, sub in props.items():
                schema_static(sub, f"{where}.{name}", out)
    if "items" in schema:
        schema_static(schema["items"], f"{where}[]", out)
    req = schema.get("required")
    if req is not None and not (isinstance(req, list) and all(isinstance(r, str) for r in req)):
        out.append(("error", "E052", f"{where}: 'required' must be a list of names"))
    if "pattern" in schema:
        try:
            re.compile(str(schema["pattern"]))
        except re.error as exc:
            out.append(("error", "E052", f"{where}: bad 'pattern': {exc}"))


def _is_type(value: Any, t: str) -> bool:
    actual = _type_of(value)
    return actual == t or (t == "number" and actual == "integer")


def schema_check(schema: dict, value: Any, path: str = "output") -> list[str]:
    errs: list[str] = []
    types = as_list(schema.get("type"))
    if types and not any(_is_type(value, t) for t in types):
        return [f"{path}: expected {' or '.join(types)}, got {_type_of(value)}"]
    if "enum" in schema and not any(_eq(value, e) for e in as_list(schema["enum"])):
        errs.append(f"{path}: {json.dumps(value, ensure_ascii=False)[:60]} is not in enum")
    if "const" in schema and not _eq(value, schema["const"]):
        errs.append(f"{path}: is not equal to const")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append(f"{path}: shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path}: longer than maxLength {schema['maxLength']}")
        if "pattern" in schema and re.search(str(schema["pattern"]), value) is None:
            errs.append(f"{path}: does not match pattern {schema['pattern']!r}")
    if _is_num(value):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path}: less than minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path}: greater than maximum {schema['maximum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append(f"{path}: fewer than minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append(f"{path}: more than maxItems {schema['maxItems']}")
        if isinstance(schema.get("items"), dict):
            for i, item in enumerate(value):
                errs.extend(schema_check(schema["items"], item, f"{path}[{i}]"))
                if len(errs) > 20:
                    break
    if isinstance(value, dict):
        for name in schema.get("required") or []:
            if name not in value:
                errs.append(f"{path}: missing required key {name!r}")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for name, sub in props.items():
            if name in value and isinstance(sub, dict):
                errs.extend(schema_check(sub, value[name], f"{path}.{name}"))
        if schema.get("additionalProperties") is False:
            for name in value:
                if name not in props:
                    errs.append(f"{path}: key {name!r} is not permitted")
    return errs[:25]


def input_ok(type_name: str, value: Any) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return _is_num(value)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "date":
        return isinstance(value, str) and bool(DATE_RE.match(value)) and parse_ts(value) is not None
    if type_name == "timestamp":
        return isinstance(value, str) and bool(DATETIME_RE.match(value)) and parse_ts(value) is not None
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    return False


# --------------------------------------------------------------------------- #
# Conversions (SPEC 10)
# --------------------------------------------------------------------------- #

class ConvertError(Exception):
    pass


def _rows(value: Any, name: str) -> list[dict]:
    if not (isinstance(value, list) and all(isinstance(r, dict) for r in value)):
        raise ConvertError(f"{name} needs a list of mappings")
    return value


def _columns(rows: list[dict], options: dict) -> list[str]:
    cols = options.get("columns")
    if cols:
        return [str(c) for c in cols]
    seen: list[str] = []
    for row in rows:
        for key in row:
            if key not in seen:
                seen.append(key)
    return seen


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ConvertError(f"{name} needs text")
    return value


def _csv_to_json(value: Any, options: dict) -> Any:
    reader = csv.DictReader(io.StringIO(_text(value, "csv-to-json")), delimiter=options.get("delimiter", ","))
    return [dict(row) for row in reader]


def _json_to_csv(value: Any, options: dict) -> Any:
    rows = _rows(value, "json-to-csv")
    cols = _columns(rows, options)
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=options.get("delimiter", ","), lineterminator="\n")
    writer.writerow(cols)
    for row in rows:
        writer.writerow([_cell(row.get(c)) for c in cols])
    return buf.getvalue()


def _yaml_to_json(value: Any, options: dict) -> Any:
    try:
        return load_yaml(_text(value, "yaml-to-json"))
    except yaml.YAMLError as exc:
        raise ConvertError(f"yaml-to-json: {exc}") from exc


def _json_to_yaml(value: Any, options: dict) -> Any:
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=True)


def _jsonl_to_json(value: Any, options: dict) -> Any:
    out = []
    for i, line in enumerate(_text(value, "jsonl-to-json").splitlines(), 1):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ConvertError(f"jsonl-to-json: line {i}: {exc.msg}") from exc
    return out


def _json_to_jsonl(value: Any, options: dict) -> Any:
    if not isinstance(value, list):
        raise ConvertError("json-to-jsonl needs a list")
    return "\n".join(json.dumps(v, ensure_ascii=False) for v in value)


def _json_to_md_table(value: Any, options: dict) -> Any:
    rows = _rows(value, "json-to-markdown-table")
    cols = _columns(rows, options)
    if not cols:
        return ""

    def esc(v: Any) -> str:
        return _cell(v).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(esc(c) for c in cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    lines += ["| " + " | ".join(esc(row.get(c)) for c in cols) + " |" for row in rows]
    return "\n".join(lines)


def _text_to_lines(value: Any, options: dict) -> Any:
    return [ln.strip() for ln in _text(value, "text-to-lines").splitlines() if ln.strip()]


CONVERSIONS = {
    "csv-to-json": _csv_to_json, "json-to-csv": _json_to_csv, "yaml-to-json": _yaml_to_json,
    "json-to-yaml": _json_to_yaml, "jsonl-to-json": _jsonl_to_json, "json-to-jsonl": _json_to_jsonl,
    "json-to-markdown-table": _json_to_md_table, "text-to-lines": _text_to_lines,
}


def run_conversion(name: str, value: Any, options: dict | None) -> Any:
    if name not in CONVERSIONS:
        raise ConvertError(f"unknown conversion {name!r}")
    try:
        return CONVERSIONS[name](value, options or {})
    except ConvertError:
        raise
    except Exception as exc:
        raise ConvertError(f"{name}: {exc}") from exc


# --------------------------------------------------------------------------- #
# Loading and validating workflows (SPEC 13)
# --------------------------------------------------------------------------- #

class Workflow:
    """A parsed workflow file with its findings and, when valid, its normalized model."""

    def __init__(self, path: Path, root: Path | None = None):
        self.path = path.resolve()
        self.root = (root or find_bundle_root(self.path)).resolve()
        self.findings: list[tuple[str, str, str]] = []
        self.fm: dict = {}
        self.body = ""
        self.inputs: list[dict] = []
        self.connectors: dict[str, dict] = {}
        self.steps: list[dict] = []
        self.success: list[dict] = []
        self.is_workflow = False
        self._load()

    # -- findings ----------------------------------------------------------- #
    def err(self, code: str, message: str) -> None:
        self.findings.append(("error", code, message))

    def warn(self, code: str, message: str) -> None:
        self.findings.append(("warning", code, message))

    @property
    def errors(self) -> list:
        return [f for f in self.findings if f[0] == "error"]

    @property
    def warnings(self) -> list:
        return [f for f in self.findings if f[0] == "warning"]

    @property
    def concept_id(self) -> str:
        try:
            rel = self.path.relative_to(self.root)
        except ValueError:
            rel = Path(self.path.name)
        return rel.with_suffix("").as_posix()

    # -- OKF lifecycle and trust -------------------------------------------- #
    def trust_tier(self) -> str:
        gen = self.fm.get("generated")
        gen_at = parse_ts(gen.get("at")) if isinstance(gen, dict) else None
        tier = "unverified"
        for ev in as_list(self.fm.get("verified")):
            if not isinstance(ev, dict) or not ev.get("by") or parse_ts(ev.get("at")) is None:
                continue
            if gen_at is not None and parse_ts(ev["at"]) < gen_at:
                continue
            if str(ev["by"]).startswith("human:"):
                return "human-reviewed"
            tier = "machine-confirmed"
        return tier

    def lifecycle(self, now: datetime | None = None) -> dict:
        now = now or now_utc()
        status = self.fm.get("status") or "stable"
        stale_raw = self.fm.get("stale_after")
        stale = None
        if stale_raw not in (None, ""):
            ts = parse_ts(stale_raw)
            stale = True if ts is None else now >= ts
        return {"status": str(status), "stale": stale, "superseded_by": self.fm.get("superseded_by"),
                "trust_tier": self.trust_tier()}

    # -- loading ------------------------------------------------------------ #
    def _load(self) -> None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            self.err("E001", f"cannot read the file: {exc}")
            return
        fm_text, self.body = split_frontmatter(text)
        if fm_text is None:
            self.err("E001", "no frontmatter: the file must start with a line that is exactly '---'")
            return
        try:
            fm = load_yaml(fm_text)
        except yaml.YAMLError as exc:
            self.err("E001", f"the frontmatter does not parse: {' '.join(str(exc).split())}")
            return
        if not isinstance(fm, dict):
            self.err("E001", "the frontmatter is not a YAML mapping")
            return
        self.fm = fm
        self.is_workflow = "x-owf-version" in fm
        if self.is_workflow:
            self._validate()

    # -- validation --------------------------------------------------------- #
    def _validate(self) -> None:
        fm = self.fm
        version = fm.get("x-owf-version")
        if isinstance(version, (int, float)) and not isinstance(version, bool):
            self.warn("W101", f"x-owf-version should be a quoted string: \"{version}\"")
            version = str(version)
        if version != OWF_VERSION:
            self.err("E002", f"x-owf-version {version!r} is not supported (this validator supports \"{OWF_VERSION}\")")
        if not fm.get("type"):
            self.err("E003", "'type' is missing or empty (OKF 4.1). Use: type: Workflow")
        elif fm.get("type") != "Workflow":
            self.warn("W100", f"type is {fm.get('type')!r}; OWF workflows should use type: Workflow")
        if self.path.name in ("index.md", "log.md"):
            self.err("E003", f"{self.path.name} is a reserved filename (OKF 3.1) and cannot be a workflow")
        if not fm.get("description"):
            self.warn("W102", "no 'description': say in one sentence what the workflow does and when to use it")
        for key in fm:
            if str(key).startswith("x-owf-") and key not in TOP_KEYS:
                self.warn("W103", f"unknown key {key!r} (not defined by OWF {OWF_VERSION})")

        self._validate_inputs(fm.get("x-owf-inputs"))
        self._validate_connectors(fm.get("x-owf-connectors"))
        self._validate_steps(fm.get("x-owf-steps"))
        self._validate_success(fm.get("x-owf-success"))
        self._validate_usage()

        life = self.lifecycle()
        if life["status"] == "deprecated":
            self.warn("W130", "status is deprecated: a runner does not run it unless the user asks for it explicitly")
        elif life["status"] != "stable":
            self.warn("W131", f"status is {life['status']!r}: a runner confirms with the user before a run")
        if life["stale"]:
            self.warn("W132", "the workflow is past its stale_after: check it again")
        if life["trust_tier"] != "human-reviewed":
            self.warn("W133", f"trust tier is {life['trust_tier']}: 'approval: auto' will not apply until a "
                              "person verifies the workflow")

    def _validate_inputs(self, raw: Any) -> None:
        if raw is None:
            return
        if not isinstance(raw, list):
            self.err("E010", "x-owf-inputs must be a list")
            return
        seen = set()
        for i, item in enumerate(raw):
            where = f"input #{i + 1}"
            if not isinstance(item, dict):
                self.err("E010", f"{where}: must be a mapping with 'name' and 'type'")
                continue
            name, type_name = item.get("name"), item.get("type")
            where = f"input {name!r}" if name else where
            if not isinstance(name, str) or not ID_RE.match(name):
                self.err("E010", f"{where}: 'name' must match {ID_RE.pattern}")
                continue
            if name in seen:
                self.err("E010", f"{where}: duplicate name")
                continue
            seen.add(name)
            if type_name not in INPUT_TYPES:
                self.err("E010", f"{where}: 'type' must be one of {', '.join(INPUT_TYPES)}")
                continue
            if "required" in item and not isinstance(item["required"], bool):
                self.err("E010", f"{where}: 'required' must be true or false")
            if "default" in item and item["default"] is not None and not input_ok(type_name, item["default"]):
                self.err("E010", f"{where}: 'default' is not a {type_name}")
            if "enum" in item:
                if not isinstance(item["enum"], list) or not item["enum"]:
                    self.err("E010", f"{where}: 'enum' must be a non-empty list")
                elif not all(input_ok(type_name, v) for v in item["enum"]):
                    self.err("E010", f"{where}: an 'enum' value is not a {type_name}")
            for key in item:
                if key not in INPUT_KEYS and not str(key).startswith("x-"):
                    self.warn("W104", f"{where}: unknown key {key!r}")
            self.inputs.append({"name": name, "type": type_name, "required": item.get("required") is True,
                                "default": item.get("default"), "has_default": item.get("default") is not None,
                                "enum": item.get("enum"), "description": item.get("description")})

    def _validate_connectors(self, raw: Any) -> None:
        if raw is None:
            return
        if not isinstance(raw, list):
            self.err("E020", "x-owf-connectors must be a list")
            return
        for i, item in enumerate(raw):
            where = f"connector #{i + 1}"
            if not isinstance(item, dict):
                self.err("E020", f"{where}: must be a mapping with an 'id'")
                continue
            cid = item.get("id")
            where = f"connector {cid!r}" if cid else where
            if not isinstance(cid, str) or not ID_RE.match(cid):
                self.err("E020", f"{where}: 'id' must match {ID_RE.pattern}")
                continue
            if cid in self.connectors:
                self.err("E020", f"{where}: duplicate id")
                continue
            kind = item.get("kind", "mcp")
            if kind not in KINDS:
                self.err("E020", f"{where}: 'kind' must be one of {', '.join(KINDS)}")
                continue
            conn: dict[str, Any] = {"id": cid, "kind": kind, "title": item.get("title"),
                                    "optional": item.get("optional") is True}
            if "optional" in item and not isinstance(item["optional"], bool):
                self.err("E020", f"{where}: 'optional' must be true or false")
            if kind == "mcp":
                tools = []
                for t in as_list(item.get("tools")):
                    if isinstance(t, str) and t.strip():
                        tools.append({"name": t.strip(), "aliases": [], "args": []})
                    elif isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip():
                        tools.append({"name": t["name"].strip(), "aliases": [str(a) for a in as_list(t.get("aliases"))],
                                      "args": [str(a) for a in as_list(t.get("args"))]})
                    else:
                        self.err("E020", f"{where}: a tool must be a name or a mapping with 'name'")
                if not tools:
                    self.err("E020", f"{where}: an mcp connector needs a non-empty 'tools' list")
                names = [norm(t["name"]) for t in tools]
                if len(set(names)) != len(names):
                    self.err("E020", f"{where}: duplicate tool name")
                conn["tools"] = tools
                conn["match"] = [str(m) for m in as_list(item.get("match"))] or [cid]
            elif kind == "cli":
                command = item.get("command", cid)
                if not isinstance(command, str) or not command.strip() or " " in command.strip():
                    self.err("E020", f"{where}: 'command' must be one program name")
                conn["command"] = str(command).strip()
            else:
                cap = item.get("capability")
                if not isinstance(cap, str) or not cap.strip():
                    self.err("E020", f"{where}: a host connector needs a 'capability' sentence")
                conn["capability"] = cap
                conn["fallback"] = item.get("fallback")
            for key in item:
                if key not in CONNECTOR_KEYS and not str(key).startswith("x-"):
                    self.warn("W104", f"{where}: unknown key {key!r}")
            self.connectors[cid] = conn
        for cid, conn in self.connectors.items():
            if conn["kind"] != "host" or conn.get("fallback") is None:
                continue
            chain, cur = [cid], conn["fallback"]
            while cur is not None:
                target = self.connectors.get(cur)
                if not isinstance(cur, str) or target is None or target["kind"] != "host":
                    self.err("E020", f"connector {cid!r}: fallback {cur!r} is not a declared host connector")
                    break
                if cur in chain:
                    self.err("E020", f"connector {cid!r}: the fallback chain has a cycle")
                    break
                chain.append(cur)
                cur = target.get("fallback")

    def _check_refs(self, value: Any, where: str, earlier: list[str], loop: bool = False) -> set[str]:
        """Check each reference in a value. Return the ids of steps whose output is used."""
        needed: set[str] = set()
        input_names = {i["name"] for i in self.inputs}
        if isinstance(value, str) and value.count("${") > len(REF_RE.findall(value)):
            self.err("E040", f"{where}: a '${{' has no closing '}}'")
        for src in iter_refs(value):
            try:
                tree = parse_ref(src, BASE_ROOTS + (LOOP_ROOTS if loop else ()))
            except ExprError as exc:
                self.err("E040", f"{where}: reference ${{{src}}}: {exc}")
                continue
            use = expr_usage(tree)
            root = next(iter(use["roots"]), None)
            parts = _path_parts(tree.body)
            if root == "index":
                if len(parts) != 1:
                    self.err("E040", f"{where}: ${{{src}}}: 'index' is a number and has no keys")
            elif root == "item":
                pass
            elif root == "inputs":
                if len(parts) < 2 or parts[1] not in input_names:
                    self.err("E040", f"{where}: ${{{src}}} refers to an input that is not declared")
            elif root == "run":
                if len(parts) != 2 or parts[1] not in RUN_NAMES:
                    self.err("E040", f"{where}: ${{{src}}}: use run.id, run.started_at, or run.date")
            elif root == "steps":
                if len(parts) < 3 or parts[2] not in ("output", "status"):
                    self.err("E040", f"{where}: ${{{src}}}: use steps.<id>.output or steps.<id>.status")
                elif parts[1] not in earlier:
                    self.err("E040", f"{where}: ${{{src}}} refers to a step that is not earlier in the list")
                elif parts[2] == "output":
                    needed.add(parts[1])
        return needed

    def _check_expr(self, src: Any, where: str, names: tuple, known_steps: list[str]) -> bool:
        try:
            tree = parse_expr(src)
        except ExprError as exc:
            self.err("E050", f"{where}: expression {src!r}: {exc}")
            return False
        use = expr_usage(tree)
        ok = True
        for root in sorted(use["roots"] - set(names)):
            self.err("E050", f"{where}: expression {src!r} uses the name {root!r}, which is not defined here "
                             f"(use {', '.join(names)})")
            ok = False
        for sid in sorted(use["steps"] - set(known_steps)):
            self.err("E050", f"{where}: expression {src!r} refers to step {sid!r}, which is unknown or not earlier")
            ok = False
        for name in sorted(use["inputs"] - {i["name"] for i in self.inputs}):
            self.err("E050", f"{where}: expression {src!r} refers to input {name!r}, which is not declared")
            ok = False
        return ok

    def _checks(self, raw: Any, where: str, names: tuple, known_steps: list[str]) -> list[dict]:
        out = []
        if raw is None:
            return out
        if not isinstance(raw, list):
            self.err("E051", f"{where}: checks must be a list")
            return out
        for i, item in enumerate(raw):
            cw = f"{where} check #{i + 1}"
            if not isinstance(item, dict) or (("assert" in item) == ("judge" in item)):
                self.err("E051", f"{cw}: a check has exactly one of 'assert' and 'judge'")
                continue
            if "assert" in item:
                if self._check_expr(item["assert"], cw, names, known_steps):
                    out.append({"assert": item["assert"].strip(), "message": item.get("message")})
            else:
                if not isinstance(item["judge"], str) or not item["judge"].strip():
                    self.err("E051", f"{cw}: 'judge' must be a sentence")
                else:
                    out.append({"judge": item["judge"].strip(), "message": item.get("message")})
        return out

    def _schema(self, raw: Any, where: str) -> dict | None:
        schema = raw
        if isinstance(raw, str):
            target = resolve_path(raw, self.path, self.root)
            if target is None or not target.is_file():
                self.err("E052", f"{where}: output_schema {raw!r} is not a file in the bundle")
                return None
            try:
                schema = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                self.err("E052", f"{where}: output_schema {raw!r} is not JSON: {exc}")
                return None
        before = len(self.findings)
        found: list = []
        schema_static(schema, f"{where} output_schema", found)
        self.findings.extend(found)
        return schema if not any(f[0] == "error" for f in self.findings[before:]) else None

    def _validate_steps(self, raw: Any) -> None:
        if not isinstance(raw, list) or not raw:
            self.err("E030", "x-owf-steps is missing or empty: a workflow needs at least one step")
            return
        earlier: list[str] = []
        for i, item in enumerate(raw):
            where = f"step #{i + 1}"
            if not isinstance(item, dict):
                self.err("E030", f"{where}: must be a mapping")
                continue
            sid = item.get("id")
            where = f"step {sid!r}" if sid else where
            if not isinstance(sid, str) or not ID_RE.match(sid):
                self.err("E030", f"{where}: 'id' must match {ID_RE.pattern}")
                continue
            if sid in earlier:
                self.err("E030", f"{where}: duplicate id")
                continue
            for key in item:
                if key not in STEP_KEYS and not str(key).startswith("x-"):
                    self.warn("W104", f"{where}: unknown key {key!r}")
            actions = [k for k in ACTION_KEYS if k in item]
            if len(actions) != 1:
                self.err("E031", f"{where}: needs exactly one of {', '.join(ACTION_KEYS)} (found: "
                                 f"{', '.join(actions) or 'none'})")
                earlier.append(sid)
                continue
            kind = actions[0]
            step: dict[str, Any] = {"id": sid, "title": item.get("title"), "kind": kind, "connector": None,
                                    "for_each": None, "max_items": 25}
            needed: set[str] = set()
            loop = "for_each" in item
            if loop:
                each = item["for_each"]
                if not (isinstance(each, list) or (isinstance(each, str) and WHOLE_REF_RE.match(each.strip()))):
                    self.err("E035", f"{where}: 'for_each' must be one reference to a list, such as "
                                     '"${steps.find.output}", or a list')
                else:
                    step["for_each"] = each.strip() if isinstance(each, str) else each
                    needed |= self._check_refs(each, where + " for_each", earlier)
                limit = item.get("max_items", 25)
                if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
                    self.err("E035", f"{where}: 'max_items' must be an integer from 1 to 100")
                else:
                    step["max_items"] = limit
            elif "max_items" in item:
                self.warn("W104", f"{where}: 'max_items' has no meaning without 'for_each'")

            if kind == "tool":
                ref = item["tool"]
                cid, _, tool = ref.partition(".") if isinstance(ref, str) else ("", "", "")
                conn = self.connectors.get(cid)
                if not tool or conn is None:
                    self.err("E032", f"{where}: tool {ref!r} must be <connector id>.<tool name> with a declared connector")
                elif conn["kind"] != "mcp":
                    self.err("E032", f"{where}: connector {cid!r} is of kind {conn['kind']}, not mcp")
                else:
                    declared = {norm(t["name"]): t["name"] for t in conn.get("tools", [])}
                    if norm(tool) not in declared:
                        self.err("E032", f"{where}: tool {tool!r} is not in the 'tools' list of connector {cid!r}")
                    else:
                        step["connector"], step["tool"] = cid, declared[norm(tool)]
                args = item.get("args", {})
                if not isinstance(args, dict):
                    self.err("E033", f"{where}: 'args' must be a mapping")
                    args = {}
                step["args"] = args
                needed |= self._check_refs(args, where, earlier, loop)
            elif kind == "command":
                command, cid = item["command"], item.get("connector")
                conn = self.connectors.get(cid) if isinstance(cid, str) else None
                if not isinstance(command, str) or not command.strip():
                    self.err("E031", f"{where}: 'command' must be a non-empty string")
                    command = ""
                if conn is None:
                    self.err("E032", f"{where}: a command step needs 'connector': the id of a declared cli connector")
                elif conn["kind"] != "cli":
                    self.err("E032", f"{where}: connector {cid!r} is of kind {conn['kind']}, not cli")
                else:
                    step["connector"] = cid
                    first = command.split()[0] if command.split() else ""
                    if first != conn.get("command"):
                        self.err("E032", f"{where}: the command must start with {conn.get('command')!r}, the program "
                                         f"of connector {cid!r}")
                step["command"] = command
                needed |= self._check_refs(command, where, earlier, loop)
            elif kind == "prompt":
                prompt = item["prompt"]
                text = None
                if isinstance(prompt, str) and prompt.strip():
                    text = prompt
                elif isinstance(prompt, dict) and isinstance(prompt.get("section"), str):
                    text = body_section(self.body, prompt["section"])
                    if not text:
                        self.err("E034", f"{where}: the body has no section with the heading "
                                         f"{prompt['section']!r}, or the section is empty")
                else:
                    self.err("E031", f"{where}: 'prompt' must be a string or {{ section: <heading> }}")
                step["prompt"] = text or ""
                needed |= self._check_refs(text or "", where + " prompt", earlier, loop)
                cid = item.get("connector")
                if cid is not None:
                    conn = self.connectors.get(cid) if isinstance(cid, str) else None
                    if conn is None:
                        self.err("E032", f"{where}: connector {cid!r} is not declared")
                    elif conn["kind"] != "host":
                        self.err("E032", f"{where}: a prompt step can only use a host connector "
                                         f"({cid!r} is {conn['kind']})")
                    else:
                        step["connector"] = cid
            else:
                name = item["convert"]
                known = name in CONVERSIONS or (isinstance(name, str) and name.startswith("x-"))
                if not known:
                    self.err("E034", f"{where}: unknown conversion {name!r} (known: {', '.join(CONVERSIONS)})")
                elif name not in CONVERSIONS:
                    self.warn("W121", f"{where}: conversion {name!r} is an extension; this tool cannot run it")
                if "input" not in item:
                    self.err("E034", f"{where}: a convert step needs 'input'")
                step["convert"] = name
                options = item.get("options") or {}
                if not isinstance(options, dict):
                    self.err("E033", f"{where}: 'options' must be a mapping")
                    options = {}
                step["options"] = options
                needed |= self._check_refs(options, where, earlier, loop)

            if kind in ("prompt", "convert"):
                step["input"] = item.get("input")
                step["has_input"] = "input" in item
                needed |= self._check_refs(item.get("input"), where, earlier, loop)
            if kind in ("tool", "command") and "connector" in item and kind == "tool":
                self.warn("W104", f"{where}: 'connector' is not used on a tool step (the tool value names it)")

            effect = item.get("effect")
            effect_required = kind in ("tool", "command") or (kind == "prompt" and item.get("connector") is not None)
            if effect is None:
                if effect_required:
                    self.err("E033", f"{where}: 'effect' is required here: none, read, or write")
                effect = "none"
            elif effect not in EFFECTS:
                self.err("E033", f"{where}: 'effect' must be one of {', '.join(EFFECTS)}")
                effect = "none"
            if kind == "convert" and effect != "none":
                self.err("E033", f"{where}: a convert step has effect: none")
            step["effect"] = effect
            approval = item.get("approval", "required")
            if approval not in ("required", "auto"):
                self.err("E033", f"{where}: 'approval' must be required or auto")
                approval = "required"
            if "approval" in item and effect != "write":
                self.warn("W110", f"{where}: 'approval' has no meaning on a step that does not write")
            step["approval"] = approval
            on_fail = item.get("on_fail", "stop")
            if on_fail not in ("stop", "continue"):
                self.err("E033", f"{where}: 'on_fail' must be stop or continue")
                on_fail = "stop"
            step["on_fail"] = on_fail
            retries = item.get("retries", 0)
            if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 3:
                self.err("E033", f"{where}: 'retries' must be an integer from 0 to 3")
                retries = 0
            idem = item.get("idempotent", False)
            if not isinstance(idem, bool):
                self.err("E033", f"{where}: 'idempotent' must be true or false")
                idem = False
            if effect == "write" and retries > 0 and not idem:
                self.err("E033", f"{where}: a write step cannot have retries unless it is 'idempotent: true'")
            step["retries"], step["idempotent"] = retries, idem

            needs = []
            for n in as_list(item.get("needs")):
                if n not in earlier:
                    self.err("E041", f"{where}: needs {n!r}, which is unknown or not earlier in the list")
                else:
                    needs.append(n)
            step["needs"] = sorted(set(needs) | needed, key=earlier.index)
            step["when"] = None
            if item.get("when") is not None:
                if self._check_expr(item["when"], where + " when", ("inputs", "steps", "run"), earlier):
                    step["when"] = str(item["when"]).strip()
            step["output_schema"] = self._schema(item["output_schema"], where) if "output_schema" in item else None
            step["checks"] = self._checks(item.get("checks"), where,
                                          ("output",) + BASE_ROOTS + (LOOP_ROOTS if loop else ()), earlier)
            if kind == "convert" and any("judge" in c for c in step["checks"]):
                self.err("E051", f"{where}: a convert step is deterministic and can only have 'assert' checks")
            self.steps.append(step)
            earlier.append(sid)

    def _validate_success(self, raw: Any) -> None:
        self.success = self._checks(raw, "x-owf-success", ("inputs", "steps", "run"),
                                    [s["id"] for s in self.steps])

    def _validate_usage(self) -> None:
        if self.errors:
            return
        used_conn = {s["connector"] for s in self.steps if s["connector"]}
        for cid, conn in self.connectors.items():
            if conn["kind"] == "host":
                cur = conn.get("fallback")
                if cid in used_conn:
                    while cur:
                        used_conn.add(cur)
                        cur = self.connectors[cur].get("fallback")
        for cid in self.connectors:
            if cid not in used_conn:
                self.warn("W105", f"connector {cid!r} is declared but no step uses it")
        fm_text = json.dumps([self.fm.get("x-owf-steps"), self.fm.get("x-owf-success")], default=str) + self.body
        for inp in self.inputs:
            if not re.search(r"\binputs(\.|\[\s*['\"])" + re.escape(inp["name"]) + r"\b", fm_text):
                self.warn("W105", f"input {inp['name']!r} is declared but no step uses it")
        by_id = {s["id"]: s for s in self.steps}

        def deterministic(step: dict) -> bool:
            return (step["kind"] == "convert" or step["output_schema"] is not None
                    or any("assert" in c for c in step["checks"]))
        for step in self.steps:
            if step["kind"] != "convert" and step["output_schema"] is None and not step["checks"]:
                self.warn("W111", f"step {step['id']!r} has no output_schema and no checks: nothing says that it succeeded")
            if step["effect"] == "write":
                for dep in step["needs"]:
                    if not deterministic(by_id[dep]):
                        self.warn("W112", f"step {step['id']!r} writes with data from step {dep!r}, which has no "
                                          "output_schema and no assert check")
                if step["approval"] == "auto":
                    self.warn("W113", f"step {step['id']!r} has 'approval: auto': it applies only while the "
                                      "workflow is human-reviewed")

    # -- reporting ---------------------------------------------------------- #
    def report(self) -> dict:
        life = self.lifecycle()
        return {
            "path": str(self.path), "workflow": self.concept_id, "valid": not self.errors,
            "errors": len(self.errors), "warnings": len(self.warnings),
            "status": life["status"], "stale": life["stale"], "trust_tier": life["trust_tier"],
            "findings": [{"level": lv, "code": code, "message": msg} for lv, code, msg in self.findings],
        }


def _path_parts(node: ast.AST) -> list:
    parts: list = []
    while isinstance(node, (ast.Attribute, ast.Subscript)):
        parts.append(node.attr if isinstance(node, ast.Attribute) else ast.literal_eval(node.slice))
        node = node.value
    parts.append(node.id if isinstance(node, ast.Name) else None)
    return list(reversed(parts))


def find_workflows(paths: list[str], root_arg: str | None = None) -> list[Workflow]:
    """Workflows named directly, or found under a directory. Dot-paths are skipped (OKF 3.2)."""
    out: list[Workflow] = []
    root = Path(root_arg).resolve() if root_arg else None
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            wf = Workflow(p, root)
            if not wf.is_workflow and not wf.errors:
                wf.err("E002", "this file has no 'x-owf-version' key: it is not an OWF workflow")
            out.append(wf)
        elif p.is_dir():
            base = root or find_bundle_root(p)
            for f in sorted(p.rglob("*.md")):
                rel = f.relative_to(p)
                if any(part.startswith(".") for part in rel.parts) or f.name in ("index.md", "log.md"):
                    continue
                wf = Workflow(f, base)
                if wf.is_workflow:
                    out.append(wf)
        else:
            die(f"no such file or directory: {raw}")
    return out


# --------------------------------------------------------------------------- #
# Preflight (SPEC 6.5)
# --------------------------------------------------------------------------- #

def merge_connectors(workflows: list[Workflow]) -> tuple[dict[str, dict], list[str]]:
    merged: dict[str, dict] = {}
    problems: list[str] = []
    for wf in workflows:
        for cid, conn in wf.connectors.items():
            if cid not in merged:
                merged[cid] = json.loads(json.dumps(conn))
                merged[cid]["used_by"] = [wf.concept_id]
                continue
            have = merged[cid]
            have["used_by"].append(wf.concept_id)
            if have["kind"] != conn["kind"]:
                problems.append(f"connector {cid!r} has kind {have['kind']} in one workflow and {conn['kind']} in another")
                continue
            have["optional"] = have["optional"] and conn["optional"]
            if conn["kind"] == "mcp":
                known = {norm(t["name"]) for t in have["tools"]}
                have["tools"] += [t for t in conn["tools"] if norm(t["name"]) not in known]
                have["match"] = list(dict.fromkeys(have["match"] + conn["match"]))
    return merged, problems


def _inventory_tools(server: dict) -> dict[str, dict]:
    tools = {}
    for t in as_list(server.get("tools")):
        if isinstance(t, str):
            tools[norm(t)] = {"name": t, "args": None}
        elif isinstance(t, dict) and t.get("name"):
            tools[norm(t["name"])] = {"name": str(t["name"]), "args": t.get("args")}
    return tools


def match_connectors(connectors: dict[str, dict], inventory: dict, pins: dict[str, str]) -> tuple[dict, list, list]:
    bindings: dict[str, dict] = {}
    problems: list[str] = []
    warnings: list[str] = []
    servers = [s for s in as_list(inventory.get("servers")) if isinstance(s, dict) and s.get("name")]
    cli = {str(c) for c in as_list(inventory.get("cli"))}
    caps = {str(c) for c in as_list(inventory.get("capabilities"))}

    for cid, conn in connectors.items():
        kind = conn["kind"]
        bind: dict[str, Any] = {"kind": kind, "available": False}
        if kind == "mcp":
            if cid in pins:
                cands = [s for s in servers if norm(s["name"]) == norm(pins[cid])]
                if not cands:
                    bind["reason"] = f"pinned server {pins[cid]!r} is not in the inventory"
            else:
                wanted = [norm(m) for m in conn["match"] if norm(m)]
                cands = [s for s in servers if norm(s["name"]) in wanted]
                if not cands:
                    cands = [s for s in servers if any(w in norm(s["name"]) for w in wanted)]
                if not cands:
                    bind["reason"] = f"no connected server matches {conn['match']}"
                elif len(cands) > 1:
                    names = [s["name"] for s in cands]
                    bind["reason"] = (f"ambiguous: {names} all match {conn['match']}. "
                                      f"Choose one with --bind {cid}=<server name>")
                    cands = []
            if cands:
                server = cands[0]
                have = _inventory_tools(server)
                tools, missing = {}, []
                for t in conn["tools"]:
                    hit = next((have[n] for n in [norm(t["name"])] + [norm(a) for a in t["aliases"]] if n in have), None)
                    if hit is None:
                        missing.append(t["name"])
                        continue
                    tools[t["name"]] = hit["name"]
                    if t["args"]:
                        if hit["args"] is None:
                            warnings.append(f"connector {cid!r}: the inventory does not list the arguments of "
                                            f"{hit['name']!r}, so {t['args']} could not be checked")
                        else:
                            lack = [a for a in t["args"] if norm(a) not in {norm(x) for x in as_list(hit["args"])}]
                            if lack:
                                missing.append(f"{t['name']} (no argument {', '.join(lack)})")
                bind["server"] = server["name"]
                if missing:
                    bind["reason"] = f"server {server['name']!r} lacks: {', '.join(missing)}"
                else:
                    bind.update(available=True, tools=tools)
        elif kind == "cli":
            command = conn["command"]
            found = shutil.which(command)
            if command in cli or found:
                bind.update(available=True, command=command)
                if found:
                    bind["path"] = found
            else:
                bind["reason"] = f"program {command!r} is not in the inventory 'cli' list and not on PATH"
        else:
            if cid in caps:
                bind["available"] = True
            else:
                bind["reason"] = "not in the inventory 'capabilities' list"
        bindings[cid] = bind

    for cid, conn in connectors.items():
        if bindings[cid]["available"]:
            continue
        if conn["kind"] == "host" and effective_connector(cid, connectors, bindings):
            warnings.append(f"connector {cid!r} is not available; steps use fallback "
                            f"{effective_connector(cid, connectors, bindings)!r}")
        elif conn["optional"]:
            warnings.append(f"optional connector {cid!r} is not available ({bindings[cid]['reason']}); "
                            "steps that use it are skipped")
        else:
            problems.append(f"connector {cid!r}: {bindings[cid]['reason']}")
    return bindings, problems, warnings


def effective_connector(cid: str, connectors: dict[str, dict], bindings: dict) -> str | None:
    """The connector to use for cid: itself, or the first available host fallback."""
    seen = set()
    cur: str | None = cid
    while cur and cur not in seen:
        seen.add(cur)
        if bindings.get(cur, {}).get("available"):
            return cur
        conn = connectors.get(cur) or {}
        cur = conn.get("fallback") if conn.get("kind") == "host" else None
    return None


def owf_dir(root: Path) -> Path:
    return root / ".owf"


# --------------------------------------------------------------------------- #
# Runs (SPEC 11, 12)
# --------------------------------------------------------------------------- #

def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save_run(run_path: Path, run: dict) -> None:
    run_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = run_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(run, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(run_path)


def load_run(arg: str) -> tuple[Path, dict, Workflow]:
    run_path = Path(arg).resolve()
    if not run_path.is_file():
        die(f"no such run record: {arg}")
    try:
        run = json.loads(run_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        die(f"the run record is not JSON: {exc}")
    root = run_path.parent.parent.parent
    wf_path = root / (run["workflow"] + ".md")
    if not wf_path.is_file():
        die(f"the workflow of this run is gone: {wf_path}")
    if file_hash(wf_path) != run.get("workflow_sha256"):
        die("the workflow file changed after the run started (SPEC 11.4). Start a new run.", 1)
    wf = Workflow(wf_path, root)
    if wf.errors:
        die("the workflow is no longer valid. Run 'owf.py validate' on it.", 1)
    return run_path, run, wf


def run_ctx(run: dict) -> dict:
    steps = {}
    for sid, st in run["steps"].items():
        if st["status"] == "pending":
            continue
        entry = {"status": st["status"]}
        if st["status"] == "passed":
            entry["output"] = st.get("output")
        steps[sid] = entry
    return {"inputs": run["inputs"], "steps": steps,
            "run": {"id": run["run_id"], "started_at": run["started_at"], "date": run["started_at"][:10]}}


def apply_checks(step: dict, output: Any, ctx: dict, judges: list | None) -> tuple[bool, list[dict]]:
    """Schema, assert, and judge results for one output. Returns (all ok, results)."""
    results: list[dict] = []
    if step.get("output_schema") is not None:
        errs = schema_check(step["output_schema"], output)
        results.append({"schema": True, "ok": not errs, **({"reason": "; ".join(errs)} if errs else {})})
    local = dict(ctx, output=output)
    j = 0
    for chk in step.get("checks", []):
        if "assert" in chk:
            try:
                ok, reason = bool(eval_expr(chk["assert"], local)), None
            except ExprError as exc:
                ok, reason = False, str(exc)
            res = {"assert": chk["assert"], "ok": ok}
            if not ok:
                res["reason"] = reason or chk.get("message") or "the expression is false"
                if reason and chk.get("message"):
                    res["message"] = chk["message"]
        else:
            verdict = (judges or [])[j] if j < len(judges or []) else {}
            j += 1
            res = {"judge": chk["judge"], "ok": verdict.get("ok") is True, "reason": verdict.get("reason", "")}
        results.append(res)
    return all(r["ok"] for r in results), results


def settle(run: dict, step: dict, status: str, **fields: Any) -> None:
    st = run["steps"][step["id"]]
    st["status"] = status
    st["ended_at"] = iso(now_utc())
    st.update(fields)


def needs_approval(run: dict, step: dict) -> bool:
    if step["effect"] != "write":
        return False
    return not (step["approval"] == "auto" and run.get("trust_tier") == "human-reviewed")


def halted_by(run: dict, wf: Workflow) -> str | None:
    for step in wf.steps:
        if run["steps"][step["id"]]["status"] == "failed" and step["on_fail"] == "stop":
            return step["id"]
    return None


def build_action(run: dict, wf: Workflow, step: dict, ctx: dict) -> dict:
    bindings = run["bindings"]
    if step["kind"] == "tool":
        bind = bindings[step["connector"]]
        return {"connector": step["connector"], "server": bind.get("server"),
                "tool": bind.get("tools", {}).get(step["tool"], step["tool"]),
                "args": resolve(step["args"], ctx)}
    if step["kind"] == "command":
        return {"connector": step["connector"], "command": resolve(step["command"], ctx, quote=True)}
    action: dict[str, Any] = {"prompt": resolve(step["prompt"], ctx)}
    if step.get("has_input"):
        action["input"] = resolve(step["input"], ctx)
    if step["connector"]:
        eff = effective_connector(step["connector"], wf.connectors, bindings)
        action["host"] = {"connector": eff, "capability": wf.connectors[eff]["capability"]}
        if eff != step["connector"]:
            action["host"]["fallback_for"] = step["connector"]
    return action


def _why(results: list[dict]) -> str:
    return "; ".join(f"{r.get('assert') or r.get('judge') or 'output_schema'}: {r.get('reason', '')}"
                     for r in results if not r["ok"])


def _fail(run: dict, step: dict, reason: str, **fields: Any) -> dict | None:
    """Mark a step as failed. Returns the result to give back when the step stops the run."""
    settle(run, step, "failed", reason=reason, **fields)
    return {"done": True, "halted_by": step["id"]} if step["on_fail"] == "stop" else None


def _payload(run: dict, step: dict, st: dict, action: dict, attempt: int) -> dict:
    payload = {
        "step": step["id"], "title": step["title"], "kind": step["kind"], "effect": step["effect"],
        "approval": "required" if needs_approval(run, step) else "not needed",
        "attempt": attempt, "max_attempts": step["retries"] + 1,
        "action": action,
        "expects": {"output_schema": step["output_schema"],
                    "asserts": [c["assert"] for c in step["checks"] if "assert" in c],
                    "judges": [c["judge"] for c in step["checks"] if "judge" in c]},
    }
    if st.get("last_failure"):
        payload["last_failure"] = st["last_failure"]
    return payload


def _advance_loop(run: dict, wf: Workflow, step: dict, ctx: dict) -> dict | None:
    """A for_each step (SPEC 7.6). Returns a result to give back, or None to go on to the next step."""
    st = run["steps"][step["id"]]
    if "items" not in st:
        try:
            items = resolve(step["for_each"], ctx)
        except ResolveError as exc:
            return _fail(run, step, f"for_each: {exc}")
        if not isinstance(items, list):
            return _fail(run, step, f"for_each must resolve to a list (it is {_type_of(items)})")
        if len(items) > step["max_items"]:
            return _fail(run, step, f"for_each has {len(items)} items and max_items is {step['max_items']}: "
                                    "no item was done")
        st["items"], st["iterations"] = items, []
    items, done = st["items"], st["iterations"]

    def outputs() -> list:
        return [d["output"] for d in done]

    if step["kind"] == "convert":
        for i in range(len(done), len(items)):
            local = dict(ctx, item=items[i], index=i)
            try:
                output = run_conversion(step["convert"], resolve(step["input"], local),
                                        resolve(step["options"], local))
            except (ResolveError, ConvertError) as exc:
                return _fail(run, step, f"item {i}: {exc}", output=outputs())
            ok, results = apply_checks(step, output, local, None)
            if not ok:
                return _fail(run, step, f"item {i}: {_why(results)}", output=outputs(),
                             failed_item={"index": i, "output": output, "checks": results})
            done.append({"output": output, "checks": results})
        st["attempts"] = len(done)
        settle(run, step, "passed", output=outputs())
        return None
    try:
        actions = [build_action(run, wf, step, dict(ctx, item=items[i], index=i))
                   for i in range(len(done), len(items))]
    except ResolveError as exc:
        return _fail(run, step, str(exc), output=outputs())
    if not actions:
        settle(run, step, "passed", output=outputs())
        return None
    if run.get("dry_run") and step["effect"] == "write":
        settle(run, step, "skipped", reason="dry run: a write step is not done", preview=actions)
        return None
    payload = _payload(run, step, st, actions[0], st.get("item_attempts", 0) + 1)
    payload["iteration"] = {"index": len(done), "total": len(items), "item": items[len(done)]}
    if payload["approval"] == "required" and len(actions) > 1:
        payload["batch"] = actions
    return {"done": False, "next": payload}


def advance(run: dict, wf: Workflow) -> dict:
    """Settle every step that needs no agent work, and return what to do next."""
    if halted_by(run, wf):
        return {"done": True, "halted_by": halted_by(run, wf)}
    for step in wf.steps:
        sid = step["id"]
        st = run["steps"][sid]
        if st["status"] != "pending":
            continue
        ctx = run_ctx(run)
        blocked = [n for n in step["needs"] if run["steps"][n]["status"] != "passed"]
        if blocked:
            settle(run, step, "skipped", reason="needs " + ", ".join(
                f"{n} ({run['steps'][n]['status']})" for n in blocked))
            continue
        if step["connector"] and not effective_connector(step["connector"], wf.connectors, run["bindings"]):
            settle(run, step, "skipped", reason=f"connector {step['connector']!r} is not available on this host")
            continue
        if step["when"]:
            try:
                go = bool(eval_expr(step["when"], ctx))
            except ExprError as exc:
                res = _fail(run, step, f"when: {exc}")
                if res:
                    return res
                continue
            if not go:
                settle(run, step, "skipped", reason=f"when is false: {step['when']}")
                continue
        if not st.get("started_at"):
            st["started_at"] = iso(now_utc())
        if step["for_each"] is not None:
            res = _advance_loop(run, wf, step, ctx)
            if res:
                return res
            continue
        if step["kind"] == "convert":
            st["attempts"] = 1
            try:
                output = run_conversion(step["convert"], resolve(step["input"], ctx), resolve(step["options"], ctx))
            except (ResolveError, ConvertError) as exc:
                res = _fail(run, step, str(exc))
            else:
                ok, results = apply_checks(step, output, ctx, None)
                res = None
                if ok:
                    settle(run, step, "passed", output=output, checks=results)
                else:
                    res = _fail(run, step, _why(results), output=output, checks=results)
            if res:
                return res
            continue
        try:
            action = build_action(run, wf, step, ctx)
        except ResolveError as exc:
            res = _fail(run, step, str(exc))
            if res:
                return res
            continue
        if run.get("dry_run") and step["effect"] == "write":
            settle(run, step, "skipped", reason="dry run: a write step is not done", preview=action)
            continue
        return {"done": False, "next": _payload(run, step, st, action, st.get("attempts", 0) + 1)}
    return {"done": True, "halted_by": None}


def summary(run: dict) -> dict:
    return {sid: ({"status": st["status"]} | ({"reason": st["reason"]} if st.get("reason") else {})
                  | ({"items_done": f"{len(st['iterations'])}/{len(st['items'])}"} if "items" in st else {})
                  | ({"preview": st["preview"]} if st.get("preview") else {}))
            for sid, st in run["steps"].items()}


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_validate(args: argparse.Namespace) -> int:
    workflows = find_workflows(args.paths, args.root)
    reports = [wf.report() for wf in workflows]
    bad = sum(1 for r in reports if not r["valid"])
    warned = sum(1 for r in reports if r["warnings"])
    failed = bad > 0 or (args.strict and warned > 0) or not reports
    if args.json:
        emit({"owf_version": OWF_VERSION, "ok": not failed, "workflows": reports,
              **({"note": "no workflow found (no file has an x-owf-version key)"} if not reports else {})})
    else:
        if not reports:
            print("No workflow found: no file under these paths has an 'x-owf-version' key.")
        for r in reports:
            state = "valid" if r["valid"] else "NOT VALID"
            print(f"{r['path']}: {state} ({r['errors']} error(s), {r['warnings']} warning(s)) "
                  f"[status: {r['status']}, trust: {r['trust_tier']}]")
            for f in r["findings"]:
                print(f"  {f['level']:<7} {f['code']}  {f['message']}")
        if reports:
            print(f"\n{len(reports)} workflow(s): {len(reports) - bad} valid, {bad} not valid.")
    return 1 if failed else 0


def _valid_or_die(workflows: list[Workflow]) -> None:
    if not workflows:
        die("no workflow found", 1)
    bad = [wf for wf in workflows if wf.errors]
    if bad:
        emit({"ok": False, "reason": "validation errors: fix them first",
              "workflows": [wf.report() for wf in bad]})
        sys.exit(1)


def cmd_requirements(args: argparse.Namespace) -> int:
    workflows = find_workflows(args.paths, args.root)
    _valid_or_die(workflows)
    merged, problems = merge_connectors(workflows)
    emit({
        "ok": not problems, "problems": problems,
        "connectors": list(merged.values()),
        "inventory_template": {
            "host": "<name of this host>",
            "servers": [{"name": "<connected MCP server name>", "tools": ["<tool name>"]}],
            "cli": [c["command"] for c in merged.values() if c["kind"] == "cli"],
            "capabilities": ["<id of each host connector that this host can fulfil>"],
        },
    })
    return 1 if problems else 0


def cmd_preflight(args: argparse.Namespace) -> int:
    workflows = find_workflows(args.paths, args.root)
    _valid_or_die(workflows)
    roots = {wf.root for wf in workflows}
    if len(roots) != 1:
        die("the workflows are in more than one bundle: run preflight once for each bundle")
    root = roots.pop()
    try:
        inventory = json.loads(Path(args.inventory).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die(f"cannot read the inventory: {exc}")
    if not isinstance(inventory, dict):
        die("the inventory must be a JSON object (SPEC 6.4)")
    pins = {}
    for raw in args.bind or []:
        cid, sep, server = raw.partition("=")
        if not sep or not cid or not server:
            die(f"--bind needs ID=SERVER (got {raw!r})")
        pins[cid] = server
    merged, problems = merge_connectors(workflows)
    bindings, more, warnings = match_connectors(merged, inventory, pins)
    problems += more
    record = {"owf_version": OWF_VERSION, "host": inventory.get("host"), "checked_at": iso(now_utc()),
              "connectors": bindings}
    out_path = owf_dir(root) / "bindings.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    emit({"ok": not problems, "problems": problems, "warnings": warnings,
          "bindings_file": str(out_path), "connectors": bindings,
          "workflows": [wf.concept_id for wf in workflows]})
    return 1 if problems else 0


INDEX_TEMPLATE = """---
okf_version: "0.3"
title: {title}
description: Workflows for {title}. Use it to run repeatable, checked agent workflows.
x-owf-version: "{version}"
---

# Workflows

* [Workflows](workflows/) - Repeatable agent workflows in the Open Workflow Format.
"""

WORKFLOW_TEMPLATE = """---
type: Workflow
title: {title}
description: TODO. One sentence that says what this workflow does and when to use it.
status: draft
generated: {{ by: "owf/{version}", at: "{now}" }}
x-owf-version: "{version}"
x-owf-inputs:
  - {{ name: topic, type: string, required: true, description: What to write about. }}
x-owf-connectors: []
x-owf-steps:
  - id: draft
    title: Write a short note
    prompt: {{ section: "Step: draft" }}
    input: "${{inputs.topic}}"
    output_schema:
      type: object
      required: [text]
      properties:
        text: {{ type: string, minLength: 20 }}
    checks:
      - assert: len(output.text) <= 600
        message: The note is longer than 600 characters.
x-owf-success:
  - assert: steps.draft.status == "passed"
---

# Step: draft

Write a note of two or three sentences about the topic in the input.
Return a JSON object with one key, `text`.
"""


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.dir).resolve()
    title = args.title or root.name.replace("-", " ").replace("_", " ").strip().title() or "Workflows"
    made, kept = [], []

    def write(rel: str, content: str) -> None:
        target = root / rel
        if target.exists():
            kept.append(rel)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        made.append(rel)

    write("index.md", INDEX_TEMPLATE.format(title=title, version=OWF_VERSION))
    write("workflows/index.md", "# Workflows\n\n")
    write("schemas/.gitkeep", "")
    write(".gitignore", "# OWF runtime files: host-specific bindings and run records (SPEC 3, 12)\n.owf/\n")
    emit({"ok": True, "bundle_root": str(root), "created": made, "kept": kept,
          "next": f"owf.py new {root} <workflow-name>"})
    return 0


def cmd_new(args: argparse.Namespace) -> int:
    root = Path(args.bundle).resolve()
    if not root.is_dir():
        die(f"no such bundle directory: {args.bundle}. Run 'owf.py init' first.")
    name = args.name[:-3] if args.name.endswith(".md") else args.name
    if not re.match(r"^[a-z0-9][a-z0-9-]*$", name) or name in ("index", "log"):
        die("the name must use lowercase letters, digits, and hyphens, and cannot be 'index' or 'log'")
    target = root / "workflows" / f"{name}.md"
    if target.exists():
        die(f"{target} exists already", 1)
    title = args.title or name.replace("-", " ").capitalize()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(WORKFLOW_TEMPLATE.format(title=title, version=OWF_VERSION, now=iso(now_utc())), encoding="utf-8")
    index = target.parent / "index.md"
    line = f"* [{title}]({name}.md) - TODO. One sentence that says what this workflow does.\n"
    if index.exists():
        text = index.read_text(encoding="utf-8")
        index.write_text(text + ("" if text.endswith("\n") else "\n") + line, encoding="utf-8")
    else:
        index.write_text("# Workflows\n\n" + line, encoding="utf-8")
    emit({"ok": True, "workflow": str(target), "next": f"edit the file, then: owf.py validate {target}"})
    return 0


def _read_inputs(args: argparse.Namespace, wf: Workflow) -> tuple[dict, list[str]]:
    supplied: dict[str, Any] = {}
    problems: list[str] = []
    try:
        if args.inputs_file:
            supplied.update(json.loads(Path(args.inputs_file).read_text(encoding="utf-8")))
        if args.inputs:
            supplied.update(json.loads(args.inputs))
    except (OSError, ValueError, TypeError) as exc:
        die(f"cannot read the inputs: they must be a JSON object ({exc})")
    declared = {i["name"]: i for i in wf.inputs}
    for raw in args.input or []:
        name, sep, value = raw.partition("=")
        if not sep:
            die(f"--input needs NAME=VALUE (got {raw!r})")
        spec = declared.get(name)
        if spec and spec["type"] in ("string", "date", "timestamp"):
            supplied[name] = value
        else:
            try:
                supplied[name] = json.loads(value)
            except ValueError:
                supplied[name] = value
    values: dict[str, Any] = {}
    for name in supplied:
        if name not in declared:
            problems.append(f"input {name!r} is not declared by the workflow")
    for name, spec in declared.items():
        if name in supplied and supplied[name] is not None:
            value = supplied[name]
        elif spec["has_default"]:
            value = spec["default"]
        elif spec["required"]:
            problems.append(f"required input {name!r} has no value")
            continue
        else:
            values[name] = None
            continue
        if not input_ok(spec["type"], value):
            problems.append(f"input {name!r} must be a {spec['type']} (got {json.dumps(value)[:60]})")
        elif spec["enum"] and not any(_eq(value, e) for e in spec["enum"]):
            problems.append(f"input {name!r} must be one of {spec['enum']}")
        values[name] = value
    return values, problems


def cmd_start(args: argparse.Namespace) -> int:
    wf_path = Path(args.workflow)
    if not wf_path.is_file():
        die(f"no such workflow file: {args.workflow}")
    wf = Workflow(wf_path, Path(args.root).resolve() if args.root else None)
    if not wf.is_workflow and not wf.errors:
        wf.err("E002", "this file has no 'x-owf-version' key: it is not an OWF workflow")
    _valid_or_die([wf])
    life = wf.lifecycle()
    notices: list[str] = []
    if life["status"] == "deprecated":
        if not args.allow_deprecated:
            emit({"ok": False, "reason": "the workflow is deprecated (SPEC 11.2). Run it only when the user asks "
                                         "for this workflow explicitly, with --allow-deprecated.",
                  "superseded_by": life["superseded_by"]})
            return 1
        notices.append("The workflow is deprecated. The user asked for it explicitly.")
    elif life["status"] != "stable":
        notices.append(f"The workflow has status {life['status']!r}: confirm with the user before you do any step.")
    if life["stale"]:
        notices.append("The workflow is past its stale_after: tell the user that it needs a new check.")

    bind_path = owf_dir(wf.root) / "bindings.json"
    bindings: dict = {}
    if wf.connectors:
        if not bind_path.is_file():
            emit({"ok": False, "reason": "no bindings: run 'owf.py preflight' first (SPEC 6.5)",
                  "expected": str(bind_path)})
            return 1
        bindings = json.loads(bind_path.read_text(encoding="utf-8")).get("connectors", {})
        problems = []
        for cid, conn in wf.connectors.items():
            if cid not in bindings:
                problems.append(f"connector {cid!r} is not in the bindings: run preflight again")
            elif not effective_connector(cid, wf.connectors, bindings) and not conn["optional"]:
                problems.append(f"connector {cid!r} is not available: {bindings[cid].get('reason')}")
        if problems:
            emit({"ok": False, "reason": "preflight has not passed for this workflow", "problems": problems})
            return 1
        bindings = {cid: bindings[cid] for cid in wf.connectors}

    values, problems = _read_inputs(args, wf)
    if problems:
        emit({"ok": False, "reason": "the inputs are not valid", "problems": problems,
              "inputs": [{k: i[k] for k in ("name", "type", "required", "default", "enum", "description")}
                         for i in wf.inputs]})
        return 1

    started = now_utc()
    slug = re.sub(r"[^a-z0-9]+", "-", wf.path.stem.lower()).strip("-") or "workflow"
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{slug}-{secrets.token_hex(2)}"
    run = {
        "owf_version": OWF_VERSION, "run_id": run_id, "workflow": wf.concept_id,
        "workflow_sha256": file_hash(wf.path), "runner": args.runner, "dry_run": bool(args.dry_run),
        "started_at": iso(started), "ended_at": None, "status": "running",
        "trust_tier": life["trust_tier"], "inputs": values, "bindings": bindings,
        "steps": {s["id"]: {"status": "pending", "attempts": 0} for s in wf.steps}, "success": [],
    }
    run_path = owf_dir(wf.root) / "runs" / f"{run_id}.json"
    nxt = advance(run, wf)
    save_run(run_path, run)
    emit({"ok": True, "run": str(run_path), "run_id": run_id, "workflow": wf.concept_id,
          "dry_run": run["dry_run"], "trust_tier": life["trust_tier"], "notices": notices,
          "steps": summary(run), **nxt})
    return 0


def cmd_next(args: argparse.Namespace) -> int:
    run_path, run, wf = load_run(args.run)
    if run["status"] != "running":
        emit({"ok": True, "done": True, "status": run["status"], "steps": summary(run)})
        return 0
    nxt = advance(run, wf)
    save_run(run_path, run)
    emit({"ok": True, "run": str(run_path), "steps": summary(run), **nxt})
    return 0


def _read_judges(raw: str | None, count: int, what: str) -> list[dict]:
    if count == 0:
        return []
    if raw is None:
        die(f"{what} has {count} judge check(s): give the verdicts with "
            "--judge '[{\"ok\": true, \"reason\": \"...\"}]', one for each, in order")
    try:
        judges = json.loads(raw)
    except ValueError as exc:
        die(f"--judge is not JSON: {exc}")
    if (not isinstance(judges, list) or len(judges) != count
            or not all(isinstance(j, dict) and isinstance(j.get("ok"), bool) for j in judges)):
        die(f"--judge must be a list of {count} verdict(s), each with a boolean 'ok' and a 'reason'")
    return judges


def cmd_record(args: argparse.Namespace) -> int:
    run_path, run, wf = load_run(args.run)
    if run["status"] != "running":
        die(f"the run is {run['status']} already", 1)
    nxt = advance(run, wf)
    save_run(run_path, run)
    if nxt["done"] or nxt["next"]["step"] != args.step:
        expected = None if nxt["done"] else nxt["next"]["step"]
        die(f"step {args.step!r} is not the current step (the current step is {expected!r}). "
            "Steps run in order: use 'owf.py next'.")
    step = next(s for s in wf.steps if s["id"] == args.step)
    st = run["steps"][args.step]
    ctx = run_ctx(run)
    loop = step["for_each"] is not None
    index = len(st["iterations"]) if loop else None
    if loop:
        ctx = dict(ctx, item=st["items"][index], index=index)
    judge_count = sum(1 for c in step["checks"] if "judge" in c)
    approved: dict = {}

    if args.error is not None:
        ok, results, output = False, [], None
        failure = f"the action failed: {args.error}"
    else:
        try:
            if args.output is not None:
                output = json.loads(args.output)
            elif args.output_file is not None:
                text = Path(args.output_file).read_text(encoding="utf-8")
                try:
                    output = json.loads(text)
                except ValueError:
                    output = text
            elif args.output_text_file is not None:
                output = Path(args.output_text_file).read_text(encoding="utf-8")
            else:
                output = args.output_text
        except (OSError, ValueError) as exc:
            die(f"cannot read the output: {exc}")
        if needs_approval(run, step):
            if not args.approved_by or not args.approved_by.startswith("human:") or len(args.approved_by) < 7:
                emit({"ok": False, "recorded": False, "step": args.step,
                      "reason": "this step writes and needs the approval of a person (SPEC 11.3). Show the "
                                "action to the user before you do it. After they approve and you do it, record "
                                "it with --approved-by human:<id>. Never approve for the user."})
                return 1
            approved = {"approved_by": args.approved_by}
        judges = _read_judges(args.judge, judge_count, f"step {args.step!r}")
        ok, results = apply_checks(step, output, ctx, judges)
        failure = _why(results)

    st["attempts"] = st.get("attempts", 0) + 1
    tries = st["attempts"]
    if loop:
        st["item_attempts"] = st.get("item_attempts", 0) + 1
        tries = st["item_attempts"]
    if ok:
        st.pop("last_failure", None)
        if loop:
            st["iterations"].append({"output": output, "checks": results, **approved})
            st["item_attempts"] = 0
        else:
            settle(run, step, "passed", output=output, checks=results, **approved)
        result = "passed"
    elif tries <= step["retries"]:
        st["last_failure"] = failure
        result = "retry"
    else:
        st.pop("last_failure", None)
        if loop:
            failure = f"item {index}: {failure}"
            settle(run, step, "failed", output=[d["output"] for d in st["iterations"]], reason=failure,
                   failed_item={"index": index, "output": output, "checks": results})
        else:
            settle(run, step, "failed", output=output, checks=results, reason=failure)
        result = "failed"
    nxt = advance(run, wf)
    save_run(run_path, run)
    emit({"ok": result == "passed", "recorded": True, "step": args.step, "result": result,
          **({"iteration": {"index": index, "total": len(st["items"])}} if loop else {}),
          "attempts": tries, "checks": results,
          **({"reason": failure} if result != "passed" else {}),
          "steps": summary(run), **nxt})
    return 0 if result == "passed" else 1


def cmd_finish(args: argparse.Namespace) -> int:
    run_path, run, wf = load_run(args.run)
    if run["status"] != "running":
        emit({"ok": run["status"] == "succeeded", "status": run["status"], "steps": summary(run)})
        return 0 if run["status"] == "succeeded" else 1
    nxt = advance(run, wf)
    if not nxt["done"]:
        save_run(run_path, run)
        die(f"step {nxt['next']['step']!r} is still pending: the run is not complete")
    halted = nxt.get("halted_by")
    if halted:
        for step in wf.steps:
            if run["steps"][step["id"]]["status"] == "pending":
                settle(run, step, "skipped", reason=f"the run stopped at step {halted!r}")
    ctx = run_ctx(run)
    results: list[dict] = []
    if halted:
        ok, why = False, f"step {halted!r} failed with on_fail: stop"
    elif wf.success:
        judge_count = sum(1 for c in wf.success if "judge" in c)
        judges = _read_judges(args.judge, judge_count, "x-owf-success")
        ok, results = apply_checks({"checks": wf.success}, None, ctx, judges)
        why = None if ok else "an x-owf-success check failed"
    else:
        failed = [sid for sid, st in run["steps"].items() if st["status"] == "failed"]
        ok = not failed
        why = None if ok else f"step(s) failed: {', '.join(failed)}"
    run["status"] = "succeeded" if ok else "failed"
    run["ended_at"] = iso(now_utc())
    run["success"] = results
    save_run(run_path, run)
    emit({"ok": ok, "status": run["status"], **({"reason": why} if why else {}), "success": results,
          "dry_run": run["dry_run"], "steps": summary(run), "run": str(run_path)})
    return 0 if ok else 1


def cmd_status(args: argparse.Namespace) -> int:
    run_path = Path(args.run)
    if not run_path.is_file():
        die(f"no such run record: {args.run}")
    run = json.loads(run_path.read_text(encoding="utf-8"))
    emit({"run_id": run["run_id"], "workflow": run["workflow"], "status": run["status"],
          "dry_run": run["dry_run"], "started_at": run["started_at"], "ended_at": run["ended_at"],
          "trust_tier": run.get("trust_tier"), "inputs": run["inputs"], "steps": summary(run),
          "success": run.get("success", [])})
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    text = Path(args.infile).read_text(encoding="utf-8") if args.infile else sys.stdin.read()
    takes_text = args.name in ("csv-to-json", "yaml-to-json", "jsonl-to-json", "text-to-lines")
    try:
        value = text if takes_text else json.loads(text)
        options = json.loads(args.options) if args.options else {}
        result = run_conversion(args.name, value, options)
    except (ValueError, ConvertError) as exc:
        die(str(exc), 1)
    out = result if isinstance(result, str) else json.dumps(result, indent=2, ensure_ascii=False)
    if args.outfile:
        Path(args.outfile).write_text(out + ("" if out.endswith("\n") else "\n"), encoding="utf-8")
    else:
        print(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="owf.py", description="Open Workflow Format v0.1 tool")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.set_defaults(fn=fn)
        return p

    p = add("validate", cmd_validate, "check workflow files without running them")
    p.add_argument("paths", nargs="+")
    p.add_argument("--json", action="store_true")
    p.add_argument("--strict", action="store_true", help="treat warnings as failures")
    p.add_argument("--root", help="bundle root (default: found from index.md)")

    p = add("requirements", cmd_requirements, "list the connectors that workflows need")
    p.add_argument("paths", nargs="+")
    p.add_argument("--root")

    p = add("preflight", cmd_preflight, "match connectors to an inventory and write bindings")
    p.add_argument("paths", nargs="+")
    p.add_argument("--inventory", required=True)
    p.add_argument("--bind", action="append", metavar="ID=SERVER")
    p.add_argument("--root")

    p = add("init", cmd_init, "create a bundle for workflows")
    p.add_argument("dir")
    p.add_argument("--title")

    p = add("new", cmd_new, "create a workflow from the template")
    p.add_argument("bundle")
    p.add_argument("name")
    p.add_argument("--title")

    p = add("start", cmd_start, "start a run")
    p.add_argument("workflow")
    p.add_argument("--inputs")
    p.add_argument("--inputs-file")
    p.add_argument("--input", action="append", metavar="NAME=VALUE")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--runner", default="agent/unknown", help="actor string of the runner (OKF 7)")
    p.add_argument("--allow-deprecated", action="store_true")
    p.add_argument("--root")

    p = add("next", cmd_next, "show the next step of a run")
    p.add_argument("run")

    p = add("record", cmd_record, "record the output of the current step and check it")
    p.add_argument("run")
    p.add_argument("step")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--output", help="the output as JSON")
    g.add_argument("--output-file", help="a file with the output (JSON, or text when it is not JSON)")
    g.add_argument("--output-text", help="the output as text")
    g.add_argument("--output-text-file", help="a file with the output, always read as text")
    g.add_argument("--error", help="the action failed: the error message")
    p.add_argument("--judge", help="JSON list of verdicts, one for each judge check")
    p.add_argument("--approved-by", help="human:<id> of the person who approved a write step")

    p = add("finish", cmd_finish, "decide if the run succeeded")
    p.add_argument("run")
    p.add_argument("--judge")

    p = add("status", cmd_status, "show a run record")
    p.add_argument("run")

    p = add("convert", cmd_convert, "run a known conversion")
    p.add_argument("name", choices=sorted(CONVERSIONS))
    p.add_argument("--in", dest="infile")
    p.add_argument("--out", dest="outfile")
    p.add_argument("--options")

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
