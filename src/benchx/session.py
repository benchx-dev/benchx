"""Session loop: run two prepared targets side by side, then compare them.

This is the workbench's part (system-decomposition.md §3.4; prototype-design.md
§5, measure mode). The runner takes one order per invocation and no harness can
interleave two separate binaries, so something above the runner has to write one
work order per side and round, run them alternately, and hand the run to the
comparator. That loop lives here, and the CLI, a CI script, or a front end such
as `spin bench --compare` calls it.

The session builds nothing itself. Both targets must exist when it looks; a
target provider it calls may build them first (`prepare`), and plays the
target-provider role.

`compare_variants` is the same loop for one target: its sides are the two values
of one workload parameter of the benchmark (UC-02), so each round runs the cases
of one value, then the other's.
"""

import contextlib
import json
import logging
import os
import time
from pathlib import Path

from . import adapters, config, harnesses, log, orders, runner, snapshot
from . import compare as compare_mod
from . import target as target_mod
from .adapters import benchx_params
from .adapters.base import Unsupported, parametrized_workload
from .errors import SessionError
from .identity import normalize_remote

PROFILES = tuple(compare_mod.PROFILES)
# Rounds when neither --rounds nor compare.rounds says: even, so an order that alternates
# AB, BA, ... balances, and enough that the k = 3 threshold rarely flags a no-op change (#126).
ROUNDS = config.DEFAULTS["compare.rounds"]


def parse_target(text: str) -> tuple[str, str | None]:
    """`BUILD_DIR[:SOURCE_DIR]`."""
    build, _, source = text.partition(":")
    if not build:
        raise SessionError(f"empty build directory in target {text!r}")
    return build, source or None


def check_label_name(name: str) -> None:
    """A label name is a path segment of the environments comparison's axis, so it cannot hold a '/'.
    Refused when the label is given, by `bx bench` as it records it and by `parse_label` before the
    first round, not when `bx compare` meets it afterwards."""
    if "/" in name:
        raise SessionError(f"--label name {name!r} must not contain '/'")


def parse_label(text: str) -> tuple[str, str, str]:
    """`NAME=BASE,CONTENDER`, the two label values that name the sides."""
    name, _, values = text.partition("=")
    base, comma, contender = values.partition(",")
    if not (name and base and comma and contender) or "," in contender:
        raise SessionError(f"--label must be NAME=BASE,CONTENDER in measure mode, not {text!r}")
    check_label_name(name)
    return name, base, contender


KINDS = ("build", "working_tree")

logger = logging.getLogger(__name__)
MAX_LOGGED = 40  # the log's cap on a list, like its other lists


