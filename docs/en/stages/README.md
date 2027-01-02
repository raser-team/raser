# Simulation Chain and Stage Entry Points (`stages`)

`src/raser/stages/` handles stage commands dispatched by the [Command-Line Interface (`raser`)](../cli.md), as well as full-chain runs for benchmarks and applications. The simulation chain consists of eight stages in order: `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`, all of equal standing. Each stage is a complete workflow on its own; it can run independently or be chained backward from a target stage. This package assembles the chain, registers commands and options for each stage, resolves stage-command paths to experiment folders, and truncates execution at the target stage. The result computed by a stage under a given set of inputs is a node stored under `nodes/<stage>/<node_id>/` in the experiment folder and pointed to by the view `[points/<point>/]<stage>/[<job>/]` (one node per job from `deposit` through `reconstruction`, and one per scan point for `field` and `analysis`); field nodes for a device are stored under `<device_project>/field/nodes/<node_id>/` and shared across all experiments on that device. Tested and reference slots are described in [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md). Nodes, the parameter table `points.json`, and reuse are handled by [Slices and Reruns](../lifecycle/slices.md); configuration and scan points are handled by [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md); jobs are handled by [Jobs and Clusters](../lifecycle/jobs.md). The individual stages are the [Field Solving Stage (`stages/field`)](field.md), [Energy Deposition Stage (`stages/deposit`)](deposit.md), [Carrier Transport and Induced Current Stage (`stages/current`)](current.md), [Electronics Readout Stage (`stages/readout`)](readout.md), [Digitization Stage (`stages/digitizer`)](digitizer.md), [Trigger Stage (`stages/trigger`)](trigger.md), [Event Reconstruction Stage (`stages/reconstruction`)](reconstruction.md), and [Statistical Analysis Stage (`stages/analysis`)](analysis.md).

The chain selects the shared field project by slot. A reference slot uses the device project named by the slot, an application's tested slot uses the project named by `det_name` in the resolved device file, and a benchmark's tested slot uses the active device project. Readiness checks, starting a solve, recording its node ID, updating field views, and reading the field in a job all use this selection. A device project selected by name is always `./<device>/` in the folder the command is run in; creating it to solve a shared field copies no built-in template, and nothing is written into the install directory.

## Behavior

### Chain

```mermaid
flowchart LR
    FLD["1. field"] --> CUR["3. current"]
    DEP["2. deposit"] --> CUR
    FLD --> RDO["4. readout"]
    CUR --> RDO
    RDO --> DIG["5. digitizer"]
    DIG --> TRG["6. trigger"]
    TRG --> RECO["7. reconstruction"]
    DEP --> ANA["8. analysis"]
    CUR --> ANA
    RECO --> ANA
```

| Stage | Command | Stage nodes read | What it does |
| --- | --- | --- | --- |
| `field` | `raser field` (`fld`) | None | Computes electric field, weighting field, and IV/CV inside the device |
| `deposit` | `raser deposit` (`dep`) | None | Computes particle energy deposition using Geant4 |
| `current` | `raser current` (`cur`) | `field`, `deposit` | Drifts carriers in the field and computes induced currents on electrodes |
| `readout` | `raser readout` (`rdo`) | `field`, `current` | Computes waveforms from the induced currents and circuit. Supported front ends use the sensor temperature of their slot unless a separate temperature is specified |
| `digitizer` | `raser digitizer` (`digi`) | `readout` | Converts waveforms into digital waveforms via oscilloscope or digitizer-board sampling and quantization |
| `trigger` | `raser trigger` (`trig`) | `digitizer` | Decides which events are recorded according to real trigger-device conditions |
| `reconstruction` | `raser reconstruction` (`reco`) | `trigger` | Extracts hit times and amplitudes from waveforms, and performs track fitting in beam tests |
| `analysis` | `raser analysis` (`ana`) | `deposit`, `current`, `readout`, `reconstruction` | Aggregates efficiency and time resolution, includes strip capacitances and equivalent noise charge from the readout in point results and the scan table, and plots trends under `<experiment>/analysis/` |

