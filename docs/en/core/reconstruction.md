# Event Reconstruction (`core/reconstruction`)

`src/raser/core/reconstruction/` takes the events recorded by the [trigger stage](../stages/trigger.md): it reads the waveforms of the events listed in `trigger.h5` from `digitizer.h5` written by [digitization](digitizer.md) (converting quantized `code` back to voltage using `lsb_V` and `offset_V` for a real digitizer, or reading `voltage` directly for an ideal digitizer, in $\text{V}$), and assigns the $k$-th sample the time `t0 + k·sampling_period` ($\text{s}$). For each waveform, the package subtracts the pre-pulse baseline and estimates the electronic baseline noise, inverts negative pulses to positive pulses according to the chosen trigger edge of each electrode, extracts peak amplitude, leading-edge time-over-threshold arrival time (`ToA`), time-over-threshold duration (`ToT`), center-of-gravity time over threshold (`CoG`), positive main-lobe integral area (`area`), constant-fraction discrimination (`CFD`), and multi-electrode cluster size and spatial center of gravity, and writes `reconstruction.h5` (`reconstruction.<position>.h5` for multi-position experiments; it also retains the standalone single-event class `InputWaveform` for external Python scripts, which the simulation chain does not call). The output event summary table `EventTable` is passed to [statistical analysis](analysis.md).

## Physics

### Baseline Subtraction and Polarity Inversion

Discrete voltage waveforms produced by readout electronics contain a quiescent front-end DC offset and random electronic noise, and pulses may appear as rising edges (positive pulses) or falling edges (negative pulses) depending on the collected carrier polarity and amplifier inversion. Before feature extraction, the baseline mean and baseline noise (population standard deviation) are computed from the quiescent pre-pulse sample segment, the baseline is subtracted from the raw waveform, and the result is multiplied by the edge polarity sign so that pulses are uniformly converted into positive pulses above baseline:

$$t_i = t_0 + i\,\Delta t \tag{1}$$

$$B = \frac{1}{N_{\text{base}}} \sum_{i=0}^{N_{\text{base}}-1} V_i, \qquad \sigma_{\text{noise}} = \sqrt{\frac{1}{N_{\text{base}}} \sum_{i=0}^{N_{\text{base}}-1} (V_i - B)^2} \tag{2}$$

$$v_i = s_{\text{edge}}\,(V_i - B) \tag{3}$$

where:

- $t_i$: nominal time of the $i$-th sample ($i = 0, 1, \dots, N-1$), $\text{s}$;
- $t_0$: time of the first sample for that electrode (`t0` in `digitizer.h5`, already including clock phase), $\text{s}$;
- $\Delta t$: sampling period (`sampling_period` in `digitizer.h5`), $\text{s}$;
- $V_i$: voltage converted back from the code at the $i$-th sample (`samples`), $V_i = (c_i - 2^{N_{\text{bit}}-1} + 0.5)\cdot$`lsb_V`$ + $`offset_V`, $\text{V}$, where $c_i$ is the code and $N_{\text{bit}}$ is the attribute `bits`;
- $N_{\text{base}} = \lfloor (T_{\text{pre}} / \Delta t)\,(1+10^{-12}) \rfloor$: number of pre-pulse baseline samples, where $T_{\text{pre}}$ is the attribute `pre_window` of `digitizer.h5` ($\text{s}$). The factor prevents the floor operation from dropping a sample when floating-point division rounds an exact integer quotient slightly downward. The time of sample $i$ is the start of the readout waveform plus the clock phase $\varphi \in [0, \Delta t)$ plus $i\Delta t$, so the first $N_{\text{base}}$ samples fall inside the pre-window;
- $B$: pre-pulse baseline mean (`baseline`), $\text{V}$;
- $\sigma_{\text{noise}}$: pre-pulse baseline noise population standard deviation (`noise`), $\text{V}$;
- $s_{\text{edge}}$: trigger-edge polarity factor (dimensionless), given by `EDGE_SIGN`: $+1.0$ for `"rising"` and $-1.0$ for `"falling"`;
- $v_i$: net voltage sample after baseline subtraction and inversion to positive polarity (`net`), $\text{V}$.

Baseline subtraction and noise estimation correspond to `net_pulse(samples, count)` in `event.py`, where `count` is required and comes from `baseline_points(pre_window, dt)` of the expression above, the one function `event_table` and the reconstruction entry share; a complex sample or one that is not finite is an error, so a NaN baseline never turns a pulse into one below threshold. Sample-time computation and polarity inversion are executed in `event_table` of `event_table.py`; the edge direction of each electrode is determined by `chosen_edges`, which retains the `pulse_edge` recorded for each electrode in the input waveform file (derived by the readout chain from the device and electronics) when `reconstruction.edge` is `null`. When the chosen edge is opposite to the actual direction of an electrode's pulse, that electrode's pulse remains below baseline: `amplitude` is the largest sample above baseline—only of the order of noise or overshoot—and is normally below `threshold`, so `above = False` and the timing and area columns are `NaN`; if an overshoot reaches `threshold`, timing quantities are computed from the overshoot. `InputWaveform` assumes its input `voltage` is already a baseline-subtracted positive pulse. For baseline restoration and noise characterization of semiconductor detector pulses, see Ref. [1].

Limitation: when the digitizer takes the `"brickwall"` response, the frequency-domain truncation over the whole record is non-causal, so ringing from the pulse leading edge leaks into the end of the pre-window, with alternating sign; it has a small effect on the baseline mean but raises the estimate of the baseline noise.

### Peak Amplitude and Fixed-Threshold Crossing Timing (ToA and ToT)

Leading-edge fixed-threshold discrimination generates a timestamp when a pulse crosses a preset voltage threshold $V_{\text{th}}$. The maximum sample of the net waveform gives the peak amplitude; searching backward and forward from the peak sample for the first sample below threshold and linearly interpolating along the segment connecting the adjacent samples across the threshold yield the leading-edge time of arrival (`ToA`) and the trailing-edge crossing time, whose difference is the time over threshold (`ToT`):

$$A = v_{i_{\text{peak}}}, \qquad i_{\text{peak}} = \operatorname{argmax}_{0 \le i < N} v_i \tag{4}$$

$$t_{\text{cross}}(V_{\text{th}};\, i_{\text{below}},\, i_{\text{above}}) = t_{i_{\text{below}}} + \frac{V_{\text{th}} - v_{i_{\text{below}}}}{v_{i_{\text{above}}} - v_{i_{\text{below}}}}\bigl(t_{i_{\text{above}}} - t_{i_{\text{below}}}\bigr) \tag{5}$$

$$t_{\text{ToA}} = t_{\text{cross}}\bigl(V_{\text{th}};\, i_{\text{lead}},\, i_{\text{lead}} + 1\bigr) \tag{6}$$

$$t_{\text{ToT}} = t_{\text{cross}}\bigl(V_{\text{th}};\, i_{\text{trail}},\, i_{\text{trail}} - 1\bigr) - t_{\text{ToA}} \tag{7}$$

where:

- $A$: maximum pulse amplitude above baseline (`amplitude`), $\text{V}$;
- $i_{\text{peak}}$: index of the peak sample (`peak`, dimensionless; on ties for the maximum, the first index is taken);
- $V_{\text{th}}$: fixed voltage threshold (`threshold`), $\text{V}$;
- $i_{\text{below}}, i_{\text{above}}$: indices of adjacent samples straddling the threshold (dimensionless), satisfying $v_{i_{\text{below}}} < V_{\text{th}} \le v_{i_{\text{above}}}$;
- $t_{\text{cross}}$: linearly interpolated time at which the line joining two adjacent samples crosses $V_{\text{th}}$, $\text{s}$;
- $i_{\text{lead}}$: first sample index with $v_i < V_{\text{th}}$ encountered when searching backward from $i_{\text{peak}} - 1$ to $0$ (dimensionless);
- $i_{\text{trail}}$: first sample index with $v_i < V_{\text{th}}$ encountered when searching forward from $i_{\text{peak}} + 1$ to $N - 1$ (dimensionless);
- $t_{\text{ToA}}$: leading-edge threshold-crossing arrival time (`ToA`), $\text{s}$;
- $t_{\text{ToT}}$: duration of the pulse above threshold (`ToT`), $\text{s}$.

Peak amplitude is computed by `get_amplitude` in `event.py`, and threshold-crossing interpolation, arrival time, and time over threshold are computed by `crossing`, `get_ToA`, and `get_ToT`, respectively. Timing calculations run only when $A > 0$ and $A \ge V_{\text{th}}$ (`above = True`); in the example `config.json`, `reconstruction.threshold` is set to `10.0` $\text{mV}$ ($0.01\ \text{V}$ after conversion; see [../stages/reconstruction.md](../stages/reconstruction.md)). For leading-edge discrimination and `ToT` measurement principles, see Refs. [1, 2].

### Constant-Fraction Discrimination (CFD)

Fixed-threshold timing introduces amplitude time walk due to pulse-height fluctuations. Constant-fraction discrimination (`CFD`) sets the discrimination threshold to a fixed fraction $f \in (0, 1)$ of each pulse's peak amplitude, locates the pair of adjacent bins straddling the target height $f A$ on the leading edge before the peak, and linearly interpolates to eliminate time walk from amplitude variations among identically shaped pulses:

$$V_{\text{CFD}} = f\,A = f\,v_{i_{\text{peak}}} \tag{8}$$

$$t_{\text{CFD}}(f) = \begin{cases} t_{i-1}, & v_i = v_{i-1} \\ t_{i-1} + \dfrac{V_{\text{CFD}} - v_{i-1}}{v_i - v_{i-1}}\bigl(t_i - t_{i-1}\bigr), & v_i \ne v_{i-1} \end{cases} \tag{9}$$

where:

- $f$: constant-fraction discrimination fraction (`CFD` or an element of `fractions`, dimensionless), satisfying $0 < f < 1$;
- $A = v_{i_{\text{peak}}}$: peak pulse amplitude, $\text{V}$ (requiring $A > 0$);
- $V_{\text{CFD}}$: constant-fraction trigger target voltage (`target`), $\text{V}$;
- $i$: first sample index satisfying $v_{i-1} \le V_{\text{CFD}} \le v_i$ encountered when searching backward from $i_{\text{peak}}$ to $1$ (dimensionless);
- $t_{\text{CFD}}(f)$: constant-fraction timing timestamp for fraction $f$ (`CFD` or `CFD50`), $\text{s}$.

Constant-fraction timing is computed by `get_CFD50(times, samples, CFD, peak)` in `event.py`. `InputWaveform` defaults to the module constant `CFD = 0.5` (its dictionary key is `cfd_label(CFD)`, that is `"CFD50"`); `electrode_row` (called by `event_table` for every stored electrode) invokes `get_CFD50` for each fraction in `fractions`, which is set to `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` in the example `config.json` (see [../stages/reconstruction.md](../stages/reconstruction.md)). For constant-fraction discrimination principles, see Refs. [1, 3].

### Center-of-Gravity Time (CoG) and Pulse Integrals (area and charge)

The temporal concentration of a pulse is characterized by the center of gravity (`CoG`) over the interval above threshold, while the total pulse strength is characterized by the main-lobe integral area (`area`) or the sum of absolute discrete samples (`charge`). Starting from the peak index $i_{\text{peak}}$, the code expands leftward and rightward across the contiguous interval $[i_{\text{first}}^{\text{th}},\, i_{\text{last}}^{\text{th}}]$ where $v_i \ge V_{\text{th}}$ and the contiguous positive main-lobe interval $[i_{\text{first}}^{0},\, i_{\text{last}}^{0}]$ where $v_i > 0$, evaluating:

$$t_{\text{CoG}} = \frac{\sum_{i = i_{\text{first}}^{\text{th}}}^{i_{\text{last}}^{\text{th}}} t_i\,v_i}{\sum_{i = i_{\text{first}}^{\text{th}}}^{i_{\text{last}}^{\text{th}}} v_i} \tag{10}$$

$$S_{\text{area}} = \Delta t \sum_{i = i_{\text{first}}^{0}}^{i_{\text{last}}^{0}} v_i \tag{11}$$

$$Q_{\text{sum}} = \sum_{i = 0}^{N - 1} |v_i| \tag{12}$$

where:

- $i_{\text{first}}^{\text{th}}, i_{\text{last}}^{\text{th}}$: start and end sample indices of the contiguous interval containing $i_{\text{peak}}$ with $v_i \ge V_{\text{th}}$ (dimensionless);
- $t_{\text{CoG}}$: sample-weighted center-of-gravity time over the interval above threshold (`CoG`), $\text{s}$;
- $i_{\text{first}}^{0}, i_{\text{last}}^{0}$: start and end sample indices of the contiguous positive main lobe containing $i_{\text{peak}}$ with $v_i > 0$ (above baseline) (dimensionless);
- $S_{\text{area}}$: rectangular numerical integral area of the positive main lobe (`area`), $\text{V}\cdot\text{s}$;
- $Q_{\text{sum}}$: discrete sum of absolute sample values across the entire waveform (`InputWaveform.charge`), $\text{V}$.

Center-of-gravity time is computed by `get_CoG` in `event.py` and main-lobe integral area by `lobe_area` in `event_table.py`; both are called by `electrode_row` when $A > 0$ and $A \ge V_{\text{th}}$. The discrete absolute sum Eq. (12) is computed by `get_charge` in `event.py` and is used only by `InputWaveform`. For pulse integration and centroid timing measurements, see Ref. [1].

### Multi-Electrode Clustering and Spatial Center of Gravity (cluster)

When charge sharing or capacitive coupling occurs between adjacent readout electrodes, a single incident particle induces above-threshold signals on multiple neighboring electrodes. Multi-electrode clustering takes electrodes whose positive amplitude reaches the seed threshold $V_{\text{amp}}$ as seeds and merges each seed together with its immediate neighbors (by default differing by $1$ in the electrode list index, or one-hop physical-topology neighbors for devices with `resistive_layer`) whose positive amplitude reaches the neighbor threshold into the cluster member set $\mathcal{M}$, from which the cluster electrode count, summed feature, 1D electrode-index center of gravity, and spatial error relative to the true hit position are calculated:

$$N_{\text{clu}} = |\mathcal{M}|, \qquad W_{\text{clu}} = \sum_{j \in \mathcal{M}} w_j, \qquad x_{\text{clu}} = \frac{\sum_{j \in \mathcal{M}} j\,w_j}{\sum_{j \in \mathcal{M}} w_j} \tag{13}$$

$$\Delta x_{\text{clu}} = x_{\text{clu}} - \frac{x_{\text{true}}}{p_x} \tag{14}$$

where:

- $\mathcal{M}$: set of readout electrode indices merged into the cluster (starting from $0$, dimensionless);
- $w_j$: feature weight of electrode $j$ (peak amplitude $A_j$ [$\text{V}$] in `cluster` of `event_table.py`; separately `ToT` [$\text{s}$], `amplitude` [$\text{V}$], or `charge` [$\text{V}$] in `InputWaveform` of `event.py`);
- $N_{\text{clu}}$: number of electrodes in the cluster (`cluster_size`), count;
- $W_{\text{clu}}$: sum of the feature over all member electrodes in the cluster (aggregated `"ToT"`, `"amplitude"`, `"charge"` in `InputWaveform`), in the same units as $w_j$;
- $x_{\text{clu}}$: 1D weighted center of the cluster (`cluster_center` or `gravity_center_*`), in units of electrode index starting from $0$ (dimensionless);
- $x_{\text{true}}$: true $x$ coordinate of the incident particle (`original_x`), in the same units as the electrode pitch $p_x$ (`pitch_x`);
- $\Delta x_{\text{clu}}$: difference between the reconstructed electrode center of gravity and the normalized true coordinate (`gravity_center_*_error`), in units of electrode pitch $p_x$ (dimensionless).

Clustering in the job-level event table is computed by `cluster(amplitudes, threshold, amplitude_threshold, *, neighbors=None)` in `event_table.py`, which outputs $N_{\text{clu}}$, the amplitude-weighted $x_{\text{clu}}$, and the seed index `cluster_seed` (passing one-hop physical-topology `neighbors` for `resistive_layer` devices); in the example `config.json`, both `reconstruction.amplitude_threshold` and `reconstruction.threshold` are set to `10.0` $\text{mV}$ (see [../stages/reconstruction.md](../stages/reconstruction.md)); downstream statistical analysis reads the event-table columns directly without recomputing event by event through `InputWaveform`. The standalone single-event class `InputWaveform` calls `get_total_amp` and `get_gravity_center_and_cluster_size` in `event.py` to evaluate Eq. (13), computes position errors via Eq. (14) in `get_total_data`, and obtains `ToA` and `cfd_label(CFD)` via `get_conjoined_time`; external scripts may pass its `data` dictionary to `WaveformStatistics.fill_data` in [statistical analysis](analysis.md). For charge sharing and centroid position reconstruction in microstrip detectors, see Ref. [4].

### Pixel Clusters

On an independent pixel device (`electrodes == "pixel"` without `resistive_layer`), clusters are found on the 2D pixel array: pixels with positive weight at or above threshold are grouped by eight-neighbor connectivity, and only a group holding a seed pixel (positive weight reaching the seed threshold $V_{\text{amp}}$) counts as a cluster; the cluster position is the arithmetic mean of the geometric centers of its pixels, and the hit time of this layer is the timing of the pixel with the largest amplitude in the cluster (the seed) (2D multi-pad `resistive_layer` devices do not use eight-neighbor pixel clustering and do not carry `clusters` or `cluster_pixels`; they use the resistive-layer axial 4-neighbor topology and amplitude-weighted geometric centroids below):

$$(x_p, y_p) = \bigl(x_0+(i_x+0.5)\,p_x,\ y_0+(i_y+0.5)\,p_y\bigr), \qquad (\bar{x}_c, \bar{y}_c) = \frac{1}{n_c}\sum_{m=1}^{n_c}(x_{p,m}, y_{p,m}) \tag{15}$$

Deposit reconstruction centers the pixel array on the device plane, with origin $x_0=(L_x-n_xp_x)/2$, $y_0=(L_y-n_yp_y)/2$. Here $L_x,L_y$ are the device lengths and $n_x,n_y$ are the pixel counts. Clustering directly from waveform arrays uses $(0,0)$ by default.

