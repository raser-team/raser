import json
import math
import statistics
import subprocess
import sys

import h5py
import numpy as np
import pytest

from raser.core.deposit.simulate_deposits import WatchedEnergy

pytestmark = pytest.mark.geant4

# One Geant4 run per process: the observers live in the process of the run.
RUN = """
import json, sys
from types import SimpleNamespace

from raser.core.device.build_device import Detector
from raser.core.deposit.simulate_deposits import (
    PrimaryStart, WatchedEnergy, simulate_deposits, write_simulated_deposits,
)
from raser.supports.seeding import seed_generators
from raser.supports import process

case = json.loads(sys.argv[1])
seed_generators(case["seed"])
devices = {}
for name, spec in case["devices"].items():
    if isinstance(spec, str):
        devices[name] = Detector(spec)
    else:
        devices[name] = SimpleNamespace(**spec)

class WatchedSteps:
    def __init__(self, names):
        self.watched = tuple(names)
        self.events = {}
    def step(self, event, volume, e, x, y, z, t):
        total, names = self.events.setdefault(event, [0.0, set()])
        self.events[event][0] = total + e
        names.add(volume)

class KeepFirst:
    def primary(self, event, particles):
        return particles[:1]

class MovePrimary:
    def primary(self, event, particles):
        particle = particles[0]
        return [(particle[0], *particle[1:7], particle[7] + 1.0, particle[8])]

class VetoEven:
    def event(self, event, energies, first_times):
        if event % 2 == 0:
            return False
        return None

def observer(spec):
    kind = spec[0]
    if kind == "watch":
        return WatchedSteps(spec[1])
    if kind == "keep_first":
        return KeepFirst()
    if kind == "move_primary":
        return MovePrimary()
    if kind == "primary_start":
        return PrimaryStart()
    if kind == "veto_even":
        return VetoEven()
    if kind == "watched_energy":
        return WatchedEnergy(spec[1])
    if kind == "watch_nope":
        return WatchedSteps(("nope",))
    raise ValueError(f"unknown observer {kind!r}")

def report(one):
    if isinstance(one, WatchedSteps):
        return {"events": [[event, total, sorted(names)]
                           for event, (total, names) in sorted(one.events.items())]}
    if isinstance(one, WatchedEnergy):
        return {"energies": [[event, sorted(values.items())]
                             for event, values in sorted(one.energies.items())]}
    if isinstance(one, PrimaryStart):
        return {"starts": [[event, [list(item) for item in items]]
                           for event, items in sorted(one.starts.items())]}
    return {}

observers = [observer(spec) for spec in case["observers"]]
windows = {name: tuple(window) for name, window in case["windows"].items()}
args = (devices, case["source"], case["setup"], None, case["seed"], windows,
        case["require"], case["coincidence_window_ns"])
kept = observers or None
try:
    if "path" in case:
        write_simulated_deposits(
            case["path"], *args, generated=case["generated"], observers=kept,
            generated_limit=10_000_000,
        )
        deposits = None
    else:
        deposits = simulate_deposits(
            *args, generated=case["generated"], observers=kept,
            generated_limit=10_000_000,
        )
except ValueError as error:
    print("REFUSED " + json.dumps(str(error)), flush=True)
    # the Geant4 managers are closed before the interpreter exits
    process.close()
    sys.exit(0)
result = {"observers": [report(one) for one in observers]}
if deposits is not None:
    result["generated_events"] = deposits.generated_events
    result["dropped_primaries"] = deposits.dropped_primaries
    result["vetoed_events"] = deposits.vetoed_events
    result["events"] = [
        {"event": event.event, "detector": event.detector, "e": event.e}
        for event in deposits.events
    ]
print("RESULT " + json.dumps(result), flush=True)
process.close()
"""

REF_DEVICE = {
    "l_x": 1000.0,
    "l_y": 1000.0,
    "l_z": 50.0,
    "material": "Si",
    "direct_edep": False,
}


def _run(case):
    return subprocess.run(
        [sys.executable, "-c", RUN, json.dumps(case)],
        capture_output=True,
        text=True,
        check=False,
    )


def _simulate(case):
    done = _run(case)
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert lines, done.stdout[-2000:] + done.stderr[-2000:]
    return json.loads(lines[-1][len("RESULT ") :])


