"""Shared path policy for the controller and the standalone Zwift helper."""
import os
import sys
from pathlib import Path


def default_settings_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).absolute().parent
    checkout = Path(__file__).resolve().parents[2]
    if (checkout / "pyproject.toml").is_file() and (checkout / "zwift_fan_controller.py").is_file():
        return checkout
    if sys.platform == "win32":
        return Path(os.getenv("APPDATA") or Path.home() / "AppData" / "Roaming") / "SmartFanController"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SmartFanController"
    base = Path(os.getenv("XDG_CONFIG_HOME") or "")
    return (base if base.is_absolute() else Path.home() / ".config") / "smart-fan-controller"


def resolve_settings_path(explicit: str | None = None) -> str:
    path = (Path(explicit).expanduser().absolute() if explicit
            else default_settings_dir() / "settings.json")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return str(path)
