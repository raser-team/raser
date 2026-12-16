# Getting Started

## 1. Installation

Install the pure-Python main package directly (Python 3.11):

```bash
pip install raser
```

The main package brings the three packages `raser`, `raser_bench`, and `raser_app` together with the dependencies for device definitions, field solving (DEVSIM), meshing (Gmsh, except on Linux `aarch64`), carrier transport, and plotting. Geant4 particle transport is an optional advanced extension: install the `g4ppyy` bindings with `pip install "raser[geant4]"` and provide a Geant4 installation (`env/install_conda.sh` or set `RASER_GEANT4_INSTALL`). `ngspice` is an external executable required for `readout` waveform and noise calculations and `readout --draw impulse|impulse_response|network` only when the circuit falls outside the [linear solver limits](core/readout.md). Install it separately with `env/install-ngspice.sh` or conda. Without these optional extensions, commands that need them report the missing dependency and how to install it.

To build the full environment from source, including Geant4, ROOT, and ngspice, in a clean shell (such as a cluster login node) where `conda` is not on `PATH`, running the script directly exits with `Put conda on PATH or source its conda.sh before running this script.`; add `conda` to `PATH` or `source <conda>/etc/profile.d/conda.sh` first (for example, on the IHEP cluster run `source /cvmfs/common.ihep.ac.cn/software/anaconda/miniconda3-202505/etc/profile.d/conda.sh`), then run the installer:

```bash
env/install_conda.sh
```

## 2. Activation

Activate the environment in a local terminal, or use the CVMFS activation script on a cluster, then check the version:

```bash
source env/setup.sh
# On a cluster:
source env/setup_cvmfs.sh

raser --version
```

On a cluster, running the local script `source env/setup.sh` still lets `raser --version` print the version, but outputs `Warning from raser setup: put geant4-config on PATH, or set RASER_GEANT4_INSTALL, GEANT4_INSTALL, or GEANT4_DIR` (Geant4 is unavailable in that state); switching to `source env/setup_cvmfs.sh` (or setting `RASER_GEANT4_INSTALL` explicitly) eliminates this warning.

## 3. First Run

Commands make their project in the current folder, so first enter an empty folder kept for results (for example `work/`) and run the commands below there:

```bash
mkdir -p work && cd work
raser signal HPK-Si-PiN
```

This simulates electrons emitted from an Sr90 radioactive source passing through `HPK-Si-PiN`: the electrons deposit charge in the device, the charge drifts to induce current, and the signal is amplified, sampled, triggered, and recorded, finally yielding the charge collection efficiency and the time resolution relative to the true time. When the current folder holds no `HPK-Si-PiN/` yet, the command first copies the built-in template `HPK-Si-PiN` to `./HPK-Si-PiN/`, prints one line `<current folder>/HPK-Si-PiN: a new project, from the built-in template HPK-Si-PiN: field/config.json, signal/config.json, timeres/config.json, timeres-coincidence/config.json, timeres-ref/config.json`, and then runs. All settings are written in `./HPK-Si-PiN/signal/config.json`, and the results are stored under `./HPK-Si-PiN/`; the same command run again uses this copy, and settings you changed are never overwritten by the template.

## 4. Results of Each Step in the Chain

### 4.1 field

The first time this device is used, its electric field, IV, and CV are computed and stored in `./HPK-Si-PiN/field/`; other experiments on this device share the same field.

![HPK-Si-PiN IV curve](../images/field/iv-HPK-Si-PiN.png)

Dark current under reverse bias.

![HPK-Si-PiN CV curve](../images/field/cv-HPK-Si-PiN.png)

The left panel shows the capacitance $C$ and the right panel $1/C^2$ against reverse bias: capacitance decreases with bias voltage and flattens out once the device is fully depleted.

![HPK-Si-PiN 200 V 1D electric field profile](../images/field/efield-HPK-Si-PiN-200V.png)

Electric field along the depth of the device at `200 V`: nonzero only in the `1–50 μm` sensitive region, trapezoidal, with a peak of about `42.5 kV/cm` at `1 μm`.

