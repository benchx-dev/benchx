"""The message columns of a result (measurement-result-parquet.md) and tools/json_to_parquet.py."""

import hashlib
import importlib.util
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import rfc8785

pa = pytest.importorskip("pyarrow")
import pyarrow.parquet as pq

from benchx import _pyarrow, core, parquet
from benchx import store as store_mod
from benchx.core import loader
from benchx.core.catalog import SCHEMAS
from benchx.results import ingest_documents

EXAMPLES = sorted((SCHEMAS / "measurement-result" / "0.1.0" / "examples").glob("*.json"))
# The tool lives in the checkout, not the package, so an installed copy skips its tests.
TOOL = Path(__file__).resolve().parents[1] / "tools" / "json_to_parquet.py"
DOCUMENT = Path(__file__).resolve().parents[1] / "docs" / "design" / "measurement-result-parquet.md"


@pytest.fixture(scope="module")
def messages():
    return [loader.read(path)[0] for path in EXAMPLES]


@pytest.fixture(scope="module")
def table(messages):
    return parquet.message_table(messages)


def test_rows_and_nullability(table, messages):
    assert table.schema == parquet.MESSAGE_SCHEMA
    assert table.column("ingest_key").to_pylist() == [m["ingest_key"] for m in messages]
    assert not table.schema.field("ingest_key").nullable
    assert table.schema.field("project").nullable


def test_open_objects_are_canonical_json(table, messages):
    assert table.schema.field("procedure").type == pa.json_()
    expected = [rfc8785.dumps(m["procedure"]).decode() if "procedure" in m else None for m in messages]
    assert table.column("procedure").to_pylist() == expected


def test_observations_keep_their_values(table, messages):
    for message, stored in zip(messages, table.column("measurement").to_pylist()):
        reported = message["measurement"].get("observations")
        values = None if reported is None else [o["value"] if isinstance(o, dict) else o for o in reported]
        assert values == (None if stored["observations"] is None else [o["value"] for o in stored["observations"]])


def _reported(data_type, value):
    """A message value as the columns keep it (measurement-result-parquet.md §6)."""
    if pa.types.is_struct(data_type):
        if not isinstance(value, dict):  # a bare observation number
            value = {"value": value}
        # A key the struct lacks is left as it is, so the comparison shows it as dropped.
        return {
            k: _reported(data_type.field(k).type, v) if data_type.get_field_index(k) >= 0 else v
            for k, v in value.items()
        }
    if pa.types.is_list(data_type):
        return [_reported(data_type.value_type, v) for v in value]
    return datetime.fromisoformat(value) if data_type == parquet.TIMESTAMP else value


def _stored(data_type, value):
    """A stored value as the message reported it: nulls are absent members, JSON text is parsed."""
    if value is None:
        return None
    if pa.types.is_struct(data_type):
        return {f.name: v for f in data_type if (v := _stored(f.type, value[f.name])) is not None}
    if pa.types.is_list(data_type):
        return [_stored(data_type.value_type, v) for v in value]
    return json.loads(value) if data_type == pa.json_() else value


def test_nothing_reported_is_dropped(table, messages):
    row_type = pa.struct(list(table.schema))
    for message, row in zip(messages, table.to_pylist()):
        assert _stored(row_type, row) == _reported(row_type, message)


def _type_name(data_type):
    if pa.types.is_list(data_type):
        return f"list of {_type_name(data_type.value_type)}"
    if pa.types.is_struct(data_type):
        return "struct"
    if data_type == pa.json_():
        return "json"
    if data_type == parquet.TIMESTAMP:
        return "timestamp[us, UTC]"
    return "float64" if data_type == pa.float64() else str(data_type)


def _schema_fields(struct, prefix=""):
    """Every field of an Arrow struct or schema, nested ones included, as (path, field)."""
    for field in struct:
        yield prefix + field.name, field
        inner = field.type.value_type if pa.types.is_list(field.type) else field.type
        if pa.types.is_struct(inner):
            yield from _schema_fields(inner, f"{prefix}{field.name}.")


