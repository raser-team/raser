# 材料与物理模型（`core/model`）

`src/raser/core/model/` 接收 [器件定义](device.md) 从 [探测器组件](../components/device.md) 解析出的材料名 `material`、工作温度 `temperature`、掺杂浓度、迁移率模型名 `mobility_model` 与碰撞电离模型名 `avalanche_model`，以及 [器件场](field.md) 和 [载流子输运](current.md) 传入的局部电场强度与载流子浓度。该包定义硅（`"Si"`）、4H 碳化硅（`"SiC"`）与金刚石（`"Diamond"`）的相对介电常数、有效质量、载流子迁移率、碰撞电离系数、能带结构、本征载流子浓度、杂质不完全电离与 Shockley-Read-Hall（SRH）复合模型，并通过 `Formula` 将同一套物理表达式同时编译为 Python 数值求值函数与 DEVSIM 符号方程。计算出的相对介电常数交给 [器件定义](device.md) 估算平行板结电容并交给 [器件场](field.md) 求解泊松方程与条间互容，能带、SRH 复合、不完全电离与碰撞电离的符号表达式和材料参数交给 [器件场](field.md) 执行 DEVSIM 漂移-扩散求解、一维平板雪崩增益积分与铝注入阻性层方阻计算，迁移率与碰撞电离系数的 Python 数值结果交给 [载流子输运](current.md) 计算载流子漂移、热扩散与多维路径雪崩倍增。

## 物理

### 介电常数与有效质量

半导体的静态相对介电常数决定给定空间电荷下的静电势分布与几何电容，电子与空穴有效质量表征载流子在晶格周期势场中对外力的惯性响应。材料介电常数与有效质量由自由空间基准常数按比例给出：

$$\varepsilon = \varepsilon_r \varepsilon_0, \qquad m_n^* = \left(\frac{m_n^*}{m_e}\right) m_e, \qquad m_p^* = \left(\frac{m_p^*}{m_e}\right) m_e \tag{1}$$

其中：

- $\varepsilon$：材料介电常数，在 DEVSIM 场求解中单位为 $\text{F/cm}$，在平行板电容估算中单位为 $\text{F/m}$；
- $\varepsilon_r$：无量纲相对介电常数（代码中为 `RELATIVE_PERMITTIVITY` 与 `Material.permittivity`），`"Si"` 取 `11.9`，`"SiC"`（4H-SiC，沿 $c$ 轴）取 `9.76`，`"Diamond"` 取 `5.7`；
- $\varepsilon_0$：真空介电常数，取 $8.8541878128\times 10^{-12}\ \text{F/m}$（CODATA 2018；在 DEVSIM 场求解中以 $\text{F/cm}$ 计为 $8.8541878128\times 10^{-14}\ \text{F/cm}$）；
- $m_e$：自由电子静止质量，取 CODATA 2018 值 $9.1093837015\times 10^{-31}\ \text{kg}$（`constants.py` 的 `ELECTRON_MASS_KG`）；
- $m_n^*, m_p^*$：电子与空穴有效质量，$\text{kg}$（代码中为 `Material.electron_mass` 与 `Material.hole_mass`）。

各材料在 `Material.mat_database`（`material.py`）中的基础物性与缺省选用的模型如下表：

| 材料名（`mat_name`） | 相对介电常数 `RELATIVE_PERMITTIVITY` | 电子有效质量 `electron_mass`（$\text{kg}$） | 空穴有效质量 `hole_mass`（$\text{kg}$） | 缺省 `mobility_model` | 缺省 `avalanche_model` |
| --- | --- | --- | --- | --- | --- |
| `"Si"` | `11.9` | `0.26 * m_e` | `0.386 * m_e` | `"Selberherr"` | `"vanOverstraeten"` |
| `"SiC"` | `9.76` | `0.29 * m_e` | `1.0 * m_e` | `"Das"` | `"Hatakeyama"` |
| `"Diamond"` | `5.7` | 未设置 | 未设置 | `"Pernegger"` | `None` |

相对介电常数定义在 `material.py` 的全局字典 `RELATIVE_PERMITTIVITY` 中，并在 `Material(mat_name).mat_database()` 中赋给 `self.permittivity`；有效质量在 `Material.mat_database()` 中赋给 `self.electron_mass` 与 `self.hole_mass`（`"SiC"` 取 4H-SiC 纵向有效质量，`"Diamond"` 未设置）。在调用关系上，[device.md](device.md) 的 `Detector.capacitance`（`src/raser/core/device/build_device.py`）读取 `Material(self.material).permittivity` 估算平行板结电容；[field.md](field.md) 的 `CreateSiliconConstant`、`CreateSiliconCarbideConstant`、`CreateDiamondConstant`（`src/raser/core/field/create_parameter.py`）读取 `RELATIVE_PERMITTIVITY` 设置 DEVSIM 区域参数 `eps` 与 `Permittivity`；[field.md](field.md) 的 `capacitances`（`src/raser/core/field/solver_section.py`）读取 `Material(MyDetector.material).permittivity`，将真空介电常数下求得的权重场接触电荷换算为周期性条形电极的单位长度互容（$\text{F/cm}$）。硅的相对介电常数见文献 [1]（附录 G）。

### 迁移率

载流子在低电场下受晶格声子散射（`L`）与电离杂质散射（`I`）共同决定低场迁移率 $\mu_{LI}$，在高电场驱动（`F`）下漂移速度趋近饱和速度 $v_{\text{sat}}$，使有效迁移率 $\mu(T, N_{\text{eff}}, E)$ 随场强升高而降低。近似：迁移率只由这三项决定，载流子-载流子散射（`C`）与表面散射（`S`）略去。定义对 $300\ \text{K}$ 归一化的无量纲温度为：

$$t = \frac{T}{300} \tag{2}$$

对于硅（`"Si"`）的缺省 `"Selberherr"` 模型，低场迁移率采用 Caughey–Thomas 形式，高场饱和分别按空穴（$\beta_p = 1.0$）与电子（$\beta_n = 2$）给出：

$$\mu_{LI} = \mu_{\min} + \frac{\mu_L - \mu_{\min}}{1 + \bigl(|N_{\text{eff}}| / C_{\text{ref}}\bigr)^{\alpha}} \tag{3}$$

$$\mu_p(T, N_{\text{eff}}, E) = \frac{\mu_{LI,p}}{1 + \mu_{LI,p} E / v_{\text{sat},p}} \tag{4}$$

$$\mu_n(T, N_{\text{eff}}, E) = \frac{2\mu_{LI,n}}{1 + \Bigl[1 + \bigl(2\mu_{LI,n} E / v_{\text{sat},n}\bigr)^{\beta_n}\Bigr]^{1/\beta_n}} \tag{5}$$

对于 4H 碳化硅（`"SiC"`）的缺省 `"Das"` 模型，低场杂质散射项分子直接取 $\mu_L$（不减 $\mu_{\min}$），高场饱和采用 Canali 形式；金刚石（`"Diamond"`）的缺省 `"Pernegger"` 模型取 $\mu_{LI} = \mu_L$，与温度和掺杂无关，高场饱和是式 (7) 取 $\beta = 1$：

$$\mu_{LI} = \mu_{\min} + \frac{\mu_L}{1 + \bigl(|N_{\text{eff}}| / C_{\text{ref}}\bigr)^{\alpha}} \tag{6}$$

$$\mu(T, N_{\text{eff}}, E) = \frac{\mu_{LI}}{\Bigl[1 + \bigl(\mu_{LI} E / v_{\text{sat}}\bigr)^{\beta}\Bigr]^{1/\beta}} \tag{7}$$

对于硅（`"Si"`）的备选 `"Reggiani"` 模型，代码按输入净掺杂 `input_doping` 的符号区分施主浓度 $N_D = \max(N_{\text{eff}}, 0)$ 与受主浓度 $N_A = \max(-N_{\text{eff}}, 0)$，计入超高掺杂下的第二级下降项 $\mu_1$：

$$\mu_0 = \frac{\mu_{0,d} N_D + \mu_{0,a} N_A}{N_D + N_A}, \qquad \mu_1 = \frac{\mu_{1,d} N_D + \mu_{1,a} N_A}{N_D + N_A} \tag{8}$$

因 $N_D$、$N_A$ 至多一个非零，式 (8) 在 $N_{\text{eff}} > 0$ 时就是 $\mu_0 = \mu_{0,d}$、$\mu_1 = \mu_{1,d}$，在 $N_{\text{eff}} < 0$ 时就是受主值。当 $N_{\text{eff}} \to 0^\pm$ 时，式 (9) 第二项趋于 $\mu_L - \mu_0$、第三项趋于 $0$，因此 $\mu_{LI}$ 在 $N_{\text{eff}} = 0$ 处左右连续并等于 $\mu_L$。第三项的指数为 $-2$；代码将其中的 $u = N_D / C_{s,d} + N_A / C_{s,a}$ 等价写成 $-\mu_1 u^2 / (1 + u^2)$，避免 $N_{\text{eff}} = 0$ 处求 $0^{-2}$ 奇异。

$$\mu_{LI} = \mu_0 + \frac{\mu_L - \mu_0}{1 + (N_D / C_{r,d})^{\alpha_d} + (N_A / C_{r,a})^{\alpha_a}} - \frac{\mu_1}{1 + (N_D / C_{s,d} + N_A / C_{s,a})^{-2}} \tag{9}$$

$$\mu_p(T, N_{\text{eff}}, E) = \frac{\mu_{LI,p}}{\Bigl[1 + \bigl(\mu_{LI,p} E / v_{\text{sat},p}\bigr)^{\beta_{p,1} + \beta_{p,2}}\Bigr]^{1/\beta_{p,1}}}, \qquad \mu_n(T, N_{\text{eff}}, E) = \frac{\mu_{LI,n}}{\Bigl[1 + \bigl(\mu_{LI,n} E / v_{\text{sat},n}\bigr)^{\beta_n}\Bigr]^{1/\beta_n}} \tag{10}$$

其中：

- $T$：器件温度（`temperature`），$\text{K}$；$t = T/300$ 为无量纲归一化温度；
- $N_{\text{eff}}$：局部有效净掺杂浓度（`input_doping`），$\text{cm}^{-3}$；$N_D, N_A$ 为 `"Reggiani"` 模型按 $N_{\text{eff}}$ 正负号拆分出的施主与受主浓度，$\text{cm}^{-3}$；
- $E$：电场强度（`electric_field`），$\text{V/cm}$；
- $\mu_L$：纯晶格声子散射迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$（空穴带下标 $p$，电子带下标 $n$）；
- $\mu_{\min}, \mu_0, \mu_1$：重掺杂极限下的基准与修正迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$（下标 $d, a$ 分别对应施主与受主）；
- $C_{\text{ref}}, C_{r,d}, C_{r,a}, C_{s,d}, C_{s,a}$：杂质散射特征参考掺杂浓度，$\text{cm}^{-3}$；
- $\alpha, \alpha_d, \alpha_a$：杂质散射无量纲幂指数；
- $v_{\text{sat}}$：高场饱和漂移速度，$\text{cm/s}$；
- $\beta, \beta_{p,1}, \beta_{p,2}$：高场速度饱和过渡区无量纲幂指数；
- $\mu_{LI}, \mu$：低场掺杂修正迁移率与含高场饱和的总迁移率，$\text{cm}^2/(\text{V}\cdot\text{s})$。

三种材料缺省选用的模型（`"Selberherr"`、`"Das"`、`"Pernegger"`，对应式 (3)–(7)）的全部参数取值如下表：

