# Trigger (`core/trigger`)

`src/raser/core/trigger/` is the underlying module of the [trigger stage (`stages/trigger`)](../stages/trigger.md). It takes the digital waveforms written by [digitizer (`core/digitizer`)](digitizer.md), decides event by event whether to record each event according to the trigger conditions, and gives the trigger time of recorded events. The trigger condition of the oscilloscope itself is written in the `trigger` section of `config.json` ([settings of the trigger stage](../stages/trigger.md#settings)), and the coincidence condition of a standalone trigger device in its component ([trigger components](../components/trigger.md#coincidence-conditions)).

## Physics

### Level Crossing

A channel's codes are converted back to voltage $\hat V_k$ via Eq. (5) of [digitizer](digitizer.md#quantization), with sample $k$ at time $t_k$ (that electrode's `t0` $+ k\cdot$`sampling_period`). Interpolating linearly between adjacent samples, the time at which the voltage equals level $L$ is:

$$t_{\text{x}} = t_{k-1} + \frac{L - \hat V_{k-1}}{\hat V_k - \hat V_{k-1}}\,(t_k - t_{k-1}) \tag{1}$$

By these times, a channel's record is partitioned into intervals below $L$ and above $L$.

### Edge Trigger

Triggers the first time the source channel crosses the level in the specified direction: $\hat V_{k-1} > L \ge \hat V_k$ for a falling edge, and $\hat V_{k-1} < L \le \hat V_k$ for a rising edge ($k \ge 1$). The trigger time is the crossing time given by Eq. (1). When the first sample of the record is already on the opposite side of the level, the waveform must first return to this side before a subsequent crossing counts.

### Pattern Trigger

In a pattern, each channel has its own level and state (below or above the level). The intervals during which all channels are simultaneously in their respective states form the intersection of the corresponding intervals of each channel; the start of the first interval in the intersection is the trigger time: "Below" and "above" are strict inequalities: an instant at which the voltage equals the level is a boundary between two intervals.

$$t_{\text{trig}} = \min\Bigl\{\, t \;:\; t \in \bigcap_{s} I_s \Bigr\},\qquad t > t_{\text{first}} \tag{2}$$

where:

- $I_s$: intervals during which channel $s$ is in its specified state (partitioned by the crossing times of Eq. (1) and the samples that equal the level);
- $t_{\text{first}}$: the latest of the first-sample times across the channels.

If the pattern already holds at the start of the record, it must first cease to hold and then hold again to trigger. Channels may belong to different instruments, with times evaluated from each channel's own `t0`.

### Level from the Waveforms

When the level of an edge trigger is left empty, it is set once from the pre-pulse samples $\hat V_j$ of the source channel across the waveform file(s) passed in: the per-job entry `write_triggered` sets a level from that job's waveforms, while for point-level calls, `triggered_point` / `resolve_point_edge` in `stages/trigger.py` first call `edge_from_digitized_files` to pool the pre-pulse samples over all jobs of a scan point into one shared level and then pass `resolved_edge` to each job's `write_triggered`. Only samples before the pulse are used: `sampling_period` apart, `pre_window` long, less the 1 ns pre-ringing of the digitizer's zero-phase brickwall bandwidth filter (and its band-limited resampling):

$$b = \frac{1}{n}\sum_j \hat V_j,\qquad s = \sqrt{\frac{1}{n-1}\sum_j (\hat V_j - b)^2},\qquad L = b \mp k s \tag{4}$$

where:

- $b$: the baseline ($\text{V}$);
- $s$: the sample standard deviation of the pre-pulse samples ($\text{V}$);
- $n$: the number of pre-pulse samples pooled over the given waveform file(s), $n \ge 2$;
- $k = 5$; the minus sign for a falling edge, the plus sign for a rising edge.

When none of the given waveform files has data on the source channel, the level stays unset (`NaN`, `level_from = "none"`) before the pre-window is examined. On a real digitizer with a waveform, fewer than two pre-pulse samples, a waveform shorter than the pre-window, a non-finite pre-pulse sample, identical pre-pulse samples, an $s$ below the smallest normal double (about $2.2\times10^{-308}$ V, taken as $s = 0$), and an $L$ beyond the double range are errors; Eq. (4) is summed over the samples divided by their largest magnitude, so very large or very small samples neither overflow nor underflow. If the noise is zero, write `trigger.level_V` or use `digitizer.device = "ideal"` with `trigger.mode = "all"`. An empty slope takes the `pulse_edge` of the source electrode; in multi-file point-level calls, the source electrode pulse direction must agree across jobs at a scan point.

### Pass-Through (All) Trigger

`trigger.mode = "all"` records every event with at least one stored electrode and at least one electrode that is not noise-only. It skips events that store no electrode and events whose every stored electrode is a noise-only channel. There is no threshold and no crossing, so the trigger time is `NaN` rather than a fabricated instant, the file carries the attribute `mode = "all"`, and no `trigger_amplitude` figure is drawn. `source`, `slope`, `level_V`, and `channels` must all be `null`: writing one is an error. This is the mode to use on an ideal oscilloscope, which has no verified noise from which to set a 5σ level.

The 5σ level of Eq. (4) is only for a real digitizer with verified noise. An edge trigger on an ideal digitizer with `level_V` left `null` is a `ValueError`; write `trigger.level_V` or use `mode = "all"`.

### Coincidence Between Slots

A standalone trigger device computes the hit time $t_s$ for each slot: the earliest among the times at which each electrode in that slot first crosses the level in the specified direction (using the edge-trigger rule); if no electrode crosses, that slot does not hit. With a coincidence window $W$, the trigger time is

$$t_{\text{trig}} = \min\Bigl\{\, t \in \{t_s\} \;:\; E\bigl(\{\, s : t - W \le t_s \le t \,\}\bigr)\ \text{is true} \Bigr\} \tag{3}$$

where $E(\cdot)$ is the value of the logic expression when the given slots are treated as hits and the rest as misses; when no time window is applied, $W = \infty$. Times and the window are compared in double precision, and a hit whose $t - t_s$ exceeds $W$ by not more than $10^{-9}\,W$ counts as inside the window, so a hit exactly one window behind stays inside. Events for which Eq. (3) has no solution are not recorded. See [trigger components](../components/trigger.md#coincidence-conditions) for how the logic expression is written.

## Algorithm

1. **Read**: Digital waveform files and trigger conditions. An error is raised if a channel of the trigger conditions lies beyond `electrodes`. An empty slope of an edge trigger takes the `pulse_edge` of the source electrode, and an empty level is set by Eq. (4). A level, written or set by Eq. (4), that lies outside the voltage interval its slot's file represents (`rails_V`, see [digitizer](digitizer.md)) is an error naming the slot, the given value, and the interval: no sample survives digitization at such a level.
2. **Event-by-event evaluation**: For an oscilloscope's trigger condition: if any channel used has no digital waveform in that event, the event is not recorded; otherwise take the voltage of those channels (a real digitizer's codes converted back, an ideal digitizer's stored voltage as is) and find the trigger time by edge or pattern, and if none is found, do not record the event. In the pass-through mode, record every event with a stored non-noise-only electrode and write its trigger time as `NaN`. For a standalone trigger device: find the hit time of each slot from its digital waveforms and evaluate Eq. (3) for the trigger time; slots with no digital waveform in that event do not hit, and a slot with no digital waveform file at all (upstream left no waveforms at that position) hits in no event.
3. **Output**: Pass the event IDs and trigger times of recorded events to the trigger stage to write into `trigger.h5`.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring.
- `conditions.py`: `TriggerConditions`, constructed from `mode`, `source`, `slope`, `level_V`, and `channels` of the `trigger` section, where `slope` and `level_V` of an edge trigger may be empty; raises an error on missing keys, extra keys, or invalid values.
- `level.py`: Eq. (4).
- `coincidence.py`: parsing and evaluation of logic expressions, and Eq. (3).
- `crossing.py`: Eq. (1) and partitioning by level.
- `job.py`: `write_triggered` (the scope's trigger: first sets an empty slope and level, then evaluates the edge or Eq. (2), and returns the slope and level used, where they come from and the `pulse_edge` of the source electrode) and `write_coincidence` (standalone trigger device: Eq. (3), reading the files of all slots at once), a single job from digital waveform files to `trigger.h5`.
- `draw.py`: plots for this stage.

## Interface

### Settings

The trigger condition of the oscilloscope is the keys of the `trigger` section, given in [settings of the trigger stage](../stages/trigger.md#settings); keys for a standalone trigger device are given in [trigger components](../components/trigger.md#key-meanings).

### Input

`digitizer.h5` of the `digitizer` node (`digitizer.<position>.h5` for each position in multi-position experiments, where each position is a slot); see the "Output" section of [digitizer](digitizer.md) for the format.

### Output: `trigger.h5`

One `trigger.<position>.h5` per position in multi-position experiments.

| Category | Name | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| Attribute | `events_seen` | integer | count | Total number of events in `digitizer.h5`; for a standalone trigger device, the number of distinct event IDs occurring in the files of the slots |
| Attribute | `slope` | string | None | Slope used by an edge trigger; written only for an edge trigger |
| Attribute | `level_V` | float | $\text{V}$ | Level used by an edge trigger, NaN when unset; written only for an edge trigger |
| Attribute | `slope_from` | string | None | `"config"` or `"pulse_edge"`; written only for an edge trigger |
| Attribute | `level_from` | string | None | `"config"`, `"waveforms"`, or `"none"` when there is no waveform; written only for an edge trigger |
| Attribute | `mode` | string | None | `"all"` when the pass-through trigger recorded every valid event; not written for edge or pattern |
| Dataset | `event` | `(recorded,)`, `int64` | none | Event IDs of recorded events |
| Dataset | `trigger_time` | `(recorded,)`, `float64` | $\text{s}$ | Trigger times of recorded events |

Downstream stages read the digital waveforms of recorded events from `digitizer.h5` by `event`.

### Plot Output

`trigger_amplitude`: one per node (not drawn in the `all` mode, nor when no event of the node holds a waveform of a channel used by triggering), with one panel for each channel used by triggering (each slot for a standalone trigger device). The horizontal axis is the amplitude ($\text{mV}$): the extreme of that channel's converted-back voltage toward the trigger direction (the minimum for a falling edge or `"low"`, the maximum for a rising edge or `"high"`; for a slot, the one among its electrodes farthest toward the trigger direction), with one histogram each for recorded and discarded events and the trigger level drawn as a black dashed line; the two histograms share one set of bins, and the count axis is titled `Events`, logarithmic when the bin counts of the two differ widely and otherwise linear with integer ticks only. See [Figures](../supports/figures.md) for style, file names, and locations.
