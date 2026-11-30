"""Interactive setup wizard (`bx config init --interactive`) and environment detection."""

import builtins
import subprocess

import pytest

from benchx import cli, config, wizard


def test_detect_environment_finds_pyproject_and_pyperf_suite(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo-pkg"\n', encoding="utf-8")
    bench_dir = tmp_path / "benchmarks"
    bench_dir.mkdir()
    (bench_dir / "bench_math.py").write_text("import pyperf\n", encoding="utf-8")

    detected = wizard.detect_environment(tmp_path)
    assert detected.project == "demo-pkg"
    assert detected.recommended_adapter == "pyperf"
    assert detected.candidates["pyperf"] == ["benchmarks/bench_math.py"]


def test_detect_environment_finds_asv_conf_and_git_origin(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/example/asv-proj.git"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    (tmp_path / "benchmarks").mkdir()
    (tmp_path / "asv.conf.json").write_text('{"project": "ignored", "benchmark_dir": "benchmarks"}', encoding="utf-8")

    detected = wizard.detect_environment(tmp_path)
    assert detected.project == "asv-proj"
    assert detected.source_uri == "https://github.com/example/asv-proj.git"
    assert detected.recommended_adapter == "asv"
    assert detected.candidates["asv"] == ["benchmarks"]


def test_detect_environment_finds_cmake_and_gbench_binary(tmp_path):
    (tmp_path / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    exe = build_dir / "demo_bench"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)

    detected = wizard.detect_environment(tmp_path)
    assert detected.recommended_adapter == "google-benchmark"
    assert detected.candidates["google-benchmark"] == ["build/demo_bench"]


def test_interactive_wizard_writes_valid_config_with_defaults(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "widget"\n', encoding="utf-8")
    (tmp_path / "bench_widget.py").write_text("import pyperf\n", encoding="utf-8")
    answers = iter(["", "", "", "", "", ""])
    output: list[str] = []

    written = wizard.init_interactive(
        tmp_path,
        input_fn=lambda _: next(answers),
        output_fn=output.append,
    )
    assert written == tmp_path / config.CONFIG_FILE
    cfg = config.load(tmp_path)
    assert cfg.data["project"] == "widget"
    assert cfg.adapter["name"] == "pyperf"
    assert cfg.adapter["suite"] == "bench_widget.py"
    assert cfg.section("compare") == {"profile": "revisions", "rounds": 6}


def test_interactive_wizard_custom_choices_and_reprompt_on_bad_input(tmp_path):
    answers = iter(
        [
            "custom-proj",
            "99",  # invalid choice -> re-prompt
            "google-benchmark",
            "build/my_bench",
            "wall-time,bogus",  # unsupported quantity -> re-prompt
            "wall-time,cpu-time",
            "variants",
            "0",  # invalid rounds < 1 -> re-prompt
            "4",
            "y",
        ]
    )
    output: list[str] = []

    written = wizard.init_interactive(
        tmp_path,
        input_fn=lambda _: next(answers),
        output_fn=output.append,
    )
    assert written == tmp_path / config.CONFIG_FILE
    cfg = config.load(tmp_path)
    assert cfg.data["project"] == "custom-proj"
    assert cfg.adapter["name"] == "google-benchmark"
    assert cfg.adapter["suite"] == "build/my_bench"
    assert cfg.adapter["quantities"] == ["wall-time", "cpu-time"]
    assert cfg.section("compare") == {"profile": "variants", "rounds": 4}
    joined = "\n".join(output)
    assert "please enter a number" in joined
    assert "unsupported for google-benchmark" in joined
    assert "please enter a whole number >= 1" in joined


def test_interactive_wizard_decline_and_eof_write_nothing(tmp_path):
    decline = iter(["-", "", "", "none", "n"])
    assert wizard.init_interactive(tmp_path, input_fn=lambda _: next(decline), output_fn=lambda _: None) is None
    assert not (tmp_path / config.CONFIG_FILE).exists()

    def raise_eof(_prompt: str) -> str:
        raise EOFError

    assert wizard.init_interactive(tmp_path, input_fn=raise_eof, output_fn=lambda _: None) is None
    assert not (tmp_path / config.CONFIG_FILE).exists()


def test_interactive_wizard_refuses_existing_config_before_prompting(tmp_path):
    (tmp_path / config.CONFIG_FILE).write_text("{}\n", encoding="utf-8")

    def fail_if_called(_prompt: str) -> str:
        raise AssertionError("wizard should not prompt when config already exists")

    with pytest.raises(config.ConfigError, match="already exists"):
        wizard.init_interactive(tmp_path, input_fn=fail_if_called, output_fn=lambda _: None)


def test_cli_config_init_interactive_and_flag_guard(tmp_path, monkeypatch, capsys):
    answers = iter(["cli-proj", "", "suite.py", "", "", ""])
    monkeypatch.setattr(builtins, "input", lambda _: next(answers))

    assert cli.main(["config", "init", "--interactive", "--dir", str(tmp_path)]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert f"wrote {tmp_path / config.CONFIG_FILE}" in out
    cfg = config.load(tmp_path)
    assert cfg.data["project"] == "cli-proj"
    assert cfg.adapter["suite"] == "suite.py"

    assert cli.main(["config", "show", "--interactive"]) == cli.EXIT_REFUSED
    assert "--interactive only applies to" in capsys.readouterr().err
