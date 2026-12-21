# Measurement Results in Parquet

**Status:** Agreed

**Companion to:** `benchmark-result-schema.md` §5 (the message; where this document and the schema differ, the schema wins), `prototype-design.md` §4 (the local store, whose row begins with these columns)

**Author:** Rok Mihevc

## 1. Scope

`src/benchx/parquet.py` maps validated [ingest objects](benchmark-result-schema.md) (§5.2) to Arrow columns. `tools/json_to_parquet.py` writes them from JSON files. The result schema alone defines the message.

Each row represents one attempt and quantity. *Message columns* contain only reported facts. Stores add fingerprints, derived estimates, and entity tables separately (§4). The mapping loses byte-level detail. Stores needing the document keep it separately, as the local `document` column does.

## 2. Mapping

Derive Arrow types from `src/benchx/schemas/measurement-result/0.1.0/schema.json` as follows.

| JSON Schema node | Arrow and Parquet type |
|---|---|
| closed object (`additionalProperties: false`) | `struct` with the same field order; required properties are non-nullable |
| open object, or a value of mixed primitive types | `json`: the Arrow JSON extension type, written with the Parquet JSON logical type, holding RFC 8785 canonical text |
| `oneOf` of closed objects (`summaries`) | one `struct` with every property any alternative declares, in first-appearance order; non-nullable only when every alternative requires it; alternatives that give one property different types are an error, not a silent choice |
| `oneOf` of number and structured observation (`observations`) | the structured observation's `struct`; a bare number is stored with only `value` set |
| `allOf` of a reference and extra assertions (`derivation`) | the referenced type |
| array | `list` |
| string with `format: date-time` | `timestamp[us, UTC]` |
| string, enum, string const | `string` |
| integer, integer const | `int64` |
| number | `float64` |
| boolean | `bool` |
| any other `const`, `enum`, `oneOf`, or `allOf` | an error, so that a schema change the rules do not cover is noticed rather than stored loosely |

Project-defined keys keep workload parameters, subject configuration, protocol, environment identity and system description, resource selection, labels, and procedure in JSON. Canonicalization gives equal values identical strings. Promote keys to typed columns only as queries require.

## 3. Resulting schema

For message schema 0.1.0, whose messages carry `schema_version: "benchx/measurement-result/0.1.0"`. `*` marks a non-nullable field.

```text
schema_version*: string
producer*: struct
  name*: string, version*: string, mapping_version*: string
ingest_key*: string, attempt_key*: string, project: string
source*: struct
  uri*: string, type: string
revision*: struct
  key*: string, native_order: int64, native_time: timestamp[us, UTC]
benchmark: struct
  source*: struct                       (as source)
  revision: struct                      (as revision)
coordinates*: struct
  workload*: struct
    name*: string, parameters: json
    dataset: struct
      name*: string, version: string, sha256: string, parameters: json
  subject*: struct
    name*: string
    components*: list of struct
      role*: string, source: string, revision: string
    configuration: json
  protocol*: json
  environment*: struct
    schema_version*: string, identity*: json, system: json
  resource_selection: json
measurement*: struct
  quantity*: struct
    name*: string, unit*: string, direction: string, deterministic: bool
  kind: string, status*: string, reason: string
  constraint: struct
    kind*: string, lower: float64, upper: float64,
    lower_inclusive: bool, upper_inclusive: bool, cause*: string
  observations: list of struct
    value*: float64, ordinal: int64, slot: int64, time: timestamp[us, UTC],
    group: string, pair: string, included: bool, exclusion_reason: string
  derivation: struct                    (as estimator)
  summaries: list of struct
    type*: string
    estimator: struct
      name*: string, method_version*: string, input_level*: string,
      parameters: json
      inputs: list of struct
        role*: string, quantity*: string
    value: float64, source*: string, name: string, method: string,
    statistic: string, level: float64, lower: float64, upper: float64,
    label: string, coverage_factor: float64
procedure: json
provenance*: struct
  run_key: string, labels: json, native_id: string,
  started_at*: timestamp[us, UTC], ended_at: timestamp[us, UTC],
  subject_dirty*: string, subject_tree: string,
  benchmark_dirty*: string, benchmark_tree: string
  runner: struct
    name*: string, version: string
  original_unit: string, source_payload_uri: string,
  source_payload_sha256: string, ci_uri: string
  references: list of struct
    role*: string
    result*: struct
      producer*: string, ingest_key*: string
  artifacts: list of struct
    kind*: string, media_type*: string, schema: string, uri*: string,
    sha256*: string
  info: json
quality: struct
  warnings: list of string, validation: json
```

