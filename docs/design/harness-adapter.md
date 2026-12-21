# Harness Adapter Design

**Status:** Draft for review

**Companion to:** `system-decomposition.md` §3.2, `runner.md` §7, `benchmark-result-schema.md` (the schema; where this document and the schema differ, the schema wins), `benchmark-environments.md` (what environment facts are recorded and where they land)

**Author:** Rok Mihevc

## 1. Role

Each adapter translates one harness's output into schema results. Only the adapter interprets that harness's native formats, statistics, and quirks. Downstream components see only schema objects. Adapters have two halves ([runner](runner.md) §7).

- **Driving** maps work-order scope and precision to a harness invocation, executes it, and captures output and exit status.
- **Translating** combines native output and context into schema §5.2 ingest objects, one per attempt and quantity.

CI, workbenches, and importers can translate files independently of a runner. Local and fleet results thus share one representation.

## 2. Principles

1. **Report only evidence.** Use harness output and context. Never fill gaps with defaults. Omit missing facts, mark them `unknown`, or emit a thin result (schema §4.1).
2. **Separate quantities.** Wall time, CPU time, and throughput yield three results with one `attempt_key` (schema §3 rule 3).
3. **Keep repetitions.** Preserve reported observations alongside any typed producer summaries (schema §3 rule 6).
4. **Map each field once** by meaning (schema §4.2). Send workload facts to parameters, requests to protocol, realized settings to procedure, system facts to `environment.system`, samples of conditions to sibling results, and bookkeeping to provenance.
5. **Account for every case.** Emit a result with status and reason for each failure, timeout, or skip. Absence means no attempt.
6. **Translate deterministically.** Identical output and context reproduce the same bytes and `(producer, ingest_key)`.
7. **Version every mapping change** in `producer.mapping_version`.

## 3. Context document

The runner, workbench, or importer supplies a **context document** for the translator. It contains exactly the fields the harness cannot report.

| Context field | Schema destination | Who fills it |
|---|---|---|
| `producer` | `producer` | the adapter itself; name and version are its own, `mapping_version` is its rule set |
| `project` | `project` | runner or work order; absent for thin local results |
| `source`, `revision`, `subject_dirty`, `subject_tree` | top level and `provenance` | runner, from the checkout it measured |
| `benchmark` and its dirty flag and tree | `benchmark`, `provenance` | runner; absent for thin local results |
| `subject` descriptor | `coordinates.subject` | work order: components, roles, pinned revisions, build configuration |
| `environment` | `coordinates.environment` | the environment description (`benchmark-environments.md` §3): identity schema and identity fields |
| `resource_selection` | `coordinates.resource_selection` | runner, when it selected a device or core set |
| `protocol` | `coordinates.protocol` | work order's precision settings and the environment description, spelled per schema Appendix B, including every setting the harness output does not echo back: timing mode, warmup, calibration mode, confidence level, instrument and its value-altering switches |
| `scenario` | `workload.parameters.scenario`, `benchmark` | optional reference to a versioned scenario document that fixes the workload and names the estimator and direction, as the OpenTelemetry benchmarks do; the estimator declared there is carried with `method_version` naming the scenario revision |
| `host runtime` | `coordinates.environment.system.runtime` | runner: Python version, JVM, compiler where the harness does not report it |
| `system` | `coordinates.environment.system` | zero-configuration snapshot (`benchmark-environments.md` §3.1): kernel, driver, governor; detected facts from context collectors (§5.1) |
| condition measurements | sibling results sharing `attempt_key` | zero-configuration snapshot: load, temperature |
| declared facts | where `benchmark-environments.md` §3.4 places them | the work order, project configuration, or the setup file (§5.1) |
| `run_key`, `attempt_key`, `labels`, `round` | `provenance`, `procedure.round` | run author and executor |
| `started_at` | `provenance.started_at` | runner; the harness's own timestamp is a fallback |
| `parameter_rules` | governs §4.3 | project configuration, optional |

Merge by typed field. Keep parameters such as `name` and `source` inside `workload.parameters` to avoid collisions.

- When both report an identity field, use context and keep the harness value in `provenance.info` for audit, even if they agree. Never autodetect machine identity. Neither Google Benchmark `host_name` nor pyperf `hostname` establishes environment identity.
- For other overlaps, retain both readings and sources (e.g. pyperf `cpu_config` alongside snapshot governor and turbo settings, [environments](benchmark-environments.md) §3.4). In-process readings can be more accurate.

For a valid thin local `timeit` result, source, revision, dirty and tree state, a hostname environment, a run key, and an attempt key suffice.

## 4. Translating half

### 4.1 Input and output

Name every required input, including sidecars such as ASV's `benchmarks.json` and cargo-criterion's report directory beside its message stream. Capture sidecars as checksummed artifacts for replay.

Before release, validate each ingest object against `schemas/measurement-result/0.1.0/schema.json`. Name its file after its `ingest_key`, replacing `/` and `:` so files sort by key and support file-drop delivery (schema §5.4). On mapping failure, emit a valid `error` result with `adapter.mapping-failed` and the native fragment in `provenance.info`. Never drop cases or release invalid documents.

