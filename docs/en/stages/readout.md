# Electronics Readout Stage (`stages/readout`)

`src/raser/stages/readout.py` is the 4th stage, `readout`, of the eight-stage simulation chain, dispatched by `raser readout` (short alias `raser rdo`) or by benchmark and application experiment commands. It consumes electrode induced currents from the [Carrier Transport and Induced Current Stage (`stages/current`)](current.md) node and device circuit parameters supplied by the [Field Solving Stage (`stages/field`)](field.md) field node under `<device_project>/field/nodes/<node_id>/`. This stage calls [Field Solving and Loading (`core/field`)](../core/field.md) to assemble the device equivalent circuit, and calls [Electronics Readout (`core/readout`)](../core/readout.md) to load the front-end amplifier chain, determine the pulse edge direction of each output channel, solve the transient output voltage waveform for every event, superpose circuit thermal noise, and write the waveforms into its own node `nodes/readout/<node_id>/`. The output waveforms are passed downstream to the [Digitization Stage (`stages/digitizer`)](digitizer.md) to be converted into digital waveforms via oscilloscope or digitizer-board sampling and quantization.

Ordinary devices use `electrode_names`. Multi-row devices use `channel_names` to preserve row and strip indices from the current file. Interstrip capacitances scale by nominal length within a row. A row end and the next row start belong to separate rows.

## Behavior

### Device Equivalent Circuit and Front-End Waveforms

The assembled device and front end select the solver automatically. With `Termination50` alone or following `ABCStar`, `BroadBandCividec`, `Gali52` or `ChargeSensitiveCremat`, single channels, strip rows and resistive RC networks can use SciPy modified nodal analysis (MNA). Transients use time-domain Radau IIA integration with FFT convolution or a shifted impulse response for circuits without cables, substeps for lossless transmission-line delay and reflection, and Bergeron traveling-wave relaxation across partitioned sub-blocks for lossy inline cables (using `ngspice` for nonlinear sub-blocks and SciPy MNA for linear sub-blocks). Thermal noise spectra and port admittances use frequency-domain solves. Circuits with nonlinear models such as `SantaCruz` and those outside the [linear solver limits](../core/readout.md) use `ngspice` and give installation instructions when it is missing.

`readout.small_signal` is an optional boolean. Omitting it or setting it to `false` keeps the per-event transient solve. With `true`, the program computes impulse responses around the DC operating point for batched convolution. Both modes select the solver from the circuit. Convolution is mathematically exact for linear time-invariant circuits. The BJT and ESD diodes in `SantaCruz` require `ngspice` for either transients or probes. Convolution then approximates small signals only. Large pulses may show nonlinear deviations. The program never switches modes automatically. See [electronics readout](../core/readout.md) for the calculation.

For supported circuits such as `ABCStar+Termination50`, the amplifier stages and final load use `temperature` (K) from the device file of each slot for resistor thermal noise by default. This approximates the front end and sensor as being at the same temperature. To specify a separate temperature, set `amplifier_temperature_K` in the `readout` section of `config.json`. Use `300.15` to restore the previous front-end noise reference (27 °C) or `[243.15, 300.15]` to scan two temperatures. This parameter accepts only values shared by all slots. For chains containing `SantaCruz`, omit the setting to keep the original circuit temperature throughout the chain.

Each noisy resistor uses the front-end temperature plus its original `dtemp`. Both the front-end temperature and the resulting absolute temperature must be finite and positive. Changing the front-end setting affects thermal noise and the corresponding ENC. Device resistors still use the sensor temperature. The noiseless pulse and gain stay fixed. See [Electronic readout](../core/readout.md).

Omitting `small_signal` or `amplifier_temperature_K` leaves that key out of the readout node settings. Explicit values enter the node fingerprint. For supported circuits, setting the front-end temperature to the sensor temperature gives the same results as omission for the same other inputs and noise seed. The two configurations share upstream currents and store separate readout and downstream results. Restoring a configuration allows reuse. A temperature scan includes the scan value in the readout seed derivation, so noise samples can differ.

This stage feeds the induced currents of each electrode into the device equivalent circuit and the front-end amplifier chain specified by `amplifier`, computes the voltage waveforms of each output channel for every event along with the device circuit parameter record and pulse edge directions (`"rising"` or `"falling"`), and writes them into the waveform file. `readout` has its own seed, derived from the job's seed (see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md#seeds)), controlling thermal noise sampling, which enters this stage's node fingerprint just like the seeds of `deposit` and `current`; only seeded runs draw and superpose independent time-domain thermal noise for each stored channel. For each event, only output channels whose maximum absolute voltage swing is at least `1e-3` times the event's largest channel swing are stored; events with no nonzero induced current store `0` channels. Readout uses the relative times of the deposited energy; collimated replay preserves the time differences between particles from the same decay, and the source emission probability enters rate calculations while leaving individual waveform amplitudes unchanged.

For example, running a two-bias scan on `HPK-Si-PiN` (`"voltage": [100, 200]` in `field` of `config.json`, e.g., on a project copied with `raser new --from HPK-Si-PiN ./my-PiN`):

```bash
raser signal my-PiN -s 2 --seed 1
```

When `HPK-Si-PiN` is not present in the current folder, the command first copies the built-in template `HPK-Si-PiN` into `./HPK-Si-PiN/`, and the experiment folder is `./HPK-Si-PiN/signal`. `HPK-Si-PiN` is a standard single-electrode planar device using the weighting-field capacitance at `200 V` (about `3.60790 pF` in this example). At the `voltage_200` point using the example amplifier chain `SantaCruz+Gali52+Termination50`, inside the node pointed to by `points/voltage_200/readout/0`, job `0`'s `readout.h5` attributes (`attrs`) are:

- `dt = 5e-12` (in `s`)
- `pre_window = 1.5e-08` (in `s`)
- `electrodes = ['top']`
- `pulse_edge = ['falling']`
- `device_circuit = '{"junction_capacitance": {"farad": {"top": 3.6078997035238106e-12}, "from": "field"}, "between_electrodes": null, "bias_resistance": null, "coupling_capacitance": null, "metal_resistance": null, "between_ports": null, "undepleted_layer": null}'`

The datasets (`datasets`) are:

| Dataset name | Example shape | Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `event` | `(200,)` | `int64` | None | Geant4 event ID of each recorded event |
| `t0` | `(200,)` | `float64` | `s` | Left edge time of the first time bin |
| `count` | `(200,)` | `int64` | bins | Number of waveform sample points per event |
| `stored` | `(200,)` | `int64` | electrodes | Number of electrodes with stored waveforms in each event |
| `index` | `(196,)` | `int64` | None | Indices of stored electrodes in `electrodes` |
| `voltage` | `(245196,)` | `float64` | `V` | Bin-center output voltage concatenated sequentially across events and stored electrodes |

In `device_circuit`, `undepleted_layer` is `null`, indicating that the device is fully depleted at `200 V`. `pulse_edge` is `['falling']` because the `top` electrode is biased at `+200 V` to collect electrons, and the two cascaded amplifier stages have non-inverting net polarity, so the output pulse goes downward. Among the `200` recorded events, `index` has length `196`, meaning `4` events had zero induced current on the `top` electrode (`stored = 0`), while the waveforms of the remaining `196` events are concatenated sequentially in `voltage`.

### Running Up to the Readout Stage with Upstream Nodes Shared Across Points

`raser readout` (or `raser rdo`) runs up through `readout` on the experiment in the current folder or at the given path, computing any missing `field`, `deposit`, and `current` nodes first:

```bash
raser readout [path]
raser rdo [path]
```

The amplifier chain is read only by `readout`. Adding a scan over two amplifier chains in `./my-PiN/signal/config.json` (`"amplifier": ["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]` alongside `"voltage": [100, 200]` in `field`):

```bash
raser rdo ./my-PiN/signal -s 2 --seed 1
```

