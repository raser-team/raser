"""The capacitance of a silicon diode without defects that the bias does not
deplete, three ways: the weighting field, the small-signal solve at
frequencies around the relaxation of the undepleted bulk, and the network of
W. Riegler, NIM A 940 (2019) 453, eq. 50, with the depleted width and the
resistance of the undepleted bulk taken from the DC field and the doping."""

from __future__ import annotations

import copy
import json
import pickle
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from raser.core.device.build_device import device_file
from raser.core.field.assets import field_pickle_path
from raser.core.field.circuit_parameters import VACUUM_PERMITTIVITY_F_CM
from raser.core.model.material import RELATIVE_PERMITTIVITY, Material

pytestmark = pytest.mark.devsim

NAME = "HPK-Si-PiN"
# The doping of HPK-Si-PiN.json: n++ down to 1 um, 5e12 cm^-3 of acceptors
# down to 50 um, p++ below.
JUNCTION_CM = 1e-4
BACK_CM = 50e-4
ACCEPTORS_CM3 = 5e12
ELEMENTARY_CHARGE_C = 1.602176634e-19
PERMITTIVITY_F_CM = VACUUM_PERMITTIVITY_F_CM * RELATIVE_PERMITTIVITY["Si"]
THICKNESS_CM = BACK_CM - JUNCTION_CM
UNDEPLETED_V = (2.0, 4.0)
DEPLETED_V = 20.0
# omega b: below, at and above the relaxation of the undepleted bulk
TURNS = (0.03, 1.0, 30.0)


def depletion_edge(x: np.ndarray, potential: np.ndarray) -> float:
    """Where the field of the depleted bulk, a line in x, falls to zero [cm]:
    the line through the field between a quarter and three quarters of the way
    from the junction to where the field is half its largest."""
    field = -np.diff(potential) / np.diff(x)
    middle = 0.5 * (x[1:] + x[:-1])
    bulk = (middle > JUNCTION_CM + 1e-4) & (middle < BACK_CM)
    strength = np.abs(field[bulk])
    half = middle[bulk][np.flatnonzero(strength < 0.5 * strength.max())[0]]
    fitted = (middle > JUNCTION_CM + 0.25 * (half - JUNCTION_CM)) & (
        middle < JUNCTION_CM + 0.75 * (half - JUNCTION_CM)
    )
    slope, at_zero = np.polyfit(middle[fitted], field[fitted], 1)
    return float(-at_zero / slope)


def undepleted_conductivity(
    x: np.ndarray, holes: np.ndarray, edge: float, mobility: float
) -> tuple[np.ndarray, np.ndarray]:
    """Places [cm] from the depletion edge to the p++ and the conductivity
    [S/cm] of the holes of the DC solution there."""
    places = np.linspace(edge, BACK_CM, 4001)
    density = np.exp(np.interp(places, x, np.log(holes)))
    return places, ELEMENTARY_CHARGE_C * mobility * density


def integral(values: np.ndarray, places: np.ndarray) -> Any:
    return np.sum(0.5 * (values[1:] + values[:-1]) * np.diff(places))


def riegler(omega: float, c_dep: float, r_und: float, c_und: float) -> SimpleNamespace:
    """C_p, C_s [F/cm^2] and G_p [S/cm^2] at the port of c_dep in series with
    r_und parallel to c_und."""
    a = r_und * c_und
    b = r_und * (c_und + c_dep)
    c_infinity = c_dep * c_und / (c_dep + c_und)
    return SimpleNamespace(
        c_p=c_infinity + (c_dep - c_infinity) / (1 + (omega * b) ** 2),
        c_s=c_dep * (1 + (omega * a) ** 2) / (1 + omega**2 * a * b),
        g_p=omega**2 * c_dep * (b - a) / (1 + (omega * b) ** 2),
    )


def port(omega: float, admittance: complex) -> SimpleNamespace:
    """C_p, C_s [F/cm^2] and G_p [S/cm^2] of an admittance [S/cm^2]."""
    return SimpleNamespace(
        c_p=admittance.imag / omega,
        c_s=-1 / (omega * (1 / admittance).imag),
        g_p=admittance.real,
    )


