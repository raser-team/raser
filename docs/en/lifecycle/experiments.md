# Experiments, Scan Points, and Seeds

`src/raser/lifecycle/workflow.py`, `src/raser/lifecycle/new.py`, `src/raser/lifecycle/nodes.py`, and `src/raser/core/seeding.py` receive the benchmark commands, application commands, and `raser new` command dispatched by [Command-Line Interface (`raser`)](../cli.md) together with the eight stage commands from [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md), and read the definitions of each experiment class. This module copies example projects from `examples/` to create new projects, locates project and experiment folders, reads the configuration file `config.json` sectioned by the eight stages (read-only for regular commands), expands parameter scan points from lists in scannable stage sections, computes input fingerprints for each stage node, maintains the node directories `nodes/<stage>/<node_id>/` (including `node.json`), the parameter table `points.json` stored as a node, and the symlink views `points/<generation>/<point>/<stage>/<job>`, and derives deterministic parameter-tree seeds and named random streams for stage slices and jobs. Planned nodes and jobs are handed to [Slices and Reruns](slices.md) for fingerprint reuse and code-version checking, and to [Jobs, Logs, Locks, Resuming, and Cluster Submission](jobs.md) to lock nodes and launch local or cluster jobs; once stages finish, [Statistical Analysis Stage (`stages/analysis`)](../stages/analysis.md) aggregates results across scan points and writes cross-point trend plots into the `across` node, viewed through `<experiment>/analysis`.

## Behavior

### Experiment Classes, Projects, and Directory Layout

Each benchmark or application is a Python class inheriting from the `raser` experiment base class, specifying which stages it consists of, which devices it uses, and what role each device plays (such as device under test or reference device); the class does not store setting values—values come solely from `config.json`, no default values are kept in code, and if a required key is missing an error is raised identifying the missing `"section.key"`. The device passed on the command line replaces the device under test (for example, `telescope` uses `TAICHU3` as reference layers by default with two devices under test in the middle, and the device passed on the command line replaces both of them). Official benchmark classes live in the `raser_bench` package (`signal`, `timeres`, `tct`, `telescope`), with output placed under the device's project at `work/<device>/<bench>/`; official application classes live in the `raser_app` package (`bmos`, `cflm`, `hbf`, `hemt`, `pimg`), with output placed under `work/<app>/`, where the device itself can serve as a scan axis (multiple device axes are supported) to compare results across different devices. User-defined benchmarks or applications are likewise written as Python classes inheriting from the experiment base class, placed in a user package and registered under `[project.entry-points."raser.experiments"]` in `pyproject.toml` or placed in `*.py` files at the project root for automatic discovery, and registered by name (see [Architecture Overview](../architecture.md#experiments-are-python-classes)). Stage names (`field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, `analysis`) and their short commands (`fld`, `dep`, `cur`, `rdo`, `digi`, `trig`, `reco`, `ana`), along with `status`, `new`, `model`, and `device`, are reserved words and are not used as experiment folder names.

A device folder or an application folder under `work/` constitutes a project; each example in `examples/` is also a project with a complete `config.json` (such as `examples/HPK-Si-PiN/` and `examples/bmos/`). Examples can be run in place inside `examples/`, storing results in their own project; to keep an example untouched, copy it first with `raser new --from` and edit the copy's `config.json`. When an experiment command is given a name (for example `raser signal HPK-Si-PiN` or `raser bmos`), it looks first for `work/<name>/`, then `examples/<name>/`, and finally `./<name>/` under the current directory; if none of the three exists, it exits with an error. Running `raser new --from <example> <path>` copies all of `examples/<example>` into a new project with a complete configuration, independent of the example thereafter:

```bash
raser new --from HPK-Si-PiN work/my-PiN
raser signal my-PiN
```

When referencing a device, if the project folder has its own device file, that file takes precedence; when only a device name is given, it is looked up in the `raser/components/device/` component library (see [Device Definition (`components/device`)](../components/device.md)). The component library is used only to locate device files; the project itself must exist in one of the three locations above, so having the device in the library still exits with an error—use `raser new --from` to create a new project.

The results of an experiment are stored in two layers: content-addressed nodes underneath, and symlink views organized by scan point on top. Result files are all in nodes; outside the nodes are `config.json`, the symlink views `points/` (`points.json` is a link too; the table itself is a node), and the run records `runs/`, which keep, for each time a command runs, the command, seed, options, number of jobs and each job's log; deleting them loses no result. The directory layout of a device project and an experiment folder is as follows:

