# BenchX

BenchX is a powerful and flexible benchmarking framework which aims to address multiple
usage scenarios, from running one-off in-development benchmarks to tracking performance
over history of large projects.

The project is grounded in [user stories](https://benchx.dev/user_stories/)
collected from experience of multiple projects. We aim to address various pain points
we faced and worked around while working on Apache Arrow, NumPy, SciPy, Pandas
and related projects, so that `benchx` becomes the go-to solution for performance benchmarking
across the community.

We welcome contributions of all sorts: add a user story, tell us about your use case, try
`benchx` on your workflow/project, open an issue if you found a rough edge,
implement a missing feature.

- Documentation: <https://benchx.dev/>
- Live deployment (Apache Arrow C++): <https://arrow.benchx.dev/>
- Examples & deployments: <https://benchx.dev/examples/>
- Issue tracker: <https://github.com/benchx-dev/benchx/issues/>
- Worked examples repo: <https://github.com/benchx-dev/benchx_examples>
- Reusable CI workbench (GitHub Actions + AWS EC2/S3): <https://github.com/benchx-dev/benchx-ci>
- Apache Arrow tracking repository: <https://github.com/benchx-dev/benchx-arrow>


# Install

Install from [PyPI](https://pypi.org/project/benchx/):

```console
$ pip install benchx                # JSONL store, compare, validate, and bx view (no PyArrow required)
$ pip install 'benchx[parquet]'     # adds PyArrow for the Parquet store and CI --runs views
```

Either brings [pyperf](https://pyperf.readthedocs.io), which times Python and asv benchmarks.
The benchmarks run in the `python` first on `PATH`; if that is a different environment from
benchx's (a project's own virtualenv or conda env), install pyperf there too, or benchx.


# CLI API

At a glance:


```
# Execute benchmarks:

bx bench TARGET --suite NAME [CASE …]    # the single-target form of bx compare: one order, a table
         [--adapter …] [--filter REGEX] [--exclude REGEX] [--quantity …] [-e NAME=VALUE ...]
         [--processes N] [--values N] [--min-time S | --loops N] [--warmups N] [--repetitions N]
         [--project P] [--run-key KEY] [--out DIR] [--no-build] [--source-uri URI]
         [--label NAME=VALUE ... --round R[/N] --slot K]   # one side of a session other calls join
         [--case-timeout S] [--no-ingest]
bx bench MODULE.py [FUNCTION …] [--tree DIR] [...]
                                         # shorthand: Python functions under pyperf → results → store → table
bx bench PATH --adapter asv [CASE …] [--filter REGEX] [--tree DIR] [...]
                                          # shorthand: an asv benchmark suite, timed by pyperf
bx bench PATH --adapter pytest-benchmark [NODEID …] [--filter REGEX] [--tree DIR] [...]
                                          # shorthand: pytest-benchmark tests, timed by pyperf

# Comparisons:

# measure mode: run both sides, then compare
bx compare BASELINE CONTENDER --profile revisions|environments
           [--adapter pyperf|asv|pytest-benchmark|google-benchmark]  # default adapter.name, else pyperf
           --suite NAME [--filter REGEX] [--quantity wall-time]
           [--rounds 6] [-e NAME=VALUE ...] [--repetitions N] [--min-time S]
           [--project P] [--label NAME=BASE,CONTENDER]
           [--run-key KEY] [--out DIR] [--no-build] [--no-ingest] [--k 3] [--min-rounds 4] [--json | --tables [--all]]

# measure mode, one target: alternate the two values of a benchmark parameter
bx compare TARGET --profile variants [--adapter pyperf|asv|pytest-benchmark] --suite NAME [--rounds 6]
           [--vary NAME] [--baseline VALUE] [--filter REGEX] [--exclude REGEX] [...]  # except --label

# the shorthand of bx bench MODULE.py, in measure mode: Python files, no --suite, pyperf
bx compare BASE/MODULE.py HEAD/MODULE.py --profile revisions|environments --rounds R [...]
bx compare MODULE.py --profile variants --rounds R [--vary NAME] [...]

# read mode: compare results already measured
bx compare --run-key KEY --profile revisions|environments|variants --baseline VALUE
           [--label NAME] [--vary NAME] [--results DIR] [--k 3] [--json | --tables [--all]]

# low-level command: run a handwritten work order
bx run <order.json> [--out DIR] [--no-ingest] [--allow-collectors]
                                         # runner + the order's adapter → result files → local store

bx ingest <dir|file>                     # result files and work orders → the local store
bx series [--workload … --quantity …]    # list series
bx history <series>                      # one series' points (a query); dirty ones are marked
bx head [-n 10] [--project P] [--workload W] [--json|--table]  # the latest results, newest first; dirty ones are marked
bx view [--out DIR] [--serve] [--host 127.0.0.1] [--port 8000] [--open]
        [--store PATH | --results PATH… | --runs DIR]
        [--project-file PATH] [--title TITLE] [--repo DIR]
        [--views-format json|parquet] [--marts | --no-marts] [--stamp STR]
                                         # build and serve the static benchmark dashboard (no --out: temp dir + serve)

bx target describe|prepare TARGET        # a target's description (a provider's answer, or a build directory's sidecar)
bx validate <file>… [--kind KIND]        # every problem in each document, by schema and rules
bx config init [--dir DIR] [--adapter …] # write a benchx.conf.json stating a harness's defaults
bx config show                           # what benchx.conf.json and the defaults give, and where each value comes from

# every command also takes: -v/-q (what the terminal shows), --log-level LEVEL,
# and --no-log | --log | --log-file PATH (where the log goes; the default is bx.log in the run's folder)
```

# Technical details


**One project file.** `benchx.conf.json` in the project root (found by walking up from the
working directory; its directory is the root) says how the project is measured: the
`provider`, the `project` name and `source`, an `adapter` block (`name`, `suite`,
`quantities`, `precision`), `environment_variables`, `timeouts`, `paths` for the store
and the results (by default `store.parquet`, or `store.jsonl` without pyarrow, and `results/` in the root), the
comparator's `compare` policy, and the log (`logging`, `log_level`: see "The log" below). Every value is the command line's, else the file's, else a
built-in default; a required one (`adapter.suite`, the target, and for
`bx compare` the profile) that has none is a hard failure that names the
flag and the key. `--rounds` defaults to 6 and `--min-rounds` to 4: with fewer paired rounds the
k = 3 threshold flags too many no-op changes (#126). `--no-project` makes one run ad hoc whatever the file's `project` says.
The schema is `schemas/config/0.1.0`, whose `examples/` hold recommended settings for
pyperf and for Google Benchmark. The store and the results directory are left out of a
measured tree's identity when they sit inside it. A tree is dirty when a tracked file differs
from HEAD; untracked files are not part of its identity, and the log names them (INFO, the
first ten). `.benchx/setup.json` (declared
environment facts) is a separate file, written by whoever prepares an environment.

**The log.** `bx bench` and `bx compare` write `bx.log` in the run's output folder
(`--out`, else `RESULTS/RUN_KEY`), and `bx run --out DIR` writes `DIR/bx.log`. Each
invocation appends a header (the benchx version, its pid, the working directory and the
command line as given), the config file it found, the settings it resolved with where each
came from (flag, environment variable, file or default), and then what it decided, and ends
with a footer: `end: ok (exit 0), 41 s`. The word is `ok`, `invalid` (exit 1), `refused`
(exit 2), `crashed` or `interrupted` (Ctrl-C); a log that ends without a footer is the
trace of a process that was killed (`SIGTERM`, `SIGHUP` or `SIGKILL`). A refusal for a bad
flag or value leaves no folder; a run refused later, by the session, leaves `RUN_KEY/`
holding only `bx.log`, which says why. At the default
verbosity the terminal shows what `bx` printed before there was a log: the log is the full record, and `-v` shows its
INFO records on the terminal (`-vv` DEBUG too), `-q` only warnings and errors, `-qq` only
errors (`$BENCHX_VERBOSE` sets it: -2 or more). A `bx bench` call starts with a line saying what
it measures and where it sits (`measuring np_mean.py on @numpy (round 1/5, slot 3)`), and `bx run`
with one naming the order; `-q` keeps it, `-qq` does not. What `bx bench` and `bx run` report on
stdout when they finish, the table of results, the cases that were not measured and the result
line, is in the log as well, a line a record, and `-q` and `-qq` hide it by tiers: `-q` leaves
the not-measured section and the result line (`N result(s) -> DIR`, then `run-key: KEY`), `-qq` only the
not-measured section (a failed case does not change the exit status, so it must not vanish; a case that failed
without a message is counted on a line that both keep, and a case the harness skipped is expected, so what it
said goes with the table). A
run that measured everything is silent at `-qq`. The ingest counts that follow a run
(`STORE: ingested 12, duplicate 0`) are a progress message on stderr, like `precision:`: shown
by default and with `-v`, not with `-q`. `bx ingest`, `bx compare`, the queries and everything
`--json` prints are answers, shown at every level. A target provider's own stderr, such as a build's output, is the provider's: `-qq`
does not silence it. Each `-v` past `-vv` also asks the harness itself to say more, as `--harness-verbosity N` does: `-vvv` is `-vv` and 1, `-vvvv` is `-vv` and 2. pyperf and asv are then given `--verbose`, and Google Benchmark `--v=N`; the output is logged in full (up to 2000 lines a stream, 40 otherwise). The default, 0, asks for nothing more. The harness prints between values, outside the timed call, but it is output on the machine between samples, so the order records it (`harness_verbosity`, not part of the measurement's identity) and so does each result's `provenance.info`. `$BENCHX_HARNESS_VERBOSITY` and `adapter.verbosity` in the config file set it too, below the flag. The log's own level is `--log-level`
(`debug`, the default, `info`, `warning`, `error`; `$BENCHX_LOG_LEVEL`, or `log_level` in the
file). `--no-log` turns it off, `--log` sends it to stderr instead, `--log-file PATH` appends it
to a file (`{out}` is the run's output folder, `{root}` the project root); the file's key
`logging` takes `false`, `true` or such a path, and is honoured by the commands that have an
output folder, while a flag works for any command. A file named `*.json` is refused, since
`bx ingest` reads such files in a directory. **A `bx.log` records the command line as given,
`-e` values and credentials in a `--source-uri` included, and a command's output as it was
printed. It does not claim to hide secrets: like `workorder-….json` in the same folder, it can
contain them, and a results folder that is archived or shared carries it.** It never holds the environment `bx` inherited, only names of variables, with one exception: the variables benchx itself reads (`BENCHX_HOME`, `BENCHX_VERBOSE`, `BENCHX_LOG_LEVEL`, `BENCHX_HARNESS_VERBOSITY`, `BENCHX_SETUP_FILE`, `BENCHX_ENV_ALLOWLIST`, `BENCHX_SCHEMAS`) are logged with their values, since they are settings someone typed for benchx and decide what it does.

Each target is `BUILD_DIR[:SOURCE_DIR]` or `@CONFIG[=SOURCE_REF]`. Two targets (one for
`--profile variants`) select measure mode, where `--run-key` names the new run; with no targets,
`--run-key` names the run to read: read mode.

- `BUILD_DIR[:SOURCE_DIR]` is a directory you prepared: a working tree (pyperf, asv) or a build
  directory (Google Benchmark). Two revisions are two directories, such as two `git worktree`s,
  and `--suite` is looked up in each. `SOURCE_DIR` names the checkout when CMake's cache does not.
- `@CONFIG[=SOURCE_REF]` asks the target provider (below) to build `CONFIG` at revision
  `SOURCE_REF` (default: the working tree), as in `bx compare @release=main @release=HEAD …`.

`@CONFIG` asks the project's **target provider**, the command named by `provider.command`
in `benchx.conf.json` (it runs with the project root as its working directory). The provider speaks the contract of
`system-decomposition.md` §3.4: a JSON request on stdin, a target description
(`schemas/target-description/0.1.0`) on stdout, build output on stderr, and a
nonzero exit for failure. `prepare`, the default, may build; `describe`
(`--no-build`) only reports what exists. A build directory may also carry its own
description as `.benchx-target.json`. A description names the target and may
declare `how_built` and `activation` text, which are copied into the work order
and into every result's `provenance.info`, shown in the comparison, and never
executed or checked: you activate the environment yourself, and the runner
records the allowlisted variables it inherited beside your declaration.
`examples/arrow/archery-local` in [benchx_examples](https://github.com/benchx-dev/benchx_examples)
is a complete walk-through.

`bx bench` is the single-target form of `bx compare`: the same way of naming a target
(`@CONFIG[=SOURCE_REF]`, or a path), the same options, the same code; it writes one
order, runs it, and prints a table, where `bx compare` writes many and compares. A bare
path is read by the harness: a build directory for Google Benchmark
(`bx bench build/ --adapter google-benchmark --suite demo-bench --filter BM_Quiet`), a
working tree for [pyperf](https://pyperf.readthedocs.io), the default
(`bx bench . --suite benchmarks/mod.py bench_a`; uncommitted changes included, recorded
as dirty). Cases are the harness's defaults (pyperf: each `bench_*` or `benchmark_*`
function), the exact names given, or a `--filter` regex; `--exclude REGEX` then leaves out
the cases it is found in (pyperf, asv and pytest-benchmark, e.g. `--exclude parquet`). A flag the chosen harness does
not take is refused. `-e` sets environment variables for the workers and lands in the
workload's parameters. Precision resolves as flags, then `adapter.precision` in
`benchx.conf.json` (`bx config init` writes a template), then the harness's defaults, and the
resolved values are written into the order. One precision setting has no flag:
`adapter.precision.gc` (below). `--quantity` takes a comma-separated list,
and one run collects them all. The workers run the `python` first on `PATH`, which must have
pyperf (benchx brings it, so any environment benchx is installed in has it).

Each result records which copy of the target's `pyproject.toml` project the workers would
import (`provenance.info.pyperf.installed`), and `bx compare` warns if both sides import
the same one.

A function has a version, as an asv benchmark does: its `version` attribute, else a hash of
its source (as asv_runner hashes a plain function: comments and docstrings count; what it
calls, its `params` and the library under test do not). Each result records it in
`protocol.pyperf.benchmark_version`, and protocol is what the two sides of a comparison must
agree on. As `asv compare` does, a function whose version differs between the two revisions,
or during the run, is listed as not comparable (reason `benchmark-changed`) and the other
functions are compared. That suits a function that exercises code elsewhere in the tree.
When the function body is what changes, declare a `version` (`bench_a.version = "1"`). A
function without readable source has no version.

A function is timed as an asv benchmark is, by one loop (`benchx_params.timed_loop`): pyperf
decides the processes, warmups and loops, and the loop reads the clock before and after a batch
of calls. The garbage collector is off while they run, as asv and `timeit` time;
`adapter.precision.gc` in `benchx.conf.json` (`"disabled"`, the default, or `"enabled"`)
sets it, and `protocol.gc` records it.

`bx bench MODULE.py [FUNCTION …]` is the shorthand for the quickest case, timing a few
functions: the module's git checkout is the target, its path the suite, and the
functions are exact case names. `bx compare` takes the same shorthand for each target when
there is no `--suite`: every target is then a Python file, and the files have the same path
in their checkouts, since the suite is one name for all the sides. `bx run` is the layer underneath: it executes a finished
order, so `bx run results/KEY/orders/order.json` replays any bench run.
[`examples/pyperf-suite`](https://benchx.dev/examples/pyperf-suite/) is a runnable walk-through.

Environments that cannot share a process, such as two venvs with different numpy versions, are
measured by separate `bx bench` calls that share a `--run-key`; `--label NAME=VALUE`, `--round R[/N]`
and `--slot K` place each call in the session (`--round 2/5` also says the session has 5 rounds, numbered 0 to 4, which the start line shows), and `bx compare --run-key KEY --profile environments
--label NAME --baseline VALUE` compares the sides ([UC-04](https://benchx.dev/use-cases/UC-04-cross-env/)).
`examples/numpy-venvs` in [benchx_examples](https://github.com/benchx-dev/benchx_examples)
is the worked example, with a shell script that drives it.

To compare two functions in one benchmark ([UC-02](https://benchx.dev/use-cases/UC-02-variants/)),
give one parameter two values. In pyperf and asv, use `params` and `param_names`.
Build the data once outside the timed function, at module level or behind
`functools.cache`. In this example pyperf times the whole function body.

```python
IMPLS = {"baseline": pandas_native_truncate, "variant": pandas_via_narwhals_truncate}

def bench_truncate(role):
    IMPLS[role](data())

bench_truncate.params = ["baseline", "variant"]
bench_truncate.param_names = ["role"]
```

One command alternates the two values over the rounds and compares them (`--adapter`
defaults to `adapter.name` in `benchx.conf.json`, else pyperf):

```console
$ bx compare . --profile variants --adapter pyperf --suite bench_suite.py
```

The values are recorded as `repr()` strings. The baseline is the first value collected after filtering, and
`--baseline "'variant'"` swaps the sides (spelled as recorded, quotes included). `--vary NAME`
names the parameter and is needed only when the selected benchmarks have more than one: every
combination of the others is then its own unit (`bench_truncate [size=1000]`), and `--filter`
narrows the benchmarks. A benchmark without the parameter runs on neither side, and a failed
attempt on either side makes its unit indeterminate (`side-failed`). The verdict is the
comparator's noise-aware one; there is no tolerance flag yet. As for UC-04, the loop can be the
caller's: one `bx bench` call per value (a case name such as `"bench_truncate('baseline')"`, or
`--filter "'baseline'"`) with `--run-key`, `--round` and `--slot`, then `bx compare --run-key KEY
--profile variants --baseline "'baseline'"`. One `bx bench` call that runs both values is not an
alternating run, and the comparison says so.

For pytest-benchmark, parametrize the test or a fixture. For example, save
the following as `test_copy.py` to compare two ways to copy a list at each size.

```python
import pytest


@pytest.fixture(params=["list", "copy"], ids=["constructor", "method"])
def impl(request):
    return {"list": list, "copy": list.copy}[request.param]


@pytest.mark.parametrize("n", [10, 1000])
def test_copy(benchmark, impl, n):
    x = list(range(n))
    benchmark(impl, x)
```

```console
$ bx compare . --profile variants --adapter pytest-benchmark --suite test_copy.py --vary impl
```

The two sides use the fixture parameters `'list'` and `'copy'`. To make
`list.copy` the baseline, add `--baseline "'copy'"`. Pytest's display IDs
(`constructor` and `method`) appear in the node IDs that `--filter` and
`--exclude` search. Each selected test that declares `impl` must have the
same two values after filtering.

`bx bench PATH --adapter asv` runs an [asv](https://asv.readthedocs.io) benchmark suite
unchanged, reading asv's benchmark format as a language and timing it with pyperf;
neither asv nor asv_runner is used. PATH is a directory holding `asv.conf.json` (its
`benchmark_dir` is the suite) or the benchmark directory itself, and its checkout is
the target (`bx bench . --adapter asv --suite benchmarks` is the same order).
`--filter` is asv's `--bench`: searched in the name, and in `name(p0, p1)` for each
parameter combination, the arguments in the order of `param_names`, each as its `repr`; a CASE is an exact name,
`name(p0, p1)` for a combination. A filter that names a parametrized benchmark and none of its combinations is
refused with that order and one case as it is searched. The runner records the order in
`provenance.info.parameter_names` (the store keeps a document with its keys sorted), and `bx bench`, `bx head --table`
and `bx compare` show the parameters in it, so what they print can be given to `--filter`; results made before have
no such list and show them sorted. `adapters/asv_runtime.py` discovers
the benchmarks as asv does (names, `params`, `setup`/`teardown`/`setup_cache`, skips,
and asv's `version` hash all agree with asv_runner's; a test checks it). The
benchmarks run in the `python` first on `PATH`, which must import pyperf and the
project you are measuring. Each `time_*` benchmark and each of its parameter
combinations is a case, with the parameters in `workload.parameters` as asv's
`repr()` strings; other benchmark types, and modules that fail to import, are
listed and skipped. Each case is one pyperf run from a scratch directory (an unbuilt
checkout of the project cannot shadow the installed one): the manager runs
`setup_cache` once, and each worker runs the setups, then pyperf's warmups and
values. With setup hooks (a benchmark's own `setup` or a module-level one), every
timed call sees fresh state by default, as in asv_runner >= 0.3.0 (asv#966,
asv_runner#53): one call per loop, or setup re-run between calls outside the
timer. For a fast benchmark that timing is mostly timer overhead, and the result
is flagged `setup-per-call-unbatched`. A benchmark whose calls leave the set-up
state intact can declare `setup_scope = "sample"` (on the function, class or
module, as proposed in asv#1613): setup then runs once per value and pyperf
calibrates loops as usual. The collector is off while calls are timed, as for pyperf
functions (above). The flags are pyperf's
(asv's rounds are `--processes`, repeat `--values`, number `--loops`, sample_time
`--min-time`, and `--warmups`); what they leave out comes from each benchmark's own
`repeat`, `number`, `sample_time`, `warmup_time` and `timeout`, then asv's defaults
(2 processes), and each result records its own case's protocol. A case's
`--case-timeout` covers all its rounds (default 1800 s). The harness in
every result is pyperf. Results also record the installed project's version
(`provenance.info.asv.installed`) and asv's hash of the benchmark's code
(`protocol.asv.benchmark_version`), so editing a benchmark starts a new series. An asv
suite outside the subject's checkout is refused (an asv suite is a directory, and a suite
outside the checkout is identified by one file): put it inside the checkout.

`bx bench PATH --adapter pytest-benchmark` runs tests written for
[pytest-benchmark](https://pytest-benchmark.readthedocs.io) unchanged, in the same way:
pytest collects and sets them up, and pyperf times them; pytest-benchmark itself is not
used. PATH is a test file or a directory of tests, and the target is its git checkout
(`bx bench . --adapter pytest-benchmark --suite benchmarks` is the same order), else the
directory holding PATH; `--tree` overrides it. The benchmarks run in the `python` first on
`PATH`, which must import pytest, pyperf and the project you are measuring.

What follows is the whole of what is supported; anything else is not, and should fail with
a message saying so rather than be worked around.

- **Cases.** A case is a collected test that requests the `benchmark` fixture, named by its
  node id (`benchmarks/test_sort.py::test_sorted[10]`). `--filter` is a regex searched in
  the node id; a CASE is an exact node id, or one without its `[…]` for every
  parametrization (a class's or file's node id selects its every test). PATH may be a node id too, as for pytest
  (`bx bench benchmarks/test_sort.py::test_sorted --adapter pytest-benchmark`).
  A parametrized test's parameters are in `workload.parameters` as `repr()` strings. A test
  two of whose parametrizations have the same `repr()` (numpy arrays, objects without a
  `__repr__`) is left out with a warning: parametrize by values whose reprs differ, such as a size.
- **What pytest reads.** The tests, their `conftest.py` files (inside the target), fixtures,
  `parametrize`, marks, skips and xfails. **Not** the project's pytest configuration
  (`pytest.ini`, `pyproject.toml`'s `[tool.pytest…]`, `tox.ini`, `setup.cfg`) nor
  `PYTEST_ADDOPTS`: their `addopts` and settings are not applied. Nor are
  pytest-benchmark's, pytest-codspeed's, pytest-xdist's or pytest-cov's plugins loaded, nor
  pytest's cache: a `conftest.py` that implements their hooks, or requests their fixtures
  (`worker_id`, `cov`, `cache`), fails.
- **Running.** Each pyperf worker is one pytest session that runs the case's test alone, from
  the target. A case's `--case-timeout` covers all its workers' sessions (default 600 s).
  Fixtures are set up once per worker, and what is timed is the function passed to
  `benchmark(fn, *args, **kwargs)` or `benchmark.pedantic(fn, args, kwargs, setup=…, teardown=…)`,
  whose `setup` and `teardown` run untimed around every call (pyperf's calibration of `loops`
  counts them, so a slow `setup` does not run for ever). Set `benchmark.meter`, `benchmark.meter_for`
  or a [suite default for asynchronous work](#timing-asynchronous-work) before the first call. The attributes `name`,
  `group`, `extra_info` and `disabled` (False) exist (and are not recorded); the others, such
  as `stats`, fail the case, as `benchmark.weave` does.
- **Precision** is pyperf's flags, config file and defaults. pytest-benchmark's own
  (pedantic's `rounds`, `iterations` and `warmup_rounds`, the `--benchmark-*` options,
  `@pytest.mark.benchmark(...)`) is not applied; the marker's settings are recorded in
  `provenance.info.pytest_benchmark.declared`, and pedantic's, where they differ from
  pytest-benchmark's defaults, in `provenance.info.pytest_benchmark.pedantic`. Calls are
  timed by the same loop as pyperf functions (above), with the garbage collector off;
  `adapter.precision.gc` sets it, and the marker's `disable_gc` is not read.
- **Outcomes.** A skipped test is a `skipped` result and a failing one an `error` with
  pytest's message. A test that skips or xfails after the benchmark was timed keeps
  what was timed, and is `skipped` if it did so before. A module that fails to import is warned
  about and left out.
- **Versions.** As for asv, the hash of the test function's source is recorded
  (`protocol.pytest_benchmark.benchmark_version`), so editing a test starts a new series.
  Its decorators are left out: changing its marks, such as a `parametrize` list, does not.

## Timing asynchronous work

An array operation can return while the GPU is still working. To measure how long
the caller waits for a usable result, select a **meter**. In pyperf, ASV and
pytest-benchmark, benchx waits after each call, including the last, during
calibration, warmup and measurement. Each retained sample gives one `wall-time`
observation in seconds per call. For example, 32 calls and their waits in 32 ms
give a mean latency of 1 ms. Submitting 32 calls and waiting just once in 4 ms
would measure throughput of 8,000 operations/s at that batch size.

| Meter | What the worker waits for |
|---|---|
| Omitted or `None` | Timing ends at return. Use this for synchronous functions and wrappers that already wait. |
| `"bx:jax"` | `jax.block_until_ready(value)` waits for the array leaves of the returned value. |
| `"bx:cupy"` | The CuPy stream that was current when the worker resolved the meter. Link other streams to it if their work must finish too. |
| `"bx:torch-cuda"` | `torch.cuda.synchronize()` waits for all streams on the current CUDA device. |

**Return the result for a value-based wait.** In particular, an ASV method that
just evaluates `self.x @ self.x` gives the JAX meter `None`. Use
`return self.x @ self.x` so it can wait for the multiplication. Stream and device
waits can ignore the return value.

Choose the device in the suite and finish preparing inputs before timing. Benchx
adds no initial barrier, so the first wait can include unfinished setup work.
Warm up any compilation you want to exclude. Select just one place to wait to
avoid charging the benchmark twice.

### pyperf

Save this as `square.py` with NumPy and JAX installed. Run `bx bench square.py`
or compare the libraries with `bx compare square.py --profile variants --vary lib`.

```python
import jax.numpy as jnp
import numpy as np

meters = {"numpy": None, "jax.numpy": "bx:jax"}
sizes = [1024, 4096]
inputs = {}
for n in sizes:
    inputs["numpy", n] = np.ones(n, dtype=np.float32)
    x = inputs["jax.numpy", n] = jnp.ones(n, dtype=jnp.float32)
    (x * x).block_until_ready()


def bench_square(lib, n):
    x = inputs[lib, n]
    return x * x


bench_square.params = [list(meters), sizes]
bench_square.param_names = ["lib", "n"]
bench_square.meter_for = lambda lib, n: meters[lib]
```

For a fixed choice set `bench_square.meter` instead. A selector receives the
actual positional values in declaration order, regardless of their labels.
With no parameters it receives no arguments. Each worker resolves the choice once.

### ASV

Create an empty `benchmarks/__init__.py`, save this as `benchmarks/matmul.py`
and run `bx bench . --adapter asv --suite benchmarks`.

```python
class Matmul:
    params = [256, 512]
    setup_scope = "sample"

    def setup(self, n):
        import jax.numpy as jnp

        self.x = jnp.ones((n, n), dtype=jnp.float32)
        (self.x @ self.x).block_until_ready()
        self.meter = "bx:jax"

    def time_matmul(self, n):
        return self.x @ self.x
```

After initial setup, the worker takes the first declaration on the timed
method, the instance or the module, in that order. Declare either `meter` or
`meter_for` at each level. An explicit `None` disables an inherited choice.
A bound selector can use prepared state. It receives the declared parameters
only, even with `setup_cache`.

Benchx uses the ASV author's `timer` with or without a meter and records the
clock in `coordinates.protocol.timer`. The default is `time.perf_counter`.
If you supply a clock, choose one that measures elapsed wall time in seconds.
A process or thread CPU clock can miss time spent waiting for the device.

### pytest-benchmark

To select meters from array arguments, put this line in the benchmark
directory’s `conftest.py`. Install benchx in the target interpreter for
this import. Native pytest-benchmark leaves the fixture unused.

```python
from benchx.pytest import array_meter_defaults as benchx_meter_defaults
```

Save this as `test_arrays.py` and run
`bx bench test_arrays.py --adapter pytest-benchmark`. This example uses
array-api-compat in the suite. The fixture itself has no array dependencies.

```python
import array_api_compat as apc
import pytest


@pytest.mark.parametrize("library", ["numpy", "torch", "jax.numpy", "cupy"])
def test_matmul(benchmark, library):
    xp = pytest.importorskip(library)
    x = xp.ones((256, 256), dtype=xp.float32)
    if apc.is_jax_array(x):
        x.block_until_ready()
    elif apc.is_cupy_array(x):
        xp.cuda.get_current_stream().synchronize()
    benchmark(xp.matmul, x, x)
```

The helper inspects direct positional and keyword inputs once. NumPy and
CPU Torch need no wait. CuPy uses `bx:cupy`, CUDA Torch uses `bx:torch-cuda`
and JAX uses `bx:jax` on CPU and GPU. Keep the CuPy or Torch device current.
Use a custom meter for unsupported devices or work on a different stream.
Mixed libraries, mixed Torch devices or no recognizable arrays require an
explicit choice. For example, set `benchmark.meter = "bx:torch-cuda"` before
timing a GPU generator that takes only dimensions. Set `benchmark.meter = None`
to disable a suite wait.

For a custom policy, replace the import with a `benchx_meter_defaults`
fixture that returns `types.SimpleNamespace(meter_for=choose)`.
The test can override it with `benchmark.meter` or `benchmark.meter_for`.
Choose only one at each level. The selector receives `(args, kwargs)` as
two arguments and returns a meter name, instance or `None`. With no
declaration, timing ends at return.

The first call to `benchmark` or `benchmark.pedantic` freezes the choice.
With `pedantic(setup=...)` and no fixed arguments, override a selector
with a fixed meter or `None` before the call. Both forms return the last result.

### Custom meters

For a custom wait, give an instance a stable name and a `sync(value)` method.
The following `stream.py` implements the same wait as `bx:cupy` to illustrate
registration. Run it with `bx bench stream.py` on a machine with CuPy and CUDA.

```python
import cupy


class CuPyStreamMeter:
    name = "lab:cupy-stream"

    def __init__(self):
        self.stream = cupy.cuda.get_current_stream()

    def sync(self, value):
        self.stream.synchronize()


def benchx_register_meters(registry):
    registry.register(CuPyStreamMeter())


x = cupy.ones(4096, dtype=cupy.float32)
cupy.cuda.get_current_stream().synchronize()


def bench_square():
    return x * x


bench_square.meter = "lab:cupy-stream"
```

The worker calls the suite module's hook once per case when resolving a
custom name. Built-ins and direct instances such as
`bench_square.meter = CuPyStreamMeter()` bypass the hook. The `bx:` prefix
is reserved. Use distinct names for different completion boundaries. Only
the name enters results. If setup replaces a handle on each call, have
`sync` read the active handle when it waits, before teardown.

### Reading and comparing results

Use `-vv` to see the meter name or `no meter` after each case whose workers
report a timing protocol. The default `bx.log` includes these DEBUG lines.

In `coordinates.protocol`, `synchronization` is `none` when the harness adds
no wait, or `per-call` with the selected `meter` name. A reported device goes
in `coordinates.resource_selection`. Benchx leaves it out when unknown.
Vary a workload parameter such as `device` to compare two GPUs.

Default history keeps separate series for different frequencies, meter names
or resource selections. In a single run, `variants`, `revisions` and
`environments` comparisons warn about different meter choices and resource
selections across successful rounds. Each side must use one frequency per
workload and quantity. A `none` baseline can be compared separately with
`per-call` and imported `per-batch` data. A direct comparison between those
two wait strategies fails for that unit. See the
[timing guide](design/benchmark-timing.md) for worked examples.

## What it does

- **Work orders** are the `docs/design/runner-schema.md` schema
  (`schemas/work-order/0.1.0` in the repository), extended by one optional
  field the schema does not itself define, `slot` (`round` is native).
  One order is one side of one round; measure mode alternates them.
- **The runner** (`bx run`) validates the order, refuses what it cannot apply
  exactly, runs each planned case in its own process, writes one result file
  per attempt × quantity, plus a `load-average` condition measurement per
  attempt (schema §4.4), and delivers those files to the local store
  (`--no-ingest` to skip). Each result is valid against the result schema on `main`
  (`schemas/measurement-result/0.1.0`). It records the
  zero-configuration snapshot (`machine/v1` identity, and under
  `environment.system` the architecture, OS, kernel, C library, governor, and the
  allowlisted thread and loader variables, extensible with `$BENCHX_ENV_ALLOWLIST`), the source's revision, dirty state, and tree
  id, the build configuration from `CMakeCache.txt`, and declared facts from
  `.benchx/setup.json`. It changes nothing on the machine and builds nothing,
  and it refuses an order that names a deferred field (`environment_policy`,
  a declared `build`, `components`, `schedule`) instead of ignoring it.
- **The store** is one Parquet file (`store.parquet`, when `pyarrow` / `benchx[parquet]` is
  installed) or one JSONL file (`store.jsonl`, using only the standard library) in the project root
  (`paths.store` in `benchx.conf.json` moves or selects the format). Both backends read documents
  strictly, validate them, and apply the same schema §5.4 contract: idempotency and the rejection
  codes `malformed`, `idempotency-conflict`, `unit-conflict`, `identity-violation`, and
  `attempt-conflict`. Each result is one row: the canonical document, the work order it references,
  and the store's derived columns (plus the typed message columns of
  [`measurement-result-parquet.md`](https://benchx.dev/design/measurement-result-parquet/) in Parquet). Entities
  and series are computed from the rows on query, under the identity policy in `benchx/identity.py`:
  the default of `schemas/identity-policy/0.1.0` with the benchmark's revision ignored. Every
  accepting ingest rewrites the file atomically.
- **Schema validation** checks the shipped schemas' `date-time` and `uri` formats directly; custom
  `$BENCHX_SCHEMAS` using other JSON Schema formats require the corresponding `jsonschema` format
  validator.
- **The session loop** (`benchx/session.py`, `bx compare` in measure mode) is
  the workbench's part: it checks both targets (and, for `revisions`, that both
  trees have a working-tree id, before running anything; it says which sides
  are not clean), writes one order per side and
  round, alternates them over the rounds with the order swapped every other round
  (baseline first, then contender first, and so on, so that a drift that favours
  whichever side runs first cancels rather than biasing the effect), delivers every result to the local
  store, and hands the run to the comparator. It builds nothing: both build
  directories must already exist. For `variants` it has one target: it lists
  the cases once, splits them by the two values of one parameter, and writes
  one order per value and round.
- **The comparator** (`bx compare --run-key`) runs in run mode for the `revisions`,
  `environments` and `variants` profiles, each a projection built in code from the identity
  policy (`benchx/compare.py`): the axis tells the sides apart, everything the
  policy matches must agree, and it checks the profile's invariants (`revisions` also
  requires one tree id per side and, for a benchmark recorded apart from the
  subject, one benchmark file throughout, UC-03 §10; a dirty side makes any
  profile's comparison local-only), pairs the
  sides by round, and applies `benchx/paired-relative/v2` (effect = mean
  relative paired difference, noise = its standard error, change when
  |effect| exceeds noise times the t quantile, at the rounds' degrees of freedom, with
  the two-sided tail of a normal at *k* σ; `--k 3` is a 0.27% false-alarm rate per unit
  whatever the number of rounds). `environments` names its sides by the label
  `--label` gives, and `variants` by the two values of one workload parameter
  (`--vary`); under `variants` a failed attempt on either side fails its unit
  (`side-failed`). `--results` reads and validates standalone JSON result files on disk without
  ingesting them into the local store: the ad hoc path. Condition measurements (`measurement.kind:
  condition`) are not compared, and deterministic quantities are deferred.
- **The tables** (`--tables`, `benchx/tables.py`) print, after the usual summary, what
  `asv continuous` prints, laid out and rounded as asv does: a table of each side (a value
  `4.71±0.08μs` per parameter combination, every cell centered), then one of the changes
  (Change, Before, After, Ratio, Noise, Verdict, Benchmark), only the changed rows unless `--all`.
  They are recomputed for display from the run's results; the comparison document is the
  same. A side's value is the median of its per-round medians and its `±` their standard
  deviation (not asv's `±`); `Change` and `Verdict` are the comparator's verdict (`+`
  regressed, `-` improved), `Noise` the one it compares the effect with (a change is more than *k*
  times it), and `Ratio` is After over Before. A text view: not with `--json`.
- **Views** (`bx view`, `benchx/views/`) derive flat tables (`commits`, `points`, `changes`,
  `latest`, `movers`) and static view payloads in pure Python from the local store (`store.jsonl`
  or `store.parquet`), JSON result files (`--results`, no PyArrow required), or a CI `--runs`
  directory (per-run `runs/<sha>/<node>/{run,results}.parquet` or monthly `runs.parquet` +
  `results/*.parquet`). By default (`--views-format json`, no PyArrow required) it writes JSON
  payloads (`landing`, `series`, `sparks`, `history/<suite>`, `commits/<sha>`); with
  `--views-format parquet` (requires `benchx[parquet]`) it writes `landing.json` plus Snappy
  Parquet payloads (`series.parquet`, `commits.parquet`, `commit_nodes.parquet`, `changes.parquet`,
  `failures.parquet`, `history/<suite>.parquet`) that the dashboard reads directly via `hyparquet`
  and HTTP byte-range requests. With no `--out`, `bx view` builds into a temporary directory and
  serves the bundled static dashboard over local HTTP (with HTTP `Range` support) until Ctrl-C;
  with `--out DIR`, it writes a deployable static site (and optional Parquet marts under `data/`
  when `pyarrow` is installed, unless `--no-marts`). Series are keyed by `(suite, case, params,
  quantity, node)` for per-commit revision history; cross-environment comparisons on the same
  commit and host are inspected via `bx compare --profile environments`.

**Stopping a run.** Ctrl-C stops the benchmarks `bx` started, within about a second; pyperf gets the Ctrl-C and stops its worker.
A second Ctrl-C does not wait. Results already stored
stay, and the case that was running writes nothing. Only Ctrl-C is handled: `SIGTERM`, a closed terminal
(`SIGHUP`) and `SIGKILL` end `bx` at once, as they end pyperf, and a pyperf worker may then keep running until its
current process ends.

## Run it

```console
$ uv venv && uv pip install -e '.[parquet,test]'   # editable; omit `parquet` for a minimal Arrow-free install
$ .venv/bin/python -m pytest tests                 # fake Google Benchmark binary, no compiler
```

Run `python -m pytest -ra tests/test_cuda.py` to check the meters on real GPUs.
The CuPy, Torch and JAX tests each skip independently if their library or a CUDA
device is unavailable. The regular CPU tests use stand-ins to check the same
wait boundaries, worker metadata and comparison rules. The test extra installs
none of the accelerator libraries.

`tests/test_e2e_numpy_revisions.py` is an end-to-end test that builds NumPy with
`spin` and compares two tags in one `bx compare`. It is skipped unless
`BENCHX_E2E_NUMPY` (a numpy git checkout) and `BENCHX_E2E_EXAMPLE` (the
`numpy-revisions` example directory, kept in `benchx_user`) are set and `spin` is
on the PATH. `BENCHX_E2E_WORKTREES`
keeps the builds between runs, `BENCHX_E2E_REVISIONS` picks the two tags,
`BENCHX_E2E_SPIN_EXAMPLE` (the `numpy-spin` example directory) adds a single-run
scenario, and the test's docstring has the rest.

A regular (non-editable) install ships the test suite too, so an installed copy can test itself:
`pip install 'benchx[parquet,test]'` (or `pip install 'benchx[test]'` for the Arrow-free subset)
followed by `python -m pytest --pyargs benchx`.

The end-to-end examples that build real software are in
[benchx_examples](https://github.com/benchx-dev/benchx_examples), and the `e2e`
workflow runs them. `examples/arrow/demo/run.sh` there is a walkthrough of both comparison
profiles on a small Google Benchmark suite, with real CMake builds (it needs cmake, a
C++ compiler, and network access once). It prints every command before running it,
as you would type it, so it doubles as a walkthrough.

