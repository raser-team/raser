# Hydrogen–Boron Fusion (`apps/hbf`)

`hbf` (Hydrogen–Boron Fusion, $\text{p}\text{–}{}^{11}\text{B}$, in the `raser_app` package) is a dedicated application for $\alpha$-particle diagnostics in laser- or accelerator-driven hydrogen–boron fusion. Centered on a SiC AC-LGAD (silicon carbide AC-coupled low-gain avalanche detector) pixel device, it reads [detector components (`components/device`)](../components/device.md), [energy deposition components (`components/deposit`)](../components/deposit.md), [front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), and [trigger components (`components/trigger`)](../components/trigger.md), and executes all eight stages in sequence—[`field`](../stages/field.md), [`deposit`](../stages/deposit.md), [`current`](../stages/current.md), [`readout`](../stages/readout.md), [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md), [`reconstruction`](../stages/reconstruction.md), and [`analysis`](../stages/analysis.md)—outputting the hit-time and flux distributions of fusion $\alpha$ particles across the pixel array.

## Setup and Standard Practice

In laser- or proton-beam-driven aneutronic hydrogen–boron fusion ($\text{p} + {}^{11}\text{B} \to 3\alpha + 8.68\ \text{MeV}$) experiments, wide-bandgap silicon carbide (4H-SiC) detectors—resistant to strong electromagnetic pulses, radiation-hard, and visible-blind—are arranged around the target chamber. Using the time-of-flight (ToF) method together with pixelated spatial readout, they simultaneously measure the arrival times and angular flux distributions of multi-$\text{MeV}$ fusion $\alpha$ particles to characterize fusion yield and energy spectra.

In RASER's `hbf`, the fusion source `fusion/pB11_alpha` is sampled by `raser_app.hbf.spectrum.alpha_energies` via the two-step sequential decay $\text{p} + {}^{11}\text{B} \to {}^{12}\text{C}^* \to \alpha_1 + {}^{8}\text{Be}^* \to 3\alpha$: the proton laboratory kinetic energy is $T_p = 0.675\ \text{MeV}$ (populating the $16.576\ \text{MeV}$, $J^\pi = 2^-$, $T = 1$ resonance of ${}^{12}\text{C}^*$ [2, 3]); the intermediate ${}^{8}\text{Be}^*$ follows a Breit–Wigner distribution around its first excited $2^+$ state at $E_x = 3.03 \pm 0.01\ \text{MeV}$ with c.m. full width $\Gamma = 1.513 \pm 0.015\ \text{MeV}$ [4]; the ground-state $\alpha_0$ channel is omitted because $2^- \to 0^+ + 0^+$ is parity-forbidden, and decay directions are isotropic and integrated over the full $4\pi$ solid angle (giving a $4\pi$-integrated laboratory-frame spectrum rather than the differential spectrum at a single detector polar angle, without the $\ell = 3$ angular correlation of Ref. [5]); nuclear masses are derived from AME2020 atomic masses [6] and CODATA 2018 constants [7] (giving $Q = 8.682\ \text{MeV}$, with the primary $\alpha$ peaking near $4.1\ \text{MeV}$ and the 200 equal-probability quantiles spanning `0.0609` to `6.3229 MeV`). These $\alpha$ particles travel from the fusion target source toward a SiC AC-LGAD pixel device at distance $L_{\text{ToF}}$. The $\alpha$-particle hit time $t_{\text{hit}}$ measured by pad $k$, the kinetic energy $E_{\text{ToF}}$ it gives back, and the particle flux $\Phi_k(t)$ within time bin $[t, t + \Delta t)$ are:

$$\text{p} + {}^{11}\text{B} \longrightarrow 3\,{}^{4}\text{He} + 8.68\ \text{MeV}, \qquad t_{\text{hit}} = t_{0} + \frac{L_{\text{ToF}}}{\beta c}, \quad \beta = \sqrt{1 - \left(\frac{m_{\alpha} c^2}{m_{\alpha} c^2 + E_{\alpha}}\right)^2}, \qquad E_{\text{ToF}} = m_{\alpha} c^2 \left(\frac{1}{\sqrt{1 - \left(\frac{L_{\text{ToF}}}{c\,(t_{\text{hit}} - t_0)}\right)^2}} - 1\right), \qquad \Phi_k(t) = \frac{N_k(t,\, t + \Delta t)}{A_k\,\Delta t} \tag{1}$$

