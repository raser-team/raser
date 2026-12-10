"""DC transfer characteristic of an AlGaN/GaN transistor: its field alone,
solved over a drain bias and a gate sweep that this experiment sets."""

from raser.core.field.hemt_sweep import SWEEP_KEYS
from raser.lifecycle.experiment import Experiment
from raser.lifecycle.workflow import Workflow
from raser.stages import chain


class Hemt(Experiment):
    name = "hemt"
    help = "AlGaN/GaN transistor DC transfer sweep"
    application = True
    stages = ("field",)

    @classmethod
    def build(cls) -> Workflow:
        sweep = tuple(f"field.{key}" for key in SWEEP_KEYS)
        keys = ("field.voltage", "field.irradiation_flux", "field.mode", *sweep)
        return Workflow(
            name=cls.name,
            keys=keys,
            sections=chain.SECTIONS,
            scanned=("field",),
            own_keys=sweep,
            nullable=("field.voltage", "field.irradiation_flux"),
            in_file={"field.voltage": chain.IN_FILE["field.voltage"]},
            slices=(chain.field_only(keys, sweep),),
            seeds=False,
        )


WORKFLOW = Hemt.workflow()
