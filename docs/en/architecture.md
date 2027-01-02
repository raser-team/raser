# Architecture Overview

This page describes RASER's source layout, experiment class mechanism, projects and configuration, how results are stored, the eight-stage simulation chain, components and physical models, and where assets live. Details of file formats, fields, units, and options are in [stages/README.md](stages/README.md), [lifecycle/experiments.md](lifecycle/experiments.md), [core/model.md](core/model.md), [components/device.md](components/device.md), and their respective pages.

## Layout

```text
src/
├── raser/        # core library: core, stages, lifecycle, components, templates, cli, supports, and the experiment base class to inherit from
├── raser_bench/  # benchmark classes: signal, timeres, tct, telescope
└── raser_app/    # application classes: bmos, cflm, hbf, pimg
```

`raser/templates/` holds the built-in templates: configured projects, installed with the package (see [Experiments, Scan Points, and Seeds](lifecycle/experiments.md)). The projects of a user are in the folder the commands are run in, for example an empty folder `work/` kept for results.

```mermaid
flowchart TD
    BENCH["raser_bench<br/>signal, timeres, tct, telescope"] --> RASER
    APP["raser_app<br/>bmos, cflm, hbf, pimg"] --> RASER

    subgraph RASER["raser (core library and experiment base class)"]
        direction TB
        CLI["cli"] --> STAGES["stages"]
        CLI --> LIFECYCLE["lifecycle"]
        STAGES --> LIFECYCLE
        STAGES --> CORE["core<br/>analysis → reconstruction → digitizer → readout → current → deposit → field → device → model"]
        STAGES --> COMPONENTS["components"]
        LIFECYCLE --> CORE
        LIFECYCLE --> COMPONENTS
        CORE --> SUPPORTS["supports"]
        COMPONENTS --> SUPPORTS
        LIFECYCLE --> SUPPORTS
        STAGES --> SUPPORTS
        CLI --> SUPPORTS
    end
```

- **Single distribution**: `pip install raser` installs all three packages `raser`, `raser_bench`, and `raser_app` together. The main package installs the pure-Python core, DEVSIM, and Gmsh (except on Linux `aarch64`); Geant4 transport is enabled by the optional `raser[geant4]` extra (`g4ppyy`), and `ngspice` is an external executable; both are optional advanced extensions.
- **One-way dependency**: `raser_bench` and `raser_app` import `raser`; `raser` contains only the library and mechanisms, while concrete benchmarks and applications live in the two parallel packages. Layering is checked by the `import-linter` contracts in `pyproject.toml`.
- **Full names of benchmarks and applications**: Among benchmark classes, `timeres` is Time Resolution and `tct` is Transient Current Technique; among application classes, `bmos` is Beam Monitor Online System, `cflm` is CEPC Fast Luminosity Monitor, `hbf` is Hydrogen–Boron Fusion (p–¹¹B), and `pimg` is Proton Imaging.

## Experiments Are Python Classes

- **Inheriting the experiment base class**: Each benchmark or application is a Python class inheriting from the `raser` experiment base class. The class declares which stages it consists of, which devices it has, and what role each device plays (for example, device under test or reference device). The class does not store setting values: values come solely from the experiment folder's `config.json`, and the `config.json` inside a built-in template is the starting point for each experiment; no default values are kept in code, and if `config.json` is missing a required key, an error is raised identifying which `"section.key"` is missing.
- **Device under test as the subject**: The device given on the command line replaces the device under test. For example, `telescope` uses `TAICHU3` as reference layers by default with two devices under test in the middle, and the device given on the command line replaces both of them.
- **Benchmark class outputs**: Placed under the device's project, i.e., `./<device>/<bench>/`, keeping all benchmark results for the same device together.
- **Application class outputs**: Placed under `./<app>/`; the device can be a scan axis (multiple device axes are supported) to compare the results obtained with different devices installed. An application of reference slots only writes no top-level `device` in `config.json`; each slot reads its own device file.
- **Custom experiment registration**: A user's own benchmark or application is written as such a class and registered by name just like the official `raser_bench` and `raser_app` packages: placed in the user's own package and registered via entry points in the package's `pyproject.toml`, one experiment per line, where the name is the command word:

  ```toml
  [project.entry-points."raser.experiments"]
  my-scan = "mypackage.experiments:MyScan"
  ```

  Once the package is installed, `raser my-scan` is ready to use. If a name collides with a stage name, a short command, `status`, `new`, `model`, `device`, or another registered experiment, an error is raised.