### 4.2 deposit and current

`deposit` uses Geant4 to compute how much energy the electrons leave in the device and where; `current` drifts those charges in the electric field and computes the induced current on the electrodes.

![HPK-Si-PiN single-event carrier drift path](../images/current/drift-path-HPK-Si-PiN.png)

Drift trajectories of electrons and holes in a single event: the upper panel is the 3D view in `x/y/z [μm]`, the lower panel the projection on the `x–z` plane.

![HPK-Si-PiN single-event induced current](../images/current/event-HPK-Si-PiN.png)

Induced current on the readout electrode for the same event: electron component, hole component, and total current.

### 4.3 readout

`readout` feeds the induced current into the device equivalent circuit and then through the front-end amplifier to compute the voltage waveform at the amplifier output. The amplifier used in this example is the SantaCruz board plus Gali52, terminated in 50 Ω:

![SantaCruz amplifier schematic](../images/readout/schematic-SantaCruz.png)

Amplifier noise is also computed in this step and superimposed on the output waveform. The single-stage SantaCruz schematic above is not produced by `raser signal`: make a separate copy with `raser new --from HPK-Si-PiN ./santacruz-schematic`, set `readout.amplifier` to `"SantaCruz"` there, and run `raser readout --draw schematic ./santacruz-schematic/signal`, which writes `./afe/SantaCruz/nodes/<node_id>/plots/schematic.png` (keep the three-stage chain in Section 5's `./my-PiN`, because readout simulation requires a terminal load at the end of the chain). Run on the project of Section 3, `raser readout --draw schematic ./HPK-Si-PiN/signal` draws the whole chain `SantaCruz+Gali52+Termination50` as three subcircuits side by side and writes `./afe/SantaCruz+Gali52+Termination50/nodes/<node_id>/plots/schematic.png`; in addition, normal `raser signal` `readout` nodes now also carry 1:1 full-chain schematics and impulse responses under `plots/`.

### 4.4 digitizer

Like an oscilloscope or digitizer board, `digitizer` samples points at a fixed sampling rate and quantizes the voltage at each point into a finite number of levels to produce a digital waveform. Set the sampling rate and range in the `digitizer` section of the configuration. Set the bit depth and other instrument parameters in the component file selected by `digitizer.device`.

### 4.5 trigger

Like real trigger hardware, `trigger` decides which events are recorded. This example triggers on an amplitude threshold: events whose waveform crosses the threshold are recorded, and those that do not are discarded.

### 4.6 reconstruction

For each recorded event, `reconstruction` extracts these quantities from the waveform: baseline, amplitude, time of arrival (ToA), constant-fraction discrimination time (CFD), pulse area, and time over threshold.

### 4.7 analysis

`analysis` summarizes all events. The example runs `1` event per job by default, so the single-point run above only walks through the chain: the efficiency distribution needs at least `2` events and a timing fit at least `20` valid values, and a figure is skipped when its sample is short. The three figures below come from the two-point scan in [stages/analysis.md](stages/analysis.md#running): in the copy `./my-PiN`, `field.voltage` set to `[100, 200]` and `deposit.events_per_job` to `50`, run with `raser signal my-PiN -s 2 --seed 1`, taken at the 200 V point.

![HPK-Si-PiN charge collection efficiency distribution](../images/analysis/efficiency-HPK-Si-PiN.png)

Distribution of charge collection efficiency; the dashed line is the mean.

![HPK-Si-PiN pulse amplitude distribution](../images/analysis/amplitude-HPK-Si-PiN.png)

Pulse amplitude of selected events; the dashed line is the amplitude threshold. The 200 V point has `100` events, of which `98` have their event IDs recorded by `trigger` and written into `reconstruction.h5` by `reconstruction`, and `65` are selected, so the legend reads `65 of 98 events`.

![HPK-Si-PiN time difference distribution and truncated Gaussian fit](../images/analysis/time-difference-HPK-Si-PiN.png)

Difference between the times given by various timing methods and the true deposition time. Because simulation knows each event's true deposition time, time resolution can be computed this way; in an experiment the true time is unavailable, so measuring time resolution requires a reference device—see `timeres`.

For the first run, the results of each step are organized by scan point under `./HPK-Si-PiN/signal/points/latest/<point>/<stage>/` (the point is named `default` when nothing is scanned), with per-point statistics under `points/latest/<point>/analysis/`; the three distributions above come from the two-point scan copy at `./my-PiN/signal/points/latest/voltage_200/analysis/plots/`, and its cross-point trend plot lies in `./my-PiN/signal/analysis/` (the cross-point results are written in the generation once at least two scan points have finished `analysis`; the root `analysis` shows them the first time only once all scan points this run asked for have finished and the generation is published); see [architecture.md](architecture.md#results) for how they are stored.

## 5. Creating Your Own Project

Copy the built-in template to a project of another name, `./my-PiN`, with its full configuration, so that it is independent of the template and of `./HPK-Si-PiN/` thereafter, then run `signal` on your project:

```bash
raser new --from HPK-Si-PiN my-PiN
raser signal my-PiN
```

A command given a bare name looks for the project in the current folder only, so `raser signal my-PiN` runs in the folder that holds `my-PiN/`. To change a setting, edit the `config.json` of the project; to use a device of your own, write it as `./my-PiN/components/device/<name>.json` (format in [Device Definition](components/device.md)); other components such as amplifiers likewise go under `./my-PiN/components/`, where they take precedence over built-in components of the same name.

After this single-point run, results are stored in `./my-PiN/signal/` (containing `nodes/`, `points/`, `runs/`, and the fixed symlink `points.json` into `points/latest/points.json`; the cross-point results `./my-PiN/signal/analysis` are a fixed symlink into `points/latest/analysis`, there only after the scan of Section 6, once all scan points this run asked for have finished `analysis` and are published), and the device field is stored in `./my-PiN/field/`.

## 6. Changing Settings and Running Again

Edit `./my-PiN/signal/config.json` (for example, set `field.voltage` to `100`) and run `signal` again; new nodes are written into `./my-PiN/signal/nodes/`, and `./my-PiN/signal/points.json` and the `./my-PiN/signal/points/latest/<point>/` views are updated:

```bash
raser signal my-PiN
```

To scan multiple bias voltages, write a list (`"voltage": [100, 200]`) in the `"field"` section of `./my-PiN/signal/config.json` and run again, then inspect each stage's results per point under `./my-PiN/signal/points/latest/voltage_100/` and `./my-PiN/signal/points/latest/voltage_200/`, and view the trend plot `trend.png` under the cross-point result folder `./my-PiN/signal/analysis/` (changing `"voltage"` back to a single number ends the scan); with the default 1 event no time resolution is drawn, so raise `deposit.events_per_job` as in Section 4.7:

```bash
raser signal my-PiN --seed 12345
```

![HPK-Si-PiN charge collection efficiency and time resolution vs. bias](../images/analysis/trend-HPK-Si-PiN.png)

`trend.png` from the `100 V` and `200 V` scan (default `200` events per point, `--seed 12345`): charge collection efficiency on the left (`0.9423 ± 0.0087` and `0.9430 ± 0.0087`), and `CFD10`–`CFD90` time resolution on the right (faint vertical dotted lines mark the true bias values and channels are symmetrically dodged horizontally around them to ease overlap).

Print the parameter table of `./my-PiN` (status and node ID of each experiment, scan point, and stage):

```bash
raser status ./my-PiN
```

Without running simulation, plot only the device's own geometry, electrodes, and doping: the top view `geometry.png` and the doping `doping.png` go into `./HPK-Si-PiN/plots/`; what they show is in [core/device.md](core/device.md):

```bash
raser device --draw HPK-Si-PiN
```

Add `--seed <integer>` to make results reproducible (for more options and scan usage, see [cli.md](cli.md) and [lifecycle/experiments.md](lifecycle/experiments.md)).
