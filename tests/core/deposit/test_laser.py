import json
import math
import warnings
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import h5py
import numpy as np
import pytest

from raser.core.deposit.deposits import read_deposits, write_deposits
from raser.core.deposit.ionization import PAIR_ENERGY_EV
from raser.core.deposit.laser import LaserInjection, absorption_coefficient, gaussian_time_pulse, laser_deposits
from raser.core.model.constants import LIGHT_SPEED_M_S
from raser.core.model.constants import PLANCK_J_S
from raser.supports.paths import component_path

H_C = PLANCK_J_S * LIGHT_SPEED_M_S  # J m


def _laser(name: str, size: tuple[float, float, float] = (50.0, 50.0, 50.0), **changes):
    with open(component_path("laser", name + ".json")) as file:
        laser = json.load(file)
    for key, value in changes.items():
        if value is None:
            del laser[key]
        else:
            laser[key] = value
    detector = SimpleNamespace(l_x=size[0], l_y=size[1], l_z=size[2], material="Si")
    return LaserInjection(detector, laser, name)


# the two-photon beam the numbers below are worked out for, whatever the laser file says
TPA = {"pulse_energy": 50e-12, "temporal_FWHM": 60e-15, "spacial_FWHM": 1.0, "l_Rayleigh": 15.7}


def _tpa(size: tuple[float, float, float] = (50.0, 50.0, 50.0), **changes):
    return _laser("TPA1550_edge_Si", size, **{**TPA, **changes})


def test_the_photon_energy_at_1064_nm_is_the_exact_planck_product() -> None:
    # h c / λ with the 2019 SI h and c: 1.8669603920572636e-19 J. The truncated
    # 6.626e-34 * 2.998e8 the code used to take gave 14.57 ppm more energy,
    # hence 14.57 ppm fewer photons of a 1064 nm pulse
    photon = PLANCK_J_S * LIGHT_SPEED_M_S / 1064e-9
    assert photon == pytest.approx(1.8669603920572636e-19, rel=1e-15, abs=0)

    # a fully absorbed 1064 nm pulse: its photon number, in the pairs per um³
    # at the axis of the face, with 1/α = 1 um
    laser = _laser("LA01IR_top_Si", alpha=1e6)
    photons = laser.pulse_energy / (PLANCK_J_S * LIGHT_SPEED_M_S / 1.064e-6)
    on_axis = float(laser.pair_density(0.0, 0.0))
    assert on_axis == pytest.approx(
        1e6 * photons * 1e-6 * 2 / (math.pi * laser._w_squared(0.0)), rel=1e-12, abs=0
    )


def _tpa_pairs_without_end(energy: float, fwhm: float) -> float:
    # β_2 E² z_R sqrt(2 ln2) / (2 hν w0² sqrt(π) τ) for a beam in a medium
    # without end: 50 pJ, 60 fs, 1 um FWHM, z_R = 15.7 um at 1550 nm give 3.53e7
    w0_squared = 1e-12 / (2 * math.log(2))
    pulse_squared = math.sqrt(2 * math.log(2)) / (math.sqrt(math.pi) * fwhm)
    return 1.5e-11 * energy**2 * 15.7e-6 * pulse_squared / (2 * H_C / 1.55e-6 * w0_squared)


def test_two_photon_pairs_of_a_beam_through_300_um() -> None:
    # the path from -150 um to +150 um around the focus holds
    # 2 atan(150 / 15.7) / π = 93.4 % of the pairs of a medium without end
    laser = _tpa(size=(300.0, 300.0, 300.0))

    assert _tpa_pairs_without_end(50e-12, 60e-15) == pytest.approx(3.53e7, rel=2e-3)
    assert sum(laser.ionized_pairs) == pytest.approx(0.934 * 3.53e7, rel=3e-3)


def test_two_photon_pairs_double_when_the_pulse_is_half_as_long() -> None:
    long = sum(_tpa().ionized_pairs)
    short = sum(_tpa(temporal_FWHM=30e-15).ionized_pairs)

    assert short == pytest.approx(2.0 * long)