| Path | Contents |
| --- | --- |
| `<device_project>/field/nodes/<node_id>/` | Field nodes for this device (containing electric field, weighting field, IV/CV, device parameter circuit diagram, and `node.json`), shared by all experiments on this device |
| `<device_project>/field/points.json`, `<device_project>/field/points/<point>` | The parameter table and the views of the fields: the bias, irradiation flux, field mode, the field settings of the experiment's own and node ID of each point; `points/<point>` is a symlink to `../nodes/<node_id>` |
| `<experiment>/config.json` | Sectioned configuration file listing all settings used by this run, sectioned into the eight stages `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis` |
| `<experiment>/points.json` | Fixed symlink to `points/latest/points.json`: the parameter table of the last whole run, one row per scan point that run asked for, recording each scan axis value and the node ID used for each stage |
| `<experiment>/nodes/<stage>/<node_id>/` | Stage node folder holding the files written by this stage for that set of inputs, stage plots, and a `node.json`; `deposit` through `reconstruction` have one node per job, and `analysis` has one node per scan point |
| `<experiment>/nodes/table/<node_id>/points.json` | The parameter table of one run, stored as a node whose ID follows from the content of the table |
| `<experiment>/points/<generation>/` | One generation of views, where `<generation>` is `.<seed_label>.<time>_<random>`: each command makes a new generation, never renamed once made; its `points.json` links to the table node of that run (`../../nodes/table/<node_id>/points.json`), and when more than one point has an `analysis` node, `analysis` links to `../../nodes/across/<node_id>` |
| `<experiment>/points/<generation>/<point>/<stage>/<job>` | Scan-point view: `deposit` through `reconstruction` have one folder per stage, with one symlink per job pointing to `../../../../nodes/<stage>/<node_id>`; `<point>/field` points to `../../../../field/nodes/<node_id>` and `<point>/analysis` points to `../../../nodes/analysis/<node_id>`, each as a single symlink |
| `<experiment>/points/.<seed_label>` | Symlink to the current generation of this seed label; running the same seed label again points it at the new generation |
| `<experiment>/points/latest` | Symlink to the generation of the last whole run; only a command that runs the whole chain changes it, once every point is done |
| `<experiment>/nodes/across/<node_id>/` | Cross-point statistics and trend plots; the inputs are the point names, scan values and `analysis` node IDs of the points that have an `analysis` node, in the order of the points in the parameter table; the node is reused when this set of points returns to what it was |
| `<experiment>/analysis` | Fixed symlink to `points/latest/analysis`; absent when fewer than two points of the last whole run have an `analysis` node |
| `<experiment>/runs/<point>/<seed_label>/` | Run record: `run.json` records the command, master seed, plaintext per-job/slice seeds (`job_seeds`), options, and number of jobs, and `batch/` holds each job's log `job_<job>.log`, job lock `job_<job>.lock`, done mark and cluster submission record; the seed label is `seed_<seed>` when `--seed` is given and the start time with a four-digit random hexadecimal suffix otherwise (such as `2026_1129_161500_3fa2`), a new one for each run without `--seed`; when that label is taken (a point already has a run record of it or its lock, or `points/.<seed_label>` exists) `_2`, `_3` is appended, and the label is settled before the lock of the config is let go, so two runs started at once get different labels; the point of an experiment that scans nothing is named `default`; `run.json` also records the generation of the run, `generation`; besides the run records, `runs/` holds only the `g4_geometry.png` written by `-g4_vis`; fields have no seeds, and their run records are in `<device_project>/field/runs/<point>/` |
| `<experiment>/runs/latest.lock` | Views lock: adding links to a generation, making or retiring a generation, and changing `points/latest` all happen under this lock; when the file system cannot lock, these commands stop with an error |

When running `raser <options>` directly in the root of an experiment folder that already contains a valid `config.json`, the CLI entry point automatically reads the experiment command words and device name from `config.json` and inserts them after leading global options (`-b`, `-t`, etc.). If `raser -s 2` is run directly outside the root of an experiment folder containing a valid `config.json` (for example, inside a subfolder or in a directory without `config.json`), the CLI parses the arguments verbatim and reports an error:

```text
raser: error: argument command: invalid choice: '2' (choose from ...)
```

This happens because `raser` auto-completes the command words and device name only when `config.json` exists in the current working directory, the experiment command recorded in it is registered, and the command line contains no other command name, short alias, or `-h`/`--help`/`--version`. Either `cd` back to the root of the experiment folder and rerun, or write out `raser <command> <device> ...` in full.

### Sectioned Configuration and Parameter Scans

`config.json` in each experiment folder is sectioned by the eight stages in the chain (one section each for `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`) and is the sole source of all experiment settings; regular commands only read `config.json` and never write back to it. Component files are stored under `raser/components/` in folders grouped by kind (`device/` holds devices; `source/` holds radioactive sources and beams; `g4setup/` holds Geant4 setups; `g4macro/` holds Geant4 visualization macros; `laser/` holds lasers and absorption tables; `afe/` holds front-end amplifiers, termination circuits, and cables; `digitizer/` holds sampling and quantization settings; and `trigger/` holds trigger conditions).

Within a scannable stage section (`field`, `deposit`, `current`, `readout`), a single value fixes that setting while a JSON list scans over those values, expanded by Cartesian product across all scanned keys into a set of scan points; changing a list back to a single value ends the scan. In an analysis/non-scannable section (`digitizer`, `trigger`, `reconstruction`, `analysis`), a list (such as `reconstruction.fractions`) remains a single setting value, not a scan. For example, setting two bias voltages in the `field` section of `config.json`:

```json
"field": {"voltage": [100, 200], "irradiation_flux": null, "mode": "full"}
```

