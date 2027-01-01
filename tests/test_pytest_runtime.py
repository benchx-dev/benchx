"""`pytest_runtime`, in this process: the adapter runs it in the benchmark's interpreter, where
coverage does not reach, so its listing and its worker are exercised here with a stand-in pyperf
runner that calls the timing function once."""

import functools
import gc
import json
import sys
import textwrap
import types
import weakref

import pytest

from benchx.adapters import pytest_runtime as rt

SUITE = textwrap.dedent("""
    import time

    import pytest

    class Same:
        def __repr__(self):
            return "Same(...)"

    @pytest.mark.parametrize("n", [1, 2])
    def test_param(benchmark, n):
        assert benchmark(lambda k=n: k) == n

    @pytest.mark.parametrize("x", [Same(), Same()], ids=["a", "b"])
    def test_same(benchmark, x):
        benchmark(repr, x)

    @pytest.mark.benchmark(min_rounds=5, timer=object())
    def test_marked(benchmark):
        benchmark(sorted, [2, 1], reverse=True)

    def test_pedantic_plain(benchmark):
        assert benchmark.pedantic(sorted, args=([2, 1],)) == [1, 2]

    def test_pedantic_setup(benchmark):
        seen = []
        def setup():
            return ([3, 1, 2],), {}
        result = benchmark.pedantic(sorted, setup=setup, teardown=lambda data: seen.append(data))
        assert result == [1, 2, 3] and seen

    def test_pedantic_teardown_only(benchmark):
        seen = []
        benchmark.pedantic(sorted, args=([2, 1],), kwargs={"reverse": True}, teardown=lambda *a, **k: seen.append(k))
        assert seen and all(k == {"reverse": True} for k in seen)

    def test_pedantic_requested(benchmark):
        benchmark.pedantic(sorted, args=([2, 1],), rounds=50, warmup_rounds=0, iterations=10)

    def test_pedantic_setup_and_args(benchmark):
        benchmark.pedantic(sorted, args=([2, 1],), setup=lambda: (([3, 1],), {}))

    def test_pedantic_slow_setup(benchmark):
        benchmark.pedantic(lambda: None, setup=lambda: time.sleep(0.01))

    def test_twice(benchmark):
        benchmark(sorted, [])
        benchmark(sorted, [])

    def test_weave(benchmark):
        benchmark.patch(sorted)

    def test_stats(benchmark):
        benchmark.stats

    def test_never(benchmark):
        pass

    def test_skip(benchmark):
        pytest.skip("not today")

    @pytest.mark.xfail(reason="known")
    def test_xfail_timed(benchmark):
        benchmark(sorted, [])
        assert False

    def test_raises_inside(benchmark):
        with pytest.raises(ZeroDivisionError):
            benchmark(lambda: 1 / 0)

    def test_skip_inside(benchmark):
        benchmark(lambda: pytest.skip("inside"))

    def test_skip_timed(benchmark):
        benchmark(sorted, [])
        pytest.skip("after timing")

    @pytest.mark.xdist_group("db")
    @pytest.mark.codspeed_benchmark
    def test_other_markers(benchmark):
        benchmark(sorted, [])

    @pytest.mark.xfail
    def test_xfail_early(benchmark):
        assert False

    def test_unknown(benchmark, no_such_fixture):
        pass

    def test_plain():
        pass
""")
FILE = "benchmarks/test_rt_suite.py"


class Runner:
    """pyperf's Runner, as far as the fixture uses it."""

    def __init__(self, calibrating=None):
        self.metadata = {}
        args = {"calibrate_loops": False, "recalibrate_loops": False}
        if calibrating:
            args[calibrating] = True
        self.timed, self.args = [], types.SimpleNamespace(**args)

    def bench_time_func(self, name, time_func):
        self.timed.append((name, time_func(2)))


