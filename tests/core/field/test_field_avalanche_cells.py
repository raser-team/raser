"""The avalanche term on triangles and tetrahedra, against one-dimensional and exact results."""

from __future__ import annotations

import itertools
import math
from types import SimpleNamespace

import devsim
import numpy as np
import pytest

from raser.core.field import initial, physics_drift_diffusion, solver_section
from raser.core.field.create_mesh import _tetrahedral_quadrature
from raser.core.field.create_parameter import create_parameter
from raser.core.field.loop_section import contact_currents, loop_section
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.material import Material

pytestmark = pytest.mark.devsim

MESH = dict(device="cells", region="bulk")
UM = 1e-4  # cm
# the junction of the tests: n+ below 0.75 um, p+ above 2.75 um [um, cm^-3]
FIRST, N_END, P_START, LAST = 0.5, 0.75, 2.75, 3.0


@pytest.fixture(autouse=True)
def _own_devices():
    yield
    solver_section._forget_devices()


def _nodes(name):
    return np.array(devsim.get_node_model_values(**MESH, name=name))


def _set(name, values):
    devsim.set_node_values(
        **MESH, name=name, values=np.broadcast_to(values, len(_nodes("x"))).tolist()
    )


def _system():
    return devsim.get_matrix_and_rhs(format="csc")["static"]


def _rows(variable):
    return list(devsim.get_equation_numbers(**MESH, variable=variable))


def _load(points, cells, contacts=()):
    """A mesh of silicon from points in cm, triangles or tetrahedra, and the faces of each contact."""
    dimension = cells.shape[1] - 1
    elements = [(dimension, 0, *cell) for cell in cells.tolist()]
    for number, faces in enumerate(contacts, 1):
        elements += [(dimension - 1, number, *face) for face in faces.tolist()]
    names = ["bulk", *(f"contact{number}" for number in range(1, len(contacts) + 1))]
    devsim.create_gmsh_mesh(
        mesh="cells",
        coordinates=points.ravel().tolist(),
        elements=[int(i) for e in elements for i in e],
        physical_names=names,
    )
    devsim.add_gmsh_region(
        mesh="cells", gmsh_name="bulk", region="bulk", material="Silicon"
    )
    for name in names[1:]:
        devsim.add_gmsh_contact(
            mesh="cells", gmsh_name=name, region="bulk", name=name, material="metal"
        )
    devsim.finalize_mesh(mesh="cells")
    devsim.create_device(mesh="cells", device="cells")
    if dimension == 3:
        _tetrahedral_quadrature(**MESH, doping=None)


def _bricks(shape):
    """The numbers of the nodes of the triangles or tetrahedra into which the diagonals cut a grid of this shape."""
    return np.array(
        [
            [
                np.ravel_multi_index(node, shape)
                for node in np.cumsum([np.array(corner), *steps], axis=0)
            ]
            for corner in np.ndindex(tuple(n - 1 for n in shape))
            for steps in itertools.permutations(np.eye(len(shape), dtype=int))
        ]
    )


def _materials(donors, acceptors):
    """The doping [cm^-3] and parameters of silicon at 300 K."""
    for name, values in (("Donors", donors), ("Acceptors", acceptors)):
        devsim.node_solution(**MESH, name=name)
        _set(name, values)
    devsim.node_model(**MESH, name="NetDoping", equation="Donors-Acceptors")
    for name in ("Donors", "Acceptors", "NetDoping"):
        devsim.edge_from_node_model(**MESH, node_model=name)
    create_parameter(SimpleNamespace(device_dict={"temperature": 300.0}), **MESH)


def _equations():
    paras = {"weightfield": False}
    initial.PotentialOnlyInitialSolution(**MESH, paras=paras, circuit_contacts="none")
    if devsim.get_contact_list(device="cells"):
        devsim.solve(
            type="dc", absolute_error=1.0, relative_error=1e-10, maximum_iterations=60
        )
    initial.DriftDiffusionInitialSolution(
        **MESH, paras=paras, impact_model="vanOverstraeten"
    )


