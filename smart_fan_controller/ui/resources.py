"""Location of the bundled resource directories (``fonts/``, ``sounds/``)."""
from __future__ import annotations

import os
import sys


def resource_dir(name: str) -> str:
    """Return the directory of a bundled resource folder.

    Search order:
      1. ``<exe_dir>/smart_fan_controller/<name>`` – frozen build only, and
         only when it exists: lets the user override the bundled files
      2. ``<package_dir>/<name>`` – the source checkout, and the frozen
         build too: PyInstaller 6+ puts the data files under ``_internal/``
         and ``__file__`` points there
    """
    if getattr(sys, "frozen", False):
        override = os.path.join(
            os.path.dirname(os.path.abspath(sys.executable)),
            "smart_fan_controller",
            name,
        )
        if os.path.isdir(override):
            return override
    # resources.py lives in smart_fan_controller/ui/ → package root is one up
    package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(package_dir, name)
