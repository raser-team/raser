# Detector Components (`components/device`)

Device component files (`components/device/<device_name>.json` or `device.json` inside a project folder) are located and loaded into memory by `device_file` and `Detector` in [`core/device`](../core/device.md). They define the detector's three-dimensional size, semiconductor material, readout electrode layout, doping profile, bias voltage, operating temperature, irradiation defects, avalanche multiplication model, and device equivalent-circuit parameters, and are used by four stages: [`field`](../stages/field.md) ([`core/field`](../core/field.md)), [`deposit`](../stages/deposit.md) ([`core/deposit`](../core/deposit.md)), [`current`](../stages/current.md) ([`core/current`](../core/current.md)), and [`readout`](../stages/readout.md) ([`core/readout`](../core/readout.md)). Following [Architecture Overview](../architecture.md#components), the planned design separates geometry from the mesh so that the mesh belongs to [`field`](../stages/field.md) (in the current code, when a device configures a built-in solver mesh, it is still written in a single `mesh` section of the device JSON and read on demand by [`field`](../stages/field.md); separation is not yet implemented).

```mermaid
flowchart LR
    FILE["Device file (.json)"] --> DET["Detector object (core/device)"]
    DET -- "doping, bias, temperature, area_factor, default_dimension / field_dimension, read_out_contact, defect, material, mobility_model, enable_gain, avalanche_model" --> FLD["field"]
    DET -- "l_x, l_y, l_z, material, metal_layers" --> DEP["deposit"]
    DET -- "read_out_contact, electrodes, defect, enable_trapping, trapping_model, enable_gain, avalanche_model, mobility_model, material, temperature" --> CUR["current"]
    DET -- "capacitance_pF, undepleted_resistance_ohm, undepleted_capacitance_pF, bias, read_out_contact" --> RDO["readout"]
    FLD -- "Electric field, weighting potential, trapping rate, conductive flag" --> CUR
    FLD -- "Junction capacitance, inter-strip capacitance, undepleted resistance and capacitance" --> RDO
```

When looking up a component, the project folder's own component takes priority; if not found, it is searched by name in the component library.

## Component File Contents

Below is an excerpt of the core configuration from `components/device/HPK-Si-PiN.json` in the library (this example file also contains a single `mesh` section—`mesh.1D_mesh`, omitted here; the planned design separates meshes out of the device file, leaving only intrinsic geometry such as layer thicknesses, materials, and which face carries the electrodes, with [`field`](../stages/field.md) settings selecting among multiple meshes, though this is not yet implemented in the current code).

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
    "field_dimension" : 1,

    "area_factor" : 0.0169,
    "default_dimension" : 1,
    "read_out_contact" : [{"x_span":0, "y_span":0, "name":"top"}]
}
```

The library omits `capacitance_pF` for `HPK-Si-PiN`, `HPK-Si-LGAD` and `NJU-PiN`. Readout uses the weighting-field capacitance at the selected bias when available. Otherwise the parallel-plate estimate uses the same material table as the field solver (11.9 for Si and 9.76 for SiC), giving 3.56133 pF for both HPK devices and 21.60422 pF for NJU. An explicit user override still takes precedence.

## Key Meanings

The tables below list the general keys used in a device JSON file; devices that configure a built-in solver mesh additionally define it in a single `mesh` section (see [`core/field`](../core/field.md#mesh); separating meshes out of the device file to be selected by `field` settings is planned and not yet implemented). When a device JSON is loaded (via either `device_json` or `Detector`), the top level and every fixed-structure nested section (`bias`, `doping` with `by_region` and its region names allowed only for HEMT `drift_diffusion_v1`, `defect` and `defect.levels[]` entries, `field` and `field.solver` checked recursively against the default `SOLVER` tree, `mesh` and the keys and entries of `1D_mesh`/`2D_mesh`/`gmsh_mesh`/`tcad_mesh`, `parameter`, `read_out_contact` entries, `resistive_layer` and `coupling`, `hemt_physics` and `transport_v1`, `metal_layers` and `front`/`back` entries, and the `trapping_model` subtree) accept only recognized keys. Any unknown key raises `ValueError` at load time naming the file, section path, and bad key(s) (required-key and geometry checks on `metal_layers` run in `Detector` construction and value/switch checks on `trapping_model` run in `Trapping.from_device` during the current stage; see [device file loading](../core/device.md#device-file-lookup-and-reading) for comment handling).

### Geometry, Material, and Electrodes

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `det_name` | JSON filename stem (`path.stem`) | None | Detector name, also assigned to the `det_name` and `device` attributes of `Detector`; the regions of a mesh are not named after it, see the mesh construction step of [`core/field`](../core/field.md) |
| `det_model` | None (required) | None | Detector structural model identifier; takes one of `"planar"`, `"lgad"`, `"ilgad_planar"`, `"strip"`, `"lgadstrip"`, `"pixel"`, `"lgad_pixel"`, `"lgadpixel"`, `"3D_column_series"`, `"pad"` in the library; parallel-plate junction capacitance estimation is skipped when the lowercased string contains `"3d"` |
| `material` | None (required) | None | Semiconductor material name: `"Si"`, `"SiC"`, `"Diamond"` (passed to `Material` in [`core/model`](../core/model.md) and [`core/deposit`](../core/deposit.md)), or `"GaN"` (see [`apps/hemt`](../apps/hemt.md#components)); a `direct_edep: true` device names a Geant4 material (such as `"G4_POLYSTYRENE"`) |
| `direct_edep` | Omitted (ordinary device) | None | May only be written as `true` (any other value raises `ValueError`); when `true`, the device records Geant4 deposited energy directly (`0` ionization pairs), requires `electrodes == "pad"`, may omit `bias` and `default_dimension` (ignored even if present, with `voltage = None` and `dimension = None`), and is refused by `field`, `current`, and `readout` |
| `l_x`, `l_y`, `l_z` | None (required) | `um` | Full detector dimensions along $x$, $y$, and $z$, with $z$ as the thickness direction |
| `metal_layers` | None (optional) | `um` | Rectangular metal layers on the active faces. Each entry gives `name`, `material`, `size: [lx, ly, lz]` and `offset: [ox, oy]` relative to the face center. |
| `cross_section` | None (optional) | `um`, `cm^-3` | One pitch of a strip device: bulk, implants and front layers, see [Cross section of a strip device](#cross-section-of-a-strip-device) |
| `electrodes` | `"pad"` | None | Readout electrode layout: `"pad"`, `"strip"`, or `"pixel"`, with exclusive keys validated by `LAYOUT_KEYS` |
| `read_ele_num` | `1` for `"pad"`, `x_ele_num * y_ele_num` for `"pixel"` | count | Total number of readout electrodes; required for `"strip"` layout |
| `x_ele_num`, `y_ele_num` | `1, 1` for `"pad"`, `read_ele_num, 1` for `"strip"` | count | Number of readout electrodes along $x$ and $y$; required for `"pixel"` layout |
| `p_x` | `l_x` for `"pad"` | `um` | Readout electrode pitch along $x$; required for `"strip"` or `"pixel"` layout |
| `p_y` | `l_y` for `"pad"` and `"strip"` | `um` | Readout electrode pitch along $y$; required for `"pixel"` layout |
| `e_width_x`, `e_width_y` | None (required for `collect_by_diffusion`) | `um` | $x$ and $y$ dimensions of the central rectangular collection region of each pixel in field-free pure-diffusion pixel collection mode |
| `read_out_contact` | None (required) | count for `x_span`, `y_span` | List of readout contact dictionaries, each containing `"name"` and optional neighboring cell expansion spans `"x_span"` (default `0`) and `"y_span"` (default `0`) for repeated single-electrode layouts |
| `comment` | None (optional) | None | Descriptive note about the device |

#### Cross section of a strip device

`cross_section` states in µm and cm⁻³ what lies in one pitch of a strip device, cut across the strips. Positions across are measured from the middle of the strip and repeat every `p_x`. The layer thicknesses below only illustrate the format:

```json
"p_x": 75.5, "l_z": 305,
"cross_section": {
  "bulk": {"type": "p", "concentration_cm3": 3.2e12},
  "implants": [
    {"name": "strip",  "type": "n", "concentration_cm3": 1e19, "width_um": 16, "depth_um": 1, "electrode": "top"},
    {"name": "p_stop", "type": "p", "concentration_cm3": 4e16, "width_um": 6, "centre_um": 37.75, "depth_um": 1},
    {"name": "back", "side": "back", "type": "p", "concentration_cm3": 1e15, "depth_um": 1, "electrode": "bot"}
  ],
  "front_layers": [
    {"name": "oxide",       "material": "SiO2", "thickness_um": 1},
    {"name": "metal",       "material": "Al",   "thickness_um": 1, "width_um": 22, "electrode": "top"},
    {"name": "passivation", "material": "SiO2", "thickness_um": 1}
  ]
}
```

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `bulk` | None (required) | None | The bulk: `type` (`"n"` or `"p"`) and `concentration_cm3` (cm⁻³) |
| `implants[]` | None (required) | None | Each rectangular implant requires `name`, `type`, `concentration_cm3` and `depth_um`. `side` defaults to `"front"`. Use `"back"` for the back face. An implant with an `electrode` must fit within one pitch. |
| `front_layers[]` | `[]` | None | List layers from the silicon outwards. Each requires `name`, `material` (`"SiO2"`, `"air"` or `"Al"`) and `thickness_um`. |
| `width_um` | The whole face | `um` | Width across, below `p_x` |
| `centre_um` | `0` | `um` | Offset of the interval centre from the strip centre. Specifying `centre_um` requires `width_um`. An interval that crosses a pitch boundary continues on the other side. |
| `electrode` | None | None | A metal layer requires `width_um` and the same `electrode` as its implant. Omit `electrode` for dielectrics. |

Beside a layer that covers part of the width lies the material of the next layer outwards that covers the whole face, or air when there is none. The aluminium strips above therefore have the `SiO2` of the passivation beside them.

If any metal layer of an electrode touches the silicon, its metals and implant form a single conductor for direct readout. When a dielectric separates all the metal layers of that electrode from the silicon, as above, the implant collects charge and the metal reads out the signal. This arrangement requires a row of strips repeating one read-out electrode and a `bias_resistance_ohm` value. The circuit uses `coupling_capacitance_pF` from the device file if given, otherwise the coupling capacitance from the field solve. The circuit is in [`core/field`](../core/field.md#device-circuit-parameters).

Reading the device file generates `doping` and `mesh.2D_mesh` from it; `ValueError` is raised when the file also gives either and it differs. `cross_section` is for silicon devices whose `electrodes` is `"strip"`; it excludes `metal_layers.front` and may stand beside `metal_layers.back`. The weighting field is also solved in the layers and the air outside them (see [`core/field`](../core/field.md#per-region-solve)), and Geant4 builds the layers and every metal strip from the same section (see [`core/deposit`](../core/deposit.md)).

### Bias, Doping, Defects, and Multiplication

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `bias` | None (required for ordinary devices) | `V` for `voltage` | Bias object containing the biased contact name `"electrode"` and bias voltage `"voltage"`; may be omitted when `direct_edep: true` (ignored if present) |
| `temperature` | None (required) | `K` | Detector operating temperature $T$ |
| `doping` | None (required for field solving and pure-diffusion collection) | `cm^-3` | Doping object; field solving reads the expressions of the mesh coordinates (in `cm`) `"Acceptors"` and `"Donors"` plus optional irradiation additions `"Acceptors_ir"` and `"Donors_ir"`, with names for the quantities in them in `"define"` (see [Doping expressions](#doping-expressions)); pure-diffusion collection reads numeric `"Donors"` and `"Acceptors"` |
| `defect` | No defects and zero fluence if omitted | `neq/cm^2` for `irradiation_flux` | `irradiation_model` selects `Perugia`, `Schwandt`, `CommonDefect` or the `custom` mode |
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
| `G_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | Positive values give uniform bulk carrier generation with the sign of TCAD `ConstantCarrierGeneration`. Internally, `U_const = -G_const`. A number or a DEVSIM node expression string applies to all semiconductor regions. A dictionary sets rates by material, e.g. `{"GaN": 1e12, "AlGaN": 0}`. An omitted key or material gives `0`. Use `Si`, `SiC`, `Diamond`, `GaN` or `AlGaN` as material keys. Loading rejects the old key `U_const`. Negate the value or the entire expression when migrating. |
| `srh_lifetime` | `0.001` each for silicon | s | Silicon devices can set `{"tau_n":0.002,"tau_p":0.001}` for electrons and holes, respectively. Either key may be omitted. Values must be finite and positive. Do not set the same carrier again through `parameter`. See [field scans](../stages/field.md). |
| `parameter` | None (optional) | parameter-dependent | `{"name": <str>, "value": <float>}` overrides one existing region parameter. For 4H-SiC, `taun` or `taup` also replaces that carrier’s local lifetime with a constant in seconds |

### Doping expressions

