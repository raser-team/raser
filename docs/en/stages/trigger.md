# Trigger Stage (`stages/trigger`)

`trigger` is the 6th stage of the simulation chain, positioned after the [Digitization Stage (`stages/digitizer`)](digitizer.md) and before the [Event Reconstruction Stage (`stages/reconstruction`)](reconstruction.md), with the command `raser trigger` (short alias `raser trig`). It reads `digitizer.h5` from the `digitizer` node, the trigger condition written in the `trigger` section of `config.json`, or the coincidence condition of a standalone trigger device in [Trigger Components (`components/trigger`)](../components/trigger.md), deciding which events are recorded just as a real trigger device (such as an oscilloscope trigger) does. Event IDs of recorded events are written into `trigger.h5` of this stage's node (under `nodes/trigger/<node_id>/`), pointed to by the view `[points/<point>/]trigger/[<job>/]`, and handed off to `reconstruction` (which uses it to read the digital waveforms of those events from `digitizer.h5`). Everything in a real instrument belonging to triggering belongs here.

## Behavior

### Running Up to Trigger

`raser trigger` runs up to `trigger` on the experiment in the current folder or at the given path, automatically computing any missing upstream stages:

```bash
raser trigger [path]
raser trig [path]
```

Omitting the path uses the current folder; providing a path accepts either a relative or an absolute path. Upstream `field`, `deposit`, `current`, `readout`, and `digitizer` nodes with matching fingerprints are reused regardless of which point or run produced them; missing ones are computed first in chain order. `trigger` nodes are likewise reused by fingerprint. When the code version differs from the one recorded in the node, only a notice is printed and the result is still reused. See [Slices and Reruns](../lifecycle/slices.md) for nodes, the parameter table, and reuse.

### Amplitude-Threshold Triggering

