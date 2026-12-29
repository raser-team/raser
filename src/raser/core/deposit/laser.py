'''
Description:  laser.py
@Date       : 2023
@Author     : Yu Zhao, Chenxi Fu
@version    : 2.0
'''

import math
from collections.abc import Callable
from numbers import Real
from pathlib import Path
from typing import Protocol

import numpy as np
from scipy.special import ndtr
from scipy.special import ndtri
from scipy.stats import qmc

from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.ionization import PAIR_ENERGY_EV
from raser.core.model.constants import BOLTZMANN_EV_PER_K
from raser.core.model.constants import ELEMENTARY_CHARGE_C
from raser.core.model.constants import LIGHT_SPEED_M_S
from raser.core.model.constants import PLANCK_J_S
from raser.supports import figures
from raser.supports.paths import optional_component_path


# P. Grivickas et al., J. Appl. Phys. 101 (2007) 123521, Table I (E perp c) and Eq. (5); the 1/ħω of their Eq. (3) is left out, which matches their Fig. 4
SIC_PHONON_ENERGIES_EV = (0.0324, 0.0457, 0.0508, 0.0678, 0.0763, 0.0958, 0.1062)
SIC_PHONON_STRENGTHS = (0.5, 4.0, 7.0, 3.5, 23.0, 23.0, 40.5)  # eV^-1/2 cm^-1
SIC_EXCITON_RATIO = 60.0  # eV^-3/2, continuum to exciton ground state
SIC_EXCITON_BINDING_EV = 0.020
SIC_GAP_0K_EV = 3.267
SIC_GAP_SLOPE_EV_PER_K = 3e-4
SIC_GAP_THETA_K = 450.0
SIC_GAP_EXPONENT = 2.9
SIC_HIGHEST_PHOTON_EV = 3.8

def sic_absorption(wavelength: float, temperature: float) -> float:
    """Band-to-band absorption coefficient [1/m] of 4H-SiC for light of this
    wavelength [um] at this temperature [K]: phonon-assisted indirect
    transitions into the continuum and into the exciton, each phonon emitted
    or absorbed, Eqs. (7a) and (7b) of the deposit page."""
    photon = PLANCK_J_S * LIGHT_SPEED_M_S / (ELEMENTARY_CHARGE_C * wavelength * 1e-6)  # eV
    if photon > SIC_HIGHEST_PHOTON_EV:
        raise ValueError(
            f"the 4H-SiC absorption model reaches 3.8 eV (326 nm), the laser has "
            f"{wavelength * 1e3:.0f} nm: give alpha [1/m] in the laser file"
        )
    theta = SIC_GAP_THETA_K
    q = SIC_GAP_EXPONENT
    gap = SIC_GAP_0K_EV - SIC_GAP_SLOPE_EV_PER_K * theta / 2 * (
        (1 + (2 * temperature / theta) ** q) ** (1 / q) - 1
    )
    per_cm = 0.0
    for phonon, strength in zip(SIC_PHONON_ENERGIES_EV, SIC_PHONON_STRENGTHS):
        occupation = 1 / (math.exp(phonon / (BOLTZMANN_EV_PER_K * temperature)) - 1)
        for weight, threshold in ((occupation + 1, gap + phonon), (occupation, gap - phonon)):
            excess = photon - threshold
            per_cm += weight * (
                strength * math.sqrt(max(excess, 0.0))
                + SIC_EXCITON_RATIO * strength * max(excess - SIC_EXCITON_BINDING_EV, 0.0) ** 2
            )
    return 100.0 * per_cm


