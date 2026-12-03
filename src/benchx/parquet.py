"""The store's row: the message columns derived from the result schema, plus the store's own.

`arrow_type` and `to_row` are the mapping of measurement-result-parquet.md §2:
closed objects become structs, open objects canonical JSON, observations one
typed list. `message_table` is that row alone (tools/json_to_parquet.py
writes it); the store adds the columns it derives at ingest beside it
(prototype-design.md §4).
"""

from datetime import datetime

from ._pyarrow import require_pyarrow
from .core import catalog
from .core.hashing import canonical, sha256_hex

pa, _ = require_pyarrow("Parquet support")

RESULT_SCHEMA = catalog.schema("measurement-result", catalog.MEASUREMENT_RESULT)
if RESULT_SCHEMA is None:
    raise RuntimeError(
        f"result schema not found under {catalog.SCHEMAS}; "
        "reinstall benchx, or set BENCHX_SCHEMAS to a directory of schemas"
    )

TIMESTAMP = pa.timestamp("us", tz="UTC")
JSON_TYPE = pa.json_()
SCALARS = {"string": pa.string(), "integer": pa.int64(), "number": pa.float64(), "boolean": pa.bool_()}
_ALLOF_ASSERTION_KEYS = frozenset({"required", "not", "if", "then", "else", "description", "$comment"})


def _resolve_ref(node: dict, defs: dict) -> dict:
    seen: set[str] = set()
    while "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
            raise ValueError(f"unsupported $ref: {ref!r}")
        name = ref.removeprefix("#/$defs/")
        if name in seen:
            raise ValueError(f"cyclic $ref: {ref!r}")
        if name not in defs:
            raise ValueError(f"unknown $ref: {ref!r}")
        seen.add(name)
        node = defs[name]
    return node


def arrow_type(node, defs):
    """Map one JSON Schema node to an Arrow type."""
    node = _resolve_ref(node, defs)
    if "allOf" in node and "type" not in node:  # a reference narrowed by assertions
        parts = node["allOf"]
        if not isinstance(parts, list) or not parts or not isinstance(parts[0], dict) or "$ref" not in parts[0]:
            raise ValueError(f"unsupported allOf without a leading reference: {node}")
        for extra in parts[1:]:
            if not isinstance(extra, dict) or not set(extra) <= _ALLOF_ASSERTION_KEYS:
                raise ValueError(f"unsupported allOf assertion: {node}")
        return arrow_type(parts[0], defs)
    if "oneOf" in node:  # union of closed objects, or number-or-object observation
        branches = [_resolve_ref(b, defs) for b in node["oneOf"]]
        objects = [b for b in branches if b.get("type") == "object"]
        others = [b for b in branches if b.get("type") != "object"]
        closed = all(b.get("additionalProperties") is False and "properties" in b for b in objects)
        # to_row stores a bare value in `value`, so the only other alternative
        # allowed is a number beside one object whose `value` is a number.
        bare = [b.get("type") for b in others] == ["number"] and len(objects) == 1
        if not objects or not closed or (others and not bare):
            raise ValueError(f"unsupported oneOf: {node}")
        if others:
            props = objects[0]["properties"]
            if "value" not in props or arrow_type(props["value"], defs) != SCALARS["number"]:
                raise ValueError(f"unsupported oneOf: a bare number needs a number `value` to be stored in: {node}")
            if not set(objects[0].get("required", [])) <= {"value"}:
                raise ValueError(f"unsupported oneOf: bare number requires only `value`: {node}")
        required = set.intersection(*(set(b.get("required", [])) for b in objects))
        types = {}  # in first-appearance order
        for b in objects:
            for k, v in b["properties"].items():
                t = arrow_type(v, defs)
                if types.setdefault(k, t) != t:
                    raise ValueError(f"oneOf alternatives disagree on the type of {k!r}: {types[k]} and {t}")
        return pa.struct([pa.field(k, t, k not in required) for k, t in types.items()])
    if "const" in node or "enum" in node:
        literals = {type(v) for v in node.get("enum", [node.get("const")])}
        if literals not in ({str}, {int}):  # bool is not int here: type(True) is bool
            raise ValueError(f"unsupported const or enum: {node}")
        return pa.string() if literals == {str} else pa.int64()
    if node.get("type") == "array":
        if "items" not in node:
            raise ValueError(f"unsupported array without items: {node}")
        return pa.list_(pa.field("element", arrow_type(node["items"], defs), False))
    if node.get("type") == "object":
        if node.get("additionalProperties") is not False or "properties" not in node:
            return JSON_TYPE
        required = node.get("required", [])
        return pa.struct([pa.field(k, arrow_type(v, defs), k not in required) for k, v in node["properties"].items()])
    if node.get("format") == "date-time" and node.get("type") in (None, "string"):
        return TIMESTAMP
    scalar = node.get("type")
    if isinstance(scalar, str) and scalar in SCALARS:
        return SCALARS[scalar]
    if isinstance(scalar, list) and scalar and set(scalar) <= (set(SCALARS) | {"null"}):
        return JSON_TYPE  # mixed primitives stay JSON
    raise ValueError(f"unsupported schema node: {node}")


