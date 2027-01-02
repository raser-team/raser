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

A real digitizer rounds the level $L$ of Eq. (4) away from the baseline to three significant figures. Falling edges round down, $L_{\text{out}}\le L$, for example from $-0.013427$ V to $-0.0135$ V. Rising edges round up, $L_{\text{out}}\ge L$, for example from $0.013427$ V to $0.0135$ V. The direction depends on the level relative to the baseline. Zero remains zero. Multiple files use a single level rounded after pooling, even for different ranges. The level may lie between ADC code centres. The effective threshold is at least 5σ even near a rail. `require_representable` checks the rounded level. Exceeding a fixed range raises an error. Exceeding an automatic range with no clipping in the corresponding direction gives zero triggers. An explicit `trigger.level_V` stays unchanged.

The magnitude of the level $\lvert L\rvert$ determines the rounding step for three significant figures, so rounding usually has a negligible effect with an AC-coupled baseline near zero but can raise the effective threshold $\lvert L_{\text{out}}-b\rvert$ well above 5σ with a large DC offset. On a fixed range, a rounded level in the outer half-bin between an end-code centre and its rail yields zero triggers even for clipped waveforms, just like an explicit `level_V` at the same voltage.

The log, `level_V` in `trigger.h5` and the dashed line in `trigger_amplitude` use the same automatic level. Interpolating crossing times at that level can change selection near threshold and coincidences in finite time windows.

When none of the given waveform files has data on the source channel, the level stays unset (`NaN`, `level_from = "none"`) before the pre-window is examined. On a real digitizer with a waveform, fewer than two pre-pulse samples, a waveform shorter than the pre-window, a non-finite pre-pulse sample, identical pre-pulse samples (zero noise) and an $L$ beyond the double range are errors. When the range is wide and the $\text{LSB}$ is larger than the noise (for example the volt-scale $\alpha$ pulses of `hbf`), the pre-pulse samples can land on one code and the error is `the samples before the pulse have no noise (sigma = 0)`; write `trigger.level_V` then, or use `digitizer.device = "ideal"` with `trigger.mode = "all"`. An empty slope takes the `pulse_edge` of the source electrode; in multi-file calls, the source electrode name, ideal flag, and `pulse_edge` must agree across the files.

### Pass-Through (All) Trigger

`trigger.mode = "all"` records every event with at least one stored electrode and at least one electrode that is not noise-only. It skips events that store no electrode and events whose every stored electrode is a noise-only channel. There is no threshold and no crossing, so the trigger time is `NaN` rather than a fabricated instant, the file carries the attribute `mode = "all"`, and no `trigger_amplitude` figure is drawn. `source`, `slope`, `level_V`, and `channels` must all be `null`: writing one is an error. This is the mode to use on an ideal oscilloscope, which has no verified noise from which to set a 5σ level.

The 5σ level of Eq. (4) is only for a real digitizer with verified noise. An edge trigger on an ideal digitizer with `level_V` left `null` is a `ValueError`; write `trigger.level_V` or use `mode = "all"`.

### Coincidence Between Slots

A standalone trigger device computes the local hit time $t_s$ for each slot: the earliest among the times at which each electrode in that slot first crosses that slot's level in its resolved direction (using the edge-trigger rule); if no electrode crosses, that slot does not hit. In `coincidence`, `slope` may be `null` (each slot uses the `pulse_edge` written by `readout` in `digitizer.<slot>.h5`), `"falling"` / `"rising"` (shared by all slots), or a dict keyed by slot name (supporting mixed polarity such as negative-pulse `ref` and positive-pulse `dut`, with each entry `"falling"`, `"rising"`, or `null`); `level_V` may be `null` (each slot sets its own 5σ level by Eq. (4) from its own pre-pulse samples and resolved `slope`), a scalar number, or a dict keyed by slot name (each entry a number or `null`); a slot whose `level_V` is `null` and has no waveform in the job has its level unset and does not hit. The optional key `cable_delay_ns` gives each slot's trigger cable propagation delay $\tau_{\text{trig},s} \ge 0$ ($\text{ns}$): omitted or `null` sets `0` for every slot, a scalar applies to all slots, and a dict keyed by slot name sets each slot individually (each entry a non-negative finite number or `null` for `0`; the dict must hold exactly the slots). Each hitting slot arrives at the external coincidence unit at $t_s' = t_s + \tau_{\text{trig},s}$. With a coincidence window $W$, the trigger time is

