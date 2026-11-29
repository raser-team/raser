"""Deposits of a toy MIP: a straight track with a fixed energy loss per um."""

from __future__ import annotations

import math

from raser.core.seeding import stream

from .deposits import Deposits, EventDeposits
from .along_beam import Layout
from .generation import GENERATED_LIMIT
from .generation import generation
from .ionization import PAIR_ENERGY_EV
from .recording import event_recorded, parse_require

# Electron-hole pairs a MIP creates per um of track.
PAIRS_PER_UM = {"Si": 80.0, "SiC": 55.0}
# Width of the Landau fluctuation of the energy loss [MeV/um].
LANDAU_WIDTH_MEV_PER_UM = {"Si": 2.0e-5, "SiC": 3.2e-5}

_SOURCE_KEYS = {
    "name",
    "kind",
    "description",
    "start",
    "end",
    "position_range_um",
    "direction_sigma_mrad",
    "packets",
    "landau_sampling",
}


def mip_deposits(
    devices,
    layout: Layout,
    source: dict,
    events: int | None,
    max_step: float,
    windows,
    require: str,
    coincidence_window_ns: float | None,
    generated: int | None = None,
    generated_limit: int = GENERATED_LIMIT,
) -> Deposits:
    """Deposits of straight tracks through the devices: `events` recorded
    ones, generated until there are that many, or those recorded of
    `generated` tracks; one of the two is None. More than generated_limit
    tracks for the `events` asked for is an error.

    With one slot, the track runs in the coordinates of its device. Keys of
    source:
        landau_sampling       whether the energy of each deposit fluctuates
        start, end            ends of the track [um]; without them the track
                              goes through the centre from z = 0 to z = l_z
        position_range_um     {"x": [lo, hi], "y": [lo, hi]}: the start is
                              drawn uniformly in it
        direction_sigma_mrad  {"x": sigma, "y": sigma}: the slopes dx/dz and
                              dy/dz are drawn around 0
        packets               number of deposits of a track; without it the
                              track is cut into pieces no longer than
                              max_step [um]
    With a position range or a drawn slope the end follows from the start
    and the slope. Only the part of the track inside the active box
    [0, l_x] x [0, l_y] x [0, l_z] of the device deposits: it is cut into the
    pieces and its length sets their energy; a track that misses the box
    deposits nothing.

    With more than one slot, the track starts at the source, the origin of
    the Geant4 world of `layout`, and runs along +z with the slopes drawn
    around 0 (direction_sigma_mrad); start, end and position_range_um are
    errors. In each slot it is the part of the track inside the active box
    of the device, cut as above.

    All deposits of a track are at time 0. An event is recorded when the
    slots hit (the energy [MeV] of the pieces of the slot above 0 and in its
    window) satisfy `require` (see raser.core.deposit.recording); every slot
    keeps its pieces.
    """
    unknown = sorted(set(source) - _SOURCE_KEYS)
    if unknown:
        raise ValueError(
            f"keys {unknown} of the toy MIP source are not read; "
            f"known: {sorted(_SOURCE_KEYS)}"
        )
    if "landau_sampling" not in source:
        raise ValueError("the toy MIP source must say landau_sampling: true or false")
    slots = list(devices)
    for slot in slots:
        material = devices[slot].material
        if material not in PAIRS_PER_UM:
            raise ValueError(
                f"no toy MIP energy loss for the material {material!r}; "
                f"known: {sorted(PAIRS_PER_UM)}"
            )
    multi = len(slots) > 1
    if multi:
        given = sorted({"start", "end", "position_range_um"} & set(source))
        if given:
            raise ValueError(
                f"keys {given} of the toy MIP source are not read with more than one slot: "
                "the track starts at the source of the g4setup"
            )
    tree = parse_require(require, slots)
    generator = stream("toy_mip")

    recorded: list[EventDeposits] = []
    number = -1
    for number in generation(events, generated, generated_limit, lambda: len(recorded)):
        if multi:
            record = _multi_slot_event(
                number, devices, layout, source, generator, max_step, windows, tree,
                coincidence_window_ns,
            )
        else:
            record = _single_slot_event(
                number, slots[0], devices[slots[0]], source, generator, max_step, windows,
                tree, coincidence_window_ns,
            )
        if record is not None:
            recorded.append(record)
    return Deposits(number + 1, dict(windows), require, coincidence_window_ns, recorded)


def _energies(material, source, generator, count, piece):
    """The energies [MeV] of `count` pieces of a track, each `piece` [um] long."""
    energy_per_um = PAIRS_PER_UM[material] * PAIR_ENERGY_EV[material] * 1.0e-6
    width_per_um = LANDAU_WIDTH_MEV_PER_UM[material]
    energies = []
    for _ in range(count):
        if source["landau_sampling"]:
            energy = generator.Landau(energy_per_um * piece, width_per_um * piece)
            energies.append(max(0.0, energy))
        else:
            energies.append(energy_per_um * piece)
    return energies


def _count(source, length, max_step):
    if "packets" in source:
        return int(source["packets"])
    return math.ceil(length / max_step)


