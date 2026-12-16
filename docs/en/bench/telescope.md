# Beam Telescope Spatial Resolution Test (`bench/telescope`)

`telescope` (in the `raser_bench` package) is a benchmark class inheriting from the `raser` experiment base class (see [Architecture Overview](../architecture.md#experiments-are-python-classes)) that uses a beam telescope to measure the spatial resolution of a position-sensitive device under test (DUT) in the $x$ and $y$ directions. The telescope has 8 fixed slots, in beam order 3 reference layers `ref1`–`ref3`, two DUTs `dut1` and `dut2`, and 3 reference layers `ref4`–`ref6`, each a real device built from its device file. The reference layers default to `TAICHU3` (Taichu3 CMOS pixel detector), and the device given on the command line replaces both DUTs. The device of each slot can be replaced by another independently read-out pixel device, the layer spacing can be changed, and each layer's board can be oriented in any of four directions in the $x$-$y$ plane; the number of slots is set by the `telescope` experiment class and cannot be changed by configuration.

`telescope` reads [detector components (`components/device`)](../components/device.md), [energy deposition components (`components/deposit`)](../components/deposit.md), [front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), and [trigger components (`components/trigger`)](../components/trigger.md), and executes all eight stages in sequence: [`field`](../stages/field.md), [`deposit`](../stages/deposit.md), [`current`](../stages/current.md), [`readout`](../stages/readout.md), [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md), [`reconstruction`](../stages/reconstruction.md), and [`analysis`](../stages/analysis.md). All detector planes share a single [`deposit`](../stages/deposit.md) run simulating a high-energy particle beam traversing all layers sequentially. Each layer individually runs `field`, `current`, `readout`, `digitizer`, `trigger`, and `reconstruction`, where `reconstruction` clusters hits on each layer to determine hit positions. `analysis` joins the hits of all layers into tracks, computes the residuals of the DUTs, and fits their widths, giving the residual standard deviation $\sigma_{\text{Tol}}$.

## Setup and Standard Practice

### Standard Practice and Physical Model

When measuring the spatial resolution of a position-sensitive detector in a beam test, the DUT is placed in the middle of a beam telescope composed of upstream and downstream high-precision pixel reference detectors (such as `TAICHU3`, MIMOSA26, or ALPIDE). After a high-energy particle beam traverses all detector planes, each layer performs connected-component clustering on hit pixels above threshold to compute the hit centroid; a straight track is fitted to the hit positions on the reference layers and extrapolated to the DUT plane, and the residuals between the measured DUT hit positions and the extrapolated positions are collected. The Gaussian standard deviation of the residual distribution reflects the spatial resolution of the DUT.

The telescope comprises $N_{\text{front}}$ upstream reference layers, $N_{\text{DUT}}$ central DUTs, and $N_{\text{back}}$ downstream reference layers, here fixed at 3 + 2 + 3 (3 layers upstream and 3 downstream, reference layers defaulting to `TAICHU3`, with 2 DUTs in the middle). The total number of reference layers is $N_{\text{ref}} = N_{\text{front}} + N_{\text{back}}$ (with reference-layer index set $\mathcal{R}$), and the total number of telescope layers is $N = N_{\text{front}} + N_{\text{DUT}} + N_{\text{back}}$. In each layer's local coordinate system, [`reconstruction`](../stages/reconstruction.md) clusters hit pixels above threshold using pixel geometric center coordinates, an eight-neighbor connectivity criterion, and the arithmetic-mean centroid:

$$(x_{p}, y_{p}) = \bigl((i_x + 0.5)\,p_x,\; (i_y + 0.5)\,p_y\bigr), \qquad \Delta x^{2} + \Delta y^{2} \le p_x^{2} + p_y^{2} + \epsilon, \qquad (\bar{x}_{c}, \bar{y}_{c}) = \frac{1}{n_c}\sum_{m=1}^{n_c}(x_{p,m}, y_{p,m}) \tag{1}$$

Each layer's local cluster centroid is transformed into the global telescope $(x, y)$ coordinate system according to that layer board's orientation in the $x$-$y$ plane; the hit positions on reference layer $j$ ($j \in \mathcal{R}$) and DUT $d$ ($d = 1, \dots, N_{\text{DUT}}$) are denoted $(\bar{x}_{c,j}, \bar{y}_{c,j})$ and $(\bar{x}_{c,d}, \bar{y}_{c,d})$. [`analysis`](../stages/analysis.md) selects events in which both the reference layers and the DUT produce a single cluster, and performs ordinary least-squares straight-line fits in $x$-$z$ and $y$-$z$ using the sensitive-layer mid-plane coordinates $z_j + s_j l_{z,j}/2$ and hit positions $(\bar{x}_{c,j}, \bar{y}_{c,j})$ of all $N_{\text{ref}}$ reference layers:

$$\hat{x}(z) = k_x z + b_x, \qquad \hat{y}(z) = k_y z + b_y \tag{2}$$

Extrapolating the reference track to the mid-plane $z_d + s_d l_{z,d}/2$ of DUT $d$ yields the residuals $(r_{x,d}, r_{y,d})$ and $(r_{x,j}, r_{y,j})$ on the DUT and reference layers, and the fit residuals on the $N_{\text{ref}}$ reference layers give the reference track $\chi^2$:

$$\begin{aligned}
r_{x,d} &= \hat{x}\!\left(z_d + s_d\frac{l_{z,d}}{2}\right) - \bar{x}_{c,d}, & r_{y,d} &= \hat{y}\!\left(z_d + s_d\frac{l_{z,d}}{2}\right) - \bar{y}_{c,d}, \\
r_{x,j} &= \hat{x}\!\left(z_j + s_j\frac{l_{z,j}}{2}\right) - \bar{x}_{c,j}, & r_{y,j} &= \hat{y}\!\left(z_j + s_j\frac{l_{z,j}}{2}\right) - \bar{y}_{c,j}, & \chi^{2} &= \sum_{j \in \mathcal{R}}\left(\frac{r_{x,j}^{2}}{p_{x,j}^{2}/12} + \frac{r_{y,j}^{2}}{p_{y,j}^{2}/12}\right)
\end{aligned} \tag{3}$$

Gaussian fits to the $x$ and $y$ residual distributions of DUT $d$ yield the residual standard deviation $\sigma_{\text{Tol},d}$ ($\mu\text{m}$). $\sigma_{\text{Tol},d}$ includes both the intrinsic resolution of the DUT and the telescope extrapolation uncertainty; `telescope` outputs this distribution and its width.

The meaning and unit of each symbol are:

| Symbol | Meaning | Unit |
| --- | --- | --- |
| $N_{\text{front}}, N_{\text{back}}$ | Numbers of reference layers upstream and downstream of the DUT (fixed at `3` each) | dimensionless |
| $N_{\text{ref}}$ | Total number of reference layers, $N_{\text{ref}} = N_{\text{front}} + N_{\text{back}}$ ($N_{\text{ref}} \ge 2$); $\mathcal{R}$ is the index set of all reference layers | dimensionless |
| $N_{\text{DUT}}$ | Number of DUT layers in the middle of the telescope (fixed at `2`); $d = 1, \dots, N_{\text{DUT}}$ indexes the DUTs | dimensionless |
| $N$ | Total number of telescope layers, $N = N_{\text{front}} + N_{\text{DUT}} + N_{\text{back}}$ | dimensionless |
| $i_x, i_y$ | Column and row indices of a pixel within its device array (starting from `0`) | dimensionless |
| $p_x, p_y$ | Pixel pitch in the layer's local $x$ and $y$ directions | $\mu\text{m}$ |
| $p_{x,j}, p_{y,j}$ | Pixel pitch of reference layer $j$ mapped into the global telescope $x$ and $y$ directions according to its orientation | $\mu\text{m}$ |
| $(x_p, y_p)$ | Coordinates of a pixel geometric center in the layer-local frame; $(x_{p,m}, y_{p,m})$ is the center of the $m$-th pixel in a cluster | $\mu\text{m}$ |
| $\Delta x, \Delta y$ | Distance between two hit pixel centers on the same layer in local $x$ and $y$ | $\mu\text{m}$ |
| $\epsilon$ | Floating-point tolerance for the connectivity criterion, $10^{-7}$, ensuring all four orthogonal and four diagonal neighbors in the eight-neighborhood are considered connected | $\mu\text{m}^2$ |
| $n_c$ | Number of pixels in a single connected cluster | count |
| $(\bar{x}_c, \bar{y}_c)$ | Arithmetic-mean centroid coordinates of a cluster in the layer-local frame | $\mu\text{m}$ |
| $(\bar{x}_{c,j}, \bar{y}_{c,j}), (\bar{x}_{c,d}, \bar{y}_{c,d})$ | Cluster centroid coordinates of reference layer $j$ and DUT $d$ after transformation into the global telescope frame | $\mu\text{m}$ |
| $z_j, z_d$ | Front-surface position coordinate along the beam axis for reference layer $j$ and DUT $d$ | $\mu\text{m}$ |
| $l_{z,j}, l_{z,d}$ | Sensitive-layer thickness of reference layer $j$ and DUT $d$ | $\mu\text{m}$ |
| $s_j, s_d$ | Board facing sign: $+1$ with the front surface toward the source (`facing` `"upstream"`), $-1$ toward downstream (`"downstream"`), so that $z + s\,l_z/2$ is always the sensitive-layer mid-plane | dimensionless |
| $k_x, k_y$ | Slopes of the fitted straight track from reference layers in the $x$-$z$ and $y$-$z$ planes | dimensionless |
| $b_x, b_y$ | Intercepts of the fitted straight track from reference layers in the $x$-$z$ and $y$-$z$ planes | $\mu\text{m}$ |
| $\hat{x}(z), \hat{y}(z)$ | Global transverse coordinates of the straight track extrapolated to beam-axis position $z$ ($\mu\text{m}$) | $\mu\text{m}$ |
| $r_{x,d}, r_{y,d}$ | $x$ and $y$ residuals between the extrapolated position and measured centroid at the mid-plane $z_d + s_d l_{z,d}/2$ of DUT $d$ | $\mu\text{m}$ |
| $r_{x,j}, r_{y,j}$ | Track-fit $x$ and $y$ residuals at the mid-plane $z_j + s_j l_{z,j}/2$ of reference layer $j$ ($j \in \mathcal{R}$) | $\mu\text{m}$ |
| $\chi^2$ | Reference-track fit chi-square normalized by the uniform pixel variances $p_{x,j}^2/12$ and $p_{y,j}^2/12$ of each reference layer | dimensionless |
| $\sigma_{\text{Tol},d}$ | Total Gaussian-fitted standard deviation of the $x$ or $y$ residual distribution of DUT $d$ | $\mu\text{m}$ |

Standard beam-telescope track fitting and spatial-resolution extraction are described in Ref. [1] (H. Jansen et al., “Performance of the EUDET-type beam telescopes”, *EPJ Tech. Instrum.* 3 (2016) 7, doi:10.1140/epjti/s40485-016-0033-2), and beam tests of the TaichuPix CMOS pixel sensor are reported in Ref. [2] (T. Wu et al., “Beam test of a 180 nm CMOS pixel sensor for the CEPC vertex detector”, *Nucl. Instrum. Methods Phys. Res. A* 1059 (2024) 168945, doi:10.1016/j.nima.2023.168945).

### Telescope Setup Geometry

The telescope consists of 8 detector planes arranged sequentially along $+z$: 3 upstream reference layers, 2 central DUTs, and 3 downstream reference layers. The 8 slots are written in the `telescope` experiment class, and each is built as a physical volume in the Geant4 setup from its device file; configuration can change the layer spacing and the board orientation of each layer, not the number of layers. The device given on the command line replaces both middle DUTs; the reference layers may also be replaced by other devices. Each slot takes only independently read-out pixel devices: hits are clustered in two dimensions on the pixel array by Eq. (1), and strip devices and devices with a resistive layer are outside this chain.

Reference layers default to `TAICHU3` (`TAICHU3.json`): a silicon (`"Si"`) pixel detector with full dimensions $l_x = 1500\ \mu\text{m}$, $l_y = 1500\ \mu\text{m}$, $l_z = 20\ \mu\text{m}$, an array of $60 \times 60$ pixels (`3600` total), pixel pitch $p_x = p_y = 25.0\ \mu\text{m}$, a centered rectangular collection zone of $10.0 \times 10.0\ \mu\text{m}$ per pixel, operating temperature $300.0\ \text{K}$, default bias `-1.8` $\text{V}$, acceptor concentration `1e12` $\text{cm}^{-3}$, and donor concentration `0` $\text{cm}^{-3}$.

The setup used in the example configuration is `telescope` from [energy deposition components](../components/deposit.md#built-in-geant4-setups): one column in vacuum from the source downstream along the beam (see [Energy Deposition and Ionization](../core/deposit.md#line-along-the-beam) for the notation). The first layer is $260\ \text{mm}$ after the source, and each further layer is $40\ \text{mm}$ behind the back of the one before it; all 8 slots are on the beam axis with their front surfaces facing the source, and `rotation_z` is `0` for all:

```python
"along_beam": [
    "source",
    {"gap": 260000}, {"slot": "ref1"},
    {"gap": 40000}, {"slot": "ref2"},
    {"gap": 40000}, {"slot": "ref3"},
    {"gap": 40000}, {"slot": "dut1"},
    {"gap": 40000}, {"slot": "dut2"},
    {"gap": 40000}, {"slot": "ref4"},
    {"gap": 40000}, {"slot": "ref5"},
    {"gap": 40000}, {"slot": "ref6"},
]
```

| Slot | Role | Default Device | Gap Before ($\text{mm}$) | `rotation_z` (degrees) |
| --- | --- | --- | --- | --- |
| `ref1` | Reference layer | `TAICHU3` | `260` | `0` |
| `ref2` | Reference layer | `TAICHU3` | `40` | `0` |
| `ref3` | Reference layer | `TAICHU3` | `40` | `0` |
| `dut1` | Device under test (DUT) | Device given on the command line | `40` | `0` |
| `dut2` | Device under test (DUT) | Device given on the command line | `40` | `0` |
| `ref4` | Reference layer | `TAICHU3` | `40` | `0` |
| `ref5` | Reference layer | `TAICHU3` | `40` | `0` |
| `ref6` | Reference layer | `TAICHU3` | `40` | `0` |

The default beam written in the `telescope` setup is `beam/electron_5GeV_spread` (the example configuration uses the straight MIP source `toy/MIP_telescope` instead, see [Fast run](#fast-run)): $5\ \text{GeV}$ electrons are emitted from the source along $+z$ with a uniform spread of $\pm 1.5\ \text{mrad}$ in both $x$ and $y$ (`par_randx = par_randy = 390 um`, added to the $260\ \text{mm}$ direction vector toward the front surface of the first layer); at the last layer they spread transversely by about $\pm 0.8\ \text{mm}$, comparable to the $1.5 \times 1.5\ \text{mm}$ sensitive area of the reference layers.

Each layer's detector board is mounted perpendicular to the beam axis $z$ and may be oriented in one of four directions in the $x$-$y$ plane (rotated by $0^\circ$, $90^\circ$, $180^\circ$, or $270^\circ$ around the $z$ axis). Following standard beam-telescope practice, this degree of freedom serves two needs:

- **Measuring spatial resolution in both $x$ and $y$**: non-square pixel detectors ($p_x \ne p_y$) have high position resolution only along the short pitch axis. Rotating a board by $90^\circ$ (for example, mounting the two DUTs orthogonally at $0^\circ$ and $90^\circ$, or rotating selected reference layers by $90^\circ$) allows measuring spatial resolution in both $x$ and $y$ within the same telescope coordinate frame, or providing high-precision track constraints along both orthogonal coordinates simultaneously.
- **Matching mechanical mounting and cable routing in beam tests**: constrained by support frames, cooling manifolds, and readout PCB routing in the beam area, adjacent detector boards are frequently installed rotated by $90^\circ$, $180^\circ$, or $270^\circ$ to stagger readout chips and cables. Specifying each layer's board orientation ensures that its local pixel coordinates transform accurately into the unified global telescope $(x, y)$ frame.

### Execution Steps

`telescope` executes the eight-stage chain in order:

1. **Solve or reuse shared fields per layer ([`field`](../stages/field.md))**: locates the electric field, weighting field, and equivalent circuit parameters for each device in the device list at its target bias `voltage` ($\text{V}$) and irradiation fluence `irradiation_flux` ($\text{cm}^{-2}$, $1\ \text{MeV}$ neutron-equivalent fluence), computing them before jobs start if not yet ready. Each device's shared field nodes are stored under `field/nodes/<node>/` in that device's project directory.
2. **Full-telescope energy deposition ([`deposit`](../stages/deposit.md))**: builds the $N_{\text{front}}$ upstream reference layers, $N_{\text{DUT}}$ central DUTs, and $N_{\text{back}}$ downstream reference layers in the Geant4 telescope setup according to the device list and layer orientations. The high-energy particle beam traverses all $N$ planes along $+z$, recording energy deposition steps across all layers together, converting them into initial electron-hole pairs, and writing them to `deposit.h5` in the `deposit` node tagged by layer.
3. **Per-layer drift, readout, digitization, and triggering ([`current`](../stages/current.md), [`readout`](../stages/readout.md), [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md))**: each layer independently drifts carriers in its solved field, computes induced currents and net charge on its pixel electrodes, and solves analog voltage waveforms through its device equivalent circuit and front-end amplifier chain, adding circuit thermal noise using the `readout` noise seed derived from the job seed. Each layer then generates quantized-code digital waveforms in the `digitizer` node according to the digitizer's analog bandwidth, sampling rate, and quantization bit depth (with clock phase and aperture jitter drawn from the `digitizer` seed derived from the job seed), and writes the `event` (`int64`) dataset of recorded event IDs via trigger selection to `trigger.h5` in the `trigger` node.
4. **Clustering ([`reconstruction`](../stages/reconstruction.md))**: reads the events in `digitizer.h5` recorded by `trigger.h5`, converts quantized codes back to voltage ($\text{V}$) using `lsb_V` and `offset_V` with sampling times `t0 + k·sampling_period`; on each layer, extracts pixel signal features, finds cluster seeds using `amplitude_threshold` and marks events with a found seed as `selected`, and performs connected-component clustering on hit pixels above threshold via Eq. (1) to obtain the local hit position $(\bar{x}_c, \bar{y}_c)$ ($\mu\text{m}$) and cluster size $n_c$ (count).
5. **Track fitting and spatial resolution ([`analysis`](../stages/analysis.md))**: reads the hit positions of every layer of each job, transforms them into the global telescope frame according to each layer's orientation, fits a straight track to all $N_{\text{ref}}$ reference layers via Eq. (2), extrapolates it to each DUT plane, and computes the residuals via Eq. (3); a truncated-Gaussian fit is performed separately on the $x$ and $y$ residual distributions of each DUT (`residual_widths` in [statistical analysis](../core/analysis.md)), yielding the residual standard deviation $\sigma_{\text{Tol}}$ ($\mu\text{m}$).

### Fast Run

When `reconstruction.hits = "deposit"`, `telescope` skips `field`, `current`, `readout`, `digitizer`, and `trigger`, and [`reconstruction`](../stages/reconstruction.md) reads the `deposit` node directly: pixels on a layer with deposited electron-hole pairs are recorded as hit pixels above threshold, while everything else follows steps 4 and 5. Paired with the straight-line MIP source `toy/MIP_telescope` (without launching Geant4 and without multiple scattering), residuals come solely from pixel discretization, allowing quick scans of the DUT pixel pitch, layer spacing, and orientation to inspect the resolution given by geometry alone.

## Stages and Components Used

### Stages

- [`field`](../stages/field.md): solves or reuses the electric field, weighting field, and equivalent circuit parameters at the target bias and irradiation fluence separately for each layer's device, stored under `field/nodes/<node>/` in the corresponding device project.
- [`deposit`](../stages/deposit.md): uses Geant4 in the beam-telescope setup to simulate a high-energy particle beam traversing the $N_{\text{front}}$ upstream reference layers, $N_{\text{DUT}}$ central DUTs, and $N_{\text{back}}$ downstream reference layers, recording deposition steps for all layers together, converting them into initial electron-hole pairs, and writing `deposit.h5`.
- [`current`](../stages/current.md): simulates carrier drift, diffusion, and collection in each layer's solved field to compute the induced current and net induced charge on each electrode of that layer.
- [`readout`](../stages/readout.md): feeds each layer's electrode induced currents into its corresponding device equivalent circuit and front-end amplifier chain to solve output analog voltage waveforms with circuit thermal noise.
- [`digitizer`](../stages/digitizer.md): converts each layer's analog output waveforms into quantized-code digital waveforms according to the digitizer's analog bandwidth, sampling rate, and quantization bit depth.
- [`trigger`](../stages/trigger.md): applies trigger conditions to each layer's digital waveforms to select events to record, writing the event IDs of recorded events to `trigger.h5`.
- [`reconstruction`](../stages/reconstruction.md): reads the events in `digitizer.h5` recorded by `trigger`, converts quantized codes back to voltage ($\text{V}$) using `lsb_V` and `offset_V`, clusters hit pixels above threshold on each layer via Eq. (1) to obtain hit positions and marks events with a found seed as `selected`.
- [`analysis`](../stages/analysis.md): fits a straight track to the reference-layer hits via Eq. (2), extrapolates it to the DUT planes, computes the residuals via Eq. (3), performs a truncated-Gaussian fit separately on the $x$ and $y$ residual distributions of each DUT, and outputs the single-point $\sigma_{\text{Tol}}$.

### Components

- [Detector components (`components/device`)](../components/device.md): provides definitions of the telescope reference-layer pixel detector (default `TAICHU3`, dimensions $1500 \times 1500 \times 20\ \mu\text{m}$, pitch $25.0 \times 25.0\ \mu\text{m}$) and the DUT placed in the middle; each slot can use an independently read-out pixel device from the component library or a user project.
- [Energy deposition components (`components/deposit`)](../components/deposit.md): provides high-energy particle beam components and the beam-telescope Geant4 setup arranging multi-layer detector planes according to the device list.
- [Front-end readout circuit components (`components/readout`)](../components/readout.md): provides the front-end amplifier and termination load SPICE subcircuit chains used by each detector layer.
- [Digitizer components (`components/digitizer`)](../components/digitizer.md): provides analog bandwidth, sampling rate, and quantization bit-depth settings for each layer's readout waveforms (such as `MXR608A`).
- [Trigger components (`components/trigger`)](../components/trigger.md): provides trigger condition definitions for recording telescope events.

## Usage and Configuration

Pass the name of the DUT placed in the middle of the telescope on the command line to run the spatial resolution test (see [Command-Line Interface](../cli.md#commands)); edit `config.json` to modify settings such as source, hit mode, or threshold ($\text{mV}$), or write a list in a scannable stage section (for example `"dut1.voltage": [-100, -200]` in `field`) to scan:

```bash
raser telescope <device>
```

The example configuration is `TAICHU3/config.json` of the built-in template `telescope`, with `TAICHU3` also in both DUT slots and written for the fast run; copy the template with `raser new --from telescope telescope`, then run `raser telescope TAICHU3` inside `telescope/TAICHU3/` to run the example.

For the fast run, set `"g4setup": {"name": "telescope", "source": "toy/MIP_telescope"}` in `deposit` and `"hits": "deposit"` in `reconstruction` of `config.json`. To change the layer spacing or orientation, write the setup in the `deposit` section of `config.json` as an object with `name` and give the whole `along_beam` column, with all 8 slots and no other; for example, to rotate the second DUT by $90^\circ$:

```json
"g4setup": {"name": "telescope", "along_beam": ["source", {"gap": 260000}, {"slot": "ref1"}, {"gap": 40000}, {"slot": "ref2"}, {"gap": 40000}, {"slot": "ref3"}, {"gap": 40000}, {"slot": "dut1"}, {"gap": 40000}, {"slot": "dut2", "rotation_z": 90}, {"gap": 40000}, {"slot": "ref4"}, {"gap": 40000}, {"slot": "ref5"}, {"gap": 40000}, {"slot": "ref6"}]}
```

The experiment directory `<project>/telescope/config.json` records settings sectioned by stage (see [Architecture Overview](../architecture.md#project) for the format). The telescope device list is defined in the `telescope` experiment class, with 3 `TAICHU3` layers upstream and 3 downstream by default and two DUTs in the middle; the device given on the command line replaces the DUTs. The device list, per-layer orientations, and per-layer settings such as bias voltage are configured individually.

The table below lists the stage configuration keys shared between `telescope` and other benchmark pages; the `deposit` section is shared across all layers, while all other sections are configured per layer in the multi-layer telescope. "Example Value" shows the value written in `TAICHU3/config.json` of the built-in template `telescope`; if `config.json` is missing a required key, an error is raised naming the missing "section.key":

| Section.Key | Example Value | Unit | Meaning |
| --- | --- | --- | --- |
| `field.<slot>.voltage` | `null` for every slot (uses bias from the corresponding device file) | $\text{V}$ | Bias voltage of that slot's device, such as `field.dut1.voltage` |
| `field.<slot>.irradiation_flux` | `null` for every slot (uses irradiation fluence from the device file, or `0` if the device file has no `defect` block) | $\text{cm}^{-2}$ | Irradiation fluence of that slot's device ($1\ \text{MeV}$ neutron-equivalent fluence) |
| `deposit.g4setup.source` | `"toy/MIP_telescope"` (when not written, the source the `telescope` setup names, `beam/electron_5GeV_spread`) | None | Incident particle beam component name or path |
| `deposit.g4setup` | `{"name": "telescope", "source": "toy/MIP_telescope"}` | None | Geant4 beam-telescope setup component name or path |
| `deposit.events_per_job` | `1000` | events | Number of valid deposited events to record per job (mutually exclusive with `deposit.generated_per_job`) |
| `deposit.generated_per_job` | `null` (unused) | events | Total number of events generated from the beam source per job (mutually exclusive with `deposit.events_per_job`) |
| `deposit.generated_limit` | `10000000` | events | Maximum number of generated source events allowed to reach `events_per_job` |
| `deposit.edep_min` | `null` (no lower bound) | $\text{MeV}$ | Lower bound on deposited energy for recorded events |
| `deposit.edep_max` | `null` (no upper bound) | $\text{MeV}$ | Upper bound on deposited energy for recorded events |
| `deposit.fano` | `true` | None | Whether to enable Fano fluctuation sampling when converting deposited energy to ionized pairs |
| `deposit.plots` | `0` | events | Number of leading recorded events per job for which Geant4 geometry and track plots are drawn |
| `current.plots` | `0` | events | Number of leading recorded events per job for which carrier drift path and current plots are drawn |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Front-end amplifier and termination load component chain joined by `+` |
| `readout.sheet_resistance` | `null` (uses sheet resistance of the resistive layer in the device file) | $\Omega$ | Overrides the resistive-layer sheet resistance for devices containing `resistive_layer` |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | Pixel signal threshold-crossing level and threshold for adding neighboring pixels to a cluster |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | Pulse amplitude threshold for cluster seed pixels; events recorded by `trigger` in which a seed is found are marked `selected` (whether an event is recorded is decided by `trigger` according to the trigger conditions) |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | dimensionless | List of amplitude fractions for constant-fraction timing (`CFD`); each entry must lie in the open interval `(0, 1)` |
| `reconstruction.edge` | `null` (inherits `pulse_edge` written by the corresponding layer's `readout`) | None | Pulse edge direction on which thresholds act, `"rising"` or `"falling"` |
| `reconstruction.hits` | `"deposit"` | None | Source of hit pixels: `"signal"` takes digital waveforms recorded by `trigger` crossing `reconstruction.threshold`; `"deposit"` takes pixels with deposited electron-hole pairs (fast run); `null` is an error |
| `analysis.plots` | `10` | events | At most this many track-fit plots per scan point, taking the selected events job after job; a non-negative integer |


## Outputs

Test results are stored under `<project>/telescope/` in the DUT's project directory (such as `./<dut>/telescope/`); see [Architecture Overview](../architecture.md#results) for the storage layout. Each stage writes by input fingerprint to underlying nodes `<project>/telescope/nodes/<stage>/<node>/` (containing that stage's output files, stage plots, and `node.json`; one node per job from `deposit` through `reconstruction`, and one node per scan point for `analysis`), the upper layer generates per-scan-point symlink views at `<project>/telescope/points/latest/<point>/<stage>/<job>` (`points/latest/<point>/field` and `points/latest/<point>/analysis` are each a single symlink) and records the parameter table in `<project>/telescope/points.json`; each scan point's single-point statistical summary and distribution plots are stored in its own `analysis` node (view `<project>/telescope/points/latest/<point>/analysis/`), cross-point summaries and trend plots are written in the cross-point `across` node `<project>/telescope/nodes/across/<node>/`, which `analysis` in the generation of views links to, and those of the last whole run are read through `<project>/telescope/analysis` (via `points/latest/analysis`), while plots produced by each stage are placed in that stage's node outputs.

Shared field nodes for each telescope layer's device are stored under `field/nodes/<node>/` in that device's own project directory (such as `./<dut>/field/nodes/<node>/` and `./TAICHU3/field/nodes/<node>/`).

The main outputs written by each stage and by statistical analysis are:

- **Upstream stage nodes ([`deposit`](../stages/deposit.md) through [`reconstruction`](../stages/reconstruction.md))**: `deposit.h5` in the `deposit` node records energy deposition steps and ionized pairs across all $N$ planes (coordinates $\mu\text{m}$, time $\text{s}$, energy $\text{MeV}$, ionized pairs in pairs). In the job nodes, each layer separately stores its corresponding induced currents and net collected charge (`current.<position>.h5`, time $\text{s}$, current $\text{A}$, charge $\text{C}$), front-end readout analog voltage waveforms (`readout.<position>.h5`, time $\text{s}$, voltage $\text{V}$), digitized quantized-code waveforms (`digitizer.<position>.h5`, quantized integer codes `code` [`int16`, dimensionless] and conversion attributes `lsb_V` [$\text{V}$], `offset_V` [$\text{V}$], `sampling_period` [$\text{s}$], `bits` [bits]; see [`stages/digitizer.md`](../stages/digitizer.md) for the format), triggered recorded events (`trigger.h5`, dataset `event` [`int64`] of recorded event IDs), and per-event clustered hit positions ($\mu\text{m}$) and cluster sizes (count) (`reconstruction.<position>.h5`). In the signal mode, a slot with no deposit in the whole batch and no upstream trigger file has its `reconstruction.<position>` node record `events` `0` and write no file; when the upstream stage wrote a zero-row trigger file, `reconstruction.<position>` writes a zero-row table. The straight-track parameters are not here: they are in `events.h5` of `analysis`.
- **Spatial resolution statistics and plots ([`analysis`](../stages/analysis.md))**: `events.h5` holds one row per selected event with the job, the event, the track parameters `kx`, `bx`, `ky`, `by`, `chi2`, and the global hit positions and residuals of every layer. The total events `events` are the events that at least one slot's reconstruction table records: a slot without a file as above takes part as an empty table, the events the other slots record still count in `events` and are not selected for lack of a cluster on that layer; a job in which no slot recorded an event adds nothing, even when it deposited. `result.json` gives the total events `events`, the selected events `selected`, the selection rate `selection_rate` (`null` with no event), the slot order `slots` and roles `roles`, and `residual.<slot>.x` and `residual.<slot>.y`: the truncated-Gaussian fit results for the $x$ and $y$ residuals of each DUT, where `sigma` is the residual standard deviation $\sigma_{\text{Tol}}$ ($\mu\text{m}$); with too few selected events an entry holds only the event count and `error`, and with all residuals equal it records `degenerate`; the `residual_<slot>` plot draws the residual distributions and fit curves, and is not drawn with no selected event. With several scan points, the `across` node (read through `<project>/telescope/analysis/`) holds `points.json`, which records for every point, DUT and direction the `events`, with `sigma`, `sigma_error` and `sigma68` for a fit and `error` without one (and `degenerate` and `sigma` for a degenerate one). For a single numeric scanned key, and when at least one point has a fit with finite `sigma` and `sigma_error`, a `trend` plot draws each DUT's $\sigma$ against it, only at such points.

The `plots/` directory of each stage node contains the following plots (see [Plotting](../supports/figures.md) for conventions):

| Stage | Plot Name | Content | Count |
| --- | --- | --- | --- |
| deposit | `g4_geometry` | Geant4 geometry of the telescope and tracks of the first `deposit.plots` events | One per node |
| analysis | `track_job<job>_<event>` | Left: $x$-$z$; right: $y$-$z$. Cluster centroids of each layer (filled for reference layers, open for DUTs; the vertical bar is one pixel pitch, legend `Pixel pitch <pitch> μm`) and the fitted straight line from Eq. (2) (`z [mm]`, `x [μm]`, `y [μm]`); top title `Job <job>, event <event>: χ²/ndf = <chi2>/<ndf>`, with $2(N_{\text{ref}}-2)$ degrees of freedom | At most `analysis.plots` selected events, job after job |
| analysis | `residual_<slot>` | Left: $r_x$; right: $r_y$. DUT residual distributions (`Residual x [μm]`, `Events`) with Gaussian fit curves and $\sigma_{\text{Tol}}$ labeled | One per DUT |

## Single-layer strip angle (`raser telescope joint-strip`)

`raser telescope joint-strip` runs no chain. It reads the waveforms of one to three adjacent strips of one strip layer and estimates the projected track slope across the strips, $q = \mathrm{d}x/\mathrm{d}z$ (also as the angle $\arctan q$ in degrees); every estimator except `difference-peak` and `difference-waveform` also estimates the transverse entrance position ($\mu\text{m}$). The features and estimators are `strip_angle/` of [statistical analysis](../core/analysis.md); this command handles the dataset manifest, the labels, calibration and scoring.

### Input

The waveform manifest is one JSON file:

~~~json
{
  "schema": "raser-joint-strip-dataset-v1",
  "kind": "strip",
  "response_id": "<64 lowercase hexadecimal SHA256 characters>",
  "waveform_kind": "frontend_mV",
  "channels": ["1", "2", "3"],
  "positions_um": [[-20, 0], [0, 0], [20, 0]],
  "entrance_reference_um": 0,
  "entrance_z_um": 0,
  "events": [
    {"event_id": "run1-event1", "particle_id": "particle1", "waveforms": "events/event1.npz"}
  ]
}
~~~

- `channels` lists one to three strips and `positions_um` their $(x, y)$ ($\mu\text{m}$), with strictly increasing $x$ and equal $y$; L, C and R are `1`, `2` and `3`.
- With `waveform_kind` `frontend_mV`, each NPZ gives `frontend_time_s_<strip>` ($\text{s}$) and `frontend_mV_<strip>` (signed $\text{mV}$) for each strip; with `current_A`, `time_s_<strip>` and `current_A_<strip>`. Only the listed strips are read, and the waveform hash covers only them.
- `response_id` identifies the device, field, source, transport and front-end settings that produced the waveforms; calibration and prediction require identical `response_id`, `waveform_kind`, `channels`, `positions_um`, `entrance_reference_um` and `entrance_z_um`. The entrance position is relative to `entrance_reference_um`, on the plane $z$ = `entrance_z_um`.
- `particle_id` defaults to `event_id`. Readout, noise or transport variants of one particle share one `particle_id`. A repeated event ID, waveform hash or `particle_id` between the training, interval-calibration and prediction sets is an error.

The truth is in a separate label file that covers exactly the events of the manifest:

~~~json
{"events": {"run1-event1": {"slopes": [0.12], "entrance_um": [-1.0], "projected_cell_crossings": ["2"]}}}
~~~

`slopes` and `entrance_um` hold one finite value each; `projected_cell_crossings` lists the strips the straight track crosses by pitch and is used only to group `evaluate`.

### Subcommands and options

| Subcommand | Required | Optional | Does |
| --- | --- | --- | --- |
| `features` | `--dataset`, `--output` | `--estimator`, `--feature-config` | writes the per-event feature table |
| `calibrate` | `--dataset`, `--labels`, `--output` | `--estimator` (default `template`), `--feature-config`, `--interval-dataset`, `--interval-labels`, `--representation` (`summary` or `waveform`, default `waveform`), `--seed` (default `20261120`), `--epochs` (default `220`) | trains and saves a model `.npz` |
| `predict` | `--dataset`, `--model`, `--output` | none | gives a candidate for each event of the manifest |
| `evaluate` | `--dataset`, `--labels`, `--model`, `--output` | none | as `predict`, and scores against the truth |

`--output` must be a file that does not exist. `predict` and `evaluate` choose the estimator from the type stored in the model. `--feature-config` is a JSON file whose keys are fields of `FeatureConfig` (`JointFeatureConfig` for the template); keys left out take their defaults: for the template the noise floor of `frontend_mV` input is `noise_floor`, default `0.001` $\text{mV}$, and that of `current_A` input is `current_noise_floor_A`, default `1e-12` $\text{A}$. A `noise_floor` in the config of `current_A` input is an error that points to `current_noise_floor_A`.

| `--estimator` | Readout | Estimate |
| --- | --- | --- |
| `difference-peak` | exactly strips `1`, `2`, `3` | slope from the signed extremum of R−L by a linear calibration |
| `difference-waveform` | as above | slope from the `shape_samples` points of the R−L waveform by ridge regression |
| `ridge` | C, L+C, C+R or L+C+R | slope and entrance position; `--representation summary` uses 20 summary values in this order: the negative-lobe area fractions of L, C, R, the positive-lobe area fractions of L, C, R, the peak fractions of L, C, R, `time_C_minus_L_ns`, `time_R_minus_C_ns`, the 20–80 % rise times of L, C, R, the timing-valid flags of L, C, R, then `log_total_peak`, `log_minimum_timing_snr`, `active_channel_count`; `waveform` inserts after the first 17 the 4 combined shape moments (`odd_mean`, `odd_first_moment`, `even_mean`, `even_first_moment`) and `shape_samples` points each of L, C, R, still ending with those 3 values |
| `mlp` | as `ridge` | the inputs of `ridge`, one layer of 24 tanh units |
| `template` | L+C, C+R or L+C+R | joint response template giving angle and position candidates, 68 % and 95 % joint regions and a strict decision; `calibrate` also needs an independent `--interval-dataset` and `--interval-labels` |

The regressions accept only `frontend_mV`. Every estimator reads one of the adjacent views listed in the table; when the `channels` of the manifest (for the template's `calibrate`, also of the interval manifest) are another combination (for example L and R only, a differential method one channel short, or the template on one channel), `features` and `calibrate` raise an error listing the views the estimator allows. Another readout view (for example L+C instead of L+C+R) needs its own model.

### Training and acceptance conditions

- Pulses and alignment: the baseline window is $[-10, -1]$ ns and the signal window $[-0.5, 5]$ ns. A channel has a pulse only when two conditions hold: its peak in the signal window reaches 5 times its baseline noise (taken no lower than the noise floor), and before the peak the signal window holds a rising edge through half height, that is, two adjacent samples of which the first is below half the peak and the second is not. A channel whose peak is high enough but whose window holds no such edge (for instance a pulse already past half height at the start of the signal window) has no pulse. An event is usable when at least one channel has a pulse. The channels are aligned on the half-height time of the largest pulse; the regressions take 32 points per channel over $[-0.3, 2.5]$ ns after it, divided by the sum of the channel peaks, and the template 256 points per channel over $[-0.5, 4.5]$ ns, divided by the sum of the largest absolute values of the channels. A channel missing from a regression view fills its L, C or R place with an all-zero waveform.
- Regression training: inputs and labels are standardized with the mean and standard deviation of the training set (standard deviation no lower than $10^{-6}$), and inputs are clipped to $\pm 8$; `difference-peak` is the exception, with inputs neither standardized nor clipped and an unpenalized least-squares fit. `difference-waveform` and `ridge` use ridge regression with penalty 0.1 and an unpenalized intercept. `mlp` is a network of one hidden layer of 24 tanh units, trained by Adam with learning rate 0.003 and batch size 64, for `--epochs` epochs with the random seed `--seed`.
- Template training: the labels must be a Cartesian product of slopes and entrance positions with at least 3 values each; points along one coupled slope-position curve are an error. At least 16 training events must be usable. Grid points with fewer than 8 usable repeats are dropped and recorded in the model, and at least 6 non-collinear points must remain. A principal-component analysis of the pulse shapes of the training events alone keeps at most 24 components.
- Interval calibration: events with unusable features or a truth outside the response domain are left out. The response domain is the area that the Delaunay triangulation of the grid points kept after dropping covers in the slope-position plane, that is, the convex hull of those points; once a corner point is dropped it is smaller than the original grid. The 68 % and 95 % joint regions and the 99 % response-support cut are split-conformal quantiles; the 99 % one needs at least 99 counted events and is an error with fewer.
- Strict acceptance (status `ok`): the best-fit distance is within the 99 % response-support cut, else `outside_response_support`; the 95 % joint region is one connected piece, else `multiple_joint_solutions`; and the lower and upper ends of its slope intervals do not touch the smallest and largest slope of the kept points, nor those of its position intervals the smallest and largest position of the kept points (a difference below $10^{-8}$ counts as touching), else `support_limited_joint_region`. Only these extremes of the two axes are compared: a diagonal edge that dropping points adds to the response domain is not an edge, and an interval touching it is not judged limited.
- Integral units: $\text{fC}$ for `current_A` input; $\text{mV}\cdot\text{ns}$ for `frontend_mV` input, a proxy of charge that needs a separate front-end transfer calibration to become one.
- Error statistics: the angle RMSE is $\sqrt{\overline{(\hat\theta - \theta)^2}}$, averaged over the events with a candidate only, and for the `accepted` part of the template over the strictly accepted events only; the candidate fraction and the joint coverage `joint_coverage_on_inputs` divide by all input events.

### Outputs

- `features`: JSON with the feature values of each event, whether it is usable, and why not.
- `calibrate`: a model `.npz` with the numerical parameters, the feature settings, the manifest contract above, the identities and hashes of the training (and interval-calibration) events, and the SHA256 of the source files used (the features, the model, `metrics.py` that scores, and the workflow itself). Once a source file changes, `predict` and `evaluate` refuse the model, which must be calibrated again.
- `predict`: JSON with one row per input event holding its status and candidate (slope, angle, entrance position); `strict_accepted` is `null` for the regressions, and the template adds the joint regions and the strict decision, keeping the candidate and the reason when the decision fails.
- `evaluate`: the content of `predict` plus `evaluation`. The regressions give the angle RMSE, bias, standard deviation, 90 % quantile of the absolute error and the entrance-position RMSE, also grouped by the number of `projected_cell_crossings`; the template gives the accepted count, the count of each rejection reason among the events not accepted (`rejection_reasons`, without the accepted ones), angle and position errors of all and of accepted candidates, and the joint coverage and region widths at each confidence level; each group by the crossed strips (`truth_only_evaluation_strata`, such as `projected_cells_12`) gives the same quantities. There are three denominators: the candidate fraction and `joint_coverage_on_inputs` divide by all events of the manifest (of the group, within a group); errors are averaged over the events with a candidate only, and the `accepted` part over the strictly accepted events only; region widths are averaged over the events with a joint region only, and `joint_coverage_with_region` divides by the number of those events only.
