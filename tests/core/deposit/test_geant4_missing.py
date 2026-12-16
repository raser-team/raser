import importlib
import sys
import tomllib
from pathlib import Path

import pytest

from raser.supports.dependency import MissingDependency

RUNTIME = "raser.core.deposit.geant4.g4ppyy_runtime"


def test_geant4_runtime_without_g4ppyy_says_what_is_missing_and_how_to_get_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, RUNTIME, raising=False)
    monkeypatch.setitem(sys.modules, "g4ppyy", None)  # importing it now fails

    with pytest.raises(MissingDependency, match="g4ppyy") as missing:
        importlib.import_module(RUNTIME)
    assert "raser[geant4]" in missing.value.how
    assert "env/uv.txt" in missing.value.how


def test_g4ppyy_is_an_optional_geant4_extension_not_a_required_dependency() -> None:
    root = Path(__file__).resolve().parents[3]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "g4ppyy" not in project["dependencies"]
    assert project["optional-dependencies"]["geant4"] == ["g4ppyy"]
    assert "root" not in project["keywords"]
