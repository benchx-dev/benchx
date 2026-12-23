# Implementation plan for per-workload synchronization

**Goal** — Add opt-in serial completion latency to the shared pyperf loop used by
benchx’s pyperf, ASV and pytest-benchmark adapters. Preserve the default path and
report one `wall-time` observation in seconds per call for each retained sample.

**Starting point** — Use the shared timer at benchx revision `5cfea83` or its merged
equivalent. Paths below are relative to the repository root. Read
`docs/design/benchmark-timing.md` alongside the result schema §5.5 and comparator
§§3 and 5. The motivating cases are in `docs/user_stories/array-api-and-accelerators.md`.

**Sequence** — Steps 1–3 deliver the shared behavior and worker integration. Step 4
makes results self-describing. Ship the projection changes, eligibility guard and
warnings in step 5 together. The comparison tests can start with synthetic documents.

## 1. Resolve one choice per case in each timing worker

Work in `src/benchx/adapters/benchx_params.py` and `tests/test_params.py`. Keep the
helper importable on its own in a target interpreter without benchx installed.

- [ ] Use the examples in design §§6.1–6.3 as contract tests. Try renamed and omitted
  parameter labels, unhashable values, no parameters and a choice that depends on two
  parameters. ASV and pyperf selectors receive live values regardless of labels.
- [ ] Separate declaration lookup from resolution. At the first applicable level,
  accept either `meter` or `meter_for`. Reject both at the same level. Keep
  `meter_for(*params)` for ASV and pyperf. Use `meter_for(args, kwargs)` for pytest.
  Distinguish an absent declaration from an explicit `meter = None`.
- [ ] Resolve only three forms. An omitted choice or `None` selects the existing loop.
  A string names a registered meter. An instance supplies a stable nonempty string
  `name` and callable `sync(value)`. Use ordinary constructors for configuration.
- [ ] Resolve all built-ins by name alone. Import only the selected library. Leave
  placement to the suite and use the library’s current context. Only an opt-in
  selector inspects inputs. A meter never chooses or changes the device.

  - `bx:jax` calls `jax.block_until_ready(value)` on the returned result.
  - `bx:cupy` captures `cupy.cuda.get_current_stream()` once at resolution and calls
    that stream’s `synchronize()` after each operation.
  - `bx:torch-cuda` calls `torch.cuda.synchronize()` without a device argument.

- [ ] For a custom name, call the suite module’s `benchx_register_meters(registry)`
  once in that worker for the case. Register instances by `registry.register(obj)`.
  Skip the hook for built-ins and direct instances. Reject malformed or duplicate
  registrations, reserved custom names, unknown choices and unavailable dependencies.

**Check** — Use a stand-in CuPy stream to exercise the built-in `bx:cupy` and the
custom registration example in §6.2. Both should capture the stream once per case
and wait once per call. Only a custom name invokes the hook. Passing the suite’s
instance directly also records `lab:cupy-stream`. Verify registry isolation, clear
errors for invalid choices and no hooks or selectors during discovery. Exercise
two device contexts with identical meter names. Check that the Torch wait receives
no arguments and the CuPy wait uses each case’s own stream.

## 2. Add the wait to the shared timing loop

- [ ] Add keyword-only `meter=None` to `benchx_params.timed_loop`. Bind the target
  arguments as today. Choose the callback before timing. Keep the existing no-meter
  loop, one-call optimization and GC handling. Add no per-iteration default overhead.
- [ ] Follow design §7.1. Bind `sync` once. Wait on each original return value before
  the next call or the closing clock read. Release intermediate values promptly.
  Save the final target value in `run.last` after the clock stops. Ignore what the
  wait returns. Propagate failures and restore GC even on exceptions.
- [ ] Return total elapsed seconds to `bench_time_func`. Leave `inner_loops` at 1.
  Use the same wait placement for calibration, warmup and measurement. Never add a
  pre-sample barrier or an extra call to obtain the result.

**Check** — Use a deterministic clock in `tests/test_params.py`. Charge 2 units for
each target call and 3 for each wait. For 1 and 17 loops, expect totals of 5 and 85.
Assert exact event order, two clock reads, result identity, a wait returning a
sentinel and a device wait receiving `None`. Exercise enabled and disabled GC,
`keep_gc`, target and wait exceptions, positional and keyword calls and no meter.

## 3. Wire the three adapters into that loop

All paths in this table are under `src/benchx/adapters/`. Resolve in each timing
worker, including calibration workers. Pass the meter to the harness only. A target
may itself accept an unrelated keyword named `meter`.

