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

`"brickwall"` is an ideal brick wall, with a step-response $10\%$–$90\%$ rise time of $0.446/B$ ($74\ \text{ps}$ at $B = 6\ \text{GHz}$) and about $9\%$ pre- and post-ringing. RASER approximates the `MXR608A` analogue front end with a brick wall. Page 21 of the Keysight datasheet [1] gives a $-3\ \text{dB}$ bandwidth of $6\ \text{GHz}$ at $50\ \Omega$ and a typical $10\%$–$90\%$ rise time of $71.7\ \text{ps}$. The shape of the measured frequency response remains to be established. `"none"` imposes no bandwidth limit and is used for the toy device.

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

An $N$-bit ADC divides the full scale into $2^N$ levels. Before quantization, the voltage is clamped to the rails $V_{\pm}=V_{\text{off}}\pm V_{\text{FS}}/2$.

$$\text{LSB} = \frac{V_{\text{FS}}}{2^N} \tag{3}$$

$$V_{\text{clamp}} = \min(\max(V,V_-),V_+), \qquad c = \min\!\left(\max\!\left(\left\lfloor \frac{V_{\text{clamp}} - V_{\text{off}}}{\text{LSB}} \right\rfloor + 2^{N-1},\ 0\right),\ 2^N - 1\right) \tag{4}$$

$$\hat V = \left(c - 2^{N-1} + 0.5\right)\text{LSB} + V_{\text{off}} \tag{5}$$

where:

- $V_{\text{FS}}$: full-scale range, $\text{V}$, taken from the effective `digitizer.<slot>.full_scale_V` of the slot of the position, or from the common `digitizer.full_scale_V` when the slot key is not written; it is set from the waveforms when it and the range centre are both `null` (see [Range from the Waveforms](#range-from-the-waveforms));
- $N$: ADC bit depth, from 1 through 15, taken from the component's `bits`;
- $V$: voltage at the sampling instant, $\text{V}$;
- $V_{\text{off}}$: center of the range, $\text{V}$, taken from the effective `digitizer.<slot>.offset_V` of the slot of the position, or from the common `digitizer.offset_V` when the slot key is not written, and a number or `null` together with the full scale;
- $c$: code, taking values $0, 1, \dots, 2^N - 1$;
- $\hat V$: voltage reconstructed from the code, $\text{V}$, taken at the midpoint of the bin.

The lower rail maps to code $0$ and the upper rail to $2^N-1$. The clipped count includes samples with $V<V_-$ or $V\ge V_+$. The ADC requires a finite range center, finite rails that strictly bracket the center, and a finite positive $\text{LSB}$. Input voltages must be finite. Codes are clipped to $[0, 2^N-1]$ before conversion to `int16`. On unclipped samples, the root-mean-square quantization error $V - \hat V$ is $\text{LSB}/\sqrt{12}$ (Ref. [3]).

### Ideal Oscilloscope

A component that writes `"ideal": true` replaces Eqs. (1)–(5) by a pass-through: no bandwidth limit, no jitter, no clock phase, no clipping, and no quantization. With `digitizer.sampling_rate_GSps` `null`, the `readout` bins are copied unchanged as `float64` voltages, so the whole dynamic range passes without a range or a code. With a positive sampling rate, the waveforms are band-limited interpolated at $t_k = t_0 + (k + \tfrac12)T_s$ with no bandwidth limit, no jitter, and no random phase; when $T_s$ equals the `readout` step these instants are the bin centres and the interpolation adds no ringing. The first sample of every electrode is at $t_0 + \tfrac12 T_s$, so a downstream stage that subtracts half a period recovers `t0` exactly. An ideal file has no finite range, bits, or channels: `lsb_V` and `offset_V` are NaN, `bits` and `channels` are 0, `range_from` is `"ideal"`, and the file stores `voltage` (`float64`) instead of `code`. An ideal digitizer requires the effective full scale and range centre of each slot to be null (a slot key overrides the common `digitizer.full_scale_V` or `digitizer.offset_V` key by key); otherwise the error names the key that gave a number. The automatic range API and 5σ auto-trigger raise an error for an ideal digitizer. Use `trigger.mode = "all"` or set an explicit `trigger.level_V` for edge triggering.

### Range from the Waveforms

When the effective full scale and range centre of the slot are both `null` (each key takes the slot key when it is written, an explicit `null` included, and the common key otherwise), `range_from_readout_files` in `job.py` sets one range over the readout file(s) passed to it: it first samples every electrode of every event (stored traces by Eq. (2) and unstored or `others_per_file`-filled pure-noise channels aligned 1-to-1 with each readout file by Eq. (6), with the same seeds as the main loop) and takes the maximum $M_i$ and minimum $m_i$ over all electrodes of each event; when a job-local auto-unlinked temporary file map `spool` is passed, the samples are streamed into it for single-pass reuse at write time. With `same_job=True`, combine extrema across positions by event number and count each event once. Otherwise each job's `write_digitized` sets its own range using the waveforms, events including donor windows from `others`, and noise spectra already in memory. It spools the samples locally without reading the inputs again. For point-level calls, `digitized_point` in `stages/digitizer.py` collects each job's own other-position windows and passes them to the low-level helper `resolve_point_range(..., others_per_file=...)` (which computes only the range from the caller-supplied `readout_paths` and optional `others_per_file`, does not infer other jobs' donor windows from a single `kwargs`, and does not reuse spool files, so write time resamples with the same seeds) and passes the single `resolved_range` to each job's `write_digitized` so all jobs share `lsb_V` and `offset_V`. The range directly spans all sampled extrema:

$$\text{upper} = \max_i M_i,\qquad \text{lower} = \min_i m_i$$

$$S = (\text{upper} - \text{lower})\,\frac{2^N}{2^N - 1},\qquad V_{\text{FS}} = \operatorname{ceil\_step}(S),\qquad h = V_{\text{FS}}/20$$

$$V_{\text{off}} = h\,\operatorname{round}\left(\frac{\text{upper} + \text{lower}}{2h}\right)$$

First check floating-point precision at the minimum span $S$ and the midpoint of the extrema. The endpoints must fit in code 0 and the top code without clipping at this precision. Then round $S$ up to the nearest $(1,2,2.5,4,5,8)\times 10^k$ V and the centre to the nearest multiple of $h$, breaking ties away from zero. For example, a 0.5 V full scale gives a 0.025 V centre step. Both extrema must be in $[V_{\text{off}} - V_{\text{FS}}/2,V_{\text{off}} + V_{\text{FS}}/2)$ with unclamped codes in $[0,2^N-1]$. If rounding the centre violates either condition, advance to the next full scale, recompute the centre and check again. No sample clips and `range_beyond` is `0`.

Flat waveforms (`upper` equals `lower`), a span too narrow for the floating point to put `upper` and `lower` in the top code and code 0, non-finite maxima or minima, a minimum above its maximum, an invalid bit count, and an event with fewer than 2 sampling points are errors. When none of the given readout files has any sampled event the range stays unset, `lsb_V` and `offset_V` are written as NaN and `range_from` as `"none"`, and every file is written as usual; temporary spool files are closed as each position finishes, when the shared-range key changes, on an exception during the current job's range resolution, printing, or writing, or at normal process exit (if a prior shared-range group was only partially consumed and a later call fails early during settings or file validation before range resolution, the earlier group's leftover cache is not cleared by that validation error).

A sample voltage beyond the rails of an electrode (its `clipped` above 0) counts as clipping at the low rail when its codes hold code 0 and at the high rail when they hold the top code; "a sample clips in that polarity direction" means clipping at the low rail for a falling edge and at the high rail for a rising edge. All events of the slot's digital waveform file in the job count: when any sample clips, whether the waveform reaches a level or threshold beyond the rail cannot be told, so the trigger and the reconstruction raise the usual error (see [trigger](trigger.md#algorithm) and the [event reconstruction stage](../stages/reconstruction.md)); when no sample clips, the waveforms do not reach a level or threshold beyond the rails and the slice records 0 triggers or 0 selected events. A sample that only lands on an end code without going beyond the range (`clipped` is 0) is not clipping.

### Noise-Only Channels

The `readout` noise is stationary Gaussian noise drawn from the single-sided amplitude spectral density $S_V(f)$, added linearly to the signal, and uncorrelated across outputs (see [Electronics Readout](readout.md#frequency-domain-thermal-noise-from-a-given-spectrum-and-time-domain-synthesis)). A channel with noise only remains a stationary Gaussian sequence after bandwidth limiting and sampling, with spectrum:

$$S_d^2(f) = \sum_{m=-\infty}^{\infty} Q\!\left(|f + m f_s|\right)\,\bigl|H(|f + m f_s|)\bigr|^2,\qquad 0 < f < \frac{f_s}{2} \tag{6}$$

where:

- $f_s = 1/T_s$: sampling rate, $\text{Hz}$;
- $Q(f)$ is the power spectral density in $\text{V}^2/\text{Hz}$, interpolated linearly between squared amplitudes from the spectrum asset and set to zero outside its frequency band.
- $S_d(f)$: single-sided amplitude spectral density of the sampled sequence, $\text{V}/\sqrt{\text{Hz}}$.

The noise-only path integrates over the positive-frequency passband. It maps each baseband FFT bin back to each alias branch, intersects it with the spectrum and filter passbands, and adds the resulting powers directly in that bin. The channel passes the resulting bin powers to the equivalent exact stationary Gaussian synthesis of [Electronics Readout](readout.md#frequency-domain-thermal-noise-from-a-given-spectrum-and-time-domain-synthesis) (`prepare_noise_plan` / `noise_from_bin_power`, matching the extended-record distribution defined by Eqs. (10)–(13); `prepare_sampled_power` caches immutable sampling plans per `(count, period)` across threads of the same job) to draw $K$ voltages with step $T_s$, then quantizes them by Eq. (4). Aperture jitter does not alter the statistics of stationary noise and is omitted here. Every electrode whose waveform `readout` did not store in an event (largest swing below `PART_EDGE` of the event's largest, see [Electronics Readout](readout.md)) takes the noise-only path, whether or not it is in the trigger condition; the storing rule of `readout` is the energy cut, and none is added here. In multi-position experiments, when a position is not hit in an event that another position's `readout` has, all electrodes of that position take the noise-only path: `stages/digitizer` passes the readout files of the other positions to `write_digitized` as `others`, which fills the windows. The spectrum is the noise spectrum stored in this position's `readout` file; the `readout` file of a position without events stores it too.

### Checking the standard deviation of the baseline mean

When comparing measured and simulated waveforms of the same channel, check the readout circuit, analogue bandwidth, sampling interval $T_s$ and baseline sample count $n=N_{\text{base}}$. Before baseline subtraction, take the mean $b_e$ of the first $n$ pre-pulse samples in each record. Calculate the sample standard deviation of $b_e$ across events. At $16\ \text{GS/s}$, for example, $26$ and $240$ samples average the noise over $1.625\ \text{ns}$ and $15\ \text{ns}$ respectively. These averages retain different fractions of the low-frequency noise even at the same sampling rate.

Equation (6) gives the spectrum before quantization. Let $C_{ij}$ be the covariance across events of baseline samples $X_i$ and $X_j$. For stationary noise, the time and frequency domains give the same variance of the baseline mean.

$$\sigma_b^2=\frac{1}{n^2}\sum_{i,j=0}^{n-1}C_{ij}=\int_0^{f_s/2} S_d^2(f)\left|\frac{\sin(\pi n f T_s)}{n\sin(\pi f T_s)}\right|^2\,df.$$

The weight at DC is 1. When using voltages recovered from ADC codes, also check quantization and clipping. After baseline subtraction, the variance of each sample includes $-2\operatorname{Cov}(X_i,b_e)$. Substituting the median absolute deviations (MAD) inside and outside the baseline for variances does not recover $\sigma_b$.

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

### Conditional Sampling of Noise-Only Windows (Discrete $1/K$)

A noise-only window rarely exceeds a high level (about $10^{-5}$ at $5\sigma$), so free sampling needs about $1/P$ windows to see it once. `conditional_noise.py` draws only windows in which at least one sample reaches a fixed analog threshold and restores the probabilities of free windows with weights. It is off by default, is not part of `write_digitized` or the digitizer stage, and is used only by a caller that switches it on explicitly (see [trigger](trigger.md#conditional-triggers-on-noise-windows-discrete-1k)). In this section $n$ is the number of samples of a window (the $K$ of Eq. (2)) and $K$ is the number of samples above the threshold.

A window drawn from the bin powers $P_k$ of Eq. (6) is a zero-mean stationary Gaussian sequence $X_0, \dots, X_{n-1}$ with autocovariance

$$R_l = \sum_k P_k \cos\!\left(\frac{2\pi k l}{N}\right),\qquad N = \texttt{RECORD}\cdot n,\qquad l = 0, \dots, n-1 \tag{8}$$

obtained by one inverse real FFT (`stationary_autocovariance`). With $Z = sX$ ($s = +1$ or $-1$) and the threshold $u$ (of either sign), every sample exceeds with the same probability $p = Q(u/\sqrt{R_0})$, $Q$ the upper tail of the standard normal. Each conditioned window is drawn as follows: $J$ uniform on $0, \dots, n-1$; $z^*$ from the truncated normal of $Z_J$ given $Z_J \ge u$; a free window $W$ (the same synthesis as the [noise-only channels](#noise-only-channels)), corrected exactly by the Gaussian conditional distribution onto $Z_J = z^*$:

$$Z_i^{\text{cond}} = W_i + \frac{R_{|i-J|}}{R_0}\,\bigl(z^* - W_J\bigr),\qquad K = \sum_{i=0}^{n-1} \mathbf{1}\bigl(Z_i^{\text{cond}} \ge u\bigr) \ge 1,\qquad w = \frac{S}{K},\qquad S = n\,p \tag{9}$$

where:

- $S$: the expected number of samples above the threshold in a free window (**a count, not a probability**; it can exceed 1 at low thresholds);
- $K$: the number of samples above the threshold in the conditioned window, at least 1 ($Z_J^{\text{cond}} = z^* \ge u$);
- $w$: the weight of the conditioned window; the window returned is $X^{\text{cond}} = sZ^{\text{cond}}$.

For any functional $f$ that is zero where $K = 0$ (such as the indicator of an edge trigger, or of a trigger followed by a selected reconstruction, and the times and amplitudes on it),

$$\mathrm{E}\bigl[f(X)\bigr] = \sum_{j} p\,\mathrm{E}\!\left[\frac{f(X)}{K}\,\middle|\,Z_j \ge u\right] = S\,\mathrm{E}_{\text{cond}}\!\left[\frac{f(X^{\text{cond}})}{K}\right] \tag{10}$$

so the mean of $w\,f$ over $M$ conditioned windows is an unbiased estimate of $\mathrm{E}[f]$ of free windows. Eq. (10) holds for any functional of the whole window that is zero where $K = 0$; for an $f$ that is not (such as the constant 1), the mean of $w f$ estimates $\mathrm{E}[f\,\mathbf{1}\{K > 0\}]$. It keeps the multidimensional joint distribution under a fixed calibration; one-dimensional marginal KS tests on finite samples of times or amplitudes only check the implementation and are no proof that the joint distributions agree.

The truncated normal is drawn by inverting the upper tail for $z_0 = u/\sqrt{R_0} < 3$ (skipping an exact `random() == 0` and redrawing whenever it rounds to $-\infty$, not pushed onto $z_0$) and by Robert's exponential rejection [4] for $z_0 \ge 3$: the rate $\lambda = (z_0 + \sqrt{z_0^2 + 4})/2$ is formed with `hypot` and the acceptance exponent of the proposal $z_0 + E/\lambda$ from the increment, neither squaring $z_0$, so the draw stays finite and returns at once up to the largest float; where the increment is below half the float spacing at $z_0$ nearest-float rounding returns $z_0$ itself. $S = \exp(\ln n + \ln Q(z_0))$ comes from the log upper tail and underflows to 0 only below the smallest positive float ($z_0 \gtrsim 38.6$ for $n = 16$), where the weights are 0 as well: not representable, not physically impossible; a $u/\sqrt{R_0}$ beyond the float range is an error. Eq. (8) is transformed after scaling by the largest bin power, and conditional sampling forms the correlation lags directly from the normalized FFT so subnormal bin powers keep full precision instead of multiplying back and dividing again; exact integer-phase periodicities and anti-periodicities implied by the active FFT bins are enforced directly (strictly DC-only windows take $z^*$ everywhere, strictly Nyquist-only windows alternate $\pm z^*$, and shorter periodic spectra copy each phase class once, eliminating FFT-rounding spurious edges or missed triggers at any window length); for non-degenerate lags with $|\rho_l|$ very close to 1 within the float64-representable gap range, $1 - \rho_l = 2\sum_k P_k \sin^2(\pi k l/N)/\sum_k P_k$ (or the symmetric positive sum for $1 + \rho_l$) is evaluated directly from positive terms and applied residual-first so non-degenerate near-1 correlations in that range do not round to $\pm 1$; free-window synthesis and autocovariance share the same validated float64 bin-power array, complex, boolean, timedelta, and masked-entry inputs raise an error, and any non-finite conditioned window raises an error. Without noise power ($R_0 = 0$) every window is 0: for $u \le 0$, $K = S = n$ and $w = 1$ (set to 1, not rounded through $S/K$); for $u > 0$, $K = S = 0$ and $1/K$ and the weights are 0.

**Scope**. The threshold $u$ follows from the ADC calibration ($\text{LSB}$, $V_{\text{off}}$) and the trigger level (see [trigger](trigger.md#conditional-triggers-on-noise-windows-discrete-1k)), so the sampling is only for a real oscilloscope whose range comes from the configuration: `require_fixed_range_settings` requires `range_from` to be `"config"` with `full_scale_V`, `offset_V`, and a positive finite $\text{LSB}$, and raises an error otherwise; an ideal oscilloscope has no codes and is an error too. With the [range from the waveforms](#range-from-the-waveforms), the range depends on the windows sampled while $u$ must be fixed by the range before they are drawn, a circular dependency; neither way around it keeps the distribution: setting the range without the conditioned windows (counterexample A) narrows the rails, clips the conditioned noise windows, and can put the trigger level outside the rails; feeding the conditioned windows into the range (counterexample B) widens the rails, inflates the $\text{LSB}$, and rewrites the codes of the real signal windows of the same job. In an isolated stress test on the 4638672 spectrum, counterexample A put the trigger level below the lower rail in 200 of 200 jobs; counterexample B inflated the $\text{LSB}$ by $11.4\%$ on average and rewrote the codes of the signal windows in 200 of 200 jobs (median largest code shift 107 LSB).

## Algorithm

Each event is processed in the following order:

1. **Read**: Take the voltage sequences (`voltage` in the `readout` file, with time step `dt`) of all electrodes stored for that event, `t0`, the component keys, and the sampling rate and range of the `digitizer` section.
2. **Grouping and phase**: When the number of channels in the `readout` file's `electrodes` attribute exceeds `channels`, group them into blocks of `channels` in the order of `electrodes`, assigning one identical instrument per group. Draw one $\varphi$ from $U[0, T_s)$ per instrument, and draw one $\delta_k$ from $\mathcal{N}(0, \sigma_a^2)$ for each sample of each electrode.
3. **Bandwidth and sampling**: Subtract the straight line $l(t)$ connecting the first and last points from each electrode's voltage sequence, take the discrete Fourier transform of the remainder to obtain $X_j$, and evaluate at each sampling instant of Eq. (2):

   $$V(t) = l(t) + \frac{1}{n_{\text{bin}}}\operatorname{Re}\sum_{j} w_j\,X_j\,|H(f_j)|\,\mathrm{e}^{\mathrm{i}2\pi f_j (t - t_{c})} \tag{7}$$

   where $f_j = j/(n_{\text{bin}}\Delta t)$, $t_c = t_0 + \Delta t/2$, $w_0 = 1$, $w_j = 2$ for interior frequencies, and $w = 1$ at the Nyquist frequency when $n_{\text{bin}}$ is even. Eq. (7) is band-limited interpolation: the `readout` waveform contains only components below its Nyquist frequency, so band-limited interpolation is exact for it.
4. **Quantization** by Eqs. (3) and (4) converts voltages to codes and counts the original samples outside $[V_-,V_+)$ for each electrode.
5. **Noise-only channels** integrate each alias contribution to the FFT bin powers via Eq. (6), then draw and quantize $K$ voltages. $K$ and $\varphi$ are the same as for the other channels in the event. For a missed event, the digitizer takes $t_0$, the bin count and the bin width from the first position in `others` that recorded it and computes $K$ directly from Eq. (2) with the local sampling period. An ideal oscilloscope with no sampling rate specified uses the local `readout.dt` as its period.
6. **Output**: Pass the codes, clipped counts, and each electrode's first sampling instant $t_0 + \varphi$ to the digitizer stage to write into the digital waveform file.

$\varphi$, $\delta_k$, and noise-only samples are drawn using `digitizer`'s own seed. This seed is derived from the job's seed (see [experiments, scan points, and seeds](../lifecycle/experiments.md#seeds)), enters the `digitizer` node's fingerprint, and is independent of `readout`'s seed. Each instrument's $\varphi$ is determined by the seed, event ID, and instrument ID; each electrode's $\delta_k$ and noise-only samples are determined by the seed, event ID, and the electrode's index in `electrodes`. In multi-position experiments each position uses its own seed, derived from the job seed, the stage name, and the position name, so that $\varphi$, $\delta_k$, and the noise of noise-only channels differ between positions. An error is raised when the number of samples $K$ of an event is below 2.

### Parallel sampling

`job.py` processes events concurrently for automatic range selection, quantization without a spool, and ideal oscilloscope recording. Each file allows at most one thread per 16 events. `worker_budget` limits this further by available CPUs, batch limits, `PYTHON_CPU_COUNT`, outer jobs (`RASER_LOCAL_WORKERS`) and 80% of available memory, budgeting 192 MiB per thread. A budget below two threads keeps execution serial. The thread pool changes neither the environment nor process priority.

`_NoisePowerCache` shares integrators by electrode and spectrum. `_SampledPower` caches read-only bin powers and sampling plans. Both protect their caches with locks. Each thread draws outside the lock using the generators for its event and electrode. At most twice as many tasks as threads are outstanding. In event order, the main thread combines extrema, writes the spool and HDF5, collects plot data and reports the first failure. Reading and quantizing spooled rows stays serial. Datasets and attributes match serial execution bit for bit for identical inputs and seeds.

## Software Implementation

### Module and Function Responsibilities

- `__init__.py`: package docstring.
- `settings.py`: `DigitizerSettings`, constructed from the component dictionary and the sampling rate and range of the `digitizer` section; raises an error on missing keys, extra keys, or out-of-range values.
- `range_from_waveforms.py`: the range and center from the maximum and minimum sampled value of each event when the range is left unset.
- `bandwidth.py`: response of Eq. (1) and band-limited interpolation of Eq. (7). `samples_before_pulse` counts pre-pulse samples for triggering.
- `sampling.py`: grouping, clock phase, and Eq. (2).
- `quantize.py`: Eqs. (3)–(5).
- `noise_only.py`: Eq. (6), codes for noise-only channels, and `noise_statistics`, which gives, from the bin powers $P_k$ of Eq. (6), the $\sigma$ of each spectrum after sampling ($\sigma^2 = \sum_k P_k$) and the correlation of two neighbouring samples $\rho = \sum_k P_k \cos(2\pi k / N) / \sigma^2$ (Wiener–Khinchin), $N$ the length `RECORD` $\cdot K$ of the record a window of $K$ samples is drawn from (Eq. (6)) and $k$ the bin (0 for the constant, the Nyquist frequency for the last); $\rho$ is given for each window length $K$, $\sigma$ does not depend on it; without noise power $\sigma = 0$ and $\rho = 1$. `baseline_rms` gives the rms $\sigma_b$ of the mean of the first $N_{\text{base}}$ samples (the baseline), $\sigma_b^2 = \sum_k P_k \bigl[\sin(N_{\text{base}}\omega_k/2) / (N_{\text{base}} \sin(\omega_k/2))\bigr]^2$ with $\omega_k = 2\pi k/N$ (the Fejér kernel), one for each window length $K$; without noise power $\sigma_b = 0$.
- `conditional_noise.py`: Eqs. (8)–(10): `stationary_autocovariance`, `require_fixed_range_settings`, `sample_truncated_standard_normal_ge`, and `sample_conditional_noise_volts` (returning a frozen `ConditionalNoiseSample`: the windows `waveforms` ($(M, n)$, $\text{V}$), `exceedance_counts` ($K$), `expected_exceedances` ($S$), `inv_k`, and `envelope_weights` ($S/K$)); no stage calls it by default.
- `digital_waveforms.py`: `DigitizedWriter` writes one event at a time. Scripts and tests can append a single event with `append_digitized`. `read_digitized` reads the file. Reading refuses a code outside the $0$ to $2^N-1$ of the file's `bits`, a `pulse_edge` that is not one text per electrode or holds a value other than `"rising"` and `"falling"`, a `range_from` that is not one UTF-8 text or not a source the file can have (`"config"`, `"waveforms"`, or `"none"` for a real ADC, `"ideal"` for an ideal file), a file with codes that declares `range_from = "none"`, a `"none"` file whose `lsb_V` and `offset_V` are not both NaN, a `bits`, `channels`, or `range_beyond` that is not one integer other than a boolean, a `pre_window`, `sampling_period`, `lsb_V`, or `offset_V` that is not one real number other than a boolean (checked as the file stores it, so a complex number, text, or an array is never converted), a `pre_window` that is not finite and non-negative, a `sampling_period` that is not finite and positive, a real ADC's `bits` outside 1 to 15 or `channels` below 1, and, for a real ADC whose range is set (`range_from` not `"none"`), an `lsb_V` that is not finite and positive, an `offset_V` that is not finite, or an `lsb_V`, `offset_V`, and `bits` whose `rails_V` are not both finite and on either side of `offset_V`, naming the file, the slot, the electrode, the given value, and the range it must lie in; a direction that is not one of the two is never taken for falling. `rails_V` gives the voltage interval the file represents, $[\texttt{offset\_V} - \texttt{lsb\_V}\cdot 2^N/2,\ \texttt{offset\_V} + \texttt{lsb\_V}\cdot 2^N/2]$. `require_representable` checks a level at the trigger entry, with the rule in [trigger](trigger.md#algorithm); `require_reachable_amplitude` checks a threshold at the reconstruction entry, with the rule in the [event reconstruction stage](../stages/reconstruction.md).
- `job.py`: frozen dataclass `DonorWindows(dt, event, t0, count)` and `write_digitized`, which converts a job's `readout` file to digital waveforms through `DigitizedWriter`, the electrodes not stored in an event filled as noise-only channels; given `others` (the readout files of the other positions or pre-computed `DonorWindows`), the events they hold and this file does not are merged in event order as windows of pure noise (readout file paths are read through `read_windows` only: what the digitizer is given is the bin width `dt` and the event number, `t0` and window length of each event; to check them it also reads the column `stored` and the shapes of the datasets `index` and `voltage`; no voltage sample is read), and the attributes `noise_rms_V` from `noise_statistics`, `noise_count`, the window lengths of the file (augmented with any `extra_noise_counts`), and `noise_correlation`, one row per length, are written, with `noise_baseline_rms_V` from `baseline_rms`, one row per length ($N_{\text{base}} = \lfloor T_{\text{pre}}/T_{\text{s}}\,(1+10^{-12})\rfloor$, $T_{\text{pre}}$ the `pre_window` of the `readout`); the noise spectra are read only where noise is drawn (an event of `others` this file does not hold, or an event that did not store every electrode), or when `force_noise_stats=True` and at least one event is written (so lazy pre-screening still writes noise statistics even when every retained event of the screened slot has a signal).
- `draw.py`: plots for this stage.
- `regincr.py` is a legacy `pymtl3` example of an 8-bit register incrementer, retained as a digital-logic reference.

## Interface

### Settings

This module uses the keys of the component: `channels`, `bits`, `max_sampling_rate_GSps`, `response`, `bandwidth_GHz`, and `aperture_jitter_ps`; see [digitizer component](../components/digitizer.md#key-meanings) for their units and meanings. The sampling rate, full scale, and range center `sampling_rate_GSps`, `full_scale_V`, and `offset_V` come from the `digitizer` section of the experiment.

### Input

`readout.h5` of the `readout` node (`readout.<position>.h5` in the same node for multi-position experiments), written by the [electronics readout stage (`stages/readout`)](../stages/readout.md): this module uses attributes `electrodes`, `dt` ($\text{s}$), `pulse_edge`, and `pre_window` ($\text{s}$), and datasets `event`, `t0` ($\text{s}$), `count`, `stored`, `index`, and `voltage` ($\text{V}$).

Noise-only channels additionally require:

- **Noise spectrum asset**: a device, bias, and amplifier chain uniquely determine the noise spectrum $S_V(f)$ of each output, computed by `readout` and shared across experiments; read-only for this module. One spectrum per output (frequencies and amplitude spectral density), covering $10^3\ \text{Hz}$ up to the Nyquist frequency $1/(2\Delta t)$ of the `readout` time step, the same noise content as that of channels going through `readout`.
- **Readout files of the other positions** (multi-position experiments): for the events they hold and this file does not, all electrodes of this position take the noise-only path.

### Output: `digitizer.h5`

The digitizer stage writes this module's output to `nodes/digitizer/<node_id>/digitizer.h5` (`digitizer.<position>.h5` in the same node for multi-position experiments), following the sparse storage layout of `readout` waveform files: storing every electrode of each event: those with waveforms saved in the `readout` file, the rest as noise-only channels.

For a batch, use `with DigitizedWriter(path, electrodes, attributes, pulse_edge) as writer` and call `writer.append(record)` for each event. The first append checks the existing header or creates the file. Subsequent appends reuse the open HDF5 file and datasets. Each append validates the entire event before writing directly to the columns. If a write fails, the writer restores the previous lengths of the extended columns. Use `writer.create()` to create an empty file even when there are no events. The job entry point and `create_digitized` use `writer.create(overwrite=True)` to replace the output file. Calling `create` or `append` or re-entering the context after closing the writer raises `ValueError` with the file path.

**File Attributes**

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | variable-length string array | none | Readout channel names, copied verbatim from the `readout` file |
| `sampling_period` | `float64` | $\text{s}$ | Sampling period $T_s$ |
| `lsb_V` | `float64` | $\text{V}$ | Voltage per code step $\text{LSB}$ |
| `offset_V` | `float64` | $\text{V}$ | Center of the range $V_{\text{off}}$ |
| `range_from` | string | none | Where the range came from: `"config"`, `"waveforms"`, `"ideal"`, or `"none"` |
| `ideal` | boolean | none | Whether the ideal oscilloscope wrote the file; when true the file stores `voltage` and no `code` |
| `range_beyond` | integer | events | Events with sampled extrema outside `lower` or `upper` when the waveforms set the range; 0 when `range_from` is `"config"`, `"ideal"`, or `"none"` |
| `bits` | integer | bits | ADC bit depth $N$ |
| `channels` | integer | count | Number of channels per unit |
| `pre_window` | `float64` | $\text{s}$ | Pre-window length, copied verbatim from the `readout` file |
| `pulse_edge` | variable-length string array | none | Pulse direction corresponding one-to-one with `electrodes`, copied verbatim from the `readout` file |
| `device` | string | none | Name of the digitizer component used |

When reading an older fixed-range sparse `digitizer.h5` that has complete, valid core attributes (finite `pre_window >= 0`, finite `sampling_period > 0` and `lsb_V > 0`, finite `offset_V`, positive integer `bits` in 1–15 and `channels`, non-empty `device`, valid `electrodes`, and matching `pulse_edge`) but lacks both `range_from` and `range_beyond`, `read_digitized` treats it as the fixed-range layout with `range_from = "config"` and `range_beyond = 0`; missing only one of the two or any missing or invalid core attribute still raises an error.

**Datasets**

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | none | Event ID |
| `count` | `(events,)`, `int64` | samples | Number of samples $K$ per electrode for the event |
| `stored` | `(events,)`, `int64` | count | Number of electrodes with stored digital waveforms in the event |
| `index` | `(sum(stored),)`, `int64` | none | 0-based index of each stored electrode in `electrodes`, partitioned by `stored` across events |
| `t0` | `(sum(stored),)`, `float64` | $\text{s}$ | Time of the first sample $t_0 + \varphi$ for that electrode; electrodes on the same instrument share the same value |
| `noise_only` | `(sum(stored),)`, `bool` | none | Whether that electrode is a noise-only channel |
| `clipped` | `(sum(stored),)`, `int64` | samples | Number of original voltages on that electrode outside $[V_-,V_+)$ |
| `code` | `(sum(stored * count),)`, `int16` | none | Codes $c$, flattened in order of events and stored electrodes, with each electrode occupying `count` samples of its event; a real digitizer only |
| `voltage` | `(sum(stored * count),)`, `float64` | $\text{V}$ | Stored voltages, flattened as `code`; an ideal digitizer only (`file.attrs["ideal"]` is true) |

Codes are converted back to voltage via Eq. (5); the time of the $k$-th sample on an electrode is that electrode's `t0` $+ k\cdot$`sampling_period`. An ideal file stores the voltage directly and has no `code` dataset.

Reading and appending check the file layout: a written `ideal` must be a boolean scalar, and a missing one is taken as `False`; a `False` file holds only `code` (16-bit signed integers), a `True` file only `voltage` (64-bit floats), either byte order is read and returned in native order; the attributes of a `True` file must be the values given in [Ideal Oscilloscope](#ideal-oscilloscope), its `voltage` finite, and its `clipped` all 0. `range_from` is compared by content, whether a variable- or a fixed-length string. Each `clipped` value is checked before it is written and must be a whole number from 0 to $2^{63}-1$; a boolean or an array of dates or durations is not one; a negative `clipped` is an error on reading too. Writing checks the given settings by the rules of reading before the file is created, so a refused first append leaves no file; appending to a file checks its attributes by the same rules before any dataset is extended, so a refused append adds nothing. Anything else is an error. New files are created with HDF5 `track_order=True` so dense attribute storage holds multi-channel, multi-length attributes such as `noise_correlation` and `noise_baseline_rms_V` beyond the 64 KiB object-header message limit; existing files written without that option are still read unchanged.

Each event has nonnegative integer `count` and `stored` values. `index`, `t0`, `clipped`, and `noise_only` each have `sum(stored)` rows, and the waveform dataset (`code` for a real digitizer or `voltage` for an ideal digitizer) has `sum(stored * count)` samples. Within an event, `index` contains distinct integers in `[0, len(electrodes))`. Boolean and floating-point indices are invalid. Each stored waveform has exactly one finite real `t0`. Reading rejects invalid counts, missing or extra rows, and invalid values with a `ValueError` that gives the path and the event ID when identifiable. Appending an event first checks its waveform electrode names and `t0` values.

`write_digitized` enforces the same index rules for noise-only channels. An electrode can store one waveform per event.

### Plot Output

See [Figures](../supports/figures.md) for style, file names, and locations.

- `samples_<event>`: one for each of the first `plots` events that store waveforms. Each electrode going through `readout` has one line (the band-limited analog waveform, drawn at the bin centres of `readout`) and points of the same colour (the voltages converted back from codes by Eq. (5), or the stored voltages of an ideal digitizer, drawn at their sampling times); the horizontal axis is time ($\text{ns}$), the vertical axis voltage ($\text{mV}$), and the legend gives the electrode names. Noise-only channels have no analog waveform and are not drawn here. The `samples_<event>` figures of a node share one time window, which does not move with the peak of one event: it runs from the earliest start to the latest end of the `readout` records of the node, so every figure shows the whole record. The window follows from the `readout` file of the node alone, whichever events are drawn.
- `adc_code`: for a real digitizer, one per node when `plots` is greater than `0`; an ideal digitizer has no codes and draws none. One panel per channel (at most $4$ in a row), titled with the channel name `CH<n>` (the $n$-th electrode in the order of `readout`, the channel name of the [trigger](trigger.md)); a panel is the histogram of the codes of all samples of its channel in the node, one bin per code ($0$ to $2^N - 1$), including the codes of noise-only channels; the horizontal axis is titled `ADC code`, and the count axis is titled `Samples` because a bin counts samples rather than events, linear with integer ticks only. An event contributes the $K$ samples of each electrode it stores, so a bin counts samples. Clipped samples pile up at code $0$ or code $2^N - 1$.

## References

- [1] Keysight Technologies, “Infiniium MXR-Series Oscilloscopes (A-Series)”, Data Sheet 7120-1115.EN, https://www.keysight.com/us/en/assets/7120-1115/data-sheets/Infiniium-MXR-Series.pdf
- [2] M. Shinagawa, Y. Akazawa, T. Wakimoto, “Jitter analysis of high-speed sampling systems”, IEEE J. Solid-State Circuits 25 (1990) 220, doi:10.1109/4.50307
- [3] W. R. Bennett, “Spectra of Quantized Signals”, Bell Syst. Tech. J. 27 (1948) 446, doi:10.1002/j.1538-7305.1948.tb01340.x
- [4] C. P. Robert, “Simulation of truncated normal variables”, Statistics and Computing 5 (1995) 121, doi:10.1007/BF00143942
