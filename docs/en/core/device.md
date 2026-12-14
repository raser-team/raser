# Device Model (`core/device`)

`src/raser/core/device/` reads detector definitions from device JSON files in [detector components](../components/device.md) (or from device dicts stored in node records `node.json`), locates files using the path rules in [engineering infrastructure](../supports/README.md), and obtains semiconductor relative permittivities from [materials and physical models](model.md). This package validates the readout electrode layout and avalanche multiplication switch, computes device bounds, electrode-array parameters, and parallel-plate junction capacitance, and builds a `Detector` object in memory. The resulting `Detector` instance is passed to [device field solving](field.md), [energy deposition](deposit.md), [carrier drift and induced current](current.md), and [electronics readout](readout.md) (and through these stages supports [single-device signal benchmark](../bench/signal.md) and [beam telescope benchmark](../bench/telescope.md)).

## Physics

### Parallel-Plate Junction Capacitance

In a fully depleted planar, strip, or pixel semiconductor detector (or one with a specified depletion depth), the depleted region between a single readout electrode and the back electrode can be approximated as a parallel-plate capacitor whose junction capacitance is proportional to the area of a single readout electrode and inversely proportional to the depletion depth. In code, the single readout electrode area $A$ and parallel-plate junction capacitance $C$ are computed as:

$$A = \begin{cases} p_x p_y, & \text{strip or pixel} \\ l_x l_y, & \text{pad} \end{cases} \tag{1}$$

$$C = \frac{\varepsilon_0 \varepsilon_r \left(A \times 10^{-12}\right)}{d \times 10^{-6}} \times 10^{12} \tag{2}$$

where:

- $A$: area of a single readout electrode, $\mu\text{m}^2$;
- $p_x, p_y$: readout electrode pitch along $x$ and $y$, $\mu\text{m}$ (under `"strip"` layout, $p_y = l_y$);
- $l_x, l_y$: full device dimensions along $x$ and $y$, $\mu\text{m}$ (under `"pad"` layout, also assigned to $p_x, p_y$);
- $C$: junction capacitance of a single readout electrode, $\text{pF}$ (the fraction on the right first yields `capacitance_f` in $\text{F}$, then multiplies by $10^{12}\ \text{pF/F}$);
- $\varepsilon_0$: vacuum permittivity, defined in code as constant `EPSILON_0_F_PER_M` = $8.8541878128\times 10^{-12}\ \text{F/m}$;
- $\varepsilon_r$: dimensionless relative permittivity of the semiconductor material, where $10^{-12}$ is the $\text{m}^2/\mu\text{m}^2$ area conversion factor;
- $d$: depletion depth `depletion_depth`, $\mu\text{m}$ ($10^{-6}$ is the $\text{m}/\mu\text{m}$ length conversion factor).

Area Eq. (1) and capacitance Eq. (2) correspond respectively to `Detector._readout_area_um2` and the cached property `Detector.capacitance`. When the device JSON explicitly provides `capacitance_pF`, `Detector.capacitance` returns that value directly; when `det_model` (lowercased) contains `"3d"`, it returns `None`, and the junction capacitance of a 3D device is supplied either by `capacitance_pF` in the device file or by the field solve; otherwise it computes Eq. (2) with `depletion_depth` defaulting to device thickness `l_z` ($\mu\text{m}$). The relative permittivity $\varepsilon_r$ is supplied by `RELATIVE_PERMITTIVITY[material]` in [model.md](model.md) (looking up `RELATIVE_PERMITTIVITY` by material name: `11.9` for `"Si"`, `9.76` for `"SiC"`, `5.7` for `"Diamond"`); only these three materials are in the table, so a device of another material gives `capacitance_pF` in the device file when its junction capacitance is to be taken. Parallel-plate depletion-layer capacitance and relative permittivity of semiconductors are from Ref. [1], and the value of vacuum permittivity `EPSILON_0_F_PER_M` is from Ref. [2].

### Device Coordinates and Extents Along the Depth

Device coordinates $\mathbf r = (x, y, z)$ are in $\mu\text{m}$. The front face of a box device is at $z = 0$, the depth runs along $+z$, and $x$ and $y$ start at the two low edges of the device. A slot holds the rigid transform between the world and the device; `PlacedSlot.to_world` and `to_device` are inverses of each other, for a tilted slot as well (see [energy deposition](deposit.md)).

A device has four extents along its depth, each with its own use, and they may differ:

| Extent | Meaning | Current value |
| --- | --- | --- |
| Material | The volume the setup fills with material | $0 \le z \le l_z$, plus `metal_layers` |
| Deposit recording | The volume whose energy-loss steps are recorded | $0 \le z \le l_z$ |
| Carrier transport | The volume carriers may drift in | $0 \le z \le l_z$ |
| Field mesh | What the field nodes cover | Set by the mesh, may exceed $l_z$ |

Giving the layers (active layer, buffer, substrate) separately in the device definition, and taking the first three extents from them separately, is the planned design and is not implemented yet.

### Placement of a Field Section

A field node is solved on a section: the node coordinates $\mathbf u$ are in cm, each column along the device axis listed in `axes` of `node.json`. A placement (`Placement`) turns a point of the device into node coordinates, and the field at the node back into the device frame:

$$\mathbf u = \mathbf u_0 + 10^{-4}\, B^{\mathsf T} (\mathbf r - \mathbf r_0) \tag{3}$$

$$\mathbf E_{\text{device}} = B\, \mathbf E_{\text{section}} \tag{4}$$

where $\mathbf r_0$ is the reference point of the section as placed in the device ($\mu\text{m}$), $\mathbf u_0$ the node coordinate there (cm), and each column of $B$ the unit direction in the device frame of one node axis, along or against a device axis. A column against its axis is a mirror image: the field component normal to the mirror changes sign and the tangential ones stay. The potential and the weighting potential are scalars and are whatever Eq. (3) looks up. The field component along a direction the section does not have is $0$, and a straight two-dimensional section applies over the interval where the device is nearly invariant along that direction.

