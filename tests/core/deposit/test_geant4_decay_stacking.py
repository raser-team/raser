import json
import math
import subprocess
import sys
from types import SimpleNamespace

import pytest

from raser.core.deposit.geant4.g4ppyy_runtime import g4b
from raser.core.deposit.geant4.nuclide_source import (
    PRIMARY,
    RADIOACTIVE_DECAY,
    DecayStackingAction,
)

pytestmark = pytest.mark.geant4

PROMPT_DECAY = (
    5.0  # ns: the global time Geant4 gives a product of the primary decay here
)


class Process:
    def __init__(self, subtype: int) -> None:
        self.subtype = subtype

    def GetProcessSubType(self) -> int:
        return self.subtype


class Particle:
    def __init__(self, kind: str, subtype: str, excitation: float = 0.0) -> None:
        self.kind, self.subtype, self.excitation = kind, subtype, excitation

    def GetParticleType(self) -> str:
        return self.kind

    def GetParticleSubType(self) -> str:
        return self.subtype

    def GetExcitationEnergy(self) -> float:
        return self.excitation


class Track:
    """A stand-in for a G4Track the stacking action is given."""

    def __init__(
        self, particle: Particle, parent: int, subtype: int, time: float, energy: float
    ) -> None:
        self.particle, self.parent, self.process = particle, parent, Process(subtype)
        self.time, self.energy = time, energy

    def GetCreatorProcess(self) -> Process:
        return self.process

    def GetDefinition(self) -> Particle:
        return self.particle

    def GetParentID(self) -> int:
        return self.parent

    def SetGlobalTime(self, time: float) -> None:
        self.time = time

    def SetKineticEnergy(self, energy: float) -> None:
        self.energy = energy


ALPHA = Particle("nucleus", "static")
ELECTRON = Particle("lepton", "e")
GAMMA = Particle("gamma", "photon")
NP237 = Particle("nucleus", "generic")
NP237_59 = Particle("nucleus", "generic", excitation=0.0595)  # MeV


@pytest.mark.parametrize(
    ("track", "fate", "time", "energy"),
    [
        # what the primary decay emits starts at the decay
        pytest.param(
            Track(ALPHA, PRIMARY, RADIOACTIVE_DECAY, PROMPT_DECAY, 5.486),
            "fUrgent",
            0.0,
            5.486,
            id="alpha",
        ),
        pytest.param(
            Track(ELECTRON, PRIMARY, RADIOACTIVE_DECAY, PROMPT_DECAY, 0.03),
            "fUrgent",
            0.0,
            0.03,
            id="electron",
        ),
        # the nucleus left in its ground state is not followed
        pytest.param(
            Track(NP237, PRIMARY, RADIOACTIVE_DECAY, PROMPT_DECAY, 0.09),
            "fKill",
            PROMPT_DECAY,
            0.09,
            id="ground",
        ),
        # left in an excited level, it stops at the decay and de-excites there
        pytest.param(
            Track(NP237_59, PRIMARY, RADIOACTIVE_DECAY, PROMPT_DECAY, 0.09),
            "fUrgent",
            0.0,
            0.0,
            id="excited",
        ),
        # what the de-excitation emits keeps its delay: 31.4 ns after the decay
        pytest.param(
            Track(GAMMA, PRIMARY + 1, RADIOACTIVE_DECAY, 31.4, 0.0595),
            "fUrgent",
            31.4,
            0.0595,
            id="delayed",
        ),
        # an ion a decay did not make is not touched
        pytest.param(
            Track(NP237, PRIMARY, 0, PROMPT_DECAY, 0.09),
            "fUrgent",
            PROMPT_DECAY,
            0.09,
            id="not-a-decay",
        ),
    ],
)
def test_a_decay_kills_the_ground_state_nucleus_and_keeps_the_de_excitation_delay(
    track: Track, fate: str, time: float, energy: float
) -> None:
    # Geant4 aborts on a stacking action made before the run manager has a
    # physics list: the method is called on a stand-in for it, without a cone
    returned = DecayStackingAction.ClassifyNewTrack(
        SimpleNamespace(cos_cone=None), track
    )

    assert (returned, track.time, track.energy) == (getattr(g4b, fate), time, energy)


