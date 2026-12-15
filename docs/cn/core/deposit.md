# 能量沉积与电离（`core/deposit`）

`src/raser/core/deposit/` 从 [器件模型](device.md) 取器件的尺寸与材料，从 [能量沉积组件](../components/deposit.md) 取装置脚本、放射源或束流、激光的定义。它用 Geant4 或直线 toy MIP 模型算出粒子在器件里的沉积步（装置通过 `along_beam` 给出多个槽位时，一次算出多块器件各自的沉积步），把每步沉积能量换成电子-空穴对，写成 `deposit.h5`；激光则按吸收系数直接给出载流子群，同样写成 `deposit.h5`。沉积文件交给 [载流子漂移与感应电流](current.md) 做漂移，事例最早沉积时刻交给 [统计分析](analysis.md) 作 `truth`，[望远镜](../bench/telescope.md) 也读这个文件。命令与 `deposit` 段的设置见 [能量沉积环节](../stages/deposit.md)。

## 物理

### 电离能与电子-空穴对数

带电粒子在半导体里损失的能量，平均每 $\varepsilon$ 产生一对电子-空穴。对数的涨落小于泊松涨落，方差是均值的 $F$ 倍（Fano 因子）。每个沉积步的平均对数与抽样对数为：

$$\bar{N} = \frac{E}{\varepsilon \times 10^{-6}} \tag{1}$$

$$N = \max\bigl(0,\ X\bigr), \qquad X \sim \mathcal{N}\bigl(\bar{N},\ F\bar{N}\bigr) \tag{2}$$

其中：

- $E$：该步沉积能量，$\text{MeV}$；
- $\varepsilon$：材料的平均电离能，$\text{eV}$（`PAIR_ENERGY_EV`，$10^{-6}$ 把它换成 $\text{MeV}$）；
- $\bar{N}$：平均电子-空穴对数，对；
- $F$：Fano 因子，无量纲（`FANO_FACTOR`）；
- $\mathcal{N}(\mu, \sigma^2)$：均值 $\mu$、方差 $\sigma^2$ 的高斯分布；
- $N$：写入文件的对数，对。

两式由 `ionized_pairs(event, material, fano)` 实现。`fano=True` 时按式 (2) 抽样，否则取 $N = \bar{N}$，此时材料不需要 Fano 因子。各材料的取值：

| 材料 | `PAIR_ENERGY_EV`（$\text{eV}$） | `FANO_FACTOR` | 出处 |
| --- | --- | --- | --- |
| `"Si"` | `3.6` | `0.115` | 电离能是 PDG 第 35.8 节表 35.10 所给 $3.65\ \text{eV}$ 的近似 [8]；Fano 因子取渐近值 $0.115$ [9]，实测 $0.1161$ [10] |
| `"SiC"` | `7.83` | `0.128` | 4H-SiC 的电子-空穴对产生能 $(7.83 \pm 0.02)\ \text{eV}$ [11]；Fano 因子 $0.128$ [12] |
| `"Diamond"` | `13.1` | `0.382` | CVD 金刚石对 Am-241 的 $5.486\ \text{MeV}$ α 粒子的测量值，Fano 因子为 $0.382 \pm 0.007$ [2] |

直接沉积器件用沉积能量（MeV）作为测量量，式 (1) 和式 (2) 适用于按材料换算对数的槽位。Fano 涨落见文献 [1]。

### Geant4 的能损

`beam` 与 `decay_source` 两类源由 Geant4 [3, 4] 输运。物理表是 `FTFP_BERT` 加 `G4StepLimiterPhysics`；源含 `nuclides` 时再加 `G4RadioactiveDecayPhysics` [5]，并把放射性衰变的时间阈值设为 $10^{60}$ 年，使任何寿命的核素都衰变。产生阈沿用物理表的缺省值。每块器件的逻辑体（单器件为 `"Device"`，多器件为槽位名）带 `G4UserLimits`，步长上限是装置的 `maxstep`。Geant4 在体积边界和物理过程处也会截断步。每个前点在器件逻辑体内的步记为该器件的一个沉积步：

$$E_k = \texttt{GetTotalEnergyDeposit}, \qquad \mathbf{r}_k = \tfrac{1}{2}\bigl(\mathbf{r}_k^{\text{pre}} + \mathbf{r}_k^{\text{post}}\bigr), \qquad \ell_k \le s_{\max} \tag{3}$$

其中：

- $E_k$：第 $k$ 步在器件内的总沉积能量，$\text{MeV}$；
- $\mathbf{r}_k^{\text{pre}}, \mathbf{r}_k^{\text{post}}$：该步前点与后点，$\mu\text{m}$；
- $\mathbf{r}_k$：沉积步位置，取步中点，$\mu\text{m}$（代码注释说明：步的两端在器件表面上，舍入误差可能把端点落到器件外）；
- $\ell_k$：步长，$\mu\text{m}$；$s_{\max}$：装置的 `maxstep`，$\mu\text{m}$。

器件材料在 Geant4 里按 `material` 建：`"Si"` 用 NIST 的 `G4_Si`；`"Diamond"` 用密度改为 $3.52\ \text{g/cm}^3$ 的 `G4_C`（代码注释：NIST 的 `G4_C` 是 $2.0\ \text{g/cm}^3$ 的石墨）；`"SiC"` 是 Si、C 原子数各占一半、密度 $3.211\ \text{g/cm}^3$ 的化合物。金刚石密度取自 PDG 的原子与核性质表 [8]，4H-SiC 密度取自文献 [13]。器件的 `material` 只取 `"Si"`、`"SiC"`、`"Diamond"`（有电离能和 Fano 因子的三种）；`G4SETUP["materials"]` 里定义的名字和以 `"G4_"` 开头的 Geant4 NIST 材料名只用于 `objects` 的 `material`。按原子数份额给出的材料（`"SiC"` 和 `materials` 里的自定义材料）都由 `geant4/detector_construction.py` 的 `material_of` 按式 (25) 换成质量份额建出，应用（如 [cflm](../apps/cflm.md) 的焊盘）也调用它；建出的材料归 Geant4 的材料表所有，不由 Python 持有：由 Python 持有时，引用一丢，表里就留下失效的一项。

### toy MIP 径迹

toy MIP 是一条穿过器件的直线径迹，单位长度的能损固定，分段后每段可以按 Landau 分布涨落 [6]。单位长度平均能损与每段能量为：

$$\frac{dE}{dx} = n_{\text{MIP}}\,\varepsilon \times 10^{-6} \tag{4}$$

$$E_k = \begin{cases} \max\bigl(0,\ Y\bigr),\quad Y \sim \text{Landau}\Bigl(\dfrac{dE}{dx}\,\Delta l,\ w\,\Delta l\Bigr), & \texttt{landau\_sampling} = \texttt{true} \\[2ex] \dfrac{dE}{dx}\,\Delta l, & \texttt{landau\_sampling} = \texttt{false} \end{cases} \tag{5}$$

$$p(Y) = \frac{1}{\pi \sigma}\int_0^\infty e^{-t \ln t - \lambda t}\sin(\pi t)\,dt, \qquad \lambda = \frac{Y - \mu}{\sigma} \tag{6}$$

其中：

- $n_{\text{MIP}}$：每 $\mu\text{m}$ 径迹的平均对数，$\mu\text{m}^{-1}$（`PAIRS_PER_UM`）；
- $\varepsilon$：式 (1) 的平均电离能，$\text{eV}$；
- $dE/dx$：单位长度平均能损，$\text{MeV}/\mu\text{m}$；
- $\Delta l = L / n$：每段长度，$\mu\text{m}$，$L$ 为径迹长度，$n$ 为段数；
- $w$：Landau 宽度，$\text{MeV}/\mu\text{m}$（`LANDAU_WIDTH_MEV_PER_UM`）；
- $\mu = (dE/dx)\,\Delta l$、$\sigma = w\,\Delta l$：Landau 分布的位置参数与尺度参数（与 ROOT `TRandom::Landau` 的两个参数同义），$\text{MeV}$；由 `SeededGenerator.Landau` 抽样：$Y = \mu + \sigma\,(a X + \ln a)$，$a = \pi/2$，$X$ 为指数 1、偏度 1 的稳定分布（SciPy `levy_stable`，S1 参数化）；
- $E_k$：第 $k$ 段沉积能量，$\text{MeV}$。

由 `mip_deposits` 实现。随后每段的对数仍按式 (1)、(2) 由 `ionized_pairs` 给出，所以 `landau_sampling` 为 `false`、`fano` 为 `false` 时每 $\mu\text{m}$ 恰好 $n_{\text{MIP}}$ 对。只支持两种材料：

| 材料 | `PAIRS_PER_UM`（$\mu\text{m}^{-1}$） | $dE/dx$（$\text{MeV}/\mu\text{m}$） | `LANDAU_WIDTH_MEV_PER_UM`（$\text{MeV}/\mu\text{m}$） |
| --- | --- | --- | --- |
| `"Si"` | `80.0` | `2.88e-4` | `1.78e-5` |
| `"SiC"` | `55.0` | `4.31e-4` | `2.46e-5` |

Si 每 $\mu\text{m}$ 约 $80$ 对：$300\ \mu\text{m}$ 硅的最可几电荷约 $23\,000\ e$，即约 $77\ e/\mu\text{m}$ [8, 14]。SiC 约 $55$ 对$/\mu\text{m}$，按 $7.83\ \text{eV}$ 与 MIP 能损换算。Landau 宽度按 PDG 第 34 章 [8] 的

$$w = \frac{K}{2}\left\langle\frac{Z}{A}\right\rangle\frac{\rho}{\beta^2} \times 10^{-4} \tag{4a}$$

取 $\beta = 1$，其中 $K/2 = 0.1535\ \text{MeV cm}^2/\text{g}$，$\rho$ 为密度（$\text{g/cm}^3$），$10^{-4}$ 把每 $\text{cm}$ 换成每 $\mu\text{m}$：Si（$\langle Z/A\rangle = 0.4985$，$\rho = 2.329$）为 $1.78\times10^{-5}\ \text{MeV}/\mu\text{m}$，4H-SiC（$\langle Z/A\rangle = 0.4988$，$\rho = 3.211$）为 $2.46\times10^{-5}\ \text{MeV}/\mu\text{m}$。

### 激光的单光子与双光子吸收

激光脉冲在器件里按吸收产生载流子。单光子吸收（SPA）每吸收一个光子产生一对，强度沿光路按 Beer–Lambert 定律 $e^{-\alpha s}$ 衰减。双光子吸收（TPA）按 $dI/dz = -\alpha I - \beta_2 I^2$ [15]，产生率正比于光强平方，集中在焦点附近。光束是高斯光束，横向半径随离焦距离展宽。

激光文件未给 `alpha` 时，吸收系数 $\alpha$ 由 `absorption_coefficient` 按器件材料给出。硅查表：

$$\alpha(\lambda) = 100\,\exp\Bigl[\operatorname{interp}\bigl(10^{3}\lambda;\ \lambda_i,\ \ln \alpha_i\bigr)\Bigr] \tag{7}$$

4H-SiC 是间接带隙，带边附近的吸收要声子参与。按声子辅助间接跃迁的半经验模型 [16] 计算，带器件温度 $T$：

$$\alpha(\lambda, T) = 100 \sum_{p=1}^{7} \sum_{\pm} \Bigl(n_p + \tfrac{1}{2} \pm \tfrac{1}{2}\Bigr) \Bigl\{ A_p \bigl[\hbar\omega - (E_{GX} \pm \hbar\Omega_p)\bigr]_+^{1/2} + B A_p \bigl[\hbar\omega - (E_{GX} \pm \hbar\Omega_p + E_{\text{ex}})\bigr]_+^{2} \Bigr\} \tag{7a}$$

$$\hbar\omega = \frac{h c}{e\,\lambda \times 10^{-6}}, \qquad n_p = \frac{1}{\exp(\hbar\Omega_p / k_B T) - 1}, \qquad E_{GX}(T) = E_{GX}(0) - \frac{\varepsilon\,\Theta}{2}\left[\bigl(1 + (2T/\Theta)^{q}\bigr)^{1/q} - 1\right] \tag{7b}$$

光子能量、光子数与高斯光束半径为：

$$h\nu = \frac{h c}{\lambda \times 10^{-6}}, \qquad N_\gamma = \frac{E_p}{h\nu} \tag{8}$$

$$w_0 = \frac{\text{FWHM}_s}{\sqrt{2\ln 2}}, \qquad z_R = \frac{\pi w_0^2 n}{\lambda}, \qquad w^2(s) = w_0^2\left[1 + \left(\frac{s - s_f}{z_R}\right)^2\right] \tag{9}$$

沿光路单位长度的产生对数（已对横截面积分）为：

$$\left.\frac{dN}{ds}\right|_{\text{SPA}} = \alpha\, N_\gamma\, e^{-\alpha s \times 10^{-6}} \tag{10}$$

$$\left.\frac{dN}{ds}\right|_{\text{TPA}} = \frac{\beta_2\, E_p^2\, e^{-2\alpha s \times 10^{-6}}}{2\,h\nu\,\pi\, w^2(s) \times 10^{-12}} \cdot \frac{\sqrt{2\ln 2}}{\sqrt{\pi}\,\tau} \tag{11}$$

横向分布与产生时刻的分布为：

$$\frac{dN}{dA} \propto \exp\!\left(-\frac{k\, r^2}{w^2(s)}\right), \qquad k = \begin{cases} 2, & \text{SPA} \\ 4, & \text{TPA} \end{cases} \tag{12}$$

$$P(t) = \frac{2\sqrt{2\ln 2}}{\sqrt{2\pi}\,\tau}\exp\!\left(-\frac{4\ln 2\; t^2}{\tau^2}\right) \tag{13}$$

其中：

- $\lambda$：波长，$\mu\text{m}$（激光文件的 `wavelength` 以 $\text{nm}$ 给出，乘 $10^{-3}$）；
- $\lambda_i, \alpha_i$：吸收系数表的波长（$\text{nm}$）与吸收系数（$\text{cm}^{-1}$），`interp` 为相邻行间的线性插值，$100$ 把 $\text{cm}^{-1}$ 换成 $\text{m}^{-1}$；
- $\alpha$：吸收系数，$\text{m}^{-1}$；
- $\hbar\omega$：光子能量，$\text{eV}$（$e$ 为元电荷）；$T$：器件文件的 `temperature`，$\text{K}$；$k_B = 8.617333262\times10^{-5}\ \text{eV/K}$（CODATA 2018）；
- $\hbar\Omega_p$、$A_p$：第 $p$ 个声子的能量（$\text{eV}$）与跃迁系数（$\text{eV}^{-1/2}\,\text{cm}^{-1}$），取文献 [16] 表 I（$E \perp c$，$E$ 为光的电场）：$\hbar\Omega_p$ = 32.4、45.7、50.8、67.8、76.3、95.8、106.2 meV，$A_p$ = 0.5、4、7、3.5、23、23、40.5；
- $\pm$：上号为放出声子，下号为吸收声子；$n_p$：声子的玻色占据数；$[x]_+ = \max(x, 0)$；
- $B = 60\ \text{eV}^{-3/2}$：连续态与激子基态跃迁系数之比；$E_{\text{ex}} = 20\ \text{meV}$：激子结合能；
- $E_{GX}(T)$：激子带隙，$\text{eV}$；$E_{GX}(0) = 3.267\ \text{eV}$，$\varepsilon = 3\times10^{-4}\ \text{eV/K}$，$\Theta = 450\ \text{K}$，$q = 2.9$（文献 [16] 式 (5)），$300\ \text{K}$ 时 $E_{GX} = 3.233\ \text{eV}$；
- $h = 6.62607015\times10^{-34}\ \text{J}\cdot\text{s}$，$c = 2.99792458\times10^{8}\ \text{m/s}$（2019 SI 精确定义）；$h\nu$：光子能量，$\text{J}$；
- $E_p$：脉冲能量 `pulse_energy`，$\text{J}$；$N_\gamma$：脉冲光子数；
- $\text{FWHM}_s$：焦点处光斑的空间半高全宽 `spacial_FWHM`，$\mu\text{m}$；$w_0$：束腰半径，$\mu\text{m}$；
- $n$：折射率 `refractionIndex`；$z_R$：瑞利长度，$\mu\text{m}$（激光文件给了 `l_Rayleigh` 时用给定值）；
- $s$：从入射面沿光路的距离，$\mu\text{m}$；$s_f$：焦点在光路上的位置，$\mu\text{m}$；$w(s)$：$s$ 处光束半径，$\mu\text{m}$；
- $\beta_2$：双光子吸收系数 `beta_2`，$\text{m/W}$；
- $\tau$：脉冲时间半高全宽 `temporal_FWHM`，$\text{s}$；
- $dN/ds$：每米光路产生的对数，$\text{m}^{-1}$（$10^{-6}$、$10^{-12}$ 把 $\mu\text{m}$、$\mu\text{m}^2$ 换成 $\text{m}$、$\text{m}^2$）；
- $r$：到光轴的距离，$\mu\text{m}$；
- $P(t)$：离脉冲中心 $t$（$\text{s}$）处的归一化时间分布，$\text{s}^{-1}$（`gaussian_time_pulse(t, temporal_FWHM)`，`timePulse` 调用它）。