On each run, the program computes the parameter table of the run from `config.json`, makes a new generation of views `points/<generation>/`, links the existing nodes under its `<point>/`, and links each job as it finishes; once a command running the whole chain has every point done, `points/latest` is pointed at this generation, see [Architecture](../architecture.md#views). Point names are named from scan-axis values (such as `voltage_100`, `voltage_200`) as human-readable entry points; after modifying settings or adding a scan axis, a point name may remain unchanged while the node its symlink points to updates accordingly, keeping parameters and results strictly matched by fingerprint. A value that is scanned or set has to name a folder, with letters, digits and `._+-` only; a value that is an object, which another command hands over when it solves what it needs first (as the field settings of an experiment's own), names no folder and is not held to this. Values inside a point name are formatted as follows:

- **Numbers (finite `int` or `float`, excluding `bool`)**: formatted by `nodes.number_text` at full precision without rounding to six significant digits, equal values being written the same and unequal values differently (between `int` and `float` too)—`0` (including `-0.0`) is written `"0"`; numbers whose base-10 exponent lies in $[-4, 6)$ are written in fixed-point form without trailing zeros (such as `200`, `-200`, `0.05`, `200.0000001`, `0.05000001`, `0.0001`), and all others in scientific notation `<mantissa>e±XX` (such as `1e+15`, `1.000000000000001e+15`, `1e-05`); a large integer that no float equals is written with all its digits (such as `1000000000000000100`) and is rejected beyond 200 digits; non-finite floats (`NaN`, `Inf`) are rejected. Common values keep their existing spelling verbatim.
- **String values**: strip any trailing `/` and take the final segment (such as `Sr90` for `decay/Sr90`). Every formatted value may contain only `[A-Za-z0-9._+-]`, and distinct values that produce the same folder text are rejected before any job starts.
- **Length**: a point name is at most 200 bytes and a longer one is rejected; the names of scan points are checked before any job starts.

### Node Fingerprints, Cross-Point Reuse, Version Notices, and Node Locks

One result computed by a stage for a given set of inputs is a node. A node's inputs consist of four items:

1. the setting values used by this stage;
2. the part of the component files used by this stage;
3. the node IDs of its upstream nodes;
4. the stage slice seed (for measurement stages `deposit` and `current`, as well as `readout`'s NGspice noise and `digitizer`'s clock phase and aperture jitter), derived on the deterministic parameter tree according to the "Seeds" section below. When `--seed` is omitted, the master seed is taken from the launch timestamp, so each run is a new measurement; to reuse nodes across runs, pass the same `--seed`.

The fingerprint is computed from these four inputs, and the fingerprint is the node ID. `node.json` inside `nodes/<stage>/<node_id>/` records these inputs verbatim (including `inputs.seed` and `job.seed` for seeded slices), and additionally records the code version and run status.

Whenever fingerprints match, a node is reused directly regardless of which scan point or run computed it. A seeded run forms a deterministic parameter tree: each stage slice depends only on the scanned parameters read up to that slice, so upstream slices that do not read a downstream scanned parameter share one node automatically (computed once), while once a scan branches, each branch derives an independent child seed. To obtain statistically independent upstream events as well, run with a different `--seed`. For example, when scanning both `"voltage": [100, 200]` in `field` and two values of a resistor in `readout` on `signal`: `deposit` reads neither `field.voltage` nor the `readout` resistor, so all four scan points automatically share `1` `deposit` node (computed once); `current` reads `field` (`field.voltage`), so `current` branches by bias and produces `2` nodes (one per bias, each deriving an independent child seed, while both resistor values share these two nodes); `readout` and downstream stages produce `4` nodes (two bias values times two resistor values).

Nodes are append-only: changing the number of events per job from `20` to `40` changes the fingerprints of all stages and writes new nodes while the old nodes remain under `nodes/`; running with the event count back at `20`, the `<point>/<stage>/<job>` views of the new generation point back to the original old nodes, reusing all of them directly. When the code version differs from the code version recorded in a node's `node.json`, the program prints only a notice and reuses the existing result as usual.

During concurrent runs, each node is locked individually; a node being written carries a `.part` suffix and is renamed to its final name only when writing finishes, so every node with a final name is a complete result. If the underlying network filesystem does not support `flock`, a warning is printed to the terminal and execution continues:

```text
warning: <lock_file_path> cannot be locked here (Operation not supported): nothing keeps another command off it
```

When this warning appears, avoid launching concurrent write commands against the same experiment manually.

### Seeds

A run has one master seed, given by `--seed <integer>`; when omitted, the run directory is named after the launch timestamp and the master seed is chosen randomly via `secrets.randbits(31)`. A seeded run forms a deterministic parameter tree: each stage slice's seed depends only on:

1. the master seed;
2. the job index (`0` through the job count given to `-s` minus `1`);
3. the slice name (for example `"deposit"`, `"current"`, `"readout"`, or `"digitizer"`);
4. the values of only the scanned parameters read up to that slice (by the slice itself or any of its transitive upstream slices, sorted alphabetically by `"section.key"` and formatted as canonical JSON).

Display short names in `names` and point names do not enter the derivation: renaming a point in `names` or adding a scan axis not read by a slice leaves that slice's seed unchanged. Seeds are derived transparently via `numpy.random.SeedSequence` (encoding the master seed, job index, canonical scanned-branch string, and slice name as unambiguous integer and UTF-8 byte sequences) into positive 31-bit integers in $[1, 2^{31}-1]$ (because ROOT's `TRandom3` treats `0` as random):

$$\text{seed}_{\text{slice}} = 1 + \left(\operatorname{SeedSequence}\!\left(\text{master\_seed},\, \text{job},\, \text{branch},\, \text{slice}\right) \bmod (2^{31} - 1)\right) \tag{1}$$

For example, master seed `123`, job `0`, scanned branch `{"field.voltage": 100}`, and slice `"current"` yield `nodes.slice_seed(123, 0, "current", {"field.voltage": 100}) == 2086414499` in a single `_derive_seed` call (unsliced workflows call `nodes.job_seed(master_seed, job, branch)` in one step).

Within a slice, named `ROOT.TRandom3` streams are then derived by name from the slice seed via `core.seeding.stream(name)` (Eq. (2)), with `readout`'s NGspice noise seed being one of them. The actual integer seeds used by each job and slice are recorded in plaintext in `run.json` (`job_seeds`) and each node's `node.json` (`inputs.seed` and `job.seed`) so advanced users can inspect or reproduce them directly.

- **Adding jobs**: Changing `-s 3` to `-s 5` under the same `--seed` leaves the seeds of jobs `0`, `1`, and `2` unchanged, so their nodes are reused as usual and only jobs `3` and `4` are newly computed; because the jobs aggregated by `analysis` have changed, each point's `analysis` is computed into a new node, the cross-point statistics are computed into a new `across` node, and `<experiment>/analysis` is pointed at it; the old nodes stay.
- **Scanning bias voltage**: Under `"voltage": [100, 200]` in `field`, `deposit` does not read `field.voltage` and shares a single node across both points, whereas `current` reads `field` and derives an independent child seed for each bias (`100` and `200`).
- **Scanning a readout resistor**: When scanning only keys in the `readout` section, neither `deposit` nor `current` reads them, so both `deposit` and `current` nodes are shared across points, while `readout` and downstream slices branch with independent child seeds.
- **Independent upstream events**: Because upstream slices that do not read a downstream scan automatically share one node, run again with a different `--seed` whenever statistically independent upstream events are needed.

### Multi-Point Scheduling and Cluster Resubmission Checks

In multi-point experiments, the program first prepares shared nodes needed by the points (such as `work/<device>/field/nodes/<node_id>/`) and then schedules pending jobs for each scan point in turn. Scan points are independent of one another: if one point enters a waiting state because a prerequisite is not ready, or fails because job execution raises an exception, the program continues running the remaining scan points and lists all failed points together before exiting:

```text
1 of 2 points failed:
  ...
```

