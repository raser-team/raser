# Hydrogen–Boron Fusion (`apps/hbf`)

`hbf` (Hydrogen–Boron Fusion, $\text{p}\text{–}{}^{11}\text{B}$, in the `raser_app` package) is a dedicated application for $\alpha$-particle diagnostics in laser- or accelerator-driven hydrogen–boron fusion. Centered on a SiC AC-LGAD (silicon carbide AC-coupled low-gain avalanche detector) pixel device, it reads [detector components (`components/device`)](../components/device.md), [energy deposition components (`components/deposit`)](../components/deposit.md), [front-end readout circuit components (`components/readout`)](../components/readout.md), [digitizer components (`components/digitizer`)](../components/digitizer.md), and [trigger components (`components/trigger`)](../components/trigger.md), and executes all eight stages in sequence—[`field`](../stages/field.md), [`deposit`](../stages/deposit.md), [`current`](../stages/current.md), [`readout`](../stages/readout.md), [`digitizer`](../stages/digitizer.md), [`trigger`](../stages/trigger.md), [`reconstruction`](../stages/reconstruction.md), and [`analysis`](../stages/analysis.md)—outputting the hit-time and flux distributions of fusion $\alpha$ particles across the pixel array.

## Setup and Standard Practice

In laser- or proton-beam-driven aneutronic hydrogen–boron fusion ($\text{p} + {}^{11}\text{B} \to 3\alpha + 8.68\ \text{MeV}$) experiments, wide-bandgap silicon carbide (4H-SiC) detectors—resistant to strong electromagnetic pulses, radiation-hard, and visible-blind—are arranged around the target chamber. Using the time-of-flight (ToF) method together with pixelated spatial readout, they simultaneously measure the arrival times and angular flux distributions of multi-$\text{MeV}$ fusion $\alpha$ particles to characterize fusion yield and energy spectra.

In RASER's `hbf`, $\alpha$ particles produced by the fusion reaction (at $T_p = 0.675\ \text{MeV}$ the primary $\alpha$ peaks near $4.1\ \text{MeV}$, the secondary $\alpha$ spread over about $0.1$ to $6.3\ \text{MeV}$) travel from the fusion target source toward a SiC AC-LGAD pixel device at distance $L_{\text{ToF}}$. The $\alpha$-particle hit time $t_{\text{hit}}$ measured by pad $k$, the kinetic energy $E_{\text{ToF}}$ it gives back, and the particle flux $\Phi_k(t)$ within time bin $[t, t + \Delta t)$ are:

$$\text{p} + {}^{11}\text{B} \longrightarrow 3\,{}^{4}\text{He} + 8.68\ \text{MeV}, \qquad t_{\text{hit}} = t_{0} + \frac{L_{\text{ToF}}}{\beta c}, \quad \beta = \sqrt{1 - \left(\frac{m_{\alpha} c^2}{m_{\alpha} c^2 + E_{\alpha}}\right)^2}, \qquad E_{\text{ToF}} = m_{\alpha} c^2 \left(\frac{1}{\sqrt{1 - \left(\frac{L_{\text{ToF}}}{c\,(t_{\text{hit}} - t_0)}\right)^2}} - 1\right), \qquad \Phi_k(t) = \frac{N_k(t,\, t + \Delta t)}{A_k\,\Delta t} \tag{1}$$

where:

- $t_0$: fusion reaction time, $\text{s}$, $0$ in the simulation; $L_{\text{ToF}}$ is the flight distance from the target source to the entrance surface of the pixel device, $\text{m}$ (only axial setups with pure `gap` items between `source` and an untilted first slot and no custom `source.at`/`towards` are accepted, otherwise an error is raised);
- $m_{\alpha} c^2$, $E_{\alpha}$: rest energy ($3727.379\ \text{MeV}$) and kinetic energy of the $\alpha$ particle, $\text{MeV}$; $c = 299792458\ \text{m/s}$. The non-relativistic $L_{\text{ToF}}\sqrt{m_{\alpha}/2E_{\alpha}}$ is $29$ to $70\ \text{ps}$ short over $1\ \text{m}$ at $1$ to $5.8\ \text{MeV}$;
- $t_{\text{hit}}$: hit time of the $\alpha$ particle, the threshold-crossing time `ToA` of the hit pad (the pad of the largest amplitude), $\text{s}$; $E_{\text{ToF}}$ is the kinetic energy it gives over the flight distance, $\text{MeV}$;
- $N_k(t, t + \Delta t)$: number of hits on pad $k$ in the time bin $[t, t + \Delta t)$, count, that is the hits with $t \le t_{\text{hit}} < t + \Delta t$; a hit exactly on an edge counts in the bin to its right and the latest hit lies in the last bin; each event is one $\alpha$ and gives one hit, pile-up is not handled; a hit without `ToA` counts in `hits` but not in $N_k$;
- $A_k$: area of pad $k$, $\text{cm}^2$: the RC nodes it covers in `resistive_layer.pads` of the device file times the $p_x p_y$ of a node ($\mu\text{m}^2$) times $10^{-8}$;
- $\Delta t$: time-bin width for flux statistics, $\text{s}$;
- $\Phi_k(t)$: $\alpha$-particle flux on pad $k$ at time $t$, calculated from the hit count at the scan point, the pad area, and the bin width, $\text{cm}^{-2}\cdot\text{s}^{-1}$.

