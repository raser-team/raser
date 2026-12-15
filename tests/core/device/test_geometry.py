import math
from types import SimpleNamespace

import pytest

from raser.core.device.build_device import Detector
from raser.core.device.geometry import (
    OutsideSection,
    Placement,
    Repeat,
    electrode_names,
    electrode_under,
    physical_electrodes,
)
from raser.core.field.circuit_parameters import device_grid, device_row


def test_a_mirrored_section_runs_backwards_and_flips_only_the_normal_field() -> None:
    # a section of depth and x, its x = 30 um node column placed at x = 100 um
    placement = Placement(
        ("z", "x"),
        reference_um=(100.0, 0.0, 0.0),
        origin_cm=(0.0, 30e-4),
        mirrored=("x",),
    )
    # 4 um beyond the reference in the device is 4 um before it in the section
    assert placement.to_section(104.0, 7.0, 12.0) == pytest.approx(
        (12e-4, 26e-4), rel=1e-12, abs=0
    )
    # along the node columns: 5 into the depth, 3 along the section's x
    assert placement.to_device_vector((5.0, 3.0)) == (-3.0, 0.0, 5.0)


def test_points_a_pitch_apart_read_the_same_node_of_a_repeating_section() -> None:
    # cells 75.5 um wide from x = 10 um; the mesh cell used starts at 0
    placement = Placement(
        ("z", "x"), repeats=(Repeat("x", 10e-4, 75.5e-4, 0.0),)
    )
    first = placement.to_section(44.25, 0.0, 12.25)
    second = placement.to_section(44.25 + 75.5, 0.0, 12.25)
    assert first == pytest.approx((12.25e-4, 34.25e-4), rel=1e-12, abs=0)
    assert second == pytest.approx(first, rel=1e-12, abs=0)
    # a weighting potential is asked for where the point is, not in the cell
    unfolded = placement.section_cm(119.75e-4, 0.0, 12.25e-4, repeat=False)
    assert unfolded == pytest.approx((12.25e-4, 119.75e-4), rel=1e-12, abs=0)


def test_a_point_outside_the_range_of_a_placement_is_named() -> None:
    placement = Placement(("z", "x"), valid_um=(("x", 0.0, 100.0),))
    assert placement.to_section(100.0, 0.0, 1.0) == pytest.approx(
        (1e-4, 100e-4), rel=1e-12, abs=0
    )
    with pytest.raises(OutsideSection, match=r"x, y, z = 101, 2, 1 um .* along x"):
        placement.to_section(101.0, 2.0, 1.0)


@pytest.mark.parametrize("edge, toward", [(48320.0, -math.inf), (48471.0, math.inf)])
def test_an_edge_reached_by_rounding_is_inside_the_range(edge: float, toward: float) -> None:
    placement = Placement(("x",), valid_um=(("x", 48320.0, 48471.0),))
    adjacent = math.nextafter(edge, toward)
    assert placement.to_section(adjacent, 24000.0, 12.25) == (adjacent / 1e4,)
    with pytest.raises(OutsideSection):
        placement.to_section(math.nextafter(adjacent, toward), 24000.0, 12.25)
    with pytest.raises(OutsideSection, match="x, y, z = 48500"):
        placement.to_section(48500.0, 24000.0, 12.25)


def test_a_repeating_axis_takes_no_mirror_of_its_own() -> None:
    with pytest.raises(ValueError, match="repeats along x"):
        Placement(("z", "x"), mirrored=("x",), repeats=(Repeat("x", 0.0, 1e-3, 0.0),))


def test_a_missing_component_is_not_taken_as_zero() -> None:
    placement = Placement(("z", "x"))
    with pytest.raises(ValueError, match="has 2 components, not 1"):
        placement.to_device_vector((5.0,))
    with pytest.raises(ValueError, match="needs x, y and z"):
        Placement(("z", "x"), reference_um=(100.0, 0.0))


@pytest.mark.parametrize("pitch_cm", [0.0, -75.5e-4, float("nan"), float("inf")])
def test_a_period_is_a_positive_length(pitch_cm: float) -> None:
    with pytest.raises(ValueError, match="period along x is a positive length"):
        Placement(("z", "x"), repeats=(Repeat("x", 0.0, pitch_cm, 0.0),))


