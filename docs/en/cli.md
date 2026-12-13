# Command-Line Interface (`raser`)

`raser` is the unified command-line entry point; `cli` is solely responsible for dispatching commands and arguments to the corresponding stage, benchmark, application, or lifecycle module. Stage names and their short commands, along with `status`, `new`, `model`, and `device`, are reserved words and are not used as experiment folder names. An experiment command that gives a name (`raser signal HPK-Si-PiN`, `raser bmos`) settles its project before the subcommand runs, looking in `work/<name>/`, `examples/<name>/` and `./<name>/` in that order; see [experiments, scan points, and seeds](lifecycle/experiments.md). `raser field <device>` settles its project in the field stage itself: `RASER_PROJECT_PATH` comes first, then the field folder of that device the command runs in; a device whose example has no field goes to `work/<device>/`; see [field](stages/field.md). Relative paths in `RASER_PROJECT_PATH`, `RASER_WORK_PATH`, `RASER_COMPONENT_PATH`, `RASER_SUBMIT_QUEUE`, and explicit path arguments resolve against the folder the command is given in (see [Common Infrastructure (`supports`)](supports/README.md)).

## Commands

| Command | What it does | Page |
| --- | --- | --- |
| `raser signal <device>` | Runs the signal benchmark on this device: completes the whole chain and gives charge collection efficiency | [bench/signal.md](bench/signal.md) |
| `raser timeres <device>` | Runs the Time Resolution benchmark on this device | [bench/timeres.md](bench/timeres.md) |
| `raser tct <device>` | Runs the Transient Current Technique benchmark on this device | [bench/tct.md](bench/tct.md) |
| `raser telescope <device>` | Replaces both middle devices under test in the beam telescope with this device and runs the spatial resolution benchmark | [bench/telescope.md](bench/telescope.md) |
| `raser bmos` | Runs the Beam Monitor Online System | [apps/bmos.md](apps/bmos.md) |
| `raser cflm` | Runs the CEPC Fast Luminosity Monitor | [apps/cflm.md](apps/cflm.md) |
| `raser hbf` | Simulates signals from hydrogen–boron fusion (p–¹¹B) alpha particles in the configured device | [apps/hbf.md](apps/hbf.md) |
| `raser pimg` | Runs Proton Imaging | [apps/pimg.md](apps/pimg.md) |
| `raser hemt` | Solves the DC transfer characteristic of a two-dimensional AlGaN/GaN transistor; the app has the field as its only stage | [apps/hemt.md](apps/hemt.md) |
| `raser field [path]` (short command `fld`) | Uses the current directory if no path is given, or the given relative or absolute path; computes electric field, weighting field, and IV/CV in the device | [stages/field.md](stages/field.md) |
| `raser deposit [path]` (short command `dep`) | Runs the experiment in the current directory or at the given path up to `deposit` (computing particle energy deposition with Geant4), filling in missing upstream stages automatically | [stages/deposit.md](stages/deposit.md) |
| `raser current [path]` (short command `cur`) | Runs the experiment in the current directory or at the given path up to `current` (drifting carriers in the fields and computing induced currents on the electrodes), filling in missing upstream stages automatically | [stages/current.md](stages/current.md) |
| `raser readout [path]` (short command `rdo`) | Runs the experiment in the current directory or at the given path up to `readout` (feeding current into the device equivalent circuit and front-end amplifier to obtain waveforms), filling in missing upstream stages automatically | [stages/readout.md](stages/readout.md) |
| `raser readout --draw {schematic,impulse_response,network} [path]` | Draws the front-end amplifier chain schematic or impulse response, or the device's resistive-layer network | [stages/readout.md](stages/readout.md) |
| `raser digitizer [path]` (short command `digi`) | Runs the experiment in the current directory or at the given path up to `digitizer` (converting waveforms into digital waveforms according to oscilloscope or digitizer board sampling and quantization), filling in missing upstream stages automatically | [stages/digitizer.md](stages/digitizer.md) |
| `raser trigger [path]` (short command `trig`) | Runs the experiment in the current directory or at the given path up to `trigger` (deciding which events are recorded according to real trigger hardware conditions), filling in missing upstream stages automatically | [stages/trigger.md](stages/trigger.md) |
| `raser reconstruction [path]` (short command `reco`) | Runs the experiment in the current directory or at the given path up to `reconstruction` (extracting hit time and amplitude from waveforms, and performing track fitting in beam tests), filling in missing upstream stages automatically | [stages/reconstruction.md](stages/reconstruction.md) |
| `raser analysis [path]` (short command `ana`) | Runs the experiment in the current directory or at the given path up to `analysis` (summarizing efficiency and time resolution and writing trend plots under `<experiment>/analysis/`), filling in missing upstream stages automatically | [stages/analysis.md](stages/analysis.md) |
| `raser status [path]` | Prints the project's parameter table: status and node ID of each experiment, scan point, and stage | [lifecycle/slices.md](lifecycle/slices.md) |
| `raser new --from <example> <path>` | Copies the `config.json` and `device.json` files of `examples/<example>`, at their places, into a new project, without what runs wrote there; independent of the example thereafter | [lifecycle/experiments.md](lifecycle/experiments.md) |
| `raser model --draw <material>` | Plots the material's (`Si`, `SiC` or `Diamond`) drift velocity versus electric field and temperature and its impact ionization coefficients versus electric field, into `work/model/<material>/plots/` | [core/model.md](core/model.md) |
| `raser device --draw <device>` | Plots device geometry, electrodes, and doping, into `work/<device>/plots/` | [core/device.md](core/device.md) |
| `raser field --draw <device>` | Plots the device mesh and the net doping on its nodes into `work/<device>/plots/` (`mesh.png`, `mesh_doping.png`) and solves nothing; of the stage commands only `field` and `readout` accept `--draw` | [stages/field.md](stages/field.md) |

