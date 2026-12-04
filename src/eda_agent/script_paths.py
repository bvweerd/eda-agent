# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 George Saliba <george.saliba@salitronic.com>
"""Where the DelphiScript sources are: bundled with the package, and
installed for Altium.

The CLI installs them; the bridge, the health checks and the tools read
these paths too, so they live below all of them. Call them through the
module (``script_paths.get_default_scripts_dest()``) so a test that
replaces one replaces it for every caller.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# --------------------------------------------------------------------------
# Package-resource helpers
# --------------------------------------------------------------------------


def get_package_root() -> Path:
    """Return the filesystem path to the installed `eda_agent` package."""
    import eda_agent

    return Path(eda_agent.__file__).resolve().parent


def get_bundled_scripts_path() -> Path:
    """Return the path to the bundled DelphiScript sources.

    In a regular (wheel) install this is `eda_agent/scripts/` inside
    the installed package -- populated by `force-include` at wheel build
    time (see pyproject.toml).

    In an editable install (`pip install -e .`), the `force-include`
    mapping is not honoured; the loader falls back to `<repo>/scripts/altium/`
    by walking up from the package's source location.
    """
    bundled = get_package_root() / "scripts"
    if bundled.exists() and (bundled / "Altium_API.PrjScr").exists():
        return bundled

    # Editable-install fallback.
    pkg_parent = get_package_root().parent
    repo_root = pkg_parent.parent
    dev_scripts = repo_root / "scripts" / "altium"
    if dev_scripts.exists() and (dev_scripts / "Altium_API.PrjScr").exists():
        return dev_scripts

    return bundled


# --------------------------------------------------------------------------
# User-profile paths
# --------------------------------------------------------------------------

#: Where an Altium install keeps its Global Projects list (the Scripting
#: System preference page), under HKCU\Software\Altium\<install>; one
#: value per project. Read on AD 26.11.
_GLOBAL_PROJECTS = r"DesignExplorer\Preferences\ScriptingSystem\Global Projects"


def registered_script_projects() -> list[dict]:
    """Every Altium_API.PrjScr an Altium install loads at startup.

    [{"install": registry key name, "path": project file, "exists"}], in
    registry order; [] off Windows or when no install registers one.
    The folder that matters is the one Altium loads, and it need not be
    the default this package installs to.
    """
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[dict] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Altium")
    except OSError:
        return []
    with root:
        index = 0
        while True:
            try:
                install = winreg.EnumKey(root, index)
            except OSError:
                break
            index += 1
            try:
                key = winreg.OpenKey(root, install + "\\" + _GLOBAL_PROJECTS)
            except OSError:
                continue
            with key:
                item = 0
                while True:
                    try:
                        _name, value, _kind = winreg.EnumValue(key, item)
                    except OSError:
                        break
                    item += 1
                    if (
                        isinstance(value, str)
                        and Path(value.strip()).name.lower() == "altium_api.prjscr"
                    ):
                        path = Path(value.strip())
                        found.append(
                            {"install": install, "path": str(path), "exists": path.is_file()}
                        )
    return found


def get_registered_scripts_dirs() -> list[Path]:
    """The distinct folders Altium loads the script project from."""
    folders: list[Path] = []
    seen: set[str] = set()
    for entry in registered_script_projects():
        folder = Path(entry["path"]).parent
        key = os.path.normcase(str(folder))
        if key not in seen:
            seen.add(key)
            folders.append(folder)
    return folders


def get_fallback_scripts_dest() -> Path:
    """%USERPROFILE%\\EDA Agent\\scripts\\, when Altium names no folder."""
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        return Path(userprofile) / "EDA Agent" / "scripts"
    return Path.home() / "EDA Agent" / "scripts"


def get_default_scripts_dest() -> Path:
    """Where the scripts belong: the folder Altium loads them from when one
    is registered, else %USERPROFILE%\\EDA Agent\\scripts\\.

    With several installs registering different folders the first that
    holds the script project is returned, or the first when none does;
    `install-scripts` itself deploys to all of them.
    """
    registered = get_registered_scripts_dirs()
    for folder in registered:
        if (folder / "Altium_API.PrjScr").is_file():
            return folder
    return registered[0] if registered else get_fallback_scripts_dest()