def test_half_of_the_two_photon_pairs_lie_within_one_rayleigh_length() -> None:
    # atan(1) / atan(150 / 15.7) = 53.5 % of the pairs made on the path
    laser = _tpa(size=(300.0, 300.0, 300.0))
    along = np.array(laser.track_position)[:, 0]

    assert np.mean(np.abs(along - 150.0) < 15.7) == pytest.approx(0.535, abs=0.01)


def test_two_photon_pairs_are_narrower_than_the_beam() -> None:
    # across the beam the pairs follow exp(-4 r² / w²): half of them inside
    # r = w sqrt(ln2) / 2, which is 0.354 um at the focus of a 1 um FWHM spot
    laser = _tpa(size=(300.0, 300.0, 300.0), l_Rayleigh=1e6)
    places = np.array(laser.track_position)
    radius = np.hypot(places[:, 1] - 150.0, places[:, 2] - 150.0)

    assert np.mean(radius < 0.354) == pytest.approx(0.5, abs=0.01)


def test_rayleigh_length_follows_from_the_spot_when_the_file_gives_none() -> None:
    # π w0² n / λ with w0² = 1 um² / (2 ln2), n = 3.51, λ = 1.55 um
    assert _tpa(l_Rayleigh=None).l_Rayleigh == pytest.approx(5.132, rel=1e-3)


def test_pairs_of_a_fully_absorbed_pulse_are_its_photons() -> None:
    # 1 pJ at 660 nm is 3.32e6 photons; with 1/α = 1 um all of them are
    # absorbed in a sensor 50 um thick, one pair each
    laser = _laser("LA01R_top_Si", size=(100.0, 100.0, 50.0), alpha=1e6, pulse_energy=1e-12)

    assert sum(laser.ionized_pairs) == pytest.approx(3.32e6, rel=2e-3)


def test_weak_pulse_keeps_its_pairs() -> None:
    # 1 fJ at 1064 nm is 5356 photons; silicon 50 um thick absorbs
    # 1 - exp(-974 /m * 50 um) = 4.75 % of them
    laser = _laser("LA01IR_top_Si", (100.0, 100.0, 50.0), pulse_energy=1e-15)

    assert sum(laser.ionized_pairs) == pytest.approx(255.0, rel=2e-3)


def test_absorbed_light_makes_its_pairs_near_the_face_it_enters() -> None:
    # 1/α = 5 um: 1 - exp(-1) = 63.2 % of the pairs within 5 um of the face,
    # which is z = 0 from the top and z = 50 um from the bottom
    top = np.array(_laser("LA01R_top_Si", alpha=2e5).track_position)[:, 2]
    bottom = np.array(_laser("LA01R_bottom_Si", alpha=2e5).track_position)[:, 2]

    assert np.mean(top < 5.0) == pytest.approx(0.632, abs=0.01)
    assert np.mean(bottom > 45.0) == pytest.approx(0.632, abs=0.01)


def test_light_beside_the_detector_makes_no_pairs() -> None:
    # the focus on the edge x = 0 of the detector: half of the spot is outside
    size = (100.0, 100.0, 50.0)
    whole = sum(_laser("LA01IR_top_Si", size).ionized_pairs)
    half = sum(_laser("LA01IR_top_Si", size, fx_rel=0.0).ionized_pairs)

    assert half == pytest.approx(whole / 2)


@pytest.mark.parametrize("direction", ["top", "bottom", "edge"])
def test_a_beam_wider_than_the_detector_fills_it(direction: str) -> None:
    # 100 times as wide as the detector, the beam is flat over its face: the
    # light on the face is the fluence at the axis, 4 ln2 / (π FWHM²) of the
    # photons, and its pairs are spread evenly
    size = (35.0, 35.0, 30.0)
    fwhm = 3500.0
    laser = _laser("LA01IR_top_Si", size, direction=direction, spacial_FWHM=fwhm, fx_rel=0.5, fy_rel=0.5, fz_rel=0.5)
    places = np.array(laser.track_position)[:, :3] / size

    depth = size[0] if direction == "edge" else size[2]
    photons = laser.pulse_energy / (H_C / 1.064e-6)
    on_face = photons * 4 * math.log(2) / (math.pi * fwhm**2) * np.prod(size) / depth
    assert sum(laser.ionized_pairs) == pytest.approx(on_face * -math.expm1(-laser.alpha * depth * 1e-6), rel=1e-3)
    assert places.min() >= 0 and places.max() <= 1
    # over 35 um of path the light falls by 3 %, the pairs by half of it
    for axis in range(3):
        share, _ = np.histogram(places[:, axis], bins=5, range=(0, 1))
        assert share / len(places) == pytest.approx(np.full(5, 0.2), rel=5e-2)