def _listed_fields(listing):
    """The §3 listing as {path: type, `*` when non-nullable}, and the structs it
    abbreviates as `(as <field>)` as {path: field}. Indentation nests."""
    fields, same, parents = {}, {}, []  # parents: (indent, path) of the structs still open
    for line in listing.splitlines():
        indent = len(line) - len(line.lstrip())
        while parents and parents[-1][0] >= indent:
            parents.pop()
        entries, alias = re.fullmatch(r"(.*?),?\s*(?:\(as (\w+)\))?", line.strip()).groups()
        for entry in re.split(r", (?=\w+\*?: )", entries):
            name, data_type = entry.split(": ")
            path = ".".join([p for _, p in parents[-1:]] + [name.rstrip("*")])
            fields[path] = data_type + "*" * name.endswith("*")
        if alias:
            same[path] = alias
        elif data_type.endswith("struct"):
            parents.append((indent, path))
    return fields, same


def test_the_documented_listing_is_the_derived_schema():
    if not DOCUMENT.exists():
        pytest.skip("docs/ is not part of an installed benchx")
    listed, same = _listed_fields(DOCUMENT.read_text().split("```text\n")[1].split("```")[0])
    derived = dict(_schema_fields(parquet.MESSAGE_SCHEMA))
    structs = {}  # the first struct of each name, which is what `(as <field>)` points at
    for path, field in derived.items():
        if pa.types.is_struct(field.type):
            structs.setdefault(path.rsplit(".", 1)[-1], field.type)
    for path, name in same.items():
        assert derived[path].type == structs[name], f"{path} is not as {name}"
    assert listed == {
        path: _type_name(field.type) + "*" * (not field.nullable)
        for path, field in derived.items()
        if not any(path.startswith(f"{abbreviated}.") for abbreviated in same)
    }


def test_metadata_names_the_message_schema(table):
    metadata = table.schema.metadata
    assert metadata[b"benchx.schema_uri"] == parquet.RESULT_SCHEMA["$id"].encode()
    digest = hashlib.sha256(rfc8785.dumps(parquet.RESULT_SCHEMA)).hexdigest()
    assert metadata[b"benchx.message_schema_sha256"] == digest.encode()


def test_store_row_begins_with_the_message_columns():
    message = list(parquet.MESSAGE_SCHEMA)
    assert list(parquet.RESULTS_SCHEMA)[: len(message)] == message
    assert parquet.RESULTS_SCHEMA.metadata == parquet.MESSAGE_SCHEMA.metadata


def closed(json_type):
    return {"type": "object", "additionalProperties": False, "properties": {"x": {"type": json_type}}}