| 材料与模型 | 载流子（`charge`） | $\mu_L$（$\text{cm}^2/(\text{V}\cdot\text{s})$） | $\mu_{\min}$（$\text{cm}^2/(\text{V}\cdot\text{s})$） | $C_{\text{ref}}$（$\text{cm}^{-3}$） | $\alpha$（无量纲） | $\beta$（无量纲） | $v_{\text{sat}}$（$\text{cm/s}$） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `"Si"` / `"Selberherr"` | 空穴（`> 0`） | $460.0\,t^{-2.18}$ | $45.0\,t^{-0.45}$ | $2.23\times 10^{17}\,t^{3.2}$ | $0.72\,t^{0.065}$ | $1.0$ | $9.05\times 10^6\sqrt{\tanh(312.0/T)}$ |
| `"Si"` / `"Selberherr"` | 电子（`<= 0`） | $1430.0\,t^{-2.0}$ | $80.0\,t^{-0.45}$ | $1.12\times 10^{17}\,t^{3.2}$ | $0.72\,t^{0.065}$ | $2$ | $1.45\times 10^7\sqrt{\tanh(155.0/T)}$ |
| `"SiC"` / `"Das"` | 空穴（`> 0`） | $124\,t^{-2}$ | $15.9$ | $1.76\times 10^{19}$ | $0.34$ | $1.213\,t^{0.17}$ | $2\times 10^7\,t^{0.52}$ |
| `"SiC"` / `"Das"` | 电子（`<= 0`） | $947\,t^{-2}$ | $0$ | $1.94\times 10^{17}$ | $0.61$ | $1\cdot t^{0.66}$ | $2\times 10^7\,t^{0.87}$ |
| `"Diamond"` / `"Pernegger"` | 空穴（`> 0`） | $2064$ | $0$ | — | — | $1$ | $1.41\times 10^7$ |
| `"Diamond"` / `"Pernegger"` | 电子（`<= 0`） | $1714$ | $0$ | — | — | $1$ | $0.96\times 10^7$ |

硅的备选 `"Reggiani"` 模型（对应式 (8)–(10)）的全部参数取值如下表：

| 参数 | 空穴（`charge > 0`） | 电子（`charge <= 0`） | 单位 |
| --- | --- | --- | --- |
| $\mu_L$ | $470.50\,t^{-2.16}$ | $1441.0\,t^{-2.45 + 0.07t}$ | $\text{cm}^2/(\text{V}\cdot\text{s})$ |
| $\mu_{0,d}, \mu_{0,a}$ | $90.0\,t^{-1.3},\; 44.0\,t^{-0.8}$ | $62.2\,t^{-1.3},\; 132.0\,t^{-1.3}$ | $\text{cm}^2/(\text{V}\cdot\text{s})$ |
| $\mu_{1,d}, \mu_{1,a}$ | $28.2\,t^{-2.0},\; 28.2\,t^{-0.2}$ | $48.6\,t^{-0.7},\; 73.5\,t^{-1.25}$ | $\text{cm}^2/(\text{V}\cdot\text{s})$ |
| $\alpha_d, \alpha_a$ | $0.77,\; 0.719$ | $0.68,\; 0.72$ | 无量纲 |
| $C_{r,d}, C_{r,a}$ | $1.30\times 10^{18}\,t^{2.2},\; 2.45\times 10^{17}\,t^{3.1}$ | $8.30\times 10^{16}\,t^{3.65},\; 1.22\times 10^{17}\,t^{2.65}$ | $\text{cm}^{-3}$ |
| $C_{s,d}, C_{s,a}$ | $1.10\times 10^{18}\,t^{6.2},\; 6.10\times 10^{20}$ | $4\times 10^{20},\; 7\times 10^{20}$ | $\text{cm}^{-3}$ |
| $\beta_{p,1}$ 或 $\beta_n$ | $2\,t^{-0.2} + \dfrac{0.6 N_A^2}{N_A^2 + (8\times 10^{17})^2} + \dfrac{0.6 N_D^2}{N_D^2 + (10^{19})^2}$ | $2.1\,t^{-0.2} + \dfrac{2 N_A^2}{N_A^2 + (10^{19})^2} + \dfrac{3 N_D^2}{N_D^2 + (10^{19})^2}$ | 无量纲 |
| $\beta_{p,2}$ | $0.15\,t + \dfrac{0.8 N_A^2}{N_A^2 + (8\times 10^{17})^2} + \dfrac{0.8 N_D^2}{N_D^2 + (10^{19})^2}$ | 无 | 无量纲 |
| $v_{\text{sat}}$ | $9.1\times 10^6\,t^{-0.4}$ | $\dfrac{2.4\times 10^7}{1 + 0.8\exp(t/2)}$ | $\text{cm/s}$ |

迁移率计算由 `material.py` 中的 `Material.cal_mobility(temperature, input_doping, charge, electric_field)` 实现。迁移率模型按名字注册在 `mobility.py` 的 `MOBILITY` 中，器件文件用可选键 `mobility_model` 选用，不写时取材料缺省模型：`"Si"` 为 `"Selberherr"`（另可选 `"Reggiani"`），`"SiC"` 为 `"Das"`，`"Diamond"` 为 `"Pernegger"`。场求解与漂移从同一个 `Material` 取式子。在调用关系上：

- [current.md](current.md) 的 `CalCurrent.drift_all`（`src/raser/core/current/cal_current.py`）将 `Material(my_d.material, mobility_model=my_d.mobility_model).cal_mobility` 传给 `advance`（`src/raser/core/current/drift.py`），在每个时间步用器件选用的迁移率模型求取局部迁移率，用于计算漂移位移与 Einstein 热扩散标准差；
- [current.md](current.md) 的 `collect_by_diffusion`（`src/raser/core/current/diffusion.py`）调用 `Material(my_d.material, mobility_model=my_d.mobility_model).cal_mobility(my_d.temperature, neff, -1, 0)` 计算无场像素传感器中电子的零场迁移率；
- [field.md](field.md) 的 `_fits` 与 `sheet_resistance`（`src/raser/core/field/implanted_aluminium.py`，供 `src/raser/core/field/circuit_parameters.py` 的 `sheet_resistance` 调用）调用 `Material("SiC").cal_mobility(..., 1, 0)`，以 `"Das"` 模型的零场空穴迁移率为基准标定实测霍尔迁移率折减比例 `MOBILITY_LEFT` 并计算铝注入 4H-SiC 阻性层方阻；
- `Material.draw_velocity`（`material.py`）调用 `self.cal_mobility` 绘制电子与空穴漂移速度随电场的变化曲线；
- [field.md](field.md) 的 `CreateMobility`（`src/raser/core/field/physics_drift_diffusion.py`）对器件 `Material` 的 `mobility["electron"]`、`["hole"]` 取 `.devsim(T="T", N="NetDoping@n0", E="abs(ElectricField)")` 与 `.devsim(T="T", N="NetDoping@n1", E="abs(ElectricField)")` 的平均，写成 DEVSIM 边模型 `ElectronMobility`、`HoleMobility`，以 `.devsim(T="T", N="NetDoping", E="0")` 写成节点模型 `ElectronLowFieldMobility`、`HoleLowFieldMobility`。

硅的 `"Selberherr"` 模型见文献 [2]，硅的 `"Reggiani"` 模型见文献 [3]；4H-SiC 的 `"Das"` 模型见文献 [19]，其掺杂参数源于文献 [20]，电子的 $C_{\text{ref}}$ 取文献 [20] 的原值 $1.94\times 10^{17}\ \text{cm}^{-3}$（数值核对自综述 [8] 收录的文献 [20] 参数表；文献 [19] 原文未核对，代码过去取 $1.94\times 10^{19}$），空穴取 $1.76\times 10^{19}\ \text{cm}^{-3}$。金刚石的 `"Pernegger"` 模型见文献 [22]：$470\ \mu\text{m}$ 厚单晶 CVD 金刚石在室温下对 Am-241 α 粒子的瞬态电流测量，场强 $0.2$–$1.5\ \text{V}/\mu\text{m}$，$\mu_L$ 与 $v_{\text{sat}}$ 是原文式 (7) 的拟合值。

### 碰撞电离系数

在高电场下，漂移载流子在自由程内获得的动能超过带隙电离阈值，与晶格碰撞激发出次级电子-空穴对，单位漂移路程上产生次级对的平均次数即为碰撞电离系数 $\alpha(E, T)$。代码实现四种模型：

1. **van Overstraeten–de Man 模型（`"vanOverstraeten"`，`"Si"` 缺省）**：在 $E_0 = 4.0\times 10^5\ \text{V/cm}$ 处分段衔接高低场 Chynoweth 定律，在原文拟合下限 $1.75\times 10^5\ \text{V/cm}$ 以下平滑外推（仅在数值下限 $E \le 10^3\ \text{V/cm}$ 处截零以防除零），并通过光学声子能量 $\hbar\omega$ 引入温度缩放因子 $\gamma(T)$：

$$\gamma(T) = \frac{\tanh\bigl(\hbar\omega / (2 k T_0)\bigr)}{\tanh\bigl(\hbar\omega / (2 k T)\bigr)} \tag{11}$$

$$\alpha(E, T) = \begin{cases} 0, & E \le 10^3\ \text{V/cm} \\ \gamma(T)\,a_{\text{low}}\exp\!\left(-\dfrac{\gamma(T)\,b_{\text{low}}}{E}\right), & 10^3\ \text{V/cm} < E \le E_0 \\ \gamma(T)\,a_{\text{high}}\exp\!\left(-\dfrac{\gamma(T)\,b_{\text{high}}}{E}\right), & E > E_0 \end{cases} \tag{12}$$

2. **Okuto–Crowell 模型（`"Okuto"`，`"Si"` 备选）**：将前因子与临界场表示为相对参考温度 $T_0 = 300.0\ \text{K}$ 的线性温度函数，场强不高于 $1.0\times 10^4\ \text{V/cm}$ 时置零：原式若在 $1.0\times 10^5\ \text{V/cm}$ 处截零，系数会从零跳变到约 $3.8\times 10^{-6}\ \text{cm}^{-1}$；在 $1.0\times 10^4\ \text{V/cm}$ 处 $\exp(-(b/E)^2)$ 已在 float64 下精确下溢为 $0$，置零处不引入阶跃：

$$\alpha(E, T) = \begin{cases} 0, & E \le 1.0\times 10^4\ \text{V/cm} \\ a\bigl[1 + c(T - T_0)\bigr] E^{\gamma_0} \exp\!\left(-\left(\dfrac{b\bigl[1 + d(T - T_0)\bigr]}{E}\right)^{\delta}\right), & E > 1.0\times 10^4\ \text{V/cm} \end{cases} \tag{13}$$

3. **Hatakeyama 模型（`"Hatakeyama"`，`"SiC"` 缺省）**：计入 4H-SiC 六方晶格各向异性，当电场方向偏离 $\langle 0001\rangle$ 晶向朝向 $\langle 11\bar{2}0\rangle$ 晶向夹角为 $\theta$（方向余弦 `along_0001` $= \cos\theta$、`along_1120` $= \sin\theta$）时，由两主轴系数 $(a_{0001}, b_{0001})$ 与 $(a_{1120}, b_{1120})$ 合成有效系数，场强不高于 $10^4\ \text{V/cm}$ 时置零：

$$B = \left[\left(\frac{\sin\theta}{b_{1120}}\right)^2 + \left(\frac{\cos\theta}{b_{0001}}\right)^2\right]^{-1/2}, \qquad A = \ln\!\left(\frac{a_{0001}}{a_{1120}}\right) \tag{14}$$

$$a = a_{1120}^{(B\sin\theta / b_{1120})^2}\,a_{0001}^{(B\cos\theta / b_{0001})^2}, \qquad b(E) = B\sqrt{1 - A^2\left(\frac{B\sin\theta\cos\theta\,E}{b_{1120} b_{0001}}\right)^2} \tag{15}$$

$$\alpha(E, T) = \begin{cases} 0, & E \le 10^4\ \text{V/cm} \\ \gamma(T)\,a\exp\!\left(-\dfrac{\gamma(T)\,b(E)}{E}\right), & E > 10^4\ \text{V/cm} \end{cases} \tag{16}$$