@pytest.mark.parametrize("beam", [{"alpha": 974.0, "beta_2": 0.0}, {"alpha": 0.0}], ids=["one photon", "two photons"])
@pytest.mark.parametrize("fwhm", [20.0, 35.0, 70.0])
def test_a_pixel_keeps_the_part_of_the_spot_between_its_faces(fwhm: float, beam: dict) -> None:
    # a parallel beam on the middle of a pixel 35 um wide: along x and along y
    # the pixel keeps erf(17.5 um / (σ sqrt2)) of the pairs, and of these the
    # part within 7 um of the axis is erf(7 um / (σ sqrt2)) over that. Two
    # photons make pairs as the square of the light, with σ smaller by sqrt2
    changes = {**beam, "direction": "top", "spacial_FWHM": fwhm, "l_Rayleigh": 1e6, "fx_rel": 0.5, "fy_rel": 0.5}
    pixel = _tpa((35.0, 35.0, 30.0), **changes)
    whole = _tpa((1000.0, 1000.0, 30.0), **changes)
    sigma = fwhm / math.sqrt(8 * math.log(2)) / (1.0 if beam["alpha"] else math.sqrt(2))
    kept = math.erf(17.5 / sigma / math.sqrt(2))
    x = np.array(pixel.track_position)[:, 0]

    assert sum(pixel.ionized_pairs) == pytest.approx(kept**2 * sum(whole.ionized_pairs), rel=1e-6)
    if fwhm > 20.0:  # at 20 um the 32 cells of the cross section all lie in the pixel
        assert np.mean(abs(x - 17.5) < 7.0) == pytest.approx(math.erf(7.0 / sigma / math.sqrt(2)) / kept, abs=5e-3)


def test_pairs_of_a_spot_cut_by_the_side_faces_follow_the_gaussian() -> None:
    # the axis is 10 um from the face x = 0 and far from the other faces: half
    # of the light has x > 10 um, and of the other half what has x > 0 is kept
    laser = _laser("LA01IR_top_Si", (100.0, 200.0, 50.0), spacial_FWHM=20.0, fx_rel=0.1, fy_rel=0.5)
    sigma = 20.0 / math.sqrt(8 * math.log(2))
    kept = (1 + math.erf(10.0 / sigma / math.sqrt(2))) / 2
    whole = laser.pulse_energy / (H_C / 1.064e-6) * -math.expm1(-laser.alpha * 50e-6)
    x = np.array(laser.track_position)[:, 0]

    assert sum(laser.ionized_pairs) == pytest.approx(kept * whole, rel=1e-3)
    assert np.mean(x < 10.0) == pytest.approx(1 - 0.5 / kept, abs=2e-3)


def test_no_group_holds_more_pairs_than_the_laser_file_allows() -> None:
    laser = _laser("LA01R_top_Si", pairs_per_group=200, pulse_energy=1e-12)

    assert max(laser.ionized_pairs) <= 200
    assert sum(laser.ionized_pairs) == pytest.approx(3.31e6, rel=2e-2)


def test_absorption_of_silicon_between_two_rows_of_the_table() -> None:
    # Green 2008: 11.1 /cm at 1060 nm and 8.00 /cm at 1070 nm; at 1064 nm
    # 11.1 * (8.00 / 11.1)^0.4 = 9.74 /cm
    assert absorption_coefficient("Si", 1.064) == pytest.approx(974.0, rel=1e-3)  # 1/m


def test_silicon_does_not_absorb_band_to_band_beyond_the_table() -> None:
    assert absorption_coefficient("Si", 1.55) == 0.0