When rerunning a command with `-b` on a login node, the program queries the cluster scheduler (`hep_q` or `condor_q`, timeout `120` $\text{s}$) for the liveness of submitted jobs: if a job is still on the cluster, it prints `are submitted already` and skips it; if a job is no longer on the cluster and has not finished, it prints `is no more on the cluster: it failed and is submitted again` and automatically resubmits it; if the scheduler errors or times out so it cannot be queried, it prints `the scheduler cannot be asked; left as it is` and leaves it unchanged.

## Rules

### Built-in Constants

The table below lists the built-in constants and fixed runtime parameters in `src/raser/cli/raser.py`, `src/raser/lifecycle/workflow.py`, `src/raser/lifecycle/nodes.py`, and `src/raser/core/seeding.py`. They are module-level constants hardcoded in the source:

| Constant | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| `GLOBAL_OPTIONS` | `{"-t", "--test", "--batch"}` (plus regex match `r"-b+"`) | None | Leading global options kept at the front by `_experiment_arguments` in `cli/raser.py` when auto-completing command words and device name inside an experiment folder |
| `SHORT` | `{"fld": "field", "dep": "deposit", "cur": "current", "rdo": "readout", "digi": "digitizer", "trig": "trigger", "reco": "reconstruction", "ana": "analysis"}` | None | Command-line short-alias map for the eight stage subcommands in `cli/raser.py` (full names are always used when writing files and folders) |
| `_STARTS` | `4` | attempts | Maximum number of attempts by `_run_again` in `workflow.py` to relaunch a waiting command or this experiment's command when a cluster job finishes |
| `_PAUSE` | `30` | $\text{s}$ | Sleep interval between consecutive relaunch attempts in `_run_again` in `workflow.py` |
| `_WAITING_DEPTH` | `8` | levels | Maximum recursion depth for `_start_again` in `workflow.py` to automatically relaunch external waiting commands on the cluster |
| Derived seed modulus | $2^{31}-1$ (`2147483647`) | None | Modulus in `nodes.py` (`SeedSequence`) and `seeding.py` (`SHA-256`) for mapping derived integers to positive 31-bit integer seeds (range $[1, 2^{31}-1]$ after adding `1`) |

### Command-Line Completion and Entry-Point Dispatch

`main(argv)` in `src/raser/cli/raser.py` parses and dispatches commands in the following order:

1. **Auto-completion inside an experiment folder (`_experiment_arguments(argv)`)**: Checks `config = Path.cwd() / "config.json"` in the current working directory. If any of the following conditions holds, returns `argv` unchanged:
   - `not config.is_file()`;
   - `{"-h", "--help", "--version"}.intersection(argv)` is non-empty;
   - any argument in `argv` belongs to the registered command table `APPLICATIONS` or the short-alias table `SHORT`.
   Otherwise reads `config.json` to extract experiment command words `words` and device name `device` (an empty list `[]` for an application, which reads its device from `config.json` itself); if `words` is empty or its first word is unregistered, returns `argv` unchanged. Otherwise scans rightward from index `lead = 0`, skipping all leading global options satisfying `argv[lead] in GLOBAL_OPTIONS` or `re.fullmatch(r"-b+", argv[lead])`, and returns `[*argv[:lead], *words, *device, *argv[lead:]]`.
2. **Merging top-level global options**: Calls `build_parser().parse_args(argv)` to obtain the dictionary `kwargs`, and expands the subcommand name via `command = SHORT.get(kwargs["_command"], kwargs["_command"])` (if `None`, prints help and returns exit code `1`). If the top-level `-b`/`--batch` cumulative count `kwargs["global_batch"] != 0`, executes:
   - `kwargs["dry_run"] = kwargs["dry_run"] or kwargs["test"]`;
   - `kwargs["batch"] = True`;
   - `kwargs["mem"] = max(kwargs["mem"], kwargs["global_batch"])`;
   - `kwargs["global_batch"] = 0`.
3. **Setting project root context and running the command**: Sets `kwargs["_argv"] = argv` and `kwargs["_entry_command_prefix"] = (command,)`. When `RASER_PROJECT_PATH` is not set explicitly, the command first infers an initial project in the lookup order of the "Experiment Classes, Projects, and Directory Layout" section (benchmark commands look up the device name and application commands look up the application name in `work/<name>/`, `examples/<name>/`, and `./<name>/` in turn); once the actual experiment folder `root` is resolved, experiment commands, child jobs (`--job-dir`), stage commands, `raser field <experiment folder>`, and `raser status` all determine the owning project root through the single shared helper `project_of_experiment(workflow, root)` (`root` itself for applications; `root.parents[len(words) - 1]` for benchmarks whose trailing path parts match `workflow.words` and do not hold `components/`, otherwise `root`), ensuring every slice and child job uses the same project root (see [Common Infrastructure (`supports`)](../supports/README.md) for path resolution). Enters `project_root_context(project, kwargs.get("_components", ()))` and calls `kwargs["_run"](kwargs)`; if `MissingDependency` or a `ModuleNotFoundError` belonging to `ROOT_MODULES` is caught, prints a hint to stderr and returns exit code `1`; before exiting, calls `process.close()` in `finally`.

### Configuration Parsing, Node Planning, and Locked Scheduling

After an experiment command or stage command starts, it expands scan points, computes node fingerprints, and schedules jobs in the following steps:

1. **Locating the project and reading sectioned `config.json`**: A benchmark experiment's folder is `<device_project>/<bench>/`, and an application experiment's folder is `<app_project>/` itself, with the project located in the lookup order of the previous section (such as `work/HPK-Si-PiN/signal/`, `examples/HPK-Si-PiN/signal/`, or `work/bmos/`). Reads `config.json` read-only at the experiment root (containing `workflow`, optional `device`, `names`, and the eight sections `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`; rejects unknown top-level keys with `ValueError`). If the experiment root has no `config.json`, raises `FileNotFoundError` naming its path and `raser new --from <example> <path>`, and creates no file. The exception is `raser field <device>` given a bare device name (see [Field stage](../stages/field.md)): when its `field/config.json` is not there (neither an empty `{}` nor a broken symlink; those raise the error above and are left as they are), the command takes `field.mode` `"full"` and `field.irradiation_flux` `null` as its settings and writes that `config.json` in the eight sections (as `examples/HPK-Si-PiN/field/config.json`) once it holds the config lock and the point folders it writes; `--dry-run` only prints and writes nothing; a config another process wrote first, read again under the lock, is used as it is. Solving a shared field for another experiment does not read the field's `config.json`: when there is none it writes the same one as above, and one that is there (an empty `{}` and a broken symlink included) is neither read nor changed. Regular commands never write back to `config.json`. Lists inside scannable stage sections (`field`, `deposit`, `current`, `readout`) become scan axes, while single values and lists inside non-scannable sections (`digitizer`, `trigger`, `reconstruction`, `analysis`) stay fixed settings. Before scan points are expanded, an experiment class that chooses its stages by a setting (for now only `reconstruction.hits` of a chain experiment, see [Chain and stage entry points](../stages/README.md#experiment-classes-that-run-the-chain)) has the stages of this run decided once from `config.json`.
2. **Expanding scan points and computing stage node IDs**: Generates a scan point for each combination in the Cartesian product of scan-axis values, computes each stage's node ID from the setting values used by that stage, the used portions of component files (the project's own device file or the stage's components under `raser/components/`), upstream node IDs, and slice seeds (derived via `numpy.random.SeedSequence` from the master seed, job index, slice name, and the scanned parameters read up to that slice), writes the parameter table into `nodes/table/<node_id>/` and `run.json` (including plaintext `job_seeds`), and makes a new generation of views `points/<generation>/`, linking the existing `<point>/<stage>/<job>`.
3. **Comparing node fingerprints and code version `_commit()`**: Obtains the current code version identifier `_commit()` (`f"raser {raser.__version__}"` when `REPO_ROOT is None`; otherwise runs `git rev-parse HEAD` and `git status --short` under `REPO_ROOT`, returning the commit hash when the worktree is clean and appending `"+dirty"` when uncommitted changes exist; a source tree that is not a git repository, such as one unpacked from an archive, has no commit to read and also gives `f"raser {raser.__version__}"`). If the target node `nodes/<stage>/<node_id>/` (or `<device_project>/field/nodes/<node_id>/`) already exists, reuses that node directly; if the code version recorded in its `node.json` differs from the current `_commit()`, prints a notice and reuses it as usual. If `--dry-run` is true, prints the scan points, stages, and job plan and returns immediately.
4. **Node locking, `.part` writes, and launching local or cluster jobs**: For each node to be computed, calls `_lock` to open the lock file in append mode and execute `fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)` (on `BlockingIOError`, closes the handle and raises `Running`; on `OSError` whose `errno` is in `(errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL)`, prints a warning and returns `None`). During computation the node carries a `.part` suffix, and after writing data files and `node.json` it is atomically renamed to its final node directory. Local and cluster jobs are launched by the following rules (see [Jobs, Logs, Locks, Resuming, and Cluster Submission](jobs.md)):
   - single scan point, `-s` omitted, no `-b`: executes `_run_job` directly in the current process with Python stdout and stderr mirrored to the log via `_logged`;
   - multiple scan points, `-s` omitted, no `-b`: calls `_own_process` to spawn an independent subprocess `jobs._run_local_job` for each scan point;
   - `-s` or `-b` passed: calls `jobs.run_indexed_jobs` to run in parallel via a local process pool or package and submit to the cluster scheduler (when `RASER_SUBMIT_QUEUE` is enabled, prints `the jobs go to the queue the host submits: a job that waits for others is not started again by itself; run the command again when those are done`).

### Random Seed Initialization, Named Random Streams, and Automatic Cluster Resume

Random number generators for measurement stages and jobs are seeded centrally in `src/raser/core/seeding.py`, and automatic resume after cluster job completion is executed by `_start_again` and `_run_again` in `src/raser/lifecycle/workflow.py`:

1. **Resetting global random number generators (`seeding.seed_generators(seed)`)**: Sets the module variable `_job_seed` to `int(seed)`, synchronously executes `random.seed(_job_seed)` and `ROOT.gRandom.SetSeed(_job_seed)`, and calls `_streams.clear()` to clear cached named random streams.
2. **Deriving independent named random streams (`seeding.stream(name)`)**: When a physics module calls `seeding.stream(name)` to obtain a `ROOT.TRandom3` instance named `name` (such as `"drift"`, `"diffusion"`, `"source"`, `"ionization/<event>"`), returns the cached instance if `name in _streams`; if `name not in _streams`:
   - when `_job_seed is None` (before `seed_generators` is called), sets the stream seed $\text{seed}_{\text{stream}} = 0$ (randomly initialized by ROOT);
   - when `_job_seed is not None` (where `_job_seed` is the stage slice seed from Eq. (1)), computes the SHA-256 digest of the UTF-8 bytes of `f"{_job_seed}/{name}"`, takes the first `8` $\text{B}$ as a big-endian unsigned integer, and maps it into $[1, 2^{31}-1]$:

     $$\text{seed}_{\text{stream}}(name) = 1 + \left(\operatorname{int\_from\_bytes}\!\left(\operatorname{SHA256}\!\left(\text{"\{\_job\_seed\}/\{name\}"}\right)[0:8],\, \text{"big"}\right) \bmod (2^{31} - 1)\right) \tag{2}$$

     where $\text{seed}_{\text{stream}}(name)$ is the positive integer seed passed to `ROOT.TRandom3` (dimensionless, range $[1, 2^{31}-1]$), `_job_seed` is the current integer seed (dimensionless), and `name` is the stream name string. Constructs `_streams[name] = ROOT.TRandom3(seed)`, stores it in the cache, and returns it.
