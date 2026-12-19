"""The run-profile selector: two sides of one run, as a profile defines them (comparator.md §2.3).

A profile is a projection built here from the identity policy: its axis says what
tells the sides apart, the policy's roles what must match for two results to be
compared, and its invariants what makes the sides meaningful (schema §5.5). The
checks a method needs, such as alternation, are the method's to ask for. Units
are the profile projection's series.
"""

import collections
import dataclasses
import json
import logging
import re

from . import identity
from .core import canonical
from .evidence import COLUMNS, CompareError, Evidence, Row, Selection, Selector, result_ref, slot_schedule
from .key import escape, get
from .projection import Projection, axis_order, declared_workload, estimate, said, values, workload_label
from .results import store_project
from .snapshot import DIRTY_WARNINGS

logger = logging.getLogger(__name__)

# Run comparisons check timing after grouping. History still matches all three facts.
_TIMING_PATHS = {
    "/coordinates/protocol/synchronization": "ignore",
    "/coordinates/protocol/meter": "ignore",
    "/coordinates/resource_selection": "ignore",
}
PROFILES = {
    # UC-03: two subject trees from one run.
    "revisions": Projection(
        identity.POLICY_DATA,
        ["/provenance/subject_tree"],
        profile="benchx/profile/revisions/v2",
        paths=_TIMING_PATHS,
        invariants=["one-run", "two-sides", "one-tree-per-side", "one-benchmark-tree", "compatible-synchronization"],
    ),
    # UC-04: one revision measured two ways. A side is what its subject
    # configuration, pinned components, and system are; the caller's label,
    # put in front of the axis per comparison, only names it.
    "environments": Projection(
        identity.POLICY_DATA,
        ["/coordinates/subject/configuration", "/coordinates/subject/components", "/coordinates/environment/system"],
        profile="benchx/profile/environments/v2",
        paths={**_TIMING_PATHS, "/revision/key": "match", "/provenance/subject_tree": "match"},
        invariants=["one-run", "two-sides", "sides-differ", "compatible-synchronization"],
    ),
    # UC-02: one revision, one environment, two values of one workload parameter. Everything else
    # must agree, so the axis (the parameter) is added per comparison: see `profile_projection`.
    "variants": Projection(
        identity.POLICY_DATA,
        [],
        profile="benchx/profile/variants/v2",
        paths={**_TIMING_PATHS, "/revision/key": "match", "/provenance/subject_tree": "match"},
        invariants=["one-run", "two-sides", "one-benchmark-tree", "compatible-synchronization"],
    ),
}
# Profiles for which a failed attempt on either side leaves its unit without a verdict (UC-02 §10):
# a variant that times out in the slow rounds must not be judged on the fast ones. Under the other
# profiles a method sees the remaining attempts. A selector's rule, so it holds for every method.
STRICT_STATUS = {"variants"}
# The version a harness records for a benchmark (asv's hash, the pyperf function's): when it alone differs, the
# benchmark's own code changed, and the unit is "not comparable" as in `asv compare`, not a failed invariant.
_BENCHMARK_VERSION = re.compile(r"/coordinates/protocol/[^/]+/benchmark_version")
FAILED_STATUSES = ("partial", "censored", "error")  # `skipped` is not a failure
WORKLOAD = "/coordinates/workload"
PARAMETERS = WORKLOAD + "/parameters/"
_PARAMETER_NAME = re.compile(r"[A-Za-z0-9_-]+")
ROLES = ("baseline", "contender")


def _c(value) -> str:
    return canonical(value).decode()


