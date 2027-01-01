"""`bx bench --adapter pytest-benchmark`: tests in pytest-benchmark's language, run by pytest, timed by pyperf (#88)."""

import json
import os
import re
import textwrap
from pathlib import Path

import pytest

pytest.importorskip("pyperf")

from benchx import bench, cli, core, harnesses
from benchx.adapters import pytestbench
from conftest import git

CONFTEST = textwrap.dedent("""
    import pytest

    @pytest.fixture
    def data():
        return list(range(200))[::-1]
""")
SUITE = textwrap.dedent("""
    import pytest

    @pytest.mark.parametrize("n", [10, 100])
    def test_sorted(benchmark, n):
        result = benchmark(sorted, list(range(n))[::-1])
        assert result[0] == 0  # benchmark(...) returns what the function returned

    def test_fixture(benchmark, data):
        benchmark(sorted, data)

    @pytest.mark.benchmark(min_rounds=5)
    def test_skip(benchmark):
        pytest.skip("not today")

    def test_fails(benchmark):
        benchmark(lambda: 1)
        assert False, "boom"

    def test_pedantic(benchmark):
        assert benchmark.pedantic(sorted, args=([3, 2, 1],), rounds=1) == [1, 2, 3]

    def test_weave(benchmark):
        benchmark.weave(sorted)

    def test_never(benchmark):
        pass

    def test_stats(benchmark):
        benchmark(sorted, [])
        benchmark.stats

    def test_unknown(benchmark, no_such_fixture):
        pass

    def test_plain():
        pass
""")
PB = ["bench", "benchmarks", "--adapter", "pytest-benchmark", "--no-project"]
FAST = ["--processes", "2", "--values", "2", "--warmups", "0", "--min-time", "0.001"]
FILE = "benchmarks/test_bm.py"


@pytest.fixture
def suite(tmp, monkeypatch):
    root = tmp / "proj"
    (root / "benchmarks").mkdir(parents=True)
    (root / "benchmarks" / "conftest.py").write_text(CONFTEST)
    (root / "benchmarks" / "test_bm.py").write_text(SUITE)
    monkeypatch.chdir(root)
    return root


def results(root, run_key):
    """(workload name, parameters) -> result, without the runner's load-average siblings."""
    return {
        (
            d["coordinates"]["workload"]["name"],
            json.dumps(d["coordinates"]["workload"].get("parameters", {}), sort_keys=True),
        ): d
        for d in (json.loads(p.read_text()) for p in (root / "results" / run_key).glob("*.json"))
        if d.get("schema_version") != "benchx/work-order/0.1.0" and d["measurement"].get("kind") != "condition"
    }


def test_registered_and_timed_as_pyperf():
    assert harnesses.get("pytest-benchmark") is harnesses.PYTEST_BENCHMARK
    assert harnesses.same_family("pytest-benchmark", "pyperf")
    assert harnesses.PYTEST_BENCHMARK.precision(None) == pytestbench.default_precision()


def test_exact_names_take_parametrizations():
    pattern = harnesses.exact_filter([f"{FILE}::test_sorted"], harnesses.PYTEST_BENCHMARK.ARGUMENTS)
    assert re.search(pattern, f"{FILE}::test_sorted[10]")
    assert re.search(pattern, f"{FILE}::test_sorted")
    assert not re.search(pattern, f"{FILE}::test_sorted_fast")
    assert not re.search(pattern, f"{FILE}::test_sorted(10)")
    pattern = harnesses.exact_filter([f"{FILE}::TestSort"], harnesses.PYTEST_BENCHMARK.ARGUMENTS)
    assert re.search(pattern, f"{FILE}::TestSort::test_m[1]")
    assert not re.search(pattern, f"{FILE}::TestSortFast::test_m")


def test_tests_target(suite, tmp):
    assert bench.tests_target(suite / "benchmarks" / "test_bm.py", tree=suite) == (str(suite), FILE)
    assert bench.tests_target(suite / "benchmarks", tree=suite) == (str(suite), "benchmarks")
    with pytest.raises(bench.SessionError, match="no such test file"):
        bench.tests_target(tmp / "missing")
    with pytest.raises(bench.SessionError, match="not inside the tree"):
        bench.tests_target(suite / "benchmarks", tree=tmp / "elsewhere")


