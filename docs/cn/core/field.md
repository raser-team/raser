# 器件场（`core/field`）

`src/raser/core/field/` 从 [器件定义](device.md) 取得几何、掺杂、偏压与辐照设定，在现行代码中从器件 JSON 的单一 `mesh` 段按需读取网格（规划中的由 `field` 段设置在多套网格间选配尚未实现），从 [材料模型](model.md) 取得能带、介电常数、迁移率、复合寿命与碰撞电离系数。它用 DEVSIM 求解器件在给定偏压与辐照注量下的电势、载流子浓度、俘获率与导电区，再求各读出电极的权重势、单位条长互容、IV/CV 曲线与一维器件的未耗尽体区参数，也可以从 Sentaurus TDR 文件导入场。结果写入场节点 `field/nodes/<节点号>/`，每个偏压一个场节点，节点记录为 `node.json`；[载流子输运](current.md) 通过 `DevsimField` 读取插值后的电场、掺杂、俘获率、导电标志、权重势与平面雪崩增益，[电子学读出](readout.md) 通过 `field_circuit` 与 `device_circuit` 取得器件的等效 SPICE 电路。命令行入口见 [../stages/field.md](../stages/field.md)。

## 物理

### 泊松方程与漂移-扩散方程

DEVSIM 在器件网格上联立求解电势与电子、空穴浓度。空间电荷由自由载流子、净掺杂和带电的辐照缺陷组成，电流由漂移与扩散组成，两种载流子的连续性方程通过复合与碰撞电离耦合。代码求解的稳态方程组为：

$$\nabla\cdot\bigl(\varepsilon\,\nabla\psi\bigr) = -q\,\bigl(p - n + N_{\text{net}} + N_t^{+} - N_t^{-}\bigr) \tag{1}$$

$$\nabla\cdot\mathbf{J}_n = q\,(U - G_{\text{ii}}), \qquad \nabla\cdot\mathbf{J}_p = -q\,(U - G_{\text{ii}}) \tag{2}$$

$$U = U_{\text{SRH}} + U_{\text{const}} + U_r \tag{3}$$

其中：

- $\psi$：静电势，$\text{V}$；
- $\varepsilon = \varepsilon_r \varepsilon_0$：介电常数，$\text{F/cm}$（$\varepsilon_0 = 8.8541878128\times10^{-14}\ \text{F/cm}$，$\varepsilon_r$ 取 [model.md](model.md) 的 `RELATIVE_PERMITTIVITY`：Si `11.9`、SiC `9.76`、Diamond `5.7`）；
- $q = 1.602176634\times10^{-19}\ \text{C}$：元电荷（`ElectronCharge`）；
- $n$、$p$：电子、空穴浓度，$\text{cm}^{-3}$；
- $N_{\text{net}} = N_D - N_A$：净掺杂（`NetDoping = Donors - Acceptors`），$\text{cm}^{-3}$；
- $N_t^{+}$、$N_t^{-}$：带正电的施主型缺陷与带负电的受主型缺陷浓度（`TrappedHoles`、`TrappedElectrons`），$\text{cm}^{-3}$，见式 (11)；无辐照模型时为零；
- $\mathbf{J}_n$、$\mathbf{J}_p$：电子、空穴电流密度，$\text{A/cm}^2$；
- $U$：净复合率，$\text{cm}^{-3}\,\text{s}^{-1}$；$U_{\text{const}}$ 为附加复合率，等于器件文件中体产生率 `G_const` 的相反数；$U_r$ 为辐照缺陷的复合率，见式 (12)；
- $G_{\text{ii}}$：碰撞电离产生率，$\text{cm}^{-3}\,\text{s}^{-1}$，见式 (7)、(7a)；不启用雪崩项时为零。

三维 Gmsh 网格可以设置 `mesh.gmsh_mesh.tetrahedral_quadrature: true`，改用四面体的几何体积和 Voronoi 面积分。此选项默认关闭，使用条件是：

- 网格是三维的，只有一个区域；`doping` 展开 `define` 后只有坐标表达式 `Donors` 和 `Acceptors`，不带 `Donors_ir` 等其他键；否则抛出 `ValueError`（`Donors` 或 `Acceptors` 缺失时为 `KeyError`）。
- 掺杂在单元重心取值。跨越掺杂界面的单元整个按重心处的浓度计入，不报错，所以网格面应与界面重合；渐变掺杂的误差由单元尺寸决定。
- 每条边的 Voronoi 面面积不为负。面积为负时载流子浓度会解成负值，加载网格时逐边检查，低于 $-10^{-7}$ 乘以边长平方即抛出 `ValueError`，其余负的舍入值置零。Delaunay 剖分在内部满足这一条；靠外边界的单元和面，外接圆心还须落在区域以内。
- 单元重心处的浓度不为负，否则抛出 `ValueError`；算出无穷大或非数的表达式由 DEVSIM 报错。