def _sorted(folder: Path, name: str, voltage: float) -> tuple[np.ndarray, np.ndarray]:
    with open(field_pickle_path(folder, name, voltage), "rb") as stream:
        stored = pickle.load(stream)
    x = np.asarray(stored["points"], dtype=float).ravel()
    order = np.argsort(x)
    return x[order], np.asarray(stored["values"], dtype=float)[order]


def solve(
    folder: Path, turns: tuple[float, ...] = TURNS
) -> dict[float, SimpleNamespace]:
    """HPK-Si-PiN solved to 20 V; at 2 V, 4 V and 20 V its weighting field,
    what its DC solution gives the network of Riegler, and its small-signal
    admittance at omega b = `turns`, b from the doping; the frequencies of
    20 V are those of 4 V."""
    import devsim

    from raser.core.device.build_device import Detector
    from raser.core.field import saved_point, solver_section

    solver = copy.deepcopy(solver_section.SOLVER)
    solver["saved_voltage_interval"] = 2.0
    kwargs = {
        "target": NAME, "cv": False, "noise": False, "irradiation_flux": None,
        "_field_directory": str(folder), "solver": solver,
    }  # fmt: skip
    solver_section._forget_devices()
    solver_section.main({**kwargs, "wf": False, "bias": DEPLETED_V})
    # the low-field hole mobility of the device's Material at the bulk doping,
    # as the solver takes it at each node of the undepleted bulk
    device = Detector(NAME)
    mobility = Material(device.material, mobility_model=device.mobility_model).cal_mobility(
        device.temperature, -ACCEPTORS_CM3, 1, 0.0
    )
    resistivity = 1 / (ELEMENTARY_CHARGE_C * mobility * ACCEPTORS_CM3)
    points = {}
    frequencies: list[float] = []
    for voltage in (*UNDEPLETED_V, DEPLETED_V):
        solver_section._forget_devices()
        solver_section.main({**kwargs, "wf": True, "bias": voltage})
        solver_section._empty_devsim()
        stored = json.loads(
            field_pickle_path(folder / "weightingfield" / "top", "Capacitance", voltage)
            .with_suffix(".json")
            .read_text()
        )
        point = SimpleNamespace(folder=folder, weighting=stored, c_wf=stored["total"])
        if voltage != DEPLETED_V:
            x, potential = _sorted(folder, "Potential", voltage)
            _, holes = _sorted(folder, "Holes", voltage)
            edge = depletion_edge(x, potential)
            point.width = edge - JUNCTION_CM
            point.places, point.conductivity = undepleted_conductivity(
                x, holes, edge, mobility
            )
            point.r_und = float(integral(1 / point.conductivity, point.places))
            point.c_und = PERMITTIVITY_F_CM / (BACK_CM - edge)
            b = PERMITTIVITY_F_CM * resistivity * THICKNESS_CM / point.width
            frequencies = [turn / (2 * np.pi * b) for turn in turns]
        point.frequencies = frequencies
        point.admittance = []
        for frequency in frequencies:
            at = copy.deepcopy(solver)
            at["ac"]["frequency"] = frequency
            solver_section._forget_devices()
            specific_pf, _ = saved_point.capacitance(
                Detector(NAME), folder, voltage, at
            )
            # G_p = Re(-I / V_ac), of the complex current of the source and
            # the complex excitation it holds, as the capacitance is Im of it
            current = complex(
                devsim.get_circuit_node_value(node="V1.I", solution="ssac_real"),
                devsim.get_circuit_node_value(node="V1.I", solution="ssac_imag"),
            )
            excitation = complex(at["ac"]["real"], at["ac"]["imaginary"])
            conductance = (-current / excitation).real
            point.admittance.append(
                complex(conductance, 2 * np.pi * frequency * 1e-12 * specific_pf)
            )
        points[voltage] = point
    solver_section._forget_devices()
    return points


@pytest.fixture(scope="module")
def diode(tmp_path_factory: pytest.TempPathFactory) -> dict[float, SimpleNamespace]:
    return solve(tmp_path_factory.mktemp("field"))