## project

- **project**: A device folder or an application folder. A command given a bare name uses `./<name>/` in the current folder.
- **Built-in templates**: Each built-in template is a configured project, such as `HPK-Si-PiN` (containing `signal/`, `timeres/`, etc., each with a complete `config.json`) and `bmos`. The templates are installed with the package; a command given a bare name whose project is not in the current folder yet first copies the template of that name to `./<name>/` and then runs, and uses that copy from then on.
- **Sectioned configuration file**: `config.json` in each experiment folder is the sole source of all settings used for the run, sectioned by stage (one section each for `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`); regular commands only read `config.json` and never write back to it. In a scannable stage section (`field`, `deposit`, `current`, `readout`), a single value fixes that setting while a list scans over those values (expanded by Cartesian product across scanned keys, and changing the list back to a single value ends the scan); in an analysis/non-scannable section (`digitizer`, `trigger`, `reconstruction`, `analysis`), a list (such as `reconstruction.fractions`) remains a single setting value, not a scan. Every setting used by a run comes from the configuration file, with all eight sections written in full; examples on documentation pages show only the sections relevant to that page.
- **Creating a new project**: `raser new --from <template> <path>` copies the entire built-in template to a project of another name, `<path>`, with a complete configuration, independent of the template thereafter. For example, `raser new --from HPK-Si-PiN my-PiN`.
- **Referencing devices and components**: A device of your own is written as `<project>/components/device/<name>.json` (format in [Device Definition](components/device.md)), and other components also go under `<project>/components/`; when only a name is given, it is looked up there first and then in the built-in component library, the one in the project taking precedence when both have it.
- **Component slots**: Keys within a section that select a component are slots, such as `deposit.g4setup`, `deposit.laser`, `readout.amplifier`, and `digitizer.device`. A slot is written either as a component name string or as an object with `name`, where the remaining keys in the object override identically named keys from the component file: `"laser": {"name": "PIL037_top_SiC", "fz_rel": 0.5}`. A key inside a component is addressed as `"section.slot.key"`, for example `"fz_rel": [0.1, 0.5]` inside `deposit.laser` to scan focal depths, or `"bits": 12` inside `digitizer.device`; since `readout.amplifier` is a cascade of amplifier stages, its address adds a stage-name level, for example `readout.amplifier.SantaCruz.R1`.
- **Swapping a component swaps the whole set**: Replacing a slot's value in `config.json` with another component name string (or a list of component name strings to scan components, such as `["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]`) switches the entire slot to that component file and drops any previously overridden keys (such as `fx_rel`, `fy_rel`, and `fz_rel` of a laser). To give a replacement component overridden values, write the object form `{"name": "<component_name>", ...}` for it in `config.json` (or place a separate component file in the project).

Details of configuration merging, scan-point expansion, and job scheduling are in [lifecycle/experiments.md](lifecycle/experiments.md) and [lifecycle/jobs.md](lifecycle/jobs.md).

## Results

The results of an experiment are stored in two layers: content-addressed nodes underneath, and human-readable views organized by scan point on top. Parameters and results are matched by fingerprint rather than by folder name. Result files are all in nodes. Outside the nodes are the settings file `config.json`, stage and scan links (the parameter table `points.json` is a link too, the table itself a node), and the run records `runs/`: each time a command runs, its run record keeps the command, seed, options, number of jobs and each job's log; deleting it loses no result, and the next run reuses the nodes as before. A regular Geant4 job stores its geometry and track image in a `deposit` node, and a static layout preview stores it in a `deposit_vis` node; both images live at `plots/g4_geometry.png` within their respective nodes. Results are stored in the folder of the project itself, just like an SWB project.