def _side(
    spec: str, suite: str, operation: str, harness, environment_variables=None, provider=None, timeout=None, name=None
) -> dict:
    """Locate and identify one side before anything runs.

    `spec` is `@CONFIG[=SOURCE_REF]` (ask the provider to `operation`) or a
    bare path, which the harness reads: Google Benchmark's is
    `BUILD_DIR[:SOURCE_DIR]` (read the build directory's sidecar, if any), and
    pyperf's is a working tree, its own source. A provider's description says
    which kind it is. The harness's adapter checks that the suite is there and
    usable, as the runner will, so a side it would refuse is refused before
    any round runs.
    """
    try:
        description = target_mod.resolve(spec, operation=operation, provider=provider)
    except target_mod.TargetError as e:
        logger.debug("%s: the target could not be resolved: %s", name or "target", e)
        raise SessionError(str(e)) from None
    source = None
    if description:
        kind = description["target"]["kind"]
        if kind not in KINDS:
            raise SessionError(f"{spec}: only build and working_tree targets are supported; {kind!r} is deferred")
        if "build" in description:
            raise SessionError(
                f"{spec}: a declared build is deferred in the implementation (the runner reads CMakeCache.txt)"
            )
        path = description["target"]["path"]
        # A working tree is its own source, as for the runner.
        source = description["target"].get("source_dir") or (path if kind == "working_tree" else None)
        uri = description["target"]["source"]["uri"]
    else:
        kind = harness.BARE_PATH_KIND
        path, source = parse_target(spec) if kind == "build" else (spec, spec)  # a working tree is its own source
        uri = None
    path = Path(path).resolve()
    if not path.is_dir():
        raise SessionError(f"{'build directory' if kind == 'build' else 'working tree'} not found: {path}")
    try:
        # The environment the runner will give the harness: inherited, plus the order's variables.
        adapters.get(harness.name).locate(path, suite, {**os.environ, **(environment_variables or {})}, timeout=timeout)
    except Unsupported as e:
        logger.debug(
            "%s: the %s adapter refused %s: %s",
            name or "target",
            harness.name,
            spec,
            " | ".join(str(problem) for problem in e.problems),
        )
        raise SessionError("; ".join(str(problem) for problem in e.problems)) from None
    if kind == "build" and ":" in spec and not spec.startswith("@"):
        source = parse_target(spec)[1] or source
    if kind == "build":
        source = source or snapshot.cmake_source_dir(path)
        identity = source and snapshot.git_identity(source)
        if not identity:
            raise SessionError(
                f"cannot locate the checkout {path} was built from "
                f"({snapshot.why_no_checkout(path, source)}); give BUILD_DIR:SOURCE_DIR"
            )
    else:
        identity = snapshot.git_identity(source) or snapshot.directory_identity(source)
        if not identity:
            raise SessionError(f"cannot identify the working tree {source}")
        snapshot.note_identity_fallback(identity)
    found = _found_benchmark(harness, path, suite, identity["path"])
    how = (
        "a provider (the project's target provider) answered " + operation
        if spec.startswith("@")
        else "a sidecar in the build directory"
        if description
        else "a bare path, read by the harness"
    )
    logger.debug(
        "%s: %s, found by %s: a %s at %s, source %s, revision %s, tree %s, %s; benchmark %s",
        name or "target",
        spec,
        how,
        kind,
        path,
        identity["path"],
        identity["revision"][:12],
        (identity.get("tree") or "none")[:12],
        identity["dirty"],
        f"{found['type']} {found['uri']}, {found['dirty']}" if found else "in the subject's tree",
    )
    return {
        "kind": kind,
        "path": path,
        "source": identity["path"],
        "identity": identity,
        "uri": uri,
        "benchmark": _benchmark(found),
        # As the runner records it: a benchmark in the subject's tree is dirty as the subject is.
        "benchmark_dirty": found["dirty"] if found else identity["dirty"],
        "text": target_mod.text(description),
        "labels": dict((description or {}).get("labels", {})),
    }


def _found_benchmark(harness, path: Path, suite: str, subject_source: str) -> dict | None:
    """The identity of the suite's code when it is not in the subject's checkout (see
    snapshot.benchmark_identity), else None. A suite that is a built binary is the subject's own."""
    if not adapters.get(harness.name).SUITE_IS_SOURCE:
        return None
    found = snapshot.benchmark_identity(path / suite, subject_source)
    if found is not None and not found.get("tree"):
        # Outside the checkout a suite is identified by one file (its blob id); an asv suite is a directory.
        raise SessionError(
            f"cannot record the suite {(path / suite).resolve()}: it is outside the subject's "
            f"checkout ({subject_source}), where a suite is identified by one file, which a "
            "directory is not; put it inside the checkout"
        )
    return found


def _benchmark(found: dict | None) -> dict | None:
    """The order's `benchmark` entry for a suite found outside the subject's checkout."""
    if found is None:
        return None
    return {
        "source": {"uri": found["uri"], "type": found["type"]},
        **({"revision": found["revision"]} if "revision" in found else {}),
    }


def run_directory(results_dir, run_key: str) -> Path:
    """Where a run's orders, artifacts and result files go when `--out` names no folder: its
    run key, `/` made `_`, under the results directory. The one place that builds it, so the CLI
    can name the folder (and put the log in it) before the session starts."""
    return Path(results_dir or "results") / run_key.replace("/", "_")