节点体积与固定电荷：每个四面体的体积是顶点行列式绝对值的六分之一（cm³），四个顶点各分得四分之一。节点分得的体积之和指定为 DEVSIM 的 `node_volume_model`，未耗尽区的统计、单元量（如 Hurkx 场强）到节点的平均也用这套体积。静电初值和漂移扩散的泊松方程把单元重心处的施主、受主浓度乘以单元体积后平分给四个顶点，再除以节点体积，共享节点两侧的固定电荷因此按各自的体积计入。其余用到掺杂的地方仍取节点坐标处的值：接触、迁移率、禁带变窄、4H-SiC 的 SRH 寿命、导电区与未耗尽区的判定，以及输出的 `NetDoping`。掺杂图 `mesh_doping` 按单元重心值着色（见[画出的图](#画出的图)）。权重场不引入固定掺杂电荷。

边通量系数取该边的 Voronoi 面面积（cm²）：各四面体的部分按外接圆心所在的一侧带正负号相加，均匀电场在内部节点的净通量因此为零。DEVSIM 自带的 `EdgeCouple` 对各部分取绝对值，外接圆心落在单元或面之外时偏大。节点体积与 Voronoi 体积逐点不同、总和相同。碰撞电离的积分也用这个面面积，按四面体体积分给各单元（见式 (7b)）。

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

代码对应关系：`physics_drift_diffusion.CreateSiliconDriftDiffusion` 依次建立 `CreatePE`（式 1）、`CreateMobility`（式 4 的迁移率）、`CreateBernoulli` 与 `CreateElectronCurrent`/`CreateHoleCurrent`（式 4、5）、`CreateSRH`（式 3、6）、`CreateECE`/`CreateHCE`（式 2）。`create_parameter.create_parameter` 按 DEVSIM 区域材料 `Silicon`、`SiliconCarbide`、`Diamond`、`gas` 写入常数。式 (4) 的迁移率与 [current.md](current.md) 的漂移是同一个式子：器件 `Material` 的 `mobility`（模型由器件文件的可选键 `mobility_model` 选，不写时取材料缺省模型，见 [model.md](model.md)）。`physics_drift_diffusion.CreateMobility` 把它写成边模型 `ElectronMobility`、`HoleMobility`，$T$ 取区域参数 `T`，$E$ 取 `abs(ElectricField)`，边上的值是两端节点按各自净掺杂 `NetDoping@n0`、`NetDoping@n1` 求得的迁移率的平均（先求迁移率再平均，不先平均掺杂，pn 结两端异号的掺杂不会相消）；同一式子取 $N$ = `NetDoping`、$E = 0$ 写成节点模型 `ElectronLowFieldMobility`、`HoleLowFieldMobility`，供式 (18) 与未耗尽体区电阻使用。边模型对电势的导数按链式法则取 $\partial\mu/\partial E \cdot \partial|E|/\partial\psi$，其中 $\partial\mu/\partial E$ 用前向差分 $[\mu(E+h)-\mu(E)]/h$，$h = 10^{-5}|E| + 0.01\ \text{V/cm}$；它只进 Newton 的雅可比，不改变解。硅与金刚石使用固定的 SRH 寿命。4H-SiC 的电子与空穴寿命按节点的施主与受主浓度之和以及区域温度计算，公式与出处（Zhao 等，第 378 页式 (7)、第 379 页表 1）见 [model.md](model.md) 的「SRH 复合」一节。

所有电极按欧姆接触处理（各调用处 `set_contact_type` 均为 `None`）：电极节点上 $n = n_0$、$p = n_i^2/n_0$（$N_{\text{net}} > 0$）或 $p = p_0$、$n = n_i^2/p_0$（$N_{\text{net}} \le 0$），电势 $\psi = V_{\text{bias}} + V_T \ln(n_0/n_i)$ 或 $\psi = V_{\text{bias}} - V_T \ln(p_0/n_i)$，其中 $n_0 = 10^{-10} + \tfrac12\bigl|N_{\text{net}} + \sqrt{N_{\text{net}}^2 + 4n_i^2}\bigr|$，$p_0$ 同式但 $N_{\text{net}}$ 取负。方程组与接触条件改写自 DEVSIM 示例 [3]。

### 碰撞电离

高场区的载流子在一个平均自由程内获得足以电离晶格的能量，产生次级电子-空穴对。DEVSIM 求解中，产生率由两种载流子的电流与各自的电离系数给出：

$$G_{\text{ii}} = \frac{\alpha_n(E)\,|J_n| + \alpha_p(E)\,|J_p|}{q} \tag{7}$$

其中 $\alpha_n$、$\alpha_p$ 为电子、空穴碰撞电离系数（$\text{cm}^{-1}$），$E$ 为网格边上的场强（$\text{V/cm}$）。系数公式取自 [model.md](model.md)：判断阈值时用 $|E|$，其余处用 $|E| + 1\ \text{V/cm}$，使 $b/E$ 有限（`EDGE_FIELD`、`EDGE_FIELD_IN_THRESHOLDS`）。

式 (7) 用于一维网格。二维和三维网格上，$E$ 取三角形或四面体内的场强，$|J|$ 换成电流沿电场的分量，逆着电场时取零：

$$G_{\text{ii}} = \frac{\alpha_n(|\mathbf{E}|)\,\max(\mathbf{J}_n\cdot\mathbf{E},0) + \alpha_p(|\mathbf{E}|)\,\max(\mathbf{J}_p\cdot\mathbf{E},0)}{q\,|\mathbf{E}|} \tag{7a}$$

一条边只带有电流和电场的一个分量：$J_e$ 为式 (4)、(5) 的边电流，$E_e = (\psi_0-\psi_1)/L_e$，$L_e$ 为边长。$\mathbf{J}\cdot\mathbf{E}$ 的体积分近似为各边 $J_eE_eA_eL_e$ 之和，$A_e$ 是连续性方程所用的面面积（二维为长度）。文献 [29] 附录 C 以此离散焦耳热中电流与准费米势梯度的点积；RASER 把它推广到碰撞电离，把准费米势梯度换成静电势梯度，系数 $\alpha(|\mathbf{E}|)/|\mathbf{E}|$ 按单元取值。

各边的乘积有正有负，直接相加，电流逆着电场的单元会得到负的产生率。先求和再截去负值在三维做不到：DEVSIM 的单元模型在一条边上取值时，读不到四面体对边的电流。所以 RASER 只加正的乘积，二维也这样做。对单元 $T$ 和一种载流子：

$$\int_T \max(\mathbf{J}\cdot\mathbf{E},0)\,dV \approx \sum_{e\in T} \max(J_eE_e,0)\,A_{e,T}L_e \tag{7b}$$

- $A_{e,T}$ 是 $A_e$ 分给单元 $T$ 的部分。未设 `tetrahedral_quadrature` 时，它与 `EdgeCouple` 一致：二维是边的中点到外接圆心的距离，三维是单元自己那部分面的两小块各取绝对值再相加；设了以后，$A_e$ 按共用这条边的各四面体的体积分配。
- 式 (7b) 乘以 $\alpha/(q|\mathbf{E}|)$ 就是这种载流子在整个单元里的产生率，每条边的一项平分给两端节点。它对电势和载流子浓度的导数都写进求解矩阵，小信号电容和电导用的是同一个矩阵。
- 二维网格上，电导率均匀、三角形没有钝角时，电流沿电场则两边相等，正好反向则都为零。夹角为 $\theta$ 时右边可能偏大，但不超过 $|\mathbf{J}||\mathbf{E}|(1+\cos\theta)/2$ 的积分：20° 时最多大约 3.2%，30° 时约 7.7%。90° 及以上时式 (7a) 为零，右边可以不为零，90° 时最多是 $|\mathbf{J}||\mathbf{E}|$ 积分的一半，120° 时四分之一。所以产生率不低于式 (7a)，也不高于用 $|\mathbf{J}|$ 代替电流沿电场分量的写法。偏大多少随边的方向而变，把网格按同样的方向加密并不能消除。
- 三维网格没有这样的界限，只保证产生率不为负。单个四面体可以偏大也可以偏小；场和电流处处相同时，偏差在整片网格内部相加后抵消，场在几个单元内变化明显时不会完全抵消。击穿电压须加密网格来核对，见下表。
- 器件 `SCIPP-DJ-LGAD-3-strip` 在 −200 V、`Virtual-HEPHY-SiC-AC-LGAD` 在 500 V 时，夹角超过 20° 的单元占两种载流子产生率的都不到 $10^{-12}$。这里以准费米势的下降方向代表电流方向。

单元场强 $|\mathbf{E}|$ 取 $\sqrt{|\nabla\psi|^2 + (1\ \text{V/cm})^2}$（单元模型 `CellField`），零场时式 (7a) 不会除零。系数公式与一维相同，边上的场强换成单元场强。

二维网格和未设 `tetrahedral_quadrature` 的三维网格，边通量用 DEVSIM 的 `EdgeCouple`。它对外接圆心落在单元外的单元（三角形即有一个钝角）的面取绝对值，电场和产生率都因此有误差。内置的直角二维网格没有钝角。沿半径排列的网格总有钝角：四边形切成的三角形，最大角在每圈 24 段时是 97.5°，段数越多越接近 90°。下表的二维同轴结击穿电压偏低，主要由此而来；只加密径向时更低，沿圆周加密才接近一维解。用这样的网格算弯曲的结，要沿圆周方向加密，直到击穿电压不再变化。

下表是硅的一个同轴结：内外半径 0.5 和 3 µm，内侧 $n$ 型、外侧 $p$ 型各有 0.25 µm 厚的重掺杂层，浓度 $5\times10^{17}\ \text{cm}^{-3}$，中间 $p$ 型 $10^{15}\ \text{cm}^{-3}$。径向步长在内、外两个掺杂交界处为 0.01 和 0.015 µm，中间最大 0.1 µm。温度 300 K，用 `"vanOverstraeten"`。击穿电压取直流倍增因子的倒数外推到零的偏压，按半径的一维解为 49.6 V。“–”为没有算：

| 网格 | 每圈 24 段 | 48 段 | 96 段 |
| --- | --- | --- | --- |
| 二维，网格沿半径排列 | 47.4 V | 48.9 V | 49.3 V |
| 同上，径向步长减半 | 45.9 V | 48.5 V | 49.2 V |
| 二维，径向的边从内到外共扭转 0.6 圈，钝角三角形很多 | 31.2 V | 43.3 V | – |
| 三维，设 `tetrahedral_quadrature`，网格沿半径排列 | 49.2 V | 49.4 V | – |
| 同上，径向步长减半 | 49.2 V | – | – |

仅当 `has_avalanche` 为真（器件文件 `enable_gain` 为真）时，`physics_avalanche.CreateImpactGeneration` 把器件 `Material` 的 `impact_ionization` 写成边模型（二维和三维为单元模型）`Ion_coeff_n`、`Ion_coeff_p`，与 [current.md](current.md) 的倍增是同一个式子；模型由器件文件的 `avalanche_model` 选，不写时取材料缺省模型：

- `Silicon`：`"vanOverstraeten"`（缺省），van Overstraeten–de Man 系数 [4]；`"Okuto"`，Okuto–Crowell 系数（[model.md](model.md) 式 (13)）；
- `SiliconCarbide`：`"Hatakeyama"`（缺省），Hatakeyama 系数 [5]；`"Thornber"`，Thornber 系数 [13, 14]（[model.md](model.md) 式 (17)）；
- `Diamond`：没有雪崩模型。

名字不在该材料能选的模型里时，构造 `Material` 就抛出 `ValueError`，场求解与 current 都在这一步报错。

`DevsimField` 另提供一维平板倍增的稳态积分，供 [current.md](current.md) 的 `"planar_integral"` 算法使用。沿深度 $z$，从电子离开的一面 $b$ 起积分 [7]：

$$K(z) = \exp\!\int_b^z (\alpha_n - \alpha_p)\,dz', \qquad I_{\text{bd}} = \int_0^W \alpha_p K\,dz \tag{9}$$

$$G(z) = \frac{K(z)}{1 - I_{\text{bd}}} - 1 \tag{10}$$

其中 $W$ 为网格深度（$\text{cm}$），$I_{\text{bd}}$ 为击穿积分（无量纲），$G(z)$ 为深度 $z$ 处产生的一对载流子额外增加的对数。这里的系数由器件 `Material` 的 `cal_coefficient` 给出，与式 (7)、(7a) 的模型是同一个式子（见 [model.md](model.md)）。

### 缺陷与俘获率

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

`physics_irradiation.CreateIrradiation` 根据 `defect.irradiation_model` 和 DEVSIM 区域材料选择缺陷表。`"Schwandt"` 和 `"Perugia"` 仅适用于 `Silicon`，材料不符时抛出 `ValueError`。`"CommonDefect"` 按半导体区域的材料查表。目前只有 `SiliconCarbide` 有内置表，其他半导体材料的表均未定义。求解器在写入缺陷参数前对未定义的表抛出 `ValueError`。非内置名字仅在显式传入非空 `custom_defect` 时采用自定义列表，否则抛出 `ValueError`（已移除的 `"XingChen"` 同样抛出 `ValueError`）。有 `defect` 块且求解电场时建立辐照项；其余情况俘获率为 `0`。缺陷字典的 `"type"` 不是 `"donor"` 或 `"acceptor"` 时抛出 `ValueError`。

三种材料的 `custom` 模式都从[器件组件](../components/device.md)的 `defect.levels` 读取能级。求解器将 `energy_from_band_ev` 转为距参考带边的 `depth_ev`，并用 `density_scale` 同时乘以 `density_cm3` 和 `g_int_cm1`，得到式 (11) 的 $N_{0,i}$ 和 $g_i$。`custom_defect` 将这份列表传给零偏压延拓和漂移扩散求解，延拓比例 $s$ 只在初始化期间变化。

`"Schwandt"` 是 Hamburg Penta Trap Model [15]（本项目对照文献 [15] Fig.1a 与 Fig.3 实算验证后，为 `"Schwandt"` 选用 `"Slotboom"` 禁带变窄口径——文献 [15] 原文未点名 Slotboom，仅给出五缺陷与 Hurkx 参数——因此选用 `"Schwandt"` 且器件文件未写 `bandgap_narrowing` 时自动启用 `"Slotboom"`；显式写成非 `"Slotboom"` 值——包括显式写 `null`——时抛出 `ValueError`，不静默覆盖；校验顺序见 [model.md](model.md)），`"Perugia"` 是 p 型 FZ 硅的三能级体损伤模型，参数逐项取自 Moscatelli 等 2016 [17] 的 Table III（p. 2721，适用注量 $\le 7\times 10^{15}\ \text{n/cm}^2$；原文更高注量对应 Table IV、V 修改 $E_c - 0.46\ \text{eV}$ 截面，本库未实现）：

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

> 注：`"Perugia"` 表取自 Moscatelli 等 2016 [17] Table III，仅适用 $\Phi \le 7\times 10^{15}\ \text{n/cm}^2$（更高注量对应原文 Table IV、V，本库未实现）。

金刚石与硅、碳化硅使用相同的缺陷电荷定义。空施主贡献正电荷，满受主贡献负电荷，两类缺陷均可俘获电子和空穴。式 (11)–(13) 使用求解所得的电子和空穴浓度。金刚石欧姆接触的电势等于偏压，不掺杂节点在接触处的电子和空穴浓度为 $n_f=1\ \text{cm}^{-3}$，漂移扩散初值为 $\max(N_{\text{net}},n_f)$ 和 $\max(-N_{\text{net}},n_f)$。$n_f$ 没有出处，是数值上能解的假设；加偏压后体内的电子、空穴来自接触处的 $n_f$，缺陷占据率随之而定。

HPTM（`"Schwandt"`）的电子与空穴热速度 $v_{\mathrm{th},n}(T)$、$v_{\mathrm{th},p}(T)$ 取自 Green 1990 [16]（式 (10)–(12) 与 Table I，见 [model.md](model.md) 式 (19d)–(19e)；$300\ \text{K}$ 时分别为 $2.046\times10^7\ \mathrm{cm/s}$ 与 $1.681\times10^7\ \mathrm{cm/s}$）。HPTM 论文 [15] 未给出热速度。

HPTM 对 `Ip` 使用 Hurkx、Klaassen 与 Knuvers 1992 [6, 15] 的陷阱辅助隧穿模型（硅隧穿有效质量 $m^* = m_0 m_t$，$m_t = 0.25$ 见文献 [6] p. 331, 334–335）。令 $x = |E|/E_0$，其中特征场强 $E_0 = \sqrt{8 m_0 m_t (k_B T)^3}/(q\hbar) = F_\Gamma(T) / \sqrt{3}$，$F_\Gamma(T) = \sqrt{24 m_0 m_t (k_B T)^3}/(q\hbar)$ 为文献 [6] 附录式 (A3) 的场标度，$m_0$ 为电子静质量。节点场强取相邻网格边（一维）或单元（二维和三维）场强的体积加权均方根。以 $k_BT$ 为单位，按文献 [6] 式 (9a)–(9b) 统一以对应带边为能量基准，电子势垒为 $a_n=\max\!\bigl[0,\min\bigl((E_g/2 - E_t)/(k_BT),\,\ln(N_c/n)\bigr)\bigr]$，空穴势垒为 $a_p=\max\!\bigl[0,\min\bigl((E_g/2 + E_t)/(k_BT),\,\ln(N_v/p)\bigr)\bigr]$。当 $a>0$ 且 $x>0$ 时，令 $b=\sqrt a$、$z=\sqrt{bx}-\sqrt{b^3/x}$，对文献 [6] 式 (7) 的隧穿积分按驻相/鞍点近似（低场段 $x\le b$ 保留积分上限，在 $a\to\infty$ 极限下因 $x^2/3=(|E|/F_\Gamma)^2$ 且 $\sqrt{\pi}\,x\cdot 2 = 2\sqrt{3\pi}\,|E|/F_\Gamma$ 严格退化为文献 [6] 式 (A2)；高场段 $x>b$ 为文献 [6] 附录式 (A4) 的端点展开）给出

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

$$\nabla\cdot\bigl(\varepsilon_r\varepsilon_0\,[1 + 10^{10}\,c_0 c_1]\,\nabla\phi_w\bigr) = 0, \qquad \phi_w\big|_{\text{读出电极}} = 1, \quad \phi_w\big|_{\text{其他电极}} = 0 \tag{15}$$

其中：

- $\phi_w$：无量纲权重势；
- $c_0$、$c_1$：一条网格边两端节点的导电标志（`Conductive`，`1.0` 或 `0.0`），来自该偏压的 `Conductive_<V>V.pkl`，判据见式 (18)；两端都导电的边的介电常数放大 `CONDUCTOR_PERMITTIVITY` $= 10^{10}$ 倍，导体内残留的权重势量级为 $10^{-10}$；不接触任何电极的导电区浮空，同时接触两个电极的导电区报错（见“权重场求解”第 4 步）；
- $\varepsilon_r$：该点所在区域自己的相对介电常数：半导体区域取器件材料的值（Si `11.9`、SiC `9.76`、Diamond `5.7`），氧化层区域（网格里 `material` 为 `"SiO2"` 或 `"Oxide"`）取 `3.9`（[model.md](model.md) 的 `OXIDE_RELATIVE_PERMITTIVITY`）。`DevsimMesh._regions` 把半导体区域的材料换成 `"gas"`（`n_i = 1e-9`），氧化层区域保留原名；掺杂换成 `Acceptors = "0"`、`Donors = "1"`。只有一种介质时权重势与 $\varepsilon_r$ 的值无关；两种介质的界面上 $\varepsilon_r E_\perp$ 连续。

所以“按电阻率换材料”在代码里的做法是：低电阻率或未耗尽的节点当作导体并入电极，其余（包括耗尽的半导体和氧化层）当作各自介电常数的介质。`weighting.take_conductors_into_electrodes` 实现这一步。

一个读出电极重复排成一行（`read_out_contact` 只列一项、`read_ele_num > 1`）时，网格只画一个单元。权重势在这个单元左右各拼 $s$ 个单元的一行上求一次，代码按全耗尽器件中权重势随距离衰减的估计取初始的 $s$：

$$s_0 = \Bigl\lceil \frac{d}{\pi\,p}\,\ln\frac{2}{\delta} \Bigr\rceil \tag{16}$$

其中 $d$ 为 `l_z`，$p$ 为 `p_x`（均为 $\mu\text{m}$），$\delta$ 为 `weighting_tolerance`；远离电极处权重势按 $\exp(-\pi x/d)$ 衰减，行端的反射使该处加倍（`cells_to_fall_off` 的注释）。$\delta$ 大到式 (16) 给出 $s_0 < 0$ 时（如 ITk 条带 $\delta = 5$ 得 $s_0 = -1$），`build` 在读取 `crosstalk_tolerance` 与建网格之前抛出 `ValueError`，写明 `field.solver.weighting_tolerance` 与算出的 $s$；$s_0 = 0$ 时不扩展行。

同一个解给出该条到其余各电极的单位条长互容：

$$C_j = \frac{|Q_j|}{V_1} \tag{17}$$

其中 $Q_j$ 为第 $j$ 个电极上的接触电荷，$V_1 = 1\ \text{V}$ 为读出电极上置的电压；解里各区域已经带着自己的介电常数，电荷就是器件的电荷，不再乘 $\varepsilon_r$；二维网格上 $Q_j$ 单位 $\text{C/cm}$、$C_j$ 单位 $\text{F/cm}$，一维网格上为 $\text{C/cm}^2$ 与 $\text{F/cm}^2$，三维为 $\text{C}$ 与 $\text{F}$。离读出条 $k$ 个位置的左右两条合为一个电极 `neighbour<k>`。不成行的器件也按式 (17) 求每个读出电极到其余电极的电容；导电区已并进电极，这就是耗尽部分的电容，读出取它作结电容。

器件写有 `cross_section.front_layers` 时，权重势也在正面各层和外面的空气里求解，式 (17) 计入经过它们的电力线。其他器件的内置网格里，`"air"` 区域只用来放电极，里面不解电势，所以经器件表面以外空气的那部分电力线没有计入式 (17)，条间电容偏小。TCAD 导入的场在空气里也解（“TCAD 场的导入”第 5 步）。

`cross_section` 里金属压在介质上的电极有两个导体：注入条是收集载流子的接收极，金属是读出极。权重势只求接收极一侧的一个：注入条连同它上方的金属同置 $1$、其余电极置 $0$，感应电流全部流入注入条节点，再由器件网表分到金属和邻条。载流子到达电极后，它在金属上直接感应的净电荷为零，这个做法给出的总电荷与两个导体分开计算相同；停在硅表面、没有到达电极的载流子不满足这一条。

两个导体各自的电容来自第二个解：只有读出条的金属置 $1\ \text{V}$，它的注入条与其余电极置 $0$。由各接触的电荷得到

$$C_{\text{c}} = \frac{|Q_{\text{implant}}|}{V_1}, \qquad C^{\text{mm}}_j = \frac{|Q_{j,\text{metal}}|}{V_1}, \qquad C^{\text{mi}}_j = \frac{|Q_{j,\text{implant}}|}{V_1}, \qquad C^{\text{ii}}_j = C_j - C^{\text{mm}}_j - 2C^{\text{mi}}_j \tag{17a}$$

其中 $C_{\text{c}}$ 为耦合电容；$C^{\text{mm}}_j$、$C^{\text{mi}}_j$、$C^{\text{ii}}_j$ 为这根条与第 $j$ 个位置的条之间金属–金属、金属–注入条、注入条–注入条的电容；$C_j$ 为式 (17) 的总互容；单位都是 $\text{F/cm}$。到背面电极的电容只分金属和注入条两份，$C^{\text{mi}}_j$ 取零。

阻性电荷共享层（器件文件有 `resistive_layer`）是连续的一片导体，对漂移的载流子是一个平面电极：权重势只求一个，是层所在的接触 `resistive_layer.contact` 置 $1$、其余电极置 $0$ 的解，在器件自己的网格上按式 (15) 求得，一维网格上即平板的权重势。RC 格点不各求权重势；总的感应电流落到哪几个 RC 格点由 [current.md](current.md) 按载流子的横向位置分配。器件文件有 `resistive_layer` 而 `resistive_layer.contact` 缺失、为 `null` 或空串时，`assets.weighting_contacts` 抛出 `ValueError`，写明器件名和这个键。

### 导电区的划分

求解后，代码按每个节点的电阻率与耗尽程度判定它在该偏压下是否导电：

$$\text{导电} \iff \rho < \rho_0 \ \ \text{或}\ \ \bigl(|N_{\text{net}}| > 0 \ \text{且}\ n_{\text{maj}} > 0.5\,|N_{\text{net}}|\bigr), \qquad \rho = \frac{1}{q(\mu_n n + \mu_p p)} \tag{18}$$

其中 $\rho$ 为电阻率（$\Omega\cdot\text{cm}$），$\rho_0$ = `RESISTIVITY` $= 10\ \Omega\cdot\text{cm}$，$n_{\text{maj}}$ 为多子浓度（$N_{\text{net}} > 0$ 的 n 型节点取 $n$，$N_{\text{net}} < 0$ 的 p 型节点取 $p$），`UNDEPLETED` $= 0.5$ 为每个净掺杂离子对应的多子数阈值：第二条判多子是否还在、未被耗尽，从别处溢入的少子不算，少子只经第一条的电阻率计入，$q$ 取 `1.602176634e-19` C。无净掺杂的节点只看电阻率。DEVSIM 求解的场用节点零场迁移率 `ElectronLowFieldMobility`、`HoleLowFieldMobility`（见式 (4) 下的说明）；TCAD 导入的场用文件里每个节点的 `eMobility`、`hMobility`。实现为 `conductive.conductive`，判定结果写成 `Conductive_<V>V.pkl`，同时用于式 (15) 与 [current.md](current.md) 的“已收集”判定（`DevsimField.get_conductive`）。

$\rho_0$ 是固定的，不随信号频率变：电阻率为 $\rho$ 的区域在 $\omega\varepsilon\rho \ll 1$ 时才像导体（硅在 $\rho_0$ 处 $\varepsilon\rho \approx 10\ \text{ps}$），判据不看 $\omega$。按第二条并进电极的高阻未耗尽体区，它的频率依赖由式 (19) 的 $R_{\text{und}} \parallel C_{\text{und}}$ 补回。

### 器件电路参数

器件在电子学网表中表示为电容、电阻与感应电流源组成的网络（`DeviceCircuit`）。每个读出电极 `<e>` 的耗尽层电容 $C_{\text{dep}}$ 接在 `<e>_pad` 与耗尽层背面的节点 `undepleted` 之间，感应电流源与它并联；所有读出电极共用这一个 `undepleted` 节点。未耗尽体区为 $R_{\text{und}} \parallel C_{\text{und}}$，接在 `undepleted` 与地之间。可选的偏置电阻 $R_{\text{bias}}$ 从 `<e>_pad` 接地，可选的耦合电容 $C_{\text{c}}$ 接在 `<e>_pad` 与读出端 `<e>_port` 之间。

条形器件与阻性层器件用同一组节点名：

- 接收极：注入条为 `<e>_pad`，阻性层的 RC 格点为 `layer_<格点>`；感应电流源只接在接收极上；
- 读出极：隔着介质时为 `<e>_port`；直接接触时与接收极是同一个节点 `<e>_pad`；
- `DeviceCircuit.outputs` 记录读出点。指定 `metal_resistance_ohm_per_cm` 时，读出点为 `<e>_end`，与读出极之间接 $R_{\text{m}} = r_{\text{m}}L/3$；没有写时就是读出极。

$r_{\text{m}}$ 为金属条单位长度的电阻，$\Omega/\text{cm}$，$L$ 为条长，$\text{cm}$。$r_{\text{m}}L/3$ 是远端开路的均匀 RC 线在 $\omega r_{\text{m}}L\,C \ll 1$ 时从一端看进去的电阻，$C$ 为整条的电容；频率更高时实际电阻更小，这个取法使噪声偏大。

器件的每个电阻（偏置电阻、金属条电阻、阻性层各段电阻及未耗尽体区电阻）热噪声在器件温度上：生成它的元件行时就在行尾写 `dtemp=<temperature - 300.15>`，`temperature` 是器件文件的键（K，有限正数；布尔值、字符串、`null` 都不算数，不符合时抛出 `ValueError`，没有电阻的器件同样检查），`300.15` 是电路温度 $27\ ^\circ\text{C}$（`CIRCUIT_TEMPERATURE_C`）。`dtemp` 不改变阻值。`planar_circuit`、`resistive_row` 与 `resistive_grid` 用参数 `temperature_k` 接收它，缺省 `None` 时电阻在电路温度上。

结电容 $C_{\text{dep}}$ 由 `junction_capacitance` 依次取：器件文件 `capacitance_pF`（用户指定值）、场在该偏压给出的电容、`Detector.capacitance` 的平行板估计（读出面积除以 `depletion_depth`，缺省 `l_z`）；三者都没有时抛出 `ValueError`。场电容是权重场按式 (17) 存下的 `Capacitance_<V>V.json` 的 `total` 乘 `area_factor`：常规器件每个读出电极取自己的，有 `resistive_layer` 的器件取 `resistive_layer.contact` 的那一个；DEVSIM 求解的场与 TCAD 导入的场都写这个文件。场节点在该偏压没有权重场时，结电容取平行板估计。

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

- 体区节点的条件是有净掺杂、$n_{\text{maj}} > 0.5|N_{\text{net}}|$（多子同式 (18)）且 $\rho \ge 10\ \Omega\cdot\text{cm}$（电极下的重掺杂层不算）；体区节点的电导率 $q(\mu_n n + \mu_p p)$ 不是有限正数（如迁移率为零）时没有电阻率可求和，抛出 `ValueError`；
- 1D：求和遍及相邻两节点都属于未耗尽体区的网格区间 $k$；$w_k$ 为区间宽度（cm），$\bar\rho_k$ 为两端节点电阻率的平均（$\Omega\cdot\text{cm}$）；
- 2D、3D：求和遍及未耗尽体区节点 $i$；$V_i$ 为节点体积（DEVSIM 的 `node_volume_model` 指定的体积，默认是 `NodeVolume`，2D 为 $\text{cm}^2$，3D 为 $\text{cm}^3$），$\rho_i$ 为节点电阻率；$S$ 为网格在电极平面内的跨度（2D 为横向宽度 cm，3D 为横向面积 $\text{cm}^2$）；$W_{\text{und}}$ 为未耗尽层的平均厚度；
- $r$：$\Omega\cdot\text{cm}^2$；$c$：$\text{F/cm}^2$；$\varepsilon$：区域参数 `Permittivity`，$\text{F/cm}$；
- $A$：1D 取 `area_factor`，2D、3D 取 $l_x l_y$，$\text{cm}^2$。

全耗尽时 $W_{\text{und}} = 0$，`undepleted` 节点直接接地。器件文件可以用 `undepleted_resistance_ohm` 与 `undepleted_capacitance_pF` 成对给定 $R_{\text{und}}$、$C_{\text{und}}$，优先于场。

一维的集总模型是精确的。二维、三维中共用节点只保留所有电极同相的那一部分，对所有电极信号之和是精确的，对单个电极在成形时间远大于 $\max(\tau_0, 2\tau_r)$ 时趋于精确，对相邻电极的信号不准（$\tau_r = \varepsilon\rho$，$\tau_0 = \tau_r\,l_z/d_0$，$d_0 = l_z - W_{\text{und}}$ 为耗尽深度）。二维、三维器件有未耗尽层时，组装器件电路的一步打印一条警告，给出偏压、$d_0$、$\tau_r$ 与 $\tau_0$，说明偏压过低、未耗尽层的集总参数对相邻电极不准。

条形电极行（一个读出电极重复排布、没有 `resistive_layer` 的器件，`field_circuit` 读 `Capacitance_<V>V.json`）中，相隔 $k$ 个位置的两条之间接电容 $C_k = \tfrac12 C_{\text{neighbour}k}\,L$，$k \le$ `neighbours_coupled`，$L$ 为条长 `l_y`（换成 cm）；每条接到 `undepleted` 的电容为 $C_{\text{total}}L$（或 `capacitance_pF`）减去它到行内其他条的互容之和，行端的条只算它实有的邻条；行里有一条的这份电容不大于零时抛出 `ValueError`。只为击中条附近的一段条搭电路时（`part_of_row`），每根条仍按它在整行里的位置取这份电容，段外的条在虚地上：段内一根条到段外各条的互容接在这根条与地之间（`C<条>_left_out`），段外各条接到 `undepleted` 的电容之和接在 `undepleted` 与地之间（`C_undepleted_rest`）。

读出极是金属的条形行，$C_k$ 按式 (17a) 拆成三类：注入条之间接 $\tfrac12C^{\text{ii}}_kL$，金属之间接 $\tfrac12C^{\text{mm}}_kL$，每根条的金属到对方的注入条接 $\tfrac12C^{\text{mi}}_kL$。金属接到 `undepleted` 的电容（`C<条>_port_depleted`）是第二个解里金属除耦合电容以外的电容之和，减去它到行内其他条的部分；注入条的这份电容是整条的那一份再减去金属的。段外的条同样在虚地上（`C<条>_port_left_out`）。耦合电容取 `coupling_capacitance_pF`，没有写时取 $C_{\text{c}}L$。

条形行的电路记录另给出读出端之间的电容 `between_ports`，与 LCR 表的测法相同：中间一条的读出极加 $1\ \text{V}$、$100\ \text{kHz}$ 的交流电压，左右相邻两条的读出极接地并量电流，其余读出极悬空。器件有偏置电阻时，各注入条分别通过偏置电阻接地。

$$C_{\text{port}} = -\frac{1}{L}\operatorname{Re}\frac{I_{-1} + I_{+1}}{j\omega V_1} \tag{17b}$$

其中 $I_{\pm1}$ 为两条相邻读出极流入器件的电流，$\text{A}$；$C_{\text{port}}$ 的单位为 $\text{F/cm}$。程序按长条阵列中部的条计算，采用全耗尽近似，将 `undepleted` 视为地，忽略金属条电阻。即使实际阵列很短，计算 `between_ports` 时也要计入两侧所有参与耦合的近邻。扣除条间互容和金属对背面的电容后，如果注入条对背面的电容不大于零，程序抛出 `ValueError`。

阻性电荷共享层（`resistive_layer`）把层切成宽为间距的 RC 格点，每个 RC 格点是一个节点，经耗尽层电容接到 `undepleted`；相邻 RC 格点之间接层电阻：

$$C_{\text{node}} = c_A\,w\,l, \qquad R_{\text{row}} = \frac{R_\square}{l}\,w\,\Bigl(1 - \frac{m}{2}\Bigr), \qquad R_{\text{grid}} = R_\square\,\frac{w_\parallel}{w_\perp}\Bigl(1 - \frac{m}{2}\Bigr) \tag{20}$$

其中 $c_A = C_{\text{dep}}/(w\,l)$ 为单位面积耗尽层电容（$\text{F/m}^2$，$C_{\text{dep}}$ 为一个 RC 格点的结电容）；$w$、$l$ 为 RC 格点宽度（`p_x`）与条长（`l_y`），$\text{m}$（网格中为 `p_x`、`p_y`）；$R_\square$ 为方块电阻，$\Omega$；$m \in \{0, 1\}$ 为这对 RC 格点中位于电极下的个数（电极从 RC 格点边缘开始，离邻 RC 格点中心半个 RC 格点）；网格中 $w_\parallel$、$w_\perp$ 为沿电阻方向与垂直方向的 RC 格点宽度。电极下的 RC 格点并成一个节点；给出 `coupling` 时电极经介质耦合到层上，层在电极下连续，每个 RC 格点到电极的电容为 $\varepsilon_0\varepsilon_r w l / t$（$t$ 为 `coupling.thickness`，器件文件里以 $\mu\text{m}$ 给出，代码换成 m）。耦合与接地只取 `resistive_layer.coupling` 与 `resistive_layer.grounded`；器件文件同时写了顶层 `bias_resistance_ohm`、`coupling_capacitance_pF` 或 `metal_resistance_ohm_per_cm`（不为 `null`）时，`device_row` 与 `device_grid` 抛出 `ValueError`。 阻性层的直流通路可经接地触点，或经直接接触该层的读出电极及其外部电路。两种通路都缺少时，构造电路会抛出 `ValueError`。

方块电阻 $R_\square$ 取器件文件 `resistive_layer.sheet_resistance`，没有时由铝注入 4H-SiC 层的模型算出 [11]：

$$R_\square = \frac{1}{q\,p\,t\,\mu}, \qquad N = \frac{D}{t}, \quad N_A = N\,a(T_a), \quad N_D = N\,\frac{\langle N_D\rangle}{10^{20}}, \quad \mu = \frac{\langle\mu_H\rangle}{\mu_{\text{drift}}(300\,\text{K}, 10^{20})}\,\mu_{\text{drift}}(T, N) \tag{21}$$

$$a(T_a) = \min\!\Bigl[1,\ \exp\Bigl(b + \frac{s}{k_B T_a}\Bigr)\Bigr] \tag{22}$$

其中：

- $D$：注入剂量 `implanted`，$\text{cm}^{-2}$；$t$：层厚 `thickness`（$\mu\text{m}$，代码换成 cm）；$N$：注入浓度，$\text{cm}^{-3}$；
- $a$：退火后成为受主的比例；$T_a$：退火温度 `anneal`（$^\circ\text{C}$，代码加 $273.15$ 换成 K）；$s$、$b$：$\ln(N_A/10^{20})$ 对 $1/(k_B T_a)$ 的线性拟合斜率（eV）与截距，拟合点为文献表 1、2 在 $1675$、$1775$、$1825\ ^\circ\text{C}$ 的三组测量；$k_B = 8.617333262\times10^{-5}\ \text{eV/K}$；
- $\langle N_D\rangle$、$\langle\mu_H\rangle$：三组测量的补偿施主浓度与霍尔迁移率的平均；$\mu_{\text{drift}}$：`Material("SiC").cal_mobility` 的零场空穴迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$；
- $p$：自由空穴浓度，由 [model.md](model.md) 的 `free_holes("SiC", "Al", N_A, N_D, T)` 按不完全电离求得，$\text{cm}^{-3}$；$T$：器件温度，K。

近似：退火温度在 $1675$–$1825\ ^\circ\text{C}$ 以外时，式 (22) 是外推。

### 解析场

`simple.py` 给出一维漂移场配上平板、条/像素、三维柱电极权重势的闭式 toy 场，接口与 `DevsimField` 的查询方法同名。本模块只供脚本与测试直接构造对照场，不参与 `raser` 命令行流程，也不被任何环节导入。

线性耗尽场（`LinearDepletionField1D`，代码注释称仿照 Allpix² [12]）：

$$E_z(z) = \operatorname{sgn}(V)\,\max\!\Bigl[0,\ \frac{|V| - V'_d}{d_{\text{eff}}} + \frac{2V'_d}{d_{\text{eff}}}\Bigl(1 - \frac{s}{d_{\text{eff}}}\Bigr)\Bigr]\times10^4 \tag{23}$$

$$d_{\text{eff}} = \begin{cases} d\sqrt{|V|/|V_d|}, & |V| < |V_d| \\ d, & |V| \ge |V_d| \end{cases}, \qquad V'_d = \min(|V_d|, |V|) \tag{24}$$

其中 $E_z$ 单位 $\text{V/cm}$（$10^4$ 由 $\text{V}/\mu\text{m}$ 换算），$V$ 为偏压，$V_d$ 为全耗尽电压（V），$d$ 为厚度（$\mu\text{m}$），$s = d - z$（`deplete_from_implants=True`，缺省）或 $s = z$，$z$ 先截到 $[0, d]$。$V \ge 0$ 时 $\operatorname{sgn}(V) = +1$；$V = 0$ 时各处场为 $0$。低于全耗尽电压时 $s > d_{\text{eff}}$ 的区域场为零，即未耗尽区。三种解析场的掺杂取常数 `doping_cm3`（缺省 $10^{12}\ \text{cm}^{-3}$），俘获率恒为 $0$。

平板（`AnalyticPlanarField`）：$\phi_w = z/d$（$z$ 截到 $[0, d]$），位置在 $[0, l_x]\times[0, l_y]$ 以外时 `get_w_p` 抛出 `ValueError`；电场为式 (23)。

条与像素（`AnalyticStripPixelField`）：电极为宽 $a$ = `pitch_x_um`、长 $b$ 的矩形（像素 $b$ = `pitch_y_um`；条依次取 `sensor_y_um`、`pitch_y_um`、`pitch_x_um`），权重势为两接地平板间矩形电极的镜像级数 [18]：

$$\phi_w = \frac{1}{2\pi}\Bigl\{F(x, y, u) - \sum_{n=1}^{N}\bigl[F(x, y, 2nd - u) - F(x, y, 2nd + u)\bigr]\Bigr\} \tag{25}$$

$$F(x, y, u) = \sum_{\pm,\pm} (\pm)(\pm)\arctan\frac{x_\pm\,y_\pm}{u\,\sqrt{x_\pm^2 + y_\pm^2 + u^2}}, \qquad x_\pm = x \pm \tfrac{a}{2},\ y_\pm = y \pm \tfrac{b}{2} \tag{26}$$

其中 $(x, y)$ 为相对电极中心的位置（$\mu\text{m}$），$u = d - z$ 为到电极平面的距离，$N$ = `weighting_series_terms`（缺省 `100`）；$F$ 中 $(x_+, y_+)$ 与 $(x_-, y_-)$ 两项取正、交叉两项取负；结果截到 $[0, 1]$。只列一个读出电极（`central_electrode`）时不论序号，电极中心都在器件中央；否则同器件表，序号 $k = iN_y + j$ 的电极中心为 $(e_x + (i + \tfrac12)p_x,\ e_y + (j + \tfrac12)p_y)$，其中 $N_x$、$N_y$ 为 `x_ele_num`、`y_ele_num`，$e = (l - Np)/2$ 为各轴第一格的低边（`geometry.first_edge`）；条只有一行（$N_y \ne 1$ 抛出 `ValueError`），中心 $y = l_y/2$。直接构造时 `weighting_series_terms` 仍是第 12 个位置参数，$N_x$、$N_y$ 只能按关键字 `electrodes_x`、`electrodes_y` 给出；`central_electrode=False` 时必须给 `electrodes_x`（像素还须给 `electrodes_y`），缺少、不是正整数（布尔值、`3.5`、`3.0`、`nan`、`inf` 均拒绝）时抛出 `ValueError`；给出的计数不论是否用到都按同一规则检查，条带显式给出的 `electrodes_y` 须为整数 1。工厂原样传入器件表的计数，不先转换。

三维柱（`AnalyticColumn3DField`）：在 $W\times H$ 的矩形单元（缺省 $2p_x \times 2p_y$）内用零边界的正弦级数求二维解，忽略 $z$。权重势为读出柱上 49 个源点平均的格林函数，按柱面一点 $(x_r + r_c, y_r)$ 归一；电势为权重势与均匀空间电荷解的叠加，两者都是矩形区域上 Dirichlet 问题的本征函数展开 [19]：

$$\mathcal{G}(x, y) = \sum_{m,n=1}^{M}\frac{4}{WH}\,\frac{\overline{\sin k_m x_s \sin k_n y_s}}{k_m^2 + k_n^2}\,\sin k_m x\,\sin k_n y, \qquad \phi_w = \frac{\mathcal{G}(x, y)}{\mathcal{G}(x_r + r_c, y_r)} \tag{27}$$

$$u_1 = \sum_{m,n\ \text{奇}}\frac{16}{\pi^2 mn\,(k_m^2 + k_n^2)}\sin k_m x\,\sin k_n y, \qquad P = u_1 - \frac{u_1(x_r + r_c, y_r)}{\mathcal{G}(x_r + r_c, y_r)}\,\mathcal{G} \tag{28}$$

$$\psi = -V\phi_w + \frac{qN}{\varepsilon_0\varepsilon_r}\,P, \qquad \mathbf{E} = \Bigl(V\nabla\phi_w - \frac{qN}{\varepsilon_0\varepsilon_r}\nabla P\Bigr)\times10^4 \tag{29}$$

其中 $k_m = m\pi/W$、$k_n = n\pi/H$（$\mu\text{m}^{-1}$），$M$ = `series_terms`；源点为柱心与半径 $0.35r_c$、$0.65r_c$、$0.9r_c$ 上的 8、16、24 点；$(x_r, y_r)$ 为读出柱位置（缺省单元中心），$r_c$ 为柱半径（$\mu\text{m}$）；$N$ 为 `doping_cm3`，$\varepsilon_r$ 缺省 `11.9`；$\psi$ 单位 V，$\mathbf{E}$ 单位 $\text{V/cm}$（$q N/(\varepsilon_0\varepsilon_r)$ 先按 SI 算出再乘 $10^{-12}$ 换成 $\text{V}/\mu\text{m}^2$）。位置先截到单元内；读出柱内 $\phi_w = 1$，接地柱（缺省四角）内 $\phi_w = 0$，其余截到 $[0, 1]$。由式 (29)，读出柱相对接地柱的电势差为 $-V$：`strip_pixel_field_from_detector` 在器件 `bias.electrode` 是读出电极时取 $V = -V_{\text{bias}}$，否则取 $V = V_{\text{bias}}$，使两电极的电势差与器件设定一致。这个电势差取在式 (28) 的归一化点 $(x_r + r_c, y_r)$ 上（`3d_column_series` 为 $(28, 25)\ \mu\text{m}$，读出电极偏置 $-50$ V 时为 $-50$ V）；柱内只把 $\phi_w$ 固定为 $1$，$P$ 不被强制，柱内电势仍按级数取值（同一例柱心 $(25, 25)\ \mu\text{m}$ 相对接地柱为 $-59.55$ V）。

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
| `taun`, `taup` | Si `1e-3`/`1e-3`；SiC 见 [model.md](model.md) 的「SRH 复合」（Zhao 等式 (7)、表 1）；Diamond `5.6e-7`/`2.4e-7` | s | `SRH_LIFETIME`, `SIC_SRH_LIFETIME` | 无 |
| `n1`, `p1` | $n_i$ | $\text{cm}^{-3}$ | SRH 陷阱取本征能级 | 无 |
| `n_i`（`gas`） | `1e-9` | $\text{cm}^{-3}$ | 权重场介质 | 无 |
| `EDGE_FIELD` 偏移 | `1` | V/cm | 电离系数中 $|E| + 1$ | 无 |
| `CellField` 的下限 | `1` | V/cm | 二维、三维单元场强，式 (7a) | 无 |
| 缺陷能量换算 `e` | `1.602176634e-19` | J/eV | `CreateIrradiation` | 无 |
| `CONDUCTOR_PERMITTIVITY` | `1e10` | 无 | 式 (15)，DEVSIM 与 TCAD 权重场 | 无 |
| `RESISTIVITY` | `10.0` | $\Omega\cdot\text{cm}$ | 式 (18) | 无 |
| `UNDEPLETED` | `0.5` | 无 | 式 (18) | 无 |
| `ELEMENTARY_CHARGE_C` | `1.602176634e-19` | C | `conductive.py`（本地别名 `ELEMENTARY_CHARGE`）、`simple.py` | 无 |
| 接触 $n_0$ 偏移 | `1e-10` | $\text{cm}^{-3}$ | 欧姆接触浓度 | 无 |
| 最小偏压步长 | `1e-7` | V | 偏压扫描放弃条件 | 无 |
| 装配线程数 `ASSEMBLY_THREADS`、任务粒度 `ASSEMBLY_TASK_SIZE` | 默认上限 `4`、`1024` | 个 | `solver_section.main`、`saved_point.load_point`、`tcad.import_field`、`tcad.complete_weighting`：DEVSIM 模型装配（线性求解保持 `OMP_NUM_THREADS=1`） | `--threads` |
| 电流平衡容差 `BALANCE_TOLERANCE` | `1e-4` | 无 | 偏压扫描每步与单点电容的电流平衡 | 无 |
| 电流平衡下限 `BALANCE_FLOOR` | 各维均为 `1e-18` | 1D $\text{A/cm}^2$、2D $\text{A/cm}$、3D A | 以 DEVSIM 原始接触电流的单位计入容差，允许舍入噪声 | 无 |
| 最小注量步长 | `1e-7` 倍目标注量 | $\text{cm}^{-2}$ | 初值里升注量的放弃条件 | 无 |
| 行单元扩展倍数 | `1.5`，上限 `2` 倍 $s_0$ | 无 | 权重场单单元拼接 | 无 |
| 单元宽度容差 | `1e-6` 倍 `p_x` | 无 | `createRowOfCells` | 无 |
| 节点重合容差 | `1e-9` 倍网格跨度 | 无 | `createRowOfCells`、`take_conductors_into_electrodes` | 无 |
| `STEP` | `1.0e-5` | cm | 未提供单元导数时的差分步长 | 无 |
| TCAD 介电常数 | Silicon `11.9`、SiliconCarbide `9.76`（两者均使用材料模型的 `RELATIVE_PERMITTIVITY`）、Oxide `3.9`、Nitride `7.5`、Oxynitride `5.7`（介于 Oxide 与 Nitride 之间、随含氮量近似线性，取中点）、SRO `5.0`（硅富氧化物，介于 Oxide 与 Silicon 之间，按线性混合取氧化物里约含 14% 体积的硅）；Aluminum、Tungsten 为导体；Oxynitride、SRO 不是测量值 | 无 | `tcad.PERMITTIVITY`、`METALS` | 无 |
| TCAD 电极钳位系数 | `1e20` | 无 | `set_up_weighting` 的 `Hold` | 无 |
| TCAD 权重场收敛 | 绝对 `1e-6`、相对 `1e-6`、`20` 次 | 无 | `solve_weighting` | 无 |
| `DEFAULT_RELATIVE_PERMITTIVITY` | `11.9` | 无 | `simple.py` 三维柱，取材料模型的硅相对介电常数 | `relative_permittivity` |
| 解析场掺杂 | `1.0e12` | $\text{cm}^{-3}$ | `simple.py` | `input_doping` |
| `VACUUM_PERMITTIVITY_F_M` | `8.8541878128e-12` | F/m | 阻性层耦合电容 | 无 |
| 铝注入参考层 | 浓度 `1e20` $\text{cm}^{-3}$、厚 `300e-7` cm、测量温度 `300.0` K、表 `ANNEALED` | 见左 | `implanted_aluminium.py` | 无 |

求解器的收敛设置 `SOLVER` 可由器件文件 `field.solver` 改写，见 [接口](#求解器设置-solver)。

`saved_point.assembly_threads(threads=None)` 计算每个进程的 DEVSIM 装配线程数。命令行通过 `--threads N` 显式指定正整数时，`threads_available` 直接采用该值。省略时，线程数为 `max(1, min(4, available_cpus // P))`。

- `available_cpus` 取 CPU 亲和性允许的核数与批作业分配核数中的最小值。亲和性不可用或为空时，使用 `os.cpu_count()`，至少为 1。批作业核数取自正整数环境变量 `PYTHON_CPU_COUNT`、`SLURM_CPUS_PER_TASK`、`PBS_NP`、`NSLOTS`，以及 `_CONDOR_JOB_AD` 指向的常规文件（最大 64 KiB）中的 `CpusProvisioned` 和 `RequestCpus`。后两项只读取数值，不计算 ClassAd 表达式。
- `P` 是本地进程池通过 `RASER_LOCAL_WORKERS` 传给子进程的并发数，缺失或无效时取 1。现有命令行按顺序求场，通常 `P = 1`。例如 24 核下并行调度 8 个求场进程，每个进程默认使用 3 个线程。

求场和加载存点（`saved_point.load_point`、`saved_point.capacitance`）时，`saved_point.configure_assembly(threads=None)` 按本次设置配置线程。存点不保存也不恢复线程参数。线性求解保持 `OMP_NUM_THREADS=1`。

### 网格

内置二维单节距网格可在 `mesh.2D_mesh` 中指定 `symmetric_triangles: true`。此选项要求一个求解区域、表面金属接触、横向中线节点和两侧逐深度对称的分点。`createRowOfCells` 保留全部硅节点和接触边，在求解前按节距中线反射左半单元的三角形连接。直流求解使用原半导体材料和一个节距，权重场按同样的三角形重复各单元。电极占位用的空气区只参与初始接触划分。辐照模型用单元场强作体积加权投影，因此横向网格的对称性包含三角形连接。网格缺少中线或配对节点时抛出 `ValueError`。 拼接时先合并相邻单元的公共节点，再按每个节距的中线分割整个网格。

现行实现中，网格仍写在器件 JSON 的单一 `mesh` 段里，由 `core/field` 按求解维度读取；规划设计是将网格拆出器件文件归属 `field`、由 `field` 段设置在多套网格间指定（几何只保留各层厚度、材料与电极在哪一面等器件固有性质），但该拆出与多套网格选配在现行代码中尚未实现。

写有 [`cross_section`](../components/device.md#条形器件的横截面) 的条形器件，其 `mesh.2D_mesh` 由剖面生成：注入区、层和节距的每条边界上都有网格线，边界处横向步长 0.5 µm、深度步长 0.1 µm，离开边界按 1.35 倍放大，最大分别为 2 µm 和 6 µm。剖面左右对称时生成 `symmetric_triangles: true`。

1. **取坐标轴**：[器件模型](device.md#场截面的放置)的 `mesh_axes` 给出存盘坐标对应的器件轴：1D 为 `("z",)`；2D 为 `("x", "y")`（`mesh.plugin` 为真，即横向 $x$-$y$ 平面网格）或 `("z", "x")`；3D 为 `("x", "y", "z")`（`mesh.mesher == "sde"`，供 `raser field <器件> -ext=<TCAD_FILE>` 外部 TCAD 导入分支使用，由 `solver_section.read_of` 转交 `tcad.read_of`）或 `("z", "x", "y")`（`mesh.gmsh_mesh` 三维网格）。DEVSIM 内部长度单位为 cm。
2. **建网格**（`DevsimMesh.mesh_define`）：求单单元拼接的权重场时（$s > 0$）调用 `createRowOfCells`；否则 1D 读器件 JSON 里 `mesh.1D_mesh` 的 `mesh_line`、`region`、`contact`；2D 配置了非空 `mesh.gmsh_mesh` 时读 Gmsh 网格文件，否则读 `mesh.2D_mesh`（`mesh_line`、`region`、`contact`）；在 DEVSIM 建网路径下，3D 一律读 `mesh.gmsh_mesh` 的 Gmsh 网格文件，不构造 `sde` 网格（三维 `sde` 器件的 JSON 写 `mesh.mesher = "sde"` 且无 `mesh.gmsh_mesh`，仅走 `-ext=<TCAD_FILE>` 外部导入分支，不经 `DevsimMesh` 或 `createGmshMesh`）。`dimension` 不是 1、2、3 时抛出 `ValueError`。说明键的处理见[器件文件加载规则](device.md#器件文件查找与读取)。建网格之前先核对器件 JSON 里有没有这套网格：1D 要 `mesh.1D_mesh`，3D 要 `mesh.gmsh_mesh`，2D 配置了非空 `mesh.gmsh_mesh` 时要它、否则要 `mesh.2D_mesh`。器件 JSON 没有 `mesh`、`mesh` 为 `null` 或 `{}`、或 `mesh` 里只有别的键（如 `mesh.mesher = "sde"`、`mesh.tcad_mesh.file`，它们描述的是外部 TCAD 网格）时，未带 `-ext` 进入 DEVSIM 建网路径即抛出 `ValueError`，写明器件名、缺的完整键名与 `mesh` 里实际写了什么，提示补上这套网格或改用 `raser field <器件> -ext=<TCAD_FILE>` 导入；这套网格缺 `mesh_line`、`region`、`contact`（Gmsh 网格为 `file`、`region`、`contact`）中的键时，抛出 `ValueError`，列出缺的完整键名（如 `mesh.1D_mesh.contact`）。`createGmshMesh`（以及 `mesh_draw`）通过 `Detector.file()`（或挂接了已解析路径映射的 `Reading.file()`）读取 `mesh.gmsh_mesh.file`，自身不触发 Gmsh 生成；文件缺失时的只读报错见 [device.md](device.md#电容计算与辅助查询)。各区域的名字由网格自己起，与器件名无关；Gmsh 网格文件里物理组的名字写在 `gmsh_name`。代码里没有“主区域”：参数、掺杂、方程、存盘都按区域逐个建，见[分区域求解](#分区域求解)。
3. **权重场的材料与掺杂**：求权重场时 `_regions` 把区域材料换成 `"gas"`；`"SiO2"`、`"Oxide"` 区域保留原名，内置 2D 网格里的 `"air"` 区域也保留（Gmsh 网格不保留），`setDoping` 把掺杂换成 `Acceptors = "0"`、`Donors = "1"`。
4. **掺杂**：`Acceptors` 取 `doping.Acceptors`，有 `doping.Acceptors_ir` 时以 `+` 相接；`Donors` 同理；`NetDoping = Donors - Acceptors`。按区域建的掺杂见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支)。不求权重场的 1D 器件画 `plots/doping`。最后写出 `<det_name>.dat`（Tecplot）。
5. **单单元拼接**（`createRowOfCells`）：
   - 只支持非 `plugin` 的 2D 网格，否则抛出 `ValueError`；
   - 先建一个单元，读出其节点坐标（深度、横向）；单元宽度与 `p_x` 之差超过 $10^{-6}\,p_x$ 时抛出 `ValueError`；
   - 把单元沿横向复制 $2s + 1$ 份，坐标按 $10^{-9}$ 倍单元宽度取整后相同的节点是重合节点，合并为一个，坐标取原值（背面仍在器件背面上）；合并后的节点数不等于 $(2s+1)N - 2s\,N_{\text{face}}$（$N_{\text{face}}$ 为一个侧面上的节点数）时抛出 `ValueError`，即两个侧面的节点必须一一对应；
   - 中间单元的读出电极保留原名；距中间 $k$ 个单元的两份读出电极合为 `neighbour<k>`；不读出的电极在所有单元上合为一个；整行一个区域，材料 `"gas"`，电极材料 `"metal"`；
   - 器件写有 `cross_section.front_layers` 时，程序先拼接硅单元，再沿整行添加正面各层与空气的节点。跨过节距边界的金属仍属于同一根条，只有与求解区域相邻的表面属于接触。每层至少 6 步，空气的相对介电常数为 1，空气高度取场深与 4 个节距中的较大者，顶部法向电位移为零。金属内部挖空，它的每个面都是接触：金属贴着硅时并入所属电极，都压在介质上时为 `<电极>_metal`，邻条的为 `neighbour<k>_metal`。整行仍是一个区域，每条网格边带介电常数 `LayerPermittivity`：边两侧三角形的介电常数按各自的对偶面长度加权平均，再除以体区半导体的介电常数，边通量乘以它。

### 参数化 Gmsh 网格生成与校验（`gmsh_mesh`）

`src/raser/core/field/gmsh_mesh/` 提供纯网格生成与发布前校验能力，不导入 `stages` 或 `lifecycle`，不操作缓存目录、文件锁或 `node.json`：

1. **按文件名找生成器（`src/raser/core/field/gmsh_mesh/__init__.py`）**：`mesh.gmsh_mesh.file` 写裸文件名 `<名字>.msh` 时，它的生成器是内置器件目录 `src/raser/components/device/` 里的 `<名字>.py`，大小写须一致；`core` 里不登记具体器件。有这样的生成器，称该文件名已注册（目前是 [`3d_column_series.msh` 与 `3D-LGAD.msh`](../components/device.md)）。没有同名脚本，或脚本没有在顶层声明 `geometry_keys`（如须手动运行的 `CNM-Run9088-S1M-2.py`），就是未注册，仅走外部文件，查找时也不执行该脚本。项目 `components/device/` 里的脚本不会被当作生成器运行。对外暴露纯只读且不导入 `gmsh` 的接口：`registered_generator(filename)`、`is_registered(filename)`、`project_geometry(generator, device_dict)` 与 `mesh_fingerprint_inputs(filename, device_dict)`。
2. **生成器模块定义与参数投影（`MeshGenerator`）**：每个生成器模块须声明以下名字，由 `MeshGenerator.of` 读入，文件名取自脚本名：
   - `geometry_keys: tuple[str, ...]`：读取的器件几何键清单；
   - `spec_version: int`：整数规格格式版本；
   - `dimension: int`、`unit: str`（`"cm"`）、`axes: tuple[str, ...]`、`plugin: bool`：有效维度、坐标单位、节点轴向与横向截面开关；
   - `shared_sources: tuple[tuple[str, Path], ...]`（可选，默认 `()`）：生成器依赖的共用模块清单，每项为 `(逻辑键名, 模块文件路径)`，由 `MeshGenerator.of` 读入并自动纳入 `inputs.code_hashes`；
   - `generate(geometry, gmsh_mesh, output_path)`：接收经过 `project_geometry` 投影后的几何参数字典 `geometry`、规范化后的 `mesh.gmsh_mesh` 字典 `gmsh_mesh` 与输出路径 `Path` `output_path`。
   `project_geometry` 按 `geometry_keys` 从器件定义中提取键值（缺键抛出 `KeyError`），使生成器读取不到 `bias.voltage`、`defect`、`mode` 等指纹之外的输入。生成器放在器件文件旁，一个模块一个生成器，几何要求见[器件页](../components/device.md)；模块的 `generate` 只写文件、不返回值，摘要由 `generate_mesh` 返回。`inputs.code_hashes` 由 `mesh_fingerprint_inputs` 对生成器模块、`validator.py` 以及 `shared_sources` 声明的共用模块（如 `"transfinite"`）源码自动计算，不手写。生成器新读的几何键须同时加进 `core/device/build_device.py` 的器件键白名单 `_DEVICE_FIELDS`，否则读器件 JSON 时校验拒绝该键。`dimension`、`axes`、`plugin` 是生成器写出的网格，调用方（[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)）在生成前核对器件的有效维度、`mesh_axes` 与 `mesh.plugin` 与之一致，不一致抛出 `ValueError`。
3. **结构化 `transfinite` 网格导出（`transfinite.py`）**：主入口 `export_recombined_msh22(output_path, dimension, *, sort_3d_nodes=True, quad_tie_breaker=None, max_2d_angle_deg=None)` 将 Gmsh 重组（`Recombine`）结构化四边形/六面体转为 DEVSIM 所需 MSH 2.2 单纯形（节点按 `.17g` 精度写出），二维中已有的非退化三角形与三维纯四面体体组原样保留。二维四边形逐格选取最小化最大内角的对角线切分为正向三角形，两方案最大角余弦差 $\le 10^{-7}$ 时调用可选 `quad_tie_breaker`（缺省取 `(q0, q2)` 对角线）以维持镜像对称；给定 `max_2d_angle_deg` 时任一三角形超限即抛出 `ValueError`。三维六面体在 `sort_3d_nodes=True`（默认）时先对各坐标轴做相对包围盒尺度的间隙聚类再字典序重排节点，使正交块落入纯 Kuhn 6-tet 切分（`False` 时保持原节点顺序），再按 Dompierre（1999）基于全局最小顶点号的规范表无 Steiner 点地切分为 5 或 6 个正向四面体（若任意子四面体非正则视作折叠/退化六面体直接抛出 `ValueError`）；三维禁止混用六面体与四面体体单元（混用即抛出 `ValueError`），三维接触面四边形同样连接最小全局顶点号与其对角顶点切分为两个三角形，并在写出前逐一核验所有三维接触面三角形均落在体四面体表面上，确保全六面体多块共享面与接触面 100% 协调。遇到未重组的棱柱/金字塔、三维六面体与四面体混用、不协调接触面或退化单元时抛出 `ValueError`。
4. **受控生成与资源释放（`generate_mesh(filename, device_dict, output_path)`）**：先按 `geometry_keys` 投影参数并在调用生成器前经 `validator.validate_gmsh_groups` 核对 `mesh.gmsh_mesh.region`/`contact` 与 `gmsh_name` 声明（缺失即抛出写明完整键名的 `ValueError`），再调生成器把网格写到 `output_path`（不写当前工作目录或包目录），随后调用 `validate_msh` 校验。生成与校验都以 `gmsh.initialize(readConfigFiles=False)` 启动 Gmsh，不读用户的 `~/.gmsh-options`、`~/.gmshrc`，同样的输入在任何账号下得到同样的网格。同一进程里 Gmsh 已经启动（`gmsh.isInitialized()` 为真）时，生成与校验都在启动前抛出 `RuntimeError`：已启动的 Gmsh 沿用它启动时读到的选项，按同一 `M` 会得出另一份网格；也不结束调用方的 Gmsh 会话。
5. **发布前结构与物理组校验（`validator.py` 中的 `validate_msh(msh_path, gmsh_mesh, dimension)`）**：先核对 `mesh.gmsh_mesh.region`、`mesh.gmsh_mesh.contact` 为非空列表且每项有 `gmsh_name`，缺失时抛出 `ValueError` 写明完整键名（如 `mesh.gmsh_mesh.contact` 或 `mesh.gmsh_mesh.contact[0].gmsh_name`）；再读文件头，不是 MSH 2.2 时抛出 `ValueError`；Gmsh 读不了该文件时抛出 `ValueError`，写明文件路径与 Gmsh 给出的原因；读回 `.msh` 后逐项核验：（a）节点集合非空且坐标全部有限（无 `NaN` 或 `Inf`）；（b）单元集合非空且无退化单元（线段长度、三角形面积、四面体体积严格大于零）；（c）`mesh.gmsh_mesh.region` 与 `mesh.gmsh_mesh.contact` 声明的每个物理组（`gmsh_name`）均存在于网格中，单元非空且拓扑维数与求解维度及角色一致（二维中 `region` 维数为 `2`、`contact` 维数为 `1`；三维中 `region` 维数为 `3`、`contact` 维数为 `2`）。任一项不通过即抛出 `ValueError` 并阻止发布。通过后 `generate_mesh` 返回校验与性能摘要（`nodes`、`elements`、`physical_groups`、`gmsh_version`、`elapsed_s`），`mesh_fingerprint_inputs` 返回供计算指纹与写入缓存 `node.json` 的输入字典，详见 [`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。

### 分区域求解

网格里有几个区域就解几个区域，每个区域按自己的 `material` 处理，求解器不挑出其中一个。

1. **区域的类别**：`material` 为 `"Silicon"`、`"SiliconCarbide"`、`"Diamond"` 的是半导体区域；`"air"`、`"SiO2"`、`"Oxide"` 的是绝缘区域。`"gas"` 不是网格里写的材料：它是求权重场时代码给半导体区域换上的电介质替身（第 8 条），器件文件的网格不写它。别的材料名在建网格后抛出 `ValueError`，写明器件名、区域名和材料名。
2. **参数**：`create_parameter` 对每个区域各调用一次，按该区域的材料写常数。
3. **掺杂**：`doping` 的表达式是坐标的函数，建在每个半导体区域上；绝缘区域没有掺杂。
4. **方程**：半导体区域解电势、电子、空穴，即式 (1)–(6)，辐照项、雪崩项、缺陷参数各区域各建一份；绝缘区域只解电势，$\nabla\cdot(\varepsilon\nabla\psi) = 0$。
5. **界面**：两个区域相接处由网格的 `interface` 列表（内置网格）或物理组（Gmsh 网格）给出。每个界面上电势连续、电位移法向分量连续。半导体与绝缘区域的界面上载流子没有通量；两个半导体区域的界面上电子、空穴浓度连续（同一种材料）。两种不同半导体之间的界面本页不处理，建方程时抛出 `ValueError`。
6. **电极**：电极属于它的 `region` 键所写的区域。半导体区域上的电极按接触类型（欧姆、肖特基）设电势和载流子；绝缘区域上的电极只设电势 $\psi = V$。
7. **不与任何东西相连的绝缘区域**：既没有界面也没有电极的绝缘区域，电势没有定解，建方程时抛出 `ValueError`，写明区域名。
8. **权重场**：半导体区域的材料换成 `"gas"`，只解电势，介电常数取原来那种半导体的值；`"SiO2"`、`"Oxide"` 区域也解电势，介电常数 `3.9`；界面条件同第 5 条；电极一律设 $\psi_w$ 为 $1$ 或 $0$。氧化层与半导体、氧化层之间的界面取自 `mesh.2D_mesh.interface`（每项 `name`、`region0`、`region1`），`name`、`region0`、`region1` 须为非空字符串，每项还可写 `xl`/`xh`/`yl`/`yh`/`bloat`（cm，有限数值，布尔值不算），缺字段、字段类型不符或数值非有限时在注册任何 DEVSIM 网格前抛出 `ValueError`，写明条目下标、字段名与原值。建网格时按 DEVSIM 最终网格核对：（1）最终网格上共边的每对求解区域，其同一对区域的全部界面声明（每轴两端按大小排列后各向外放宽 `bloat`，缺省 `1e-10`；负 `bloat` 使某轴收缩为空的声明不覆盖任何边）须连续覆盖每条共边，相接的两段声明可拼成一条，其他区域对的界面不能顶替；未覆盖或只部分覆盖时写明区域对与首段未覆盖共边的端点坐标。（2）共边端点处各求解区域须经 DEVSIM 实际建立的界面节点对（读自界面方程 `coordinate_index@r0`）连成一体；只有两个求解区域相交的端点不在任何实际界面上时（DEVSIM 对同名声明只建第一条，且只收放宽后范围内的节点），抛出 `ValueError`，写明坐标与这两个区域，请为每条声明取不同名称并让其中一条覆盖该点；DEVSIM 在三个求解区域相交的节点只把它放进一个界面，第三个区域在该点电势不连续且无法补救，因此三个求解区域交于一点时抛出 `ValueError`，写明坐标与未连通的区域，请把同一介电常数、在该处相接的氧化层合成一个区域，或避免三个求解区域交于一个节点。（3）按各氧化层区域的实际网格边分块，经实际界面节点对连通后，每一块都须连到主半导体，否则写明区域名与该块一个坐标（被空气隔开的悬浮块同样拒绝）。接口写了网格里没有的区域名时写明接口名与未知区域名；参与求解的区域（半导体与氧化层，不含 `"air"`；连接求解区域的界面两端都是这类区域）被后声明的区域（如空气槽）整片盖住、在最终网格中消失时，无论其上是否还有电极，抛出 `ValueError`，写明消失的区域名及声明了它的界面名，请缩小或移开遮挡区域，或把消失的区域连同其界面一起删去。自 `create_2d_mesh` 成功起，界面注册、网格定型、器件创建与上述核对任一失败，只删本次建出的 DEVSIM 网格与器件，此前已有的同名器件保留，修正输入后可用同名网格重试。落在求解区域交界面上的内部电极（其节点同时属于两个求解区域）抛出 `ValueError`，写明电极名与两个区域：内置权重场路径只从电极登记的那一侧读取电荷，无法对两面分别积分，只支持外表面单侧电极。氧化层目前只在内置二维网格里支持；网格含氧化层区域时请求单单元拼接（第 5 条）抛出 `ValueError`，写明氧化层区域名，不丢弃氧化层去求均匀介质的电容；条形器件的正面各层写在 `cross_section` 里，由[网格](#网格)第 5 步接入。`"air"` 区域里不解电势，见本节末。
9. **存盘与读取**：存盘遍历所有区域；未耗尽层、导电节点只在半导体区域里找。全局参数里不写 `Permittivity`：它是各区域自己的值，旧存点的文件里有全局值时读回也跳过。读回 `<V>V.devsim` 后照同名的 `<V>V.parameters.json` 把参数设回去。

只有一个半导体区域、没有别的区域的网格，结果与此前逐点相同。内置网格的 `"air"` 区域只用来放电极，里面不解电势（见式 (17) 后的说明），经器件表面以外空气的电力线没有计入；现有的带 `"air"` 的网格不必补 `interface`。正面各层与空气写在 `cross_section` 里的条形器件，权重场在它们里面也求解；直流场在硅里求解，硅表面的法向电位移为零。

`Su2020-Diamond` 的本征 2D 截面在金刚石两面各留 300 µm 绝缘自由边。网格里的 `air` 区域用于建立接触，未声明介质接口。截面的电容单位为 F/cm，乘电极宽度 0.4 cm 得器件估算值。按 16 mm² 电极面积与 300 µm 厚度计算，1D 平行板参考值为 2.692 pF。计算结果包含截面内边缘场，方形电极的其余边缘和角部需要三维模型。

### 偏压扫描与收敛

`solver_section.main` 求电场时按以下顺序执行：

1. **包装器件**：`Reading(Detector(...))` 记下求解期间读取的属性、键与网格文件哈希。器件文件有 `frequency` 时覆盖小信号频率；`area_factor` 缺省 `1.0`；器件文件 `"field"` 段的 `solver`（求解器设置）也在这里读，使它进入节点号。转交另一求解器的器件见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支)。
2. **建网格与常数**：见上节；`create_parameter` 写入温度与材料常数、可选 `parameter`。仅半导体区域建立节点模型 `U_const`。绝缘区和权重场的 `gas` 区没有体产生项或缺陷表。场输入按材料记录解析后的 `G_const`，省略与显式零共用同一场节点。
3. **缺陷与雪崩**：有 `defect` 块且不求权重场时启用缺陷项；注量取 `field.irradiation_flux`，为 `null` 时取 `defect.irradiation_flux`。`has_avalanche` 为真时建雪崩项，模型取 `Detector.avalanche_model`（器件文件不写时为材料缺省模型）。
4. **电路**：在 `bias.electrode` 上接电压源 `V1`（初始直流 `0`，交流幅值 `ac.real`、`ac.imaginary`）。IV 扫描保持电源直流值为 `0`，器件偏压由同名的器件级参数设置。CV 扫描在每个曲线点的直流和电流平衡通过后，将电源设置到该偏压再求小信号电容。
5. **初值**（`loop_section.initial_solver`）：先只解泊松方程（硅与碳化硅的载流子取本征分布 $n=n_ie^{\psi/V_T}$、$p=n_i^2/n$），再以本征浓度为初值（金刚石除外，其初值按上文取 $\max(\pm N_{\text{net}},n_f)$）建立式 (1)–(6) 并在 0 V 求直流解，最后删去本征载流子模型。若有正注量 $\Phi$ 或有缺陷的本底浓度 $N_{0,i}>0$，第一次漂移扩散求解将所有陷阱浓度设为零，然后逐步增加至目标浓度。只有注量项时，参数 `N_t_irr_<缺陷>` 仍按 $g_i\Phi_k$ 随注量增加。有本底缺陷时，从 $s=0$ 增至 $s=1$，各缺陷共用同一个比例，浓度为 $s(N_{0,i}+g_i\Phi)$。`initial_solver` 的 Python 参数 `custom_defect` 使用与 `CreateIrradiation` 相同的缺陷列表。每一步用前一次收敛解和 `initial` 的容差求解。第一步长为目标值乘以 `flux_step.initial`。一步收敛后，下一步长乘以 `flux_step.increase_factor`，最后一步截到目标值。一步报 `Convergence failure` 时，恢复前一次收敛解及其陷阱浓度，再用 `flux_step.decrease_factor` 缩小步长重试。一步的试探值不超过已达值时，或失败后的重试值舍入后不严格落在已达值与失败值之间时，抛出写明这些值的 `RuntimeError`。步长小于目标值的 $10^{-7}$ 时抛出 `RuntimeError`，写明器件名和最后收敛的注量或浓度比例。泊松和第一次漂移扩散求解失败时直接报错。延拓中其他 DEVSIM 错误恢复前一次收敛状态后直接报错。错误包含器件名与 DEVSIM 原文，提示检查掺杂和网格。这些错误均不写入 `last_solvable.dd`。
6. **零偏压**：在 $0\ \text{V}$ 求解并存盘，写 `0.0V.dd`、`0.0V.devsim`、`0.0V.parameters.json`（与其他偏压同用浮点格式，`saved_point.capacitance` 按此读 0 V），在 `node.json` 的 `solved.potential` 记 `0.0`。这一步也不重试：直流求解或电流检查中 DEVSIM 报错，或电流不平衡（第 9 步）时，先在场节点目录写出出错时的状态 `last_solvable.dd`，再改抛 `RuntimeError`，写明器件名、“0 V 求解”和 DEVSIM 的原话或不平衡的各接触电流。
7. **目标与停点**：目标偏压 $V_g$ 取 `field.voltage`，为 `null` 时取 `bias.voltage`。一个场节点对应一个目标偏压；节点里存的中间偏压文件是升压到 $V_g$ 途中的存盘点。存盘点为 $\pm k\Delta_s$（$k = 1, \dots, \lfloor |V_g|/\Delta_s\rfloor$，$\Delta_s$ = `saved_voltage_interval`），末点不足 $|V_g|$ 时补上 $V_g$；曲线点同样按 `curve_voltage_interval` 生成。正负号随 $V_g$。间隔为 `0` 时抛出 `ValueError`。
8. **步进**：初始步长 $\Delta$ = `voltage_step.initial`；求解前（`_legacy_solver_parameters`）由 `loop_section.step_settings` 检查 `voltage_step` 与 `flux_step` 各自的 `initial` 为有限正数、`increase_factor` 为大于 1 的有限数、`decrease_factor` 严格在 0 与 1 之间，否则抛出写明键路径的 `ValueError`；值不是实数（含布尔值，以及 `"1.0"`、`"2"` 这类 `float` 能解析的字符串或字节串）、或 `float` 转换出错或溢出时同样抛出写明键路径的 `ValueError`，位数超过 Python 整数转字符串上限的整数只报键路径与类型名；`raise_fluence` 入口同样检查；若设置了 `voltage_step.maximum`，则将步长绝对值限制在该值以内。步长符号随 $V_g$。每步试探 $V_t = V_c + \Delta$；若 $|V_t|$ 超过最近的停点（$V_g$、下一个存盘点、下一个曲线点中绝对值最小者），把 $V_t$ 截到该停点。$V_t = V_c \ne V_g$（这一步没有向 $V_g$ 前进）时抛出 `RuntimeError`；$V_g = 0$ 合法：第 6 步的解即为目标，不进入步进循环，0 V 只解一次。
9. **单步求解**（`loop_solver`）：初值取上一个解，电子、空穴浓度不低于最小正规浮点数；已有两个解时电势按两点线性外推到 $V_t$。设偏压后用 `voltage_step` 的容差直流求解。

   求电场时，直流求解收敛后再做一次牛顿迭代（`solve_uncut`），因为 DEVSIM 报收敛时方程未必满足。RASER 为电子、空穴连续性方程选了 `variable_update="positive"`：某次迭代要把浓度变成负数时，DEVSIM 把浓度改成原值的千分之一。DEVSIM 又只看每次迭代的变化量来判断收敛，相对变化的分母是浓度加 $10^{-10}\ \text{cm}^{-3}$，浓度已经很小时，继续变小就算没有变化。偏压越过雪崩击穿后，每次迭代都要求负浓度，浓度一路降到接近零，DEVSIM 就报收敛，而连续性方程并没有满足。电子方程和空穴方程各自的残差之和大小几乎相同、符号相反，在总电流里相消，只查电流往往看不出来。

   这次迭代改用 `variable_update="default"`，允许浓度变负，做完改回；容差与 `voltage_step` 相同，但只迭代一次，不受 `maximum_iterations` 影响。变化小于容差时，保留迭代后的解，其中低于最小正规浮点数的浓度（负值在默认容差下不超过约 $10^{-14}\ \text{cm}^{-3}$）在 DEVSIM 内抬到该数，其余浓度的精度不变。否则DEVSIM 报 `"Convergence failure"` 并恢复迭代前的解，所以 `last_solvable.dd` 里是这个偏压上 DEVSIM 报了收敛、但没通过的那个解；这个偏压按第 11 步处理，0 V 按第 6 步处理。初值求解（第 5 步）和权重场求解都不做这次迭代。

   浓度太低时，这次迭代也查不出来：上面的分母里有 $10^{-10}\ \text{cm}^{-3}$，容差为 $10^{-4}$ 时，量级不到 $10^{-14}\ \text{cm}^{-3}$ 的变化仍算没有变化。用一维薄结越过击穿实测，300 K 的 4H-SiC 和 150 K 的硅能查出，100 K 和 80 K 的硅查不出。所以在这样的低温下扫到高压没有报错，不能说明器件没有击穿。

   然后检查电流：带电子和空穴连续性方程的各接触电流 $I_c = I_{n,c} + I_{p,c}$（DEVSIM 原始值，未乘 `area_factor`）须满足 $\left|\sum_c I_c\right| \le 10^{-4}\cdot\tfrac12\sum_c |I_c| + B_d$，其中 $B_d$ 为对应网格维数的电流平衡下限。任一接触电流、电流和或绝对值之和的一半为非有限值时也拒绝这个偏压。

   启用雪崩时，直流失败按第 11 步缩步，以保持原有的直流求解路径。其余偏压扫描中的直流求解若报 `"Convergence failure"`，先回到上一个收敛偏压，用该解初始化 DEVSIM 的载流子时间历史。然后在同一试探偏压 $V_t$ 用 BDF1 演化载流子，时间步依次为 $10^{-13}, 10^{-11}, 10^{-9}, 10^{-7}, 10^{-5}, 10^{-3}$ s，电势在演化期间采用完整的牛顿更新。恢复对数阻尼后，以演化结果为初值再次求解直流。保存曲线点和场文件仍要求直流收敛且电流平衡。重试期间沿用电压源的设置。伪瞬态报 DEVSIM 错误时，按原来的直流收敛失败缩步。伪瞬态成功后若直流求解出错，按第 11 步处理。重解的直流收敛后同样再做一次上述迭代。无论在哪次直流求解之后，这次迭代没通过都不走伪瞬态，直接按第 11 步处理。
10. **成功**（收敛且电流平衡）：$\Delta \leftarrow \Delta \times$ `increase_factor`，绝对值仍受 `voltage_step.maximum` 限制。$V_t$ 是曲线点时记录电压、电流 $I = (I_n + I_p)\times$ `area_factor`（A），以及下节的电容。$|I|$ 达到 `current_limit` 时，$V_t$ 不是曲线点也记录。$V_t$ 是存盘点或 $V_g$ 时存盘，写 `<V_t>V.dd`、`<V_t>V.devsim`、`<V_t>V.parameters.json`，记入 `solved.potential`；到达 $V_g$ 即结束。

    未到 $V_g$ 而 $|I|\ge$ `current_limit` 时也结束扫描，和测量时源表的限流一样，不算出错：照第 12 步写出曲线，在 `node.json` 的 `stopped` 记停下的偏压、电流和上限，$V_g$ 处没有场。每个收敛的偏压都比较，不只是曲线点；正向和反向都管。0 V 处已达上限时不升压。比较的电流是 `iv.csv` 里的值，须是整个器件的电流：1D、2D 器件文件没有 `area_factor` 时，`iv.csv` 是每 $\text{cm}^2$、每 $\text{cm}$ 的电流，不设上限，`current_limit` 写了数值则抛出 `ValueError`。共用中心截面的条形器件按截面的电流比较，即 $1\ \text{cm}$ 条长。步长可达 `curve_voltage_interval`，击穿处电流一步能涨几个数量级，停下时的电流可以比上限大很多；要停得更准，把 `voltage_step.maximum` 设小。
11. **失败**：单步的直流求解或电流检查出任何 DEVSIM 错误，或电流不平衡时，先写 `last_solvable.dd`，这一步的电压、电流和解都不记。报错信息含 `"Convergence failure"` 或 `"negative or zero value before update"`，或电流不平衡时，令 $\Delta \leftarrow (V_t - V_c)\times$ `decrease_factor` 后重试，$V_c + \Delta$ 舍入后不严格落在 $V_c$ 与失败的 $V_t$ 之间时抛出写明两端值的 `RuntimeError`；其他 DEVSIM 错误原样抛出。CV 模式的交流求解失败不在此列：不写 `last_solvable.dd`，不缩步，直接抛 `RuntimeError`。$|\Delta| < 10^{-7}\ \text{V}$ 时停止，把已解出的曲线点照第 12 步写出并报错：最后一次失败是电流不平衡的，抛出 `RuntimeError`，写明器件名、偏压、各接触电流、它们的和与容许值，指向 `last_solvable.dd`；否则抛出以 `Step size too small (less than 1e-7). Exiting loop.` 开头的 `RuntimeError`。两种报错都写明曲线的最后一个偏压和 `iv.csv` 的位置，曲线写不出时写明原因；这时场节点还是 `.part` 目录，下次求解同一个场时会删掉，要留曲线须先拷走。
12. **收尾**：在 `node.json` 写 `read`，写 `iv.csv` 和 `contact_currents.json`，画 IV 曲线；CV 模式写 `cv.csv`，画 CV 与 $1/C^2$ 曲线。

### 建器件与求解两段

`solver_section.main` 分成建器件和求解两段；场节点的节点号由 `read_of` 的结果算出（见 [`stages/field`](../stages/field.md)），`read_of` 只做建器件那一段，导入 TCAD 场时连器件也不建。

1. **建器件**（`solver_section.build(kwargs)`）：做“偏压扫描与收敛”的第 1–4 步，不含第 5 步的初值求解，返回建好的器件（`Reading` 包着的 `Detector`、求解参数、DEVSIM 里的器件名）。这一段读完求解要从器件取的全部属性、键和网格文件，包括后面才用到的 `bias.voltage`、缺陷模型、迁移率模型和雪崩模型；求权重场时还包括 `read_out_contact`、`resistive_layer`、`p_x`、`l_z`、`read_ele_num`。DEVSIM 求解不读实验自带的场设置：`kwargs["own"]` 非空时，建器件前抛出 `ValueError`，写明器件名和这些设置的键名。
2. **只取读到的内容**（`solver_section.read_of(kwargs)`）：收和 `main` 相同的 `kwargs`，先按求电场、再按求权重场各建一次器件（没有权重场的器件只建电场那一次，见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支)；其余器件建权重场时出的错照常抛出），返回 `{"read": ..., "axes": [...]}`：`read` 是这几次建器件读到的内容之并，格式同 `node.json` 的 `read`；`axes` 同 `mesh_axes`。返回值只含数、字符串、`null`、列表和字典，可直接写成 json。它不写任何文件、不建目录、不求解。导入 TCAD 场时（`kwargs` 的 `input` 给出 TCAD 文件）不建器件，返回 `tcad.read_of` 读到的内容。
3. **求解**（`solver_section.main(kwargs)`）：先 `build`，再做第 5 步起的各步。求解结束时把 `Reading` 记下的内容与本次 `build` 结束时的比一遍；多出任何一项就抛出 `RuntimeError`，写明器件名和多读的属性或键：节点号按 `read_of` 读到的内容算，而 `read_of` 只跑 `build`，`build` 之后才读的内容不在节点号里。
4. **补做子任务不改 `read`**：`read_of` 覆盖整套求解，所以在同一个节点上补做 IV 扫描、单点电容、权重场，`read` 都是同一份。

### 小信号电容

1. **扫描中的 CV**：CV 模式（`field` 段未单独打开 IV 扫描、单点电容或权重场子任务时的整套求解）在每个曲线点先 `circuit_alter` 到该偏压，再做频率 $f$ 的交流小信号求解（只是一次线性求解，失败时抛出 `RuntimeError` 结束扫描，不缩步重试）：
   $$C = \frac{10^{12}}{2\pi f}\,\operatorname{Im}\frac{-I_{V1}}{V_{\text{ac}}}\times\texttt{area\_factor}$$

   其中 $I_{V1}$ 为偏压电路节点 `V1` 上的交流小信号电流，复数（1D 为 $\text{A/cm}^2$，2D 为 $\text{A/cm}$，3D 为 A）；$V_{\text{ac}} =$ `ac.real` $+\,j\,$`ac.imaginary` 为复数交流激励（V）；$f$ 为频率（Hz）。$f$ 不是有限正数、或 $V_{\text{ac}}$ 不是有限的非零值时，在初值求解之前抛出 `ValueError`（`small_signal.settings`）。交流求解给出的电流算不出有限的电容时抛出 `RuntimeError`（`small_signal.capacitance`，单点电容同）。
   给出 `area_factor` 时，CV 记录比电容乘以该因子，纵轴用 pF 和 pF⁻²。省略该键时，1D 和 2D 记录比电容，单位分别为 pF/cm² 和 pF/cm，平方倒数的单位分别为 cm⁴/pF² 和 cm²/pF²；3D 仍用 pF 与 pF⁻²。结果画进 CV 图；`cv.json` 由下一步的单点电容写出。
2. **单点电容**（`saved_point.capacitance`，单点电容子任务）：读 `<V>V.devsim`（文件名用浮点格式，如 `200.0V.devsim`；不存在时抛出 `FileNotFoundError`，列出已有文件）；频率与激励照上一步检查，在读回存点之前。`.devsim` 只存网格、模型和解，不存参数，所以存盘时把 DEVSIM 里当时的全部参数另写进 `<V>V.parameters.json`：全局参数、器件参数、各区域参数三组，值是数、字符串或布尔的都写，别的类型（回调之类）不写。读回时先设全局参数，载入器件，再设器件参数和各区域参数，然后把各区域的电子、空穴浓度截到不低于最小正规浮点数（约 $2.2\times10^{-308}\ \text{cm}^{-3}$），与升压时每一步初值的做法相同（第 9 步）：存点里低到下溢的浓度读回为 $0$，DEVSIM 不接受从 $0$ 开始的求解；截断只改动低于这个值的浓度，比器件里起作用的载流子浓度小数百个数量级；`<V>V.parameters.json` 不存在时抛出 `FileNotFoundError`，写明这个存点要重解。直流重解前，读回过程为各 HPTM 区域恢复 DEVSIM 的自定义组装回调，使陷阱电荷与复合项继续参与直流和交流求解。然后偏压电极置 $V$、其余置 $0$，用 `voltage_step` 的容差直流求解，按第 9 步再做一次迭代并检查电流平衡，都通过后再做交流求解，按上式（不乘 `area_factor`）得比电容：1D 为 $\text{pF/cm}^2$，2D 为 $\text{pF/cm}$，3D 为 pF。直流求解或再做的那次迭代不收敛时原样抛出 DEVSIM 的错误，电流不平衡时抛出 `Unbalanced`。只有存盘点（$0\ \text{V}$、`saved_voltage_interval` 的倍数与目标偏压）有 `.devsim` 文件。

### 权重场求解

1. **前提**：`Conductive_<V_g>V.pkl` 不存在时抛出 `FileNotFoundError`，提示先求该偏压的场。
2. **电极**：读出电极取 `read_out_contact` 的 `name`，每个电极接一个电压源。
3. **行单元数**：`read_out_contact` 只有一项且 `read_ele_num > 1` 时，$s$ 取式 (16)。 器件有 `resistive_layer` 时 $s = 0$，读出电极只取 `resistive_layer.contact` 一个。
4. **逐个电极**：只解泊松方程（半导体区域材料 `"gas"`，氧化层区域同时解）；`take_conductors_into_electrodes` 读 `Conductive_<V_g>V.pkl`，半导体区域的每个节点按最近邻匹配到文件中的点（拼接行先把横向坐标对单元宽度取模），距离超过 $10^{-9}$ 倍网格跨度的节点视为不在网格上，抛出 `ValueError`；然后沿两端都导电的网格边把导电节点连成片，一片里有两个电极的接触节点时抛出 `ValueError`，写明这两个电极、偏压 $V_g$、该片的节点数与坐标范围：这片导电区把两个电极连成一块导体，式 (17) 的互容会被放大约 `CONDUCTOR_PERMITTIVITY` 倍；最后按式 (15) 改写 `PotentialEdgeFlux` 与 `contactcharge_edge`，读出电极置 $1\ \text{V}$ 求解，它有单独的 `<电极>_metal` 时两者同置 $1\ \text{V}$。
5. **行端检查**（$s > 0$）：取两端各一个单元内 $|\phi_w|$ 的最大值 $r$，按式 (17) 求互容，`neighbours_coupled` 从 `neighbour1` 起数满足 $C_{\text{neighbour}k} \ge$ `crosstalk_tolerance` $\times\sum_j C_j$ 的连续个数 $c$，遇到第一个没有存的 `neighbour<k>` 即停；互容之和不是有限正数时抛出 `ValueError`。`crosstalk_tolerance` 只在要按 $s > 0$ 扩展的行上读取：此时 `build` 要求它为有限正数（与步长设置同样由 `loop_section.number` 转换，布尔值与 `float` 转不了的值也拒绝，错误写明键路径），否则抛出 `ValueError`；其余器件（如 $s = 0$ 的权重场）不读它，给 `null` 也不影响建模。若 $r >$ `weighting_tolerance` 或 $c = s$：令 $s' = \lceil 1.5\,s\rceil$；$s' > 2s_0$ 时抛出 `ValueError`（行上权重势不衰减，通常是接触读出电极的导电区所致）；否则清空 DEVSIM（保留 `direct_solver`、`solver_callback`）后以 $s'$ 从头重解。
6. **金属单独的解**：有 `<电极>_metal` 时，权重势存好以后只留金属在 $1\ \text{V}$ 再解一次，按式 (17a) 取电容。这个方程是线性的，更新步不加阻尼。
7. **存盘**：权重势存为 `weightingfield/<contact>/Potential_<V_g>V.pkl`，对于带有截面的条形器件，网格和电极坐标只保留硅内及硅表面的节点。即使 $s=0$，`to` 和 `total` 也只统计本条以外的电极，金属与本条注入区之间的耦合电容单独记录。程序同时生成 `weightingfield/weightingfield.dat`。按式 (17) 写 `Capacitance_<V_g>V.json`，先写成 `Capacitance_<V_g>V.json.part`、写完才改名；全部读出电极写完后在 `solved.weighting` 记 $V_g$。节点里已有的文件不改：`Potential_<V_g>V.pkl` 与 `Capacitance_<V_g>V.json` 都在的电极不做第 4、5 步，只缺一个的电极求解后只写所缺的那个，只缺 `Capacitance_<V_g>V.json` 时也不写 `weightingfield.dat`；第 5 步以 $s'$ 重解时各电极的这两个文件都重写。求解权重场的网格写在 `weightingfield/<det_name>.dat`，每次建网格都重写，只补所缺文件时也是。

### 存盘

`save_milestone` 按维数与是否权重场分派，按材料名不区分大小写地跳过 `Aluminum` 或 `air` 的区域（TCAD 导入还跳过 `Tungsten` 以及不含 `DopingConcentration` 的非半导体区域），`Air`、`air` 等拼写都不会混入半导体区域列表。过滤后一个区域都不剩时抛出 `ValueError`，写明维数与"没有可存的半导体区域"，不把空拼接交给 `np.concatenate`：

1. **节点量**：逐区域收集坐标与 `Potential`、`NetDoping`、`Electrons`、`Holes`；DEVSIM 场另收集 `TrappingRate_n`、`TrappingRate_p` 并计算 `Conductive`（式 18）；TCAD 场仅在导入阶段按显式规则取得俘获率时才收集 `TrappingRate_n`、`TrappingRate_p`，不读取 `SpaceCharge` 或复合率字段。3D 的电势文件里，材料相同的区域在共享点各存的一份合为一行，单元的节点编号随之改写，同一点各份电势的最大值与最小值相差超过 $10^{-9}\max(1\ \text{V},\max|\psi|)$ 时抛出 `ValueError`，与区域顺序无关；材料不同的区域（如硅与氧化层）不合，其余量仍逐区域各存一份。1D 跨多个区域拼接后按 `x` 升序（`argsort(kind="stable")`）重排全部节点量（电势、掺杂、载流子、俘获率、导电标志），电场同样按 `x`（DEVSIM 为边中点 `x_mid`）排序，避免按区域顺序连线时折返。
2. **未耗尽体区**（DEVSIM 场，1D、2D、3D；坐标轴含 `z` 的 TCAD 导入场见“TCAD 场的导入”第 5 步）：按式 (19a) 求 $W_{\text{und}}$ 与比电阻 $r$，写 `<V>V.undepleted.json`，比电容为 $10^{12}\varepsilon/W_{\text{und}}$（$\text{pF/cm}^2$），全耗尽时为 `null`；文件以 `allow_nan=False` 序列化，先写成 `<文件名>.part`、写完才改名，序列化出错时原文件不变；记入 `solved.undepleted`。一维另由 `conductive.undepleted_intervals` 给出未耗尽体区的深度区间，交给电场图。
3. **写 pickle**：每个量一个文件；`NetDoping` 只在 $V = 0$ 或 TCAD 场时写；TCAD 场未取得俘获率时不写 `TrappingRate_n_<V>V.pkl` 与 `TrappingRate_p_<V>V.pkl`。`is_flip` 为真时 2D 的两坐标互换、3D 的坐标列序反转（`points[:, ::-1]`，与 `tcad.py` 写 `Conductive` 和权重势时的翻转一致），绘图与权重势用同一翻转。
4. **从已保存的数据绘图**：电势、电子与空穴俘获率（无缺陷或无俘获率时不画）、电场。1D 的电场：DEVSIM 场取网格边中点的边电场，TCAD 场仅在半导体体区域取 `ElectricField_0`（或标量 `ElectricField`，缺失时抛出 `ValueError`）。2D、3D 的电场画场强 $|\mathbf{E}| = |\nabla\psi|$：在每个网格单元（三角形、四面体）上按节点电势的线性插值求梯度，再按单元面积（体积）加权平均到节点，DEVSIM 场与 TCAD 场相同；权重场同样画 $|\nabla\phi_w|$。

### 读取：场节点里的资产

1. **场节点**：偏压、辐照注量、场模式与 `read` 记下的器件及网格部分（求解期间读到的器件属性、器件文件的键及其值如 `doping`、`bias`、`defect`、`mesh`，以及通过 `Detector.file` 读取的网格文件哈希；规划中的由 `field` 段单独选配多套网格的输入尚未实现）都是场节点的输入，节点号由它们的指纹给出（见 [../stages/field.md](../stages/field.md)）；对 Gmsh 场节点，输入另纳入网格身份（生成的记 `(generated, M, D)`，外部文件记 `(external, D)`，其中 `D` 按稳定逻辑名记在 `inputs.read.files` 中），没有这项网格身份的旧 Gmsh 场节点不复用，非 Gmsh 场节点不看这一项；改了其中任何一项就得到新节点。本包从给定的场节点目录 `field/nodes/<节点号>/` 读取。
2. **资产检查**：`solved.potential` 或 `solved.weighting` 中没有该偏压时抛出 `FileNotFoundError`。
3. **俘获记录的校验**：`node.json` 的 `trapping` 若是按偏压记录的表 `{"by_bias": {"<偏压>": {"available": bool, "source": "tdr"|"lifetime"|"none"}}}`，按偏压写成文件名的标签取对应项：`voltage_label(float(key))` 与 `voltage_label(偏压)` 相同即命中，与 `field_pickle_path` 的文件名口径一致，因此 `"57"`、`"57.0"` 与 `57` 命中同一条记录，`-100.12345678901234` 也命中文件名保留的 `"-100.123456789"`。记录缺省（`trapping` 键不存在，旧节点或未导入俘获率之前的格式）时按有俘获率处理；`trapping` 键存在但值为 `null` 不是缺省，立即抛 `ValueError`。偏压键必须能转成有限浮点数（拒绝 `"nan"`、`"inf"`、`"-inf"`），且不同键不得拥有同一个 `voltage_label`（如同时出现 `"57"` 与 `"57.0"`，或 `"-100.12345678901234"` 与 `"-100.123456789"`）。表结构不对、`available` 不是严格布尔（`0`、`"false"` 都不行）、或 `source` 与 `available` 不配套时立即抛出 `ValueError` 并写明 `node.json` 路径；JSON 损坏、顶层不是对象，或任意层级出现重复的 JSON 键（同一对象把同一个键写两次，标准 `json` 会静默采用后一条）同样抛 `ValueError` 并写明路径，绝不采用后一条。某偏压记为 `available=false` 但磁盘上仍有该偏压的 `TrappingRate_n/p_<V>V.pkl` 时抛 `ValueError`，绝不静默忽略；记为可用或未记录时仍要求两份 `.pkl` 存在，缺失抛 `FileNotFoundError`。
4. **电容与未耗尽层**：`solved_capacitance` 返回 `specific_capacitance_pF × area_factor × 1e-12`（F），命令行流程不调用，留作库函数供脚本与测试直接使用；`solved_undepleted` 返回 $(r/A,\ c\cdot A\cdot10^{-12})$（$\Omega$、F），$A$ 见式 (19)，未耗尽宽度为 `0` 时返回 `None`；对应偏压未登记、或已登记但文件缺失时都抛出 `FileNotFoundError`，给出同一组补救：在器件文件里成对给出 `undepleted_resistance_ohm` 与 `undepleted_capacitance_pF`，或在新节点重新做场——原节点已登记该偏压的电势时，执行原命令不会重新生成未耗尽层（全部请求的子任务都已完成时提示 `already solved`；TCAD 节点须沿用原导入参数），需先把本节点目录移到 `field/nodes/` 之外保留（仅在原处改名仍可能匹配旧节点），再对 DEVSIM 场运行 `raser field <det_name> -bias <V>`，对 TCAD 场从原 TDR 文件重新导入（写未耗尽体区之前做的场没有它）。
5. **电路取值**（`field_circuit`）：
   - 条形行（只列一个读出电极、`read_ele_num > 1`、无 `resistive_layer`）读这个电极的 `Capacitance_<V>V.json`，文件不存在时抛出 `FileNotFoundError`，文件里没有 `neighbours_coupled`（TCAD 导入的场不拼行，不存条间互容）时抛出 `ValueError`。
   - 有 `resistive_layer` 的器件读 `resistive_layer.contact` 的 `Capacitance_<V>V.json`，取这一个值。
   - 其余器件读列出的每个读出电极的 `Capacitance_<V>V.json`；只列一个时，重复排布的各电极都取它。后两类器件缺文件时，`solved.weighting` 有该偏压则抛出 `ValueError`，写明重解或重新导入的命令，否则不取场电容；单位与网格维数不符时抛出 `ValueError`。器件文件写了 `capacitance_pF` 的器件不读这些文件，缺文件也不报错。
   - 坐标轴含 `z` 的器件取未耗尽层：先按 `undepleted_layer_of` 检查器件文件的成对键（只给一个抛出 `ValueError`），成对给出时不读场的未耗尽体区，场缺它也不报错；否则调 `solved_undepleted`。

### 插值与查询

`DevsimField(device_name, voltage, read_out_contact, bounds, field_directory, pitch, electrode_counts)` 构造时：

1. **目录**：用 `field_directory` 给出的场节点目录 `field/nodes/<节点号>/`；`field_directory` 为 `None` 时抛出 `ValueError`，`node.json` 缺失时抛出 `FileNotFoundError`；`axes` 取自其中。
2. **加载**：`NetDoping` 按 `node.json` 显式来源决定偏压（与上文“存盘”第 4 条及下文“输出文件”一致）：CLI 写入的 `inputs.settings.imported` 为非空字符串、或顶层同时含 `read`/`solved` 且 `read.keys`（缺省按空字典处理）不含 `doping`/`field` 时判定为 TCAD 导入场，严格读取当前偏压的 `NetDoping_<V>V.pkl`（缺失即抛 `FileNotFoundError`，不回退到 `0 V`）；`inputs.settings.imported` 为 `null`、或顶层同时含 `read`/`solved` 且 `read.keys` 含 `doping` 或 `field` 时判定为 DEVSIM 场，严格读取 `NetDoping_0V.pkl`；来源字段类型非法、`inputs.settings.imported` 为空字符串或 `inputs.settings.imported` 与顶层 `read`/`solved` 互相矛盾时抛出 `ValueError`；无显式来源记录、或仅含单个有效 `read` 或单个有效 `solved` 且无 CLI 来源记录的旧档与合成夹具，按精确偏压 `NetDoping_<V>V.pkl` → `NetDoping_0V.pkl` 兼容回读（绝不读取其他非零偏压文件）。`Potential`、`Conductive` 与各读出电极的权重势取该偏压的文件。仅当 `node.json` 中该偏压的俘获记录显式给出 `available=false`（不含俘获率的 TCAD 导入场）时允许跳过加载 `TrappingRate_p`、`TrappingRate_n`（对应插值器置 `None`，允许无俘获仿真加载）；其余情况仍要求 `TrappingRate_p`、`TrappingRate_n` 文件存在。必需文件缺失时抛出 `FileNotFoundError`；文件的维数不等于 `axes` 的长度时抛出 `ValueError`；电势在任一活动轴上无正跨度（`low >= high`）时在加载阶段即抛出 `ValueError`。俘获记录的严格校验见上文"读取：场节点里的资产"第 3 条。 每份场文件的节点和值必须非空、有限且逐一对应。每个场量都核对器件给出的网格端点：电势、掺杂与俘获率的网格下端要与器件下端一致；导电标志与权重势建在含非半导体区（如表面氧化层、金属或空气）的整块网格上，下端允许延伸到器件下端之外，但须覆盖器件下端；未折回的轴上，各场量须至少覆盖器件上端（允许延伸到衬底）。折回轴上，电势网格上端由节距规则决定，其余非权重势场量须在 $10^{-12}$ 相对容差内覆盖折回所落的中间单元；重载电势前复检已加载场量对新折回区间的覆盖，校验失败时原对象保持不变；当单个权重势网格用于重复电极时，按电极行的起点和节距核对该轴。未给出或为 `None` 的端点不参与核对。错误包含物理量和文件路径。
3. **插值器**：1D 在排序节点间做线性插值，界外报错。二维单区域 DEVSIM 求解将原生三角形随各场量保存。读取时，电势、掺杂、俘获率、导电标志和权重势各自采用文件中的连接，权重网格可以包含多个节距。电场和线段积分使用直流电势的同一组三角形。单元索引必须为有效整数。无连接数据时，已声明对称的中央截面按每个节距的中线恢复对角线，其他点集在 Delaunay 三角形上以重心坐标取值，标量查询优先从上一次的三角形沿邻边查找，凸包外返回 `NaN`。完整直角网格中，当 Delaunay 剖分未省略近重合顶点且四个节点值共面时，该单元可直接用双线性插值，其他单元仍沿 Delaunay 三角形插值。3D 用 `interpolate_3d`：
   - `axes` 给出点云列和查询坐标的物理轴顺序，必须恰好包含 `x`、`y`、`z` 各一次，否则抛出 `ValueError`。`DevsimField` 对这五种插值场量都传入 `node.json` 的 `axes`。直接调用 `interpolate_3d` 时，`axes` 默认为 `("x", "y", "z")`；
   - 构造时检查坐标形状 $N\times3$、节点数至少为 2、每点一个值、坐标与值都有限。同一坐标的重复记录须给出相同的值。非法数据抛出 `ValueError`。恒值场通过网格检查后仍直接返回常数标量。
   - 当各轴唯一坐标数的乘积等于点数且没有重复点时，节点构成完整笛卡尔积。此时直接填入直角网格，不读取或校验 `elements`，因此连接表中的孔洞或指定对角线不影响三线性插值。
   - 其余网格使用存盘的 `elements`，缺少该键时按原始节点构建一次 Delaunay 四面体剖分。旧文件只能恢复凸包内的剖分，无法还原原网格的孔洞或指定对角线。坐标与连接表相同的量共用单元查找。构造时拒绝非法索引、重复单元、退化四面体或未被单元覆盖的节点。
   - 非规则三维网格的非恒值场在标量查询时先检查全局包围盒，界外报错。查找单元时，优先选择顶点与查询点完全重合的单元并返回节点存储值，其次选择重心坐标均非负的单元，最后才考虑仅在容差内包含该点的单元。同一优先级取编号最小的单元。单元内按四个顶点的重心坐标计算 $U=\sum_i\lambda_i U_i$，电场按同一组重心坐标插值节点恢复场，$\mathbf E=\sum_i\lambda_i\mathbf E_i$（见第 5 步）。包围盒内没有单元覆盖时，有连接表的网格返回 `NaN`，没有连接表的旧点云在凸包外仍返回有限值，取最近节点的存储值。没有单元就没有电场，返回 `NaN`，线段只保留单元内的部分。
   - 在四面体内查找点时，重心坐标最低允许为 $-10^{-10}$。候选单元的包围盒按单元跨度放宽，放宽量与重心坐标容差一致。相邻单元按相同的顶点顺序计算共享面的交点。线段穿面时，两侧都按面方程的零点切分，优先采用重心坐标均非负的区段。沿棱或贴面行进时，若某个重心坐标在单元内的变化量上限不超过 $10^{-10}$，且保留区段的两端都满足重心坐标容差，则该区段也可用于覆盖余下的部分。重叠区段只积分一次，孔洞仍然分隔各段。
   - 完整直角网格上非恒值场的标量查询以三线性插值读取网格，在精确网格节点上直接返回节点值。若场量沿两个轴恒定，则在唯一变化的轴上做等价的一维插值。等距轴直接计算单元索引，非等距轴用二分查找，数组使用 `RegularGridInterpolator`（线性，界外报错）。使用同一组网格轴的场量可以共用最近一次精确坐标的单元索引和轴内比例，各场量仍按自己的节点值计算。
4. **单元折回**（`_in_the_cell`）：电势载入时建出场截面的[放置](device.md#场截面的放置) `placement`，各查询经它把器件坐标换成节点坐标、把电场分量换回器件轴；折回是放置里的周期重复。只列一个读出电极时，对 `bounds` 中给出的非 `z` 轴（`bounds` 任一端为 `None` 时该轴不折回），若器件宽度大于电势网格跨度的 $1 + 10^{-6}$ 倍，把位置折回网格中的一个单元：单元宽为该轴的节距 $p$（`pitch`，`x` 轴为 `p_x`，`y` 轴为 `p_y`），从第一个读出电极的边 $x_{\text{first}} = (l - n\,p)/2$ 起数（$l$ 为该轴的器件宽度 `l_x` 或 `l_y`，$n$ 为该轴的电极数），与 [`core/current`](current.md) 排电极的起点相同：位置 $x$ 折回为 $x_0 + m\,p + \big((x - x_{\text{first}}) \bmod p\big)$，$x_0$ 为网格在该轴的下端，与器件在该轴的下端一致（标准器件从 $0$ 起，即 $x_0 = 0$，由 `_check_mesh_against_device` 核对），$m = \lfloor \operatorname{round}(L/p)/2 \rfloor$ 为中间单元的序号（$L$ 为网格在该轴的跨度，单单元网格 $m = 0$）。电势、掺杂、俘获率、导电标志经折回查询；权重势不折回；要读某个电极的权重势时，[`core/current`](current.md) 给出点的原位置和这个电极的平移量 `offset`，`get_w_p` 在平移后的位置插值，放置的[有效范围](device.md#场截面的放置)按原位置判断。加载时核对网格与节距（`_check_mesh_against_pitch`）：电势网格沿 `x` 或 `y` 的跨度小于该轴节距时抛出 `ValueError`；要折回的轴上网格跨度不是节距的整数倍、或没有给出该轴节距时抛出 `ValueError`；只列一个读出电极时，在 `axes` 中且给出节距的 `x`、`y` 轴上（不论是否折回）权重势网格的跨度不等于 $(2s+1)\,p$（$s$ 为该轴两侧各拼的单元数：`x` 轴为行单元数 `cells_either_side`，`y` 轴为读出电极的 `y_span`）时抛出 `ValueError`，下端不在 $0$（容差为节距的 $10^{-6}$）时也抛出 `ValueError`，因为 [`core/current`](current.md) 把各电极平移到从 $0$ 起、按节距排开的一排电极上；报错写明器件名、偏压、轴、网格跨度与节距，跨度不等于 $(2s+1)\,p$ 的那一条还写明应有的跨度，下端不在 $0$ 的那一条还写明下端起点坐标。随后核对网格与器件（`_check_mesh_against_device`）：器件坐标就是场坐标，都从器件一角起；在 `axes` 中且 `bounds` 给出的每个轴上，网格端点与器件边界的容差统一为相对 $10^{-12}$（与运行时查询和梯度端点夹紧容差一致）：电势、掺杂与俘获率的下端与器件下端相差超过该容差时抛出 `ValueError`，导电标志与权重势下端高于器件下端超过该容差时抛出 `ValueError`；不折回的轴上，网格上端比器件上端短出同一容差时也抛出 `ValueError`，长出（如画进衬底）不报错；折回轴的上端由上面的节距核对管。报错写明器件名、偏压、轴，以及网格与器件在该端的坐标；`bounds` 里为 `None` 的一端不核对。
5. **电场**。载流子漂移通过 `get_e_field` 查询电场，非规则三维网格以外取所在插值单元的解析电场 $\mathbf E=-\nabla\psi$，返回 $(E_x,E_y,E_z)$（V/cm），缺少的轴分量为零。非规则三维网格的电场是连续的节点恢复场 [28]，$-\nabla\psi$ 只给出恢复前各单元的原始场：每个四面体 $e$ 的常数场 $\mathbf E_e=-\sum_{i\in e}U_i\nabla\lambda_i$ 按体积 $V_e$ 平均到它的四个节点，$\mathbf E_i=\sum_{e\ni i}V_e\mathbf E_e\big/\sum_{e\ni i}V_e$，查询点再按所在四面体的重心坐标插值，$\mathbf E=\sum_i\lambda_i\mathbf E_i$。同一区域内相邻四面体共用共享面的三个节点，电场跨面连续；电势为线性函数时各单元场相同，恢复场与之精确相等。平均以 `points` 的行为单位：电势文件里同材料区域的共享点只有一行（第 1 步），跨区域交界仍连续；材料不同的区域在交界处各存一份节点，每份只平均本区域的单元，介质界面两侧本应不同的法向电场不被抹平；接触与外边界上的节点只用相邻单元。电势仍按原始四面体线性插值，节点读数等于存盘值。画图的场强（第 4 步）用同样的体积权重。只有一层单元厚的高场层，其两面节点还平均了相邻的大单元，恢复场的峰值低于单元场，击穿积分随之变小；层内至少要有一层内部节点，该节点只接触层内单元，才取得层内的完整场。其余网格的电场可以在单元交界处跳变。共享边上的点采用一个相邻单元的单侧梯度，一维内部节点采用右侧区间，最右端点采用左侧区间。查询先检查维数和每轴跨度，维数不符或跨度非正时抛出 `ValueError`。轴端点外 $10^{-12}$ 相对容差内的坐标夹到端点，超过容差或坐标非有限时抛出 `OutOfMeshError`。二维凸包边和顶点采用相邻三角形的梯度；在轴范围内但位于凸包外且超出舍入容差的点，电场在网格轴上为 `NaN`。重新加载电势或掺杂时清除[漂移超时估计](current.md#单步推进与停止条件)。
   - `field_segments` 返回路径在网格内各段的起止比例与段两端的电场，段内为常数场时两端是同一个对象（非规则三维网格上指单元四个节点的恢复场相同），周期场先按节距切分，再将每段平移到参考单元。它和 `get_e_field`、`get_potential` 经同一个放置 `placement` 读场，放置的原点、镜像和有效范围对三者一样生效，点查询按同一节距折回。一维区间和二维 Delaunay 三角形中的电势为仿射函数，两种查询采用相同的常数梯度，包括紧邻单元边界的位置。二维矩形只有四角共面时才使用双线性快速取值，此时其梯度等于两个三角形的梯度；其余矩形使用原来的三角剖分。穿过交界的两个子段分别采用各自的梯度，积分满足 $\Delta\psi=-\sum_k \mathbf E_k\cdot\Delta\mathbf r_k$。
   - 三维点查询：非规则三维网格用存盘的四面体，取上述节点恢复场，不再重采样；完整直角网格对原始格点的三线性电势求导，每个分量都是另外两个坐标的双线性函数。三维线段查询供[局部雪崩积分](current.md)使用：非规则三维网格沿四面体切段，每段给出节点恢复场在两端的值，场在段内线性变化，与点查询是同一个场；完整直角网格沿原始节点的 Delaunay 四面体取分片仿射电势的常数梯度。两种插值基通常给出不同的场；只有两种电势在相应区域有相同梯度时，两种场才一致。完整直角网格的线段积分守恒四面体电势降；非规则三维网格的段场是恢复场，它沿段的积分只在线性电势时等于电势降。
   - 单独对未提供单元导数的函数调用 `gradient` 时，仍使用宽度为 `STEP` 的差分。差分在轴端点处截断，某侧插值为 `NaN` 时可截到查询点，截断后步长小于 $10^{-3}\,\mathrm{STEP}$ 时保留 `NaN`。
6. **权重势**：点在放置的[有效范围](device.md#场截面的放置)外时 `get_w_p` 抛出 `OutsideSection`，写明求的是哪个电极的权重势和原始点坐标。范围检查使用平移和单位换算之前的器件坐标（µm）。名字与电流通道相同：逐个列出读出电极时取第 `i` 个的名字；只列一个而代表整排时，由 `offset` 算出是第几个，这要 `bounds` 给出该轴两端、并给出该轴的 `pitch`；缺一样、或算出的序号不在这排里时，写成 `<接触名> moved by <offset> um`（阻性层按一个整电极传给场，写它的接触名）。`get_w_p` 收到非有限坐标时返回 $0$；有限坐标在电极权重势网格端点 $10^{-12}$ 相对容差内时夹到端点再插值，超出该容差（网格窗口之外）时返回 $0$，避免把有限电极行的边缘值外推到远端电极；插值结果 $< 0$ 或 `NaN` 时返回 $0$，$> 1$ 时返回 $1$。
7. **导电标志**：`get_conductive` 在 1D 找位置所在区间，两端点都导电才为真；多维查找包含该点的单纯形（二维按第 3 条所述选择三角形：原生连接、对称截面恢复或 Delaunay；三维非规则网格优先使用存盘的四面体，其余使用 Delaunay 剖分），所有顶点都导电才为真；位置在网格外时取最近节点的值。
8. **查询**：各查询使用当前坐标。掺杂与俘获率先折回周期坐标，再核对该量自己的网格范围。坐标在轴端点的 $10^{-12}$ 相对容差内时取端点。二维网格中，坐标舍入到凸包外且离凸包不超过 $10^{-12}$ 倍网格尺度时，取最近凸包边上的线性插值。坐标非有限、超出容差、插值抛出异常或返回非有限值时，查询记录包含物理量和坐标的警告并返回 `0.0`。场文件标明缺少俘获率时，调用相应俘获率查询仍抛出 `ValueError`。
9. **平面增益**（`_integrate_planar_gain`，首次调用后缓存）：`axes` 不含 `"z"` 时抛出 `ValueError`；沿 $(0.5l_x, 0.5l_y)$ 取电势网格的所有深度节点，区间内取常数场 $E_m = -\Delta\psi_m/\Delta z_m$，按式 (9) 精确积分分段常数场，$I_{\text{bd}}$ 为 `NaN` 时抛出写明器件名与偏压的 `ValueError`，$I_{\text{bd}} \ge 1$ 时抛出 `ValueError`。积分前 `_breakdown_along` 把整列按电场方向切成连续同号非零段（零场处切开）：每段按本段电场方向（$E > 0$ 时电子向深度小的方向漂移，$E < 0$ 时向深度大的方向）从该段的电子出射面累加 $\ln K$，用式 (9) 求该段 $I_{\text{bd}}$，整列取各段的最大值（全零场为 $0$）。任一段的积分为 `NaN` 时整列的积分为 `NaN`。产生在某段内深度 $z$ 处的电子-空穴对的净增益 $G(z) = K(z)/(1 - I_{\text{bd}}) - 1$ 只用本段：$K$ 从本段的电子出射面起算，$I_{\text{bd}}$ 是本段的积分；电场变号处一种载流子汇聚、另一种背离，载流子不进入相邻段。零场区间内的对不漂移，$G = 0$。各区间两端的 $\ln(1+G)$ 按所属段算出，区间内线性插值。电场不变号且无中间零场区间时整列就是一段，结果与逐点积分一致。场最强区间的中点为增益层深度，场方向与增益层位于其所在同号非零段的前后哪一半决定被倍增的载流子极性。`planar_gain` 取峰值场所在同号非零段远离增益层一端的 $G$；整列为一段时即器件端面，全列为零场时为 $0$，此时深度仍取最强区间的中点、载流子按整列前后半侧判定。各步的详细取法见 [current.md](current.md)。
10. **多维场的击穿积分**（`check_breakdown`）。[载流子输运](current.md) 在漂移前检查各列，缺少深度轴 `z` 时抛出 `ValueError`。列坐标使用网格本身的坐标，不按周期折回。完整直角网格逐列读取原始节点电势。非规则二维网格在每个横向节点位置查询全部深度节点的电势，遇到非有限值时报错。非规则三维网格在每个不同的节点横向位置 $(x,y)$ 沿深度与四面体求交，按各段的实际厚度和该段恢复场 $z$ 分量的段平均积分；$z$ 分量在段两端严格异号时在线性零点切成两段，各取所在端值的一半，即该段上的平均，与漂移和局部雪崩取同一个场。网格外的间隙分开计算，只有单点相交的列没有积分长度。
    每列按第 9 步在电场变号或经过零场时分段，取所有段中最大的 $I_{\text{bd}}$。非规则三维网格上恢复场在单元内变号时在零点切开；恢复场的深度分量在某段端点恰为零时（如相邻两段在公共端点同为零），在该处插入宽度为零的零场区，两侧同号也分为两段，积分长度不变。积分为 `NaN` 或最大值 $\ge 1$ 时抛出 `ValueError`，写明列坐标。结果与失败消息按材料、雪崩模型和温度缓存。重新加载电势时清除该缓存与平面增益。

11. `AssembledField.from_central_section` 核对场节点的求解条件，包括节点是否写明求解所用的模型和硅的寿命（与查找场节点同一判断，TCAD 导入的场不查），不符时抛出 `ValueError`，然后按排放置同一份场。`section_at` 对未覆盖的位置报告 `OutsideSection`。在名义分区的端点或已知覆盖范围之外，异常会指出对应端部缺少的资料。外端引用布局的 `outer_pad_provenance`，排间引用相应边界的 `provenance`。重复条的电容按名义条长换算，同排相邻条之间使用条间电容，跨排的通道分开。

### TCAD 场的导入

`tcad.import_field(tdr, my_d, folder, asked, flip, trapping="tdr", *, threads=None)`：

0. **读器件**：`tcad.read_of(my_d)` 只读导入要用的 `bias.electrode`、`dimension`、`read_out_contact` 与坐标轴，返回 `{"read": ..., "axes": [...]}`。`import_field` 先做这一步。TCAD 文件的内容不进 `read`，它的 SHA-256、`trapping` 模式与 `-flip` 记在场节点的设置里，也参与节点号。
1. **偏压**：读 `/collection/geometry_0/state_0` 中名为 `ContactExternalVoltage` 的数据集，取 `bias.electrode` 的电压。文件没有电极电压且 `field.voltage` 为 `null` 时、没有该电极时、或给出的偏压与文件不符时抛出 `ValueError`。
2. **转换网格**：`tdr_reader.read_tdr` 读几何与节点数据集（只读体区域、位于节点上的标量或矢量数据集，并保留每个数据集的 HDF5 `unit:name` 与 `conversion factor` 元数据；元素类型混杂、区域多于一部分等情况抛出 `RuntimeError`）。1D TDR 的线段单元（`dimension == 1`、2 节点边）与点单元（`dimension == 0` 的接触）同样读入，顶点只有一个坐标时补零到三维。`conversion factor` 拒绝布尔（含 `np.bool_`）、`number of rows`、数据集的 `region`、`structure type` 与 `location type` 都用严格整数解析：拒绝布尔与带小数的值（如 `1.5`、`0.5`、`True`），不把 `int(0.5)` 截成 `0` 混过校验；负的 `region` 也抛 `ValueError`；同一区域的同名数据集通常触发 `ValueError`。Sentaurus 会把矢量连同它的模以同一个名字各存一份；`ElectricField`、`eCurrentDensity`、`hCurrentDensity`、`TotalCurrentDensity` 恰好有一份标量和一份二或三分量的节点数据时，读取器和元数据索引把标量命名为 `<name>Magnitude`（如 `ElectricFieldMagnitude`），矢量保留原名，导入时各分量依次命名为 `ElectricField_0` 等。两份数据各自保留单位和换算因子。名称冲突仍然报错；检查俘获率/寿命目标名称时连同 `location type != 0` 的非节点数据集一起看，同名但非节点标量数据抛 `ValueError` 而不是当作缺失。`tdr_import.import_tdr` 建 DEVSIM 网格与节点解（多行数据集命名为 `<name>_<row>`），写 `converted.devsim`，其中坐标仍为 TDR 文件的微米。存场坐标由 $\mu\text{m}$ 乘 `1e-4` 换成 cm。
3. **载流子数据、俘获率与存场**：半导体体区域是材料（不区分大小写）属于 `SEMICONDUCTORS`（`Silicon`、`SiliconCarbide`，即 `PERMITTIVITY` 中的半导体）的区域，以及材料不是 `Aluminum`、`Tungsten`、`air` 且含 `eDensity`、`hDensity`、`DopingConcentration`、`eMobility`、`hMobility` 任一的区域；`Oxide` 等介质、空气与金属不含这五项时不算。存场之前 `carriers_of` 逐区域检查这五项：缺任一项（`SEMICONDUCTORS` 材料的区域五项全缺也一样）抛出写明区域与所缺数据集的 `ValueError`，不发布节点，已有节点不变，并说明器件文件成对的 `undepleted_resistance_ohm`、`undepleted_capacitance_pF` 只替代读出的未耗尽体区，替代不了这些数据；值须有限，给了 `unit:name` 时密度须为 `"cm^-3"`、迁移率须为 `"cm^2*V^-1*s^-1"`（如 `"m^2*V^-1*s^-1"` 被拒绝，不做换算），密度与迁移率不得为负（净掺杂保留符号）；第 4 步的导电区与第 5 步的未耗尽体区都用这同一份检查过的数据。随后对这些区域按显式模式 `trapping` 解析俘获率，再由 `save_milestone(..., is_tcad=True)` 写出 `ElectrostaticPotential`、`DopingConcentration`、`eDensity`、`hDensity`（对应 `Potential`、`NetDoping`、`Electrons`、`Holes`），不读取 `SpaceCharge` 或 `eGapStatesRecombination`/`hGapStatesRecombination`。未耗尽体区见第 5 步。模式如下：
   - **默认模式 `trapping="tdr"`**：检查所有半导体体区域是否成对存在自定义标量节点数据集 `TrappingRate_n` 与 `TrappingRate_p`。成对齐全时校验每个区域的 `unit:name` 为 `"s^-1"` 或 `"1/s"`、`conversion factor` 为有限正数、**原始值**与乘以换算因子后的值都有限且 $\ge 0$（先查原始值符号，防止 $-10^{-300}\times10^{-100}$ 下溢成 `-0.0` 混过非负检查），写出 `TrappingRate_n_<V>V.pkl`、`TrappingRate_p_<V>V.pkl` 并记该偏压的 `{"available": true, "source": "tdr"}`；仅给出其一或仅覆盖部分半导体区域、单位不符、缺失单位或含负值/非有限值时抛出 `ValueError`。两者均不存在时不写 `TrappingRate_n/p_<V>V.pkl`、不画俘获率图，绝不静默改用复合率或寿命字段，并记该偏压的 `{"available": false, "source": "none"}`；下游 `DevsimField` 允许无俘获加载该偏压，但在调用 `get_trap_e`/`get_trap_h` 或开启俘获时立即抛出 `ValueError`。
   - **显式单有效寿命近似 `trapping="lifetime"`**（默认关闭，须经命令行 `--tcad-trapping lifetime` 或参数显式指定）：要求所有半导体体区域同时提供标量节点数据集 `eLifetime` 与 `hLifetime`，校验 `unit:name` 为 `"s"`、`conversion factor` 为有限正数、**原始值**与换算后值都有限且 $> 0$，且倒数 $1/\text{eLifetime}$、$1/\text{hLifetime}$ 有限，按 `TrappingRate_n = 1 / eLifetime`、`TrappingRate_p = 1 / hLifetime`（$\text{s}^{-1}$）计算并写出 `TrappingRate_n/p_<V>V.pkl`，记该偏压的 `{"available": true, "source": "lifetime"}`；缺字段、错单位、$\le 0$ 或倒数溢出时抛出 `ValueError`。
4. **导电区**：金属（`METALS`：`Aluminum`、`Tungsten`）区域全部导电；其余不是半导体体区域的区域不导电；半导体体区域按式 (18) 用第 3 步检查过的载流子数据与节点迁移率判定，写 `Conductive_<V>V.pkl`。
5. **权重场**：每个区域的介电常数取 `PERMITTIVITY`（金属取 `1.0`，又是导体；`"Air"`/`"air"` 取 `1.0`），不在表中的材料抛出 `ValueError`；边通量为式 (15)；与电极节点同位置的所有节点（含界面另一侧）以 $10^{20}(\phi - \phi_{\text{held}})$ 钳在电极电势；区域之间电势连续。每个读出电极置 $1$、其余置 $0$ 求解，电极不在文件中时抛出 `ValueError`。每个解按该电极连同并进它的导电节点这一整块导体外边界上的电位移通量，求它到其余各电极的电容（`tcad.capacitances`），与式 (17) 的接触电荷是同一个量，写 `Capacitance_<V>V.json`（`unit`、`of`、`total`、`to`）。坐标轴含 `z` 的器件随后由 `_write_undepleted` 在半导体体区域上按式 (19a) 写 `<V>V.undepleted.json`，字段与 DEVSIM 场相同：密度取 `eDensity`、`hDensity`、`DopingConcentration`（$\text{cm}^{-3}$），迁移率取 `eMobility`、`hMobility`（$\text{cm}^2/(\text{V s})$），坐标由 $\mu\text{m}$ 乘 `1e-4` 换成 cm，2D、3D 的 `NodeVolume` 乘 $10^{-4\,\text{dim}}$ 换成 $\text{cm}^2$、$\text{cm}^3$，$\varepsilon$ 取最后一个半导体区域材料的 `PERMITTIVITY` 乘真空介电常数（F/cm），与 DEVSIM 场取最后一个区域的 `Permittivity` 相同。这些数据取自第 3 步检查过的同一份数据。三维时先逐区域核对 `NodeVolume` 之和与各四面体几何体积（三条棱行列式绝对值除以 6）之和（均为 $\mu\text{m}^3$），相对差超过 `NODE_VOLUME_TOLERANCE`（$10^{-3}$）时抛出写明区域与两个数值的 `ValueError`，不做缩放；缺数据或数据无效的 TDR 文件在第 3 步已被拒绝；宽度或比电阻不是有限值时抛出 `ValueError` 不写文件，文件以 `allow_nan=False` 序列化；任何一步被拒绝的导入都不发布节点。
6. **记录的合并与失败隔离**：全部文件先写进节点目录内的临时暂存目录（`.import-<随机串>/`），权重场求解、全部校验都完成后进入发布：先把所有将被替换或删除的既有目标文件用 `shutil.copy2` 复制到节点目录内的 `.backup-<随机串>/`，再把暂存目录中的文件逐个 `os.replace` 移入，最后把新的 `node.json` 写入 `.node-<随机串>.json` 并原子替换到目标。备份用复制而不是移走，旧 `node.json` 在最后一步原子替换之前始终可读。发布过程中任一步抛出 `BaseException` 时，删除本次已发布的新文件、按原路径把全部备份 `os.replace` 还原，再原样抛出，因此原本可读的节点在发布失败后逐文件保持原样，`node.json` 不变。只有全部还原成功才删除 `.backup-<随机串>/`；若还原自身也抛异常，保留该备份不删，并抛出写明原始错误、还原错误与备份路径的 `RuntimeError`，绝不删掉可能仅存的副本。重导某偏压且本次无俘获率时，删除该偏压可能残留的 `TrappingRate_n/p_<V>V.pkl` 与 `plots/trapping_rate_<V>V.{png,pdf}`（同样先备份，失败时还原）。模块导入时抓取一份 DEVSIM 在该平台原生加载的全局求解器快照 `_INITIAL_SOLVER_PARAMETERS`（`direct_solver` 与 `solver_callback`，Linux 上通常是 `mkl_pardiso`，macOS/UMFPACK 构建上是 `custom` 与其回调）。每次 `import_field` 与 `complete_weighting` 入口（`_keep_solver`）在当前 `direct_solver` 有效时保存当前参数，否则取该快照，在 `devsim.reset_devsim()` 之后、`solve_weighting` 之前恢复，求解完成或中途抛出后清空 DEVSIM 时再恢复一次；两者都缺失或为 `"unknown"` 时在写任何文件前抛出 `RuntimeError`，绝不硬编码 `"mkl_pardiso"` 去触发未安装求解器的进程 `SIGABRT`。同一进程连续导入或补权重场不会因全局求解器被清空而在权重场求解时报 `direct_solver="unknown"`，返回或抛出后 DEVSIM 里仍是调用者原来的求解器（`custom` 时连同 `solver_callback`）。
7. **记录**：写 `node.json` 的 `axes`、`read`，以及按偏压合并的 `trapping`：`{"by_bias": {"<偏压>": {"available": bool, "source": "tdr"|"lifetime"|"none"}}}`（偏压键用 `voltage_label`，与文件名的偏压写法一致），在 `solved.potential` 与 `solved.weighting` 记该偏压，坐标轴含 `z` 时另记 `solved.undepleted`。导入途中读到的内容多于第 0 步时抛出 `RuntimeError`，写明器件名和多读的键：节点号是按第 0 步读到的内容算的。

`tcad.complete_weighting(tdr, my_d, folder, asked, flip, *, threads=None)` 给已导入的场节点补权重场文件：按第 1、2 步重读同一个 TDR 文件（`converted.devsim` 写在临时目录），按第 4 步判定导电区，按第 5 步对每个读出电极只写 `folder` 里没有的 `Potential_<V>V.pkl` 与 `Capacitance_<V>V.json`，两个都在的电极不求解，已有的文件不改，然后在 `solved.weighting` 记该偏压。第 5 步写 `Capacitance_<V>V.json` 之前导入的节点由它补上这个文件。`Conductive_<V>V.pkl`、`weightingfield/<contact>/Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都先写成 `<文件名>.part`、写完才改名：写到一半出错时删掉 `.part`，正式文件名下不会留下写了一半的文件，再导入一次照缺文件补写。

## 软件实现

阻性层的一维 RC 梯形示意图根据器件的接地触点范围标出左右端的接地；不在端点的接地触点以文字列出。二维网格的简图只汇总接地触点数量，不表示触点位置。

当器件指定半截面时，求解前按器件定义复核 MSH 2.2 的硅域、三角形外边、逐段端口位置、指定的正面分界及深度分界节点和边界类型。直流求解前逐项检查有效掺杂表达式在各硅节点的值，要求浓度有限且非负。背面采用平面接触。绝缘切面与非接触正面的自然边界为零通量。指定正面固定电荷时，静电初值与漂移扩散的 Poisson 方程均计入带符号的面电荷。切面电势保持自然边界。指定切面中能级对称 SRH 时，电子、空穴连续性方程分别计入相反符号的面复合项，复合率为 $S(np-n_i^2)/(n+p+2n_i)$（cm⁻² s⁻¹）。每段边的两个端点各分配一半边长，再除以节点控制面积。接触节点优先执行接触方程。权重场只使用介电响应。程序拒绝当前半截面无法施加的边界。

半截面的 `floating` 欧姆端口保留导体和接触。初始静电解暂取零电位，漂移扩散求解时由独立电路节点确定其电位。除检查全器件电流平衡外，每个浮空端口还须满足 $|I_n+I_p| \le 10^{-4} (|I_n|+|I_p|)+B_d$。回退偏压时同时恢复电路变量。单点电容读回前重建浮空电路。权重场分别施加单位激励，用 Maxwell 电容矩阵求解各浮空端的零增量电荷条件，并把电位和净电荷残差记入电容文件的 `floating` 项。无接触边界 `unconnected` 保留绝缘条件。缺少任一已登记的半截面电流端口、载流子方程不全或电流端口为空时，直流检查失败。

### 文件分工

- `solver_section.py`：`SOLVER` 缺省设置与求解主流程 `main`（偏压扫描、权重场、行单元扩展）。
- `loop_section.py`：`loop_section` 类、收敛后再做的一次迭代（`solve_uncut`）与端口电流守恒检查（`contact_currents`、`contact_balance`、`check_balance`），初值求解、单步求解、逐端口 IV（电子/空穴分量与全器件守恒残差）与 CV 记录。
- `initial.py`：只含泊松方程与漂移-扩散的初值建模。
- `physics_drift_diffusion.py`：泊松方程、SG 电流、SRH、连续性方程与欧姆/肖特基接触；`CreateSiliconSiliconInterface` 定义的硅/硅界面方程尚未接入求解，随多区域支持一起做。
- `physics_avalanche.py`：碰撞电离产生率。
- `physics_irradiation.py`：辐照缺陷表、缺陷电荷、复合率与俘获率。
- `create_mesh.py`：`DevsimMesh` 建网格、掺杂与单单元拼接（通过已解析路径映射经 `file()` 读 Gmsh 网格）。
- `gmsh_mesh/`：按文件名查找参数化 Gmsh 网格的生成器（`registered_generator`、`MeshGenerator`）、几何键投影（`project_geometry`、`mesh_fingerprint_inputs`）、受控生成（`generate_mesh`）、生成器共用的网格导出（`transfinite.py`）与发布前结构及物理组校验（`validator.py` 中的 `validate_msh`）。
- `create_parameter.py`：设置 DEVSIM 区域常数。通用路径接受 `Silicon`、`SiliconCarbide`、`Diamond` 和 `gas`（权重场：`gas` 区域取器件材料的介电常数，氧化层区域取 `3.9`），遇到其他材料时抛出包含材料名与区域名的 `ValueError`；HEMT 路径按器件的 AlGaN 和 GaN 区域设置材料常数。
- `model_create.py`：DEVSIM 节点、边、接触模型的封装（取自 DEVSIM）。
- `weighting.py`：把导电节点并入电极。
- `conductive.py`：导电判定与未耗尽体区。
- `save_milestone.py`：存盘、画图与 `node.json` 记录（`save_record`、`save_solved`；`node.json` 每次整份替换）。
- `saved_point.py`：从存盘点求单点小信号电容。
- `small_signal.py`：小信号频率与激励的检查（`frequency`、`settings`），由电流求电容（`capacitance`）。
- `reading.py`：`Reading` 包装器，记下求解期间读取的器件部分，并与 `changed` 共同按挂接的逻辑名→已解析路径映射解析 `file()` 并校验字节摘要。
- `solved.py`：读场节点的电容、未耗尽层与俘获记录，校验 TCAD 俘获模式（`TCAD_TRAPPING_MODES`、`validate_tcad_trapping_mode`）；`HAS_DEVSIM`（是否装有 DEVSIM）。
- `assets.py`：场文件名（`voltage_label`、`bias_file_name`、`field_pickle_path`、`resolve_field_pickle`；其中 `resolve_field_pickle` 留作库函数，命令行流程不调用，供脚本与测试直接使用）。
- `devsim_field.py`：`DevsimField` 插值查询与平面增益。
- `interpolation.py`：1D/2D/3D 插值器。
- `tetrahedra.py`：非规则三维网格的四面体剖分、重心坐标、单元查找与线段求交。
- `gradient.py`：检查网格范围，调用解析导数或为未提供导数的函数计算差分。
- `device_circuit.py`：`DeviceCircuit`、`planar_circuit`、`side_by_side`、`row_of_electrodes`。
- `circuit_parameters.py`：结电容、偏置与耦合、未耗尽层、方块电阻的取值，`field_circuit`、`device_circuit`、`device_circuit_of`、`part_of_row`、`device_row`、`device_grid`。
- `circuit_draw.py`：基于 `field_circuit` 与 `device_circuit_of` 按真实 SPICE 网表支路绘制器件参数等效电路图（`draw_device_circuit`、`maybe_draw_device_circuit`），以 12 位电路指纹写为不可变产物 `plots/device_circuit_<V>V_<C[:12]>.{png,pdf,json}` 并将 `plots/device_circuit_<V>V.{png,pdf}` 软链接指向当前电路，场节点指纹不变而多套电路参数互不覆盖；对平面/独立电极、带条间互容的条行（逐条标实际对背板电容 `C_back`、条间电容与可选偏置电阻/耦合电容）及阻性层（标注示意 RC 梯形网络、方阻与代表性网表支路电阻）绘制原理图与溯源参数表，不污染 `Reading` 记录；显式跳过 `direct_edep`、HEMT、`outer_edge_section`、缺少 `strips`/`pads` 的合成阻性层及不含条间互容的 TCAD 重复条行导入；未求权重场（或需要场未耗尽层且 `solved.undepleted` 未记该偏压）时返回 `None`，`node.json` 已记 `solved.undepleted` 但文件缺失时直接抛出底层损坏错误。 电路 JSON 还保存电极顺序、参数表和阻性层布局。绘图时重新读取该文件，无需载入当前器件定义。
- `resistive_layer.py`：阻性层的行电路 `resistive_row` 与网格电路 `resistive_grid`，以及 `shares(my_d, point_um)`：一点的电荷分到各 RC 格点的份额。
- `implanted_aluminium.py`：铝注入 4H-SiC 层的方块电阻。
- `simple.py`：解析 toy 场。
- `tcad.py`：TDR 场导入与其权重场求解。
- `tdr_reader.py`、`tdr_import.py`：读 TDR 并建 DEVSIM 器件（改写自 DEVSIM LLC 的 tdr-convert 0.1.7，Apache-2.0）。
- `field_plots.py` 读取保存的场文件，生成单偏压图和多偏压对比图。`redraw` 负责从可信目录重画场图、网格图、IV/CV 曲线和电路图，HEMT 输运图由 `hemt_plots.py` 读取 CSV 生成。重画一维节点不画 `mesh.png`，并删去目标目录里旧版留下的 `mesh.png`、`mesh.pdf`。
- `devsim_draw.py`：IV/CV 曲线（`draw_iv(V, I, path)`、`draw_cv(V, C, path, *, per_cm_power=0)`，先保存 `iv.csv`、`cv.csv`，再读取文件绘图）与 1D/2D/3D 场分布图；1D 的剖面由 `draw_profile(x, curves, ylabel, path, name, *suffixes, log=False, boundaries=(), undepleted=())` 画进 `<path>/plots`，在 `boundaries` 的各深度画灰色细虚线，把 `undepleted` 的每个 `(start, end)` 深度区间画成浅灰带并标图例 `Undepleted`；分界由 `doping_boundaries(depth, doping)` 取：相邻网格点净掺杂的绝对值相差 10 倍以上处取两点中点，相距不到 0.5 μm 的合并取平均。权重场求解时掺杂换成了常数，权重势、权重场两张图的分界取自场文件夹的 `NetDoping_0V.pkl`。
- `mesh_draw.py`：支持三种无求解或运行期提取路径——对已建好的 DEVSIM 器件直接读取节点、单元与 `NetDoping` ，在 `DevsimMesh.drawDoping` 中先保存 `mesh.pkl`，再读取文件向 `field/nodes/<节点号>/plots/` 写出 `mesh.png` 与 `mesh_doping.png`（`mesh_data_from_devsim`、`draw_devsim`，入口自动解包 `Reading` 不记额外读取）；直接读取纯 Gmsh MSH 2.2 文件向 `field/mesh/<M[:12]>/plots/` 写出不含掺杂的 `mesh.png`（`mesh_data_from_msh`、`draw_msh`，核验所请求全部物理组并拒绝零面积/零体积退化单元）；以及对调用方给出的 `Detector`（不自行构造）不求解直接调用 `DevsimMesh` 提取网格与 `NetDoping` 节点值（`check_drawable`、`mesh_of`）、提取四面体表面、共面截面三角形与非规则四面体中面求交切片（`surface_facets`、`faces_on_plane`、`slice_tetrahedra_on_plane`，保留 `RASTER_PIXEL_LIMIT = 5e7` 上限不做静默降采样）并向[场环节](../stages/field.md#独立求解导入绘图与按实验补算)指定的节点 `plots/` 绘制 `mesh.png` 与 `mesh_doping.png`（`mesh`、`mesh_doping`、`draw`，供 `raser field --draw` 调用）。外部 TCAD 导入（`-ext`）与 `"mesher": "sde"` 器件显式跳过 `mesh_draw`。一维网格不画 `mesh.png`，三条路径都只写 `mesh_doping.png`（`mesh_figures`）。
- `hemt_solver_2d_transport_v1.py`、`hemt_sweep.py`、`hemt_plots.py` 的分工见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支)。[扫描步骤](../apps/hemt.md#环节)说明了电势和电子准费米势的对数阻尼，以及达到迭代上限仍未收敛时求解器如何停止扫描并报错。二维电子浓度图根据末态 CSV 在两种材料内分别连续着色，共用对数色标。

### 核心数据结构

- 场 pickle：三维文件另存 `elements`，形状为 $(M,4)$ 的整数数组，给每个四面体在 `points` 中的四个从零起算的行号；反转坐标列序时索引不变。字典结构为 `{"points", "values", "metadata"}`（二维及一维无 `elements`）。`points` 为节点坐标（cm）：一维为长度 $N$ 的数组，二维/三维为 $N$ 个按 `axes` 排列的 `[u, v]` / `[u, v, w]` 列表；`values` 为长度 $N$ 的 `float64` 数组，单位随场量而定；`metadata` 含 `voltage`（V）与 `dimension`，权重势另可能含 `cells_either_side`（二维拼接条行）或 `contact_name`（三维）。单区域二维 DEVSIM 直流场与权重场中，`metadata.triangles` 是形状为 $(M,3)$ 的整数数组，存同文件 `points` 中从零起算的顶点索引。多半导体区域可能存在重合界面节点，仍沿用点集格式。 一维电势文件的 `metadata.profile` 保存实际取样位置 `points_cm`、带符号的 `field`（V/cm，权重场为 cm⁻¹）和未耗尽区间 `undepleted_um`。二维电势没有 `triangles` 时，另存仅供绘图的 `metadata.plot_triangles`。二维和三维 DEVSIM 权重势还保存电极节点坐标 `metadata.electrode_cm`。这些字段不参与输运插值。
- `node.json`：本包写 `axes`（列表）、`read`（`{"attributes", "keys", "files"}`，值为数、字符串、`null` 或 `"sha256:<hex>"`，缺失项记 `["absent"]`）、`solved`（`potential`、`weighting`、`capacitance`、`undepleted` 各为已求偏压列表，V）、`stopped`（只在升压因电流上限停下时有：`voltage_V`、`current_A`、`limit_A`）；TCAD 导入另写按偏压的 `trapping`：`{"by_bias": {"<偏压>": {"available": bool, "source": "tdr" | "lifetime" | "none"}}}`，同一目录导入多个偏压时各偏压互不覆盖。节点的其余输入、代码版本与运行状态由 [../stages/field.md](../stages/field.md) 的命令写入。
- `DevsimField`：`axes`；`potential_ranges`、`weighting_ranges`（各轴端点，cm）；`cells_either_side`；`WeightingPotential`（各读出电极的插值器列表）。
- `DeviceCircuit`：`lines`（SPICE 元件行，地为节点 `0`，电容 F、电阻 $\Omega$）、`sources`（电极名到感应电流源节点对 `(from, to)`）、`outputs`（读出名到第一级放大器输入节点）、`alike`（噪声谱相同的输出分组）。`device_circuit` 等函数另返回记录字典，写明各值及其来源（`"device file"`、`"field"`、`"parallel plate"`、`"chosen"`、`"implanted layer"`）。

## 接口

使用者能设的是下表中器件文件的键、`field.solver` 下的求解器设置，以及现行代码里仍写在器件文件单一 `mesh` 段的网格定义（`mesh.1D_mesh`、`mesh.2D_mesh`、`mesh.gmsh_mesh`、`mesh.plugin`、`mesh.mesher`，见上文[网格](#网格)；规划中将网格移出器件文件、由 `field` 段设置在多套网格间指定，尚未实现）；其余参数写死在代码里。命令行用法见 [../stages/field.md](../stages/field.md)，器件文件的通用写法见 [../components/device.md](../components/device.md)。

### 器件文件读取的键

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `det_name`, `default_dimension`, `field_dimension` | 见 [device.md](device.md) | 无 | 器件名与求解维数（1、2、3） |
| `l_x`, `l_y`, `l_z` | 无（必选） | $\mu\text{m}$ | 器件尺寸；`l_z` 用于式 (16)，`l_y` 为条长 |
| `electrodes`, `p_x`, `p_y`, `read_ele_num`, `x_ele_num`, `y_ele_num` | 见 [device.md](device.md) | $\mu\text{m}$ / 个 | 电极布局；`p_x` 为拼接单元宽度 |
| `area_factor` | `1.0` | 1D $\text{cm}^2$，2D cm，3D 无 | 网格比电流、比电容换成器件值的因子 |
| `temperature` | 无（必选） | K | 器件温度 |
| `material` | 无（必选） | 无 | 器件材料，决定权重场半导体区域的 $\varepsilon_r$ 与平面增益的系数 |
| `bias.electrode`, `bias.voltage` | 无（必选） | 无, V | 偏压电极与 `field.voltage` 为 `null` 时的目标偏压 |
| `read_out_contact` | 无（必选） | 无 | 读出电极列表，每项含 `name`，可选 `x_span`、`y_span`（单元跨度） |
| `doping.Acceptors`, `doping.Donors` | 无（必选） | $\text{cm}^{-3}$ | DEVSIM 表达式 |
| `doping.Acceptors_ir`, `doping.Donors_ir` | 无 | $\text{cm}^{-3}$ | 叠加的附加掺杂表达式 |
| `defect.irradiation_model` | 无块时 `None` | 无 | `"Perugia"` 和 `"Schwandt"` 仅适用于 `Silicon` 区域，材料不符时抛出 `ValueError`。`"CommonDefect"` 按区域材料查表，缺表时报错。`custom` 使用非空 `defect.levels`。使用未知名称（含已移除的 `"XingChen"`）且未提供非空 `custom_defect` 时也抛出 `ValueError` |
| `defect.irradiation_flux` | 无块时 `0` | $\text{cm}^{-2}$ | `field.irradiation_flux` 为 `null` 时的注量 |
| `bandgap_narrowing` | `null`（`"Schwandt"` 未显式指定时自动取 `"Slotboom"`） | 无 | 硅禁带变窄模型，可选 `null` 或 `"Slotboom"`（需 `"Si"` 且 $T \ge 250\ \text{K}$）；`"Schwandt"` 显式设为非 `"Slotboom"`（含显式 `null`）抛出 `ValueError` |
| `mobility_model` | 材料缺省模型 | 无 | 式 (4) 的迁移率模型，见 [model.md](model.md) |
| `avalanche_model`, `enable_gain` | 材料缺省模型, `False` | 无 | `enable_gain` 为真时启用式 (7)（二维、三维为式 (7a)、(7b)），系数取 `avalanche_model` |
| `srh_lifetime` | 电子、空穴各 `0.001` | s | 硅器件可分别设置 `tau_n`、`tau_p`。`CreateSiliconConstant` 将实际值写入各硅区域的 `taun`、`taup`。存档偏压的 `*.parameters.json` 记录两者。器件也可通过 `parameter` 指定其中一项，同一项只能指定一次。其他场输入相同时，两种写法解析出的寿命相同即可复用同一个场。 |
| `parameter` | 无 | 依参数 | 一个器件文件可以用 `{"name", "value"}` 指定一个 DEVSIM 区域参数。硅的 `taun` 或 `taup` 与材料常数一起设置，其他参数在材料常数之后设置。可指定已有的区域参数，或用 `taun` 或 `taup` 将 4H-SiC 中对应载流子的节点寿命替换为固定秒数。其他名称会引发 `ValueError: the device file sets parameter <name>, which region <region> does not have`；`F_sat` 的报错说明它已随陷阱辅助隧穿项删除。求权重场时区域材料换成介质 `gas`，这个参数不写入 |
| `G_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | 正值表示均匀体载流子产生率，与 TCAD 的 `ConstantCarrierGeneration` 同号。内部使用 `U_const = -G_const`。数值或 DEVSIM 节点表达式字符串适用于所有半导体区域。按材料设置时使用字典，例如 `{"GaN": 1e12, "AlGaN": 0}`。省略该键或某种材料时，该材料取 `0`。材料键使用 `Si`、`SiC`、`Diamond`、`GaN` 或 `AlGaN`。加载器拒绝旧键 `U_const`，迁移时将数值取反，表达式整体取反。 |
| `frequency` | `ac.frequency` | Hz | 小信号频率 |
| `field.solver` | `SOLVER` | 见下表 | 逐层覆盖求解器设置 |
| `hemt_physics` | 无 | — | 见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支) |
| `capacitance_pF` | 无 | pF | 单电极结电容，优先于场 |
| `depletion_depth` | `l_z` | $\mu\text{m}$ | 平行板估计的耗尽深度 |
| `bias_resistance_ohm` | `None` | $\Omega$ | 单电极偏置电阻；读出极隔着介质时必须给 |
| `coupling_capacitance_pF` | `None` | pF | 单电极耦合电容，需同时给 `bias_resistance_ohm`，否则抛出 `ValueError`；优先于场给出的 $C_{\text{c}}$ |
| `metal_resistance_ohm_per_cm` | `None` | $\Omega/\text{cm}$ | 条形器件金属条单位长度的电阻；其他布局写了抛出 `ValueError` |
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
| `column_radius_um`, `column_cell_x_um`, `column_cell_y_um`, `readout_column_x_um`, `readout_column_y_um`, `ground_columns_um`, `relative_permittivity`, `weighting_series_terms` | 必选、`2*p_x`、`2*p_y`、单元中心、单元中心、四角、`11.9`、`100` | $\mu\text{m}$ / 无 | 解析场（三维柱与条/像素）；其中前六项同时由 `gmsh_mesh` 的 `3d_column_series` 生成器读取 |

### 求解器设置 `SOLVER`

器件文件写 `"field": {"solver": {...}}`，按下表的键路径嵌套，逐层叠在缺省设置上，只写要改的键，例如 `"field": {"solver": {"voltage_step": {"initial": 0.2, "decrease_factor": 0.25}, "saved_voltage_interval": 50.0}}`。

| 键路径 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `initial.absolute_error`, `.relative_error`, `.maximum_iterations` | `1e10`, `1e-4`, `100` | 无, 无, 次 | 初值求解 |
| `voltage_step.absolute_error`, `.relative_error`, `.maximum_iterations` | `1e20`, `1e-4`, `100` | 无, 无, 次 | 偏压步与单点电容的直流求解，包括第 9 步再做的那次迭代（只迭代一次） |
| `voltage_step.initial` | `1.0` | V | 初始步长 |
| `voltage_step.maximum` | `null` | V | 步长绝对值的上限，须为有限正数；`null` 表示无上限 |
| `voltage_step.increase_factor`, `.decrease_factor` | `2.0`, `0.5` | 无 | 成功放大、失败缩小倍数 |
| `flux_step.initial` | `0.01` | 无 | 0 V 延拓的第一步占目标注量或浓度比例的份额 |
| `flux_step.increase_factor`, `.decrease_factor` | `2.0`, `0.5` | 无 | 0 V 延拓一步成功时放大、失败时缩小步长的倍数 |
| `saved_voltage_interval` | `100.0` | V | 存盘间隔 |
| `curve_voltage_interval` | `10.0` | V | IV/CV 曲线点间隔 |
| `current_limit` | `1e-4` | A | 偏压电极电流（绝对值，整个器件）的上限，达到即停止升压；须为有限正数，`null` 表示不设上限；1D、2D 器件须有 `area_factor` 才有上限 |
| `ac.real`, `ac.imaginary` | `1.0`, `0.0` | V | 小信号激励 |
| `ac.frequency` | `1000.0` | Hz | 小信号频率 |
| `weighting_tolerance` | `5e-2` | 无 | 行端残留权重势上限 $\delta$ |
| `crosstalk_tolerance` | `5e-2` | 无 | 判为耦合的互容占比下限 |

### 输出文件

文件写入场节点目录 `./<device>/field/nodes/<节点号>/`。pickle 与 `Capacitance_*.json` 的偏压用 `voltage_label`（整数值写成整数，如 `Potential_200V.pkl`）；`.devsim`、`.dd`、`.undepleted.json`、`.cv.json` 用浮点格式（如 `200.0V.devsim`、`0.0V.undepleted.json`；这四种文件的写与读同用 `bias_file_name(voltage, suffix)`，零偏含 $-0.0$ 一律写作 `0.0V`），零偏压的状态文件同样为 `0.0V.devsim`、`0.0V.dd`、`0.0V.parameters.json`，以 `-bias=-0.0` 求解、以 $-0.0$ 读单点电容或未耗尽体区都落在这些文件上。负偏压照此带负号，如 `Potential_-100V.pkl`、`-100.0V.devsim`。

| 文件 | 内容、形状、类型 | 单位 |
| --- | --- | --- |
| `mesh.pkl` | DEVSIM 建网时保存的节点、单元、区域、坐标轴和净掺杂，一维另存施主和受主浓度 | µm，cm⁻³ |
| `node.json` | `axes`、`read`、`solved`、`stopped`，见核心数据结构 | 偏压 V，电流 A |
| `Potential_<V>V.pkl` | 节点电势，`values` 为 `(N,)` `float64` | `points` cm；V |
| `Electrons_<V>V.pkl`, `Holes_<V>V.pkl` | 电子、空穴浓度 | cm；$\text{cm}^{-3}$ |
| `TrappingRate_n_<V>V.pkl`, `TrappingRate_p_<V>V.pkl` | 电子、空穴俘获率（无俘获率的 TCAD 导入场不写出此对文件） | cm；$\text{s}^{-1}$ |
| `Conductive_<V>V.pkl` | 导电标志，`1.0` 或 `0.0` | cm；无 |
| `NetDoping_0V.pkl`（TCAD 为 `NetDoping_<V>V.pkl`） | 净掺杂 | cm；$\text{cm}^{-3}$ |
| `<V>V.undepleted.json` | DEVSIM 场与坐标轴含 `z` 的 TCAD 导入场：`voltage_V`、`undepleted_width_um`、`specific_resistance_ohm_cm2`、`specific_capacitance_pF`（全耗尽为 `null`）、`per`（`"cm^2"`） | V、$\mu\text{m}$、$\Omega\cdot\text{cm}^2$、$\text{pF/cm}^2$ |
| `<V>V.cv.json` | 单点电容子任务写出：`voltage_V`、`specific_capacitance_pF`、`per`（`"cm^2"`、`"cm"`、`"device"`）、`area_factor`、`frequency_Hz` | V、pF/单位、—、Hz |
| `weightingfield/<contact>/Potential_<V>V.pkl` | 权重势 | cm；无 |
| `weightingfield/<contact>/Capacitance_<V>V.json` | `unit`（一维 `"F/cm^2"`、二维 `"F/cm"`、三维 `"F"`）、`of`、`total`、`to`（各其余电极；拼接行为 `neighbour<k>` 及不读出的电极）；拼接行另有 `neighbours_coupled`；读出极是金属时 `to` 与 `total` 是金属与注入条合在一起的，另有 `metal`：`coupling`（$C_{\text{c}}$）、`to`（$C^{\text{mm}}$ 及金属到不读出的电极）、`to_implants`（$C^{\text{mi}}$） | `unit` |
| `<V>V.devsim`, `<V>V.dd`（0 V 为 `0.0V.devsim`、`0.0V.dd`） | DEVSIM 状态（供单点电容重载）与 Tecplot 数据 | cm, V |
| `<V>V.parameters.json`（0 V 为 `0.0V.parameters.json`） | 存 `.devsim` 时 DEVSIM 里的全部参数：`global`、`device`、`regions.<区域名>` 三组，各是参数名到值的表；`.devsim` 不存参数，读回时靠它 | 各参数自己的单位 |
| `<det_name>.dat`, `weightingfield/<det_name>.dat`, `weightingfield/weightingfield.dat`, `last_solvable.dd`, `converted.devsim` | 网格、求解权重场的网格、权重场、出错时的状态（第 6、9、11 步）、TCAD 转换结果 | cm, V |
| `iv.csv` | IV 曲线，偏压爬升（整套新求解或 `-iv`）时写出，每个扫描点一行，按扫描次序，0 V 那一点和图上不画的离群点都在；表头 `voltage_V,current_A`，带符号，数值逐位写出双精度 | V, A |
| `contact_currents.json` | 半截面记录还包括 `measurement_mode`。每个记录偏压点的逐端口直流电流与守恒检查：`voltage_V`、`area_factor`、`unit`、`contacts`（各欧姆接触的 `electron`、`hole`、`total` 与换算后 `scaled_total_A`）、`sum`、`through`、`limit`、`ratio`、`balanced`。`floating_voltage_V` 记录浮空端口的直流电位。二维截面有 `area_factor` 时按挤出长度换算，缺少几何因子的低维场仅记录原始单位，`scaled_total_A` 为 `null` | V；`unit` 与 A |
| `cv.csv` | CV 曲线，只在整套新求解沿爬升算 CV 时写出（`-iv`、单点 `-cv` 与复用已解的节点都不写），写法同 `iv.csv`；表头 `voltage_V` 与按单位取的 `capacitance_pF`、`capacitance_pF_per_cm` 或 `capacitance_pF_per_cm2` | V，pF、pF/cm 或 pF/cm²，同 CV 图 |

### 画出的图

DEVSIM 通用路径求解的 1D、2D、3D 器件，图都存进场节点目录的 `plots/`，样式见[出图（`supports/figures`）](../supports/figures.md)。转交另一求解器的器件的输出见 [`apps/hemt`](../apps/hemt.md#输出)。

`raser field --draw TARGET [--plot-dir DIR]` 接受已解场目录及其软链接，也接受用于求解前网格检查的器件。重画已解场时，程序不会导入 `devsim`。常规场需要 `node.json` 提供坐标轴和已解偏压。对每档已记录的权重场偏压，`weightingfield/` 下每个电极目录都必须包含对应的 `Potential_<V>V.pkl`。缺少电极目录或文件时，程序会抛出 `FileNotFoundError`。HEMT 重画需要 `HEMT_TRANSPORT_IdVg.csv` 和 `HEMT_TRANSPORT_final_profile.csv`。所有图片在临时目录中绘制成功后，程序才创建目标目录并逐个替换图片和电路图软链接。

通用场图由 `field_plots.py` 读取已保存的场数据生成。每个节点按 `solved.potential` 汇总，不混合不同节点。至少两档偏压时，`plots/potential_by_bias` 和 `plots/electric_field_by_bias` 按偏压绝对值递增着色，图例保留正负号。二维和三维取中心深度剖面，横向截面取 $y$ 中点处的 $x$ 剖面。一维有非零俘获率时还生成 `plots/trapping_rate_by_bias`，电子与空穴分幅显示。每张图都有 PNG 和 PDF。

| 文件 | 内容 | 坐标单位 |
| --- | --- | --- |
| `plots/iv.png/.pdf` | IV 曲线：反向偏压（取绝对值）对漏电流（取绝对值），对数纵轴；比整条曲线的中位数低 6 个数量级以上的离群点（例如 pA 量级曲线上 0 V 的那一点）图上不画，`iv.csv` 里照旧保留；整条曲线都很小时照原样画；轴 `Reverse bias [V]`、`Leakage current [A]` | V, A |
| `plots/cv.png/.pdf` | 左：电容随反向偏压；右：$1/C^2$ 随反向偏压；纵轴单位与 CV 数值一致，横轴 `Reverse bias [V]` | V，pF、pF/cm 或 pF/cm²，以及对应的平方倒数单位 |
| `plots/doping.png/.pdf` | 一维节点的原始施主、受主浓度随深度的变化，虚线标出掺杂边界。与[器件图](device.md#输入输出文件与绘图输出)共用对数范围和零值处理，两者全零时使用线性轴 | μm，$\mathrm{cm}^{-3}$ |
| `plots/mesh.png/.pdf`, `plots/mesh_doping.png/.pdf` | DEVSIM 建网并设置掺杂后输出网格图和节点净掺杂图。外部 TCAD 导入 `-ext` 与 `sde` 器件跳过这两张图。一维不画 `mesh.png`，保留上行的施主、受主图 | μm，$\mathrm{cm}^{-3}$ |
| `plots/device_circuit_<V>V`（软链接至 `device_circuit_<V>V_<C[:12]>.png/.pdf`，附 `.json`） | 权重场（及需要场未耗尽层时的 `<V>V.undepleted.json`；无 `z` 轴或器件自带未耗尽层时只需权重场）完成后按 `field_circuit` 与 `device_circuit_of` 真实网表支路生成的器件参数等效电路原理图与参数表（复用场节点但电路参数变化时生成新 `<C[:12]>` 并更新软链接、保留旧图且场节点指纹不变；`direct_edep`、HEMT、`outer_edge_section`、无 `strips`/`pads` 合成阻性层与不含条间互容的 TCAD 重复条行导入显式跳过） | 原理图与参数表（F/pF/fF、Ω/kΩ/MΩ、Ω/sq、pF/mm²、V、K） |
| `plots/potential_<V>V`, `plots/electric_field_<V>V`, `plots/trapping_rate_<V>V`（均有 `.png/.pdf`） | 1D 每档偏压的电势 `Potential [V]`、电场 `Electric field [kV/cm]`、电子（蓝）与空穴（红）俘获率同画一张，对数纵轴 `Trapping rate [s⁻¹]`；两者全为零（无辐照）时不画俘获率；DEVSIM 场的电场图用浅灰带标出未耗尽体区（图例 `Undepleted`）；`<V>` 写成最短形式（`200.0` 写作 `200`） | μm；V、kV/cm、$\text{s}^{-1}$ |
| `plots/weighting_potential_<contact>_<V>V`, `plots/weighting_field_<contact>_<V>V`（均有 `.png/.pdf`） | 1D 每个读出电极、每档算了权重场的偏压的权重势 `Weighting potential`、权重场 `Weighting field [cm⁻¹]`；与其他图同在 `plots/`，不在 `weightingfield/<contact>/` 下 | μm；无、$\text{cm}^{-1}$ |
| `plots/potential_<V>V`, `plots/electric_field_<V>V`（均有 `.png/.pdf`） | 2D、3D 每档偏压一张，三幅并排：左为二维切面（viridis 色图，色标为该量），中为深度剖面，右为横向剖面；轴 `Potential [V]`、`Electric field [kV/cm]` | μm；V、kV/cm |
| `plots/trapping_rate_<V>V`（`.png/.pdf`） | 2D、3D 电子（蓝）与空穴（红）俘获率的深度剖面，同画一张，对数纵轴；全为零（无辐照）时不画 | μm；$\text{s}^{-1}$ |
| `plots/weighting_potential_<contact>_<V>V`, `plots/weighting_field_<contact>_<V>V`（均有 `.png/.pdf`） | 2D、3D 每个读出电极的权重势、权重场，三幅同上；轴 `Weighting potential`、`Weighting field [cm⁻¹]` | μm；无、$\text{cm}^{-1}$ |

启用 `tetrahedral_quadrature` 时，求解前的 `mesh.pkl` 还保存按四面体排列的 `cell_net`（单元重心的施主浓度减受主浓度，cm⁻³）。`mesh_doping` 在 y 中面与每个四面体相交，截面三角形沿用所属单元的浓度，保留掺杂界面的突变。旧文件没有单元值时仍按节点插值。

其他情况下，运行期与 `raser field --draw` 的 `mesh_doping` 都按节点净掺杂 $N_D-N_A$（$\mathrm{cm}^{-3}$）着色，使用[器件图](device.md#输入输出文件与绘图输出)的对称 `AsinhNorm` 和浓度刻度。一维散点图的纵轴也使用反双曲正弦刻度。二维和三维先在各区域的三角形内按实际浓度线性插值，再映射为颜色。三维优先使用最接近 $y$ 中点的节点层的共面四面体面。若有跨层四面体则在该层求交，若没有共面面片则在中点求交。规则图像网格超过 $5\times10^7$ 像素时报错。含深度的二维和三维截面沿用器件图的浅表注入判定。满足条件时，右图 `Front implants` 放大同一组插值结果的正面区域，两图共用一个色标，深度从上向下增加。

一维电场的符号约定：DEVSIM 场取边模型 `ElectricField = (Potential@n0 - Potential@n1) * EdgeInverseLength`，其中 n0、n1 是网格边沿 x 递增的两端，所以图上的 $E_x = -\mathrm{d}\psi/\mathrm{d}x$，正值指向深度增大的方向（x 从 $0$ 到 $l_z$），不取绝对值；TCAD 导入的场直接画文件里的 `ElectricField_0`（或标量 `ElectricField`），代码不翻转符号。DEVSIM 一维场的电场图另把未耗尽体区的深度区间画成浅灰色带，图例标 `Undepleted`：区间由 `conductive.undepleted_intervals` 取式 (19a) 的体区节点（多子未耗尽且 $\rho \ge 10\ \Omega\cdot\text{cm}$，电极下的重掺杂层不算），两端都是体区节点的网格区间，全耗尽时为空、图面不增加元素。

2D、3D 图的切面与剖面按 `mesh_axes` 取，轴标题写器件的轴：横向为 `x [μm]`、`y [μm]`，深度为 `Depth [μm]`。“中点”指该坐标在网格上的最小值与最大值的平均。

- 深度与 $x$ 的网格 `("z", "x")` 显示整张网格，深度剖面取在 $x$ 中点，横向剖面沿 $x$。
- 横截面网格 `("x", "y")`：切面为整张网格；没有深度，两条剖面分别沿 $x$（取在 $y$ 的中点）、沿 $y$（取在 $x$ 的中点）。
- 三维图显示经过 $y$ 中点的 $x$–$z$ 平面，深度剖面经过 $x$ 和 $y$ 中点，横向剖面沿 $x$。
- 同一偏压的电势图和电场图都在中心深度剖面上场强最大的采样深度取横向剖面。场强恒定或中心线没有有效样本时取厚度中点。标题标注实际深度。权重图仍取厚度中点。
- 权重势、权重场：深度剖面取在该读出电极各节点横向坐标的平均处，即电极正下方；拼成一行单元时即中间单元的电极。
- 剖面和 3D 切面上的值在网格单元上线性插值得到。
- 每条剖面有一行小标题，写它取在哪里，如 `x = 29.0 μm`、`Depth = 25.0 μm`；3D 的切面写 `y = <值> μm`。
- 切面纵横比：横截面网格 `("x", "y")`，或绘图两轴跨度均为正时 `max(dx, dy) / min(dx, dy) <= 4` 的切面，设为等比例（`equal`）；更细长的纵深切面保持自动拉伸，避免器件厚度方向被压扁。
- 一幅图里的值起伏不到其中绝对值最大者的 1% 时，纵轴（切面为色标）从 0 画起，不贴着数据缩放，免得网格上的数值噪声看着像场的起伏。多偏压电势和电场对比图按同一面板上全部曲线的有限值共同判定。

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
- [26] J. W. Slotboom, H. C. de Graaff, “Measurements of Bandgap Narrowing in Si Bipolar Transistors”, Solid-State Electronics 19 (1976) 857, doi:10.1016/0038-1101(76)90043-5
- [27] J. W. Slotboom, “The $pn$-product in silicon”, Solid-State Electronics 20 (1977) 279, doi:10.1016/0038-1101(77)90108-3
- [28] O. C. Zienkiewicz, J. Z. Zhu, “A simple error estimator and adaptive procedure for practical engineering analysis”, Int. J. Numer. Methods Eng. 24 (1987) 337, doi:10.1002/nme.1620240206
- [29] M. Kantner, “Generalized Scharfetter–Gummel schemes for electro-thermal transport in degenerate semiconductors using the Kelvin formula for the Seebeck coefficient”, J. Comput. Phys. 402 (2020) 109091, doi:10.1016/j.jcp.2019.109091, arXiv:1911.00377, 附录 C