### 4.2 Quantities and units

Map each native measure to one quantity. Use separate names for distinct meanings. Convert values to canonical UCUM units (schema §4.4, Appendix A) and record the original unit in `provenance.original_unit`. See §6.1 for Google Benchmark time and throughput mappings. For unmapped measures use a project-declared quantity or retain the value only in `provenance.info`.

### 4.3 Workload variants and parameters

Use native case names and structured parameters (e.g. pytest-benchmark and JMH `params`). Preserve native serialization, including ASV `repr()` strings. Never evaluate or reserialize them. Use combination order from the file because the current suite may differ.

- Split encoded names like `BM_Sort/1024/2` only under project `parameter_rules`. Otherwise keep the full name (schema §6).
- Apply the same rules to counters. Workload facts such as null fraction become parameters, run details such as `repetition_index` enter procedure, and remaining counters enter environment system.
- Put datasets named by harness or order in `workload.dataset`. Keep parameters, quantities, packages, and units out of names to avoid serialization-dependent identities. Move recognized control suffixes such as `-bencher-ignore` to `provenance.labels`.

### 4.4 Observations and summaries

**Repetitions.** Keep one finite observation per repetition after harness normalization and conversion to canonical units. Preserve metadata as structured observations with `ordinal` and any group or pair key. Never insert `null` for missing values. If only some repetitions yield values, keep the smaller batch, set `partial`, and record `procedure.completed_repetitions` below `attempted_repetitions`.

**Iterations.** Record reported inner counts separately from repetition counts. Loop overhead differs between 10 and 1,000 iterations. Omit unknown counts instead of assuming one. For varying counts (cargo-criterion `[d, 2d, …, Nd]`, BenchmarkDotNet `Operations`), divide each total by its count, store the count on that observation, and omit `procedure.inner_iterations`.

**Calibration and warmup.** Put requested modes and adaptive target durations (pyperf `--min-time`, Google Benchmark `min_time`) in `protocol.calibration` and `protocol.warmup` (schema Appendix B). Targets of 100 ms and 1 s split series even at similar realized counts. Record actual inner iterations, calibration passes, and warmup counts in `procedure`. Discard warmup and calibration values unless the project declares a quantity for them.

**Summaries.** Use `source: "producer"` for harness aggregates. Leave additional statistics to the server.

- Declare headline `estimate` values (including means and medians) by estimator name and method version. pytest-benchmark `ops` is reciprocal mean, JMH `score` depends on `mode`, and cargo `bench:` is median with half-range deviation. Use `source-defined` with the original label when uncertain.
- Encode standard deviation, MAD, and other absolute deviations as numeric `statistic` values in quantity units. Record relative deviations (`±1.12%`), percentages, and ratios (Google Benchmark `cv` and `RMS`) as dimensionless `statistic` values without time conversion. Label relative deviations explicitly. Never encode dispersion as a string.
- Store reported confidence intervals with their level in `confidence_interval`. Use labeled `source_bounds` for opaque bounds such as `stat`/`sys`. Record rounding precision in `method` (ASV uses five significant digits) to explain recomputation differences.

**Processing.** Use raw rows as the observation batch when available. Never subtract overhead or remove outliers in translation. Keep processed batches only when `protocol` declares the processing. For `Result`, BenchmarkDotNet subtracts median overhead from `Workload/Actual` and removes outliers. Keep overhead as a sibling `overhead-time` result or provenance.

Keep synthetic measurements in the underlying quantity, with conversion constants in `provenance.info`. For example, CodSpeed cycles divided by an assumed frequency cannot represent wall time or rate. Status metrics such as LNT `execution_status` and `compile_status` set sibling status and reason without creating quantities. String metrics such as binary hashes are provenance.

### 4.5 Statuses

| Native condition | Status | Reason |
|---|---|---|
| all repetitions completed | `success` | |
| some repetitions failed, usable evidence remains | `partial` | harness reason or `harness.partial` |
| harness reported a bound only, such as a timeout | `censored` | `timeout`, with the constraint |
| harness error, crash, or non-zero exit for the case | `error` | harness reason or `harness.error` |
| harness skipped the case explicitly | `skipped` | harness reason or `harness.skipped` |
| case in the work order, absent from output | `error` | `harness.no-output`, emitted by the driving half |
| harness marks the case as not applicable, such as ASV's `NaN` for an invalid parameter combination | `skipped` | harness reason or `harness.not-applicable` |

Account for every native row and ordered case once per quantity. Preserve coarse failures at source granularity. For a benchmark-level rustc-perf failure, emit one `error` with the workload name and no parameters. Never infer failed variants. Ignore sentinel revisions such as pytest-benchmark `"unversioned"` and `"unknown"`. Use the context revision or mark the result thin.

### 4.6 Keys