Because `deposit` reads neither `field.voltage` nor `readout.amplifier`, all four points share `2` `deposit` nodes (one per job index, computed once); `current` reads `field` and therefore has `2` jobs per bias (`4` nodes in total), with unchanged fingerprints reused directly across both amplifier chains; `readout` has two biases times two chains with $2$ jobs per point ($8$ nodes in total), of which the $4$ for `SantaCruz+Gali52+Termination50` are already computed, so only the $4$ for `BroadBandCividec+Termination50` are newly computed. Downstream `digitizer`, `trigger`, and `reconstruction` read `readout`'s node ID and therefore also have $8$ nodes each; `analysis` has one node per scan point, for $4$ in total. Nodes are append-only, so reverting the chain in `config.json` points the view back to the original node. When the code version differs from the one recorded in the node, only a notice is printed and the result is still reused. Each node is locked individually, and a partially written node carries the `.part` suffix. See [Slices and Reruns](../lifecycle/slices.md) for node and reuse rules.

### Upstream Zero-Event Jobs and Empty Multi-Position Currents

When upstream `deposit` records `0` valid events in a job, `readout` skips that job accordingly. In a multi-position experiment, when a position has no deposit steps—and hence no current file—in a job, that position directly records `0` events while other positions in the same job run normally.

### Drawing Schematics and Impulse Responses

`raser readout --draw [<experiment folder>]` draws the static schematic of each part of the amplifier chain by default (equivalent to `--draw schematic`) and needs no `ngspice`. `raser readout --draw impulse [<experiment folder>]` (alias `--draw impulse_response`) draws the deterministic output voltage of the chain for a $1\ \text{fC}$ impulse. The circuit selects SciPy MNA or `ngspice` as described above. The first time bin is set non-zero so `spice.solve`'s bin-centre PWL current source injects a symmetric triangular current pulse of $20\ \text{ps}$ base width, $100\ \mu\text{A}$ peak, and $1\ \text{fC}$ area into the input of the chain, with bins of $10\ \text{ps}$, $2000$ of them by default (extended automatically by the maximum inline cable propagation delay when inline cables are present), without noise. Schematics and impulse responses have separate node modes (`schematic` and `impulse_response`). The chain is the `readout.amplifier` of the `config.json` of the experiment folder (either a single chain-name string or a single-valued element-override object, where a `null` element value keeps the component default after checking the stage and element address; a list of chains or a multi-valued element scan exits with an error instead of taking the first entry); without it the command stops with an error. An omitted experiment folder is taken as by the other stage commands (see [Command-Line Interface](../cli.md)). Figures are written into fingerprinted nodes under `./afe/<chain>/nodes/<node_id>/plots/` of the calling folder alongside `node.json` (while written, the writer's own `<node_id>.<process>_<random>.part`, finalized atomically via `lifecycle/nodes.py` `node_of`, `lock`, `start`, and `finish`; for chains with or without inline cables, all configuration, topology, and schematic layout-hint checks run before locking on one in-memory `.cir` byte snapshot so failures leave no `.lock`/`.part` and existing nodes stay untouched, and subsequent rendering and solving use that same snapshot without re-reading disk). For `--draw schematic` (the default), the node fingerprint covers the SHA-256 digests of the `.cir` file bytes in the chain and the resolved subcircuit definitions after applying any `readout.amplifier.<stage>.<element>` overrides (a single loadless two-port stage such as `"SantaCruz"` is allowed only for single-component `--draw schematic`, including valid `null` or numeric overrides on that component; multi-part chains always enforce strict two-port stages followed by a one-port load), writing `schematic.png` and `.pdf`. For `--draw impulse_response` (or `--draw impulse`), the fingerprint additionally includes the resolved device name (`Detector.det_name`), device junction capacitance (`Detector.capacitance`, taken from `capacitance_pF` in the device file when given and otherwise estimated by the parallel-plate formula; see [core/device.md](../core/device.md); `null` when `det_model` contains `3d` case-insensitively and no `capacitance_pF` is given), and `bare_pf`, `dt`, `bins`, and `charge`; one call runs two circuit solves (bare $0.001\ \text{pF}$ plus loaded device, or one bare solve when capacitance is `null`), writing `impulse_response.png`/`.pdf` (bare curve only) and, when a device is present, `impulse_response_<safe_device>.png`/`.pdf` (keeping the original `det_name` in the legend while sanitizing path separators into a single flat filename inside `plots/`; adds the device curve when capacitance is non-`null` and draws only the bare curve when capacitance is `null`). Changing any element override, `.cir` file content, device, or capacitance forks a new node ID without overwriting existing figures; rerunning with identical inputs reuses the node directly; if a recorded node is missing any expected figure, all figures are atomically redrawn into `plots.part/` and swapped via `plots.old/` with the same recovery mechanism as `--draw network`.

`./afe/<chain>/plots/` is a real directory. After drawing, repair or reuse, the command publishes each figure as a relative symlink to its node file and prints the public paths. `schematic.{png,pdf}`, `impulse_response.{png,pdf}` and each device's `impulse_response_<safe_device_name>.{png,pdf}` remain available together. Each matching link is replaced atomically. Other names stay in place. Changing devices updates the unloaded response while keeping the previous device's own figures accessible. The original nodes remain reusable.

`--draw network` publishes files the same way in `<project>/network/plots/`. A single point updates the layout, waveforms and applicable schematic while keeping `network_sharing.{png,pdf}` from the last scan. An older `plots` symlink to a drawing node is converted to individual file links. If the directory contains regular files or unrelated entries, the command reports the conflict and preserves them.

Multi-part schematics connect adjacent ports. The current source and parallel capacitor represent a single-channel input without specifying the capacitance or replacing a distributed resistive network. The `schematic` drawing node includes `layout: connected` in its inputs so it cannot reuse a disconnected drawing.

A device with a resistive layer (its file has `resistive_layer`) has one more object, `network`: `raser readout --draw network [path]` solves only the device circuit and the amplifier chain of `readout.amplifier`, and reads no result of `deposit` or `current`. The impulse falls on a point of the device, given by its geometric coordinates $(x, y)$ in $\mu\text{m}$, in the coordinates of `current` ($0 \le x \le l_x$, $0 \le y \le l_y$); a device with strips takes $x$ alone. A charge of $1\ \text{fC}$ is injected at this point as a rectangular current pulse in the first time bin, shared linearly among the netlist nodes of the neighbouring RC nodes by its distances to their centres; the bins are $10\ \text{ps}$ wide and there are $2000$ of them by default (extended automatically by the maximum inline cable propagation delay across outputs when inline cables are present); the sheet resistance is `readout.sheet_resistance`, or that of the device file when it is not given. With `--at <x>,<y>` the impulse falls on that point, and `network_waveforms.png` shows the output waveform of every read-out electrode (strip or pad); without it the point is scanned along $x$ in steps of one RC node width on the middle line of the device ($y = l_y/2$), `network_waveforms.png` shows the waveforms for the point in the middle of the scan, and `network_sharing.png` is drawn as well: the waveform amplitude and the waveform integral of every read-out electrode against the $x$ of the impulse. Both cases draw `network_layout.png`: the device frame, the RC cell grid, the read-out strips or pads and the grounded contacts in their real physical coordinates ($\mu\text{m}$), with the sheet resistance, coupling dielectric and grid noted in 10 pt text below the side legend (no figure title, per [Figures](../supports/figures.md)); read-out labels have a white backing box, point mode shifts the label clear of the impulse star, and scan mode draws the midline scan path. Both cases also draw `network_schematic.png`: the circuit of the network of the device, labelling every real output port by its actual name (such as `pad1`, `pad2`, `pad3`, instead of generic two-port `in`/`out`) and the element values, with three-grid-step spacing on horizontal and vertical branches for the two-line value labels; when the RC node or element count exceeds its limit, one `INFO` line is printed and this figure is skipped, leaving `network_layout.png`.

