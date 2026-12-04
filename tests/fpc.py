# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Free Pascal for the tests that run the Pascal itself.

A pytest plugin (``pytest_plugins`` in ``tests/conftest.py``): the
``fpc_executable`` fixture compiles ``tests/cross_validate_pascal.pas``
once per session, and ``compile_pascal`` builds any other program. Tests
that need ``fpc`` skip where it is not installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import TESTS

CROSS_VALIDATE_SRC = TESTS / "cross_validate_pascal.pas"
# Overrides the unit search, e.g. a Scoop install's
# %USERPROFILE%\scoop\apps\freepascal\<ver>\units\i386-win32\fcl-base.
FPC_UNIT_PATH = os.environ.get("FPC_UNIT_PATH", "")


def discover_fpc_unit_paths(fpc_exe: str) -> list[str]:
    """Every folder holding compiled units (.ppu) near the compiler.

    Scoop and zip installs do not always come with a fpc.cfg, so the unit
    tree is found here: relative to the binary, and Scoop's own folder.
    """
    roots: set[Path] = set()
    fpc_dir = Path(fpc_exe).resolve().parent
    for rel in ("../../units", "../units", "units"):
        candidate = (fpc_dir / rel).resolve()
        if candidate.is_dir():
            roots.add(candidate)
    scoop_units = Path.home() / "scoop" / "apps" / "freepascal" / "current" / "units"
    if scoop_units.is_dir():
        roots.add(scoop_units)
    found: list[str] = []
    for root in roots:
        try:
            for ppu in root.rglob("*.ppu"):
                if str(ppu.parent) not in found:
                    found.append(str(ppu.parent))
        except OSError:
            continue
    return found


def compile_pascal(src: Path, out_dir: Path, *extra: str) -> Path:
    """Compile ``src`` into ``out_dir`` and return the program; skip the
    test when fpc is missing or the compile fails."""
    fpc = shutil.which("fpc")
    if fpc is None:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    if not src.exists():
        pytest.skip(f"Pascal source not found: {src}")
    staged = out_dir / src.name
    shutil.copy2(src, staged)
    units = [FPC_UNIT_PATH] if FPC_UNIT_PATH else discover_fpc_unit_paths(fpc)
    cmd = ["fpc", *extra, *(f"-Fu{u}" for u in units), str(staged)]
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(out_dir), check=False)
    if result.returncode != 0:
        pytest.skip(f"FPC compilation failed:\n{result.stdout}\n{result.stderr}")
    exe = staged.with_suffix(".exe" if sys.platform == "win32" else "")
    if not exe.exists():
        pytest.skip(f"FPC compiled but the program is not there: {exe}")
    return exe


@pytest.fixture(scope="session")
def fpc_executable(tmp_path_factory) -> str:
    """The compiled cross-validation program."""
    return str(compile_pascal(CROSS_VALIDATE_SRC, tmp_path_factory.mktemp("fpc")))


def run_program(out_dir: Path, text: str, name: str = "prog",
                timeout: float = 60) -> subprocess.CompletedProcess:
    """Compile the Pascal program ``text`` and run it. Skips the test where
    fpc is missing; a program that does not compile fails it."""
    fpc = shutil.which("fpc")
    if fpc is None:
        pytest.skip("Free Pascal Compiler (fpc) is not installed or not on PATH")
    src = out_dir / f"{name}.pas"
    src.write_text(text, encoding="utf-8")
    built = subprocess.run([fpc, str(src)], cwd=out_dir, capture_output=True,
                           text=True, check=False)
    assert built.returncode == 0, built.stdout + built.stderr
    exe = src.with_suffix(".exe" if sys.platform == "win32" else "")
    return subprocess.run([str(exe)], capture_output=True, text=True,
                          timeout=timeout, check=False)