@pytest.mark.parametrize(
    "node",
    [
        {"const": True},
        {"enum": ["a", 1]},
        {"enum": []},
        {},
        {"type": "null"},
        {"type": "array"},
        {"$ref": "https://example.com/external.json"},
        {"$ref": "#/$defs/missing"},
        {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        {"oneOf": [{"type": "string"}, {"type": "integer"}]},
        {"oneOf": [closed("string"), closed("integer")]},
        {"oneOf": [closed("string"), {"type": "object", "properties": {"y": {"type": "string"}}}]},  # open
        {"oneOf": [closed("string"), {"type": "object", "additionalProperties": False}]},  # no properties
        {"oneOf": [{"type": "string"}, closed("string")]},  # a bare value that is not a number
        {"oneOf": [{"type": "number"}, closed("number")]},  # no `value` to hold the bare number
        {"oneOf": [{"type": "number"}, closed("number"), closed("number")]},
        {
            "oneOf": [
                {"type": "number"},
                {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["value", "other"],
                    "properties": {"value": {"type": "number"}, "other": {"type": "string"}},
                },
            ]
        },
        {"allOf": []},
        {"allOf": [{"minLength": 1}, closed("string")]},  # no leading reference
        {"allOf": [{"$ref": "#/$defs/x"}, {"properties": {"extra": {"type": "string"}}}]},
    ],
)
def test_unsupported_nodes_fail(node):
    with pytest.raises(ValueError):
        parquet.arrow_type(node, {"x": {"type": "string"}})


def test_chained_and_cyclic_refs():
    defs = {
        "a": {"$ref": "#/$defs/b"},
        "b": {"type": "string"},
        "cycle_a": {"$ref": "#/$defs/cycle_b"},
        "cycle_b": {"$ref": "#/$defs/cycle_a"},
    }
    assert parquet.arrow_type({"$ref": "#/$defs/a"}, defs) == pa.string()
    with pytest.raises(ValueError, match="cyclic"):
        parquet.arrow_type({"$ref": "#/$defs/cycle_a"}, defs)


def test_empty_message_table():
    empty = parquet.message_table([])
    assert empty.num_rows == 0
    assert empty.schema == parquet.MESSAGE_SCHEMA


def test_results_table_and_mismatched_lengths(messages):
    documents = [(path.name, path.read_text(encoding="utf-8")) for path in EXAMPLES]
    accepted, derived, outcome = ingest_documents(documents)
    assert outcome["rejected"] == []
    tbl = parquet.results_table(accepted, derived)
    assert tbl.schema == parquet.RESULTS_SCHEMA
    assert tbl.num_rows == len(messages)
    with pytest.raises(ValueError):
        parquet.results_table(accepted, derived[:-1])


def test_sub_microsecond_timestamp_truncation(messages):
    doc = json.loads(json.dumps(messages[0]))
    doc["provenance"]["started_at"] = "2026-07-18T09:12:44.123456789Z"
    assert core.check(doc, "measurement-result") == []
    tbl = parquet.message_table([doc])
    assert tbl.column("provenance").to_pylist()[0]["started_at"] == datetime(2026, 7, 18, 9, 12, 44, 123456, tzinfo=UTC)


def test_all_optional_schema_branches(messages):
    base = json.loads(json.dumps(messages[0]))
    censored = json.loads(json.dumps(base))
    censored["ingest_key"] += ":censored"
    censored["measurement"] = {
        "quantity": {"name": "wall-time", "unit": "s"},
        "status": "censored",
        "reason": "timeout",
        "constraint": {
            "kind": "interval",
            "lower": 0.0,
            "upper": 10.0,
            "lower_inclusive": True,
            "upper_inclusive": False,
            "cause": "wall-clock-limit",
        },
    }

    rich = json.loads(json.dumps(base))
    rich["ingest_key"] += ":rich"
    rich["coordinates"]["environment"]["system"] = {"os": None, "kernel": "6.8"}
    rich["measurement"] = {
        "quantity": {"name": "overhead-ratio", "unit": "1"},
        "status": "success",
        "observations": [
            {
                "value": 1.25,
                "ordinal": 0,
                "slot": 0,
                "time": "2026-07-18T09:12:44.123456789Z",
                "group": "g1",
                "pair": "p1",
                "included": True,
                "exclusion_reason": "none",
            }
        ],
        "derivation": {
            "name": "ratio",
            "method_version": "benchx/ratio/v1",
            "input_level": "observations",
            "inputs": [
                {"role": "numerator", "quantity": "wall-time"},
                {"role": "denominator", "quantity": "wall-time"},
            ],
        },
        "summaries": [
            {
                "type": "source_bounds",
                "statistic": "mean",
                "label": "range",
                "lower": 1.0,
                "upper": 2.0,
                "source": "producer",
            },
            {
                "type": "standard_uncertainty",
                "statistic": "mean",
                "value": 0.1,
                "method": "bootstrap",
                "source": "producer",
            },
            {
                "type": "expanded_uncertainty",
                "statistic": "mean",
                "value": 0.2,
                "coverage_factor": 2.0,
                "level": 0.95,
                "method": "normal",
                "source": "producer",
            },
        ],
    }
    rich["provenance"]["references"] = [
        {"role": "numerator", "result": {"producer": base["producer"]["name"], "ingest_key": base["ingest_key"]}}
    ]
    rich["quality"] = {"warnings": ["sample-warning"], "validation": {"correctness": "pass"}}

    for doc in (censored, rich):
        assert core.check(doc, "measurement-result") == []

    tbl = parquet.message_table([censored, rich])
    row_type = pa.struct(list(tbl.schema))
    for doc, row in zip([censored, rich], tbl.to_pylist()):
        assert _stored(row_type, row) == _reported(row_type, doc)


def test_to_row_rejects_bare_scalar_for_non_observation_struct(messages):
    no_value_struct = pa.struct([pa.field("name", pa.string(), False)])
    bare_value_struct = pa.struct([pa.field("value", pa.float64(), False)])
    obs_struct = parquet.MESSAGE_SCHEMA.field("measurement").type.field("observations").type.value_type
    assert parquet.to_row(pa.string(), "ok") == "ok"
    assert parquet.to_row(bare_value_struct, None) is None
    assert parquet.to_row(bare_value_struct, 2.5) == {"value": 2.5}
    assert parquet.to_row(bare_value_struct, {"value": 2.5}) == {"value": 2.5}
    assert parquet.to_row(parquet._FINAL, messages[0]) == parquet._to_message_row(messages[0])
    assert parquet.arrow_type({"type": ["string", "number", "null"]}, {}) == parquet.JSON_TYPE
    with pytest.raises(TypeError):
        parquet.to_row(no_value_struct, 1.5)
    with pytest.raises(TypeError):
        parquet.to_row(obs_struct, True)
    with pytest.raises(TypeError):
        parquet.to_row(bare_value_struct, True)


def test_pyarrow_helper_edge_cases(monkeypatch):
    monkeypatch.delitem(sys.modules, "pyarrow", raising=False)
    monkeypatch.setattr(_pyarrow.importlib.util, "find_spec", lambda name: object())
    assert _pyarrow.has_pyarrow() is True
    monkeypatch.setattr(
        _pyarrow.importlib.util, "find_spec", lambda name: (_ for _ in ()).throw(ValueError("bad spec"))
    )
    assert _pyarrow.has_pyarrow() is False

    real_import = __import__

    def fail_other(name, *args, **kwargs):
        if name == "pyarrow":
            raise ModuleNotFoundError("No module named 'other_dep'", name="other_dep")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fail_other)
    with pytest.raises(ModuleNotFoundError, match="other_dep"):
        _pyarrow.require_pyarrow("test")


