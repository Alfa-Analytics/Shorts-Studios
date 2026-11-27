"""Locate external executables.

On Windows a long-running process (VS Code, a service) keeps the PATH it started with, so a
tool installed afterwards (e.g. deno via winget) is invisible to it. We fall back to the
PATH currently stored in the registry.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from pipeline import ROOT


def _registry_path() -> str:
    if os.name != "nt":
        return ""
    import winreg

    parts = []
    for root, key in (
        (winreg.HKEY_CURRENT_USER, "Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    ):
        try:
            with winreg.OpenKey(root, key) as k:
                parts.append(os.path.expandvars(winreg.QueryValueEx(k, "Path")[0]))
        except OSError:
            continue
    return os.pathsep.join(parts)


def find_exe(*names: str) -> str | None:
    for n in names:
        if p := shutil.which(n):
            return p
    reg = _registry_path()
    if reg:
        for n in names:
            if p := shutil.which(n, path=reg):
                return p
    return None


def worker_python(name: str) -> Path:
    """Python of a GPU worker env (workers/<name>/.venv); see workers/*/pyproject.toml."""
    sub = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    return ROOT / "workers" / name / ".venv" / sub
