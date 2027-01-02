"""
Description:  tct/__init__.py
@Date       : 2025
@Author     : Xin Shi, Chenxi Fu, Lin Zhu
@version    : 2.0
"""

from functools import partial

from raser.lifecycle.workflow import Workflow
from raser.stages import chain

# The chain of signal with a laser pulse in place of its deposits: the
# current reads no setting of its own.
KEYS = (
    *(key for key in chain.KEYS if key.startswith("field.")),
    "deposit.laser",
    *(
        key
        for key in chain.KEYS
        if key.split(".")[0] in ("readout", "digitizer", "trigger", "reconstruction")
    ),
)
COMPONENTS = {
    "laser": "deposit.laser",
    "afe": "readout.amplifier",
    "cable": "readout.cable",
    "digitizer": "digitizer.device",
    "trigger": "trigger.device",
}
# <section>.<slot> -> the kind of file: a key inside the laser is deposit.laser.<key>
SLOTS = {
    "field.device": "device",
    "deposit.laser": "laser",
    "readout.amplifier": "afe",
    "digitizer.device": "digitizer",
    "trigger.device": "trigger",
}
IN_FILE = {"field.voltage": "device.bias.voltage"}
NULLABLE = tuple(key for key in chain.NULLABLE if key in KEYS)


def _without_trigger_device(options):
    """The slices of a run, once its settings hold no trigger device: a
    trigger device of its own is not run by the chain, and a pulse that ends
    its job before the trigger would hide it, so the run is refused here."""
    if options.get("trigger.device") is not None:
        raise ValueError(
            f"trigger.device {options['trigger.device']}: tct runs the oscilloscope's own trigger only; "
            "set trigger.device to null"
        )
    return SLICES


def _deposits(kwargs):
    from . import laser

    laser.deposits(kwargs)


def _currents(kwargs):
    from . import laser

    laser.currents(chain._of(kwargs, None))


SLICES = chain.expand(
    deposit=_deposits,
    deposit_keys=("deposit.laser",),
    deposit_kinds=("deposit.laser",),
    deposit_counts=(),
    currents=_currents,
    current_keys=(),
    current_counts=(),
)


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
            open_blocks=("device.srh_lifetime",),
            components=COMPONENTS,
            readers={"afe": chain.READERS["afe"], "cable": chain.READERS["cable"]},
            accessors={"afe": chain.ACCESSORS["afe"]},
            nullable=NULLABLE,
            optional=(chain.SMALL_SIGNAL, chain.AMPLIFIER_TEMPERATURE),
            in_file=IN_FILE,
            slices=SLICES,
            analysis=cls.analysis,
            reslice=_without_trigger_device,
            stage_validate=(partial(chain.validate_readout_amplifiers, {}, ()),),
        )


WORKFLOW = Tct.workflow()