The `HPK-Si-PiN` example defaults to automatic edge triggering on `CH1` (`slope` and `level_V` both `null`, see [Level from the Waveforms](#level-from-the-waveforms) below). To fix the front-panel trigger manually (for example falling edge at $-2\ \text{mV}$), write in `config.json`:

```json
"trigger": {"device": null, "mode": "edge", "source": "CH1", "slope": "falling", "level_V": -0.002}
```

Events whose digital waveform on `CH1` crosses downward past the level are recorded in `trigger.h5`, and those that do not are discarded. To change the level, change `level_V`. Because this modifies the trigger condition, only a new `trigger` node is produced, while `digitizer` and earlier nodes are reused as normal.

### Recording Every Valid Event

`mode = "all"` records every event that stores at least one electrode and is not made up only of noise-only channels. No threshold is evaluated, so `trigger_time` is `NaN`, the attribute `mode = "all"` is written, and no `trigger_amplitude` figure is drawn. `source`, `slope`, `level_V`, and `channels` must be absent (`null`); this is the mode to use with the [ideal oscilloscope](digitizer.md#ideal-oscilloscope), where the 5σ level has no verified noise to come from.

### Level from the Waveforms

When `slope` is `null`, the way the pulse of the source electrode goes is taken: the attribute `pulse_edge` of `digitizer.h5`, which [`readout`](readout.md) sets from the sign of the collected charge and whether the electronics chain inverts. A `slope` written against the `pulse_edge` of the source electrode is used as written, and one line is printed:

```text
<trigger file>: trigger.slope rising is against the pulses of CH1, which go falling (pulse_edge)
```

When `level_V` is `null`, the level is set from the waveforms (equations in [Trigger (`core/trigger`)](../core/trigger.md#level-from-the-waveforms)): the command-line pipeline calls `triggered` per job, taking the baseline as the mean and the noise as the sample standard deviation of the source channel's pre-pulse samples over all events in that node (one job, one position), and setting the level to the baseline minus (falling edge) or plus (rising edge) 5 times the noise. Each job rounds this level away from the baseline to three significant figures, as in `hbf`. When the point-level entry points `triggered_point` (or `resolve_point_edge`) are called directly, pre-pulse samples are pooled over all jobs of the scan point so every job triggers at the same shared level, rounded once after pooling even for different ranges. The per-job CLI scheduler does not use these entry points. Only the pre-window is used, less the 1 ns pre-ringing of the digitizer's zero-phase brickwall bandwidth filter.

When a key is left empty, one line is printed, for example:

```text
<trigger file>: trigger on CH1 falling at -0.0021 V (slope from pulse_edge, level from the waveforms: baseline 0 V, noise 0.00042 V)
```

Identical pre-pulse samples or a sample standard deviation of zero raise an error. Write `trigger.level_V` or use the ideal oscilloscope with `trigger.mode = "all"`. When the source channel has no waveform at all the level stays unset, a file without events is written as usual, and the printed line says `level unset, no waveform`; this check comes before the pre-window, so a pre-window of 1 ns or less does not turn it into an error. A waveform shorter than the pre-window, fewer than two pre-pulse samples, and a non-finite pre-pulse sample are errors.

The automatic level is only for a real digitizer with verified noise. On an ideal digitizer an edge trigger with `level_V` `null` is an error asking for `trigger.level_V` or `mode = "all"`.

When `range_from = "config"` or a sample clips on the rail in that polarity direction (see [digitizer](../core/digitizer.md#range-from-the-waveforms)), a level (written or set from the waveforms) outside the voltage interval its slot's digital waveform file represents (`offset_V` ± `full_scale_V`/2) is an error naming the slot, the given value, and the interval, for example `ValueError: <digitizer.h5 path>: slot digitizer.<position>: trigger.level_V of CH1 = -5 V is outside the -1 V to 1 V the ADC of the slot represents`; when `range_from = "waveforms"` and no sample clips on the rail in that polarity direction, waveforms that do not reach the configured level record 0 triggers in that slice without error. The levels of a pattern trigger's channels and the `level_V` of a standalone trigger device's slots are checked the same way; the direction is the `slope` of the edge, the resolved `slope` of the slot, and for a pattern channel falling for `"low"` and rising for `"high"`. When the level of any one channel of a pattern trigger lies beyond a rail in this way, the whole slice records 0 triggers, without intersecting the states of the channels; a slot of a standalone trigger device whose level lies beyond in this way is hit in no event, and the logic expression decides what is recorded.

### Coincidence Between Multiple Devices

The current `timeres` has two slots, `ref` and `dut`. The three-device setup described below would use the same coincidence device and awaits implementation. See [Three Devices](../bench/timeres.md#three-devices-design-not-implemented).

`timeres` uses the standalone trigger device `coincidence`: with explicit `"level_V": null, "slope": null`, each slot sets a 5σ level from its own `pulse_edge` and pre-pulse samples, or per-slot dictionaries may be given to support mixed polarity such as negative-pulse `ref` and positive-pulse `dut`; whether the whole event is recorded is decided from the logic expression and coincidence window, with every position recording the same set of events. When slots connect to an external coincidence unit through trigger cables of different lengths, the optional key `cable_delay_ns` (non-negative, in $\text{ns}$, as a shared scalar, a per-slot dict, or `null`) may be written in `trigger.device` to add each slot's trigger cable propagation delay to its local crossing time before coincidence evaluation; analog cable delay before digitization is already contained in the waveforms, and trigger cable delay affects only coincidence selection and `trigger_time`, leaving digitized sample values and downstream reconstructed times of the same recorded event unchanged. Each slot whose `slope` or `level_V` is left empty prints one line, written like the edge-trigger line above with the slot name in place of the channel. See [Trigger Components](../components/trigger.md#coincidence-conditions) for the syntax.

## Rules

### Execution Flow

1. Read `digitizer.h5` from the `digitizer` node (a real digitizer's quantized codes `code` converted back to voltage using `lsb_V` and `offset_V`, an ideal digitizer's voltage `voltage` read directly, in $\text{V}$), together with the trigger condition of the `trigger` section or the coincidence condition of the trigger component.
2. Set an empty `slope` or `level_V` of an edge trigger as [Level from the Waveforms](#level-from-the-waveforms) says.
3. Evaluate each event against the trigger condition to decide which events are recorded: when `trigger.device` is `null`, use each position's oscilloscope edge or pattern trigger or the `all` mode; otherwise use the coincidence condition of the standalone trigger device. See [Trigger (`core/trigger`)](../core/trigger.md) for the equations.
4. Write the `event` (`int64`) dataset of recorded event IDs and `trigger_time` ($\text{s}$) into `nodes/trigger/<node_id>/trigger.h5` (one file `trigger.<position>.h5` per position in the same node in multi-position experiments); edge and pattern triggers also draw this stage's plot `trigger_amplitude`, while the `all` mode writes `NaN` as `trigger_time` and draws no such plot. When no event is recorded, print `<path of digitizer.h5>: the trigger recorded 0 of <N> events: <trigger condition>`, where `<N>` is `events_seen`; an edge trigger reads like `edge CH1 falling at -0.002 V` (with a `slope` or `level_V` left empty, the slope and level set from the waveforms, or `level unset, no waveform` when they cannot be set), a pattern trigger like `pattern CH1 low at -0.002 V, CH2 high at 0.002 V`, and the `all` mode `the all trigger`; with the oscilloscope trigger in a multi-position experiment each position prints its own line, and when a scan point is triggered each job's log carries its own line. A standalone trigger device reads `the coincidence of trigger.device`; all positions record the same events, so one line is printed, with the path of the file of the first position the experiment lists that has a `digitizer.<position>.h5`, and `<N>` the number of distinct event numbers over the `digitizer.<position>.h5` files of all positions.

The fingerprint of this stage's node is composed of the setting values used from the `trigger` section, the part of the trigger component used, and the node ID of the upstream `digitizer` node.

## Software Implementation

- `src/raser/stages/trigger.py`: Module for this stage. `triggered(kwargs, position=None, *, together=None)` uses the oscilloscope's own trigger, one slice per position in multi-position experiments: it reads the `digitizer.h5` of the position and takes the trigger condition from `mode`, `source`, `slope`, `level_V`, and `channels` of the `trigger` section, and the positions that share one level with this one from `together` (given when `chain.expand` runs with `together=True`, `None` otherwise); when upstream left no digital waveform file at the position, the slice writes no file and records 0 events. `coincident(kwargs, positions)` uses a standalone trigger device: one slice reads the `digitizer.<position>.h5` of every position and writes the `trigger.<position>.h5` of every position, with settings from the content of the `trigger.device` component, raising an error when there is no such component; a position that left no digital waveform file at all is a slot that hits in no event; when a slot is a noise-only channel in an event, its digital waveform is still evaluated against the threshold as usual. Both functions return the number of recorded events. `screened_events(kwargs, screen_by, *, coincidence_positions=None)` supplies the triggered event set for lazy pre-screening: in oscilloscope mode it reads `trigger.<screen_by>.h5`, and in standalone coincidence mode it reuses `core/trigger/job.py:slot_hit_events` on `digitizer.<screen_by>.h5` with the same per-slot edge and threshold logic.
- `src/raser/core/trigger/`: Level crossing, edge, pattern, coincidence between slots, and writing; see [Trigger (`core/trigger`)](../core/trigger.md).

## Interface

### Settings

The `trigger` section of `config.json` has these keys (units and the values of the example in the table below):

| Key | Unit | Meaning | Value in the `HPK-Si-PiN` example |
| --- | --- | --- | --- |
| `device` | None | Slot: `null` for the oscilloscope's own trigger, whose condition the keys below give; otherwise the component name of a standalone trigger device or an object with `name` | `null` |
| `mode` | None | `"edge"` (edge trigger), `"pattern"` (pattern trigger), or `"all"` (record every valid event) | `"edge"` |
| `source` | None | Source channel of the edge trigger | `"CH1"` |
| `slope` | None | Direction in which the edge trigger crosses the level, `"falling"` or `"rising"`; `null` takes the `pulse_edge` of the source electrode | `null` |
| `level_V` | $\text{V}$ | Level of the edge trigger; `null` sets it from the waveforms | `null` |
| `channels` | None | Conditions of the channels of the pattern trigger | not written |

- **Edge trigger**: triggers when the source channel `source` crosses the level `level_V` along `slope`. `mode` and `source` must be written; `channels` is not.
- **All trigger**: records every event with at least one stored electrode that is not noise-only, writes `trigger_time` as `NaN`, `mode = "all"`, and no figure; `source`, `slope`, `level_V`, and `channels` are not written.
- **Pattern trigger**: lists channels under `channels`, each given a level `level_V` ($\text{V}$) and a `state` (`"low"`: below the level, `"high"`: above the level); triggers at the instant when all channels are simultaneously in their respective states. `mode` and `channels` must be written, and so must the level and state of each channel; `source`, `slope`, and `level_V` are not. For example:

  ```json
  "trigger": {
      "device": null,
      "mode": "pattern",
      "channels": {
          "CH1": {"level_V": -0.002, "state": "low"},
          "CH2": {"level_V": -0.003, "state": "low"}
      }
  }
  ```

Channels are written as `CH1`, `CH2`, ..., where the $n$-th channel is the electrode at index $n-1$ in the `electrodes` attribute of `readout.h5`; when there are more electrodes than one instrument's `channels`, numbering continues onto the next instrument. A key that must be written and is missing is an error that names the missing `trigger.<key>`; a key this trigger does not use is the same written as `null` or left out, and an error when it holds a value. When `device` is not `null`, none of `mode`, `source`, `slope`, `level_V`, and `channels` is written; writing one is an error, since only one of the two triggers can be chosen. A digitizer component file that still writes `trigger` is an error of the `digitizer` stage (see [Digitizer Components](../components/digitizer.md#key-meanings)).

Settings of this stage live in the `trigger` section of `config.json`. These are non-scannable analysis parameters. Normally, editing the configuration and running again reuses the events already measured and redoes only `trigger` and the stages after it; the exception is `timeres` under [lazy pre-screening](../bench/timeres.md#lazy-pre-screening) (when coincidence requires `dut` to trigger), where `current.ref`, `readout.ref`, and `digitizer.ref` depend on `dut` triggering, so changing `trigger` settings recomputes those three `ref` slices as well. Components for standalone devices live in `components/trigger/` and are selected through the `trigger.device` slot. Write component parameters inside the slot object. To switch devices, replace the slot with a new component name or an object with the new `name`, removing the old overrides. See [Command-Line Interface (`raser`)](../cli.md) for common run parameters and [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md) for configuration and scanning.

### Files Read and Written

- **Read: `digitizer.h5` in the `digitizer` node** (`digitizer.<position>.h5` in multi-position experiments): Digital waveforms (for a real digitizer the quantized codes `code` together with `sampling_period`, `lsb_V`, `offset_V`, `bits`, etc., for an ideal digitizer the voltage `voltage` together with `sampling_period`, told apart by the attribute `ideal`), written by the [Digitization Stage (`stages/digitizer`)](digitizer.md), read-only for this stage.
- **Write: `nodes/trigger/<node_id>/trigger.h5`** (`trigger.<position>.h5` under the single shared `trigger` node for a standalone trigger device in multi-position experiments, or under each position's own node when each oscilloscope triggers independently): List of recorded events containing the dimensionless `int64` dataset `event` of shape `(recorded,)`, storing the event IDs that pass the trigger condition, the `float64` dataset `trigger_time` ($\text{s}$) of the same shape, storing the trigger times, and the attribute `events_seen`, giving the total number of events in `digitizer.h5`; the trigger of the oscilloscope writes the attributes `mode` (`"edge"`, `"pattern"` or `"all"`) and `source` (the source channel of an edge trigger, an empty string in the other modes); an edge trigger also writes the attributes `slope` and `level_V` ($\text{V}$), the slope and level used, and `slope_from` (`"config"` or `"pulse_edge"`) and `level_from` (`"config"`, `"waveforms"`, or `"none"`), where they come from, with `level_V` NaN for `"none"`; a standalone trigger device also writes datasets `seen_event`, `slot_event`, and `coincidence_event` (`int64`) and attributes `mode = "coincidence"`, `require`, `slope`, `level_V`, `coincidence_window_s`, `cable_delay_s`, and `slots`; downstream [Event Reconstruction Stage (`stages/reconstruction`)](reconstruction.md) uses it to read the digital waveforms of those events from `digitizer.h5`.
- **Write: this stage's plots and `nodes/trigger/<node_id>/node.json`**: The node also contains this stage's plots and `node.json`, recording this stage's inputs, code version, and run status. `trigger` uses node version `2` for three-significant-figure automatic edge and coincidence levels. Version `1` used the earlier automatic levels. Files of version `0` have no `mode` or `source` and are recalculated. A partially written node carries the `.part` suffix and is renamed to its final name only after writing finishes.
- After a complete run, use `trigger/` or, for a scan, `points/<point>/trigger/`. Only multiple jobs add job-number subdirectories. Stopping at this stage leaves the published view unchanged.
