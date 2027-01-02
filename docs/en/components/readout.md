# Front-End Readout Circuit Components (`components/readout`)

Front-end readout circuit components are SPICE subcircuit files (`.cir`, stored under `components/afe/`, see [Architecture Overview](../architecture.md#components)). They take the electrode induced currents output by [`current`](../stages/current.md) ([`core/current`](../core/current.md)) and the device equivalent circuit `DeviceCircuit` provided by [`field`](../stages/field.md) ([`core/field`](../core/field.md)) and [Detector Components](device.md). The [`readout`](../stages/readout.md) stage ([`core/readout`](../core/readout.md)) reads the `.cir` files in the `+`-joined order, cascades them into an amplifier and termination-load chain connected after the device equivalent circuit, and hands the netlist to `ngspice` to solve the transient response and frequency-domain thermal noise; the resulting output voltage waveforms are passed to [`digitizer`](../stages/digitizer.md) ([`core/digitizer`](../core/digitizer.md)).

```mermaid
flowchart LR
    CUR["Induced current (current)"] --> DEV["Device circuit (from device file and field)"]
    DEV --> S1["SantaCruz (.cir)"]
    S1 --> S2["Gali52 (.cir)"]
    S2 --> LOAD["Termination50 (.cir)"]
    LOAD --> OUT["Output voltage waveform (to digitizer)"]
```

When looking up a component, the project folder's own component takes priority; if not found, it is searched by name in the component library.

## Component File Contents

### `SantaCruz`

```spice
.subckt SantaCruz in out
VCC 8 0 dc 2.25
R13 in 0 1MEG
C1 in 3 3.3n
x1 5 3 0 BFR840L3RHESD ; npn
R1 3 4 475
R2 4 5 3k
C2 4 5 3.3n
C5 5 out 3.3n
L1 5 6 47U
R3 6 7 63.7
C7 8 0 10n
C8 7 0 10n
C3 7 0 1n
C4 7 0 1n
L2 8 7 2.2u
.ends SantaCruz
```

![SantaCruz schematic](../../images/readout/schematic-SantaCruz.png)

Schematic of the `SantaCruz` amplifier stage: the signal travels from `in` through `C1` (`3.3 nF`) to the base of `x1`, and from the collector through `C5` (`3.3 nF`) to `out`; `R13` (`1 MOhm`) references the input to DC ground; `R1` (`475 Ohm`) in series with `R2` (`3 kOhm`) $\parallel$ `C2` (`3.3 nF`) connects the collector back to the base for transimpedance feedback; `VCC` (`2.25 V`) supplies power through `L2` (`2.2 uH`), `R3` (`63.7 Ohm`), and `L1` (`47 uH`), where `L1` blocks high-frequency signals from entering the supply and `C3` (`1 nF`), `C4` (`1 nF`), `C7` (`10 nF`), and `C8` (`10 nF`) provide decoupling; `x1` references the `BFR840L3RHESD` subcircuit and `.MODEL` definitions placed before the main subcircuit in the same file.

Drawn by `raser readout --draw schematic <experiment folder>` with `readout.amplifier` set to `"SantaCruz"` in that experiment's `config.json`; the figure is written to `./afe/SantaCruz/plots/schematic.png`.

### `Gali52`

```spice
.subckt Gali52 in out
Rin in 0 50
* minus twice 10^(22.66/20): the 50 Ohm output and the 50 Ohm load halve it
E1 a 0 in 0 -27.17
Rp a b 1
Cp b 0 112.9p
E2 c 0 b 0 1
Rout c out 50
.ends Gali52
```

![Gali52 schematic](../../images/readout/schematic-Gali52.png)

Schematic of the `Gali52` amplifier stage: `E1` is a voltage-controlled voltage source with inverting gain `-27.17` (after voltage division between the `50 Ohm` output resistance `Rout` and a `50 Ohm` load, the effective gain is `-13.585`, i.e., `22.66 dB`), `Rp` (`1 Ohm`) and `Cp` (`112.9 pF`) form a single-pole low-pass filter at $1/(2\pi R_p C_p) = 1.41\ \text{GHz}$, `E2` (gain `1`) buffers the signal before outputting through `Rout`, and both the input resistance `Rin` and output resistance `Rout` are `50 Ohm`.

Drawn by `raser readout --draw schematic <experiment folder>` with `readout.amplifier` set to `"Gali52"` in that experiment's `config.json`; the figure is written to `./afe/Gali52/plots/schematic.png`.

### `Termination50`

```spice
.subckt Termination50 in
R1 in 0 50
.ends Termination50
```

![Termination50 schematic](../../images/readout/schematic-Termination50.png)

Schematic of the `Termination50` termination load: a `50 Ohm` resistor `R1` to ground, serving as the final stage of the readout chain with only a single input port `in`.

Drawn by `raser readout --draw schematic <experiment folder>` with `readout.amplifier` set to `"Termination50"` in that experiment's `config.json`; the figure is written to `./afe/Termination50/plots/schematic.png`.

### `Belden8259`

```json
{"impedance_ohm": 50, "velocity_factor": 0.66, "attenuation_db_per_m": {"100": 0.177, "1000": 0.748}, "source": "Belden 8259 product data sheet"}
```

Coaxial cable component `Belden8259`: a JSON file placed in the same readout component directory as `.cir` files with the filename as the component name, specifying the characteristic impedance, velocity factor, and per-unit-length attenuation at two frequencies of a `50 Ohm` RG58 coaxial cable.

## Key Meanings

Front-end circuit components are `.cir` text files; users can define and modify the subcircuit ports, SPICE element lines inside the main subcircuit, auxiliary models (`.subckt` and `.MODEL`) outside the main subcircuit, and schematic layout hints following `;` at the end of a line. `readout.amplifier` is a slot composed of cascaded stages, and quantities inside components are addressed as `"section.slot.stage.element"`: in the experiment's `config.json`, write the slot as an object with `name` (such as `"amplifier": {"name": "ChargeSensitiveCremat+Termination50", "ChargeSensitiveCremat": {"Cf": 2e-12}}`, or a list `"Cf": [1.4e-12, 2e-12, 3e-12]` to scan) to override or scan element values (`readout.amplifier.<stage_name>.<element_name>`, such as `readout.amplifier.SantaCruz.R1`) inside the main subcircuit. To switch the amplifier chain in `config.json`, set `"amplifier": "<component_name>"`, and to scan amplifier chains, write a list `"amplifier": ["<component_name1>", "<component_name2>"]`, which selects those component chains without element overrides. When a repeater amplifier is needed, simply cascade an additional amplifier stage component in `readout.amplifier` (for example, `SantaCruz+Gali52+Gali52+Termination50`).

### Subcircuit Ports and Element Line Syntax

Each `.cir` file must contain a `.subckt <name> <ports...>` block whose name matches the filename stem (`path.stem`), with ground at node `"0"`. The circuit solvers also recognize `gnd` as global ground regardless of case. Eight element line formats are supported inside the main subcircuit (`src/raser/core/readout/circuit.py`):

| SPICE Element Line Format | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `.subckt <filename> in out` / `.subckt <filename> in` | None (required) | None | Main subcircuit header declaration: preceding amplifier stages must declare two ports `in out`, while the termination load at the end of the chain must declare only one port `in` |
| `R<name> <node1> <node2> <value>` | None | `Ohm` | Resistor with thermal noise (parsed as `{"between": [n1, n2], "ohm": R}`) |
| `R<name> <node1> <node2> <value> noisy=0` | None | `Ohm` | Noiseless resistor (parsed as `{"between": [n1, n2], "ohm": R, "noiseless": True}`, used to model noiseless equivalent input impedance from active feedback or auxiliary pole resistors) |
| `R<name> <node1> <node2> <value> dtemp=<difference>` | None | `Ohm`, `°C` | Resistor whose thermal noise is `<difference>` above the circuit temperature (parsed as `{"between": [n1, n2], "ohm": R, "dtemp": <difference>}`); no spaces around the equals sign, and any other form of a resistor line raises `ValueError` |
| `C<name> <node1> <node2> <value>` | None | `F` | Capacitor (parsed as `{"between": [n1, n2], "farad": C}`) |
| `L<name> <node1> <node2> <value>` | None | `H` | Inductor (parsed as `{"between": [n1, n2], "henry": L}`) |
| `V<name> <plus> <minus> [dc] <value>` | None | `V` | DC voltage source (parsed as `{"between": [n+, n-], "volt": V}`) |
| `E<name> <out+> <out-> <follows+> <follows-> <gain>` | None | dimensionless | Voltage-controlled voltage source (parsed as `{"between": [o+, o-], "follows": [f+, f-], "gain": G}`) |
| `X<name> <nodes...> <subcircuit_model>` | None | None | Instance calling an external subcircuit defined outside the main subcircuit in the same file (parsed as `{"model": <model_name>, "nodes": [...]}`) |

Element values support scientific notation and case-insensitive SPICE prefixes: `t` ($10^{12}$), `g` ($10^{9}$), `meg` ($10^{6}$), `k` ($10^{3}$), `mil` ($25.4\times 10^{-6}$), `m` ($10^{-3}$), `u` ($10^{-6}$), `n` ($10^{-9}$), `p` ($10^{-12}$), `f` ($10^{-15}$) and `a` ($10^{-18}$). Unit letters immediately following the prefix are ignored.

### Schematic Layout Hint Syntax

Text after `;` at the end of element lines inside the main subcircuit is read by `schematic.py` to control grid layout in rendered schematics:

| Layout Hint Format | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `; <direction> [steps]` | Automatic layout (defaults to `2.0` steps when direction is given) | grid steps | Specifies the direction (`right`, `left`, `up`, `down`) from the element's first node to its second node and the grid step span |
| `; <main_hint>, shift <direction> [steps]` | No shift (defaults to `2.0` steps when direction is given) | grid steps | Translates the entire element in the specified direction and reconnects both terminal nodes with orthogonal wires |
| `; npn` | None (required for plotting `X` instances) | None | Draws a three-node (collector, base, emitter) subcircuit instance `X` as an NPN bipolar transistor symbol with the base on the left |
| `; amp` | Automatically recognized for `E` elements | grid steps (fixed `2.0` steps rightward) | Draws a voltage-controlled voltage source `E` whose negative control and output terminals share ground as a triangular amplifier symbol |

All remaining parameters related to netlist solving, frequency-domain noise sampling, local circuit expansion, and pulse-polarity probing are hardcoded in `src/raser/core/readout/` and cannot be set in `.cir` component files:

| Constant or Fixed Item | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `LOWEST_NOISE_HZ` | `1e3` | `Hz` | `src/raser/core/readout/job.py`, lower frequency bound of `ngspice` frequency-domain noise analysis (upper bound is the Nyquist frequency $0.5 / \Delta t$) |
| `PER_DECADE` | `50` | points/decade | `src/raser/core/readout/spice.py`, number of frequency sample points per decade in `ngspice` `noise` analysis |
| Circuit reference temperature | `27` (`300.15`) | `°C` (`K`) | MNA and `ngspice` use this temperature and each resistor's `dtemp` for thermal noise. The [amplifier temperature](../stages/readout.md) adjusts `dtemp` only for noisy resistors in the stages and final load. Device resistors use the device file's `temperature`. |
| `RECORD` | `256` | multiple | `src/raser/core/readout/spectral_noise.py`, ratio of the frequency-domain record length to the waveform time-bin count when `noise_from_spectrum` synthesizes time-domain Gaussian noise |
| `PART_EDGE` | `1e-3` | dimensionless | `src/raser/core/readout/job.py`, voltage-swing fraction relative to the event's largest-swing channel used to retain output channel waveforms and to stop strip-row local circuit expansion |
| Pulse-polarity probe parameters | probe capacitance `1e-12`, injected charge `1e-15`, `dt = 10e-12`, `2000` bins (injected at bin `5`) | `F`, `C`, `s`, bins | `src/raser/core/readout/pulse_edge.py`, fixed probe input used by `chain_sign` to test whether an amplifier chain is non-inverting or inverting |
| `NO_ANSWER_V` | `1e-9` | `V` | `src/raser/core/readout/pulse_edge.py`, minimum output swing threshold for `chain_sign` to judge that an amplifier chain responds to a `1 fC` injection |
| `COLLECTOR`, `EMITTER`, `dpi` | `(2, 1)`, `(2, -1)`, `160` | grid steps, grid steps, `dpi` | `src/raser/core/readout/schematic.py`, grid offsets of the NPN transistor collector and emitter relative to the base, and resolution of exported schematics |

### Cable Component JSON Keys

Readout cable components are JSON files placed in the same readout component directory (`components/afe/`, with the project directory taking priority over the built-in library) as `.cir` files, with the filename stem as the component name. When reading a component, the lifecycle computes the SHA-256 digest of the file's bytes and records it in the input snapshot of the `readout` node; editing the same-name JSON makes `readout` and downstream nodes rerun, while identical content reuses the nodes (see [`readout`](../stages/readout.md)). Four keys are supported in the file (selected via `readout.cable` with per-channel lengths set in `readout.cable.length_m` in stage settings; see [`readout`](../stages/readout.md)):

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `impedance_ohm` | None (required) | $\Omega$ | Characteristic impedance $Z_0$ of the coaxial cable |
| `velocity_factor` | None (required) | dimensionless | Velocity factor $\text{VF}$ of the cable (propagation speed $v = c \cdot \text{VF}$, where the speed of light in vacuum is $c = 299792458\ \text{m/s}$) |
| `attenuation_db_per_m` | None (required) | Keys in $\text{MHz}$, values in $\text{dB/m}$ | Mapping from frequency strings to per-unit-length attenuation; must contain exactly two frequencies, used to solve for the skin-effect loss coefficient $a_s$ and dielectric loss coefficient $a_d$ |
| `source` | None (required) | None | Citation or source text (such as `"Belden 8259 product data sheet"`) |

## How the Program Uses the Component

### Reading and Parsing the Subcircuit Chain (`circuit.py`)

1. **Splitting the chain name on `+` (`chain_paths`, `named_chain`, `read_chain`, `read_afe`)**: `chain_paths(name)` splits the `amplifier` setting on `"+"` and locates each segment via `component_path("afe", f"{part}.cir")` across project, `RASER_COMPONENT_PATH`, and built-in component roots; `named_chain(name)` passes those paths to `read_chain(paths)` to return the circuit dictionary; `read_afe(name)` additionally computes the SHA-256 digest of each unique `.cir` component file's byte stream and returns `{"name": str(name), "sha256": {<part>: <64-hex digest>}, "stages": ..., "load": ...}` for node fingerprinting and `node.json` snapshots (file content enters the fingerprint while file paths do not; files referenced by SPICE `.include` do not enter the fingerprint). Cable components are handled the same way by `read_cable_snapshot`: it computes the SHA-256 digest of `afe/<cable_name>.json` and returns it together with the data-sheet keys `impedance_ohm`, `velocity_factor`, `attenuation_db_per_m`, and `source` for node fingerprinting and `node.json` snapshots.
2. **Parsing a single stage file (`read_subcircuit`)**: Reads the `.cir` file line by line, strips trailing schematic layout hints at `";"`, and skips blank lines and comment lines starting with `"*"`. All non-comment lines outside `.subckt <filename> ...` and `.ends` (auxiliary `.subckt` and `.MODEL` definitions) are preserved verbatim in the `"models"` list; inside the main subcircuit, `spice_number` converts element values into standard SI units ($\Omega$, $\text{F}$, $\text{H}$, $\text{V}$).
3. **Port validation and duplicate numbering (`read_chain`)**: The first $N - 1$ entries in the chain must declare two ports `in` and `out` (raising `ValueError` otherwise) and are stored in order in `"stages"`, automatically appending `_2`, `_3`, etc., from the second occurrence onward if the same amplifier stage appears repeatedly in the chain; the final entry must declare only a single port `in` as the termination load `"load"` (raising `ValueError` if it includes `out`; naming an amplifier stage `"load"` raises `ValueError` when assembling the netlist).

### Netlist Assembly and Transient Solving (`spice.py`, `job.py`)

Below is the transient netlist generated for `HPK-Si-PiN` (junction capacitance `3.6078997 pF`, fully depleted) with the default chain `SantaCruz+Gali52+Termination50` (internal element lines of the `BFR840L3RHESD` model at the top are omitted):

```spice
device > SantaCruz > Gali52 > load
.subckt BFR840L3RHESD 1 2 3
* Internal elements and .MODEL definitions of BFR840L3RHESD omitted here (preserved verbatim from SantaCruz.cir)
.ends BFR840L3RHESD
.subckt SantaCruz in out
V_VCC 8 0 2.25
R_R13 in 0 1000000
C_C1 in 3 3.3e-09
X_x1 5 3 0 BFR840L3RHESD
R_R1 3 4 475
R_R2 4 5 3000
C_C2 4 5 3.3e-09
C_C5 5 out 3.3e-09
L_L1 5 6 4.7e-05
R_R3 6 7 63.7
C_C7 8 0 1e-08
C_C8 7 0 1e-08
C_C3 7 0 1e-09
C_C4 7 0 1e-09
L_L2 8 7 2.2e-06
.ends SantaCruz
.subckt Gali52 in out
R_Rin in 0 50
E_E1 a 0 in 0 -27.17
R_Rp a b 1
C_Cp b 0 1.129e-10
E_E2 c 0 b 0 1
R_Rout c out 50
.ends Gali52
.subckt load in
R_R1 in 0 50
.ends load
X1_1 top_pad in1_2 SantaCruz
X1_2 in1_2 out1 Gali52
Xload1 out1 load
Ctop_depleted top_pad 0 3.6078997e-12
I1 0 top_pad PWL(2.5e-12 0 7.5e-12 2e-06 1.25e-11 5e-06 1.75e-11 1e-06)
.save v(out1)
.control
tran 5e-12 2e-11
wrdata out.raw v(out1)
.endc
.end
```

The netlist generated by `write_netlist` (`spice.py`) has five sections from top to bottom:

1. **External models and stage subcircuits (`_chain`, `subcircuit`)**: The first line is the title line `device > SantaCruz > Gali52 > load`. External definitions from each component's `"models"` follow (such as `BFR840L3RHESD`, deduplicated so identical model blocks appear only once in the netlist), followed in order by `.subckt SantaCruz`, `.subckt Gali52`, and the final termination load `.subckt load` (regardless of its filename, the final stage is always named `load` in the netlist; inside the main subcircuit, each element name is prefixed with its SPICE type letter `R_`, `C_`, `L_`, `V_`, `E_`, or `X_`, and values are formatted in standard SI units with `.9g`).
2. **Cascaded instances (`_chain`)**: For the $k$-th output channel in `circuit.outputs` (starting from `1`), the input of `X<k>_1` connects to the device output node (here `top_pad`, formed from readout electrode name `top` plus `_pad`), inter-stage nodes are named `in<k>_<j>` ($j = 2, \dots, N_{\text{stages}}$), and the final amplifier output and load `Xload<k>` connect to `out<k>` (if the chain has no amplifier stages and only a load, the load connects directly to the device output node).
3. **Device equivalent circuit (`circuit.lines`)**: Writes `DeviceCircuit.lines` constructed by [`core/field/circuit_parameters.py`](../core/field.md). For a fully depleted planar device, this is the junction capacitance `Ctop_depleted top_pad 0 3.6078997e-12` (in `F`) between `top_pad` and ground `0`.
4. **Piecewise-linear induced current sources (`_current_sources`)**: Writes `I<k> <from> <to> PWL(...)` (a source that is zero throughout is written as `I<k> <from> <to> DC 0`), with positive current flowing from `<from>` to `<to>` (from `0` to `top_pad` when fully depleted). To prevent `ngspice` from treating the first point as a steady-state DC current present before the start, the code prepends one zero-current bin (`0 A` at bin center $0.5\,\Delta t = 2.5\times 10^{-12}\ \text{s}$), followed by the $m$-th time bin ($m = 0, \dots, n_{\text{bin}} - 1$) centered at $t_m = (m + 1.5)\,\Delta t$ (in `s`) with the average induced current of that bin (in `A`; the example above illustrates three bins of `2`, `5`, and `1 uA`).
5. **Transient solve and interpolated output (`_transient`, `_run`)**: `.save` retains only the output node voltages to export; `tran <dt> <dt * (bins + 1)>` solves for duration $(n_{\text{bin}} + 1)\,\Delta t$ with step equal to the induced-current bin width $\Delta t$ (`5e-12 s`) and exports via `wrdata`; after invoking `ngspice -b`, `_run` linearly interpolates output voltages back onto bin centers $t_m = (m + 1.5)\,\Delta t$, returning output voltage waveforms of shape `(outputs, bins)` (in `V`).

For single-contact multi-strip devices, `write_waveforms` (`job.py`) uses `_solve_part` around hit strips carrying non-zero induced current, starting from `margin = 1` on both sides and doubling `margin` iteratively to expand the local circuit until the maximum voltage change between consecutive expansions across all channels with swing $\ge \text{PART\_EDGE} \times V_{\max}$ (`PART_EDGE = 1e-3`) is $< 10^{-3} V_{\max}$ or the full row is covered; for each event, only channels whose maximum absolute voltage swing is $\ge 10^{-3} V_{\max}$ (with $V_{\max} > 0$) are written to `readout.h5`.

### Undepleted Layer Connection in the Netlist (`device_circuit.planar_circuit`)

When the device has an undepleted bulk (for example, undepleted resistance `1000 Ohm` and capacitance `2 pF`), the four lines for the device circuit and current source in the netlist become:

```spice
Ctop_depleted top_pad undepleted 3.6078997e-12
R_undepleted undepleted 0 1000
C_undepleted undepleted 0 2e-12
I1 undepleted top_pad PWL(2.5e-12 0 7.5e-12 2e-06 1.25e-11 5e-06 1.75e-11 1e-06)
```

The depletion-layer junction capacitance `Ctop_depleted` now connects between the readout electrode `top_pad` and node `undepleted`; the undepleted-layer parallel resistance `R_undepleted` (`Ohm`) and capacitance `C_undepleted` (`F`) connect between `undepleted` and ground `0`; and the induced current source `I1` connects between `undepleted` and `top_pad`, spanning only the depleted layer. When the device has multiple readout electrodes, the depletion-layer capacitance of each electrode connects to this single `undepleted` node. This places a parallel RC impedance in series between the depleted layer and the back electrode, producing signal voltage division and RC time-constant shaping while `R_undepleted` contributes thermal noise in frequency-domain noise analysis.

### Frequency-Domain Noise Analysis and Time-Domain Synthesis (`spice.py`, `job.py`, `spectral_noise.py`)

1. **Solving the one-sided voltage noise spectrum (`noise_spectra`, `output_noise_spectrum`)**. Noise is added only for an integer `noise_seed`. The solver selects the middle channel `group[len(group) // 2]` of each symmetry group in `circuit.alike`. For supported linear circuits, such as `ABCStar+Termination50` with a purely capacitive detector, MNA solves the frequency response directly. Other circuits use `ngspice -b` with `I1 <from> <to> dc 0 ac 1` across the first induced-current source and `noise v(<node>) I1 dec 50 1000 <0.5/dt>`. Both methods sample 50 points per decade from 1 kHz to the Nyquist frequency `0.5/dt` and return the one-sided output voltage noise amplitude spectral density $S_V(f)$ in $\text{V}/\sqrt{\text{Hz}}$.
2. **Band power integration and target-distribution definition (`band_power`)**: For each saved waveform of length $n_{\text{bin}}$ in a single event, on a real-FFT frequency grid $f_k = k\,\Delta f$ ($k = 0, 1, \dots, \lfloor N_{\text{rec}}/2 \rfloor$) of length $N_{\text{rec}} = 256\,n_{\text{bin}}$ (`RECORD = 256`) and frequency step $\Delta f = 1 / (N_{\text{rec}}\,\Delta t)$ (`Hz`), the trapezoidal cumulative power function $P(f) = \int_0^f S_V^2(f')\,df'$ (power density set to `0` outside the spectral range, in $\text{V}^2$) yields the power $\Delta P_k$ in the $k$-th frequency band; in the reference construction, the complex Gaussian spectral standard deviation $\sigma_k$ is:
   $$\Delta P_k = P\!\left(f_k + \tfrac{1}{2}\Delta f\right) - P\!\left(\max\!\left(f_k - \tfrac{1}{2}\Delta f,\, 0\right)\right), \qquad \sigma_k = \frac{1}{2}\,N_{\text{rec}}\sqrt{\Delta P_k} \tag{1}$$
   where:
   - $\Delta P_k$: noise voltage variance in the frequency band of width $\Delta f$ around $f_k$, $\text{V}^2$;
   - $N_{\text{rec}} = 256\,n_{\text{bin}}$: extended time-domain record length (dimensionless);
   - $\sigma_k$: in the reference construction, the standard deviation of the independent zero-mean Gaussian draws for the real and imaginary parts of interior complex spectral bins $X_k$ ($0 < k < N_{\text{rec}}/2$), $\text{V}$; the DC component $X_0$ (which carries all power below $\Delta f / 2$, so that low-frequency noise slower than the waveform duration appears as an event-by-event baseline shift) and, for even $N_{\text{rec}}$, the Nyquist component $X_{N_{\text{rec}}/2}$ are drawn from the real Gaussian distribution $\mathcal{N}(0,\, N_{\text{rec}}^2 \Delta P_k)$, together defining the target stationary Gaussian distribution.
3. **Sampling-plan synthesis and superposition (`prepare_noise_plan`, `noise_from_bin_power`)**: The random number generator is initialized independently by seed, event number, and global channel index via `np.random.default_rng([noise_seed, event.event, place[name]])`; `prepare_noise_plan` pre-builds an immutable job-scoped sampling plan from $\Delta P_k$ (endpoint fast path, direct short-window `irfft`, Wood–Chan circulant embedding, or Chebyshev frequency-grouped expansion; see [Readout Core](../core/readout.md#frequency-domain-thermal-noise-from-a-given-spectrum-and-time-domain-synthesis)), and `noise_from_bin_power` synthesizes an $n_{\text{bin}}$-sample noise waveform (in `V`) mathematically equivalent in distribution to the reference construction and adds it directly to that channel's output voltage waveform.

### Pulse Edge Polarity Determination (`pulse_edge.py`)

1. **Determining collected charge sign (`collected_charge_sign`)**: Reads `bias.electrode` and `bias.voltage` (`V`) from the device file. If the readout electrode is the biased electrode, its potential relative to the opposite electrode is $V_{\text{above}} = V_{\text{bias}}$; otherwise $V_{\text{above}} = -V_{\text{bias}}$ (raising `ValueError` if $V_{\text{above}} == 0$). When $V_{\text{above}} > 0$, the electrode is at higher potential and collects electrons, returning $s_q = -1$; when $V_{\text{above}} < 0$, it collects holes, returning $s_q = +1$.
2. **Probing amplifier-chain polarity (`chain_sign`)**: On a single-electrode planar circuit with junction capacitance $1\ \text{pF}$ (`1e-12 F`), time bin width $\Delta t = 10\ \text{ps}$ (`10e-12 s`), and `2000` bins, injects $+1\ \text{fC}$ of positive charge at bin `5` (current $10^{-15} / \Delta t = 10^{-4}\ \text{A}$) and solves for the largest-magnitude deviation $V_{\text{largest}}$ of the amplifier-chain output voltage relative to the first-bin quiescent voltage `voltage[0]`: if $|V_{\text{largest}}| < 10^{-9}\ \text{V}$ (`NO_ANSWER_V`), raises `ValueError`; returns $s_{\text{chain}} = +1$ for $V_{\text{largest}} > 0$ and $s_{\text{chain}} = -1$ for $V_{\text{largest}} < 0$.
3. **Combining channel pulse edge (`pulse_edges`)**: Computes $s_q \cdot s_{\text{chain}}$ for each output channel, recording `"rising"` if greater than `0` and `"falling"` if less than `0`, and writes the result to the `pulse_edge` attribute of `readout.h5` for downstream timing and triggering.

## Built-in Components

`raser/components/afe/` contains the following 6 SPICE circuit components and 1 cable component:

| Component Name | Ports | Circuit Description | Source | Applicable Devices or Experiments |
| --- | --- | --- | --- | --- |
| `ABCStar` | 2 (amplifier stage: `in`, `out`) | One channel of the readout chip of the ATLAS ITk strips: preamplifier, booster and shaper each written as an ideal source, with the resistors and capacitors of the feedback and of the load of the shaper; peaking time `22 ns`, gain `85 mV/fC`, equivalent noise charge `563 e` and `742 e` with `3.5 pF` and `6 pF` at the input | File header comment: K.J.R. Cormier et al., JINST 16 (2021) P07061; the two noise values are read from the curve of its figure 20 | Readout of strip devices (e.g., `ABCStar+Termination50`) |
| `BroadBandCividec` | 2 (amplifier stage: `in`, `out`) | CIVIDEC C2 broadband non-inverting current amplifier, bandwidth `1 MHz - 2 GHz`, gain `40 dB`, `1 nF` input coupling and `1 MOhm` bias, `50 Ohm` input/output impedance, equivalent input current noise `0.4 uA rms` | File header comment: CIVIDEC datasheet *"C2 Broadband Amplifier, 2 GHz, 40 dB"* | Broadband current readout (such as `BroadBandCividec+Termination50`) |
| `ChargeSensitiveCremat` | 2 (amplifier stage: `in`, `out`) | Cremat CR-110-R2.2 charge-sensitive preamplifier, feedback capacitor `Cf = 1.4 pF` in parallel with `Rf = 100 MOhm`, unloaded gain `1.4 V/pC`, decay time `140 us`, output impedance `50 Ohm` | File header comment: Cremat CR-110-R2.2 Application Guide (July 2023) and Cremat website LTspice model `CR-110-R2` | Charge-sensitive preamplifier readout (such as `ChargeSensitiveCremat+Termination50`) |
| `Gali52` | 2 (amplifier stage: `in`, `out`) | Mini-Circuits GALI-52+ inverting gain block, low-frequency gain `22.66 dB`, pole `1.41 GHz`, `50 Ohm` input/output impedance | File header comment: Mini-Circuits GALI series datasheet (single-pole fit to `100 MHz` to `2 GHz` S-parameters in a `50 mA`, `4.4 V`, `50 Ohm` system) | Second stage of the default chain for [`readout`](../stages/readout.md), [`signal`](../bench/signal.md), [`timeres`](../bench/timeres.md), [`tct`](../bench/tct.md), [`bmos`](../apps/bmos.md), [`cflm`](../apps/cflm.md) |
| `SantaCruz` | 2 (amplifier stage: `in`, `out`) | UC Santa Cruz single-channel LGAD readout board, `475 Ohm` feedback inverting transimpedance amplifier stage based on `BFR840L3RHESD`, `2.25 V` supply, `3.3 nF` input/output AC coupling | File header comment: SCIPP/UCSC schematic *"Prototype Beam Test Board"* (M. Wilder, 2016-02-19, `proto_beam_test_board_V1.1C.pdf`) | First stage of the default chain for [`readout`](../stages/readout.md), [`signal`](../bench/signal.md), [`timeres`](../bench/timeres.md), [`tct`](../bench/tct.md), [`bmos`](../apps/bmos.md), [`cflm`](../apps/cflm.md) |
| `Termination50` | 1 (termination load: `in`) | `50 Ohm` termination load resistor to ground | File header comment: `50 Ohm` input termination of an oscilloscope or downstream instrument | Final termination load of the default chain for [`readout`](../stages/readout.md), [`signal`](../bench/signal.md), [`timeres`](../bench/timeres.md), [`tct`](../bench/tct.md), [`bmos`](../apps/bmos.md), [`cflm`](../apps/cflm.md) |
| `Belden8259` | Cable JSON (no ports) | RG58 coaxial cable, `50 Ohm` characteristic impedance, velocity factor `0.66`, `0.177 dB/m` attenuation at `100 MHz` and `0.748 dB/m` at `1000 MHz` | `source` field: Belden 8259 product data sheet | Modeling transmission-line delay, impedance-mismatch reflections, and high-frequency attenuation/dispersion (`readout.cable`) |

![ABCStar schematic](../../images/readout/schematic-ABCStar.png)

Schematic of `ABCStar`: the first three of the four stages. The fourth is the discriminator, which on the chip compares `out` of every strip with the threshold and is not in the file. RASER compares each strip with a threshold in the [`reconstruction`](../stages/reconstruction.md) stage, where all strips share `reconstruction.threshold` and there is no trim. The transistor models of the chip are not public; some values of the three stages are taken from the paper, the others are adjusted to properties of the whole channel:

| Stage | Values taken from the paper | Values adjusted to a property of the whole channel |
| --- | --- | --- |
| Preamplifier | Gate capacitance `Cg = 0.6 pF`; open-loop gain `75 dB` and gain-bandwidth `1.5 GHz` (written as `E1`, `Ro1`, `Co1`); feedback `Rf = 105 kOhm`, `Cf = 60 fF`, `Cf1 = 68 fF` | `Rn = 380 Ohm` and `Rp = 83 kOhm`, adjusted to an [equivalent noise charge](../core/readout.md#equivalent-noise-charge) for an instantaneous injection of `563 e` and `742 e` with `3.5 pF` and `6 pF` at the input |
| Booster | Open-loop gain `48 dB` and gain-bandwidth `300 MHz` (written as `E3`, `Ro2`, `Co2`); `R1 = 15 kOhm`, `R2 = 150 kOhm` | None |
| Shaper | Load `Rs = 64 kOhm` (on the chip a current drives `Rs`; here the equivalent voltage source `E5` drives it in series) | `Cs = 170 fF`, adjusted to the peaking time of the paper, `22 ns`; `E5 = 2.84`, adjusted to the gain of the paper, `85 mV/fC` |

- The two noise values are read off the curve of the single-chip measurements in figure 20, which has no measured points at `3.5 pF` and `6 pF`. The peaking time and the gain are adjusted with `3.5 pF` at the input; that is an assumption of this component, since the paper does not say which input capacitance they belong to. These input capacitances are connected to `in` and do not include `Cg`. Changing `Cs` changes the peaking time, the gain and the width of the pulse, and `E5` has to be adjusted again.
- `Rn` stands for the voltage noise of the transistors and `Rp` for the current noise other than that of `Rf`; neither is a part of the chip. `Ro1` and `Ro2` only express the gain-bandwidth and make no noise.
- `E2`, `E4` and `E6` are ideal buffers of gain 1. As in figure 9 of the paper, `Cf1` connects the input of the buffer `E2` to the input of the channel, and `Cf` and `Rf` connect the output of `E2` to it; `Cf + Cf1` sets the charge gain.
- The shaper of the chip is differential, with its own `Rs` and `Cs` in each of the two branches. The file has a single branch that stands for the difference of the two: `out` is the differential signal and `E5` the differential gain.
- The common threshold of the chip and the trim of the channel are direct currents, each into the `Rs` of one branch. They only shift the baseline and leave the pulse and the equivalent noise charge as they are, so the file has neither of them.
- The output has the sign of the current that flows into `in`, and `Termination50` behind it does not change the gain. The circuit is linear and, within the [limits of the linear solver](../core/readout.md), does not need `ngspice`.

The noise agrees with the paper at the two points `Rn` and `Rp` are adjusted to (this component gives `563 e` and `742 e`); there is no other check of it. No component value was adjusted to the following quantities of the pulse, so they serve as a check, all with `3.5 pF` at the input:

| Quantity | Paper | This component |
| --- | --- | --- |
| Peaking time at the output of the booster | about `13 ns` | `12.8 ns` |
| Gain at the output of the booster | about `35 mV/fC` | `42.7 mV/fC` |
| Full width at half maximum of the output pulse | about `34 ns` | `30.9 ns` |

The paper gives the shaper a gain of `4.5`, which this component does not use: with `E5 = 4.5` the whole channel has `134 mV/fC` instead of the `85 mV/fC` of the paper, and the paper does not show where the two part. `E5` hardly changes the equivalent noise charge, but a threshold in volts scales with `E5`.

The model omits AC coupling before the shaper, additional noise from mounting the chip on a module, and changes with bias or irradiation. The model uses `27 °C` to set `Rn` and `Rp`. The paper gives no measurement temperature for figure 20. For resistor thermal noise the front end uses the sensor temperature unless [`readout.amplifier_temperature_K`](../stages/readout.md) specifies a separate value. In `ABCStar+Termination50` it applies to `Rn`, `Rp`, `Rf`, `R1`, `R2` and `Rs` of `ABCStar` and `R1` of the load. `Ro1` and `Ro2` carry `noisy=0` and generate no thermal noise. The gain stays fixed and the model omits the temperature dependence of transistor transconductance.

Drawn by `raser readout --draw schematic <experiment folder>` with `readout.amplifier` set to `"ABCStar"` in that experiment's `config.json`; the figure is written to `./afe/ABCStar/plots/schematic.png`.

![BroadBandCividec schematic](../../images/readout/schematic-BroadBandCividec.png)

Schematic of the `BroadBandCividec` amplifier stage: `Rbias` is the `1 MOhm` input DC bias resistor and `Cin` is the `1 nF` AC coupling capacitor; the `50 Ohm` input impedance is split into two parallel resistors—`Rn` (`325.4 Ohm`) generating thermal noise and noiseless `Rq` (`59.08 Ohm`, `noisy=0`)—so that the input current noise over the `2 GHz` single-pole bandwidth matches the manufacturer specification of `0.4 uA rms`; `E1` has gain `200` (halved to `100`, i.e., `40 dB`, by the `50 Ohm` output resistance `Rout` and `50 Ohm` load), and `Rp` (`1 Ohm`) with `Cp` (`79.58 pF`) sets the `2 GHz` single pole.

Drawn by `raser readout --draw schematic <experiment folder>` with `readout.amplifier` set to `"BroadBandCividec"` in that experiment's `config.json`; the figure is written to `./afe/BroadBandCividec/plots/schematic.png`.

![ChargeSensitiveCremat schematic](../../images/readout/schematic-ChargeSensitiveCremat.png)

Schematic of the `ChargeSensitiveCremat` amplifier stage: `Cin` (`12.24 pF`) and the series equivalent input voltage-noise resistor `Rs` (`43.1 Ohm`) precede the first stage `E1` of inverting gain `-3000`, bridged by the `Cf` (`1.4 pF`) and `Rf` (`100 MOhm`) feedback loop and the noiseless pole `Rp` (`1 kOhm`, `noisy=0`), `Cp` (`401.3 pF`), followed by the second stage `E3` of gain `+2` and the `50 Ohm` output resistance `Rout`.

Drawn by `raser readout --draw schematic <experiment folder>` with `readout.amplifier` set to `"ChargeSensitiveCremat"` in that experiment's `config.json`; the figure is written to `./afe/ChargeSensitiveCremat/plots/schematic.png`.
