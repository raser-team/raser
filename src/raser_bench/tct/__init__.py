"""
Description:  tct/__init__.py
@Date       : 2025
@Author     : Xin Shi, Chenxi Fu, Lin Zhu
@version    : 2.0
"""

from raser.lifecycle.workflow import Workflow
from raser.stages import chain

# The chain of signal with a laser pulse in place of its deposits: the
# current reads no setting of its own.
KEYS = (
    *(key for key in chain.KEYS if key.startswith("field.")),
    "deposit.laser",
    *(key for key in chain.KEYS if key.split(".")[0] in ("readout", "digitizer", "trigger", "reconstruction")),
)
COMPONENTS = {"laser": "deposit.laser", "digitizer": "digitizer.device", "trigger": "trigger.device"}
# <section>.<slot> -> the kind of file: a key inside the laser is deposit.laser.<key>
SLOTS = {
    "field.device": "device",
    "deposit.laser": "laser",
    "digitizer.device": "digitizer",
    "trigger.device": "trigger",
}
IN_FILE = {"field.voltage": "device.bias.voltage"}
NULLABLE = tuple(key for key in chain.NULLABLE if key in KEYS)


def _deposits(kwargs):
    from . import laser

    laser.deposits(kwargs)


def _currents(kwargs):
    from . import laser

    laser.currents(kwargs)


class Tct(chain.Chain):
    name = "tct"
    help = "TCT simulation"

    @classmethod
    def arguments(cls, parser) -> None:
        parser.add_argument("det_name", help="Device project")

    @classmethod
    def build(cls) -> Workflow:
        return Workflow(
            name=cls.name,
            keys=KEYS,
            sections=chain.SECTIONS,
            scanned=chain.SCANNED,
            slots=SLOTS,
            components=COMPONENTS,
            nullable=NULLABLE,
            in_file=IN_FILE,
            slices=chain.expand(
                deposit=_deposits,
                deposit_keys=("deposit.laser",),
                deposit_kinds=("deposit.laser",),
                deposit_counts=(),
                currents=_currents,
                current_keys=(),
                current_counts=(),
            ),
            analysis=cls.analysis,
        )


WORKFLOW = Tct.workflow()