def absorption_coefficient(material: str, wavelength: float, temperature: float | None = None) -> float:
    """Band-to-band absorption coefficient [1/m] of light of this wavelength
    [um]. For "SiC" it is sic_absorption at the temperature [K] of the device;
    for the other materials it is that at 300 K from the table
    components/laser/absorption/<material>.txt, and the temperature is not used.

    Between the rows the logarithm of the coefficient is interpolated. Light of
    a longer wavelength than the table reaches is not absorbed band to band.
    """
    if material == "SiC":
        if temperature is None:
            raise ValueError(
                "the absorption of SiC depends on the temperature: give the temperature [K] of the device"
            )
        return sic_absorption(wavelength, temperature)
    path = optional_component_path("laser", "absorption", material + ".txt")
    if path is None:
        raise ValueError(
            f"no absorption table of {material}: give alpha [1/m] in the laser file"
        )
    nm, per_cm = np.loadtxt(path, unpack=True)
    if wavelength * 1e3 < nm[0]:
        raise ValueError(
            f"the absorption table of {material} starts at {nm[0]:.0f} nm, "
            f"the laser has {wavelength * 1e3:.0f} nm: give alpha [1/m] in the laser file"
        )
    if wavelength * 1e3 > nm[-1]:
        return 0.0
    return 100.0 * float(np.exp(np.interp(wavelength * 1e3, nm, np.log(per_cm))))


def _laser_number(name: str, key: str, value: object, *, positive: bool = False) -> float:
    bound = "positive" if positive else "nonnegative"
    message = f"laser {name}: {key} must be a finite {bound} real number representable as a float"
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        raise ValueError(message)
    if value < 0 or (positive and value == 0):
        raise ValueError(message)
    try:
        result = float(value)
    except OverflowError as error:
        raise ValueError(message) from error
    if not math.isfinite(result) or (result == 0 and value != 0):
        raise ValueError(message)
    return result


def gaussian_time_pulse(t, fwhm):
    """Normalized Gaussian laser time pulse [1/s] of full width at half
    maximum `fwhm` [s], at the offset `t` [s] from its centre."""
    return np.exp(-4 * np.log(2) * t ** 2 / fwhm ** 2) / (
        (2 * np.pi) ** (1 / 2) * fwhm / (2 * (2 * np.log(2)) ** (1 / 2))
    )


def _gaussian_between(centre, sigma, limit, share):
    """Of a Gaussian around centre, the fraction between the faces 0 and limit,
    and the place there below which `share` of that fraction lies."""
    if centre < 0:  # seen from the other face: ndtr is exact in its lower tail only
        inside, place = _gaussian_between(limit - centre, sigma, limit, 1 - share)
        return inside, limit - place
    below = ndtr(-centre / sigma)
    inside = ndtr((limit - centre) / sigma) - below
    return inside, np.clip(centre + sigma * ndtri(below + share * inside), 0, limit)


def laser_deposits(
    my_d,
    laser_dic: dict,
    name: str,
    *,
    describe: bool = False,
    plot_path: str | Path | None = None,
) -> Deposits:
    """Return the carrier groups of one laser pulse as event 0."""
    my_l = LaserInjection(my_d, laser_dic, name)
    if describe:
        print(
            f"laser {name}: {my_l.direction}, {my_l.wavelength * 1e3:.0f} nm, "
            f"focus at x, y, z = {my_l.fx_abs:.6g}, {my_l.fy_abs:.6g}, {my_l.fz_abs:.6g} um "
            f"(fx_rel, fy_rel, fz_rel = {my_l.fx_rel:.6g}, {my_l.fy_rel:.6g}, {my_l.fz_rel:.6g})"
        )
    pulse = my_l.deposits()
    if plot_path is not None and pulse.events:
        my_l.draw_nocarrier3D(plot_path)
        my_l.draw_nocarrier2D(plot_path)
    return pulse


class _LaserDevice(Protocol):
    material: str
    l_x: float
    l_y: float
    l_z: float