- `producer.name` is the adapter's stable namespaced identity (e.g. `benchx/gbench-adapter`), `producer.version` its software, and `mapping_version` its rules.
- `ingest_key` uses `<run_key>:<workload>/<parameters>:<quantity>` plus a discriminator for repeated attempts. Keep it unique per producer and stable on replay. Percent-escape each component to protect `/` and `:` in names such as Nyrkiö paths and pytest node ids.
- Take `attempt_key` from context. Drivers mint one per invocation. For native files, preserve an existing attempt identifier if its semantics are known. Otherwise mint a separate key per case (schema §6).
- Copy `run_key`, `labels`, and `round` unchanged across one native output.
- Catalog entries must define grouping. One attempt covers one execution of one variant. Wider groups (all parameters or a suite file) use `batch_key` for provenance only, never pairing.
- Treat pyperf workers, JMH forks, and BenchmarkDotNet launches as observation `group` values within one attempt. They average process effects such as address layout and hash seeds. Splitting would promote single samples and invite false pairing by start order. Put requested process count in `protocol`, completed count in `procedure`, and mark shortfalls `partial`. Changing this requires a new mapping version for all results. Individual runs cannot opt in.
- Use measurement start from harness or context for `started_at`. If only ordering time exists (e.g. Codespeed revision date), use it and name the fallback in `provenance.info.started_at_source`. Never use translation time.

### 4.7 Compound outputs

A harness that reports a derived quantity per repetition, such as cupyx returning CPU and GPU time together, yields two ordinary results. An adapter emits a compound result (schema §4.5) only when the harness itself computed it per repetition; it does not derive compounds, which is server or comparator work.

## 5. Driving half

For each harness binary or entry point, follow these steps.

1. **Scope.** Map case filters to native syntax (`--benchmark_filter=<regex>` or pytest `-k`).
2. **Precision.** Set repetition, minimum time, and warmup flags. Record requests in `protocol` and actuals from output in `procedure`. Capture settings missing from output, including Google Benchmark timing mode, warmup, and random interleaving, pytest-benchmark mode (pedantic or calibrated) and warmup rounds, cargo-criterion confidence level and resamples, and JMH warmup and measurement plans (§§6.1–6.6). Request the fullest export. BenchmarkDotNet's brief form lacks observations.
3. **Environment.** Users prepare the environment, including thread caps, pinning, and device selection, before benchx starts (environment guide §2). Pass it through unchanged and record the harness's view.
4. **Run.** Request machine-readable output, assign an `attempt_key` per attempt, and set a time limit. Capture stdout, stderr, exit status, and native file as artifacts. Translate unchanged output even after nonzero exit so completed results survive and newer mappings can replay it. Use exit status as the reason for missing output.
5. **Account.** Emit `error` with `harness.no-output` for each ordered case missing from output. This exposes truncated runs.

### 5.1 Context collectors and the setup file

The driver captures declarations and read-only plugin output alongside the default snapshot in the context document. Environment guide §3.4 governs placement.

**Collectors** supply otherwise unavailable facts such as compilation options, loaded BLAS and threading backends, or throttling. They never override another source. The snapshot already supplies dependency versions in a manifest.

Run each named command `before` or `after` step 4, outside timed regions, with a timeout, the harness directory and environment, and no additional privileges. The command must change nothing and print one JSON object to stdout.

```json
{"blas": "openblas-0.3.27", "simd_baseline": ["SSE", "SSE2", "SSE3"]}
```

The driver saves output as a replayable artifact and writes facts to the context document's `environment.system` under the collector's name. Copy them to every result of that invocation (e.g. `environment.system.numpy-build.blas`). The namespace identifies the source and avoids collisions. On failure, timeout, or invalid output, add no facts, mark every result of that invocation with `collector-failed`, and continue. The implementation also supports `verify` and `expect` checks that can refuse conflicting declarations ([prototype design](prototype-design.md) §3).

**Setup file.** When different people prepare and run benchmarks, the preparer can supplement order and project declarations with a JSON object in `.benchx/setup.json` at the suite root (environment guide §3.2).

```json
{"install": "source-build", "cflags": "-O3 -march=x86-64-v3", "blas": "openblas-0.3.27", "image": "sha256:4f1c..."}
```

Before each invocation capture the setup file as an artifact. Absence is fine. Treat unreadable files like failed collectors. Use project placement rules for intended values (e.g. `cflags` and `blas` in `coordinates.subject.configuration`), with source `declared`. Unmapped keys stay in `environment.system.setup`. Keep declarations and readings without checking them against each other.

Generate the file during setup and never commit it. Add `.benchx/` to `.gitignore` to exclude it from untracked-path logs and `git add -A`. Untracked files stay outside tree identity (schema §4.1). When environments share a checkout, set `BENCHX_SETUP_FILE` to each environment's own file, as in an `environments` run (schema §5.5).

Declare what setup knows and collect the rest. Default policy matches `environment.system.setup` and unlisted collector facts, so changing the BLAS backend reported by `numpy.show_config()` splits history. Projects can ignore noisy facts (schema §4.3). Keep both channels stable by omitting timestamps, absolute paths, and process ids and sorting unordered lists.

Recommended collectors, for what the snapshot does not read:

| Point | Collect |
|---|---|
| `before` | build options of the subject and its pinned libraries as the library itself reports them, such as `numpy.show_config()`, `pyarrow.build_info`, or selected `CMakeCache.txt` entries; the BLAS and threading backends actually loaded; transparent huge pages and ASLR where the snapshot does not cover them |
| `after` | CPU frequency, temperature, and throttle counters over the invocation |

