# Event Reconstruction Stage (`stages/reconstruction`)

`src/raser/stages/reconstruction.py` is the 7th stage, `reconstruction`, of the eight-stage simulation chain, dispatched by `raser reconstruction` (short alias `raser reco`) or by benchmark and application experiment commands. Positioned after the [Trigger Stage (`stages/trigger`)](trigger.md), it reads the recorded event IDs from the `trigger` node and the digital waveforms of those events from the [Digitization Stage (`stages/digitizer`)](digitizer.md) node. This stage converts quantized codes back to voltage ($\text{V}$) using `lsb_V` and `offset_V`, converts thresholds from $\text{mV}$ to $\text{V}$, determines each electrode's pulse edge direction, calls [Event Reconstruction (`core/reconstruction`)](../core/reconstruction.md) to subtract the baseline, estimate noise, and extract pulse amplitude, timing quantities, main-lobe area, and cross-electrode clusters, and writes each recorded event as a row of an event table into `reconstruction.h5` inside its own node `nodes/reconstruction/<node_id>/`. The event table is passed downstream to the [Statistical Analysis Stage (`stages/analysis`)](analysis.md) for time-resolution statistics.

## Behavior

### Running Up to the Reconstruction Stage

`raser reconstruction` (or `raser reco`) runs up through `reconstruction` on the experiment in the current folder or at the given path, computing any missing upstream nodes first:

```bash
raser reconstruction [path]
raser reco [path]
```

Multi-position experiments (such as the `24` positions in `cflm` or `ref` and `dut` in `timeres`) reconstruct each position separately using the shared reconstruction settings by default, and may override a single position's thresholds via `reconstruction.<position>.threshold` and `reconstruction.<position>.amplitude_threshold` (recomputing only that position's reconstruction node).

For example, running a two-bias scan on `HPK-Si-PiN` (e.g., after copying the example with `raser new --from HPK-Si-PiN ./my-PiN` and setting `"voltage": [100, 200]` in the `field` section of `config.json`):

```bash
raser signal my-PiN -s 2 --seed 1
```

When `HPK-Si-PiN` is not present in the current folder, the command first copies the built-in template `HPK-Si-PiN` into `./HPK-Si-PiN/`, and the experiment folder is `./HPK-Si-PiN/signal`. Before `reconstruction`, `digitizer` samples and quantizes each job's waveforms using the sampling rate, bandwidth, and range of `MXR608A` and writes `digitizer.h5`; `trigger` writes the event IDs that cross the amplitude threshold into `trigger.h5`. Both `voltage_100` and `voltage_200` are reconstructed with the parameters of the example `threshold = 10.0` $\text{mV}$, `amplitude_threshold = 10.0` $\text{mV}$, and 9 constant fractions `[0.1, ..., 0.9]`, inheriting `pulse_edge = ['falling']` from `readout`. In the node pointed to by `points/latest/voltage_200/reconstruction/0`, `reconstruction.h5` has attributes `threshold = 0.01` (in $\text{V}$), `amplitude_threshold = 0.01` (in $\text{V}$), `edge = ['falling']`, `electrodes = ['top']`, and `fractions = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]`, with 17 datasets as follows (each row is an event recorded by `trigger`, and `recorded` is the length of `event` in that job's `trigger.h5`):

