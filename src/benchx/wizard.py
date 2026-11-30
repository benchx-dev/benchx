"""Interactive setup wizard for `bx config init --interactive`."""

import importlib.util
import json
import logging
import os
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from . import adapters, config, core, harnesses, identity, snapshot
from .adapters import asv
from .config import ConfigError

_SKIP_DIRS = {".git", ".hg", ".venv", "venv", "__pycache__", "build", "node_modules", ".tox", ".eggs"}
_NON_BINARY_SUFFIXES = {".py", ".sh", ".txt", ".json", ".jsonc", ".cmake", ".o", ".a", ".so", ".dylib", ".md"}


@dataclass(frozen=True)
class DetectedProject:
    """Environment facts discovered inside a project directory (read-only, no code executed)."""

    root: Path
    project: str | None
    source_uri: str | None
    recommended_adapter: str
    candidates: dict[str, list[str]]
    has_pyarrow: bool
    pyperf_installed: bool


def _project_name(root: Path, source_uri: str | None) -> str | None:
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            data = {}
        if name := data.get("project", {}).get("name"):
            return str(name)
    if source_uri:
        tail = urlparse(source_uri).path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
        if tail:
            return tail
    return root.name or None


def _detect_asv(root: Path) -> list[str]:
    for name in asv.CONF_NAMES:
        conf_path = root / name
        if conf_path.is_file():
            conf = asv._read_conf(conf_path, level=logging.DEBUG)
            bdir = conf.get("benchmark_dir", "benchmarks")
            candidate = root / bdir
            if candidate.is_dir():
                return [Path(bdir).as_posix()]
            return [str(bdir)]
    return []


def _is_pyperf_candidate(path: Path) -> bool:
    if "bench" in path.stem.lower():
        return True
    try:
        snippet = path.read_text(encoding="utf-8", errors="ignore")[:65536]
    except OSError:
        return False
    return "pyperf" in snippet or "def bench_" in snippet or "def time_" in snippet


def _detect_pyperf(root: Path, *, limit: int = 10) -> list[str]:
    found: list[str] = []
    roots = [root] + [root / sub for sub in ("benchmarks", "bench") if (root / sub).is_dir()]
    seen: set[Path] = set()
    for folder in roots:
        for child in sorted(folder.iterdir(), key=lambda p: p.name):
            if child in seen or child.name in _SKIP_DIRS:
                continue
            seen.add(child)
            if child.is_file() and child.suffix == ".py" and _is_pyperf_candidate(child):
                found.append(child.relative_to(root).as_posix())
                if len(found) >= limit:
                    return found
    return found


def _detect_gbench(root: Path, *, limit: int = 10) -> list[str]:
    found: list[str] = []
    for build_dir in sorted(root.glob("build*"), key=lambda p: p.name):
        if not build_dir.is_dir():
            continue
        for current, dirs, files in os.walk(build_dir):
            cur_path = Path(current)
            depth = len(cur_path.relative_to(build_dir).parts)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and depth < 1)
            for fname in sorted(files):
                candidate = cur_path / fname
                if (
                    "bench" in fname.lower()
                    and candidate.suffix.lower() not in _NON_BINARY_SUFFIXES
                    and os.access(candidate, os.X_OK)
                ):
                    found.append(candidate.relative_to(root).as_posix())
                    if len(found) >= limit:
                        return found
    return found


def detect_environment(directory: str | Path = ".") -> DetectedProject:
    """Inspect `directory` for git origin, project name, benchmark candidates, and optional tools."""
    root = Path(directory).resolve()
    raw_origin = snapshot._run(["git", "remote", "get-url", "origin"], cwd=root)
    source_uri = identity.normalize_remote(raw_origin, base=root) if raw_origin else None
    project = _project_name(root, source_uri)

    candidates = {
        "asv": _detect_asv(root),
        "pyperf": _detect_pyperf(root),
        "google-benchmark": _detect_gbench(root),
    }
    if candidates["asv"]:
        recommended = "asv"
    elif candidates["pyperf"]:
        recommended = "pyperf"
    elif candidates["google-benchmark"] or (root / "CMakeLists.txt").is_file():
        recommended = "google-benchmark"
    else:
        recommended = "pyperf"

    return DetectedProject(
        root=root,
        project=project,
        source_uri=source_uri,
        recommended_adapter=recommended,
        candidates=candidates,
        has_pyarrow=config._has_pyarrow(),
        pyperf_installed=importlib.util.find_spec("pyperf") is not None,
    )