def test_runs_every_benchmark_test(suite, capsys):
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "all", "--no-ingest", *FAST]) == cli.EXIT_OK
    capsys.readouterr()
    found = results(suite, "all")
    for document in found.values():
        assert core.check(document, "measurement-result") == []
    # The test without the benchmark fixture is not a case.
    assert {name for name, _ in found} == {
        f"{FILE}::test_{name}"
        for name in ("sorted", "fixture", "skip", "fails", "pedantic", "weave", "never", "stats", "unknown")
    }
    # One case per parametrization; the workload name is the node id without its [...].
    sorted_ = {k[1]: d for k, d in found.items() if k[0] == f"{FILE}::test_sorted"}
    assert sorted(sorted_) == [json.dumps({"n": "10"}), json.dumps({"n": "100"})]
    one = sorted_[json.dumps({"n": "10"})]
    assert one["measurement"]["status"] == "success"
    assert len(one["measurement"]["observations"]) == 4
    protocol = one["coordinates"]["protocol"]
    assert protocol["harness"]["name"] == "pyperf"
    assert protocol["repetitions"]["levels"] == [{"unit": "process", "n": 2}, {"unit": "value", "n": 2}]
    assert protocol["pytest_benchmark"]["benchmark_version"]
    assert {"driver", "pytest-runtime", "params-helper", "pytest-case"} <= {
        a["kind"] for a in one["provenance"]["artifacts"]
    }
    # A conftest fixture reached the test.
    assert found[(f"{FILE}::test_fixture", "{}")]["measurement"]["status"] == "success"

    def outcome(name):
        document = found[(f"{FILE}::test_{name}", "{}")]
        measurement = document["measurement"]
        return measurement["status"], measurement.get("reason"), document["provenance"]["info"].get("message", "")

    assert outcome("skip") == ("skipped", "harness.skipped", "Skipped: not today")
    status, reason, message = outcome("fails")
    assert (status, reason) == ("error", "harness.error") and message.startswith("AssertionError: boom")
    assert outcome("pedantic")[0] == "success"
    status, reason, message = outcome("weave")
    assert status == "error" and message.startswith("NotImplementedError: benchx does not run benchmark.weave")
    status, reason, message = outcome("never")
    assert status == "error" and "never calls it" in message
    status, reason, message = outcome("stats")
    assert status == "error" and "no 'stats'" in message
    assert outcome("unknown") == ("error", "harness.error", "fixture 'no_such_fixture' not found")
    # The marker's settings are recorded, not applied.
    skip = found[(f"{FILE}::test_skip", "{}")]
    assert skip["provenance"]["info"]["pytest_benchmark"]["declared"] == {"min_rounds": 5}


def test_filter_and_case_names(suite, capsys, monkeypatch):
    assert (
        cli.main(
            [
                *PB,
                "--tree",
                str(suite),
                "--filter",
                "test_sorted",
                "--exclude",
                r"\[100\]",
                "--run-key",
                "f",
                "--no-ingest",
                *FAST,
            ]
        )
        == cli.EXIT_OK
    )
    assert list(results(suite, "f")) == [(f"{FILE}::test_sorted", json.dumps({"n": "10"}))]
    names = [f"{FILE}::test_sorted", f"{FILE}::test_fixture"]
    assert cli.main([*PB, *names, "--tree", str(suite), "--run-key", "n", "--no-ingest", *FAST]) == cli.EXIT_OK
    assert sorted(results(suite, "n")) == [
        (f"{FILE}::test_fixture", "{}"),
        (f"{FILE}::test_sorted", json.dumps({"n": "10"})),
        (f"{FILE}::test_sorted", json.dumps({"n": "100"})),
    ]
    # pytest's FILE::TEST as the path, from a directory below the tree.
    monkeypatch.chdir(suite / "benchmarks")
    argv = [
        "bench",
        "test_bm.py::test_sorted[100]",
        "--adapter",
        "pytest-benchmark",
        "--no-project",
        "--tree",
        str(suite),
    ]
    assert cli.main([*argv, "--run-key", "p", "--out", str(suite / "results" / "p"), "--no-ingest", *FAST]) == 0
    assert list(results(suite, "p")) == [(f"{FILE}::test_sorted", json.dumps({"n": "100"}))]


