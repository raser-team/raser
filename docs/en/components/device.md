# Detector Components (`components/device`)

Device component files (`components/device/<device_name>.json` or `device.json` inside a project folder) are located and loaded into memory by `device_file` and `Detector` in [`core/device`](../core/device.md). They define the detector's three-dimensional size, semiconductor material, readout electrode layout, doping profile, bias voltage, operating temperature, irradiation defects, avalanche multiplication model, and device equivalent-circuit parameters, and are used by four stages: [`field`](../stages/field.md) ([`core/field`](../core/field.md)), [`deposit`](../stages/deposit.md) ([`core/deposit`](../core/deposit.md)), [`current`](../stages/current.md) ([`core/current`](../core/current.md)), and [`readout`](../stages/readout.md) ([`core/readout`](../core/readout.md)). Following [Architecture Overview](../architecture.md#components), geometry is separated from the mesh, and the mesh belongs to [`field`](../stages/field.md).

```mermaid
flowchart LR
    FILE["Device file (.json)"] --> DET["Detector object (core/device)"]
    DET -- "doping, bias, temperature, area_factor, default_dimension / field_dimension, read_out_contact, irradiation, material, mobility_model, enable_gain, avalanche_model" --> FLD["field"]
    DET -- "l_x, l_y, l_z, material, metal_layers" --> DEP["deposit"]
    DET -- "read_out_contact, electrodes, irradiation, enable_trapping, trapping_model, enable_gain, avalanche_model, mobility_model, material, temperature" --> CUR["current"]
    DET -- "capacitance_pF, undepleted_resistance_ohm, undepleted_capacitance_pF, bias, read_out_contact" --> RDO["readout"]
    FLD -- "Electric field, weighting potential, trapping rate, conductive flag" --> CUR
    FLD -- "Junction capacitance, inter-strip capacitance, undepleted resistance and capacitance" --> RDO
```

When looking up a component, the project folder's own component takes priority; if not found, it is searched by name in the component library.

## Component File Contents

Below is `components/device/HPK-Si-PiN.json` from the library. Device files have no `mesh` section: geometry (layer thicknesses, materials, and which face carries the electrodes) is an intrinsic property of the device, and which mesh to use is specified by settings in the [`field`](../stages/field.md) section.

```json
{
    "det_name" : "HPK-Si-PiN",
    "det_model" : "planar",
    "material" : "Si",

    "l_x" : 1300,
    "l_y" : 1300,
    "l_z" : 50,

    "doping":{
        "Acceptors" : "5e12*(step((50e-4)-x)-step(1e-4-x)) + 1.0e18*(step((151e-4)-x)-step((50e-4)-x))",
        "Donors" : "1.0e19*step(1e-4-x)"
    },

    "bias" : {
        "electrode" : "top",
        "voltage" : 200.0
    },

    "temperature" : 300.0,
    "capacitance_pF" : 3.44162280284,
    "field_source" : "devsim",
    "field_dimension" : 1,

    "area_factor" : 0.0169,
    "default_dimension" : 1,
    "read_out_contact" : [{"x_span":0, "y_span":0, "name":"top"}],
    "field_shift_x" : 0
}
```

## Key Meanings

The only keys users can set in a device JSON file are listed in the tables below.

### Geometry, Material, and Electrodes

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `det_name` | JSON filename stem (`path.stem`) | None | Detector name, also assigned to the `det_name` and `device` attributes of `Detector`; the regions of a mesh are not named after it, see the mesh construction step of [`core/field`](../core/field.md) |
| `det_model` | None (required) | None | Detector structural model identifier; takes one of `"planar"`, `"lgad"`, `"ilgad_planar"`, `"strip"`, `"lgadstrip"`, `"pixel"`, `"lgad_pixel"`, `"lgadpixel"`, `"3D_column_series"` in the library; parallel-plate junction capacitance estimation is skipped when the lowercased string contains `"3d"` |
| `material` | None (required) | None | Semiconductor material name: `"Si"`, `"SiC"`, `"Diamond"` (passed to `Material` in [`core/model`](../core/model.md) and [`core/deposit`](../core/deposit.md)), or `"GaN"` (HEMT transport branch) |
| `direct_edep` | Omitted (ordinary device) | None | May only be written as `true` (any other value raises `ValueError`); when `true`, the device records Geant4 deposited energy directly (`0` ionization pairs), requires `electrodes == "pad"`, may omit `bias` and `default_dimension` (ignored even if present, with `voltage = None` and `dimension = None`), and is refused by `field`, `current`, and `readout` |
| `l_x`, `l_y`, `l_z` | None (required) | `um` | Full detector dimensions along $x$, $y$, and $z$, with $z$ as the thickness direction |
| `metal_layers` | None (optional) | `um` | Rectangular metal layers on the active faces. Each entry gives `name`, `material`, `size: [lx, ly, lz]` and `offset: [ox, oy]` relative to the face center. |
| `electrodes` | `"pad"` | None | Readout electrode layout: `"pad"`, `"strip"`, or `"pixel"`, with exclusive keys validated by `LAYOUT_KEYS` |
| `read_ele_num` | `1` for `"pad"`, `x_ele_num * y_ele_num` for `"pixel"` | count | Total number of readout electrodes; required for `"strip"` layout |
| `x_ele_num`, `y_ele_num` | `1, 1` for `"pad"`, `read_ele_num, 1` for `"strip"` | count | Number of readout electrodes along $x$ and $y$; required for `"pixel"` layout |
| `p_x` | `l_x` for `"pad"` | `um` | Readout electrode pitch along $x$; required for `"strip"` or `"pixel"` layout |
| `p_y` | `l_y` for `"pad"` and `"strip"` | `um` | Readout electrode pitch along $y$; required for `"pixel"` layout |
| `e_width_x`, `e_width_y` | None (required for `collect_by_diffusion`) | `um` | $x$ and $y$ dimensions of the central rectangular collection region of each pixel in field-free pure-diffusion pixel collection mode |
| `read_out_contact` | None (required) | count for `x_span`, `y_span` | List of readout contact dictionaries, each containing `"name"` and optional neighboring cell expansion spans `"x_span"` (default `0`) and `"y_span"` (default `0`) for repeated single-electrode layouts |
| `comment` | None (optional) | None | Descriptive note about the device |

