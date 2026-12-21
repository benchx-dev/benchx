"""Render `bx compare --tables` in asv's style, one table per side followed by the changes.

The comparison document supplies the verdicts and noise. For display, we apply the same
projection to the stored results and summarize each side independently. The value is the
median of the per-round medians and `±` gives their sample standard deviation.
"""

import collections
import json
import logging
import math
import statistics
from itertools import chain, pairwise

from . import identity
from .evidence import result_ref
from .projection import estimate, values
from .results import store_project
from .run_profile import ROLES, WORKLOAD, _c, _run_documents, _unit_order, _workload, profile_projection
from .snapshot import DIRTY_WARNINGS

logger = logging.getLogger(__name__)

CHANGED = {"regressed": "+", "improved": "-", "changed": "~"}  # as asv continuous marks them
MARKS = {**CHANGED, "no-change-detected": " ", "equivalent": " ", "indeterminate": "?"}
SHA = 8  # asv's width
# Time units in seconds, as in asv_runner.util._human_time_units.
TIME_UNITS = (
    ("ns", 1e-9),
    ("μs", 1e-6),
    ("ms", 1e-3),
    ("s", 1),
    ("m", 60),
    ("h", 3600),
    ("d", 86400),
    ("w", 604800),
    ("M", 2620800),
    ("q", 7862400),
    ("y", 31449600),
    ("C", 3144960000),
)


def _float(value: float, significant: int, truncate_small: int | None = None, zeros: bool = False) -> str:
    """Format significant digits like asv's `human_float`.

    `zeros` keeps trailing zeros and pads integers. For small values, `truncate_small`
    limits how many leading decimal places can precede the significant digits.
    """
    if value == 0:
        return "0"
    if not math.isfinite(value):
        return str(value)

    sign = ""
    if value < 0:
        sign = "-"
        value = -value
    magnitude = math.floor(math.log10(value)) + 1
    if truncate_small is not None:
        magnitude = max(magnitude, 1 - truncate_small)
    if magnitude <= -5 or magnitude >= 9:
        return f"{sign}{value:.{significant}e}"

    decimals = significant - magnitude
    if value == int(value) or decimals <= 0:
        text = f"{sign}{int(round(value, decimals))}"
        if zeros and len(text) < significant:
            text += "." + "0" * (significant - len(text))
        return text

    text = f"{sign}{value:.{decimals}f}"
    return text if zeros else text.rstrip("0").removesuffix(".")


def _time_unit(scale: float) -> tuple[str, float] | None:
    """Use the next larger unit as the upper bound. Show zero in seconds."""
    if scale == 0:
        return "s", 1
    for unit, (_, upper_bound) in pairwise(TIME_UNITS):
        if scale < upper_bound:
            return unit
    return None


def human(value, spread, unit) -> str:
    """Show the value to three digits and its optional spread to one, as in `4.71±0.08μs`."""
    if value is None or value != value:  # NaN
        return "n/a"

    is_time = unit == "s"
    if is_time:
        scale = spread if value == 0 and spread is not None else value
        time_unit = _time_unit(scale)
        if time_unit is None:
            return "~0"
        suffix, size = time_unit
        value = value / size
        if spread is not None:
            spread = spread / size
    else:
        suffix = "" if unit == "1" else f" {unit}"

    shown = _float(value, 3, zeros=is_time)
    if spread is not None:
        shown += f"±{_float(spread, 1, truncate_small=2)}"
    return shown + suffix


def _projection(doc):
    """The projection that made `doc`, from the parameters its selector recorded."""
    params = doc["selector"]["params"]
    return profile_projection(params["profile"], params.get("label"), params.get("parameter"))


def _side(docs) -> dict:
    """Summarize one side of a unit, falling back to its first failure status alphabetically."""
    medians = []
    for doc in docs:
        if doc["measurement"]["status"] != "success":
            continue
        median = estimate(identity.MEDIAN, values(doc))
        if median is not None:
            medians.append(median)

    if not medians:
        statuses = (doc["measurement"]["status"] for doc in docs)
        failure = min((status for status in statuses if status != "success"), default="n/a")
        return {"value": None, "spread": None, "status": failure}
    return {
        "value": statistics.median(medians),
        "spread": statistics.stdev(medians) if len(medians) > 1 else None,
        "status": "ok",
    }


def _side_info(by_role, names, profile) -> dict:
    """Build the headings for the side tables and the shorter tags for the change table."""
    info = {}
    for role, docs in by_role.items():
        info[role] = {
            "project": store_project(docs[0]) if docs else "",
            "commit": docs[0]["revision"]["key"][:SHA] if docs else "?",
            "rounds": len({d.get("procedure", {}).get("round") for d in docs}),
            "dirty": any(d["provenance"].get(flag) == "dirty" for d in docs for flag, _ in DIRTY_WARNINGS),
        }

    varying = names["varying"].rsplit(".", 1)[-1]
    revisions = profile == "revisions"
    show_tree = revisions and len({(side["commit"], side["dirty"]) for side in info.values()}) == 1
    for role, side in info.items():
        if revisions:
            # Two dirty trees can share the same commit. Include their tree IDs to distinguish them.
            if show_tree:
                side["commit"] += f" tree {str(names[role])[:SHA]}"
            side["tag"] = side["commit"] + (" (dirty)" if side["dirty"] else "")
            side["heading"] = f"{side['project']} commit {side['commit']}"
        else:
            side["tag"] = str(names[role])
            side["heading"] = f"{side['project']} {varying}={names[role]}"
    return info