`readout` obtains the device equivalent circuit from `field`. `analysis` is responsible for the results of the entire experiment: each scan point has its own result, and cross-point statistics and trend plots are placed directly under `<experiment>/analysis/`. Plots from every other stage are placed in that stage's own node.

When an experiment has multiple devices, each device has its own field (a single reference slot also takes its device and field by its slot name); a `direct_edep` slot only records its deposited energy in `deposit`, with no field and no `current` or later stage; when an experiment has multiple positions (for example, `1` device with `24` positions in `cflm`, or `ref` and `dut` in `timeres`), each position runs `current` and its downstream stages separately, reading the same deposition and the corresponding device's field; when a standalone trigger device is selected via `trigger.device`, all signal positions share one `trigger` slice (writing each position's `trigger.<position>.h5` into the same `trigger` node with the same recorded events), and each position may also override its thresholds via `reconstruction.<position>.threshold` and `reconstruction.<position>.amplitude_threshold`. `deposit` runs only once (`cflm` replaces it with its own deposition calculation).

### Full-Chain Run

Scan two bias voltages on `HPK-Si-PiN` (e.g., after copying the example with `raser new --from HPK-Si-PiN ./my-PiN` and setting `"voltage": [100, 200]` in the `field` section of `config.json`, or running directly with `2` jobs per point and `200` recorded events per job as in `signal/config.json` of the built-in template `HPK-Si-PiN`):

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

When `HPK-Si-PiN` is not present in the current folder, the command first copies the built-in template `HPK-Si-PiN` into `./HPK-Si-PiN/`. It first solves the missing fields at `100 V` and `200 V` and stores them under `./HPK-Si-PiN/field/`; it then runs each stage in chain order at the two scan points `points/voltage_100/` and `points/voltage_200/`, writing each job's node for each stage into `./HPK-Si-PiN/signal/nodes/<stage>/<node_id>/`. Results for job `0` at the `200 V` point:

- **`deposit`**: Geant4 generates `7359` events and records `200` valid events (`5476` deposit steps).
- **`current`**: `dt = 5e-12 s`, `electrodes = ['top']`; for `200` events, `charge` has shape `(200, 1)` and `current` has shape `(245196,)`; plots are drawn for the first `100` events.
- **`readout`**: Uses device capacitance `3.6078997e-12 F` and `SantaCruz+Gali52+Termination50`, writing `pulse_edge = ['falling']` and `voltage` of shape `(245196,)`.
- **`digitizer`**: Samples and quantizes the waveforms of the `200` events according to `MXR608A`'s sampling rate, bandwidth, and full-scale range, writing `digitizer.h5`.
- **`trigger`**: Applies the amplitude threshold and writes the IDs of events exceeding the threshold into `trigger.h5`; only those events enter `reconstruction`.
- **`reconstruction`**: Uses `threshold = 0.01 V` and `amplitude_threshold = 0.01 V` to write the feature table for the recorded events, with `CFD` of shape `(<recorded_events>, 1, 9)` (`9` constant fractions).
- **`analysis`**: Aggregates all completed jobs across both scan points, writing one `analysis` node (containing `result.json`) per point, and cross-point statistics and trend plots under `./HPK-Si-PiN/signal/analysis/`.

Because `deposit` does not read `field.voltage`, both bias points share one `deposit` node per job automatically; `current` reads `field` and branches by bias voltage with independent child seeds, and downstream stages include upstream node IDs in their fingerprints and therefore also have separate nodes.

### Stage Commands

Every stage command runs up to that stage on the experiment in the current folder or at the given path, automatically computing any missing upstream stages:

```bash
raser <stage> [path]
```

Omitting the path uses the current folder; providing a path accepts either a relative or an absolute path. The command reads `config.json` in the experiment folder to identify which benchmark or application the experiment belongs to and which device it uses, then runs under that experiment's project and component search paths. For example, to run an existing experiment only up through `readout`:

```bash
raser readout HPK-Si-PiN/signal
```

