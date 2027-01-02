# Carrier Transport and Induced Current Stage (`stages/current`)

`src/raser/stages/current.py` is the 3rd stage, `current`, of the eight-stage simulation chain. It consumes the electron-hole pair depositions from the [Energy Deposition Stage (`stages/deposit`)](deposit.md) node and the field nodes solved under `<device_project>/field/nodes/<node_id>/` by the [Field Solving Stage (`stages/field`)](field.md). Using the device file, this stage constructs the device model and interpolated field, calls [Carrier Drift and Induced Current (`core/current`)](../core/current.md) to drift electron-hole pairs in the electric field and weighting field, writes the time-domain induced currents on each readout electrode into its own node `nodes/current/<node_id>/`, and draws drift-path and current plots for the first `plots` events of each job. The induced currents are passed downstream to the [Electronics Readout Stage (`stages/readout`)](readout.md); net induced charge `charge` and the pair count that entered the drift, `sensitive_pairs`, all the pairs being recorded in `pairs`, are passed to the [Statistical Analysis Stage (`stages/analysis`)](analysis.md) to compute charge collection efficiency.

Multi-row strips load the shared node through `AssembledField.from_central_section` at the effective bias and locate each point by row.

## Behavior

### Running Up to the Induced Current Stage with Automatic Upstream Completion

`raser current` (short alias `raser cur`) runs up through `current` on the experiment in the current folder or at the given path, computing missing `field` and `deposit` nodes first:

```bash
raser current [path]
raser cur [path]
```

The `current` stage of `tct` additionally convolves the standard drift result with the laser temporal pulse (see [Transient Current Technique Test (`bench/tct`)](../bench/tct.md)).

For example, running a $100\ \text{V}$ and $200\ \text{V}$ bias scan on `HPK-Si-PiN` (`"voltage": [100, 200]` in the `field` section of `config.json`, e.g. on a copy created with `raser new --from HPK-Si-PiN ./my-PiN`), with $2$ jobs per scan point and $200$ recorded events per job, stopping at the induced current stage:

```bash
raser current ./my-PiN/signal -s 2 --seed 1
```

The program first checks that field nodes for both biases exist in `./my-PiN/field/` and solves any missing ones before jobs start, storing them in `./my-PiN/field/`; it then computes `deposit` and `current` nodes for the two scan points `voltage_100` and `voltage_200`, with `points/voltage_100/current/<job>` and `points/voltage_200/current/<job>` pointing to each job's `current` node. Because `deposit` does not read `field.voltage`, both bias points automatically share `2` `deposit` nodes (one per job index, computed once), whereas `current` reads `field` and branches by bias with independent child seeds, giving `4` `current` nodes (`2` per point). Running the full `raser signal` afterward leaves these node fingerprints unchanged, reusing them directly and computing only `readout` and subsequent stages.

### Locating the Field Node and Constructing the Interpolated Field

Required fields are solved before jobs start and stored in the device project's `field/`. If the field is not ready when a job starts, the job raises:

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

This usually occurs after bypassing the main command's automatic field solve or modifying a field node midway. Follow the message by running `raser field` to solve the field for the required bias voltage and irradiation fluence, then rerun this command; the conditions a field is ready under, its node naming, and its completion are in [Field Solving Stage (`stages/field`)](field.md).

Next, this stage resolves the run's irradiation fluence (using `field.irradiation_flux` when it is not `null`, otherwise `defect.irradiation_flux` from the device file, or $0\ \text{cm}^{-2}$ if the device file has no `defect` block) and bias voltage (in $\text{V}$), and uses `folder_of` to take the field ready at that bias, irradiation fluence, and `field.mode`, constructing `DevsimField` from [Field Solving and Loading (`core/field`)](../core/field.md) to provide interpolated electric field, conductive-region flags, trapping rates, weighting potential, and the 1D planar gain interface for drift calculation.

### Zero-Deposit Events and Multi-Position Filtering by Detector

