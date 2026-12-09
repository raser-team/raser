# 器件场（`core/field`）

`src/raser/core/field/` 从 [器件定义](device.md) 取得几何、掺杂、偏压与辐照设定，按 `field` 段的设置选用网格，从 [材料模型](model.md) 取得能带、介电常数、迁移率、复合寿命与碰撞电离系数。它用 DEVSIM 求解器件在给定偏压与辐照注量下的电势、载流子浓度、俘获率与导电区，再求各读出电极的权重势、单位条长互容、IV/CV/噪声曲线与一维器件的未耗尽体区参数，也可以从 Sentaurus TDR 文件导入场。结果写入场节点 `field/nodes/<节点号>/`，每个偏压一个场节点，节点记录为 `node.json`；[载流子输运](current.md) 通过 `DevsimField` 读取插值后的电场、掺杂、俘获率、导电标志、权重势与平面雪崩增益，[电子学读出](readout.md) 通过 `field_circuit` 与 `device_circuit` 取得器件的等效 SPICE 电路。命令行入口见 [../stages/field.md](../stages/field.md)。

## 物理

### 泊松方程与漂移-扩散方程

DEVSIM 在器件网格上联立求解电势与电子、空穴浓度。空间电荷由自由载流子、净掺杂和带电的辐照缺陷组成，电流由漂移与扩散组成，两种载流子的连续性方程通过复合与碰撞电离耦合。代码求解的稳态方程组为：

$$\nabla\cdot\bigl(\varepsilon\,\nabla\psi\bigr) = -q\,\bigl(p - n + N_{\text{net}} + N_t^{+} - N_t^{-}\bigr) \tag{1}$$

$$\nabla\cdot\mathbf{J}_n = q\,(U - G_{\text{ii}}), \qquad \nabla\cdot\mathbf{J}_p = -q\,(U - G_{\text{ii}}) \tag{2}$$

$$U = U_{\text{SRH}} + U_{\text{const}} + U_r + R_{\text{TAT}} \tag{3}$$

其中：

- $\psi$：静电势，$\text{V}$；
- $\varepsilon = \varepsilon_r \varepsilon_0$：介电常数，$\text{F/cm}$（$\varepsilon_0 = 8.8541878128\times10^{-14}\ \text{F/cm}$，$\varepsilon_r$ 取 [model.md](model.md) 的 `RELATIVE_PERMITTIVITY`：Si `11.9`、SiC `9.76`、Diamond `5.7`）；
- $q = 1.602176634\times10^{-19}\ \text{C}$：元电荷（`ElectronCharge`）；
- $n$、$p$：电子、空穴浓度，$\text{cm}^{-3}$；
- $N_{\text{net}} = N_D - N_A$：净掺杂（`NetDoping = Donors - Acceptors`），$\text{cm}^{-3}$；
- $N_t^{+}$、$N_t^{-}$：带正电的施主型缺陷与带负电的受主型缺陷浓度（`TrappedHoles`、`TrappedElectrons`），$\text{cm}^{-3}$，见式 (11)；无辐照模型时为零；
- $\mathbf{J}_n$、$\mathbf{J}_p$：电子、空穴电流密度，$\text{A/cm}^2$；
- $U$：净复合率，$\text{cm}^{-3}\,\text{s}^{-1}$；$U_{\text{const}}$ 为器件文件 `U_const` 给出的附加复合率（数值或 DEVSIM 表达式，缺省 `0`）；$U_r$ 为辐照缺陷的复合率，见式 (12)；$R_{\text{TAT}}$ 为 SiC 在启用雪崩项时的陷阱辅助隧穿项，见式 (8)；
- $G_{\text{ii}}$：碰撞电离产生率，$\text{cm}^{-3}\,\text{s}^{-1}$，见式 (7)；不启用雪崩项时为零。

电流按 Scharfetter-Gummel 离散化写在网格边上 [1]：

$$J_n = \frac{q\,\mu_n V_T}{L}\Bigl[n_1 B(-\Delta_n) - n_0 B(\Delta_n)\Bigr], \qquad J_p = -\frac{q\,\mu_p V_T}{L}\Bigl[p_1 B(\Delta_p) - p_0 B(-\Delta_p)\Bigr] \tag{4}$$

$$\Delta_n = \frac{\psi_0 - \psi_1}{V_T} + \frac{\Delta E_{g,0} - \Delta E_{g,1}}{2 k T}, \qquad \Delta_p = \frac{\psi_0 - \psi_1}{V_T} - \frac{\Delta E_{g,0} - \Delta E_{g,1}}{2 k T}, \qquad B(x) = \frac{x}{e^{x} - 1}, \qquad V_T = \frac{kT}{q} \tag{5}$$

其中：

- 下标 $0$、$1$：一条网格边的两个端点；$L$：边长，$\text{cm}$；
- $\mu_n$、$\mu_p$：电子、空穴迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$；
- $k = 1.380649\times10^{-23}\ \text{J/K}$；$T$：器件温度 `temperature`，$\text{K}$；
- $\Delta E_g(N, T)$：禁带变窄量（节点模型 `BandgapNarrowing`，单位 $\text{J}$），见 [model.md](model.md) 式 (19f)–(19h)；未启用禁带变窄（`bandgap_narrowing: null`）时 $\Delta E_g \equiv 0$，$\Delta_n = \Delta_p = (\psi_0 - \psi_1)/V_T$。启用 `"Slotboom"` 时按对称带边移动（$\Delta E_c = -\Delta E_g/2$、$\Delta E_v = +\Delta E_g/2$）进入式 (5)，同时将有效禁带 $E_g = E_{g0}(T) - \Delta E_g$ 与有效本征浓度 $n_i = \sqrt{N_c N_v}\exp(-E_g/(2kT))$（以及 $n_1 = p_1 = n_i$）作为节点模型同步接入接触边界、SRH 与辐照缺陷。在满足平衡边界的零偏热平衡下（非零净掺杂接触，或 $n_i \gg 10^{-10}\ \text{cm}^{-3}$ 的温度区间，覆盖整个 $T \ge 250\ \text{K}$ 的 Slotboom 适用范围），接触边界与体内同取 $n = n_i\exp(\psi/V_T)$、$p = n_i\exp(-\psi/V_T)$（故 $np = n_i^2$、$U_{\text{SRH}} = U_r = 0$）；又因 $n_i \propto \exp(+\Delta E_g/(2kT))$，边两端满足 $n_1/n_0 = \exp\bigl((\psi_1 - \psi_0)/V_T + (\Delta E_{g,1} - \Delta E_{g,0})/(2kT)\bigr) = e^{-\Delta_n}$，代入 $B(-\Delta_n) = e^{\Delta_n}B(\Delta_n)$ 得 $n_1 B(-\Delta_n) - n_0 B(\Delta_n) = 0$，空穴项同理，故 $J_n = J_p = 0$ 严格成立（极低温本征接触 $N_{\text{net}} = 0$ 且 $n_i \lesssim 10^{-10}\ \text{cm}^{-3}$ 时，接触式中的 $10^{-10}\ \text{cm}^{-3}$ 数值偏置会使边界偏离 $np = n_i^2$）。

复合采用 Shockley-Read-Hall 形式 [2]：

$$U_{\text{SRH}} = \frac{np - n_i^2}{\tau_p\,(n + n_1) + \tau_n\,(p + p_1)}, \qquad n_1 = p_1 = n_i \tag{6}$$

其中 $n_i$ 为有效本征载流子浓度（$\text{cm}^{-3}$，由 [model.md](model.md) 的 `BAND_STRUCTURE` 与可选禁带变窄模型在温度 $T$ 下给出），$\tau_n$、$\tau_p$ 为寿命（$\text{s}$）。

代码对应关系：`physics_drift_diffusion.CreateSiliconDriftDiffusion` 依次建立 `CreatePE`（式 1）、`CreateMobility`（式 4 的迁移率）、`CreateBernoulli` 与 `CreateElectronCurrent`/`CreateHoleCurrent`（式 4、5）、`CreateSRH`（式 3、6）、`CreateECE`/`CreateHCE`（式 2）。`create_parameter.create_parameter` 按 DEVSIM 区域材料 `Silicon`、`SiliconCarbide`、`Diamond`、`gas` 写入常数。式 (4) 的迁移率与 [current.md](current.md) 的漂移是同一个式子：器件 `Material` 的 `mobility`（模型由器件文件的可选键 `mobility_model` 选，不写时取材料缺省模型，见 [model.md](model.md)）。`physics_drift_diffusion.CreateMobility` 把它写成边模型 `ElectronMobility`、`HoleMobility`，$T$ 取区域参数 `T`，$E$ 取 `abs(ElectricField)`，边上的值是两端节点按各自净掺杂 `NetDoping@n0`、`NetDoping@n1` 求得的迁移率的平均（先求迁移率再平均，不先平均掺杂，pn 结两端异号的掺杂不会相消）；同一式子取 $N$ = `NetDoping`、$E = 0$ 写成节点模型 `ElectronLowFieldMobility`、`HoleLowFieldMobility`，供式 (18) 与未耗尽体区电阻使用。边模型对电势的导数按链式法则取 $\partial\mu/\partial E \cdot \partial|E|/\partial\psi$，其中 $\partial\mu/\partial E$ 用前向差分 $[\mu(E+h)-\mu(E)]/h$，$h = 10^{-5}|E| + 0.01\ \text{V/cm}$；它只进 Newton 的雅可比，不改变解。寿命取 `SRH_LIFETIME`（Si `7e-3`/`7e-3` s，SiC `2.5e-6`/`0.5e-6` s，Diamond `5.6e-7`/`2.4e-7` s）；SiC 的电子寿命取自 [20]，空穴寿命 `0.5e-6` s 由组里的时间分辨光致发光测量确认 [21]。

所有电极按欧姆接触处理（各调用处 `set_contact_type` 均为 `None`）：电极节点上 $n = n_0$、$p = n_i^2/n_0$（$N_{\text{net}} > 0$）或 $p = p_0$、$n = n_i^2/p_0$（$N_{\text{net}} \le 0$），电势 $\psi = V_{\text{bias}} + V_T \ln(n_0/n_i)$ 或 $\psi = V_{\text{bias}} - V_T \ln(p_0/n_i)$，其中 $n_0 = 10^{-10} + \tfrac12\bigl|N_{\text{net}} + \sqrt{N_{\text{net}}^2 + 4n_i^2}\bigr|$，$p_0$ 同式但 $N_{\text{net}}$ 取负。方程组与接触条件改写自 DEVSIM 示例 [3]。

### 碰撞电离

高场区的载流子在一个平均自由程内获得足以电离晶格的能量，产生次级电子-空穴对。DEVSIM 求解中，产生率由两种载流子的电流与各自的电离系数给出：

$$G_{\text{ii}} = \frac{\alpha_n(E)\,|J_n| + \alpha_p(E)\,|J_p|}{q} \tag{7}$$

其中 $\alpha_n$、$\alpha_p$ 为电子、空穴碰撞电离系数（$\text{cm}^{-1}$），$E$ 为网格边上的场强（$\text{V/cm}$）。系数公式取自 [model.md](model.md)：判断阈值时用 $|E|$，其余处用 $|E| + 1\ \text{V/cm}$，使 $b/E$ 有限（`EDGE_FIELD`、`EDGE_FIELD_IN_THRESHOLDS`）。

仅当 `has_avalanche` 为真（器件文件 `enable_gain` 为真）时，`physics_avalanche.CreateImpactGeneration` 把器件 `Material` 的 `impact_ionization` 写成边模型 `Ion_coeff_n`、`Ion_coeff_p`，与 [current.md](current.md) 的倍增是同一个式子；模型由器件文件的 `avalanche_model` 选，不写时取材料缺省模型：

- `Silicon`：`"vanOverstraeten"`（缺省），van Overstraeten–de Man 系数 [4]；`"Okuto"`，Okuto–Crowell 系数（[model.md](model.md) 式 (13)）；
- `SiliconCarbide`：`"Hatakeyama"`（缺省），Hatakeyama 系数 [5]；`"Thornber"`，Thornber 系数 [13, 14]（[model.md](model.md) 式 (17)）；
- `Diamond`：没有雪崩模型。

名字不在该材料能选的模型里时，构造 `Material` 就抛出 `ValueError`，场求解与 current 都在这一步报错。

SiC 区域另从 $G_{\text{ii}}$ 中减去陷阱辅助隧穿项 $R_{\text{TAT}}$（`CreateFESRH`），其场增强因子采用 Hurkx 形式并在 $F_{\text{sat}}$ 以上保持不变 [6]：

$$R_{\text{TAT}} = \Gamma(|E|)\,U_{\text{const}}, \qquad \Gamma(F) = 2\sqrt{3\pi}\,\frac{F'}{F_\Gamma}\exp\!\Bigl[\Bigl(\frac{F'}{F_\Gamma}\Bigr)^2\Bigr], \quad F' = \min(F, F_{\text{sat}}) \tag{8}$$

其中 $F_\Gamma = 3.9\times10^4\ \text{V/cm}$，$F_{\text{sat}}$ 缺省 `TAT_SATURATION_FIELD` $= 10^5\ \text{V/cm}$（参数名 `F_sat`，可由器件文件 `parameter` 改写），$\pi$ 取 `3.14159`；$U_{\text{const}}$ 取边的 `n1` 端节点值。这两个 4H-SiC 数值的出处与说明见 [model.md](model.md)（不与下文硅 HPTM 随温计算的 $F_\Gamma(T)$ 混用）。

`DevsimField` 另提供一维平板倍增的稳态积分，供 [current.md](current.md) 的 `"planar_integral"` 算法使用。沿深度 $z$，从电子离开的一面 $b$ 起积分 [7]：

$$K(z) = \exp\!\int_b^z (\alpha_n - \alpha_p)\,dz', \qquad I_{\text{bd}} = \int_0^W \alpha_p K\,dz \tag{9}$$

$$G(z) = \frac{K(z)}{1 - I_{\text{bd}}} - 1 \tag{10}$$

其中 $W$ 为网格深度（$\text{cm}$），$I_{\text{bd}}$ 为击穿积分（无量纲），$G(z)$ 为深度 $z$ 处产生的一对载流子额外增加的对数。这里的系数由器件 `Material` 的 `cal_coefficient` 给出，与式 (7) 的边模型是同一个式子（见 [model.md](model.md)）。

### 辐照缺陷与俘获率

辐照在禁带中引入深能级缺陷，材料本身也带有生长中留下的缺陷。缺陷按 SRH 统计占据电子，带电的缺陷进入泊松方程，空缺陷俘获电子、满缺陷俘获空穴，并贡献复合。对每个缺陷 $i$：

$$N_{t,i} = N_{0,i} + g_i\,\Phi, \qquad f_i = \frac{c_{n,i}\,n + c_{p,i}\,p_{1,i}}{c_{n,i}(n + n_{1,i}) + c_{p,i}(p + p_{1,i})} \tag{11}$$

$$U_r = \sum_i \frac{N_{t,i}\,c_{n,i}\,c_{p,i}\,(np - n_i^2)}{c_{n,i}(n + n_{1,i}) + c_{p,i}(p + p_{1,i})} \tag{12}$$

$$\Gamma_n = \sum_i c_{n,i} N_{t,i}\,(1 - f_i), \qquad \Gamma_p = \sum_i c_{p,i} N_{t,i}\,f_i \tag{13}$$

$$n_{1,i} = N_c \exp\!\Bigl(-\frac{E_g/2 - E_{t,i}}{kT}\Bigr), \qquad p_{1,i} = N_v \exp\!\Bigl(-\frac{E_{t,i} + E_g/2}{kT}\Bigr), \qquad e_{n,i} = c_{n,i} n_{1,i},\quad e_{p,i} = c_{p,i} p_{1,i} \tag{14}$$

其中：

- $\Phi$：辐照注量，$\text{cm}^{-2}$；$g_i$：缺陷引入率（`g_int`），$\text{cm}^{-1}$；$N_{0,i}$：与注量无关的本底浓度（`N_t0`，缺陷字典没写时为 `0`），$\text{cm}^{-3}$；$N_{t,i}$：缺陷浓度，$\text{cm}^{-3}$；
- $f_i$：缺陷被电子占据的比例（无量纲）；受主型缺陷贡献 $N_t^{-} = \sum N_{t,i} f_i$，施主型缺陷贡献 $N_t^{+} = \sum N_{t,i}(1 - f_i)$；
- $E_{t,i}$：缺陷能级（$\text{J}$）。对内置硅模型 `"Schwandt"` 与 `"Perugia"`，缺陷按原文献以带边为参考锚定：若写成 $E_c - d$（`"band_edge": "Ec", "depth_ev": d`），则 $n_{1,i} = N_c\exp(-qd/(kT))$、$p_{1,i} = N_v\exp(-(E_g - qd)/(kT))$、$E_{t,i} = E_g/2 - qd$；若写成 $E_v + d$（`"band_edge": "Ev", "depth_ev": d`），则 $n_{1,i} = N_c\exp(-(E_g - qd)/(kT))$、$p_{1,i} = N_v\exp(-qd/(kT))$、$E_{t,i} = -E_g/2 + qd$，从而温度或禁带变窄改变 $E_g$ 时，缺陷到其参考带边的距离 $d$ 保持不变。其余缺陷字典仍支持相对禁带中央的 `E_t_ev`（向导带为正，$\text{eV}$，乘以 $1.602176634\times10^{-19}\ \text{J/eV}$ 换算为 $\text{J}$）。$E_g$ 为（有效）禁带宽度（$\text{J}$），$N_c$、$N_v$ 为导带、价带有效态密度（$\text{cm}^{-3}$）；
- $\sigma_{n,i}$、$\sigma_{p,i}$ 是电子和空穴的俘获截面，单位为 $\text{cm}^2$。载流子 $s=n,p$ 的俘获系数为 $c_{s,i}=v_{\mathrm{th},s}\sigma_{s,i}$。除 HPTM 外，两种载流子均使用 `vel_mean` $=10^7\ \text{cm/s}$。
- $\Gamma_n$、$\Gamma_p$：电子、空穴俘获率（`TrappingRate_n`、`TrappingRate_p`），$\text{s}^{-1}$，存盘后由 `DevsimField.get_trap_e`、`get_trap_h` 交给 [current.md](current.md)。

