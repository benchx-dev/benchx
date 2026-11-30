## UC-01: Run a single parametrized benchmark

| | |
|---|---|
| **Status** | executable |
| **Owner** | |
| **Last updated** | 2026-11-30 |
| **Related** |  |

### 1. Summary

A contributor runs a single parametrized benchmark in a fixed environment.
The benchmark parametrization is problem-dependent: when developing an algorithm
which involves linear algebra, they verify scaling of the run time versus matrix size;
when developing an array-agnostic variant of a routine, they compare performance
for varying array providers.


### 2. Motivation

In this use case, there is no comparison across history, build or runtime environments
or machines: the benchmark contains itself all necessary information via its parametrization.

There can be one or multiple parameters (problem size, execution mode, array provider);
the benchmark may report one or multiple measurements (CPU time, peak memory).


### 3. Actors and trigger

- **Actor:** contributor on a laptop 
- **Trigger:** a manually typed command
- **Frequency:** on demand


### 4. Executable workflow

```python hidden
import sys

sys.path.insert(0, str(REPO_ROOT / "tools"))
import uc_fixtures as fx

fx.new_repo(SCRATCH, "uc01-clean", {"mod.py": fx.PARAMETRIZED_MOD})
```

Run every declared combination of a parametrized pyperf benchmark and inspect the local store:

```sh
$ bx bench mod.py --processes 2 --values 2 --loops 20 --no-project
```

```python hidden
assert "bench_scale [size=10]" in LAST_STDOUT and "bench_scale [size=100]" in LAST_STDOUT
```

```sh
$ bx head
```

```python hidden
assert "4 result(s)" in LAST_STDOUT
```

Editing `mod.py` without committing still executes cleanly, flagging the result with `dirty-subject-tree`:

```python hidden
tree = fx.new_repo(SCRATCH, "uc01-dirty", {"mod.py": fx.PARAMETRIZED_MOD})
(tree / "mod.py").write_text(fx.PARAMETRIZED_MOD + "# uncommitted edit\n", encoding="utf-8")
```

```sh
$ bx bench mod.py --processes 2 --values 2 --loops 20 --no-project
```

```python hidden
assert "dirty-subject-tree" in LAST_STDOUT
```


### 5. Study design

| Coordinate | Role | Notes |
|---|---|---|
| Code identity | free | |
| Code version | free | can be a dirty tree with local-only changes |
| Environment | free | runs in the current environment |
| Execution context | controlled | |

This is the simplest use case with a minimum set of requirements: nearly everything
can be free for this local-only, ad-hoc task.
The execution context is the only thing which is marked as controlled: we keep the same instrument, interleaving strategy etc the same for the all parameters.

### 6. Measurements

Not specified, may vary per scenario.


### 7. Comparison semantics

n/a


### 8. Schema implications

- Profile: new
- Fields required beyond the core: derived from the benchmark parametrization;
  A benchmark might be parametrized by multiple parameters. See open question 2 though.
- Comparability key: n/a
- Validation invariants: n/a
- Conflicts with existing use cases: n/a


### 9. Storage and lifecycle

- **Volume:** records per invocation
- **Retention:** session-scoped
- **Location:** local working dir
- **Does this data ever need to join against data from another use case?** No


### 10. Degenerate and failure modes

- What happens when a *controlled* coordinate silently isn't constant: Emit a warning if
the execution context drifts during the run.
- What happens with missing or partial data: Nothing drastic, benchmarking runs are
  manually triggered and are ephemeral. 
- What is the worst wrong conclusion someone could draw, and does the schema make it
  harder or easier to draw? n/a


### 11. Non-goals

- build/runtime environment control
- repository state (can be dirty)
- comparisons across commits, environments or machines


### 12. Open questions

1. Where is the information about the benchmarking strategy is stored: e.g. which
measurements to take (CPU time, GPU time, peak memory), how to take measurements
(how to synchronize the device) etc: in the benchmark itself, in a per-session config,
in a per-project config?

2. For a parametrized benchmark, when is parametrization resolved? In other words,
if a benchmark `time_foo` is parametrized with `(size, module)` for `size` being `[10, 100]` and module being `[numpy, cupy]`, for the schema, is it a single benchmark with four parameter variants, or is it a collection of four individual entries, `time_foo[10-numpy]`, `time_foo[10-cupy]`, `time_foo[100-numpy]` and `time_foo[100-cupy]`.