4. **Thornber 模型（`"Thornber"`，`"SiC"` 可选）**：取 Thornber 的形式 [23]，参数取 Konstantinov 等对 4H-SiC 的测量 [24]，按作者命名为 `THORNBER_PARAMETERS["Konstantinov"]`，由 `thornber("Konstantinov")` 构造 `THORNBER`，与温度无关，$E = 0$ 处取 $0$，即式子的极限。$\alpha_p$ 是 Thornber 式取 $E_{kT} = 0$；$\alpha_n$ 是它的高场极限 $qE\lambda_n \gg E_R$，按 [24] 对电子只用高场渐近：

$$\alpha_n(E) = \frac{qE}{\epsilon_{in}}\exp\!\Bigl[-\frac{\epsilon_{in}E_R}{(qE\lambda_n)^2}\Bigr], \qquad \alpha_p(E) = \frac{qE}{\epsilon_{ip}}\exp\!\Bigl[-\frac{\epsilon_{ip}E_R}{qE\lambda_p\,(E_R + qE\lambda_p)}\Bigr] \tag{17}$$

其中：

- $\alpha(E, T)$：碰撞电离系数，$\text{cm}^{-1}$；
- $E$：电场模长，$\text{V/cm}$；$T$：器件温度，$\text{K}$；
- $k$：玻尔兹曼常数，`BOLTZMANN_EV_PER_K` $= 8.617333262\times 10^{-5}\ \text{eV/K}$（CODATA 2018）；
- $\gamma(T)$：光学声子散射无量纲温度因子；$\hbar\omega$（代码中为 `hbarOmega`）为光学声子能量，$\text{eV}$；$T_0$ 为参考温度，$\text{K}$；
- $E_0$：`"vanOverstraeten"` 模型的高低场分界场强，取 $4.0\times 10^5\ \text{V/cm}$；$a_{\text{low}}, a_{\text{high}}$ 为低场与高场指前因子，$\text{cm}^{-1}$；$b_{\text{low}}, b_{\text{high}}$ 为低场与高场临界电场，$\text{V/cm}$；
- $\gamma_0, \delta$：`"Okuto"` 模型的电场幂指数（无量纲），分别取 $1.0$、$2.0$；代码中为 `OKUTO` 的参数 `gamma`、`delta`；$a$ 为指前系数，$\text{V}^{-1}$；$b$ 为临界电场，$\text{V/cm}$；$c, d$ 为温度系数，$\text{K}^{-1}$；
- $\theta$：`"Hatakeyama"` 模型中电场相对 $\langle 0001\rangle$ 朝向 $\langle 11\bar{2}0\rangle$ 的偏轴角（`angle_deg`），度，缺省取 `OFF_AXIS_DEG = 4.0`（对应 $4^\circ$ 偏轴 4H-SiC 外延片中垂直于表面的平面器件电场）；
- $a_{0001}, a_{1120}$：4H-SiC 沿 $\langle 0001\rangle$ 与 $\langle 11\bar{2}0\rangle$ 方向的指前因子，$\text{cm}^{-1}$；$b_{0001}, b_{1120}$ 为两方向的临界电场，$\text{V/cm}$；$A$（无量纲）、$B$（$\text{V/cm}$）、$a$（$\text{cm}^{-1}$）与 $b(E)$（$\text{V/cm}$）为合成参数；
- $\epsilon_{in}, \epsilon_{ip}$：`"Thornber"` 中电子、空穴的有效电离阈能（代码中为 `eps_i`），$\text{eV}$；$E_R = 3E_p$（`E_R`），$E_p = 0.12\ \text{eV}$ 为光学声子能量；$\lambda_n, \lambda_p$ 为平均自由程（`mfp`），$\text{cm}$；能量以 $\text{eV}$、长度以 $\text{cm}$ 代入，$q = 1\ \text{e}$，$qE\lambda$ 即以 $\text{eV}$ 计的 $E\lambda$，$qE/\epsilon$ 即以 $\text{cm}^{-1}$ 计的 $E/\epsilon$，与代码的 `E * mfp`、`E / eps_i` 逐项相同。

四种碰撞电离模型的全部参数取值如下表：

| 模型 | 公共参数 | 载流子 | 载流子专属参数 |
| --- | --- | --- | --- |
| `"vanOverstraeten"` | $E_{\text{th}} = 10^3\ \text{V/cm}$（数值下限），$E_0 = 4.0\times 10^5\ \text{V/cm}$，$\hbar\omega = 0.063\ \text{eV}$，$T_0 = 293.0\ \text{K}$ | 电子（`charges < 0`） | $a_{\text{low}} = 7.03\times 10^5\ \text{cm}^{-1}$，$a_{\text{high}} = 7.03\times 10^5\ \text{cm}^{-1}$，$b_{\text{low}} = 1.231\times 10^6\ \text{V/cm}$，$b_{\text{high}} = 1.231\times 10^6\ \text{V/cm}$ |
| `"vanOverstraeten"` | 同上 | 空穴（`charges > 0`） | $a_{\text{low}} = 1.582\times 10^6\ \text{cm}^{-1}$，$a_{\text{high}} = 6.71\times 10^5\ \text{cm}^{-1}$，$b_{\text{low}} = 2.036\times 10^6\ \text{V/cm}$，$b_{\text{high}} = 1.693\times 10^6\ \text{V/cm}$ |
| `"Okuto"` | $E_{\text{th}} = 1.0\times 10^4\ \text{V/cm}$，$T_0 = 300.0\ \text{K}$，$\gamma_0 = 1.0$，$\delta = 2.0$ | 电子（`charges < 0`） | $a = 0.426\ \text{V}^{-1}$，$b = 4.81\times 10^5\ \text{V/cm}$，$c = 3.05\times 10^{-4}\ \text{K}^{-1}$，$d = 6.86\times 10^{-4}\ \text{K}^{-1}$ |
| `"Okuto"` | 同上 | 空穴（`charges > 0`） | $a = 0.243\ \text{V}^{-1}$，$b = 6.53\times 10^5\ \text{V/cm}$，$c = 5.35\times 10^{-4}\ \text{K}^{-1}$，$d = 5.67\times 10^{-4}\ \text{K}^{-1}$ |
| `"Hatakeyama"` | $E_{\text{th}} = 10^4\ \text{V/cm}$，$\theta = 4.0^\circ$（`OFF_AXIS_DEG`），$\hbar\omega = 0.19\ \text{eV}$，$T_0 = 300.0\ \text{K}$ | 电子（`charges < 0`） | $a_{0001} = 1.76\times 10^8\ \text{cm}^{-1}$，$a_{1120} = 2.10\times 10^7\ \text{cm}^{-1}$，$b_{0001} = 3.30\times 10^7\ \text{V/cm}$，$b_{1120} = 1.70\times 10^7\ \text{V/cm}$ |
| `"Hatakeyama"` | 同上 | 空穴（`charges > 0`） | $a_{0001} = 3.41\times 10^8\ \text{cm}^{-1}$，$a_{1120} = 2.96\times 10^7\ \text{cm}^{-1}$，$b_{0001} = 2.50\times 10^7\ \text{V/cm}$，$b_{1120} = 1.60\times 10^7\ \text{V/cm}$ |
| `"Thornber"` | $E_R = 0.36\ \text{eV}$ | 电子（`charges < 0`） | $\epsilon_{in} = 10\ \text{eV}$，$\lambda_n = 2.99\times 10^{-7}\ \text{cm}$ |
| `"Thornber"` | 同上 | 空穴（`charges > 0`） | $\epsilon_{ip} = 7\ \text{eV}$，$\lambda_p = 3.25\times 10^{-7}\ \text{cm}$ |

`VAN_OVERSTRAETEN`、`OKUTO` 两个字典、参数集注册表 `THORNBER_PARAMETERS`、工厂函数 `thornber(parameter_set="Konstantinov")`（返回 `{"electron": Formula, "hole": Formula}`，未知参数集名抛出 `ValueError`）与由 `thornber("Konstantinov")` 构造的 `THORNBER`，以及 `hatakeyama(carrier, angle_deg=OFF_AXIS_DEG)` 函数定义在 `impact_ionization.py` 中（返回自变量为 `["E", "T"]` 的 `Formula`，`THORNBER` 与温度无关），统一的 Python 求值入口为 `material.py` 中的 `Material.cal_coefficient(electric_field, charges, temperature)`。`Material` 的缺省 `avalanche_model` 在 `"Si"` 下为 `"vanOverstraeten"`，在 `"SiC"` 下为 `"Hatakeyama"`，在 `"Diamond"` 下为 `None`（代码注释指明非掺杂 MIM 金刚石器件无增益）。器件文件用 `avalanche_model` 选用，不写时取缺省。每种材料能选的模型列在 `material.py` 的 `AVALANCHE_MODELS` 中，每个名字对应电子、空穴两个 `Formula`：`"Si"` 为 `"vanOverstraeten"`、`"Okuto"`，`"SiC"` 为 `"Hatakeyama"`、`"Thornber"`，`"Diamond"` 没有。在调用关系上：

- [field.md](field.md) 的 `CreateImpactGeneration`（`src/raser/core/field/physics_avalanche.py`）对器件 `Material` 的 `impact_ionization["electron"]`、`["hole"]` 调用 `.devsim(EDGE_FIELD_IN_THRESHOLDS, E=EDGE_FIELD, T="T")`，在 DEVSIM 连续性方程中生成碰撞电离边模型 `Ion_coeff_n`、`Ion_coeff_p`；`"Hatakeyama"` 取缺省 `OFF_AXIS_DEG = 4.0` 度，`"Thornber"` 为式 (17)；
- [field.md](field.md) 的 `DevsimField._integrate_planar_gain`（`src/raser/core/field/devsim_field.py`）调用 `Material(my_d.material, avalanche_model=my_d.avalanche_model).cal_coefficient(abs(E), ±1, my_d.temperature)`，沿一维中心深度剖面积分求取平板稳态倍增因子（供 [current.md](current.md) 的 `CalCurrentGain._build_planar_gain_carriers` 使用）；
- [current.md](current.md) 的 `CalCurrentGain._build_local_gain_carriers`（`src/raser/core/current/cal_current.py`）调用 `Material(my_d.material, avalanche_model=my_d.avalanche_model).cal_coefficient(field, charge_sign, my_d.temperature)`，在多维场中沿原生载流子漂移路径分段积分碰撞电离系数。

van Overstraeten–de Man 系数见文献 [4]（原文拟合范围下界为 $1.75\times 10^5\ \text{V/cm}$，上界摘要 p. 583 写 $6.0\times 10^5\ \text{V/cm}$、结论 p. 605 写 $6.40\times 10^5\ \text{V/cm}$；代码在 $1.75\times 10^5\ \text{V/cm}$ 以下平滑外推，仅在 $E \le 10^3\ \text{V/cm}$ 处截零以避免 $E=0$ 除零，该处 $\exp(-b/E)$ 在双精度浮点下已下溢为 $0$，不引入阶跃），Okuto–Crowell 模型见文献 [5]（式 (7)–(9) 与 Table 1 p. 163），Hatakeyama 主轴参数与偏轴角合成公式见文献 [6, 7]，Thornber 形式见文献 [23]，它的 4H-SiC 参数见文献 [24]（数值核对自综述 [8] 收录的文献 [24] 参数表，文献 [24] 原文未核对）。`"vanOverstraeten"` 的温度因子 $\gamma(T)$ 中，光学声子平均自由程温度依赖 $\lambda/\lambda_0 = \tanh(\varepsilon_r / (2 k T))$ 取自 Crowell & Sze [16] 式 (1)（p. 242），硅拉曼光学声子能量 $\hbar\omega = \varepsilon_r = 0.063\ \text{eV}$ 取自同文 Table I（p. 242）；将 $\gamma(T)$ 同时乘到 $a$ 与 $b$ 上是由 $a, b \propto 1/\lambda$ 推导得出，文献 [4] 与 [16] 原文均未写出这一显式乘积，且参考温度 $T_0 = 293.0\ \text{K}$ 在两篇原文中均未给出（文献 [16] Table I 取 $300\ \text{K}$）。`"Hatakeyama"` 的 $\hbar\omega = 0.19\ \text{eV}$ 见文献 [18]，原文只对电子给出，代码对空穴也取这个值。

