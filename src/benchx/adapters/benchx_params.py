"""Parametrized benchmarks as asv defines them (harness-adapter.md §4.3, §6.7).

Standalone: the standard library only, so the adapters copy this file beside the
scripts that run in the benchmark's interpreter, which load it by its path under the
module name `benchx_params`. It is named for benchx because those scripts' directory is
on `sys.path`, where a benchmark's own `import params` must not find it.

A benchmark declares `params` (one list of values per parameter, or a single flat list)
and `param_names`. One combination of values is one case, in `itertools.product` order,
and a value is recorded as the string `stable_repr` gives, as asv does.

The timing workers also use this file to select a meter and build `timed_loop`.
Only a worker that selects a built-in meter needs its optional library.
"""

import functools
import gc
import hashlib
import inspect
import itertools
import re
import textwrap
import time
import weakref
from collections import Counter
from types import SimpleNamespace

_MISSING = object()


def stable_repr(obj) -> str:
    """repr() without a default `at 0x…` address, so the string is stable across runs."""
    text = repr(obj)
    match = re.match(r"^(<.*) at (0x[\da-fA-F]*)(>)$", text)
    if match:
        default = re.match(r"^(<.*) at (0x[\da-fA-F]*)(>)$", object.__repr__(obj))
        if default and default[2] == match[2]:
            text = match[1] + match[3]
    return text


def meter_declaration(sources):
    """Return (fixed choice, selector) from the first declaring level, including an explicit meter = None."""
    for source in sources:
        fixed = getattr(source, "meter", _MISSING)
        selector = getattr(source, "meter_for", _MISSING)
        if selector is not _MISSING:
            if fixed is not _MISSING:
                raise ValueError("declare only one of meter and meter_for at the same level")
            if not callable(selector):
                raise TypeError("meter_for must be callable")
            return None, selector
        if fixed is not _MISSING:
            return fixed, None
    return None, None


def meter_choice(sources, args):
    """ASV and pyperf selectors receive the live parameters in declaration order."""
    fixed, selector = meter_declaration(sources)
    return fixed if selector is None else selector(*args)


def _custom_meter(obj):
    name = getattr(obj, "name", None)
    if isinstance(obj, type) or not isinstance(name, str) or not name.strip():
        raise TypeError("a meter must be an instance with a nonempty string name and a sync(value) method")
    if name.startswith("bx:"):
        raise ValueError(f"meter name {name!r} is reserved for benchx")
    # pyperf strips these spaces and rejects newlines. Never record a different name.
    if name != name.strip() or "\n" in name or "\r" in name:
        raise ValueError("a meter name cannot contain newlines or leading or trailing whitespace")
    sync = getattr(obj, "sync", None)
    if not callable(sync):
        raise TypeError(f"meter {name!r} needs a callable sync(value)")
    try:
        signature = inspect.signature(sync)
    except (TypeError, ValueError):  # some extension methods have no signature
        pass
    else:
        try:
            signature.bind(None)
        except TypeError as exc:
            raise TypeError(f"meter {name!r} must accept sync(value): {exc}") from exc
    return obj


class _MeterRegistry:
    """Custom meters for just this case in this worker."""

    def __init__(self):
        self.meters = {}

    def register(self, obj):
        name = _custom_meter(obj).name
        if name in self.meters:
            raise ValueError(f"duplicate meter name {name!r}")
        self.meters[name] = obj


def resolve_meter(choice, module=None):
    """Resolve after setup, once per worker. The suite owns device placement."""
    if choice is None:
        return None
    if not isinstance(choice, str):
        return _custom_meter(choice)
    try:
        if choice == "bx:jax":
            import jax

            return SimpleNamespace(name=choice, sync=jax.block_until_ready)
        if choice == "bx:cupy":
            import cupy

            stream = cupy.cuda.get_current_stream()
            return SimpleNamespace(name=choice, sync=lambda value: stream.synchronize())
        if choice == "bx:torch-cuda":
            import torch

            return SimpleNamespace(name=choice, sync=lambda value: torch.cuda.synchronize())
    except ImportError as exc:
        raise ImportError(f"cannot load meter {choice!r}: {exc}") from exc

    if not choice.startswith("bx:"):
        register = getattr(module, "benchx_register_meters", _MISSING)
        if register is not _MISSING:
            if not callable(register):
                raise TypeError("benchx_register_meters must be callable")
            registry = _MeterRegistry()
            register(registry)
            if choice in registry.meters:
                return registry.meters[choice]
    raise ValueError(f"unknown meter {choice!r}")


