"""BDD scenario tests covering UC-01 through UC-04 via pytest-bdd."""

import json
import sys
import textwrap
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from benchx import cli, core
from conftest import cases, git, make_build

PYPERF_FAST = ["--processes", "2", "--values", "2", "--loops", "20", "--no-project"]

PARAMETRIZED_PYPERF = textwrap.dedent("""
    def bench_scale(size):
        sum(range(size))

    bench_scale.params = [10, 100]
    bench_scale.param_names = ["size"]
""")

VARIANT_PYPERF = textwrap.dedent("""
    def bench_truncate(role):
        sum(range(10 if role == "baseline" else 2000))

    bench_truncate.params = ["baseline", "variant"]
    bench_truncate.param_names = ["role"]
""")

PLAIN_PYPERF = textwrap.dedent("""
    def bench_a():
        sum(range(100))
""")

COLLECTOR_SCRIPT = textwrap.dedent("""
    import json, os
    print(json.dumps({"summary": {"dep": os.environ.get("FAKE_DEP", "unset")}}))
""")

scenarios(str(Path(__file__).with_name("features")))


@pytest.fixture
def ctx(tmp, monkeypatch):
    """Per-scenario state (workspace path, builds, captured stdio, exit code, parsed doc)."""
    return {"tmp": tmp, "monkeypatch": monkeypatch}


def _init_git_repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    for name, content in files.items():
        file_path = root / name
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "init")
    return root


def _run_cli(ctx: dict, capsys, argv: list[str], *, expect_json: bool = False) -> None:
    capsys.readouterr()
    code = cli.main(argv)
    captured = capsys.readouterr()
    ctx["prev_doc"] = ctx.get("doc")
    ctx["code"] = code
    ctx["out"] = captured.out
    ctx["err"] = captured.err
    ctx["doc"] = json.loads(captured.out) if (expect_json and captured.out.strip()) else None


TWO_PARAMETER_VARIANT_PYPERF = textwrap.dedent("""
    def bench_truncate(role, size):
        sum(range(size if role == "baseline" else 20 * size))

    bench_truncate.params = [["baseline", "variant"], [10, 100]]
    bench_truncate.param_names = ["role", "size"]
""")
ASV_FAST = ["--processes", "2", "--values", "2", "--warmups", "0", "--min-time", "0.001", "--no-project"]
ASV_CONF = '{"version": 1, "project": "uc02", "benchmark_dir": "benchmarks"}\n'
ASV_ONE_PARAM = textwrap.dedent("""
    def time_truncate(role):
        sum(range(10 if role == "baseline" else 2000))

    time_truncate.params = ["baseline", "variant"]
    time_truncate.param_names = ["role"]
""")
ASV_TWO_PARAM = textwrap.dedent("""
    def time_truncate(role, size):
        sum(range(size if role == "baseline" else 20 * size))

    time_truncate.params = [["baseline", "variant"], [10, 100]]
    time_truncate.param_names = ["role", "size"]
""")


def _write_uc04_config(tree, filename, collector=None):
    tree.mkdir(parents=True, exist_ok=True)
    (tree / filename).write_text(PLAIN_PYPERF, encoding="utf-8")
    cfg = {"schema_version": "benchx/config/0.1.0", "adapter": {"name": "pyperf"}}
    if collector is not None:
        cfg["collectors"] = {"deps": {"command": [sys.executable, "-c", COLLECTOR_SCRIPT], **collector}}
    (tree / "benchx.conf.json").write_text(json.dumps(cfg), encoding="utf-8")


def _variant_selectors(mode, values, prefix=""):
    if mode == "case":
        return [[f"{prefix}({v})"] for v in values]
    if mode == "filter":
        return [["--filter", v] for v in values]
    raise ValueError(f"unsupported loop mode: {mode}")


def _run_interleaved_loop(target, selectors, fast, rounds, run_key, *, out=False):
    slot = 0
    for round_ in range(rounds):
        for selector in selectors:
            argv = [
                "bench",
                *target,
                *selector,
                "--run-key",
                run_key,
                "--round",
                str(round_),
                "--slot",
                str(slot),
                *fast,
            ]
            if out:
                argv += ["--out", f"out/call-{slot}"]
            assert cli.main(argv) == cli.EXIT_OK
            slot += 1