@pytest.mark.parametrize("voltage", UNDEPLETED_V)
def test_weighting_capacitance_below_depletion_is_that_of_the_depleted_width_of_the_dc_field(
    diode: dict[float, SimpleNamespace], voltage: float
) -> None:
    point = diode[voltage]

    assert 0.3 * THICKNESS_CM < point.width < 0.8 * THICKNESS_CM
    assert point.weighting["unit"] == "F/cm^2"
    # the conductive part starts where half of the holes are left, a Debye
    # length (1.8 um) or so inside the edge the field extrapolates to
    assert point.c_wf == pytest.approx(PERMITTIVITY_F_CM / point.width, rel=0.03, abs=0)


@pytest.mark.parametrize("voltage", UNDEPLETED_V)
def test_weighting_capacitance_below_depletion_is_the_small_signal_one_at_low_frequency(
    diode: dict[float, SimpleNamespace], voltage: float
) -> None:
    point = diode[voltage]
    omega = 2 * np.pi * point.frequencies[0]

    assert port(omega, point.admittance[0]).c_p == pytest.approx(
        point.c_wf, rel=0.01, abs=0
    )


@pytest.mark.parametrize("turn", range(len(TURNS)))
@pytest.mark.parametrize("voltage", UNDEPLETED_V)
def test_small_signal_capacitances_below_depletion_follow_the_network_of_riegler(
    diode: dict[float, SimpleNamespace], voltage: float, turn: int
) -> None:
    point = diode[voltage]
    omega = 2 * np.pi * point.frequencies[turn]
    solved = port(omega, point.admittance[turn])
    network = riegler(omega, PERMITTIVITY_F_CM / point.width, point.r_und, point.c_und)

    # C_p falls from C_dep to that of the full thickness, eps / d
    assert solved.c_p == pytest.approx(network.c_p, rel=0.04, abs=0)
    assert solved.c_s == pytest.approx(network.c_s, rel=0.04, abs=0)
    if TURNS[turn] > 10:
        full = PERMITTIVITY_F_CM / THICKNESS_CM
        assert solved.c_p == pytest.approx(full, rel=0.03, abs=0)
        assert solved.c_p < 0.8 * point.c_wf


@pytest.mark.parametrize("turn", [0, 1])
@pytest.mark.parametrize("voltage", UNDEPLETED_V)
def test_small_signal_conductance_up_to_the_relaxation_is_that_of_the_undepleted_resistance(
    diode: dict[float, SimpleNamespace], voltage: float, turn: int
) -> None:
    point = diode[voltage]
    omega = 2 * np.pi * point.frequencies[turn]
    network = riegler(omega, PERMITTIVITY_F_CM / point.width, point.r_und, point.c_und)

    # at omega b << 1 it is omega^2 C_dep^2 R_und
    assert port(omega, point.admittance[turn]).g_p == pytest.approx(
        network.g_p, rel=0.12, abs=0
    )


@pytest.mark.parametrize("voltage", UNDEPLETED_V)
def test_small_signal_conductance_above_the_relaxation_is_that_of_the_conductivity_profile(
    diode: dict[float, SimpleNamespace], voltage: float
) -> None:
    # The holes that the p++ spills into the bulk relax faster than the bulk:
    # one R parallel to C has less loss there than the layers in series.
    point = diode[voltage]
    omega = 2 * np.pi * point.frequencies[-1]
    c_dep = PERMITTIVITY_F_CM / point.width
    layers = integral(
        1 / (point.conductivity + 1j * omega * PERMITTIVITY_F_CM), point.places
    )
    in_series = 1 / (1 / (1j * omega * c_dep) + layers)
    solved = port(omega, point.admittance[-1])

    assert solved.g_p == pytest.approx(in_series.real, rel=0.1, abs=0)
    assert solved.g_p > 1.2 * riegler(omega, c_dep, point.r_und, point.c_und).g_p


def test_depleted_diode_has_the_capacitance_of_its_thickness_at_every_frequency(
    diode: dict[float, SimpleNamespace],
) -> None:
    point = diode[DEPLETED_V]
    full = PERMITTIVITY_F_CM / THICKNESS_CM

    assert point.c_wf == pytest.approx(full, rel=0.02, abs=0)
    for frequency, admittance in zip(point.frequencies, point.admittance, strict=True):
        solved = port(2 * np.pi * frequency, admittance)
        assert solved.c_p == pytest.approx(full, rel=0.02, abs=0)
        assert solved.c_s == pytest.approx(full, rel=0.02, abs=0)


