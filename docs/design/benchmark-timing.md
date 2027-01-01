# Benchmark timing, JIT warm-up, and device synchronization

**Status** — Draft for review. The three Python adapters already support per-call
waits. This draft proposes a `warmup_calls` attribute on meters, an optional
`sync` callable, and a suite default for pyperf.

**Companion documents** — [Benchmark result schema](benchmark-result-schema.md),
[Harness adapter](harness-adapter.md),
[Benchmark environments](benchmark-environments.md), [Runner](runner.md), and
[Comparator](comparator.md)

## 1. Purpose and scope

**How long does a caller wait for a usable result?** NumPy may finish before
the Python call returns. JAX may return an array while the device is still
working. To measure serial latency, the [timing loop](#5-the-timing-loop)
waits for each result before starting the next call or stopping the clock.

The pyperf, ASV, and pytest-benchmark adapters share this loop. Pyperf reports
**mean wall time per call** for each batch. By default, each worker makes
one untimed call before its first batch, and timing ends at return. The
[warm-up](#52-untimed-warm-up) can trigger just-in-time (JIT) compilation
before calibration. The [meter](#6-the-meter-contract) specifies the count
and any wait.

In the [Array API user story](../user_stories/array-api-and-accelerators.md),
the same benchmark body works across libraries, devices, and execution modes.
The suite chooses a meter for each case. Google Benchmark is outside this
design. Throughput and separate host and device measurements are unscheduled
extensions (§11).

## 2. Quantities and measurement boundaries

**When should we stop the clock?** An asynchronous call can return before
its result is ready. If the caller needs the result immediately, the wait
is part of the latency.

Suppose a function takes 3 ms to queue a chain of matrix products on a
GPU. The GPU starts the first product while the host queues the rest.
When the function returns, the caller still has 2 ms to wait.

To measure device time, a profiler queues a *start event* before the first
product and an *end event* after the last. The GPU timestamps these
markers as it reaches them, here at 1 ms and 5 ms.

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
    accTitle: One asynchronous call and the wait for its result
    accDescr: Python queues matrix products from 0 to 3 ms, then waits for the result until 5 ms. The GPU reaches the start event at 1 ms and the end event at 5 ms.
    dateFormat x
    axisFormat %-L ms
    todayMarker off
    section Host
    Queue matrix products · 3 ms  :call, 0, 3ms
    Wait for result · 2 ms        :wait, after call, 2ms
    section GPU
    Start event                   :milestone, first, 1, 0ms
    Matrix products · 4 ms        :gpu, after first, 4ms
    End event                     :milestone, last, after gpu, 0ms
    section Total
    Wall time · 5 ms              :wall, 0, 5ms
```

**The caller spends 5 ms in total**, 3 ms in the call and 2 ms waiting.
Adding the 3 ms call to the 4 ms between events counts the overlap twice.
Taking the longer interval misses the first millisecond.

| Quantity | Interval | Measurement |
|---|---|---|
| `wall-time` with a per-call wait | 0–5 ms | From the start of the call until the wait ends. |
| `host-time` | 0–3 ms | From the start of the call until it returns. Can include dispatch, allocation, compilation, transfers, descheduling, and internal waits. |
| Explicit wait | 3–5 ms | Time the caller spends waiting after return, including synchronization overhead. |
| `gpu-time` | 1–5 ms | Device time between events, including any idle gaps. The streams and their dependencies determine which work the events cover. |
| `cpu-time` | Not shown | Difference between process CPU clock readings. Sleeping costs little CPU time. Several active threads can accumulate more CPU time than elapsed wall time. |

Each observation records the mean **`wall-time` in seconds per call** over
a batch. The [result schema, Appendix A](benchmark-result-schema.md) uses
`latency` for individual requests. A median of batch means cannot recover
individual-call p99 latency.

## 3. Latency and throughput

**Latency** is the time from the start of a call until its result is ready.
**Throughput** counts how many results become available per second.

Consider two independent calls to the function in [§2](#2-quantities-and-measurement-boundaries).
Each queues a chain of matrix products. If we wait for the first result,
the GPU sits idle from 5 to 6 ms while the host queues the next chain.

If we start the second call as soon as the first returns at 3 ms, the GPU
can run the chains back to back, from 1 to 5 ms and from 5 to 9 ms.

| Two calls | Wait after each | Wait after both |
|---|---|---|
| Calls start | 0 and 5 ms | 0 and 3 ms |
| Calls return | 3 and 8 ms | 3 and 6 ms |
| Results ready | 5 and 10 ms | 5 and 9 ms |
| Throughput | 200 results/s | ≈ 222 results/s |

In both runs, we read the clock before the first call and again when
both results are ready. Dividing 10 ms by two gives the **mean serial
latency** of 5 ms. Dividing 9 ms by two gives the **amortized cost** of
4.5 ms per call at this batch size.

Throughput improves even though the first result still takes 5 ms and
the second takes 6 ms (9 ms − 3 ms).

## 4. Prior art

**What would each harness report for the matrix products in §§2–3?**
The answer depends on when the second call starts and when the clock
stops. Assume the same timings on one GPU stream and negligible harness
overhead.

| Harness | Timed interval | What the result means |
|---|---|---|
| [CuPy](https://github.com/cupy/cupy/releases/tag/v14.3.0) profiler | Host (0–3 ms), GPU events (1–5 ms) | **3 ms** host time and **4 ms** device time per call |
| [PyTorch](https://github.com/pytorch/pytorch/releases/tag/v2.16.0) `Timer` | Two calls and one final wait (0–9 ms) | **4.5 ms** amortized cost per statement |
| SciPy's [`XPBenchmark`][xpbenchmark] with [ASV Runner](https://github.com/airspeed-velocity/asv_runner/releases/tag/v0.3.2) | One method call including the wait in `self.func` (0–5 ms) | **5 ms** serial latency for one wrapped call |
| [Benchx](#5-the-timing-loop) with a per-call wait | Both calls and both waits (0–10 ms) | **5 ms** mean serial latency |
| Benchx without a meter | Both calls without a wait (0–6 ms) | **3 ms** mean host time per call |

CuPy and benchx without a meter both report **3 ms** of host time per
call. CuPy waits until 5 ms to start the second call. Benchx starts it
at 3 ms and stops the clock at 6 ms. The second result is ready at 9 ms,
so dividing two calls by 6 ms would overstate throughput.

### 4.1 CuPy records two timelines

[`cupyx.profiler.benchmark`](https://github.com/cupy/cupy/blob/v14.3.0/cupyx/profiler/_time.py#L164-L234)
creates event pairs per device, warms up, and drains the participating
streams. For each repetition it does three things.

1. Record a start event on each selected device's current stream.
2. Read `perf_counter()`, call the function once, and read `perf_counter()` again.
3. Record the end events, wait for them, and read the elapsed device intervals.

CuPy follows the “wait after each” schedule in §3. The [host clock][cupy]
covers 0–3 ms and 5–8 ms (`cpu_times`), excluding each 2 ms wait.
The GPU events span 1–5 ms and 6–10 ms (`gpu_times`), missing the first
millisecond of each call. Neither interval captures the full 5 ms latency.
Taking either reciprocal would overstate the rate of 200 results/s.

[cupy]: https://docs.cupy.dev/en/v14.3.0/user_guide/performance.html#benchmarking

Work on another stream needs a dependency linking it to the events. Intervals on
different devices can overlap. See §10.1 for the correction to the
[adapter guide §6.3](harness-adapter.md).

### 4.2 PyTorch brackets a block

For Python statements, [`torch.utils.benchmark.Timer`](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/timer.py#L17-L20)
defaults to synchronizing the accelerator before each host clock reading.
The initial wait falls outside the timed interval and the final wait
falls inside it. A custom timer can change these boundaries.

With one asynchronous call per statement, [`timer.timeit(number=2)`](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/timer.py#L259-L273)
follows the “wait after both” schedule in §3. The second call returns at
6 ms, but the timer waits until 9 ms. [`Measurement.times`](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/common.py#L105-L112)
divides the 9 ms block duration by `number_per_run` (2), giving 4.5 ms
per statement. The reciprocal gives throughput at that block size,
about 222 results/s.

[`blocked_autorange`](https://github.com/pytorch/pytorch/blob/v2.16.0/torch/utils/benchmark/utils/timer.py#L305-L381)
chooses a block size to amortize timer overhead. Changing the size can
change how much work overlaps. With one call per block, or a wait in
every statement, the timer measures the 5 ms serial latency from §2.

### 4.3 SciPy's `XPBenchmark` base class

During setup, [`XPBenchmark`][xpbenchmark] can wrap `self.func` to wait for
the JAX result, the current CuPy stream, or the CUDA device for Torch.
When it applies `jax.jit`, it sets `self.warmup` so the subclass can call
`self.func` during setup.

ASV Runner [times the whole benchmark method](https://github.com/airspeed-velocity/asv_runner/blob/v0.3.2/asv_runner/benchmarks/time.py#L213-L246).
Suppose the method calls `self.func` once with the CuPy backend. The
function in §2 returns at 3 ms, but the wrapper waits for the stream and
returns at 5 ms. Calling the underlying function directly would bypass
the wait and give 3 ms.

[xpbenchmark]: https://github.com/scipy/scipy/blob/e4e854eaa8f18d807cd3496028e257e36caa93cc/benchmarks/benchmarks/common.py#L22-L254

## 5. The timing loop

Pyperf runs benchmarks in worker processes. In each worker, the benchx
adapter supplies a function that times one **batch**, a group of calls
to the same benchmark.

### 5.1 Timing a batch

Take the two calls in [§3](#3-latency-and-throughput). To measure latency,
start the clock before the first call, wait for its result before starting
the second, and wait for the second result before stopping the clock.
The batch takes 10 ms, giving a mean serial latency of **5 ms**.

Waiting after every call is **per-call synchronization** (`per-call`).
Benchx uses this schedule whenever it adds a wait, as does the
[`XPBenchmark` wrapper](#43-scipys-xpbenchmark-base-class).

Waiting once for all results at the end is **per-batch synchronization**
(`per-batch`). Calls can overlap, as in [PyTorch's block timer](#42-pytorch-brackets-a-block).
The same two calls take 9 ms, or **4.5 ms** amortized per call. Benchx
has no per-batch mode ([§11.1](#111-fixed-batch-throughput)).

Let `foo()` be the benchmark with its arguments bound. In our example,
it queues one chain of matrix products and returns while the GPU is
still working. A [meter](#6-the-meter-contract) tells benchx how to wait
for the result. Here its `sync(value)` function waits for the chain to
finish.

The adapter calls `benchx_params.timed_loop` to build `run`, the
[timing function it passes to pyperf][pyperf]. Pyperf calls `run(loops)`
with the batch size, a positive integer. The function returns elapsed
seconds to pyperf and saves the last result in `run.last` for pytest.
In this sketch, `timer()` reads the wall clock in seconds.

```python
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

In our example, `run(2)` returns `0.010` seconds. Pyperf counts one
operation per call (`inner_loops=1`), so it divides by two to get
`0.005` seconds per call. Each retained batch gives one observation,
including loop overhead and any waits.

Handling the last call separately lets the loop release intermediate
results and lets pytest return the final value without calling `foo` again.
For `loops == 1`, only the last call runs. The sketch omits garbage
collection handling and the single-call optimization.

Before timing, `timed_loop` checks the meter's `sync` attribute. With
`sync=None`, it builds a loop that adds **no wait** (`none`), even if
`foo()` itself waits. That loop calls `foo()` directly, with no extra
call or conditional per iteration.

[pyperf]: https://pyperf.readthedocs.io/en/stable/api.html#pyperf.Runner.bench_time_func

### 5.2 Untimed warm-up

The first call may compile code for a particular shape, dtype, and device.
To trigger compilation before timing, the proposed `prepare` helper makes
`meter.warmup_calls` untimed calls to the same `foo` the worker will time.
**The default is one untimed call, with or without a wait.**

**The benchx adapter calls `prepare` once per case in each pyperf worker**,
including calibration workers. The pyperf manager starts the workers and
never calls `prepare`.

For fixed arguments, the adapter binds `foo` and resolves the meter, then
runs these lines in the worker. Here `case` is the benchmark case name
and `runner` is a `pyperf.Runner`.

```python
prepare(foo, meter)
run = benchx_params.timed_loop(foo, meter=meter)
runner.bench_time_func(case, run)
```

Pyperf calls [`run(loops)`](#51-timing-a-batch) for each timed batch.
The adapter never repeats `prepare` between batches. For ASV and pytest
benchmarks with setup hooks, the adapter also manages
[setup and teardown](#71-setup-and-teardown) around the untimed calls.

During warm-up, `prepare` applies the same per-call wait as the timed loop.

```python
def prepare(foo, meter):
    sync = meter.sync
    for _ in range(meter.warmup_calls):
        value = foo()
        if sync is not None:
            sync(value)
        del value
```

`prepare` discards each result after any wait. It produces no observations
and never sets `run.last`. Pyperf [times its own warm-up batches](#72-clock-and-calibration)
and excludes them from the statistics. Setting `--warmups 0` leaves
`meter.warmup_calls` unchanged.

Extra calls can mutate inputs, advance a random number generator, or populate
caches. Set `warmup_calls=0` to skip preparation while keeping any wait.
A fixed count cannot guarantee steady state, and zero cannot guarantee a
cold start.

## 6. The `Meter` contract

A meter sets the warm-up count and optionally supplies a function to wait
for one result. The [timing loop](#51-timing-a-batch) decides when to wait.
Each worker resolves and validates the meter once per case before calling
the benchmark. It applies the defaults below for omitted attributes.

| Meter attribute and default | Contract |
|---|---|
| `warmup_calls = 1` | Untimed calls per worker. A nonnegative integer, excluding booleans. |
| `sync = None` | Either `None` or a callable `sync(value)` that waits for one result. |
| `name` | Stable, nonempty string required for registered meters and meters with a wait. |

Both the untimed and timed loops pass the original result, including
`None`, to `sync` when present. They ignore its return value. A failed
wait invalidates the case. Work that replaces a result, such as
materializing a Dask array, belongs in the benchmark.

The suite places the arrays and finishes preparing inputs before timing.
Benchx adds no initial barrier, so the first wait can include unfinished
setup work. If the function already waits (§4.3), `sync=None` avoids a
second wait. If setup also warms up the function, use `Meter(warmup_calls=0)`.

### 6.1 Selecting a meter

Set `meter` for a fixed choice or define `meter_for` to choose for each
case. Either can supply a registered name, a meter instance, or `None`.

```python
bench_jax.meter = "bx:jax"
```

With this declaration, each worker calls `bench_jax` once with the case's
actual arguments and waits for the JAX result before timing. It then
waits after each timed call, including the last.

The plain `Meter()` has `warmup_calls=1` and `sync=None`. All predefined
`bx:` meters use the same warm-up count. The proposed constructors let
a suite override the count for one instance.

| Declaration or selector result | Untimed calls | Wait after each untimed and timed call |
|---|---:|---|
| No declaration, `None`, or `Meter()` | 1 | None |
| `"bx:jax"` or `JaxMeter()` | 1 | [`jax.block_until_ready(value)`][jax] waits for the array leaves of the result on their devices. |
| `"bx:cupy"` or `CuPyMeter()` | 1 | Work on the current device's current stream, captured when the worker resolves the meter. Link other streams to it if their work must finish too. |
| `"bx:torch-cuda"` or `TorchCudaMeter()` | 1 | [`torch.cuda.synchronize()`][torch] waits for all streams on the current CUDA device. |
| `JaxMeter(warmup_calls=2)` | 2 | JAX result |
| `TorchCudaMeter(warmup_calls=0)` | 0 | Current CUDA device |
| `Meter(warmup_calls=2)` | 2 | None |
| `Meter(warmup_calls=0)` | 0 | None |

[jax]: https://docs.jax.dev/en/latest/_autosummary/jax.block_until_ready.html
[torch]: https://docs.pytorch.org/docs/stable/generated/torch.cuda.synchronize.html

An explicit count always wins, including zero. For example, a function
compiled with `torch.compile` on CPU may need two warm-up calls without a
wait. An eager CUDA operation may need a wait with no warm-up.

The worker uses the first level declaring either `meter` or `meter_for`
(§6.3). Declaring both at that level is an error. A local `meter = None`
or a selector returning `None` replaces any inherited meter with `Meter()`,
so the worker makes one untimed call and adds no wait.

### 6.2 Custom meters

Pass an instance directly or register it by name in the benchmark module.
Benchx reserves `bx:` for built-ins. This example uses the same stream wait
as `bx:cupy` and requests two warm-up calls.

```python
class CuPyStreamMeter:
    name = "lab:cupy-stream"

    def __init__(self, *, warmup_calls=1):
        import cupy
        self.stream = cupy.cuda.get_current_stream()
        self.warmup_calls = warmup_calls

    def sync(self, value):
        self.stream.synchronize()


def benchx_register_meters(registry):
    registry.register(CuPyStreamMeter(warmup_calls=2))
```

In a pytest test, set `benchmark.meter = "lab:cupy-stream"` before calling
`benchmark(...)`. The worker calls the hook once to resolve the name in the
case's registry. Duplicate or unknown names fail before warm-up. Built-ins
and direct instances bypass registration.

Existing custom meters with `name` and `sync(value)` can omit `warmup_calls`.
The worker then applies the same default of one call. Set `warmup_calls = 0`
to preserve their previous behavior.

Benchx treats names as opaque strings and records the effective warm-up
count separately. Other constructor options are private to the meter.
Give different completion boundaries distinct names, such as `lab:cuda-stream`
and `lab:cuda-device`. The same wait on GPU 0 and GPU 1 keeps the same name.
Record the device in `coordinates.resource_selection` (§9.5).

### 6.3 Authoring a benchmark

**Return the result for a value-based wait.** An ASV method that just evaluates
`self.x @ self.y` passes `None` to the JAX meter. Use `return self.x @ self.y`
so the meter can wait for the multiplication. Stream and device meters can
ignore the result. The same rules apply to untimed calls.

The pyperf and ASV examples share the mapping `meters` and a table of ready
arrays `inputs[lib, n]`. Both NumPy and JAX get one untimed call by default.
Only JAX needs an explicit wait (§9.4).

**pyperf.** The worker checks the function before the proposed module default
(§6.4). A selector receives the live positional parameters in declaration order.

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

After initial setup, search the timed method, instance, and module in that order.
A bound `meter_for` can use prepared state. It receives only the declared
parameters. Cached setup data goes to the benchmark.

**pytest-benchmark.** When the test calls `benchmark(fn, *args, **kwargs)`,
check attributes set on `benchmark` first, then the object returned by the
`benchx_meter_defaults` fixture. The adapter supplies an empty default that
the suite can override in `conftest.py`.

The selector `meter_for(args, kwargs)` receives the positional tuple and
keyword dictionary. Never invoke the target to discover a meter. Pass all
keywords through unchanged, even `meter`, `meter_for`, and `warmup_calls`.

For example, a suite using array-api-compat can warm up once on either
Torch device and wait only on CUDA. The suite owns this dependency and
keeps the selected CUDA device current.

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

The [array fixture](../benchx.md#timing-asynchronous-work) in `benchx.pytest`
recognizes direct inputs from already loaded libraries without an array
dependency. It selects `None` for NumPy and CPU Torch and a predefined meter
for JAX, CuPy, and CUDA Torch. All get one untimed call. Both approaches
leave placement to the test. A scalar-only GPU generator or work on another
stream may require an explicit override.

The first use freezes `benchmark.meter` and `benchmark.meter_for`. With
`pedantic`, select from fixed arguments before setup. If setup is present
without fixed inputs, a selector would see no data. Require a fixed choice
(including `None`) in that case. This avoids extra setup calls and changing
meters between iterations.

### 6.4 One declaration for three adapters

A distance benchmark varies `backend` and `size`. This suite chooses two
warm-up calls for every backend. Define the selector once in `meters.py`
and return a configured instance for each case.

```python
def cdist_meter(backend, size):
    meter_class = {
        "numpy": Meter,
        "torch:cpu": Meter,
        "torch:cuda": TorchCudaMeter,
        "jax.numpy:cpu": JaxMeter,
        "jax.numpy:cuda": JaxMeter,
        "cupy": CuPyMeter,
    }[backend]
    return meter_class(warmup_calls=2)
```

| Adapter | Suite declaration |
|---|---|
| ASV | Use `from meters import cdist_meter as meter_for` at module level. |
| pyperf | Set `benchx_meter_defaults = SimpleNamespace(meter_for=cdist_meter)` at module level. |
| pytest-benchmark | Have the `benchx_meter_defaults(backend, size)` fixture return `SimpleNamespace(meter=cdist_meter(backend, size))`. |

Import `SimpleNamespace` from `types`. The pytest fixture uses the case
parameters to make a fixed choice. The test gets the final measured result.

```python
distances = benchmark(fn, a, b, xp)
```

## 7. Setup, clocks, and calibration

### 7.1 Setup and teardown

The adapter resolves the meter once per case in each worker. Keep the same
meter through warm-up, calibration, and measurement in that worker.
Use the same argument binding rules, shapes, dtypes, device, and execution
context for preparation and timing. If setup replaces a handle, the meter
must use the active handle when it waits.

| Adapter | Scope of the untimed calls |
|---|---|
| pyperf | Select the parameter combination. Use the same bound call for preparation and timing. |
| ASV, `setup_scope="call"` (default) | Reuse the initial setup for the first call. Tear down and set up again between calls. |
| ASV, `setup_scope="sample"` | Treat all warm-up calls as one untimed sample sharing the initial setup. |
| pytest-benchmark | Resolve in `Fixture._start`. With `pedantic` hooks, run setup, call, wait if selected, and tear down for each untimed call. |

Finish the wait before releasing the result and leaving its setup scope.
On failure, clean up and propagate the error or skip before recording any
values. With per-call setup, time each measured call and wait together, then
tear down. Sum only the timed intervals.

For ASV with setup hooks, give the first timed batch fresh state after a
positive warm-up count. With zero, the initial setup serves the first timed
call. Never repeat `setup_cache` for warm-up.

For pytest's pedantic mode, finish preparation before the outer calibration
clock starts. That clock includes setup and teardown to bound calibration
cost. Retained values exclude both.

The meter supplies `warmup_calls`. If the work order leaves pyperf warm-up
unspecified, the ASV adapter discards one batch unless `warmup_time = 0`.
The pytest-benchmark adapter continues to ignore `warmup_rounds`. Neither
setting changes the meter's count.

### 7.2 Clock and calibration

**Clock.** Use `time.perf_counter` by default. For ASV, use the author's
timer with or without a wait. Record `perf_counter` or the custom callable's
module-qualified name in `protocol.timer`. The author must supply elapsed
wall time in seconds. A CPU clock can miss time spent waiting.

**Calibration.** With adaptive loops, pyperf first runs a separate worker
to find a batch size that meets the minimum duration. A slow compilation can
affect that choice before any measurement worker starts. The compiled code
may also be local to that process. Prepare each calibration, recalibration,
and measurement worker independently, even with a fixed loop count. Discovery,
collection, and the pyperf manager never warm the target.

**What pyperf discards.** Pyperf's [own warm-ups][warmups] are **timed
batches** in each measurement worker. Pyperf saves each as
`[loops, seconds_per_call]` in `runs[].warmups`. Only the subsequent
`runs[].values` enter the statistics and become benchx observations. The
calibration run also stores its trials under `warmups` and has no retained
values.

[warmups]: https://pyperf.readthedocs.io/en/stable/run_benchmark.html#runs-values-warmups-outer-and-inner-loops

Suppose each call takes 1 ms and the first spends an extra 50 ms filling a
cache. With `warmup_calls=0`, the first timed batch of 100 calls averages
1.5 ms per call. Discarding that value leaves the cache full. Subsequent
batches average 1 ms per call. With the default `warmup_calls=1`, the
untimed call fills the cache and even the first timed batch averages 1 ms.

**Fixed-loop example.** Take one measurement worker with `"bx:jax"` and
`--loops 100 --warmups 1 --values 3`. All timed batches use the same
loop (§5), with a wait after every call.

| Phase | Calls | Clock | Result |
|---|---:|---|---|
| Benchx preparation | 1 | Off | No values |
| Pyperf warm-up | 1 × 100 | On | One discarded value |
| Measurement | 3 × 100 | On | Three observations, each a mean over 100 calls |

The worker calls the target 401 times and waits 401 times. With no meter
declaration it still calls the target 401 times, with no explicit waits.
Only the last 300 calls contribute to the observations.

Setting `--warmups 0` removes the middle batch. Setting `warmup_calls=0`
removes the untimed call. The JAX worker still waits after every remaining call.

## 8. Result contract

### 8.1 What one result records

Each worker reports `benchx_timer`, `benchx_synchronization`, and the proposed
`benchx_warmup_calls` in pyperf metadata. Report the meter's effective count,
including defaults and explicit zeros. Include `benchx_meter` only for
`per-call`. Workers contributing observations to one result must agree on
the clock, frequency, meter name, and count. Missing or invalid required
metadata under the new mapping, or disagreement between workers, is an
`adapter.mapping-failed` error. A failure before selection gives no
evidence of `none` or zero calls.

Record the timer, synchronization, and warm-up settings in
`coordinates.protocol`. Keep the two warm-up settings and the observed count
distinct.

| Field | What it counts | Example in §7.2 |
|---|---|---:|
| `coordinates.protocol.warmup_calls` | Untimed target calls per worker. Record the default of one and all other positive counts. Omit at zero. | 1 |
| `coordinates.protocol.warmup.n_warmup` | Pyperf values to discard per measurement worker in count mode. An explicit `precision.warmup.n_warmup` overrides the adapter default. | 1 |
| `procedure.warmups_performed` | Pyperf warm-up values actually discarded, summed over workers with retained values. Exclude calibration runs and untimed calls. | 1 |

Record the number of loop calibration runs, if any, in `procedure.calibration_runs`.
See the [result schema](benchmark-result-schema.md) §4.2 and Appendix B for placement
and the [adapter guide](harness-adapter.md) §§4.4 and 6.8 for worker groups.

This protocol fragment describes the Torch CUDA case in §6.4.

```json
{
  "timer": "perf_counter",
  "synchronization": "per-call",
  "meter": "bx:torch-cuda",
  "warmup_calls": 2
}
```

The corresponding Torch CPU case still warms up.

```json
{
  "timer": "perf_counter",
  "synchronization": "none",
  "warmup_calls": 2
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

The frequency describes waits added by the harness. The three adapters record
`per-call` when `meter.sync is not None`. With `sync=None`, record `none`
and omit `protocol.meter`, even if the meter requests warm-up calls or the
benchmark itself waits (§4.3). Other producers can report `per-batch` for a
wait after a group of calls.

### 8.3 Existing and imported results

Version the adapter mappings. The new default adds `warmup_calls=1` even
when the suite declares no meter. This starts a new series relative to
older results without that field. Never apply the new default retroactively.
An explicit zero preserves the previous protocol by omitting the field.
Absence says nothing about calls a suite may have made in its own setup.

Interpret missing frequency as `none` only when the producer and mapping version
establish that the harness added no wait. A missing meter name alone proves
nothing about frequency. Earlier `stream` and `device` values describe scope.
Unless the producer documents a mapping, such values and other unknown
frequencies retain exact-match semantics. Stored results remain immutable.

## 9. Comparison semantics

### 9.1 Two projections of the same results

The [result schema §5.5](benchmark-result-schema.md) defines the projection roles.
Default history matches the warm-up count, frequency, meter name, and resource
selection. Changing any one starts a new series. History and explicit selectors
still require the same series.

The `variants`, `revisions`, and `environments` projections ignore frequency, meter
name, and resource selection when grouping candidates. Keep these values for the
guard (§9.2) and warnings (§9.3). **The warm-up count still has to match.**
Different counts among successful attempts fail `sides-agree` for that unit,
even when the meters are compatible. Clock and benchmark version checks still apply.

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

In §6.3, `None` for NumPy and `"bx:jax"` for JAX both give one untimed
call per worker. Only JAX waits explicitly. Setting `warmup_calls=0` on
just one side would fail `sides-agree`. Varying `lib` gives one comparison
unit per size. For `n = 4096`, consider two sample totals.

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
| `protocol.warmup_calls` | `1` | `1` |

The workload parameter defines the sides. Resource metadata alone cannot do that,
but it preserves separate histories. With one meter there is only a device warning.

> **Different devices for matmul.** The baseline used GPU 0 and the contender used GPU 1.
> The measured difference may reflect the hardware.

The same warning applies when a card change could confound a revision comparison.

## 10. Component boundaries

| Owner | Responsibility |
|---|---|
| Benchmark author | Choose the workload, prepare inputs, and select a meter for each case |
| Meter | Specify `warmup_calls` and supply an optional `sync` callable |
| Shared worker code | Implement `prepare` for untimed calls and `timed_loop` for timed batches. Place each wait and read the clock around timed work. |
| Adapter | Bind the target, manage setup and cleanup, and resolve the meter. Call [`prepare`](#52-untimed-warm-up) before passing the timing callback to pyperf. Translate observations and record the timing protocol. |
| Runner | Verify requested hardware and constrain which devices the launched process can see |
| Comparator | Group candidates by run-profile projection, enforce the frequency guard, warn about meter and resource differences and explain any refusal |

### Decisions requiring review

| Decision | Consequence |
|---|---|
| Make `warmup_calls` a meter attribute (§6) | Every case defaults to one untimed call per worker, with or without a wait. A suite can override the count per instance, including setting it to zero. |
| Match `warmup_calls` as a protocol field (§9.1) | Comparisons require equal preparation counts even when the backends need different waits. |
| Put the resolved meter name in protocol (§8) | Changing the wait can start a new historical series even when its frequency stays the same. |
| Change the run projections together with the eligibility guard (§9) | Allow comparisons across meters and selected devices with prominent warnings. Always refuse `per-call` against `per-batch`. |
| Record the actual ASV timer (§7.2) | Trust the author to supply elapsed seconds, including for custom clocks. |
| Keep waits in the harness (§10) | Track the proposed retirement of the runner’s `accel.sync` check in the consistency sweep (§10.1). |

### 10.1 Follow-ups for the design-document consistency sweep

Track these six items separately from meter support. The ASV clock decision remains
part of the timing design (§7.2).

1. **Resource selection.** In the [harness adapter](harness-adapter.md) §3, specify
   which evidence takes precedence when launch context and per-case device information
   differ. Visibility alone cannot establish which device a case used.
2. **CuPy clocks (adapter §6.3).** Map `cpu_times` to host wall time through return.
   Distinguish it from process CPU time and the device interval in `gpu_times`.
3. **pyperf workers (adapter §6.8).** Document worker agreement, version the mapping
   for timing fields including `warmup_calls`, and explain how to read older
   results (§8). Add the count to the result schema's Appendix B alongside
   `protocol.warmup`.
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

Ten batches like the one in §3 take 90 ms for 20 calls, or 4.5 ms per call. The
benchmark runs each two-call batch. Pyperf uses `inner_loops=2` for normalization
and can increase `loops` without changing the number of calls between waits. A future
result would record batch size alongside `per-batch`. This proposal exposes no batch
setting.

### 11.2 Separate host and device measurements

CuPy-style measurements need a host clock at return and events on each device.
Overwriting `run.host_time` and `run.gpu_time` during calibration, pyperf warm-up,
and measurement retains only the last values and loses their pairing with the
measured samples.

Preserve one observation per retained sample and quantity with matching worker groups
and ordinals. Under [result schema §§4.5 and 5.3](benchmark-result-schema.md), sibling
results share an `attempt_key`. Resource selection identifies the device. A future
design must specify how to combine readings within a sample and account for event
overhead. Overlap still makes the synchronized wall interval useful in its own right.