```text
./HPK-Si-PiN/                      # device project
├── field/                            # the fields of this device, shared across experiments
│   ├── points.json                   # parameter table: point name -> bias, irradiation flux, field mode, and node ID
│   ├── points/                       # views, all symlinks
│   │   └── voltage_200 -> ../nodes/<node_id>
│   ├── nodes/<node_id>/              # nodes
│   └── runs/<point>/                 # run records; fields have no seeds
└── signal/                           # an experiment
    ├── config.json                   # settings, sectioned by stage
    ├── points.json -> .views/current/points.json
    ├── analysis -> .views/current/analysis
    ├── nodes/                        # nodes, separated by stage; all result files are here
    │   ├── deposit/<node_id>/        #   files written by this stage, plus a node.json
    │   ├── deposit_vis/<node_id>/    #   static layout preview plots/g4_geometry.png, plus a node.json
    │   ├── current/<node_id>/
    │   ├── …
    │   ├── across/<node_id>/         #   cross-point statistics and trend plots
    │   └── table/<node_id>/          #   the parameter table points.json of one run
    ├── points -> .views/current/points
    │   ├── voltage_100/
    │   │   ├── field/
    │   │   ├── deposit/plots/
    │   │   ├── trigger/plots/
    │   │   └── analysis/plots/
    │   └── voltage_200/
    ├── .views/
    │   ├── current -> .seed_1.20261210_120000_3fa2c1
    │   ├── .seed_1 -> .seed_1.20261210_120000_3fa2c1
    │   └── .seed_1.20261210_120000_3fa2c1/
    │       ├── points.json -> ../../nodes/table/<node_id>/points.json
    │       ├── analysis -> ../../nodes/across/<node_id>
    │       └── points/
    └── runs/                         # run records, one folder per point per seed label
        ├── latest.lock               #   the lock of the views
        └── voltage_100/seed_1/
            ├── run.json              #   command, seed, options, number of jobs, the generation of this run
            └── batch/                #   each job's log, job lock, done mark and cluster submission record
```

### Nodes

One result computed by a stage for a given set of inputs is a node. `deposit` through `reconstruction` are computed per job, so however many jobs a scan point runs, each stage has that many nodes; `field` and `analysis` have one node per scan point; the cross-point statistics are an `across` node, whose inputs are the point names, scan values and `analysis` node IDs of the points that have an `analysis` node, in the order of the points in the parameter table. A node's inputs consist of four items:

- the setting values used by this stage;
- the part of the component files used by this stage;
- the node IDs of its upstream nodes; the upstream nodes of `analysis` are the per-job nodes of that scan point, so its fingerprint records which jobs it aggregated;
- the stage slice seed (for measurement stages such as `deposit` and `current`, as well as `readout`'s NGspice noise and `digitizer`'s clock phase and aperture jitter). A seeded run forms a deterministic parameter tree: each stage slice depends only on the scanned parameters read up to that slice, so upstream slices that do not read a downstream scan share one node automatically, while branched slices derive independent child seeds via `numpy.random.SeedSequence` (mapped to positive 31-bit integers in $[1, 2^{31}-1]$, independent of display short names in `names`); the actual integer seeds used are recorded in plaintext in `run.json` (`job_seeds`) and each node's `node.json` (`inputs.seed` and `job.seed`). See [lifecycle/experiments.md](lifecycle/experiments.md#seeds) for the rules.

A fingerprint is computed from these inputs, and that fingerprint is the node ID. `node.json` inside the node folder records the inputs verbatim; the code version and run status are also recorded there, but do not enter the fingerprint. A device's field is likewise a node, stored under `./<device>/field/nodes/` and referenced by all experiments on that device; `./<device>/field/points/` is the human-readable view, its points named by bias, irradiation flux and field mode, as [stages/field.md](stages/field.md) describes.

### Parameter Table

On each run, the program computes the parameter table `points.json` of the run from `config.json`: one row per scan point asked for (every cross combination in a multi-device experiment), listing the value of each scan axis and the node ID used for each stage. The table itself is stored as the node `nodes/table/<node_id>/points.json`, its node ID set by its content; `points.json` in the generation of views of the run links to it, and `<experiment>/points.json` links through `.views/current` to the one of the last whole run. `raser status` does not read this table: it counts the jobs of each slice from `config.json` and the run records in `runs/`, as [lifecycle/slices.md](lifecycle/slices.md) describes.

### Views

Without a scan, open `<experiment>/<stage>/` directly, for example `trigger/plots/trigger_amplitude.png` or `analysis/result.json`. A scan puts each stage under `points/<point>/<stage>/`, for example `points/voltage_100/current/`. Only multiple jobs add `0/`, `1/` and so on under job-specific stages. Shared fields and point analyses have no job index. Slot names remain part of the stage name, as in `reconstruction.front1`.

Without a scan, `analysis/` links to the point analysis. In a scan, each point has its own `points/<point>/analysis/`. Only experiments that aggregate several scan points publish a cross-point `analysis/` at the root, with the summary in `points.json` and trend figures in `plots/`.