def _in_micrometres(folder: Path, voltage: float) -> np.ndarray:
    """The mesh of HPK-Si-PiN built again in um as the device "tcad", as an
    imported TCAD solution has it; returns the conductive nodes of the field
    in `folder` at `voltage` on its nodes."""
    import devsim

    lines = json.loads(device_file(NAME).read_text(encoding="utf-8"))["mesh"][
        "1D_mesh"
    ]["mesh_line"]
    devsim.create_1d_mesh(mesh="tcad")
    for line in lines:
        devsim.add_1d_mesh_line(
            mesh="tcad", pos=1e4 * line["pos"], ps=1e4 * line["ps"], tag=line["tag"]
        )
    for name in ("top", "bot"):
        devsim.add_1d_contact(mesh="tcad", name=name, tag=name, material="metal")
    devsim.add_1d_region(
        mesh="tcad", material="Silicon", region="bulk", tag1="top", tag2="bot"
    )
    devsim.finalize_mesh(mesh="tcad")
    devsim.create_device(mesh="tcad", device="tcad")
    x_um = np.array(
        devsim.get_node_model_values(device="tcad", region="bulk", name="x")
    )
    x_cm, is_conductive = _sorted(folder, "Conductive", voltage)
    order = np.argsort(x_um)
    assert x_um[order] == pytest.approx(1e4 * x_cm, rel=1e-9, abs=1e-9)
    flags = np.empty(len(x_um))
    flags[order] = is_conductive
    return flags


@pytest.mark.parametrize("voltage", UNDEPLETED_V)
def test_charge_on_the_contact_and_flux_out_of_the_conductor_give_one_capacitance(
    diode: dict[float, SimpleNamespace], voltage: float
) -> None:
    # solver_section.capacitances reads the charge devsim integrates on the
    # contact, through the edges of the undepleted bulk made 1e10 times
    # stiffer; tcad.capacitances integrates the flux out of the conductor that
    # the contact and that bulk make.
    import devsim

    from raser.core.field import tcad

    try:
        is_conductive = _in_micrometres(diode[voltage].folder, voltage)
        held_by = tcad.set_up_weighting("tcad", 1, {"bulk": is_conductive})
        tcad.solve_weighting("tcad", held_by, "top")
        out_of_conductor = tcad.capacitances("tcad", 1, held_by, "top")
    finally:
        devsim.reset_devsim()

    on_contact = diode[voltage].weighting["to"]
    assert set(out_of_conductor) == set(on_contact) == {"bot"}
    assert out_of_conductor["bot"] == pytest.approx(on_contact["bot"], rel=1e-3, abs=0)
    assert out_of_conductor["bot"] > 1.3 * PERMITTIVITY_F_CM / THICKNESS_CM


STRIPS = "SiC_DC-RSD_strip"
STRIPS_V = 100.0


def _strip_contact(name: str, low_um: float, high_um: float) -> dict:
    return {
        "name": name, "material": "metal", "region": STRIPS,
        "xl": 0, "xh": 0, "yl": low_um * 1e-4, "yh": high_um * 1e-4, "bloat": 1e-10,
    }  # fmt: skip


def _strips(folder: Path) -> dict:
    """SiC_DC-RSD_strip with its resistive layer replaced by three metal strips
    60 um wide at a pitch of 120 um, each a contact of its own."""
    content = json.loads(device_file(STRIPS).read_text(encoding="utf-8"))
    del content["resistive_layer"]
    names = ("top1", "top2", "top3")
    content.update(
        {
            "p_x": 120,
            "read_ele_num": 3,
            "read_out_contact": [
                {"x_span": 0, "y_span": 0, "name": name} for name in names
            ],
        }
    )
    mesh = content["mesh"]["2D_mesh"]
    (bot,) = (contact for contact in mesh["contact"] if contact["name"] == "bot")
    mesh["contact"] = [
        *(
            _strip_contact(name, 60 + 120 * k, 120 + 120 * k)
            for k, name in enumerate(names)
        ),
        bot,
    ]
    return {
        "target": STRIPS, "cv": False, "wf": True, "noise": False, "irradiation_flux": None,
        "bias": STRIPS_V, "_files": {"device": content}, "_field_directory": folder,
    }  # fmt: skip