式 (11) 中第二个因子是高斯脉冲时间分布平方的积分。光强沿光路只按 $\alpha$ 衰减。$\alpha > 0$ 时按式 (10) 加 SPA 载流子群，`tech` 为 `"TPA"` 且 $\beta_2 > 0$ 时再按式 (11) 加 TPA 载流子群；双光子激光的 $\alpha$ 是缺陷对带隙以下光子的吸收（代码注释）。每个群的产生时刻以 `central_time` 为中心展宽：SPA 群的半高全宽为 $\tau$，TPA 群为 $\tau/\sqrt{2}$，因为 $P^2(t)$ 是宽度缩小 $\sqrt{2}$ 的高斯。由 `LaserInjection` 实现。吸收系数表 `Si.txt` 取自文献 [7]。

式 (7a) 与文献 [16] 的式 (3) 差一个因子：原文在求和之外除以 $\hbar\omega$，按原文的参数算出的吸收比原文自己的图 4（$75\ \text{K}$）低 $\hbar\omega \approx 3.3$ 倍，去掉这个除数后与图 4 一致，与文献 [17] 的 $300\ \text{K}$ 实测相比，$353$–$364\ \text{nm}$ 相差不到 $10\%$（$355\ \text{nm}$：$225$ 对 $210\ \text{cm}^{-1}$），$336\ \text{nm}$ 高 $21\%$，$369\ \text{nm}$ 低 $26\%$；更长的波长上文献 [17] 停在约 $13\ \text{cm}^{-1}$ 的测量下限，文献 [16] 测到 $0.02\ \text{cm}^{-1}$。原文参数只拟合到 $\hbar\omega = 3.8\ \text{eV}$，波长短于 $326\ \text{nm}$ 时 `absorption_coefficient` 报错，要求在激光文件里给 `alpha`。$300\ \text{K}$ 下 $375\ \text{nm}$ 的 $\alpha = 9.05\ \text{cm}^{-1}$；最低阈值 $E_{GX} - \hbar\Omega_7 = 3.126\ \text{eV}$（约 $397\ \text{nm}$），更长的波长没有带间吸收，$\alpha = 0$，缺陷的吸收须在激光文件里给 `alpha`。

局限：只用了 $E \perp c$ 的一组参数，适用于在 $c$ 面晶圆上从顶面或底面入射；侧面入射时偏振可能平行于 $c$ 轴，文献 [16] 表 II 的那组参数没有接入。不计掺杂对带边的影响，文献 [16] 测的是名义未掺杂的外延层。

### 放射源

在规划的准直与出射分布设计中（现行代码尚未实现），放射源连同它的封装和准直孔是一个组件，对外发出的就是从准直孔出口出来的粒子；这份出射分布只取决于核素、封装和准直孔，不取决于下游摆什么器件或采用什么符合条件，源组件里不设针对某个实验调节的发射角。现行代码中尚未实现 `collimator` 与出射分布资产（当前 `decay/Sr90.json` 使用 `par_radius = 2500` $\mu\text{m}$、`par_cone = 15` 度）。无论是否接入准直孔，每个事例都是一个静止核素的一次衰变：核素在 `nuclides` 中等概率抽取，位置在垂直于发射轴（孔轴）的圆盘上均匀分布（半径为 `par_radius`；$R = 0$ 时为轴上点源）。衰变产物的起始时刻置零，衰变留下的子核在此截断，一个事例对应一次衰变。若给了 `activity`（单位 $\text{Bq}$），它给出每种核素每秒的衰变数；$^{90}\text{Sr}$ 与 $^{90}\text{Y}$ 处于长期平衡，两种核素各按 `activity` 衰变。

没有 `collimator` 且未设 `par_cone` 的放射源朝全空间 $4\pi$ 各向同性发射（设 `par_cone` 时，现行代码将衰变直接发出的粒子限制在半顶角为 `par_cone` 的前向锥内）。在规划设计中，带 `collimator`（含 `material`、`length`、`radius`、`outer_side`；规划中，现行代码尚未实现）时，核素圆盘位于准直孔入口面（$z = -L$）上，圆心在孔轴上；准直孔出口中心是源坐标的原点，对应装置的 `source.at`，$z$ 轴沿孔轴指向下游，准直孔本体位于 $z \in [-L, 0]$（即 $z < 0$ 一侧）。装置中不把准直孔当作物体摆。

以下式 (21)–(24) 及 `EMISSION_BLOCK_DECAYS` / `emission.h5` / `emission_probability` 记账均属于上述规划中的准直孔出射分布设计（现行代码尚未实现）：对圆盘上的发射点 $\mathbf{r}_0$ 和发射方向 $\hat{\mathbf{d}}$，记这条直线从发射点到出口面 $z = 0$ 之间在准直孔材料里走过的长度为 $\ell(\mathbf{r}_0, \hat{\mathbf{d}})$（直线全程在孔内时 $\ell = 0$；朝后半球的方向 $\hat{\mathbf{d}}\cdot\hat{\mathbf{z}} \le 0$ 不发）。程序只发满足 $\ell(\mathbf{r}_0, \hat{\mathbf{d}}) \le R_{\text{CSDA}}(E_{\max})$ 的方向，其中 $E_{\max}$ 取该源各核素 $\beta$ 谱端点能量中最大的一个，$R_{\text{CSDA}}(E_{\max})$ 是动能为 $E_{\max}$ 的电子在准直孔材料里的连续慢化近似射程，由 Geant4 的 `G4EmCalculator` 给出。被发射的方向占全空间的比例 $f$ 由程序对发射点和方向数值积分得到，写作 `generated_fraction`：

$$f = \frac{1}{\pi R^2}\int_{|\mathbf{r}_0 - \mathbf{r}_c| \le R} d^2\mathbf{r}_0 \cdot \frac{1}{4\pi}\int_{\hat{\mathbf{d}}\cdot\hat{\mathbf{z}} > 0} \mathbb{I}\bigl[\ell(\mathbf{r}_0, \hat{\mathbf{d}}) \le R_{\text{CSDA}}(E_{\max})\bigr]\,d\Omega \tag{21}$$

点源在轴上（$R = 0$）、孔半径为 $r$、孔长为 $L$ 时，直线全程在孔内的那部分占全空间的比例为：

$$f_{\text{hole}} = \frac{1 - \cos\theta_c}{2}, \qquad \theta_c = \arctan\frac{r}{L} \tag{22}$$

以 [能量沉积组件](../components/deposit.md) 中 `decay/Sr90` 的规划铜准直孔规格（$r = 500\ \mu\text{m}$、$L = 3000\ \mu\text{m}$，尚未接入现行 `decay/Sr90.json`）为例，$\theta_c = 9.46^\circ$，直线全程在孔内的部分占 $0.68\%$。程序不只取几何张角 $\theta_c$ 发射，是因为较大角度射入孔壁的电子经散射后仍可能从孔内穿出：在 $12^\circ$ 锥内发射的对照里，被下游器件选中的事例有约 $7\%$ 来自几何张角之外，是孔壁散射出来的电子。

电子在准直孔材料里时实行射程截断：若它当前能量的 $R_{\text{CSDA}}(E)$ 小于它到最近的孔壁表面或出口面的距离 $d_{\min}(\mathbf{r})$，就终止这条径迹，能量就地沉积：

$$R_{\text{CSDA}}(E) < d_{\min}(\mathbf{r}) \tag{23}$$

它产生的轫致辐射光子不受影响，照常输运。

在出口面（$z = 0$，横贯整个世界）上记录穿过它的粒子（种类、位置、方向、动能、时间；中微子不记）后终止。出射分布每块实际送进 Geant4 的衰变数（落在被发射方向内的那些）固定为 `EMISSION_BLOCK_DECAYS = 1_000_000`，它对应的全空间衰变数为 `decays = EMISSION_BLOCK_DECAYS / generated_fraction`，穿过出口面的衰变数记为 `emitted`，则单块出射概率 $\varepsilon$（一个作业用到多块时，`emission_probability` 取所用各块的 `sum(emitted) / sum(decays)`）与给出 `activity` 时的出射率 $\dot{N}_{\text{emit}}$ 为：

$$\varepsilon = \frac{\texttt{emitted}}{\texttt{decays}}, \qquad \dot{N}_{\text{emit}} = n_{\text{nuclides}} \cdot \texttt{activity} \cdot \varepsilon \tag{24}$$

其中：

- $\mathbf{r}_0$：核素在入口面 $z = -L$ 上的发射点，$\mu\text{m}$；$\mathbf{r}_c = (0, 0, -L)$：准直孔入口面中心，$\mu\text{m}$；$R$：圆盘半径 `par_radius`，$\mu\text{m}$（$R = 0$ 时为轴上点源，式 (21) 仅对立体角积分）；
- $\hat{\mathbf{d}}$：衰变产物发射方向单位矢量；$\hat{\mathbf{z}}$：沿孔轴指向下游的单位矢量；$\ell(\mathbf{r}_0, \hat{\mathbf{d}})$：直线从 $\mathbf{r}_0$ 到 $z = 0$ 之间穿过准直孔材料的长度，$\mu\text{m}$；
- $R_{\text{CSDA}}(E)$：动能为 $E$（$\text{MeV}$）的电子在准直孔材料里的连续慢化近似射程，$\mu\text{m}$；$E_{\max}$：源中各核素 $\beta$ 谱端点能量中最大的一个，$\text{MeV}$；
- $f$：被发射方向占全空间 $4\pi$ 的比例，规划写入 `emission.h5` 的属性 `generated_fraction`（规划中，现行代码尚未实现；现行代码由 `deposit.h5` 的 `generated_fraction` 记入无锥源 `1.0` 或带 `par_cone` 源的 $(1 - \cos(\texttt{par\_cone})) / 2$）；
- $r, L$：准直孔孔半径 `radius` 与长 `length`，$\mu\text{m}$；$\theta_c$：轴上点源对出口面孔口的半张角；$f_{\text{hole}}$：直线全程在孔内部分占全空间的比例；
- $d_{\min}(\mathbf{r})$：电子当前位置 $\mathbf{r}$ 到最近的孔壁表面或出口面的距离，$\mu\text{m}$；
- `emitted`：穿过出口面的衰变数，次；`decays`：本块对应的全空间衰变数（`EMISSION_BLOCK_DECAYS / generated_fraction`），次；
- $\varepsilon$：出射概率，规划写入 `deposit.h5` 的属性 `emission_probability`（规划中，现行代码尚未实现；用到多块时取所用各块的 `sum(emitted) / sum(decays)`）；
- $n_{\text{nuclides}}$：`nuclides` 中的核素种数；`activity`：每种核素的活度，$\text{Bq}$；$\dot{N}_{\text{emit}}$：准直孔出口面的出射率，$\text{s}^{-1}$。

核素由 `NuclideGeneratorAction`（`G4GeneralParticleSource`，动能 $0$）产生，起始时刻置零与子核截断由 `DecayStackingAction` 完成，判据是轨迹的产生过程子类型为 `RADIOACTIVE_DECAY = 210`。一个事例是源产生的核素的一次衰变，连同衰变留下的子核的退激，不含其后的衰变链：处于基态的反冲核（Geant4 离子表里子类型为 `generic` 的离子）截掉；处于激发能级的反冲核停在原地，由 Geant4 让它退激，退激发出的粒子比这次衰变晚，晚多少按该能级的寿命抽取（Np-237 的 $59.5\ \text{keV}$ 能级半衰期约 $67\ \text{ns}$）；$\alpha$ 粒子类型也是 `nucleus`、子类型为 `static`，照常输运。时间零点是源产生的核素衰变的时刻：这次衰变直接发出的粒子从 $0$ 开始，退激发出的保留相对它的延迟。生成第 `0` 块出射分布时（规划中，现行代码尚未实现），另以源自身跑一次将方向限制放宽到整个前半球（射程截断照常）的对照，把两次的出射概率之比及其统计误差与出射电子动能谱的比较结果写进 `node.json` 的 `emission_check` 键。Geant4 放射性衰变见文献 [5]。

### 沿束流的一列

装置沿世界 +z 定义 `along_beam`，第一项为世界原点处的零厚度 `"source"` 标记。列中其余项依次为间隔 `{"gap": d}`（$d \ge 0$，$\mu\text{m}$）、`objects` 中的物体（`"<物体名>"` 或 `{"object": "<物体名>", "offset": [o_x, o_y]}`，沿 $z$ 占物体的厚度：`box` 取 `size[2]`，`tube` 取 `length`）、器件槽位 `{"slot": "<槽位名>", ...}`（沿 $z$ 占器件几何全部层的盒子 $l_x \times l_y \times (l_z + t)$ 转动后沿 $z$ 的长度 $h$，不倾斜时 $h = l_z + t$，见 [探测器组件](../components/device.md)，没有灵敏层以外各层时 $t_f=t_b=0$），或起始世界 $z$（物体前端面或旋转后槽位包围盒的最小世界 $z$）对齐在同一个 $z$、靠各自 `offset` 横向错开的并排列表 `[项, 项, ...]`（沿 $z$ 占其中最厚一项的厚度）。相邻两项之间不写 `gap` 即在沿 $z$ 包围盒上紧挨（零倾角时即表面贴合）；源的厚度为 $0$，第 $i$ 项的起始世界 $z$ 坐标 $z_i$（物体为前端面，槽位为旋转后包围盒的最小世界 $z$）等于它前面所有项的厚度与间隔之和，器件坐标 $(x, y, z)$（原点在器件前表面一角，有源层占据 $[0, l_x] \times [0, l_y] \times [0, l_z]$）到 Geant4 世界坐标 $\mathbf{r}_{\text{G4}}$ 的变换为：

$$z_i = \sum_{j < i} d_j, \qquad \mathbf{C} = \bigl(o_x,\ o_y,\ z_i + h/2\bigr), \qquad h = \sum_{k} |M_{zk}|\, a_k, \qquad (a_x, a_y, a_z) = (l_x,\ l_y,\ l_z + t) \tag{17}$$

$$\mathbf{r}_{\text{G4}} = \mathbf{C} + M \begin{pmatrix} x - l_x/2 \\ y - l_y/2 \\ z - (l_z + t_b - t_f)/2 \end{pmatrix}, \qquad M = R_z(\phi)\, R_y(\beta)\, R_x(\alpha)\, F, \qquad F = \begin{cases} \mathrm{diag}(1, 1, 1), & \texttt{facing} = \texttt{"upstream"} \\ \mathrm{diag}(-1, 1, -1), & \texttt{facing} = \texttt{"downstream"} \end{cases} \tag{18}$$

其中：

- $d_j$：第 $j$ 项沿 $z$ 轴占据的厚度或间隔（`"source"` 取 $0$，`{"gap": d}` 取 $d$，物体取其厚度，即 `"box"` 的 `size[2]` 或 `"tube"` 的 `length`，槽位取 $h$，并排列表取其中各项厚度的最大值），$\mu\text{m}$；$z_i$：第 $i$ 项的起始世界 $z$ 坐标（物体为前端面，槽位为旋转后包围盒的最小世界 $z$），$\mu\text{m}$；
- $o_x, o_y$：槽位的 `offset`（缺省 `[0, 0]`），$\mu\text{m}$；
- $l_z$：该槽位器件的有源层厚度，$\mu\text{m}$；$t$：灵敏层以外各层的总厚度，$\mu\text{m}$（没有这些层时 $t = 0$）；
- $\mathbf{C}$：槽位盒子中心的世界坐标，$\mu\text{m}$；$\mathbf{P} = (P_x, P_y, P_z)$：器件前表面（器件坐标 $z = 0$ 的面）中心的世界坐标，即式 (18) 在 $(l_x/2,\ l_y/2,\ 0)$ 处的值，$\mu\text{m}$；
- $M$：器件的转动，$M_{zk}$ 为它第三行的元素；$R_x$、$R_y$、$R_z$：绕世界 $x$、$y$、$z$ 轴的右手转动矩阵；$h$：转动后的盒子沿 $z$ 的长度，$\mu\text{m}$；
- $\alpha$、$\beta$：槽位的 `rotation_x`、`rotation_y`，度，绝对值小于 `90`，缺省 `0`；$\phi$：槽位的 `rotation_z`，度，只取 `0`、`90`、`180`、`270`；$l_x, l_y$：该槽位器件的横向尺寸，$\mu\text{m}$。

令 $t_f$ 和 $t_b$ 为局部前面和后面的金属层总厚度，$t=t_f+t_b$。整个槽位盒的局部 $z$ 范围为 $[-t_f,l_z+t_b]$。敏感体前表面中心 $\mathbf{P}$ 由式 (18) 取局部点 $(l_x/2,l_y/2,0)$ 得到。敏感体和金属层共用式 (18) 的变换，所有金属体积名均须与其他放置体积及世界体积名互异。

零倾角时，`"upstream"` 的有源区占 $[z_i+t_f,z_i+t_f+l_z]$，前表面中心在 $z_i+t_f$。`"downstream"` 的有源区占 $[z_i+t_b,z_i+t_b+l_z]$，前表面中心在 $z_i+t_b+l_z$。有倾角时，下一项从旋转后的槽位包围盒末端 $z_i+h$ 起排。`PlacedSlot.front` 始终是敏感体局部 $z=0$ 的中心。

### 多器件的记录条件

`deposit` 的筛选只用沉积本身的信息（各槽位灵敏层的总沉积能量、最早沉积时刻），不用任何下游信息；哪几块器件的波形要同时过阈、怎么算触发，由 `trigger` 环节按它自己的设置判，`deposit` 不读、不引用那些设置。同一批沉积事例因此可以用不同的触发条件各判一遍，比较触发对分布的影响。

`deposit` 保留只凭沉积本身就能判的三项筛选，均在本页定义：

