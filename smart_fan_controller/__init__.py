"""Smart Fan Controller – modular package.

The full logic of the former monolithic entry point
(``zwift_fan_controller.py``) was organized into this package.
Sub-packages: ``config`` (settings models and loader), ``core`` (pure
domain logic), ``handlers`` (ANT+/BLE/Zwift UDP data handlers),
``processors`` (async processing tasks), ``ui`` (PySide6 HUD),
``zwift_api`` (Zwift HTTPS API polling), plus the ``controller``
(orchestrator) and ``app`` (entry point) modules.
``zwift_fan_controller.py`` is now only a thin entry calling
``app.main()``.
"""
from __future__ import annotations

import concurrent.futures as _cf
from concurrent.futures.thread import ThreadPoolExecutor as _ThreadPoolExecutor

__version__ = "8.1.1"

# Python 3.15 + PySide6 workaround. Python 3.15 imports
# concurrent.futures.ThreadPoolExecutor lazily (PEP 810 "lazy from"), and
# once PySide6 is loaded that lazy object is no longer resolved on
# attribute access: asyncio's default executor – hence asyncio.to_thread(),
# used by the Zwift auto-launch – then fails with "TypeError:
# 'lazy_import' object is not callable". Binding the real class taken from
# the submodule makes it independent of the import order. Harmless on
# older Pythons (the attribute is the same class there).
_cf.ThreadPoolExecutor = _ThreadPoolExecutor  # type: ignore[misc]