def _order(
    side: dict,
    *,
    harness,
    suite,
    filter,
    quantities,
    precision,
    environment_variables,
    project,
    run_key,
    source_uri,
    round_=None,
    slot=None,
    labels=None,
    case_s=orders.CASE_TIMEOUT_S,
    order_s=orders.ORDER_TIMEOUT_S,
    collectors=None,
    harness_verbosity=0,
) -> dict:
    """One side's order; for one round and slot of a comparison, or neither (`bx bench`)."""
    target = {
        "kind": side["kind"],
        "path": str(side["path"]),
        "source_dir": side["source"],
        "source": {"uri": source_uri, "type": "git"},
        **side["text"],
    }
    try:
        return orders.make_order(
            suite=harness.suite_entry(suite, filter),
            target=target,
            precision=precision,
            quantities=quantities,
            run_key=run_key,
            project=project,
            labels={**side["labels"], **(labels or {})},
            case_s=case_s,
            order_s=order_s,
            environment_variables=environment_variables,
            round_=round_,
            slot=slot,
            benchmark=side.get("benchmark"),
            collectors=collectors,
            harness_verbosity=harness_verbosity,
        )
    except orders.OrderError as e:
        logger.debug("the work order is not valid: %s", e)  # the problems, before the SessionError replaces them
        raise SessionError(f"work order{'' if round_ is None else f' for round {round_}'}: {e}") from None


def _harness(adapter, flags, file_precision=None, quantities=None) -> tuple:
    """The harness named by `adapter`, and its complete precision from `flags` over
    the config file's precision over its defaults. A flag the harness does not
    take, a precision or a quantity it cannot apply, is refused here, before any
    side is resolved."""
    if not adapter:
        raise SessionError("no adapter given: pass --adapter, or set adapter.name in benchx.conf.json")
    harness = harnesses.get(adapter)
    precision = harness.precision(harness.flags_to_precision(**(flags or {})), file_precision)
    try:
        adapters.get(harness.name).protocol(precision)
    except Unsupported as e:
        logger.debug(
            "the %s adapter cannot apply the precision: %s",
            harness.name,
            " | ".join(str(problem) for problem in e.problems),
        )
        raise SessionError("; ".join(str(problem) for problem in e.problems)) from None
    unknown = sorted(set(quantities or ()) - set(adapters.get(harness.name).QUANTITIES))
    if unknown:
        raise SessionError(f"{harness.name} does not report {', '.join(unknown)}")
    return harness, precision


def check_harness(adapter, flags, file_precision=None, quantities=None) -> None:
    """SessionError for a flag the harness does not take, or a precision or quantity it cannot
    apply. The CLI calls it in its check phase, so such a refusal comes before the log is
    started and leaves no output folder (the session repeats it, at no cost)."""
    _harness(adapter, flags, file_precision, quantities)


def _source_uri(sides, source_uri) -> str:
    """The one URI the sides' source is known by; SessionError if they disagree."""
    if source_uri:
        uris, origin = {normalize_remote(source_uri)}, "--source-uri or source.uri"
    else:
        uris = {
            normalize_remote(side["uri"], base=side["source"]) if side["uri"] else snapshot.source_uri(side["source"])
            for side in sides
        }
        origin = (
            "a side's description, or the origin remote of its checkout (else the git directory's parent, "
            "else a file:// URI of the directory)"
        )
    if len(uris) != 1:
        raise SessionError(f"the sides report different source URIs {sorted(uris)}; pass --source-uri")
    logger.debug("the source URI is %s, from %s", next(iter(uris)), origin)
    return uris.pop()