# One Geant4 run per process.
RUN = """
import json
import sys
from raser.supports.components import read_g4setup
from raser.core.device.build_device import Detector
from raser.core.deposit.simulate_deposits import simulate_deposits
from raser.supports.seeding import seed_generators
from raser.core.deposit.source_pose import source_of
from raser.supports import process

seed_generators(7)
g4setup = read_g4setup("device_alone")
g4setup["along_beam"] = ["source", {"gap": 10000}, {"slot": "Device"}]
distance, count = float(sys.argv[1]), int(sys.argv[2])
g4setup["source"] = {
    "name": "decay/Am241", "at": [0, 0, 10300.30 + distance],
    "towards": [0, 0, 10300.30],
}
deposits = simulate_deposits(
    {"Device": Detector("Su2020-Diamond")}, source_of(g4setup), g4setup, None, 7,
    {"Device": (None, None)}, "any", None, generated=count, generated_limit=10_000_000,
)
print("RESULT " + json.dumps([[[t * 1e9 for t in event.t], [e * 1e3 for e in event.e]] for event in deposits.events]))
process.close()
"""


def _am241(distance_um: float, count: int) -> list[tuple[list[float], list[float]]]:
    done = subprocess.run(
        [sys.executable, "-c", RUN, str(distance_um), str(count)],
        capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    return [
        (times, energies) for times, energies in json.loads(lines[-1][len("RESULT ") :])
    ]


def test_am241_on_the_su2020_diamond_pad() -> None:
    # A nearby source gives the pad acceptance for the isotropic conversion
    # electrons and de-excitation lines of the decay.
    events = _am241(0.3, 2000)
    # every decay sends its alpha into the pad, but for one in about 60000
    # the gold scatters back past 90 degrees
    assert len(events) >= 2000 - 2

    totals = [sum(energies) for _, energies in events]
    counts = [0] * 400  # 1 keV bins from 5200 keV
    for total in totals:
        if 5200 <= total < 5600:
            counts[int(total - 5200)] += 1
    smooth = [sum(counts[max(0, k - 4) : k + 5]) / 9 for k in range(len(counts))]
    peak = 5200 + max(range(len(smooth)), key=smooth.__getitem__) + 0.5
    # the alpha line of 5443 keV, 13 % of the decays, 43 keV below that of
    # 5486 keV: a single line leaves only its tail there
    second = sum(peak - 55 < total <= peak - 30 for total in totals) / len(totals)
    # The subsidiary line can land outside the window through Au straggling.
    assert 0.04 <= second <= 0.12

    # the conversion electrons of the 59.5 and 33.2 keV transitions of
    # Np-237, 38 to 54 keV, about 0.42 per decay and half of them toward the pad
    shoulder = sum(peak + 20 < total <= peak + 65 for total in totals) / len(totals)
    assert 0.08 <= shoulder <= 0.20

    # the alpha stops within about 0.1 ns; what comes after 2 ns is the de-excitation
    late = [
        min(t for t in times if t > 2.0)
        for times, _ in events
        if any(t > 2.0 for t in times)
    ]
    assert 0.12 <= len(late) / len(events) <= 0.28
    # the half-life of the 59.5 keV level of Np-237: 67.2 ns (ENSDF)
    half_life = math.log(2) * sum(t - 2.0 for t in late) / len(late)
    assert 55 <= half_life <= 85


def test_a_reverse_collimated_am241_source_reaches_the_pad_after_one_cm() -> None:
    events = _am241(10000, 120)
    assert len(events) >= 119
    flight_times = sorted(min(times) for times, _ in events)
    assert 0.60 < flight_times[len(flight_times) // 2] < 0.64
    energies = [sum(steps) for _, steps in events]
    assert sum(5300 < value < 5500 for value in energies) >= 110