`--draw` accepts an omitted mode (default `schematic`, the static front-end schematic that needs no `ngspice`), `schematic`, `impulse` (equivalent to `impulse_response`, using the selected solver for the deterministic $1\ \text{fC}$ impulse response), and `network`; `raser readout --draw <experiment folder>` draws the schematic directly and `raser readout --draw impulse <experiment folder>` draws the impulse response; `--at` is used with `--draw network` alone; simulation-chain run options (`-b/--batch`, `--dry-run`, `-t/--test`, `-s/--jobs`, `--seed`, `-mem`) are refused rather than silently ignored. The impulse point is one or two finite floats, and more than two numbers, an empty value, `NaN` or `Inf` are refused; a point off the RC cells raises the error of `shares`, which names the coordinate and the range of the array. The `config.json` of an experiment folder gives the device and `readout.amplifier` (including element overrides inside a dict `readout.amplifier`; `field.device` overrides are refused), and the command line overrides them with `--set field.voltage=...`, `--set field.irradiation_flux=...`, `--set field.mode=...`, `--set readout.amplifier=...`, `--set readout.amplifier.<stage>.<element>=...` and `--set readout.sheet_resistance=...`; a device name, a project folder with a `device.json`, or a standalone device JSON target reads `<device project>/signal/config.json`, and without it the amplifier chain is given with `--set readout.amplifier=<chain>`; a project folder with a `signal/config.json` and no `device.json` (such as a project that `raser new --from Virtual-HEPHY-SiC-AC-LGAD` copies) is read as its `signal` experiment folder, giving the same device, amplifier chain, and project as the `signal` subfolder itself. A `workflow` in the `config.json` of an experiment folder (default `"signal"`) that is not a registered workflow is refused, as `raser readout <experiment folder>` refuses it; when a project folder is read as its `signal` experiment, a project derived from that `workflow` other than the project folder itself is refused too, so a node is never written outside the project folder. Experiment folders resolve their project identically to the main chain (the parent above the workflow path for tests, and the experiment folder itself for applications and standalone folders) and write products under `<project>/network/<node>/`, while looking up the field under the main chain's shared-field project rules (an application reads the shared field from the device project of the resolved device's `det_name`); a later run with the same settings reuses the node when it holds `network.h5` and every figure its mode draws under `plots/` (the `.png` and `.pdf` of `network_layout`, `network_waveforms`, and in a scan `network_sharing`, plus `network_schematic.png` when the circuit is within the schematic limits); when any is missing, all figures are drawn from `network.h5` into `plots.part/`, checked to be complete, and only then the old `plots/` is moved to `plots.old/`, `plots.part/` becomes `plots/`, and `plots.old/` is removed. A failed drawing or check leaves the old `plots/` as it was; a failed swap moves `plots.old/` back to `plots/`; on the next run, before the node is judged for reuse, a `plots.old/` left by an interrupted run is moved back when `plots/` is gone and removed otherwise, and a leftover `plots.part/` is removed; a node whose figures are then complete is reused without drawing them again; a recorded node missing `network.h5` raises `FileNotFoundError` and keeps its existing directory and figures rather than removing the node.

## Rules

### Built-in Constants

| Constant name | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| `STAGES["readout"]` | `("rdo", "the waveforms of the electronics, after all before them", ...)` | None | `src/raser/stages/stage_commands.py`: short alias, help string, and argument-mounting functions for `raser readout` |
| `PART_EDGE` | `1e-3` | dimensionless | `src/raser/core/readout/job.py`: relative maximum voltage-swing threshold used by `write_waveforms` to decide which output channels to save and to determine convergence of local strip-row circuit expansion |
| `MAX_SCHEMATIC_1D_NODES`, `MAX_SCHEMATIC_2D_NODES`, `MAX_SCHEMATIC_ELEMENTS` | `40`, `16`, `80` | count | `src/raser/core/readout/draw_network.py`: upper limits of the RC nodes (a strip row, a grid) and elements of a network whose `network_schematic.png` is drawn; past them one `INFO` line is printed and the figure is skipped |

### Parsing and Launching Stage Commands (`stage_commands.run`)

`stage_commands.py` lists the run options excluded by `field --draw` and `readout --draw network` separately and shares the predicates for options common to both.

1. **Mount arguments (`register`)**: Register `readout` (alias `rdo`), mount shared run parameters and this stage's command options (settings for upstream stages live in their own sections; see [Field Solving Stage (`stages/field`)](field.md), [Energy Deposition Stage (`stages/deposit`)](deposit.md), and [Carrier Transport and Induced Current Stage (`stages/current`)](current.md)), and set the execution entry point to `partial(run, "readout")`.
2. **Resolve experiment**: Read `config.json` in the experiment folder to identify its experiment class.
3. **Validate stage**: If the experiment class does not include the `readout` stage, exit with:

   ```text
   <folder>: the experiment <workflow> has no readout slice; its slices: <names>
   ```

4. **Launch**: Set the cutoff stage to `readout`, enter the project context of the experiment, change into the experiment folder to run, and restore the original directory afterward. When the experiment folder contains `config.json`, the target argument on the command line is rewritten to an absolute path so that cluster jobs rerunning the original command from the experiment folder can locate it.

If the device field is not ready when a job starts, the job raises:

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

Follow the message to run `raser field <det_name>` first, then rerun.

### Readout Calculation (`readout.waveforms`)

1. **Check the settings, the device and the position**. `small_signal` must be a boolean and an explicit `amplifier_temperature_K` must be a finite positive number, otherwise the stage raises `ValueError`. When a device definition is supplied, call `signal_device` first. Devices with `direct_edep: true` raise `ValueError` with the device name and `direct_edep`. If the specified position has no current file, the stage still performs the temperature checks in step 4 when given a device or an explicit temperature, then returns `{"events": 0}`.
2. **Construct electrode names**:
   - `electrodes = channel_names(my_d)`; see [Carrier Drift and Induced Current (`core/current`)](../core/current.md) for naming rules.
   - `part_of = None`, `sheet_ohm = kwargs.get("sheet_resistance")`.