where:

- $i_x, i_y$: pixel column and row indices (starting from $0$); the electrode list index is $k = i_x\,n_y + i_y$, where $n_y$ is the device's `y_ele_num`;
- $p_x, p_y$: device pixel pitches `p_x` and `p_y`, $\mu\text{m}$;
- $n_c$: number of pixels in the cluster, count;
- $(\bar{x}_c, \bar{y}_c)$: cluster position in device coordinates, $\mu\text{m}$.

Implemented in `pixel_clusters.py`. The seed, the cluster position, and the hit time are quantities of this device alone; joining the clusters of several devices into a track is done in [statistical analysis](analysis.md).

## Algorithm

### Built-in Constants

The table below lists all built-in constants and hard-coded values in `event.py` and `event_table.py`. All are module constants or hard-coded literals inside functions, with no corresponding keys in device or component files:

| Constant or Hard-Coded Name | Value (by Case) | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `MILLIVOLT` | `1.0e-3` | $\text{V/mV}$ (commented as `V` in code) | `event_table.py`: multiplier used by `tabulate` to convert `threshold` and `amplitude_threshold` from $\text{mV}$ to $\text{V}$ |
| `COORDINATE_TOLERANCE_UM` | `1.0e-9` | $\mu\text{m}$ | `event_table.py`: coordinate equality tolerance used when grouping 2D resistive-layer pads into axial rows and columns for 4-neighbor adjacency |
| `EDGE_SIGN` | `"rising"`: `1.0`; `"falling"`: `-1.0` | dimensionless | `event_table.py`: polarity multiplier that flips the baseline-subtracted waveform `net` into a positive pulse |
| `CFD` | `0.5` | dimensionless | `event.py`: default constant-fraction timing fraction in the `InputWaveform` constructor |
| `cfd_label(fraction)` | `f"CFD{100 * float(fraction):g}"` | none | `event.py`: key name of a constant-fraction timing result; the fraction is first made a Python `float` (an `np.float32` fraction has the key of the `float64` value the table stores for it), then the percentage is taken to six significant digits (`"CFD50"` for `0.5`, `"CFD12.5"` for `0.125`); `InputWaveform.data` uses `cfd_label(CFD)` |
| `EVENT_COLUMNS` | `("event", "selected", "cluster_size", "cluster_center", "cluster_seed")` | none | `event_table.py`: tuple of per-event 1D dataset column names in `EventTable` |
| `ELECTRODE_COLUMNS` | `("traced", "baseline", "noise", "amplitude", "above", "ToA", "ToT", "CoG", "area")` | none | `event_table.py`: tuple of per-event, per-electrode 2D dataset column names in `EventTable` |
| `KINDS` | `"event"`, `"cluster_size"`, `"cluster_seed"`: `"int64"`; `"selected"`, `"traced"`, `"above"`: `"bool"`; default for remaining columns: `"float64"` | none | `event_table.py`: NumPy dtype mapping used by `event_table` for each column |
| `InputWaveform` multi-electrode seed thresholds | `ToT` clustering: `10e-9`; `amplitude` clustering: `amplitude_threshold`; `charge` clustering: `0.0` | $\text{s}$ / $\text{V}$ / $\text{V}$ | `event.py`: hard-coded thresholds passed by `InputWaveform.get_total_data` to `get_total_amp` and `get_gravity_center_and_cluster_size` |

### Per-Electrode Edge Determination and Input Validation

Before building the event table, the program determines each electrode's pulse edge through `chosen_edges` and validates all input arguments at the entry of `event_table`:

1. **Determine one edge per electrode (`chosen_edges(given, derived, electrodes)`)**:
   - If `given is None`, retain the derived edge list recorded per electrode in the readout file `list(derived)` and return an empty note list `notes = []`.
   - If `given` is not `None` and is not a key of `EDGE_SIGN` (i.e., not the string `"rising"` or `"falling"`; a list, a dict or another unhashable value counts too), raise `ValueError("edge <given!r>: the thresholds are set on a rising (positive pulses) or a falling (negative pulses) edge")`.
   - If `given` is `"rising"` or `"falling"`, set every electrode's edge to `[given] * len(electrodes)`; iterate over `zip(electrodes, derived)` and, for every electrode where `edge != given`, append the notice `"edge <given> given for <name>, whose pulse is <edge>: its pulses are not seen as the readout makes them"` to `notes` and return it (`tabulate` prints each notice without aborting the run).
2. **Validate the electrode edge list (`event_table`)**: Check that `edges` satisfies `len(edges) == len(waveforms.electrodes)` and that every entry belongs to `EDGE_SIGN`. Otherwise raise `ValueError("edges <edges>: one of rising or falling for each of <waveforms.electrodes>")`. After validation, build the per-electrode polarity sign list `polarity = [EDGE_SIGN[edge] for edge in edges]` and electrode-name index map `place = {name: k for k, name in enumerate(waveforms.electrodes)}`.
3. **Validate fractions (`constant_fractions`).** Accept finite `numbers.Real` values, including `np.float32` and `np.float64`, whose `float` values lie strictly inside `(0, 1)`. Reject `bool` and `np.bool_`. Invalid values raise `ValueError("fractions <wrong>: a constant fraction lies between 0 and 1")`. `cfd_labels` names each `CFD<percent>` key using six significant digits of the percentage. Repeated keys raise `ValueError("fractions <fractions>: two of them have the same key among <labels>")`.
4. **Validate non-empty event list (`event_table`)**: If `not waveforms.events` (the input `Waveforms` object holds no events), raise `ValueError("the readout holds no event")`.
5. **Compute the number of baseline samples (`event_table`)**: $N_{\text{base}} = \lfloor T_{\text{pre}}/\Delta t\,(1+10^{-12}) \rfloor$, where $T_{\text{pre}}$ is `waveforms.pre_window` and $\Delta t$ is `waveforms.dt`; the factor $(1+10^{-12})$ prevents quotients that are exactly integers, such as `15e-9/62.5e-12`, from landing at `239.999…` in floating point. If $N_{\text{base}} < 2$, raise `ValueError("the baseline before the pulse holds <N_base> samples of <Ts> s in pre_window <T> s: lengthen readout.pre_window_ns")`, where `<Ts>` is the sampling period and `<T>` is `pre_window`, both in Python's `:g` format.

When building an event row, electrode names must belong to the file's `electrodes`, occur once per event, and match the voltage matrix rows. Readout waveforms can share a single finite real `t0` for the event. Per-waveform starts require exactly one finite real `t0` for every waveform. On failure, `ValueError` gives the event ID and the source file path when supplied by the caller.

### Single-Electrode Baseline Subtraction, Edge Search, and Interpolated Feature Extraction

`event_table` iterates over each event `record` in `waveforms.events` (with total electrode count $W = \text{len}(\text{waveforms.electrodes})$ and sample count $N = \text{record.voltage.shape}[1]$ for the current event), processing electrode waveforms in the following order:

1. **Compute sample times and prefill untraced electrodes**: For each stored electrode (already converted to voltage from `code` for a real digitizer or read directly from `voltage` for an ideal digitizer), compute the length-$N$ sample-time array `times = t0 + np.arange(N) * waveforms.dt` by Eq. (1), where `t0` is that electrode's `t0` in `digitizer.h5` and `waveforms.dt` is `sampling_period`. Initialize all $W$ electrodes with the untraced default dictionary `untraced`: `traced = False`, `above = False`, and `NaN` for all numeric columns (`baseline`, `noise`, `amplitude`, `ToA`, `ToT`, `CoG`, `area`) and all `len(fractions)` `CFD` values. Electrodes absent from `record.electrodes` (channels whose waveforms were not saved by the readout stage) keep this default state.
2. **Subtract the baseline of $N_{\text{base}}$ samples in the pre-window and compute noise (`net_pulse(samples, baseline_points)`, with `baseline_points` set to $N_{\text{base}}$)**: For each stored electrode `name` (at global column index $k = \text{place}[\text{name}]$) and sample array `samples` in `zip(record.electrodes, record.voltage)`:
   - Raise `ValueError("samples of type <dtype>, not real voltages")` for complex `samples`, else convert `samples` to a `float64` array;
   - If $\text{len}(\text{samples}) \le \text{baseline\_points}$ (i.e., $N \le N_{\text{base}}$), raise `ValueError("<len(samples)> samples, not more than the <baseline_points> of the baseline")`;
   - Before any mean is taken, check every sample and, at the first one that is not finite, raise `ValueError("sample <i> of <len(samples)> is <value>, not a finite voltage")`;
   - Compute the mean `baseline = samples[:baseline_points].mean()` and population standard deviation `noise = samples[:baseline_points].std()` (`ddof=0`) over the first $N_{\text{base}}$ points, obtaining `net = samples - baseline`.