### 能带、本征载流子浓度、热速度与禁带变窄

非简并半导体在热平衡下的导带有效状态密度 $N_c(T)$、价带有效状态密度 $N_v(T)$ 与禁带宽度 $E_g(T)$ 共同决定本征载流子浓度 $n_i(T)$：

$$n_i(T) = \sqrt{N_c(T)\,N_v(T)}\,\exp\!\left(-\frac{E_g(T)}{2 k T}\right) \tag{18}$$

#### 硅的随温能带与热速度

硅（`"Si"`）的本征禁带宽度采用 Varshni 形式 [25] 与 Thurmond 对硅的拟合参数 [26]（式 [21]、Table I 与 III）：

$$E_{g0}(T) = E_{g0}(0) - \frac{\alpha T^2}{T + \beta}, \qquad E_{g0}(0) = 1.1700\ \text{eV},\quad \alpha = 4.73\times 10^{-4}\ \text{eV/K},\quad \beta = 636\ \text{K} \tag{19a}$$

导带与价带有效状态密度采用 Green 1990 [17]（式 (2)–(6)、(13) 与 Table I、III）：

$$N_c(T) = 2\left(\frac{2\pi m_{dc}^*(T)\,k T}{h^2}\right)^{3/2}\times 10^{-6}, \qquad m_{dc}^*(T) = \left(36\,m_l^*\,{m_t^*(T)}^2\right)^{1/3} \tag{19b}$$

$$m_l^* = 0.9163\,m_0, \qquad m_t^*(T) = 0.1905\,m_0\,\frac{E_{g0}(0)}{E_{g0}(T)}$$

$$N_v(T) = 2\left(\frac{2\pi m_0 k T}{h^2}\right)^{3/2}\left(\frac{m_{dv}^*(T)}{m_0}\right)^{3/2}\times 10^{-6}, \qquad \left(\frac{m_{dv}^*(T)}{m_0}\right)^{3/2} = \frac{a + bT + cT^2 + dT^3 + eT^4}{1 + fT + gT^2 + h_v T^3 + i_v T^4} \tag{19c}$$

其中 $a = 0.4435870$、$b = 0.3609528\times 10^{-2}$、$c = 0.1173515\times 10^{-3}$、$d = 0.1263218\times 10^{-5}$、$e = 0.3025581\times 10^{-8}$、$f = 0.4683382\times 10^{-2}$、$g = 0.2286895\times 10^{-3}$、$h_v = 0.7469271\times 10^{-6}$、$i_v = 0.1727481\times 10^{-8}$（温度 $T$ 单位 $\text{K}$）。在 CODATA 2018 常数下，$300\ \text{K}$ 时 $E_{g0} = 1.1245\ \text{eV}$（Thurmond 式 [21]；Green Table I 取 $1.1242\ \text{eV}$）、$N_c = 2.857\times 10^{19}\ \text{cm}^{-3}$、$N_v = 3.105\times 10^{19}\ \text{cm}^{-3}$、$n_i = 1.068\times 10^{10}\ \text{cm}^{-3}$。

硅的载流子热速度（`silicon_thermal_velocities(T)`）同样取自 Green 1990 [17]（式 (10)–(12) 与 Table I）：

$$v_{\text{th},n}(T) = \sqrt{\frac{8 k T}{\pi m_{tc}^*(T)}}\times 100, \qquad m_{tc}^*(T) = \frac{4 m_l^*}{\left(1 + \sqrt{m_l^*/m_t^*(T)}\,\dfrac{\arcsin\delta}{\delta}\right)^2}, \qquad \delta = \sqrt{\frac{m_l^* - m_t^*(T)}{m_l^*}} \tag{19d}$$

$$v_{\text{th},p}(T) = \sqrt{\frac{8 k T}{\pi m_{tv}^*}}\times 100, \qquad m_{tv}^* = 0.41\,m_0 \tag{19e}$$

其中 $v_{\text{th},n}, v_{\text{th},p}$ 单位为 $\text{cm/s}$（$300\ \text{K}$ 时分别为 $2.046\times 10^7\ \text{cm/s}$ 与 $1.681\times 10^7\ \text{cm/s}$；Green 1990 Table I 给出 $m_{tv}^*/m_0$ 在 $150\ \text{K}$ 为 $0.42$、$200\text{–}300\ \text{K}$ 为 $0.41$、$400\ \text{K}$ 为 $0.40$、$500\ \text{K}$ 为 $0.39$，本库在室温附近取常值近似 $0.41\,m_0$）。

#### 硅的禁带变窄（`"Slotboom"`）

硅的重掺杂禁带变窄模型 `"Slotboom"`（`BANDGAP_NARROWING["Si"]["Slotboom"]` 与 `slotboom_reference_shift_j(T)`）依据 Slotboom & de Graaff 1976 [27]（式 (18)–(19)）与 Slotboom 1977 [28]（式 (1)、(12)–(13)）：

$$\Delta V_{g0}(N) = V_1\left(\ln\frac{N}{N_0} + \sqrt{\ln^2\frac{N}{N_0} + C}\right), \qquad V_1 = 9\ \text{mV},\quad N_0 = 10^{17}\ \text{cm}^{-3},\quad C = 0.5 \tag{19f}$$

$$n_{i0,\text{Slotboom}}^2(T) = C_S T^3 \exp\!\left(-\frac{q V_{g0}}{k T}\right), \qquad C_S = 9.61\times 10^{32}\ \text{cm}^{-6}\text{K}^{-3},\quad V_{g0} = 1.206\ \text{V} \tag{19g}$$

$$\Delta E_{g,\text{ref}}(T) = 2 k T \ln\!\left(\frac{n_{i0,\text{Slotboom}}(T)}{n_{i0,\text{Green}}(T)}\right), \qquad \Delta E_g(N, T) = \Delta E_{g,\text{ref}}(T) + q\,\Delta V_{g0}(N) \tag{19h}$$

有效禁带宽度为 $E_{g,\text{eff}}(N, T) = E_{g0}(T) - \Delta E_g(N, T)$，对应有效本征载流子浓度 $n_{ie}(N, T) = \sqrt{N_c N_v}\exp(-E_{g,\text{eff}}/(2kT)) = n_{i0,\text{Slotboom}}(T)\exp(q\Delta V_{g0}(N)/(2kT))$。式中 $N = \max(|N_D| + |N_A|, 1\ \text{cm}^{-3})$ 为节点总掺杂浓度（$\text{cm}^{-3}$）。Slotboom 1977 式 (1) 基于 $T \ge 250\ \text{K}$ 的线性带隙近似，因此当 `bandgap_narrowing` 为 `"Slotboom"` 且 $T < 250\ \text{K}$ 时抛出 `ValueError`，不作低温外推（低温器件需将 `bandgap_narrowing` 设为 `null`）。

#### 4H-SiC 与金刚石的能带

`"SiC"` 与 `"Diamond"` 仍采用常带隙与 $T^{1.5}$ 有效状态密度：

$$N_c(T) = N_{c0}\left(\frac{T}{T_{\text{ref}}}\right)^{1.5}, \qquad N_v(T) = N_{v0}\left(\frac{T}{T_{\text{ref}}}\right)^{1.5} \tag{19i}$$

其中：

- $T$：温度，$\text{K}$；
- $N_c(T), N_v(T)$：导带与价带有效状态密度，$\text{cm}^{-3}$；`"Diamond"` 取 $T_{\text{ref}} = 300\ \text{K}$，`"SiC"` 取 $T_{\text{ref}} = 1\ \text{K}$；
- $E_g$：禁带宽度，$\text{J}$（由以 $\text{eV}$ 为单位的带隙乘以 CODATA 2018 元电荷 $1.602176634\times 10^{-19}\ \text{J/eV}$ 得到）；
- $k$：玻尔兹曼常数，CODATA 2018 值 $1.380649\times 10^{-23}\ \text{J/K}$（对应 $8.617333262\times 10^{-5}\ \text{eV/K}$）；$h = 6.62607015\times 10^{-34}\ \text{J}\cdot\text{s}$；$m_0 = 9.1093837015\times 10^{-31}\ \text{kg}$；
- $n_i(T)$：本征载流子浓度，$\text{cm}^{-3}$。

各材料在 `BAND_STRUCTURE`（`band_structure.py`）中的公式与参数如下表：

| 材料 | `N_c`（$\text{cm}^{-3}$） | `N_v`（$\text{cm}^{-3}$） | `E_g`（$\text{J}$） | $300\ \text{K}$ 下的 $E_g$、$N_c$、$N_v$、$n_i$ |
| --- | --- | --- | --- | --- |
| `"Si"` | 本页式 (19b)（Green 1990 式 (2)–(6)） | 本页式 (19c)（Green 1990 式 (3)、(13)） | 本页式 (19a)（Thurmond 1975 式 [21]）$\times q$ | $1.1245\ \text{eV}$，$2.857\times 10^{19}$，$3.105\times 10^{19}$，$1.068\times 10^{10}\ \text{cm}^{-3}$ |
| `"SiC"` | `3.25e15*pow(T, 1.5)` | `4.8e15*pow(T, 1.5)` | `3.26*1.602176634e-19` | $3.26\ \text{eV}$，$1.69\times 10^{19}$，$2.49\times 10^{19}$，$8.50\times 10^{-9}\ \text{cm}^{-3}$ |
| `"Diamond"` | `1.8e19*pow(T/300, 1.5)` | `1.5e19*pow(T/300, 1.5)` | `5.47*1.602176634e-19` | $5.47\ \text{eV}$，$1.80\times 10^{19}$，$1.50\times 10^{19}$，$1.86\times 10^{-27}\ \text{cm}^{-3}$ |

该模型由 `band_structure.py` 中的 `_material` 构造为字典 `BAND_STRUCTURE[material]`，每项包含 `"N_c"`、`"N_v"`、`"E_g"`、`"n_i"` 四个关于自变量 `["T"]` 的 `Formula`；另提供 `BANDGAP_NARROWING`（目前注册 `BANDGAP_NARROWING["Si"]["Slotboom"]`）、`SLOTBOOM_MIN_TEMPERATURE_K = 250.0`、`slotboom_reference_shift_j(temperature)` 与 `silicon_thermal_velocities(temperature)`。在调用关系上，[field.md](field.md) 的 `CreateSiliconConstant`、`CreateSiliconCarbideConstant`、`CreateDiamondConstant`（`src/raser/core/field/create_parameter.py`）对 `BAND_STRUCTURE[material]` 中的四个 `Formula` 调用 `.value(T=T)`；未启用禁带变窄时向 DEVSIM 区域写入参数 `N_c`、`N_v`、`E_g`、`n_i`、`n1 = n_i`、`p1 = n_i`，硅启用 `"Slotboom"` 时写入参数 `N_c`、`N_v`、`E_g0`、`n_i0` 并按式 (19f)–(19h) 创建节点模型 `TotalDoping`、`BandgapNarrowing`、`E_g`、`n_i`、`n1`、`p1`。本包 `incomplete_ionization.py` 的 `free_holes` 调用 `BAND_STRUCTURE[material]["N_v"].value(T=temperature_k)` 计算价带有效状态密度（供 [field.md](field.md) 的 `implanted_aluminium.py` 计算铝注入 4H-SiC 层方阻）。4H-SiC 的有效状态密度由 $N = 2 M_c (2\pi m^* k T / h^2)^{3/2}$ 按导带 $M_c = 3$ 个能谷（每谷 $0.37\,m_0$）与价带空穴 $1.0\,m_0$ 导出，见文献 [8]（第 6 节）。

### 杂质与不完全电离

替位掺杂杂质可占据晶格中不同对称性的不等价格位（如 4H-SiC 的六方格位与立方格位，各占 $0.5$），重掺杂下杂质电离能随该杂质总浓度 $N$ 按 Pearson–Bardeen 关系线性降低；当电离能不可忽略时，各能级在玻尔兹曼统计下仅部分电离。第 $i$ 个格位能级的有效电离能 $\Delta E_i(N)$、特征载流子浓度 $n_{1,i}(T)$ 与总电离比例 $N_{\text{ion}}/N$ 为：