`physics_irradiation.CreateIrradiation` 按 `irradiation.irradiation_model` 选缺陷表：内置模型为 `"Schwandt"`、`"Perugia"` 与 `"CommonDefect"`（在 `Diamond` 区域取金刚石本底缺陷表，在其他区域取 SiC 表）；非内置名字仅在显式传入非空 `custom_defect` 时采用自定义列表，否则抛出 `ValueError`（已移除的 `"XingChen"` 同样抛出 `ValueError`）。有 `irradiation` 块且求解电场时建立辐照项；其余情况俘获率为 `0`。缺陷字典的 `"type"` 不是 `"donor"` 或 `"acceptor"` 时抛出 `ValueError`。`"Schwandt"` 是 Hamburg Penta Trap Model [15]（本项目对照文献 [15] Fig.1a 与 Fig.3 实算验证后，为 `"Schwandt"` 选用 `"Slotboom"` 禁带变窄口径——文献 [15] 原文未点名 Slotboom，仅给出五缺陷与 Hurkx 参数——因此选用 `"Schwandt"` 且器件文件未写 `bandgap_narrowing` 时自动启用 `"Slotboom"`；显式写成非 `"Slotboom"` 值——包括显式写 `null`——时抛出 `ValueError`，不静默覆盖；校验顺序见 [model.md](model.md)），`"Perugia"` 是 p 型 FZ 硅的三能级体损伤模型，参数逐项取自 Moscatelli 等 2016 [17] 的 Table III（p. 2721，适用注量 $\le 7\times 10^{15}\ \text{n/cm}^2$；原文更高注量对应 Table IV、V 修改 $E_c - 0.46\ \text{eV}$ 截面，本库未实现）：

| 模型 | 缺陷 | 类型 | 能级（参考带边或 `E_t_ev`）[eV] | `g_int` [$\text{cm}^{-1}$] | $\sigma_n$ [$\text{cm}^2$] | $\sigma_p$ [$\text{cm}^2$] |
| --- | --- | --- | --- | --- | --- | --- |
| `"Perugia"` | `DA1` | 受主 | $E_c - 0.42$ | `1.613` | `1e-15` | `1e-14` |
| | `DA2` | 受主 | $E_c - 0.46$ | `0.9` | `7e-15` | `7e-14` |
| | `DD` | 施主 | $E_v + 0.36$ | `0.9` | `3.23e-13` | `3.23e-14` |
| `"Schwandt"` | `E30K` | 施主 | $E_c - 0.100$ | `0.0497` | `2.300e-14` | `2.920e-16` |
| | `V3` | 受主 | $E_c - 0.458$ | `0.6447` | `2.551e-14` | `1.511e-13` |
| | `Ip` | 受主 | $E_c - 0.545$ | `0.4335` | `4.478e-15` | `6.709e-15` |
| | `H220` | 施主 | $E_v + 0.480$ | `0.5978` | `4.166e-15` | `1.965e-16` |
| | `CiOi` | 施主 | $E_v + 0.360$ | `0.3780` | `3.230e-17` | `2.036e-14` |
| `"CommonDefect"`（SiC） | `Z12` | 受主 | `1.63-0.67` | `1` | `3e-16` | `2e-12` |
| | `EH67` | 施主 | `1.63-1.65` | `1` | `2e-17` | `3e-17` |
| `"CommonDefect"`（金刚石） | `BoronAcceptor` | 受主 | `-5.47/2+0.37` | `0` | `1.0e-15` | `2.0e-14` |
| | `SubstitutionalNitrogen_P1` | 施主 | `5.47/2-1.70` | `0` | `2.0e-14` | `1.0e-15` |
| | `VacancyRelated` | 受主 | `-5.47/2+2.00` | `0` | `1.0e-14` | `1.0e-14` |

> 注：`"Perugia"` 表取自 Moscatelli 等 2016 [17] Table III，仅适用 $\Phi \le 7\times 10^{15}\ \text{n/cm}^2$（更高注量对应原文 Table IV、V，本库未实现）。

金刚石表的本底浓度 `N_t0`：硼 `2.0e14`、氮 `5.0e14`、空位 `1.0e14` $\text{cm}^{-3}$。能级取硼受主 $E_v + 0.37\ \text{eV}$ [23]、替位氮施主 $E_c - 1.70\ \text{eV}$ [24]；空位以负电荷态 $V^-$ 存在 [25]，按受主处理，能级取 $E_v + 2.00\ \text{eV}$。本底浓度、俘获截面与空位能级是待用 IV、TCT、CCE 拟合的起始值。

`Diamond` 区域照 peiyao 的做法处理，以便不掺杂的金刚石能解：式 (11)、(13) 里和式 (12) 分母里的 $n$、$p$ 取 $\max(n, n_f)$、$\max(p, n_f)$，式 (12) 分子的 $np - n_i^2$ 用原值，平衡态时 $U_r = 0$；$n_f$ = `CARRIER_FLOOR` $= 1\ \text{cm}^{-3}$；每个缺陷都按 $N_{t,i} f_i$ 计入俘获电子、按 $N_{t,i}(1 - f_i)$ 计入俘获空穴，不分受主、施主；欧姆接触的电势等于偏压，不掺杂节点在接触处的电子、空穴浓度取 $n_f$；漂移扩散的初值取 $\max(N_{\text{net}}, n_f)$ 与 $\max(-N_{\text{net}}, n_f)$。$n_f$ 与这种计电荷的方式没有出处，是数值上能解的假设。

HPTM（`"Schwandt"`）的电子与空穴热速度 $v_{\mathrm{th},n}(T)$、$v_{\mathrm{th},p}(T)$ 取自 Green 1990 [16]（式 (10)–(12) 与 Table I，见 [model.md](model.md) 式 (19d)–(19e)；$300\ \text{K}$ 时分别为 $2.046\times10^7\ \mathrm{cm/s}$ 与 $1.681\times10^7\ \mathrm{cm/s}$）。HPTM 论文 [15] 未给出热速度。

HPTM 对 `Ip` 使用 Hurkx、Klaassen 与 Knuvers 1992 [6, 15] 的陷阱辅助隧穿模型（与上文 4H-SiC 式 (8) 的固定参数 $F_\Gamma$ 相互独立；硅隧穿有效质量 $m^* = m_0 m_t$，$m_t = 0.25$ 见文献 [6] p. 331, 334–335）。令 $x = |E|/E_0$，其中特征场强 $E_0 = \sqrt{8 m_0 m_t (k_B T)^3}/(q\hbar) = F_\Gamma(T) / \sqrt{3}$，$F_\Gamma(T) = \sqrt{24 m_0 m_t (k_B T)^3}/(q\hbar)$ 为文献 [6] 附录式 (A3) 的场标度，$m_0$ 为电子静质量。节点场强取相邻网格边（一维）或单元（二维和三维）场强的体积加权均方根。以 $k_BT$ 为单位，按文献 [6] 式 (9a)–(9b) 统一以对应带边为能量基准，电子势垒为 $a_n=\max\!\bigl[0,\min\bigl((E_g/2 - E_t)/(k_BT),\,\ln(N_c/n)\bigr)\bigr]$，空穴势垒为 $a_p=\max\!\bigl[0,\min\bigl((E_g/2 + E_t)/(k_BT),\,\ln(N_v/p)\bigr)\bigr]$。当 $a>0$ 且 $x>0$ 时，令 $b=\sqrt a$、$z=\sqrt{bx}-\sqrt{b^3/x}$，对文献 [6] 式 (7) 的隧穿积分按驻相/鞍点近似（低场段 $x\le b$ 保留积分上限，在 $a\to\infty$ 极限下因 $x^2/3=(|E|/F_\Gamma)^2$ 且 $\sqrt{\pi}\,x\cdot 2 = 2\sqrt{3\pi}\,|E|/F_\Gamma$ 严格退化为文献 [6] 式 (A2)；高场段 $x>b$ 为文献 [6] 附录式 (A4) 的端点展开）给出

$$
\Gamma_{\mathrm{TAT}}(x,a)=
\begin{cases}
\sqrt\pi\,x\,e^{x^2/3}\,[1+\operatorname{erf}((a/x-x)/2)], & x\le b,\\
\sqrt{\pi b x}\,e^{a-2b^3/(3x)}\operatorname{erfcx}(z), & x>b,
\end{cases}
$$

其中 $\operatorname{erfcx}(z)=e^{z^2}\operatorname{erfc}(z)$。零场或零势垒时，增强因子为零。零场、零势垒和两段近似的交界处均采用窄区间平滑过渡。电子和空穴各自的俘获系数及对应发射率均乘以 $1+\Gamma_{\mathrm{TAT}}$，以保持详尽平衡。式 (11)–(14) 使用增强后的系数，求解未知量仍为 $\psi$、$n$、$p$。

### 权重势

由 Shockley-Ramo 定理 [8, 9]，读出电极的权重势是该电极置 $1$、其余电极置 $0$、去掉空间电荷后的静电解。偏压下器件里导电的部分对信号相当于导体：代码在每个偏压把节点分成导电与介质两类，导电节点与它接触的电极等势，其余为介质。求解的方程为：

$$\nabla\cdot\bigl(\varepsilon_0\,[1 + 10^{10}\,c_0 c_1]\,\nabla\phi_w\bigr) = 0, \qquad \phi_w\big|_{\text{读出电极}} = 1, \quad \phi_w\big|_{\text{其他电极}} = 0 \tag{15}$$

其中：

- $\phi_w$：无量纲权重势；
- $c_0$、$c_1$：一条网格边两端节点的导电标志（`Conductive`，`1.0` 或 `0.0`），来自该偏压的 `Conductive_<V>V.pkl`，判据见式 (18)；两端都导电的边的介电常数放大 `CONDUCTOR_PERMITTIVITY` $= 10^{10}$ 倍，导体内残留的权重势量级为 $10^{-10}$；不接触任何电极的导电区浮空，同时接触两个电极的导电区报错（见“权重场求解”第 4 步）；
- 介质部分一律取真空介电常数 $\varepsilon_0$：`DevsimMesh._regions` 把所有区域材料换成 `"gas"`（`n_i = 1e-9`），掺杂换成 `Acceptors = "0"`、`Donors = "1"`，权重势与材料无关。

所以“按电阻率换材料”在代码里的做法是：低电阻率或未耗尽的节点当作导体并入电极，其余（包括耗尽的半导体）当作介电常数为 $\varepsilon_0$ 的介质。`weighting.take_conductors_into_electrodes` 实现这一步。

一个读出电极重复排成一行（`read_out_contact` 只列一项、`read_ele_num > 1`）时，网格只画一个单元。权重势在这个单元左右各拼 $s$ 个单元的一行上求一次，代码按全耗尽器件中权重势随距离衰减的估计取初始的 $s$：

$$s_0 = \Bigl\lceil \frac{d}{\pi\,p}\,\ln\frac{2}{\delta} \Bigr\rceil \tag{16}$$

其中 $d$ 为 `l_z`，$p$ 为 `p_x`（均为 $\mu\text{m}$），$\delta$ 为 `weighting_tolerance`；远离电极处权重势按 $\exp(-\pi x/d)$ 衰减，行端的反射使该处加倍（`cells_to_fall_off` 的注释）。

同一个解给出该条到其余各电极的单位条长互容：

$$C_j = \frac{\varepsilon_r\,|Q_j|}{V_1} \tag{17}$$

其中 $Q_j$ 为第 $j$ 个电极上的接触电荷，$V_1 = 1\ \text{V}$ 为读出电极上置的电压，$\varepsilon_r$ 为器件材料的相对介电常数（解在 $\varepsilon_0$ 中求得，再乘回）；二维网格上 $Q_j$ 单位 $\text{C/cm}$、$C_j$ 单位 $\text{F/cm}$，一维网格上为 $\text{C/cm}^2$ 与 $\text{F/cm}^2$，三维为 $\text{C}$ 与 $\text{F}$。离读出条 $k$ 个位置的左右两条合为一个电极 `neighbour<k>`。不成行的器件也按式 (17) 求每个读出电极到其余电极的电容；导电区已并进电极，这就是耗尽部分的电容，读出取它作结电容。

式 (15)、(17) 在 $\varepsilon_0$ 中求解、再乘回一个 $\varepsilon_r$，只在电极之间的电力线全在同一种介质里时严格成立，平板器件即是。条间的电力线有一部分经表面的氧化层与空气，这部分没有按它们自己的介电常数计，条间电容有偏。各区域用自己介电常数的做法见“分区域求解”第 8 条；TCAD 导入的场已经这样求（“TCAD 场的导入”第 5 步），没有这项偏差。

阻性电荷共享层（器件文件有 `resistive_layer`）是连续的一片导体，对漂移的载流子是一个平面电极：权重势只求一个，是层所在的接触 `resistive_layer.contact` 置 $1$、其余电极置 $0$ 的解，在器件自己的网格上按式 (15) 求得，一维网格上即平板的权重势。RC 格点不各求权重势；总的感应电流落到哪几个 RC 格点由 [current.md](current.md) 按载流子的横向位置分配。器件文件有 `resistive_layer` 而 `resistive_layer.contact` 缺失、为 `null` 或空串时，`assets.weighting_contacts` 抛出 `ValueError`，写明器件名和这个键。

### 导电区的划分

求解后，代码按每个节点的电阻率与耗尽程度判定它在该偏压下是否导电：

$$\text{导电} \iff \rho < \rho_0 \ \ \text{或}\ \ \bigl(|N_{\text{net}}| > 0 \ \text{且}\ n_{\text{maj}} > 0.5\,|N_{\text{net}}|\bigr), \qquad \rho = \frac{1}{q(\mu_n n + \mu_p p)} \tag{18}$$

其中 $\rho$ 为电阻率（$\Omega\cdot\text{cm}$），$\rho_0$ = `RESISTIVITY` $= 10\ \Omega\cdot\text{cm}$，$n_{\text{maj}}$ 为多子浓度（$N_{\text{net}} > 0$ 的 n 型节点取 $n$，$N_{\text{net}} < 0$ 的 p 型节点取 $p$），`UNDEPLETED` $= 0.5$ 为每个净掺杂离子对应的多子数阈值：第二条判多子是否还在、未被耗尽，从别处溢入的少子不算，少子只经第一条的电阻率计入，$q$ 取 `1.602176634e-19` C。无净掺杂的节点只看电阻率。DEVSIM 求解的场用节点零场迁移率 `ElectronLowFieldMobility`、`HoleLowFieldMobility`（见式 (4) 下的说明）；TCAD 导入的场用文件里每个节点的 `eMobility`、`hMobility`。实现为 `conductive.conductive`，判定结果写成 `Conductive_<V>V.pkl`，同时用于式 (15) 与 [current.md](current.md) 的“已收集”判定（`DevsimField.get_conductive`）。

$\rho_0$ 是固定的，不随信号频率变：电阻率为 $\rho$ 的区域在 $\omega\varepsilon\rho \ll 1$ 时才像导体（硅在 $\rho_0$ 处 $\varepsilon\rho \approx 10\ \text{ps}$），判据不看 $\omega$。按第二条并进电极的高阻未耗尽体区，它的频率依赖由式 (19) 的 $R_{\text{und}} \parallel C_{\text{und}}$ 补回。

### 器件电路参数

器件在电子学网表中表示为电容、电阻与感应电流源组成的网络（`DeviceCircuit`）。每个读出电极 `<e>` 的耗尽层电容 $C_{\text{dep}}$ 接在 `<e>_pad` 与耗尽层背面的节点 `undepleted` 之间，感应电流源与它并联；所有读出电极共用这一个 `undepleted` 节点。未耗尽体区为 $R_{\text{und}} \parallel C_{\text{und}}$，接在 `undepleted` 与地之间。可选的偏置电阻 $R_{\text{bias}}$ 从 `<e>_pad` 接地，可选的耦合电容 $C_{\text{c}}$ 接在 `<e>_pad` 与读出端 `<e>_port` 之间。

结电容 $C_{\text{dep}}$ 由 `junction_capacitance` 依次取：器件文件 `capacitance_pF`（实测值）、场在该偏压给出的电容、`Detector.capacitance` 的平行板估计（读出面积除以 `depletion_depth`，缺省 `l_z`）；三者都没有时抛出 `ValueError`。场电容是权重场按式 (17) 存下的 `Capacitance_<V>V.json` 的 `total` 乘 `area_factor`：常规器件每个读出电极取自己的，有 `resistive_layer` 的器件取 `resistive_layer.contact` 的那一个；DEVSIM 求解的场与 TCAD 导入的场都写这个文件。场节点在该偏压没有权重场时，结电容取平行板估计。

$C_{\text{dep}}$ 是读出网表里一条支路的参数，不是器件端口上量到的电容。它与权重场同源：未耗尽的导电节点并进电极后，式 (17) 给出耗尽部分的几何电容，网表把它与未耗尽体区的 $R_{\text{und}} \parallel C_{\text{und}}$ 串联，平板下这个网络与 Riegler 的含时权重场 [10] 等价。LCR 表量的、`saved_point.capacitance` 与 `loop_section` 的小信号解给出的，是整个器件的端口导纳

$$Y(\omega) = G_p + j\omega C_p, \qquad \omega = 2\pi f \tag{18a}$$

中的并联等效电容 $C_p(f)$，写进 `<V>V.cv.json` 与 CV 图。串联网络在端口上是

$$C_p = C_\infty + \frac{C_{\text{dep}} - C_\infty}{1 + (\omega b)^2}, \qquad C_s = C_{\text{dep}}\,\frac{1 + \omega^2 a^2}{1 + \omega^2 a b}, \qquad G_p = \frac{\omega^2 C_{\text{dep}}\,(b - a)}{1 + (\omega b)^2} \tag{18b}$$

其中 $a = R_{\text{und}} C_{\text{und}} = \varepsilon\rho$，$b = R_{\text{und}}(C_{\text{und}} + C_{\text{dep}}) = \varepsilon\rho\,d/w$，$C_\infty = C_{\text{dep}} C_{\text{und}}/(C_{\text{dep}} + C_{\text{und}}) = \varepsilon A/d$，$C_s = -1/(\omega\operatorname{Im}(1/Y))$ 为串联等效电容，$w$ 为耗尽宽度，$d$ 为器件厚度，$\rho$ 为未耗尽体区的电阻率。$\omega b \ll 1$ 时 $C_p = C_s = C_{\text{dep}}$；$w/d > 0$ 固定、$\omega \to \infty$ 时二者趋于 $\varepsilon A/d$，$C_p$ 在 $\omega b \gg \sqrt{d/w}$ 时到，$C_s$ 在 $\omega a \gg 1$ 时到；全耗尽后 $w = d$、$a = b$，这个平板网络的 $C_p = C_s = C_{\text{dep}} = \varepsilon A/d$，与频率无关。