3. **Automatically relaunching commands after cluster job completion (`_start_again`, `_run_again`)**: When environment variable `RASER_CLUSTER_JOB` is non-empty and the current job has completed new computation progress, reads the current recursion depth `depth = int(os.environ.get("RASER_RESUBMIT_DEPTH", "0"))`:
   - first iterates over the list of external commands waiting on the current shared result: if `depth >= _WAITING_DEPTH` (`8` levels), prints `not starting raser <command>: <depth> starts deep`; otherwise calls `_run_again` to relaunch that external command and removes it from the waiting list on success;
   - then checks this experiment's resume command (recorded when `RASER_SUBMIT_QUEUE` is not enabled): if `depth` has reached the number of slices in the chain, prints `not starting the command again: <depth> starts deep, ...` and returns; otherwise calls `_run_again` to relaunch this experiment's command so downstream jobs waiting on upstream completion are submitted;
   - `_run_again(words, cwd, depth)` prints `starting the command again: raser <command>`, sets `RASER_RESUBMIT_DEPTH` to `str(depth + 1)` in the subprocess environment, and tries up to `_STARTS = 4` times under `cwd` (with `time.sleep(_PAUSE)`, i.e., `30` $\text{s}$, between consecutive attempts); returns `True` as soon as any attempt exits with code `0`, or prints `the command did not start again in 4 tries: give it again when the jobs it waits for are done` and returns `False` if all `4` fail.

## Software Implementation

### Source File Responsibilities

- `src/raser/lifecycle/experiment.py`: the experiment base class `Experiment` and the device slot `Slot`.
- `src/raser/lifecycle/nodes.py`: Implements canonical JSON normalization (`canonical`), lossless point-name number formatting (`number_text`), content-addressed node fingerprints (`node_of`), deterministic parameter-tree seed derivation via `numpy.random.SeedSequence` (`job_seed`, `stage_seed`, `slice_seed`), node locking and `.part` atomic writes (`lock`, `start`, `finish`, `found`), symlinks (`link`).
- `src/raser/lifecycle/workflow.py`: Provides the concurrent-occupancy exit exception `Running`; implements `raser new --from` example project copying, shared run option registration `run_arguments`, read-only sectioned `config.json` parsing and scan-point expansion, plaintext `job_seeds` recording in `run.json`, node fingerprint planning, making, linking, publishing (`points/latest`) and retiring the table node and the generations of views `points/<generation>/`, taking over the older layout, shared field node preparation, multi-point local and cluster job scheduling, and automatic cluster resume `_start_again`/`_run_again`.
- `src/raser/core/seeding.py`: Maintains the module-level current seed `_job_seed` and named random stream dictionary `_streams`; provides `seed_generators(seed)` to seed Python `random` and `ROOT.gRandom` together and clear the stream cache, and `stream(name)` to derive via SHA-256 and cache independent `ROOT.TRandom3` instances by stream name.
- `src/raser/cli/raser.py`: Defines the `raser` CLI entry point `main` and argument parser `build_parser`, maintains the subcommand map `APPLICATIONS` and the eight-stage short-alias map `SHORT`; provides `_experiment_arguments` to auto-complete command words and device name in the root of an experiment folder containing `config.json`, and merges top-level `-b`/`-t` global options into subcommand arguments.

### Core Data Structures

| Data structure and fields | Type and default | Unit | Meaning |
| --- | --- | --- | --- |
| Experiment base class and experiment subclasses | Python classes | None | Base class inherited by `raser_bench`, `raser_app`, and user-defined experiments, declaring the stages included in the experiment, the device list, and each device's role (such as device under test or reference device); discovered via the `raser.experiments` package entry point or project folders and registered by name (see [Architecture Overview](../architecture.md#experiments-are-python-classes)) |
| Class attributes of `Experiment` | `name` (the command word), `stages`, `devices` (slot name → `Slot`, in the order of the experiment), `components`, `application` (default `False`) | None | An experiment of a single tested slot names it `Device`; a slot name uses letters, digits, `_` and `-` only; with `application` `True` the output goes to `work/<name>/` and the command takes no device: with a tested slot its device is the `device` of `config.json`, whose absence is reported as `config.json has no device` before any job starts; with reference slots only, `device` is not read and each slot reads its own device file; otherwise the output goes to `work/<device>/<name>/` |
| `Slot(role, device, positions, direct_edep)` | `role` is `"tested"` (default) or `"reference"`; `device` defaults to `None`; `positions` defaults to `()`; `direct_edep` defaults to `False` | None | A tested slot takes the device given on the command line or in `config.json` and names no `device`; a reference slot must name its `device`; a test has at least one tested slot, an application may have reference slots only; `positions` are the places the device takes, one place named as the slot when omitted; a position name is in one slot only, otherwise `<experiment>: the position <position> is in the slots <slot> and <slot>; a position is in one slot` is raised; a slot with `direct_edep = True` only records its deposited energy in `deposit` and has no `field`, `current`, `readout`, `digitizer`, `trigger` or `reconstruction` stage and no `field.<slot>.*` setting; its device file must also say `"direct_edep": true`. The check is made on the device file as the settings of `config.json` leave it, and on the implicit slot `Device` of an experiment of one device too; in the file `direct_edep` may only be `true`, any other value such as `1`, `"true"` or `false` is refused with `the device <device> of the slot <slot> has direct_edep = <value>; when present, direct_edep must be written as true`, and a mismatch with the declaration with `the slot <slot> is declared with direct_edep=…, its device <device> has direct_edep=…`, both before any job starts |
| `Chain.validate` | `(options, files, left_out) -> None` or `None` (default) | None | The experiment's own check: once the settings and files of every scan point to run are resolved and before any job starts, called once for each point with its whole settings and files (the components that later stages read included) and an empty `left_out`; raising refuses the command, which starts no job |
| `Running` | Subclass of `SystemExit` | None | Concurrent-occupancy exit exception raised when the target lock file is already held by another process |
| `seeding._job_seed` | `int \| None`, default `None` | None | Current integer random seed written by `seed_generators` (range $[1, 2^{31}-1]$) |
| `seeding._streams` | `dict[str, ROOT.TRandom3]`, default `{}` | None | Dictionary caching independent `ROOT.TRandom3` instances by stream name `name` within the current job or stage |

## Interface

### Command-Line Options and Configuration Sections