def test_laser_without_alpha_takes_the_absorption_of_the_material() -> None:
    assert _laser("LA01IR_top_Si").alpha == pytest.approx(974.0, rel=1e-3)


def test_alpha_of_the_laser_file_replaces_the_table() -> None:
    assert _laser("LA01IR_top_Si", alpha=5000.0).alpha == 5000.0


def test_material_without_a_table_needs_alpha_in_the_laser_file() -> None:
    with open(component_path("laser", "LA01IR_top_Si.json")) as file:
        laser = json.load(file)
    detector = SimpleNamespace(l_x=50.0, l_y=50.0, l_z=50.0, material="Diamond")

    with pytest.raises(ValueError, match="give alpha"):
        LaserInjection(detector, laser, "LA01IR_top_Si")


# Deliberate mistake that turns this red: drop the check of a laser that makes no pairs.
def test_a_laser_the_device_material_does_not_absorb_is_refused_naming_laser_wavelength_and_material() -> None:
    # 1064 nm is below the SiC gap: one photon makes no pair there, alpha = 0
    with open(component_path("laser", "LA01IR_top_Si.json")) as file:
        laser = json.load(file)
    detector = SimpleNamespace(l_x=50.0, l_y=50.0, l_z=50.0, material="SiC", temperature=300.0)
    assert absorption_coefficient("SiC", laser["wavelength"] * 1e-3, 300.0) == 0

    with pytest.raises(ValueError) as error:
        LaserInjection(detector, laser, "LA01IR_top_Si")
    assert all(word in str(error.value) for word in ("LA01IR_top_Si", "1064 nm", "SiC"))


def test_defects_absorb_their_share_of_the_photons_along_the_whole_beam() -> None:
    # 50 pJ at 1550 nm is 3.90e8 photons; α = 100 /m over the 50 um of the
    # sensor absorbs 0.5 % of them, wherever the focus is. The pulse is long,
    # so that two photons make no pairs.
    laser = _tpa(alpha=100.0, temporal_FWHM=1e-3)

    assert sum(laser.ionized_pairs) == pytest.approx(0.005 * 3.90e8, rel=5e-3)


def test_single_photon_share_grows_when_the_pulse_energy_falls() -> None:
    # two-photon pairs go with E², single-photon pairs with E; the pairs of
    # one photon alone are those of a long pulse
    def share(energy: float) -> float:
        one = sum(_tpa(pulse_energy=energy, alpha=1.0, temporal_FWHM=1e-3).ionized_pairs)
        both = sum(_tpa(pulse_energy=energy, alpha=1.0).ionized_pairs)
        return one / (both - one)

    assert share(5e-12) == pytest.approx(10.0 * share(50e-12), rel=1e-3)


def test_two_photon_pairs_are_made_over_a_shorter_time_than_the_pulse() -> None:
    # one photon follows the Gaussian pulse I(t), two follow I(t)², whose FWHM
    # is that of the pulse divided by sqrt(2)
    laser = _tpa(alpha=100.0)
    widths = np.array(laser.time_FWHM)
    pairs = np.array(laser.ionized_pairs)
    one = sum(_tpa(alpha=100.0, temporal_FWHM=1e-3).ionized_pairs)  # the single-photon pairs alone

    assert set(np.round(widths / 60e-15, 6)) == {1.0, round(1 / math.sqrt(2), 6)}
    assert pairs[np.isclose(widths, 60e-15, rtol=1e-6, atol=0)].sum() == pytest.approx(one, rel=1e-6)