When upstream `deposit` records $0$ valid events in a job, `current` skips that job accordingly.

This stage reads energy windows from the `edep_min.<slot>` and `edep_max.<slot>` attributes of `deposit.h5`; when either bound is set, it sums the deposits of each event in the slot (MeV) and drifts events with positive energy inside the inclusive window. An omitted bound leaves that side open, and when neither bound is set no filtering is applied. An unnamed single device uses `Device`, and a named slot uses its own name. A position without eligible events writes a currents file without events and records zero events while other positions continue; downstream, `readout` still writes its noise spectra and `digitizer` fills its windows of pure noise. An empty single current slice ends the job steps that depend on it.

Without a position, if a deposit file is not marked as having ended early yet contains no recorded events (for example, after manual editing), the calculation entry point raises:

```text
ValueError: <deposits_path> holds no event: there is no current to write
```

This indicates that the input deposit file is empty or corrupted. Delete that `deposit` node and rerun.

### Event-by-Event Drift, Writing Induced Currents, and Single-Event Plotting

When deposit events exist, this stage constructs `Detector` from [Device Model (`core/device`)](../core/device.md) using the device file and filters deposit steps per event within the device boundaries and the projection of the electrode array (in multi-position runs, keeping only steps whose `detector` equals that position and writing rows only for events with deposits at that position). It advances carrier drift, thermal diffusion, irradiation trapping decay, and optional avalanche multiplication in `DevsimField`, accumulates time-domain induced currents and net induced charge on each readout electrode via the Shockley-Ramo theorem, and appends sparse rows event by event to a temporary file beside the target. The current file is replaced after all events are written and drawn. For the first `plots` events, the program removes earlier figures of the same kind and draws the drift-path plot, waveform plots for electrodes with nonzero current, and (for strip or pixel devices) the electrode collected-charge plot. Plots are stored inside this stage's own output.

After all events are written, the job log summarizes cluster and carrier counts by stop reason; if any cluster stopped in a zero-field region (`"no_field"`), a warning is logged:

```text
<clusters> clusters (<carriers> carriers) stopped where the field has no value, the first in event <event> at x, y, z = <x>, <y>, <z> um: what they would have induced further on is missing
```

This indicates that drift trajectories reached coordinates outside the field mesh, so subsequent induced current is missing. Verify that the device dimensions match the field mesh extent.

Taking job `0`'s `current.h5` at the $200\ \text{V}$ point in the example above: `current` reads `deposit.h5` ($200$ events) from the `deposit` node together with the $200\ \text{V}$ electric field and `top` electrode weighting field from the field node, writes `current.h5`, and draws `drift_path_<event>` and `current_<event>` under `plots/` inside the node for each of the first $100$ recorded events (each as `.png`, `.pdf`; `HPK-Si-PiN` is a single-electrode `pad` device; `charge_per_electrode_<event>` is drawn only for strip or pixel devices). In the legacy file shown here, the attributes (`attrs`) are `dt = 5e-12` (default time-bin width for 1D devices, in $\text{s}$) and `electrodes = ['top']` (list of readout electrode names), and the datasets (`datasets`) are:

| Dataset name | Example shape | Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `event` | `(200,)` | `int64` | None | Geant4 event ID of each recorded event |
| `t0` | `(200,)` | `float64` | $\text{s}$ | Left edge time of the first time bin |
| `count` | `(200,)` | `int64` | bins | Number of time bins for each event |
| `pairs` | `(200,)` | `float64` | pairs | Total input electron-hole pairs before multiplication |
| `sensitive_pairs` | `(200,)` | `float64` | pairs | Pairs generated inside the device in the non-conductive region above the electrode array that actually participate in drift |
| `carriers_without_field` | `(200,)` | `float64` | carriers | Total untrapped carriers that stopped upon encountering a zero-field region (`"no_field"`) |
| `charge` | `(200, 1)` | `float64` | $\text{C}$ | Signed net induced charge per electrode |
| `stored` | `(200,)` | `int64` | electrodes | Number of electrodes with nonzero current stored in each event |
| `index` | `(196,)` | `int64` | None | Indices of stored electrodes in `electrodes` ($196$ of the $200$ events produced nonzero current) |
| `current` | `(245196,)` | `float64` | $\text{A}$ | 1D average induced current concatenated across time bins for all stored electrodes |

