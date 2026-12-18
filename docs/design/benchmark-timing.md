# Benchmark timing and device synchronization

**Status** — Draft for review

**Companion documents** — [Benchmark result schema](benchmark-result-schema.md), [Harness adapter](harness-adapter.md), [Benchmark environments](benchmark-environments.md), [Runner](runner.md) and [Comparator](comparator.md)

## 1. Purpose and scope

How long does a caller wait for a usable result? A NumPy operation may have finished by the time the Python call returns. A JAX call may return a handle while work continues on a device. Timing both up to the Python return can reward the implementation that leaves more work outstanding.

The [Array API and accelerators user story](../user_stories/array-api-and-accelerators.md) describes the problem. A suite can vary the library, device, input and execution mode within one benchmark. It needs to choose how to wait for each combination without changing the function under test.

This design proposes **serial call latency** for the pyperf, ASV and pytest-benchmark adapters. All three use a shared timing loop. By default the loop measures through the return of each call. A benchmark can select a *meter* that waits for completion after every call, including the last. The result is elapsed wall time in seconds per call.

The proposal covers meter selection, timing, result metadata and comparison. The suite remains responsible for preparing inputs, choosing devices and warming compiled functions. Fixed-batch throughput and separate host and device measurements are unscheduled extensions (§11).

## 2. Quantities and measurement boundaries

Consider one call to `foo()`. On the host, read an elapsed-time clock immediately before the call, at return, and after waiting for the result. Call these readings `start`, `returned` and `ready`. They illustrate the boundaries. The usual benchx loop needs only two clock reads for a group of calls.

| Quantity | Measurement | Interpretation |
|---|---|---|
| `wall-time` with a per-call wait | `ready - start` | Elapsed time the caller pays, including dispatch, any blocking inside the function and the explicit wait. |
| `host-time` | `returned - start` | Elapsed time inside the host call. It can include allocation, compilation, transfers, descheduling and internal waits. Dispatch is only one possible component. |
| `cpu-time` | Difference between process CPU clock readings | CPU execution charged to the process. Sleeping while a device works costs little CPU time. Several active CPU threads can accumulate more CPU time than elapsed wall time. |
| `gpu-time` | Elapsed time between two device events | An interval on a device timeline. Its coverage depends on the streams and dependencies between the events. It may include idle gaps. |
| Time in the explicit wait | `ready - returned` | Remaining work visible at return plus the overhead of waiting. Work that finished before return does not contribute to this interval. |

Host and device work can overlap. Suppose the host returns after 3 ms, the device runs from 1 to 5 ms, and the wait returns at 5 ms. Host time is 3 ms, the device interval is 4 ms and end-to-end latency is 5 ms. Adding the first two gives 7 ms and double-counts the overlap. Taking their maximum gives 4 ms and misses the first millisecond.

The [result schema, Appendix A](benchmark-result-schema.md) gives `wall-time` and `latency` distinct uses. Benchx records **`wall-time` in seconds** because each observation averages a group of calls. The schema’s `latency` example concerns individual requests whose distribution can support percentile estimates. A median of pyperf observations summarizes mean call times. Individual-call p99 latency cannot be recovered from those means.

Here `host-time` describes a clock boundary. Without an explicit wait, an asynchronous operation contributes its host return time to the observation. That time may include internal blocking or backpressure from earlier submissions. Only a workload that completes its work before returning already provides serial completion latency without a meter.

## 3. Latency and throughput

**Latency** asks how long one operation takes to reach its completion boundary. For serial latency, wait for that boundary before submitting the next operation. **Throughput** counts completed operations per elapsed second under a specified workload. Allowing several operations in flight can overlap work and amortize synchronization. It also changes the workload.

For example, one call may take 1 ms when each call waits for completion. That is a serial rate of 1,000 operations/s. A group of 32 calls submitted before waiting might complete in 4 ms. That is 8,000 operations/s, or 125 µs of elapsed time per operation on average. No individual result need have been ready in 125 µs.

