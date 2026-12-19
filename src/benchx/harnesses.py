"""The order-side half of each harness: what the workbench needs to write a work order for it.

`benchx.adapters` is the runner's half (harness-adapter.md §1): it drives a
harness and translates its output, and the runner calls nothing else. Writing
the order is the workbench's job (bx bench, bx compare), so what differs by
harness there lives here instead, keyed by the same adapter name.

Each harness has
    name                    the adapter token, as written in `suites[].adapter`
    FLAGS                   the precision flags it takes, by keyword
    flags_to_precision(**flags) -> the flags spelled as a partial work-order
                            `precision`; a flag it does not take is refused
    precision(flags, file) -> the complete precision: flags over the config
                            file's precision over its defaults
    describe_precision(precision, config_path) -> that precision in a few words
    suite_entry(suite, filter) -> one `suites[]` entry
    variant_filter(cases, runnable) -> the filter selecting one side's collected
                            cases, for adapters with structured workload parameters
    BARE_PATH_KIND          what a bare path names for this harness: a `build`
                            directory or a `working_tree`
    ARGUMENTS               the regex of what may follow a case name: one combination of
                            a parametrized benchmark (`(…)`, or `[…]` in pytest's node
                            ids) or, in pytest's, a class's test (`::…`), a bare name then
                            selecting all of them; empty when names take none (see
                            `exact_filter`)
"""

import re

from . import adapters, config, core
from .adapters import benchx_params
from .errors import SessionError

PARENTHESIZED = r"(\(.*\))?"  # `name(p0, p1)`, as pyperf and asv name a parametrized benchmark's cases


def exact_filter(names, arguments: str = "") -> str | None:
    """Exact case names as one regex; None leaves the adapter's default case set.

    `arguments` is the regex of what may follow a name (`Harness.ARGUMENTS`): the filter is
    searched in `name(p0, p1)` for a parametrized benchmark, so the name alone then selects
    every combination and `name(10, 'a')` one, as `asv run --bench` does. The name stays
    exact: `time_sum` does not select `time_sum_fast`.
    """
    if not names:
        return None
    return "^(" + "|".join(re.escape(n) for n in names) + ")" + arguments + "$"


def excluding(case_filter, exclude) -> str | None:
    """`case_filter` (None: every case) without the cases `exclude` is found in, as one regex,
    so the adapters need not know about `exclude`. Searched as `re.search` does: `--filter sum
    --exclude parquet` becomes `^(?!.*(?:parquet)).*(?:sum)`."""
    if not exclude:
        return case_filter
    not_excluded = f"^(?!.*(?:{exclude}))"  # fails the match wherever `exclude` is found
    selected = f".*(?:{case_filter})" if case_filter else ""  # `.*`: still found anywhere, after the `^`
    return not_excluded + selected


class Harness:
    name: str
    FAMILY: str  # harnesses of one family take the same precision, so one `adapter` block of the config serves all
    FLAGS: tuple[str, ...] = ()
    BARE_PATH_KIND: str
    ARGUMENTS = ""
    DEFAULT_CASE_TIMEOUT_S: float = config.DEFAULTS["timeouts.case_s"]

    def suite_entry(self, suite: str, filter: str | None = None) -> dict:
        entry = {"adapter": self.name, "suite": suite}
        if filter:
            entry["filter"] = filter
        return entry

    def flags_to_precision(self, **flags) -> dict:
        given = {name: value for name, value in flags.items() if value is not None}
        if extra := sorted(set(given) - set(self.FLAGS)):
            spelled = ", ".join("--" + name.replace("_", "-") for name in extra)
            raise SessionError(f"{self.name} takes no {spelled}")
        return self._precision_from(**given)

    def _precision_from(self, **flags) -> dict:
        raise NotImplementedError

    def precision(self, flags: dict | None, file: dict | None = None) -> dict:
        """The complete precision; ConfigError if the result is not a valid one."""
        merged = config.merge(config.merge(self._defaults(), file or {}), flags or {})
        if errors := core.check_precision(merged):
            raise config.ConfigError("precision: " + "; ".join(str(error) for error in errors))
        return merged

    def _defaults(self) -> dict:
        return adapters.get(self.name).default_precision()

    def describe_precision(self, precision: dict, config_path=None) -> str:
        raise NotImplementedError


class GoogleBenchmark(Harness):
    """Repetitions of one level; adaptive calibration by minimum time, and a
    time-based warmup. Whatever the config file and the flags leave out takes
    Google Benchmark's default, and the order states it."""

    name = "google-benchmark"
    FAMILY = "google-benchmark"
    FLAGS = ("repetitions", "min_time")
    BARE_PATH_KIND = "build"  # the binary is built; BUILD_DIR[:SOURCE_DIR]
    DEFAULT_REPETITIONS = adapters.gbench.DEFAULT_REPETITIONS

    def _precision_from(self, repetitions=None, min_time=None) -> dict:
        precision = {}
        if repetitions is not None:
            precision["repetitions"] = repetitions
        if min_time is not None:
            precision["calibration"] = {"mode": "adaptive", "minimum_sample_seconds": min_time}
        return precision

    def describe_precision(self, precision, config_path=None):
        return f"{precision['repetitions']} repetitions"


