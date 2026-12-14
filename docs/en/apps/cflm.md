# CEPC Fast Luminosity Monitor (`apps/cflm`)

`cflm` (CEPC Fast Luminosity Monitor, in the `raser_app` package) simulates the signal response left in `24` detector pads mounted on both sides of the outer wall of a copper beam pipe after lost electrons from collider bunches strike the beam pipe. Centered on a single detector pad device (Si or 4H-SiC), it reads [detector components (`components/device`)](../components/device.md), the component `source/cflm_p1.json` (copper beam-pipe and lost-electron configuration), [front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), and [trigger components (`components/trigger`)](../components/trigger.md), and executes the seven stages from [`field`](../stages/field.md) through [`reconstruction`](../stages/reconstruction.md) in sequence: all pads share the same single-pad [`field`](../stages/field.md) node, each job has `1` [`deposit`](../stages/deposit.md) node (running Geant4 once to compute energy deposition across all `24` pads and writing it to a single `deposit.h5`), while [`current`](../stages/current.md), [`readout`](../stages/readout.md), [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md), and [`reconstruction`](../stages/reconstruction.md) are expanded by `chain.expand` into `24` per-pad slices each—`current.<pos>`, `readout.<pos>`, `digitizer.<pos>`, `trigger.<pos>`, and `reconstruction.<pos>`—across the `24` pad positions `<pos>` (`I_-3_0` through `II_2_1`), with each slice writing `current.<pos>.h5`, `readout.<pos>.h5`, `digitizer.<pos>.h5`, `trigger.<pos>.h5`, and `reconstruction.<pos>.h5` into its own `nodes/<stage>/<node>/` node; it outputs the induced current, readout voltage waveform, and reconstruction feature table on each pad. Limitation: `cflm` is not yet wired to [`analysis`](../stages/analysis.md) (`Cflm.stages` omits `analysis` and `Workflow.analysis` is `None`), and multi-pad summaries in generic `analysis` (such as per-pad summaries for cflm) are not yet implemented.

## Setup and Standard Practice

### Standard Practice and Coordinate Transformation

In a circular electron-positron collider (CEPC), radiative Bhabha scattering or beam losses near the interaction region produce high-energy lost electrons that deviate from the beam envelope. These lost electrons strike the inner wall of the copper beam pipe at shallow grazing angles and initiate electromagnetic showers inside the pipe wall, with secondary electrons, positrons, and $\gamma$ photons emerging from the outer wall. The Fast Luminosity Monitor (CFLM) mounts symmetric arrays of fast radiation-hard semiconductor detector pads (such as 4H-SiC PiN diodes) on the left and right outer walls of the copper beam pipe to measure the pulse amplitude and arrival time on each pad bunch by bunch, monitoring collision luminosity and the spatial distribution of beam losses in real time.

In `src/raser_app/cflm/cflm_p1.py` and `deposits.py`, `24` detector pads of size $l_x \times l_y \times l_z$ (in $\mu\text{m}$) are arranged on both sides of the copper beam-pipe outer wall with position labels `<side>_<i>_<j>`. The center position $(x_{\text{pad}}, y_{\text{pad}}, z_{\text{pad}})$ of pad `(side, i, j)` in the global beam-pipe coordinate system (in $\mu\text{m}$) is:

$$x_{\text{pad}} = s_{\text{side}}\!\left(1000\,R_{\max} + \frac{l_z}{2}\right), \qquad y_{\text{pad}} = (i + 0.5)\,l_x, \qquad z_{\text{pad}} = 1000\,z_{\text{from}} + (j + 0.5)\,l_y \tag{1}$$

After rotating the pad logical volume by $3\pi/2\ \text{rad}$ ($270^\circ$) around the global $Z$ axis, it is placed flush against the outer wall of the copper pipe at $|X| = 1000\,R_{\max}$. The global step-start coordinates $(X, Y, Z)$ (in $\mu\text{m}$) recorded by Geant4 are transformed into the pad's local coordinate system $(x, y, z)$ (in $\mu\text{m}$) by `pad_frame`:

