# Transient Current Technique Test (`bench/tct`)

`tct` (Transient Current Technique, in the `raser_bench` package) is centered on the device under test specified on the command line and scans the focal position of a fixed laser relative to the device. It reads device, laser, and electronics configurations from [detector components (`components/device`)](../components/device.md), the laser definitions in [energy deposition components (`components/deposit`)](../components/deposit.md), [front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), and [trigger components (`components/trigger`)](../components/trigger.md), moves the laser position relative to the device point by point, executes the same eight stages as [`signal`](signal.md) at each position, and outputs the initial carrier distribution, induced-current waveforms, readout voltage waveforms, digital waveforms, reconstructed features, at each focal position, and trend plots of collection efficiency and time resolution against the scanned key.

## Setup and Standard Practice

### Standard Practice and Physical Model

In Transient Current Technique (TCT) measurements, a focused picosecond or femtosecond pulsed laser illuminates a semiconductor detector from the top face (Top-TCT), bottom face (Bottom-TCT), or polished edge (Edge-TCT). A three-axis precision translation stage shifts the laser focus coordinates relative to the device point by point, recording the transient induced-current waveforms and integrated charge produced as electron-hole pairs excited at each spatial position drift in the electric field, thereby measuring the internal electric field profile, depletion thickness, carrier drift velocity, and spatial variation of charge collection.

In RASER, the absolute coordinates $(x_{\text{focus}}, y_{\text{focus}}, z_{\text{focus}})$ of the laser focus in the device coordinate system $[0, l_x] \times [0, l_y] \times [0, l_z]$ (in $\mu\text{m}$) and the Gaussian beam radius $w(s)$ along the beam-path coordinate $s$ (in $\mu\text{m}$) are:

$$(x_{\text{focus}},\, y_{\text{focus}},\, z_{\text{focus}}) = \bigl(\text{fx\_rel}\cdot l_x,\; \text{fy\_rel}\cdot l_y,\; \text{fz\_rel}\cdot l_z\bigr) \tag{1}$$

$$w_0 = \frac{\text{FWHM}_{\text{sp}}}{\sqrt{2\ln 2}}, \qquad l_R = \frac{\pi w_0^2 n}{\lambda}, \qquad w^2(s) = w_0^2\!\left[1 + \left(\frac{s - s_{\text{focus}}}{l_R}\right)^2\right] \tag{2}$$

The electron-hole pair line densities (per meter) integrated over the beam cross section at path position $s$ for single-photon absorption (`"SPA"`) and two-photon absorption (`"TPA"`) are respectively:

$$\left(\frac{dN}{ds_{\text{m}}}\right)_{\text{SPA}} = \alpha\,\frac{E_{\text{pulse}}}{E_{\text{ph}}}\,\exp\!\left(-\alpha\,s \times 10^{-6}\right), \qquad E_{\text{ph}} = \frac{h c}{\lambda \times 10^{-6}} \tag{3}$$

$$\left(\frac{dN}{ds_{\text{m}}}\right)_{\text{TPA}} = \frac{\beta_2\,E_{\text{pulse}}^2\,\exp\!\left(-2\alpha\,s \times 10^{-6}\right)}{2\,E_{\text{ph}}\,\pi\,w^2(s)\times 10^{-12}}\sqrt{\frac{2\ln 2}{\pi}}\,\frac{1}{\text{FWHM}_t} \tag{4}$$

Convolving the instantaneous-injection drift induced current $I_{e,a}$ (in $\text{A}$) in time bin $a$ on electrode $e$ discretely with the normalized Gaussian laser temporal pulse $P(t)$ gives the output current waveform $I^{\text{conv}}_{e,b}$:

$$P(t) = \frac{2\sqrt{\ln 2}}{\sqrt{\pi}\,\text{FWHM}_t}\exp\!\left(-\frac{4\ln 2\,t^2}{\text{FWHM}_t^2}\right), \qquad I^{\text{conv}}_{e, b} = \sum_{a=0}^{n_{\text{bin}}-1} I_{e, a}\,p_{a - b} \tag{5}$$

where:

- $l_x, l_y, l_z$: full dimensions of the device under test along the $x$, $y$, and $z$ directions, $\mu\text{m}$;
- $\text{fx\_rel}, \text{fy\_rel}, \text{fz\_rel}$: dimensionless normalized coordinates of the focus relative to the device dimensions;
- $\text{FWHM}_{\text{sp}}$: spatial full width at half maximum `spacial_FWHM` of the Gaussian spot at focus, $\mu\text{m}$;
- $w_0$, $w(s)$: beam waist radius at focus and beam radius at path coordinate $s$, $\mu\text{m}$;
- $n$: refractive index `refractionIndex` of the device material at the laser wavelength (dimensionless);
- $\lambda$: laser wavelength, $\mu\text{m}$ (obtained by multiplying `wavelength` [$\text{nm}$] from the component file by $10^{-3}$);
- $l_R$: Rayleigh length `l_Rayleigh` inside the medium, $\mu\text{m}$ (computed from Eq. (2) when not explicitly given in the component file);
- $s_{\text{focus}}$: distance from the entrance surface to the focus along the beam propagation direction, $\mu\text{m}$;
- $\alpha$: linear (single-photon) absorption coefficient `alpha`, $\text{m}^{-1}$ (when omitted from the component file: for silicon, obtained by log interpolation of `raser/components/laser/absorption/Si.txt` multiplied by $100$; for silicon carbide, calculated from the 4H-SiC indirect absorption model at the device temperature, see [`core/deposit`](../core/deposit.md) Eqs. (7a) and (7b));
- $\beta_2$: two-photon absorption coefficient `beta_2`, $\text{m/W}$;
- $E_{\text{pulse}}$: single laser pulse energy `pulse_energy`, $\text{J}$; $E_{\text{ph}}$ is the single-photon energy, $\text{J}$ ($h = 6.626\times 10^{-34}\ \text{J}\cdot\text{s}$, $c = 2.998\times 10^{8}\ \text{m/s}$);
- $\text{FWHM}_t$: laser temporal pulse full width at half maximum `temporal_FWHM`, $\text{s}$;
- $(dN/ds_{\text{m}})_{\text{SPA}}$, $(dN/ds_{\text{m}})_{\text{TPA}}$: electron-hole pairs generated per meter at path coordinate $s$ by single-photon and two-photon absorption, $\text{m}^{-1}$;
- $P(t)$: laser temporal pulse envelope `timePulse(t)`, $\text{s}^{-1}$; $p_k$ is the dimensionless pulse weight integrated over integer time-bin offset $k$ by `pulse_in_bins`;
- $I_{e,a}$, $I^{\text{conv}}_{e,b}$: bin-averaged induced current on electrode $e$ in time bins $a$ and $b$ before and after convolution, $\text{A}$; $n_{\text{bin}}$ is the total number of time bins in the window (dimensionless).

