"""Beam monitor: the pulses that the bunches of a beam leave in one detector.

An event is one bunch: a source whose "particles" are fired together in
every event. The slices are those of the signal app; the source of its example is
the bunch in components/source of this app.
"""

from raser.stages import chain


class Bmos(chain.Chain):
    name = "bmos"
    help = "Beam Monitor Online System"
    application = True
    components = ("raser_app/bmos",)


WORKFLOW = Bmos.workflow()
