# Proton Imaging (`apps/pimg`)

`pimg` (Proton Imaging, in the `raser_app` package) is an application for proton radiography and computed tomography. It inherits [`chain.Chain`](../stages/README.md#experiment-classes-that-run-the-chain), and every slot is a reference device: three silicon pixel tracking layers on each side (`front1`–`front3`, `rear1`–`rear3`, sharing the reference device `pCT_tracker`) enclose a head phantom (setup `head_phantom`), followed by a polystyrene calorimeter (slot `calorimeter`, reference device `pCT_calorimeter`, `direct_edep = true`). Each tracking layer takes its hits from one of three tiers, `"deposit"`, `"charge"` or `"signal"`, set by `reconstruction.hits` or by the per-layer override `reconstruction.<layer>.hits`. It outputs the proton track positions, the energy loss and the 2D water-equivalent path length (WEPL) map after the protons cross the head phantom.

## Setup and Standard Practice

In single-particle tracking proton imaging (Proton Radiography / Proton CT), the standard setup mirrors a beam telescope: front and rear position-sensitive tracking detectors (front/rear trackers) followed by a downstream residual energy/range detector, with the imaged object (such as a human head phantom) placed between the front and rear tracking arms. When a high-energy proton beam (typically $150\ \text{MeV}$ to $250\ \text{MeV}$ kinetic energy) passes through the head phantom, the upstream tracking layers measure each proton's entrance position $\mathbf{r}_{\text{in}}$ and direction, the downstream tracking layers measure its exit position $\mathbf{r}_{\text{out}}$ and scattering angle, and the residual energy detector measures the exit kinetic energy $E_{\text{out}}$. Integrating the energy loss along the path reconstructs the water-equivalent path length (WEPL) of the object on the projection plane $(x, y)$:

$$\Delta E = E_{\text{in}} - E_{\text{out}}, \qquad \text{WEPL}(x, y) = \int_{\text{MLP}} \rho_{s}(\mathbf{r})\,dl = \int_{E_{\text{out}}}^{E_{\text{in}}} \frac{dE}{S_{\text{water}}(E)} \tag{1}$$

where:

- $E_{\text{in}}$, $E_{\text{out}}$: proton kinetic energy entering the head phantom (the beam energy minus the deposits in `front1`–`front3`) and leaving it (the sum of the deposits in `rear1`–`rear3` and `calorimeter`), $\text{MeV}$; $\Delta E$ is the energy lost by the proton in the phantom, $\text{MeV}$;
- $dl$: path element along the proton path (MLP, most likely path), $\text{mm}$;
- $\rho_{s}(\mathbf{r}) = S(\mathbf{r}, E) / S_{\text{water}}(E)$: relative stopping power (RSP) of the tissue material at position $\mathbf{r}$ relative to liquid water (dimensionless), where $S(\mathbf{r}, E)$ is the linear stopping power of the tissue material at that position, $\text{MeV/mm}$;
- $S_{\text{water}}(E) = -(dE/dl)_{\text{water}}$: linear stopping power of protons in liquid water, $\text{MeV/mm}$;
- $\text{WEPL}(x, y)$: water-equivalent path length along the proton path at projection coordinates $(x, y)$ ($\text{mm}$), $\text{mm}$, integrated numerically by `wepl` of [`core/analysis`](../core/analysis.md#water-equivalent-path-length).

In RASER's `pimg`, the default setup `head_phantom` places in vacuum, along the beam: three front tracking layers `front1`–`front3` ($50\ \text{mm}$ pitch); a simplified FORBILD head phantom `head` of two concentric ellipsoid shells (skull of water at $1.80\ \text{g/cm}^3$ outside, brain of water at $1.05\ \text{g/cm}^3$ inside; the beam runs along $z$, the $z$ semi-axes are $96\ \text{mm}$ and $90\ \text{mm}$, and the WEPL on the beam axis is $2 \times 6 \times 1.80 + 2 \times 90 \times 1.05 = 210.6\ \text{mm}$); three rear tracking layers `rear1`–`rear3`; and the calorimeter `calorimeter`. The beam is `beam/proton_field`: $200\ \text{MeV}$ protons with transverse aim half-widths `par_randx = 40498 um` and `par_randy = 161049 um`; for straight rays the beam envelope stays within the active area of the tracking layers through the back face of `rear3`. The physical paradigm and detector systems of proton radiography and tomography are reviewed in Ref. [1] (R. P. Johnson, “Review of medical radiography and tomography with proton beams”, *Rep. Prog. Phys.* 81 (2018) 016701, doi:10.1088/1361-6633/aa8b1d).

Limitation: the beam envelope is chosen within the active area for straight rays only. Multiple Coulomb scattering carries protons near the edge of the active area out of the rear layers; since `deposit.require` takes all seven slots, those protons are dropped whole, and the bins along the edge of the map hold fewer protons. The tracking layer half-width in $x$ is $44.004\ \text{mm}$, only $3.5\ \text{mm}$ more than the beam on the aim plane where the half-widths are given (the front face of `front1`), and $13.9\ \text{mm}$ more in $y$; the beam diverges from its source, so at the back face of `rear3` the straight-ray envelope fills the active area with less than $1\ \mu\text{m}$ to spare in either direction, and the edge band lost to scattering comes mainly from the downstream layers.

Limitation: $E_{\text{out}}$ is the sum of the deposits in the three rear layers and the calorimeter, an estimate of the residual kinetic energy that holds when the proton stops in the calorimeter and leaves all its energy there. In a 2000-proton run with the $255\ \text{mm}$ polystyrene calorimeter and $200\ \text{MeV}$ beam (1974 valid events kept under 2 mm binning), the 601 kept events passing outside the head phantom have a median per-event residual of zero to $0.01\ \text{mm}$ precision ($0.00\ \text{mm}$; 225/601 exact zero and 438/601 zero to $0.01\ \text{mm}$), showing no combined median energy-closure offset from the six silicon tracking layers and calorimeter on these kept events. Inside the phantom, inverting with pure electronic ICRU-90 Bethe stopping power shows a small positive residual against the straight-ray analytic value (for example, $+0.63\ \text{mm}$ median per-event residual over 1296 brain events kept under 2 mm binning; for the 52 kept events within $r \le 15\ \text{mm}$, measured median $210.02\ \text{mm}$ vs analytic median $209.71\ \text{mm}$, a difference of medians of $+0.31\ \text{mm}$ and median per-event residual of $+0.45\ \text{mm}$), which may arise physically from multiple Coulomb scattering path lengthening and invisible nuclear-reaction losses (escaping secondaries and nuclear binding energy) under Geant4 `FTFP_BERT`.

Limitation: `wepl.center_mm` in `result.json` is the median WEPL of the single central bin `(0, 0)` of width `analysis.wepl_bin`. Over the full field (nominal $81 \times 322\ \text{mm}^2$ beam aim plane at `front1`, projected span $\approx 84.9 \times 335.7\ \text{mm}^2$ at the head centre), low total statistics leave individual bins with very few protons: in the 2000-proton run with $2\ \text{mm}$ bins, the central bin `(0, 0)` receives only 1 proton, where $\sigma_{\text{MAD}} = 0$ and the $5\,\sigma_{\text{MAD}}$ filter cannot reject a low-$E_{\text{out}}$ tail event ($222.98\ \text{mm}$ vs $210.59\ \text{mm}$ analytic). Re-binning the same 1983 valid events with `analysis.wepl_bin = 20.0` mm and fresh per-bin $5\,\sigma_{\text{MAD}}$ filtering cuts 3 of 28 events in the central bin and keeps 25, giving a measured median of $209.97\ \text{mm}$ vs $210.30\ \text{mm}$ analytic (difference of medians $-0.33\ \text{mm}$, median per-event residual $-0.17\ \text{mm}$). Increase total proton statistics or widen `analysis.wepl_bin` when a stable per-bin central WEPL is needed. The built-in template now uses `deposit.events_per_job = 5000` and `analysis.wepl_bin = 5.0` so that the projection bins over the whole field hold enough protons and the map inside the head phantom stays continuously readable.

## Stages and Components Used

### Stages

- [`field`](../stages/field.md): solves or reuses the field node of `tracker` only when at least one tracking layer takes the `"charge"` or `"signal"` tier; with every tracking layer on `"deposit"`, `field` does not run. `calorimeter` is a `direct_edep` slot and has no field.
- [`deposit`](../stages/deposit.md): Geant4 simulates the deposit steps of the proton beam through `front1`–`front3`, `head`, `rear1`–`rear3` and `calorimeter`. The `pCT_tracker` slots make electron-hole pairs by silicon ionization; `calorimeter` records the deposited energy only, with `0` pairs.
- [`current`](../stages/current.md): runs only for tracking layers on the `"charge"` or `"signal"` tier; not for `calorimeter`.
- [`readout`](../stages/readout.md), [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md): run only for tracking layers on the `"signal"` tier; not for `calorimeter`.
- [`reconstruction`](../stages/reconstruction.md): shares the 2D pixel clustering of [`telescope`](../bench/telescope.md). The `"deposit"` tier takes the pixels the deposits lie in, `"charge"` the net collected charge of the pixels, `"signal"` the digitized waveforms recorded by `trigger`. By default `reconstruction.hits = "deposit"`, and `reconstruction.<layer>.hits` (`front1`–`rear3`) inherits it when `null`; `calorimeter` is not reconstructed.
- The analysis of `pimg` (`raser_app.pimg.analysis`): gathers `deposit.h5` and the six `reconstruction.<layer>.h5` of all jobs of a scan point. The beam must be a single monoenergetic proton source of `kind = "beam"` (`par_type` and `par_energy` as scalars or one-element lists; other kinds, non-protons, several particles, decay sources, non-positive energies and energies beyond the floating-point range are refused). The analysis selects protons with exactly `1` cluster in each of the six layers and extrapolates the line fitted to the three front clusters to the $z$ of the head centre to get $(x, y)$ ($\text{mm}$); the three rear layers only require one cluster each and give the residuals, take no part in the position, and no two-arm most likely path (MLP) is used. $E_{\text{in}}$, $E_{\text{out}}$ and the WEPL come from the deposits of the layers and the calorimeter. A proton failing $10\ \text{MeV} \le E_{\text{in}} \le 250\ \text{MeV}$ and $10\ \text{MeV} \le E_{\text{out}} \le E_{\text{in}} + 10^{-9}\ \text{MeV}$ has no WEPL ($10$ and $250\ \text{MeV}$ bound the integration of `wepl`); it is counted in `wepl.invalid` of `result.json` and enters no bin, and the other protons of its job are computed as usual. The other protons go into 2D bins of width `analysis.wepl_bin`; in each bin, protons beyond $5\,\sigma_{\text{MAD}}$ of the median $E_{\text{out}}$ are cut, and the colour of the bin is the median of the kept protons. A grid of more than `20000000` cells is an error asking for a larger `analysis.wepl_bin`. A job that recorded no event adds no proton; when no job has an event, the maps are empty and `wepl.center_mm` is `null`. The 2D projection maps carry the titles `Proton CT: Water-Equivalent Path Length (WEPL)` and `Proton CT: Energy Loss in Head Phantom`, and the black inner and outer outlines of the head are labelled `Skull boundary`; the single-proton track pictures label the front layers, rear layers, and fitted line as `Front tracker`, `Rear tracker`, and `Incoming track (front fit)`, and the vertical bar on a cluster is one pixel pitch (legend `Pixel pitch 228 μm`). The light grey translucent band of the head is drawn per event: when the line fitted to the three front layers crosses the outer surface of the head (read from the layout geometry: the outermost ellipsoid, the outer radius of a tube, or the sides of a box), the band covers only the `z` range over which the line is inside that surface, with the legend `Head phantom on this track` and the top title `pimg event <event>: incoming track crosses the head phantom`; when the line does not cross the head no band is drawn and the top title is `pimg event <event>: incoming track passes outside the head phantom`. The long side of a 2D projection map takes the long side of a panel ($6$ inches), and its color bar stays next to the map.

### Components

- [Detector components (`components/device`)](../components/device.md): `pCT_tracker.json` (a silicon tracking layer of $386 \times 1535$ pixels at $228\ \mu\text{m}$ pitch, $400\ \mu\text{m}$ thick, active area $88.008 \times 349.980\ \text{mm}^2$) and `pCT_calorimeter.json` (a polystyrene calorimeter, `"direct_edep": true`).
- [Energy deposition components (`components/deposit`)](../components/deposit.md): the proton beam `beam/proton_field.json` and the head phantom setup `head_phantom.py`.
- [Front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), [trigger components (`components/trigger`)](../components/trigger.md): read only when a tracking layer takes the `"signal"` tier.

## Running and Configuration

All slots of `pimg` are reference devices: the command names no device, and the configuration has no top-level `"device"` (see [Command-Line Interface](../cli.md#commands) for CLI usage):

```bash
raser pimg
```

The experiment configuration lives in `./pimg/config.json`, one section per stage; `config.json` of the built-in template `pimg` writes all eight sections. Before the jobs start, two things are checked: `deposit.require` must take all seven slots (`"all"` or an equivalent `AND` expression such as `"front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 AND calorimeter"`; `"any"` and expressions that allow a missing slot are refused), and the beam must be a single monoenergetic proton source. Limitation: the built-in `pCT_tracker.json` has no field mesh yet, so the tracking layers can take only the `"deposit"` tier for now.

The keys of `config.json` of the built-in template `pimg` most relevant to this page:

```json
{
  "workflow": "pimg",
  "deposit": {
    "g4setup": {
      "name": "head_phantom",
      "source": "beam/proton_field"
    },
    "events_per_job": 5000,
    "require": "front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 AND calorimeter"
  },
  "reconstruction": {
    "hits": "deposit",
    "front1.hits": null,
    "rear3.hits": null
  },
  "analysis": {
    "wepl_bin": 5.0,
    "plots": 10
  }
}
```

The main configuration keys a user can set are listed below. "Example value" is the value written in `config.json` of the built-in template `pimg`; when `config.json` lacks a key in use, an error names the missing "section.key":

| Section.key | Example value | Unit | Meaning |
| --- | --- | --- | --- |
| `field.tracker.voltage`, `field.tracker.irradiation_flux` | `null`, `null` | $\text{V}$, $\text{neq/cm}^2$ | Bias and irradiation fluence of the tracking layers, read only when a tracking layer takes `"charge"` or `"signal"` |
| `deposit.g4setup` | `{"name": "head_phantom", "source": "beam/proton_field"}` | none | Head phantom setup and proton beam |
| `deposit.events_per_job` | `5000` | events | Number of protons generated per job; the template uses `5000` so that `5 mm` bins hold enough protons |
| `deposit.require` | `AND` of the seven slots | none | Event recording condition; must take all seven slots |
| `deposit.<slot>.edep_min`, `deposit.<slot>.edep_max` | Omitted (inherits global bounds) | $\text{MeV}$ | Deposited-energy window of each slot (`front1`–`rear3`, `calorimeter`); explicit `null` clears that bound |
| `reconstruction.hits` | `"deposit"` | none | Default hit tier of the six tracking layers: `"deposit"`, `"charge"` or `"signal"` |
| `reconstruction.<layer>.hits` | `null` | none | Hit tier of one tracking layer (`front1`–`rear3`); `null` inherits `reconstruction.hits` |
| `reconstruction.charge_threshold_fC`, `reconstruction.seed_charge_threshold_fC` | `null`, `null` | $\text{fC}$ | Pixel and seed thresholds of the `"charge"` tier, required when a layer takes `"charge"` |
| `reconstruction.threshold`, `reconstruction.amplitude_threshold` | `10.0`, `10.0` | $\text{mV}$ | Waveform threshold and seed amplitude threshold of the `"signal"` tier |
| `analysis.wepl_bin` | `5.0` | $\text{mm}$ | Bin width of the 2D WEPL and energy-loss maps; a positive finite number; the template uses `5.0` with `events_per_job = 5000` so that the map inside the head phantom stays continuously readable |
| `analysis.plots` | `10` | pictures | Number of single-proton track pictures `track_job<job>_<event>`, counted over all jobs in job order; a non-negative integer |

## Output

Results are stored under `./pimg/` (see [Architecture Overview](../architecture.md#results) for the storage layout): per-stage nodes are stored by input fingerprint under `./pimg/nodes/<stage>/<node>/` (each carrying a `node.json`; one node per job from `deposit` through `reconstruction`, and one node per scan point for `analysis`), symlink views named by scan point are placed at `./pimg/points/latest/<point>/<stage>/<job>` (`points/latest/<point>/analysis` is a single symlink), and the parameter table is written to `./pimg/points.json`. The analysis node is named by the jobs of the scan point together with the two settings of the `analysis` section; another bin width or number of pictures is another node. `pimg` writes no summary across scan points, so there is no `across` node and no `./pimg/analysis`; once every point of the run has its analysis node, `points/latest` is switched to this generation.

The output data files and images:

| File | Written by | Content | Units |
| --- | --- | --- | --- |
| `deposit.h5` | [`deposit`](../stages/deposit.md) | Deposit steps and ionization pair counts of the seven slots (`0` pairs for `calorimeter`) | Coordinates $\mu\text{m}$, time $\text{s}$, energy $\text{MeV}$ |
| `reconstruction.<layer>.h5` | [`reconstruction`](../stages/reconstruction.md) | The 2D pixel cluster event table of each of the six tracking layers (`event`, `selected`, `clusters`, `cluster_x`, `cluster_y`, and others) | Coordinates $\mu\text{m}$ |
| `events.h5` | `pimg` analysis | All selected protons of the scan point: `job`, `event`, `x_mm`, `y_mm`, `e_in`, `e_out`, `delta_e`, `wepl_mm` (`NaN` without a WEPL), `kept` | Coordinates and WEPL $\text{mm}$, energy $\text{MeV}$ |
| `result.json` | `pimg` analysis | `wepl.center_mm` (median WEPL of the central bin `(0, 0)`, `null` when it keeps no proton), `wepl.invalid` (number of protons without a WEPL), `wepl.protons_per_bin` (`min` and `median` of the kept protons per bin) | $\text{mm}$, count |
| `plots/wepl.{png,pdf}`, `plots/energy_loss.{png,pdf}`, `plots/residual_energy.{png,pdf}`, `plots/track_job<job>_<event>.{png,pdf}` | `pimg` analysis | 2D WEPL and energy-loss maps (with titles and the inner and outer outlines of the skull labelled `Skull boundary`), histogram of kept and cut $E_{\text{out}}$, single-proton track pictures (legend `Front tracker`, `Rear tracker`, `Incoming track (front fit)`, `Pixel pitch 228 μm`, a light grey band `Head phantom on this track` over the `z` range in which the incoming line is inside the head, and a top title that says whether the incoming line crosses the head) | $\text{mm}$, $\text{MeV}$, $\mu\text{m}$ |