def profile_projection(profile: str, label: str | None = None, parameter: str | None = None) -> Projection:
    """The profile's projection; for environments, with the label that names
    the sides at the front of its axis, and for variants, with the workload
    parameter whose two values are the sides."""
    if profile not in PROFILES:
        raise CompareError(f"profile {profile!r} is not in the implementation ({', '.join(PROFILES)})")
    projection = PROFILES[profile]
    if profile == "environments":
        if not label:
            raise CompareError("the environments profile needs the label that names the sides")
        if "/" in label:  # a path segment of the axis (projection.with_axis_first would raise ProjectionError)
            raise CompareError(f"label {label!r}: a label name must not contain '/'")
        projection = projection.with_axis_first(f"/provenance/labels/{label}")
    if profile == "variants":
        if not parameter:
            raise CompareError("the variants profile needs the workload parameter whose values are the sides")
        if not _PARAMETER_NAME.fullmatch(parameter):  # keeps the document's `varying` a token
            raise CompareError(f"workload parameter {parameter!r}: use letters, digits, '_' and '-' only")
        projection = projection.with_axis_first(PARAMETERS + parameter)
    return projection


def _run_documents(documents, run_key) -> list[dict]:
    """The measurands of one run, in a fixed order, so the same results give the same document."""
    found = sorted(
        (d for d in documents if d["provenance"].get("run_key") == run_key and _measurand(d)),
        key=lambda d: (d["producer"]["name"], d["ingest_key"]),
    )
    if not found:
        raise CompareError(f"no results for run {run_key!r}")
    return found


def infer_parameter(documents, run_key) -> str:
    """The workload parameter a variants comparison of this run varies, when the caller names none:
    the only parameter the run's results carry. An `-e` variable counts, since the runner records
    it as a workload parameter. Read mode only; measure mode asks before running (session)."""
    names = sorted(
        {
            name
            for d in _run_documents(documents, run_key)
            for name in (d["coordinates"]["workload"].get("parameters") or {})
        }
    )
    if not names:
        raise CompareError(
            "nothing to vary: no workload parameter in the results "
            "(declare one with `params`/`param_names` or parametrize a pytest test or fixture)"
        )
    if len(names) > 1:
        raise CompareError(f"several workload parameters ({', '.join(names)}): give --vary NAME")
    return names[0]


def dotted(pointer: str) -> str:
    return pointer[1:].replace("/", ".")


def _measurand(doc) -> bool:
    """Whether the result is what its attempt set out to measure. A condition
    measurement (`measurement.kind: condition`, schema §4.4), such as the
    runner's load average, is kept beside the measurands and never compared."""
    return doc["measurement"].get("kind", "measurand") == "measurand"


def _failed(invariant: str, detail: str, **where) -> dict:
    return {"invariant": invariant, **where, "detail": detail}


# These mappings predate harness-added waits. A missing field from another
# producer (or a newer mapping) establishes nothing about the frequency.
_NO_WAIT_MAPPINGS = {
    ("benchx/pyperf-adapter", "pyperf-to-benchx/v1"),
    ("benchx/asv-adapter", "asv-on-pyperf/v1"),
    ("benchx/asv-adapter", "asv-on-pyperf/v2"),
    ("benchx/pytest-benchmark-adapter", "pytest-on-pyperf/v1"),
}
_FREQUENCIES = ("none", "per-call", "per-batch")


def _frequency(doc: dict) -> str:
    protocol = doc["coordinates"]["protocol"]
    if "synchronization" in protocol:
        value = protocol["synchronization"]
        # Preserve unknowns exactly, including the distinction between an
        # explicit legacy string, a JSON null and an absent field.
        return value if value in _FREQUENCIES else _c(value)
    producer = doc["producer"]
    if (producer["name"], producer.get("mapping_version")) in _NO_WAIT_MAPPINGS:
        return "none"
    return "unreported"


def _synchronization_problem(baseline, contender) -> str | None:
    """Compatibility is pairwise. A common 'none' baseline cannot link two different waits."""
    if not baseline or not contender:
        return None  # missing or unsuccessful sides have their own status
    a, b = ({_frequency(d) for d in docs} for docs in (baseline, contender))
    if len(a) == len(b) == 1:
        pair = a | b
        if a == b or ("none" in pair and pair.issubset(_FREQUENCIES)):
            return None
        problem = "incompatible synchronization frequencies"
    else:
        problem = "multiple synchronization frequencies on one side"
    return f"{problem} (baseline {', '.join(sorted(a))}, contender {', '.join(sorted(b))})"