`Donors`, `Acceptors`, `Donors_ir`, and `Acceptors_ir` are each an expression that gives a concentration (`cm^-3`) from the mesh coordinates. When an expression is long, define a name in `doping.define` for each distance, radius, and region in it, and write only the names in the expression. This excerpt from `3d_column_series` shows only the keys that the acceptors use: there are acceptors within `doped_radius_um` of the centre of the read-out column and none elsewhere.

```json
"column_radius_um": 3,
"column_diffusion_um": 0.5,
"readout_column_x_um": 25,
"readout_column_y_um": 25,

"doping": {
    "define": {
        "tolerance_um": 1e-4,
        "x_um": "1e4*x",
        "y_um": "1e4*y",
        "from_readout_um": "((x_um - readout_column_x_um)^2 + (y_um - readout_column_y_um)^2)^0.5",
        "doped_radius_um": "column_radius_um + column_diffusion_um"
    },
    "Acceptors": "ifelse(from_readout_um <= doped_radius_um + tolerance_um, 1e19, 0)"
}
```

`tolerance_um` keeps a node that lies exactly on a boundary from falling outside by rounding; in a device written this way every boundary is moved outwards by 0.0001 µm.

**What may be written.** The four expressions and the values of `define` may hold:

- The coordinates `x`, `y`, `z`, in `cm`. They do not pair with `l_x`, `l_y`, `l_z` by letter, and a wrong pairing raises no error:

  | Coordinate | Most devices | Two-dimensional cross-section with `mesh.plugin` true (as above) |
  | --- | --- | --- |
  | `x` | depth, as `l_z` | lateral, as `l_x` |
  | `y` | lateral, as `l_x` | lateral, as `l_y` |
  | `z` | lateral, as `l_y` (3D only) | not used |

- The names defined in `define`, written in any order. A name consists of letters, digits, and underscores, does not start with a digit, and differs from `x`, `y`, `z`, and every top-level key of the device file. Its value is an expression or a number.
- The top-level keys of the device file whose value is a number, in the unit of the file. `l_x`, `l_y`, `l_z`, and the keys ending in `_um` are in `µm`, so a coordinate is written `1e4*x` to be compared with them.
- The operators `+ - * / ^`, the comparisons `< <= > >= ==`, the logical `&&`, `||`, `!`, and the functions `ifelse(condition, then, else)`, `step(a)` (1 for `a >= 0`, otherwise 0), `min(a, b)`, `max(a, b)`, `pow(a, b)`, `exp`, `log` (natural), `abs`, `erf`, `erfc`.

Two things differ from common usage in DEVSIM. It has no `sqrt`: write `^0.5`. A leading minus sign is applied before the power, so `exp(-a^2)` is computed as `exp((-a)^2)`: write `exp(-(a^2))`. The difference `b - a^2` is not affected.

**Scanning a dimension.** The doping follows the scan of a key that its expressions refer to. With this in `config.json`

```json
"field": {"device": {"column_radius_um": [3, 4]}}
```

each of the two points gets the mesh and the doping of its own column radius. A number in `define` is scanned in the same way, under `field.device.doping.define`. A mesh of your own in the project's `components/device/` is not made again: rewrite it after changing a dimension, or the mesh and the doping no longer match.

**Errors.**