def _run_side(side: dict, path: Path, store=None, *, title="the order", **order) -> tuple[dict, dict | None]:
    """Write one side's order to `path`, run it (results go beside `orders/`),
    and deliver them to `store` unless it is None. The runner's summary, and the
    store's outcome (None without a store). `title` names the slot in the log."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_order(side, **order), indent=1) + "\n")
    logger.info("%s: order %s", title, path)  # before the wait it describes
    started = time.monotonic()
    # The order is this session's own, built from the user's configuration: its collectors may run.
    summary = runner.run(path, path.parent.parent, allow_collectors=True)
    logger.debug(
        "%s: work order %s; output %s; artifacts %s",
        title,
        summary["files"][0],
        summary["out"],
        Path(summary["out"]) / "artifacts",
    )  # the work order holds the -e values: the path, never the content
    try:
        outcome = store.ingest_paths(summary["files"]) if store else None
    except BaseException:
        logger.error(
            "%s: the results are in %s, not delivered to the store; bx ingest %s stores them",
            title,
            summary["out"],
            summary["out"],
        )
        raise
    delivered = (
        (
            f"; store: ingested {outcome['ingested']}, duplicate {outcome['duplicate']}, rejected "
            f"{len(outcome['rejected'])}"
        )
        if outcome
        else ""
    )
    logger.info(
        "%s: %d case(s), %d result(s)%s, %.1f s",
        title,
        summary["cases"],
        summary["results"],
        delivered,
        time.monotonic() - started,
    )
    return summary, outcome


def _rejected(outcome, where) -> None:
    """The store refused results during a comparison: each rejection (at most MAX_LOGGED), where `bx bench`
    prints them, with the round and side."""
    for r in outcome["rejected"][:MAX_LOGGED]:
        logger.warning("%s: rejected %s: %s: %s", where, r["document"], r["code"], r["message"])
    if len(outcome["rejected"]) > MAX_LOGGED:
        logger.warning("%s: and %d more rejected", where, len(outcome["rejected"]) - MAX_LOGGED)


@contextlib.contextmanager
def _stopped(slot, run_key, store, where):
    """A round that is interrupted or fails after an earlier slot was ingested: say how much is in the
    store and how to compare it. The exception goes on."""
    try:
        yield
    except BaseException as error:
        if slot:
            logger.log(
                logging.ERROR if isinstance(error, Exception) else logging.WARNING,
                "stopped in %s after %d slot(s) were ingested into %s; bx compare --run-key %s compares what is there",
                where,
                slot,
                store.path,
                run_key,
            )
        raise


def bench_target(
    target: str,
    *,
    suite: str,
    adapter: str,
    store=None,
    flags=None,
    file_precision=None,
    environment_variables=None,
    filter=None,
    quantities=("wall-time",),
    project=None,
    run_key=None,
    out=None,
    source_uri=None,
    case_s=orders.CASE_TIMEOUT_S,
    order_s=orders.ORDER_TIMEOUT_S,
    progress=None,
    build=True,
    provider=None,
    config_path=None,
    results_dir=None,
    collectors=None,
    round_=None,
    slot=None,
    labels=None,
    harness_verbosity=0,
) -> dict:
    """Run one target once: a comparison session of one order, with no comparison.
    It has a round, a slot and labels when the caller places it in a session that
    other calls join through the same run key. Results are delivered to `store`
    unless it is None.

    `target` is `@CONFIG[=SOURCE_REF]` or a bare path, which the harness reads
    (see `_side`); `adapter`, `flags` and the rest are as for `compare_targets`.
    Returns the runner's summary, with the store's `outcome` and the `precision`.
    Raises SessionError when the run cannot start, and runner.Refused when the
    runner refuses the order.
    """
    harness, precision = _harness(adapter, flags, file_precision, quantities)
    side = _side(
        target, suite, "prepare" if build else "describe", harness, environment_variables, provider, timeout=order_s
    )
    source_uri = _source_uri([side], source_uri)
    run_key = run_key or orders.default_run_key("bench")
    out = Path(out) if out else run_directory(results_dir, run_key)
    placed = "".join(
        [
            f", round {round_}" if round_ is not None else "",
            f", slot {slot}" if slot is not None else "",
            f", labels {labels}" if labels else "",
        ]
    )
    logger.info("run key %s, output %s%s", run_key, out, placed)
    if progress:
        progress(f"precision: {harness.describe_precision(precision, config_path)}")
    order_file = "order.json" if slot is None else f"order-{slot:04d}.json"  # one per slot, as compare_targets
    summary, outcome = _run_side(
        side,
        out / "orders" / order_file,
        store,
        title=f"slot {slot}" if slot is not None else "the order",
        harness=harness,
        suite=suite,
        filter=filter,
        quantities=quantities,
        precision=precision,
        environment_variables=environment_variables,
        project=project,
        run_key=run_key,
        source_uri=source_uri,
        case_s=case_s,
        order_s=order_s,
        collectors=collectors,
        harness_verbosity=harness_verbosity,
        round_=round_,
        slot=slot,
        labels=labels,
    )
    return {**summary, "outcome": outcome, "precision": precision}


def _refuse_unknown_tree(side: dict, name: str | None = None) -> None:
    """UC-03 §10: a dirty side is compared and labeled local-only. A side with no working-tree id
    (its dirty state is `unknown`) cannot be named, so it is refused before any measurement, not
    after R rounds. `name` says which side of a comparison, when there are two."""
    if side["identity"]["dirty"] == "unknown":  # schema §4.1: no tree id exactly when unknown
        who = f"{name} tree" if name else "tree"
        cause = side["identity"].get("why_unknown")
        raise SessionError(
            f"{who} {side['source']} has no working-tree id (its dirty state is "
            f"{side['identity']['dirty']}{f'; {cause}' if cause else ''}): the sides cannot be told "
            "apart, or checked for a change during the run. Make every tracked file in the tree "
            "readable (UC-03 §10)"
        )


def _note_local_only(progress, sides) -> None:
    """Say before measuring which (name, side) pairs are not clean: the comparison will be local-only.
    The messages are INFO, not WARNING: comparing uncommitted work is the expected case."""
    for name, side in sides:
        for what, state in (
            ("tree", side["identity"]["dirty"]),
            ("benchmark file", side["benchmark_dirty"] if side["benchmark"] else "clean"),
        ):
            if state != "clean":
                where = f" {side['source']}" if what == "tree" else ""
                progress(f"{f'{name} ' if name else ''}{what}{where} is {state}: the comparison will be local-only")


def _installed(files, key) -> dict | None:
    """The project the workers would import, from the first of one order's results that records it
    in `info.<key>.installed`, `key` being the adapter's CONTEXT_KEY (asv's and pyperf's record it)."""
    for path in files:
        facts = json.loads(Path(path).read_text()).get("provenance", {}).get("info", {}).get(key, {})
        if facts.get("installed", {}).get("path"):
            return facts["installed"]
    return None


