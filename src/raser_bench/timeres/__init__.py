"""Time-resolution experiment application."""

from raser.lifecycle.experiment import REFERENCE, Slot
from raser.stages import chain


class Timeres(chain.Chain):
    name = "timeres"
    help = "time-resolution experiment"
    # The two slots of the time_resolution setup: the reference, the device of
    # the command under test.
    devices = {"ref": Slot(REFERENCE, "HPK-Si-LGAD"), "dut": Slot()}
    components = ("raser_bench/timeres", "raser_bench/signal")


WORKFLOW = Timeres.workflow()
