# Figures (`supports/figures`)

Every figure drawn in RASER—regardless of which stage, experiment, or asset produces it, and whether drawn with matplotlib or ROOT—obtains its style and saves its files through `raser.supports.figures`.

## Formats

Each figure is saved in two copies:

- `.png`: 200 dpi, for documentation and quick inspection;
- `.pdf`: vector graphics, for detailed inspection and inclusion in papers.

Figures drawn with ROOT save an extra `.root` copy containing the canvas itself, which can be reopened in ROOT to adjust axis ranges or extract data. Geometry and track plots drawn off-screen by Geant4 are saved only as `.png`.

## Dimensions and Fonts

- A single panel has a nominal size of 6 × 4 inches (nominally 1200 × 800 pixels at 200 dpi; matplotlib saves with `bbox_inches="tight"`, so actual pixel dimensions vary slightly); a ROOT canvas is likewise 1200 × 800 pixels. When multiple panels are arranged side by side, each panel defaults to 6 × 4 inches and the full figure is scaled by rows and columns (tall outside legends may expand figure height).
- Sans-serif fonts: matplotlib uses the default DejaVu Sans, and ROOT uses Helvetica (font code 43, size in pixels). Axis titles are 12 pt; tick labels and legends are 10 pt.
- Regular figures carry no overall title; what a figure shows is described by its filename and the caption in the documentation; single-object `--draw` figures (such as device, mesh, material, and amplifier-chain plots) carry a title starting with the object name. When multiple panels are arranged side by side, each panel may have a one-line subtitle naming only the quantity distinguishing the panels, such as `CFD 30%`.
- Ticks point inward on all four sides; legends have no frame; ROOT does not draw statistics boxes.
- Two-dimensional distributions use the viridis colormap (`kViridis` in ROOT).

## Axes and Units