| Adapter | Integration | Regression coverage under `tests/` |
|---|---|---|
| pyperf | In the generated driver in `pyperf.py`, use `runner.args.worker` and the live tuple from `params.combination`. Check the function’s fixed choice or selector. Use the loaded suite module for registration. | `test_pyperf.py` covers an empty tuple, renamed axes, fixed choices and a different choice for each combination. |
| ASV | In `asv.py` and `asv_runtime.py`, resolve after successful initial setup inside the teardown guard. Search `bench.sources` in order, preserving explicit `None` that `_first` would skip. Pass `*bench.current` to the selector and keep `bench._args()` for the target. Thread the meter through `Benchmark.time_func`. | `test_asv.py` covers method, instance and module precedence, access to prepared state, cache exclusion, skips, teardown on failure and both setup scopes. |
| pytest-benchmark | In `pytest_runtime.py`, retain the test module on the fixture. Resolve local declarations before suite defaults on first use. Share the resolution between normal and pedantic paths, including per-call rebinding. Preserve the target’s args and kwargs. | `test_pytest_runtime.py` and `test_pytest_benchmark.py` cover indirect fixtures, zero-argument targets, late assignment, custom registration, changing setup arguments and the returned value. |

- [x] Supply an empty `benchx_meter_defaults` fixture. Keep explicit assignments
  on `benchmark` separate from the defaults. Test local overrides (including
  `None`), same-level conflicts, late writes and one selection across batches.
  Require a fixed choice when a selector would depend on pedantic setup.
- [x] Ship `benchx.pytest.array_meter_defaults` as an opt-in fixture with no
  array dependencies. Test the one-line import in real workers, no selection
  under native pytest-benchmark, and errors for missing or ambiguous inputs.
  Keep array-api-compat in suite examples only.
- [ ] Verify on a CUDA host using the cdist suite with `numpy`, `cupy`, `torch:cpu`, `torch:cuda`,
  `jax:cpu` and `jax:cuda` at three sizes. Expect no wait for NumPy and CPU
  Torch, `bx:cupy` for CuPy, `bx:torch-cuda` for CUDA Torch and `bx:jax` for
  both JAX variants. Skip unavailable devices without falling back to CPU.
- [ ] When setup runs per call, wait before teardown and sum only the timed intervals.
  Preserve pytest’s calibration budget including setup and teardown. A meter bound
  to changing setup state must read the active handle when it waits.
- [ ] Apply the ASV clock contract in §7.2. Pass `bench.timer` through unchanged
  with or without a meter. Leave clock choice and units to the author. Do not
  classify or filter clocks.
- [ ] Record `perf_counter` for the default and the actual name for other clocks.
  Use a custom callable’s module and qualified name, falling back to its type’s
  qualified name for callable instances. Test `monotonic`, a custom function,
  a callable instance, `time.process_time` and `time.thread_time` in both paths.
  Verify each timer is used and its name survives translation. Use a deterministic
  elapsed clock to check that the measured interval includes the wait.

## 4. Carry worker evidence into results

Use the existing pyperf metadata channel and per-case protocol hooks. Keep the open
protocol object and current Parquet layout. Avoid a second source of meter identity.

- [ ] Derive frequency once. A resolved meter means `per-call`, otherwise `none`.
  Put plain strings for frequency, optional meter name and actual clock in worker
  metadata before timing. Keep live objects, handles and constructor options local.
- [ ] In `pyperf.py`, reuse `_benchmark`, `_runs` and `_effective` to read native
  metadata with file, benchmark and run precedence. Validate one consistent choice
  and clock across contributing workers. Surface conflicts or malformed successful
  output as `adapter.mapping-failed` for that case. Preserve skips, timeouts and
  failures before resolution without inventing `none`.
- [ ] Share the validated result across `case_protocol` and `translate` in `pyperf.py`,
  `asv.py` and `pytestbench.py`. The runner assembles the protocol before translation.
  Merge into a fresh per-case object. Preserve harness, benchmark version, GC,
  precision and probe protocols. Consume already normalized observations directly.
- [ ] When the harness reports the device used by the case, carry that evidence into
  `coordinates.resource_selection` via the result assembly in `src/benchx/runner.py`.
  Apply the same rule across libraries. Omit unknown selections. Never infer the
  device from visibility, a meter name or a parameter label.
- [ ] Version the producer mappings. The starting versions are `pyperf-to-benchx/v1`,
  `asv-on-pyperf/v2` and `pytest-on-pyperf/v1`. Require the new fields on new
  successes. At comparison time infer `none` for a missing frequency only when a
  known producer and mapping establish it. Leave stored documents untouched.

| Case | `coordinates.protocol.synchronization` | `coordinates.protocol.meter` |
|---|---|---|
| Synchronous target or a wait inside the target, no selected meter | `none` | Omit |
| JAX array leaves | `per-call` | `bx:jax` |
| CuPy stream captured for the case | `per-call` | `bx:cupy` |
| Torch CUDA on either card | `per-call` | `bx:torch-cuda` |
| Custom CuPy example, registered or supplied directly | `per-call` | `lab:cupy-stream` |

**Check** — Round-trip native pyperf JSON, result JSON, store and Parquet. Cover
metadata overrides, worker disagreement, consecutive cases, missing legacy keys and
absent output. Vary only the meter name, frequency or resource and verify separate
default historical fingerprints. Keep the default identity policy unchanged.

## 5. Compare compatible units and explain differences

Work in `src/benchx/run_profile.py` and `src/benchx/compare.py`. Reuse the existing
projection, invariant, evidence and caveat machinery. Apply these changes together.