### Bias, Doping, Irradiation, and Multiplication

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `bias` | None (required for ordinary devices) | `V` for `voltage` | Bias object containing the biased contact name `"electrode"` and bias voltage `"voltage"`; may be omitted when `direct_edep: true` (ignored if present) |
| `temperature` | None (required) | `K` | Detector operating temperature $T$ |
| `doping` | None (required for field solving and pure-diffusion collection) | `cm^-3` | Doping object; field solving reads depth-dependent expressions (mesh coordinates in `cm`) `"Acceptors"` and `"Donors"` plus optional irradiation additions `"Acceptors_ir"` and `"Donors_ir"`; pure-diffusion collection reads numeric `"Donors"` and `"Acceptors"` |
| `irradiation` | When omitted, `irradiation_model` is `None` and `irradiation_flux` is `0` | `neq/cm^2` for `irradiation_flux` | Irradiation object; when provided, must contain both defect model `"irradiation_model"` (`"Perugia"`, `"Schwandt"`, `"CommonDefect"`) and fluence `"irradiation_flux"` |
| `bandgap_narrowing` | `null` (`"Slotboom"` automatically when `"Schwandt"` is used and the key is omitted) | None | Silicon bandgap-narrowing model name: `null` or `"Slotboom"` (supported only for `"Si"` with $T \ge 250\ \text{K}$); explicitly setting another value (including explicit `null`) with `"Schwandt"`, using `"Slotboom"` on non-`"Si"`, or $T < 250\ \text{K}$ raises `ValueError` |
| `enable_trapping` | When omitted, whether `irradiation_model` is non-`None` | None | When true, carriers are trapped at the field's trapping rate; once written, independent of `irradiation_model` |
| `enable_lifetime_decay` | `False` | None | When true, carriers decay with the finite lifetimes `electron_lifetime` and `hole_lifetime` |
| `electron_lifetime`, `hole_lifetime` | None (required when `enable_lifetime_decay` is true) | `s` | Lifetime of electrons and holes, above `0` |
| `trapping_model` | When omitted, deterministic mode, trapping-rate scale `1`, no spatial variation | See [current.md](../core/current.md#keys-read-from-the-device-file) | Trapping-model block with `mode` (`"deterministic"`, `"stochastic"`; stochastic mode models one-way trapping and finite-lifetime loss only, with no release along the original untrapped trajectory), `trapping_rate_scale` (`electron`, `hole`), and `spatial_variation`; meanings, defaults, and values to be fitted are in [current.md](../core/current.md#trapping) |
| `mobility_model` | The material's default (`"Si"`: `"Selberherr"`; `"SiC"`: `"Das"`; `"Diamond"`: `"Pernegger"`) | None | Mobility model name, `"Reggiani"` also for `"Si"`; the field solve and current use the same model, and an unknown name raises `ValueError` |
| `avalanche_model` | The material's default (`"Si"`: `"vanOverstraeten"`; `"SiC"`: `"Hatakeyama"`; `"Diamond"`: none) | None | Impact-ionization multiplication model name, `"vanOverstraeten"` or `"Okuto"` for `"Si"`, `"Hatakeyama"` or `"Thornber"` for `"SiC"`; the field solve and current use the same model, and an unknown name raises `ValueError` |
| `enable_gain` | `False` | None | Whether to enable carrier avalanche multiplication; `true` for a material without an avalanche model (`"Diamond"`) raises `ValueError` |
| `gain_pair_threshold` | `0.05` | pairs | Minimum accumulated pair count required to emit a new gain cluster in multidimensional-field `"local_path"` multiplication mode (negative values are clamped to `0.0`) |
| `gain_max_carriers` | `50000` | clusters | Maximum number of gain clusters allowed per event in multidimensional-field `"local_path"` multiplication mode; unlimited when $\le 0$ |
| `local_gain_emit_slices` | `1` | clusters | Number of sub-clusters evenly split along the sub-segment per emission in multidimensional-field `"local_path"` multiplication mode (at least `1`) |
| `U_const` | `0` | `cm^-3 s^-1` | Constant or node expression added to the SRH recombination rate in field solving; in SiC it also combines with the field-enhancement factor to form `R_TAT` |
| `parameter` | None (optional) | parameter-dependent | Parameter dictionary `{"name": <str>, "value": <float>}` written to the DEVSIM solving region (for example, the SiC trap-assisted tunneling saturation field `"F_sat"`, default `1e5 V/cm`) |

### Device Circuit

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `capacitance_pF` | None (optional) | `pF` | Junction capacitance of a single readout electrode; when omitted, falls back in order to the field-solving result or the parallel-plate estimate |
| `depletion_depth` | `l_z` | `um` | Depletion depth used for parallel-plate junction capacitance estimation (must be greater than `0`) |
| `bias_resistance_ohm` | `None` | `Ohm` | Bias resistance from a single readout electrode to signal ground; when not `null`, it cannot be written together with `resistive_layer` |
| `coupling_capacitance_pF` | `None` | `pF` | AC coupling capacitance from a single readout electrode to the amplifier input; when provided, `bias_resistance_ohm` must also be given; when not `null`, it cannot be written together with `resistive_layer` |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | `None` | `Ohm`, `pF` | Equivalent parallel resistance and capacitance of the undepleted bulk under bias; when omitted, computed by 1D `field` from the field solution at the runtime bias; the two keys must be given together or both omitted |
| `resistive_layer` | None (optional) | `Ohm` for `sheet_resistance`, `cm^-2` for `implanted`, `um` for `thickness`, `°C` for `anneal` | Resistive charge-sharing layer definition object, containing sheet resistance `"sheet_resistance"` (or aluminum-implantation parameters `"implanted"`, `"thickness"`, `"anneal"`), RC node span (`"strips"` or `"pads"`), the name of the mesh contact the layer sits on `"contact"`, and optional grounded contacts `"grounded"` and dielectric coupling layer `"coupling"` (with `"thickness"` [`um`] and dimensionless `"permittivity"`) |

### Physics Models and Solving Dimension

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `default_dimension` | None (required for ordinary devices) | None | Default field-solving dimension: `1`, `2`, or `3`; may be omitted when `direct_edep: true` (ignored if present) |
| `field_dimension` | `default_dimension` | None | Field-solving dimension overriding `default_dimension` |
| `area_factor` | `1.0` | `cm^2` for 1D, `cm` for 2D, dimensionless for 3D | Area or length factor converting specific current, specific capacitance, and undepleted specific impedance from 1D or 2D solutions to full-device totals |
| `frequency` | `field.solver.ac.frequency` (`1000.0`) | `Hz` | Overrides the small-signal AC capacitance and noise analysis frequency in field solving |
| `field.solver` | `SOLVER` (see [`../core/field.md`](../core/field.md)) | `V` for voltage, `Hz` for frequency, count for iterations | Deep-merged overrides for the default DEVSIM solver parameters `SOLVER` |
| `field_interpolation_bins` | `None` (`{"x": 30, "y": 30, "z": 30}` by default for 3D interpolation) | count | Per-axis bin counts used by `DevsimField` when interpolating a 3D unstructured point cloud onto a regular grid |
| `hemt_physics` | None (optional) | `cm^2/(V s)` for mobility, `V` for voltage, `nm` for length | Enables the 2D AlGaN/GaN HEMT DC transfer-characteristic solver when `hemt_physics.transport_model == "drift_diffusion_v1"`, which then requires `al_mole_fraction`, `pseudomorphic_barrier`, `ga_face`, `polarization_parameter_set` and `band_parameter_set`, explained in [`core/field`](../core/field.md#solving-region-by-region). `drift_diffusion_v1` currently supports only a Ga-face pseudomorphic barrier (`ga_face: true`, `pseudomorphic_barrier: true`); `false` raises `NotImplementedError` |

Physical models are registered by name and selected by name in device files; each material has default selected models (see [`core/model`](../core/model.md)). All remaining parameters related to device physics and equivalent circuits (vacuum permittivity, conductive-region thresholds, weighting-field permittivity multiplier on conductive edges, and fit parameters for aluminum-implanted SiC resistive layers) are hardcoded in the code and have no corresponding keys in device files:

| Constant or Fixed Item | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `EPSILON_0_F_PER_M` / `VACUUM_PERMITTIVITY_F_M` | `8.8541878128e-12` | `F/m` | `src/raser/core/device/build_device.py:20`, `src/raser/core/field/circuit_parameters.py:17`, vacuum permittivity used in parallel-plate junction capacitance and resistive-layer dielectric coupling capacitance calculations |
| `ELEMENTARY_CHARGE` / `ELEMENTARY_CHARGE_C` | `1.602176634e-19` | `C` | `src/raser/core/field/conductive.py:9`, `src/raser/core/field/implanted_aluminium.py:15`, elementary charge used in conductivity and resistive-layer sheet-resistance conversions |
| `RESISTIVITY` | `10.0` | `Ohm cm` | `src/raser/core/field/conductive.py:10`, upper resistivity threshold for classifying a mesh node as highly conductive |
| `UNDEPLETED` | `0.5` | dimensionless | `src/raser/core/field/conductive.py:11`, lower threshold on the ratio of carrier concentration to net doping concentration for classifying a net-doped node as undepleted |
| `CONDUCTOR_PERMITTIVITY` | `1e10` | dimensionless | `src/raser/core/field/weighting.py:15`, permittivity amplification factor applied to edges between two conductive nodes when solving the weighting field |
| `TAT_SATURATION_FIELD` | `1e5` | `V/cm` | `src/raser/core/model/recombination.py:34`, `src/raser/core/field/create_parameter.py:124`, default saturation field `F_sat` for trap-assisted tunneling in SiC |
| `BOLTZMANN_EV_K` | `8.617333262e-5` | `eV/K` | `src/raser/core/field/implanted_aluminium.py:16`, Boltzmann constant used in the Arrhenius activation-ratio fit for aluminum-implanted SiC |
| `IMPLANTED_CM3`, `THICKNESS_CM`, `MEASURED_K`, `ZERO_CELSIUS_K` | `1e20`, `300e-7`, `300.0`, `273.15` | `cm^-3`, `cm`, `K`, `K` | `src/raser/core/field/implanted_aluminium.py:19-30`, experimental calibration reference parameters for the sheet resistance of aluminum-implanted 4H-SiC resistive layers |

## How the Program Uses the Component

### Locating the File and Constructing `Detector` (`core/device/build_device.py`)

1. **Resolving the file path (`device_file`)**:
   - If the input path is an existing folder, returns `device.json` inside that folder;
   - If the input has a file suffix or multiple path segments, returns that path directly;
   - If `<work_root>/<device_name>/device.json` exists, returns that project's custom device file;
   - Otherwise calls `component_file_path("device", str(device_name))` to return `device/<device_name>.json` from the component search paths.
2. **Validating layout and deriving attributes (`Detector.__init__`)**:
   - Deep-copies the JSON dictionary into `device_dict` and assigns all top-level keys to identically named attributes of `Detector`. If `"direct_edep"` is present, it must be strictly `true` and `electrodes` must be `"pad"` (otherwise raises `ValueError`); `direct_edep: true` devices ignore `bias`, `field_dimension`, and `default_dimension` and set `voltage = None` and `dimension = None`; ordinary devices extract `voltage = float(device_dict["bias"]["voltage"])` (in `V`) and `dimension = device_dict.get("field_dimension", device_dict["default_dimension"])`.
   - Validates that `electrodes` is one of `("pad", "strip", "pixel")`, and that `device_dict` contains all keys in `LAYOUT_KEYS[electrodes]` and no keys exclusive to another layout; otherwise raises `ValueError`.
   - Reads the optional key `mobility_model`; for `"Si"`, `"SiC"` and `"Diamond"` it validates through `Material` and normalizes to a concrete name at construction (the material's default when absent, `ValueError` for an unknown name), other materials keep the value; the avalanche flag `has_avalanche = bool(enable_gain)`; when `has_avalanche` is true, `avalanche_model` is the model of `Material(material, avalanche_model=...)` (the material's default when absent), and a material without an avalanche model raises `ValueError`.

### `field` Stage (`stages/field`, `core/field`)

1. **Read tracking and doping evaluation (`reading.py`, `create_mesh.py`)**: `solver_section.main` wraps the device object in `Reading(Detector(...))` to automatically record device attributes and JSON keys accessed during solving, writing them into the `"read"` field of the field node `<device_project>/field/nodes/<node_id>/node.json`. `DevsimMesh.setDoping` evaluates `Acceptors` and `Donors` (and optional irradiation terms `Acceptors_ir` and `Donors_ir`) from `doping` at mesh nodes to obtain the net doping concentration:
   $$N_{\text{net}}(x) = N_D(x) - N_A(x) \tag{1}$$
   where:
   - $N_{\text{net}}(x)$: net doping concentration at the mesh node, $\text{cm}^{-3}$;
   - $N_D(x)$, $N_A(x)$: donor and acceptor concentrations at the node (including optional `_ir` terms), $\text{cm}^{-3}$;
   - $x$: 1D DEVSIM mesh coordinate along depth, $\text{cm}$, corresponding to the $z$ coordinate (in `um`) in `deposit` and `current`; in expressions, `step(a)` equals $1$ for $a > 0$ and $0$ for $a < 0$, so the difference of two `step` functions defines a doping interval.
2. **Solving potential, electric field, weighting potential, and trapping rates (`create_parameter.py`, `solver_section.py`, `loop_section.py`)**: `bias` and `temperature` determine contact boundary conditions and semiconductor parameters (thermal voltage, bandgap, intrinsic carrier concentration), solving the potential and electric field on the `dimension`-dimensional mesh and solving the weighting potential for each readout electrode according to `read_out_contact`; when `irradiation` is given, defect space charge and electron/hole trapping rates are solved simultaneously. `area_factor` scales specific currents and specific capacitances solved on 1D (multiplied by area $l_x l_y$, in `cm^2`) or 2D (multiplied by the length perpendicular to the solving plane, in `cm`) meshes to full-device IV and CV values.
3. **Undepleted bulk impedance extraction (`conductive.py`, `save_milestone.py`)**: When 1D DEVSIM solving does not deplete the entire device at the applied bias, adjacent node intervals satisfying $|N_{\text{net}}| > 0$, $n + p > 0.5|N_{\text{net}}|$, and resistivity $\rho = [e(\mu_n n + \mu_p p)]^{-1} \ge 10.0\ \Omega\cdot\text{cm}$ are integrated into undepleted layer thickness $w_{\text{undep}}$ (`cm`), specific resistance $r_{\text{undep}} = \sum \bar{\rho}\,\Delta x$ (`Ohm cm^2`), and specific capacitance $c_{\text{undep}} = 10^{12}\varepsilon / w_{\text{undep}}$ (`pF/cm^2`), where $e$ is the elementary charge (C), $\mu_n$ and $\mu_p$ are the electron and hole mobilities ($\text{cm}^2/(\text{V}\cdot\text{s})$), $n$ and $p$ are the electron and hole concentrations ($\text{cm}^{-3}$), and $\varepsilon$ is the material permittivity (F/cm), saved to `<V>V.undepleted.json` and converted in the readout stage via `area_factor` to full-device undepleted resistance and capacitance.

![HPK-Si-PiN doping profile along depth](../../images/field/doping-HPK-Si-PiN.png)

Three-region depth doping profile of `HPK-Si-PiN`: `0–1 um` at the surface is an $n^+$ layer with `Donors` at $1.0\times 10^{19}\ \text{cm}^{-3}$, `1–50 um` is the active bulk with `Acceptors` at $5\times 10^{12}\ \text{cm}^{-3}$, and `50–150 um` (the range shown) is a $p^+$ substrate at $1.0\times 10^{18}\ \text{cm}^{-3}$ (`l_z = 50` `um` is the active layer thickness, while the `field` mesh extends to the back electrode at `150 um`, the bottom of the substrate; the doping expression of the device file runs to `151 um`, and the part beyond the mesh is not drawn).

Drawn by `raser field HPK-Si-PiN`: the `plots/doping.png` in the field node.

### `deposit` Stage (`stages/deposit`, `core/deposit`)

`GeneralDetectorConstruction` (`detector_construction.py`) reads `l_x`, `l_y`, `l_z` (in `um`) and `material` (supporting `"Si"`, `"SiC"`, `"Diamond"`) to build a box solid named `"Device"` at the center of the Geant4 world spanning $x \in [-l_x/2, l_x/2]$, $y \in [-l_y/2, l_y/2]$, $z \in [0, l_z]$, with the origin at the center of the top face (see [`deposit.md`](deposit.md) for details). Straight-line minimum-ionizing tracks (`mip_deposits`), laser injection (`LaserInjection`), and ionization pair conversion (`ionized_pairs`) likewise read these four keys to determine device spatial bounds, material mean ionization energy, Fano factor, and interband absorption coefficient table.

`metal_layers.front` stacks toward negative local z from `z=0`, and `back` toward positive local z from `z=l_z`. Either list can be omitted. The first layer touches the active volume. Sizes must be positive and finite, offsets finite, footprints within the device face, and names unique across both faces. Geant4 names each volume `slot:layer` and uses a NIST or setup-defined material. Metal takes part in transport and overlap checks. Only the active volume records deposits and produces recorded ionization pairs. The field solver uses the device mesh and contacts. GDML setups reject devices declaring this key.

### `current` Stage (`stages/current`, `core/current`)

1. **Channel naming and weighting-potential translation (`cal_current.py`)**: `electrode_names(read_out_contact, read_ele_num)` takes each item's `"name"` directly when `len(read_out_contact) == read_ele_num`, and generates `"<name>1"` through `"<name><read_ele_num>"` when `len(read_out_contact) == 1`. Together with `electrodes` (`"pad"`, `"strip"`, or `"pixel"`) and `x_ele_num`, `y_ele_num`, `p_x`, `p_y` (`um`), this determines the centered electrode array extent. When `read_out_contact` lists all electrodes, each channel uses its own weighting potential to compute Shockley-Ramo induced charge; when only 1 electrode is listed for a repeated layout, `electrodes_near` translates weighting potential `0` from the electrode index $(i_x, i_y)$ containing the carrier trajectory start point to neighboring electrodes $i \in [\max(i_x - s_x, 0),\, \min(i_x + s_x, N_x - 1)]$, $j \in [\max(i_y - s_y, 0),\, \min(i_y + s_y, N_y - 1)]$ (where $s_x$ is the field object's `cells_either_side` or `x_span`, and $s_y$ is `y_span`).
2. **Drift, trapping, and avalanche multiplication (`drift.py`, `cal_current.py`, `diffusion.py`)**: Single-step drift selects the mobility model using `material` and `mobility_model`, then uses `temperature` (`K`) to compute mobility and the thermal diffusion step standard deviation. `surviving` integrates the field's electron or hole trapping rate along the drift path and deducts trapped carriers via exponential attenuation; trapping is counted when `enable_trapping` (default `irradiation_model is not None`) is true, finite-lifetime decay is counted additionally when `enable_lifetime_decay` is true, and when `trapping_model.mode` is `"stochastic"`, carriers instead undergo one-way random trapping and finite-lifetime loss one by one (no release along the original untrapped trajectory). When `has_avalanche` is true, `CalCurrentGain` computes multiplied carriers after primary carrier drift and sums them back into the total current: for 1D fields (`len(my_f.axes) == 1`), `"planar_integral"` integrates the impact-ionization coefficient along depth and releases multiplied pairs when a carrier first crosses the center depth of the peak-field interval; for multidimensional fields, `"local_path"` splits each trajectory along mesh cell boundaries and integrates the impact-ionization coefficient using each cell's exact electric field, and once pending pairs reach `gain_pair_threshold`, emits new gain clusters split by `local_gain_emit_slices` (raising `ValueError` if the total exceeds `gain_max_carriers`). Field-free pure-diffusion pixel collection `collect_by_diffusion` reads `e_width_x`, `e_width_y` (`um`) and numeric `doping.Donors`, `doping.Acceptors` (`cm^-3`).

### `readout` Stage (`stages/readout`, `core/field`, `core/readout`)

1. **Single-electrode junction capacitance priority (`circuit_parameters.junction_capacitance`, `build_device.Detector.capacitance`)**:
   - If the device file specifies `capacitance_pF`, takes `float(capacitance_pF) * 1e-12` directly (in `F`, source recorded as `"device file"`; this value is fixed and does not vary with bias; omit this key if bias-dependent junction capacitance is desired);
   - Otherwise, if `field` stored the capacitance of the weighting field at the current bias (`total` of `Capacitance_<voltage>V.json`, for a strip row the sum of its mutual capacitances), takes this field capacitance (in `F`, source recorded as `"field"`);
   - Otherwise, when lowercased `det_model` does not contain `"3d"`, `Detector.capacitance` estimates single-electrode junction capacitance from the parallel-plate formula (3D devices return `None` and raise `ValueError`):
     $$C_{\text{est}} = \varepsilon_0\,\varepsilon_r\,\frac{A \times 10^{-12}}{d \times 10^{-6}} \times 10^{12} \tag{2}$$
     where:
     - $C_{\text{est}}$: parallel-plate estimated single-electrode junction capacitance, `pF` (`junction_capacitance` multiplies by $10^{-12}$ to convert to `F`, source recorded as `"parallel plate"`);
     - $\varepsilon_0$: vacuum permittivity, `8.8541878128e-12` `F/m`;
     - $\varepsilon_r$: relative permittivity of the material given by `Material(material).permittivity` (dimensionless);
     - $A$: readout area of a single electrode, `um^2`, equal to $p_x p_y$ for `"strip"` or `"pixel"` layouts and $l_x l_y$ for `"pad"` layout;
     - $d$: depletion depth `depletion_depth` (defaults to `l_z`), `um`.
2. **Undepleted layer and additional device circuitry (`circuit_parameters.py`, `device_circuit.py`, `pulse_edge.py`)**: Undepleted-layer parallel resistance and capacitance take the paired `undepleted_resistance_ohm` (`Ohm`) and `undepleted_capacitance_pF` (`pF`) from the device file first; when omitted, they are read from `<V>V.undepleted.json` solved by `field` (specific resistance divided by the device area, specific capacitance multiplied by it, `area_factor` in 1D and `l_x`×`l_y` in 2D and 3D; see W. Riegler, *Nucl. Instrum. Methods Phys. Res. A* 940 (2019) 453, doi:10.1016/j.nima.2019.06.056) with no such layer at full depletion. If the device file also configures `bias_resistance_ohm`, `coupling_capacitance_pF`, or `resistive_layer` (building a resistive network circuit via `device_row` or `device_grid`; the aluminum-implanted SiC sheet-resistance model comes from M. Spera et al., *Materials* 12 (2019) 3468, doi:10.3390/ma12213468 / `arXiv:2001.08021`), these elements are placed in front of the amplifier chain (see [`readout.md`](readout.md#how-the-program-uses-the-component) for netlist structure). With `resistive_layer`, the strips or pads are coupled to the layer through `resistive_layer.coupling` (without it they lie on the layer), and the layer is grounded through `resistive_layer.grounded` (optional); writing a top-level `bias_resistance_ohm` or `coupling_capacitance_pF` that is not `null` as well is an error. `pulse_edges` determines from `bias.electrode`, `bias.voltage`, and `read_out_contact` whether a readout electrode collects electrons or holes, setting the output pulse edge to `"rising"` or `"falling"`.

`bias.electrode` and each `name` in `read_out_contact` must match the contact names in the `field` mesh, except in a device with `resistive_layer`: there the weighting potential is solved on `resistive_layer.contact`, and each `name` in `read_out_contact` only names RC nodes and need not be a mesh contact (a single entry is a prefix: `node` gives `node1` … `node<read_ele_num>`); the legacy keys `field_source`, `field_shift_x`, and `field_shift_y` retained in example files are no longer read by the code and may be omitted when writing new device files.

## Built-in Components

`components/device/` contains the following 23 detector components:

| Component Name | Description | Source | Applicable Devices or Experiments |
| --- | --- | --- | --- |
| `3D-LGAD` | Si `lgad_pixel` device ($35 \times 35 \times 30\ \mu\text{m}$, 3D) | The Liu Manwen group (IMECAS): a 3D detector in 8-inch CMOS-compatible processing on $30\ \mu\text{m}$ epitaxial silicon, M. Liu et al., `arXiv:2412.13016`; H. Ji, M. Liu et al., `arXiv:2510.10031`; the field is imported from an external Sentaurus TCAD solution | |
| `3d_column_series` | Si `3D_column_series` device (one $50 \times 50 \times 100\ \mu\text{m}$ column cell, column radius $3\ \mu\text{m}$; the pitches `p_x`, `p_y` equal the cell width, $50\ \mu\text{m}$; two-dimensional cross-section, Gmsh mesh) | Unspecified | |
| `AlGaN_GaN_HEMT_TRANSPORT_V1` | GaN `planar` device (2D AlGaN/GaN HEMT DC transfer-characteristic model), a transport-model verification fixture, not a measured radiation detector | `hemt_physics.model_provenance`: `Exploratory electron-only 2D drift-diffusion branch; no paper calibration` | `raser field` (HEMT `drift_diffusion_v1` DC sweep) |
| `CMOS_strip` | Si `strip` device ($3200 \times 2800 \times 150\ \mu\text{m}$, $40$ strips, pitch $75.5\ \mu\text{m}$, Gmsh mesh) | Unspecified | |
| `CMOS_strip_tcad` | Si `strip` device ($3200 \times 2800 \times 180\ \mu\text{m}$, $40$ strips, pitch $75.5\ \mu\text{m}$, TCAD mesh) | Unspecified | |
| `SCIPP-DJ-LGAD-1D` | Si `lgad` device with a default reverse bias of $+300\ \text{V}$ on `top`. The Gaussian gain layers peak at $4.0$ and $5.5\ \mu\text{m}$ with a standard deviation of $0.17\ \mu\text{m}$. The mesh spacing from $3.5$ to $6.0\ \mu\text{m}$ is $0.05\ \mu\text{m}$ | Y. Zhao, S. Ayyoub et al., *J. Phys. Conf. Ser.* 2374 (2022) 012171, `arXiv:2101.00511`. The nominal Table 1 peak concentration of $3.0\times 10^{16}\ \text{cm}^{-3}$ gave a MIP gain of 1.79 at 300 V in a previous 1D RASER calculation with DEVSIM and `vanOverstraeten`. The library uses a calibrated peak of $4.0\times10^{16}\ \text{cm}^{-3}$ in both layers. At 300 V, the refined-mesh calculation gives a peak field of $314.6\ \text{kV/cm}$ and a MIP gain of 7.57. The corresponding values read from Figs. 3 and 5 are approximately $310\ \text{kV/cm}$ and 11.3. | |
| `general_strip` | Si `strip` device ($1000 \times 1000 \times 301\ \mu\text{m}$, $40$ strips, pitch $25\ \mu\text{m}$) | Unspecified | |
| `HEPHY-SiC-AC-LGAD` | SiC `lgadstrip` device ($300 \times 300 \times 45\ \mu\text{m}$, 2D field; the resistive layer cut into $15$ RC nodes of $20\ \mu\text{m}$, 3 electrodes $60\ \mu\text{m}$ wide AC-coupled through $0.2\ \mu\text{m}$ of oxide at a pitch of $100\ \mu\text{m}$, the resistive layer grounded at its two end RC nodes 0 and 14) | AC-LGAD design extrapolated from the HEPHY Vienna / IMB-CNM 4H-SiC DC-LGAD layer stack (S. Onder et al., `arXiv:2510.14531`; no AC-LGAD fabrication measurement; submitted by Kuoyuan Liu, raser-team/raser PR 27). The resistive layer is grounded as the outer DC ring of a SiC AC-LGAD contacts the P++ layer directly (T. Yang et al., `arXiv:2610.27535`, Sec. 3). Estimated: the sheet resistance of $7000\ \Omega$ extrapolates a measured fit of the resistivity of p-type 4H-SiC (Asada et al., *Jpn. J. Appl. Phys.* 57 (2018) 088002) to $3 \times 10^{19}\ \text{cm}^{-3}$, which gives about $0.2112\ \Omega\cdot\text{cm}$, and divides it by the conducting thickness of $0.295\ \mu\text{m}$, the $0.3\ \mu\text{m}$ P++ layer less about $5\ \text{nm}$ depleted by charge balance, which gives $7159\ \Omega$, rounded to the nearest thousand, $7000\ \Omega$; it is not measured; the P++ layer of $0.3\ \mu\text{m}$ and the relative permittivity 3.9 of the oxide are assumptions | [`signal`](../bench/signal.md): `raser signal HEPHY-SiC-AC-LGAD` reads `examples/HEPHY-SiC-AC-LGAD/signal/config.json`; the current is given per RC node and read out on the three electrodes; the example sets the digitizer range to $-100 \ldots +700\ \text{mV}$ and triggers on CH2 at $+10\ \text{mV}$, rising |
| `HPK-Si-LGAD` | Si `lgad` device ($1300 \times 1300 \times 50\ \mu\text{m}$, 1D) | HPK (Hamamatsu Photonics) silicon LGAD, a real vendor part; the part number is still to be filled in | |
| `HPK-Si-PiN` | Si `planar` device ($1300 \times 1300 \times 50\ \mu\text{m}$, 1D) | HPK (Hamamatsu Photonics) silicon PiN, a real vendor part; the part number is still to be filled in | [Getting Started](../getting-started.md) and `examples/HPK-Si-PiN/` (default device for [`signal`](../bench/signal.md) and other examples) |
| `IMB-CNM-iLGAD` | Si `ilgad_planar` device ($10000 \times 10000 \times 285\ \mu\text{m}$, 1D; $285\ \mu\text{m}$ high-resistivity p-type substrate with a 1D idealised gain layer) | A. Doblas et al., *Sensors* 23 (2023) 3450, `arXiv:2202.01552` | |
| `ITk-md8` | Si `planar` device ($8000 \times 8000 \times 320\ \mu\text{m}$, 1D, with `"Schwandt"` irradiation model) | ATLAS ITk MD8 silicon planar diode (component model `ITk-md8`); thickness from arXiv:2504.20755 Sec. 2 | |
| `ITk-Si-strip` | Si `strip` device ($96791 \times 48000 \times 305\ \mu\text{m}$, $1282$ strips, pitch $75.5\ \mu\text{m}$, with `"Schwandt"` irradiation model) | ATLAS ITk silicon microstrip detector (component model `ITk-Si-strip`) | |
| `LBNL-SiC-AC-LGAD` | SiC `lgad_pixel` device ($1000 \times 1000 \times 75.8\ \mu\text{m}$, 1D field; the resistive layer cut into $20 \times 20$ RC nodes of $50\ \mu\text{m}$, 4 electrodes of $100\ \mu\text{m}$ AC-coupled through $0.3\ \mu\text{m}$ of oxide at a pitch of $500\ \mu\text{m}$, grounded around the edge) | LBNL / NCSU / BNL collaboration: T. Yang et al., `arXiv:2610.27535`; layers from IEEE Electron Device Lett. 46 (2025) 845, doi:10.1109/LED.2025.3548509; From the papers: P++ layer $0.3\ \mu\text{m}$ of $10^{20}\ \text{cm}^{-3}$, gain layer $0.5\ \mu\text{m}$ of nominally $4 \times 10^{17}\ \text{cm}^{-3}$, drift layer $75\ \mu\text{m}$ of about $2 \times 10^{14}\ \text{cm}^{-3}$; measured in the papers: a gain of 7 to 8 at $500\ \text{V}$. Taken here: the donors of the gain layer are $3.6 \times 10^{17}\ \text{cm}^{-3}$, 90 % of the nominal value; this ratio is an assumption, the papers give no measured active concentration. The reason for it is computed: with the Hatakeyama coefficients the nominal value breaks down near $330\ \text{V}$, and $3.6 \times 10^{17}\ \text{cm}^{-3}$ gives the pairs of the bulk a gain of 6.7 at $500\ \text{V}$. Estimated: the sheet resistance of $630\ \Omega$ follows from the doping and is not measured; the buffer of $10^{18}\ \text{cm}^{-3}$, the substrate of $10^{19}\ \text{cm}^{-3}$ and the relative permittivity 3.9 of the oxide are assumptions | [`signal`](../bench/signal.md): `raser signal LBNL-SiC-AC-LGAD`, the current is given per RC node and read out on the four electrodes |
| `NJU-PiN` | SiC `planar` device ($5000 \times 5000 \times 100\ \mu\text{m}$, 1D/2D) | Nanjing University (NJU) 4H-SiC PiN (component model `NJU-PiN`) | SiC example device for [`signal`](../bench/signal.md) and [`tct`](../bench/tct.md); [`bmos`](../apps/bmos.md) |
| `pCT_tracker` | Si `pixel` device (`88008 × 349980 × 400 um`, `386 × 1535` pixels, pitch `228 um` along both axes, with the pixel array filling the transverse area) | Head phantom tracker model | Six tracker slots in [`head_phantom`](deposit.md) |
| `Su2020-Diamond` | Single-crystal CVD diamond (4600 × 4600 × 300 µm) with centered Au on both faces (4000 × 4000 × 0.15 µm), +200 V at the bottom contact and readout at the top. The 2D section retains 300 µm insulating margins, and `area_factor = 0.4 cm` is the electrode width normal to the section. | [Su et al., APL 116, 092104 (2020)](https://doi.org/10.1063/1.5135105) | A generic slot with `facing: "downstream"` presents the top contact to the beam |
| `SCIPP-DJ-LGAD-3x3-pixel` | Si `lgadpixel` device, 3×3 array of SCIPP DJ-LGAD pixels (pitch $20 \times 20\ \mu\text{m}$; extrapolated from the 1D design to a 3D pixel); the 3D mesh depends on the external Gmsh file `SCIPP-DJ-LGAD-3x3-pixel.msh` (not shipped with the library), whose physical group is named `SCIPP-DJ-LGAD-3x3-pixel` | Y. Zhao, S. Ayyoub et al., *J. Phys. Conf. Ser.* 2374 (2022) 012171, `arXiv:2101.00511` | |
| `SICAR-1` | SiC `lgad` device ($1000 \times 1000 \times 51.3\ \mu\text{m}$, 1D; the mesh goes on to the back contact at $66.3\ \mu\text{m}$) | Fully epitaxial 4H-SiC LGAD of IHEP: K. Wang et al., `arXiv:2306.09576`; S. Zhao et al., `arXiv:2405.18112`. From the papers: P++ layer $0.3\ \mu\text{m}$, gain layer $1\ \mu\text{m}$ of $1.4$–$1.48 \times 10^{17}\ \text{cm}^{-3}$, N⁻ bulk $50\ \mu\text{m}$; `l_z` is the sum of the three. Taken here: the bulk in three parts of $2.1 \times 10^{14}$, $4.8 \times 10^{14}$ and $1.8 \times 10^{16}\ \text{cm}^{-3}$, kept from the earlier device file of the group, where it has no source; the depletion stops near $25\ \mu\text{m}$. The buffer of $5\ \mu\text{m}$ and $10^{18}\ \text{cm}^{-3}$ and the $10\ \mu\text{m}$ of substrate of $10^{19}\ \text{cm}^{-3}$ in the mesh are assumed. S. Zhao et al., `arXiv:2507.12238` gives another bulk, $3.8 \times 10^{14}\ \text{cm}^{-3}$, and gain layer, $8.6 \times 10^{16}\ \text{cm}^{-3}$ | |
| `SICAR-1-PiN` | SiC `planar` device ($1000 \times 1000 \times 50.35\ \mu\text{m}$, 1D; the mesh goes on to the back contact at $65.35\ \mu\text{m}$) | The 4H-SiC PiN made with `SICAR-1`, without its gain layer: S. Zhao et al., `arXiv:2405.18112`. The bulk starts under the P++ layer at $0.3\ \mu\text{m}$ and is cut as in `SICAR-1`, $0.95\ \mu\text{m}$ higher; `l_z` is the P++ layer and the bulk | |
| `SiC_DC-RSD_strip` | SiC `lgadstrip` device with DC-coupled resistive readout (DC-RSD) ($420 \times 420 \times 65\ \mu\text{m}$, 2D field, avalanche gain on, nominal bias $600\ \text{V}$; $50\ \mu\text{m}$ epitaxy of $0.3\ \mu\text{m}$ P++, $0.5\ \mu\text{m}$ gain layer and $49.2\ \mu\text{m}$ drift layer over a $5\ \mu\text{m}$ buffer and $10\ \mu\text{m}$ substrate; P++ resistive layer cut into 21 RC nodes of $20\ \mu\text{m}$ with default sheet resistance $1000\ \Omega$, 3 strips of $60\ \mu\text{m}$ lying on the layer at a pitch of $120\ \mu\text{m}$, the layer not grounded otherwise; `area_factor` is the length normal to the solved plane, $0.042\ \text{cm}$) | The DC-RSD readout follows L. Menzio et al., *Nucl. Instrum. Methods Phys. Res. A* 1041 (2022) 167374, doi:10.1016/j.nima.2022.167374. Doping profile: P++ acceptors $3 \times 10^{19}\ \text{cm}^{-3}$ ($0$–$0.3\ \mu\text{m}$), active gain donors $3.6 \times 10^{17}\ \text{cm}^{-3}$ ($0.3$–$0.8\ \mu\text{m}$, assuming 90% activation of nominal $4 \times 10^{17}\ \text{cm}^{-3}$, matching `LBNL-SiC-AC-LGAD`), drift donors $1.8 \times 10^{14}\ \text{cm}^{-3}$ ($0.8$–$50\ \mu\text{m}$), and $10^{19}\ \text{cm}^{-3}$ donors in both buffer and substrate; default `resistive_layer.sheet_resistance` is a chosen value of $1000\ \Omega$ (not measured; overridable via `readout.sheet_resistance`). Operating point from DEVSIM with Hatakeyama at $300\ \text{K}$: fully depleted by $500\ \text{V}$, and at $600\ \text{V}$ the peak field is $3.524\ \text{MV/cm}$ with breakdown integral $I_{\text{bd}} = 0.860 < 1$ and bulk multiplication $M = 7.14$ (`planar_gain` $= M - 1 = 6.14$) | |
| `SCIPP-DJ-LGAD-3-strip` | Si `lgadstrip` device, SCIPP DJ-LGAD strip detector ($60 \times 5000 \times 50\ \mu\text{m}$, 2D, one strip `top` repeated $3$ times at a pitch of $20\ \mu\text{m}$, the mesh holding one pitch; junction and inter-strip capacitances from the weighting field; extrapolated from the 1D design to a 2D strip layout, using the built-in `2D_mesh` rather than an external `.msh` file) | Y. Zhao, S. Ayyoub et al., *J. Phys. Conf. Ser.* 2374 (2022) 012171, `arXiv:2101.00511` | |
| `TAICHU3` | Si `pixel` device ($1500 \times 1500 \times 20\ \mu\text{m}$, $60 \times 60$ pixels, pitch $25 \times 25\ \mu\text{m}$) | TAICHU3 CMOS pixel sensor (component model `TAICHU3`) | [`telescope`](../bench/telescope.md) (default sensor for `taichu_v1`); no built-in solver mesh is configured |

`CMOS_strip` has n+ strips on a p-type bulk, and the strips collect electrons. On the front side, between every two strips, a p-well ($6\ \mu\text{m}$ wide, $1.2\ \mu\text{m}$ deep, acceptors $10^{16}\ \text{cm}^{-3}$) is connected to no electrode; its size and doping come from the device file, and the p implants between the strips of the real sensor (called p-stop in the literature) float as well ([arXiv:2409.17749](https://arxiv.org/abs/2409.17749)). It is not depleted and is a conductive region, so the weighting field treats it as a floating conductor, on which the weighting potentials of the strips (solved over $7$ cells) add up to $0.778$. A hole stops drifting once it is in a conductive region, so a pair whose electron is collected by an n+ strip (weighting potentials adding up to $1$) and whose hole stops in the p-well induces only $1 - 0.778 \approx 0.22$ electron charges on the strips together. The model keeps these holes on the p-well for the whole signal, which assumes that they drain away far more slowly than the ns-scale signal. The limitation of the model is the static potential of the p-well: in TCAD simulations the potential of a floating p-stop changes with the bias, the oxide charge (which grows with ionising dose) and the width of the p-stop ([Piemonte, RD50 2005](https://indico.cern.ch/event/427257/contributions/1899711/attachments/913369/1290341/Piemonte_Isol.pdf)); the device file has no oxide and no interface charge, so the potential of the p-well and the extent of its conductive region in the drift field leave this out, and both how many holes end in the p-well and the value $0.778$ may change in an irradiated device.

`3d_column_series` is the two-dimensional cross-section of one $50 \times 50\ \mu\text{m}$ column cell in an n-type bulk (donors $10^{13}\ \text{cm}^{-3}$): the $p^+$ read-out column `readout` is at the centre and the $n^+$ ground columns `ground` are at the four corners, the columns have a radius of $3\ \mu\text{m}$ (the circles cut out of the mesh, which are the electrodes), everything within $3.5\ \mu\text{m}$ of a column centre is doped to $10^{19}\ \text{cm}^{-3}$ (acceptors at the read-out column, donors at the ground columns), and the bias of $-50\ \text{V}$ is on the read-out column. The field lies in the cross-section and is zero along the depth, so the drift time limit is given by `max_drift_time_ns` ($20\ \text{ns}$) in the device file. The mesh `3d_column_series.msh` does not come with the library: it is made with Gmsh by the script `3d_column_series.py` in the same folder, from `column_cell_x_um`, `column_cell_y_um`, `column_radius_um`, `readout_column_x_um`, `readout_column_y_um` and `ground_columns_um` in the device file. The cross-section assumes that the columns run through the whole thickness; the ends of the columns and the effects of the front and back faces are left out.