The table below lists the shared run options and configuration sections users can set on the command line and in `config.json`; other runtime control parameters (such as the derived seed modulus, automatic cluster resume retry count `_STARTS`, retry interval `_PAUSE`, and external waiting recursion depth limit `_WAITING_DEPTH`) are hardcoded in the code.

| Option or config section | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `--version` (top-level position) | None | None | Prints the current `raser` version number and exits |
| `-h`, `--help` | None | None | Prints help for the top-level command or a subcommand and exits |
| `-b`, `--batch` (top-level position) | `0` | tiers (`8000 MB`/tier) | Can be stacked to accumulate count (e.g., `-b`, `-bb`, `-bbb`); when non-zero, enables cluster submission and updates the memory tier to `max(-mem, count of b)` |
| `-t`, `--test` (top-level position) | `False` | None | Takes effect only when combined with top-level `-b`: sets `dry_run` to `True` to only check and preview submission details |
| `raser new --from <example> <path>` | None (required) | None | Copies all of `examples/<example>` into a new project at `<path>` with a complete `config.json`, independent of the example thereafter |
| `-s`, `--jobs <integer>` | `None` (treated as `1`) | jobs | Sets the number of parallel jobs per scan point, with job indices `0` through `<integer>-1` |
| `--seed <integer>` | `None` (timestamped run directory, `secrets.randbits(31)` master seed) | None | Sets an integer random seed to make the measurement stages (`deposit`, `current`) and `readout` noise reproducible |
| `--dry-run` | `False` | None | Prints only the scan points, stages, and job statuses to be run and returns immediately |
| `-b`, `--batch` (subcommand position) | `False` | None | Submits pending jobs to the cluster queue |
| `-mem <tier>` | `1` | `8000 MB` | Memory tier requested per job in cluster mode (actually requests `8000 * <tier>` $\text{MB}$); must be a positive integer; passing a non-positive integer raises `ValueError: Indexed job memory level must be positive` on submission |
| `config.json`: eight stage sections `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, `analysis` | Depends on experiment class and example project | Depends on each section's keys | Lists all settings used by the run, sectioned across the eight stages; every setting used by the run comes from its corresponding stage section (see the pages under [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md) for the keys in each stage section) |

### Files and Directories Read and Written

- **`<experiment_folder>/config.json`**: Sectioned experiment configuration file serving as the sole source of settings across the eight stage sections `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`; regular commands only read `config.json` and never write back to it.
- **`<experiment_folder>/nodes/table/<node_id>/points.json`**: Parameter table JSON file computed from `config.json` on each run, one row per scan point the run asks for (with several devices, every combination of their values), recording each scan axis value and the node ID used by each stage; `raser status` does not read it and counts jobs from `config.json` and `runs/` instead.
- **`<experiment_folder>/nodes/<stage>/<node_id>/` and `<device_project>/field/nodes/<node_id>/`**: Node directories named by input fingerprint (carrying a `.part` suffix while being written, renamed to their final names upon completion, each locked individually), storing the data files written by the stage (such as HDF5 files and stage plots; see [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md) and the pages under `docs/en/core/` for exact formats) together with a `node.json`. `node.json` records verbatim the four inputs determining the node fingerprint (setting values used by this stage, used portions of component files, upstream node IDs, and the parameter-tree slice seed in `inputs.seed` for `deposit`, `current`, `readout`, and `digitizer`), and additionally records `job` (including `job.index`, `job.master_seed`, `job.seed` in plaintext, and `job.run`), the code version, and run status.
- **`<experiment_folder>/points/<generation>/<point>/<stage>/<job>`**: Scan-point view symlinks where `<point>` is named from scan-axis values (such as `voltage_100`); `deposit` through `reconstruction` have one symlink per job pointing to `../../../../nodes/<stage>/<node_id>`, while `<point>/field` points to `../../../../field/nodes/<node_id>` and `<point>/analysis` points to `../../../nodes/analysis/<node_id>`. The `points.json` of the same generation points to `../../nodes/table/<node_id>/points.json`.
- **`<experiment_folder>/points/latest`, `<experiment_folder>/points/.<seed_label>`, `<experiment_folder>/points.json`, `<experiment_folder>/analysis`**: symlinks to the generation of the last whole run, to the current generation of the seed label, to `points/latest/points.json` and to `points/latest/analysis`. A generation run without `--seed` is deleted when `points/latest` moves past it; one that never became `points/latest` (unfinished or failed) is kept. Publishing changes what is read only at the switch of `points/latest`: the fixed links `points.json` and `analysis` are made before it (the table of an older layout is first copied into the old generation, then replaced by the link), and the old generation loses `points/.<seed_label>` before it too, so no error after the switch publishes it again.
- **`<experiment_folder>/nodes/across/<node_id>/`**: the node holding cross-point statistics and trend plots, which `analysis` in a generation of views points to; absent with fewer than two points that have an `analysis` node, or with an analysis that does not put the points side by side.
- **`<experiment_folder>/runs/<point>/<seed_label>/`** and **`<device_project>/field/runs/<point>/`**: run records, `run.json` (which records `job_seeds` in plaintext for seeded runs and the generation of the run, `generation`) and `batch/`, plus `g4_geometry.png` with `-g4_vis`; deleting them loses no result, and the nodes are reused as usual.

### Format of `config.json`

`config.json` comes with the project: `raser new --from <example> <path>` copies the `config.json` of every experiment of the example along, and a run in place on an example uses the one the example carries. The keys of each section and their meaning are in the settings table of [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md#settings) and on the page of each stage.

`config.json` is a JSON object. Its top-level keys fall into three groups:

| Key | Type | Meaning |
| --- | --- | --- |
| `workflow` | string | Command word of the experiment, such as `"signal"` |
| `device` | string | Device name; absent for an application that takes no device |
| `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, `analysis` | object | One section per stage, holding all settings of that stage; a section in which the experiment has no setting (no key and no slot there, even when the experiment runs that stage, as `current` and `analysis` of `tct`) is an empty object `{}` or left out, and any other value (a non-empty object, `null`, a list, a number, a string) raises `ValueError: <path>: <experiment> has no settings for <section>; <section> in config.json must be an empty object {}` |
| `names` | object | Short names for long addresses: "section.key" or "section.slot.key" → short name, for example `{"readout.amplifier": "amp"}`; point names use the short name (`amp_SantaCruz`), and `config.json` scan keys accept either spelling |