def test_no_benchmark_tests_is_refused(suite, capsys):
    (suite / "benchmarks" / "test_bm.py").write_text("def test_plain():\n    pass\n")
    assert cli.main([*PB, "--tree", str(suite), "--no-ingest", *FAST]) == cli.EXIT_REFUSED
    assert "none requests the benchmark fixture" in capsys.readouterr().err


def test_the_projects_pytest_configuration_is_not_read(suite, capsys):
    """Its addopts would make the run another one: here, options pytest rejects, a cache, xdist's workers."""
    (suite / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts = "--no-such-option --ff -n 2"\n')
    assert (
        cli.main([*PB, "--tree", str(suite), "--filter", "fixture", "--run-key", "c", "--no-ingest", *FAST])
        == cli.EXIT_OK
    )
    assert results(suite, "c")[(f"{FILE}::test_fixture", "{}")]["measurement"]["status"] == "success"
    assert not (suite / ".pytest_cache").exists()


def test_an_internal_error_is_refused_with_its_exception(suite, capsys):
    with open(suite / "benchmarks" / "conftest.py", "a") as f:
        f.write("\ndef pytest_collection_modifyitems(items):\n    raise ValueError('boom')\n")
    assert cli.main([*PB, "--tree", str(suite), "--no-ingest", *FAST]) == cli.EXIT_REFUSED
    assert "(exit 3): ValueError: boom" in capsys.readouterr().err


def test_a_conftest_that_fails_to_import_is_refused(suite, capsys):
    (suite / "benchmarks" / "conftest.py").write_text("import no_such_module\n")
    assert cli.main([*PB, "--tree", str(suite), "--no-ingest", *FAST]) == cli.EXIT_REFUSED
    assert "(exit 4): ModuleNotFoundError: No module named 'no_such_module'" in capsys.readouterr().err


def test_a_conftest_that_implements_pytest_benchmarks_hooks_is_refused(suite, capsys):
    """pytest-benchmark is not loaded, so pytest does not know its hooks."""
    with open(suite / "benchmarks" / "conftest.py", "a") as f:
        f.write("\ndef pytest_benchmark_update_json(config, benchmarks, output_json):\n    pass\n")
    assert cli.main([*PB, "--tree", str(suite), "--no-ingest", *FAST]) == cli.EXIT_REFUSED
    assert "unknown hook 'pytest_benchmark_update_json'" in capsys.readouterr().err


def test_a_module_that_fails_to_import_is_left_out(suite, capsys):
    """pytest stops a session with a collection error (exit 2); the module is warned about and left
    out, and the other modules' cases still run."""
    (suite / "benchmarks" / "test_broken.py").write_text("import no_such_module\n")
    assert (
        cli.main([*PB, "--tree", str(suite), "--filter", "fixture", "--run-key", "b", "--no-ingest", *FAST])
        == cli.EXIT_OK
    )
    assert "skipped benchmarks/test_broken.py: ModuleNotFoundError: No module named" in capsys.readouterr().err
    assert results(suite, "b")[(f"{FILE}::test_fixture", "{}")]["measurement"]["status"] == "success"


def test_an_xfailed_test_keeps_its_timing(suite, capsys):
    """pytest reports an xfailed test as skipped: what the fixture timed before it failed is kept,
    and one that failed before timing anything is skipped."""
    (suite / "benchmarks" / "test_bm.py").write_text(
        textwrap.dedent("""
            import pytest

            @pytest.mark.xfail(reason="known")
            def test_timed(benchmark):
                benchmark(sorted, [3, 2, 1])
                assert False

            @pytest.mark.xfail(reason="known")
            def test_early(benchmark):
                assert False
        """)
    )
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "x", "--no-ingest", *FAST]) == cli.EXIT_OK
    found = results(suite, "x")
    assert found[(f"{FILE}::test_timed", "{}")]["measurement"]["status"] == "success"
    early = found[(f"{FILE}::test_early", "{}")]
    assert early["measurement"]["status"] == "skipped"
    assert early["provenance"]["info"]["message"] == "xfail: known"