@given(parsers.parse('a clean git repository with a parametrized pyperf benchmark "{filename}"'))
def given_parametrized_repo(ctx, filename):
    pytest.importorskip("pyperf")
    tree = _init_git_repo(ctx["tmp"] / "tree", {filename: PARAMETRIZED_PYPERF})
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.parse('a clean git repository with variant benchmark "{filename}"'))
def given_variant_repo(ctx, filename):
    pytest.importorskip("pyperf")
    tree = _init_git_repo(ctx["tmp"] / "tree", {filename: VARIANT_PYPERF})
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.parse('a clean git repository with two-parameter variant benchmark "{filename}"'))
def given_two_param_variant_repo(ctx, filename):
    pytest.importorskip("pyperf")
    tree = _init_git_repo(ctx["tmp"] / "tree", {filename: TWO_PARAMETER_VARIANT_PYPERF})
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given("a clean git repository with ASV one-parameter benchmark")
def given_asv_one_param_repo(ctx):
    pytest.importorskip("asv_runner")
    tree = _init_git_repo(
        ctx["tmp"] / "proj",
        {"asv.conf.json": ASV_CONF, "benchmarks/__init__.py": "", "benchmarks/trunc.py": ASV_ONE_PARAM},
    )
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given("a clean git repository with ASV two-parameter benchmark")
def given_asv_two_param_repo(ctx):
    pytest.importorskip("asv_runner")
    tree = _init_git_repo(
        ctx["tmp"] / "proj",
        {"asv.conf.json": ASV_CONF, "benchmarks/__init__.py": "", "benchmarks/trunc.py": ASV_TWO_PARAM},
    )
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.parse('two prepared google-benchmark revision builds with a 2x slowdown on "{case_name}"'))
def given_gbench_builds(ctx, repo, case_name):
    tmp = ctx["tmp"]
    base_cases = cases(quiet=1.0e-3)
    head_cases = cases(quiet=2.0e-3)
    ctx["repo"] = repo
    ctx["base_build"] = make_build(tmp / "build-base", repo["wt-base"], base_cases)
    ctx["head_build"] = make_build(tmp / "build-head", repo["wt-head"], head_cases)


@given(parsers.parse('a pyperf project configured with an environment collector on "{filename}"'))
def given_collector_project(ctx, filename):
    pytest.importorskip("pyperf")
    tree = ctx["tmp"] / "tree"
    _write_uc04_config(tree, filename, {})
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.parse('a pyperf project configured without a collector on "{filename}"'))
def given_no_collector_project(ctx, filename):
    pytest.importorskip("pyperf")
    tree = ctx["tmp"] / "tree"
    _write_uc04_config(tree, filename)
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.parse('a pyperf project configured with an expected dep "{expected}" on "{filename}"'))
def given_expected_dep_project(ctx, expected, filename):
    pytest.importorskip("pyperf")
    tree = ctx["tmp"] / "tree"
    _write_uc04_config(tree, filename, {"expect": {"summary": {"dep": expected}}, "on_fail": "warn"})
    ctx["monkeypatch"].chdir(tree)
    ctx["tree"] = tree


@given(parsers.parse('I make an uncommitted edit to "{filename}"'))
def given_uncommitted_edit(ctx, filename):
    path = ctx["tree"] / filename
    path.write_text(path.read_text(encoding="utf-8") + "# uncommitted edit\n", encoding="utf-8")


@given("the contender checkout has uncommitted changes")
def given_dirty_contender_checkout(ctx):
    contender = ctx["repo"]["wt-head"] / "bench.cpp"
    contender.write_text(contender.read_text(encoding="utf-8") + "// uncommitted edit\n", encoding="utf-8")


@given(parsers.parse('I run a single non-alternating bx bench call on "{filename}" with run key "{run_key}"'))
def given_single_bench_call(ctx, filename, run_key):
    assert cli.main(["bench", filename, "--run-key", run_key, *PYPERF_FAST]) == cli.EXIT_OK


@given(
    parsers.parse(
        'I run a {rounds:d}-round interleaved pyperf loop on "{filename}" '
        'by {mode} for "{val_a}" and "{val_b}" under "{run_key}"'
    )
)
def given_pyperf_loop(ctx, rounds, filename, mode, val_a, val_b, run_key):
    selectors = _variant_selectors(mode, (val_a, val_b), prefix="bench_truncate")
    _run_interleaved_loop([filename], selectors, PYPERF_FAST, rounds, run_key)