没有缺陷的器件里，DEVSIM 的小信号解电荷守恒，$C_p$、$G_p$ 物理上准确，含未耗尽体区的 RC 色散（式 (18b)）与近零偏的扩散电容。`HPK-Si-PiN` 在未耗尽的 $2\ \text{V}$、$4\ \text{V}$ 上（这里取频率用的 $b$ 按体区均匀掺杂的电阻率算，式 (18b) 的网络用积分得到的 $R_{\text{und}}$），$\omega b \le 0.03$ 的 $C_p$ 与权重场的 $C_{\text{dep}}$ 差不到 $1\%$，$\omega b$ 从 $0.01$ 到 $100$ 的 $C_p$、$C_s$ 与式 (18b) 差不到 $4\%$；全耗尽的 $20\ \text{V}$ 上各频率 $C_p = C_s$，与 $\varepsilon A/d$ 差不到 $1\%$。这两个偏压在 $\omega b = 30$ 处的 $G_p$ 分别是式 (18b) 的 $1.36$ 倍与 $1.66$ 倍，单位面积的 $G_p/A$ 比按直流空穴电导率 $\sigma(x)$ 逐层串联的单位面积导纳的实部 $\operatorname{Re}\!\left[\left(1/(j\omega c_{\text{dep}}) + \int \mathrm{d}x/(\sigma + j\omega\varepsilon)\right)^{-1}\right]$ 分别大 $4.49\%$ 与 $6.02\%$，$c_{\text{dep}} = C_{\text{dep}}/A = \varepsilon/w$：这个器件背面 $p/p^{+}$ 处的电导率是渐变的，两层的集总网络不描述它。

打开静态代数缺陷模型（`physics_irradiation.py`）的器件里，缺陷占据率 $f_i$ 是 $n$、$p$ 的代数函数（式 (11)），没有单独求解它随时间变化的方程 $\partial f_i/\partial t$。小信号下缺陷电荷 $\hat\rho_t$ 跟着载流子变，却没有电流为它供给电荷，总电流不再无散：

$$\nabla\cdot(\hat{\mathbf J} + s\,\hat{\mathbf D}) = s\,\hat\rho_t \neq 0, \qquad s = j\omega \tag{18c}$$

这类含冻结缺陷的器件仍可请求小信号 CV。陷阱电荷没有对交流扰动做出响应时，应将输出与权重场静电容对照。

未耗尽体区按 Riegler 的集总 $R \parallel C$ 模型 [10] 处理，一维、二维、三维器件用同一组式子 [22]。场给出比电阻 $r$ 与比电容 $c$（单位面积），电路乘器件面积 $A$：

$$R_{\text{und}} = \frac{r}{A}, \qquad C_{\text{und}} = c\,A, \qquad c = \frac{\varepsilon}{W_{\text{und}}} \tag{19}$$

$$\text{1D:}\quad r = \sum_{k} w_k\,\bar\rho_k, \quad W_{\text{und}} = \sum_k w_k; \qquad \text{2D、3D:}\quad r = \frac{1}{S}\sum_{i} \rho_i\,V_i, \quad W_{\text{und}} = \frac{1}{S}\sum_i V_i \tag{19a}$$

其中：

- 体区节点的条件是有净掺杂、$n_{\text{maj}} > 0.5|N_{\text{net}}|$（多子同式 (18)）且 $\rho \ge 10\ \Omega\cdot\text{cm}$（电极下的重掺杂层不算）；
- 1D：求和遍及相邻两节点都属于未耗尽体区的网格区间 $k$；$w_k$ 为区间宽度（cm），$\bar\rho_k$ 为两端节点电阻率的平均（$\Omega\cdot\text{cm}$）；
- 2D、3D：求和遍及未耗尽体区节点 $i$；$V_i$ 为节点体积（DEVSIM 的 `NodeVolume`，2D 为 $\text{cm}^2$，3D 为 $\text{cm}^3$），$\rho_i$ 为节点电阻率；$S$ 为网格在电极平面内的跨度（2D 为横向宽度 cm，3D 为横向面积 $\text{cm}^2$）；$W_{\text{und}}$ 为未耗尽层的平均厚度；
- $r$：$\Omega\cdot\text{cm}^2$；$c$：$\text{F/cm}^2$；$\varepsilon$：区域参数 `Permittivity`，$\text{F/cm}$；
- $A$：1D 取 `area_factor`，2D、3D 取 $l_x l_y$，$\text{cm}^2$。

全耗尽时 $W_{\text{und}} = 0$，`undepleted` 节点直接接地。器件文件可以用 `undepleted_resistance_ohm` 与 `undepleted_capacitance_pF` 成对给定 $R_{\text{und}}$、$C_{\text{und}}$，优先于场。

一维的集总模型是精确的。二维、三维中共用节点只保留所有电极同相的那一部分，对所有电极信号之和是精确的，对单个电极在成形时间远大于 $\max(\tau_0, 2\tau_r)$ 时趋于精确，对相邻电极的信号不准（$\tau_r = \varepsilon\rho$，$\tau_0 = \tau_r\,l_z/d_0$，$d_0 = l_z - W_{\text{und}}$ 为耗尽深度）。二维、三维器件有未耗尽层时，组装器件电路的一步打印一条警告，给出偏压、$d_0$、$\tau_r$ 与 $\tau_0$，说明偏压过低、未耗尽层的集总参数对相邻电极不准。

条形电极行（一个读出电极重复排布、没有 `resistive_layer` 的器件，`field_circuit` 读 `Capacitance_<V>V.json`）中，相隔 $k$ 个位置的两条之间接电容 $C_k = \tfrac12 C_{\text{neighbour}k}\,L$，$k \le$ `neighbours_coupled`，$L$ 为条长 `l_y`（换成 cm）；每条接到 `undepleted` 的电容为 $C_{\text{total}}L$（或 `capacitance_pF`）减去它到行内其他条的互容之和，行端的条只算它实有的邻条；行里有一条的这份电容不大于零时抛出 `ValueError`。只为击中条附近的一段条搭电路时（`part_of_row`），每根条仍按它在整行里的位置取这份电容，段外的条在虚地上：段内一根条到段外各条的互容接在这根条与地之间（`C<条>_left_out`），段外各条接到 `undepleted` 的电容之和接在 `undepleted` 与地之间（`C_undepleted_rest`）。

阻性电荷共享层（`resistive_layer`）把层切成宽为间距的 RC 格点，每个 RC 格点是一个节点，经耗尽层电容接到 `undepleted`；相邻 RC 格点之间接层电阻：

$$C_{\text{node}} = c_A\,w\,l, \qquad R_{\text{row}} = \frac{R_\square}{l}\,w\,\Bigl(1 - \frac{m}{2}\Bigr), \qquad R_{\text{grid}} = R_\square\,\frac{w_\parallel}{w_\perp}\Bigl(1 - \frac{m}{2}\Bigr) \tag{20}$$

其中 $c_A = C_{\text{dep}}/(w\,l)$ 为单位面积耗尽层电容（$\text{F/m}^2$，$C_{\text{dep}}$ 为一个 RC 格点的结电容）；$w$、$l$ 为 RC 格点宽度（`p_x`）与条长（`l_y`），$\text{m}$（网格中为 `p_x`、`p_y`）；$R_\square$ 为方块电阻，$\Omega$；$m \in \{0, 1\}$ 为这对 RC 格点中位于电极下的个数（电极从 RC 格点边缘开始，离邻 RC 格点中心半个 RC 格点）；网格中 $w_\parallel$、$w_\perp$ 为沿电阻方向与垂直方向的 RC 格点宽度。电极下的 RC 格点并成一个节点；给出 `coupling` 时电极经介质耦合到层上，层在电极下连续，每个 RC 格点到电极的电容为 $\varepsilon_0\varepsilon_r w l / t$（$t$ 为 `coupling.thickness`，器件文件里以 $\mu\text{m}$ 给出，代码换成 m）。耦合与接地只取 `resistive_layer.coupling` 与 `resistive_layer.grounded`；器件文件同时写了顶层 `bias_resistance_ohm` 或 `coupling_capacitance_pF`（不为 `null`）时，`device_row` 与 `device_grid` 抛出 `ValueError`。

方块电阻 $R_\square$ 取器件文件 `resistive_layer.sheet_resistance`，没有时由铝注入 4H-SiC 层的模型算出 [11]：

$$R_\square = \frac{1}{q\,p\,t\,\mu}, \qquad N = \frac{D}{t}, \quad N_A = N\,a(T_a), \quad N_D = N\,\frac{\langle N_D\rangle}{10^{20}}, \quad \mu = \frac{\langle\mu_H\rangle}{\mu_{\text{drift}}(300\,\text{K}, 10^{20})}\,\mu_{\text{drift}}(T, N) \tag{21}$$

$$a(T_a) = \min\!\Bigl[1,\ \exp\Bigl(b + \frac{s}{k_B T_a}\Bigr)\Bigr] \tag{22}$$

其中：

- $D$：注入剂量 `implanted`，$\text{cm}^{-2}$；$t$：层厚 `thickness`（$\mu\text{m}$，代码换成 cm）；$N$：注入浓度，$\text{cm}^{-3}$；
- $a$：退火后成为受主的比例；$T_a$：退火温度 `anneal`（$^\circ\text{C}$，代码加 $273.15$ 换成 K）；$s$、$b$：$\ln(N_A/10^{20})$ 对 $1/(k_B T_a)$ 的线性拟合斜率（eV）与截距，拟合点为文献表 1、2 在 $1675$、$1775$、$1825\ ^\circ\text{C}$ 的三组测量；$k_B = 8.617333262\times10^{-5}\ \text{eV/K}$；
- $\langle N_D\rangle$、$\langle\mu_H\rangle$：三组测量的补偿施主浓度与霍尔迁移率的平均；$\mu_{\text{drift}}$：`Material("SiC").cal_mobility` 的零场空穴迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$；
- $p$：自由空穴浓度，由 [model.md](model.md) 的 `free_holes("SiC", "Al", N_A, N_D, T)` 按不完全电离求得，$\text{cm}^{-3}$；$T$：器件温度，K。

近似：退火温度在 $1675$–$1825\ ^\circ\text{C}$ 以外时，式 (22) 是外推（代码注释举例 sicar3 的 $1500\ ^\circ\text{C}$）。

### 解析场

`simple.py` 给出一维漂移场配上平板、条/像素、三维柱电极权重势的闭式 toy 场，接口与 `DevsimField` 的查询方法同名。

线性耗尽场（`LinearDepletionField1D`，代码注释称仿照 Allpix² [12]）：

$$E_z(z) = \operatorname{sgn}(V)\,\max\!\Bigl[0,\ \frac{|V| - V'_d}{d_{\text{eff}}} + \frac{2V'_d}{d_{\text{eff}}}\Bigl(1 - \frac{s}{d_{\text{eff}}}\Bigr)\Bigr]\times10^4 \tag{23}$$

$$d_{\text{eff}} = \begin{cases} d\sqrt{|V|/|V_d|}, & |V| < |V_d| \\ d, & |V| \ge |V_d| \end{cases}, \qquad V'_d = \min(|V_d|, |V|) \tag{24}$$

其中 $E_z$ 单位 $\text{V/cm}$（$10^4$ 由 $\text{V}/\mu\text{m}$ 换算），$V$ 为偏压，$V_d$ 为全耗尽电压（V），$d$ 为厚度（$\mu\text{m}$），$s = d - z$（`deplete_from_implants=True`，缺省）或 $s = z$，$z$ 先截到 $[0, d]$。$V \ge 0$ 时 $\operatorname{sgn}(V) = +1$。低于全耗尽电压时 $s > d_{\text{eff}}$ 的区域场为零，即未耗尽区。三种解析场的掺杂取常数 `doping_cm3`（缺省 $10^{12}\ \text{cm}^{-3}$），俘获率恒为 $0$。

平板（`AnalyticPlanarField`）：$\phi_w = z/d$（$z$ 截到 $[0, d]$），位置在 $[0, l_x]\times[0, l_y]$ 以外时 `get_w_p` 抛出 `ValueError`；电场为式 (23)。

条与像素（`AnalyticStripPixelField`）：电极为宽 $a$ = `pitch_x_um`、长 $b$ 的矩形（像素 $b$ = `pitch_y_um`；条依次取 `sensor_y_um`、`pitch_y_um`、`pitch_x_um`），权重势为两接地平板间矩形电极的镜像级数 [18]：

$$\phi_w = \frac{1}{2\pi}\Bigl\{F(x, y, u) - \sum_{n=1}^{N}\bigl[F(x, y, 2nd - u) - F(x, y, 2nd + u)\bigr]\Bigr\} \tag{25}$$

$$F(x, y, u) = \sum_{\pm,\pm} (\pm)(\pm)\arctan\frac{x_\pm\,y_\pm}{u\,\sqrt{x_\pm^2 + y_\pm^2 + u^2}}, \qquad x_\pm = x \pm \tfrac{a}{2},\ y_\pm = y \pm \tfrac{b}{2} \tag{26}$$

其中 $(x, y)$ 为相对电极中心的位置（$\mu\text{m}$），$u = d - z$ 为到电极平面的距离，$N$ = `weighting_series_terms`（缺省 `100`）；$F$ 中 $(x_+, y_+)$ 与 $(x_-, y_-)$ 两项取正、交叉两项取负；结果截到 $[0, 1]$。只列一个读出电极（`central_electrode`）时电极中心在器件中央，否则按电极序号排成 `round(l_x / p_x)` 列。

三维柱（`AnalyticColumn3DField`）：在 $W\times H$ 的矩形单元（缺省 $2p_x \times 2p_y$）内用零边界的正弦级数求二维解，忽略 $z$。权重势为读出柱上 49 个源点平均的格林函数，按柱面一点 $(x_r + r_c, y_r)$ 归一；电势为权重势与均匀空间电荷解的叠加，两者都是矩形区域上 Dirichlet 问题的本征函数展开 [19]：

$$\mathcal{G}(x, y) = \sum_{m,n=1}^{M}\frac{4}{WH}\,\frac{\overline{\sin k_m x_s \sin k_n y_s}}{k_m^2 + k_n^2}\,\sin k_m x\,\sin k_n y, \qquad \phi_w = \frac{\mathcal{G}(x, y)}{\mathcal{G}(x_r + r_c, y_r)} \tag{27}$$

$$u_1 = \sum_{m,n\ \text{奇}}\frac{16}{\pi^2 mn\,(k_m^2 + k_n^2)}\sin k_m x\,\sin k_n y, \qquad P = u_1 - \frac{u_1(x_r + r_c, y_r)}{\mathcal{G}(x_r + r_c, y_r)}\,\mathcal{G} \tag{28}$$

$$\psi = -V\phi_w + \frac{qN}{\varepsilon_0\varepsilon_r}\,P, \qquad \mathbf{E} = \Bigl(V\nabla\phi_w - \frac{qN}{\varepsilon_0\varepsilon_r}\nabla P\Bigr)\times10^4 \tag{29}$$

其中 $k_m = m\pi/W$、$k_n = n\pi/H$（$\mu\text{m}^{-1}$），$M$ = `series_terms`；源点为柱心与半径 $0.35r_c$、$0.65r_c$、$0.9r_c$ 上的 8、16、24 点；$(x_r, y_r)$ 为读出柱位置（缺省单元中心），$r_c$ 为柱半径（$\mu\text{m}$）；$N$ 为 `doping_cm3`，$\varepsilon_r$ 缺省 `11.9`；$\psi$ 单位 V，$\mathbf{E}$ 单位 $\text{V/cm}$（$q N/(\varepsilon_0\varepsilon_r)$ 先按 SI 算出再乘 $10^{-12}$ 换成 $\text{V}/\mu\text{m}^2$）。位置先截到单元内；读出柱内 $\phi_w = 1$，接地柱（缺省四角）内 $\phi_w = 0$，其余截到 $[0, 1]$。

`strip_pixel_field_from_detector` 按小写的 `det_model` 选场：含 `"3d"` 用三维柱，含 `"planar"` 或等于 `"lgad"` 用平板，含 `"strip"` 或 `"pixel"` 用条/像素（含 `"pixel"` 为像素），其余抛出 `ValueError`。

## 算法

### 内置常数

下表的量写在代码里。“键”一列写明器件文件里能否改它。