## 6. Adapter catalog

The first adapters follow the schema's §6.2 mappings. Each entry names the native fields that matter and where they land.

### 6.1 Google Benchmark

| Native field | Destination |
|---|---|
| `benchmarks[].run_name`, `/`-encoded arguments | workload name; parameters only under `parameter_rules` |
| `run_type: iteration` rows | one observation per row per quantity |
| `run_type: aggregate` rows (`mean`, `median`, `stddev`, `cv`) | producer summaries: `estimate` for mean and median, `statistic` for the rest |
| `real_time`, `cpu_time`, `time_unit` | `wall-time`, `cpu-time` in `s` |
| `bytes_per_second`, `items_per_second` | `throughput-bytes` in `By/s`, `throughput-items` in `1/s` |
| `iterations` | `procedure.inner_iterations` per observation |
| `repetitions`, `repetition_index` | `procedure.attempted_repetitions`, observation `ordinal` |
| `threads` | `protocol.threads` |
| user counters | parameters, procedure, or environment system per `parameter_rules` |
| `error_occurred`, `error_message` | `error` status with the message as reason token and full text in `provenance.info` |
| `skipped`, `skip_message` | `skipped` status; a separate pair from the error pair, absent on normal rows |
| `aggregate_name`, `aggregate_unit` | `time` aggregates are summaries in the quantity's unit; `percentage` aggregates such as `cv` and custom statistics are dimensionless `statistic`s; aggregates exist only when at least two repetitions succeeded, so their absence is not an error |
| `BigO` and `RMS` rows (`big_o`, `cpu_coefficient`, `real_coefficient`, `rms`) | family-level complexity fit, not a summary of one variant; project-declared quantities on a family result or `provenance.info` |
| `family_index`, `per_family_instance_index` | `provenance.info` |
| timing mode (`UseRealTime`, `UseManualTime`, `MeasureProcessCPUTime`), warmup time, `min_time` form, random interleaving, perf-counter list | not in the JSON; recorded by the driving half under `protocol`; counter and rate values take their denominator from the timing mode |
| `context.host_name`, `num_cpus`, `mhz_per_cpu`, `caches` | `provenance.info`; identity comes from the context document |
| `context.cpu_scaling_enabled`, `load_avg` | environment system; `load_avg` as a `load-average` condition measurement |
| `context.date` | `started_at` fallback |
| `context.executable`, `library_build_type` | `provenance.info`; build type belongs in the subject configuration the runner supplies |

Attempt key: one per `run_name` row group, that is per encoded case; `batch_key` may group the cases of one binary. Aggregate rows are kept as producer summaries, not discarded. User counters carry no flags in the JSON, so whether a counter is a rate, per-thread, or per-iteration value comes from the quantity declaration under `parameter_rules`.

### 6.2 pytest-benchmark

Round data (`stats.data`, always present with `--benchmark-json`) is per-iteration time and becomes observations; `params` become parameters and `fullname` is the workload name; `options.min_rounds`, `min_time`, `max_time`, `warmup`, `timer`, and `disable_gc` go to `protocol` as requested settings, with `timer` as `protocol.timer`; `stats.rounds` and `iterations` go to `procedure`; `stats.min/mean/median/stddev/iqr` become producer summaries, `ops` is the reciprocal of the mean, and `ld15iqr`, `hd15iqr`, and the `outliers` string are `source_bounds` with the harness's labels because their definitions differ from their docstrings; `machine_info` and `commit_info` are audit only, superseded by the context document, and `commit_info.id` may be a sentinel. Not in the output and therefore recorded by the driving half: pedantic versus calibrated mode, warmup rounds performed. Errored and skipped tests are absent from the export, which is what the driving half's accounting exists for.

### 6.3 cupyx profiler

`cpu_times` and `gpu_times` per repetition become paired observations of `cpu-time` and `gpu-time` sharing an `attempt_key` and ordinals; `n_warmup` and `n_repeat` go to `protocol`; the timing method, CUDA events, goes to `protocol.timer`; the selected device to `resource_selection`.

### 6.4 JMH

`rawData[fork][iteration]` becomes structured observations with `group` set to the fork; `score` is the mean of iteration scores across forks and is declared as such; `scoreError` is a t-based 99.9% half-width and `scoreConfidence` becomes a `confidence_interval` of the mean at that level, except that both are serialized as the string `"NaN"` when fewer than three iterations exist and are then omitted; `mode` selects quantity and unit, `ops/<tu>` for throughput and `<tu>/op` for the time modes; in `sample` mode `rawDataHistogram` is a per-iteration multiset and is kept as weighted structured observations or an artifact, and `scorePercentiles` are estimates only in that mode; `secondaryMetrics` become sibling results whose `rawData` may be ragged against the primary; `params` are strings and are typed only under rules; `warmup*`, `measurement*`, and `jvmArgs` go to `protocol`, `jvm`, `jdkVersion`, and `vmName` to `environment.system.runtime`.

### 6.5 cargo-criterion