def _result_keys(refs) -> frozenset[tuple[str, str]]:
    """Identify a unit by its attempts. The comparison's workload omits the dataset."""
    return frozenset((ref["producer"], ref["ingest_key"]) for ref in refs)


def _dataset_value(value) -> str:
    """Keep simple values bare. Quote field separators and escape pipes and line breaks."""
    if isinstance(value, str) and value.isprintable() and not any(char in value for char in ',"|[]'):
        return value
    return json.dumps(value, sort_keys=True, separators=(",", ":")).replace("|", r"\u007c")


def _dataset_labels(datasets) -> dict:
    """Add details only to names that still collide, leaving the full checksum for last."""
    labels = {key: _dataset_value(data["name"]) for key, data in datasets.items() if data}
    for field in ("version", "parameters", "sha256"):
        counts = collections.Counter(labels.values())
        for key, label in labels.items():
            if counts[label] > 1 and field in datasets[key]:
                labels[key] = f"{label}, {field}={_dataset_value(datasets[key][field])}"
    return labels


def _distinguish_datasets(units) -> None:
    """Split a benchmark into dataset blocks if the same parameters occur on different datasets."""
    benchmarks = collections.defaultdict(list)
    for unit in units:
        benchmarks[unit["workload"]["name"], unit["quantity"]["name"]].append(unit)

    for group in benchmarks.values():
        datasets = {_c(unit["dataset"]): unit["dataset"] for unit in group}
        if len(datasets) == 1 or len({_c(unit["workload"]) for unit in group}) == len(group):
            continue
        labels = _dataset_labels(datasets)
        for unit in group:
            if unit["dataset"] is not None:
                key = _c(unit["dataset"])
                unit["dataset_key"] = key
                unit["dataset_label"] = f" [dataset={labels[key]}]"


def summarize(doc, documents) -> tuple[list[dict], dict]:
    """Group all attempts by workload and quantity, including units omitted from the comparison."""
    projection = _projection(doc)
    params = doc["selector"]["params"]
    names = doc["sides"]
    role_by_name = {_c(names[role]): role for role in ROLES}
    by_role = {role: [] for role in ROLES}
    grouped = {}
    skipped = 0
    for result in _run_documents(documents, params["run_key"]):
        projected = projection.apply(result, store_project(result))
        role = role_by_name.get(_c(projected.axis[0]))
        if role is None:
            skipped += 1
            continue
        by_role[role].append(result)

        # Match the run profile's grouping, which leaves the varying parameter out of the identity.
        variant = {ptr: v for ptr, v in projected.identity.items() if ptr == WORKLOAD or ptr.startswith(WORKLOAD + "/")}
        quantity = result["measurement"]["quantity"]
        key = _c(variant), quantity["name"]
        if key not in grouped:
            grouped[key] = {
                "quantity": quantity,
                "dataset": result["coordinates"]["workload"].get("dataset"),
                "docs": {side: [] for side in ROLES},
            }
        grouped[key]["docs"][role].append(result)

    if skipped:
        logger.debug("--tables skipped %d document(s) that fit neither side", skipped)
    if len(grouped) != len(doc["units"]):
        logger.debug(
            "the side tables hold %d unit(s), the comparison %d: units dropped for sides-agree, "
            "equal-attempts or a missing side still appear in the side tables",
            len(grouped),
            len(doc["units"]),
        )

    units = [
        {
            "workload": _workload(group["docs"], projection.axis),
            "quantity": group["quantity"],
            "dataset": group["dataset"],
            "results": [result_ref(d) for docs in group["docs"].values() for d in docs],
            **{role: _side(docs) for role, docs in group["docs"].items()},
        }
        for group in grouped.values()
    ]
    units.sort(key=lambda unit: _unit_order(unit["workload"], unit["quantity"]["name"]))
    _distinguish_datasets(units)
    return units, _side_info(by_role, names, params["profile"])


def _grid(headers, rows) -> list[str]:
    """Center each cell with a space on either side, retaining trailing spaces as asv does."""
    cells = [[str(cell) for cell in row] for row in (headers, *rows)]
    widths = [max(len(row[j]) for row in cells) + 2 for j in range(len(headers))]
    lines = [" ".join(cell.center(width) for cell, width in zip(row, widths)) for row in cells]

    def rule(char):
        return " ".join(char * width for width in widths)

    border = rule("=")
    return [border, lines[0], rule("-"), *lines[1:], border]