@pytest.fixture
def root(tmp, monkeypatch):
    """A suite, and the interpreter's modules and path restored after the nested pytest sessions."""
    modules, path = dict(sys.modules), list(sys.path)
    (tmp / "benchmarks").mkdir()
    (tmp / "benchmarks" / "test_rt_suite.py").write_text(SUITE)
    (tmp / "benchmarks" / "test_rt_broken.py").write_text("import no_such_module\n")
    monkeypatch.chdir(tmp)
    yield tmp
    for name in set(sys.modules) - set(modules):
        del sys.modules[name]
    sys.modules.update(modules)  # a suite's conftest.py is imported as `conftest`, replacing this one's
    sys.path[:] = path


def case(root, name, tmp, runner=None):
    runner, skipped = runner or Runner(), tmp / "skipped.json"
    code = rt.run_case(runner, str(root), f"{FILE}::{name}", str(skipped))
    return code, runner.timed, json.loads(skipped.read_text()) if skipped.exists() else None


def test_list_suite(root):
    listing = rt.list_suite(str(root), "benchmarks")
    assert listing["other"] == 1
    assert [f["module"] for f in listing["failed"]] == ["benchmarks/test_rt_broken.py", f"{FILE}::test_same"]
    assert "No module named 'no_such_module'" in listing["failed"][0]["error"]
    found = {b["nodeid"]: b for b in listing["benchmarks"]}
    assert found[f"{FILE}::test_param[1]"]["name"] == f"{FILE}::test_param"
    assert found[f"{FILE}::test_param[1]"]["parameters"] == {"n": "1"}
    assert found[f"{FILE}::test_param[1]"]["version"]
    # Equal reprs would be one workload: the test is left out, and said to be.
    assert not [nodeid for nodeid in found if "test_same" in nodeid]
    assert {"module": f"{FILE}::test_same", "error": rt.EQUAL_REPRS} in listing["failed"]
    # The marker's plain settings are kept, the others dropped.
    assert found[f"{FILE}::test_marked"]["declared"] == {"min_rounds": 5}
    assert found[f"{FILE}::test_marked"]["parameters"] == {}


def test_main(root, capsys):
    rt.main(["list", str(root), FILE])
    listing = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert f"{FILE}::test_plain" not in {b["nodeid"] for b in listing["benchmarks"]}
    with pytest.raises(SystemExit, match="unknown command 'run'"):
        rt.main(["run", str(root), FILE])


@pytest.mark.parametrize(
    ("name", "requested"),
    [("test_pedantic_requested", {"pedantic": {"rounds": 50, "iterations": 10}}), ("test_pedantic_plain", {})],
)
def test_pedantics_precision_is_recorded_where_it_is_not_the_default(root, tmp, name, requested):
    runner, facts = Runner(), {}
    assert rt.run_case(runner, str(root), f"{FILE}::{name}", str(tmp / "skipped.json"), facts) == 0
    assert facts == requested and len(runner.timed) == 1


@pytest.mark.parametrize(
    "name",
    ["test_param[2]", "test_marked", "test_pedantic_plain", "test_pedantic_setup", "test_pedantic_teardown_only"],
)
def test_timed(root, tmp, name):
    code, timed, skipped = case(root, name, tmp)
    assert code == 0 and skipped is None
    assert [n for n, _ in timed] == [f"{FILE}::{name}"] and timed[0][1] >= 0


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("test_twice", "can only be used once per test"),
        ("test_pedantic_setup_and_args", "if `setup` returns the arguments"),
        ("test_weave", "does not run benchmark.weave"),
        ("test_stats", "has no 'stats'"),
        ("test_never", "never calls it"),
        ("test_raises_inside", "its function raised"),
        ("test_unknown", "fixture 'no_such_fixture' not found"),
        ("test_missing", "pytest did not collect"),
    ],
)
def test_failed(root, tmp, capsys, name, message):
    code, _, skipped = case(root, name, tmp)
    assert code == 1 and skipped is None
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("calibrating", [None, "calibrate_loops", "recalibrate_loops"])
def test_pedantic_setup_counts_only_while_pyperf_calibrates(root, tmp, calibrating):
    """Else pyperf's calibration, which grows `loops` until the time returned is long enough, would
    run a slow setup around a fast call for ever. It recalibrates after calibrating warmups (PyPy)."""
    code, timed, _ = case(root, "test_pedantic_slow_setup", tmp, Runner(calibrating))
    assert code == 0 and (timed[0][1] >= 0.02) == bool(calibrating)