`--message-format=json` emits one object per line keyed by `reason`; unknown reasons and fields are tolerated. For `benchmark-complete`, `measured_values[i]` is the total time for `iteration_count[i]` iterations, so each observation is their quotient with the count on the structured observation; `slope` is an estimator in its own right, a regression of sample time on iteration count, and `typical` resolves to `slope` or `mean` and is declared as whichever it was rather than stored as a third estimate; `mean`, `median`, `median_abs_dev`, and `slope` bounds are bootstrap `confidence_interval`s at the run's `confidence_level`, which the message omits and the driving half supplies together with `nresamples`; `throughput[].per_iteration` is a workload parameter and rate results are derived, not read; `change` is a verdict against an untracked baseline and is dropped; `report_directory` is an artifact reference and `group-complete` supplies `batch_key`; a `unit` other than `ns` comes from a custom measurement and maps to a project-declared quantity.

### 6.6 BenchmarkDotNet

Observations come from `Measurements` rows with `IterationMode: Workload` and `IterationStage: Actual`, each `Nanoseconds / Operations` with `Operations` on the observation, `LaunchIndex` as `group`, and `IterationIndex` as ordinal; `Overhead/Actual` rows become a sibling `overhead-time` result; `Result` rows are the harness's processed batch and are not used unless the mapping declares the overhead subtraction and outlier mode under `protocol`; `Jitting`, `Pilot`, and `Warmup` counts go to `procedure`. `Statistics.ConfidenceInterval` is of the mean at level 0.999, `Percentiles` are estimates, the remaining moments and fences are `statistic`s with source names; `Memory.BytesAllocatedPerOperation` and the `Gen*Collections` counts are aggregate-only sibling quantities from the last launch; `Parameters` is a printed string split only under rules and `FullName` is the workload name; `HardwareIntrinsics`, `HasRyuJit`, `Configuration`, and `RuntimeVersion` are subject configuration, `HardwareTimerKind` and `ChronometerFrequency` are `protocol.timer`, `HasAttachedDebugger` is environment system. Job settings are not exported and come from the work order; the driving half requests the full export.

### 6.7 ASV

A live ASV run is read from its results JSON plus `benchmarks.json`. Rows are positional against `result_columns`; `samples` when present become observations and `result` is a median estimate; `stats_ci_99_a/b` become a `confidence_interval` at level 0.99 whose `method` names the runner's quantile method and its small-sample fallback; `stats_q_25/q_75` are `statistic`s; `null` is `error` and `NaN` is `skipped`; `version` is benchmark identity; the file's `params` are kept verbatim and combination order follows the file; `profile` is an artifact. A results file accumulates runs and its `started_at` is the latest, so the driving half supplies the start time of the attempt it just ran.

### 6.8 pyperf

pyperf's JSON (`-o`) holds `benchmarks[]`, each with `metadata` and `runs[]`; metadata may be set on the file, the benchmark, or the run, and the most specific level wins. By default one invocation starts 20 worker processes, each running one warmup and three measured values, and each worker is one entry in `runs[]`. Values are already divided by `loops × inner_loops`, so the adapter does not divide again.

| Native field | Destination |
|---|---|
| `benchmarks[].metadata.name` | workload name; pyperformance packs variants into it, split only under `parameter_rules` |
| `metadata.unit` | quantity and unit: `second` to a time quantity in `s`, `byte` to `By`, `integer` to `1`; `--track-memory` and `--tracemalloc` change the quantity, not only the unit |
| `runs[].values[]` | structured observations with `group` set to the run's index and the run's `loops × inner_loops` as the per-observation iteration count |
| `runs[].warmups[]` | dropped; their count to `procedure.warmups_performed` |
| runs with `calibrate_loops` or `recalibrate_loops` and no values | not observations; the calibration passes and the loop count they chose go to `procedure` |
| requested `processes`, `values`, `warmups`, `loops`, `min_time` | `protocol.repetitions`, `protocol.warmup`, `protocol.calibration` (`{"mode": "fixed"}` when `--loops` was given, adaptive with `minimum_sample_seconds` otherwise); the file records what happened, so the requested values come from the driving half |
| `timer` | `protocol.timer` |
| `python_version`, `python_implementation`, `python_compiler`, `python_cflags` | `environment.system.runtime`, merged per §3 |
| `python_executable`, `perf_version` | `provenance.info`; `perf_version` also names the harness version beside `producer` |
| `hostname`, `cpu_model_name`, `cpu_count`, `boot_time` | `provenance.info`; identity comes from the context document (§3), and `boot_time` says when the machine started, not what it runs |
| `cpu_config`, `cpu_affinity`, `aslr`, `platform` | environment system, kept beside the snapshot's own readings (§3) |
| `load_avg_1min`, `cpu_freq`, `cpu_temp`, `uptime`, `mem_max_rss`, `duration` per run | condition measurements, one observation per group (`duration` to procedure); never identity |
| `date` of the first run, the benchmark, or the file, most specific first | `started_at` fallback |
| `tags` | `provenance.labels` |

**Parameters.** pyperf lacks native parameters. The adapter reads ASV-style `params` (flat or one list per parameter) and `param_names` from functions. Name each case `function-INDEX` and pass its values as positional arguments. Store `repr()` strings without default addresses in `workload.parameters` (§§4.3, 6.7). Search `function(p0, p1)` per combination so a bare name selects all. Ignore ASV `setup`, `teardown`, and `skip_params`.