def build_config(
    adapter_name: str,
    *,
    project: str | None = None,
    source_uri: str | None = None,
    suite: str | None = None,
    quantities: list[str] | None = None,
    profile: str | None = None,
    rounds: int | None = None,
    results_dir: str | None = None,
    store_path: str | None = None,
) -> dict:
    """Assemble and validate a `benchx.conf.json` dict over `config.template(adapter_name)`."""
    data = config.template(adapter_name)
    if project:
        data["project"] = project
    if source_uri:
        data["source"] = {"uri": source_uri}
    if suite:
        data["adapter"]["suite"] = suite
    if quantities:
        data["adapter"]["quantities"] = list(quantities)
    if profile:
        data["compare"] = {"profile": profile}
        if rounds is not None:
            data["compare"]["rounds"] = rounds
    paths = {}
    if store_path:
        paths["store"] = store_path
    if results_dir:
        paths["results"] = results_dir
    if paths:
        data["paths"] = paths

    if errors := core.check(data, "config"):
        raise ConfigError("generated configuration is invalid: " + "; ".join(str(e) for e in errors))
    config._check_adapter(Path(config.CONFIG_FILE), data.get("adapter"))
    return data


def _prompt_text(
    label: str,
    *,
    default: str | None = None,
    allow_none: bool = False,
    input_fn: Callable[[str], str] = input,
) -> str | None:
    hint = default if default is not None else "none"
    suffix = " ('-' for none)" if allow_none and default is not None else ""
    raw = input_fn(f"{label} [{hint}]{suffix}: ").strip()
    if raw == "":
        return default
    if allow_none and raw == "-":
        return None
    return raw


