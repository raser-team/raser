# Slices and Reruns

`src/raser/lifecycle/slices.py`, `src/raser/lifecycle/status.py`, `src/raser/lifecycle/workflow.py`, and `src/raser/stages/chain.py` manage dependencies among stages in the chain, result reuse, and `raser status`. They receive the scan points and sectioned configuration expanded by [Experiments, Scan Points, and Seeds](experiments.md) together with the stage composition declared by each experiment class; chain assembly is described in [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md). This module fingerprints each stage's inputs, decides which nodes are reused and which must be newly computed, and runs stages in dependency order within a single job. Jobs needing new computation are handed to [Jobs, Logs, Locks, Resuming, and Cluster Submission](jobs.md) to run locally or on a cluster; written nodes are read by downstream stages and [Statistical Analysis Stage (`stages/analysis`)](../stages/analysis.md).

## Behavior

### Stages in the Chain

There are eight stages in the chain, with equal standing. Each stage reads results written by its upstream stages:

| Stage | Upstream stage results read |
| --- | --- |
| `field` | None |
| `deposit` | None |
| `current` | `field`, `deposit` |
| `readout` | `field`, `current` |
| `digitizer` | `readout` |
| `trigger` | `digitizer` |
| `reconstruction` | `trigger` |
| `analysis` | `deposit`, `current`, `reconstruction` |

`field` and `deposit` are independent of each other and form the two roots of the chain. A device's field is an asset of that device, stored in `./<device>/field/` and shared across all experiments on that device.

To run only up to a specific stage in the chain, invoke that stage's command, for example `raser readout [path]`, `raser digitizer [path]` (`digi`), or `raser trigger [path]` (`trig`). The program fills in missing upstream stages and stops at that stage. See [Command-Line Interface (`raser`)](../cli.md) for the command list.

### Nodes and Fingerprints

One result computed by a stage for a given set of inputs is a node, stored in `<experiment>/nodes/<stage>/<node_id>/`. `deposit` through `reconstruction` have one node per job, and `field` and `analysis` have one node per scan point; the upstream nodes of `analysis` are the per-job nodes of that point, so its fingerprint records which jobs it aggregated. A node's inputs consist of four items:

