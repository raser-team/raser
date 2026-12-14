"""CEPC fast luminosity monitor: what the lost electrons of a bunch leave in
the pads beside the beam pipe.

An event is one bunch. Its deposits in all 24 pads are in one file; every
pad then has its own currents and waveforms, as the signal app has for its
one device. The electronics is that of signal: the pads are read as in the
time resolution study of the same SiC PIN (Yang et al., Front. Phys. 10
(2022) 718071), on the UCSC board with a broadband amplifier.
"""

from raser.lifecycle.experiment import Experiment
from raser.lifecycle.experiment import Slot
from raser.lifecycle.workflow import Workflow
from raser.stages import chain

# side I at -x, side II at +x of the beam pipe; rows i along y, columns j along the beam
PADS = tuple(f"{side}_{i}_{j}" for side in ("I", "II") for i in range(-3, 3) for j in range(2))


def _deposits(kwargs):
    from . import deposits

    deposits.deposits(kwargs)


class Cflm(Experiment):
    name = "cflm"
    help = "CEPC Fast Luminosity Monitor"
    application = True
    components = ("raser_app/cflm",)
    stages = ("field", "deposit", "current", "readout", "digitizer", "trigger", "reconstruction")
    # One device, the device of the command, in 24 positions: the pads.
    devices = {"Device": Slot(positions=PADS)}

    @classmethod
    def build(cls) -> Workflow:
        devices = cls.table()
        full_scales = chain.digitizer_full_scale_keys(devices)
        return Workflow(
            name=cls.name,
            keys=(*(key for key in chain.KEYS if not key.startswith("deposit.")), "deposit.source", *full_scales),
            sections=chain.SECTIONS,
            scanned=chain.SCANNED,
            slots={key: kind for key, kind in chain.SLOTS.items() if not key.startswith("deposit.")},
            # The bunch, a source component, is named in config.json as tct names its laser.
            components={
                "source": "deposit.source",
                **{kind: key for kind, key in chain.COMPONENTS.items() if not key.startswith("deposit.")},
            },
            readers={kind: reader for kind, reader in chain.READERS.items() if kind != "g4setup"},
            nullable=(*chain.NULLABLE, *full_scales),
            optional=full_scales,
            in_file=chain.IN_FILE,
            # Its own deposits until the Geant4 world scripts place the pads.
            slices=chain.expand(
                devices,
                deposit=_deposits,
                application=cls.application,
                deposit_keys=("deposit.source",),
                deposit_kinds=("source",),
                deposit_counts=(),
            ),
            devices=devices,
        )


WORKFLOW = Cflm.workflow()
