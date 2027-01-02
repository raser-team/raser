"""Time-resolution experiment application."""

from collections.abc import Mapping
from dataclasses import replace
from functools import partial

from raser.core.trigger.coincidence import parse_require
from raser.lifecycle.experiment import REFERENCE, Slot
from raser.stages import chain
from raser.supports.components import load_component

_SLOTS = ("ref", "dut")


def _dut_required(options) -> bool:
    """Whether `options` requires `dut` to trigger for an event to enter coincidence/pair timing."""
    device = options.get("trigger.device")
    if device is None:
        return True
    require_text = options.get("trigger.device.require")
    if require_text is None:
        files = options.get("_files")
        trigger_file = files.get("trigger") if isinstance(files, Mapping) else None
        if isinstance(trigger_file, Mapping):
            require_text = trigger_file.get("require")
        else:
            _, component = load_component("trigger", device)
            require_text = component.get("require")
    if not isinstance(require_text, str):
        raise ValueError(
            f"trigger.device {device!r}: trigger component must define a string "
            f"'require' expression, got {require_text!r}"
        )
    expression = parse_require(require_text, _SLOTS)
    return not expression.value(set(_SLOTS) - {"dut"})


def _prescreened_slices(base, *, coincidence: bool, ref_name: str) -> tuple:
    """Reorder timeres slices so `dut` runs through trigger evaluation first and
    `current.ref` / `readout.ref` / `digitizer.ref` lazily run only on events
    where `dut` triggered."""
    by_name = {piece.name: piece for piece in base}
    digitizer_dut = replace(
        by_name["digitizer.dut"],
        run=partial(
            by_name["digitizer.dut"].run, donor_windows_of=(("ref", ref_name),)
        ),
        keys=(
            *by_name["digitizer.dut"].keys,
            "readout.amplifier",
            "readout.ref.amplifier",
        ),
        kinds=(
            *by_name["digitizer.dut"].kinds,
            "readout.amplifier",
            "readout.ref.amplifier",
        ),
        fallbacks=(
            *by_name["digitizer.dut"].fallbacks,
            ("readout.ref.amplifier", "readout.amplifier"),
        ),
        needs=("readout.dut", "deposit", "field.ref"),
    )
    readout_ref = replace(
        by_name["readout.ref"],
        run=partial(by_name["readout.ref"].run, pre_screened_window=True),
        needs=("current.ref", "field.ref"),
    )
    if not coincidence:
        current_ref = replace(
            by_name["current.ref"],
            run=partial(by_name["current.ref"].run, screen_by="dut"),
            needs=("deposit", "field.ref", "trigger.dut"),
        )
        digitizer_ref = replace(
            by_name["digitizer.ref"],
            run=partial(by_name["digitizer.ref"].run, screen_by="dut"),
            needs=("readout.ref", "readout.dut", "trigger.dut"),
        )
        return (
            by_name["deposit"],
            by_name["field.dut"],
            by_name["field.ref"],
            by_name["current.dut"],
            by_name["readout.dut"],
            digitizer_dut,
            by_name["trigger.dut"],
            by_name["reconstruction.dut"],
            current_ref,
            readout_ref,
            digitizer_ref,
            by_name["trigger.ref"],
            by_name["reconstruction.ref"],
        )
    current_ref = replace(
        by_name["current.ref"],
        run=partial(
            by_name["current.ref"].run,
            screen_by="dut",
            coincidence_positions=_SLOTS,
        ),
        keys=(*by_name["current.ref"].keys, "trigger.device"),
        kinds=(*by_name["current.ref"].kinds, "trigger.device"),
        needs=("deposit", "field.ref", "digitizer.dut"),
    )
    digitizer_ref = replace(
        by_name["digitizer.ref"],
        run=partial(
            by_name["digitizer.ref"].run,
            screen_by="dut",
            coincidence_positions=_SLOTS,
        ),
        keys=(*by_name["digitizer.ref"].keys, "trigger.device"),
        kinds=(*by_name["digitizer.ref"].kinds, "trigger.device"),
        needs=("readout.ref", "readout.dut", "digitizer.dut"),
    )
    return (
        by_name["deposit"],
        by_name["field.dut"],
        by_name["field.ref"],
        by_name["current.dut"],
        by_name["readout.dut"],
        digitizer_dut,
        current_ref,
        readout_ref,
        digitizer_ref,
        by_name["trigger"],
        by_name["reconstruction.dut"],
        by_name["reconstruction.ref"],
    )


class Timeres(chain.Chain):
    name = "timeres"
    help = "time-resolution experiment"
    # The two slots of the time_resolution setup: the reference, the device of
    # the command under test.
    devices = {"ref": Slot(REFERENCE, "HPK-Si-LGAD"), "dut": Slot()}
    components = ("raser_bench/timeres", "raser_bench/signal")

    @classmethod
    def build(cls):
        built = super().build()
        base_reslice = built.reslice
        ref_name = built.devices["ref"][0]

        def reslice(options):
            base = base_reslice(options) if base_reslice is not None else None
            pieces = built.slices if base is None else base
            if not _dut_required(options):
                return base
            coincidence = options.get("trigger.device") is not None
            return _prescreened_slices(
                pieces, coincidence=coincidence, ref_name=ref_name
            )

        return replace(built, reslice=reslice)


WORKFLOW = Timeres.workflow()