def _depths():
    """Positions through the junction in cm, finest where its field is highest."""
    ends = np.array([FIRST, N_END, 1.5, P_START, LAST]) * UM
    return np.unique(
        np.concatenate(
            [
                np.linspace(a, b, 1 + round((b - a) / (width * UM)))
                for a, b, width in zip(ends, ends[1:], (0.05, 0.02, 0.05, 0.05))
            ]
        )
    )


def _line(depths):
    devsim.create_1d_mesh(mesh="cells")
    for number, depth in enumerate(depths):
        devsim.add_1d_mesh_line(
            mesh="cells", pos=float(depth), ps=1.0, tag=f"t{number}"
        )
    for name, tag in (("contact1", "t0"), ("contact2", f"t{len(depths) - 1}")):
        devsim.add_1d_contact(mesh="cells", name=name, tag=tag, material="metal")
    devsim.add_1d_region(
        mesh="cells",
        material="Silicon",
        region="bulk",
        tag1="t0",
        tag2=f"t{len(depths) - 1}",
    )
    devsim.finalize_mesh(mesh="cells")
    devsim.create_device(mesh="cells", device="cells")


def _breakdown(depth, step):
    """The reverse bias in V at which the current goes to infinity, from RASER's own ramp in steps of at most `step`.
    `depth` [cm] of every node says where it is in the junction."""
    _materials(
        np.where(depth < (N_END + 1e-6) * UM, 5e17, 0.0),
        np.where(depth > (P_START - 1e-6) * UM, 5e17, 1e15),
    )
    for lifetime in ("taun", "taup"):
        devsim.set_parameter(**MESH, name=lifetime, value=1e-9)
    _equations()
    ramp = loop_section(paras={}, **MESH, solve_model=None, irradiation=False, path="")
    bias, currents = 0.0, []
    while step > 1e-3:
        trial = bias + step
        ramp.start_from_solved(trial)
        devsim.set_parameter(device="cells", name="contact1_bias", value=trial)
        try:
            solved = devsim.solve(
                type="dc",
                absolute_error=1e10,
                relative_error=1e-6,
                maximum_iterations=30,
                info=True,
            )["converged"]
        except devsim.error:
            solved = False
        current = contact_currents("cells")["contact1"]["total"] if solved else 0.0
        # above breakdown DEVSIM may stop with densities held at zero and the current reversed
        if current <= 0:
            step /= 2
            continue
        bias = trial
        ramp.keep_solved(bias)
        currents.append((bias, current))
        if current > 100 * currents[0][1]:
            break
    (before, low), (last, high) = currents[-2:]
    assert high > 100 * currents[0][1], f"no breakdown up to {last} V"
    # 1/I of the last two biases goes on to zero
    return last + (last - before) / (high / low - 1)


@pytest.mark.parametrize("dimension", [2, 3])
def test_a_plane_junction_breaks_down_at_the_bias_of_its_one_dimensional_mesh(
    dimension,
) -> None:
    depths = _depths()
    _line(depths)
    alone = _breakdown(_nodes("x"), 2.0)
    solver_section._forget_devices()

    shape = (len(depths),) + (2,) * (dimension - 1)
    points = np.zeros((math.prod(shape), 3))
    points[:, 0] = np.repeat(depths, 2 ** (dimension - 1))
    points[:, 1:dimension] = 0.05 * UM * np.array(list(np.ndindex(shape)))[:, 1:]
    side = 2 ** (dimension - 1)
    face = np.array([[0, 1]]) if dimension == 2 else np.array([[0, 1, 3], [0, 2, 3]])
    _load(points, _bricks(shape), (face, face + len(points) - side))
    assert _breakdown(points[:, 0], 2.0) == pytest.approx(alone, abs=0.05)


