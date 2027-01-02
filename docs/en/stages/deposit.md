# Energy Deposition Stage (`stages/deposit`)

`src/raser/stages/deposit.py` is dispatched by `raser deposit` (short alias `raser dep`) of [Simulation Chain and Stage Entry Points (`stages`)](README.md) or by benchmark and application experiment commands, standing at the front of the eight-stage simulation chain alongside the shared [Field Solving Stage (`stages/field`)](field.md). This stage reads the `deposit` section of `config.json`, the device definition `files["device"]` from [Detector Components (`components/device`)](../components/device.md), and the Geant4 setup script `files["g4setup"]` and the particle source or beam configuration `files["source"]` named by the setup's `source` block from [Energy Deposition Components (`components/deposit`)](../components/deposit.md). It invokes [Device Model (`core/device`)](../core/device.md) to construct a `Detector` instance, then calls [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md) to simulate particle energy deposit steps inside the detector and convert deposited energy into electron-hole pairs, writing `deposit.h5` and `node.json` under the node directory `nodes/deposit/<node_id>/` (and optionally drawing the Geant4 geometry and track plot `g4_geometry.png` inside the node), with the view symlink `[points/<point>/]deposit/[<job>/]` pointing to that node. The written deposit-step coordinates, times, energies, and electron-hole pair counts are passed downstream to the [Carrier Transport and Induced Current Stage (`stages/current`)](current.md) for carrier drift, while each event's earliest deposit time (`truth`) is passed to the [Statistical Analysis Stage (`stages/analysis`)](analysis.md) for time-resolution computation.

## Behavior

### Running the Deposit Stage Standalone and Node Reuse

`raser deposit` (or `raser dep`) runs up through the `deposit` stage on the experiment in the current folder or at the given path. The command syntax is:

```bash
raser deposit [path]
raser dep [path]
```