$$\Delta E_i(N) = \Delta E_{0,i} - \alpha_{\text{fall}}\,N^{1/3} \tag{20}$$

$$n_{1,i}(T) = N_{\text{band}}\exp\!\left(-\frac{\Delta E_i(N)}{k T}\right) \tag{21}$$

$$\frac{N_{\text{ion}}}{N} = \sum_{i} \begin{cases} \dfrac{f_i\,n_{1,i}(T)}{n_{1,i}(T) + g\,c}, & c > 0 \\ f_i, & c \le 0 \end{cases} \tag{22}$$

对于含单能级受主浓度 $N_A$（部分电离）与完全电离补偿施主浓度 $N_D$ 的半导体层，忽略自由电子与本征载流子浓度 $n_i$，由电中性条件 $p + N_D = N_A^-$，即 $p(p + N_D) = (N_A - N_D - p)\,p_1 / g$（其中 $p_1 = N_v(T)\exp\!\left(-\Delta E(N_A)/(k T)\right)$）解出的自由空穴浓度 $p$ 为：

$$a = \frac{N_v(T)}{g}\exp\!\left(-\frac{\Delta E(N_A)}{k T}\right), \qquad s = \sqrt{a\,(N_A - N_D)}, \qquad t = \frac{N_D + a}{s} \tag{23}$$

$$p = \frac{2 s}{t + \sqrt{t^2 + 4}} \tag{24}$$

式 (24) 是 $p^2 + (N_D + a)\,p - a\,(N_A - N_D) = 0$ 的正根，式中没有相减，避免了相消：冻结区里 $p$ 比 $N_D$ 低几十个数量级时，误差只是双精度的舍入。$p$ 低于最小正规浮点数（约 $2.2\times10^{-308}\ \text{cm}^{-3}$）时有效数字逐位减少，再低舍入为 $0$。$s$ 由 $\sqrt{(N_v/g)(N_A - N_D)}$ 乘两次 $\exp\!\left(-\Delta E/(4 k T)\right)$ 算出，$a$ 低于最小正浮点数时 $s$ 仍是一个数。$s = 0$（$N_A = N_D$，或 $s$ 也低于最小正浮点数）时 $p = 0$；$N_A < N_D$ 时抛出 `ValueError`。

其中：

- $\Delta E_{0,i}, \Delta E_i(N)$：第 $i$ 个能级在低掺杂极限下与浓度 $N$ 下的电离能（相对对应带边），$\text{eV}$；
- $f_i$：杂质占据第 $i$ 个格位能级的比例（无量纲，满足 $\sum_i f_i = 1$）；
- $\alpha_{\text{fall}}$：电离能随浓度下降的 Pearson–Bardeen 系数（代码中为 `fall_ev_cm`），$\text{eV}\cdot\text{cm}$；
- $N$：该掺杂元素的浓度（`concentration_cm3` 或 `acceptors_cm3`），$\text{cm}^{-3}$；
- $N_{\text{band}}$：对应能带的有效状态密度（施主取 $N_c$，受主取 $N_v$），$\text{cm}^{-3}$；
- $n_{1,i}(T)$：第 $i$ 个能级的特征载流子浓度，$\text{cm}^{-3}$；
- $c$：自由载流子浓度（代码中记为 `carriers`，施主取电子浓度 $n$，受主取空穴浓度 $p$），$\text{cm}^{-3}$；当 $c \le 0$ 时直接取完全电离 $f_i$，避免低温冻结下 $n_{1,i}$ 下溢为 $0$ 时出现 $0/0$；
- $g$：杂质能级简并因子（代码中为 `degeneracy`，无量纲），施主取 $2.0$，受主取 $4.0$；
- $k$：玻尔兹曼常数，`BOLTZMANN_EV_PER_K` $= 8.617333262\times 10^{-5}\ \text{eV/K}$；
- $T$：温度（`T` 或 `temperature_k`），$\text{K}$；
- $N_A, N_D$：受主浓度（`acceptors_cm3`）与补偿施主浓度（`donors_cm3`），$\text{cm}^{-3}$；
- $\Delta E(N_A)$：受主浓度 $N_A$ 下的有效电离能（按式 (20) 计算），$\text{eV}$；
- $p_1$：单能级受主的特征空穴浓度 $N_v(T)\exp\!\left(-\Delta E(N_A)/(k T)\right)$，$\text{cm}^{-3}$；
- $a, s, p$：折算特征空穴浓度（$p_1 / g$）、浓度标度（代码中为 `scale_cm3`）及求解出的自由空穴浓度（返回值），$\text{cm}^{-3}$；
- $t$：以 $s$ 为单位的 $N_D + a$（代码中为 `taken`），无量纲。

`DOPANTS`（`dopants.py`）注册的全部材料与掺杂元素参数如下表：

| 材料 | 元素 | 类型 `kind` | 能级与占比 `levels`（$(\Delta E_{0,i}\ [\text{eV}],\, f_i)$） | 简并因子 `degeneracy` | `fall_ev_cm`（$\text{eV}\cdot\text{cm}$） |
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

掺杂参数表定义在 `dopants.py` 的 `DOPANTS` 与 `Dopant` 中，电离比例公式构造函数 `ionized_fraction(material, element, concentration_cm3=0.0)`（返回自变量为 `["carriers", "N_band", "T"]` 的 `Formula`）与自由空穴求解函数 `free_holes(material, element, acceptors_cm3, donors_cm3, temperature_k)` 定义在 `incomplete_ionization.py` 中。在调用关系上，[field.md](field.md) 的 `holes`（`src/raser/core/field/implanted_aluminium.py`，由 `sheet_resistance` 调用，进而供 `src/raser/core/field/circuit_parameters.py` 构造阻性层等效电路）调用 `free_holes("SiC", "Al", acceptors_cm3, donors_cm3, temperature_k)` 计算铝注入 4H-SiC 层的自由空穴浓度。简并因子、硅中杂质电离能与玻尔兹曼不完全电离统计见文献 [1]（第 1.4.3 节），电离能随浓度的 $N^{1/3}$ 下降定律见文献 [9]，4H-SiC 杂质格位电离能与不完全电离综述见文献 [8]（第 10.1–10.2 节，其中氮施主取自 Schöner 等的拟合，硼只取浅受主能级 $311\ \text{meV}$），4H-SiC 铝受主电离能浓度依赖关系与补偿电中性方程见文献 [10]，金刚石中硼、氮、磷的电离能分别见文献 [11, 12, 13]。

### SRH 复合

非平衡电子与空穴通过禁带中的局域深能级陷阱中心发生间接复合或热产生（Shockley-Read-Hall 过程）；在强电场下的 4H-SiC 中，局部电场还通过陷阱辅助隧穿（Trap-Assisted Tunneling, TAT）引入带场强饱和上限的 Hurkx 场增强因子。SRH 净复合率 $U_{\text{SRH}}$ 与 TAT 场增强因子 $\Gamma_{\text{TAT}}(E, F_{\text{sat}})$ 分别为：

$$U_{\text{SRH}} = \frac{n p - n_i^2}{\tau_p (n + n_1) + \tau_n (p + p_1)} \tag{25}$$

$$\Gamma_{\text{TAT}}(E, F_{\text{sat}}) = \begin{cases} 2\sqrt{3\pi}\,\dfrac{E}{F_\gamma}\exp\!\left[\left(\dfrac{E}{F_\gamma}\right)^2\right], & E < F_{\text{sat}} \\ 2\sqrt{3\pi}\,\dfrac{F_{\text{sat}}}{F_\gamma}\exp\!\left[\left(\dfrac{F_{\text{sat}}}{F_\gamma}\right)^2\right], & E \ge F_{\text{sat}} \end{cases} \tag{26}$$

其中：

- $U_{\text{SRH}}$：SRH 净复合率，$\text{cm}^{-3}\cdot\text{s}^{-1}$；
- $n, p$：电子与空穴浓度，$\text{cm}^{-3}$；
- $n_i$：本征载流子浓度，$\text{cm}^{-3}$；
- $n_1, p_1$：费米能级与陷阱能级重合时的电子与空穴浓度，$\text{cm}^{-3}$；代码将陷阱取在本征能级处，设 $n_1 = p_1 = n_i$（注释说明若陷阱取在禁带中央 midgap，则 $n_1/p_1 = N_c/N_v$）；
- $\tau_n, \tau_p$：电子与空穴的 SRH 寿命，$\text{s}$；`SRH_LIFETIME` 中 `"Si"` 取 $\tau_n = 7\times 10^{-3}\ \text{s}$、$\tau_p = 7\times 10^{-3}\ \text{s}$，`"SiC"` 取 $\tau_n = 2.5\times 10^{-6}\ \text{s}$、$\tau_p = 0.5\times 10^{-6}\ \text{s}$，`"Diamond"` 取 $\tau_n = 5.6\times 10^{-7}\ \text{s}$、$\tau_p = 2.4\times 10^{-7}\ \text{s}$，均为与温度无关的定值；
- $\Gamma_{\text{TAT}}$：陷阱辅助隧穿无量纲场增强因子（代码中为 `TAT_FIELD_ENHANCEMENT`）；
- $E$：电场模长，$\text{V/cm}$；
- $F_{\text{sat}}$：4H-SiC 的 TAT 场增强数值饱和上限场强，$\text{V/cm}$，缺省取 `TAT_SATURATION_FIELD = 1e5` $\text{V/cm}$（文献 [15] 原文没有饱和截断，该上限是本库为 4H-SiC 加入的数值保护）；
- $F_\gamma$：4H-SiC 的 TAT 特征场强，代码中固定为 `F_gamma = 3.9e4` $\text{V/cm}$（文献 [15] 式 (A3) 仅给出理论式 $F_\Gamma = \sqrt{24\,m_0 m_t (kT)^3}/(q\hbar)$，其中 $m^* = m_0 m_t$ 为隧穿有效质量，对应量级约 $4\times 10^5\ \text{V/cm}$；`3.9e4` 为本库 4H-SiC 历史拟合值，未找到对应文献出处，不与硅 HPTM 随温计算的 $F_\Gamma(T)$ 混用）；
- $\pi$：圆周率近似常数，代码中固定为 `pi = 3.14159`。

`SRH`（自变量为 `["n", "p", "n_i", "n1", "p1", "tau_n", "tau_p"]` 的 `Formula`）、`SRH_LIFETIME`、`TAT_SATURATION_FIELD` 与 `TAT_FIELD_ENHANCEMENT`（自变量为 `["E", "F_sat"]` 的 `Formula`）均定义在 `recombination.py` 中。在调用关系上：

- [field.md](field.md) 的 `CreateSiliconConstant`、`CreateSiliconCarbideConstant`、`CreateDiamondConstant` 与 `CreateTAT`（`src/raser/core/field/create_parameter.py`）读取 `SRH_LIFETIME` 设置 DEVSIM 区域参数 `taun`、`taup`（同时将 `n1`、`p1` 设为 `n_i`），并在 `"SiliconCarbide"` 区域将 `F_sat` 设为 `TAT_SATURATION_FIELD`（可被器件文件的 `parameter` 键覆盖）；
- [field.md](field.md) 的 `CreateSRH`（`src/raser/core/field/physics_drift_diffusion.py`）调用 `SRH.devsim(n="Electrons", p="Holes", n_i="n_i", n1="n1", p1="p1", tau_n="taun", tau_p="taup")` 生成节点模型 `USRH`，与附加复合项 `U_const`（以及开启辐照时由 `src/raser/core/field/physics_irradiation.py` 生成的辐照缺陷复合率 `U_r`，见 [field.md](field.md)）相加构成连续性方程源项 `ElectronGeneration` 与 `HoleGeneration`；
- [field.md](field.md) 的 `CreateFESRH`（`src/raser/core/field/physics_avalanche.py`）在 `"SiliconCarbide"` 区域开启碰撞电离模型时，调用 `TAT_FIELD_ENHANCEMENT.devsim(E="abs(ElectricField)", F_sat="F_sat")` 构造边模型 `R_TAT = (TAT_FIELD_ENHANCEMENT)*(U_const@n1)`，并从 `Ion_coeff_rate` 中减去 `R_TAT`。

