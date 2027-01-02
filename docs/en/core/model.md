# Materials and Physical Models (`core/model`)

`src/raser/core/model/` receives the material name `material`, operating temperature `temperature`, doping concentration, mobility model name `mobility_model`, and impact ionization model name `avalanche_model` parsed by [device definition](device.md) from [detector components](../components/device.md), as well as local electric field strength and carrier concentrations passed in from [device field](field.md) and [carrier transport](current.md). This package defines relative permittivity, carrier mobility, impact ionization coefficients, band structure, intrinsic carrier concentration, dopant incomplete ionization, and Shockley-Read-Hall (SRH) recombination models for silicon (`"Si"`), 4H silicon carbide (`"SiC"`), and diamond (`"Diamond"`), and uses `Formula` to compile a single set of physical expressions into both Python numerical evaluators and DEVSIM symbolic equations. The computed relative permittivity is handed to [device definition](device.md) to estimate parallel-plate junction capacitance and to [device field](field.md) to solve the Poisson equation and inter-strip mutual capacitance; symbolic expressions and material parameters for band structure, SRH recombination, incomplete ionization, and impact ionization are handed to [device field](field.md) for DEVSIM drift-diffusion solves, 1D planar avalanche gain integration, and sheet-resistance calculation of Al-implanted resistive layers; Python numerical values of mobility and impact ionization coefficients are handed to [carrier transport](current.md) to compute carrier drift, thermal diffusion, and multi-dimensional path avalanche multiplication.

## Physics

### Permittivity

The static relative permittivity of a semiconductor determines the electrostatic potential distribution for a given space charge and the geometric capacitance. Material permittivity is given by scaling the free-space reference constant:

$$\varepsilon = \varepsilon_r \varepsilon_0 \tag{1}$$

where:

- $\varepsilon$: material permittivity, in $\text{F/cm}$ in DEVSIM field solving and in $\text{F/m}$ in parallel-plate capacitance estimation;
- $\varepsilon_r$: dimensionless relative permittivity (`RELATIVE_PERMITTIVITY` and `Material.permittivity` in code), equal to `11.9` for `"Si"`, `9.76` for `"SiC"` (4H-SiC, along the $c$-axis), and `5.7` for `"Diamond"`;
- $\varepsilon_0$: vacuum permittivity, taken as $8.8541878128\times 10^{-12}\ \text{F/m}$ (CODATA 2018; in DEVSIM field solving, $8.8541878128\times 10^{-14}\ \text{F/cm}$ in $\text{F/cm}$).

Basic physical properties and default models for each material in `Material.mat_database` (`material.py`) are listed below:

| Material Name (`mat_name`) | Relative Permittivity `RELATIVE_PERMITTIVITY` | Default `mobility_model` | Default `avalanche_model` |
| --- | --- | --- | --- |
| `"Si"` | `11.9` | `"Selberherr"` | `"vanOverstraeten"` |
| `"SiC"` | `9.76` | `"Das"` | `"Hatakeyama"` |
| `"Diamond"` | `5.7` | `"Pernegger"` | `None` |

Relative permittivity is defined in the global dictionary `RELATIVE_PERMITTIVITY` in `material.py` and assigned to `self.permittivity` in `Material(mat_name).mat_database()`. In call relationships, `Detector.capacitance` (`src/raser/core/device/build_device.py`) in [device.md](device.md) reads `RELATIVE_PERMITTIVITY` to estimate parallel-plate junction capacitance; `CreateSiliconConstant`, `CreateSiliconCarbideConstant`, and `CreateDiamondConstant` (`src/raser/core/field/create_parameter.py`) in [field.md](field.md) read `RELATIVE_PERMITTIVITY` to set DEVSIM region parameters `eps` and `Permittivity`; and for a weighting field `create_parameter` in [field.md](field.md) reads `Material(MyDetector.material).permittivity` to set `Permittivity` of the semiconductor region, while an oxide region takes `OXIDE_RELATIVE_PERMITTIVITY` of the same file (`3.9` for both `"SiO2"` and `"Oxide"`), the value a TCAD `Oxide` takes too. The relative permittivity of silicon is from Ref. [1] (Appendix G).

### Mobility

At low electric fields, lattice phonon scattering (`L`) and ionized impurity scattering (`I`) jointly determine the low-field mobility $\mu_{LI}$; under high-field driving (`F`), the drift velocity approaches the saturation velocity $v_{\text{sat}}$, causing the effective mobility $\mu(T, N_{\text{eff}}, E)$ to decrease with field strength. Approximation: mobility is determined only by these three mechanisms; carrier-carrier scattering (`C`) and surface scattering (`S`) are omitted. Define the dimensionless temperature normalized to $300\ \text{K}$ as:

$$t = \frac{T}{300} \tag{2}$$

For silicon (`"Si"`) under the default `"Selberherr"` model, the low-field mobility takes the Caughey–Thomas form, and high-field saturation is given separately for holes ($\beta_p = 1.0$) and electrons ($\beta_n = 2$):

$$\mu_{LI} = \mu_{\min} + \frac{\mu_L - \mu_{\min}}{1 + \bigl(|N_{\text{eff}}| / C_{\text{ref}}\bigr)^{\alpha}} \tag{3}$$

$$\mu_p(T, N_{\text{eff}}, E) = \frac{\mu_{LI,p}}{1 + \mu_{LI,p} E / v_{\text{sat},p}} \tag{4}$$

$$\mu_n(T, N_{\text{eff}}, E) = \frac{2\mu_{LI,n}}{1 + \Bigl[1 + \bigl(2\mu_{LI,n} E / v_{\text{sat},n}\bigr)^{\beta_n}\Bigr]^{1/\beta_n}} \tag{5}$$

For 4H silicon carbide (`"SiC"`) under the default `"Das"` model, the numerator of the low-field impurity-scattering term uses $\mu_L$ directly (without subtracting $\mu_{\min}$), and high-field saturation uses the Canali form; the default `"Pernegger"` model of diamond (`"Diamond"`) takes $\mu_{LI} = \mu_L$, independent of temperature and doping, and its high-field saturation is Eq. (7) with $\beta = 1$:

$$\mu_{LI} = \mu_{\min} + \frac{\mu_L}{1 + \bigl(|N_{\text{eff}}| / C_{\text{ref}}\bigr)^{\alpha}} \tag{6}$$

$$\mu(T, N_{\text{eff}}, E) = \frac{\mu_{LI}}{\Bigl[1 + \bigl(\mu_{LI} E / v_{\text{sat}}\bigr)^{\beta}\Bigr]^{1/\beta}} \tag{7}$$

For silicon (`"Si"`) under the alternative `"Reggiani"` model, the code distinguishes donor concentration $N_D = \max(N_{\text{eff}}, 0)$ and acceptor concentration $N_A = \max(-N_{\text{eff}}, 0)$ by the sign of the input net doping `input_doping`, and includes a second-stage drop term $\mu_1$ at ultra-high doping:

$$\mu_0 = \frac{\mu_{0,d} N_D + \mu_{0,a} N_A}{N_D + N_A}, \qquad \mu_1 = \frac{\mu_{1,d} N_D + \mu_{1,a} N_A}{N_D + N_A} \tag{8}$$

Because at most one of $N_D$ and $N_A$ is nonzero, equation (8) gives $\mu_0 = \mu_{0,d}$ and $\mu_1 = \mu_{1,d}$ for $N_{\text{eff}} > 0$, and the acceptor values for $N_{\text{eff}} < 0$. As $N_{\text{eff}} \to 0^\pm$, the second term of equation (9) tends to $\mu_L - \mu_0$ and the third to $0$, so $\mu_{LI}$ is continuous at $N_{\text{eff}} = 0$ and equals $\mu_L$. The exponent of the third term is $-2$; the code writes its $u = N_D / C_{s,d} + N_A / C_{s,a}$ equivalently as $-\mu_1 u^2 / (1 + u^2)$, avoiding the $0^{-2}$ singularity at $N_{\text{eff}} = 0$.

$$\mu_{LI} = \mu_0 + \frac{\mu_L - \mu_0}{1 + (N_D / C_{r,d})^{\alpha_d} + (N_A / C_{r,a})^{\alpha_a}} - \frac{\mu_1}{1 + (N_D / C_{s,d} + N_A / C_{s,a})^{-2}} \tag{9}$$

$$\mu_p(T, N_{\text{eff}}, E) = \frac{\mu_{LI,p}}{\Bigl[1 + \bigl(\mu_{LI,p} E / v_{\text{sat},p}\bigr)^{\beta_{p,1} + \beta_{p,2}}\Bigr]^{1/\beta_{p,1}}}, \qquad \mu_n(T, N_{\text{eff}}, E) = \frac{\mu_{LI,n}}{\Bigl[1 + \bigl(\mu_{LI,n} E / v_{\text{sat},n}\bigr)^{\beta_n}\Bigr]^{1/\beta_n}} \tag{10}$$

where:

- $T$: device temperature (`temperature`), $\text{K}$; $t = T/300$ is the dimensionless normalized temperature;
- $N_{\text{eff}}$: local effective net doping concentration (`input_doping`), $\text{cm}^{-3}$; $N_D, N_A$ are the donor and acceptor concentrations split by the sign of $N_{\text{eff}}$ in the `"Reggiani"` model, $\text{cm}^{-3}$;
- $E$: electric field magnitude (`electric_field`), $\text{V/cm}$;
- $\mu_L$: pure lattice phonon-scattering mobility, $\text{cm}^2/(\text{V}\cdot\text{s})$ (subscript $p$ for holes, $n$ for electrons);
- $\mu_{\min}, \mu_0, \mu_1$: baseline and correction mobilities in the heavy-doping limit, $\text{cm}^2/(\text{V}\cdot\text{s})$ (subscripts $d, a$ correspond to donors and acceptors);
- $C_{\text{ref}}, C_{r,d}, C_{r,a}, C_{s,d}, C_{s,a}$: characteristic reference doping concentrations for impurity scattering, $\text{cm}^{-3}$;
- $\alpha, \alpha_d, \alpha_a$: dimensionless impurity-scattering exponents;
- $v_{\text{sat}}$: high-field saturation drift velocity, $\text{cm/s}$;
- $\beta, \beta_{p,1}, \beta_{p,2}$: dimensionless transition exponents for high-field velocity saturation;
- $\mu_{LI}, \mu$: low-field doping-corrected mobility and total mobility including high-field saturation, $\text{cm}^2/(\text{V}\cdot\text{s})$.

All parameter values for the models selected by default for the three materials (`"Selberherr"`, `"Das"`, `"Pernegger"`, corresponding to Eqs. (3)–(7)) are listed below:

| Material and Model | Carrier (`charge`) | $\mu_L$ ($\text{cm}^2/(\text{V}\cdot\text{s})$) | $\mu_{\min}$ ($\text{cm}^2/(\text{V}\cdot\text{s})$) | $C_{\text{ref}}$ ($\text{cm}^{-3}$) | $\alpha$ (dimensionless) | $\beta$ (dimensionless) | $v_{\text{sat}}$ ($\text{cm/s}$) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `"Si"` / `"Selberherr"` | hole (`> 0`) | $460.0\,t^{-2.18}$ | $45.0\,t^{-0.45}$ | $2.23\times 10^{17}\,t^{3.2}$ | $0.72\,t^{0.065}$ | $1.0$ | $9.05\times 10^6\sqrt{\tanh(312.0/T)}$ |
| `"Si"` / `"Selberherr"` | electron (`<= 0`) | $1430.0\,t^{-2.0}$ | $80.0\,t^{-0.45}$ | $1.12\times 10^{17}\,t^{3.2}$ | $0.72\,t^{0.065}$ | $2$ | $1.45\times 10^7\sqrt{\tanh(155.0/T)}$ |
| `"SiC"` / `"Das"` | hole (`> 0`) | $124\,t^{-2}$ | $15.9$ | $1.76\times 10^{19}$ | $0.34$ | $1.213\,t^{0.17}$ | $2\times 10^7\,t^{0.52}$ |
| `"SiC"` / `"Das"` | electron (`<= 0`) | $947\,t^{-2}$ | $0$ | $1.94\times 10^{17}$ | $0.61$ | $1\cdot t^{0.66}$ | $2\times 10^7\,t^{0.87}$ |
| `"Diamond"` / `"Pernegger"` | hole (`> 0`) | $2064$ | $0$ | — | — | $1$ | $1.41\times 10^7$ |
| `"Diamond"` / `"Pernegger"` | electron (`<= 0`) | $1714$ | $0$ | — | — | $1$ | $0.96\times 10^7$ |

