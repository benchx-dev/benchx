# Comparing pytest-benchmark variants

At `964d56a`, the refusal is confined to planning a new run. A small change to
the session and harness code is enough to support it. The existing runner,
measurement format, store and comparator already handle these cases.

## Reproduction

Save this as `test_f.py` in a clean checkout.

```python
import pytest


@pytest.mark.parametrize("role", ["a", "b"], ids=["first", "second"])
def test_f(benchmark, role):
    benchmark(sum, range(100 if role == "a" else 2000))
```

```sh
bx compare . --profile variants --adapter pytest-benchmark --suite test_f.py --vary role
```

This exits 2 with `--profile variants does not support pytest-benchmark benchmarks yet`.
The guard in [compare_variants](src/benchx/session.py#L795-L796) arrived with
the adapter in `2218f9a`. It checks whether the adapter's `workload` function
is the very same function as `base.parametrized_workload`. The check runs before
collection, even with an explicit `--vary`. The existing
[test_variants_is_refused](tests/test_pytest_benchmark.py#L386) asserts this behavior.

## Why removing the guard fails

The [session helpers](src/benchx/session.py#L669-L743) assume the internal
pyperf and ASV representation. Removing only the guard reproduced both failures.

| Path | Assumption | Result with pytest |
|---|---|---|
| Infer the parameter | `_declared_by` reads `runnable["benchmarks"]` | `KeyError: 'benchmarks'` |
| Supply `--vary role` | `_split_cases` and `_the_two_values` unpack a name and combination index | `ValueError: too many values to unpack` |

Pytest gives [one record per collected node ID](src/benchx/adapters/pytestbench.py#L137-L156).
For the first case above the **selector** is `test_f.py::test_f[first]` and
the **workload** is `test_f.py::test_f` with `{"role": "'a'"}`. The recorded
value comes from [callspec.params](src/benchx/adapters/pytest_runtime.py#L81-L92).
The display ID can be arbitrary. Parsing it for values or rebuilding a
Cartesian product would lose information.

## Recommended change

1. For each filtered case, read `adapter.workload(case, runnable)` once. Use
   the resulting name and parameters for inference, grouping and validation.
   Keep the same two-value check per benchmark, skip benchmarks without the
   chosen parameter and retain the existing checks for `-e` variables.
2. Keep the case IDs in each group. Let each harness build its order filter.
   Pyperf and ASV can keep `benchx_params.search_name`. For pytest use
   `harnesses.exact_filter(nodeids)` with no optional suffix. With
   `pytest.HIDDEN_PARAM`, a selected ID can be just `test_f.py::test_f`.
   Appending `PytestBenchmark.ARGUMENTS` also selected the other side in the
   experiment. Keep that expansion for user-supplied bare names in `bx bench`.
3. Default to the first value encountered in the filtered collection.
   Pytest can reorder cases. An explicit `--baseline "'b'"` selects the
   recorded value independently of display IDs and collection order.
4. Replace the refusal test with end-to-end coverage and update the
   [command synopsis](docs/benchx.md#L72) and [adapter notes](docs/benchx.md#L358).
   The separate [Python file shorthand](src/benchx/cli.py#L438-L457) can stay
   pyperf-only. The command above uses an explicit target and suite.

## Verification

An isolated prototype changed `session.py` and `harnesses.py` (47 added and
55 removed lines of production code). It passed 36 focused regression tests
after adapting one ASV test to the revised helper. Six two-round CLI runs
put only the intended cases in each slot, in A/B then B/A order. Replaying
all six sets of JSON results with unmodified `964d56a` produced identical
comparison documents.

| Experiment | Observation |
|---|---|
| Custom IDs and inferred parameter | The sides used the recorded values `'a'` and `'b'`. |
| Hidden ID | Exact matching kept the two sides separate. |
| Parametrized fixture on a class with two sizes | Swapping the baseline worked and each size had its own comparison. |
| Sparse parameter pairs | The shared size was compared and the unmatched size was reported as missing. |
| Indirect fixture, skip and error | The valid test was compared. An entirely skipped side gave `not-measured` and a failing side gave `side-failed`. |
| [Guide's array example](docs/benchx.md#L454) | Real NumPy and CUDA CuPy runs produced a verdict with the expected `none` versus `bx:cupy` warning. |

The guide defines four libraries. The prototype used
`--vary xp --filter '\[(numpy|cupy)\]$'` to select two. Leaving all four
selected triggered the usual two-value check before any work orders ran.

## Workaround at `964d56a`

With the Parquet store available, measure one side per slot and compare
the shared run key. This short smoke test uses the display IDs for filtering
and the recorded value for the baseline. Use a fresh run key for each run.

```sh
for slot in 0 1 2 3; do
    case "$slot" in
        0|3) id=first ;;
        1|2) id=second ;;
    esac
    bx bench test_f.py --adapter pytest-benchmark --filter "\\[$id\\]$" \
        --run-key KEY --round "$((slot / 2))" --slot "$slot" \
        --loops 5 --values 2 --processes 1 --warmups 0
done
bx compare --run-key KEY --profile variants --vary role --baseline "'a'" --min-rounds 2
```