class RunProfile(Selector):
    name = "benchx/run-profile"
    version = "v1"

    def select(self, documents, *, run_key, profile, baseline, label=None, parameter=None) -> Selection:
        projection = profile_projection(profile, label, parameter)
        documents = _run_documents(documents, run_key)
        naming = projection.axis[0]
        varying = dotted(naming)
        params = {
            "run_key": run_key,
            "profile": profile,
            "baseline": baseline,
            **({"label": label} if profile == "environments" and label else {}),
            **({"parameter": parameter} if profile == "variants" else {}),
        }
        selection = Selection(
            selector={"name": self.name, "version": self.version, "params": params},
            estimator=dict(identity.MEDIAN),
            identity_schema=projection.identity_schema,
            local_only=any(
                d["provenance"][f] != "clean" for d in documents for f in ("subject_dirty", "benchmark_dirty")
            ),
            inputs=[result_ref(d) for d in documents],
            sides={"varying": varying, "baseline": baseline},
        )
        if profile == "variants":
            # Variants are usually measured by one command, so say how to get an alternating run.
            selection.advice["alternating-slots"] = (
                "; make one bx bench call per value, each with --run-key, "
                "--round and --slot, or run bx compare TARGET --profile variants"
            )
        projected = [projection.apply(d, store_project(d)) for d in documents]
        if any(p.axis[0] is None for p in projected):
            if profile == "revisions":
                # UC-03 §10: a side with no working-tree id (its dirty state is `unknown`) cannot be named.
                detail = (
                    f"a result has no {varying}: its tree's dirty state is unknown, so the side cannot be told "
                    "apart from the other or checked for a change during the run. Make every file in the "
                    "tree readable, or git-ignore it"
                )
            elif profile == "variants":
                detail = (
                    f"a result has no workload parameter {parameter}: declare it with "
                    "`params`/`param_names` or parametrize a pytest test or fixture"
                )
            else:
                detail = (
                    f"a result has no {varying}: give every bx bench call --label NAME=VALUE, and name that label here"
                )
            selection.failed.append(_failed("sides", detail))
            selection.stopped = True
            return selection

        # A side is a distinct axis value, named by its first part (a tree, a label).
        sides = [_c(p.axis) for p in projected]
        names = {side: p.axis[0] for side, p in zip(sides, projected)}
        if profile == "revisions":
            matches = {
                side
                for side, d in zip(sides, documents)
                if names[side].startswith(baseline) or d["revision"]["key"].startswith(baseline)
            }
        else:
            matches = {side for side in names if names[side] == baseline}
        if len({_c(names[side]) for side in matches}) != 1:
            raise CompareError(
                f"baseline {baseline!r} matches {len(matches)} sides of {sorted(map(str, names.values()))}"
            )
        base = sorted(matches)[0]  # several sides of one name fail two-sides below
        # The side, not how the caller abbreviated it: one comparison, one document.
        params["baseline"] = selection.sides["baseline"] = names[base]
        if len(names) != 2:
            selection.failed.append(
                _failed("two-sides", f"{len(names)} sides: {sorted(_c(n) for n in names.values())}")
            )
            selection.stopped = True
            return selection
        contender = next(side for side in names if side != base)
        selection.sides["contender"] = names[contender]
        if profile == "revisions":
            how = (
                "a prefix of the side's tree id"
                if any(str(names[s]).startswith(baseline) for s in matches)
                else "a prefix of a result's revision.key"
            )
        else:
            how = "equality with the recorded value"
        logger.info(
            "baseline %s (asked: %s, matched by %s), contender %s", names[base], baseline, how, names[contender]
        )
        _log_declarations(documents, sides, base, contender)
        selection.sides["declared"] = {
            role: _declared(next(d for d, x in zip(documents, sides) if x == side))
            for role, side in zip(ROLES, (base, contender))
        }
        selection.slots = slot_schedule((COLUMNS["slot"].read(d), s) for d, s in zip(documents, sides))
        selection.failed.extend(self._profile_invariants(projection, documents, names, sides, base, contender, varying))
        units, disagreements = self._units(projection, documents, projected, sides, base, contender)
        selection.disagreements.extend(disagreements)
        strict = profile in STRICT_STATUS
        selection.units.extend(
            self._unit(projection, unit, base, contender, strict)
            for unit in sorted(units, key=lambda u: _unit_order(_workload(u["docs"], projection.axis), u["quantity"]))
        )
        ignored = collections.Counter(p for u in selection.units for p in (u.unmatched_differences or ()))
        if ignored:
            logger.debug(
                "facts that differ between the sides but that the identity policy ignores, so no invariant fails: %s",
                ", ".join(f"{pointer} ({n} unit(s))" for pointer, n in sorted(ignored.items())),
            )
        return selection

    def _profile_invariants(self, projection, documents, names, sides, base, contender, varying) -> list[dict]:
        """Run-level invariants (schema §5.5, comparator.md §3), as the profile names them."""
        check, failed = set(projection.invariants), []
        if "sides-differ" in check:
            a, b = (json.loads(side) for side in (base, contender))
            if all(x == y for path, x, y in zip(projection.axis, a, b) if not path.startswith("/provenance/")):
                failed.append(
                    _failed(
                        "sides-differ",
                        f"the sides differ only in their label ({varying}): nothing recorded about the "
                        "environment differs. Describe what differs with a context collector "
                        "(collectors in benchx.conf.json) or a setup file for each environment",
                    )
                )
        if "one-tree-per-side" in check:
            trees = {
                side: {d["provenance"].get("subject_tree") for d, x in zip(documents, sides) if x == side}
                for side in (base, contender)
            }
            if any(len(t) != 1 or None in t for t in trees.values()) or trees[base] == trees[contender]:
                failed.append(_failed("one-tree-per-side", "each side must have one tree id, and the two must differ"))
        if "one-benchmark-tree" in check:
            failed.extend(_benchmark_file(documents, names, sides))
        return failed

    def _units(self, projection, documents, projected, sides, base, contender) -> tuple[list[dict], list[dict]]:
        """Units are series: the results of one workload variant and quantity, grouped by fingerprint under
        the profile's projection, in the attempts that succeeded. A failed attempt reports none of the matched
        facts (runtime, harness version), so it joins its variant's unit, to be excluded and listed, rather
        than starting a series of its own (a1da0f5).

        Several series for one variant mean the sides disagree on a matched fact: `sides-agree`, which takes
        that unit out and leaves the others. Only a benchmark's own recorded version differing is the benchmark
        edited, not comparable (`benchmark-changed`). A variant on one side only is one series, merely missing;
        this is what tells the cases apart."""
        variants = {}
        for d, p, s in zip(documents, projected, sides):
            quantity = d["measurement"]["quantity"]["name"]
            variant = {ptr: v for ptr, v in p.identity.items() if ptr == WORKLOAD or ptr.startswith(WORKLOAD + "/")}
            unit = variants.setdefault(
                (_c(variant), quantity),
                {
                    "quantity": quantity,
                    "docs": {base: [], contender: []},
                    "succeeded": {base: [], contender: []},
                    "series": {},
                    "attempted": {},
                    "identities": [],
                },
            )
            unit["docs"][s].append(d)
            fingerprint = projection.series_fingerprint(p, quantity, identity.MEDIAN)
            unit["attempted"][fingerprint] = None
            if d["measurement"]["status"] == "success":
                unit["succeeded"][s].append(d)
                unit["series"][fingerprint] = None
                unit["identities"].append(p.identity)
        units, failed = [], []
        for (_, quantity), unit in variants.items():
            # The one series of the results that count (the successful ones, else every attempt), when they share one.
            counted = unit["series"] or unit["attempted"]
            unit["series"] = next(iter(counted)) if len(counted) == 1 else None
            differing = _differing(unit["identities"]) if unit["identities"] else []
            if differing and all(_BENCHMARK_VERSION.fullmatch(p) for p in differing):
                unit["changed"] = True
            elif differing:
                failed.append(
                    _failed(
                        "sides-agree",
                        f"{', '.join(differing)} differ",
                        workload=_workload(unit["docs"], projection.axis),
                        quantity=quantity,
                    )
                )
                continue
            elif "compatible-synchronization" in projection.invariants:
                succeeded = unit["succeeded"]
                if problem := _synchronization_problem(succeeded[base], succeeded[contender]):
                    failed.append(
                        _failed(
                            "compatible-synchronization",
                            problem,
                            workload=_workload(unit["docs"], projection.axis),
                            quantity=quantity,
                        )
                    )
                    continue
            units.append(unit)
        return units, failed

    def _unit(self, projection, unit, base, contender, strict=False) -> Evidence:
        by_side = unit["docs"]
        workload = _workload(by_side, projection.axis)
        rows = tuple(_row(d, role) for role, side in zip(ROLES, (base, contender)) for d in by_side[side])
        absent = tuple(role for role, side in zip(ROLES, (base, contender)) if not by_side[side])
        if absent:
            quantity = next(d for docs in by_side.values() for d in docs)["measurement"]["quantity"]
            return Evidence(unit["series"], workload, quantity, ROLES, rows, missing=absent)
        succeeded = unit["succeeded"]
        if unit.get("changed"):
            # As in `asv compare`: the results measure different code, so none is used, and nothing is said
            # about how they differ or what went wrong in them; the unit is only listed (comparator.md §3).
            rows = tuple(
                row if row.exclusion else dataclasses.replace(row, exclusion="benchmark-changed") for row in rows
            )
            return Evidence(
                unit["series"],
                workload,
                by_side[base][0]["measurement"]["quantity"],
                ROLES,
                rows,
                no_verdict="benchmark-changed",
            )
        if strict and any(d["measurement"]["status"] in FAILED_STATUSES for docs in by_side.values() for d in docs):
            no_verdict = "side-failed"  # UC-02 §10
        elif not all(succeeded.values()):
            no_verdict = "not-measured"  # a side with no successful attempt: more rounds would not help
        else:
            no_verdict = None
        first = {side: by_side[side][0] for side in (base, contender)}
        return Evidence(
            unit["series"],
            workload,
            first[base]["measurement"]["quantity"],
            ROLES,
            rows,
            unmatched_differences=tuple(_differences(projection, succeeded[base], succeeded[contender])),
            caveats=tuple(
                _caveats(by_side, base, contender) + _timing_caveats(workload, succeeded[base], succeeded[contender])
            ),
            no_verdict=no_verdict,
        )


