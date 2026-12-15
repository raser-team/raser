"""Beam telescope spatial resolution benchmark."""

from raser.lifecycle.experiment import REFERENCE, Slot
from raser.stages import chain


def _analyse(root, generation):
    from . import analysis

    return analysis.collect(root, generation)


class Telescope(chain.Chain):
    name = "telescope"
    help = "beam telescope spatial resolution test"
    devices = {
        "ref1": Slot(REFERENCE, "TAICHU3"),
        "ref2": Slot(REFERENCE, "TAICHU3"),
        "ref3": Slot(REFERENCE, "TAICHU3"),
        "dut1": Slot(),
        "dut2": Slot(),
        "ref4": Slot(REFERENCE, "TAICHU3"),
        "ref5": Slot(REFERENCE, "TAICHU3"),
        "ref6": Slot(REFERENCE, "TAICHU3"),
    }
    components = ("raser_bench/telescope",)
    own_keys = ("reconstruction.hits", "analysis.plots")
    tools = {"joint-strip": "raser_bench.telescope.single_strip"}
    analysis = staticmethod(_analyse)


WORKFLOW = Telescope.workflow()