Each run builds a generation under `.views/`. Under `runs/latest.lock`, the program checks the active seed label, every point's jobs and the required analyses, then atomically replaces `.views/current`. The parameter table, stage links and scan directory follow this one pointer. Partial, failed and unfinished runs leave the published results unchanged. Publication fails if the file system cannot lock.

`.views/.<seed_label>` points to the active generation of that label. Starting the same label again prevents late jobs from changing the views. The previous generation loses its right to publish before the switch. After the switch, superseded generations without an explicit `--seed` are removed. Seeded generations, unpublished generations and all nodes remain.

Point names include the values of all scan axes, for example `voltage_100`. As jobs finish, the table supplies links for other points sharing their nodes. Reanalysis of a published generation switches the point analyses, summary and table together.

The next complete run migrates an older layout. The program preserves the old table and analysis until the switch. A regular file or directory occupying a stage link causes an error and keeps its contents.

`runs/` holds only run records and job logs; the `g4_geometry.png` images of regular Geant4 jobs and static layout previews are stored under `nodes/deposit/<node_id>/plots/` and `nodes/deposit_vis/<node_id>/plots/`, respectively.

Standalone drawing commands publish relative symlinks and print public paths after drawing or reusing a node. Readout drawings use a link per figure inside `plots/`. Other standalone drawing nodes use a `plots/` directory link. Figures and `node.json` stay in the fingerprinted node.

### Reuse

Nodes with the same fingerprint are reused regardless of which scan point or run computed them. When a scan only affects downstream settings, upstream nodes are shared across scan points. Nodes are append-only: running again with a setting changed back, the new generation of views points back to the original node without recomputation.

### Locking

Each node is locked individually. A node being written carries a `.part` suffix and is renamed to its final name only after writing completes, so an interruption never leaves a partial result behind.

### Staleness

When the code version differs from the one recorded in a node, only a notice is printed and the result is still reused as usual.

### Example

Scan two parameters simultaneously in `config.json` on `signal`: `"voltage": [100, 200]` in `field`, and two values of a resistor in `readout`.

| Stage | Number of nodes | Reason |
| --- | --- | --- |
| deposit | 1 | `deposit` reads neither `field.voltage` nor the `readout` resistor, so all four scan points automatically share one `deposit` node (computed once) |
| current | 2 | `current` reads the `field` stage (`field.voltage`), so it branches by bias voltage (`100` and `200`, each deriving an independent child seed), while both resistor values share these two `current` nodes |
| readout and downstream | 4 | Two bias values times two resistor values |

Then change the number of events per job from 20 to 40: all fingerprints change, everything is computed into new nodes, and the old nodes remain. Changing it back to 20 points the views back to the old nodes, and nothing needs to be recomputed.

Changing the number of jobs per point from `-s 3` to `-s 5` (with the same `--seed`): the seeds of jobs 0, 1, and 2 remain unchanged, so their nodes are reused as usual and only jobs 3 and 4 are newly computed; because the jobs aggregated by `analysis` have changed, each point's `analysis` is computed into a new node, the cross-point statistics are computed into a new `across` node, and `<experiment>/analysis` is pointed at it; the old nodes stay.

## Chain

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

The eight stages are `field`, `deposit`, `current`, `readout`, `digitizer`, `trigger`, `reconstruction`, and `analysis`, with equal standing. Each stage is a complete workflow in itself that can be run standalone or assembled backward from a target stage; commands and options are managed by each stage itself and dispatched by `cli`:

1. `field`: computes the electric field, weighting field, and IV/CV in the device.
2. `deposit`: computes particle energy deposition with Geant4.
3. `current`: drifts carriers in the fields and computes induced currents on the electrodes.
4. `readout`: feeds the current into the device equivalent circuit and front-end amplifier to obtain waveforms.
5. `digitizer`: converts waveforms into digital waveforms according to the sampling and quantization of an oscilloscope or digitizer board.
6. `trigger`: decides which events are recorded according to the conditions of real trigger hardware.
7. `reconstruction`: extracts hit time and amplitude from waveforms, and performs track fitting in beam tests.
8. `analysis`: summarizes efficiency and time resolution.