@pytest.mark.parametrize(
    ("name", "absorption", "widths"),
    [
        ("LA01IR_top_Si", {"alpha": 100.0}, [400e-12]),
        ("TPA1550_edge_Si", {"alpha": 0.0}, [400e-12 / math.sqrt(2)]),
        ("TPA1550_edge_Si", {"alpha": 100.0}, [400e-12 / math.sqrt(2), 400e-12]),
        ("TPA1550_edge_Si", {"alpha": 100.0, "beta_2": 0.0}, [400e-12]),
    ],
)
def test_laser_pulse_is_one_event_of_deposits_with_the_spread_of_its_times(
    tmp_path: Path, name: str, absorption: dict, widths: list[float]
) -> None:
    with open(component_path("laser", name + ".json")) as file:
        laser = {
            **json.load(file),
            "temporal_FWHM": 400e-12,
            "pulse_energy": 1e-12,
            "groups": 32,
            **absorption,
        }
    detector = SimpleNamespace(l_x=50.0, l_y=50.0, l_z=50.0, material="Si")
    path = str(tmp_path / "deposit.h5")
    write_deposits(path, laser_deposits(detector, laser, name))
    deposits = read_deposits(path)
    assert deposits.generated_events == 1
    assert len(deposits.events) == 1

    groups = LaserInjection(detector, laser, name)
    event = deposits.events[0]
    assert event.event == 0
    assert event.pairs and min(event.pairs) > 0
    assert event.t_fwhm is not None
    assert sorted(set(event.t_fwhm)) == widths
    assert event.t == [laser["central_time"]] * len(event.pairs)
    assert event.e == [n * PAIR_ENERGY_EV["Si"] * 1e-6 for n in event.pairs]
    assert (event.x_start, event.y_start, event.z_start) == (event.x, event.y, event.z)
    np.testing.assert_array_equal(np.column_stack((event.x, event.y, event.z, event.t)), groups.track_position)
    assert event.t_fwhm == [float(w) for w in groups.time_FWHM]
    assert event.pairs == groups.ionized_pairs


def test_the_laser_time_pulse_holds_one_pulse_and_halves_at_half_its_width() -> None:
    fwhm = 400e-12
    t = np.linspace(-5.0 * fwhm, 5.0 * fwhm, 4001)
    pulse = gaussian_time_pulse(t, fwhm)
    integral = float(np.sum((pulse[1:] + pulse[:-1]) * 0.5 * np.diff(t)))
    assert integral == pytest.approx(1.0, rel=1e-6, abs=0)
    peak = gaussian_time_pulse(0.0, fwhm)
    assert gaussian_time_pulse(fwhm / 2, fwhm) == pytest.approx(peak / 2, rel=1e-12, abs=0)
    assert gaussian_time_pulse(-fwhm / 2, fwhm) == pytest.approx(peak / 2, rel=1e-12, abs=0)
    # the pulse of a laser is this one, of its temporal_FWHM
    laser = _laser("LA01IR_top_Si", temporal_FWHM=fwhm)
    np.testing.assert_array_equal(laser.timePulse(t), pulse)


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        ("LA01IR_top_Si", {"pulse_energy": 0.0}),
        ("TPA1550_edge_Si", {"pulse_energy": 0.0}),
        ("TPA1550_edge_Si", {"pulse_energy": 0.0, "alpha": 0.0, "beta_2": 0.0}),
        ("TPA1550_edge_Si", {"fy_rel": -10.0}),
    ],
)
def test_laser_without_deposits_writes_no_event(tmp_path: Path, name: str, changes: dict) -> None:
    with open(component_path("laser", name + ".json")) as file:
        laser = {**json.load(file), **changes}
    detector = SimpleNamespace(l_x=50.0, l_y=50.0, l_z=50.0, material="Si")
    path = str(tmp_path / "deposit.h5")
    write_deposits(path, laser_deposits(detector, laser, name))
    with h5py.File(path) as file:
        assert file.attrs["generated_events"] == 1
        assert file.attrs["recorded_events"] == 0
        assert all(file[key].shape == (0,) for key in ("event", "count", "x", "y", "z", "t", "pairs", "e"))
        assert "t_fwhm" not in file
    assert read_deposits(path).events == []


@pytest.mark.parametrize("key", ["pulse_energy", "temporal_FWHM", "alpha", "beta_2"])
@pytest.mark.parametrize(
    "value",
    [
        -1e-12,
        -Fraction(1, 10**400),
        Fraction(1, 10**400),
        True,
        np.bool_(False),
        float("nan"),
        float("inf"),
        -float("inf"),
        10**400,
    ],
)
def test_laser_rejects_invalid_numbers_before_calculating_groups(key: str, value: Any) -> None:
    with warnings.catch_warnings(record=True) as caught, pytest.raises(ValueError, match=key):
        warnings.simplefilter("always")
        _tpa(**{key: value})
    assert not caught