class LaserInjection:
    """
    Description:
        Transfer Carrier Distribution from Laser Coordinate System
        to Detector Coordinate System
    Parameters:
    ---------
    my_d : R3dDetector
        the Detector
    laser_dic : dict
        the Parameter List of Your Laser
    name : str
        the name of the laser, given in the error of a laser that makes no pairs
    x_rel,y_rel,z_rel:
        the Normalized Coordinate for Laser Focus
        in Detector Coordinate System
    @Modify:
    ---------
        2021/09/13
    """
    def __init__(self, my_d: _LaserDevice, laser_dic: dict, name: str):
        #technique used
        self.name = name
        self.tech = laser_dic["tech"]
        if self.tech not in ("SPA", "TPA"):
            raise NameError(self.tech)
        self.direction = laser_dic["direction"]
        self.pulse_energy = _laser_number(name, "pulse_energy", laser_dic["pulse_energy"])
        self.temporal_FWHM = _laser_number(name, "temporal_FWHM", laser_dic["temporal_FWHM"], positive=True)
        #material parameters to certain wavelength of the beam
        self.refractionIndex = laser_dic["refractionIndex"]
        beta_2 = laser_dic["beta_2"] if self.tech == "TPA" else laser_dic.get("beta_2", 0.0)
        self.beta_2 = _laser_number(name, "beta_2", beta_2)
        #laser parameters
        self.wavelength = laser_dic["wavelength"]*1e-3 #um
        # m^-1; the laser file may give the one of its sample. A two-photon
        # laser has it too: below the gap it is what the defects absorb.
        if "alpha" in laser_dic:
            alpha = laser_dic["alpha"]
        else:
            alpha = absorption_coefficient(my_d.material, self.wavelength, getattr(my_d, "temperature", None))
        self.alpha = _laser_number(name, "alpha", alpha)
        two_photon = self.tech == "TPA" and self.beta_2 > 0
        if self.pulse_energy > 0 and self.alpha == 0 and not two_photon:
            coefficient = "alpha = 0" if self.tech == "SPA" else "alpha = beta_2 = 0"
            raise ValueError(
                f"laser {name}: {self.wavelength * 1e3:.0f} nm makes no pairs in {my_d.material} "
                f"({coefficient}): give a positive absorption coefficient in the laser file"
            )
        # TODO: Rename spacial_FWHM to spatial_FWHM.
        self.spacial_FWHM = laser_dic["spacial_FWHM"]#um
        self.central_time = laser_dic["central_time"]
        if "l_Rayleigh" not in laser_dic:
            w_0 = self.spacial_FWHM / (2 * np.log(2))**0.5
            self.l_Rayleigh = np.pi*w_0**2*self.refractionIndex/self.wavelength
        else:
            self.l_Rayleigh = laser_dic["l_Rayleigh"]#um
        # The size and material of the detector.
        self.material = my_d.material
        self.l_x = my_d.l_x#um
        self.l_y = my_d.l_y
        self.l_z = my_d.l_z
        #relative and absolute position of the focus
        self.fx_rel = laser_dic["fx_rel"]
        self.fy_rel = laser_dic["fy_rel"]
        self.fz_rel = laser_dic["fz_rel"]
        self.fx_abs = self.fx_rel * self.l_x
        self.fy_abs = self.fy_rel * self.l_y
        self.fz_abs = self.fz_rel * self.l_z
        #accuracy parameters: no group of carriers holds more pairs than this,
        #and each kind of absorption has at least so many groups
        self.pairs_per_group = laser_dic["pairs_per_group"]
        self.groups = laser_dic["groups"]

        self.track_position: list[np.ndarray] = []
        self.ionized_pairs: list[float] = []
        # FWHM [s] of the times at which the pairs of each group are made,
        # around central_time: one photon follows the pulse I(t), two photons
        # follow I(t)², a Gaussian narrower by sqrt(2)
        self.time_FWHM: list[float] = []
        # (pairs_per_metre, radial_exponent) of every absorption that acts
        self._absorptions: list[tuple[Callable, int]] = []
        photon_energy = PLANCK_J_S * LIGHT_SPEED_M_S / (self.wavelength * 1e-6)  # J
        photons = self.pulse_energy / photon_energy
        if self.alpha != 0:
            # one pair per absorbed photon: α * photons * exp(-α s) per metre
            self._add_groups(
                lambda s, w2: self.alpha * photons * np.exp(-self.alpha * s * 1e-6),
                2,
                self.temporal_FWHM,
            )
        if two_photon:
            # β_2 * ∫I(t)² dt / (2 hν) over the cross section of the beam is
            # β_2 * E² * exp(-2 α s) / (2 hν π w²) per metre for a Gaussian pulse,
            # whose square integrates to sqrt(2 ln2) / (sqrt(π) * temporal_FWHM)
            pulse_squared = (2 * np.log(2))**0.5 / (np.pi**0.5 * self.temporal_FWHM)
            self._add_groups(
                lambda s, w2: self.beta_2 * pulse_squared * self.pulse_energy ** 2
                * np.exp(-2 * self.alpha * s * 1e-6) / (2 * photon_energy * np.pi * w2 * 1e-12),
                4,
                self.temporal_FWHM / 2**0.5,
            )
        if not self._absorptions:
            self._beam_frame()  # Validate direction for a zero-energy pulse in a transparent device.

        print(len(self.ionized_pairs),"pairs of carrier models to drift")
        print(sum(self.ionized_pairs),"total pairs of carriers")

    def _beam_frame(self):
        """The beam in the detector: the length of its path [um], the path to
        the focus, the centre and the limits of the two transverse coordinates,
        and the place (x, y, z) of a point given by path and transverse offsets."""
        if self.direction == "top":
            return (self.l_z, self.fz_abs, (self.fx_abs, self.fy_abs), (self.l_x, self.l_y),
                    lambda s, u, v: (u, v, s))
        if self.direction == "bottom":
            return (self.l_z, self.l_z - self.fz_abs, (self.fx_abs, self.fy_abs), (self.l_x, self.l_y),
                    lambda s, u, v: (u, v, self.l_z - s))
        if self.direction == "edge":
            return (self.l_x, self.fx_abs, (self.fy_abs, self.fz_abs), (self.l_y, self.l_z),
                    lambda s, u, v: (s, u, v))
        raise NameError(self.direction)

    def _w_squared(self, s):
        """Squared radius w² [um²] of the beam at the path s [um]."""
        w_0 = self.spacial_FWHM / (2 * np.log(2))**0.5
        focus = self._beam_frame()[1]
        return w_0 ** 2 * (1 + ((s - focus) / self.l_Rayleigh) ** 2)

    def _path_samples(self):
        """The points of the path [um] at which the pairs made per length are summed."""
        length = self._beam_frame()[0]
        finest = min(length, self.l_Rayleigh, 1e6 / self.alpha if self.alpha != 0 else length)
        return np.linspace(0, length, int(np.ceil(50 * length / finest)) + 1)

    def pair_density(self, s, r):
        """Electron-hole pairs per um³ at the path s [um] from the entrance
        face and the distance r [um] from the axis (arrays that broadcast):
        the pairs made per metre of path of every absorption, spread over the
        cross section as k/(π w²) exp(-k r²/w²)."""
        s, r = np.asarray(s, dtype=float), np.asarray(r, dtype=float)
        w2 = self._w_squared(s)
        density = np.zeros(np.broadcast(s, r).shape)
        for pairs_per_metre, k in self._absorptions:
            density = density + pairs_per_metre(s, w2) * 1e-6 * k / (np.pi * w2) * np.exp(-k * r ** 2 / w2)
        return density

    def _drawn_path(self):
        """Length [um] of the path the picture shows: where the pairs made so
        far, of all absorptions together, reach 99 % of their total."""
        if not self._absorptions:
            return self._beam_frame()[0]
        path = self._path_samples()
        w2 = self._w_squared(path)
        per_metre = sum(pairs_per_metre(path, w2) for pairs_per_metre, _ in self._absorptions)
        made = np.concatenate(([0.0], np.cumsum(
            (per_metre[1:] + per_metre[:-1]) / 2 * np.diff(path) * 1e-6
        )))
        return float(np.interp(0.99 * made[-1], made, path))

    def _add_groups(self, pairs_per_metre, radial_exponent, time_FWHM):
        """Groups of carriers that hold the same number of pairs each.

        pairs_per_metre(s, w²) is the number of pairs made per metre of path at
        the path s [um], where the beam has the radius w [um], summed over the
        cross section. Across the beam the pairs follow exp(-k r² / w²) with
        k = radial_exponent: 2 for one photon, 4 for two. The pairs of every
        group are made over time_FWHM [s] around central_time.

        The path is cut where the pairs made so far reach equal shares, the
        cross section into rings and sectors of equal shares, and a group sits
        at the middle share of its cell. A beam that would have groups beside
        the detector is shared out between the faces instead: of the pairs made
        there, a Gaussian cut at the faces along both transverse coordinates,
        every group holds the same number, at the points of a Halton sequence
        of the shares along the path and along the two coordinates.
        """
        self._absorptions.append((pairs_per_metre, radial_exponent))
        length, focus, centre, limits, place = self._beam_frame()
        w_squared = self._w_squared
        path = self._path_samples()

        def made_along_path(inside=1.0):
            """The pairs made up to every point of the path, of which `inside` is the fraction kept there."""
            per_metre = pairs_per_metre(path, w_squared(path)) * inside
            made = np.concatenate(([0.0], np.cumsum(
                (per_metre[1:] + per_metre[:-1]) / 2 * np.diff(path) * 1e-6
            )))
            if not math.isfinite(made[-1]) or made[-1] < 0:
                raise ValueError(f"laser {self.name}: the total pair count must be finite and nonnegative")
            return made

        made = made_along_path()
        rings, sectors = 4, 8
        slabs = int(np.ceil(max(made[-1] / self.pairs_per_group, self.groups) / (rings * sectors)))
        s = np.interp((np.arange(slabs) + 0.5) / slabs * made[-1], made, path)
        rho = np.sqrt(-np.log(1 - (np.arange(rings) + 0.5) / rings) / radial_exponent)
        phi = (np.arange(sectors) + 0.5) / sectors * 2 * np.pi
        S, RHO, PHI = (grid.ravel() for grid in np.meshgrid(s, rho, phi, indexing="ij"))
        r = RHO * np.sqrt(w_squared(S))
        u = centre[0] + r * np.cos(PHI)
        v = centre[1] + r * np.sin(PHI)
        if not np.all((u >= 0) & (u <= limits[0]) & (v >= 0) & (v <= limits[1])):
            def between_faces(axis, s, share):
                sigma = np.sqrt(w_squared(s) / (2 * radial_exponent))
                return _gaussian_between(centre[axis], sigma, limits[axis], share)

            made = made_along_path(between_faces(0, path, 0.5)[0] * between_faces(1, path, 0.5)[0])
            groups = int(np.ceil(max(made[-1] / self.pairs_per_group, self.groups)))
            # the first point of the sequence is the corner (0, 0, 0)
            along, *across = qmc.Halton(3, scramble=False).fast_forward(1).random(groups).T
            S = np.interp(along * made[-1], made, path)
            u, v = (between_faces(axis, S, across[axis])[1] for axis in (0, 1))
        x, y, z = place(S, u, v)
        for position in np.transpose([x, y, z, np.full(len(x), self.central_time)]):
            self.track_position.append(position)
            self.ionized_pairs.append(made[-1] / len(x))
            self.time_FWHM.append(time_FWHM)

    def deposits(self) -> Deposits:
        """Return the pulse's positive-pair groups as event 0."""
        pairs = [float(n) for n in self.ionized_pairs]
        for count in pairs:
            if not math.isfinite(count) or count < 0:
                raise ValueError(f"laser {self.name}: a group holds {count!r} pairs")
        keep = [index for index, count in enumerate(pairs) if count > 0]
        pulse = Deposits(1, {"Device": (None, None)}, "any", None, [])
        if not keep:
            return pulse

        places = np.asarray(self.track_position, dtype=float)[keep]
        x, y, z, t = places.T.tolist()
        pairs = [pairs[index] for index in keep]
        event = EventDeposits(
            0,
            ["Device"] * len(pairs),
            x,
            y,
            z,
            t,
            [n * PAIR_ENERGY_EV[self.material] * 1e-6 for n in pairs],
            pairs=pairs,
            x_start=list(x),
            y_start=list(y),
            z_start=list(z),
            t_fwhm=[float(self.time_FWHM[index]) for index in keep],
        )
        pulse.events.append(event)
        return pulse

    def timePulse(self, t):
        # to reduce run time, convolute the time pulse function with the signal after the signal is calculated
        return gaussian_time_pulse(t, self.temporal_FWHM)
    
    def _drawn_box(self):
        """The box (low, high) of x, y, z [um] the pictures show: along the
        path up to _drawn_path, across it twice the largest radius of the beam
        on either side of the axis, cut at the faces of the detector."""
        reach = self._drawn_path()
        along = np.linspace(0, reach, 400)
        half_width = 2 * np.sqrt(self._w_squared(along).max())
        if self.direction == "edge":
            low = np.array([0.0, max(self.fy_abs - half_width, 0.0), max(self.fz_abs - half_width, 0.0)])
            high = np.array([reach, min(self.fy_abs + half_width, self.l_y), min(self.fz_abs + half_width, self.l_z)])
        else:
            low = np.array([max(self.fx_abs - half_width, 0.0), max(self.fy_abs - half_width, 0.0), 0.0])
            high = np.array([min(self.fx_abs + half_width, self.l_x), min(self.fy_abs + half_width, self.l_y), reach])
            if self.direction == "bottom":
                low[2], high[2] = self.l_z - reach, self.l_z
        return low, high

    def draw_nocarrier3D(self, path):
        """Draw the pair density [um^-3] at the centres of 50^3 cells of the
        drawn box as `pair_density_3d`: a point at every cell that holds a
        tenth of the highest density or more, coloured by its density."""
        low, high = self._drawn_box()
        x, y, z = (
            low[a] + (np.arange(50) + 0.5) * (high[a] - low[a]) / 50 for a in range(3)
        )
        x, y, z = np.meshgrid(x, y, z, indexing="ij")
        if self.direction == "edge":
            s = x
            r = np.sqrt((y - self.fy_abs) ** 2 + (z - self.fz_abs) ** 2)
        elif self.direction == "top":
            s = z
            r = np.sqrt((x - self.fx_abs) ** 2 + (y - self.fy_abs) ** 2)
        else:
            s = self.l_z - z
            r = np.sqrt((x - self.fx_abs) ** 2 + (y - self.fy_abs) ** 2)
        grid = self.pair_density(s, r)
        # only the beam is drawn: cells under a tenth of the highest density stay empty
        shown = (grid >= 0.1 * grid.max()) & (grid > 0)
        figure, flat = figures.new()
        flat.remove()
        axis = figure.add_subplot(projection="3d")
        points = axis.scatter(
            x[shown],
            y[shown],
            z[shown],
            c=grid[shown],
            cmap="viridis",
            s=2,
            depthshade=False,
        )
        axis.set_xlim(low[0], high[0])
        axis.set_ylim(low[1], high[1])
        axis.set_zlim(low[2], high[2])
        axis.set_xlabel(figures.label("x", "um"))
        axis.set_ylabel(figures.label("y", "um"))
        axis.set_zlabel(figures.label("z", "um"))
        figure.colorbar(points, ax=axis, pad=0.12).set_label("Pair density [μm⁻³]")
        figures.save(figure, path, "pair_density_3d")

    def draw_nocarrier2D(self, path):
        """Draw the pair density [um^-3] on the x-z plane through the axis at
        y = fy_abs, on 200 x 200 cells of the drawn box, as `pair_density`;
        a cell without pairs stays blank."""
        low, high = self._drawn_box()
        x_edges = np.linspace(low[0], high[0], 201)
        z_edges = np.linspace(low[2], high[2], 201)
        # the coordinate along the path s and the distance r from the axis
        # follow from x and z
        x = ((x_edges[1:] + x_edges[:-1]) / 2)[:, None]
        z = ((z_edges[1:] + z_edges[:-1]) / 2)[None, :]
        if self.direction == "edge":
            grid = self.pair_density(x, np.abs(z - self.fz_abs))
        elif self.direction == "top":
            grid = self.pair_density(z, np.abs(x - self.fx_abs))
        else:
            grid = self.pair_density(self.l_z - z, np.abs(x - self.fx_abs))
        figure, axis = figures.new()
        shown = axis.pcolormesh(
            x_edges, z_edges, np.ma.masked_less_equal(grid, 0).T, cmap="viridis"
        )
        figure.colorbar(shown, ax=axis).set_label("Pair density [μm⁻³]")
        axis.set_xlabel(figures.label("x", "um"))
        axis.set_ylabel(figures.label("z", "um"))
        figures.save(figure, path, "pair_density")