- **Ownership of results and plots**: `analysis` is responsible for the results of the whole experiment; each scan point has its own results, and plots summarizing points and trends are written into the cross-point `across` node and viewed through `<experiment>/analysis`. Each stage's own plots are placed in that stage's own output.
- **Shared field**: A device's field is an asset of that device, stored in `./<device>/field/` and shared by all experiments on it.
- A silicon device can specify electron and hole SRH lifetimes independently. Users can scan one lifetime or combine two lists. The field solver keeps a separate field and I–V curve for each pair and records the values it used. Users can select fitted values from the device documentation. Ordinary simulations do not read measured curves. Decay during drift remains a separate transport setting.
- **Staleness notices and node fingerprints**: Staleness checking only notifies: when the code version differs from the one recorded in a node, a notice is printed and the existing result is reused as usual. The identity of each stage node is determined by the fingerprint of the inputs it reads (`node.json`), and the node IDs used by each scan point are recorded in `points.json`.

Data files read and written by each stage and slice dependency rules are in [stages/README.md](stages/README.md) and [lifecycle/slices.md](lifecycle/slices.md).

### Cables and Coincidence Timing

- **Before digitization**, each readout position lists the components between the detector output and the load in connection order. Each cable is a two-port element and may precede the preamplifier, link two stages or follow the last stage. A path can include several cables. A single output needs only the cable type and length. Multiple outputs use channel names local to that position. Existing cable settings still describe one cable immediately before the load (retaining the terminal-filter approximation without cable thermal noise). `readout` uses the same circuit for the signal and the contribution of each noise source to the output, then passes waveforms and noise spectra to `digitizer`.
- **When coincidence depends on pulse arrival times after digitization**, `trigger` adds each trigger cable's propagation delay to the local trigger time, then compares the pulse arrival times at the external coincidence unit. The waveform already includes the analog cable delay. A trigger cable may change which events are recorded. For the same event, sample values and reconstructed times stay unchanged.
- **Timestamp matching** uses event timestamps recorded before transmission when the channel clocks are synchronized and the data arrive before the matching deadline. Data cable transit time does not enter the event time difference.

## Components

- **Component directory**: Components live in `raser/components/`, installed with the package, containing definitions only. They are organized into folders by kind: `device/` holds devices, `source/` holds radioactive sources and beams, `g4setup/` holds Geant4 setups, `g4macro/` holds Geant4 visualization macros, `laser/` holds lasers and absorption tables, `afe/` holds front-end amplifiers, termination circuits, and cables, `digitizer/` holds sampling and quantization settings, and `trigger/` holds coincidence conditions of standalone trigger devices (the oscilloscope's own trigger condition is written in the `trigger` section of `config.json`).
- **Provenance and validation**: Every component states its provenance; components corresponding to real devices are compared against measurements; users can add their own designs to the component library.
- **Separation of geometry and mesh**: Device geometry (layer thicknesses and materials, which face carries the electrodes) is an intrinsic property of the device written in the device file, and Geant4 uses the same geometry. The mesh belongs to `field`: one device can have several meshes, and which one to use is specified by `field` options.
- **Physical models and algorithm switches**: Physical model code lives in `raser.core.model`, with each model registered by name; user models are registered the same way. Device files select models by name. Every physical algorithm has an on/off switch.
- **Experimental setup paradigm**: Each experiment's setup is built following the standard paradigm used in academia for that experiment.

Component definitions and physical model formulas are in [components/device.md](components/device.md), the other `components/` pages, and [core/model.md](core/model.md).

## Assets

Some results do not belong to a single experiment, but are referenced repeatedly by many experiments; these results are called assets. An asset stays with what it depends on: assets depending only on a device live in that device's project; assets depending only on a circuit or setup each get their own folder and are referenced by experiments just like a device.

| Asset | Computed by | Depends on | Stored at | Used by |
| --- | --- | --- | --- | --- |
| Device parameter circuit diagram: junction capacitance, coupling capacitance, and undepleted layer, labeled with values | field | Device and bias voltage | `./<device>/field/` | readout, connected into the device circuit |
| Front-end circuit schematic and impulse response | readout | Circuit and its parameters | `./afe/<chain>/plots/` | readout of each experiment |
| Response of the network of a device with a resistive layer: the waveforms of the read-out electrodes for an impulse on a point of the device | readout | Device, sheet resistance and amplifier chain | `./<device>/network/plots/` | Checking the charge sharing of the resistive layer |
| Emission distribution of the radioactive source | deposit | Source component, world material, emission version, block size, and block seed | `<emission_cache_root>/<source_name>/emission/<node_id>/emission.h5` (default root `./`) | Collimated nuclide sources generate shared exit blocks on demand; each experiment replays one decay at a time at the exit plane, keeping all particles from that decay and their relative times together |
