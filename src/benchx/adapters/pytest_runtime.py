"""pytest-benchmark's benchmark language, run by pytest and timed by pyperf (#88).

Standalone: the standard library and pytest only, so the adapter copies this file, with the
`benchx_params.py` it loads from its own directory, beside each case's driver.

pytest collects the suite, so conftest.py, fixtures, `parametrize` and marks mean what they
mean under `pytest`, and a path relative to the target, where pytest runs, opens as it would.
The project's pytest configuration is not read (`-c /dev/null`, no PYTEST_ADDOPTS): its
`addopts` and settings would make the run another one than the one benchx times. Nor are
pytest-benchmark's, pytest-codspeed's, pytest-xdist's or pytest-cov's plugins loaded, or
pytest's cache. A benchmark is a collected test that requests the `benchmark` fixture, which
this module's plugin supplies: calling it hands the function to pyperf.

Supported, once per test as in pytest-benchmark: `benchmark(fn, *args, **kwargs)`, and
`benchmark.pedantic(fn, args, kwargs, setup=, teardown=)`, whose `setup` and `teardown` run
around every call, outside the timing. pedantic's `rounds`, `warmup_rounds` and `iterations`
are not applied: precision is the work order's; those given other than pytest-benchmark's
defaults are recorded (`run_case`'s `facts`). `benchmark.weave` fails the case.

The calls are timed by `benchx_params.timed_loop`, the loop of the pyperf and asv adapters: the
garbage collector is off while they run unless the order's `precision.gc` is "enabled"
(`keep_gc`); pytest-benchmark's own `disable_gc` is not read. What the function last returned
is what `benchmark(...)` returns.
"""

import importlib.util
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

# The plugins not loaded, by entry-point name and by module (a conftest.py's `pytest_plugins`):
# pytest-benchmark's and pytest-codspeed's define a `benchmark` fixture too, pytest-xdist's would run
# the test in a worker without this module's fixture, and pytest-cov's would trace the timed calls.
OTHER_PLUGINS = (
    "benchmark",
    "pytest_benchmark.plugin",
    "codspeed",
    "pytest_codspeed.plugin",
    "xdist",
    "xdist.plugin",
    "xdist.looponfail",
    "pytest_cov",
    "pytest_cov.plugin",
    "cacheprovider",
)
FIXTURE = "benchmark"
# pytest-benchmark's defaults for pedantic's precision: a value other than these is recorded, not applied.
PEDANTIC_DEFAULTS = {"rounds": 1, "warmup_rounds": 0, "iterations": 1}
EQUAL_REPRS = "two of its parametrizations have the same repr(); parametrize by values whose reprs differ"