$$x = \frac{l_x}{2} - Y + (i + 0.5)\,l_x, \qquad y = \frac{l_y}{2} + Z - \bigl(1000\,z_{\text{from}} + (j + 0.5)\,l_y\bigr), \qquad z = s_{\text{side}}\,X - 1000\,R_{\max} \tag{2}$$

where:

- $\text{side} \in \{\text{"I"}, \text{"II"}\}$: identifier for the two sides of the beam pipe; the sign factor $s_{\text{side}}$ is $-1$ on side `"I"` ($-x$ side) and $+1$ on side `"II"` ($+x$ side);
- $i \in \{-3, -2, -1, 0, 1, 2\}$: index `pixelAreaYIndex` of the `6` pad rows along the vertical direction (global $y$ axis) (dimensionless);
- $j \in \{0, 1\}$: index `pixelAreaZIndex` of the `2` pad columns along the beam direction (global $z$ axis) (dimensionless);
- $R_{\max}$: outer radius `pipe.Rmax` of the copper beam pipe, $\text{mm}$ (default $31\ \text{mm}$, multiplied by $1000$ to give $31000\ \mu\text{m}$);
- $z_{\text{from}}$: starting $z$ coordinate `pads_from_z_mm` of the pad array along the beam direction, $\text{mm}$ (default $225\ \text{mm}$, multiplied by $1000$ to give $225000\ \mu\text{m}$);
- $l_x, l_y, l_z$: full three-dimensional dimensions of a single pad device (`Detector`), $\mu\text{m}$; in `cflmDetectorConstruction.pads`, the `G4Box` half-dimensions are defined as $(l_x/2,\, l_z/2,\, l_y/2)$ and rotated by $3\pi/2\ \text{rad}$ around the global $Z$ axis, aligning the pad's $l_x$ with global $y$, $l_y$ with global $z$ (beam direction), and thickness $l_z$ with global $\pm x$ (outward normal to the pipe wall);
- $(X, Y, Z)$: position of the Geant4 step start `point_in` in the global beam-pipe coordinate system, $\mu\text{m}$;
- $(x, y, z)$: pad-local coordinates written to `deposit.h5`, $\mu\text{m}$, with $x \in [0, l_x]$, $y \in [0, l_y]$, and depth $z \in [0, l_z]$ pointing inward into the pad from the entrance surface ($z = 0$) flush against the outer copper pipe wall.

Eq. (1) is implemented by `cflmDetectorConstruction.pads` in `src/raser_app/cflm/cflm_p1.py`, and Eq. (2) is implemented by `pad_frame` in `src/raser_app/cflm/deposits.py`. `cflm` uses the same UCSC (`SantaCruz`) plus wideband amplifier readout chain as the 4H-SiC PIN time-resolution study in Ref. [1] (T. Yang et al., “Time Resolution of the 4H-SiC PIN Detector”, *Front. Phys.* 10 (2022) 718071, doi:10.3389/fphy.2022.718071).

### Copper Beam Pipe, 24 Pads, and Lost-Electron Configuration (`cflm_p1.json`)

The component `src/raser_app/cflm/components/source/cflm_p1.json` and `cflm_p1.py` define the Geant4 beam-pipe geometry and lost-electron particle gun parameters. Like `bmos`, `cflm` registers `src/raser_app/cflm` as its own component root (`Cflm.components = ("raser_app/cflm",)`), `deposit.source` in `config.json` names it by its component name `cflm_p1`; before the jobs start, the command reads it through the common component loader (`load_component("source", "cflm_p1")`, see [Common Infrastructure (`supports`)](../supports/README.md)) into the inputs of the `deposit` slice, and `deposits.py` uses only that recorded copy; when the content of the file changes, the `deposit` node changes and no old result is reused. The lookup order: first the current project's `components/source/cflm_p1.json`, then the copy of `cflm` itself, then `RASER_COMPONENT_PATH`, and last the packaged `raser/components/source/`; a file of the same name in the project replaces the copper beam pipe and lost-electron configuration:

- **World and copper beam pipe (`world`, `pipe`, `vacuum`)**:
  - World cube `world`: material `"G4_AIR"`, half-dimensions $2000\ \text{mm} \times 2000\ \text{mm} \times 2000\ \text{mm}$;
  - Copper beam pipe `pipe`: `G4Tubs` cylindrical tube, material `"G4_Cu"`, inner radius `Rmin = 28` $\text{mm}$, outer radius `Rmax = 31` $\text{mm}$ (wall thickness $3\ \text{mm}$), full length `Pipe_Z = 700` $\text{mm}$ (half-length $350\ \text{mm}$), starting azimuth `PipeSphi = 0` $\text{deg}$, span angle `PipeDphi = 360` $\text{deg}$, center coordinates `[0, 0, 250]` $\text{mm}$ (covering $z \in [-100, 600]\ \text{mm}$ along the beam axis);
  - Interior vacuum `vacuum`: `G4Tubs` cylinder, material `"G4_Galactic"`, inner radius `VACmin = 0` $\text{mm}$, outer radius `VACmax = 28` $\text{mm}$, full length `VAC_Z = 700` $\text{mm}$, center coordinates `[0, 0, 250]` $\text{mm}$.
- **24 detector pads (`detector_<side>_<i>_<j>`)**: on each side (`I` at $x \le -31\ \text{mm}$, `II` at $x \ge +31\ \text{mm}$), pads are arranged in $6\text{ rows} \times 2\text{ columns} = 12$ pads (`24` in total), starting along the beam direction at `pads_from_z_mm = 225` $\text{mm}$. `pad_material` supports only device material `material == "Si"` (using `"G4_Si"`) or `"SiC"` (built by the core's `material_of` (`src/raser/core/deposit/geant4/detector_construction.py`) from `SIC`: 4H-SiC density $3.211\ \text{g/cm}^3$ (Ioffe NSM database), Si and C atoms $1 : 1$, i.e. mass fractions Si $0.7005$, C $0.2995$; any other material raises `ValueError`), with maximum step size `maxStep = 2` $\mu\text{m}$ inside each pad.
- **Lost-electron particle gun (`cflmPrimaryGeneratorAction`)**: each run simulates `BeamOn = 1` bunch (event), and each bunch emits `NumofGun = 3` lost electrons (`par_type = "e-"`) simultaneously via `G4ParticleGun`. The kinetic energy `par_energy` ($\text{GeV}$), starting position `par_in` ($\text{mm}$), and momentum direction vector `par_direct` (dimensionless direction components) of the 3 lost electrons are:

| Electron Index | Kinetic Energy `par_energy` ($\text{GeV}$) | Starting Coordinates `par_in` $[X_0, Y_0, Z_0]$ ($\text{mm}$) | Momentum Direction Vector `par_direct` $[d_x, d_y, d_z]$ |
| --- | --- | --- | --- |
| `0` | `21.906` | `[27.913, -2.7834, 98.2917]` | `[0.0321, -0.0023, 21.906]` |
| `1` | `25.9726` | `[-27.893, 2.647, 108.2917]` | `[-0.0483, 0.003, 25.9725]` |
| `2` | `24.7832` | `[27.8585, 2.8364, 78.2917]` | `[0.0434, 0.003, 24.7832]` |

Limitations: `RecordDetector` in `cflm_p1.py` records only the step-start position `point_in` and deposited energy `edep` of each deposition step and does not record the Geant4 global time; `deposits.py` therefore writes a fixed `0.0 s` for the time `t` of all deposition steps, omitting time-of-flight differences among different electrons and secondary shower particles reaching different pads.

### Execution Steps and Built-in Constants

`cflm` is defined in `src/raser_app/cflm/__init__.py`, where `chain.expand(devices, deposit=_deposits, application=cls.application, deposit_keys=("deposit.source",), deposit_kinds=("source",), deposit_counts=())` expands seven stages into slices for all `24` pad positions `PADS` (`I_-3_0` through `II_2_1`; `Cflm.stages` covers `field` through `reconstruction` without `analysis`): each scan point shares `1` single-pad `field` slice (stored in the device project's `field/` nodes); each job has `1` `deposit` slice (`1` `deposit` node writing deposition across all `24` pads into a single `deposit.h5`), plus `24` per-pad slices each for `current.<pos>`, `readout.<pos>`, `digitizer.<pos>`, `trigger.<pos>`, and `reconstruction.<pos>` (`120` position slices in total, each running into its own `nodes/<stage>/<node>/` node), executed in the following order:

1. **Simulate lost electrons in the bunch and write deposition across 24 pads (`deposit` node, `deposits.deposits`)**: constructs a single-pad `Detector`, takes the content of the component `deposit.source` names from the run record (`kwargs["_files"]["source"]`), and calls `cflm_p1.simulate_bunches(g4_dic, seed, my_d)` using the Geant4 `FTFP_BERT` physics list with `G4StepLimiterPhysics`. `simulate_bunches` first claims the one Geant4 run of this process (raising `RuntimeError` when it is already claimed; see step 4 of the "Geant4 branch" in [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md)); whether the run ends or fails midway, the physics list, the geometry, and the action initialization with its actions are given to Geant4 to delete, and the random engine stays until the process ends (CLHEP only borrows its pointer); Python deletes none of them. When the constructor of the detector itself raises, what goes to Geant4 is the physical volumes, logical volumes and solids it had built, and Python deletes the detector. In `bunch_deposits`, it iterates over each bunch and all `24` pads, skipping placeholder steps with `energy <= 0` (pads with no deposit are filled with `[[0, 0, 0]]` and `[0]` in `simulate_bunches`), transforms all valid steps to pad-local coordinates $(x, y, z)$ via `pad_frame` (Eq. (2)), sets `detector` to `<side>_<i>_<j>` and time `t` to `0.0` $\text{s}$, calls `ionized_pairs(event, my_d.material)` (default `fano=True`) to sample electron-hole pair counts `pairs`, and writes `deposit.h5` in the `deposit` node. If no bunch has any valid deposition in any of the 24 pads (`not found.events`), it raises `Ended` to terminate the job early.
2. **Reuse or solve single-pad shared field (`field` node)**: reuses the electric field, weighting field, and equivalent circuit parameters of the single-pad device under `work/<det_name>/field/nodes/<node>/`, shared by all `24` pads; if no field is found, the required field is solved before jobs begin and stored in `field/` of the device project.
3. **24-channel carrier drift (`current.<pos>` slices)**: creates `1` `current.<pos>` slice for each of the `24` pad positions `<pos>` (`I_-3_0` through `II_2_1`), each mapped to its own `nodes/current/<node>/` node with its own derived slice seed; each `current.<pos>` slice first checks whether `deposit.h5` contains deposition steps with `detector == <pos>`; if that pad has no deposition in this job, it returns `{"events": 0}` and writes no `current.<pos>.h5` file; otherwise, it calls `write_induced_currents(..., detector=position)` to drift only the deposition steps belonging to that pad and writes `nodes/current/<node>/current.<pos>.h5` (drawing plots under `plots/` inside that node when `current.plots > 0`).
4. **24-channel electronics readout, digitization, triggering, and event reconstruction (`readout.<pos>`, `digitizer.<pos>`, `trigger.<pos>`, `reconstruction.<pos>` slices)**: each pad position `<pos>` has its own independent slice and its own `nodes/<stage>/<node>/` node in each of these four stages (with its own derived slice seed); when an upstream `<pos>` slice leaves no `.h5` file, the downstream slice immediately returns `{"events": 0}` without writing a `.h5` file; otherwise, each executes in its own node: `readout.<pos>` calls `ngspice` to solve the front-end amplifier chain output voltage waveforms with frequency-domain thermal noise superimposed and writes `readout.<pos>.h5`; `digitizer.<pos>` quantizes the waveforms into codes according to the analog bandwidth, sampling rate, and bit depth and writes `digitizer.<pos>.h5` (see [`stages/digitizer`](../stages/digitizer.md) for the format); `trigger.<pos>` selects recorded events according to the trigger condition and writes `trigger.<pos>.h5` containing the `event` (`int64`) and `trigger_time` (`float64`) datasets; `reconstruction.<pos>` reads the events in `digitizer.<pos>.h5` recorded by `trigger.<pos>.h5`, converts the quantized codes back to voltage ($\text{V}$, with sample timestamps `t0 + k·sampling_period`) using `lsb_V` and `offset_V`, subtracts the baseline in the pre-window to extract amplitude and timing features, marks events where a cluster seed is found as `selected`, and writes `reconstruction.<pos>.h5`.
5. **Analysis (not yet wired)**: `Cflm.stages` omits `analysis` and `Workflow.analysis` is `None`, so running `raser cflm` does not execute `analysis` (`examples/cflm/config.json` keeps `"analysis": {}` only because all eight sections come from `chain.SECTIONS`, leaving that section idle). Limitation: `cflm` is not yet wired to `analysis`, and per-pad summary statistics across the 24 pads in generic `analysis` are not yet implemented.

The built-in constants in `cflm` are listed below:

| Constant or Fixed Item | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `PADS` | `24` positions (`I_-3_0` through `II_2_1`) | count | `src/raser_app/cflm/__init__.py`, tuple of pad positions across 2 sides (`I`, `II`) $\times$ `6` rows (`i = -3..2`) $\times$ `2` columns (`j = 0..1`) |
| Stage slice and node layout | `1` shared `field` slice per scan point; `1` `deposit` slice per job, and `24` `<stage>.<pos>` slices each for `current` through `reconstruction` (`122` slices total); no `analysis` | slices / nodes | `src/raser_app/cflm/__init__.py` and `chain.expand` in `src/raser/stages/chain.py`; the `deposit` node writes a single `deposit.h5`, while each `current.<pos>` through `reconstruction.<pos>` slice writes `.<pos>.h5` in its own `nodes/<stage>/<node>/` node |
| World cube half-side | `2000` | $\text{mm}$ | `src/raser_app/cflm/cflm_p1.py`, half-dimensions of the Geant4 world volume |
| Beam-pipe and pad rotation angle | `3 * pi / 2` (`270`) | $\text{rad}$ ($\text{deg}$) | `src/raser_app/cflm/cflm_p1.py`, rotation angle around the $Z$ axis aligning pad local coordinates flush against both outer walls of the copper pipe |
| Geant4 `"SiC"` density and stoichiometry | `3.211` (Ioffe NSM database), atoms `1 : 1` (mass fractions Si `0.7005`, C `0.2995`) | $\text{g/cm}^3$ | `SIC` in `src/raser/core/deposit/geant4/detector_construction.py`, from which cflm's `pad_material` builds the silicon carbide pad material with `material_of` |
| Fixed deposition-step time `t` | `0.0` | $\text{s}$ | `src/raser_app/cflm/deposits.py`, fixed timestamp written to `deposit.h5` because `cflm_p1` deposition steps carry no timestamps |

## Stages and Components Used

### Stages

- [`deposit`](../stages/deposit.md): replaces standard single-device deposition with `src/raser_app/cflm/deposits.py`, with `1` node per job, simulating lost-electron showers in the copper beam-pipe geometry and writing deposition steps for all `24` pads into a single `deposit.h5`.
- [`field`](../stages/field.md): reuses the field node of a single pad device under `work/<det_name>/field/nodes/<node>/`, shared by all `24` pads; if no field is found, it is solved before jobs begin and stored in `field/` of the device project.
- [`current`](../stages/current.md): `1` `current.<pos>` slice (and its own node) per each of the `24` pad positions `<pos>`, filtering deposition steps belonging to that pad in `deposit.h5`, drifting carriers in the shared field, and writing `current.<pos>.h5` in that node (no `.h5` written when that pad has no deposition).
- [`readout`](../stages/readout.md): `1` `readout.<pos>` slice (and its own node) per each of the `24` pad positions, feeding induced currents of pads with `current.<pos>.h5` into the device equivalent circuit and front-end amplifier chain, solving output voltage waveforms with frequency-domain thermal noise superimposed, and writing `readout.<pos>.h5`.
- [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md): `1` `digitizer.<pos>` slice and `1` `trigger.<pos>` slice (each with its own node) per each of the `24` pad positions, performing digitization sampling and quantization on pads with upstream files to write `digitizer.<pos>.h5`, then selecting recorded events by the trigger condition to write `trigger.<pos>.h5`.
- [`reconstruction`](../stages/reconstruction.md): `1` `reconstruction.<pos>` slice (and its own node) per each of the `24` pad positions, reading events in each pad's `digitizer.<pos>.h5` recorded by `trigger.<pos>.h5`, converting quantized codes back to voltage ($\text{V}$), extracting pulse amplitude, `ToA`, `ToT`, `CoG`, `area`, and `CFD` feature tables, and writing `reconstruction.<pos>.h5`.
- [`analysis`](../stages/analysis.md): `cflm` is not yet wired to `analysis` (`Cflm.stages` omits this stage and `Workflow.analysis` is `None`), so this stage is not run. Limitation: multi-electrode and multi-position statistics (such as per-pad summaries for cflm) are not yet implemented.

### Components

- [Detector components (`components/device`)](../components/device.md): provides single-pad dimensions `l_x`, `l_y`, `l_z` ($\mu\text{m}$), material `material` (`"Si"` or `"SiC"`), doping, bias voltage, and temperature definitions (such as `NJU-PiN.json`, `HPK-Si-PiN.json`).
- [Energy deposition components (`components/deposit`)](../components/deposit.md): the component `src/raser_app/cflm/components/source/cflm_p1.json` defines the copper beam pipe, vacuum, and parameters of the 3 high-energy lost electrons.
- [Front-end readout circuit components (`components/readout`)](../components/readout.md): provides SPICE amplifier stages and termination load subcircuits cascaded with `+` (default `SantaCruz+Gali52+Termination50`).
- [Digitizer components (`components/digitizer`)](../components/digitizer.md) and [trigger components (`components/trigger`)](../components/trigger.md): provides digitization sampling/quantization and trigger threshold definitions.

## Usage and Configuration

Run the `cflm` application, or edit `config.json` to modify thresholds and write lists in scannable stage sections to scan bias voltage (e.g., `"voltage": [-300, -500]` in `field`), device, and front-end amplifier parameters (the device is specified in `config.json`, not as a positional CLI argument, and can serve as a scan axis; see [Command-Line Interface](../cli.md#commands) for CLI usage):

```bash
raser cflm
```

Following the sectioned format in [Architecture Overview](../architecture.md#project), the configuration structure of the experiment directory `work/cflm/config.json` is shown below. Only the sections relevant to this page are excerpted here; `examples/cflm/config.json` specifies all eight sections in full.

```json
{
  "workflow": "cflm",
  "device": "NJU-PiN",
  "field": {
    "voltage": -500.0,
    "irradiation_flux": null
  },
  "current": {
    "plots": 0
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50",
    "sheet_resistance": null
  },
  "reconstruction": {
    "threshold": 10.0,
    "amplitude_threshold": 10.0,
    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
    "edge": null
  }
}
```

The configuration keys users can set in the `cflm` workflow and the setup keys in `src/raser_app/cflm/components/source/cflm_p1.json` are listed below (see [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md#settings) for details of each stage's settings). For stage settings, "Value in Example" lists the values written in `examples/cflm/config.json`, and an error naming the missing `section.key` is raised if a required key is missing from `config.json`; for `cflm_p1.json` keys, the values listed are those in the file:

| Section.Key | Value in Example | Unit | Meaning |
| --- | --- | --- | --- |
| `field.voltage` | `-500.0` (uses the bias voltage in the device file when `null`) | $\text{V}$ | Reverse bias voltage shared by all 24 pads |
| `field.irradiation_flux` | `null` (uses the irradiation fluence in the device file, or `0` if the device file has no irradiation block) | $\text{cm}^{-2}$ | Irradiation fluence shared by all 24 pads ($1\ \text{MeV}$ neutron-equivalent fluence) |
| `deposit.source` | `"cflm_p1"` | None | Component name of the copper beam-pipe and lost-electron configuration (`components/source/<name>.json`); required, and a missing one raises `config.json has no deposit.source` |
| `current.plots` | `0` | bunches | Number of leading bunches with deposition per pad position for which carrier drift path and current plots are drawn |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Front-end amplifier and termination load component chain joined by `+` |
| `readout.sheet_resistance` | `null` (uses the resistive-layer sheet resistance in the device file) | $\Omega$ | Overrides the resistive-layer sheet resistance for pad devices containing `resistive_layer` |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | Threshold-crossing level for extracting `ToA`, `ToT`, `CoG`, `area`, and adding neighboring electrodes to a cluster |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | Amplitude threshold for cluster seed channels; events recorded by `trigger` in which a seed is found are marked as `selected` (whether an event is recorded is decided by `trigger`) |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | dimensionless | List of amplitude fractions for constant-fraction timing (`CFD`); each entry must lie in the open interval `(0, 1)` |
| `reconstruction.edge` | `null` (inherits `pulse_edge` written by `readout`) | None | Pulse edge direction on which thresholds act, `"rising"` or `"falling"` |
| `pipe`, `vacuum`, `world` (`cflm_p1.json`) | `G4_Cu` ($R_{\min}=28$, $R_{\max}=31$, $Z=700\ \text{mm}$), `G4_Galactic`, `"G4_AIR"` | $\text{mm}$, $\text{deg}$ | Copper beam pipe, interior vacuum cylinder, and world material definitions |
| `pads_from_z_mm` (`cflm_p1.json`) | `225` | $\text{mm}$ | Starting $z$ coordinate of the 24 pads along the beam direction |
| `BeamOn`, `NumofGun` (`cflm_p1.json`) | `1`, `3` | bunches, particles | Number of bunches simulated per job and number of lost electrons emitted simultaneously per bunch |
| `par_type`, `par_energy`, `par_in`, `par_direct`, `maxStep` (`cflm_p1.json`) | `"e-"`, `[21.906, 25.9726, 24.7832]`, 3 origin/direction sets, `2` | None, $\text{GeV}$, $\text{mm}$, dimensionless, $\mu\text{m}$ | Lost-electron particle type, per-particle kinetic energies, starting coordinates, momentum directions, and maximum step size inside pads |

All other parameters (naming of the 24 pad positions `I_-3_0` through `II_2_1` and the 6-row × 2-column index ranges, world cube half-side `2000 mm`, $Z$-axis rotation angle $3\pi/2\ \text{rad}$, fixed deposition-step time `0.0 s`, Fano sampling switch `fano = True`, drift time-window and time-step profiles, `ngspice` noise-analysis frequency range and front-end temperature of `27 °C`) are hardcoded in the source code.

All pads belong to the `Device` slot. Setting `"Device.full_scale_V": 0.08` in the `digitizer` section applies that full scale to every pad. See [Digitizer Stage](../stages/digitizer.md#full-scale-by-slot).

## Outputs

Results are stored under `work/cflm/` (see [Architecture Overview](../architecture.md#results) for the storage layout): per-stage nodes are in `work/cflm/nodes/<stage>/<node>/` (each containing a `node.json`; per job, `deposit` occupies `1` node while `current`, `readout`, `digitizer`, `trigger`, and `reconstruction` each occupy `24` nodes across the `24` pad positions `<pos>`, stored under `stage_of("<stage>.<pos>") == "<stage>"` by their individual fingerprints), per-scan-point views are at `work/cflm/points/latest/<point>/deposit/<job>` and `work/cflm/points/latest/<point>/<stage>.<pos>/<job>` (symlinks, with `points/latest/<point>/field` being a single symlink to the shared field node), the parameter table is `work/cflm/points.json`, and the single-pad device's field nodes are stored under `work/<device>/field/nodes/<node>/`; because `analysis` is not wired, no `analysis` nodes, `points/latest/<point>/analysis`, or `work/cflm/analysis/` are created.

### Data and Plot Files

`<pos>` ranges over the `24` pad position names from `I_-3_0` through `II_2_1` (each `current` through `reconstruction` file below is written inside its own `<stage>.<pos>` slice node `<node>`):

| Filename | Writer Stage / Script | Content and Main Fields | Unit |
| --- | --- | --- | --- |
| `nodes/deposit/<node>/deposit.h5` | [`deposit`](../stages/deposit.md) (`src/raser_app/cflm/deposits.py`) | Energy deposition steps across all `24` pads recorded in one Geant4 run: attributes `generated_events` (equal to `BeamOn`), `recorded_events`, `generated_fraction` (`1.0`; `emission_probability` is planned and not yet implemented in the current code); datasets `event`, `count`, `detector` (`<side>_<i>_<j>`), pad-local coordinates `x`/`y`/`z`, fixed time `t = 0.0`, `e`, `pairs` | Coordinates $\mu\text{m}$, time $\text{s}$, energy $\text{MeV}$, `pairs` in pairs |
| `nodes/current/<node>/current.<pos>.h5` | [`current`](../stages/current.md) | Induced current and net charge on pad `<pos>` for bunches with deposition (if that pad has no deposition, no corresponding `.h5` is written): attributes `electrodes`, `dt`; datasets `event`, `t0`, `count`, `pairs`, `sensitive_pairs`, `carriers_without_field`, `charge`, `stored`, `index`, `current` | `dt`, `t0` in $\text{s}$; `charge` in $\text{C}$; `current` in $\text{A}$ |
| `nodes/readout/<node>/readout.<pos>.h5` | [`readout`](../stages/readout.md) | Output voltage waveform on pad `<pos>` solved through the device equivalent circuit and front-end amplifier chain with frequency-domain thermal noise added (if no corresponding current file exists, no corresponding `.h5` is written): attributes `electrodes`, `dt`, `pulse_edge`, `device_circuit`; datasets `event`, `t0`, `count`, `stored`, `index`, `voltage` | `dt`, `t0` in $\text{s}$; `voltage` in $\text{V}$ |
| `nodes/digitizer/<node>/digitizer.<pos>.h5` | [`digitizer`](../stages/digitizer.md) | Digital waveform on pad `<pos>` after analog bandwidth filtering, sampling, and quantization (if no corresponding readout file exists, no corresponding `.h5` is written; see [`stages/digitizer`](../stages/digitizer.md) for the format): attributes `electrodes`, `sampling_period`, `lsb_V`, `offset_V`, `bits`, `pulse_edge`, `device`; datasets `event`, `t0`, `count`, `stored`, `index`, `clipped`, `code` | `sampling_period`, `t0` in $\text{s}$; `lsb_V`, `offset_V` in $\text{V}$; `bits` in bits; `code` dimensionless |
| `nodes/trigger/<node>/trigger.<pos>.h5` | [`trigger`](../stages/trigger.md) | Datasets `event` (`int64`) and `trigger_time` (`float64`) of recorded events selected by the trigger condition on pad `<pos>` (if no corresponding digital waveform file exists, no corresponding `.h5` is written) | Time $\text{s}$ |
| `nodes/reconstruction/<node>/reconstruction.<pos>.h5` | [`reconstruction`](../stages/reconstruction.md) | Reconstructed event feature table for pad `<pos>` from events in `digitizer.<pos>.h5` recorded by `trigger.<pos>.h5` (if no corresponding input exists, no corresponding `.h5` is written): attributes `electrodes`, `threshold`, `amplitude_threshold`, `fractions`, `edge`; datasets `event`, `selected`, `cluster_size`, `cluster_center`, `traced`, `baseline`, `noise`, `amplitude`, `above`, `ToA`, `ToT`, `CoG`, `area`, `CFD` | Voltage and thresholds $\text{V}$, time $\text{s}$, area $\text{V}\cdot\text{s}$ |
| No output files (`analysis` not wired) | [`analysis`](../stages/analysis.md) | Limitation: `Cflm.stages` omits `analysis` and `Workflow.analysis` is `None`; multi-pad summaries for cflm are not yet implemented, so no `analysis` nodes, per-point `analysis` views, or `work/cflm/analysis/` are written. | None |
| `nodes/current/<node>/plots/drift_path_<event>.png`, `.pdf`, `.root` and `current_<event>.png`, `.pdf`, `.root` | [`current`](../stages/current.md) | When `current.plots > 0`, 3D/$x$-$z$ carrier drift path plots and electrode induced-current waveforms drawn inside the `current.<pos>` node for the first `plots` bunches with deposition on pad `<pos>` | Spatial coordinates $\mu\text{m}$, time `Time [ns]`, current `Current [μA]` |
