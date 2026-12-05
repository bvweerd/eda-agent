# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""The version is written in two places and both must agree.

``pyproject.toml`` decides what pip installs and what PyPI shows.
``eda_agent.__version__`` is what the running program reports: it is
what ``eda-agent --version`` prints and what the SARIF output stamps
into ``tool_version``. Bumping one and not the other produces a build
whose own reports disagree with the package that contains them, and a
bug report whose stated version is wrong.

Nothing tied them together before, and they are edited by hand at
release time, which is the moment least likely to catch it.

Also checks that ``--version`` exists at all. Both
``.github/ISSUE_TEMPLATE/bug_report.md`` and ``CONTRIBUTING.md`` tell
reporters to run it, and until this test was written the flag was not
defined, so the first instruction a bug reporter followed produced an
argparse error.
"""

from __future__ import annotations

import re
import subprocess
import sys

from tests.support import REPO

PYPROJECT = REPO / "pyproject.toml"


def _pyproject_version() -> str:
    text = PYPROJECT.read_text(encoding="utf-8")
    # The [project] version, not a dependency pin: anchored to the start
    # of a line and taken before any [tool.*] section begins.
    head = text.split("\n[tool.", 1)[0]
    match = re.search(r'^version\s*=\s*"([^"]+)"', head, re.MULTILINE)
    assert match, "no [project] version found in pyproject.toml"
    return match.group(1)


def test_package_version_matches_pyproject():
    from eda_agent import __version__

    declared = _pyproject_version()
    assert __version__ == declared, (
        f"eda_agent.__version__ is {__version__!r} but pyproject.toml "
        f"declares {declared!r}. Bump both, or the installed package "
        f"reports a version it is not."
    )


def test_the_version_looks_like_a_version():
    """Guards against an empty or placeholder string passing the match."""
    declared = _pyproject_version()
    assert re.fullmatch(r"\d+\.\d+\.\d+([.-]\w+)?", declared), (
        f"{declared!r} is not a recognisable version"
    )


def test_the_cli_reports_the_version():
    """`eda-agent --version` must work and agree with the package.

    Run as a subprocess rather than by calling ``main``: ``--version``
    is an argparse action that exits, and the point is that the command
    a user is told to run actually succeeds.
    """
    from eda_agent import __version__

    result = subprocess.run(
        [sys.executable, "-m", "eda_agent.server", "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=REPO,
    )
    assert result.returncode == 0, (
        f"`--version` exited {result.returncode}. The bug-report template "
        f"tells reporters to run it.\nstderr: {result.stderr[:400]}"
    )
    assert __version__ in result.stdout, (
        f"`--version` printed {result.stdout.strip()!r}, which does not "
        f"contain the package version {__version__!r}"
    )


def _script_version() -> str:
    text = (REPO / "scripts" / "altium" / "Main.pas").read_text(encoding="utf-8", errors="replace")
    match = re.search(r"SCRIPT_VERSION\s*=\s*'([^']+)'", text)
    assert match, "SCRIPT_VERSION not found in Main.pas"
    return match.group(1)


def test_the_docs_that_reference_the_flag_still_do():
    """If the docs stop asking for it, this file's premise changes.

    Not a style rule. The CLI flag exists because those two documents
    instruct users to run it; if both stop, revisit whether the flag and
    this test are still earning their place.
    """
    referenced_in = [
        p
        for p in (REPO / ".github" / "ISSUE_TEMPLATE" / "bug_report.md", REPO / "CONTRIBUTING.md")
        if p.is_file() and "eda-agent --version" in p.read_text(encoding="utf-8", errors="replace")
    ]
    assert referenced_in, (
        "neither the bug-report template nor CONTRIBUTING mentions `eda-agent --version` any more"
    )
