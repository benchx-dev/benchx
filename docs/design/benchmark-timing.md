# Benchmark timing and device synchronization

**Status** — Draft for review

**Companion documents** — [Benchmark result schema](benchmark-result-schema.md),
[Harness adapter](harness-adapter.md),
[Benchmark environments](benchmark-environments.md), [Runner](runner.md) and
[Comparator](comparator.md)

## 1. Purpose and scope

How long does a caller wait for a usable result? NumPy may finish before the Python
call returns. JAX may return a handle while a device keeps working. Stopping at return
can reward the implementation that leaves more work outstanding.

In the [Array API user story](../user_stories/array-api-and-accelerators.md), one
benchmark varies library, device, inputs and execution mode. For each combination,
the author can choose a *meter* that waits for completion after every call, including
the last. The function under test stays unchanged.

Pyperf drives the shared loop in the pyperf, ASV and pytest-benchmark adapters.
It measures **mean wall time per call**. With a meter, this is serial latency through
the chosen wait. By default, timing ends at return, which measures completion only for
synchronous work. Throughput and separate host and device measurements are unscheduled
extensions (§11).

## 2. Quantities and measurement boundaries

For one call to `foo()`, imagine reading the host clock at three points. The caller
starts the call at `start`, gets the return value at `returned` and finishes waiting
for the result at `ready`.

```mermaid
---
config:
  theme: neutral
  gantt:
    useWidth: 680
    leftPadding: 60
    barHeight: 26
    fontSize: 14
    sectionFontSize: 14
---
gantt
    accTitle: One call with a per-call wait
    accDescr: The host returns at 3 ms and waits until 5 ms. GPU events span 1 to 5 ms.
    dateFormat x
    axisFormat %-L ms
    todayMarker off
    section Host
    foo() · 3 ms           :call, 0, 3ms
    Wait · 2 ms            :wait, after call, 2ms
    section GPU
    Event interval · 4 ms  :gpu, 1, 4ms
    section Total
    Start to ready · 5 ms  :wall, 0, 5ms
```

The host returns at 3 ms and waits another 2 ms. The GPU interval runs from 1 to 5 ms,
overlapping the host call by 2 ms. **The caller waits 5 ms in total.** Adding the
host and GPU intervals gives 7 ms and counts the overlap twice. Taking their maximum
gives 4 ms and misses the first millisecond.

| Quantity | Measurement | Interpretation |
|---|---|---|
| `wall-time` with a per-call wait | `ready - start` | Elapsed time the caller pays, including dispatch, any blocking inside the function and the explicit wait. |
| `host-time` | `returned - start` | Elapsed time inside the host call. It can include allocation, compilation, transfers, descheduling and internal waits. Dispatch is only one possible component. |
| `cpu-time` | Difference between process CPU clock readings | CPU execution charged to the process. Sleeping while a device works costs little CPU time. Several active CPU threads can accumulate more CPU time than elapsed wall time. |
| `gpu-time` | Elapsed time between two device events | An interval on a device timeline. Its coverage depends on the streams and dependencies between the events. It may include idle gaps. |
| Time in the explicit wait | `ready - returned` | Remaining work visible at return plus the overhead of waiting. Work that finished before return does not contribute to this interval. |

The diagram shows the boundaries for one call. When calls share setup, benchx can
time the group with two clock reads and still wait after every call.

Each observation averages a group of calls, so benchx records **`wall-time` in
seconds**. The [result schema, Appendix A](benchmark-result-schema.md) uses `latency`
for individual requests. A median of pyperf observations summarizes mean call times.
Those means cannot recover individual-call p99 latency.

Here `host-time` describes the interval through return. For asynchronous work it can
include backpressure from earlier submissions.

## 3. Latency and throughput

**Serial latency** measures time to completion for one operation before starting the
next. **Throughput** counts completed operations per elapsed second under a specified
workload. Several operations in flight can overlap work and share the cost of a wait.

Suppose each call takes 1 ms when run serially, yielding 1,000 operations/s. Submitting
32 calls before waiting might finish in 4 ms, yielding 8,000 operations/s. The average
cost is 125 µs per operation even if no result was ready that quickly.

Both examples can use two clock reads. Waiting after every call measures mean serial
latency. Waiting once for the group measures amortized cost at that batch size.

## 4. Prior art

Two questions connect these timers to §3. **Can the next call start before this one
finishes?** And **does the clock include the wait?** CuPy illustrates why both matter.
It waits between repetitions but stops its host clock before the wait.

