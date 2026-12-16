# AlGaN/GaN High-Electron-Mobility Transistor (`apps/hemt`)

`raser hemt` solves the DC transfer characteristic of a two-dimensional AlGaN/GaN transistor. The app has the field as its only stage: it reads the device, the drain bias and the gate sweep from `config.json`, records the drain current at each gate voltage, and saves the final potential and electron concentration and an estimate of the excess sheet density at the interface.

## Setup and Standard Practice

The example cross section is 5 µm wide. The AlGaN barrier is 20 nm thick, the GaN buffer is 1980 nm thick, and the Al mole fraction is 0.24. The gate covers 2 to 3 µm along the top surface. The source and drain cover the entire left and right GaN buffer sidewalls, respectively, from the heterointerface to the bottom of the buffer (depths of 20 to 2000 nm). One column of `air` cells outside each wall makes the entire wall a region boundary for the ohmic contact. Air is excluded from the transport solve. The device keeps the regions, contacts and heterointerface in its `mesh.2D_mesh`, whose coordinates are in cm. The two-dimensional drain current is normalized per out-of-plane width. The solver records current in A/cm and reports the transfer curve in mA/mm.

The `drift_diffusion_v1` solver models electron drift and diffusion for a Ga-face pseudomorphic barrier, with continuous electrostatic and electron quasi-Fermi potentials. It uses the DEVSIM approximation to three-dimensional Fermi statistics. A normalized half-Gaussian on the GaN side spreads the polarization sheet charge, with a default width of 5 nm. The results help examine the numerical behavior of the transport model. The model omits hole transport, quantum confinement, self-heating, gate leakage, impact ionization and radiation trapping. The bulk source in the electron continuity equation is $q$ times the region’s [`G_const`](../core/field.md), zero by default.

### Material Formulas

