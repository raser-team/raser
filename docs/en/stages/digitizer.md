# Digitization Stage (`stages/digitizer`)

`digitizer` is the 5th stage of the simulation chain, positioned after the [Electronics Readout Stage (`stages/readout`)](readout.md) and before the [Trigger Stage (`stages/trigger`)](trigger.md), with the command `raser digitizer` (short alias `raser digi`). It reads the amplified waveforms in the `readout` node, the `digitizer` section of `config.json`, and the [Digitizer Components (`components/digitizer`)](../components/digitizer.md) selected in the `digitizer` section—that is, the configuration of an oscilloscope or digitizer board. It passes each electrode's waveform sequentially through the device's analog bandwidth, sampling, and quantization to produce the full-length digital waveform for each event, delegating computation to [Digitizer (`core/digitizer`)](../core/digitizer.md). The digital waveforms are written into this stage's node `nodes/digitizer/<node_id>/`, pointed to by the view `points/latest/<point>/digitizer/<job>`, and handed off to `trigger`. Everything in a real instrument belonging to analog bandwidth, sampling, and quantization belongs here.

## Behavior

### Running Up to Digitization

`raser digitizer` runs up to `digitizer` on the experiment in the current folder or at the given path, automatically computing any missing upstream stages:

```bash
raser digitizer [path]
raser digi [path]
```

Omitting the path uses the current folder; providing a path accepts either a relative or an absolute path. Upstream `field`, `deposit`, `current`, and `readout` nodes with matching fingerprints are reused regardless of which point or run produced them; missing ones are computed first in chain order. `digitizer` nodes are likewise reused by fingerprint. When the code version differs from the one recorded in the node, only a notice is printed and the result is still reused. See [Slices and Reruns](../lifecycle/slices.md) for nodes, the parameter table, and reuse.

### Switching Devices and Changing Panel Settings

`device` in the `digitizer` section selects an instrument whose fixed parameters come from its component file. To expand the full scale from `0.04 V` to `0.08 V`, change `full_scale_V` to `0.08` in the `digitizer` section of `config.json`, then run:

```bash
raser digi
```

Because this modifies a setting used by `digitizer`, a new `digitizer` node is produced, while `readout` and earlier nodes keep unchanged fingerprints and are reused as usual. The `digitizer` section holds non-scannable analysis parameters. To use another value, edit `config.json` and run again with the same `--seed` to reuse measured events and rerun only `digitizer` and later stages (see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md)).

### Full Scale by Slot

In a multi-position experiment, `digitizer.full_scale_V` sets the common full scale. To override it for a slot, write `"<slot>.full_scale_V"` in the `digitizer` section of `config.json`, using the name from the experiment's device-slot table. For example, `"tracker.full_scale_V": 0.08` in `pimg` applies to every digitized plane in the `tracker` slot. All slots share `offset_V`. Each digitizer slice reads the override of its position's slot for quantization and its node fingerprint.

In multi-position experiments, workflow construction reports the conflicting key when a digitized slot shares its name with the `digitizer` section or one of its common keys.

### Leaving the Range Unset

In a multi-position experiment, a slot with `digitizer.<slot>.full_scale_V` quantizes the positions of that slot with it and leaves no range unset. When both `digitizer.full_scale_V` and `digitizer.offset_V` are `null`, the command-line pipeline calls `digitized` per job, setting the range once from the sampled values of all events in that node (one job, one position) so each job of a scan point sets its own `lsb_V` and `offset_V`; when the point-level entry points `digitized_point` (or `resolve_point_range`) are called directly, one shared range is set from all events of all jobs of the scan point and every job writes the same `lsb_V` and `offset_V` (point-level entry points are not yet wired into the per-job CLI scheduler). Every event with an electrode is first sampled with the same arguments and seeds as the main loop, taking the maximum $M_i$ and minimum $m_i$ over its electrodes. The Tukey far fences keep the few outlying events from stretching the range, with $M$, $m$ the sets of the $M_i$, $m_i$ and the quartiles from `np.percentile(..., [25, 75])`:

$$Q_1, Q_3 = \operatorname{percentile}(M, [25, 75]),\qquad \text{upper} = \max\{M_i : M_i \le Q_3 + 3(Q_3 - Q_1)\}$$

