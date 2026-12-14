# Field Solving Stage (`stages/field`)

This stage is driven by `raser field [path]` (short alias `raser fld`; see [Command-Line Interface (`raser`)](../cli.md)), and also stands at the front of the eight-stage simulation chain (`field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, `analysis`) in [Simulation Chain and Stage Entry Points (`stages`)](README.md) alongside the [Energy Deposition Stage (`stages/deposit`)](deposit.md). This stage invokes DEVSIM to solve (or imports from Sentaurus TDR files) the device's electric potential, electric field, carrier concentrations, trapping rates, conductive-region flags, readout electrode weighting fields, IV/CV curves, and electrode capacitance and undepleted-layer data files (the planned annotated device parameter circuit diagrams are not yet implemented) at a given bias voltage and irradiation fluence; it also supports `raser field --draw <device>`, which solves nothing and only draws the mesh of that device and the doping on its mesh nodes. Solved fields are stored as device assets keyed by input fingerprint in shared field nodes under `work/<device>/field/nodes/<node_id>/` (or `examples/<device>/field/nodes/<node_id>/` when running examples in place), recorded by node ID in each experiment's `points.json` parameter table and referenced via the `points/latest/<point>/field` symlink view (see [Architecture Overview](../architecture.md#results) for result layout). It delivers electric fields, weighting fields, conductive regions, and trapping rates to the [Carrier Transport and Induced Current Stage (`stages/current`)](current.md) for carrier drift, and delivers junction capacitance, inter-strip capacitance, and undepleted-layer data files to the [Electronics Readout Stage (`stages/readout`)](readout.md) for `readout` to assemble the device equivalent circuit at runtime (direct output of device parameter circuit diagrams by `field` is a planned design not yet implemented); whenever the field node ID changes, those downstream stages as well as the [Digitization Stage (`stages/digitizer`)](digitizer.md), [Trigger Stage (`stages/trigger`)](trigger.md), [Event Reconstruction Stage (`stages/reconstruction`)](reconstruction.md), and [Statistical Analysis Stage (`stages/analysis`)](analysis.md) compute new nodes accordingly.

## Behavior

For devices with `direct_edep: true`, `signal_device` raises `ValueError` with the device name and `direct_edep` at the field solve and shared-field entry points. This check precedes reading TCAD input or looking up or writing field nodes. A slot declared `Slot(direct_edep=True)` in a chain experiment has no `field` stage and no `field.<slot>.voltage` or `field.<slot>.irradiation_flux` setting.

### Standalone Solving, Import, Plotting, and Per-Experiment Completion

When running `raser field [path]` (or `raser fld [path]`) standalone, omitting the path uses the current folder, which must contain `config.json`, while providing a path accepts either a relative or an absolute path. Passing `--draw <device>` puts `<device>` in place of the path, and it can only be a device name; the command solves nothing and only draws the mesh of that device and the doping on its mesh nodes (see [Options and Configuration Keys](#options-and-configuration-keys)); for normal solving, the command distinguishes two target types depending on whether the target path belongs to an experiment (contains an experiment `config.json`):

- **Device or project path**: Locates the device definition according to the rules in [Device Model (`core/device`)](../core/device.md) (using the project folder's own device file if present, or searching the built-in [Detector Components (`components/device`)](../components/device.md) when given only a name), and solves or imports the field node under `work/<device>/field/nodes/<node_id>/` (or `field/nodes/<node_id>/` under the corresponding project root). Device geometry lives in the device file; the current implementation reads a single `mesh` section from the device JSON, while supporting multiple meshes per device selected by `field` options is a planned design not yet implemented. Standalone `raser field <device>` accepts direct CLI flags for bias (`-bias`), irradiation fluence (`-irr`), field mode (`--mode`), solver subtasks (`-iv`, `-cv`, `-wf`), UMFPACK linear solver (`-umf`), TCAD import (`-ext`), and coordinate flip (`-flip`). Whether the device or project is a name or a path is decided by `is_path_input` of [`supports`](../supports/README.md): `some/dir` is a name, `./some/dir` a path. Given a bare device name, the config, the device, the nodes and the point table are in one project, decided in this order: `RASER_PROJECT_PATH` when it is set (a relative path is taken from the folder the command is given in and made absolute, and the jobs are given that absolute path); else the parent of the current folder when that folder is named `field` and its `config.json` is the field of this device (`workflow` is `"field"`, `device` is this name); else the project of the name, `work/<device>/`, `examples/<device>/` or `./<device>/`, an `examples/<device>/` with its own `field/config.json` has its field solved there; when it has none, the config the first run writes goes to `work/<device>/field`, and nothing is written into `examples/`. When that project has no `field/config.json` (the first field of the device), the command solves with `{"mode": "full", "irradiation_flux": null}` (the field config of the examples) and writes that `config.json` once it holds the node folders it writes; `--dry-run` and `-b -t` only print and make no folder or file; a `config.json` that is an empty `{}` or a broken symlink is not written over and still gives the error that `config.json` is missing. A target written as a path (absolute, of several parts, with a suffix, beginning with `./` or `../`, or ending with `/`) that is not there is refused with `FileNotFoundError: <target>: no such file or directory` before any file is read; the command does not solve the device of the same name and makes no folder or lock.
- **Experiment folder path**: When an experiment `config.json` exists under the target, the command reads its experiment class definition, device, and sectioned configuration (read-only, never writing back to `config.json`), switches to the experiment's project root and component paths, chooses the stages of this run from `config.json` (a chain experiment with `reconstruction.hits=deposit` makes no `field`, see [the simulation chain and stage entries](README.md#experiment-classes-that-run-the-chain)), and checks and completes, scan point by scan point, the unready shared field nodes those stages need; passing `--dry-run` prints only whether each point's shared field is `ready` or `to be made`.

Passing the shared field folder itself as the target aborts immediately:

```text
<folder>: this is the field itself; give its device, raser field <device>
```

Cause: the target passed is the shared field folder itself. Pass the device name shown at the end of the error (`raser field <device>`) instead.

Minimal example: after creating a project with `raser new --from HPK-Si-PiN work/my-PiN`, preview whether the shared fields for all scan points of the experiment are ready, then compute single-point small-signal capacitance on the saved `200.0V.devsim` (`-bias` sets the target bias, `-cv` enables single-point capacitance, and `--mode` selects the field mode):

```bash
raser field work/my-PiN/signal --dry-run
raser field my-PiN -bias 200 -cv --mode full
```

The first command prints `<experiment_folder_abspath>: field ready for <options>` or `to be made` for each scan point. The second command loads `200.0V.devsim`, writes `200.0V.cv.json`, records `200.0` under solved `capacitance`, and prints the written point record dictionary to the terminal:

```text
{'voltage_V': 200.0, 'specific_capacitance_pF': ..., 'per': 'cm^2', 'area_factor': 0.0169, 'frequency_Hz': 1000.0}
```

### Two Solving Paths and Subtasks

When `field.mode` is `null`, the command reports `config.json has no field.mode` before it computes a field node id or builds the solve command. Every non-`--dry-run` field-solving job first checks `field.mode`, then dispatches according to the `field` section settings along one of two paths: external TCAD import or solving. When `field.mode` is `"fast"` and `devsim` is not installed, the job prints `devsim is not installed: the field of <det_name> is found in the fast mode, not the full one` at startup. Only `"full"` mode is currently implemented; when `field.mode` is `"semi_fast"` or `"fast"`, it immediately raises:

```text
NotImplementedError: the <mode> mode of a field is not there yet: only field.mode 'full' is
```

Cause: only `"full"` mode is implemented at present. Set `field.mode` to `"full"` in an environment where DEVSIM is installed.

Behavior of the two solving paths:

- **External TCAD import**: Skips the DEVSIM bias sweep, imports bulk fields and conductive regions from a Sentaurus TDR (HDF5) file, and solves the weighting potential of each readout electrode on that mesh; after writing to disk and updating `axes`, `read`, and `solved` records, prints `<field_dir>: the field of <TCAD_FILE> at <bias> V` and ends the job. The bias of the field node is the voltage on the biased electrode in the TDR file. Importing the same file for the same device again finds the node under its final name: when a readout electrode lacks `Potential_<V>V.pkl` or `Capacitance_<V>V.json` (a node imported before the electrode capacitances were stored has none of the latter), the job writes the files that are lacking from the same file and prints `<field_dir>: the weighting field of <TCAD_FILE> at <bias> V`; when all are there it prints `<field_dir>: already solved`.
- **Standard DEVSIM solving**: Determines the subtasks to run in the fixed order `iv` → `cv` → `wf`. Before launching DEVSIM, the job checks `"solved"` in the node record (the checkpoints saved as DEVSIM ramps from 0 V to the target bias and the completed subtasks); one field node corresponds to one target bias, and intermediate bias files stored inside the node are checkpoints along the ramp. Any subtask whose target bias is already in the corresponding list is skipped. If all requested subtasks are already complete, the job prints `<field_dir>: already solved` and exits; when multiple subtasks execute sequentially, DEVSIM device state is cleared between them while preserving the selected linear solver parameters.

| Subtask enabled in `field` section | What it does | `solved` keys checked and recorded |
| --- | --- | --- |
| None of the three enabled (full solve) | Sweeps from `0 V` to the target bias (including CV curve along the sweep), solves the single-point capacitance at the target bias, then solves weighting fields for all readout electrodes | `"potential"`, `"undepleted"`, `"capacitance"`, `"weighting"` |
| IV sweep | Sweeps from `0 V` to the target bias and plots the IV curve | `"potential"`, `"undepleted"` |
| Single-point capacitance | Loads the saved `<V>V.devsim`, solves single-point small-signal capacitance, and writes `<V>V.cv.json` | `"capacitance"` |
| Weighting field | Reads `Conductive_<V>V.pkl` at the same bias and solves weighting fields for all readout electrodes (single-cell strip electrodes also compute inter-strip mutual capacitance) | `"weighting"` |

If the single-point capacitance subtask cannot find the corresponding `<voltage>V.devsim` state archive in the directory, the job aborts with:

```text
FileNotFoundError: no field saved at <voltage> V in <folder>: <have>
```

Cause: single-point capacitance relies on the `<V>V.devsim` archive saved during a bias sweep. Run `raser field <device> -bias <voltage> --mode <mode>` for an IV sweep or full solve to save that bias first, then compute single-point capacitance.

If the weighting-field subtask cannot find the conductive-region file at the same bias, the job aborts with:

```text
FileNotFoundError: the weighting field at <v_goal> V needs the field solved at that bias: <conductive_file> is missing; solve it with `raser field <simname> -bias <v_goal>`
```

Cause: weighting-field solving requires `Conductive_<V>V.pkl` at the same bias to merge conductive regions. Solve the electric potential at that bias as prompted, then solve the weighting field.

When the irradiation fluence is not `0` and the device file has no irradiation model, `raser field` and the experiment commands that read this field abort before looking for a field node:

```text
ValueError: <det_name> has no irradiation_model: its field cannot be solved at the irradiation flux <flux>
```

Cause: the irradiation fluence enters the solve only through `irradiation_model` in the `irradiation` section of the device file. Give the device file an irradiation model, or set the fluence back to `0`.

### Shared Field Completion, Waiting, and Handoff in the Simulation Chain

In benchmark, application, or downstream stage commands (such as `raser signal`, `raser current`, `raser readout`, `raser digitizer`, `raser trigger`, `raser reconstruction`, `raser analysis`), each experiment is a Python class inheriting from the `raser` experiment base class that declares its stages, devices, and device roles. Before launching experiment jobs, the main command deduplicates shared field requirements across scan points and checks each with `ready`; for any unready field, it prints `solving the field first: raser field <device> -bias <V> --mode <mode> ...` and solves it first in an isolated single-job process (running locally or submitted to the cluster with `-b` following the main command, leaving existing `field` configurations intact). The device project each slot's field is looked for and solved in is given in [the simulation chain and stage entries](README.md): the tested and reference slots of an application use the device's own project; so does `raser field` run on an experiment folder.

If another process is currently solving the same shared field node (node lock contention), the main command prints `<stage>: <locked_target> is run by another process now; run the command again when it is done`, and downstream experiment jobs enter a waiting state (downstream jobs likewise wait when a cluster `-b` shared field job has not yet completed):

```text
<folder>: jobs <waiting> wait for <name>, shared with other experiments; run the command again when it is done
```

Cause: the shared field node required by that scan point is not yet ready or is being solved by another process. In local runs, wait until the other process finishes and rerun the original command. In cluster `-b` mode (when not using a host submission queue), when this command submitted the field job and is recorded in its waiting list, the message is

```text
<folder>: jobs <waiting> wait for <name>, shared with other experiments; they start again by themselves when it is done
```

The scan point is not counted as failed, and when the field job finishes it relaunches this command in its original working directory and project; when another command is solving the field, this command is not recorded in the waiting list, so the message is still `...; run the command again when it is done`, the point is counted as failed, and nothing restarts it when the field is done: run the original command again yourself. See [Jobs, Logs, Locks, Resuming, and Cluster Submission](../lifecycle/jobs.md) for job logs and automatic cluster resume.

If the shared field is still reported as unready after `raser field` completes inside the local process, the main command aborts immediately:

```text
RuntimeError: field was made in this process and is still not ready for a point of <root>: waiting would not help
```

Cause: the just-completed field solve is missing the bias voltage or assets required by the current scan point. Inspect the field solve logs and node record to identify what is missing.

Once the shared field node is ready, the experiment records that scan point's `field` node ID in the parameter table of the run and points the symlink `<point>/field` in the generation of views to `work/<device>/field/nodes/<node_id>/`. When a job executes the `field` stage check, it verifies readiness again; if no ready field matching the current bias voltage and irradiation fluence is found, the job aborts with:

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

Cause: the shared field has not been solved, lacks the potential, the weighting field or the electrode capacitances at that bias, or the device file changed in the meantime. Run `raser field <det_name>` (with `-bias <value>`, `-irr <value>`, or `--mode <mode>` if needed) or rerun the original chain command to complete it.

Minimal example: in the [Getting Started](../getting-started.md) example, when `"voltage": [100, 200]` is configured in the `field` section of `config.json` (e.g., on a project copied with `raser new --from HPK-Si-PiN work/my-PiN`) and the field nodes have not yet been solved, running:

```bash
raser signal my-PiN -s 2 --seed 1
```

causes the main command to print before launching signal jobs:

```text
solving the field first: raser field HPK-Si-PiN -bias 100.0 --mode full
solving the field first: raser field HPK-Si-PiN -bias 200.0 --mode full
```

The program launches two single-job processes sequentially to solve the `100 V` and `200 V` fields, storing the results under `field/` of the `HPK-Si-PiN` project, with each target bias as its own field node:

- Each field node's `node.json` records its inputs (setting values of the `field` stage and the parts of the device read), code version, and run status.
- Together, the two nodes write bulk-field `.pkl` files (`Potential`, `Electrons`, `Holes`, `TrappingRate_n`, `TrappingRate_p`, `Conductive`, and `NetDoping_0V.pkl`), `.devsim` and `.dd` archives for `0V`/`100.0V`/`200.0V`, `HPK-Si-PiN.dat`, `0.0V`/`100.0V`/`200.0V.undepleted.json` (both `100.0 V` and `200.0 V` are fully depleted, so `undepleted_width_um` and `specific_resistance_ohm_cm2` are `0.0` and `specific_capacitance_pF` is `null`), `weightingfield/top/Potential_100V.pkl` and `Potential_200V.pkl`, the corresponding capacitance `.json` files, and the weighting-field plots in `plots/` (currently only capacitance and undepleted-layer data files are written and no circuit diagram is drawn, with `readout` assembling the device equivalent circuit at runtime; the planned device parameter circuit diagrams are not yet implemented).
- The curve data are `simIV0to100.0.root`, `simIV0to200.0.root`, `simCV0to100.0.root`, `simCV0to200.0.root`; the 1D profile plots are all in `plots/`, each with `.png` and `.pdf`: `iv`, `cv`, `doping`, and `electric_field_0V`, `electric_field_100V`, `electric_field_200V`, `potential_0V`, `potential_100V`, `potential_200V`, `weighting_potential_top_100V`, `weighting_potential_top_200V`, `weighting_field_top_100V`, `weighting_field_top_200V` (no irradiation, so no trapping-rate plots).
- The experiment records the `field` node IDs for the `voltage_100` and `voltage_200` scan points in `points.json`, and points the symlinks `points/latest/voltage_100/field` and `points/latest/voltage_200/field` to their corresponding field nodes (use `raser status` to inspect the status and node ID of each stage at each point).
- The field folder has a human-readable view of its own: `field/points/voltage_100` and `field/points/voltage_200` link to these two nodes, and `field/points.json` records the bias, irradiation flux, field mode and node ID of each point.

The next three figures are drawn when, after copying the example with `raser new --from HPK-Si-PiN work/my-PiN` and setting `field.voltage` to `[100, 200]` in the copy's `config.json`, `raser signal my-PiN -s 2 --seed 1` solves the field; they are `work/my-PiN/field/points/voltage_200/plots/iv.png`, `cv.png` and `electric_field_200V.png` of the `200 V` field node.

![HPK-Si-PiN IV curve](../../images/field/iv-HPK-Si-PiN.png)

The dark current lies between `7.5` and `8.4 pA` for reverse bias from `10` to `200 V`.

![HPK-Si-PiN CV curve](../../images/field/cv-HPK-Si-PiN.png)

The left panel shows the capacitance $C$ and the right panel $1/C^2$ against reverse bias; $1/C^2$ levels off at about `10–20 V`, where the device becomes fully depleted.

![HPK-Si-PiN 200 V 1D electric field profile](../../images/field/efield-HPK-Si-PiN-200V.png)

The field is nonzero only in the `1–50 μm` sensitive region, trapezoidal, with a peak of about `42.5 kV/cm` at `1 μm`.

### Node Fingerprint Reuse, Staleness Notices, and Downstream Propagation

A field node's identity is determined by its input fingerprint (see [Slices and Reruns](../lifecycle/slices.md) and [Architecture Overview](../architecture.md#nodes)):

- **Input fingerprint and append-only storage**: The inputs of a `field` node consist of the setting values used by this stage (bias voltage, irradiation fluence, field mode, the field settings of the experiment's own, UMFPACK linear-solver switch, SHA-256 of the TCAD import file along with coordinate flip and trapping-import mode, etc.; the planned `field` mesh-selection option is not yet implemented) and the part of the device component file used by `field` (including the solver settings in the device `"field"` section, and the `mesh`-section keys, device attributes, JSON keys, and external mesh file SHA-256 hashes recorded via `Reading` during solving); the `field` fingerprint is computed solely from these two inputs. A DEVSIM field node whose `read` does not record the `"field"` section is not reused: the field of the device is solved into a new node; neither is a field node whose `read` attributes do not record `mobility_model` (solved before the mobility came from the device `Material`) or `bandgap_narrowing` (solved before the silicon band and bandgap-narrowing update), while the nodes of TCAD imports are exempt. Because bias voltage is in the fingerprint, each bias voltage is its own field node: solving an additional bias adds a new node while existing bias nodes and experiments reading them continue to be reused. The fingerprint computed from these inputs is the node ID. Any existing field node with a matching fingerprint is reused regardless of which point or run produced it. Nodes are append-only: changing a setting produces a new node while keeping the old one; reverting the setting points `points.json` and the `points/latest/<point>/field` view back to the old node.
- **Per-node locking and `.part` suffix**: Each node is locked individually. A partially written field node carries the `.part` suffix (one `<node_id>.<process>_<random>.part` per writer; the writer that holds the lock first removes those interrupted writers left) and is renamed to its final node name only upon completion, so final node names always hold complete results; a node with the `.part` suffix is never reused. Files under a final node name are not rewritten: an imported TCAD field gets only the weighting-field files it lacks; the other subtasks each write their own files and are entered into `solved` of `node.json` only once written: the weighting field is entered after `weightingfield/<electrode>/Potential_<V>V.pkl` and `Capacitance_<V>V.json` of every readout electrode are written, a node that lists it and lacks a file solves the weighting field again, and the mesh file `<device>.dat` of its solve is written under `weightingfield/`; `node.json` is replaced whole each time.
- **Views and point names**: nodes are kept in `field/nodes/<node_id>/`; people look at `field/points/<point>`, which links to the node of that point now, and `field/points.json` records the bias, irradiation flux, field mode, bandgap-narrowing override (only when different from the device file), the field settings of the experiment's own and node ID of each point. A point is named as `<key>_<value>` for the keys it writes in the alphabetical order of the keys, joined by `_`, the values written, and the length of the name bounded, as in the point names of an experiment: the bias and the field settings of the experiment's own always; `bandgap_narrowing` only when overridden to a value different from the device file (`null` when disabled); the irradiation flux only when it is not the one of the device file; the field mode only when it is not `"full"`. For example `voltage_200`, `bandgap_narrowing_Slotboom_voltage_200`, `irradiation_flux_1e+15_voltage_200`. When what the field reads from the device file changes, the same point name gets a new node and the view links to it, the old node staying in `nodes/`; changed back, the view links to the old node again. `raser field`, the fields an experiment solves first and the existing field nodes an experiment reuses all update the views; on reuse, while another command is writing `field/points`, only a notice is printed.
- **Notice-only code version mismatch**: Code version and run status are recorded separately in `node.json` and excluded from the fingerprint. When the current code version differs from the one recorded in `node.json`, only a notice is printed and the existing field node is still reused.
- **Downstream stage propagation**: Downstream stages include the node IDs of their upstream nodes in their own input fingerprints. When the `field` node switches to a new node ID due to changed inputs, the fingerprints of dependent stages (`current`, `readout`, `digitizer`, `trigger`, `reconstruction`, `analysis`) change accordingly and produce new nodes, while `deposit` nodes depend only on their own inputs and are reused as usual.

## Rules

### Built-in Constants

The table below lists the built-in constants and hardcoded thresholds related to the field stage in `src/raser/stages/field/__init__.py`, `src/raser/core/field/`, and `src/raser/lifecycle/workflow.py`:

| Constant name | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| `HAS_DEVSIM` | `importlib.util.find_spec("devsim") is not None` | None | `core/field/solved.py` (imported by `stages/field/__init__.py`); whether `devsim` is installed in the current environment |
| Fallback fluence without irradiation | `0` | $\text{cm}^{-2}$ | `core/device/build_device.py`; default fluence when the device JSON has no `"irradiation"` section |
| `per` dimension mapping | `{1: "cm^2", 2: "cm", 3: "device"}` | None | `_capacitance` in `stages/field/__init__.py`; normalization basis for specific capacitance written into `<voltage>V.cv.json` according to `my_d.dimension` |
| Default `area_factor` | `1.0` | 1D $\text{cm}^2$, 2D $\text{cm}$, 3D dimensionless | `_capacitance` in `stages/field/__init__.py`; default conversion factor when `area_factor` is omitted from the device JSON |
| Preserved DEVSIM parameters | `("direct_solver", "solver_callback")` | None | `_empty_devsim` in `stages/field/__init__.py`; global parameter names preserved across `devsim.reset_devsim()` |
| `_STARTS` | `4` | attempts | `_run_again` in `lifecycle/workflow.py`; maximum attempts to relaunch a waiting command after a cluster job completes |
| `_PAUSE` | `30` | $\text{s}$ | `_run_again` in `lifecycle/workflow.py`; delay between retry attempts when relaunching a waiting command on a cluster |
| `_WAITING_DEPTH` | `8` | levels | `_start_again` in `lifecycle/workflow.py`; maximum recursion depth for chained cluster relaunches of waiting commands (`RASER_RESUBMIT_DEPTH`) |

### Entry Routing and Target Resolution

When executing `raser field [path] [options...]`, routing proceeds in the following order:

1. **Establish project context**: `register` attaches the execution entry point to the parser. `cli/raser.py` infers the target's project root with this stage's `project_of(target)` and enters `project_root_context` (the rules for a bare device name are under "Device or project path" above; see [Common Infrastructure (`supports`)](../supports/README.md) for path resolution; omitting the path uses the current folder). If `--draw <device>` is present, first reject unsupported solve/import/batch/preview options (`-b/--batch`, `-t/--test`, `--dry-run`, non-default `-mem`, `-iv`, `-cv`, `-wf`, `-umf`, `-bias`, `-irr/--irradiation_flux`, `--mode`, `-ext/--extract`, `-flip`, `--tcad-trapping`) as well as a positional `<path>`, then build the mesh of that device, draw the two figures, and return without solving.
2. **Detect target type (`run(kwargs)`)**: A target written as a path (`supports.paths.is_path_input`) that is not there raises `FileNotFoundError(f"{target}: no such file or directory")` first. Then check whether an experiment `config.json` exists under the target path:
   - **False (device name or device path)**: A new run first reads the device definition and calls `signal_device` for validation if the `direct_edep` key is present; given a bare device name, it hands `FIRST_SETTINGS` (`{"field.mode": "full", "field.irradiation_flux": null}`) to `execute`, used when `config.json` is not there. With `-ext` it first finds the bias of this run with `tcad.bias_of` (the voltage on the bias electrode, which is `field.device.bias.electrode` of `config.json`, else `bias.electrode` of the device file); the direct options `-bias`, `-irr` and `--mode` go to `execute` as `field.voltage`, `field.irradiation_flux` and `field.mode` of this run (see [Options and Configuration Keys](#options-and-configuration-keys)). Then locate `field/` of the project step 1 decided and enter field-node solving using the `field` section settings.
   - **True (existing experiment folder)**: Read `config.json`, preserving file and parsing errors.
3. **Reject the field folder itself**: For a field folder, check that `device` is a nonempty string and direct the user to `raser field <device>`; report an invalid device in the configuration.
4. **Prepare shared fields for an experiment**: First reject `-ext`, `--tcad-trapping`, `-flip`, then reject `-iv`, `-cv`, `-wf`, `-umf`, `-bias`, `-irr`, `--mode`; other run options remain available. For a registered application with its own `field.*` settings, suggest its command in the target directory; for ordinary experiments suggest `raser field <device>` (for TCAD import options, `raser field <device> -ext=<file>`), and for unregistered workflows list only the refused options. Then load the experiment class, enter its project and component context, and invoke `make_shared`:
   - First check the layout of the views as an experiment command does: when `<experiment>/analysis` or `<experiment>/points.json` is a real folder, `points` is not a folder, or `points/latest` or `points/.<seed_label>` is not a symlink, raise `SystemExit` and solve nothing; `--dry-run` too.
   - Expand target scan points from the experiment's sectioned `config.json` (read-only), leaving `config.json` **unchanged**.
   - Collect the shared field requirements across all scan points.
   - If `kwargs["dry_run"]` is true: check `ready(options, files) is not None` point by point, print `f"{root}: {piece.name} {state} for {options}"` (`state` is `"ready"` or `"to be made"`), and return.
   - Otherwise call `_make_shared` to solve all unready shared field nodes.

### Node Fingerprint, Locking, and Process Launch

When solving a field node, input checking, locking, and job-process launch follow this order:

1. **Extract fingerprint items for solver switches (`settings(kwargs)`)**: First validate `--tcad-trapping` (passing it without `-ext`/`--extract` raises `ValueError`). Initialize `imported = None`; if TCAD import is enabled (`kwargs.get("input") is not None`), compute the full 64-character lowercase hexadecimal SHA-256 digest of `Path(kwargs["input"]).read_bytes()` and assign it to `imported`. Return `{"umf": bool(kwargs.get("umf")), "imported": imported}`; every TCAD import **always** adds `"tcad_trapping": <mode>` (default `"tdr"` too) and `"flip": bool(kwargs.get("flip"))`: an old node without them — whose trapping rates may be recombination rates — is not reused because its fingerprint matched, and `-flip` does not share a node with no flip. When neither UMFPACK nor TCAD import is enabled, this is `{"umf": False, "imported": None}`; DEVSIM field nodes that are not TCAD imports are unaffected.
2. **Check node fingerprint and reuse**: Hash the setting values used by the `field` stage (including bias, irradiation fluence, field mode, the experiment's own field settings, and the linear-solver/TCAD switches returned by `settings`; the planned `field` mesh-selection option is not yet implemented) together with the parts of the device component file read by `field` (the device `"field"` section, plus device attributes, top-level and first-level nested JSON keys, and external mesh file SHA-256 hashes recorded into `"read"` by `Reading`) to produce `<node_id>`. Among the setting values, the bias of a TCAD import is the voltage on the biased electrode that `tcad.bias_of` reads from the TDR file, and the irradiation fluence is what `_flux_of_run` returns:
   - If the corresponding field node already exists under `work/<device>/field/nodes/<node_id>/` and has completed solving, reuse it directly; if the current code version differs from `node.json`, print a notice and still reuse the result.
   - If solving or completing subtasks is needed, acquire an individual lock on that node (partially written nodes carry the `.part` suffix and are renamed to their final name upon completion; `find` skips directories with the `.part` suffix) and record inputs, code version, and run status in `node.json`. For a node that already has its final name: a TCAD import calls `_complete_import` when `_weighting_written(folder, device, asked["voltage"])` is false, where `tcad.complete_weighting(kwargs["input"], my_d, folder, kwargs["bias"], kwargs["flip"], threads=kwargs.get("threads"))` writes the weighting-field files that are lacking from the same file, and prints `f"{folder}: the weighting field of {kwargs['input']} at {bias} V"`; when it is true it prints `f"{folder}: already solved"`; other devices solve the subtasks the node lacks in place.
3. **Launch the job and build the child command**
   - `job_runtime_command(kwargs)` appends an explicit `--threads <N>` after the arguments from `job_command(kwargs)`. Only the child job receives this setting. It does not affect the fingerprint of the shared run folder `field/runs/shared_<id>/`.
   - For a single target without `jobs` and without `-b`, call `_run_job` directly in the current process through `_logged`; for multiple targets or `jobs=1` (passed by chain `start` so DEVSIM loads only in a separate subprocess or cluster job) without `-b`, spawn an isolated subprocess; with `-b`, submit to the cluster.
   - When launching an isolated subprocess or cluster job, `job_command(kwargs)` appends the direct CLI flags (`-iv`, `-cv`, `-wf`, `-umf`, `-flip`, `-ext=<abspath>`, `-bias=<V>`) to the child command `raser field <path>`.

### Job Solving Dispatch

Holding the node lock, a field-solving job enters `solve(kwargs)` and executes in the following strict order:

1. **Validate `field.mode`**:
   - If `kwargs["mode"] == "fast"` and `not HAS_DEVSIM`, print `f"devsim is not installed: the field of {kwargs['det_name']} is found in the fast mode, not the full one"`.
   - If `kwargs["mode"] != "full"`, raise `NotImplementedError(f"the {kwargs['mode']} mode of a field is not there yet: only field.mode 'full' is")`.
2. **External TCAD import branch**: If `kwargs["input"] is not None`, call `_import(kwargs)`:
   - Construct `my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])`;
   - Call `bias = tcad.import_field(kwargs["input"], my_d, kwargs["_run_path"], kwargs["bias"], kwargs["flip"], trapping=_tcad_trapping(kwargs), threads=kwargs.get("threads"))` to import bulk fields (default `tdr` reads only paired custom `TrappingRate_n`/`TrappingRate_p` datasets in `s^-1`/`1/s` and marks trapping unavailable when absent without silent fallback; explicit `--tcad-trapping lifetime` computes `1 / eLifetime` and `1 / hLifetime` from `s` datasets), generate conductive regions, solve weighting fields for each readout electrode, and update `axes`, `read`, `trapping`, and `solved` in the node record;
   - Print `f"{kwargs['_run_path']}: the field of {kwargs['input']} at {bias} V"` and return immediately (skipping `_solved` checks and UMFPACK loading).
3. **Select linear solver and resolve bias and solver config**:
   - If `kwargs["umf"]` is true, import `devsim.umfpack.umfshim` to set this process's DEVSIM linear solver to UMFPACK.
   - `_bias(kwargs)`: returns `float(kwargs["bias"])` ($\text{V}$) if `kwargs["bias"] is not None`, otherwise `signal_device(kwargs["_files"]["device"], kwargs["det_name"]).voltage` ($\text{V}$).
   - `_solver(kwargs)` recursively merges the loaded `field.solver` settings into a copy of `SOLVER`. The stage also loads the old and new device records before comparing their `field` settings.
4. **Plan subtasks and skip completed ones**:
   - Build `named` in order: add `"iv"` if `kwargs["iv"]`, `"cv"` if `kwargs["cv"] is not None`, and `"wf"` if `kwargs["wf"]`.
   - Set `cv_at = _bias(kwargs)` (when `kwargs["cv"] is True`) or `kwargs["cv"]` ($\text{V}$).
   - Call `_solved(kwargs, asset, at)` to read `"solved"` from the current field node record and evaluate:
     - `have["iv"] = _bias(kwargs) in solved.get("potential", [])`;
     - `have["cv"] = cv_at in solved.get("capacitance", [])`;
     - `have["wf"] = _bias(kwargs) in solved.get("weighting", [])`, and `_weighting_written` is true: `Potential_<V>V.pkl` and `Capacitance_<V>V.json` of every readout electrode are there.
   - Set `left = [part for part in (named or ["iv", "cv", "wf"]) if not have[part]]`. If `left` is empty, print `f"{kwargs['_run_path']}: already solved"` and return.
5. **Solve remaining subtasks sequentially and reset DEVSIM state**: Iterate `done, part in enumerate(left)`:
   - When `done > 0`, call `_empty_devsim()`: read `"direct_solver"` and `"solver_callback"` if present in `devsim.get_parameter_list()`, call `devsim.reset_devsim()`, and restore those two parameters in DEVSIM.
   - When `part == "cv"`, call `_capacitance(kwargs)`:
     1. Set `my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])`, `voltage = _bias(kwargs)` (when `kwargs["cv"] is True`) or `float(kwargs["cv"])` ($\text{V}$), and `folder = Path(kwargs["_run_path"])`;
     2. Call `value, frequency = saved_point.capacitance(my_d, folder, voltage, _solver(kwargs), threads=kwargs.get("threads"))` to load `folder / f"{float(voltage)}V.devsim"` (raising `FileNotFoundError` if missing);
     3. Build `point = {"voltage_V": voltage, "specific_capacitance_pF": value, "per": {1: "cm^2", 2: "cm", 3: "device"}[my_d.dimension], "area_factor": float(my_d.device_dict.get("area_factor", 1.0)), "frequency_Hz": frequency}`;
     4. Write `point` to `folder / f"{voltage}V.cv.json"`, call `save_solved(str(folder), "capacitance", voltage)` to update the node record, and print `point`.
   - When `part` is `"iv"` or `"wf"`, call `_ramp_or_weighting(kwargs, cv=not named, wf=(part == "wf"))`, merging `target=kwargs["det_name"]`, `bias=_bias(kwargs)`, `cv`, `wf`, `solver=_solver(kwargs)`, and `_field_directory=kwargs["_run_path"]` before passing to `solver_section.main`.
6. **Atomic persistence and cluster wakeup**: After `solve` returns, finalize the partially written `.part` node and update its run status. When running in a cluster job environment (`RASER_CLUSTER_JOB` is non-empty), `_start_again` reads the list of downstream commands waiting on this field: for each waiting entry, if `RASER_RESUBMIT_DEPTH < _WAITING_DEPTH` (`8`), it retries up to `_STARTS` (`4`) times at intervals of `_PAUSE` (`30` $\text{s}$) with depth `+1` to re-execute `raser <command>` under `entry["cwd"]`, removing the entry from the waiting list once relaunch succeeds.

### Shared Field Checking, Completion, and Handoff in the Simulation Chain

The eight-stage simulation chain and multi-device experiments interact with shared field nodes through `chain.py` and `stages/field` in the following steps:

1. **Experiment class assembly and device view switching (`_of`)**:
   - Each experiment class declares its stages, devices, and device roles (such as device under test and reference device), without specifying setting values. Along the chain, `current` reads `deposit` and `field` nodes, `readout` reads `current` and `field` nodes, followed sequentially by `digitizer`, `trigger`, `reconstruction`, and `analysis`. Multi-device experiments switch configuration and component views to the corresponding device via `_of(kwargs, device)`.
2. **Resolve run irradiation fluence (`_flux_of_run(my_d, options)`)**: If the `field` section specifies an irradiation fluence, return `float(...)` ($\text{cm}^{-2}$); otherwise return `float(my_d.irradiation_flux)` (`0.0` $\text{cm}^{-2}$ when there is no irradiation section). When the fluence is not `0` and `my_d.irradiation_model is None`, raise `ValueError(f"{my_d.det_name} has no irradiation_model: its field cannot be solved at the irradiation flux {flux:g}")`.
3. **Check shared field node readiness (`ready(options, files)`)**:
   - Take `device = files["device"]` and call `asked = _settings(options, device)` for the setting values of the point: bias, irradiation fluence from `_flux_of_run`, `field.mode`, the linear-solver switch, and the TCAD import file.
   - Call `find(asked, device)` to look under `work/<device>/field/nodes/` for a completed node with the same setting values whose `read` still agrees with the device (`changed(read, my_d)` compares `"attributes"`, `"keys"`, and SHA-256 hashes of external mesh `"files"` item by item), then verify that `solved.potential` contains the bias and, when the experiment takes the weighting field (one that runs the field alone does not), that `solved.weighting` contains it too and that `weightingfield/<electrode>/Potential_<V>V.pkl` and `Capacitance_<V>V.json` of every readout electrode are there; return `None` if no node is found or any check fails, or the field node directory `folder` if ready.
4. **Deduplicated completion and waiting (`_make_shared` and `start`)**:
   - The main command iterates over the shared fields required by all pending scan points, deduplicating by device and `field`-section settings; whenever a requirement has not been started in this invocation and `ready(options, files) is None`, it calls `start(kwargs, options, files)`:
     1. Builds `raser field <device> -bias <bias> --mode <mode>` arguments, with `-iv` for a field-only experiment and `--threads <N>` when specified, and hands the job the whole device file as the scan point resolved it, under `"files"` of an internal overlay (`overlay["set"]["field.irradiation_flux"]` is the fluence of the point, `null` when it is the device file's; the field settings of the experiment's own go as one object in `overlay["set"]["field.own"]`), without writing back to the experiment config; the job (`execute(..., register=False)`) does not read the field's own `config.json` and has one point, in the folder `field/runs/shared_<id>/`, where `<id>` is the fingerprint of the settings, device file and `job_command` options of the point (computed like a node ID, excluding `--threads`): solves with the same inputs share a folder, and solves with other inputs each have a `run.json` of their own. When the field has no `config.json`, the job writes the one the first `raser field <device>` writes (`FIRST_SETTINGS`), for `raser status` to read; one that is there (an empty `{}`, a broken symlink and an older format included) is neither read nor changed.
     2. Sets `batch=kwargs["batch"]`, `mem=kwargs["mem"]`, `jobs=1` (ensuring execution in an isolated subprocess or cluster job where DEVSIM loads exclusively), `_argv` (`None` when the fluence differs from the device file's or the experiment has field settings of its own, otherwise the command words), `_first_settings=FIRST_SETTINGS`, `_entry_command_prefix=("field",)`, `overlay=overlay`, and `_waiting=kwargs.get("_waiting")` (non-empty only under `-b`).
     3. Prints `"solving the field first: " + " ".join(["raser", *words])` (with `field.irradiation_flux=<value>` when the fluence differs from the device file's, and the field settings of the experiment's own, in brackets at the end) and launches the field solve.
   - If `start` raises `Running` because another process holds the node lock, `_make_shared` prints `f"{piece.name}: {running}"` and skips it; the main command subsequently sees `ready` return `None`, moves the corresponding downstream jobs into the waiting state, and prints the waiting message.
   - When neither `-b` nor `--dry-run` is active, `ready(options, files)` is rechecked after `start` returns; if still `None`, raises `RuntimeError(f"{piece.name} was made in this process and is still not ready for a point of {root}: waiting would not help")`.
5. **Parameter table recording, view symlinking, and in-job verification (`chain._field`)**:
   - Once the shared field node is ready, the main command records that field node's `<node_id>` in the parameter table of the run, points the symlink `<point>/field` in the generation of views to that field node, and passes `<node_id>` as an upstream node ID to `current` and `readout` for their node fingerprint calculations.
   - When a job runs the `field` check, `_field(kwargs, device)` first switches to the target device view via `_of(kwargs, device)` and calls `ready(kwargs, kwargs["_files"])`; if it returns `None`, raises `FileNotFoundError(f"no field of {kwargs['det_name']} ready for this run: solve it with `raser field {kwargs['det_name']}`")`.
   - When a `current` or `readout` job finds the field it reads (`folder_of(kwargs)`), the mode is `field.mode`: the bare name `mode` these stages see is `trigger.mode`; when running inside a chain job that passes the upstream field stamp recorded in `run.json`, it also verifies that the ready field node ID matches that stamp, raising `FileNotFoundError` if none was recorded or the IDs differ.

## Software Implementation

### Source File Responsibilities

- `src/raser/stages/field/__init__.py`: Implements `raser field` (`fld`) command registration and entry routing (`register`, `run`), field-solving dispatch (`solve`, `settings`, `job_command`, `job_runtime_command`), solving helpers and single-point capacitance output (`_solver`, `_bias`, `_solved`, `_ramp_or_weighting`, `_capacitance`, `_import`, `_empty_devsim`), and shared-field readiness checking and completion interfaces for the simulation chain (`_flux_of_run`, `ready`, `start`).
- `src/raser/stages/chain.py`: Connects `field` to downstream `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis` in the simulation chain, providing single/multi-device view switching `_of`, field readiness verification `_field`, and `field_only`, the slice of an application that runs the field alone.
- `src/raser/lifecycle/` (`workflow.py`, `slices.py`): Manages sectioned `config.json` loading, making and publishing the table node and the generations of views `points/<generation>/<point>/<stage>/<job>`, node fingerprint calculation and `node.json` I/O, per-node locking and `.part` atomic persistence, shared-field pre-checks and deduplicated completion (`make_shared`, `_make_shared`), as well as local process wrapping and cluster wakeup of waiting commands (`_start`, `_run_job`, `_start_again`).
- `src/raser/core/field/` (`solved.py`, `reading.py`, `solver_section.py`, `saved_point.py`, `tcad.py`, `save_milestone.py`, `circuit_parameters.py`, `device_circuit.py`): Low-level modules used by this stage and downstream circuits, providing `HAS_DEVSIM` and reading of a field node's record, capacitance, and undepleted layer (`solved.py`), tracked device-parameter comparison (`Reading`, `changed`), default solver configuration and DEVSIM entry point (`SOLVER`, `main`), single-point capacitance solving (`capacitance`), Sentaurus TDR import (`import_field`), solve-status updating (`save_solved`), and parametrized device equivalent-circuit construction.

### Core Data Structures

| Data structure | Field | Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `settings` dict | `umf` | `bool` | None | Whether the UMFPACK linear-solver switch is enabled |
| `settings` dict | `imported` | `str \| None` | None | Full 64-character SHA-256 hash of the TCAD-imported TDR file, or `None` if not importing |
| `settings` dict | `tcad_trapping` (TCAD imports only) | `str` | None | `"tdr"` (default) or `"lifetime"` for a TCAD import, participating in the field node fingerprint |
| `settings` dict | `flip` (TCAD imports only) | `bool` | None | Whether a TCAD import reverses its coordinate columns (`-flip`), participating in the field node fingerprint |
| `point` capacitance dict | `voltage_V` | `float` | $\text{V}$ | Bias voltage of the single-point small-signal capacitance solve |
| `point` capacitance dict | `specific_capacitance_pF` | `float` | 1D $\text{pF/cm}^2$, 2D $\text{pF/cm}$, 3D $\text{pF}$ | Mesh specific capacitance (device capacitance in 3D) |
| `point` capacitance dict | `per` | `str` | None | Normalization basis for specific capacitance: `"cm^2"`, `"cm"`, or `"device"` |
| `point` capacitance dict | `area_factor` | `float` | 1D $\text{cm}^2$, 2D $\text{cm}$, 3D dimensionless | Device area or length conversion factor (defaults to `1.0`) |
| `point` capacitance dict | `frequency_Hz` | `float` | $\text{Hz}$ | Small-signal AC solve frequency |

## Interface

### Options and Configuration Keys

The command is `raser field [path]`: omitting the path uses the current folder, while providing a path accepts a relative or absolute path, which may be a device name, a device project path, or an experiment folder path containing `config.json`; passing a field folder itself aborts. `raser field --draw <device>` solves nothing: it reads no experiment settings, builds the mesh written in the `mesh` section of the device file and writes two figures into `work/<device>/plots/`: `mesh.png`, the shape of the mesh (in one dimension the depth of each node on the horizontal axis and its distance to the next node on the vertical axis, both linear, the triangular mesh in two, the triangular facets on the surface of the device in three), and `mesh_doping.png`, the net doping $N_D-N_A$ on each mesh node, coloured by concentration: the node values are interpolated linearly over the mesh's triangles in two dimensions, and in three over its tetrahedron faces on the node layer nearest the middle of the y range, onto a regular grid finer, across and in depth, than the smallest triangle, and needing more than $5\times10^7$ pixels for it is an error that gives the rows and columns needed, the lateral extent of the narrowest triangle and the depth extent of the flattest; a three-dimensional figure notes the y of that layer in the frame, and a layer with no tetrahedron face on it is an error. Two-dimensional depth meshes and three-dimensional sections put the device lateral coordinate $x$ across and the depth down from 0 at the top; two-dimensional lateral meshes (`mesh.plugin` is true, such as a column-electrode cell) draw the physical $x$-$y$ plane ($x$ across, $y$ upward from 0 at the bottom). Devices with multiple semiconductor regions read every region that carries a `NetDoping` model, skip undoped air regions, and interpolate each region onto the shared doping grid; any non-finite `NetDoping` value (NaN or Inf) raises a `ValueError` naming the variable and the device. A device whose device file has `"mesher": "sde"` in its `mesh` section takes its mesh from a Sentaurus TDR file; RASER builds no mesh of its own for it, and the command exits with the error `<device>: its mesh is "mesher": "sde", read from a Sentaurus TDR file; RASER builds no mesh of it to draw`. A device whose `mesh` section holds only `tcad_mesh` or `plugin`, none of the meshes RASER builds (`gmsh_mesh` or `2D_mesh` in two dimensions, `gmsh_mesh` in three), exits the same way: `<device>: its mesh is "<key>", which RASER does not build; RASER draws no mesh of this kind`. Standalone solves use the direct options `-bias`, `-irr`, `--mode`, `-iv`, `-cv`, `-wf`, `-umf`, `-ext`, and `-flip`. Shared run and cluster options `-b`/`--batch`, `-t`, `-mem`, `--dry-run` are documented in [Command-Line Interface (`raser`)](../cli.md) and [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md); combining `-b`/`--batch`, `-t`/`--test`, `--dry-run`, non-default `-mem`, or standalone field solving/import options (`-iv`, `-cv`, `-wf`, `-umf`, `-bias`, `-irr`/`--irradiation_flux`, `--mode`, `-ext`/`--extract`, `-flip`, `--tcad-trapping`), or internal job options (`--generation`, `--run-id`, `--job-dir`, `--job-index`) with `--draw` exits with an error.

`raser field` accepts `--threads <N>` for devices and experiment folders and rejects it with `--draw`. The positive integer `N` sets the DEVSIM assembly thread count directly and can exceed four. It also applies to `-cv` saved-point restores, HEMT solves, TCAD imports and completion of missing weighting fields. The default uses the smaller of the process affinity count and batch CPU limits. Concurrent local field workers divide those CPUs equally, round down and use one to four threads each. Current CLI commands solve fields serially. See [assembly thread selection](../core/field.md).

Experiment folders and cluster submissions forward an explicit count to the field job. `--threads` stays out of `config.json`, `run.json`, the field node's `node.json`, saved `*.parameters.json` files and the `field/runs/shared_<id>/` fingerprint. Changing only the thread count reuses the same field node and shared run folder without resubmitting a queued or running job.

`raser field` accepts `--threads <N>` for devices and experiment folders and rejects it with `--draw`. The positive integer `N` sets the DEVSIM assembly thread count directly and can exceed four. It also applies to `-cv` saved-point restores, HEMT solves, TCAD imports and completion of missing weighting fields. The default uses the smaller of the process affinity count and batch CPU limits. Concurrent local field workers divide those CPUs equally, round down and use one to four threads each. Current CLI commands solve fields serially. See [assembly thread selection](../core/field.md).

Experiment folders and cluster submissions forward an explicit count to the field job. `--threads` stays out of `config.json`, `run.json`, the field node's `node.json`, saved `*.parameters.json` files and the `field/runs/shared_<id>/` fingerprint. Changing only the thread count reuses the same field node and shared run folder without resubmitting a queued or running job.

Settings in the `field` section are read from the experiment's `config.json` (writing a list in `config.json` scans those values). The code keeps no defaults (except the `field/config.json` a first field of a bare device name writes, see "Device or project path" above): the "Value in example" column shows what `examples/HPK-Si-PiN/signal/config.json` sets; if `config.json` is missing a required key, an error is raised naming the missing `"section.key"`.

| Section.key | Value in example | Unit | Meaning |
| --- | --- | --- | --- |
| `field.voltage` | `200.0` (uses `bias.voltage` from the device file when set to `null`) | $\text{V}$ | Target bias voltage (`float`); when a field is missing, chain commands invoke `raser field` with `-bias <value> --mode <mode>`; during TCAD import, verifies the TDR contact voltage or specifies the bias when absent in the TDR |
| `field.irradiation_flux` | `null` (uses the irradiation fluence from the device file, or `0` if the device file has no irradiation block) | $\text{cm}^{-2}$ | Irradiation fluence (`float`, $1\ \text{MeV}$ neutron-equivalent fluence); a fluence other than `0` needs an irradiation model in the device file |
| `field.mode` | `"full"` | None | Field acquisition mode: `"full"`, `"semi_fast"`, or `"fast"`; currently only `"full"` is implemented |

In a standalone `raser field <device>`, `-bias`, `-irr` and `--mode` are `field.voltage`, `field.irradiation_flux` and `field.mode` of this run, over the value or the scan of that key in `config.json` before the points are laid out (for this run only, not written back): with `field.voltage` written `[100, 200]` and the command giving `-bias 150`, one point is planned, at `150 V`. `field.voltage` is the bias of the device file, `bias.voltage`; a `config.json` that gives another value with `field.device.bias.voltage` is an error at planning, saying both are the bias of the device and it is given once. With no `field.mode` (left out or `null`, and no `--mode`), planning stops, `--dry-run` too, with `config.json has no field.mode`. A TCAD file imported with `-ext` has one bias: `tcad.bias_of` finds it first (the contact voltage the TDR records on the bias electrode, which is `field.device.bias.electrode`, else `bias.electrode` of the device file; an error when `-bias` gives another; without one in the TDR, `-bias` is needed), and that bias is `field.voltage` of this run; a bias scan in `config.json` is not laid out.

A standalone `field/config.json` is written in the eight sections, as an experiment's is; besides `voltage`, `irradiation_flux` and `mode`, its `field` section accepts the optional key `bandgap_narrowing`, which only the standalone `field` accepts (the `field` section of another experiment that writes it is an error when its config is read). It overrides the device file's silicon bandgap-narrowing model (omitting it keeps the device file's value; setting `"Slotboom"` or `null` overrides it and feeds into the device `Reading` fingerprint, creating a new node when the effective value differs and reusing the existing node when it matches; validation follows [../core/device.md](../core/device.md)). The field settings an experiment has of its own (such as `drain_bias` of `raser hemt`) are handed to the job of a shared field only and are not a key of `field/config.json`: `own` in its `field` section is an error when the config is read. Example:

```json
{
  "workflow": "field",
  "device": "HPK-Si-PiN",
  "field": {
    "voltage": null,
    "irradiation_flux": null,
    "mode": "full",
    "bandgap_narrowing": "Slotboom"
  },
  "deposit": {},
  "current": {},
  "readout": {},
  "digitizer": {},
  "trigger": {},
  "reconstruction": {},
  "analysis": {},
  "names": {}
}
```

(To sweep both states, write `"bandgap_narrowing": ["Slotboom", null]` in the `field` section; when the override differs from the device file's resolved value, the view point name is prefixed with `bandgap_narrowing_<value>_` and the value is recorded in `field/points.json`, keeping both scan points distinct. When a downstream experiment automatically launches `raser field` for a shared field, it hands the job the whole device file as the experiment resolved it; the job reads no settings of a standalone `field/config.json`, and its bandgap narrowing is that of this device file.)

The `field` section also has the following categories of settings, which do the following:

- **Mesh (planned design, not yet implemented)**: Supporting multiple meshes per device selected by settings in the `field` section is planned; the current implementation has no such `field` option and reads the single `mesh` section from the device JSON directly.
- **Subtasks**: IV sweep ramps from `0 V` to the target bias to solve electric potential and electric field and output IV curves; single-point capacitance reloads that bias from an existing `<V>V.devsim` to perform a small-signal capacitance solve and write `<V>V.cv.json`; weighting field reads `Conductive_<V>V.pkl` at the same bias to solve weighting fields for all readout electrodes and stores the capacitance of each to the other electrodes (strip electrodes repeated at one pitch also compute inter-strip mutual capacitance), which the readout takes as the junction capacitance. When none of the three is enabled, a full solve is run: a bias sweep with CV along the sweep, the single-point capacitance at the target bias, then weighting fields.
- **UMFPACK**: Loads `devsim.umfpack.umfshim` before solving to switch to the UMFPACK linear solver.
- **TCAD import**: Given a Sentaurus TDR file (`-ext`/`--extract`), skips the DEVSIM bias sweep, imports bulk fields, and solves weighting fields on its mesh; coordinate flip (`-flip`) is used only with TCAD import, reversing node coordinate column order (2D plots swap the `x` and `y` axes, and 3D reverses `points[:, ::-1]`, as the conductive part and weighting field do); `--tcad-trapping {tdr,lifetime}` selects the TCAD trapping-rate mode (valid only with `-ext`, raising `ValueError` otherwise): default `tdr` strictly reads paired custom `TrappingRate_n`/`TrappingRate_p` datasets in `s^-1` or `1/s` (recording `trapping.by_bias.<V>.available = false` for that bias and omitting trapping pickles when absent, removing the old files and plot of that bias on re-import, so enabling trapping downstream raises `ValueError`), while explicit `--tcad-trapping lifetime` requires strictly positive finite `eLifetime`/`hLifetime` in `s` and writes `1 / eLifetime` and `1 / hLifetime`. The experiment-folder entry reads the configuration and identifies a field folder before rejecting these import options.
- **Direct options for an experiment folder**: `raser field <experiment folder>` rejects `-iv`, `-cv`, `-wf`, `-umf`, `-bias`, `-irr`, and `--mode`; `--batch`, `-mem`, and `--dry-run` remain available.

Single-job execution per field node, fixed subtask order `iv → cv → wf`, computing CV along the sweep in a full solve, supporting only `"full"` for `field.mode`, the list of DEVSIM reset-preserved parameters, and the cluster wakeup retry count and recursion-depth cap are hardcoded.

Keys read by `field` from the device file:

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `field.solver` | `SOLVER` (see [Field Solving and Loading (`core/field`)](../core/field.md)) | Subkey-dependent | Deeply merges onto and overrides the solver configuration `SOLVER` |
| `area_factor` | `1.0` | 1D $\text{cm}^2$, 2D $\text{cm}$, 3D dimensionless | Device area/length conversion factor written by `_capacitance` into `<V>V.cv.json` |

### Files Read and Written

The shared field node files below reside inside `<field_node_dir>` (i.e., `work/<device>/field/nodes/<node_id>/`, or `examples/<device>/field/nodes/<node_id>/` when running examples in place; while being written, the directory carries the `.part` suffix and an individual lock), and are referenced by experiments via the parameter table and `<point>/field` in a generation of views.

#### Files Directly Read and Written by This Stage

- **Input files read**:
  - Device JSON (`device.json` inside the project or built-in component `<device>.json`): read by this stage; the parts used by `field` enter the field node input fingerprint and are recorded in `node.json`.
  - `<experiment_folder>/config.json`: full configuration file sectioned into eight stages; its `field` section and experiment settings are read during `raser field <experiment_folder>` or when chain commands complete shared fields.
  - TCAD-imported TDR file (Sentaurus TDR, HDF5): read in full by `settings` to compute its 64-character SHA-256 hash, and read by `tcad.import_field` for mesh, electrode voltages, and bulk fields.
  - `<field_node_dir>/<voltage>V.devsim` and `<field_node_dir>/Conductive_<V>V.pkl`: read respectively by the single-point capacitance (`saved_point.capacitance`) and weighting-field (`solver_section.main`) subtasks.
- **`work/<device>/field/config.json`** (writer: this stage, once, only when it is not there): the field's own config, written in the eight sections as an experiment's is (see [Experiments, scan points, and seeds](../lifecycle/experiments.md)), with `voltage`, `irradiation_flux` and `mode` in its `field` section and `{}` for the other seven. Its `field` section is `{"voltage": null, "irradiation_flux": null, "mode": "full"}` when a first field of a bare device name writes it, as in `examples/HPK-Si-PiN/field/config.json`, and is the same when it is written while a shared field is solved for another experiment.
- **`<field_node_dir>/node.json`** (writers: lifecycle node management and field-solving job): JSON object recording verbatim the field node's inputs (the setting values used by the `field` stage and the parts of the device component file used, from which the fingerprint is computed), along with the code version and run status.
- **`<field_node_dir>/<voltage>V.cv.json`** (filename keeps float format, e.g. `200.0V.cv.json`; writer: single-point capacitance subtask `_capacitance`): JSON object containing `voltage_V` (`float`, $\text{V}$), `specific_capacitance_pF` (`float`, 1D $\text{pF/cm}^2$, 2D $\text{pF/cm}$, 3D $\text{pF}$), `per` (`str`, `"cm^2"`/`"cm"`/`"device"`, None), `area_factor` (`float`, 1D $\text{cm}^2$, 2D $\text{cm}$, 3D dimensionless), and `frequency_Hz` (`float`, $\text{Hz}$).
- **Device parameter circuit diagram assets (planned design, not yet implemented)**: Outputting annotated device parameter circuit diagrams (junction capacitance, coupling capacitance, and undepleted-layer values) under `work/<device>/field/` by the `field` stage is planned; the current implementation writes no circuit diagram files, writing only data files such as weighting-field capacitance `weightingfield/<electrode>/Capacitance_<V>V.json` and `<V>V.undepleted.json` (for DEVSIM solves with a `z` axis), from which `readout` assembles the device equivalent circuit at runtime (single-point capacitance is written separately to `<voltage>V.cv.json`).
- **`work/<device>/field/points.json` and `work/<device>/field/points/<point>`** (writer: this stage): the parameter table and the views of the fields. `points.json` is an object keyed by point name; each point has `values` (the values of `voltage`, `irradiation_flux` and `mode`) and `node` (the node ID); `points/<point>` is a symlink to `../nodes/<node_id>`.
- **`<experiment_folder>/points/<generation>/points.json` and `<experiment_folder>/points/<generation>/<point>/field`** (writer: lifecycle experiment scheduler): `points.json` links to the experiment parameter table node `nodes/table/<node_id>/points.json`, one row per scan point, recording scan-axis values and each stage's node ID including `field`; `<point>/field` is a symlink view pointing to `../../../../field/nodes/<node_id>`.

#### Field Data, Archives, and Plots Written by `core/field`

Inside `<field_node_dir>`, `.pkl` files and `Capacitance_<V>V.json` drop the decimal point for integer biases (such as `Potential_200V.pkl`), whereas nonzero `.devsim`, `.dd`, and all `.undepleted.json` and `.cv.json` files retain float formatting (such as `200.0V.undepleted.json`), and zero-bias archives are named `0V.devsim` and `0V.dd`. Bulk-field `.pkl` files (`Potential`, `Electrons`, `Holes`, `TrappingRate_n`, `TrappingRate_p`, `Conductive`, and `NetDoping_0V.pkl`, or `NetDoping_<V>V.pkl` under TCAD), undepleted-layer files `<V>V.undepleted.json`, DEVSIM and Tecplot archives (`0V`/`<V>V.devsim`, `0V`/`<V>V.dd`, `last_solvable.dd`, `<det_name>.dat`, `converted.devsim`) written during DEVSIM bias sweeps (at `0 V`, every `saved_voltage_interval` checkpoint, and target bias) or TCAD imports; weighting fields `weightingfield/<electrode>/Potential_<V>V.pkl` and `weightingfield/weightingfield.dat` written by the weighting-field subtask (including full solves) or TCAD imports; electrode capacitances `weightingfield/<electrode>/Capacitance_<V>V.json` written by the weighting-field subtask (including full solves) or TCAD imports; IV/CV curve data (`simIV*`, `simCV*`) and multi-dimensional field profile plots (1D ones are stored in `plots/`: `iv`, `cv`, `doping`, `potential_<V>V`, `electric_field_<V>V`, `trapping_rate_<V>V`, `weighting_potential_<electrode>_<V>V`, `weighting_field_<electrode>_<V>V`, each with `.png` and `.pdf`); and the [outputs of devices handed to another solver](../apps/hemt.md#outputs)—their internal formats, keys, shapes, types, and units, as well as physical solving and interpolation details, are documented in [Field Solving and Loading (`core/field`)](../core/field.md).