RUN_PROFILE = RunProfile()


def _row(doc: dict, side: str) -> Row:
    measurement = doc["measurement"]
    columns = {name: key.read(doc) for name, key in COLUMNS.items()}
    if measurement["status"] != "success":
        status, reason = measurement["status"], measurement.get("reason")
        why = f"{status}: {reason}" if reason else status
        return Row(result_ref(doc), side, columns, exclusion=f"{why}: {said(doc)}" if said(doc) else why, status=status)
    batch = values(doc)
    found = estimate(identity.MEDIAN, batch)
    if found is None:  # comparator.md §3: a result without a usable estimate is excluded with its reason
        return Row(result_ref(doc), side, columns, exclusion="no usable estimate: the result has no observations")
    return Row(result_ref(doc), side, columns, found, tuple(batch))


def _benchmark_file(documents, names, sides) -> list[dict]:
    """The `one-benchmark-tree` invariant (schema §5.5, UC-03 §10, UC-02 §5). A benchmark recorded apart from
    the subject has its own `benchmark_tree`, which differs from `subject_tree`; it must be one file
    on both sides and in every round. A benchmark in the subject's checkout has `benchmark_tree`
    equal to `subject_tree` and differs between the sides as the subject does, so it is not
    checked. A result without a `benchmark_tree` (a thin result) is outside the rule.

    An in-tree record must also name the subject's source as its benchmark's: one that does not is
    malformed. The reverse is not required, since a suite in another checkout of the same
    repository has the subject's source URI but its own file id."""
    found, malformed = [], []
    for d, side in zip(documents, sides):
        provenance = d["provenance"]
        tree = provenance.get("benchmark_tree")
        if tree is None:
            continue
        separate = tree != provenance.get("subject_tree")
        found.append((side, tree, separate))
        recorded = d.get("benchmark")
        if recorded is not None and not separate and _c(recorded.get("source")) != _c(d["source"]):
            malformed.append(str(names[side]))
    failed = []
    if malformed:
        failed.append(
            _failed(
                "one-benchmark-tree",
                "malformed record: the benchmark is in the subject's tree but names another "
                f"source (sides {sorted(set(malformed))})",
            )
        )
    if any(separate for _, _, separate in found):
        trees = {tree for _, tree, _ in found}
        if len(trees) != 1 or not all(separate for _, _, separate in found):
            failed.append(
                _failed(
                    "one-benchmark-tree",
                    f"a benchmark recorded apart from the subject must be one file on both sides "
                    f"and in every round: {len(trees)} benchmark trees "
                    f"({', '.join(sorted(t[:12] for t in trees))})",
                )
            )
    return failed


