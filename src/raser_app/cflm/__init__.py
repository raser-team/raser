"""CEPC fast luminosity monitor: what the lost electrons of a bunch leave in
the pads beside the beam pipe.

An event is one bunch. Its deposits in all 24 pads are in one file; every
pad then has its own currents and waveforms, as the signal app has for its
one device. The electronics is that of signal: the pads are read as in the
time resolution study of the same SiC PIN (Yang et al., Front. Phys. 10
(2022) 718071), on the UCSC board with a broadband amplifier.
"""

from functools import partial

from raser.lifecycle.experiment import Experiment
from raser.lifecycle.experiment import Slot
from raser.lifecycle.workflow import Workflow
from raser.stages import chain

from .analysis import PADS
from .analysis import analyse
from .layout import draw_layout

OPTIONAL_ANALYSIS = ("analysis.voltage_thresholds_mV",)


def _deposits(kwargs):
    from . import deposits

    deposits.deposits(kwargs)


class Cflm(Experiment):
    name = "cflm"
    help = "CEPC Fast Luminosity Monitor"
    application = True
    components = ("raser_app/cflm",)
    stages = chain.SECTIONS
    # One device, the device of the command, in 24 positions: the pads.
    devices = {"Device": Slot(positions=PADS)}

    @classmethod
    def build(cls) -> Workflow:
        devices = cls.table()
        full_scales = chain.digitizer_slot_keys(devices)
        amp_keys = chain.readout_amplifier_keys(devices)
        amp_slots = chain.readout_amplifier_slots(devices)
        amp_components = chain.readout_amplifier_components(devices)
        amp_readers = chain.readout_amplifier_readers(devices)
        amp_accessors = chain.readout_amplifier_accessors(devices)
        return Workflow(
            name=cls.name,
            keys=(
                *(key for key in chain.KEYS if not key.startswith("deposit.")),
                *amp_keys,
                "deposit.source",
                *full_scales,
                "analysis.current_thresholds_uA",
                *OPTIONAL_ANALYSIS,
            ),
            sections=chain.SECTIONS,
            scanned=chain.SCANNED,
            slots={
                **{
                    key: kind
                    for key, kind in chain.SLOTS.items()
                    if not key.startswith("deposit.")
                },
                **amp_slots,
            },
            # The bunch, a source component, is named in config.json as tct names its laser.
            components={
                "source": "deposit.source",
                **{
                    kind: key
                    for kind, key in chain.COMPONENTS.items()
                    if not key.startswith("deposit.")
                },
                **amp_components,
            },
            readers={
                **{
                    kind: reader
                    for kind, reader in chain.READERS.items()
                    if kind != "g4setup"
                },
                **amp_readers,
            },
            accessors={"afe": chain.ACCESSORS["afe"], **amp_accessors},
            nullable=(
                *chain.NULLABLE,
                *(("readout.amplifier",) if amp_keys else ()),
                *amp_keys,
                *full_scales,
                "analysis.voltage_thresholds_mV",
            ),
            optional=(
                chain.SMALL_SIGNAL,
                chain.AMPLIFIER_TEMPERATURE,
                *(("readout.amplifier",) if amp_keys else ()),
                *amp_keys,
                *full_scales,
                *OPTIONAL_ANALYSIS,
            ),
            in_file=chain.IN_FILE,
            # Its own deposits until the Geant4 world scripts place the pads.
            # The 24 pads of a job are one readout chain: one range and one
            # trigger level from all of them.
            slices=chain.expand(
                devices,
                deposit=_deposits,
                application=cls.application,
                together=True,
                deposit_keys=("deposit.source",),
                deposit_kinds=("source",),
                deposit_counts=(),
            ),
            analysis=analyse,
            layout=draw_layout,
            devices=devices,
            stage_validate=(partial(chain.validate_readout_amplifiers, devices, ()),),
        )


WORKFLOW = Cflm.workflow()