- the setting values used by this stage;
- the whole content of the component files: `.cir` files and cable JSON are digested over all their bytes (comments, whitespace and key order included), and the other components by their parsed content; Gmsh field nodes also include the mesh identity (`(generated, M, D)` for generated meshes or `(external, D)` for external files), and older Gmsh field nodes lacking this identity are not reused;
- the node IDs of its upstream nodes;
- the stage slice seed (for measurement stages `deposit` and `current`, as well as `readout`'s NGspice noise and `digitizer`'s clock phase and aperture jitter), derived on the deterministic parameter tree via `numpy.random.SeedSequence` from the master seed, the job index, the slice name, and only the scanned parameters read up to that slice (see [Experiments, Scan Points, and Seeds](experiments.md#seeds)). A job hands every slice the seeds of all its slices (`_slice_seeds`), so that a slice reading the files of others reproduces their sampling with them.

When the format of the files a stage writes has changed, its format version `Slice.version` (above `0`) enters the inputs too, and what `run.json` records the stage reads: a node of the older format is not reused, a finished run started again runs this stage and the stages that read it again, and the upstream ones are reused as before; if a completed mark records a node ID that disagrees with the currently planned node ID, that mark and its downstream marks are invalidated and rerun; the version is a whole number from `0`. The standard `current` has `3` (2: energy-loss steps split at conductive boundaries; 3: an unhit position writes an empty-event file). `readout` has `5` (2: resistor thermal noise at the device temperature; 3: noise spectra stored for digitizer noise windows; 4: event PWL current sources omit interior zero points. Version 5 uses one standard record length per job). `digitizer` has `6` (standard full scale and centre steps, automatic range includes pure-noise window samples; per-window noise correlation and baseline RMS). `trigger` has `2` (automatic levels with three significant figures, records `mode`, `source`, and stage attributes). `reconstruction` has `2` for `"signal"` (1: pixel tables of experiments declaring `reconstruction.hits` hold 2D cluster columns; 2: resistive-layer signal tables use physical-neighbor clustering and write `cluster_x`/`cluster_y` geometric centroids), `1` for `"deposit"` (clusters take the events inside the slot energy window), and `0` for `"charge"`. For collimated nuclide sources, `deposit` extra inputs record the emission version (`emission_version`) and exit-block seed stream separately from the deposit slice version: the master seed and job index determine the seed of block zero; in the same calling directory, experiments with the same master seed and job index share exit blocks when the source, world material, version, and block size match, making the resulting samples statistically correlated, while different job indices generate independent block sequences.

The fingerprint is computed from these inputs, and the fingerprint is the node ID. The node folder contains the files written by this stage and a `node.json`. `node.json` records the inputs verbatim, and additionally records the code version and run status. A device's field is likewise a node, stored under `./<device>/field/`.

Upstream node IDs are inputs to downstream stages. When a node changes, every stage that reads it directly or indirectly receives a new node ID, while the node IDs of all other stages remain unchanged. For example, changing only one setting in the `readout` section reuses the `field`, `deposit`, and `current` nodes as usual, while `readout` and the downstream `digitizer`, `trigger`, `reconstruction`, and `analysis` stages are computed as new nodes.

### Reuse

Nodes with the same fingerprint are reused regardless of which scan point or run computed them. Rerunning the same command verbatim (with the same `--seed`) directly reuses completed nodes and computes only the missing ones.

Nodes are append-only. Changing a setting back points the view back to the original node and reuses it directly. For example, changing the number of events per job from 20 to 40 computes everything into new nodes while leaving the old nodes intact; changing it back to 20 points the views back to the old nodes and reuses all of them directly.

### Sharing Nodes Across Scan Points

A seeded run forms a deterministic parameter tree: each stage slice depends only on the scanned parameters read up to that slice. Upstream slices that do not read a downstream scanned parameter automatically share one node (computed once); once a scan branches, each branch derives an independent child seed. To obtain statistically independent upstream events as well, run with a different `--seed`.

Scan two parameters simultaneously in `config.json` on `signal`: `"voltage": [100, 200]` in `field`, and two values of a resistor in `readout`.

| Stage | Number of nodes | Reason |
| --- | --- | --- |
| `deposit` | 1 | `deposit` reads neither `field.voltage` nor the `readout` resistor, so all four points automatically share one `deposit` node (computed once) |
| `current` | 2 | `current` reads `field` (`field.voltage`), so it branches by bias (`100` and `200`, each deriving an independent child seed), while both resistor values share these two `current` nodes |
| `readout` and downstream | 4 | Two bias values times two resistor values |

On each run, the program computes the parameter table `points.json` of the run from `config.json`: one row per scan point the run asks for, recording the values of all scan axes and the node ID used for each stage. The table is stored as the node `nodes/table/<node_id>/points.json`, and `points.json` in the generation of views of the run links to it. Within one command invocation, stamping shared-slice fingerprints into the run record, writing the parameter table and view links, and checking whether downstream jobs are ready to start all use the same shared-slice readiness snapshot; when a downstream stage reads a shared field during a job, it also verifies that the ready field node ID matches the stamp recorded for that slice.

### Views

Each run makes a new generation of views `<experiment>/points/<generation>/`, and `points/latest` points to the generation of the last whole run, as [Architecture](../architecture.md#views) describes. `<experiment>/points/<generation>/<point>/<stage>/` is a folder containing one symlink per job at that scan point, named by the job index and pointing to that job's node at that stage; `field` and `analysis` have only one node per point, so `<point>/field` and `<point>/analysis` are symlinks. When a published generation is analysed again, the per-point links, cross-point summary and table [switch together](experiments.md). When other points make the slices of a point (the cross combinations), the program adds its links from the table. Point names are derived from scan-axis values, such as `voltage_100`, serving as human-readable entry points. Every point is named by the values of all scan axes; an experiment that scans nothing has one point, named `default`, and with a scan there is no such point. After changing settings or adding a scan axis, the point name may stay the same while the node it points to updates accordingly, so parameters and results always match. When an experiment reuses a shared field, it updates `field/points` in the field's project. Checking readiness, starting a solve, recording its node ID and updating the view all use the same [field project selection](../stages/README.md).

### Which jobs `analysis` counts

`analysis` counts every finished job at a scan point that measured the same thing, whichever run or seed computed it; a node with the `.part` suffix is still being written and is no node. Running once more with another `--seed` adds statistics to the point. Settings fall into three kinds:

| Kind | Examples | When they differ |
| --- | --- | --- |
| Physics settings | device, bias, source, setup, amplifier, thresholds | another measurement, not merged |
| Statistics | seed, jobs per point, events per job | merged |
| Drawing only | `plots` | merged |

What a point measures is taken from the latest run. Which stages a run makes follows from its own settings (for example `reconstruction.hits=deposit` makes only `deposit` and the `reconstruction` of each position), and the jobs of each seed are read with its own `run.json`; jobs made of other stages than those of the latest run are not counted and are on the line `measured something else and is not counted`, for example `reconstruction.hits=signal`. Settings of the `analysis` section are in no node of `deposit` to `reconstruction`: when only they change and the chain runs again, all those nodes are reused. The same events count once, and the events are those of the first stage of a job, `deposit`: two chains that read the same deposits (for example one drawn and one not) are one job; of several jobs with the same seed that measured the same thing and whose number of events is given by the same key (all `events_per_job`, or all `generated_per_job`), one with fewer events holds the first events of one with more, so only the job with the most events is counted (the numbers are compared as whole numbers), and of equal numbers the one with more `plots`. One seed does not take both ways of counting: when jobs of one seed are given `events_per_job` and others `generated_per_job`, they share events whose number is not known, and `raser ana` raises `ValueError` naming the point and the `deposit` nodes of two such jobs. The `deposit` node that `nodes` of the point in `points.json` lists is that of the latest run, and without it the point counts as not finished; take away the one not listed there and count again, or, to keep that one, first run the point again with its way of counting so that `points.json` lists it, then take the other away. When more than one of the experiment's own stages reads no other stage, a job has no single first stage and `raser ana` raises `NotImplementedError`. With several positions, each of `current` to `reconstruction` in the table above has a copy for each position, named with the position, such as `current.a` and `reconstruction.a`; they all read the same `deposit` node, and that node and the nodes of the positions together are one job, which `raser ana` counts as one. When only the threshold of `reconstruction` changes and the chain runs again, the `reconstruction` nodes of the new threshold and the upstream nodes they read are a new job; the job of the old threshold is not counted and is on the screen line `measured something else and is not counted`. The result of a point is written in its `analysis` node; the node ID follows from the jobs it counts, so other settings give another node, the earlier result stays, and running with the settings restored, `<point>/analysis` of the new generation of views points back to the earlier node. `raser ana` writes on screen the jobs of each run of each point, the events of its efficiency sample and those left out of it, for example `default: seed 1: 2 jobs, seed 2: 4 jobs: efficiency of 200 events, 0 left out`; a run given no `--seed` is listed by its start time; jobs left out for other settings get a line of their own with their number and the settings that differ, for example `default: 2 jobs measured something else and are not counted: source=decay/Am241`; a job of another point of the scan is counted in that point and is not on this line.

### Code Version

When the code version differs from the one recorded in a node, only a notice is printed and the result is still reused as usual.

### Locking

Each node is locked individually. A node being written carries a `.part` suffix and is renamed to its final name only when writing finishes, so every node with a final name is a complete result. Each writer writes a `<node_id>.<process>_<random>.part` of its own and touches no other; when the file system cannot lock and two writers write the same node at once, the first to finish gives it its name, and the later one removes its own part and takes the named node. The `.part` an interrupted writer leaves stays where it is and is no node.

The lock and publishing of the Gmsh mesh cache directory `<device_field_project>/field/mesh/<M[:12]>/` are given in [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh).

### Early Termination

When a stage leaves nothing computable for downstream stages, the job ends there. For example, if `deposit` records zero events, downstream stages are marked done directly. Only the stages that read it, directly or through other stages, are marked done; a stage that does not read it, such as one of another position, still needs its own node for the job to be finished.

The stages a job needs nodes of are those the settings of `config.json` choose: when a chain experiment takes its hits from the deposits by `reconstruction.hits`, it has no current, readout, digitizer or trigger stage, the job is finished without their nodes, and `analysis` counts the point as usual.

### Checking Progress

`raser status [path]` prints the status and node ID of each experiment, scan point, and stage of the project. Scan points follow from what `config.json` asks now, while node IDs of an existing run follow the slice versions recorded in its `run.json`, and job states are counted from the run records, done marks (a mark recording a node ID that disagrees with the run's plan is not counted as `done`), logs and locks in `runs/`; it reads neither `points.json` nor the views. When another command of the same seed label switches the generation or `run_id` of the run (`generation` / `run_id` in `run.json`) while a folder is read, the folder is read again from the new `run.json`, at most 3 reads in all; if the old folder has just been moved aside and the new `run.json` is not yet in place on re-read, the status already read is kept and the query continues. The path is an experiment folder, a project folder, or the name of a project (that is, `./<name>/` in the current folder).

If the run folder moves during a generation change, unopened locks and logs count as absent. Job states already read are retained. Records that disappear before the first read are excluded. A point in the current configuration with no available record is shown as `not started`.

```bash
raser status ./my-PiN
```

Each cell shows the status and node ID of that point at that stage. Status is formatted as `<completed_jobs>/<total_jobs> done`, for example `2/2 done`; unfinished jobs are listed by job index grouped by status after a semicolon; the line ends with `node <node ID>`, the nodes of several jobs separated by commas in job order, and the field's as the run recorded it, or, for an unfinished shared slice in the current config that recorded none, once it is ready; a run left before the parameter tree, whose record has no `axes`, shows `node unknown (legacy run)` for the slices it holds. After the config starts scanning, the earlier runs that scanned nothing are still listed, marked `not in this config`. A run the current config does not ask for, and a shared slice that is done, is not checked for a ready field with the device the current `config.json` names, which may be another device now: it shows the node its run recorded. A job has seven possible statuses:

- **`done`**: This job's result at this stage has finished writing.
- **`running`**: Currently running.
- **`submitted`**: Submitted to the cluster (a submission record under the generation of the run record), and the scheduler confirms it is still on the cluster.
- **`uncertain`**: Submitted, but querying the scheduler failed or timed out after `120 s`, so its state cannot be confirmed.
- **`failed`**: Submitted but no longer found on the cluster while the result is unfinished; or a local job left a log without completing.
- **`waiting`**: An upstream stage has not finished writing, or a required field is not ready yet.
- **`not started`**: All upstream stages have finished writing, and this job has not been started, has not been submitted, and has no failure log.

Adding `--dry-run` before running prints only the scan points, stages, and job statuses to be run and returns immediately.

## Rules

### Propagation of Node IDs

1. A stage has only four inputs: the setting values used by this stage, the part of the component files it uses, the node IDs of the upstream nodes it directly reads, and the parameter-tree slice seed (for `deposit`, `current`, `readout`, and `digitizer`, derived via `numpy.random.SeedSequence` from the master seed, job index, slice name, and the scanned parameters read up to that slice).
2. The node ID is the fingerprint of these four inputs. The code version and run status are recorded separately in `node.json`.
3. Upstream node IDs enter downstream inputs, so changes propagate downward along the table in "Stages in the Chain": when a stage's node ID changes, the node IDs of stages that read it change too, all the way to the end of the chain.

### Reuse and Sharing

1. Before computing a stage for a scan point, its node ID is computed first. If a node with that node ID already exists, it is reused directly.
2. If two scan points have identical inputs at a stage, their node IDs are identical and both points share that single node.
3. Nodes are append-only. Changing settings back restores the original node ID and points the view back to the original node.
4. When the code version differs from the one recorded in a node, the node is still reused as usual and only a notice is printed.

## Software Implementation

### Module and File Responsibilities

- `src/raser/lifecycle/slices.py`: Dependency queries among stages (who reads whom, transitive closure of upstream stages), and running stages one by one in dependency order within a single job.
- `src/raser/lifecycle/nodes.py`: The nodes themselves: canonical inputs and fingerprints (`fingerprint`, `node_of`), parameter-tree job and slice seeds via `numpy.random.SeedSequence` (`job_seed`, `stage_seed`, `slice_seed`), locking and writing a node (`lock`, `start`, `finish`, `found`), view links (`link`) and the parameter table file (`write_points`).
- `src/raser/lifecycle/workflow.py`: Deciding which results are reused and which are newly computed, coordinating sharing across scan points, and ordering scan-point execution; reading the device file of each slot (including applications of reference slots only, with no top-level `device`), checking each slot's `direct_edep` declaration against its device file, and calling the experiment's `validate` on each scan point before any job starts.
- `src/raser/lifecycle/status.py`: The `raser status` subcommand.
- `src/raser/stages/chain.py`: Assembling the stages into the standard chain; `together=True` of `expand` makes the signal positions of a device one readout chain: all `readout.<position>` run first, then all `digitizer.<position>`, then all `trigger.<position>`; each `digitizer.<position>` reads every `readout.<position>` and each `trigger.<position>` every `digitizer.<position>`, and a range or trigger level left null is set from all positions together.

## Interface

### Options

| Option | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `raser status [path]` | None | None | Prints from `config.json` and `runs/` the status and node ID of each experiment, scan point, and stage of the project |
| `--seed` | None | None | Integer random seed to make simulation results reproducible |
| `--dry-run` | Off | None | Prints only the scan points, stages, and job statuses to be run and returns immediately |

Parameter scans are configured by writing lists in scannable stage sections of `config.json` (for example `"field": {"voltage": [100, 200]}`); see [Experiments, Scan Points, and Seeds](experiments.md) for `config.json` syntax.

### Files Read and Written

Result files are all in nodes; outside the nodes are `config.json`, the symlink views `points/` (`points.json` is a link too; the table itself is a node), and the run records `runs/`, which keep, for each time a command runs, the command, seed, options, number of jobs and each job's log; deleting them loses no result; an independent offscreen preview stores `node.json` and `plots/g4_geometry.png` under `nodes/deposit_vis/<node_id>/`, while interactive previews create no node.

- `<experiment>/config.json`: Read-only in this module. Lists all settings used by the run, separated into the eight sections `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`; see [Experiments, Scan Points, and Seeds](experiments.md) for the format.
- `<experiment>/nodes/table/<node_id>/points.json`: Parameter table. Computed from `config.json` on each run, one row per scan point the run asks for, listing scan-axis values and the node ID used for each stage. `<experiment>/points.json` is a fixed symlink to `points/latest/points.json`.
- `<experiment>/nodes/<stage>/<node_id>/`: Node directory. Contains the files written by this stage and `node.json`; carries a `.part` suffix while being written.
- `./<device>/field/nodes/<node_id>/`: Device field node referenced by all experiments on that device.
- `./<device>/field/mesh/<M[:12]>/`: Cache directory for a registered parametric Gmsh mesh (holding `<file>` and `node.json`); see [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh).
- `./<device>/field/points.json` and `./<device>/field/points/<point>`: the parameter table and the views of the fields, their points named by bias, irradiation flux and field mode, as [Field Stage (`stages/field`)](../stages/field.md) describes.
- `<experiment>/points/<generation>/<point>/<stage>/<job>`: View, a symlink to `../../../../nodes/<stage>/<node_id>`; `<point>/field` points to `../../../../field/nodes/<node_id>` and `<point>/analysis` to `<experiment>/nodes/analysis/<node_id>`. `points/latest` and `points/.<seed_label>` are symlinks to a generation; a generation run without `--seed` is deleted when `points/latest` moves past it, and one that never became `points/latest` is kept.
- `<experiment>/nodes/across/<node_id>/` and `<experiment>/analysis`: the cross-point node, which `analysis` in a generation of views points to, and the fixed symlink to `points/latest/analysis`; absent with fewer than two points that have an `analysis` node, or with an analysis that does not put the points side by side.
- `<experiment>/runs/<point>/<seed_label>/`: run record, each run writing its own `run.<generation>.json` or `run.<run_id>.json` with `run.json` symlinked to the latest one, and `batch/` holding each job's log, per-run job lock, done mark and cluster submission record; `runs/` stores only run records and job logs, and `runs/latest.lock` is the views lock; the field's run records are in `./<device>/field/runs/<point>/`.

Each job stages its slice mark in a private `<slice>_<index>.done.<random>.part` beside the run folder. The temporary file stays in place if the folder moves. The job takes the waiting-list lock and, for runs with views, the views lock. While holding them it checks the run identity, job index and slice inputs, then atomically replaces `batch/<slice>_<index>.done`. Only the current run may publish a mark even when both runs reuse the same node. This also applies to slices skipped because an upstream slice recorded no events.

Formats of data files written by each stage inside its node are documented in [Field Solving and Loading (`core/field`)](../core/field.md), [Energy Deposition and Ionization (`core/deposit`)](../core/deposit.md), [Carrier Drift and Induced Current (`core/current`)](../core/current.md), [Electronics Readout (`core/readout`)](../core/readout.md), [Digitizer (`core/digitizer`)](../core/digitizer.md), [Trigger Stage (`stages/trigger`)](../stages/trigger.md), and [Event Reconstruction (`core/reconstruction`)](../core/reconstruction.md).

### Format of `node.json` and `points.json`

The node ID is the first `12` hex digits of the fingerprint; the fingerprint is the SHA-256 of the canonical JSON of the inputs. Canonical JSON: keys in alphabetical order, no spaces; a float with an integer value is written as an integer (`100.0` and `100` are the same value), other floats are kept as they are; a boolean is not a number; `NaN` and infinity raise an error. A file a component refers to by path (mesh, macro, `.cir`, GDML) enters the inputs as the SHA-256 of its content, not as its path.

Keys of `node.json`:

| Key | Type | In the fingerprint | Meaning |
| --- | --- | --- | --- |
| `stage` | string | no | Stage name |
| `node` | string | no | Node ID |
| `fingerprint` | string | no | Full fingerprint, `64` hex digits; checked before reuse, an error if the name matches and the fingerprint does not |
| `inputs.settings` | object | yes | Keys and values this stage reads from its section of `config.json` |
| `inputs.components` | object | yes | Slot → the whole-content snapshot of the component file (whole-file byte digest for `.cir` and cable JSON, parsed content for the others) |
| `inputs.upstream` | object | yes | Upstream stage read directly → node ID; fields are listed by slot; `analysis` lists the node IDs of the jobs of this point |
| `inputs.version` | integer | yes | Format version of the stage, present only for stages above `0` |
| `inputs.seed` | integer | yes | Plaintext parameter-tree seed of this slice (positive 31-bit integer in $[1, 2^{31}-1]$), only for `deposit`, `current`, `readout`, `digitizer` |
| `job` | object | no | Job number `index`, master seed `master_seed`, slice seed `seed` (when seeded), and run folder name `run` |
| `code` | string | no | Code version, with `+dirty` when the working tree has uncommitted changes |
| `state` | string | no | `running` (being written in `.part`), `done`, `ended` (this stage left nothing for the stages after it to compute, such as a `deposit` that recorded no event; the later stages of this job have no node) |
| `notes` | object | no | What the stage left after running |

What a stage records for itself goes under top-level keys of its own, such as `axes`, `read`, `solved` of `field` (Gmsh field nodes also record `inputs.mesh`), merged with the keys above when written. See [`stages/field`](../stages/field.md#gmsh-mesh-preparation-fingerprinting-and-publishing-ensure_gmsh_mesh) for the `inputs` and `notes` fields of `field/mesh/<M[:12]>/node.json`.

`points.json` is an object keyed by point name, with three entries per point: `measures` holds, per stage, the fingerprint of what is measured (see "Which jobs `analysis` counts" above), by which `analysis` finds the jobs of the point; `values` holds the "section.key" and value of each scan axis; `nodes` holds the node IDs of each stage, one node ID for `field` and `analysis`, and a list of node IDs ordered by job number for `deposit` through `reconstruction`.

```json
{
  "voltage_100": {
    "values": {"field.voltage": 100},
    "nodes": {"field": "c41f0a9d2b7e", "deposit": ["3f9a0c1d22e4", "8b02e6f4a1c9"], "analysis": "e07d5b3a914c"}
  }
}
```

The lock file of a node is `.<node_id>.lock` beside the node directory.
