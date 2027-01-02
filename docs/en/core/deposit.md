# Energy Deposition and Ionization (`core/deposit`)

`src/raser/core/deposit/` takes the device dimensions and material from the [device model](device.md) and the setup script, radioactive source or beam, and laser definitions from [energy deposition components](../components/deposit.md). It uses Geant4 or a straight-line toy MIP model to compute particle deposition steps in the device (when the setup provides multiple slots via `along_beam`, it computes each device's deposit steps for multiple devices in one run), converts the deposited energy of each step into electron-hole pairs, and writes `deposit.h5`; for lasers, it directly produces carrier groups according to the absorption coefficient and likewise writes `deposit.h5`. The deposit file is passed to [carrier drift and induced current](current.md) for drift simulation, the earliest deposition time of each event is passed to [statistical analysis](analysis.md) as `truth`, and the [telescope](../bench/telescope.md) also reads this file. For commands and settings in the `deposit` section, see the [energy deposition stage](../stages/deposit.md).

## Physics

### Ionization Energy and Electron-Hole Pairs

When a charged particle loses energy in a semiconductor, on average one electron-hole pair is created per $\varepsilon$ of energy deposited. The fluctuation in the number of pairs is smaller than Poisson fluctuations, with a variance equal to $F$ times the mean (the Fano factor). The mean and sampled numbers of pairs for each deposition step are:

$$\bar{N} = \frac{E}{\varepsilon \times 10^{-6}} \tag{1}$$

$$N = \max\bigl(0,\ X\bigr), \qquad X \sim \mathcal{N}\bigl(\bar{N},\ F\bar{N}\bigr) \tag{2}$$

where:

- $E$: deposited energy in the step, $\text{MeV}$;
- $\varepsilon$: mean ionization energy of the material, $\text{eV}$ (`PAIR_ENERGY_EV`, with $10^{-6}$ converting it to $\text{MeV}$);
- $\bar{N}$: mean number of electron-hole pairs, pairs;
- $F$: Fano factor, dimensionless (`FANO_FACTOR`);
- $\mathcal{N}(\mu, \sigma^2)$: Gaussian distribution with mean $\mu$ and variance $\sigma^2$;
- $N$: number of pairs written to the file, pairs.

Both equations are implemented by `ionized_pairs(event, material, fano)`. When `fano=True`, sampling follows Eq. (2); otherwise $N = \bar{N}$, and the material does not need a Fano factor. Values for each material:

| Material | `PAIR_ENERGY_EV` ($\text{eV}$) | `FANO_FACTOR` | Source |
| --- | --- | --- | --- |
| `"Si"` | `3.6` | `0.115` | Ionization energy is an approximation to the $3.65\ \text{eV}$ given in PDG Sec. 35.8, Table 35.10 [8]; Fano factor takes the asymptotic value $0.115$ [9], measured as $0.1161$ [10] |
| `"SiC"` | `7.83` | `0.128` | Electron-hole pair creation energy of 4H-SiC $(7.83 \pm 0.02)\ \text{eV}$ [11]; Fano factor $0.128$ [12] |
| `"Diamond"` | `13.1` | `0.382` | Measured on CVD diamond with $5.486\ \text{MeV}$ α particles from Am-241; Fano factor is $0.382 \pm 0.007$ [2] |

Direct-deposit devices use deposited energy (MeV) as the measured quantity. Equations (1) and (2) apply to slots that convert energy to pairs by material. For Fano fluctuations, see Ref. [1].

### Energy Loss in Geant4

The two source kinds `beam` and `decay_source` are transported by Geant4 [3, 4]. The physics list is `FTFP_BERT` plus `G4StepLimiterPhysics`. Only the process simulating nuclear decays adds `G4RadioactiveDecayPhysics` [5], and the radioactive decay time threshold is set to $10^{60}$ years so that nuclides of any lifetime decay. Production cuts keep the defaults of the physics list. Each device's logical volume (`"Device"` for a single device, or the slot name for multiple devices) carries a `G4UserLimits` whose maximum step length is the setup's `maxstep`. Geant4 also truncates steps at volume boundaries and physics processes. Each step whose pre-step point lies inside a device logical volume is recorded as a deposition step of that device:

$$E_k = \texttt{GetTotalEnergyDeposit}, \qquad \mathbf{r}_k = \tfrac{1}{2}\bigl(\mathbf{r}_k^{\text{pre}} + \mathbf{r}_k^{\text{post}}\bigr), \qquad \ell_k \le s_{\max} \tag{3}$$

where:

- $E_k$: total deposited energy of step $k$ inside the device, $\text{MeV}$;
- $\mathbf{r}_k^{\text{pre}}, \mathbf{r}_k^{\text{post}}$: pre-step and post-step points of the step, $\mu\text{m}$;
- $\mathbf{r}_k$: position of the deposition step, taken at the step midpoint, $\mu\text{m}$ (code comment notes: when the step endpoints lie on the device surface, rounding error may place an endpoint outside the device);
- $\ell_k$: step length, $\mu\text{m}$; $s_{\max}$: the setup's `maxstep`, $\mu\text{m}$.

The device material in Geant4 is built according to `material`: `"Si"` uses NIST `G4_Si`; `"Diamond"` uses `G4_C` with the density changed to $3.52\ \text{g/cm}^3$ (code comment: NIST `G4_C` is graphite at $2.0\ \text{g/cm}^3$); `"SiC"` is a compound of equal atomic fractions of Si and C with density $3.211\ \text{g/cm}^3$. The diamond density is taken from the PDG table of atomic and nuclear properties [8], and the 4H-SiC density is taken from Ref. [13]. The device's `material` takes only `"Si"`, `"SiC"`, or `"Diamond"` (the three materials with ionization energy and Fano factor); names defined in `G4SETUP["materials"]` and Geant4 NIST material names starting with `"G4_"` are used only for `material` in `objects`. Materials given by atomic shares (`"SiC"` and the custom materials of `materials`) are all built by `material_of` in `geant4/detector_construction.py`, which converts them to mass fractions via Eq. (25); applications (such as the pads of [cflm](../apps/cflm.md)) call it too. A material built so belongs to the Geant4 material table and Python does not hold it, since otherwise dropping the reference would leave a dangling entry in the table.

### Toy MIP Track

A toy MIP is a straight track passing through the device with fixed mean energy loss per unit length; after segmentation, each segment can fluctuate according to a Landau distribution [6]. The mean energy loss per unit length and the energy of each segment are:

$$\frac{dE}{dx} = n_{\text{MIP}}\,\varepsilon \times 10^{-6} \tag{4}$$

$$E_k = \begin{cases} \max\bigl(0,\ Y\bigr),\quad Y \sim \text{Landau}\Bigl(\dfrac{dE}{dx}\,\Delta l,\ w\,\Delta l\Bigr), & \texttt{landau\_sampling} = \texttt{true} \\[2ex] \dfrac{dE}{dx}\,\Delta l, & \texttt{landau\_sampling} = \texttt{false} \end{cases} \tag{5}$$

$$p(Y) = \frac{1}{\pi \sigma}\int_0^\infty e^{-t \ln t - \lambda t}\sin(\pi t)\,dt, \qquad \lambda = \frac{Y - \mu}{\sigma} \tag{6}$$

where:

- $n_{\text{MIP}}$: mean number of pairs per $\mu\text{m}$ of track, $\mu\text{m}^{-1}$ (`PAIRS_PER_UM`);
- $\varepsilon$: mean ionization energy from Eq. (1), $\text{eV}$;
- $dE/dx$: mean energy loss per unit length, $\text{MeV}/\mu\text{m}$;
- $\Delta l = L / n$: length of each segment, $\mu\text{m}$, where $L$ is the track length and $n$ is the number of segments;
- $w$: Landau width, $\text{MeV}/\mu\text{m}$ (`LANDAU_WIDTH_MEV_PER_UM`);
- $\mu = (dE/dx)\,\Delta l$, $\sigma = w\,\Delta l$: location and scale parameters of the Landau distribution (the same two parameters as ROOT's `TRandom::Landau`), $\text{MeV}$; drawn by `SeededGenerator.Landau` as $Y = \mu + \sigma\,(a X + \ln a)$ with $a = \pi/2$ and $X$ the stable law of index 1 and skewness 1 (SciPy `levy_stable`, S1 parameterization);
- $E_k$: deposited energy of segment $k$, $\text{MeV}$.

This is implemented by `mip_deposits`. The number of pairs in each segment is then obtained via `ionized_pairs` according to Eqs. (1) and (2), so when `landau_sampling` is `false` and `fano` is `false`, there are exactly $n_{\text{MIP}}$ pairs per $\mu\text{m}$. Only two materials are supported:

| Material | `PAIRS_PER_UM` ($\mu\text{m}^{-1}$) | $dE/dx$ ($\text{MeV}/\mu\text{m}$) | `LANDAU_WIDTH_MEV_PER_UM` ($\text{MeV}/\mu\text{m}$) |
| --- | --- | --- | --- |
| `"Si"` | `80.0` | `2.88e-4` | `1.78e-5` |
| `"SiC"` | `55.0` | `4.31e-4` | `2.46e-5` |

Si yields about $80$ pairs per $\mu\text{m}$: the most probable charge in $300\ \mu\text{m}$ of silicon is about $23\,000\ e$, i.e. about $77\ e/\mu\text{m}$ [8, 14]. SiC yields about $55$ pairs$/\mu\text{m}$, converted from $7.83\ \text{eV}$ and MIP energy loss. The Landau width follows PDG Ch. 34 [8]:

$$w = \frac{K}{2}\left\langle\frac{Z}{A}\right\rangle\frac{\rho}{\beta^2} \times 10^{-4} \tag{4a}$$

with $\beta = 1$, where $K/2 = 0.1535\ \text{MeV cm}^2/\text{g}$, $\rho$ is the density ($\text{g/cm}^3$), and $10^{-4}$ converts per $\text{cm}$ to per $\mu\text{m}$: $1.78\times10^{-5}\ \text{MeV}/\mu\text{m}$ for Si ($\langle Z/A\rangle = 0.4985$, $\rho = 2.329$), and $2.46\times10^{-5}\ \text{MeV}/\mu\text{m}$ for 4H-SiC ($\langle Z/A\rangle = 0.4988$, $\rho = 3.211$).

### Single-Photon and Two-Photon Absorption of Lasers

A laser pulse generates carriers in the device via optical absorption. In single-photon absorption (SPA), each absorbed photon produces one electron-hole pair, and the intensity attenuates along the beam path according to the Beer–Lambert law as $e^{-\alpha s}$. In two-photon absorption (TPA), following $dI/dz = -\alpha I - \beta_2 I^2$ [15], the generation rate is proportional to the square of the intensity and is concentrated near the focus. The beam is Gaussian, with a transverse radius that expands with distance from the focus.

When `alpha` is not given in the laser file, the absorption coefficient $\alpha$ is provided by `absorption_coefficient` according to the device material. Silicon uses table lookup:

$$\alpha(\lambda) = 100\,\exp\Bigl[\operatorname{interp}\bigl(10^{3}\lambda;\ \lambda_i,\ \ln \alpha_i\bigr)\Bigr] \tag{7}$$

4H-SiC has an indirect band gap, so absorption near the band edge requires phonon participation. It is computed from a semi-empirical model of phonon-assisted indirect transitions [16], taking the device temperature $T$:

$$\alpha(\lambda, T) = 100 \sum_{p=1}^{7} \sum_{\pm} \Bigl(n_p + \tfrac{1}{2} \pm \tfrac{1}{2}\Bigr) \Bigl\{ A_p \bigl[\hbar\omega - (E_{GX} \pm \hbar\Omega_p)\bigr]_+^{1/2} + B A_p \bigl[\hbar\omega - (E_{GX} \pm \hbar\Omega_p + E_{\text{ex}})\bigr]_+^{2} \Bigr\} \tag{7a}$$

$$\hbar\omega = \frac{h c}{e\,\lambda \times 10^{-6}}, \qquad n_p = \frac{1}{\exp(\hbar\Omega_p / k_B T) - 1}, \qquad E_{GX}(T) = E_{GX}(0) - \frac{\varepsilon\,\Theta}{2}\left[\bigl(1 + (2T/\Theta)^{q}\bigr)^{1/q} - 1\right] \tag{7b}$$

The photon energy, photon count, and Gaussian beam radius are:

$$h\nu = \frac{h c}{\lambda \times 10^{-6}}, \qquad N_\gamma = \frac{E_p}{h\nu} \tag{8}$$

$$w_0 = \frac{\text{FWHM}_s}{\sqrt{2\ln 2}}, \qquad z_R = \frac{\pi w_0^2 n}{\lambda}, \qquad w^2(s) = w_0^2\left[1 + \left(\frac{s - s_f}{z_R}\right)^2\right] \tag{9}$$

The number of pairs generated per unit path length (integrated over the transverse cross section) is:

$$\left.\frac{dN}{ds}\right|_{\text{SPA}} = \alpha\, N_\gamma\, e^{-\alpha s \times 10^{-6}} \tag{10}$$

$$\left.\frac{dN}{ds}\right|_{\text{TPA}} = \frac{\beta_2\, E_p^2\, e^{-2\alpha s \times 10^{-6}}}{2\,h\nu\,\pi\, w^2(s) \times 10^{-12}} \cdot \frac{\sqrt{2\ln 2}}{\sqrt{\pi}\,\tau} \tag{11}$$

The transverse distribution and the generation-time distribution are:

$$\frac{dN}{dA} \propto \exp\!\left(-\frac{k\, r^2}{w^2(s)}\right), \qquad k = \begin{cases} 2, & \text{SPA} \\ 4, & \text{TPA} \end{cases} \tag{12}$$

$$P(t) = \frac{2\sqrt{2\ln 2}}{\sqrt{2\pi}\,\tau}\exp\!\left(-\frac{4\ln 2\; t^2}{\tau^2}\right) \tag{13}$$

where:

- $\lambda$: wavelength, $\mu\text{m}$ (`wavelength` in the laser file is given in $\text{nm}$ and multiplied by $10^{-3}$);
- $\lambda_i, \alpha_i$: wavelengths ($\text{nm}$) and absorption coefficients ($\text{cm}^{-1}$) in the absorption-coefficient table, with `interp` denoting linear interpolation between adjacent rows and $100$ converting $\text{cm}^{-1}$ to $\text{m}^{-1}$;
- $\alpha$: absorption coefficient, $\text{m}^{-1}$;
- $\hbar\omega$: photon energy, $\text{eV}$ ($e$ is the elementary charge); $T$: `temperature` from the device file, $\text{K}$; $k_B = 8.617333262\times10^{-5}\ \text{eV/K}$ (CODATA 2018);
- $\hbar\Omega_p$, $A_p$: energy ($\text{eV}$) and transition coefficient ($\text{eV}^{-1/2}\,\text{cm}^{-1}$) of the $p$-th phonon, taken from Ref. [16], Table I ($E \perp c$, where $E$ is the optical electric field): $\hbar\Omega_p$ = 32.4, 45.7, 50.8, 67.8, 76.3, 95.8, 106.2 meV, $A_p$ = 0.5, 4, 7, 3.5, 23, 23, 40.5;
- $\pm$: upper sign for phonon emission, lower sign for phonon absorption; $n_p$: Bose occupation number of the phonon; $[x]_+ = \max(x, 0)$;
- $B = 60\ \text{eV}^{-3/2}$: ratio of continuum to exciton ground-state transition coefficients; $E_{\text{ex}} = 20\ \text{meV}$: exciton binding energy;
- $E_{GX}(T)$: exciton band gap, $\text{eV}$; $E_{GX}(0) = 3.267\ \text{eV}$, $\varepsilon = 3\times10^{-4}\ \text{eV/K}$, $\Theta = 450\ \text{K}$, $q = 2.9$ (Ref. [16], Eq. (5)), giving $E_{GX} = 3.233\ \text{eV}$ at $300\ \text{K}$;
- $h = 6.62607015\times10^{-34}\ \text{J}\cdot\text{s}$, $c = 2.99792458\times10^{8}\ \text{m/s}$ (exact in the 2019 SI); $h\nu$: photon energy, $\text{J}$;
- $E_p$: pulse energy `pulse_energy`, $\text{J}$; $N_\gamma$: number of photons in the pulse;
- $\text{FWHM}_s$: spatial full width at half maximum of the beam spot at the focus `spacial_FWHM`, $\mu\text{m}$; $w_0$: beam waist radius, $\mu\text{m}$;
- $n$: refractive index `refractionIndex`; $z_R$: Rayleigh length, $\mu\text{m}$ (if `l_Rayleigh` is given in the laser file, the given value is used);
- $s$: distance along the beam path from the entrance face, $\mu\text{m}$; $s_f$: focal position along the beam path, $\mu\text{m}$; $w(s)$: beam radius at $s$, $\mu\text{m}$;
- $\beta_2$: two-photon absorption coefficient `beta_2`, $\text{m/W}$;
- $\tau$: temporal full width at half maximum of the pulse `temporal_FWHM`, $\text{s}$;
- $dN/ds$: number of pairs generated per meter of beam path, $\text{m}^{-1}$ ($10^{-6}$ and $10^{-12}$ convert $\mu\text{m}$ and $\mu\text{m}^2$ to $\text{m}$ and $\text{m}^2$);
- $r$: distance from the optical axis, $\mu\text{m}$;
- $P(t)$: normalized temporal distribution at offset $t$ ($\text{s}$) from the pulse center, $\text{s}^{-1}$ (`gaussian_time_pulse(t, temporal_FWHM)`, which `timePulse` calls).

The second factor in Eq. (11) is the integral of the squared Gaussian temporal pulse distribution. Beam intensity along the path attenuates only according to $\alpha$. When $\alpha > 0$, SPA carrier groups are added according to Eq. (10); when `tech` is `"TPA"` and $\beta_2 > 0$, TPA carrier groups are additionally added according to Eq. (11); for a two-photon laser, $\alpha$ represents defect absorption of sub-bandgap photons (code comment). The generation time of each group is broadened around `central_time` with FWHM $\tau$ for SPA groups and $\tau/\sqrt{2}$ for TPA groups, because $P^2(t)$ is a Gaussian narrower by a factor of $\sqrt{2}$. This is implemented by `LaserInjection`. The absorption-coefficient table `Si.txt` is taken from Ref. [7].

Eq. (7a) differs from Eq. (3) of Ref. [16] by one factor: the original paper divides by $\hbar\omega$ outside the sum, which with the original parameters yields an absorption lower than Fig. 4 ($75\ \text{K}$) of that paper by $\hbar\omega \approx 3.3$; removing this divisor agrees with Fig. 4, and compared with the $300\ \text{K}$ measurements in Ref. [17], agrees within $10\%$ across $353$–$364\ \text{nm}$ ($225$ vs. $210\ \text{cm}^{-1}$ at $355\ \text{nm}$), is $21\%$ higher at $336\ \text{nm}$, and $26\%$ lower at $369\ \text{nm}$; at longer wavelengths, Ref. [17] stops at its measurement floor of about $13\ \text{cm}^{-1}$, whereas Ref. [16] measures down to $0.02\ \text{cm}^{-1}$. The original parameters are fitted only up to $\hbar\omega = 3.8\ \text{eV}$, so for wavelengths shorter than $326\ \text{nm}$, `absorption_coefficient` raises an error and requires `alpha` to be given in the laser file. At $300\ \text{K}$ and $375\ \text{nm}$, $\alpha = 9.05\ \text{cm}^{-1}$; the lowest threshold is $E_{GX} - \hbar\Omega_7 = 3.126\ \text{eV}$ (about $397\ \text{nm}$), beyond which there is no interband absorption and $\alpha = 0$, so defect absorption must be specified via `alpha` in the laser file.

Limitations: only the parameter set for $E \perp c$ is used, which applies to top or bottom incidence on $c$-plane wafers; for edge incidence, polarization may be parallel to the $c$-axis, and the parameter set in Ref. [16], Table II is not wired in. Doping effects on the band edge are neglected; Ref. [16] measured nominally undoped epitaxial layers.

### Radioactive Decay Sources

Each event selects a stationary nuclide from `nuclides` with equal probability. `activity` gives the activity of each nuclide in Bq. Without a collimator, Geant4 emits isotropically over $4\pi$ unless `par_cone` restricts direct products to a cone of the given half-angle. The built-in `Am241.json` retains its one-degree cone.

With `collimator`, nuclides are uniform on a disk of radius `par_radius` at the entrance $z=-L$. Zero radius gives an axial point source. The exit center is the local origin at `source.at`. Local $+z$ points downstream along the bore. Native Geant4 decay over $4\pi$ [5] preserves correlations without direction selection or rotation. Decays can produce one or more particles, including $\alpha$, $\gamma$ and $\beta^\pm$.

`DecayStackingAction` identifies decays by creator process subtype `RADIOACTIVE_DECAY = 210`. Direct products start at time zero. Ground-state recoils stop permanently. Excited daughters de-excite in place and their products retain the relative delays. Alpha particles continue in transport.

Collimated source runs use `CollimatorStackingAction` (subclassing `DecayStackingAction`), which keeps those rules and kills tracks on stacking with `fKill` when they cannot produce an exit record: first, neutrinos (PDG $\pm 12, \pm 14, \pm 16$) are killed in every world material; second, only when the world material is strictly `"G4_Galactic"` (`SourceWorld` has no magnetic field and no solid upstream of $z = -L$), non-generic-nucleus decay and de-excitation products born at $z \le -L$ with strictly backward direction ($d_z < 0$) are killed (tracks with $d_z = 0$, excited daughters, and backward tracks in non-vacuum worlds such as `"G4_AIR"` are kept). For nuclides that emit multiple transported products per decay (such as `Am-241`), killing a backward track avoids its initial vacuum step's CLHEP random draws and shifts the remaining tracks' draws within that event; the exit distribution remains unbiased, though per-event outcomes are not required to be bit-identical, whereas single-transported-product decays (such as the main `Sr-90`/`Y-90` branches) stay bit-identical.

For a point source on the axis ($R = 0$) with bore radius $r$ and length $L$, the fraction whose straight line stays entirely inside the bore is:

$$f_{\text{hole}} = \frac{1 - \cos\theta_c}{2}, \qquad \theta_c = \arctan\frac{r}{L} \tag{22}$$

The built-in `decay/Sr90` uses an axial point source at the entrance to a copper collimator of bore radius $r=500$ µm, length $L=3000$ µm and square width $W=8000$ µm. Eq. (22) gives a half-angle of $9.46^\circ$ and a direct geometric acceptance of about $0.68\%$. Electrons backscattered from the bore wall and bremsstrahlung photons can also emerge.

Only for electrons (`pdg == 11`) inside the collimator material, at the end of a non-boundary step, the minimum distance $d_{\min}(\mathbf{r})$ to the bore wall, exit or four outer sides is evaluated first by Eq. (23); only when $d_{\min}(\mathbf{r}) > 0$ does `G4EmCalculator.GetCSDARange` query the mean CSDA range in µm at the current kinetic energy $E$ in MeV, skipping the range lookup and continuing transport when $d_{\min} = 0$. If the range is strictly shorter than $d_{\min}(\mathbf{r})$, `AddTotalEnergyDeposit` deposits the remaining kinetic energy locally and `fStopAndKill` ends the track. Equality continues transport.

$$R_{\text{CSDA}}(E) < d_{\min}(\mathbf{r}) = \min(\rho-r,-z,W/2-|x|,W/2-|y|) \tag{23}$$

$(x,y,z)$ is the local position in µm and $\rho=\sqrt{x^2+y^2}$. To accommodate Geant4 boundary tolerance `kCarTolerance` and roundoff, points outside the analytic boundary by at most `GEOMETRY_TOLERANCE_UM = 1e-5` µm give $d_{\min}=0$. Larger excursions raise `ValueError`. Eq. (23) uses a mean range and neglects straggling, so some electrons can stop early. Bremsstrahlung photons and all other particles are unaffected by this cut.

Each block simulates `EMISSION_BLOCK_DECAYS` decays, default `200_000`. `emission.h5` stores `generated_fraction = 1.0` and `decays = float(EMISSION_BLOCK_DECAYS)`. `emitted` counts decays with at least one non-neutrino particle crossing the exit plane $z=0$ downstream. Summing over whole blocks used by the job gives the emission probability `emission_probability` and the exit rate per second, with $n_{\text{nuclides}}$ nuclides.

$$\varepsilon = \frac{\sum_b \texttt{emitted}_b}{\sum_b \texttt{decays}_b}, \qquad \dot{N}_{\text{emit}} = n_{\text{nuclides}} \cdot \texttt{activity} \cdot \varepsilon \tag{24}$$

### Line Along the Beam

The `along_beam` column starts at the world origin with a zero-thickness `"source"` marker and extends along +z. Subsequent items in the line are gaps `{"gap": d}` ($d \ge 0$, $\mu\text{m}$), objects from `objects` (`"<object name>"` or `{"object": "<object name>", "offset": [o_x, o_y]}`, occupying the object's thickness along $z$: `size[2]` for `"box"`, `length` for `"tube"`), device slots `{"slot": "<slot name>", ...}` (occupying along $z$ the length $h$ of the box $l_x \times l_y \times (l_z + t)$ of all layers of the device geometry after it is turned, $h = l_z + t$ when it is not tilted; see [Detector Components](../components/device.md), with $t = 0$ when there are no layers outside the active layer), or a side-by-side list `[item, item, ...]` whose starting world $z$ positions (the object front face or the minimum world $z$ of the turned slot bounding box) align at the same $z$ and whose items are staggered laterally by their `offset` (occupying the thickness of the thickest item along $z$). Adjacent items with no `gap` between them abut along their $z$ bounding boxes (flush surface-to-surface when untilted); the source has thickness $0$, the starting world $z$ position $z_i$ of item $i$ (the front face for an object, or the minimum world $z$ of the turned slot bounding box) equals the sum of thicknesses and gaps of all preceding items, and the transformation from device coordinates $(x, y, z)$ (origin at a corner of the device front surface, with the active layer spanning $[0, l_x] \times [0, l_y] \times [0, l_z]$) to Geant4 world coordinates $\mathbf{r}_{\text{G4}}$ are:

$$z_i = \sum_{j < i} d_j, \qquad \mathbf{C} = \bigl(o_x,\ o_y,\ z_i + h/2\bigr), \qquad h = \sum_{k} |M_{zk}|\, a_k, \qquad (a_x, a_y, a_z) = (l_x,\ l_y,\ l_z + t) \tag{17}$$

$$\mathbf{r}_{\text{G4}} = \mathbf{C} + M \begin{pmatrix} x - l_x/2 \\ y - l_y/2 \\ z - (l_z + t_b - t_f)/2 \end{pmatrix}, \qquad M = R_z(\phi)\, R_y(\beta)\, R_x(\alpha)\, F, \qquad F = \begin{cases} \mathrm{diag}(1, 1, 1), & \texttt{facing} = \texttt{"upstream"} \\ \mathrm{diag}(-1, 1, -1), & \texttt{facing} = \texttt{"downstream"} \end{cases} \tag{18}$$

where:

- $d_j$: thickness or gap occupied by item $j$ along the $z$ axis ($0$ for `"source"`, $d$ for `{"gap": d}`, object thickness—`size[2]` for `"box"` or `length` for `"tube"`—for an object, $h$ for a slot, and the maximum thickness among items in a side-by-side list), $\mu\text{m}$; $z_i$: starting world $z$ coordinate of item $i$ (the front face for an object, or the minimum world $z$ of the turned slot bounding box), $\mu\text{m}$;
- $o_x, o_y$: the slot's `offset` (default `[0, 0]`), $\mu\text{m}$;
- $l_z$: active-layer thickness of the device in that slot, $\mu\text{m}$; $t$: total thickness of layers outside the active layer, $\mu\text{m}$ ($t = 0$ when there are no such layers);
- $\mathbf{C}$: world coordinates of the centre of the box of the slot, $\mu\text{m}$; $\mathbf{P} = (P_x, P_y, P_z)$: world coordinates of the center of the device front surface (the $z = 0$ plane in device coordinates), the value of Eq. (18) at $(l_x/2,\ l_y/2,\ 0)$, $\mu\text{m}$;
- $M$: the rotation of the device, $M_{zk}$ the elements of its third row; $R_x$, $R_y$, $R_z$: right-handed rotations about the world $x$, $y$, $z$ axes; $h$: the length of the turned box along $z$, $\mu\text{m}$;
- $\alpha$, $\beta$: the slot's `rotation_x`, `rotation_y`, degrees, below `90` in magnitude, default `0`; $\phi$: the slot's `rotation_z`, degrees, restricted to `0`, `90`, `180`, `270`; $l_x, l_y$: transverse dimensions of the device in that slot, $\mu\text{m}$.

Let $t_f$ and $t_b$ be the total thicknesses of all layers on the front and back of the active volume, respectively, with $t=t_f+t_b$. The full slot box spans $[-t_f,l_z+t_b]$ in local $z$. Apply Eq. (18) to $(l_x/2,l_y/2,0)$ to find the active front-face center $\mathbf{P}$. The active volume and the surrounding layers share this transform. Each layer volume name must be distinct from the world and other placed volume names.

For a device with [`cross_section`](../components/device.md#cross-section-of-a-strip-device), the front layers extend from local $z=0$ to $-t_f$, where $t_f$ is their total thickness. Each layer is a box `<slot>:<layer>` over $l_x \times l_y$. A patterned layer holds `<slot>:<layer>.row` in its middle, divided along $x$ by a `G4PVReplica` into cells `.cell` of width $p_x$, one for each of the `x_ele_num` strips of a row. Each `.strip` spans $l_y$ along $y$. A strip that crosses the pitch boundary occupies two boxes, `.strip` and `.strip1`. The rest of the cell contains the layer's fill material. The materials are `SiO2` → `G4_SILICON_DIOXIDE`, `air` → `G4_AIR`, `Al` → `G4_Al`.

At zero tilt, the `"upstream"` active layer spans $[z_i+t_f,z_i+t_f+l_z]$ and its front is at $z_i+t_f$. The `"downstream"` active layer spans $[z_i+t_b,z_i+t_b+l_z]$ and its front is at $z_i+t_b+l_z$. With tilt, the next item starts after the turned slot bounding box at $z_i+h$. `PlacedSlot.front` always denotes the active face center at local $z=0$.

### Recording Conditions for Multiple Devices

`deposit` filters solely on information from deposition itself (total deposited energy in each slot's active layer and earliest deposition time), without using any downstream information; which devices' waveforms must cross threshold simultaneously and how triggering is defined are decided by the `trigger` stage using its own settings, which `deposit` neither reads nor references. The same batch of deposited events can therefore be evaluated under different trigger conditions to compare how triggering affects distributions.

`deposit` retains the three filters that depend only on deposition itself, all defined on this page:

- **Energy window**: a slot $s$ is "hit" in an event when the total deposited energy in its active layer is finite, satisfies $E_s > 0$ and falls within its energy window $[E_{s,\min},\ E_{s,\max}]$ (`None` disables checking on that side), with hit time $t_s$ taken as the global time of the earliest deposit step in that slot's active layer, Eq. (19).
- **Slot logical expression `require`**: operands are slot names, operators are `AND`, `OR`, and parentheses, with `AND` binding tighter than `OR`; `"any"` is shorthand for the `OR` of all slots, and `"all"` is shorthand for the `AND` of all slots. An error is raised if the expression contains a name that is not a slot name or leaves any slot unused.
- **Timing window `coincidence_window_ns`** (denoted $W$): an event is recorded only if there exists some time $t_0$ such that `require` evaluates to true when counting only slots whose hit times fall within $[t_0,\ t_0 + W]$, Eq. (20); when `None`, no timing cut is applied and $h_s(t_0) = h_s$ directly.

$$h_s = \mathbb{I}\bigl(E_s > 0,\ E_{s,\min} \le E_s \le E_{s,\max}\bigr), \qquad t_s = \min_{k \in \mathcal{K}_s} t_{s,k} \tag{19}$$

$$h_s(t_0) = h_s \cdot \mathbb{I}\bigl(t_0 \le t_s \le t_0 + W\bigr), \qquad \exists\, t_0 \in \mathbb{R}:\ \mathcal{F}\bigl(\{h_s(t_0)\}_{s \in \mathcal{S}}\bigr) = \texttt{true} \tag{20}$$

where:

- $s \in \mathcal{S}$: slot name, where $\mathcal{S}$ is the set of all slots in the setup;
- $\mathcal{K}_s$: set of deposit steps in the active layer of slot $s$, with total deposited energy $E_s = \sum_{k \in \mathcal{K}_s} E_{s,k}$, $\text{MeV}$;
- $E_{s,\min}, E_{s,\max}$: lower and upper bounds of slot $s$'s energy window, $\text{MeV}$ (unprovided bounds are not checked);
- $h_s \in \{0, 1\}$: hit flag of slot $s$ without the timing window;
- $t_{s,k}$: global time of the $k$-th deposit step in slot $s$, $\text{s}$; $t_s$: global time of the earliest deposit step in slot $s$, $\text{s}$;
- $W$: timing window `coincidence_window_ns`, input in $\text{ns}$ (converted to $W \times 10^{-9}\ \text{s}$ when compared against $t_s$; when `None`, no timing cut is applied and $h_s(t_0) = h_s$ directly);
- $t_0$: left endpoint of the timing window, $\text{s}$;
- $h_s(t_0) \in \{0, 1\}$: hit flag of slot $s$ within the timing window $[t_0,\ t_0 + W]$;
- $\mathcal{F}$: Boolean function parsed from `require`.

For a single slot, the condition reduces to total deposited energy in the device $> 0$ and within its energy window. A recorded event keeps the deposit steps of all slots. The examples all use `require = "any"` and `coincidence_window_ns = null`, dropping only events with no deposition in any slot's active layer; in the default `timeres` setup (Sr-90 source, DUT `HPK-Si-PiN`), downstream drift, readout, and reconstruction take about `0.2 s` per recorded event, and in roughly three-quarters of events with deposition in the DUT the reference device has no deposition, so when saving downstream computation is needed `require` can be set to `"ref AND dut"` to keep those events out of downstream stages, though they cannot be used to compare other trigger conditions.

## Algorithm

### Built-in Constants

| Constant | Value | Unit | Location and Meaning | Key in File |
| --- | --- | --- | --- | --- |
| `PAIR_ENERGY_EV` | Si `3.6`, SiC `7.83`, Diamond `13.1` | $\text{eV}$ | `ionization.py`, $\varepsilon$ in Eq. (1) | none |
| `FANO_FACTOR` | Si `0.115`, SiC `0.128`, Diamond `0.382` | dimensionless | `ionization.py`, $F$ in Eq. (2) | none (the switch `deposit.fano` is a stage setting) |
| `PAIRS_PER_UM` | Si `80.0`, SiC `55.0` | $\mu\text{m}^{-1}$ | `mip_track.py`, $n_{\text{MIP}}$ in Eq. (4) | none |
| `LANDAU_WIDTH_MEV_PER_UM` | Si `1.78e-5`, SiC `2.46e-5` | $\text{MeV}/\mu\text{m}$ | `mip_track.py`, $w$ in Eq. (5) | none |
| `EMISSION_BLOCK_DECAYS` | `200_000` | decays | Full-space Geant4 decays per block | none |
| `DEVICE_ALONE` | see "Setup" below | — | `simulate_deposits.py`, setup used when none is given | replaced as a whole by `deposit.g4setup` |
| `WORLD_HALF_SIDE` | `25000` | $\mu\text{m}$ | `simulate_deposits.py`, default half-side length of the world cube | `world_half_size_um` under `gdml_import` |
| `BACKGROUND_RGB` | `(1, 1, 1)` | none | `vis_focus.py`, white background of the off-screen view | none |
| `VIEWPOINT_THETA_PHI` | `(70, 25)` | degree | `vis_focus.py`, viewing angle of the off-screen view | none |
| `LINE_SEGMENTS_PER_CIRCLE` | `36` | segments | `vis_focus.py`, facets of a circle in the off-screen view | none |
| `TARGET_FILL` | `0.68` | none | `vis_focus.py`, radius of the apparatus sphere as a part of the visible scene sphere | none |
| `MIN_ZOOM`, `MAX_ZOOM` | `1`, `20000` | none | `vis_focus.py`, bounds of the zoom | none |
| `OBJECT_COLOUR` | `(0.15, 0.45, 0.75)` | none | `geant4/detector_construction.py`, default colour of an `objects` entry without one | none |
| Physics list | `FTFP_BERT` + `G4StepLimiterPhysics` | — | `geant4/interaction.py` | none |
| Radioactive decay time threshold | `1.0e60` | years | `geant4/interaction.py` | none |
| Random engine | `CLHEP::RanecuEngine`, seeded by the `deposit` stage's seed (derived from the job's seed) | — | `geant4/interaction.py` | none |
| Device density | Diamond `3.52`, SiC `3.211` (Si:C atomic ratio `50:50`) | $\text{g/cm}^3$ | `geant4/detector_construction.py` | none |
| `RADIOACTIVE_DECAY` | `210` | — | `geant4/nuclide_source.py`, process subtype for radioactive decay | none |
| $h$, $c$ | `6.62607015e-34`, `2.99792458e8` | $\text{J}\cdot\text{s}$, $\text{m/s}$ | `laser.py`, Eq. (8), the CODATA 2018 values of `core/model/constants.py` | none |
| 4H-SiC absorption model parameters | see variable definitions of Eqs. (7a) and (7b) | — | `laser.py`, Ref. [16], Table I and Eq. (5) | none |
| Number of rings, number of sectors | `4`, `8` | count | `laser.py`, division of the laser cross section | none |
| Beam-path sampling density | `50` points per finest scale | — | `laser.py`, see "Laser Carrier Groups" | none |

### Branches of `simulate_deposits`

`simulate_deposits(devices, source, g4setup, events, g4_seed, windows, require, coincidence_window_ns, fano=True, generated=None, *, generated_limit, picture=None, drawn=0, observers=None, start_event=0, event_seed=None, replay=None)` executes in the following order. `generated_limit` has no default and must be given explicitly (Python raises `TypeError` when it is missing). `devices` is an ordered dictionary mapping slot names to devices; `windows` maps each slot name to `(lower, upper)` ($\text{MeV}$, with `None` disabling checking on that side); `require` is the slot logical expression string; `coincidence_window_ns` is the timing window ($\text{ns}$, `None` for no timing cut); `observers` is an entry point for experiment scripts (see "Interface → Entry Points for Experiment Scripts"). `source` is the source component named by the setup's `source` block, together with the overriding keys (read and merged by the stage). When no setup is provided, `DEVICE_ALONE` is used; it supplies geometry only, equivalent to `"along_beam": ["source", {"gap": 17000}, {"slot": "Device"}]`, and the source is then the `source` argument as passed; a setup with only one device names its slot `"Device"` and passes `{"Device": my_d}`. The slot names in the setup and in the `devices` argument must match one-to-one, and any extra or missing slot raises `ValueError` (`the g4setup places <setup slots>, the devices are <given slots>`); the order of slots in the output follows the `devices` argument.

1. **Check source kind**: If `source["kind"]` is not one of `"toy_mip"`, `"beam"`, or `"decay_source"`, raise `ValueError` (`no simulation of deposits for a source of kind ...`, whose `known` list names these three kinds).
2. **Check event counts and recording conditions**:
   - `asked(events, generated, generated_limit)` requires that exactly one of `events` (number of events to record) and `generated` (number of events to generate) be given, raising `ValueError` otherwise; if the given number or `generated_limit` is less than `1`, raise `ValueError` (`the <name> asked for are <number>: at least 1`).
   - Validate the recording-condition parameters, raising `ValueError` on any invalid setting: slot names in `windows` do not match `devices` (`the energy windows are for <windows slots>, the devices are <given slots>`); a slot's lower bound exceeds its upper bound (`slot '<slot>' has edep_min (<lo> MeV) > edep_max (<hi> MeV)`); `require` has a syntax error, names an operand that is not a slot name, or leaves a slot unused (`invalid require expression '<require>'`, `require '<require>' names unknown slot '<operand>'`, or `require '<require>' does not use the slot '<slot>'`); `coincidence_window_ns` is not `None` and not greater than `0` (`coincidence_window_ns must be positive, got <value> ns`).
3. **Toy MIP branch** (`kind == "toy_mip"`): Read `g4setup["maxstep"]` (or `DEVICE_ALONE["maxstep"] = 2` when `g4setup` is `None`) and call `mip_deposits(devices, source, g4setup, ..., seed=slice_seed, start_event=start_event, event_seed=event_seed)`; see the next section. Here `slice_seed` is `g4_seed` when positive (at most `2**63 - 1`), or `current_seed()` when `g4_seed == 0` and no single-event `event_seed` is given; each event `number` (starting from `start_event`) uses `ev_seed = event_seed` (for single-event replay, requiring `generated=1` and `events=None`) or `event_seed(slice_seed, number)` and draws from an independent 64-bit generator seeded with `subprocess_seed(ev_seed, "toy_mip")`, falling back to `stream("toy_mip")` only when unseeded.
4. **Geant4 branch** (`kind` is `"beam"` or `"decay_source"`):
   1. Import `geant4.interaction`. If `g4ppyy` is missing, raise `MissingDependency` (`Geant4's Python bindings, g4ppyy, are not installed in this Python`).
   2. `g4_configuration` combines particle settings with source placement. `name` selects the component. Give `at` and `towards` together as distinct finite 3D world points in µm. Omit both to launch from the origin along the +z axis of `along_beam`. GDML requires both points. Remove legacy `source.angle` for zero tilt or give the two points for oblique incidence. The remaining keys override the component.
   3. Local +z points from `at` to `towards`. Local +x is world +x projected onto the transverse plane, or world +y when nearly parallel. The right-hand rule gives local +y. Particle offsets, beam spread, the nuclide disk and the collimation cone use this frame. For exit plane coordinates, `at` is the center of the exit. A single `toy_mip` slot uses its device-local track when both points are omitted. Explicit placement uses a world ray and excludes `start`, `end` and `position_range_um`.
   4. Claim the one Geant4 run of this process (`claim_run()`): Geant4 cannot bring its kernel back to the state before a run, so a process runs Geant4 once; `simulate_deposits`, `view_geometry` and `cflm` share that one run, and a run that fails has used it as well. When it is already claimed, raise `RuntimeError` (`Geant4 has already run in this process and cannot run again; give every Geant4 run a process of its own`); nothing has been built then. Then build the geometry (`GeneralDetectorConstruction`; or `GDMLDetectorConstruction` when `geant4_model == "gdml_import"`, where the geometry is given by GDML rather than `along_beam`). First validate `along_beam`, `materials`, and `objects` (raising `ValueError` on any error): the first item is not `"source"` (`the first item of along_beam must be 'source'`); a `gap` is negative (`gap must be non-negative`); an object name is not in `objects` (`object '<object>' is not in objects`); the same object or slot appears twice (`duplicate '<name>' in along_beam`); `facing` is neither `"upstream"` nor `"downstream"` (`slot '<slot>' has facing <value>: expected 'upstream' or 'downstream'`); `rotation_z` is not `0`, `90`, `180`, or `270`; `rotation_x` or `rotation_y` is not a number below `90` in magnitude (`slot '<slot>' has rotation_x <value>: expected degrees below 90 in magnitude`); an entry of the `slots` override block is not an object or holds `slot`, or its name is not in `along_beam` (`slots [<names>] of the g4setup are not in along_beam`); side-by-side items overlap transversely (`side-by-side items overlap`); the slot names do not match `devices` (`the g4setup places <setup slots>, the devices are <given slots>`); a `materials` entry conflicts with a NIST material name, names an element unrecognized by Geant4, or has non-positive density or share; or an `objects` entry has `shape` other than `"box"` or `"tube"`, misses a required dimension key, has a non-positive dimension, has `hole` not less than the box transverse half-sizes, has `inner_radius` not less than `outer_radius`, or names a `material` that is neither in `materials` nor a NIST material. The world is a cube of material `world` centered at the midpoint $(0, 0, L_{\text{col}}/2)$ of the `along_beam` line, with half-side length given by `world_half_side`: let $\rho = \max\bigl(L_{\text{col}}/2,\ \max_{\text{item}}(|o_x| + w_x/2,\ |o_y| + w_y/2),\ R\bigr)$, where $L_{\text{col}} = \sum_j d_j$ is the total length of the line, $w_x, w_y$ are the full transverse dimensions of each item (of an object, or of the turned box of a slot; `size[0]`, `size[1]` for `"box"`, $2 \cdot \texttt{outer\_radius}$ for `"tube"`), $o_x, o_y$ are its `offset`, and $R$ is `par_radius`; take `25000` when $\rho \le 25000\ \mu\text{m}$, and $2\rho$ otherwise. Starting from `"source"` ($z = 0$; at the exit plane center when the source carries a `collimator`, without placing the collimator as an object in `along_beam` and measuring all `gap`s from the exit plane), compute the starting world $z$ coordinate $z_i$ of each item via Eq. (17): for each slot, build an active-layer box logical volume ($l_x \times l_y \times l_z$) named after the slot with material taken from that slot device's `material` (only `"Si"`, `"SiC"`, or `"Diamond"`, or a Geant4 NIST material name `"G4_..."` for a `direct_edep: true` device), and place it according to Eqs. (17)–(18). The thicknesses and materials of a device's layers are intrinsic properties written in the device file, and Geant4 uses that same geometry (see [Architecture Overview](../architecture.md#components)); the reference device's substrate lies in the beam path, and multiple scattering in it determines how many particles reach downstream devices. The device geometry is layered along depth, with layers outside the active layer (substrate, etc.) described in [Detector Components](../components/device.md); Geant4 builds all layers according to the device geometry, creating a separate logical volume for each layer outside the active layer whose energy deposition is not recorded, recording deposition only in the active layer. Each custom material in `materials` is built as a `G4Material` by converting atomic-count shares to mass fractions via Eq. (25); surrounding objects referenced in `along_beam` are then placed (laterally centered at `offset`, centered in $z$ at $z_i + d_i/2$, where $d_i$ is `size[2]` for `"box"` or `length` for `"tube"`).
   5. Configure the random engine (`CLHEP::MixMaxRng`), physics list, and user actions. When `observers` is provided, verify that every name in `watched` on observers with a `step` method belongs to an object or slot in the setup (raising `ValueError` otherwise). Emission follows the source kind: nuclide source configuration does not insert a default `par_num` and rejects one explicitly provided; collimated sources use `ReplayPrimary` and other nuclide sources use `NuclideGeneratorAction` with `DecayStackingAction`. otherwise (`beam` or `decay_source` without `nuclides`) use `GeneralPrimaryGeneratorAction`. When a nonzero `start_event` is given, the primary generator shifts `eventID` to `eventID + start_event`. Whenever an event seed `ev_seed` is active (an explicit single-event `event_seed`, or the 63-bit `event_seed(slice_seed, eventID)` derived from `slice_seed` and the shifted `eventID`): primary generation resets `CLHEP::MixMaxRng` with `subprocess_seed(ev_seed, "geant4_primary")` and clears the `CLHEP::RandGauss` cache (covering nuclide GPS selection and disk sampling); `GeneralPrimaryGeneratorAction` also builds an independent 64-bit generator seeded with `subprocess_seed(ev_seed, "source")` (falling back to `stream("source")` when unseeded), launching `par_num` primary particles sequentially when `particles` is omitted (`par_num` defaults to `1`, must be a positive integer, and raises `ValueError` if combined with `particles` or `nuclides`), and for each particle draws $\delta_x \sim U(-\texttt{par\_randx}, \texttt{par\_randx})$ and $\delta_y \sim U(-\texttt{par\_randy}, \texttt{par\_randy})$ and emits from $\mathbf{r}_{\text{in}}$ with beam spread applied in the source's local transverse plane as $\mathbf{d} = \mathbf{r}_{\text{out}} - \mathbf{r}_{\text{in}} + \delta_x \hat{\mathbf{e}}_1 + \delta_y \hat{\mathbf{e}}_2$ (reducing to $(\delta_x, \delta_y, 0)$ along the default $+z$ axis), drawing an index with equal probability when `par_type` is a list (raising `ValueError` if `par_type` and `par_energy` lists differ in length); before transport, `BeginOfEventAction` resets `CLHEP::MixMaxRng` with `subprocess_seed(ev_seed, "geant4_transport")`, clears the `CLHEP::RandGauss` cache, and gives `DecayStackingAction` an independent 64-bit generator seeded with `subprocess_seed(ev_seed, "decay_cone")` (falling back to `stream("source")` when unseeded). Before launching primary particles into Geant4 transport, observers implementing `primary(event, particles)` are called sequentially in the order of `observers`, each receiving the particle list left by the previous one (only dropping is allowed, with no additions or modifications, otherwise raising `ValueError`), and the total number of particles dropped across all observers is accumulated into `dropped_primaries`; after all `primary` calls have finished, each observer implementing `launched(event, particles)` is called once with the particles actually sent to Geant4. During transport, every step whose pre-step point lies in a Geant4 volume that belongs to an object or slot listed in an observer's `watched` attribute (by the same volume list `geant4_volumes` that builds the geometry, see "Plots") triggers `step(event, volume, e, x, y, z, t)` with the original name of that object or slot. For beams the program checks the lengths of `par_type` and `par_energy` for each shot before Geant4 calls `Build`. A mismatch raises `ValueError` so both previews and regular jobs can release the objects they created.
   6. Execute `/run/initialize`; if `picture` is given and `drawn > 0`, enable off-screen visualization (see "Plots"); run `BeamOn(total_events)`.
   7. Event recording: at the end of an event, compute total deposited energy $E_s$ in the active layer for each slot $s$ according to Eq. (19): if $E_s$ is finite, $E_s > 0$ and `windows[s]` is satisfied (unprovided bounds are not checked), mark the slot as hit ($h_s = 1$) and take the global time of the earliest deposit step in that slot as $t_s$; otherwise mark it as not hit ($h_s = 0$). When no timing window is set (`coincidence_window_ns` is `None`), evaluate `require` directly on $\{h_s\}$; otherwise, try each hit slot's $t_s$ as the left endpoint $t_0$ in turn, count slots whose hit time falls within $[t_0, t_0 + W]$ as hit per Eq. (20), and evaluate `require` to check whether the recording condition holds for some $t_0$. Any observer implementing `event(event, energies, first_times)` is then called; if any returns `False`, the event is vetoed (not recorded; `vetoed_events` is incremented when the event satisfies the recording condition). A recorded event keeps the deposit steps of all slots. When running by recorded count, call `AbortRun` once the recorded count reaches `recorded_events`, and set `generated_events` to the total number of completed generated events. When running by generated count, `generated_events = total_events`.
   8. `deposits()`: if running by recorded count and fewer than `recorded_events` events were recorded, raise `RuntimeError` (`... events asked for were recorded when the limit of ... generated events was reached ...`). Otherwise convert step positions from Geant4 world coordinates to the device coordinates of their respective devices via the inverse of Eq. (18) for each slot; call `deposits_of_steps(<slot name>, ...)` for each device to drop steps with $E_k \le 0$, concatenate the deposit steps across devices in the order of `devices` for each event, and drop events with no remaining steps. Event IDs are Geant4's `eventID`.
   9. Whether the run ended normally, raised an error, or failed midway through steps 4 to 6 (`KeyboardInterrupt` included), call `close()` at the end, which gives the objects this run built to Geant4 with `hand_to_geant4`: the geometry (the volumes in the detector construction and its attributes; not the parser of a GDML file, which nothing in Geant4 deletes and which stays Python's); the physics list; every user action and its attributes; the action initialization; the random engine. Python no longer deletes what it gave: the run manager deletes what it was given at process exit, and the rest stays until the process ends (CLHEP only borrows the pointer to the random engine). An object of them that Python still owns would be deleted once by Python and once by the run manager, a segmentation fault at process exit. When the constructor of the detector itself raises, the physical volumes, logical volumes and solids it had built are given to Geant4 on the spot: Geant4 has each in its stores from the moment it is built, and a placed volume refers to its mother; the detector was never given to Geant4, and Python deletes it. The run manager and the visualization manager are released by `process.close()`: the `raser` command calls it when it ends, and a script that calls `simulate_deposits` or `view_geometry` directly calls `process.close()` at its end.
5. **Write generated fraction and observer bookkeeping**: write `generated_fraction` (`1.0` for beams, toy MIPs, and lasers; $(1 - \cos(\texttt{par\_cone})) / 2$ for nuclide sources with `par_cone`), `dropped_primaries`, and `vetoed_events` to `Deposits` (the latter two are `0` without observers). Replay writes only `emission_probability`.
6. **Ionization**: Call `ionized_pairs(event, material, fano, seed=event.event_seed)` for each event. `material` accepts one material name, `None`, or a mapping from slot names to material names or `None`. `simulate_deposits` passes the device material for ordinary slots and `None` for slots with `direct_edep: true`. Material names must be in `PAIR_ENERGY_EV` and, when `fano=True`, in `FANO_FACTOR`. Otherwise the function raises `ValueError`. Steps mapped to `None` keep their energy (MeV), get `pairs = 0.0`, and skip Fano sampling. If every step maps to `None`, the function returns a list of zeros immediately. Inserting direct-deposit steps preserves the order and values of the draws for ordinary steps.

   When the job is seeded (`slice_seed` is not `None`), `Deposits.seed = slice_seed` and each recorded event's 63-bit positive integer `event.event_seed = event_seed(slice_seed, event.event)` are recorded; `ionized_pairs` transparently derives `subprocess_seed(event_seed, "ionization")` via `numpy.random.SeedSequence` to build an independent 64-bit `numpy.random.Generator` (when `seed` is omitted, it derives from `current_seed()` with the same rule, falling back to `stream(f"ionization/{event.event}")` when unseeded; when `fano=False`, no generator is touched). Because Geant4 primary generation (including nuclide GPS), transport (`CLHEP::MixMaxRng`), decay-cone sampling, toy MIP, and Fano ionization are all seeded independently from each event's `event_seed`, an event's full deposition does not depend on other events or recording filters: callers can either skip the first $k$ events with `start_event=k, generated=1` under the job seed, or replay bit-for-bit without calling `seed_generators` by passing the plain `event_seed` from `deposit.h5` to `simulate_deposits(..., g4_seed=0, events=None, generated=1, generated_limit=1, start_event=k, event_seed=ev_seed)` or `ionized_pairs(event, material, fano=True, seed=ev_seed)`.

`write_simulated_deposits` takes the same parameters as `simulate_deposits` (`devices`, `source`, `g4setup`, `events`, `g4_seed`, `windows`, `require`, `coincidence_window_ns`, `generated_limit`, `observers`, `start_event`, `event_seed`, `replay`, etc.), calls `simulate_deposits`, writes the file via `write_deposits`, and returns the number of recorded events.

In GDML import mode, the device logical volume `"Device"` is built according to `material` for `"Si"` (`G4_Si`) and `"SiC"` (equal atomic fractions of Si and C, $3.211\ \text{g/cm}^3$).

### Generation of Emission Distributions

Nuclide decay sources carrying `collimator` generate and cache emission distribution assets block by block; sources without `collimator` and `beam` sources do not generate emission distributions:

1. Each block lives under the emission cache root at `<source>/emission/<node_id>/` (defaulting to `./<source>/emission/<node_id>/` in the calling folder; see [Energy Deposition Stage](../stages/deposit.md) for configuring the cache root). The source world is centered at the origin with half-side $\max(25000,2L,W,2R)$ µm for disk radius $R$. It uses the same world material as downstream. Each block runs one source process. Downstream transport runs separately.
2. Build the square collimator with a cylindrical bore at $-L\le z\le 0$. Stationary nuclides on the entrance disk undergo native $4\pi$ decay; `CollimatorStackingAction` kills neutrinos on stacking and, in `"G4_Galactic"` vacuum, kills non-generic-nucleus decay products born at $z \le -L$ with $d_z < 0$.
3. **Range rejection and exit-plane scoring**: electrons inside the collimator material satisfying Eq. (23) are immediately terminated and deposit their energy locally, while produced bremsstrahlung photons are unaffected and transported normally. Every non-neutrino particle crossing the exit plane $z = 0$ (spanning the entire world) has its species (PDG code), $(x, y)$, $(dx, dy, dz)$, kinetic energy `ekin`, and global time `t` recorded and is then terminated.
4. The master seed and job index determine the seed of block zero. Under the same emission cache root, source, world material, version and block size, experiments with the same master seed and job index share blocks and have correlated fluctuations. Different job indices generate independent block sequences.

### Launching from Emission Distributions

The downstream `deposit` stage reads each `emission.h5` in sequence. A direct call to `simulate_deposits` for a source with `collimator` requires `replay=Replay(load)`. The callback `load(b)` returns the node ID and the `EmissionBlock` for block `b`. All other sources require `None` or an omitted argument.

1. **Decay-by-decay replay**: each entry in `emission.h5` is one decay that crossed the exit plane; each Geant4 event in the downstream run corresponds to one such decay and launches all `count` recorded particles simultaneously from $(x, y, 0)$ along $(dx, dy, dz)$ with kinetic energy `ekin` and start time `t`; once a block is exhausted, the next block (`block = 0, 1, ...`) is used. Transform positions and directions using the setup’s source frame, translating only positions. Reject starts outside the world. Locate `start_event` by cumulative block emission counts and number events continuously across blocks. `event_seed` replays a single event.
2. **Normalization**. `generated_events` counts replayed decays. Eq. (24) sums whole blocks consumed by the job, including empty blocks and a last block used for only one row. Unused prefetched blocks are excluded. For jobs with replay counts $N_i$ and exit probabilities $p_i$, the equivalent full-space exposure is $\sum_i N_i/p_i$ decays and the combined factor is $\sum_i N_i/\sum_i(N_i/p_i)$.
3. `Replay.rows` raises `RuntimeError` after `MAX_CONSECUTIVE_EMPTY_BLOCKS = 80` consecutive empty blocks, including when locating `start_event`. Each nonempty block resets the count.
4. **Sources without collimators and beam sources**: radioactive sources without `collimator` and `beam` sources do not produce emission distributions; every event emits directly, and current `deposit.h5` writes `generated_fraction = 1.0` for beams, toy MIPs, and uncollimated sources (or $(1 - \cos(\texttt{par\_cone})) / 2$ for nuclide sources with `par_cone`).

### Slicing Energy-Loss Tracks into Deposition Steps

**Geant4**: Step length is determined by Geant4, capped at `maxstep` inside the device (Eq. (3)). For every step whose pre-step logical volume is named after a slot (`"Device"` for a single device) and whose deposited energy is not exactly $0$, `GeneralSteppingAction` calls `RecordDevice` (a step of exactly zero makes no pairs and was left out of the written deposits anyway, so it is no longer recorded; a NaN is still recorded and refused with its event when written; the observers' `step` still receives every step): it records separately by logical volume name, accumulates $E_{\text{tot}}$, and records the step midpoint $\frac{1}{2}(\mathbf{r}^{\text{pre}} + \mathbf{r}^{\text{post}}) \times 1000$ (converting Geant4's $\text{mm}$ to $\mu\text{m}$), the pre-step point $\mathbf{r}^{\text{pre}} \times 1000$ (written as `x_start`, etc.), the deposited energy ($\text{MeV}$), the global time of the pre-step point ($\text{s}$), and the step's track identifiers (`track_id`, `parent_id`, and particle PDG encoding `pdg`).

**toy MIP** (`mip_deposits`):

1. Raise `ValueError` if the source contains keys outside `_SOURCE_KEYS` (`name`, `kind`, `description`, `start`, `end`, `position_range_um`, `direction_sigma_mrad`, `packets`, `landau_sampling`), if `landau_sampling` is missing, if `packets` is not a positive integer (a `bool`, `None`, a string, a decimal, or an integer less than `1`), or if the material is not in `PAIRS_PER_UM`. A single slot without explicit source `at`/`towards` and with nonzero `rotation_x` or `rotation_y` also raises `ValueError`. Use Geant4 for a tilted single slot, give explicit `at` and `towards` to take the world-ray branch below, or set the slot tilt to zero and specify an inclined track using `start` and `end` in device coordinates.
2. `generation(events, generated, generated_limit, recorded)` yields offsets $0, 1, \dots$, shifted by `start_event` (default `0`) to form event IDs: `generated` events when running by generated count; or generating until the recorded count equals `events` when running by recorded count, raising `RuntimeError` if `generated_limit` is reached without enough recorded events. When a single-event `event_seed` (requiring `generated=1, events=None`), `seed`, or `current_seed()` is set, each event `number` uses `ev_seed = event_seed` or the 63-bit `event_seed(slice_seed, number)` and draws from an independent 64-bit generator built with `generator_for_seed(subprocess_seed(ev_seed, "toy_mip"))` (storing `record.event_seed`, and `Deposits.seed` when a job seed is set), so dropping or filtering other events or replaying a single event via `start_event=k` or `event_seed=ev_seed` leaves every kept event's track and Landau energy loss bit-for-bit unchanged; when unseeded, all draws share `stream("toy_mip")`.
3. Track endpoints for each event (`_track_ends`): default start $(l_x/2, l_y/2, 0)$ and default end $(l_x/2, l_y/2, l_z)$. When `position_range_um` is given, draw $x_s \sim U(x_{\text{lo}}, x_{\text{hi}})$ and $y_s \sim U(y_{\text{lo}}, y_{\text{hi}})$ in order (both `"x"` and `"y"` must be provided). When `direction_sigma_mrad` is given, draw slope $k_u \sim \mathcal{N}(0, (10^{-3}\sigma_u)^2)$ for each of `"x"` and `"y"` with $\sigma > 0$. Whenever the start point or slope is drawn, the end transverse coordinates become $u_e = u_s + k_u (z_e - z_s)$.
4. Only the part of the track inside the active box $[0, l_x] \times [0, l_y] \times [0, l_z]$ deposits: the segment from start to end is clipped to the box by the slab method, and the clipped ends become the new $\mathbf{r}_s$, $\mathbf{r}_e$; a track with no length inside the box has no segments and, by step 5, is not recorded. Number of segments $n$: that positive integer if `packets` is provided, otherwise $n = \lceil L / \texttt{maxstep} \rceil$, where $L$ is the distance between the clipped ends ($\mu\text{m}$). Each segment has length $\Delta l = L/n$, and segment energies are drawn sequentially according to Eq. (5).
5. Events whose total energy $\sum_k E_k$ is not greater than `0` or falls outside `windows["Device"]` are not recorded. Toy MIP retains segments with energy $0$.
6. Segment $k$ ($k = 0, \dots, n-1$) has position at the segment midpoint $\mathbf{r}_s + \frac{k + 0.5}{n}(\mathbf{r}_e - \mathbf{r}_s)$, start point $\mathbf{r}_s + \frac{k}{n}(\mathbf{r}_e - \mathbf{r}_s)$, time $0.0\ \text{s}$, and detector name `"Device"`.
7. Return `Deposits(generated_events = total events generated in this call, ...)`.

For a multi-slot setup, or when explicit source `at`/`towards` is given, the track is generated along the source ray in Geant4 world coordinates and intersected with each slot. Steps 3 through 6 work as follows.

- Raise `ValueError` if the source contains `start`, `end`, or `position_range_um` (in this branch, the track starts from the setup's source).
- Take the start point $\mathbf{r}_s$ at the source `at` (defaulting to the world origin $(0, 0, 0)$) and the nominal direction $\hat{\mathbf{e}}_3$ from `at` to `towards` (defaulting to $+z$); when `direction_sigma_mrad` is given, draw slopes as in step 3 in the source's local transverse basis $(\hat{\mathbf{e}}_1, \hat{\mathbf{e}}_2)$ to form direction vector $\mathbf{v} = \hat{\mathbf{e}}_3 + k_x \hat{\mathbf{e}}_1 + k_y \hat{\mathbf{e}}_2$ (reducing to $(k_x, k_y, 1)$ on the default axis).
- For each slot, transform the ray origin and direction into device coordinates using the inverse of Eq. (18). Clip the ray $\mathbf{r}(s) = \mathbf{r}_s + s\mathbf{v}$ with $s \ge 0$ to the active box $[0,l_x] \times [0,l_y] \times [0,l_z]$ by intersecting the three axis slabs. Treat a direction component as parallel to the corresponding box faces when its magnitude is at most $10^{-12}$ times the direction norm. A ray that misses the box, runs parallel outside it, or intersects over at most $10^{-12}\ \mu\text{m}$ leaves no deposit in that slot. Otherwise, use the length $L$ inside the box to split the track and compute the midpoint and start of each segment from entry to exit. The detector name is the slot name and the time is $0.0\ \text{s}$.
- In step 5, events are selected for recording according to Eqs. (19)–(20) using per-slot energy windows `windows`, `require`, and `coincidence_window_ns` (all hit slots have time `0.0 s`); segments of all slots are kept and concatenated end-to-end in the order of `devices`.

### Laser Carrier Groups

`LaserInjection(my_d, laser_dic, name)` reads the laser keys (see "Interface"); `name` is the component name of the laser. If `alpha` is not given: when the device material is `"SiC"`, it computes $\alpha$ from Eqs. (7a) and (7b) using the device's `temperature`, raising `ValueError` if $\hbar\omega > 3.8\ \text{eV}$; for other materials, it looks up the table using Eq. (7), raising `ValueError` if `laser/absorption/<material>.txt` does not exist in the components or if $10^3\lambda$ is shorter than the shortest wavelength in the table, and setting $\alpha = 0$ if it is longer than the longest wavelength.

`LaserInjection` raises a `ValueError` naming the key if `pulse_energy`, `alpha`, or `beta_2` is negative or if `temporal_FWHM` is zero or negative. These four settings accept finite real numbers and reject booleans, values that overflow on conversion to float, and nonzero values that convert to zero. A positive-energy pulse requires active absorption. SPA requires `alpha > 0`, and TPA requires either `alpha` or `beta_2` to be positive. A positive-energy pulse in a fully transparent device raises a `ValueError` naming the laser, wavelength, and material.

`LaserInjection` adds SPA groups with $k = 2$ and broadening $\tau$ when `alpha > 0`, and TPA groups with $k = 4$ and broadening $\tau/\sqrt{2}$ when `tech == "TPA"` and `beta_2 > 0`. Any `tech` other than `"SPA"` or `"TPA"` raises `NameError(tech)`. Each call to `_add_groups` proceeds as follows.

1. **Beam-path coordinates** (`_beam_frame`): `"top"` enters from $z = 0$ along $+z$, path length $l_z$, focus $s_f = f_z l_z$, transverse coordinates $(u, v) = (x, y)$, center $(f_x l_x, f_y l_y)$; `"bottom"` enters from $z = l_z$ along $-z$, path length $l_z$, $s_f = l_z - f_z l_z$, $z = l_z - s$; `"edge"` enters from $x = 0$ along $+x$, path length $l_x$, $s_f = f_x l_x$, $(u, v) = (y, z)$, center $(f_y l_y, f_z l_z)$. Here $f_x, f_y, f_z$ are `fx_rel`, `fy_rel`, `fz_rel`. Any other `direction` raises `NameError(direction)`.
2. **Beam-path sampling**: Let the finest length scale be $d = \min\bigl(L_{\text{beam}},\ z_R,\ 10^{6}/\alpha\bigr)$ (taking the third term as $L_{\text{beam}}$ when $\alpha = 0$). Place $\lceil 50 L_{\text{beam}}/d \rceil + 1$ equidistant points on $[0, L_{\text{beam}}]$, compute $dN/ds$ via Eq. (10) or (11), multiply it by the fraction $P_u(s) P_v(s)$ made inside the device, and accumulate via the trapezoidal rule (multiplied by $10^{-6}$ to convert to per $\mu\text{m}$) to obtain $M(s)$, with $N_{\text{tot}} = M(L_{\text{beam}})$ pairs in total inside the device. Light beside the device does not pass through it and makes no pairs. At path $s$ the pairs follow a Gaussian along each of $u$ and $v$, with $\sigma(s) = w(s)/\sqrt{2k}$, of which the fraction $P_u(s) = \Phi\bigl(\frac{L_u - u_c}{\sigma}\bigr) - \Phi\bigl(\frac{-u_c}{\sigma}\bigr)$ lies between the two side faces, likewise $P_v(s)$; $L_u$ and $L_v$ are the two transverse extents of the device and $\Phi$ is the standard normal distribution function.
3. **Grouping**: Divide the cross section into $4$ rings $\times$ $8$ sectors, and divide the beam path into $n_s = \bigl\lceil \max(N_{\text{tot}}/\texttt{pairs\_per\_group},\ \texttt{groups}) / 32 \bigr\rceil$ slices. The position $s_i$ of slice $i$ is obtained by inverting $M(s_i) = \frac{i + 0.5}{n_s} N_{\text{tot}}$ via interpolation; the relative radius of ring $j$ is $\rho_j = \sqrt{-\ln\bigl(1 - \frac{j + 0.5}{4}\bigr)/k}$; the azimuth of sector $m$ is $\varphi_m = \frac{m + 0.5}{8}\,2\pi$. Each group sits at $r = \rho_j\,w(s_i)$, $u = u_c + r\cos\varphi_m$, $v = v_c + r\sin\varphi_m$, and receives an equal share of pairs $N_{\text{tot}}/(32 n_s)$.
4. **When step 3 puts a group beside the device**: As soon as one group falls outside $0 \le u \le L_u$, $0 \le v \le L_v$, the number of groups and the pairs of each stay the same, and all positions are set by three shares $(a_i, b_i, c_i)$ instead: $M(s_i) = a_i N_{\text{tot}}$, $u_i = u_c + \sigma(s_i)\,\Phi^{-1}\bigl(\Phi\bigl(\frac{-u_c}{\sigma(s_i)}\bigr) + b_i P_u(s_i)\bigr)$, and $v_i$ likewise with $c_i$. The shares are a three-dimensional Halton sequence (`scipy.stats.qmc.Halton`, not scrambled, without its first point $(0,0,0)$), the same in every run. A regular grid is not used because its rows coincide with the symmetric places of a pixel, and a few transverse positions do not represent the whole pixel.
5. For each group, record its position and time `central_time` (stored in `track_position`), pair count (`ionized_pairs`), and temporal broadening (`time_FWHM`).

`LaserInjection.deposits()` returns the `Deposits` for one pulse. `laser_deposits(my_d, laser_dic, name, *, describe=False, plot_path=None)` constructs the laser and calls this method; when `describe` is true it prints the laser name, incidence direction, wavelength, and focus position, and when `plot_path` is not `None` and there are deposit events it draws `draw_nocarrier3D` and `draw_nocarrier2D`. `write_deposits` writes the result to `deposit.h5` with `generated_events = 1`. When there are deposits, the file contains one event with ID `0` and detector name `"Device"`. Each group stores `x`, `y`, and `z` (µm, with start point equal to position), `t = central_time` (s), `t_fwhm` (s, $\tau$ for SPA and $\tau/\sqrt{2}$ for TPA), the expected pair count `pairs`, and `e = pairs * pair_energy_ev * 1e-6` (MeV, where `pair_energy_ev` is the material's pair creation energy in eV).

A negative or nonfinite pair count raises `ValueError`. The file omits groups with zero pairs. A valid zero-energy pulse, including one in a transparent device, or a pulse whose light all falls beside the device gives `recorded_events = 0` and an empty event dataset.

### Writing and Reading Deposit Files

`write_deposits(path, deposits)` validates first and writes afterward (the per-event checks of items 2 and 3 below are `check_event(record)`, which `write_induced_currents` also applies to directly given events):

1. If an optional column (`x_start`, `y_start`, `z_start`, `t_fwhm`, `track_id`, `parent_id`, `pdg`) or `event_seed` is present on some events and absent on others, raise `ValueError` (`some events have <name> and some do not`). Any provided `deposits.seed` or `event_seed` must be a positive integer at most `2**63 - 1`; integer optional columns `track_id`, `parent_id`, and `pdg` must contain non-boolean integers in the signed `int64` range (raising `ValueError` for invalid types and `ValueError` or `OverflowError` for out-of-range values before replacing the file); when the event list is non-empty, setting `deposits.seed` requires `event_seed` on every event (plain single-event seed replay may leave `deposits.seed` as `None` while giving `event_seed` on every event, omitting the file `seed` attribute and writing only the `event_seed` dataset), otherwise raise `ValueError`; when merging multi-detector events via `joined`, conflicting `event_seed` values or inconsistent optional-column presence likewise raise `ValueError`. Optional columns and `event_seed` are written only when present on all events. On reading, each present track dataset must have shape `(sum(count),)` or `ValueError` is raised; absent track datasets in old files yield `None`. `deposits_of_steps` checks track column lengths and non-boolean integer types before filtering zero-energy steps.
2. If any event has `pairs` equal to `None`, raise `ValueError` (only deposits with sampled ionization are written).
3. If any event's `detector`, `x`, `y`, `z`, `t`, `e`, `pairs`, or any optional column to be written has a length not equal to the number of deposition steps, raise `ValueError`; a non-finite value (`NaN`, `inf`, `-inf`) in `x`, `y`, `z`, `t`, `e`, or `pairs` raises `ValueError` (`non-finite values in <column>`), and a negative value in `pairs` raises `ValueError` (`negative pairs`); every value of these six columns must be a single non-boolean integer or floating number, every `detector` value must be a string that encodes as UTF-8 and holds no `\x00`, every value of a written `x_start`, `y_start`, `z_start`, or `t_fwhm` must be a single non-boolean integer or floating number (a multi-valued element such as a nested list, an `np.timedelta64`, an `np.datetime64`, and a number beyond the range of `float64` such as `10**330` raise `ValueError`; NumPy counts a time span as an integer, and it is not accepted as one in `track_id`, `parent_id`, or `pdg` either), and the event number `event` must be a single non-boolean integer within `int64`, so that every written column is a one-dimensional dataset of shape `(sum(count),)`.
4. Once all checks pass and the number columns are converted to `float64`, write attributes and datasets with `"w"` into a temporary folder beside `path`, and after closing replace any existing file whole with `os.replace`; steps of all events are concatenated end-to-end and split by `count`. If a check or the writing fails, any existing file is left byte for byte as it was, and the temporary folder is removed.

`read_deposits(path)` splits each column back into events using `count`, reads optional columns only if present, and returns a `Deposits` instance. Before splitting it checks that `count` is a one-dimensional column of nonnegative integers as long as the one-dimensional `event` (a two-dimensional, scalar, boolean, floating, or negative `count` raises `ValueError`: `count must hold one nonnegative integer for each event`; the dimensions, shape, and integer type of `event` and `count` are checked on the datasets themselves before reading, so a scalar variable-length integer dataset is refused even though it reads back like a one-dimensional integer column), with `sum(count)` summed as Python integers so that it cannot wrap around in `int64`; that `detector`, `x`, `y`, `z`, `t`, `e`, `pairs`, and every present optional column have shape `(sum(count),)` (otherwise `ValueError`: `<column> shape does not match total step count <n>`); and that `x`, `y`, `z`, `t`, `e`, and `pairs` are, before reading, one-dimensional datasets whose elements are single integer or floating numbers (a boolean, complex, string, variable-length, or fixed-size-array-per-element dataset raises `ValueError`: `<column> must hold real numbers`); that every present optional column is likewise checked on the dataset itself before reading: `x_start`, `y_start`, `z_start`, and `t_fwhm` must be one-dimensional with single integer or floating elements (otherwise `<column> must hold real numbers`), `track_id`, `parent_id`, and `pdg` one-dimensional with single integer elements (otherwise `<column> must hold integers`), and `event_seed` of the shape of `event` and of an integer type (otherwise `event_seed must hold one integer for each event`); and that the required columns are all finite, with `pairs` not negative (otherwise `ValueError`). A truncated file or one with `NaN` coordinates therefore fails before any drift, instead of leaving some deposits out of the drift while their pairs stay in the total.

### Geometry Viewing

The [deposit stage](../stages/deposit.md) calls `static_draw.draw_layout(devices, source, g4setup, output, laser=...)` for `raser deposit --draw [experiment]`, drawing the static layout from configuration alone without starting Geant4, reading a random seed, generating events, or writing deposit or emission files. `draw_layout` reads the slots and objects of `layout_of(devices, g4setup)`, `source`/`laser`, and the `at`/`towards`/collimator of `source_points`: the left main panel is a 3D oblique view from the Geant4 viewpoint ($\theta = 70^\circ$, $\varphi = 25^\circ$, orthographic) with one scale along $x$, $y$ and $z$, showing slots, objects, the collimator, the source and its emission direction, with coordinate arrows whose length is stated; when the source lies more than 4 apparatus spans upstream the main panel shows the apparatus only and a text box gives the source type, upstream distance and direction. The upper right panel is an equal-scale `y-z` side view with the source star at its true position, the emission arrow, the collimator (outline and bore) and the nominal beam axis; empty stretches along $z$ longer than 4.5 transverse scales are cut out and labelled with the length not drawn. When the device is much smaller than the side view, an equal-scale zoom below it is joined to a dashed frame in the side view and names the device and its size (stating the part of its height shown when it exceeds the zoom). Notes on the right list the setup, the source (particle, energy, activity, collimator) and the position and size of each slot; all axes are in `mm`. `box`/`tube`/`ellipsoids` objects are drawn as boxes, cylinders and ellipsoids with their inner shells; a `gdml_import` setup rechecks the GDML digest before drawing and names the file in the notes (the device box is the envelope). The command exposes the figure in `nodes/deposit_vis/<node_id>/plots/` at `<experiment>/deposit_vis/plots/g4_geometry.png`, with node `inputs` holding `slice="deposit_vis"`, `version=3`, and the full fingerprint of device, setup, and source snapshots (plus the configuration snapshot for lasers or custom sources) under `components`; a matching full fingerprint, `done` state, and nonempty image are reused directly. Regular Geant4 jobs with `deposit.plots > 0` write tracks of recorded events to `<experiment>/nodes/deposit/<node_id>/plots/g4_geometry.png`.

`view_geometry(devices, source, g4setup, events, g4_seed, driver, output)` remains a Geant4 off-screen view library function (the command-line `deposit --draw` no longer calls it) and generates preview events without writing a deposit file. Its caller supplies `events`; for a source with `collimator`, it simulates `events` full-space decays directly on the exit plane with center and axis following `at` and `towards`, and it shows downstream geometry and illustrative tracks only, skipping collimator transport, creating no emission block, never reading or writing `emission.h5` and writing no `deposit.h5`. Its `TSG_OFFSCREEN`/`TSG`/`TSG_FILE` drivers write PNG and `TSG_QT_GLES`/`OGL` open a window (`output=None`); node reuse and image paths are managed outside it.

1. Let `tsg` be whether `driver.upper()` is in `{"TSG", "TSG_FILE", "TSG_OFFSCREEN"}`. If `output` is given while the driver is neither TSG nor starts with `"OGL"`, raise `ValueError`.
2. Build and rotate the configuration with `generated = events` and no energy window.
3. Claim the one Geant4 run of this process (see step 4 of the "Geant4 branch"; when it is already claimed, raise `RuntimeError` and create no session). If the driver is not in `DAWNFILE`, `HEPREPFILE`, `K3DJUPYTER`, `MPLJUPYTER`, `TSG`, `TSG_FILE`, `TSG_OFFSCREEN`, `VRML2FILE`, first create a `G4UIExecutive` session; then construct the same geometry and actions as in the "Geant4 branch".
4. Open the driver (`register_driver` registers `TSG_OFFSCREEN`, `TSG_QT_GLES`, `OGL`, `VRML2FILE`, and `ATREE` for g4ppyy). When using TSG with `output` given, configure PNG output to `<output>.png`. Double quotes around the path preserve spaces in directory names. Run the component macros `g4macro/init_vis.mac` and `g4macro/vis.mac`; raise `FileNotFoundError` if a macro is not found in the component paths. After the macros, a TSG driver applies `offscreen_focus_commands`: a white background and the circle facets (`lineSegmentsPerCircle 36`); for non-`gdml_import` setups it also keeps `world` invisible, sets every Geant4 volume of every object of `layout` to a wireframe (`/vis/geometry/set/forceWireframe <volume name> 0 true`, with each shell `<volume name>.shell<i>` of an `ellipsoids` object too), sets the viewing angle $(70^\circ, 25^\circ)$, and issues `targetPoint` and `zoomTo` from `camera_focus` (with no slots and objects it sets only the background, circle facets, and angle), whereas `gdml_import` keeps the viewpoint set by `vis.mac` and Geant4's default full-scene framing. When using OGL with `output` given, set a white background, vector printing, size `2000 × 2000`, and filename `output`.
5. Run `BeamOn(events)`, then refresh the viewer and export the image. If an interactive session was created, enter it and return after the window is closed. If any Geant4 command returns a nonzero status, raise `RuntimeError` (`Geant4 refused the command ...`). Whether or not an error occurred, the objects built are given to Geant4 as in step 9 of the "Geant4 branch"; the visualization manager is the one of the process, which `view_geometry` does not give away and `process.close()` releases.

## Software Implementation

### Role of Each File

- `emission.py` calculates minimum distances, reads and writes blocks and provides `Replay`. `geant4/collimator.py` simulates decays and records exit particles in the source world.
- `simulate_deposits.py`: stage entry points `simulate_deposits` and `write_simulated_deposits`, default setup `DEVICE_ALONE`, configuration builder `g4_configuration`, source placement, world sizing `world_half_side`, generated fraction `generated_fraction`, and the built-in observers `WatchedEnergy` and `PrimaryStart` for experiment scripts (not called by the command-line workflow; kept for direct use via `observers=` in experiment scripts and tests).
- `source_pose.py`: source dictionary assembly `source_of` from `g4setup.source`, source placement (`at`/`towards`) parsing `source_points`, and source local frame `axis_and_plane`.
- `along_beam.py`: parses `g4setup`'s `along_beam` layout, slot rotations/tilts, metal layers, and object volume names.
- `recording.py`: parses `require` logic expressions and coincidence windows, providing slot-hit and event-recording checks (`parse_require`, `check_condition`, `slot_hits`, `is_recorded`, `event_recorded`, `RecordedSteps`).
- `generation.py`: event-count validation `asked` (requiring positive non-boolean integers for `events`, `generated`, and `generated_limit`, rejecting booleans, floats such as `2.5`/`2.0`, and strings such as `"2"`), generation loop `generation`, and insufficient-event error `too_few`.
- `mip_track.py`: toy MIP tracks and segmentation `mip_deposits`.
- `ionization.py`: `PAIR_ENERGY_EV`, `pair_energy_ev`, `FANO_FACTOR`, and `ionized_pairs`.
- `deposits.py`: data structures `EventDeposits` and `Deposits`, along with `deposits_of_steps`, `joined`, `write_deposits`, and `read_deposits`, and `hits_slot(deposits, record, slot)`, which tells by Eq. (19) whether a recorded event hits a slot (the energy window taken from `Deposits.windows`).
- `laser.py`: `absorption_coefficient`, `LaserInjection` (carrier groups, `deposits()`, `timePulse`, and two group-distribution plots), `laser_deposits`, and `gaussian_time_pulse` (the normalized Gaussian time pulse computed from `temporal_FWHM`, used by `LaserInjection.timePulse`).
- `static_draw.py`: `draw_layout`, drawing the static layout diagram from configuration alone (3D oblique main view from the Geant4 viewpoint, equal-scale `y-z` side view and device zoom, `mm` axes, legend, and notes) without starting Geant4.
- `view_geometry.py`: `view_geometry`, the Geant4 off-screen view library function.
- `vis_focus.py`: white background, viewing angle, and circle facets of the off-screen view, apparatus bounds `apparatus_bounds`, visible scene sphere radius `scene_radius_um`, target point and zoom `camera_focus`, command list `offscreen_focus_commands`, object volume names `object_volume_name`/`object_volume_names` (the chain uses `geant4_volumes` to obtain the volume-to-owner map, while `object_volume_names` is not called by the command-line workflow and is kept for scripts and tests that need only the object-to-logical-volume map), and world half-side `world_half_side_for_vis`.
- `geant4/interaction.py`: `GeneralG4Interaction`, setting up, running, recording, and tearing down a Geant4 run.
- `geant4/detector_construction.py`, `geant4/g4_gdml_import.py`: geometry and materials; the latter imports external GDML, whose file name the component loader finds under `components/g4setup/`.
- `geant4/action_initialization.py`, `primary_generator_action.py`, `nuclide_source.py`, `event_action.py`, `stepping_action.py`, `run_action.py`: Geant4 user actions handling respectively action assembly, beam emission, nuclides and decay products, event recording, step recording, and run setup.
- `geant4/drivers.py`: registers visualization drivers for g4ppyy. `geant4/g4ppyy_runtime.py`: imports h5py, then g4ppyy (the Geant4 on CVMFS brings the LCG HDF5 into the process, and an h5py imported after it resolves HDF5 calls into that library: `ValueError: Not a datatype`), `claim_run()` claims the one Geant4 run of this process and raises `RuntimeError` when called again or after the managers were released, and `process.close()` releases the visualization manager (which deletes the graphics systems g4ppyy registered on it) before the run manager; `hand_to_geant4(value)` gives the Geant4 objects Python owns in `value` to Geant4 to delete, giving each of them through dicts, lists, tuples and sets nested to any depth.

### Core Data Structures

- `EventDeposits`: deposits for a single event. `event` (event ID); per-step lists `detector` (detector name), `x`, `y`, `z` (step midpoint in device coordinates, $\mu\text{m}$), `t` ($\text{s}$), `e` ($\text{MeV}$); `pairs` (pairs, `None` prior to ionization sampling); `x_start`, `y_start`, `z_start` (step start point, $\mu\text{m}$, `None` when unknown); `t_fwhm` (Gaussian FWHM broadening of generation time around `t`, $\text{s}$, with `None` meaning all generated at `t`); `event_seed` (event seed, `None` when unseeded); `track_id`, `parent_id`, `pdg` (Geant4 track ID, parent track ID, and particle PDG code for each step; `None` when track metadata is absent, as in `toy_mip` and lasers).
- `Deposits`: deposits for a job. `generated_events` (total number of generated events launched by the source), `windows` (dictionary mapping slot names to `(edep_min, edep_max)`, $\text{MeV}$, either bound may be `None`), `require` (slot logical expression string), `coincidence_window_ns` (timing window, $\text{ns}$, may be `None`), `events` (list of `EventDeposits`), `generated_fraction` (default `1.0`, the fraction of source emissions that was generated), `seed` (plain positive integer seed of the job, `None` when unseeded or replayed from a plain single-event seed alone), `dropped_primaries` (total number of primary particles dropped across all observers' `primary` methods, `0` without observers), `vetoed_events` (number of events that satisfy the recording condition and are vetoed by an observer's `event` method returning `False`, `0` without observers). For replay set `generated_fraction=None` and supply `emission_probability`.
- `LaserInjection`: `track_position` (`[x, y, z, t]` per group, $\mu\text{m}$ and $\text{s}$), `ionized_pairs` (pairs per group), `time_FWHM` (temporal broadening per group, $\text{s}$), as well as `temporal_FWHM`, `timePulse`, and other attributes used for current convolution.

## Interface

Users can configure the keys in device files, setup scripts, radioactive source and beam files, and laser files listed in the tables below; all other parameters on this page are hard-coded. Event counts, energy window, `deposit.fano`, and plotted event count `deposit.plots` are settings in the `deposit` section; see the [energy deposition stage](../stages/deposit.md).

### Keys Read from Device Files

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `l_x`, `l_y`, `l_z` | none (required) | $\mu\text{m}$ | Active-layer dimensions of the device; see [device model](device.md) |
| `material` | none (required) | none | Only `"Si"`, `"SiC"`, or `"Diamond"` (the three materials with ionization energy and Fano factor); determines Geant4 material, ionization energy, and Fano factor; toy MIP supports only `"Si"` and `"SiC"` |
| `direct_edep` | Calculate pairs by material if omitted | none | Set to `true` to keep energy for each step, write zero pairs, and skip Fano sampling |
| `temperature` | none (required when a laser for a `"SiC"` device omits `alpha`) | $\text{K}$ | $T$ in Eq. (7b) |

The device geometry is layered along depth, with layers outside the active layer (substrate, etc.) described in [Detector Components](../components/device.md); Geant4 builds all layers according to the device geometry and records energy deposition only in the active layer.

### Setup

A setup is the dictionary `G4SETUP` inside a `<name>.py` script under `components/g4setup/`; when no setup is given, `DEVICE_ALONE` is used (identical to `device_alone.py` except for `name` and `description`).

#### Top-Level Keys of `G4SETUP`

| Key | Default (`DEVICE_ALONE`) | Unit | Meaning |
| --- | --- | --- | --- |
| `name`, `description` | none (optional) | none | Setup name and description; `name` appears only in error messages |
| `geant4_model` | `"device"` | none | Required for Geant4 sources; `"gdml_import"` imports an external GDML file, while other values serve only as labels |
| `world` | `"G4_Galactic"` | none | Required for Geant4 sources; NIST material name of the world volume |
| `maxstep` | `2` | $\mu\text{m}$ | Required; maximum Geant4 step length inside the device, and also the segment-length upper bound for toy MIP when `packets` is not given |
| `source` | `{"name": "decay/Sr90"}` | µm | `name` selects the component. Give `at` and `towards` together as distinct finite 3D world points in µm. Omit both to launch from the origin along the +z axis of `along_beam`. GDML requires both points. Remove legacy `source.angle` for zero tilt or give the two points for oblique incidence. The remaining keys override the component. |
| `materials` | `{}` | $\text{g/cm}^3$ for density | Optional; custom materials dictionary mapping material name to `{"density": <g/cm3>, "elements": {<element symbol>: <atomic share>, ...}}`; used only for `material` in `objects`, as are Geant4 NIST material names starting with `"G4_"` |
| `objects` | `{}` | $\mu\text{m}$ | Required for Geant4 sources; surrounding objects dictionary mapping object name to shape (`"box"` or `"tube"`), dimensions, material, and optional `colour` without position, placed in `along_beam` |
| `along_beam` | `["source", {"gap": 17000}, {"slot": "Device"}]` | none | Required (except for `gdml_import`); a line starting from `"source"` and pointing downstream along $+z$, placing device slots and surrounding objects per Eqs. (17)–(18), see the table below |
| `slots` | `{}` | as the keys of a slot | Omit it or set it to `None` for no overrides. Otherwise supply a mapping from slot names to overrides for `along_beam` |

The world origin and +z axis define the geometry of `along_beam` independently of source placement. Equations (17)–(18) place the active and metal volumes.

#### Items of `along_beam`

`along_beam` is a list starting from `"source"` and ordered along $+z$, with item kinds and keys listed below. The slot name serves as both the active-layer Geant4 logical volume name (each layer outside the active layer is built as a separate logical volume whose deposition is not recorded) and the detector name in the deposit file; it may use only characters in `[A-Za-z0-9_-]` and must not collide with any name in `objects` or any configuration key of the [energy deposition stage](../stages/deposit.md) (slot names appear in addresses such as `deposit.<slot>.<key>`); for a setup with only one device, the slot name is `"Device"`. Which device goes into each slot is not specified by the setup, but passed via the caller's `devices` argument, whose slot names must match the setup's slots one-to-one (see "Branches of `simulate_deposits`").

```python
"along_beam": [
    "source",
    {"gap": 1990}, "Al",
    {"gap": 0},
    {"slot": "ref"}, "pcb1",
    {"gap": 500},
    {"slot": "dut"}, "pcb2",
]
```

| Item Kind | Keys | Default | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `"source"` | None (string) | None (required) | None | A zero-thickness world origin marker. The geometry extends along world +z. |
| `{"gap": d}` | `gap` | none | $\mu\text{m}$ | Gap of length $d \ge 0$ along $z$; with no `gap` between adjacent items, their bounding boxes meet along world $z$ (a centered device at zero tilt can be flush with the adjacent plate) |
| `"<object name>"` or `{"object": "<object name>", ...}` | `object`, `offset` | `offset` defaults to `[0, 0]` | $\mu\text{m}$ for `offset` | An object from `objects`, occupying its thickness along $z$ (`size[2]` for `"box"`, `length` for `"tube"`, and the outermost $2c$ for `"ellipsoids"`) and laterally centered at `offset`; shorthand `"<object name>"` equals `offset = [0, 0]` |
| `{"slot": "<slot name>", ...}` | `slot`, `facing`, `offset`, `rotation_x`, `rotation_y`, `rotation_z`, `colour` | `facing` defaults to `"upstream"`, `offset` to `[0, 0]`, `rotation_x`, `rotation_y`, `rotation_z` to `0`, `colour` to `[1, 0.1, 0.8]` | $\mu\text{m}$ for `offset`, degrees for the three angles | A device occupying along $z$ the turned length $h$ of the box of all layers in its geometry; `facing` is `"upstream"` (front surface facing the source) or `"downstream"` (flipped $180^\circ$ about the $y$ axis, front surface facing downstream), `rotation_x` and `rotation_y` are tilts below `90` in magnitude, and `rotation_z` is restricted to `0`, `90`, `180`, `270`, placed per Eqs. (17)–(18); `colour` is the visualization RGB color (`0` to `1`) |
| `[item, item, ...]` | items in list | none | none | Side-by-side items (objects or slots only) whose starting world $z$ positions (the object front face or the minimum world $z$ of the turned slot bounding box) align at the same $z$, occupying the thickness of the thickest item along $z$ and staggered laterally via each item's `offset` |

If the first item of `along_beam` is not `"source"`, if a `gap` is negative, if an object name is absent from `objects`, if the same object or slot appears twice, if `facing` is neither `"upstream"` nor `"downstream"`, if `rotation_z` is a boolean or is outside `{0, 90, 180, 270}`, if `rotation_x` or `rotation_y` is not below `90` in magnitude, if the `slots` override block is invalid, if side-by-side items overlap transversely, or if the slot names do not match the device table, `ValueError` is raised.

A g4setup may also give an override block by slot name, `"slots": {"<slot name>": {<key of a slot>: <value>, ...}}`: when `along_beam` is read, the slot of that name first takes these keys in place of the same keys written in the line. Once a setup writes the slots and keys to change into this block, `--set` and `--scan` reach slots inside the list by address. The keys of the block can only be the keys of the slot row of the table above (without `slot`), and each name must be a slot of `along_beam`.

#### Keys for `materials` and `objects`

Below is a `G4SETUP` example containing a custom material `SiO2`, a box aluminum foil `Al`, a board `pcb1` with a circular through-hole, and a tube `pipe`:

```python
G4SETUP = {
    "world": "G4_Galactic",
    "maxstep": 2,
    "materials": {
        "SiO2": {"density": 2.2, "elements": {"Si": 1, "O": 2}},
        "HO_mix": {"density": 1.0, "mass_fractions": {"H": 0.25, "O": 0.75}, "I_eV": 75.0},
        "DenseWater": {"density": 1.8, "nist": "G4_WATER"},
    },
    "objects": {
        "Al":   {"shape": "box", "size": [5000, 5000, 10], "material": "G4_Al"},
        "pcb1": {"shape": "box", "size": [20000, 20000, 1500], "hole": 500, "material": "SiO2"},
        "pipe": {"shape": "tube", "inner_radius": 10000, "outer_radius": 10500, "length": 200000, "material": "G4_Al"},
    },
    "along_beam": [...],
}
```

Each entry in `materials` specifies `density` and exactly one of `elements`, `mass_fractions`, or `nist`. For `elements`, RASER first divides the atomic-count shares by the largest share and then uses the atomic weights to convert them to mass fractions:

$$m_i = \frac{n_i A_i}{\sum_j n_j A_j} \tag{25}$$

where:

- $n_i$: atomic-count share of element $i$ (dimensionless, value in the `elements` dictionary);
- $A_i$: atomic weight of element $i$ (supplied by Geant4 from the element symbol);
- $m_i$: mass fraction of element $i$ (dimensionless).

RASER passes `mass_fractions` directly to Geant4. If `I_eV` is omitted, Geant4 computes the mean excitation energy from the elemental composition or keeps the base NIST value when cloning. An explicit `I_eV` applies only to the new material. The process-wide Geant4 material table owns new materials, so they survive deletion of their Python proxies. A custom name that conflicts with NIST, a built-in device material, or a name in the process-wide table raises `ValueError`. The built-in device materials `SiC` and `Diamond` can be reused across constructions.

`material` in `objects` can use a name defined in `materials` or directly a Geant4 NIST material name (starting with `"G4_"`); these two kinds of names are used only for `objects`, while device `material` takes only `"Si"`, `"SiC"`, or `"Diamond"`. `objects` maps object names to shape, dimensions, material, and optional `colour`; objects do not specify position, which is given by `along_beam`. Along $z$, `"box"` occupies thickness `size[2]` and `"tube"` occupies thickness `length`.

The outermost shell of `"ellipsoids"` has full widths $2a$, $2b$, and $2c$ along $x$, $y$, and $z$. Geant4 places each inner ellipsoid concentrically in the preceding logical volume, so each material fills the region down to the next surface. Placement enables `checkOverlaps` for every shell. Inner volumes use names such as `<object name>.shell1` and `<object name>.shell2`, which must be distinct from placed object and slot names. `ellipsoid_path_lengths` returns the chord length in each material, from outside in, for a line parallel to $z$ through $(x, y)$ measured from the ellipsoid center. Inputs and outputs use $\mu\text{m}$. This function is kept as a library helper: the command-line workflow does not call it, and it is provided for direct use in phantom and geometry scripts and tests.

| Key | Parent Dictionary / Applicable Shape | Default | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `density` | `materials.<material name>` | none (required) | $\text{g/cm}^3$ | Positive finite material density |
| `elements` | `materials.<material name>` | none (choose one of three) | none | Element symbols mapped to positive finite atomic-count shares |
| `mass_fractions` | `materials.<material name>` | none (choose one of three) | none | Element symbols mapped to positive finite mass fractions at most 1, whose sum differs from 1 by at most `1e-12` |
| `nist` | `materials.<material name>` | none (choose one of three) | none | Geant4 NIST material to clone at the specified density, keeping its composition |
| `I_eV` | `materials.<material name>` | Geant4 default | `eV` | Positive finite mean excitation energy |
| `shape` | `objects.<object name>` | none (required) | none | `"box"` (rectangular box), `"tube"` (cylinder along the $z$ axis), or `"ellipsoids"` (concentric ellipsoidal shells) |
| `material` | `objects.<object name>` (`box`, `tube`) | none (required) | none | Material name, taken from `materials` or a Geant4 NIST material name starting with `"G4_"` |
| `size` | `objects.<object name>` (`"box"`) | none (required for `"box"`) | $\mu\text{m}$ | Full box dimensions `[x, y, z]` along $x$, $y$, and $z$ (thickness along $z$ is `size[2]`) |
| `hole` | `objects.<object name>` (`"box"`) | none (optional) | $\mu\text{m}$ | Radius of a centered circular through-hole along $z$ (must be $> 0$ and less than the box transverse half-sizes $\min(\texttt{size[0]}, \texttt{size[1]})/2$) |
| `outer_radius` | `objects.<object name>` (`"tube"`) | none (required for `"tube"`) | $\mu\text{m}$ | Outer radius of the cylinder (must be positive) |
| `length` | `objects.<object name>` (`"tube"`) | none (required for `"tube"`) | $\mu\text{m}$ | Length of the cylinder along $z$ (thickness along $z$ is `length`; must be positive) |
| `inner_radius` | `objects.<object name>` (`"tube"`) | `0` (optional) | $\mu\text{m}$ | Inner radius of the cylinder (default `0` for a solid cylinder; $> 0$ for a tube or ring; must satisfy $0 \le \texttt{inner\_radius} < \texttt{outer\_radius}$) |
| `shells` | `objects.<object name>` (`"ellipsoids"`) | none (required) | none | One or more shells, ordered outside in |
| `semi_axes` | `shells` | none (required) | $\mu\text{m}$ | Positive finite semi-axes `[a, b, c]` along $x, y, z$, with finite diameters. Each must be at least twice the Geant4 surface tolerance and strictly smaller than the corresponding semi-axis of the previous shell |
| `material` | `shells` | none (required) | none | Custom or Geant4 NIST material name for this shell |
| `colour` | `objects.<object name>` | none (optional) | none | Visualization RGB color `[r, g, b]` |

`ValueError` is raised on invalid material or object definitions:

- an element symbol is not recognized by Geant4 (`unknown Geant4 element '<symbol>' in material '<name>'`);
- density, atomic shares, mass fractions, or `I_eV` are invalid, the mass fractions do not sum to 1 within tolerance, or the `nist` name is absent from the Geant4 NIST catalog;
- `shape` is outside `"box"`, `"tube"`, and `"ellipsoids"`, or the ellipsoid shells violate the semi-axis or containment requirements;
- a required dimension key is missing or a dimension is not positive and finite (`object '<name>' is missing required key '<key>'`, `dimensions of object '<name>' must be positive and finite`);
- `hole` is not less than the box transverse half-sizes (`hole radius (<hole> um) of object '<name>' must be less than half of x and y sizes`);
- `inner_radius` is not less than `outer_radius` (`inner_radius (<r_in> um) of object '<name>' must be less than outer_radius (<r_out> um)`);
- `material` is neither in `materials` nor a NIST material name (`unknown material '<material>' for object '<name>'`).

#### Additional Keys for `"gdml_import"`

`gdml.py` locates the file, reads its raw bytes and computes their SHA-256. Planning includes `gdml.sha256` in the deposit node fingerprint. At execution, `GDMLDetectorConstruction` reads the original file once. A missing file raises `FileNotFoundError` and an unreadable file raises `ValueError`. When the setup snapshot contains `gdml.sha256`, the constructor checks it before parsing XML. A mismatch raises `ValueError` with the expected and actual digests.

The XML checks parse those bytes in memory. RASER normally writes the original bytes to a temporary file for `G4GDMLParser.Read` and removes it afterwards. When elements have namespace prefixes, or the root contains relative `noNamespaceSchemaLocation` or `schemaLocation` paths bound to `http://www.w3.org/2001/XMLSchema-instance`, RASER writes a UTF-8 temporary copy from the parsed XML tree. Relative schema paths are resolved against the original file's directory into absolute `file://` URIs, preserving non-ASCII characters and percent-encoding spaces and other special ASCII characters; namespaced elements use the default namespace. The original file and `gdml.sha256` digest are unchanged, and neither path reopens the original file.

RASER reads `<world ref="…"/>` under `<setup>` and the names of the `<volume>` elements under `<structure>`. It recognizes elements in unnamespaced XML and XML with default or prefixed namespaces. For prefixed GDML elements, Geant4 reads a temporary copy that uses the default namespace. RASER uses the only setup when there is one, or the setup named `Default` when there are several. A missing setup, world reference, or world logical volume raises `ValueError`. Comments and material references have no effect on this selection.

When the selected world volume is named `RASER_GDML_WRAPPER_WORLD`, it becomes the Geant4 world with the size, material, and geometry placement supplied by GDML. The configuration uses `gdml.file`, `gdml.validate`, and `visualization`. For other files, RASER builds the world and places the imported logical volume using the settings below.

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `world_half_size_um` | computed by `gdml_world_half_side` | $\mu\text{m}$ | Overrides the half-side length of the world cube with a positive finite value |
| `gdml.file` | none (required) | none | GDML file name or path; a bare file name (such as `pcb_readout.gdml`) is found by the component loader under `components/g4setup/` of the project or of the package in the component search order, an absolute path or a path containing `/` is used as a path, a relative one (such as `geom/pcb.gdml`) taken by `config_path` in the experiment folder while the experiment runs and in the current folder outside an experiment; raises `ValueError` if empty and `FileNotFoundError`, listing the paths checked, if not found |
| `gdml.top_volume` | `None` | none | Name of the logical volume to place. If omitted, RASER places the GDML world. A name missing from the file raises `ValueError` |
| `gdml.validate` | `False` | none | Whether to validate the GDML schema while reading. The value is a boolean, a finite number, or one of `"true"`/`"false"`/`"yes"`/`"no"`/`"y"`/`"n"`/`"on"`/`"off"`/`"1"`/`"0"`; anything else raises `ValueError` (the same for `gdml.auto_center` and the switches of `visualization`) |
| `gdml.auto_center` | `True` | none | When enabled, the center of the imported content's bounding box lands at `gdml.position_um` after the placement rotation. Geant4 uses `BoundingLimits` to enclose the direct daughters of the imported logical volume with their placement rotations and translations, or its own solid when it has no daughters. Before import, RASER checks each `<position>` length unit against the Geant4 units table (e.g., `cm`, `um`, `micrometer`, default `mm`) and checks that the converted coordinates are finite. For coordinates given as expressions, disable this setting and supply `gdml.position_um` |
| `gdml.position_um` | `[0.0, 0.0, 0.0]` | $\mu\text{m}$ | Three finite numbers specifying the center's position when `gdml.auto_center` is enabled or the geometry's translation when it is disabled |
| `gdml.rotation_xyz` | `[0.0, 0.0, 0.0]` | degrees | Three finite rotation angles applied around the $x$, $y$, and $z$ axes in that order. The detector construction keeps the rotation matrix alive |
| `gdml.placement_name` | `"ImportedGDML"` | none | Physical volume name of the imported geometry |
| `visualization` | `{}` | none | Visualization style: `imported_visible` (`True`), `imported_force_wireframe` (`True`), `imported_force_solid` (opposite of wireframe), `imported_colour_rgba` (`[0.20, 0.85, 0.85, 1.00]`), `device_visible` (`True`), `hide_device` (`False`), `device_force_wireframe` (`False`), `device_force_solid` (opposite of wireframe), `device_colour_rgba` (`[1.00, 0.10, 0.10, 0.35]`) |

The `gdml.file` of the `pcb_readout_gdml` component is only `"pcb_readout.gdml"`. The repository does not carry `pcb_readout.gdml`: an experiment using it brings the file and puts it in the `components/g4setup/` of the project, or writes its path in `gdml.file`.

#### Built-in Setups

| Component | Location | Description |
| --- | --- | --- |
| `device_alone` | `raser/components/g4setup/` | Device placed alone in vacuum, `17 mm` from the source to the device front surface |
| `head_phantom` | `src/raser/components/g4setup/` | Two concentric ellipsoids, six tracker slots, and a calorimeter slot in `G4_Galactic` vacuum (see [energy deposition components](../components/deposit.md)) |
| `pcb_readout_gdml` | `src/raser_bench/signal/components/g4setup/` | PCB readout board imported from `pcb_readout.gdml` (see [signal](../bench/signal.md)) |
| `time_resolution` | `src/raser_bench/timeres/components/g4setup/` | Aluminum foil, reference silicon device, and two apertured PCB boards arranged along the beam (see [time resolution](../bench/timeres.md)) |
| `telescope` | `src/raser_bench/telescope/components/g4setup/` | 8 slots arranged along the beam in vacuum, defaulting to 3 + 2 + 3 (see [beam telescope](../bench/telescope.md)) |

### Radioactive Sources and Beams

#### Common Keys

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `name` | none (optional) | none | Source name |
| `kind` | none (required) | none | `"beam"`, `"decay_source"`, or `"toy_mip"` |
| `description` | none (optional) | none | Text description |

Source components and their particles supply emission settings. Give world points `at` and `towards` under the setup’s `source`.

#### Keys for `beam` and `decay_source`

`"beam"` and `"decay_source"` take the same Geant4 branch; whether nuclide decay is used depends solely on whether `nuclides` is present in the source.

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `par_type` | none (required when `nuclides` is absent) | none | Geant4 particle name (e.g. `"e-"`, `"proton"`, `"alpha"`), or a list of particle names drawn with equal probability |
| `par_energy` | none (required when `nuclides` is absent) | $\text{MeV}$ | Particle kinetic energy, or a list of the same length as `par_type` |
| `par_randx`, `par_randy` | `0`, `0` | $\mu\text{m}$ | Half-width of uniform random offsets added to the $x$ and $y$ components of the emission direction vector ($\mathbf{r}_{\text{out}} - \mathbf{r}_{\text{in}}$) |
| `par_num` | `1` | none | Number of primary particles launched sequentially per event when `particles` is omitted (must be a positive integer; rejects booleans, non-integers, and values `< 1`; raises `ValueError` if combined with `particles` or `nuclides`, or set inside a `particles` entry) |
| `particles` | none (optional) | none | List of particles emitted simultaneously per event; each item may override `par_type`, `par_energy`, `par_randx`, `par_randy`, and shift both the emission point and aiming point by `offset` (default `[0, 0, 0]`, $\mu\text{m}$) |
| `nuclides` | none (optional) | none | Nuclides at rest `[[Z, A], ...]`; when given, one species is chosen with equal probability per event for a single decay, and emitted particles come from the decay |
| `par_radius` | `0` | $\mu\text{m}$ | Radius of the disk containing the nuclides, perpendicular to the emission axis; with `collimator`, the disk lies on the collimator entrance face centered on the bore axis |
| `par_cone` | `null` | degrees | Cone half-angle for direct products of an uncollimated nuclide source. Omit or set to `null` for full space. |
| `collimator` | none (optional) | µm | `material` names a Geant4 NIST material. `length`, `radius` and `outer_side` must be finite and positive, with outer side greater than bore diameter. The exit center is at `source.at` (world origin by default). Requires `decay_source` with `nuclides` and excludes `particles`, `par_num` and non-null `par_cone`. Use `par_cone: null` to clear an inherited cone. |
| `activity` | none (optional) | $\text{Bq}$ | Decays per second of each nuclide; $^{90}\text{Sr}$ and $^{90}\text{Y}$ are in secular equilibrium, so each nuclide decays at this activity |

#### Keys for `toy_mip`

A `toy_mip` source may contain only the keys in the table below and the common keys.

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `landau_sampling` | none (required) | none | When `true`, each segment energy is sampled from the Landau distribution in Eq. (5); when `false`, the mean energy loss is used |
| `start` | `[l_x / 2, l_y / 2, 0.0]` | $\mu\text{m}$ | Track start point in device coordinates |
| `end` | `[l_x / 2, l_y / 2, l_z]` | $\mu\text{m}$ | Track end point in device coordinates |
| `position_range_um` | none (optional) | $\mu\text{m}$ | Uniform sampling ranges for the start transverse coordinates `{"x": [lo, hi], "y": [lo, hi]}`; both entries must be provided |
| `direction_sigma_mrad` | none (optional) | mrad | Gaussian sampling standard deviations for slopes $dx/dz$ and $dy/dz$, `{"x": sigma_x, "y": sigma_y}`; both entries must be provided |
| `packets` | $\lceil L / \texttt{maxstep} \rceil$ | segments | Number of deposition segments into which a track is sliced; must be a positive integer, and a `bool`, `None`, string, decimal, or integer less than `1` raises `ValueError` |

#### Built-in Radioactive Sources and Beams

| Component | Kind | Description |
| --- | --- | --- |
| `beam/electron`, `beam/muon`, `beam/pion`, `beam/proton` | `beam` | `e-`, `mu-`, `pi-`, `proton`, $1000\ \text{MeV}$ |
| `beam/proton_3GeV_spread` | `beam` | $3000\ \text{MeV}$ protons, `par_randx = par_randy = 728.6` $\mu\text{m}$ |
| `beam/proton_field` | `beam` | `200 MeV` protons, transverse aim half-widths `40498 × 161049 um` (`head_phantom`) |
| `beam/electron_5GeV_spread` | `beam` | `5000 MeV` electrons, transverse aim half-widths `390 × 390 um` ([`telescope`](../bench/telescope.md)) |
| `decay/Sr90` | `decay_source` | Equal chances of Sr-90 and Y-90 decay at an axial point at the copper bore entrance, 37 MBq per nuclide |
| `decay/Am241` | `decay_source` | Decays of $^{241}\text{Am}$ (`[95, 241]`) at rest at a point, what the decay emits directly going isotropically within $1^\circ$ of the axis, what Np-237 emits in de-exciting not held to the cone but isotropic over all directions; the $\alpha$ energies come from the Geant4 decay data (main lines $5.486$, $5.443$, $5.388\ \text{MeV}$) |
| `toy/MIP` | `toy_mip` | Default track, `landau_sampling = true` |
| `toy/MIP_pixel_edge`, `toy/MIP_pixel_edge_fast` | `toy_mip` | From $(600, 450, 0)$ to $(600, 450, 300)$ $\mu\text{m}$, `packets` equal to `50` and `5`, the latter without Landau sampling |
| `toy/MIP_strip_edge` | `toy_mip` | Start $x$ sampled uniformly in $[150, 270]$ $\mu\text{m}$, standard deviation of $dx/dz$ equal to $10$ mrad |
| `bunch` (`src/raser_app/bmos/components/source/`) | `beam` | Three $80\ \text{MeV}$ protons emitted simultaneously side by side (see [`bmos`](../apps/bmos.md)) |

### Lasers

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `description` | none (optional) | none | Laser model and parameter description |
| `tech` | none (required) | none | `"SPA"` (single-photon absorption) or `"TPA"` (two-photon absorption) |
| `direction` | none (required) | none | `"top"` (from $z = 0$ along $+z$), `"bottom"` (from $z = l_z$ along $-z$), or `"edge"` (from $x = 0$ along $+x$) |
| `refractionIndex` | none (required) | none | Refractive index $n$ of the device material at this wavelength |
| `wavelength` | none (required) | $\text{nm}$ | Laser wavelength |
| `alpha` | looked up via Eq. (7) for silicon, calculated via Eq. (7a) for silicon carbide | $\text{m}^{-1}$ | Finite, nonnegative absorption coefficient. `0` disables single-photon absorption |
| `beta_2` | none (required for `"TPA"`) | $\text{m/W}$ | Finite, nonnegative two-photon absorption coefficient. `0` disables two-photon absorption |
| `temporal_FWHM` | none (required) | $\text{s}$ | Positive, finite temporal full width at half maximum $\tau$ of the pulse |
| `pulse_energy` | none (required) | $\text{J}$ | Finite, nonnegative pulse energy $E_p$ |
| `spacial_FWHM` | none (required) | $\mu\text{m}$ | Spatial full width at half maximum of the beam spot at the focus |
| `l_Rayleigh` | computed by Eq. (9) | $\mu\text{m}$ | Rayleigh length inside the device |
| `central_time` | none (required) | $\text{s}$ | Central time of the pulse |
| `pairs_per_group` | none (required) | pairs | Upper bound on the number of pairs per carrier group |
| `groups` | none (required) | groups | Minimum number of groups created per absorption mechanism |
| `fx_rel`, `fy_rel`, `fz_rel` | none (required) | none | Relative coordinates of the focus, giving absolute position $(f_x l_x,\ f_y l_y,\ f_z l_z)$ |

#### Absorption Coefficient Table (`laser/absorption/<material>.txt`)

A whitespace-separated two-column text file with `#` comment lines: the first column is wavelength ($\text{nm}$) and the second column is the interband absorption coefficient at $300\ \text{K}$ ($\text{cm}^{-1}$), sorted in ascending order of wavelength. Only `Si.txt` is included in the library, covering $250$ to $1450\ \text{nm}$, taken from Ref. [7].

#### Built-in Lasers

| Component | `tech` | Description |
| --- | --- | --- |
| `LA01IR_top_Si`, `LA01IR_edge_Si` | `"SPA"` | $1064\ \text{nm}$, silicon, $\alpha$ looked up from table |
| `LA01R_top_Si`, `LA01R_bottom_Si` | `"SPA"` | $660\ \text{nm}$, silicon, $\alpha$ looked up from table |
| `PIL037_top_SiC`, `PIL037_edge_SiC` | `"SPA"` | $375\ \text{nm}$, silicon carbide, $\alpha$ calculated via Eq. (7a) ($9.05\ \text{cm}^{-1}$ at $300\ \text{K}$) |
| `TPA1550_top_Si`, `TPA1550_edge_Si` | `"TPA"` | $1550\ \text{nm}$, silicon, longer than the table upper limit, $\alpha = 0$, TPA groups only |

### `emission.h5` File Format

Each block requires all five scalar attributes and ten one-dimensional datasets below. Empty blocks keep zero-length columns. Reading and writing validate types, shapes, finiteness, counts, strictly increasing block-local `event`, positive `count`, nonnegative energy and time, positive `dz` and unit directions (absolute norm error at most $10^{-12}$).

#### File Attributes

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `decays` | `float64` | decays | Corresponding full-space decay count of this block (`float(EMISSION_BLOCK_DECAYS)`) |
| `generated_fraction` | `float64` | none | Full-space decay, always `1.0` |
| `emitted` | `int64` | decays | Number of decays with at least one non-neutrino particle crossing the exit plane $z = 0$ |
| `block` | `int64` | none | Block index of the emission distribution (`0, 1, ...`) |
| `seed` | `int64` | none | Random seed used to generate this emission block |

#### Datasets

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `event` | `(emitted,)`, `int64` | none | Event ID of each decay crossing the exit plane |
| `count` | `(emitted,)`, `int64` | particles | Number of non-neutrino particles crossing the exit plane $z = 0$ in that decay |
| `particle` | `(sum(count),)`, `int64` | none | Particle PDG code |
| `x`, `y` | `(sum(count),)`, `float64` | $\mu\text{m}$ | Transverse position where the particle crosses the exit plane $z = 0$ |
| `dx`, `dy`, `dz` | `(sum(count),)`, `float64` | none | Unit direction cosines at the exit plane |
| `ekin` | `(sum(count),)`, `float64` | $\text{MeV}$ | Kinetic energy of the particle at the exit plane |
| `t` | `(sum(count),)`, `float64` | $\text{s}$ | Global time when the particle reaches the exit plane |

### `deposit.h5` File Format

#### File Attributes

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `generated_events` | `int` | events | Number of events launched from the source |
| `recorded_events` | `int` | events | Number of events stored in the file |
| `seed` | `int64` (optional) | none | Plain positive integer seed of this `deposit` job (written when a job seed is set; event seeds are derived from it; omitted for plain single-event seed replay) |
| `generated_fraction` | `float` | none | Fraction of what the source emits that was generated (such as directions within the emission cone of a radioactive source; `1.0` for beams, toy MIPs, and lasers) |
| `emission_probability` | `float64` | none | Collimated replay only, from Eq. (24) |
| `dropped_primaries` | `int` | particles | Total number of primary particles dropped across all observers' `primary` methods (`0` without observers) |
| `vetoed_events` | `int` | events | Number of events that satisfy the recording condition and are vetoed by an observer's `event` method returning `False` (`0` without observers) |
| `edep_min.<slot>`, `edep_max.<slot>` | `float` | $\text{MeV}$ | Lower and upper bounds of the total deposited energy window in that slot's active layer (slot name `"Device"` for a single device); written only when given |
| `require` | `str` | none | Slot logical expression |
| `coincidence_window_ns` | `float` | $\text{ns}$ | Timing window; written only when given |

Supply exactly one finite factor. Direct `generated_fraction` accepts [0, 1] and replay `emission_probability` requires (0, 1]. Invalid values raise `ValueError` on construction, write or read. The recording probability is `recorded_events / generated_events` times this factor. Combining jobs requires a strictly positive factor for every job with generated events.

#### Datasets

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `event` | `(recorded_events,)`, `int64` | none | Event ID: Geant4 `eventID`, toy MIP generation index, or `0` for lasers |
| `event_seed` | `(recorded_events,)`, `int64` (optional) | none | Plain positive integer seed of the event (`event_seed(seed, event)` for job-seeded runs, or explicitly given for plain single-event replay; written when present on all events) |
| `count` | `(recorded_events,)`, `int64` | steps | Number of deposition steps in each event |
| `detector` | `(sum(count),)`, variable-length `str` | none | Name of the detector where the step occurs: `"Device"` for a single device, or the slot name for multiple devices |
| `x`, `y`, `z` | `(sum(count),)`, `float64` | $\mu\text{m}$ | Step midpoint in the device coordinates of its device |
| `t` | `(sum(count),)`, `float64` | $\text{s}$ | Time since primary particle creation; global time of the pre-step point for Geant4, `0.0` for toy MIP, `central_time` for lasers |
| `e` | `(sum(count),)`, `float64` | $\text{MeV}$ | Deposited energy; for lasers, pair count multiplied by ionization energy; `deposits_of_steps` and `write_deposits` reject non-finite values (`NaN`, `inf`, `-inf`) with `ValueError` (leaving any existing file untouched); `x`, `y`, `z`, `t`, and `pairs` must likewise be finite in `write_deposits` and `read_deposits` |
| `pairs` | `(sum(count),)`, `float64` | pairs | Number of electron-hole pairs, finite and not negative |
| `x_start`, `y_start`, `z_start` | `(sum(count),)`, `float64` (optional) | $\mu\text{m}$ | Step start point, written when present on all events; step end point is `2 * (x, y, z) - start` |
| `t_fwhm` | `(sum(count),)`, `float64` (optional) | $\text{s}$ | Gaussian FWHM broadening of generation time around `t`, written when present on all events (`laser_deposits`) |
| `track_id`, `parent_id`, `pdg` | `(sum(count),)`, `int64` (optional) | none | Geant4 track ID, parent track ID (`0` for primary tracks), and particle PDG code of each step, written when present on all events (populated automatically by Geant4 steps) |
| `primary_count` | `(recorded_events,)`, `int64` | particles | Primaries per recorded event, zero for missing primary truth |
| `primary_dx`, `primary_dy`, `primary_dz` | `(P,)`, `float64` | dimensionless | World direction cosines of each primary |
| `primary_track_id` | `(P,)`, `int64` (optional) | dimensionless | Primary track number, joined within the event to steps with matching `track_id` and `parent_id == 0` |

#### Primary directions and device slopes

Each `EventDeposits` can carry an integer `primary_count` and three direction lists of that length. Supply or omit all four together. The file flattens the three lists and the optional `primary_track_id` list in recorded event order. Prefix sums of `primary_count` delimit each event, with $P = \sum \texttt{primary\_count}$ independent of the step count. All events must have the same columns. For zero recorded events, `Deposits.primary_schema` preserves empty columns (`"tracked"` includes IDs, `"directions"` includes only counts and directions). Historical files, lasers and CFLM may omit all primary columns (`None`).

Counts must be nonnegative. IDs must be positive integers, unique within an event. Each direction must have three finite components with unit norm to an absolute tolerance of $10^{-9}$, or three `NaN` values for a directionless primary. Construction, reading and writing check these constraints. Incomplete columns, wrong types, shapes or lengths and invalid values raise `ValueError`.

At the end of each recorded event, Geant4 supplies initial directions and actual track IDs in vertex and particle launch order, including primaries that left no energy in the device. Beams retain all particles after observer filtering, as in `PrimaryStart`. Collimated replay retains every exit particle of the decay with direction $d_x\hat e_1 + d_y\hat e_2 + d_z\hat e_z$. A directly emitted nuclide at rest counts as one directionless primary. Each `toy_mip` track counts as one primary without an ID. A world ray provides its launch direction directly. A local single-slot track uses Eq. (18) to transform its unit direction before clipping to $M\hat d_{\rm dev}$.

`along_beam.project_primary(slot, direction, track_id=None)` applies $u=M^T\hat d_{\rm world}$ to a world unit direction, where $M$ is `slot.matrix`. The result contains `status`, `track_id`, `local_direction`, `slope_x`, `slope_y` and `forward`. For `ok`, the local direction is $u$, the slopes are $u_x/u_z$ and $u_y/u_z$, and forward means $u_z>0$. Three `NaN` components give `directionless`. For $|u_z|\le 10^{-12}$ the status is `grazing` and the local direction is retained. In both cases slopes and sense of travel are `None`. Other invalid directions raise `ValueError`.

`project_primaries(slot, event)` returns all projections for the event, `None` for missing columns and an empty tuple for zero count. `single_primary_slope(slot, event)` returns `(slope_x, slope_y, forward, local_direction)` only for one valid primary. Otherwise it raises `ValueError` with a reason of `missing`, `multi_primary`, `directionless` or `grazing`.

### Plots

| File | Writer | Content | Coordinate Units |
| --- | --- | --- | --- |
| `<picture>.png` | `simulate_deposits` (`picture` non-empty and `drawn > 0`, Geant4 sources only) | Geometry rendered by `TSG_OFFSCREEN` (`vis.mac`: volumes, axes, tracks colored by charge, and step points) together with the first `drawn` recorded events; written by the stage as `plots/g4_geometry.png` inside the `deposit` node | Geant4 coordinates |
| `<output>.png` | `static_draw.draw_layout` (`deposit --draw`) | Static layout diagram of setup and source: 3D oblique main view, equal-scale `y-z` side view and zoom, slots/objects/phantom/collimator/source position and direction arrow, legend and notes | `mm` |
| `<output>.png` | `view_geometry` (TSG drivers) | Geometry and tracks of generated events | Geant4 coordinates |
| `<output>` vector image | `view_geometry` (OGL drivers) | Same as above, `2000 × 2000`, white background | Geant4 coordinates |
| `pair_density_3d.png`, `.pdf` | `LaserInjection.draw_nocarrier3D` | 3D scatter plot of the volume density of electron-hole pairs (pairs per $\mu\text{m}^3$) on $50^3$ grid points, each holding the value at that point obtained by multiplying $dN/ds$ from Eqs. (10) and (11) by the transverse profile $\frac{k}{\pi w^2}\exp(-k r^2/w^2)$, points under $10\%$ of the highest value not drawn, the rest coloured by density with viridis and a colour bar `Pair density [μm⁻³]` so that only the beam is drawn; the ranges along the beam path and across it are those of `nocarrier2D`, both transverse directions reaching $2 w_{\max}$ on each side of the optical axis; axis titles `x [μm]`, `y [μm]`, `z [μm]`; canvas and format as in [Figures](../supports/figures.md) | $\mu\text{m}$ |
| `pair_density.png`, `.pdf` | `LaserInjection.draw_nocarrier2D` | Volume density of electron-hole pairs on the $y = f_y l_y$ $x$-$z$ plane (which passes through the optical axis for all three incidence directions), drawn as a 2D viridis map (zero density left blank, with a colour bar), evaluated directly on a $200 \times 200$ grid by multiplying $dN/ds$ from Eqs. (10) and (11) by the transverse profile $\frac{k}{\pi w^2}\exp(-k r^2/w^2)$, with color representing pairs per $\mu\text{m}^3$ (`Pair density [μm⁻³]`), axis titles `x [μm]`, `z [μm]`; canvas and format as in [Figures](../supports/figures.md); plotted along the beam path from the entrance face to where the cumulative pair count $M(s)$ reaches $0.99$ of its total over the whole path ($M(s)$ here without the factor $P_u P_v$), and transversely out to $2 w_{\max}$ on both sides of the optical axis ($w_{\max}$ is the maximum beam radius along this path segment, clipped at the device boundaries; where the $x$, $y$ or $z$ of the axis lies beside the device, the picture reaches $2 w_{\max}$ inwards from the nearest face in that direction; when $f_y l_y$ lies beside the device, the plane is the nearest face, $y = 0$ or $y = l_y$) | $\mu\text{m}$ |

`<picture>.png` and the `<output>.png` of a TSG driver are off-screen views with a white background. After the drawing macro `vis.mac`, the circle facets are set (`/vis/viewer/set/lineSegmentsPerCircle 36`); auxiliary edges stay off, since on a box with a hole they draw a fan of lines from the hole to the corners. Then the `world` box (already constructed invisible) is kept hidden, the viewing angle is set to $(70^\circ, 25^\circ)$, and the camera targets the centre of the axis-aligned bounds of every slot and object of `layout`: along $x$ and $y$ the bounds take `offset` plus or minus half of `side` (of a slot, `PlacedSlot.side` already holds the turned box of its tilts and `rotation_z`), and along $z$ the bounds run from `z` to `z + thickness` (of a slot, the start and the length of the turned box). The bounds hold only the slots and objects, so the empty beam gap from the source to the first slot stays outside the picture. With `world` invisible, Geant4's visible scene extent spans the apparatus bounds together with the origin axes; the zoom is `TARGET_FILL` times the visible scene sphere radius (`scene_radius_um`, capped at the world sphere radius $\sqrt{3}\,r_{\text{world}}$) divided by the radius of the apparatus sphere, clamped to `[MIN_ZOOM, MAX_ZOOM]`; with no slots and objects only the background, circle facets, and the angle are set, falling back to the whole scene. Under `gdml_import`, only the white background and circle facets are applied, and the viewpoint, zoom, and drawing style stay those of `vis.mac` (viewing angle $(150^\circ, 140^\circ)$, no extra zoom, Geant4 default full-scene framing). In the off-screen picture of a non-`gdml_import` setup, every Geant4 volume of every non-detector `objects` entry is drawn as a wireframe by `/vis/geometry/set/forceWireframe <volume name> 0 true` (each shell `<volume name>.shell<i>` of an `ellipsoids` object too), so that it hides neither the slots inside it nor the tracks that cross it; an object without a colour takes the steel blue `OBJECT_COLOUR`, while detector slots keep `slot.colour`. Only the off-screen commands set the wireframe, not the construction of the geometry, so an interactive window keeps the viewing angle, axes, and drawing style of `vis.mac`. The volume name of an object is the name of its Geant4 logical volume, given by `object_volume_name` both to the construction of the geometry and to the off-screen commands: every character of the object name other than a letter, a digit, `_`, `.`, `-` and `~` is written as `%XX` of its UTF-8 bytes, and an object named `all` is written `%61%6C%6C`; for example, the volume name of `Copper shield` is `Copper%20shield`. Geant4 commands split their parameters at spaces and read `all` as every logical volume, so an object whose name has a space or is `all` selects only itself; an object name of only those characters is its own volume name. Before the geometry is built, `geant4_volumes` lists every volume name Geant4 uses together with its owner: `world`, each slot, the metal layers of a slot `<slot name>:<layer name>`, the volume name of each object, and the inner shells `<volume name>.shell<k>` of an `ellipsoids` object (owned by that object). Two of them with the same name raise `ValueError` in both the construction of the geometry and the off-screen commands (`<the former> would be the Geant4 volume '<volume name>', which is also <the latter>; rename the object` or `rename the slot`), since otherwise the steps in one volume would count in the other of that name, or the object would be hidden with `world`. The off-screen wireframe commands set exactly the volumes of this list that belong to objects.

### Entry Points for Experiment Scripts

Experiment scripts interact only with RASER's own data (event ID, particle species, position, direction, energy, time, slot or object name, and deposited energy), without access to transport-engine objects or the ability to invoke transport-engine commands; physics lists, production cuts, step limits, and random numbers are not exposed in these entry points. Switching to a different transport engine requires no changes to experiment scripts.

`simulate_deposits` provides the optional keyword parameter `observers=None` (`write_simulated_deposits` accepts the same keyword parameter and forwards it):

#### `observers`

`observers` is a collection of objects, each of which may implement any subset of the following four methods (unimplemented methods are not called):

- **`primary(event, particles)`**: Called once per event after the event's primary particles are generated; `event` is the event ID and `particles` is a list of `(particle, x, y, z, dx, dy, dz, ekin, t)` tuples (respectively PDG code; world coordinates $x, y, z$ in $\mu\text{m}$; unit direction cosines $dx, dy, dz$; kinetic energy `ekin` in $\text{MeV}$; global time `t` in $\text{s}$). `primary` may only drop particles, never add or modify them: returning `None` launches the particles as generated; returning a list (which may be empty) launches only the remaining particles, and every item in the returned list must be one of the items passed into `particles` (otherwise `ValueError` is raised). When there are multiple observers, they are called sequentially in the order of `observers`, with each receiving the particle list left by the previous one.
- **`launched(event, particles)`**: Called once per event after all `primary` calls have finished, before the particles are sent to Geant4; `particles` is the list of particles actually launched, each item in the format of `primary`, whatever the order of the observers in `observers`; returns nothing.
- **`step(event, volume, e, x, y, z, t)`**: Called on every step taken inside an object or slot listed in the class attribute `watched`; `volume` is the name of the object or slot that the Geant4 volume of the step belongs to, its original name in the setup and not the encoded volume name (a step in an inner shell of an ellipsoid object counts for that object; a separate object named `head.shell1` counts only for itself), `e` is the energy deposited in this step ($\text{MeV}$), $(x, y, z)$ is the step position in world coordinates ($\mu\text{m}$), and `t` is the global time of the pre-step point ($\text{s}$); returns nothing. An observer specifies the names to watch via the class attribute `watched = ("pcb1", "ref", ...)`.
- **`event(event, energies, first_times)`**: Called once at the end of each event; `energies` and `first_times` are dictionaries mapping slot names to total active-layer deposited energy ($\text{MeV}$) and earliest deposit time ($\text{s}$). Returning `False` vetoes recording the event (even if it satisfies the recording conditions), while returning `None` or `True` leaves the outcome unchanged.

Whatever an observer records remains on the observer instance itself for the experiment script to retrieve after simulation. Two built-in observers are provided in the library (the command-line workflow passes no `observers` and does not instantiate either built-in observer; both are kept for direct use in scripts and tests):

| Class Name | Usage and Recorded Data |
| --- | --- |
| `WatchedEnergy(names)` | Records for each recorded event the total deposited energy ($\text{MeV}$) and earliest deposition time ($\text{s}$; only steps that deposit more than `0`, `nan` without such a step) in each object or slot listed in `names` |
| `PrimaryStart()` | Records through `launched`, for each recorded event, the launch state `(particle, x, y, z, dx, dy, dz, ekin, t)` of the primary particles actually sent to Geant4, the particles left after every `primary` drop |

Script usage: `watched = WatchedEnergy(["pcb1"]); starts = PrimaryStart(); write_simulated_deposits(..., observers=(watched, starts))`, then read `watched.energies`, `watched.first_times`, and `starts.starts` keyed by event ID after the run (each holds recorded events only).

The total number of particles dropped across all observers' `primary` methods and the number of events that satisfy the recording condition and are vetoed by `event` returning `False` are recorded in `Deposits` and in the `deposit.h5` attributes `dropped_primaries` and `vetoed_events` (both `0` when no observers are provided); `generated_events` still counts all generated events.

#### Validation and Errors

`ValueError` is raised in each of the following cases:

- If a `primary` observer returns a particle it never received, abort the run and raise `ValueError` (`observer returned a primary that it was not given`) after the Geant4 callback returns.
- A name in an observer's `watched` attribute is not an object or slot in the setup (`watched volume '<name>' is not in setup`);
- `observers` are given with a `toy_mip` source (`observers need a Geant4 source`);
- An observer has a `primary` or `launched` method and the source contains `nuclides`, with or without `collimator` (`observers with a primary or launched method need a source without nuclides`).

## References

- [1] U. Fano, “Ionization Yield of Radiations. II. The Fluctuations of the Number of Ions”, Phys. Rev. 72 (1947) 26, doi:10.1103/PhysRev.72.26
- [2] T. Shimaoka et al., “Fano factor evaluation of diamond detectors for alpha particles”, Phys. Status Solidi A 213 (2016) 2629, doi:10.1002/pssa.201600195
- [3] S. Agostinelli et al. (GEANT4 Collaboration), “GEANT4—a simulation toolkit”, Nucl. Instrum. Methods Phys. Res. A 506 (2003) 250, doi:10.1016/S0168-9002(03)01368-8
- [4] J. Allison et al., “Recent developments in Geant4”, Nucl. Instrum. Methods Phys. Res. A 835 (2016) 186, doi:10.1016/j.nima.2016.06.125
- [5] S. Hauf et al., “Radioactive Decays in Geant4”, IEEE Trans. Nucl. Sci. 60 (2013) 2966, doi:10.1109/TNS.2013.2270894
- [6] L. Landau, “On the energy loss of fast particles by ionization”, J. Phys. (USSR) 8 (1944) 201
- [7] M. A. Green, “Self-consistent optical parameters of intrinsic silicon at 300 K including temperature coefficients”, Sol. Energy Mater. Sol. Cells 92 (2008) 1305, doi:10.1016/j.solmat.2008.06.009
- [8] S. Navas et al. (Particle Data Group), “Review of Particle Physics”, Phys. Rev. D 110 (2024) 030001, doi:10.1103/PhysRevD.110.030001
- [9] K. Ramanathan, N. Kurinsky, “Ionization yield in silicon for eV-scale electron-recoil processes”, Phys. Rev. D 102 (2020) 063026, doi:10.1103/PhysRevD.102.063026
- [10] B. G. Lowe, “Measurements of Fano factors in silicon and germanium in the low-energy X-ray region”, Nucl. Instrum. Methods Phys. Res. A 399 (1997) 354, doi:10.1016/S0168-9002(97)00965-0
- [11] A. Gsponer et al., Nucl. Instrum. Methods Phys. Res. A 1064 (2024) 169412, doi:10.1016/j.nima.2024.169412
- [12] S. K. Chaudhuri, K. J. Zavalla, K. C. Mandal, Appl. Phys. Lett. 102 (2013) 031109, doi:10.1063/1.4776703
- [13] Ioffe Physico-Technical Institute, NSM Archive, Silicon Carbide (SiC) — Basic parameters, <https://www.ioffe.ru/SVA/NSM/Semicond/SiC/basic.html> (4H-SiC density 3.211 g/cm³ at 300 K, after Gomes de Mesquita (1967))
- [14] H. Bichsel, “Straggling in thin silicon detectors”, Rev. Mod. Phys. 60 (1988) 663, doi:10.1103/RevModPhys.60.663
- [15] R. W. Boyd, *Nonlinear Optics*, 3rd ed., Academic Press (2008)
- [16] P. Grivickas, V. Grivickas, J. Linnros, A. Galeckas, “Fundamental band edge absorption in nominally undoped and doped 4H-SiC”, J. Appl. Phys. 101 (2007) 123521, doi:10.1063/1.2749335
- [17] S. G. Sridhara, R. P. Devaty, W. J. Choyke, “Absorption coefficient of 4H silicon carbide from 3900 to 3250 Å”, J. Appl. Phys. 84 (1998) 2963, doi:10.1063/1.368403
