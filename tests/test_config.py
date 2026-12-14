"""benchx.conf.json: where it is found, what it holds, and how a value is picked (benchx.config)."""

import json
from pathlib import Path

import pytest

from benchx import cli, config, harnesses
from conftest import HAS_PYARROW

DEFAULT_STORE = "store.parquet" if HAS_PYARROW else "store.jsonl"


def levels(precision):
    return {lv["unit"]: lv["n"] for lv in precision["repetitions"]["levels"]}


def write_config(directory, **content):
    path = directory / config.CONFIG_FILE
    path.write_text(json.dumps({"schema_version": "benchx/config/0.1.0", **content}))
    return path


@pytest.fixture
def tree(tmp):
    path = tmp / "tree"
    path.mkdir()
    return path


# --- where it is found -------------------------------------------------------------


def test_without_a_file_the_working_directory_is_the_root(tree):
    cfg = config.load(tree)
    assert (cfg.path, cfg.root, cfg.data) == (None, tree.resolve(), {})
    assert cfg.store_path == tree.resolve() / DEFAULT_STORE
    assert cfg.results_dir == tree.resolve() / "results"
    assert cfg.provider is None


def test_the_file_is_found_walking_up_and_its_directory_is_the_root(tree):
    path = write_config(tree, project="demo")
    deep = tree / "a" / "b"
    deep.mkdir(parents=True)
    cfg = config.load(deep)
    assert (cfg.path, cfg.root) == (path, tree.resolve())
    assert cfg.store_path == tree.resolve() / DEFAULT_STORE  # the root's, not the working directory's


def test_paths_are_relative_to_the_root_unless_absolute(tree, tmp):
    write_config(tree, paths={"store": "data/s.parquet", "results": str(tmp / "elsewhere")})
    (tree / "sub").mkdir()
    cfg = config.load(tree / "sub")
    assert cfg.store_path == tree.resolve() / "data" / "s.parquet"
    assert cfg.results_dir == tmp / "elsewhere"


def test_benchx_home_relocates_the_store_over_the_file(tree, tmp, monkeypatch):
    write_config(tree, paths={"store": "data/s.parquet"})
    monkeypatch.setenv("BENCHX_HOME", str(tmp / "home"))
    assert config.load(tree).store_path == tmp / "home" / DEFAULT_STORE
    monkeypatch.setenv("BENCHX_HOME", "")
    assert config.load(tree).store_path == tree.resolve() / "data" / "s.parquet"


def test_the_provider_runs_in_the_root(tree):
    write_config(tree, provider={"command": ["./provider.sh"]})
    assert config.load(tree).provider == (["./provider.sh"], tree.resolve())


# --- what is refused ---------------------------------------------------------------


@pytest.mark.parametrize(
    "content, message",
    [
        ({"adapter": {"name": "nonesuch"}}, "no adapter named"),
        ({"adapter": {"name": "pyperf", "quantities": ["cpu-time"]}}, "does not report cpu-time"),
        ({"adapter": {"name": "pyperf", "precision": {"calibration": {"mode": "fixed"}}}}, "n_iterations"),
        ({"adapter": {"name": "pyperf", "precision": {"warmups": 3}}}, "warmups"),
        ({"adapter": {"suite": "s"}}, "name"),
        ({"provider": {"command": []}}, "command"),
        ({"speed": "fast"}, "speed"),
    ],
)
def test_a_bad_file_is_refused(tree, content, message):
    write_config(tree, **content)
    with pytest.raises(config.ConfigError, match=message):
        config.load(tree)


def test_a_malformed_file_is_refused(tree):
    (tree / config.CONFIG_FILE).write_text("{not json")
    with pytest.raises(config.ConfigError):
        config.load(tree)


@pytest.mark.parametrize("legacy", [".benchx/provider.json", ".benchx/config.json"])
def test_the_old_files_are_not_read_and_not_ignored(tree, legacy):
    (tree / ".benchx").mkdir()
    (tree / legacy).write_text("{}")
    with pytest.raises(config.ConfigError, match="old configuration format"):
        config.load(tree)
    write_config(tree)  # once the new file exists, the old one is just a file
    assert config.load(tree).path is not None