where:

- $t_0$: fusion reaction time, $\text{s}$, $0$ in the simulation; $L_{\text{ToF}}$ is the flight distance from the target source to the entrance surface of the pixel device, $\text{m}$ (only axial setups with pure `gap` items between `source` and an untilted first slot and no custom `source.at`/`towards` are accepted, otherwise an error is raised);
- $m_{\alpha} c^2$, $E_{\alpha}$: rest energy ($3727.379\ \text{MeV}$) and kinetic energy of the $\alpha$ particle, $\text{MeV}$; $c = 299792458\ \text{m/s}$. The non-relativistic $L_{\text{ToF}}\sqrt{m_{\alpha}/2E_{\alpha}}$ is $29$ to $70\ \text{ps}$ short over $1\ \text{m}$ at $1$ to $5.8\ \text{MeV}$;
- $t_{\text{hit}}$: hit time of the $\alpha$ particle, the threshold-crossing time `ToA` of the hit pad (the pad of the largest amplitude), $\text{s}$; $E_{\text{ToF}}$ is the kinetic energy it gives over the flight distance, $\text{MeV}$;
- $N_k(t, t + \Delta t)$: number of hits on pad $k$ in the time bin $[t, t + \Delta t)$, count, that is the hits with $t \le t_{\text{hit}} < t + \Delta t$; a hit exactly on an edge counts in the bin to its right and the latest hit lies in the last bin; each event is one $\alpha$ and gives one hit, pile-up is not handled; a hit without `ToA` counts in `hits` but not in $N_k$;
- $A_k$: area of pad $k$, $\text{cm}^2$: the RC nodes it covers in `resistive_layer.pads` of the device file times the $p_x p_y$ of a node ($\mu\text{m}^2$) times $10^{-8}$;
- $\Delta t$: time-bin width for flux statistics, $\text{s}$;
- $\Phi_k(t)$: $\alpha$-particle flux on pad $k$ at time $t$, calculated from the hit count at the scan point, the pad area, and the bin width, $\text{cm}^{-2}\cdot\text{s}^{-1}$.

Avalanche multiplication in the SiC AC-LGAD device is calculated by `CalCurrentGain` in [`core/current`](../core/current.md) (with the 4H-SiC `"Hatakeyama"` impact ionization model), and the charge-sharing network of the resistive layer and dielectric coupling layer is built by `device_grid` in [`core/field/circuit_parameters.py`](../core/field.md). References:

- [1] L. Giuffrida et al., “High-current stream of energetic $\alpha$ particles from laser-driven proton-boron fusion”, *Phys. Rev. E* 101 (2020) 013204, doi:10.1103/PhysRevE.101.013204 ($\alpha$-particle generation and SiC time-of-flight diagnostics in proton–boron fusion).
- [2] J. H. Kelley, J. E. Purcell, C. G. Sheu, “Energy levels of light nuclei $A = 12$”, *Nucl. Phys. A* 968 (2017) 71–253, Table 12.19, doi:10.1016/j.nuclphysa.2017.07.015 ($16.576\ \text{MeV}$, $2^-$ state of ${}^{12}\text{C}$).
- [3] H. W. Becker, C. Rolfs, H. P. Trautvetter, “Low-energy cross sections for $^{11}\text{B}(p, 3\alpha)$”, *Z. Phys. A* 327 (1987) 341–355, doi:10.1007/BF01284459 (cross section and channels at the $T_p = 0.675\ \text{MeV}$ resonance).
- [4] D. R. Tilley et al., “Energy levels of light nuclei $A = 8, 9, 10$”, *Nucl. Phys. A* 745 (2004) 155–362, Table 8.9, doi:10.1016/j.nuclphysa.2004.09.059 (${}^{8}\text{Be}$ $2^+$ state at $3.03 \pm 0.01\ \text{MeV}$, $\Gamma_{\text{c.m.}} = 1513 \pm 15\ \text{keV}$).
- [5] S. Stave et al., “Understanding the $^{11}\text{B}(p,\alpha)\alpha\alpha$ reaction at the 0.675 MeV resonance”, *Phys. Lett. B* 696 (2011) 26–29, doi:10.1016/j.physletb.2010.12.015 (sequential decay, parity-forbidden $\alpha_0$ from $2^-$, and the $\ell = 3$ angular correlation).
- [6] M. Wang et al., “The AME 2020 atomic mass evaluation (II)”, *Chin. Phys. C* 45 (2021) 030003, doi:10.1088/1674-1137/abddaf (${}^{1}\text{H}$, ${}^{4}\text{He}$, ${}^{8}\text{Be}$, and ${}^{11}\text{B}$ atomic masses).
- [7] E. Tiesinga et al., “CODATA Recommended Values of the Fundamental Physical Constants: 2018”, *Rev. Mod. Phys.* 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010 (atomic mass unit $u$ and electron mass $m_e$).