def _warn_same_build(sides, installed) -> None:
    """#185: two trees that imported the project from one file measured one build twice. Only a
    warning: two revisions of a benchmark suite may rightly share one build. The path alone says
    which build: the version attributes are recorded only when the suite imported the project at
    module level, which the two revisions of a suite need not both do."""
    aa = sides[0]["identity"].get("tree") == sides[1]["identity"].get("tree")
    if aa or None in installed or installed[0]["path"] != installed[1]["path"]:
        return
    log.console(__name__).warning(  # on the terminal at the default verbosity, not only in the log
        "both sides imported %s from %s: unless only the benchmarks differ, this compares one build "
        "with itself. To compare builds, run bx bench in each build's environment with one --run-key, "
        "then bx compare --run-key",
        installed[0].get("name", "the project"),
        installed[0]["path"],
    )


def counterbalanced(round_, sides):
    """The two sides in the order they run in round `round_` (from 0): baseline first in even
    rounds, contender first in odd ones. A drift that slows whichever side runs second then
    pushes half the rounds each way, so it widens the noise instead of biasing the effect (#126)."""
    sides = list(sides)
    return sides if round_ % 2 == 0 else sides[::-1]


def compare_targets(
    baseline: str,
    contender: str,
    *,
    profile: str,
    suite: str,
    rounds: int,
    store,
    adapter,
    flags=None,
    file_precision=None,
    environment_variables=None,
    filter=None,
    quantities=("wall-time",),
    project=None,
    label=None,
    run_key=None,
    out=None,
    source_uri=None,
    k=config.DEFAULTS["compare.k"],
    min_rounds=config.DEFAULTS["compare.min_rounds"],
    progress=None,
    build=True,
    provider=None,
    results_dir=None,
    case_s=orders.CASE_TIMEOUT_S,
    order_s=orders.ORDER_TIMEOUT_S,
    config_path=None,
    collectors=None,
    harness_verbosity=0,
) -> dict:
    """Alternate baseline and contender over `rounds` rounds, deliver every
    result to `store`, and return the run-mode comparison document.

    `baseline` and `contender` are `BUILD_DIR[:SOURCE_DIR]` or `@CONFIG[=SOURCE_REF]`;
    a provider is asked to `prepare` (it may build) unless `build` is false, when
    it is only asked to `describe`. For `environments`,
    `label` is (name, baseline value, contender value).

    `adapter` names the harness; `flags` are its precision flags by keyword
    (`harnesses.Harness.FLAGS`), over `file_precision` (the config file's) and
    its defaults. `provider` is the (command, directory) a `@CONFIG` target
    calls. `quantities` are collected in every order. `environment_variables`
    are set for both sides alike, and so become workload parameters of both.
    Raises SessionError when the session cannot start, and runner.Refused when
    the runner refuses an order.
    """
    if profile not in PROFILES:
        raise SessionError(f"profile {profile!r} is not in the implementation ({', '.join(PROFILES)})")
    if profile == "variants":
        raise SessionError(
            "the variants profile compares two values of one parameter of one target: use compare_variants"
        )
    if rounds < 1:
        raise SessionError("--rounds must be at least 1")
    if profile == "environments" and label is None:
        raise SessionError("the environments profile needs --label NAME=BASE,CONTENDER")
    if profile == "revisions" and label is not None:
        raise SessionError("--label names the sides of an environments comparison; revisions are named by their trees")
    harness, precision = _harness(adapter, flags, file_precision, quantities)
    operation = "prepare" if build else "describe"
    sides = [
        _side(spec, suite, operation, harness, environment_variables, provider, timeout=order_s, name=name)
        for name, spec in (("baseline", baseline), ("contender", contender))
    ]
    if profile == "revisions":
        for name, side in zip(("baseline", "contender"), sides):
            _refuse_unknown_tree(side, name)
    if progress:
        _note_local_only(progress, zip(("baseline", "contender"), sides))
    source_uri = _source_uri(sides, source_uri)
    if len({json.dumps((side.get("benchmark") or {}).get("source")) for side in sides}) != 1:
        logger.debug(
            "the sides' benchmark sources: %s",
            "; ".join(
                f"{name} {(side.get('benchmark') or {}).get('source') or 'the subject own tree'}"
                for name, side in zip(("baseline", "contender"), sides)
            ),
        )
        raise SessionError("the sides' suites come from different sources; give --suite as one absolute path")

    run_key = run_key or orders.default_run_key("compare")
    out = Path(out) if out else run_directory(results_dir, run_key)
    labels = [{label[0]: label[1]}, {label[0]: label[2]}] if label else [None, None]
    logger.info("run key %s, output %s, %d round(s)", run_key, out, rounds)
    logger.debug(
        "the baseline value for the comparison is %s: %s; the baseline runs first in rounds 1, 3, ... "
        "and the contender in rounds 2, 4, ...",
        label[1] if profile == "environments" else sides[0]["identity"].get("tree"),
        "the first label value" if profile == "environments" else "the first target's tree id",
    )

    slot = 0
    installed = {}  # side name -> the project it imported in round 1
    for round_ in range(rounds):
        for name, side, side_labels in counterbalanced(round_, zip(("baseline", "contender"), sides, labels)):
            title = f"slot {slot + 1}/{rounds * 2}, round {round_ + 1}/{rounds}, {name}"
            with _stopped(slot, run_key, store, title):
                summary, outcome = _run_side(
                    side,
                    out / "orders" / f"order-{slot:04d}.json",
                    store,
                    title=title,
                    harness=harness,
                    suite=suite,
                    filter=filter,
                    quantities=quantities,
                    precision=precision,
                    environment_variables=environment_variables,
                    project=project,
                    run_key=run_key,
                    source_uri=source_uri,
                    round_=round_,
                    slot=slot,
                    labels=side_labels,
                    case_s=case_s,
                    order_s=order_s,
                    collectors=collectors,
                    harness_verbosity=harness_verbosity,
                )
                if outcome["rejected"]:
                    _rejected(outcome, title)
                    codes = sorted({r["code"] for r in outcome["rejected"]})
                    raise SessionError(f"the store rejected results of round {round_} ({name}): {', '.join(codes)}")
            if progress:
                progress(f"round {round_ + 1}/{rounds} {name}: {summary['results']} result(s)")
            if round_ == 0:
                installed[name] = _installed(summary["files"][1:], adapters.get(harness.name).CONTEXT_KEY)
            slot += 1
        if round_ == 0 and profile == "revisions":
            _warn_same_build(sides, [installed["baseline"], installed["contender"]])

    base_value = label[1] if profile == "environments" else sides[0]["identity"]["tree"]
    return compare_mod.compare(
        store.documents(run_key),
        run_key=run_key,
        profile=profile,
        baseline=base_value,
        label=label[0] if label else None,
        k=k,
        min_rounds=min_rounds,
    )