- **能量窗**：槽位 $s$ 在一个事例里“命中”定义为该槽位有源层内总沉积能量 $E_s$ 有限、$E_s > 0$ 且落在它的能量窗 $[E_{s,\min},\ E_{s,\max}]$ 内（`None` 表示该侧不检查），命中时刻 $t_s$ 取该槽位有源层内最早一个沉积步的全局时间，即式 (19)。
- **槽位逻辑式 `require`**：操作数是槽位名，运算是 `AND`、`OR` 和括号，`AND` 比 `OR` 结合得紧；`"any"` 是全部槽位相或的简写，`"all"` 是全部槽位相与的简写。式里出现不是槽位的名字、或有槽位没用到时报错。
- **时间窗 `coincidence_window_ns`**（记为 $W$）：存在某个时刻 $t_0$，只把命中时刻落在 $[t_0,\ t_0 + W]$ 内的槽位算作命中时 `require` 为真，事例才记录，即式 (20)；为 `None` 时不卡时间，直接令 $h_s(t_0) = h_s$。

$$h_s = \mathbb{I}\bigl(E_s > 0,\ E_{s,\min} \le E_s \le E_{s,\max}\bigr), \qquad t_s = \min_{k \in \mathcal{K}_s} t_{s,k} \tag{19}$$

$$h_s(t_0) = h_s \cdot \mathbb{I}\bigl(t_0 \le t_s \le t_0 + W\bigr), \qquad \exists\, t_0 \in \mathbb{R}:\ \mathcal{F}\bigl(\{h_s(t_0)\}_{s \in \mathcal{S}}\bigr) = \texttt{true} \tag{20}$$

其中：

- $s \in \mathcal{S}$：槽位名，$\mathcal{S}$ 为装置全部槽位集合；
- $\mathcal{K}_s$：槽位 $s$ 有源层内的沉积步集合，$E_s = \sum_{k \in \mathcal{K}_s} E_{s,k}$ 为总沉积能量，$\text{MeV}$；
- $E_{s,\min}, E_{s,\max}$：槽位 $s$ 能量窗的下限与上限，$\text{MeV}$（未给的一侧不检查）；
- $h_s \in \{0, 1\}$：不计时间窗时槽位 $s$ 的命中标志；
- $t_{s,k}$：槽位 $s$ 第 $k$ 个沉积步的全局时间，$\text{s}$；$t_s$：槽位 $s$ 最早一个沉积步的全局时间，$\text{s}$；
- $W$：时间窗 `coincidence_window_ns`，输入单位 $\text{ns}$（与 $t_s$ 比较时换算为 $W \times 10^{-9}\ \text{s}$；为 `None` 时不卡时间，直接令 $h_s(t_0) = h_s$）；
- $t_0$：时间窗左端点，$\text{s}$；
- $h_s(t_0) \in \{0, 1\}$：在时间窗 $[t_0,\ t_0 + W]$ 内槽位 $s$ 的命中标志；
- $\mathcal{F}$：由 `require` 解析得到的布尔函数。

单槽位时条件就是器件内总沉积 $> 0$ 且在它的能量窗内。被记录的事例保留所有槽位的沉积步。示例里的值一律是 `require = "any"`、`coincidence_window_ns = null`，只去掉所有槽位的灵敏层里都没有沉积的事例；在 `timeres` 默认装置（Sr-90 源，被测器件 `HPK-Si-PiN`）上，下游漂移、读出、重建每个记录事例约 `0.2 s`，被测器件有沉积的事例里约四分之三参考器件没有沉积，需要省下游计算时可以把 `require` 设成 `"ref AND dut"`，让这些事例不进下游，但也就不能用来比较别的触发条件。

## 算法

### 内置常数

| 常数 | 取值 | 单位 | 位置与含义 | 文件里的键 |
| --- | --- | --- | --- | --- |
| `PAIR_ENERGY_EV` | Si `3.6`，SiC `7.83`，Diamond `13.1` | $\text{eV}$ | `ionization.py`，式 (1) 的 $\varepsilon$ | 无 |
| `FANO_FACTOR` | Si `0.115`，SiC `0.128`，Diamond `0.382` | 无 | `ionization.py`，式 (2) 的 $F$ | 无（开关 `deposit.fano` 是环节设置） |
| `PAIRS_PER_UM` | Si `80.0`，SiC `55.0` | $\mu\text{m}^{-1}$ | `mip_track.py`，式 (4) 的 $n_{\text{MIP}}$ | 无 |
| `LANDAU_WIDTH_MEV_PER_UM` | Si `1.78e-5`，SiC `2.46e-5` | $\text{MeV}/\mu\text{m}$ | `mip_track.py`，式 (5) 的 $w$ | 无 |
| `EMISSION_BLOCK_DECAYS` | `1_000_000` | 衰变 | 源出射分布每块实际送进 Geant4 的衰变数（落在被发射方向内；规划中，现行代码尚未实现） | 无 |
| `DEVICE_ALONE` | 见下文“装置” | — | `simulate_deposits.py`，未给装置时的装置 | 由 `deposit.g4setup` 整体替换 |
| `WORLD_HALF_SIDE` | `25000` | $\mu\text{m}$ | `simulate_deposits.py`，世界立方体的缺省半边长 | `gdml_import` 下的 `world_half_size_um` |
| `BACKGROUND_RGB` | `(1, 1, 1)` | 无 | `vis_focus.py`，离屏图的白底 | 无 |
| `VIEWPOINT_THETA_PHI` | `(70, 25)` | 度 | `vis_focus.py`，离屏图的视角 | 无 |
| `LINE_SEGMENTS_PER_CIRCLE` | `36` | 段 | `vis_focus.py`，离屏图里圆周的分段数 | 无 |
| `TARGET_FILL` | `0.68` | 无 | `vis_focus.py`，装置包围球半径占可见场景包围球半径的比例 | 无 |
| `MIN_ZOOM`, `MAX_ZOOM` | `1`, `20000` | 无 | `vis_focus.py`，缩放的上下限 | 无 |
| `OBJECT_COLOUR` | `(0.15, 0.45, 0.75)` | 无 | `geant4/detector_construction.py`，未给颜色的 `objects` 的默认色 | 无 |
| 物理表 | `FTFP_BERT` + `G4StepLimiterPhysics` | — | `geant4/interaction.py` | 无 |
| 放射性衰变时间阈值 | `1.0e60` | 年 | `geant4/interaction.py` | 无 |
| 随机引擎 | `CLHEP::RanecuEngine`，种子为 `deposit` 环节的种子（由作业的种子派生） | — | `geant4/interaction.py` | 无 |
| 器件密度 | Diamond `3.52`，SiC `3.211`（Si:C 原子数 `50:50`） | $\text{g/cm}^3$ | `geant4/detector_construction.py` | 无 |
| `RADIOACTIVE_DECAY` | `210` | — | `geant4/nuclide_source.py`，放射性衰变的过程子类型 | 无 |
| $h$, $c$ | `6.62607015e-34`, `2.99792458e8` | $\text{J}\cdot\text{s}$, $\text{m/s}$ | `laser.py`，式 (8)，取 `core/model/constants.py` 的 CODATA 2018 值 | 无 |
| 4H-SiC 吸收模型参数 | 见式 (7a)、(7b) 的变量说明 | — | `laser.py`，文献 [16] 表 I 与式 (5) | 无 |
| 环数、扇区数 | `4`, `8` | 个 | `laser.py`，激光横截面的划分 | 无 |
| 光路采样密度 | 每个最细尺度 `50` 点 | — | `laser.py`，见“激光载流子群” | 无 |

### `simulate_deposits` 的分支

`simulate_deposits(devices, source, g4setup, events, g4_seed, windows, require, coincidence_window_ns, fano=True, generated=None, *, generated_limit, picture=None, drawn=0, observers=None, start_event=0, event_seed=None)` 按以下顺序执行。`generated_limit` 没有默认值，必须显式传入（未传时 Python 抛 `TypeError`）。`devices` 是槽位名到器件的有序字典；`windows` 是槽位名到 `(下限, 上限)`（$\text{MeV}$，`None` 表示该侧不检查）的映射；`require` 是槽位逻辑式字符串；`coincidence_window_ns` 是符合时间窗（$\text{ns}$，`None` 表示不卡时间）；`observers` 是实验脚本的入口（见“接口 → 实验脚本的入口”）。`source` 是装置 `source` 块指的源组件连同覆盖的键（由环节读出并套好）。未给装置时取 `DEVICE_ALONE`，它只给几何，等同于 `"along_beam": ["source", {"gap": 17000}, {"slot": "Device"}]`，此时源就是传入的 `source` 参数；只有一块器件的装置槽位名写 `"Device"`、传 `{"Device": my_d}`。装置的槽位名与 `devices` 参数的槽位名必须一一对上，多了、少了都抛 `ValueError`（`the g4setup places <装置的槽位>, the devices are <给的槽位>`）；各槽位在输出中的顺序以 `devices` 参数为准。

1. **检查源的类型**：`source["kind"]` 不是 `"toy_mip"`、`"beam"`、`"decay_source"` 之一时抛 `ValueError`（`no simulation of deposits for a source of kind ...`，报错里的 `known` 列出这三类）。
2. **检查事例数与记录条件**：
   - `asked(events, generated, generated_limit)` 要求 `events`（要记录的事例数）与 `generated`（要生成的事例数）恰好给一个，否则抛 `ValueError`；给出的数和 `generated_limit` 小于 `1` 时抛 `ValueError`（`the <name> asked for are <number>: at least 1`）。
   - 校验记录条件参数，任一不合法即抛 `ValueError`：`windows` 的槽位名与 `devices` 不一致（`the energy windows are for <windows 的槽位>, the devices are <给的槽位>`）；某槽位下限大于上限（`slot '<槽位>' has edep_min (<lo> MeV) > edep_max (<hi> MeV)`）；`require` 语法错误、出现不是槽位名的操作数，或有槽位没用到（`invalid require expression '<require>'`、`require '<require>' names unknown slot '<操作数>'` 或 `require '<require>' does not use the slot '<槽位>'`）；`coincidence_window_ns` 非 `None` 且不大于 `0`（`coincidence_window_ns must be positive, got <值> ns`）。