$$Q_1', Q_3' = \operatorname{percentile}(m, [25, 75]),\qquad \text{lower} = \min\{m_i : m_i \ge Q_1' - 3(Q_3' - Q_1')\}$$

The full scale and centre are $V_{\text{FS}} = (\text{upper} - \text{lower})\,2^N/(2^N - 1)$ and $V_{\text{off}} = (\text{upper} + \text{lower})/2$: `upper` falls inside the top code and `lower` inside code 0, the extra code of margin keeping neither clipped. One line is printed once the range is set: the per-job path prints `<path of digitizer.h5>: range from the waveforms: <lower> V to <upper> V; <n> of <N> events go beyond it`, while `digitized_point` prints `the scan point: range from the waveforms: <lower> V to <upper> V; <n> of <N> events go beyond it`, where $n$ counts the events with $M_i > \text{upper}$ or $m_i < \text{lower}$ and $N$ is the number of events the range was set from. The printed $n$ is written as the attribute `range_beyond`. Sample points whose ADC codes exceed the end codes are clipped, and `clipped` stores the number of clipped samples per electrode. The attribute `range_from` of the digital waveform file records where the range came from: `"waveforms"` when the waveforms set it, `"config"` when it is given in `config.json`, and `"none"` when there is no waveform and the range stays unset. Downstream reads volts through each file's own `lsb_V` and `offset_V` (trigger and reconstruction convert with the attributes of the file they read), so the codes of different jobs are never compared directly. One of the two keys `null` and the other a number is an error. Flat waveforms (`upper` equals `lower`), a span too narrow for the floating point to put `upper` and `lower` in the top code and code 0, non-finite maxima or minima, a minimum above its maximum, and an event with fewer than 2 sampling points are errors; the narrow-span message asks for the range in `digitizer.full_scale_V` and `digitizer.offset_V`. When there is no event with an electrode, the file is written as usual with every event empty, `lsb_V` and `offset_V` as NaN, `range_from` as `"none"`, and one line printed: `<path of digitizer.h5>: no waveform, the range stays unset` on the per-job path (`the scan point has no waveform, the range stays unset` in `digitized_point`).

### Ideal Oscilloscope

Selecting the [digitizer component](../components/digitizer.md) `ideal` gives a baseline without instrument artefacts. Choose `"device": "ideal"`, keep both `full_scale_V` and `offset_V` `null`, and leave `sampling_rate_GSps` `null` to pass the `readout` bins through unchanged, or write a positive rate to resample them without a bandwidth limit, jitter, or clock phase. Nothing is clipped or quantized; the file stores `voltage` (`float64`) instead of `code` and carries `range_from = "ideal"`. The trigger stage reads either layout, and `trigger.mode = "all"` is the natural partner because the 5σ automatic level is refused on an ideal digitizer. The prints of the unset range do not appear: an ideal digitizer has no finite range to set.

### Full-Waveform Digitization per Event

`digitizer` samples and quantizes the full waveform of every event, writing all events from the `readout` node into the digital waveform file. The record window is the length of the upstream waveform; the oscilloscope sets only the sampling rate. Points exceeding the full-scale range are clipped to the maximum or minimum code, and the number of clipped points per electrode is recorded in the file.

### Noise-Only Channels

Two kinds of channels bypass `current` and `readout`, with `digitizer` directly drawing noise at the sampling points from that channel's electronics noise spectrum and quantizing it to obtain its digital waveform: one is channels not in the trigger condition whose deposited energy is below the user-specified energy cut; the other is slots in multi-position experiments that are not hit in that event (it has no deposit step, or its deposited energy is below the lower bound `deposit.<slot>.edep_min` of the slot, `deposit.edep_min` where that is not set), regardless of whether the slot is in the trigger condition (a slot in the trigger condition still has this noise-only waveform evaluated against the threshold, so noise-induced false triggers arise naturally). The former are channels that take no part in the trigger; the latter is a whole slot that is not hit, whose signal the user chooses not to compute by the lower bound in energy. The former is decided upstream before `current`, while the latter is decided by this stage from the `detector` and `e` columns of `deposit.h5` and the lower bound in energy, and `current` and `readout` skip that event of the slot by the same rule, and `digitizer` processes the given list; the noise spectrum is a shared experiment asset, computed once per device, bias, and amplifier chain. See [Digitizer (`core/digitizer`)](../core/digitizer.md#noise-only-channels) for the equations and decision function.

## Rules

### Execution Flow

1. **Read inputs**: Read the waveform file from the `readout` node, the settings of the `digitizer` section (the sampling rate, full scale, and range center are here too), and the digitizer component specified by `digitizer.device`. Components are looked up by name: components inside the project folder take precedence, falling back to the component library if not found.
2. **Grouping and phase**: All channels of one instrument share a single sampling clock. When the number of channels in the `readout.h5` attribute `electrodes` exceeds the component's `channels`, channels are grouped in order of `electrodes` by `channels` per group, with one instrument of the same model per group and an independently drawn clock phase for each instrument.
3. **Bandwidth and sampling**: Limit bandwidth according to the component's `response` (`"brickwall"` or `"none"`), and evaluate the voltage ($\text{V}$) via band-limited interpolation at sampling instants $t_k = t_0 + \varphi + k\,T_s + \delta_k$: $t_0$ is the event's `t0` in `readout.h5` ($\text{s}$), $T_s = 10^{-9}/$`digitizer.sampling_rate_GSps` ($\text{s}$), $\varphi$ is uniformly distributed on $[0, T_s)$, and $\delta_k$ is Gaussian aperture jitter with RMS `aperture_jitter_ps` ($\text{ps}$). Take $\lfloor n_{\text{bin}}\,\Delta t / T_s \rfloor$ samples per electrode ($n_{\text{bin}}$ and $\Delta t$ are the bin count and bin width of the event's `readout` waveform). See [Digitizer (`core/digitizer`)](../core/digitizer.md) for the equations.
4. **Quantization**: $\text{LSB} = $`digitizer.full_scale_V`$/2^N$ ($\text{V}$, or the `digitizer.<slot>.full_scale_V` of the position's slot in a multi-position experiment), where $N$ is the component's `bits`; code $= \lfloor(V - $`digitizer.offset_V`$)/\text{LSB}\rfloor + 2^{N-1}$, clipped to $[0,\ 2^N - 1]$. The number of clipped points is recorded individually for each electrode.
5. **Noise-only channels**: Channels listed as noise-only for that event draw noise at the sampling points from their noise spectrum assets and then quantize it; the sample count and clock phase are the same as for the other channels in the event. In multi-position experiments, when a slot is not hit in an event recorded by `deposit`, all electrodes of that slot are listed as noise-only channels with the same sample count and clock phase as the other slots in that event.
6. **Write outputs**: Write the digital waveform file `digitizer.h5` and this stage's plots into the `digitizer` node (in multi-position experiments, each position's `digitizer.<position>.h5` contains all events recorded by `deposit`, with electrodes of events in which the slot is not hit marked `noise_only`). Two plot types are produced: one `samples_<event>` for each of the first `digitizer.plots` events that store waveforms (the bandwidth-filtered analog waveform overlaid with the digitized samples), and, for a real digitizer, one `codes` per node (a histogram of codes; an ideal digitizer has no codes and draws only `samples_<event>`); neither is drawn when `digitizer.plots` is `0`.

### Seed

Random quantities in sampling (clock phase $\varphi$ and aperture jitter) and the noise of noise-only channels are drawn using `digitizer`'s own seed. This positive 31-bit integer derives from the master seed, job index, scanned parameters read by this slice or its upstream slices, and the slice name (see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md#seeds)). This seed enters the node fingerprint and is derived independently of the `readout` seed for NGspice noise.

### Node Fingerprint

The fingerprint of this stage's node is composed of the setting values in the `digitizer` section (including `sampling_rate_GSps`, `full_scale_V`, and `offset_V`, where `null` counts as a value), the keys of the selected digitizer component, `digitizer`'s own seed, the node ID of the upstream `readout` node, and the fingerprints of the noise spectrum assets used for noise-only channels.

## Software Implementation

- `src/raser/stages/digitizer.py`: Module for this stage; reads waveforms from the `readout` node, the `digitizer` section, and the component, calls `core/digitizer` for sampling and quantization according to the flow above, and writes the digital waveform file and plots. The function `digitized(kwargs, position=None, *, slot=None)` takes the device name from `device`, the sampling rate and range center from `sampling_rate_GSps` and `offset_V`, the full scale from `slot`'s override or the common `full_scale_V`, the number of events to draw from `plots`, the seed from `seed`, and the content of the component as lifecycle hands it over (with any key overrides from `digitizer.device` in `config.json` merged in). When `digitizer.plots` is missing or `null`, the main command reports the full address before any job starts; `digitizer.sampling_rate_GSps` is nullable at the lifecycle level and is required to be positive when building settings for a real digitizer component (an ideal oscilloscope allows `null` to pass readout time bins through unchanged); when `digitizer.device` is not given or is `null`, the main command likewise reports `config.json has no digitizer.device: it names the digitizer of the experiment` first. In multi-position experiments there is one slice per position; when upstream left no `readout.<position>.h5` at a position, the slice writes no file and records 0 events. The list of noise-only channels is not connected yet: for now no event has noise-only channels.
- `src/raser/core/digitizer/`: Bandwidth filtering, sampling, and quantization computations; see [Digitizer (`core/digitizer`)](../core/digitizer.md).

## Interface

### Settings

The `digitizer` section of `config.json` has five common keys. Multi-position experiments also accept full-scale overrides for individual slots. "Value in example" shows the value written in `examples/HPK-Si-PiN/signal/config.json`. An omitted slot override inherits the common value, and omitted common range keys are treated as `null`. When a slot's effective full scale and the common range center are both `null`, the waveforms set the range as described above. The ideal oscilloscope also allows `sampling_rate_GSps` to be omitted (`null` pass-through). For other required keys, an omitted key raises an error identifying the missing `section.key`.

| Section.Key | Value in example | When omitted | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `digitizer.device` | `"MXR608A"` | Required | None | Selected digitizer component name, corresponding to `components/digitizer/<component_name>.json`; may also be written as an object with `name`, where the remaining keys override the same-named keys in the component file |
| `digitizer.sampling_rate_GSps` | `16` | Required for real components, `null` for `ideal` | $\text{GS/s}$ | Sampling rate; required and at most the component's `max_sampling_rate_GSps` for a real digitizer, optional (`null` pass-through) for the ideal oscilloscope |
| `digitizer.full_scale_V` | `0.04` | `null` | $\text{V}$ | Common full scale for all slots, may be `null` |
| `digitizer.<slot>.full_scale_V` | — | Inherits the common value | $\text{V}$ | Full scale for all digitized positions of the device slot in a multi-position experiment, may be `null` |
| `digitizer.offset_V` | `-0.01` | `null` | $\text{V}$ | Job-level range center, may be `null` |
| `digitizer.plots` | `100` (`0` in the `timeres`, `bmos`, and `cflm` examples) | Required | Events | Upper limit on the number of events per job for which `samples_<event>` is drawn |

Fixed instrument parameters come from the component file. To override them in `config.json`, write `digitizer.device` as an object with `name`, for example `{"name": "MXR608A", "bits": 12}`, to represent a hypothetical instrument. Write the sampling rate, full scale, and range center directly in the `digitizer` section. Replacing the slot with another component string (`"device": "<component_name>"`) switches the entire slot to that component file and drops any previously overridden keys; to override keys on the new instrument, write the object form `{"name": "<component_name>", ...}`. See [Digitizer Components](../components/digitizer.md#key-meanings) for the name, unit, and meaning of each key. Write the oscilloscope's trigger conditions in the `trigger` section (see [the settings of the trigger stage](trigger.md#settings)). Common run parameters are documented in [Command-Line Interface (`raser`)](../cli.md), and configuration sections and scanning in [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md).

### Files Read and Written

- **Read: `readout.h5` in the `readout` node** (`readout.<position>.h5` inside the same node in multi-position experiments): Amplified waveforms written by the [Electronics Readout Stage (`stages/readout`)](readout.md), read-only for this stage.
- **Read: `deposit.h5` in the `deposit` node (multi-position experiments), noise-only channel list, and noise spectrum assets**: In multi-position experiments, which slots are not hit in each event is determined from the `detector` and `e` columns of `deposit.h5` and the lower bound in energy; remaining noise-only channel indices are supplied by upstream; the noise spectrum of each output is computed by `readout` and stored as an asset, read-only for this stage.
- **Write: `nodes/digitizer/<node_id>/digitizer.h5`** (`digitizer.<position>.h5` inside the same node in multi-position experiments): Digital waveform file, following the sparse storage layout of `readout.h5` and storing the electrodes whose waveforms were stored in `readout.h5` and the noise-only channels; in multi-position experiments, each position's `digitizer.<position>.h5` contains all events recorded by `deposit`, with electrodes of events in which the slot is not hit marked `noise_only`.

  | Kind | Name | Shape and type | Unit | Meaning |
  | --- | --- | --- | --- | --- |
  | Attribute (`attrs`) | `electrodes` | `(outputs,)`, variable-length string array | None | Readout channel names, copied verbatim from `readout.h5` |
  | Attribute (`attrs`) | `sampling_period` | scalar, `float64` | $\text{s}$ | Sampling period $T_s$ |
  | Attribute (`attrs`) | `lsb_V` | scalar, `float64` | $\text{V}$ | Voltage per step (LSB); NaN for an ideal digitizer |
  | Attribute (`attrs`) | `offset_V` | scalar, `float64` | $\text{V}$ | Range center; NaN for an ideal digitizer |
  | Attribute (`attrs`) | `range_from` | scalar, string | None | Where the range came from, `"config"`, `"waveforms"`, `"ideal"` or `"none"` (older sparse files lacking both `range_from` and `range_beyond` with complete, valid core attributes are read as `"config"`) |
  | Attribute (`attrs`) | `ideal` | scalar, boolean | None | Whether the file was written by the ideal oscilloscope, without codes |
  | Attribute (`attrs`) | `range_beyond` | scalar, integer | events | Events with sampled extrema outside `lower` or `upper` when the waveforms set the range; 0 when `range_from` is `"config"`, `"ideal"` or `"none"` (read as `0` for those older sparse files) |
  | Attribute (`attrs`) | `bits` | scalar, integer | bits | ADC resolution $N$; 0 for an ideal digitizer |
  | Attribute (`attrs`) | `channels` | scalar, integer | count | Number of channels per unit; 0 for an ideal digitizer |
  | Attribute (`attrs`) | `pulse_edge` | `(outputs,)`, variable-length string array | None | Pulse edge direction matching `electrodes` one-to-one, copied verbatim from `readout.h5` |
  | Attribute (`attrs`) | `pre_window` | scalar, `float64` | $\text{s}$ | Pre-window length, copied verbatim from `readout.h5` |
  | Attribute (`attrs`) | `device` | scalar, string | None | Name of the digitizer component used |
  | Dataset (`datasets`) | `event` | `(events,)`, `int64` | None | Event ID |
  | Dataset (`datasets`) | `count` | `(events,)`, `int64` | samples | Number of sample points per electrode for the event |
  | Dataset (`datasets`) | `stored` | `(events,)`, `int64` | electrodes | Number of electrodes with stored digital waveforms in the event |
  | Dataset (`datasets`) | `index` | `(sum(stored),)`, `int64` | None | 0-based indices of stored electrodes in `electrodes`, partitioned by `stored` per event |
  | Dataset (`datasets`) | `t0` | `(sum(stored),)`, `float64` | $\text{s}$ | Timestamp of the first sample point for this electrode ($t_0 + \varphi$), including the clock phase of its instrument, partitioned by `stored` per event; electrodes on the same instrument share the same value |
  | Dataset (`datasets`) | `noise_only` | `(sum(stored),)`, `bool` | None | Whether this electrode is a noise-only channel |
  | Dataset (`datasets`) | `clipped` | `(sum(stored),)`, `int64` | samples | Number of points on this electrode clipped to the maximum or minimum code |
  | Dataset (`datasets`) | `code` | `(sum(stored * count),)`, `int16` | None | Codes flattened across events and stored electrodes, with `count` points per stored electrode of an event; a real digitizer only |
  | Dataset (`datasets`) | `voltage` | `(sum(stored * count),)`, `float64` | $\text{V}$ | Stored voltages flattened as `code`; an ideal digitizer only, with the attribute `ideal` true |

  Converting codes back to voltage: $V = (\texttt{code} - 2^{N-1} + 0.5)\cdot\texttt{lsb\_V} + \texttt{offset\_V}$ (in $\text{V}$), where $N$ is the attribute `bits`; for each electrode with a stored waveform, the nominal time of the $k$-th sample (0-based) is that electrode's `t0` $+ k\cdot$`sampling_period` (in $\text{s}$). For the $i$-th event (0-based), its codes start at the sum of `stored * count` over the preceding $i$ events in `code`, containing `count` points for each electrode listed in that event's `index` slice.
- **Write: plots of this stage**: `samples_<event>` and `codes` (`codes` for a real digitizer only), stored in `plots/` of this stage's node; see [Figures](../supports/figures.md) for style.
- **Write: `nodes/digitizer/<node_id>/node.json`**: Records the inputs of this stage, code version, and run status. A partially written node carries the `.part` suffix and is renamed to its final name only after writing finishes.
- **Write: `points/<generation>/points.json` and `points/<generation>/<point>/digitizer/<job>` of this generation**: The parameter table records the `digitizer` node ID used by each point; the view symlink points to `../../../../nodes/digitizer/<node_id>`. A command that runs up to this stage does not publish the generation; after a run of the whole chain is published, the same content is seen via `points/latest/`.
