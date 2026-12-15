# Digitizer Components (`components/digitizer`)

`components/digitizer/` holds oscilloscope or digitizer-board settings; each file describes how a real instrument converts the analog voltage waveforms output by [`readout`](../stages/readout.md) into digital waveforms: analog bandwidth, sampling, and quantization. The [`digitizer`](../stages/digitizer.md) stage reads the component here specified by `device` in the `digitizer` section, producing digital waveforms handed off to [`trigger`](../stages/trigger.md). The trigger condition on the oscilloscope panel is not in the component: it is written in the `trigger` section of the experiment's `config.json` (see [the settings of the trigger stage](../stages/trigger.md#settings)).

When looking up a component, the project folder's own component takes priority; if not found, it is searched by name in the component library.

## Component File

A component file `components/digitizer/<device>.json` describes one instrument; its filename stem is the component name, selected by name via `device` in the `digitizer` section of the experiment's `config.json`. `MXR608A.json` in the library is as follows:

```json
{
    "channels": 8,
    "bits": 10,
    "max_sampling_rate_GSps": 16,
    "response": "brickwall",
    "bandwidth_GHz": 6,
    "aperture_jitter_ps": 0.15
}
```

`toy.json` is the toy device: unlimited bandwidth and no aperture jitter, with round values for the remaining keys:

```json
{
    "channels": 64,
    "bits": 14,
    "max_sampling_rate_GSps": 20,
    "response": "none",
    "aperture_jitter_ps": 0
}
```

`ideal.json` is the ideal oscilloscope, the recommended baseline for physics studies that should not carry instrument artefacts:

```json
{
    "ideal": true
}
```

