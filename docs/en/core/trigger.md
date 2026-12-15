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

When the level of an edge trigger (or of a `coincidence` slot with `level_V` `null`) is left empty, it is set once from the pre-pulse samples $\hat V_j$ of the source channel across the waveform file(s) passed in: when one call is given several files of the same job, the pre-pulse samples of all those files are pooled into one shared 5σ level; how jobs are run is described in the [trigger stage](../stages/trigger.md#level-from-the-waveforms). Only samples before the pulse are used: `sampling_period` apart from the start of the record, `pre_window` less 1 ns long, so the last 1 ns next to the pulse is left out; that 1 ns is the pre-ringing of the digitizer's zero-phase brickwall bandwidth filter (and its band-limited resampling), left out for `response` `"brickwall"` and `"none"` alike:

$$b = \frac{1}{n}\sum_j \hat V_j,\qquad s = \sqrt{\frac{1}{n-1}\sum_j (\hat V_j - b)^2},\qquad L = b \mp k s \tag{4}$$

where:

- $b$: the baseline ($\text{V}$);
- $s$: the sample standard deviation of the pre-pulse samples ($\text{V}$);
- $n$: the number of pre-pulse samples pooled over the given waveform file(s), $n \ge 2$;
- $k = 5$; the minus sign for a falling edge, the plus sign for a rising edge.

On a real digitizer, the automatic 5σ level from Eq. (4) is aligned away from the baseline onto the nearest reachable ADC code-centre voltage of the active range ($\text{lsb\_V} = \text{full\_scale\_V} / 2^{\text{bits}}$, $\text{offset\_V}$) by exact comparison against the forward code-centre voltages: inside $[V_{\min}, V_{\max}]$, a falling edge takes the greatest code centre $\le$ Eq. (4) and a rising edge takes the least code centre $\ge$ Eq. (4) (exact code centres stay unchanged and 5σ noise rejection is never relaxed); inside the outer half-code within `rails_V` ($[\text{lower\_rail}, V_{\min})$ for falling or $(V_{\max}, \text{upper\_rail}]$ for rising, where no further code exists), clamping to $V_{\min}$ or $V_{\max}$ keeps the level on a reachable code centre inside `rails_V` (relaxing the threshold by at most $0.5\,\text{LSB}$); a value strictly outside `rails_V` stays unchanged for `require_representable` (which raises `ValueError` on a fixed range and records zero triggers on an unclipped automatic range). Multi-file calls sharing one `(bits, lsb_V, offset_V)` range (such as `together`) align on that common grid, whereas multi-file calls with differing ranges have no single shared grid and keep the pooled continuous 5σ level rather than picking one file's grid; an explicit `trigger.level_V` written by the user is left unchanged.

When none of the given waveform files has data on the source channel, the level stays unset (`NaN`, `level_from = "none"`) before the pre-window is examined. On a real digitizer with a waveform, fewer than two pre-pulse samples, a waveform shorter than the pre-window, a non-finite pre-pulse sample, identical pre-pulse samples (zero noise) and an $L$ beyond the double range are errors. When the range is wide and the $\text{LSB}$ is larger than the noise (for example the volt-scale $\alpha$ pulses of `hbf`), the pre-pulse samples can land on one code and the error is `the samples before the pulse have no noise (sigma = 0)`; write `trigger.level_V` then, or use `digitizer.device = "ideal"` with `trigger.mode = "all"`. An empty slope takes the `pulse_edge` of the source electrode; in multi-file calls, the source electrode name, ideal flag, and `pulse_edge` must agree across the files.

### Pass-Through (All) Trigger

`trigger.mode = "all"` records every event with at least one stored electrode and at least one electrode that is not noise-only. It skips events that store no electrode and events whose every stored electrode is a noise-only channel. There is no threshold and no crossing, so the trigger time is `NaN` rather than a fabricated instant, the file carries the attribute `mode = "all"`, and no `trigger_amplitude` figure is drawn. `source`, `slope`, `level_V`, and `channels` must all be `null`: writing one is an error. This is the mode to use on an ideal oscilloscope, which has no verified noise from which to set a 5σ level.

The 5σ level of Eq. (4) is only for a real digitizer with verified noise. An edge trigger on an ideal digitizer with `level_V` left `null` is a `ValueError`; write `trigger.level_V` or use `mode = "all"`.

### Coincidence Between Slots

A standalone trigger device computes the hit time $t_s$ for each slot: the earliest among the times at which each electrode in that slot first crosses that slot's level in its resolved direction (using the edge-trigger rule); if no electrode crosses, that slot does not hit. In `coincidence`, `slope` may be `null` (each slot uses the `pulse_edge` written by `readout` in `digitizer.<slot>.h5`), `"falling"` / `"rising"` (shared by all slots), or a dict keyed by slot name (supporting mixed polarity such as negative-pulse `ref` and positive-pulse `dut`, with each entry `"falling"`, `"rising"`, or `null`); `level_V` may be `null` (each slot sets its own 5σ level by Eq. (4) from its own pre-pulse samples and resolved `slope`), a scalar number, or a dict keyed by slot name (each entry a number or `null`); a slot whose `level_V` is `null` and has no waveform in the job has its level unset and does not hit. With a coincidence window $W$, the trigger time is

$$t_{\text{trig}} = \min\Bigl\{\, t \in \{t_s\} \;:\; E\bigl(\{\, s : t - W \le t_s \le t \,\}\bigr)\ \text{is true} \Bigr\} \tag{3}$$

where $E(\cdot)$ is the value of the logic expression when the given slots are treated as hits and the rest as misses; when no time window is applied, $W = \infty$. Times and the window are compared in double precision, and a hit whose $t - t_s$ exceeds $W$ by not more than $10^{-9}\,W$ counts as inside the window, so a hit exactly one window behind stays inside. Events for which Eq. (3) has no solution are not recorded. See [trigger components](../components/trigger.md#coincidence-conditions) for how the logic expression is written.

## Algorithm

1. **Read**: Digital waveform files and trigger conditions. An error is raised if a channel of the trigger conditions lies beyond `electrodes`. An empty slope of an edge trigger takes the `pulse_edge` of the source electrode, and an empty level is set by Eq. (4); in `coincidence`, `null` or per-slot dict entries of `slope` and `level_V` resolve from each slot's own `pulse_edge` and pre-pulse samples. When `range_from = "config"` or a sample clips on the rail in that polarity direction (see [digitizer](digitizer.md#range-from-the-waveforms)), a level (written or set by Eq. (4)) outside `rails_V` (see [digitizer](digitizer.md)) is an error naming the slot, the given value, and the interval; when `range_from = "waveforms"` and no sample clips on the rail in that polarity direction, waveforms that do not reach the configured level record 0 triggers without raising an error.
2. **Event-by-event evaluation**: For an oscilloscope's trigger condition: if any channel used has no digital waveform in that event, the event is not recorded; otherwise take the voltage of those channels (a real digitizer's codes converted back, an ideal digitizer's stored voltage as is) and find the trigger time by edge or pattern, and if none is found, do not record the event. In the pass-through mode, record every event with a stored non-noise-only electrode and write its trigger time as `NaN`. For a standalone trigger device: find the hit time of each slot from its digital waveforms and evaluate Eq. (3) for the trigger time; slots with no digital waveform in that event do not hit, and a slot with no digital waveform file at all (upstream left no waveforms at that position) hits in no event.
3. **Output**: Pass the event IDs and trigger times of recorded events to the trigger stage to write into `trigger.h5`.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring.
- `conditions.py`: `TriggerConditions`, constructed from `mode`, `source`, `slope`, `level_V`, and `channels` of the `trigger` section, where `slope` and `level_V` of an edge trigger may be empty; raises an error on missing keys, extra keys, or invalid values.
- `level.py`: Eq. (4); the number of pre-pulse samples is given by `samples_before_pulse` in `bandwidth.py` of `core/digitizer`.
- `coincidence.py`: parsing and evaluation of logic expressions, Eq. (3), and resolution of `null` and per-slot dict entries for `slope` and `level_V`.
- `crossing.py`: Eq. (1) and partitioning by level.
- `job.py`: `write_triggered` (the scope's trigger: first sets an empty slope and level, then evaluates the edge or Eq. (2), and returns the slope and level used, where they come from and the `pulse_edge` of the source electrode) and `write_coincidence` (standalone trigger device: resolves `null` or per-slot `slope` and `level_V`, then evaluates Eq. (3) over the files of all slots at once), a single job from digital waveform files to `trigger.h5`.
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
| Attribute | `mode` | string | None | `"edge"`, `"pattern"` or `"all"` for the trigger of the oscilloscope; `"coincidence"` for a standalone trigger device |
| Attribute | `source` | string | None | The source channel of an edge trigger, an empty string in the other oscilloscope modes; written by the trigger of the oscilloscope |
| Attribute | `slope` | string | None | Slope used by an edge trigger or a standalone trigger device; not written for pattern or all |
| Attribute | `level_V` | float | $\text{V}$ | Level used by an edge trigger or by this slot of a standalone trigger device, NaN when unset |
| Attribute | `slope_from` | string | None | `"config"` or `"pulse_edge"`; written only for an edge trigger |
| Attribute | `level_from` | string | None | `"config"`, `"waveforms"`, or `"none"` when there is no waveform; written only for an edge trigger |
| Attribute | `require` | string | None | Coincidence logic expression of a standalone trigger device; written only for a standalone trigger device |
| Attribute | `coincidence_window_s` | float | $\text{s}$ | Coincidence timing window of a standalone trigger device, NaN when unset; written only for a standalone trigger device |
| Attribute | `slots` | string array | None | All slot names covered by a standalone trigger device; written only for a standalone trigger device |
| Dataset | `event` | `(recorded,)`, `int64` | none | Event IDs of recorded events |
| Dataset | `trigger_time` | `(recorded,)`, `float64` | $\text{s}$ | Trigger times of recorded events |
| Dataset | `seen_event` | `(events_seen,)`, `int64` | none | All event IDs seen before triggering; written only for a standalone trigger device |
| Dataset | `slot_event` | `(slot_hits,)`, `int64` | none | Event IDs passing this slot's single-slot trigger; written only for a standalone trigger device |
| Dataset | `coincidence_event` | `(coinc,)`, `int64` | none | Event IDs passing all-slot coincidence within the coincidence window; written only for a standalone trigger device |

Downstream stages read the digital waveforms of recorded events from `digitizer.h5` by `event`.

### Plot Output

`trigger_amplitude`: one per node (not drawn in the `all` mode, nor when no event of the node holds a waveform of a channel used by triggering), with one panel for each channel used by triggering (each slot for a standalone trigger device). The horizontal axis is the amplitude ($\text{mV}$): the extreme of that channel's converted-back voltage toward the trigger direction (the minimum for a falling edge or `"low"`, the maximum for a rising edge or `"high"`; for a slot, the one among its electrodes farthest toward the trigger direction), with one histogram each for recorded and discarded events and the trigger level drawn as a black dashed line (a slot whose level is unset, one with no file or no waveform, gets no line, and the bins use the finite values only); the two histograms share one set of bins, and the count axis is titled `Events`, logarithmic when the bin counts of the two differ widely and otherwise linear with integer ticks only. See [Figures](../supports/figures.md) for style, file names, and locations.
