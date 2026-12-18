# Benchmark timing and device synchronization

**Status** — Draft for review

**Companion documents** — [Benchmark result schema](benchmark-result-schema.md), [Harness adapter](harness-adapter.md), [Benchmark environments](benchmark-environments.md) and [Comparator](comparator.md)

## 1. Goal

When comparing the same operation across array libraries, a contributor wants to know how long a caller waits for a usable result. A NumPy call may have finished by the time it returns. A JAX call may have returned a handle to work still running on a device. Timing both up to the Python return can reward the implementation that leaves more work outstanding.

The [Array API and accelerators user story](../user_stories/array-api-and-accelerators.md) describes the problem. A suite can vary the library, device, input and execution mode within one benchmark. It needs to choose how to wait for each combination without changing the function under test.

**Decision proposed for the Python adapters.** Keep measuring one quantity, `wall-time`, in seconds per call. By default benchx adds no wait. A benchmark can select a meter that waits for every call to complete, including the last. This measures end-to-end latency at the completion boundary the author chose. Recording the boundary makes the result interpretable.

## 2. What the clocks measure

Consider one call to `foo()`. On the host, read an elapsed-time clock immediately before the call, at return, and after waiting for the result. Call these readings `start`, `returned` and `ready`. They illustrate the boundaries. The usual benchx loop needs only two clock reads for a group of calls.

| Quantity | Measurement | Interpretation |
|---|---|---|
| `wall-time` with a per-call wait | `ready - start` | Elapsed time the caller pays, including dispatch, any blocking inside the function and the explicit wait. |
| `host-time` | `returned - start` | Elapsed time inside the host call. It can include allocation, compilation, transfers, descheduling and internal waits. Dispatch is only one possible component. |
| `cpu-time` | Difference between process CPU clock readings | CPU execution charged to the process. Sleeping while a device works costs little CPU time. Several active CPU threads can accumulate more CPU time than elapsed wall time. |
| `gpu-time` | Elapsed time between two device events | An interval on a device timeline. Its coverage depends on the streams and dependencies between the events. It may include idle gaps. |
| Time in the explicit wait | `ready - returned` | Remaining work visible at return plus the overhead of waiting. Work that finished before return does not contribute to this interval. |

Host and device work can overlap. Suppose the host returns after 3 ms, the device runs from 1 to 5 ms, and the wait returns at 5 ms. Host time is 3 ms, the device interval is 4 ms and end-to-end latency is 5 ms. Adding the first two gives 7 ms and double-counts the overlap. Taking their maximum gives 4 ms and misses the first millisecond.

Here `host-time` is a descriptive name for a timing boundary. The [result schema, Appendix A](benchmark-result-schema.md) uses `cpu-time` for process CPU time. This proposal adds no new quantity. With no meter, the existing wall clock stops at return and measures whatever completion the target itself guarantees.

## 3. Latency and throughput

**Latency** asks how long one operation takes to reach its completion boundary. For serial latency, wait for that boundary before submitting the next operation. **Throughput** counts completed operations per elapsed second under a specified workload. Allowing several operations in flight can overlap work and amortize synchronization. It also changes the workload.

For example, one call may take 1 ms when each call waits for completion. That is a serial rate of 1,000 operations/s. A group of 32 calls submitted before waiting might complete in 4 ms. That is 8,000 operations/s, or 125 µs of elapsed time per operation on average. No individual result need have been ready in 125 µs.

The number of clock reads and the number of waits are independent. Timing 32 calls with two host clock reads still measures mean serial latency if each call waits. Moving the wait outside those 32 calls changes the interpretation even if the arithmetic is identical.

## 4. How existing harnesses time the same operation

| Harness | Where it waits | What the reported number means |
|---|---|---|
| CuPy `cupyx.profiler.benchmark` | After each measured invocation, after the host timer stops | Paired host-call duration and event interval per selected device |
| PyTorch `torch.utils.benchmark.Timer` | At timer reads around a block, with the default accelerator-aware timer | Block wall time divided by the number of statements |
| SciPy `XPBenchmark` under ASV | Inside the callable for backends that require a wait | Time of the benchmark method, including the wrapped call and its wait |
| Proposed benchx meter | After each invocation, before the next invocation or the final clock read | Mean synchronized wall time per call within a sample |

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

## 5. Proposed design

### 5.1 A named meter for each workload

The suite chooses **how to wait**. The shared loop decides **when to wait**. A meter has a stable `name` and a method `sync(value)`. The method must wait for the intended work, and the loop ignores its return value. The function under test keeps its original signature.

Resolve the choice once per case in each worker, before timing. Use the actual parameter values. A suite can make the decision depend on an entire combination, a prepared fixture or a device selected in setup. No parameter name has special meaning. A fixed declaration covers the simple case.