def test_physical_electrodes_sit_where_a_deposit_finds_them() -> None:
    device = SimpleNamespace(
        read_out_contact=[{"name": "top"}],
        read_ele_num=6,
        l_x=100.0,
        l_y=70.0,
        p_x=20.0,
        p_y=30.0,
        x_ele_num=3,
        y_ele_num=2,
    )
    electrodes = physical_electrodes(device)
    assert [electrode.output for electrode in electrodes] == [
        f"top{number}" for number in range(1, 7)
    ]
    # the array is centred: 20 um margin along x, 5 um along y
    assert (electrodes[0].cell_x, electrodes[0].cell_y) == ((20.0, 40.0), (5.0, 35.0))
    assert (electrodes[3].cell_x, electrodes[3].cell_y) == ((40.0, 60.0), (35.0, 65.0))
    # no mesh says how far the electrodes reach inside their cells
    assert (electrodes[0].extent_x, electrodes[0].extent_y, electrodes[0].extent_of) == (None, None, None)
    for number, electrode in enumerate(electrodes):
        i, j = electrode_under(sum(electrode.cell_x) / 2, sum(electrode.cell_y) / 2, device)
        assert i * device.y_ele_num + j == number


def test_the_cell_of_a_strip_is_wider_than_the_contact_the_field_is_solved_with() -> None:
    strip = physical_electrodes(Detector("ITk-Si-strip"))[640]  # top641

    assert strip.cell_x == (48320.0, 48395.5)
    # the mesh puts the contact 29.75 to 45.75 um into each cell
    assert strip.extent_x == pytest.approx((48349.75, 48365.75), rel=1e-12, abs=0)
    assert (strip.extent_y, strip.extent_of) == (None, "contact window")


def test_a_mesh_the_device_is_not_solved_on_gives_no_contact_window() -> None:
    device = Detector("NJU-PiN")  # solved in one dimension, with a 2D mesh beside
    device.mesh["2D_mesh"]["contact"][0].update(yl=0.03, yh=0.04)

    electrode = physical_electrodes(device)[0]

    assert (electrode.extent_x, electrode.extent_of) == (None, None)


def test_a_listed_electrode_is_in_the_cell_of_its_contact_whatever_its_place() -> None:
    device = Detector("X1")
    first, second, *rest = device.read_out_contact
    device.read_out_contact = [second, first, *rest]

    swapped = physical_electrodes(device)[0]

    assert swapped.name == "C06"  # the order of the currents is the one listed
    assert swapped.cell_x == pytest.approx((381.0, 457.2), rel=1e-12, abs=0)
    assert swapped.extent_x == pytest.approx((410.1, 428.1), rel=1e-12, abs=0)


def _contact(device: Detector, name: str) -> dict:
    return next(c for c in device.mesh["2D_mesh"]["contact"] if c["name"] == name)


def _swap_and_drop_the_window_of_c05(device: Detector) -> None:
    first, second, *rest = device.read_out_contact
    device.read_out_contact = [second, first, *rest]
    window = _contact(device, "C05")
    del window["yl"], window["yh"]


def _read_out_t01_for_c05(device: Detector) -> None:
    device.read_out_contact[0] = {"name": "T01"}


def _turn_the_window_of_c05_upside_down(device: Detector) -> None:
    _contact(device, "C05").update(yl=0.046, yh=0.029)


@pytest.mark.parametrize(
    "change, message",
    [
        # C06 by its window and C05, listed second without one, both in cell 1
        (
            _swap_and_drop_the_window_of_c05,
            r"C06 by its contact window and C05 by its place in read_out_contact "
            r"are both in cell 1 of X1",
        ),
        # a guard strip four cells before the first read-out strip
        (
            _read_out_t01_for_c05,
            r"T01 by its contact window is in cell -4, outside the 32 cells of X1 along x",
        ),
        (
            _turn_the_window_of_c05_upside_down,
            r"the contact window of C05 in X1 has its yl above its yh",
        ),
    ],
)
def test_a_listed_electrode_that_has_no_cell_of_its_own_is_named(
    change, message: str
) -> None:
    device = Detector("X1")
    change(device)

    with pytest.raises(ValueError, match=message):
        physical_electrodes(device)