## Global Options

- `-b`: Submits jobs to the cluster queue; incompatible with drawing commands (`model --draw`, `device --draw`, `field --draw`, `readout --draw`), exiting with an error when combined.
- `-t`: Combined with `-b`, checks and previews submission details without actually submitting jobs; `-t` is written before the subcommand only (`raser -b -t signal HPK-Si-PiN`; `-b` may be before or after the subcommand), and after the subcommand it fails with `unrecognized arguments`; given without `-b` it fails with `-t/--test requires -b/--batch`, and it exits with an error when combined with the drawing commands above.
- `-mem <tier>`: Written after the subcommand only; Combined with `-b`, requests `8000 × <tier>` MB of memory per job (default `1`); when `-bb`, `-bbb`, etc. are stacked, the tier is the larger of the count of `b` and `-mem`.
- `--help`: Prints help for the top-level command or a subcommand and exits.
- `--version`: Prints the current `raser` version number and exits.

## Shared Run Arguments

- `-s`: Sets the number of parallel jobs per scan point; accepted by the stage commands `deposit` to `analysis`, `signal`, `timeres`, `tct`, `telescope`, `bmos`, `cflm`, `hbf` and `pimg`, not by `field`, `hemt`, `status`, `new`, `model` or `device`.
- `--seed`: Accepted by the same commands as `-s`; Sets an integer random seed to make simulation results reproducible; when omitted, the run directory is named after the launch timestamp and the master seed is chosen via `secrets.randbits(31)`.
- `--dry-run`: Prints only the scan points, stages, and job statuses to be run without starting computation; not accepted by `status`, `new`, `model` or `device`, and exits with an error when combined with `field --draw` or `readout --draw`.
- `-g4_vis`, `--g4-vis-driver <driver>`: Opens a window to view the Geant4 geometry and tracks; accepted by the stage commands `deposit` to `analysis`, `signal`, `timeres`, `telescope`, `bmos`, `hbf` and `pimg`, not by `tct`, `cflm`, `field` or `hemt`.

Details of configuration file sectioning rules, scan-point expansion, and cluster job scheduling are in [lifecycle/experiments.md](lifecycle/experiments.md) and [lifecycle/jobs.md](lifecycle/jobs.md).
