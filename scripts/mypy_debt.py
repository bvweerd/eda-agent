# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Shrink the mypy debt list in pyproject.toml.

The ``ignore_errors`` override in ``[tool.mypy]`` lists the modules that
had type errors when mypy was adopted. This runs mypy as if that list
were empty and reports, per listed module, whether it still has errors.

    python scripts/mypy_debt.py          # report
    python scripts/mypy_debt.py --fix    # drop the modules that are clean

A module that is not listed and has errors is reported too, but mypy's
own run (pre-commit, CI) already fails on it.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"


def debt_list(config: dict) -> list[str]:
    for override in config["tool"]["mypy"].get("overrides", []):
        if override.get("ignore_errors"):
            return list(override["module"])
    return []


def module_of(path: str) -> str:
    rel = Path(path).with_suffix("")
    parts = rel.parts[rel.parts.index("eda_agent") :]
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def failing_modules() -> set[str]:
    """Modules with errors when nothing is ignored."""
    text = PYPROJECT.read_text(encoding="utf-8")
    # Drop the ignore_errors override block; keep every other setting.
    unlisted = re.sub(
        r"\[\[tool\.mypy\.overrides\]\][^\[]*?module = \[[^\]]*\]\s*"
        r"ignore_errors = true\n",
        "",
        text,
        flags=re.DOTALL,
    )
    with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False, encoding="utf-8") as tmp:
        tmp.write(unlisted)
    try:
        out = subprocess.run(
            [sys.executable, "-m", "mypy", "--config-file", tmp.name, "--no-error-summary"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        ).stdout
    finally:
        Path(tmp.name).unlink()
    return {
        module_of(line.split(":", 1)[0])
        for line in out.splitlines()
        if ": error:" in line and line.startswith("src/")
    }


def main() -> int:
    listed = debt_list(tomllib.loads(PYPROJECT.read_text(encoding="utf-8")))
    failing = failing_modules()
    clean = [m for m in listed if m not in failing]
    new = sorted(failing - set(listed))
    print(f"{len(listed)} listed, {len(listed) - len(clean)} still failing, {len(clean)} clean")
    for m in clean:
        print(f"  clean, can come off the list: {m}")
    for m in new:
        print(f"  failing but not listed (fix it): {m}")
    if clean and "--fix" in sys.argv:
        text = PYPROJECT.read_text(encoding="utf-8")
        for m in clean:
            text = text.replace(f'    "{m}",\n', "", 1)
        PYPROJECT.write_text(text, encoding="utf-8")
        print(f"removed {len(clean)} from pyproject.toml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
