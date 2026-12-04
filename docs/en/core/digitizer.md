# Digitizer (`core/digitizer`)

`src/raser/core/digitizer/` is the underlying module of the [digitizer stage (`stages/digitizer`)](../stages/digitizer.md). It takes the amplified electrode voltage waveforms produced by [electronics readout](readout.md) and, according to the oscilloscope or digitizer-board settings in the [digitizer component](../components/digitizer.md), applies analog bandwidth, sampling, and quantization in sequence to produce the codes for each event and the clipped sample count for each electrode. The digitizer stage writes the result to a digital waveform file and passes it to the [trigger stage (`stages/trigger`)](../stages/trigger.md).

## Physics

### Bandwidth

The component's `response` selects the bandwidth response:

$$|H(f)| = \begin{cases} 1, & f \le B \\ 0, & f > B \end{cases}\quad(\texttt{"brickwall"}),\qquad |H(f)| = 1\quad(\texttt{"none"}) \tag{1}$$

where:

- $f$: frequency, $\text{Hz}$;
- $B$: analog bandwidth, $\text{Hz}$, taken from the component's `bandwidth_GHz` (multiplied by $10^9$);
- $H(f)$: response (dimensionless), zero-phase.

`"brickwall"` is an ideal brick wall, with a step-response $10\%$–$90\%$ rise time of $0.446/B$ ($74\ \text{ps}$ at $B = 6\ \text{GHz}$) and about $9\%$ pre- and post-ringing. `MXR608A` uses brick-wall filtering, for which the datasheet gives a rise time of $71.7\ \text{ps}$ ($0.43/B$) [1]. The ideal brick wall is an approximation to be verified: the shape of the transition band remains to be determined against the datasheet. `"none"` imposes no bandwidth limit and is used for the toy device.

### Sampling

The instrument's sampling clock is free-running and unsynchronized with the signal, so the phase of the first sample relative to the signal is random for each event; each sampling instant also carries aperture jitter. The $k$-th sampling time is:

$$t_k = t_0 + \varphi + k\,T_s + \delta_k,\qquad \varphi \sim U[0, T_s),\qquad \delta_k \sim \mathcal{N}(0, \sigma_a^2),\qquad k = 0, 1, \dots, K-1,\qquad K = \left\lfloor \frac{n_{\text{bin}}\,\Delta t}{T_s} \right\rfloor \tag{2}$$

where:

- $t_0$: left edge `t0` of the event's first time bin in the `readout` waveform, $\text{s}$; `readout` voltages are evaluated at the bin centers $t_0 + (i + \tfrac12)\Delta t$;
- $T_s$: sampling period, $T_s = 10^{-9}/$`sampling_rate_GSps`, $\text{s}$;
- $\varphi$: clock phase for that event and instrument, $\text{s}$; shared by all channels of the same instrument;
- $\delta_k$: aperture jitter at the $k$-th sample, $\text{s}$; $\sigma_a$ is taken from the component's `aperture_jitter_ps` (multiplied by $10^{-12}$), see Ref. [2];
- $n_{\text{bin}}$, $\Delta t$: number of time bins and bin width ($\text{s}$) of the event's `readout` waveform;
- $K$: number of samples per electrode, the same for all electrodes in an event.

The record window is determined by the length of the upstream waveform.

### Quantization

An $N$-bit ADC divides the full scale into $2^N$ levels, clipping points outside full scale to the maximum or minimum code:

$$\text{LSB} = \frac{V_{\text{FS}}}{2^N} \tag{3}$$

$$c = \min\!\left(\max\!\left(\left\lfloor \frac{V - V_{\text{off}}}{\text{LSB}} \right\rfloor + 2^{N-1},\ 0\right),\ 2^N - 1\right) \tag{4}$$

$$\hat V = \left(c - 2^{N-1} + 0.5\right)\text{LSB} + V_{\text{off}} \tag{5}$$

where:

- $V_{\text{FS}}$: full-scale range, $\text{V}$, taken from the component's `full_scale_V`;
- $N$: ADC bit depth, taken from the component's `bits`;
- $V$: voltage at the sampling instant, $\text{V}$;
- $V_{\text{off}}$: center of the range, $\text{V}$, taken from the component's `offset_V`;
- $c$: code, taking values $0, 1, \dots, 2^N - 1$;
- $\hat V$: voltage reconstructed from the code, $\text{V}$, taken at the midpoint of the bin.