def _workload(by_side, axis=()) -> dict:
    """The unit's workload variant, as the comparison document names it: what both sides share,
    so the parameters on the profile's axis (the ones that tell the sides apart) are left out."""
    workload = declared_workload(next(d for docs in by_side.values() for d in docs))
    varied = {path.removeprefix(PARAMETERS) for path in axis if path.startswith(PARAMETERS)}
    parameters = {k: v for k, v in (workload.get("parameters") or {}).items() if k not in varied}
    return {"name": workload["name"], **({"parameters": parameters} if parameters else {})}


def _unit_order(workload: dict, quantity: str) -> tuple:
    """The order units are listed in: by workload name, then by the values of its parameters, the first
    declared changing slowest (the order of the workload's parameters, see `declared_workload`: sorted by
    name for a result that recorded none), then by quantity, with numbers inside names and values in
    natural order (`axis_order`), so that `n=50` comes before `n=100` and `bench_2` before `bench_10`, as
    people read them."""
    parameters = list((workload.get("parameters") or {}).items())
    return (axis_order(workload["name"]), tuple((name, axis_order(value)) for name, value in parameters), quantity)


_ABSENT = object()


def _diff(pointer: str, found: list) -> list[str]:
    """The deepest pointers at which `found` are not all the same."""
    if all(isinstance(v, dict) for v in found):
        keys = sorted(set().union(*found))
        return [p for key in keys for p in _diff(f"{pointer}/{escape(key)}", [v.get(key, _ABSENT) for v in found])]
    distinct = {"<absent>" if v is _ABSENT else _c(v) for v in found}
    return [pointer] if len(distinct) > 1 else []