def test_a_coaxial_junction_breaks_down_at_the_bias_of_its_radius() -> None:
    radii = _depths()
    _line(radii)
    # couple and volumes of an edge between two cylinders, per radian and cm of length
    middle = (radii[1:] + radii[:-1]) / 2
    halves = np.concatenate([radii[:1], middle, radii[-1:]])
    for name, values in (
        ("Couple", 1 / np.log(radii[1:] / radii[:-1]) * np.diff(radii)),
        ("Inner", (middle**2 - radii[:-1] ** 2) / 2),
        ("Outer", (radii[1:] ** 2 - middle**2) / 2),
    ):
        devsim.edge_solution(**MESH, name=name)
        devsim.set_edge_values(**MESH, name=name, values=values.tolist())
    devsim.node_solution(**MESH, name="Volume")
    _set("Volume", np.diff(halves**2) / 2)
    for name, model in (
        ("edge_couple_model", "Couple"),
        ("edge_node0_volume_model", "Inner"),
        ("edge_node1_volume_model", "Outer"),
        ("node_volume_model", "Volume"),
    ):
        devsim.set_parameter(**MESH, name=name, value=model)
    alone = _breakdown(_nodes("x"), 2.0)
    solver_section._forget_devices()

    # four of 48 parts of the turn, one layer of tetrahedra with the couples of RASER's Gmsh devices
    # the last radius is pushed out: its Voronoi faces have to be positive
    radii = np.append(radii, radii[-1] + 0.6 * UM)
    shape = (len(radii), 5, 2)
    number = np.array(list(np.ndindex(shape)))
    radius, angle = radii[number[:, 0]], 2 * math.pi / 48 * number[:, 1]
    points = np.column_stack(
        [radius * np.cos(angle), radius * np.sin(angle), 0.1 * UM * number[:, 2]]
    )
    face = np.array(
        [
            [2 * k + a, 2 * k + b, 2 * k + c]
            for k in range(4)
            for a, b, c in ((0, 1, 3), (0, 2, 3))
        ]
    )
    _load(points, _bricks(shape), (face, face + len(points) - 10))
    assert _breakdown(radius, 2.0) == pytest.approx(alone, rel=0.01)


SIDE, PARTS, FIELD, DENSITY = 1e-7, 4, 3e5, 1e10  # cm, bricks along a side, V/cm, cm^-3


def _bricks_of_silicon(dimension, side):
    """The nodes of a square or cube of bricks cut along their diagonals, with the equations of lightly doped silicon."""
    shape = (PARTS + 1,) * dimension
    position = np.zeros((math.prod(shape), 3))
    position[:, :dimension] = np.array(list(np.ndindex(shape))) * side / PARTS
    _load(position, _bricks(shape))
    _materials(1e14, 0.0)
    _equations()
    return np.column_stack([_nodes(axis) for axis in "xyz"])[:, :dimension]


@pytest.fixture(params=[2, 3], ids=["triangles", "tetrahedra"])
def points(request):
    return _bricks_of_silicon(request.param, SIDE)


def _constant_mobility():
    """The mobility at the whole field on every edge; returns that of electrons and their ionization coefficient."""
    silicon = Material("Si", avalanche_model="vanOverstraeten")
    for carrier, charge in (("Electron", -1), ("Hole", 1)):
        devsim.edge_model(
            **MESH,
            name=f"{carrier}Mobility",
            equation=repr(float(silicon.cal_mobility(300.0, 1e14, charge, FIELD))),
        )
        for end in ("@n0", "@n1"):
            devsim.edge_model(
                **MESH, name=f"{carrier}Mobility:Potential{end}", equation="0"
            )
    return silicon.cal_mobility(300.0, 1e14, -1, FIELD), silicon.cal_coefficient(
        FIELD, -1, 300.0
    )


def _generated():
    """The charge the avalanche term puts into the electron equation of the whole mesh [C/s]."""
    residual = -np.array(_system()["rhs"])[_rows("Electrons")].sum()
    volume = _nodes(devsim.get_parameter(**MESH, name="node_volume_model"))
    return residual - (_nodes("ElectronGeneration") * volume).sum()