def test_pedantic_setup_and_teardown_run_untimed_around_every_call(suite, capsys):
    """setup's (args, kwargs) are the call's, a fresh list each time, so sorting in place
    never sees a sorted one; teardown gets the same arguments."""
    (suite / "benchmarks" / "test_bm.py").write_text(
        textwrap.dedent("""
            import time

            def test_setup(benchmark):
                calls = []

                def setup():
                    time.sleep(0.002)  # would dominate the timing if it were timed
                    return (list(range(100, 0, -1)),), {}

                def teardown(data):
                    assert data == sorted(data)
                    calls.append(data)

                benchmark.pedantic(list.sort, setup=setup, teardown=teardown, rounds=3, iterations=1)
                assert calls
        """)
    )
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "p", "--no-ingest", *FAST]) == cli.EXIT_OK
    document = results(suite, "p")[(f"{FILE}::test_setup", "{}")]
    assert document["measurement"]["status"] == "success"
    observations = document["measurement"]["observations"]
    assert len(observations) == 4 and all(o["value"] < 0.002 for o in observations)
    # pedantic's rounds are recorded, not applied; its iterations=1 is pytest-benchmark's default
    assert document["provenance"]["info"]["pytest_benchmark"]["pedantic"] == {"rounds": 3}


COLLECTOR = textwrap.dedent("""
    import gc

    def test_plain(benchmark):
        def f():
            if not gc.isenabled():
                raise RuntimeError("the collector was off")
        benchmark(f)

    def test_pedantic(benchmark):
        def setup():
            if not gc.isenabled():
                raise RuntimeError("the collector was off in setup")
            return (), {}

        def f():
            if not gc.isenabled():
                raise RuntimeError("the collector was off")
        benchmark.pedantic(f, setup=setup)
""")


def test_the_collector_is_off_while_calls_are_timed_and_on_in_setup(suite):
    (suite / "benchmarks" / "test_bm.py").write_text(COLLECTOR)
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "gc", "--no-ingest", *FAST]) == cli.EXIT_OK
    found = results(suite, "gc")
    # off by default, so each function saw it off; the setup before a call saw it as found (on)
    assert found[(f"{FILE}::test_plain", "{}")]["measurement"]["status"] == "error"
    assert found[(f"{FILE}::test_pedantic", "{}")]["measurement"]["status"] == "error"
    assert {d["coordinates"]["protocol"]["gc"] for d in found.values()} == {"disabled"}
    # the call raised, not setup, which ran before it with the collector as found
    message = found[(f"{FILE}::test_pedantic", "{}")]["provenance"]["info"]["message"]
    assert message == "RuntimeError: the collector was off"


def test_the_config_files_gc_enabled_leaves_the_collector_as_found(suite):
    (suite / "benchmarks" / "test_bm.py").write_text(COLLECTOR)
    (suite / "benchx.conf.json").write_text(
        json.dumps(
            {
                "schema_version": "benchx/config/0.1.0",
                "adapter": {"name": "pytest-benchmark", "precision": {"gc": "enabled"}},
            }
        )
    )
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "gc", "--no-ingest", *FAST]) == cli.EXIT_OK
    found = results(suite, "gc")
    assert {d["measurement"]["status"] for d in found.values()} == {"success"}
    assert {d["coordinates"]["protocol"]["gc"] for d in found.values()} == {"enabled"}