$$t_{\text{trig}} = \min\Bigl\{\, t \in \{t_s'\} \;:\; E\bigl(\{\, s : t - W \le t_s' \le t \,\}\bigr)\ \text{is true} \Bigr\} \tag{3}$$

where $E(\cdot)$ is the value of the logic expression when the given slots are treated as hits and the rest as misses; when no time window is applied, $W = \infty$. Times and the window are compared in double precision, and a hit whose $t - t_s'$ exceeds $W$ by not more than $10^{-9}\,W$ counts as inside the window, so a hit exactly one window behind stays inside. Events for which Eq. (3) has no solution are not recorded. Analog cable delay before digitization is already included in the digital waveforms and is not added again here; `cable_delay_ns` only shifts arrival times in the coincidence decision (which can change which events are recorded and `trigger_time`), leaving single-slot hits (`slot_event`), digitized sample values, and downstream reconstructed times of the same event unchanged. See [trigger components](../components/trigger.md#coincidence-conditions) for how the logic expression is written.

### Conditional Triggers on Noise Windows (Discrete $1/K$)

`conditional.py` estimates the small probability that an edge trigger at a fixed level $L$ fires on a noise-only window. In exact real arithmetic, an edge of the codes through $L$ by Eq. (1) corresponds to $Z = sX$ ($s = +1$ for a rising edge, $-1$ for a falling one) crossing a nominal equivalent analog threshold $u$ ($Z \ge u$ for rising; strictly $Z > u$ for falling because the upper edge of the target code belongs to the next code, which agrees with $Z \ge u$ almost surely under a continuous non-degenerate model):

$$u = \begin{cases} V_{\text{off}} + (c - 2^{N-1})\,\text{LSB}, & \text{rising, } c = \min\{c : \hat V_c \ge L\} \\ -\bigl[V_{\text{off}} + (c + 1 - 2^{N-1})\,\text{LSB}\bigr], & \text{falling, } c = \max\{c : \hat V_c \le L\} \end{cases} \tag{5}$$