The file's key-value metadata records which message schema it was written under:

```text
benchx.schema_uri            = urn:benchx:schema:measurement-result:0.1.0
benchx.message_schema_sha256 = <SHA-256 of the RFC 8785 form of schema.json>
```

The checksum matters while 0.1.0 is a draft that changes under one URI.

## 4. Beside the message columns

Stores append derived columns after the message columns. The local store adds project, `reported_coordinates_fingerprint`, `payload_sha256`, attempt signature, canonical `document`, and referenced work order (`parquet.DERIVED`, [prototype design](prototype-design.md) §4). Each store defines its own layout.

Changing `schema.json` changes the Arrow schema. A single write (§5) uses one message schema identified by `benchx.message_schema_sha256`. The local store rewrites on every ingest, carrying old rows forward through PyArrow's permissive schema unification. Its checksum identifies the latest write's schema, which may differ from the original schema of older rows.

| Change to the message schema | Appending to a file written before it |
|---|---|
| an optional field is added | older rows read null |
| a field is removed | the field stays in the file, null in newer rows |
| an integer becomes a number | older rows are widened to `float64` |
| a required field is added, or a type changes otherwise | the append fails and the file is left as it was |

Only optional additions are compatible. Other changes require a new contract and file. The store does not check the checksum yet, so removals and widening pass silently and the last case raises a PyArrow error.

## 5. Writing and reading

Run from a checkout (`tools/` is unpackaged). The converter checks each document like `bx validate` and writes one file.

```bash
pip install -e .
python tools/json_to_parquet.py results.parquet \
    src/benchx/schemas/measurement-result/0.1.0/examples/*.json
```

Before schema validation, `benchx.core.loader` rejects I-JSON violations (RFC 7493) that parsing could conceal.

- **Duplicate keys** can yield different values across readers.
- **`NaN`, `Infinity`, and `-Infinity`** pass Python's parser but violate JSON and finite observation rules.
- **Integers beyond ±(2^53 − 1)** risk binary64 precision loss and cannot be serialized by RFC 8785.

RFC 8785 defines canonical text for `json` columns and schema checksums. One rejected document fails the run and leaves the entire batch unwritten.

Any Arrow-capable engine can query these columns in the output or local `store.parquet`. DuckDB uses dots for structs, list functions for observations, and JSON paths for open fields.

```sql
SELECT coordinates.workload.name     AS workload,
       measurement.quantity.name     AS quantity,
       len(measurement.observations) AS n,
       list_min([o.value FOR o IN measurement.observations]) AS minimum,
       coordinates.protocol->>'$.timer' AS timer
FROM 'results.parquet'
ORDER BY workload, quantity;
```

```text
workload      quantity         n     minimum   timer
matmul        cpu-time         10    0.000212  perf_counter
matmul        gpu-time         10    0.01836   cuda-events
parquet-read  cpu-temperature  4     61.0      NULL
parquet-read  wall-time        5     0.0363    perf_counter
truncate      overhead-ratio   NULL  NULL      perf_counter
truncate      wall-time        5     0.000128  perf_counter
```

The temperature is a condition of the wall-time attempt, read from a sensor rather than timed. The overhead ratio is an aggregate-only compound result, so it has no observations.

`tests/test_parquet.py` verifies the converter, failure cases, §3 listing, and example mappings, including row order, nullability, canonical JSON, observations, file metadata, and completeness.

## 6. Not covered

- The rules the message schema leaves to the ingest server or comparator: idempotency and conflicts on `(producer, ingest_key)`, unit immutability, attempt integrity, comparison profiles. The local store implements them (`prototype-design.md` §4).
- Entity tables, partitioning, and compaction.
- Reading a message back out of the message columns. Member order, number spelling, and whether an observation was a bare number are not kept; a store that needs the document keeps it (§1).
- Timestamps finer than microseconds are truncated to the column's precision.