def test_a_test_whose_parameters_have_the_same_repr_is_left_out(suite, capsys):
    """They would be one workload, and which pytest id each kept is no identity to keep a series by."""
    (suite / "benchmarks" / "test_bm.py").write_text(
        textwrap.dedent("""
            import pytest

            class Same:
                def __init__(self, n):
                    self.n = n
                def __repr__(self):
                    return "Same(...)"

            @pytest.mark.parametrize("x", [Same(1), Same(2)], ids=["one", "two"])
            def test_same(benchmark, x):
                benchmark(lambda: x.n)

            def test_other(benchmark):
                benchmark(sorted, [])
        """)
    )
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "s", "--no-ingest", *FAST]) == cli.EXIT_OK
    assert f"skipped {FILE}::test_same: two of its parametrizations have the same repr()" in capsys.readouterr().err
    assert list(results(suite, "s")) == [(f"{FILE}::test_other", "{}")]


def variants_command(suite, source, path="benchmarks"):
    (suite / FILE).write_text(textwrap.dedent(source))
    git(suite, "init", "-q")
    git(suite, "add", "benchmarks")
    git(suite, "commit", "-qm", "suite")
    target = ["compare", ".", "--profile", "variants", "--adapter", "pytest-benchmark", "--suite", path]
    flags = ["--processes", "1", "--values", "2", "--loops", "5", "--warmups", "0"]
    return [*target, *flags, "--rounds", "2", "--min-rounds", "2", "--run-key", "v", "--no-ingest", "--json"]


def test_variants_infers_the_parameter_and_runs_only_the_selected_node_ids(suite, capsys):
    argv = variants_command(
        suite,
        """
        import pytest

        ids = [getattr(pytest, "HIDDEN_PARAM", "first"), "a+b?", "third"]

        @pytest.mark.parametrize("role", ["z", "a", "omit"], ids=ids)
        def test_role(benchmark, role):
            benchmark(sum, range(100))

        def test_other(benchmark):
            pytest.fail("no role")
        """,
        path=FILE,
    )
    assert cli.main([*argv, "--exclude", "third"]) == cli.EXIT_OK
    captured = capsys.readouterr()
    assert "varying: role (the only parameter)" in captured.err
    assert f"not run on either side (no parameter role): {FILE}::test_other" in captured.err
    doc = json.loads(captured.out)
    assert not core.check(doc, "comparison-document") and not doc["failed_invariants"]
    assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == ("'z'", "'a'")
    (unit,) = doc["units"]
    assert unit["workload"] == {"name": f"{FILE}::test_role"}
    assert unit["details"]["rounds"] == 2
    # A hidden id looks like a bare name. Expanding it to every parametrization
    # would run both sides and even bring back the excluded third value.
    out = suite / "results" / "v"
    measured = [json.loads(p.read_text()) for p in out.glob("*wall-time*.json")]
    assert sorted((d["procedure"]["slot"], d["coordinates"]["workload"]["parameters"]["role"]) for d in measured) == [
        (0, "'z'"),
        (1, "'a'"),
        (2, "'a'"),
        (3, "'z'"),
    ]
    read = ["compare", "--run-key", "v", "--profile", "variants", "--baseline", "'z'", "--min-rounds", "2"]
    assert cli.main([*read, "--json", "--results", str(out)]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out) == doc


def test_variants_uses_fixture_values_and_keeps_other_parameters_separate(suite, capsys):
    argv = variants_command(
        suite,
        """
        import pytest

        @pytest.fixture(params=["list", "tuple"], ids=["first", "second"])
        def impl(request):
            return {"list": list, "tuple": tuple}[request.param]

        class TestCopy:
            @pytest.mark.parametrize("n", [10, 100])
            def test_copy(self, benchmark, impl, n):
                benchmark(impl, range(n))
        """,
    )
    assert cli.main([*argv, "--vary", "impl", "--baseline", "'tuple'"]) == cli.EXIT_OK
    doc = json.loads(capsys.readouterr().out)
    assert not doc["failed_invariants"] and not doc["missing"]
    assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == ("'tuple'", "'list'")
    assert [u["workload"] for u in doc["units"]] == [
        {"name": f"{FILE}::TestCopy::test_copy", "parameters": {"n": n}} for n in ("10", "100")
    ]
    assert all(u["details"]["rounds"] == 2 for u in doc["units"])