@given(
    parsers.parse(
        'I run a {rounds:d}-round interleaved pyperf loop with out directories on "{filename}" '
        'by {mode} for "{val_a}" and "{val_b}" under "{run_key}"'
    )
)
def given_pyperf_loop_with_out(ctx, rounds, filename, mode, val_a, val_b, run_key):
    selectors = _variant_selectors(mode, (val_a, val_b), prefix="bench_truncate")
    _run_interleaved_loop([filename], selectors, PYPERF_FAST, rounds, run_key, out=True)


@given(
    parsers.parse(
        'I run a {rounds:d}-round interleaved asv loop by {mode} for "{val_a}" and "{val_b}" under "{run_key}"'
    )
)
def given_asv_loop(ctx, rounds, mode, val_a, val_b, run_key):
    selectors = _variant_selectors(mode, (val_a, val_b), prefix="trunc.time_truncate")
    _run_interleaved_loop([".", "--adapter", "asv"], selectors, ASV_FAST, rounds, run_key)


@given(
    parsers.re(
        r'alternating labeled bench calls for "(?P<side_a>[^"]+)" \("(?P<val_a>[^"]+)"\) '
        r'and "(?P<side_b>[^"]+)" \("(?P<val_b>[^"]+)"\) over (?P<rounds>\d+) rounds? under "(?P<run_key>[^"]+)"'
    )
)
def given_alternating_env_calls(ctx, side_a, val_a, side_b, val_b, rounds, run_key):
    slot = 0
    for round_ in range(int(rounds)):
        for side, dep_value in ((side_a, val_a), (side_b, val_b)):
            ctx["monkeypatch"].setenv("FAKE_DEP", dep_value)
            argv = [
                "bench",
                "mod.py",
                "bench_a",
                "--run-key",
                run_key,
                "--label",
                f"env={side}",
                "--round",
                str(round_),
                "--slot",
                str(slot),
                *PYPERF_FAST,
            ]
            assert cli.main(argv) == cli.EXIT_OK
            slot += 1


@given(
    parsers.re(
        r'alternating labeled bench calls with setup files for "(?P<side_a>[^"]+)" \("(?P<val_a>[^"]+)"\) '
        r'and "(?P<side_b>[^"]+)" \("(?P<val_b>[^"]+)"\) over (?P<rounds>\d+) rounds? under "(?P<run_key>[^"]+)"'
    )
)
def given_alternating_setup_env_calls(ctx, side_a, val_a, side_b, val_b, rounds, run_key):
    setup_files = {}
    for side, dep_value in ((side_a, val_a), (side_b, val_b)):
        path = ctx["tmp"] / f"setup-{side}.json"
        path.write_text(json.dumps({"dep": dep_value}), encoding="utf-8")
        setup_files[side] = path

    slot = 0
    for round_ in range(int(rounds)):
        for side in (side_a, side_b):
            ctx["monkeypatch"].setenv("BENCHX_SETUP_FILE", str(setup_files[side]))
            argv = [
                "bench",
                "mod.py",
                "bench_a",
                "--run-key",
                run_key,
                "--label",
                f"env={side}",
                "--round",
                str(round_),
                "--slot",
                str(slot),
                *PYPERF_FAST,
            ]
            assert cli.main(argv) == cli.EXIT_OK
            slot += 1


@given(
    parsers.re(
        r'non-alternating labeled bench calls for "(?P<side_a>[^"]+)" \("(?P<val_a>[^"]+)"\) '
        r'then "(?P<side_b>[^"]+)" \("(?P<val_b>[^"]+)"\) under "(?P<run_key>[^"]+)"'
    )
)
def given_nonalternating_env_calls(ctx, side_a, val_a, side_b, val_b, run_key):
    sequence = [(side_a, 0, val_a), (side_a, 1, val_a), (side_b, 0, val_b), (side_b, 1, val_b)]
    for slot, (side, round_, dep_value) in enumerate(sequence):
        ctx["monkeypatch"].setenv("FAKE_DEP", dep_value)
        argv = [
            "bench",
            "mod.py",
            "bench_a",
            "--run-key",
            run_key,
            "--label",
            f"env={side}",
            "--round",
            str(round_),
            "--slot",
            str(slot),
            *PYPERF_FAST,
        ]
        assert cli.main(argv) == cli.EXIT_OK