All parameter values for the alternative `"Reggiani"` model of silicon (corresponding to Eqs. (8)–(10)) are listed below:

| Parameter | Hole (`charge > 0`) | Electron (`charge <= 0`) | Unit |
| --- | --- | --- | --- |
| $\mu_L$ | $470.50\,t^{-2.16}$ | $1441.0\,t^{-2.45 + 0.07t}$ | $\text{cm}^2/(\text{V}\cdot\text{s})$ |
| $\mu_{0,d}, \mu_{0,a}$ | $90.0\,t^{-1.3},\; 44.0\,t^{-0.8}$ | $62.2\,t^{-1.3},\; 132.0\,t^{-1.3}$ | $\text{cm}^2/(\text{V}\cdot\text{s})$ |
| $\mu_{1,d}, \mu_{1,a}$ | $28.2\,t^{-2.0},\; 28.2\,t^{-0.2}$ | $48.6\,t^{-0.7},\; 73.5\,t^{-1.25}$ | $\text{cm}^2/(\text{V}\cdot\text{s})$ |
| $\alpha_d, \alpha_a$ | $0.77,\; 0.719$ | $0.68,\; 0.72$ | dimensionless |
| $C_{r,d}, C_{r,a}$ | $1.30\times 10^{18}\,t^{2.2},\; 2.45\times 10^{17}\,t^{3.1}$ | $8.30\times 10^{16}\,t^{3.65},\; 1.22\times 10^{17}\,t^{2.65}$ | $\text{cm}^{-3}$ |
| $C_{s,d}, C_{s,a}$ | $1.10\times 10^{18}\,t^{6.2},\; 6.10\times 10^{20}$ | $4\times 10^{20},\; 7\times 10^{20}$ | $\text{cm}^{-3}$ |
| $\beta_{p,1}$ or $\beta_n$ | $2\,t^{-0.2} + \dfrac{0.6 N_A^2}{N_A^2 + (8\times 10^{17})^2} + \dfrac{0.6 N_D^2}{N_D^2 + (10^{19})^2}$ | $2.1\,t^{-0.2} + \dfrac{2 N_A^2}{N_A^2 + (10^{19})^2} + \dfrac{3 N_D^2}{N_D^2 + (10^{19})^2}$ | dimensionless |
| $\beta_{p,2}$ | $0.15\,t + \dfrac{0.8 N_A^2}{N_A^2 + (8\times 10^{17})^2} + \dfrac{0.8 N_D^2}{N_D^2 + (10^{19})^2}$ | None | dimensionless |
| $v_{\text{sat}}$ | $9.1\times 10^6\,t^{-0.4}$ | $\dfrac{2.4\times 10^7}{1 + 0.8\exp(t/2)}$ | $\text{cm/s}$ |

Mobility calculation is implemented by `Material.cal_mobility(temperature, input_doping, charge, electric_field)` in `material.py`. Mobility models are registered by name in `MOBILITY` of `mobility.py` and selected in the device file by the optional key `mobility_model`, the material's default when absent: `"Selberherr"` for `"Si"` (`"Reggiani"` also selectable), `"Das"` for `"SiC"`, and `"Pernegger"` for `"Diamond"`. The field solve and the drift take the formula from the same `Material`. In call relationships:

- `CalCurrent.drift_all` (`src/raser/core/current/cal_current.py`) in [current.md](current.md) passes `Material(my_d.material, mobility_model=my_d.mobility_model).cal_mobility` to `advance` (`src/raser/core/current/drift.py`), evaluating the local mobility at each time step using the mobility model selected by the device to compute drift displacement and the Einstein thermal diffusion standard deviation;
- `collect_by_diffusion` (`src/raser/core/current/diffusion.py`) in [current.md](current.md) calls `Material(my_d.material, mobility_model=my_d.mobility_model).cal_mobility(my_d.temperature, neff, -1, 0)` to compute the zero-field electron mobility in field-free pixel sensors;
- `_fits` and `sheet_resistance` (`src/raser/core/field/implanted_aluminium.py`, called by `sheet_resistance` in `src/raser/core/field/circuit_parameters.py`) in [field.md](field.md) call `Material("SiC").cal_mobility(..., 1, 0)` to calibrate the measured Hall mobility reduction ratio `MOBILITY_LEFT` against the zero-field hole mobility of `"Das"` and compute the sheet resistance of Al-implanted 4H-SiC resistive layers;
- `Material.draw_velocity` (`material.py`) calls `self.cal_mobility` to plot electron and hole drift velocities versus electric field;
- `CreateMobility` (`src/raser/core/field/physics_drift_diffusion.py`) in [field.md](field.md) takes the mean of `.devsim(T="T", N="NetDoping@n0", E="abs(ElectricField)")` and `.devsim(T="T", N="NetDoping@n1", E="abs(ElectricField)")` of `mobility["electron"]`, `["hole"]` of the device's `Material` to write the DEVSIM edge models `ElectronMobility`, `HoleMobility`, and `.devsim(T="T", N="NetDoping", E="0")` to write the node models `ElectronLowFieldMobility`, `HoleLowFieldMobility`.

The `"Selberherr"` model for silicon is from Ref. [2], and the `"Reggiani"` model for silicon is from Ref. [3]; the `"Das"` model for 4H-SiC is from Ref. [18], with its doping parameters originating from Ref. [19], where electron $C_{\text{ref}}$ takes the original value $1.94\times 10^{17}\ \text{cm}^{-3}$ from Ref. [19] (checked against the table of Ref. [19] parameters in the review [8]; the original of Ref. [18] was not checked, and the code used to take $1.94\times 10^{19}$) and hole $C_{\text{ref}}$ takes $1.76\times 10^{19}\ \text{cm}^{-3}$. The `"Pernegger"` model for diamond is from Ref. [21]: transient-current measurements of a $470\ \mu\text{m}$ thick single-crystal CVD diamond at room temperature with Am-241 α particles, at fields of $0.2$–$1.5\ \text{V}/\mu\text{m}$; $\mu_L$ and $v_{\text{sat}}$ are the fitted values of Eq. (7) of that paper.

### Impact Ionization Coefficients

Under high electric fields, drifting carriers acquire kinetic energy exceeding the band-gap ionization threshold within a free path and collide with the lattice to create secondary electron-hole pairs; the average number of secondary pairs generated per unit drift path length is the impact ionization coefficient $\alpha(E, T)$. Four models are implemented in code:

1. **van Overstraeten–de Man model (`"vanOverstraeten"`, default for `"Si"`)**: joins low-field and high-field Chynoweth laws at $E_0 = 4.0\times 10^5\ \text{V/cm}$, extrapolates smoothly below the measured fit lower bound $1.75\times 10^5\ \text{V/cm}$ (cutting to zero only at the numerical floor $E \le 10^3\ \text{V/cm}$ to prevent division by zero), and introduces a temperature scaling factor $\gamma(T)$ via the optical phonon energy $\hbar\omega$:

$$\gamma(T) = \frac{\tanh\bigl(\hbar\omega / (2 k T_0)\bigr)}{\tanh\bigl(\hbar\omega / (2 k T)\bigr)} \tag{11}$$

$$\alpha(E, T) = \begin{cases} 0, & E \le 10^3\ \text{V/cm} \\ \gamma(T)\,a_{\text{low}}\exp\!\left(-\dfrac{\gamma(T)\,b_{\text{low}}}{E}\right), & 10^3\ \text{V/cm} < E \le E_0 \\ \gamma(T)\,a_{\text{high}}\exp\!\left(-\dfrac{\gamma(T)\,b_{\text{high}}}{E}\right), & E > E_0 \end{cases} \tag{12}$$

2. **Okuto–Crowell model (`"Okuto"`, alternative for `"Si"`)**: expresses the prefactor and critical field as linear functions of temperature relative to $T_0 = 300.0\ \text{K}$, and sets the coefficient to zero for fields not exceeding $1.0\times 10^4\ \text{V/cm}$: cutting at $1.0\times 10^5\ \text{V/cm}$ would jump the coefficient from zero to about $3.8\times 10^{-6}\ \text{cm}^{-1}$, whereas at $1.0\times 10^4\ \text{V/cm}$ $\exp(-(b/E)^2)$ has already underflowed exactly to $0$ in float64, so the cut introduces no step:

$$\alpha(E, T) = \begin{cases} 0, & E \le 1.0\times 10^4\ \text{V/cm} \\ a\bigl[1 + c(T - T_0)\bigr] E^{\gamma_0} \exp\!\left(-\left(\dfrac{b\bigl[1 + d(T - T_0)\bigr]}{E}\right)^{\delta}\right), & E > 1.0\times 10^4\ \text{V/cm} \end{cases} \tag{13}$$

3. **Hatakeyama model (`"Hatakeyama"`, default for `"SiC"`)**: accounts for the hexagonal crystal anisotropy of 4H-SiC; when the electric field tilts by angle $\theta$ from $\langle 0001\rangle$ toward $\langle 11\bar{2}0\rangle$ (direction cosines `along_0001` $= \cos\theta$, `along_1120` $= \sin\theta$), effective coefficients are synthesized from the two principal-axis pairs $(a_{0001}, b_{0001})$ and $(a_{1120}, b_{1120})$, and set to zero for fields not exceeding $10^4\ \text{V/cm}$:

$$B = \left[\left(\frac{\sin\theta}{b_{1120}}\right)^2 + \left(\frac{\cos\theta}{b_{0001}}\right)^2\right]^{-1/2}, \qquad A = \ln\!\left(\frac{a_{0001}}{a_{1120}}\right) \tag{14}$$

$$a = a_{1120}^{(B\sin\theta / b_{1120})^2}\,a_{0001}^{(B\cos\theta / b_{0001})^2}, \qquad b(E) = B\sqrt{1 - A^2\left(\frac{B\sin\theta\cos\theta\,E}{b_{1120} b_{0001}}\right)^2} \tag{15}$$

$$\alpha(E, T) = \begin{cases} 0, & E \le 10^4\ \text{V/cm} \\ \gamma(T)\,a\exp\!\left(-\dfrac{\gamma(T)\,b(E)}{E}\right), & E > 10^4\ \text{V/cm} \end{cases} \tag{16}$$

4. **Thornber model (`"Thornber"`, selectable for `"SiC"`)**: takes the form of Thornber [22] with the parameters measured by Konstantinov et al. on 4H-SiC [23] (Eqs. (2)–(3) on p. 91, parameter sentence on p. 92): for electrons $E_R = 3\times 0.12\ \text{eV}$ comes from the numerator $3\epsilon_{in}E_r$ of the original Eq. (3), the original p. 92 gives the optical-phonon energy $E_r = 0.12\ \text{eV}$, the divisor after the division sign of the printed hole Eq. (2) is missing, and Burin et al. [8] infer that the missing divisor is $3E_r$, so holes also take $E_R = 3\times 0.12 = 0.36\ \text{eV}$, named after their author `THORNBER_PARAMETERS["Konstantinov"]` and built into `THORNBER` by `thornber("Konstantinov")`, independent of the temperature, and $0$ at $E = 0$, the limit of the expressions. $\alpha_p$ is the Thornber expression with $E_{kT} = 0$; $\alpha_n$ is its high-field limit $qE\lambda_n \gg E_R$, using only the high-field asymptote for electrons following [23]:

$$\alpha_n(E) = \frac{qE}{\epsilon_{in}}\exp\!\Bigl[-\frac{\epsilon_{in}E_R}{(qE\lambda_n)^2}\Bigr], \qquad \alpha_p(E) = \frac{qE}{\epsilon_{ip}}\exp\!\Bigl[-\frac{\epsilon_{ip}E_R}{qE\lambda_p\,(E_R + qE\lambda_p)}\Bigr] \tag{17}$$

where:

- $\alpha(E, T)$: impact ionization coefficient, $\text{cm}^{-1}$;
- $E$: electric field magnitude, $\text{V/cm}$; $T$: device temperature, $\text{K}$;
- $k$: Boltzmann constant, `BOLTZMANN_EV_PER_K` $= 8.617333262\times 10^{-5}\ \text{eV/K}$ (CODATA 2018);
- $\gamma(T)$: dimensionless temperature factor from optical phonon scattering; $\hbar\omega$ (`hbarOmega` in code) is the optical phonon energy, $\text{eV}$; $T_0$ is the reference temperature, $\text{K}$;
- $E_0$: low/high-field boundary in `"vanOverstraeten"`, $4.0\times 10^5\ \text{V/cm}$; $a_{\text{low}}, a_{\text{high}}$ are low-field and high-field prefactors, $\text{cm}^{-1}$; $b_{\text{low}}, b_{\text{high}}$ are low-field and high-field critical electric fields, $\text{V/cm}$;
- $\gamma_0, \delta$: electric-field exponents in `"Okuto"` (dimensionless), equal to $1.0$ and $2.0$ respectively; the parameters `gamma` and `delta` of `OKUTO` in code; $a$ is the prefactor, $\text{V}^{-1}$; $b$ is the critical electric field, $\text{V/cm}$; $c, d$ are temperature coefficients, $\text{K}^{-1}$;
- $\theta$: off-axis angle (`angle_deg`) of the electric field from $\langle 0001\rangle$ toward $\langle 11\bar{2}0\rangle$ in `"Hatakeyama"`, in degrees, defaulting to `OFF_AXIS_DEG = 4.0` (corresponding to a surface-normal planar device electric field on a $4^\circ$ off-axis 4H-SiC epitaxial wafer);
- $a_{0001}, a_{1120}$: 4H-SiC prefactors along $\langle 0001\rangle$ and $\langle 11\bar{2}0\rangle$, $\text{cm}^{-1}$; $b_{0001}, b_{1120}$ are the critical fields along those two axes, $\text{V/cm}$; $A$ (dimensionless), $B$ ($\text{V/cm}$), $a$ ($\text{cm}^{-1}$), and $b(E)$ ($\text{V/cm}$) are the synthesized parameters;
- $\epsilon_{in}, \epsilon_{ip}$: effective ionization threshold energies of electrons and holes in `"Thornber"` (`eps_i` in code), $\text{eV}$; $E_R = 3E_p$ (`E_R`), with $E_p = 0.12\ \text{eV}$ the optical phonon energy; $\lambda_n, \lambda_p$ are the mean free paths (`mfp`), $\text{cm}$; energies are put in $\text{eV}$ and lengths in $\text{cm}$, with $q = 1\ \text{e}$, so that $qE\lambda$ is $E\lambda$ in $\text{eV}$ and $qE/\epsilon$ is $E/\epsilon$ in $\text{cm}^{-1}$, term by term the code's `E * mfp` and `E / eps_i`.

All parameter values for the four impact ionization models are listed below:

| Model | Common Parameters | Carrier | Carrier-Specific Parameters |
| --- | --- | --- | --- |
| `"vanOverstraeten"` | $E_{\text{th}} = 10^3\ \text{V/cm}$ (numerical floor), $E_0 = 4.0\times 10^5\ \text{V/cm}$, $\hbar\omega = 0.063\ \text{eV}$, $T_0 = 293.0\ \text{K}$ | electron (`charges < 0`) | $a_{\text{low}} = 7.03\times 10^5\ \text{cm}^{-1}$, $a_{\text{high}} = 7.03\times 10^5\ \text{cm}^{-1}$, $b_{\text{low}} = 1.231\times 10^6\ \text{V/cm}$, $b_{\text{high}} = 1.231\times 10^6\ \text{V/cm}$ |
| `"vanOverstraeten"` | Same as above | hole (`charges > 0`) | $a_{\text{low}} = 1.582\times 10^6\ \text{cm}^{-1}$, $a_{\text{high}} = 6.71\times 10^5\ \text{cm}^{-1}$, $b_{\text{low}} = 2.036\times 10^6\ \text{V/cm}$, $b_{\text{high}} = 1.693\times 10^6\ \text{V/cm}$ |
| `"Okuto"` | $E_{\text{th}} = 1.0\times 10^4\ \text{V/cm}$, $T_0 = 300.0\ \text{K}$, $\gamma_0 = 1.0$, $\delta = 2.0$ | electron (`charges < 0`) | $a = 0.426\ \text{V}^{-1}$, $b = 4.81\times 10^5\ \text{V/cm}$, $c = 3.05\times 10^{-4}\ \text{K}^{-1}$, $d = 6.86\times 10^{-4}\ \text{K}^{-1}$ |
| `"Okuto"` | Same as above | hole (`charges > 0`) | $a = 0.243\ \text{V}^{-1}$, $b = 6.53\times 10^5\ \text{V/cm}$, $c = 5.35\times 10^{-4}\ \text{K}^{-1}$, $d = 5.67\times 10^{-4}\ \text{K}^{-1}$ |
| `"Hatakeyama"` | $E_{\text{th}} = 10^4\ \text{V/cm}$, $\theta = 4.0^\circ$ (`OFF_AXIS_DEG`), $\hbar\omega = 0.19\ \text{eV}$, $T_0 = 300.0\ \text{K}$ | electron (`charges < 0`) | $a_{0001} = 1.76\times 10^8\ \text{cm}^{-1}$, $a_{1120} = 2.10\times 10^7\ \text{cm}^{-1}$, $b_{0001} = 3.30\times 10^7\ \text{V/cm}$, $b_{1120} = 1.70\times 10^7\ \text{V/cm}$ |
| `"Hatakeyama"` | Same as above | hole (`charges > 0`) | $a_{0001} = 3.41\times 10^8\ \text{cm}^{-1}$, $a_{1120} = 2.96\times 10^7\ \text{cm}^{-1}$, $b_{0001} = 2.50\times 10^7\ \text{V/cm}$, $b_{1120} = 1.60\times 10^7\ \text{V/cm}$ |
| `"Thornber"` | $E_R = 0.36\ \text{eV}$ | electron (`charges < 0`) | $\epsilon_{in} = 10\ \text{eV}$, $\lambda_n = 2.99\times 10^{-7}\ \text{cm}$ |
| `"Thornber"` | Same as above | hole (`charges > 0`) | $\epsilon_{ip} = 7\ \text{eV}$, $\lambda_p = 3.25\times 10^{-7}\ \text{cm}$ |

The dictionaries `VAN_OVERSTRAETEN` and `OKUTO`, the parameter-set registry `THORNBER_PARAMETERS`, its factory function `thornber(parameter_set="Konstantinov")` (returning `{"electron": Formula, "hole": Formula}`, raising `ValueError` for an unknown parameter-set name), the `THORNBER` it builds from `thornber("Konstantinov")`, and the function `hatakeyama(carrier, angle_deg=OFF_AXIS_DEG)` are defined in `impact_ionization.py` (returning `Formula` objects with independent variables `["E", "T"]`, `THORNBER` independent of the temperature), and the unified Python evaluation entry point is `Material.cal_coefficient(electric_field, charges, temperature)` in `material.py`. The default `avalanche_model` of `Material` is `"vanOverstraeten"` for `"Si"`, `"Hatakeyama"` for `"SiC"`, and `None` for `"Diamond"` (a code comment notes that undoped MIM diamond devices have no gain). The device file selects one by `avalanche_model`, the default when absent. The models each material can select are listed in `AVALANCHE_MODELS` in `material.py`, each name giving an electron and a hole `Formula`: `"vanOverstraeten"` and `"Okuto"` for `"Si"`, `"Hatakeyama"` and `"Thornber"` for `"SiC"`, none for `"Diamond"`. In call relationships:

- `CreateImpactGeneration` (`src/raser/core/field/physics_avalanche.py`) in [field.md](field.md) calls `.devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T")` on `impact_ionization["electron"]`, `["hole"]` of the device's `Material` to generate the DEVSIM continuity-equation edge models `Ion_coeff_n` and `Ion_coeff_p` (on two- and three-dimensional meshes, element models of the same names with the cell field `CellField` in place of `abs(ElectricField)`); `"Hatakeyama"` takes the default `OFF_AXIS_DEG = 4.0` degrees, and `"Thornber"` is Eq. (17);
- `DevsimField._integrate_planar_gain` (`src/raser/core/field/devsim_field.py`) in [field.md](field.md) calls `Material(my_d.material, avalanche_model=my_d.avalanche_model).cal_coefficient(abs(E), ±1, my_d.temperature)` to integrate along the 1D centerline depth profile for the steady-state planar multiplication factor (used by `CalCurrentGain._build_planar_gain_carriers` in [current.md](current.md));
- `CalCurrentGain._build_local_gain_carriers` (`src/raser/core/current/cal_current.py`) in [current.md](current.md) calls `Material(my_d.material, avalanche_model=my_d.avalanche_model).cal_coefficient(field, charge_sign, my_d.temperature)` to integrate impact ionization coefficients piecewise along primary carrier drift paths in multi-dimensional fields.

The van Overstraeten–de Man coefficients are from Ref. [4] (measured fit range: lower bound $1.75\times 10^5\ \text{V/cm}$; upper bound $6.0\times 10^5\ \text{V/cm}$ in the Abstract p. 583 and $6.40\times 10^5\ \text{V/cm}$ in the Conclusions p. 605; the code extrapolates smoothly below $1.75\times 10^5\ \text{V/cm}$ and cuts to zero only for $E \le 10^3\ \text{V/cm}$ to prevent division by zero at $E=0$, where $\exp(-b/E)$ already underflows to $0$ in IEEE 754 double precision so no step is introduced), the Okuto–Crowell model is from Ref. [5] (Eqs. (7)–(9) and Table 1, p. 163, with all 10 silicon parameters matching the original table verbatim; the original fit spans $1\text{–}10\times 10^5\ \text{V/cm}$ with 4% average error, while the code extrapolates smoothly over $1.0\times 10^4\text{–}1.0\times 10^5\ \text{V/cm}$—at $E = 1.0\times 10^5\ \text{V/cm}$ and $300\ \text{K}$, $\alpha_n \approx 3.82\times 10^{-6}\ \text{cm}^{-1}$ and $\alpha_p \approx 7.36\times 10^{-15}\ \text{cm}^{-1}$, contributing less than $2\times 10^{-8}$ over $50\ \mu\text{m}$ of silicon—and implements only the pseudolocal ionization coefficients without the boundary dark-space distances $D_n = E_{in}/(qE)$ and $D_p = E_{ip}/(qE)$ of Eqs. (3)–(4) and (11)–(12), where $E_{in}=1.1\ \text{eV}$ and $E_{ip}=1.8\ \text{eV}$ in silicon), the Hatakeyama principal-axis parameters and off-axis synthesis formulas are from Refs. [6, 7], the Thornber form is from Ref. [22], and its 4H-SiC parameters are from Ref. [23] (the values are checked against the table of Ref. [23] in the review [8]; the original of Ref. [23] was not checked). In the `"vanOverstraeten"` temperature factor $\gamma(T)$, the optical-phonon mean-free-path ratio $\lambda/\lambda_0 = \tanh(\varepsilon_r / (2 k T))$ comes from Crowell & Sze [15] Eq. (1) (p. 242) with the silicon Raman optical-phonon energy $\hbar\omega = \varepsilon_r = 0.063\ \text{eV}$ from Table I (p. 242); multiplying both $a$ and $b$ by $\gamma(T)$ is derived from $a, b \propto 1/\lambda$ and is not written explicitly in either Ref. [4] or Ref. [15], and neither paper specifies the reference temperature $T_0 = 293.0\ \text{K}$ (Ref. [15] Table I uses $300\ \text{K}$). For `"Hatakeyama"`, $\hbar\omega = 0.19\ \text{eV}$ is from Ref. [17], where it is given only for electrons while the code uses the same value for holes.

### Band Structure, Intrinsic Carrier Concentration, Thermal Velocities, and Bandgap Narrowing

In a non-degenerate semiconductor in thermal equilibrium, the conduction-band effective density of states $N_c(T)$, the valence-band effective density of states $N_v(T)$, and the band gap $E_g(T)$ determine the intrinsic carrier concentration $n_i(T)$:

$$n_i(T) = \sqrt{N_c(T)\,N_v(T)}\,\exp\!\left(-\frac{E_g(T)}{2 k T}\right) \tag{18}$$

#### Temperature-Dependent Silicon Bands and Thermal Velocities

