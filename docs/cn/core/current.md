# 载流子漂移与感应电流（`core/current`）

`src/raser/core/current/` 承接 [能量沉积](deposit.md) 给出的电子-空穴对及产生坐标、时刻，以及 [器件场](field.md) 提供的电场、掺杂、导电标志、俘获率与权重电势。该包模拟载流子团簇的漂移、扩散、俘获与雪崩倍增，计算各读出电极上的时域感应电流与净感应电荷，并写出 `current.h5` 文件（多位置实验为 `current.<位置>.h5`；另提供激光脉冲卷积与无场像素纯扩散收集接口）。输出的电流波形交给 [电子学读出](readout.md)，净感应电荷与初始对数交给 [统计分析](analysis.md)。

多排器件的 `channel_names` 按排、再按条编号命名，索引为排号乘以每排条数再加条号（均从零开始）。中央漂移的时间估计在排中点采样，深度以场域为准。沉积总对数保留整片记录，`sensitive_pairs` 只计入场域内参与漂移的对数。对数恰为 `0` 的沉积不拆分、不建团簇，不占漂移的场查询与随机数，但仍计入总对数，其产生时刻仍参与定窗；全部为 `0` 对的事例照常输出，波形为空。 多排条区按截面边界划分粒子步，再在各个覆盖段内检查导电性。每段按长度分配电子空穴对。场区外的沉积仍计入事例总数。漂移或扩散离开当前排的横向或纵向覆盖范围时，该团簇在边界内侧停止，保留到此为止的感应电荷。程序在 `carriers_without_field` 中记录缺少场解的载流子数，出生时就缺少场解的每对计两个，漂移途中离开的团簇按当时剩余数量计算。其他沉积和后续事例继续处理。

## 物理

### 漂移

半导体中的电子和空穴在电场作用下获得与电场共线的平均漂移速度，空穴沿电场方向运动，电子逆电场方向运动。代码中按局部场强、温度与净掺杂浓度求取迁移率，漂移速度为：

$$\mathbf{v}(\mathbf{r}) = \pm \mu\bigl(T,\, N_{\text{eff}}(\mathbf{r}),\, E(\mathbf{r})\bigr)\,\mathbf{E}(\mathbf{r}) \tag{1}$$

其中：

- $\mathbf{v}$：载流子漂移速度，$\text{cm/s}$（推进位置坐标 $\mathbf{r}$ [$\mu\text{m}$] 时乘以换算因子 $10^4\ \mu\text{m/cm}$）；
- 正号对应空穴，负号对应电子；
- $\mathbf{E}(\mathbf{r})$：位置 $\mathbf{r}=(x, y, z)$（$\mu\text{m}$）处的电场强度矢量，$\text{V/cm}$，$E = |\mathbf{E}|$ 为其模长；
- $T$：器件温度，$\text{K}$；
- $N_{\text{eff}}(\mathbf{r})$：位置 $\mathbf{r}$ 处的有效净掺杂浓度，$\text{cm}^{-3}$；
- $\mu$：载流子迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$。

迁移率由 `Material(material, mobility_model=mobility_model).cal_mobility` 计算，具体参数化见 [model.md](model.md)，与场求解是同一个式子。迁移率模型按名字注册，器件文件用可选键 `mobility_model` 选用；每种材料有缺省选用的模型：Si 为 `"Selberherr"`，SiC（4H-SiC）为 `"Das"`，Diamond 为 `"Pernegger"`。`core/current` 中的漂移（`drift_all`）、超时估算（`max_drift_time_of`）与惰性预筛窗长余量估算（`drift_window_margin_of`，器件给出 `max_drift_time_ns` 时直接取该值，否则共用同一零扩散厚度穿越时间积分 $(t_e, t_h)$，雪崩器件取 $2(t_e + t_h)$、非雪崩器件取 $2\max(t_e, t_h)$）均按器件选用的模型求迁移率（未指定时回退材料缺省模型）。半导体载流子漂移输运见文献 [1]。

### 扩散

载流子在晶格热运动中发生随机散射，在空间产生扩散展宽。扩散系数由非简并条件下的 Einstein 关系给出，时间间隔 $\Delta t$ 内每个坐标轴上的位移服从零均值高斯分布：

$$D = \frac{\mu k_B T}{e} \tag{2}$$

$$\sigma = 10^{4}\sqrt{2 D \Delta t} \tag{3}$$

其中：

- $D$：扩散系数，$\text{cm}^2/\text{s}$；
- $\mu$：载流子迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$（有场漂移中为当前场强下的迁移率；无场纯扩散收集中为零场电子迁移率 $\mu_n(T, N_{\text{eff}}, 0)$）；
- $k_B/e$：玻尔兹曼常数与元电荷之比，取 CODATA 2018 值 $8.617333262\times 10^{-5}\ \text{eV/K}$（数值上等于 $k_B/e$，单位 $\text{V/K}$）；
- $T$：器件温度，$\text{K}$；
- $\Delta t$：时间步长，$\text{s}$；
- $\sigma$：单步内每个坐标轴方向高斯随机位移的标准差，$\mu\text{m}$（$10^4$ 为 $\mu\text{m/cm}$ 换算因子）。

局限：在有场漂移（`drift.py`）和无场纯扩散（`diffusion.py`）中，整个载流子团簇均作为单个载流子施加同一随机位移，不展开团簇内部的扩散展宽。Einstein 关系见文献 [2]。

### 俘获