Selected settings from the `HPK-Si-PiN` `signal` example:

```json
{
  "workflow": "signal",
  "device": "HPK-Si-PiN",
  "field": {"voltage": 200.0, "irradiation_flux": null},
  "deposit": {
    "g4setup": {"name": "device_alone", "source": "decay/Sr90"},
    "events_per_job": 200, "generated_per_job": null, "generated_limit": 10000000,
    "edep_min": null, "edep_max": null, "fano": true, "plots": 100
  },
  "current": {"plots": 100},
  "readout": {"amplifier": "SantaCruz+Gali52+Termination50", "sheet_resistance": null},
  "digitizer": {
    "device": "MXR608A", "sampling_rate_GSps": 16,
    "full_scale_V": 0.04, "offset_V": -0.01, "plots": 100
  },
  "trigger": {
    "device": null, "mode": "edge", "source": "CH1",
    "slope": "falling", "level_V": -0.002, "channels": null
  },
  "reconstruction": {
    "threshold": 10.0, "amplitude_threshold": 10.0,
    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9], "edge": null
  },
  "analysis": {},
  "names": {}
}
```

Rules for reading `config.json`:

1. **Sole source of settings**: `config.json` is the sole source of experiment settings; regular commands only read `config.json` and never write back to it. The settings of the chain have no command-line options of their own; switches that hold for one run only (`-g4_vis`, `--g4-vis-driver`) do not enter `config.json`.
2. **Two kinds of settings**: the settings of the four sections `field`, `deposit`, `current`, `readout` say what is measured and are scannable physics parameters; the settings of the four sections `digitizer`, `trigger`, `reconstruction`, `analysis` say how the measured events are analysed and are non-scannable analysis parameters. In a scannable stage section, a single value fixes that setting, and a JSON list scans over those values (expanded by Cartesian product across scanned keys), one point per combination, for example `"field": {"voltage": [100, 200]}`, with points named by the values (`voltage_100`, `voltage_200`). In a non-scannable analysis section, a list is still the single value of the parameter itself (such as `reconstruction.fractions`), not a scan. To use another analysis parameter, edit it in `config.json` and run again with the same `--seed`; the events already measured are reused and only the analysis stages are redone. Without `--seed`, every run gets a new master seed.
3. **Ending a scan and restoring a setting**: changing a list in `config.json` back to a single value ends the scan for that key. An experiment that scans nothing has one point, named `default`; with a scan there is no point `default`. After a scan ends or its values change, the new generation of views holds only the points asked for, and once `points/latest` points at it the old points are no longer seen; the nodes stay. Restoring an earlier value in `config.json` points the views of the next generation back to the existing nodes without recomputation.
4. **Keys inside a component**: a key of a section that selects a component is a slot, such as `deposit.g4setup` and `digitizer.device`; the device is `field.device`. A slot that is missing or `null` is an error before any job starts, for example `ValueError: config.json has no deposit.g4setup: it names the g4setup of the experiment`; the exception is a slot whose stage page says it may be `null`: then no component file is read, as `trigger.device` set to `null` means the oscilloscope's own trigger, whose condition the other keys in the `trigger` section give (see [Trigger Stage (`stages/trigger`)](../stages/trigger.md)). When both `digitizer.full_scale_V` and `digitizer.offset_V` are `null`, the digitizer determines the range from the samples (see [Digitizer Stage](../stages/digitizer.md)). The radioactive source is named in the `source` block of the setup file (`"source": {"name": "decay/Sr90", ...}`), and is used when `config.json` gives none; writing `"g4setup": {"name": "device_alone", "source": "decay/Am241"}` in `config.json` takes another source while keeping the setup's `at` and `towards`. A key inside the component file is overridden inside the slot object beside `name`: `"g4setup": {"name": "device_alone", "source": {"par_radius": 1000}}` keeps the setup's default source and overrides only its `par_radius` (the radius of the source disk, $\mu\text{m}$); when both the name of the source and a key inside it are given, it is written `"source": {"name": "decay/Am241", "par_radius": 1000}`; when scanned it is written as a list (such as `"par_radius": [500, 1000]`), and the point name takes the last two parts of the address (`source.par_radius_1000`). Replacing the slot with another component string (such as `"g4setup": "time_resolution"`) or scanning component strings (`["device_alone", "time_resolution"]`) switches the whole slot to the component file(s) without overrides; to override keys on the new component, write the object form `{"name": "time_resolution", ...}` in `config.json`. An unknown key in a section raises an error listing the allowed keys of that section. A key of a component that is itself a list cannot be overridden this way: a list given to it in `config.json` is an error before any job starts, `ValueError: <address> holds a list in its component file: …`; to change it, copy the component file into the project and edit it there.
5. **Each stage reads its own section**: a running stage receives the settings of its own section, so `deposit.plots` and `current.plots` are two settings.
6. **Missing and unknown keys**: a key not written in its section is `null`; when a stage needs its value and it is `null`, an error names the missing "section.key", for example `ValueError: config.json has no deposit.generated_limit`, before any job starts; a missing key that is not used raises no error. A key in a section that the stage does not know is an error, for example `config.json: no current.plot; the settings of current are plots`; so is an unknown top-level key other than those in the table above. An optional key that a stage page names (such as `field.bandgap_narrowing` of a standalone `field` experiment) is the exception: left out, it is not there, which means something other than `null`. A setting handed only to a run made for another experiment (such as `field.own`) is not a config key: written in `config.json`, it is an unknown key too. A `config.json` the program writes holds all eight sections in the order of the table above, with every key, and `{}` for a section without settings; an optional key is written when it is there (an explicit `null` too) and is not added when it is left out.
7. **`null` is a value**: keys whose table entry says "`null` takes …" (such as `field.voltage`, which takes the bias in the device file) take that value when written `null`.