@given(parsers.re(r'a single labeled bench call for "(?P<side>[^"]+)" \("(?P<val>[^"]+)"\) under "(?P<run_key>[^"]+)"'))
def given_single_labeled_env_call(ctx, side, val, run_key):
    ctx["monkeypatch"].setenv("FAKE_DEP", val)
    argv = [
        "bench",
        "mod.py",
        "bench_a",
        "--run-key",
        run_key,
        "--label",
        f"env={side}",
        "--round",
        "0",
        "--slot",
        "0",
        *PYPERF_FAST,
    ]
    assert cli.main(argv) == cli.EXIT_OK


@when(parsers.parse('I run bx bench on "{filename}" with pyperf fast flags'))
def when_run_bench(ctx, capsys, filename):
    _run_cli(ctx, capsys, ["bench", filename, *PYPERF_FAST])


@when(parsers.parse('I run variants measure comparison on "{filename}" with run key "{run_key}" for {rounds:d} rounds'))
def when_run_variants_measure(ctx, capsys, filename, run_key, rounds):
    argv = [
        "compare",
        ".",
        "--profile",
        "variants",
        "--suite",
        filename,
        "--adapter",
        "pyperf",
        "--rounds",
        str(rounds),
        "--min-rounds",
        str(rounds),
        "--run-key",
        run_key,
        "--json",
        *PYPERF_FAST,
    ]
    _run_cli(ctx, capsys, argv, expect_json=True)


@when(
    parsers.parse(
        'I run variants measure comparison on "{filename}" with baseline "{baseline}" '
        'and run key "{run_key}" for {rounds:d} rounds'
    )
)
def when_run_variants_measure_with_baseline(ctx, capsys, filename, baseline, run_key, rounds):
    argv = [
        "compare",
        ".",
        "--profile",
        "variants",
        "--suite",
        filename,
        "--adapter",
        "pyperf",
        "--rounds",
        str(rounds),
        "--min-rounds",
        str(rounds),
        "--run-key",
        run_key,
        "--baseline",
        baseline,
        "--json",
        *PYPERF_FAST,
    ]
    _run_cli(ctx, capsys, argv, expect_json=True)


@when(parsers.parse('I compare run "{run_key}" under profile variants with baseline "{baseline}"'))
def when_compare_variants_read_default(ctx, capsys, run_key, baseline):
    argv = ["compare", "--run", run_key, "--profile", "variants", "--baseline", baseline, "--min-rounds", "3", "--json"]
    _run_cli(ctx, capsys, argv, expect_json=True)


@when(
    parsers.parse(
        'I compare run "{run_key}" under profile variants with baseline "{baseline}" for {rounds:d} rounds as {fmt}'
    )
)
def when_compare_variants_read_rounds(ctx, capsys, run_key, baseline, rounds, fmt):
    argv = ["compare", "--run", run_key, "--profile", "variants", "--baseline", baseline, "--min-rounds", str(rounds)]
    expect_json = fmt == "json"
    if expect_json:
        argv.append("--json")
    _run_cli(ctx, capsys, argv, expect_json=expect_json)


@when(
    parsers.parse(
        'I compare run "{run_key}" under profile variants with baseline "{baseline}", '
        'vary "{vary}", and {rounds:d} min rounds as {fmt}'
    )
)
def when_compare_variants_read_vary(ctx, capsys, run_key, baseline, vary, rounds, fmt):
    argv = [
        "compare",
        "--run",
        run_key,
        "--profile",
        "variants",
        "--baseline",
        baseline,
        "--vary",
        vary,
        "--min-rounds",
        str(rounds),
    ]
    expect_json = fmt == "json"
    if expect_json:
        argv.append("--json")
    _run_cli(ctx, capsys, argv, expect_json=expect_json)


@when(
    parsers.parse(
        'I compare run "{run_key}" under profile variants with baseline "{baseline}", '
        'min rounds {rounds:d}, and flags "{flags}" as {fmt}'
    )
)
def when_compare_variants_read_flags(ctx, capsys, run_key, baseline, rounds, flags, fmt):
    argv = [
        "compare",
        "--run",
        run_key,
        "--profile",
        "variants",
        "--baseline",
        baseline,
        "--min-rounds",
        str(rounds),
        *flags.split(),
    ]
    expect_json = fmt == "json"
    if expect_json:
        argv.append("--json")
    _run_cli(ctx, capsys, argv, expect_json=expect_json)