`core/model/hemt_material_params.py` computes the regional material parameters at 300 K from the Al mole fraction $x$, crystal face, strain and literature set, for the field solve to write into DEVSIM. GaN corresponds to $x=0$. The example device uses `ambacher_1999`, which interpolates lattice, elastic, piezoelectric and spontaneous-polarization constants by composition. It uses a 1 eV band-gap bowing parameter, a conduction-band offset of 70% of the gap difference, and a Ni gate barrier of $0.84+1.3x$ eV. The relative permittivity is 9.5 for GaN and $9.5-0.5x$ for AlGaN. The Lee set uses its Table 1 parameters for permittivity, polarization and bands, with `eps_GaN` and `eps_AlGaN` of $10$ and $10-1.5x$. $N_c$ uses an electron effective mass of $0.22m_0$; only the Lee band set lets the AlGaN mass vary with composition, as $(0.22+0.11x)m_0$. The valence-band effective density of states $N_v$ is fixed at $4.6\times 10^{19}\ \mathrm{cm^{-3}}$. The Ibbetson band set uses the approximate conduction-band offset and band gap of its $x=0.34$ sample, for $|x-0.34|\le 0.002$ only. The Schottky barrier is $0.84+1.3x$ eV under every set. [Ambacher et al., 1999](https://doi.org/10.1063/1.369664), [Ambacher et al., 2000](https://doi.org/10.1063/1.371866), [K. S. Lee et al., 2002, Table 1](https://doi.org/10.4218/etrij.02.0102.0402), [J. P. Ibbetson et al., 2000](https://doi.org/10.1063/1.126940).

The electron mobility of each region is one of two constants in `hemt_physics.transport_v1` of the device file; it does not change with field or doping during the solve. The example device takes 1000 cm²/(V·s) for GaN and 300 for AlGaN, the low-field mobilities in Table 2 of H.-T. Kwak et al., Appl. Sci. 8, 974 (2018), doi:10.3390/app8060974.

## Stages and Components Used

### Stages

- The app schedules only the shared slice of [field solving](../stages/field.md). The four sweep voltages of `raser hemt` are field settings it alone has: they enter the fingerprint of the field node and the name of the field's point view (written as in [Outputs](#outputs)), and another sweep gives another node. The field is solved for the potential and the IV up to its bias, without the weighting field.
- The solve establishes unpolarized equilibrium, ramps the gate contact potential from 0 V to the Schottky baseline, and then ramps the interface polarization and drain bias. Before the sweep, the applied gate bias ramps from 0 V to the sweep start, then the solve proceeds in ascending gate voltage. In the off state the low channel electron density leaves the electron quasi-Fermi potential weakly constrained. Newton updates for both the electrostatic and electron quasi-Fermi potentials use `log_damp` to limit large steps and reduce the risk of overflow in the electron density calculation. Damping leaves the transport equations unchanged.
- GaN and AlGaN can both have nonzero `G_const`. The solver treats electrons only, so the barrier generation term has no matching hole term. At low electron density in the barrier, generation can drive an excessive Newton step in the electron quasi-Fermi potential.
- If a step fails to converge within `maximum_iterations` iterations, the solver stops the sweep and raises a `RuntimeError` identifying the failed step.
- `hemt_plots.py` produces the plots and the sheet-density estimate. The node is published after the sweep; its `node.json` records the mesh `axes`, the device inputs under `read`, and `solved.potential`.

### The HEMT Branch of the Field Solve

A device whose `hemt_physics.transport_model` is `"drift_diffusion_v1"` is handed by `solver_section` to `hemt_solver_2d_transport_v1.run_hemt_transport`; every other device is solved on the general DEVSIM path and raises `ValueError` when it is given field settings an experiment has of its own.

1. **Sweep check**: before the hand-over, `hemt_sweep.sweep_settings` checks the four sweep voltages `raser hemt` gives; a missing one raises `ValueError` that points to the `config.json` of `raser hemt`. So `raser field AlGaN_GaN_HEMT_TRANSPORT_V1`, and a chain experiment run with this device, fail on reading the device with an error that points to `raser hemt`.
2. **Keys in the node number**: `transport_v1`, `al_mole_fraction`, `ga_face`, `pseudomorphic_barrier`, `polarization_parameter_set`, `band_parameter_set` and `polarization_spread_nm` of `hemt_physics`; `mesh.2D_mesh`, `mesh.plugin` and `mesh.gmsh_mesh`; `doping` with its `by_region`, `Donors`, `Acceptors`, `Donors_ir` and `Acceptors_ir`; `area_factor`, the resolved `G_const` for each of `AlGaN` and `GaN`, and the presence of `parameter`; the temperature and the dimension. `transport_v1`, `mesh.2D_mesh`, `doping` and `doping.by_region` enter as a hash of the whole object. The node also records the device's `mobility_model` and `bandgap_narrowing` (both `null` for a GaN device) and `material_values`, a hash of all the region values the [material formulas](#material-formulas) give for each of `AlGaN` and `GaN`, which the solve writes into DEVSIM as they are: when the model gives another region value for an unchanged device file, the field node is out of date as well. This branch has no weighting field, so the node number is computed from one build of the device for the electric field.
3. **Doping**: built on the two regions `AlGaN_barrier` and `GaN_buffer` only, each taking the values of `doping.by_region.<region>`, then the key of the same name in `doping` where the region does not give it, then `"0"`; `Acceptors_ir` and `Donors_ir`, when given, are taken the same way, region first, and joined with `+`. The top-level `doping` allows only `Acceptors`, `Donors`, `Acceptors_ir`, `Donors_ir` and `by_region`; `by_region` allows only the region names `AlGaN_barrier` and `GaN_buffer`; each region entry allows only those four doping keys. Any other key or misspelled region name raises `ValueError` at device load time (`device_json` and `Detector`), naming the file, section path, and bad key(s) (a mesh missing these two regions also raises `ValueError` at solve time). A `doping`, `by_region` or `by_region.<region>` that is not a mapping, or a doping value that is `null` or a boolean, raises `TypeError`. A non-zero `Acceptors_ir` or `Donors_ir`, top-level or regional, raises `NotImplementedError`; only a numerical zero is accepted.
4. **Heterointerface**: the 2D mesh also adds `interface` from `mesh.2D_mesh` in the device file; raises `ValueError` if no interface is defined.
5. **Material values**: `create_parameter` writes into each of the two regions the values `material_values` holds for its material, as they are, among them $N_c$, band gap, permittivity, conduction-band offset `EcOffset_eV`, polarization sheet charge `SigmaPol_C_cm2` and Schottky barrier `SchottkyPhiBn_eV` by the formulas above. `al_mole_fraction` and `temperature` must be numbers; a boolean or a numeric string raises `TypeError`. A missing key raises `KeyError`, a switch that is not a boolean raises `TypeError`; a temperature other than 300 K, $x$ outside $[0, 1]$, an unknown set name, or regions whose materials are not `AlGaN` and `GaN` raise `ValueError`. The material module itself accepts `ga_face` `false`, but `drift_diffusion_v1` supports only a Ga-face pseudomorphic barrier: `ga_face` or `pseudomorphic_barrier` `false` raises `NotImplementedError`. A device file that writes `parameter` raises `NotImplementedError`.
6. **Only what the build read**: when the solve ends, what it read is compared with what `build` had read; any additional item raises `RuntimeError`. The branch does DC transfer sweeps only; the solver raises `NotImplementedError` when it receives `-cv` or `-wf`, and the entry `raser field <experiment folder>` rejects these switches and directs the user to run `raser hemt` in that experiment folder.

### Components

| Component | Material and verification geometry |
| --- | --- |
| `AlGaN_GaN_HEMT_TRANSPORT_V1` | GaN `planar`. A two-dimensional transport example with an AlGaN barrier, a GaN buffer, source, gate, drain and a heterointerface. It is the only device in the library with material `"GaN"`. |

| Device key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `doping.by_region.<region>` | None | cm⁻³ | Region doping, `<region>` being `AlGaN_barrier` or `GaN_buffer`; may hold `Acceptors`, `Donors`, `Acceptors_ir`, `Donors_ir`, overriding the top-level value of the same name |
| `hemt_physics.transport_model` | None | — | `"drift_diffusion_v1"` (required) |
| `hemt_physics.al_mole_fraction` | None (required) | None | Al mole fraction $x$, in $[0, 1]$ |
| `hemt_physics.pseudomorphic_barrier` | None (required) | None | Whether the barrier is pseudomorphic, a boolean; only `true` is supported |
| `hemt_physics.ga_face` | None (required) | None | Whether the face is Ga, a boolean; only `true` is supported |
| `hemt_physics.polarization_parameter_set` | None (required) | None | `"ambacher_1999"` or `"lee_2002"` |
| `hemt_physics.band_parameter_set` | None (required) | None | `"ambacher_1999"`, `"lee_2002"` or `"ibbetson_2000_x034"` ($|x-0.34|\le 0.002$ only) |
| `hemt_physics.polarization_spread_nm` | `5.0` | nm | Gaussian spread of the interface polarization charge on the GaN side |
| `hemt_physics.transport_v1` | see Meaning | cm²/(V·s), count | Electron mobilities `mu_n_gan_cm2_Vs` (`1000`) and `mu_n_algan_cm2_Vs` (`300`); ramp steps `drain_ramp_steps` (`5`), `gate_ramp_steps` (`20`) and `polarization_ramp_steps` (`20`); tolerances `absolute_error` (`1e-12`) and `relative_error` (`1e-7`); iteration limit `maximum_iterations` (`100`) |

## Usage and Configuration

`raser hemt` uses `./hemt/` in the folder the command is run in; when it does not exist, the command first copies the built-in template `hemt` into `./hemt/`. The command can also be run directly inside a project with a `hemt` configuration. Running in a separate folder (such as `work/`) is recommended:

```bash
mkdir -p work && cd work
raser hemt
raser status hemt
```

Edit the sweep voltages in `./hemt/config.json`. To change material settings or doping, copy the [built-in device JSON](../../../src/raser/components/device/AlGaN_GaN_HEMT_TRANSPORT_V1.json) to `./my-hemt/device.json`, set both its `det_name` and the app configuration's `device` to `"my-hemt"`, then edit that device file. The chosen device must be solved by the HEMT branch.

`config.json` contains eight stage sections. The example sets values in `field` and uses `{}` for the other seven sections. All four sweep voltages are required finite numbers in V. The gate grid takes the points `gate_start + i·gate_step` (i = 0, 1, 2, …) that lie below `gate_stop` by more than 10⁻⁶ of a step, and always ends with `gate_stop` itself; a point within 10⁻⁶ of a step of the stop counts as the stop and is not taken twice, so the grid rises strictly and stays within `[gate_start, gate_stop]`, and a start that close to the stop leaves the stop as the only point. A point within 10⁻⁶ of a step of 0 V is set to 0 V. Whether 0 V is in the grid is judged on the final grid: it must contain 0 V and at most 10001 points. For example, with `gate_start = -0.5`, `gate_stop = 1e-7` and `gate_step = 0.5`, the 0 V point lies within 10⁻⁶ of a step of the stop and counts as the stop, so the grid is `[-0.5, 1e-7]` and is refused for lacking 0 V.

| Setting | Example value | Unit | Meaning |
| --- | ---: | --- | --- |
| `field.mode` | `"full"` | — | Run the two-dimensional DC solve |
| `field.voltage` | `null` | V | Use the device bias, which is 0 V in the example. A nonzero value raises an error |
| `field.irradiation_flux` | `null` | cm⁻² | Use the device fluence. This solve uses zero fluence, which can also be set with `0` |
| `field.drain_bias` | `0.05` | V | Drain bias relative to the source, in the range 0 to 0.2 V |
| `field.gate_start` | `-7.0` | V | Starting gate voltage, at or below 0 V. The example starts in pinch-off to capture the gate voltage at which the drain current crosses 1 mA/mm. |
| `field.gate_stop` | `1.0` | V | Final gate voltage, at or above 0 V |
| `field.gate_step` | `0.25` | V | Positive gate voltage step |

## Outputs

The app's point is `points/latest/default/field` when nothing is scanned and `points/latest/<point>/field` for each point of a scan; it links to `./AlGaN_GaN_HEMT_TRANSPORT_V1/field/nodes/<node_id>/`. The name of the device's field point view writes the values of `drain_bias`, `gate_start`, `gate_step`, `gate_stop` and `voltage` in the alphabetical order of their keys, with numbers formatted at full precision via `nodes.number_text` (see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md#sectioned-configuration-and-parameter-scans)): any two sweeps that differ in any voltage value keep distinct view symlinks under `field/points/<view name>` and separate rows in `field/points.json` without overwriting each other. Numerical files and plots are saved directly in the field node.

The constant-current threshold at 1 mA/mm is found by linear interpolation between adjacent gate points. The summary records `null` if the curve stays below or above the criterion. Transconductance uses drain-current differences across neighboring gate voltages, with centered differences inside the sweep and one-sided differences at the endpoints. Relative current balance error is the absolute difference between the source and drain current magnitudes divided by the larger magnitude, or zero if both magnitudes are below 10⁻¹⁸ A/cm.

The 2DEG sheet density is a classical excess-electron integral. The integration extends 60 nm from the interface into GaN. Each column uses the median electron concentration at mesh points at least 480 nm below the interface as the bulk background. The integrand is $\max(n-n_{\mathrm{bulk}},0)$. If all columns are too shallow, the sheet-density CSV contains the header only. The sheet-density plot is produced when estimates are available.

| File | Contents |
| --- | --- |
| `HEMT_TRANSPORT_IdVg.csv` | Sweep voltages `Vg_V` and `Vds_V` (V), signed source and drain currents `Is_signed_A_per_cm` and `Id_signed_A_per_cm` (A/cm), drain current magnitude `Id_mA_per_mm` (mA/mm), and relative balance error `source_drain_current_mismatch_relative` |
| `HEMT_TRANSPORT_final_profile.csv` | Final `region`, lateral position `x_um` (µm), depth `y_nm` (nm), `potential_V` and `electron_quasi_fermi_V` (V), `electrons_cm3` (cm⁻³), and `polarization_C_cm3` (C/cm³) |
| `HEMT_TRANSPORT_final.devsim` | Final DEVSIM device state |
| `HEMT_TRANSPORT_summary.json` | Includes `status`, `gate_sweep_V`, `drain_bias_V`, `number_of_gate_points`, `mobility_GaN_cm2_Vs`, `mobility_AlGaN_cm2_Vs`, `polarization_sigma_C_cm2`, `threshold_constant_current_1mA_per_mm_V`, `peak_gm_mS_per_mm`, and `maximum_source_drain_current_mismatch_relative` |
| `HEMT_TRANSPORT_2DEG_sheet_density.csv` | `x_um` (µm), background `background_cm3` (cm⁻³), and excess sheet density `sheet_density_cm-2` (cm⁻²) |
| `HEMT_TRANSPORT_IdVg.png/.pdf` | Transfer characteristic, V and mA/mm |
| `HEMT_TRANSPORT_electron_density_2D.png/.pdf` | Continuous colour shading on the final CSV grid, separately within AlGaN and GaN. The shared logarithmic scale shows electron concentration (cm⁻³), preserving both values at the interface. Lateral position is in µm and depth increases downwards in nm. Negative densities raise `ValueError`. Zero denotes underflow and uses the colour of the smallest positive density without changing the samples. All-zero profiles produce no density map. |
| `HEMT_TRANSPORT_2DEG_profile.png/.pdf` / `HEMT_TRANSPORT_2DEG_interface_zoom.png/.pdf` | GaN depth profile at the mesh column nearest the lateral midpoint and a view of the first 100 nm below the interface, nm and cm⁻³ |
| `HEMT_TRANSPORT_2DEG_sheet_density.png/.pdf` | Final excess sheet density estimate at each lateral mesh column, µm and cm⁻² |
| `<device>.dat` | Tecplot mesh with coordinates in cm |
| `node.json` | Node ID, fingerprint, settings (with the four sweep voltages), device input record and `solved.potential` |