3. **Assemble the device equivalent circuit**:
   - **Device file contains `resistive_layer` (resistive-layer device)**:
     1. Select `build = device_grid` (2D resistive mesh) if `my_d.is_pixel` is true, else `build = device_row` (1D resistive row).
     2. The field folder at the bias is taken as in steps 1 and 2 of a regular device below, `row, solved_f, undepleted = field_circuit(...)` (`row` is `None` for a device with a resistive layer); `circuit, values = build(my_d, electrodes, solved_f, sheet_ohm=sheet_ohm, solved_undepleted=undepleted)`: the sheet resistance is selected in order from `sheet_ohm` when not `None` (source `"chosen"`) → `resistive_layer["sheet_resistance"]` (`"device file"`) → estimation from aluminum-implanted layer parameters (`"implanted layer"`); the RC node capacitance is selected in order from `capacitance_pF` (`"device file"`) → the capacitance the field solved at the bias times the part of the device area one RC node takes, $p_x p_y / (l_x l_y)$ ($p_x / l_x$ for a resistive row; `"field"`) → the parallel-plate estimate of the device (`"parallel plate"`); where the device is not fully depleted at the bias, the capacitances and the current sources of the RC nodes go to one common undepleted node, from which the resistance and the capacitance of the undepleted layer of the whole device go to ground (see "Device circuit parameters" in [device field](../core/field.md)).

        When the device file writes a top-level `bias_resistance_ohm`, `coupling_capacitance_pF` or `metal_resistance_ohm_per_cm` (not `null`) besides `resistive_layer`, `build` raises (`<keys>` are the keys written, separated by commas)

        ```text
        ValueError: <det_name> writes <keys> with resistive_layer; the coupling of a resistive layer is resistive_layer.coupling and its contacts to ground are resistive_layer.grounded
        ```

        Remove the top-level keys: write the coupling in `resistive_layer.coupling` and the grounding in `resistive_layer.grounded`.
   - **`sheet_ohm` supplied for a device without a resistive layer**: raises

     ```text
     ValueError: <det_name> has no resistive layer to give a sheet resistance of <sheet_ohm> Ohm
     ```

     Remove the setting or scan for `readout.sheet_resistance` and rerun.
   - **Standard device**:
     1. **Irradiation fluence**: Take `my_d.irradiation_flux` ($\text{cm}^{-2}$); if `field.irradiation_flux` is not `null`, use `float(irradiation_flux)` instead.
     2. **Locate the field (`folder_of(kwargs)`)**: Take the node of the field ready for this run at its bias, irradiation fluence, and `field.mode`, and call it `folder`; when there is none, raise

        ```text
        FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
        ```

        The conditions a field is ready under, its node naming, and its completion are in [Field Solving Stage (`stages/field`)](field.md).
     3. **Read circuit parameters from the field (`row, solved_f, undepleted = field_circuit(folder, my_d)`)**:
        - When `my_d.is_strip and len(my_d.read_out_contact) == 1 and my_d.read_ele_num > 1 and "resistive_layer" not in my_d.device_dict` (a periodic row of strips with a single repeated readout contact): read `weightingfield/<electrode>/Capacitance_<bias>V.json` as `row` and set `solved_f = None`. If missing, raises:

          ```text
          FileNotFoundError: the field in <folder> has no capacitances between the strips of <det_name> at <voltage> V: <path> is missing, and the readout of a row of strips needs it. A field solved by raser stores it with its weighting field: `raser field <det_name> -wf`. A field imported from TCAD (-ext) does not store inter-strip row couplings, so a repeated strip row from an imported field cannot be read out
          ```

          This file is written alongside DEVSIM weighting fields; run `raser field <det_name> -bias <voltage> --mode <mode> -wf` to solve the weighting field with DEVSIM. A file without `neighbours_coupled` (a field imported from TCAD stitches no row and stores no inter-strip capacitances) raises `ValueError`.
        - When `row is None`: `solved_f = weighting_capacitance(folder, my_d)`, for every readout electrode `total * area_factor` ($\text{F}$) of `weightingfield/<electrode>/Capacitance_<bias>V.json`, a file that fields solved by DEVSIM and fields imported from TCAD both have; a device with a `resistive_layer` takes the one value of `resistive_layer.contact`. `solved_f = None` when the device file gives `capacitance_pF`; a missing file raises `ValueError` when the node lists that bias in `solved.weighting`, and gives `solved_f = None` when it does not; a `unit` in the file that does not match the dimension of the mesh raises `ValueError`.
        - A device whose axes include `z` takes the undepleted layer: `undepleted_layer_of(my_d)` first checks the pair of keys `undepleted_resistance_ohm` and `undepleted_capacitance_pF` in the device file, and one alone raises `ValueError`; when the pair is given, `undepleted = None` and the circuit is assembled with the pair of the device file, the undepleted bulk of the field is not read, and its absence is no error. Otherwise `solved_undepleted(Path(folder), my_d.voltage, undepleted_area_cm2(my_d))` reads `bias_file_name(voltage, ".undepleted.json")`: float format, e.g. `-100.0V.undepleted.json`, and `0.0V.undepleted.json` for a zero bias, $-0.0$ included. If the bias is not recorded in `solved.undepleted` of the node, raises:

          ```text
          FileNotFoundError: the field in <folder> has no undepleted bulk at <voltage> V (solved at: <solved>): give <det_name> both undepleted_resistance_ohm and undepleted_capacitance_pF, or make the field again in a fresh node: while this node holds the potential at this bias, the original command does not make its undepleted bulk again (it prints already solved once every requested subtask is done; a TCAD node takes its original import arguments), so first move this folder out of field/nodes/ to keep it (renamed in place, it can still be matched as the old node), then run `raser field <det_name> -bias <voltage>` for a DEVSIM field, or import the original TDR file again for a TCAD field (...)
          ```

          A bias that is recorded but whose file is missing raises `FileNotFoundError: the field in <folder> records an undepleted bulk at <voltage> V, but <V>V.undepleted.json is missing: ...`, with the same remedies. While the original node has the potential recorded at that bias, running the original command does not make the undepleted bulk again; if every requested subtask is done, it prints `already solved` (a TCAD node takes its original import arguments). Keep the old node folder by moving it out of `field/nodes/` (renamed in place, it can still be matched as the old node) before solving again or importing the original TDR file again.

     4. **Assemble circuit (`circuit, values = device_circuit(my_d, electrodes, solved_f, row=row, solved_undepleted=undepleted)`)**:
        - Reads `bias_resistance_ohm` ($\Omega$), `coupling_capacitance_pF * 1e-12` ($\text{F}$) and the optional `metal_resistance_ohm_per_cm` ($\Omega/\text{cm}$) from the device file. If a dielectric separates the strip metal from the silicon in `cross_section` and the file omits the coupling capacitance, the circuit multiplies `metal.coupling` from the field solution by the strip length in cm to obtain the coupling capacitance per strip in F. A coupling capacitance without bias resistance raises:

          ```text
          ValueError: A coupling capacitance needs a bias resistance: without it the electrode has no DC potential
          ```

          Add `bias_resistance_ohm` to the device file.
        - Undepleted-layer parameters `undepleted_layer_of(my_d, undepleted)`: if the device file supplies only one of `undepleted_resistance_ohm` and `undepleted_capacitance_pF`, raises:

          ```text
          ValueError: <det_name> gives <key> alone: the undepleted layer has both undepleted_resistance_ohm and undepleted_capacitance_pF
          ```

          Uses the device file values (source `"device file"`) when both are given, otherwise uses `undepleted` from the field (`"field"`).
        - Junction capacitance `junction_capacitance` is selected in order from device file `capacitance_pF * 1e-12` (`"device file"`) → field capacitance (when `row is None`, the value of each readout electrode in `solved_f`, which all repeated electrodes take when a single one is listed; else `float(row["total"]) * float(my_d.l_y) * 1e-4`, source `"field"`) → parallel-plate estimate `my_d.capacitance * 1e-12` (`"parallel plate"`). If none of the three is available, raises:

          ```text
          ValueError: <det_name> has no capacitance: its device file gives none, its field was not asked for one, and the device has no estimate
          ```

          Add `capacitance_pF` to the device file, or pass `-cv` to `raser field` to solve capacitance.
        - When `row` is not `None`, requires `row["unit"] == "F/cm"`, otherwise raises `ValueError: The capacitances of the row are in <unit>`. Once verified, scales nearest-neighbor inter-strip capacitances by strip length `l_y * 1e-4` ($\text{cm}$), assembles `row_of_electrodes`, and defines `part_of(hit, margin) = part_of_row(my_d, electrodes, hit, margin, solved_f, row)`.
4. **Amplifier chain and pulse edge directions**:
   - When preparing node inputs, the lifecycle calls `READERS["afe"]` (`read_afe`), which splits `amplifier` on `"+"` (writing `files["afe__<position>"]` for per-position `readout.<position>.amplifier`), locates each non-cable `afe/<part>.cir` in component roots (project `components/afe/` first, then `RASER_COMPONENT_PATH`, then built-in `afe/`; see [Front-End Readout Circuit Components (`components/readout`)](../components/readout.md)), and records the SHA-256 digest of each `.cir` file's byte stream in `"sha256"` alongside parsed `"stages"` and `"load"`; for inline `cable` sections (`cable`, `cable_2`, etc. in appearance order), it also loads `afe/<model>.json` via `read_cable_snapshot` and embeds each section's full component snapshot (including JSON file byte `"sha256"` and data-sheet keys) and `"length_m"` under `stages.<cable_stage>`, storing everything in `files["afe"]` or `files["afe__<position>"]` (without filesystem paths). When `config.json` or overrides supply `<stage>.<element>` through the `readout.amplifier` (or `readout.<position>.amplifier`) slot, the lifecycle reads or updates the unique SI value of that element (the final load accepts its `.cir` stem or `"load"`) via `ACCESSORS["afe"]` (`afe_element_value` / `set_afe_element_value`), so the modified `"stages"` / `"load"` directly enter the `readout` node fingerprint (writing `"name"` as a list alongside element overrides in the same object is rejected). `waveforms` uses `"stages"` and `"load"` from the matching slot snapshot in `kwargs["_files"]` when present and falls back to `named_chain(...)` otherwise. Missing `.cir` or cable JSON files raise `FileNotFoundError`; check component spelling or confirm the file is placed under `afe/`.
   - The stage calls `chain_at` before computing the settling window. The snapshot and schematic retain the original circuit (inline `Cable` stages keep the 300.15 K reference temperature unchanged). If any stage or the load contains an `X` instance in the main subcircuit or non-comment content outside it, omitting the temperature keeps the entire original chain. In this case an explicit `amplifier_temperature_K` causes the following error even at `300.15` or without a noise seed. The final load appears as `load`.

     ```text
     ValueError: readout.amplifier_temperature_K: the stage <stage> has device models, X instances or content outside its subcircuit. Omit this setting
     ```

     For `temperature in K of <stage>.<resistor> must be a finite positive number`, check the sum of the sensor or explicitly specified front-end temperature and the resistor's `dtemp`.
   - `pulse_edges(my_d, active_chain, list(circuit.outputs))` returns the pulse directions in output channel order. `active_chain` is the circuit returned by `chain_at` for the solver.