受辐照半导体中的深能级缺陷在载流子输运过程中俘获自由载流子，使团簇中仍参与感应的存活载流子数按指数衰减。沿漂移轨迹 $\mathbf{r}(t')$ 积分局部俘获率，时刻 $t$ 的存活载流子数为：

$$N(t) = N_0 \exp\!\left(-\int_{t_0}^{t} \Gamma\bigl(\mathbf{r}(t')\bigr)\,dt'\right) \tag{4}$$

其中：

- $N(t)$：时刻 $t$（$\text{s}$）团簇尚未被俘获的带符号载流子数（无量纲）；
- $N_0$：初始时刻 $t_0$（$\text{s}$）的带符号载流子数（无量纲）；
- $\Gamma(\mathbf{r})$：位置 $\mathbf{r}$（$\mu\text{m}$）处的载流子俘获率，$\text{s}^{-1}$，由 [field.md](field.md) 的 `DevsimField.get_trap_e`（电子）与 `DevsimField.get_trap_h`（空穴）提供。

俘获与寿命衰减由下列器件键决定，键的写法见[器件文件读取的键](#器件文件读取的键)：

- `enable_trapping` 为真时按场的俘获率 $\Gamma$ 俘获，为假时 $\Gamma = 0$；与 `irradiation_model` 的名字无关。键没写时沿用原规则：`irradiation_model` 非 `None` 即俘获，否则不俘获。
- `enable_lifetime_decay` 为真时再加有限寿命衰减，电子、空穴的寿命 $\tau$ 取 `electron_lifetime`、`hole_lifetime`（$\text{s}$），两个键都须写；缺省为假。
- `trapping_model` 块给出 `mode`、俘获率倍率与空间涨落；缺省为 `"deterministic"`、倍率 $1$、无空间涨落。在器件顶层或 `trapping_model` 内使用已废弃的 `electron_release_time` 或 `hole_release_time`，加载器均会抛出 `ValueError`。说明键的处理见[器件文件加载规则](device.md#器件文件查找与读取)。

一个载流子被移出自由运动的总速率为

$$\Lambda(\mathbf{r}) = s\, f(\mathbf{r})\, \Gamma(\mathbf{r}) + \frac{1}{\tau}$$

其中 $s$ 为 `trapping_rate_scale` 中该种载流子的倍率（缺省 $1$），$f(\mathbf{r})$ 为空间涨落因子（未开启时为 $1$），$1/\tau$ 仅在 `enable_lifetime_decay` 为真时计入；`enable_trapping` 为假时第一项为 $0$。从场读到的原始俘获率、倍率 $s$ 与空间涨落因子 $f(\mathbf{r})$ 在相乘前各自校验为有限且 $\ge 0$，任一不满足即抛出 `ValueError`，标量须为实数，拒绝时间间隔类型。因此倍率取 $0$ 时负的原始俘获率仍会被拒绝。

`mode` 为 `"deterministic"`（缺省）时，存活数是平均值，即式 (4) 中以 $\Lambda$ 代替 $\Gamma$：$N(t) = N_0 \exp\!\left(-\int \Lambda\, dt'\right)$。

`mode` 为 `"stochastic"` 时，团簇按 $n = \max(\mathrm{round}(|N_0|), 1)$ 个载流子逐个抽样，每个电荷为 $N_0 / n$。该模式仅计单向俘获与有限寿命损失（不提供沿原未俘获轨迹的释放）：在每一步时长 $\Delta t$ 内，仍在运动的载流子按概率 $1 - e^{-\Lambda \Delta t}$ 以二项抽样离开自由运动，离开的载流子不再返回。

某步用于感应电流的步内平均权重取该步开始与结束时运动载流子数的平均乘以单个载流子电荷，而步末剩余数取该步结束时的运动载流子数乘以单个载流子电荷，与确定性模式区分步内平均与步末剩余的约定一致。

空间涨落（`trapping_model.spatial_variation`，`enabled` 为真时）把 $f$ 写成界面增强与体涨落之积：

$$f(\mathbf{r}) = \left[1 + (F - 1)\, e^{-d/\lambda}\right]_{d \le d_0} \cdot \exp\!\left(\sigma g_c - \frac{\sigma^2}{2}\right)$$

其中 $d = \min(z, l_z - z)$ 为到两个接触面的距离（$\mu\text{m}$），$d_0$、$\lambda$、$F$ 为 `interface` 的 `depth_um`、`profile_um`、`factor`（电子、空穴各一个；$d > d_0$ 时第一个因子为 $1$）；$\sigma$ 为 `lognormal_sigma`，$g_c$ 为边长 `cell_size_um` 的立方体单元 $c$ 的标准正态数。$\exp(\sigma g - \sigma^2/2)$ 的均值为 $1$，不改变平均俘获率。同一单元内的 $g_c$ 固定，与团簇到达的先后无关。

随机数都从按[随机种子树](#随机种子树)的规则派生的生成器中取：随机模式用子过程标签 `("trap", "electron")`、`("trap", "hole")`；单元的 $g_c$ 取自 `derive_seed(spatial_seed, "trap_cell", spatial_variation.seed, i, j, k)` 的第一个高斯数，`spatial_seed` 与 `seed` 的取法见该节。同一作业种子下结果可复现；`seed_generators` 重新播种后全部重新抽取。

代码里空间涨落与界面相关键均无缺省值：开启对应功能时须在器件文件中写全。

深能级缺陷俘获动力学见文献 [3]，辐照硅探测器中有效俘获率与指数存活模型见文献 [4]。

### Shockley-Ramo 感应

运动电荷在任一读出电极上感应的瞬时电流由 Shockley-Ramo 定理给出。将目标电极电势置 $1$、其余电极置 $0$ 并去除空间电荷所得的无量纲解为该电极的权重电势 $\phi_w(\mathbf{r})$，对应权重电场 $\mathbf{E}_w = -\nabla \phi_w$，瞬时感应电流与步间感应电荷为：

$$i(t) = -q\,\mathbf{v}(t)\cdot\mathbf{E}_w\bigl(\mathbf{r}(t)\bigr) \tag{5}$$

$$\Delta Q = \int_{t_1}^{t_2} i(t)\,dt = q\,\bigl[\phi_w(\mathbf{r}_2) - \phi_w(\mathbf{r}_1)\bigr] \tag{6}$$

其中：

- $i(t)$：电极上的瞬时感应电流，$\text{A}$；
- $q = N e_0$：团簇所带电荷，$\text{C}$（$N$ 为带符号载流子数，空穴取正、电子取负；元电荷取 CODATA 2018 值 $e_0 = 1.602176634\times 10^{-19}\ \text{C}$）；
- $\mathbf{v}(t)$：载流子速度，$\text{cm/s}$；
- $\mathbf{E}_w(\mathbf{r})$：权重电场，$\text{cm}^{-1}$；
- $\phi_w(\mathbf{r})$：无量纲权重电势（代码注释中亦记为 $U_w$），由 `DevsimField.get_w_p` 给出并截断于 $[0, 1]$；
- $\Delta Q$：团簇在 $[t_1, t_2]$（$\text{s}$）内由 $\mathbf{r}_1$ 移动至 $\mathbf{r}_2$（$\mu\text{m}$）在该电极上感应的电荷，$\text{C}$。

代码实际采用电势差形式式 (6) 逐计算步累加感应电荷。Shockley-Ramo 定理见文献 [5, 6]。

### 碰撞电离倍增

在高电场区域，载流子获得足够动能通过碰撞电离产生次级电子-空穴对。沿漂移方向单位路程上的载流子数增长率由局部碰撞电离系数决定：

$$\frac{dN}{ds} = \alpha(E, T)\,N \tag{7}$$

其中：

- $N$：载流子数（无量纲）；
- $s$：载流子沿电场漂移方向经过的路程，$\text{cm}$（由位置坐标 $\mu\text{m}$ 乘以 $10^{-4}\ \text{cm}/\mu\text{m}$ 换算）；
- $\alpha(E, T)$：碰撞电离系数，$\text{cm}^{-1}$（电子记 $\alpha_n$，空穴记 $\alpha_p$）；
- $E$：局部电场模长，$\text{V/cm}$；$T$：器件温度，$\text{K}$。

多维场（`local_path`）沿原生电子和空穴的路径分别做确定性的单程积分。一维平板器件（`planar_integral`）同时计入电子与空穴的双向电离反馈。以峰值场所在同号非零段的电子出射面为起点 $b$（该段峰值场强处 $E_z > 0$ 时取段的小深度端 $z_0$，$E_z < 0$ 时取段的大深度端 $z_M$），沿从 $b$ 指向该段另一端的深度坐标 $z \in [0, W]$（$\text{cm}$，$W$ 为该段的深度跨度），在深度 $z$ 处产生一对电子-空穴所对应的稳态倍增因子 $M(z)$ 与净增对数（净增益）$G(z)$ 为：

$$K(z) = \exp\!\left(\int_{0}^{z} \bigl[\alpha_n(z') - \alpha_p(z')\bigr]\,dz'\right) \tag{8}$$

$$G(z) = M(z) - 1 = \frac{K(z)}{1 - \int_{0}^{W} \alpha_p(z')\,K(z')\,dz'} - 1 \tag{9}$$

其中：

- $K(z)$：无量纲深度因子；
- $\alpha_n(z'), \alpha_p(z')$：深度 $z'$ 处的电子与空穴碰撞电离系数，$\text{cm}^{-1}$；
- $\int_{0}^{W} \alpha_p(z')\,K(z')\,dz'$：击穿积分（无量纲，记为 $I_{\text{bd}}$），当该值 $\ge 1$ 时器件雪崩击穿；
- $M(z)$：总倍增因子（无量纲），$G(z)$ 为每对原生电子-空穴额外产生的次级对数（`planar_gain_at` 返回值）。

式 (9) 中的 $G(z)$ 给出在任意深度 $z \in [0, W]$ 处产生电子-空穴对时的净增益。在同号非零段的两端处，$G(z)$ 分别取：靠近电子出射面 $b$ 处的

$$G(b) = \frac{1}{1 - I_{\text{bd}}} - 1 = \frac{I_{\text{bd}}}{1 - I_{\text{bd}}}$$

（对应空穴从 $b$ 出发穿过整个同号非零段，当 $\alpha_p > 0$ 时非零）与该段对侧端的 $G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$（对应电子从该端出发穿过整段，当 $\alpha_n > 0$ 时非零）。体区主倍增载流子从该段中远离增益层的一端出发、向增益层漂移并穿过它，`planar_gain` 返回它在该端的 $G$；另一种载流子则从增益层所在的段端出发穿过增益层，得到该段另一端的 $G$。两者分别对应 $G(b)$ 与 $G(\text{opposite})$ 之一，具体见下表。

$E_z > 0$ 时电子向小 $z$ 漂移、$b = z_0$；$E_z < 0$ 时电子向大 $z$ 漂移、$b = z_M$，$z_0$ 与 $z_M$ 为峰值场所在同号非零段的两端。增益层在该段前半侧（$z_{m^*} + z_{m^*+1} \le z_0 + z_M$）或后半侧时，四种组合如下表（$z_{\text{gain}}$ 为增益层中心深度，$z < z_{\text{gain}}$ 为靠近 $z_0$ 的一侧）：

| 峰值场方向 | 增益层位置 | 电子出射面 $b$ | 体区主倍增载流子 `planar_gain_carrier` 与穿过方向 | 另一种载流子从增益层所在面穿过的方向与净增益 |
| --- | --- | --- | --- | --- |
| $E_z > 0$ | 前半侧 | $z_0$ | 电子（$-1$），从 $z > z_{\text{gain}}$ 的体区向 $-z$ 穿过，$G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ | 空穴从 $z_0$ 向 $+z$ 穿过，$G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ |
| $E_z > 0$ | 后半侧 | $z_0$ | 空穴（$+1$），从 $z < z_{\text{gain}}$ 的体区向 $+z$ 穿过，$G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ | 电子从 $z_M$ 向 $-z$ 穿过，$G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ |
| $E_z < 0$ | 前半侧 | $z_M$ | 空穴（$+1$），从 $z > z_{\text{gain}}$ 的体区向 $-z$ 穿过，$G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ | 电子从 $z_0$ 向 $+z$ 穿过，$G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ |
| $E_z < 0$ | 后半侧 | $z_M$ | 电子（$-1$），从 $z < z_{\text{gain}}$ 的体区向 $+z$ 穿过，$G(\text{opposite}) = K(W)/(1 - I_{\text{bd}}) - 1$ | 空穴从 $z_M$ 向 $-z$ 穿过，$G(b) = I_{\text{bd}}/(1 - I_{\text{bd}})$ |

一维稳态双载流子倍增积分见文献 [7]。碰撞电离系数由 `Material(material, avalanche_model=avalanche_model).cal_coefficient` 提供，与场求解是同一个式子，具体公式与参数见 [model.md](model.md)，支持四种模型：

- `"vanOverstraeten"`（Si 缺省）：van Overstraeten–de Man 分段 Chynoweth 定律 [8]（$1.75\times 10^5\ \text{V/cm}$ 以下平滑外推，仅 $E \le 10^3\ \text{V/cm}$ 处截零以防除零）；温度因子 $\gamma(T)$ 基于 Crowell & Sze [12] 的声子平均自由程关系（$\hbar\omega = 0.063\ \text{eV}$）由 $a, b \propto 1/\lambda$ 推导，详见 [model.md](model.md)。
- `"Okuto"`（Si）：Okuto–Crowell 模型，场强不高于 $1.0\times 10^4\ \text{V/cm}$ 时置零 [9]（原文拟合有效场强为 $1\text{–}10\times 10^5\ \text{V/cm}$，$1.0\times 10^4\text{–}1.0\times 10^5\ \text{V/cm}$ 平滑外推，详见 [model.md](model.md)）。
- `"Hatakeyama"`（4H-SiC 缺省）：Hatakeyama 各向异性模型，按相对 $\langle 0001\rangle$ 偏向 $\langle 11\bar{2}0\rangle$ 的 $4^\circ$ 偏轴角计算，场强不高于 $10^4\ \text{V/cm}$ 时置零 [10, 11]；经光学声子能量 $\hbar\omega = 0.19\ \text{eV}$ 引入的温度因子，物理来源见 [12]，取值见 [13]（原文只对电子给出，代码对空穴也取这个值）。
- `"Thornber"`（4H-SiC）：Thornber 形式，取 Konstantinov 的 4H-SiC 参数，式子见 [model.md](model.md) 式 (17)。

## 算法

### 随机种子树

一次作业在 `seed_generators(seed)` 设定作业种子，`current_seed()` 返回它（未设时为 `None`）。种子由 `numpy.random.SeedSequence` 透明派生为 $[1, 2^{63}-1]$ 的 63 位正整数，不再使用哈希：整数按符号、字符串按字节长度无歧义编码后作熵。事例与子过程两层派生为

$$\text{ev} = \texttt{event\_seed}(\text{slice\_seed},\ \text{event}), \qquad \text{sub} = \texttt{subprocess\_seed}(\text{ev},\ \text{tag}_1, \dots)$$

其中 `slice_seed` 为作业种子，`event` 为事例号。每个子过程用 `generator_for_seed(sub)` 构造基于 64 位 `numpy.random.Generator`（PCG64）的独立生成器（不依赖 PyROOT，也不受 32 位种子上限约束），所以同一事例的不同子过程互不影响，不同事例的同一子过程也互不影响；`diffusion=False` 时不构造漂移的子过程生成器。

| 子过程 | 标签 | 用于 |
| --- | --- | --- |
| 原生漂移扩散 | `("drift", "electron")`, `("drift", "hole")` | `advance` 与一维平板向量化路径 `drift_planar_1d` 的单步高斯位移 |
| 增益漂移扩散 | `("gain_drift", "electron")`, `("gain_drift", "hole")` | 增益团簇的单步高斯位移 |
| 随机俘获 | `("trap", "electron")`, `("trap", "hole")` | `_stochastic_survivors`（经 `survivors_and_ends` 调入；`stochastic_survivors` 留作脚本接口）的俘获与寿命抽样 |
| 增益随机俘获 | `("gain_trap", "electron")`, `("gain_trap", "hole")` | 增益团簇的随机俘获 |
| 纯扩散 | `("diffusion",)` | `collect_by_diffusion` 的二维随机游走 |
| 空间涨落单元 | `derive_seed(spatial_seed, "trap_cell", spatial_variation.seed, i, j, k)` | 单元 $g_c$ 的第一个高斯数 |

`write_induced_currents`、`write_laser_currents`（命令行流程不调用，供只算电流、不落 `deposit.h5` 的脚本与测试直接使用）与 `write_laser_deposit_currents` 在给定 `seed` 时以它为作业种子 `slice_seed`，否则取 `current_seed()`，并在改动已有输出文件之前校验 `slice_seed` 为不超过 `2**63 - 1` 的正整数；`current.h5` 的文件属性 `seed` 与数据集 `event_seed` 以明文 `int64` 记下实际取用的整数。高级用户不调用 `seed_generators`，在相同代码版本下直接把文件里的 `event_seed` 传给 `CalCurrent(..., seed=ev_seed)` 即可逐位复现该事例（一维平板器件开启扩散时，向量化快路径在单极性内按步同步抽取高斯样本，不保证与旧版逐簇抽取顺序跨代码版本逐位一致；`current` 环节版本号保持 `3`）。激光沉积按宽度升序分组：第 0 组使用事例种子，第 `k >= 1` 组使用 `subprocess_seed(ev_seed, "width", k)`，各组均以作业种子为 `spatial_seed`；复现多宽度事例时须分别按各组种子计算并叠加。显式传入 `seed` 而省略 `spatial_seed` 时，`spatial_seed` 固定取该 `seed`，不再读取进程全局 `current_seed()`；带空间涨落的单事例复现须显式传 `spatial_seed=文件属性 seed`。

### 内置常数

下表列出 `drift.py`、`cal_current.py` 与 `diffusion.py` 中的全部内置物理常数与数值步长参数。它们是模块常量，器件文件里没有对应的键；步长按器件维度取表中的值；时间窗由漂移结果定（见“感应电荷分箱”一节开头），`max_drift_time` 由器件文件的键或估计给出（见“单步推进与停止条件”第 1 步）：

| 常数名 | 1D（或器件 `mesh` 段的二维网格位于横向 $x$-$y$ 平面，即 `mesh.plugin` 为真） | 2D / 3D | 单位 | 定义位置与含义 |
| --- | --- | --- | --- | --- |
| `t_bin` | `5e-12` | `10e-12` | $\text{s}$ | current 的输出时间步：感应电流时间箱宽度（文件属性 `dt`） |
| `delta_t` | `2e-12` | `5e-12` | $\text{s}$ | 载流子单步漂移时间步长 $\Delta t$ |
| `min_intensity` | `1` | `1` | $\text{V/cm}$ | 停止漂移的最低场强阈值（`"low_field"`） |
| `max_drift_time` | 由键或估计给出 | 由键或估计给出 | $\text{s}$ | 单团簇最大漂移时长上限（`"time_out"`），取自器件文件的 `max_drift_time_ns`，未给时按器件估计，见“单步推进与停止条件”第 1 步 |
| `depth_step` | `0.1` | `0.1` | $\mu\text{m}$ | `drift.py` 中估计 `max_drift_time` 时沿每条深度线取场的步长 |
| `margin` | `10` | `10` | 无量纲 | `drift.py` 中估计 `max_drift_time` 的放大系数，即式 (13) 的 $10$ |
| `PULSE_LEFT_OUT` | `1e-9` | `1e-9` | 无量纲 | `cal_current.py` 中激光脉冲卷积核截取的伸展之外允许留下的脉冲份额 |
| `kboltz` | `8.617333262e-5` | `8.617333262e-5` | $\text{eV/K}$ | `drift.py` 中热扩散使用的 CODATA 2018 玻尔兹曼常数（数值等于 $k_B/e$ [$\text{V/K}$]） |
| `e0` | `1.602176634e-19` | `1.602176634e-19` | $\text{C}$ | `drift.py` 中 Shockley-Ramo 感应电荷使用的 CODATA 2018 元电荷 |
| `edge_sampling` | `0.05` | `0.05` | $\mu\text{m}$ | `split_at_conductor_edges` 探测导电边界的默认采样间距 |
| `edge_tolerance` | `1e-4` | `1e-4` | $\mu\text{m}$ | `split_at_conductor_edges` 二分定位导电边界的默认容差 |
| `BOLTZMANN` | `8.617333262e-5` | `8.617333262e-5` | $\text{eV/K}$ | `diffusion.py` 中纯扩散使用的 CODATA 2018 玻尔兹曼常数 |
| `ELEMENTARY_CHARGE` | `1.602176634e-19` | `1.602176634e-19` | $\text{C}$ | `diffusion.py` 中换算电流与电荷使用的 CODATA 2018 元电荷 |
| `ELECTRON_CHARGE` | `1.602176634e-19` | `1.602176634e-19` | $\text{C}$ | `draw.py` 中把收集电荷换算为电子数使用的 CODATA 2018 元电荷 |

### 时间窗、时间箱与初始团簇筛选

单个事例进入 `CalCurrent` 后按以下步骤初始化：

1. **选取档位**：若器件 `mesh` 段的二维网格位于横向 $x$-$y$ 平面（即 `mesh.plugin` 为真，`my_d.is_plugin()` 返回 `True`），取 `t_bin[1]`、`delta_t[1]`；否则按 `my_d.dimension` 取对应档位。
2. **窗在漂移之后确定**：此时不定时间窗。全部团簇漂移到停止之后，再按“感应电荷分箱”一节开头的式 (10)、(11) 定 $t_{\text{start}}$、$n_{\text{bin}}$ 与 $t_{\text{end}}$。
3. **确定读出电极名**：电流文件的通道名由 `channel_names(my_d)` 给出（带 `resistive_layer` 的器件，通道是 RC 格点，与[金属焊盘](device.md#物理电极与输出)是两张表）。若 `read_out_contact` 长度等于 `read_ele_num`，取各项 `"name"`；若长度为 `1`，生成 `"<name>1"` 至 `"<name><read_ele_num>"`；其余情况抛出 `ValueError`。单个带 `"name"` 的重复电极在初始化时不生成名字，首次读取 `electrodes` 时才生成，结果相同。
4. **统计总对数并筛选空间位置**：将全部输入 `ionized_pairs` 之和记为 `pairs`。随后仅保留同时满足以下条件的沉积步 $(x, y, z, t)$：
   - 位于器件边界内：$0 \le x \le l_x$、$0 \le y \le l_y$、$0 \le z \le l_z$；
   - 位于居中电极阵列投影范围内（[器件模型](device.md#物理电极与输出)的 `electrode_under`）：对 $x$、$y$ 轴分别令首电极左边界 $u_{\text{first}} = (l_u - N_u p_u)/2$，计算电极索引 $i_u = \lfloor (u - u_{\text{first}})/p_u \rfloor$（最远边界 $u = u_{\text{first}} + N_u p_u$ 归入 $N_u - 1$），要求 $0 \le i_x < N_x$ 且 $0 \le i_y < N_y$。阵列投影外的护边沉积计入 `pairs`，但不启动漂移。
5. **统计灵敏对数并启动漂移**：在通过筛选的沉积步（以及切分后的子段）中，将满足 `not my_f.get_conductive(x, y, z)` 的对数之和记为 `sensitive_pairs`。将通过筛选的各步分别以 `-n_pairs` 与 `+n_pairs` 构造电子与空穴团簇，先将全部电子团簇漂移至停止，再将全部空穴团簇漂移至停止（各子过程随机流独立）。当同时满足以下条件时，分派至一维平板向量化快路径 `drift_planar_1d`：场对象精确为 `DevsimField` 且 `axes == ("z",)`、`placement` 为无折叠、无平移且无 `valid_um` 的标准放置、单排器件（`layout_rows(my_d)` 为空）、实例 `__dict__` 未覆写 `get_e_field`、`get_doping`、`get_conductive` 或 `get_w_p`、电势与掺杂为严格递增的一维 `_Linear1D` 表且导电网格端点节点唯一，且迁移率为内置 `Material.cal_mobility`；其余情形分派至标量 `advance` 路径（通过 `DEBUG` 日志记录原因）。标量路径在单极性内逐簇完整漂移至停止；一维向量化快路径在 `diffusion=True` 时仍保持全部电子先于空穴、各子过程随机流独立，并在单极性内按步同步推进、每步按活跃团簇下标升序抽取 `(n_active, 3)` 高斯样本（`diffusion=False` 时不访问随机流，两条路径数值等价）。

对于横跨导电区与耗尽区边界的粒子步，辅助函数 `split_at_conductor_edges(start, middle, pairs, conducts, spacing, tolerance)` 先还原步末点 $\mathbf{r}_{\text{end}} = 2\mathbf{r}_{\text{mid}} - \mathbf{r}_{\text{start}}$，以不大于 `spacing`（默认 `0.05` $\mu\text{m}$）的间距采样 `conducts(x, y, z)`，对导电状态发生跳变的相邻采样区间用二分法细化至长度 $\le$ `tolerance`（默认 `1e-4` $\mu\text{m}$），将整步切分为若干子段并按各段长度比例分配对数、置于子段中点。局限：厚度小于 `spacing` 的导电层可能未被采样命中而漏检。

`CalCurrent` 按位置逐一配对 `track_position` 与 `ionized_pairs`，两者长度不同时抛 `ValueError`；在任何几何比较之前，位置不是四个有限值 $(x, y, z, t)$ 时抛 `ValueError`（`not at a finite (x, y, z, t)`），对数为布尔、复数、`np.timedelta64`、`None` 等非实数，或为非有限、负值时抛 `ValueError`（`pairs must be finite and not negative`；坐标为 `None` 等非实数时同样抛 `not at a finite (x, y, z, t)`），通过后坐标与对数统一转为 `float64` 再求和、切分并以 `-n_pairs` 构造电子团簇，无符号整数对数因此不会取负回绕，不让 `NaN` 坐标像器件外的点一样被筛掉而其对数仍计入 `pairs`；有限而越出器件的位置仍按下述几何筛选计入 `pairs`、不参与漂移。`CalCurrent` 接受可选关键字参数 `step_starts`：与 `track_position` 等长的列表，元素为每一步的起点 `(x, y, z)` [$\mu\text{m}$] 或 `None`。长度不一致时抛出 `ValueError`；非 `None` 的起点不是三个有限实数（含布尔、复数、`np.timedelta64`、`None` 分量、`NaN`、`inf` 或分量个数不为 3）时同样抛 `ValueError`（`does not start at a finite (x, y, z)`），通过后与中点一样转为 `float64` 再切分，低精度起点因此不会把切分点舍入到边界上；元素为 `None` 的步保持原样，整步按其中点判断是否导电。提供了起点时，`CalCurrent` 在筛选与建簇之前对每一步（多排条形器件为每个有场的子段）调用 `split_at_conductor_edges(start, (x, y, z), n_pairs, my_f.get_conductive)`，每个子段沿用原步的产生时刻 $t$，分别做器件边界与电极阵列投影筛选，并按子段中点统计 `sensitive_pairs`；`pairs` 仍为输入总对数，各子段对数之和等于原步对数。起点与中点重合的零长步不切分，返回原来的单段并保留全部对数，不做除零运算。`write_induced_currents` 在事例同时带 `x_start`、`y_start`、`z_start` 时按步传 `list(zip(x_start, y_start, z_start))`；三列全无时传 `None`，只有一部分时抛出 `ValueError` 并写明缺哪一列，不静默退回按中点判断。激光沉积的起点与位置重合，零长步不切分；`CalCurrentLaser` 直接构造时不传 `step_starts`。

`deposits_in(record, detector)` 只保留 `record.detector` 等于给定名的沉积步，并按保留索引一并保留可选列 `pairs`、`x_start`、`y_start`、`z_start`、`t_fwhm`、`track_id`、`parent_id`、`pdg`（原记录中为 `None` 的列仍为 `None`），不静默丢列。`write_induced_currents` 把直接传入的 `events` 先物化为列表，检查、筛选与写出共用这一份，迭代器与同内容的列表写出相同结果，空迭代器与空列表同样抛 `ValueError`；在按 `detector` 调用 `deposits_in` 之前，先对每个事例（含直接传入的 `events`）调用 `deposit/deposits.py` 的 `check_event`，与 `write_deposits` 同样检查各列长度、`x`、`y`、`z`、`t`、`e`、`pairs` 的有限性与 `pairs` 非负，失败时抛 `ValueError` 且不写 `currents_path`，筛选因此不会掩盖原始事例中长度不符的列。

### 单步推进与停止条件

标量路径下，单个团簇从 $(\mathbf{r}_0, t_0)$ 出发，在 `drift` 循环中反复调用 `advance` 直至 `reason` 非空；符合上述条件的一维平板场走向量化快路径 `drift_planar_1d`，对同极性全部活跃团簇按步同步执行相同的推进与停止判定。每一步按以下严格顺序执行：

1. **超时判定（`"time_out"`）**：`advance` 先校验 `delta_t` 为正有限数、`max_drift_time` 为有限数（否则抛出 `ValueError`），并计算统一截止时刻 $t_{\text{stop}} = t_0 + \text{max\_drift\_time}$ 与剩余时长 $t_{\text{stop}} - t$。若 $t_{\text{stop}} - t \le 0$，立即停止并记 `reason = "time_out"`。`max_drift_time`（$\text{s}$）由器件文件的键 `max_drift_time_ns`（$\text{ns}$，乘 $10^{-9}$ 换算）给出；器件文件给了就用它，没给时按器件估计。`max_drift_time_ns` 不是正的有限数时抛出 `ValueError`：`"max_drift_time_ns of <det_name> must be a positive finite number in ns, not <value>"`。估计取电子、空穴各自走完整个厚度的漂移时间的较大者的 $10$ 倍：

   $$T_c = \max_{(x,y)\in S} 10^{-4}\int_{\{z \in [0,\, l_z]\,:\ E(x,y,z) > E_{\min}\}} \frac{dz}{\mu_c\bigl(T,\, N_{\text{eff}}(x,y,z),\, E(x,y,z)\bigr)\,E(x,y,z)} \tag{12}$$

   $$T_{\text{est}} = 10\,\max(T_e,\, T_h) \tag{13}$$

   其中 $T_c$（$\text{s}$）是载流子 $c$（电子记 $e$，空穴记 $h$）走完整个厚度的漂移时间；积分沿横向采样坐标 $(x,y)$ 的深度方向，采样集合 $S$ 为：一维器件只取中心 $(l_x/2,\, l_y/2)$，二维器件取 $x = l_x/4,\, l_x/2,\, 3l_x/4$ 三条，三维器件再乘 $y$ 的三个同样位置（最多 $3\times3$ 条），每条线各算 $T_c$ 后取最大值；$z$（$\mu\text{m}$）从 $0$ 到 $l_z$，$10^{-4}$ 为 $\text{cm}/\mu\text{m}$ 换算因子；$E(x,y,z)$ 为该线上的场强模长（$\text{V/cm}$），$N_{\text{eff}}(x,y,z)$ 为局部净掺杂（$\text{cm}^{-3}$）；$E_{\min}$ 为上表的 `min_intensity`，只积 $E(x,y,z) > E_{\min}$ 的部分，低于它载流子本来就停下；$\mu_c$（$\text{cm}^2/(\text{V}\cdot\text{s})$）为该载流子在本器件迁移率模型、温度和局部掺杂下的迁移率；$T_{\text{est}}$（$\text{s}$）为估计值。系数 $10$ 用来覆盖扩散、横向路径和增益载流子的额外路程，所有采样线都没有 $E(x,y,z) > E_{\min}$ 的点时抛出 `ValueError`：`"<det_name> has no field above <min_intensity> V/cm along its depth at the bias <V> V: give max_drift_time_ns in the device file"`。估计值保存在场对象上，按迁移率、温度和器件三轴尺寸区分。同一材料与迁移率模型的各事例共享估计值，自定义迁移率按实例区分。不可写的场对象每次重新估算。每次计算新估计时，日志记录 $T_e$、$T_h$ 与取用值。重新加载电势时会清除旧估计。
2. **导电区判定（`"collected"`）**：若 `my_f.get_conductive(x, y, z)` 为真，立即停止并记 `reason = "collected"`。哪里算导电区由场模块在该偏压下划分：所在网格单元的节点全都导电才算，见 [field.md](field.md)。
3. **无场判定（`"no_field"`）**：调用 `my_f.get_e_field(x, y, z)` 获取 $\mathbf{E} = (E_x, E_y, E_z)$（$\text{V/cm}$）。若抛出 `ValueError`，立即停止并记 `reason = "no_field"`；若任一分量非有限数（`NaN` 或 `Inf`），抛出 `ValueError`。
4. **低场判定（`"low_field"`）**：计算场强模长 $E = \sqrt{E_x^2 + E_y^2 + E_z^2}$。若 $E \le \text{min\_intensity}$，立即停止并记 `reason = "low_field"`。
5. **计算漂移步**：取有效步长 $\Delta t_{\text{eff}} = \min(\Delta t,\, t_{\text{stop}} - t)$，读取局部掺杂 $N_{\text{eff}} = \text{my\_f.get\_doping}(x, y, z)$（$\text{cm}^{-3}$），调用 `mobility(T, N_eff, carriers, E)` 得 $\mu$（$\text{cm}^2/(\text{V}\cdot\text{s})$），取极性符号 $s = +1$（`carriers > 0`）或 $-1$，计算漂移位移：
   $$\Delta \mathbf{r} = s\,\mu\,\mathbf{E}\,\Delta t_{\text{eff}} \times 10^4 \quad [\mu\text{m}]$$
6. **叠加高斯热扩散步**：若 `diffusion=True`，以同一有效步长 $\Delta t_{\text{eff}}$ 按式 (3) 计算各轴标准差 $\sigma$（$\mu\text{m}$），对 $x, y, z$ 三个方向各独立抽取一个 $\mathcal{N}(0, \sigma^2)$ 样本加到 $\Delta \mathbf{r}$ 上，随机数取子过程 `("drift", "electron")` 或 `("drift", "hole")` 的生成器；未传事例种子时回退到 `stream("drift")`（已调用 `seed_generators` 时由作业种子派生，否则未播种）。若 `diffusion=False`，不请求随机数。`diffusion` 是 `CalCurrent` 的构造参数，器件文件里没有对应的键：`write_induced_currents` 总用默认值 `True`，`write_laser_currents` 与 `write_laser_deposit_currents` 总用 `False`。
7. **穿出器件表面与超时截断（`"left_device"` / `"time_out"`）**：初始化步内保留比例 $f = 1.0$。对每个坐标轴 $u \in \{x, y, z\}$（对应器件尺寸 $L_u$）：
   - 若 $u + \Delta u < 0$，更新 $f \leftarrow \min(f, -u / \Delta u)$；
   - 若 $u + \Delta u > L_u$，更新 $f \leftarrow \min(f, (L_u - u) / \Delta u)$。

   若 $f > 0$，计算候选新时刻 $t_{\text{next}}$（当 $f = 1$ 且本步已截断至剩余时长时直接取 $t_{\text{stop}}$，否则取 $\min(t + f\,\Delta t_{\text{eff}},\, t_{\text{stop}})$）；仅当 $t_{\text{next}} > t$ 时更新 $\mathbf{r} \leftarrow \mathbf{r} + f\,\Delta\mathbf{r}$（对于决定截断比例的轴，直接记录所到达的面坐标 $0$ 或 $L_u$；其余原本在器件内的坐标夹到各自的轴范围内）、$t \leftarrow t_{\text{next}}$ 并将 $(\mathbf{r}, t)$ 追加到轨迹 `path`，避免因浮点舍入追加非严格递增时间戳（若 $f = 1$ 且 $t_{\text{next}} \le t$，直接停止并记 `reason = "time_out"`）。若 $f < 1$，停止并记 `reason = "left_device"`；否则若本步已截断至剩余时长或 $t \ge t_{\text{stop}}$，停止并记 `reason = "time_out"`。

### 俘获存活数计算

`Trapping.from_device(my_d)` 读取俘获与寿命设置。`drift_all` 在漂移后沿每条轨迹计算存活数。两种模式都拒绝负值或非有限的损失率，以及倒序或非有限的时间戳。

若开启俘获但所用场不含俘获率（`has_trapping` 为假，例如不含俘获率数据集的 TCAD 导入场），立即抛出 `ValueError`；否则在步首位置读取俘获率 $\Gamma_k$，经倍率和空间涨落修正，再加上启用的寿命损失率，得到整步使用的常数 $\Lambda_k$。令 $d_k = \Lambda_k(t_{k+1} - t_k)$。确定性模式下，步首存活数为 $N_k = N_0\exp(-\sum_{j<k}d_j)$，步内平均权重及步末存活数分别为

$$\bar{N}_k = N_k\,\frac{-\operatorname{expm1}(-d_k)}{d_k}\quad(d_k = 0\text{ 时取 }N_k), \qquad N_{k+1} = N_k\,e^{-d_k}$$

一维平板增益在步内比例 $\eta$ 处穿层时，确定性模式取 $N_k e^{-\eta d_k}$。随机模式对每步的总损失做二项抽样，取步首与步末的平均值作为步内权重，若在步内穿层，平板增益复用该步的平均权重。若恰在轨迹节点穿层，则使用该节点处的实际存活数。

感应电流与沿路径的局部倍增使用步内权重。`count_ends` 按停止原因汇总团簇数与最后一步的无符号存活数，即只开启寿命衰减时也取步末值。路径没有走过任何一步，或两种损失均关闭时，统计初始载流子数。

### 感应电荷分箱

一个事例的全部团簇（原生电子、原生空穴，以及开启雪崩时的增益电子、增益空穴）都漂移到停止之后，才定时间窗并分箱。首个时间箱的左边界 $t_{\text{start}}$（$\text{s}$）取该事例全部输入沉积步产生时刻 $t_m$ 的最小值 $t_{\min}$（无输入时取 $0.0$）；末端取所有团簇停止时刻的最大值 $t_{\text{stop}}$（$\text{s}$，无团簇时取 $t_{\text{start}}$）。箱数 $n_{\text{bin}}$（无量纲）与窗的右边界 $t_{\text{end}}$（$\text{s}$）为：

$$n_{\text{bin}} = \max\!\left(1,\ \left\lceil \frac{t_{\text{stop}} - t_{\text{start}}}{t_{\text{bin}}} \right\rceil\right) \tag{10}$$

$$t_{\text{end}} = t_{\text{start}} + n_{\text{bin}}\,t_{\text{bin}} \tag{11}$$

其中 $t_{\text{bin}}$（$\text{s}$）为上表的时间箱宽度。窗从最早的产生时刻起、到最后一个团簇停止时止，前后都不留空白：信号前的基线段和放大器回落的长度由 [电子学读出](readout.md) 自己补。一维、二维、三维用同一条规则。窗覆盖全部停止时刻，且每一步的时刻都不早于 $t_{\min}$，所以不再有感应电荷落进上溢箱或下溢箱，两箱保留在数组里，值为零。事例的时间箱数不再固定（文件里每个事例本来就有自己的 `count`），二维、三维器件的典型文件比原来小一到两个数量级。

`CalCurrent.binned_sparse` 为有非零步进感应电荷的电极分别分配长度为 $n_{\text{bin}} + 2$ 的浮点数组 `bins`（$\text{A}$）。下标 `0` 为欠流箱（$t < t_{\text{start}}$），下标 `1` 至 `n_bin` 为时间窗内各箱，下标 `n_bin + 1` 为溢流箱（$t \ge t_{\text{end}}$）。`CalCurrent.binned` 展开为形状 `(read_ele_num, n_bin + 2)` 的稠密数组，并将其余电极填零。对每条点数 $\ge 2$ 的路径：

1. **确定待算电极与权重势平移量（`electrodes_near`）**：
   - 若 `len(read_out_contact) != 1`，计算所有读出电极，权重势偏移量均为 $(0, 0)$。
   - 若 `len(read_out_contact) == 1`（单个重复电极），由路径起点 $(x_0, y_0)$ 求所在电极编号 $(i_x, i_y)$，仅计算满足 $i \in [\max(i_x - s_x, 0),\, \min(i_x + s_x, N_x - 1)]$、$j \in [\max(i_y - s_y, 0),\, \min(i_y + s_y, N_y - 1)]$ 的近邻电极，其中 $s_x = \text{my\_f.cells\_either\_side}$，$s_y = \text{read\_out\_contact}[0].\text{get}(\text{"y\_span"}, 0)$。电极序号为 $i \cdot N_y + j$，查询场中第 `0` 号权重势，平移偏移量为：
     $$\Delta x_{\text{off}} = x_{\text{first}} + (i - s_x)\,p_x + (u_x - r_x(u_x)), \qquad \Delta y_{\text{off}} = y_{\text{first}} + (j - s_y)\,p_y + (u_y - r_y(u_y))$$
     其中 $u_x = (s_x + \tfrac12)\,p_x$ 是场里那个电极在截面上的中心，$r_x(u_x)$ 是场的[放置](device.md#场截面的放置)把它放到的器件坐标（`my_f.placement`），$y$ 同理；两者的差使平移从放置后的那个电极算起。缺省放置下 $r(u) = u$，截面没有的轴也取 $r(u) = u$。
     范围外的电极忽略为零。近邻以轨迹起点确定，与沉积筛选使用同一居中索引。轨迹跨过像素边界时，仍对这些电极使用整条路径计算权重势差。
   - 若器件有 `resistive_layer`，读出电极是阻性层的 RC 格点，权重势只有阻性层这一个平面电极的（见 [field.md](field.md) 的“权重势”），偏移量为 $(0, 0)$。每一步按第 2 步算出这个平面电极上的感应电荷 $\Delta Q_k$，再按这一步中点的横向位置 $\bigl(\tfrac{x_k + x_{k+1}}{2}, \tfrac{y_k + y_{k+1}}{2}\bigr)$ 分给 RC 格点：第 $n$ 个格点得 $s_n\,\Delta Q_k$，份额 $s_n$ 即 [readout.md](readout.md) 式 (5)–(7) 按到相邻格点中心的距离线性分配的份额，各格点之和为 $\Delta Q_k$。中点落在格点阵列之外时抛出 `ValueError`，写明坐标和阵列的范围。
2. **计算每步感应电荷（`induced_charges`）**：对每个待算电极，在路径各点查询 $\phi_{w,k} = \text{my\_f.get\_w\_p}(x_k,\, y_k,\, z_k,\, e_{\text{field}},\, (\Delta x_{\text{off}}, \Delta y_{\text{off}}))$（即场中那个电极在 $(x_k - \Delta x_{\text{off}},\, y_k - \Delta y_{\text{off}},\, z_k)$ 处的权重势；偏移为零时不传最后一个参数；点在放置的有效范围外时场抛出 `OutsideSection`，见 [field.md](field.md) 的 `DevsimField`），计算第 $k$ 步感应电荷 $\Delta Q_k = N_k e_0 (\phi_{w,k+1} - \phi_{w,k})$（$\text{C}$），其中开启俘获或寿命衰减时取步内权重 $\bar{N}_k$，两者均关闭时取 $N_0$。
3. **按时间占比分配到各箱（`spread_over_bins`）**：先要求步末时刻严格大于步首时刻（$t_{k+1} > t_k$ 且有限，否则抛出 `ValueError`）。令箱宽 $\Delta t_{\text{bin}} = (t_{\text{end}} - t_{\text{start}}) / n_{\text{bin}}$（按式 (10)、(11) 即等于 $t_{\text{bin}}$），等效单箱电流 $v_k = \Delta Q_k / t_{\text{bin}}$。计算该步 $[t_k, t_{k+1}]$ 覆盖的逻辑箱号范围 $m_{\text{first}} = \lfloor (t_k - t_{\text{start}}) / \Delta t_{\text{bin}} \rfloor$ 至 $m_{\text{last}} = \lfloor (t_{k+1} - t_{\text{start}}) / \Delta t_{\text{bin}} \rfloor$。对每个 $m \in [m_{\text{first}}, m_{\text{last}}]$：
   - 重叠区间为 $[a_m, b_m] = \bigl[\max(t_k,\, t_{\text{start}} + m\,\Delta t_{\text{bin}}),\, \min(t_{k+1},\, t_{\text{start}} + (m + 1)\,\Delta t_{\text{bin}})\bigr]$；
   - 时间占比 $w_m = \max(b_m - a_m,\, 0) / (t_{k+1} - t_k)$；
   - 将 $v_k w_m$ 累加到该电极的 `bins[clamp(m + 1, 0, n_bin + 1)]`。首尾箱只分到实际重叠时长对应的电荷。$m < 0$ 的份额计入欠流箱 `0`，$m \ge n_{\text{bin}}$ 的份额计入溢流箱 `n_bin + 1`。
4. **合成总电流与净电荷**：按电极下标升序生成 `sparse_index`，取空穴与电子电极的并集（启用雪崩时也包含增益分量的非零电极）。逐箱先合成原生空穴和电子，再加上两个增益分量之和。`sparse_current` 取时间窗内各箱，形状为 `(len(sparse_index), n_bin)`，单位为 A。`sparse_charge` 将含欠流和溢流在内的各箱电流求和再乘以 $t_{\text{bin}}$，形状为 `(len(sparse_index),)`，单位为 C。空事例的下标和净电荷形状均为 `(0,)`，波形形状为 `(0, n_bin)`。

访问 `current`、`hole_current`、`electron_current` 或 `charge` 时，`CalCurrent` 展开并缓存对应的稠密数组；增益的 `gain_current.hole_bins`、`gain_current.electron_bins` 同样在首次读取时才展开。电流只存在这些 NumPy 数组里，不建 ROOT 直方图。

### 雪崩倍增算法

当 `my_d.has_avalanche` 为真时，`CalCurrent` 构造 `CalCurrentGain`。`gain_algorithm(my_f)` 按场轴维数选择算法：一维场（`len(my_f.axes) == 1`）用 `"planar_integral"`，多维场用 `"local_path"`（此时强制 `keep_drift_paths = True`）。两种算法分别生成增益电子-空穴对起点与对数后，调用 `drift_all` 漂移，按 `binned_sparse` 只为触及的电极分箱（`gain_current.hole_bins_sparse`、`gain_current.electron_bins_sparse`，电极下标到长 $n_{\text{bin}} + 2$ 的数组），合并到总电流、`ends` 与 `without_field` 中。

局限：`"local_path"` 只沿原生载流子的路径算一次增益，增益团簇只漂移、不再倍增；此外，当时间步长远小于默认值且开启扩散时，反向扩散段的零截断会带来轻微正向偏高。`"planar_integral"` 的式 (9) 已含电子、空穴的相互反馈，不受此限。

#### 一维平板积分（`planar_integral`）

1. **一次剖面积分（`DevsimField._integrate_planar_gain`，首次调用后缓存）**：
   - 检查 `"z"` 位于 `my_f.axes` 中，否则抛出 `ValueError`。沿器件中心线 $(x, y) = (0.5 l_x, 0.5 l_y)$ 取出电势网格的唯一深度节点 $z_0 < z_1 < \dots < z_M$（$\text{cm}$），查询各点电势 $U_m$（$\text{V}$）。
   - 在每个网格区间 $[z_m, z_{m+1}]$（宽度 $\Delta z_m = z_{m+1} - z_m$）内取分段常数电场 $E_m = -(U_{m+1} - U_m) / \Delta z_m$（$\text{V/cm}$），调用 `cal_coefficient(|E_m|, ±1, T)` 得 $\alpha_{n,m}$、$\alpha_{p,m}$（$\text{cm}^{-1}$）。
   - 取 $|E_m|$ 最大的区间 $m^*$，令增益层中心深度 $z_{\text{gain}} = 0.5(z_{m^*} + z_{m^*+1})\times 10^4$（$\mu\text{m}$）。由 $E_{m^*} > 0$ 判断电子是否向段的小深度端漂移，由 $z_{m^*} + z_{m^*+1} \le z_{\text{seg},0} + z_{\text{seg},M}$ 判断增益层是否位于其所在同号非零段的前半侧（$z_{\text{seg},0}$、$z_{\text{seg},M}$ 为该段两端），从而确定从体区向增益层漂移的载流子极性 `planar_gain_carrier`（电子 `-1`，空穴 `+1`）。全列为零场时无同号非零段，极性按整列前后半侧判定。
   - 令 $r_m = \alpha_{n,m} - \alpha_{p,m}$。电场变号或过零处把整列切成同号段（见 [field.md](field.md) 中 `DevsimField` 的第 9 步），每段从本段的电子出射面出发累积各节点 $\ln K(z_m) = \sum r_m \Delta z_m$，并按分段常数精确积分求本段的击穿积分（整列取各段最大值）：
     $$I_{\text{bd}} = \sum_{m=0}^{M-1} \alpha_{p,m}\,K_{\text{near},m} \cdot \begin{cases} \Delta z_m, & r_m = 0 \\ \dfrac{e^{r_m \Delta z_m} - 1}{r_m}, & r_m \ne 0 \end{cases}$$
     其中 $K_{\text{near},m}$ 为区间靠近电子出射面一端的 $K$ 值。若 $I_{\text{bd}} \ge 1$，抛出 `ValueError`。
   - 对任意产生深度 $z$（$\mu\text{m}$），`planar_gain_at(my_d, z)` 用 `np.searchsorted(nodes, depth, side="right") - 1`（夹到 `[0, len(nodes) - 2]`）取 $z \times 10^{-4}$ 所在区间（恰好落在两段交界的内部节点上时取较大深度一侧的区间），用该区间所属段的 $K$ 与 $I_{\text{bd}}$ 在区间两端求 $\ln(1+G)$、区间内线性插值，返回净增益 $G(z) = K(z) / (1 - I_{\text{bd}}) - 1$；零场区间返回 $0$。`planar_gain(my_d)` 按峰值场所在同号非零段的段内端值返回远离增益层一端的净增益（即便该段远端节点另一侧紧邻零场或反号区间，仍取本段内侧端值）；整列为一段时即器件端面，全列为零场时为 $0$。
2. **生成增益团簇（`_build_planar_gain_carriers`）**：
   - 取 `planar_gain_carrier` 对应的原生载流子系统为 `source_system`，另一极性原生载流子系统为 `other_system`。
   - 对点数 $\ge 2$ 的路径，计算各点相对增益层深度的偏移 $d_k = z_k - z_{\text{gain}}$，由 `_first_planar_crossing` 区分三类情形：
     - **生于增益面**：$d_0 = 0$（且路径至少移动一步），取 $(k, \eta) = (0, 0)$；
     - **触面折返或止于增益面**：$d_0 \ne 0$ 时触及 $d_j = 0$ 后回到原侧（$d_{j-1} d_{r+1} > 0$）或止于平面未换侧，均不算穿层，继续扫描后续步段；
     - **真正跨侧穿过**：步内严格异号（$d_k d_{k+1} < 0$）时取 $\eta = d_k / (d_k - d_{k+1})$；经零点后换侧（$d_{j-1} d_{r+1} < 0$）时取首次到达增益面的节点 $(k, \eta) = (j - 1, 1)$。
   - 对每一对原生团簇同时检查 `source_system` 与 `other_system` 的最早有效穿层，按穿层时刻 $t_{\text{cross}}$ 最早者选用对应极性（时刻完全相同时优先取 `source_system`），从而每个原生电子-空穴对至多触发一次倍增；两极性均无有效穿层时跳过。
   - 按线性插值求穿层处的横向位置与时刻：
     $$(x_{\text{cross}}, y_{\text{cross}}, t_{\text{cross}}) = (x_k, y_k, t_k) + \eta\,(x_{k+1} - x_k,\, y_{k+1} - y_k,\, t_{k+1} - t_k)$$
     并求该穿层载流子在穿层时刻的存活数 $N_{\text{arr}}$（无俘获与寿命衰减时取 $N_0$，确定性模式用 `surviving_at`。随机模式在轨迹节点上使用该节点的存活数，步内穿层时复用该步的平均权重）。
   - 计算新增对数 $|N_{\text{arr}}| \cdot G(z_0)$（$z_0$ 为原生团簇起始深度）；若结果为 $0$（或非正），跳过不发射零增益团簇，否则在 $(x_{\text{cross}}, y_{\text{cross}}, z_{\text{gain}}, t_{\text{cross}})$ 生成一对增益电子、空穴团簇。

#### 多维沿路径局部积分（`local_path`）

倍增之前先调用 `my_f.check_breakdown(my_d)`：逐列求击穿积分（见 [field.md](field.md) 中 `DevsimField` 的第 10 步），任一列 $\ge 1$ 时抛出 `ValueError`，不出信号。这一步在 `CalCurrent._run_current_calculation` 开头、任何载流子漂移之前执行，击穿时直接终止而不先漂移；`CalCurrentGain` 内保留一次调用，作为直接构造它时的防线，结果按材料、雪崩模型与温度缓存，重复调用命中缓存。沿路径的倍增没有异类载流子的反馈，击穿后增益也有限，所以由这一步判击穿。

1. 按原生电子、空穴的路径分别计算。初始未计俘获的有效载流子数 $N_{\text{act}} = |N_0|$。开启俘获或寿命衰减时，沿用原漂移步的平均存活比例 $u_k = \bar N_k/N_0$，否则 $u_k = 1$。
2. 步长时间 $\Delta t$ 非有限时抛出 `ValueError`，$\Delta t \le 0$ 时跳过。将其余每个漂移线段按网格边界切开。二维和非规则三维网格分别沿电势插值的三角形和四面体切分，完整直角三维网格使用原始电势节点的 Delaunay 四面体。二维单元和直角网格的 Delaunay 四面体内电势为仿射函数，故 $\mathbf E_j = -\nabla U_j$ 为常量；非规则三维网格的 $\mathbf E_j(s)$ 是连续的节点恢复场，在子段上从起点 $s=0$ 到终点 $s=1$ 线性变化，与 `get_e_field` 和击穿积分是同一个场（见 [field.md](field.md) 第 5 步）。单位为 V/cm（分量非有限时抛出 `ValueError`）。周期电场先按电极节距边界切分并映射到求解网格。积分只覆盖网格内的子段。
3. 设子段位移 $\Delta\mathbf r_j$ 的单位为 cm，载流子电荷符号为 $q_c=\pm1$，若 $\alpha_c(|\mathbf E_j|, T)$ 非有限或为负抛出 `ValueError`，否则电离指数为（常数场即被积函数本身）
   $$\eta_j = \int_0^1\alpha_c(|\mathbf E_j(s)|, T)\,\max(0, q_c\,\Delta\mathbf r_j\cdot\mathbf E_j(s)/|\mathbf E_j(s)|)\,ds.$$
   零场取零。非规则三维网格上 $q_c\,\Delta\mathbf r_j\cdot\mathbf E_j(s)$ 对 $s$ 线性，在其零点切开，只对为正的部分做 8 点 Gauss–Legendre 求积。横向扩散位移的场向投影为零。对于沿单一方向完整穿过高场层的轨迹，细分漂移步或加入横向扩散都不改变穿层的电离积分；非规则三维网格上细分只移动求积点，差别是求积误差，子段内场强跨过 $\alpha_c$ 分段系数的切换场强时较大。扩散影响终点、反向运动或经过的电场单元时，积分仍可能变化。
4. 每个子段产生的对数为 $u_k N_{\text{act}}\operatorname{expm1}(\eta_j)$，同类载流子的增长参与后续子段计算。累积对数达到 `gain_pair_threshold`（默认 `0.05`），或跨越倍增区边界（进入无增长子段，或局部 $\alpha_c$ 相对当前累积组峰值下降或跃升不少于 $10^3$ 倍），以及到达路径末尾时封存当前累积组及其质心位置；整条轨迹结束后先汇总总产生对数，若整条轨迹总产生对数低于初始载流子对数 $|N_0|$ 的 $10^{-6}$，则不生成次级团簇（避免为未进倍增区的极弱场路径耗费团簇配额）；否则将其中因跨区边界或路径末尾封存且小于整条轨迹总产生对数 $10^{-6}$ 的极小低场尾量并入相邻发射组以保持电荷守恒，其余各组按各自质心发射。每个子段只取第 3 步中 $q_c\,\Delta\mathbf r_j\cdot\mathbf E_j(s)>0$ 的部分，按其起止比例映射回原漂移步得到时空区间；该部分不到子段起点或终点时，子段内余下的无增长部分也是倍增区边界，在其前后封存累积组。单个子段上的 `local_gain_emit_slices` 份团簇均分在该时空区间上。跨多个子段的团簇从各段该时空区间的中心按新增对数加权的质心出发。团簇数超过正的 `gain_max_carriers`（默认 `50000`）时抛出 `ValueError`。

增益日志分别记录雪崩新增的电子–空穴对总数和承载这些电荷的数值团簇数。计算某条电极相对于初级电荷的有效增益时，使用该电极净感应电荷的绝对值除以初级对数与元电荷的乘积。

### 激光时间脉冲卷积

`CalCurrentLaser` 将瞬时产生假设下算出的时域感应电流与激光时间脉冲形状 $P(t)$（$\text{s}^{-1}$，满足 $\int P(t)\,dt = 1$）卷积：

1. 调用父类 `CalCurrent` 对激光注入 `my_l` 生成的初始电子-空穴对完成漂移、倍增与分箱（`CalCurrentLaser` 默认 `diffusion=True`，而 `write_laser_currents` 显式传入 `diffusion=False`）。定窗时，式 (10) 中的 $t_{\text{start}}$ 换成 $t_{\text{start}} - T_{\text{ker}}$、$t_{\text{stop}}$ 换成 $t_{\text{stop}} + T_{\text{ker}}$，其中 $T_{\text{ker}} = k_{\max} t_{\text{bin}}$（$\text{s}$）是卷积核的伸展，$k_{\max}$ 取使下一步中偏移超过 $k_{\max}$ 个箱的权重 $p_k$ 之和（两侧合计）小于脉冲的 $10^{-9}$（`PULSE_LEFT_OUT`）的最小箱偏移。脉冲对称，卷积把电流向前、向后都推开，所以窗前后各留 $T_{\text{ker}}$，卷积后的电荷留在窗内。
2. 调用 `pulse_in_bins(my_l.timePulse, my_l.temporal_FWHM, n_bin, bin_width)` 计算脉冲在各整数箱偏移 $k \in [-(n_{\text{bin}} - 1),\, n_{\text{bin}} - 1]$ 处的离散权重：
   - 确定单箱中点采样数 $S = \max\!\left(1,\, \lceil 20\,\Delta t_{\text{bin}} / \text{FWHM} \rceil\right)$（采样间距不大于 $\text{FWHM}/20$）；
   - 按中点矩形法则积分得：
     $$p_k = \frac{\Delta t_{\text{bin}}}{S} \sum_{s=0}^{S-1} P\!\left(\left(k + \frac{s + 0.5}{S} - 0.5\right)\Delta t_{\text{bin}}\right)$$
3. 对稀疏行的时间窗部分（原生空穴、原生电子、合计 `sparse_current`，开启雪崩时含增益空穴与增益电子各行）逐行用 `scipy.ndimage.correlate1d(row, p, mode="constant")` 沿时间轴与权重 $p_k$（以偏移 $k = 0$ 为中心）做相关，结果与右乘 $n_{\text{bin}} \times n_{\text{bin}}$ 矩阵 $M_{a,b} = p_{a - b}$ 相同，但不构造该矩阵，内存与 $n_{\text{bin}}$ 成正比；时间窗内全为零的行跳过；稠密的 `current`、`hole_current`、`electron_current` 和增益的 `hole_bins`、`electron_bins` 都由卷积后的行展开，与稀疏行一致：
   $$I^{\text{conv}}_{e, b} = \sum_{a=0}^{n_{\text{bin}}-1} I_{e, a}\,p_{a - b}$$
4. `sparse_charge` 与 `charge` 不变：卷积核之和与 1 相差不超过 `PULSE_LEFT_OUT` 量级，卷积后各箱之和乘 $t_{\text{bin}}$ 仍等于它。

`write_laser_deposit_currents(deposits_path, currents_path, my_d, my_f, plot_path=None, *, seed=None)` 从激光的沉积文件（见 [能量沉积](deposit.md)）算电流，写成 `currents_path` 的事例 `0`：

`seed` 是作业种子；未指定时取 `current_seed()`。事例 0 的种子为 `event_seed(seed, 0)`；按宽度升序排列后，第 0 组用事例种子，第 `k >= 1` 组用 `subprocess_seed(ev_seed, "width", k)`，各组的 `spatial_seed` 均为作业种子。有种子时文件写入 `seed` 属性和 `event_seed` 数据集。`write_laser_currents` 收到 `LaserInjection` 时取其 `deposits()` 的事例 `0`，同样按下列第 2–4 步分宽度漂移卷积、叠加并写出，同一种子下与先写 `deposit.h5` 再调用本函数的结果逐位相同；该脉冲在器件内不产生载流子对时抛出 `ValueError`，不动目标文件；其他脉冲对象须带对数 `ionized_pairs`、位置 `track_position`、脉冲函数 `timePulse` 与脉宽 `temporal_FWHM`，仍按单一宽度卷积，不画图时不需要 PyROOT（`deposit/laser.py` 只在画沉积图时导入 ROOT）。

1. **校验输入**：漂移之前直接检查文件里存的数据集。`event`、`count` 各是只含一个整数的一维列（布尔、浮点都不算），分别为 `0` 和正数 $n$；`detector` 与 `x`、`y`、`z`、`t`、`e`、`pairs`、`t_fwhm` 都是长恰为 $n$ 的一维列，后七列是有限的实数（布尔、字符串不算），`pairs` 不为负，`t_fwhm`（s）为正。读不出、缺列、事例号不对（如 `42` 或 `0.5`）、多事例或空事例、列偏长或偏短、含 NaN 或 Inf 时抛出 `ValueError`，信息含文件路径、列名和原因，不漂移也不动目标文件。某列是 HDF5 组时报 `<列名> is not a dataset`，是指向不存在对象的链接时按缺列报。这些检查通过后再用 `read_deposits` 按普通沉积文件读一遍：缺 `generated_events`、`require` 等文件头属性，`detector` 不是字符串列或不是合法 UTF-8 时，同样在漂移前抛出带文件路径的 `ValueError`。
2. **按宽度分组卷积**：`t_fwhm` 相同的沉积为一组，各组用 `CalCurrentLaser`（`diffusion=False`）以宽度为该组 `t_fwhm` 的高斯脉冲 `gaussian_pulse(t_fwhm)` 漂移并卷积。单光子群宽度为 $\tau$、双光子群为 $\tau/\sqrt{2}$ 时，两组各用自己的宽度，不用激光组件的名义宽度。各组以 `keep_drift_paths=False` 构造，不留漂移路径（`"local_path"` 增益仍强制保留）。`"local_path"` 增益的 `gain_max_carriers` 管整个事例：后一组接着前面各组已生成的团簇数计数，超出时抛出与单组相同的 `ValueError`，不写目标文件。
3. **叠加**：各组的窗前沿相差整数个 $t_{\text{bin}}$（相差不是整数箱，即各组产生时刻相差不是整数箱时抛出 `ValueError`），以最早的前沿为 `t0` 把各组的行按电极下标并到一条时间轴上相加，净电荷、`pairs`、`sensitive_pairs`、`carriers_without_field` 各组相加。
4. **写出**：在 `currents_path` 同目录新建一个只属于本次的临时文件夹，在里面写出事例；给了 `plot_path` 时接着在 `plot_path` 里另建一个空的临时文件夹画图（ROOT 存图失败可能只打印错误而不抛异常），逐张核实 `draw_currents` 返回的每张图的 PNG、PDF、ROOT 三个文件都存在且非空，`plot_path` 里的同名目标都不是目录等非文件，再把图移入 `plot_path`；输出缺失抛 `OSError`（`<名> was not drawn`），目标冲突抛 `IsADirectoryError`（`<路径> is not a file to replace`），移动失败照常抛错，画图的临时文件夹无论成败都删掉。这些都成功后才用写出的文件替换 `currents_path`。任一步失败时删掉这个临时文件夹，原有的目标文件不变，原来没有就仍然没有；以前的运行留在旁边的文件不会被续写。

### 纯扩散收集

现行命令行链不调用 `collect_by_diffusion`（及辅助函数 `time_bin`），本节接口留作脚本与测试直接使用。`collect_by_diffusion(my_d, pairs, positions, window, step, *, seed=None, rng=None)`（`diffusion.py`）模拟低偏压无场像素传感器中电子的纯扩散收集：

1. **校验与几何预计算**：要求 `my_d.is_pixel` 为真且器件定义了 `e_width_x`、`e_width_y`（$\mu\text{m}$）。计算像素内收集区边缘留白 `low_x = (p_x - e_width_x)/2`、`low_y = (p_y - e_width_y)/2`，以及居中像素阵列起点 `first_x = (l_x - x_ele_num * p_x)/2`、`first_y = (l_y - y_ele_num * p_y)/2`。
2. **零场迁移率与步长标准差**：取有效掺杂 $N_{\text{eff}} = \text{Donors} - \text{Acceptors}$（$\text{cm}^{-3}$），调用 `Material(material, mobility_model=mobility_model).cal_mobility(T, N_eff, -1, 0)` 求零场电子迁移率 $\mu_n(0)$，按式 (3) 计算单步时间 `step`（$\text{s}$）的高斯位移标准差 $\sigma$（$\mu\text{m}$）。
3. **时间箱划分**：令步数上限 $K = \text{round}(\text{window} / \text{step})$，首箱左边界 $t_0 = \min_m t_m$，最晚产生时刻 $t_{\max} = \max_m t_m$（无沉积时取 $0.0$）。辅助函数 `time_bin(t, t0, step)` 计算 $q = (t - t_0)/\text{step}$ 的下取整 $k = \lfloor q \rfloor$，当 $q - k > 1 - 10^{-9}$ 时进位加 $1$ 以消除浮点整步边界误差。总箱数 $n_{\text{bin}} = \text{time\_bin}(t_{\max}, t_0, \text{step}) + K + 1$。
4. **二维随机游走**：随机数优先取 `rng`，其次由 `seed` 经 `subprocess_seed(seed, "diffusion")` 构造独立生成器，两者均未给时回退 `stream("diffusion")`（已调用 `seed_generators` 时由作业种子派生，否则未播种），遍历每个满足 $0 \le z \le l_z$ 的沉积团簇 $(x, y, z, t, n_{\text{pairs}})$，记初始箱号 $k_0 = \text{time\_bin}(t, t_0, \text{step})$，循环 $k = 0, 1, \dots, K$：
   - 若不满足 $0 < x < l_x$ 且 $0 < y < l_y$，判定从器件侧面逸出并终止；
   - 计算像素索引 $i = \lfloor (x - \text{first\_x}) / p_x \rfloor$、$j = \lfloor (y - \text{first\_y}) / p_y \rfloor$，检查是否严格落入像素中心矩形收集区（$\text{low\_x} < x - \text{first\_x} - i p_x < p_x - \text{low\_x}$，$y$ 向同理，且 $0 \le i < N_x$、$0 \le j < N_y$）；若命中，立即将 $n_{\text{pairs}}$ 累加至像素 $i N_y + j$ 的第 $k_0 + k$ 箱并终止；
   - 否则执行 $x \leftarrow x + \mathcal{N}(0, \sigma^2)$、$y \leftarrow y + \mathcal{N}(0, \sigma^2)$。
5. **返回电流与净电荷**：各像素净电荷 `charge = -e * electrons.sum(axis=1)`（$\text{C}$），各箱平均电流 `current = -e * electrons / step`（$\text{A}$），电子取负号。

局限：该模型不含结区电场与漂移、不含 $z$ 向运动、不含载流子复合与空穴贡献，也不计算电子到达收集区之前的感应电流，仅以每时间箱到达的电荷给出电流。

## 软件实现

### 模块与函数分工

- `drift.py`：实现单团簇标量输运、一维平板向量化批量输运与单步物理量计算。`advance` 执行单步推进与停止判定，`drift` 循环推进单团簇至停止；`planar_1d_field` 与 `drift_planar_1d` 为符合条件的标准一维平板 `DevsimField` 提供步同步向量化漂移与一维网格查表（命令行流程由 `CalCurrent` 按前述条件分派至 `drift_planar_1d` 或逐簇调用 `advance`，`drift` 留作脚本与测试接口）；`induced_charges` 计算路径各步在指定电极上的 Shockley-Ramo 感应电荷；`surviving` 只返回步内平均存活载流子数（命令行流程用 `surviving_and_ends`/`surviving_at`，`surviving` 留作脚本与测试接口），`surviving_and_ends` 返回 `(步内平均, 步末存活数)`，`surviving_at` 计算确定性模式下步内任意时刻存活数，三者均交给 `trapping.py`。
- `trapping.py`：`Trapping` 读器件的俘获与寿命衰减设置；`survivors_and_ends` 返回 `(步内平均, 步末存活数)`（随机模式分派到内部 `_stochastic_survivors`），`survivors` 只返回步内平均存活数，`survivors_at` 算确定性模式下步内任意时刻存活数，`stochastic_survivors` 只返回随机抽样的步内平均存活数（命令行流程由 `survivors_and_ends` 分派；`survivors` 与 `stochastic_survivors` 命令行不调用，留作脚本与测试接口），`spatial_factor` 给空间涨落因子。
- `cal_current.py`：实现事例级输运调度、分箱、雪崩倍增、激光卷积与批处理写出。`CalCurrent` 完成时间窗设定、空间筛选、载流子漂移与分箱；`CalCurrentGain` 继承 `CalCurrent`，按 `gain_algorithm` 执行 `"planar_integral"` 或 `"local_path"` 倍增；`CalCurrentLaser` 结合 `pulse_in_bins` 执行激光脉冲卷积；`spread_over_bins`、`electrode_names`、`split_at_conductor_edges`、`deposits_in` 与 `log_ends` 为支撑函数；`write_induced_currents`、`write_laser_currents` 与 `write_laser_deposit_currents` 负责将事例结果写出到 HDF5 文件并触发绘图（命令行 TCT 流程走 `write_laser_deposit_currents`，`write_laser_currents` 留作只算电流、不落 `deposit.h5` 的脚本与测试接口）；`write_induced_currents` 逐事例构造 `CalCurrent`，只在画图的事例保留漂移路径（`"local_path"` 增益强制保留），经 `CurrentsWriter.append_sparse` 直接写出稀疏行（给了 `detector` 而没有一个事例在其中有沉积时，仍写出只有电极与 `dt`、没有事例的文件，不读 `my_f`，供 `digitizer` 为该位置补纯噪声窗），写出时不展开全电极数组；`plots > 0` 时电流波形图与像素收集电荷图也按 `sparse_index` 直接从稀疏行画出（`draw_currents` 收 `electrode_indices` 与 `n_electrodes`），图与全电极数组画出的逐像素相同，只有条形收集电荷图仍展开全部条带。事例先写进同目录的临时文件夹，全部事例写完、画完才替换 `currents_path`，中途失败时原有的目标文件不变。
- `diffusion.py`：提供 `time_bin` 与 `collect_by_diffusion`，实现无场像素传感器的二维纯扩散收集（现行命令行链不调用，留作脚本与测试接口）。
- `currents.py` 负责 `current.h5` 的逐事例追加写入，以及全电极、稀疏和时间箱宽度的读取接口。
- `drift_steps.py`：可选的逐步漂移记录 `drift_steps.h5`。`DriftStepsWriter` 逐事例追加，`drift_steps_path` 由 `current.h5` 的路径给出它的路径，`loss_kind` 由器件的俘获设置给出属性 `loss`，`read_drift_steps` 读回，`step_losses` 给各步损失数与步中点。
- `draw.py` 与 `draw_drift_path.py`：用 matplotlib 并经[出图（`supports/figures`）](../supports/figures.md)取样式、存图，绘制感应电流波形（`draw_currents`）、条形/像素收集电荷（`charge_collection_strip`、`charge_collection_pixel`）与三维/$x$-$z$ 漂移路径（`draw_drift_path`）。

### 核心数据结构

- `Cluster`（`drift.py`）：表示漂移中的单个载流子团簇，包含带符号载流子数 `carriers`、当前坐标 `position`（$\mu\text{m}$）、当前时刻 `t`（$\text{s}$）、出发时刻 `start`（$\text{s}$）、轨迹点列表 `path` 与停止原因 `reason`（漂移中为 `None`），由 `Cluster.starting(x, y, z, t, carriers)` 构造。
- `Drifted`（`drift.py`）：按团簇保存初始带符号载流子数 `carriers`、轨迹 `paths`、停止原因 `reasons` 和各步的带符号平均存活权重 `remaining`。开启俘获或寿命衰减时，`end_remaining` 另存各团簇停止时的带符号载流子数。`keep_drift_paths=False` 会释放轨迹和步内权重，停止统计仍可读取。
- `EventCurrents`（`currents.py`）：单事例电流输出记录，包含事例号 `event`、首箱左边界 `t0`（$\text{s}$）、时域电流矩阵 `current`（形状 `(electrodes, bins)`，$\text{A}$）、各电极净电荷 `charge`（形状 `(electrodes,)`，$\text{C}$）、初始对数 `pairs`，可选漂移字段 `sensitive_pairs`、`carriers_without_field`、`carriers_low_field`、`carriers_born`，以及该事例的明文整数种子 `event_seed`。`read_currents` 返回封装整文件的 `Currents(electrodes, dt, events, seed)`，`seed` 为作业种子。

## 接口

命令与 `current` 段的设置见 [../stages/current.md](../stages/current.md)。构建 `DevsimField` 所用的偏压、辐照注量与 3D 插值配置见 [field.md](field.md)。

### 器件文件读取的键

使用者能设的只有下表这些键；迁移率模型由器件文件按名字选用（见 [model.md](model.md)）。页内其他参数（步长、扩散开关）都写死在代码里。

| 键或派生属性 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `default_dimension`, `field_dimension` | 见 [device.md](device.md) | 无 | 映射为 `dimension`，与 `mesh.plugin` 的真值（用于二维网格时表示横向 $x$-$y$ 平面）一起决定时间箱宽度（`t_bin`）与漂移时间步长（`delta_t`） |
| `l_x`, `l_y`, `l_z` | 无（必选） | $\mu\text{m}$ | 器件边界 $[0, l_x] \times [0, l_y] \times [0, l_z]$ |
| `electrodes`, `p_x`, `p_y`, `x_ele_num`, `y_ele_num`, `read_ele_num` | 见 [device.md](device.md) | $\mu\text{m}$ / 个 | 居中读出电极布局、间距与数量；`electrodes` 为 `"strip"`/`"pixel"` 时同时决定绘图类型，`"pixel"` 为 `collect_by_diffusion` 前提 |
| `read_out_contact` | 无（必选） | 无 | 读出电极字典列表，每项含 `"name"`；单电极重复排布时可选 `"y_span"`（默认 `0`，控制 `y` 向近邻跨度；`x` 向跨度取场对象 `cells_either_side`） |
| `det_name`, `det_model` | `det_name` 默认文件名词干；`det_model` 无（绘图必选） | 无 | 器件名称（用于报错信息）与模型标识（用于 `<det_model>_drift_path` 文件名） |
| `max_drift_time_ns` | 无（缺省时按器件估计，见 [单步推进与停止条件](#单步推进与停止条件) 第 1 步） | $\text{ns}$ | 单团簇最大漂移时长，正的有限数 |
| `material`, `temperature` | 无（必选） | 无, $\text{K}$ | 材料名称（传入 [model.md](model.md) 的 `Material`）与器件温度 $T$ |
| `defect.irradiation_model` | 无 `defect` 块时为 `None` | 无 | 映射为 `irradiation_model`；未写 `enable_trapping` 时，非 `None` 即开启载流子俘获 |
| `enable_trapping` | 未写时为 `irradiation_model` 是否非 `None` | 无 | 为真时按场的俘获率俘获；写了就与 `irradiation_model` 无关 |
| `enable_lifetime_decay` | `False` | 无 | 为真时加有限寿命衰减，须同时写 `electron_lifetime`、`hole_lifetime` |
| `electron_lifetime`, `hole_lifetime` | 无（`enable_lifetime_decay` 为真时必选） | $\text{s}$ | 电子、空穴的寿命 $\tau$，大于 $0$ |
| `trapping_model.mode` | `"deterministic"` | 无 | `"deterministic"` 为指数衰减的平均值，`"stochastic"` 为逐个载流子的单向随机俘获与有限寿命损失（不提供沿原未俘获轨迹的释放） |
| `trapping_model.trapping_rate_scale.electron`, `.hole` | `1` | 无 | 场俘获率的倍率 $s$，不小于 $0$ |
| `trapping_model.spatial_variation.enabled` | `False` | 无 | 为真时俘获率乘空间涨落因子，下面各键须写全 |
| `trapping_model.spatial_variation.seed`, `.cell_size_um`, `.lognormal_sigma` | 无（`enabled` 为真时必选） | 无, $\mu\text{m}$, 无 | 单元编号用的种子（整数）、立方体单元边长、对数正态的 $\sigma$；数值无出处、待拟合 |
| `trapping_model.spatial_variation.interface.enabled` | `False` | 无 | 为真时加接触面附近的俘获增强 |
| `trapping_model.spatial_variation.interface.depth_um`, `.profile_um`, `.factor.electron`, `.factor.hole` | 无（`interface.enabled` 为真时必选） | $\mu\text{m}$, $\mu\text{m}$, 无, 无 | 增强范围 $d_0$、衰减长度 $\lambda$、接触面上的倍数 $F$；数值无出处、待拟合 |
| `trapping_model.enabled`, `trapping_model.lifetime_enabled` | 未写为不限制 | 无 | 写成 `false` 时关掉俘获、寿命衰减，只能关不能开 |
| `mobility_model` | 材料缺省模型 | 无 | 漂移与扩散的迁移率模型，见 [model.md](model.md) |
| `enable_gain`, `avalanche_model` | `False`, 材料缺省模型 | 无 | `enable_gain` 为真时 `has_avalanche` 为真并启用 `CalCurrentGain`；支持 `"vanOverstraeten"`、`"Okuto"`、`"Hatakeyama"`、`"Thornber"` |
| `gain_pair_threshold` | `0.05` | 对 | `"local_path"` 模式下触发发射新增益团簇的最小累积对数（负值截断为 `0.0`） |
| `gain_max_carriers` | `50000` | 团簇 | `"local_path"` 模式下单事例允许生成的最大增益团簇数（`write_laser_deposit_currents` 的各宽度组合计）；$\le 0$ 时不设上限 |
| `local_gain_emit_slices` | `1` | 团簇 | `"local_path"` 模式下每次发射生成的等量子团簇数（至少 `1`） |
| `e_width_x`, `e_width_y` | 无（`collect_by_diffusion` 必选） | $\mu\text{m}$ | 纯扩散收集模式下每个像素中心矩形收集区尺寸 |
| `doping.Donors`, `doping.Acceptors` | 无（`collect_by_diffusion` 必选） | $\text{cm}^{-3}$ | 纯扩散收集模式下用于求零场电子迁移率的施主、受主浓度数值 |

### `current.h5` 文件格式

`append_currents(path, electrodes, dt, record)` 追加一个 `EventCurrents`，`append_sparse_currents(path, electrodes, dt, record)` 追加一个 `SparseEventCurrents`（字段见下节）。批量写入时，用 `with CurrentsWriter(path, electrodes, dt) as writer`，逐事例调用 `writer.append(record)`（稠密输入）或 `writer.append_sparse(record)`（稀疏输入）。命令行流程由 `CurrentsWriter` 或 `append_sparse_currents` 写出，`append_currents` 命令行不调用，留作单次追加稠密记录的脚本与测试接口。同一个写入器只在首次追加时检查或创建文件头（`writer.create()` 在没有事例时也写出文件头），并在后续事例中复用打开的文件。写入器关闭后再次写入或重入上下文会抛出带文件路径的 `ValueError`。

新文件在首次追加时创建，电极名称按顺序写入 UTF-8 的 `electrodes` 数据集。每个事例只存储至少一个时间箱的电流非零或净电荷非零的电极。一维 `charge` 和各电极的 `current` 波形均按 `index` 的顺序写入。全零事例仍写入事例记录，`stored` 为零，对应的下标、波形和电荷为空。

兼容追加使用旧 `electrodes` 属性和二维 `charge` 的文件，也支持使用新版稀疏布局的既有文件。追加保留原布局，电极名称、数量、顺序和 `dt` 必须与文件一致。`dt` 与 `read_currents_dt` 采用相同的正有限实数标量规则。稀疏输入的下标须为严格递增且在范围内的一维 NumPy 整数数组。写入的电流与净电荷须为有限值。读取时，`read_currents` 将未存储的波形和一维电荷按电极补零，二维电荷保留每个电极的原值。带种子的文件中，文件属性 `seed` 须为不超过 `2**63 - 1` 的正整数（浮点、字符串、布尔或数组不截断取整），否则读取与追加均抛出 `ValueError: <path>: 'seed' attribute: seed must be ...`；每行 `event_seed` 须等于 `event_seed(seed, event)`。读取波形（`read_currents`、`read_sparse_currents`）和只读净电荷（`read_sparse_charges`、`iter_sparse_charges`）在返回首行前核对全部行，追加时打开已有文件核对已有行，并在创建文件或改动任何列之前核对待追加的行。不符时抛出 `ValueError: <path>: event <事例号> has event_seed <值>, not event_seed(<seed>, <事例号>)`，因此只改事例号而不改种子的行会被拒绝；行序不作要求。

追加时，`sensitive_pairs` 和 `carriers_without_field` 各自沿用文件已有的列设置。`carriers_low_field` 和 `carriers_born` 可按事例省略。首次提供某一可选列时，写入器为此前的事例回填 `NaN`。后续事例缺少已有的可选列值时也写入 `NaN`，读回为 `None`。

读取时检查电极数、各事例列的长度以及 `index`、`current` 和 `charge` 的形状。`count`、`stored`、`index` 和可选的 `n_electrodes` 必须使用整数类型。计数须非负，每个事例的电极下标须在 `[0, n_electrodes)` 内严格递增。浮点、布尔、负值、越界或重复下标会触发带文件路径和字段名的 `ValueError`。可选漂移列缺失时，读取器在内存中以 `NaN` 填充。缺失值和文件中已有的 `NaN` 均返回为 `None`。

**文件属性（Attributes）**

| 属性名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | 字符串数组 | 无 | 读出电极名称列表，顺序与二维 `charge` 的列顺序一致。稀疏布局使用同名数据集 |
| `n_electrodes` | 整数（可选） | 个 | 读出电极总数，存在时须等于电极名称数 |
| `dt` | `float64` | $\text{s}$ | 时间箱宽度（等于 `t_bin`） |
| `seed` | `int64`（可选） | 无 | 作业种子；给定 `seed` 或作业已播种时写，事例种子由它派生 |

**数据集（Datasets）**

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | `(n_electrodes,)`, UTF-8 字符串 | 无 | 稀疏布局使用的读出电极名称列表，按电极下标排列 |
| `event` | `(events,)`, `int64` | 无 | 事例编号（`write_laser_currents`［仅脚本使用］与 `write_laser_deposit_currents` 写入时为 `0`） |
| `event_seed` | `(events,)`, `int64`（可选） | 无 | 该事例的明文整数种子 `event_seed(seed, event)`；写 `seed` 属性时存在 |
| `t0` | `(events,)`, `float64` | $\text{s}$ | 该事例首个时间箱左边界时刻（等于 `t_start`） |
| `count` | `(events,)`, `int64` | 箱 | 该事例的时间箱数（等于 `n_bin`） |
| `pairs` | `(events,)`, `float64` | 对 | 该事例输入的电子-空穴对总数（雪崩倍增前） |
| `sensitive_pairs` | `(events,)`, `float64`（可选） | 对 | 器件内且电极阵列上方、产生于非导电区的电子-空穴对数（求解场漂移写出时存在） |
| `carriers_without_field` | `(events,)`, `float64`（可选） | 个 | 因 `"no_field"` 停止的团簇（含增益团簇）在停止时尚未被俘获的载流子总数（求解场漂移写出时存在） |
| `carriers_low_field` | `(events,)`, `float64`（可选） | 个 | 因 `"low_field"` 停止的团簇在停止时尚未被俘获的载流子总数 |
| `carriers_born` | `(events,)`, `float64`（可选） | 个 | 非导电区出生的总漂移载流子数，包含初级和雪崩增益载流子 |
| `charge` | `(events, n_electrodes)` 或 `(sum(stored),)`, `float64` | $\text{C}$ | 带符号净感应电荷。二维布局按全部电极排列，一维布局与 `index` 逐项对应 |
| `stored` | `(events,)`, `int64` | 个 | 该事例在 `index` 中记录的电极数 |
| `index` | `(sum(stored),)`, `int64` | 无 | 每个被存储电极在 `electrodes` 中的下标（从 `0` 起），按 `stored` 切分到各事例 |
| `current` | `(sum(stored * count),)`, `float64`（gzip） | $\text{A}$ | 各被存储电极在 `count` 个时间箱内的平均感应电流，按事例与存储电极顺序首尾拼接 |

### `drift_steps.h5` 文件格式

`current.record_steps` 为 `true` 时，`write_induced_currents(..., record_steps=True)` 在 `current.h5` 旁另写 `drift_steps.h5`（多位置为 `drift_steps.<位置>.h5`），记下每个事例每个团簇的漂移路径和各步末的存活数；不设这个键时不写这个文件，`current.h5`、`Drifted.end_remaining` 与全部计算都和没有这个键时一样。文件与 `current.h5` 同样先写进临时文件夹，全部事例写完才换成正式文件。由 `drift_steps.py` 读写。

| 数据集或属性 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| 属性 `format` | `int64` | 无 | 格式号，现为 `1` |
| 属性 `loss` | `str` | 无 | 这个文件里的损失是哪一种：`"none"`（俘获与寿命衰减都没开，步末存活数恒等于初始数）、`"trapping"`（只开俘获）、`"lifetime"`（只开寿命衰减）、`"trapping_and_lifetime"`（两者都开） |
| 属性 `mode` | `str` | 无 | `trapping_model.mode`：`"deterministic"` 或 `"stochastic"` |
| `event` | `(clusters,)`, `int64` | 无 | 团簇所属事例的编号；同一事例的团簇相邻，事例顺序同 `current.h5` |
| `carriers` | `(clusters,)`, `float64` | 个 | 团簇出发时的带符号载流子数：电子为负，空穴为正 |
| `gain` | `(clusters,)`, `bool` | 无 | 是否雪崩倍增产生的团簇（`CalCurrentGain` 漂移的） |
| `reason` | `(clusters,)`, 变长字符串 | 无 | 停止原因，同 `Drifted.reasons` |
| `points` | `(clusters,)`, `int64` | 个 | 团簇路径的点数，至少 `1`；步数为 `points - 1` |
| `path` | `(sum(points), 4)`, `float64`（gzip） | $\mu\text{m}$, $\text{s}$ | 各团簇路径点 $x$、$y$、$z$、$t$ 首尾拼接，出发点在先 |
| `step_end` | `(sum(points - 1),)`, `float64`（gzip） | 个 | 各团簇每一步结束时的带符号存活数首尾拼接，即 `survivors_and_ends` 的第二个返回值 |

第 $m$ 步的损失是 $|N_{m-1}| - |N_m|$，其中 $N_0$ 为 `carriers`、$N_m$ 为 `step_end`。文件能区分的只有属性 `loss` 给出的那几种情形：两者都开时每一步只有俘获率与 $1/\tau$ 之和的损失，文件里不分开，不能当作纯俘获。损失发生在这一步的路径上，文件不记具体位置；`step_losses` 给出的步中点只是这一步两端点的平均，是估计的位置，不是俘获坐标。只有一个点的团簇（出发即停）没有步，`step_end` 里没有它的项。

`read_drift_steps(path)` 读回 `DriftSteps`（上表各列，另有 `cluster(k)` 取第 $k$ 个团簇的 `ClusterSteps`）；文件不存在时抛 `FileNotFoundError`，写明这个节点没有开 `current.record_steps`，格式号不是 `1` 时抛 `ValueError`。`step_losses(cluster)` 返回 `(lost, middle)`：各步损失数（无符号）与步中点（$\mu\text{m}$）。

### 稀疏读取接口

本节稀疏读取接口（`read_sparse_currents`、`SparseCurrents`、`read_sparse_charges`、`iter_sparse_charges`、`SparseCharges`、`SparseEventCharges`）中，`read_sparse_charges` 供分析环节读收集效率与收集电荷，`read_sparse_currents` 供跨点平均电流读取；读出等其余环节仍通过 `read_currents` 读入，其余接口留作脚本与测试读取大 `current.h5` 文件。

- `read_sparse_currents(path)` 返回 `SparseCurrents(electrodes, n_electrodes, dt, events, seed)`，`seed` 为作业种子。每个 `SparseEventCurrents` 含事例号、`t0`、时间箱数 `count`、严格递增的零起始电极下标 `index`、形状为 `(len(index), count)` 的波形（A）、与下标一一对应的净电荷（C）、`pairs`、可选漂移字段和明文事例种子 `event_seed`（文件未带种子时为 `None`）。二维电荷布局还保留净电荷非零但没有存储波形的电极，该行波形填零；一维布局沿用文件中的电极下标。
- `read_sparse_charges(path, *, include_electrodes=True)` 返回 `SparseCharges(electrodes, n_electrodes, dt, events)`。`iter_sparse_charges(path)` 逐事例返回相同的 `SparseEventCharges`，记录包含事例号、`index`、`charge`、`pairs` 和可选漂移字段。二维布局逐事例读取电荷，只保留非零值；一维布局保留与 `index` 对应的所有电荷。迭代器和 `include_electrodes=False` 都跳过电极名称数据集的解码，后者将 `electrodes` 返回为空列表。`read_sparse_charges` 不解码波形，但与 `read_currents` 一样校验种子布局：`seed` 属性与 `event_seed` 数据集须同时存在，`event_seed` 须为长度等于事例数的整数数组，否则抛出 `ValueError`。
- 两类稀疏读取器都检查文件布局及每个事例的电极下标。空事例仍返回一条记录，下标和电荷为空，波形形状为 `(0, count)`。仅电荷的接口检查波形数据集的形状，跳过波形值的读取。
- `read_currents_dt(path)` 以只读模式打开文件，只读取 `dt` 属性（s）。`dt` 须为正有限实数标量；缺失、非标量（含单元素与多元素数组）、布尔、字符串、复数、`timedelta64`、非正、`NaN` 或 `±Inf` 时统一抛出含文件路径与 `'dt'` 字段名的 `ValueError`。

### 按事例分片计算

`write_induced_currents` 接受可选关键字参数 `field_loader`。它是可用 pickle 序列化的无参函数或可调用对象，每个 `spawn` 子进程用它重新加载同一份场解。未提供加载器、没有作业种子或启用 `record_steps` 时，所有事例都在主进程计算。主进程始终按原顺序计算前 `plots` 个绘图事例。剩余事例按一维场每进程至少 32 个、多维场每进程至少 4 个计算进程数上限。雪崩器件在启动进程池前先检查击穿。

`worker_budget` 按可用核数（含 `PYTHON_CPU_COUNT` 和批作业限制）、外层并发数 `RASER_LOCAL_WORKERS` 和可用内存的 80% 分配资源，每个子进程预留 512 MiB。预算不足两个进程时串行计算。每个子进程将 BLAS 和 OpenMP 限为单线程，首次启动时尝试将 nice 值增加 10，已降过优先级的作业不再累加。队列最多容纳进程数两倍的分片。各事例沿用原事例种子和作业空间种子，主进程逐事例按原顺序写入稀疏电流、累计停止统计并记录首个无场位置。同一输入和种子下，数据集、属性与串行计算逐位一致。分片失败时保留原电流文件。

### 绘图输出

`write_induced_currents(deposits_path, currents_path, my_d, my_f, plots=0, plot_path=None, detector=None, *, seed=None, events=None, record_steps=False, extra_attrs=None, field_loader=None)` 把电流写进 `currents_path`，事例取自上游传入的 `events`，或在缺省时从 `deposits_path` 读取；`seed` 为作业种子，缺省取 `current_seed()`，并写入文件的 `seed` 属性与 `event_seed` 数据集；可选的 `extra_attrs` 映射在临时文件原子替换 `currents_path` 之前一并写入 HDF5 根属性（供惰性预筛记录 `pre_screened_by` 与 `pre_screened_skipped`）；缺省 `plots=0` 时不画图，`plot_path` 不用给。`plots > 0` 时先删掉 `<plot_path>` 里以 `current_`、`drift_path_`、`charge_per_electrode_` 开头的旧图，再为前 `plots` 个事例在 `<plot_path>` 下生成漂移路径图、电流波形图及（条形/像素布局下的）收集电荷图，图名后接事例号 `<event>`，环节传入的 `plots` 是 `current.plots`，`plot_path` 在 `current` 自己的节点里；`write_laser_currents`（命令行不调用，供脚本与测试直接使用）与 `write_laser_deposit_currents` 在提供 `plot_path` 时仅生成电流波形图，事例号为 `0`；两者都先在 `currents_path` 同目录的临时文件夹里写出、在 `plot_path` 里的空临时文件夹里画图，核实每张图的 PNG、PDF 均为非空文件并移入 `plot_path` 后才替换 `currents_path`，增益超限、写出、画图、图缺失、目标冲突或移动任一步失败时原有目标文件逐字节不变。

| 文件名 | 内容 | 单位 |
| --- | --- | --- |
| `drift_path_<event>.png`, `.pdf` | 三幅都按真实比例（三轴等长单位）。上半图为三维切片：横向以本事例全部路径和沉积点的 $x$、$y$ 包络为中心，每边取包络的 1.2 倍与器件厚度 $l_z$ 中较大者，夹在器件 $[0, l_x] \times [0, l_y]$ 内，深度取整个 $0 \ldots l_z$，画切片的边框；切片小于器件时框内左上角注明 `Slice x <x0>–<x1> µm, y <y0>–<y1> µm`。下左为 $x$-$z$ 投影，横向与切片相同，纵轴为整个器件深度；下右为 $x$-$y$ 俯视，范围取路径与沉积点的横向包络加边距，开启雪崩增益时每条增益路径的起点画成一个白边黑点（同一点出发的增益空穴和增益电子只画一个，图例 `gain starts`），与原生载流子穿过增益层的位置对照。沉积点为灰（有径迹号时逐径迹连成线），空穴红、电子蓝，原生路径线宽 1.3；增益空穴橙、增益电子浅蓝，线宽 0.5、半透明（$\alpha = 0.5$）。图例在两幅下图上方，每行最多三项，开启雪崩增益时分两行 | 空间轴 $\mu\text{m}$ |
| `current_<event>.png`, `.pdf`（多个读出电极时为 `current_<event>_electrode_<k>`） | 仅对存在非零电流分量的第 $k$ 号电极（从 `1` 起）绘制 `electrons`、`holes`、`total`（开启雪崩时含 `gain electrons`、`gain holes`）波形 | `Time [ns]`, `Current [μA]`；`write_induced_currents` 画的各事例共用一条时间轴：从时间零点（或更早的最早起点）到所画事例中最晚的电流末端，不随事例滑动，记录窗之外画零电平，曲线从零跳起、落回零；`draw_currents` 不给 `window` 时从时间零点画到本事例电流的末端（见[出图](../supports/figures.md#坐标轴与单位)） |
| `charge_per_electrode_<event>.png`, `.pdf` | `is_strip` 为真时绘各条收集电荷散点图；`is_pixel` 为真时绘二维像素分布（viridis 色表，带色标，零电荷的格子留空）；数值为各电极的净电荷，纵轴（二维像素图为色轴）标题为 `Charge [fC]`；条形图横轴为各条中心的 `x [μm]`，像素图两轴为 `x [μm]`、`y [μm]`，格子按电极的实际位置排 | $\text{fC}$、$\mu\text{m}$ |

`draw_drift_path` 在三维图、$x$-$z$ 投影和 $x$-$y$ 俯视中逐条保留非空路径的所有采样点。各条路径的点数可以不同，只有起点的路径没有可绘制的线段。

`write_induced_currents` 把事例的 `track_id` 列交给 `draw_drift_path` 的 `track_ids`：同一 `track_id` 的沉积点按步序连成一条线，次级粒子是另一条径迹、各自成线，不同径迹的沉积点不相连，只有一个沉积点的径迹只画点；沉积不带 `track_id`（该列只有 Geant4 步写出）时只画点。三个视图的图层自下而上为增益载流子、原生载流子、增益起点、沉积。$x$-$z$ 投影的纵轴总含器件的两个表面 $z = 0$ 与 $z = l_z$；所有团簇都没有漂移步时（例如沉积全落在导电区、当场收集），投影框内左上角注明 `No drifting carriers`。

`draw_currents` 按时间箱中心计算信号范围，再向两侧各扩展半个箱宽，限于首箱左边界和末箱右边界之间。该函数可接收 `electrode_indices` 和 `n_electrodes`。稀疏输入中，波形数组第 `r` 行对应从 0 开始的电极编号 `electrode_indices[r]`。所有波形数组（包括传入的增益分量）须有相同的二维形状和至少一个时间箱，索引数须等于波形行数。稀疏模式须显式提供正整数 `n_electrodes`，表示器件的电极总数。仅当总数为 1 时，文件名才省略 `_electrode_<k>`。多电极器件即使只有一行活跃波形，也用 `k = electrode_indices[r] + 1`。稠密输入按行号编号，电极总数等于行数。`draw_currents` 返回所画每个电极的 PNG 路径（同名 PDF 存在同一目录）。

`pixel_cells`、`pixel_map` 和 `charge_collection_pixel` 可接收 `electrode_indices`，它与一维 `charge` 逐项对应。电极编号 `i = ix * y_ele_num + jy`，上限为 `x_ele_num * y_ele_num`（不含），两个维度都须为正整数。稀疏 `pixel_cells` 按输入顺序返回非零项，稠密调用仍返回所有像素。`pixel_map` 对两种输入都只返回净电荷非零的像素。返回数组的形状为 `(pixels, 5)`，每行依次给出一个像素的 $x$ 下界、$x$ 上界、$y$ 下界、$y$ 上界（μm）和净电荷（fC）。`charge_collection_strip` 也可接收 `electrode_indices`，上限为 `x_ele_num`（不含），稀疏调用在对应的条形电极中心标出非零电荷。

稀疏索引须为唯一的非负整数，浮点数和布尔值均无效。索引类型、范围、重复、长度或稀疏数组维度不符时抛出 `ValueError`。

## 参考文献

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