def test_tpa_rejects_zero_width_without_dividing_by_zero() -> None:
    with warnings.catch_warnings(record=True) as caught, pytest.raises(ValueError, match="temporal_FWHM"):
        warnings.simplefilter("always")
        _tpa(temporal_FWHM=0)
    assert not caught


def test_positive_energy_tpa_in_a_transparent_device_is_refused() -> None:
    with pytest.raises(ValueError, match=r"TPA1550_edge_Si.*1550 nm.*Si.*alpha = beta_2 = 0"):
        _tpa(alpha=0.0, beta_2=0.0)


def test_laser_accepts_representable_real_numbers() -> None:
    laser = _tpa(pulse_energy=Fraction(1, 10**12), alpha=np.int64(0), beta_2=np.float64(1.5e-11))
    assert sum(laser.ionized_pairs) == sum(_tpa(pulse_energy=1e-12, alpha=0.0).ionized_pairs)


@pytest.mark.parametrize("count", [-1.0, float("nan"), float("inf"), -float("inf")])
def test_deposits_reject_invalid_pair_counts(count: float) -> None:
    laser = _tpa()
    laser.ionized_pairs[0] = count
    with pytest.raises(ValueError, match="pairs"):
        laser.deposits()


@pytest.mark.parametrize("name", ["LA01R_top_Si", "LA01R_bottom_Si"])
def test_the_red_laser_diverges_in_silicon_with_its_index_at_660_nm(name: str) -> None:
    # n = 3.828 at 660 nm (Green 2008, Sol. Energy Mater. Sol. Cells 92, 1305):
    # z_R = π w0² n / λ with w0 = 8 um / sqrt(2 ln2)
    assert _laser(name).l_Rayleigh == pytest.approx(math.pi * 64 / (2 * math.log(2)) * 3.828 / 0.660, rel=1e-9)


@pytest.mark.parametrize("name", ["TPA1550_top_Si", "TPA1550_edge_Si"])
def test_two_photon_presets_make_a_signal_and_absorb_little(name: str) -> None:
    # a waist w0 and a Rayleigh length in silicon belong together:
    # z_R = π w0² n / λ (w0 = FWHM / sqrt(2 ln2)); and the pulse of the preset
    # makes more than 100 pairs in 50 um of silicon while two-photon
    # absorption takes a small share of its photons (the weak-absorption
    # range the formula holds in)
    with open(component_path("laser", name + ".json")) as file:
        preset = json.load(file)
    w0 = preset["spacial_FWHM"] / math.sqrt(2 * math.log(2))
    assert preset["l_Rayleigh"] == pytest.approx(math.pi * w0**2 * preset["refractionIndex"] / 1.55, rel=0.01)
    laser = LaserInjection(SimpleNamespace(l_x=50.0, l_y=50.0, l_z=50.0, material="Si"), preset, name)
    photons = preset["pulse_energy"] * 1.55e-6 / H_C
    assert 100 < sum(laser.ionized_pairs) < 0.1 * photons


def test_sic_absorption_matches_the_measured_coefficients_at_room_temperature() -> None:
    # Sridhara et al. 1998, Table I: 290, 230, 210, 180 /cm at 351.1, 354.0,
    # 355.0, 356.4 nm and room temperature
    for nm, per_cm in ((351.1, 290.0), (354.0, 230.0), (355.0, 210.0), (356.4, 180.0)):
        assert absorption_coefficient("SiC", nm * 1e-3, 300.0) == pytest.approx(100.0 * per_cm, rel=0.15)


def test_sic_absorption_follows_the_measured_edge_at_75_K() -> None:
    # Grivickas et al. 2007, Fig. 4: sqrt(α[/cm] ħω[eV]) = 1.7, 2.6, 7.5 at
    # 3.32, 3.34, 3.38 eV and 75 K
    for photon, root in ((3.32, 1.7), (3.34, 2.6), (3.38, 7.5)):
        alpha = absorption_coefficient("SiC", 1.23984198 / photon, 75.0)
        assert math.sqrt(alpha / 100.0 * photon) == pytest.approx(root, rel=0.10)