The number of clock reads and the number of waits are independent. Timing 32 calls with two host clock reads still measures mean serial latency if each call waits. Moving the wait outside those 32 calls changes the interpretation even if the arithmetic is identical.

## 4. Prior art

| Harness | Where it waits | What the reported number means |
|---|---|---|
| CuPy `cupyx.profiler.benchmark` | After each measured invocation, after the host timer stops | Paired host-call duration and event interval per selected device |
| PyTorch `torch.utils.benchmark.Timer` | At timer reads around a block, with the default accelerator-aware timer | Block wall time divided by the number of statements |
| SciPy `XPBenchmark` under ASV | Inside the callable for backends that require a wait | Time of the benchmark method, including the wrapped call and its wait |
| Proposed benchx loop with a meter | After each invocation, before the next invocation or the final clock read | Mean synchronized wall time per call within a sample |

### 4.1 CuPy records two timelines

[CuPy’s timing loop](https://github.com/cupy/cupy/blob/v14.1.1/cupyx/profiler/_time.py#L164-L234) creates a pair of events for each selected device, runs warmups and drains the participating streams. For every measured repetition it does the following.

1. Record a start event on the current stream of each selected device.
2. Read `perf_counter()`, call the function once and read `perf_counter()` again.
3. Record the end events, wait for them and read the elapsed device intervals.

CuPy calls the host deltas `cpu_times`. The host clock stops before the profiler waits. The corresponding `gpu_times` contain one event interval per device per repetition. Work on another stream needs a dependency linking it to the recorded events. A separate device’s interval cannot simply be added to the first one.

The wait prevents measured repetitions from running ahead on those streams. **Neither returned series directly measures the caller’s elapsed time through that wait.** The [CuPy guide](https://docs.cupy.dev/en/stable/user_guide/performance.html#benchmarking) shows the placement of the clocks.

There is a naming mismatch in [Harness adapter, §6.3](harness-adapter.md). It maps `cpu_times` to `cpu-time`. A future CuPy importer should distinguish this host interval from process CPU time and preserve the pairing of the observations. This design leaves historical data unchanged.

### 4.2 PyTorch brackets a block

For a Python statement, the [default PyTorch timer](https://github.com/pytorch/pytorch/blob/e0e1b29da3d5ea18db60a1c503bd28e2d1226914/torch/utils/benchmark/utils/timer.py#L17-L20) synchronizes the available accelerator before reading the host clock. The initial synchronization clears earlier work outside the interval. The final synchronization is inside the interval. Between those reads, the statement can execute many times.

[`blocked_autorange`](https://github.com/pytorch/pytorch/blob/e0e1b29da3d5ea18db60a1c503bd28e2d1226914/torch/utils/benchmark/utils/timer.py#L305-L370) selects a block size to amortize timer overhead. [`Measurement.times`](https://github.com/pytorch/pytorch/blob/e0e1b29da3d5ea18db60a1c503bd28e2d1226914/torch/utils/benchmark/utils/common.py#L105-L112) divides each raw duration by `number_per_run`. When calls enqueue independent work, this yields the amortized cost at the chosen block size. With one invocation per block it approximates synchronized call latency. A statement that waits internally also serializes calls. A custom timer can change these boundaries.

### 4.3 SciPy puts completion inside the callable

[SciPy’s `XPBenchmark`](https://github.com/scipy/scipy/blob/579a5d4bb2fb0761dbf551a34861991e7be450d6/benchmarks/benchmarks/common.py#L164-L254) is an ASV benchmark base class. Setup selects the namespace and device and may replace `self.func`. The benchmark author calls that function inside a timed method.

| Case | What happens after the operation returns |
|---|---|
| NumPy or Torch on CPU | The original function returns normally. |
| Torch on CUDA | The wrapper calls `torch.cuda.synchronize()`. |
| JAX | The wrapper calls `jax.block_until_ready(result)`, including for a JIT-compiled function when enabled. |
| CuPy | The wrapper waits on the current stream. |
| Dask | The wrapper computes the result and returns the materialized value. |

[ASV’s runner](https://github.com/airspeed-velocity/asv_runner/blob/bca567a166e8bd5a2e36741396526b6ed70e0d4d/asv_runner/benchmarks/time.py#L213-L246) normalizes samples by the number of method calls. With the default wall clock, a method that calls `self.func` once includes its wait, wrapper overhead and any other timed method work. The subclass can separately prepare inputs with `self.synchronize` and warm the function during setup. Neither happens automatically for arbitrary code in the timed method.

This is the closest precedent for benchx. A suite already using these wrappers should leave the benchx meter unset to avoid waiting twice. Dask also illustrates a boundary of the proposal. A meter can force work to finish, but replacing the return value belongs to the workload.

## 5. Design principles

1. **Keep the workload independent of the harness.** A benchmark author selects a meter outside the function under test. The loop preserves the target’s ordinary arguments and return value.
2. **Make synchronization opt-in.** An unconfigured case keeps the existing loop, with no extra call or conditional on each iteration. A requested wait that fails invalidates the timing.
3. **Choose once per workload.** Resolve the meter in the worker using the actual parameter combination. Varying the library, size or execution mode can change the choice.
4. **Separate when, what and how.** The loop determines when to wait. The meter defines what must be ready and how to wait for it. The result records the frequency and the meter’s name.
5. **Keep series identity stable across comparisons.** Store the measured protocol in full. Decide compatibility for the requested pair at comparison time (§9).

## 6. Meters

### 6.1 Interface and selection

A meter has a stable, nonempty string `name` and a method `sync(value)`. The loop passes the target’s original return value, including `None`. The method returns when the intended work has completed. The loop ignores any value returned by `sync`. A meter can use a bound device or stream and ignore the argument.

| Choice | Effect |
|---|---|
| Omitted or `None` | Add no wait |
| Meter object | Use the supplied instance |
| `"bx:jax"` | Wait for the array leaves in the returned value |
| `("bx:torch-cuda", {"device": "cuda:1"})` | Wait for work on the specified device |

A [JAX wait](https://docs.jax.dev/en/latest/_autosummary/jax.block_until_ready.html) covers the returned array leaves. If the function discards them, the meter cannot recover them. A [Torch device wait](https://docs.pytorch.org/docs/stable/generated/torch.cuda.synchronize.html) can include unrelated work on other streams of that device. The author chooses the boundary and finishes any setup work that should be excluded.

A single parameterized meter could select a primitive during setup. Once bound, it has the same timing cost as a dedicated meter. Separate meters keep library dependencies and options local to each primitive and allow a suite to add another one without editing a central dispatcher. The suite selects one before timing. A device index can still parameterize that choice, even when the result carries no device information.

### 6.2 Custom meters

A suite can pass an object directly or register a reusable name. Benchx reserves `bx:` for built-ins. The benchmark module can expose a registration hook to the worker.

```python
class FutureMeter:
    name = "lab:future"

    def sync(self, value):
        value.result()


def benchx_register_meters(registry):
    registry.register(FutureMeter())
```

The suite can now select `"lab:future"` for a function returning a future. A factory registered with `registry.register_factory(name, factory)` receives the supplied options as keyword arguments and returns a meter with that name. Each worker builds its own registry for the case. Unknown names, duplicate registrations and invalid options fail resolution before timing.

### 6.3 Authoring a benchmark

All three interfaces select a meter before the first timed call. No parameter name has special meaning. The snippets use a suite-defined `choose_meter(a, b)`, where either value can be an object. The suite supplies the example functions `operation` and `prepare`.

**pyperf.** Attach a fixed choice to `bench_op.meter` or use `meter_for` with the same positional parameter values as the benchmark.

```python
def bench_op(a, b):
    return operation(a, b)


bench_op.params = [choices, sizes]
bench_op.meter_for = choose_meter
```

**ASV.** Resolve a fixed `meter` or a selector after initial setup, looking first on the timed method, then the instance, then the module. A bound selector can consult prepared state. It receives only the declared parameters. A value from `setup_cache` goes to the benchmark according to ASV’s convention.

```python
class Operation:
    params = [choices, sizes]

    def meter_for(self, a, b):
        return choose_meter(a, b)

    def time_op(self, a, b):
        return operation(a, b)
```

**pytest-benchmark.** Select the meter on the benchx fixture using live fixtures or parameters. The choice applies to `benchmark(foo)` and `benchmark.pedantic(...)`. The target below takes no arguments.

```python
def test_operation(benchmark, a, b):
    foo = prepare(a, b)
    benchmark.meter = choose_meter(a, b)
    benchmark(foo)
```

These are proposed benchx interfaces. ASV and pytest supply benchmark definitions and setup conventions. Pyperf drives timing for all three adapters.

## 7. Timing semantics

### 7.1 The shared loop

The worker resolves the meter once per case, including in workers used for calibration. It binds the arguments of the target and selects the loop before timing. Calibration, warmup and measurement use the same completion boundary.

For a positive loop count the synchronized path is equivalent to the following, with GC handling and the single-call optimization omitted.

```python
sync = meter.sync

def run(loops):
    calls = range(loops - 1)
    start = timer()
    for _ in calls:
        sync(foo())
    value = foo()
    sync(value)
    elapsed = timer() - start
    run.last = value
    return elapsed
```

The last wait is inside the measured interval even when `loops == 1`. Intermediate results can be released after each wait. Saving the final value after the clock stops lets the pytest fixture return it without an extra invocation. Where setup and teardown are isolated for each call, the adapter waits before teardown and sums only the measured intervals. A synchronized case requires an elapsed-time clock. A process CPU clock would miss time spent waiting.

### 7.2 Calibration and observations

The [pyperf callback](https://pyperf.readthedocs.io/en/stable/api.html#pyperf.Runner.bench_time_func) returns total seconds. Pyperf can increase `loops` until the sample is long enough. With `inner_loops=1`, it reports `elapsed / loops` once per measured sample. Increasing the loop count changes the sample duration while preserving a wait after each invocation. The adapter uses the normalized value directly.

The observation includes the cost of the Python loop and any explicit wait. The suite completes outstanding input preparation before timing. Otherwise the first wait can include setup work. Benchx adds no implicit device-wide barrier at the start of a sample.

## 8. Result contract

### 8.1 What one result records

Each successful case produces one `wall-time` result per attempt. Pyperf workers are observation groups within that attempt. They must agree on the effective strategy and meter name. A disagreement is a mapping error because one result cannot describe two protocols.

| Field | Meaning |
|---|---|
| `coordinates.protocol.timer` | Elapsed-time clock used for the measurement |
| `coordinates.protocol.synchronization` | Frequency of waits added by the harness |
| `provenance.info.meter_name` | Stable name of the selected meter, omitted when none was selected |
| `coordinates.protocol.calibration` | Requested rule for choosing the loop count |
| Structured observation | Normalized value, worker group and ordinal |
| `procedure` | Realized calibration, warmup counts and the common inner iteration count when available |

The synchronization change preserves the adapter’s reporting of iteration counts. When counts vary, each sample must remain associated with its worker’s count. As described in [Harness adapter §§4.4 and 6.8](harness-adapter.md), warmups and calibration passes contribute no measured observations. A failed selection or wait produces an error result with its reason. A failure before selection gives no evidence that the case ran with `none`.

The [Parquet mapping §2](measurement-result-parquet.md) already carries protocol and provenance information as open JSON objects. No new top-level field or storage column is needed.

### 8.2 Frequency, scope and provenance

| Strategy | Meaning |
|---|---|
| `none` | The harness adds no wait. The function may wait internally. |
| `per-call` | The harness waits after each invocation, including the last. |
| `per-batch` | The harness waits once for a group of invocations. Reserved for other producers or future work. |

The Python adapters emit only `none` and `per-call` in this proposal. An existing `XPBenchmark` wrapper that waits internally (§4.3) records `none` if benchx adds no wait.

The [result schema §4.2 and Appendix B](benchmark-result-schema.md) place measurement settings in protocol. Appendix B currently illustrates `synchronization` with `stream` and `device`. Those values describe scope. This proposal changes the recommended vocabulary to frequency because frequency determines whether calls can overlap.

The meter name identifies the implementation for audit. Renaming a meter alone leaves series identity unchanged. This choice has a limitation. A stream wait and a device wait can both be `per-call` and include different amounts of work. The initial protocol makes no claim that their scopes are equivalent. If a suite deliberately varies the completion scope, it should expose that choice as a workload parameter. A future protocol could record scope independently.

### 8.3 Existing and imported results

Version the adapter mappings under [Harness adapter §2](harness-adapter.md). New successful results from these adapters carry the strategy explicitly. Stored results remain immutable.

| Existing evidence | Interpretation at comparison time |
|---|---|
| Explicit `none`, `per-call` or `per-batch` | Use the recorded frequency |
| Missing field from a producer and mapping version known to predate harness-added waits | Interpret as `none` for the frequency check |
| Missing field from any other producer | Frequency unknown |
| `stream`, `device` or an unrecognized value | Preserve the value. Frequency unknown unless the producer documents a mapping. |

Unknown frequency grants no compatibility exception. Existing exact matches still follow the ordinary comparison rules. Adding an explicit field can start a new historical series even when an older mapping is known to imply `none`.

## 9. Comparison semantics

### 9.1 Series identity and eligibility

Under [result schema §4.3](benchmark-result-schema.md), the default identity policy matches the full protocol. Changing the synchronization strategy therefore starts a new historical series. History and explicit selectors retain their existing same-series requirements.

[Comparator §§2.3 and 3](comparator.md) and [result schema §5.5](benchmark-result-schema.md) currently require the matched protocol fields to agree in run mode. This design proposes one exception for the `variants`, `revisions` and `environments` profiles. **A pair may differ in synchronization frequency if either side is `none`.** The table covers the synchronization check only.

| Baseline / contender | `none` | `per-call` | `per-batch` |
|---|---|---|---|
| `none` | Allow | Allow | Allow |
| `per-call` | Allow | Allow | Refuse |
| `per-batch` | Allow | Refuse | Allow |

Compatibility is non-transitive. A shared `none` baseline can be compared separately with two accelerator results. It cannot make a `per-call` result compatible with a `per-batch` result. Equality of fingerprints cannot express this relation.

### 9.2 Applying the rule

1. Form a candidate comparison for the selected sides of a workload and quantity before rejecting differences in synchronization frequency. Retain the original projected fingerprints. Each side must have a consistent strategy across its successful attempts.
2. Check the two strategies directly. A `per-call` versus `per-batch` mismatch leaves that unit without a verdict. Report both values and continue with unrelated units.
3. For an allowed pair, waive only the difference in `protocol.synchronization`. Preserve the usual checks on the timer, GC policy, benchmark version, workload parameters, environment, attempt status and experimental layout.
4. Keep both strategies visible in the comparison evidence. When the sides share no projected series, omit the optional common `series` field and retain the input references as specified in [Comparator §5](comparator.md).

The changed run profiles need new versions. The storage identity policy stays unchanged. Permission to compare says nothing about whether an asynchronous operation with `none` has completed.

### 9.3 Worked example · NumPy and JAX

A suite compares squaring an array with NumPy and JAX for two input sizes. It prepares the arrays and completes any compilation and warmup outside the timed work. In this pyperf example, `inputs` holds the ready arrays keyed by library and size.

```python
def bench_square(lib, n):
    x = inputs[lib, n]
    return x * x


def choose_meter(lib, n):
    return {"numpy": None, "jax": "bx:jax"}[lib]


bench_square.params = [["numpy", "jax"], [1024, 4096]]
bench_square.param_names = ["lib", "n"]
bench_square.meter_for = choose_meter
```

The selector receives both values. It only needs the library for this operation. For `n = 4096`, suppose two measured samples give the following illustrative values.

| Side | Timed work per call | Total / calls | Observation | Strategy | Meter name |
|---|---|---|---|---|---|
| NumPy | Return the computed array | 12 ms / 1,000 | 12 µs | `none` | Omitted |
| JAX | Return an array and wait for it | 15 ms / 500 | 30 µs | `per-call` | `bx:jax` |

A `variants` comparison varying `lib` evaluates each size separately. Provided the other matched facts and run invariants agree, the comparison can use both sides. The different calibrated loop counts describe how each sample was collected and do not split the comparison. The differing strategies appear in the evidence. Each library keeps its own history. The two samples illustrate normalization only and establish no performance verdict.

## 10. Component boundaries

| Owner | Responsibility |
|---|---|
| Benchmark author | Choose the workload and meter, prepare inputs and establish the desired warmup state |
| Meter | Wait for the chosen result, stream or device |
| Shared timing loop | Place each wait and read the elapsed-time clock |
| Adapter | Resolve the case’s choice in the worker, translate observations and record the protocol and provenance |
| Runner | Control resource availability and process settings within its authority |
| Comparator | Check the requested pair and explain any refusal |

[Benchmark environments §§2.1 and 5.5](benchmark-environments.md) assign device synchronization to the harness. [Runner §5](runner.md), [Runner schema §4.1](runner-schema.md) and [System decomposition §3.3](system-decomposition.md) also describe runner enforcement. The proposed boundary lets the runner restrict visible devices while the suite selects a completion primitive for each case. The runner needs no knowledge of the array library.

**Related decision on `accel.sync`.** The runner schema lists `events` and `device-sync` as enforceable modes. Neither specifies a frequency, and a single process-wide mode cannot express the NumPy/JAX example. [Prototype design §3](prototype-design.md) defers environment-policy enforcement. This proposal adds no runner switch. Before enabling that policy, the runner design should decide whether to retire `accel.sync` or define a constraint the harness can verify. An unsupported enforcement request must remain visible as a refusal.

**Companion changes on adoption.** Update the result schema’s recommended vocabulary and comparison profiles, the comparator’s unit and eligibility rules, and the prototype’s description of run mode. Document worker agreement and the CuPy terminology in the adapter guide. Align the runner, environment and decomposition documents on who selects and invokes a wait.

## 11. Optional future work

Both extensions are unscheduled.

### 11.1 Fixed-batch throughput

If benchx adds throughput, fix the batch size independently of pyperf calibration. Submit a batch and wait for **all** its results. Waiting for the last result suffices only when its completion guarantees that all earlier work is done. A value-based wait can take the collection of results, which increases peak memory use. A fixed size bounds how many results must be retained.

| Parameter | Per-call latency | Fixed-batch throughput |
|---|---|---|
| `loops` | Calls per sample | Batches per sample |
| `inner_loops` | 1 | Fixed batch size, `B` |
| Seconds per operation | `elapsed / loops` | `elapsed / (loops * B)` |
| Reciprocal | Serial completion rate | Completed operations/s at batch size `B` |

For the example in §3, 32 batches of 32 calls completing in 128 ms yield 125 µs per operation. The benchmark implements the inner batch. Pyperf receives `inner_loops=32` for normalization and can lengthen the sample by increasing `loops` without changing how many calls are submitted between waits. A future result would record the batch size with `per-batch`. This proposal exposes no batch setting.

### 11.2 Separate host and device measurements

CuPy-style measurements require a host clock at return and events on each participating device. A callback runs repeatedly during calibration, warmup and measurement. Assigning `run.host_time` and `run.gpu_time` on each invocation would retain only the last values and lose their correspondence with the measured observations.

A future design would preserve one observation per retained sample and quantity, with matching worker groups and ordinals. Under [result schema §§4.5 and 5.3](benchmark-result-schema.md), these would be sibling results sharing an `attempt_key`, with resource selection identifying the device where appropriate. It would also need to account for the cost of recording events and specify how observations within a sample are combined. The synchronized wall interval remains independently useful because the two timelines can overlap (§2).