def _refused(case):
    """The message of the ValueError that stopped the run of `case`; the
    run must not have finished."""
    done = _run(case)
    out = done.stdout.splitlines()
    assert not [line for line in out if line.startswith("RESULT ")]
    lines = [line for line in out if line.startswith("REFUSED ")]
    assert lines, done.stdout[-2000:] + done.stderr[-2000:]
    return json.loads(lines[-1][len("REFUSED ") :])


def _setup(column, objects=None):
    return {
        "geant4_model": "device",
        "world": "G4_Galactic",
        "maxstep": 2,
        "objects": {} if objects is None else objects,
        "along_beam": column,
    }


def _beam(par_type, par_energy, **extra):
    return {
        "kind": "beam",
        "par_type": par_type,
        "par_energy": par_energy,
        "par_randx": 0.0,
        "par_randy": 0.0,
        **extra,
    }


def _case(seed, source, setup, windows, generated, observers):
    return {
        "seed": seed,
        "devices": {"ref": REF_DEVICE},
        "source": source,
        "setup": setup,
        "windows": windows,
        "require": "all",
        "coincidence_window_ns": None,
        "generated": generated,
        "observers": observers,
    }


def test_a_step_observer_sees_only_the_objects_it_watches_and_their_energy_adds_up():
    objects = {
        "A": {"shape": "box", "size": [20000, 20000, 100], "material": "G4_WATER"},
        "B": {"shape": "box", "size": [20000, 20000, 5000], "material": "G4_WATER"},
    }
    setup = _setup(
        ["source", {"gap": 1000}, "A", "B", {"gap": 1000}, {"slot": "ref"}], objects
    )
    result = _simulate(
        _case(
            3,
            _beam("proton", 10.0),
            setup,
            {"ref": [None, None]},
            20,
            [["watch", ["A"]], ["watch", ["B"]]],
        )
    )
    watcher_a, watcher_b = result["observers"]

    names_a = {name for _, _, names in watcher_a["events"] for name in names}
    names_b = {name for _, _, names in watcher_b["events"] for name in names}
    # each observer keeps the steps of the one object it watches, and no other
    assert names_a == {"A"}
    assert names_b == {"B"}

    energy_a = {event: total for event, total, _ in watcher_a["events"]}
    energy_b = {event: total for event, total, _ in watcher_b["events"]}
    # the proton crosses both objects in every one of the 20 generated events
    assert len(energy_a) == len(energy_b) == 20
    assert set(energy_a) == set(energy_b)

    # the 10 MeV of the proton is shared between A and B, or carried away by a
    # secondary particle that leaves the two objects
    short = {
        event: energy_a[event] + energy_b[event]
        for event in energy_a
        if energy_a[event] + energy_b[event] < 10.0 * (1 - 1e-6)
    }
    for event in energy_a:
        assert energy_a[event] + energy_b[event] <= 10.0 * (1 + 1e-6)
    # a nuclear reaction can send a gamma or a neutron out of the objects
    assert len(short) <= 2, f"events with less than 10 MeV in A and B: {short}"
    for event in energy_a:
        if event not in short:
            assert energy_a[event] + energy_b[event] == pytest.approx(
                10.0, rel=1e-6, abs=0
            )
    # 100 um of water takes 0.4567 MeV from a 10 MeV proton (PSTAR)
    assert statistics.median(energy_a.values()) == pytest.approx(
        0.4567, rel=0.15, abs=0
    )


def test_a_watched_ellipsoid_takes_the_steps_of_its_inner_shells():
    # the outer shell is vacuum: the energy is lost in the inner shell, a
    # volume of its own named head.shell1
    objects = {
        "head": {
            "shape": "ellipsoids",
            "shells": [
                {"semi_axes": [10000, 10000, 100], "material": "G4_Galactic"},
                {"semi_axes": [9000, 9000, 50], "material": "G4_WATER"},
            ],
        }
    }
    setup = _setup(
        ["source", {"gap": 1000}, "head", {"gap": 1000}, {"slot": "ref"}], objects
    )
    result = _simulate(
        _case(
            9,
            _beam("proton", 10.0),
            setup,
            {"ref": [None, None]},
            20,
            [["watch", ["head"]]],
        )
    )
    events = result["observers"][0]["events"]
    assert len(events) == 20
    # the steps of the inner shell are given under the name of the object
    assert {name for _, _, names in events for name in names} == {"head"}
    # the proton crosses 100 um of water on the axis: 0.4567 MeV (PSTAR)
    assert statistics.median(total for _, total, _ in events) == pytest.approx(
        0.4567, rel=0.15, abs=0
    )