def _declared_by(runnable: dict, environment_variables) -> dict[str, list[str]]:
    """Each workload parameter an order would record, and who declares it: the selected
    benchmarks' `param_names`, and the order's `-e` variables (shown as `-e`), which the
    runner records as workload parameters too."""
    found: dict[str, list[str]] = {}
    for name, info in sorted(runnable["benchmarks"].items()):
        for parameter in info["param_names"]:
            found.setdefault(parameter, []).append(name)
    for name in sorted(environment_variables or {}):
        found.setdefault(name, []).append("-e")
    return found


def _infer_parameter(runnable: dict, environment_variables) -> str:
    """The workload parameter to vary when the caller names none: the only one the selected
    benchmarks and the order's variables give. Several are refused, naming who declares each."""
    found = _declared_by(runnable, environment_variables)
    if not found:
        raise SessionError(
            "nothing to vary: no workload parameter in the selected benchmarks (declare one in `params`/`param_names`)"
        )
    if len(found) > 1:
        who = ", ".join(f"{parameter} ({', '.join(declared)})" for parameter, declared in sorted(found.items()))
        raise SessionError(
            f"several workload parameters: {who}: give --vary NAME, or --filter to select the benchmarks"
        )
    return next(iter(found))


def _split_cases(module, runnable: dict, cases: list[str], parameter: str) -> tuple[dict, list[str]]:
    """The selected cases by their value of `parameter`, as the search names that select each
    one exactly (`benchx_params.search_name`), in declaration order; and the benchmarks that
    have no such parameter, whose cases run on neither side."""
    by_value: dict[str, list[str]] = {}
    without: list[str] = []
    for case in cases:
        name, index = runnable["cases"][case]
        value = module.workload(case, runnable)[1].get(parameter)
        if value is None:
            if name not in without:
                without.append(name)
            continue
        by_value.setdefault(value, []).append(
            benchx_params.search_name(name, runnable["benchmarks"][name]["params"], index)
        )
    return by_value, without