SRH 复合率公式见文献 [1]（第 1.5.4 节）与原始文献 [14]，Hurkx 陷阱辅助隧穿场增强公式见文献 [15]；4H-SiC 的电子寿命 $2.5\ \mu\text{s}$ 见文献 [19]，空穴寿命 $0.5\ \mu\text{s}$ 见文献 [21]（组里时间分辨光致发光测量确认）。

## 算法

### 内置常数

下表列出 `src/raser/core/model/` 各模块中的全部内置物理常数与写死的数值参数。器件 JSON 的 `"parameter": {"name": ..., "value": ...}` 在 [field.md](field.md) 的 `create_parameter` 写完区域常数之后写入，可覆盖任意一个 DEVSIM 区域参数，因此 `TAT_SATURATION_FIELD`（DEVSIM 参数 `"F_sat"`）以及 `RELATIVE_PERMITTIVITY`、`BAND_STRUCTURE`、`SRH_LIFETIME` 写入 DEVSIM 的副本（`eps`、`Permittivity`、`N_c`、`N_v`、`E_g`、`n_i`、`n1`、`p1`、`taun`、`taup`）都可在场求解中被覆盖；`Material`、`free_holes` 等 Python 端的计算使用表中的值。其余常数写死在代码中：

| 常数或内置参数名 | `"Si"` | `"SiC"` | `"Diamond"` | 公共 / 固定值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- | --- | --- | --- |
| `RELATIVE_PERMITTIVITY` | `11.9` | `9.76` | `5.7` | — | 无量纲 | `material.py`，静态相对介电常数 $\varepsilon_r$ |
| `m_e` | — | — | — | `9.1093837015e-31` | $\text{kg}$ | `constants.py` 的 `ELECTRON_MASS_KG`，由 `material.py`（`Material.mat_database`）导入，自由电子静止质量（CODATA 2018） |
| `electron_mass` | `0.26 * m_e` | `0.29 * m_e` | 未设置 | — | $\text{kg}$ | `material.py`，电子有效质量 |
| `hole_mass` | `0.386 * m_e` | `1.0 * m_e` | 未设置 | — | $\text{kg}$ | `material.py`，空穴有效质量 |
| `x_step`, 采样点数 | — | — | — | `1000`, `1001` | $\text{V/cm}$, 点 | `material.py`（`Material.draw_velocity`），绘图的电场步长与采样点数（$0$ 至 $10^6\ \text{V/cm}$） |
| `ELEMENTARY_CHARGE_C`, `BOLTZMANN_J_PER_K`, `BOLTZMANN_EV_PER_K`, `PLANCK_J_S`, `LIGHT_SPEED_M_S`, `ELECTRON_MASS_KG`, `VACUUM_PERMITTIVITY_F_PER_M`, `VACUUM_PERMITTIVITY_F_PER_CM` | — | — | — | `1.602176634e-19`, `1.380649e-23`, `8.617333262e-5`, `6.62607015e-34`, `2.99792458e8`, `9.1093837015e-31`, `8.8541878128e-12`, `8.8541878128e-14` | $\text{C}$, $\text{J/K}$, $\text{eV/K}$, $\text{J}\cdot\text{s}$, $\text{m/s}$, $\text{kg}$, $\text{F/m}$, $\text{F/cm}$ | `constants.py`，全包共用的 CODATA 2018 基本物理常数（$h$、$c$、$e$、$k$ 为 2019 SI 精确定义）；[field.md](field.md) 的 `create_parameter.py`、`physics_irradiation.py`、`physics_drift_diffusion.py`、`simple.py`、`conductive.py`、`circuit_parameters.py`、`implanted_aluminium.py`、`hemt_solver_2d_transport_v1.py`，[current.md](current.md) 的 `draw.py`、`drift.py`、`diffusion.py`，[analysis.md](analysis.md) 的 `collection.py`，[device.md](device.md) 的 `build_device.py`，[deposit.md](deposit.md) 的 `laser.py` 以及 `band_structure.py`、`material.py`、`impact_ionization.py`、`hemt_material_params.py` 从这里导入 |
| `BOLTZMANN_EV_PER_K` | — | — | — | `8.617333262e-5` | $\text{eV/K}$ | `constants.py`，由 `impact_ionization.py` 导入并重导出（亦被 `incomplete_ionization.py` 导入），CODATA 2018 玻尔兹曼常数 |
| `_VAN_OVERSTRAETEN` 阈值与常数 | $E_{\text{th}} = 10^3$，$E_0 = 4.0\times 10^5$，$\hbar\omega = 0.063$，$T_0 = 293.0$ | — | — | — | $\text{V/cm}$, $\text{V/cm}$, $\text{eV}$, $\text{K}$ | `impact_ionization.py`，van Overstraeten–de Man 碰撞电离数值下限、高低场分界、光学声子能量与参考温度 |
| `OKUTO` 阈值与常数 | $E_{\text{th}} = 1.0\times 10^4$，$T_0 = 300.0$，`gamma = 1.0`，`delta = 2.0` | — | — | — | $\text{V/cm}$, $\text{K}$, 无量纲, 无量纲 | `impact_ionization.py`，Okuto–Crowell 碰撞电离阈值、参考温度与指数 |
| `_HATAKEYAMA` 阈值与常数 | — | $E_{\text{th}} = 10^4$，`OFF_AXIS_DEG = 4.0`，$\hbar\omega = 0.19$，$T_0 = 300.0$ | — | — | $\text{V/cm}$, 度, $\text{eV}$, $\text{K}$ | `impact_ionization.py`，Hatakeyama 碰撞电离阈值、偏轴角、光学声子能量与参考温度 |
| `THORNBER_PARAMETERS["Konstantinov"]` 常数 | — | $E_R = 0.36$，$\epsilon_{in} = 10$，$\epsilon_{ip} = 7$，$\lambda_n = 2.99\times 10^{-7}$，$\lambda_p = 3.25\times 10^{-7}$ | — | — | $\text{eV}$, $\text{eV}$, $\text{eV}$, $\text{cm}$, $\text{cm}$ | `impact_ionization.py`，4H-SiC Thornber 碰撞电离模型参数 |
| `_K_J_PER_K` | — | — | — | `1.380649e-23` | $\text{J/K}$ | `constants.py` 定义（`BOLTZMANN_J_PER_K`）、`band_structure.py` 以 `_K_J_PER_K` 引用，计算 $n_i(T)$ 的 CODATA 2018 玻尔兹曼常数；$E_g$ 的 eV→J 换算直接使用上表的 `ELEMENTARY_CHARGE_C` |
| `SRH_LIFETIME`（`tau_n`, `tau_p`） | `7e-3`, `7e-3` | `2.5e-6`, `0.5e-6` | `5.6e-7`, `2.4e-7` | — | $\text{s}$ | `recombination.py`，电子与空穴默认 SRH 寿命 |
| `TAT_SATURATION_FIELD` | — | `1e5` | — | — | $\text{V/cm}$ | `recombination.py`，4H-SiC 陷阱辅助隧穿场增强默认饱和场强（可通过器件文件 `parameter` 键覆盖 `"F_sat"`） |
| `F_gamma`, `pi` | — | `3.9e4`, `3.14159` | — | — | $\text{V/cm}$, 无量纲 | `recombination.py`（`TAT_FIELD_ENHANCEMENT`），TAT 特征场强与圆周率常数 |

### 单一公式双端编译与求值（`formula.py`）

为了让载流子漂移（Python 数值计算）与 DEVSIM 场求解器（符号表达式及其自动求导 `diff`）共用同一物理定义，`Formula(text, variables, **parameters)` 用 DEVSIM 表达式子集（`abs`、`exp`、`log`、`pow`、`tanh`、`ifelse(condition, a, b)` 与幂运算符 `^`）只写一次公式，并按以下步骤初始化与求值：

1. **参数词法替换（`_substitute` 与 `Formula.__init__`）**：将 `variables` 转为元组 `self.variables = tuple(variables)`。按 `**parameters` 的传入顺序遍历每个 `(name, value)`，用正则表达式 `(?<![\w.@])<name>(?![\w@])` 匹配独立的完整标识符（不匹配带小数点或 DEVSIM 节点后缀 `@n0`/`@n1` 的部分词），替换为加圆括号的 `f"({value})"` 存入 `self.text`。因为按顺序依次替换，排在前面的字符串参数可以引用自变量及排在它后面的参数（如 `BAND_STRUCTURE` 中 `n_i` 的公式先展开为 `N_c`、`N_v`、`E_g` 的关于 `T` 的子表达式，或 `_VAN_OVERSTRAETEN` 先展开 `gamma` 表达式再将其中 `hbarOmega`、`k`、`T0` 替换为数值）。
2. **递归改写 `ifelse` 并编译 Python 字节码（`_closing` 与 `_python`）**：在 `self.text` 中用正则 `(?<!\w)ifelse\(` 搜索 `ifelse(`：
   - 若未找到，直接将字符串中的 `^` 替换为 Python 幂运算符 `**` 并返回；
   - 若找到，记左括号下标 `opening = match.end() - 1`，调用 `_closing(text, opening)` 从 `opening` 起逐字符扫描括号深度 `depth`（遇 `(` 加 `1`，遇 `)` 减 `1`，在 `depth == 1` 时记录顶层逗号下标，当 `depth == 0` 时返回右括号下标 `closing` 与逗号下标列表 `commas`）。若扫描完整个字符串 `depth` 仍未归零，抛出 `ValueError: unbalanced parentheses in <text>`；若顶层逗号个数 `len(commas) != 2`，抛出 `ValueError: ifelse takes three arguments in <text>`。随后对 `condition`、`if_true`、`if_false` 三个参数及括号前后的子串递归调用 `_python`，拼接为 Python 条件表达式 `(({if_true}) if ({condition}) else ({if_false}))`。
   - 调用 `compile(_python(self.text), "<formula>", "eval")` 生成字节码对象 `self._code`。
3. **Python 数值求值（`Formula.value(**variables)`）**：核对传入的关键字参数名集合 `set(variables) == set(self.variables)`；若不相等，抛出 `ValueError: the formula takes <self.variables>, not <tuple(variables)>`。在屏蔽内置函数的受限全局字典 `{"__builtins__": {}, **_FUNCTIONS}`（仅开放 `_FUNCTIONS` 中的 `abs`、`math.exp`、`math.log`、`math.pow`、`math.tanh`）中执行 `eval(self._code, ..., variables)` 返回结果。由于 `ifelse` 已转为 Python 三元条件表达式，求值具有短路特性，只计算命中的分支（例如当 $E = 0$ 时直接返回 `0`，不会触发另一分支中 `b / E` 的除零错误）。
4. **DEVSIM 符号表达式生成（`Formula.devsim(in_conditions=None, **variables)`）**：首先核对 `set(variables) == set(self.variables)`，不一致时抛出 `ValueError: the formula takes <self.variables>, not <tuple(variables)>`。
   - 若传入了 `in_conditions` 字典，先对 `self.text` 调用 `_substitute_in_conditions(self.text, in_conditions)`：递归定位每一层 `ifelse(condition, if_true, if_false)`（括号不匹配或参数非 3 个时同样抛出 `ValueError`），**仅在第一个参数 `condition` 内**用 `_substitute` 将变量名替换为 `in_conditions` 给定的表达式；
   - 随后对整个表达式调用 `_substitute(..., variables)`，将其余位置的自变量名替换为求解器变量名或表达式。
   - 这一步用于处理 DEVSIM 边模型中的零场保护（[field.md](field.md) 的 `physics_avalanche.py` 传入 `in_conditions={"E": "abs(ElectricField)"}`、`E="abs(ElectricField)+1"`）：DEVSIM 求值 `ifelse` 时会同时计算两个分支，分支内的 `b / E` 用 `abs(ElectricField)+1` 避免除以零，而条件判断中的阈值比较仍保持精确的 `abs(ElectricField) > 1e3`（`"vanOverstraeten"`）或 `abs(ElectricField) > 1e4`（`"Hatakeyama"`）。