def test_each_observer_takes_the_steps_of_its_own_object_under_its_own_name():
    # Geant4 builds "Copper shield" as Copper%20shield with an inner shell
    # Copper%20shield.shell1, and "all" as %61%6C%6C; the box head.shell1 is
    # an object of its own, not a shell of the box head
    water = {"shape": "box", "size": [20000, 20000, 100], "material": "G4_WATER"}
    objects = {
        "Copper shield": {
            "shape": "ellipsoids",
            "shells": [
                {"semi_axes": [10000, 10000, 100], "material": "G4_Galactic"},
                {"semi_axes": [9000, 9000, 50], "material": "G4_WATER"},
            ],
        },
        "all": water,
        "head": water,
        "head.shell1": water,
    }
    names = ["Copper shield", "all", "head", "head.shell1"]
    setup = _setup(
        ["source", {"gap": 1000}, *names, {"gap": 1000}, {"slot": "ref"}], objects
    )
    result = _simulate(
        _case(
            11,
            _beam("proton", 10.0),
            setup,
            {"ref": [None, None]},
            20,
            [["watch", [name]] for name in names],
        )
    )
    for name, watcher in zip(names, result["observers"]):
        events = watcher["events"]
        # the proton crosses every object in each of the 20 generated events
        assert len(events) == 20, name
        assert {volume for _, _, volumes in events for volume in volumes} == {name}
        # 100 um of water on the axis takes 0.4567 MeV from a 10 MeV proton
        # (PSTAR), a little more downstream as the proton slows down; the
        # steps of no other object are added
        assert statistics.median(total for _, total, _ in events) == pytest.approx(
            0.5, rel=0.2, abs=0
        ), name


def test_watched_energy_of_a_slot_is_the_energy_recorded_in_it():
    setup = _setup(["source", {"gap": 500}, {"slot": "ref"}])
    result = _simulate(
        _case(
            4,
            _beam("pi-", 1000.0),
            setup,
            {"ref": [0.015, None]},
            20,
            [["watched_energy", ["ref"]]],
        )
    )
    events = result["events"]
    # the window above 0.015 MeV leaves out some of the 20 generated events
    assert 3 <= len(events) <= 17

    energies = {
        event: dict(values) for event, values in result["observers"][0]["energies"]
    }
    # the observer keeps exactly the events the run recorded
    assert set(energies) == {event["event"] for event in events}
    recorded = {event["event"]: sum(event["e"]) for event in events}
    for event, values in energies.items():
        # the watched energy is the sum of the deposits of that event in ref
        assert values["ref"] == pytest.approx(recorded[event], rel=1e-12, abs=0)


@pytest.fixture(scope="module")
def refused_move_primary():
    """The same refused primary-observer run for every order of the observers."""
    setup = _setup(["source", {"gap": 500}, {"slot": "ref"}])
    source = _beam(
        "pi-",
        1000.0,
        particles=[
            {"offset": [-200.0, 0.0, 0.0]},
            {"offset": [200.0, 0.0, 0.0]},
            {"offset": [0.0, 200.0, 0.0]},
        ],
    )
    case = _case(
        5,
        source,
        setup,
        {"ref": [None, None]},
        10,
        [["move_primary"]],
    )
    return _refused(case)


@pytest.mark.parametrize(
    "order",
    [["keep_first", "primary_start"], ["primary_start", "keep_first"]],
)
def test_a_primary_observer_drops_particles_and_they_are_counted(
    order, refused_move_primary
):
    setup = _setup(["source", {"gap": 500}, {"slot": "ref"}])
    source = _beam(
        "pi-",
        1000.0,
        particles=[
            {"offset": [-200.0, 0.0, 0.0]},
            {"offset": [200.0, 0.0, 0.0]},
            {"offset": [0.0, 200.0, 0.0]},
        ],
    )
    case = _case(
        5,
        source,
        setup,
        {"ref": [None, None]},
        10,
        [[kind] for kind in order],
    )
    result = _simulate(case)
    # two of the three particles of each of the 10 generated events are dropped
    assert result["dropped_primaries"] == 20

    starts = {
        event: [tuple(item) for item in items]
        for event, items in result["observers"][order.index("primary_start")]["starts"]
    }
    # whatever the order of the observers, every recorded event starts the one
    # particle sent to Geant4, at the first offset
    assert result["events"]
    assert set(starts) == {event["event"] for event in result["events"]}
    for event in result["events"]:
        assert len(starts[event["event"]]) == 1
        assert starts[event["event"]][0][1] == pytest.approx(-200.0, abs=0)

    # an observer may drop a particle, not hand back one it was not given
    assert "observer returned a primary that it was not given" in refused_move_primary