**Version.** At listing, use the function's `version` attribute or asv_runner's plain-function SHA-256 of source, including comments and docstrings but excluding helpers and `params`. Unreadable source has no version. Record the version in `protocol.pyperf.benchmark_version`. ASV records the same hash in `protocol.asv.benchmark_version`. Comparing protocol fields detects edits. This addition deliberately retained the mapping version despite principle 7. Earlier results lack the key.

**Attempts.** Group workers under one attempt per benchmark per invocation (§4.6). Fewer value-bearing runs than requested processes means `partial`. Keep only observations because pyperf computes mean, standard deviation, and `pyperf stats` median for display. The server derives estimates.

If the driver runs `pyperf check`, keep its output as an artifact. Report instability as a `producer-unstable` warning without changing status. If a failure leaves no output, emit `error` with stderr as an artifact (§5). With `--append` translate only benchmarks and runs added by this invocation.

### 6.9 timeit and ad hoc scripts

The workbench adapter for `timeit.repeat` output: each repeat is an observation after dividing by the loop count, which is recorded as `procedure.inner_iterations`; `protocol` records `timer: perf_counter` and adaptive calibration; the result is thin unless the context document supplies a project and benchmark identity.

### 6.10 Custom JSON in the github-action-benchmark shape

An on-ramp for harnesses without an adapter: an array of `{name, value, unit, range?, extra?}` entries, the format that action accepts for its custom tools. Each entry becomes one aggregate-only result whose estimate is `source-defined` unless a scenario document names it, whose unit is converted to UCUM with the original kept, and whose direction comes from the quantity declaration rather than from the tool name. `range` is typed per §4.4 when its form is recognizable and kept as `source_bounds` otherwise. `extra` goes to `provenance.info` verbatim; when a producer documents it as `key=value` lines, as the OpenTelemetry benchmarks do with `runner`, `cpu`, `kernel`, `runtime`, and `framework`, rules split those keys by meaning the same way counters are, and undocumented keys stay in `provenance.info`. Projects are told plainly that this path stores no observations and that a real adapter recovers them.

## 7. Conformance

Every adapter ships:

- **Fixtures:** at least one native output file and context document per supported status, with the expected ingest objects committed beside them. A conformance test translates the fixtures and compares byte for byte.
- **Validation:** every emitted document validates against the pinned schema version; the conformance test runs the schema's own example checks.
- **Idempotency:** translating the same inputs twice yields identical `ingest_key`s and documents.
- **Attempt integrity:** sibling results from one native row agree on every field schema §5.3 lists.
- **Mapping changelog:** each `mapping_version` documents what changed and whether re-translation of old native files is recommended.

## 8. Prior art

### 8.1 Conbench's `benchadapt`

Conbench's `BenchmarkAdapter` runs, transforms, and posts `BenchmarkResult` records for Google Benchmark, Archery, ASV, and Folly. It is the closest precedent.

| Conbench behaviour | Consequence | Rule here |
|---|---|---|
| One class runs the harness, transforms, and posts; `subprocess.run(check=True)` aborts on a non-zero exit | a crashing suite loses every result that did complete | driving and translating halves; translation always runs on captured output (§5) |
| Runtime metadata injected through `result_fields_override` and `result_fields_append`, a shallow dictionary overlay | a parameter named `name` clobbers the benchmark name, so the ASV adapter renames it `name_`; overrides replace whole dictionaries silently | typed context document with per-field precedence; parameters in their own object (§3) |
| Identity is one untyped `tags` dictionary: name, parameters, `suite`, `source`, plus anything appended | any stray tag splits history; Google Benchmark parameters land as one opaque string `"32768/0"` | parameters, protocol, environment system, condition measurements, and provenance are separate destinations; parsing only under declared rules (§4.3) |
| `batch_id` means a benchmark name in one adapter, a suite in another, a file in a third | no consumer can rely on what a batch groups | `attempt_key` is always one execution of one variant; wider grouping is `batch_key` and each adapter states what it groups (§4.6) |
| Aggregate rows are dropped, and the server recomputes mean, median, min, max, standard deviation, and IQR from samples, letting its own value win on conflict | producer statistics vanish; single-sample results with aggregates are "inconsistent" and partly ignored | producer summaries are kept and typed; the store derives points beside them and warns on discrepancy, never overwrites (§4.4) |
| One `iterations` field means micro-benchmark loop count in some clients and sample count in others, resolved by special cases on the server | ambiguity that had to be documented as legacy | inner iterations and repetitions are distinct procedure fields (§4.4) |
| A `null` inside `stats.data` marks the whole result as errored with a generated message | partial evidence is discarded as failure | finite observations only; missing repetitions shrink the batch and set `partial` (§4.4, §4.5) |
| The ASV adapter skips `NaN` results and unknown benchmarks with `continue` | cases vanish from the store instead of appearing as skipped | every case ends as a result; `NaN` is `skipped` (§4.5) |
| `machine_info` is autodetected in the adapter from `platform.node()`, `lscpu`, and `nvidia-smi`, with an environment variable to pin the host name; required fields the ASV adapter cannot supply are filled with `0` and `"x"` | identity depends on where the adapter ran, and mandatory fields produce fabricated values | identity comes from the runner's environment policy; unknown is `unknown` or absent, never a placeholder (§3) |
| `timestamp` defaults to the time the result object was constructed | measurement time and translation time are conflated | `started_at` is measurement start (§4.6) |
| No idempotency key; results are posted one by one with a single retry, and a duplicate POST creates a duplicate result | retries are unsafe and partial delivery is undetectable | deterministic `ingest_key`; file drop is the delivery path (§4.1, §4.6) |
| `to_publishable_dict` warns "not publishable" and posts anyway | invalid results reach the server | no document leaves the adapter unless it validates (§4.1) |
| `run_name`, `run_reason`, and `run_tags` are assumed consistent across a run "with no technical enforcement" | consumers cannot rely on the assumption | run-level fields are identical on every result of one output (§4.6); the store enforces attempt integrity |