`index` has length `196`, meaning $196$ of the $200$ recorded events wrote induced current into `current`, while the remaining $4$ were zero across all time bins. Downstream readers slice `index` and `current` using `stored` and `count`, reconstructing unstored electrodes as zero.

The two figures below do not come from the $200$-event sample of the table above but from a separate run with $50$ events per job (the copy `./my-PiN`, event `1055` of job `0` at the $200\ \text{V}$ point).

![HPK-Si-PiN single-event carrier drift path](../../images/current/drift-path-HPK-Si-PiN.png)

Single-event carrier drift path plot for `HPK-Si-PiN`: top shows 3D trajectories inside the device bulk; bottom shows deposit points, electron trajectories, and hole trajectories in the $x$-$z$ plane (coordinates in $\mu\text{m}$).

Drawn by `raser signal my-PiN -s 2 --seed 1` (`my-PiN` copied with `raser new --from HPK-Si-PiN`, with `field.voltage` set to `[100, 200]` and `deposit.events_per_job` to `50` in its `config.json`): the `plots/drift_path_1055.png` of the `current` node of job `0` at `200 V`.

![HPK-Si-PiN single-event induced current](../../images/current/event-HPK-Si-PiN.png)

Single-event induced current on the `top` electrode of `HPK-Si-PiN`, showing the electron component, hole component, and total induced current versus time (horizontal axis `Time [ns]`, vertical axis `Current [μA]`).

Drawn by `raser signal my-PiN -s 2 --seed 1` (`my-PiN` copied with `raser new --from HPK-Si-PiN`, with `field.voltage` set to `[100, 200]` and `deposit.events_per_job` to `50` in its `config.json`): the `plots/current_1055.png` of the `current` node of job `0` at `200 V`.

### Reuse and Recomputation