Execution includes only the target stage and all upstream stages it reads directly or indirectly. Any upstream node with the same fingerprint is reused regardless of which scan point or run produced it; missing ones are computed first in chain order, and required fields are solved before jobs start. On multi-position experiments, a stage command runs all positions of that stage: for example, running `raser current` on `cflm` runs `deposit`, `field`, and `current` for all `24` positions. When the experiment class does not include the requested stage, the command exits with an error and lists the stages that the experiment has.

`field` has no upstream stages, so `raser field [path]` simply solves the fields required by each device and scan point of the experiment. `analysis` likewise operates per scan point across all finished seeds without a random seed of its own: when `-s`, `--seed`, `-b`, and `-mem` are omitted and every point of `config.json` already has finished upstream jobs (regardless of seed, including after `raser reconstruction`), `raser analysis [path]` runs only stage 8 directly; if prior runs exist but are incomplete or do not match `config.json`, it exits with an error rather than drawing a new random seed; on an empty experiment or with explicit `-s`/`--seed`/`-b`/`-mem`, it computes missing upstream stages first. `raser <stage> --draw <object>` draws objects belonging to that stage, such as schematics and impulse responses for `readout`, or the mesh of a device and the doping on its mesh nodes for `field`.

### Nodes, Views, and Reuse

Each stage node has four kinds of inputs: the setting values used by the stage, the part of the component files it uses, the node IDs of its upstream nodes, and the seed of measurement stages (`deposit`, `current`) as well as the own seeds of `readout` (NGspice noise) and `digitizer` (clock phase and aperture jitter). A fingerprint is computed from these inputs, and the fingerprint is the node ID. A node folder contains the files written by the stage together with `node.json`; `node.json` records the inputs verbatim, along with the code version and run status.

- **Reuse**: Matching fingerprints are reused. When a scan affects only downstream settings, upstream nodes are shared across points. Nodes are append-only: reverting a setting points the view back to the original node and reuses it directly.
- **Staleness**: When the code version differs from the one recorded in the node, only a notice is printed and the result is still reused.
- **Locking**: Each node is locked individually. A partially written node carries the `.part` suffix and is renamed to its final name only after writing finishes.

## Rules

### Execution of Stage Commands

`chain.py` executes a stage command in the following steps:

1. **Resolve experiment**: For a bare name (not written as a path), no folder of that name in the folder the process runs in is looked at; the project `./<name>/` is settled first by the rules in [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md) (copied from the built-in template when it is not there and the name is a template, an error naming the templates when it is neither), and the experiment folder is the project itself when its root holds a `config.json` (an application), whose `config.json` gives the experiment name and device name; otherwise it is `<project>/signal`, the experiment is `signal` and the device is that name. For a target that is a folder with a `config.json`, the experiment name and device name are taken from that `config.json`.
2. **Validate stage**: If the experiment does not contain the target stage, exit with an error listing the stages of the experiment.
3. **Truncate execution**: Pass the target stage to the executor, which runs only the target stage and all of its upstream stages.
4. **Enter experiment**: Configure the project root and component search paths for the experiment's command (see `project_root_context` in [Common Infrastructure (`supports`)](../supports/README.md)), fix the folder the command is run in at its absolute path before the change (`fixed_calling_folder`; the `./<name>/` found by name is taken from it, and local subprocesses and job scripts carry the same value), change into the experiment folder to run, and restore the original directory afterward. A device project found by name is therefore the same one `raser field <experiment folder>` finds when run in the command's folder.
5. **Cluster resume**: Rewrite only the positional experiment path argument on the command line to an absolute path, leaving option values such as `--seed` intact. When a cluster job reruns the original command from the experiment folder, it uses this absolute path to locate the same experiment.

### Stage Execution Callbacks

Each stage is a module; `field` is the 1st stage and registers its command and provides an execution callback just like the other seven. Callbacks import their corresponding modules lazily at runtime, so heavy dependencies such as Geant4 and ROOT are loaded only when the stage runs:

| Stage | Module | What it does in a job |
| --- | --- | --- |
| `field` | `raser.stages.field` | Obtains the field node needed for this point; missing fields have already been solved before jobs start |
| `deposit` | `raser.stages.deposit` | Writes the deposit node for this job |
| `current` | `raser.stages.current` | Writes the current node for this job |
| `readout` | `raser.stages.readout` | Writes the waveform node for this job |
| `digitizer` | `raser.stages.digitizer` | Writes the digital waveform node for this job |
| `trigger` | `raser.stages.trigger` | Writes the recorded events for this job |
| `reconstruction` | `raser.stages.reconstruction` | Writes the feature table for this job |
| `analysis` | `raser.stages.analysis` | Aggregates the nodes of all jobs at this point and writes the point's `analysis` node |

### Experiment Classes That Run the Chain

A bench or application that runs the whole chain subclasses `chain.Chain`. Besides its stages and devices (slots, see `Slot` in [Experiments, scan points and seeds](../lifecycle/experiments.md#core-data-structures)), the class may give two things:

- **`analysis`**: the last stage of the experiment, written `analysis = staticmethod(<function>)`. It is called once after the jobs of every scan point are done, with the experiment folder (`Path`). Without it, the cross-point summary of the [`analysis`](analysis.md) stage is used.
- **`own_keys`**: settings only this experiment has, a tuple of `"section.key"` addresses in one of the eight sections, such as `("reconstruction.hits", "analysis.plots")` of `telescope`. Like the settings of the chain, they must be written in `config.json`; a missing one is an error. The settings of the `analysis` section go to the final `analysis` only and do not enter the node fingerprints of the first seven stages; changing them only recomputes the `analysis` node without rerunning existing upstream nodes.

An application that runs the `field` stage alone takes `chain.field_only(keys, own)` as its one slice: `keys` are its settings, `own` those of them under `field.` that only it has. These go, without `field.`, into the settings of the field node and into `field/points/<point>`, so that other values are other field nodes (see [the field stage](field.md#node-fingerprint-reuse-staleness-notices-and-downstream-propagation)). The field is solved up to its bias with its IV (`raser field <device> -iv`), and it is ready when the potential at that bias is there, without a weighting field. The field solve of a device that reads none of these settings is an error.

An experiment whose `own_keys` hold `reconstruction.hits` decides which stages it runs from `config.json` before any stage starts: with `"signal"` the whole chain; with `"charge"` only `current` of each position, whose node the `reconstruction` reads, with `field` as usual and no `readout`, `digitizer` or `trigger`, and then `reconstruction.charge_threshold_fC` and `reconstruction.seed_charge_threshold_fC` are required; with more than `1` signal position, `reconstruction.<position>.hits` may give one position another of the three, `null` taking `reconstruction.hits`, and a device all of whose positions take `"deposit"` solves no field; with `"deposit"` only `deposit`, the `reconstruction` of each position of each slot and the final `analysis`. The `reconstruction` reads the `deposit` node directly, while `field`, `current`, `readout`, `digitizer` and `trigger` do not run and no field is solved; the settings of these sections and the component files they name are in no node either. Any other value is an error. The settings of the `reconstruction` section are non-scannable analysis parameters (see item 2 of "Format of `config.json`" in [Experiments, scan points and seeds](../lifecycle/experiments.md)), so every point of a run runs the same stages; to compare the two kinds of hits, edit `reconstruction.hits` in `config.json` and run twice. Each run and stage command takes its stages from the settings in `config.json` (and `run.json` records them for the run). A seed run again with another `reconstruction.hits` is not a job of the same point as the seeds before it: the statistics take only the runs whose stages are those `config.json` gives now, and list the others as having measured something else. An experiment that declares `reconstruction.hits` gives its own `analysis` (`analysis = None` for no final analysis): the default `analysis` of the chain only times waveforms, cannot read `"deposit"` or `"charge"` tables, and raises on events of several clusters in a table with `clusters`; keeping it is refused when the workflow of the experiment class is taken, with `<experiment>: it declares reconstruction.hits and keeps the analysis of the chain, which times waveforms only; ...`, and no stage starts.

## Software Implementation

### Source File Responsibilities

- `src/raser/stages/__init__.py`: Package entry point for `raser.stages`.
- `src/raser/stages/chain.py`: Assembles the eight stages into the chain (an experiment that puts its own `deposit` or `current` slice in place gives the keys, kinds of file and counts that slice reads through `expand`'s `deposit_keys`, `deposit_kinds`, `deposit_counts` and `currents`, `current_keys`, `current_counts`; those not given are the stage's own) and defines component-kind mappings. The chain registers `core/deposit/source_pose.py`'s `source_of` in `DERIVED` to combine the source component and setup overrides for the lifecycle snapshot.
- `src/raser/stages/stage_commands.py`: Registers the seven stage commands other than `field` with their short aliases, provides shared experiment resolution (`_experiment`) and truncated execution (`run`) for stage commands, and holds the shared disallowed-option table (`disallowed_draw_flags`) used by `field --draw`, `deposit --draw`, and `readout --draw network`.
- `src/raser/stages/files.py`: Provides per-slice output paths (`output`), plot folders (`plots`), and shared-field project switching (`field_project`) for multi-device runs.
- Stage modules: `field.py`, `deposit.py`, `current.py`, `readout.py`, `digitizer.py`, `trigger.py`, `reconstruction.py`, `analysis.py`. Each module provides its execution callback; `field.py` registers `raser field` (`fld`) itself, and `stage_commands.py` registers the other seven stage commands.

## Interface

### Settings

`config.json` is divided into eight sections, one per stage, and chain settings belong to the sections listed below. `config.json` is the sole source of experiment settings (regular commands only read it and never write back to it): write a single value to fix a setting, or write a list in a scannable stage section (`field`, `deposit`, `current`, `readout`) to scan over those values (the other four sections hold non-scannable analysis parameters, so lists there remain single setting values); shared run parameters (`-s`, `--seed`, `--dry-run`) are documented in [Command-Line Interface (`raser`)](../cli.md). Settings in the `digitizer` and `trigger` sections are documented on their respective pages. Except for optional settings, the "Value in example" column shows the values written in `signal/config.json` of the built-in template `HPK-Si-PiN`, with different values from other examples in parentheses; if `config.json` is missing a key that is needed, an error is raised naming the missing `section.key`, for example `ValueError: config.json has no deposit.generated_limit`; missing keys that are not used (for example, when `deposit.generated_per_job` is `null`) do not raise an error.

| Section.Key | Value in example | Unit | Meaning |
| --- | --- | --- | --- |
| `field.voltage` | `200.0` (uses bias voltage from the device file when `null`) | $\text{V}$ | Device bias voltage; determines which field is used |
| `field.irradiation_flux` | `null` (uses irradiation fluence from the device file, or `0` if the device file has no `defect` block) | $\text{cm}^{-2}$ | Device irradiation fluence ($1\ \text{MeV}$ neutron-equivalent fluence); determines which field is used |
| `deposit.g4setup` | `"device_alone"` (`"time_resolution"` in the `timeres` example) | None | Geant4 setup component name; the setup's `source` block names the source it uses |
| `deposit.g4setup.source` | `"decay/Sr90"` (`"bunch"` in the `bmos` example) | None | Replaces the whole source: radioactive source, beam, or straight-line MIP component name; the setup's `at` and `towards` is kept |
| `deposit.events_per_job` | `200` (`10000` in the `timeres` example, `1000` in the `telescope` example) | events/job | Number of valid deposit events to record per job |
| `deposit.generated_per_job` | `null` (unused) | events/job | Fixed number of primary events generated per job, as an alternative to recording a target count |
| `deposit.generated_limit` | `10000000` | events/job | Maximum number of primary events generated per job when running by recorded event count |
| `deposit.edep_min` | `null` (no lower bound) | $\text{MeV}$ | Lower bound on total deposited energy in the device for recording an event |
| `deposit.edep_max` | `null` (no upper bound) | $\text{MeV}$ | Upper bound on total deposited energy in the device for recording an event |
| `deposit.fano` | `true` | None | Whether to apply Fano fluctuation sampling when generating electron-hole pairs by ionization |
| `deposit.plots` | `100` (`0` in the `timeres` and `cflm` examples, `1` in `bmos`) | events/job | Per job, `deposit` draws the Geant4 geometry and tracks of the first N recorded events ($\le 0$ disables plotting) |
| `current.plots` | `100` (`0` in the `timeres` and `cflm` examples, `1` in `bmos`) | events/job | Per job, `current` draws carrier drift paths and current waveforms for the first N recorded events ($\le 0$ disables plotting) |
| `current.record_steps` | left out (optional, only `true` or `null` is taken) | None | Each job's `current` also writes the step-by-step drift record `drift_steps.h5`; without the key nothing is recorded and the node fingerprint is unchanged |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Front-end amplifier stages and termination-load SPICE component names joined with `+` |
| `readout.small_signal` | Optional, defaults to `false` | None | Boolean only. `true` enables [small-signal convolution](readout.md). Omit the key or set it to `false` for per-event transients |
| `readout.amplifier_temperature_K` | Optional, defaults to the device `temperature` for this slot | $\text{K}$ | [Resistor noise temperature](readout.md) of the amplifier stages and final load. Use a finite positive number. Chains containing `SantaCruz` retain their circuit temperature and require omission of this setting |
| `readout.sheet_resistance` | `null` (uses the resistive-layer sheet resistance in the device file) | $\Omega$ | Overrides resistive-layer (AC-LGAD) sheet resistance; passing a non-`null` value for a device without a resistive layer raises `ValueError` |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | Threshold for over-threshold timing (`ToA`, `ToT`, `CoG`), main-lobe area (`area`), and neighboring cluster channels |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | Amplitude threshold for cluster seed channels; events recorded by `trigger` in which a seed is found are marked as selected (`selected`), and timing statistics in `analysis` use selected events |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | None | Amplitude fractions for constant fraction discrimination (`CFD`) |
| `reconstruction.edge` | `null` (inherits `pulse_edge` written by `readout`) | None | Pulse edge on which thresholds act: `"rising"` or `"falling"` |

`raser deposit --draw` draws the static layout of the setup and source from configuration alone (true-scale 3D oblique and `y-z` side views in `mm`), starting no Geant4 and scheduling no jobs, and writes `deposit_vis/plots/g4_geometry.png`.

### Files Read and Written

- **`<experiment>/config.json`**: Full set of settings for the run, sectioned into eight stages, read by stage commands.
- **`<experiment>/points.json`**: Fixed symlink to `.views/current/points.json`; the parameter table has one row per scan point, recording the scan-axis values and the node ID used by each stage, is recomputed from `config.json` on each run and stored as the node `nodes/table/<node_id>/points.json`.
- **`<experiment>/nodes/<stage>/<node_id>/`**: A stage node containing the files written by that stage and `node.json`.
- Without a scan, open `<experiment>/<stage>/` directly, for example `trigger/plots/trigger_amplitude.png` or `analysis/result.json`. A scan puts each stage under `points/<point>/<stage>/`, for example `points/voltage_100/current/`. Only multiple jobs add `0/`, `1/` and so on under job-specific stages. Shared fields and point analyses have no job index. Slot names remain part of the stage name, as in `reconstruction.front1`.
- **`<device_project>/field/nodes/<node_id>/`**: Shared field node of the device; see [Field Solving and Loading (`core/field`)](../core/field.md) for its format.
- **Deposit file `deposit.h5` in the `deposit` node**: Energy deposit steps and electron-hole pairs; still written when `0` events are recorded, after which `Ended` is raised to terminate the job. Attributes include `generated_events`, `recorded_events`, `generated_fraction` for direct emission (`1.0` for beams, toy MIPs, and sources without a cone, or $(1 - \cos(\texttt{par\_cone})) / 2$ for nuclide sources with `par_cone`) or `emission_probability` for collimated replay (the total number of emitting decays divided by the full decay count across the blocks used, as in [`core/deposit`](../core/deposit.md), Eq. (24); a job with generated events must provide a positive normalization factor), and optional `edep_min`, `edep_max` ($\text{MeV}$); datasets store per-event `event` and `count`, and per-deposit-step `detector`, `x`/`y`/`z` ($\mu\text{m}$, with optional start coordinates `x_start`/`y_start`/`z_start`), `t` ($\text{s}$, with optional `t_fwhm`), `e` ($\text{MeV}$), and `pairs` (pairs); Geant4 and toy MIP additionally store primary world directions `primary_dx`/`primary_dy`/`primary_dz` delimited by a separate `primary_count` column (plus `primary_track_id` for Geant4), while historical nodes, lasers, and CFLM may omit these columns (single-track analyses should distinguish missing truth, multiple primaries, stationary particles, and grazing incidence, and multi-track analyses retain all primary IDs and their projection statuses). See [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md) for shapes, types, and units.
- **Current file `current.h5` in the `current` node**: Time-domain induced currents and net induced charge on each readout electrode; in multi-position experiments, one file `current.<position>.h5` per position is stored in the same job's node and written only when that position has deposits. Attributes include `electrodes` and `dt` ($\text{s}$); datasets store per-event `event`, `t0` ($\text{s}$), `count`, `pairs` (pairs), plus `sensitive_pairs` (pairs) and `carriers_without_field` (carriers) during field drift, `charge` ($\text{C}$), `stored`; per stored electrode `index`; and flattened across time bins, `current` ($\text{A}$) for electrodes with nonzero current. See [Carrier Drift and Induced Current (`core/current`)](../core/current.md).
- **Waveform file `readout.h5` in the `readout` node**: Output voltage waveforms solved through the device equivalent circuit and front-end amplifier chain; in multi-position experiments, `readout.<position>.h5` is written only when a corresponding current file exists. Attributes include `electrodes`, `dt` ($\text{s}$), `pulse_edge` (`"rising"` or `"falling"` per electrode), and `device_circuit` (JSON string); datasets store per-event `event`, `t0` ($\text{s}$), `count`, `stored`; per stored electrode `index`; and flattened across samples, `voltage` ($\text{V}$). See [Electronics Readout (`core/readout`)](../core/readout.md).
- **`digitizer` and `trigger` nodes**: Digital waveforms and recorded events; see [Digitization Stage (`stages/digitizer`)](digitizer.md) and [Trigger Stage (`stages/trigger`)](trigger.md).
- **Feature table `reconstruction.h5` in the `reconstruction` node**: Per-event waveform features; in multi-position experiments, `reconstruction.<position>.h5` is written only when a corresponding input exists. Attributes include `electrodes`, `threshold` ($\text{V}$), `amplitude_threshold` ($\text{V}$), `fractions`, and `edge`; datasets store per-event `event`, `selected`, `cluster_size`, `cluster_center`; per event and electrode `traced`, `baseline` ($\text{V}$), `noise` ($\text{V}$), `amplitude` ($\text{V}$), `above`, `ToA` ($\text{s}$), `ToT` ($\text{s}$), `CoG` ($\text{s}$), `area` ($\text{V}\cdot\text{s}$); and per event, electrode, and constant fraction `CFD` ($\text{s}$). See [Event Reconstruction (`core/reconstruction`)](../core/reconstruction.md).
- **Per-stage plots**: When `plots > 0`, `deposit` and `current` write their plots into their respective nodes.
- **`analysis` node**: One per scan point, containing `result.json`, `events.h5`, and per-point plots; see [Statistical Analysis Stage (`stages/analysis`)](analysis.md).
- Without a scan, `analysis/` links to the point analysis. In a scan, each point has its own `points/<point>/analysis/`. Only experiments that aggregate several scan points publish a cross-point `analysis/` at the root, with the summary in `points.json` and trend figures in `plots/`.