def test_a_conftest_benchmark_fixture_is_named(root, tmp, capsys):
    (root / "conftest.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef benchmark():\n    return lambda f, *a, **k: f(*a, **k)\n"
    )
    code, timed, _ = case(root, "test_marked", tmp)
    assert (code, timed) == (1, []) and "is not benchx's (a conftest.py's own?)" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("name", "reason"),
    [("test_skip", "Skipped: not today"), ("test_skip_inside", "Skipped: inside"), ("test_xfail_early", "xfail")],
)
def test_skipped(root, tmp, name, reason):
    code, timed, skipped = case(root, name, tmp)
    assert (code, timed, skipped) == (0, [], {"reason": reason})


@pytest.mark.parametrize("name", ["test_xfail_timed", "test_skip_timed"])
def test_skipped_after_timing_keeps_it(root, tmp, name):
    code, timed, skipped = case(root, name, tmp)
    assert code == 0 and skipped is None and len(timed) == 1


def test_a_module_that_fails_to_import_says_why(root, tmp, capsys):
    runner = Runner()
    code = rt.run_case(runner, str(root), "benchmarks/test_rt_broken.py::test_x", str(tmp / "skipped.json"))
    assert code == 1 and "No module named 'no_such_module'" in capsys.readouterr().err


def test_another_tests_collection_error_in_the_file_does_not_stop_the_case(root, tmp):
    (root / "benchmarks" / "test_rt_suite.py").write_text(
        SUITE + '\n@pytest.mark.parametrize("y", [1])\nclass TestBroken:\n    def test_a(self):\n        pass\n'
    )
    code, timed, skipped = case(root, "test_marked", tmp)
    assert code == 0 and skipped is None and len(timed) == 1


def test_a_session_that_stops_after_timing_is_an_error(root, tmp, capsys):
    (root / "conftest.py").write_text(
        "import pytest\n\n@pytest.fixture(autouse=True)\ndef stop():\n    yield\n    pytest.exit('stop')\n"
    )
    code, timed, _ = case(root, "test_marked", tmp)
    assert code == 1 and len(timed) == 1 and "pytest exited 2" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-x --strict-markers --doctest-modules --nope"\n'),
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-p pytest_benchmark.plugin --benchmark-skip"\n'),
        ("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-p xdist.plugin -n 2 -p pytest_cov --cov=."\n'),
        ("benchmarks/pytest.ini", "[pytest]\npython_functions = nothing_*\n"),
        ("conftest.py", 'pytest_plugins = ["pytest_benchmark.plugin", "pytest_codspeed.plugin"]\n'),
    ],
)
def test_the_projects_configuration_and_other_plugins_are_not_read(root, tmp, monkeypatch, file, text):
    """Neither its configuration file nor PYTEST_ADDOPTS; nor the plugins that would time, trace or
    distribute the test, however the project loads them; nor pytest's cache."""
    monkeypatch.setenv("PYTEST_ADDOPTS", "--nope")
    (root / file).write_text(text)
    listing = rt.list_suite(str(root), ".")
    assert {f["module"] for f in listing["failed"]} == {"benchmarks/test_rt_broken.py", f"{FILE}::test_same"}
    assert f"{FILE}::test_other_markers" in {b["nodeid"] for b in listing["benchmarks"]}
    code, timed, skipped = case(root, "test_other_markers", tmp)
    assert code == 0 and skipped is None and len(timed) == 1
    assert not (root / ".coverage").exists() and not (root / ".pytest_cache").exists()


def _fixture(runner, **module):
    node = types.SimpleNamespace(name="test_case", module=types.SimpleNamespace(**module))
    return rt.Fixture(runner, "test_case", node)