On unclipped samples, the root-mean-square quantization error $V - \hat V$ is $\text{LSB}/\sqrt{12}$ (Ref. [3]). A non-finite (NaN) sample is refused before conversion (`ValueError`), and both `DigitizerSettings` and `quantize` require a positive finite $\text{LSB}$ and strictly distinguishable rails $V_{\text{off}} - 2^{N-1}\text{LSB} < V_{\text{off}} + 2^{N-1}\text{LSB}$. Clipping compares the voltage with the rails directly: a finite voltage below $V_{\text{off}} - 2^{N-1}\text{LSB}$ or at or above $V_{\text{off}} + 2^{N-1}\text{LSB}$ (lower rail included, upper rail excluded) takes the corresponding rail code before rounding, without an integer overflow; interior samples near a bin boundary receive exact rational-arithmetic verification after initial floor division so any voltage strictly below $V_{\text{off}} + k\,\text{LSB}$ never rounds up into code $k + 2^{N-1}$. Dividing by the LSB first rounds a top-rail voltage just inside the integer rail and hides that clip.

### Noise-Only Channels

The `readout` noise is stationary Gaussian noise drawn from the single-sided amplitude spectral density $S_V(f)$, added linearly to the signal, and uncorrelated across outputs (see [Electronics Readout](readout.md#frequency-domain-thermal-noise-from-a-given-spectrum-and-time-domain-synthesis)). A channel with noise only remains a stationary Gaussian sequence after bandwidth limiting and sampling, with spectrum:

$$S_d^2(f) = \sum_{m=-\infty}^{\infty} S_V^2\!\left(|f + m f_s|\right)\,\bigl|H(f + m f_s)\bigr|^2,\qquad 0 \le f \le \frac{f_s}{2} \tag{6}$$

where:

- $f_s = 1/T_s$: sampling rate (must be finite with a positive Nyquist frequency $f_s / 2 > 0$), $\text{Hz}$;
- $S_V(f)$: noise spectrum asset of that channel (see "Interface"), $\text{V}/\sqrt{\text{Hz}}$, taken as zero outside the asset frequency band;
- $S_d(f)$: single-sided amplitude spectral density of the sampled sequence, $\text{V}/\sqrt{\text{Hz}}$.

The input band is first clipped to the effective passband of the response, and each clipped linear segment is mapped alias by alias into $[0, f_s/2]$, keeping jump discontinuities with distinct left and right limits instead of merging them or using `nextafter`, and without assuming that a nonlinear root-sum-square $\sqrt{\sum A_m^2}$ of overlapping aliases is piecewise linear; a zero-width passband (for instance a band that starts at the brickwall cutoff) carries exactly zero folded power. On every elementary interval $[k_0, k_1]$ partitioned by mapped endpoints, each active branch's squared linear amplitude is analytically integrated via $\frac{\Delta f}{3}(a_0^2 + a_0a_1 + a_1^2)$ and summed directly: single-branch intervals keep that linear segment unchanged, while multi-branch intervals preserve endpoint amplitudes $\sqrt{\sum a_m^2}$ and choose the midpoint amplitude so the piecewise-linear output matches the exact sum of branch powers (falling back to a constant RMS density on a $1\text{-ulp}$ interval with no midpoint), keeping repeated frequency nodes wherever adjacent intervals have unequal limits.

A noise-only channel uses the same synthesis method as `readout` (Eqs. (5)–(9) of [Electronics Readout](readout.md#frequency-domain-thermal-noise-from-a-given-spectrum-and-time-domain-synthesis)) to directly draw $K$ sampled voltages with spectrum $S_d$ and step $T_s$, and then quantizes them by Eq. (4); aperture jitter does not alter the statistics of stationary noise and is omitted here. Whether a channel takes the noise-only path is decided upstream before `current` for channels not in the trigger condition whose deposited energy is below the energy cut (see "Interface" for the decision function); in multi-position experiments, when a slot is not hit in an event, all electrodes of that slot are listed as noise-only channels (regardless of whether the slot is in the trigger condition), as determined by `stages/digitizer` from the `detector` and `e` columns of `deposit.h5` and the lower bound in energy.

### Comparison of Noise-Only Channels with the Complete Path

The same set of noise-only channels is taken through the complete path (noise synthesized on the `readout` time step, then band-limited, sampled, and quantized) and through the noise-only path, with `MXR608A` (brick wall at $6\ \text{GHz}$, $16\ \text{GS/s}$, aperture jitter $0.15\ \text{ps}$), a record of $40\ \text{ns}$, and synthetic noise spectra of about $1\ \text{mV}$ rms ($1/f$ plus white noise, rolling off above $2\ \text{GHz}$ or $6\ \text{GHz}$). With 5000 channels per spectrum:

| `readout` time step | Spectrum | Ratio of sample variances (complete / noise-only) | Time per channel: complete | Time per channel: noise-only |
| --- | --- | --- | --- | --- |
| $50\ \text{ps}$ | roll-off above $2\ \text{GHz}$ | $0.9997$ | $23\ \text{ms}$ | $7.8\ \text{ms}$ |
| $50\ \text{ps}$ | roll-off above $6\ \text{GHz}$ | $1.0016$ | $23\ \text{ms}$ | $7.7\ \text{ms}$ |
| $10\ \text{ps}$ | roll-off above $2\ \text{GHz}$ | $0.9986$ | $607\ \text{ms}$ | $7.5\ \text{ms}$ |
| $10\ \text{ps}$ | roll-off above $6\ \text{GHz}$ | $1.0003$ | $398\ \text{ms}$ | $7.5\ \text{ms}$ |

The fraction of channels whose largest amplitude exceeds 3 times the rms, for three independent seeds of 2000 channels each ($50\ \text{ps}$): with the roll-off above $6\ \text{GHz}$, $0.461$, $0.461$, $0.479$ on the complete path and $0.455$, $0.472$, $0.469$ on the noise-only path (each $\pm 0.011$); with the roll-off above $2\ \text{GHz}$, $0.408$, $0.401$, $0.417$ on the complete path and $0.410$, $0.425$, $0.405$ on the noise-only path. The autocovariance between neighbouring samples agrees over the first 8 lags. The times exclude the drift of `current` and the transient solution of `readout`.

Limitation: the brick wall of the complete path acts on a record of finite length, so the variance of the first and the last sample of a record is higher than in the middle ($16\%$ higher for the spectrum rolling off above $6\ \text{GHz}$, not visible for the one rolling off above $2\ \text{GHz}$); the noise-only path has no such end effect.

## Algorithm

Each event is processed in the following order:

1. **Read**: Take the voltage sequences (`voltage` in the `readout` file, with time step `dt`) of all electrodes stored for that event, `t0`, and the component keys.
2. **Grouping and phase**: When the number of channels in the `readout` file's `electrodes` attribute exceeds `channels`, group them into blocks of `channels` in the order of `electrodes`, assigning one identical instrument per group. Draw one $\varphi$ from $U[0, T_s)$ per instrument, and draw one $\delta_k$ from $\mathcal{N}(0, \sigma_a^2)$ for each sample of each electrode.
3. **Bandwidth and sampling**: Subtract the straight line $l(t)$ connecting the first and last points from each electrode's voltage sequence, take the discrete Fourier transform of the remainder to obtain $X_j$, and evaluate at each sampling instant of Eq. (2):

   $$V(t) = l(t) + \frac{1}{n_{\text{bin}}}\operatorname{Re}\sum_{j} w_j\,X_j\,|H(f_j)|\,\mathrm{e}^{\mathrm{i}2\pi f_j (t - t_{c})} \tag{7}$$

   where $f_j = j/(n_{\text{bin}}\Delta t)$, $t_c = t_0 + \Delta t/2$, $w_0 = 1$, $w_j = 2$ for interior frequencies, and $w = 1$ at the Nyquist frequency when $n_{\text{bin}}$ is even. Eq. (7) is band-limited interpolation: the `readout` waveform contains only components below its Nyquist frequency, so band-limited interpolation is exact for it.
4. **Quantization**: Convert to codes via Eqs. (3) and (4); a NaN voltage raises `ValueError`, and a finite voltage outside the scale is compared with the rails directly (lower rail included, upper rail excluded), clipped to the rail in the voltage domain before rounding, and counted per electrode as clipped.
5. **Noise-only channels**: For each channel listed as noise-only in that event, obtain $S_d$ from its noise spectrum asset via Eq. (6), draw $K$ voltages, and quantize them; $K$ and $\varphi$ are the same as for the other channels in the event. $S_d$ is computed only once for the same spectrum. Eq. (6) clips the effective passband before folding, and a mapped piece of zero width produces no power.
6. **Output**: Pass the codes, clipped counts, and each electrode's first sampling instant $t_0 + \varphi$ to the digitizer stage to write into the digital waveform file.

$\varphi$, $\delta_k$, and noise-only samples are drawn using `digitizer`'s own seed. This seed is derived from the job's seed (see [experiments, scan points, and seeds](../lifecycle/experiments.md#seeds)), enters the `digitizer` node's fingerprint, and is independent of `readout`'s seed. Each instrument's $\varphi$ is determined by the seed, event ID, and instrument ID; each electrode's $\delta_k$ and noise-only samples are determined by the seed, event ID, and the electrode's index in `electrodes`. In multi-position experiments each position uses its own seed, derived from the job seed, the stage name, and the position name, so that $\varphi$, $\delta_k$, and the noise of noise-only channels differ between positions. An error is raised when the number of samples $K$ of an event is below 2.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring.
- `settings.py`: `DigitizerSettings`, constructed from the component dictionary; raises an error on missing keys, extra keys, or out-of-range values.
- `bandwidth.py`: response of Eq. (1) and band-limited interpolation of Eq. (7).
- `sampling.py`: grouping, clock phase, and Eq. (2).
- `quantize.py`: Eqs. (3)–(5).
- `noise_only.py`: Eq. (6), codes for noise-only channels, and the decision function `noise_only_channels`.
- `digital_waveforms.py`: writing and reading digital waveform files.
- `job.py`: `write_digitized`, a single job from a `readout` file to a digital waveform file.
- `draw.py`: plots for this stage.
- `regincr.py`, `regincr_sim.py`: legacy: `pymtl3` 8-bit register-incrementer example kept as reference for future pure-digital logic, unrelated to sampling and quantization.

## Interface

### Settings

This module uses the keys of the component other than the trigger conditions: `channels`, `bits`, `max_sampling_rate_GSps`, `response`, `bandwidth_GHz`, `aperture_jitter_ps`, `sampling_rate_GSps`, `full_scale_V`, and `offset_V`; see [digitizer component](../components/digitizer.md#key-meanings) for their units and meanings.

### Input

`readout.h5` of the `readout` node (`readout.<position>.h5` in the same node for multi-position experiments), written by the [electronics readout stage (`stages/readout`)](../stages/readout.md): this module uses attributes `electrodes`, `dt` ($\text{s}$), `pulse_edge`, and `pre_window` ($\text{s}$), and datasets `event`, `t0` ($\text{s}$), `count`, `stored`, `index`, and `voltage` ($\text{V}$).

Noise-only channels additionally require:

- **Noise spectrum asset**: a device, bias, and amplifier chain uniquely determine the noise spectrum $S_V(f)$ of each output, computed by `readout` and shared across experiments; read-only for this module. One spectrum per output (frequencies and amplitude spectral density), covering $10^3\ \text{Hz}$ up to the Nyquist frequency $1/(2\Delta t)$ of the `readout` time step, the same noise content as that of channels going through `readout`.
- **Noise-only channel list**: indices of electrodes listed as noise-only for each event, supplied by upstream or `stages/digitizer`.
- **`noise_only_channels(deposited_keV, trigger_places, cut_keV)`**: `deposited_keV` is the deposited energy ($\text{keV}$, indexed by electrode) in the region corresponding to each electrode for that event, `trigger_places` are the electrode indices used by the trigger, and `cut_keV` is the user-specified energy cut; returns the indices of electrodes whose deposited energy is below the cut and not in `trigger_places`. In addition, when a slot is not hit in an event, all electrodes of that slot are listed as noise-only channels, as determined by `stages/digitizer` from the `detector` and `e` columns of `deposit.h5` and the lower bound in energy.

### Output: `digitizer.h5`

The digitizer stage writes this module's output to `nodes/digitizer/<node_id>/digitizer.h5` (`digitizer.<position>.h5` in the same node for multi-position experiments), following the sparse storage layout of `readout` waveform files: storing the electrodes that have waveforms saved in the `readout` file and the noise-only channels.

**File Attributes**

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | variable-length string array | none | Readout channel names, copied verbatim from the `readout` file |
| `sampling_period` | `float64` | $\text{s}$ | Sampling period $T_s$ |
| `lsb_V` | `float64` | $\text{V}$ | Voltage per code step $\text{LSB}$ |
| `offset_V` | `float64` | $\text{V}$ | Center of the range $V_{\text{off}}$ |
| `bits` | integer | bits | ADC bit depth $N$ |
| `channels` | integer | count | Number of channels per unit |
| `pre_window` | `float64` | $\text{s}$ | Pre-window length, copied verbatim from the `readout` file |
| `pulse_edge` | variable-length string array | none | Pulse direction corresponding one-to-one with `electrodes`, copied verbatim from the `readout` file |
| `device` | string | none | Name of the digitizer component used |

**Datasets**

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | none | Event ID |
| `count` | `(events,)`, `int64` | samples | Number of samples $K$ per electrode for the event |
| `stored` | `(events,)`, `int64` | count | Number of electrodes with stored digital waveforms in the event |
| `index` | `(sum(stored),)`, `int64` | none | 0-based index of each stored electrode in `electrodes`, partitioned by `stored` across events |
| `t0` | `(sum(stored),)`, `float64` | $\text{s}$ | Time of the first sample $t_0 + \varphi$ for that electrode; electrodes on the same instrument share the same value |
| `noise_only` | `(sum(stored),)`, `bool` | none | Whether that electrode is a noise-only channel |
| `clipped` | `(sum(stored),)`, `int64` | samples | Number of samples on that electrode clipped to the maximum or minimum code |
| `code` | `(sum(stored * count),)`, `int16` | none | Codes $c$, flattened in order of events and stored electrodes, with each electrode occupying `count` samples of its event |

Codes are converted back to voltage via Eq. (5); the time of the $k$-th sample on an electrode is that electrode's `t0` $+ k\cdot$`sampling_period`.

### Plot Output

See [Figures](../supports/figures.md) for style, file names, and locations.

- `samples_<event>`: one for each of the first `plots` events that store waveforms. Each electrode going through `readout` has one line (the band-limited analog waveform, drawn at the bin centres of `readout`) and points of the same colour (the voltages converted back from codes by Eq. (5), drawn at their sampling times); the horizontal axis is time ($\text{ns}$), the vertical axis voltage ($\text{mV}$), and the legend gives the electrode names. Noise-only channels have no analog waveform and are not drawn here.
- `codes`: one per node when `plots` is greater than `0`. A histogram of the codes of all samples in the node, one bin per code ($0$ to $2^N - 1$), including the codes of noise-only channels; the horizontal axis is the code, and the count axis is titled `Events` as the figure rules say: logarithmic when the bin counts differ widely, otherwise linear with integer ticks only. An event contributes the $K$ samples of each electrode it stores, so a bin counts samples. Clipped samples pile up at code $0$ or code $2^N - 1$.

## References

- [1] Keysight Technologies, “Infiniium MXR-Series Oscilloscopes (A-Series)”, Data Sheet 7120-1115.EN, https://www.keysight.com/us/en/assets/7120-1115/data-sheets/Infiniium-MXR-Series.pdf
- [2] M. Shinagawa, Y. Akazawa, T. Wakimoto, “Jitter analysis of high-speed sampling systems”, IEEE J. Solid-State Circuits 25 (1990) 220, doi:10.1109/4.50307
- [3] W. R. Bennett, “Spectra of Quantized Signals”, Bell Syst. Tech. J. 27 (1948) 446, doi:10.1002/j.1538-7305.1948.tb01340.x