def timing_metadata(meter, timer=time.perf_counter):
    """Worker evidence for pyperf. Its own `timer` describes the host clock pyperf uses."""
    clock = "perf_counter"
    if timer is not time.perf_counter:
        named = timer if getattr(timer, "__qualname__", None) else type(timer)
        clock = f"{named.__module__}.{named.__qualname__}"
    if meter is None:
        return {"benchx_timer": clock, "benchx_synchronization": "none"}
    return {"benchx_timer": clock, "benchx_synchronization": "per-call", "benchx_meter": meter.name}


def timed_loop(func, args=(), timer=time.perf_counter, keep_gc=False, kwargs=None, *, meter=None):
    """pyperf's `time_func(loops)` for `func(*args, **kwargs)`: one clock reading before and one after a
    batch of calls, as pyperf's `bench_func` does, with the collector off while they run unless `keep_gc`.
    What the last call returned is `run.last`, set once the clock has stopped: the loop stores nothing
    at the other calls, so a very fast function reads no slower for it. The arguments are bound once with
    `functools.partial`; a call without any is a plain call, which a `partial` would make slower.
    Choose the loop here so calls without a meter pay nothing per iteration for synchronization."""
    if args or kwargs:
        func = functools.partial(func, *args, **(kwargs or {}))
    if meter is not None:
        return _synchronized_loop(func, timer, keep_gc, meter.sync)

    def run(loops):
        local_func, local_timer = func, timer  # fast locals, as in pyperf's loop
        enabled = gc.isenabled()
        if not keep_gc:
            gc.disable()
        try:
            if loops != 1:
                calls = range(loops - 1)  # made before the clock starts
                start = local_timer()
                for _ in calls:
                    local_func()
                value = local_func()
            else:
                start = local_timer()
                value = local_func()
            elapsed = local_timer() - start
            run.last = value
            return elapsed
        finally:
            if enabled:
                gc.enable()

    run.last = None  # until a batch has run
    return run


def _synchronized_loop(func, timer, keep_gc, sync):
    """Wait for each result before the next call, including the last before stopping the clock."""

    def run(loops):
        local_func, local_timer, wait = func, timer, sync
        enabled = gc.isenabled()
        if not keep_gc:
            gc.disable()
        try:
            if loops == 1:
                start = local_timer()
            else:
                calls = range(loops - 1)
                start = local_timer()
                for _ in calls:
                    wait(local_func())  # release each intermediate result as soon as the wait finishes
            value = local_func()
            wait(value)
            elapsed = local_timer() - start
            callback.last = value
            return elapsed
        finally:
            if enabled:
                gc.enable()

    # Pedantic setup can create a fresh callback per call. A reference to run
    # inside its closure would retain every bound array and result until cyclic GC.
    callback = weakref.proxy(run)
    run.last = None
    return run


