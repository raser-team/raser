"""PyROOT, started by the first line that uses it."""

from __future__ import annotations

import importlib
import sys
from typing import Any


def _module():
    """The ROOT module. When this call is what imports it, it is put in batch
    mode; a ROOT the caller imported before keeps the mode the caller gave it."""
    started_here = "ROOT" not in sys.modules
    module = importlib.import_module("ROOT")
    if started_here:
        module.gROOT.SetBatch(True)
    return module


class _Root:
    """Stands for the `ROOT` module.

    `from raser.supports.root import ROOT` starts nothing. Reading, setting
    or deleting an attribute does to the ROOT module what the same line does
    after `import ROOT`; the first of them imports PyROOT, so that a command
    that never reaches such a line never loads it. Without PyROOT that line
    raises the `ModuleNotFoundError` of `import ROOT`.
    """

    def __getattr__(self, name: str) -> Any:
        return getattr(_module(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(_module(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(_module(), name)


ROOT: Any = _Root()
