# Benchmark Measurement Result Schema and Migration Contract

**Status:** Minimal draft incorporating source, metrology, and design-partner review

**Author:** Rok Mihevc

**Review date:** 2026-09-11

## 1. Purpose

This model supports ingest, comparison, and migration without assigning unsupported statistical meaning. Detection, alerts, thresholds, scheduling, run lifecycle, and environment setup are outside scope.

> A **measurement result** records one attempt's evidence for one quantity and workload variant, with conditions and provenance. It holds repeated measurements as observations when available; aggregate-only results are valid.

An attempt can report CPU time, GPU time, peak memory, and correctness separately, each with its own unit and a shared `attempt_key`. Retries get new keys.

> **Reported coordinates** describe what was measured and under what conditions. They include project, designated source, benchmark identity, workload variant, subject, protocol, environment, and optional resource selection. They exclude the revision axis, quantity, and provenance (including attempt/run keys and timestamps).

> **Comparison identity** comprises the coordinates that project policy requires to match for points to be in a series. Producers report coordinates and never declare identity or series membership.

> A **series** tracks estimates across designated subject revisions.
>
> **policy(reported coordinates) × quantity × estimator**

The server fingerprints reported coordinates for audit and applies a versioned identity policy to build indexes (§4.3). Other projections can follow different axes, such as kernel version. One stored batch can feed mean and median series (§4.5).

Each full result names two sources (§4.1 covers thin results). Top-level `source` and `revision` identify the subject axis. `benchmark` identifies the code defining and executing the workload. Policy normally maps its exact revision to a declared version or audited continuity mapping to avoid splitting history on each benchmark commit. Composite subjects such as Arrow–NumPy designate one axis and pin other components (§4.2).

**Coordinates** describe fixed aspects of the attempt (code, build, hardware, kernel, C library, runtime, timer, and calibration rule). **Measurements** include the measurand and condition measurements (such as temperature, load, and clock frequency), each a sibling result sharing `attempt_key` (§4.4). Quantity identifies what the number measures; neither quantity nor estimator is a coordinate. Identity policy, not field placement, decides whether a coordinate splits history: a Parquet-read study may ignore kernel and glibc versions while a `malloc` study must match glibc because it is under test.

For example, consider this Apache Arrow series.

- project: Apache Arrow benchmarks; subject/source: Apache Arrow from `https://github.com/apache/arrow`;
- workload variant: Parquet read with Snappy compression;
- quantity: wall time in seconds;
- estimator: mean;
- subject configuration: release build with Clang 18;
- benchmark identity: the suite source/revision;
- protocol: protocol version and the warmup/calibration strategy;
- environment: runner `bench-01` with a specified CPU and core policy, running Python 3.12; resource selection: absent, or a GPU UUID/device index for a per-device result.

Each revision contributes zero or more results. Here, changing parameters, quantity, protocol, environment identity, or estimator splits out into a new series. Changing only the estimator keeps the same coordinates. This policy ignores kernel and glibc changes. Run and attempt keys and timestamps never split history.

Scalar indexes support series lookup, revision ordering, plots, batch inspection, grouping by attempt, and producer tracing. Richer evidence needs no dedicated tables.

## 2. Vocabulary

| Term | Meaning here |
|---|---|
| **Run** | Orchestration-level grouping created by a scheduler, CLI, CI job, or similar work-order author. |
| **Attempt** | One execution request and outcome for one workload variant; it may complete, fail, or be skipped. A retry is a new attempt. |
| **Workload** | Named benchmark operation before its parameter domain is expanded. |
| **Parameter assignment** | One concrete value for each parameter of a workload, such as `{"size": 100}` from a domain of `size = [10, 100, 1000]`. |
| **Workload variant** | A workload plus one parameter assignment. |
| **Protocol** | How the subject is exercised and measured: protocol version, timer, warmup, calibration, and similar requested settings. A coordinate (§4.2); what the harness then did is `procedure`. |
| **Subject** | Implementation or system under test. It may contain several named components; one source is the revision axis. |
| **Quantity** | Named scalar output with a canonical unit, such as `wall-time` in `s` or `peak-rss` in `By`. An open, project-extensible vocabulary (§4.4). Canonical units use UCUM when representable. Part of the measurement, not a coordinate. |
| **Estimator** | Rule producing a scalar estimate, such as mean, median, minimum, slope, a percentile, a function of several input quantities, or a source-defined value. A series dimension chosen by project configuration, separately from the projection; reported only inside estimate summaries, never as a coordinate. |
| **Reported coordinates** | Producer-reported facts describing what was measured and under which conditions, fingerprinted before any policy is applied. |
| **Condition measurement** | A result for a state the system passes through during an attempt, such as temperature or load, sharing the measurand's `attempt_key` and marked `measurement.kind: condition`; an influence quantity, in metrology terms. Never a coordinate. |
| **Projection** | A function from reported coordinates to series: it names the axis a series follows, selects the subset that must match, and normalizes their values, for example canonical source URIs or a version mapped to a declared line (§4.3). The **identity policy** is a project's default projection, with the subject revision as its axis; other projections reuse its roles with a different axis. |
| **Role** | What a projection does with a fact: `match`, `normalize`, or `ignore` (§4.3). Not to be confused with a subject component's `role` (`primary` or a pinned name), a compound estimator's input roles (§4.5), or the conventional `role` workload parameter (§5.5). |
| **Comparison identity** | The part of the reported coordinates a projection requires to match. |
| **Series** | Derived comparison-time construct: one comparison identity × one quantity × one estimator under one projection. It exists from its first point; a comparison between points is a separate document (§5.5). Materialized as an index; never declared by producers. |
| **Observation** | One measured value produced by a repetition after declared normalization. |
| **Observation batch** | Observations of one quantity from one attempt. Three repetitions producing 1.0 ms, 1.1 ms, and 1.0 ms are three observations in one batch. |
| **Estimate** | Scalar produced by applying an estimator to an observation batch, used for plots and analysis; not a known “true value.” Producer estimates are typed summaries on the immutable result; derived estimates are series points. |
| **Statistic** | Numeric summary computed from observations, such as a mean, median, percentile, or standard deviation. |
| **Precision statistic** | Statistic describing observation dispersion, such as standard deviation, MAD, or IQR. |
| **Measurement uncertainty** | Uncertainty associated with an estimate. It is not synonymous with error or observation spread. |
| **Environment** | Host or allocation shared by an attempt's results, especially runner and hardware identity, plus the system it ran: kernel, C library, runtime. |

In metrology, the quantity intended for a workload variant at a revision is the **measurand**; it needs no database entity here. Use `accuracy`, `precision`, `error`, `bias`, `confidence interval`, and `coverage interval` only with their defined meanings, and preserve source terminology when its exact meaning is unknown.

## 3. Design rules

1. **Report facts.** Producers leave comparison identity and series assignment to policy (§4.3).
2. **Follow subject revision.** Ingest time cannot order history. Dirty state belongs to results (§4.1).
3. **One quantity per result.** Emit each named scalar quantity and unit as a separate result linked by `attempt_key`, splitting tuple outputs.
4. **Separate placement from identity.** Classify facts by meaning. Change history grouping through a new policy without rewriting results or mappings (§§4.2–4.3).
5. **Identify host and resource separately.** Environment identifies the shared host; optional resource selection identifies the CPU set, GPU, or partition a result applies to.
6. **Prefer observations.** Accept aggregate-only history marked producer-supplied.
7. **Type summaries.** Distinguish estimates, statistics, uncertainty, intervals, and opaque bounds (§5.3).
8. **Normalize before storage.** Use case-sensitive UCUM when possible. Keep original units in provenance.
9. **Make ingest auditable and idempotent.** Use stable namespaced producer identity. Exclude software version from the key (§5.4).
10. **Keep grouping in provenance.** The run author assigns `run_key` and executor assigns namespace-qualified `attempt_key`. Neither affects identity.
11. **Separate decision policy.** Direction, thresholds, guard bands, correctness verdicts, and alerts neither affect identity nor imply a verdict.
12. **Extend quantities by configuration.** Meaning and unit become immutable on first use (§4.4).
13. **Record observed coordinates.** Keep requests in the cited work order (§4.2).

## 4. Minimal schema

### 4.1 Core tables

| Table | One row represents | Key or invariant |
|---|---|---|
| `project` | namespace for project-defined names and policy | unique project key |
| `source` | versioned code or data source, usually a repository | unique `(project_id, canonical_uri)` |
| `workload_variant` | workload plus one resolved parameter assignment | unique `(project_id, name, parameters)` |
| `quantity` | named scalar output with canonical unit (UCUM unit when representable) and descriptive metadata (§4.4) | unique `(project_id, name)`; immutable after use |
| `environment` | host/allocation identity | unique `(identity_schema, fingerprint)` |
| `revision` | source revision plus the optional `native_order` and `native_time` reported with it | unique `(source_id, revision_key)` |
| `series` | derived index: one comparison identity × one quantity × one estimator under one projection | unique `series_fingerprint`; rebuildable |
| `series_point` | one entry of a series: the estimate one result contributes, recording which result and which series | unique `(series_fingerprint, producer, ingest_key)`; rebuildable |
| `benchmark_result` | immutable producer record for one attempt × one quantity | unique `(producer, ingest_key)`; indexed by `reported_coordinates_fingerprint` |