# --- picking a value ---------------------------------------------------------------


def test_the_command_line_wins_then_the_file_then_the_default(tree):
    cfg = config.load(tree)
    assert cfg.pick("compare.k", None, flag="--k") == 3.0
    assert cfg.pick("compare.k", 2.0, flag="--k") == 2.0
    assert cfg.pick("project", None, flag="--project", default=None) is None  # None is a default too
    assert cfg.pick("adapter.verbosity", 0, flag="--harness-verbosity") == 0  # falsy flag counts as given

    write_config(tree, compare={"k": 4.5})
    file_cfg = config.load(tree)
    assert file_cfg.pick("compare.k", None, flag="--k") == 4.5
    assert file_cfg.pick("compare.k", 2.0, flag="--k") == 2.0


def test_a_missing_required_value_names_the_flag_and_the_key(tree):
    with pytest.raises(
        config.ConfigError, match=r"--suite is required: give it, or set adapter\.suite in .*none found"
    ):
        config.load(tree).pick("adapter.suite", None, flag="--suite")
    write_config(tree)
    with pytest.raises(
        config.ConfigError, match=r"--suite is required: give it, or set adapter\.suite in .*benchx\.conf\.json"
    ):
        config.load(tree).pick("adapter.suite", None, flag="--suite")


def test_a_provider_is_needed_only_when_a_target_asks_for_it(tree):
    cfg = config.load(tree)
    with pytest.raises(config.ConfigError, match=r'@plain needs "provider"'):
        cfg.require_provider("@plain")


@pytest.mark.parametrize(
    "text, names",
    [
        ("wall-time", ["wall-time"]),
        ("wall-time,cpu-time", ["wall-time", "cpu-time"]),
        (" wall-time , cpu-time ", ["wall-time", "cpu-time"]),
    ],
)
def test_quantities_are_a_comma_separated_list(text, names):
    assert config.parse_quantities(text) == names


@pytest.mark.parametrize("text", ["", "wall-time,", ",cpu-time", "wall-time,,cpu-time", "wall-time,wall-time"])
def test_empty_and_repeated_quantities_are_refused(text):
    with pytest.raises(config.ConfigError, match="--quantity"):
        config.parse_quantities(text)


# --- precision ---------------------------------------------------------------------


def test_the_file_overrides_the_defaults_and_flags_override_the_file(tree):
    file_precision = {
        "repetitions": {"mode": "fixed", "levels": [{"unit": "process", "n": 7}]},
        "calibration": {"mode": "fixed", "n_iterations": 30},
    }
    pyperf = harnesses.PYPERF
    assert levels(pyperf.precision({})) == {"process": 20, "value": 3}
    precision = pyperf.precision({}, file_precision)
    assert levels(precision) == {"process": 7, "value": 3}  # the file's level, pyperf's for the other
    assert precision["calibration"] == {"mode": "fixed", "n_iterations": 30}

    flags = pyperf.flags_to_precision(processes=4, min_time=0.5)
    precision = pyperf.precision(flags, file_precision)
    assert levels(precision) == {"process": 4, "value": 3}
    assert precision["calibration"] == {"mode": "adaptive", "minimum_sample_seconds": 0.5}


def test_google_benchmark_precision_comes_from_the_same_layers():
    gb = harnesses.GOOGLE_BENCHMARK
    assert gb.precision({})["repetitions"] == 5
    file_precision = {"repetitions": 10, "warmup": {"mode": "time", "seconds": 0.1}}
    precision = gb.precision(gb.flags_to_precision(repetitions=3), file_precision)
    assert (precision["repetitions"], precision["warmup"]) == (3, {"mode": "time", "seconds": 0.1})


@pytest.mark.parametrize("harness", [harnesses.PYPERF, harnesses.ASV, harnesses.PYTEST_BENCHMARK])
def test_the_collector_policy_is_off_unless_the_config_file_says_enabled_and_no_flag_sets_it(harness):
    assert harness.precision({})["gc"] == "disabled"  # stated in every order
    assert harness.precision({}, {"gc": "enabled"})["gc"] == "enabled"
    assert "gc" not in harness.FLAGS