def source_version(func, decorators=True):
    """The version of a benchmark function, as asv has it: an explicit `version` attribute (any value,
    kept as a string), else a SHA-256 of its source text, which is what asv_runner hashes for a plain
    function: the lines stripped of trailing whitespace, dedented. Comments and docstrings count. What the
    function calls, its `params` and the library under test do not, nor, without `decorators`, the lines
    before `def` (pytest's marks, such as a `parametrize` list). None when the source cannot be read
    (a built-in, code made by `exec`) and no version is declared."""
    declared = getattr(func, "version", None)
    if declared is not None:
        return str(declared)
    try:
        lines, _ = inspect.getsourcelines(func)
    except (OSError, TypeError):
        return None
    if not decorators:
        defined = itertools.dropwhile(lambda line: not line.lstrip().startswith(("def ", "async def ")), lines)
        lines = list(defined) or lines  # a lambda has no `def`
    source = textwrap.dedent("\n".join(line.rstrip() for line in lines)).rstrip()
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def normalize(params, param_names):
    """(values per parameter, parameter names, value strings per parameter).

    The value strings are what is recorded and matched; the same string twice in one
    parameter is suffixed ` (0)`, ` (1)`, so every combination has its own name.
    """
    params = list(params)
    if params and not isinstance(params[0], (tuple, list)):
        params = [params]
    else:
        params = [list(entry) for entry in params]
    param_names = [str(n) for n in param_names][: len(params)]
    param_names += [f"param{k + 1}" for k in range(len(param_names), len(params))]
    ids = []
    for entry in params:
        entry = [stable_repr(item) for item in entry]
        dupes = {n: 0 for n, count in Counter(entry).items() if count > 1}
        for j, n in enumerate(entry):
            if n in dupes:
                entry[j] = f"{n} ({dupes[n]})"
                dupes[n] += 1
        ids.append(entry)
    return params, param_names, ids


def combination(values, index):
    """The `index`-th combination of `values` (one list per parameter), as a tuple."""
    return next(itertools.islice(itertools.product(*values), index, index + 1))


def _search_text(name, combo) -> str:
    """The text a case filter is searched in for one combination: `name(p0, p1)`."""
    return f"{name}({', '.join(combo)})"


def search_name(name, ids, index) -> str:
    """The text a case filter is searched in: `name(p0, p1)` for the `index`-th combination of a
    parametrized benchmark (`ids` are its value strings, one list per parameter), else the name.
    Selecting a case by this text, exactly, is how a caller picks that one case (see `expand`)."""
    return name if index is None else _search_text(name, combination(ids, index))


def expand(name, ids, case_filter):
    """The cases of one benchmark that `case_filter` (a regex, or None for all) selects, as
    (case id, combination index) pairs; the index is None for a benchmark without parameters.

    As in `asv run --bench`, the filter is searched in `name(p0, p1)` once per combination
    of a parametrized benchmark (`ids` are its value strings, one list per parameter), so
    the name alone, with nothing after it, selects every combination, and `name$` none.
    The case id of a combination is `name-INDEX`.
    """
    if not ids:
        return [(name, None)] if not case_filter or re.search(case_filter, name) else []
    return [
        (f"{name}-{i}", i)
        for i, combo in enumerate(itertools.product(*ids))
        if not case_filter or re.search(case_filter, _search_text(name, combo))
    ]


def matches_name_only(name, ids, case_filter) -> bool:
    """Whether a filter that selected none of a benchmark's cases is about this benchmark, though
    not about any of its combinations: it matches the name alone (`name$` is a likely slip), or the
    part of it before its first `\\(` does, so what it gives after the name, the arguments, is
    what fails (in the wrong order, or a value the benchmark does not have)."""
    if not (ids and case_filter):
        return False
    named = case_filter.split(r"\(")[0]
    if not named.strip("^"):  # it starts with its arguments: no name to go by
        return False
    try:
        return bool(re.search(named, name))
    except re.error:
        return False


def installed(project) -> dict:
    """The project as the benchmark's interpreter would import it, for `bx compare` to tell
    whether two sides measured one build (#185): `name`, and `version` and `path` when found.
    The path is the imported module's file, else the one an import would load (a suite may
    import the project only inside its benchmarks), found without importing it. `project` is a
    distribution name, so `-` and `.` become `_` for the module name, as packaging normalizes them."""
    import importlib.metadata
    import importlib.util
    import sys

    found = {"name": project}
    try:
        found["version"] = importlib.metadata.version(project)
    except importlib.metadata.PackageNotFoundError:
        pass
    name = re.sub(r"[-.]+", "_", project)
    module = sys.modules.get(project) or sys.modules.get(name)
    if module is not None:
        found["path"] = getattr(module, "__file__", None)
        for attr in ("__version__", "__git_version__"):
            if isinstance(getattr(module, attr, None), str):
                found[attr.strip("_")] = getattr(module, attr)
    else:
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            spec = None
        if spec is not None and spec.origin:
            found["path"] = spec.origin
    return found