def _the_two_values(runnable: dict, cases: list[str], parameter: str) -> list[str]:
    """The two values of `parameter` the selected cases take, in declaration order. Every
    benchmark that has the parameter must take the same two, or a third value would fail
    `two-sides` only after the whole run."""
    taken: dict[str, list[str]] = {}
    for case in cases:
        name, index = runnable["cases"][case]
        info = runnable["benchmarks"][name]
        if parameter in info["param_names"]:
            value = benchx_params.combination(info["params"], index)[info["param_names"].index(parameter)]
            taken.setdefault(name, [])
            if value not in taken[name]:
                taken[name].append(value)
    if not taken:
        declared = sorted(_declared_by(runnable, None))
        raise SessionError(
            f"no selected benchmark declares a parameter {parameter!r}"
            + (f" (declared: {', '.join(declared)})" if declared else "")
        )
    values = next(iter(taken.values()))
    if len(values) != 2 or any(set(v) != set(values) for v in taken.values()):
        shown = "; ".join(f"{name}: {', '.join(v)}" for name, v in taken.items())
        raise SessionError(
            f"a comparison has two sides: the selected benchmarks must take the same two "
            f"values of {parameter}, not [{shown}]. Narrow them with --filter"
        )
    return values


def compare_variants(
    target: str,
    *,
    suite: str,
    rounds: int,
    store,
    adapter,
    parameter=None,
    baseline=None,
    flags=None,
    file_precision=None,
    environment_variables=None,
    filter=None,
    quantities=("wall-time",),
    project=None,
    run_key=None,
    out=None,
    source_uri=None,
    k=config.DEFAULTS["compare.k"],
    min_rounds=config.DEFAULTS["compare.min_rounds"],
    progress=None,
    build=True,
    provider=None,
    results_dir=None,
    case_s=orders.CASE_TIMEOUT_S,
    order_s=orders.ORDER_TIMEOUT_S,
    config_path=None,
    collectors=None,
    harness_verbosity=0,
) -> dict:
    """Alternate the two values of one workload parameter of one target over `rounds` rounds,
    deliver every result to `store`, and return the run-mode comparison document (UC-02).

    The benchmark declares the parameter (`params` and `param_names`). `parameter` is its
    name, else the only parameter the selected benchmarks and `environment_variables` give.
    Each round runs one order per value: that value's cases only, `baseline` first at slot
    2r (a value as recorded, `'baseline'` with its quotes; default the first declared), the
    other at slot 2r + 1. Benchmarks without the parameter run on neither side. The other
    arguments are as for `compare_targets`. Raises SessionError when the session cannot
    start, and runner.Refused when the runner refuses an order.
    """
    if rounds < 1:
        raise SessionError("--rounds must be at least 1")
    harness, precision = _harness(adapter, flags, file_precision, quantities)
    module = adapters.get(harness.name)
    if not hasattr(module, "workload"):
        raise SessionError(
            f"variants needs a parameter the benchmark declares, and {harness.name} benchmarks have none"
        )
    if module.workload is not parametrized_workload:  # `_split_cases` reads asv-style `params`
        raise SessionError(f"--profile variants does not support {harness.name} benchmarks yet")
    side = _side(
        target, suite, "prepare" if build else "describe", harness, environment_variables, provider, timeout=order_s
    )
    _refuse_unknown_tree(side)
    if progress:
        _note_local_only(progress, [(None, side)])
    source_uri = _source_uri([side], source_uri)

    # List the cases once, as the runner will, to find the parameter and split them by value.
    env = {**os.environ, **(environment_variables or {})}
    try:
        runnable = module.locate(side["path"], suite, env, timeout=order_s)
        cases = module.list_cases(runnable, filter, env, timeout=order_s)
    except Unsupported as e:
        logger.debug("listing the cases was refused: %s", " | ".join(str(problem) for problem in e.problems))
        raise SessionError("; ".join(str(problem) for problem in e.problems)) from None
    if parameter is None:
        parameter = _infer_parameter(runnable, environment_variables)
        if progress:
            progress(f"varying: {parameter} (the only parameter)")
    by_value, without = _split_cases(module, runnable, cases, parameter)
    values = _the_two_values(runnable, cases, parameter)
    if baseline is None:
        baseline = values[0]
    elif baseline not in values:
        raise SessionError(f"baseline {baseline!r} is not a value of {parameter}; use one of: {', '.join(values)}")
    contender = next(value for value in values if value != baseline)
    if without and progress:
        progress(f"not run on either side (no parameter {parameter}): {', '.join(without)}")

    run_key = run_key or orders.default_run_key("compare")
    out = Path(out) if out else run_directory(results_dir, run_key)
    filters = {value: harnesses.exact_filter(by_value[value], harness.ARGUMENTS) for value in values}
    logger.info("run key %s, output %s, %d round(s)", run_key, out, rounds)
    logger.info(
        "varying %s: baseline %s, contender %s; %s",
        parameter,
        baseline,
        contender,
        ", ".join(f"{len(by_value[value])} case(s) with {value}" for value in values),
    )
    if logger.isEnabledFor(logging.DEBUG):
        declared = _declared_by(runnable, environment_variables)
        logger.debug(
            "parameters declared: %s", "; ".join(f"{name}: {', '.join(who)}" for name, who in declared.items())
        )
        for value in values:
            shown = by_value[value][:MAX_LOGGED]
            more = f", and {len(by_value[value]) - len(shown)} more" if len(by_value[value]) > len(shown) else ""
            logger.debug("%s=%s runs filter %s: %s%s", parameter, value, filters[value], ", ".join(shown), more)

    slot = 0
    for round_ in range(rounds):
        for value in counterbalanced(round_, (baseline, contender)):
            title = f"slot {slot + 1}/{rounds * 2}, round {round_ + 1}/{rounds}, {parameter}={value}"
            with _stopped(slot, run_key, store, title):
                summary, outcome = _run_side(
                    side,
                    out / "orders" / f"order-{slot:04d}.json",
                    store,
                    title=title,
                    harness=harness,
                    suite=suite,
                    filter=filters[value],
                    quantities=quantities,
                    precision=precision,
                    environment_variables=environment_variables,
                    project=project,
                    run_key=run_key,
                    source_uri=source_uri,
                    round_=round_,
                    slot=slot,
                    case_s=case_s,
                    order_s=order_s,
                    collectors=collectors,
                    harness_verbosity=harness_verbosity,
                )
                if outcome["rejected"]:
                    _rejected(outcome, title)
                    codes = sorted({r["code"] for r in outcome["rejected"]})
                    raise SessionError(
                        f"the store rejected results of round {round_} ({parameter}={value}): {', '.join(codes)}"
                    )
            if progress:
                progress(f"round {round_ + 1}/{rounds} {parameter}={value}: {summary['results']} result(s)")
            slot += 1

    return compare_mod.compare(
        store.documents(run_key),
        run_key=run_key,
        profile="variants",
        baseline=baseline,
        parameter=parameter,
        k=k,
        min_rounds=min_rounds,
    )