## Stages and Components Used

### Stages

- [`field`](../stages/field.md): reuses the field node containing the electric field, gain-layer profile, and weighting field of the SiC AC-LGAD pixel device at the operating bias; if no field is found, it is solved before jobs begin and stored in `./<device>/field/nodes/<node>/`.
- [`deposit`](../stages/deposit.md): uses Geant4 to simulate energy deposition and electron-hole pair generation near the entrance surface of the SiC AC-LGAD pixel device by $\alpha$ particles emitted from the hydrogen–boron fusion source in the target-chamber geometry.
- [`current`](../stages/current.md): simulates electron and hole drift and `"Hatakeyama"` avalanche multiplication in the SiC multiplication field, computing the induced current in each RC node.
- [`readout`](../stages/readout.md): feeds the induced currents into the 2D resistive-layer and AC-coupling capacitance grid (`device_grid`) of the AC-LGAD and the front-end amplifier chain to solve output voltage waveforms for each pixel channel.
- [`digitizer`](../stages/digitizer.md) and [`trigger`](../stages/trigger.md): performs digitization sampling/quantization and threshold-crossing trigger selection on each pixel channel's waveform.
- [`reconstruction`](../stages/reconstruction.md): reads the events recorded by `trigger` from `digitizer.h5`, converts the quantized codes back to voltage ($\text{V}$), and extracts arrival time (`ToA`, `CFD`), amplitude, and pixel cluster position for each hit from the pixel waveforms.
- [`analysis`](../stages/analysis.md): `hbf` brings its own writer for each scan point: in every selected event the pad of the largest amplitude is the hit pad, whose `ToA`, `CFD50` and amplitude are kept; Eq. (1) gives $E_{\text{ToF}}$ from `ToA` and the flight distance of `target_chamber`, and the hits are binned by `analysis.time_bin_ns` into the flux of each pad.

### Components

- [Detector components (`components/device`)](../components/device.md): provides a SiC AC-LGAD pixel device definition configured with `"material": "SiC"`, `"electrodes": "pixel"`, `"enable_gain": true`, `"avalanche_model": "Hatakeyama"`, and `"resistive_layer"` (including the `"coupling"` dielectric layer).
- [Energy deposition components (`components/deposit`)](../components/deposit.md): provides the hydrogen–boron fusion $\alpha$-particle source and the time-of-flight target-chamber Geant4 setup definitions.
- [Front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), [trigger components (`components/trigger`)](../components/trigger.md): provides multi-channel front-end amplifier chains, digitization sampling, and trigger threshold configurations.

## Usage and Configuration