def test_the_metal_of_a_resistive_layer_is_its_pads_not_its_rc_nodes() -> None:
    device = Detector("LBNL-SiC-AC-LGAD")  # 20 x 20 RC nodes 50 um apart, 4 pads

    pads = physical_electrodes(device)

    assert [pad.output for pad in pads] == ["pad1", "pad2", "pad3", "pad4"]
    # 100 um pads at a pitch of 500 um
    assert (pads[0].extent_x, pads[0].extent_y) == ((200.0, 300.0), (200.0, 300.0))
    assert (pads[2].extent_x, pads[2].extent_y) == ((700.0, 800.0), (700.0, 800.0))
    assert {(pad.extent_of, pad.cell_x, pad.cell_y) for pad in pads} == {("pad", None, None)}
    assert len(electrode_names(device.read_out_contact, device.read_ele_num)) == 400


def test_a_strip_on_a_resistive_layer_runs_the_length_of_the_device() -> None:
    strips = physical_electrodes(Detector("SiC_DC-RSD_strip"))

    assert [strip.name for strip in strips] == ["top1", "top2", "top3"]
    # RC nodes 3 to 5 of 20 um, over the whole 420 um
    assert (strips[0].extent_x, strips[0].extent_y) == ((60.0, 120.0), (0.0, 420.0))
    assert strips[0].extent_of == "strip"


@pytest.mark.parametrize(
    ("span", "message"),
    [
        ([19, 20, 4, 5], r"pad pad1 of LBNL-SiC-AC-LGAD covers RC nodes 19 to 20 by 4 to 5, outside the 20 by 20 RC nodes"),
        ([-1, 0, 4, 5], r"pad pad1 of LBNL-SiC-AC-LGAD covers RC nodes -1 to 0 by 4 to 5, outside the 20 by 20 RC nodes"),
        ([4, 5, 19, 20], r"pad pad1 of LBNL-SiC-AC-LGAD covers RC nodes 4 to 5 by 19 to 20, outside the 20 by 20 RC nodes"),
        ([4, 5, -1, 0], r"pad pad1 of LBNL-SiC-AC-LGAD covers RC nodes 4 to 5 by -1 to 0, outside the 20 by 20 RC nodes"),
        ([5, 4, 4, 5], r"pad pad1 of LBNL-SiC-AC-LGAD ends before it starts: 5 to 4 by 4 to 5"),
        ([4, 5, 5, 4], r"pad pad1 of LBNL-SiC-AC-LGAD ends before it starts: 4 to 5 by 5 to 4"),
        ([4, 5, 4], r"pad pad1 of LBNL-SiC-AC-LGAD needs 4 integer RC node indices"),
        ([4.0, 5, 4, 5], r"pad pad1 of LBNL-SiC-AC-LGAD needs 4 integer RC node indices"),
        ([False, True, 4, 5], r"pad pad1 of LBNL-SiC-AC-LGAD needs 4 integer RC node indices"),
    ],
)
def test_a_pad_outside_or_invalid_on_rc_nodes_is_refused(span: list, message: str) -> None:
    device = Detector("LBNL-SiC-AC-LGAD")
    device.device_dict["resistive_layer"]["pads"]["pad1"] = span

    with pytest.raises(ValueError, match=message):
        physical_electrodes(device)

    if len(span) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in span):
        rc_nodes = electrode_names(device.read_out_contact, device.read_ele_num)
        with pytest.raises(ValueError):
            device_grid(device, rc_nodes)


def test_overlapping_pads_on_rc_nodes_are_refused_as_in_circuit() -> None:
    device = Detector("LBNL-SiC-AC-LGAD")
    device.device_dict["resistive_layer"]["pads"]["pad2"] = [5, 6, 5, 6]

    with pytest.raises(
        ValueError,
        match=r"pads pad1 and pad2 of LBNL-SiC-AC-LGAD both cover RC node \(5, 5\)",
    ):
        physical_electrodes(device)

    rc_nodes = electrode_names(device.read_out_contact, device.read_ele_num)
    with pytest.raises(ValueError, match="RC node 5, 5"):
        device_grid(device, rc_nodes)


def test_adjacent_and_boundary_pads_on_rc_nodes_keep_their_extents() -> None:
    device = Detector("LBNL-SiC-AC-LGAD")
    device.device_dict["resistive_layer"]["pads"] = {
        "corner_low": [0, 0, 0, 0],
        "adjacent": [1, 2, 0, 0],
        "corner_high": [19, 19, 19, 19],
    }

    pads = physical_electrodes(device)

    assert [(p.name, p.extent_x, p.extent_y) for p in pads] == [
        ("corner_low", (0.0, 50.0), (0.0, 50.0)),
        ("adjacent", (50.0, 150.0), (0.0, 50.0)),
        ("corner_high", (950.0, 1000.0), (950.0, 1000.0)),
    ]