def test_strips_over_an_undepleted_layer_have_the_same_capacitances_by_charge_and_by_flux(
    tmp_path: Path,
) -> None:
    # 65 um of silicon carbide whose lower part, from about 40 um down to the
    # back plane, is conductive: the strips see the back plane 40 um away.
    import devsim

    from raser.core.field import solver_section, tcad

    electrodes = ("top1", "top2", "top3", "bot")
    try:
        solver_section.build(_strips(tmp_path), write=False)
        x, y = (
            np.array(
                devsim.get_node_model_values(device=STRIPS, region=STRIPS, name=axis)
            )
            for axis in "xy"
        )
        triangles = devsim.get_element_node_list(device=STRIPS, region=STRIPS)
        on_electrode = {
            name: devsim.get_element_node_list(
                device=STRIPS, region=STRIPS, contact=name
            )
            for name in electrodes
        }
        depths = np.unique(x)
        below = np.searchsorted(depths, 40e-4)
        surface = 0.5 * (depths[below - 1] + depths[below])  # between two rows of nodes
        for name, voltage, values in (
            ("Conductive", STRIPS_V, (x > surface).astype(float)),
            ("NetDoping", 0, np.zeros(len(x))),
        ):
            with open(field_pickle_path(tmp_path, name, voltage), "wb") as stream:
                pickle.dump(
                    {
                        "values": values,
                        "points": np.column_stack([x, y]),
                        "metadata": {"voltage": voltage, "dimension": 2},
                    },
                    stream,
                )
        solver_section._empty_devsim()
        solver_section.main(_strips(tmp_path))
        solver_section._empty_devsim()

        names = ["bulk", *electrodes]
        elements: list[int] = []
        for triangle in triangles:
            elements.extend([2, 0, *triangle])
        for name in electrodes:
            for edge in on_electrode[name]:
                elements.extend([1, names.index(name), *edge])
        devsim.create_gmsh_mesh(
            mesh="tcad",
            coordinates=np.column_stack([1e4 * x, 1e4 * y, np.zeros(len(x))])
            .ravel()
            .tolist(),
            physical_names=names,
            elements=elements,
        )
        devsim.add_gmsh_region(
            mesh="tcad", gmsh_name="bulk", region="bulk", material="SiliconCarbide"
        )
        for name in electrodes:
            devsim.add_gmsh_contact(
                mesh="tcad", gmsh_name=name, name=name, region="bulk", material="metal"
            )
        devsim.finalize_mesh(mesh="tcad")
        devsim.create_device(mesh="tcad", device="tcad")
        depth_um = np.array(
            devsim.get_node_model_values(device="tcad", region="bulk", name="x")
        )
        held_by = tcad.set_up_weighting(
            "tcad", 2, {"bulk": (depth_um > 1e4 * surface).astype(float)}
        )
        out_of_conductor = {}
        for name in ("top1", "top2"):
            tcad.solve_weighting("tcad", held_by, name)
            out_of_conductor[name] = tcad.capacitances("tcad", 2, held_by, name)
    finally:
        solver_section._empty_devsim()

    for name in ("top1", "top2"):
        on_contact = json.loads(
            field_pickle_path(
                tmp_path / "weightingfield" / name, "Capacitance", STRIPS_V
            )
            .with_suffix(".json")
            .read_text()
        )["to"]
        assert (
            set(out_of_conductor[name]) == set(on_contact) == set(electrodes) - {name}
        )
        for other, capacitance in on_contact.items():
            assert out_of_conductor[name][other] == pytest.approx(
                capacitance, rel=2e-3, abs=0
            )
    # a strip 60 um wide, 40 um above the conductive layer
    plate = VACUUM_PERMITTIVITY_F_CM * RELATIVE_PERMITTIVITY["SiC"] * 60e-4 / surface
    assert plate < out_of_conductor["top2"]["bot"] < 2 * plate