Copy the `hbf` example from the source repository and run the application. The `device` key in `config.json` sets the device. To scan the device bias voltage or resistive-layer sheet resistance, use a list in the corresponding stage section, such as `"voltage": [400, 500]` in `field`. See the [Command-Line Interface](../cli.md#commands) for details.

```bash
raser new --from hbf ./hbf
raser hbf
```

Experiment configuration is written in `./hbf/config.json`, sectioned by stage. This scenario requires three types of components: a SiC AC-LGAD pixel device (detector component), a fusion α-particle source `fusion/pB11_alpha`, and a target-chamber-to-device flight-distance setup `target_chamber` (both energy deposition components); the example selects the chamber with `name` and the particle source with the `source` string in `deposit.g4setup`. Only the sections relevant to this page are excerpted below; `config.json` of the built-in template `hbf` specifies all eight sections in full.

```json
{
  "workflow": "hbf",
  "device": "LBNL-SiC-AC-LGAD",
  "field": {
    "voltage": null,
    "irradiation_flux": null,
    "mode": "full"
  },
  "deposit": {
    "g4setup": {
      "name": "target_chamber",
      "source": "fusion/pB11_alpha"
    }
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50",
    "sheet_resistance": null
  },
  "digitizer": {
    "device": "MXR608A",
    "sampling_rate_GSps": 16,
    "full_scale_V": null,
    "offset_V": null
  },
  "trigger": {
    "device": null,
    "mode": "edge",
    "source": "CH1",
    "slope": "rising",
    "level_V": null
  },
  "reconstruction": {
    "threshold": 10.0,
    "amplitude_threshold": 10.0
  },
  "analysis": {
    "time_bin_ns": 1.0
  }
}
```

The user-configurable keys are listed below. "Value in Example" lists the values written in `config.json` of the built-in template `hbf`; if a required key is missing from `config.json`, an error is raised naming the missing `section.key`:

| Section.Key | Value in Example | Unit | Meaning |
| --- | --- | --- | --- |
| `field.voltage` | `null` (uses the bias voltage in the device file) | $\text{V}$ | Reverse bias voltage of the SiC AC-LGAD pixel device |
| `field.irradiation_flux` | `null` (uses the irradiation fluence in the device file, or `0` if the device file has no `defect` block) | $\text{cm}^{-2}$ | Device irradiation fluence ($1\ \text{MeV}$ neutron-equivalent fluence) |
| `field.mode` | `"full"` | None | How the field is solved, see [`field`](../stages/field.md) |
| `deposit.g4setup` | `{"name": "target_chamber", "source": "fusion/pB11_alpha"}` | None | The Geant4 setup and its source |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Front-end amplifier and termination load component chain joined by `+` |
| `readout.sheet_resistance` | `null` (uses the resistive-layer sheet resistance in the device file) | $\Omega$ | Overrides the sheet resistance of the AC-LGAD resistive charge-sharing layer |
| `digitizer.device` | `"MXR608A"` | None | The digitizer component `MXR608A` |
| `digitizer.full_scale_V`, `digitizer.offset_V` | `null`, `null` | $\text{V}$ | Each job sets the range once from its own waveforms (see the [digitizer stage](../stages/digitizer.md)); the $\alpha$ pulses reach volts and their size is not known beforehand |
| `digitizer.sampling_rate_GSps` | `16` | $\text{GS/s}$ | Sampling rate |
| `trigger.mode`, `trigger.source`, `trigger.slope` | `"edge"`, `"CH1"`, `"rising"` | None | Trigger on the rising edge of `CH1` |
| `trigger.level_V` | `null` | $\text{V}$ | Each job sets the level from its own waveforms by adding five times the noise to the baseline and rounding upward, away from the baseline, to three significant figures. The same rounding applies at every range (see [the trigger stage](../stages/trigger.md#level-from-the-waveforms)). With a noise rms of $2.2$ to $2.7\ \text{mV}$ the level is about $11$ to $14\ \text{mV}$ |
| `reconstruction.threshold`, `reconstruction.amplitude_threshold` | `10.0`, `10.0` | $\text{mV}$ | Threshold-crossing timing threshold and cluster-seed channel amplitude threshold for pixel waveforms (events recorded by `trigger` in which a seed is found are marked as `selected`) |
| `analysis.time_bin_ns` | `1.0` | $\text{ns}$ | The time bin $\Delta t$ of the flux of Eq. (1); must be a finite positive real number (non-boolean, still positive when converted to seconds, and producing at most $10^7$ time-bin × pad cells), or an error is raised before writing outputs |

All other underlying physical and numerical parameters (4H-SiC electron-hole pair creation energy `7.83 eV` (A. Gsponer et al., NIM A 1064 (2024) 169412, doi:10.1016/j.nima.2024.169412) and Fano factor `0.128` (S. K. Chaudhuri, K. J. Zavalla, K. C. Mandal, Appl. Phys. Lett. 102 (2013) 031109, doi:10.1063/1.4776703), drift time-window and time-step profiles, `ngspice` noise-analysis lower frequency bound `1e3 Hz` and front-end temperature of `27 °C`) are hardcoded in the `core` modules. Mobility models are registered by name and selected by name in the device file; 4H-SiC uses `"Das"` by default.

## Outputs

Results are stored under `./hbf/` (see [Architecture Overview](../architecture.md#results) for the storage layout): per-stage nodes are stored by input fingerprint under `./hbf/nodes/<stage>/<node>/` (each carrying a `node.json`; one node per job from `deposit` through `reconstruction`, and one node per scan point for `analysis`), symlink views named by scan point are placed at `./hbf/points/latest/<point>/<stage>/<job>` (with `points/latest/<point>/field` and `points/latest/<point>/analysis` each being a single symlink), the parameter table is written to `./hbf/points.json`, the device field nodes are stored under `./<device>/field/nodes/<node>/`, and cross-point statistical summaries and trend plots are stored under `./hbf/analysis/`.

The output data files and plots are listed below:

| Filename | Writer Stage | Content | Unit |
| --- | --- | --- | --- |
| `deposit.h5`, `current.h5`, `readout.h5`, `digitizer.h5`, `trigger.h5`, `reconstruction.h5` | `deposit` through `reconstruction` | Per-job node $\alpha$-particle deposition steps, induced currents per AC-LGAD pixel, coupled readout voltage waveforms, digitized quantized codes (see [`stages/digitizer`](../stages/digitizer.md) for the format), trigger-recorded event numbers `event` (`int64`), and per-event pixel timing/amplitude reconstruction tables | Coordinates $\mu\text{m}$, time $\text{s}$, energy $\text{MeV}$, current $\text{A}$, voltage $\text{V}$ |
| `points/latest/<point>/analysis/result.json` | [`analysis`](../stages/analysis.md) | `collection` gives collected charge per pair that entered the drift (absolute net induced charge summed over electrodes divided by the pairs that entered the drift times the elementary charge $e$, which can exceed `1` when avalanche gain is enabled; an event whose pairs all lie where the device conducts has no efficiency, is left out of the sample, and is counted in `left_out`); also energy resolution of the charge and of the hit amplitude, deposited energy, selected events, per-pad `hits`, `timed`, `ToA` mean and standard deviation under `pads` (flux and hit-time figures count only `timed` hits), and flight distance and time bin under `tof` | Time $\text{s}$, distance $\text{m}$, energy $\text{MeV}$ |
| `points/latest/<point>/analysis/hits.h5` | [`analysis`](../stages/analysis.md) | One row per hit: `job`, `event`, `pad` (`int64`, attribute `pads` holds the pad names), `ToA`, `CFD50`, `truth` (the earliest deposit time of the event), `amplitude`, `energy_tof` | Time $\text{s}$, voltage $\text{V}$, energy $\text{MeV}$ |
| `hit_time`, `flux`, `energy_tof` under `points/latest/<point>/analysis/plots/` (each in `.png` and `.pdf`) | [`analysis`](../stages/analysis.md) | The `ToA` histogram of each pad, the flux $\Phi_k(t)$ of each pad (both with one panel per pad on a shared time axis), the $E_{\text{ToF}}$ histogram | |

Note on example `collection` values: the default `LBNL-SiC-AC-LGAD` device at `500 V` without irradiation trapping uses a 1D planar-gain model (`P++` `0–0.3 μm`, `N+` gain layer `0.3–0.8 μm`, `N-` bulk `0.8–75.8 μm` from the entrance surface, with bulk planar avalanche gain $G_{\text{bulk}} \approx 5.6650$, i.e. plateau $1 + G_{\text{bulk}} \approx 6.6650$). In the default `5`-event run (`--seed 12345`), under the `maxstep = 2 μm` discretization of `target_chamber`, the shallowest recorded deposition step midpoint across all 5 $\alpha$ particles is `0.899 μm` (all landing on the flat bulk gain plateau beyond `0.8 μm` with full collection), yielding `collection.mean = 6.6650` and `collection.spread = 5.3e-13` (consistent with numerical-rounding scale, not a bug; all the pairs of the 5 events entered the drift, so the denominator `sensitive_pairs` equals all the pairs `pairs`); when events differ in deposition-weighted gain or charge collection, physical spread can appear (for example, a separate 20-event run `-s 4 --seed 1` from an earlier commit gave `mean = 6.16`, `spread = 1.64`).