The intrinsic band gap of silicon (`"Si"`) uses the Varshni form [24] with Thurmond's parameters for silicon [25] (Eq. [21], Tables I and III):

$$E_{g0}(T) = E_{g0}(0) - \frac{\alpha T^2}{T + \beta}, \qquad E_{g0}(0) = 1.1700\ \text{eV},\quad \alpha = 4.73\times 10^{-4}\ \text{eV/K},\quad \beta = 636\ \text{K} \tag{19a}$$

The conduction- and valence-band effective densities of states follow Green 1990 [16] (Eqs. (2)–(6), (13), and Tables I and III):

$$N_c(T) = 2\left(\frac{2\pi m_{dc}^*(T)\,k T}{h^2}\right)^{3/2}\times 10^{-6}, \qquad m_{dc}^*(T) = \left(36\,m_l^*\,{m_t^*(T)}^2\right)^{1/3} \tag{19b}$$

$$m_l^* = 0.9163\,m_0, \qquad m_t^*(T) = 0.1905\,m_0\,\frac{E_{g0}(0)}{E_{g0}(T)}$$

$$N_v(T) = 2\left(\frac{2\pi m_0 k T}{h^2}\right)^{3/2}\left(\frac{m_{dv}^*(T)}{m_0}\right)^{3/2}\times 10^{-6}, \qquad \left(\frac{m_{dv}^*(T)}{m_0}\right)^{3/2} = \frac{a + bT + cT^2 + dT^3 + eT^4}{1 + fT + gT^2 + h_v T^3 + i_v T^4} \tag{19c}$$

where $a = 0.4435870$, $b = 0.3609528\times 10^{-2}$, $c = 0.1173515\times 10^{-3}$, $d = 0.1263218\times 10^{-5}$, $e = 0.3025581\times 10^{-8}$, $f = 0.4683382\times 10^{-2}$, $g = 0.2286895\times 10^{-3}$, $h_v = 0.7469271\times 10^{-6}$, and $i_v = 0.1727481\times 10^{-8}$ (with $T$ in $\text{K}$). With CODATA 2018 constants at $300\ \text{K}$, $E_{g0} = 1.1245\ \text{eV}$ (Thurmond Eq. [21]; Green Table I lists $1.1242\ \text{eV}$), $N_c = 2.857\times 10^{19}\ \text{cm}^{-3}$, $N_v = 3.105\times 10^{19}\ \text{cm}^{-3}$, and $n_i = 1.068\times 10^{10}\ \text{cm}^{-3}$.

Silicon carrier thermal velocities (`silicon_thermal_velocities(T)`) also follow Green 1990 [16] (Eqs. (10)–(12) and Table I):

$$v_{\text{th},n}(T) = \sqrt{\frac{8 k T}{\pi m_{tc}^*(T)}}\times 100, \qquad m_{tc}^*(T) = \frac{4 m_l^*}{\left(1 + \sqrt{m_l^*/m_t^*(T)}\,\dfrac{\arcsin\delta}{\delta}\right)^2}, \qquad \delta = \sqrt{\frac{m_l^* - m_t^*(T)}{m_l^*}} \tag{19d}$$

$$v_{\text{th},p}(T) = \sqrt{\frac{8 k T}{\pi m_{tv}^*}}\times 100, \qquad m_{tv}^* = 0.41\,m_0 \tag{19e}$$

where $v_{\text{th},n}$ and $v_{\text{th},p}$ are in $\text{cm/s}$ ($2.046\times 10^7\ \text{cm/s}$ and $1.681\times 10^7\ \text{cm/s}$ at $300\ \text{K}$; Green 1990 Table I lists $m_{tv}^*/m_0 = 0.42$ at $150\ \text{K}$, $0.41$ over $200\text{–}300\ \text{K}$, $0.40$ at $400\ \text{K}$, and $0.39$ at $500\ \text{K}$, adopted here as a constant $0.41\,m_0$ approximation near room temperature).

#### Silicon Bandgap Narrowing (`"Slotboom"`)

The heavy-doping silicon bandgap narrowing model `"Slotboom"` (`BANDGAP_NARROWING["Si"]["Slotboom"]` and `slotboom_reference_shift_j(T)`) follows Slotboom & de Graaff 1976 [26] (Eqs. (18)–(19)) and Slotboom 1977 [27] (Eqs. (1), (12)–(13)):

$$\Delta V_{g0}(N) = V_1\left(\ln\frac{N}{N_0} + \sqrt{\ln^2\frac{N}{N_0} + C}\right), \qquad V_1 = 9\ \text{mV},\quad N_0 = 10^{17}\ \text{cm}^{-3},\quad C = 0.5 \tag{19f}$$

$$n_{i0,\text{Slotboom}}^2(T) = C_S T^3 \exp\!\left(-\frac{q V_{g0}}{k T}\right), \qquad C_S = 9.61\times 10^{32}\ \text{cm}^{-6}\text{K}^{-3},\quad V_{g0} = 1.206\ \text{V} \tag{19g}$$

$$\Delta E_{g,\text{ref}}(T) = 2 k T \ln\!\left(\frac{n_{i0,\text{Slotboom}}(T)}{n_{i0,\text{Green}}(T)}\right), \qquad \Delta E_g(N, T) = \Delta E_{g,\text{ref}}(T) + q\,\Delta V_{g0}(N) \tag{19h}$$

The effective band gap is $E_{g,\text{eff}}(N, T) = E_{g0}(T) - \Delta E_g(N, T)$, yielding the effective intrinsic carrier concentration $n_{ie}(N, T) = \sqrt{N_c N_v}\exp(-E_{g,\text{eff}}/(2kT)) = n_{i0,\text{Slotboom}}(T)\exp(q\Delta V_{g0}(N)/(2kT))$, where $N = \max(|N_D| + |N_A|, 1\ \text{cm}^{-3})$ is the nodal total doping concentration ($\text{cm}^{-3}$). Because Slotboom 1977 Eq. (1) rests on a linear band-gap approximation valid for $T \ge 250\ \text{K}$, requesting `"Slotboom"` at $T < 250\ \text{K}$ raises `ValueError` rather than extrapolating (set `bandgap_narrowing` to `null` at cryogenic temperatures).

#### 4H-SiC and Diamond Bands

`"SiC"` and `"Diamond"` retain constant band gaps and $T^{1.5}$ effective densities of states:

$$N_c(T) = N_{c0}\left(\frac{T}{T_{\text{ref}}}\right)^{1.5}, \qquad N_v(T) = N_{v0}\left(\frac{T}{T_{\text{ref}}}\right)^{1.5} \tag{19i}$$

where:

- $T$: temperature, $\text{K}$;
- $N_c(T), N_v(T)$: conduction and valence band effective densities of states, $\text{cm}^{-3}$; $T_{\text{ref}}$ is $300\ \text{K}$ for `"Diamond"` and $1\ \text{K}$ for `"SiC"`;
- $E_g$: band gap, $\text{J}$ (obtained by multiplying the band gap in $\text{eV}$ by the CODATA 2018 elementary charge $1.602176634\times 10^{-19}\ \text{J/eV}$);
- $k$: Boltzmann constant, CODATA 2018 value $1.380649\times 10^{-23}\ \text{J/K}$ (corresponding to $8.617333262\times 10^{-5}\ \text{eV/K}$); $h = 6.62607015\times 10^{-34}\ \text{J}\cdot\text{s}$; $m_0 = 9.1093837015\times 10^{-31}\ \text{kg}$;
- $n_i(T)$: intrinsic carrier concentration, $\text{cm}^{-3}$.

Formulas and parameters for each material in `BAND_STRUCTURE` (`band_structure.py`) are listed below:

| Material | `N_c` ($\text{cm}^{-3}$) | `N_v` ($\text{cm}^{-3}$) | `E_g` ($\text{J}$) | $E_g$, $N_c$, $N_v$, $n_i$ at $300\ \text{K}$ |
| --- | --- | --- | --- | --- |
| `"Si"` | Eq. (19b) above (Green 1990 Eqs. (2)–(6)) | Eq. (19c) above (Green 1990 Eqs. (3), (13)) | Eq. (19a) above (Thurmond 1975 Eq. [21]) $\times q$ | $1.1245\ \text{eV}$, $2.857\times 10^{19}$, $3.105\times 10^{19}$, $1.068\times 10^{10}\ \text{cm}^{-3}$ |
| `"SiC"` | `3.25e15*pow(T, 1.5)` | `4.8e15*pow(T, 1.5)` | `3.26*1.602176634e-19` | $3.26\ \text{eV}$, $1.69\times 10^{19}$, $2.49\times 10^{19}$, $8.50\times 10^{-9}\ \text{cm}^{-3}$ |
| `"Diamond"` | `1.8e19*pow(T/300, 1.5)` | `1.5e19*pow(T/300, 1.5)` | `5.47*1.602176634e-19` | $5.47\ \text{eV}$, $1.80\times 10^{19}$, $1.50\times 10^{19}$, $1.86\times 10^{-27}\ \text{cm}^{-3}$ |

This model is built by `_material` in `band_structure.py` as the dictionary `BAND_STRUCTURE[material]`, whose entries contain four `Formula` objects `"N_c"`, `"N_v"`, `"E_g"`, and `"n_i"` in the independent variable `["T"]`; the module also provides `BANDGAP_NARROWING` (currently registering `BANDGAP_NARROWING["Si"]["Slotboom"]`), `SLOTBOOM_MIN_TEMPERATURE_K = 250.0`, `slotboom_reference_shift_j(temperature)`, and `silicon_thermal_velocities(temperature)`. In call relationships, `CreateSiliconConstant`, `CreateSiliconCarbideConstant`, and `CreateDiamondConstant` (`src/raser/core/field/create_parameter.py`) in [field.md](field.md) call `.value(T=T)` on `BAND_STRUCTURE[material]`: without bandgap narrowing they write the DEVSIM region parameters `N_c`, `N_v`, `E_g`, `n_i`, `n1 = n_i`, and `p1 = n_i`; with `"Slotboom"` enabled on silicon they write region parameters `N_c`, `N_v`, `E_g0`, `n_i0` and create node models `TotalDoping`, `BandgapNarrowing`, `E_g`, `n_i`, `n1`, and `p1` from Eqs. (19f)–(19h). `free_holes` in `incomplete_ionization.py` of this package calls `BAND_STRUCTURE[material]["N_v"].value(T=temperature_k)` to compute the valence-band effective density of states (used by `implanted_aluminium.py` in [field.md](field.md) to compute the sheet resistance of Al-implanted 4H-SiC layers). The effective densities of states of 4H-SiC are derived from $N = 2 M_c (2\pi m^* k T / h^2)^{3/2}$ with $M_c = 3$ conduction-band valleys ($0.37\,m_0$ per valley) and valence-band hole mass $1.0\,m_0$, see Ref. [8] (Sec. 6).

### Dopants and Incomplete Ionization

Substitutional dopants can occupy crystallographically inequivalent lattice sites of different symmetry (such as hexagonal and cubic sites in 4H-SiC, each with fraction $0.5$), and at heavy doping the ionization energy decreases linearly with the cube root of total dopant concentration $N$ according to the Pearson–Bardeen relation; when the ionization energy is not negligible, each level is only partially ionized under Boltzmann statistics. The effective ionization energy $\Delta E_i(N)$, characteristic carrier concentration $n_{1,i}(T)$, and total ionized fraction $N_{\text{ion}}/N$ for the $i$-th site level are:

$$\Delta E_i(N) = \Delta E_{0,i} - \alpha_{\text{fall}}\,N^{1/3} \tag{20}$$

$$n_{1,i}(T) = N_{\text{band}}\exp\!\left(-\frac{\Delta E_i(N)}{k T}\right) \tag{21}$$

$$\frac{N_{\text{ion}}}{N} = \sum_{i} \begin{cases} \dfrac{f_i\,n_{1,i}(T)}{n_{1,i}(T) + g\,c}, & c > 0 \\ f_i, & c \le 0 \end{cases} \tag{22}$$

For a semiconductor layer containing a single-level acceptor concentration $N_A$ (partially ionized) and a fully ionized compensating donor concentration $N_D$, neglecting free electrons and intrinsic carrier concentration $n_i$, the free hole concentration $p$ solved from the charge-neutrality condition $p + N_D = N_A^-$, i.e., $p(p + N_D) = (N_A - N_D - p)\,p_1 / g$ (where $p_1 = N_v(T)\exp\!\left(-\Delta E(N_A)/(k T)\right)$), is:

$$a = \frac{N_v(T)}{g}\exp\!\left(-\frac{\Delta E(N_A)}{k T}\right), \qquad s = \sqrt{a\,(N_A - N_D)}, \qquad t = \frac{N_D + a}{s} \tag{23}$$

$$p = \frac{2 s}{t + \sqrt{t^2 + 4}} \tag{24}$$

Eq. (24) is the positive root of $p^2 + (N_D + a)\,p - a\,(N_A - N_D) = 0$ written without a subtraction, which avoids cancellation: in freeze-out, where $p$ is tens of orders of magnitude below $N_D$, its error is only the rounding of double precision. Below the smallest positive normal float (about $2.2\times10^{-308}\ \text{cm}^{-3}$) $p$ loses its significant digits one by one, and further down it rounds to $0$. $s$ is computed as $\sqrt{(N_v/g)(N_A - N_D)}$ times $\exp\!\left(-\Delta E/(4 k T)\right)$ twice, so that $s$ is still a number where $a$ is below the smallest positive float. For $s = 0$ ($N_A = N_D$, or $s$ itself below the smallest positive float) $p = 0$; $N_A < N_D$ raises `ValueError`.

where:

- $\Delta E_{0,i}, \Delta E_i(N)$: ionization energy of the $i$-th level (relative to the corresponding band edge) in the low-doping limit and at concentration $N$, $\text{eV}$;
- $f_i$: fraction of dopant atoms occupying the $i$-th site level (dimensionless, satisfying $\sum_i f_i = 1$);
- $\alpha_{\text{fall}}$: Pearson–Bardeen coefficient for concentration-dependent reduction of ionization energy (`fall_ev_cm` in code), $\text{eV}\cdot\text{cm}$;
- $N$: concentration of the dopant species (`concentration_cm3` or `acceptors_cm3`), $\text{cm}^{-3}$;
- $N_{\text{band}}$: effective density of states of the corresponding band ($N_c$ for donors, $N_v$ for acceptors), $\text{cm}^{-3}$;
- $n_{1,i}(T)$: characteristic carrier concentration of the $i$-th level, $\text{cm}^{-3}$;
- $c$: free carrier concentration (`carriers` in code; electron concentration $n$ for donors, hole concentration $p$ for acceptors), $\text{cm}^{-3}$; when $c \le 0$, complete ionization $f_i$ is returned directly to avoid $0/0$ if $n_{1,i}$ underflows to $0$ during low-temperature freeze-out;
- $g$: dopant level degeneracy factor (`degeneracy` in code, dimensionless), $2.0$ for donors and $4.0$ for acceptors;
- $k$: Boltzmann constant, `BOLTZMANN_EV_PER_K` $= 8.617333262\times 10^{-5}\ \text{eV/K}$;
- $T$: temperature (`T` or `temperature_k`), $\text{K}$;
- $N_A, N_D$: acceptor concentration (`acceptors_cm3`) and compensating donor concentration (`donors_cm3`), $\text{cm}^{-3}$;
- $\Delta E(N_A)$: effective ionization energy at acceptor concentration $N_A$ (computed by Eq. (20)), $\text{eV}$;
- $p_1$: characteristic hole concentration of the single-level acceptor $N_v(T)\exp\!\left(-\Delta E(N_A)/(k T)\right)$, $\text{cm}^{-3}$;
- $a, s, p$: reduced characteristic hole concentration ($p_1 / g$), concentration scale (`scale_cm3` in code), and the resulting free hole concentration (return value), $\text{cm}^{-3}$;
- $t$: $N_D + a$ in units of $s$ (`taken` in code), dimensionless.

All material and dopant parameters registered in `DOPANTS` (`dopants.py`) are listed below:

| Material | Element | Type `kind` | Levels and Fractions `levels` ($(\Delta E_{0,i}\ [\text{eV}],\, f_i)$) | Degeneracy `degeneracy` | `fall_ev_cm` ($\text{eV}\cdot\text{cm}$) |
| --- | --- | --- | --- | --- | --- |
| `"Si"` | `"P"` | `"donor"` | `((0.046, 1.0),)` | `2.0` | `0.0` |
| `"Si"` | `"As"` | `"donor"` | `((0.054, 1.0),)` | `2.0` | `0.0` |
| `"Si"` | `"Sb"` | `"donor"` | `((0.043, 1.0),)` | `2.0` | `0.0` |
| `"Si"` | `"B"` | `"acceptor"` | `((0.044, 1.0),)` | `4.0` | `0.0` |
| `"SiC"` | `"N"` | `"donor"` | `((0.0533, 0.5), (0.0996, 0.5))` | `2.0` | `0.0` |
| `"SiC"` | `"P"` | `"donor"` | `((0.057, 0.5), (0.113, 0.5))` | `2.0` | `0.0` |
| `"SiC"` | `"Al"` | `"acceptor"` | `((0.216, 1.0),)` | `4.0` | `3e-8` |
| `"SiC"` | `"B"` | `"acceptor"` | `((0.311, 1.0),)` | `4.0` | `0.0` |
| `"Diamond"` | `"B"` | `"acceptor"` | `((0.3685, 1.0),)` | `4.0` | `0.0` |
| `"Diamond"` | `"N"` | `"donor"` | `((1.7, 1.0),)` | `2.0` | `0.0` |
| `"Diamond"` | `"P"` | `"donor"` | `((0.60, 1.0),)` | `2.0` | `0.0` |

The dopant table is defined in `DOPANTS` and `Dopant` in `dopants.py`; the free-hole solver `free_holes(material, element, acceptors_cm3, donors_cm3, temperature_k)` is defined in `incomplete_ionization.py`. In call relationships, `holes` (`src/raser/core/field/implanted_aluminium.py`, called by `sheet_resistance`, which is in turn used by `src/raser/core/field/circuit_parameters.py` to build resistive-layer equivalent circuits) in [field.md](field.md) calls `free_holes("SiC", "Al", acceptors_cm3, donors_cm3, temperature_k)` to compute the free hole concentration in Al-implanted 4H-SiC layers. Degeneracy factors, silicon dopant ionization energies, and Boltzmann incomplete-ionization statistics are from Ref. [1] (Sec. 1.4.3); the $N^{1/3}$ ionization-energy lowering law is from Ref. [9]; 4H-SiC site-resolved ionization energies and incomplete ionization are reviewed in Ref. [8] (Secs. 10.1–10.2, where nitrogen donors follow the fit of Schöner et al. and boron uses only the shallow acceptor level $311\ \text{meV}$); the concentration dependence of the Al acceptor ionization energy and compensated charge-neutrality equation in 4H-SiC are from Ref. [10]; and the ionization energies of boron, nitrogen, and phosphorus in diamond are from Refs. [11, 12, 13], respectively.

### SRH Recombination

Non-equilibrium electrons and holes undergo indirect recombination or thermal generation via localized deep-level trap centers in the band gap (Shockley-Read-Hall process). The SRH net recombination rate $U_{\text{SRH}}$ is:

$$U_{\text{SRH}} = \frac{n p - n_i^2}{\tau_p (n + n_1) + \tau_n (p + p_1)} \tag{25}$$

where:

- $U_{\text{SRH}}$: SRH net recombination rate, $\text{cm}^{-3}\cdot\text{s}^{-1}$;
- $n, p$: electron and hole concentrations, $\text{cm}^{-3}$;
- $n_i$: intrinsic carrier concentration, $\text{cm}^{-3}$;
- $n_1, p_1$: electron and hole concentrations when the Fermi level coincides with the trap level, $\text{cm}^{-3}$; the code places traps at the intrinsic level, setting $n_1 = p_1 = n_i$ (a comment notes that if traps were at midgap, $n_1/p_1 = N_c/N_v$);
- $\tau_n, \tau_p$ are the electron and hole SRH lifetimes in seconds. Silicon has default lifetimes of 1 ms and 1 ms, diamond uses 560 ns and 240 ns, and 4H-SiC uses the following expression. The silicon default reflects the order of magnitude of lifetimes in detector-grade silicon. Based on diode leakage, Ref. [29] uses 1.35 ms for each carrier. Ref. [30] reports generation lifetimes of 1–10 ms. The default supports an order-of-magnitude estimate of leakage and cannot predict the current of a specific wafer or process precisely.

$$
\tau_i(N_{\rm dop},T) =
\frac{\tau_{i,0}}{1+[N_{\rm dop}/(3\times10^{17}\,\mathrm{cm}^{-3})]^{0.3}}
\left(\frac{T}{300\,\mathrm K}\right)^{1.72},
\qquad \tau_{n,0}=2.5\,\mu\mathrm{s},\quad \tau_{p,0}=0.5\,\mu\mathrm{s}.
$$

Zhao et al. [28], p. 378, Eq. (7), give the 4H-SiC electron lifetime and set the hole lifetime to 0.2 times the electron lifetime; Table 1 on p. 379 gives prefactors of 2.5 μs and 0.5 μs. Their $N_i$ is the total ionized impurity concentration.

RASER uses $N_{\rm dop}=N_D+N_A$, the sum of donor and acceptor concentrations in $\mathrm{cm}^{-3}$, at each node and the region temperature $T$ in K; it also uses this sum in compensated regions.

`SRH` (a `Formula` in independent variables `["n", "p", "n_i", "n1", "p1", "tau_n", "tau_p"]`) and `SRH_LIFETIME` are defined in `recombination.py`. In call relationships:

- The material initializers in [field.md](field.md) set `taun` and `taup` as region constants for silicon and diamond and as node expressions from `SIC_SRH_LIFETIME` for 4H-SiC. An explicit device-file lifetime sets that carrier’s lifetime in seconds throughout the region. Silicon devices can set both lifetimes independently through `srh_lifetime`.
- `CreateSRH` (`src/raser/core/field/physics_drift_diffusion.py`) in [field.md](field.md) calls `SRH.devsim(n="Electrons", p="Holes", n_i="n_i", n1="n1", p1="p1", tau_n="taun", tau_p="taup")` to create node model `USRH`, which is added to the additional recombination term `U_const` (and, when irradiation is enabled, the irradiation-defect recombination rate `U_r` generated by `src/raser/core/field/physics_irradiation.py`, see [field.md](field.md)) to form the continuity-equation source terms `ElectronGeneration` and `HoleGeneration`.

The SRH recombination rate is given in Ref. [1], Sec. 1.5.4, and in the original paper [14]. The 4H-SiC electron and hole lifetime prefactors, $2.5\ \mu\text{s}$ and $0.5\ \mu\text{s}$, are from Ref. [28]; the hole lifetime is 0.2 times the electron lifetime. Table III of [20] gives a minority-carrier lifetime of 484 ns in the epitaxial layer of an unirradiated NJU-PiN.

#### Why set electron and hole lifetimes separately

A defect can have different capture cross sections for electrons and holes, so $\tau_n$ and $\tau_p$ can differ. The local carrier densities determine how strongly each lifetime affects recombination.

Under reverse bias, where $n,p\ll n_i$ in the depleted region, substituting the model's $n_1=p_1=n_i$ into Eq. (25) gives a thermal generation rate $-U_{\mathrm{SRH}}\simeq n_i/(\tau_n+\tau_p)$. Swapping the lifetimes preserves their sum. When bulk generation in the depleted region dominates leakage, reverse I–V alone gives little information about the individual lifetimes.

In a quasi-neutral region, let $n_0,p_0$ be the thermal equilibrium densities, with $n_0p_0=n_i^2$. Linearizing Eq. (25) about equilibrium for equal small perturbations $\delta n=\delta p$ gives the reciprocal of the local small-signal SRH recombination lifetime $\tau_{\mathrm{loc}}$

$$
\frac{1}{\tau_{\mathrm{loc}}}
= \left.\left(\frac{\partial U_{\mathrm{SRH}}}{\partial n} +
\frac{\partial U_{\mathrm{SRH}}}{\partial p}\right)\right|_{n_0,p_0}
= \frac{n_0+p_0}{\tau_p(n_0+n_i)+\tau_n(p_0+n_i)}.
$$

Under low injection in a quasi-neutral region, the local lifetime approaches the minority carrier's SRH lifetime when the term containing the majority carrier density dominates the denominator.

