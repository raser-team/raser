"""Straight tracks through the layers of a telescope, and the widths of the residuals.

Lengths are in um, angles in degrees. A slot is a device placed in the
telescope; its clusters come from its event table (`SlotHits`) and its place
from the experiment (`Placement`): the centre of its front face, the side of
the beam that face looks to, and a rotation about z. A device that faces
downstream is flipped about its y axis, so its device x runs against global x.

`TrackEvents.pitch` (slots, 2) is the pixel pitch [um] of each slot along
global x and y. `TrackEvents.columns`, one row per event of any slot, in
ascending event number; `slots` is the order of the columns of the 2D arrays:
    event        (events,), int64
    selected     (events,), bool: every slot has one cluster
    x, y, z      (events, slots): cluster in global coordinates [um]; NaN
                 for a slot without one cluster
    kx, ky       (events,): slope of the track fitted to the reference layers
    bx, by       (events,): intercept [um] of that track at Z = 0
    chi2         (events,): of the reference layers, pixel pitch as spread
    residual_x, residual_y
                 (events, slots): track minus cluster [um]
The track quantities and residuals are NaN for an event that is not selected.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from raser.core.deposit.along_beam import MAX_TILT, pose
from raser.supports import figures

from .resolution import NoSpread
from .resolution import TooFewValues
from .resolution import core_width

# cos and sin of the rotations about z that keep the pixels on the axes
ROTATIONS = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}
# the sign of the device x axis along global x, and of the thickness direction
FACINGS = {"upstream": 1.0, "downstream": -1.0}
# A track whose angle to the middle plane has sine at most this value is parallel.
PARALLEL_SINE = 1e-12
ROLES = ("reference", "dut")
BINS = 64


@dataclass
class SlotHits:
    """The columns of the event table of a slot, four arrays of equal length."""

    event: np.ndarray
    clusters: np.ndarray
    cluster_x: np.ndarray  # [um]
    cluster_y: np.ndarray  # [um]


@dataclass
class Placement:
    front: list[float]  # [x, y, z] [um]: centre of the front face
    facing: str  # "upstream" or "downstream": the side of the beam the front looks to
    rotation_z: float  # degrees
    l_x: float  # [um]
    l_y: float
    l_z: float
    p_x: float  # pixel pitch [um]
    p_y: float
    rotation_x: float = 0.0  # degrees, a tilt of a device under test
    rotation_y: float = 0.0

    @property
    def tilted(self) -> bool:
        return self.rotation_x != 0 or self.rotation_y != 0

    @property
    def matrix(self) -> np.ndarray:
        return np.array(pose(self.rotation_x, self.rotation_y, int(self.rotation_z), self.facing))


@dataclass
class TrackEvents:
    slots: list[str]
    roles: list[str]
    z: np.ndarray  # (slots,) [um]
    columns: dict[str, np.ndarray]
    pitch: np.ndarray  # (slots, 2) [um]: pixel pitch along global x and y


def track_events(
    hits: dict[str, SlotHits],
    placements: dict[str, Placement],
    roles: dict[str, str],
) -> TrackEvents:
    """Tracks of the events of a job: clusters to global coordinates, a line
    through the reference layers, residuals on every slot."""
    if not set(hits) == set(placements) == set(roles):
        raise ValueError("the slots of hits, placements and roles differ")
    slots = list(placements)
    for slot in slots:
        if roles[slot] not in ROLES:
            raise ValueError(f"role {roles[slot]!r} of slot {slot}: one of {ROLES}")
        if placements[slot].facing not in FACINGS:
            raise ValueError(
                f"facing {placements[slot].facing!r} of slot {slot}: one of {tuple(FACINGS)}"
            )
        rotation = placements[slot].rotation_z
        if isinstance(rotation, (bool, np.bool_)) or rotation not in ROTATIONS:
            raise ValueError(
                f"rotation_z {rotation} of slot {slot}: one of 0, 90, 180, 270"
            )
        for axis in ("rotation_x", "rotation_y"):
            tilt = getattr(placements[slot], axis)
            if isinstance(tilt, bool) or not isinstance(tilt, (int, float)) or not abs(tilt) < MAX_TILT:
                raise ValueError(
                    f"slot {slot!r} has {axis} {tilt!r}: expected degrees below {MAX_TILT:g} in magnitude"
                )
        if roles[slot] == "reference" and placements[slot].tilted:
            raise ValueError(f"reference slot {slot} is tilted: the track is fitted to untilted layers")
    # the z of the middle of the active layer, at its centre
    z = np.array(
        [
            placements[slot].front[2]
            + placements[slot].matrix[2, 2] * placements[slot].l_z / 2
            for slot in slots
        ]
    )
    reference = np.array([roles[slot] == "reference" for slot in slots])
    if reference.sum() < 2 or np.ptp(z[reference]) == 0:
        raise ValueError("a track needs reference layers at two or more z")

    events = np.unique(np.concatenate([hits[slot].event for slot in slots])).astype(
        "int64"
    )
    n_events, n_slots = len(events), len(slots)
    clusters = np.zeros((n_events, n_slots), dtype="int64")
    x = np.full((n_events, n_slots), np.nan)
    y = np.full((n_events, n_slots), np.nan)
    hit_z = np.full((n_events, n_slots), np.nan)
    for s, slot in enumerate(slots):
        hit, place = hits[slot], placements[slot]
        row = np.searchsorted(events, hit.event)
        clusters[row, s] = hit.clusters
        world = _hit_points(hit, place)
        x[row, s] = world[:, 0]
        y[row, s] = world[:, 1]
        hit_z[row, s] = world[:, 2]
    # a slot without one cluster has no position, whatever its columns hold
    x[clusters != 1] = np.nan
    y[clusters != 1] = np.nan
    hit_z[clusters != 1] = np.nan
    selected = np.all(clusters == 1, axis=1)

    nothing = np.full(n_events, np.nan)
    columns = {
        "event": events,
        "selected": selected,
        "x": x,
        "y": y,
        "z": hit_z,
        "kx": nothing.copy(),
        "bx": nothing.copy(),
        "ky": nothing.copy(),
        "by": nothing.copy(),
        "chi2": nothing.copy(),
        "residual_x": np.full((n_events, n_slots), np.nan),
        "residual_y": np.full((n_events, n_slots), np.nan),
    }
    z_reference = z[reference]
    z_centred = z_reference - z_reference.mean()
    # the pitch along global x and y: swapped by a quarter turn
    pitch = np.array(
        [
            (placements[slot].p_x, placements[slot].p_y)
            if placements[slot].rotation_z in (0, 180)
            else (placements[slot].p_y, placements[slot].p_x)
            for slot in slots
        ],
        dtype="float64",
    )
    chi2 = np.zeros(selected.sum())
    for axis, position in (("x", x), ("y", y)):
        chosen = position[selected]
        on_reference = chosen[:, reference]
        slope = (
            (on_reference - on_reference.mean(axis=1, keepdims=True)) * z_centred
        ).sum(axis=1) / np.dot(z_centred, z_centred)
        intercept = on_reference.mean(axis=1) - slope * z_reference.mean()
        residual = slope[:, None] * z + intercept[:, None] - chosen
        if axis == "y":
            # a tilted slot: the residual on its plane, see `_tilted_residuals`
            fit = {
                "kx": columns["kx"][selected], "bx": columns["bx"][selected],
                "ky": slope, "by": intercept,
            }
            for s, slot in enumerate(slots):
                if placements[slot].tilted:
                    hit = np.stack([x[selected, s], y[selected, s], hit_z[selected, s]], axis=1)
                    rx, ry = _tilted_residuals(fit, placements[slot], hit)
                    columns["residual_x"][np.flatnonzero(selected), s] = rx
                    residual[:, s] = ry
        columns[f"k{axis}"][selected] = slope
        columns[f"b{axis}"][selected] = intercept
        columns[f"residual_{axis}"][selected] = residual
        q = pitch[reference, 0 if axis == "x" else 1]
        chi2 += (residual[:, reference] ** 2 / (q**2 / 12)).sum(axis=1)
    columns["chi2"][selected] = chi2
    return TrackEvents(slots, [roles[slot] for slot in slots], z, columns, pitch)


def _hit_points(hit: SlotHits, place: Placement) -> np.ndarray:
    """The clusters of `hit` in the world [um], (events, 3): the middle of
    the active layer under the cluster, turned as the slot is."""
    local = np.stack(
        [
            np.asarray(hit.cluster_x, dtype="float64") - place.l_x / 2,
            np.asarray(hit.cluster_y, dtype="float64") - place.l_y / 2,
            np.full(len(hit.event), place.l_z / 2),
        ],
        axis=1,
    )
    return np.asarray(place.front, dtype="float64") + local @ place.matrix.T


def _tilted_residuals(fit, place: Placement, hit):
    """Track minus cluster on the plane of a tilted slot [um], along the
    global x and y that the slot would have without its tilt.

    hit (events, 3) is the cluster H in the world, on the middle plane of the
    active layer; the track meets that plane, of normal n, at T; T - H lies
    in the plane. It is turned back by the tilt alone, so that an untilted
    slot gets the residual of the untilted formula. A track parallel to the
    plane has no unique intersection and gets a NaN residual."""
    m = place.matrix
    normal = m[:, 2]
    direction = np.stack([fit["kx"], fit["ky"], np.ones(len(hit))], axis=1)
    base = np.stack([fit["bx"], fit["by"], np.zeros(len(hit))], axis=1)
    along = direction @ normal
    crosses = np.abs(along) > PARALLEL_SINE * np.linalg.norm(direction, axis=1)
    s = np.full(len(hit), np.nan)
    np.divide((hit - base) @ normal, along, out=s, where=crosses)
    difference = base + s[:, None] * direction - hit
    untilted = np.array(pose(0.0, 0.0, int(place.rotation_z), place.facing))
    turned = difference @ m @ untilted.T
    return turned[:, 0], turned[:, 1]


def residual_widths(tracks: list[TrackEvents]) -> dict:
    """Core width of the residuals of each "dut" slot, {slot: {"x": ..., "y": ...}}.

    tracks : the jobs of a point, with the same slots and roles. Each result
        is what `core_width` returns [um] over the finite selected residuals of
        all jobs, or {"events": count, "error": text} when there are too few.
        With no core spread, it records degenerate=True, sigma=0.0, the
        sample's mean, median, sigma68 and std, and the reason in error.
    """
    if not tracks:
        raise ValueError("no tracks")
    if any(
        track.slots != tracks[0].slots or track.roles != tracks[0].roles
        for track in tracks
    ):
        raise ValueError("the slots or roles of the tracks differ")
    widths: dict = {}
    for s, slot in enumerate(tracks[0].slots):
        if tracks[0].roles[s] != "dut":
            continue
        widths[slot] = {}
        for axis in ("x", "y"):
            values = np.concatenate(
                [
                    track.columns[f"residual_{axis}"][track.columns["selected"], s]
                    for track in tracks
                ]
            )
            values = values[np.isfinite(values)]
            try:
                widths[slot][axis] = core_width(values)
            except TooFewValues as error:
                widths[slot][axis] = {"events": len(values), "error": str(error)}
            except NoSpread as error:
                widths[slot][axis] = {
                    "events": len(values),
                    "degenerate": True,
                    "mean": float(np.mean(values)),
                    "median": float(np.median(values)),
                    "sigma": 0.0,
                    "sigma68": float(np.diff(np.quantile(values, [0.16, 0.84]))[0] / 2),
                    "std": float(np.std(values)),
                    "error": str(error),
                }
    return widths


def draw_track(
    tracks: TrackEvents,
    event: int,
    path,
    *,
    job: int | None = None,
    ref_label: str = "Reference",
    dut_label: str = "DUT",
    fit_label: str = "Fit to reference layers",
    highlight_z_mm: tuple[float, float, str] | None = None,
    title: str | None = None,
) -> Path:
    """Draw the clusters and the fitted line of one selected event, X-Z
    (left) and Y-Z (right), as `track_<event>` or `track_job<job>_<event>`
    when `job` is given. Return the path of the PNG in `path`.

    Each cluster carries a bar of one pixel pitch of its slot, half a pitch
    to each side: the width the chi2 of the fit takes as its spread. The
    legend names the pitch [um] when all the slots have the same.
    ``ref_label``, ``dut_label`` and ``fit_label`` are the legend entries of
    the reference layers, the DUT layers and the fitted line. With
    ``highlight_z_mm=(lo, hi, label)`` a vertical band spans z in [lo, hi]
    [mm] behind the markers and the line, labelled ``label``; ``title`` is
    the figure's top title."""
    rows = np.nonzero(tracks.columns["event"] == event)[0]
    if len(rows) == 0 or not tracks.columns["selected"][rows[0]]:
        raise ValueError(f"event {event} is not a selected event of the tracks")
    row = rows[0]
    reference = np.array([role == "reference" for role in tracks.roles])
    z_hit = tracks.columns["z"][row]
    z_mm = z_hit * 1e-6 / figures.UNIT["mm"]
    finite_z = z_hit[np.isfinite(z_hit)]
    line = np.array(
        [finite_z.min(initial=tracks.z.min()), finite_z.max(initial=tracks.z.max())]
    )
    figure, axes = figures.new(1, 2)
    for ax, axis in zip(axes, ("x", "y")):
        position = tracks.columns[axis][row]
        if highlight_z_mm is not None:
            z_lo, z_hi, band_label = highlight_z_mm
            ax.axvspan(
                z_lo, z_hi, color="#d0d7de", alpha=0.45, label=band_label, zorder=1
            )
        ax.scatter(
            z_mm[reference],
            position[reference],
            color=figures.HISTOGRAM,
            label=ref_label,
            zorder=3,
        )
        if not reference.all():
            ax.scatter(
                z_mm[~reference],
                position[~reference],
                facecolors="none",
                edgecolors=figures.HOLE,
                label=dut_label,
                zorder=3,
            )
        pitch = tracks.pitch[:, 0 if axis == "x" else 1]
        ax.errorbar(
            z_mm,
            position,
            yerr=pitch / 2,
            fmt="none",
            ecolor="dimgrey",
            elinewidth=1,
            capsize=3,
            label="Pixel pitch"
            + (f" {pitch[0]:g} μm" if np.all(pitch == pitch[0]) else ""),
            zorder=2,
        )
        slope, intercept = (
            tracks.columns[f"k{axis}"][row],
            tracks.columns[f"b{axis}"][row],
        )
        ax.plot(
            line * 1e-6 / figures.UNIT["mm"],
            slope * line + intercept,
            color="black",
            label=fit_label,
            zorder=2,
        )
        ax.set_xlabel(figures.label("z", "mm"))
        ax.set_ylabel(figures.label(axis, "um"))
        ax.legend()
    if title:
        figure.suptitle(title)
    if job is None:
        return figures.save(figure, path, "track", event)
    return figures.save(figure, path, "track", f"job{job}", event)


