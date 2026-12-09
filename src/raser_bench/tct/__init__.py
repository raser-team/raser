"""
Description:  tct/__init__.py
@Date       : 2025
@Author     : Xin Shi, Chenxi Fu, Lin Zhu
@version    : 2.0
"""

from raser.lifecycle.experiment import Experiment
from raser.lifecycle.slices import Slice
from raser.lifecycle.workflow import Workflow

SECTIONS = ("field", "deposit", "readout")
KEYS = (
    "field.voltage",
    "field.mode",
    "deposit.laser",
    "readout.amplifier",
    "readout.sheet_resistance",
    "readout.pre_window_ns",
    "readout.max_post_window_ns",
    "readout.cable",
)
READOUT = KEYS[3:]  # those of the readout slice, as in the chain
COMPONENTS = {"laser": "deposit.laser"}  # kind of file -> the setting naming it
SLOTS = {"deposit.laser": "laser"}  # a key inside the laser is deposit.laser.<key>
IN_FILE = {"field.voltage": "device.bias.voltage"}  # setting -> where it sits in a file
# The settings whose page gives null a meaning, among those tct reads.
NULLABLE = ("field.voltage", "readout.sheet_resistance", "readout.cable")


def _currents(kwargs):
    from . import tct_signal

    tct_signal.currents(kwargs)


def _waveforms(kwargs):
    from . import tct_signal

    tct_signal.waveforms(kwargs)


class Tct(Experiment):
    name = "tct"
    help = "TCT simulation"
    stages = ("field", "current", "readout")

    @classmethod
    def arguments(cls, parser) -> None:
        parser.add_argument("det_name", help="name of the detector")

    @classmethod
    def build(cls) -> Workflow:
        return Workflow(
            name=cls.name,
            keys=KEYS,
            components=COMPONENTS,
            in_file=IN_FILE,
            nullable=NULLABLE,
            sections=SECTIONS,
            scanned=SECTIONS,
            slots=SLOTS,
            slices=(
                Slice(
                    "current",
                    _currents,
                    keys=("field.voltage", "field.mode", "deposit.laser"),
                    kinds=("deposit.laser",),
                ),
                Slice("readout", _waveforms, keys=READOUT, new_events=False),
            ),
            seeds=False,
        )


WORKFLOW = Tct.workflow()
