# Trigger Components (`components/trigger`)

`components/trigger/` holds trigger conditions for standalone trigger instruments, describing the criteria by which a real trigger device decides which events to record. The [`trigger`](../stages/trigger.md) stage reads components from here, selects qualifying events from the digital waveforms output by [`digitizer`](../stages/digitizer.md), and passes them to [`reconstruction`](../stages/reconstruction.md); whether an event is recorded is determined by the trigger condition. The oscilloscope's own trigger uses no component: its condition is written in the `trigger` section of `config.json` (see [the settings of the trigger stage](../stages/trigger.md#settings)).

When looking up a component, the project folder's own component takes priority; if not found, it is searched by name in the component library.

## Component File

One component file describes one trigger device; its filename is the component name, selected by name via `device` in the `trigger` section of the experiment's `config.json`. Coincidence triggers requiring multiple devices to cross threshold simultaneously (such as [`timeres`](../bench/timeres.md)) also specify their coincidence conditions in the trigger component. `coincidence.json` in the library is a discriminator-plus-coincidence logic unit:

```json
{
    "level_V": -0.002,
    "slope": "falling",
    "require": "all",
    "coincidence_window_ns": null
}
```

## Key Meanings

| Key | Unit | Meaning | Value for `coincidence` |
| --- | --- | --- | --- |
| `level_V` | $\text{V}$ | Amplitude threshold. When `null`, each slot sets a 5σ level ($b \mp 5s$) from its own `pulse_edge` and pre-pulse samples and on a real digitizer rounds it away from the baseline to three significant figures (see [Trigger (`core/trigger`)](../core/trigger.md#level-from-the-waveforms)); when a number, shared by all slots; when a dict keyed by slot name (each entry a number or `null`), set per slot, e.g. `{"dut": 0.002, "ref": -0.005}`; the dict must hold exactly the slots, and a missing, an extra or an empty one is an error | `-0.002` |
| `slope` | None | Direction in which the threshold is crossed. When `null`, each slot takes the `pulse_edge` written by `readout` in its `digitizer.<slot>.h5`; when `"falling"` or `"rising"`, shared by all slots; when a dict keyed by slot name (each entry `"falling"`, `"rising"`, or `null`), set per slot to support mixed polarity such as negative-pulse `ref` and positive-pulse `dut`, e.g. `{"ref": "falling", "dut": "rising"}` | `"falling"` |
| `require` | None | Logic expression of the coincidence condition | `"all"` |
| `coincidence_window_ns` | $\text{ns}$ | Coincidence window, $\ge 0$; `null` for no time constraint | `null` |
| `cable_delay_ns` | $\text{ns}$ | Optional key: trigger cable propagation delay, $\ge 0$. Omitted or `null` sets `0` for all slots; a number is shared by all slots; a dict keyed by slot name sets each slot individually (each entry a non-negative finite number or `null` for `0`), e.g. `{"ref": 5.05, "dut": 0}`; the dict must hold exactly the slots, and missing or extra slot keys or an empty dict is an error | omitted (defaults to `0`) |

### Coincidence Conditions

- **Slots and hits**: Operands of the logic expression are slot names from the experiment's device table (composed of letters, digits, `_`, and `-`). A slot hits when the waveform on any of its electrodes crosses its resolved `level_V` along its resolved `slope` (`null` resolves from that slot's `pulse_edge` and its own pre-pulse samples; a slot with `level_V` `null` and no waveform in the job has its level unset and does not hit); the hit time is the earliest of those crossing times. See [Trigger (`core/trigger`)](../core/trigger.md#level-crossing) for crossing evaluation and timing.
- **Logic expression**: Slot names are combined with `AND`, `OR`, and parentheses, e.g. `"dut AND (ref1 OR ref2)"`, or may name only a subset of slots (such as `"ref"` to open the window on the reference slot alone). `AND` binds tighter than `OR`. `"all"` is shorthand for all slots joined with `AND`, and `"any"` is shorthand for all slots joined with `OR`. An error is raised if the expression contains a slot name absent from the device table; slots absent from the expression do not take part in the trigger decision, and their full windows are read out with the same recorded events.
- **Time window and trigger cable delay**: Each slot's local hit time $t_s$ is shifted by its `cable_delay_ns` propagation delay $\tau_{\text{trig},s}$ (`0` when omitted or `null`) to give its arrival time $t_s' = t_s + \tau_{\text{trig},s}$ at the external coincidence unit. When `coincidence_window_ns` is $W$, only slots whose arrival times fall within the same interval of width $W$ are counted together: the event is recorded only if there exists a time $t$ such that the slots with arrival times in $[t - W,\ t]$ satisfy the logic expression, and the trigger time is the earliest such $t$. When `null`, all hitting slots are counted together, and the trigger time is the earliest arrival time at which the logic expression holds. Analog cable delay is already included in the digital waveforms and is not added again here; `cable_delay_ns` can change which events pass coincidence, while single-slot hits (`slot_event`), digitized sample values, and downstream reconstructed times of the same event stay unchanged.
- **At least $k$ of $N$**: `AT_LEAST(k: a, b, c)` evaluates to true when at least $k$ of slots `a`, `b`, `c` hit; it can be mixed with `AND` and `OR`, e.g. `"AT_LEAST(6: l1, l2, l3, l4, l5, l6, l7, l8) AND dut"`.

Whether an event is recorded is determined by the trigger conditions here; to adjust the trigger threshold, change the trigger condition. `reconstruction.threshold` and `reconstruction.amplitude_threshold` in the [`reconstruction`](../stages/reconstruction.md) section are reconstruction thresholds acting on events that have already been recorded: `reconstruction.threshold` is used for threshold-crossing timing; `reconstruction.amplitude_threshold` is the amplitude threshold for cluster seed channels, and recorded events in which a seed is found are marked `selected`.

`trigger.device` is a slot, and quantities inside a component are addressed as `"section.slot.key"`: those of a standalone trigger device are written `trigger.device.<key>`, overridden in `config.json` by writing the slot as an object with `name` (e.g., `"device": {"name": "coincidence", ...}`); the `trigger` section holds non-scannable analysis parameters. Leave the other keys of the `trigger` section empty when selecting a standalone device. For the oscilloscope, write the trigger conditions in the `trigger` section of `config.json`. To swap the device, replace the slot in `config.json` with `"device": "<component_name>"` (or an object with the new `name`). Settings of the stage itself are described in [Trigger Stage](../stages/trigger.md#settings).

## How the Program Uses the Component

The `trigger` stage reads the `trigger` section and trigger conditions, evaluates each event in turn, and writes recorded events into `nodes/trigger/<node_id>/`. When `trigger.device` selects a standalone trigger device, it evaluates the entire event once according to the coincidence condition and every position records the same set of events; when `trigger.device` is `null`, each position is evaluated by its own oscilloscope's trigger condition. The portion of the component it uses enters the `trigger` node's fingerprint: normally changing the trigger condition produces a new `trigger` node, causing downstream `reconstruction` and `analysis` to obtain new nodes as well, while the upstream `digitizer` node is reused as normal; the exception is `timeres` under [lazy pre-screening](../bench/timeres.md#lazy-pre-screening) (when `require` depends on `dut`), where `current.ref`, `readout.ref`, and `digitizer.ref` depend on `trigger.device` and `digitizer.dut`, so changing the trigger condition recomputes those three `ref` slices too. See [Slices and Reruns](../lifecycle/slices.md) for nodes, fingerprints, and reuse.

## Built-in Components

| Component Name | Device | Source | Applicability |
| --- | --- | --- | --- |
| `coincidence` | Discriminator-plus-coincidence logic unit | None (general logic; threshold taken from `MXR608A` bench measurement trigger level $-2\ \text{mV}$) | Coincidence between multiple devices, e.g. `timeres` |

The oscilloscope's own trigger condition is written in the `trigger` section of `config.json`; see [the settings of the trigger stage](../stages/trigger.md#settings).