def test_variants_uses_collected_pairs_without_filling_in_a_product(suite, capsys):
    argv = variants_command(
        suite,
        """
        import pytest

        @pytest.mark.parametrize(("role", "n"), [("a", 10), ("b", 10), ("a", 20)])
        def test_sparse(benchmark, role, n):
            benchmark(sum, range(n))
        """,
    )
    assert cli.main([*argv, "--vary", "role"]) == cli.EXIT_OK
    doc = json.loads(capsys.readouterr().out)
    assert not doc["failed_invariants"]
    (unit,) = doc["units"]
    assert unit["workload"]["parameters"] == {"n": "10"}
    (missing,) = doc["missing"]
    assert missing["side"] == "contender" and missing["workload"]["parameters"] == {"n": "20"}


@pytest.mark.parametrize(
    "flags, message",
    [
        ([], "several workload parameters"),
        (["--vary", "other"], "no selected benchmark declares a parameter 'other'"),
        (["--vary", "role"], "must take the same two values of role"),
        (["--vary", "role", "--filter", "first"], "must take the same two values of role"),
        (["--vary", "role", "--filter", "test_pair|first"], "must take the same two values of role"),
        (["--vary", "role", "--exclude", "third", "--baseline", "first"], "use one of: 'a', 'b'"),
    ],
)
def test_variants_refuses_invalid_selections_before_running(suite, capsys, flags, message):
    argv = variants_command(
        suite,
        """
        import pytest

        @pytest.mark.parametrize("role", ["a", "b", "c"], ids=["first", "second", "third"])
        @pytest.mark.parametrize("n", [1, 2])
        def test_roles(benchmark, role, n):
            pytest.fail("should not run")

        @pytest.mark.parametrize("role", ["a", "b"], ids=["first", "second"])
        def test_pair(benchmark, role):
            pytest.fail("should not run")
        """,
    )
    assert cli.main([*argv, *flags]) == cli.EXIT_REFUSED
    assert message in capsys.readouterr().err
    assert not (suite / "results" / "v" / "orders").exists()