| 常数 | 取值 | 单位 | 位置与含义 | 键 |
| --- | --- | --- | --- | --- |
| `q`（`ElectronCharge`） | `1.602176634e-19` | C | `CreateGlobalConstant`（取自 `core/model/constants.py`），DEVSIM 方程 | 无 |
| `k` | `1.380649e-23` | J/K | 同上（取自 `core/model/constants.py`） | 无 |
| `eps_0` | `8.8541878128e-14` | F/cm | 同上（取自 `core/model/constants.py`），及各材料 `Permittivity` | 无 |
| `T0` | `300.0` | K | 同上，区域参数 | 无 |
| `vel_mean` | `1e7` | cm/s | 缺陷俘获的热速度 $v_{\text{th}}$（除 HPTM 外） | 无 |
| `taun`, `taup` | Si `7e-3`/`7e-3`；SiC `2.5e-6`/`0.5e-6`；Diamond `5.6e-7`/`2.4e-7` | s | `SRH_LIFETIME` | 无 |
| `n1`, `p1` | $n_i$ | $\text{cm}^{-3}$ | SRH 陷阱取本征能级 | 无 |
| `n_i`（`gas`） | `1e-9` | $\text{cm}^{-3}$ | 权重场介质 | 无 |
| `F_sat` | `1e5` | V/cm | `TAT_SATURATION_FIELD` | `parameter: {"name": "F_sat", ...}` |
| `F_gamma` | `3.9e4` | V/cm | 式 (8) | 无 |
| `EDGE_FIELD` 偏移 | `1` | V/cm | 电离系数中 $|E| + 1$ | 无 |
| 缺陷能量换算 `e` | `1.602176634e-19` | J/eV | `CreateIrradiation` | 无 |
| `CONDUCTOR_PERMITTIVITY` | `1e10` | 无 | 式 (15)，DEVSIM 与 TCAD 权重场 | 无 |
| `RESISTIVITY` | `10.0` | $\Omega\cdot\text{cm}$ | 式 (18) | 无 |
| `UNDEPLETED` | `0.5` | 无 | 式 (18) | 无 |
| `ELEMENTARY_CHARGE_C` | `1.602176634e-19` | C | `conductive.py`（本地别名 `ELEMENTARY_CHARGE`）、`simple.py` | 无 |
| 接触 $n_0$ 偏移 | `1e-10` | $\text{cm}^{-3}$ | 欧姆接触浓度 | 无 |
| 最小偏压步长 | `1e-7` | V | 偏压扫描放弃条件 | 无 |
| 电流平衡容差 `BALANCE_TOLERANCE` | `1e-4` | 无 | 偏压扫描每步与单点电容的电流平衡 | 无 |
| 电流平衡下限 `BALANCE_FLOOR` | 各维均为 `1e-18` | 1D $\text{A/cm}^2$、2D $\text{A/cm}$、3D A | 以 DEVSIM 原始接触电流的单位计入容差，允许舍入噪声 | 无 |
| 最小注量步长 | `1e-7` 倍目标注量 | $\text{cm}^{-2}$ | 初值里升注量的放弃条件 | 无 |
| 行单元扩展倍数 | `1.5`，上限 `2` 倍 $s_0$ | 无 | 权重场单单元拼接 | 无 |
| 单元宽度容差 | `1e-6` 倍 `p_x` | 无 | `createRowOfCells` | 无 |
| 节点重合容差 | `1e-9` 倍网格跨度 | 无 | `createRowOfCells`、`take_conductors_into_electrodes` | 无 |
| `STEP` | `1.0e-5` | cm | `gradient` 中心差分步长 | 无 |
| 三维规则化箱数 | `x: 30`, `y: 30`, `z: 30` | 个 | `interpolate_3d` | `field_interpolation_bins` |
| IDW 近邻数、幂次、零距离 | `8`、`2`、`1e-15` | 个、无、cm | `_idw_grid_3d` | 无 |
| TCAD 介电常数 | Silicon `11.9`、SiliconCarbide `9.76`、Oxide `3.9`、Nitride `7.5`、Oxynitride `5.7`（介于 Oxide 与 Nitride 之间、随含氮量近似线性，取中点）、SRO `5.0`（硅富氧化物，介于 Oxide 与 Silicon 之间，按线性混合取氧化物里约含 14% 体积的硅）；Aluminum、Tungsten 为导体；Oxynitride、SRO 不是测量值 | 无 | `tcad.PERMITTIVITY`、`METALS` | 无 |
| TCAD 电极钳位系数 | `1e20` | 无 | `set_up_weighting` 的 `Hold` | 无 |
| TCAD 权重场收敛 | 绝对 `1e-6`、相对 `1e-6`、`20` 次 | 无 | `solve_weighting` | 无 |
| `DEFAULT_RELATIVE_PERMITTIVITY` | `11.9` | 无 | `simple.py` 三维柱 | `relative_permittivity` |
| 解析场掺杂 | `1.0e12` | $\text{cm}^{-3}$ | `simple.py` | `input_doping` |
| `VACUUM_PERMITTIVITY_F_M` | `8.8541878128e-12` | F/m | 阻性层耦合电容 | 无 |
| 铝注入参考层 | 浓度 `1e20` $\text{cm}^{-3}$、厚 `300e-7` cm、测量温度 `300.0` K、表 `ANNEALED` | 见左 | `implanted_aluminium.py` | 无 |

