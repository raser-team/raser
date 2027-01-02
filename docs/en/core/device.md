# Device Model (`core/device`)

`src/raser/core/device/` reads detector definitions from device JSON files in [detector components](../components/device.md) (or from device dicts stored in node records `node.json`), locates files using the path rules in [engineering infrastructure](../supports/README.md), and obtains semiconductor relative permittivities from [materials and physical models](model.md). This package validates the readout electrode layout and avalanche multiplication switch, computes device bounds, electrode-array parameters, and parallel-plate junction capacitance, and builds a `Detector` object in memory. The resulting `Detector` instance is passed to [device field solving](field.md), [energy deposition](deposit.md), [carrier drift and induced current](current.md), and [electronics readout](readout.md) (and through these stages supports [single-device signal benchmark](../bench/signal.md) and [beam telescope benchmark](../bench/telescope.md)).

## Physics

### Parallel-Plate Junction Capacitance

In a fully depleted planar, strip, or pixel semiconductor detector (or one with a specified depletion depth), the depleted region between a single readout electrode and the back electrode can be approximated as a parallel-plate capacitor whose junction capacitance is proportional to the area of a single readout electrode and inversely proportional to the depletion depth. In code, the single readout electrode area $A$ and parallel-plate junction capacitance $C$ are computed as:

$$A = \begin{cases} p_x L_y, & \text{strip with electrode\_rc} \\ p_x p_y, & \text{other strip or pixel} \\ l_x l_y, & \text{pad} \end{cases} \tag{1}$$

$$C = \frac{\varepsilon_0 \varepsilon_r \left(A \times 10^{-12}\right)}{d \times 10^{-6}} \times 10^{12} \tag{2}$$

where:

- $A$: area of a single readout electrode, $\mu\text{m}^2$;
- $L_y$ is the upper minus the lower bound of `y_um` in µm.
- $p_x, p_y$: readout electrode pitch along $x$ and $y$, $\mu\text{m}$ (for a single strip row, $p_y = l_y$);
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

A placement may give the range of the device it is valid in (including both ends by default. For inputs in micrometres, coverage is checked before conversion to centimetres. One float spacing beyond an endpoint is accepted and two spacings are outside. Axes in `open_axes` require a point strictly between the endpoints); a point outside raises `OutsideSection`, naming the device coordinate, the axis and the range. Reading the weighting potential of a given electrode moves the look-up onto the electrode the field holds; the range is still judged at the point of the device itself, and that point is the one the error names. A `reference_um` without three components, an `origin_cm` or a vector to be turned whose number of components differs from the number of node columns, and a period that is not a finite positive length raise `ValueError`.