`current` is a measurement stage; its fingerprint includes the setting values used by this stage, the part of the device file it uses, the upstream `deposit` and field node IDs, and the seed (derived from the job seed; see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md#seeds)). Matching fingerprints are reused regardless of which point or run produced them; changing bias voltage, fluence, or `current.plots` computes a new node while keeping the old node, and reverting the setting points the view back to the old node. `current.record_steps` is an optional setting: left out of `config.json` it is not in the fingerprint, existing nodes are reused as before and hold no `drift_steps.h5`; set to `true` it enters the fingerprint, giving a new node that writes `drift_steps.h5`. Reading the step record of an old node written without the setting raises an error; it is not read as no loss. When the code version differs from the one recorded in the node, only a notice is printed and the result is still reused. Each node is locked individually; a partially written node carries the `.part` suffix and is renamed to its final name only after writing finishes. See [Slices and Reruns](../lifecycle/slices.md) for node and reuse rules.

## Rules

### Built-in Constants

| Constant name | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| `STAGES["current"]` | `("cur", "the induced currents, after the deposits and the field", ...)` | None | `src/raser/stages/stage_commands.py`: short alias and help string for `raser current` |

### Parsing and Launching Stage Commands (`stage_commands.run`)

1. **Mount arguments (`register`)**: Register `current` (alias `cur`), mount shared run parameters and this stage's command options (settings for upstream stages live in their respective sections; see [Field Solving Stage (`stages/field`)](field.md) and [Energy Deposition Stage (`stages/deposit`)](deposit.md)), and bind the execution entry point to `partial(run, "current")`.
2. **Resolve experiment**: Read `config.json` in the experiment folder to identify its experiment class.
3. **Validate stage**: If the experiment class does not include the `current` stage, exit with:

   ```text
   <folder>: the experiment <workflow> has no current slice; its slices: <names>
   ```

4. **Launch**: Set the cutoff stage to `current`, enter the project context of the experiment, change into the experiment folder to run, and restore the original directory afterward. When the experiment folder contains `config.json`, the target argument on the command line is rewritten to an absolute path so that cluster jobs rerunning the original command from the experiment folder can locate it.

### Field Lookup and Interpolated Field Construction (`current.solved`)

1. **Locate the field folder (`folder_of(kwargs)`)**: Take the node of the field ready for this run at its bias, `field.irradiation_flux` (or `defect.irradiation_flux` from the device file when `null`, $0\ \text{cm}^{-2}$ if no `defect` block), and `field.mode`; when there is none, raise

   ```text
   FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
   ```

   The conditions a field is ready under, its node naming, and its completion are in [Field Solving Stage (`stages/field`)](field.md).
2. **Construct interpolated field**: Call `devfield.DevsimField` with the device, bias, readout contacts, device bounds, field folder, pitches, and electrode counts. Pass the readout contacts, pitches, and electrode counts for a device without a resistive layer. With `resistive_layer`, use its `contact`, the lateral device dimensions, and one electrode per axis to validate the full-width weighting-potential mesh. Induced charge is distributed over the original RC grid using its pitch and node counts.

### Induced Current Calculation (`current.currents`)

1. **Validate the device**. When a device definition is supplied, call `signal_device` first. Devices with `direct_edep: true` raise `ValueError` with the device name and `direct_edep`.
2. **Select events in the slot**. Read the job deposits and apply the slot energy window. The standard `current` slice uses version `3` (version `2` splits deposit steps at conductive edges; version `3` writes a file for a position without events too) so earlier current nodes are recalculated.
3. **Write induced currents (`write_induced_currents`)**:
   - Pass the selected events to the writer; direct callers can supply the deposit file to read. Without `detector`, empty input raises `ValueError(f"{deposits_path} holds no event: there is no current to write")`.
   - When `detector=position` is given, use `deposits_in(record, detector)` to retain only deposit steps whose `record.detector` equals that position and drop events with no remaining steps; the function keeps the optional columns such as `x_start`, `y_start`, and `z_start` at the retained indices. If empty after filtering, write a file with only the electrode names and `dt` and no event, without reading the field (`my_f` may be `None`).
   - Construct `CalCurrent(my_d, my_f, record.pairs, positions, keep_drift_paths=(count < plots))` event by event: when the event carries all of `x_start`, `y_start`, and `z_start`, pass `step_starts` from those columns so a step crossing a conductive edge is split first; an event with none of them passes `None`, and a partial set raises `ValueError` naming the missing column. Laser deposits start where they lie, so their zero-length steps are not split; `CalCurrentLaser` built directly passes no `step_starts`. Append it through one `CurrentsWriter` with `writer.append_sparse(sparse_event(record.event, my_current))` in a temporary folder beside the current file, which replaces an existing one only once every event is written and drawn, leaving it unchanged if one fails; when `plots > 0`, first remove the `.png`, `.pdf` and `.root` figures (`.root` from earlier versions) an earlier run left in `plot_path` whose names start with `current_`, `drift_path_`, or `charge_per_electrode_`, leaving every other file; when `count < plots`, draw trajectory plots, waveform plots, and (when `my_d.is_strip` or `my_d.is_pixel` is true) the charge-per-electrode plot.
   - For a nonempty selection with a `DevsimField` or `AssembledField`, `currents` gives `_SolvedFieldLoader` the absolute directory of the loaded solution and the device parameters. Each worker reconstructs that field. See [induced currents](../core/current.md#processing-events-in-chunks) for chunking and resource limits. Empty positions still load no field.
   - After all events finish, call `log_ends(ends, without_field)` to summarize stop reasons.

## Software Implementation

### Source File Responsibilities

- `src/raser/stages/current.py`: `solved(my_d, kwargs)` takes the field folder with `folder_of` and constructs `DevsimField`; `currents(kwargs, position=None, *, detector=None, screen_by=None, coincidence_positions=None)` reuses `core/deposit/deposits.py:hits_slot` for slot energy-window selection, constructs `Detector`, assembles output and plot paths, and calls `write_induced_currents`. When a multi-position experiment (such as `timeres`) passes `screen_by`, it first obtains the triggered event set via `stages/trigger.py:screened_events` and drifts only eligible events in that set, recording `pre_screened_by` and `pre_screened_skipped` in both `current.<position>.h5` attributes and `node.json` `notes`; when no event remains after screening, it likewise writes a version `3` empty-event current file without loading the field.
- `src/raser/stages/chain.py`: Defines the lazy-import entry point `_currents` for the `current` module and `_field` for verifying field readiness at job startup.
- `src/raser/stages/stage_commands.py`: Registers stage commands; resolves the target experiment, verifies it includes the target stage, sets the cutoff stage, and switches into the experiment folder to run.
- `src/raser/stages/files.py`: Provides the output file paths for this stage in the current job.

### Core Data Structures

`currents(kwargs, position=None)` and `solved(my_d, kwargs)` read the following from the run dictionary `kwargs`:

| `kwargs` key | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `"det_name"` | `str` | None | Current device name |
| `"_files"` | `dict` | None | Component file contents; `kwargs["_files"]["device"]` is the device JSON dictionary already updated with the run's bias voltage (in $\text{V}$) |
| `"irradiation_flux"` | `float \| None` | $\text{cm}^{-2}$ | Run irradiation fluence ($1\ \text{MeV}$ neutron-equivalent fluence); passed to `folder_of` to locate the field node (uses `defect.irradiation_flux` from the device file when `None`) |
| `"plots"` | `int` | events | Maximum number of events per job for which single-event drift-path and current plots are drawn |
| `"record_steps"` | `bool` (may be absent) | None | Whether to write the step-by-step drift record `drift_steps.h5` as well; not in `kwargs` when `config.json` does not set it |

## Interface

### Options and Configuration Keys

Only the options and keys listed below are configurable in this stage; the cutoff stage, thermal diffusion switch `diffusion=True` passed to `CalCurrent`, and plot filenames are hardcoded. Settings are written in `config.json` (and lists in scannable stage sections are scanned). Shared run parameters (`-s`, `--seed`, `-b`, `-t`, `-mem`, `--dry-run`) are documented in [Command-Line Interface (`raser`)](../cli.md) and [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md); settings for upstream stages live in their respective sections, see [Field Solving Stage (`stages/field`)](field.md) and [Energy Deposition Stage (`stages/deposit`)](deposit.md); device geometry, electrodes, temperature, material, doping, irradiation model, and avalanche multiplication keys are documented in [Carrier Drift and Induced Current (`core/current`)](../core/current.md). For configuration keys, "Value in example" shows the value written in `signal/config.json` of the built-in template `HPK-Si-PiN`, with different values from other examples in parentheses; if `config.json` is missing a key that is needed, an error is raised naming the missing `section.key`.

| Section.Key or CLI option | Value in example | Unit | Meaning |
| --- | --- | --- | --- |
| `[path]` | Current folder | None | Experiment folder |
| `current.plots` | `100` (`0` in the `timeres` and `cflm` examples, `1` in `bmos`) | events | Maximum number of events per job for which `current` draws its own plots: drift paths, electrode currents, and (for strip/pixel devices) collected-charge plots ($\le 0$ disables plotting); drift paths are drawn from the deposit list provided by `deposit`. In multi-position experiments, each position counts from its own events with deposits; changing it triggers recomputation of `current` and downstream stages |
| `current.record_steps` | left out (an optional setting, only `true` or `null` is taken) | None | With `true` each job also writes the step-by-step drift record `drift_steps.h5`: the path of every cluster, its carriers as it sets off and the survivors at the end of each step (see [Carrier Drift and Induced Current](../core/current.md#drift_stepsh5-file-format)); the file grows with clusters times steps. `null` writes no record either, but `null` is an input value of the node, which is then not the node of a config.json that leaves the key out; `false` or any other value raises `ValueError`: leave the key out for no record. The `config.json` of `tct` and of `cflm` has no such key |
| `field.voltage` | `200.0` (uses bias voltage from the device file when `null`) | $\text{V}$ | Device bias voltage, belonging to the `field` section; determines which bias field is used, and changing it triggers recomputation of `field`, `current`, and downstream stages |
| `field.irradiation_flux` | `null` (uses irradiation fluence from the device file, or `0` if the device file has no `defect` block) | $\text{cm}^{-2}$ | Device irradiation fluence ($1\ \text{MeV}$ neutron-equivalent fluence), belonging to the `field` section; determines which fluence field is used, and changing it triggers recomputation of `field`, `current`, and downstream stages |

### Files Read and Written

- **Read: `deposit.h5` in the `deposit` node**. `current` reads each recorded event's Geant4 ID `event`, deposit-step logical volume name `detector`, local coordinates `x`/`y`/`z` ($\mu\text{m}$), global time `t` ($\text{s}$), and number of electron-hole pairs `pairs` (pairs); see [Energy Deposition Stage (`stages/deposit`)](deposit.md) for the format.
- **Read: field node in `<device_project>/field/nodes/<node_id>/`**. Written by `raser field`. `DevsimField` reads `Potential_<V>V.pkl`, `Conductive_<V>V.pkl`, `NetDoping_0V.pkl` (`NetDoping_<V>V.pkl` for TCAD imports), `TrappingRate_n_<V>V.pkl`, `TrappingRate_p_<V>V.pkl`, and `weightingfield/<electrode>/Potential_<V>V.pkl`; see [Field Solving and Loading (`core/field`)](../core/field.md) for data structures and units.
- **Write: `nodes/current/<node_id>/current.h5`** (in multi-position experiments, one file `current.<position>.h5` per position inside the same node). Written when upstream `deposit` has recorded events and (in multi-position experiments) the position has deposit steps in this job; sparse rows are appended to a temporary file, which replaces any old file after writing and plotting succeed. Passed to `readout` for output waveforms, while `charge` ($\text{C}$) and `sensitive_pairs` (pairs, those that entered the drift; all the pairs are recorded as `pairs` as well) are also passed to `analysis` for charge collection efficiency; see [Carrier Drift and Induced Current (`core/current`)](../core/current.md) for HDF5 attributes (`n_electrodes`, `dt` [$\text{s}$]) and the shapes, types, and units of all datasets.
- **Write: single-event plots in `nodes/current/<node_id>/plots/`**. Written for the first `plots` events when `plots > 0` (removing the figures of the same kind an earlier run left in this folder beforehand), each as `.png`, `.pdf`: 3D and $x$-$z$ plane drift-path plot `drift_path_<event>` (coordinates in $\mu\text{m}$; when the deposits carry `track_id`, the deposition points of one track are joined in the order of its steps), current-component waveform plot `current_<event>` (with several readout electrodes, one `current_<event>_electrode_<k>` for each electrode with nonzero current, `<k>` starting from `1`; horizontal axis `Time [ns]`, vertical axis `Current [μA]`), and charge-per-electrode plot `charge_per_electrode_<event>` for `strip` or `pixel` devices (values are the net charge of each electrode, in $\text{fC}$); see [Carrier Drift and Induced Current (`core/current`)](../core/current.md) for contents and axis units.
- **Write: `nodes/current/<node_id>/drift_steps.h5`** (`drift_steps.<position>.h5` in multi-position experiments). Written only with `current.record_steps` set to `true`, taking its place together with `current.h5`; a position without events writes a file without clusters.
- **Write: `nodes/current/<node_id>/node.json`**. Records this node's inputs along with the code version and run status.
- After a complete run, use `current/` or, for a scan, `points/<point>/current/`. Only multiple jobs add job-number subdirectories. Stopping at this stage leaves the published view unchanged.