def _load_params():
    """benchx_params.py, beside this file, by its path (see asv_runtime._load_params)."""
    if "benchx_params" in sys.modules:
        return sys.modules["benchx_params"]
    spec = importlib.util.spec_from_file_location(
        "benchx_params", os.path.join(os.path.dirname(os.path.abspath(__file__)), "benchx_params.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["benchx_params"] = module
    spec.loader.exec_module(module)
    return module


params_ = _load_params()


def run_pytest(root, path, plugin, *extra) -> int:
    """A pytest session of `path` (in the target) with `plugin`, from `root`, without the project's
    configuration or the other plugins. A module that fails to import is reported and left out."""
    os.environ.pop("PYTEST_ADDOPTS", None)
    args = [os.path.join(root, path), "--rootdir", root, "-c", os.devnull, "--confcutdir", root, "-qq", "--no-header"]
    args += ["--continue-on-collection-errors", "-o", "markers=benchmark: pytest-benchmark's (recorded, not applied)"]
    args += [f"-pno:{name}" for name in OTHER_PLUGINS]
    return int(pytest.main([*args, *extra], plugins=[plugin]))


def _parameters(item) -> dict:
    """The case's parameters, by name, as `benchx_params.stable_repr` strings, in pytest's order."""
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return {}
    return {name: params_.stable_repr(value) for name, value in callspec.params.items()}


def _base(item) -> str:
    """The node id without its parameter id: the workload name of every combination."""
    callspec = getattr(item, "callspec", None)
    return item.nodeid.removesuffix(f"[{callspec.id}]") if callspec else item.nodeid


def _last_line(longrepr, default) -> str:
    """The last line of a pytest report's longrepr, where its error is said, without pytest's `E` margin."""
    line = (str(longrepr).strip().splitlines() or [default])[-1]
    return line.removeprefix("E ").strip()


def _marker(item) -> dict:
    marker = item.get_closest_marker("benchmark")
    if marker is None:
        return {}
    return {k: v for k, v in marker.kwargs.items() if isinstance(v, (int, float, str, bool))}


class Lister:
    """Collects without running, and keeps the benchmarks and the collection errors."""

    def __init__(self):
        self.benchmarks, self.other, self.failed = [], 0, []

    def pytest_collectreport(self, report):
        if report.failed:
            self.failed.append({"module": report.nodeid, "error": _last_line(report.longrepr, "collection failed")})

    def pytest_collection_finish(self, session):
        for item in session.items:
            if FIXTURE not in getattr(item, "fixturenames", ()):
                self.other += 1
                continue
            try:  # None for an item without a function, or whose source cannot be read
                version = params_.source_version(getattr(item, "function", None), decorators=False)
            except Exception:
                version = None
            self.benchmarks.append(
                {
                    "nodeid": item.nodeid,
                    "name": _base(item),
                    "parameters": _parameters(item),
                    "version": version,
                    "declared": _marker(item),
                }
            )
        # Values whose reprs are equal (or truncated alike, as numpy's are) would be one workload:
        # such a test is left out, as a module that fails to collect is.
        seen, ambiguous = set(), set()
        for info in self.benchmarks:
            key = (info["name"], tuple(info["parameters"].items()))
            if key in seen and info["parameters"]:
                ambiguous.add(info["name"])
            seen.add(key)
        for name in sorted(ambiguous):
            self.failed.append({"module": name, "error": EQUAL_REPRS})
        self.benchmarks = [info for info in self.benchmarks if info["name"] not in ambiguous]


def list_suite(root, suite) -> dict:
    lister = Lister()
    code = run_pytest(root, suite, lister, "--collect-only")
    return {"benchmarks": lister.benchmarks, "other": lister.other, "failed": lister.failed, "exit": code}


class Fixture:
    """The `benchmark` fixture: calling it times the function with pyperf, in this worker."""

    def __init__(self, runner, case, node, keep_gc=False, *, defaults=None):
        self._runner, self._case, self.used, self.done = runner, case, False, False
        self._keep_gc = keep_gc
        self._module = node.module
        # Only assigned attributes participate in lookup. The public getters also return None when unset.
        self._local = SimpleNamespace()
        self._defaults = defaults if defaults is not None else SimpleNamespace()
        self.requested = {}  # pedantic's precision, where it differs from pytest-benchmark's defaults
        self.name, self.group, self.extra_info, self.disabled = node.name, None, {}, False

    @property
    def meter(self):
        return getattr(self._local, "meter", None)

    @meter.setter
    def meter(self, choice):
        if self.used:
            raise RuntimeError("set benchmark.meter before calling benchmark or benchmark.pedantic")
        self._local.meter = choice

    @property
    def meter_for(self):
        return getattr(self._local, "meter_for", None)

    @meter_for.setter
    def meter_for(self, selector):
        if self.used:
            raise RuntimeError("set benchmark.meter_for before calling benchmark or benchmark.pedantic")
        self._local.meter_for = selector

    def _start(self, args, kwargs, setup=None):
        """Freeze the fixture's choice before making any timing callbacks."""
        if self.used:
            raise RuntimeError("the benchmark fixture can only be used once per test")
        self.used = True
        choice, selector = params_.meter_declaration((self._local, self._defaults))
        if selector is not None:
            if setup is not None and not (args or kwargs):
                raise ValueError(
                    "pedantic setup without fixed arguments requires an explicit benchmark.meter (use None for no wait)"
                )
            choice = selector(tuple(args), dict(kwargs))
        meter = params_.resolve_meter(choice, self._module)
        self._runner.metadata.update(params_.timing_metadata(meter))
        return meter

    def _time(self, time_func):
        """Hand `time_func` to pyperf; what the function last returned (`time_func.last`), which
        pytest-benchmark returns."""
        self._runner.bench_time_func(self._case, time_func)
        self.done = True  # not before: a skip raised in the function leaves pyperf with nothing timed
        return time_func.last

    def __call__(self, function, /, *args, **kwargs):
        meter = self._start(args, kwargs)
        return self._time(params_.timed_loop(function, args, keep_gc=self._keep_gc, kwargs=kwargs, meter=meter))

    def pedantic(
        self, target, args=(), kwargs=None, setup=None, teardown=None, rounds=1, warmup_rounds=0, iterations=1
    ):
        """`setup` (whose result, if any, is the `(args, kwargs)`) and `teardown` run around every
        call, outside the timing. `rounds`, `warmup_rounds` and `iterations` are not applied, and
        are kept in `requested` where they differ from pytest-benchmark's defaults."""
        given = {"rounds": rounds, "warmup_rounds": warmup_rounds, "iterations": iterations}
        self.requested = {k: v for k, v in given.items() if isinstance(v, (int, float)) and v != PEDANTIC_DEFAULTS[k]}
        kwargs = kwargs or {}
        if setup is None and teardown is None:
            return self(target, *args, **kwargs)
        meter = self._start(args, kwargs, setup)
        # pyperf grows `loops` until what time_func returns reaches its min_time: in its calibrating
        # workers, whose values are not kept, setup and teardown count too, or a slow setup around a
        # fast call would run for hours.
        calibrating = self._runner.args.calibrate_loops or self._runner.args.recalibrate_loops

        def time_func(loops):
            total, started = 0.0, time.perf_counter()
            for _ in range(loops):
                made = setup() if setup is not None else None
                if made and (args or kwargs):  # as pytest-benchmark does
                    raise TypeError("Can't use `args` or `kwargs` if `setup` returns the arguments.")
                call_args, call_kwargs = made if made else (args, kwargs)
                timed = params_.timed_loop(target, call_args, keep_gc=self._keep_gc, kwargs=call_kwargs, meter=meter)
                try:
                    total += timed(1)  # not around setup and teardown
                finally:
                    if teardown is not None:
                        teardown(*call_args, **call_kwargs)
            time_func.last = timed.last
            return time.perf_counter() - started if calibrating else total

        return self._time(time_func)

    def weave(self, *args, **kwargs):
        raise NotImplementedError("benchx does not run benchmark.weave(...)")

    patch = weave  # pytest-benchmark's other name for it

    def __getattr__(self, name):
        """What else pytest-benchmark's fixture has (`stats`, ...): its timing's, not pyperf's."""
        raise AttributeError(f"benchx's benchmark fixture has no {name!r} (pytest-benchmark's statistics are not kept)")


class Worker:
    """Runs the one test that is the case; the fixture hands its function to pyperf."""

    def __init__(self, runner, case, skipped_path, keep_gc=False):
        self.runner, self.case, self.skipped_path, self.keep_gc = runner, case, skipped_path, keep_gc
        self.fixture, self.outcome, self.selected, self.message = None, None, 0, None

    @pytest.fixture
    def benchx_meter_defaults(self):
        return SimpleNamespace()

    @pytest.fixture(name=FIXTURE)
    def benchmark(self, request, benchx_meter_defaults):
        self.fixture = Fixture(self.runner, self.case, request.node, self.keep_gc, defaults=benchx_meter_defaults)
        return self.fixture

    def pytest_collection_modifyitems(self, session, config, items):
        keep = [item for item in items if item.nodeid == self.case]
        deselected = [item for item in items if item.nodeid != self.case]
        if deselected:
            config.hook.pytest_deselected(items=deselected)
        items[:] = keep
        self.selected = len(keep)

    def pytest_collectreport(self, report):
        if report.failed and self.message is None and self.case.startswith(report.nodeid):  # not another test's
            self.message = _last_line(report.longrepr, "collection failed")

    def timed(self) -> bool:
        return self.fixture is not None and self.fixture.done

    def pytest_runtest_logreport(self, report):
        if self.outcome is not None:
            return
        # A skip (pytest reports an xfailed test as skipped) before the fixture timed anything skips
        # the case; after, what was timed is kept.
        if report.skipped and not self.timed():
            if hasattr(report, "wasxfail"):
                reason = f"xfail: {report.wasxfail}" if report.wasxfail else "xfail"
            else:
                reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
            self.outcome = "skipped"
            with open(self.skipped_path, "w") as f:
                json.dump({"reason": reason}, f)
        elif report.failed:
            self.outcome = "failed"
            crash = getattr(report.longrepr, "reprcrash", None)
            if crash is not None:
                message = crash.message
            else:  # a fixture pytest could not find says so in its `errorstring`
                message = getattr(report.longrepr, "errorstring", None) or _last_line(
                    report.longrepr, "the test failed"
                )
            self.message = (message.splitlines() or ["the test failed"])[0]


def run_case(runner, root, case, skipped_path, facts=None, keep_gc=False) -> int:
    """The exit status of the worker: 0 when the case was timed or skipped itself. Otherwise the
    reason is the line on stderr that the adapter's `translate` reports (`pytestbench.MESSAGE`);
    pytest's own report went to stdout. pedantic's requested precision, if any, goes into `facts`.
    The collector is off while calls are timed unless `keep_gc`."""
    worker = Worker(runner, case, skipped_path, keep_gc)
    # Only the case's file is collected; another test's collection error in it does not stop the session.
    # -s: what the benchmark prints, and pyperf's --verbose lines, reach the worker's own stdout
    code = run_pytest(root, case.split("::")[0], worker, "-s")
    if facts is not None and worker.fixture is not None and worker.fixture.requested:
        facts["pedantic"] = worker.fixture.requested
    if worker.selected == 0:
        why = f": {worker.message}" if worker.message else ""
        print(f"benchx: pytest did not collect {case!r}{why}", file=sys.stderr)
    elif worker.outcome == "failed":
        print(f"benchx: {worker.message}", file=sys.stderr)
    elif worker.outcome == "skipped":
        return 0
    elif code not in (pytest.ExitCode.OK, pytest.ExitCode.TESTS_FAILED):  # the session itself stopped
        print(f"benchx: pytest exited {code}", file=sys.stderr)
    elif worker.timed():  # exit 1 is also another test's collection error in the file
        return 0
    elif worker.fixture is None:
        print("benchx: the test's benchmark fixture is not benchx's (a conftest.py's own?)", file=sys.stderr)
    else:
        why = "its function raised" if worker.fixture.used else "the test never calls it"
        print(f"benchx: the benchmark fixture timed nothing: {why}", file=sys.stderr)
    return 1


def main(argv):
    """`list ROOT SUITE`: the suite as JSON on the last line of stdout."""
    command, root, suite = argv[:3]
    if command != "list":
        raise SystemExit(f"unknown command {command!r}")
    listing = list_suite(root, suite)
    sys.stdout.flush()
    print(json.dumps(listing))


if __name__ == "__main__":
    main(sys.argv[1:])