def test_a_collector_policy_the_schema_does_not_know_is_refused(tmp_path):
    (tmp_path / "benchx.conf.json").write_text(
        json.dumps({"schema_version": "benchx/config/0.1.0", "adapter": {"name": "pyperf", "precision": {"gc": "off"}}})
    )
    with pytest.raises(config.ConfigError, match="gc"):
        config.load(tmp_path)


def test_google_benchmark_has_no_collector_to_configure():
    from benchx.adapters import gbench
    from benchx.adapters.base import Unsupported

    with pytest.raises(Unsupported, match="no garbage collector"):
        gbench.protocol({"repetitions": 3, "gc": "disabled"})


# --- bx config -----------------------------------------------------------------------


@pytest.mark.parametrize("adapter", sorted(harnesses.HARNESSES))
def test_init_writes_a_valid_file_that_states_the_defaults(tree, adapter, capsys):
    assert cli.main(["config", "init", "--dir", str(tree), "--adapter", adapter]) == cli.EXIT_OK
    cfg = config.load(tree)
    assert cfg.adapter["name"] == adapter
    assert cfg.adapter["precision"] == harnesses.get(adapter).precision({})
    assert cli.main(["config", "init", "--dir", str(tree)]) == cli.EXIT_REFUSED
    assert "already exists" in capsys.readouterr().err