`workload_variant.parameters` is a canonical JSON object holding one assignment. `size=[10, 100, 1000]` defines three variants. An array such as a matrix shape can itself be one value. The benchmark resolves this before ingest. Optional `dataset` (name, version, checksum, and generation parameters) also distinguishes variants. UC-02 distinguishes baseline and variant with a `role` parameter.

Subject and benchmark share `source` and `revision` tables. Revision keys have no inherent order. Obtain ancestry from the repository or an auxiliary catalog keyed by `(source_id, revision_key)`. Keep parent hashes out of results. If neither graph is available, fall back to the producer's `native_order` or `native_time` (e.g. migrated LNT or rustc-perf). This gives linear order only. Ancestor baselines require a graph. Results remain queryable without any order.

Key `revision` by clean VCS id. Clean and dirty runs at one commit share a row. Required provenance flags `subject_dirty` and `benchmark_dirty` distinguish `clean`, `dirty`, and `unknown`. Mark dirty when tracked content, mode, or presence differs from HEAD or a submodule changes commit or has local changes. Otherwise a known unchanged checkout is clean. When a flag is `dirty`, the runner adds the matching `dirty-subject-tree` or `dirty-benchmark-tree` quality warning. Flags, ids, and warnings let consumers filter or annotate changes that asv would silently chart as the commit. Within-run dirty comparisons are local-only (§5.5).

**Working-tree identity.** `subject_tree` and `benchmark_tree` identify measured content independently of commit. For git, compute the tree id a commit of current tracked files would have on this machine. Update a scratch copy of the repository index to preserve staged `git add`, `git mv`, and `git rm --cached` changes in the original.

```sh
index=$(mktemp)
cp "$(git rev-parse --git-path index)" "$index"
GIT_INDEX_FILE=$index sh -c 'git add -u && git write-tree'
rm -f "$index"
```

A clean checkout yields HEAD's tree. A dirty checkout yields a tree for the uncommitted state. Equal ids identify the same tracked code across commits and timestamps. Committing that state later lets a comparator associate prior results with its revision.

**Tracked files only.** Include staged additions. Exclude untracked and ignored files from both flag and id. Otherwise scratch notes, results, builds, and editor files would mark almost every checkout dirty. An untracked source or benchmark can affect measurements without affecting the id, revision, or result flags. The runner logs one INFO entry counting untracked paths and naming the first ten. Use `git add` to include a file.

An in-tree suite shares subject identity. For an external suite ([runner schemas](runner-schema.md) §3.3), the flag applies to the single file. The file is `clean` only if it matches its committed version. An uncommitted suite file is `dirty`.

Two git limitations apply.

- Submodules and nested repositories contribute only HEAD ids. Their local edits remain visible in flags. Give a pinned component its own tree id when needed.
- Line-ending conversion, mode tracking, and clean filters affect hashes. Cross-producer equality for identical code requires matching normalization settings. This contract prescribes none.

A tree id identifies code without reconstructing it. Keep optional patches as `patch` artifacts. Other sources use native tree hashes or hash sorted paths and contents. Omit tree ids for `unknown` dirty state.

**Benchmark code without a revision.** Installed suites (e.g. `pip install pyperformance`) and directories vendored into images may lack VCS revisions. When `benchmark_tree` identifies the benchmark files, `benchmark.revision` is optional. Set `benchmark_dirty` to `dirty` for an unversioned suite because its cleanliness cannot be established. This alone does not make the result thin. Projects may match on tree or omit benchmark identity. Mapping exact revision to a declared version is unavailable.

**Thin local results.** Ad hoc laptop runs (UC-01, one-off stories) may omit `project` and `benchmark` and use hostname-only `local/v1` identity. They validate and support within-run comparisons. Ingest assigns `local/<hostname>` for vocabulary rows. Joining tracked history requires approved reprojection supplying missing coordinates (§6). When scripts themselves are under test (e.g. Narwhals overhead), name their repository in `source` and repeat it in `benchmark` or omit the latter.

`benchmark_result` immutably stores reported coordinates and fingerprint, `attempt_key`, outcome, observations, producer summaries, procedure, quality, and provenance as validated JSON. Promote structures to child tables only for concrete query, size, or integrity needs. Section 7 lists structures kept out of the core tables, including intervals and uncertainty components. Estimator and unit vocabularies remain configuration.

`series` and `series_point` index estimates. For example, `[50, 10, 25]` could track minimum Parquet read wall time on one runner over three revisions. Each point (e.g. `50`) links its series and contributing result in both directions. The server materializes series per identity and estimator, adding one point per eligible result. Other projections work on demand without deleting earlier indexes (§4.3). Use `series_fingerprint` for stable annotations and external references.

A composite subject keeps the axis explicit and pins every non-primary component:

```json
{
  "name": "arrow-numpy-interop",
  "components": [
    {"role": "primary"},
    {"role": "numpy", "source": "https://github.com/numpy/numpy", "revision": "v2.3.0"}
  ]
}
```

The checkout under test supplies the primary component. Its changing revision orders history outside comparison identity. Other components use fixed revisions as coordinates. For Narwhals overhead with `narwhals` primary and `pandas` pinned to `v2.2.3`, each commit adds a point to `truncate × pandas v2.2.3`.

Pin only exercised components. A Polars release leaves the pandas series alone. A pandas release starts a new series by default. Policy can group patches by release line or ignore the pin and annotate all versions together (§4.3). Always retain the reported pin so later policies can separate versions without losing earlier series.

### 4.2 Field placement

A different system implies a coordinate. A different state of the same system implies a measurement (§4.4). A GPU clock lock is a coordinate. The observed frequency is a measurement.

| Destination | Put here | Examples |
|---|---|---|
| **Workload-variant parameters** | Resolved controlled workload/input, including dataset identity and any parameter set from outside the harness | size, compression, scenario, role, dataset name/version/checksum, `OMP_NUM_THREADS` |
| **Subject descriptor** | What is under test: components, roles, pinned non-axis revisions, build/configuration | Arrow–NumPy roles, build type, compiler/flags, JIT/AOT mode, backend |
| **Benchmark identity** | Exact code that defined/executed the workload | source URI, revision |
| **Protocol** | How the subject is exercised and measured | protocol version, warmup/GC/calibration policy, adaptive vs. pedantic timing, timer, CUDA events vs. synchronization, cache-clearing policy, interleaving schedule |
| **Environment identity** | Host or allocation shared by an attempt | runner, CPU model, available accelerators, memory, cluster shape |
| **Environment system** | The system the attempt ran on, beyond what names the host | kernel, glibc, microcode, drivers, image digest, host runtime such as Python version, the environment the measured process ran in |
| **Resource selection** | Optional resource one result applies to | CPU/core set, GPU UUID/device index, accelerator partition |
| **Condition measurements** | States the system passes through, each a sibling result sharing `attempt_key` (§4.4) | load, temperature, clock frequency |
| **Result procedure** | Realized batch-wide acquisition details and the limits imposed | repetitions completed, inner iterations selected, warmups performed, round and slot within the run, durations, caches actually cleared, timeout imposed |
| **Provenance** | Audit metadata | run/attempt keys, caller labels, dirty flags and working-tree ids, CI link, logs, runner software, references to input or anchor results, patch and dependency manifest artifacts, source payload |

Apply three placement tests.

- **What changes?** Artifact settings belong to subject, exercise and measurement settings to protocol, and surrounding system facts to `environment.system`. Place each fact in one destination for adapter consistency.
- **Intended or realized?** Put adaptive minimum duration and requested cache resets in protocol, realized loop count and actual resets in procedure. Use system readings when available, warning `requested-value-mismatch` on disagreement. Otherwise record the request with a warning such as `build-config-unverified`. Keep ordinal, group, pair, and inclusion data on observations.
- **Explanation or audit?** Coordinates can explain estimate changes and support grouping, display, and filtering. Put timer, harness, probe, and reduction versions in protocol regardless of policy unless purely for audit. Provenance traces individual results to runs, logs, and inputs.