An ideal digitizer clips nothing, has no finite bit depth or quantization distortion, no bandwidth limit, and no jitter. `ideal` must be a boolean, and no other key may accompany it: the hardware keys of a real device are refused rather than ignored. The effective full scale and range centre of each slot must both be `null` (a slot key overrides the common `digitizer.full_scale_V` or `digitizer.offset_V` key by key, see [Full Scale and Range Centre by Slot](../stages/digitizer.md#full-scale-and-range-centre-by-slot)); `digitizer.sampling_rate_GSps` may be `null`, which passes the `readout` bins through unchanged, or a positive number, which resamples them without bandwidth limiting, jitter, or random clock phase. The automatic range from the waveforms and the 5σ automatic trigger are only for a real digitizer with verified noise; on an ideal digitizer use `trigger.mode = "all"` or write `trigger.level_V` (see [the settings of the trigger stage](../stages/trigger.md#settings)).

The keys of `MXR608A` are fixed by the instrument itself and take values from the datasheet [1]. `aperture_jitter_ps = 0.15` uses intra-channel intrinsic jitter as a proxy for aperture jitter. Page 23 of the datasheet [1] lists a typical $150\ \text{fs}$ rms at `100 ns/div` for eight-channel models and $181\ \text{fs}$ rms at `1 ms/div`. The trigger voltage and slope are adjustable panel settings (pp. 24–25 of [1]). Panel settings such as the sampling rate and the range are written in the `digitizer` section of the experiment's `config.json`, the trigger condition in the `trigger` section; the `HPK-Si-PiN` example writes $16\ \text{GSa/s}$ with automatic range (`full_scale_V` and `offset_V` both `null`, see the [settings of the digitizer stage](../stages/digitizer.md#settings)).

## Key Meanings

| Category | Key | Unit | Meaning | Value for `MXR608A` |
| --- | --- | --- | --- | --- |
| Fixed by device | `channels` | count | Number of channels per unit | `8` |
| Fixed by device | `bits` | bits | ADC bit depth $N$, `1` to `15` (codes are stored as `int16`) | `10` |
| Fixed by device | `max_sampling_rate_GSps` | $\text{GS/s}$ | Maximum sampling rate | `16` |
| Fixed by device | `response` | None | Bandwidth response, `"brickwall"` (ideal brick wall) or `"none"` (unlimited bandwidth) | `"brickwall"` |
| Fixed by device | `bandwidth_GHz` | $\text{GHz}$ | Analog bandwidth; written only when `response` is `"brickwall"` | `6` |
| Fixed by device | `aperture_jitter_ps` | $\text{ps}$ | Root-mean-square aperture jitter | `0.15` |
| Fixed by device | `ideal` | None | `true` for the ideal oscilloscope; no other key may accompany it | not written |

The full scale covers [`offset_V` $-$ `full_scale_V`$/2$, `offset_V` $+$ `full_scale_V`$/2$], divided into $2^N$ levels with step size $\text{LSB} = $`full_scale_V`$/2^N$.

`digitizer.device` is a slot; quantities inside the component are addressed as `"section.slot.key"`, written `digitizer.device.<key>`: in `config.json`, write the slot as an object with `name` to override keys, for example `"device": {"name": "MXR608A", "bits": 12}`, to represent a hypothetical instrument while the library component retains the datasheet values. Write the sampling rate, full scale, and range center directly in the `digitizer` section of `config.json`. If a component file still contains `sampling_rate_GSps`, `full_scale_V`, or `offset_V`, the digitizer stage reports an error and gives the key's address in `config.json`, `digitizer.<key>`. A component file that still contains `trigger` also raises an error directing the reader to the `trigger` section of `config.json`. The `digitizer` section holds non-scannable analysis parameters. To switch devices, replace the slot in `config.json` with `"device": "<component_name>"` (or an object with the new `name` if overrides are needed). Settings of the stage itself are described in [Digitizer Stage](../stages/digitizer.md#settings).


## How the Program Uses the Component

The `digitizer` stage locates the component from `digitizer.device` and uses each key as follows (equations in [Digitizer (`core/digitizer`)](../core/digitizer.md#physics)):

- `response`, `bandwidth_GHz`: bandwidth response and bandwidth $B$.
- `bits`: bit depth $N$ for quantization.
- `aperture_jitter_ps`: root-mean-square Gaussian aperture jitter $\sigma_a$ at each sampling instant.
- `channels`: when the `readout` file contains more readout channels than this count, channels are grouped in blocks of `channels` following the order of `electrodes`, with one identical instrument per group and an independently drawn clock phase for each instrument.
- The sampling rate, full scale, and range center: taken from `sampling_rate_GSps`, `full_scale_V`, and `offset_V` of the `digitizer` section, not from the component (see [the settings of the digitizer stage](../stages/digitizer.md#settings)).

All keys of the component enter the `digitizer` node's fingerprint; changing any one of them produces a new `digitizer` node. Digital waveforms are written into `nodes/digitizer/<node_id>/`. The trigger condition does not enter this fingerprint: changing it produces only a new `trigger` node.

See [Slices and Reruns](../lifecycle/slices.md) for nodes, fingerprints, and reuse.

## Built-in Components

| Component Name | Device | Source | Applicability |
| --- | --- | --- | --- |
| `MXR608A` | Keysight MXR608A oscilloscope ($6\ \text{GHz}$, 8 channels, $16\ \text{GSa/s}$, 10-bit ADC) | Device-fixed keys: datasheet [1]; sampling rate and range are written in each experiment's `config.json` ($16\ \text{GSa/s}$ and automatic range `null`/`null` in the `HPK-Si-PiN` example) | Device selected in examples such as `HPK-Si-PiN` |
| `toy` | Toy device with unlimited bandwidth and no aperture jitter | None | Used when oscilloscope details are not of concern |
| `ideal` | Ideal oscilloscope: no clipping, no quantization distortion, no bandwidth limit, no jitter | None | Baseline when instrument artefacts should not enter the result |

Limitation: RASER approximates the `MXR608A` analogue front end with an ideal brick wall, giving a 10–90% rise time of $0.446/B = 74\ \text{ps}$. The typical rise time listed on p. 21 of the datasheet [1] is $71.7\ \text{ps}$. The shape of the measured frequency response remains to be established.

## References

- [1] Keysight Technologies, “Infiniium MXR-Series Oscilloscopes (A-Series)”, Data Sheet 7120-1115.EN, https://www.keysight.com/us/en/assets/7120-1115/data-sheets/Infiniium-MXR-Series.pdf