@pytest.mark.parametrize(
    ("det_name", "strip_name", "span", "message"),
    [
        ("SiC_DC-RSD_strip", "top3", [20, 21], r"strip top3 of SiC_DC-RSD_strip covers RC nodes 20 to 21, outside the 21 RC nodes"),
        ("SiC_DC-RSD_strip", "top1", [-1, 1], r"strip top1 of SiC_DC-RSD_strip covers RC nodes -1 to 1, outside the 21 RC nodes"),
        ("SiC_DC-RSD_strip", "top1", [5, 3], r"strip top1 of SiC_DC-RSD_strip ends before it starts: 5 to 3"),
        ("SiC_DC-RSD_strip", "top1", [3], r"strip top1 of SiC_DC-RSD_strip needs 2 integer RC node indices"),
        ("SiC_DC-RSD_strip", "top1", [3.5, 5], r"strip top1 of SiC_DC-RSD_strip needs 2 integer RC node indices"),
        ("SiC_DC-RSD_strip", "top1", [False, True], r"strip top1 of SiC_DC-RSD_strip needs 2 integer RC node indices"),
        ("Virtual-HEPHY-SiC-AC-LGAD", "pad3", [14, 15], r"strip pad3 of Virtual-HEPHY-SiC-AC-LGAD covers RC nodes 14 to 15, outside the 15 RC nodes"),
    ],
)
def test_a_strip_outside_or_invalid_on_rc_nodes_is_refused(
    det_name: str, strip_name: str, span: list, message: str
) -> None:
    device = Detector(det_name)
    device.device_dict["resistive_layer"]["strips"][strip_name] = span

    with pytest.raises(ValueError, match=message):
        physical_electrodes(device)

    if len(span) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in span):
        rc_nodes = electrode_names(device.read_out_contact, device.read_ele_num)
        with pytest.raises(ValueError):
            device_row(device, rc_nodes)


@pytest.mark.parametrize(
    ("det_name", "first_name", "second_name", "span", "node"),
    [
        ("SiC_DC-RSD_strip", "top1", "top2", [5, 7], 5),
        ("Virtual-HEPHY-SiC-AC-LGAD", "pad1", "pad2", [2, 4], 2),
    ],
)
def test_overlapping_strips_on_rc_nodes_are_refused_as_in_circuit(
    det_name: str, first_name: str, second_name: str, span: list[int], node: int
) -> None:
    device = Detector(det_name)
    device.device_dict["resistive_layer"]["strips"][second_name] = span

    with pytest.raises(
        ValueError,
        match=rf"strips {first_name} and {second_name} of {det_name} both cover RC node {node}",
    ):
        physical_electrodes(device)

    rc_nodes = electrode_names(device.read_out_contact, device.read_ele_num)
    with pytest.raises(ValueError):
        device_row(device, rc_nodes)


def test_adjacent_and_boundary_strips_on_rc_nodes_keep_their_extents() -> None:
    device = Detector("SiC_DC-RSD_strip")
    device.device_dict["resistive_layer"]["strips"] = {"low": [0, 2], "next": [3, 5], "high": [20, 20]}

    strips = physical_electrodes(device)

    assert [(s.name, s.extent_x, s.extent_y) for s in strips] == [
        ("low", (0.0, 60.0), (0.0, 420.0)),
        ("next", (60.0, 120.0), (0.0, 420.0)),
        ("high", (400.0, 420.0), (0.0, 420.0)),
    ]


def test_a_resistive_layer_with_both_or_neither_pads_and_strips_is_refused() -> None:
    both = Detector("LBNL-SiC-AC-LGAD")
    both.device_dict["resistive_layer"]["strips"] = {"s1": [0, 1]}
    with pytest.raises(ValueError, match="has both pads and strips"):
        physical_electrodes(both)

    neither = Detector("LBNL-SiC-AC-LGAD")
    del neither.device_dict["resistive_layer"]["pads"]
    with pytest.raises(ValueError, match="has neither pads nor strips"):
        physical_electrodes(neither)