@when(parsers.parse("I run revisions comparison across both builds for {rounds:d} rounds"))
def when_run_revisions_compare(ctx, capsys, rounds):
    argv = [
        "compare",
        str(ctx["base_build"]),
        str(ctx["head_build"]),
        "--profile",
        "revisions",
        "--adapter",
        "google-benchmark",
        "--suite",
        "demo-bench",
        "--rounds",
        str(rounds),
        "--min-rounds",
        str(rounds),
        "--no-project",
        "--json",
    ]
    _run_cli(ctx, capsys, argv, expect_json=True)


@when(parsers.parse('I compare environments run "{run_key}" with label "{label}" and baseline "{baseline}"'))
def when_compare_environments(ctx, capsys, run_key, label, baseline):
    argv = ["compare", "--run", run_key, "--profile", "environments", "--label", label, "--baseline", baseline]
    _run_cli(ctx, capsys, argv)


@when(
    parsers.parse(
        'I compare environments run "{run_key}" with label "{label}", baseline "{baseline}", and flags "{flags}"'
    )
)
def when_compare_environments_with_flags(ctx, capsys, run_key, label, baseline, flags):
    argv = [
        "compare",
        "--run",
        run_key,
        "--profile",
        "environments",
        "--label",
        label,
        "--baseline",
        baseline,
        *flags.split(),
    ]
    _run_cli(ctx, capsys, argv)


@then(parsers.parse("the command succeeds with exit code {code:d}"))
def then_exit_code(ctx, code):
    assert ctx["code"] == code


@then(parsers.parse('the stdout table includes parameter combinations "{first}" and "{second}"'))
def then_table_includes_params(ctx, first, second):
    assert first in ctx["out"]
    assert second in ctx["out"]


@then(parsers.parse("the local store holds {count:d} results"))
def then_store_holds_results(capsys, count):
    capsys.readouterr()
    assert cli.main(["head"]) == cli.EXIT_OK
    assert f"{count} result(s)" in capsys.readouterr().out


@then(parsers.parse('the stdout output includes "{snippet}"'))
def then_stdout_includes(ctx, snippet):
    assert snippet in ctx["out"]


@then(parsers.parse('the stdout output includes "{snippet}" {count:d} times'))
def then_stdout_includes_count(ctx, snippet, count):
    assert ctx["out"].count(snippet) == count


@then(parsers.parse('the stdout output matches either "{first}" or "{second}"'))
def then_stdout_includes_either(ctx, first, second):
    assert first in ctx["out"] or second in ctx["out"]


@then(parsers.parse('the stdout output includes "{snippet}" after "{marker}"'))
def then_stdout_includes_after(ctx, snippet, marker):
    assert snippet in ctx["out"].split(marker, 1)[1]


@then(parsers.parse('the stdout output omits "{snippet}"'))
def then_stdout_omits(ctx, snippet):
    assert snippet not in ctx["out"]


@then(parsers.parse('the stderr output includes "{snippet}"'))
def then_stderr_includes(ctx, snippet):
    assert snippet in ctx["err"]


@then(parsers.parse('the stderr output omits "{snippet}"'))
def then_stderr_omits(ctx, snippet):
    assert snippet not in ctx["err"]


@then(parsers.parse('the combined output includes "{snippet}"'))
def then_combined_includes(ctx, snippet):
    assert snippet in (ctx["out"] + ctx["err"])


@then("no comparison document was written to stdout")
def then_no_doc(ctx):
    assert ctx["doc"] is None


@then("the JSON document matches the previous comparison document")
def then_doc_matches_previous(ctx):
    assert ctx["doc"] == ctx["prev_doc"]


@then("the output is a valid comparison document")
def then_valid_comparison_document(ctx):
    assert ctx["doc"] is not None
    assert core.check(ctx["doc"], "comparison-document") == []


@then(
    parsers.parse(
        'the comparison is clean with no failed invariants, sides "{baseline}" and "{contender}", '
        'varying "{varying}", workload "{workload}", rounds {rounds:d}, positive regression effect, and local_only false'
    )
)
def then_clean_detailed_variant_comparison(ctx, baseline, contender, varying, workload, rounds):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    assert doc["sides"]["varying"] == varying
    assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == (baseline, contender)
    assert doc["local_only"] is False
    [unit] = doc["units"]
    assert unit["workload"] == {"name": workload}
    assert unit["details"]["rounds"] == rounds
    assert unit["effect"]["value"] > 0