**External parameters.** When runner arguments or environment variables select a variant, record them in `workload.parameters` under their original names. Keep `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, and `OPENBLAS_NUM_THREADS` distinct. A generic `threads` value would hide whether two or three libraries were capped. One versus ten threads compares like size 10 versus 1000. The adapter must resolve conflicts with native fields such as Google Benchmark `threads:N` before ingest.

**Measured process.** Record the actual allowlisted environment per result in `environment.system` under `process.environment`. Default policy matches it so unexpected inherited variables stay visible and split history. Explicit variant selectors remain parameters. Workers must receive the same environment for this record to hold. Apply the [allowlist](benchmark-environments.md) (§3.1) to every referenced artifact too, since CI credentials could otherwise reach shared stores.

**Subject name.** The requester supplies `subject.name`. Derive it from a URI only as an ad hoc fallback. A repository may host both C++ and Python subjects, while forks, mirrors, or renames may give one subject several URIs.

The top-level `source` is the authoritative axis. The subject component with role `primary` may omit its `source`; if present it must match, and a mismatch is an identity violation (§5.4). Non-primary components carry a source URI and pinned revision as fixed coordinates.

**Environment setup.** Preparers obtain, build, and install subjects and pins. The runner never builds or installs. Revisions alone cannot distinguish a wheel from a source build. The runner or adapter records facts known to matter. Put artifact settings (install method, build type, flags, or BLAS backend) in subject configuration, system facts in `environment.system`, and optional full inventories in dependency manifest artifacts. The schema prescribes no specific setup facts. It aims to distinguish environments without reconstructing them.

**Probes** pair quantities with instrumentation. `GPUTimeProbe` might report `gpu-time` via CUDA events and `OSSMemoryProbe` might report `peak-rss` via an OS counter. The schema defines no vocabulary for probe names. Appendix B recommends consistent keys for open protocol, system, and procedure objects to avoid accidental series splits.

The use cases in [`docs/use-cases/`](../use-cases/README.md) and their [template](../use-cases/UC_NN_TEMPLATE.md) reason in four coordinates. They map onto this schema as follows; note that the template's "environment" includes dependency versions, which are pinned subject components here, while `environment` in this document means the host.

| Use-case coordinate | Schema placement |
|---|---|
| Code identity | workload variant and its parameters/dataset; benchmark identity |
| Code version | subject revision, dirty flag, and working-tree id; subject configuration; pinned non-primary components |
| Environment | environment identity and system (OS, microcode); resource selection; condition measurements for load |
| Execution context | protocol; procedure (`round`, `slot`); structured observation keys; `run_key` and caller labels |

### 4.3 Fingerprints

The **reported-coordinate fingerprint** preserves the complete tuple before any policy: top-level project/source, the exact `benchmark` identity, and the `coordinates` object of §5.2. It never contains row IDs, the quantity, an estimator, the axis revision, or attempt/run keys.

```text
reported_coordinates_fingerprint = SHA-256("benchmark-reported-coordinates-v1\0" + JCS(reported_coordinates))
```

The **identity policy** is the default projection. It uses subject revision as axis, so `schemas/identity-policy/0.1.0` stores only roles for other facts. Apply `match`, `normalize`, or `ignore` to derive comparison identity. Normalization can unify source URIs or map benchmark revisions to declared versions. Warn on points where ignored facts change so views and detectors see them without splitting history.

`examples/default.json` matches every coordinate except specified `environment.system` fields previously excluded (hostname, OS, kernel, C library, CPU firmware and settings, GPU driver and ids, firmware, image digest, and cgroup limits). Unlisted or misplaced facts can split a series unnecessarily but cannot merge unrelated results.

Apply continuity mappings here for renames, new parameters, and machine upgrades. A separate design specifies format, authoring, and audit. Change `identity_schema` whenever semantics or mappings change. Operational releases preserving the schema leave history intact.

Other projections (comparison profiles in §5.5 or kernel sweeps) reuse roles with a different axis. Materialize the same series structure on demand with its ingest watermark. Never update or rebuild that snapshot. Request a new one for later results or policy edits.

An axis may combine factors. Order numbers by value (20 before 1000) and strings naturally (`6.8` before `6.10`). Non-code axes must match subject trees unless deliberately mixing code, as a time trend may. Each versioned projection name incorporates `identity_schema` and replaces it in `comparison_fingerprint` to separate projections.

```text
comparison_fingerprint = SHA-256("benchmark-comparison-v1\0" + identity_schema + "\0" + JCS(comparison_identity))
estimator_fingerprint  = SHA-256("benchmark-estimator-v1\0" + JCS(estimator))
series_fingerprint     = SHA-256("benchmark-series-v6\0" + comparison_fingerprint + "\0" + quantity_name + "\0" + estimator_fingerprint)
```

`JCS` is RFC 8785 canonical JSON. The server computes all fingerprints; canonical source URIs, number/string normalization, omitted values, estimator method versions, and identity schema definitions are part of the contract.

### 4.4 Quantity vocabulary

Projects define an open vocabulary. Wall time has the same standing as CPU and GPU time, memory, hardware counters, throughput, energy, binary size, and quality scores. Appendix A gives examples. Each declaration uses these fields.

- **`name`**, stable within the project and immutable once used. Distinct semantics need distinct names: bytes allocated, returned-object size, and peak RSS are three quantities, never one `memory`.
- **`unit`**, the canonical UCUM unit (rule 8). Counts are `1`; rates are unit-per-time such as `By/s`. Synthetic units are named as what they are: a simulator's weighted cycle estimate is `estimated-cycles` in `1`, never seconds.
- **`direction`** *(optional)*: `lower-is-better` or `higher-is-better`. Recorded because producers know it; excluded from identity and verdicts (rule 11).
- **`deterministic`** *(optional)*: repetition under fixed conditions reproduces the value, as with simulated instruction counts or binary size. One observation is then complete evidence, not a weak sample.

Percentiles are estimators, not quantities: tracked p99 latency is quantity `latency` with estimator `p99`, one series per percentile. The same physical quantity may be a measurand in one series and a condition measurement beside another; name and unit conventions are shared so a value moves between the two without translation.

**Condition measurements.** A state the system passes through during an attempt, such as temperature or load, is a sibling result for its own quantity sharing the measurand's `attempt_key`, with `measurement.kind` `condition` and `protocol.probe` naming the sensor and how it was read (Appendix B). The kind belongs to the result, not the quantity, so consumers tell what an attempt measured from what it recorded beside it without consulting the work order. A probe that cannot read yields status `skipped` with reason `probe-unavailable`. `examples/arrow-temperature.json` is the temperature sibling of `examples/arrow.json`.

### 4.5 Estimators and compound outputs

An estimator declaration has a name, method version, optional parameters that can alter the value such as percentile interpolation, and an input level of `observations` or `estimates`. Project configuration lists the estimators it materializes, separately from the identity policy: the estimator enters `series_fingerprint` on its own (§4.3), so the list is not part of what makes two results the same measurement. For every result with sufficient observations, the server writes a derived point per server-computable configured estimator; a result with only producer estimates joins only the series of the estimators it reported. Adding an estimator later creates points for results with observations, never rewrites a stored result, and leaves the policy and every existing series unchanged.

A **compound estimator** additionally declares semantic input roles and quantities, which enter `estimator_fingerprint`. A separate `provenance.references` list maps roles to stable `(producer, ingest_key)` input references, which do not enter identity. Inputs may be any results in the same `run_key`: siblings of one attempt, as for a CPU/GPU critical-time; or results of different attempts, as for a Narwhals-over-pandas overhead ratio across two role variants or an anchor measurement in a cross-machine study. Explicit references remove ambiguity when a run holds several candidates. Paired observations carry matching group/ordinal or pair keys.

```json
{
  "estimator": {
    "name": "max",
    "method_version": "benchx/max/v1",
    "input_level": "estimates",
    "inputs": [{"role": "cpu", "quantity": "cpu-time"}, {"role": "gpu", "quantity": "gpu-time"}]
  },
  "references": [
    {"role": "cpu", "result": {"producer": "example.org/adapter", "ingest_key": "ci-1234:parquet-read/snappy:cpu-time"}},
    {"role": "gpu", "result": {"producer": "example.org/adapter", "ingest_key": "ci-1234:parquet-read/snappy:gpu-time"}}
  ]
}
```

**How a compound result is created.** A compound is an ordinary result for its own quantity, produced by a short pipeline that runs after its inputs exist and reads only stored, immutable results:

1. **Resolve inputs by role** within one `run_key`, and record each as a `(producer, ingest_key)` reference in `provenance.references`.
2. **Check compatibility.** Inputs must share what the compound's series will claim: subject revision and tree, pinned components, environment, protocol apart from quantity-specific instrumentation such as `protocol.timer`, `protocol.synchronization`, and `protocol.probe`, and, across attempts, `round`. Instrumentation may differ per input, as it does between CPU and GPU time; it stays on the referenced inputs, and the compound's own protocol carries only the shared keys. Attempt integrity (§5.3) guarantees this for same-attempt inputs; the consuming profile (§5.5) does for cross-attempt ones.
3. **Pair observations** by ordinal or pair key. Pairing needs equal counts, which is why the profiles require interleaved rounds and equal repetitions.
4. **Apply the derivation rule per pair**, such as `max` of CPU and GPU time or the ratio of narwhals to native time. The results are the compound's observation batch, kept as structured observations with their ordinals, and the rule is declared next to them in `measurement.derivation` as an estimator at `input_level: observations`.
5. **Apply an ordinary estimator** to that batch, `median` say, as the producer estimate. The project may materialize other estimators from the same batch later.
6. **Assemble coordinates**: those the inputs share, minus those they differ in such as `parameters.role`; the compound's own quantity goes in its measurement. A same-attempt compound keeps the input `attempt_key`; a cross-attempt one gets a new attempt key in the same run.
7. **Ingest** as a normal result. The inputs are untouched.

Because the inputs keep their batches, the pipeline runs identically at measurement time in the runner or later in the comparator, and the compound can be added retroactively across a project's whole history. The comparator has two outputs: a stored compound, ingested under its own producer name, which gets a series with one point per revision and is the form a tracked question such as "does the overhead stay low across commits" needs; or a value inside one comparison document, with no series, which is the form for a one-off question. Same inputs and the same versioned declaration land in the same series whoever computed it; a different rule or estimator parameter is a different series beside the old one, never a rewrite.

A compound over paired inputs must carry the pairwise batch. `input_level: estimates` is permitted only when the inputs have no observations or do not pair, and it yields an estimate without a batch. A statistic that is not a per-pair rule, such as a ratio of two minimums, is not a compound batch at all; it is a comparison-time statistic over the two input series, or a separate estimate-level compound with its own series. `examples/narwhals-overhead-ratio.json` shows the tracked form.

The indexed contract remains scalar: `median([cpu_times, gpu_times])` emits one `cpu-time` and one `gpu-time` result rather than a tuple. Vectors, covariance, and other multidimensional evidence remain artifacts (§7).

## 5. Result contract

### 5.1 Fields and statuses

| Group | Fields |
|---|---|
| **Identity facts** | reported source, `coordinates`, `reported_coordinates_fingerprint`, subject `revision_key`; project and benchmark identity when not thin |
| **Attempt grouping** | `attempt_key` |
| **Outcome** | quantity, `kind`, `status`, optional reason, optional quantitative constraint |
| **Producer evidence** | optional observation batch and immutable typed summaries |
| **Method** | optional realized procedure JSON, including `round` within the run |
| **Provenance** | producer/version, ingest/native/run/batch keys, caller labels, dirty tri-state flags and working-tree ids, references to input or anchor results, mapping version, timestamps, artifacts, payload URI/checksum |
| **Quality** | immutable producer validation, including an observed correctness outcome, and warnings; store-side quarantine/exclusion is separate state |

Derived `series_point` rows live outside the result. Statuses are:

- `success`: a usable observation batch or at least one usable producer estimate;
- `partial`: the same evidence plus a reported partial failure and reason;
- `censored`: only a lower, upper, or interval constraint is known, such as `runtime > 60 s`;
- `error`: no usable estimate or constraint;
- `skipped`: the harness explicitly skipped this known workload variant.

Absence of a row means the variant was not reported. Telling a lost result from one that was never planned requires the run manifest, which belongs to the runner and scheduler design and is out of scope here. Detectors exclude partial, censored, error, skipped, and quarantined results by default; how they treat results not marked `clean` is their policy, informed by the dirty flag and tree id (§4.1).

### 5.2 Example ingest object

```json
{
  "schema_version": "benchx/measurement-result/0.1.0",
  "producer": {"name": "example.org/benchmark-adapter", "version": "4.0", "mapping_version": "native-to-benchx/v5"},
  "ingest_key": "ci-1234:parquet-read/snappy:wall-time",
  "attempt_key": "ci.example.org/runs/ci-1234/attempts/parquet-read-snappy-1",
  "project": "arrow",
  "source": {"uri": "https://github.com/apache/arrow", "type": "git"},
  "revision": {"key": "02addad..."},
  "benchmark": {
    "source": {"uri": "https://github.com/example/arrow-benchmarks", "type": "git"},
    "revision": {"key": "92ef3aa..."}
  },
  "coordinates": {
    "workload": {"name": "parquet-read", "parameters": {"compression": "snappy"}},
    "subject": {
      "name": "apache-arrow",
      "components": [{"role": "primary"}],
      "configuration": {"build_type": "release", "compiler": "clang-18"}
    },
    "protocol": {
      "name": "benchmark-time",
      "version": "v1",
      "timer": "perf_counter",
      "warmup": {"mode": "time", "seconds": 1},
      "calibration": {"mode": "adaptive", "minimum_sample_seconds": 0.01},
      "filesystem_cache": "drop-before-attempt"
    },
    "environment": {
      "schema_version": "machine/v1",
      "identity": {"runner": "bench-01", "cpu": "AMD EPYC 7R13", "cores": 8},
      "system": {
        "os": {"kernel": "6.8.0-31-generic"},
        "libc": {"version": "2.39"},
        "runtime": {"python": "3.12"}
      }
    }
  },
  "measurement": {
    "quantity": {"name": "wall-time", "unit": "s"},
    "status": "success",
    "observations": [0.0371, 0.0364, 0.0363, 0.0370, 0.0368],
    "summaries": [
      {
        "type": "estimate",
        "estimator": {"name": "mean", "method_version": "benchx/mean/v1", "input_level": "observations"},
        "value": 0.03672,
        "source": "producer"
      },
      {
        "type": "statistic",
        "name": "sample_standard_deviation",
        "value": 0.0003564,
        "method": "n-1",
        "source": "producer"
      },
      {
        "type": "confidence_interval",
        "statistic": "mean",
        "level": 0.95,
        "lower": 0.03628,
        "upper": 0.03716,
        "method": "student-t",
        "source": "producer"
      }
    ]
  },
  "procedure": {
    "inner_iterations": 100,
    "attempted_repetitions": 5,
    "completed_repetitions": 5,
    "warmups_performed": 1,
    "caches_cleared": ["filesystem"]
  },
  "provenance": {
    "run_key": "ci.example.org/runs/ci-1234",
    "started_at": "2026-07-18T09:12:44Z",
    "subject_dirty": "clean",
    "subject_tree": "4b825dc...",
    "benchmark_dirty": "dirty",
    "benchmark_tree": "9fceb02...",
    "artifacts": [
      {"kind": "patch", "media_type": "text/x-diff", "uri": "file:///tmp/bench/benchmark.patch", "sha256": "aaaa..."}
    ],
    "runner": {"name": "example-runner", "version": "2.1"},
    "source_payload_sha256": "bbbb..."
  },
  "quality": {"warnings": ["dirty-benchmark-tree"]}
}
```

A thin local message (§4.1) from a contributor's laptop omits `project` and `benchmark`, uses the `local/v1` environment schema, and carries the run-level facts the local profiles need: a `role` parameter, a pinned dependency, `procedure.round`, a caller label, and honest dirty flags. It validates against the same schema and is `schemas/measurement-result/0.1.0/examples/adhoc.json`:

```json
{
  "schema_version": "benchx/measurement-result/0.1.0",
  "producer": {"name": "example.org/benchx-cli", "version": "0.1.0", "mapping_version": "timeit-to-benchx/v1"},
  "ingest_key": "session-7f3a:truncate/role=variant:round-1:wall-time",
  "attempt_key": "urn:uuid:7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "source": {"uri": "https://github.com/pandas-dev/pandas", "type": "git"},
  "revision": {"key": "a1b2c3d..."},
  "coordinates": {
    "workload": {"name": "truncate", "parameters": {"role": "variant", "rows": 1000000}},
    "subject": {
      "name": "pandas",
      "components": [
        {"role": "primary"},
        {"role": "numpy", "source": "https://github.com/numpy/numpy", "revision": "v2.0.0"}
      ]
    },
    "protocol": {
      "name": "timeit",
      "version": "v1",
      "timer": "perf_counter",
      "warmup": {"mode": "repetitions", "n_warmup": 1},
      "calibration": {"mode": "adaptive", "minimum_sample_seconds": 0.2},
      "repetitions": {"mode": "fixed", "n_repeat": 5},
      "schedule": {"unit": "attempt", "rule": "alternating", "rounds": 5}
    },
    "environment": {"schema_version": "local/v1", "identity": {"hostname": "rok-laptop"}, "system": {"runtime": {"python": "3.12"}}}
  },
  "measurement": {
    "quantity": {"name": "wall-time", "unit": "s"},
    "status": "success",
    "observations": [0.000131, 0.000129, 0.000133, 0.000130, 0.000128]
  },
  "procedure": {
    "inner_iterations": 2000,
    "attempted_repetitions": 5,
    "completed_repetitions": 5,
    "warmups_performed": 1,
    "round": 1,
    "slot": 3
  },
  "provenance": {
    "run_key": "urn:uuid:3f1d2c4b-8a9e-4f60-b1c2-d3e4f5a6b7c8",
    "started_at": "2026-09-14T10:02:31Z",
    "subject_dirty": "dirty",
    "subject_tree": "e7a1c3d...",
    "benchmark_dirty": "unknown",
    "labels": {"env": "numpy-2.0"}
  }
}
```

There are no producer summaries: the server, or the local comparator, derives the minimum and median from the observations. Its sibling with `role = baseline` shares the run key and round, and the `variants` profile pairs them. Because the subject tree is dirty, any comparison built on it is local-only (§5.5).

After accepting the Arrow message above, the server may materialize points such as the following. They are not fields on the result:

```json
{
  "series_fingerprint": "cccc...",
  "result": {"producer": "example.org/benchmark-adapter", "ingest_key": "ci-1234:parquet-read/snappy:wall-time"},
  "estimator": {"name": "median", "method_version": "benchx/median/v1", "input_level": "observations"},
  "value": 0.0368,
  "source": "derived"
}
```

### 5.3 Semantics and integrity

**Evidence**

- `summaries` is an extensible producer-evidence list with types `estimate`, `statistic`, `confidence_interval`, `coverage_interval`, `source_bounds`, `standard_uncertainty`, and `expanded_uncertainty`. Each entry records the statistic addressed, source, method, and level or factor when applicable. Values use the quantity's canonical unit unless explicitly dimensionless.
- A producer `estimate` has a finite value, a complete estimator declaration, and `source = producer`; at most one per estimator per result.
- Observations are finite values in the quantity's unit after declared normalization. A numeric array is the common batch; structured observations carry per-observation ordinal, slot, group, pair, inclusion, or exclusion data.
- Observation standard deviation is a precision statistic, not automatically the uncertainty of a mean or median. Unknown bounds stay `source_bounds`; labels such as `stat`, `sys`, `range`, or `error` keep source semantics.
- For a deterministic quantity (§4.4), one observation is complete evidence and must not be treated as an undersampled distribution.
- A limit the run author imposed on the attempt, such as a timeout per workload variant, is recorded as `procedure.timeout_seconds` whether or not it fired, so a result shows the conditions it ran under. An attempt stopped by the limit has status `error` with reason `timeout`. It is not `censored`: the limit bounds the attempt's duration, not the quantity, so a lower bound on the quantity would claim more than is known unless the quantity is the attempt's duration itself.
- `success` and `partial` require a non-empty usable batch or at least one finite producer estimate. `censored` requires a constraint with kind (`lower_bound`, `upper_bound`, `interval`), finite bounds, inclusivity, and cause. `error` and `skipped` carry none of these. Iteration and repetition counts are positive, completed repetitions never exceed attempted ones, durations non-negative, and interval lower bounds never exceed upper bounds.

**Derived projections**

- A result contributes to a series when it has a producer estimate for that estimator or enough observations for the server to derive one. The value is stored in `series_point`; a producer estimate for the same estimator stays unchanged, and a material discrepancy is recorded as a point warning.
- Producers never send a comparison fingerprint, series identifier, series point, or projection. Reported coordinates and producer evidence are immutable; derived indexes change only by adding or rebuilding policy-versioned materializations, and schemas are retained side by side.
- Condition measurements are ordinary results and never enter comparison identity; analyses may annotate, filter, or stratify by them.

**Attempts and keys**

- A harness invocation reporting several quantities yields one result per quantity sharing `attempt_key`; corresponding observations share group/ordinal or pair keys.
- **Attempt integrity.** Results sharing an `attempt_key` must agree on project, designated source, subject revision, benchmark revision, dirty flags, working-tree ids, workload variant, subject descriptor, environment identity and system, and `run_key`. They may differ in quantity, resource selection, and quantity-specific instrumentation. Disagreement with a stored sibling is an *attempt conflict* (§5.4). Resource selection is what lets GPU 0 and GPU 1 results share one host environment.
- Two results are **code-identical** when their `subject_tree` ids match, and likewise for `benchmark_tree`. This is the comparison unit for local work: a dirty checkout against HEAD is two distinct trees, and repeated rounds of the same dirty checkout are one tree. Detection and history still use the revision axis; how a project charts results not marked `clean` is its policy, and the tree id is what lets it annotate them honestly.
- `run_key` comes from the run author, who may also attach `provenance.labels`, a string map such as `{"env": "numpy-2.0"}`, for selecting sides of a comparison. The executor creates a globally namespace-qualified `attempt_key`, such as a URI-like key or UUID, and producers preserve or deterministically map it. Keys and labels never enter identity. Identical retries of `(producer, ingest_key)` return the existing result; different payloads conflict.
- Pairing across attempts, such as interleaved baseline and contender runs (UC-03), is expressed by matching `procedure.round` on the attempts and matching pair keys on structured observations. `round` is assigned by the run author, increases monotonically within a run, and is kept by a retry, which gets a new attempt key but the same round so that pairing survives. It is never placed in the protocol, which would split the series. `procedure.slot` is the attempt's position in the run's realized order across all sides, so a comparator can verify the schedule it was given, whether alternating or random, and regress estimates on slot to detect drift. When a harness interleaves at the observation level, as Google Benchmark's random interleaving does, each observation carries its own `slot` and `pair` instead. The intended schedule is `protocol.schedule` (Appendix B); the slots are the realized fact.
- `provenance.started_at` is required on every result. It is the measurement start on the producer's clock and the only fact that orders attempts across runs; ingest time is never used for ordering.
- Ratios, confidence bounds, and faster/slower classifications produced by a comparison are a separate comparison document, not fields of a result; the comparator design specifies it.
- Ground-truth values never leave the runner. What is recorded is what the runner derived from them: an error norm or mismatch count as another quantity under the same attempt, and the observed check as `quality.validation.correctness` (`pass` or `fail`). The verdict that acts on it is decision policy. A full dependency manifest is a provenance artifact; only the components policy treats as identity are pinned in the subject descriptor.
- A result's designated source, workload variant, and quantity belong to one project, and its subject revision refers to its designated source.
- Large observation sets, covariance matrices, profiles, histograms, and similar outputs are external artifacts with media type, URI, and checksum. Migrations retain mapping version and source payload reference.

Physical partitioning and indexes are implementation choices; global idempotency must hold regardless.

### 5.4 Ingest contract

The ingest object (§5.2) is the message; transport is a deployment choice. The litmus test is **file drop**: writing result documents to a directory that is later swept into the store must be a valid delivery path.

- **Acknowledgment means validated and durable.** A positive response promises the result is stored and queryable; the producer may forget it.
- **Entities auto-create; meaning is protected.** First sight of a project, source, workload variant, quantity, or revision creates it, and series and points are materialized without changing the result. A quantity arriving with a different unit is rejected as a unit conflict, enforcing rule 12 at ingest rather than at declaration.
- **No ordering, no deadline.** Results may arrive late, duplicated, or out of order; an offline laptop or weekly batch is valid indefinitely.
- **Batches are transport optimizations.** A multi-result delivery is N independent documents with N outcomes; there is no atomic batch, and `attempt_key` survives any framing.
- **Machine-readable rejection taxonomy.** At minimum *malformed*, *idempotency conflict* (same `(producer, ingest_key)`, different payload), *unit conflict*, *identity violation* (coordinates and revision from different sources, a primary component whose source differs from the top-level source, or a payload carrying a series identifier or fingerprint), *attempt conflict* (§5.3), and *quarantined* (accepted but withheld pending review).

### 5.5 Comparison profiles

Results carry facts; a **profile** is a comparator-time check that a set of results sharing a `run_key` is fit for one kind of comparison. A profile is a built-in projection (§4.3): the identity policy's roles with the coordinate it varies as the axis, and the invariants below. Profiles are not declared by producers and add no schema fields. Each use case in `docs/use-cases/` names one; the comparator validates it before producing a comparison document and refuses to compare otherwise.

| Profile | Varies | Must agree | Invariants checked over the run |
|---|---|---|---|
| `single-run` ([UC-01](../use-cases/UC-01-short-slug.md)) | workload parameters | protocol | none beyond attempt integrity |
| `variants` ([UC-02](../use-cases/UC-02-variants.md)) | one or more workload parameters chosen by the caller | subject tree id, subject configuration, environment, protocol, every other workload parameter | equal attempt counts per side; sides alternate by `procedure.slot`; a separately recorded benchmark has one `benchmark_tree` across both sides and all rounds, invariant `one-benchmark-tree` |
| `revisions` ([UC-03](../use-cases/UC-03-compare.md)) | subject tree id | workload variant, subject configuration, environment, protocol | equal attempt counts per side; sides alternate by `procedure.slot`; each side has exactly one tree id, so a side whose dirty state is `unknown` and has none fails, and the two differ; a separately recorded benchmark has one `benchmark_tree` across both sides and all rounds, invariant `one-benchmark-tree` |
| `environments` ([UC-04](../use-cases/UC-04-cross-env.md)) | one pinned component, subject configuration, or `environment.system` field, named by `labels` | subject revision, workload variant, host environment, protocol | exactly two label values whose reported coordinates differ; equal attempt counts per label; sides alternate by `procedure.slot` |
| `cross-machine` (template example, pending a use case) | environment identity | subject tree id, workload variant, subject configuration | each side references an anchor result from the same run via `provenance.references` |

**Timing exceptions.** For `variants`, `revisions` and `environments`,
the agreement rules above and below apply only to fields marked `match` after
these overrides. Version the projections together with the [comparator guard
and warnings](comparator.md) (§§3 and 5). Keep the original values on each attempt.

| Coordinate | Default history | Three run profiles | Use at comparison time |
|---|---|---|---|
| `/coordinates/protocol/synchronization` | `match` | `ignore` | Mandatory `compatible-synchronization` guard |
| `/coordinates/protocol/meter` | `match` | `ignore` | Meter warning |
| `/coordinates/resource_selection` | `match` | `ignore` | Resource warning |

The axes stay the same. Ignored fields alone cannot satisfy `sides-differ`
([timing §9](benchmark-timing.md)).

**Sides are chosen at comparison time.** The coordinate a profile varies is an argument to the comparator, not a declaration by the producer. Workload parameters are always recorded, so any parameter or set of parameters can be the varying one: `stable` for a sort-algorithm study, `fast_path` for a fast-path deficit. Each distinct assignment of the chosen parameters is one side, and every other coordinate must agree. A comparison has exactly two sides (invariant `two-sides`), so the chosen parameters must take exactly two joint assignments in the run. A two-factor design is therefore compared one factor at a time: varying `role` makes each `size` its own unit, while varying `{role, size}` together gives four sides, which that invariant refuses. `role` is only the conventional name that UC-02's `--baseline`/`--variant` flags write; nothing in the schema privileges it. A comparison that was not planned when the run was made is therefore the same operation as one that was, provided the run contains the sides; what a run did not measure, the comparator cannot invent, and a planned run is what guarantees the interleaving invariant.

A comparison in which any side is not `clean` is **local-only** under the profiles that allow it (`single-run`, `variants`, `revisions`, `environments`): the comparator produces it, labels it so, names the sides that are not clean, and never promotes it into tracked history. The tree id is what makes each side internally consistent even though neither may have a commit. Under `revisions` this is the comparison of an uncommitted change against HEAD, or against another revision, that the one-off and Arrow local stories want (UC-03 §10). What `revisions` still requires is that every side can be identified: a side whose dirty state is `unknown` has no tree id (§4.1), so it cannot be told apart from the other side or checked for a change during the run, and it fails the invariant that each side has exactly one tree id, so its units get no verdict.

A benchmark is **recorded separately** from the subject when its suite lives outside the subject's checkout (`runner-schema.md` §3.3). Its `benchmark_tree` is then the suite file's own id and differs from the `subject_tree`; this includes a suite in another checkout of the same repository, which has the same source URI but its own file id. A benchmark inside the subject's checkout has `benchmark_tree` equal to `subject_tree` and the subject's own source and revision as `benchmark.source` and `benchmark.revision`; a result whose two trees are equal but whose `benchmark.source` differs from its `source` is malformed. Under `revisions` and `variants` a separately recorded benchmark must be one file on both sides and in every round (invariant `one-benchmark-tree`): the suite is part of the code identity, which UC-03 requires the sides to agree on and UC-02 holds controlled (UC-02 §5), and an edit or commit of the suite during the run is otherwise invisible, because the identity policy maps exact benchmark revisions to declared versions (§4.1) and `benchmark_dirty` only compares the file with its own HEAD. Benchmarks inside the subject's checkout differ between the sides exactly as the subject trees do under `revisions` and are not checked, except through the version that a harness adapter records for each benchmark function in `protocol` (a hash of its source, or one the function declares: `protocol.asv.benchmark_version`, `protocol.pyperf.benchmark_version`), which the sides must agree on like the rest of protocol; under `variants` an edit of one changes the subject tree, which the sides must share (`sides-agree`). A result without a `benchmark_tree`, such as a thin result, is outside the rule.

Thin results (§4.1) may claim `single-run`, `variants`, and `revisions` within their own run; the other profiles require a full environment identity.

A revision may hold several attempts with identical coordinates, since every attempt is its own point, so viewers and comparators must expect more than one result per coordinates and revision. A comparison document therefore lists the `(producer, ingest_key)` of every result it consumed. That is also what lets a saved baseline be reused by reference instead of re-measured (Arrow local story).

A trend over ad hoc attempts, ordered by run and `round` and then by `started_at`, is likewise a projection over the stored facts, mixing code unless it matches the subject tree (§4.3); no timestamp or counter in a result implies code identity.

## 6. Migration contract

Each import records whether observations are structured, flat, or absent; whether several quantities share a native attempt; whether benchmark and subject revisions can be distinguished; whether reported coordinates are complete for the identity policy or *thin*; and whether summaries are typed, source-defined, or absent.

*Thin* means the source lacks coordinates the target policy requires. The importer records the missing attributes in provenance rather than inventing defaults, and thin imports are not matched across sources without an approved mapping. An importer preserves a native attempt identifier when its grouping semantics are known and otherwise generates a distinct attempt key per result.

Importers must be idempotent, retain source payload and mapping version, report identity collisions before writing, preserve failures/skips/limits, reject unit conflicts, and use the same mapping rules as live adapters. They must not parse parameters from names without project rules or copy source-local fingerprints.

### 6.1 Tool mapping summary

| Source | Core mapping | Important caveat |
|---|---|---|
| **ASV** | hardware → environment; OS → environment system; environment/dependencies/build → subject descriptor, protocol, or environment system by semantics; benchmark + parameters → workload variant; result → **median estimate**; samples → observations; CI99 → median confidence interval | `null` is failed and `NaN` is skipped. Preserve exact benchmark version as benchmark identity; map its declared semantic version conservatively into protocol. |
| **Conbench** | native case → workload variant; hardware → environment; source → designated source/revision; context fields split among subject, protocol, and environment system; data → observations; times → procedure | Derive quantity and estimator; do not copy `history_fingerprint`. Use the source deployment's configured summary policy. |
| **Bencher** | Project/Testbed/Benchmark/Measure → project/environment/workload variant/quantity; Metric → source-defined estimate; Report → provenance | Bounds are adapter-defined. Keep opaque bounds as `source_bounds`; threshold direction is decision policy. |
| **Codespeed** | Project/source/revision → project and designated axis; Executable → subject descriptor; Benchmark → workload variant + quantity; Environment → environment identity/system; Result aggregates → summaries | `Benchmark.data_type` selects mean or median. Snapshot mutable unit definitions. |
| **LNT** | suite → project; Machine fields split among subject, environment identity, protocol, and environment system; Test → workload variant; metric → quantity; list/scalar → observations/estimate; Run → provenance | Preserve native order, status/hash, and source metadata. Opaque machine identity is thin. |
| **Nyrkiö** | test path → workload variant; metric name/unit → quantity; value → source-defined estimate; source attributes → revision | Preserve per-metric direction as source decision metadata; conflicts require review. |
| **github-action-benchmark** | suite/project; name → workload variant; tool/unit → quantity; value → source-defined estimate; commit/date → revision/provenance | Interpret `range` by adapter version; otherwise retain it as an opaque summary. History may be truncated. |
| **OpenTelemetry Benchmarks** | scenario ID/workload → workload variant/protocol; tracked package version → revision; `name`/`unit`/`value` → quantity/estimate; `extra` → environment identity/system/provenance | Its current output is github-action-benchmark's `{name, unit, value, extra}` format. Estimator and direction come from the scenario document; observations and uncertainty are absent. |
| **rustc-perf** | artifact → revision; pstat dimensions → workload variant/protocol/quantity; collection → run/attempt/observation grouping | Group compatible collection rows into observations. Environment is thin unless collector metadata can be joined. |
| **CodSpeed** | aggregate-only source estimate | No reviewed public export schema supports a migration contract. |

### 6.2 Live harness adapters

- **Google Benchmark:** iteration rows become observations; aggregate rows remain producer summaries; secondary metrics become sibling results sharing `attempt_key`; split mixed context into protocol, environment identity, environment system, procedure, and provenance.
- **pytest-benchmark:** round data becomes observations; requested warmup/timing strategy goes in protocol, realized rounds, iterations, and warmups in procedure.
- **JMH:** preserve fork grouping; map `scoreConfidence` as a 99.9% confidence interval; mode and secondary metrics define quantity/estimator semantics.
- **cargo-criterion:** pair `iteration_count` with `measured_values`; retain typical/mean/median/MAD/slope estimates and bounds.
- **BenchmarkDotNet:** detailed measurements become observations; retain parameters, job, host, statistics, confidence interval, and percentiles with source semantics.

### 6.3 OpenTelemetry interoperability

OpenTelemetry defines no general benchmark-result convention; its benchmark repository reports through github-action-benchmark, and OTLP Metrics is a generic time-series transport. Compatibility is therefore an adapter concern.

For OTLP export, map environment to `Resource`, producer name/version to `Scope`, quantity/unit to a `Metric`, the exported `series_point` estimate to a `Gauge` point, and project/source/workload variant/protocol/resource selection/revision/estimator to point attributes. Export only usable scalar estimates: OTLP has no lossless representation for observations, source bounds, intervals, errors/skips, or idempotency keys, so the result store remains the system of record. Because OTLP treats attributes as stream identity, do not export ignored `environment.system` fields as metric attributes when one continuous downstream series is required; put them on a linked log/span instead. When ingesting OpenTelemetry CI/CD metadata, map `vcs.repository.url.full` to source URI, `vcs.ref.head.revision` to revision key, `cicd.pipeline.run.id` to run key, and `cicd.worker.id` to environment identity, preserving the original attributes and schema URL in provenance.

## 7. Scope and simplifications

The following do not justify core tables for current use cases:

- **Measurement procedure, measuring system, and model:** covered by protocol, environment system, condition measurements, procedure, and provenance.
- **Runs/events:** `run_key` and `attempt_key` group results without a transactional parent.
- **Observation rows, intervals, uncertainty components and budgets, covariance, and multidimensional data:** inline typed JSON for the common case; artifacts for the large or specialist case.
- **Unit and estimator tables:** the quantity stores its unit; project configuration lists the estimators it materializes.
- **Revision graph and alias tables:** source integrations or an optional revision catalog provide topology; audited display mappings provide aliases.

A structure becomes first-class only when it participates in comparison identity, referential integrity, or frequent indexed queries. This keeps the core at nine tables. The store also excludes alert policy, CI orchestration, source-code hashes as workload-variant identity, source-local fingerprints, large blobs, and branch/fork metadata as revision properties.

## 8. Reviewed sources

### Measurement science and experimental physics

- [JCGM 200:2012, *International Vocabulary of Metrology (VIM)*](https://www.bipm.org/documents/20126/2071204/JCGM_200_2012.pdf)
- [JCGM 100:2008, *Guide to the Expression of Uncertainty in Measurement (GUM)*](https://www.bipm.org/documents/20126/2071204/JCGM_100_2008_E.pdf)
- [JCGM 106:2012, *The Role of Measurement Uncertainty in Conformity Assessment*](https://www.bipm.org/documents/20126/2071204/JCGM_106_2012_E.pdf)
- [BIPM, *SI Brochure*, 9th edition](https://www.bipm.org/documents/20126/41483022/SI-Brochure-9.pdf)
- [HEPData data format, pinned `e54de2d`](https://github.com/HEPData/hepdata-submission/blob/e54de2d5b349f92ca4eadc5722ea99c7273d24ee/docs/data_yaml.rst)
- OpenTelemetry: [performance benchmark guidance](https://github.com/open-telemetry/opentelemetry-specification/blob/3a145b2f860d5ad94a393bc0879b309d5b8153be/specification/performance-benchmark.md), [Metrics data model](https://github.com/open-telemetry/opentelemetry-specification/blob/3a145b2f860d5ad94a393bc0879b309d5b8153be/specification/metrics/data-model.md), and [CI/CD semantic conventions](https://github.com/open-telemetry/semantic-conventions/blob/baadd5669ac53133501de100c020b4fd06533f12/docs/resource/cicd.md)

### Benchmark systems and harnesses

- [ASV result format (`7032df7`)](https://github.com/airspeed-velocity/asv/blob/7032df701a969fa61f4c819ce9f71fb2e66f5a62/docs/source/dev.rst) and [statistics (`01d4a25`)](https://github.com/airspeed-velocity/asv_runner/blob/01d4a2556932ca63e8d7df6536551c6107397e66/asv_runner/statistics.py)
- [Conbench (`3af4a55`)](https://github.com/conbench/conbench/blob/3af4a55206ad3918762cc8dd7d3012eadbe96a54/conbench/entities/benchmark_result.py), [Bencher (`d2895af`)](https://github.com/bencherdev/bencher/tree/d2895af8c867c83b8fe766a6b84d8ccd4df5c315/services/console/src/content), and [Codespeed (`263860b`)](https://github.com/tobami/codespeed/blob/263860bc298fd970c8466b3161de386582e4f801/codespeed/models.py)
- [LNT (`0e08c62`)](https://github.com/llvm/llvm-lnt/tree/0e08c627cc4804279b9439dd8ba32959cf3872f8/docs), [Nyrkiö (`5b63790`)](https://github.com/nyrkio/nyrkio/blob/5b6379026e3cb28807dd8402f4d82ce2996700db/backend/api/model.py), [github-action-benchmark (`86d8bcf`)](https://github.com/benchmark-action/github-action-benchmark/tree/86d8bcf4dc945c81ee3547d15499abafc89a57b5/src), and [rustc-perf (`3bbef83`)](https://github.com/rust-lang/rustc-perf/tree/3bbef83aea7206205fe38d7612b0a0cd6cd75ba2/database)
- [CodSpeed CPU Simulation](https://codspeed.io/docs/instruments/cpu)
- OpenTelemetry Benchmarks: [S001 scenario](https://github.com/open-telemetry/opentelemetry-benchmarks/blob/3c826853b4964593b2cdb3ffdbb84a124ca8e706/scenarios/S001-counter-increment-api-only.md) and [harness reporting format](https://github.com/open-telemetry/opentelemetry-benchmarks/blob/3c826853b4964593b2cdb3ffdbb84a124ca8e706/harnesses/README.md)
- Harnesses: [Google Benchmark (`8b66b54`)](https://github.com/google/benchmark/blob/8b66b54f7e1bf6b25390dca1dea3f18a40e607f9/docs/user_guide.md), [pytest-benchmark (`47d66c8`)](https://github.com/ionelmc/pytest-benchmark/tree/47d66c88b84b5b11cc78e465cfc655d0a02de740), [JMH (`a194eea`)](https://github.com/openjdk/jmh/blob/a194eead0136bb66e5e59e4fdb2e18543e730929/jmh-core/src/main/java/org/openjdk/jmh/results/format/JSONResultFormat.java), [Criterion (`3dbc6c6`)](https://github.com/bheisler/criterion.rs/blob/3dbc6c618acb48885066422d81d50729aa17b2b7/book/src/cargo_criterion/external_tools.md), and [BenchmarkDotNet (`2365829`)](https://github.com/dotnet/BenchmarkDotNet/blob/2365829b82d95843e561f9ef666f4e9e86761d38/docs/articles/samples/IntroExportJson.md)

The pinned primary-source links above are the review record included with this draft.

## 9. Open questions from the placement revision

1. **Scoped roles.** A projection gives a fact one role for every result it covers, so an allocator suite that must match the glibc version and a Parquet suite that should not cannot share one identity policy without matching it for both. Roles scoped by workload or quantity would solve this at the cost of precedence rules.
2. **Conditions on measurements.** A projection cannot yet keep only results whose sibling measurement satisfies a bound, such as attempts with no throttle events. Conditioning on a state the workload itself drives, such as temperature, would bias the series.
3. **Envelope weight.** Each condition measurement is a full result repeating the attempt's coordinates. Should one message be able to carry several sibling measurements?
4. **Addressing pinned components.** JSON Pointers address array members by index; a release-line rule for one pinned component needs to address `subject.components` by `role`.
5. **The system boundary.** For self-modifying systems, such as a warmed JIT or an on-disk kernel cache, whether a value is a coordinate or a measurement depends on whether "the system" is the code or the running process.
6. **Re-fingerprinting on policy edits.** `identity_schema` enters every comparison fingerprint, so any edit to the identity policy gives all of its series new fingerprints, including those whose identity object did not change, and annotations and detector state stay with the old ones. Hashing the identity object and axis instead, and recording the projection version on each series point, would re-fingerprint only the series an edit affects, at the cost of marking where a series' definition changed. Deferred: edits should be batched until then.
7. **Sources of facts.** Whether a fact was declared, detected, or reported by a collector (`benchmark-environments.md` §9 question 1) is not recorded; one option is a provenance map from JSON Pointer to source.

## Appendix A: Example quantities (non-normative)

Illustrations of the open vocabulary (§4.4), with canonical UCUM units. None of these names is required; projects declare what they measure.

| Name | Unit | Meaning | Notes |
|---|---|---|---|
| `wall-time` | `s` | elapsed real time | universal |
| `cpu-time` | `s` | process CPU time | Google Benchmark default; hyperfine user/sys |
| `gpu-time` | `s` | device-side time, synchronized | cupyx, torch benchmarks |
| `latency` | `s` | per-request time; percentiles via estimators | vLLM, MLPerf server scenarios |
| `time-to-first-token` | `s` | streaming first-response time | LLM inference |
| `peak-rss` | `By` | peak process resident set size | ASV `peakmem_`, pyperf, rustc-perf `max-rss` |
| `allocated-bytes` | `By` | bytes allocated per operation | JMH GC profiler, BenchmarkDotNet, Go `B/op` |
| `allocations` | `1` | allocation count per operation | Go `allocs/op` |
| `object-size` | `By` | size of a produced object | ASV `mem_` |
| `gpu-peak-memory` | `By` | peak device memory | torch `max_memory_allocated` |
| `instructions` | `1` | retired instructions; deterministic when simulated | rustc-perf default metric |
| `cycles` | `1` | CPU cycles | noisier than instructions |
| `estimated-cycles` | `1` | simulator-weighted cycles (synthetic) | CodSpeed, Cachegrind models |
| `cache-misses` | `1` | cache misses, level named if specific | perf, JMH perfnorm |
| `branch-misses` | `1` | branch mispredictions | perf, BenchmarkDotNet |
| `page-faults` | `1` | page faults | perf, rustc-perf |
| `throughput-bytes` | `By/s` | bytes processed per second | Google Benchmark, criterion |
| `throughput-items` | `1/s` | items/operations per second | ops/s, tokens/s, IOPS |
| `energy` | `J` | energy consumed | RAPL, Scaphandre |
| `power` | `W` | average power draw | SPECpower, mobile benchmarks |
| `cpu-frequency` | `MHz` | observed frequency; often a condition measurement instead | pyperf metadata |
| `cpu-temperature` | `Cel` | sensor temperature; often a condition measurement instead | pyperf metadata |
| `load-average` | `1` | 1-minute load average; a condition measurement | `/proc/loadavg`, pyperf |
| `throttle-events` | `1` | thermal or power throttle events across the attempt; a condition measurement | throttle counters, NVML |
| `binary-size` | `By` | linked artifact size; deterministic | rustc-perf `size:*`, LNT, Chromium |
| `build-time` | `s` | time to build the artifact | LNT, Bencher tutorials |
| `compression-ratio` | `1` | output/input size ratio | zstd, lzbench |
| `score` | `1` | quality metric paired with performance | LNT `score`, MLPerf accuracy |

## Appendix B: Recommended protocol, system, and procedure keys (non-normative)

Protocol, `environment.system`, and procedure are open objects (§4.2). These keys are recommended spellings for common acquisition settings so that adapters agree. Intended settings go under `protocol`; realized facts go under `procedure`; facts about the system go under `environment.system`; settings that change the artifact under test go under `subject.configuration`.

| Key | Placement | Meaning | Example values |
|---|---|---|---|
| `protocol.name`, `protocol.version` | protocol | Declared measurement protocol identity | `benchmark-time` / `v1` |
| `protocol.timer` | protocol | Clock or event source for a time quantity | `perf_counter`, `process_time`, `cuda-events`, `cuda-synchronize`, `rdtsc` |
| `protocol.synchronization` | protocol | Frequency of harness-added waits. See [timing §8.3](benchmark-timing.md) for legacy scope labels. | `none`, `per-call`, `per-batch` |
| `protocol.meter` | protocol | Stable name of the resolved meter ([timing §6.1](benchmark-timing.md)). Omit for `none`. | `bx:jax`, `bx:torch-cuda` |
| `protocol.warmup` | protocol | Warmup policy | `{"mode": "none"}`, `{"mode": "repetitions", "n_warmup": 3}`, `{"mode": "time", "seconds": 1}` |
| `protocol.calibration` | protocol | How inner iterations are chosen; an adaptive target may be a compound of several quantities | `{"mode": "adaptive", "minimum_sample_seconds": 0.01}`, `{"mode": "adaptive", "minimum_sample_seconds": 0.01, "target": "max(cpu-time, gpu-time)"}`, `{"mode": "fixed", "inner_iterations": 100}` |
| `protocol.repetitions` | protocol | How many observations are requested. A harness that repeats at more than one level, as pyperf does with worker processes each producing several values, states the levels outermost first | `{"mode": "fixed", "n_repeat": 10}`, `{"mode": "adaptive", "max_seconds": 5}`, `{"mode": "fixed", "levels": [{"unit": "process", "n": 20}, {"unit": "value", "n": 3}]}` |
| `protocol.filesystem_cache` | protocol | Requested cache action | `unchanged`, `drop-before-attempt`, `drop-before-repetition` |
| `protocol.gc` | protocol | Garbage-collector policy during timing | `enabled`, `disabled`, `collect-before-repetition` |
| `protocol.probe` | protocol | Instrumentation for a non-time quantity, including a condition measurement and how it was sampled | `{"name": "OSSMemoryProbe", "counter": "rss", "sampling_ms": 10}`, `{"name": "hwmon", "sensor": "coretemp/package", "sampling": {"mode": "interval", "seconds": 1}}` |
| `protocol.threads` | protocol | A harness's own threading mode, when it is not settable per variant. Thread caps set through environment variables are **workload-variant parameters** instead (§4.2), so that one thread and ten can be compared within a suite | `{"mode": "harness-managed"}` |
| `protocol.affinity` | protocol | Requested CPU or NUMA pinning | `{"cpus": "0-7", "numa_node": 0}` |
| `protocol.schedule` | protocol | Intended interleaving: the unit alternated between sides, the ordering rule, and the number of rounds | `{"unit": "attempt", "rule": "alternating", "rounds": 5}`, `{"unit": "observation", "rule": "random", "rounds": 12}`, `{"unit": "pair", "rule": "random"}`, `{"unit": "attempt", "rule": "concurrent"}` |
| `configuration.execution_mode` | subject descriptor | JIT versus ahead-of-time execution of the subject | `jit`, `aot` |
| `os.family`, `os.release`, `os.kernel` | system | Operating system and kernel | `linux`, `ubuntu-24.04`, `6.8.0-31-generic` |
| `libc.name`, `libc.version` | system | C library | `glibc`, `2.39` |
| `cpu.microcode`, `cpu.governor`, `cpu.boost`, `cpu.smt` | system | CPU firmware and settings as read before the attempt | `0xa20120e`, `performance`, `false`, `true` |
| `gpu.driver`, `gpu.uuids`, `gpu.clocks_locked_mhz` | system | Accelerator driver, device ids, and a clock lock if set | `550.90.07`, `["GPU-3f2a..."]`, `1500` |
| `container.image_digest` | system | Image the attempt ran in | `sha256:4f1c...` |
| `runtime.python`, `runtime.implementation`, `runtime.compiler`, `runtime.cflags` | system | Language runtime of the measured process | `3.12.4`, `cpython`, `GCC 13.2.0`, `-O3` |
| `process.environment`, `process.cgroup` | system | Allowlisted environment variables and cgroup limits of the measured process | `{"OMP_NUM_THREADS": "1"}`, `{"cpu_max": "max"}` |
| `<collector>.*` | system | Facts a context collector reported, under its name (`harness-adapter.md` §5.1) | `{"numpy-build": {"blas": "openblas-0.3.27"}}` |
| `inner_iterations` | procedure | Inner iterations actually used per observation | `100` |
| `attempted_repetitions`, `completed_repetitions` | procedure | Observations requested and obtained | `5`, `5` |
| `repetition_levels` | procedure | Per level, outermost first, repetitions requested and obtained, as totals over the attempt. For harnesses that repeat at several levels | `[{"unit": "process", "attempted": 20, "completed": 18}, {"unit": "value", "attempted": 60, "completed": 54}]` |
| `warmups_performed` | procedure | Warmup repetitions actually run | `1` |
| `caches_cleared` | procedure | Caches actually dropped, in order | `["filesystem"]`, `["filesystem", "cuda-jit"]` |
| `slot` | procedure | Position of this attempt in the run's realized order across all sides, zero-based | `0`, `3` |
| `round` | procedure | Position of this attempt in an interleaved run, monotone per run and kept by a retry; the same round number joins one baseline and one variant attempt | `0`, `1` |
| `duration_seconds` | procedure | Wall time spent on the attempt including warmup | `2.31` |
| `timeout_seconds` | procedure | Limit the attempt ran under, as ordered; an attempt stopped by it is `error` with reason `timeout` | `1800` |

`attempted_repetitions` and `completed_repetitions` are the totals at the innermost level. A harness that repeats at several levels also reports `procedure.repetition_levels`, outermost first, each `{unit, attempted, completed}` as totals over the attempt: twenty processes of three values attempted 20 processes and 60 values, and if two processes died the report is `process` 20 attempted and 18 completed, `value` 60 and 54. This keeps a lost process distinguishable from dropped values. Completed never exceeds attempted at any level.

A `pedantic` harness mode is `calibration.mode: fixed` plus `repetitions.mode: fixed`; an `adaptive` mode is `calibration.mode: adaptive` with the minimum sample duration it enforces. Changing any `protocol` value creates a new series under the default identity policy; changing a `procedure` value never does.
