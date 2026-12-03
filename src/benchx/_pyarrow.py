"""Lazy PyArrow availability checks and guarded imports.

Importing this module never imports `pyarrow`, so minimal installs without the
`benchx[parquet]` extra can check availability and run JSON-only paths cleanly.
"""

from __future__ import annotations

import importlib.util
import sys


def is_pyarrow_missing(exc: ModuleNotFoundError) -> bool:
    """Whether `exc` is specifically a missing `pyarrow` dependency."""
    return bool(exc.name and exc.name.split(".")[0] == "pyarrow")


def has_pyarrow() -> bool:
    """Whether `pyarrow` is importable, without importing it."""
    if "pyarrow" in sys.modules:
        return sys.modules["pyarrow"] is not None
    try:
        return importlib.util.find_spec("pyarrow") is not None
    except (ValueError, ModuleNotFoundError):
        return False


def require_pyarrow(feature: str = "Parquet support"):
    """Import and return `(pyarrow, pyarrow.parquet)`, or explain the `benchx[parquet]` extra."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ModuleNotFoundError as exc:
        if is_pyarrow_missing(exc):
            raise ModuleNotFoundError(
                f"{feature} requires pyarrow; install it with `pip install 'benchx[parquet]'`.",
                name="pyarrow",
            ) from exc
        raise
    return pa, pq