def _is_bare_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def to_row(data_type, value):
    """Shape one message value for its Arrow type."""
    conv = _compile_row(data_type)
    if conv is None:
        if value is not None and pa.types.is_struct(data_type) and not isinstance(value, dict):
            raise TypeError(f"expected dict for struct {data_type}, got {type(value).__name__}")
        return value
    return conv(value)


def _compile_row(data_type):
    """Compile a specialized converter for `data_type`, or `None` when identity suffices."""
    if data_type == JSON_TYPE:
        return lambda v: None if v is None else canonical(v).decode()
    if data_type == TIMESTAMP:
        return lambda v: None if v is None else datetime.fromisoformat(v)
    if pa.types.is_list(data_type):
        elem = _compile_row(data_type.value_type)
        if elem is None:
            return None
        return lambda v: None if v is None else [elem(x) for x in v]
    if pa.types.is_struct(data_type):
        transforms = {f.name: fn for f in data_type if (fn := _compile_row(f.type)) is not None}
        allows_bare = data_type.get_field_index("value") >= 0
        if not transforms and not allows_bare:
            return None

        def convert_struct(v):
            if v is None:
                return None
            if not isinstance(v, dict):
                if allows_bare and _is_bare_number(v):
                    return {"value": v}
                raise TypeError(f"expected dict for struct {data_type}, got {type(v).__name__}")
            if not transforms:
                return v
            return {k: transforms[k](val) if k in transforms else val for k, val in v.items()}

        return convert_struct
    return None


def _storage_type(dtype: pa.DataType) -> pa.DataType:
    """Replace `arrow.json` with `string` so `pa.Table.from_pylist` can build nested values."""
    if dtype == JSON_TYPE:
        return pa.string()
    if pa.types.is_struct(dtype):
        return pa.struct([pa.field(f.name, _storage_type(f.type), f.nullable) for f in dtype])
    if pa.types.is_list(dtype):
        elem = dtype.value_field
        return pa.list_(pa.field(elem.name, _storage_type(elem.type), elem.nullable))
    return dtype


def _storage_schema(schema: pa.Schema) -> pa.Schema:
    return pa.schema([pa.field(f.name, _storage_type(f.type), f.nullable) for f in schema])


# Columns the store derives at ingest, beside the message columns.
DERIVED = [
    pa.field("store_project", pa.string(), False),  # project, or local/<host> for a thin result
    pa.field("reported_coordinates_fingerprint", pa.string(), False),
    pa.field("payload_sha256", pa.string(), False),
    pa.field("attempt_signature", pa.string(), False),  # schema §5.3 attempt integrity
    # The document itself, canonical: the message columns cannot reproduce it (a bare
    # number and a structured observation map alike), and the comparator reads it.
    pa.field("document", JSON_TYPE, False),
    pa.field("work_order_ref", pa.string()),
    pa.field("work_order", JSON_TYPE),  # the referenced order, when it was delivered
]

_FINAL = arrow_type(RESULT_SCHEMA, RESULT_SCHEMA["$defs"])
# Which message schema a file was written under; the checksum tells drafts
# apart that change under one URI (measurement-result-parquet.md §3).
_METADATA = {
    "benchx.schema_uri": RESULT_SCHEMA["$id"],
    "benchx.message_schema_sha256": sha256_hex(canonical(RESULT_SCHEMA)),
}
MESSAGE_SCHEMA = pa.schema(list(_FINAL), metadata=_METADATA)
RESULTS_SCHEMA = pa.schema(list(_FINAL) + DERIVED, metadata=_METADATA)
_MESSAGE_BUILD_SCHEMA = _storage_schema(MESSAGE_SCHEMA)
_RESULTS_BUILD_SCHEMA = _storage_schema(RESULTS_SCHEMA)
_to_message_row = _compile_row(_FINAL) or (lambda doc: doc)


def _table(rows: list[dict], build_schema: pa.Schema, schema: pa.Schema) -> pa.Table:
    # Build with strings, then cast: PyArrow cannot fill nested JSON fields
    # from Python values directly.
    return pa.Table.from_pylist(rows, schema=build_schema).cast(schema)


def message_table(documents: list[dict]) -> pa.Table:
    """One row per validated result: the message columns alone."""
    return _table([_to_message_row(doc) for doc in documents], _MESSAGE_BUILD_SCHEMA, MESSAGE_SCHEMA)


def results_table(documents: list[dict], derived: list[dict]) -> pa.Table:
    """One row per result: the message columns, then the derived columns."""
    rows = [{**_to_message_row(doc), **extra} for doc, extra in zip(documents, derived, strict=True)]
    return _table(rows, _RESULTS_BUILD_SCHEMA, RESULTS_SCHEMA)