5. **Terminal readout cable (`readout.cable`), length validation, and loss conversion**:
   - This step applies only to the legacy terminal cable setting `readout.cable` (inline `cable` stages are configured inside `readout.amplifier` / `readout.<position>.amplifier` and snapshotted/validated in step 4; the two cannot be combined). When preparing node inputs, the lifecycle calls `READERS["cable"]` (`_read_cable`, which forwards to `read_cable_snapshot`) on the `afe/<cable_name>.json` named by `readout.cable`, computing the SHA-256 hex digest `"sha256"` of that file's bytes and recording it together with the validated data-sheet keys `"impedance_ohm"`, `"velocity_factor"`, `"attenuation_db_per_m"`, and `"source"` in `files["cable"]` (without filesystem paths); `cable_of` (in `core/readout/cable.py`), called by `waveforms`, uses that snapshot from `kwargs["_files"]["cable"]` when present and derives the impedance and losses by the same formulas, falling back to `read_cable(<cable_name>)` otherwise. When `readout.cable` is `null`, no terminal cable is connected; otherwise read `afe/<cable_name>.json` from component directories by the slot name (see [Front-End Readout Circuit Components (`components/readout`)](../components/readout.md) for JSON keys), take characteristic impedance $Z_0$ ($\Omega$), velocity factor $\text{VF}$, and attenuations at two frequencies, and compute propagation speed $v$ ($\text{m/s}$) and loss coefficients $a_s$ and $a_d$ per Eqs. (14)–(16) in [Electronics Readout (`core/readout`)](../core/readout.md).
   - Validate `readout.cable.length_m` (mapping from channel name to cable length in $\text{m}$):
     - Every output channel in `circuit.outputs` must be provided; if a channel is missing, raise:

       ```text
       ValueError: readout.cable.length_m.<channel> is missing: give a cable length in m for each output of <det_name> (<outputs>)
       ```

     - If any channel name is not in the circuit's outputs, raise:

       ```text
       ValueError: readout.cable.length_m has unknown channels <unknown>; the outputs of <det_name> are <outputs>
       ```

     - If any channel's value is not a finite non-negative number (e.g., negative, `NaN`, `Inf`, or non-numeric), raise:

       ```text
       ValueError: readout.cable.length_m.<channel> must be a finite non-negative number in m, not <value>
       ```

   - Convert each output channel's length to pure delay $\tau_r = \ell_r / v$ ($\text{s}$) and frequency-domain complex transfer factor $H_r(f)$.
6. **Read the two window keys and compute the settling time $T_{\text{settle}}$**:
   - Read `readout.pre_window_ns` (pre-window length $T_{\text{pre}}$, $\text{ns}$) and `readout.max_post_window_ns` (upper bound $T_{\max}$ of the post-window length, $\text{ns}$); neither key has a default. A missing key raises:

     ```text
     ValueError: readout.pre_window_ns is missing: give the length of the baseline before the signal in ns
     ValueError: readout.max_post_window_ns is missing: give the longest settling segment after the signal in ns
     ```

   - A value that is not a number in the required range (negative, `NaN`, `Inf`, non-numeric, and for `max_post_window_ns` also `0`) raises:

     ```text
     ValueError: readout.pre_window_ns must be a finite non-negative number in ns, not <value>
     ValueError: readout.max_post_window_ns must be a positive finite number in ns, not <value>
     ```

   - $T_{\text{settle}}$ is computed once per job for the amplifier chain of that job: on the planar probe circuit `planar_circuit` whose capacitance is the largest of the junction capacitances `values["junction_capacitance"]["farad"]` of the electrodes from step 3 (`values["rc_node_capacitance"]["farad"]` for resistive-layer devices), $1\ \text{fC}$ of charge is injected in the first time bin and the solve steps by `dt`; the solve window starts at $20\ \text{ns}$ and doubles while the output has not settled, until it settles or the window length reaches $T_{\max}$. The last time at which the output deviates from its rest level by more than $10^{-3}$ of the largest deviation is $T_{\text{settle}}$, and the post-window length is the smaller of it and $T_{\max}$; the definition is in Eqs. (19)–(21) of [Electronics Readout (`core/readout`)](../core/readout.md). When the chain gives no response to $1\ \text{fC}$, the existing `ValueError` of `chain_sign` applies (see "Pulse Polarity Determination and Waveform File Writing" in [Electronics Readout (`core/readout`)](../core/readout.md)).
   - When $T_{\text{settle}} > T_{\max}$ and the post-window is cut, one INFO line is printed that states how long $T_{\text{settle}}$ is at least and which post-window length is used, so the cut is never silent:

     ```text
     INFO: readout: the amplifier chain settles in at least <T_settle> ns; the post-window is <T_post> ns (readout.max_post_window_ns)
     ```