- [ ] Version the `variants`, `revisions` and `environments` profiles. Share three
  `ignore` overrides from result schema §5.5. Preserve every existing axis, override
  and invariant. Ignored facts stay available in the original documents.

  - `/coordinates/protocol/synchronization`
  - `/coordinates/protocol/meter`
  - `/coordinates/resource_selection`

- [ ] Add `compatible-synchronization` to all three profiles. In `RunProfile._units`,
  before pooling, require one consistent frequency per side across successful
  attempts. Compare the two directly. Of the three known values, refuse only
  `per-call` versus `per-batch` in either order. `none` is compatible with both.
  Unknown or unmapped values, including legacy scope labels, require an exact match.
- [ ] On failure, append the invariant, workload, quantity and observed frequencies
  to `failed_invariants`. Omit that unit from `units` and continue. Keep missing-side,
  failed-attempt, benchmark-change and other matching rules. Eligible units keep
  their projected series. History and explicit selectors retain same-series rules.
- [ ] In `RunProfile._unit`, inspect successful attempts across both sides and all
  rounds. Add one meter caveat when there is more than one distinct choice. Count
  `none` as one choice. Show unknown legacy names as “unreported” and exclude them
  from the count. Warn separately if resource selections differ, including a reported
  value versus an omission. No resource reports means no resource warning.
- [ ] Show the workload, both sides’ values and differing strategies in the warnings.
  Keep `unmatched_differences` for paths differing between sides. Identical sets can
  still warrant a warning. Make warnings as visible as dirty-tree warnings in text
  output. Preserve JSON evidence, verdicts, `local_only` and the original inputs.

**Comparison tests** — Exercise the selector independently of the statistical method.

| Test | Expected outcome |
|---|---|
| All nine cells of comparator §3 in each profile | Seven allowed, two refused per profile. Use synthetic or imported `per-batch` inputs. |
| `none` compared separately with each synchronized strategy | Both allowed. Their shared baseline never licenses a direct cross-frequency comparison. |
| Inconsistent frequency on one side, plus an unrelated valid unit | Only the affected unit fails. Preserve ordinary missing and failed attempt handling. |
| Same meter throughout, then A/B versus B/A, then no meter versus A | Zero, one and one meter warning respectively, including when path differences are empty. |
| One meter on two GPUs, one missing device, all devices missing | A device warning in the first two cases only. Resource metadata alone cannot create a side. |
| Clock, GC, machine identity or benchmark version changes | Existing mismatch or benchmark-change behavior survives. |
| Legacy unknowns, JSON-only replay, stored replay and dirty trees | Exact matching for unknowns, stable evidence, unchanged dirty-tree behavior and valid comparison documents. |

## 6. Document and verify

- [ ] Apply `benchx-timing-design.patch` if the design is absent. If the current
  design is already in place, apply only the missing companion changes, including
  Mermaid support in `zensical.toml`. Keep the §2 diagram inside the Markdown file.
- [ ] Keep §4’s source links pinned to the stable releases reviewed. Check the
  examples against §3. With a wait after each call, 32 calls in 32 ms give 1 ms
  mean latency. With one final wait, 32 calls in 4 ms give 8,000 operations/s at
  that batch size. Use this second example only to explain throughput.
- [ ] Add runnable examples to `docs/benchx.md` using §§6 and 9. Stress that a
  value-based wait requires returning the result, especially from ASV. Show
  the minimal pytest example with inline data preparation. Mention `xp_device`
  as an optional suite fixture for explicit device selection.
  Cover custom registration, setup readiness and avoiding duplicate waits. Document
  the author’s responsibility for ASV clock semantics.
- [ ] Run focused tests during each step. From the repository root, finish with the
  full test suite and a strict documentation build.

```sh
uv run --extra test --extra parquet python -m pytest -q \
  tests/test_params.py tests/test_pyperf.py tests/test_asv.py \
  tests/test_pytest_runtime.py tests/test_pytest_benchmark.py tests/test_array_meter_defaults.py \
  tests/test_projection.py tests/test_comparator.py tests/test_evidence.py \
  tests/test_uc02.py tests/test_uc04.py tests/test_benchmark_version.py \
  tests/test_pipeline.py tests/test_parquet.py
uv run --extra test --extra parquet python -m pytest tests
uv run --python 3.12 --with-requirements docs/requirements.txt python tools/gen_docs.py
uv run --python 3.12 --with-requirements docs/requirements.txt \
  zensical build --strict --clean
```

- [ ] Preview §2 in the built site. Check that the diagram renders in light and
  dark modes. The host returns at 3 ms, the GPU interval spans 1–5 ms and the
  wait ends at 5 ms. The total is 5 ms.
- [ ] Compare the no-meter path against the original on the same host. Record
  timings, versions and any skips. Use deterministic CPU stand-ins for required
  coverage. Where available, smoke-test JAX array trees, a non-default CuPy stream
  and the current Torch CUDA device.

**Separate work** — The six documentation follow-ups in §10.1 stay together for the
consistency sweep. Keep runner policy migration independent. Leave throughput execution,
batch configuration, separate host and GPU series, automatic device discovery, JIT
policy and changes to Google Benchmark outside this enhancement.