def test_show_says_where_each_value_comes_from(tree, monkeypatch, capsys):
    write_config(tree, project="demo", adapter={"name": "pyperf", "suite": "mod.py"})
    monkeypatch.chdir(tree)
    assert cli.main(["config", "show"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert '"demo"  (file)' in out and '"mod.py"  (file)' in out
    assert "compare.rounds             6  (default)" in out and "compare.min_rounds         4  (default)" in out
    assert "timeouts.case_s            60  (default)" in out


def test_config_get_reads_dotted_keys():
    cfg = config.Config(root=Path("."), path=None, data={"project": "demo", "compare": {"k": 2.5}})
    assert cfg.get("project") == "demo"
    assert cfg.get("compare.k") == 2.5
    assert cfg.get("compare.rounds") is None
    assert cfg.get("compare.rounds", 6) == 6
    assert cfg.get("compare.k.nested", "fallback") == "fallback"


def test_centralized_defaults_stay_in_sync_across_modules():
    from benchx import adapters, orders, session
    from benchx.core import catalog
    from benchx.methods.paired_relative import PairedRelative

    schema = json.loads((catalog.SCHEMAS / "config" / "0.1.0" / "schema.json").read_text())
    props = schema["properties"]
    assert list(config.DEFAULTS["adapter.quantities"]) == props["adapter"]["properties"]["quantities"]["default"]
    assert config.DEFAULTS["adapter.verbosity"] == props["adapter"]["properties"]["verbosity"]["default"]
    assert config.DEFAULTS["environment_variables"] == props["environment_variables"]["default"]
    assert config.DEFAULTS["timeouts.case_s"] == props["timeouts"]["properties"]["case_s"]["default"]
    assert config.DEFAULTS["timeouts.order_s"] == props["timeouts"]["properties"]["order_s"]["default"]
    assert config.DEFAULTS["paths.store"] == props["paths"]["properties"]["store"]["default"]
    assert config.DEFAULTS["paths.results"] == props["paths"]["properties"]["results"]["default"]
    assert config.DEFAULTS["compare.rounds"] == props["compare"]["properties"]["rounds"]["default"]
    assert config.DEFAULTS["compare.k"] == props["compare"]["properties"]["k"]["default"]
    assert config.DEFAULTS["compare.min_rounds"] == props["compare"]["properties"]["min_rounds"]["default"]
    assert config.DEFAULTS["logging"] == props["logging"]["default"]
    assert config.DEFAULTS["log_level"] == props["log_level"]["default"]

    # Exact dotted-key lookup never conflates `.` with `_`.
    assert config.DEFAULTS.get("log.level") is None
    assert config.DEFAULTS["log_level"] == "debug"

    assert orders.CASE_TIMEOUT_S == config.DEFAULTS["timeouts.case_s"]
    assert orders.ORDER_TIMEOUT_S == config.DEFAULTS["timeouts.order_s"]
    assert session.ROUNDS == config.DEFAULTS["compare.rounds"]
    assert PairedRelative.defaults == {
        "k": config.DEFAULTS["compare.k"],
        "min_rounds": config.DEFAULTS["compare.min_rounds"],
    }
    assert harnesses.Harness.DEFAULT_CASE_TIMEOUT_S == config.DEFAULTS["timeouts.case_s"]
    assert harnesses.PYPERF.DEFAULT_PROCESSES == adapters.pyperf.DEFAULTS["processes"]
    assert harnesses.PYPERF.DEFAULT_VALUES == adapters.pyperf.DEFAULTS["values"]


def test_show_uses_harness_case_timeout_default(tree, monkeypatch, capsys):
    write_config(tree, adapter={"name": "asv", "suite": "benchmarks"})
    monkeypatch.chdir(tree)
    assert cli.main(["config", "show"]) == cli.EXIT_OK
    assert "timeouts.case_s            1800  (default)" in capsys.readouterr().out


# --- one file for the adapters that share a precision ---------------------------------

TIMING = {
    "quantities": ["wall-time"],
    "precision": {
        "repetitions": {"mode": "fixed", "levels": [{"unit": "process", "n": 5}, {"unit": "value", "n": 3}]},
        "calibration": {"mode": "adaptive", "minimum_sample_seconds": 0.1},
        "warmup": {"mode": "count", "n_warmup": 1},
    },
}


def settle(tree, monkeypatch, *argv):
    """What `bx bench` settles on, from the file in `tree` and `argv`, without running anything."""
    seen = []
    monkeypatch.setattr(cli, "cmd_bench", lambda args: seen.append(args) or cli.EXIT_OK)
    monkeypatch.chdir(tree)
    assert cli.main(["bench", "TARGET", *argv]) == cli.EXIT_OK
    return cli._common(config.load(tree), seen[0])


def test_asv_is_timed_by_pyperf_so_the_two_share_a_family():
    assert harnesses.same_family("pyperf", "asv") and harnesses.same_family("asv", "pyperf")
    assert harnesses.same_family("asv", "asv") and harnesses.same_family("google-benchmark", "google-benchmark")
    assert not harnesses.same_family("pyperf", "google-benchmark")
    assert not harnesses.same_family("asv", "google-benchmark")
    assert not harnesses.same_family("pyperf", "nonesuch") and not harnesses.same_family("nonesuch", "pyperf")


@pytest.mark.parametrize("named, given", [("pyperf", "asv"), ("asv", "pyperf"), ("pyperf", "pyperf"), ("asv", "asv")])
def test_a_file_serves_the_adapters_that_share_its_precision(tree, monkeypatch, named, given):
    write_config(tree, adapter={"name": named, **TIMING})
    settings = settle(tree, monkeypatch, "--adapter", given, "--suite", "s")
    assert settings["adapter"] == given and settings["suite"] == "s"
    assert levels(harnesses.get(given).precision({}, settings["file_precision"])) == {"process": 5, "value": 3}


def test_without_an_adapter_flag_the_files_adapter_is_used(tree, monkeypatch):
    write_config(tree, adapter={"name": "asv", **TIMING})
    assert settle(tree, monkeypatch, "--suite", "s")["adapter"] == "asv"


@pytest.mark.parametrize(
    "named, given",
    [
        ("google-benchmark", "pyperf"),
        ("google-benchmark", "asv"),
        ("pyperf", "google-benchmark"),
        ("asv", "google-benchmark"),
    ],
)
def test_an_adapter_of_another_family_is_refused(tree, monkeypatch, named, given):
    write_config(tree, adapter={"name": named})
    with pytest.raises(
        config.ConfigError, match=rf"adapter {given!r}, but .* sets adapter\.name to {named!r}.*precision"
    ):
        settle(tree, monkeypatch, "--adapter", given, "--suite", "s")