- A name that breaks the rules above, names that refer to each other in a circle, and a value that is neither an expression nor a number raise `ValueError` when the device is loaded.
- A misspelt name is not found on loading: the solve or the drawing stops there, and the error message gives the name. `raser device --draw <device>` shows the doping before a solve.
- The `by_region` doping of a [HEMT](../apps/hemt.md#the-hemt-branch-of-the-field-solve) and the `profiles_cm3` of an [outer-edge section](#cnm-run-9088-s1m-2-outer-edge-section) take no `define`: it is refused as an unknown key.

### Custom defect levels

Set `"irradiation_model": "custom"` in `defect` and supply a nonempty `levels` array. Si, SiC and Diamond all accept custom levels. There are no default levels. Built-in tables accept only `irradiation_model` and `irradiation_flux` and require both. `Perugia` and `Schwandt` require silicon; `CommonDefect` selects a table by region material, with only silicon carbide currently defined. Missing tables raise `ValueError`.

In custom mode, `irradiation_flux` defaults to `0` and the positive factor `density_scale` defaults to `1`. Each concentration is `density_scale × (density_cm3 + g_int_cm1 × irradiation_flux)`. Fluence, density, introduction rate and cross sections must be finite and nonnegative. Each entry in `levels` is an object. Only the last two fields are optional.

| Key | Meaning |
| --- | --- |
| `name` | Unique nonempty name containing only ASCII letters, digits and underscores |
| `kind` | `donor` or `acceptor` |
| `band_edge` | Reference band edge, conduction `Ec` or valence `Ev` |
| `energy_from_band_ev` | Distance down from `Ec` or up from `Ev` (eV), strictly positive and less than the effective gap at every node |
| `density_cm3` | Background density at zero fluence (cm⁻³) |
| `sigma_n_cm2`, `sigma_p_cm2` | Electron and hole capture cross sections (cm²), at least one strictly positive |
| `g_int_cm1` | Defect introduction rate (cm⁻¹), default `0` |
| `reference` | String documenting the source of the parameters |

Loading a device raises `ValueError` for the old top-level key `irradiation`, unknown keys in the defect block or its levels, and invalid parameters. The solver also checks level positions after bandgap narrowing.

### Device Circuit

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `capacitance_pF` | None (optional) | `pF` | Junction capacitance of a single readout electrode; when omitted, falls back in order to the field-solving result or the parallel-plate estimate |
| `depletion_depth` | `l_z` | `um` | Depletion depth used for parallel-plate junction capacitance estimation (must be greater than `0`) |
| `bias_resistance_ohm` | `None` | `Ohm` | Bias resistance from a single readout electrode to signal ground; when not `null`, it cannot be written together with `resistive_layer` |
| `coupling_capacitance_pF` | `None` | `pF` | AC coupling capacitance from a single readout electrode to the amplifier input; when provided, `bias_resistance_ohm` must also be given; a `cross_section` whose metal lies on a dielectric already gives a coupling capacitance, and this key takes its place; when not `null`, it cannot be written together with `resistive_layer` |
| `metal_resistance_ohm_per_cm` | `None` | `Ohm/cm` | Resistance per unit length of the metal of a strip device; left out of the circuit when absent. When not `null`, it cannot be written together with `resistive_layer` |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | `None` | `Ohm`, `pF` | Equivalent parallel resistance and capacitance of the undepleted bulk under bias; when omitted, computed by 1D `field` from the field solution at the runtime bias; the two keys must be given together or both omitted |
| `resistive_layer` | None (optional) | `Ohm` for `sheet_resistance`, `cm^-2` for `implanted`, `um` for `thickness`, `°C` for `anneal` | Resistive charge-sharing layer definition object, containing sheet resistance `"sheet_resistance"` (or aluminum-implantation parameters `"implanted"`, `"thickness"`, `"anneal"`), RC node span (`"strips"` or `"pads"`), the name of the mesh contact the layer sits on `"contact"`, and optional grounded contacts `"grounded"` and dielectric coupling layer `"coupling"` (with `"thickness"` [`um`] and dimensionless `"permittivity"`) |

### Physics Models and Solving Dimension

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `default_dimension` | None (required for ordinary devices without `field_dimension`) | None | Default field-solving dimension: `1`, `2`, or `3`; may be omitted when `direct_edep: true` (ignored if present) |
| `field_dimension` | `default_dimension` | None | Field-solving dimension overriding `default_dimension` |
| `area_factor` | `1.0` | `cm^2` for 1D, `cm` for 2D, dimensionless for 3D | Area or length factor converting specific current, specific capacitance, and undepleted specific impedance from 1D or 2D solutions to full-device totals |
| `frequency` | `field.solver.ac.frequency` (`1000.0`) | `Hz` | Overrides the small-signal AC capacitance frequency in field solving |
| `field.solver` | `SOLVER` (see [`../core/field.md`](../core/field.md)) | `V` for voltage, `Hz` for frequency, count for iterations | Deep-merged overrides for the default DEVSIM solver parameters `SOLVER` |
| `hemt_physics` | None (optional) | — | See [`apps/hemt`](../apps/hemt.md#the-hemt-branch-of-the-field-solve) |

Physical models are registered by name and selected by name in device files; each material has default selected models (see [`core/model`](../core/model.md)). All remaining parameters related to device physics and equivalent circuits (vacuum permittivity, conductive-region thresholds, weighting-field permittivity multiplier on conductive edges, and fit parameters for aluminum-implanted SiC resistive layers) are hardcoded in the code and have no corresponding keys in device files:

| Constant or Fixed Item | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `EPSILON_0_F_PER_M` / `VACUUM_PERMITTIVITY_F_M` | `8.8541878128e-12` | `F/m` | `src/raser/core/device/build_device.py:20`, `src/raser/core/field/circuit_parameters.py:17`, vacuum permittivity used in parallel-plate junction capacitance and resistive-layer dielectric coupling capacitance calculations |
| `ELEMENTARY_CHARGE` / `ELEMENTARY_CHARGE_C` | `1.602176634e-19` | `C` | `src/raser/core/field/conductive.py:9`, `src/raser/core/field/implanted_aluminium.py:15`, elementary charge used in conductivity and resistive-layer sheet-resistance conversions |
| `RESISTIVITY` | `10.0` | `Ohm cm` | `src/raser/core/field/conductive.py:10`, upper resistivity threshold for classifying a mesh node as highly conductive |
| `UNDEPLETED` | `0.5` | dimensionless | `src/raser/core/field/conductive.py:11`, lower threshold on the ratio of carrier concentration to net doping concentration for classifying a net-doped node as undepleted |
| `CONDUCTOR_PERMITTIVITY` | `1e10` | dimensionless | `src/raser/core/field/weighting.py:15`, permittivity amplification factor applied to edges between two conductive nodes when solving the weighting field |
| `BOLTZMANN_EV_K` | `8.617333262e-5` | `eV/K` | `src/raser/core/field/implanted_aluminium.py:16`, Boltzmann constant used in the Arrhenius activation-ratio fit for aluminum-implanted SiC |
| `IMPLANTED_CM3`, `THICKNESS_CM`, `MEASURED_K`, `ZERO_CELSIUS_K` | `1e20`, `300e-7`, `300.0`, `273.15` | `cm^-3`, `cm`, `K`, `K` | `src/raser/core/field/implanted_aluminium.py:19-30`, experimental calibration reference parameters for the sheet resistance of aluminum-implanted 4H-SiC resistive layers |

## How the Program Uses the Component

### Locating the File and Constructing `Detector` (`core/device/build_device.py`)

1. **Resolving the file path (`device_file`)**:
   - If the input path is an existing folder, returns `device.json` inside that folder;
   - If `is_path_input` judges the input to be a path (criterion in [Common Infrastructure (`supports`)](../supports/README.md)), returns that path directly;
   - If `./<device_name>/device.json` exists, returns that project's custom device file;
   - Otherwise calls `component_file_path("device", str(device_name))` to return `device/<device_name>.json` from the component search paths.
2. **Validating layout and deriving attributes (`Detector.__init__`)**:
   - Deep-copies the JSON dictionary into `device_dict` and assigns all top-level keys to identically named attributes of `Detector`. If `"direct_edep"` is present, it must be strictly `true` and `electrodes` must be `"pad"` (otherwise raises `ValueError`); `direct_edep: true` devices ignore `bias`, `field_dimension`, and `default_dimension` and set `voltage = None` and `dimension = None`; ordinary devices extract `voltage = float(device_dict["bias"]["voltage"])` (in `V`), and `dimension` from `field_dimension` when present and from `default_dimension` otherwise (raising `KeyError` when that is absent).
   - Validates that `electrodes` is one of `("pad", "strip", "pixel")`, and that `device_dict` contains all keys in `LAYOUT_KEYS[electrodes]` and no keys exclusive to another layout; otherwise raises `ValueError`.
   - Reads the optional key `mobility_model`; for `"Si"`, `"SiC"` and `"Diamond"` it validates through `Material` and normalizes to a concrete name at construction (the material's default when absent, `ValueError` for an unknown name), other materials keep the value; the avalanche flag `has_avalanche = bool(enable_gain)`; when `has_avalanche` is true, `avalanche_model` is the model of `Material(material, avalanche_model=...)` (the material's default when absent), and a material without an avalanche model raises `ValueError`.

### `field` Stage (`stages/field`, `core/field`)

1. **Read tracking and doping evaluation (`reading.py`, `create_mesh.py`)**: `solver_section.main` wraps the device object in `Reading(Detector(...))` to automatically record device attributes and JSON keys accessed during solving, writing them into the `"read"` field of the field node `<device_project>/field/nodes/<node_id>/node.json`. `DevsimMesh.setDoping` evaluates `Acceptors` and `Donors` (and optional irradiation terms `Acceptors_ir` and `Donors_ir`) from `doping` at mesh nodes to obtain the net doping concentration:
   $$N_{\text{net}}(x) = N_D(x) - N_A(x) \tag{1}$$
   where:
   - $N_{\text{net}}(x)$: net doping concentration at the mesh node, $\text{cm}^{-3}$;
   - $N_D(x)$, $N_A(x)$: donor and acceptor concentrations at the node (including optional `_ir` terms), $\text{cm}^{-3}$;
   - $x$: 1D DEVSIM mesh coordinate along depth, $\text{cm}$, corresponding to the $z$ coordinate (in `um`) in `deposit` and `current`; in expressions, `step(a)` equals $1$ for $a > 0$ and $0$ for $a < 0$, so the difference of two `step` functions defines a doping interval.
2. **Solving potential, electric field, weighting potential, and trapping rates (`create_parameter.py`, `solver_section.py`, `loop_section.py`)**: `bias` and `temperature` determine contact boundary conditions and semiconductor parameters (thermal voltage, bandgap, intrinsic carrier concentration), solving the potential and electric field on the `dimension`-dimensional mesh and solving the weighting potential for each readout electrode according to `read_out_contact`; when `defect` is given, defect space charge and electron/hole trapping rates are solved simultaneously. `area_factor` scales specific currents and specific capacitances solved on 1D (multiplied by area $l_x l_y$, in `cm^2`) or 2D (multiplied by the length perpendicular to the solving plane, in `cm`) meshes to full-device IV and CV values.
3. **Undepleted bulk impedance extraction (`conductive.py`, `save_milestone.py`)**: When 1D DEVSIM solving does not deplete the entire device at the applied bias, adjacent node intervals satisfying $|N_{\text{net}}| > 0$, $n + p > 0.5|N_{\text{net}}|$, and resistivity $\rho = [e(\mu_n n + \mu_p p)]^{-1} \ge 10.0\ \Omega\cdot\text{cm}$ are integrated into undepleted layer thickness $w_{\text{undep}}$ (`cm`), specific resistance $r_{\text{undep}} = \sum \bar{\rho}\,\Delta x$ (`Ohm cm^2`), and specific capacitance $c_{\text{undep}} = 10^{12}\varepsilon / w_{\text{undep}}$ (`pF/cm^2`), where $e$ is the elementary charge (C), $\mu_n$ and $\mu_p$ are the electron and hole mobilities ($\text{cm}^2/(\text{V}\cdot\text{s})$), $n$ and $p$ are the electron and hole concentrations ($\text{cm}^{-3}$), and $\varepsilon$ is the material permittivity (F/cm), saved to `<V>V.undepleted.json` and converted in the readout stage via `area_factor` to full-device undepleted resistance and capacitance.

![HPK-Si-PiN doping profile along depth](../../images/field/doping-HPK-Si-PiN.png)

Three-region depth doping profile of `HPK-Si-PiN`: `0–1 um` at the surface is an $n^+$ layer with `Donors` at $1.0\times 10^{19}\ \text{cm}^{-3}$, `1–50 um` is the active bulk with `Acceptors` at $5\times 10^{12}\ \text{cm}^{-3}$, and `50–150 um` (the range shown) is a $p^+$ substrate at $1.0\times 10^{18}\ \text{cm}^{-3}$ (`l_z = 50` `um` is the active layer thickness, while the `field` mesh extends to the back electrode at `150 um`, the bottom of the substrate; the doping expression of the device file runs to `151 um`, and the part beyond the mesh is not drawn).

Drawn by `raser field HPK-Si-PiN`: the `plots/doping.png` in the field node.

The two-dimensional field of `Virtual-HEPHY-SiC-AC-LGAD` uses a lateral mesh spacing of $20\ \mu\text{m}$, equal to the RC node pitch. The doping varies with depth, and the top and bottom DC contacts span the full device width. For a standalone solve, `raser field Virtual-HEPHY-SiC-AC-LGAD` reads the example's `field/config.json` and takes the default bias from the device file.

### `deposit` Stage (`stages/deposit`, `core/deposit`)

`GeneralDetectorConstruction` (`detector_construction.py`) reads `l_x`, `l_y`, `l_z` (in `um`) and `material` (supporting `"Si"`, `"SiC"`, `"Diamond"`) to build a box solid named `"Device"` at the center of the Geant4 world spanning $x \in [-l_x/2, l_x/2]$, $y \in [-l_y/2, l_y/2]$, $z \in [0, l_z]$, with the origin at the center of the top face (see [`deposit.md`](deposit.md) for details). Straight-line minimum-ionizing tracks (`mip_deposits`), laser injection (`LaserInjection`), and ionization pair conversion (`ionized_pairs`) likewise read these four keys to determine device spatial bounds, material mean ionization energy, Fano factor, and interband absorption coefficient table.

`metal_layers.front` stacks toward negative local z from `z=0`, and `back` toward positive local z from `z=l_z`. Either list can be omitted. The first layer touches the active volume. Sizes must be positive and finite, offsets finite, footprints within the device face, and names unique across both faces. Geant4 names each volume `slot:layer` and uses a NIST or setup-defined material. Metal takes part in transport and overlap checks. Only the active volume records deposits and produces recorded ionization pairs. The field solver uses the device mesh and contacts. When a strip device has `cross_section`, its front layers come from there and cover `l_x` × `l_y`. GDML setups reject a nonempty `metal_layers` block after loading.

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
2. **Undepleted layer and additional device circuitry (`circuit_parameters.py`, `device_circuit.py`, `pulse_edge.py`)**: Undepleted-layer parallel resistance and capacitance take the paired `undepleted_resistance_ohm` (`Ohm`) and `undepleted_capacitance_pF` (`pF`) from the device file first; when omitted, they are read from `<V>V.undepleted.json` solved by `field` (specific resistance divided by the device area, specific capacitance multiplied by it, `area_factor` in 1D and `l_x`×`l_y` in 2D and 3D; see W. Riegler, *Nucl. Instrum. Methods Phys. Res. A* 940 (2019) 453, doi:10.1016/j.nima.2019.06.056) with no such layer at full depletion. If the device file also configures `bias_resistance_ohm`, `coupling_capacitance_pF`, `metal_resistance_ohm_per_cm`, or `resistive_layer` (building a resistive network circuit via `device_row` or `device_grid`; the aluminum-implanted SiC sheet-resistance model comes from M. Spera et al., *Materials* 12 (2019) 3468, doi:10.3390/ma12213468 / `arXiv:2001.08021`), these elements are placed in front of the amplifier chain (see [`readout.md`](readout.md#how-the-program-uses-the-component) for netlist structure). With `resistive_layer`, the strips or pads are coupled to the layer through `resistive_layer.coupling` (without it they lie on the layer), and the layer is grounded through `resistive_layer.grounded` (optional); writing a top-level `bias_resistance_ohm`, `coupling_capacitance_pF` or `metal_resistance_ohm_per_cm` that is not `null` as well is an error. `pulse_edges` determines from `bias.electrode`, `bias.voltage`, and `read_out_contact` whether a readout electrode collects electrons or holes, setting the output pulse edge to `"rising"` or `"falling"`.

`bias.electrode` and each `name` in `read_out_contact` must match the contact names in the `field` mesh, except in a device with `resistive_layer`: there the weighting potential is solved on `resistive_layer.contact`, and each `name` in `read_out_contact` only names RC nodes and need not be a mesh contact (a single entry is a prefix: `node` gives `node1` … `node<read_ele_num>`).

## CNM Run 9088 S1M-2 Outer-Edge Section

IMB-CNM Barcelona RD50 Common Project Run 9088 sample `S1M-2` (`W5 LGA33`) is a single-pad silicon LGAD documented in C. Allaire et al., `arXiv:1804.00622v3` (Secs. 2.1, 2.2, 2.4, 3, 4.1, 4.2, 5.2; Figs. 1, 2, 13(c); Tables 1–3).

### Literature-Sourced Physical Quantities and Units

| Quantity | Published Value and Unit | Original Source |
| --- | --- | --- |
| Wafer and SOI stack | 4-inch SOI; nominal active silicon $50\ \mu\text{m}$, buried oxide $1\ \mu\text{m}$, support wafer $300\ \mu\text{m}$; back $\text{p}^+$ contacted through wet-etched deep access holes | Allaire et al., Sec. 2.1 (p. 3), Fig. 1 (right) |
| Measured effective active thickness $w$ | $45\ \mu\text{m}$ (reduced by front $\text{n}^+$ and back $\text{p}^+$ diffusions; derived from $C = 3.9\ \text{pF}$ with $\varepsilon_r = 11.7$) | Allaire et al., Sec. 2.1 (pp. 3–4), Table 1 caption (p. 7) |
| High-resistivity p-type bulk resistivity | $12\ \text{k}\Omega\cdot\text{cm}$ | Allaire et al., Sec. 2.1 (p. 3) |
| Gain-layer dopant and nominal implant dose | Boron (p-type), $1.9 \times 10^{13}\ \text{cm}^{-2}$ (medium dose `"M"`) | Allaire et al., Sec. 2.1 (p. 4), Table 1 (p. 7) |
| Multiplication and active areas | Multiplication area $1.0 \times 1.0\ \text{mm}^2$ (half-width $500\ \mu\text{m}$); active area $1.3 \times 1.3\ \text{mm}^2$ (half-width $650\ \mu\text{m}$) | Allaire et al., Sec. 2.1 (p. 3) |
| Front radial structure order | Central circular optical opening / $\text{n}^+$ + p-type multiplication layer $\to$ peripheral deep $\text{n}^+$ JTE ("NRing") and bias ring $\to$ `p-stop` $\to$ passivation gap $\to$ `Guard Ring` $\to$ outer passivation gap $\to$ `Channel Stop` $\to$ cut edge | Allaire et al., Sec. 2.1 (p. 3), Fig. 1 |
| Laboratory CV and IV references | CV (grounded guard ring): $C = 3.9\ \text{pF}$, depletion $< 50\ \text{V}$; IV (separate bias ring and guard ring): knee $35\ \text{V}$, strong gain onset $\sim 150\ \text{V}$, breakdown $V_{\text{BD}} \approx 250\ \text{V}$ | Allaire et al., Sec. 2.1 (p. 4), Fig. 2, Table 1 |
| Beam-test and efficiency-width references | $120\ \text{GeV}$ pions, $\sim 25\,^\circ\text{C}$, UCSC board `#1` total transimpedance $4700\ \Omega$ ($\pm 10\%$), noise $2.2\ \text{mV}$; at $220\ \text{V}$ and $40\ \text{mV}$ threshold, plateau $(98.6 \pm 0.1)\%$, $99.9\%$ width $898\ \mu\text{m}$, $50\%$ width $958\ \mu\text{m}$ | Allaire et al., Secs. 2.2, 2.4, 3, 4.1, 5.2, Tables 1–3, Fig. 13(c) |

### Explicit Outer-Edge Section, Ports, and Measurement Wiring

Pass the device dictionary, MSH path and refinement factor to `generate(definition, output, refinement=1.0)` in `CNM-Run9088-S1M-2.py`. The script accepts `--device`, `--output`, `--refinement` and `--audit-json`. Supply the resulting mesh to `raser field` through `mesh.gmsh_mesh.file`. Store it beside the project's `device.json`. With IV wiring use `raser field CNM-Run9088-S1M-2 -bias -220 -iv`. With beam wiring select `-iv -wf` for DC and weighting fields. The default tasks include a CV sweep and require CV wiring.

In `outer_edge_section` specify lengths in µm. Provide `optical_opening_radius_um`, `bias_ring_contact_um`, `jte_outer_um`, `p_stop_center_um`, `p_stop_width_um`, `guard_ring_implant_um`, `guard_ring_contact_um`, `channel_stop_implant_um`, `channel_stop_contact_um` and `cut_edge_um`. Each contact or implant interval is an inner and outer pair. Specify `null` for an absent channel-stop contact. Section 2.1 gives a single-pad active side length of 1.3 mm, hence a half-width of 650 µm. The paper does not specify the center or width of the `p-stop`. As an interior mesh division, the active half-width must satisfy `0 < active_half_width_um < cut_edge_um` or validation raises `ValueError`. Set `l_x` to the center-to-cut distance and `l_z` to 45 µm. Set internal depth divisions in `mesh_depth_breaks_um`, one spacing per layer in `mesh_depth_spacing_um`, and `core_um`, `edge_fine_um`, `guard_ring_um` and `outer_um` in `mesh_lateral_spacing_um`.

From `outer_edge_section` and `boundary_conditions`, the script builds a 2D radial half-section in DEVSIM `(depth, lateral)` coordinates (in `cm`): depth spans active silicon $z \in [0, w_{\text{active}}]$ and lateral position runs from the pad symmetry axis $r = 0$ to the mechanical cut edge $r = r_{\text{cut}}$, covering the central optical opening, `bias_ring` contact, multiplication-layer edge, peripheral deep $\text{n}^+$ JTE, `p-stop`, `guard_ring`, `channel_stop`, and `cut_edge`.

The generated MSH 2.2 mesh defines the 2D physical surface `silicon` and a complete, non-overlapping partition of the outer perimeter into 1D physical groups: front segments (`optical_window`, `passivation_core`, `bias_ring`, `passivation_inner`, `guard_ring`, `passivation_outer`, `channel_stop`, `passivation_edge`), bottom `back`, center line `symmetry_axis`, and dicing boundary `cut_edge`. `boundary_conditions.measurement_mode` distinguishes three port-wiring configurations and checks consistency against `mesh.gmsh_mesh.contact`, `bias.electrode`, and `read_out_contact`:

| Measurement Mode | `bias_ring` | `guard_ring` | `back` | `channel_stop` and `cut_edge` |
| --- | --- | --- | --- | --- |
| `cv` | DC reference / signal readout (in `read_out_contact` and mesh contacts) | Grounded in both DC and signal (explicitly required by Allaire Sec. 2.1; must be a mesh contact) | Reverse bias applied (DC bias, signal ground) | `channel_stop` explicitly declared grounded, floating, or unconnected; `cut_edge` potential and carrier boundary conditions declared separately |
| `iv` | Dedicated DC ammeter channel (must be a mesh contact, separate from `guard_ring`) | Dedicated DC ammeter channel (separate curve in Allaire Fig. 2; must be a mesh contact) | Reverse bias applied | Same as above |
| `beam` | Front to ground through 1 MΩ, signal readout (Allaire Sec. 2.2) | Wiring unspecified. Select `ground`, `floating` metal or `unconnected` (no contact) | Negative bias and signal ground | As above |

The silicon half-section uses `back_negative_front_ground` and `planar_effective_active_45um`, a nonpositive back bias and a zero front reference. Both IV meters take `ammeter_ground` or `ground`. Their actual reference potentials are unspecified. Use `neumann` potential at the cut. Choose either `insulating` or `surface_recombination` for the carrier flux. The latter requires `model="symmetric_midgap_srh"` and `surface_recombination_velocity_cm_s` (equal electron and hole velocities in cm/s). For `front_passivation`, select `insulating_neumann` with zero `fixed_interface_charge_cm2`, or `fixed_charge` with explicit signed sheet density (elementary charges per cm²). Both models represent passivation as a boundary on silicon. The 2D `area_factor` is an extrusion length in cm. Corners and the conversion to a full square ring require separate evidence.

In `doping.profiles_cm3`, supply activated donor profiles `front`, `jte`, `guard_ring` and acceptor profiles `bulk`, `gain`, `p_stop`, `channel_stop`, `back` in cm⁻³. Each expression specifies its own depth and lateral dependence. DEVSIM uses cm, with depth `x` and distance from the center `y`. Specify `doping.provenance`, `temperature` (K), `mobility_model`, `enable_gain` and, with gain enabled, `avalanche_model`. Unit markers in the fixture check zone order. The paper leaves net doping and the cut position unspecified.

### External Process and Boundary Inputs Not Reported in the Literature

Provide activated profiles, dimensions and boundary conditions for the half-section. Missing inputs raise `ValueError`. Unreported quantities are identified below. The passivation and backside vias use equivalent boundaries. Actual film thicknesses and via shapes are separate inputs for assessing that approximation.

1. **Process doping profiles (not reported in the literature)**: post-anneal activated boron gain-layer depth profile (peak depth, width, activated dose), front $\text{n}^+$ and deep $\text{n}^+$ JTE ("NRing") junction depths/doses/overlaps, `p-stop` / `Guard Ring` / `Channel Stop` junction depths and concentrations, and the mobility/temperature conversion from $12\ \text{k}\Omega\cdot\text{cm}$ to acceptor density.
2. **Outer mask dimensions and optical opening (not reported as text values in the literature)**: beyond the published $1.0\ \text{mm}$ multiplication area and $1.3\ \text{mm}$ active area, the central optical opening radius, JTE outer edge, guard-ring inner/outer radii, `Channel Stop`, and die cut width must be provided explicitly by the caller.
3. **Passivation, cut edge, and SOI back approximation (not reported in the literature)**: passivation thickness and fixed interface charge $Q_{\text{ox}}$, cut-edge defect states and surface recombination velocity, and the planar effective back-contact approximation to the $1\ \mu\text{m}$ buried oxide, $300\ \mu\text{m}$ support wafer, and etched access holes.
4. **Beam-test guard-ring and channel-stop wiring (not reported in the literature)**: Allaire Sec. 2.2 omits whether `guard_ring` and `channel_stop` were grounded or left unconnected during beam tests; callers must specify wiring explicitly in `boundary_conditions.ports` and retain comparisons across wiring states.
5. **Silicon permittivity convention**: Allaire Sec. 2.1 uses $\varepsilon_r = 11.7$ to infer $w = 45\ \mu\text{m}$ from $C = 3.9\ \text{pF}$, whereas RASER's built-in silicon relative permittivity is $11.9$ ($\sim 1.7\%$ parallel-plate difference at fixed thickness); both conventions must be reported in comparisons.

### Current and beam comparisons

`compare_ring_iv(record, *, bias_v, observed_na, lengths_cm)` compares both rings at the same bias magnitude. Supply an IV row from `contact_currents.json` with signed A/cm currents for both rings and the back and a conservation limit. The function checks all terminals, converts current magnitudes using a caller-supplied effective length (cm) per ring and returns calculated, observed and difference values in nA. At zero bias Fig. 2 provides only the guard-ring reading.

`beam_profile(y_um, peak_mv, *, bias_v, bin_edges_um, plateau_window_um)` uses 220 V from Fig. 13(c) and the 40 mV threshold in Table 3. Supply one reconstructed y (µm) and nonnegative peak (mV) per track, including zero responses. Results include binned efficiency, plateau mean and RMS, both half-plateau crossings, width and deviations from Table 3. Reconstructed coordinates already include telescope resolution (about 3 µm in Sec. 4.2). The center-line half-section uses absolute distance from the pad center while binning retains the signed coordinates.

`beam_from_currents` takes the same positions and bin settings, `time_s` and `currents_a` (tracks × time bins). A linear approximation uses 4700 Ω, 1.6 GHz and 2.2 mV RMS from Tables 1–2. Specify the scope setting `scope_bandwidth_hz` (2 or 3 GHz) and random generator `rng`. The actual scope setting and transfer function are unspecified. For complete readout peaks use `beam_profile` directly.

`beam_from_current_file(path, event_ids, y_um, ..., window_bins=...)` reads `bias_ring` from `current.h5` and matches reconstructed tracks one-to-one by event number. Specify a common readout window `window_bins` (at least two bins) from each event start covering the full drift and readout peak. Shorter drift records are extended with zero current to the end of the window at the recorded bin width. The response is sampled at bin right edges with noise added once. A zero response requires an event row, and the reader restores quiet sparse waveforms. A window shorter than a record, duplicate or missing IDs and missing or nonzero `carriers_without_field` raise `ValueError`.

## Built-in Components

The `Virtual-` prefix in the filename and `det_name` identifies a simulated variant of a published design. The institute names identify the reference designs. Projects using the earlier HEPHY example must update the `device` value and the device directory name.

`components/device/` contains the following 25 detector components:

| Component Name | Description | Source | Applicable Devices or Experiments |
| --- | --- | --- | --- |
| `3D-LGAD` | Si `lgad_pixel` device ($35 \times 35 \times 30\ \mu\text{m}$, 3D) | The Liu Manwen group (IMECAS): a 3D detector in 8-inch CMOS-compatible processing on $30\ \mu\text{m}$ epitaxial silicon, M. Liu et al., `arXiv:2412.13016`; H. Ji, M. Liu et al., `arXiv:2510.10031`; an enclosed deep trench round a central column, the 3D Gmsh mesh is generated automatically (see below the table) | |
| `3d_column_series` | Si `3D_column_series` device (one $50 \times 50 \times 100\ \mu\text{m}$ column cell, column radius $3\ \mu\text{m}$; the pitches `p_x`, `p_y` equal the cell width, $50\ \mu\text{m}$; two-dimensional cross-section, Gmsh mesh) | No public paper: the cross-section design comes from the maintainer; `3d_column_series.msh` is registered for parametric generation in [`core/field/gmsh_mesh`](../core/field.md#parametric-gmsh-mesh-generation-and-validation-gmsh_mesh) | |
| `AlGaN_GaN_HEMT_TRANSPORT_V1` | GaN `planar` device (2D AlGaN/GaN HEMT DC transfer-characteristic model), a transport-model verification fixture, not a measured radiation detector. The source and drain cover the entire left and right GaN buffer sidewalls, respectively. | Mobilities from H.-T. Kwak et al., *Appl. Sci.* 8, 974 (2018), doi:[10.3390/app8060974](https://doi.org/10.3390/app8060974), Table 2; polarization and band parameters from O. Ambacher et al., *J. Appl. Phys.* 85, 3222 (1999), doi:[10.1063/1.369664](https://doi.org/10.1063/1.369664), and 87, 334 (2000), doi:[10.1063/1.371866](https://doi.org/10.1063/1.371866); `hemt_physics.comment` records this | [`raser hemt`](../apps/hemt.md) (`drift_diffusion_v1` DC transfer sweep) |
| `ATLAS18LS` | Si `strip` device (physical envelope $97950 \times 97621 \times 320\ \mu\text{m}$, 2 rows × 1280 readout strips = 2560 channels plus 2 outer AC-grounded field-shaping strips per row, pitch $75.5\ \mu\text{m}$, row longitudinal partition $48360.5\ \mu\text{m}$ / nominal strip length $\approx 4.8\ \text{cm}$; shares the $305\ \mu\text{m}$ central periodic section with `ATLAS18SS`, `"Schwandt"` irradiation model) | Y. Unno et al., *2023 JINST 18 T03008*, doi:[10.1088/1748-0221/18/03/T03008](https://doi.org/10.1088/1748-0221/18/03/T03008), Tables 1, 3, 5 and Fig. 4 (die $97950\pm 20 \times 97621\pm 20\ \mu\text{m}^2$, physical thickness $320\pm 15\ \mu\text{m}$, active thickness spec $>270\ \mu\text{m}$ / expected mean $290$–$300\ \mu\text{m}$, bias-ring inner edge to cut edge $550\pm 20\ \mu\text{m}$ lateral / $450\pm 20\ \mu\text{m}$ longitudinal, n⁺ implant width $16\ \mu\text{m}$, AC Al width $22\ \mu\text{m}$, p-stop width $6$–$8\ \mu\text{m}$, max operating bias $-500\ \text{V}$, Table 5 post-irradiation spec temperature $-20\ ^\circ\text{C}=253.15\ \text{K}$ and fluence $1.6\times 10^{15}\ \text{n}_{\text{eq}}/\text{cm}^2$); central field depth $305\ \mu\text{m}$ and bulk doping $3.2\times 10^{12}\ \text{cm}^{-3}$ follow the central model and C. Jessiman et al., `ATL-ITK-PROC-2024-012` Sec. 3.1 CV fit ($304\ \mu\text{m}$, $3.2\times 10^{12}\ \text{cm}^{-3}$). LS uses the central approximation inside each nominal row | `raser field` (shares the central section with `ATLAS18SS`) |
| `ATLAS18SS` | Si `strip` device (physical envelope $97950 \times 97621 \times 320\ \mu\text{m}$, 4 rows × 1280 readout strips = 5120 channels plus 2 outer AC-grounded field-shaping strips per row, pitch $75.5\ \mu\text{m}$, row longitudinal partition $24180.25\ \mu\text{m}$ / nominal strip length $\approx 2.4\ \text{cm}$; includes no-rail inter-row regions `1B/2A`, `3B/4A` and central bias-rail inter-row region `2B/3A`; shares the $305\ \mu\text{m}$ central periodic section with `ATLAS18LS`, `"Schwandt"` irradiation model) | Y. Unno et al., *2023 JINST 18 T03008*, doi:[10.1088/1748-0221/18/03/T03008](https://doi.org/10.1088/1748-0221/18/03/T03008), Fig. 2(a), Tables 1, 3, 5 (die $97950\pm 20 \times 97621\pm 20\ \mu\text{m}^2$, Fig. 2(a) $97950.5\pm 20\ \mu\text{m}$; physical thickness $320\pm 15\ \mu\text{m}$; no-rail `1B/2A` and `3B/4A` implant tip gap $70\ \mu\text{m}$, tip to near AC pad center $410\ \mu\text{m}$, centerline to near/far staggered AC pad centers $445/795\ \mu\text{m}$; central bias-rail `2B/3A` centerline to 2B near AC pad center $675\ \mu\text{m}$ with polysilicon resistors on both sides; Table 5 temperature $253.15\ \text{K}$, fluence $1.6\times 10^{15}\ \text{n}_{\text{eq}}/\text{cm}^2$, bias $-500\ \text{V}$); central field depth $305\ \mu\text{m}$ and bulk doping $3.2\times 10^{12}\ \text{cm}^{-3}$ follow the central model and C. Jessiman et al., `ATL-ITK-PROC-2024-012` Sec. 3.1 | `raser field` (shares central section with `ATLAS18LS`) |
| `SCIPP-DJ-LGAD-1D` | Si `lgad` device with a default reverse bias of $+300\ \text{V}$ on `top`. The Gaussian gain layers peak at $4.0$ and $5.5\ \mu\text{m}$ with a standard deviation of $0.17\ \mu\text{m}$. The mesh spacing from $3.5$ to $6.0\ \mu\text{m}$ is $0.05\ \mu\text{m}$ | Y. Zhao, S. Ayyoub et al., *J. Phys. Conf. Ser.* 2374 (2022) 012171, doi:[10.1088/1742-6596/2374/1/012171](https://doi.org/10.1088/1742-6596/2374/1/012171), `arXiv:2101.00511`. The nominal Table 1 peak concentration of $3.0\times 10^{16}\ \text{cm}^{-3}$ gave a MIP gain of 1.79 at 300 V in a previous 1D RASER calculation with DEVSIM and `vanOverstraeten`. The library takes a peak of $4.0\times10^{16}\ \text{cm}^{-3}$ in both layers, the value this device file has carried since 2026-08-14; no basis for it is recorded, and it is above the $3.0\times10^{16}\ \text{cm}^{-3}$ of Table 1. The device does not fully reproduce the simulation results of the paper. The PR #51 report gives, for the refined mesh at 300 V, a peak field of $314.6\ \text{kV/cm}$ and a MIP gain of 7.57 (MIP injected uniformly over 50 µm as 200 clusters, `CalCurrent` with diffusion off, gain = integrated charge on `top` over that of a same-mesh pin without the gain layer: 7.56552 with 200 clusters, 7.56677 with 400); Fig. 3 reads approximately $310\ \text{kV/cm}$, and the 11.3 read from Fig. 5 is the ratio of the integrated MIP signal charge of the DJ-LGAD to that of a pin diode without the gain layer. | |
| `Virtual-HEPHY-SiC-AC-LGAD` | SiC `lgadstrip` device ($300 \times 300 \times 45\ \mu\text{m}$, 2D field; the resistive layer cut into $15$ RC nodes of $20\ \mu\text{m}$, 3 electrodes $60\ \mu\text{m}$ wide AC-coupled through $0.2\ \mu\text{m}$ of oxide at a pitch of $100\ \mu\text{m}$, the resistive layer grounded at its two end RC nodes 0 and 14) | AC-LGAD design extrapolated from the HEPHY Vienna / IMB-CNM 4H-SiC DC-LGAD layer stack (S. Onder et al., `arXiv:2510.14531`; no AC-LGAD fabrication measurement; submitted by Kuoyuan Liu, raser-team/raser PR 27). The resistive layer is grounded as the outer DC ring of a SiC AC-LGAD contacts the P++ layer directly (T. Yang et al., `arXiv:2610.27535`, section Device Structure). Estimated: the sheet resistance of $7000\ \Omega$ extrapolates a measured fit of the resistivity of p-type 4H-SiC (Asada et al., *Jpn. J. Appl. Phys.* 57 (2018) 088002) to $3 \times 10^{19}\ \text{cm}^{-3}$, which gives about $0.2112\ \Omega\cdot\text{cm}$, and divides it by the conducting thickness of $0.295\ \mu\text{m}$, the $0.3\ \mu\text{m}$ P++ layer less about $5\ \text{nm}$ depleted by charge balance, which gives $7159\ \Omega$, rounded to the nearest thousand, $7000\ \Omega$; it is not measured; the P++ layer of $0.3\ \mu\text{m}$ and the relative permittivity 3.9 of the oxide are assumptions | [`signal`](../bench/signal.md): `raser signal Virtual-HEPHY-SiC-AC-LGAD` reads `signal/config.json` of the built-in template `Virtual-HEPHY-SiC-AC-LGAD`; the current is given per RC node and read out on the three electrodes; the example sets the digitizer range to $-100 \ldots +700\ \text{mV}$ and triggers on CH2 at $+10\ \text{mV}$, rising |
| `HPK-Si-LGAD` | Si `lgad` device ($1300 \times 1300 \times 50\ \mu\text{m}$, 1D) | HPK (Hamamatsu Photonics) silicon LGAD, a real vendor part; the part number is still to be filled in | |
| `HPK-Si-PiN` | Si `planar` device ($1300 \times 1300 \times 50\ \mu\text{m}$, 1D) | HPK (Hamamatsu Photonics) silicon PiN, a real vendor part; the part number is still to be filled in | [Getting Started](../getting-started.md) and the built-in template `HPK-Si-PiN` (default device for [`signal`](../bench/signal.md) and other examples) |
| `IMB-CNM-iLGAD` | Si `ilgad_planar` device ($10000 \times 10000 \times 285\ \mu\text{m}$, 1D; $285\ \mu\text{m}$ high-resistivity p-type substrate with a 1D idealised gain layer) | A. Doblas et al., *Sensors* 23 (2023) 3450, doi:[10.3390/s23073450](https://doi.org/10.3390/s23073450), `arXiv:2202.01552` | |
| `ITk-md8` | Si `planar` device ($8000 \times 8000 \times 320\ \mu\text{m}$, 1D, with `"Schwandt"` irradiation model) | ATLAS ITk MD8 silicon planar diode (component model `ITk-md8`); thickness from arXiv:2504.20755 Sec. 2 | |
| `ITk-Si-strip` | Si `strip` device (retained legacy single-row simplified entry: $96791 \times 48000 \times 305\ \mu\text{m}$, $1282$ strips, pitch $75.5\ \mu\text{m}$, with `"Schwandt"` irradiation model; no row partitioning, outer margins, or field-shaping separation) | Legacy single-row central simplified model (active strip area and $305\ \mu\text{m}$ central field domain; use `ATLAS18SS` or `ATLAS18LS` for full-sensor multi-row layouts) | Retained legacy entry and regression tests |
| `LBNL-SiC-AC-LGAD` | SiC `lgad_pixel` device ($1000 \times 1000 \times 75.8\ \mu\text{m}$, 1D field; the resistive layer cut into $20 \times 20$ RC nodes of $50\ \mu\text{m}$, 4 electrodes of $100\ \mu\text{m}$ AC-coupled through $0.3\ \mu\text{m}$ of oxide at a pitch of $500\ \mu\text{m}$, grounded around the edge) | LBNL / NCSU / BNL collaboration: T. Yang et al., `arXiv:2610.27535`; layers from IEEE Electron Device Lett. 46 (2025) 845, doi:10.1109/LED.2025.3548509; From the papers: P++ layer $0.3\ \mu\text{m}$ of $10^{20}\ \text{cm}^{-3}$, gain layer $0.5\ \mu\text{m}$ of nominally $4 \times 10^{17}\ \text{cm}^{-3}$, drift layer $75\ \mu\text{m}$ of about $2 \times 10^{14}\ \text{cm}^{-3}$; measured in the papers: a gain of 7 to 8 at $500\ \text{V}$. Taken here: the donors of the gain layer are $3.6 \times 10^{17}\ \text{cm}^{-3}$, 90 % of the nominal value; this ratio is an assumption, the papers give no measured active concentration. The reason for it is computed: with the Hatakeyama coefficients the nominal value breaks down near $330\ \text{V}$, and $3.6 \times 10^{17}\ \text{cm}^{-3}$ gives the pairs of the bulk a gain of 6.7 at $500\ \text{V}$. Estimated: the sheet resistance of $630\ \Omega$ follows from the doping and is not measured; the buffer of $10^{18}\ \text{cm}^{-3}$, the substrate of $10^{19}\ \text{cm}^{-3}$ and the relative permittivity 3.9 of the oxide are assumptions | [`signal`](../bench/signal.md): `raser signal LBNL-SiC-AC-LGAD`, the current is given per RC node and read out on the four electrodes |
| `Virtual-LBNL-SiC-DC-RSD` | Virtual SiC `lgad_pixel` with the same layers, doping, bulk carrier generation rate (`G_const = 5e10` cm⁻³ s⁻¹), 500 V bias, 20 × 20 RC grid, four square pads and grounded ring as `LBNL-SiC-AC-LGAD`. Only `resistive_layer.coupling` is omitted so the pads contact the P++ sheet directly. | The AC model supplies the assumed 90% donor activation, one-cell ring and estimated sheet resistance of 630 ohm/sq. Direct readout is a simulation choice. | Compare AC and DC readout at the same injection point with the same front end |
| `NJU-PiN` | SiC `planar` device ($5000 \times 5000 \times 100\ \mu\text{m}$, 1D/2D) | Nanjing University (NJU) 4H-SiC PiN (component model `NJU-PiN`) | SiC example device for [`signal`](../bench/signal.md) and [`tct`](../bench/tct.md); [`bmos`](../apps/bmos.md) |
| `pCT_tracker` | Si `pixel` device (`88008 × 349980 × 400 um`, `386 × 1535` pixels, pitch `228 um` along both axes, with the pixel array filling the transverse area) | Head phantom tracker model | Six tracker slots in [`head_phantom`](deposit.md) |
| `Su2020-Diamond` | Single-crystal CVD diamond (`planar`, 4600 × 4600 × 300 µm) with centered Au on both faces (4000 × 4000 × 0.15 µm), +200 V at the bottom contact and readout at the top. The 2D section retains 300 µm insulating margins, and `area_factor = 0.4 cm` is the electrode width normal to the section. | K. Su et al., *Appl. Phys. Lett.* 116, 092104 (2020), doi:[10.1063/1.5135105](https://doi.org/10.1063/1.5135105); contact `ksu@xidian.edu.cn` | A generic slot with `facing: "downstream"` presents the top contact to the beam |
| `SCIPP-DJ-LGAD-3x3-pixel` | 3×3 Si pixel model (`lgadpixel`) with a 20 µm pitch in both directions. The model uses 18 × 18 µm² n++ implants and metal windows, 2 µm gaps and a p-stop grid. The external mesh `SCIPP-DJ-LGAD-3x3-pixel.msh` uses the silicon volume group `bulk`. Readout uses each pixel’s total weighting-field capacitance at the operating bias. Without a field capacitance it uses the parallel-plate estimate from one pitch area and the silicon thickness. | Table 1 gives both buried peaks as 3 × 10¹⁶ cm⁻³ at 4.0 and 5.5 µm. It calls 0.17 µm the Gaussian width. The model uses it as the standard deviation, giving an integrated dose of 1.278 × 10¹² cm⁻² per layer. Table 1 gives a p-type drift concentration of 3 × 10¹² cm⁻³. The n isolation layer ends where the n+ layer begins, and the p drift region begins where the p+ layer ends. For the intervening background, RASER chooses the p+ peak at a depth of 5.5 µm as the transition from n-type to p-type doping. The simulated design specifies a thickness of 50 µm, a 20 µm channel pitch, a continuous lightly doped n isolation layer and a 1 µm wide, 1 µm deep p-stop. [Ayyoub et al., Fig. 2, Table 1 and p. 5](https://arxiv.org/pdf/2101.00511#page=4), [Zhao et al., JPCS 2374 (2022) 012171](https://doi.org/10.1088/1742-6596/2374/1/012171) | |
| `SICAR-1` | SiC `lgad` device ($1000 \times 1000 \times 51.3\ \mu\text{m}$, 1D; the mesh goes on to the back contact at $66.3\ \mu\text{m}$) | Fully epitaxial 4H-SiC LGAD of IHEP: K. Wang et al., `arXiv:2306.09576`; S. Zhao et al., `arXiv:2405.18112`. From the papers: P++ layer $0.3\ \mu\text{m}$, gain layer $1\ \mu\text{m}$ of $1.4$–$1.48 \times 10^{17}\ \text{cm}^{-3}$, N⁻ bulk $50\ \mu\text{m}$; `l_z` is the sum of the three. Taken here: the bulk in three parts of $2.1 \times 10^{14}$, $4.8 \times 10^{14}$ and $1.8 \times 10^{16}\ \text{cm}^{-3}$, kept from the earlier device file of the group, where it has no source; the depletion stops near $25\ \mu\text{m}$. The buffer of $5\ \mu\text{m}$ and $10^{18}\ \text{cm}^{-3}$ and the $10\ \mu\text{m}$ of substrate of $10^{19}\ \text{cm}^{-3}$ in the mesh are assumed. S. Zhao et al., `arXiv:2507.12238` gives another bulk, $3.8 \times 10^{14}\ \text{cm}^{-3}$, and gain layer, $8.6 \times 10^{16}\ \text{cm}^{-3}$ | |
| `SICAR-1.4-PiN` | 4H-SiC `planar` device, 1D. The anode and epitaxial layer give `l_z` = 50.3 µm. The field mesh extends to 352.3 µm. The default top bias is −300 V and the small-signal frequency is 1 MHz | [Fu et al., 2026](https://doi.org/10.1109/TNS.2026.3745348), Fig. 1 and Sec. II, give the layers from top to bottom as a 0.3 µm p++ anode, 50 µm epitaxial layer, 2 µm n+ buffer and 300 µm n++ substrate. Depth scans show depletion growing from the buffer toward the anode, so the epitaxy is weakly p-type with a uniform acceptor density equal to the net doping of $4.24\times10^{13}\,\mathrm{cm}^{-3}$ from the 1 MHz C–V measurement. Anode acceptors, buffer donors and substrate donors use $10^{19}$, $10^{18}$ and $10^{20}\,\mathrm{cm}^{-3}$; these three values have no source yet and await the source paper. The lateral spans use the 880 µm circular opening diameter in Fig. 1 and `area_factor` uses its area $\pi(440\,\mu\mathrm{m})^2$. The paper gives no measured junction area. Compare depletion widths using the paper’s $50\,\mu\mathrm{m}\times C_{\rm FD}/C(V)$ | |
| `SiC_DC-RSD_strip` | SiC `lgadstrip` device with DC-coupled resistive readout (DC-RSD) ($420 \times 420 \times 65\ \mu\text{m}$, 2D field, avalanche gain on, nominal bias $600\ \text{V}$; $50\ \mu\text{m}$ epitaxy of $0.3\ \mu\text{m}$ P++, $0.5\ \mu\text{m}$ gain layer and $49.2\ \mu\text{m}$ drift layer over a $5\ \mu\text{m}$ buffer and $10\ \mu\text{m}$ substrate; P++ resistive layer cut into 21 RC nodes of $20\ \mu\text{m}$ with default sheet resistance $1000\ \Omega$, 3 strips of $60\ \mu\text{m}$ lying on the layer at a pitch of $120\ \mu\text{m}$, the layer not grounded otherwise; `area_factor` is the length normal to the solved plane, $0.042\ \text{cm}$) | The DC-RSD readout follows L. Menzio et al., *Nucl. Instrum. Methods Phys. Res. A* 1041 (2022) 167374, doi:10.1016/j.nima.2022.167374. Doping profile: P++ acceptors $3 \times 10^{19}\ \text{cm}^{-3}$ ($0$–$0.3\ \mu\text{m}$), active gain donors $3.6 \times 10^{17}\ \text{cm}^{-3}$ ($0.3$–$0.8\ \mu\text{m}$, assuming 90% activation of nominal $4 \times 10^{17}\ \text{cm}^{-3}$, matching `LBNL-SiC-AC-LGAD`), drift donors $1.8 \times 10^{14}\ \text{cm}^{-3}$ ($0.8$–$50\ \mu\text{m}$), and $10^{19}\ \text{cm}^{-3}$ donors in both buffer and substrate; default `resistive_layer.sheet_resistance` is a chosen value of $1000\ \Omega$ (not measured; overridable via `readout.sheet_resistance`). Operating point from DEVSIM with Hatakeyama at $300\ \text{K}$: fully depleted by $500\ \text{V}$, and at $600\ \text{V}$ the peak field is $3.524\ \text{MV/cm}$ with breakdown integral $I_{\text{bd}} = 0.860 < 1$ and bulk multiplication $M = 7.14$ (`planar_gain` $= M - 1 = 6.14$) | |
| `SCIPP-DJ-LGAD-3-strip` | Three-strip Si model (`lgadstrip`) with a built-in, one-pitch 2D mesh. The model uses 5 mm strips and 18 µm wide n++ implants and metal windows with 2 µm gaps. The weighting-field entry `neighbour1` sums both sides in F/cm. Multiply by strip length in cm and divide by two for one neighbour. | Table 1 gives both buried peaks as 3 × 10¹⁶ cm⁻³ at 4.0 and 5.5 µm. It calls 0.17 µm the Gaussian width. The model uses it as the standard deviation, giving an integrated dose of 1.278 × 10¹² cm⁻² per layer. Table 1 gives a p-type drift concentration of 3 × 10¹² cm⁻³. The n isolation layer ends where the n+ layer begins, and the p drift region begins where the p+ layer ends. For the intervening background, RASER chooses the p+ peak at a depth of 5.5 µm as the transition from n-type to p-type doping. The simulated design specifies a thickness of 50 µm, a 20 µm channel pitch, a continuous lightly doped n isolation layer and a 1 µm wide, 1 µm deep p-stop. [Ayyoub et al., Fig. 2, Table 1 and p. 5](https://arxiv.org/pdf/2101.00511#page=4), [Zhao et al., JPCS 2374 (2022) 012171](https://doi.org/10.1088/1742-6596/2374/1/012171) | |
| `pCT_calorimeter` | Polystyrene (`G4_POLYSTYRENE`) `pad` calorimeter ($110000 \times 410000 \times 255000\ \mu\text{m}$), `direct_edep: true`: it records Geant4 deposited energy only, with no field, current or readout | No public paper: the end calorimeter configuration of the `pimg` head model | [`pimg`](../apps/pimg.md) (end calorimeter slot `calorimeter`) |
| `TAICHU3` | Si `pixel` device ($1500 \times 1500 \times 20\ \mu\text{m}$, $60 \times 60$ pixels, pitch $25 \times 25\ \mu\text{m}$) | TAICHU3 CMOS pixel sensor (component model `TAICHU3`) | [`telescope`](../bench/telescope.md) (default reference layer and example sensor). The device has no built-in field mesh or `defect` block. Its default fluence is `0` |
| `X1` | Si `strip` device (40 strips, pitch $76.2\ \mu\text{m}$, strip length $2825\ \mu\text{m}$, substrate thickness $150\ \mu\text{m}$) | Parameters provided by the maintainer (40 strips, $76.2\ \mu\text{m}$ pitch, $2825\ \mu\text{m}$ length, $150\ \mu\text{m}$ thickness, $18\ \mu\text{m}$ n⁺, $2\ \mu\text{m}$ p-stop, 32 central readout strips, $50.05\ \text{pF}$ / $1.82\ \text{M}\Omega$, backside bias $-200\ \text{V}$); bulk and box implant concentrations are generic idealized assumptions | `raser field` |

The `X1` 2D cross-section contains all 40 strips, with $18\ \mu\text{m}$ n⁺ implants and $2\ \mu\text{m}$ p-stops between adjacent strips. Weighting fields are solved for the central 32 readout channels (`C05`–`C36`). The field model holds the four free strips on each side (`T01`–`T08`) at the reference potential (which adds extra shielding on the outermost readout strips `C05`/`C36`). Each readout channel uses a $50.05\ \text{pF}$ AC coupling capacitor and a $1.82\ \text{M}\Omega$ bias resistor. The p-type bulk concentration is estimated as $6.7\times10^{12}\ \text{cm}^{-3}$ from an assumed $2\ \text{k}\Omega\,\text{cm}$ resistivity; the n⁺ and backside p⁺ ($10^{19}\ \text{cm}^{-3}$) and p-stop ($4\times10^{16}\ \text{cm}^{-3}$) regions use idealized $1\ \mu\text{m}$ uniform box profiles without surface oxide or interface charge (p-stops act as floating conductors in the weighting field, so inter-strip capacitance is a geometric lower bound). The cross-section is extruded along the strips, with insulating boundaries at the sides and in the surface gaps. The full-width 40-strip mesh has 20,735 nodes and 39,984 triangles, and completes the $0$ to $-200\ \text{V}$ sweep with `raser field X1 -bias -200 -iv`.

`3d_column_series` is the two-dimensional cross-section of one $50 \times 50\ \mu\text{m}$ column cell in an n-type bulk (donors $10^{13}\ \text{cm}^{-3}$): the $p^+$ read-out column `readout` is at the centre and the $n^+$ ground columns `ground` are at the four corners, the columns have a radius of $3\ \mu\text{m}$ (the circles cut out of the mesh, which are the electrodes), everything within `column_diffusion_um = 0.5` µm outside each column (within $3.5\ \mu\text{m}$ of a column centre) is doped to $10^{19}\ \text{cm}^{-3}$ (acceptors at the read-out column, donors at the ground columns), and the bias of $-50\ \text{V}$ is on the read-out column. The field lies in the cross-section and is zero along the depth, so the drift time limit is given by `max_drift_time_ns` ($20\ \text{ns}$) in the device file. The library does not ship the mesh `3d_column_series.msh`; before field solving or drawing, `3d_column_series.py` beside the device file generates it from the geometry keys `column_cell_x_um`, `column_cell_y_um`, `column_radius_um`, `column_diffusion_um`, `readout_column_x_um`, `readout_column_y_um`, and `ground_columns_um` (four `[x, y]` pairs, all in `µm`) as a structured 2D O-grid `transfinite` mesh conforming to both the circular electrodes and the diffusion shells (with 8-fold mirror symmetry of both nodes and triangles). The generator raises `ValueError` unless the cell is square with the read-out column at its centre and the four ground columns on its corners, `column_diffusion_um` is `0` or at least $10^{-3}\ \mu\text{m}$, its sum with the column radius is below half of $(W/2)/\sqrt{2}$ ($W$ is the side of the cell), and no triangle angle exceeds $95^\circ$. See [`core/field`](../core/field.md#parametric-gmsh-mesh-generation-and-validation-gmsh_mesh) and [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh) for how the generator is found and the mesh is cached. The cross-section assumes that the columns run through the whole thickness; the ends of the columns and the effects of the front and back faces are left out.

The loader accepts six optional [geometry parameters](../core/device.md) for `SCIPP-DJ-LGAD-3x3-pixel`. That device is not registered in `core/field/gmsh_mesh` and still uses an external `SCIPP-DJ-LGAD-3x3-pixel.msh` mesh only.

Where the mesh of a device with `mesh.gmsh_mesh.file` comes from is given in [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh).

#### Electrode and contact window examples (µm)

| Device, electrode | Cell $x$ / $y$ | Electrode $x$ / $y$ | `extent_of` |
| --- | --- | --- | --- |
| `top641` of `ITk-Si-strip` (1282 strips) | 48320–48395.5 / 0–48000 | 48349.75–48365.75 / unknown | `"contact window"` |
| `row1_top1` of `ATLAS18SS` (4 rows × 1280 readout strips + 2 grounded field-shaping strips per row) | 655–730.5 / 450–24630.25 | 684.75–700.75 / unknown | `"contact window"` |
| `row1_top1` of `ATLAS18LS` (2 rows × 1280 readout strips + 2 grounded field-shaping strips per row) | 655–730.5 / 450–48810.5 | 684.75–700.75 / unknown | `"contact window"` |
| `pad1` of `LBNL-SiC-AC-LGAD` (4 pads, 400 current channels) | none | 200–300 / 200–300 | `"pad"` |

#### `ATLAS18SS` and `ATLAS18LS` Thickness Split and External Parameters Not Given in the Literature

Unno 2023 p. 5, Fig. 2(a) details SS only. At `1B/2A` and `3B/4A`, 70 µm spans the opposing implant tips, 35 µm is half the gap and 410 µm runs from the local tip to the near AC pad center. These dimensions do not apply to LS.

The 1282 pitch cells are centered on the nominal 97950 µm die (Unno et al., JINST 18 T03008, Table 1 and Fig. 2(a)). The first readout cell starts at x = 655 µm. Equal subdivisions of the 96721 µm between the two 450 µm margins give row boundaries. Central capacitances use the nominal strip lengths in the abstract and Section 2 (SS 2.4 cm, LS 4.8 cm) times the per-cm result. Exact lengths require both implant endpoints.

At an SS rail-free gap the implant ends 35 µm from the center. The near AC pad center is 410 µm from that tip, giving offsets of 445 and 445 + 350 = 795 µm from the center. The stagger reverses on the opposite side of the same strip. The labeled near offset at the outer end and 2B is 675 µm. The 56 × 200 µm² AC pads (Table 1) extend 100 µm past their centers. The central model reserves 795 + 100 = 895 µm at rail-free ends and 675 + 350 + 100 = 1125 µm at outer and rail ends. These are query limits. Separate 3A pad dimensions, rail width, contact outlines and the precise field transition are absent from the paper. The 1125 µm exclusion on both sides of the rail imposes a query limit without assigning a 3A dimension. Inter-row, pad and shaping-strip queries require local fields.

SS, LS and `ITk-Si-strip` use the same symmetric transverse grid. Each gap between a p-stop boundary and a contact edge is 26.75 µm. The existing 1 µm spacing gives 26 whole steps and a remaining 0.75 µm step placed next to the contact on both sides. The additional grid lines at 29 and 46.5 µm from the left cell boundary are numerical subdivisions. All three enable `symmetric_triangles` to pair the triangles across the 37.75 µm midline. Recompute DC and weighting fields for the new single-row mesh. Existing nodes retain their original samples.

For reproducibility the central comparison uses the established `ITk-Si-strip` operating point of −500 V, 254 K and Schwandt fluence 1.7×10¹⁵ n_eq/cm². Unno Table 5 specifies 253.15 K and 1.6×10¹⁵ n_eq/cm² for post-irradiation testing. The step implants reproduce that model. The papers omit measured process profiles for these devices. Jessiman et al., ATL-ITK-PROC-2024-012 Sec. 3.1 report the bulk doping from a CV fit to one unirradiated sample. DC uses 0 V implants and puts the entire bias on the equivalent back contact, neglecting voltage drop from 305 to 320 µm. Deposits in that interval count towards the total but lie outside transport. Weighting drives one equivalent strip contact at unit potential with the other strips and back grounded. The shaping strips have grounded AC pads. Quantitative metal signals require the dielectric stack, local terminal wiring and LS end and edge signal scans at matching conditions.

- **Physical thickness vs. central field domain**: Both components use the Unno 2023 Table 1 physical thickness $l_z = 320\ \mu\text{m}$ ($\pm 15\ \mu\text{m}$) for the whole-die envelope and material budget, while the shipped 2D central field section uses a $305\ \mu\text{m}$ field depth (at the lower tolerance bound of $320\pm 15\ \mu\text{m}$ and close to the $304\ \mu\text{m}$ unirradiated CV fit of Jessiman et al. 2024, distinct from the Table 5 active thickness specification $>270\ \mu\text{m}$ and expected mean $290$–$300\ \mu\text{m}$). The $305\ \mu\text{m}$ plane is an equivalent back contact; the physical backside p⁺ diffusion thickness is **not given in the literature**, and $305$–$320\ \mu\text{m}$ lies outside the central section valid domain (raising `OutsideSection`).
- **Central section and external process parameters not given in the literature**: The 2D central section keeps the established step doping profile (bulk acceptors $3.2\times 10^{12}\ \text{cm}^{-3}$, back acceptors $10^{15}\ \text{cm}^{-3}$, centered $6\ \mu\text{m}$ p-stop acceptors $4\times 10^{16}\ \text{cm}^{-3}$, $16\ \mu\text{m}$ front n⁺ donors $10^{19}\ \text{cm}^{-3}$, each $1\ \mu\text{m}$ deep) and $16\ \mu\text{m}$ contact window. Unno 2023 Tables 1 and 5 specify implant width $16\ \mu\text{m}$, AC Al width $22\ \mu\text{m}$, p-stop width $6$–$8\ \mu\text{m}$, $C_{\text{AC}} > 20\ \text{pF/cm}$, and resistivity $>3.5\ \text{k}\Omega\cdot\text{cm}$.

Rail widths, both rail-to-tip distances, resistor lengths, ring widths and spacings, edge metal, dielectric layers, interface charge and cut-surface recombination data remain incomplete. Table 1 gives an upper limit of 20 µm for the punch-through protection gap. Local sections have no solver entry point.

The 70 µm gap and 410 µm pad offset in Unno 2021 Fig. 4 apply to ATLAS17LS. Unno 2023 Fig. 4 shows two ATLAS18LS rows. Sec. 2.1 leaves the end and inter-row pad dimensions unspecified. LS selects `nominal_partition` and divides the span between the inner bias-ring edges equally. The two rows reuse the central section at 450 < y < 48810.5 and 48810.5 < y < 97171 µm, respectively, with 655 ≤ x ≤ 97295 µm and 0 ≤ z ≤ 305 µm. Row selection determines the readout channels. Within a row the field varies only across the strips and in depth. The approximation applies to strips away from the ends and sides. The row boundary is nominal. Values near the ends or on the outermost readout strip represent only the periodic model. Local fields near pads, row boundaries, shaping strips and guard rings require their own cross sections and wiring.

### Estimating SRH lifetimes from measured silicon I–V curves

#### Unirradiated `ITk-md8`

[Mikeštíková et al., Fig. 2a and Sections 2 and 3.1](https://arxiv.org/abs/2504.20755) measured bulk and surface currents separately at $(20\pm0.1)\,°\mathrm{C}$ and below 1% relative humidity. Use only the green diamonds labelled `I_Bulk MD8`. Exclude MD8p, total current and surface current. The diode is 320 µm thick and has an active area of 0.545 cm². To avoid the steep rise at lower bias, the fit uses 11 points at 20 V intervals from 300 to 500 V reverse bias.

For this 1D model under these conditions, **the two effective lifetimes sum to about 140 ms**. The example splits the sum equally and retains extra digits for reproducibility. The settings apply only to field solves in this project. Silicon still defaults to 1 ms per carrier. Ordinary simulations do not read measurements. The drift attenuation settings remain unchanged.

In a new directory with `RASER_PROJECT_PATH` unset, create `ITk-md8/field/config.json` as follows. From that new directory run `raser field ITk-md8 -bias -500 -iv`. For the default lifetime curve under the same conditions, omit the `srh_lifetime` member and keep the temperature, area and zero fluence. Each point under `ITk-md8/field/points/` has its own `iv.csv`.

```json
{
  "workflow": "field", "device": "ITk-md8",
  "field": {
    "voltage": -500, "irradiation_flux": 0, "mode": "full",
    "device": {
      "temperature": 293.15, "area_factor": 0.545,
      "srh_lifetime": {"tau_n": 0.069826, "tau_p": 0.069826}
    }
  }
}
```

**Plot reading uncertainty.** In the original 1910 × 1310 pixel figure, measured from the top left, x = 204 to 1812 corresponds to 0 to −600 V and y = 1131 to 115 corresponds to 0 to 1.4 nA. Use the centre column and three columns on each side at each bias. Take the median of the midpoints between the upper and lower edges of the green diamond in these columns. A vertical shift of two pixels gives ±0.00276 nA. Shifting every point together up and down and fitting again gives sums of 136.8–142.7 ms. This sensitivity to reading the plot excludes temperature, instrument and model uncertainty.

**Fit and independent solve.** Let $S=\tau_n+\tau_p$. First solve with equal lifetimes of 60 ms each and then 70 ms each. At each voltage these two solutions determine the coefficients of $|I(V)|\simeq b_V+a_V/S$. The corresponding values of $S$ are 120 and 140 ms. With $M_V$ denoting the measured current magnitude, unweighted least squares over the 11 points gives $S=\sum_V a_V^2/\sum_V[a_V(M_V-b_V)]=139.652$ ms.

Each lifetime pair below has a separate DEVSIM 2.10.0 solve. Currents are magnitudes in nA. The residual is the 69.826 ms solution minus the digitized measurement, calculated before rounding. Six decimals are retained for reproducibility and do not indicate measurement precision.

| Bias (V) | Digitized | Default 1 ms each | 60 ms each | 70 ms each | 69.826 ms each | Residual |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| −300 | 0.385138 | 9.279302 | 0.430640 | 0.409214 | 0.409535 | +0.024397 |
| −320 | 0.396850 | 9.393416 | 0.435138 | 0.413448 | 0.413772 | +0.016922 |
| −340 | 0.405118 | 9.432175 | 0.438668 | 0.416892 | 0.417218 | +0.012099 |
| −360 | 0.413386 | 9.451894 | 0.441886 | 0.420070 | 0.420396 | +0.007011 |
| −380 | 0.421654 | 9.463350 | 0.444763 | 0.422927 | 0.423253 | +0.001600 |
| −400 | 0.427165 | 9.473507 | 0.447371 | 0.425516 | 0.425842 | −0.001323 |
| −420 | 0.434055 | 9.477789 | 0.449714 | 0.427854 | 0.428181 | −0.005874 |
| −440 | 0.439567 | 9.482024 | 0.451985 | 0.430121 | 0.430448 | −0.009119 |
| −460 | 0.445079 | 9.488647 | 0.454297 | 0.432422 | 0.432749 | −0.012329 |
| −480 | 0.450591 | 9.495643 | 0.456673 | 0.434787 | 0.435114 | −0.015477 |
| −500 | 0.454724 | 9.500233 | 0.459115 | 0.437223 | 0.437551 | −0.017174 |

The root mean square error over the 11 fitted points falls from 9.0242 nA with the default lifetimes to 0.0131 nA. Between 300 and 500 V reverse bias the measured current rises by 0.0696 nA and the simulation by only 0.0280 nA. Changing lifetime alone leaves this slope discrepancy. Two further solutions with electron and hole lifetimes of 20 and 119.652 ms and then the reverse differ by at most 0.000444 nA over these 11 points, less than the plot reading uncertainty. The data cannot determine the two lifetimes separately.

**Range of use.** The fit excludes 100 V reverse bias. There the measured curve reads 0.12953 nA and the same fitted parameters give 0.32906 nA, an excess of 0.19953 nA. Temperature also matters inside the fit interval. With both lifetimes fixed at 69.826 ms, separate solves at 293.05 K and 293.25 K give 0.43126 and 0.44393 nA at 500 V reverse bias. The largest change relative to 293.15 K is 0.00638 nA, greater than the plot reading uncertainty.

#### Measurements that do not yet determine a lifetime

**Strip sensors.** [Unno et al., Table 5, Figs. 10a–b and 11, footnote 16](https://doi.org/10.1088/1748-0221/18/03/T03008) report total leakage for unirradiated full sensors. Normalized to 20 °C at 500 V reverse bias, the most populated current density bins are (1.7, 1.8] for `ATLAS18SS` and (1.6, 1.7] nA/cm² for `ATLAS18LS`. Each label gives the upper bin edge. Using the midpoint leaves a half-bin width of 0.05 nA/cm². The bins cannot establish instrument uncertainty or the bulk current of an individual sensor.

For each strip sensor and the 3D pixel, create `<device>/field/config.json` as above. Change the top-level `device` to the corresponding name, remove `field.device.area_factor`, and keep zero fluence and `full` mode. Set the bias, temperature and lifetimes as described below. The command-line `-bias` overrides the file voltage.

The two models share a 305 µm deep periodic central section. Set `field.device.temperature` to 293.15 K, then run `raser field ATLAS18SS -bias -500 -iv` or `raser field ATLAS18LS -bias -500 -iv`. Divide the current magnitude by pitch times unit strip length (75.5 µm × 1 cm = 0.00755 cm²).

At 500 V reverse bias, the SS run with 10 ms per carrier gives 5.163007 nA/cm² and the LS run with 20 ms per carrier gives 4.347420 nA/cm². Using these two solutions to determine the coefficients in $J=b+a/S$ for the central section predicts 3.93963 nA/cm² at 40 ms per carrier. Solving again for SS with both lifetimes set to `0.04` seconds gives 3.93951 nA/cm². The different lifetime inputs preclude attributing the differences to the layouts. The central section excludes the sensor edges, so this comparison cannot assign a lifetime to either device.

**3D pixels.** [Liu et al., Section IV-A and Fig. 7a](https://arxiv.org/abs/2412.13016) report a reverse I–V curve for A21-21 at 25 °C. The solid black line gives about 9.56, 11.10 and 12.20 pA at 10, 15 and 20 V. Half the line width gives a reading uncertainty of about ±2.2% on the log scale (four decades in 321.84 pt, half-width 0.75 pt). The paper describes a 5 × 5 array without specifying how many pixels were connected in parallel for the I–V measurement. The `3D-LGAD` model represents one pixel. Neither using the array current directly nor dividing it by 25 is justified. [Ji et al., Table II and Fig. 9c](https://arxiv.org/abs/2510.10031) report 10.4 pA at 20 V for DL6, a single pixel of the same size. The table gives no measurement temperature and the figure has no DL6 curve. Neither paper separates bulk and surface currents.

In `3D-LGAD/field/config.json`, set `field.device.temperature` to 298.15 K, omit `srh_lifetime` for the default 1 ms per carrier, and run `raser field 3D-LGAD -bias 20 -iv`. The simulated single pixel gives 0.0109 pA at 10 V and 0.0168 pA at 20 V. Both measurements above exceed the simulated current by a large margin. The available data cannot isolate the contribution of the bulk generation lifetime to that difference.

**Other silicon devices.** [Doblas et al., Fig. 9d and 9f](https://arxiv.org/abs/2202.01552) report about 10 nA for an `IMB-CNM-iLGAD` pad. There is already gain at full depletion at 70 V and the active area of that pad is unspecified. [Allaire et al., Fig. 2](https://arxiv.org/abs/1804.00622v3) measure the bias and guard ring currents of `CNM-Run9088-S1M-2` separately. Reproducing them requires missing implant profiles and edge dimensions. [Figure 12](https://arxiv.org/abs/2101.00511) for the `SCIPP-DJ-LGAD` family shows simulations. The exact samples for `HPK-Si-PiN` and `HPK-Si-LGAD` are unspecified. The remaining simplified models also lack measured curves matching their configurations.

### Body-fitted mesh of `3D-LGAD`

`raser field 3D-LGAD -bias 57 -iv` generates, validates, and caches the mesh; nothing has to be prepared. The generator is `3D-LGAD.py` beside the device file ([how it is found](../core/field.md#parametric-gmsh-mesh-generation-and-validation-gmsh_mesh)), and the library does not ship the mesh. To look at the mesh without a solve, run this file: it writes another `3D-LGAD.msh`, into its own folder unless given `--output <path>`. `raser field` does not read that copy in the library folder, but it uses a mesh of this name in the project's `components/device/` as it is ([order of the sources](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh)).

The generator supports only square pixels and reads the top-level keys `l_x`, `l_y`, `l_z`, `column_width_um` (diameter), `column_depth_um`, `column_diffusion_um` (shell thickness), `trench_width_um`, and `trench_depth_um`. Dimensions that do not fit, tetrahedra across the surface of the column, the tip sphere, or the shell, and neighbouring tetrahedra that do not share a whole face raise `ValueError`. The default segments pass these checks for columns 0.1–0.6 µm in diameter with shells 0.15–0.5 µm thick, the other dimensions being those of this device; the accuracy has been compared with a refined mesh only for the dimensions of this device; changing only the shell to 0.1 µm, or only the diameter to 0.7 µm, already fails the surface check. The [expressions](#doping-expressions) of `doping` refer to these dimensions, so the doping changes with the mesh.

A wider column needs smaller radial ratios, given in Python; put the mesh it writes in the project's `components/device/` together with the changed device file. For a diameter of 1.0 µm:

```python
from importlib import import_module
from pathlib import Path

from raser.core.device.build_device import device_json

lgad_3d = import_module("raser.components.device.3D-LGAD")
device = device_json("3D-LGAD")
device["column_width_um"] = 1.0
lgad_3d.build_3d_lgad_mesh(
    device, device["mesh"]["gmsh_mesh"], Path("3D-LGAD.msh"), prog_trans=1.2
)
```

The example writes only the mesh; `column_width_um` in the device file has to be changed to the new dimension as well. With a shell of 0.5 µm, `prog_trans=1.2` for diameters of 0.8 and 1.0 µm, and `prog_shell=1.0` as well for 2.0 µm, give meshes that pass the checks but have not been compared with refined ones; a thinner shell may need other values.

The mesh divides the pixel into two parts. A square prism of side $4\ \mu\text{m}$ round the axis holds, from the inside out, the column, the diffusion shell, and epitaxy that passes from round to square; near the tip the shell closes in a concentric hemisphere. Outside the prism, bricks split into tetrahedra fill the epitaxy, the half of the trench inside the pixel, and the substrate. There are three reasons for this layout:

- **Every step of the doping lies on mesh faces.** A cell counts with the concentration at its centroid, so cells across a step would turn the interface into a staircase. Mesh faces follow the column wall, the column end, the cylinder and hemisphere of the shell, the inner trench walls, and the top of the substrate. Inside the shell the tip sphere meets the shell along the column on a part of the sphere; the last few layers along the shaft lie at the depths where this part passes through the radial nodes of the shell, and no cell lies across it. Flat cell faces approximate the circles and the sphere, and the volumes of the shell inside and outside the sphere differ from the exact ones by about 1%.
- **The field peaks on the outer face of the shell,** so the radial steps shrink towards it from both sides, to first layers a few tens of nanometres thick.
- **Carrier densities must not solve to negative values,** which requires a nonnegative [signed Voronoi face](../core/field.md) for every edge. The cells are therefore Delaunay cells, with radial mesh lines along the shaft; only one eighth of the pixel is triangulated and then mirrored into the other seven, so the mesh has the symmetry of the pixel.

The mesh has about 26,000 nodes. Near the tip a few tetrahedra are almost flat; the constant field inside them is meaningless, and the peak field is taken from the recovered nodal field. The Gmsh 2.2 coordinates are depth, pixel x, and pixel y in cm. The epitaxy, substrate, and electrodes share silicon nodes in `bulk`. Where they overlap the column takes precedence, then the tip sphere, then the shell.

`center` holds only the front triangles inside the column, and `trench` covers the square trench ring on the front and the whole back face at $35\ \mu\text{m}$. The trench is grounded and `center` ramps from 0 to +57 V with the [field solver](../core/field.md) defaults.

To import a Sentaurus field ordered x, y, depth, use a separate device file retaining `mesh.mesher = "sde"`.

This device enables [tetrahedral quadrature](../core/field.md) (`mesh.gmsh_mesh.tetrahedral_quadrature`): the fixed charge counts each cell's geometric volume with the doping at its centroid.

**The device breaks down at about 60 V and should not be used above it;** the default bias of the device file is 57 V. This is the value of the model with its present tip doping and no bias limit for the fabricated sensor (see below the table). Breakdown means that the impact ionization integral along a field line reaches 1, beyond which the local model has no finite steady multiplication. From 50 V the field peaks at the lower end of the cylinder of the shell, right beside the tip sphere. With 1.3, 1.5, and 1.75 times the mesh segments the peak field rises by only 1–2% and the breakdown voltage by only about 0.5 V: for these two quantities the default mesh is good enough, and its breakdown voltage is slightly on the safe side. The ramp of the default mesh from 0 to 60 V, without the capacitance, took about 3 hours on one thread of a cluster and about 5.7 GB of memory; the next step, from 60 to 63.2 V, did not converge.

No command gives the peak field and the ionization integral; they come from `Potential_<V>V.pkl` of the field node, by taking the constant field of each tetrahedron and averaging it onto the nodes by volume. The ionization integral uses the `vanOverstraeten` coefficients at 300 K along the lines of this field and is accumulated from the end where the electrons leave (the column). Interpolation onto a uniform grid lowers the peak around the column and does not replace the nodal values.

The [breakdown check](../core/current.md) of `raser current` and later stages integrates along the depth only and gives less; it raises `ValueError` only about 1 V above the breakdown voltage given here.

Comparison with the paper: `arXiv:2412.13016`, Sec. IV, gives for this layout (A21-21) full depletion at about 10 V, and the capacitance of this device also levels off after about 10 V. In the paper the collected charge rises by impact ionization at 40–50 V and waveforms were measured up to 55 V; the breakdown voltage computed for this device lies above that. With the light of the paper (1064 nm over the whole $5 \times 5$ array, scaled to 1 at 10 V) the collected charge agrees with the paper at 5–20 V and is too low from 30 V on: this device rises only to 1.45 at 50 V, well below Fig. 11 of the paper. The cause of the difference has not been found, and the gain above 30 V is not a prediction. At 50 V the paper has a largest field of about $3.5 \times 10^5\ \text{V/cm}$ at the bottom of the column, and this device a peak field of about $4.3 \times 10^5\ \text{V/cm}$, more than a fifth higher; the paper does not give the doping profile and diffusion depth of its simulation, and the cause of the difference has not been found.

`tests/components/test_3d_lgad_mesh.py` checks the mesh, contacts, doping, fixed charge, and edge couplings and solves no bias; the results above were computed separately on a cluster.

| Quantity | Value | Source |
| --- | --- | --- |
| Pixel, epitaxy thickness, epitaxy doping | $35 \times 35\ \mu\text{m}$ (layout A21-21), $30\ \mu\text{m}$, p-type $2 \times 10^{13}\ \text{cm}^{-3}$ | `arXiv:2412.13016`, Table I and Sec. III |
| Trench width, column diameter, column depth, trench depth | $0.5\ \mu\text{m}$, $0.5\ \mu\text{m}$, $25\ \mu\text{m}$, $35\ \mu\text{m}$ | `arXiv:2412.13016`, Table I and Sec. III |
| Doping of the p-type substrate | $2 \times 10^{19}\ \text{cm}^{-3}$ | `arXiv:2412.13016`, Sec. III |
| Donors of the column | a round column, $2 \times 10^{20}\ \text{cm}^{-3}$ | the TCAD simulation by Zhong Dai, `57V.tdr` (see below the table) |
| Diffused shell along the column | $0.5\ \mu\text{m}$ thick, $5 \times 10^{17}\ \text{cm}^{-3}$ of donors | same |
| Softened column tip | only $1 \times 10^{17}\ \text{cm}^{-3}$ of donors inside a sphere of radius $0.75\ \mu\text{m}$ (the column radius plus the shell thickness) centred half a column diameter above the end of the column. The sphere closes the shell $0.5\ \mu\text{m}$ below the end of the column and reaches up the column to $0.96\ \mu\text{m}$ above its end | a special contribution of Zhong Dai, from the TCAD simulation `tipsoft_V61_coupled_noav_des.tdr`; neither paper mentions it (see below the table) |
| Acceptors of the trench | $2 \times 10^{19}\ \text{cm}^{-3}$ | the TCAD simulation by Zhong Dai, `57V.tdr` |
| Bandgap narrowing of the heavy doping | `"bandgap_narrowing": "Slotboom"` | Slotboom and de Graaff, *Solid-State Electron.* 19 (1976) 857 |
| Thickness of the substrate ($695\ \mu\text{m}$ in the paper) | meshed for the $5\ \mu\text{m}$ down to the bottom of the trench, the back contact at the potential of the trench | simplification |
| Trench, polysilicon | the pixel holds half the width of the trench; polysilicon is taken as silicon | simplification |
| Front face | no oxide or interface charge | simplification |

The doping of the electrodes is that of the TCAD simulations of this sensor by Zhong Dai, read with HDF5 from the datasets `DonorConcentration` and `AcceptorConcentration` of the regions. The column, the shell along it and the trench come from `output/field/3d_lgad_pixel/57V.tdr` (2026-04-23, sha256 `b479f88c…ad6be7`), the tip from `output/tipsoft_V61_coupled_noav_des.tdr` (2026-04-19, sha256 `7c779ca4…b23494`). Both files have the same geometry; neither is under version control.

**The softened column tip is a special contribution of Zhong Dai.** The pn junction below the column is a sphere, and the donors inside it are a fifth of those in the shell along the column, which relieves the field at the end of the column. Neither `arXiv:2412.13016` nor `arXiv:2510.10031` mentions this treatment or gives a shape of the tip. v1 of the former gave a related hint: it reports a measured breakdown at about $60\ \text{V}$ against about $46\ \text{V}$ in its simulation and attributes the difference to the sharpness of the simulated and the fabricated junction at the bottom of the cathode; v2 dropped the sentence. $1 \times 10^{17}\ \text{cm}^{-3}$ is the value of Zhong Dai's simulation, not a measurement; the later `57V.tdr` has $3 \times 10^{17}\ \text{cm}^{-3}$ inside the same sphere, and no record gives the reason for either value. The value matters a great deal: with $3 \times 10^{17}\ \text{cm}^{-3}$ the breakdown voltage drops to about 50 V, below the 55 V of the waveforms measured in the paper, so $1 \times 10^{17}\ \text{cm}^{-3}$ is used here. For the same reason a computed breakdown voltage close to the one measured in v1 does not validate the model. In both TDR files the column of $2 \times 10^{20}\ \text{cm}^{-3}$ also ends in a hemisphere; here it ends flat.

**This doping is an effective model, not the profile of the fabricated sensor, and the computed breakdown voltage is no prediction for it.** In these TDR files the donors of the column, the shell, and the tip sphere are one constant each, whereas phosphorus that diffuses out of the polysilicon column should fall continuously from its surface. With such a graded profile the device breaks down earlier, not later: with donors that fall as a Gaussian or a complementary error function from $2 \times 10^{20}$ at the surface of the column to $2 \times 10^{13}\ \text{cm}^{-3}$ at the outer face of the shell, and no sphere at the tip, the breakdown voltage is below 50 V for a shell 0.5 µm thick, and about 10 V lower still for the Gaussian profile in a shell half as thick. The reason is that the lightly doped sphere of this device is depleted below the column and takes part of the voltage, while a graded profile is heavy near the column and concentrates the field.

A published process simulation supports a graded profile, but the measured breakdown voltage does not, so the present doping stays for now. The Jožef Stefan Institute and the Institute of Microelectronics of the Chinese Academy of Sciences have simulated such a device together: in the process simulation the diffused layer after annealing runs continuously round the shaft and the end of the column, without a separate lightly doped sphere, while the device simulation still uses an abrupt column and states that the doping profile of the columns is not yet implemented (talk by G. Kramberger, [4th DRD3 week, November 2025](https://indico.cern.ch/event/1581713/contributions/6759412), slide 15). Test structures of the same collaboration ($35 \times 35\ \mu\text{m}$, column 0.5 µm wide and 20 µm deep) break down at about 62 V (talk by M. Puklavec, [21st Trento Workshop, February 2026](https://indico.cern.ch/event/1586892/contributions/6846212), slides 2 and 4). With only the column depth changed to 20 µm this device breaks down about 3 V above the measurement and the Gaussian profile (shell 0.5 µm thick) about 11 V below it: the graded profile is closer to the process, yet further from the measurement. The cause has not been found, and no published anneal condition or diffusion depth is known. A profile from the process should replace this doping once there is one.

The column has the etched depth of the paper, $25\ \mu\text{m}$; the model of Zhong Dai has $23.25\ \mu\text{m}$. According to `arXiv:2412.13016` the etching of the column stops $5$–$10\ \mu\text{m}$ from the substrate (Sec. II) and the actual column is believed to be shallower than $25\ \mu\text{m}$ (Sec. IV); a shallower column breaks down later (at about 65 V for a depth of 20 µm). The papers give about $4 \times 10^{20}$ of phosphorus and $2.8 \times 10^{21}\ \text{cm}^{-3}$ of boron for the polysilicon (`arXiv:2510.10031`, Sec. II) and no depth of diffusion; the values of Zhong Dai are used here.
