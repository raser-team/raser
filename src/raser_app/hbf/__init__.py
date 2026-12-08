"""Hydrogen-boron fusion: the alphas of p + 11B on a SiC AC-LGAD."""

import dataclasses

from raser.stages import chain

from .analysis import analyse


class Hbf(chain.Chain):
    name = "hbf"
    help = "Alphas of p + 11B fusion on a SiC AC-LGAD: hit times and flux"
    application = True

    @classmethod
    def build(cls):
        # the analysis of hbf: hit pads, times of flight and flux
        workflow = super().build()
        return dataclasses.replace(workflow, keys=(*workflow.keys, "analysis.time_bin_ns"), analysis=analyse)


WORKFLOW = Hbf.workflow()