7. **Solve and write (`write_waveforms`)**: Writes the header and empty datasets after checking the settings, then computes each event’s voltages using the selected mode (adding $n_{\text{pre}}$ zero-current time bins before the `current` window and $n_{\text{post}}$ after it, so that the written `t0` is the `t0` of `current` minus $n_{\text{pre}}$ `dt` and `count` follows the longest current and cable delay across all outputs, with zero current appended to reach a common duration as in [The Readout Time Window](../core/readout.md#the-readout-time-window)). With a legacy terminal `readout.cable`, the solver inserts lossless `T` elements before the final load in the netlist, drops channels whose maximum absolute swing in the noiseless voltage (before terminal cable loss) is `< 1e-3 * largest` (no channel is kept unless `largest > 0`), and applies terminal cable loss by multiplying the voltage spectrum by $H_r(f)$ and the noise spectral density by $|H_r(f)|$. With inline `cable` stages, attenuation, dispersion, multi-bounce reflections, and cable thermal noise are already included directly by `spice.solve` and `noise_spectra` at each cable's circuit position, so after dropping channels below `1e-3 * largest` no extra $H_r(f)$ or $|H_r(f)|$ factor is applied. Both modes use the common record length for noise synthesis, compute `band_power` once per distinct final spectrum, and draw noise independently for each event and channel. A currents file without events still gets the file header and, with a seed, the noise spectra, from which `digitizer` fills this position's windows of pure noise.
8. **Write runtime front-end circuit figures (`_draw_runtime_circuit_plots`)**: right after `write_waveforms`, a newly written `readout` node writes the matching circuit figures into `nodes/readout/<node_id>/plots/`: `schematic.png`/`.pdf` for the active amplifier chain (element overrides included, verifying `.cir` digests against the recorded snapshot), `impulse_response.png`/`.pdf` and `impulse_response_<safe_device>.png`/`.pdf` at the effective device capacitance (maximum electrode junction capacitance for regular devices, or single RC-node capacitance for resistive-layer devices), and for resistive-layer devices `network_layout.png`/`.pdf` plus `network_schematic.png` when within the `MAX_SCHEMATIC_*` limits. When multiple positions of the same job share the same amplifier chain, `.cir` digests, device name, and capacitance (such as the 24 pads of `cflm`), these figures are identical and are drawn once: into the node of the first of those positions, noted as drawn in the per-job `_job_cache` container, and the nodes of the remaining positions get no copy (24 pads leave 1 set of figures, not 24, and one job runs 1 `impulse_responses` batch, i.e. 2 circuit solves: bare + loaded); `network_layout` and `network_schematic` of a resistive-layer device are likewise drawn once per identical device, sheet resistance and circuit. Positions that differ in chain, device or capacitance each draw their own; jobs are not deduplicated against each other, so every job leaves one set. Before drawing, a completed matching `./afe/<chain>/nodes/<node_id>/plots/` node with `stage == "afe"` and `state == "done"` in the current directory is looked up read-only and used when present (falling back cleanly to local rendering if a concurrent plot swap hides a file), with zero writes outside the node. Pre-existing completed `readout` nodes reused by fingerprint skip `waveforms()` and are not retroactively backfilled with `plots/`; run `raser readout --draw schematic|impulse_response` or recompute in a fresh node to obtain plots for pre-existing nodes.

## Software Implementation

### Source File Responsibilities

- `src/raser/stages/readout.py`: `waveforms(kwargs, position=None, *, pre_screened_window=False)` performs the multi-position pre-check, constructs `Detector` and electrode names, locates the field node and delegates device equivalent-circuit and readout-cable assembly to `core/field/circuit_parameters.py:device_circuit_of` and `core/readout/cable.py:cable_of`, loads the front-end subcircuit chain, determines pulse edge directions, and calls `write_waveforms`; in lazy pre-screening mode (such as `timeres`), shared helpers `donor_duration` and `donor_windows_from_deposits` compute pure-noise donor-window metadata strictly from the deferred slot's own `deposit.h5`, solved field (including the physical drift upper-bound margin from `core/current/drift.py:drift_window_margin_of`), and readout settings before the deferred slot's `readout` runs, and deferred `readout.<position>` passes `pre_screened_window=True` so `write_waveforms` enforces that same standard duration as strict lower bound `min_duration_s` (raising `ValueError` rather than silently truncating if actual drift exceeds it); `draw_network(kwargs)` resolves the target and its `--set` overrides and delegates to `core/readout/circuit.py:amplifier_overrides`, `core/readout/network.py`, and `core/readout/draw_network.py` to solve impulse responses and draw network plots, keeping only slice I/O, `--draw` target/option resolution, and `network` node locking/reuse in this module.
- `src/raser/stages/chain.py`: Defines the lazy-import entry point `_waveforms` for the `readout` module, registers `"afe": "readout.amplifier"` in `COMPONENTS`, `"readout.amplifier": "afe"` in `SLOTS`, `"afe": read_afe` in `READERS`, and `"afe": (afe_element_value, set_afe_element_value)` in `ACCESSORS`, registers `"cable": "readout.cable"` in `COMPONENTS` and `"cable": _read_cable` in `READERS` (which forwards to `read_cable_snapshot`), and sets `kinds=("readout.amplifier", "readout.cable")` on the `readout` slice (`tct` and `cflm` register the `"readout.amplifier"` slot and `"afe"`/`"cable"` readers and accessors likewise).
- `src/raser/stages/stage_commands.py`: Registers stage commands; resolves the target experiment, verifies it includes the target stage, sets the cutoff stage, and switches into the experiment folder to run.
- `src/raser/stages/files.py`: Provides input and output file paths for each stage in the current job.

### Core Data Structures

`readout.waveforms(kwargs, position)` reads the following from `kwargs`:

| Key | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `"det_name"` | `str` | None | Current device name |
| `"_files"` | `dict` | Device-key dependent | Component file contents; `_files["device"]` is the device configuration dictionary already updated with the run's bias voltage; when scheduled through lifecycle, `_files["afe"]` also holds the amplifier-chain snapshot (`name`, `sha256`, `stages`, `load`) |
| `"small_signal"` | `bool` | None | Use small-signal convolution, default `False` |
| `"amplifier_temperature_K"` | `float` | $\text{K}$ | Resistor thermal-noise temperature of the amplifier chain. Supported circuits default to the device temperature of this slot |
| `"amplifier"` | `str` | None | Front-end amplifier and termination-load subcircuit chain joined with `"+"` |
| `"sheet_resistance"` | `float \| None` | $\Omega$ | Sheet-resistance override for resistive-layer devices |
| `"irradiation_flux"` | `float \| None` | $\text{cm}^{-2}$ | Irradiation fluence of this run (`field.irradiation_flux`, $1\ \text{MeV}$ neutron-equivalent fluence); uses `my_d.irradiation_flux` when `None` |
| `"seed"` | `int \| None` | None | Random seed for thermal noise; `None` in unseeded workflows (such as `tct`), skipping noise addition |

`values` returned when assembling the device equivalent circuit (serialized into the `device_circuit` attribute of the waveform file):

| Key | Applicable device and structure | Unit | Meaning |
| --- | --- | --- | --- |
| `"junction_capacitance"` | Standard devices: `{"farad": {electrode name: float}, "from": str}` | $\text{F}$ | Depleted junction capacitance of each readout electrode and source (`"device file"`, `"field"`, or `"parallel plate"`) |
| `"between_electrodes"` | Standard devices: `{"farad": list[float], "from": "field"} \| None` | $\text{F}$ | `farad` lists total mutual capacitances to neighbours $1, \dots, N$ on one side. Separate metal readout also records metal-to-metal `metals_farad` and metal-to-neighbouring-implant `metal_to_implant_farad`. This entry is `null` without a strip-row field solution. |
| `"bias_resistance"` | Standard devices: `{"ohm": float} \| None` | $\Omega$ | Per-electrode bias resistance (`null` if unconfigured) |
| `"coupling_capacitance"` | Standard devices: `{"farad": float, "from": str} \| None` | $\text{F}$ | Coupling per electrode. The `"device file"` value takes precedence over the `"field"` value. `null` for no coupling. |
| `"metal_resistance"` | `{"ohm": float} \| None` | $\Omega$ | Effective series resistance of the strip metal $r_{\mathrm m}L/3$, or `null` if omitted. |
| `"between_ports"` | `{"farad_per_cm": float, "frequency_hz": float} \| None` | F/cm, Hz | For a full row, the circuit records the combined capacitance per unit length from the central read-out electrode to its two nearest neighbours in a long row model and the calculation frequency (100 kHz). Otherwise `null`. |
| `"undepleted_layer"` | Standard devices: `{"ohm": float, "farad": float, "from": str} \| None` | $\Omega$, $\text{F}$ | Undepleted-layer parallel resistance, capacitance, and source (`null` when fully depleted) |
| `"rc_node_capacitance"` | Resistive-layer devices: `{"farad": float, "from": str}` | $\text{F}$ | Capacitance from a single resistive-layer RC node to the backside, and its source |
| `"sheet_resistance"` | Resistive-layer devices: `{"ohm": float, "from": str}` | $\Omega$ | Resistive-layer sheet resistance and source (`"chosen"`, `"device file"`, or `"implanted layer"`) |
| `"coupling_per_area_f_m2"` | Resistive-layer devices: `float \| None` | $\text{F/m}^2$ | Coupling capacitance per unit area of the dielectric layer beneath readout strips or pads (`null` for direct contact) |

## Interface

### Options and Configuration Keys

Only the keys listed below are configurable in this stage; the relative swing threshold `PART_EDGE = 1e-3` for saving channels, and the frequency band of frequency-domain noise analysis are fixed. Settings are configured in the `readout` section of `config.json` (with lists scanned across points, such as `"amplifier": ["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]`). Shared run parameters (`-s`, `--seed`, `-b`, `-t`, `-mem`, `--dry-run`) are documented in [Command-Line Interface (`raser`)](../cli.md) and [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md); settings for upstream stages live in their own sections—see [Energy Deposition Stage (`stages/deposit`)](deposit.md) and [Carrier Transport and Induced Current Stage (`stages/current`)](current.md). The "Value in example" column for configuration keys shows what `signal/config.json` of the built-in template `HPK-Si-PiN` sets; if `config.json` is missing a required key, an error is raised naming the missing `"section.key"`. Rows for device file keys show how they are written in the device file.

| Section.key | Value in example | Unit | Meaning |
| --- | --- | --- | --- |
| `[path]` | Current folder | None | Experiment folder, device project folder, or a device name or device file. A device name first settles `./<device>/` by the rule of [Command-Line Interface (`raser`)](../cli.md): copied from the built-in template when it is not there and the name is a template, whose `signal/config.json` is read; a device of the component library with no template uses `./<device>/`. With no path, `--draw network` uses the current folder. The other modes require `config.json` in that folder |
| `--draw [mode]` | `schematic` (default) | None | `schematic` (or no mode) draws the static front-end schematic of the amplifier chain without `ngspice`; `impulse` or `impulse_response` solves the deterministic $1\ \text{fC}$ impulse response with the selected solver; `network` draws the impulse response, top-view layout, and small-network schematic of a resistive-layer device |
| `--at <x,y>` | None (scan the midline) | $\mu\text{m}$ | Impulse point of `--draw network`: two finite floats are $(x, y)$ and one is $x$ with $y = l_y/2$; non-numbers, empty values, more than two numbers or `NaN`/`Inf` are refused, as is a point off the RC cells; used with `--draw network` alone |
| `--set <address>=<value>` | None (use the experiment settings) | Depends on the setting | Override a setting for this `--draw network` invocation only. May be repeated. |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Chain of `afe/<name>.cir` subcircuits joined with `"+"`, where leading entries are two-port amplifier stages or inline `cable` sections and the final entry is a one-port load; may also be written as an object with `"name"` to override or scan SI element values via `readout.amplifier.<stage>.<element>` or configure inline cables under `cable`, `cable_2`, etc. with `name` and `length_m` (cannot combine a list of chain names with nested overrides in the same object). May be omitted in multi-position experiments when every signal position specifies its own `<position>.amplifier` |
| `readout.<position>.amplifier` | Omitted (inherits common `readout.amplifier`) | None | Per-position complete amplifier chain slot in multi-position experiments (e.g., `ref.amplifier`, `dut.amplifier`), using the same syntax as `readout.amplifier` (including element overrides and inline `cable` sections); falls back to common `readout.amplifier` when omitted or `null`; each `readout.<position>` node fingerprint records only the chain, overrides, and component digests actually used by that position |
| `readout.small_signal` | Omitted (default `false`) | None | Boolean only. Set to `true` for small-signal convolution. Strings, numbers and `null` raise `ValueError` |
| `readout.amplifier_temperature_K` | Omitted (device `temperature` for supported chains) | $\text{K}$ | Resistor noise temperature of the amplifier stages and final load. Supports scans. Booleans, strings, `null`, nonfinite values and nonpositive numbers raise `ValueError`. |
| `readout.sheet_resistance` | `null` (uses the resistive-layer sheet resistance from the device file) | $\Omega$ | Overrides sheet resistance of a resistive-layer device; passing it for a standard device raises `ValueError` |
| `readout.cable` | `null` (no cable connected) | None | Readout cable component slot: a cable component name (such as `"Belden8259"`) or an object containing `name` and `length_m`; setting `null` explicitly disables the cable |
| `readout.cable.length_m` | Required when `readout.cable` is not `null` (e.g. `{"top": 1.5}`, or `{"strip1": 2.0, "strip2": 2.0, ...}` for strip devices) | $\text{m}$ | Mapping from channel name to cable length; when `readout.cable` is not `null`, every output channel of the circuit must be given, unknown channel names are rejected, and each value must be a finite non-negative number |
| `readout.pre_window_ns` | `15` | $\text{ns}$ | Length of the pre-window (baseline segment), a non-negative finite number, required, no default; a segment of zero current this long is added before the `current` window, downstream steps use it to estimate the baseline, and noise is synthesized over it as well; the example takes `15`: the noise integral correlation time of the SantaCruz+Gali52 chain is about 0.13 ns, so a 15 ns pre-window holds about 115 independent noise samples and the error of the baseline mean is about 1/11 of the noise; the pre-window length is passed to reconstruction in the attribute `pre_window` of `readout.h5`, and reconstruction estimates the baseline only from samples inside the pre-window |
| `readout.max_post_window_ns` | `1000` | $\text{ns}$ | Upper bound of the post-window length, a positive finite number, required, no default; the post-window is the smaller of the settling time of the amplifier chain and this bound, and since the decay of a charge-sensitive amplifier is of the order of a hundred microseconds, this bound is needed |
| `field.voltage` | `200.0` (uses the bias from the device file when set to `null`) | $\text{V}$ | Belongs to the `field` section: bias voltage used to locate the field and determine collected charge polarity |
| `field.irradiation_flux` | `null` (uses the irradiation fluence from the device file, or `0` if the device file has no `defect` block) | $\text{cm}^{-2}$ | Belongs to the `field` section: irradiation fluence used during field lookup |
| Device file keys `read_out_contact`, `read_ele_num`, `electrodes`, `l_y`, `p_x`, `p_y`, `x_ele_num`, `y_ele_num` | See the `components/device` page | $\mu\text{m}$ / count | Define readout electrode names, layout (`"pad"`, `"strip"`, `"pixel"`), strip length, and RC node dimensions |
| Device file key `temperature` | See the device file | $\text{K}$ | Device resistor temperature and default for supported front ends. The stage writes it into each device resistor line when building the circuit, so even a noiseless run needs it |
| Device file key `capacitance_pF` | None (optional) | $\text{pF}$ | Directly specified single-electrode depleted junction capacitance (or resistive-layer RC node capacitance), taking precedence over field capacitance and parallel-plate estimates |
| Device file key `bias_resistance_ohm` | Omitted (optional) | $\Omega$ | Per-electrode bias resistance of a standard device; required whenever the electrode is read out through a coupling capacitance |
| Device file key `coupling_capacitance_pF` | Omitted (optional) | $\text{pF}$ | Per-electrode AC coupling capacitance of a standard device; takes the place of that of the field |
| Device file key `metal_resistance_ohm_per_cm` | Omitted (optional) | $\Omega/\text{cm}$ | Resistance per unit length of the metal of a strip device |
| Device file keys `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | Omitted (optional) | $\Omega$, $\text{pF}$ | Parallel resistance and capacitance of the undepleted layer in a standard device; must be given as a pair, otherwise read from the field |
| Device file key `resistive_layer` | None (optional) | $\Omega$, $\text{cm}^{-2}$, $\mu\text{m}$, $^\circ\text{C}$ | Resistive-layer configuration block containing sheet resistance `sheet_resistance` (or Al-implantation parameters `implanted`, `thickness`, `anneal`), readout `strips` or `pads`, grounded contacts `grounded`, and optional dielectric `coupling` (`thickness`, `permittivity`) |

### Cables by position

The `+` operator in `amplifier` connects elements in order from device to load. This `readout` excerpt places a cable between the preamplifier and main amplifier on the DUT alone.

```json
{
  "ref.amplifier": "SantaCruz+Gali52+Termination50",
  "dut.amplifier": {
    "name": "SantaCruz+cable+Gali52+Termination50",
    "cable": {"name": "Belden8259", "length_m": 1.0}
  }
}
```

- Each signal position uses its own `readout.<position>.amplifier` when specified (non-`null`). Other positions fall back to common `readout.amplifier`, which may be omitted when every signal position has its own non-`null` circuit. If any active signal position has no circuit, the command fails before starting jobs and reports the missing position name.
- Place `cable` before the preamplifier, between stages or immediately before the load. The last element must be a load. Use `cable` for each occurrence in the sequence. Supply the parameters in order under `cable`, `cable_2`, and so on. Each needs a model `name` (`afe/<name>.json`) and a `length_m`. Give the length in metres for a single output (or a mapping keyed by that output name) or one length per local output name for multiple outputs. Lengths must be finite and nonnegative; zero connects the terminals directly. Both `cable.length_m` and `cable.name` support list scans.
- The existing `readout.cable` still applies to every position and retains the original calculation for a cable immediately before the load. Combining a non-`null` `readout.cable` with an inline `cable` on any active position's circuit is rejected before jobs start. Each `readout.<position>` node records only the component order, parameters, and component file SHA-256 digests actually used by that position: without lazy pre-screening (for example `timeres` with `require="ref"` or other multi-position experiments), editing `dut.amplifier` leaves `readout.ref` fingerprints untouched, and editing an unused common `amplifier` leaves overridden positions untouched. Under `timeres` [lazy pre-screening](../bench/timeres.md#lazy-pre-screening) (when `require` depends on `dut` triggering), the two channels have a one-way pre-screening dependency: `digitizer.dut`'s node fingerprint directly includes the reference position's active amplifier chain (`readout.ref.amplifier` or its common `readout.amplifier` fallback) to compute donor-window metadata including inline cable delay, so editing `ref.amplifier` reuses `readout.dut` while recomputing `digitizer.dut` (and `readout.ref`); conversely, editing `dut.amplifier` leaves `readout.ref`'s own amplifier settings unchanged, but because `readout.dut` and `digitizer.dut` change, `current.ref`, `readout.ref`, and `digitizer.ref` still recompute through that upstream pre-screening dependency.

### Files Read and Written

- **Read: circuit files in the `<device_project>/field/nodes/<node_id>/` field node** (`<V>V.undepleted.json`, `weightingfield/<electrode>/Capacitance_<bias>V.json`). Standard devices read junction capacitance, undepleted-layer RC parameters, and strip-row inter-strip capacitances from these files; see [Field Solving and Loading (`core/field`)](../core/field.md) for formats.
- **Read: `current.h5` in the `current` node** (one `current.<position>.h5` per position in multi-position experiments). Reads `electrodes`, `dt` ($\text{s}$), and per-event induced currents; see [Carrier Drift and Induced Current (`core/current`)](../core/current.md) for the format.
- **Write: `nodes/readout/<node_id>/readout.h5`** (in multi-position experiments, each position has its own `readout.<position>` slice node writing `readout.<position>.h5` inside its own node). Written when upstream stages have recorded events and (in multi-position experiments) that position has a current file; any old file is removed first and events are appended one by one. See [Electronics Readout (`core/readout`)](../core/readout.md) for underlying I/O functions; HDF5 attributes and datasets are:

  | Kind | Name | Shape and type | Unit | Meaning |
  | --- | --- | --- | --- | --- |
  | Attribute (`attrs`) | `dt` | scalar, `float64` | $\text{s}$ | Sampling time-bin width |
  | Attribute (`attrs`) | `electrodes` | `(outputs,)`, variable-length string array | None | All possible output readout channel names of the circuit |
  | Attribute (`attrs`) | `pulse_edge` | `(outputs,)`, variable-length string array | None | Pulse edge direction matching `electrodes` one-to-one: `"rising"` or `"falling"` |
  | Attribute (`attrs`) | `pre_window` | scalar, `float64` | $\text{s}$ | Pre-window length, the configuration key `readout.pre_window_ns` converted to seconds |
  | Attribute (`attrs`) | `device_circuit` | scalar, JSON string | $\text{F}$, $\Omega$, $\text{F/m}^2$ | Device equivalent-circuit parameter values and sources (structure in the `values` table above) |
  | Dataset (`datasets`) | `event` | `(events,)`, `int64` | None | Geant4 event ID of each recorded event |
  | Dataset (`datasets`) | `t0` | `(events,)`, `float64` | $\text{s}$ | Left edge time of the first time bin of each event |
  | Dataset (`datasets`) | `count` | `(events,)`, `int64` | bins | Number of waveform sample points for each event |
  | Dataset (`datasets`) | `stored` | `(events,)`, `int64` | channels | Number of channels with stored waveforms in this event (`0` for zero-current events) |
  | Dataset (`datasets`) | `index` | `(sum(stored),)`, `int64` | None | 0-based indices of stored channels in `electrodes`, partitioned by `stored` per event |
  | Dataset (`datasets`) | `voltage` | `(sum(stored * count),)`, `float64` (`gzip`-compressed) | $\text{V}$ | Bin-center output voltage flattened sequentially across events and stored channels, with `count` points per channel of an event |
  | Dataset (`datasets`) | `noise_frequency` | `(frequencies,)`, `float64` | $\text{Hz}$ | Frequencies of the noise spectra |
  | Dataset (`datasets`) | `noise_density` | `(outputs, frequencies)`, `float64` | $\text{V}/\sqrt{\text{Hz}}$ | Noise amplitude spectral density of each output, cable included: the spectrum the noise of the stored waveforms is drawn from; `digitizer` draws the pure-noise windows of the events not hit from it |
  | Dataset (`datasets`) | `enc`, `enc_index` | `(events,)`, `float64`, `int64` | $e$, none | Equivalent noise charge of each event and the index of its electrode; present when noise is added and every output has the name of an electrode, see [Equivalent Noise Charge](../core/readout.md#equivalent-noise-charge) |
  | Dataset (`datasets`) | `enc_injection` | `(outputs,)`, `float64` | $e$ | Equivalent noise charge of each output for an instantaneous injection, under the same conditions |
  `readout` uses node version `9`. Supported front ends now default to the sensor temperature. All chains, including those with `SantaCruz`, require recomputation of earlier readout and downstream results. Unchanged upstream inputs allow currents to be reused. Impulse and network nodes still use `version: 1`. See [nodes and fingerprints](../lifecycle/slices.md#nodes-and-fingerprints) for earlier versions.

- **Write: `nodes/readout/<node_id>/plots/`**. The front-end circuit figures for the active configuration, kept once, in the node of the first position, for the positions of one job that share chain, `.cir` digests, device and capacitance: `schematic.png` (and `.pdf`), `impulse_response.png` (and `.pdf`), and `impulse_response_<safe_device>.png` (and `.pdf`, flat-encoded and hash-truncated when overlong via `device_figure_stem` while keeping the original device name in the legend); resistive-layer devices additionally include `network_layout.png` (and `.pdf`) and, when within limits, `network_schematic.png`.
- **Write: `./afe/<chain>/nodes/<node_id>/`** (only with `--draw schematic` or `--draw impulse_response`; while written, the writer's own `<node_id>.<process>_<random>.part`). Holds `node.json` and under `plots/` `schematic.png`/`.pdf` (`--draw schematic`) or `impulse_response.png`/`.pdf` plus `impulse_response_<safe_device>.png`/`.pdf` when a device is given (`--draw impulse_response`).
- **Write: `nodes/readout/<node_id>/node.json`**. Records this node's inputs along with the code version and run status. The amplifier-chain snapshot returned by `read_afe` is recorded under `inputs.components.afe` (single-position runs or positions falling back to common `readout.amplifier`) or `inputs.components["afe__<position>"]` (multi-position runs with `readout.<position>.amplifier`)—holding the chain `"name"`, `"sha256"` mapping each unique `.cir` component name in the cascade to the SHA-256 hex digest of its file bytes, and the parsed `"stages"` and `"load"` (without filesystem paths). When the chain contains inline `cable` / `cable_2` stages, each section's full cable snapshot (including its JSON file byte `"sha256"`, `"name"`, `"impedance_ohm"`, `"velocity_factor"`, `"attenuation_db_per_m"`, and `"source"`) and `"length_m"` are embedded directly under `stages.<cable_stage>.component` and `stages.<cable_stage>.length_m`, entering the fingerprint even when `readout.cable` is `null`. For legacy terminal cables, `inputs.components.cable` records the snapshot returned by `read_cable_snapshot` (without filesystem paths; absent when `readout.cable` is `null`). Editing any `.cir` file in the chain or cable JSON, or overriding either with different content via project `components/afe/` or `RASER_COMPONENT_PATH`, invalidates `readout` and downstream nodes (identical content deterministically reuses the node), while upstream `deposit` and each position's own `current` do not read `afe` or `cable` and are reused (except under `timeres` lazy pre-screening, where a change to `dut` readout changes `digitizer.dut` and therefore recomputes `current.ref`).
- After a complete run, use `readout/` or, for a scan, `points/<point>/readout/`. Only multiple jobs add job-number subdirectories. Stopping at this stage leaves the published view unchanged.
- **Write: `<project>/network/<node>/`** (only with `--draw network`; `<device project>` for device targets and the experiment's `<project>` for experiment folders; while written, the `<node_id>.<process>_<random>.part` of the writer that holds its lock, see [Slices and Reruns](../lifecycle/slices.md#locking)). `network.h5`, `node.json`, and under `plots/` `network_layout.png` (and `.pdf`), `network_waveforms.png` (and `.pdf`) and, for a scan, `network_sharing.png` (and `.pdf`), plus `network_schematic.png` for a small network; `network.h5` has the attributes `dt` ($\text{s}$), `charge` ($\text{C}$), `electrodes` and `device_circuit`, the dataset `point` of shape `(points, 2)` in $\mu\text{m}$, the $(x, y)$ of each impulse, and the dataset `voltage` of shape `(points, outputs, bins)` in $\text{V}$, the output voltage of each read-out electrode at the bin centres for the impulse on each point.
