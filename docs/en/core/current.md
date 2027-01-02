# Carrier Drift and Induced Current (`core/current`)

`src/raser/core/current/` takes electron-hole pairs together with their creation coordinates and times from [energy deposition](deposit.md), and the electric field, doping, conductive flag, trapping rates, and weighting potential from [device field](field.md). This package simulates drift, diffusion, trapping, and avalanche multiplication of carrier clusters, computes the time-domain induced current and net induced charge on each readout electrode, and writes `current.h5` files (`current.<position>.h5` for multi-position experiments; it also provides interfaces for laser pulse convolution and diffusion-only collection in field-free pixels). The output current waveforms are passed to [electronics readout](readout.md), and net induced charges and initial pair counts are passed to [statistical analysis](analysis.md).

For multi-row strips `channel_names` orders channels by row then strip. The zero-based index is row times strips per row plus strip. Drift-time estimates sample the row midpoint and use the field depth. Total pairs include all deposits, while `sensitive_pairs` counts only pairs drifting within coverage. A deposit of exactly `0` pairs is neither split nor started as a cluster and takes no field lookups or random draws in the drift, but it stays in the total pairs and its creation time still sets the window; an event of only `0`-pair deposits is written as usual with an empty waveform. For multi-row strips, split a particle step at the section boundaries before testing conductivity within each covered segment. Pairs follow the segment lengths. Deposits outside coverage still count towards the event total. Drift or diffusion beyond the transverse or longitudinal limits of the starting row stops that cluster at the inside edge and preserves its induced charge up to that point. `carriers_without_field` counts two carriers per pair born outside coverage and the surviving carriers of clusters that exit during drift. Other deposits and subsequent events continue.

## Physics

### Drift

Under an electric field in a semiconductor, electrons and holes acquire a mean drift velocity collinear with the electric field: holes move along the field direction and electrons move opposite to it. In code, the mobility is evaluated from local electric field magnitude, temperature, and net doping concentration, giving the drift velocity:

$$\mathbf{v}(\mathbf{r}) = \pm \mu\bigl(T,\, N_{\text{eff}}(\mathbf{r}),\, E(\mathbf{r})\bigr)\,\mathbf{E}(\mathbf{r}) \tag{1}$$

where:

- $\mathbf{v}$: carrier drift velocity, $\text{cm/s}$ (multiplied by the conversion factor $10^4\ \mu\text{m/cm}$ when advancing position $\mathbf{r}$ [$\mu\text{m}$]);
- plus sign corresponds to holes, minus sign to electrons;
- $\mathbf{E}(\mathbf{r})$: electric field vector at position $\mathbf{r}=(x, y, z)$ ($\mu\text{m}$), $\text{V/cm}$, with magnitude $E = |\mathbf{E}|$;
- $T$: device temperature, $\text{K}$;
- $N_{\text{eff}}(\mathbf{r})$: effective net doping concentration at position $\mathbf{r}$, $\text{cm}^{-3}$;
- $\mu$: carrier mobility, $\text{cm}^2/(\text{V}\cdot\text{s})$.

Mobility is computed by `Material(material, mobility_model=mobility_model).cal_mobility`, the same formula as the field solve; see [model.md](model.md) for parameterizations. Mobility models are registered by name and selected via the optional key `mobility_model` in the device file; each material has a default model: `"Selberherr"` for Si, `"Das"` for SiC (4H-SiC), and `"Pernegger"` for Diamond. Drift (`drift_all`) and timeout estimation (`max_drift_time_of`) in `core/current` all use the device's selected mobility model (falling back to the material default when unset). Carrier drift transport in semiconductors is covered in Ref. [1].

### Diffusion

Carriers undergo random scattering through lattice thermal motion, spreading spatially by diffusion. Under non-degenerate conditions the diffusion coefficient is given by the Einstein relation, and the displacement along each coordinate axis over time interval $\Delta t$ follows a zero-mean Gaussian distribution:

$$D = \frac{\mu k_B T}{e} \tag{2}$$

$$\sigma = 10^{4}\sqrt{2 D \Delta t} \tag{3}$$

where:

- $D$: diffusion coefficient, $\text{cm}^2/\text{s}$;
- $\mu$: carrier mobility, $\text{cm}^2/(\text{V}\cdot\text{s})$ (at the current electric field for drift in a field; zero-field electron mobility $\mu_n(T, N_{\text{eff}}, 0)$ for field-free diffusion-only collection);
- $k_B/e$: ratio of the Boltzmann constant to the elementary charge, taken as the CODATA 2018 value $8.617333262\times 10^{-5}\ \text{eV/K}$ (numerically equal to $k_B/e$ in $\text{V/K}$);
- $T$: device temperature, $\text{K}$;
- $\Delta t$: time step, $\text{s}$;
- $\sigma$: standard deviation of the Gaussian random displacement along each coordinate axis in one step, $\mu\text{m}$ ($10^4$ is the $\mu\text{m/cm}$ conversion factor).

Limitation: in both field drift (`drift.py`) and field-free diffusion (`diffusion.py`), an entire carrier cluster receives a single random displacement as if it were one carrier, without expanding the internal spread of the cluster. The Einstein relation is from Ref. [2].

### Trapping

