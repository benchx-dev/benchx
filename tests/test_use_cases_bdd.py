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
    ctx["code"] = code
    ctx["out"] = captured.out
    ctx["err"] = captured.err
    ctx["doc"] = json.loads(captured.out) if (expect_json and captured.out.strip()) else None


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
    tree.mkdir(parents=True, exist_ok=True)
    (tree / filename).write_text(PLAIN_PYPERF, encoding="utf-8")
    cfg = {
        "schema_version": "benchx/config/0.1.0",
        "adapter": {"name": "pyperf"},
        "collectors": {"deps": {"command": [sys.executable, "-c", COLLECTOR_SCRIPT]}},
    }
    (tree / "benchx.conf.json").write_text(json.dumps(cfg), encoding="utf-8")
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


@when(parsers.parse('I run bx bench on "{filename}" with pyperf fast flags'))
def when_run_bench(ctx, capsys, filename):
    _run_cli(ctx, capsys, ["bench", filename, *PYPERF_FAST])


@when(parsers.parse('I run variants measure comparison on "{filename}" for {rounds:d} rounds'))
def when_run_variants_measure(ctx, capsys, filename, rounds):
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
        "bdd-uc02",
        "--json",
        *PYPERF_FAST,
    ]
    _run_cli(ctx, capsys, argv, expect_json=True)


@when(parsers.parse('I compare run "{run_key}" under profile variants with baseline "{baseline}"'))
def when_compare_variants_read(ctx, capsys, run_key, baseline):
    argv = ["compare", "--run", run_key, "--profile", "variants", "--baseline", baseline, "--min-rounds", "3", "--json"]
    _run_cli(ctx, capsys, argv, expect_json=True)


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


@then("the output is a valid comparison document")
def then_valid_comparison_document(ctx):
    assert ctx["doc"] is not None
    assert core.check(ctx["doc"], "comparison-document") == []


@then("the comparison is clean with no failed invariants and positive regression effect")
def then_clean_positive_regression(ctx):
    doc = ctx["doc"]
    assert doc["failed_invariants"] == []
    assert doc["local_only"] is False
    assert doc["units"][0]["effect"]["value"] > 0


@then(parsers.parse('the comparison fails invariant "{invariant}" mentioning "{snippet}"'))
def then_failed_invariant(ctx, invariant, snippet):
    doc = ctx["doc"]
    assert doc["units"] == []
    assert [f["invariant"] for f in doc["failed_invariants"]] == [invariant]
    assert snippet in doc["failed_invariants"][0]["detail"]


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