Omitting the path operates on the current experiment folder; passing a relative or absolute path targets an experiment folder containing `config.json`. In standard mode, the `deposit` stage computes a fingerprint as `<node_id>` from the setting values used by this stage, the parts of the component files it uses, and the slice random seed (derived on the deterministic parameter tree via `numpy.random.SeedSequence` from the master seed, job index, slice name `"deposit"`, and only the scanned parameters read by `deposit`; see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md#seeds)), then runs particle transport and ionization conversion using that seed; each node is locked individually, carries the `.part` suffix while partially written, and is renamed upon completion to the final node directory `nodes/deposit/<node_id>/` containing `deposit.h5` and `node.json` (which records the inputs, including `inputs.seed` and `job.seed` in plaintext, the code version, and run status). When `deposit.plots` is greater than `0` and a Geant4 source (`"beam"` or `"decay_source"`) is used, the same Geant4 run uses the offscreen driver `TSG_OFFSCREEN` to render the device, surrounding setup, and tracks of the first `deposit.plots` recorded events into `g4_geometry.png` under that node's output directory; the picture has a white background; for a standard setup the viewing angle is $(70^\circ, 25^\circ)$, the camera targets the centre of the bounds of all slots and objects, the empty beam gap from the source to the first slot stays outside the picture, and non-detector `objects` are drawn as wireframes; a `gdml_import` setup keeps the viewing angle $(150^\circ, 140^\circ)$ and the whole scene of `vis.mac`. The program also stores the parameter table as the node `nodes/table/<node_id>/points.json` and points the symlink `[points/<point>/]deposit/[<job>/]` in the generation of views of this run to `../../../../nodes/deposit/<node_id>`. In subsequent full-chain or downstream stage runs across any scan point or invocation, any `deposit` node with an identical input fingerprint is reused; upstream `deposit` nodes unaffected by a downstream scan (such as a `field.voltage` scan) share one node automatically (computed once); reverting settings points the view back to the old node; if the code version differs from the one recorded in `node.json`, only a notice is printed and existing results are still reused. See [Slices and Reruns](../lifecycle/slices.md) for node and reuse rules.

For example, running `2` energy-deposition jobs for the `signal` experiment on device `HPK-Si-PiN`, recording `200` valid events per job (as configured in `signal/config.json` of the built-in template `HPK-Si-PiN`):

```bash
raser deposit HPK-Si-PiN/signal -s 2 --seed 1
```

The command stops at `deposit` and writes `deposit.h5`, `node.json` and `plots/g4_geometry.png` under `./HPK-Si-PiN/signal/nodes/deposit/<node_id>/`. This generation remains under `.views/`, leaving the published results unchanged.

When running a full-chain bias scan (for example, with `"voltage": [100, 200]` set in the `field` section of `./my-PiN/signal/config.json`):

```bash
raser signal my-PiN -s 2 --seed 1
```

The example uses `device_alone`, `fano = true` and the built-in `decay/Sr90` point source with a copper collimator. Since `deposit` does not read `field.voltage`, the 100 V and 200 V scan points share deposit nodes for the same seed, computed once per job index. Use different `--seed` values for independent samples. For a job recording 200 valid events, `generated_events` in `deposit.h5` counts downstream replays, `recorded_events = 200`, `emission_probability` gives the whole-block exit probability and `require = "any"`. The table lists datasets and example shapes.

| Dataset name | Example shape | Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `event` | `(200,)` | `int64` | None | Geant4 event ID of each recorded event |
| `count` | `(200,)` | `int64` | steps | Number of deposit steps contained in each recorded event |
| `primary_count` | `(200,)` | `int64` | particles | Primaries per recorded event |
| `primary_dx`, `primary_dy`, `primary_dz` | `(P,)` | `float64` | dimensionless | World direction cosines of each primary |
| `primary_track_id` | `(P,)` | `int64` | dimensionless | Geant4 primary track number within the event |
| `detector` | `(5476,)` | `object` (variable-length string) | None | Logical volume name of the detector containing the deposit step |
| `x`, `y`, `z` | `(5476,)` | `float64` | `μm` | Local coordinates of the deposit-step midpoint (step start coordinates under `cflm`) |
| `x_start`, `y_start`, `z_start` | `(5476,)` | `float64` | `μm` | Local coordinates of the deposit-step start (optional columns) |
| `track_id`, `parent_id`, `pdg` | `(5476,)` | `int64` | None | Geant4 track ID, parent track ID, and PDG code of the deposit step (optional columns, written by default for Geant4 steps) |
| `t` | `(5476,)` | `float64` | `s` | Global time of the deposit step |
| `e` | `(5476,)` | `float64` | `MeV` | Deposited energy |
| `pairs` | `(5476,)` | `float64` | pairs | Converted number of electron-hole pairs |

Here `5476` is the sum of `count` across the `200` recorded events; `x`, `y`, `z`, etc. are stored flattened across deposit steps, and the `current` stage slices them back into per-event deposit-step lists using `count` and passes `pairs` to the carrier drift calculation.

Here `P = sum(primary_count)` includes every exit particle from each replayed decay. New Geant4 jobs automatically record directions and IDs of primaries launched after filtering. A directly emitted nuclide at rest retains one ID with all three direction components set to `NaN`. Each `toy_mip` event records one world direction without an ID. With zero recorded events the corresponding columns are empty. Lasers and CFLM omit all primary columns. Reused historical nodes may lack these optional columns. Use the [primary direction and local slope API](../core/deposit.md) to distinguish missing truth, multiple primaries, directionless primaries and grazing incidence.

### Running by Recorded or Generated Events and Early Exit on Zero Events

A single job chooses exclusively between `deposit.events_per_job` and `deposit.generated_per_job`. With `deposit.events_per_job`, the particle source keeps generating events until the number of recorded events satisfying the recording condition (total deposited energy inside each slot's active layer is nonzero and falls within its energy window, and passes `deposit.require` and `deposit.coincidence_window_ns`) reaches the target count (generating at most `deposit.generated_limit` source events). With `deposit.generated_per_job`, the particle source generates the fixed number of source events and stops; the actual number of valid recorded events may be lower than that count, or even `0`.

When a single job records `0` valid events (for instance, generating a small number of events with `deposit.generated_per_job` where none hit the device or fall within the energy window), the `deposit` stage still writes `deposit.h5` recording `generated_events` inside the node, and then raises `Ended` to terminate the job early. The lifecycle catches this exception, records the early-exit state, and skips all downstream stages for that job.

### Static Layout Diagram (`--draw`)

`raser deposit --draw [experiment]` draws a static layout diagram of the setup and source from configuration alone, starting no Geant4 and reading no random seed. Without a target, it reads `config.json` in the current experiment directory. A target can be an experiment directory, a device name or an application name. A built-in template is copied into the current directory on first use. A device name selects its `signal` experiment.

```bash
raser deposit --draw HPK-Si-PiN
raser dep --draw HPK-Si-PiN/timeres
```

The command reads `config.json`, the `g4setup` used by the `deposit` section (`along_beam` slot positions, facings and tilts, device geometry and front/back metal layers, `box`/`tube`/`ellipsoids` support and phantom objects, and `source.at`/`source.towards` placement), and the resolved `source` component. `beam`, `decay_source`, and `toy_mip` all draw; the laser configuration of `tct` draws from its source configuration without a `g4setup`, whereas custom sources lacking a `g4setup` coordinate map write their source parameter notes from unit and coordinate metadata without drawing a fictional origin beam trajectory; an experiment that builds its own Geant4 world (such as `cflm`) hands in its own layout function in place of the general drawing below, described on its page. Matplotlib draws a 3D oblique main view from the Geant4 viewpoint ($\theta = 70^\circ$, $\varphi = 25^\circ$) on the left with one scale along $x$, $y$ and $z$, an equal-scale `y-z` side view at the upper right and, when the device is much smaller than the side view, an equal-scale zoom below it, all with axes in `mm`, a legend below, and setup and source notes on the right (particle types and energies, nuclides, collimator dimensions, GDML file and digest, slot and object lists). The side view draws every slot and object, the collimator outline and bore, a source star, and an emission direction arrow. When the source lies more than `2.5` times the apparatus span upstream of the first item (such as `5 m` in `pimg`, `1 m` in `hbf`, or `17 mm` in `signal`), the side view crops to the apparatus and marks the upstream source distance and the beam entry projected onto the visible window at its true slope, and the transverse view also marks the upstream source. `ellipsoids` (such as the `head_phantom` head) are drawn as ellipses with their inner shells; a `gdml_import` setup is checked by reading the GDML digest before drawing, the figure and notes name the GDML file, and the device box represents its envelope.

The figure is written to `<experiment>/deposit_vis/plots/g4_geometry.png` and the path is printed. The node ID is the first 12 hexadecimal digits of the SHA-256 of canonical `inputs`, which holds `slice="deposit_vis"`, `version=3`, and under `components` all device snapshots by position, the setup snapshot (including the script digest and `gdml.sha256` where applicable), and the resolved source snapshot (with the configuration snapshot for lasers or custom sources). A matching full fingerprint, `done` state and nonempty PNG allow direct reuse; otherwise the command waits for the node lock, checks again, renders and verifies the image before publishing the node, and a failed render removes its own `.part` directory. The preview starts no simulation, generates no deposits, reads or writes neither `emission.h5` nor `deposit.h5`, and does not read `deposit.plots`. Scans of the setup, source, laser, `field.device`, or device settings, and multi-valued lists of setup or source, are rejected (`raser deposit --draw requires a single value for <key>, not a scan`); `deposit --draw` rejects `-b/--batch`, `-t/--test`, `--dry-run`, `-s/--jobs`, `--seed`, `-mem`, and `--run-job`, and no longer accepts the `--driver` option. To view the Geant4 figure with recorded-event tracks, set `deposit.plots > 0` and run `raser deposit`.

## Rules

### Built-in Constants and Chain Configuration Constants

The table below lists all built-in constants and module-level configuration constants related to the `deposit` stage in `src/raser/stages/deposit.py`, `src/raser/stages/chain.py`, and `src/raser/stages/stage_commands.py`:

| Constant name | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| `DEPOSIT_KEYS` | `("g4setup", "events_per_job", "generated_per_job", "generated_limit", "edep_min", "edep_max", "require", "coincidence_window_ns", "fano", "plots")` | None | `stages/chain.py`; tuple of setting keys belonging to the `deposit` stage for computing node fingerprints (plus per-slot overrides `<slot>.edep_min` and `<slot>.edep_max`); a `direct_edep` slot is placed in the setup and has its own energy window as any other slot, and an experiment whose slots are all `direct_edep` has these settings only |
| `COMPONENTS` | `{"g4setup": "deposit.g4setup", "afe": "readout.amplifier", "cable": "readout.cable", "digitizer": "digitizer.device", "trigger": "trigger.device"}` | None | `stages/chain.py`; mapping from component kinds (corresponding to `components/<kind>/`, with `deposit` using `g4setup/`) to the setting keys naming them in the standard simulation chain |
| `READERS` | `{"g4setup": read_g4setup, "afe": read_afe, "cable": _read_cable}` | None | `stages/chain.py`; mapping of custom readers for non-JSON component kinds |
| `STAGES["deposit"]` | `("dep", "the energy deposited by the source")` | None | `stages/stage_commands.py`; short alias and help text for the `raser deposit` subcommand |

### Stage Command Target Resolution and Dispatch (`stage_commands.py`)

When running `raser deposit [path]` (or `raser dep [path]`), `stage_commands.run("deposit", kwargs)` proceeds through the following steps:

1. **Resolve target path (`_experiment(target)`)**:
   - `named_project` finds a project or copies its built-in template. An application uses its project root and a device defaults to its `signal` directory. Explicit relative paths start in the calling directory.
   - If `config.is_file()` is true, reads the JSON as `record` and returns `(folder.resolve(), record["workflow"].split(), record.get("device"))`.
2. **Validate that the target experiment class includes the `deposit` stage**:
   - Looks up the experiment class corresponding to the target experiment (each benchmark or application is a Python class inheriting from the `raser` experiment base class that declares which stages it comprises) and collects its list of stage names `names`.
   - Checks whether `"deposit"` is in `{name.split(".")[0] for name in names}`. If not (i.e., the target experiment class does not include a `deposit` stage), raises `SystemExit`:
     ```text
     <folder>: the experiment <workflow> has no deposit slice; its slices: <names>
     ```
     Cause: that experiment does not include a `deposit` stage; use one of the stage names listed at the end of the message or run the original experiment command instead.
3. **Construct run options and expand cluster target path**:
   - `active_project_root` selects the project. With `--draw` the command calls `deposit.draw` in the project and experiment component context and returns without scheduling jobs.
   - Constructs `options = {**kwargs, "det_name": device, "until": "deposit", "_entry_command_prefix": (words[0],)}`.
   - If `(folder / "config.json").is_file()` is true, takes `argv = kwargs.get("_argv") or []`, replaces any token equal to `kwargs["target"]` with `str(folder)`, and stores it in `options["_argv"]`.
4. **Enter project context and experiment directory to run**:
   - Saves the current directory `here = os.getcwd()` and enters `project_root_context(project, kwargs["_components_of"][words[0]])`.
   - If `folder.is_dir()` is true, executes `os.chdir(folder)`; invokes `execute(workflow, options)` to launch the lifecycle, and restores the original working directory via `os.chdir(here)` in a `finally` block.

### Assembling the `deposit` Stage in the Simulation Chain and Helper Callbacks (`chain.py`)

1. **Integration into the eight-stage chain and execution entry point (`_deposits`)**:
   - The eight-stage simulation chain consists in order of `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`. `deposit` has no upstream stages, reads `DEPOSIT_KEYS` settings along with the `"g4setup"` component definition (`files["source"]` is read from the setup's `source` block, see the next step), and as a measurement stage includes its random seed in the node fingerprint.
   - The default execution callback `_deposits(kwargs)` executes `from . import deposit` at runtime and calls `deposit.deposits(kwargs)` (experiments with custom deposition such as `cflm` pass their own `deposit` function while keeping the stage name `"deposit"`).
2. **Loading the `g4setup` script snapshot (`read_g4setup(selector)`)**:
   - When preparing the `files["g4setup"]` component snapshot to record in node inputs, the main command invokes `READERS["g4setup"]` (i.e., `read_g4setup`).
   - If `selector` is an explicit path ending in `.json`, or if traversing `component_roots()` for `g4setup/<selector>.py` encounters a `g4setup/<selector>.json` file in the first matching root, raises `ValueError`:
     ```text
     ValueError: <stale>: a g4setup is a script now; write it as <name>.py with its keys in G4SETUP
     ```
     Cause: Geant4 setups have been migrated to Python scripts; rewrite it as a `.py` file exporting a `G4SETUP` dictionary and remove the `.json` file from the same directory.
   - Once validated, reads the `.py` file's byte stream, computes its SHA-256 hash, executes it in an isolated module namespace, and returns `{**module.G4SETUP, "file": str(selector), "sha256": module.SHA256}`.
   - For `geant4_model` set to `"gdml_import"`, RASER resolves `gdml.file` after applying the overrides in `config.json`. Planning, including `--dry-run`, records the file content SHA-256 in `files["g4setup"]["gdml"]["sha256"]`. Both this digest and the script digest contribute to the deposit node fingerprint. Changing a material at the same path changes the node ID. A missing path setting or an unreadable file raises `ValueError`. A missing file raises `FileNotFoundError`. Planning loads neither Geant4 nor PyROOT and leaves other setup snapshots unchanged.
   - The deposit stage checks the planned digest before writing results. Geometry construction checks it again. A missing file or a digest mismatch stops the job before the deposit node is published.
3. **Reading the setup's source (`files["source"]`)**:
   - Takes `files["g4setup"]["source"]`: `name` points to the source component `source/<name>.json` (component lookup follows the same rules as other components); keys other than `name`, `at`, and `towards` override same-named keys of the source component; `at` and `towards` stay in the setup. The result is `files["source"]`, passed as the `source` argument of `simulate_deposits`.
   - In `config.json`, writing `"g4setup": {"name": "<setup>", "source": "<source component name>"}` replaces only `name` while keeping the setup's `at` and `towards`; writing `"source": {"<key>": <value>}` (or `"source": {"name": "<source>", "<key>": <value>}`) overrides one key inside the source component.

### Single-Job `deposit` Stage Execution Flow (`deposit.py`)

Upon entering the `deposit` stage of a single job, the lifecycle has already written the `deposit` slice's deterministic parameter-tree seed (in $[1, 2^{31}-1]$, derived via `numpy.random.SeedSequence` from the master seed, job index, slice name `"deposit"`, and the scanned parameters read by `deposit`; upstream `deposit` nodes unaffected by a downstream scan share one node automatically, and a different `--seed` gives independent upstream events) into `kwargs["seed"]` (see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md) for sectioned configuration, scan expansion, and parameter-tree seeding rules). Each node is locked individually, carries the `.part` suffix while partially written, and is renamed to `nodes/deposit/<node_id>/` only upon completion. `deposits(kwargs)` executes in the following strict order:

1. **Construct the device model and read event-count options**:
   - Reads `files = kwargs["_files"]` and constructs the device object with `my_d = bdv.Detector(kwargs["det_name"], files["device"])`.
   - Reads `events = kwargs.get("events_per_job")` and `generated = kwargs.get("generated_per_job")`.
2. **Validate mutual exclusion of recorded vs. generated event counts**:
   - If `(events is None) == (generated is None)` is true (both are `None` or both are non-`None`), immediately raises `ValueError`:
     ```text
     ValueError: events_per_job (<events>) and generated_per_job (<generated>): a job records a number of events or generates one, so exactly one of them is set
     ```
     Cause: a job may specify either a target recorded event count or a generated event count, not both or neither (for example, after manually editing the `deposit` section of `config.json`); set exactly one of them in the configuration or command.
   - Validates that `events`, `generated`, and `kwargs["generated_limit"]` are positive non-boolean integers (rejecting booleans, floats such as `2.5` or `2.0`, and strings such as `"2"`), and sets `limit = int(kwargs["generated_limit"])`. With `null` for `deposit.generated_limit`, the main command raises `config.json has no deposit.generated_limit` before any job starts.
3. **Prepare the regular track plot and event count with `_picture(kwargs)`**
   - `_picture` reads `drawn = int(kwargs["plots"])`.
   - If `not drawn` (i.e., `drawn == 0`), returns `(None, 0)`.
   - If `drawn != 0`, prepares the image output path `plots/g4_geometry` inside this stage's node output directory `nodes/deposit/<node_id>/` and returns that path together with `drawn`.
4. **Call `write_simulated_deposits` to simulate and persist**:
   - Calls `output(kwargs, "deposit")` to obtain the `deposit.h5` output path inside `nodes/deposit/<node_id>/`.
   - Constructs `windows` per slot (each slot defaults to `(deposit.edep_min, deposit.edep_max)`, with either bound overridden when `deposit.<slot>.edep_min` or `deposit.<slot>.edep_max` is given), and reads `require = kwargs["require"]` and `coincidence_window_ns = kwargs.get("coincidence_window_ns")`.
   - For a source with `collimator`, `writer = write_replayed_deposits` starts a separate downstream process and supplies `write_simulated_deposits` with a lazy `Replay` stream there. Other sources use `writer = write_simulated_deposits` directly.
   - Replay reads or generates block 0 alone. Only when a later requested block is missing does it estimate how many blocks remain for `generated_per_job` or `events_per_job`, using mean exit and recorded counts per completed block. In recorded-event mode, `generated_limit` also bounds the estimate. After an empty block or without usable statistics, it generates just the requested block. Each batch is limited to 80 blocks and the [CPU and memory budget](../supports/README.md). Each Geant4 child is budgeted at 1.5 GiB, just over twice the 738248 KiB peak RSS measured for 200000 Sr90 decays.
   - Independent subprocesses generate the missing blocks in parallel. Each block has its own lock and is published atomically. Any child failure fails the job. Replay consumes blocks in order and lists only those used in `node.json` under `emission_blocks`. Unused blocks remain in the shared cache and do not enter the job's statistics.
   - Calls `recorded = writer(output(kwargs, "deposit"), devices, files["source"], files.get("g4setup"), None if events is None else int(events), kwargs["seed"], windows, require, coincidence_window_ns, kwargs["fano"], None if generated is None else int(generated), generated_limit=limit, picture=picture, drawn=drawn)` (`devices` is `{"Device": my_d}` for a single device).
   - According to `files["source"]["kind"]`, `write_simulated_deposits` runs Geant4 transport (`"beam"`, `"decay_source"`) or straight-line minimum-ionizing-particle calculation (`"toy_mip"`), filters valid events by `windows`, `require`, and `coincidence_window_ns`, converts energy to electron-hole pairs via `ionized_pairs`, writes results into `deposit.h5`, and returns the recorded event count `recorded`.
5. **Check recorded event count and finalize node persistence**:
   - If `not recorded` (i.e., `recorded == 0`), executes `raise Ended`. The lifecycle catches `Ended`, records the early-exit status, and skips all subsequent stages for this job.
   - If `recorded > 0`, `deposits(kwargs)` returns `None`; the lifecycle renames the finished `.part` node to the final node directory `nodes/deposit/<node_id>/` (containing `node.json`), and creates the symlink `[points/<point>/]deposit/[<job>/]` in the generation of views of the run.

## Software Implementation

### Source File Responsibilities

- `src/raser/stages/deposit.py` provides `draw`, which reads the configuration snapshots and calls the static layout drawing `core/deposit/static_draw.py:draw_layout`, and `deposits` for regular jobs. The latter calls `write_simulated_deposits` and raises `Ended` when no event was recorded.
- `src/raser/core/deposit/static_draw.py` draws the static layout diagram from configuration alone (3D oblique main view from the Geant4 viewpoint, equal-scale `y-z` side view and zoom, `mm` axes, legend, and notes) without starting Geant4.
- `src/raser/stages/chain.py` defines `DEPOSIT_KEYS`, `COMPONENTS` and `READERS`, and dispatches regular jobs via `_deposits`.
- `src/raser/stages/stage_commands.py` registers `raser deposit` (alias `dep`) and `--draw`, resolves the experiment and selects either the static layout preview or a regular run.
- `src/raser/stages/files.py`: Implements `output(kwargs, name)` and `plots(kwargs, name)`, returning the output paths of `deposit.h5` and plots inside the `deposit` stage node.

### Core Data Structures

| Data structure | Field name | Type or fixed value | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `files["g4setup"]` (return value of `read_g4setup`) | Keys of `G4SETUP` | `dict` | `μm`, degrees, `g/cm^3` | Dictionary entries exported by `G4SETUP` in the setup script (including `maxstep`, `along_beam`, `materials`, `objects`, etc.) |
| `files["g4setup"]` (return value of `read_g4setup`) | `"file"` | `str` | None | Supplied `deposit.g4setup` component name or `.py` file path |
| `files["g4setup"]` (return value of `read_g4setup`) | `"sha256"` | `str` | None | 64-character hexadecimal SHA-256 digest of the setup script byte stream |
| `kwargs` (input dict to `deposits`) | `"det_name"` | `str` | None | Detector name passed to `Detector(det_name, files["device"])` |
| `kwargs` (input dict to `deposits`) | `"_files"` | `dict` | None | Component snapshot dictionary containing `"device"`, `"source"`, and optional `"g4setup"` |
| `kwargs` (input dict to `deposits`) | `"seed"` | `int` | None | Random seed derived by the lifecycle for this stage ($[1, 2^{31}-1]$) |
| `kwargs` (input dict to `deposits`) | Keys of `DEPOSIT_KEYS`, plus `<slot>.edep_min` and `<slot>.edep_max` | `str \| int \| float \| bool \| None` | events, `MeV`, `ns` | Effective settings for this stage after merging the `deposit` section of `config.json` with command-line arguments (see Interface table below) |

## Interface

### Command-Line Options and Configuration Keys

Only the parameters, CLI options, and `config.json` `deposit`-section keys listed below are user-configurable in this stage (shared run parameters `-s`, `--seed`, `-b`, `-t`, `-mem`, `--dry-run` are documented in [Command-Line Interface (`raser`)](../cli.md) and [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md)). Parameters are written in `config.json` (with lists in the `deposit` section scanned by Cartesian product, such as `"source": ["decay/Sr90", "bunch"]` inside `deposit.g4setup`). Parameters outside this table (such as stage name `"deposit"`, offscreen driver `TSG_OFFSCREEN` for standard runs, node paths, and image filename `g4_geometry.png`) are hardcoded. Regular deposit settings come from the `deposit` section of `config.json` and enter the `deposit` node fingerprint and `node.json`. Changing any of them, including `deposit.plots`, causes `deposit` and all downstream stages to compute new nodes. For configuration keys in the table, "Value in example" shows the value written in `signal/config.json` of the built-in template `HPK-Si-PiN`, with different values from other examples in parentheses; all of these keys (including `deposit.require`) must be written in `config.json`, and if a key is missing, an error is raised naming the missing `section.key` (per-slot overrides `deposit.<slot>.edep_min` and `deposit.<slot>.edep_max` inherit the un-slotted values when omitted). For CLI option rows, the column shows the value used when the option is omitted.

| Section.Key or CLI option | Value in example | Unit | Meaning |
| --- | --- | --- | --- |
| `[path]` (positional argument for `raser deposit` / `dep` only) | Current folder | None | Path to an experiment folder containing `config.json` (defaults to the current folder when omitted) |
| `deposit.g4setup` | `"device_alone"` (`"time_resolution"` in the `timeres` example) | None | Geant4 setup script name (looked up as `<name>.py` under component directory `g4setup/`; see [Energy Deposition Components (`components/deposit`)](../components/deposit.md)) or `.py` file path; defines the source, slots, and surrounding objects arranged along the beam (`along_beam`), maximum step length `maxstep` (`μm`), and the setup's `source` block (source component name `name` and optional world placement `at` and `towards`) |
| `deposit.g4setup.source` | `"decay/Sr90"` (`name` of the setup's `source` block; `"bunch"` in the `bmos` example) | None | Replaces the whole source: particle source or beam component name (looked up as `<name>.json` under component directory `source/`; see [Energy Deposition Components (`components/deposit`)](../components/deposit.md)) or JSON file path; supports `"beam"`, `"decay_source"`, and `"toy_mip"`; the setup's `at` and `towards` is kept |
| `deposit.g4setup.source.<key>` | None (not overridden when absent) | per key | Overrides one key of the source component, for example `deposit.g4setup.source.activity`; any key other than `name`, `at`, and `towards` can be written |
| `deposit.events_per_job` | `200` (`10000` in the `timeres` example, `1000` in the `telescope` example) | events | Number of valid deposit events to record per job (integer not less than `1`); the particle source keeps generating events until this count is recorded inside the device (bounded by `deposit.generated_limit`); mutually exclusive with `deposit.generated_per_job`; write `null` when `deposit.generated_per_job` is used |
| `deposit.generated_per_job` | `null` (unused) | events | Total number of events generated by the particle source per job (integer not less than `1`), used instead of `deposit.events_per_job`; the source stops after generating this fixed count, and the actual recorded count inside the device may be lower or `0` |
| `deposit.generated_limit` | `10000000` | events | Maximum number of source events a job is allowed to generate to reach `deposit.events_per_job` recorded events (integer not less than `1`) |
| `deposit.edep_min` | `null` (no lower bound) | `MeV` | Lower bound on total deposited energy applied to all slots when no slot prefix is given (`null` disables checking); total deposited energy inside a slot's active layer must be greater than `0` and at least this value to count as a hit |
| `deposit.edep_max` | `null` (no upper bound) | `MeV` | Upper bound on total deposited energy applied to all slots when no slot prefix is given (`null` disables checking); total deposited energy inside a slot's active layer must be at most this value to count as a hit |
| `deposit.<slot>.edep_min` | Omitted (inherits `deposit.edep_min`) | `MeV` | Per-slot lower bound on total deposited energy for the named slot, overriding the un-slotted `deposit.edep_min`; `null` disables lower-bound checking for that slot |
| `deposit.<slot>.edep_max` | Omitted (inherits `deposit.edep_max`) | `MeV` | Per-slot upper bound on total deposited energy for the named slot, overriding the un-slotted `deposit.edep_max`; `null` disables upper-bound checking for that slot |
| `deposit.require` | `"any"` | None | Slot logical expression for recording events, using slot names as operands and `AND`, `OR`, and parentheses as operators (`AND` binds tighter than `OR`), with `"any"` and `"all"` as shorthand for `OR` and `AND` over all slots; setting `"ref AND dut"` in `timeres` saves downstream computation at the cost of losing events for comparing other trigger conditions, see [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md#recording-conditions-for-multiple-devices) |
| `deposit.coincidence_window_ns` | `null` (no timing cut) | `ns` | Timing window width (positive number, or `null` for no timing cut); an event is recorded only if `deposit.require` evaluates to true when counting only slots whose hit times fall within some interval $[t_0, t_0 + W]$ of this width |
| `deposit.fano` | `true` | None | Controls whether Fano fluctuation sampling is enabled for ionized electron-hole pairs: `true` or `false` (`false` uses the mean number of ionized pairs directly) |
| `deposit.plots` | `100` (`0` in the `timeres` and `cflm` examples, `1` in `bmos`) | events | Per-job plots drawn by `deposit` itself: when greater than `0`, Geant4 sources render the geometry and tracks of the first `N` recorded events offscreen (`g4_geometry.png`) during standard runs; `0` disables plotting. `current` plots are controlled by `current.plots`; see [Carrier Transport and Induced Current Stage (`stages/current`)](current.md) |
| `--draw` | Off | None | Draw the static layout of the setup and source from configuration alone, starting no Geant4 and accepting neither `--seed` nor `--driver`. |

The `deposit` stage currently neither reads nor forwards `observers` from an experiment class, and does not include the digest of a callback file in the `deposit` node fingerprint. An experiment script that needs `observers` (for example `WatchedEnergy` or `PrimaryStart`) must call the core entry points `simulate_deposits` or `write_simulated_deposits` directly (see [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md#entry-points-for-experiment-scripts)); how to write an observer is described in the "Experiment script entry points" section of that page.

Terminal errors raised when options are misconfigured or fail at runtime:

- **Unsupported `"kind"` in the source component named by `deposit.g4setup.source`**:
  ```text
  ValueError: no simulation of deposits for a source of kind '<kind>'; known: ['toy_mip', 'beam', 'decay_source']
  ```
  Cause: `"kind"` in the source JSON is not among the three supported types; check the component file and change `"kind"` to a valid value.
- **`deposit.g4setup` points to or matches a legacy `.json` file**:
  ```text
  ValueError: <stale>: a g4setup is a script now; write it as <name>.py with its keys in G4SETUP
  ```
  Cause: setup definitions have moved to Python scripts; rewrite it as a `.py` file exporting a `G4SETUP` dictionary and remove any leftover `.json` file from the same directory.
- **Conflict or out-of-range value for `deposit.events_per_job` and `deposit.generated_per_job`**:
  - Both unset or both set at runtime (for example, after manual configuration edits):
    ```text
    ValueError: events_per_job (<events>) and generated_per_job (<generated>): a job records a number of events or generates one, so exactly one of them is set
    ```
    Set exactly one of the two in the configuration or command.
  - Non-integer value (booleans, floats such as `2.5` or `2.0`, or strings such as `"2"`):
    ```text
    ValueError: the recorded events asked for must be an integer, not <value>
    ValueError: the generated events asked for must be an integer, not <value>
    ```
  - Value less than `1`:
    ```text
    ValueError: the recorded events asked for are <number>: at least 1
    ValueError: the generated events asked for are <number>: at least 1
    ```
    Change `deposit.events_per_job` or `deposit.generated_per_job` to a positive integer at least `1`.
- **`deposit.generated_limit` reached before collecting `deposit.events_per_job`, or out-of-range value**:
  - Generation cap hit before reaching the target recorded count:
    ```text
    RuntimeError: <recorded> of the <events> events asked for were recorded when the limit of <generated> generated events was reached: <ratio> of the generated events are recorded. Ask for fewer events, or raise generated_limit
    ```
    Cause: the recording efficiency is too low (e.g., small source solid angle, thin device, narrow energy window, or strict recording condition); reduce `deposit.events_per_job`, widen `deposit.edep_min`/`deposit.edep_max` (or per-slot energy windows), relax `deposit.require` / `deposit.coincidence_window_ns`, or increase `deposit.generated_limit`.
  - Non-integer value or value less than `1`:
    ```text
    ValueError: the generated_limit asked for must be an integer, not <value>
    ValueError: the generated_limit asked for are <number>: at least 1
    ```
    Change `deposit.generated_limit` to a positive integer at least `1`.
- **`config.json` missing a required setting key or invalid recording-condition settings**:
  - If `config.json` is missing a key needed in the `deposit` section (such as `deposit.require`, `deposit.coincidence_window_ns`, `deposit.edep_min`, `deposit.edep_max`, etc.), `ValueError` is raised naming the missing `section.key` (e.g. `<config_path> has no deposit.require`).
  - If a slot's energy-window lower bound exceeds its upper bound, if `deposit.require` has a syntax error, names a non-slot operand, or leaves a slot unused, or if `deposit.coincidence_window_ns` is non-positive, `ValueError` is raised; see [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md#branches-of-simulate_deposits) for the error message formats.
- **`--draw` rejects run or driver options**: Passing `--seed`, `-b/--batch`, `-t/--test`, `--dry-run`, `-s/--jobs`, `-mem`, or `--run-job` exits with `raser deposit --draw: does not support <option>`; `--driver` has been removed from the command line and is rejected by argument parsing.
- **GDML file changed or unreadable**: The preview reads `gdml.file` again and checks its digest before drawing; a mismatch raises `ValueError` (`GDML SHA-256 mismatch ...`), and a missing file raises `FileNotFoundError`.

### Files Read and Written

A regular job writes `nodes/deposit/<node_id>/`, linked from `[points/<point>/]deposit/[<job>/]` in the view. An independent preview uses `deposit_vis`.

- **`deposit` section of `config.json` and component definitions `files["device"]`, `files["source"]`, `files["g4setup"]` (inputs; used parts recorded in `nodes/deposit/<node_id>/node.json`)**: The lifecycle reads the setting values in the `deposit` section of `config.json`, the device JSON, the setup snapshot returned by `read_g4setup`, and the source component named by the setup's `source` block together with its overriding keys, and hashes the parts used by this stage together with the measurement stage's random seed to obtain the fingerprint (`<node_id>`); the `deposit` stage reads the device, source, and setup snapshots from `kwargs["_files"]`. `files["g4setup"]` records both the script's exported `G4SETUP` and the file's `"sha256"` digest, so editing the script alters the node fingerprint and produces a new node.
- **`<emission_cache_root>/<source_name>/emission/<node_id>/emission.h5`** (defaults to `./<source_name>/emission/<node_id>/emission.h5`). Only a `decay_source` explicitly defining `nuclides` and `collimator` reads shared blocks on demand. The shared root is controlled by the `RASER_EMISSION_CACHE` environment variable: when set and non-blank after stripping whitespace, it expands `~` via `expanduser()` (resolving relative paths against `calling_folder()`) and resolves to its real path; when unset or blank, it falls back to the command’s calling folder; both branches are checked with `refuse_in_templates`, refusing the built-in templates directory. The `RASER_EMISSION_CACHE` path never enters the emission or deposit node fingerprint or `inputs` in `node.json`, so experiments in different working directories pointing to the same cache directory (or a copy of it) produce identical node IDs and reuse blocks directly across directories. On clusters, `export RASER_EMISSION_CACHE` before submitting, bind the cache directory into the container when using SIF, note that waiting commands restarted by upstream jobs inherit the restarting job's environment, and use a shared filesystem supporting cross-node `flock` if multiple compute nodes cold-generate the same block concurrently. Block identity includes `slice="emission"`, `version=3`, world material `world` and block index `block` in `settings`, the effective source (excluding paths, placement and a null cone), empty `upstream` and the block seed. Include `block_decays` for nondefault sizes only (the default size is `200_000` decays; bumping to `version=3` isolates fingerprints from legacy `version=2` `1_000_000`-decay blocks so both coexist safely in the same cache directory; compared to legacy 1M-decay blocks, single-block `emission_probability` statistical uncertainty increases by about $\sqrt{5}$, and `version=2` and `version=3` share the same block-0 seed for a given master seed and job index so their first 200k decays overlap and must not be combined as independent samples). Block zero derives its seed from the master seed `master` and job index `j` via `s0 = nodes.slice_seed(master, j, "emission", {})`, later blocks use `nodes.stage_seed(s0, f"block/{b}")`. Under the same emission cache root, source, world material, version and block size, experiments with the same master seed and job index (even in different working directories) share blocks and have correlated fluctuations. Different job indices generate independent block sequences.
- Only collimated deposit nodes add `emission_version`, `emission_seed` and non-default `block_decays`. The deposit slice keeps its own `version`. The `emission_blocks` list in `node.json` records `node`, `block`, `seed`, row interval `[first_row, stop_row)`, `emitted` and `decays` in order. Eighty consecutive empty blocks raise `RuntimeError`.
- **`nodes/deposit/<node_id>/deposit.h5` (output; written by `deposit`)**: Written in standard mode by `write_simulated_deposits` (including when `0` events are recorded), containing only events passing the recording condition (a recorded event keeps the deposit steps of all slots), and read via the view symlink `[points/<point>/]deposit/[<job>/]` by downstream [Carrier Transport and Induced Current Stage (`stages/current`)](current.md) and [Statistical Analysis Stage (`stages/analysis`)](analysis.md). HDF5 format: attributes include `generated_events` (`int`, events), `recorded_events` (`int`, events), `generated_fraction` for direct emission or `emission_probability` for replay (`float`, dimensionless, with the direct fraction equal to `1.0` for beams, toy MIPs, and sources without a cone, or $(1 - \cos(\texttt{par\_cone})) / 2$ for nuclide sources with `par_cone`), `dropped_primaries` (`int`, particles), `vetoed_events` (`int`, events), `require` (`str`, dimensionless), `edep_min.<slot>` and `edep_max.<slot>` (`float`, `MeV`) when a per-slot energy window is set, and `coincidence_window_ns` (`float`, `ns`) when a timing window is set; datasets include `(recorded_events,)` arrays `event` (`int64`, dimensionless) and `count` (`int64`, steps), plus `(sum(count),)` arrays `detector` (variable-length `str`, dimensionless; `"Device"` for a single device or the slot name for multiple devices), `x`/`y`/`z` (`float64`, `μm`, local step midpoint in standard Geant4 or local step start in `cflm`), `t` (`float64`, `s`), `e` (`float64`, `MeV`), and `pairs` (`float64`, pairs), together with optional `(sum(count),)` datasets `x_start`/`y_start`/`z_start` (`float64`, `μm`), `t_fwhm` (`float64`, `s`), and `track_id`/`parent_id`/`pdg` (`int64`, dimensionless; populated automatically for Geant4 steps) when all recorded events carry step starts, generation time widths, or track identifiers. See [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md) for the underlying `write_deposits` / `read_deposits` specification.
- Without a scan, open `<experiment>/<stage>/` directly, for example `trigger/plots/trigger_amplitude.png` or `analysis/result.json`. A scan puts each stage under `points/<point>/<stage>/`, for example `points/voltage_100/current/`. Only multiple jobs add `0/`, `1/` and so on under job-specific stages. Shared fields and point analyses have no job index. Slot names remain part of the stage name, as in `reconstruction.front1`.
- **`nodes/deposit/<node_id>/plots/g4_geometry.png` (output image; written by `deposit`)**: Written offscreen via `TSG_OFFSCREEN` by the `deposit` stage during standard Geant4 runs (when `deposit.plots > 0`, and `source["kind"]` is `"beam"` or `"decay_source"`), stored in this stage's own node output and displaying the device, surrounding setup, and tracks of the first `deposit.plots` recorded events: a white background; for a standard setup the viewing angle $(70^\circ, 25^\circ)$, the camera on the centre of the bounds of the device and surrounding setup (leaving out the empty beam gap from the source to the first slot), and surrounding objects drawn as wireframes; a `gdml_import` setup keeps the viewing angle $(150^\circ, 140^\circ)$ and the whole scene of `vis.mac`.
- **`nodes/deposit_vis/<node_id>/plots/g4_geometry.png` and the node's `node.json`** (output image and node record, written by `stages/deposit` and `core/deposit/static_draw`): `raser deposit --draw` writes the static layout diagram under the configuration fingerprint; `inputs` in `node.json` holds `slice="deposit_vis"`, `version=3`, and the device, setup, and source snapshots (plus the configuration snapshot for lasers or custom sources) under `components`, without seed, driver, or event count, and a matching full fingerprint with a nonempty PNG is reused.