For a section that repeats along a lateral axis, $\mathbf r_0$ is the low edge $e_0 + k p$ of the cell the point is in ($e_0$ the low edge of the first read-out electrode, $p$ the pitch, $k = \lfloor (r - e_0)/p \rfloor$) and $\mathbf u_0$ the low edge of the middle cell of the mesh. Two points a whole number of pitches apart therefore look up the same node coordinate.

The other way, `to_device_um` turns a section coordinate along an axis back into the device coordinate (unchanged along an axis the section does not have); the current stage uses it to find where in the device the repeated electrode of the field sits (see [induced current](current.md)).

A placement may give the range of the device it is valid in (including both ends. For inputs in micrometres, coverage is checked before conversion to centimetres. One float spacing beyond an endpoint is accepted and two spacings are outside); a point outside raises `OutsideSection`, naming the device coordinate, the axis and the range. Reading the weighting potential of a given electrode moves the look-up onto the electrode the field holds; the range is still judged at the point of the device itself, and that point is the one the error names. A `reference_um` without three components, an `origin_cm` or a vector to be turned whose number of components differs from the number of node columns, and a period that is not a finite positive length raise `ValueError`.

The node axes follow from the device definition through `mesh_axes`. The field reader builds the placement when it loads the potential (see [device field](field.md#interpolation-and-queries)): $\mathbf r_0$ and $\mathbf u_0$ are zero, $B$ runs along the axes of `axes`, and an axis along which the device is wider than the mesh repeats. Giving an origin and a mirror in the device definition, and recording the placement used in the field node, is the planned design and is not implemented yet.

### Physical Electrodes and Outputs

A physical electrode (`Electrode`) is one read-out electrode in the layout of a device: it has a name of its own, the name of the output that reads it (an electrode that is not read out has none), and two kinds of range along $x$ and $y$ (device frame, $\mu\text{m}$):

| Field | Meaning | When there is none |
| --- | --- | --- |
| `cell_x`, `cell_y` | The cell: the one pitch of the array that belongs to this electrode. It says which electrode a deposit is under and orders the channels, and is wider than the electrode itself | The pads and strips on a resistive layer have no cell; both are empty |
| `extent_x`, `extent_y` | How far the electrode itself reaches according to the device file; `extent_of` says what that is | An axis the device file does not give is empty; with neither axis `extent_of` is empty too |

Values of `extent_of`: `"contact window"` is the contact the field is solved with, which is not the outline of the metal (the device file does not hold that outline); `"pad"` and `"strip"` are the pads and strips a resistive layer lists.

`physical_electrodes` gives the table from the device definition. It covers devices read out on an array of cells or on a resistive layer only: not a HEMT (`AlGaN_GaN_HEMT_TRANSPORT_V1`, three terminals on one cell, raises `ValueError`) and not a direct energy-deposit device (`pCT_calorimeter`, which has no `read_out_contact`, raises `AttributeError`). The array of cells of a device has $N_x \times N_y$ cells centred on it, the low edge of the first one along an axis at $e_0 = (l - N p)/2$.

- Without a `resistive_layer` there is one electrode in each cell, cell $(i, j)$ numbered $i N_y + j$. The names come from `electrode_names`: the `name` of each entry when `read_out_contact` lists every electrode, and `<name>1` to `<name><N>` when it lists one. The table is in the order of these names; a listed electrode with a contact window has the cell the middle of its own contact is in, in whatever order it is listed; a middle outside the array, or two electrodes in one cell (say one by its contact window and one without a window by its place in the list), raises `ValueError`, naming the contacts and where each cell comes from. The output is named like the electrode, and is its channel in the currents file. The contact window is the `yl`, `yh` of the contact of that name in `mesh.2D_mesh` (across the section is $x$ of the device; a `yl` above its `yh` raises `ValueError`, naming the contact): when one listed electrode stands for a whole row, the mesh has to be exactly one pitch across from $0$, and the window is counted from the low edge of each cell. It is the mesh the device is solved on that counts: the range is empty when that is not such a built-in two-dimensional section (one-dimensional, Gmsh, `mesh.plugin`, even with a `2D_mesh` written beside it in the device file) or gives the contact no `yl`, `yh`. A two-dimensional section says nothing along $y$, which is empty.
- With a `resistive_layer` the array of cells is the RC nodes of the layer, and the electrodes are the pads (`pads`) or strips (`strips`) the layer lists, each over whole RC nodes; a strip covers the array along $y$. The output is named like the pad or strip, an output of the device circuit. The channels of the currents file are the RC nodes, still named by `electrode_names`. The grounded ring of a resistive layer is not in the table.

Two examples:

| Device, electrode | Cell $x$ / $y$ | Electrode $x$ / $y$ | `extent_of` |
| --- | --- | --- | --- |
| `top641` of `ITk-Si-strip` (1282 strips) | 48320–48395.5 / 0–48000 | 48349.75–48365.75 / unknown | `"contact window"` |
| `pad1` of `LBNL-SiC-AC-LGAD` (4 pads, 400 current channels) | none | 200–300 / 200–300 | `"pad"` |

Declaring physical electrodes without read-out in the device definition, mapping the contacts of a section to physical electrodes, and recording the d.c. boundary and the port condition on the time scale of the signal separately, is the planned design and is not implemented yet.

## Algorithms

### Built-in Constants

The table below lists all module-level constants, layout constraint tables, and hardcoded unit conversion factors in `build_device.py`. `EPSILON_0_F_PER_M`, `LAYOUT_KEYS`, and the unit conversion factors have no corresponding keys in device or component files; derived electrode counts and default pitches under each layout are determined by `electrodes`, `read_ele_num`, `x_ele_num`, `y_ele_num`, `p_x`, `p_y`, `l_x`, and `l_y` in the device file:

| Constant or Built-in Setting | `"pad"` Profile / Common Value | `"strip"` Profile | `"pixel"` Profile | Unit | Location and Meaning |
| --- | --- | --- | --- | --- | --- |
| `EPSILON_0_F_PER_M` | `8.8541878128e-12` | `8.8541878128e-12` | `8.8541878128e-12` | $\text{F/m}$ | Module constant, vacuum permittivity $\varepsilon_0$ used in parallel-plate capacitance calculation (no key in device file) |
| `LAYOUT_KEYS` | `()` | `('read_ele_num', 'p_x')` | `('x_ele_num', 'y_ele_num', 'p_x', 'p_y')` | None | Module constant, tuple of exclusive keys that must appear—and only those may appear—in the device JSON for each `electrodes` layout (no key in device file) |
| Derived `x_ele_num`, `y_ele_num`, `read_ele_num` | `1, 1, 1` | `read_ele_num, 1, read_ele_num` | `x_ele_num, y_ele_num, x_ele_num * y_ele_num` | count | Hardcoded electrode-count derivation by layout in `Detector.__init__` |
| Derived `p_x`, `p_y` | `l_x, l_y` | `p_x, l_y` | `p_x, p_y` | $\mu\text{m}$ | Hardcoded electrode-pitch derivation by layout in `Detector.__init__` |
| Area, thickness, capacitance conversion factors | `1e-12`, `1e-6`, `1e12` | `1e-12`, `1e-6`, `1e12` | `1e-12`, `1e-6`, `1e12` | $\text{m}^2/\mu\text{m}^2$, $\text{m}/\mu\text{m}$, $\text{pF/F}$ | Hardcoded unit conversion factors in `Detector.capacitance` (no key in device file) |

### Device File Lookup and Reading

`device_file(device_name)` and `device_json(device_name)` locate and read a device JSON file in the following order:

1. **Path or name**: call `is_path_input(device_name)` on the argument as written; the criterion is written in one place only, [engineering infrastructure (`supports`)](../supports/README.md). A path goes to steps 2 and 3, a name to steps 4 and 5. Several parts not beginning with `./` or `../` (such as `sub/x`) are a name; to give a device by a relative path, write `./sub/x`. A folder of that name in the current folder does not make a bare name a path: it is only the `./<name>/` that `project_of` looks at last in step 4.
2. **Path to a folder**: compute `candidate = Path(device_name).expanduser()`; when `candidate.is_dir()` is true, return `candidate / "device.json"`.
3. **Path to a file**: otherwise return `candidate` as it is, `./<file without suffix>` included; when that path is not there, no device of the same name is looked for in the components. A relative path in steps 2 and 3 is taken in the current folder; when an application's `config.json` gives its `device` as a path, `_point` first puts it under the experiment folder through `config_path` before handing it to `device_json`, so it is relative to the experiment folder.
4. **Project branch**: when `RASER_PROJECT_PATH` is set, look in that chosen project first: return its `device.json` when its `det_name` is the name, else `<project>/components/device/<name>.json` when it is there, before the `device.json` of a project of that name elsewhere. Failing both, call `project_of(device_name)` from [../supports/README.md](../supports/README.md), which finds the project in `work/<name>/`, `examples/<name>/` and `./<name>/` in that order; when the project has its own `device.json`, return it; otherwise, when the `config.json` of an experiment in the project names another `device` (a project copied from an example under a new name), return the file of that device from the components.
5. **Component directory lookup branch**: call `component_file_path("device", str(device_name))` to search in order for `<device_name>.json` under the project component directory `<project_root>/components/device/` (where `<project_root>` is environment variable `RASER_PROJECT_PATH`, defaulting to the current directory; see [engineering infrastructure](../supports/README.md)), the benchmark's or application's own `components/device/` (put in front of `RASER_COMPONENT_PATH` by `project_root_context`), the directories the user gives in `RASER_COMPONENT_PATH`, and the built-in `src/raser/components/device/`. If none of the candidate directories contains the file, `component_file_path` raises `FileNotFoundError` (message `Cannot find RASER component device/<device_name>.json (looked up as a name; to give a path, begin it with ./):` followed by the search path list).
6. **Load and validate JSON dict**: `device_json(device_name)` opens the path returned by `device_file(device_name)`, parses it with `json.load`, and calls `validate_device_keys(data, path)` to validate the top level and every fixed-structure nested section: `bias`, `doping` (ordinary devices accept only `Donors`/`Acceptors`/`Donors_ir`/`Acceptors_ir`; only `hemt_physics.transport_model == "drift_diffusion_v1"` allows `by_region`, region names `AlGaN_barrier`/`GaN_buffer`, and those four keys per region), `irradiation`, `field` and `field.solver` (validated recursively against the default `SOLVER` tree), `mesh` and the keys and entries of `1D_mesh`/`2D_mesh`/`gmsh_mesh`/`tcad_mesh`, `parameter`, `field_interpolation_bins`, `read_out_contact` entries, `resistive_layer` and `coupling`, `hemt_physics` and `transport_v1`, `metal_layers` and `front`/`back` entries, and `trapping_model` (validated recursively against `TRAPPING_MODEL_TREE`). The device loader removes `comment` at every depth, so comments leave results and node reuse unchanged. Object members whose values are empty objects are omitted. Empty objects in lists retain their original indices for subsequent validation. Any unknown key raises `ValueError` at load time (`device_json` and `Detector`), naming the file, section path, and unknown key(s) (`<path>: unknown key(s) <keys>` or `<path>: <section>: unknown key(s) <keys>`); required-key and geometry checks on `metal_layers` run in `Detector` construction and value/switch checks on `trapping_model` run in the current stage (`Trapping.from_device`), whose unknown-key errors also include the device or file identifier when called directly. If a path returned by step 2 or step 3 does not exist on disk, opening raises `FileNotFoundError`; if it points to a directory rather than a file, opening raises `IsADirectoryError`.

For multi-row strips, `layout` describes the central section (`sections.central`), rows (`rows`), inter-row regions (`inter_row_regions`) and pad dimensions. The loader checks nested keys and preserves the outer pad source note `layout.outer_pad_provenance` and the mesh option `mesh.2D_mesh.symmetric_triangles`.

### `Detector` Construction, Derived Attributes, and Layout Validation

`Detector(device_name, device_dict=None)` initializes instance attributes in the following strict order:

1. **Resolve path and copy dictionary**: call `path = device_file(device_name)` (raising `FileNotFoundError` here if lookup by name fails). If `device_dict is None`, read and validate the dict from disk with `device_json(device_name)`; otherwise call `validate_device_keys(device_dict, path)` on the supplied dict. Store the loader's independent dictionary as `self.device_dict` and `path.resolve()` as `self.definition_path`.
2. **Map top-level keys to attributes**: execute `self.__dict__.update(self.device_dict)` to write every top-level JSON key-value pair directly into the instance attribute dict.
3. **Validate the direct-deposit flag and extract bias and irradiation keys**:
   - Omitting `direct_edep` sets `Detector.direct_edep` to `False`. When present, this key accepts only the JSON boolean `true`. Other values raise `ValueError`.
   - Direct-deposit devices may omit `bias` and have `self.voltage = None`. For ordinary devices, compute `self.voltage = float(self.device_dict['bias']['voltage'])` ($\text{V}$). Raises `KeyError` if `'bias'` or `'voltage'` is missing, or `TypeError`/`ValueError` if the value cannot be converted to `float`.
   - Check `"irradiation" in self.device_dict`: if true, set `self.irradiation_model = self.device_dict['irradiation']['irradiation_model']` and `self.irradiation_flux = self.device_dict['irradiation']['irradiation_flux']` ($\text{cm}^{-2}$; raises `KeyError` if `'irradiation_model'` or `'irradiation_flux'` is missing from `'irradiation'`); if false, set `self.irradiation_model = None` and `self.irradiation_flux = 0`.
4. **Compute name, solve dimension, and 3D bounds**:
   - Set `self.det_name = self.device_dict.get('det_name', path.stem)`, and also set `self.device = self.det_name`.
   - Direct-deposit devices may omit `field_dimension` and `default_dimension` and have `self.dimension = None`. An ordinary device takes `field_dimension` when it is present and `default_dimension` otherwise; then `default_dimension` is required and raises `KeyError` if absent.
   - Build bounds dict `self.bound = {'x': (0, self.l_x), 'y': (0, self.l_y), 'z': (0, self.l_z)}` ($\mu\text{m}$). If any of `l_x`, `l_y`, `l_z` is missing from the JSON top level, accessing the attribute raises `AttributeError`.
5. **Validate readout electrode layout and exclusive keys**:
   - Read `self.electrodes = self.device_dict.get('electrodes', 'pad')`. Direct-deposit devices accept only `"pad"` and raise `ValueError` for other layouts. If `self.electrodes not in ('pad', 'strip', 'pixel')`, raise `ValueError` (`` `electrodes` must be pad, strip or pixel, not <electrodes> ``).
   - Take `own = LAYOUT_KEYS[self.electrodes]` and build the list of missing required keys `missing = [key for key in own if key not in self.device_dict]` and the list of mixed-in keys belonging to other layouts `foreign = [key for key in ('read_ele_num', 'x_ele_num', 'y_ele_num', 'p_x', 'p_y') if key in self.device_dict and key not in own]`.
   - If either `missing` or `foreign` is non-empty, raise `ValueError` (``<path>: `electrodes` is <electrodes>, which takes the keys <list(own)>; missing <missing>, keys of another layout <foreign>``).
6. **Derive readout electrode counts**:
   - If `self.is_strip` (`self.electrodes == 'strip'`) is true, set `self.x_ele_num = self.read_ele_num` and `self.y_ele_num = 1`.
   - Else if `self.is_pixel` (`self.electrodes == 'pixel'`) is true, set `self.read_ele_num = self.x_ele_num * self.y_ele_num`.
   - Else (`self.electrodes == 'pad'`), set `self.x_ele_num = 1`, `self.y_ele_num = 1`, and `self.read_ele_num = 1`.
7. **Validate and compute the avalanche multiplication switch**:
   - Read the raw value `raw_mobility_model = self.device_dict.get('mobility_model')`. When `device_dict.get('material')` is in `RELATIVE_PERMITTIVITY` (`"Si"`, `"SiC"`, `"Diamond"`), build `Material(self.material, mobility_model=raw_mobility_model)` and take its `mobility_model` as `self.mobility_model`, validating and normalizing to a concrete model name at construction (absent or `None` normalizes to the material's default, an unknown name or one of another material raises `ValueError`); other materials keep the JSON value. Then read `self.has_avalanche = bool(self.device_dict.get('enable_gain', False))`.
   - If `self.has_avalanche` is true, set `self.avalanche_model = Material(self.material, avalanche_model=self.device_dict.get('avalanche_model')).avalanche_model` (the material's default when absent; `Material` raises `ValueError` for an unknown name); raise `ValueError` (``gain is enabled but <material> has no avalanche model``) when it is `None` (`"Diamond"`).
   - If `self.has_avalanche` is false, set `self.avalanche_model = self.device_dict.get('avalanche_model')`, unused.
8. **Derive single-electrode pitch**:
   - If `self.electrodes == 'pad'`, set `self.p_x = self.device_dict['l_x']` and `self.p_y = self.device_dict['l_y']` ($\mu\text{m}$).
   - If `self.is_strip` is true, set `self.p_x = self.device_dict['p_x']` and `self.p_y = self.device_dict['l_y']` ($\mu\text{m}$).
   - If `self.is_pixel` is true, set `self.p_x = self.device_dict['p_x']` and `self.p_y = self.device_dict['p_y']` ($\mu\text{m}$).

### Capacitance Calculation and Helper Queries

A `Detector` instance provides the following on-demand properties and methods at runtime:

1. **Junction capacitance (`Detector.capacitance`, `@cached_property`)**: evaluated in the following order on first access and cached in the instance dict:
   - If `"capacitance_pF" in self.device_dict`, return `float(self.device_dict["capacitance_pF"])` ($\text{pF}$).
   - If `"3d" in self.det_model.lower()`, return `None` (if `det_model` is omitted in JSON, accessing `self.det_model` raises `AttributeError`).
   - Compute `depletion_depth = float(self.device_dict.get("depletion_depth", self.l_z))` ($\mu\text{m}$); if `depletion_depth <= 0`, raise `ValueError` (`depletion_depth must be positive`).
   - Look up the material relative permittivity in `RELATIVE_PERMITTIVITY`; if there is no value, raise `ValueError` asking for `capacitance_pF` for that device. Compute the readout area with `self._readout_area_um2()` from Eq. (1), then return the junction capacitance from Eq. (2).
2. **Auxiliary file resolution (`Detector.file(name)`)**:
   - Compute `path = Path(name).expanduser()`; if `not path.is_absolute()`, join it relative to the directory containing the device JSON: `path = Path(self.definition_path).parent / path`.
   - Call `path = path.resolve()`. If `not path.is_file()`, raise `FileNotFoundError` (`Cannot find <path>, named by <definition_path>`); otherwise return the resolved `Path` object. When the missing file is a `.msh` file and a `.py` script of the same name sits beside it (such as `3d_column_series.py` beside `3d_column_series.msh`), the message ends with ``; it is made by <script>: run `python <script>` first`` (the script path quoted for the shell), telling the user to run that script to make the mesh; the code does not run it. Such mesh-generation scripts (e.g., `3d_column_series.py`) are run manually by the user; the `raser` command-line workflow does not call or run them. Without such a script the message is unchanged.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring file.
- `build_device.py`: implements device JSON path resolution `device_file`, JSON loader `device_json`, and the detector data structure `Detector` (including construction validation, electrode-layout properties `is_strip` and `is_pixel`, single-electrode area calculation `_readout_area_um2`, cached junction capacitance property `capacitance`, material region values `material_values` (only on a device with `hemt_physics`, see [`apps/hemt`](../apps/hemt.md#the-hemt-branch-of-the-field-solve)), and external file resolution method `file`).
- `geometry.py`: the placement `Placement` from device coordinates to field node coordinates (periodic repetition `Repeat`, out-of-range error `OutsideSection`), the node axis order `mesh_axes`, the physical electrode table `physical_electrodes` (data structure `Electrode`), the channel names `electrode_names`, the first edge of an array `first_edge` and the numbers of the cell a point is in `electrode_under`.
- `draw.py`: the entry of `raser device --draw` and its two figures. `doping_at` evaluates the DEVSIM doping expressions of the device file on numpy arrays; it reads numbers, the four operations and powers, comparisons, `&&`, `||`, `!` and the functions `step`, `ifelse`, `exp`, `log`, `sqrt`, `abs`, `erf`, `erfc`, `min`, `max`, `pow`, and stops with an error naming any other name; `strip_bands_um` gives the lateral extent of the read-out electrodes, `doping_profile` and `doping_section` the profile along the depth and the section of one period, and `geometry` and `doping` draw.

### Core Data Structures

`Detector` (`build_device.py`) is the in-memory object read directly by users and downstream stages. Beyond exposing all top-level keys of `device_dict` as attributes of the same name, `Detector` always provides the following derived fields and methods:

| Field or Method | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `device_dict` | `dict` | None | Deep copy of the device JSON dict |
| `definition_path` | `Path` | None | Absolute path of the device JSON returned by `device_file(device_name)` after `resolve()` |
| `det_name`, `device` | `str` | None | Detector name (both equal; defaults to `stem` of the path returned by `device_file(device_name)`, i.e. filename stem before `resolve()`) |
| `direct_edep` | `bool` | None | Whether the device records energy deposits directly |
| `dimension` | `int \| None` | None | Field solving dimension for ordinary devices (`field_dimension` if present, otherwise `default_dimension`). `None` for direct-deposit devices |
| `voltage` | `float \| None` | $\text{V}$ | Bias voltage `float(device_dict["bias"]["voltage"])` for ordinary devices. `None` for direct-deposit devices |
| `irradiation_model` | `str \| None` | None | Irradiation defect model name (`None` if no `irradiation` block) |
| `irradiation_flux` | `float \| int` | $\text{cm}^{-2}$ | Irradiation fluence (`0` if no `irradiation` block) |
| `bound` | `dict[str, tuple]` | $\mu\text{m}$ | 3D coordinate bounds `{'x': (0, l_x), 'y': (0, l_y), 'z': (0, l_z)}` |
| `electrodes` | `str` | None | Readout electrode layout (`"pad"`, `"strip"`, or `"pixel"`) |
| `is_strip`, `is_pixel` | `bool` | None | Whether `electrodes` is `"strip"` or `"pixel"` |
| `x_ele_num`, `y_ele_num`, `read_ele_num` | `int` | count | Readout electrode counts along $x$, $y$, and total |
| `p_x`, `p_y` | `float \| int` | $\mu\text{m}$ | Pitch or dimension of a single readout electrode along $x$ and $y$ |
| `mobility_model` | `str \| None` | None | Mobility model name; `"Si"`, `"SiC"` and `"Diamond"` are normalized to a concrete name at construction, other materials keep the JSON value (`None` for the material's default) |
| `avalanche_model` | `str \| None` | None | Impact ionization multiplication model name; the material's default already put in when `has_avalanche` is true |
| `has_avalanche` | `bool` | None | `bool(enable_gain)` |
| `capacitance` | `float \| None` | $\text{pF}$ | Single-electrode junction capacitance (explicit value, parallel-plate estimate, or `None` for 3D models) |
| `material_values` | `dict` | each value in its own unit | Only on a device with `hemt_physics`, see [`apps/hemt`](../apps/hemt.md#the-hemt-branch-of-the-field-solve) |
| `file(name)` | `Path` | None | Resolves the absolute path of an auxiliary file referenced by the device JSON and verifies it exists |

## Interface

Users can configure the device JSON keys listed in the tables below; vacuum permittivity `EPSILON_0_F_PER_M`, layout key constraints `LAYOUT_KEYS`, and unit conversion factors are hardcoded. `core/device` has no standalone command-line stage entry point and is invoked at the start of each simulation stage; `raser device --draw <device>` only plots the device itself (see Plot outputs below); see [../stages/field.md](../stages/field.md), [../stages/deposit.md](../stages/deposit.md), [../stages/current.md](../stages/current.md), and [../stages/readout.md](../stages/readout.md) for command-line usage.

### Keys Read from the Device File

#### Geometry, Material, and Electrodes

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `det_name` | JSON filename stem (`path.stem`) | None | Detector name, assigned to `det_name` and `device` on construction |
| `det_model` | None (required when accessing `capacitance` without `capacitance_pF`; required downstream) | None | Detector model identifier, one of `"planar"`, `"lgad"`, `"ilgad_planar"`, `"strip"`, `"lgadstrip"`, `"pixel"`, `"lgad_pixel"`, `"lgadpixel"`, `"3D_column_series"`; when lowercased string contains `"3d"`, parallel-plate capacitance returns `None` |
| `material` | None (required for parallel-plate `capacitance` branch and downstream) | None | Semiconductor material: `"Si"`, `"SiC"`, `"Diamond"`, or `"GaN"`; the parallel-plate branch looks it up in `RELATIVE_PERMITTIVITY` in [model.md](model.md), where relative permittivity is defined only for `"Si"`, `"SiC"`, and `"Diamond"`; for `"GaN"` see [`apps/hemt`](../apps/hemt.md#components) |
| `l_x`, `l_y`, `l_z` | None (required) | $\mu\text{m}$ | Full detector dimensions along $x$, $y$, and $z$ ($z$ is thickness), used to construct `bound`, default electrode sizes, and default depletion depth |
| `window_um` | None (optional) | $\mu\text{m}$ | Side of the implant window on the pixel face |
| `implant_depth_um` | None (optional) | $\mu\text{m}$ | Depth of the n++ implant |
| `back_layer_depth_um` | None (optional) | $\mu\text{m}$ | Thickness of the p+ back layer |
| `p_stop_width_um` | None (optional) | $\mu\text{m}$ | Width of the p-stop between neighbouring windows |
| `gain_layer_depths_um` | None (optional) | $\mu\text{m}$ | Peak depths of the gain layers, a list |
| `gain_layer_sigma_um` | None (optional) | $\mu\text{m}$ | Standard deviation of the Gaussian gain-layer doping |
| `direct_edep` | Ordinary device if omitted | None | Set to `true` to record energy deposits directly. Electrode layout must be `"pad"` |
| `metal_layers` | None (optional) | $\mu\text{m}$ | `Detector` validates the layers and computes their local centers. `device_dict` retains the loaded entries with comments removed. See [detector components](../components/device.md). |
| `electrodes` | `"pad"` | None | Readout electrode layout: `"pad"`, `"strip"`, or `"pixel"` |
| `read_ele_num` | `1` for `"pad"`; `x_ele_num * y_ele_num` for `"pixel"` | count | Total number of readout electrodes; required for `"strip"` layout (forbidden in JSON for `"pad"` and `"pixel"` layouts) |
| `x_ele_num`, `y_ele_num` | `1, 1` for `"pad"`; `read_ele_num, 1` for `"strip"` | count | Number of readout electrodes along $x$ and $y$; required for `"pixel"` layout (forbidden in JSON for `"pad"` and `"strip"` layouts) |
| `p_x` | `l_x` for `"pad"` | $\mu\text{m}$ | Readout electrode pitch along $x$; required for `"strip"` or `"pixel"` layout (forbidden in JSON for `"pad"` layout) |
| `p_y` | `l_y` for `"pad"`, `"strip"` | $\mu\text{m}$ | Readout electrode pitch along $y$; required for `"pixel"` layout (forbidden in JSON for `"pad"` and `"strip"` layouts) |
| `read_out_contact` | None (required downstream) | None | List of readout contact electrodes, each with `"name"` and optional neighbor span `"x_span"`, `"y_span"` (mapped verbatim as an attribute) |
| `comment` | None (optional) | None | Descriptive text for the device (removed at load time) |

When supplied for `SCIPP-DJ-LGAD-3x3-pixel`, these six optional geometry parameters become attributes of `Detector` with the same names. Changing them does not modify an existing external mesh.

#### Bias, Doping, Irradiation, and Multiplication

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `bias` | None (required for ordinary devices, with required subkey `"voltage"`) | `"voltage"` in $\text{V}$ | Bias object containing biased electrode name `"electrode"` and bias voltage `"voltage"`; `float(bias["voltage"])` is extracted as attribute `voltage` on construction |
| `temperature` | None (required downstream) | $\text{K}$ | Detector operating temperature (mapped verbatim as an attribute) |
| `doping` | None (required for field solving or diffusion-only collection) | $\text{cm}^{-3}$ | Doping object containing `"Acceptors"` and `"Donors"` expressions along depth (in $\text{cm}$) and optional irradiation doping terms `"Acceptors_ir"`, `"Donors_ir"` (mapped verbatim as an attribute) |
| `G_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | Positive values give uniform bulk carrier generation with the sign of TCAD `ConstantCarrierGeneration`. Internally, `U_const = -G_const`. A number or a DEVSIM node expression string applies to all semiconductor regions. A dictionary sets rates by material, e.g. `{"GaN": 1e12, "AlGaN": 0}`. An omitted key or material gives `0`. Use `Si`, `SiC`, `Diamond`, `GaN` or `AlGaN` as material keys. Loading rejects the old key `U_const`. Negate the value or the entire expression when migrating. The loader ignores `comment` in the material map. Each material rate must be a finite number or a nonempty node expression. An empty object as a rate raises `ValueError`. |
| `irradiation` | When absent, `irradiation_model = None`, `irradiation_flux = 0` | `"irradiation_flux"` in $\text{cm}^{-2}$ (`neq/cm^2`) | Irradiation object; when present, must contain both `"irradiation_model"` (`"Perugia"` and `"Schwandt"` for `Silicon` regions only) and `"irradiation_flux"`, extracted as `irradiation_model` and `irradiation_flux`. `"CommonDefect"` selects a table by semiconductor region material. Only `SiliconCarbide` currently has a built-in table. All other semiconductors have undefined tables, which raise `ValueError` before the solver writes any defect parameters. |
| `bandgap_narrowing` | `null` (`"Slotboom"` automatically when `"Schwandt"` is used and the key is omitted) | None | Silicon bandgap-narrowing model name: `null` or `"Slotboom"` (supported only for `"Si"` with $T \ge 250\ \text{K}$); validated on `Detector` construction in order (allowed value, `"Schwandt"` conflict including explicit `null`, `"Si"` material, $T \ge 250\ \text{K}$), raising `ValueError` on violation |
| `mobility_model` | The material's default | None | Mobility model name, see [model.md](model.md); `"Si"`, `"SiC"` and `"Diamond"` are validated and normalized to a concrete name when the `Detector` is built, an unknown name raising `ValueError` |
| `avalanche_model` | The material's default | None | Impact ionization multiplication model name, one of the names in `AVALANCHE_MODELS` of the material (see [model.md](model.md)) |
| `enable_gain` | `False` | None | Whether carrier multiplication is enabled, as a boolean `has_avalanche` |

#### Device Circuit

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `capacitance_pF` | None (optional) | $\text{pF}$ | Junction capacitance of a single readout electrode; when given, `Detector.capacitance` returns `float(capacitance_pF)` directly; otherwise readout uses the capacitance solved by the field at the operating bias, or falls back to the parallel-plate estimate of `Detector.capacitance` if the field provides none |
| `depletion_depth` | `l_z` | $\mu\text{m}$ | Depletion depth used by `Detector.capacitance` when estimating junction capacitance via the parallel-plate formula (must be $> 0$) |
| `bias_resistance_ohm` | None (downstream default `None`) | $\Omega$ | Bias resistance of a single readout electrode (mapped verbatim as an attribute when given, read by [field.md](field.md)); when not `null`, it cannot be written together with `resistive_layer` |
| `coupling_capacitance_pF` | None (downstream default `None`) | $\text{pF}$ | AC coupling capacitance of a single readout electrode; requires `bias_resistance_ohm` when given (mapped verbatim as an attribute); when not `null`, it cannot be written together with `resistive_layer` |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | None (downstream default `None`) | $\Omega$, $\text{pF}$ | Equivalent resistance and capacitance of the undepleted bulk; normally computed by [field.md](field.md) from the field at runtime bias, overridden when specified in the device file; both keys must be given together or both omitted |
| `resistive_layer` | None (optional) | None | Resistive layer definition object containing `"sheet_resistance"` ($\Omega$) or implant parameters, cell spans (`"strips"` or `"pads"`), and optional `"grounded"` and `"coupling"` (mapped verbatim as an attribute) |

#### Physical Models and Solving Dimension

In the current implementation, the mesh is still written in a single `mesh` section of the device JSON (such as `mesh.1D_mesh`, `mesh.2D_mesh`, `mesh.gmsh_mesh`, `mesh.plugin`, and `mesh.mesher`) and read on demand during field solving (see [field.md](field.md)) and by `raser device --draw`. In the planned design (not yet implemented in the current code), meshes are separated out of the device file—leaving only intrinsic device geometry such as layer thicknesses, materials, and which face each electrode lies on—so that meshes belong to `field` and which of multiple meshes to use is specified by the `field` section settings. Physical models are registered by name and selected by name in the device file; each material has a default model (see [model.md](model.md)).

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `default_dimension` | None (required for ordinary devices without `field_dimension`) | None | Default field solving dimension: `1`, `2`, or `3` |
| `field_dimension` | `default_dimension` | None | Field solving dimension overriding `default_dimension`, assigned to `Detector.dimension` on construction |
| `area_factor` | None (downstream `field` defaults to `1.0`) | 1D $\text{cm}^2$, 2D $\text{cm}$, 3D dimensionless | Area or length factor converting 1D or 2D IV, CV, and specific impedance to whole-device totals (mapped verbatim as an attribute when given) |

### Library Components

The table lists 22 device models from `src/raser/components/device/`.

| Component Name | Description |
| --- | --- |
| `3D-LGAD` | Si `lgad_pixel` device; the Liu Manwen group (IMECAS) 3D detector in 8-inch CMOS-compatible processing on $30\ \mu\text{m}$ epitaxial silicon (M. Liu et al., `arXiv:2412.13016`; H. Ji, M. Liu et al., `arXiv:2510.10031`), field imported from Sentaurus TCAD |
| `3d_column_series` | Si `3D_column_series` device |
| `AlGaN_GaN_HEMT_TRANSPORT_V1` | GaN `planar` device; transport-model verification fixture (not a measured radiation detector), mobilities from H.-T. Kwak et al., *Appl. Sci.* 8, 974 (2018), doi:[10.3390/app8060974](https://doi.org/10.3390/app8060974), Table 2, polarization and bands from Ambacher et al. 1999/2000, see [`apps/hemt`](../apps/hemt.md) |
| `SCIPP-DJ-LGAD-1D` | Si `lgad` device, 1D SCIPP DJ-LGAD with a default reverse bias of `+300 V` on the top electrode. See [device components](../components/device.md#built-in-components) for the gain-layer parameters and calculation results |
| `Virtual-HEPHY-SiC-AC-LGAD` | SiC `lgadstrip` device; AC-LGAD design extrapolated from the HEPHY Vienna / IMB-CNM 4H-SiC DC-LGAD layer stack (S. Onder et al., `arXiv:2510.14531`) |
| `HPK-Si-LGAD` | Si `lgad` device |
| `HPK-Si-PiN` | Si `planar` device |
| `IMB-CNM-iLGAD` | Si `ilgad_planar` device |
| `ITk-md8` | Si `planar` device |
| `ITk-Si-strip` | Si `strip` device |
| `LBNL-SiC-AC-LGAD` | SiC `lgad_pixel` device; LBNL / NCSU / BNL collaboration (T. Yang et al., `arXiv:2610.27535`; IEEE Electron Device Lett. 46 (2025) 845) |
| `Virtual-LBNL-SiC-DC-RSD` | Virtual SiC `lgad_pixel` with the 400 RC cells and four pads of `LBNL-SiC-AC-LGAD`. The pads contact the resistive sheet directly. |
| `NJU-PiN` | SiC `planar` device |
| `pCT_tracker` | Si `pixel` device; head phantom tracker model (`386 × 1535` pixels, pitch `228 um`) |
| `SCIPP-DJ-LGAD-3x3-pixel` | Si `lgadpixel` device, 3×3 array of SCIPP DJ-LGAD pixels (pitch `20 × 20 um`, using the published channel pitch in both pixel directions); the 3D mesh depends on the external `.msh` file `SCIPP-DJ-LGAD-3x3-pixel.msh` (not shipped with the library) |
| `SICAR-1` | SiC `lgad` device |
| `SICAR-1-PiN` | SiC `planar` device |
| `SiC_DC-RSD_strip` | SiC `lgadstrip` device |
| `SCIPP-DJ-LGAD-3-strip` | Si `lgadstrip` device, 3-channel SCIPP DJ-LGAD strip detector (pitch `20 um`, using the published channel pitch and an assumed strip length of 5 mm) |
| `Su2020-Diamond` | Diamond `planar` device; single-crystal diamond with double-sided gold contacts ($4600 \times 4600 \times 300\ \mu\text{m}$, $4000 \times 4000 \times 0.15\ \mu\text{m}$ Au on both faces, default bottom bias `+200 V`, K. Su et al., *Appl. Phys. Lett.* 116, 092104 (2020), doi:[10.1063/1.5135105](https://doi.org/10.1063/1.5135105), contact `ksu@xidian.edu.cn`) |
| `TAICHU3` | Si `pixel` device. The device has no built-in field mesh or `irradiation` block. Its default fluence is `0` |
| `X1` | Si `strip` device, 40 strips with 32 readout channels |

### Input/Output Files and Plot Outputs

- **Input files**: UTF-8 encoded device JSON file (`<project>/device.json`, `components/device/<device_name>.json`, or an explicit path) and auxiliary files resolved through `Detector.file(name)`.
- **Output files and datasets**: None. `core/device` only constructs `Detector` instances in memory and writes no disk data files, attributes, or datasets.
- **Plot outputs**: `raser device --draw <device>` solves no field and draws two figures straight from the device file, into `work/<device>/plots/`:
  - `geometry.png`: top view, the device outline and the read-out electrodes in the $x$-$y$ plane. The strips of a strip device are drawn as bands running through $y$, placed where the device file puts the read-out electrodes: the cells of each of the `strips` of `resistive_layer` when it has them, otherwise the `yl` to `yh` of the `2D_mesh` contacts listed in `read_out_contact`; a single read-out electrode repeats at every pitch; each pixel of a pixel device is drawn as a cell; both show the first $6$ periods only, with the electrode count and pitch in a small note at the upper left. A `pad` device is one electrode over its whole face, with its size in the same note. When the device file gives no lateral extent of the read-out electrodes (its mesh read from a TDR file or built by a gmsh script), the strips cannot be placed and `geometry.png` exits with an error.
  - `doping.png`: the doping. A one-dimensional device shows `Donors` and `Acceptors` along the depth as two curves on a logarithmic axis; a standard two- or three-dimensional device shows the net doping $\operatorname{sign}(N_D-N_A)\log_{10}|N_D-N_A|$ (positive n-type, negative p-type) on a section of one electrode period in the lateral coordinate $x$ and the depth (x across, the depth downward from 0 at the top), the depth axis linear; a three-dimensional device is cut at the middle of the period of the other lateral coordinate; a lateral two-dimensional device (`mesh.plugin` is true, such as a column-electrode cell) shows the $x$-$y$ lateral section over one period ($x$ across, $y$ upward from 0 at the bottom). The doping is the device file's expressions evaluated at those points, without a mesh; any non-finite value (NaN or Inf) raises a `ValueError` naming the variable and the device.

## References

- [1] S. M. Sze, K. K. Ng, *Physics of Semiconductor Devices*, 3rd ed., Wiley-Interscience (2007), doi:10.1002/0470068329
- [2] E. Tiesinga, P. J. Mohr, D. B. Newell, B. N. Taylor, “CODATA recommended values of the fundamental physical constants: 2018”, Rev. Mod. Phys. 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010