@pytest.mark.parametrize("direction", [(1, 0, 0), (2, 1, 0), (1, 1, 1)])
def test_a_uniform_current_along_the_field_generates_alpha_times_itself(
    points, direction
) -> None:
    along = np.array(direction[: points.shape[1]]) / np.linalg.norm(
        direction[: points.shape[1]]
    )
    mobility, alpha = _constant_mobility()
    _set("Potential", -FIELD * points @ along)
    _set("Electrons", DENSITY)
    _set("Holes", 1e-30)
    exact = (
        alpha
        * ELEMENTARY_CHARGE_C
        * mobility
        * DENSITY
        * FIELD
        * SIDE ** points.shape[1]
    )
    assert _generated() == pytest.approx(exact, rel=1e-3, abs=0)


@pytest.mark.parametrize("fall", [(1, -1, 0), (-1, -1, 0)], ids=["across", "against"])
def test_a_current_across_or_against_the_field_generates_nothing(points, fall) -> None:
    # the field along one diagonal of the bricks; the quasi-Fermi potential falls along `fall`
    mobility, alpha = _constant_mobility()
    dimension = points.shape[1]
    field = FIELD * np.array([1, 1, 0])[:dimension] / 2**0.5
    slope = FIELD / 3 * np.array(fall)[:dimension] / 2**0.5
    growth = (slope - field) / devsim.get_parameter(**MESH, name="Volt_thermal")
    _set("Potential", -points @ field)
    _set("Electrons", DENSITY * np.exp(points @ growth))
    _set("Holes", 1e-30)
    carriers = DENSITY * math.prod(
        np.expm1(g * SIDE) / g if g else SIDE for g in growth
    )
    along = alpha * ELEMENTARY_CHARGE_C * mobility * carriers * np.linalg.norm(slope)
    assert abs(_generated()) < 0.01 * along


@pytest.mark.parametrize("dimension", [2, 3], ids=["triangles", "tetrahedra"])
def test_the_jacobian_of_the_avalanche_term_is_its_slope(dimension) -> None:
    # bricks of 0.1 um: in smaller ones the currents hide the avalanche term
    side = PARTS * 0.1 * UM
    points = _bricks_of_silicon(dimension, side)
    dice = np.random.default_rng(3)
    state = {
        "Potential": -FIELD * points @ [0.8, 0.5, 0.3][:dimension]
        + 0.02 * FIELD * side * dice.random(len(points)),
        "Electrons": 1e14 * (1 + dice.random(len(points))),
        "Holes": 3e13 * (1 + dice.random(len(points))),
    }
    steps = {"Potential": 1e-4, "Electrons": 1e10, "Holes": 1e10}
    node = len(points) // 2

    def columns():
        """The slopes of the continuity equations in each variable at `node`: of the matrix, and measured."""
        for name, values in state.items():
            _set(name, values)
        system = _system()
        rows = _rows("Electrons") + _rows("Holes")
        found = {}
        for name, step in steps.items():
            column = _rows(name)[node]
            part = slice(system["ap"][column], system["ap"][column + 1])
            slope = np.zeros(len(system["rhs"]))
            slope[system["ai"][part]] = system["av"][part]
            ends = []
            for sign in (1, -1):
                values = state[name].copy()
                values[node] += sign * step
                _set(name, values)
                ends.append(-np.array(_system()["rhs"]))
            _set(name, state[name])
            found[name] = np.array([slope, (ends[0] - ends[1]) / (2 * step)])[:, rows]
        return found

    whole = columns()
    physics_drift_diffusion.CreateECE(
        **MESH, mu_n="ElectronMobility", impact_ionization=None
    )
    physics_drift_diffusion.CreateHCE(
        **MESH, mu_p="HoleMobility", impact_ionization=None
    )
    currents = columns()
    for name in steps:
        slope, measured = whole[name] - currents[name]
        assert np.abs(slope - measured).max() < 1e-3 * np.abs(measured).max(), name