### 材料初始化、迁移率与碰撞电离系数计算（`material.py`, `impact_ionization.py`）

1. **构造 `Material` 实例（`Material.__init__` 与 `mat_database`）**：记录 `self.mat_name = mat_name`，调用 `self.mat_database()` 按 `"Si"`、`"SiC"`、`"Diamond"` 三个 `if` 分支写入 `permittivity`、`hole_mass`、`electron_mass`、默认 `avalanche_model` 与默认 `mobility_model`。若构造参数 `mobility_model != None`，覆盖 `self.mobility_model`；若 `avalanche_model != None`，覆盖 `self.avalanche_model`。随后在 `MOBILITY` 中取键 `(mat_name, mobility_model)` 存为 `self.mobility`，没有这个键时抛出 `ValueError: Mobility model <self.mobility_model> is not defined for <self.mat_name>`；`avalanche_model` 不为 `None` 时在 `AVALANCHE_MODELS[mat_name]` 中取它存为 `self.impact_ionization`，没有时抛出 `ValueError: Avalanche model <self.avalanche_model> is not defined for <self.mat_name>`，为 `None` 时 `self.impact_ionization` 为 `None`。`mat_name` 取 `"Si"`、`"SiC"`、`"Diamond"` 之一。
2. **求取载流子迁移率（`Material.cal_mobility(temperature, input_doping, charge, electric_field)`）**：
   - 取构造时存下的 `self.mobility`。若 `electric_field < 0`，抛出 `ValueError`（`electric_field must be non-negative, got <electric_field>`）；全部模型的电场模长非负。
   - `charge > 0` 取 `"hole"`，否则取 `"electron"`，以 `value(T=temperature, N=input_doping, E=electric_field)` 求出这个载流子的 `Formula` 并返回。式子里 $t = T / 300$；`"Selberherr"`、`"Das"` 用 $|N|$ 代入式 (3)–(7)，`"Pernegger"` 不含 $N$；`"Reggiani"` 在 $N \ge 0$ 时取 $N_D = N, N_A = 0$，否则取 $N_A = -N, N_D = 0$，代入式 (8)–(10)。
3. **求取碰撞电离系数（`Material.cal_coefficient(electric_field, charges, temperature)` 与 `hatakeyama`）**：
   - `self.impact_ionization` 为 `None`（`"Diamond"` 缺省）时抛出 `ValueError: Material <self.mat_name> has no avalanche model`；别的材料的模型名（如为 `"SiC"` 选 `"vanOverstraeten"`）在构造时已报错。
   - `electric_field < 0` 时抛出 `ValueError`（`electric_field must be non-negative, got <electric_field>`），检查在求值之前。
   - `charges` 为 `-1`（电子）或 `+1`（空穴）：返回 `self.impact_ionization["electron"]` 或 `["hole"]` 的 `.value(E=electric_field, T=temperature)`；`charges` 为 `0` 时返回 `0.0`。
   - `"vanOverstraeten"`：式 (11)–(12)。`"Okuto"`：式 (13)，$E \le 1.0\times 10^4\ \text{V/cm}$ 时为 $0$。`"Thornber"`：`THORNBER`，式 (17)，$E = 0$ 处为 $0$。
   - `"Hatakeyama"`：`hatakeyama("electron")` 与 `hatakeyama("hole")` 的 `Formula`，在导入 `material.py` 时以缺省 `angle_deg = OFF_AXIS_DEG` 构造一次。`hatakeyama` 把 `angle_deg`（默认 `4.0` 度）转为弧度，求 `along_0001 = cos(angle)` 与 `along_1120 = sin(angle)`，按式 (14)–(15) 预算常数 `B`、`a`、`A` 与子表达式字符串 `b`；`.value(E=E, T=T)` 求式 (16)。
   - 在缺省 $4^\circ$ 偏角下，式 (15) 的 $b(E)$ 定义于 $E \lesssim 1.16\times 10^8\ \text{V/cm}$（电子）与 $E \lesssim 9.44\times 10^7\ \text{V/cm}$（空穴）。
4. **绘制漂移速度曲线（`Material.draw_velocity(temperature, Neff)`）**：
   - 检查 `plt is None`（环境中未安装 `matplotlib`）；若为 `None`，抛出 `RuntimeError: matplotlib is required for draw_velocity`。
   - 对 `i in range(1001)`、步长 `x_step = 1000`（即 $x = 1000\,i\ \text{V/cm}$，覆盖 $0$ 至 $10^6\ \text{V/cm}$），依次计算电子漂移速度 `y_e = x * self.cal_mobility(temperature, Neff, -1, x)` 与空穴漂移速度 `y_h = x * self.cal_mobility(temperature, Neff, +1, x)`（$\text{cm/s}$）。
   - 创建双对数坐标图（`plt.xscale("log")`、`plt.yscale("log")`），绘制 `"electron"` 与 `"hole"` 速度曲线，调用 `output(__file__, "model")` 获取输出目录，并将图像保存至 `<output_directory>/<mat_name>Mobility<mobility_model>.png`。

### 不完全电离与自由空穴浓度求解（`incomplete_ionization.py`）

1. **计算浓度修正能级（`_levels(dopant, concentration_cm3)`）**：计算 Pearson–Bardeen 电离能下降量 $\Delta E_{\text{fall}} = \text{dopant.fall\_ev\_cm} \cdot N^{1/3}$（$\text{eV}$），将 `dopant.levels` 中每个能级 $(\Delta E_{0,i}, f_i)$ 变换为 $(\Delta E_{0,i} - \Delta E_{\text{fall}}, f_i)$ 列表。
2. **生成电离比例 `Formula`（`ionized_fraction(material, element, concentration_cm3=0.0)`）**：从 `DOPANTS[material][element]` 查出 `Dopant`（未知的材料或元素名会抛出 `KeyError`）。遍历 `_levels(dopant, concentration_cm3)` 的第 $i$ 个能级，令 $n_{1,i}$ 子式为 `N_band*exp(-E<i>/(k*T))`，生成带零载流子下溢保护的项 `ifelse(carriers > 0, f<i>*N_band*exp(-E<i>/(k*T))/(N_band*exp(-E<i>/(k*T)) + g*carriers), f<i>)`，用 `" + "` 拼接全部能级项，构造自变量为 `["carriers", "N_band", "T"]` 的 `Formula` 返回。
3. **求解补偿受主层自由空穴浓度（`free_holes(material, element, acceptors_cm3, donors_cm3, temperature_k)`）**：
   - 读取 `dopant = DOPANTS[material][element]`（未知材料或元素抛出 `KeyError`）。
   - 校验 `dopant.kind != "acceptor" or len(dopant.levels) != 1`；若不满足单能级受主条件（如施主 `"N"`、`"P"`），抛出 `ValueError: <element> in <material> is not an acceptor of one level`。
   - `acceptors_cm3 < donors_cm3` 时抛出 `ValueError`，写明两个浓度。
   - 调用 `_levels(dopant, acceptors_cm3)` 取出唯一能级的电离能 `level_ev`（$\text{eV}$），调用 `BAND_STRUCTURE[material]["N_v"].value(T=temperature_k)` 计算价带有效状态密度 $N_v(T)$（$\text{cm}^{-3}$）。
   - 按式 (23) 计算 `scale_cm3` 与 `taken`；`scale_cm3` 为 $0$ 时返回 $0$，否则返回式 (24) 的自由空穴浓度（$\text{cm}^{-3}$）。近似：温度高于施主冻结区，补偿施主 $N_D$ 完全电离，自由电子与本征载流子浓度 $n_i$ 略去，适用于 $N_A \ge N_D$ 的 p 型区。

## 软件实现

### 模块与函数分工