求解器的收敛设置 `SOLVER` 可由器件文件 `field.solver` 改写，见 [接口](#求解器设置-solver)。

### 网格

网格属于 `field`：器件文件里没有 `mesh` 段，几何（各层厚度、材料、电极在哪一面）是器件的固有性质；用哪一套网格由 `field` 段的设置指定。

1. **取坐标轴**：`mesh_axes` 给出存盘坐标对应的器件轴：1D 为 `("z",)`；2D 为 `("x", "y")`（所选网格在横向 $x$-$y$ 平面）或 `("z", "x")`；3D 为 `("x", "y", "z")`（所选网格由 `sde` 生成）或 `("z", "x", "y")`。DEVSIM 内部长度单位为 cm。
2. **建网格**（`DevsimMesh.mesh_define`）：求单单元拼接的权重场时（$s > 0$）调用 `createRowOfCells`；否则 1D 用所选一维网格的 `mesh_line`、`region`、`contact`；2D 用所选的 Gmsh 网格文件或内置二维网格（`mesh_line`、`region`、`contact`）；3D 一律读 Gmsh 网格文件。`dimension` 不是 1、2、3 时抛出 `ValueError`。建网格之前先核对器件 JSON 里有没有这套网格：1D 要 `mesh.1D_mesh`，3D 要 `mesh.gmsh_mesh`，2D 有 `mesh.gmsh_mesh` 时要它、否则要 `mesh.2D_mesh`。器件 JSON 没有 `mesh`、`mesh` 为 `null` 或 `{}`、或 `mesh` 里只有别的键（如 `mesh.mesher = "sde"`、`mesh.tcad_mesh.file`，它们描述的是外部 TCAD 网格）时，抛出 `ValueError`，写明器件名、缺的完整键名与 `mesh` 里实际写了什么，提示补上这套网格或改用 `raser field <器件> -ext=<TCAD_FILE>` 导入；这套网格缺 `mesh_line`、`region`、`contact`（Gmsh 网格为 `file`、`region`、`contact`）中的键时，抛出 `ValueError`，列出缺的完整键名（如 `mesh.1D_mesh.contact`）。Gmsh 网格文件不存在时的报错见 [device.md](device.md) 的 `Detector.file`。各区域的名字由网格自己起，与器件名无关；Gmsh 网格文件里物理组的名字写在 `gmsh_name`。代码里没有“主区域”：参数、掺杂、方程、存盘都按区域逐个建，见[分区域求解](#分区域求解)。
3. **权重场的材料与掺杂**：求权重场时 `_regions` 把每个区域材料换成 `"gas"`（内置 2D 网格里的 `"air"` 区域保留；Gmsh 网格不保留），`setDoping` 把掺杂换成 `Acceptors = "0"`、`Donors = "1"`。
4. **掺杂**：`Acceptors` 取 `doping.Acceptors`，有 `doping.Acceptors_ir` 时以 `+` 相接；`Donors` 同理；`NetDoping = Donors - Acceptors`。HEMT 器件（`hemt_physics.transport_model == "drift_diffusion_v1"`）不求权重场时，掺杂只建在 `AlGaN_barrier`、`GaN_buffer` 两个区域上，各取 `doping.by_region.<区域>` 的值，那里没写的取 `doping` 里的同名键，都没写取 `"0"`；有 `Acceptors_ir`、`Donors_ir` 时同样先取区域里的、再取 `doping` 里的，以 `+` 相接。HEMT 的顶层 `doping` 只允许 `Acceptors`、`Donors`、`Acceptors_ir`、`Donors_ir`、`by_region` 五个键，写了别的键（包括大小写拼错的键名）抛出 `ValueError`；网格缺这两个区域、`by_region` 写了别的区域，或某个区域里写了这四个以外的键，也抛出 `ValueError`；`doping`、`by_region` 或 `by_region.<区域>` 不是映射，或掺杂值是 `null`、布尔值，抛出 `TypeError`；`drift_diffusion_v1` 遇到非零的 `Acceptors_ir`、`Donors_ir`（顶层或区域级）抛出 `NotImplementedError`，只有数值零放行。不求权重场的 1D 器件画 `plots/doping`。最后写出 `<det_name>.dat`（Tecplot）。
5. **HEMT 界面**：`hemt_physics.transport_model == "drift_diffusion_v1"` 时 2D 网格还加所选二维网格的 `interface`，没有界面时抛出 `ValueError`。
6. **单单元拼接**（`createRowOfCells`）：
   - 只支持非 `plugin` 的 2D 网格，否则抛出 `ValueError`；
   - 先建一个单元，读出其节点坐标（深度、横向）；单元宽度与 `p_x` 之差超过 $10^{-6}\,p_x$ 时抛出 `ValueError`；
   - 把单元沿横向复制 $2s + 1$ 份，坐标按 $10^{-9}$ 倍单元宽度取整后合并重合节点；合并后的节点数不等于 $(2s+1)N - 2s\,N_{\text{face}}$（$N_{\text{face}}$ 为一个侧面上的节点数）时抛出 `ValueError`，即两个侧面的节点必须一一对应；
   - 中间单元的读出电极保留原名；距中间 $k$ 个单元的两份读出电极合为 `neighbour<k>`；不读出的电极在所有单元上合为一个；整行一个区域，材料 `"gas"`，电极材料 `"metal"`。

### 分区域求解

网格里有几个区域就解几个区域，每个区域按自己的 `material` 处理，求解器不挑出其中一个。

1. **区域的类别**：`material` 为 `"Silicon"`、`"SiliconCarbide"`、`"Diamond"` 的是半导体区域；`"air"`、`"SiO2"` 的是绝缘区域。`"gas"` 不是网格里写的材料：它是求权重场时代码给半导体区域换上的电介质替身（第 8 条），器件文件的网格不写它。别的材料名在建网格后抛出 `ValueError`，写明器件名、区域名和材料名。
2. **参数**：`create_parameter` 对每个区域各调用一次，按该区域的材料写常数。
3. **掺杂**：`doping` 的表达式是坐标的函数，建在每个半导体区域上；绝缘区域没有掺杂。
4. **方程**：半导体区域解电势、电子、空穴，即式 (1)–(6)，辐照项、雪崩项、缺陷参数各区域各建一份；绝缘区域只解电势，$\nabla\cdot(\varepsilon\nabla\psi) = 0$。
5. **界面**：两个区域相接处由网格的 `interface` 列表（内置网格）或物理组（Gmsh 网格）给出。每个界面上电势连续、电位移法向分量连续。半导体与绝缘区域的界面上载流子没有通量；两个半导体区域的界面上电子、空穴浓度连续（同一种材料）。两种不同半导体之间的界面本页不处理，建方程时抛出 `ValueError`。
6. **电极**：电极属于它的 `region` 键所写的区域。半导体区域上的电极按接触类型（欧姆、肖特基）设电势和载流子；绝缘区域上的电极只设电势 $\psi = V$。
7. **不与任何东西相连的绝缘区域**：既没有界面也没有电极的绝缘区域，电势没有定解，建方程时抛出 `ValueError`，写明区域名。
8. **权重场**：半导体区域的材料换成 `"gas"`，只解电势，介电常数取原来那种半导体的值；`"air"`、`"SiO2"` 区域保持原样，用自己的介电常数；界面条件同第 5 条；电极一律设 $\psi_w$ 为 $1$ 或 $0$。
9. **存盘与读取**：存盘遍历所有区域；未耗尽层、导电节点只在半导体区域里找。读回 `<V>V.devsim` 后照同名的 `<V>V.parameters.json` 把参数设回去。

只有一个半导体区域、没有别的区域的网格，结果与此前逐点相同。带 `"air"` 区域的二维网格（`ITk-Si-strip`、`SCIPP-DJ-LGAD-3-strip`、`SiC_DC-RSD_strip`、`NJU-PiN` 的二维网格）此前不解空气里的电势，空气区域只用来放电极；现在空气里也解，表面附近的电场会变，这些网格要补上 `interface`。

`Su2020-Diamond` 的本征 2D 截面在金刚石两面各留 300 µm 绝缘自由边。网格里的 `air` 区域用于建立接触，未声明介质接口。截面的电容单位为 F/cm，乘电极宽度 0.4 cm 得器件估算值。按 16 mm² 电极面积与 300 µm 厚度计算，1D 平行板参考值为 2.692 pF。计算结果包含截面内边缘场，方形电极的其余边缘和角部需要三维模型。

HEMT 器件仍由 `run_hemt_transport` 自己处理它的区域和异质结界面。它的 `create_parameter` 转交 `hemt_material_params.initialize_hemt_materials`：按 `hemt_physics` 的 Al 组分 `al_mole_fraction`、势垒是否赝晶 `pseudomorphic_barrier`、是否 Ga 面 `ga_face` 和所选文献参数（`polarization_parameter_set` 取 `"ambacher_1999"` 或 `"lee_2002"`，`band_parameter_set` 另可取 `"ibbetson_2000_x034"`，只用于 $x = 0.34$）给 `AlGaN_barrier`、`GaN_buffer` 写入导带有效态密度 $N_c$、禁带、介电常数、导带偏移 `EcOffset_eV`、极化面电荷 `SigmaPol_C_cm2` 与肖特基势垒 `SchottkyPhiBn_eV`。这五个键都要写，两个开关只取 `true`、`false`。$N_c$ 按电子有效质量 $0.22\,m_0$ 算，只有 `"lee_2002"` 能带参数让 AlGaN 的有效质量随 $x$ 变；价带有效态密度 $N_v$ 固定为 $4.6\times 10^{19}\ \text{cm}^{-3}$。`eps_GaN`、`eps_AlGaN` 随 `polarization_parameter_set` 切换（`"lee_2002"` 下为 $10$ 与 $10 - 1.5x$），`SchottkyPhiBn_eV` 在各参数集下都取 Ambacher 的 $0.84 + 1.3x$。`al_mole_fraction` 与 `temperature` 须为数值，布尔值和数字字符串都抛 `TypeError`；缺键抛出 `KeyError`，开关不是布尔值抛出 `TypeError`；温度不是 `300` K、$x$ 不在 $[0, 1]$、`"ibbetson_2000_x034"` 用于 $|x - 0.34| > 0.002$、参数集名字不认得、两个区域的材料不是 `AlGaN`、`GaN` 时抛出 `ValueError`。材料参数模块本身支持 `ga_face` 为 `false`，但 `drift_diffusion_v1`（`run_hemt_transport`）当前只支持 Ga 面赝晶势垒：`ga_face` 或 `pseudomorphic_barrier` 取 `false` 时抛出 `NotImplementedError`。HEMT 器件不支持器件级 `parameter` 覆写，器件文件写了 `parameter` 时抛出 `NotImplementedError`。

### 偏压扫描与收敛

`solver_section.main` 求电场时按以下顺序执行：

1. **包装器件**：`Reading(Detector(...))` 记下求解期间读取的属性、键与网格文件哈希。器件文件有 `frequency` 时覆盖小信号频率；`area_factor` 缺省 `1.0`；器件文件 `"field"` 段的 `solver`（求解器设置）也在这里读，使它进入节点号。HEMT 器件转交 `run_hemt_transport`，它不读 `frequency`。转交前先读 HEMT 求解要读的键（`hemt_physics` 的 `transport_v1`、`al_mole_fraction`、`ga_face`、`pseudomorphic_barrier`、`polarization_parameter_set`、`band_parameter_set`、`polarization_spread_nm`；`mesh.2D_mesh`、`mesh.plugin`、`mesh.gmsh_mesh`；`doping` 及其 `by_region`、`Donors`、`Acceptors`、`Donors_ir`、`Acceptors_ir`；`area_factor`、`U_const`、`parameter` 的存在性；温度与维数），使它们进入节点号。其中 `transport_v1`、`mesh.2D_mesh`、`doping.by_region` 按整块 JSON 哈希计入，不逐子键追踪。
2. **建网格与常数**：见上节；`create_parameter` 写入温度与材料常数、可选 `parameter`、节点模型 `U_const`。
3. **辐照与雪崩**：有 `irradiation` 块且不求权重场时启用辐照项；注量取 `field.irradiation_flux`，为 `null` 时取 `irradiation.irradiation_flux`。`has_avalanche` 为真时建雪崩项，模型取 `Detector.avalanche_model`（器件文件不写时为材料缺省模型）。
4. **电路**：在 `bias.electrode` 上接电压源 `V1`（初始直流 `0`，交流幅值 `ac.real`、`ac.imaginary`）。IV 扫描保持电源直流值为 `0`，器件偏压由同名的器件级参数设置。CV 扫描在每个曲线点的直流和电流平衡通过后，将电源设置到该偏压再求小信号电容。
5. **初值**（`loop_section.initial_solver`）：先只解泊松方程，载流子取本征分布 $n = n_i e^{\psi/V_T}$、$p = n_i^2/n$，用 `initial` 的容差直流求解；再以本征浓度为初值建立式 (1)–(6) 并求解；然后删去本征载流子模型。启用辐照项时，式 (1)–(6) 先在注量为 $0$ 下求解，再把注量逐步升到目标值 $\Phi$：各缺陷的浓度参数 `N_t_irr_<缺陷>` 取 $g_{\text{int}}\Phi_k$，每步以上一步的解为初值，用 `initial` 的容差直流求解。初始步长为 $\Phi\times$ `flux_step.initial`；一步成功，步长乘 `flux_step.increase_factor`，下一步超过 $\Phi$ 时截到 $\Phi$；一步报 `"Convergence failure"`，退回上一步的解，步长乘 `flux_step.decrease_factor` 后重试；步长小于 $10^{-7}\,\Phi$ 时抛出 `RuntimeError`，写明器件名和停下时的注量。只解泊松方程、建立式 (1)–(6)（启用辐照项时在注量 $0$ 下）这两次求解不重试，升注量途中报 `"Convergence failure"` 以外的错也不重试：DEVSIM 报的错都改抛 `RuntimeError`，写明器件名、出错的是哪一次求解和 DEVSIM 的原话，提示先查掺杂（表达式与数值）和重掺杂层两侧的网格；这几处不写 `last_solvable.dd`。
6. **零偏压**：在 $0\ \text{V}$ 求解并存盘，写 `0V.dd`、`0V.devsim`、`0V.parameters.json`，在 `node.json` 的 `solved.potential` 记 `0.0`。这一步也不重试：DEVSIM 报错或电流不平衡（第 9 步）时先在场节点目录写出出错时的状态 `last_solvable.dd`，再改抛 `RuntimeError`，写明器件名、“0 V 求解”和 DEVSIM 的原话或不平衡的各接触电流。
7. **目标与停点**：目标偏压 $V_g$ 取 `field.voltage`，为 `null` 时取 `bias.voltage`。一个场节点对应一个目标偏压；节点里存的中间偏压文件是升压到 $V_g$ 途中的存盘点。存盘点为 $\pm k\Delta_s$（$k = 1, \dots, \lfloor |V_g|/\Delta_s\rfloor$，$\Delta_s$ = `saved_voltage_interval`），末点不足 $|V_g|$ 时补上 $V_g$；曲线点同样按 `curve_voltage_interval` 生成。正负号随 $V_g$。间隔为 `0` 时抛出 `ValueError`。
8. **步进**：初始步长 $\Delta$ = `voltage_step.initial`，符号随 $V_g$。每步试探 $V_t = V_c + \Delta$；若 $|V_t|$ 超过最近的停点（$V_g$、下一个存盘点、下一个曲线点中绝对值最小者），把 $V_t$ 截到该停点。
9. **单步求解**（`loop_solver`）：初值取上一个解，电子、空穴浓度不低于最小正规浮点数；已有两个解时电势按两点线性外推到 $V_t$。设偏压后用 `voltage_step` 的容差直流求解。求电场时，带电子和空穴连续性方程的各接触电流 $I_c = I_{n,c} + I_{p,c}$（DEVSIM 原始值，未乘 `area_factor`）须满足 $\left|\sum_c I_c\right| \le 10^{-4}\cdot\tfrac12\sum_c |I_c| + B_d$，其中 $B_d$ 为对应网格维数的电流平衡下限。任一接触电流、电流和或绝对值之和的一半为非有限值时也拒绝这一步。

   启用雪崩时，直流失败按第 11 步缩步，以保持原有的直流求解路径。其余偏压扫描中的直流求解若报 `"Convergence failure"`，先回到上一个收敛偏压，用该解初始化 DEVSIM 的载流子时间历史。然后在同一试探偏压 $V_t$ 用 BDF1 演化载流子，时间步依次为 $10^{-13}, 10^{-11}, 10^{-9}, 10^{-7}, 10^{-5}, 10^{-3}$ s，电势在演化期间采用完整的牛顿更新。恢复对数阻尼后，以演化结果为初值再次求解直流。保存曲线点和场文件仍要求直流收敛且电流平衡。重试期间沿用电压源的设置。伪瞬态报 DEVSIM 错误时，按原来的直流收敛失败缩步。伪瞬态成功后若直流求解出错，按第 11 步处理。
10. **成功**（收敛且电流平衡）：$\Delta \leftarrow \Delta \times$ `increase_factor`。$V_t$ 是曲线点时记录电压、电流 $(I_n + I_p)\times$ `area_factor`（A），以及下节的电容、噪声。$V_t$ 是存盘点或 $V_g$ 时存盘，写 `<V_t>V.dd`、`<V_t>V.devsim`、`<V_t>V.parameters.json`，记入 `solved.potential`；到达 $V_g$ 即结束。
11. **失败**：单步求解出任何 DEVSIM 错误或电流不平衡时先写 `last_solvable.dd`，这一步的电压、电流和解都不记。报错信息含 `"Convergence failure"` 或 `"negative or zero value before update"`，或电流不平衡时，令 $\Delta \leftarrow (V_t - V_c)\times$ `decrease_factor` 后重试；其他 DEVSIM 错误原样抛出。$|\Delta| < 10^{-7}\ \text{V}$ 时停止：最后一次失败是电流不平衡的，抛出 `RuntimeError`，写明器件名、偏压、各接触电流、它们的和与容许值，指向 `last_solvable.dd`；否则抛出 `RuntimeError("Step size too small (less than 1e-7). Exiting loop.")`。
12. **收尾**：在 `node.json` 写 `read`，画 IV 曲线；CV 模式画 CV 与 $1/C^2$ 曲线；打开噪声开关时画噪声曲线。

### 建器件与求解两段

`solver_section.main` 分成建器件和求解两段；场节点的节点号由 `read_of` 的结果算出（见 [`stages/field`](../stages/field.md)），`read_of` 只做建器件那一段，导入 TCAD 场时连器件也不建。

1. **建器件**（`solver_section.build(kwargs)`）：做“偏压扫描与收敛”的第 1–4 步，不含第 5 步的初值求解，返回建好的器件（`Reading` 包着的 `Detector`、求解参数、DEVSIM 里的器件名）。这一段读完求解要从器件取的全部属性、键和网格文件，包括后面才用到的 `bias.voltage`、缺陷模型、迁移率模型和雪崩模型；求权重场时还包括 `read_out_contact`、`resistive_layer`、`p_x`、`l_z`、`read_ele_num`。
2. **只取读到的内容**（`solver_section.read_of(kwargs)`）：收和 `main` 相同的 `kwargs`，先按求电场、再按求权重场各建一次器件（HEMT 器件由它自己的输运求解器解、没有权重场，只建电场那一次；其余器件建权重场时出的错照常抛出），返回 `{"read": ..., "axes": [...]}`：`read` 是这几次建器件读到的内容之并，格式同 `node.json` 的 `read`；`axes` 同 `mesh_axes`。返回值只含数、字符串、`null`、列表和字典，可直接写成 json。它不写任何文件、不建目录、不求解。导入 TCAD 场时（`kwargs` 的 `input` 给出 TCAD 文件）不建器件，返回 `tcad.read_of` 读到的内容。
3. **求解**（`solver_section.main(kwargs)`）：先 `build`，再做第 5 步起的各步。HEMT 器件在 `build` 之后由 `run_hemt_transport` 求解。两种器件求解结束时都把 `Reading` 记下的内容与本次 `build` 结束时的比一遍；多出任何一项就抛出 `RuntimeError`，写明器件名和多读的属性或键：节点号按 `read_of` 读到的内容算，而 `read_of` 只跑 `build`，`build` 之后才读的内容不在节点号里。HEMT 器件在求解后向 `node.json` 写入 `axes` 与 `read`，但暂不写 `solved`，因此同参数重跑 `raser field` 会重新求解。
4. **补做子任务不改 `read`**：`read_of` 覆盖整套求解，所以在同一个节点上补做 IV 扫描、单点电容、权重场，`read` 都是同一份。

### 小信号电容与噪声

1. **扫描中的 CV**：CV 模式（`field` 段未单独打开 IV 扫描、单点电容或权重场子任务时的整套求解）在每个曲线点先 `circuit_alter` 到该偏压，再做频率 $f$ 的交流小信号求解：
   $$C = \frac{10^{12}}{2\pi f}\,\operatorname{Im}\frac{-I_{V1}}{V_{\text{ac}}}\times\texttt{area\_factor}\quad[\text{pF}]$$

   其中 $I_{V1}$ 为偏压电路节点 `V1` 上的交流小信号电流，复数（1D 为 $\text{A/cm}^2$，2D 为 $\text{A/cm}$，3D 为 A）；$V_{\text{ac}} =$ `ac.real` $+\,j\,$`ac.imaginary` 为复数交流激励（V）；$f$ 为频率（Hz）。$f$ 不是有限正数、或 $V_{\text{ac}}$ 不是有限的非零值时，在初值求解之前抛出 `ValueError`（`small_signal.settings`）；CV 模式检查这两项，只打开噪声开关时检查 $f$（`small_signal.frequency`）。交流求解给出的电流算不出有限的电容时抛出 `RuntimeError`（`small_signal.capacitance`，单点电容同）。
   结果画进 CV 图；`cv.json` 由下一步的单点电容写出。
2. **单点电容**（`saved_point.capacitance`，单点电容子任务）：读 `<V>V.devsim`（文件名用浮点格式，如 `200.0V.devsim`；不存在时抛出 `FileNotFoundError`，列出已有文件）；频率与激励照上一步检查，在读回存点之前。`.devsim` 只存网格、模型和解，不存参数，所以存盘时把 DEVSIM 里当时的全部参数另写进 `<V>V.parameters.json`：全局参数、器件参数、各区域参数三组，值是数、字符串或布尔的都写，别的类型（回调之类）不写。读回时先设全局参数，载入器件，再设器件参数和各区域参数，然后把各区域的电子、空穴浓度截到不低于最小正规浮点数（约 $2.2\times10^{-308}\ \text{cm}^{-3}$），与升压时每一步初值的做法相同（第 9 步）：存点里低到下溢的浓度读回为 $0$，DEVSIM 不接受从 $0$ 开始的求解；截断只改动低于这个值的浓度，比器件里起作用的载流子浓度小数百个数量级；`<V>V.parameters.json` 不存在时抛出 `FileNotFoundError`，写明这个存点要重解。直流重解前，读回过程为各 HPTM 区域恢复 DEVSIM 的自定义组装回调，使陷阱电荷与复合项继续参与直流和交流求解。然后偏压电极置 $V$、其余置 $0$，用 `voltage_step` 的容差直流求解，按第 9 步检查电流平衡，平衡后再做交流求解，按上式（不乘 `area_factor`）得比电容：1D 为 $\text{pF/cm}^2$，2D 为 $\text{pF/cm}$，3D 为 pF。电流不平衡时抛出 `Unbalanced`。只有存盘点（$0\ \text{V}$、`saved_voltage_interval` 的倍数与目标偏压）有 `.devsim` 文件。
3. **噪声**：打开噪声开关时在每个曲线点做频率 $f$ 的 DEVSIM 噪声求解（输出节点 `V1.I`），记录电路节点 `V1.I` 的网格值。

### 权重场求解

1. **前提**：`Conductive_<V_g>V.pkl` 不存在时抛出 `FileNotFoundError`，提示先求该偏压的场。
2. **电极**：读出电极取 `read_out_contact` 的 `name`（所选二维网格的 `ac_contact` 非空时取它的 `name`），每个电极接一个电压源。
3. **行单元数**：`read_out_contact` 只有一项且 `read_ele_num > 1` 时，$s$ 取式 (16)。 器件有 `resistive_layer` 时 $s = 0$，读出电极只取 `resistive_layer.contact` 一个。
4. **逐个电极**：只解泊松方程（材料 `"gas"`）；`take_conductors_into_electrodes` 读 `Conductive_<V_g>V.pkl`，每个区域节点按最近邻匹配到文件中的点（拼接行先把横向坐标对单元宽度取模），距离超过 $10^{-9}$ 倍网格跨度的节点视为不在网格上，抛出 `ValueError`；然后沿两端都导电的网格边把导电节点连成片，一片里有两个电极的接触节点时抛出 `ValueError`，写明这两个电极、偏压 $V_g$、该片的节点数与坐标范围：这片导电区把两个电极连成一块导体，式 (17) 的互容会被放大约 `CONDUCTOR_PERMITTIVITY` 倍；最后按式 (15) 改写 `PotentialEdgeFlux` 与 `contactcharge_edge`，读出电极置 $1\ \text{V}$ 求解。
5. **行端检查**（$s > 0$）：取两端各一个单元内 $|\phi_w|$ 的最大值 $r$，按式 (17) 求互容，`neighbours_coupled` 从 `neighbour1` 起数满足 $C_{\text{neighbour}k} \ge$ `crosstalk_tolerance` $\times\sum_j C_j$ 的连续个数 $c$。若 $r >$ `weighting_tolerance` 或 $c = s$：令 $s' = \lceil 1.5\,s\rceil$；$s' > 2s_0$ 时抛出 `ValueError`（行上权重势不衰减，通常是接触读出电极的导电区所致）；否则清空 DEVSIM（保留 `direct_solver`、`solver_callback`）后以 $s'$ 从头重解。
6. **存盘**：权重势存为 `weightingfield/<contact>/Potential_<V_g>V.pkl`，并写 `weightingfield/weightingfield.dat`；按式 (17) 写 `Capacitance_<V_g>V.json`，先写成 `Capacitance_<V_g>V.json.part`、写完才改名；全部读出电极写完后在 `solved.weighting` 记 $V_g$。节点里已有的文件不改：`Potential_<V_g>V.pkl` 与 `Capacitance_<V_g>V.json` 都在的电极不做第 4、5 步，只缺一个的电极求解后只写所缺的那个，只缺 `Capacitance_<V_g>V.json` 时也不写 `weightingfield.dat`；第 5 步以 $s'$ 重解时各电极的这两个文件都重写。求解权重场的网格写在 `weightingfield/<det_name>.dat`，每次建网格都重写，只补所缺文件时也是。

### 存盘

`save_milestone` 按维数与是否权重场分派，按材料名不区分大小写地跳过 `Aluminum` 或 `air` 的区域（TCAD 导入还跳过 `Tungsten` 以及不含 `DopingConcentration` 的非半导体区域），`Air`、`air` 等拼写都不会混入半导体区域列表。过滤后一个区域都不剩时抛出 `ValueError`，写明维数与"没有可存的半导体区域"，不把空拼接交给 `np.concatenate`：

1. **节点量**：逐区域收集坐标与 `Potential`、`NetDoping`、`Electrons`、`Holes`；DEVSIM 场另收集 `TrappingRate_n`、`TrappingRate_p` 并计算 `Conductive`（式 18）；TCAD 场仅在导入阶段按显式规则取得俘获率时才收集 `TrappingRate_n`、`TrappingRate_p`，不读取 `SpaceCharge` 或复合率字段。1D 跨多个区域拼接后按 `x` 升序（`argsort(kind="stable")`）重排全部节点量（电势、掺杂、载流子、俘获率、导电标志），电场同样按 `x`（DEVSIM 为边中点 `x_mid`）排序，避免按区域顺序连线时折返。
2. **未耗尽体区**（DEVSIM 场，1D、2D、3D）：按式 (19a) 求 $W_{\text{und}}$ 与比电阻 $r$，写 `<V>V.undepleted.json`，比电容为 $10^{12}\varepsilon/W_{\text{und}}$（$\text{pF/cm}^2$），全耗尽时为 `null`；记入 `solved.undepleted`。
3. **画图**：电势、电子与空穴俘获率（无辐照或无俘获率时不画）、电场。1D 的电场：DEVSIM 场取网格边中点的边电场，TCAD 场仅在半导体体区域取 `ElectricField_0`（或标量 `ElectricField`，缺失时抛出 `ValueError`）。2D、3D 的电场画场强 $|\mathbf{E}| = |\nabla\psi|$：在每个网格单元（三角形、四面体）上按节点电势的线性插值求梯度，再按单元面积（体积）加权平均到节点，DEVSIM 场与 TCAD 场相同；权重场同样画 $|\nabla\phi_w|$。
4. **写 pickle**：每个量一个文件；`NetDoping` 只在 $V = 0$ 或 TCAD 场时写；TCAD 场未取得俘获率时不写 `TrappingRate_n_<V>V.pkl` 与 `TrappingRate_p_<V>V.pkl`。`is_flip` 为真时 2D 的两坐标互换、3D 的坐标列序反转（`points[:, ::-1]`，与 `tcad.py` 写 `Conductive` 和权重势时的翻转一致），绘图与权重势用同一翻转。

### 读取：场节点里的资产

1. **场节点**：偏压、辐照注量、场模式、所选网格及其文件的哈希与 `read` 记下的器件部分（求解期间读到的器件属性、器件文件的键及其值，如 `doping`、`bias`、`irradiation`）都是场节点的输入，节点号由它们的指纹给出（见 [../stages/field.md](../stages/field.md)）；改了其中任何一项就得到新节点。本包从给定的场节点目录 `field/nodes/<节点号>/` 读取。
2. **资产检查**：`solved.potential` 或 `solved.weighting` 中没有该偏压时抛出 `FileNotFoundError`。
3. **俘获记录的校验**：`node.json` 的 `trapping` 若是按偏压记录的表 `{"by_bias": {"<偏压>": {"available": bool, "source": "tdr"|"lifetime"|"none"}}}`，按偏压写成文件名的标签取对应项：`voltage_label(float(key))` 与 `voltage_label(偏压)` 相同即命中，与 `field_pickle_path` 的文件名口径一致，因此 `"57"`、`"57.0"` 与 `57` 命中同一条记录，`-100.12345678901234` 也命中文件名保留的 `"-100.123456789"`。记录缺省（`trapping` 键不存在，旧节点或未导入俘获率之前的格式）时按有俘获率处理；`trapping` 键存在但值为 `null` 不是缺省，立即抛 `ValueError`。偏压键必须能转成有限浮点数（拒绝 `"nan"`、`"inf"`、`"-inf"`），且不同键不得拥有同一个 `voltage_label`（如同时出现 `"57"` 与 `"57.0"`，或 `"-100.12345678901234"` 与 `"-100.123456789"`）。表结构不对、`available` 不是严格布尔（`0`、`"false"` 都不行）、或 `source` 与 `available` 不配套时立即抛出 `ValueError` 并写明 `node.json` 路径；JSON 损坏、顶层不是对象，或任意层级出现重复的 JSON 键（同一对象把同一个键写两次，标准 `json` 会静默采用后一条）同样抛 `ValueError` 并写明路径，绝不采用后一条。某偏压记为 `available=false` 但磁盘上仍有该偏压的 `TrappingRate_n/p_<V>V.pkl` 时抛 `ValueError`，绝不静默忽略；记为可用或未记录时仍要求两份 `.pkl` 存在，缺失抛 `FileNotFoundError`。
4. **电容与未耗尽层**：`solved_capacitance` 返回 `specific_capacitance_pF × area_factor × 1e-12`（F）；`solved_undepleted` 返回 $(r/A,\ c\cdot A\cdot10^{-12})$（$\Omega$、F），$A$ 见式 (19)，未耗尽宽度为 `0` 时返回 `None`；对应偏压未求解时抛出 `FileNotFoundError`。
5. **电路取值**（`field_circuit`）：
   - 条形行（只列一个读出电极、`read_ele_num > 1`、无 `resistive_layer`）读这个电极的 `Capacitance_<V>V.json`，文件不存在时抛出 `FileNotFoundError`，文件里没有 `neighbours_coupled`（TCAD 导入的场不拼行，不存条间互容）时抛出 `ValueError`。
   - 有 `resistive_layer` 的器件读 `resistive_layer.contact` 的 `Capacitance_<V>V.json`，取这一个值。
   - 其余器件读列出的每个读出电极的 `Capacitance_<V>V.json`；只列一个时，重复排布的各电极都取它。后两类器件缺文件时，`solved.weighting` 有该偏压则抛出 `ValueError`，写明重解或重新导入的命令，否则不取场电容；单位与网格维数不符时抛出 `ValueError`。器件文件写了 `capacitance_pF` 的器件不读这些文件，缺文件也不报错。
   - 所有器件取未耗尽层。

### 插值与查询

`DevsimField(device_name, voltage, read_out_contact, bounds, field_directory, interpolation_bins, pitch)` 构造时：

1. **目录**：用 `field_directory` 给出的场节点目录 `field/nodes/<节点号>/`。`node.json` 缺失时抛出 `FileNotFoundError`；`axes` 取自其中。
2. **加载**：`NetDoping` 取目录中第一个匹配 `NetDoping_<V>V.pkl` 的文件；`Potential`、`Conductive` 与各读出电极的权重势取该偏压的文件。仅当 `node.json` 中该偏压的俘获记录显式给出 `available=false`（不含俘获率的 TCAD 导入场）时允许跳过加载 `TrappingRate_p`、`TrappingRate_n`（对应插值器置 `None`，允许无俘获仿真加载）；其余情况仍要求 `TrappingRate_p`、`TrappingRate_n` 文件存在。必需文件缺失时抛出 `FileNotFoundError`；文件的维数不等于 `axes` 的长度时抛出 `ValueError`；电势在任一活动轴上无正跨度（`low >= high`）时在加载阶段即抛出 `ValueError`。俘获记录的严格校验见上文"读取：场节点里的资产"第 3 条。 每份场文件的节点和值必须非空、有限且逐一对应。每个场量都核对器件给出的网格端点：电势、掺杂与俘获率的网格下端要与器件下端一致；导电标志与权重势建在含非半导体区（如表面氧化层、金属或空气）的整块网格上，下端允许延伸到器件下端之外，但须覆盖器件下端；未折回的轴上，各场量须至少覆盖器件上端（允许延伸到衬底）。折回轴上，电势网格上端由节距规则决定，其余非权重势场量须在 $10^{-12}$ 相对容差内覆盖折回所落的中间单元；重载电势前复检已加载场量对新折回区间的覆盖，校验失败时原对象保持不变；当单个权重势网格用于重复电极时，按电极行的起点和节距核对该轴。未给出或为 `None` 的端点不参与核对。错误包含物理量和文件路径。
3. **插值器**：1D 在排序节点间做线性插值，界外报错。2D 在 Delaunay 三角形上以重心坐标取值，标量查询优先从上一次的三角形沿邻边查找，凸包外返回 `NaN`。完整直角网格中，当 Delaunay 剖分未省略近重合顶点且四个节点值共面时，该单元可直接用双线性插值，其他单元仍沿 Delaunay 三角形插值。3D 用 `interpolate_3d`：
   - `axes` 给出点云列和查询坐标的物理轴顺序，必须恰好包含 `x`、`y`、`z` 各一次，否则抛出 `ValueError`。`DevsimField` 对这五种插值场量都传入 `node.json` 的 `axes`。直接调用 `interpolate_3d` 时，`axes` 默认为 `("x", "y", "z")`；
   - 点数不足 2、含非有限值、点形状不是 $N\times3$ 或值数不符时抛出 `ValueError`；所有值相同时直接返回该常数标量（不做域外报错或数组重采样）；
   - 点恰好构成完整规则网格（各轴唯一坐标数之积等于点数且无重复）时直接填格；
   - 否则在各轴 $[\min, \max]$ 上取 `field_interpolation_bins` 个等距坐标。箱数按物理轴名映射到 `axes` 对应的列，例如 `{"x": 4, "y": 4, "z": 40}` 在 `("z", "x", "y")` 顺序下生成形状为 `(40, 4, 4)` 的网格。未指定的轴取 30，箱数须为至少 2 的整数（布尔值不合法），遇到未知轴名、非法箱数或无跨度的轴时抛出 `ValueError`。每个格点取 8 个最近邻做反距离平方加权 $\hat v = \sum v_j d_j^{-2}/\sum d_j^{-2}$（$d_j$ 下限 $10^{-15}$，距离 $\le 10^{-15}$ 时取该点值）；
   - 非恒值场的标量查询以三线性插值读取网格，在精确网格节点上直接返回节点值。若场量沿两个轴恒定，则在唯一变化的轴上做等价的一维插值。等距轴直接计算单元索引，非等距轴用二分查找，数组使用 `RegularGridInterpolator`（线性，界外报错）。使用同一组网格轴的场量可以共用最近一次精确坐标的单元索引和轴内比例，各场量仍按自己的节点值计算。
4. **单元折回**（`_in_the_cell`）：只列一个读出电极时，对 `bounds` 中给出的非 `z` 轴（`bounds` 任一端为 `None` 时该轴不折回），若器件宽度大于电势网格跨度的 $1 + 10^{-6}$ 倍，把位置折回网格中的一个单元：单元宽为该轴的节距 $p$（`pitch`，`x` 轴为 `p_x`，`y` 轴为 `p_y`），从第一个读出电极的边 $x_{\text{first}} = (l - n\,p)/2$ 起数（$l$ 为该轴的器件宽度 `l_x` 或 `l_y`，$n$ 为该轴的电极数），与 [`core/current`](current.md) 排电极的起点相同：位置 $x$ 折回为 $x_0 + m\,p + \big((x - x_{\text{first}}) \bmod p\big)$，$x_0$ 为网格在该轴的下端，与器件在该轴的下端一致（标准器件从 $0$ 起，即 $x_0 = 0$，由 `_check_mesh_against_device` 核对），$m = \lfloor \operatorname{round}(L/p)/2 \rfloor$ 为中间单元的序号（$L$ 为网格在该轴的跨度，单单元网格 $m = 0$）。电势、掺杂、俘获率、导电标志经折回查询；权重势不折回，按调用方给的位置查询；各电极的平移由 [`core/current`](current.md) 在查询前做。加载时核对网格与节距（`_check_mesh_against_pitch`）：电势网格沿 `x` 或 `y` 的跨度小于该轴节距时抛出 `ValueError`；要折回的轴上网格跨度不是节距的整数倍、或没有给出该轴节距时抛出 `ValueError`；只列一个读出电极时，在 `axes` 中且给出节距的 `x`、`y` 轴上（不论是否折回）权重势网格的跨度不等于 $(2s+1)\,p$（$s$ 为该轴两侧各拼的单元数：`x` 轴为行单元数 `cells_either_side`，`y` 轴为读出电极的 `y_span`）时抛出 `ValueError`，下端不在 $0$（容差为节距的 $10^{-6}$）时也抛出 `ValueError`，因为 [`core/current`](current.md) 把各电极平移到从 $0$ 起、按节距排开的一排电极上；报错写明器件名、偏压、轴、网格跨度与节距，跨度不等于 $(2s+1)\,p$ 的那一条还写明应有的跨度，下端不在 $0$ 的那一条还写明下端起点坐标。随后核对网格与器件（`_check_mesh_against_device`）：器件坐标就是场坐标，都从器件一角起；在 `axes` 中且 `bounds` 给出的每个轴上，网格端点与器件边界的容差统一为相对 $10^{-12}$（与运行时查询和梯度端点夹紧容差一致）：电势、掺杂与俘获率的下端与器件下端相差超过该容差时抛出 `ValueError`，导电标志与权重势下端高于器件下端超过该容差时抛出 `ValueError`；不折回的轴上，网格上端比器件上端短出同一容差时也抛出 `ValueError`，长出（如画进衬底）不报错；折回轴的上端由上面的节距核对管。报错写明器件名、偏压、轴，以及网格与器件在该端的坐标；`bounds` 里为 `None` 的一端不核对。
5. **电场**：`get_e_field` 取 $\mathbf{E} = -\nabla\psi$，`gradient` 在每个轴上以 `STEP` 为宽做中心差分。同一网格单元内的差分直接用插值函数沿该轴的斜率；跨出网格端点时截到端点成为单侧差分；端点取网格节点坐标的最小、最大值，网格不是长方形或边上节点坐标有舍入误差时，端点内侧可能已在网格外、插值为 `NaN`，这时那一侧截到该点本身，同样成为单侧差分，截到该点的步长不足 $10^{-3}\,\text{STEP}$ 时不做这一步、那一侧保留 `NaN`；插值前检查点的维数与每轴坐标，某轴网格无正跨度（`low >= high`）或维数不符时抛出 `ValueError`，坐标在端点 $10^{-12}$ 相对容差内时夹到端点，超出容差抛出其子类 `OutOfMeshError`。返回 $(E_x, E_y, E_z)$（V/cm），不在 `axes` 中的分量为 $0$。 重新加载电势或掺杂时，清除依赖该场的[漂移超时估计](current.md#单步推进与停止条件)。
   `field_segments` 给出漂移线段在网格内的各段起止比例及精确单元电场。二维复用电势插值的三角剖分，三维从原始电势节点构建 Delaunay 四面体。周期电场按节距先切分再映射。此接口用于[局部雪崩积分](current.md)，漂移继续使用 `get_e_field`。
6. **权重势**：`get_w_p` 收到非有限坐标时返回 $0$；有限坐标在电极权重势网格端点 $10^{-12}$ 相对容差内时夹到端点再插值，超出该容差（网格窗口之外）时返回 $0$，避免把有限电极行的边缘值外推到远端电极；插值结果 $< 0$ 或 `NaN` 时返回 $0$，$> 1$ 时返回 $1$。
7. **导电标志**：`get_conductive` 在 1D 找位置所在区间，两端点都导电才为真；多维在 Delaunay 剖分中找所在单纯形，所有顶点都导电才为真；位置在网格外时取最近节点的值。
8. **查询**：各查询使用当前坐标。掺杂与俘获率先折回周期坐标，再核对该量自己的网格范围。坐标在轴端点的 $10^{-12}$ 相对容差内时取端点。二维网格中，坐标舍入到凸包外且离凸包不超过 $10^{-12}$ 倍网格尺度时，取最近凸包边上的线性插值。坐标非有限、超出容差、插值抛出异常或返回非有限值时，查询记录包含物理量和坐标的警告并返回 `0.0`。场文件标明缺少俘获率时，调用相应俘获率查询仍抛出 `ValueError`。
9. **平面增益**（`_integrate_planar_gain`，首次调用后缓存）：`axes` 不含 `"z"` 时抛出 `ValueError`；沿 $(0.5l_x, 0.5l_y)$ 取电势网格的所有深度节点，区间内取常数场 $E_m = -\Delta\psi_m/\Delta z_m$，按式 (9) 精确积分分段常数场，$I_{\text{bd}}$ 为 `NaN` 时抛出写明器件名与偏压的 `ValueError`，$I_{\text{bd}} \ge 1$ 时抛出 `ValueError`。积分前 `_breakdown_along` 把整列按电场方向切成连续同号非零段（零场处切开）：每段按本段电场方向（$E > 0$ 时电子向深度小的方向漂移，$E < 0$ 时向深度大的方向）从该段的电子出射面累加 $\ln K$，用式 (9) 求该段 $I_{\text{bd}}$，整列取各段的最大值（全零场为 $0$）。任一段的积分为 `NaN` 时整列的积分为 `NaN`。产生在某段内深度 $z$ 处的电子-空穴对的净增益 $G(z) = K(z)/(1 - I_{\text{bd}}) - 1$ 只用本段：$K$ 从本段的电子出射面起算，$I_{\text{bd}}$ 是本段的积分；电场变号处一种载流子汇聚、另一种背离，载流子不进入相邻段。零场区间内的对不漂移，$G = 0$。各区间两端的 $\ln(1+G)$ 按所属段算出，区间内线性插值。电场不变号且无中间零场区间时整列就是一段，结果与逐点积分一致。场最强区间的中点为增益层深度，场方向与增益层位于前后哪一半决定被倍增的载流子极性。各步的详细取法见 [current.md](current.md)。
10. **多维场的击穿积分**（`check_breakdown`，按 (`material`, `avalanche_model`, `temperature`) 缓存）：`axes` 多于一维时，[`core/current`](current.md) 在载流子漂移前调用。`axes` 不含 `"z"` 时抛出 `ValueError`。电势网格节点的每个横向坐标取一列（二维为每个 `x`，三维为每对 `x`、`y`），列上取网格的全部深度节点，坐标就是网格坐标，不按周期折回（三维非规则点云例外，见下）；每列按第 9 步求击穿积分 $I_{\text{bd}}$，沿列电场变号或过零时按第 9 步分段分别积分并取最大。各列的最大值 $\ge 1$ 时抛出与一维相同的 `ValueError`，并写明这一列的横向坐标。材料、雪崩模型与温度都相同时再次调用直接返回缓存值；击穿、列电势非有限或积分为 `NaN` 的失败也按同一键缓存，再次调用直接抛出缓存的消息，不重复遍历各列。网格是规则网格（各轴坐标数之积等于节点数）时，每列直接取求解存下的节点电势；否则在插值后的电势里查，查不到（`NaN`）时抛出 `ValueError`：二维取电势网格节点的每个 `x` 与全部深度节点；三维非规则点云的电势在重采样后的等距格点之间线性插值，列取这套格点的每对横向坐标与电势节点的每个横向位置（节点的每对 `x`、`y`），列上取这套格点的全部深度格点，即载流子漂移时读到的电势；格点列之间的电势是两侧列的横向线性混合，两侧各自不击穿的分段可以混合成一段击穿的同号段。`set_potential` 重新加载电势时清空这一缓存与平面增益。三维非规则点云的限制：点云不是完整规则网格时，`interpolate_3d` 把它重采样到等距网格（缺省每轴 30 箱，或 `field_interpolation_bins` 配置的箱数）再做 8 近邻反距离平方插值，含薄增益层（约 0.5–1 μm）的器件会被抹平峰值场，击穿积分随之可能被低估。非规则三维场的这条路径上，遍历各列时取插值格点上的最大轴向场强，并用 `(potential_points, potential_values)` 在近邻节点间做局部线性最小二乘梯度拟合来估计原始轴向峰值场 $|\partial\psi/\partial z|$（近邻全共面或秩不足时补充异层或横向近邻，退化节点跳过）；原始峰值场大于 $0$ 且插值峰值场小于其 $0.8$ 倍时记一条 `WARNING`，写明器件名、偏压、两个峰值场（V/cm）与当前各轴箱数，提示薄增益层被非规则三维等距 IDW 插值抹平、击穿积分可能被低估。反距离平方加权不保证重现线性电势，均匀线性电势也可能因插值失真触发这条告警。

### TCAD 场的导入

`tcad.import_field(tdr, my_d, folder, asked, flip, trapping="tdr")`：

0. **读器件**：`tcad.read_of(my_d)` 只读导入要用的 `bias.electrode`、`dimension`、`read_out_contact` 与坐标轴，返回 `{"read": ..., "axes": [...]}`。`import_field` 先做这一步。TCAD 文件的内容不进 `read`，它的 SHA-256、`trapping` 模式与 `-flip` 记在场节点的设置里，也参与节点号。
1. **偏压**：读 `/collection/geometry_0/state_0` 中名为 `ContactExternalVoltage` 的数据集，取 `bias.electrode` 的电压。文件没有电极电压且 `field.voltage` 为 `null` 时、没有该电极时、或给出的偏压与文件不符时抛出 `ValueError`。
2. **转换网格**：`tdr_reader.read_tdr` 读几何与节点数据集（只读体区域、位于节点上的标量或矢量数据集，并保留每个数据集的 HDF5 `unit:name` 与 `conversion factor` 元数据；元素类型混杂、区域多于一部分等情况抛出 `RuntimeError`）。1D TDR 的线段单元（`dimension == 1`、2 节点边）与点单元（`dimension == 0` 的接触）同样读入，顶点只有一个坐标时补零到三维。`conversion factor` 拒绝布尔（含 `np.bool_`）、`number of rows`、数据集的 `region`、`structure type` 与 `location type` 都用严格整数解析：拒绝布尔与带小数的值（如 `1.5`、`0.5`、`True`），不把 `int(0.5)` 截成 `0` 混过校验；同一区域内重复的同名数据集抛 `ValueError`；检查俘获率/寿命目标名称时连同 `location type != 0` 的非节点数据集一起看，同名但非节点标量数据抛 `ValueError` 而不是当作缺失。`tdr_import.import_tdr` 建 DEVSIM 网格与节点解（多行数据集命名为 `<name>_<row>`），写 `converted.devsim`，其中坐标仍为 TDR 文件的微米。存场坐标由 $\mu\text{m}$ 乘 `1e-4` 换成 cm。
3. **俘获率与存场**：对所有半导体体区域（材料名不区分大小写地排除 `Aluminum`、`Tungsten`、`air`，且含有 `DopingConcentration`）按显式模式 `trapping` 解析俘获率，再由 `save_milestone(..., is_tcad=True)` 写出 `ElectrostaticPotential`、`DopingConcentration`、`eDensity`、`hDensity`（对应 `Potential`、`NetDoping`、`Electrons`、`Holes`），不读取 `SpaceCharge` 或 `eGapStatesRecombination`/`hGapStatesRecombination`。导入的场不写 `<V>V.undepleted.json`，`solved.undepleted` 里没有它的偏压：坐标轴含 `z` 的器件，`field_circuit` 在导入的场上取未耗尽层时抛出 `FileNotFoundError`。模式如下：
   - **默认模式 `trapping="tdr"`**：检查所有半导体体区域是否成对存在自定义标量节点数据集 `TrappingRate_n` 与 `TrappingRate_p`。成对齐全时校验每个区域的 `unit:name` 为 `"s^-1"` 或 `"1/s"`、`conversion factor` 为有限正数、**原始值**与乘以换算因子后的值都有限且 $\ge 0$（先查原始值符号，防止 $-10^{-300}\times10^{-100}$ 下溢成 `-0.0` 混过非负检查），写出 `TrappingRate_n_<V>V.pkl`、`TrappingRate_p_<V>V.pkl` 并记该偏压的 `{"available": true, "source": "tdr"}`；仅给出其一或仅覆盖部分半导体区域、单位不符、缺失单位或含负值/非有限值时抛出 `ValueError`。两者均不存在时不写 `TrappingRate_n/p_<V>V.pkl`、不画俘获率图，绝不静默改用复合率或寿命字段，并记该偏压的 `{"available": false, "source": "none"}`；下游 `DevsimField` 允许无俘获加载该偏压，但在调用 `get_trap_e`/`get_trap_h` 或开启俘获时立即抛出 `ValueError`。
   - **显式单有效寿命近似 `trapping="lifetime"`**（默认关闭，须经命令行 `--tcad-trapping lifetime` 或参数显式指定）：要求所有半导体体区域同时提供标量节点数据集 `eLifetime` 与 `hLifetime`，校验 `unit:name` 为 `"s"`、`conversion factor` 为有限正数、**原始值**与换算后值都有限且 $> 0$，且倒数 $1/\text{eLifetime}$、$1/\text{hLifetime}$ 有限，按 `TrappingRate_n = 1 / eLifetime`、`TrappingRate_p = 1 / hLifetime`（$\text{s}^{-1}$）计算并写出 `TrappingRate_n/p_<V>V.pkl`，记该偏压的 `{"available": true, "source": "lifetime"}`；缺字段、错单位、$\le 0$ 或倒数溢出时抛出 `ValueError`。
4. **导电区**：金属（`METALS`：`Aluminum`、`Tungsten`）区域全部导电；没有 `eDensity`、`hDensity` 的区域不导电；半导体区域缺 `eDensity`、`hDensity`、`DopingConcentration`、`eMobility`、`hMobility` 之一时抛出 `ValueError`；其余按式 (18) 用节点迁移率判定，写 `Conductive_<V>V.pkl`。
5. **权重场**：每个区域的介电常数取 `PERMITTIVITY`（金属取 `1.0`，又是导体；`"Air"`/`"air"` 取 `1.0`），不在表中的材料抛出 `ValueError`；边通量为式 (15)；与电极节点同位置的所有节点（含界面另一侧）以 $10^{20}(\phi - \phi_{\text{held}})$ 钳在电极电势；区域之间电势连续。每个读出电极置 $1$、其余置 $0$ 求解，电极不在文件中时抛出 `ValueError`。每个解按该电极连同并进它的导电节点这一整块导体外边界上的电位移通量，求它到其余各电极的电容（`tcad.capacitances`），与式 (17) 的接触电荷是同一个量，写 `Capacitance_<V>V.json`（`unit`、`of`、`total`、`to`）。
6. **记录的合并与失败隔离**：全部文件先写进节点目录内的临时暂存目录（`.import-<随机串>/`），权重场求解、全部校验都完成后进入发布：先把所有将被替换或删除的既有目标文件用 `shutil.copy2` 复制到节点目录内的 `.backup-<随机串>/`，再把暂存目录中的文件逐个 `os.replace` 移入，最后把新的 `node.json` 写入 `.node-<随机串>.json` 并原子替换到目标。备份用复制而不是移走，旧 `node.json` 在最后一步原子替换之前始终可读。发布过程中任一步抛出 `BaseException` 时，删除本次已发布的新文件、按原路径把全部备份 `os.replace` 还原，再原样抛出，因此原本可读的节点在发布失败后逐文件保持原样，`node.json` 不变。只有全部还原成功才删除 `.backup-<随机串>/`；若还原自身也抛异常，保留该备份不删，并抛出写明原始错误、还原错误与备份路径的 `RuntimeError`，绝不删掉可能仅存的副本。重导某偏压且本次无俘获率时，删除该偏压可能残留的 `TrappingRate_n/p_<V>V.pkl` 与 `plots/trapping_rate_<V>V.{png,pdf}`（同样先备份，失败时还原）。模块导入时抓取一份 DEVSIM 在该平台原生加载的全局求解器快照 `_INITIAL_SOLVER_PARAMETERS`（`direct_solver` 与 `solver_callback`，Linux 上通常是 `mkl_pardiso`，macOS/UMFPACK 构建上是 `custom` 与其回调）。每次 `import_field` 入口在当前 `direct_solver` 有效时保存当前参数，否则取该快照，在 `devsim.reset_devsim()` 之后、`solve_weighting` 之前恢复；两者都缺失或为 `"unknown"` 时在写任何文件前抛出 `RuntimeError`，绝不硬编码 `"mkl_pardiso"` 去触发未安装求解器的进程 `SIGABRT`。同一进程连续导入不会因全局求解器被清空而在权重场求解时报 `direct_solver="unknown"`。
7. **记录**：写 `node.json` 的 `axes`、`read`，以及按偏压合并的 `trapping`：`{"by_bias": {"<偏压>": {"available": bool, "source": "tdr"|"lifetime"|"none"}}}`（偏压键用 `voltage_label`，与文件名的偏压写法一致），在 `solved.potential` 与 `solved.weighting` 记该偏压。导入途中读到的内容多于第 0 步时抛出 `RuntimeError`，写明器件名和多读的键：节点号是按第 0 步读到的内容算的。

`tcad.complete_weighting(tdr, my_d, folder, asked, flip)` 给已导入的场节点补权重场文件：按第 1、2 步重读同一个 TDR 文件（`converted.devsim` 写在临时目录），按第 4 步判定导电区，按第 5 步对每个读出电极只写 `folder` 里没有的 `Potential_<V>V.pkl` 与 `Capacitance_<V>V.json`，两个都在的电极不求解，已有的文件不改，然后在 `solved.weighting` 记该偏压。第 5 步写 `Capacitance_<V>V.json` 之前导入的节点由它补上这个文件。`Conductive_<V>V.pkl`、`weightingfield/<contact>/Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都先写成 `<文件名>.part`、写完才改名：写到一半出错时删掉 `.part`，正式文件名下不会留下写了一半的文件，再导入一次照缺文件补写。

## 软件实现

### 文件分工

- `solver_section.py`：`SOLVER` 缺省设置与求解主流程 `main`（偏压扫描、权重场、行单元扩展）。
- `loop_section.py`：`loop_section` 类，初值求解、单步求解与 IV/CV/噪声记录。
- `initial.py`：只含泊松方程与漂移-扩散的初值建模。
- `physics_drift_diffusion.py`：泊松方程、SG 电流、SRH、连续性方程与欧姆/肖特基接触。
- `physics_avalanche.py`：碰撞电离产生率与 SiC 陷阱辅助隧穿项。
- `physics_irradiation.py`：辐照缺陷表、缺陷电荷、复合率与俘获率。
- `create_mesh.py`：`DevsimMesh` 建网格、掺杂与单单元拼接；`mesh_axes`。
- `create_parameter.py`：DEVSIM 区域常数。
- `model_create.py`：DEVSIM 节点、边、接触模型的封装（取自 DEVSIM）。
- `weighting.py`：把导电节点并入电极。
- `conductive.py`：导电判定与未耗尽体区。
- `save_milestone.py`：存盘、画图与 `node.json` 记录（`save_record`、`save_solved`；`node.json` 每次整份替换）。
- `saved_point.py`：从存盘点求单点小信号电容。
- `small_signal.py`：小信号频率与激励的检查（`frequency`、`settings`），由电流求电容（`capacitance`）。
- `reading.py`：`Reading` 包装器，记下求解期间读取的器件部分。
- `solved.py`：读场节点的电容与未耗尽层；`HAS_DEVSIM`（是否装有 DEVSIM）。
- `assets.py`：场文件名（`voltage_label`、`field_pickle_path`、`resolve_field_pickle`）。
- `devsim_field.py`：`DevsimField` 插值查询与平面增益。
- `interpolation.py`：1D/2D/3D 插值器与中心差分函数 `calculate_gradient`。
- `gradient.py`：限定在网格范围内的中心差分梯度。
- `device_circuit.py`：`DeviceCircuit`、`planar_circuit`、`side_by_side`、`row_of_electrodes`。
- `circuit_parameters.py`：结电容、偏置与耦合、未耗尽层、方块电阻的取值，`field_circuit`、`device_circuit`、`part_of_row`、`device_row`、`device_grid`；`undepleted_layer` 按 Riegler 的平板式由面积、厚度、耗尽宽度、介电常数与电阻率给出未耗尽层的 $R$、$C$。
- `resistive_layer.py`：阻性层的行电路 `resistive_row` 与网格电路 `resistive_grid`，以及 `shares(my_d, point_um)`：一点的电荷分到各 RC 格点的份额。
- `implanted_aluminium.py`：铝注入 4H-SiC 层的方块电阻。
- `simple.py`：解析 toy 场。
- `tcad.py`：TDR 场导入与其权重场求解。
- `tdr_reader.py`、`tdr_import.py`：读 TDR 并建 DEVSIM 器件（改写自 DEVSIM LLC 的 tdr-convert 0.1.7，Apache-2.0）。
- `devsim_draw.py`：IV/CV/噪声曲线（`draw_iv(V, I, path)`、`draw_cv(V, C, path)`、`draw_noise(V, noise, path)`，同时写 `simIV`、`simCV`、`simnoise` 的 `.root`）与 1D/2D/3D 场分布图；1D 的剖面由 `draw_profile(x, curves, ylabel, path, name, *suffixes, log=False, boundaries=())` 画进 `<path>/plots`，在 `boundaries` 的各深度画灰色细虚线；分界由 `doping_boundaries(depth, doping)` 取：相邻网格点净掺杂的绝对值相差 10 倍以上处取两点中点，相距不到 0.5 μm 的合并取平均。权重场求解时掺杂换成了常数，权重势、权重场两张图的分界取自场文件夹的 `NetDoping_0V.pkl`；`draw_electrons`、`draw_holes`、`draw_field` 画一维电子、空穴浓度与电场，`save_field` 把电场随深度写成表。
- `hemt_solver_2d_transport_v1.py`：2D AlGaN/GaN HEMT 只含电子的直流转移特性求解分支，由 `solver_section.main` 转交，写 `HEMT_TRANSPORT_*` 文件。
- `hemt_material_params.py`：HEMT 两个区域的材料与极化参数。
- `plot_hemt_transport_csv.py`：独立脚本，读 `work/AlGaN_GaN_HEMT_TRANSPORT_V1/field`（或环境变量 `RASER_HEMT_FIELD_DIR`）下最新的 `HEMT_TRANSPORT_final_profile.csv` 作图。

### 核心数据结构

- 场 pickle：字典 `{"points", "values", "metadata"}`。`points` 为节点坐标（cm），1D 为长 $N$ 的数组，2D、3D 为 $N$ 个 `[u, v]` 或 `[u, v, w]` 列表，顺序同 `axes`；`values` 为长 $N$ 的 `float64` 数组，单位随量；`metadata` 含 `voltage`（V）、`dimension`，权重势另可含 `cells_either_side`（2D 拼接行）或 `contact_name`（3D）。
- `node.json`：本包写 `axes`（列表）、`read`（`{"attributes", "keys", "files"}`，值为数、字符串、`null` 或 `"sha256:<hex>"`，缺失项记 `["absent"]`）、`solved`（`potential`、`weighting`、`capacitance`、`undepleted` 各为已求偏压列表，V）；TCAD 导入另写按偏压的 `trapping`：`{"by_bias": {"<偏压>": {"available": bool, "source": "tdr" | "lifetime" | "none"}}}`，同一目录导入多个偏压时各偏压互不覆盖。HEMT 器件求解后也写 `axes` 与 `read`，但暂不写 `solved`，所以同参数重跑 `raser field` 会重新求解。节点的其余输入、代码版本、运行环境与运行状态由 [../stages/field.md](../stages/field.md) 的命令写入。
- `DevsimField`：`axes`；`potential_ranges`、`weighting_ranges`（各轴端点，cm）；`cells_either_side`；`WeightingPotential`（各读出电极的插值器列表）。
- `DeviceCircuit`：`lines`（SPICE 元件行，地为节点 `0`，电容 F、电阻 $\Omega$）、`sources`（电极名到感应电流源节点对 `(from, to)`）、`outputs`（读出名到第一级放大器输入节点）、`alike`（噪声谱相同的输出分组）。`device_circuit` 等函数另返回记录字典，写明各值及其来源（`"device file"`、`"field"`、`"parallel plate"`、`"chosen"`、`"implanted layer"`）。

## 接口

使用者能设的是下表中器件文件的键，以及 `field.solver` 下的求解器设置；网格不在器件文件里，用哪一套由 `field` 段的设置指定；其余参数写死在代码里。命令行用法见 [../stages/field.md](../stages/field.md)，器件文件的通用写法见 [../components/device.md](../components/device.md)。

### 器件文件读取的键

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `det_name`, `default_dimension`, `field_dimension` | 见 [device.md](device.md) | 无 | 器件名与求解维数（1、2、3） |
| `l_x`, `l_y`, `l_z` | 无（必选） | $\mu\text{m}$ | 器件尺寸；`l_z` 用于式 (16)，`l_y` 为条长 |
| `electrodes`, `p_x`, `p_y`, `read_ele_num`, `x_ele_num`, `y_ele_num` | 见 [device.md](device.md) | $\mu\text{m}$ / 个 | 电极布局；`p_x` 为拼接单元宽度 |
| `area_factor` | `1.0` | 1D $\text{cm}^2$，2D cm，3D 无 | 网格比电流、比电容换成器件值的因子 |
| `temperature` | 无（必选） | K | 器件温度 |
| `material` | 无（必选） | 无 | 器件材料，决定式 (17) 的 $\varepsilon_r$ 与平面增益的系数 |
| `bias.electrode`, `bias.voltage` | 无（必选） | 无, V | 偏压电极与 `field.voltage` 为 `null` 时的目标偏压 |
| `read_out_contact` | 无（必选） | 无 | 读出电极列表，每项含 `name`，可选 `x_span`、`y_span`（单元跨度） |
| `doping.Acceptors`, `doping.Donors` | 无（必选） | $\text{cm}^{-3}$ | DEVSIM 表达式 |
| `doping.Acceptors_ir`, `doping.Donors_ir` | 无 | $\text{cm}^{-3}$ | 叠加的附加掺杂表达式 |
| `doping.by_region.<region>` | 无 | $\text{cm}^{-3}$ | HEMT 区域级掺杂，`<region>` 取 `AlGaN_barrier` 或 `GaN_buffer`；可写 `Acceptors`、`Donors`、`Acceptors_ir`、`Donors_ir`，覆盖顶层同名值 |
| `irradiation.irradiation_model` | 无块时 `None` | 无 | `"Perugia"`、`"Schwandt"`、`"CommonDefect"`；未提供 `custom_defect` 时的未知名字（含已移除的 `"XingChen"`）抛出 `ValueError` |
| `irradiation.irradiation_flux` | 无块时 `0` | $\text{cm}^{-2}$ | `field.irradiation_flux` 为 `null` 时的注量 |
| `bandgap_narrowing` | `null`（`"Schwandt"` 未显式指定时自动取 `"Slotboom"`） | 无 | 硅禁带变窄模型，可选 `null` 或 `"Slotboom"`（需 `"Si"` 且 $T \ge 250\ \text{K}$）；`"Schwandt"` 显式设为非 `"Slotboom"`（含显式 `null`）抛出 `ValueError` |
| `mobility_model` | 材料缺省模型 | 无 | 式 (4) 的迁移率模型，见 [model.md](model.md) |
| `avalanche_model`, `enable_gain` | 材料缺省模型, `False` | 无 | `enable_gain` 为真时启用式 (7)，系数取 `avalanche_model` |
| `parameter` | 无 | 依参数 | 一个 `{"name", "value"}` 对象，在材料常数之后写入器件区域的一个 DEVSIM 区域参数，如 `{"name": "F_sat", "value": 2e5}`；一个器件文件写一个参数。名字须是该区域已有的参数，否则抛出 `ValueError: the device file sets parameter <name>, which region <region> does not have`。求权重场时区域材料换成介质 `gas`，这个参数不写入 |
| `U_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | 附加复合率（数值或表达式） |
| `frequency` | `ac.frequency` | Hz | 小信号与噪声频率 |
| `field.solver` | `SOLVER` | 见下表 | 逐层覆盖求解器设置 |
| `hemt_physics.transport_model` | 无 | 无 | `"drift_diffusion_v1"` 时转交 HEMT 求解 |
| `hemt_physics.al_mole_fraction` | 无（HEMT 时必填） | 无 | Al 组分 $x$，取 $[0, 1]$ |
| `hemt_physics.pseudomorphic_barrier` | 无（HEMT 时必填） | 无 | 势垒是否赝晶，取布尔；`drift_diffusion_v1` 只支持 `true` |
| `hemt_physics.ga_face` | 无（HEMT 时必填） | 无 | 是否 Ga 面，取布尔；`drift_diffusion_v1` 只支持 `true` |
| `hemt_physics.polarization_parameter_set` | 无（HEMT 时必填） | 无 | `"ambacher_1999"` 或 `"lee_2002"` |
| `hemt_physics.band_parameter_set` | 无（HEMT 时必填） | 无 | `"ambacher_1999"`、`"lee_2002"` 或 `"ibbetson_2000_x034"`（仅 $x = 0.34$） |
| `hemt_physics.polarization_spread_nm` | `5.0` | nm | 界面极化电荷在 GaN 侧的高斯展宽 |
| `hemt_physics.transport_v1` | 见含义栏 | 迁移率 $\text{cm}^2/(\text{V}\,\text{s})$、电压 V、次 | 转移扫描设置：`mu_n_gan_cm2_Vs`（`1000`）、`mu_n_algan_cm2_Vs`（`300`）、`drain_bias_V`（`0.05`）、`drain_ramp_steps`（`5`）、`gate_start_V`（`-3.0`）、`gate_stop_V`（`1.0`）、`gate_step_V`（`0.25`）、`gate_ramp_steps`（`20`）、`polarization_ramp_steps`（`20`）、`absolute_error`（`1e-12`）、`relative_error`（`1e-7`）、`maximum_iterations`（`100`） |
| `field_interpolation_bins` | `None`（各轴 `30`） | 个 | 3D 非规则点云的规则化箱数，按轴名给的字典，如 `{"x": 60, "y": 60, "z": 60}`；只给某些轴时其余轴取 `30`（由 [../stages/current.md](../stages/current.md) 传入） |
| `capacitance_pF` | 无 | pF | 单电极结电容，优先于场 |
| `depletion_depth` | `l_z` | $\mu\text{m}$ | 平行板估计的耗尽深度 |
| `bias_resistance_ohm` | `None` | $\Omega$ | 单电极偏置电阻 |
| `coupling_capacitance_pF` | `None` | pF | 单电极耦合电容，需同时给 `bias_resistance_ohm`，否则抛出 `ValueError` |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | `None` | $\Omega$, pF | 未耗尽层，必须成对给出 |
| `resistive_layer.sheet_resistance` | 无 | $\Omega$ | 方块电阻 |
| `resistive_layer.implanted`, `.thickness`, `.anneal` | 无 | $\text{cm}^{-2}$, $\mu\text{m}$, $^\circ\text{C}$ | 无 `sheet_resistance` 时按式 (21) 计算 |
| `resistive_layer.strips` | 无 | RC 格点号 | 行电路：条名到首末 RC 格点号 `[first, last]` |
| `resistive_layer.pads` | 无 | RC 格点号 | 网格电路：电极名到 `[x_first, x_last, y_first, y_last]` |
| `resistive_layer.grounded` | `{}` | RC 格点号 | 接地触点；行为 `[first, last]`，网格为矩形列表 |
| `resistive_layer.contact` | 无（有 `resistive_layer` 时必选） | 无 | 阻性层所在的网格接触名；权重势按这个接触求，存为 `weightingfield/<contact>/Potential_<V>V.pkl` |
| `resistive_layer.coupling.thickness`, `.permittivity` | 无 | $\mu\text{m}$, 无 | 电极下介质层 |
| `det_model` | 无 | 无 | 选解析场类型；含 `"3d"` 时 `Detector.capacitance` 在没有 `capacitance_pF` 时为 `None` |
| `depletion_voltage`, `input_doping` | `|bias.voltage|`, `1e12` | V, $\text{cm}^{-3}$ | 解析场 |
| `column_radius_um`, `column_cell_x_um`, `column_cell_y_um`, `readout_column_x_um`, `readout_column_y_um`, `ground_columns_um`, `relative_permittivity`, `weighting_series_terms` | 必选、`2*p_x`、`2*p_y`、单元中心、单元中心、四角、`11.9`、`100` | $\mu\text{m}$ / 无 | 解析场（三维柱与条/像素） |

### 求解器设置 `SOLVER`

器件文件写 `"field": {"solver": {...}}`，按下表的键路径嵌套，逐层叠在缺省设置上，只写要改的键，例如 `"field": {"solver": {"voltage_step": {"initial": 0.2, "decrease_factor": 0.25}, "saved_voltage_interval": 50.0}}`。

| 键路径 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `initial.absolute_error`, `.relative_error`, `.maximum_iterations` | `1e10`, `1e-4`, `100` | 无, 无, 次 | 初值求解 |
| `voltage_step.absolute_error`, `.relative_error`, `.maximum_iterations` | `1e20`, `1e-4`, `100` | 无, 无, 次 | 偏压步与单点电容的直流求解 |
| `voltage_step.initial` | `1.0` | V | 初始步长 |
| `voltage_step.increase_factor`, `.decrease_factor` | `2.0`, `0.5` | 无 | 成功放大、失败缩小倍数 |
| `flux_step.initial` | `0.01` | 无 | 初值里升注量的初始步长，占目标注量的比例 |
| `flux_step.increase_factor`, `.decrease_factor` | `2.0`, `0.5` | 无 | 升注量一步成功放大、失败缩小的倍数 |
| `saved_voltage_interval` | `100.0` | V | 存盘间隔 |
| `curve_voltage_interval` | `10.0` | V | IV/CV/噪声曲线点间隔 |
| `ac.real`, `ac.imaginary` | `1.0`, `0.0` | V | 小信号激励 |
| `ac.frequency` | `1000.0` | Hz | 小信号频率 |
| `weighting_tolerance` | `5e-2` | 无 | 行端残留权重势上限 $\delta$ |
| `crosstalk_tolerance` | `5e-2` | 无 | 判为耦合的互容占比下限 |

### 输出文件

文件写入场节点目录 `work/<device>/field/nodes/<节点号>/`。pickle 与 `Capacitance_*.json` 的偏压用 `voltage_label`（整数值写成整数，如 `Potential_200V.pkl`）；`.devsim`、`.dd`、`.undepleted.json`、`.cv.json` 用浮点格式（如 `200.0V.devsim`、`0.0V.undepleted.json`），零偏压的状态文件为 `0V.devsim`、`0V.dd`。负偏压照此带负号，如 `Potential_-100V.pkl`、`-100.0V.devsim`。

| 文件 | 内容、形状、类型 | 单位 |
| --- | --- | --- |
| `node.json` | `axes`、`read`、`solved`，见核心数据结构；HEMT 器件暂不写 `solved` | 偏压 V |
| `Potential_<V>V.pkl` | 节点电势，`values` 为 `(N,)` `float64` | `points` cm；V |
| `Electrons_<V>V.pkl`, `Holes_<V>V.pkl` | 电子、空穴浓度 | cm；$\text{cm}^{-3}$ |
| `TrappingRate_n_<V>V.pkl`, `TrappingRate_p_<V>V.pkl` | 电子、空穴俘获率（无俘获率的 TCAD 导入场不写出此对文件） | cm；$\text{s}^{-1}$ |
| `Conductive_<V>V.pkl` | 导电标志，`1.0` 或 `0.0` | cm；无 |
| `NetDoping_0V.pkl`（TCAD 为 `NetDoping_<V>V.pkl`） | 净掺杂 | cm；$\text{cm}^{-3}$ |
| `<V>V.undepleted.json` | DEVSIM 场：`voltage_V`、`undepleted_width_um`、`specific_resistance_ohm_cm2`、`specific_capacitance_pF`（全耗尽为 `null`）、`per`（`"cm^2"`） | V、$\mu\text{m}$、$\Omega\cdot\text{cm}^2$、$\text{pF/cm}^2$ |
| `<V>V.cv.json` | 单点电容子任务写出：`voltage_V`、`specific_capacitance_pF`、`per`（`"cm^2"`、`"cm"`、`"device"`）、`area_factor`、`frequency_Hz` | V、pF/单位、—、Hz |
| `weightingfield/<contact>/Potential_<V>V.pkl` | 权重势 | cm；无 |
| `weightingfield/<contact>/Capacitance_<V>V.json` | `unit`（一维 `"F/cm^2"`、二维 `"F/cm"`、三维 `"F"`）、`of`、`total`、`to`（各其余电极；拼接行为 `neighbour<k>` 及不读出的电极）；拼接行另有 `neighbours_coupled` | `unit` |
| `<V>V.devsim`, `<V>V.dd`, `0V.devsim`, `0V.dd` | DEVSIM 状态（供单点电容重载）与 Tecplot 数据 | cm, V |
| `<V>V.parameters.json`, `0V.parameters.json` | 存 `.devsim` 时 DEVSIM 里的全部参数：`global`、`device`、`regions.<区域名>` 三组，各是参数名到值的表；`.devsim` 不存参数，读回时靠它 | 各参数自己的单位 |
| `<det_name>.dat`, `weightingfield/<det_name>.dat`, `weightingfield/weightingfield.dat`, `last_solvable.dd`, `converted.devsim` | 网格、求解权重场的网格、权重场、收敛失败前一状态、TCAD 转换结果 | cm, V |
| `simIV<min>to<max>.root` | TTree `SicarTestIV`，分支 `voltage`、`Current` | V, A |
| `simCV<min>to<max>.root` | TTree `SicarTestCV`，分支 `voltage`、`CAP` | V, pF |
| `simnoise<min>to<max>.root` | TTree `SicarTestnoise`，分支 `voltage`、`Current` | V, — |
| `HEMT_TRANSPORT_IdVg.csv`, `HEMT_TRANSPORT_final_profile.csv`, `HEMT_TRANSPORT_final.devsim`, `HEMT_TRANSPORT_summary.json` | HEMT 分支的转移特性、末态剖面、状态与摘要 | V, mA/mm, $\text{cm}^{-3}$ |

### 画出的图

1D、2D、3D 器件的图都存进场节点目录的 `plots/`，样式见[出图（`supports/figures`）](../supports/figures.md)。

| 文件 | 内容 | 坐标单位 |
| --- | --- | --- |
| `plots/iv.png/.pdf` | IV 曲线：反向偏压（取绝对值）对漏电流（取绝对值），对数纵轴；比整条曲线的中位数低 6 个数量级以上的离群点（例如 pA 量级曲线上 0 V 的那一点）图上不画，`simIV` 文件里照旧保留；整条曲线都很小时照原样画；轴 `Reverse bias [V]`、`Leakage current [A]` | V, A |
| `plots/cv.png/.pdf` | 左：电容随反向偏压，轴 `Capacitance [pF]`；右：$1/C^2$ 随反向偏压，轴 `1/C² [pF⁻²]`；横轴 `Reverse bias [V]` | V, pF, $\text{pF}^{-2}$ |
| `plots/noise.png/.pdf` | 噪声电流随反向偏压，对数纵轴 `Noise current [A]` | V, A |
| `plots/doping.png/.pdf` | 1D 施主、受主浓度沿深度，对数纵轴；轴 `Depth [μm]`、`Doping [cm⁻³]` | μm, $\text{cm}^{-3}$ |
| `plots/potential_<V>V`, `plots/electric_field_<V>V`, `plots/trapping_rate_<V>V`（均有 `.png/.pdf`） | 1D 每档偏压的电势 `Potential [V]`、电场 `Electric field [kV/cm]`、电子（蓝）与空穴（红）俘获率同画一张，对数纵轴 `Trapping rate [s⁻¹]`；两者全为零（无辐照）时不画俘获率；`<V>` 写成最短形式（`200.0` 写作 `200`） | μm；V、kV/cm、$\text{s}^{-1}$ |
| `plots/weighting_potential_<contact>_<V>V`, `plots/weighting_field_<contact>_<V>V`（均有 `.png/.pdf`） | 1D 每个读出电极、每档算了权重场的偏压的权重势 `Weighting potential`、权重场 `Weighting field [cm⁻¹]`；与其他图同在 `plots/`，不在 `weightingfield/<contact>/` 下 | μm；无、$\text{cm}^{-1}$ |
| `plots/potential_<V>V`, `plots/electric_field_<V>V`（均有 `.png/.pdf`） | 2D、3D 每档偏压一张，三幅并排：左为二维切面（viridis 色图，色标为该量），中为深度剖面，右为横向剖面；轴 `Potential [V]`、`Electric field [kV/cm]` | μm；V、kV/cm |
| `plots/trapping_rate_<V>V`（`.png/.pdf`） | 2D、3D 电子（蓝）与空穴（红）俘获率的深度剖面，同画一张，对数纵轴；全为零（无辐照）时不画 | μm；$\text{s}^{-1}$ |
| `plots/weighting_potential_<contact>_<V>V`, `plots/weighting_field_<contact>_<V>V`（均有 `.png/.pdf`） | 2D、3D 每个读出电极的权重势、权重场，三幅同上；轴 `Weighting potential`、`Weighting field [cm⁻¹]` | μm；无、$\text{cm}^{-1}$ |
| `HEMT_TRANSPORT_IdVg.png/.pdf` | HEMT 转移特性 | V, mA/mm |

2D、3D 图的切面与剖面按 `mesh_axes` 取，轴标题写器件的轴：横向为 `x [μm]`、`y [μm]`，深度为 `Depth [μm]`。“中点”指该坐标在网格上的最小值与最大值的平均。

- 深度与 $x$ 的网格 `("z", "x")`：切面为整张网格；深度剖面取在 $x$ 的中点，横向剖面沿 $x$、取在深度的中点。
- 横截面网格 `("x", "y")`：切面为整张网格；没有深度，两条剖面分别沿 $x$（取在 $y$ 的中点）、沿 $y$（取在 $x$ 的中点）。
- 3D：切面为过 $y$ 中点的 $x$-$z$ 平面；深度剖面取在 $x$、$y$ 的中点，横向剖面沿 $x$、取在 $y$ 与深度的中点。
- 权重势、权重场：深度剖面取在该读出电极各节点横向坐标的平均处，即电极正下方；拼成一行单元时即中间单元的电极。
- 剖面和 3D 切面上的值在网格单元上线性插值得到。
- 每条剖面有一行小标题，写它取在哪里，如 `x = 29.0 μm`、`Depth = 25.0 μm`；3D 的切面写 `y = <值> μm`。
- 一幅图里的值起伏不到其中绝对值最大者的 1% 时，纵轴（切面为色标）从 0 画起，不贴着数据缩放，免得网格上的数值噪声看着像场的起伏。

## 参考文献

- [1] D. L. Scharfetter, H. K. Gummel, “Large-signal analysis of a silicon Read diode oscillator”, IEEE Trans. Electron Devices 16 (1969) 64, doi:10.1109/T-ED.1969.16566
- [2] S. M. Sze, K. K. Ng, *Physics of Semiconductor Devices*, 3rd ed., Wiley-Interscience (2007), sec. 1.5.4, doi:10.1002/0470068329
- [3] J. E. Sanchez, “DEVSIM: A TCAD Semiconductor Device Simulator”, J. Open Source Softw. 7 (2022) 3898, doi:10.21105/joss.03898
- [4] R. van Overstraeten, H. de Man, “Measurement of the ionization rates in diffused silicon p-n junctions”, Solid-State Electronics 13 (1970) 583, doi:10.1016/0038-1101(70)90139-5
- [5] T. Hatakeyama, T. Watanabe, T. Shinohe, K. Kojima, K. Arai, N. Sano, “Impact ionization coefficients of 4H silicon carbide”, Appl. Phys. Lett. 85 (2004) 1380, doi:10.1063/1.1784520
- [6] G. A. M. Hurkx, D. B. M. Klaassen, M. P. G. Knuvers, “A new recombination model for device simulation including tunneling”, IEEE Trans. Electron Devices 39 (1992) 331, doi:10.1109/16.121690
- [7] R. J. McIntyre, “Multiplication noise in uniform avalanche diodes”, IEEE Trans. Electron Devices ED-13 (1966) 164, doi:10.1109/T-ED.1966.15651
- [8] W. Shockley, “Currents to Conductors Induced by a Moving Point Charge”, J. Appl. Phys. 9 (1938) 635, doi:10.1063/1.1710367
- [9] S. Ramo, “Currents Induced by Electron Motion”, Proc. IRE 27 (1939) 584, doi:10.1109/JRPROC.1939.228757
- [10] W. Riegler, “An application of extensions of the Ramo–Shockley theorem to signals in silicon sensors”, Nucl. Instrum. Methods Phys. Res. A 940 (2019) 453, eq. 50, doi:10.1016/j.nima.2019.06.056, arXiv:1812.07570
- [11] M. Spera, D. Corso, S. Di Franco, G. Greco, A. Severino, P. Fiorenza, F. Giannazzo, F. Roccaforte, “Effect of high temperature annealing (T > 1650 °C) on the morphological and electrical properties of p-type implanted 4H-SiC layers”, Mater. Sci. Semicond. Process. 93 (2019) 274, doi:10.1016/j.mssp.2019.01.019, arXiv:2001.08021
- [12] S. Spannagel et al., “Allpix²: A modular simulation framework for silicon detectors”, Nucl. Instrum. Methods Phys. Res. A 901 (2018) 164, doi:10.1016/j.nima.2018.06.020
- [13] K. K. Thornber, “Applications of scaling to problems in high-field electronic transport”, J. Appl. Phys. 52 (1981) 279, doi:10.1063/1.328490
- [14] A. O. Konstantinov, Q. Wahab, N. Nordell, U. Lindefelt, “Ionization rates and critical fields in 4H silicon carbide”, Appl. Phys. Lett. 71 (1997) 90, doi:10.1063/1.119478
- [15] J. Schwandt, E. Fretwurst, E. Garutti, R. Klanner, C. Scharf, G. Steinbrück, “A new model for the TCAD simulation of the silicon damage by high fluence proton irradiation”, 2018 IEEE NSS/MIC, doi:10.1109/NSSMIC.2018.8824412, arXiv:1904.10234
- [16] M. A. Green, “Intrinsic concentration, effective densities of states, and effective mass in silicon”, J. Appl. Phys. 67 (1990) 2944, doi:10.1063/1.345414
- [17] F. Moscatelli, D. Passeri, A. Morozzi, R. Mendicino, G.-F. Dalla Betta, G. M. Bilei, “Combined Bulk and Surface Radiation Damage Effects at Very High Fluences in Silicon Detectors: Measurements and TCAD Simulations”, IEEE Trans. Nucl. Sci. 63(5) (2016) 2716, Table III, doi:10.1109/TNS.2016.2599560, arXiv:1611.10138
- [18] W. Riegler, G. Aglieri Rinella, “Point charge potential and weighting field of a pixel or pad in a plane condenser”, Nucl. Instrum. Methods Phys. Res. A 767 (2014) 267, doi:10.1016/j.nima.2014.08.044；显式级数见 W. Riegler, “Time resolution of silicon pixel sensors”, JINST 12 (2017) P11017, 附录 E, doi:10.1088/1748-0221/12/11/P11017
- [19] J. D. Jackson, *Classical Electrodynamics*, 3rd ed., Wiley (1999), sec. 3.12
- [20] A. Das, S. P. Duttagupta, “TCAD simulation for alpha-particle spectroscopy using SiC Schottky diode”, Radiat. Prot. Dosim. 167 (2015) 443, doi:10.1093/rpd/ncu369
- [21] Z. Li et al., “Mechanisms of proton irradiation-induced defects on the electrical performance of 4H-SiC PIN detectors”, JINST 21 (2026) P03010, doi:10.1088/1748-0221/21/03/P03010, arXiv:2503.09016
- [22] S. Mägdefessel, R. Mori, N. Sorgenfrei, U. Parzefall, “Understanding the frequency dependence of capacitance measurements of irradiated silicon detectors”, arXiv:2301.09371, eqs. (2), (3)
- [23] A. T. Collins, A. W. S. Williams, “The nature of the acceptor centre in semiconducting diamond”, J. Phys. C: Solid State Phys. 4 (1971) 1789, doi:10.1088/0022-3719/4/13/030
- [24] R. G. Farrer, “On the substitutional nitrogen donor in diamond”, Solid State Commun. 7 (1969) 685, doi:10.1016/0038-1098(69)90593-6
- [25] A. Mainwood, A. M. Stoneham, “Stability of electronic states of the vacancy in diamond”, J. Phys.: Condens. Matter 9 (1997) 2453, doi:10.1088/0953-8984/9/11/013
- [26] J. W. Slotboom, H. C. de Graaff, “Measurements of Bandgap Narrowing in Si Bipolar Transistors”, Solid-State Electronics 19 (1976) 857, doi:10.1016/0038-1101(76)90043-5
- [27] J. W. Slotboom, “The $pn$-product in silicon”, Solid-State Electronics 20 (1977) 279, doi:10.1016/0038-1101(77)90108-3