3. **toy MIP 分支**（`kind == "toy_mip"`）：取 `g4setup["maxstep"]`（`g4setup` 为 `None` 时取 `DEVICE_ALONE["maxstep"] = 2`），调用 `mip_deposits(devices, source, g4setup, ..., seed=slice_seed, start_event=start_event, event_seed=event_seed)`，见下节。其中 `slice_seed` 为正的 `g4_seed`（不超过 `2**63 - 1`），`g4_seed = 0` 且未给单事例 `event_seed` 时回退 `current_seed()`；每个事例 `number`（从 `start_event` 起）使用 `ev_seed = event_seed`（若给定单事例重放种子，须配 `generated=1` 且 `events=None`）或 `event_seed(slice_seed, number)`，经 `generator_for_seed(subprocess_seed(ev_seed, "toy_mip"))` 构造独立 64 位生成器抽样，否则回退 `stream("toy_mip")`。
4. **Geant4 分支**（`kind` 为 `"beam"` 或 `"decay_source"`）：
   1. 导入 `geant4.interaction`。缺 `g4ppyy` 时抛 `MissingDependency`（`Geant4's Python bindings, g4ppyy, are not installed in this Python`）。
   2. `g4_configuration` 合成粒子参数与源放置。`name` 指定源组件。`at` 和 `towards` 同时给出，表示世界坐标中两个不同的有限三维点，单位 µm。省略两点时，源从原点沿 `along_beam` 的 +z 轴发射。GDML 要求两点。`source.angle` 已移除。原零角删掉该键，斜入射用两点指定。其余键覆盖源组件。
   3. 源的局部 +z 从 `at` 指向 `towards`。局部 +x 取世界 +x 在横截面上的投影，接近平行时取世界 +y 的投影，局部 +y 由右手规则确定。每粒子偏移、束流发散、核素源发射圆盘及准直锥采用这一坐标系。使用出口面坐标时，`at` 表示出口中心。单槽位 `toy_mip` 省略两点时使用器件局部径迹。显式放置时沿世界射线发射，不可同时设 `start`、`end` 或 `position_range_um`。
   4. 占用本进程唯一的一次 Geant4 运行（`claim_run()`）：Geant4 的内核回不到运行之前的状态，所以一个进程只运行一次 Geant4，`simulate_deposits`、`view_geometry` 与 `cflm` 共用这一次，成功或失败都算用掉；已被占用时抛 `RuntimeError`（`Geant4 has already run in this process and cannot run again; give every Geant4 run a process of its own`），此时什么都没有建。然后构建几何（`GeneralDetectorConstruction`；`geant4_model == "gdml_import"` 时用 `GDMLDetectorConstruction`，几何由 GDML 给出，不用 `along_beam`）。先校验 `along_beam`、`materials` 与 `objects`（不合法均抛 `ValueError`）：第一项不是 `"source"`（`the first item of along_beam must be 'source'`）；`gap` 为负（`gap must be non-negative`）；物体名不在 `objects` 里（`object '<物体>' is not in objects`）；同一物体或槽位出现两次（`duplicate '<名称>' in along_beam`）；`facing` 取值不是 `"upstream"` 或 `"downstream"`（`slot '<槽位>' has facing <值>: expected 'upstream' or 'downstream'`）；`rotation_z` 不是 `0`、`90`、`180`、`270`；`rotation_x` 或 `rotation_y` 不是绝对值小于 `90` 的数（`slot '<槽位>' has rotation_x <值>: expected degrees below 90 in magnitude`）；`slots` 覆盖块里某项不是对象或含 `slot` 键，或名字不在 `along_beam` 里（`slots [<名字>] of the g4setup are not in along_beam`）；并排的几项横向重叠（`side-by-side items overlap`）；槽位名与 `devices` 参数对不上（`the g4setup places <装置的槽位>, the devices are <给的槽位>`）；`materials` 与 NIST 材料名冲突、元素符号 Geant4 不认识或密度/份额不是正数；`objects` 中 `shape` 不是 `"box"`/`"tube"`、缺尺寸键、尺寸不是正数、`hole` 不小于盒子横向半尺寸、`inner_radius` 不小于 `outer_radius` 或 `material` 既不在 `materials` 里也不是 NIST 名。世界是 `world` 材料的立方体，中心在 `along_beam` 一列的中点 $(0, 0, L_{\text{col}}/2)$，半边长由 `world_half_side` 给出：令 $\rho = \max\bigl(L_{\text{col}}/2,\ \max_{\text{项}}(|o_x| + w_x/2,\ |o_y| + w_y/2),\ R\bigr)$，其中 $L_{\text{col}} = \sum_j d_j$ 为这一列的总长度，$w_x, w_y$ 为各项（物体或槽位转动后的盒子）横向全尺寸（`"box"` 取 `size[0]`, `size[1]`，`"tube"` 取 $2 \cdot \texttt{outer\_radius}$），$o_x, o_y$ 为 `offset`，$R$ 为 `par_radius`；$\rho \le 25000\ \mu\text{m}$ 时取 `25000`，否则取 $2\rho$。从 `"source"`（$z = 0$；规划中源带 `collimator` 时为出口面中心，准直孔本体不在 `along_beam` 中当作物体摆放，各 `gap` 从出口面算起——该准直孔路径规划中，现行代码尚未实现）起按式 (17) 算出各项起始世界 $z$ 坐标 $z_i$：每个槽位建一个以槽位名命名、材料按该槽位器件 `material`（只取 `"Si"`、`"SiC"`、`"Diamond"`，或对 `direct_edep: true` 的器件取 Geant4 NIST 材料名 `"G4_..."`）取的有源层长方体逻辑体（$l_x \times l_y \times l_z$），按式 (17)–(18) 放置；器件的各层厚度和材料是器件的固有性质，写在器件文件里，Geant4 用同一份几何（见 [架构总纲](../architecture.md#组件)），参考器件的衬底在射线路径上，它引起的多次散射决定有多少粒子能到达下游器件。器件几何按深度分层，灵敏层以外的各层（衬底等）见 [探测器组件](../components/device.md)；Geant4 按器件几何建出全部层，灵敏层以外的各层各建一个逻辑体，其中的沉积不记录，只记录灵敏层里的沉积。`materials` 中的每种自定义材料按式 (25) 将各元素原子数份额换成质量份额建出 `G4Material`；随后按 `along_beam` 放置引用的 `objects` 物体（中心横向在 `offset`，中心 $z$ 在 $z_i + d_i/2$，其中 $d_i$ 对 `"box"` 为 `size[2]`、对 `"tube"` 为 `length`）。
   5. 设置随机引擎（`CLHEP::MixMaxRng`）、物理表与用户动作。给了 `observers` 时，先校验每个带 `step` 方法的观察者其 `watched` 中的名字均属于装置中的物体名或槽位名（否则抛 `ValueError`）。按源类型发射：核素源配置不插入默认的 `par_num`，显式给出时拒绝；源含 `nuclides` 时，无论是否带 `collimator`，现行流程均用 `NuclideGeneratorAction` 与 `DecayStackingAction` 模拟每次衰变；本页“从出射分布接着发”一节的出射分布重放路径仍在规划中，尚未接入；其余（`beam` 或不含 `nuclides` 的 `decay_source`）用 `GeneralPrimaryGeneratorAction`。若给了非零 `start_event`，初级产生动作先将 `eventID` 偏移为 `eventID + start_event`。当存在本事例种子 `ev_seed`（显式传入的单事例 `event_seed`，否则由 `slice_seed` 与偏移后的 `eventID` 派生的 63 位 `event_seed(slice_seed, eventID)`）时：初级产生阶段先用 `subprocess_seed(ev_seed, "geant4_primary")` 重置 `CLHEP::MixMaxRng` 并清空 `CLHEP::RandGauss` 缓存（覆盖核素源 GPS 选核素与圆盘采样）；`GeneralPrimaryGeneratorAction` 再用 `subprocess_seed(ev_seed, "source")` 构造独立 64 位生成器（未播种时回退 `stream("source")`），当未给 `particles` 时按 `par_num`（缺省 `1`，须为正整数且不能与 `particles` 或 `nuclides` 同时给出）顺序产生 `par_num` 个初级粒子；对每个粒子抽 $\delta_x \sim U(-\texttt{par\_randx}, \texttt{par\_randx})$、$\delta_y \sim U(-\texttt{par\_randy}, \texttt{par\_randy})$，方向在源的局部横向平面内叠加扩散，取 $\mathbf{d} = \mathbf{r}_{\text{out}} - \mathbf{r}_{\text{in}} + \delta_x \hat{\mathbf{e}}_1 + \delta_y \hat{\mathbf{e}}_2$（默认沿 $+z$ 时退化为 $(\delta_x, \delta_y, 0)$），从 $\mathbf{r}_{\text{in}}$ 发射，`par_type` 为列表时再抽一个等概率的下标（`par_type` 与 `par_energy` 列表长度不等时抛 `ValueError`）；进入输运前的 `BeginOfEventAction` 再以 `subprocess_seed(ev_seed, "geant4_transport")` 重置 `CLHEP::MixMaxRng` 并清空 `CLHEP::RandGauss` 缓存，同时为核素源 `DecayStackingAction` 以 `subprocess_seed(ev_seed, "decay_cone")` 构造独立 64 位生成器（未播种时回退 `stream("source")`）。在将初级粒子送入 Geant4 输运前，按 `observers` 里的顺序依次调用实现 `primary(event, particles)` 的观察者，后一个收到的是前一个留下的粒子列表（只能减、不能加也不能改，否则抛 `ValueError`），并把全部观察者一共减掉的粒子数累加入 `dropped_primaries`；全部 `primary` 调用结束后，再对实现 `launched(event, particles)` 的观察者各调用一次，传入实际送入 Geant4 的粒子列表。在输运每一步中，前点所在 Geant4 体积属于某观察者 `watched` 所列物体或槽位时（归属取构造几何用的同一份体积清单 `geant4_volumes`，见“图”），以该物体或槽位的原名调用该观察者的 `step(event, volume, e, x, y, z, t)`。对束流源，程序在 Geant4 调用 `Build` 之前检查每组 `par_type` 与 `par_energy` 的长度。长度不同会抛出 `ValueError`，预览和常规作业都可以清理本次运行创建的对象。
   6. 执行 `/run/initialize`；给了 `picture` 且 `drawn > 0` 时打开离屏绘图（见“图”）；`BeamOn(total_events)`。
   7. 事例记录：事例结束时，按式 (19) 对每个槽位 $s$ 计算有源层内总沉积 $E_s$：若 $E_s$ 有限、$E_s > 0$ 且满足 `windows[s]`（`None` 一侧不检查），记该槽位命中（$h_s = 1$）并取该槽位最早一个沉积步的全局时间为 $t_s$；否则未命中（$h_s = 0$）。不卡时间窗（`coincidence_window_ns` 为 `None`）时直接用 $\{h_s\}$ 对 `require` 求值；否则依次以各命中槽位的 $t_s$ 作左端点 $t_0$，按式 (20) 将命中时刻落在 $[t_0, t_0 + W]$ 内的槽位算作命中并对 `require` 求值，存在令 `require` 为真的 $t_0$ 时判定满足记录条件。随后若 `observers` 中有实现 `event(event, energies, first_times)` 的观察者则调用之；若返回 `False`，则否决该事例（不记录；该事例满足记录条件时 `vetoed_events` 加 `1`）。被记录的事例保留所有槽位的沉积步。按记录数运行时，记录数达到 `recorded_events` 即 `AbortRun`；生成事例数 `generated_events` 取已结束的全部生成事例数。按生成数运行时 `generated_events = total_events`。
   8. `deposits()`：按记录数运行而记录数仍少于 `recorded_events` 时抛 `RuntimeError`（`... events asked for were recorded when the limit of ... generated events was reached ...`）。否则把各步位置由 Geant4 世界坐标按所在槽位式 (18) 的逆变换换到该槽位器件的器件坐标；对每块器件用 `deposits_of_steps(<槽位名>, ...)` 去掉 $E_k \le 0$ 的步，一个事例的各器件沉积步按 `devices` 的顺序首尾相接，去掉没有剩余步的事例。事例号是 Geant4 的 `eventID`。
   9. 运行正常结束、出错，或在第 4 至 6 步中途失败（含 `KeyboardInterrupt`），最后都调用 `close()`，用 `hand_to_geant4` 把这次运行建出的对象交给 Geant4：几何（探测器构造及其属性里的体；GDML 的 parser 除外，Geant4 里没有对象删它，仍归 Python）；物理表；各用户动作及其属性；动作初始化；随机引擎。交出的对象 Python 不再删：交给运行管理器的由它在进程结束时删除，其余的留到进程结束（CLHEP 只借用随机引擎的指针）。其中若有对象仍由 Python 持有，它会被 Python 与运行管理器各删一次，进程退出时段错误。探测器的构造函数自己出错时，已建出的物理体、逻辑体和实体当场交给 Geant4：它们一建出就登记在 Geant4 的体表里，放置的子体还指着母体；探测器对象没有交给过 Geant4，仍由 Python 删除。运行管理器和可视化管理器由 `process.close()` 释放：`raser` 命令结束时调用它，脚本直接调用 `simulate_deposits` 或 `view_geometry` 时由脚本在最后调用 `process.close()`。
5. **写入生成比例与观察者记账**：将 `generated_fraction`（普通束流、toy MIP 与激光为 `1.0`，带发射锥 `par_cone` 的核素源为 $(1 - \cos(\texttt{par\_cone})) / 2$）、`dropped_primaries` 与 `vetoed_events` 写入 `Deposits`（无观察者时后两项均为 `0`）。待下节出射分布路径实现后，带 `collimator` 的核素源将改按出射概率 $\varepsilon$ 记账。
6. **电离**：对每个事例调用 `ionized_pairs(event, material, fano, seed=event.event_seed)`。`material` 可以是单个材料名、`None`，或把槽位名映射到材料名或 `None` 的映射表。`simulate_deposits` 为常规槽位传入器件材料名，为 `direct_edep: true` 的槽位传入 `None`。材料名须存在于 `PAIR_ENERGY_EV`，且 `fano=True` 时须存在于 `FANO_FACTOR`，否则抛出 `ValueError`。为 `None` 的沉积步保留能量（MeV），写出 `pairs = 0.0`，跳过 Fano 抽样。全部沉积步都为 `None` 时直接返回零对数列表。插入直接沉积步后，常规沉积步的抽样顺序和数值保持一致。

   当作业已播种（`slice_seed` 非 `None`）时，写入 `Deposits.seed = slice_seed` 与每个记录事例的 63 位正整数 `event.event_seed = event_seed(slice_seed, event.event)`；`ionized_pairs` 经 `numpy.random.SeedSequence` 透明派生 `subprocess_seed(event_seed, "ionization")` 构造独立 64 位 `numpy.random.Generator`（不传 `seed` 时自动取 `current_seed()` 按同一公式派生，未播种时回退 `stream(f"ionization/{event.event}")`；`fano=False` 时不触碰任何生成器）。因为 Geant4 初级粒子产生（含核素源 GPS）、输运（`CLHEP::MixMaxRng`）、衰变锥角、toy MIP 与 Fano 电离均按该事例的 `event_seed` 独立播种，任一事例的完整沉积都不受其他事例或记录筛选影响：既可给定作业种子与 `start_event=k, generated=1` 跳过前 $k$ 个事例直接从原始事例号 $k$ 开始运行，也可不调用 `seed_generators` 直接将 `deposit.h5` 的明文 `event_seed` 传给 `simulate_deposits(..., g4_seed=0, events=None, generated=1, generated_limit=1, start_event=k, event_seed=ev_seed)` 或 `ionized_pairs(event, material, fano=True, seed=ev_seed)` 逐位重放。

`write_simulated_deposits` 与 `simulate_deposits` 接收同样的 `devices`、`source`、`g4setup`、`events`、`g4_seed`、`windows`、`require`、`coincidence_window_ns`、`generated_limit`、`observers`、`start_event`、`event_seed` 等参数，调用 `simulate_deposits` 后用 `write_deposits` 写文件，返回记录事例数。

GDML 导入模式按 `material` 为 `"Si"`（`G4_Si`）和 `"SiC"`（Si、C 原子数各半，$3.211\ \text{g/cm}^3$）建器件逻辑体 `"Device"`。

### 出射分布的生成

本节是规划中的路径，现行代码尚未实现。带 `collimator` 的核素衰变源按块生成并缓存出射分布资产，不带 `collimator` 的源与 `beam` 源不生成出射分布：

1. **节点身份与存放位置**：出射分布存放在 `./<源名>/emission/<节点号>/emission.h5` 与 `node.json`。节点号由源组件的全部键、世界材料 `world`、随机种子 `seed` 与块号 `block`（`0, 1, ...`）共同计算；世界材料不同（例如真空与空气）会落到不同节点。
2. **准直孔几何与发射限制**：在 Geant4 中将准直孔建在 $z \in [-L, 0]$（外截面边长 `outer_side`、材料 `material`、中心圆柱孔半径 `radius`），出口面中心位于 $(0, 0, 0)$。对发射点在入口圆盘（$z = -L$，半径 `par_radius`）与方向上的可行集 $\{\ell(\mathbf{r}_0, \hat{\mathbf{d}}) \le R_{\text{CSDA}}(E_{\max})\}$（$E_{\max}$ 取源中各核素 $\beta$ 谱端点能量中最大的一个）数值积分得 `generated_fraction`（式 (21)），核素仅在该可行方向集合内发射。
3. **射程截断与出口记录**：电子在准直孔材料中满足式 (23) 时立即终止径迹并将能量就地沉积，产生的轫致辐射光子不受影响、照常输运。所有穿过出口面 $z = 0$（横贯整个世界）的非中微子粒子记录其种类（PDG 编码）、$(x, y)$、$(dx, dy, dz)$、动能 `ekin` 与全局时间 `t` 后终止。每块实际送进 Geant4 的衰变数（落在被发射方向内的那些）固定为 `EMISSION_BLOCK_DECAYS = 1_000_000`，对应的全空间衰变数 `decays = EMISSION_BLOCK_DECAYS / generated_fraction` 记为属性 `decays`，穿过出口面的衰变数记为属性 `emitted`。
4. **第 0 块的源自身检验**：生成 `block = 0` 时另以该源自身跑一次对照模拟，把发射方向限制放宽到整个前半球（$\hat{\mathbf{d}}\cdot\hat{\mathbf{z}} > 0$，射程截断照常），比较两次的出射概率与出射电子动能谱，并将两边的衰变数、出射数、出射概率之比及其统计误差写入该块 `node.json` 的 `emission_check` 键。该对照仅使用源自身，不涉及任何实验。

### 从出射分布接着发

本节是规划中的路径，现行代码尚未实现。下游实验的 `deposit` 运行使用带 `collimator` 的放射源时，不重新模拟准直孔内的衰变与散射，而是按块依次取用 `emission.h5`：

1. **逐衰变重放**：`emission.h5` 中每一条记录是穿过出口面的一次衰变，下游运行时每个 Geant4 事例对应该次衰变，从出口面 $(x, y, 0)$ 沿 $(dx, dy, dz)$ 以动能 `ekin` 和起始时刻 `t` 同时发射该次衰变记录的全部 `count` 个粒子；一块用完后取下一块（`block = 0, 1, ...`）。
2. **计数与出射概率（待实现）**：在出射分布路径实现后，带 `collimator` 源的 `deposit.h5` 将以 `generated_events` 记从出射分布发出的衰变数，并以 `emission_probability` 记出射概率 $\varepsilon = \texttt{emitted} / \texttt{decays}$（式 (24)；用到多块时取所用各块的 `sum(emitted) / sum(decays)`），使 `recorded_events / generated_events * emission_probability` 等于每次衰变的记录事例数；届时 `generated_fraction` 只属于 `emission.h5`。现行实现尚未接入出射分布，`deposit.h5` 统一写入 `generated_fraction`（见下文“`deposit.h5` 文件格式”）。
3. **跨实验与跨扫描点的相关性**：不同实验、不同扫描点在源和种子相同时共用同一批出射粒子。比较这些实验或扫描点时，上游准直孔出射分布的统计涨落彼此相消，因此这些结果在统计上彼此不独立。
4. **无准直孔源与束流源**：没有 `collimator` 的放射源与 `beam` 源不生成出射分布，每个事例直接发射；现行 `deposit.h5` 对束流、toy MIP 与无锥源写入 `generated_fraction = 1.0`（带 `par_cone` 的核素源写入 $(1 - \cos(\texttt{par\_cone})) / 2$）。

### 能损线切成沉积步

**Geant4**：步长由 Geant4 决定，器件内不超过 `maxstep`（式 (3)）。`GeneralSteppingAction` 对前点逻辑体名为槽位名（单器件为 `"Device"`）且沉积能量不恰为 $0$ 的每一步调用 `RecordDevice`（恰为零的步不产生载流子对，写出时本就略去，不再记录；NaN 仍记下，由写出时连同其事例一并拒绝；观察者的 `step` 照常收到每一步）：按逻辑体名分开记录，累加 $E_{\text{tot}}$，记下步中点 $\frac{1}{2}(\mathbf{r}^{\text{pre}} + \mathbf{r}^{\text{post}}) \times 1000$（Geant4 的 $\text{mm}$ 换成 $\mu\text{m}$）、前点 $\mathbf{r}^{\text{pre}} \times 1000$（写作 `x_start` 等）、沉积能量（$\text{MeV}$）、前点的全局时间（$\text{s}$），以及当前步的轨迹标识（`track_id`、`parent_id` 与粒子 PDG 编码 `pdg`）。

**toy MIP**（`mip_deposits`）：

1. 源含 `_SOURCE_KEYS`（`name`、`kind`、`description`、`start`、`end`、`position_range_um`、`direction_sigma_mrad`、`packets`、`landau_sampling`）以外的键时抛 `ValueError`；缺 `landau_sampling` 时抛 `ValueError`；`packets` 不是正整数（布尔、`None`、字符串、小数或小于 `1` 的整数）时抛 `ValueError`；材料不在 `PAIRS_PER_UM` 中时抛 `ValueError`。只有一个槽位且未显式给出源的 `at`/`towards` 时，`rotation_x` 或 `rotation_y` 非零会引发 `ValueError`；这时可以用 Geant4、显式给出 `at` 与 `towards` 改走下述世界射线分支，或将槽位倾角归零后在器件坐标中用 `start`、`end` 设置倾斜径迹。
2. 由 `generation(events, generated, generated_limit, recorded)` 给出偏移 $0, 1, \dots$，加上 `start_event`（缺省 `0`）作为事例号：按生成数运行时共 `generated` 个；按记录数运行时生成到记录数等于 `events` 为止，生成数达到 `generated_limit` 仍不够时抛 `RuntimeError`。当给定单事例 `event_seed`（须配 `generated=1, events=None`）或给定 `seed`（或 `current_seed()` 非 `None`）时，每个事例 `number` 使用 `ev_seed = event_seed` 或 `event_seed(slice_seed, number)`（63 位正整数）并经 `generator_for_seed(subprocess_seed(ev_seed, "toy_mip"))` 构造独立 64 位生成器抽样（记入 `record.event_seed`，给定作业种子时并记入 `Deposits.seed`），因此增删或过滤其他事例、或以 `start_event=k` / `event_seed=ev_seed` 单事例重放均保持留存事例的径迹与 Landau 能损逐位不变；未播种时全部抽样共用 `stream("toy_mip")`。
3. 每个事例的径迹端点（`_track_ends`）：起点缺省 $(l_x/2, l_y/2, 0)$，终点缺省 $(l_x/2, l_y/2, l_z)$。有 `position_range_um` 时依次抽 $x_s \sim U(x_{\text{lo}}, x_{\text{hi}})$、$y_s \sim U(y_{\text{lo}}, y_{\text{hi}})$（`"x"`、`"y"` 两项都要给）。有 `direction_sigma_mrad` 时，对 `"x"`、`"y"` 中 $\sigma > 0$ 的分量抽斜率 $k_u \sim \mathcal{N}(0, (10^{-3}\sigma_u)^2)$。抽过起点或斜率时，终点横坐标改为 $u_e = u_s + k_u (z_e - z_s)$。
4. 只有径迹在有源盒 $[0, l_x] \times [0, l_y] \times [0, l_z]$ 内的一段沉积：按 slab 法把起点到终点的线段裁到盒内，裁后的两端作新的 $\mathbf{r}_s$、$\mathbf{r}_e$；盒内没有长度时这条径迹没有段，按第 5 步不记录。段数 $n$：给了 `packets` 时取该正整数，否则 $n = \lceil L / \texttt{maxstep} \rceil$，$L$ 为裁后两端的距离（$\mu\text{m}$）。每段长度 $\Delta l = L/n$，按式 (5) 依次抽各段能量。
5. 事例总能量 $\sum_k E_k$ 不大于 `0` 或不在 `windows["Device"]` 内时不记录。toy MIP 保留能量为 $0$ 的段。
6. 第 $k$ 段（$k = 0, \dots, n-1$）的位置取段中点 $\mathbf{r}_s + \frac{k + 0.5}{n}(\mathbf{r}_e - \mathbf{r}_s)$，起点 $\mathbf{r}_s + \frac{k}{n}(\mathbf{r}_e - \mathbf{r}_s)$，时刻 $0.0\ \text{s}$，探测器名 `"Device"`。
7. 返回 `Deposits(generated_events = 本次生成的总事例数, ...)`。

多槽位装置或显式给出了源的 `at`/`towards` 时，径迹在 Geant4 世界坐标中沿源射线生成，并与各槽位求交。第 3 至 6 步采用以下做法。

- 源含 `start`、`end`、`position_range_um` 时抛 `ValueError`（该分支径迹从装置的源出发）。
- 起点 $\mathbf{r}_s$ 取源的 `at`（未给时为世界原点 $(0, 0, 0)$），基准方向 $\hat{\mathbf{e}}_3$ 从 `at` 指向 `towards`（未给时为 $+z$）；有 `direction_sigma_mrad` 时按第 3 步在源的局部横向基 $(\hat{\mathbf{e}}_1, \hat{\mathbf{e}}_2)$ 上抽斜率，方向向量为 $\mathbf{v} = \hat{\mathbf{e}}_3 + k_x \hat{\mathbf{e}}_1 + k_y \hat{\mathbf{e}}_2$（默认轴下为 $(k_x, k_y, 1)$）。
- 对每个槽位，按式 (18) 的逆变换将射线起点和方向转换为器件坐标，再用三个轴向区间裁切 $s \ge 0$ 的射线 $\mathbf{r}(s) = \mathbf{r}_s + s\mathbf{v}$，得到它在有源盒 $[0,l_x] \times [0,l_y] \times [0,l_z]$ 中的一段。方向在某轴上的分量绝对值不超过方向向量模长的 $10^{-12}$ 时，按平行于该轴对应的盒面处理。射线错过有源盒、平行且位于盒外，或相交长度不超过 $10^{-12}\ \mu\text{m}$ 时，该槽位没有沉积。其余情况按盒内长度 $L$ 分段，沿入口到出口计算各段中点和起点。沉积的探测器名为槽位名，时刻为 $0.0\ \text{s}$。
- 第 5 步按式 (19)–(20) 对各槽位能量窗 `windows`、`require` 与 `coincidence_window_ns` 判选记录（所有命中槽位时刻均为 $0.0\ \text{s}$）；保留所有槽位的段并按 `devices` 的顺序首尾相接。

### 激光载流子群

`LaserInjection(my_d, laser_dic, name)` 读入激光键（见“接口”），`name` 是激光的组件名。未给 `alpha` 时：器件材料为 `"SiC"` 时按式 (7a)、(7b) 以器件的 `temperature` 计算，$\hbar\omega > 3.8\ \text{eV}$ 时抛 `ValueError`；其他材料按式 (7) 查表，组件里没有 `laser/absorption/<material>.txt` 时抛 `ValueError`，$10^3\lambda$ 小于表的最短波长时抛 `ValueError`，大于最长波长时 $\alpha = 0$。

当 `pulse_energy`、`alpha`、`beta_2` 中的任一值为负数，或 `temporal_FWHM` 不大于零时，`LaserInjection` 抛出带键名的 `ValueError`。这四项接受有限实数，拒绝布尔值、转换为浮点数时溢出的值，以及转换后变为零的非零值。正能量脉冲至少需要一种有效吸收。SPA 要求 `alpha > 0`，TPA 要求 `alpha` 和 `beta_2` 至少有一项大于零。正能量脉冲遇到完全透明的介质时抛出 `ValueError`，信息中包含激光名、波长和材料。

`LaserInjection` 在 `alpha > 0` 时以 $k = 2$、展宽 $\tau$ 加入 SPA 群，并在 `tech == "TPA"` 且 `beta_2 > 0` 时以 $k = 4$、展宽 $\tau/\sqrt{2}$ 加入 TPA 群。`tech` 只接受 `"SPA"` 和 `"TPA"`，其余值抛出 `NameError(tech)`。每次加群（`_add_groups`）的步骤如下。

1. **光路坐标**（`_beam_frame`）：`"top"` 从 $z = 0$ 沿 $+z$，光路长 $l_z$，焦点 $s_f = f_z l_z$，横向坐标 $(u, v) = (x, y)$，中心 $(f_x l_x, f_y l_y)$；`"bottom"` 从 $z = l_z$ 沿 $-z$，光路长 $l_z$，$s_f = l_z - f_z l_z$，$z = l_z - s$；`"edge"` 从 $x = 0$ 沿 $+x$，光路长 $l_x$，$s_f = f_x l_x$，$(u, v) = (y, z)$，中心 $(f_y l_y, f_z l_z)$。其中 $f_x, f_y, f_z$ 为 `fx_rel`、`fy_rel`、`fz_rel`。其他 `direction` 抛 `NameError(direction)`。
2. **光路采样**：最细尺度 $d = \min\bigl(L_{\text{beam}},\ z_R,\ 10^{6}/\alpha\bigr)$（$\alpha = 0$ 时第三项取 $L_{\text{beam}}$），在 $[0, L_{\text{beam}}]$ 上取 $\lceil 50 L_{\text{beam}}/d \rceil + 1$ 个等距点，按式 (10) 或 (11) 求 $dN/ds$，用梯形法累积得 $M(s)$（乘 $10^{-6}$ 换成每 $\mu\text{m}$），总对数 $N_{\text{tot}} = M(L_{\text{beam}})$。
3. **分群**：横截面分 $4$ 环 $\times$ $8$ 扇区，光路分 $n_s = \bigl\lceil \max(N_{\text{tot}}/\texttt{pairs\_per\_group},\ \texttt{groups}) / 32 \bigr\rceil$ 段。第 $i$ 段的位置 $s_i$ 由 $M(s_i) = \frac{i + 0.5}{n_s} N_{\text{tot}}$ 反插值得到；第 $j$ 环的相对半径 $\rho_j = \sqrt{-\ln\bigl(1 - \frac{j + 0.5}{4}\bigr)/k}$；第 $m$ 扇区的方位角 $\varphi_m = \frac{m + 0.5}{8}\,2\pi$。群位于 $r = \rho_j\,w(s_i)$，$u = u_c + r\cos\varphi_m$，$v = v_c + r\sin\varphi_m$。每个群等分对数 $N_{\text{tot}}/(32 n_s)$。
4. **去掉器件外的群**：只保留 $0 \le u \le$ 横向尺寸、$0 \le v \le$ 横向尺寸的群。近似：器件外的光不穿过器件（代码注释），去掉的群所带的对数随之舍去。
5. 每个群记下位置与时刻 `central_time`（写入 `track_position`）、对数（`ionized_pairs`）、时间展宽（`time_FWHM`）。

`LaserInjection.deposits()` 返回一次脉冲的 `Deposits`。`laser_deposits(my_d, laser_dic, name, *, describe=False, plot_path=None)` 构造激光后调用该方法；`describe` 为真时打印激光名、入射方向、波长和焦点位置，`plot_path` 不为 `None` 且有沉积事例时绘制 `draw_nocarrier3D` 与 `draw_nocarrier2D`。`write_deposits` 将结果写入 `deposit.h5`，其中 `generated_events = 1`。有沉积时，唯一的事例号是 `0`，探测器名为 `"Device"`。每个群记录 `x`、`y`、`z`（µm，起点等于位置）、`t = central_time`（s）、`t_fwhm`（s，SPA 为 $\tau$，TPA 为 $\tau/\sqrt{2}$）、期望对数 `pairs`，以及 `e = pairs * pair_energy_ev * 1e-6`（MeV，`pair_energy_ev` 为材料的成对能量，单位 eV）。

负对数或非有限对数会抛出 `ValueError`。对数为零的群不写入文件。合法的零能量脉冲（含透明介质中的零能量脉冲）或没有群留在器件内的脉冲，写出的文件 `recorded_events = 0`，没有事例行。

### 文件的写出与读入

`write_deposits(path, deposits)` 先检查，后写文件（下列第 2、3 条对单个事例的检查即 `check_event(record)`，`write_induced_currents` 也用它检查直接传入的事例）：

1. 某可选列（`x_start`、`y_start`、`z_start`、`t_fwhm`、`track_id`、`parent_id`、`pdg`）或 `event_seed` 有的事例有、有的事例没有时抛 `ValueError`（`some events have <name> and some do not`）。给出的 `deposits.seed` 或 `event_seed` 均须为不超过 `2**63 - 1` 的正整数；整数可选列 `track_id`、`parent_id`、`pdg` 均须为有符号 `int64` 范围内的非布尔整数（类型错误抛 `ValueError`，越界抛 `ValueError` 或 `OverflowError`，均在覆盖文件前检查）；非空事例列表下，若给出了 `deposits.seed` 则所有事例必须都给出 `event_seed`（独立明文事例种子重放允许 `deposits.seed` 为 `None` 而所有事例均带 `event_seed`，此时不写文件 `seed` 属性、仅写 `event_seed` 数据集），否则抛 `ValueError`；多探测器用 `joined` 合并同一事例时，若不同探测器的 `event_seed` 不一致或可选列有无不一致亦抛 `ValueError`。所有事例都有的可选列与 `event_seed` 才写出。读取时，已有的轨迹列形状须为 `(sum(count),)`，否则抛 `ValueError`；旧文件缺少轨迹列时相应字段为 `None`。`deposits_of_steps` 在筛选零能量步之前检查各轨迹列的长度及非布尔整数类型。
2. 某事例的 `pairs` 为 `None` 时抛 `ValueError`（只写电离已抽样的沉积）。
3. 某事例的 `detector`、`x`、`y`、`z`、`t`、`e`、`pairs` 或要写的可选列的长度不等于沉积步数时抛 `ValueError`；`x`、`y`、`z`、`t`、`e`、`pairs` 含非有限值（`NaN`、`inf`、`-inf`）时抛 `ValueError`（`non-finite values in <列名>`），`pairs` 含负值时抛 `ValueError`（`negative pairs`）；这六列的每个值须为单个非布尔整数或浮点数，`detector` 的每个值须为可按 UTF-8 编码且不含 `\x00` 的字符串，要写的 `x_start`、`y_start`、`z_start`、`t_fwhm` 的每个值须为单个非布尔整数或浮点数（嵌套列表等多值元素、`np.timedelta64`、`np.datetime64` 与超出 `float64` 范围的数如 `10**330` 均抛 `ValueError`；NumPy 把时间差算作整数，也不当作整数列与 `track_id`、`parent_id`、`pdg` 接受），事例号 `event` 须为 `int64` 范围内的单个非布尔整数，保证写出的每列都是形状 `(sum(count),)` 的一维数据集。
4. 检查都通过、各数值列转换为 `float64` 后，在 `path` 同目录的临时文件夹里以 `"w"` 写出属性和数据集，关闭后用 `os.replace` 整体替换旧文件；各事例的沉积步首尾相接，由 `count` 切分。检查失败或写出途中失败时文件逐字节保持原样，临时文件夹随即删除。

`read_deposits(path)` 按 `count` 把各列切回事例，可选列存在才读，返回 `Deposits`。切分前检查：`count` 须为与一维 `event` 等长的一维非负整数列（二维、标量、布尔、浮点或负值均抛 `ValueError`：`count must hold one nonnegative integer for each event`；`event` 与 `count` 的维数、形状和整数类型在取值前按数据集本身检查，标量变长整数数据集即使取值后像一维整数列也被拒绝），`sum(count)` 按 Python 整数求和，不因 `int64` 溢出回绕；`detector`、`x`、`y`、`z`、`t`、`e`、`pairs` 与已有的可选列形状须为 `(sum(count),)`（否则抛 `ValueError`：`<列名> shape does not match total step count <n>`）；`x`、`y`、`z`、`t`、`e`、`pairs` 须为取值前就是一维、元素为单个整数或浮点数的数据集（布尔、复数、字符串、变长或每元素为定长数组的数据集均抛 `ValueError`：`<列名> must hold real numbers`）；已有的可选列同样在取值前按数据集本身检查：`x_start`、`y_start`、`z_start`、`t_fwhm` 须为一维且元素为单个整数或浮点数（否则抛 `<列名> must hold real numbers`），`track_id`、`parent_id`、`pdg` 须为一维且元素为单个整数（否则抛 `<列名> must hold integers`），`event_seed` 须与 `event` 同形且为整数（否则抛 `event_seed must hold one integer for each event`）；必需列须全为有限值、`pairs` 不为负（否则抛 `ValueError`）。被截短或含 `NaN` 坐标的文件因此在漂移前报错，不让部分沉积离开漂移而对数仍计入总数。

### 几何查看

[沉积环节](../stages/deposit.md)的 `raser deposit --draw [experiment] [--driver ...] [--seed ...]` 调用 `view_geometry(devices, source, g4setup, events, g4_seed, driver, output)`，只生成预览事例，不写沉积文件。`events` 取 `deposit.plots`，零时取 `1`。种子默认为 `1`。预览拒绝批处理、测试、试运行、作业数、内存和单作业选项。

默认驱动 `TSG_OFFSCREEN` 将图片写入 `<实验>/nodes/deposit_vis/<节点号>/plots/g4_geometry.png`。环节根据全部槽位器件、装置（含 GDML 摘要）、源、生成事例数、驱动、种子及切片名和版本计算指纹。`node.json` 记录的完整指纹一致、状态为 `done` 且图片非空时，程序直接复用图片。`TSG` 与 `TSG_FILE` 使用 Geant4 注册的 `TSG_OFFSCREEN` 输出 PNG，节点保留请求的驱动名。`TSG_QT_GLES` 和 `OGL` 使用 `output=None`，只打开窗口。常规 Geant4 作业在 `deposit.plots > 0` 时将记录事例的径迹写入 `<实验>/nodes/deposit/<节点号>/plots/g4_geometry.png`。

1. 记 `tsg` 为 `driver.upper()` 属于 `{"TSG", "TSG_FILE", "TSG_OFFSCREEN"}`。给了 `output` 而驱动既不是 TSG 也不以 `"OGL"` 开头时抛 `ValueError`。
2. 以 `generated = events`、无能量窗合成配置并转动。
3. 占用本进程唯一的一次 Geant4 运行（见“Geant4 分支”第 4 步；已被占用时抛 `RuntimeError`，不建会话）。驱动不在 `DAWNFILE`、`HEPREPFILE`、`K3DJUPYTER`、`MPLJUPYTER`、`TSG`、`TSG_FILE`、`TSG_OFFSCREEN`、`VRML2FILE` 中时，先建 `G4UIExecutive` 会话；再构建与“Geant4 分支”相同的几何和动作。
4. 打开驱动（`register_driver` 为 g4ppyy 补注册 `TSG_OFFSCREEN`、`TSG_QT_GLES`、`OGL`、`VRML2FILE`、`ATREE`）。TSG 且给了 `output` 时设 PNG 输出 `<output>.png`。程序为完整路径加上双引号，保留目录名里的空格。执行组件 `g4macro/init_vis.mac` 与 `g4macro/vis.mac`；宏不在组件路径中时抛 `FileNotFoundError`。宏之后，TSG 驱动按 `offscreen_focus_commands` 设白底与圆周分段（`lineSegmentsPerCircle 36`）；非 `gdml_import` 装置另确保 `world` 不可见、把 `layout` 的每个物体的每个 Geant4 体积设为线框（`/vis/geometry/set/forceWireframe <体积名> 0 true`；`ellipsoids` 物体的各壳 `<体积名>.shell<i>` 也逐个设）、设视角 $(70^\circ, 25^\circ)$，并按 `camera_focus` 的包围盒中心下发 `targetPoint`、按缩放下发 `zoomTo`（没有槽位与物体时只设白底、圆周分段与视角）；`gdml_import` 沿用 `vis.mac` 设的视角与全场景对焦。OGL 且给了 `output` 时设白底、矢量打印、`2000 × 2000`、文件名 `output`。
5. `BeamOn(events)`，然后刷新视图并导出图片。有会话时进入交互，关窗后返回。任一 Geant4 命令返回非零状态时抛 `RuntimeError`（`Geant4 refused the command ...`）。无论是否出错，建出的对象都按“Geant4 分支”第 9 步交给 Geant4；可视化管理器是进程共用的那一个，`view_geometry` 不交出它，它留给 `process.close()` 释放。

## 软件实现

### 各文件的分工

- `simulate_deposits.py`：环节入口 `simulate_deposits`、`write_simulated_deposits`，缺省装置 `DEVICE_ALONE`，配置合成 `g4_configuration`，源放置，世界大小 `world_half_side`，生成比例 `generated_fraction`（规划中另含出射概率 `emission_probability` 及出射分布资产的按块生成与读取，现行代码尚未实现），以及实验脚本入口的内置观察者 `WatchedEnergy`、`PrimaryStart`（命令行流程不调用，留作实验脚本通过 `observers=` 与测试直接使用）。
- `source_pose.py`：由 `g4setup.source` 装配粒子源字典的 `source_of`，源放置 `at`/`towards` 解析 `source_points` 及源局部坐标系 `axis_and_plane`。
- `along_beam.py`：解析 `g4setup` 的 `along_beam` 束线布局、槽位旋转/倾角、金属层与物体体积名。
- `recording.py`：解析 `require` 逻辑表达式与时间符合窗，提供槽位命中与事例记录判定（`parse_require`、`check_condition`、`slot_hits`、`is_recorded`、`event_recorded`、`RecordedSteps`）。
- `generation.py`：事例数检查 `asked`（要求 `events`、`generated`、`generated_limit` 为非布尔正整数，拒绝布尔、浮点数如 `2.5`/`2.0` 与字符串如 `"2"`）、生成循环 `generation` 与生成不足时的错误 `too_few`。
- `mip_track.py`：toy MIP 的径迹与分段 `mip_deposits`。
- `ionization.py`：`PAIR_ENERGY_EV`、`pair_energy_ev`、`FANO_FACTOR` 与 `ionized_pairs`。
- `deposits.py`：数据结构 `EventDeposits`、`Deposits`，以及 `deposits_of_steps`、`joined`、`write_deposits`、`read_deposits`，和按式 (19) 判断一个已记录事例是否命中某槽位的 `hits_slot(deposits, record, slot)`（能量窗取自 `Deposits.windows`）。
- `laser.py`：`absorption_coefficient`、`LaserInjection`（载流子群、`deposits()`、`timePulse`、两张群分布图）、`laser_deposits` 与 `gaussian_time_pulse`（按 `temporal_FWHM` 计算的归一化高斯时间脉冲，供 `LaserInjection.timePulse` 使用）。
- `view_geometry.py`：`view_geometry`。
- `vis_focus.py`：离屏视图的白底、视角、圆周分段、装置包围盒 `apparatus_bounds`、可见场景包围球半径 `scene_radius_um`、对焦与缩放 `camera_focus`、命令列表 `offscreen_focus_commands`、物体体积名 `object_volume_name`/`object_volume_names`（链上用 `geant4_volumes` 取「体积名→归属」表，`object_volume_names` 命令行流程不调用，供只取「物体名→逻辑体积名」字典的脚本与测试直接使用）与世界半边长 `world_half_side_for_vis`。
- `geant4/interaction.py`：`GeneralG4Interaction`，一次 Geant4 运行的建立、运行、记录与释放。
- `geant4/detector_construction.py`、`geant4/g4_gdml_import.py`：几何与材料；后者导入外部 GDML，GDML 文件名经组件加载器在 `components/g4setup/` 下找。
- `geant4/action_initialization.py`、`primary_generator_action.py`、`nuclide_source.py`、`event_action.py`、`stepping_action.py`、`run_action.py`：Geant4 用户动作，分别负责组装、束流发射、核素与衰变产物、事例记录、步记录和运行设置。
- `geant4/drivers.py`：为 g4ppyy 注册可视化驱动。`geant4/g4ppyy_runtime.py`：先导入 h5py 再导入 g4ppyy（CVMFS 上的 Geant4 会把 LCG 的 HDF5 带进进程，之后才导入的 h5py 把 HDF5 调用接到它上面，报 `ValueError: Not a datatype`），`claim_run()` 占用本进程唯一的一次 Geant4 运行，再次调用或在管理器释放之后调用抛 `RuntimeError`；`process.close()` 时先释放可视化管理器（g4ppyy 登记在它上面的图形系统由它删除）再释放运行管理器；`hand_to_geant4(value)` 把 `value` 里 Python 持有的 Geant4 对象交给 Geant4 删除，字典、列表、元组、集合任意嵌套都逐个交出。

### 核心数据结构

- `EventDeposits`：一个事例的沉积。`event`（事例号）；每步一项的列表 `detector`（探测器名）、`x`、`y`、`z`（器件坐标中的步中点，$\mu\text{m}$）、`t`（$\text{s}$）、`e`（$\text{MeV}$）；`pairs`（对，电离抽样前为 `None`）；`x_start`、`y_start`、`z_start`（步起点，$\mu\text{m}$，未知时为 `None`）；`t_fwhm`（产生时刻围绕 `t` 的高斯展宽 FWHM，$\text{s}$，`None` 表示都在 `t` 产生）；`event_seed`（事例种子，未播种时为 `None`）；`track_id`、`parent_id`、`pdg`（Geant4 步的轨迹号、父轨迹号与粒子 PDG 编码，无轨迹元数据如 `toy_mip` 与激光时为 `None`）。
- `Deposits`：一个作业的沉积。`generated_events`（源发出的全部生成事例数）、`windows`（槽位名到 `(edep_min, edep_max)` 的字典，$\text{MeV}$，各侧可为 `None`）、`require`（槽位逻辑式字符串）、`coincidence_window_ns`（时间窗，$\text{ns}$，可为 `None`）、`events`（`EventDeposits` 列表）、`generated_fraction`（缺省 `1.0`，源发射中本次生成的部分比例）、`seed`（作业明文正整数种子，未播种或独立明文事例种子重放时为 `None`）、`dropped_primaries`（全部观察者 `primary` 方法一共减掉的初级粒子数，无观察者时为 `0`）、`vetoed_events`（满足记录条件后被观察者 `event` 方法返回 `False` 否决的事例数，无观察者时为 `0`）。
- `LaserInjection`：`track_position`（每群 `[x, y, z, t]`，$\mu\text{m}$、$\text{s}$）、`ionized_pairs`（每群对数）、`time_FWHM`（每群时间展宽，$\text{s}$），以及 `temporal_FWHM`、`timePulse` 等供电流卷积使用的属性。

## 接口

使用者能设的是下表中器件文件、装置脚本、放射源和束流文件、激光文件里的键；页内其余参数写死在代码里。事例数、能量窗、`deposit.fano` 与绘图事例数 `deposit.plots` 是 `deposit` 段的设置，见 [能量沉积环节](../stages/deposit.md)。

### 器件文件读取的键

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `l_x`, `l_y`, `l_z` | 无（必选） | $\mu\text{m}$ | 器件有源层尺寸，见 [器件模型](device.md) |
| `material` | 无（必选） | 无 | 只取 `"Si"`、`"SiC"`、`"Diamond"`（有电离能和 Fano 因子的三种）；决定 Geant4 材料、电离能与 Fano 因子；toy MIP 只支持 `"Si"`、`"SiC"` |
| `direct_edep` | 省略时按材料计算对数 | 无 | 写为 `true` 时保留每步能量，写出零对数，跳过 Fano 抽样 |
| `temperature` | 无（`"SiC"` 器件的激光未给 `alpha` 时必选） | $\text{K}$ | 式 (7b) 的 $T$ |

器件几何按深度分层，灵敏层以外的各层（衬底等）见 [探测器组件](../components/device.md)；Geant4 按器件几何建出全部层，只记录灵敏层里的沉积。

### 装置

装置是 `components/g4setup/` 下 `<名称>.py` 脚本里的字典 `G4SETUP`，未给装置时用 `DEVICE_ALONE`（除 `name`、`description` 外与 `device_alone.py` 相同）。

#### `G4SETUP` 顶层键

| 键 | 默认值（`DEVICE_ALONE`） | 单位 | 含义 |
| --- | --- | --- | --- |
| `name`, `description` | 无（可选） | 无 | 装置名与说明；`name` 只出现在报错信息里 |
| `geant4_model` | `"device"` | 无 | Geant4 源必填；取 `"gdml_import"` 时导入外部 GDML，其他取值只作标识 |
| `world` | `"G4_Galactic"` | 无 | Geant4 源必填；世界体的 NIST 材料名 |
| `maxstep` | `2` | $\mu\text{m}$ | 必填；器件内 Geant4 的最大步长，也是 toy MIP 未给 `packets` 时的分段长度上限 |
| `source` | `{"name": "decay/Sr90"}` | µm | `name` 指定源组件。`at` 和 `towards` 同时给出，表示世界坐标中两个不同的有限三维点，单位 µm。省略两点时，源从原点沿 `along_beam` 的 +z 轴发射。GDML 要求两点。`source.angle` 已移除。原零角删掉该键，斜入射用两点指定。其余键覆盖源组件。 |
| `materials` | `{}` | 密度为 $\text{g/cm}^3$ | 可选；自定义材料字典，材料名映射为 `{"density": <g/cm3>, "elements": {<元素符号>: <原子数份额>, ...}}`；与以 `"G4_"` 开头的 Geant4 NIST 材料名一样只用于 `objects` 的 `material` |
| `objects` | `{}` | $\mu\text{m}$ | Geant4 源必填；周边物体字典，按物体名给出形状（`"box"` 或 `"tube"`）、尺寸、材料与可选 `colour`，不写位置，在 `along_beam` 中放置 |
| `along_beam` | `["source", {"gap": 17000}, {"slot": "Device"}]` | 无 | 必填（`gdml_import` 除外）；从 `"source"` 开始沿 $+z$ 指向下游的一列，按式 (17)–(18) 放置器件槽位与周边物体，见下表 |
| `slots` | `{}` | 同槽位的键 | 可省略或设为 `None`。给出其他值时，须使用以槽位名为键的映射来覆盖 `along_beam` 中的槽位参数 |

世界原点和 +z 轴固定 `along_beam` 的位置。源放置独立于该几何。式 (17)–(18) 给出敏感体和金属层在装置中的位置。

#### `along_beam` 的各项

`along_beam` 是从 `"source"` 出发、沿 $+z$ 依次排列的列表，各项的种类与键如下表。槽位名同时是有源层 Geant4 逻辑体名（灵敏层以外的各层各建一个逻辑体，其中的沉积不记录）和沉积文件的探测器名，只用 `[A-Za-z0-9_-]` 中的字符，不能与 `objects` 里的名字或 [能量沉积环节](../stages/deposit.md) 的配置键重名（槽位名会出现在 `deposit.<槽位>.<键>` 这样的地址里）；只有一块器件的装置，槽位名写 `"Device"`。每个槽位放哪块器件不由装置给，由调用方的 `devices` 参数给，装置的槽位名与 `devices` 一一对上（见“`simulate_deposits` 的分支”）。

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

| 项的种类 | 键 | 缺省 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `"source"` | 无（字符串） | 无（首项必填） | 无 | 世界坐标原点处的零厚度标记。几何沿世界 +z 累加。 |
| `{"gap": d}` | `gap` | 无 | $\mu\text{m}$ | 间隔，沿 $z$ 占长度 $d \ge 0$；相邻两项之间省略 `gap` 时，两项的包围盒沿世界 $z$ 相接（零倾角的居中器件与相邻板可以表面贴合） |
| `"<物体名>"` 或 `{"object": "<物体名>", ...}` | `object`、`offset` | `offset` 缺省 `[0, 0]` | `offset` 为 $\mu\text{m}$ | `objects` 中的一个物体，沿 $z$ 占其厚度（`"box"` 取 `size[2]`，`"tube"` 取 `length`，`"ellipsoids"` 取最外层的 $2c$），横向中心位于 `offset`；简写为 `"<物体名>"` 时等同于 `offset = [0, 0]` |
| `{"slot": "<槽位名>", ...}` | `slot`、`facing`、`offset`、`rotation_x`、`rotation_y`、`rotation_z`、`colour` | `facing` 缺省 `"upstream"`，`offset` 缺省 `[0, 0]`，`rotation_x`、`rotation_y`、`rotation_z` 缺省 `0`，`colour` 缺省 `[1, 0.1, 0.8]` | `offset` 为 $\mu\text{m}$，三个转角为度 | 一块器件，沿 $z$ 占其几何全部层的盒子转动后的长度 $h$；`facing` 取 `"upstream"`（前表面朝源）或 `"downstream"`（绕 $y$ 轴翻转 $180^\circ$，前表面朝下游），`rotation_x`、`rotation_y` 为绝对值小于 `90` 的倾角，`rotation_z` 只取 `0`、`90`、`180`、`270`，按式 (17)–(18) 放置；`colour` 为可视化 RGB 颜色（`0` 至 `1`） |
| `[项, 项, ...]` | 列表中各项 | 无 | 无 | 并排放置的几项（只能是物体或槽位），起始世界 $z$（物体前端面或旋转后槽位包围盒的最小世界 $z$）对齐在同一个 $z$，沿 $z$ 占其中最厚一项的厚度，靠各自的 `offset` 横向错开 |

`along_beam` 第一项不是 `"source"`、`gap` 为负、物体名不在 `objects` 里、同一物体或槽位出现两次、`facing` 不是 `"upstream"`/`"downstream"`、`rotation_z` 是布尔值或取值不在 `{0, 90, 180, 270}`、`rotation_x` 或 `rotation_y` 的绝对值不小于 `90`、`slots` 覆盖块不合法、并排的几项横向重叠，以及槽位名与器件表对不上时，均抛 `ValueError`。

g4setup 里可以另给一个按槽位名的覆盖块 `"slots": {"<槽位名>": {<槽位的键>: <值>, ...}}`：读 `along_beam` 时，名为 `<槽位名>` 的槽位先用这里的键替换它在列里写的同名键。装置先把要改的槽位与键写进这一块，`--set`、`--scan` 就能按地址改到列表里的槽位。覆盖块里的键只能是上表槽位一行的键（不含 `slot`），名字必须是 `along_beam` 里的槽位。

#### `materials` 与 `objects` 键

下面给出一个同时包含自定义材料 `SiO2`、长方体铝片 `Al`、带贯穿圆孔的板 `pcb1` 与圆管 `pipe` 的 `G4SETUP` 示例：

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

`materials` 中的每种材料都指定 `density`，并从 `elements`、`mass_fractions` 和 `nist` 中选择一项。使用 `elements` 时，程序先将原子数份额除以最大份额，再按元素原子量换算为质量分数：

$$m_i = \frac{n_i A_i}{\sum_j n_j A_j} \tag{25}$$

其中：

- $n_i$：第 $i$ 种元素的原子数份额（无量纲，`elements` 字典的值）；
- $A_i$：第 $i$ 种元素的原子量（由 Geant4 按元素符号给出）；
- $m_i$：第 $i$ 种元素的质量份额（无量纲）。

程序将 `mass_fractions` 的数值直接传给 Geant4。省略 `I_eV` 时，Geant4 根据元素组成计算平均激发能，或在克隆时沿用 NIST 原材料的值。设置 `I_eV` 只修改新材料的平均激发能。Geant4 的进程级材料表持有新材料，删除 Python 代理后材料仍然有效。自定义名称与 NIST、内置器件材料或进程级材料表中的名称冲突时，程序抛出 `ValueError`。器件内置的 `SiC` 和 `Diamond` 可在多次构造间复用。

`objects` 里的 `material` 可以写 `materials` 中定义的名字，也可以直接写 Geant4 NIST 材料名（以 `"G4_"` 开头）；这两类名字只用于 `objects`，器件的 `material` 只取 `"Si"`、`"SiC"`、`"Diamond"`。`objects` 将物体名映射到形状、尺寸、材料与可选 `colour`；物体不写位置，位置由 `along_beam` 给出。`"box"` 沿 $z$ 占的厚度为 `size[2]`，`"tube"` 沿 $z$ 占的厚度为 `length`。

`"ellipsoids"` 的最外层沿 $x$、$y$、$z$ 的全宽依次为 $2a$、$2b$、$2c$。Geant4 将内层同心放置在上一层的逻辑体积中，各层材料填充到下一层的表面。程序对每层启用 `checkOverlaps`。内层体积使用 `<物体名>.shell1`、`<物体名>.shell2` 等名称，这些名称不能与装置中放置的物体或槽位重名。`ellipsoid_path_lengths` 返回从外到内的各层材料弦长，输入 $(x, y)$ 相对于椭球中心，输入和返回值都用 $\mu\text{m}$；该函数命令行流程不调用，留作库函数供体模或几何脚本与测试直接使用。

| 键 | 所属字典 / 适用形状 | 缺省 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `density` | `materials.<材料名>` | 无（必填） | $\text{g/cm}^3$ | 材料密度，须为正有限实数 |
| `elements` | `materials.<材料名>` | 无（三选一） | 无 | 元素符号到正有限原子数份额的字典 |
| `mass_fractions` | `materials.<材料名>` | 无（三选一） | 无 | 元素符号到正有限质量分数的字典，每项不超过 1，总和与 1 的绝对误差不超过 `1e-12` |
| `nist` | `materials.<材料名>` | 无（三选一） | 无 | 要克隆的 Geant4 NIST 材料名，新材料使用指定密度并保留原组成 |
| `I_eV` | `materials.<材料名>` | Geant4 默认值 | `eV` | 正有限平均激发能 |
| `shape` | `objects.<物体名>` | 无（必填） | 无 | `"box"`（长方体）、`"tube"`（轴沿 $z$ 的圆柱），或 `"ellipsoids"`（同心椭球壳层） |
| `material` | `objects.<物体名>`（`box`、`tube`） | 无（必填） | 无 | 材料名，取 `materials` 中定义的名字或以 `"G4_"` 开头的 Geant4 NIST 材料名 |
| `size` | `objects.<物体名>`（`"box"`） | 无（`"box"` 必填） | $\mu\text{m}$ | 长方体沿 $x$、$y$、$z$ 的全尺寸 `[x, y, z]`（沿 $z$ 厚度为 `size[2]`） |
| `hole` | `objects.<物体名>`（`"box"`） | 无（可选） | $\mu\text{m}$ | 沿 $z$ 贯穿整个厚度、在中心的圆孔半径（须大于 `0` 且小于盒子横向半尺寸 $\min(\texttt{size[0]}, \texttt{size[1]})/2$） |
| `outer_radius` | `objects.<物体名>`（`"tube"`） | 无（`"tube"` 必填） | $\mu\text{m}$ | 圆柱外半径（须为正数） |
| `length` | `objects.<物体名>`（`"tube"`） | 无（`"tube"` 必填） | $\mu\text{m}$ | 圆柱沿 $z$ 的长度（沿 $z$ 厚度为 `length`，须为正数） |
| `inner_radius` | `objects.<物体名>`（`"tube"`） | `0`（可选） | $\mu\text{m}$ | 圆柱内半径（缺省 `0` 为实心圆柱；大于 `0` 时为管子或圆环，须满足 $0 \le \texttt{inner\_radius} < \texttt{outer\_radius}$） |
| `shells` | `objects.<物体名>`（`"ellipsoids"`） | 无（必填） | 无 | 至少一层，按从外到内的顺序填写 |
| `semi_axes` | `shells` | 无（必填） | $\mu\text{m}$ | 沿 $x$、$y$、$z$ 的正有限半轴 `[a, b, c]`，对应直径须为有限值，半轴至少为 Geant4 表面容差的两倍，内层的每个半轴都须严格小于上一层 |
| `material` | `shells` | 无（必填） | 无 | 本层的自定义材料名或 Geant4 NIST 材料名 |
| `colour` | `objects.<物体名>` | 无（可选） | 无 | 可视化 RGB 颜色 `[r, g, b]` |

材料与物体校验不合法时均抛 `ValueError`：

- 元素符号 Geant4 不认识（`unknown Geant4 element '<符号>' in material '<名称>'`）；
- 密度、原子数份额、质量分数或 `I_eV` 非法，质量分数总和超出容差，或 `nist` 不在 Geant4 NIST 材料表中；
- `shape` 不在 `"box"`、`"tube"` 和 `"ellipsoids"` 中，或椭球壳层参数不满足半轴或包含关系要求；
- 缺少尺寸键或尺寸不是正有限数（`object '<名称>' is missing required key '<键>'`、`dimensions of object '<名称>' must be positive and finite`）；
- `hole` 不小于盒子横向半尺寸（`hole radius (<hole> um) of object '<名称>' must be less than half of x and y sizes`）；
- `inner_radius` 不小于 `outer_radius`（`inner_radius (<r_in> um) of object '<名称>' must be less than outer_radius (<r_out> um)`）；
- `material` 既不在 `materials` 里也不是 NIST 材料名（`unknown material '<材料>' for object '<名称>'`）。

#### `"gdml_import"` 附加键

`gdml.py` 负责查找文件、读取原始字节和计算 SHA-256。规划时，程序将 `gdml.sha256` 计入沉积节点指纹。执行时，`GDMLDetectorConstruction` 只读取一次原文件。文件不存在时抛出 `FileNotFoundError`，无法读取时抛出 `ValueError`。装置快照包含 `gdml.sha256` 时，程序在解析 XML 前核对摘要，若不一致则抛出 `ValueError` 并列出预期值和实际值。

XML 预检直接解析内存中的这份字节。程序通常将原字节写入临时文件供 `G4GDMLParser.Read` 读取，随后删除临时文件。当元素带命名空间前缀，或根元素包含绑定到 `http://www.w3.org/2001/XMLSchema-instance` 的相对 `noNamespaceSchemaLocation` 或 `schemaLocation` 路径时，程序从已解析的 XML 树写出 UTF-8 临时副本。相对 schema 路径按原文件所在目录解析为绝对 `file://` URI，保留非 ASCII 字符，对空格等 ASCII 特殊字符进行百分号编码；命名空间元素改用默认命名空间。程序不修改原文件和 `gdml.sha256` 摘要，两种路径都不会再次打开原文件。

RASER 按 XML 元素读取 `<setup>` 下的 `<world ref="…"/>` 和 `<structure>` 下的 `<volume>` 名称，识别无命名空间、默认命名空间或前缀命名空间中的元素。带前缀的 GDML 元素通过改用默认命名空间的临时副本交给 Geant4。文件只有一个 `<setup>` 时采用该项，多项时采用名为 `Default` 的一项。缺少所选 setup、世界引用或世界逻辑体时抛 `ValueError`。注释和材料引用不参与选择。

当所选世界体名为 `RASER_GDML_WRAPPER_WORLD` 时，该体直接作为 Geant4 世界，大小、材料与几何体放置由 GDML 提供，配置使用 `gdml.file`、`gdml.validate` 与 `visualization`。其他文件在 RASER 建立的世界中按下表放置导入的逻辑体。

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `world_half_size_um` | 由 `gdml_world_half_side` 计算 | $\mu\text{m}$ | 覆盖世界立方体的半边长，须为正的有限数值 |
| `gdml.file` | 无（必填） | 无 | GDML 文件名或路径；只写文件名（如 `pcb_readout.gdml`）时经组件加载器在项目或包内的 `components/g4setup/` 下按组件搜索顺序找，写绝对路径或含 `/` 的路径则按路径用，其中相对路径（如 `geom/pcb.gdml`）经 `config_path` 在实验运行时相对实验目录、在实验之外相对当前目录；为空抛 `ValueError`，找不到抛 `FileNotFoundError` 并列出检查过的路径 |
| `gdml.top_volume` | `None` | 无 | 要放置的逻辑体名，省略时放置 GDML 的世界体。给出文件中不存在的逻辑体名时抛 `ValueError` |
| `gdml.validate` | `False` | 无 | 读取时是否校验 GDML schema。取值须为布尔、有限数或 `"true"`/`"false"`/`"yes"`/`"no"`/`"y"`/`"n"`/`"on"`/`"off"`/`"1"`/`"0"` 之一，否则抛 `ValueError`（`gdml.auto_center` 与 `visualization` 的开关同此） |
| `gdml.auto_center` | `True` | 无 | 开启时，导入体内容的包围盒中心经放置旋转后落在 `gdml.position_um`。Geant4 用 `BoundingLimits` 计算导入逻辑体按放置旋转和平移后的各直接子体的包围盒；无子体时使用该逻辑体自身的实体。RASER 在导入前用 Geant4 的单位表检查 `<position>` 的长度单位（例如 `cm`、`um`、`micrometer`，缺省为 `mm`），并检查换算后的坐标是否有限。坐标使用表达式时，可关闭此项并指定 `gdml.position_um` |
| `gdml.position_um` | `[0.0, 0.0, 0.0]` | $\mu\text{m}$ | 三个有限数值。开启 `gdml.auto_center` 时指定中心的位置，关闭时指定几何体的平移 |
| `gdml.rotation_xyz` | `[0.0, 0.0, 0.0]` | 度 | 依次绕 $x$、$y$、$z$ 轴的转角，须为三个有限数值。构造对象持有旋转矩阵 |
| `gdml.placement_name` | `"ImportedGDML"` | 无 | 导入几何体的物理体名 |
| `visualization` | `{}` | 无 | 可视化样式：`imported_visible`（`True`）、`imported_force_wireframe`（`True`）、`imported_force_solid`（与线框相反）、`imported_colour_rgba`（`[0.20, 0.85, 0.85, 1.00]`）、`device_visible`（`True`）、`hide_device`（`False`）、`device_force_wireframe`（`False`）、`device_force_solid`（与线框相反）、`device_colour_rgba`（`[1.00, 0.10, 0.10, 0.35]`） |

组件 `pcb_readout_gdml` 的 `gdml.file` 只写 `"pcb_readout.gdml"`。仓库不带 `pcb_readout.gdml`：使用它的实验自备这个文件，放进项目的 `components/g4setup/`，或在 `gdml.file` 写它的路径。

#### 库中装置

| 组件 | 位置 | 说明 |
| --- | --- | --- |
| `device_alone` | `raser/components/g4setup/` | 器件单独放在真空里，源到器件前表面 $17\ \text{mm}$ |
| `head_phantom` | `src/raser/components/g4setup/` | `G4_Galactic` 真空中的双层椭球头模、六个追踪器槽位和一个量能器槽位（见[能量沉积组件](../components/deposit.md)） |
| `pcb_readout_gdml` | `src/raser_bench/signal/components/g4setup/` | 导入 `pcb_readout.gdml` 的 PCB 读出板（见 [信号](../bench/signal.md)） |
| `time_resolution` | `src/raser_bench/timeres/components/g4setup/` | 沿束流排布铝片、参考硅器件与两块开孔 PCB 板（见 [时间分辨](../bench/timeres.md)） |
| `telescope` | `src/raser_bench/telescope/components/g4setup/` | 真空中沿束流排布的 8 个槽位，默认 3 + 2 + 3（见 [束流望远镜](../bench/telescope.md)） |

### 放射源和束流

#### 公共键

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `name` | 无（可选） | 无 | 源名称 |
| `kind` | 无（必填） | 无 | `"beam"`、`"decay_source"` 或 `"toy_mip"` |
| `description` | 无（可选） | 无 | 文字说明 |

源组件和各粒子只给发射参数。请在装置的 `source` 中给出世界坐标 `at` 与 `towards`。

#### `beam` 与 `decay_source` 键

`"beam"` 与 `"decay_source"` 走同一条 Geant4 分支；是否按核素衰变只看源里有没有 `nuclides`。

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `par_type` | 无（无 `nuclides` 时必填） | 无 | Geant4 粒子名（如 `"e-"`、`"proton"`、`"alpha"`），或等概率抽取的粒子名列表 |
| `par_energy` | 无（无 `nuclides` 时必填） | $\text{MeV}$ | 粒子动能，或与 `par_type` 等长的列表 |
| `par_randx`, `par_randy` | `0`, `0` | $\mu\text{m}$ | 发射方向向量（$\mathbf{r}_{\text{out}} - \mathbf{r}_{\text{in}}$）的 $x$、$y$ 分量上均匀随机偏移的半宽 |
| `par_num` | `1` | 无 | 未给出 `particles` 列表时，每个事例顺序发射的初级粒子数（须为正整数，拒绝布尔值、非整数与小于 `1` 的数；与 `particles` 或 `nuclides` 同时给出，或在 `particles` 子项中给出时抛 `ValueError`） |
| `particles` | 无（可选） | 无 | 每事例同时发射的粒子列表；每项可覆盖 `par_type`、`par_energy`、`par_randx`、`par_randy`，并用 `offset`（缺省 `[0, 0, 0]`，$\mu\text{m}$）平移发射点与瞄准点 |
| `nuclides` | 无（可选） | 无 | 静止核素 `[[Z, A], ...]`；给出时每事例等概率取一种衰变一次，发射的粒子由衰变给出 |
| `par_radius` | `0` | $\mu\text{m}$ | 核素所在圆盘的半径，圆盘垂直于发射轴；带 `collimator`（规划中，现行代码尚未实现）时位于准直孔入口面上、圆心在孔轴上 |
| `collimator` | 无（可选） | `length`、`radius`、`outer_side` 为 $\mu\text{m}$ | （规划中，现行代码尚未实现）准直孔字典 `{"material": <Geant4 NIST 材料名>, "length": <µm>, "radius": <孔半径 µm>, "outer_side": <外边长 µm>}`；出口中心在源坐标 $z = 0$，对应装置的 `source.at`，准直孔本体在 $z < 0$ 一侧；现行代码不含实体准直孔，省略此键时仅在未设 `par_cone` 时朝全空间 $4\pi$ 各向同性发射（设 `par_cone` 如现行 `decay/Sr90.json` 时将衰变直接产物限制在轴向锥内）；在规划方案中，省略 `collimator` 且不设发射锥时朝全空间各向同性发射 |
| `activity` | 无（可选） | $\text{Bq}$ | 每种核素每秒的衰变数；$^{90}\text{Sr}$ 与 $^{90}\text{Y}$ 处于长期平衡，两种核素各按该活度衰变 |

#### `toy_mip` 键

源里只能有下表的键和公共键。

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `landau_sampling` | 无（必填） | 无 | 为 `true` 时每段能量按式 (5) 的 Landau 分布抽样，为 `false` 时取平均能损 |
| `start` | `[l_x / 2, l_y / 2, 0.0]` | $\mu\text{m}$ | 径迹在器件坐标中的起点 |
| `end` | `[l_x / 2, l_y / 2, l_z]` | $\mu\text{m}$ | 径迹在器件坐标中的终点 |
| `position_range_um` | 无（可选） | $\mu\text{m}$ | 起点横坐标的均匀抽样范围 `{"x": [lo, hi], "y": [lo, hi]}`，两项都要给 |
| `direction_sigma_mrad` | 无（可选） | mrad | 斜率 $dx/dz$、$dy/dz$ 的高斯抽样标准差 `{"x": sigma_x, "y": sigma_y}`，两项都要给 |
| `packets` | $\lceil L / \texttt{maxstep} \rceil$ | 段 | 一条径迹切成的沉积段数；须为正整数，`bool`、`None`、字符串、小数或小于 `1` 的整数都抛 `ValueError` |

#### 库中放射源和束流

| 组件 | 类型 | 说明 |
| --- | --- | --- |
| `beam/electron`、`beam/muon`、`beam/pion`、`beam/proton` | `beam` | `e-`、`mu-`、`pi-`、`proton`，$1000\ \text{MeV}$ |
| `beam/proton_3GeV_spread` | `beam` | $3000\ \text{MeV}$ 质子，`par_randx = par_randy = 728.6` $\mu\text{m}$ |
| `beam/proton_field` | `beam` | `200 MeV` 质子，横向瞄准展宽半宽 `40498 × 161049 um`（`head_phantom`） |
| `beam/electron_5GeV_spread` | `beam` | `5000 MeV` 电子，横向瞄准展宽半宽 `390 × 390 um`（[`telescope`](../bench/telescope.md)） |
| `decay/Sr90` | `decay_source` | 核素 Sr-90 与 Y-90 等概率；现行组件使用 `par_radius = 2500` $\mu\text{m}$、`par_cone = 15` 度（不含 `collimator`）；规划设计为 `par_radius = 0` $\mu\text{m}$ 配铜准直孔 `collimator = {"material": "G4_Cu", "length": 3000, "radius": 500, "outer_side": 8000}`（常用的铜准直孔尺寸，实际使用的源以实物为准；准直孔路径规划中，现行代码尚未实现） |
| `decay/Am241` | `decay_source` | $^{241}\text{Am}$（`[95, 241]`）静止点源衰变，衰变直接发出的粒子在轴向 $1^\circ$ 锥内各向同性发出，Np-237 退激发出的粒子不受此锥限制、在全空间各向同性；$\alpha$ 能量由 Geant4 衰变数据给出（主线 $5.486$、$5.443$、$5.388\ \text{MeV}$） |
| `toy/MIP` | `toy_mip` | 缺省径迹，`landau_sampling = true` |
| `toy/MIP_pixel_edge`、`toy/MIP_pixel_edge_fast` | `toy_mip` | 从 $(600, 450, 0)$ 到 $(600, 450, 300)$ $\mu\text{m}$，`packets` 为 `50` 与 `5`，后者不做 Landau 抽样 |
| `toy/MIP_strip_edge` | `toy_mip` | 起点 $x$ 在 $[150, 270]$ $\mu\text{m}$ 内抽样，$dx/dz$ 的标准差 $10$ mrad |
| `bunch`（`src/raser_app/bmos/components/source/`） | `beam` | 三个 $80\ \text{MeV}$ 质子并排同时发射（见 [`bmos`](../apps/bmos.md)） |

### 激光

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `description` | 无（可选） | 无 | 激光器型号与参数说明 |
| `tech` | 无（必填） | 无 | `"SPA"`（单光子吸收）或 `"TPA"`（双光子吸收） |
| `direction` | 无（必填） | 无 | `"top"`（从 $z = 0$ 沿 $+z$）、`"bottom"`（从 $z = l_z$ 沿 $-z$）或 `"edge"`（从 $x = 0$ 沿 $+x$） |
| `refractionIndex` | 无（必填） | 无 | 器件材料在该波长的折射率 $n$ |
| `wavelength` | 无（必填） | $\text{nm}$ | 激光波长 |
| `alpha` | 硅按式 (7) 查表，碳化硅按式 (7a) 计算 | $\text{m}^{-1}$ | 有限非负吸收系数。`0` 关闭单光子吸收 |
| `beta_2` | 无（`"TPA"` 必填） | $\text{m/W}$ | 有限非负双光子吸收系数。`0` 关闭双光子吸收 |
| `temporal_FWHM` | 无（必填） | $\text{s}$ | 脉冲时间半高全宽 $\tau$（正有限实数） |
| `pulse_energy` | 无（必填） | $\text{J}$ | 有限非负脉冲能量 $E_p$ |
| `spacial_FWHM` | 无（必填） | $\mu\text{m}$ | 焦点处光斑的空间半高全宽 |
| `l_Rayleigh` | 按式 (9) 计算 | $\mu\text{m}$ | 器件内的瑞利长度 |
| `central_time` | 无（必填） | $\text{s}$ | 脉冲中心时刻 |
| `pairs_per_group` | 无（必填） | 对 | 每个载流子群的对数上限 |
| `groups` | 无（必填） | 群 | 每种吸收至少分出的群数（去掉器件外的群之前） |
| `fx_rel`, `fy_rel`, `fz_rel` | 无（必填） | 无 | 焦点的相对坐标，绝对位置为 $(f_x l_x,\ f_y l_y,\ f_z l_z)$ |

#### 吸收系数表（`laser/absorption/<material>.txt`）

空白分隔的两列文本，`#` 开头为注释：第一列波长（$\text{nm}$），第二列 $300\ \text{K}$ 下的带间吸收系数（$\text{cm}^{-1}$），按波长升序。库中只有 `Si.txt`，波长 $250$ 至 $1450\ \text{nm}$，取自文献 [7]。

#### 库中激光

| 组件 | `tech` | 说明 |
| --- | --- | --- |
| `LA01IR_top_Si`、`LA01IR_edge_Si` | `"SPA"` | $1064\ \text{nm}$，硅，查表取 $\alpha$ |
| `LA01R_top_Si`、`LA01R_bottom_Si` | `"SPA"` | $660\ \text{nm}$，硅，查表取 $\alpha$ |
| `PIL037_top_SiC`、`PIL037_edge_SiC` | `"SPA"` | $375\ \text{nm}$，碳化硅，按式 (7a) 计算 $\alpha$（$300\ \text{K}$ 时 $9.05\ \text{cm}^{-1}$） |
| `TPA1550_top_Si`、`TPA1550_edge_Si` | `"TPA"` | $1550\ \text{nm}$，硅，长于表的上限，$\alpha = 0$，只有 TPA 群 |

### `emission.h5` 文件格式

本节描述规划中的资产格式，现行代码尚未实现。存放在 `./<源名>/emission/<节点号>/emission.h5`（同目录的 `node.json` 另在第 `0` 块记录 `emission_check`：对照模拟与筛选模拟两边的衰变数、出射数、出射概率之比及其统计误差）。

#### 文件属性

| 属性 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `decays` | `float` | 次 | 本块对应的全空间衰变数（`EMISSION_BLOCK_DECAYS / generated_fraction`） |
| `generated_fraction` | `float` | 无 | 式 (21) 计算的发射方向占全空间比例 $f$ |
| `emitted` | `int` | 次 | 至少有一个非中微子粒子穿过出口面 $z = 0$ 的衰变数 |
| `block` | `int` | 无 | 出射分布块号（`0, 1, ...`） |
| `seed` | `int` | 无 | 生成本块出射分布使用的随机种子 |

#### 数据集

| 数据集 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `event` | `(emitted,)`, `int` | 无 | 穿过出口面的衰变事例号 |
| `count` | `(emitted,)`, `int` | 粒子 | 该次衰变穿过出口面 $z = 0$ 的非中微子粒子数 |
| `particle` | `(sum(count),)`, `int` | 无 | 粒子 PDG 编码 |
| `x`, `y` | `(sum(count),)`, `float` | $\mu\text{m}$ | 粒子穿过出口面 $z = 0$ 时的横向位置 |
| `dx`, `dy`, `dz` | `(sum(count),)`, `float` | 无 | 粒子在出口面处的单位方向余弦 |
| `ekin` | `(sum(count),)`, `float` | $\text{MeV}$ | 粒子穿过出口面时的动能 |
| `t` | `(sum(count),)`, `float` | $\text{s}$ | 粒子到达出口面时的全局时间 |

### `deposit.h5` 文件格式

#### 文件属性

| 属性 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `generated_events` | `int` | 事例 | 源发出的事例数 |
| `recorded_events` | `int` | 事例 | 文件里的事例数 |
| `seed` | `int64`（可选） | 无 | 本次 `deposit` 作业使用的明文正整数种子（给定作业种子时写入；各事例的 `event_seed` 由它派生；独立明文事例种子重放时不写该属性） |
| `generated_fraction` | `float` | 无 | 源发出的粒子中本次生成的那部分比例（例如放射源在发射锥内的比例；束流、toy MIP 与激光为 `1.0`） |
| `dropped_primaries` | `int` | 粒子 | 全部观察者 `primary` 方法一共减掉的初级粒子数（无观察者时为 `0`） |
| `vetoed_events` | `int` | 事例 | 满足记录条件后被观察者 `event` 方法返回 `False` 否决的事例数（无观察者时为 `0`） |
| `edep_min.<槽位>`, `edep_max.<槽位>` | `float` | $\text{MeV}$ | 该槽位有源层内总沉积能量窗的下限、上限（单器件槽位名为 `"Device"`），给了才写 |
| `require` | `str` | 无 | 槽位逻辑式 |
| `coincidence_window_ns` | `float` | $\text{ns}$ | 时间窗，给了才写 |

生成事例中被记录的比例是 `recorded_events / generated_events`；每次源发射记录的事例数是 `recorded_events / generated_events * generated_fraction`。

#### 数据集

| 数据集 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `event` | `(recorded_events,)`, `int64` | 无 | 事例号：Geant4 的 `eventID`，toy MIP 的生成序号，激光为 `0` |
| `event_seed` | `(recorded_events,)`, `int64`（可选） | 无 | 该事例的明文正整数种子（常规播种作业为 `event_seed(seed, event)`，独立明文重放时直接给定；所有事例均有值时写入） |
| `count` | `(recorded_events,)`, `int64` | 步 | 每个事例的沉积步数 |
| `detector` | `(sum(count),)`, 变长 `str` | 无 | 沉积步所在的探测器名：单器件写 `"Device"`，多器件写槽位名 |
| `x`, `y`, `z` | `(sum(count),)`, `float64` | $\mu\text{m}$ | 所在器件的器件坐标中的步中点 |
| `t` | `(sum(count),)`, `float64` | $\text{s}$ | 自初级粒子产生起的时间；Geant4 取步前点的全局时间，toy MIP 为 `0.0`，激光为 `central_time` |
| `e` | `(sum(count),)`, `float64` | $\text{MeV}$ | 沉积能量；激光为对数乘电离能；`deposits_of_steps` 与 `write_deposits` 拒绝非有限值（`NaN`、`inf`、`-inf`）并抛 `ValueError`（写盘失败不破坏原有文件）；`x`、`y`、`z`、`t`、`pairs` 在 `write_deposits` 与 `read_deposits` 中同样须为有限值 |
| `pairs` | `(sum(count),)`, `float64` | 对 | 电子-空穴对数，有限且不为负 |
| `x_start`, `y_start`, `z_start` | `(sum(count),)`, `float64`（可选） | $\mu\text{m}$ | 步起点，所有事例都有时写；步终点为 `2 * (x, y, z) - start` |
| `t_fwhm` | `(sum(count),)`, `float64`（可选） | $\text{s}$ | 产生时刻围绕 `t` 的高斯展宽 FWHM，所有事例都有时写（`laser_deposits`） |
| `track_id`, `parent_id`, `pdg` | `(sum(count),)`, `int64`（可选） | 无 | Geant4 步所属轨迹号、父轨迹号（初级轨迹为 `0`）与粒子 PDG 编码，所有事例都有时写（Geant4 步默认带出） |

### 图

| 文件 | 写出者 | 内容 | 坐标单位 |
| --- | --- | --- | --- |
| `<picture>.png` | `simulate_deposits`（`picture` 非空且 `drawn > 0`，仅 Geant4 源） | `TSG_OFFSCREEN` 画的几何（`vis.mac`：体积、坐标轴、按电荷着色的径迹与步点）与前 `drawn` 个记录事例；环节写作 `deposit` 节点里的 `plots/g4_geometry.png` | Geant4 坐标 |
| `<output>.png` | `view_geometry`（TSG 驱动） | 几何与生成事例的径迹 | Geant4 坐标 |
| `<output>` 矢量图 | `view_geometry`（OGL 驱动） | 同上，`2000 × 2000`，白底 | Geant4 坐标 |
| `pair_density_3d.png`, `.pdf` | `LaserInjection.draw_nocarrier3D` | 电子-空穴对的体密度（对每 $\mu\text{m}^3$）的三维散点图，$50^3$ 个格点，每点取格点处由式 (10)、(11) 的 $dN/ds$ 乘横向分布 $\frac{k}{\pi w^2}\exp(-k r^2/w^2)$ 算出的值，低于最大值 $10\%$ 的格点不画，点按密度用 viridis 着色、带色标 `Pair density [μm⁻³]`，只画出光束；沿光路和横向的范围同 `nocarrier2D`，两个横向各画到光轴两侧 $2 w_{\max}$；轴标题 `x [μm]`、`y [μm]`、`z [μm]`；画布与格式按[出图](../supports/figures.md) | $\mu\text{m}$ |
| `pair_density.png`, `.pdf` | `LaserInjection.draw_nocarrier2D` | $y = f_y l_y$ 的 $x$-$z$ 面上（三种入射方向下这个面都过光轴）电子-空穴对的体密度，viridis 色表画的二维图（零密度处留空，带色标），由式 (10)、(11) 的 $dN/ds$ 乘横向分布 $\frac{k}{\pi w^2}\exp(-k r^2/w^2)$ 在 $200 \times 200$ 的网格上直接算出，颜色为对每 $\mu\text{m}^3$（`Pair density [μm⁻³]`），轴标题 `x [μm]`、`z [μm]`；画布与格式按[出图](../supports/figures.md)；沿光路从入射面画到累积对数 $M(s)$ 达到 $0.99\,N_{\text{tot}}$ 处，横向画到光轴两侧 $2 w_{\max}$（$w_{\max}$ 为这段光路上光斑半径的最大值，超出器件处截掉） | $\mu\text{m}$ |

`<picture>.png` 与 TSG 驱动的 `<output>.png` 是白底的离屏图。执行绘图宏 `vis.mac` 后设圆周分段（`/vis/viewer/set/lineSegmentsPerCircle 36`）；辅助边不开，带孔的盒开了辅助边会从孔到四角画出成片的斜线。随后确保构造时已设为不可见的 `world` 框不被宏重新打开，设为视角 $(70^\circ, 25^\circ)$，再把镜头对到 `layout` 中全部槽位与物体的轴对齐包围盒中心：沿 $x$、$y$ 取 `offset` 加减半个 `side`（槽位倾角与 `rotation_z` 已计入 `PlacedSlot.side`），沿 $z$ 取 `z` 到 `z + thickness`（槽位取转动后包围盒的起点与长度）。包围盒只取槽位与物体，源到第一个槽位的空束流段留在画面之外。由于 `world` 不可见时 Geant4 的可见场景范围由装置包围盒与原点坐标轴共同决定，缩放取 `TARGET_FILL` 乘可见场景包围球半径（`scene_radius_um`，以世界包围球半径 $\sqrt{3}\,r_{\text{world}}$ 为上限）再除以装置包围球半径，钳在 `[MIN_ZOOM, MAX_ZOOM]`；没有槽位与物体时只设白底、圆周分段与视角，回退到全场景。`gdml_import` 下只设白底与圆周分段，视角、缩放与绘制样式均沿用 `vis.mac`（视角 $(150^\circ, 140^\circ)$，不额外缩放，取 Geant4 默认全场景）。非 `gdml_import` 装置的离屏图里，每个非探测器 `objects` 的每个 Geant4 体积由 `/vis/geometry/set/forceWireframe <体积名> 0 true` 画成线框（`ellipsoids` 物体的各壳 `<体积名>.shell<i>` 逐个设），不挡住其中的槽位和穿过它的径迹；未给颜色的物体用 `OBJECT_COLOUR` 的钢蓝色，探测器槽位仍用 `slot.colour` 绘制。线框只由离屏命令设，构造几何时不设，交互窗口仍按 `vis.mac` 的视角、坐标轴与绘制样式显示。物体的体积名是 Geant4 逻辑体的名字，构造几何与离屏命令都由 `object_volume_name` 给出：物体名中字母、数字、`_`、`.`、`-`、`~` 以外的字符写成 UTF-8 字节的 `%XX`，名为 `all` 的物体写成 `%61%6C%6C`，例如 `Copper shield` 的体积名是 `Copper%20shield`。Geant4 命令以空格分隔参数、把 `all` 当作全部逻辑体，这样含空格或名为 `all` 的物体只选中它自己；只含上述字符的物体名就是它的体积名。构造几何前，`geant4_volumes` 列出 Geant4 实际用的全部体积名及其所属：`world`、各槽位、槽位的金属层 `<槽位名>:<层名>`、各物体的体积名，以及 `ellipsoids` 物体的内层壳 `<体积名>.shell<k>`（属于该物体）。其中任两个同名时，构造几何与离屏命令都抛 `ValueError`（`<前者> would be the Geant4 volume '<体积名>', which is also <后者>; rename the object` 或 `rename the slot`），否则一个体积里的步会算进同名的另一个，或该物体随 `world` 一起不可见。离屏线框命令设的正是这份清单里属于物体的体积。

### 实验脚本的入口

实验脚本只接触 RASER 自己的数据（事例号、粒子种类、位置、方向、能量、时间、槽位名或物体名、沉积能量），接触不到输运程序的对象，也不能调它的命令；物理过程、截断、步长、随机数不在入口里。换一个输运程序，实验脚本不用改。

`simulate_deposits` 提供可选的关键字参数 `observers=None`（`write_simulated_deposits` 接收同样的关键字参数并转发）：

#### `observers`（观察者）

`observers` 是一组对象，每个对象可以有下面四个方法中的任意几个（没有的方法不调用）：

- **`primary(event, particles)`**：每个事例的初级粒子产生后调用一次；`event` 为事例号，`particles` 是一个列表，每项是 `(particle, x, y, z, dx, dy, dz, ekin, t)`（依次为 PDG 编码；世界坐标 $x, y, z$，单位 $\mu\text{m}$；单位方向余弦 $dx, dy, dz$；动能 `ekin`，单位 $\text{MeV}$；全局时间 `t`，单位 $\text{s}$）。`primary` 只能减，不能加、不能改：返回 `None` 表示照发；返回一个列表时（可以是空列表），列表里每一项都必须是传入 `particles` 中的某一项（否则抛 `ValueError`），表示只发留下的这些粒子。有多个观察者时按 `observers` 里的顺序依次调用，后一个收到的是前一个留下的粒子列表。
- **`launched(event, particles)`**：每个事例全部 `primary` 调用结束、粒子送入 Geant4 之前调用一次；`particles` 是实际发射的粒子列表，每项格式同 `primary`，与观察者在 `observers` 里的先后无关；不返回任何值。
- **`step(event, volume, e, x, y, z, t)`**：在类属性 `watched` 给出的物体或槽位里每走一步调用一次；`volume` 为这一步所在 Geant4 体积所属的物体名或槽位名，是装置里的原名而非编码后的体积名（椭球物体内层壳里的步也算该物体；名为 `head.shell1` 的独立物体只算它自己），`e` 为这一步沉积的能量（$\text{MeV}$），$(x, y, z)$ 为步位置的世界坐标（$\mu\text{m}$），`t` 为这一步前点的全局时间（$\text{s}$），不返回任何值。观察者通过类属性 `watched = ("pcb1", "ref", ...)` 给出要看的名字。
- **`event(event, energies, first_times)`**：事例结束时调用一次；`energies`、`first_times` 分别为槽位名到该槽位有源层总沉积能量（$\text{MeV}$）与最早沉积时刻（$\text{s}$）的字典。返回 `False` 表示不记录这个事例（即使它满足记录条件），返回 `None` 或 `True` 不改变结果。

观察者自己记下的数据留在观察者对象本身，供实验脚本在模拟结束后取用。库中自带两个现成的观察者（命令行流程不传入 `observers`，也不构造这两个内置观察者，留作脚本与测试直接使用）：

| 类名 | 用法与记录内容 |
| --- | --- |
| `WatchedEnergy(names)` | 记录每个被记录事例在 `names` 所列物体或槽位中的总沉积能量（$\text{MeV}$）与最早沉积时刻（$\text{s}$；只计沉积能量大于 `0` 的步，没有这样的步时为 `nan`） |
| `PrimaryStart()` | 用 `launched` 记录每个被记录事例实际送入 Geant4 的初级粒子出发状态 `(particle, x, y, z, dx, dy, dz, ekin, t)`，即全部 `primary` 减掉之后剩下的粒子 |

脚本示例：`watched = WatchedEnergy(["pcb1"]); starts = PrimaryStart(); write_simulated_deposits(..., observers=(watched, starts))`，模拟结束后分别按事例号读取 `watched.energies`、`watched.first_times` 与 `starts.starts`（均只含被记录事例）。

全部观察者 `primary` 一共减掉的粒子数与满足记录条件后被 `event` 返回 `False` 否决的事例数记入 `Deposits` 与 `deposit.h5` 的属性 `dropped_primaries`、`vetoed_events`（没有观察者时均为 `0`）；`generated_events` 仍计全部生成的事例。

#### 参数校验与报错

以下情形均抛 `ValueError`：

- 观察者 `primary` 返回的列表里有不是传入 `particles` 中的项（`observer returned a primary that it was not given`）；
- 观察者 `watched` 里的名字不在装置的物体或槽位中（`watched volume '<名称>' is not in setup`）；
- 源为 `toy_mip` 时给了 `observers`（`observers need a Geant4 source`）；
- 源含 `nuclides`（`collimator` 规划中，现行代码尚未实现；无论是否带 `collimator`）时，有观察者带 `primary` 或 `launched` 方法（`observers with a primary or launched method need a source without nuclides`）。

## 参考文献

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
- [13] Ioffe 物理技术研究所 NSM 数据库，Silicon Carbide (SiC) — Basic parameters，<https://www.ioffe.ru/SVA/NSM/Semicond/SiC/basic.html>（4H-SiC 300 K 密度 3.211 g/cm³，引自 Gomes de Mesquita (1967)）
- [14] H. Bichsel, “Straggling in thin silicon detectors”, Rev. Mod. Phys. 60 (1988) 663, doi:10.1103/RevModPhys.60.663
- [15] R. W. Boyd, *Nonlinear Optics*, 3rd ed., Academic Press (2008)
- [16] P. Grivickas, V. Grivickas, J. Linnros, A. Galeckas, “Fundamental band edge absorption in nominally undoped and doped 4H-SiC”, J. Appl. Phys. 101 (2007) 123521, doi:10.1063/1.2749335
- [17] S. G. Sridhara, R. P. Devaty, W. J. Choyke, “Absorption coefficient of 4H silicon carbide from 3900 to 3250 Å”, J. Appl. Phys. 84 (1998) 2963, doi:10.1063/1.368403