- `formula.py`：提供将 DEVSIM 表达式文本同时编译为 Python 求值函数与 DEVSIM 符号表达式字符串的 `Formula` 类，以及词法替换函数 `_substitute`、括号配对扫描函数 `_closing`、Python 三元表达式转换函数 `_python` 与 `ifelse` 条件内局部替换函数 `_substitute_in_conditions`。
- `material.py`：定义静态相对介电常数字典 `RELATIVE_PERMITTIVITY`、碰撞电离模型注册表 `AVALANCHE_MODELS` 与 `Material` 类（含 `mat_database`、`cal_mobility`、`cal_coefficient`、`draw_velocity`），以及绘制 `"Si"`（$300\ \text{K}, 5\times 10^{12}\ \text{cm}^{-3}$）和 `"SiC"`（$300\ \text{K}, 5\times 10^{13}\ \text{cm}^{-3}$）漂移速度图的脚本入口 `main`。
- `constants.py`：定义全包共用的 CODATA 2018 基本物理常数 `ELEMENTARY_CHARGE_C`、`BOLTZMANN_J_PER_K`、`BOLTZMANN_EV_PER_K`、`PLANCK_J_S`、`LIGHT_SPEED_M_S`、`ELECTRON_MASS_KG`、`VACUUM_PERMITTIVITY_F_PER_M` 与 `VACUUM_PERMITTIVITY_F_PER_CM`。
- `draw.py`：`raser model --draw` 的入口；`drift_velocity` 算漂移速度，`ionization_coefficients` 按 `AVALANCHE_MODELS` 里该材料的每个模型算碰撞电离系数。
- `mobility.py`：定义迁移率公式字典 `MOBILITY`，键为 `(材料, 模型名)`，值为电子与空穴各一个自变量为 `["T", "N", "E"]` 的 `Formula`。
- `impact_ionization.py`：从 `constants.py` 导入玻尔兹曼常数 `BOLTZMANN_EV_PER_K`，并定义 4H-SiC 缺省晶向偏角 `OFF_AXIS_DEG`、硅的 van Overstraeten–de Man 与 Okuto–Crowell 碰撞电离公式字典 `VAN_OVERSTRAETEN`、`OKUTO`，4H-SiC 的 Thornber 参数集注册表 `THORNBER_PARAMETERS` 与其工厂函数 `thornber`（`THORNBER = thornber("Konstantinov")`），以及带缓存的 4H-SiC Hatakeyama 碰撞电离公式生成函数 `hatakeyama`。
- `band_structure.py`：构建硅（Green 1990 有效态密度与热速度、Varshni/Thurmond 随温禁带、Slotboom 1976/1977 禁带变窄）、4H-SiC 与金刚石的能带公式字典 `BAND_STRUCTURE`、禁带变窄公式字典 `BANDGAP_NARROWING`、`SLOTBOOM_MIN_TEMPERATURE_K`、`slotboom_reference_shift_j` 与 `silicon_thermal_velocities`。
- `dopants.py`：定义掺杂元素数据类 `Dopant`、构造辅助函数 `_donor` 与 `_acceptor` 以及三类材料的掺杂能级注册表 `DOPANTS`。
- `incomplete_ionization.py`：提供能级浓度修正辅助函数 `_levels`、掺杂电离比例公式生成函数 `ionized_fraction` 与补偿 p 型层自由空穴浓度求解函数 `free_holes`。
- `hemt_material_params.py`：见 [`apps/hemt`](../apps/hemt.md#材料公式)。
- `recombination.py`：定义 SRH 复合率公式 `SRH`、三类材料的默认载流子寿命字典 `SRH_LIFETIME`、陷阱辅助隧穿默认饱和场强 `TAT_SATURATION_FIELD` 与场增强因子公式 `TAT_FIELD_ENHANCEMENT`。

### 核心数据结构

- `Formula`（`formula.py`）：跨求解器物理公式对象，包含自变量名元组 `variables`（`tuple[str, ...]`，自变量单位依具体物理量而定：`E` 与 `F_sat` 为 $\text{V/cm}$，`T` 为 $\text{K}$，`N`、`n`、`p`、`n_i`、`n1`、`p1`、`carriers`、`N_band` 为 $\text{cm}^{-3}$，`tau_n`、`tau_p` 为 $\text{s}$）、展开参数后的 DEVSIM 表达式文本 `text`（`str`）以及预编译 Python 字节码 `_code`（`code` 对象）。
- `Material`（`material.py`）：材料物性与输运计算实例，包含材料名称 `mat_name`（`str`）、相对介电常数 `permittivity`（`float`，无量纲）、电子有效质量 `electron_mass` 与空穴有效质量 `hole_mass`（`float`，$\text{kg}$，`"Diamond"` 下未设置该属性）、迁移率模型名 `mobility_model`（`str`）、碰撞电离模型名 `avalanche_model`（`str | None`），以及 `mobility_model` 对应的电子、空穴迁移率 `mobility`（`dict[str, Formula]`，键为 `"electron"`、`"hole"`）与 `avalanche_model` 对应的电子、空穴碰撞电离系数 `impact_ionization`（`dict[str, Formula] | None`，无碰撞电离模型时为 `None`）；场求解与漂移都取这两项。
- `Dopant`（`dopants.py`）：冻结数据类（`@dataclass(frozen=True)`），包含杂质类型 `kind`（`str`，取 `"donor"` 或 `"acceptor"`）、能级与格位占比元组 `levels`（`tuple[tuple[float, float], ...]`，每项为 `(零掺杂电离能 [eV], 格位占比 [无量纲])`）、简并因子 `degeneracy`（`float`，无量纲）以及电离能随浓度下降系数 `fall_ev_cm`（`float`，默认 `0.0`，单位 $\text{eV}\cdot\text{cm}$）。

## 接口

使用者在器件文件中能设并与本包模型相关的只有下表列出的键，其余全部模型参数（相对介电常数、有效质量、各材料缺省选用的迁移率模型及各模型系数、碰撞电离参数与 $4.0^\circ$ 偏轴角、能带参数、掺杂能级与简并度、SRH 寿命、TAT 特征场强 `F_gamma`）均写死在代码中；其中写入 DEVSIM 区域参数的副本可在场求解中被 `parameter` 键覆盖，一个器件文件只设一个（见上文内置常数）。命令行用 `raser model --draw <材料>` 绘制模型曲线（见 [命令行接口](../cli.md)）；场求解与载流子输运的命令行用法分别见 [../stages/field.md](../stages/field.md) 与 [../stages/current.md](../stages/current.md)。

### 器件文件读取的键

器件 JSON 中的以下键由 [device.md](device.md)、[field.md](field.md) 与 [current.md](current.md) 读取后传入本包各接口：

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `material` | 无（必选） | 无 | 半导体材料标识，取 `"Si"`、`"SiC"` 或 `"Diamond"`；网格区域里的 `"Silicon"`、`"SiliconCarbide"` 是 DEVSIM 区域材料名，与此键分开。其他取值下 `mat_database` 不设 `mobility_model`，构造 `Material` 时抛出 `AttributeError`。此键决定 `Material`、`RELATIVE_PERMITTIVITY`、`BAND_STRUCTURE`、`DOPANTS`、`SRH_LIFETIME` 的材料分支及缺省 `mobility_model` |
| `temperature` | 无（必选） | $\text{K}$ | 器件温度 $T$，传入 `Material.cal_mobility`、`Material.cal_coefficient`、`BAND_STRUCTURE`、`free_holes` 及 DEVSIM 区域参数 `"T"` |
| `mobility_model` | 材料缺省模型 | 无 | 迁移率模型名称（`"Si"`：`"Selberherr"`、`"Reggiani"`；`"SiC"`：`"Das"`；`"Diamond"`：`"Pernegger"`），不写时取材料缺省模型；同一模型进入 DEVSIM 场求解（[field.md](field.md) 的 `CreateMobility`）与 [current.md](current.md) 的漂移与扩散，名字不认识时抛出 `ValueError` |
| `avalanche_model`, `enable_gain` | 材料缺省模型, `False` | 无 | `has_avalanche` 为真时启用倍增。模型取器件 `Material` 的 `impact_ionization`（`"Si"`：`"vanOverstraeten"`、`"Okuto"`；`"SiC"`：`"Hatakeyama"`、`"Thornber"`；`"Diamond"`：没有，启用增益时抛 `ValueError`）；同一模型进入 DEVSIM 场求解（[field.md](field.md) 的 `physics_avalanche.py` 的 `CreateImpactGeneration`）、[field.md](field.md) 的 `_integrate_planar_gain` 与 [current.md](current.md) 的 `_build_local_gain_carriers`；`enable_gain` 还控制 `TAT_FIELD_ENHANCEMENT` |
| `bandgap_narrowing` | `null`（使用 `"Schwandt"` 辐照模型且未显式写出时自动取 `"Slotboom"`） | 无 | 硅禁带变窄模型名称，可选 `null` 或 `"Slotboom"`（仅 `"Si"` 支持，需 $T \ge 250\ \text{K}$）；校验按顺序检查：① 取值只能为 `null` 或 `"Slotboom"`，② 选用 `"Schwandt"` 时显式写成非 `"Slotboom"`（含显式写 `null`）抛出 `ValueError`，③ 非 `"Si"` 写 `"Slotboom"` 抛出 `ValueError`，④ 有效模型为 `"Slotboom"` 且 $T < 250\ \text{K}$ 抛出 `ValueError` |
| `doping.Donors`, `doping.Acceptors` | 无（场求解与纯扩散必选） | $\text{cm}^{-3}$ | 施主与受主浓度表达式；[field.md](field.md) 求得网格净掺杂 `NetDoping` 后由 [current.md](current.md) 传入 `Material.cal_mobility`，纯扩散收集 `collect_by_diffusion` 直接取两者数值差传入 `Material.cal_mobility` |
| `parameter` | 无（可选） | 依参数而定 | `{"name": <str>, "value": <float>}`，由 [field.md](field.md) 的 `create_parameter` 写入 DEVSIM 区域参数；当 `"name"` 为 `"F_sat"` 时覆盖 `"SiliconCarbide"` 区域的默认饱和场强 `TAT_SATURATION_FIELD`（`1e5` $\text{V/cm}$）。名字须是该区域已有的参数，否则抛出 `ValueError: the device file sets parameter <name>, which region <region> does not have` |
| `resistive_layer.implanted`, `resistive_layer.thickness`, `resistive_layer.anneal` | 无（阻性层未给 `sheet_resistance` 时必选） | $\text{cm}^{-2}$, $\mu\text{m}$, $^\circ\text{C}$ | 铝注入 4H-SiC 阻性层的注入剂量、厚度与退火温度，由 [field.md](field.md) 的 `implanted_aluminium.sheet_resistance` 换算为激活受主与补偿施主浓度后传入 `free_holes("SiC", "Al", ...)` 与 `Material("SiC").cal_mobility` |

### 输入与输出文件

`core/model` 是纯内存物理模型库，输出的数值与符号表达式在内存中直接交给 [device.md](device.md)、[field.md](field.md)（写出 `<project>/field/nodes/<节点号>/` 场节点里的 `.pkl` 与 `.json` 文件）和 [current.md](current.md)（写出 `current.h5`）。

### 绘图输出

命令行使用 `raser model --draw <材料>`（`Si`、`SiC` 或 `Diamond`）在 `work/model/<材料>/plots/` 下画两张图（见 [命令行接口](../cli.md)）：`drift_velocity.png` 是该材料缺省迁移率模型给出的电子和空穴漂移速度 $E\,\mu(E)$ 随电场（$10^2$ 至 $10^6\ \text{V/cm}$，双对数）的曲线，温度取 $250$、$300$、$350\ \text{K}$，有效掺杂取 Si $10^{12}$、SiC $10^{14}$、Diamond $10^{12}\ \text{cm}^{-3}$；`ionization_coefficient.png` 是 $300\ \text{K}$ 下该材料每个碰撞电离模型（`AVALANCHE_MODELS`）的电子和空穴碰撞电离系数随电场（$10^5$ 至 $10^{6.5}\ \text{V/cm}$）的曲线，没有碰撞电离模型的材料（Diamond）不画这张。另有一条只供 Python 调用的路径，图名、位置和电场范围都与命令行不同： `Material(<材料名>).draw_velocity(temperature, Neff)`（例如 `Material("SiC").draw_velocity(300, 1e14)`），通过 [../supports/README.md](../supports/README.md) 的 `output(__file__, "model")` 在 `<项目根>/model/model/` 下生成漂移速度图；项目根取环境变量 `RASER_PROJECT_PATH`，未设时为当前目录：

| 文件名 | 内容 | 单位 |
| --- | --- | --- |
| `<mat_name>Mobility<mobility_model>.png` | 给定温度 `temperature`（$\text{K}$）与有效掺杂浓度 `Neff`（$\text{cm}^{-3}$）下，电子（`"electron"`）与空穴（`"hole"`）在电场 $0$ 至 $10^6\ \text{V/cm}$（步长 $1000\ \text{V/cm}$，共 $1001$ 点）上的双对数漂移速度曲线，图标题为 `"Mobility Model"` | 横轴 `ElectricField  [V/cm]`，纵轴 `Velocity [cm/s]` |

## 参考文献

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
- [15] G. A. M. Hurkx, D. B. M. Klaassen, M. P. G. Knuvers, “A new recombination model for device simulation including tunneling”, IEEE Trans. Electron Devices 39 (1992) 331, doi:10.1109/16.121690
- [16] C. R. Crowell, S. M. Sze, “Temperature dependence of avalanche multiplication in semiconductors”, Appl. Phys. Lett. 9 (1966) 242, doi:10.1063/1.1754731
- [17] M. A. Green, “Intrinsic concentration, effective densities of states, and effective mass in silicon”, J. Appl. Phys. 67 (1990) 2944, doi:10.1063/1.345414
- [18] T. Hatakeyama, “Measurements of impact ionization coefficients of silicon carbide for high voltage power devices”, Phys. Status Solidi A 206 (2009) 2284, doi:10.1002/pssa.200925213
- [19] A. Das, S. P. Duttagupta, “TCAD simulation for alpha-particle spectroscopy using SiC Schottky diode”, Radiat. Prot. Dosim. 167 (2015) 443, doi:10.1093/rpd/ncu369
- [20] W. J. Schaffer, G. H. Negley, K. G. Irvine, J. W. Palmour, “Conductivity anisotropy in epitaxial 6H and 4H SiC”, MRS Proc. 339 (1994) 595, doi:10.1557/PROC-339-595
- [21] Z. Li et al., “Mechanisms of proton irradiation-induced defects on the electrical performance of 4H-SiC PIN detectors”, JINST 21 (2026) P03010, doi:10.1088/1748-0221/21/03/P03010, arXiv:2503.09016
- [22] H. Pernegger et al., “Charge-carrier properties in synthetic single-crystal diamond measured with the transient-current technique”, J. Appl. Phys. 97 (2005) 073704, doi:10.1063/1.1863417
- [23] K. K. Thornber, “Applications of scaling to problems in high-field electronic transport”, J. Appl. Phys. 52 (1981) 279, doi:10.1063/1.328490
- [24] A. O. Konstantinov, Q. Wahab, N. Nordell, U. Lindefelt, “Ionization rates and critical fields in 4H silicon carbide”, Appl. Phys. Lett. 71 (1997) 90, doi:10.1063/1.119478
- [25] Y. P. Varshni, “Temperature dependence of the energy gap in semiconductors”, Physica 34 (1967) 149, doi:10.1016/0031-8914(67)90062-6
- [26] C. D. Thurmond, “The Standard Thermodynamic Functions for the Formation of Electrons and Holes in Ge, Si, GaAs, and GaP”, J. Electrochem. Soc. 122 (1975) 1133, doi:10.1149/1.2134410
- [27] J. W. Slotboom, H. C. de Graaff, “Measurements of Bandgap Narrowing in Si Bipolar Transistors”, Solid-State Electronics 19 (1976) 857, doi:10.1016/0038-1101(76)90043-5
- [28] J. W. Slotboom, “The $pn$-product in silicon”, Solid-State Electronics 20 (1977) 279, doi:10.1016/0038-1101(77)90108-3