def _prompt_choice(
    label: str,
    options: list[str],
    *,
    default: str,
    notes: dict[str, str] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> str:
    output_fn(f"{label}:")
    for idx, opt in enumerate(options, 1):
        extra = f" ({notes[opt]})" if notes and opt in notes else ""
        mark = "*" if opt == default else " "
        output_fn(f" {mark}{idx}) {opt}{extra}")
    while True:
        raw = input_fn(f"Choose 1-{len(options)} [{default}]: ").strip()
        if raw == "":
            return default
        if raw in options:
            return raw
        try:
            index = int(raw)
        except ValueError:
            index = -1
        if 1 <= index <= len(options):
            return options[index - 1]
        output_fn(f"  please enter a number from 1 to {len(options)} or a listed name")


def _prompt_int(
    label: str,
    *,
    default: int,
    minimum: int = 1,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> int:
    while True:
        raw = input_fn(f"{label} [{default}]: ").strip()
        if raw == "":
            return default
        try:
            value = int(raw)
        except ValueError:
            value = minimum - 1
        if value >= minimum:
            return value
        output_fn(f"  please enter a whole number >= {minimum}")


def _prompt_confirm(
    label: str,
    *,
    default: bool = True,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input_fn(f"{label} [{hint}]: ").strip().lower()
        if raw == "":
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        output_fn("  please answer y or n")


def _prompt_suite(
    adapter_name: str,
    candidates: list[str],
    *,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> str | None:
    if candidates:
        skip_label = "skip for now"
        custom_label = "enter custom path"
        options = [*candidates, custom_label, skip_label]
        choice = _prompt_choice(
            f"Benchmark suite for {adapter_name}",
            options,
            default=candidates[0],
            notes={candidates[0]: "detected"},
            input_fn=input_fn,
            output_fn=output_fn,
        )
        if choice == skip_label:
            return None
        if choice == custom_label:
            return _prompt_text("Benchmark suite path", allow_none=True, input_fn=input_fn)
        return choice
    return _prompt_text("Benchmark suite path", allow_none=True, input_fn=input_fn)


def _prompt_quantities(
    adapter_name: str,
    *,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> list[str] | None:
    adapter = adapters.get(adapter_name)
    supported = sorted(adapter.QUANTITIES)
    if len(supported) <= 1:
        return None
    default = ", ".join(config.DEFAULTS["adapter.quantities"])
    output_fn(f"Available quantities for {adapter_name}: {', '.join(supported)}")
    while True:
        raw = _prompt_text("Quantities (comma-separated)", default=default, input_fn=input_fn)
        try:
            names = config.parse_quantities(raw or default)
        except ConfigError as exc:
            output_fn(f"  {exc}")
            continue
        if unknown := sorted(set(names) - set(adapter.QUANTITIES)):
            output_fn(f"  unsupported for {adapter_name}: {', '.join(unknown)}")
            continue
        return names


def init_interactive(
    directory: str | Path = ".",
    *,
    adapter: str | None = None,
    input_fn: Callable[[str], str] | None = None,
    output_fn: Callable[[str], None] | None = None,
) -> Path | None:
    """Interactively detect project settings and write `benchx.conf.json` under `directory`.

    Returns the written path, or `None` if the user cancels or hits EOF. Raises `ConfigError`
    if `benchx.conf.json` already exists.
    """
    input_fn = input if input_fn is None else input_fn
    output_fn = print if output_fn is None else output_fn
    path = Path(directory) / config.CONFIG_FILE
    if path.exists():
        raise ConfigError(f"{path} already exists")

    detected = detect_environment(directory)
    output_fn(f"Detected workspace: {detected.root}")
    output_fn(f"  project: {detected.project or 'none'}")
    if detected.source_uri:
        output_fn(f"  source:  {detected.source_uri}")
    store_default = config.DEFAULT_STORE if detected.has_pyarrow else config.DEFAULT_JSON_STORE
    output_fn(f"  store:   {store_default}")
    if found := [f"{k}: {', '.join(v)}" for k, v in detected.candidates.items() if v]:
        output_fn(f"  suites:  {'; '.join(found)}")
    output_fn("")

    default_adapter = adapter or detected.recommended_adapter
    try:
        project = _prompt_text("Project name", default=detected.project, allow_none=True, input_fn=input_fn)
        adapter_name = _prompt_choice(
            "Benchmark harness",
            sorted(harnesses.HARNESSES),
            default=default_adapter,
            notes={detected.recommended_adapter: "recommended"},
            input_fn=input_fn,
            output_fn=output_fn,
        )
        suite = _prompt_suite(
            adapter_name,
            detected.candidates.get(adapter_name, []),
            input_fn=input_fn,
            output_fn=output_fn,
        )
        quantities = _prompt_quantities(adapter_name, input_fn=input_fn, output_fn=output_fn)
        profile_choice = _prompt_choice(
            "Default comparison profile",
            ["revisions", "environments", "variants", "none"],
            default="revisions",
            input_fn=input_fn,
            output_fn=output_fn,
        )
        profile = None if profile_choice == "none" else profile_choice
        rounds = (
            _prompt_int(
                "Comparison rounds",
                default=config.DEFAULTS["compare.rounds"],
                minimum=1,
                input_fn=input_fn,
                output_fn=output_fn,
            )
            if profile is not None
            else None
        )
        data = build_config(
            adapter_name,
            project=project,
            source_uri=detected.source_uri,
            suite=suite,
            quantities=quantities,
            profile=profile,
            rounds=rounds,
        )
        rendered = json.dumps(data, indent=1) + "\n"
        output_fn(f"\nPreview ({path}):\n{rendered}")
        if not _prompt_confirm(f"Write {path}?", default=True, input_fn=input_fn, output_fn=output_fn):
            return None
    except EOFError:
        output_fn("")
        return None

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(rendered, encoding="utf-8")
    return path