class Pyperf(Harness):
    """Two repetition levels (processes, values), calibration by loops or minimum
    time, and a warmup count. `benchx.conf.json` and pyperf's defaults fill what the
    flags leave out."""

    name = "pyperf"
    FAMILY = "pyperf"  # asv, timed by pyperf, inherits it
    FLAGS = ("processes", "values", "min_time", "loops", "warmups")
    BARE_PATH_KIND = "working_tree"  # the module is run as found; the path is its own source
    ARGUMENTS = PARENTHESIZED  # a function with params is one case per combination
    DEFAULT_PROCESSES: int = adapters.pyperf.DEFAULTS["processes"]
    DEFAULT_VALUES: int = adapters.pyperf.DEFAULTS["values"]

    def variant_filter(self, cases: list[str], runnable: dict) -> str | None:
        """One side of a variants comparison. pyperf and ASV filter on name(p0, p1)."""
        names = []
        for case in cases:
            name, index = runnable["cases"][case]
            names.append(benchx_params.search_name(name, runnable["benchmarks"][name]["params"], index))
        return exact_filter(names, self.ARGUMENTS)

    def _precision_from(self, processes=None, values=None, min_time=None, loops=None, warmups=None) -> dict:
        if min_time is not None and loops is not None:
            raise SessionError("--min-time and --loops both set calibration; give one")
        precision = {}
        levels = [{"unit": unit, "n": n} for unit, n in (("process", processes), ("value", values)) if n is not None]
        if levels:
            precision["repetitions"] = {"mode": "fixed", "levels": levels}
        if min_time is not None:
            precision["calibration"] = {"mode": "adaptive", "minimum_sample_seconds": min_time}
        if loops is not None:
            precision["calibration"] = {"mode": "fixed", "n_iterations": loops}
        if warmups is not None:
            precision["warmup"] = {"mode": "count", "n_warmup": warmups} if warmups else {"mode": "none"}
        return precision

    def describe_precision(self, precision, config_path=None):
        reps = {level["unit"]: level["n"] for level in precision["repetitions"]["levels"]}
        return (
            f"{reps['process']} processes x {reps['value']} values (config: {config_path or 'none, pyperf defaults'})"
        )


class Asv(Pyperf):
    """asv's benchmark format, timed by pyperf: pyperf's flags and config file.
    Only the process level has a default; what the flags leave out, each
    benchmark's own `repeat`, `number`, `sample_time` and `warmup_time` decide."""

    name = "asv"
    BARE_PATH_KIND = "working_tree"  # the suite is run as found, against the installed project
    # An asv case is every round of its benchmark, each bounded by the benchmark's own timeout.
    DEFAULT_CASE_TIMEOUT_S: float = 1800

    def describe_precision(self, precision, config_path=None):
        reps = {level["unit"]: level["n"] for level in precision["repetitions"]["levels"]}
        return (
            f"{reps['process']} rounds x {reps.get('value', 'per-benchmark')} repeat (config: {config_path or 'none'})"
        )


class PytestBenchmark(Pyperf):
    """pytest-benchmark's test format, timed by pyperf: pyperf's flags, config file and defaults."""

    name = "pytest-benchmark"
    # A node id without its `[…]` selects every parametrization, and a class's every test, as pytest's does.
    ARGUMENTS = r"(::.*|\[.*\])?"
    # Every pyperf worker is a pytest session of its own, which imports the conftest.py and the project again.
    DEFAULT_CASE_TIMEOUT_S: float = 600

    def variant_filter(self, cases: list[str], runnable: dict) -> str | None:
        """Match complete collected node ids. A hidden id can look like a bare test name."""
        return exact_filter(cases)


GOOGLE_BENCHMARK = GoogleBenchmark()
PYPERF = Pyperf()
ASV = Asv()
PYTEST_BENCHMARK = PytestBenchmark()
HARNESSES = {h.name: h for h in (GOOGLE_BENCHMARK, PYPERF, ASV, PYTEST_BENCHMARK)}
# Every precision flag some harness takes, each once, in a stable order (for a CLI).
FLAG_NAMES = tuple(dict.fromkeys(name for h in HARNESSES.values() for name in h.FLAGS))


def same_family(a: str, b: str) -> bool:
    """Whether harnesses `a` and `b` take the same precision, as pyperf, asv and pytest-benchmark do
    (the last two are timed by pyperf). An unknown name is in no family."""
    first, second = HARNESSES.get(a), HARNESSES.get(b)
    return first is not None and second is not None and first.FAMILY == second.FAMILY


def get(name: str) -> Harness:
    """The harness registered under `name`; SessionError if there is none."""
    try:
        return HARNESSES[name]
    except KeyError:
        raise SessionError(f"no harness {name!r} ({', '.join(sorted(HARNESSES))})") from None