def _cell(unit, role) -> str:
    """A side's value, or why it has none."""
    side = unit[role]
    if side["value"] is None:
        return side["status"]
    return human(side["value"], side["spread"], unit["quantity"].get("unit"))


def side_tables(units, role, info) -> str:
    """Show one side with a block per benchmark and a row per parameter combination."""
    side = info[role]
    dirty = " [dirty tree]" if side["dirty"] else ""
    lines = [f"For {side['heading']}{dirty} ({side['rounds']} rounds):"]
    benchmarks = collections.defaultdict(list)
    for unit in units:
        benchmarks[unit["workload"]["name"], unit["quantity"]["name"], unit.get("dataset_key")].append(unit)

    for (name, quantity, _), group in benchmarks.items():
        title = name if quantity == "wall-time" else f"{name} ({quantity})"
        title += group[0].get("dataset_label", "")
        parameters = [unit["workload"].get("parameters") or {} for unit in group]
        names = list(dict.fromkeys(key for params in parameters for key in params))
        if not names:
            lines.append(f"{title}  {_cell(group[0], role)}")
            continue

        statuses = (unit[role]["status"] for unit in group)
        status = next((s for s in statuses if s != "ok"), "ok")
        lines.append(f"{title}  {status}")
        rows = []
        for unit, params in zip(group, parameters):
            row = [params.get(key, "") for key in names]
            rows.append([*row, _cell(unit, role)])
        lines.extend("  " + line for line in _grid([*names, ""], rows))
    return "\n".join(lines)


def _label(workload) -> str:
    """asv's `name(p1, p2)`."""
    parameters = workload.get("parameters")
    if not parameters:
        return workload["name"]
    arguments = ", ".join(map(str, parameters.values()))
    return f"{workload['name']}({arguments})"


def _pipe(headers, rows, right=()) -> str:
    """Format a GitHub-style table with at least two extra spaces per header."""
    widths = []
    for column, header in enumerate(headers):
        lengths = (len(row[column]) for row in rows)
        widths.append(max(len(header) + 2, *lengths))

    def line(cells):
        aligned = []
        for column, cell in enumerate(cells):
            width = widths[column]
            aligned.append(cell.rjust(width) if column in right else cell.ljust(width))
        return "| " + " | ".join(aligned) + " |"

    separator = "|" + "|".join("-" * (width + 2) for width in widths) + "|"
    return "\n".join([line(headers), separator, *map(line, rows)])


def _verdict(unit) -> str:
    """Use the summary's wording and include the reason when available."""
    reason = unit.get("reason")
    verdict = "not comparable" if reason == "benchmark-changed" else unit["verdict"].replace("-", " ")
    return f"{verdict} ({reason})" if reason else verdict


def change_table(doc, units, info, *, all_rows=False) -> str:
    """Show changed and non-comparable rows by default, or every verdict with `all_rows`."""
    by_results = {_result_keys(unit["results"]): unit for unit in units}
    rows = []
    hidden = collections.Counter()
    for comparison in doc["units"]:
        if comparison.get("reason") == "benchmark-changed":
            mark = "x"
        else:
            verdict = comparison["verdict"]
            mark = MARKS[verdict]
            if not all_rows and verdict not in CHANGED:
                hidden[verdict] += 1
                continue

        # A failed or edited benchmark can have all its attempts in excluded and no series.
        excluded = (item["result"] for item in comparison["excluded"])
        unit = by_results[_result_keys(chain(comparison["used"], excluded))]
        before = unit["baseline"]["value"]
        after = unit["contender"]["value"]
        ratio = f"{after / before:.2f}" if before and after is not None else "n/a"
        details = comparison["details"]
        noise = f"{details['noise']:.2%}" if "noise" in details else "n/a"
        cells = [_cell(unit, role) for role in ROLES]
        label = _label(unit["workload"]) + unit.get("dataset_label", "")
        rows.append([mark, *cells, ratio, noise, _verdict(comparison), label])

    logger.info(
        "--tables: %d row(s) shown; hidden by verdict: %s",
        len(rows),
        ", ".join(f"{verdict} {n}" for verdict, n in sorted(hidden.items())) or "none",
    )
    if not rows:
        return "No benchmark changed (the verdict is benchx's; --all lists every row)."
    headers = [
        "Change",
        f"Before [{info['baseline']['tag']}]",
        f"After [{info['contender']['tag']}]",
        "Ratio",
        "Noise",
        "Verdict",
        "Benchmark (Parameter)",
    ]
    # Right-align Ratio and Noise only when the entire column is numeric.
    right = {j for j in (3, 4) if all(row[j] != "n/a" for row in rows)}
    return _pipe(headers, rows, right=right)


def render(doc, documents, *, all_rows=False) -> str:
    """The tables of a comparison, or nothing when the document has no units (its invariants failed)."""
    if not doc.get("units") or "contender" not in doc.get("sides", {}):
        return ""
    units, info = summarize(doc, documents)
    blocks = [side_tables(units, role, info) for role in ROLES]
    blocks.append(change_table(doc, units, info, all_rows=all_rows))
    return "\n" + "\n\n".join(blocks)