3. **Invert pulse polarity and locate the peak (`get_amplitude`)**: Multiply the net waveform by the electrode's edge sign, $\text{net}^{+} = \text{polarity}[k] \cdot \text{net}$, and pass it to `electrode_row`. Call `get_amplitude` to find `peak = int(np.argmax(net+))` and `amplitude = net+[peak]`.
4. **Threshold check and below-threshold rejection (`electrode_row`)**:
   - Set `above = True` and execute steps 5 through 9 when `amplitude > 0` and `amplitude >= threshold`.
   - Otherwise set `above = False`, retain the measured amplitude and set `ToA`, `ToT`, `CoG`, `area`, and all `CFD` values to `NaN`. A flat zero waveform follows this path at `threshold = 0` and skips the time-centroid calculation.
5. **Leading-edge threshold search and linear interpolation (`get_ToA` and `crossing`)**:
   - Step backward from $i = \text{peak} - 1$ down to $0$ by $-1$;
   - At the first index $i$ with $\text{net}^{+}[i] < \text{threshold}$, immediately call `crossing(times, net+, threshold, below=i, above=i + 1)`: because $i$ is the first sample below threshold looking backward from the peak, $\text{net}^{+}[i+1] \ge \text{threshold}$ and the denominator $\text{net}^{+}[i+1] - \text{net}^{+}[i] > 0$ are guaranteed, returning the linearly interpolated crossing time via Eqs. (5) and (6);
   - **Rejection case**: If $\text{peak} = 0$, or if $\text{net}^{+}[i] \ge \text{threshold}$ all the way down to $i = 0$ (the pulse is already above threshold at the first bin center with no rising crossing), `get_ToA` returns `None` and `electrode_row` records `ToA` as `NaN`.
6. **Trailing-edge threshold search and `ToT` calculation (`get_ToT`)**:
   - Internally call `start = get_ToA(times, net+, threshold, peak)`; if `start is None` (no leading-edge crossing), return `None` immediately;
   - Otherwise step forward from $i = \text{peak} + 1$ up to $N - 1$ by $+1$;
   - At the first index $i$ with $\text{net}^{+}[i] < \text{threshold}$, call `crossing(times, net+, threshold, below=i, above=i - 1)` to find the trailing-edge crossing time and return its difference with `start` (here `below = i`, `above = i - 1`, so the fraction `part` $\in (0, 1]$ multiplies the negative time difference $\text{times}[i-1] - \text{times}[i] = -\Delta t$, placing the crossing between $\text{times}[i-1]$ and $\text{times}[i]$);
   - **Unfallen case**: If $\text{peak} = N - 1$, or if the waveform never drops below `threshold` up to the end $i = N - 1$, `get_ToT` returns `None`. Both `None`s are recorded as `NaN` by `electrode_row`; `InputWaveform` records them as `None`, and in a multi-strip event as soon as one strip above threshold has no `ToT`, the `ToT`, `gravity_center_ToT`, and `gravity_center_ToT_error` computed from `ToT` in `data` are all `None` and `cluster_size_ToT` is `0`.
7. **Above-threshold interval expansion and center-of-gravity time (`get_CoG`)**:
   - Initialize `first = peak`, `last = peak`;
   - Decrement `first` while $\text{first} > 0$ and $\text{net}^{+}[\text{first} - 1] \ge \text{threshold}$; increment `last` while $\text{last} < N - 1$ and $\text{net}^{+}[\text{last} + 1] \ge \text{threshold}$;
   - Slice `weights = net+[first:last + 1]` and return `np.sum(times[first:last + 1] * weights) / np.sum(weights)` per Eq. (10).
8. **Positive main-lobe expansion and integral area (`lobe_area`)**:
   - Initialize `first = peak`, `last = peak`;
   - Decrement `first` while $\text{first} > 0$ and $\text{net}^{+}[\text{first} - 1] > 0$; increment `last` while $\text{last} < N - 1$ and $\text{net}^{+}[\text{last} + 1] > 0$;
   - Return `float(np.sum(net+[first:last + 1]) * dt)` per Eq. (11).
9. **Constant-fraction search and linear interpolation (`get_CFD50`)**:
   For each fraction `part` in `fractions`:
   - Compute the target height $\text{target} = \text{net}^{+}[\text{peak}] \cdot \text{part}$;
   - **Non-positive peak rejection case**: If $\text{net}^{+}[\text{peak}] \le 0$ (possible only when `threshold <= 0`), return `None` and record the corresponding `CFD` entry as `NaN`;
   - Otherwise step backward from $i = \text{peak}$ down to $1$ by $-1$, take adjacent samples $\text{previous\_content} = \text{net}^{+}[i - 1]$ and $\text{content} = \text{net}^{+}[i]$, and test the closed-interval condition $\text{previous\_content} \le \text{target} \le \text{content}$:
     - If satisfied and $\text{content} == \text{previous\_content}$, return the left bin timestamp `times[i - 1]`;
     - If satisfied and $\text{content} \ne \text{previous\_content}$, return the linearly interpolated crossing time per Eq. (9);
   - **Miss rejection case**: If no adjacent pair down to $i = 1$ satisfies $\text{net}^{+}[i - 1] \le \text{target} \le \text{net}^{+}[i]$ (for instance, the first bin is already above `target`), return `None` and record the corresponding `CFD` entry as `NaN`.

### Multi-Electrode Clustering and Event Selection Rules

After computing all electrode rows for an event, `event_table` extracts `amplitudes = [row["amplitude"] for row in rows]` and calls `cluster(amplitudes, threshold, amplitude_threshold, neighbors=neighbors)`:

1. **Find candidate seed electrodes.** A candidate has finite positive amplitude that reaches `amplitude_threshold`.
2. **Merge immediate above-threshold neighbors.** By default (`neighbors=None`), merge every candidate with its immediate column neighbors ($k - 1$ and $k + 1$) whose finite positive amplitude reaches `threshold`; when an explicit symmetric physical neighbor table `neighbors` is supplied (as for `resistive_layer` devices), merge each candidate with its one-hop physical neighbors in `neighbors[k]` whose finite positive amplitude reaches `threshold`. Sort their indices in ascending order as `members`.
3. **Compute cluster quantities.** For nonempty `members`, use Eq. (13) for the amplitude-weighted center (evaluating directly in normal ranges and falling back to max-weight scaling only when unscaled sums would overflow float64). Store the member electrode index with the largest amplitude in `cluster_seed`, breaking ties by the smallest index. Without members, return `(0, NaN, -1)` and set `selected = False`. A flat zero waveform cannot seed or join a cluster even when both thresholds are zero.
4. **Assemble arrays**: After all events are processed, convert each column to a NumPy array with dtype `KINDS.get(name, "float64")`, reshape `CFD` to the 3D shape `(len(waveforms.events), W, len(fractions))`, and return the wrapped `EventTable`.

By default (`neighbors=None`), `cluster` takes $k - 1$ and $k + 1$ in the 1D electrode list as immediate neighbors, merging all candidate seeds together with their immediate above-threshold neighbors within the same event into a single cluster. For devices with `resistive_layer`, reconstruction strictly separates three independent mechanisms:

1. **Name-bound geometric centroid (mechanism a)**: `resistive_layer_centers(device, electrodes)` reuses `core/device/geometry.py:physical_electrodes` to validate integer RC-node indices, bounds, non-overlap, and exact header electrode completeness, binding each name in `table.electrodes` directly to its physical centre in `device.device_dict["resistive_layer"]` — 1D `strips` gives $x_{\text{ele}}(e) = x_0 + (m_0 + m_1 + 1)p_x/2$ (with `cluster_y = NaN`) and 2D `pads` gives $(x_{\text{ele}}(e), y_{\text{ele}}(e))$ (where $x_0 = (L_x - N_x p_x)/2$, $y_0 = (L_y - N_y p_y)/2$). Over the resolved cluster member set $\mathcal{M}$, the amplitude-weighted geometric centroid $\bar{x} = \sum_{j \in \mathcal{M}} A_j x_{\text{ele}}(e_j) / \sum_{j \in \mathcal{M}} A_j$ (and analogously $\bar{y}$ for 2D pads) is written to `cluster_x` and `cluster_y` ($\mu\text{m}$; `NaN` for unselected events and shape `(0,)` for zero-row tables). This definition works for single-strip, non-uniform, arbitrarily permuted 1D strips and 2D pads without assuming `>= 2` strips, uniform pitch, or monotone column order, while preserving the exact semantics of existing columns (`event`, `selected`, `cluster_size`, `cluster_center`, `cluster_seed`, `amplitude`); it is a linear amplitude-weighted geometric centroid without $\eta$ correction.
2. **Physical-topology neighbor selection (mechanism b)**: `resistive_layer_neighbors(xs, ys, electrodes)` and `resistive_layer_geometry(device, electrodes)` validate non-empty unique names, finite 1D coordinate arrays, and distinct centres, building a column-order-invariant symmetric loop-free physical adjacency table passed to `event_table(..., neighbors=...)` and `cluster_members(..., neighbors=...)` (explicit `neighbors` inputs likewise validate non-boolean integer indices, range, no self-loops, no duplicate edges, and symmetry) — ascending physical $x_{\text{ele}}$ neighbors for 1D `strips`, and axial 4-neighbor adjacency (immediate neighbors along ascending $x$ at constant $y$ and along ascending $y$ at constant $x$ within maximum group span `COORDINATE_TOLERANCE_UM`, refusing chained tolerance ambiguities) for 2D `pads`. This eliminates column-permutation drift under `threshold < amplitude_threshold` and missed cross-index 2D pad neighbors.
3. **$\eta$-calibration and linear-scaling prerequisites (mechanism c)**: requiring `>= 2` strips, monotone physical ordering, and uniform pitch stays exclusively in `core/analysis/eta_position.py` and is not conflated with general resistive-layer geometric centroids.