def _differing(facts: list[dict]) -> list[str]:
    """Pointers whose value is not the same in every one of `facts` (pointer -> value)."""
    return sorted(p for key in set().union(*facts) for p in _diff(key, [f.get(key, _ABSENT) for f in facts]))


def _log_declarations(documents, sides, base, contender) -> None:
    """`sides` takes each side's declarations (how built, activation, shell, provider) from its first result in
    sort order and never looks at the others: say which result that was, and warn when the others disagree
    (the fields' names: never their values, which are the user's text and the inherited environment)."""
    for role, side in zip(ROLES, (base, contender)):
        ours = [d for d, x in zip(documents, sides) if x == side]
        first = _declared(ours[0])
        logger.debug(
            "the %s side's declarations come from %s %s", role, ours[0]["producer"]["name"], ours[0]["ingest_key"]
        )
        differing = sorted(
            {k for d in ours[1:] for k in set(first) | set(_declared(d)) if first.get(k) != _declared(d).get(k)}
            - {"observed_env"}
        )
        if differing:
            logger.warning(
                "the %s side's results disagree about %s: the comparison shows the first result's",
                role,
                ", ".join(differing),
            )


def _declared(document) -> dict:
    """What a side says about how it was built and entered, beside what the
    runner saw: the declarations are recorded as given and never judged."""
    info = document["provenance"].get("info", {})
    side = {k: info[k] for k in ("how_built", "activation", "shell", "target_provider") if k in info}
    if isinstance(side.get("how_built"), dict):  # facts, shown as the JSON text they are
        side["how_built"] = json.dumps(side["how_built"], sort_keys=True, separators=(",", ":"))
    system = document["coordinates"]["environment"].get("system") or {}
    if env := (system.get("process") or {}).get("environment"):
        side["observed_env"] = env
    return side


