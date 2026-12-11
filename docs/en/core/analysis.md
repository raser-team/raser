# Statistical Analysis (`core/analysis`)

`src/raser/core/analysis/` takes the net induced charge per readout electrode and initial electron-hole pair count written by [carrier transport](current.md), the pulse timing features and single-event dictionary `InputWaveform.data` extracted by [event reconstruction](reconstruction.md), the earliest deposition time recorded by [energy deposition](deposit.md), and the `Detector` geometric attributes provided by [device definition](device.md). The package computes per-event charge collection efficiency, extracts the core width of a distribution as resolution using iterative unbinned truncated-Gaussian maximum-likelihood fitting, and uses PyROOT to produce binned Gaussian fits, Landau fits, and $\eta$ position-calibration plots for single-event waveform features. The computed per-event collection efficiencies and distribution core widths are passed to the [statistical analysis stage](../stages/analysis.md) to aggregate and write single-point and cross-point result files and distribution plots, while `WaveformStatistics` writes `.pdf`, `.C`, and optional `.png` statistical figures directly to disk.

## Physics

### Charge Collection Efficiency

The charge collection efficiency (CCE) of a semiconductor detector in a single event is defined as the ratio of the absolute value of the algebraic sum of signed net induced charges collected on all readout electrodes to the total charge of the electron-hole pairs of the event that entered the drift, prior to avalanche multiplication. This definition is independent of the polarity of the carriers collected by the electrodes; when avalanche multiplication is present in the device, the collection efficiency can exceed $1$:

$$\eta = \frac{\left|\sum_{j=1}^{N_{\text{ele}}} Q_j\right|}{N_{\text{pairs}}\,e} \tag{1}$$

where:

- $\eta$: charge collection efficiency of a single event (dimensionless);
- $Q_j$: signed net induced charge on the $j$-th readout electrode in that event, $\text{C}$ (written by [current.md](current.md));
- $N_{\text{ele}}$: total number of readout electrodes (dimensionless);
- $N_{\text{pairs}}$: number of electron-hole pairs of that event that entered the drift (before avalanche multiplication), pairs: `current.h5` records them as `sensitive_pairs`, the pairs inside the device, above the electrode array, and born in a non-conducting region (see [current.md](current.md)); pairs born in a non-conducting region that stop before moving because the field is too low are counted too: they are a real collection loss and add zero charge to the numerator. [../stages/analysis.md](../stages/analysis.md) takes them as the denominator and raises an error when the file has no such column or holds `NaN` or a negative value; all the pairs, `pairs` (ionized by [deposit.md](deposit.md) and recorded via [current.md](current.md)), include those born where the device conducts and are not the denominator;
- $e$: elementary charge, taken in code as the constant `ELEMENTARY_CHARGE` equal to $1.602176634\times 10^{-19}\ \text{C}$, imported from `ELEMENTARY_CHARGE_C` in `core/model/constants.py`.

Eq. (1) is computed by `collection_efficiency(charge, pairs)` in `collection.py`. For the definition of charge collection efficiency in semiconductor radiation detectors, see Ref. [1]; for the exact SI value of the elementary charge, see Ref. [2].

### Core Width of a Distribution and Truncated-Gaussian Fitting

Distributions of detector timing residuals (such as reconstructed time minus earliest deposition time, $t_{\text{reco}} - t_{\text{truth}}$) frequently exhibit non-Gaussian long tails, so time resolution is characterized by the width of the distribution core. The code first builds a robust initial window around the sample median, then uses only samples falling within a finite window $[a, b]$ to model the conditional probability density as a Gaussian truncated and normalized on $[a, b]$, recovers the mean $\mu$ and standard deviation $\sigma$ of the underlying untruncated Gaussian via unbinned maximum-likelihood estimation, and simultaneously reports the non-parametric core half-width $\sigma_{68}$ as half the spacing between the $16\%$ and $84\%$ quantiles of the in-window samples:

$$m = \operatorname{median}(X), \qquad \text{MAD} = \operatorname{median}\bigl(|X - m|\bigr), \qquad [a_1, b_1] = [m - 8\,\text{MAD},\, m + 8\,\text{MAD}] \tag{2}$$

$$p(x \mid \mu, \sigma; a, b) = \frac{1}{\sqrt{2\pi}\,\sigma\,P_{\text{in}}(\mu, \sigma; a, b)}\exp\!\left(-\frac{(x - \mu)^2}{2\sigma^2}\right), \qquad x \in [a, b] \tag{3}$$

$$P_{\text{in}}(\mu, \sigma; a, b) = \frac{1}{2}\left[\operatorname{erf}\!\left(\frac{b - \mu}{\sqrt{2}\,\sigma}\right) - \operatorname{erf}\!\left(\frac{a - \mu}{\sqrt{2}\,\sigma}\right)\right] \tag{4}$$

$$\mathcal{L}(\tilde{\mu}, \ln\tilde{\sigma}) = \frac{1}{2}\sum_{i=1}^{n}\left(\frac{\tilde{x}_i - \tilde{\mu}}{\tilde{\sigma}}\right)^2 + n\bigl(\ln\tilde{\sigma} + \ln P_{\text{in}}(\tilde{\mu}, \tilde{\sigma}; \tilde{a}, \tilde{b})\bigr) \tag{5}$$

$$\sigma_{\mu} = s\sqrt{\bigl(H^{-1}\bigr)_{00}}, \qquad \sigma_{\sigma} = \sigma\sqrt{\bigl(H^{-1}\bigr)_{11}} \tag{6}$$

$$\sigma_{68} = \frac{q_{0.84}(X_{\text{in}}) - q_{0.16}(X_{\text{in}})}{2} \tag{7}$$

where:

- $X$: full 1D input sequence of observed samples, in the units of the input quantity (in [../stages/analysis.md](../stages/analysis.md), the time difference $t_{\text{reco}} - t_{\text{truth}}$ in $\text{s}$);
- $m, \text{MAD}$: median and median absolute deviation of the full sample $X$, in the units of the input quantity; $[a_1, b_1]$ are the default initial window bounds;
- $a, b$: lower bound `low` and upper bound `high` of the current fitting window, in the units of the input quantity;
- $X_{\text{in}} = \{x_1, \dots, x_n\}$: subset of samples lying inside the closed interval $[a, b]$, where $n$ is the number of in-window samples (dimensionless);
- $s$: population standard deviation `np.std(values)` (`ddof=0`) of the in-window subsample $X_{\text{in}}$, in the units of the input quantity; $\tilde{x}_i = x_i / s$, $\tilde{a} = a / s$, and $\tilde{b} = b / s$ are dimensionless quantities scaled by $s$;
- $\mu, \sigma$: mean and standard deviation (core width) of the full Gaussian before truncation, in the units of the input quantity; $\tilde{\mu} = \mu / s$ and $\tilde{\sigma} = \sigma / s = \exp(\ln\tilde{\sigma})$ are the scaled dimensionless fit parameters;
- $P_{\text{in}}$: cumulative probability of the full Gaussian within the window $[a, b]$ (dimensionless, denoted `inside` in code), where $\operatorname{erf}$ is the error function;
- $\mathcal{L}(\tilde{\mu}, \ln\tilde{\sigma})$: unbinned negative log-likelihood function with parameter-independent constant terms omitted (dimensionless);
- $H$: $2\times 2$ Hessian (curvature) matrix of $\mathcal{L}$ with respect to $(\tilde{\mu}, \ln\tilde{\sigma})$ at the minimum (dimensionless); $\sigma_{\mu}$ and $\sigma_{\sigma}$ are the standard errors of the mean (`mean_error`) and core width (`sigma_error`) restored via the inverse Hessian and exponential error propagation, in the units of the input quantity;
- $q_{0.16}(X_{\text{in}}), q_{0.84}(X_{\text{in}})$: $16\%$ and $84\%$ quantiles of the in-window subsample $X_{\text{in}}$, in the units of the input quantity; $\sigma_{68}$ is the quantile half-width, in the units of the input quantity (equal to $\sigma$ for an ideal untruncated Gaussian distribution).

Single-round truncated-Gaussian maximum-likelihood fitting is solved by `truncated_gaussian(values, low, high)` in `resolution.py` using the `"L-BFGS-B"` algorithm of `scipy.optimize.minimize`; multi-round window-shrinking iteration is executed by `core_width(values, window=None)`, which uses Eq. (2) as the initial window when `window=None` and shrinks the window after each round to $[\mu - 2\sigma,\, \mu + 2\sigma]$ for at most `ROUNDS = 6` rounds. For maximum-likelihood parameter estimation of doubly truncated normal distributions, see Ref. [3]; for unbinned likelihood fitting and curvature covariance estimation, see Ref. [4]; for the bound-constrained limited-memory quasi-Newton algorithm L-BFGS-B, see Ref. [5].

### Straight Tracks and Residuals

When several devices are arranged along a beam as a telescope (see [Beam Telescope](../bench/telescope.md)), the cluster positions of each slot (`cluster_x`, `cluster_y` of [event reconstruction](reconstruction.md)) are transformed into global coordinates according to the slot's placement (Eqs. (17)–(18) of [Energy Deposition and Ionization](deposit.md#line-along-the-beam), evaluated at the mid-plane $z = l_z/2$ in device coordinates):

$$\begin{pmatrix} X \\ Y \\ Z' \end{pmatrix} = \mathbf{P} + M \begin{pmatrix} \bar{x}_c - l_x/2 \\ \bar{y}_c - l_y/2 \\ l_z/2 \end{pmatrix}, \qquad Z = P_z + M_{zz}\,\frac{l_z}{2} \tag{12}$$

For events in which every slot has exactly one cluster, an unweighted least-squares straight-line fit is performed separately on $(Z_j, X_j)$ and $(Z_j, Y_j)$ over the reference-layer set $\mathcal{R}$, followed by the residual at each slot and the chi-square of the reference track:

$$k_x = \frac{\sum_{j \in \mathcal{R}}(Z_j - \bar{Z})(X_j - \bar{X})}{\sum_{j \in \mathcal{R}}(Z_j - \bar{Z})^2}, \qquad b_x = \bar{X} - k_x \bar{Z} \tag{13}$$

$$r_{x,s} = k_x Z_s + b_x - X_s, \qquad r_{y,s} = k_y Z_s + b_y - Y_s, \qquad \chi^2 = \sum_{j \in \mathcal{R}}\left(\frac{r_{x,j}^2}{q_{x,j}^2/12} + \frac{r_{y,j}^2}{q_{y,j}^2/12}\right) \tag{14}$$

where:

- $(\bar{x}_c, \bar{y}_c)$: cluster position in the slot's device coordinates, $\mu\text{m}$;
- $\mathbf{P}$: world coordinates of the front-surface center of the slot's device, and $M$: the rotation of the slot, both from Eqs. (17)–(18) of [Energy Deposition and Ionization](deposit.md#line-along-the-beam); $M_{zz}$: the element of $M$ in its third row and third column; for an untilted slot $M$ holds only the angle $\phi$ of `rotation_z` and the flip of `facing`, $Z' = Z$, and Eq. (12) is $X = P_x + \cos\phi\, s(\bar{x}_c - l_x/2) - \sin\phi\,(\bar{y}_c - l_y/2)$, $Y = P_y + \sin\phi\, s(\bar{x}_c - l_x/2) + \cos\phi\,(\bar{y}_c - l_y/2)$, $Z = P_z + s\, l_z/2$, with $s = +1$ when `facing` is `"upstream"` and $-1$ when it is `"downstream"`;
- $Z'$: world $z$ of the point of the middle plane under the cluster, which varies with the cluster on a tilted slot; $Z$: world $z$ of the centre of the middle plane of the slot; $l_x, l_y, l_z$: dimensions of the device in that slot, $\mu\text{m}$;
- $(X, Y, Z')$: global coordinates of the cluster, $\mu\text{m}$; $\bar{X}, \bar{Z}$: arithmetic means of $X_j$ and $Z_j$ over the reference layers; $k_y$ and $b_y$ replace $X$ with $Y$ in Eq. (13);
- $k_x, k_y$: track slopes (dimensionless); $b_x, b_y$: track intercepts, $\mu\text{m}$;
- $r_{x,s}, r_{y,s}$: residual at slot $s$ (reference layer or DUT), track position minus cluster position, $\mu\text{m}$;
- $q_{x,j}, q_{y,j}$: pixel pitch of reference layer $j$ along the global $x$ and $y$ directions, $\mu\text{m}$: $(p_x, p_y)$ when $\phi$ is $0$ or $180$, and $(p_y, p_x)$ when $\phi$ is $90$ or $270$;
- $\chi^2$: sum of reference-layer residuals normalized by the uniform pixel variance (dimensionless).

When a DUT is tilted (`rotation_x` or `rotation_y` not `0`), its residual is taken not at $Z$ but where the track meets its middle plane: with the cluster point $\mathbf{H} = (X, Y, Z')$, the normal $\mathbf{n}$ of the middle plane the third column of $M$, and the track $\mathbf{T}(\lambda) = (b_x, b_y, 0) + \lambda (k_x, k_y, 1)$,

$$\lambda^* = \frac{(\mathbf{H} - \mathbf{T}(0)) \cdot \mathbf{n}}{(k_x, k_y, 1) \cdot \mathbf{n}}, \qquad \begin{pmatrix} r_{x,s} \\ r_{y,s} \\ \cdot \end{pmatrix} = M_0\, M^{\mathsf{T}} \bigl(\mathbf{T}(\lambda^*) - \mathbf{H}\bigr) \tag{14a}$$

where $M_0$ is the rotation of the same slot without its tilt (only `rotation_z` and `facing`). $\mathbf{T}(\lambda^*) - \mathbf{H}$ lies in the middle plane, and $M_0 M^{\mathsf{T}}$ turns it back to the directions of the untilted slot, so $r_{x,s}$ and $r_{y,s}$ remain along the global $x$ and $y$ of the untilted slot; with zero tilt Eq. (14a) equals Eq. (14). Reference layers cannot be tilted: the track is fitted at the $Z$ of the reference layers only.

The width of the DUT residual distributions along $x$ and $y$ is obtained with the truncated-Gaussian fit of the previous section, giving the residual standard deviation $\sigma_{\text{Tol}}$. Implemented in `tracking.py`. For beam-telescope track fitting and residuals, see Ref. [9].

### Waveform Statistics and Position Calibration

For multi-event feature collections produced by the single-event reconstruction class `InputWaveform` (see [reconstruction.md](reconstruction.md) for its definition and feature extraction algorithms), `core/analysis` fits binned histograms with a Gaussian for timing quantities and spatial centroid residuals, with a Landau distribution for pulse charge, amplitude, and time over threshold, and constructs the 2D $\eta$ position-calibration relation between the intra-cell offset of the true hit position relative to the electrode pitch and the intra-cell offset of the reconstructed centroid:

$$f_{\text{gaus}}(x) = C \exp\!\left(-\frac{(x - \mu)^2}{2\sigma^2}\right) \tag{8}$$

$$\sigma_{\text{ps}} = 10^{12}\,\sigma, \qquad \sigma_{\sigma,\text{ps}} = 10^{12}\,\sigma_{\sigma} \tag{9}$$

$$f_{\text{landau}}(x) = C\,\phi_{\text{Landau}}\!\left(\frac{x - x_0}{\xi}\right), \qquad \text{MPV} = x_0 - 0.22278298\,\xi \tag{10}$$

$$\delta x_{\text{orig},i} = \frac{x_{\text{orig},i}}{p_x} - \operatorname{round}\!\left(\frac{x_{\text{orig},i}}{p_x}\right), \qquad \delta g_i = g_i - \operatorname{round}(g_i) \tag{11}$$

where:

- $f_{\text{gaus}}(x), f_{\text{landau}}(x)$: Gaussian and Landau fit functions for the binned histograms (events/bin, dimensionless);
- $C$: histogram fit amplitude constant (ROOT parameter `0`, dimensionless);
- $\mu, \sigma$: binned Gaussian fit mean (ROOT parameter `1`) and standard deviation (ROOT parameter `2`), in the same units as the fitted quantity ($\text{s}$ for `ToA` and `CFD<percent>`; multiples of electrode pitch, dimensionless, for centroid residuals `gravity_center_*_error`);
- $\sigma_{\text{ps}}, \sigma_{\sigma,\text{ps}}$: timing standard deviation $\sigma$ and its fit uncertainty $\sigma_\sigma$ converted from $\text{s}$ by multiplying by $10^{12}$ for display in the legend of `time_resolution_fit`, $\text{ps}$;
- $x_0, \xi$: location parameter (ROOT parameter `1`, printed as `location` in code) and scale width parameter (ROOT parameter `2`, denoted `sigma` in code) of the Landau distribution; $\text{MPV}$: where the density is highest (the most probable value), $0.22278298\,\xi$ below $x_0$ (module constant `LANDAU_PEAK`), printed as `mpv` and assigned to variable `mean` in code, with `mean_error` the fit error of $x_0$; uniformly labeled `a.u.` in plot legends (`ToT` is supplied in $\text{s}$, while `amplitude` and `charge` follow the input voltage units of `InputWaveform`); $\phi_{\text{Landau}}$ is the standard Landau kernel;
- $x_{\text{orig},i}$: true track horizontal coordinate `original_x` of event $i$, $\mu\text{m}$;
- $p_x$: effective readout electrode pitch `pitch_x` along $x$, $\mu\text{m}$;
- $g_i$: 1D cluster center of gravity `gravity_center_*` of event $i$ weighted by `ToT`, `amplitude`, or `charge` (continuous 0-based electrode index, dimensionless, provided by `get_gravity_center_and_cluster_size` in [reconstruction.md](reconstruction.md));
- $\delta x_{\text{orig},i}, \delta g_i$: normalized intra-cell offsets of the true position and reconstructed centroid relative to the nearest integer electrode center (dimensionless, in $[-0.5, 0.5)$; a position exactly halfway between two electrodes gives $-0.5$; computed by `cell_offset`).

Eqs. (8) and (10) are fitted by `fit_data_normal` and `fit_data_landau` in `waveform_stats.py` using `ROOT.TF1` built-in models `'gaus'` and `'landau'` (with `TH1.Fit` option `"ROQ+"`); Eqs. (9) and (11) are implemented by `WaveformStatistics.time_resolution_fit` and `WaveformStatistics.ita_calibration`, respectively. For the Landau distribution of ionization energy loss in thin layers, see Ref. [6]; for charge-sharing centroids and $\eta$ position calibration in semiconductor strip detectors, see Ref. [7]; for the ROOT data analysis and fitting framework, see Ref. [8].

### Energy Resolution Estimators

The width of the distribution of the collected charge and of the read-out amplitude of the events of a scan point, over its mean, estimates the energy resolution. The code gives two: the FWHM of a Gaussian of the sample's standard deviation over the mean, taken over all samples; and the same ratio taken over the core samples only, after the samples far from the centre of the distribution are dropped, so that a few outliers do not decide the result.

$$R = \frac{2\sqrt{2\ln 2}\,s}{|\bar{x}|} \approx \frac{2.3548\,s}{|\bar{x}|}, \qquad \bar{x} = \frac{1}{n}\sum_{i=1}^{n} x_i, \qquad s = \sqrt{\frac{1}{n}\sum_{i=1}^{n}(x_i - \bar{x})^2} \tag{15}$$

$$m = \operatorname{median}(X), \qquad \sigma_{\text{MAD}} = 1.4826\,\operatorname{median}\bigl(|x_i - m|\bigr), \qquad \mathcal{C} = \bigl\{x_i : |x_i - m| \le 5\,\sigma_{\text{MAD}}\bigr\} \tag{16}$$

$$R_{\text{core}} = R(\mathcal{C}) \tag{17}$$

- $x_i$, $n$: the one-dimensional input samples (collected charge in $\text{C}$ or read-out amplitude in $\text{V}$) and their number (dimensionless); $X$ is the whole sample;
- $\bar{x}$, $s$: sample mean and population standard deviation (`ddof=0`), in the unit of the samples; $R$ is FWHM/mean of the whole sample (dimensionless, key `resolution`); $2\sqrt{2\ln 2}$ is the ratio of FWHM to standard deviation of a Gaussian, so for a non-Gaussian distribution $R$ is an equivalent Gaussian width only;
- $m$, $\sigma_{\text{MAD}}$: median of the whole sample and the standard deviation converted from its median absolute deviation (keys `median`, `mad_sigma`), in the unit of the samples; $1.4826 = 1/\Phi^{-1}(3/4)$ ($\Phi$ the standard normal distribution function), which makes $\sigma_{\text{MAD}}$ of a Gaussian equal to its standard deviation;
- $\mathcal{C}$: the set of core samples, and $R_{\text{core}}$ is FWHM/mean of the core samples (key `core_resolution`); the factor $5$ of the core criterion has no source.

Equation (15) is computed by `fwhm_over_mean(values)` in `resolution.py`, equations (16)–(17) by `mad_core_resolution(values)`. Equation (15) uses $s$ rather than $\sigma$ because it does not depend on a fit; it is a different width from the truncated-Gaussian $\sigma$ of `core_width` (equations (3)–(6)) and the two are not interchangeable.

### Water-Equivalent Path Length

The water-equivalent path length (WEPL) is the distance a proton travels in liquid water while losing the same energy as it does between its entrance kinetic energy $E_{\text{in}}$ and exit kinetic energy $E_{\text{out}}$. The electronic mass stopping power of water uses the Bethe formula with shell and density corrections omitted [10, 11].

$$\frac{S(E)}{\rho_{\text{w}}} = \frac{K(Z/A)}{\beta^2}\left[\frac{1}{2}\ln\frac{2m_ec^2\beta^2\gamma^2 T_{\max}}{I^2} - \beta^2\right],\qquad T_{\max} = \frac{2m_ec^2\beta^2\gamma^2}{1 + 2\gamma m_e/M + (m_e/M)^2} \tag{18}$$

$$\frac{\mathrm{WEPL}}{\mathrm{mm}} = \frac{10}{\rho_{\text{w}}/(\mathrm{g/cm^3})} \int_{E_{\text{out}}/\mathrm{MeV}}^{E_{\text{in}}/\mathrm{MeV}} \frac{\mathrm{d}(E/\mathrm{MeV})}{(S(E)/\rho_{\text{w}})/(\mathrm{MeV\,cm^2/g})} \tag{19}$$

- $E$ is proton kinetic energy in MeV. Here $\gamma = 1 + E/(Mc^2)$ and $\beta^2 = 1-1/\gamma^2$. The proton and electron rest energies are $Mc^2 = 938.272\ \mathrm{MeV}$ and $m_ec^2 = 0.510999\ \mathrm{MeV}$.
- $S/\rho_{\text{w}}$ is electronic mass stopping power in $\mathrm{MeV\,cm^2/g}$. Here $K = 0.307075\ \mathrm{MeV\,cm^2/mol}$, $Z/A = 0.55509\ \mathrm{mol/g}$ for water, and the mean excitation energy is $I = 78\ \mathrm{eV}$. $T_{\max}$ is the maximum energy transferred to an electron in a single collision, in MeV.
- The water density is $\rho_{\text{w}} = 1\ \mathrm{g/cm^3}$. Integrating the reciprocal stopping power over energy gives an areal density ($\mathrm{g/cm^2}$). Dividing by water density gives cm, which are multiplied by 10 to give mm.

The model uses the closed interval from 10 to 250 MeV. The lower bound avoids the low-energy region where shell corrections are significant, and the upper bound is the upper end of the typical proton imaging entrance energies. Differences of continuous slowing down approximation (CSDA) ranges from the NIST PSTAR liquid-water table [12] give 258.37 mm for 200→10 MeV and 182.42 mm for 200→100 MeV as benchmarks for the model.

## Algorithm

### Built-in Constants

The table below lists all built-in physical constants and hard-coded algorithmic values in `collection.py`, `resolution.py`, and `waveform_stats.py`. All are module constants or in-function literals with no corresponding configuration keys in device or component files:

| Constant or Hard-Coded Value | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `ELEMENTARY_CHARGE` | `1.602176634e-19` | $\text{C}$ | Elementary charge $e$ used in `collection.py` to convert total initial ionization charge, taken from `ELEMENTARY_CHARGE_C` in `core/model/constants.py` |
| `ROUNDS` | `6` | rounds | Maximum number of window-shrinking iterations in `core_width` (`resolution.py`) |
| `MINIMUM_EVENTS` | `20` | count | Minimum total sample count and minimum per-round in-window sample count required by `core_width` (`resolution.py`) |
| Initial-window half-width multiplier | `8` | dimensionless | Multiple of `deviation` ($\text{MAD}$) around `median` used by `core_width` when `window=None` |
| Shrunk-window half-width multiplier | `2` | dimensionless | Multiple of `sigma` around `mean` used by `core_width` after each round to set the next window bounds `mean ± 2 * sigma` |
| `sigma` convergence tolerance | `5e-3` | dimensionless | Relative change threshold ($0.5\%$) used by `core_width` to declare `sigma` converged between consecutive rounds |
| Window-shrinking tolerance | `1e-3` | dimensionless | Relative width reduction threshold ($0.1\%$) below which `core_width` stops shrinking the window |
| Quantile interval | `[0.16, 0.84]` | dimensionless | Quantile endpoints used by `core_width` to compute `sigma68` from in-window samples |
| `step` | `1e-4` | dimensionless | Dimensionless parameter step used by `truncated_gaussian` for the second-order central-difference Hessian of the negative log-likelihood |
| `FWHM_OVER_SIGMA` | $2\sqrt{2\ln 2}$ | dimensionless | `resolution.py`; ratio of FWHM to standard deviation of a Gaussian, equation (15) |
| `MAD_TO_SIGMA` | `1.4826` | dimensionless | `resolution.py`; factor $1/\Phi^{-1}(3/4)$ that converts the median absolute deviation to a standard deviation, equation (16) |
| `CORE_SIGMAS` | `5` | dimensionless | `resolution.py`; multiple in the core criterion $\lvert x - m\rvert \le 5\,\sigma_{\text{MAD}}$, equation (16); no source |
| Constant-fraction key prefix | `"CFD"` | none | `waveform_stats.py` finds the constant-fraction timing channels in `data` by this prefix; the key names `CFD<percent>` come from `raser.core.reconstruction.event.cfd_label` |
| Waveform plot cap | `100` (`count > 100`) | waveforms | Maximum number of overlaid waveforms plotted per readout electrode by `WaveformStatistics.draw(vis=True)` (at most `101` added) |
| `n2_bin` (standard / `CFD<percent>`) | `100` / `30` | bins | `TH1F` bin counts in `time_resolution_fit` (`100` bins by default; `30` bins over the sorted `[2%, 98%]` quantile interval when `model` starts with `"CFD"` and sample count $\ge 20$), `amplitude_fit` (`100` bins), and `gravity_center_error_fit` (`100` bins) |
| `n2_bin` (centroid distribution) | `400` (`10*40`) | bins | Fixed `TH1F` bin count for the 1D centroid histogram in `gravity_center_fill` |
| Cluster-size binning | `11`, `[0, 11)` | bins, count | Bin count and bounds of the integer histogram `TH1I` in `cluster_size_fill` |
| Centroid-residual half-window width | `1` | electrode pitches | Half-width around the median sample `mid` defining the fitting range `[mid - 1, mid + 1]` in `gravity_center_error_fit` |
| Least bin width (literal) | `4` | `float64` steps | Lower limit of the width of a bin in `bin_edges`, the step being the larger of `np.spacing` at the bound of larger absolute value and the smallest normal `float64` (`np.finfo(float).tiny`); narrower bin edges cannot all differ |
| `n_bin`, `edges` | `20`, `np.linspace(-0.5, 0.5, 21)` | bins, electrode pitches | Bin count per axis and the `float64` bin edges shared by both axes of the 2D histogram `TH2F` in `ita_calibration` |
| `LANDAU_PEAK` | `-0.22278298` | none | `waveform_stats.py`: where ROOT's Landau density is highest for location `0` and width `1` (`TMath::Landau`) |

### Charge Collection Efficiency Calculation and Small-Sample Handling

`collection_efficiency(charge, pairs)` (`collection.py`) executes the following steps:

1. Convert inputs to `float64` arrays. `charge` accepts signed net charge per electrode with shape `(events, electrodes)` or signed total net charge per event with shape `(events,)`, in coulombs. `pairs` must have shape `(events,)` and match the event count of `charge`. An invalid shape, NaN or infinity in either input raises `ValueError`.
2. Each initial electron–hole pair count in `pairs` must be positive. A zero or negative count raises `ValueError` with the affected event indices.
3. Sum the two-dimensional input along the electrode axis, or take the one-dimensional input as the per-event sum. Per Eq. (1), take the absolute value of the sum and divide by `pairs * ELEMENTARY_CHARGE`. The dimensionless output has shape `(events,)`.
4. **Point aggregation and small-sample handling**: Downstream in `efficiency_spread(efficiencies)` of [../stages/analysis.md](../stages/analysis.md), if the number of events in the efficiency sample of a scan point is `count = len(efficiencies) < 2`, `TooFewValues: <count> events in the point, a mean and a spread need at least 2` is raised; the stage entry point `write_point` catches this exception, records `{"events": count, "error": str(too_few)}` in the `"collection"` section of `result.json`, and skips generating `efficiency.png`. When `count >= 2`, the unbiased sample standard deviation `spread = float(np.std(efficiencies, ddof=1))` and the standard error of the mean `spread / np.sqrt(count)` are computed.

### Single-Round Truncated-Gaussian Fit and Fit-Failure Handling

`truncated_gaussian(values, low, high)` (`resolution.py`) fits the sample array `values` already filtered to `[low, high]` in the following order:

1. Raise `ValueError` unless `low < high`. Raise `NoSpread` when all in-window values are equal or their population standard deviation `scale` is `0`. Otherwise rescale by setting `x = values / scale`, `a = low / scale`, `b = high / scale`, and `n = len(x)`.
2. **Bound-constrained negative log-likelihood minimization**: Define the parameter vector `parameters = [mean, ln_sigma]`, where $\tilde{\sigma} = \exp(\text{parameters}[1])$. At each evaluation, compute the standardized residuals `z = (x - mean) / sigma` and the in-window cumulative probability `inside` from Eq. (4), returning `float(0.5 * np.dot(z, z) + n * (parameters[1] + math.log(inside)))` per Eq. (5). Call `scipy.optimize.minimize` with initial guess `[float(x.mean()), 0.0]`, `method="L-BFGS-B"`, and `bounds=[(a, b), (None, None)]` to constrain the mean within `[a, b]`.
3. **Raise on non-convergence**: If the optimizer returns `not fit.success`, immediately raise `ArithmeticError: the fit in [<low>, <high>] did not converge: <fit.message>`.
4. **Central-difference Hessian inversion and rescaling**: At the optimal parameters `fit.x`, take `step = 1e-4` and iterate over symmetric index pairs `(i, j) in ((0, 0), (0, 1), (1, 1))` with $\mathbf{d}_i = \text{step}\cdot\mathbf{e}_i$ and $\mathbf{d}_j = \text{step}\cdot\mathbf{e}_j$, computing the $2\times 2$ curvature matrix `curvature` via the four-point second-order central difference:
   $$\text{curvature}[i, j] = \text{curvature}[j, i] = \frac{\mathcal{L}(\hat{\boldsymbol{\theta}} + \mathbf{d}_i + \mathbf{d}_j) - \mathcal{L}(\hat{\boldsymbol{\theta}} + \mathbf{d}_i - \mathbf{d}_j) - \mathcal{L}(\hat{\boldsymbol{\theta}} - \mathbf{d}_i + \mathbf{d}_j) + \mathcal{L}(\hat{\boldsymbol{\theta}} - \mathbf{d}_i - \mathbf{d}_j)}{4 \times (10^{-4})^2}$$
   Compute the square roots of the diagonal of the inverse `mean_error, ln_sigma_error = np.sqrt(np.diag(np.linalg.inv(curvature)))`, set `mean = fit.x[0]` and `sigma = math.exp(fit.x[1])`, and return the rescaled tuple `(mean * scale, mean_error * scale, sigma * scale, sigma * ln_sigma_error * scale)`.

### Multi-Round Window-Shrinking Iteration for Core Width and Insufficient-Event Handling

`core_width(values, window=None)` (`resolution.py`) iteratively extracts the distribution core width as follows:

1. **Input dimension and total sample-count check**: Convert `values` to a `float64` array. If `values.ndim != 1`, raise `ValueError: values have shape <values.shape>, expected (events,)`. If the total sample count `len(values) < MINIMUM_EVENTS` (`20`), raise `TooFewValues: <len(values)> values, fewer than 20`.
2. **Set and validate the initial window**:
   - If `window is None`, compute the initial window from the median and median absolute deviation in Eq. (2). If the finite bounds of this default window coincide, raise `NoSpread`. This occurs, for example, when more than half the samples equal the median. The exception message remains `the window [<low>, <high>] is empty`.
   - If `window` is not `None`, unpack `low, high = window`.
   - If `not low < high` (including `low >= high` or `NaN`), raise `ValueError: the window [<low>, <high>] is empty`.
3. **Iterative window-shrinking fits (at most `ROUNDS = 6` rounds)**: Initialize `fit = None`, and for `round_ = 1, ..., 6`:
   - **Select in-window samples**: Filter the closed-interval subset `inside = values[(values >= low) & (values <= high)]`.
   - **Check in-window sample count**: If `len(inside) < MINIMUM_EVENTS` (`20`):
     - If `fit is None` (fewer than `20` samples even in the first round), raise `TooFewValues: <len(inside)> of <len(values)> values are inside [<low>, <high>], fewer than 20`;
     - If `fit is not None` (fewer than `20` samples after shrinking in a later round), immediately `break` out of the loop and return the completed `fit` from the previous round.
   - **Single-round fit and statistics recording**: Set `previous = fit`, call `truncated_gaussian(inside, low, high)` to obtain `mean, mean_error, sigma, sigma_error`, compute `sigma68 = float(np.diff(np.quantile(inside, [0.16, 0.84]))[0] / 2)` per Eq. (7), and store the current round's result dictionary `fit` (with keys `"events"`, `"window"`, `"window_events"`, `"rounds"`, `"mean"`, `"mean_error"`, `"sigma"`, `"sigma_error"`, `"sigma68"`).
   - **Check three convergence and stopping criteria**:
     1. If `previous is not None` and `abs(sigma - previous["sigma"]) <= 5e-3 * previous["sigma"]`, `break` to stop iterating;
     2. Compute the next candidate window `new_low = mean - 2 * sigma`, `new_high = mean + 2 * sigma`; if `new_low < low` or `new_high > high` (either bound extends outside the current window), `break` to stop iterating;
     3. If `(high - low) - (new_high - new_low) <= 1e-3 * (high - low)` (the window width shrinks by no more than $0.1\%$), `break` to stop iterating.
   - **Update the window**: Set `low, high = new_low, new_high` and proceed to the next round.
4. Return `fit` after the loop ends. The [analysis stage](../stages/analysis.md) drops `NaN` for each timing channel before calling `core_width`. It records `TooFewValues` in `result.json` under `timing.error` and skips the timing plot. `NoSpread` and other fitting errors propagate. Inspect the differences between that channel and `truth` in `events.h5` for repeated values. If the sample still has spread, use `core_width(values, window=(low, high))` to specify a wider initial window.

### Energy Resolution Calculation and Small-Sample Handling

`mad_core_resolution(values)` (`resolution.py`) runs the following steps; step 1 is `fwhm_over_mean(values)`:

1. **FWHM/mean of the whole sample**: convert `values` to a `float64` array. `values.ndim != 1` raises `ValueError: values have shape <values.shape>, expected (events,)`; fewer than `2` values raises `TooFewValues: <n> values, a mean and a width need at least 2` (the same lower limit as `efficiency_spread`, a statistical-outcome state); a non-finite value raises `ValueError: values <indices> are not finite` and is not dropped silently; values that are all `0` raise `NoSpread: <n> values, all of them 0` (such as a point where no pair entered the drift); any other mean of `0` raises `ValueError: the mean of the values is 0, FWHM / mean is not defined`. Otherwise it returns `events`, `mean`, `sigma`, `resolution` from equation (15).
2. **Core criterion**: take `median = np.median(values)` and `mad_sigma = 1.4826 * np.median(np.abs(values - median))`. `mad_sigma == 0` (more than half of the values equal the median) raises `NoSpread: <n> values, more than half of them equal <median>`; the whole sample does not stand in for the core.
3. **FWHM/mean of the core samples**: take the samples with `np.abs(values - median) <= 5 * mad_sigma` and run step 1 on them, which gives `core_events`, `core_mean`, `core_sigma`, `core_resolution` by equation (17); these are returned in one dict with the keys of step 1 and `median`, `mad_sigma`.

`energy_resolution(values)` of [../stages/analysis.md](../stages/analysis.md) catches only `TooFewValues` and `NoSpread` and turns them into `events` and `error` in the result; any other `ValueError` propagates.

### Track Fitting and DUT Residual Widths (`tracking.py`)

`track_events(hits, placements, roles)` joins the reconstruction results of all slots of one job into tracks. All three arguments are dictionaries keyed by slot name, with slot order taken from `placements`; the function uses only the passed-in data. `hits[slot]` is `SlotHits(event, clusters, cluster_x, cluster_y)`, taken from the columns of the same names in that slot's event table. `placements[slot]` is `Placement(front, facing, rotation_z, l_x, l_y, l_z, p_x, p_y, rotation_x, rotation_y)` (`rotation_x`, `rotation_y` in degrees, default `0`), where `front` is $\mathbf{P}$ of Eq. (12) (`[x, y, z]`, $\mu\text{m}$), worked out by the caller from the setup's `along_beam`. `roles[slot]` is `"reference"` or `"dut"`.

1. **Input validation**: if the slot names of the three dictionaries differ, raise `ValueError` (`the slots of hits, placements and roles differ`); if there are fewer than `2` reference layers, or if all reference layers have the same $Z$, raise `ValueError` (`a track needs reference layers at two or more z`); if `rotation_z` is a boolean or is outside the set `0`, `90`, `180`, `270`, or `facing` is not `"upstream"` or `"downstream"`, raise `ValueError`; if `rotation_x` or `rotation_y` is not a number below `90` in magnitude (`NaN` and booleans do not count), raise `ValueError` (`slot '<slot>' has rotation_x <value>: expected degrees below 90 in magnitude`, the same test as when [Energy Deposition and Ionization](deposit.md) parses a slot); if a reference layer is tilted, raise `ValueError` (`reference slot <slot> is tilted: the track is fitted to untilted layers`).
2. **Event alignment**: the union of event IDs across all slots, sorted in ascending order, gives the rows of the result; for an event not recorded at a slot, that slot's cluster count is `0`.
3. **Selection**: events in which every slot has exactly `1` cluster are marked `selected = True`.
4. **Coordinate transformation and fitting**: slots with `1` cluster compute $(X, Y, Z')$ via Eq. (12), otherwise `NaN`. Selected events compute $k_x, b_x, k_y, b_y$ via Eq. (13) and the residuals at all slots and $\chi^2$ via Eq. (14), the residuals of a tilted DUT via Eq. (14a); for unselected events these quantities are `NaN`. When $|(k_x,k_y,1)\cdot\mathbf{n}| \le 10^{-12}\|(k_x,k_y,1)\|$, the track is treated as parallel to the middle plane. Both residuals for that event and slot are `NaN`. The reference fit and the other events are still computed.
5. Return `TrackEvents`: `slots`, `roles`, `z` (the $Z$ of each slot's middle-plane center), and the columns `event`, `selected`, `x`, `y`, `z` (`(events, slots)`, with `columns["z"]` storing each cluster's world $Z'$), `kx`, `bx`, `ky`, `by`, `chi2` (`(events,)`), `residual_x`, `residual_y` (`(events, slots)`).

`residual_widths(tracks)` reads the `TrackEvents` of all jobs at a scan point. If `slots` or `roles` differ across jobs, it raises `ValueError`. For each slot with role `"dut"`, it concatenates `residual_x` and `residual_y` of the selected events of all jobs into separate columns, drops non-finite values, calls `core_width` on each, and returns `{slot: {"x": result, "y": result}}`, where each result is the dictionary returned by `core_width`, in $\mu\text{m}$, and `"sigma"` is $\sigma_{\text{Tol}}$ along that direction. If `core_width` raises `TooFewValues`, the result for that direction becomes `{"events": number of values, "error": error text}`.

When one direction raises `NoSpread`, its result contains `events`, `degenerate=True`, `sigma=0.0`, `mean`, `median`, `sigma68`, `std`, and `error`. The mean, median, half the 16th-to-84th-percentile span, and population standard deviation use all finite selected residuals in that direction and are in $\mu\text{m}$. The other direction is processed independently.

### Water Stopping Power and Path Length Integration (`wepl.py`)

`water_stopping_power(energy)` evaluates Eq. (18) elementwise and returns a `float64` array shaped like the input. `wepl(e_in, e_out)` broadcasts its two inputs under NumPy rules and evaluates Eq. (19) for each pair using `scipy.integrate.quad`, with an absolute tolerance of `1e-12 g/cm²` and a relative tolerance of `1e-10` on the areal-density integral. It returns a `float64` array of the broadcast shape in mm. Scalar calls return zero-dimensional arrays. The command-line workflow calls only `wepl` (which integrates via internal `_water_stopping_power`); `water_stopping_power` is kept as a library function for direct use in scripts and tests.

Energy inputs accept real numeric scalars or array-like values and are checked in `float64`. Booleans, complex numbers, strings, masked values, non-finite values, and out-of-range energies raise `ValueError`. Energy bounds are checked before broadcasting, and range errors identify the argument and its input indices. Shapes that cannot broadcast also raise `ValueError`.

When both endpoints are valid, `e_out == e_in` returns 0. If `e_in < e_out <= e_in + 1e-9` MeV, the function treats the exit energy as equal to the entrance energy and returns 0. Larger reversals raise `ValueError` with the broadcast indices. Any invalid element causes the entire call to raise.

### Waveform Statistics Accumulation and ROOT Histogram Fitting

`WaveformStatistics` (`waveform_stats.py`) processes single-event `InputWaveform.data` dictionaries and produces ROOT statistical plots in the following steps:

1. **Set electrode count and pitches from the device model (`__init__`)**: Read `det_model = my_d.det_model.lower()`:
   - If `det_model == 'planar'` or `det_model == 'lgad'`: set `my_d.read_ele_num` to `1`, `self.pitch_x = my_d.l_x`, and `self.pitch_y = my_d.l_y`;
   - If `'strip' in det_model`: keep `my_d.read_ele_num` unchanged, set `self.pitch_x = my_d.p_x` and `self.pitch_y = my_d.l_y`;
   - If `'pixel' in det_model`: set `my_d.read_ele_num` to `my_d.x_ele_num * my_d.y_ele_num`, `self.pitch_x = my_d.p_x`, and `self.pitch_y = my_d.p_y`;
   - Otherwise raise `ValueError: Unsupported detector model for waveform statistics: <my_d.det_model>`.
   Then initialize `self.data = {}` and `self.waveforms = [[] for i in range(my_d.read_ele_num)]`.
2. **Append single-event features (`fill_data`)**: For every `key` in the input dictionary `data`, append `data[key]` to `self.data[key]`.
3. **Validate output tag and optionally plot overlaid waveforms (`draw(output_path, tag, vis=False)`)**:
   - If `tag is None`, raise `ValueError: Waveform statistics output tag must be explicit`.
   - Create directory `Path(output_path).mkdir(parents=True, exist_ok=True)`.
   - If `vis is True`, for each electrode $j \in [0, \text{read\_ele\_num} - 1]$, iterate through `self.waveforms[j]` breaking when `count > 100` (at most the first `101` waveforms per electrode), build a `ROOT.TMultiGraph`, and save `waveform_electrode_<j>.pdf` and `.png`.
4. **Binned Gaussian fit of timing distributions (`time_resolution_fit`)**: Filter `None` via `remove_none` on `self.data["ToA"]` and on every key of `self.data` that starts with `"CFD"` in turn:
   - Take `x2_min = min(data)` and `x2_max = sorted(data)[len(data) - 1]` (if `data` is empty, catch `ValueError`, print `"No valid data for <model>"`, and set `x2_min = 0`, `x2_max = 0`), with default `n2_bin = 100`.
   - If `model.startswith("CFD")` and `len(data) >= 20`, set `x2_min` and `x2_max` to the elements of `sorted_data` at indices `int(0.02 * (len(sorted_data) - 1))` and `int(0.98 * (len(sorted_data) - 1))`, and set `n2_bin = 30`.
   - Fill `ROOT.TH1F("", "", n2_bin, bin_edges(x2_min, x2_max, n2_bin))` (`bin_edges` gives `n2_bin + 1` strictly increasing `float64` bin edges, equally spaced from `x2_min` to the `float64` next above `x2_max`, so that a value equal to `x2_max` lies in the last bin; when `x2_min` equals `x2_max` the range is one unit wide about that value; a range narrower than `4` `float64` steps per bin (a step being at least the smallest normal `float64`) has its lower end moved down to that width; a range that is not finite, or with `x2_max < x2_min`, raises `ValueError: histogram range <x2_min> to <x2_max>: a finite range, the lower bound first`), call `fit_data_normal` to fit `'gaus'` (option `"ROQ+"`) on `[x2_min, x2_max]`, multiply `sigma` and `sigma_error` by `1e12` to convert to $\text{ps}$ per Eq. (9), and write `<tag>_<model>.pdf` and `.C`. Both the input and return values of the fit are in $\text{s}$, becoming $\text{ps}$ after multiplication by `1e12`.
5. **Binned Landau fit of charge, amplitude, and time over threshold (`amplitude_fit`)**: Filter `None` on `self.data["charge"]`, `self.data["amplitude"]`, and `self.data["ToT"]` in turn, fill a `100`-bin `ROOT.TH1F` with the bin edges of `bin_edges` over `[min(data), max(data)]` (setting `[0, 0]` when catching `ValueError` on an empty list), call `fit_data_landau` to fit `'landau'` (option `"ROQ+"`) on `[x2_min, x2_max]`, print `%.3g #pm %.3g a.u.` in the legend (Landau `mpv` and `sigma`), and write `<tag>_<model>.pdf` and `.C`.
6. **Cluster centroid and cluster size histograms (`gravity_center_fill`, `cluster_size_fill`)**:
   - `gravity_center_fill` filters `None` on `"gravity_center_ToT"`, `"gravity_center_amplitude"`, and `"gravity_center_charge"` in turn over `[min(data), max(data)]`; if empty (`IndexError` or `ValueError`), print `"No valid data for <model>"` and return immediately. When non-empty, fill a `400`-bin `ROOT.TH1F` with the bin edges of `bin_edges` and write `<tag>_<model>.pdf` and `.C`. The bin count `n2_bin = 10*40` is chosen for strip detectors and hard-coded.
   - `cluster_size_fill` filters `None` on `self.data["cluster_size_ToT"]`, `self.data["cluster_size_amplitude"]`, and `self.data["cluster_charge"]` (written with filename label `"cluster_size_charge"`), fills a `ROOT.TH1I` with `11` bins over `[0, 11)`, and writes `<tag>_<model>.pdf` and `.C`.
7. **Binned Gaussian fit of centroid position residuals (`gravity_center_error_fit`)**: Filter `None` on `"gravity_center_ToT_error"`, `"gravity_center_amplitude_error"`, and `"gravity_center_charge_error"` in turn and take the sorted median `mid = sorted(data)[int(len(data) / 2)]`; if empty (`IndexError`), print `"No valid data for <model>"` and return immediately. When non-empty, fill a `100`-bin `ROOT.TH1F` with the bin edges of `bin_edges(mid - 1, mid + 1, 100)`, fit `'gaus'` via `fit_data_normal`, and write `<tag>_<model>.pdf` and `.C`.
8. **2D $\eta$ position-calibration histogram (`ita_calibration`)**: Pair `"gravity_center_ToT"`, `"gravity_center_amplitude"`, and `"gravity_center_charge"` with `self.data["original_x"]` in turn, discard events whose centroid is `None`, fill a `20 × 20`-bin `ROOT.TH2F("", "", 20, edges, 20, edges)` with `edges = np.linspace(-0.5, 0.5, 21)` according to Eq. (11) (`cell_offset`), draw with `"COLZ"`, and write `<tag>_<model>.pdf` and `.C`. Both axes run from `-0.5` to `0.5`.

## Software Implementation

### Module and Function Responsibilities

- `collection.py`: imports the elementary charge `ELEMENTARY_CHARGE_C` from `core/model/constants.py` as `ELEMENTARY_CHARGE` and implements the per-event charge collection efficiency function `collection_efficiency`.
- `resolution.py` implements the single-window truncated-Gaussian fit `truncated_gaussian`, the iterative core-width estimator `core_width`, and FWHM/mean estimators `fwhm_over_mean` and `mad_core_resolution` for the whole sample and the core. The fits report insufficient samples or zero spread with `TooFewValues` or `NoSpread`.
- `strip_angle/`: estimators of the projected track slope $q = \mathrm{d}x/\mathrm{d}z$ and of the entrance position of a single strip layer from multi-strip waveforms. `features.py` (requiring at least three strip waveforms) and `joint_features.py` (supporting two or three ordered strip waveforms) take features from the waveforms; both require the time axis to cover the whole baseline and signal windows (otherwise `ValueError`) and interpolate the signal window linearly to its edges between samples; `joint_features.py` takes the noise floor `current_noise_floor_A` (default `1e-8` A) for `current_A` input and `noise_floor` for `frontend_mV` input; `StripRegressor` in `strip_regression.py` does the `difference-peak`, `difference-waveform`, `ridge` and `mlp` regressions; `response.py` and `joint_strip.py` give the template response and split-conformal regions; an uncalibrated model cannot be saved, and the joint calibration writes the model only once all quantiles are computed, so a failed one can be retried with more events; `score` and `evaluate` in `metrics.py` score against the truth, raising `ValueError` when `rows` is empty (and in `evaluate` when `rows` and `fs` differ in length), and raising `ValueError` naming the event and the field when a truth, candidate or region width taking part is not finite or has the wrong dimension. The template response and the joint model are functions of the library that the telescope does not call. `timing.py` takes, in each event, the electrode above threshold with the largest amplitude as the center strip C and the two beside it as L and R (both must be traced, otherwise the event is left out; a table with fewer than three electrodes gives empty arrays for every fraction), and at every constant fraction of the event table gives from the column `CFD` $t_C - t_L$, $t_R - t_C$ and $t_R - t_L$ [s] and the order: `ranks` ranks the three (`0` for the earliest, the same rank for the same time, `-1` for `NaN`); `order_of` requires strict inequalities (`left < center < right` for `LCR`, `right < center < left` for `RCL`, while ties and `NaN` both map to `other`); `summary` gathers, per true angle and fraction, the share of each order and the mean and sample standard deviation (`ddof=1`) of each time difference, raising `ValueError` on empty inputs (no scan points, no jobs at a point, or no fractions) or when fraction sets differ across jobs at a point or across scan angles; `draw_order_vs_angle(entries, path)` and `draw_dt_vs_angle(entries, path)` write `.png` and `.pdf` into the caller-supplied directory `path`, raising `ValueError` on empty inputs or when fraction sets differ across angles. `opposite_area` expects the caller to pass a pulse already normalized to positive polarity with its baseline subtracted, returns the area of its largest lobe below zero (taken positive, [V s]), and raises `ValueError` on non-finite samples or non-positive/non-finite `dt`; `aligned_samples` interpolates the pulses of one event linearly on one set of times (`32` points from $0.3\ \text{ns}$ before to $2.5\ \text{ns}$ after the CFD time of C) and raises `ValueError` on a non-finite `anchor`, unequal lengths, a non-strictly-increasing time axis, or a window outside a waveform. The analysis computes all of these from the column `CFD` and the digitized waveforms; the event table holds none of them. No stage calls it yet.
- `tracking.py`: implements the experiment-level statistics of the telescope. `track_events` transforms the clusters of each slot into global coordinates, fits straight tracks, and computes residuals; `residual_widths` gives the core width of each DUT's residuals; `draw_track` and `draw_residual` draw the plots.
- `wepl.py` provides `water_stopping_power` and `wepl` for electronic mass stopping power in water and the water-equivalent path length of protons (the command-line workflow calls `wepl`; `water_stopping_power` is kept for direct use in scripts and tests).
- `waveform_stats.py`: implements the PyROOT binned Gaussian fit `fit_data_normal`, the binned Landau fit `fit_data_landau`, the histogram bin edges `bin_edges`, the offset within a cell `cell_offset`, and the statistical plotting class `WaveformStatistics` for single-event reconstruction dictionaries.

### Core Data Structures

- Return dictionary of `core_width` (`resolution.py`): fit result dictionary for the core width of a single channel's distribution, containing total input sample count `"events"` (count), final-round fitting window `"window"` (two-element float tuple `(low, high)`, in the same units as input `values`), in-window sample count of the final round `"window_events"` (count), number of rounds actually performed `"rounds"` (rounds), truncated-Gaussian fitted mean `"mean"` and standard error `"mean_error"` (same units as input), truncated-Gaussian fitted standard deviation `"sigma"` and standard error `"sigma_error"` (same units as input), and half the $16\%$–$84\%$ quantile span of the final-round in-window samples `"sigma68"` (same units as input).
- `TooFewValues` (`resolution.py`): exception class inheriting from `ValueError`, indicating that the total sample count or first-round in-window sample count is below the statistical minimum (`< 20` in `core_width`, `< 2` in `efficiency_spread` of `stages/analysis`), representing a statistical-outcome state rather than a fitting-algorithm crash.
- `NoSpread` (`resolution.py`) inherits from `ValueError` and indicates that the sample provides no core spread, for example when the median absolute deviation is `0` or all in-window values are equal. An explicitly empty window raises plain `ValueError`.
- `mad_core_resolution` return dict (`resolution.py`): `"events"` (count), `"mean"`, `"sigma"` (in the unit of the samples), `"resolution"` (dimensionless) are `fwhm_over_mean` of the whole sample; `"median"`, `"mad_sigma"` (in the unit of the samples); `"core_events"` (count), `"core_mean"`, `"core_sigma"` (in the unit of the samples), `"core_resolution"` (dimensionless) are `fwhm_over_mean` of the core samples.
- `WaveformStatistics` (`waveform_stats.py`): multi-event waveform feature accumulator and ROOT plotting instance containing the device object `detector` (`Detector`), effective readout electrode pitches `pitch_x` and `pitch_y` ($\mu\text{m}$), crossing threshold `threshold` and amplitude threshold `amplitude_threshold` (same voltage units as `InputWaveform`), output directory path string `output_path` (populated after calling `draw`), feature dictionary `data` collecting per-event values by name (`"ToA"`, `"CFD<percent>"`, `"ToT"` [$\text{s}$]; `"amplitude"`, `"charge"` [same voltage units as input]; `"gravity_center_*"`, `"gravity_center_*_error"` [multiples of electrode pitch, dimensionless]; `"cluster_size_*"`, `"cluster_charge"` [count]; `"original_x"` [$\mu\text{m}$]), and per-electrode list `waveforms` storing `(t, v)` traces (time in $\text{s}$, voltage in the input waveform's units).

## Interface

For the command-line entry point and multi-point experiment aggregation workflow, see [../stages/analysis.md](../stages/analysis.md). All inputs to `collection_efficiency` and `core_width` come from function arguments; the statistical analysis stage calls `core_width` with default `window=None`, so an explicit initial window can be given only when calling it directly from Python (the reconstruction thresholds, constant-fraction list, and edge directions needed by [../stages/analysis.md](../stages/analysis.md) are read from the attributes of upstream `reconstruction.h5`). When instantiating `WaveformStatistics(my_d, threshold, amplitude_threshold)` in Python, the device keys listed below are read from the `Detector` instance; all other parameters—number of fit rounds, minimum event count, window multipliers, Hessian step size, and histogram binning—are hard-coded.

### Keys Read from Device Files

| Key or Derived Attribute | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `det_model` | none (required by `WaveformStatistics`) | none | Device model identifier; lowercased value must be `'planar'`, `'lgad'`, or contain `'strip'` or `'pixel'`, determining the readout electrode count and `pitch_x`, `pitch_y` |
| `l_x`, `l_y` | none (required) | $\mu\text{m}$ | Used as `pitch_x` and `pitch_y` for `'planar'` or `'lgad'`; `l_y` is used as `pitch_y` for `'strip'` |
| `p_x`, `p_y` | see [device.md](device.md) | $\mu\text{m}$ | `p_x` is used as `pitch_x` for `'strip'` or `'pixel'`; `p_y` is used as `pitch_y` for `'pixel'` |
| `read_ele_num` | see [device.md](device.md) | count | Total number of readout electrodes; overwritten in place by `WaveformStatistics.__init__` to `1` for `'planar'`/`'lgad'` and to `x_ele_num * y_ele_num` for `'pixel'` |
| `x_ele_num`, `y_ele_num` | see [device.md](device.md) | count | Used in `'pixel'` mode to compute the total readout electrode count `x_ele_num * y_ele_num` |

### Input and Output Files

When [../stages/analysis.md](../stages/analysis.md) invokes `collection_efficiency` and `core_width`, it reads HDF5 files from the `deposit`, `current`, and `reconstruction` nodes of the same scan point, accessed via `points/latest/<point>/deposit/`, `points/latest/<point>/current/`, and `points/latest/<point>/reconstruction/`. Single-point outputs `events.h5` and `result.json` are written into that point's `analysis` node, accessed via `points/latest/<point>/analysis/`; the cross-point output `points.json` is written under `<experiment>/analysis/`.

#### Attributes and Datasets of Upstream Input Files

| Source File | Name and Category | Shape and Type | Unit | Purpose |
| --- | --- | --- | --- | --- |
| `current.h5` ([current.md](current.md)) | Dataset `event` | `(events,)`, `int64` | none | Verified to match the event ID set of `reconstruction.h5` exactly |
| `current.h5` ([current.md](current.md)) | Dataset `charge` | `(events, len(electrodes))`, `float64` | $\text{C}$ | Passed as `charge` to `collection_efficiency(charge, pairs)`; the absolute value of its sum over the electrodes is also the collected charge of the event, passed to `mad_core_resolution` |
| `current.h5` ([current.md](current.md)) | Dataset `sensitive_pairs` | `(events,)`, `float64` | pairs | The pairs that entered the drift, passed as `pairs` to `collection_efficiency(charge, pairs)`; a missing column, `NaN` or a negative value is an error |
| `reconstruction.h5` ([reconstruction.md](reconstruction.md)) | Attribute `electrodes` | string array | none | Readout electrode names in order, matching `cluster_seed` indices and 2D/3D electrode axes |
| `reconstruction.h5` ([reconstruction.md](reconstruction.md)) | Attributes `threshold`, `amplitude_threshold`, `fractions`, `edge` | `float64`, `float64`, `float64[]`, string array | $\text{V}$, $\text{V}$, dimensionless, none | Verifies that reconstruction parameters agree across all jobs of the scan point, and divides both thresholds by `1e-3` to write them in $\text{mV}$ to `result.json` |
| `reconstruction.h5` ([reconstruction.md](reconstruction.md)) | Datasets `event`, `selected`, `cluster_seed` | `(events,)`, `int64` / `bool` / `int64` | none | Filters events satisfying `selected == True` (single cluster on pixel tables) and picks the seed electrode via `cluster_seed` (legacy tables without it fall back to the largest-amplitude electrode in the row) |
| `reconstruction.h5` ([reconstruction.md](reconstruction.md)) | Datasets `ToA`, `ToT`, `CoG`, `amplitude`, `baseline`, `noise` | `(events, electrodes)`, `float64` | first three $\text{s}$, last three $\text{V}$ | Extracts timing and waveform voltage quantities on the cluster seed electrode (or largest-amplitude electrode for legacy tables) for selected events |
| `reconstruction.h5` ([reconstruction.md](reconstruction.md)) | Dataset `CFD` | `(events, electrodes, fractions)`, `float64` | $\text{s}$ | Extracts `CFD<percent>` timestamps (key names from `cfd_labels`) on the cluster seed electrode (or largest-amplitude electrode for legacy tables) for each constant fraction `part` of selected events |
| `deposit.h5` ([deposit.md](deposit.md)) | Datasets `event`, `count`, `t` | `(recorded_events,)`, `int64` / `(sum(count),)`, `float64` | none, steps, $\text{s}$ | Takes the minimum `t` across all deposition steps of each event as the true reference time `truth` ($\text{s}$), passing `time - truth` to `core_width` |

Limitation: per-electrode separate summaries across multi-electrode devices (such as individual cflm pad summaries) are not yet wired into generic single-point statistics; timing analysis reads the cluster seed electrode of each selected event.

A multi-slot telescope reads `reconstruction.<slot>.h5` of every slot in the `reconstruction` nodes of all jobs at the same scan point and passes the four columns `event`, `clusters`, `cluster_x`, `cluster_y` to `track_events`; the seed and the hit time of each layer are given by `reconstruction` and only read here. `events.h5` then holds one row per selected event, with datasets `job`, `event`, `kx`, `ky` (dimensionless), `bx`, `by` ($\mu\text{m}$), `chi2` (dimensionless), and for every slot `x.<slot>`, `y.<slot>`, `residual_x.<slot>`, `residual_y.<slot>` ($\mu\text{m}$); `residual.<slot>.x` and `residual.<slot>.y` in `result.json` are the results of `residual_widths` for each DUT.

#### Output File `events.h5`

When the total number of recorded events at a scan point is $\ge 1$, `points/latest/<point>/analysis/events.h5` is written. The file has no HDF5 attributes and contains the following 1D datasets whose length equals the number of selected events `selected`:

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `job` | `(selected,)`, `int64` | none | 0-based index of the event's job in the scan point's job list `jobs` |
| `event` | `(selected,)`, `int64` | none | Geant4 event ID within its job |
| `ToA` | `(selected,)`, `float64` | $\text{s}$ | Arrival time at which the pulse crosses `threshold` (`NaN` if not found) |
| `ToT` | `(selected,)`, `float64` | $\text{s}$ | Duration of the pulse above `threshold` |
| `amplitude` | `(selected,)`, `float64` | $\text{V}$ | Maximum pulse amplitude above baseline |
| `baseline` | `(selected,)`, `float64` | $\text{V}$ | Arithmetic mean of the [$N_{\text{base}}$](../core/reconstruction.md#baseline-subtraction-and-polarity-inversion) samples in the pre-window |
| `noise` | `(selected,)`, `float64` | $\text{V}$ | Population standard deviation of the [$N_{\text{base}}$](../core/reconstruction.md#baseline-subtraction-and-polarity-inversion) samples in the pre-window |
| `truth` | `(selected,)`, `float64` | $\text{s}$ | Time of the earliest deposition step of the event in `deposit.h5` |
| `CoG` | `(selected,)`, `float64` | $\text{s}$ | Sample-weighted center-of-gravity time over the interval above threshold |
| `CFD<percent>` | `(selected,)`, `float64` | $\text{s}$ | Constant-fraction timing timestamp, where `<percent>` is `100 * part` to six significant digits (`NaN` if not found) |

#### Statistics in Output Files `result.json` and `points.json`

In the table below, `result.json` refers to `points/latest/<point>/analysis/result.json` and `points.json` refers to `<experiment>/analysis/points.json`.

| File and Key Path | Type or Shape | Unit | Meaning |
| --- | --- | --- | --- |
| `result.json`: `reconstruction.threshold`, `amplitude_threshold` | `float` | $\text{mV}$ | Reconstruction crossing threshold and cluster-seed channel amplitude threshold (written when recorded events exist) |
| `result.json`: `reconstruction.fractions`, `edge` | `list[float]`, `list[str]` | dimensionless, none | Constant-fraction timing fraction list and per-electrode pulse-edge directions (written when recorded events exist) |
| `result.json`: `collection.events` | `int` | count | Number of events in the efficiency sample (events without a pair in the drift are left out, see `collection.left_out`) |
| `result.json`: `collection.left_out` | `int` | count | Number of events at the scan point without a pair in the drift, which have no efficiency and are left out of the sample (written when there are any) |
| `result.json`: `collection.mean`, `mean_error`, `spread` | `float` | dimensionless | Mean, standard error of the mean, and sample standard deviation (`ddof=1`) of `collection_efficiency` over the recorded events that put a pair into the drift (written when `events >= 2`) |
| `result.json`: `collection.error` | `str` | none | `TooFewValues` message written in place of `mean`, `mean_error`, and `spread` when `events < 2` |
| `result.json`: `timing.events`, `selected` | `int` | count | Total number of recorded events and number of selected events at the scan point |
| `result.json`: `timing.polarity` | `float` | dimensionless | Pulse-edge polarity sign: `1.0` for `"rising"`, `-1.0` for `"falling"` (written when recorded events exist) |
| `result.json`: `timing.times.<channel>` | `dict` | see right | `<channel>` is `"ToA"`, `"CoG"`, or each `"CFD<percent>"`; contains `"events"` (count), `"window"` (`[low, high]`, $\text{s}$), `"window_events"` (count), `"rounds"` (rounds), `"mean"`, `"mean_error"`, `"sigma"`, `"sigma_error"`, `"sigma68"` (all $\text{s}$) computed by `core_width` on non-`NaN` `time - truth` values, plus `"missing"` (count of selected events where the channel is `NaN`) |
| `result.json`: `timing.error` | `str` | none | Explanation written in place of `timing.times` when the point has `0` events or any timing channel triggers `TooFewValues` |
| `result.json`: `energy_resolution.charge` | `dict` | see right | Always written; `mad_core_resolution` of the collected charge of all recorded events: `events`, `mean`, `sigma`, `median`, `mad_sigma`, `core_mean`, `core_sigma` ($\text{C}$), `core_events` (count), `resolution`, `core_resolution` (dimensionless); only `events` and `error` when the sample is too small or has no core |
| `result.json`: `energy_resolution.amplitude` | `dict` | see right | Written when the point has at least `1` recorded event; `mad_core_resolution` of the read-out amplitude of the selected events, keys as `charge`, with quantities that carry a unit in $\text{V}$; only `events` and `error` when the sample is too small or has no core |
| `points.json`: `[i].energy_resolution` | `dict` | dimensionless | Always written; keys `charge`, `amplitude`, each `{"resolution", "core_resolution"}`; a quantity without a result is omitted, and `{}` when neither has one |
| `points.json`: `[i].point`, `[i].<scanned_key>` | `str`, depends on option | none, depends on option | Written when more than `1` scan point has results; point name and values of scan options that vary across points |
| `points.json`: `[i].events`, `left_out`, `efficiency`, `efficiency_error`, `selected` | `int`, `float \| null` | count, dimensionless | Events in the efficiency sample, events left out of it (`0` when none), mean charge collection efficiency and standard error (`null` when unavailable), and selected event count at that point |
| `points.json`: `[i].<channel>` | `dict` | $\text{s}$ | `{"sigma68", "sigma", "sigma_error"}` for each timing channel at that point (omitted when timing resolution is unavailable at that point) |

### Plot Output

The table below lists the ROOT statistical plots generated directly by `WaveformStatistics.draw(output_path, tag, vis)`, the Matplotlib timing plots written by `strip_angle/timing.py` into the caller-supplied directory `path`, and the Matplotlib statistical plots generated by [../stages/analysis.md](../stages/analysis.md) from the outputs of `collection_efficiency` and `core_width`; the latter two groups each have a `.png` and a `.pdf`, with stage output `trend` written under `<experiment>/analysis/` and the other stage plots under `points/latest/<point>/analysis/`:

| Filename | Content | Axis Units |
| --- | --- | --- |
| `waveform_electrode_<j>.pdf`, `.png` | Up to the first `101` overlaid waveforms (`TMultiGraph`) for electrode $j$, drawn by `WaveformStatistics.draw(vis=True)` | Horizontal axis $\text{s}$; vertical axis follows input waveform voltage units |
| `<tag>_ToA.pdf`, `.C`; `<tag>_CFD<percent>.pdf`, `.C` | 1D timing histogram (`100` bins for `ToA`; `30` bins over the `[2%, 98%]` quantile interval for `CFD<percent>` when sample count $\ge 20$) and `'gaus'` fit curve drawn by `WaveformStatistics.time_resolution_fit`, with $\sigma \pm \sigma_\sigma$ ($\text{ps}$) in the legend | Horizontal axis `<model> [s]`, vertical axis `Events` (count) |
| `<tag>_charge.pdf`, `.C`; `<tag>_amplitude.pdf`, `.C`; `<tag>_ToT.pdf`, `.C` | `100`-bin 1D histogram and `'landau'` fit curve drawn by `WaveformStatistics.amplitude_fit`, with `mpv ± sigma a.u.` in the legend | Horizontal axis `<model> [a.u.]` (filled `ToT` values are in $\text{s}$), vertical axis `Events` (count) |
| `<tag>_gravity_center_ToT.pdf`, `.C`; `..._amplitude.pdf`, `.C`; `..._charge.pdf`, `.C` | `400`-bin 1D cluster-centroid histogram drawn by `WaveformStatistics.gravity_center_fill` when data are non-empty | Horizontal axis `<model>` (electrode index, dimensionless), vertical axis `Events` (count) |
| `<tag>_cluster_size_ToT.pdf`, `.C`; `..._amplitude.pdf`, `.C`; `..._charge.pdf`, `.C` | `11`-bin integer cluster-size histogram `TH1I` over `[0, 11)` drawn by `WaveformStatistics.cluster_size_fill` | Horizontal axis `<model>` (electrode count), vertical axis `Events` (count) |
| `<tag>_gravity_center_ToT_error.pdf`, `.C`; `..._amplitude_error.pdf`, `.C`; `..._charge_error.pdf`, `.C` | `100`-bin 1D position-residual histogram over `mid ± 1` around the median and `'gaus'` fit curve drawn by `WaveformStatistics.gravity_center_error_fit` when data are non-empty | Horizontal axis `<model>` (multiples of electrode pitch, dimensionless), vertical axis `Events` (count) |
| `<tag>_ita_calibration_ToT.pdf`, `.C`; `..._amplitude.pdf`, `.C`; `..._charge.pdf`, `.C` | `20 × 20`-bin 2D $\eta$ position-calibration plot `TH2F` (`"COLZ"`) drawn by `WaveformStatistics.ita_calibration` | Horizontal axis `Original x` (`[-0.5, 0.5]`, electrode pitches), vertical axis `Reconstructed x` (`[-0.5, 0.5]`, electrode pitches) |
| `track_<event>` or `track_job<job>_<event>` | Call `draw_track(tracks, event, path, *, job=None)` for each of the first `analysis.plots` selected events. The plot shows $X$-$Z$ on the left and $Y$-$Z$ on the right, with filled markers for reference layers, open markers for DUTs, and the straight line of Eq. (13). Supplying `job` includes the job number in the filename so events with the same ID in different jobs produce separate files. Each marker uses the cluster's world $Z'$ for that event. | Horizontal axis `z [mm]`, vertical axes `x [μm]`, `y [μm]` |
| `residual_<slot>` | `draw_residual` draws `64`-bin histograms of finite residuals for each DUT, with `residual_x` on the left and `residual_y` on the right. A successful fit uses `mean ± 8 * sigma`, shades the final window, draws the truncated-Gaussian curve, and gives $\sigma_{\text{Tol}}$ in the legend. With too few samples or a degenerate fit, it draws the histogram over the sample range and pads equal bounds on each side by `max(abs(min) * 0.1, 1.0)` μm. | Horizontal axes `Residual x [μm]`, `Residual y [μm]`, vertical axis `Events` |
| `strip_order_vs_angle.png`, `.pdf` | `draw_order_vs_angle(entries, path)` in `strip_angle/timing.py` writes to the caller-supplied directory `path` (not a stage output): one panel each for `LCR`, `RCL` and `other`, the share of those events against the true angle, one curve per fraction | Horizontal axis `true angle [degree]`, vertical axis `share of events` (`0` to `1`) |
| `strip_dt_vs_angle.png`, `.pdf` | `draw_dt_vs_angle(entries, path)` in `strip_angle/timing.py` writes to the caller-supplied directory `path` (not a stage output): the mean of $t_R - t_L$ (its standard deviation as the bar) against the true angle, one curve per fraction | Horizontal axis `true angle [degree]`, vertical axis `t_R - t_L [ns]` |
| `efficiency.png`, `.pdf` | `60`-bin charge collection efficiency histogram over the events of the efficiency sample with a black dashed vertical mean line, drawn by `stages/analysis` when that sample has $\ge 2$ events; the legend reads `<N> events` and `mean <mean>` | Horizontal axis `Charge collection efficiency` (dimensionless), vertical axis `Events` |
| `amplitude.png`, `.pdf` | `60`-bin pulse amplitude histogram of selected events with a black dashed vertical `amplitude_threshold` line, drawn by `stages/analysis` when recorded events $\ge 1$; the legend reads `<n> of <N> events` and `threshold <threshold> mV` | Horizontal axis `Amplitude [mV]`, vertical axis `Events` |
| `time_difference.png`, `.pdf` | `3 × 4` grid of `64`-bin time-difference histograms within `mean ± 8 * sigma` for `ToA`, `CoG`, and the first `10` `CFD*` channels, showing the final-round window shading and black truncated-Gaussian curve, drawn by `stages/analysis` when timing fits succeed; each subplot title is the channel name and its upper left corner shows `sigma68`, `sigma` and the in-window count | Horizontal axis `<channel> - truth [ps]`, vertical axis `Events` |
| `resolution_of_fraction.png`, `.pdf` | Truncated-Gaussian `sigma` (black filled circles with error bars) and `sigma68` (black open squares) versus constant fraction across all `CFD*` channels, drawn by `stages/analysis` | Horizontal axis `CFD fraction` (dimensionless), vertical axis `Time resolution [ps]` |
| `trend.png`, `.pdf` | Collection efficiency (left) and `sigma` of each `CFD*` channel (right) versus the scan variable, drawn by `stages/analysis` when multiple scan points exist and the sole varying scan parameter is numeric, one line per `CFD*` channel in the right panel | Horizontal axis `<scanned_key>`, left vertical axis `Charge collection efficiency` (dimensionless), right vertical axis `Time resolution [ps]` |
| `energy_resolution.png`, `.pdf` | `stages/analysis`, under the same conditions as `trend`: in ascending order of the scanned variable, two curves in each panel, the collected charge on the left and the read-out amplitude on the right: FWHM/mean of the whole sample (black circles, solid line) and FWHM/mean of the core samples (blue squares, dashed line); a point without a result for the quantity is left out of its panel | Horizontal axis `<scanned_key>`, vertical axis `Energy resolution of the charge`, `Energy resolution of the amplitude` (dimensionless, lower limit `0`) |

## References

- [1] H. Spieler, *Semiconductor Detector Systems*, Oxford University Press (2005), ISBN 978-0-19-852784-8, doi:10.1093/acprof:oso/9780198527848.001.0001
- [2] E. Tiesinga, P. J. Mohr, D. B. Newell, B. N. Taylor, “CODATA recommended values of the fundamental physical constants: 2018”, Rev. Mod. Phys. 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010
- [3] A. C. Cohen, “Estimating the Mean and Variance of Normal Populations from Singly Truncated and Doubly Truncated Samples”, Ann. Math. Statist. 21 (1950) 557, doi:10.1214/aoms/1177729751
- [4] F. James, *Statistical Methods in Experimental Physics*, 2nd ed., World Scientific (2006), doi:10.1142/6096
- [5] R. H. Byrd, P. Lu, J. Nocedal, C. Zhu, “A Limited Memory Algorithm for Bound Constrained Optimization”, SIAM J. Sci. Comput. 16 (1995) 1190, doi:10.1137/0916069
- [6] L. D. Landau, “On the energy loss of fast particles by ionisation”, in *Collected Papers of L. D. Landau*, Elsevier (1965) 417, doi:10.1016/B978-0-08-010586-4.50061-4
- [7] E. Belau, R. Klanner, G. Lutz, E. Neugebauer, H. J. Seebrunner, A. Wylie, T. Böhringer, L. Hubbeling, P. Weilhammer, J. Kemmer, U. Kötz, M. Riebesell, “Charge collection in silicon strip detectors”, Nucl. Instrum. Methods Phys. Res. 214 (1983) 253, doi:10.1016/0167-5087(83)90591-4
- [8] R. Brun, F. Rademakers, “ROOT — An object oriented data analysis framework”, Nucl. Instrum. Methods Phys. Res. A 389 (1997) 81, doi:10.1016/S0168-9002(97)00048-X
- [9] H. Jansen et al., “Performance of the EUDET-type beam telescopes”, EPJ Tech. Instrum. 3 (2016) 7, doi:10.1140/epjti/s40485-016-0033-2
- [10] ICRU Report 90, *Key Data for Ionizing-Radiation Dosimetry: Measurement Standards and Applications*, J. ICRU 14 (1), doi:10.1093/jicru_ndw043
- [11] S. Navas et al. (Particle Data Group), *Review of Particle Physics*, Phys. Rev. D 110 (2024) 030001, “Passage of particles through matter”, doi:10.1103/PhysRevD.110.030001
- [12] NIST, [PSTAR: Stopping Power and Range Tables for Protons](https://physics.nist.gov/PhysRefData/Star/Text/PSTAR-t.html), liquid water (material 276).
