"""Shared repository, build, and benchmark loop fixtures for executable UC docs."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

PYPERF_FAST = ["--processes", "2", "--values", "2", "--loops", "20", "--no-project"]
ASV_FAST = ["--processes", "2", "--values", "2", "--warmups", "0", "--min-time", "0.001", "--no-project"]
ASV_CONF = '{"version": 1, "project": "uc02", "benchmark_dir": "benchmarks"}\n'

PARAMETRIZED_MOD = textwrap.dedent("""
    def bench_scale(size):
        sum(range(size))

    bench_scale.params = [10, 100]
    bench_scale.param_names = ["size"]
""")

ONE_PARAMETER = textwrap.dedent("""
    def bench_truncate(role):
        sum(range(10 if role == "baseline" else 2000))

    bench_truncate.params = ["baseline", "variant"]
    bench_truncate.param_names = ["role"]
""")

TWO_PARAMETERS = textwrap.dedent("""
    def bench_truncate(role, size):
        sum(range(size if role == "baseline" else 20 * size))

    bench_truncate.params = [["baseline", "variant"], [10, 100]]
    bench_truncate.param_names = ["role", "size"]
""")

COLLECT_SCRIPT = 'import json, os; print(json.dumps({"summary": {"dep": os.environ.get("FAKE_DEP", "unset")}}))'


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=benchx", "-c", "user.email=benchx@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def new_repo(scratch: Path, name: str, files: dict[str, str]) -> Path:
    root = scratch / name
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q")
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "suite")
    os.chdir(root)
    return root


def run_variant_loop(
    adapter: str = "pyperf",
    *,
    mode: str = "case",
    rounds: int = 3,
    run_key: str = "uc02",
    out: bool = False,
) -> None:
    target, fast = ([".", "--adapter", "asv"], ASV_FAST) if adapter == "asv" else (["mod.py"], PYPERF_FAST)
    fn = "trunc.time_truncate" if adapter == "asv" else "bench_truncate"
    values = ("'baseline'", "'variant'")
    selectors = [[f"{fn}({v})"] for v in values] if mode == "case" else [["--filter", v] for v in values]
    slot = 0
    for round_ in range(rounds):
        for selector in selectors:
            extra = ["--out", f"out/call-{slot}"] if out else []
            argv = ["bx", "bench", *target, *selector, "--run-key", run_key]
            argv += ["--round", str(round_), "--slot", str(slot), *extra, *fast]
            subprocess.run(argv, check=True)
            slot += 1


def _make_build(path: Path, source: Path, fake_gbench: Path, cases: dict) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "CMakeCache.txt").write_text(
        f"CMAKE_HOME_DIRECTORY:INTERNAL={source}\n"
        "CMAKE_BUILD_TYPE:STRING=Release\n"
        "CMAKE_CXX_FLAGS:STRING=-O2\n"
        "CMAKE_CXX_COMPILER:FILEPATH=/usr/bin/c++\n"
        "CMAKE_PROJECT_NAME:STATIC=demo\n",
        encoding="utf-8",
    )
    compiler = path / "CMakeFiles" / "3.30.0" / "CMakeCXXCompiler.cmake"
    compiler.parent.mkdir(parents=True, exist_ok=True)
    compiler.write_text(
        'set(CMAKE_CXX_COMPILER_ID "AppleClang")\nset(CMAKE_CXX_COMPILER_VERSION "21.0.0")\n',
        encoding="utf-8",
    )
    binary = path / "demo-bench"
    binary.write_text(f"#!{sys.executable}\n" + fake_gbench.read_text(encoding="utf-8"), encoding="utf-8")
    binary.chmod(0o755)
    (path / "fake-bench.json").write_text(json.dumps({"seed": path.name, "cases": cases}), encoding="utf-8")
    return path


def setup_gbench_builds(scratch: Path, repo_root: Path, name: str) -> tuple[Path, Path]:
    root = scratch / name
    src = root / "src"
    src.mkdir(parents=True, exist_ok=True)
    git(src, "init", "-q")
    (src / "bench.cpp").write_text("// work = 100\n", encoding="utf-8")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "base")
    base = git(src, "rev-parse", "HEAD")
    (src / "bench.cpp").write_text("// work = 102\n", encoding="utf-8")
    git(src, "commit", "-qam", "head")
    head = git(src, "rev-parse", "HEAD")
    for wt_name, sha in (("wt-base", base), ("wt-head", head)):
        git(src, "worktree", "add", "-q", "--detach", str(root / wt_name), sha)
    fake_gbench = repo_root / "tests" / "fake_gbench.py"
    _make_build(
        root / "build-base", root / "wt-base", fake_gbench, {"BM_Quiet/1024": {"mean": 1.0e-3, "rel_sd": 0.002}}
    )
    _make_build(
        root / "build-head", root / "wt-head", fake_gbench, {"BM_Quiet/1024": {"mean": 2.0e-3, "rel_sd": 0.002}}
    )
    os.chdir(root)
    return root, root / "wt-head"


def setup_env_project(scratch: Path, name: str, collector: dict | None = None, *, setup_files: bool = False) -> Path:
    root = scratch / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "mod.py").write_text("def bench_a():\n    sum(range(100))\n", encoding="utf-8")
    config: dict = {"schema_version": "benchx/config/0.1.0", "adapter": {"name": "pyperf"}}
    if collector is not None:
        config["collectors"] = {"deps": {"command": [sys.executable, "-c", COLLECT_SCRIPT], **collector}}
    (root / "benchx.conf.json").write_text(json.dumps(config), encoding="utf-8")
    if setup_files:
        (root / "setup-a.json").write_text(json.dumps({"dep": "1.0"}), encoding="utf-8")
        (root / "setup-b.json").write_text(json.dumps({"dep": "2.0"}), encoding="utf-8")
    os.chdir(root)
    return root


def run_env_rounds(*, rounds: int = 3, a: str = "1.0", b: str = "2.0", run_key: str = "S") -> None:
    slot = 0
    for round_ in range(rounds):
        for side, dep in (("a", a), ("b", b)):
            argv = ["bx", "bench", "mod.py", "bench_a", "--run-key", run_key, "--label", f"env={side}"]
            argv += ["--round", str(round_), "--slot", str(slot), *PYPERF_FAST]
            subprocess.run(argv, env={**os.environ, "FAKE_DEP": dep}, check=True)
            slot += 1