@then(
    parsers.parse(
        'the comparison is clean with no failed invariants, sides "{baseline}" and "{contender}", '
        "and negative regression effect"
    )
)
def then_clean_negative_variant_comparison(ctx, baseline, contender):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    assert (doc["sides"]["baseline"], doc["sides"]["contender"]) == (baseline, contender)
    assert doc["units"][0]["effect"]["value"] < 0


@then(
    parsers.parse(
        "the comparison is clean with no failed invariants and positive regression effects for "
        'workload "{workload}" with "{param_name}" values "{values}"'
    )
)
def then_clean_multi_unit_variant_comparison(ctx, workload, param_name, values):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    expected_values = [v.strip() for v in values.split(",")]
    assert [u["workload"] for u in doc["units"]] == [
        {"name": workload, "parameters": {param_name: value}} for value in expected_values
    ]
    assert all(u["effect"]["value"] > 0 for u in doc["units"])


@then("the comparison has no failed invariants, 1 unit, and local_only false")
def then_clean_single_unit(ctx):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    assert doc["local_only"] is False
    assert len(doc["units"]) == 1


@then("the comparison has no failed invariants, local_only true, and dirty tree caveats on both sides")
def then_clean_dirty_tree(ctx):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    assert doc["local_only"] is True
    assert set(doc["units"][0]["caveats"]) == {
        f"{side}: dirty-{what}-tree" for side in ("baseline", "contender") for what in ("subject", "benchmark")
    }


@then(parsers.parse('the comparison has no failed invariants, single workload "{workload}" with positive effect'))
def then_clean_single_workload(ctx, workload):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    [unit] = doc["units"]
    assert unit["workload"] == {"name": workload}
    assert unit["effect"]["value"] > 0


@then(parsers.parse('the comparison has empty units and fails invariant "{invariant}" mentioning "{snippet}"'))
def then_empty_units_failed_invariant(ctx, invariant, snippet):
    doc = ctx["doc"]
    assert doc["units"] == []
    assert [f["invariant"] for f in doc["failed_invariants"]] == [invariant]
    assert snippet in doc["failed_invariants"][0]["detail"]


@then(parsers.parse('the comparison fails invariant "{invariant}" mentioning "{first}" and "{second}"'))
def then_failed_invariant_pair(ctx, invariant, first, second):
    doc = ctx["doc"]
    assert doc["units"] == []
    assert [f["invariant"] for f in doc["failed_invariants"]] == [invariant]
    detail = doc["failed_invariants"][0]["detail"]
    assert first in detail
    assert second in detail


@then(parsers.parse('the results directory only contains "{filename}"'))
def then_results_only_contains(ctx, filename):
    assert [p.name for p in (ctx["tree"] / "results").glob("*/*")] == [filename]


@then(parsers.parse('per-call output directories "{first}" through "{last}" exist'))
def then_out_dirs_exist(ctx, first, last):
    assert (ctx["tree"] / first).is_dir()
    assert (ctx["tree"] / last).is_dir()


@then(parsers.parse('unit "{case_name}" has verdict "{verdict}" and local_only is false'))
def then_unit_verdict_and_clean(ctx, case_name, verdict):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    assert doc["local_only"] is False
    matching = [u for u in doc["units"] if u["workload"]["name"] == case_name]
    assert len(matching) == 1
    assert matching[0]["verdict"] == verdict


@then("the comparison marks local_only as true")
def then_local_only_true(ctx):
    assert ctx["doc"]["local_only"] is True


@then(parsers.parse('the stdout output reports differing context "{path}" without failed invariants'))
def then_differs_without_failed_invariants(ctx, path):
    assert "failed invariants" not in ctx["out"]
    assert "differs:" in ctx["out"]
    assert path in ctx["out"]


@then(parsers.parse('the stdout output has caveat "{expected_caveat}" and not "{forbidden_caveat}"'))
def then_caveats(ctx, expected_caveat, forbidden_caveat):
    caveats = next(line for line in ctx["out"].splitlines() if line.strip().startswith("caveats:"))
    assert expected_caveat in caveats
    assert forbidden_caveat not in ctx["out"]