def test_the_tree(suite):
    """As for asv's benchmark directory: the git checkout, else the directory holding PATH, so
    `bx bench benchmarks` and `bx bench . --suite benchmarks` name the same cases."""
    if bench.snapshot._run(["git", "rev-parse", "--show-toplevel"], cwd=suite):
        pytest.skip("the temporary directory is inside a git checkout")
    assert bench.tests_target(suite / "benchmarks") == (str(suite), "benchmarks")
    assert bench.tests_target(suite / "benchmarks" / "test_bm.py") == (str(suite / "benchmarks"), "test_bm.py")
    bench.snapshot._run(["git", "init", "-q"], cwd=suite)
    (suite / "benchmarks" / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")  # not read
    assert bench.tests_target(suite) == (str(suite), ".")
    assert bench.tests_target(suite / "benchmarks" / "test_bm.py") == (str(suite), FILE)


def test_a_test_node_and_filter_are_refused(suite, capsys):
    argv = ["bench", f"{FILE}::test_sorted", "--adapter", "pytest-benchmark", "--filter", "100"]
    assert cli.main(argv) == cli.EXIT_REFUSED
    assert "a FILE::TEST target names a case" in capsys.readouterr().err


def test_tests_outside_the_target_are_refused(suite, tmp):
    """pytest names tests relative to its rootdir, the target, whose configuration applies to them."""
    (tmp / "elsewhere.py").write_text("def test_x(benchmark):\n    benchmark(sorted, [])\n")
    with pytest.raises(pytestbench.Unsupported, match="outside the target"):
        pytestbench.locate(suite, "../elsewhere.py", dict(os.environ))


def test_runs_from_the_checkout(suite, capsys):
    """As `pytest` usually is: a path relative to the checkout opens, at import and in the test.
    `benchmark(fn, ...)` passes any keyword argument on, and `disabled` is False."""
    (suite / "data.txt").write_text("3 1 2")
    (suite / "benchmarks" / "test_bm.py").write_text(
        textwrap.dedent("""
            DATA = open("data.txt").read()

            def test_cwd(benchmark):
                assert not benchmark.disabled
                assert benchmark(lambda function: sorted(function.split()), function=DATA) == ["1", "2", "3"]
        """)
    )
    assert cli.main([*PB, "--tree", str(suite), "--run-key", "w", "--no-ingest", *FAST]) == cli.EXIT_OK
    assert results(suite, "w")[(f"{FILE}::test_cwd", "{}")]["measurement"]["status"] == "success"
    assert not (suite / ".pytest_cache").exists()


def test_xp_bench_selects_by_fixture_before_regular_and_pedantic_calls(suite):
    # The original fixed-meter fixture still works. Install stand-ins only in the
    # target interpreter so this exercises discovery and real pyperf workers on CPU.
    (suite / FILE).write_text(
        textwrap.dedent("""
        import sys
        from types import ModuleType, SimpleNamespace
        import pytest

        events = []
        def ones(shape, dtype):
            assert shape == (256, 256) and dtype == "float32"
            events.append("prepare")
            return object()

        def matmul(x, y):
            assert x is y
            events.append("call")
            return x

        def current_stream():
            assert events == ["prepare"]
            events.append("capture")
            return SimpleNamespace(synchronize=lambda: events.append("wait"))

        for name in ["numpy", "torch", "jax.numpy", "cupy"]:
            module = sys.modules[name] = ModuleType(name)
            module.ones, module.matmul, module.float32 = ones, matmul, "float32"
        jax = sys.modules["jax"] = ModuleType("jax")
        jax.numpy = sys.modules["jax.numpy"]
        jax.block_until_ready = lambda result: events.append("wait")
        sys.modules["cupy"].cuda = SimpleNamespace(get_current_stream=current_stream)

        @pytest.fixture(params=["numpy", "torch", "jax.numpy", "cupy"])
        def xp(request):
            return pytest.importorskip(request.param)

        @pytest.fixture
        def xp_bench(benchmark, xp):
            assert not events
            meters = {"jax.numpy": "bx:jax", "cupy": "bx:cupy"}
            benchmark.meter = meters.get(xp.__name__)
            return benchmark

        def check(xp):
            setup = ["prepare", "capture"] if xp.__name__ == "cupy" else ["prepare"]
            calls = ["call", "wait"] if xp.__name__ in ("jax.numpy", "cupy") else ["call"]
            assert events == setup + calls * 9

        def test_matmul(xp, xp_bench):
            x = xp.ones((256, 256), dtype=xp.float32)
            assert xp_bench(xp.matmul, x, x) is x
            check(xp)

        @pytest.fixture
        def renamed(xp_bench):
            return xp_bench

        def test_pedantic(xp, renamed):
            x = xp.ones((256, 256), dtype=xp.float32)
            assert renamed.pedantic(xp.matmul, args=(x, x)) is x
            check(xp)
    """)
    )
    flags = ["--processes", "1", "--values", "2", "--warmups", "1", "--loops", "3"]
    assert cli.main([*PB, "--run-key", "xp", "--no-ingest", *flags]) == cli.EXIT_OK
    found = results(suite, "xp")
    names = {"numpy": None, "torch": None, "jax.numpy": "bx:jax", "cupy": "bx:cupy"}
    for test in ("test_matmul", "test_pedantic"):
        for xp, meter in names.items():
            doc = found[(f"{FILE}::{test}", json.dumps({"xp": repr(xp)}))]
            assert doc["measurement"]["status"] == "success", doc["provenance"]["info"].get("message")
            uri = next(a["uri"] for a in doc["provenance"]["artifacts"] if a["kind"] == "native-output")
            md = json.loads(Path(uri.removeprefix("file://")).read_text())["metadata"]
            assert md["benchx_synchronization"] == ("per-call" if meter else "none")
            assert md.get("benchx_meter") == meter
            protocol = doc["coordinates"]["protocol"]
            assert doc["producer"]["mapping_version"] == "pytest-on-pyperf/v2"
            assert protocol["synchronization"] == md["benchx_synchronization"]
            assert protocol.get("meter") == meter
            assert protocol["timer"] == "perf_counter"
            assert protocol["pytest_benchmark"]["benchmark_version"]


def test_a_custom_meter_uses_the_test_module_and_skips_do_not_resolve(suite):
    (suite / FILE).write_text(
        textwrap.dedent("""
        import pytest

        events = []
        class Wait:
            name = "lab:wait"
            def sync(self, value):
                assert value == 42
                events.append("wait")

        def benchx_register_meters(registry):
            events.append("register")
            registry.register(Wait())

        def test_registered(benchmark):
            benchmark.meter = "lab:wait"
            assert benchmark(lambda: 42) == 42
            assert events == ["register", "wait", "wait"]

        def test_missing(benchmark):
            benchmark.meter = "lab:unknown"
            pytest.importorskip("no_such_array_backend")
            benchmark(lambda: 42)

        def test_unknown(benchmark):
            benchmark.meter = "lab:unknown"
            benchmark(lambda: 42)
    """)
    )
    flags = ["--processes", "1", "--values", "1", "--warmups", "0", "--loops", "2"]
    assert cli.main([*PB, "--run-key", "hook", "--no-ingest", *flags]) == cli.EXIT_OK
    found = results(suite, "hook")
    registered = found[(f"{FILE}::test_registered", "{}")]
    assert registered["measurement"]["status"] == "success"
    assert registered["coordinates"]["protocol"]["meter"] == "lab:wait"
    missing = found[(f"{FILE}::test_missing", "{}")]
    assert missing["measurement"]["status"] == "skipped"
    unknown = found[(f"{FILE}::test_unknown", "{}")]
    assert unknown["measurement"]["reason"] == "harness.error"
    assert "unknown meter" in unknown["provenance"]["info"]["message"]
    for doc in (missing, unknown):
        assert "synchronization" not in doc["coordinates"]["protocol"]


def test_unversioned_test_preserves_timing_and_reports_mapping_errors_before_stderr():
    metadata = {
        "name": "test_case",
        "unit": "second",
        "benchx_synchronization": "per-call",
        "benchx_timer": "perf_counter",
    }
    native = {
        "benchx_pytest": {"benchmark": {}},
        "metadata": metadata,
        "benchmarks": [{"runs": [{"values": [0.1]}]}],
    }
    run = {"native": native, "timed_out": False, "exit_status": 0, "stderr": "benchx: unrelated message"}
    (out,) = pytestbench.translate("test_case", ["wall-time"], run, 1)
    assert out["measurement"] == {"status": "error", "reason": "adapter.mapping-failed"}
    assert "benchx_meter" in out["info"]["message"]
    assert pytestbench.case_protocol({}, run, "test_case") == {}
    metadata["benchx_meter"] = "lab:wait"
    assert pytestbench.case_protocol({}, run, "test_case") == {
        "timer": "perf_counter",
        "synchronization": "per-call",
        "meter": "lab:wait",
    }


def test_array_meter_defaults_in_conftest(suite):
    """Use the public fixture alias and real workers, with a CPU stand-in for JAX."""
    (suite / "benchmarks" / "conftest.py").write_text(
        "from benchx.pytest import array_meter_defaults as benchx_meter_defaults\n"
    )
    (suite / FILE).write_text(
        textwrap.dedent("""
        import sys
        from types import SimpleNamespace

        def test_wait(benchmark, monkeypatch):
            class Array:
                pass

            waits = []
            jax = SimpleNamespace(Array=Array, block_until_ready=waits.append)
            monkeypatch.setitem(sys.modules, "jax", jax)
            x = Array()
            assert benchmark(lambda *, value: value, value=x) is x
            assert waits == [x] * 9

        def test_override(benchmark):
            benchmark.meter = None
            assert benchmark(abs, -1) == 1
        """)
    )
    flags = ["--processes", "1", "--values", "2", "--warmups", "1", "--loops", "3"]
    assert cli.main([*PB, "--run-key", "arrays", "--no-ingest", *flags]) == cli.EXIT_OK
    found = results(suite, "arrays")
    for test, meter in (("test_wait", "bx:jax"), ("test_override", None)):
        doc = found[(f"{FILE}::{test}", "{}")]
        assert doc["measurement"]["status"] == "success", doc["provenance"]["info"].get("message")
        assert doc["coordinates"]["protocol"].get("meter") == meter