- In p-type material, electrons are the minority carriers. When $p_0\gg n_i$ and $\tau_n(p_0+n_i)\gg\tau_p(n_0+n_i)$, $\tau_{\mathrm{loc}}\simeq\tau_n$.
- In n-type material, holes are the minority carriers. When $n_0\gg n_i$ and $\tau_p(n_0+n_i)\gg\tau_n(p_0+n_i)$, $\tau_{\mathrm{loc}}\simeq\tau_p$.

The [silicon lifetime scan](../stages/field.md#scanning-electron-and-hole-lifetimes-in-silicon) compares leakage and local recombination lifetimes before and after the swap. The transport stage sets drift attenuation lifetimes separately.

## Algorithms

### Built-in Constants

The table lists the built-in physical constants and numerical parameters in `src/raser/core/model/`. The device JSON entry `"parameter": {"name": ..., "value": ...}` can override one DEVSIM region parameter. For silicon the solver resolves `taun` or `taup` before region initialization. The same carrier cannot also be set via `srh_lifetime`. The `create_parameter` function in [field.md](field.md) applies other overrides after initialization, including those for `eps`, `Permittivity`, `N_c`, `N_v`, `E_g`, `n_i`, `n1` and `p1` from `RELATIVE_PERMITTIVITY` and `BAND_STRUCTURE`. Python calculations such as `Material` and `free_holes` use the table values.

| Constant or Built-in Parameter | `"Si"` | `"SiC"` | `"Diamond"` | Common / Fixed Value | Unit | Location and Meaning |
| --- | --- | --- | --- | --- | --- | --- |
| `RELATIVE_PERMITTIVITY` | `11.9` | `9.76` | `5.7` | — | dimensionless | `material.py`, static relative permittivity $\varepsilon_r$ |
| `m_e` | — | — | — | `9.1093837015e-31` | $\text{kg}$ | `ELECTRON_MASS_KG` in `constants.py`, CODATA 2018 free electron rest mass |
| `x_step`, sample count | — | — | — | `1000`, `1001` | $\text{V/cm}$, points | `material.py` (`Material.draw_velocity`), electric-field step and number of points plotted ($0$ to $10^6\ \text{V/cm}$) |
| `ELEMENTARY_CHARGE_C`, `BOLTZMANN_J_PER_K`, `BOLTZMANN_EV_PER_K`, `PLANCK_J_S`, `LIGHT_SPEED_M_S`, `ELECTRON_MASS_KG`, `VACUUM_PERMITTIVITY_F_PER_M`, `VACUUM_PERMITTIVITY_F_PER_CM` | — | — | — | `1.602176634e-19`, `1.380649e-23`, `8.617333262e-5`, `6.62607015e-34`, `2.99792458e8`, `9.1093837015e-31`, `8.8541878128e-12`, `8.8541878128e-14` | $\text{C}$, $\text{J/K}$, $\text{eV/K}$, $\text{J}\cdot\text{s}$, $\text{m/s}$, $\text{kg}$, $\text{F/m}$, $\text{F/cm}$ | `constants.py`, CODATA 2018 basic physical constants shared by the package ($h$, $c$, $e$ and $k$ are exact in the 2019 SI); imported by `create_parameter.py`, `physics_irradiation.py`, `physics_drift_diffusion.py`, `simple.py`, `conductive.py`, `circuit_parameters.py`, `implanted_aluminium.py` and `hemt_solver_2d_transport_v1.py` of [field.md](field.md), `draw.py`, `drift.py` and `diffusion.py` of [current.md](current.md), `collection.py` of [analysis.md](analysis.md), `build_device.py` of [device.md](device.md), `laser.py` of [deposit.md](deposit.md), and by `band_structure.py`, `impact_ionization.py` and `hemt_material_params.py` |
| `BOLTZMANN_EV_PER_K` | — | — | — | `8.617333262e-5` | $\text{eV/K}$ | `constants.py`, imported and re-exported by `impact_ionization.py` (also imported by `incomplete_ionization.py`), CODATA 2018 Boltzmann constant |
| `_VAN_OVERSTRAETEN` thresholds and constants | $E_{\text{th}} = 10^3$, $E_0 = 4.0\times 10^5$, $\hbar\omega = 0.063$, $T_0 = 293.0$ | — | — | — | $\text{V/cm}$, $\text{V/cm}$, $\text{eV}$, $\text{K}$ | `impact_ionization.py`, van Overstraeten–de Man numerical floor, low/high-field boundary, optical phonon energy, and reference temperature |
| `OKUTO` thresholds and constants | $E_{\text{th}} = 1.0\times 10^4$, $T_0 = 300.0$, `gamma = 1.0`, `delta = 2.0` | — | — | — | $\text{V/cm}$, $\text{K}$, dimensionless, dimensionless | `impact_ionization.py`, Okuto–Crowell ionization threshold, reference temperature, and exponents |
| `_HATAKEYAMA` thresholds and constants | — | $E_{\text{th}} = 10^4$, `OFF_AXIS_DEG = 4.0`, $\hbar\omega = 0.19$, $T_0 = 300.0$ | — | — | $\text{V/cm}$, deg, $\text{eV}$, $\text{K}$ | `impact_ionization.py`, Hatakeyama ionization threshold, off-axis angle, optical phonon energy, and reference temperature |
| `THORNBER_PARAMETERS["Konstantinov"]` constants | — | $E_R = 0.36$, $\epsilon_{in} = 10$, $\epsilon_{ip} = 7$, $\lambda_n = 2.99\times 10^{-7}$, $\lambda_p = 3.25\times 10^{-7}$ | — | — | $\text{eV}$, $\text{eV}$, $\text{eV}$, $\text{cm}$, $\text{cm}$ | `impact_ionization.py`, 4H-SiC Thornber impact ionization parameters; source [23] p. 91–92, hole $E_R$ see item 4 |
| `_K_J_PER_K` | — | — | — | `1.380649e-23` | $\text{J/K}$ | defined in `constants.py` (`BOLTZMANN_J_PER_K`) and referenced as `_K_J_PER_K` in `band_structure.py`; CODATA 2018 Boltzmann constant for $n_i(T)$. The eV→J conversion of $E_g$ uses `ELEMENTARY_CHARGE_C` from the table above directly |
| `SRH_LIFETIME` (`tau_n`, `tau_p`) | `1e-3`, `1e-3` | `2.5e-6`, `5e-7` | `5.6e-7`, `2.4e-7` | — | $\text{s}$ | `recombination.py`, electron and hole lifetimes (4H-SiC entries are the zero-doping limits at 300 K) |

### Dual-Target Formula Compilation and Evaluation (`formula.py`)

So that carrier drift (Python numerical evaluation) and the DEVSIM field solver (symbolic expressions and automatic differentiation `diff`) share the same physical definitions, `Formula(text, variables, **parameters)` writes each formula once in a subset of DEVSIM expressions (`abs`, `exp`, `log`, `pow`, `tanh`, `ifelse(condition, a, b)`, and power operator `^`), and initializes and evaluates as follows:

1. **Lexical parameter substitution (`_substitute` and `Formula.__init__`)**: converts `variables` to a tuple `self.variables = tuple(variables)` and keeps the set of its names `self._names = frozenset(self.variables)`. Iterates through `(name, value)` in the order passed in `**parameters`, matching standalone identifiers with the regex `(?<![\w.@])<name>(?![\w@])` (excluding partial words adjacent to decimal points or DEVSIM node suffixes `@n0`/`@n1`), and replaces them with parenthesized `f"({value})"` into `self.text`. Because substitution runs sequentially, earlier string parameters may reference independent variables as well as parameters listed after them (for example, `n_i` in `BAND_STRUCTURE` expands first into sub-expressions for `N_c`, `N_v`, `E_g` in terms of `T`, and `_VAN_OVERSTRAETEN` expands the `gamma` expression before substituting numeric values for `hbarOmega`, `k`, and `T0`).
2. **Recursive `ifelse` rewriting and Python bytecode compilation (`_closing` and `_python`)**: searches `self.text` for `ifelse(` using regex `(?<!\w)ifelse\(`:
   - If not found, replaces `^` with Python's power operator `**` and returns;
   - If found, records the left-parenthesis index `opening = match.end() - 1` and calls `_closing(text, opening)` to scan character by character tracking parenthesis depth `depth` (`+1` on `(`, `-1` on `)`, recording top-level comma positions at `depth == 1`, and returning the right-parenthesis index `closing` and comma list `commas` when `depth == 0`). If the string ends before `depth` returns to zero, raises `ValueError: unbalanced parentheses in <text>`; if `len(commas) != 2`, raises `ValueError: ifelse takes three arguments in <text>`. Recursively calls `_python` on `condition`, `if_true`, `if_false`, and the substrings before and after the call, assembling the Python ternary expression `(({if_true}) if ({condition}) else ({if_false}))`.
   - Calls `compile(_python(self.text), "<formula>", "eval")` to produce the bytecode object `self._code`.
3. **Python numerical evaluation (`Formula.value(**variables)`)**: verifies `variables.keys() == self._names`; if not, raises `ValueError: the formula takes <self.variables>, not <tuple(variables)>`. Evaluates `eval(self._code, ..., variables)` in a restricted globals dict built once at module level, `_GLOBALS = {"__builtins__": {}, **_FUNCTIONS}` (exposing only `abs`, `math.exp`, `math.log`, `math.pow`, and `math.tanh` in `_FUNCTIONS`). Because `ifelse` is translated into a Python ternary expression, evaluation short-circuits and executes only the taken branch (for example, returning `0` directly when $E = 0$ without triggering division by zero in `b / E` of the other branch).
4. **DEVSIM symbolic expression generation (`Formula.devsim(in_conditions=None, **variables)`)**: first verifies `variables.keys() == self._names`, raising `ValueError: the formula takes <self.variables>, not <tuple(variables)>` on mismatch.
   - If an `in_conditions` dict is provided, first calls `_substitute_in_conditions(self.text, in_conditions)`: recursively locates every `ifelse(condition, if_true, if_false)` (likewise raising `ValueError` on unbalanced parentheses or non-3 argument count) and runs `_substitute` **only within the first argument `condition`** using the expressions in `in_conditions`;
   - Next runs `_substitute(..., variables)` on the entire expression to replace remaining independent variable names with solver variable names or expressions.
   - This step supports zero-field protection in DEVSIM edge models (`physics_avalanche.py` in [field.md](field.md) passes `in_conditions={"E": "abs(ElectricField)"}` and `E="abs(ElectricField)+1"`): DEVSIM evaluates both branches of `ifelse`, so `b / E` inside the branches uses `abs(ElectricField)+1` to avoid division by zero while threshold comparisons in the condition retain exact `abs(ElectricField) > 1e3` (`"vanOverstraeten"`) or `abs(ElectricField) > 1e4` (`"Hatakeyama"`).

### Material Initialization, Mobility, and Impact Ionization Calculation (`material.py`, `impact_ionization.py`)

1. **Constructing a `Material` instance (`Material.__init__` and `mat_database`)**: stores `self.mat_name = mat_name` and calls `self.mat_database()` to populate `permittivity`, default `avalanche_model`, and default `mobility_model` across three `if` branches for `"Si"`, `"SiC"`, and `"Diamond"`. If constructor argument `mobility_model != None`, overrides `self.mobility_model`; if `avalanche_model != None`, overrides `self.avalanche_model`. It then looks up the key `(mat_name, mobility_model)` in `MOBILITY` and stores it as `self.mobility`, raising `ValueError: Mobility model <self.mobility_model> is not defined for <self.mat_name>` without that key; when `avalanche_model` is not `None` it looks it up in `AVALANCHE_MODELS[mat_name]` and stores it as `self.impact_ionization`, raising `ValueError: Avalanche model <self.avalanche_model> is not defined for <self.mat_name>` when absent; for `None`, `self.impact_ionization` is `None`. `mat_name` takes one of `"Si"`, `"SiC"`, or `"Diamond"`. Other materials raise `ValueError` with the material name.
2. **Computing carrier mobility (`Material.cal_mobility(temperature, input_doping, charge, electric_field)`)**:
   - Takes `self.mobility`, stored at construction. A negative `electric_field` raises `ValueError` (`electric_field must be non-negative, got <electric_field>`); every model takes the field magnitude as non-negative.
   - Takes `"hole"` for `charge > 0` and `"electron"` otherwise, evaluates that carrier's `Formula` with `value(T=temperature, N=input_doping, E=electric_field)`, and returns it. In the formulas $t = T / 300$; `"Selberherr"` and `"Das"` put $|N|$ into Eqs. (3)–(7), `"Pernegger"` has no $N$; `"Reggiani"` takes $N_D = N, N_A = 0$ for $N \ge 0$ and $N_A = -N, N_D = 0$ otherwise, and evaluates Eqs. (8)–(10).
3. **Computing impact ionization coefficients (`Material.cal_coefficient(electric_field, charges, temperature)` and `hatakeyama`)**:
   - Raises `ValueError: Material <self.mat_name> has no avalanche model` when `self.impact_ionization` is `None` (the `"Diamond"` default); a model name of another material (such as `"vanOverstraeten"` for `"SiC"`) has already failed at construction.
   - A negative `electric_field` raises `ValueError` (`electric_field must be non-negative, got <electric_field>`), checked before evaluation.
   - `charges` is `-1` (electron) or `+1` (hole): `.value(E=electric_field, T=temperature)` of `self.impact_ionization["electron"]` or `["hole"]` is returned; for `charges` `0` it returns `0.0`.
   - `"vanOverstraeten"`: Eqs. (11)–(12). `"Okuto"`: Eq. (13), $0$ for $E \le 1.0\times 10^4\ \text{V/cm}$. `"Thornber"`: `THORNBER`, Eq. (17), $0$ at $E = 0$.
   - `"Hatakeyama"`: the `Formula` of `hatakeyama("electron")` and `hatakeyama("hole")`, built once at import of `material.py` with the default `angle_deg = OFF_AXIS_DEG`. `hatakeyama` converts `angle_deg` (default `4.0` degrees) to radians, computes `along_0001 = cos(angle)` and `along_1120 = sin(angle)`, precomputes the constants `B`, `a`, `A` and the sub-expression string `b` via Eqs. (14)–(15); `.value(E=E, T=T)` evaluates Eq. (16).
   - At the default $4^\circ$ off-axis angle, the radicand in Eq. (15) reaches zero at about $1.16\times 10^8\ \text{V/cm}$ (electrons) and $9.44\times 10^7\ \text{V/cm}$ (holes). Drift and field solving use $b=0$ whenever the radicand is zero or negative, so the coefficient continuously reaches $\gamma a$. This numerical treatment applies at and beyond the boundary of the model's real-valued domain.
4. **Plotting drift velocity curves (`Material.draw_velocity(temperature, Neff)`)**:
   - Checks if `plt is None` (`matplotlib` not installed); if so, raises `RuntimeError: matplotlib is required for draw_velocity`.
   - For `i in range(1001)` with step `x_step = 1000` ($x = 1000\,i\ \text{V/cm}$, spanning $0$ to $10^6\ \text{V/cm}$), computes electron drift velocity `y_e = x * self.cal_mobility(temperature, Neff, -1, x)` and hole drift velocity `y_h = x * self.cal_mobility(temperature, Neff, +1, x)` ($\text{cm/s}$).
   - Creates a log-log plot (`plt.xscale("log")`, `plt.yscale("log")`), plots the `"electron"` and `"hole"` velocity curves, obtains the output directory via `output(__file__, "model")`, and saves the figure to `<output_directory>/<mat_name>Mobility<mobility_model>.png`.

### Incomplete Ionization and Free Hole Concentration Solving (`incomplete_ionization.py`)

1. **Concentration-adjusted levels (`_levels(dopant, concentration_cm3)`)**: computes the Pearson–Bardeen ionization-energy reduction $\Delta E_{\text{fall}} = \text{dopant.fall\_ev\_cm} \cdot N^{1/3}$ ($\text{eV}$) and transforms each level $(\Delta E_{0,i}, f_i)$ in `dopant.levels` into $(\Delta E_{0,i} - \Delta E_{\text{fall}}, f_i)$.
2. **Free hole concentration in a compensated acceptor layer (`free_holes(material, element, acceptors_cm3, donors_cm3, temperature_k)`)**:
   - Looks up `dopant = DOPANTS[material][element]` (raising `KeyError` for unknown material or element).
   - Checks `dopant.kind != "acceptor" or len(dopant.levels) != 1`; if the dopant is not a single-level acceptor (e.g. donors `"N"`, `"P"`), raises `ValueError: <element> in <material> is not an acceptor of one level`.
   - Raises `ValueError` naming both concentrations if `acceptors_cm3 < donors_cm3`.
   - Calls `_levels(dopant, acceptors_cm3)` to obtain the sole ionization energy `level_ev` ($\text{eV}$), and calls `BAND_STRUCTURE[material]["N_v"].value(T=temperature_k)` to compute the valence-band effective density of states $N_v(T)$ ($\text{cm}^{-3}$).
   - Evaluates `scale_cm3` and `taken` by Eq. (23); returns $0$ if `scale_cm3` is $0$, otherwise the free hole concentration of Eq. (24) ($\text{cm}^{-3}$). Approximation: valid above donor freeze-out where compensating donors $N_D$ are fully ionized, with free electrons and intrinsic carrier concentration $n_i$ neglected, for p-type regions with $N_A \ge N_D$.

## Software Implementation

### Module and Function Responsibilities

- `formula.py`: provides the `Formula` class compiling DEVSIM expression text into both a Python evaluator and DEVSIM symbolic expression strings, along with lexical substitution `_substitute`, parenthesis-matching scanner `_closing`, Python ternary converter `_python`, and conditional-branch substitution `_substitute_in_conditions`.
- `material.py`: defines the static relative permittivity dictionary `RELATIVE_PERMITTIVITY`, the impact ionization model registry `AVALANCHE_MODELS`, the `Material` class (`mat_database`, `cal_mobility`, `cal_coefficient`, `draw_velocity`), and the script entry `main` that plots drift velocity curves for `"Si"` ($300\ \text{K}, 5\times 10^{12}\ \text{cm}^{-3}$) and `"SiC"` ($300\ \text{K}, 5\times 10^{13}\ \text{cm}^{-3}$).
- `constants.py`: defines the CODATA 2018 basic physical constants shared by the package, `ELEMENTARY_CHARGE_C`, `BOLTZMANN_J_PER_K`, `BOLTZMANN_EV_PER_K`, `PLANCK_J_S`, `LIGHT_SPEED_M_S`, `ELECTRON_MASS_KG`, `VACUUM_PERMITTIVITY_F_PER_M`, and `VACUUM_PERMITTIVITY_F_PER_CM`.
- `draw.py`: pure drawing and input-projection helpers for `raser model --draw` (CLI registration and 1:1 node publishing live in `stages/model.py` via `lifecycle/nodes.py`); `drift_velocity` gives the drift velocities, `ionization_coefficients` the impact ionization coefficients of every model of the material in `AVALANCHE_MODELS`, `draw_inputs` builds the canonical node inputs, and `draw` renders into a target folder.
- `mobility.py`: defines the mobility formula dictionary `MOBILITY`, keyed by `(material, model name)`, whose values hold one `Formula` in the variables `["T", "N", "E"]` for electrons and one for holes.
- `impact_ionization.py`: imports the Boltzmann constant `BOLTZMANN_EV_PER_K` from `constants.py`, and defines the default 4H-SiC off-axis angle `OFF_AXIS_DEG`, the silicon van Overstraeten–de Man and Okuto–Crowell formula dictionaries `VAN_OVERSTRAETEN` and `OKUTO`, the 4H-SiC Thornber parameter-set registry `THORNBER_PARAMETERS` with its factory `thornber` (`THORNBER = thornber("Konstantinov")`), and the cached 4H-SiC Hatakeyama formula generator `hatakeyama`.
- `band_structure.py`: constructs `BAND_STRUCTURE` (with Green 1990 effective densities of states and Varshni/Thurmond band gap for silicon, plus 4H-SiC and diamond), the bandgap-narrowing registry `BANDGAP_NARROWING` (`("Si", "Slotboom")` from Slotboom 1976/1977), `SLOTBOOM_MIN_TEMPERATURE_K`, `slotboom_reference_shift_j`, and `silicon_thermal_velocities`.
- `dopants.py`: defines the dopant dataclass `Dopant`, helper constructors `_donor` and `_acceptor`, and the dopant-level registry `DOPANTS` for the three materials.
- `incomplete_ionization.py`: provides the concentration-adjusted level helper `_levels` and compensated p-type free-hole solver `free_holes`.
- `hemt_material_params.py`: see [`apps/hemt`](../apps/hemt.md#material-formulas).
- `recombination.py` defines the recombination rate `SRH`, lifetime parameters `SRH_LIFETIME`, and the 4H-SiC lifetime expression `SIC_SRH_LIFETIME`.

### Core Data Structures

- `Formula` (`formula.py`): cross-solver physical formula object containing the tuple of independent variable names `variables` (`tuple[str, ...]`, with units determined by the physical quantity: `E` in $\text{V/cm}$, `T` in $\text{K}$, `N`, `n`, `p`, `n_i`, `n1`, and `p1` in $\text{cm}^{-3}$, `tau_n` and `tau_p` in $\text{s}$), the parameter-expanded DEVSIM expression string `text` (`str`), and the precompiled Python bytecode `_code` (`code` object).
- `Material` (`material.py`): material property and transport evaluator instance containing material name `mat_name` (`str`), relative permittivity `permittivity` (`float`, dimensionless), mobility model name `mobility_model` (`str`), impact ionization model name `avalanche_model` (`str | None`), the electron and hole mobility `mobility` (`dict[str, Formula]`, keys `"electron"`, `"hole"`) of `mobility_model`, and the electron and hole impact ionization `impact_ionization` (`dict[str, Formula] | None`, `None` without an avalanche model) of `avalanche_model`; the field solver and the drift both take these.
- `Dopant` (`dopants.py`): frozen dataclass (`@dataclass(frozen=True)`) containing dopant type `kind` (`str`, `"donor"` or `"acceptor"`), tuple of levels and site fractions `levels` (`tuple[tuple[float, float], ...]`, each entry `(zero-doping ionization energy [eV], site fraction [dimensionless])`), degeneracy factor `degeneracy` (`float`, dimensionless), and ionization-energy reduction coefficient `fall_ev_cm` (`float`, default `0.0`, in $\text{eV}\cdot\text{cm}$).

## Interface

Users can configure in the device file only the keys listed below that relate to this package's models; all other model parameters (relative permittivity, default mobility models for each material and their coefficients, impact ionization parameters and the $4.0^\circ$ off-axis angle, band parameters, dopant levels and degeneracies, and default SRH lifetimes) are hardcoded, though the copies written as DEVSIM region parameters can be overridden during field solving via `parameter` (one per device file, see Built-in Constants above). On the command line, use `raser model --draw <material>` to plot model curves (see [Command-Line Interface](../cli.md)); command-line usage for field solving and carrier transport is documented in [../stages/field.md](../stages/field.md) and [../stages/current.md](../stages/current.md).

### Keys Read from the Device File

The following keys in the device JSON are read by [device.md](device.md), [field.md](field.md), and [current.md](current.md) and passed to this package's interfaces:

| Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `material` | None (required) | None | Semiconductor material identifier: `"Si"`, `"SiC"`, or `"Diamond"`; `"Silicon"` and `"SiliconCarbide"` inside mesh regions are DEVSIM region material names, separate from this key. For other values `Material` raises `ValueError` when it is constructed. Determines the material branch of `Material`, `RELATIVE_PERMITTIVITY`, `BAND_STRUCTURE`, `DOPANTS`, `SRH_LIFETIME`, and the default `mobility_model` |
| `temperature` | None (required) | $\text{K}$ | Device temperature $T$, passed to `Material.cal_mobility`, `Material.cal_coefficient`, `BAND_STRUCTURE`, `free_holes`, and the DEVSIM region parameter `"T"` |
| `mobility_model` | material's default model | None | Mobility model name (`"Si"`: `"Selberherr"`, `"Reggiani"`; `"SiC"`: `"Das"`; `"Diamond"`: `"Pernegger"`), defaulting to the material's default when absent; the same model enters the DEVSIM field solve (`CreateMobility` of [field.md](field.md)) and drift/diffusion of [current.md](current.md), raising `ValueError` for an unknown name |
| `avalanche_model`, `enable_gain` | material's default model, `False` | None | Enables multiplication when `has_avalanche` is true. The model is the device `Material`'s `impact_ionization` (`"Si"`: `"vanOverstraeten"`, `"Okuto"`; `"SiC"`: `"Hatakeyama"`, `"Thornber"`; `"Diamond"`: none, `ValueError` with gain enabled); the same model enters the DEVSIM field solve (`CreateImpactGeneration` in `physics_avalanche.py` of [field.md](field.md)), `_integrate_planar_gain` of [field.md](field.md) and `_build_local_gain_carriers` of [current.md](current.md) |
| `bandgap_narrowing` | `null` (`"Slotboom"` automatically when `"Schwandt"` is selected and the key is omitted) | None | Silicon bandgap-narrowing model name: `null` or `"Slotboom"` (supported only for `"Si"` with $T \ge 250\ \text{K}$); validated in order: (1) value must be `null` or `"Slotboom"`, (2) explicitly writing any value other than `"Slotboom"` (including explicit `null`) alongside `"Schwandt"` raises `ValueError`, (3) `"Slotboom"` on non-`"Si"` raises `ValueError`, (4) effective `"Slotboom"` with $T < 250\ \text{K}$ raises `ValueError` |
| `doping.Donors`, `doping.Acceptors` | None (required for field solving and diffusion-only collection) | $\text{cm}^{-3}$ | Donor and acceptor concentration expressions; [field.md](field.md) computes mesh net doping `NetDoping`, which [current.md](current.md) passes to `Material.cal_mobility`, while diffusion-only collection `collect_by_diffusion` passes their numeric difference directly to `Material.cal_mobility` |
| `srh_lifetime` | `0.001` each | s | Silicon electron `tau_n` and hole `tau_p` lifetimes accept finite positive values independently. Entries omitted from a scan retain the device settings. Material defaults apply only to carriers the device leaves unspecified. Decay during drift is independent. |
| `parameter` | None (optional) | parameter-dependent | `{"name": <str>, "value": <float>}`, written to the DEVSIM region parameters by `create_parameter` in [field.md](field.md). Use an existing region parameter or, for 4H-SiC, `taun` or `taup` to replace the corresponding local lifetime with a constant in seconds. Other names raise `ValueError: the device file sets parameter <name>, which region <region> does not have`; for `F_sat` the error says it was removed with the trap-assisted tunneling term |
| `resistive_layer.implanted`, `resistive_layer.thickness`, `resistive_layer.anneal` | None (required when `sheet_resistance` is omitted for a resistive layer) | $\text{cm}^{-2}$, $\mu\text{m}$, $^\circ\text{C}$ | Implanted dose, thickness, and annealing temperature of an Al-implanted 4H-SiC resistive layer, converted by `implanted_aluminium.sheet_resistance` in [field.md](field.md) into activated acceptor and compensating donor concentrations and passed to `free_holes("SiC", "Al", ...)` and `Material("SiC").cal_mobility` |

### Input and Output Files

`core/model` is an in-memory physical model library; its numerical values and symbolic expressions are passed directly in memory to [device.md](device.md), [field.md](field.md) (which writes `.pkl` and `.json` files into the `<project>/field/nodes/<node_id>/` field node), and [current.md](current.md) (which writes `current.h5`).

### Plot Outputs

On the command line, `raser model --draw <material>` (`Si`, `SiC`, or `Diamond`) hashes the material, compiled mobility/avalanche formula texts, and sampling temperatures/doping into fingerprint `M` in `stages/model.py` via `lifecycle/nodes.py` (locking, `.part` atomic publishing, `node.json`, and reuse without overwriting diverging inputs) and draws two figures under `./model/<material>/plots/` (a symlink to the current node's `plots/`, see [Command-Line Interface](../cli.md)): `drift_velocity.png`, the electron and hole drift velocity $E\,\mu(E)$ of the material's default mobility model versus electric field ($10^2$ to $10^6\ \text{V/cm}$, log-log) at $250$, $300$, and $350\ \text{K}$, with effective doping Si $10^{12}$, SiC $10^{14}$, Diamond $10^{12}\ \text{cm}^{-3}$; and `ionization_coefficient.png`, the electron and hole impact ionization coefficients at $300\ \text{K}$ of each impact ionization model of the material (`AVALANCHE_MODELS`) versus electric field ($10^5$ to $10^{6.5}\ \text{V/cm}$), not drawn for a material without one (Diamond). A separate path, for Python only, has its own file name, place and field range: call `Material(<material>).draw_velocity(temperature, Neff)` in Python (for example `Material("SiC").draw_velocity(300, 1e14)`) to generate a drift-velocity plot under `<project_root>/model/model/` via `output(__file__, "model")` in [../supports/README.md](../supports/README.md); `<project_root>` comes from the environment variable `RASER_PROJECT_PATH`, defaulting to the current working directory:

| Filename | Content | Unit |
| --- | --- | --- |
| `<mat_name>Mobility<mobility_model>.png` | Log-log drift-velocity curves of electrons (`"electron"`) and holes (`"hole"`) from $0$ to $10^6\ \text{V/cm}$ (step $1000\ \text{V/cm}$, $1001$ points total) at temperature `temperature` ($\text{K}$) and effective doping `Neff` ($\text{cm}^{-3}$), with figure title `"Mobility Model"` | horizontal axis `ElectricField  [V/cm]`, vertical axis `Velocity [cm/s]` |

## References

- [1] S. M. Sze, K. K. Ng, *Physics of Semiconductor Devices*, 3rd ed., Wiley-Interscience (2007), doi:10.1002/0470068329
- [2] S. Selberherr, W. Hänsch, M. Seavey, J. Slotboom, “The Evolution of the MINIMOS Mobility Model”, Solid-State Electronics 33 (1990) 1425, doi:10.1016/0038-1101(90)90117-W
- [3] S. Reggiani, M. Valdinoci, L. Colalongo, M. Rudan, G. Baccarani, “An Analytical, Temperature-Dependent Model for Majority- and Minority-Carrier Mobility in Silicon Devices”, VLSI Design 10 (2000) 467, doi:10.1155/2000/52147
- [4] R. van Overstraeten, H. de Man, “Measurement of the ionization rates in diffused silicon p-n junctions”, Solid-State Electronics 13 (1970) 583, doi:10.1016/0038-1101(70)90139-5
- [5] Y. Okuto, C. R. Crowell, “Threshold energy effect on avalanche breakdown voltage in semiconductor junctions”, Solid-State Electronics 18 (1975) 161, doi:10.1016/0038-1101(75)90099-4
- [6] T. Hatakeyama, T. Watanabe, T. Shinohe, K. Kojima, K. Arai, N. Sano, “Impact ionization coefficients of 4H silicon carbide”, Appl. Phys. Lett. 85 (2004) 1380, doi:10.1063/1.1784520
- [7] T. Hatakeyama, J. Nishio, C. Ota, T. Shinohe, “Physical modeling and scaling properties of 4H-SiC power devices”, Proc. Int. Conf. Simulation of Semiconductor Processes and Devices (SISPAD) (2005) 171, doi:10.1109/SISPAD.2005.201500
- [8] J. Burin, P. Gaggl, S. Waid, A. Gsponer, T. Bergauer, “TCAD Parameters for 4H-SiC: A Review”, arXiv:2410.06798 (2024), doi:10.48550/arXiv.2410.06798
- [9] G. L. Pearson, J. Bardeen, “Electrical Properties of Pure Silicon and Silicon Alloys Containing Boron and Phosphorus”, Phys. Rev. 75 (1949) 865, doi:10.1103/PhysRev.75.865
- [10] M. Spera, D. Corso, S. Di Franco, G. Greco, A. Severino, P. Fiorenza, F. Giannazzo, F. Roccaforte, “Effect of high temperature annealing ($T > 1650\ ^\circ\text{C}$) on the morphological and electrical properties of p-type implanted 4H-SiC layers”, Mater. Sci. Semicond. Process. 93 (2019) 274, doi:10.1016/j.mssp.2019.01.019
- [11] A. T. Collins, A. W. S. Williams, “The nature of the acceptor centre in semiconducting diamond”, J. Phys. C: Solid State Phys. 4 (1971) 1789, doi:10.1088/0022-3719/4/13/030
- [12] R. G. Farrer, “On the substitutional nitrogen donor in diamond”, Solid State Commun. 7 (1969) 685, doi:10.1016/0038-1098(69)90593-6
- [13] E. Gheeraert, S. Koizumi, T. Teraji, H. Kanda, “Electronic transitions of electrons bound to phosphorus donors in diamond”, Solid State Commun. 113 (2000) 577, doi:10.1016/S0038-1098(99)00546-3
- [14] W. Shockley, W. T. Read, Jr., “Statistics of the Recombinations of Holes and Electrons”, Phys. Rev. 87 (1952) 835, doi:10.1103/PhysRev.87.835
- [15] C. R. Crowell, S. M. Sze, “Temperature dependence of avalanche multiplication in semiconductors”, Appl. Phys. Lett. 9 (1966) 242, doi:10.1063/1.1754731
- [16] M. A. Green, “Intrinsic concentration, effective densities of states, and effective mass in silicon”, J. Appl. Phys. 67 (1990) 2944, doi:10.1063/1.345414
- [17] T. Hatakeyama, “Measurements of impact ionization coefficients of silicon carbide for high voltage power devices”, Phys. Status Solidi A 206 (2009) 2284, doi:10.1002/pssa.200925213
- [18] A. Das, S. P. Duttagupta, “TCAD simulation for alpha-particle spectroscopy using SiC Schottky diode”, Radiat. Prot. Dosim. 167 (2015) 443, doi:10.1093/rpd/ncu369
- [19] W. J. Schaffer, G. H. Negley, K. G. Irvine, J. W. Palmour, “Conductivity anisotropy in epitaxial 6H and 4H SiC”, MRS Proc. 339 (1994) 595, doi:10.1557/PROC-339-595
- [20] Z. Li et al., “Mechanisms of proton irradiation-induced defects on the electrical performance of 4H-SiC PIN detectors”, JINST 21 (2026) P03010, doi:10.1088/1748-0221/21/03/P03010, arXiv:2503.09016
- [21] H. Pernegger et al., “Charge-carrier properties in synthetic single-crystal diamond measured with the transient-current technique”, J. Appl. Phys. 97 (2005) 073704, doi:10.1063/1.1863417
- [22] K. K. Thornber, “Applications of scaling to problems in high-field electronic transport”, J. Appl. Phys. 52 (1981) 279, doi:10.1063/1.328490
- [23] A. O. Konstantinov, Q. Wahab, N. Nordell, U. Lindefelt, “Ionization rates and critical fields in 4H silicon carbide”, Appl. Phys. Lett. 71 (1997) 90, doi:10.1063/1.119478
- [24] Y. P. Varshni, “Temperature dependence of the energy gap in semiconductors”, Physica 34 (1967) 149, doi:10.1016/0031-8914(67)90062-6
- [25] C. D. Thurmond, “The Standard Thermodynamic Functions for the Formation of Electrons and Holes in Ge, Si, GaAs, and GaP”, J. Electrochem. Soc. 122 (1975) 1133, doi:10.1149/1.2134410
- [26] J. W. Slotboom, H. C. de Graaff, “Measurements of Bandgap Narrowing in Si Bipolar Transistors”, Solid-State Electronics 19 (1976) 857, doi:10.1016/0038-1101(76)90043-5
- [27] J. W. Slotboom, “The $pn$-product in silicon”, Solid-State Electronics 20 (1977) 279, doi:10.1016/0038-1101(77)90108-3
- [28] J. H. Zhao, X. Li, K. Tone, P. Alexandrov, M. Pan, M. Weiner, “Design of a novel planar normally-off power VJFET in 4H-SiC”, Solid-State Electronics 47 (2003) 377, doi:10.1016/S0038-1101(02)00223-X
- [29] J. Zhang, D. Tartarotti Maimone, D. Pennicard, M. Sarajlic, H. Graafsma, “Optimization of radiation hardness and charge collection of edgeless silicon pixel sensors for photon science”, arXiv:1410.0799 (2014)
- [30] G.-F. Dalla Betta, M. Boscardin, R. Mendicino, S. Ronchin, D. M. S. Sultan, N. Zorzi, “Development of New 3D Pixel Sensors for Phase 2 Upgrades at LHC”, arXiv:1612.00608 (2016)