@pytest.mark.parametrize("pedantic", [False, True])
@pytest.mark.parametrize("keywords", [False, True])
def test_fixture_freezes_the_choice_and_preserves_the_target_result(pedantic, keywords):
    calls, waits = [], []

    def target(**kwargs):
        calls.append((kwargs, object()))
        return calls[-1][1]

    runner = Runner()
    benchmark = _fixture(runner)
    assert benchmark.meter is None
    benchmark.meter = types.SimpleNamespace(name="lab:example", sync=lambda value: waits.append(value))
    kwargs = {"meter": "for the target"} if keywords else {}
    result = benchmark.pedantic(target, kwargs=kwargs) if pedantic else benchmark(target, **kwargs)
    assert calls == [(kwargs, waits[0]), (kwargs, waits[1])]
    assert result is waits[-1]
    assert runner.metadata == {
        "benchx_meter": "lab:example",
        "benchx_synchronization": "per-call",
        "benchx_timer": "perf_counter",
    }
    with pytest.raises(RuntimeError, match="set benchmark.meter before"):
        benchmark.meter = None


@pytest.mark.parametrize("calibrating", [None, "calibrate_loops", "recalibrate_loops"])
def test_pedantic_waits_on_the_current_setup_before_teardown(monkeypatch, calibrating):
    events = []
    ticks = 0
    active = None

    def clock():
        return ticks

    def register(registry):
        events.append("register")
        registry.register(types.SimpleNamespace(name="lab:live", sync=wait))

    def setup():
        nonlocal ticks, active
        ticks += 100
        events.append("setup")
        active = object()
        return (active,), {"meter": "user"}

    def target(handle, *, meter):
        nonlocal ticks
        assert handle is active and meter == "user"
        ticks += 2
        events.append("call")
        return handle

    def wait(value):
        nonlocal ticks
        assert value is active
        ticks += 3
        events.append("wait")

    def teardown(handle, *, meter):
        nonlocal ticks
        assert handle is active and meter == "user"
        ticks += 200
        events.append("teardown")

    monkeypatch.setattr(rt, "time", types.SimpleNamespace(perf_counter=clock))
    monkeypatch.setattr(rt.params_, "timed_loop", functools.partial(rt.params_.timed_loop, timer=clock))
    runner = Runner(calibrating)
    benchmark = _fixture(runner, benchx_register_meters=register)
    benchmark.meter = "lab:live"
    assert benchmark.pedantic(target, setup=setup, teardown=teardown) is active
    assert events == ["register"] + ["setup", "call", "wait", "teardown"] * 2
    assert runner.timed == [("test_case", 610 if calibrating else 10)]


def test_pedantic_tears_down_after_a_wait_raises():
    def fail(value):
        raise ValueError("wait failed")

    events = []
    benchmark = _fixture(Runner())
    benchmark.meter = types.SimpleNamespace(name="lab:wait", sync=fail)
    with pytest.raises(ValueError, match="wait failed"):
        benchmark.pedantic(lambda: None, teardown=lambda: events.append("teardown"))
    assert not benchmark.done and events == ["teardown"]


def test_pedantic_rebinding_releases_synchronized_results_without_cyclic_gc():
    class Array:
        pass

    seen = []

    def target(x):
        assert all(ref() is None for ref in seen)
        return x

    benchmark = _fixture(Runner())
    benchmark.meter = types.SimpleNamespace(name="lab:wait", sync=lambda value: seen.append(weakref.ref(value)))
    enabled = gc.isenabled()
    gc.disable()
    try:
        result = benchmark.pedantic(target, setup=lambda: ((Array(),), {}))
        assert len(seen) == 2 and seen[-1]() is result
    finally:
        if enabled:
            gc.enable()


def test_an_unknown_meter_fails_before_pedantic_setup():
    runner = Runner()
    benchmark = _fixture(runner)
    benchmark.meter = "lab:unknown"
    with pytest.raises(ValueError, match="unknown meter"):
        benchmark.pedantic(lambda: None, setup=lambda: pytest.fail("setup called"))
    assert runner.timed == [] and runner.metadata == {}