def test_sic_does_not_absorb_band_to_band_below_the_lowest_phonon_threshold() -> None:
    # at 300 K the gap is 3.2326 eV; with the 106.2 meV phonon absorbed the
    # threshold is 3.126 eV (397 nm)
    assert absorption_coefficient("SiC", 0.401, 300.0) == 0.0
    assert absorption_coefficient("SiC", 0.395, 300.0) > 0.0


def test_warmer_sic_absorbs_more_at_the_edge() -> None:
    # the gap narrows with the temperature (Grivickas et al. 2007, Eq. (5))
    assert absorption_coefficient("SiC", 0.375, 350.0) > 1.5 * absorption_coefficient("SiC", 0.375, 300.0)


def test_sic_absorption_needs_the_temperature_and_stops_at_its_fitted_range() -> None:
    # the model of Grivickas et al. 2007 is fitted up to 3.8 eV (326 nm)
    with pytest.raises(ValueError, match="temperature"):
        absorption_coefficient("SiC", 0.375)
    with pytest.raises(ValueError, match="give alpha"):
        absorption_coefficient("SiC", 0.320, 300.0)


def test_sic_laser_takes_the_absorption_of_its_device_temperature() -> None:
    # Grivickas et al. 2007, Table I and Eq. (5): 9.05 /cm at 375 nm and 300 K
    with open(component_path("laser", "PIL037_top_SiC.json")) as file:
        laser = json.load(file)
    detector = SimpleNamespace(l_x=50.0, l_y=50.0, l_z=50.0, material="SiC", temperature=300.0)
    alpha = LaserInjection(detector, laser, "PIL037_top_SiC").alpha

    assert alpha == absorption_coefficient("SiC", 0.375, 300.0)
    assert 900.0 < alpha < 910.0


def test_pair_density_over_the_cross_section_is_the_pairs_made_per_length() -> None:
    # α N_γ exp(-α s) pairs per metre of path, N_γ = E λ / (h c)
    laser = _laser("LA01R_top_Si", alpha=1e6)
    s = 0.5
    w = math.sqrt(laser._w_squared(s))
    r = np.linspace(0, 6 * w, 4000)
    ring = laser.pair_density(s, r) * 2 * np.pi * r  # pairs per um of path and of radius
    per_um = float(np.sum((ring[1:] + ring[:-1]) / 2 * np.diff(r)))
    photons = laser.pulse_energy * 660e-9 / H_C

    assert per_um == pytest.approx(1e6 * photons * math.exp(-1e6 * s * 1e-6) * 1e-6, rel=1e-3)


def test_pair_density_of_two_photons_falls_to_a_quarter_one_rayleigh_length_from_the_focus() -> None:
    # the pairs per length go as 1/w² and the area as w²: w² doubles one
    # Rayleigh length from the focus and is five times as large at two
    laser = _tpa()
    focus = laser._beam_frame()[1]
    at_focus = laser.pair_density(focus, 0.0)

    assert laser.pair_density(focus + laser.l_Rayleigh, 0.0) == pytest.approx(at_focus / 4, rel=1e-6)
    assert laser.pair_density(focus + 2 * laser.l_Rayleigh, 0.0) == pytest.approx(at_focus / 25, rel=1e-6)


def test_picture_of_absorbed_light_stops_where_99_percent_of_the_pairs_are_made() -> None:
    # absorption length 1 um in 50 um: 1 - exp(-s / 1 um) = 0.99 (1 - exp(-50))
    laser = _laser("LA01R_top_Si", alpha=1e6)

    assert laser._drawn_path() == pytest.approx(-math.log(1 - 0.99 * (1 - math.exp(-50))) / 1e6 * 1e6, rel=2e-2)


def _mean_place(laser) -> np.ndarray:
    places = np.array(laser.track_position)[:, :3]
    return np.average(places, axis=0, weights=laser.ionized_pairs)


def test_beam_crosses_the_detector_where_the_focus_is_set_across_it() -> None:
    # 50 um cube. From the top the beam runs along z through (fx, fy) of the
    # size; from the edge it runs along x through (fy, fz) of the size
    top = _mean_place(_laser("LA01IR_top_Si", fx_rel=0.3, fy_rel=0.6))
    edge = _mean_place(_laser("LA01IR_edge_Si", fy_rel=0.3, fz_rel=0.6))

    assert top[:2] == pytest.approx([15.0, 30.0], abs=1e-6)
    assert edge[1:] == pytest.approx([15.0, 30.0], abs=1e-6)


