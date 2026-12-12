"""Import the HA-independent modules without importing Home Assistant.

``custom_components/yamaha_dme/__init__.py`` imports Home Assistant. The
protocol and client modules do not, so they are loaded through a synthetic
package. This lets ``python -m unittest`` run them on a plain Python install.
"""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
from pathlib import Path
import sys

_PKG = "_yamaha_dme_lib"
_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "yamaha_dme"

if _PKG not in sys.modules:
    _spec = importlib.machinery.ModuleSpec(_PKG, None, is_package=True)
    _module = importlib.util.module_from_spec(_spec)
    _module.__path__ = [str(_DIR)]
    sys.modules[_PKG] = _module

protocol = importlib.import_module(f"{_PKG}.protocol")
client = importlib.import_module(f"{_PKG}.client")
params = importlib.import_module(f"{_PKG}.params")
project = importlib.import_module(f"{_PKG}.project")