Avalanche multiplication in the SiC AC-LGAD device is calculated by `CalCurrentGain` in [`core/current`](../core/current.md) (with the 4H-SiC `"Hatakeyama"` impact ionization model), and the charge-sharing network of the resistive layer and dielectric coupling layer is built by `device_grid` in [`core/field/circuit_parameters.py`](../core/field.md). Standard experimental methods for $\alpha$-particle generation and time-of-flight diagnostics in hydrogen–boron fusion are described in Ref. [1] (L. Giuffrida et al., “High-current stream of energetic $\alpha$ particles from laser-driven proton-boron fusion”, *Phys. Rev. E* 101 (2020) 013204, doi:10.1103/PhysRevE.101.013204).

## Stages and Components Used

### Stages

- [`field`](../stages/field.md): reuses the field node containing the electric field, gain-layer profile, and weighting field of the SiC AC-LGAD pixel device at the operating bias; if no field is found, it is solved before jobs begin and stored in `work/<device>/field/nodes/<node>/`.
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
raser new --from hbf work/hbf
raser hbf
```

Experiment configuration is written in `work/hbf/config.json`, sectioned by stage. This scenario requires three types of components: a SiC AC-LGAD pixel device (detector component), a fusion α-particle source `fusion/pB11_alpha`, and a target-chamber-to-device flight-distance setup `target_chamber` (both energy deposition components); the example selects the chamber with `name` and the particle source with the `source` string in `deposit.g4setup`. Only the sections relevant to this page are excerpted below; `examples/hbf/config.json` specifies all eight sections in full.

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

The user-configurable keys are listed below. "Value in Example" lists the values written in `examples/hbf/config.json`; if a required key is missing from `config.json`, an error is raised naming the missing `section.key`:

| Section.Key | Value in Example | Unit | Meaning |
| --- | --- | --- | --- |
| `field.voltage` | `null` (uses the bias voltage in the device file) | $\text{V}$ | Reverse bias voltage of the SiC AC-LGAD pixel device |
| `field.irradiation_flux` | `null` (uses the irradiation fluence in the device file, or `0` if the device file has no irradiation block) | $\text{cm}^{-2}$ | Device irradiation fluence ($1\ \text{MeV}$ neutron-equivalent fluence) |
| `field.mode` | `"full"` | None | How the field is solved, see [`field`](../stages/field.md) |
| `deposit.g4setup` | `{"name": "target_chamber", "source": "fusion/pB11_alpha"}` | None | The Geant4 setup and its source |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | None | Front-end amplifier and termination load component chain joined by `+` |
| `readout.sheet_resistance` | `null` (uses the resistive-layer sheet resistance in the device file) | $\Omega$ | Overrides the sheet resistance of the AC-LGAD resistive charge-sharing layer |
| `digitizer.device` | `"MXR608A"` | None | The digitizer component `MXR608A` |
| `digitizer.full_scale_V`, `digitizer.offset_V` | `null`, `null` | $\text{V}$ | Each job sets the range once from its own waveforms (see the [digitizer stage](../stages/digitizer.md)); the $\alpha$ pulses reach volts and their size is not known beforehand |
| `digitizer.sampling_rate_GSps` | `16` | $\text{GS/s}$ | Sampling rate |
| `trigger.mode`, `trigger.source`, `trigger.slope` | `"edge"`, `"CH1"`, `"rising"` | None | Trigger on the rising edge of `CH1` |
| `trigger.level_V` | `null` | $\text{V}$ | The level is set once from the waveforms of each job, the baseline plus 5 times the noise (see [the trigger stage](../stages/trigger.md#level-from-the-waveforms)); with a noise rms of $2.2$ to $2.7\ \text{mV}$ the level is about $11$ to $14\ \text{mV}$ |
| `reconstruction.threshold`, `reconstruction.amplitude_threshold` | `10.0`, `10.0` | $\text{mV}$ | Threshold-crossing timing threshold and cluster-seed channel amplitude threshold for pixel waveforms (events recorded by `trigger` in which a seed is found are marked as `selected`) |
| `analysis.time_bin_ns` | `1.0` | $\text{ns}$ | The time bin $\Delta t$ of the flux of Eq. (1); must be a finite positive real number (non-boolean, still positive when converted to seconds, and producing at most $10^7$ time-bin × pad cells), or an error is raised before writing outputs |

All other underlying physical and numerical parameters (4H-SiC electron-hole pair creation energy `7.83 eV` (A. Gsponer et al., NIM A 1064 (2024) 169412, doi:10.1016/j.nima.2024.169412) and Fano factor `0.128` (S. K. Chaudhuri, K. J. Zavalla, K. C. Mandal, Appl. Phys. Lett. 102 (2013) 031109, doi:10.1063/1.4776703), drift time-window and time-step profiles, `ngspice` noise-analysis lower frequency bound `1e3 Hz` and temperature `27 °C`) are hardcoded in the `core` modules. Mobility models are registered by name and selected by name in the device file; 4H-SiC uses `"Das"` by default.

## Outputs

Results are stored under `work/hbf/` (see [Architecture Overview](../architecture.md#results) for the storage layout): per-stage nodes are stored by input fingerprint under `work/hbf/nodes/<stage>/<node>/` (each carrying a `node.json`; one node per job from `deposit` through `reconstruction`, and one node per scan point for `analysis`), symlink views named by scan point are placed at `work/hbf/points/<point>/<stage>/<job>` (with `points/<point>/field` and `points/<point>/analysis` each being a single symlink), the parameter table is written to `work/hbf/points.json`, the device field nodes are stored under `work/<device>/field/nodes/<node>/`, and cross-point statistical summaries and trend plots are stored under `work/hbf/analysis/`.

The output data files and plots are listed below:

| Filename | Writer Stage | Content | Unit |
| --- | --- | --- | --- |
| `deposit.h5`, `current.h5`, `readout.h5`, `digitizer.h5`, `trigger.h5`, `reconstruction.h5` | `deposit` through `reconstruction` | Per-job node $\alpha$-particle deposition steps, induced currents per AC-LGAD pixel, coupled readout voltage waveforms, digitized quantized codes (see [`stages/digitizer`](../stages/digitizer.md) for the format), trigger-recorded event numbers `event` (`int64`), and per-event pixel timing/amplitude reconstruction tables | Coordinates $\mu\text{m}$, time $\text{s}$, energy $\text{MeV}$, current $\text{A}$, voltage $\text{V}$ |
| `points/<point>/analysis/result.json` | [`analysis`](../stages/analysis.md) | Collection, the energy resolution of the charge and of the hit amplitude, the deposited energy, the selected events; under `pads` the hits `hits` and those with a `ToA` `timed` of each pad, the mean and the standard deviation of `ToA`, with the flux and the hit-time figure counting only the `timed` hits; under `tof` the flight distance and the time bin | Time $\text{s}$, distance $\text{m}$, energy $\text{MeV}$ |
| `points/<point>/analysis/hits.h5` | [`analysis`](../stages/analysis.md) | One row per hit: `job`, `event`, `pad` (`int64`, attribute `pads` holds the pad names), `ToA`, `CFD50`, `truth` (the earliest deposit time of the event), `amplitude`, `energy_tof` | Time $\text{s}$, voltage $\text{V}$, energy $\text{MeV}$ |
| `hit_time`, `flux`, `energy_tof` under `points/<point>/analysis/plots/` (each in `.png` and `.pdf`) | [`analysis`](../stages/analysis.md) | The `ToA` histogram of each pad, the flux $\Phi_k(t)$ of each pad (both with one panel per pad on a shared time axis), the $E_{\text{ToF}}$ histogram | |