def _clip(start, end, sizes):
    """The part of the segment from start to end inside the box
    [0, l_x] x [0, l_y] x [0, l_z] of `sizes` (the slab method), or None when
    no length of it is inside."""
    lo, hi = 0.0, 1.0
    for a, b, size in zip(start, end, sizes):
        if a == b:
            if not 0.0 <= a <= size:
                return None
            continue
        near, far = sorted((-a / (b - a), (size - a) / (b - a)))
        lo, hi = max(lo, near), min(hi, far)
    if hi <= lo:
        return None
    return _along(start, end, lo), _along(start, end, hi)


def _along(start, end, fraction):
    return [a + fraction * (b - a) for a, b in zip(start, end)]


def _pieces(slot, my_d, start, end, source, generator, max_step):
    """The pieces (slot, middle, begin, energy) of the part of the track from
    start to end, in the coordinates of the device, inside its active box."""
    clipped = _clip(start, end, (my_d.l_x, my_d.l_y, my_d.l_z))
    if clipped is None:
        return []
    first, last = clipped
    length = math.dist(first, last)
    if length <= 0:
        return []
    count = _count(source, length, max_step)
    energies = _energies(my_d.material, source, generator, count, length / count)
    return [
        (slot, _along(first, last, (k + 0.5) / count), _along(first, last, k / count), energy)
        for k, energy in enumerate(energies)
    ]


def _event(number, pieces):
    """The deposits of an event of pieces (slot, middle, begin, energy); each
    piece starts where the one before it ends, all at time 0."""
    x, y, z = ([middle[axis] for _, middle, _, _ in pieces] for axis in range(3))
    x_start, y_start, z_start = ([begin[axis] for _, _, begin, _ in pieces] for axis in range(3))
    return EventDeposits(
        number, [slot for slot, *_ in pieces], x, y, z,
        [0.0] * len(pieces), [energy for *_, energy in pieces],
        x_start=x_start, y_start=y_start, z_start=z_start,
    )


def _single_slot_event(
    number, slot, my_d, source, generator, max_step, windows, tree, coincidence_window_ns
):
    start, end = _track_ends(my_d, source, generator)
    pieces = _pieces(slot, my_d, start, end, source, generator, max_step)
    energy = sum(piece[3] for piece in pieces)
    if not event_recorded(
        tree, [slot], windows, {slot: energy}, {slot: 0.0}, coincidence_window_ns
    ):
        return None
    return _event(number, pieces)


def _multi_slot_event(
    number, devices, layout, source, generator, max_step, windows, tree, coincidence_window_ns
):
    slopes = _slopes(source, generator)
    pieces, energies = [], {}
    for slot, my_d in devices.items():
        placed = layout.slot(slot)
        # The world-z bounds bracket the entire tilted slot, including side crossings.
        z_range = (placed.z, placed.z + placed.thickness) if placed.tilted else placed.active_z
        front, back = (placed.to_device(*_point_on_track(slopes, z)) for z in z_range)
        slot_pieces = _pieces(slot, my_d, front, back, source, generator, max_step)
        energies[slot] = sum(piece[3] for piece in slot_pieces)
        pieces += slot_pieces
    if not event_recorded(
        tree, list(devices), windows, energies, dict.fromkeys(devices, 0.0),
        coincidence_window_ns,
    ):
        return None
    return _event(number, pieces)


def _point_on_track(slopes, z):
    return (slopes[0] * z, slopes[1] * z, z)


def _slopes(source: dict, generator) -> list[float]:
    """The slopes dx/dz and dy/dz of a track, drawn around 0 as the
    direction_sigma_mrad of the source says."""
    slopes = [0.0, 0.0]
    if "direction_sigma_mrad" in source:
        for axis, name in enumerate(("x", "y")):
            sigma = source["direction_sigma_mrad"][name] * 1.0e-3
            if sigma > 0:
                slopes[axis] = generator.Gaus(0.0, sigma)
    return slopes


def _track_ends(my_d, source: dict, generator) -> tuple[list[float], list[float]]:
    start = [float(v) for v in source.get("start", [my_d.l_x / 2, my_d.l_y / 2, 0.0])]
    end = [float(v) for v in source.get("end", [my_d.l_x / 2, my_d.l_y / 2, my_d.l_z])]
    drawn = False
    if "position_range_um" in source:
        start[0] = generator.Uniform(*source["position_range_um"]["x"])
        start[1] = generator.Uniform(*source["position_range_um"]["y"])
        drawn = True
    slopes = [0.0, 0.0]
    if "direction_sigma_mrad" in source:
        for axis, name in enumerate(("x", "y")):
            sigma = source["direction_sigma_mrad"][name] * 1.0e-3
            if sigma > 0:
                slopes[axis] = generator.Gaus(0.0, sigma)
                drawn = True
    if drawn:
        end[0] = start[0] + slopes[0] * (end[2] - start[2])
        end[1] = start[1] + slopes[1] * (end[2] - start[2])
    return start, end
