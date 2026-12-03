#!/usr/bin/env python3
"""Write measurement-result JSON documents as the rows of one Parquet file.

Each document is read strictly and checked as `bx validate` checks it; the
rows are the message columns of benchx.parquet, whose Arrow schema is derived
from the shipped result schema, so this program cannot drift from it. See
docs/design/measurement-result-parquet.md. Run it from a checkout:

    pip install -e '.[parquet]'
    python tools/json_to_parquet.py results.parquet \
        src/benchx/schemas/measurement-result/0.1.0/examples/*.json
"""

import os
import sys
import tempfile
from pathlib import Path

from benchx import core, parquet
from benchx._pyarrow import require_pyarrow


def main(output, *paths):
    """Write the documents at `paths` to `output`; nothing is written if one is invalid."""
    _, pq = require_pyarrow("json_to_parquet")
    documents, failed = [], False
    for path in paths:
        inspection = core.inspect(Path(path), "measurement-result")
        for error in inspection.errors:
            print(f"{path}: {error}", file=sys.stderr)
        failed |= not inspection.valid
        documents.append(inspection.data)
    if failed:
        return 1
    out = Path(output)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=out.parent, prefix=f".{out.name}.", suffix=".tmp", delete=False
        ) as f:
            tmp = Path(f.name)
            pq.write_table(parquet.message_table(documents), f, compression="zstd")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, out)
    except BaseException:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(f"usage: {sys.argv[0]} OUTPUT.parquet DOCUMENT.json...")
    sys.exit(main(*sys.argv[1:]))