Two Conbench choices are kept deliberately. Free-form `optional_benchmark_info` and `validation` map to `provenance.info` and `quality.validation`. And its rule that a result without a commit is "not considered for time series analysis" is the ancestor of thin results and the local-only comparison.

### 8.2 `github-action-benchmark`

The action extracts twelve harness formats into one record, `{name, value, unit, range?, extra?}`, appends it to a JSON file on a GitHub Pages branch, and compares against the previous entry with a flat ratio threshold. It is the most widely deployed adapter layer in the open-source ecosystem, and its record shape is what the schema doc's migration table (§6.1) imports.

| Action behaviour | Consequence | Rule here |
|---|---|---|
| Every harness collapses to one `value`; pytest's per-round `data`, JMH's `rawData`, and Google Benchmark's `cpu_time` are dropped or written into the free-text `extra` field | observations are unrecoverable; a second quantity survives only as prose | anything the harness reports as a number is an observation, a summary, a quantity, or a procedure field; `extra` is the anti-pattern (§4.2, §4.4) |
| `range` is a string whose meaning depends on the tool: `± dev` for cargo, `±1.12%` relative for benchmark.js, `stddev: 0.003` for pytest; the normalizer parses only the `±` form and silently skips the rest | dispersion cannot be compared or converted | dispersion is typed, absolute or relative is explicit, unknown bounds are `source_bounds` (§4.4) |
| Units are canonicalized by lowercasing and are converted to the *previous entry's* unit at write time, for the time and ops-per-time families only | a series' unit is whatever its first entry used; other families never convert | the quantity's canonical unit is fixed at declaration and the adapter converts to it, keeping the original (§4.2) |
| Direction is a property of the tool, so two custom tool names exist for "bigger" and "smaller", and Go's mixed-direction reported metrics are all treated as smaller-is-better | a throughput metric from a time-oriented tool is compared backwards | direction is quantity metadata (schema §4.4), never tool-level (§6.10) |
| JMH parameters are stringified into the name; Go appends the unit to name secondary metrics and a package suffix on collision | identity depends on serialization; a formatting change splits history | parameters and quantities are structured fields and never encoded into names (§4.3) |
| Google Benchmark aggregate rows are extracted as benchmarks named `_mean`, `_median`, `_stddev`; repeated rows share a name and the comparator keeps the first match | aggregates get their own histories and repetitions are lost | `run_type` is honored: repetitions are observations, aggregates are summaries (§6.1) |
| The headline number is whichever field the extractor picked: `real_time`, `ops`, `score`, `Mean`, a median; nothing records which statistic it is | a series mixes estimators without saying so | the estimate carries an estimator declaration; unknown means `source-defined` (§4.4) |
| The commit comes from the CI event payload, with a pull request's `repo.updated_at` used as its timestamp, and `date` is extraction time | the revision recorded can differ from the code measured, and timestamps are not measurement times | revision and tree id come from the checkout the runner measured; `started_at` is measurement start (§3, §4.6) |
| Text scrapers skip lines that do not match and throw on the first layout deviation; an empty extraction is fatal for the whole run | partial output is either silently thinned or entirely lost | machine-readable harness output is preferred, and every ordered case ends as a result (§4.5, §5) |
| The README warns that pull-request runs pushing to the data branch let any contributor rewrite history, and that hosted runners vary by 10 to 20 percent | trust and environment are left to the workflow author | results from untrusted sources carry their producer identity and are quarantined by ingest policy, never filtered by the adapter; hosted versus dedicated is environment identity, not a caveat |

Two of its choices are worth keeping. The custom JSON shape is a genuinely low on-ramp, which §6.10 adopts as an input format. And storing history in a plain JSON file in a branch, with `max-items-in-chart` as the only retention control, is a reminder that the file-drop path (schema §5.4) must not be the place where history is truncated.

### 8.3 Other systems and harnesses

Further lessons from the schema review follow.