Eqs. (1)–(4) are implemented by `LaserInjection` (whose `deposits()` records one pulse as event `0` together with each group's `t_fwhm`) and `absorption_coefficient` in [`core/deposit/laser.py`](../core/deposit.md); $P(t)$ of Eq. (5) and the convolution are implemented by `gaussian_pulse`, `pulse_in_bins`, `CalCurrentLaser`, and `write_laser_deposit_currents` (which reads event `0` back from `deposit.h5` via `laser_event`, drifts and convolves groups of each `t_fwhm` separately, sums them onto one time axis, and atomically replaces the output) in [`core/current/cal_current.py`](../core/current.md). Standard TCT and Edge-TCT methods for measuring internal electric fields and charge collection in semiconductor detectors are described in Ref. [1] (V. Eremin, N. Strokan, E. Verbitskaya, Z. Li, “Development of transient current and charge techniques for the measurement of effective net concentration of ionized charges (Neff) in the space charge region of p-n junction detectors”, *Nucl. Instrum. Methods Phys. Res. A* 372 (1996) 388, doi:10.1016/0168-9002(95)01295-8) and Ref. [2] (G. Kramberger et al., “Investigation of Irradiated Silicon Detectors by Edge-TCT”, *IEEE Trans. Nucl. Sci.* 57 (2010) 2294, doi:10.1109/TNS.2010.2051957).

### Incidence Directions and Beam-Path Geometry

`LaserInjection._beam_frame` supports three laser incidence directions without launching Geant4, constructing the optical path directly in the device coordinate system $[0, l_x] \times [0, l_y] \times [0, l_z]$ (in $\mu\text{m}$):

- **Top incidence (`"direction": "top"`)**: the beam enters from the top face $z = 0$ along $+z$, with total path length inside the device $L = l_z$ ($\mu\text{m}$), focus distance from the entrance surface $s_{\text{focus}} = z_{\text{focus}}$, and beam cross section centered at $(x_{\text{focus}}, y_{\text{focus}})$; typically scans lateral positions `fx_rel`, `fy_rel` and focus depth `fz_rel`.
- **Bottom incidence (`"direction": "bottom"`)**: the beam enters from the bottom face $z = l_z$ along $-z$, with total path length inside the device $L = l_z$ ($\mu\text{m}$), focus distance from the entrance surface $s_{\text{focus}} = l_z - z_{\text{focus}}$, beam cross section centered at $(x_{\text{focus}}, y_{\text{focus}})$, and path distance $s$ corresponding to device coordinate $z = l_z - s$.
- **Edge incidence (`"direction": "edge"`)**: the beam enters from the side face $x = 0$ along $+x$, with total path length inside the device $L = l_x$ ($\mu\text{m}$), focus distance from the entrance surface $s_{\text{focus}} = x_{\text{focus}}$, and beam cross section centered at $(y_{\text{focus}}, z_{\text{focus}})$; primarily scans beam depth `fz_rel` (or focal depth `fx_rel` along the beam direction).

Each job holds one laser pulse, event `0`; jobs of different seeds at one focal position have the same initial carrier distribution; with stochastic trapping or `trapping_model.spatial_variation.enabled` enabled, the induced currents also vary with the seed. The `current` slice passes its seed to the current calculation, and `current.h5` records the job `seed` and the `event_seed`. Under `"TPA"` mode, single-photon and two-photon groups are convolved by `write_laser_deposit_currents` with their own `t_fwhm` ($\text{FWHM}_t$ and $\text{FWHM}_t / \sqrt{2}$) and summed onto one time axis. Limitations: `write_laser_deposit_currents` calls `CalCurrentLaser` with `diffusion=False` hardcoded, turning off carrier thermal diffusion; plasma screening of the local electric field by high-density photogenerated carriers is not included.

### Execution Steps and Built-in Constants

A job for a single `tct` scan point executes all eight stages in the following order:

1. **Check and solve shared field (`field`)**: before jobs start, the main command checks whether `<project>/field/` contains a field node matching the current device, bias `voltage` ($\text{V}$), and irradiation fluence `irradiation_flux` ($\text{cm}^{-2}$, $1\ \text{MeV}$ neutron-equivalent fluence); if not ready, it computes the field before jobs start and stores it in `<project>/field/nodes/<node>/` (carrying a `.part` suffix while writing, and containing `node.json`).
2. **Generate laser carrier groups (`deposit`)**: the `deposit` stage constructs `Detector` from the device file and calls `laser_deposits` to construct `LaserInjection` from the laser component and print one line naming the laser component, its direction of incidence, its wavelength and the place of the focus (absolute coordinates in $\mu\text{m}$ and `fx_rel`, `fy_rel`, `fz_rel`). For each active absorption mechanism (single-photon when $\alpha \ne 0$, plus two-photon when `tech == "TPA"` and $\beta_2 > 0$), it evaluates the total pair count $N_{\text{tot}}$ inside the device (light beside it does not count) by trapezoidal integration over $\lceil 50 L / \min(L, l_R, 10^6/\alpha) \rceil + 1$ sample points (with $L$ in place of $10^6/\alpha$ when $\alpha = 0$) along the full optical path $L$. The beam cross section is partitioned into `4` equal-fraction concentric rings (normalized radii $\rho_r = \sqrt{-\ln(1 - (r + 0.5)/4)/k}$, $r = 0, 1, 2, 3$, with $k = 2$ for single-photon and $k = 4$ for two-photon) and `8` equal-angle sectors ($\phi_m = (m + 0.5)\pi/4$, $m = 0, \dots, 7$), yielding `32` cells per slab, and sliced along the beam path into $N_{\text{slab}} = \lceil \max(N_{\text{tot}} / \text{pairs\_per\_group},\, \text{groups}) / 32 \rceil$ equal-fraction slabs. At the center of each cell, a carrier group carrying $N_{\text{tot}} / (32 N_{\text{slab}})$ electron-hole pairs is placed at time `central_time` ($\text{s}$); as soon as a cell center falls outside the lateral boundaries of the device, the groups are scattered over the path and the cross section of the device instead (step 4 of "Laser Carrier Groups" in [`core/deposit`](../core/deposit.md)). The groups are recorded as event `0` by `LaserInjection.deposits()`, written to `deposit.h5` in the `deposit` node via `write_deposits`, and initial carrier distribution plots are drawn inside the node by `draw_nocarrier3D` and `draw_nocarrier2D`; a pulse that creates `0` pairs in the device writes a `deposit.h5` without events, and the job ends there normally without running the later stages.
3. **Diffusionless drift, pulse convolution, and plotting (`current`)**: the `current` stage reads event `0` of `deposit.h5` (including each group's `t_fwhm`) from the `deposit` node through `write_laser_deposit_currents` (`laser_event`) and loads the shared field `DevsimField`, performs drift, avalanche multiplication, and Shockley–Ramo induced-current binning inside `CalCurrentLaser` (`diffusion=False`) for each distinct `t_fwhm`, computes the pulse weights of Eq. (5) with $S = \max(1, \lceil 20\,\Delta t_{\text{bin}} / t_{\text{fwhm}} \rceil)$ samples per bin, correlates them with the current waveforms along time, and sums the currents onto one time axis, atomically replaces `current.h5` in the `current` node, and plots the nonzero-electrode induced-current waveforms inside the node.
4. **Front-end circuit readout (`readout`)**: the `readout` stage reads `current.h5` from the `current` node, assembles the device equivalent circuit and `amplifier` subcircuit chain, runs `ngspice` to solve the output voltage waveforms, adds frequency-domain thermal noise using the `readout` noise seed derived from the job seed, and writes `readout.h5` in the `readout` node.
5. **Digitization and triggering (`digitizer`, `trigger`)**: `digitizer` converts analog waveforms into quantized codes according to the analog bandwidth, sampling, and quantization settings of the digitizer component named by `digitizer.device` (such as `MXR608A` in the example configuration, with clock phase and aperture jitter drawn from the `digitizer` seed derived from the job seed) and writes them to `digitizer.h5` in the `digitizer` node, and draws the oscilloscope sample waveforms `samples_<event>` and the histogram `adc_code` of the sampled ADC codes of each channel (the count axis is samples, titled `Samples`) according to `digitizer.plots`; `trigger` decides which events to record according to the trigger conditions and writes the `event` (`int64`) dataset of recorded event IDs to `trigger.h5` in the `trigger` node. The TCT laser pulse is externally synchronized: the built-in template `NJU-PiN` writes `trigger.mode = "all"`, setting no self-trigger threshold, recording every event that stores a waveform (the laser event `event = 0`), writing `NaN` as `trigger_time`, and drawing no pointless single-event `trigger_amplitude`; edge and pattern modes can still be set as described in [Trigger](../core/trigger.md). `tct` uses only the oscilloscope's own trigger, so `trigger.device` must be `null`, and a trigger device is refused while the plan of the run is read, by `--dry-run` as well, before any job starts.
6. **Waveform feature extraction (`reconstruction`)**: the `reconstruction` stage reads the events in `digitizer.h5` recorded by `trigger.h5`, converts quantized codes back to voltage ($\text{V}$) using `lsb_V` and `offset_V` with sampling times `t0 + k·sampling_period`, subtracts the baseline, flips pulse polarity, extracts amplitude, timing quantities, area, and cluster features, marks events with a found seed (amplitude at least `reconstruction.amplitude_threshold`) as `selected`, and writes `reconstruction.h5` in the `reconstruction` node; under the external trigger every recorded event has a row, an event below the amplitude threshold has `selected` false, and when no event is recorded `trigger.h5` holds no event and `reconstruction.h5` is a table of `0` rows, which is a measurement result, not an error.
7. **Per-point and position-scan aggregation (`analysis`)**: the `analysis` stage aggregates the results of each focal scan point, writes per-point `result.json`, `events.h5`, and distribution plots to each scan point's `analysis` node (`nodes/analysis/<node>/`, `analysis/` without a scan, `points/<point>/analysis/` in a scan), a point with fewer than `2` selected events draws no amplitude distribution histogram `amplitude`, a point that recorded no event writes only `result.json`; with two or more finished points it writes the cross-point summary table `points.json` under `<project>/tct/analysis/`, and, when one numeric key is scanned, the trend plots `plots/trend.png` and `plots/trend.pdf` of the collection efficiency and the time resolution of each CFD fraction against it.

The built-in constants in `tct` are listed below:

| Constant or Fixed Item | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| Photon energy constants $h$, $c$ | `6.62607015e-34`, `2.99792458e8` | $\text{J}\cdot\text{s}$, $\text{m/s}$ | `PLANCK_J_S` and `LIGHT_SPEED_M_S` in `src/raser/core/model/constants.py`, Planck constant and speed of light used to compute single-photon energy $E_{\text{ph}} = h c / \lambda$ |
| Optical-path integration subdivision factor | `50` | steps | `src/raser/core/deposit/laser.py`, integration sampling multiplier applied to the optical path length divided by the smallest characteristic scale $\min(L, l_R, 10^6/\alpha)$ |
| `rings`, `sectors` | `4`, `8` | rings, sectors | `src/raser/core/deposit/laser.py`, numbers of equal-fraction concentric rings and angular sectors partitioning the laser cross section (`32` groups per slab) |
| Grid points for the 3D carrier distribution | `50 × 50 × 50` (3D) | points | `src/raser/core/deposit/laser.py`, grid points at which `draw_nocarrier3D` evaluates the volume density |
| Carrier density map grid and transverse range | `200 × 200`, `2` times the maximum spot radius on each side of the optical axis | points, dimensionless | `src/raser/core/deposit/laser.py`, grid point counts and transverse plotting range for volume density calculation in `draw_nocarrier2D` |
| Per-bin pulse convolution sampling multiplier | `20` | points | `src/raser/core/current/cal_current.py`, `pulse_in_bins` requires midpoint-rule spacing inside each bin not to exceed $\text{FWHM}_t / 20$ |
| `t_bin`, `delta_t` | 1D: `5e-12`, `2e-12`; 2D/3D: `10e-12`, `5e-12` | $\text{s}$ | `src/raser/core/current/cal_current.py`, induced-current time-bin width and single drift step |
| `diffusion` | `False` | None | `src/raser/core/current/cal_current.py`, `write_laser_deposit_currents` and `write_laser_currents` hardcode carrier thermal diffusion off |

## Stages and Components Used

### Stages

- [`field`](../stages/field.md): solves or reuses the electric field, weighting field, and device equivalent circuit parameters of the device under test at the target bias and irradiation fluence under `<project>/field/nodes/<node>/`.
- [`deposit`](../stages/deposit.md): reads the laser component, generates laser-injected electron-hole pair carrier groups at each focal position via Eqs. (1)–(4), writes `deposit.h5`, and draws initial carrier distribution plots.
- [`current`](../stages/current.md): reads the laser carrier groups in `deposit.h5`, drifts them in the solved field without diffusion, convolves them with the Gaussian laser temporal envelope via Eq. (5), and writes `current.h5` and current waveform plots.
- [`readout`](../stages/readout.md): feeds the convolved induced current into the device equivalent circuit and front-end amplifier chain, solves output voltage waveforms with `ngspice` and adds circuit thermal noise, and writes `readout.h5`.
- [`digitizer`](../stages/digitizer.md): converts analog waveforms into quantized-code digital waveforms according to the analog bandwidth, sampling rate, and quantization bit depth of the digitizer component named by `digitizer.device` (such as `MXR608A` in the example), and writes `digitizer.h5`.
- [`trigger`](../stages/trigger.md): selects recorded events according to the trigger conditions and writes the `event` (`int64`) dataset of event IDs to `trigger.h5`.
- [`reconstruction`](../stages/reconstruction.md): reads the events in `digitizer.h5` recorded by `trigger`, converts quantized codes back to voltage ($\text{V}$) using `lsb_V` and `offset_V`, extracts pulse amplitude, timing quantities, area, and cluster features, marks events with a found seed as `selected`, and writes `reconstruction.h5`.
- [`analysis`](../stages/analysis.md): aggregates the results of each focal scan point into its own `analysis` node, and, with two or more finished points, writes the cross-point summary table under `<project>/tct/analysis/`, and, when one numeric key is scanned, the trend plots of collection efficiency and time resolution.

### Components

- [Detector components (`components/device`)](../components/device.md): provides dimensions `l_x`, `l_y`, `l_z` ($\mu\text{m}$), material `material`, doping, bias voltage, temperature, irradiation, and avalanche parameters of the device under test (such as `HPK-Si-PiN.json`, `NJU-PiN.json`).
- [Energy deposition components (`components/deposit`)](../components/deposit.md): provides laser component JSONs (such as the top infrared silicon laser `LA01IR_top_Si.json`, edge `LA01IR_edge_Si.json`, red `LA01R_top_Si.json` / `LA01R_bottom_Si.json`, SiC UV laser `PIL037_top_SiC.json` / `PIL037_edge_SiC.json`, silicon two-photon laser `TPA1550_top_Si.json` / `TPA1550_edge_Si.json`) and the intrinsic silicon band-to-band absorption table `raser/components/laser/absorption/Si.txt`.
- [Front-end readout circuit components (`components/readout`)](../components/readout.md): provides SPICE amplifier stages and termination load subcircuits cascaded with `+` (default `SantaCruz+Gali52+Termination50`).
- [Digitizer components (`components/digitizer`)](../components/digitizer.md): provides sampling and quantization settings of an oscilloscope or digitizer board (`digitizer.device` requires a component name, such as `MXR608A` in the example).
- [Trigger components (`components/trigger`)](../components/trigger.md): provides trigger selection condition definitions for standalone trigger devices.

## Usage and Configuration

`tct` and [`signal`](signal.md) are separated by where the carriers come from: a laser pulse uses `tct`, particles deposited through Geant4 use [`signal`](signal.md). In `config.json`, `tct` can scan the focal position (`fx_rel`, `fy_rel`, `fz_rel`), laser keys (such as `pulse_energy` and `wavelength`), and device settings (bias `voltage`, irradiation fluence `irradiation_flux`).

Run `tct` on the device under test with the laser component and position scan list written in the `deposit` section of `config.json` (for example, `"laser": {"name": "PIL037_top_SiC", "fz_rel": [0.1, 0.3, 0.5, 0.7, 0.9]}` to scan the focal depth fraction `fz_rel` relative to device thickness):

```bash
raser tct <device>
raser tct NJU-PiN
```

Following the sectioned format in [Architecture Overview](../architecture.md#project), the configuration structure of the experiment directory `<project>/tct/config.json` is shown below. Only the sections relevant to this page are excerpted below; `tct/config.json` of the built-in template `NJU-PiN` writes out all eight sections in full.

```json
{
  "workflow": "tct",
  "device": "NJU-PiN",
  "field": {
    "voltage": null
  },
  "deposit": {
    "laser": {
      "name": "PIL037_top_SiC",
      "fx_rel": 0.5,
      "fy_rel": 0.5,
      "fz_rel": 0.5
    }
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50"
  }
}
```

When `laser` in the `deposit` section is written as an object containing `name`, `name` selects the laser component and the remaining keys override the identically named keys in that component file, each key having the configuration address `deposit.laser.<key>`, such as `deposit.laser.fz_rel`; when only selecting a component without modifying keys, write it as a string `"laser": "PIL037_top_SiC"`.

The configuration keys users can set in `tct` are listed below (see [Energy Deposition Components (`components/deposit`)](../components/deposit.md#laser-and-absorption-coefficient-table) for laser component key definitions, and [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md) for settings of the remaining stages in their respective sections). "Example Value" shows the value written in `tct/config.json` of the built-in template `NJU-PiN`; if `config.json` is missing a required key, an error is raised naming the missing "section.key":

| Section.Key | Example Value | Unit | Meaning |
| --- | --- | --- | --- |
| `deposit.laser` | `{"name": "PIL037_top_SiC", …}` | None | Laser component name or path; when written as an object containing `name`, the remaining keys override the identically named keys in the component file |
| `deposit.laser.fx_rel` | `0.5` | dimensionless | Relative coordinate of the laser focus along device $x$; absolute position $x_{\text{focus}} = \text{fx\_rel}\cdot l_x$ ($\mu\text{m}$) |
| `deposit.laser.fy_rel` | `0.5` | dimensionless | Relative coordinate of the laser focus along device $y$; absolute position $y_{\text{focus}} = \text{fy\_rel}\cdot l_y$ ($\mu\text{m}$) |
| `deposit.laser.fz_rel` | `0.5` (a list when scanning, such as `[0.1, 0.3, 0.5, 0.7, 0.9]`) | dimensionless | Relative coordinate of the laser focus along device depth $z$; absolute position $z_{\text{focus}} = \text{fz\_rel}\cdot l_z$ ($\mu\text{m}$) |
| `field.voltage` | `null` (uses the bias from the device file) | $\text{V}$ | Reverse bias voltage of the device under test |
| `field.device.srh_lifetime.tau_n`, `field.device.srh_lifetime.tau_p` | Omitted | s | Silicon devices can [set or scan electron and hole lifetimes](../stages/field.md) independently. |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Front-end amplifier and termination load component chain joined by `+` |
| `readout.small_signal` | Omitted (default `false`) | None | Set to `true` for [small-signal convolution](../stages/readout.md). Large pulses may show deviations in nonlinear circuits |
| `readout.amplifier_temperature_K` | Omitted | $\text{K}$ | [Resistor noise temperature](../stages/readout.md) of the amplifier stages and load. Supported chains default to the device temperature for this slot. Omit for chains containing `SantaCruz` to keep their circuit temperature |
| `readout.sheet_resistance` | `null` (uses sheet resistance of the resistive layer in the device file) | $\Omega$ | Overrides the resistive-layer sheet resistance for devices containing `resistive_layer` |
| `readout.pre_window_ns` | `15.0` | $\text{ns}$ | Length of the pre-window (baseline segment): a segment of zero current this long is added before the current window, see [Readout stage](../stages/readout.md) |
| `readout.max_post_window_ns` | `25.0` | $\text{ns}$ | Upper bound of the post-window length: the post-window is the smaller of the settling time of the amplifier chain and this bound; the example uses `25.0` so that `samples_0.png` focuses on the laser pulse (about `0–4 ns`) and the baseline noise before and after it |
| `readout.cable` | `null` (no cable connected) | None | Readout cable component name, or an object containing `name` and `length_m` |
| `deposit.laser.<laser_key>` | omitted (uses value from laser component file) | Key-dependent | Overrides `direction`, `tech`, `wavelength` ($\text{nm}$), `refractionIndex`, `alpha` ($\text{m}^{-1}$), `beta_2` ($\text{m/W}$), `temporal_FWHM` ($\text{s}$), `pulse_energy` ($\text{J}$), `spacial_FWHM` ($\mu\text{m}$), `l_Rayleigh` ($\mu\text{m}$), `central_time` ($\text{s}$), `pairs_per_group` (pairs), or `groups` (groups) in the laser component |

All other parameters (`4` concentric rings $\times$ `8` sectors for laser cross-section partitioning, `50`-fold optical-path integration subdivision, `20`-fold per-bin midpoint sampling for pulse convolution, carrier drift time-window and time-step profiles `t_bin`/`delta_t`, thermal diffusion disabled `diffusion = False`, `50`-bin histogram for the 3D initial carrier distribution, and `200 × 200` grid for the 2D density map) are hardcoded in the source code.

## Outputs

Results are under `<project>/tct/`. The table `points.json` identifies each point's nodes. Stages reuse results by input fingerprint under `nodes/<stage>/<node>/`. Each node has a `node.json` record. See [Results](../architecture.md#results).

With a fixed focus and one job, `current/plots/current_0.png` shows the induced current for the first event. A position scan has one point per laser focus. Its `field/` link selects a shared field under `<project>/field/nodes/<node>/`.

Only points with multiple jobs have numbered directories such as `0/` and `1/` under job-specific stages. In a scan, `points/<point>/` contains that point's stages and its `analysis/` link. For a summary across points, open `analysis/points.json` and `analysis/plots/`.

### Data Files

| Path | Writer Stage | Content and Main Fields | Unit |
| --- | --- | --- | --- |
| `nodes/deposit/<node>/deposit.h5` | [`deposit`](../stages/deposit.md) | Laser-injected carrier groups (recorded as event `event = 0`): attributes `generated_events`, `recorded_events`, `generated_fraction` (`1.0` for a laser); datasets `event`, `count`, `detector`, `x`/`y`/`z`, `x_start`/`y_start`/`z_start`, `t`, `t_fwhm`, `e`, `pairs` | Coordinates $\mu\text{m}$, time $\text{s}$, energy $\text{MeV}$, `pairs` in pairs |
| `nodes/current/<node>/current.h5` | [`current`](../stages/current.md) | Induced-current file after convolution with the pulse temporal envelope: attributes `electrodes`, `dt`; datasets `event`, `t0`, `count`, `pairs`, `sensitive_pairs`, `carriers_without_field`, `charge`, `stored`, `index`, `current` | `dt`, `t0` in $\text{s}$; `charge` in $\text{C}$; `current` in $\text{A}$; `pairs` in pairs |
| `nodes/readout/<node>/readout.h5` | [`readout`](../stages/readout.md) | Output voltage waveform solved through the device equivalent circuit and front-end amplifier chain: attributes `electrodes`, `dt`, `pulse_edge`, `device_circuit`; datasets `event`, `t0`, `count`, `stored`, `index`, `voltage` | `dt`, `t0` in $\text{s}$; `voltage` in $\text{V}$ |
| `nodes/digitizer/<node>/digitizer.h5` | [`digitizer`](../stages/digitizer.md) | Digitized quantized-code waveform: attributes `electrodes`, `sampling_period`, `lsb_V`, `offset_V`, `bits`, `pulse_edge`, `device`; datasets `event`, `t0`, `count`, `stored`, `index`, `clipped`, `code` (`int16`) | `sampling_period`, `t0` in $\text{s}$; `lsb_V`, `offset_V` in $\text{V}$; `bits` in bits; `code` dimensionless |
| `nodes/trigger/<node>/trigger.h5` | [`trigger`](../stages/trigger.md) | Triggered recorded events: datasets `event` (`int64`, event IDs of recorded events) and `trigger_time` (trigger time) | `event` dimensionless, `trigger_time` in $\text{s}$ |
| `nodes/reconstruction/<node>/reconstruction.h5` | [`reconstruction`](../stages/reconstruction.md) | Reconstructed event feature table: attributes `electrodes`, `threshold`, `amplitude_threshold`, `fractions`, `edge`; datasets `event`, `selected`, `cluster_size`, `cluster_center`, `cluster_seed`, `traced`, `baseline`, `noise`, `amplitude`, `above`, `ToA`, `ToT`, `CoG`, `area`, `CFD` | Voltage and thresholds $\text{V}$, time $\text{s}$, area $\text{V}\cdot\text{s}$ |
| `nodes/analysis/<node>/result.json`, `events.h5` (`analysis/` without a scan, `points/<point>/analysis/` in a scan) | [`analysis`](../stages/analysis.md) | Per-focal-point summary result and `selected` event feature table | Voltage $\text{V}$, thresholds $\text{mV}$, time $\text{s}$, efficiency dimensionless |
| `analysis/points.json` | [`analysis`](../stages/analysis.md) | Cross-point summary table written with two or more finished points, one row per point: the scanned keys, `events`, `efficiency`, `efficiency_error`, `selected`, `energy_resolution`, and `sigma68`, `sigma`, `sigma_error` of each timing quantity | Efficiency dimensionless, time $\text{s}$ |

### Plot Files

| Path | Writer Stage / Function | Content | Coordinate and Physical Quantity Units |
| --- | --- | --- | --- |
| `nodes/deposit/<node>/plots/pair_density_3d.png`, `.pdf` | [`deposit`](../stages/deposit.md) (`LaserInjection.draw_nocarrier3D`) | 3D volume density (3D scatter plot on `50 × 50 × 50` grid points, evaluated at each point from the absorption formulas, points under `10%` of the highest value not drawn) of initial electron-hole pairs generated inside the device by the laser pulse | Axes `x [μm]`, `y [μm]`, `z [μm]`; colour scale in pairs per $\mu\text{m}^3$ |
| `nodes/deposit/<node>/plots/pair_density.png`, `.pdf` | [`deposit`](../stages/deposit.md) (`LaserInjection.draw_nocarrier2D`) | Volume density of initial electron-hole pairs on the $y = \text{fy\_rel}\cdot l_y$ $x$-$z$ plane (passing through the optical axis; the nearest side face when that lies beside the device), evaluated on a `200 × 200` grid from the absorption formulas (viridis colormap with a color bar) | Horizontal axis `x [μm]`, vertical axis `z [μm]`, color scale `Pair density [μm⁻³]` |
| `nodes/current/<node>/plots/current_0.png`, `.pdf` (`current_0_electrode_<k>` with several readout electrodes) | [`current`](../stages/current.md) (`draw_currents`) | Induced-current waveforms (`electrons`, `holes`, `total`, plus `gain electrons`, `gain holes` when avalanche is enabled) on the $k$-th nonzero-current electrode (starting from `1`) after convolution with the laser temporal pulse | Horizontal axis `Time [ns]`, vertical axis `Current [μA]` |
| `analysis/plots/trend.png`, `.pdf` | [`analysis`](../stages/analysis.md) | Drawn when one numeric key is scanned: collection efficiency on the left, the time resolution of each CFD fraction on the right, against that key | Horizontal axis the scanned key, left vertical axis dimensionless, right vertical axis $\text{ps}$ |

![NJU-PiN laser-injected 2D carrier distribution](../../images/tct/carriers-2d-NJU-PiN.png)

Volume density of initial electron-hole pairs on the $x$-$z$ plane through the optical axis for `NJU-PiN` illuminated by the top UV laser `PIL037_top_SiC`: the density is concentrated within about `±20 μm` of the axis at `x = 2500 μm` and falls off laterally, runs through `z = 0–100 μm`, and peaks at about `4.6 μm⁻³`.

Drawn by `raser tct NJU-PiN` (solving the shared field automatically before jobs start if not yet ready): `./NJU-PiN/tct/deposit/plots/pair_density.png`; the example does not scan and takes `fx_rel = 0.5`, `fy_rel = 0.5`, `fz_rel = 0.5` from its config.

![NJU-PiN TCT induced current waveform](../../images/tct/current-NJU-PiN.png)

Electron component, hole component, and total induced current on the readout electrode of `NJU-PiN`, with `Time [ns]` on the horizontal and `Current [μA]` on the vertical axis: the total current peaks at about `55 μA` near `1.05 ns`, the electrons are collected by about `1.9 ns`, and the hole tail lasts to about `3.8 ns`.

Drawn by the same `raser tct NJU-PiN` via `write_laser_deposit_currents`: `./NJU-PiN/tct/current/plots/current_0.png`.