def test_store_fields_walks_list_of_struct():
    fields = store_mod._fields(parquet.RESULTS_SCHEMA, pa)
    assert fields["measurement.observations[].value"] == "double"
    assert fields["provenance.artifacts[].uri"] == "string"


def test_store_atomic_write_cleans_up_tmp_on_error(tmp_path, monkeypatch, caplog):
    store_path = tmp_path / "store.parquet"
    store = store_mod.Store(store_path)
    docs = [(EXAMPLES[0].name, EXAMPLES[0].read_text(encoding="utf-8"))]
    store.ingest(docs)

    monkeypatch.setattr(
        store._pq,
        "write_table",
        lambda *a, **k: (_ for _ in ()).throw(pa.ArrowInvalid("bad column")),
    )
    with pytest.raises(pa.ArrowInvalid):
        store._write_parquet(parquet.results_table(*ingest_documents(docs)[:2]))
    assert not list(tmp_path.glob(".*.tmp"))

    monkeypatch.setattr(
        store._pq,
        "write_table",
        lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")),
    )
    with pytest.raises(OSError):
        store._write_parquet(parquet.results_table(*ingest_documents(docs)[:2]))
    assert not list(tmp_path.glob(".*.tmp"))

    # Appending to a table with a different schema_uri or a removed field logs a warning.
    monkeypatch.undo()
    old = pq.read_table(store_path)
    altered_meta = {**(old.schema.metadata or {}), b"benchx.schema_uri": b"urn:benchx:schema:measurement-result:0.0.1"}
    with_legacy = old.replace_schema_metadata(altered_meta).append_column("legacy", pa.array(["x"]))
    pq.write_table(with_legacy, store_path)
    with caplog.at_level("WARNING", logger="benchx.store"):
        store._write_parquet(parquet.results_table(*ingest_documents(docs)[:2]))
    assert any("appending schema" in r.message for r in caplog.records)
    assert any("absent from the current schema" in r.message and "legacy" in r.message for r in caplog.records)


@pytest.fixture
def tool():
    if not TOOL.exists():
        pytest.skip("tools/ is not part of an installed benchx")
    spec = importlib.util.spec_from_file_location("json_to_parquet", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_tool_writes_the_message_columns(tool, tmp_path, table):
    output = tmp_path / "results.parquet"
    assert tool.main(output, *EXAMPLES) == 0
    assert pq.read_table(output).equals(table, check_metadata=True)


def test_tool_writes_nothing_when_one_document_is_invalid(tool, tmp_path, capsys):
    bad = tmp_path / "bad.json"
    text = EXAMPLES[0].read_text()
    bad.write_text(text[: text.rindex("}")] + ', "ingest_key": "again"}')  # a duplicate key
    output = tmp_path / "results.parquet"
    assert tool.main(output, EXAMPLES[0], bad) == 1
    assert not output.exists()
    assert "bad.json: malformed" in capsys.readouterr().err