A threshold above the reachable amplitude of the range, its error and the rule of recording 0 are in Step 5 of [Event Reconstruction Stage](../stages/reconstruction.md#single-job-reconstruction-reconstructionrun-and-reconstruct).

### Single-Event Standalone Reconstruction Class `InputWaveform`

`InputWaveform(voltage, t0, dt, original_x, threshold, amplitude_threshold, pitch_x, pitch_y, CFD=0.5)` (`event.py`) allows Python scripts to extract single-event quantities directly from a baseline-subtracted, positive-polarity 2D voltage matrix `voltage` of shape `(read_ele_num, bins)`:

1. **Single-electrode scan**: Taking `t0` as the left edge of the first time bin and `dt` as the bin width, compute the bin-center timestamps `times = t0 + (np.arange(len(voltage[0])) + 0.5) * dt`. For each electrode $i \in \{0, \dots, \text{read\_ele\_num} - 1\}$, call `get_amplitude(voltage[i])` to obtain `(amplitude[i], peak_time[i])` (where `peak_time[i]` stores the integer peak bin index `peak`):
   - If $\text{amplitude}[i] < \text{threshold}$, reject the electrode, setting `amplitude[i]`, `ToT[i]`, and `charge[i]` to `0` and `ToA[i]` and `CFD50[i]` to `None`;
   - Otherwise call `get_ToA`, `get_ToT`, `get_charge` (computing `np.sum(np.abs(voltage[i]))` via Eq. (12)), and `get_CFD50` (with fraction `CFD`); `get_ToT` returns `None` when the leading edge has no crossing or the pulse does not fall below `threshold` before the record ends, and `ToT[i]` is then `None`.
2. **Multi-channel feature summary (`get_total_data`)**: Initialize `self.data = {}`, unconditionally set `self.data["original_x"] = original_x` at the end, and assign the remaining 14 keys according to three cases:
   - **Below-seed-threshold rejection case ($\max(\text{self.amplitude}) < \text{self.amplitude\_threshold}$)**: Set `"cluster_size_ToT"`, `"cluster_size_amplitude"`, and `"cluster_charge"` to `0`, and set all remaining 11 keys (`"ToA"`, `"ToT"`, `"amplitude"`, `"charge"`, `cfd_label(CFD)`, the 3 `"gravity_center_*"`, and the 3 `"gravity_center_*_error"`) to `None`.
   - **Single-electrode degenerate case ($\max(\text{self.amplitude}) \ge \text{self.amplitude\_threshold}$ and $\text{read\_ele\_num} == 1$)**: Set `"ToA"`, `"ToT"`, `"amplitude"`, `"charge"`, and `cfd_label(CFD)` to the values of electrode `0`; set all 3 `"gravity_center_*"` and all 3 `"gravity_center_*_error"` to `0`; set `"cluster_size_ToT"`, `"cluster_size_amplitude"`, and `"cluster_charge"` to `1`.
   - **Multi-electrode strip case ($\text{read\_ele\_num} > 1$)**:
     - `"ToA"` and `cfd_label(CFD)` call `get_conjoined_time(time_list, self.amplitude)`: among all electrodes with `time_list[idx] is not None` and `amplitude[idx] > 0`, return the time of the electrode with the largest `amplitude[idx]` (`None` if no valid electrode exists; when `get_conjoined_time` is called without `amplitude_list`, it returns `min` when `remove_none(time_list)` is non-empty).
     - When the `ToT` of any electrode above threshold in `self.ToT` is `None`, set `"ToT"` and `"gravity_center_ToT"` to `None` and `"cluster_size_ToT"` to `0` without summing or centering `self.ToT`; otherwise call `get_total_amp(amp_list, amp_thres)` and `get_gravity_center_and_cluster_size(amp_list, amp_thres)` separately for `(self.ToT, 10e-9)`, `(self.amplitude, self.amplitude_threshold)`, and `(self.charge, 0.0)`: if $\max(\text{amp\_list}) == 0$ or no seed electrode strictly satisfies $\text{amp\_list}[i] > \text{amp\_thres}$, the total returns `None` and the center and cluster size return `(None, 0)`; otherwise merge all seeds $i$ with $\text{amp\_list}[i] > \text{amp\_thres}$ and their left/right neighbors satisfying $\text{amp\_list}[i \pm 1] > 0$ into `new_seeds`, and evaluate the sum, weighted index centroid, and member count via Eq. (13) (where `"cluster_charge"` stores the member electrode count `len(new_seeds)` of the `charge` cluster).
     - For the `ToT`, `amplitude`, and `charge` centroids, if not `None`, compute `gravity_center_* - original_x / pitch_x` per Eq. (14) and store it in `"gravity_center_*_error"`; otherwise store `None`.

`InputWaveform` targets 1D spatial-resolution strip detectors (code comments: `only available for strip detector`, `assume strip, one dimensional spacial resolution`) and is used only in standalone single-event scripts outside the chain (stages inside the chain use `EventTable` throughout); multi-electrode `ToA` and `cfd_label(CFD)` take the timing of the maximum-amplitude channel via `get_conjoined_time`; the clustering seed thresholds for `ToT` and `charge` are hard-coded to `10e-9` $\text{s}$ and `0.0` $\text{V}$; `threshold`, `amplitude_threshold`, and `CFD` are supplied as constructor arguments.

### Pixel Clustering (`pixel_clusters.py`)

On an independent pixel device (`electrodes` is `"pixel"` without `resistive_layer`), the event table uses `cluster_seed` for the 2D cluster seed and adds `clusters`, `cluster_x`, `cluster_y`, and `cluster_pixels` (2D multi-pad `resistive_layer` devices use the resistive-layer axial 4-neighbor topology and amplitude-weighted geometric centroids above and omit `clusters` and `cluster_pixels`). These quantities are given by `pixel_cluster_columns(fired, weight, seed_threshold, p_x, p_y)`: `fired` is the boolean array of pixels above threshold per event and `weight` is the quantity used to find the seed, both of shape `(events, n_x, n_y)`; `seed_threshold` is the seed threshold:

1. **Obtain pixels above threshold and the seed quantity**:
   - `fired_from_table(table, n_x, n_y)`: `fired` takes `above` from the event table and `weight` takes `amplitude` ($\text{V}$), reshaped to `(events, n_x, n_y)` according to $k = i_x\,n_y + i_y$, and `seed_threshold` takes `amplitude_threshold`; raises `ValueError` if the number of electrodes does not equal $n_x n_y$.
2. **Clustering and seeding** (`pixel_clusters(fired_event, weight_event, seed_threshold, p_x, p_y)`): finds eight-neighbor connected components among pixels with true `fired_event` and `weight > 0`, then keeps components with a pixel that reaches `seed_threshold`; computes $(\bar{x}_c, \bar{y}_c, n_c)$ for each component via Eq. (15), takes as seed the pixel with the largest `weight` in the component (the smaller electrode index on a tie), and sorts components in ascending order of the seed's electrode index $k$.
3. **Write the columns**: `clusters` is the number of clusters; with exactly `1` cluster, `cluster_x`, `cluster_y`, `cluster_pixels`, and `cluster_seed` take that cluster's $\bar{x}_c$, $\bar{y}_c$, $n_c$, and the seed's electrode index $k$, otherwise they are `NaN`, `NaN`, `0`, and `-1`. For a single-cluster event, take the time from its seed electrode by row, for example `ToA[row, cluster_seed[row]]`. In a pixel waveform table with 2D clustering (the experiment declares `reconstruction.hits` as `"signal"`), `cluster_seed` is replaced by the 2D seed, while `cluster_size` and `cluster_center` remain the 1D summary over electrode indices of Eq. (13) and are not rewritten by the 2D clustering: with two separate clusters, `cluster_center` can fall between them. The number, position and size of the pixel clusters are read from `clusters`, `cluster_x`, `cluster_y` and `cluster_pixels`.

`table_from_deposits(deposits, slot, device)` uses the slot energy window saved in `deposit.h5`. The event's summed deposited energy in that slot must be positive and within the stored bounds, including the endpoints. For qualifying events it takes the steps of the slot with `pairs > 0` inside both the device and the centered array and assigns them to pixels by $(\lfloor(x-x_0)/p_x\rfloor,\lfloor(y-y_0)/p_y\rfloor)$; steps in the guard region are excluded, and a step on the far edge of the array belongs to the last pixel. The sum of these electron-hole pairs in each pixel is its seed weight, and the seed threshold is `0`. The pixels with weight are clustered. Cluster coordinates are the arithmetic mean of the member pixel centers in Eq. (15). The `hits="deposit"` table has `event`, `selected` (`clusters > 0`), and the five cluster columns. When any event qualifies in the slot, the table keeps a row for every recorded event and counts zero clusters for out-of-window events. A slot without any qualifying event gets a zero-row table with all seven columns. The function requires independent pixels and raises `ValueError` for other devices.

`table_from_charges(currents, device, threshold, seed_threshold)` clusters on the net charge $Q_k$ ($\text{C}$) of each electrode in a current file. The sign of an event is $s=\operatorname{sign}(\sum_k Q_k)$ and the weight of a pixel is $w_k = sQ_k$; a pixel with $w_k \ge$ `threshold` fires, and a cluster needs a pixel with $w_k \ge$ `seed_threshold`; an event whose total net charge is `0` fires no pixel. The sum is taken with `math.fsum`, so the sign of a net charge near zero does not depend on the order of the pixels; a net charge that is not finite (`NaN`, `inf`) raises `ValueError` naming the event number and the electrode. The thresholds must be finite, `threshold > 0` and `seed_threshold >= threshold`, and the number of electrodes must equal $n_x n_y$, otherwise it raises `ValueError`; it requires independent pixels. It returns an event table with `hits="charge"`, one row per event, containing `event`, `selected`, the five cluster columns, and `charge` of shape `(events, electrodes)` in $\text{C}$; for unsegmented pixels `electrodes` lists the electrode names from the current file, and the two thresholds go to `charge_threshold` and `seed_charge_threshold`.

For independent pixels with `electrode_rc`, check the ordered input names, then sum signed site charges per pixel before applying both pixel and seed thresholds. The event table lists the physical pixel names from the device in `electrodes` and stores one `charge` column per pixel. An inconsistent source list or order raises an error.


## Software Implementation

### Module and Function Responsibilities

- `event.py`: implements single-electrode baseline subtraction, linearly interpolated threshold crossings, constant-fraction timing, center-of-gravity time calculation, and the standalone single-event reconstruction class. `net_pulse` computes and subtracts the baseline of the leading $N_{\text{base}}$ samples and returns baseline noise; `get_amplitude`, `crossing`, `get_ToA`, `get_ToT`, `get_CFD50`, `get_CoG`, and `get_charge` extract features from a single positive waveform; `InputWaveform`, together with `get_conjoined_time`, `get_total_amp`, `get_gravity_center_and_cluster_size`, and `remove_none`, aggregates single-event features across multiple strip channels.
- `pixel_clusters.py`: implements 2D clustering for pixel devices. `pixel_clusters` clusters using eight-neighbor connectivity; `fired_from_table` gives the pixels above threshold; `pixel_cluster_columns` gives the five event-table columns; `table_from_deposits` gives an event table directly from the deposit file, and `table_from_charges` from the net charges of the current file; `draw_hitmap` plots the 2D single-cluster pixel hit distribution on the pixel grid (linear axes and linear color scale, equal scales of $x$ and $y$).
- `event_table.py`: implements trigger-filtered waveform decoding, job-level multi-event feature extraction, multi-electrode clustering, resistive-layer and independent strip/pad/pixel cluster-coordinate columns, and `reconstruction.h5` file I/O. `recorded_waveforms` decodes voltages from `digitizer.h5` for the events listed in `trigger.h5`, validates completeness, and returns `Waveforms`; `lobe_area` computes the positive main-lobe integral area containing the peak; `electrode_row` assembles the threshold check and all feature columns for one electrode; `resistive_layer_centers`, `resistive_layer_neighbors`, and `resistive_layer_geometry` bind 1D strip or 2D pad physical centres by electrode name and construct the column-order-invariant physical neighbor graph; `cluster_members` and `cluster` perform multi-electrode clustering (1D index `k ± 1` by default, or physical topology when `neighbors` is supplied) and compute the amplitude-weighted center; `chosen_edges` resolves and validates per-electrode trigger edges; `event_table` reconstructs an entire job's `Waveforms` into an `EventTable`; `empty_signal_event_table` constructs a zero-row signal table; `write_event_table` and `read_event_table` perform one-shot writing and reading of the HDF5 event table file; `tabulate` converts millivolt thresholds to $\text{V}$ with `MILLIVOLT`, enables physical-topology clustering and writes name-bound geometric centroids `cluster_x`/`cluster_y` for resistive-layer devices, appends position or 2D cluster columns for independent strip, pad, or `pixels=True` pixel devices, writes the table, and prints reversed-edge and missing-`ToT` notices; `reconstruct` chains `recorded_waveforms` and `tabulate` for single-job signal waveform reconstruction (printing an empty-table notice when zero events were triggered). `recorded_waveforms` returns the waveforms and a flag indicating whether all thresholds are reachable.
- `draw.py` (planned design, not yet implemented in current code): planned to provide `draw_features`, calling `raser.supports.figures` to mark the baseline, amplitude, `ToA` on the threshold line, and `CFD` times for each fraction in `reconstruction.fractions` on the rising-edge segment of the digital waveform, saved as `.png` and `.pdf`.

### Core Data Structures

- `EventTable` (`event_table.py`): single-job reconstruction result dataclass (`@dataclass`), supporting `len(table)` to return the number of event rows, with fields:
  - `electrodes` (`list[str]`, unitless): list of readout electrode names matching the electrode column order of 2D and 3D datasets;
  - `threshold` (`float`, $\text{V}$): voltage threshold above baseline for crossing times, center-of-gravity time, main-lobe area, and adding neighbor electrodes to a cluster;
  - `amplitude_threshold` (`float`, $\text{V}$): amplitude threshold above baseline for cluster seed electrodes; events recorded by `trigger` in which a seed is found are marked `selected`;
  - `fractions` (`tuple[float, ...]`, dimensionless): tuple of constant-fraction timing fractions;
  - `edges` (`list[str]`, unitless): list of trigger-edge directions used for each electrode, with entries `"rising"` or `"falling"`;
  - `columns` (`dict[str, np.ndarray]`): dictionary mapping column names to their NumPy arrays, whose shapes, types, and units are listed in the `reconstruction.h5` dataset table below.
  - `hits` (`str`, default `"signal"`): hit source, `"deposit"` for deposits, `"charge"` for the net charges of the current file, or `"signal"` for waveforms.
  - `charge_threshold`, `seed_charge_threshold` (`float`, $\text{C}$, default `NaN`): the fired-pixel and seed thresholds of a `"charge"` table, `NaN` for the others.
- `InputWaveform` (`event.py`): standalone single-event reconstruction object with attributes:
  - `times` (`np.ndarray`, shape `(bins,)`, $\text{s}$): sample timestamps;
  - `waveforms` (`list[np.ndarray]`, length `read_ele_num`, $\text{V}$): positive-polarity voltage waveforms above baseline for each electrode;
  - `read_ele_num` (`int`, count): number of readout electrodes;
  - `pitch_x`, `pitch_y` (`float`, same units as `original_x`): electrode pitch along $x$ and $y$;
  - `CFD` (`float`, dimensionless): constant-fraction timing fraction (default `0.5`);
  - `threshold`, `amplitude_threshold` (`float`, $\text{V}$): per-electrode crossing threshold and cluster seed amplitude threshold;
  - `original_x` (`float`, same units as `pitch_x`): true $x$ coordinate of the incident track;
  - `peak_time` (`list[int]`, dimensionless): list of peak sample indices per electrode;
  - `ToA`, `ToT`, `CFD50` (`list[float | None]`, $\text{s}$): per-electrode lists of arrival time, time over threshold, and constant-fraction timing at the fraction `CFD` (the attribute is named `CFD50` for every fraction);
  - `amplitude`, `charge` (`list[float]`, $\text{V}$): per-electrode lists of peak amplitude and sum of absolute sample values;
  - `data` (`dict[str, float | int | None]`): single-event summary dictionary containing `"ToA"` ($\text{s}$), `"ToT"` ($\text{s}$), `"amplitude"` ($\text{V}$), `"charge"` ($\text{V}$), `cfd_label(CFD)` (`"CFD50"` by default, $\text{s}$), `"gravity_center_ToT"` / `"_amplitude"` / `"_charge"` (0-based electrode index), `"cluster_size_ToT"` / `"_amplitude"` / `"cluster_charge"` (count), `"gravity_center_ToT_error"` / `"_amplitude_error"` / `"_charge_error"` (relative position error in units of `pitch_x`), and `"original_x"` (same units as `pitch_x`).

## Interface

Users can configure only the 4 settings listed in the table below, written in the `reconstruction` section of `config.json` (a non-scannable analysis section, so a list such as `reconstruction.fractions` is a single setting value, not a scan); all other parameters (edge polarity factors `EDGE_SIGN`, and internal `InputWaveform` thresholds) are hard-coded. For commands and usage, see [../stages/reconstruction.md](../stages/reconstruction.md).

### Reconstruction Configuration Keys and Function Arguments

`tabulate` and `reconstruct` in `event_table.py` accept `reconstruction.threshold` and `reconstruction.amplitude_threshold` in $\text{mV}$ and multiply them by `MILLIVOLT = 1.0e-3` to convert to $\text{V}$ before passing them to `event_table` (or `empty_signal_event_table` when zero events are recorded):

| Section.Key / Parameter Name | Value in Example | Unit | Meaning |
| --- | --- | --- | --- |
| `reconstruction.threshold` | `10.0` | `config.json`: $\text{mV}$; `event_table` and file attribute: $\text{V}$ | Threshold above baseline for single-electrode crossing check (`above`), `ToA`, `ToT`, `CoG`, `area`, and adding neighboring electrodes to a cluster |
| `reconstruction.amplitude_threshold` | `10.0` | `config.json`: $\text{mV}$; `event_table` and file attribute: $\text{V}$ | Peak amplitude threshold above baseline for cluster seed electrodes; events recorded by `trigger` in which a seed is found are marked `selected` |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | dimensionless | Sequence of amplitude fractions for constant-fraction discrimination (`CFD`); every element must lie strictly in the open interval $(0, 1)$ |
| `reconstruction.edge` | `null` (inherits `pulse_edge` from the input waveform file) | none | Trigger-edge direction, `"rising"`, `"falling"`, or `null`; when `null`, `chosen_edges` retains the `pulse_edge` attribute of the input waveform file |

### Input File Attributes and Datasets

`recorded_waveforms(digitizer_path, trigger_path, amplitudes=(), slot="digitizer", edge=None)` decodes the digital waveforms of events recorded by `trigger` for `event_table`; each `(name, threshold)` of `amplitudes` ($\text{V}$) must be finite and no larger than the amplitude the ADC of slot `slot` can give above its baseline on the edges `edge` chooses (as `chosen_edges` takes it), otherwise `require_reachable_amplitude` raises `ValueError`, and `reconstruct` checks `reconstruction.threshold` and `reconstruction.amplitude_threshold` this way: it reads the `event` dataset (`(recorded,)`, `int64`, IDs of recorded events) from `trigger.h5` of the `trigger` node, fetches those events from `digitizer.h5` of the `digitizer` node (`digitizer.<position>.h5` for multi-position experiments; see [digitizer](digitizer.md#output-digitizerh5) for the format), checks that the digitizer file is non-empty and every triggered event has non-empty waveforms, and reconstructs them into a `Waveforms(electrodes, dt, events, pulse_edge, pre_window)` object using the sample times of Eq. (1) and voltages converted back from the codes, with `dt` taken from `sampling_period` and `pre_window` from the attribute of the same name; each row of the event table corresponds to one of those events. The attributes and datasets of `digitizer.h5` are:

**Input File Attributes**

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | string array | none | List of all readout electrode names in the circuit, determining the column order of `EventTable.electrodes` |
| `sampling_period` | `float64` | $\text{s}$ | Sampling period $\Delta t$ |
| `lsb_V` | `float64` | $\text{V}$ | Voltage per code step, used to convert codes back to voltage |
| `offset_V` | `float64` | $\text{V}$ | Center of the range, used to convert codes back to voltage |
| `bits` | integer | bits | ADC bit depth $N_{\text{bit}}$ |
| `pre_window` | `float64` | $\text{s}$ | Pre-window length, copied verbatim from the `readout` file; determines the number of baseline samples $N_{\text{base}}$ |
| `pulse_edge` | string array | none | Per-electrode pulse-edge direction (`"rising"` or `"falling"`) derived by the readout chain, used by `chosen_edges` as the default edge and comparison baseline |
| `device` | string | none | Name of the digitizer component used |

**Input Datasets**

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | none | Event ID, restored to `EventWaveforms.event` |
| `count` | `(events,)`, `int64` | samples | Number of samples $N$ in each stored waveform of the event |
| `stored` | `(events,)`, `int64` | count | Number of electrodes $M$ with stored digital waveforms in the event |
| `index` | `(sum(stored),)`, `int64` | none | 0-based index of each stored electrode in `electrodes`, restored to `EventWaveforms.electrodes` |
| `t0` | `(sum(stored),)`, `float64` | $\text{s}$ | Time of the first sample for that electrode, already including the clock phase of its instrument |
| `clipped` | `(sum(stored),)`, `int64` | samples | Number of samples on that electrode clipped to the maximum or minimum code |
| `code` | `(sum(stored * count),)`, `int16` | none | Codes of each stored electrode, sliced per event, converted back to voltage, and reshaped to `(M, N)` as `EventWaveforms.voltage` ($\text{V}$) |

### Output `reconstruction.h5` File Format

The file is written to `nodes/reconstruction/<node>/reconstruction.h5` (`reconstruction.<position>.h5` in the same node for multi-position experiments) in one shot by `write_event_table(path, table)` and read back as an `EventTable` object by `read_event_table(path)`.

**File Attributes**

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | string array | none | List of readout electrode names, matching the electrode dimension order of 2D and 3D datasets |
| `threshold` | `float64` | $\text{V}$ | Threshold (above baseline) for crossing times, center-of-gravity time, main-lobe area, and neighbor electrode clustering |
| `amplitude_threshold` | `float64` | $\text{V}$ | Amplitude threshold (above baseline) for cluster seed electrodes |
| `fractions` | 1D `float64` array, shape `(fractions,)` | dimensionless | Array of constant-fraction timing fractions, matching the 3rd dimension order of the `CFD` dataset |
| `edge` | string array | none | Trigger-edge direction actually used for each electrode, with entries `"rising"` or `"falling"` (corresponding to `EventTable.edges`) |
| `hits` | string | none | Hit source, `"deposit"`, `"charge"`, or `"signal"`; any other value is refused on writing. When the attribute is absent, a legacy file with `clusters` and neither `traced` nor `amplitude` is read as a deposit table. Other legacy files are read as waveform tables |
| `charge_threshold`, `seed_charge_threshold` | `float64` | $\text{C}$ | Fired-pixel and seed net-charge thresholds of a `"charge"` table; `NaN` for the others and for legacy tables without the attribute |

Deposit tables have empty `electrodes`, `edge`, and `fractions` arrays and both voltage thresholds set to `0.0`. A zero-row deposit table stores these attributes and all seven datasets with shape `(0,)`.

`empty_signal_event_table(threshold=0.0, amplitude_threshold=0.0, fractions=(), electrodes=(), edges=())` constructs a zero-row table with `hits="signal"`. It preserves the supplied thresholds in V, fractions, electrode order, and edges. When edges are supplied, each electrode needs one valid edge. Event columns have shape `(0,)`, electrode columns have shape `(0, len(electrodes))`, and `CFD` has shape `(0, len(electrodes), len(fractions))`.

**Datasets**

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | none | Geant4 event ID |
| `selected` | `(events,)`, `bool` | none | `clusters > 0` for deposit tables and `cluster_size > 0` for waveform tables |
| `cluster_size` | `(events,)`, `int64` | count | Number of electrodes in the cluster (`0` when no cluster exists) |
| `cluster_center` | `(events,)`, `float64` | electrode index (0-based) | Amplitude-weighted electrode-index center of the cluster (`NaN` when no cluster exists) |
| `clusters` | `(events,)`, `int64` | count | Independent pixel devices (without `resistive_layer`) only: number of 2D clusters (Eq. (15)) |
| `cluster_x`, `cluster_y` | `(events,)`, `float64` | $\mu\text{m}$ | Cluster position in device coordinates. Independent pixels require a single cluster (Eq. (15)), independent strips give only `cluster_x`, and independent single pads give the active-area center; 1D resistive-layer strips give the amplitude-weighted name-bound `cluster_x` (`cluster_y` is `NaN`), and 2D resistive-layer multi-pad devices give the amplitude-weighted name-bound `(cluster_x, cluster_y)`. Unselected events or axes without a coordinate contain `NaN` |
| `cluster_pixels` | `(events,)`, `int64` | count | Independent pixel devices (without `resistive_layer`) only: number of pixels in the cluster; `0` when the number of clusters is not `1` |
| `cluster_seed` | `(events,)`, `int64` | none | Zero-based seed electrode index of the unique cluster. Waveform tables use amplitude and deposit tables use the positive pair sum, breaking ties by the smallest index. The index is `-1` when the cluster is not unique |
| `traced` | `(events, len(electrodes))`, `bool` | none | Whether the input `digitizer.h5` stores a waveform for that electrode in the event; when `False`, all numeric columns of that electrode are `NaN` and `above` is `False` |
| `baseline` | `(events, len(electrodes))`, `float64` | $\text{V}$ | Arithmetic mean of the leading $N_{\text{base}}$ samples of the raw waveform |
| `noise` | `(events, len(electrodes))`, `float64` | $\text{V}$ | Population standard deviation of the leading $N_{\text{base}}$ samples of the raw waveform |
| `amplitude` | `(events, len(electrodes))`, `float64` | $\text{V}$ | Maximum sample value after baseline subtraction and polarity inversion according to `edge` |
| `above` | `(events, len(electrodes))`, `bool` | none | True when the waveform amplitude is positive and reaches `threshold`. When false, `ToA`, `ToT`, `CoG`, `area`, and `CFD` are `NaN` |
| `ToA` | `(events, len(electrodes))`, `float64` | $\text{s}$ | Linearly interpolated leading-edge crossing time at `threshold` (`NaN` if no crossing is found or `above` is false) |
| `ToT` | `(events, len(electrodes))`, `float64` | $\text{s}$ | Duration from `ToA` to the trailing-edge crossing of `threshold` (`NaN` when `ToA` is absent, when the waveform does not fall below threshold before the end of the record, or when `above` is false) |
| `CoG` | `(events, len(electrodes))`, `float64` | $\text{s}$ | Sample-weighted center-of-gravity time over the contiguous interval containing the peak with net voltage $\ge \text{threshold}$ |
| `area` | `(events, len(electrodes))`, `float64` | $\text{V}\cdot\text{s}$ | Rectangular integral area of the contiguous positive main lobe containing the peak with net voltage $> 0$ |
| `CFD` | `(events, len(electrodes), len(fractions))`, `float64` | $\text{s}$ | Linearly interpolated leading-edge crossing times at each `fractions * amplitude` (`NaN` if no crossing is found, peak $\le 0$, or `above` is false) |

The constant-fraction timestamp at fraction $f$ for the $k$-th electrode (0-based in the order of attribute `electrodes`) is `CFD[:, k, j]`, where $j$ is the index of $f$ in attribute `fractions`. `ToA`, `CoG`, and `CFD` lie on the same time axis as the input event's `t0` (Eq. (1)), while `t0` stays in the input waveform file.

### Plot Output

`draw_hitmap(table, device, path, slot=None)` in `pixel_clusters.py` follows the [Figures](../supports/figures.md) conventions to plot the 2D spatial distribution of single-cluster pixel hits (`hitmap.png` and `.pdf`, or `hitmap_<position>.png` and `.pdf` when `slot` is given: `<position>` matching `[a-z0-9]+(?:_[a-z0-9]+)*`—lowercase letters, digits `0–9`, and single internal `_`, such as `ref1` or `dut1`—is kept verbatim without a hash; otherwise runs of non-`[a-z0-9]` characters are collapsed to `_`, leading/trailing `_` are stripped with fallback `"slot"`, and the first 6 lowercase hex digits of the original slot name's UTF-8 SHA-256 are appended, e.g., `DUT` becomes `hitmap_dut_<6-hex>` and `dut-1` becomes `hitmap_dut_1_<6-hex>`): it selects all events with `clusters == 1` from `table` and counts the clusters of each pixel over `x` (`[0, device.l_x]` in `device.x_ele_num` equal-width pixel bins) and `y` (`[0, device.l_y]` in `device.y_ele_num` equal-width pixel bins; coordinates outside this range are not counted), drawn on linear axes with equal scales of $x$ and $y$: the axes are `x [mm]`, `y [mm]` when a side of the device is `HITMAP_MM_SIDE` ($10000\ \mu\text{m}$) or longer and `x [μm]`, `y [μm]` otherwise, and the long side of the device takes the long side of a panel ($6$ inches). A pixel without a cluster stays white; with more than `HITMAP_MARKED_PIXELS` ($300$) pixels along an axis a single pixel is too small to see, so each pixel with clusters is drawn as a dot of fixed size at its center, and otherwise the pixels themselves are colored. The colormap is `viridis` with a linear color scale labeled `Clusters per pixel` (integer ticks, from $1$ to the larger of the maximum pixel count and $2$). The title is `<position>: <N> single-cluster events` (`<N> single-cluster events` without `slot`), where $N$ is the number of clusters drawn. The [event reconstruction stage](../stages/reconstruction.md) writes this plot into the node's `plots/` directory only for independent pixel devices whose event table holds 2D cluster columns (`"deposit"`, `"charge"`, or `"signal"` with declared `reconstruction.hits`) and at least one single-cluster event, skipping without error otherwise.

> **Planned design (not yet implemented in current code)**: The per-event waveform feature plots `features_<event>` (`draw_features` in `draw.py` and the `reconstruction.plots` setting) below are not yet implemented; neither `reconstruction.plots` nor `plots`/`plot_path` arguments on `event_table` exist in current code.

`event_table` (planned design) takes two required arguments `plots` (`int`, maximum number of events for which feature plots are drawn per job, count) and `plot_path` (`str | Path`, output image directory path, unitless; passed by the [event reconstruction stage](../stages/reconstruction.md) as `reconstruction.plots` and the node's `plots/` directory). When `plots <= 0`, no plots are drawn and `plot_path` is unused; when `plots > 0`, for the first `plots` events in each job the program calls `draw_features` in `core/reconstruction/draw.py` to plot each electrode with a stored digital waveform in that event and saves them via `raser.supports.figures` under `plot_path` as both `.png` (200 dpi) and `.pdf` files: when a single electrode has a stored waveform, the filename is `features_<event>` (`<event>` is `record.event`, unitless); when multiple electrodes have stored waveforms, one plot is drawn per electrode with `_electrode_<number>` appended (`<number>` is the `1`-based index of that electrode in `waveforms.electrodes`, dimensionless).

Each plot uses the sample time `Time [ns]` as the horizontal axis (computed from $t_0$ [$\text{s}$] and the sampling period $\Delta t$ [$\text{s}$] via Eq. (1) and converted to $\text{ns}$) and voltage `Amplitude [mV]` as the vertical axis (converted from $\text{V}$ to $\text{mV}$). Only the rising-edge segment of the pulse is shown—from before the threshold crossing to after the peak—plotting the voltage converted back from the `digitizer` quantized codes in its original polarity without inversion or baseline subtraction (solid black line). The following reconstructed quantities are marked on this waveform segment (quantities that were not computed and equal `NaN` are omitted):

- **Baseline**: the baseline mean (`baseline` in Eq. (2)) is drawn as a horizontal gray dotted line, labeled `baseline` in the legend;
- **Amplitude**: the voltage at the peak (baseline plus `amplitude` with the original polarity, Eq. (4)) is drawn as a horizontal gray dashed line, labeled `amplitude` in the legend;
- **Threshold and `ToA`**: the timing threshold `threshold` (see [Peak Amplitude and Fixed-Threshold Crossing Timing (ToA and ToT)](#peak-amplitude-and-fixed-threshold-crossing-timing-toa-and-tot)) is drawn as a horizontal red dashed line; the leading-edge threshold-crossing time $t_{\text{ToA}}$ (`ToA` in Eq. (6)) is marked with a red square on the threshold line, labeled `ToA` in the legend;
- **Constant-fraction discrimination (`CFD`)**: one point is plotted for each fraction $f$ in `reconstruction.fractions`, placed on the rising edge at time $t_{\text{CFD}}(f)$ (`CFD` in Eqs. (8)–(9), see [Constant-Fraction Discrimination (CFD)](#constant-fraction-discrimination-cfd)) and voltage equal to baseline plus $f$ times the amplitude; the percentage (e.g., `30%`) is annotated beside each point without vertical lines, and the legend shows `CFD` with the range of fractions.

| Filename | Content | Unit |
| --- | --- | --- |
| `hitmap.png`, `.pdf` (`hitmap_<position>.png`, `.pdf` in multi-position experiments; `<position>` not matching `[a-z0-9]+(?:_[a-z0-9]+)*` is normalized to lowercase `_`-separated words with the first 6 lowercase hex digits of its original UTF-8 SHA-256) | 2D pixel hit-count distribution of $(\bar{x}_c, \bar{y}_c)$ over events with `clusters == 1` on an independent pixel device (linear axes, linear color scale, equal scales of $x$ and $y$, the title names the position and the number of clusters) | `x`, `y` (`[μm]` or `[mm]`), `Clusters per pixel` |
| `features_<event>.png`, `.pdf` (or with `_electrode_<number>`; planned design, pending implementation) | Rising-edge segment of the digital waveform (original polarity), marking baseline, amplitude, `ToA` square on the threshold line, and `CFD` points for each fraction in `reconstruction.fractions` (`NaN` omitted); one plot per stored-waveform electrode when multiple are stored, with `<number>` starting from `1` | `Time [ns]`, `Amplitude [mV]` |

Inside the simulation chain, waveform statistics plots are drawn in [statistical analysis](analysis.md) directly from `EventTable` (`reconstruction.h5`) joined with `current.h5` and `deposit.h5`. Standalone Python scripts pass `InputWaveform.data` to `WaveformStatistics.fill_data`, set the instance’s `output_path`, and call the fit and fill methods of `WaveformStatistics` directly to produce Gaussian-fitted timing resolution plots, Landau-fitted amplitude and charge plots, cluster-size distributions, spatial center-of-gravity error plots, and $\eta$ calibration plots.

## References

- [1] H. Spieler, *Semiconductor Detector Systems*, Oxford University Press (2005), ISBN 978-0-19-852784-8, doi:10.1093/acprof:oso/9780198527848.001.0001
- [2] I. Kipnis, T. Collins, J. DeWitt, S. Dow, A. Frey, A. Grillo, R. Johnson, W. Kroeger, A. Leona, L. Luo, et al., “A time-over-threshold machine: the readout integrated circuit for the BABAR Silicon Vertex Tracker”, IEEE Trans. Nucl. Sci. 44 (1997) 289, doi:10.1109/23.603658
- [3] D. A. Gedcke, W. J. McDonald, “Design of the Constant Fraction of Pulse Height Trigger for Optimum Time Resolution”, Nucl. Instrum. Methods 58 (1968) 253, doi:10.1016/0029-554X(68)90473-4
- [4] R. Turchetta, “Spatial resolution of silicon microstrip detectors”, Nucl. Instrum. Methods Phys. Res. A 335 (1993) 44, doi:10.1016/0168-9002(93)90255-G