def test_watched_energy_times_the_first_step_that_deposited_energy():
    watched = WatchedEnergy(["head"])
    # event 1: a step that deposits nothing comes first, at 1 ns
    watched.step(1, "head", 0.0, 0.0, 0.0, 0.0, 1.0e-9)
    watched.step(1, "head", 0.25, 0.0, 0.0, 10.0, 2.0e-9)
    watched.step(1, "head", 0.5, 0.0, 0.0, 20.0, 3.0e-9)
    # event 2: the particle crosses head and deposits nothing there
    watched.step(2, "head", 0.0, 0.0, 0.0, 0.0, 1.0e-9)
    watched.step(2, "head", 0.0, 0.0, 0.0, 10.0, 2.0e-9)
    watched.recorded(1, True)
    watched.recorded(2, True)

    assert watched.energies == {1: {"head": 0.75}, 2: {"head": 0.0}}
    # the earliest deposition is the first step with energy, not the first step
    assert watched.first_times[1] == {"head": 2.0e-9}
    # an event without deposition has no deposition time
    assert math.isnan(watched.first_times[2]["head"])


def test_an_event_observer_vetoes_events_and_they_are_counted():
    setup = _setup(["source", {"gap": 500}, {"slot": "ref"}])
    case = _case(
        6,
        _beam("pi-", 1000.0),
        setup,
        {"ref": [None, None]},
        20,
        [["veto_even"], ["watched_energy", ["ref"]]],
    )
    baseline = _simulate({**case, "observers": []})
    result = _simulate(case)

    recorded = {event["event"] for event in result["events"]}
    # an even event number is vetoed and so not recorded
    assert not any(event % 2 == 0 for event in recorded)
    watched = {event for event, _ in result["observers"][1]["energies"]}
    assert not any(event % 2 == 0 for event in watched)

    # the vetoed events are counted: those an unobserved run records and are even
    even = [event["event"] for event in baseline["events"] if event["event"] % 2 == 0]
    assert result["vetoed_events"] == len(even)
    # the veto does not change how many events are generated
    assert baseline["generated_events"] == result["generated_events"] == 20


def test_a_watched_name_that_is_not_in_the_setup_is_refused():
    setup = _setup(["source", {"gap": 500}, {"slot": "ref"}])
    refused = _refused(
        _case(
            7,
            _beam("pi-", 1000.0),
            setup,
            {"ref": [None, None]},
            20,
            [["watch_nope"]],
        )
    )
    assert refused == "watched volume 'nope' is not in setup"


def test_observers_that_only_watch_change_nothing_in_the_deposits_file(tmp_path):
    setup = _setup(["source", {"gap": 500}, {"slot": "ref"}])
    # a spread beam: where each pion starts depends on the random numbers
    source = _beam("pi-", 1000.0, par_randx=300.0, par_randy=300.0)
    case = _case(8, source, setup, {"ref": [None, None]}, 20, [])
    runs: tuple[tuple[str, list], ...] = (
        ("none", []),
        ("watched", [["watched_energy", ["ref"]]]),
    )
    for name, observers in runs:
        _simulate(
            {
                **case,
                "path": str(tmp_path / f"{name}.h5"),
                "observers": observers,
            }
        )

    with (
        h5py.File(tmp_path / "none.h5") as none,
        h5py.File(tmp_path / "watched.h5") as watched,
    ):
        # the same datasets, holding the same deposits
        assert set(none.keys()) == set(watched.keys())
        for name in none:
            assert np.array_equal(none[name][()], watched[name][()])
        # the same attributes, with no observer having dropped or vetoed anything
        assert dict(none.attrs) == dict(watched.attrs)
        for one in (none, watched):
            assert one.attrs["dropped_primaries"] == 0
            assert one.attrs["vetoed_events"] == 0