Deep-level defects in irradiated semiconductors trap free carriers during transport, causing the surviving number of carriers still contributing to signal induction in a cluster to decay exponentially. Integrating the local trapping rate along the drift trajectory $\mathbf{r}(t')$, the surviving carrier count at time $t$ is:

$$N(t) = N_0 \exp\!\left(-\int_{t_0}^{t} \Gamma\bigl(\mathbf{r}(t')\bigr)\,dt'\right) \tag{4}$$

where:

- $N(t)$: signed number of untrapped carriers remaining in the cluster at time $t$ ($\text{s}$) (dimensionless);
- $N_0$: initial signed carrier count at time $t_0$ ($\text{s}$) (dimensionless);
- $\Gamma(\mathbf{r})$: carrier trapping rate at position $\mathbf{r}$ ($\mu\text{m}$), $\text{s}^{-1}$, provided by `DevsimField.get_trap_e` (electrons) and `DevsimField.get_trap_h` (holes) in [field.md](field.md).

Trapping and lifetime decay are set by the following device keys, whose notation is given in [Keys Read from the Device File](#keys-read-from-the-device-file):

- When `enable_trapping` is true, carriers are trapped at the field's trapping rate $\Gamma$; when false, $\Gamma = 0$; the name of `irradiation_model` plays no part. When the key is absent the former rule holds: trapping occurs if `irradiation_model` is not `None`, and not otherwise.
- When `enable_lifetime_decay` is true, finite-lifetime decay is added, with the lifetime $\tau$ of electrons and holes taken from `electron_lifetime` and `hole_lifetime` ($\text{s}$); both keys must be written. The default is false.
- The `trapping_model` block gives `mode`, the trapping-rate scale, and the spatial variation; defaults are `"deterministic"`, scale $1$, and no spatial variation. The loader raises `ValueError` for the retired keys `electron_release_time` and `hole_release_time` both at the top level and inside `trapping_model`. See [device file loading](device.md#device-file-lookup-and-reading) for comment handling.

The total rate at which a carrier leaves free motion is

$$\Lambda(\mathbf{r}) = s\, f(\mathbf{r})\, \Gamma(\mathbf{r}) + \frac{1}{\tau}$$

where $s$ is the scale of that carrier in `trapping_rate_scale` (default $1$), $f(\mathbf{r})$ is the spatial-variation factor ($1$ when not enabled), and $1/\tau$ is included only when `enable_lifetime_decay` is true; the first term is $0$ when `enable_trapping` is false. The raw trapping rate read from the field, the scale $s$, and the spatial-variation factor $f(\mathbf{r})$ are each checked to be finite and $\ge 0$ before they multiply, raising `ValueError` otherwise. Scalars must be real numbers and time intervals are rejected, so a scale of $0$ does not hide a negative raw rate.

With `mode` `"deterministic"` (default), the surviving number is the mean, Eq. (4) with $\Lambda$ in place of $\Gamma$: $N(t) = N_0 \exp\!\left(-\int \Lambda\, dt'\right)$.

With `mode` `"stochastic"`, the cluster is sampled as $n = \max(\mathrm{round}(|N_0|), 1)$ carriers, each of charge $N_0 / n$. This mode models one-way trapping and finite-lifetime loss only (no release along the original untrapped trajectory): in each step of duration $\Delta t$, carriers in motion leave free motion via a binomial draw with probability $1 - e^{-\Lambda \Delta t}$ and do not return.

The step-average weight used for induced current is the mean of the numbers in motion at the start and end of the step times the charge of one carrier, whereas the end-of-step surviving count uses the number in motion at the end of the step times the charge of one carrier, matching the separation between step average and step end in the deterministic mode.

The spatial variation (`trapping_model.spatial_variation`, when `enabled` is true) writes $f$ as the product of an interface enhancement and a bulk variation:

$$f(\mathbf{r}) = \left[1 + (F - 1)\, e^{-d/\lambda}\right]_{d \le d_0} \cdot \exp\!\left(\sigma g_c - \frac{\sigma^2}{2}\right)$$

where $d = \min(z, l_z - z)$ is the distance to the two contacts ($\mu\text{m}$), $d_0$, $\lambda$, $F$ are `depth_um`, `profile_um`, `factor` of `interface` (one for electrons and one for holes; the first factor is $1$ for $d > d_0$), $\sigma$ is `lognormal_sigma`, and $g_c$ is the standard normal number of the cubic cell $c$ of side `cell_size_um`. $\exp(\sigma g - \sigma^2/2)$ has mean $1$ and leaves the mean trapping rate unchanged. $g_c$ is fixed within a cell, whichever cluster reaches it first.

All random numbers come from generators derived by the [seed tree](#seed-tree) below: the stochastic mode uses the subprocess tags `("trap", "electron")` and `("trap", "hole")`; the $g_c$ of a cell is the first Gaussian number of `derive_seed(spatial_seed, "trap_cell", spatial_variation.seed, i, j, k)`, with `spatial_seed` and `seed` as described there. The results repeat for the same job seed; after `seed_generators` seeds anew, all are drawn anew.

The spatial-variation and interface keys have no defaults in the code: when either option is enabled, all of its keys must be specified in the device file.

Deep-level defect trapping kinetics are from Ref. [3], and the effective trapping rate and exponential survival model in irradiated silicon detectors are from Ref. [4].

### Shockley-Ramo Induction

The instantaneous current induced on any readout electrode by a moving charge is given by the Shockley-Ramo theorem. The dimensionless electrostatic solution obtained by setting the target electrode to $1$, all other electrodes to $0$, and removing space charge is the electrode's weighting potential $\phi_w(\mathbf{r})$, with weighting electric field $\mathbf{E}_w = -\nabla \phi_w$; the instantaneous induced current and the charge induced over a step are:

$$i(t) = -q\,\mathbf{v}(t)\cdot\mathbf{E}_w\bigl(\mathbf{r}(t)\bigr) \tag{5}$$

$$\Delta Q = \int_{t_1}^{t_2} i(t)\,dt = q\,\bigl[\phi_w(\mathbf{r}_2) - \phi_w(\mathbf{r}_1)\bigr] \tag{6}$$

where:

- $i(t)$: instantaneous induced current on the electrode, $\text{A}$;
- $q = N e_0$: charge carried by the cluster, $\text{C}$ ($N$ is the signed carrier count, positive for holes and negative for electrons; elementary charge taken as the CODATA 2018 value $e_0 = 1.602176634\times 10^{-19}\ \text{C}$);
- $\mathbf{v}(t)$: carrier velocity, $\text{cm/s}$;
- $\mathbf{E}_w(\mathbf{r})$: weighting electric field, $\text{cm}^{-1}$;
- $\phi_w(\mathbf{r})$: dimensionless weighting potential (also written $U_w$ in code comments), returned by `DevsimField.get_w_p` and clamped to $[0, 1]$;
- $\Delta Q$: charge induced on that electrode while the cluster moves from $\mathbf{r}_1$ to $\mathbf{r}_2$ ($\mu\text{m}$) during $[t_1, t_2]$ ($\text{s}$), $\text{C}$.

The code uses the potential-difference form Eq. (6) to accumulate induced charge step by step. The Shockley-Ramo theorem is from Refs. [5, 6].

### Impact Ionization Multiplication

In high-field regions, carriers gain sufficient kinetic energy to create secondary electron-hole pairs by impact ionization. The carrier-count growth rate per unit path length along the drift direction is governed by the local impact ionization coefficient:

$$\frac{dN}{ds} = \alpha(E, T)\,N \tag{7}$$

where:

- $N$: carrier count (dimensionless);
- $s$: distance traveled by the carrier along the electric-field drift direction, $\text{cm}$ (position in $\mu\text{m}$ multiplied by $10^{-4}\ \text{cm}/\mu\text{m}$);
- $\alpha(E, T)$: impact ionization coefficient, $\text{cm}^{-1}$ ($\alpha_n$ for electrons, $\alpha_p$ for holes);
- $E$: local electric field magnitude, $\text{V/cm}$; $T$: device temperature, $\text{K}$.

For multi-dimensional fields (`local_path`), primary electrons and holes each contribute deterministic single-pass multiplication. One-dimensional planar devices (`planar_integral`) account for bidirectional ionization feedback of both electrons and holes. Taking the electron-exiting face of the run of one field sign that holds the peak field as origin $b$ (the run's smaller-depth end $z_0$ if $E_z > 0$ at peak field, its larger-depth end $z_M$ if $E_z < 0$) and depth coordinate $z \in [0, W]$ ($\text{cm}$, where $W$ is the depth span of that run) directed from $b$ toward its other end, the steady-state multiplication factor $M(z)$ and net added pair count (net gain) $G(z)$ for an electron-hole pair created at depth $z$ are:

$$K(z) = \exp\!\left(\int_{0}^{z} \bigl[\alpha_n(z') - \alpha_p(z')\bigr]\,dz'\right) \tag{8}$$

$$G(z) = M(z) - 1 = \frac{K(z)}{1 - \int_{0}^{W} \alpha_p(z')\,K(z')\,dz'} - 1 \tag{9}$$

where:

- $K(z)$: dimensionless depth factor;
- $\alpha_n(z'), \alpha_p(z')$: electron and hole impact ionization coefficients at depth $z'$, $\text{cm}^{-1}$;
- $\int_{0}^{W} \alpha_p(z')\,K(z')\,dz'$: breakdown integral (dimensionless, denoted $I_{\text{bd}}$); when $\ge 1$, the device undergoes avalanche breakdown;
- $M(z)$: total multiplication factor (dimensionless), and $G(z)$ is the number of extra secondary pairs per primary electron-hole pair (value returned by `planar_gain_at`).

In Eq. (9), $G(z)$ gives the net gain for an electron-hole pair created at any depth $z \in [0, W]$. At the two ends of a run of one sign, $G(z)$ evaluates to

$$G(b) = \frac{1}{1 - I_{\text{bd}}} - 1 = \frac{I_{\text{bd}}}{1 - I_{\text{bd}}}$$

at the electron-exiting face $b$ (corresponding to a hole crossing the whole run of one sign from $b$, non-zero when $\alpha_p > 0$), and $G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ at the other end of the run (corresponding to an electron crossing the run from that end, non-zero when $\alpha_n > 0$). The bulk's main multiplying carrier starts at the end of the run away from the gain layer, drifts into the layer and crosses it, and `planar_gain` returns its $G$ at that end; the other carrier starts at the end the layer lies at and crosses the layer, giving the $G$ at the other end of the run. Each corresponds to one of $G(b)$ and $G(\text{opposite})$, as listed in the table below.

For $E_z > 0$ electrons drift towards smaller $z$ and $b = z_0$; for $E_z < 0$ they drift towards larger $z$ and $b = z_M$, where $z_0$ and $z_M$ are the two ends of the run of one sign that holds the peak field. With the gain layer in the front half ($z_{m^*} + z_{m^*+1} \le z_0 + z_M$) or the back half of that run, the four combinations are ($z_{\text{gain}}$ is the gain-layer center depth, $z < z_{\text{gain}}$ is the side towards $z_0$):

| Peak field direction | Gain layer | Electron-exiting face $b$ | Bulk main carrier `planar_gain_carrier` and crossing direction | Other carrier from the face the layer lies at: crossing direction and net gain |
| --- | --- | --- | --- | --- |
| $E_z > 0$ | front half | $z_0$ | electrons ($-1$), from the bulk at $z > z_{\text{gain}}$ towards $-z$, $G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ | holes from $z_0$ towards $+z$, $G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ |
| $E_z > 0$ | back half | $z_0$ | holes ($+1$), from the bulk at $z < z_{\text{gain}}$ towards $+z$, $G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ | electrons from $z_M$ towards $-z$, $G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ |
| $E_z < 0$ | front half | $z_M$ | holes ($+1$), from the bulk at $z > z_{\text{gain}}$ towards $-z$, $G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ | electrons from $z_0$ towards $+z$, $G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ |
| $E_z < 0$ | back half | $z_M$ | electrons ($-1$), from the bulk at $z < z_{\text{gain}}$ towards $+z$, $G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ | holes from $z_M$ towards $-z$, $G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ |

The 1D steady-state two-carrier multiplication integral is from Ref. [7]. Impact ionization coefficients are supplied by `Material(material, avalanche_model=avalanche_model).cal_coefficient`, the same formula as the field solve (see [model.md](model.md) for formulas and parameters), supporting four models:

- `"vanOverstraeten"` (default for Si): van Overstraeten–de Man piecewise Chynoweth law [8] (extrapolated smoothly below $1.75\times 10^5\ \text{V/cm}$, cut to zero only for $E \le 10^3\ \text{V/cm}$ to avoid division by zero); the temperature factor $\gamma(T)$ is derived via $a, b \propto 1/\lambda$ from the optical-phonon mean-free-path relation of Crowell & Sze [12] ($\hbar\omega = 0.063\ \text{eV}$), see [model.md](model.md).
- `"Okuto"` (Si): Okuto–Crowell model, set to zero for fields not exceeding $1.0\times 10^4\ \text{V/cm}$ [9] (original fit covers $1\text{–}10\times 10^5\ \text{V/cm}$, smoothly extrapolated over $1.0\times 10^4\text{–}1.0\times 10^5\ \text{V/cm}$, see [model.md](model.md)).
- `"Hatakeyama"` (default for 4H-SiC): Hatakeyama anisotropic model evaluated at a $4^\circ$ off-axis angle from $\langle 0001\rangle$ toward $\langle 11\bar{2}0\rangle$, set to zero for fields not exceeding $10^4\ \text{V/cm}$ [10, 11]; the physical origin of the temperature factor introduced via the optical phonon energy $\hbar\omega = 0.19\ \text{eV}$ is given in [12], and the value is from [13] (given only for electrons in the original paper, while the code uses the same value for holes).
- `"Thornber"` (4H-SiC): the Thornber form with Konstantinov's 4H-SiC parameters, see Eq. (17) of [model.md](model.md).

## Algorithms

### Current within each independent electrode

With [device](device.md) `electrode_rc`, compute signed induced charge separately with each electrode's weighting potential. Split each primary or gain step at its midpoint in space before the usual time-bin overlap calculation, without new random draws. Summing sites in each bin recovers the electrode current.

Interpolate only in y along each strip, including both ends. Neighbouring strips already have their own weighting potentials. Inside a pad or pixel multiply linear x and y weights, assigning outer half cells to the nearest centre. A nonzero step whose midpoint is outside the target conductor raises `ValueError`, including induction from another pixel cell. A whole-electrode weighting potential cannot localize such current or recover cancelling local currents.

The existing `current.h5` format stores `<electrode>_rc<index>` in physical electrode order, from 0 to `segments` in increasing y, or `i * ny + j` on a grid. Strip charge plots sum the sites and use the physical transverse order. Recompute from deposits and seed when only summed currents remain.

### Seed Tree

A job sets its job seed with `seed_generators(seed)`, and `current_seed()` returns it (`None` before that). Seeds are 63-bit positive integers in $[1, 2^{63}-1]$ derived transparently with `numpy.random.SeedSequence`, no longer by hashing: integers are encoded with their sign and strings with their byte length, without ambiguity, as the entropy. The two levels are

$$\text{ev} = \texttt{event\_seed}(\text{slice\_seed},\ \text{event}), \qquad \text{sub} = \texttt{subprocess\_seed}(\text{ev},\ \text{tag}_1, \dots)$$

where `slice_seed` is the job seed and `event` the event number. Each subprocess builds an independent generator backed by a 64-bit `numpy.random.Generator` (PCG64) via `generator_for_seed(sub)` (requiring no PyROOT and free of 32-bit seed limits), so different subprocesses of one event do not affect each other, and the same subprocess of different events does not either; with `diffusion=False` no drift subprocess generator is built.

| Subprocess | Tags | Used by |
| --- | --- | --- |
| Native drift diffusion | `("drift", "electron")`, `("drift", "hole")` | the Gaussian step of `advance` |
| Gain drift diffusion | `("gain_drift", "electron")`, `("gain_drift", "hole")` | the Gaussian step of gain clusters |
| Stochastic trapping | `("trap", "electron")`, `("trap", "hole")` | trapping and lifetime draws of `_stochastic_survivors` (reached via `survivors_and_ends`; `stochastic_survivors` is kept for scripts) |
| Gain stochastic trapping | `("gain_trap", "electron")`, `("gain_trap", "hole")` | trapping draws of gain clusters |
| Diffusion alone | `("diffusion",)` | the 2D random walk of `collect_by_diffusion` |
| Spatial cell | `derive_seed(spatial_seed, "trap_cell", spatial_variation.seed, i, j, k)` | the first Gaussian number of a cell $g_c$ |

`write_induced_currents`, `write_laser_currents` (not called by the command line; kept for scripts and tests that compute currents without writing `deposit.h5`), and `write_laser_deposit_currents` take `seed` as the job seed `slice_seed` where given, and `current_seed()` otherwise, validating that `slice_seed` is a positive integer at most `2**63 - 1` before touching any existing output file; the file attribute `seed` and the dataset `event_seed` of `current.h5` record the integers actually used as plain `int64`. An advanced user who does not call `seed_generators` passes the `event_seed` of the file to `CalCurrent(..., seed=ev_seed)` to repeat that event bit for bit. Laser deposits are grouped in ascending width order: group 0 uses the event seed, group `k >= 1` uses `subprocess_seed(ev_seed, "width", k)`, and every group uses the job seed as `spatial_seed`; to reproduce a multi-width event, calculate each group with its seed and add the results. When `seed` is passed explicitly and `spatial_seed` is omitted, `spatial_seed` is fixed to that `seed` and never reads the process-global `current_seed()`; repeating an event with spatial variation needs `spatial_seed=the file attribute seed` explicitly.

### Built-in Constants

The table below lists all built-in physical constants and numerical step parameters in `drift.py`, `cal_current.py`, and `diffusion.py`. They are module constants with no corresponding keys in the device file; the step size is selected from the table by device dimension, the time window is set by the drift result (see the opening of "Induced Charge Binning"), and `max_drift_time` comes from a device-file key or an estimate (see step 1 of "Single-Step Advance and Stop Conditions"):

| Constant | 1D (or a 2D mesh in the device `mesh` section lying in the transverse $x$-$y$ plane, i.e. `mesh.plugin` is true) | 2D / 3D | Unit | Location and Meaning |
| --- | --- | --- | --- | --- |
| `t_bin` | `5e-12` | `10e-12` | $\text{s}$ | Output time step of current: induced-current time-bin width (file attribute `dt`) |
| `delta_t` | `2e-12` | `5e-12` | $\text{s}$ | Single-step carrier drift time step $\Delta t$ |
| `min_intensity` | `1` | `1` | $\text{V/cm}$ | Minimum electric-field threshold for stopping drift (`"low_field"`) |
| `max_drift_time` | from key or estimate | from key or estimate | $\text{s}$ | Upper cap on single-cluster drift duration (`"time_out"`), taken from `max_drift_time_ns` in the device file and estimated from the device when absent, see step 1 of "Single-Step Advance and Stop Conditions" |
| `depth_step` | `0.1` | `0.1` | $\mu\text{m}$ | Step along each depth line at which `drift.py` samples the field when it estimates `max_drift_time` |
| `margin` | `10` | `10` | dimensionless | Factor of the estimate of `max_drift_time` in `drift.py`, the $10$ of Eq. (13) |
| `PULSE_LEFT_OUT` | `1e-9` | `1e-9` | dimensionless | Share of the laser pulse that `cal_current.py` may leave beyond the reach of the convolution kernel |
| `kboltz` | `8.617333262e-5` | `8.617333262e-5` | $\text{eV/K}$ | CODATA 2018 Boltzmann constant for thermal diffusion in `drift.py` (numerically equal to $k_B/e$ [$\text{V/K}$]) |
| `e0` | `1.602176634e-19` | `1.602176634e-19` | $\text{C}$ | CODATA 2018 elementary charge for Shockley-Ramo induced charge in `drift.py` |
| `edge_sampling` | `0.05` | `0.05` | $\mu\text{m}$ | Default sampling spacing in `split_at_conductor_edges` for locating conductive boundaries |
| `edge_tolerance` | `1e-4` | `1e-4` | $\mu\text{m}$ | Default bisection tolerance in `split_at_conductor_edges` for locating conductive boundaries |
| `BOLTZMANN` | `8.617333262e-5` | `8.617333262e-5` | $\text{eV/K}$ | CODATA 2018 Boltzmann constant for diffusion-only collection in `diffusion.py` |
| `ELEMENTARY_CHARGE` | `1.602176634e-19` | `1.602176634e-19` | $\text{C}$ | CODATA 2018 elementary charge converting current and charge in `diffusion.py` |
| `ELECTRON_CHARGE` | `1.602176634e-19` | `1.602176634e-19` | $\text{C}$ | CODATA 2018 elementary charge converting collected charge to electron counts in `draw.py` |

### Time Window, Time Bins, and Initial Cluster Filtering

When an event enters `CalCurrent`, it initializes in the following steps:

1. **Select profile**: if the 2D mesh in the device `mesh` section lies in the transverse $x$-$y$ plane (i.e. `mesh.plugin` is true and `my_d.is_plugin()` returns `True`), use `t_bin[1]` and `delta_t[1]`; otherwise select the profile by `my_d.dimension`.
2. **The window is set after the drift**: no time window is set at this point. Once all clusters have drifted to a stop, $t_{\text{start}}$, $n_{\text{bin}}$, and $t_{\text{end}}$ are set by Eqs. (10) and (11) at the opening of "Induced Charge Binning".
3. **Determine readout electrode names**: `current_channels(my_d)` uses the names from `channel_names(my_d)` and expands them to position inputs for devices with `electrode_rc` (on a device with a `resistive_layer` the channels are the RC nodes, a different table from its [metal pads](device.md#physical-electrodes-and-outputs)). If `len(read_out_contact) == read_ele_num`, take each entry's `"name"`; if length is `1`, generate `"<name>1"` through `"<name><read_ele_num>"`; otherwise raise `ValueError`. For a single repeated electrode with a `"name"`, the names are not generated at construction but on the first read of `electrodes`, with the same result.
4. **Total pair count and spatial filtering**: sum all input `ionized_pairs` into `pairs`. Retain only deposition steps $(x, y, z, t)$ satisfying both:
   - inside the device bounds: $0 \le x \le l_x$, $0 \le y \le l_y$, $0 \le z \le l_z$;
   - inside the projection of the centered electrode array (`electrode_under` of the [device model](device.md#physical-electrodes-and-outputs)): for each of $x$ and $y$, let the left edge of the first electrode be $u_{\text{first}} = (l_u - N_u p_u)/2$ and electrode index $i_u = \lfloor (u - u_{\text{first}})/p_u \rfloor$ (with the far edge $u = u_{\text{first}} + N_u p_u$ assigned to $N_u - 1$), requiring $0 \le i_x < N_x$ and $0 \le i_y < N_y$. Deposits in the guard region outside the array projection count towards `pairs` and launch no drift.
5. **Sensitive pair count and drift launch**: among the retained deposition steps (and the sub-segments they are split into), sum the pairs satisfying `not my_f.get_conductive(x, y, z)` into `sensitive_pairs`. Create electron and hole clusters from the retained steps with `-n_pairs` and `+n_pairs`, drifting all electron clusters to completion one by one first, and then all hole clusters to completion one by one (fixing the random-stream draw order).

For particle steps straddling a conductive/depleted boundary, helper `split_at_conductor_edges(start, middle, pairs, conducts, spacing, tolerance)` reconstructs the step endpoint $\mathbf{r}_{\text{end}} = 2\mathbf{r}_{\text{mid}} - \mathbf{r}_{\text{start}}$, samples `conducts(x, y, z)` at spacing no larger than `spacing` (default `0.05` $\mu\text{m}$), bisects each adjacent sampling interval where the conductive state changes down to width $\le$ `tolerance` (default `1e-4` $\mu\text{m}$), splits the step into sub-segments, and allocates pairs proportionally to segment length at each sub-segment's midpoint. Limitation: conductive layers thinner than `spacing` may be missed by the initial sampling.

`CalCurrent` pairs `track_position` and `ionized_pairs` by position and raises `ValueError` when their lengths differ; before any geometry test, a position that is not four finite values $(x, y, z, t)$ raises `ValueError` (`not at a finite (x, y, z, t)`), and a pair count that is not a real number, such as a boolean, a complex number, an `np.timedelta64`, or `None`, or that is non-finite or negative, raises `ValueError` (`pairs must be finite and not negative`; a coordinate that is not a real number, such as `None`, likewise raises `not at a finite (x, y, z, t)`); once they pass, the coordinates and pair counts are converted to `float64` before they are summed, split, and negated as `-n_pairs` for the electron clusters, so an unsigned integer count cannot wrap around, so that a `NaN` coordinate is not filtered out like a point outside the device while its pairs still count in `pairs`; a finite position outside the device still counts in `pairs` and does not drift, by the geometric filtering below. `CalCurrent` accepts the optional keyword `step_starts`: a list as long as `track_position` whose entries are the start $(x, y, z)$ [$\mu\text{m}$] of each step or `None`. A length mismatch raises `ValueError`; a start other than `None` that is not three finite real numbers (a boolean, a complex number, an `np.timedelta64`, a `None` component, `NaN`, `inf`, or other than three components) also raises `ValueError` (`does not start at a finite (x, y, z)`), and a start that passes is converted to `float64` like the middle before splitting, so a start of lower precision cannot round the split points onto the edge; a step whose entry is `None` is kept as it is and its middle decides whether the whole step is conductive. When starts are given, `CalCurrent` calls `split_at_conductor_edges(start, (x, y, z), n_pairs, my_f.get_conductive)` for each step (each covered portion for multi-row strips) before filtering and clustering, each sub-segment keeping the creation time $t$ of its step; each part is filtered against the device bounds and the electrode-array projection on its own, and `sensitive_pairs` is summed at the sub-segment midpoints. `pairs` remains the total input pair count, and the parts of a step sum to its pair count. A zero-length step, whose start equals its middle, yields the single unchanged part with all its pairs and divides by nothing. `write_induced_currents` passes `list(zip(x_start, y_start, z_start))` per step when the event carries all of `x_start`, `y_start`, and `z_start`; an event with none of them passes `None`, and a partial set raises `ValueError` naming the missing column instead of falling back to the middle silently. Laser deposits start where they lie, so their zero-length steps are not split; `CalCurrentLaser` built directly passes no `step_starts`.

`deposits_in(record, detector)` keeps only the deposit steps whose `record.detector` equals the given name, and keeps the optional columns `pairs`, `x_start`, `y_start`, `z_start`, `t_fwhm`, `track_id`, `parent_id`, and `pdg` at the retained indices (a column that was `None` stays `None`) instead of dropping them silently. `write_induced_currents` first turns directly given `events` into a list, which the checks, the filtering, and the writing all share, so an iterator writes what a list of the same events writes, and an empty iterator raises `ValueError` as an empty list does; before `write_induced_currents` calls `deposits_in` for a `detector`, it calls `check_event` of `deposit/deposits.py` on every event (including directly given `events`), checking as `write_deposits` does the column lengths, that `x`, `y`, `z`, `t`, `e`, and `pairs` are finite and that `pairs` are not negative; a failure raises `ValueError` without writing `currents_path`, so the filtering cannot hide a column of the wrong length in the original event.

### Single-Step Advance and Stop Conditions

Starting from $(\mathbf{r}_0, t_0)$, a single cluster repeatedly calls `advance` inside the `drift` loop until `reason` is non-empty. Each step executes in the following strict order:

1. **Timeout check (`"time_out"`)**: `advance` first validates that `delta_t` is a positive finite number and `max_drift_time` is finite (raising `ValueError` otherwise), then computes the unified deadline $t_{\text{stop}} = t_0 + \text{max\_drift\_time}$ and remaining duration $t_{\text{stop}} - t$. If $t_{\text{stop}} - t \le 0$, stop immediately and record `reason = "time_out"`. `max_drift_time` ($\text{s}$) is given by the device-file key `max_drift_time_ns` ($\text{ns}$, converted by $10^{-9}$); the device file's value is used when given, and an estimate from the device is used when it is not. `ValueError` is raised when `max_drift_time_ns` is not a positive finite number: `"max_drift_time_ns of <det_name> must be a positive finite number in ns, not <value>"`. The estimate is $10$ times the larger of the drift times of electrons and holes across the whole thickness:

   $$T_c = \max_{(x,y)\in S} 10^{-4}\int_{\{z \in [0,\, l_z]\,:\ E(x,y,z) > E_{\min}\}} \frac{dz}{\mu_c\bigl(T,\, N_{\text{eff}}(x,y,z),\, E(x,y,z)\bigr)\,E(x,y,z)} \tag{12}$$

   $$T_{\text{est}} = 10\,\max(T_e,\, T_h) \tag{13}$$

   where $T_c$ ($\text{s}$) is the drift time of carrier $c$ (electrons $e$, holes $h$) across the whole thickness; the integral runs along the depth direction through the sampled lateral coordinates $(x,y)$ in the set $S$: a 1D device has only the device center $(l_x/2,\, l_y/2)$, a 2D device samples $x = l_x/4,\, l_x/2,\, 3l_x/4$, and a 3D device multiplies those by the same three positions in $y$ (at most $3\times3$ lines), taking the largest $T_c$ of the lines; $z$ ($\mu\text{m}$) from $0$ to $l_z$ and $10^{-4}$ the $\text{cm}/\mu\text{m}$ conversion factor; $E(x,y,z)$ is the field magnitude on that line ($\text{V/cm}$) and $N_{\text{eff}}(x,y,z)$ the local net doping ($\text{cm}^{-3}$); $E_{\min}$ is `min_intensity` in the table above, and only the part with $E(x,y,z) > E_{\min}$ is integrated, since below it the carrier stops anyway; $\mu_c$ ($\text{cm}^2/(\text{V}\cdot\text{s})$) is the mobility of that carrier under the device's mobility model, temperature, and local doping; $T_{\text{est}}$ ($\text{s}$) is the estimate. The factor $10$ covers diffusion, lateral path length, and the extra path of gain carriers. `ValueError` is raised when no sampled line has a point with $E(x,y,z) > E_{\min}$: `"<det_name> has no field above <min_intensity> V/cm along its depth at the bias <V> V: give max_drift_time_ns in the device file"`. The field caches estimates by mobility, temperature, and all three device dimensions. Events with the same material and mobility model share an estimate, and custom mobility uses object identity. A field that cannot store attributes recomputes the estimate. Each new estimate logs $T_e$, $T_h$, and the value used. Reloading the potential drops the old estimates.
2. **Conductive region check (`"collected"`)**: if `my_f.get_conductive(x, y, z)` is true, stop immediately and record `reason = "collected"`. What counts as conductive is classified by the field module at that bias: all nodes of the enclosing mesh element must be conductive, see [field.md](field.md).
3. **Missing field check (`"no_field"`)**: call `my_f.get_e_field(x, y, z)` to obtain $\mathbf{E} = (E_x, E_y, E_z)$ ($\text{V/cm}$). If `ValueError` is raised, stop immediately and record `reason = "no_field"`; if any component is non-finite (`NaN` or `Inf`), raise `ValueError`.
4. **Low field check (`"low_field"`)**: compute field magnitude $E = \sqrt{E_x^2 + E_y^2 + E_z^2}$. If $E \le \text{min\_intensity}$, stop immediately and record `reason = "low_field"`.
5. **Compute drift step**: clamp the effective step duration to $\Delta t_{\text{eff}} = \min(\Delta t,\, t_{\text{stop}} - t)$, read local doping $N_{\text{eff}} = \text{my\_f.get\_doping}(x, y, z)$ ($\text{cm}^{-3}$), call `mobility(T, N_eff, carriers, E)` for $\mu$ ($\text{cm}^2/(\text{V}\cdot\text{s})$), set polarity sign $s = +1$ (`carriers > 0`) or $-1$, and compute the drift displacement:
   $$\Delta \mathbf{r} = s\,\mu\,\mathbf{E}\,\Delta t_{\text{eff}} \times 10^4 \quad [\mu\text{m}]$$
6. **Add Gaussian thermal diffusion step**: if `diffusion=True`, compute per-axis standard deviation $\sigma$ ($\mu\text{m}$) from Eq. (3) using the same $\Delta t_{\text{eff}}$ and add three independent $\mathcal{N}(0, \sigma^2)$ samples for $x, y, z$ to $\Delta \mathbf{r}$, drawn from the generator of the subprocess `("drift", "electron")` or `("drift", "hole")`; without an event seed it falls back to `stream("drift")` (derived from the job seed if `seed_generators` was called, unseeded otherwise). If `diffusion=False`, no random number is queried. `diffusion` is a constructor argument of `CalCurrent` with no corresponding device-file key: `write_induced_currents` always uses the default `True`, and `write_laser_currents` and `write_laser_deposit_currents` always pass `False`.
7. **Clip on exiting a device face or reaching timeout (`"left_device"` / `"time_out"`)**: initialize the retained step fraction $f = 1.0$. For each axis $u \in \{x, y, z\}$ (device size $L_u$):
   - if $u + \Delta u < 0$, update $f \leftarrow \min(f, -u / \Delta u)$;
   - if $u + \Delta u > L_u$, update $f \leftarrow \min(f, (L_u - u) / \Delta u)$.

   If $f > 0$, compute the candidate next timestamp $t_{\text{next}}$ (taking $t_{\text{stop}}$ directly when $f = 1$ and the step was clamped to the remaining duration, otherwise $\min(t + f\,\Delta t_{\text{eff}},\, t_{\text{stop}})$); only when $t_{\text{next}} > t$ are $\mathbf{r} \leftarrow \mathbf{r} + f\,\Delta\mathbf{r}$ (recording the exact face coordinate $0$ or $L_u$ on each axis that determines the clipping fraction and clamping the other initially in-bounds coordinates to their axis ranges) and $t \leftarrow t_{\text{next}}$ updated and $(\mathbf{r}, t)$ appended to `path`, preventing non-increasing timestamps from floating-point rounding (if $f = 1$ and $t_{\text{next}} \le t$, stop immediately with `reason = "time_out"`). If $f < 1$, stop and record `reason = "left_device"`; otherwise, if the step was clamped to the remaining duration or $t \ge t_{\text{stop}}$, stop and record `reason = "time_out"`.

### Surviving Carrier Count under Trapping

`Trapping.from_device(my_d)` reads the trapping and lifetime settings. After drifting, `drift_all` computes survival along each path. Both modes reject negative or non-finite loss rates and timestamps that decrease or are non-finite.

If trapping is enabled on a field that holds no trapping rates (`has_trapping` is false, such as a TCAD import without trapping datasets), `ValueError` is raised immediately. Otherwise, the trapping rate $\Gamma_k$ is sampled at the start of the step, scaled for rate and spatial variation, and combined with any enabled lifetime loss to give $\Lambda_k$, held constant over the step. With $d_k = \Lambda_k(t_{k+1} - t_k)$, deterministic survival starts the step at $N_k = N_0\exp(-\sum_{j<k}d_j)$. The step-average weight and the end-of-step surviving count are

$$\bar{N}_k = N_k\,\frac{-\operatorname{expm1}(-d_k)}{d_k}\quad(N_k\text{ when }d_k = 0), \qquad N_{k+1} = N_k\,e^{-d_k}$$

At a planar gain crossing at step fraction $\eta$, deterministic mode uses $N_k e^{-\eta d_k}$. Stochastic mode draws the total loss for each step from a binomial distribution, averages the starting and ending counts for the step weight, and reuses that weight for planar gain at a crossing inside a step. A crossing at a trajectory node uses the count sampled at that node.

Induced current and local gain along the path use the step weights. By stop reason, `count_ends` tallies the number of clusters and the unsigned surviving counts at the end of the last step. This includes runs with lifetime decay alone. If a path takes no steps or both losses are disabled, it tallies the initial count.

### Induced Charge Binning

The time window is set and the bins are filled only after all clusters of an event (primary electrons, primary holes, and, when avalanche is enabled, gain electrons and gain holes) have drifted to a stop. The left edge of the first time bin $t_{\text{start}}$ ($\text{s}$) is the minimum $t_{\min}$ of the creation times $t_m$ of all input deposition steps of the event ($0.0$ if there are no inputs); the end of the window is set by the maximum $t_{\text{stop}}$ ($\text{s}$) of the stop times of all clusters ($t_{\text{start}}$ if there are no clusters). The bin count $n_{\text{bin}}$ (dimensionless) and the right edge of the window $t_{\text{end}}$ ($\text{s}$) are:

$$n_{\text{bin}} = \max\!\left(1,\ \left\lceil \frac{t_{\text{stop}} - t_{\text{start}}}{t_{\text{bin}}} \right\rceil\right) \tag{10}$$

$$t_{\text{end}} = t_{\text{start}} + n_{\text{bin}}\,t_{\text{bin}} \tag{11}$$

where $t_{\text{bin}}$ ($\text{s}$) is the time-bin width in the table above. The window runs from the earliest creation time to the stop of the last cluster and leaves no blank before or after: the baseline before the signal and the length over which the amplifier output falls back are added by [electronics readout](readout.md) itself. The same rule holds for 1D, 2D, and 3D. The window covers all stop times and no step is earlier than $t_{\min}$, so no induced charge falls into the overflow or underflow bin any more; both bins stay in the array with value zero. The number of time bins of an event is no longer fixed (each event in the file already has its own `count`), and a typical 2D or 3D file is one to two orders of magnitude smaller than before.

`CalCurrent.binned_sparse` allocates a floating-point array `bins` ($\text{A}$) of length $n_{\text{bin}} + 2$ for each electrode with nonzero induced charge in at least one step. Index `0` is the underflow bin ($t < t_{\text{start}}$), indices `1` through `n_bin` are the in-window bins, and index `n_bin + 1` is the overflow bin ($t \ge t_{\text{end}}$). `CalCurrent.binned` expands the result to a dense array of shape `(read_ele_num, n_bin + 2)`, filling other electrodes with zero. For each path with $\ge 2$ points:

1. **Identify electrodes and weighting-potential shifts (`electrodes_near`)**:
   - If `len(read_out_contact) != 1`, evaluate all readout electrodes with weighting-potential shift $(0, 0)$.
   - If `len(read_out_contact) == 1` (single repeated electrode), determine the starting electrode indices $(i_x, i_y)$ from $(x_0, y_0)$ and evaluate only neighboring electrodes $i \in [\max(i_x - s_x, 0),\, \min(i_x + s_x, N_x - 1)]$, $j \in [\max(i_y - s_y, 0),\, \min(i_y + s_y, N_y - 1)]$, where $s_x = \text{my\_f.cells\_either\_side}$ and $s_y = \text{read\_out\_contact}[0].\text{get}(\text{"y\_span"}, 0)$. Electrode index is $i \cdot N_y + j$, querying weighting potential `0` in the field with shift:
     $$\Delta x_{\text{off}} = x_{\text{first}} + (i - s_x)\,p_x + (u_x - r_x(u_x)), \qquad \Delta y_{\text{off}} = y_{\text{first}} + (j - s_y)\,p_y + (u_y - r_y(u_y))$$
     where $u_x = (s_x + \tfrac12)\,p_x$ is the centre, in the section, of the electrode the field holds and $r_x(u_x)$ the device coordinate the [placement](device.md#placement-of-a-field-section) of the field (`my_f.placement`) puts it at, and likewise along $y$; their difference makes the shift count from where that electrode is placed. In the default placement $r(u) = u$, and so it is along an axis the section does not have.
     Electrodes outside this neighborhood are neglected as zero. The neighborhood is fixed at the path's starting point using the same centered indexing as deposition filtering. When a path crosses a pixel boundary, the weighting-potential differences for these electrodes still use the entire path.
   - If the device has a `resistive_layer`, the readout electrodes are the RC nodes of the resistive layer, and the weighting potential is only that of the one planar electrode, the resistive layer (see "Weighting potential" in [field.md](field.md)), with shift $(0, 0)$. At each step the induced charge $\Delta Q_k$ on this planar electrode is computed as in step 2, and then divided among the RC nodes by the lateral position of the midpoint of the step, $\bigl(\tfrac{x_k + x_{k+1}}{2}, \tfrac{y_k + y_{k+1}}{2}\bigr)$: the $n$-th node receives $s_n\,\Delta Q_k$, where the share $s_n$ is the share that Eqs. (5)–(7) of [readout.md](readout.md) distribute linearly by the distance to the centers of the adjacent nodes, and the shares of all nodes sum to $\Delta Q_k$. If the midpoint lies outside the node array, `ValueError` is raised, giving the coordinates and the extent of the array.
2. **Compute per-step induced charge (`induced_charges`)**: for each target electrode, query $\phi_{w,k} = \text{my\_f.get\_w\_p}(x_k,\, y_k,\, z_k,\, e_{\text{field}},\, (\Delta x_{\text{off}}, \Delta y_{\text{off}}))$ along the path (the weighting potential of the electrode in the field at $(x_k - \Delta x_{\text{off}},\, y_k - \Delta y_{\text{off}},\, z_k)$; the last argument is left out when the shift is zero; for a point outside the valid range of the placement the field raises `OutsideSection`, see `DevsimField` in [field.md](field.md)) and compute step $k$'s induced charge $\Delta Q_k = N_k e_0 (\phi_{w,k+1} - \phi_{w,k})$ ($\text{C}$), where the weight is $\bar{N}_k$ if trapping or lifetime decay is enabled, and $N_0$ if both are disabled.
3. **Distribute across bins by time overlap (`spread_over_bins`)**: first require $t_{k+1} > t_k$ with finite endpoints (raising `ValueError` otherwise). Let bin width $\Delta t_{\text{bin}} = (t_{\text{end}} - t_{\text{start}}) / n_{\text{bin}}$ (equal to $t_{\text{bin}}$ by Eqs. (10) and (11)) and equivalent single-bin current $v_k = \Delta Q_k / t_{\text{bin}}$. Compute the range of logical bin indices covered by $[t_k, t_{k+1}]$: $m_{\text{first}} = \lfloor (t_k - t_{\text{start}}) / \Delta t_{\text{bin}} \rfloor$ to $m_{\text{last}} = \lfloor (t_{k+1} - t_{\text{start}}) / \Delta t_{\text{bin}} \rfloor$. For each $m \in [m_{\text{first}}, m_{\text{last}}]$:
   - overlap interval $[a_m, b_m] = \bigl[\max(t_k,\, t_{\text{start}} + m\,\Delta t_{\text{bin}}),\, \min(t_{k+1},\, t_{\text{start}} + (m + 1)\,\Delta t_{\text{bin}})\bigr]$;
   - time fraction $w_m = \max(b_m - a_m,\, 0) / (t_{k+1} - t_k)$;
   - accumulate $v_k w_m$ into the electrode's `bins[clamp(m + 1, 0, n_bin + 1)]`. The first and last overlapping bins receive only the charge corresponding to the actual overlap. Shares for $m < 0$ go to underflow bin `0`, and shares for $m \ge n_{\text{bin}}$ go to overflow bin `n_bin + 1`.
4. **Total current and net charge** follow `sparse_index`, the sorted union of the hole and electron electrode indices (including nonzero gain components when avalanche is enabled). In each bin the primary hole and electron currents are added first, followed by the sum of the two gain components. `sparse_current` holds the in-window bins in A and has shape `(len(sparse_index), n_bin)`. `sparse_charge` sums all bins, including underflow and overflow, and multiplies by $t_{\text{bin}}$. It has shape `(len(sparse_index),)` and is expressed in C. An empty event returns indices and charges of shape `(0,)` and waveforms of shape `(0, n_bin)`.

`CalCurrent` expands and caches each dense array on access to `current`, `hole_current`, `electron_current`, or `charge`; the gain arrays `gain_current.hole_bins` and `gain_current.electron_bins` are likewise expanded on their first read. The currents are held in these NumPy arrays only; no ROOT histogram is built.

### Avalanche Multiplication Algorithms

When `my_d.has_avalanche` is true, `CalCurrent` builds `CalCurrentGain`. `gain_algorithm(my_f)` selects the algorithm by the number of field axes: 1D fields (`len(my_f.axes) == 1`) use `"planar_integral"`, while multi-dimensional fields use `"local_path"` (which forces `keep_drift_paths = True`). Each algorithm generates starting positions and pair counts for gain electron-hole pairs, calls `drift_all` to drift them and `binned_sparse` to bin them only on the electrodes they touch (`gain_current.hole_bins_sparse` and `gain_current.electron_bins_sparse`, mapping electrode indices to arrays of length $n_{\text{bin}} + 2$), and merges the results into total current, `ends`, and `without_field`.

Limitation: `"local_path"` computes gain only once along primary carrier paths; gain clusters only drift and do not multiply further. In addition, when the time step is much smaller than the default with diffusion enabled, zero-clamping backward diffusive steps introduces a slight positive bias. Eq. (9) in `"planar_integral"` already includes mutual feedback between electrons and holes and does not have this limitation.

#### One-Dimensional Planar Integral (`planar_integral`)

1. **One-time profile integration (`DevsimField._integrate_planar_gain`, cached after first call)**:
   - Verifies `"z"` is in `my_f.axes`, raising `ValueError` otherwise. Extracts unique depth nodes $z_0 < z_1 < \dots < z_M$ ($\text{cm}$) of the potential mesh along the device centerline $(x, y) = (0.5 l_x, 0.5 l_y)$ and queries potential $U_m$ ($\text{V}$) at each node.
   - Takes a piecewise-constant electric field $E_m = -(U_{m+1} - U_m) / \Delta z_m$ ($\text{V/cm}$) on each interval $[z_m, z_{m+1}]$ ($\Delta z_m = z_{m+1} - z_m$) and calls `cal_coefficient(|E_m|, ±1, T)` to obtain $\alpha_{n,m}$ and $\alpha_{p,m}$ ($\text{cm}^{-1}$).
   - Finds the interval $m^*$ with largest $|E_m|$ and sets the gain-layer center depth to $z_{\text{gain}} = 0.5(z_{m^*} + z_{m^*+1})\times 10^4$ ($\mu\text{m}$). Uses $E_{m^*} > 0$ to determine whether electrons drift toward the run's smaller-depth end and $z_{m^*} + z_{m^*+1} \le z_{\text{seg},0} + z_{\text{seg},M}$ to determine whether the gain layer lies in the front half of the run of one sign that holds it ($z_{\text{seg},0}$ and $z_{\text{seg},M}$ are the run's two ends), yielding the polarity `planar_gain_carrier` of carriers drifting from the bulk into the gain layer (`-1` for electrons, `+1` for holes). When the whole column has zero field there is no run of one sign, and the polarity is judged from the two halves of the whole column.
   - Sets $r_m = \alpha_{n,m} - \alpha_{p,m}$. Where the field changes sign or passes through zero, the column is split into runs of one sign (step 9 of `DevsimField` in [field.md](field.md)); each run accumulates $\ln K(z_m) = \sum r_m \Delta z_m$ starting from its own electron-exiting face, and computes its breakdown integral analytically over the piecewise-constant intervals (the column takes the largest run):
     $$I_{\text{bd}} = \sum_{m=0}^{M-1} \alpha_{p,m}\,K_{\text{near},m} \cdot \begin{cases} \Delta z_m, & r_m = 0 \\ \dfrac{e^{r_m \Delta z_m} - 1}{r_m}, & r_m \ne 0 \end{cases}$$
     where $K_{\text{near},m}$ is the value of $K$ at the end of the interval closer to the electron-exiting face. Raises `ValueError` if $I_{\text{bd}} \ge 1$.
   - For any creation depth $z$ ($\mu\text{m}$), `planar_gain_at(my_d, z)` locates the interval of $z \times 10^{-4}$ via `np.searchsorted(nodes, depth, side="right") - 1` clamped to `[0, len(nodes) - 2]` (an exact interior boundary node therefore selects the interval on the larger-depth side), computes $\ln(1+G)$ at its two ends from the $K$ and $I_{\text{bd}}$ of the run the interval belongs to, interpolates linearly inside the interval, and returns net gain $G(z) = K(z) / (1 - I_{\text{bd}}) - 1$; a zero-field interval returns $0$. `planar_gain(my_d)` returns the in-run net gain at the end of the peak-field run away from the gain layer (using that run's own end value even when the adjacent interval across that boundary node has zero or opposite-sign field); when the whole column is one run that is a device face, and when the whole column has zero field it is $0$.
2. **Generating gain clusters (`_build_planar_gain_carriers`)**:
   - Takes the primary carrier system matching `planar_gain_carrier` as `source_system` and the opposite-polarity primary system as `other_system`.
   - On a trajectory with $\ge 2$ points, computes depth offsets relative to the gain layer $d_k = z_k - z_{\text{gain}}$ and uses `_first_planar_crossing` to distinguish three cases:
     - **born on the gain plane**: $d_0 = 0$ (on a path that moved at least one step), yielding $(k, \eta) = (0, 0)$;
     - **touch-and-rebound or stopping on the plane**: when $d_0 \ne 0$, touching $d_j = 0$ and returning to the same side ($d_{j-1} d_{r+1} > 0$) or stopping on the plane without reaching the opposite side is not a crossing, and scanning continues along subsequent steps;
     - **true side-to-side crossing**: a strict sign change within a step ($d_k d_{k+1} < 0$) gives $\eta = d_k / (d_k - d_{k+1})$; crossing through one or more zero nodes to the opposite side ($d_{j-1} d_{r+1} < 0$) yields the first plane-arrival node $(k, \eta) = (j - 1, 1)$.
   - For each primary electron-hole pair, evaluates both `source_system` and `other_system` and picks the earliest valid crossing in time $t_{\text{cross}}$ (breaking exact ties in favor of `source_system`), so each primary pair triggers multiplication at most once; pairs with no valid crossing on either polarity are skipped.
   - Linearly interpolates the crossing lateral position and time:
     $$(x_{\text{cross}}, y_{\text{cross}}, t_{\text{cross}}) = (x_k, y_k, t_k) + \eta\,(x_{k+1} - x_k,\, y_{k+1} - y_k,\, t_{k+1} - t_k)$$
     and evaluates the crossing carrier's surviving count $N_{\text{arr}}$ at that instant ($N_0$ when trapping and lifetime decay are inactive, `surviving_at` in deterministic mode, and in stochastic mode the sampled count at an exact node or the step's average weight for an interior crossing).
   - Computes secondary pair count $|N_{\text{arr}}| \cdot G(z_0)$ (where $z_0$ is the primary cluster's starting depth); skips zero-gain clusters when this value is $\le 0$, and otherwise spawns a pair of gain electron and hole clusters at $(x_{\text{cross}}, y_{\text{cross}}, z_{\text{gain}}, t_{\text{cross}})$.

#### Multi-Dimensional Local Path Integral (`local_path`)

Before multiplying, `my_f.check_breakdown(my_d)` is called: the breakdown integral column by column (step 10 of `DevsimField` in [field.md](field.md)); if any column reaches $\ge 1$, `ValueError` is raised and no signal is made. This runs at the start of `CalCurrent._run_current_calculation`, before any carrier drifts, so a broken-down device stops without drifting first; `CalCurrentGain` keeps the call as a guard when it is constructed directly, and the result is cached by material, avalanche model and temperature, so a repeated call hits the cache. The multiplication along the paths has no feedback from the other carrier and stays finite past breakdown, so breakdown is decided by this step.

1. Integrate each primary electron and hole path separately. The initial active carrier count before trapping is $N_{\text{act}} = |N_0|$. With trapping or lifetime decay, use the original drift step’s average surviving fraction $u_k = \bar N_k/N_0$. Otherwise $u_k = 1$.
2. A non-finite step duration $\Delta t$ raises `ValueError`, and $\Delta t \le 0$ is skipped. Split each remaining drift segment at grid boundaries. Use the triangles or tetrahedra of the potential interpolator on 2D or unstructured 3D meshes, respectively. Complete Cartesian 3D grids use Delaunay tetrahedra of the original potential nodes. In 2D cells and the Delaunay tetrahedra of Cartesian grids the potential is affine and the field $\mathbf E_j = -\nabla U_j$ is constant; on an unstructured 3D mesh $\mathbf E_j(s)$ is the continuous recovered nodal field, linear along the piece from its start $s=0$ to its end $s=1$, the same field as `get_e_field` and the breakdown integral (step 5 of [field.md](field.md)). Fields are in V/cm (a non-finite field raises `ValueError`). For periodic fields, split at the pitch boundaries first and map each piece into the solved mesh. Integrate the portions inside the mesh.
3. For displacement $\Delta\mathbf r_j$ in cm and carrier charge sign $q_c=\pm1$, a non-finite or negative $\alpha_c(|\mathbf E_j|, T)$ raises `ValueError`; otherwise the ionization exponent is (for a constant field, the integrand itself)
   $$\eta_j = \int_0^1\alpha_c(|\mathbf E_j(s)|, T)\,\max(0, q_c\,\Delta\mathbf r_j\cdot\mathbf E_j(s)/|\mathbf E_j(s)|)\,ds.$$
   A zero field gives zero. On an unstructured 3D mesh $q_c\,\Delta\mathbf r_j\cdot\mathbf E_j(s)$ is linear in $s$; the piece is cut at its zero and only the positive part is integrated, by 8-point Gauss–Legendre quadrature. Transverse diffusion gives zero projected displacement. On a complete forward crossing of a gain layer with a common field direction, smaller drift steps and transverse diffusion leave the integral unchanged; on an unstructured 3D mesh smaller steps only move the quadrature points, and the difference is the quadrature error, larger where the field strength on a piece crosses the switch field of a piecewise $\alpha_c$. Diffusion can change the integral when it changes the endpoint, introduces backward motion, or moves the trajectory into different field cells.
4. Each piece produces $u_k N_{\text{act}}\operatorname{expm1}(\eta_j)$ pairs. Growth of the same carrier species contributes to the subsequent pieces. Close the pending group and record its centroid whenever the accumulated pair count reaches `gain_pair_threshold` (default `0.05`), when crossing a multiplication-zone boundary (zero growth, or local $\alpha_c$ dropping or jumping by at least $10^3\times$ relative to the pending group's peak), or at the end of the path. Once the entire path finishes, if its total generated pairs are smaller than $10^{-6}|N_0|$, emit no secondary clusters (avoiding clusters for purely weak-field trajectories); otherwise fold any boundary/end tail smaller than $10^{-6}$ of the path total into an adjacent group to conserve total charge and emit all remaining groups at their own centroids. Each piece keeps only the part where $q_c\,\Delta\mathbf r_j\cdot\mathbf E_j(s)>0$ from step 3, mapped back by its start and end fractions to a space-time interval of the drift step; where that part stops short of the start or the end of the piece, the rest of the piece is zero growth and a zone boundary, and the pending group closes before or after it. Within one piece, place `local_gain_emit_slices` equal clusters along that space-time interval. If the growth spans several pieces, emit at the pair-weighted centroid of the midpoints of those intervals. Exceeding a positive `gain_max_carriers` (default `50000`) raises `ValueError`.

The gain log reports the number of additional electron–hole pairs produced by avalanche multiplication and the number of numerical clusters that carry them. To obtain the effective gain of an electrode relative to the primary charge, divide its absolute net induced charge by the primary pair count times the elementary charge.

### Laser Temporal Pulse Convolution

`CalCurrentLaser` convolves the time-domain induced currents calculated under instantaneous generation with the laser temporal pulse shape $P(t)$ ($\text{s}^{-1}$, normalized to $\int P(t)\,dt = 1$):

1. Calls parent class `CalCurrent` to drift, multiply, and bin the initial electron-hole pairs produced by laser injection `my_l` (`CalCurrentLaser` defaults to `diffusion=True`, while `write_laser_currents` explicitly passes `diffusion=False`). When the window is set, $t_{\text{start}}$ in Eq. (10) is replaced by $t_{\text{start}} - T_{\text{ker}}$ and $t_{\text{stop}}$ by $t_{\text{stop}} + T_{\text{ker}}$, where $T_{\text{ker}} = k_{\max} t_{\text{bin}}$ ($\text{s}$) is the reach of the convolution kernel and $k_{\max}$ is the smallest bin offset such that the weights $p_k$ of the next step beyond $k_{\max}$ bins, on both sides together, add up to less than $10^{-9}$ (`PULSE_LEFT_OUT`) of the pulse. The pulse is symmetric and the convolution spreads the current both earlier and later, so the window keeps $T_{\text{ker}}$ on each side and the convolved charge stays inside it.
2. Calls `pulse_in_bins(my_l.timePulse, my_l.temporal_FWHM, n_bin, bin_width)` to compute discrete pulse weights at integer bin offsets $k \in [-(n_{\text{bin}} - 1),\, n_{\text{bin}} - 1]$:
   - Choose per-bin midpoint sample count $S = \max\!\left(1,\, \lceil 20\,\Delta t_{\text{bin}} / \text{FWHM} \rceil\right)$ (sampling spacing at most $\text{FWHM}/20$);
   - Integrate by the midpoint rectangle rule:
     $$p_k = \frac{\Delta t_{\text{bin}}}{S} \sum_{s=0}^{S-1} P\!\left(\left(k + \frac{s + 0.5}{S} - 0.5\right)\Delta t_{\text{bin}}\right)$$
3. Correlate the in-window part of each sparse row (primary holes, primary electrons, the total `sparse_current`, and the gain hole and gain electron rows when avalanche is enabled) along time with the weights $p_k$ centred on offset $k = 0$, through `scipy.ndimage.correlate1d(row, p, mode="constant")`; the result equals right-multiplication by the $n_{\text{bin}} \times n_{\text{bin}}$ matrix $M_{a,b} = p_{a - b}$ without building it, so memory grows linearly with $n_{\text{bin}}$, and rows that are zero throughout the window are skipped; the dense `current`, `hole_current`, `electron_current` and the gain `hole_bins`, `electron_bins` are all expanded from the convolved rows and agree with them:
   $$I^{\text{conv}}_{e, b} = \sum_{a=0}^{n_{\text{bin}}-1} I_{e, a}\,p_{a - b}$$
4. `sparse_charge` and `charge` are unchanged: the kernel sums to 1 within the order of `PULSE_LEFT_OUT`, so the convolved bins summed and multiplied by $t_{\text{bin}}$ still equal it.

`write_laser_deposit_currents(deposits_path, currents_path, my_d, my_f, plot_path=None, *, seed=None)` computes the currents of a laser deposit file (see [energy deposition](deposit.md)) and writes them as event `0` of `currents_path`:

`seed` is the job seed; when omitted it is taken from `current_seed()`. Event 0 uses `event_seed(seed, 0)`; sorted by width, group 0 uses the event seed and group `k >= 1` uses `subprocess_seed(ev_seed, "width", k)`, while every group uses the job seed as `spatial_seed`. When seeded, the file records the `seed` attribute and `event_seed` dataset. Given a `LaserInjection`, `write_laser_currents` takes event `0` of its `deposits()` and likewise drifts, convolves and adds it by width and writes it through steps 2–4 below, bit for bit equal under the same seed to writing `deposit.h5` first and calling this function; a pulse that makes no pairs in the device raises `ValueError` without touching the target file; any other pulse object must carry the pairs `ionized_pairs`, the positions `track_position`, the pulse function `timePulse`, and the width `temporal_FWHM`, is still convolved at its one width, and needs no PyROOT when nothing is drawn (`deposit/laser.py` imports ROOT only to draw the deposits).

1. **Check the input**: before any drift, the datasets are checked as stored in the file. `event` and `count` are each a one-dimensional column of one integer (not boolean, not floating point), `0` and a positive $n$; `detector` and `x`, `y`, `z`, `t`, `e`, `pairs`, `t_fwhm` are one-dimensional columns of exactly $n$ values, the last seven finite real numbers (not boolean, not strings), `pairs` not negative and `t_fwhm` (s) positive. An unreadable file, a missing column, a wrong event number (such as `42` or `0.5`), several events or an empty event, a column too long or too short, or a NaN or Inf raises `ValueError` with the file path, the column, and the reason, before any drift and without touching the target file. A column that is an HDF5 group raises `<column> is not a dataset`, and a link to a missing object counts as a missing column. Once these checks pass, the file is read again as any deposit file with `read_deposits`: a missing header attribute such as `generated_events` or `require`, or a `detector` that is not a string column or not valid UTF-8, also raises `ValueError` with the file path before any drift.
2. **Convolve by width**: deposits with the same `t_fwhm` form a group; each group goes through `CalCurrentLaser` (`diffusion=False`) with the Gaussian pulse `gaussian_pulse(t_fwhm)` of that group's width. With one-photon groups of width $\tau$ and two-photon groups of $\tau/\sqrt{2}$, each group uses its own width, not the nominal width of the laser component. The groups are built with `keep_drift_paths=False` and keep no drift paths (the `"local_path"` gain still forces them). `gain_max_carriers` of the `"local_path"` gain holds for the whole event: each group counts on from the clusters the groups before it made, and going over raises the same `ValueError` as one group does, without writing the target file.
3. **Add**: the window starts of the groups differ by whole numbers of $t_{\text{bin}}$ (if they do not, i.e. the groups are created a fraction of a bin apart, `ValueError` is raised); with the earliest start as `t0`, the rows of the groups are merged by electrode index on one time axis and added, and the net charges, `pairs`, `sensitive_pairs`, and `carriers_without_field` of the groups are summed.
4. **Write**: the event is written in a temporary folder of this run alone, made beside `currents_path`; when `plot_path` is given it is then drawn into another empty temporary folder inside `plot_path` (ROOT may only print an error when it fails to save a picture, without raising), every picture `draw_currents` returns is checked to have its PNG, PDF, and ROOT files present and not empty, no same-name target in `plot_path` may be a folder or other non-file, and only then are the pictures moved into `plot_path`; a missing output raises `OSError` (`<name> was not drawn`), a conflicting target raises `IsADirectoryError` (`<path> is not a file to replace`), a failed move raises as usual, and the drawing folder is removed either way. Only once all of this succeeds does the written file replace `currents_path`. If either fails the folder is removed, an existing target file is left unchanged and a missing one stays missing; files an earlier run left beside it are never appended to.

### Diffusion-Only Collection

The current command-line chain does not call `collect_by_diffusion` (or its helper `time_bin`); this section documents interfaces kept for direct use in scripts and tests. `collect_by_diffusion(my_d, pairs, positions, window, step, *, seed=None, rng=None)` (`diffusion.py`) simulates pure diffusion collection of electrons in low-bias, field-free pixel sensors:

1. **Validation and geometry precomputation**: requires `my_d.is_pixel` to be true and `e_width_x`, `e_width_y` ($\mu\text{m}$) to be defined on the device. Computes intra-pixel margins `low_x = (p_x - e_width_x)/2`, `low_y = (p_y - e_width_y)/2`, and the centered pixel-array origin `first_x = (l_x - x_ele_num * p_x)/2`, `first_y = (l_y - y_ele_num * p_y)/2`.
2. **Zero-field mobility and step standard deviation**: takes effective doping $N_{\text{eff}} = \text{Donors} - \text{Acceptors}$ ($\text{cm}^{-3}$), calls `Material(material, mobility_model=mobility_model).cal_mobility(T, N_eff, -1, 0)` for zero-field electron mobility $\mu_n(0)$, and computes the Gaussian displacement standard deviation $\sigma$ ($\mu\text{m}$) for time step `step` ($\text{s}$) using Eq. (3).
3. **Time binning**: sets step cap $K = \text{round}(\text{window} / \text{step})$, first-bin left edge $t_0 = \min_m t_m$, and latest creation time $t_{\max} = \max_m t_m$ ($0.0$ if no deposits). Helper `time_bin(t, t0, step)` computes $k = \lfloor q \rfloor$ for $q = (t - t_0)/\text{step}$, adding $1$ when $q - k > 1 - 10^{-9}$ to eliminate floating-point boundary error at integer steps. Total bin count is $n_{\text{bin}} = \text{time\_bin}(t_{\max}, t_0, \text{step}) + K + 1$.
4. **2D random walk**: draws random numbers using `rng` when provided, else an independent generator seeded with `subprocess_seed(seed, "diffusion")` when `seed` is provided, else `stream("diffusion")` (derived from the job seed if `seed_generators` was called, unseeded otherwise), and iterates over each deposit cluster $(x, y, z, t, n_{\text{pairs}})$ satisfying $0 \le z \le l_z$, with starting bin $k_0 = \text{time\_bin}(t, t_0, \text{step})$, looping $k = 0, 1, \dots, K$:
   - if $0 < x < l_x$ and $0 < y < l_y$ does not hold, the cluster exits through a side face and terminates;
   - compute pixel indices $i = \lfloor (x - \text{first\_x}) / p_x \rfloor$, $j = \lfloor (y - \text{first\_y}) / p_y \rfloor$ and check whether the position falls strictly inside the pixel's central rectangular collection zone ($\text{low\_x} < x - \text{first\_x} - i p_x < p_x - \text{low\_x}$, similarly in $y$, with $0 \le i < N_x$ and $0 \le j < N_y$); on hit, add $n_{\text{pairs}}$ to bin $k_0 + k$ of pixel $i N_y + j$ and terminate;
   - otherwise update $x \leftarrow x + \mathcal{N}(0, \sigma^2)$, $y \leftarrow y + \mathcal{N}(0, \sigma^2)$.
5. **Return current and net charge**: net pixel charge `charge = -e * electrons.sum(axis=1)` ($\text{C}$) and mean bin current `current = -e * electrons / step` ($\text{A}$), negative for electrons.

Limitation: this model omits junction electric fields and drift, $z$-direction motion, carrier recombination, and hole contributions, and does not compute current induced prior to arrival at the collection zone—currents are derived solely from charge arriving in each time bin.

## Software Implementation

### Module and Function Responsibilities

- `drift.py`: implements single-cluster transport and per-step physics. `advance` performs one step advance and stop checks, and `drift` loops a cluster until stopped (the command-line workflow calls `advance` per cluster via `CalCurrent`; `drift` is kept for scripts and tests); `induced_charges` computes Shockley-Ramo induced charges per step on a specified electrode; `surviving` returns only the step-average surviving carrier count (the command-line workflow uses `surviving_and_ends` and `surviving_at`; `surviving` is kept for scripts and tests), `surviving_and_ends` returns `(step_average, step_end)`, and `surviving_at` evaluates deterministic survival at a point within a step, handing over to `trapping.py`.
- `trapping.py`: `Trapping` reads the trapping and lifetime-decay settings of the device; `survivors_and_ends` returns `(step_average, step_end)` (dispatching to internal `_stochastic_survivors` in stochastic mode), `survivors` returns only the step-average surviving count, `survivors_at` evaluates deterministic survival at a point within a step, `stochastic_survivors` returns only the step-average surviving count from random sampling (the command-line workflow dispatches via `survivors_and_ends`; `survivors` and `stochastic_survivors` are not called by the command line and are kept for scripts and tests), and `spatial_factor` gives the spatial-variation factor.
- `cal_current.py`: implements event-level transport orchestration, binning, avalanche multiplication, laser convolution, and batch output. `CalCurrent` handles time-window setup, spatial filtering, carrier drift, and binning; `CalCurrentGain` subclasses `CalCurrent` to execute `"planar_integral"` or `"local_path"` multiplication selected by `gain_algorithm`; `CalCurrentLaser` performs laser pulse convolution using `pulse_in_bins`; `spread_over_bins`, `electrode_names`, `split_at_conductor_edges`, `deposits_in`, and `log_ends` are helper functions; `write_induced_currents`, `write_laser_currents`, and `write_laser_deposit_currents` write event results to HDF5 files and trigger plotting (the command-line TCT workflow uses `write_laser_deposit_currents`; `write_laser_currents` is kept for scripts and tests that compute currents without writing `deposit.h5`); `write_induced_currents` builds each event's `CalCurrent`, keeps drift paths only for events it draws (the `"local_path"` gain forces them), and writes the sparse rows through `CurrentsWriter.append_sparse` (with `detector` and no event depositing in it, the file is still written with its electrodes and `dt` and no event, without reading `my_f`, so that `digitizer` can fill the position with pure-noise windows) without expanding all-electrode arrays for the writing; with `plots > 0` the current waveforms and the pixel charge map are also drawn straight from the sparse rows by `sparse_index` (`draw_currents` takes `electrode_indices` and `n_electrodes`), pixel for pixel the pictures of the all-electrode arrays, and only the strip charge plot still expands every strip. The events are first written in a temporary folder beside the target, which replaces `currents_path` only once every event is written and drawn; if one fails, an existing target file is left unchanged.
- `diffusion.py`: provides `time_bin` and `collect_by_diffusion` for 2D diffusion-only collection in field-free pixel sensors (not called by the current command-line chain; kept as script and test interfaces).
- `currents.py` handles per-event appends to `current.h5` and provides full-electrode, sparse, and time-bin width readers.
- `drift_steps.py`: the optional step-by-step drift record `drift_steps.h5`. `DriftStepsWriter` appends event by event, `drift_steps_path` gives its path from that of `current.h5`, `loss_kind` gives the attribute `loss` from the trapping settings of the device, `read_drift_steps` reads it back, and `step_losses` gives the carriers lost in each step and the step middles.
- `draw.py` and `draw_drift_path.py`: use matplotlib, with the style and saving of [Figures (`supports/figures`)](../supports/figures.md), to plot induced-current waveforms (`draw_currents`), strip/pixel collected charge (`charge_collection_strip`, `charge_collection_pixel`), and 3D/$x$-$z$ drift paths (`draw_drift_path`).

### Core Data Structures

- `Cluster` (`drift.py`): represents a single drifting carrier cluster, holding signed carrier count `carriers`, current coordinates `position` ($\mu\text{m}$), current time `t` ($\text{s}$), start time `start` ($\text{s}$), trajectory point list `path`, and stop reason `reason` (`None` while drifting), constructed via `Cluster.starting(x, y, z, t, carriers)`.
- `Drifted` (`drift.py`): stores initial signed counts (`carriers`), trajectories (`paths`), stop reasons (`reasons`), and per-step signed average survival weights (`remaining`). When trapping or lifetime decay is active, `end_remaining` stores each cluster's signed count at its stop. Setting `keep_drift_paths=False` releases the paths and step weights while retaining the stop tallies.
- `EventCurrents` (`currents.py`) holds an event ID `event`, first bin's left edge `t0` ($\text{s}$), time-domain current matrix `current` (shape `(electrodes, bins)`, $\text{A}$), net electrode charges `charge` (shape `(electrodes,)`, $\text{C}$), initial pair count `pairs`, and optional drift fields `sensitive_pairs`, `carriers_without_field`, `carriers_low_field`, `carriers_born`, and the plain integer seed of the event `event_seed`. `read_currents` returns `Currents(electrodes, dt, events, seed)` for the entire file, `seed` being the job seed.

## Interface

See [../stages/current.md](../stages/current.md) for commands and `current` section settings, and [field.md](field.md) for bias, irradiation fluence, and 3D interpolation settings used to construct `DevsimField`.

### Keys Read from the Device File

Users can configure only the keys listed in the table below; the mobility model is selected by name in the device file (see [model.md](model.md)). All other parameters on this page (step sizes, diffusion switch) are hardcoded.

| Key or Derived Attribute | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `default_dimension`, `field_dimension` | see [device.md](device.md) | None | Maps to `dimension`, which together with the truthiness of `mesh.plugin` (indicating a transverse $x$-$y$ plane for a 2D mesh) selects the time-bin width (`t_bin`) and drift time step (`delta_t`) |
| `l_x`, `l_y`, `l_z` | None (required) | $\mu\text{m}$ | Device bounds $[0, l_x] \times [0, l_y] \times [0, l_z]$ |
| `electrode_rc` | Optional | µm and counts | Distribute step charges by `y_um` and `segments`, or `grid`, from the [device](device.md) |
| `electrodes`, `p_x`, `p_y`, `x_ele_num`, `y_ele_num`, `read_ele_num` | see [device.md](device.md) | $\mu\text{m}$ / count | Layout, pitch, and counts of the centered readout electrode array; `electrodes` (`"strip"`/`"pixel"`) also determines the charge-collection plot type, and `"pixel"` is required for `collect_by_diffusion` |
| `read_out_contact` | None (required) | None | List of readout electrode dicts, each containing `"name"`; for a single repeated electrode, optional `"y_span"` (default `0`) sets neighbor span along `y` (`x` span comes from `cells_either_side` of the field object) |
| `det_name`, `det_model` | `det_name` defaults to filename stem; `det_model` has no default (required for plotting) | None | Device name (used in error messages) and model identifier (used in `<det_model>_drift_path` filenames) |
| `max_drift_time_ns` | None (estimated from the device when absent, see step 1 of [Single-Step Advance and Stop Conditions](#single-step-advance-and-stop-conditions)) | $\text{ns}$ | Maximum drift duration of a single cluster, a positive finite number |
| `material`, `temperature` | None (required) | None, $\text{K}$ | Material name (passed to `Material` in [model.md](model.md)) and device temperature $T$ |
| `defect.irradiation_model` | `None` if no `defect` block | None | Maps to `irradiation_model`; without `enable_trapping`, carrier trapping is enabled when non-`None` |
| `enable_trapping` | Whether `irradiation_model` is non-`None`, when absent | None | When true, carriers are trapped at the field's trapping rate; once written, independent of `irradiation_model` |
| `enable_lifetime_decay` | `False` | None | When true, adds finite-lifetime decay; `electron_lifetime` and `hole_lifetime` must also be written |
| `electron_lifetime`, `hole_lifetime` | None (required when `enable_lifetime_decay` is true) | $\text{s}$ | Lifetime $\tau$ of electrons and holes, above $0$ |
| `trapping_model.mode` | `"deterministic"` | None | `"deterministic"` is the exponential-decay mean, `"stochastic"` is per-carrier one-way random trapping and finite-lifetime loss (no release along the original untrapped trajectory) |
| `trapping_model.trapping_rate_scale.electron`, `.hole` | `1` | None | Scale $s$ of the field's trapping rate, not below $0$ |
| `trapping_model.spatial_variation.enabled` | `False` | None | When true, the trapping rate is multiplied by the spatial-variation factor; all keys below must be written |
| `trapping_model.spatial_variation.seed`, `.cell_size_um`, `.lognormal_sigma` | None (required when `enabled` is true) | None, $\mu\text{m}$, None | Seed (integer) for the cell numbers, side of the cubic cell, log-normal $\sigma$; values have no source, to be fitted |
| `trapping_model.spatial_variation.interface.enabled` | `False` | None | When true, adds the trapping enhancement near the contacts |
| `trapping_model.spatial_variation.interface.depth_um`, `.profile_um`, `.factor.electron`, `.factor.hole` | None (required when `interface.enabled` is true) | $\mu\text{m}$, $\mu\text{m}$, None, None | Range $d_0$, decay length $\lambda$, multiple $F$ at the contact; values have no source, to be fitted |
| `trapping_model.enabled`, `trapping_model.lifetime_enabled` | Unrestricted when absent | None | Written `false`, switches trapping or lifetime decay off; can switch off only, never on |
| `mobility_model` | The material's default | None | Mobility model of the drift and the diffusion, see [model.md](model.md) |
| `enable_gain`, `avalanche_model` | `False`, the material's default | None | `enable_gain` true makes `has_avalanche` true and enables `CalCurrentGain`; supports `"vanOverstraeten"`, `"Okuto"`, `"Hatakeyama"`, `"Thornber"` |
| `gain_pair_threshold` | `0.05` | pairs | Minimum accumulated pairs to trigger emission of a new gain cluster in `"local_path"` mode (negative values clamped to `0.0`) |
| `gain_max_carriers` | `50000` | clusters | Maximum gain clusters allowed per event in `"local_path"` mode (the width groups of `write_laser_deposit_currents` together); unlimited when $\le 0$ |
| `local_gain_emit_slices` | `1` | clusters | Number of equal sub-clusters produced per emission in `"local_path"` mode (at least `1`) |
| `e_width_x`, `e_width_y` | None (required for `collect_by_diffusion`) | $\mu\text{m}$ | Dimensions of the central rectangular collection zone in each pixel for diffusion-only collection |
| `doping.Donors`, `doping.Acceptors` | None (required for `collect_by_diffusion`) | $\text{cm}^{-3}$ | Numeric donor and acceptor concentrations used to compute zero-field electron mobility in diffusion-only collection |

### `current.h5` File Format

`append_currents(path, electrodes, dt, record)` appends one `EventCurrents` record, and `append_sparse_currents(path, electrodes, dt, record)` appends one `SparseEventCurrents` record (see the fields below). For a batch, use `with CurrentsWriter(path, electrodes, dt) as writer` and call `writer.append(record)` for dense input or `writer.append_sparse(record)` for sparse input. The command-line workflow writes through `CurrentsWriter` or `append_sparse_currents`; `append_currents` is not called by the command line and is kept for scripts and tests appending a single dense record. One writer checks or creates the file header on the first append (`writer.create()` writes it also when there is no event) and reuses the open file for later events. Writing again or re-entering the context after the writer is closed raises `ValueError` with the file path.

The first append creates a new file and writes the ordered electrode names to a UTF-8 `electrodes` dataset. Each event stores only electrodes with nonzero current in at least one time bin or a nonzero net charge. The 1D `charge` and each `current` waveform follow the order of `index`. An all-zero event still writes an event record with `stored` equal to zero and empty indices, waveforms, and charges.

Appends support legacy files with an `electrodes` attribute and 2D `charge` as well as existing files in the sparse layout. An append preserves the file layout and requires the electrode names, count, order, and `dt` to match. The positive finite real scalar rule for `dt` is the same as for `read_currents_dt`. Sparse input indices must be a strictly ascending 1D NumPy integer array of in-range values. Current and net charge values must be finite on write. On read, `read_currents` fills unstored waveforms and entries of 1D charge with zero. The 2D charge layout preserves the value for every electrode. In a seeded file the `seed` attribute must be a positive integer of at most `2**63 - 1` (a float, string, boolean or array is not truncated to one), else reading and appending raise `ValueError: <path>: 'seed' attribute: seed must be ...`; each row's `event_seed` must equal `event_seed(seed, event)`. Reading waveforms (`read_currents`, `read_sparse_currents`) and reading net charges only (`read_sparse_charges`, `iter_sparse_charges`) check every row before returning the first one; appending checks the existing rows when it opens a file and the row to append before it creates the file or changes any column. A mismatch raises `ValueError: <path>: event <number> has event_seed <value>, not event_seed(<seed>, <number>)` otherwise, so a row whose event number alone was changed is refused; the row order is not constrained.

On append, `sensitive_pairs` and `carriers_without_field` each follow the file's existing column settings. An event may omit `carriers_low_field` and `carriers_born`. The first value for an optional column backfills earlier events with `NaN`. Later values missing from a present optional column are also written as `NaN`, and read back as `None`.

The reader checks the electrode count, per-event column lengths, and shapes of `index`, `current`, and `charge`. The `count`, `stored`, `index`, and optional `n_electrodes` fields must have integer types. Counts must be nonnegative, and indices within each event must be strictly increasing in `[0, n_electrodes)`. Floating-point, boolean, negative, out-of-range, and duplicate indices raise `ValueError` with the file path and field name. The reader fills absent optional drift columns with `NaN` in memory. Missing values and stored `NaN` entries both read back as `None`.

**File Attributes**

| Attribute | Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | string array | None | Readout electrode names in the order of the 2D `charge` columns. The sparse layout uses a dataset of the same name |
| `n_electrodes` | integer (optional) | count | Total number of readout electrodes. When present, it must match the number of names |
| `dt` | `float64` | $\text{s}$ | Time-bin width (equal to `t_bin`) |
| `seed` | `int64` (optional) | None | Job seed; written with a given `seed` or a seeded job, and the event seeds are derived from it |

**Datasets**

| Dataset | Shape and Type | Unit | Meaning |
| --- | --- | --- | --- |
| `electrodes` | `(n_electrodes,)`, UTF-8 strings | None | Readout electrode names in index order for the sparse layout |
| `event` | `(events,)`, `int64` | None | Event ID (`0` when written by `write_laser_currents` [scripts only] or `write_laser_deposit_currents`) |
| `event_seed` | `(events,)`, `int64` (optional) | None | Plain integer seed of the event, `event_seed(seed, event)`; present with the `seed` attribute |
| `t0` | `(events,)`, `float64` | $\text{s}$ | Left edge of the event's first time bin (equal to `t_start`) |
| `count` | `(events,)`, `int64` | bins | Number of time bins for the event (equal to `n_bin`) |
| `pairs` | `(events,)`, `float64` | pairs | Total input electron-hole pairs for the event (before avalanche multiplication) |
| `sensitive_pairs` | `(events,)`, `float64` (optional) | pairs | Electron-hole pairs born inside the device, above the electrode array, and in a non-conductive region (present when written by drifting in a solved field) |
| `carriers_without_field` | `(events,)`, `float64` (optional) | count | Total untrapped carriers remaining at stop time in clusters (including gain clusters) that stopped with `"no_field"` (present when written by drifting in a solved field) |
| `carriers_low_field` | `(events,)`, `float64` (optional) | count | Total untrapped carriers remaining at stop time in clusters that stopped with `"low_field"` |
| `carriers_born` | `(events,)`, `float64` (optional) | count | Total drifting carriers born in nonconductive regions, including primary and avalanche-gain carriers |
| `charge` | `(events, n_electrodes)` or `(sum(stored),)`, `float64` | $\text{C}$ | Signed net induced charge. The 2D layout lists all electrodes. The 1D layout follows `index` entry for entry |
| `stored` | `(events,)`, `int64` | count | Number of electrodes listed in `index` for the event |
| `index` | `(sum(stored),)`, `int64` | None | `0`-based index in `electrodes` of each stored electrode, partitioned per event by `stored` |
| `current` | `(sum(stored * count),)`, `float64` (gzip) | $\text{A}$ | Mean induced current across `count` time bins for each stored electrode, concatenated sequentially by event and stored electrode |

### `drift_steps.h5` File Format

With `current.record_steps` set to `true`, `write_induced_currents(..., record_steps=True)` writes `drift_steps.h5` beside `current.h5` (`drift_steps.<position>.h5` with several positions): the drift path of every cluster of every event and the survivors at the end of each step. Without the key the file is not written, and `current.h5`, `Drifted.end_remaining` and every calculation are as they are without it. Like `current.h5`, the file is written in a temporary folder and takes its place once every event is written. Read and written by `drift_steps.py`.

| Dataset or attribute | Shape and type | Unit | Meaning |
| --- | --- | --- | --- |
| Attribute `format` | `int64` | None | Form number, `1` now |
| Attribute `loss` | `str` | None | Which loss the file holds: `"none"` (neither trapping nor lifetime decay is on; the step-end survivors equal the initial count), `"trapping"` (trapping only), `"lifetime"` (lifetime decay only), `"trapping_and_lifetime"` (both) |
| Attribute `mode` | `str` | None | `trapping_model.mode`: `"deterministic"` or `"stochastic"` |
| `event` | `(clusters,)`, `int64` | None | Number of the event the cluster belongs to; the clusters of an event are adjacent, the events in the order of `current.h5` |
| `carriers` | `(clusters,)`, `float64` | carriers | Signed carriers of the cluster as it sets off: negative for electrons, positive for holes |
| `gain` | `(clusters,)`, `bool` | None | Whether the cluster was generated by avalanche multiplication (drifted by `CalCurrentGain`) |
| `reason` | `(clusters,)`, variable-length string | None | Why it stopped, as `Drifted.reasons` |
| `points` | `(clusters,)`, `int64` | points | Points of the path of the cluster, `1` at least; it has `points - 1` steps |
| `path` | `(sum(points), 4)`, `float64` (gzip) | $\mu\text{m}$, $\text{s}$ | The path points $x$, $y$, $z$, $t$ of the clusters end to end, the start first |
| `step_end` | `(sum(points - 1),)`, `float64` (gzip) | carriers | The signed survivors at the end of each step of the clusters end to end, the second value `survivors_and_ends` returns |

The loss of step $m$ is $|N_{m-1}| - |N_m|$, with $N_0$ from `carriers` and $N_m$ from `step_end`. The file tells apart only the cases the attribute `loss` names: with both on, a step holds only the loss of the trapping rate and $1/\tau$ together, which the file does not split and which is not to be read as trapping alone. The loss happens along the step and the file keeps no place for it; the step middle `step_losses` gives is only the mean of the two ends of the step, an estimated place, not a trapping coordinate. A cluster of one point (stopped where it set off) has no step and no entry in `step_end`.

`read_drift_steps(path)` reads back `DriftSteps` (the columns above, and `cluster(k)` for the `ClusterSteps` of cluster $k$); it raises `FileNotFoundError` when the file is not there, saying the node was written without `current.record_steps`, and `ValueError` when the form number is not `1`. `step_losses(cluster)` returns `(lost, middle)`: the carriers lost in each step (unsigned) and the step middles ($\mu\text{m}$).

### Sparse Readers

The sparse-reader interfaces in this section (`read_sparse_currents`, `SparseCurrents`, `read_sparse_charges`, `iter_sparse_charges`, `SparseCharges`, `SparseEventCharges`) serve the analysis: `read_sparse_charges` for the collection efficiency and collected charge, `read_sparse_currents` for the mean current across points; readout and the other stages continue to read via `read_currents`, and the remaining interfaces are kept for scripts and tests reading large `current.h5` files.

- `read_sparse_currents(path)` returns `SparseCurrents(electrodes, n_electrodes, dt, events, seed)`, `seed` being the job seed. Each `SparseEventCurrents` has an event ID, `t0`, the bin `count`, strictly increasing zero-based electrode indices in `index`, a waveform of shape `(len(index), count)` in A, net charges in C aligned with the indices, `pairs`, optional drift fields, and the plain event seed `event_seed` (`None` when the file holds no seeds). For 2D charge, the reader includes electrodes with nonzero net charge and no stored waveform, filling those waveform rows with zero. For 1D charge, it uses the stored electrode indices.
- `read_sparse_charges(path, *, include_electrodes=True)` returns `SparseCharges(electrodes, n_electrodes, dt, events)`. `iter_sparse_charges(path)` yields the same `SparseEventCharges` one event at a time. Each record has an event ID, `index`, `charge`, `pairs`, and optional drift fields. The 2D layout is read one event at a time and retains nonzero charges. The 1D layout retains every charge aligned with `index`. The iterator and `include_electrodes=False` both skip decoding the electrode-name dataset. The latter returns an empty `electrodes` list. `read_sparse_charges` decodes no waveform but checks the seed layout as `read_currents` does: the `seed` attribute and the `event_seed` dataset must be present together, and `event_seed` must be an integer array as long as the events, otherwise it raises `ValueError`.
- Both sparse readers validate the file layout and electrode indices for each event. An empty event yields a record with empty index and charge arrays and a waveform of shape `(0, count)`. The charge-only interfaces validate the waveform dataset shape and skip reading its values.
- `read_currents_dt(path)` opens the file in read-only mode and reads only the `dt` attribute in seconds. `dt` must be a positive finite real scalar; a missing value, a non-scalar (including single- and multi-element arrays), a boolean, a string, a complex or `timedelta64` value, a non-positive value, `NaN`, or `±Inf` raises `ValueError` naming the file path and the `'dt'` field.

### Plot Outputs

`write_induced_currents(deposits_path, currents_path, my_d, my_f, plots=0, plot_path=None, detector=None, *, seed=None, events=None)` writes currents to `currents_path` from the supplied `events`, or reads them from `deposits_path` when omitted; `seed` is the job seed (defaulting to `current_seed()`) and is written to the file's `seed` attribute together with per-event `event_seed` values; with the default `plots=0`, no plots are drawn and `plot_path` need not be given. When `plots > 0`, the old figures in `<plot_path>` whose names start with `current_`, `drift_path_`, or `charge_per_electrode_` are removed first, then drift-path plots, current-waveform plots, and (for strip/pixel layouts) collected-charge plots are generated under `<plot_path>` for the first `plots` events, each name followed by the event number `<event>`, where the stage passes `current.plots` as `plots` and places `plot_path` inside the `current` node itself; `write_laser_currents` (not called by the command line; for direct use in scripts and tests) and `write_laser_deposit_currents` draw only current-waveform plots when `plot_path` is provided, with event number `0`; both write in a temporary folder beside `currents_path`, draw in an empty temporary folder inside `plot_path`, check that every picture has non-empty PNG and PDF files and move them into `plot_path`, and only then replace `currents_path`, so a gain over the limit, a failed write or plot, a missing picture, a conflicting target, or a failed move leaves an existing target file byte for byte unchanged.

| Filename | Content | Unit |
| --- | --- | --- |
| `drift_path_<event>.png`, `.pdf` | All three panels are drawn to true scale (equal units on every axis). Top: a 3D slice of the device, centred on the $x$, $y$ envelope of every path and deposit of the event, each side 1.2 times that envelope or the thickness $l_z$, whichever is larger, kept inside the device $[0, l_x] \times [0, l_y]$, over the whole depth $0 \ldots l_z$, with the edges of the slice; when the slice is smaller than the device, a note in its upper left reads `Slice x <x0>–<x1> µm, y <y0>–<y1> µm`. Bottom left: the $x$-$z$ projection over the $x$ range of the slice and the whole depth. Bottom right: the $x$-$y$ top view over the lateral envelope of the paths and deposits with a margin; with avalanche gain, the start of every gain path is a small white-edged black dot, one for the gain hole and the gain electron that start at one point (legend `gain starts`), to compare with where the primary carriers cross the gain layer. Deposits grey (joined track by track when they carry track IDs), holes red, electrons blue, primary paths 1.3 wide; gain holes orange, gain electrons light blue, 0.5 wide and half transparent ($\alpha = 0.5$). The legend lies above the two lower panels, up to three entries per row, two rows with avalanche gain | spatial axes $\mu\text{m}$ |
| `current_<event>.png`, `.pdf` (`current_<event>_electrode_<k>` with several readout electrodes) | Drawn only for the $k$-th electrode (`1`-based) having non-zero current components, showing `electrons`, `holes`, `total` (plus `gain electrons` and `gain holes` when avalanche is enabled) | `Time [ns]`, `Current [μA]`; the events `write_induced_currents` draws share one time axis, from the zero of time (or an earlier first start) to the latest end of the currents among them, so it does not slide between events, with the zero level drawn outside the record so each curve rises from zero and returns to it; without `window`, `draw_currents` runs from the zero of time to the end of the event's currents (see [Figures](../supports/figures.md)) |
| `charge_per_electrode_<event>.png`, `.pdf` | Scatter plot of collected charge per strip when `is_strip` is true; 2D pixel distribution (viridis colormap with a colour bar, cells with zero charge left blank) when `is_pixel` is true; values are the net charge of each electrode, with the vertical axis (color axis for 2D pixel plots) titled `Charge [fC]`; the strip plot's horizontal axis is `x [μm]` of the strip centres, the pixel plot's axes are `x [μm]` and `y [μm]`, with the cells placed at the electrodes' actual positions | $\text{fC}$, $\mu\text{m}$ |

`draw_drift_path` keeps every sample of each nonempty path in the 3D view, the $x$-$z$ projection and the $x$-$y$ top view. Paths can have different lengths. A path with only its starting point has no line segment to draw.

`write_induced_currents` hands the `track_id` column of the event to `draw_drift_path` as `track_ids`: the deposition points of one `track_id` are joined into one line in the order of its steps, a secondary particle is a track of its own with its own line, points of different tracks are never joined, and a track with a single deposition point is drawn as a point only; deposits without `track_id` (only Geant4 steps write the column) are drawn as points only. The layers of the three views are, from bottom to top, gain carriers, primary carriers, gain starts, deposits. The vertical axis of the $x$-$z$ projection always contains both surfaces of the device, $z = 0$ and $z = l_z$; when no cluster has a drift step (for example when every deposit lies in a conducting region and is collected on the spot), the note `No drifting carriers` is written in the upper-left of the projection frame.

`draw_currents` computes the signal window from the time bin centres and extends each end by half a bin, staying within the outer bin edges. It accepts `electrode_indices` and `n_electrodes`. With sparse input, waveform row `r` belongs to zero-based electrode `electrode_indices[r]`. All waveform arrays, including any supplied gain components, must have the same two-dimensional shape and at least one time bin. The number of indices must match the row count. Sparse input requires an explicit positive integer `n_electrodes` giving the total number of electrodes in the device. The filename omits `_electrode_<k>` only when that total is one. For a device with multiple electrodes, even a single active row uses `k = electrode_indices[r] + 1`. With dense input, the row index gives the electrode index and the row count gives the total. `draw_currents` returns the PNG path of every electrode drawn (its PDF file lies beside it with the same name).

`pixel_cells`, `pixel_map`, and `charge_collection_pixel` accept `electrode_indices` aligned with the one-dimensional `charge`. Electrode `i = ix * y_ele_num + jy` is below the exclusive upper bound `x_ele_num * y_ele_num`, and both dimensions must be positive integers. Sparse `pixel_cells` returns nonzero entries in input order. The dense call still returns every pixel. For both inputs, `pixel_map` returns only pixels with nonzero net charge. Each row of the `(pixels, 5)` array gives one pixel’s lower and upper $x$ bounds, lower and upper $y$ bounds (μm), and net charge (fC), in that order. `charge_collection_strip` also accepts `electrode_indices`, with an exclusive upper bound of `x_ele_num`. The sparse strip plot marks nonzero charges at their electrode centres.

Sparse indices must be unique nonnegative integers. Floating-point and Boolean values are invalid. Invalid index types, out-of-range indices, duplicates, length mismatches, and invalid sparse array dimensions raise `ValueError`.

## References

- [1] S. M. Sze, K. K. Ng, *Physics of Semiconductor Devices*, 3rd ed., Wiley-Interscience (2007), doi:10.1002/0470068329
- [2] A. Einstein, “Über die von der molekularkinetischen Theorie der Wärme geforderte Bewegung von in ruhenden Flüssigkeiten suspendierten Teilchen”, Ann. Phys. 322 (1905) 549, doi:10.1002/andp.19053220806
- [3] W. Shockley, W. T. Read, Jr., “Statistics of the Recombinations of Holes and Electrons”, Phys. Rev. 87 (1952) 835, doi:10.1103/PhysRev.87.835
- [4] G. Kramberger, V. Cindro, I. Mandić, M. Mikuž, M. Zavrtanik, “Effective trapping time of electrons and holes in different silicon materials irradiated with neutrons, protons and pions”, Nucl. Instrum. Methods Phys. Res. A 481 (2002) 297, doi:10.1016/S0168-9002(01)01263-3
- [5] W. Shockley, “Currents to Conductors Induced by a Moving Point Charge”, J. Appl. Phys. 9 (1938) 635, doi:10.1063/1.1710367
- [6] S. Ramo, “Currents Induced by Electron Motion”, Proc. IRE 27 (1939) 584, doi:10.1109/JRPROC.1939.228757
- [7] R. J. McIntyre, “Multiplication Noise in Uniform Avalanche Diodes”, IEEE Trans. Electron Devices 13 (1966) 164, doi:10.1109/T-ED.1966.15651
- [8] R. van Overstraeten, H. de Man, “Measurement of the ionization rates in diffused silicon p-n junctions”, Solid-State Electronics 13 (1970) 583, doi:10.1016/0038-1101(70)90139-5
- [9] Y. Okuto, C. R. Crowell, “Threshold energy effect on avalanche breakdown voltage in semiconductor junctions”, Solid-State Electronics 18 (1975) 161, doi:10.1016/0038-1101(75)90099-4
- [10] T. Hatakeyama, T. Watanabe, T. Shinohe, K. Kojima, K. Arai, N. Sano, “Impact ionization coefficients of 4H silicon carbide”, Appl. Phys. Lett. 85 (2004) 1380, doi:10.1063/1.1784520
- [11] T. Hatakeyama, J. Nishio, C. Ota, T. Shinohe, “Physical modeling and scaling properties of 4H-SiC power devices”, Proc. Int. Conf. Simulation of Semiconductor Processes and Devices (SISPAD) (2005) 171, doi:10.1109/SISPAD.2005.201500
- [12] C. R. Crowell, S. M. Sze, “Temperature dependence of avalanche multiplication in semiconductors”, Appl. Phys. Lett. 9 (1966) 242, doi:10.1063/1.1754731
- [13] T. Hatakeyama, “Measurements of impact ionization coefficients of silicon carbide for high voltage power devices”, Phys. Status Solidi A 206 (2009) 2284, doi:10.1002/pssa.200925213
