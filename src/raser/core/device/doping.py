"""The names that the doping expressions of a device file may hold.

See docs/cn/core/device.md and docs/cn/components/device.md.
"""

from __future__ import annotations

import re
from typing import Any

# The keys of "doping" that hold an expression of the mesh coordinates.
EXPRESSIONS = ("Donors", "Acceptors", "Donors_ir", "Acceptors_ir")

# A name in an expression: neither the e of 1e19 nor a function, which "(" follows.
_NAME = re.compile(r"(?<![\w.])[A-Za-z_]\w*\b(?!\s*\()")


def write_out_doping(device: dict, source: Any) -> None:
    """Write out, in place, the names in the doping expressions of `device`.

    A name of doping.define stands for its definition, and the name of a number
    at the top level of the device file for that number, in the unit it has
    there. "define" is then dropped: the expressions left hold numbers, the
    coordinates x, y, z [cm] and functions.

    Call this before a number that the file gives is replaced by another, as
    the thickness of a device by the depth of its section.
    """
    doping = device.get("doping")
    if not isinstance(doping, dict):
        return
    define = doping.pop("define", {})
    if not isinstance(define, dict):
        raise ValueError(f"{source}: doping.define must be an object of names")
    numbers = {
        key: value
        for key, value in device.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }

    def written_out(expression: str, inside: tuple[str, ...] = ()) -> str:
        def meaning_of(match: re.Match[str]) -> str:
            name = match[0]
            if name in inside:
                raise ValueError(f"{source}: doping.define.{name} is defined by itself")
            if name in define:
                return f"({written_out(str(define[name]), (*inside, name))})"
            return f"({numbers[name]})" if name in numbers else name

        return _NAME.sub(meaning_of, expression)

    for name, meaning in define.items():
        if (
            not re.fullmatch(r"[A-Za-z_]\w*", name)
            or name in ("x", "y", "z")
            or name in device
        ):
            raise ValueError(
                f"{source}: doping.define.{name} must be a name of letters, digits and _ "
                "that is neither a coordinate nor a key of the device file"
            )
        if isinstance(meaning, bool) or not isinstance(meaning, (str, int, float)):
            raise ValueError(
                f"{source}: doping.define.{name} must be an expression or a number"
            )
    for name in define:
        written_out(name)  # refuses a circle that no expression reaches, too

    for term in EXPRESSIONS:
        if isinstance(doping.get(term), str):
            doping[term] = written_out(doping[term])