| System | Behaviour | Rule here |
|---|---|---|
| Bencher | six adapters fill the same untyped `lower_value`/`upper_value` with six meanings: a CI, a deviation, min and max, a relative margin; a `--average` switch chooses mean or median without recording it; repeated runs are reduced to the median entry, discarding samples | dispersion is typed and the estimator declared (§4.4); observations are never reduced by the adapter |
| Bencher | a `-bencher-ignore` suffix on the benchmark name is a control flag, stripped for identity | names never carry flags; recognized suffixes become labels (§4.3) |
| LNT | failure is a sibling metric, `execution_status` non-zero; `hash` is a string metric; lists across metrics are zipped by index into one sample row | status metrics set sibling status, string metrics are provenance (§4.4); paired rows keep matching ordinals |
| rustc-perf | errors are recorded per artifact and benchmark, never per profile, scenario, or metric; `backend`, `target`, and `frontend_threads` were backfilled by migration defaults on old rows | one `error` at the source's grain, no fan-out (§4.5); a coordinate a source backfilled is imported thin with the default noted, not as a reported value |
| ASV | one results file per machine, commit, and environment accumulates runs; `started_at` is overwritten; parameter combinations follow the file's own `params`, which may differ from the suite; stored statistics are rounded to five significant digits; the CI method changes with sample size | sidecars are inputs and artifacts (§4.1); values and order come from the file (§4.3); rounding precision is recorded in `method` (§4.4); the driving half supplies the attempt's own start time (§6.7) |
| Codespeed | a result is unique per revision, executable, benchmark, and environment, so a rerun replaces; `date` is nullable; `kernel` and `os` are environment identity | a source without a measurement time uses a named fallback (§4.6); environment fields the target ignores are kept in environment system so the source's splits stay reproducible |
| Nyrkiö | the test name is a `/`-separated path that also names the API route; `timestamp` is part of the identity key; unit and direction are free per document | key components are escaped (§4.6); unit and direction conflicts are ingest rejections, not adapter fixes |
| CodSpeed | one run, simulated cycles weighted by cache misses, divided by an undisclosed constant frequency and presented as a speed; `exclude-allocations` changes what the value means; two spellings for one instrument | store the underlying synthetic quantity, never wall time (§4.4); instrument identity and value-altering switches are protocol, aliases are normalized under a mapping version (§3) |
| OpenTelemetry benchmarks | a stable scenario document is the single source of truth for workload, estimator, and direction; the output is the action's custom shape with `extra` as documented `key=value` lines; the revision axis is a dependency version | the context document may reference a versioned scenario for the estimator (§3); documented `extra` keys are split by rules (§6.10); a dependency version as axis is the `primary` pinned component with the harness repository as `benchmark` identity |
| Google Benchmark | `skipped` and `error_occurred` are two field pairs; `cv` and `RMS` are percentage rows; complexity rows are family-level; counter flags, timing mode, warmup, and interleaving are invisible in the JSON | §6.1 table |
| pytest-benchmark | errored and skipped tests are absent from the export; pedantic mode and warmup performed are not exported; `commit_info.id` may be `"unversioned"` | accounting by the driving half (§5); sentinels never become revisions (§4.5) |
| pyperf | one invocation spreads values over many worker processes; values are pre-divided by the loop count; warmup and calibration runs sit in `runs[]` beside measured ones; mean and deviation are not in the file; a crash can leave no file | §4.4, §4.6, §6.8 |
| JMH | `scoreError` serializes as the string `"NaN"` below three iterations; sample mode reports histograms, not scalars; secondary `rawData` is ragged | §6.4 |
| cargo-criterion | iteration counts vary per sample; `typical` is an alias; the confidence level is not in the message; `change` is a verdict in the measurement stream | §4.4, §6.5 |
| BenchmarkDotNet | `Result` rows are overhead-subtracted and outlier-filtered; the brief export has no measurements; job settings are not exported | §4.4, §5, §6.6 |

## 9. Boundaries

- Users and orchestrators prepare targets and environments and choose work.
- Adapters emit reported coordinates. The store owns fingerprints, series, and continuity. The comparator issues verdicts. Adapters derive no compounds.
- Importers reuse live translation for historical exports and add thin-identity bookkeeping under schema §6.

## 10. Open questions

1. Should `parameter_rules` live in the work order, in project configuration, or beside the benchmark suite in the subject repository? The last keeps rules versioned with the names they parse.
2. When a harness reports an aggregate the schema types differently from the harness's own definition, such as Google Benchmark's `cv`, is a `statistic` with the harness's name sufficient, or does the schema need a coefficient-of-variation summary type?
3. Does the driving half own the per-attempt time limit, or is that an environment-policy setting the runner enforces around any adapter?
4. How much of the context document is a formal contract artifact like the work order, versus a set of named arguments to the translating function? A formal document makes file-based translation replayable; arguments are simpler for the runner.
5. Where are context collectors (§5.1) registered: in the work order, in project configuration, or beside the benchmark suite? The last versions them with the code they inspect, and lets a pull request change what runs with the harness's privileges. The answer should match where the plugin interface of `benchmark-environments.md` §3.3 is configured.
6. Where do the setup file's placement rules live, the map from a key such as `cflags` to `subject.configuration`: in project configuration beside `parameter_rules`, or as a fixed vocabulary of recommended keys in `benchmark-environments.md` §7?