The node axes follow from the device definition through `mesh_axes`. The field reader builds the placement when it loads the potential (see [device field](field.md#interpolation-and-queries)): $\mathbf r_0$ and $\mathbf u_0$ are zero, $B$ runs along the axes of `axes`, and an axis along which the device is wider than the mesh repeats. Giving an origin and a mirror in the device definition, and recording the placement used in the field node, is the planned design and is not implemented yet.

### Physical Electrodes and Outputs

A physical electrode (`Electrode`) is one strip, pad, or pixel electrode in the layout of a device: it has a name of its own, the name of the output that reads it (`None` for an electrode that is not read out, such as a grounded field-shaping strip), and two kinds of range along $x$ and $y$ (device frame, $\mu\text{m}$):

| Field | Meaning | When there is none |
| --- | --- | --- |
| `cell_x`, `cell_y` | The cell: the one pitch of the array that belongs to this electrode. It says which electrode a deposit is under and orders the channels, and is wider than the electrode itself | The pads and strips on a resistive layer have no cell; both are empty |
| `extent_x`, `extent_y` | How far the electrode itself reaches according to the device file; `extent_of` says what that is | An axis the device file does not give is empty; with neither axis `extent_of` is empty too |

Values of `extent_of`: `"contact window"` is the contact the field is solved with, which is not the outline of the metal (the device file does not hold that outline); `"pad"` and `"strip"` are the pads and strips a resistive layer lists.

`physical_electrodes` gives the table from the device definition. It covers devices read out on an array of cells or on a resistive layer only: not a HEMT (`AlGaN_GaN_HEMT_TRANSPORT_V1`, three terminals on one cell, raises `ValueError`) and not a direct energy-deposit device (`pCT_calorimeter`, which has no `read_out_contact`, raises `AttributeError`). The array of cells of a device has $N_x \times N_y$ cells centred on it, the low edge of the first one along an axis at $e_0 = (l - N p)/2$.

- Without a `resistive_layer` or multi-row layout there is one electrode in each cell, cell $(i, j)$ numbered $i N_y + j$. The names come from `electrode_names`: the `name` of each entry when `read_out_contact` lists every electrode, and `<name>1` to `<name><N>` when it lists one. The table is in the order of these names; a listed electrode with a contact window has the cell the middle of its own contact is in, in whatever order it is listed; a middle outside the array, or two electrodes in one cell (say one by its contact window and one without a window by its place in the list), raises `ValueError`, naming the contacts and where each cell comes from. The physical electrode name identifies the output and, by default, its current channel. With `electrode_rc` each electrode has one [current input](current.md) per site and keeps its output name. The contact window is the `yl`, `yh` of the contact of that name in `mesh.2D_mesh` (across the section is $x$ of the device; a `yl` above its `yh` raises `ValueError`, naming the contact): when one listed electrode stands for a whole row, the mesh has to be exactly one pitch across from $0$, and the window is counted from the low edge of each cell. It is the mesh the device is solved on that counts: the range is empty when that is not such a built-in two-dimensional section (one-dimensional, Gmsh, `mesh.plugin`, even with a `2D_mesh` written beside it in the device file) or gives the contact no `yl`, `yh`. A two-dimensional section says nothing along $y$, which is empty.
- With a `resistive_layer` the array of cells is the RC nodes of the layer, and the electrodes are the pads (`pads`) or strips (`strips`) the layer lists, each over whole RC nodes; a strip covers the array along $y$. Each pad span must be 4 integer RC node indices `[x_first, x_last, y_first, y_last]` with $0 \le x_{\text{first}} \le x_{\text{last}} < N_x$ and $0 \le y_{\text{first}} \le y_{\text{last}} < N_y$; each strip span must be 2 integer RC node indices `[first, last]` with $0 \le \text{first} \le \text{last} < N_x$. If `resistive_layer` gives both `pads` and `strips` or neither, a span has the wrong length or non-integer entries, a span ends before it starts or lies outside the RC nodes, or two pads (or two strips) overlap on an RC node, `ValueError` is raised naming the device and the electrode(s) (and shared RC node). The output is named like the pad or strip, an output of the device circuit. The channels of the currents file are the RC nodes, still named by `electrode_names`. The grounded ring of a resistive layer is not in the table.

The half-section uses depth and lateral axes and rejects `mesh.plugin=true`. Section 2.1 of the [device reference](../components/device.md#cnm-run-9088-s1m-2-outer-edge-section) gives a single-pad active side length of 1.3 mm and hence a half-width of 650 µm. The paper does not specify the center or width of the `p-stop`. As an interior mesh division, the active half-width must satisfy `0 < active_half_width_um < cut_edge_um` or validation raises `ValueError`. For a single pad with `outer_edge_section`, `outer_edge.py` validates the 2D half-section, DC and signal ports in `boundary_conditions`, activated profiles and contact extents. `Detector` sums the terms in `doping.profiles_cm3` into `Donors` and `Acceptors`. Missing terms, conflicting totals or inconsistent contact registration raise `ValueError`. Front fixed charge and cut-surface recombination settings are checked independently.

### Multi-row strip layouts and the central section

`layout.rows` lists uniquely named rows in longitudinal order. The contiguous `y_um` partitions lie within the die and share a span Δy in µm. Each row has the same number of readout strips, totaling `read_ele_num`. The nonnegative strip counts on either side and their AC wiring come from `field_shaping_strips`. Shaping strips have no output channel. Zero-based channel numbers equal the row index times the readout count per row plus the strip index.

`layout.inter_row_regions` associates each boundary with the ends of adjacent rows. Construction, coverage calculation and solve input extraction check `evidence` before using inter-row dimensions. Use `direct` for a device-specific source. For `predecessor_inheritance` the user must explicitly set the boolean `layout.allow_predecessor_inheritance=true` in their own device definition. Missing permission, unknown evidence, or strings and numbers in place of booleans raise an error. Permission applies only to supplied dimensions and grants no mirror or local-field reuse.

`layout_rows` excludes complete pads using the pad center, spacing and half-length. A rail region stays separate. Equal setbacks at a rail-free boundary require proven symmetry. With unknown end dimensions, `unresolved` restricts queries to the row midpoint. Selecting `nominal_partition` at all interfaces applies the central approximation inside each open nominal row interval, excluding interfaces and outer ends. Outside longitudinal coverage, `electrode_under` returns row −1 and `channel_index` rejects out-of-range indices.

`central_section_placements` repeats the central section at the transverse pitch down to `layout.sections.central.depth_um`, bounded by physical thickness `l_z`. For sections invariant along the strip, `section_solve_device` normalizes the region name, field depth and out-of-plane length of 1 cm. Rows share one node under identical geometry, material, temperature, irradiation, effective bias and wiring.

## Algorithms

### Built-in Constants

The table below lists all module-level constants, layout constraint tables, and hardcoded unit conversion factors in `build_device.py`. `EPSILON_0_F_PER_M`, `LAYOUT_KEYS`, and the unit conversion factors have no corresponding keys in device or component files; derived electrode counts and default pitches under each layout are determined by `electrodes`, `read_ele_num`, `x_ele_num`, `y_ele_num`, `p_x`, `p_y`, `l_x`, and `l_y` in the device file:

| Constant or Built-in Setting | `"pad"` Profile / Common Value | `"strip"` Profile | `"pixel"` Profile | Unit | Location and Meaning |
| --- | --- | --- | --- | --- | --- |
| `EPSILON_0_F_PER_M` | `8.8541878128e-12` | `8.8541878128e-12` | `8.8541878128e-12` | $\text{F/m}$ | Module constant, vacuum permittivity $\varepsilon_0$ used in parallel-plate capacitance calculation (no key in device file) |
| `LAYOUT_KEYS` | `()` | `('read_ele_num', 'p_x')` | `('x_ele_num', 'y_ele_num', 'p_x', 'p_y')` | None | Module constant, tuple of exclusive keys that must appear—and only those may appear—in the device JSON for each `electrodes` layout (no key in device file) |
| Derived `x_ele_num`, `y_ele_num`, `read_ele_num` | `1, 1, 1` | `read_ele_num / N, N, read_ele_num` | `x_ele_num, y_ele_num, x_ele_num * y_ele_num` | count | Hardcoded electrode-count derivation by layout in `Detector.__init__` |
| Derived `p_x`, `p_y` | `l_x, l_y` | `p_x, Δy` | `p_x, p_y` | $\mu\text{m}$ | Hardcoded electrode-pitch derivation by layout in `Detector.__init__` |
| Area, thickness, capacitance conversion factors | `1e-12`, `1e-6`, `1e12` | `1e-12`, `1e-6`, `1e12` | `1e-12`, `1e-6`, `1e12` | $\text{m}^2/\mu\text{m}^2$, $\text{m}/\mu\text{m}$, $\text{pF/F}$ | Hardcoded unit conversion factors in `Detector.capacitance` (no key in device file) |

### Device File Lookup and Reading

`device_file(device_name)` and `device_json(device_name)` locate and read a device JSON file in the following order:

1. **Path or name**: call `is_path_input(device_name)` on the argument as written; the criterion is written in one place only, [engineering infrastructure (`supports`)](../supports/README.md). A path goes to steps 2 and 3, a name to steps 4 and 5. A folder of that name in the current folder does not make a bare name a path: it is only the `./<name>/` that `project_of` looks at last in step 4.
2. **Path to a folder**: compute `candidate = Path(device_name).expanduser()`; when `candidate.is_dir()` is true, return `candidate / "device.json"`.
3. **Path to a file**: otherwise return `candidate` as it is, `./<file without suffix>` included; when that path is not there, no device of the same name is looked for in the components. A relative path in steps 2 and 3 is taken in the current folder; when an application's `config.json` gives its `device` as a path, `_point` first puts it under the experiment folder through `config_path` before handing it to `device_json`, so it is relative to the experiment folder.
4. **Project branch**: when `RASER_PROJECT_PATH` is set, look in that chosen project first: return its `device.json` when its `det_name` is the name, else `<project>/components/device/<name>.json` when it is there, before the `device.json` of a project of that name elsewhere. Failing both, call `project_of(device_name)` from [../supports/README.md](../supports/README.md), which takes the project `./<name>/` in the current folder (only looked up, never created, no template copied); when the project has its own `device.json`, return it; otherwise, when the `config.json` of an experiment in the project names another `device` (a project copied from a built-in template under a new name), return the file of that device from the components. `raser field --draw` calls `device_file(device_name, experiments=False)` to skip the experiment configuration lookup.
5. **Component directory lookup branch**: call `component_file_path("device", str(device_name))` to search in order for `<device_name>.json` under the project component directory `<project_root>/components/device/` (where `<project_root>` is environment variable `RASER_PROJECT_PATH`, defaulting to the current directory; see [engineering infrastructure](../supports/README.md)), the benchmark's or application's own `components/device/` (put in front of `RASER_COMPONENT_PATH` by `project_root_context`), the directories the user gives in `RASER_COMPONENT_PATH`, and the built-in `src/raser/components/device/`. If none of the candidate directories contains the file, `component_file_path` raises `FileNotFoundError` (message `Cannot find RASER component device/<device_name>.json (looked up as a name; to give a path, begin it with ./):` followed by the search path list).
6. **Load and validate JSON dict**: `device_json(device_name)` opens the path returned by `device_file(device_name)`, parses it with `json.load`, and calls `validate_device_keys(data, path)` to validate the top level and every fixed-structure nested section: `bias`, `doping` (ordinary devices accept only `Donors`/`Acceptors`/`Donors_ir`/`Acceptors_ir`; only `hemt_physics.transport_model == "drift_diffusion_v1"` allows `by_region`, region names `AlGaN_barrier`/`GaN_buffer`, and those four keys per region), `irradiation`, `field` and `field.solver` (validated recursively against the default `SOLVER` tree), `mesh` and the keys and entries of `1D_mesh`/`2D_mesh`/`gmsh_mesh`/`tcad_mesh`, `parameter`, `read_out_contact` entries, `electrode_rc`, `resistive_layer` and `coupling`, `hemt_physics` and `transport_v1`, `metal_layers` and `front`/`back` entries, and `trapping_model` (validated recursively against `TRAPPING_MODEL_TREE`). The device loader removes `comment` at every depth, so comments leave results and node reuse unchanged. The loader omits empty object members except for `electrode_rc`, which `Detector` rejects when empty. Empty objects in lists retain their original indices for subsequent validation. Any unknown key raises `ValueError` at load time (`device_json` and `Detector`), naming the file, section path, and unknown key(s) (`<path>: unknown key(s) <keys>` or `<path>: <section>: unknown key(s) <keys>`); required-key and geometry checks on `metal_layers` run in `Detector` construction and value/switch checks on `trapping_model` run in the current stage (`Trapping.from_device`), whose unknown-key errors also include the device or file identifier when called directly. If a path returned by step 2 or step 3 does not exist on disk, opening raises `FileNotFoundError`; if it points to a directory rather than a file, opening raises `IsADirectoryError`.

For multi-row strips, `layout` describes the central section (`sections.central`), rows (`rows`), inter-row regions (`inter_row_regions`) and pad dimensions. The loader checks nested keys and preserves the outer pad source note `layout.outer_pad_provenance` and the mesh option `mesh.2D_mesh.symmetric_triangles`.

An outer-edge section device is one whose `outer_edge_section` or `boundary_conditions` is not empty once `comment` is removed. It also carries `outer_edge_section` (section dimensions; `mesh_lateral_spacing_um` accepts only `core_um`/`edge_fine_um`/`guard_ring_um`/`outer_um`), `boundary_conditions` (`cut_edge` and `front_passivation` are checked key by key; `ports` accepts only `bias_ring`/`guard_ring`/`back`/`channel_stop`, and each port only `dc`/`signal`/`provenance`), and its top-level `doping` also accepts `profiles_cm3` (only `front`/`jte`/`guard_ring`/`bulk`/`gain`/`p_stop`/`channel_stop`/`back`) and `provenance`; in other devices and in the regions of `by_region` these two keys are unknown keys. These key names are checked at load time; values and required entries are checked when `Detector` is constructed.

### `Detector` Construction, Derived Attributes, and Layout Validation

`Detector(device_name, device_dict=None, files=None)` initializes instance attributes in the following strict order; `files` is the map of the files the device names that this run made ready, `{name in the device JSON: {"path": absolute path, "sha256": digest of its bytes, ...}}`, kept as `self.ready_files` for `Detector.file()` to look in first:

1. **Resolve path and copy dictionary**: call `path = device_file(device_name)` (raising `FileNotFoundError` here if lookup by name fails). If `device_dict is None`, read and validate the dict from disk with `device_json(device_name)`; otherwise call `validate_device_keys(device_dict, path)` on the supplied dict. Store the loader's independent dictionary as `self.device_dict` and `path.resolve()` as `self.definition_path`.
2. **Map top-level keys to attributes**: execute `self.__dict__.update(self.device_dict)` to write every top-level JSON key-value pair directly into the instance attribute dict.
3. **Validate the direct-deposit flag and extract bias and defect keys**:
   - Omitting `direct_edep` sets `Detector.direct_edep` to `False`. When present, this key accepts only the JSON boolean `true`. Other values raise `ValueError`.
   - Direct-deposit devices may omit `bias` and have `self.voltage = None`. For ordinary devices, compute `self.voltage = float(self.device_dict['bias']['voltage'])` ($\text{V}$). Raises `KeyError` if `'bias'` or `'voltage'` is missing, or `TypeError`/`ValueError` if the value cannot be converted to `float`.
   - `device_json` and `Detector` validate supplied device definitions with `validate_device_keys`. The old top-level key `irradiation` raises `ValueError`. `Detector` takes `irradiation_model` and `irradiation_flux` from `defect`. Without this block they are `None` and `0` respectively.
4. **Compute name, solve dimension, and 3D bounds**:
   - Set `self.det_name = self.device_dict.get('det_name', path.stem)`, and also set `self.device = self.det_name`.
   - Direct-deposit devices may omit `field_dimension` and `default_dimension` and have `self.dimension = None`. An ordinary device takes `field_dimension` when it is present and `default_dimension` otherwise; then `default_dimension` is required and raises `KeyError` if absent.
   - Build bounds dict `self.bound = {'x': (0, self.l_x), 'y': (0, self.l_y), 'z': (0, self.l_z)}` ($\mu\text{m}$). If any of `l_x`, `l_y`, `l_z` is missing from the JSON top level, accessing the attribute raises `AttributeError`.
5. **Validate readout electrode layout and exclusive keys**:
   - Read `self.electrodes = self.device_dict.get('electrodes', 'pad')`. Direct-deposit devices accept only `"pad"` and raise `ValueError` for other layouts. If `self.electrodes not in ('pad', 'strip', 'pixel')`, raise `ValueError` (`` `electrodes` must be pad, strip or pixel, not <electrodes> ``).
   - Take `own = LAYOUT_KEYS[self.electrodes]` and build the list of missing required keys `missing = [key for key in own if key not in self.device_dict]` and the list of mixed-in keys belonging to other layouts `foreign = [key for key in ('read_ele_num', 'x_ele_num', 'y_ele_num', 'p_x', 'p_y') if key in self.device_dict and key not in own]`.
   - If either `missing` or `foreign` is non-empty, raise `ValueError` (``<path>: `electrodes` is <electrodes>, which takes the keys <list(own)>; missing <missing>, keys of another layout <foreign>``).
6. **Derive readout electrode counts**:
   - For $N$ strip rows, set `x_ele_num = read_ele_num / N` and `y_ele_num = N`. A strip array without a row layout has $N=1$.
   - Else if `self.is_pixel` (`self.electrodes == 'pixel'`) is true, set `self.read_ele_num = self.x_ele_num * self.y_ele_num`.
   - Else (`self.electrodes == 'pad'`), set `self.x_ele_num = 1`, `self.y_ele_num = 1`, and `self.read_ele_num = 1`.
7. **Validate and compute the avalanche multiplication switch**:
   - Read the raw value `raw_mobility_model = self.device_dict.get('mobility_model')`. When `device_dict.get('material')` is in `RELATIVE_PERMITTIVITY` (`"Si"`, `"SiC"`, `"Diamond"`), build `Material(self.material, mobility_model=raw_mobility_model)` and take its `mobility_model` as `self.mobility_model`, validating and normalizing to a concrete model name at construction (absent or `None` normalizes to the material's default, an unknown name or one of another material raises `ValueError`); other materials keep the JSON value. Then read `self.has_avalanche = bool(self.device_dict.get('enable_gain', False))`.
   - If `self.has_avalanche` is true, set `self.avalanche_model = Material(self.material, avalanche_model=self.device_dict.get('avalanche_model')).avalanche_model` (the material's default when absent; `Material` raises `ValueError` for an unknown name); raise `ValueError` (``gain is enabled but <material> has no avalanche model``) when it is `None` (`"Diamond"`).
   - If `self.has_avalanche` is false, set `self.avalanche_model = self.device_dict.get('avalanche_model')`, unused.
8. **Derive single-electrode pitch**:
   - If `self.electrodes == 'pad'`, set `self.p_x = self.device_dict['l_x']` and `self.p_y = self.device_dict['l_y']` ($\mu\text{m}$).
   - Strip arrays use `p_x` and the common row span Δy for `p_y`, defaulting to `l_y` for one row.
   - If `self.is_pixel` is true, set `self.p_x = self.device_dict['p_x']` and `self.p_y = self.device_dict['p_y']` ($\mu\text{m}$).

### Capacitance Calculation and Helper Queries

A `Detector` instance provides the following on-demand properties and methods at runtime:

1. **Junction capacitance (`Detector.capacitance`, `@cached_property`)**: evaluated in the following order on first access and cached in the instance dict:
   - If `"capacitance_pF" in self.device_dict`, return `float(self.device_dict["capacitance_pF"])` ($\text{pF}$).
   - If `"3d" in self.det_model.lower()`, return `None` (if `det_model` is omitted in JSON, accessing `self.det_model` raises `AttributeError`).
   - Compute `depletion_depth = float(self.device_dict.get("depletion_depth", self.l_z))` ($\mu\text{m}$); if `depletion_depth <= 0`, raise `ValueError` (`depletion_depth must be positive`).
   - Look up the material relative permittivity in `RELATIVE_PERMITTIVITY`; if there is no value, raise `ValueError` asking for `capacitance_pF` for that device. Compute the readout area with `self._readout_area_um2()` from Eq. (1), then return the junction capacitance from Eq. (2).
2. **Auxiliary file resolution and ready-file map (`Detector.file(name)`)**:
   - First check the runtime read-only map attached to `Detector` (mapping logical filenames to resolved paths without writing back to device JSON or `config.json`); on a hit, verify the target is an existing file whose bytes still have the SHA-256 the map records as `sha256`, then return its `Path` object; a missing file raises `FileNotFoundError` and another digest raises `RuntimeError`, the file not being handed out. Every DEVSIM mesh build and the pre-read of a solve take the mesh through this step: the digest is checked again before the path of the private copy is handed out, so that a file replaced while the run goes is not read; DEVSIM takes only a path, and this check cannot stop a process of the same user with the rights to it from altering the private temporary copy at the moment DEVSIM opens it. The map comes from [`ensure_gmsh_mesh()` of `stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh) and includes a mesh found in the project's `components/device/`, so a built-in device reads the file of the project with its JSON unchanged.
   - Otherwise compute `path = Path(name).expanduser()`; if `not path.is_absolute()`, join it relative to the device JSON directory `Path(self.definition_path).parent / path` and call `path = path.resolve()` (even when the device JSON is a built-in component under `src/raser/components/device/`, relative paths still resolve from that JSON file's directory). If `not path.is_file()`, raise `FileNotFoundError` (`Cannot find <resolved_path>, named by <self.definition_path>`); when a `.msh` file written as a bare name is missing (on any direct call of `Detector.file()`, whether the name is registered or not), the message adds only two remedies: place the `.msh` in `<project_root>/components/device/`, or change `mesh.gmsh_mesh.file` to an explicit path. `Detector.file()` is strictly read-only: it never invokes Gmsh, creates directories, or acquires locks.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring file.
- `build_device.py`: implements device JSON path resolution `device_file`, JSON loader `device_json`, and the detector data structure `Detector` (including construction validation, electrode-layout properties `is_strip` and `is_pixel`, single-electrode area calculation `_readout_area_um2`, cached junction capacitance property `capacitance`, material region values `material_values` (only on a device with `hemt_physics`, see [`apps/hemt`](../apps/hemt.md#the-hemt-branch-of-the-field-solve)), and external file resolution method `file`).
- `geometry.py`: the placement `Placement` from device coordinates to field node coordinates (periodic repetition `Repeat`, out-of-range error `OutsideSection`), the node axis order `mesh_axes`, the physical electrode table `physical_electrodes` (data structure `Electrode`), the channel names `electrode_names` / `channel_names` / `channel_index`, the first edge of an array `first_edge`, the numbers of the cell a point is in `electrode_under`, and multi-row strip layout helpers `StripRow`, `InterRowRegion`, `layout_rows`, `inter_row_regions`, `central_section_placements`, `section_solve_device`.
- `draw.py`: pure drawing and input-projection helpers for `raser device --draw` (CLI registration and 1:1 node publishing live in `stages/device.py` via `lifecycle/nodes.py`). `doping_at` evaluates the DEVSIM doping expressions of the device file on numpy arrays; it reads numbers, the four operations and powers, comparisons, `&&`, `||`, `!` and the functions `step`, `ifelse`, `exp`, `log`, `sqrt`, `abs`, `erf`, `erfc`, `min`, `max`, `pow`, and stops with an error naming any other name; `strip_bands_um` gives the lateral extent of the read-out electrodes, `doping_profile` and `doping_section` the profile along the depth and the section of one period, `figure_names` names the figures a device has, `draw_inputs` builds the canonical node inputs, and `geometry`, `doping`, and `draw` render the figures.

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
| `irradiation_model` | `str \| None` | None | Defect model name (`None` if no `defect` block) |
| `irradiation_flux` | `float \| int` | $\text{cm}^{-2}$ | Irradiation fluence (`0` if no `defect` block) |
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
| `file(name)` | `Path` | None | Resolves an auxiliary file read-only via the runtime ready-file map first, otherwise relative to `definition_path`, and verifies it exists |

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
| `cross_section` | None (optional) | $\mu\text{m}$, $\text{cm}^{-3}$ | One pitch of a strip device. `complete` in `device/cross_section.py` checks it at the end of `validate_device_keys` and generates `doping` and `mesh.2D_mesh`. The `front_layers` entries give each layer’s height, lateral extent and material. The function `coupled_electrodes` identifies electrodes whose metal lies entirely on dielectric. `Detector` uses the layers to build `metal_layers["front"]`, where a patterned layer carries `Strips` (strip material, pitch, number of strips, intervals in the pitch). See [detector components](../components/device.md#cross-section-of-a-strip-device). |
| `electrodes` | `"pad"` | None | Readout electrode layout: `"pad"`, `"strip"`, or `"pixel"` |
| `read_ele_num` | `1` for `"pad"`; `x_ele_num * y_ele_num` for `"pixel"` | count | Total number of readout electrodes; required for `"strip"` layout (forbidden in JSON for `"pad"` and `"pixel"` layouts) |
| `x_ele_num`, `y_ele_num` | `1, 1` for `"pad"`; `read_ele_num / N, N` for `"strip"` | count | Number of readout electrodes along $x$ and $y$; required for `"pixel"` layout (forbidden in JSON for `"pad"` and `"strip"` layouts) |
| `p_x` | `l_x` for `"pad"` | $\mu\text{m}$ | Readout electrode pitch along $x$; required for `"strip"` or `"pixel"` layout (forbidden in JSON for `"pad"` layout) |
| `p_y` | `l_y` for `"pad"`, Δy for `"strip"` | $\mu\text{m}$ | Readout electrode pitch along $y$; required for `"pixel"` layout (forbidden in JSON for `"pad"` and `"strip"` layouts) |
| `read_out_contact` | None (required downstream) | None | List of readout contact electrodes, each with `"name"` and optional neighbor span `"x_span"`, `"y_span"` (mapped verbatim as an attribute) |
| `comment` | None (optional) | None | Descriptive text for the device (removed at load time) |

When supplied for `SCIPP-DJ-LGAD-3x3-pixel`, these six optional geometry parameters become attributes of `Detector` with the same names. Changing them does not modify an existing external mesh.

#### Bias, Doping, Defects, and Multiplication

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `bias` | None (required for ordinary devices, with required subkey `"voltage"`) | `"voltage"` in $\text{V}$ | Bias object containing biased electrode name `"electrode"` and bias voltage `"voltage"`; `float(bias["voltage"])` is extracted as attribute `voltage` on construction |
| `temperature` | None (required downstream) | $\text{K}$ | Detector operating temperature (mapped verbatim as an attribute) |
| `doping` | None (required for field solving or diffusion-only collection) | $\text{cm}^{-3}$ | Doping object containing `"Acceptors"` and `"Donors"` expressions along depth (in $\text{cm}$) and optional irradiation doping terms `"Acceptors_ir"`, `"Donors_ir"` (mapped verbatim as an attribute) |
| `G_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | Positive values give uniform bulk carrier generation with the sign of TCAD `ConstantCarrierGeneration`. Internally, `U_const = -G_const`. A number or a DEVSIM node expression string applies to all semiconductor regions. A dictionary sets rates by material, e.g. `{"GaN": 1e12, "AlGaN": 0}`. An omitted key or material gives `0`. Use `Si`, `SiC`, `Diamond`, `GaN` or `AlGaN` as material keys. Loading rejects the old key `U_const`. Negate the value or the entire expression when migrating. The loader ignores `comment` in the material map. Each material rate must be a finite number or a nonempty node expression. An empty object as a rate raises `ValueError`. |
| `defect` | Optional; an empty object or one holding only `comment` is the same as omitting it: no defects | Fluence in cm⁻² | Built-in tables require `irradiation_model` and `irradiation_flux`. `custom` requires `levels`, with fluence defaulting to `0` and `density_scale` to `1`. See [device components](../components/device.md) for the fields. |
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
| `metal_resistance_ohm_per_cm` | None (downstream default `None`) | $\Omega/\text{cm}$ | Resistance per unit length of the metal of a strip device (read by [field.md](field.md)); when not `null`, it cannot be written together with `resistive_layer` |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | None (downstream default `None`) | $\Omega$, $\text{pF}$ | Equivalent resistance and capacitance of the undepleted bulk; normally computed by [field.md](field.md) from the field at runtime bias, overridden when specified in the device file; both keys must be given together or both omitted |
| `electrode_rc` | Optional | µm, Ω/cm, Ω/square | Resistance and contacts within each independent electrode. See the fields and units below. |
| `resistive_layer` | None (optional) | None | Resistive layer definition object containing `"sheet_resistance"` ($\Omega$) or implant parameters, cell spans (`"strips"` or `"pads"`), and optional `"grounded"` and `"coupling"` (mapped verbatim as an attribute) |

#### Physical Models and Solving Dimension

In the current implementation, the mesh is still written in a single `mesh` section of the device JSON (such as `mesh.1D_mesh`, `mesh.2D_mesh`, `mesh.gmsh_mesh`, `mesh.plugin`, and `mesh.mesher`) and read on demand during field solving (see [field.md](field.md)) and by `raser device --draw`. In the planned design (not yet implemented in the current code), meshes are separated out of the device file—leaving only intrinsic device geometry such as layer thicknesses, materials, and which face each electrode lies on—so that meshes belong to `field` and which of multiple meshes to use is specified by the `field` section settings. Physical models are registered by name and selected by name in the device file; each material has a default model (see [model.md](model.md)).

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `default_dimension` | None (required for ordinary devices without `field_dimension`) | None | Default field solving dimension: `1`, `2`, or `3` |
| `field_dimension` | `default_dimension` | None | Field solving dimension overriding `default_dimension`, assigned to `Detector.dimension` on construction |
| `area_factor` | None (downstream `field` defaults to `1.0`) | 1D $\text{cm}^2$, 2D $\text{cm}$, 3D dimensionless | Area or length factor converting 1D or 2D IV, CV, and specific impedance to whole-device totals (mapped verbatim as an attribute when given) |

### Resolving positions within separate electrodes

An optional `electrode_rc` block in the device definition leaves existing devices unchanged when omitted. A continuous sheet with one weighting potential still uses `resistive_layer`. The two are mutually exclusive. Devices using `direct_edep` cannot use `electrode_rc`. The existing `electrodes` selects the geometry. Counts are positive integers. Resistances, capacitances and dimensions are finite positive numbers. The material name does not determine the resistance.

- For strips give `segments`, `y_um` and `readout_end` in `electrode_rc` and `metal_resistance_ohm_per_cm` (Ω/cm) at the top level. List one increasing `[start, end]` in µm per row in order, even for one row. The conductors have equal lengths and subdivision counts, lie inside their rows and cannot touch. Without `layout.rows`, the single row spans `[0, l_y]`. All rows use the same end settings. The lower and higher y ends are `low` and `high` respectively.
- The contact between the readout metal and silicon in `cross_section.front_layers` determines the readout without a separate setting. Metal touching the implant forms one conductor with it. The front end reads it directly. If the cross-section does not describe the readout metal, direct readout applies when neither the device nor the field gives a coupling capacitance and no separate implant resistance is specified. The front end supplies a DC path. For a separate bias resistor, supply both top-level `bias_resistance_ohm` (Ω) and `electrode_rc.bias_end`. Bias and readout may share an end or use opposite ends.
- When a dielectric separates all the metal of an electrode from silicon, the metal and implant conduct separately and couple capacitively. This requires `electrode_rc.implant_resistance_ohm_per_cm` (Ω/cm), the bias resistor, its end and the coupling capacitance. Use top-level `coupling_capacitance_pF` per strip when supplied, otherwise use `metal.coupling` from the field of a repeated strip row. A single strip or individually listed contacts require explicit coupling capacitance for AC readout. A circuit inconsistent with the cross-section or a separate implant resistance without coupling capacitance raises an error.
- A directly read pad or pixel requires `grid` as `[nx, ny]`, `sheet_resistance` in Ω/square and one metal contact. The grid occupies the device plane for a pad or repeats over each pitch cell for pixels. Choose exactly one of `contact` as inclusive zero-based `[first_x, last_x, first_y, last_y]` and `opening_radius_um` (µm) for a centred circular window. Its radius cannot exceed half the shorter side. Cells centred on or outside the circle touch the metal. `Detector` raises `ValueError` if either region has no cell centre. Do not supply strip metal resistance, bias resistance or coupling capacitance for these directly read grids.
- Missing fields, invalid types, incompatible settings and out-of-bounds contacts or conductors raise `ValueError`. Circuit construction checks any field-supplied coupling capacitance.

For strips the parallel-plate area is the pitch times the conductor length. For a 2D section perpendicular to the strips, convert F/cm using this length for single strips, individually listed contacts and repeated strip rows. An explicit total per strip takes precedence.

With `electrode_rc` the current node keeps `grid` or `segments` and `y_um` from this block. The deposit and shared-field slice records omit the block. All three omit the top-level metal resistance, bias resistance and coupling capacitance. The run and readout node retain all settings.

### Library Components

See [device components](../components/device.md) for the inventory, dimensions and sources.

### Input/Output Files and Plot Outputs

- **Input files**: UTF-8 encoded device JSON file (`<project>/device.json`, `components/device/<device_name>.json`, or an explicit path) and auxiliary files resolved through `Detector.file(name)`.
- **Output files and datasets**: None. `core/device` only constructs `Detector` instances in memory and writes no disk data files, attributes, or datasets.
- `raser device --draw <device>` solves no field. The geometry version `geometry_version` (`2`), doping layout `doping_layout` (`front_implants`), device dimensions, electrode layout, material and doping determine fingerprint `D`; for a device with no doping figure, `D` also holds `figures` (`["geometry"]`). The command locks the node and publishes it atomically, placing `node.json` at `<project>/device_draw/<D[:12]>/` and both PNG and PDF figures in its `plots/` directory. The command links `<project>/device_draw/plots/` to that directory and prints figure paths through this link. Identical inputs reuse the completed node. Changed inputs produce a new one. A bare name can copy a built-in template. A path uses its enclosing project. See the [CLI](../cli.md). The command refuses to write nodes or figures inside templates.
- `geometry.png` shows the displayed volume at its physical aspect ratio on the left, with the front at $z=0$. The right panel uses equal scales. All spatial axes are linear. The bottom legend distinguishes the readout electrode, substrate or inter-electrode gap, and backplane or bias contact. Local coordinates start at the window edge. Paired ⋯ or ⋮ on the right panel indicate cropping across or along the array.
  - A pad has an $x$–$z$ cross-section with material, width, thickness and both contacts. A single pixel without separate window dimensions also uses a cross-section, with its readout side represented by the pitch cell. For pads with `metal_layers`, the innermost layer on each face determines the footprint. A rear 2D readout contact places the readout on the back. The 3D view shows only the parts of the bottom contact that reach the front or right bottom edges. The substrate hides an inset contact, whose full position and width remain visible in the cross-section.
  - The local strip view shows up to six strips and extends along them by at most the window width. Strip extents come from cells occupied by `resistive_layer.strips` or from the matching `2D_mesh` contacts' `yl` and `yh`. Repeated contacts and resistive cell arrays are centred on the die. Above six strips, repeated contacts occupy a six-pitch window. For individually specified extents, the middle six strips are bounded by the midpoints of adjacent gaps or by the die edge where there is no neighbouring strip. Strips are clipped to the window. Missing extents or a selected strip entirely outside the window raise `ValueError`. The single-row plan labels the total count, pitch and full length. The multi-row plan shows the whole die, with partitions from `layout.rows`' `y_um`, strip count per row, nominal span and transverse pitch. Row boundaries do not establish implant endpoints. The `3D slice` locator at the nominal centre of the first row shows the left window's footprint at scale within the translation-invariant central section.
  - Pixel views show up to $6 \times 6$ cells. Windows use `e_width_x` and `e_width_y` or `window_um`. Without these dimensions the view identifies pitch cells. Resistive pads use the cell spans in `resistive_layer.pads`. Column electrodes use the supplied `column_radius_um`, `readout_column_x_um`, `readout_column_y_um` and `ground_columns_um`, clipped to the cell.
- `doping.png` evaluates the device expressions directly, and is drawn only when the device file gives one expression pair that changes over the profile or section drawn. A device without a single expression pair (no `doping`, or region-specific `by_region` doping) or with one concentration everywhere has `geometry.png` alone, and the command prints one line saying so. Non-finite concentrations raise `ValueError` naming the variable and device.
  - The 1D curves retain the original donor and acceptor concentrations along depth. Let $m,M$ be the minimum and maximum across both curves at or above $10^{10}\,\mathrm{cm}^{-3}$. Use all positive samples if none reach the threshold. Logarithmic limits are $[10^{\lfloor\log_{10}m\rfloor-1},10^{\lceil\log_{10}M\rceil+0.5}]$, with upper limit $10M$ for a single positive value. Zeros remain zero. Steps reach the lower frame edge and zero regions leave no horizontal line. Two all-zero curves use a linear scale.
  - 2D and 3D sections show signed net doping $N_D-N_A$ ($\mathrm{cm}^{-3}$, positive n-type and negative p-type) over one pitch, with $x$ across and depth increasing downwards from zero. The 3D section uses the midpoint of the other lateral pitch. Lateral 2D devices (true `mesh.plugin`) use the $x$–$y$ plane with $y$ increasing upwards from zero. The symmetric `AsinhNorm` uses $m,M$ selected as above from absolute net concentrations. Its linear width is $10^{\lfloor\log_{10}m\rfloor-1}$ and limits are $\pm 10^{\lceil\log_{10}M\rceil}$. Ticks show zero and symmetric powers of ten starting at ten times the linear width. With all zeros the width and half-range are both 1 and only zero is labelled.
  - For a depth section, `front_implant_limit` uses the median net doping between 35% and 65% of the thickness as the bulk reference. It checks samples in the front half that differ by more than 10% of the reference magnitude. If any exist, all must lie strictly before 15% of the thickness and the first subsequent sample back in the bulk range must be at or before 15%. The full section then appears beside a `Front implants` view resampled from the front to 1.5 times the depth of that first bulk sample. Both panels share one colour scale. Rear implants do not affect the decision. Uniform doping and lateral sections retain one panel.

## References

- [1] S. M. Sze, K. K. Ng, *Physics of Semiconductor Devices*, 3rd ed., Wiley-Interscience (2007), doi:10.1002/0470068329
- [2] E. Tiesinga, P. J. Mohr, D. B. Newell, B. N. Taylor, “CODATA recommended values of the fundamental physical constants: 2018”, Rev. Mod. Phys. 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010