def truncated_curve(grid: np.ndarray, fit: dict, bin_width: float) -> np.ndarray:
    """Counts per bin of the Gaussian of `fit` cut to its window, scaled to
    the events inside the window."""
    low, high = fit["window"]
    mean, sigma = fit["mean"], fit["sigma"]
    inside = 0.5 * (
        math.erf((high - mean) / (sigma * math.sqrt(2)))
        - math.erf((low - mean) / (sigma * math.sqrt(2)))
    )
    density = np.exp(-0.5 * ((grid - mean) / sigma) ** 2) / (
        sigma * math.sqrt(2 * math.pi) * inside
    )
    return np.where(
        (grid >= low) & (grid <= high),
        fit["window_events"] * bin_width * density,
        np.nan,
    )


def draw_residual(tracks: list[TrackEvents], slot: str, widths: dict, path) -> Path:
    """Draw the residuals of a slot over all jobs, x (left) and y (right), as
    `residual_<slot>` in the folder `path`; returns the png.

    widths : the entry of `slot` in the result of `residual_widths`
    """
    s = tracks[0].slots.index(slot)
    figure, axes = figures.new(1, 2)
    for ax, axis in zip(axes, ("x", "y")):
        values = np.concatenate(
            [t.columns[f"residual_{axis}"][t.columns["selected"], s] for t in tracks]
        )
        values = values[np.isfinite(values)]
        if len(values) == 0:
            raise ValueError(f"no finite residual {axis} of {slot}")
        fit = widths[axis]
        has_fit = "error" not in fit and not fit.get("degenerate")
        if has_fit:
            low, high = fit["mean"] - 8 * fit["sigma"], fit["mean"] + 8 * fit["sigma"]
        else:
            low, high = float(values.min()), float(values.max())
            if low == high:
                span = max(abs(low) * 0.1, 1.0)
                low, high = low - span, high + span
        ax.hist(values, bins=BINS, range=(low, high), color=figures.HISTOGRAM)
        if has_fit:
            ax.axvspan(*fit["window"], color="lightgrey", alpha=0.5, zorder=0)
            grid = np.linspace(low, high, 400)
            ax.plot(
                grid,
                truncated_curve(grid, fit, (high - low) / BINS),
                color="black",
                label=f"σ = {fit['sigma']:.2f} μm",
            )
            ax.legend()
        ax.set_xlabel(figures.label(f"Residual {axis}", "um"))
        ax.set_ylabel("Events")
    return figures.save(figure, path, "residual", slot)