| Adapter | Fixed or per-case choice |
|---|---|
| pyperf | Set `bench_op.meter` or attach `bench_op.meter_for`, called with the same positional parameters as the benchmark. |
| ASV | Declare a meter or a bound `meter_for(self, *params)` method. Only declared parameters follow `self`. |
| pytest-benchmark | Assign `benchmark.meter` in the test using its live fixtures and parameters before calling `benchmark(foo)` or `benchmark.pedantic(...)`. |

A choice can be `None`, a meter object, a registered name, or a name with options. For example, a suite might choose `None` for NumPy, `"bx:jax"` for JAX and `("bx:torch-cuda", {"device": "cuda:1"})` for one Torch workload. The `bx:` prefix belongs to benchx. A suite can register its own objects and factories through the module hook `benchx_register_meters(registry)`. Workers build the registry locally so they can resolve names even when they start in a fresh Python process.

Prefer a separate meter for each completion primitive. This lets a suite reuse the same JAX meter across many workloads and select a device for Torch during setup. A single meter that branches on the result on every call would add work inside the timed interval. It would also have to infer the device even when the function returns `None`.

A [JAX wait](https://docs.jax.dev/en/latest/_autosummary/jax.block_until_ready.html) covers the returned array leaves. If the function discards them, the meter cannot recover them. A [Torch device wait](https://docs.pytorch.org/docs/stable/generated/torch.cuda.synchronize.html) can include unrelated work on other streams of that device. The author chooses the boundary and finishes any setup work that should be excluded. A requested meter that cannot run fails the case.

### 5.2 One elapsed value per sample

The following is the conceptual synchronized path for a positive loop count. The actual loop retains the final return value for pytest-benchmark and discards intermediate results.

```python
start = timer()
for _ in range(loops):
    sync(foo())
elapsed = timer() - start
```

The final wait precedes the final clock read. The [pyperf callback](https://pyperf.readthedocs.io/en/stable/api.html#pyperf.Runner.bench_time_func) returns total seconds. Pyperf chooses the loop count during calibration and divides by it to produce one sample. Changing the loop count changes how long the sample takes while keeping one call in flight at a time. Where the adapter isolates setup and teardown for each call, it sums only the timed intervals.

A sample is a **mean across calls**. A median of those samples summarizes mean call times. Individual-call p99 latency cannot be recovered from them.

Adding CuPy-style observations would require more than storing `run.host_time` and `run.gpu_time`. A callback runs repeatedly during calibration, warmup and measurement. Two mutable attributes would retain only the last invocation. A future design would need to associate host and device observations with the same retained sample, identify the device and account for the cost of recording events. This proposal keeps only the elapsed wall time.

### 5.3 Results and comparisons

Write `coordinates.protocol.synchronization` on new measurements. This refines the non-normative examples in [Appendix B](benchmark-result-schema.md), which currently describe scope with `stream` and `device`. Those labels alone cannot tell us when a wait occurred. Record the meter’s name in `provenance.info.meter_name` when present. Its name is for audit and does not determine compatibility.

| Strategy | Meaning | Compatible strategies |
|---|---|---|
| `none` | The harness adds no wait. The function may wait internally. | All three |
| `per-call` | Wait after each call. | `none`, `per-call` |
| `per-batch` | Wait once for a group of calls. Reserved for other producers or future work. | `none`, `per-batch` |

The [comparator](comparator.md) must check each requested pair. A synchronous CPU baseline may be compared with either of two accelerator results. Those two results cannot be compared to each other if one uses `per-call` and the other `per-batch`. Keep both strategies visible in mixed comparisons. All other comparison rules still apply. In particular, permission to compare does not guarantee that an asynchronous case with `none` finished its work.

## 6. Optional, unscheduled enhancement · Fixed-batch throughput

If benchx adds throughput, fix the batch size independently of pyperf calibration. Submit a batch and wait for **all** its results. Waiting for the last result suffices only when its completion guarantees that all earlier work is done. A value-based wait can take the collection of results, which increases peak memory use. A fixed size bounds how many results must be retained.

| Parameter | Per-call latency | Fixed-batch throughput |
|---|---|---|
| `loops` | Calls per sample | Batches per sample |
| `inner_loops` | 1 | Fixed batch size, `B` |
| Seconds per operation | `elapsed / loops` | `elapsed / (loops * B)` |
| Reciprocal | Serial completion rate | Completed operations/s at batch size `B` |

For the example in §3, 32 batches of 32 calls completing in 128 ms yield 125 µs per operation. The benchmark implements the inner batch. Pyperf receives `inner_loops=32` for normalization and can lengthen the sample by increasing `loops` without changing how many calls are submitted between waits. A future result would record the batch size with `per-batch`. This proposal exposes no batch setting.
