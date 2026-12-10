"""Local JSON Schema validation for MCP tool arguments.

This is intentionally a pragmatic subset of JSON Schema, covering what MCP
tool schemas actually use in practice: object/array/string/number/integer/
boolean/null types, required fields, enums, numeric bounds, string length and
pattern, array items, nested objects, and local ``$ref`` into ``$defs``.

It is not a full JSON Schema implementation. Unknown keywords are ignored
rather than rejected, so unusual-but-valid schemas still pass through.
"""

from __future__ import annotations

import re
from typing import Any

_TYPE_NAMES = {
    "object": dict,
    "array": list,
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def _resolve(schema: dict[str, Any], root: dict[str, Any], seen: set[str]) -> dict[str, Any]:
    """Follow local $ref pointers like '#/$defs/Foo'."""
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return schema
    if ref in seen:
        return {}
    seen = seen | {ref}
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return {}
        node = node[part]
    if not isinstance(node, dict):
        return {}
    merged = {**node, **{k: v for k, v in schema.items() if k != "$ref"}}
    return _resolve(merged, root, seen)


def _type_ok(value: Any, expected: str) -> bool:
    py = _TYPE_NAMES.get(expected)
    if py is None:
        return True
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, py)


def _fmt_path(path: str) -> str:
    return path or "(root)"


def validate(arguments: dict[str, Any], schema: dict[str, Any]) -> str | None:
    """Return an error message if arguments do not satisfy schema, else None."""
    root = schema if isinstance(schema, dict) else {}
    return _check(arguments, root, root, "$", set())


def _check(
    value: Any,
    schema: dict[str, Any],
    root: dict[str, Any],
    path: str,
    seen: set[str],
) -> str | None:
    schema = _resolve(schema, root, seen)
    if not schema:
        return None

    expected = schema.get("type")
    types = expected if isinstance(expected, list) else [expected]
    types = [t for t in types if isinstance(t, str)]
    if types and not any(_type_ok(value, t) for t in types):
        return f"{_fmt_path(path)}: expected {' | '.join(types)}, got {type(value).__name__}"

    if "enum" in schema and isinstance(schema["enum"], list):
        if value not in schema["enum"]:
            return f"{_fmt_path(path)}: value {value!r} not in enum {schema['enum']!r}"

    const = schema.get("const")
    if const is not None and value != const:
        return f"{_fmt_path(path)}: expected const {const!r}, got {value!r}"

    if "anyOf" in schema or "oneOf" in schema:
        variants = schema.get("anyOf") or schema.get("oneOf") or []
        if isinstance(variants, list) and variants:
            errors = []
            for variant in variants:
                if not isinstance(variant, dict):
                    continue
                err = _check(value, variant, root, path, seen)
                if err is None:
                    break
                errors.append(err)
            else:
                return f"{_fmt_path(path)}: does not match any allowed variant ({'; '.join(errors[:3])})"

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            return f"{_fmt_path(path)}: string shorter than {schema['minLength']}"
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return f"{_fmt_path(path)}: string longer than {schema['maxLength']}"
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            try:
                if not re.search(pattern, value):
                    return f"{_fmt_path(path)}: string does not match pattern {pattern!r}"
            except re.error:
                pass

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{_fmt_path(path)}: value {value} below minimum {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{_fmt_path(path)}: value {value} above maximum {schema['maximum']}"

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if key not in value:
                    return f"{_fmt_path(path)}: missing required field '{key}'"
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key, sub in properties.items():
                if key in value and isinstance(sub, dict):
                    err = _check(value[key], sub, root, f"{path}.{key}", seen)
                    if err:
                        return err
        if schema.get("additionalProperties") is False and isinstance(properties, dict):
            for key in value:
                if key not in properties:
                    return f"{_fmt_path(path)}: unexpected field '{key}'"

    if isinstance(value, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(value):
                err = _check(item, item_schema, root, f"{path}[{i}]", seen)
                if err:
                    return err
        if "minItems" in schema and len(value) < schema["minItems"]:
            return f"{_fmt_path(path)}: array shorter than {schema['minItems']}"
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return f"{_fmt_path(path)}: array longer than {schema['maxItems']}"

    return None
