# Getting Started

## 1. Installation

In a clean shell (such as a cluster login node) where `conda` is not on `PATH`, running the script directly exits with `Put conda on PATH or source its conda.sh before running this script.`; add `conda` to `PATH` or `source <conda>/etc/profile.d/conda.sh` first (for example, on the IHEP cluster run `source /cvmfs/common.ihep.ac.cn/software/anaconda/miniconda3-202505/etc/profile.d/conda.sh`), then run the installer:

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

```bash
raser signal HPK-Si-PiN
```

This simulates electrons emitted from an Sr90 radioactive source passing through `HPK-Si-PiN`: the electrons deposit charge in the device, the charge drifts to induce current, and the signal is amplified, sampled, triggered, and recorded, finally yielding the charge collection efficiency and the time resolution relative to the true time. All settings are written in `examples/HPK-Si-PiN/signal/config.json`, and the results are also stored under `examples/HPK-Si-PiN/`.

## 4. Results of Each Step in the Chain

### 4.1 field

The first time this device is used, its electric field, IV, and CV are computed and stored in `examples/HPK-Si-PiN/field/`; other experiments on this device share the same field.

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

Amplifier noise is also computed in this step and superimposed on the output waveform. The single-stage SantaCruz schematic above is not produced by `raser signal`: make a separate copy with `raser new --from HPK-Si-PiN work/santacruz-schematic`, set `readout.amplifier` to `"SantaCruz"` there, and run `raser readout --draw schematic work/santacruz-schematic/signal`, which writes `work/afe/SantaCruz/plots/schematic.png` (keep the three-stage chain in Section 5's `work/my-PiN`, because readout simulation requires a terminal load at the end of the chain). Run directly on the example, `raser readout --draw schematic examples/HPK-Si-PiN/signal` draws the whole chain `SantaCruz+Gali52+Termination50` as three subcircuits side by side and writes `work/afe/SantaCruz+Gali52+Termination50/plots/schematic.png`.

### 4.4 digitizer

Like an oscilloscope or digitizer board, `digitizer` samples points at a fixed sampling rate and quantizes the voltage at each point into a finite number of levels to produce a digital waveform. Set the sampling rate and range in the `digitizer` section of the configuration. Set the bit depth and other instrument parameters in the component file selected by `digitizer.device`.

### 4.5 trigger

Like real trigger hardware, `trigger` decides which events are recorded. This example triggers on an amplitude threshold: events whose waveform crosses the threshold are recorded, and those that do not are discarded.

### 4.6 reconstruction

For each recorded event, `reconstruction` extracts these quantities from the waveform: baseline, amplitude, time of arrival (ToA), constant-fraction discrimination time (CFD), pulse area, and time over threshold.

### 4.7 analysis

`analysis` summarizes all events. The example runs `1` event per job by default, so the single-point run above only walks through the chain: the efficiency distribution needs at least `2` events and a timing fit at least `20` valid values, and a figure is skipped when its sample is short. The three figures below come from the two-point scan in [stages/analysis.md](stages/analysis.md#running): in the copy `work/my-PiN`, `field.voltage` set to `[100, 200]` and `deposit.events_per_job` to `50`, run with `raser signal my-PiN -s 2 --seed 1`, taken at the 200 V point.

![HPK-Si-PiN charge collection efficiency distribution](../images/analysis/efficiency-HPK-Si-PiN.png)

Distribution of charge collection efficiency; the dashed line is the mean.

![HPK-Si-PiN pulse amplitude distribution](../images/analysis/amplitude-HPK-Si-PiN.png)

Pulse amplitude of selected events; the dashed line is the amplitude threshold. The 200 V point has `100` events, of which `98` have their event IDs recorded by `trigger` and written into `reconstruction.h5` by `reconstruction`, and `65` are selected, so the legend reads `65 of 98 events`.

![HPK-Si-PiN time difference distribution and truncated Gaussian fit](../images/analysis/time-difference-HPK-Si-PiN.png)

Difference between the times given by various timing methods and the true deposition time. Because simulation knows each event's true deposition time, time resolution can be computed this way; in an experiment the true time is unavailable, so measuring time resolution requires a reference device—see `timeres`.

For the first run, the results of each step are organized by scan point under `examples/HPK-Si-PiN/signal/points/latest/<point>/<stage>/` (the point is named `default` when nothing is scanned), with per-point statistics under `points/latest/<point>/analysis/`; the three distributions above come from the two-point scan copy at `work/my-PiN/signal/points/latest/voltage_200/analysis/plots/`, and its cross-point trend plot lies in `work/my-PiN/signal/analysis/` (the cross-point results are written in the generation once at least two scan points have finished `analysis`; the root `analysis` shows them the first time only once all scan points this run asked for have finished and the generation is published); see [architecture.md](architecture.md#results) for how they are stored.

## 5. Creating Your Own Project

Copy the example project to `work/my-PiN` with its full configuration so that it is independent of the example thereafter, then run `signal` on your project:

```bash
raser new --from HPK-Si-PiN work/my-PiN
raser signal my-PiN
```

This is the source route (clone the repository, then install). A `raser` installed with pip or from the conda environment file is an installed package; it carries no `examples/`, and `raser new --from` exits with code 1 and `raser is installed as a package, which carries no examples/`. Take `examples/` from the source archive of the same version (its git tag), and in the folder that is to hold the project copy the two kinds of files `raser new` copies; the commands afterwards are unchanged:

```bash
rsync -a --include='*/' --include='config.json' --include='device.json' --exclude='*' examples/HPK-Si-PiN/ work/my-PiN/
raser signal my-PiN
```

After this single-point run, results are stored in `work/my-PiN/signal/` (containing `nodes/`, `points/`, `runs/`, and the fixed symlink `points.json` into `points/latest/points.json`; the cross-point results `work/my-PiN/signal/analysis` are a fixed symlink into `points/latest/analysis`, there only after the scan of Section 6, once all scan points this run asked for have finished `analysis` and are published), and the device field is stored in `work/my-PiN/field/`.

## 6. Changing Settings and Running Again

Edit `work/my-PiN/signal/config.json` (for example, set `field.voltage` to `100`) and run `signal` again; new nodes are written into `work/my-PiN/signal/nodes/`, and `work/my-PiN/signal/points.json` and the `work/my-PiN/signal/points/latest/<point>/` views are updated:

```bash
raser signal my-PiN
```

To scan multiple bias voltages, write a list (`"voltage": [100, 200]`) in the `"field"` section of `work/my-PiN/signal/config.json` and run again, then inspect each stage's results per point under `work/my-PiN/signal/points/latest/voltage_100/` and `work/my-PiN/signal/points/latest/voltage_200/`, and view the trend plot `trend.png` under the cross-point result folder `work/my-PiN/signal/analysis/` (changing `"voltage"` back to a single number ends the scan); with the default 1 event no time resolution is drawn, so raise `deposit.events_per_job` as in Section 4.7:

```bash
raser signal my-PiN --seed 12345
```

![HPK-Si-PiN charge collection efficiency and time resolution vs. bias](../images/analysis/trend-HPK-Si-PiN.png)

`trend.png` from the `100 V` and `200 V` scan (default `200` events per point, `--seed 12345`): charge collection efficiency on the left (`0.9423 ± 0.0087` and `0.9430 ± 0.0087`), and `CFD10`–`CFD90` time resolution on the right (faint vertical dotted lines mark the true bias values and channels are symmetrically dodged horizontally around them to ease overlap).

Print the parameter table of `work/my-PiN` (status and node ID of each experiment, scan point, and stage):

```bash
raser status work/my-PiN
```

Without running simulation, plot only the device's own geometry, electrodes, and doping: the top view `geometry.png` and the doping `doping.png` go into `work/HPK-Si-PiN/plots/`; what they show is in [core/device.md](core/device.md):

```bash
raser device --draw HPK-Si-PiN
```

Add `--seed <integer>` to make results reproducible (for more options and scan usage, see [cli.md](cli.md) and [lifecycle/experiments.md](lifecycle/experiments.md)).