def test_two_photon_pairs_sit_at_the_depth_of_the_focus_from_every_face() -> None:
    # the focus at 0.3 of the 50 um: z = 15 um from the top and from the
    # bottom alike (fz_rel is a place in the detector, not a path), x = 15 um
    # from the edge. With a Rayleigh length of 1 um half of the pairs lie on
    # either side of the focus, whatever the faces cut off of the tails
    def middle(axis: int, **changes) -> float:
        return float(np.median(np.array(_tpa(l_Rayleigh=1.0, **changes).track_position)[:, axis]))

    assert middle(2, direction="top", fz_rel=0.3) == pytest.approx(15.0, abs=0.1)
    assert middle(2, direction="bottom", fz_rel=0.3) == pytest.approx(15.0, abs=0.1)
    assert middle(0, direction="edge", fx_rel=0.3) == pytest.approx(15.0, abs=0.1)


def test_picture_box_follows_the_beam_from_the_face_it_enters() -> None:
    top = _laser("LA01R_top_Si", alpha=1e6)
    bottom = _laser("LA01R_bottom_Si", alpha=1e6)

    for laser, z_range in ((top, (0.0, 4.605)), (bottom, (50.0 - 4.605, 50.0))):
        low, high = laser._drawn_box()
        w_max = math.sqrt(laser._w_squared(np.linspace(0, laser._drawn_path(), 400)).max())

        assert (low[2], high[2]) == pytest.approx(z_range, rel=2e-2)
        assert low[0] == pytest.approx(25.0 - 2 * w_max, rel=1e-6)
        assert high[0] == pytest.approx(25.0 + 2 * w_max, rel=1e-6)
        assert low[1] == pytest.approx(25.0 - 2 * w_max, rel=1e-6)
        assert high[1] == pytest.approx(25.0 + 2 * w_max, rel=1e-6)


def test_picture_box_stays_inside_the_detector() -> None:
    low, high = _laser("LA01IR_top_Si", fx_rel=0.0)._drawn_box()

    assert low[0] == 0.0
    assert high[0] > 0.0
    assert np.all(low >= 0.0)
    assert np.all(high <= 50.0)


@pytest.mark.parametrize("direction", ["top", "bottom", "edge"])
@pytest.mark.parametrize("place", [-0.4, 1.4])
def test_picture_of_a_beam_beside_the_detector_shows_the_side_nearest_to_it(direction: str, place: float) -> None:
    # the axis is 20 um beside the detector, farther than twice the radius of the beam
    laser = _laser("LA01IR_top_Si", direction=direction, spacial_FWHM=10.0, fx_rel=0.5, fy_rel=place, fz_rel=0.5)
    low, high = laser._drawn_box()
    width = 2 * math.sqrt(laser._w_squared(np.linspace(0, 50.0, 400)).max())

    assert (low[1], high[1]) == pytest.approx((0.0, width) if place < 0 else (50.0 - width, 50.0), rel=1e-6)
    assert np.all(low < high)


def test_picture_box_runs_along_x_for_light_from_the_edge() -> None:
    # from the edge the beam runs along x through (fy, fz) of the size; with
    # an absorption length of 1 um the picture ends at 4.605 um
    laser = _laser("LA01IR_edge_Si", alpha=1e6, fy_rel=0.4, fz_rel=0.6)
    low, high = laser._drawn_box()
    w_max = math.sqrt(laser._w_squared(np.linspace(0, laser._drawn_path(), 400)).max())

    assert (low[0], high[0]) == pytest.approx((0.0, 4.605), rel=2e-2)
    assert (low[1], high[1]) == pytest.approx((20.0 - 2 * w_max, 20.0 + 2 * w_max), rel=1e-6)
    assert (low[2], high[2]) == pytest.approx((30.0 - 2 * w_max, 30.0 + 2 * w_max), rel=1e-6)