def _caveats(by_side, base, contender) -> list[str]:
    """The warnings a side's results carry (quality.warnings), by side, for the reader."""
    found = set()
    for role, side in zip(ROLES, (base, contender)):
        for d in by_side[side]:
            for w in d.get("quality", {}).get("warnings", []):
                found.add(f"{role}: {w.get('code', w) if isinstance(w, dict) else w}")
            # A side that is not clean is named whether or not its producer warned (UC-03 §10).
            for flag, code in DIRTY_WARNINGS:
                if d["provenance"].get(flag) == "dirty":
                    found.add(f"{role}: {code}")
    return sorted(found)


def _timing_caveats(workload: dict, baseline: list, contender: list) -> list[str]:
    """Warn about variation across all successful attempts, even if both sides saw the same set."""
    if not baseline or not contender:
        return []
    sides = (baseline, contender)
    frequencies = [_frequency(docs[0]) for docs in sides]  # the guard established one per side

    def describe(values):
        parts = []
        for role, seen, frequency in zip(ROLES, values, frequencies):
            text = ", ".join(sorted(seen))
            if frequencies[0] != frequencies[1] and text != frequency:
                text += f" ({frequency})"
            parts.append(f"{role} {text}")
        return ", ".join(parts)

    def meter(doc):
        if _frequency(doc) == "none":
            return "none"
        name = doc["coordinates"]["protocol"].get("meter")
        return _c(name) if isinstance(name, str) and name.strip() else "unreported"

    def resource(doc):
        selection = doc["coordinates"].get("resource_selection")
        return _c(selection) if selection else "unreported"

    label = workload_label(workload)
    meters = [{meter(d) for d in docs} for docs in sides]
    resources = [{resource(d) for d in docs} for docs in sides]
    warnings = []
    if len((meters[0] | meters[1]) - {"unreported"}) > 1:
        warnings.append(f"Different meters for {label} ({describe(meters)})")
    if len(resources[0] | resources[1]) > 1:
        warnings.append(f"Different resource selections for {label} ({describe(resources)})")
    return warnings


def _differences(projection: Projection, a_docs, b_docs) -> list[str]:
    """What the projection does not match that differs between the sides: its
    ignored facts, and the parts of its axis after the first, which name what
    the sides differ in (schema §4.3)."""

    def facts(docs):
        found = []
        for d in docs:
            projected = projection.apply(d, store_project(d))
            found.append({**projected.ignored, **dict(list(zip(projection.axis, projected.axis))[1:])})
        return found

    def at(fact, pointer):
        for key, value in fact.items():
            if pointer == key or pointer.startswith(key + "/"):
                return get(value, pointer[len(key) :]) if pointer != key else value
        return None

    def seen(found, pointer):
        return {_c(at(fact, pointer)) for fact in found}

    a, b = facts(a_docs), facts(b_docs)
    return [p for p in _differing(a + b) if seen(a, p) != seen(b, p)]