where $\hat V_c$ is the midpoint of code $c$ (Eq. (5) of [digitizer](digitizer.md#quantization)) and $c$ is found by bisection on the code midpoints (`code_level`, value for value the `code_level` of `core/analysis/pairs.py`; the trigger layer may not import the analysis layer, so it has its own copy). Both choices follow the equality of Eq. (1): a rising edge needs the previous sample $< L$ and the current one $\ge L$, a falling edge the previous sample $> L$ and the current one $\le L$. A rising edge needs $0 < c \le 2^N - 1$ and a falling edge $0 \le c < 2^N - 1$; otherwise no pair of codes can cross $L$, it never triggers, and $u$ is empty: the level is beyond the rails, lies inside the rails but outside the end-code midpoints (the outer half-bin at either end), or for a rising edge $L$ is exactly the midpoint of the lowest code and for a falling edge exactly that of the highest code (a rising edge at the highest-code midpoint and a falling edge at the lowest-code midpoint can still trigger).

Eq. (5) is the nominal boundary in real arithmetic, the same as the analysis layer. The real `quantize` clips and then subtracts, divides and takes `floor` in floats, which does not invert Eq. (5) sample by sample: next to the boundary a sample may get a code on the other side than $Z_i \ge u$ says, and a triggering window may have $K = 0$ and be missed by the conditional sampling. The sampling therefore does not use the nominal value but the exact float-predicate boundary $u_q$ of `_quantized_analog_threshold`: a bisection of at most 64 steps over the ordered float64 values for the smallest $Z$ that the real `quantize` and `to_volts` put on the trigger side (a code midpoint $\ge L$ for a rising edge, $\le L$ for a falling one). Both sides are monotone in $Z$, so $Z_i \ge u_q$ holds exactly for the samples whose code is on the trigger side, and every triggering window has $K \ge 1$. $u_q$ differs from Eq. (5) by float rounding only; the truncation, $S$ and $K$ below all use it, and `analog_threshold_V` returns it. The difference matters only where the noise is as small as the float spacing of the quantization subtraction at $-V_{\text{off}}$: with offset $-0.01\ \text{V}$, half the spacing at $0.01\ \text{V}$ is $h = 8.7 \times 10^{-19}\ \text{V}$, and with $\sigma = h$, two-sample windows and a rising edge at 0 V, the real boundary $u_q$ is near $-1\sigma$ while the nominal boundary 0 would miss about 80% of the triggers.

An edge trigger needs at least one sample with $Z_i \ge u_q$, that is $K \ge 1$, so the conditioned windows of Eq. (9) of [digitizer](digitizer.md#conditional-sampling-of-noise-only-windows-discrete-1k) are drawn at $u_q$, quantized, converted back to voltages, and tested for the edge by the real `first_crossing`; with $\mathbf{1}_m$ for a trigger of window $m$,

$$\hat P_{\text{trig}} = \frac{1}{M}\sum_{m=1}^{M} w_m \mathbf{1}_m,\qquad \widehat{\text{SE}} = \frac{s_y}{\sqrt{M}},\qquad y_m = w_m \mathbf{1}_m \tag{6}$$

with $s_y$ the sample standard deviation of the $y_m$ (NaN for $M = 1$). The entry forms Eq. (6) as $S$ times the mean and standard error of the dimensionless $\mathbf{1}_m/K_m$, avoiding premature intermediate squaring underflow at small $S$; when the final product is near or below the smallest positive double $m = 2^{-1074}$, round-to-nearest-even (applied step by step to $S$ and the dimensionless factor) may round values in $(m/2, m)$ to $m$ while values in $(0, m/2]$ or after stepwise rounding may still round to 0 (a floating-point representation limit, not a physical zero probability). The mean of $w f$ (`weighted_mean_and_se`) estimates $\mathrm{E}[f\,\mathbf{1}\{K > 0\}]$, which equals $\mathrm{E}[f]$ of free windows only for an $f$ that is zero where $K = 0$. A trigger and indicators after it, such as a trigger followed by a selected reconstruction, satisfy this (every triggering window has $K \ge 1$), so Eq. (6) is an unbiased estimate of the trigger probability of free windows; the constant $f = 1$ does not, and its weighted mean is $P(K > 0)$, not 1. The conditional mean $\mathrm{E}[f \mid \text{trigger}]$ of a quantity over triggered windows is the ratio of two such means, $\sum w f / \sum w$ (`weighted_conditional_mean`), which is consistent but not unbiased at finite sample size; the two are not interchangeable. A conditional mean over triggered windows takes the `trigger_weights`, not the `envelope_weights`; `trigger_times_s` is NaN where a window did not trigger, so keep only the triggered windows before averaging trigger times.

The entry `sample_conditional_triggered_noise` defaults to `enabled=False` and `range_from="waveforms"` and checks in this order, raising an error at the first failure: `enabled` is not `True` itself (the string `"False"`, `1` and the like are rejected); the digitizer is not a real oscilloscope whose range comes from the configuration (an ideal oscilloscope, `range_from` other than `"config"`, an empty `full_scale_V` or `offset_V`, non-finite rails or rails not bracketing `offset_V`, or an invalid response/bandwidth pair: `bandwidth_GHz` must be empty for `response = "none"` and a positive finite real number for the other known responses; see the scope in [digitizer](digitizer.md#conditional-sampling-of-noise-only-windows-discrete-1k)); `level_V` is empty (the automatic $5\sigma$ level of Eq. (4) is set from the sampled waveforms, the same circular dependency, and is not supported) or not a finite real number; `slope` is not `"rising"`/`"falling"`, `bins` is not an integer of at least 2, `period_s` is not a positive finite real number, `n_draws` is not a positive integer, `t0_s` is not a finite real number, or `frequencies_hz`/`density` contain booleans, complex numbers, timedeltas, masked entries, or invalid spectrum/response settings. Booleans and timedeltas are not taken as numbers. Full spectrum and response validation runs before the no-crossing empty-batch return; when $u_q$ is empty neither bin integration nor drawing runs and an empty batch of 0 rows is returned: codes of shape $(0, n)$, per-window arrays of length 0, probability and standard error 0, and $S$ 0.

On the $6\ \text{GHz}$ spectrum of 4638672 ($16\ \text{GS/s}$, $\sigma = 2.598\ \text{mV}$, $n = 64$) with the fixed calibration (10 bits, $\text{LSB} = 39.0625\ \mu\text{V}$, $V_{\text{off}} = -10\ \text{mV}$), a falling edge at $L = -3\sigma$ and a reconstruction amplitude threshold of $8\ \text{mV}$ (16-sample baseline, the formal `event_table`): the probability of a trigger followed by a selected reconstruction is $0.0404 \pm 0.0014$ from 20000 free windows and $0.0393 \pm 0.0007$ from 2500 conditioned ones ($z = -0.69$); no free window triggered with $K = 0$ and no quantized trigger disagreed with the analog crossing. The conditioned estimates for a rising edge at $3.5\sigma$ and falling edges at $4\sigma$ and $5\sigma$ lie within 4 standard errors of the exact discrete bounds.

## Algorithm

1. **Read**: Digital waveform files and trigger conditions. An error is raised if a channel of the trigger conditions lies beyond `electrodes`. An empty slope of an edge trigger takes the `pulse_edge` of the source electrode, and an empty level is set by Eq. (4); in `coincidence`, `null` or per-slot dict entries of `slope` and `level_V` resolve from each slot's own `pulse_edge` and pre-pulse samples. When `range_from = "config"` or a sample clips on the rail in that polarity direction (see [digitizer](digitizer.md#range-from-the-waveforms)), a level (written or set by Eq. (4)) outside `rails_V` (see [digitizer](digitizer.md)) is an error naming the slot, the given value, and the interval; when `range_from = "waveforms"` and no sample clips on the rail in that polarity direction, waveforms that do not reach the configured level record 0 triggers without raising an error.
2. **Event-by-event evaluation**: For an oscilloscope's trigger condition: if any channel used has no digital waveform in that event, the event is not recorded; otherwise take the voltage of those channels (a real digitizer's codes converted back, an ideal digitizer's stored voltage as is) and find the trigger time by edge or pattern, and if none is found, do not record the event. In the pass-through mode, record every event with a stored non-noise-only electrode and write its trigger time as `NaN`. For a standalone trigger device: find each slot's local hit time $t_s$ from its digital waveforms, add its trigger cable delay $\tau_{\text{trig},s}$ to obtain the arrival time $t_s' = t_s + \tau_{\text{trig},s}$, and evaluate Eq. (3) for the trigger time; slots with no digital waveform in that event do not hit, and a slot with no digital waveform file at all (upstream left no waveforms at that position) hits in no event.
3. **Output**: Pass the event IDs and trigger times of recorded events to the trigger stage to write into `trigger.h5`.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring.
- `conditions.py`: `TriggerConditions`, constructed from `mode`, `source`, `slope`, `level_V`, and `channels` of the `trigger` section, where `slope` and `level_V` of an edge trigger may be empty; raises an error on missing keys, extra keys, or invalid values.
- `level.py`: Eq. (4); the number of pre-pulse samples is given by `samples_before_pulse` in `bandwidth.py` of `core/digitizer`.
- `coincidence.py`: parsing and evaluation of logic expressions, Eq. (3), and resolution of `null` and per-slot dict entries for `slope`, `level_V`, and the optional `cable_delay_ns`.
- `crossing.py`: Eq. (1) and partitioning by level.
- `conditional.py`: Eqs. (5) and (6): `code_level`, the sampling boundary `_quantized_analog_threshold`, `weighted_mean_and_se`, `weighted_conditional_mean`, and the explicitly switched entry `sample_conditional_triggered_noise` (returning a frozen `ConditionalTriggerBatch`: `level_V`, `slope`, `analog_threshold_V` ($u_q$), `expected_exceedances` ($S$), `codes`, `exceedance_counts`, `envelope_weights`, `triggered`, `trigger_times_s` (NaN where not triggered), `trigger_weights`, `trigger_probability`, `trigger_probability_se`); the trigger stage does not call it by default.
- `job.py`: `write_triggered` (the scope's trigger: first sets an empty slope and level, then evaluates the edge or Eq. (2), and returns the slope and level used, where they come from and the `pulse_edge` of the source electrode), `write_coincidence` (standalone trigger device: resolves `null` or per-slot `slope`, `level_V`, and `cable_delay_ns`, adds each slot's trigger cable delay to its local crossing time, then evaluates Eq. (3) over the files of all slots at once), and `slot_hit_events(digitizer_path, settings, slot)` (sharing the exact same per-slot resolution and threshold-crossing logic with `write_coincidence` to return the set of triggered event IDs from one slot's `digitizer.<slot>.h5`, used by lazy pre-screening under standalone coincidence devices), a single job from digital waveform files to `trigger.h5`.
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
| Attribute | `cable_delay_s` | float | $\text{s}$ | Trigger cable propagation delay of this slot (`0.0` when `cable_delay_ns` is omitted or `null`); written only for a standalone trigger device |
| Attribute | `slots` | string array | None | All slot names covered by a standalone trigger device; written only for a standalone trigger device |
| Dataset | `event` | `(recorded,)`, `int64` | none | Event IDs of recorded events |
| Dataset | `trigger_time` | `(recorded,)`, `float64` | $\text{s}$ | Trigger times of recorded events |
| Dataset | `seen_event` | `(events_seen,)`, `int64` | none | All event IDs seen before triggering; written only for a standalone trigger device |
| Dataset | `slot_event` | `(slot_hits,)`, `int64` | none | Event IDs passing this slot's single-slot trigger; written only for a standalone trigger device |
| Dataset | `coincidence_event` | `(coinc,)`, `int64` | none | Event IDs passing all-slot coincidence within the coincidence window; written only for a standalone trigger device |

Downstream stages read the digital waveforms of recorded events from `digitizer.h5` by `event`.

### Plot Output

`trigger_amplitude`: one per node (not drawn in the `all` mode, nor when no event of the node holds a waveform of a channel used by triggering), with one panel for each channel used by triggering (each slot for a standalone trigger device). The horizontal axis is the amplitude ($\text{mV}$): the extreme of that channel's converted-back voltage toward the trigger direction (the minimum for a falling edge or `"low"`, the maximum for a rising edge or `"high"`; for a slot, the one among its electrodes farthest toward the trigger direction), with one histogram each for recorded and discarded events and the trigger level drawn as a black dashed line with the legend `level <level> mV` (a slot whose level is unset, one with no file or no waveform, gets no line, and the bins use the finite values only; when [analysis](../stages/analysis.md#plot-outputs) merges the jobs there can be several levels: equal ones draw one dashed line, different ones shade the band from the lowest to the highest in grey, with the legend `level <lowest> to <highest> mV`); the two histograms share one set of bins, and the count axis is titled `Events`, linear with integer ticks only. See [Figures](../supports/figures.md) for style, file names, and locations.