Axis titles are written in English as `Quantity [unit]`: the quantity name starts with a capital letter and uses full words; dimensionless quantities omit the brackets, such as `Charge collection efficiency`. The vertical axis of a histogram or other count is labeled `Events`, with integer ticks only, set by `events(axis)`; the ADC-code histogram `adc_code` counts samples per bin and labels its count axis `Samples` (see [Digitizer](../core/digitizer.md)). A count axis is always linear. An axis of a quantity that takes integers only, such as the number of an electrode, has integer ticks only, set by `integers(axis)`. The time axis of a single-event waveform is referred to the zero of time and does not move with the peak of one event or one electrode: the induced-current figures a node draws share one time axis, from the zero of time to the latest end of their currents, with the zero level drawn outside the record (see [Carrier drift and induced current](../core/current.md)); the sample figures `samples_<event>` of a node share one time window, the whole span of the records of the node (see [Digitizer](../core/digitizer.md#plot-output)).

Convert data to the units in the table below when plotting: first convert data to SI units (field solvers output length in cm, electric field in V/cm, and doping in cm⁻³, which must first be converted to m, V/m, and m⁻³), then divide by `UNIT[<unit>]`. Common multipliers such as `×10⁻⁹` must not appear on tick labels; quantities spanning several orders of magnitude (leakage current, doping concentration, trapping rate) use logarithmic axes.

| Quantity | Unit | Example axis title |
| --- | --- | --- |
| Single-event waveform time | ns | `Time [ns]` |
| Time difference, time resolution | ps | `CFD 30% - truth [ps]` |
| Induced current | μA | `Current [μA]` |
| Leakage current | A, log axis | `Leakage current [A]` |
| Bias voltage | V, absolute value | `Reverse bias [V]` |
| Amplifier output, digitized voltage | mV | `Amplitude [mV]` |
| Position or depth inside device | μm | `Depth [μm]` |
| Setup dimensions | mm | `x [mm]` |
| Electric field | kV/cm | `Electric field [kV/cm]` |
| Potential, weighting potential | V; weighting potential is dimensionless | `Weighting potential` |
| Weighting field | cm⁻¹ | `Weighting field [cm⁻¹]` |
| Doping concentration | cm⁻³, log axis | `Doping [cm⁻³]` |
| Trapping rate | s⁻¹, log axis | `Trapping rate [s⁻¹]` |
| Capacitance | pF | `Capacitance [pF]` |
| Charge | fC | `Charge [fC]` |
| Deposited energy | keV | `Deposited energy [keV]` |

Write μ as the Unicode character `μ`, and as `#mu` in ROOT.

## Colors

The same species or element uses the same color across all figures:

| Plotted quantity | Color |
| --- | --- |
| Electrons | Blue `#1f6fb4` |
| Holes | Red `#d1352b` |
| Electrons from avalanche multiplication | Light blue `#5bb6e8` |
| Holes from avalanche multiplication | Orange `#f08a3c` |
| Total (total current, total charge) | Black |
| Initial deposition point | Gray `#808080` |
| Reference lines such as thresholds and means | Black dashed |
| Boundaries inside the device | Gray thin dashed |
| Fit curve | Black solid |
| Histogram | Gray-blue `#6c8ebf` fill |

When plotting several curves of the same kind in one figure: ordered curves (such as scan-point bias voltages or CFD fractions) sample equidistantly from the viridis colormap; unordered curves (such as multiple devices or timing methods) take colors sequentially from the eight-color Okabe–Ito palette. ROOT uses the same colors, converted to ROOT color indices by `root_color`.

## Filenames

- Lowercase English words joined by `_` clearly stating what is plotted, such as `electric_field` and `drift_path`.
- Omit the device name, experiment name, and node ID: the node containing the figure already specifies them.
- Single-event figures append the event number after the figure name: `current_17` is the induced current of event 17. The event number matches `event` in the node's data file.
- Figures within the same node distinguished by bias voltage, electrode, etc. append the value with its unit or the index after the figure name: `electric_field_200V`, `current_17_electrode_2`. Numbers are written in shortest form: `200.0` is written `200`, `0.5` is written `0.5`, and negative numbers keep the minus sign: `electric_field_-200V`. Units keep their original letter case.

## Storage Locations

| Figure | Location |
| --- | --- |
| Stage figures | `plots/` inside the stage node: `<experiment>/nodes/<stage>/<node_id>/plots/` |
| Device field figures | `./<device>/field/nodes/<node_id>/plots/` (Gmsh mesh-asset pure-mesh figures at `./<device>/field/mesh/<M>/plots/mesh.{png,pdf}`) |
| Per-point statistical plots | `plots/` inside that point's `analysis` node |
| Cross-point trend plots | `<experiment>/analysis/plots/` |
| Front-end circuit schematic and impulse response (`--draw`) | `./afe/<chain>/plots/` (simulation nodes write under `nodes/readout/<node_id>/plots/`) |
| Curves of the material models (`raser model --draw <material>`) | `./model/<material>/plots/` (`node.json` stored in the fingerprinted node `./model/<material>/<M>/`) |
| Standalone `--draw` links | `raser field --draw` writes `<project>/field/mesh_check/plots/`, `raser device --draw` writes `<project>/device_draw/plots/`, and `raser deposit --draw` writes `deposit_vis/plots/` (each stores `node.json` in the fingerprinted node) |

Without a scan, open `<experiment>/<stage>/` directly, for example `trigger/plots/trigger_amplitude.png` or `analysis/result.json`. A scan puts each stage under `points/<point>/<stage>/`, for example `points/voltage_100/current/`. Only multiple jobs add `0/`, `1/` and so on under job-specific stages. Shared fields and point analyses have no job index. Slot names remain part of the stage name, as in `reconstruction.front1`. Without a scan, `analysis/` links to the point analysis. In a scan, each point has its own `points/<point>/analysis/`. Only experiments that aggregate several scan points publish a cross-point `analysis/` at the root, with the summary in `points.json` and trend figures in `plots/`. Standalone drawing commands publish relative symlinks and print public paths after drawing or reusing a node. Readout drawings use a link per figure inside `plots/`. Other standalone drawing nodes use a `plots/` directory link. Figures and `node.json` stay in the fingerprinted node.

## Figures per Stage

Beyond figures specific to individual experiments and applications, each stage draws the figures listed below. "Per-event" figures are drawn for the first `<stage>.plots` recorded events, with this option and its default value documented on each stage page; all other figures are drawn once per node. Figures specific to individual experiments and applications (`telescope`, `tct`, `bmos`, `cflm`, etc.) follow the same rules and are placed in the node of the stage they read and write. Every depth profile of field (`doping`, `potential`, `electric_field`, `trapping_rate`, `weighting_potential`, `weighting_field`) draws a vertical line at each boundary inside the device; a boundary is where the doping concentration changes by more than one order of magnitude between neighbouring mesh nodes, such as a PN junction or the interface of the high-resistivity layer and the substrate.

| Stage | Figure name | What is plotted | Count |
| --- | --- | --- | --- |
| field | `mesh`, `mesh_doping` | Mesh and nodal net-doping figures written automatically when building a 1D/2D/3D DEVSIM field node (1D draws no `mesh` and keeps `doping.{png,pdf}`; external TCAD `-ext` and `sde` skip `mesh_draw`); Gmsh mesh assets publish pure-mesh `field/mesh/<M>/plots/mesh.{png,pdf}`; `raser field --draw <device>` writes `<project>/field/mesh_check/plots/` | One per DEVSIM field node / one per Gmsh mesh asset or `mesh_check` node |
| field | `doping` | Doping concentration profile along depth | One per node |
| field | `iv` | Leakage current versus reverse bias | One per node |
| field | `cv` | Left: capacitance versus reverse bias; right: $1/C^2$ versus reverse bias | One per node |
| field | `electric_field_<V>V`, `potential_<V>V` | Electric field and potential profiles along depth; 2D and 3D devices add a transverse profile and a 2D slice | One per bias |
| field | `weighting_potential_<electrode>_<V>V`, `weighting_field_<electrode>_<V>V` | Weighting potential and weighting field profiles along depth; same for 2D and 3D devices | One per readout electrode and per bias with a weighting field solved |
| field | `trapping_rate_<V>V` | Electron and hole trapping rate profiles along depth | One per bias when irradiated |
| field | `device_circuit_<V>V` | Device-side equivalent circuit diagram and parameter provenance generated from actual SPICE netlist branches, symlinked to immutable circuit-fingerprinted `device_circuit_<V>V_<C[:12]>.{png,pdf}` (with `.json`); circuit-parameter changes on a reused field node create a new `<C[:12]>` artifact and update the symlink without changing the field fingerprint or clobbering prior figures (explicitly skipped for `direct_edep`, HEMT, `outer_edge_section`, partial resistive layers lacking `strips`/`pads`, and repeated-strip-row TCAD imports) | One per applicable bias once weighting capacitances and required undepleted-layer data are ready |
| deposit | `g4_geometry` | Geant4 setup geometry and tracks of the first `deposit.plots` recorded events, on a white background | One PNG per deposit node for a Geant4 source with `deposit.plots > 0` |
| deposit_vis | `g4_geometry` | Static layout diagram of the setup and source drawn from configuration alone: true-scale 3D oblique and `y-z` side views, `mm` axes, slots/objects/phantom/collimator/source position and emission direction arrow, legend and notes; starts no Geant4 and writes no deposit or emission file (for a Geant4 figure with recorded tracks, set `deposit.plots > 0` and run `raser deposit`) | `raser deposit --draw` writes `deposit_vis/plots/g4_geometry.png` |
| deposit | `deposited_energy` | Deposited energy distribution in the device across all events in this node (planned design, not yet generated by current code) | One per node (pending implementation) |
| current | `drift_path_<event>` | Top: 3D device boundaries and electron/hole drift trajectories; bottom: projection onto the $x$-$z$ plane | Per event |
| current | `current_<event>` | Induced currents of electrons, holes, avalanche-multiplied carriers, and total on the readout electrode; for multiple electrodes, one per electrode with `_electrode_<index>` appended | Per event |
| current | `charge_per_electrode_<event>` | Charge collected by each electrode in strip and pixel devices | Per event |
| current | `collected_charge` | Total collected charge distribution across all events in this node (planned design, not yet generated by current code) | One per node (pending implementation) |
| readout | `schematic`, `impulse_response`, `impulse_response_<safe_device_name>` (plus `network_layout`, and `network_schematic.png` when within schematic limits, for resistive-layer devices) | Schematics of the front-end amplifier chain and its $1\ \text{fC}$ impulse response (adding `impulse_response_<safe_device_name>.{png,pdf}` when the device carries capacitance, or bare-only `impulse_response.{png,pdf}` otherwise; special characters in the device name are encoded into a flat filename); written into `nodes/readout/<node_id>/plots/` during simulation, once per job for the positions that share chain, device and capacitance, into the node of the first of them (noted in `_job_cache`; the other positions keep no copy), using an existing standalone node first (0 extra `ngspice` solves on hit; on miss, 1 bare solve plus a 2nd solve only when capacitance is present), and into fingerprinted `./afe/<chain>/plots/` nodes by `raser readout --draw` (default `schematic`) or `--draw impulse\|impulse_response` | one per job and per identical chain, device and capacitance / one node per fingerprinted input |
| readout | `network_layout`, `network_waveforms`, `network_sharing`, `network_schematic` | `raser readout --draw network` draws the resistive-layer layout and waveforms, plus charge sharing for a scan and a schematic for a small network | One set per network node |
| digitizer | `samples_<event>` | Analog waveform overlaid with digitized samples | Per event |
| trigger | `trigger_amplitude` | Amplitude distributions of recorded and discarded events, with the trigger threshold drawn | One per node |
| reconstruction | `hitmap`, `hitmap_<position>` | 2D pixel hit-count distribution of single-cluster events $(\bar{x}_c, \bar{y}_c)$ on independent pixel devices (linear axes, linear color scale, equal scales of $x$ and $y$; `<position>` matching `[a-z0-9]+(?:_[a-z0-9]+)*` is kept verbatim, otherwise normalized to lowercase `_`-separated words with the first 6 lowercase hex digits of the original UTF-8 SHA-256) | One per independent pixel reconstruction node (with single-cluster events) |
| reconstruction | `features_<event>` | Rising-edge section of the digital waveform, annotated with baseline, amplitude, ToA on the threshold line, and the CFD time of each fraction in `reconstruction.fractions` (planned design, not yet generated by current code) | Per event (pending implementation) |
| analysis | `efficiency` | Charge collection efficiency distribution (labelled `Collected charge per pair` when any event value exceeds `1 + 10⁻⁶`), with a dashed line at the mean | One per scan point |
| analysis | `amplitude` | Amplitude distribution of recorded events, with a dashed line at the amplitude threshold | One per scan point |
| analysis | `time_difference` | Distribution and truncated-Gaussian fit of timestamp minus true time for each timing method, one panel per method | One per scan point |
| analysis | `resolution_of_fraction` | Time resolution versus CFD fraction | One per scan point |
| analysis | `pair_time_difference_dut_ref` | Time differences and the fitted curve in the final S+B window | One per DUT/reference timing point |
| analysis | `pixel_residual` | Cluster place minus truth of the one-cluster events of a device read out pixel by pixel, one panel for $x$ and one for $y$, with the truncated-Gaussian fit | One per scan point |
| analysis | `pixel_events`, `pixel_response`, `pixel_sharing` | By the pixel the truth lies in: the recorded events, the mean cluster amplitude and the mean shared fraction of the one-cluster events, one cell per pixel | One per scan point each |
| analysis | `drift_loss_depth` | A point with a step-by-step drift record: the carriers of each group lost in each depth bin, the vertical axis naming the kind of loss | One per scan point, drawn when there is a record and a loss |
| analysis | `trend` | Left: charge collection efficiency (labelled `Collected charge per pair` when any scan-point mean exceeds `1 + 10⁻⁶`) versus scan quantity; right: time resolution of each `CFD*` channel versus scan quantity | One per experiment, drawn when scanning a single numeric quantity |

## Usage

```python
from raser.supports import figures

figure, axis = figures.new()                       # Single panel, 6 × 4 inches, style already configured
axis.step(time / figures.UNIT["ns"], current / figures.UNIT["uA"], color=figures.ELECTRON, label="electrons")
axis.set_xlabel(figures.label("Time", "ns"))       # "Time [ns]"
axis.set_ylabel(figures.label("Current", "uA"))    # "Current [μA]"
figures.save(figure, folder, "current", 17)        # folder/current_17.png, current_17.pdf
```

When plotting with ROOT, `ROOT` comes from `raser.supports.root`. In this module only `canvas` and `root_color` use ROOT; `new`, `save` and the rest of the matplotlib side do not load it:

```python
from raser.supports.root import ROOT

graph = ROOT.TGraph(len(depth), depth, charge)
canvas = figures.canvas()                          # 1200 × 800 pixels, gStyle already configured
graph.SetLineColor(figures.root_color(figures.HOLE))
graph.GetXaxis().SetTitle(figures.label("Depth", "um", root=True))   # "Depth [#mum]"
figures.save_canvas(canvas, folder, "charge_depth", 17)   # charge_depth_17.png, .pdf, .root
```

| Name | Purpose |
| --- | --- |
| `new(rows=1, columns=1)` | Creates a new matplotlib figure, 6 × 4 inches per panel, returning the figure and axes (or an array of axes when multiple panels) |
| `canvas(columns=1, rows=1)` | Puts ROOT in batch mode, creates a new ROOT canvas, 1200 × 800 pixels per panel, and configures `gStyle` |
| `save(figure, folder, name, *suffixes)` | Saves `<name>.png` and `<name>.pdf` and returns the `.png` path; creates `folder` if it does not exist; exits with an error before making it when `folder` or a file to be written lies, by its real path, in the built-in templates (`refuse_in_templates`, see [Common Infrastructure](README.md)) |
| `save_canvas(canvas, folder, name, *suffixes)` | Saves `.png`, `.pdf`, and `.root` copies and returns the `.png` path |
| `file_name(name, *suffixes)` | Builds the filename without extension according to the rules above. Suffixes may be numbers, lowercase words, or `(value, unit)` pairs: `file_name("electric_field", (200.0, "V"))` yields `electric_field_200V`, and `file_name("current", 17, "electrode", 2)` yields `current_17_electrode_2` |
| `label(quantity, unit=None, root=False)` | Builds an axis title: `label("Depth", "um")` yields `Depth [μm]`; omits the unit brackets when no unit is given |
| `events(axis, which="y")` | Sets the title of a count axis to `Events`, linear, with integer ticks only |
| `integers(axis, which="x")` | Gives the axis integer ticks only |
| `signal_window(time, values)` | Returns the part `(start, end)` of a waveform where the signal is, in the unit of `time`: from the first to the last time at which the magnitude exceeds 1% of the peak, with 20% of that length added on each side, inside the range of `time`; the whole range for a waveform that is zero throughout |
| `UNIT` | Conversion factors from units to SI, e.g., `UNIT["ns"] == 1e-9`; divide SI data by this factor when plotting. Keys cover all units in the unit table above, written in ASCII: `ns`, `ps`, `uA`, `A`, `V`, `mV`, `um`, `mm`, `kV/cm`, `cm-1`, `cm-3`, `s-1`, `pF`, `fC`, `keV` |
| `ELECTRON`, `HOLE`, `GAIN_ELECTRON`, `GAIN_HOLE`, `TOTAL`, `DEPOSIT`, `HISTOGRAM` | Colors from the color table above |
| `series(count, ordered)` | Colors for several curves of the same kind in one figure: equidistantly sampled from viridis when `ordered=True`, otherwise sequentially from Okabe–Ito |
| `root_color(color)` | Converts a color above to a ROOT color index |

On error:

- If the figure name or a suffix word contains uppercase letters, spaces, or symbols other than `_`, `file_name` raises `ValueError: figure name must be lowercase words joined by _: <name>`;
- If the unit is not in `UNIT`, `label` raises `ValueError: unknown unit: <unit>`.