| Dataset name | Example shape | Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `event` | `(recorded,)` | `int64` | None | Geant4 event ID of each event recorded by `trigger` |
| `selected` | `(recorded,)` | `bool` | None | Whether the event finds a cluster seed: at least one electrode has positive amplitude at least `amplitude_threshold` |
| `cluster_size` | `(recorded,)` | `int64` | electrodes | Number of electrodes in the cluster |
| `cluster_center` | `(recorded,)` | `float64` | electrode index (0-based) | Amplitude-weighted center position of the cluster (`NaN` when there is no cluster) |
| `cluster_seed` | `(recorded,)` | `int64` | electrode index (0-based) | Index of the largest-amplitude seed electrode in the cluster (smallest index on ties; `-1` without a unique cluster) |
| `cluster_x`, `cluster_y` | `(recorded,)` | `float64` | $\mu\text{m}$ | Pad-hit coordinates in the device frame, `NaN` for unselected events |
| `traced` | `(recorded, 1)` | `bool` | None | Whether this event has a stored waveform for this electrode |
| `above` | `(recorded, 1)` | `bool` | None | Whether the waveform peak is positive and reaches `threshold` |
| `baseline` | `(recorded, 1)` | `float64` | $\text{V}$ | Baseline mean over the $N_{\text{base}}$ samples in the pre-window ([definition](../core/reconstruction.md#baseline-subtraction-and-polarity-inversion)) |
| `noise` | `(recorded, 1)` | `float64` | $\text{V}$ | Baseline population standard deviation over the $N_{\text{base}}$ samples in the pre-window ([definition](../core/reconstruction.md#baseline-subtraction-and-polarity-inversion)) |
| `amplitude` | `(recorded, 1)` | `float64` | $\text{V}$ | Maximum pulse amplitude above baseline |
| `ToA` | `(recorded, 1)` | `float64` | $\text{s}$ | Time of arrival over threshold |
| `ToT` | `(recorded, 1)` | `float64` | $\text{s}$ | Time over threshold |
| `CoG` | `(recorded, 1)` | `float64` | $\text{s}$ | Time center of gravity over the above-threshold interval |
| `area` | `(recorded, 1)` | `float64` | $\text{V}\cdot\text{s}$ | Integrated area of the positive main pulse lobe |
| `CFD` | `(recorded, 1, 9)` | `float64` | $\text{s}$ | Timing results corresponding to each constant fraction in `fractions` |

### Changing Reconstruction Settings with Full Upstream Node Reuse

Reconstruction settings are read only by `reconstruction`. When only this section is changed in `config.json` (for example, changing `"threshold"` to `15` $\text{mV}$ and `"amplitude_threshold"` to `20` $\text{mV}$ in `./my-PiN/signal/config.json`), the fingerprints of `deposit`, `current`, `readout`, `digitizer`, and `trigger` remain unchanged, all upstream nodes are reused, and only new `reconstruction` nodes are computed:

```bash
raser reco ./my-PiN/signal
```

Subsequent `raser analysis` runs gather statistics under the new thresholds. Nodes are append-only: changing the thresholds back to `10` in `config.json` points the view back to the original node. When the code version differs from the one recorded in the node, only a notice is printed and the result is still reused. Each node is locked individually, and a partially written node carries the `.part` suffix. Add `--dry-run` before an actual run to print only the scan points, stages, and job states to be executed. See [Slices and Reruns](../lifecycle/slices.md) for node and reuse rules.

### Upstream Zero-Event Jobs and Empty Multi-Position Inputs

When upstream `deposit` records `0` valid events in a job, `reconstruction` skips that job accordingly. In a multi-position experiment, when a position has no energy deposition—and therefore no waveform—in a job, that position directly records `0` events while other positions in the same job run normally.

When a trigger file exists and records zero events, reconstruction writes a zero-row table that preserves the electrode order, edges used, voltage thresholds, constant fractions, and `hits="signal"`. The remaining dimensions of each column match a nonempty table. The check of the reachable amplitude (step 5) comes before the zero-row table is written: when the range comes from configuration, or a sample clips on the rail in that polarity direction (see [digitizer](../core/digitizer.md#range-from-the-waveforms)) and the threshold is above the reachable amplitude, it is an error even though the trigger file records no event; when the range comes from waveforms (`range_from = "waveforms"`) and no sample clips, waveforms that do not reach the trigger level or reconstruction threshold beyond the rails likewise record 0 triggers or 0 selected events in that slice without error. A recorded event without a digital waveform raises `ValueError` with the digitizer file path and event ID.

### Hit Positions for Strips, Pads, and Resistive-Layer Devices

Independent strip arrays, single-electrode pads, and `resistive_layer` devices all add `float64` columns `cluster_x` and `cluster_y` in $\mu\text{m}$:

- **Independent strips and single-electrode pads**: the strip array is centered along $x$. For a hit, `cluster_x` is $(l_x - N p_x)/2 + (\bar{i}+1/2)p_x$, where $N$ is the number of strips, $p_x$ is their pitch, and $\bar{i}$ is `cluster_center`, while the along-strip coordinate `cluster_y` is `NaN`. Pad hits give $l_x/2$ and $l_y/2$.
- **Resistive-layer devices (`resistive_layer`)**: each electrode name is bound to its physical centre in `device_dict["resistive_layer"]`, and cluster neighbor selection uses column-order-invariant physical topology (ascending physical $x_{\text{ele}}$ neighbors for 1D `strips`, writing `cluster_x` with `cluster_y = NaN`; axial 4-neighbor adjacency for 2D `pads`, writing both `cluster_x` and `cluster_y`) to compute the amplitude-weighted geometric centroid over the cluster members. This supports single-strip, non-uniform, arbitrarily permuted 1D strips and 2D pads while preserving the exact meaning of `event`, `selected`, `cluster_size`, `cluster_center`, `cluster_seed`, and `amplitude` (the `>= 2` strips, monotone order, and uniform pitch prerequisites for $\eta$ calibration remain isolated in `eta_position`; see [Event reconstruction (`core/reconstruction`)](../core/reconstruction.md#multi-electrode-clustering-and-event-selection-rules)).

In all of these geometries, both coordinates are `NaN` for unselected events, and both columns have shape `(0,)` for zero triggers.

### Inheriting Pulse Edge Direction and Reversed-Edge Notice

When `reconstruction.edge` is set to `null`, each electrode inherits the `pulse_edge` provided by `readout` (for example, negative pulses use `"falling"`, so reconstruction multiplies the baseline-subtracted net waveform by `-1.0` to flip it positive before extracting features). When `"rising"` or `"falling"` is specified via `reconstruction.edge`, that direction is applied uniformly to all electrodes; if any electrode has the opposite `pulse_edge`, computation continues normally and a notice line is printed to the terminal for that electrode:

```text
<readout_path>: edge <edge> given for <electrode>, whose pulse is <pulse_edge>: its pulses are not seen as the readout makes them
```

This indicates that the chosen direction is opposite to the pulse polarity actually produced by the readout chain. Unless performing an intentional reversed-polarity check, delete `reconstruction.edge`, or change it to match `pulse_edge`.

## Rules

### Built-in Constants

The constants below are hardcoded in module source code:

| Constant name | Value | Unit | Definition location and meaning |
| --- | --- | --- | --- |
| `MILLIVOLT` | `1.0e-3` | $\text{V/mV}$ (commented as `V` in code) | `src/raser/core/reconstruction/event_table.py`: multiplier converting `threshold` and `amplitude_threshold` from $\text{mV}$ to $\text{V}$ |
| `EDGE_SIGN` | `{"rising": 1.0, "falling": -1.0}` | None | `src/raser/core/reconstruction/event_table.py`: polarity multiplier flipping the net waveform into a positive pulse according to the chosen edge |

### Parsing and Launching Stage Commands (`stage_commands.run`)

1. **Mount arguments (`register`)**: Register `reconstruction` (alias `reco`), mount shared run parameters and this stage's command options (settings for upstream stages live in their own sections; see [Electronics Readout Stage (`stages/readout`)](readout.md), [Digitization Stage (`stages/digitizer`)](digitizer.md), and [Trigger Stage (`stages/trigger`)](trigger.md)), and bind the execution entry point to `partial(run, "reconstruction")`.
2. **Resolve experiment**: Read `config.json` in the experiment folder to identify its experiment class.
3. **Validate stage**: If the experiment class does not include the `reconstruction` stage, exit with:

   ```text
   <folder>: the experiment <workflow> has no reconstruction slice; its slices: <names>
   ```

   Use a stage command supported by that experiment, or switch to an experiment that includes reconstruction.
4. **Launch**: Set the cutoff stage to `reconstruction`, enter the project context of the experiment, change into the experiment folder to run, and restore the original directory afterward. When the experiment folder contains `config.json`, the target argument on the command line is rewritten to an absolute path so that cluster jobs rerunning the original command from the experiment folder can locate it.

### Single-Job Reconstruction (`reconstruction.run` and `reconstruct`)

When `reconstruction.hits` of the experiment is `"deposit"` (see [Experiment classes that run the chain](README.md#experiment-classes-that-run-the-chain)), the outer chain builds and runs only `deposit` → `reconstruction` (omitting `field`, `current`, `readout`, `digitizer`, and `trigger`), and this stage reads no waveform and skips steps 1–6 below: it reads `deposit.h5` of the job, takes the steps labelled with this position (or, when no step is, those of the slot it belongs to, shared by the positions of the slot), calls `table_from_deposits` of [Event reconstruction (`core/reconstruction`)](../core/reconstruction.md) on them, writes the event table to `reconstruction.h5`, and then runs step 7 to draw the pixel hitmap. With `"charge"` the outer chain builds and runs only `deposit` → `field` → `current` → `reconstruction` (omitting `readout`, `digitizer`, and `trigger`), and this stage reads no waveform either: it reads `current.h5` of this position (`current.<position>.h5` with several positions), calls `table_from_charges` for the pixel device with the thresholds converted from $\text{fC}$ to $\text{C}$ by `1e-15`, writes `reconstruction.h5`, and runs step 7; a position with no current file in the job records `0` events and draws no figure.

1. **Multi-position pre-check**: When a position is given and that position has no input waveform in the current job, return `{"events": 0}` immediately: there is no trigger file, or the trigger recorded no event and the digitizer file is absent or holds no event (for example a coincidence slot without waveforms). When the trigger recorded events that the digitizer file lacks, step 3 still raises.
2. **Invoke reconstruction**: `reconstruct(digital_waveforms, recorded_events, output_event_table, float(threshold), float(amplitude_threshold), tuple(float(part) for part in fractions), edge, device=device, pixels=..., slot=...)`.
3. **Read digital waveforms of recorded events**: Read the `event` dataset from `trigger.h5`, fetch the codes of those events from `digitizer.h5`, and convert them back to voltage (in $\text{V}$) via $V = (\texttt{code} - 2^{N-1} + 0.5)\cdot\texttt{lsb\_V} + \texttt{offset\_V}$ (where $N$ is the `bits` attribute); an ideal oscilloscope's file has no `code`, and its stored `voltage` (in $\text{V}$) is taken directly; the timestamp of the $k$-th sample (0-based) of each electrode is that electrode's `t0` $+ k\cdot$`sampling_period` (in $\text{s}$). Pulse edge directions are taken from the `pulse_edge` attribute of `digitizer.h5`. When `digitizer.h5` holds no event, raise

   ```text
   ValueError: <path of digitizer.h5> holds no event
   ```

   and check the numbers of events written by the job's `digitizer` node and its upstream `readout` and `current` nodes. See [Digitization Stage (`stages/digitizer`)](digitizer.md) for the digital waveform format.
4. **Select pulse edge direction (`chosen_edges(edge, waveforms.pulse_edge, waveforms.electrodes)`)**:
   - When `edge is None`, return `list(waveforms.pulse_edge)` and an empty notice list.
   - `edge` accepts only the strings `"rising"` and `"falling"` (the keys of `EDGE_SIGN`); any other value, including a list, a dict or another non-string, raises:

     ```text
     ValueError: edge <value>: the thresholds are set on a rising (positive pulses) or a falling (negative pulses) edge
     ```

     Change it to `"rising"` or `"falling"`, or delete the key so it inherits `pulse_edge`.
   - When `edge` is `"rising"` or `"falling"`, apply it to all electrodes; generate one notice for each electrode whose `pulse_edge` differs from `edge`, and `reconstruct` prints each as `f"{readout_path}: {note}"`.
5. **Convert thresholds and extract features (`event_table`)**:
   - Pass `threshold * MILLIVOLT` and `amplitude_threshold * MILLIVOLT` (in $\text{V}$).
   - A threshold that is not finite (including `NaN`, on an ideal digitizer too) always raises `ValueError`. When the range comes from configuration (`range_from = "config"`), or when the range comes from waveforms (`range_from = "waveforms"`) and a sample clips on the rail in that polarity direction (see [digitizer](../core/digitizer.md#range-from-the-waveforms)), a threshold above the largest amplitude its slot can give above its baseline on that edge (a rising pulse reaches the highest code centre less its baseline, a falling one its baseline less the lowest code centre, a baseline being the pre-pulse mean of each stored trace the reconstruction uses, noise-only ones included, as `net_pulse` measures it over the `baseline_points` of the pre-window, each paired with the edge of its own electrode) raises `ValueError` naming the slot, the given value, the interval, and the edge, for example `<path of digitizer.h5>: slot digitizer.<position>: reconstruction.threshold = 5 V is outside the 0 V to 1 V of amplitude above the baseline the falling pulses of this slot can reach`. The thresholds are compared with the positive amplitude above the baseline, turned positive on the chosen edge, so a legal falling event of a non-symmetric range is selected as usual; a threshold inside $0$ to that full scale that one event's amplitude does not reach only leaves that event unselected, which is not an error. When the range comes from waveforms and no sample clips in that direction, a threshold above the reachable amplitude is no error: when either threshold (`threshold` or `amplitude_threshold`) is out of reach this way, the table keeps every recorded event with `selected` all `False`, `cluster_size` 0, `cluster_center` `NaN` and `cluster_seed` −1 (the pixel cluster columns emptied the same way), the events the other threshold would select included, and prints `<path of digitizer.h5>: a threshold no amplitude reaches: none of the <N> events is selected`.
   - If any element of `fractions` lies outside the open interval $(0, 1)$, raise `ValueError: fractions <invalid_list>: a constant fraction lies between 0 and 1`.
   - When the trigger file contains zero events, print `<path of trigger.h5>: the trigger recorded 0 of <N> events: the event table is empty` (where `<N>` is the `events_seen` attribute of `trigger.h5`, the number of events `digitizer.h5` saw), write the zero-row table as usual with exit code 0, and let the analysis of the point go on; the trigger condition is printed by the `trigger` stage in the same job log. Call `empty_signal_event_table` with the same thresholds, electrodes, edges, and fractions.
   - Call `net_pulse(samples, baseline_points)` on every stored electrode waveform of every event, with `baseline_points` equal to $N_{\text{base}}$. If the number of samples is `<= N_base`, raise `ValueError: <count> samples, not more than the <baseline_points> of the baseline`; check whether the simulation time window or sampling interval `sampling_period` is too short. When the sample count exceeds $N_{\text{base}}$, subtract the mean of the first $N_{\text{base}}$ samples as `baseline` ($\text{V}$), compute the population standard deviation of the first $N_{\text{base}}$ samples as `noise` ($\text{V}$), multiply by `EDGE_SIGN[edge]` to flip positive, and compute single-electrode features and cross-electrode clusters via `electrode_row` and `cluster`, assembling an `EventTable`.
6. **Write output (`write_event_table(path, table)`)**. Add the `cluster_x` and `cluster_y` position columns for resistive-layer, independent strip, or pad geometry, then write the `EventTable` to `reconstruction.h5`. After writing, when an electrode has $k > 0$ events whose `above` is true and `ToT` is `NaN`, print `<path of digitizer.h5>: electrode <electrode name>: <k> of <m> events above threshold have no ToT: the pulse is above threshold at the start or the end of the record`, where `<m>` is the number of events of that electrode whose `above` is true; those events stay in the table, and a `NaN` `ToT` does not change the values of the other columns.
7. **Write pixel hitmap (`_draw_pixel_hitmap` → `draw_hitmap`)**. When the device is an independent pixel detector (`electrodes == "pixel"` without `resistive_layer`), the event table holds the 2D cluster columns (`"deposit"`, `"charge"`, or `"signal"` with declared `reconstruction.hits`), and at least one single-cluster event exists (`clusters == 1` with finite `cluster_x` and `cluster_y`), write `hitmap.png` and `hitmap.pdf` (`hitmap_<position>.png` and `hitmap_<position>.pdf` in multi-position/multi-slot experiments; `<position>` matching `[a-z0-9]+(?:_[a-z0-9]+)*` is kept verbatim, otherwise normalized to lowercase `_`-separated words with the first 6 lowercase hex digits of its original UTF-8 SHA-256; using linear axes and a linear color scale) into the node's `plots/` directory. Otherwise skip cleanly without error. There is no `reconstruction.plots` setting.

## Software Implementation

### Source File Responsibilities

- `src/raser/stages/reconstruction.py`: Defines `FEMTOCOULOMB` (SI conversion factor), pixel hitmap helper `_draw_pixel_hitmap`, and stage entry point `run`; the single-job reconstruction function `reconstruct` (including reversed-edge notices) is in [`core/reconstruction/event_table.py`](../core/reconstruction.md).
- `src/raser/stages/chain.py`: Defines the lazy-import entry point `_reconstruction` for the `reconstruction` module.
- `src/raser/stages/stage_commands.py`: Registers stage commands; resolves the target experiment, verifies it includes the target stage, sets the cutoff stage, and switches into the experiment folder to run.
- `src/raser/stages/files.py`: Provides the input and output file paths (`output`) and figure directory paths (`plots`) for each stage in the current job.

### Core Data Structures

`EventTable` (`src/raser/core/reconstruction/event_table.py`):

| Field | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | `list[str]` | None | Readout electrode names, matching the order of axis 2 in 2D and 3D arrays |
| `threshold` | `float` | $\text{V}$ | Over-threshold value converted to $\text{V}$ |
| `amplitude_threshold` | `float` | $\text{V}$ | Amplitude threshold for finding cluster seeds, converted to $\text{V}$ |
| `fractions` | `tuple[float, ...]` | None | Constant fraction discrimination ratios, each in $(0, 1)$ |
| `edges` | `list[str]` | None | Actual pulse edge direction used for each electrode (`"rising"` or `"falling"`) |
| `columns` | `dict[str, np.ndarray]` | $\text{V}$ for `baseline`, `noise`, `amplitude`; $\text{s}$ for `ToA`, `ToT`, `CoG`, `CFD`; $\text{V}\cdot\text{s}$ for `area`; electrodes for `cluster_size`; electrode index for `cluster_center` and `cluster_seed`; $\mu\text{m}$ for `cluster_x` and `cluster_y`; dimensionless for the rest | Mapping from output dataset names to NumPy arrays |

## Interface

### Options and Configuration Keys

Only the keys listed below are configurable in this stage. Settings are stored in the `reconstruction` section of `config.json`. The "Value in example" column shows what `signal/config.json` of the built-in template `HPK-Si-PiN` sets; if `config.json` is missing a required key, an error is raised naming the missing `"section.key"`.

| Section.key | Value in example | Unit | Meaning |
| --- | --- | --- | --- |
| `[path]` | Current folder | None | Experiment folder |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | Pulse over-threshold value (multiplied by `1e-3` inside the stage to convert to $\text{V}$); used to determine per-electrode `above`, compute `ToA`, `ToT`, `CoG`, and `area`, and include immediately adjacent electrodes around a seed in a cluster (left/right column index by default, or one-hop physical-topology neighbors for `resistive_layer` devices) |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | Amplitude threshold for cluster seed channels (multiplied by `1e-3` inside the stage to convert to $\text{V}$); electrodes with positive amplitude at or above it become seeds, events recorded by `trigger` that find a seed are marked `selected`, and `analysis` timing statistics use `selected` events |
| `reconstruction.<position>.threshold` | Optional (inherits `reconstruction.threshold`) | $\text{mV}$ | Optional in multi-signal-position experiments: overrides the over-threshold value for this position; inherits `reconstruction.threshold` when omitted or `null` |
| `reconstruction.<position>.amplitude_threshold` | Optional (inherits `reconstruction.amplitude_threshold`) | $\text{mV}$ | Optional in multi-signal-position experiments: overrides the cluster-seed amplitude threshold for this position; inherits `reconstruction.amplitude_threshold` when omitted or `null`, recomputing only this position when changed |
| `reconstruction.edge` | `null` (each electrode inherits `pulse_edge` written by `readout`) | None | Pulse edge direction on which thresholds act: `"rising"` (positive pulse), `"falling"` (negative pulse), or `null` (each electrode inherits `pulse_edge` written by `readout`) |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | None | Constant fraction discrimination (`CFD`) amplitude ratios, each strictly in $(0, 1)$; written in the `reconstruction` section of `config.json` |
| `reconstruction.hits` | Not in this example (only an experiment that declares it has it; the `telescope` example writes `"signal"`) | None | Where the hits come from: `"signal"` reads the digitized waveforms recorded by `trigger`; `"charge"` reads the `current` node, and a pixel whose net charge, turned to the sign of the event's total net charge, reaches `charge_threshold_fC` counts as over threshold; `"deposit"` reads the `deposit` node directly, and a pixel with electron-hole pairs counts as over threshold; an experiment that declares it and lacks it is refused |
| `reconstruction.<position>.hits` | None | None | Only of an experiment that declares `reconstruction.hits` and has more than `1` signal position: where the hits of this position come from, as above; `null` takes `reconstruction.hits` |
| `reconstruction.charge_threshold_fC`, `reconstruction.seed_charge_threshold_fC` | None | $\text{fC}$ | Only of an experiment that declares `reconstruction.hits`, read by `"charge"` positions only: the net-charge thresholds of a fired pixel and of a cluster seed; when a position takes `"charge"` they must be finite, the first above `0` and the second not below it, or the run is refused before it starts; with no `"charge"` position they may be `null` |

The hits of one position are one key of the `reconstruction` section that begins with the name of the position, `"<position>.hits"`, not a nested object; omitted or `null`, it inherits `hits`. The section below has position `rear` read the net charge and position `front` inherit `"deposit"` (the other settings of the section are written as usual). An experiment that declares `reconstruction.hits` gives its own `analysis`; see [Experiment classes that run the chain](README.md#experiment-classes-that-run-the-chain). In such an experiment a reconstruction that takes `"signal"` has format version `2` (as does standard signal reconstruction, covering resistive-layer physical-neighbor clustering, `cluster_x`/`cluster_y` centroids, and 2D pixel cluster columns): an earlier-version node written from the same inputs is not reused, the reconstruction is computed again, and `trigger` and the nodes above it are reused as before (see [Nodes and Fingerprints](../lifecycle/slices.md#nodes-and-fingerprints)). Reconstruction from `"deposit"` uses version `1`. Earlier nodes with matching inputs are recomputed using the slot energy window from `deposit.h5`.

```json
"reconstruction": {
  "hits": "deposit",
  "rear.hits": "charge",
  "front.hits": null,
  "charge_threshold_fC": 0.5,
  "seed_charge_threshold_fC": 1.0
}
```

The `reconstruction` section contains analysis parameters: a list written as `fractions` in the `reconstruction` section of `config.json` is the value of that parameter itself and is not expanded into scan points.

Settings for upstream stages live in their own sections; see [Energy Deposition Stage (`stages/deposit`)](deposit.md), [Carrier Transport and Induced Current Stage (`stages/current`)](current.md), [Electronics Readout Stage (`stages/readout`)](readout.md), [Digitization Stage (`stages/digitizer`)](digitizer.md), and [Trigger Stage (`stages/trigger`)](trigger.md). Shared run parameters (`-s`, `--seed`, `-b`, `-t`, `-mem`, `--dry-run`) are documented in [Command-Line Interface (`raser`)](../cli.md) and [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md).

### Files Read and Written

- **Read: `trigger.h5` in the `trigger` node and `digitizer.h5` in the `digitizer` node** (`trigger.<position>.h5` and `digitizer.<position>.h5` in the same node for multi-position experiments). The `event` dataset (`(recorded,)`, `int64`) in `trigger.h5` gives the recorded event IDs; `digitizer.h5` provides the quantized codes `code` (`int16`, or `voltage` as `float64` for an ideal oscilloscope) for those events along with attributes `electrodes`, `sampling_period` ($\text{s}$), `lsb_V` ($\text{V}$), `offset_V` ($\text{V}$), `bits`, `pulse_edge`, and `pre_window` ($\text{s}$, the length of the part before the currents, which sets the number of baseline samples). See [Digitization Stage (`stages/digitizer`)](digitizer.md) for the format.
- **Write: `nodes/reconstruction/<node_id>/reconstruction.h5`** (one file `reconstruction.<position>.h5` per position in the same node in multi-position experiments). See [Event Reconstruction (`core/reconstruction`)](../core/reconstruction.md) for the waveform table schema. When the trigger file and digitizer input are available, zero-row tables also store the same eight attributes (including `charge_threshold` and `seed_charge_threshold`) and datasets.
- **Write: `nodes/reconstruction/<node_id>/plots/hitmap.png`, `.pdf`** (`hitmap_<position>.png`, `.pdf` in `plots/` of the same node in multi-position/multi-slot experiments; trigger conditions, slot-name hashing, and plotting conventions are in Step 7 above).
- **Write: `nodes/reconstruction/<node_id>/node.json`**. Records this node's inputs along with the code version and run status.
- **Write: `points/<generation>/points.json` and `points/<generation>/<point>/reconstruction/<job>` of this generation**. The parameter table records the `reconstruction` node ID used by each point; the view symlink points to that node. A command that runs up to this stage does not publish the generation; after a run of the whole chain is published, the same content is seen via `points/latest/`.
