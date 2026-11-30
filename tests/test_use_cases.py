"""Execute UC-01..UC-04 Markdown documentation via tools/execute_markdown.py."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("markdown_it")

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "execute_markdown.py"
UC_DIR = ROOT / "docs" / "use-cases"
if not (TOOL.is_file() and UC_DIR.is_dir()):
    pytest.skip("executable UC docs live in the repository checkout", allow_module_level=True)

_spec = importlib.util.spec_from_file_location("execute_markdown", TOOL)
runner = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(runner)

USE_CASE_DOCS = [
    "UC-01-short-slug.md",
    "UC-02-variants.md",
    "UC-03-compare.md",
    "UC-04-cross-env.md",
]


@pytest.mark.parametrize("doc_name", USE_CASE_DOCS)
def test_use_case_doc_executes_cleanly(doc_name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if doc_name != "UC-03-compare.md":
        pytest.importorskip("pyperf")
    if doc_name == "UC-02-variants.md":
        pytest.importorskip("asv_runner")

    scripts = Path(sys.executable).parent
    if not (scripts / "bx").exists():
        pytest.skip("bx is not installed next to this Python")

    monkeypatch.setenv("PATH", f"{scripts}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(ROOT)

    source = UC_DIR / doc_name
    output = tmp_path / "rendered" / doc_name
    logs = tmp_path / "logs" / source.stem

    blocks = runner.run(source, output, logs, workdir=ROOT)
    assert blocks > 0

    rendered = output.read_text(encoding="utf-8")
    assert "```python hidden" not in rendered
    assert "exit=" not in rendered