| Harness and stable release | Timed interval | Interpretation for asynchronous work |
|---|---|---|
| [CuPy 14.3.0](https://github.com/cupy/cupy/releases/tag/v14.3.0) · [`cupyx.profiler.benchmark`](https://github.com/cupy/cupy/blob/v14.3.0/cupyx/profiler/_time.py#L164-L234) | Host call through return and a separate event interval per device | Two per-call measurements. Neither directly gives caller latency through the wait or sustained throughput. |
| [PyTorch 2.16.0](https://github.com/pytorch/pytorch/releases/tag/v2.16.0) · [`torch.utils.benchmark.Timer`](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/timer.py#L17-L20) | [Block duration](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/timer.py#L305-L381) including the final wait, [divided by the statement count](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/common.py#L105-L112) | Amortized cost when calls overlap. Its reciprocal gives throughput at that block size. |
| [SciPy 1.18.1](https://github.com/scipy/scipy/releases/tag/v1.18.1) · [`XPBenchmark`](https://github.com/scipy/scipy/blob/v1.18.1/benchmarks/benchmarks/common.py#L160-L254) with [ASV Runner 0.3.2](https://github.com/airspeed-velocity/asv_runner/releases/tag/v0.3.2) | [Time per benchmark method](https://github.com/airspeed-velocity/asv_runner/blob/v0.3.2/asv_runner/benchmarks/time.py#L213-L246), including waits inside `self.func` | Mean serial latency when the method makes one synchronized call, including method overhead. |
| Proposed benchx loop with a meter | Wall time through a wait after every call, divided by the call count | Mean serial latency even when one sample contains many calls. |

### 4.1 CuPy records two timelines

CuPy creates event pairs per device, warms up and drains the participating streams.
For each repetition it does three things.

1. Record a start event on each selected device’s current stream.
2. Read `perf_counter()`, call the function once and read `perf_counter()` again.
3. Record the end events, wait for them and read the elapsed device intervals.

In the example from §2, the [host clock][cupy] would give 3 ms in `cpu_times` and
the device events 4 ms in `gpu_times`. The 2 ms wait keeps repetitions from running
ahead. Neither series reports the caller’s 5 ms latency. Taking the reciprocal of
either duration would miss part of the repetition.

[cupy]: https://docs.cupy.dev/en/v14.3.0/user_guide/performance.html#benchmarking

Work on another stream needs a dependency linking it to the events. Intervals on
different devices can overlap. See §10.1 for the correction to the
[adapter guide §6.3](harness-adapter.md).

### 4.2 PyTorch brackets a block

The default timer for Python statements synchronizes the available accelerator before
reading the host clock. The initial wait falls outside the interval and the final wait
falls inside it. A custom timer can change these boundaries.

`blocked_autorange` chooses a block size to amortize timer overhead. `Measurement.times`
divides each duration by `number_per_run`. Suppose a block contains the 32 independent
calls from §3 and takes 4 ms including the final wait. PyTorch reports 125 µs per
statement. Its reciprocal is 8,000 operations/s **at that block size**. Changing the
block size can change how much work overlaps.

With one call per block the result approximates synchronized latency. If the statement
itself waits after every call, even a large block measures mean serial latency.

### 4.3 SciPy puts completion inside the callable

SciPy’s ASV base class `XPBenchmark` selects the namespace and device during setup.
It can wrap `self.func`, which the benchmark author calls inside a timed method.

| Case | What happens after the operation returns |
|---|---|
| NumPy or Torch on CPU | The original function returns normally. |
| Torch on CUDA | The wrapper calls `torch.cuda.synchronize()`. |
| JAX | The wrapper calls `jax.block_until_ready(result)`, including for a JIT-compiled function when enabled. |
| CuPy | The wrapper waits on the current stream. |
| Dask | The wrapper computes the result and returns the materialized value. |

With the default wall clock, ASV divides elapsed time by the number of method calls.
Suppose each method calls the synchronized `self.func` once. In §3’s serial example,
32 calls take 32 ms, giving **1 ms per call**. The wrapper and other timed method
work count toward that time. The wait inside each call prevents overlap even when
ASV groups many calls into a sample. Benchx with a meter uses the same boundary.

The subclass can prepare inputs with `self.synchronize` and warm the function during
setup. Code that bypasses `self.func` also bypasses its wait. A suite using the
wrappers should leave the benchx meter unset to avoid waiting twice. Replacing a
result, as in the Dask example, belongs to the workload.

## 5. Design principles

Resolve the meter once per case in each worker. Keep the wait inside the loop and the
selection outside it. Preserve the target’s signature and return value. The default
path adds no call or conditional per iteration. A failed wait invalidates the case.

## 6. Meters

### 6.1 Interface and selection

A meter exposes a stable, nonempty string `name` and a method `sync(value)` that waits
for completion. The loop passes the target’s original result, including `None`, and
ignores the method’s return value. A device or stream meter can ignore its argument.

| Choice | Example | Effect |
|---|---|---|
| No declaration or explicit `None` | `None` | Leave the timing loop unchanged. |
| Registered name | `"bx:jax"` | Look up a meter by name in the worker. |
| Meter object | `CuPyStreamMeter()` (§6.2) | Use the supplied instance. |

All built-ins work by name alone. The suite places its arrays. The meter uses the
library’s defaults and leaves placement unchanged.

| Built-in meter | What each call waits for |
|---|---|
| [`bx:jax`][jax] | The returned array leaves, wherever JAX placed them. |
| `bx:cupy` | Work on the current device’s current stream, captured when the worker resolves the meter. To include other streams, the captured stream must wait for them. |
| [`bx:torch-cuda`][torch] | All streams on the current CUDA device, using `torch.cuda.synchronize()`. |

[jax]: https://docs.jax.dev/en/latest/_autosummary/jax.block_until_ready.html

[torch]: https://docs.pytorch.org/docs/stable/generated/torch.cuda.synchronize.html

**Naming configurable meters.** Benchx compares names as opaque strings. It does not
store constructor options. Use distinct names for different scopes or mechanisms so
history and warnings can distinguish them. Record resource changes separately.

| Change | Meter name | Where the difference appears |
|---|---|---|
| Wait for one CUDA stream or the whole device | `lab:cuda-stream` and `lab:cuda-device` | `coordinates.protocol.meter` |
| Apply the same device wait on GPU 0 or GPU 1 | `bx:torch-cuda` for both | `coordinates.resource_selection` (§9.5) |

### 6.2 Custom meters

**Custom registration example.** The proposed built-in `bx:cupy` needs no registration.
Here a suite implements the same stream wait to illustrate how to register its own
meter as `lab:cupy-stream`. Benchx reserves `bx:` for built-ins.

```python
class CuPyStreamMeter:
    name = "lab:cupy-stream"

    def __init__(self):
        import cupy
        self.stream = cupy.cuda.get_current_stream()

    def sync(self, value):
        self.stream.synchronize()


def benchx_register_meters(registry):
    registry.register(CuPyStreamMeter())
```

To use this example, put the hook in the benchmark module and set
`benchmark.meter = "lab:cupy-stream"` before the pytest call in §6.3. The worker calls the hook once
to resolve the custom name in the case’s registry. Duplicate or unknown names fail
before timing. Passing `CuPyStreamMeter()` directly bypasses registration.

### 6.3 Authoring a benchmark

> **Return the result for a value-based wait.** With `bx:jax`, return the array or
> collection whose completion matters. Discarding it can leave the benchmark timing
> only dispatch even when the strategy says `per-call`. A device-wide wait can accept
> `None`. Stress this distinction in author documentation.

| Body of an ASV `time_matmul` method | What the JAX meter receives |
|---|---|
| `self.x @ self.y` | `None`. The method discarded the result, so the meter has no handle for the multiplication. |
| `return self.x @ self.y` | The array whose readiness the meter can await. |

The pyperf and ASV examples share a suite-defined mapping and a table of ready arrays
`inputs[lib, n]`. The suite chooses the parameter names.

**pyperf.** Set `bench_square.meter` for a fixed choice. For a choice that varies by
case, `meter_for` receives the benchmark’s positional parameters.

```python
meters = {"numpy": None, "jax.numpy": "bx:jax"}


def bench_square(lib, n):
    x = inputs[lib, n]
    return x * x


bench_square.params = [list(meters), [1024, 4096]]
bench_square.param_names = ["lib", "n"]
bench_square.meter_for = lambda lib, n: meters[lib]
```

**ASV.** The benchmark can set `self.meter` during setup.

```python
class Square:
    params = [list(meters), [1024, 4096]]

    def setup(self, lib, n):
        self.x = inputs[lib, n]
        self.meter = meters[lib]

    def time_square(self, lib, n):
        return self.x * self.x
```

After initial setup, use the first declaration on the timed method, instance or
module, in that order. At one level choose either `meter` or `meter_for`. Explicit
`None` disables an inherited meter. A bound `meter_for` can use prepared state.
It receives only the declared parameters. Cached setup data goes to the benchmark.

**pytest-benchmark.** A suite may use different parameter names for the same
operation. The target arguments become available when the test calls
`benchmark(fn, *args, **kwargs)`. Select from those values once per worker,
before constructing the timing callback. Never call the target to discover a meter.

The adapter supplies an empty `benchx_meter_defaults` fixture. The suite can
override it in `conftest.py`. Search two levels in order.

1. Attributes explicitly assigned on `benchmark` by the test or its fixtures.
2. Attributes of the object returned by `benchx_meter_defaults`.

Stop at the first level declaring `meter` or `meter_for`. Both at that level
are an error. Explicit `meter = None` suppresses a suite selector. A callable
`meter_for(args, kwargs)` receives the positional tuple and keyword dictionary,
including any target keywords named `meter` or `meter_for`. Its result is final,
including `None`. Without a declaration the worker uses ordinary timing.

For example, a suite using array-api-compat can select by device for Torch
inputs. The suite owns this dependency and keeps the selected CUDA device current.

```python
from types import SimpleNamespace

import array_api_compat as apc
import pytest


def torch_meter(args, kwargs):
    xs = [x for x in (*args, *kwargs.values()) if apc.is_array_api_obj(x)]
    xp = apc.array_namespace(*xs, use_compat=False) if xs else None
    if xp is None or not apc.is_torch_namespace(xp):
        raise ValueError("set benchmark.meter explicitly")
    devices = [apc.device(x) for x in xs]
    if all(d.type == "cpu" for d in devices):
        return None
    if all(d.type == "cuda" and d.index == xp.cuda.current_device() for d in devices):
        return "bx:torch-cuda"
    raise ValueError("unsupported or mixed devices")


@pytest.fixture
def benchx_meter_defaults():
    return SimpleNamespace(meter_for=torch_meter)
```

Alternatively, the [array fixture](../benchx.md#timing-asynchronous-work)
provided by `benchx.pytest` recognizes direct inputs from already loaded
libraries without an array dependency. Both approaches leave placement to
the test. A scalar-only GPU generator or work on another stream may require
an explicit override.

The first use freezes both attributes. With `pedantic`, select from fixed
arguments before setup. If setup is present without fixed inputs, a selector
would see no data. Require a fixed choice (including `None`) in that case.
This avoids extra setup calls and changing meters between iterations.

## 7. Timing semantics

### 7.1 The shared loop

After binding arguments, the worker derives the strategy from the resolved meter.
No meter means `none`. Every selected meter means `per-call`. Calibration, warmup
and measurement all use the same wait placement.

For positive `loops`, the synchronized path reduces to this code, omitting GC handling
and the single-call optimization.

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

Even with `loops == 1`, the final wait precedes the closing clock read. Intermediate
results can be released after each wait. Saving the final value lets pytest return it
without another invocation. With per-call setup and teardown, time each call and wait
together, then tear down. Sum only the timed intervals.

### 7.2 Clock and calibration

**ASV timers.** Use the author’s timer, defaulting to `time.perf_counter`. Benchx
accepts the same timers with or without a meter. It records the actual timer in
`protocol.timer`, using `perf_counter` for the default and a module-qualified name
for a custom callable.

The author is responsible for choosing a clock that measures elapsed wall time in
seconds. A CPU clock can omit time spent waiting even when the wait runs inside the
timed interval.

The [pyperf callback][pyperf] returns total seconds. Pyperf can increase `loops` until
the sample is long enough. With `inner_loops=1`, it reports `elapsed / loops` once per
measured sample. Increasing the loop count preserves the selected strategy. The adapter
uses the normalized value directly.

[pyperf]: https://pyperf.readthedocs.io/en/stable/api.html#pyperf.Runner.bench_time_func

The observation includes the cost of the Python loop and any explicit wait. The suite
completes outstanding input preparation before timing. Otherwise the first wait can
include setup work. Benchx adds no implicit device-wide barrier at the start of a sample.

## 8. Result contract

### 8.1 What one result records

For each successful attempt, record the actual clock and derived frequency in
`coordinates.protocol`. Include the resolved meter name for `per-call` and omit it for
`none`. Workers contributing to one result must agree on these fields. A disagreement
is a mapping error. A failure before selection gives no evidence of `none`.

See the [result schema](benchmark-result-schema.md) §4.2 and Appendix B for placement
and the [adapter guide](harness-adapter.md) §§4.4 and 6.8 for worker groups.

A Torch CUDA case using the default clock records the following protocol fragment.

```json
{
  "timer": "perf_counter",
  "synchronization": "per-call",
  "meter": "bx:torch-cuda"
}
```

The [Parquet mapping §2](measurement-result-parquet.md) already carries the protocol as
an open JSON object. No new top-level field or storage column is needed.

### 8.2 When, what and how to synchronize

| Question | Meaning | Examples | Owner and result representation |
|---|---|---|---|
| **When do we wait?** | Frequency | `none`, `per-call`, `per-batch` | The timing loop places the waits. The adapter records `coordinates.protocol.synchronization`. |
| **What must be complete?** | Scope | The returned array leaves, work on one stream, work on a selected device | The meter defines the completion boundary. This proposal adds no separate scope field. |
| **How do we wait?** | Mechanism | `jax.block_until_ready(value)`, waiting for a recorded CUDA event, `torch.cuda.synchronize()` | The meter implements the wait. The adapter records the meter’s stable name in `coordinates.protocol.meter`. |

The frequency describes waits added by the harness. A self-synchronizing `XPBenchmark`
wrapper with no meter records `none`. The three adapters emit only `none` and `per-call`.
Other producers can report `per-batch` for a wait after a group of calls.

### 8.3 Existing and imported results

Version the adapter mappings. Interpret missing frequency as `none` only when the
producer and mapping version establish that the harness added no wait. A missing meter
name alone proves nothing about frequency. Earlier `stream` and `device` values describe
scope. Unless the producer documents a mapping, such values and other unknown frequencies
retain exact-match semantics. Stored results remain immutable.

## 9. Comparison semantics

### 9.1 Two projections of the same results

The [result schema §5.5](benchmark-result-schema.md) defines the projection roles.
Default history matches frequency, meter name and resource selection. Changing any
one starts a new series. History and explicit selectors still require the same series.

The `variants`, `revisions` and `environments` projections ignore those three fields
when grouping candidates. Keep the values for the guard (§9.2) and warnings (§9.3).
Other checks, including clock and benchmark version, still apply.

### 9.2 The eligibility guard

Before pooling successful attempts, [comparator §3](comparator.md) requires one
frequency per side and checks the pair with `compatible-synchronization`. A `none`
baseline can be compared separately with `per-call` and `per-batch`. Comparing the
latter two always fails for that unit, even with a common baseline.

### 9.3 Warnings within a comparison unit

Warn once if an eligible unit uses more than one meter choice across both sides and
all rounds. A then B versus B then A warrants a warning even though the sets match.
Count `none` as one choice. Leave unknown legacy names uncounted. Warn separately for
different resource selections (§9.5). Show both as prominently as dirty-tree
warnings. Both preserve the verdict and `local_only`. See [comparator §5](comparator.md).

### 9.4 Worked example · NumPy and JAX

In the pyperf example in §6.3, the suite prepares and warms up the arrays outside
the timed work. Varying `lib` gives one comparison unit per size. For `n = 4096`,
consider two sample totals.

| Side | Timed work per call | Total / calls | Observation | Strategy | Meter name |
|---|---|---|---|---|---|
| NumPy | Return the computed array | 12 ms / 1,000 | 12 µs | `none` | Omitted |
| JAX | Return an array and wait for it | 15 ms / 500 | 30 µs | `per-call` | `bx:jax` |

The guard accepts this pair. The comparator warns about the different meters. If
only JAX reports a GPU, it also warns about resources and shows NumPy’s selection as
“unreported”. Loop counts affect normalization only. These samples illustrate the
arithmetic and establish no performance verdict.

### 9.5 Worked example · Comparing two GPUs

Both GPUs are visible on one host. The suite makes each card current in turn for
input allocation and timing. Both cases use `bx:torch-cuda` unchanged. A `variants`
comparison varies `device`.

| Fact | Baseline | Contender |
|---|---|---|
| Workload parameter `device` | `cuda:0` | `cuda:1` |
| `coordinates.resource_selection` | `{"gpu_index": 0}` | `{"gpu_index": 1}` |
| `protocol.synchronization` | `per-call` | `per-call` |
| `protocol.meter` | `bx:torch-cuda` | `bx:torch-cuda` |

The workload parameter defines the sides. Resource metadata alone cannot do that,
but it preserves separate histories. With one meter there is only a device warning.

> **Different devices for matmul.** The baseline used GPU 0 and the contender used GPU 1.
> The measured difference may reflect the hardware.

The same warning applies when a card change could confound a revision comparison.

## 10. Component boundaries

| Owner | Responsibility |
|---|---|
| Benchmark author | Choose the workload and meter, prepare inputs and establish the desired warmup state |
| Meter | Wait for the chosen result, stream or device |
| Shared timing loop | Place each wait and read the elapsed-time clock |
| Adapter | Resolve the case’s choice in the worker, translate observations and record both frequency and meter name in protocol |
| Runner | Verify requested hardware and constrain which devices the launched process can see |
| Comparator | Group candidates by run-profile projection, enforce the frequency guard, warn about meter and resource differences and explain any refusal |

### Decisions requiring review

| Decision | Consequence |
|---|---|
| Put the resolved meter name in protocol (§8) | Changing the wait can start a new historical series even when its frequency stays the same. |
| Change the run projections together with the eligibility guard (§9) | Allow comparisons across meters and selected devices with prominent warnings. Always refuse `per-call` against `per-batch`. |
| Record the actual ASV timer (§7.2) | Trust the author to supply elapsed seconds. The adapter currently reports `perf_counter` even for custom clocks. |
| Keep waits in the harness (§10) | Track the proposed retirement of the runner’s `accel.sync` check in the consistency sweep (§10.1). |

### 10.1 Follow-ups for the design-document consistency sweep

Track these six items separately from meter support. The ASV clock decision remains
part of the timing design (§7.2).

1. **Resource selection.** In the [harness adapter](harness-adapter.md) §3, specify
   which evidence takes precedence when launch context and per-case device information
   differ. Visibility alone cannot establish which device a case used.
2. **CuPy clocks (adapter §6.3).** Map `cpu_times` to host wall time through return.
   Distinguish it from process CPU time and the device interval in `gpu_times`.
3. **pyperf workers (adapter §6.8).** Version the mapping for frequency and meter name.
   Require workers contributing to one result to agree on both fields. Document how
   to read older results with missing fields (§8.3).
4. **Policy vocabulary.** In the [runner schema](runner-schema.md) §§4.1–4.2, review
   retiring `accel.sync` while retaining `gpu.device` for visibility. Never infer a
   frequency from `events` or `device-sync`. An unsupported enforcement request fails
   the order. A meter failure fails the case.
5. **Policy examples (runner schema §7).** Check `laptop-default@1.0.0` and
   `tuned-node@1.0.0` along with the orders that reference them. If the check is
   retired, publish new versions and preserve the original bodies and hashes for replay.
6. **Component boundaries.** Align the [runner](runner.md),
   [environment guide](benchmark-environments.md) and
   [system decomposition](system-decomposition.md) on who controls device visibility
   at launch and who waits for completion per case. Keep the scope consistent with
   [prototype design §3](prototype-design.md), which defers policy enforcement.

## 11. Optional future work

Both extensions are unscheduled.

### 11.1 Fixed-batch throughput

Fix batch size independently of pyperf calibration. Submit a batch and wait for
**all** its results. Waiting for the last suffices only if its completion guarantees
all earlier work is done. A value-based wait may need to retain the whole collection.
Batch size then bounds the number of live results.

| Parameter | Per-call latency | Fixed-batch throughput |
|---|---|---|
| `loops` | Calls per sample | Batches per sample |
| `inner_loops` | 1 | Fixed batch size, `B` |
| Seconds per operation | `elapsed / loops` | `elapsed / (loops * B)` |
| Reciprocal | Serial completion rate | Completed operations/s at batch size `B` |

In §3, 32 batches of 32 calls taking 128 ms yield 125 µs per operation. The benchmark
runs the inner batch. Pyperf uses `inner_loops=32` for normalization and can increase
`loops` without changing the number of calls between waits. A future result would
record batch size alongside `per-batch`. This proposal exposes no batch setting.

### 11.2 Separate host and device measurements

CuPy-style measurements need a host clock at return and events on each device.
Overwriting `run.host_time` and `run.gpu_time` during calibration, warmup and measurement
retains only the last values and loses their pairing with the measured samples.

Preserve one observation per retained sample and quantity with matching worker groups
and ordinals. Under [result schema §§4.5 and 5.3](benchmark-result-schema.md), sibling
results share an `attempt_key`. Resource selection identifies the device. A future
design must specify how to combine readings within a sample and account for event
overhead. Overlap still makes the synchronized wall interval useful in its own right.
