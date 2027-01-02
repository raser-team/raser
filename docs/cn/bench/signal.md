# 单器件信号测试（`bench/signal`）

`signal`（`raser_bench` 包）是单器件的基准全链路测试，以命令行给定的被测器件为主体。它从 [探测器组件（`components/device`）](../components/device.md)、[能量沉积组件（`components/deposit`）](../components/deposit.md)、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md) 和 [触发组件（`components/trigger`）](../components/trigger.md) 读入单块器件与单个源、装置、电子学配置，依次走完 [`field`](../stages/field.md)、[`deposit`](../stages/deposit.md)、[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md) 和 [`analysis`](../stages/analysis.md) 八个环节，输出被测器件的电荷收集效率，以及各定时量相对真实沉积时刻的时间差分布与时间分辨。相对真实沉积时刻的时间分辨在实验里不可观测，要测实验可观测的时间分辨用 [`timeres`](timeres.md)。

## 装置与通用范式

### 通用做法与物理定义

学术界测试单块半导体探测器的信号响应与电荷收集效率（Charge Collection Efficiency，CCE）时，用放射源（$\beta$ 源、$\alpha$ 源）、单能粒子束流或脉冲激光照射施加反向偏压的被测器件，读出电极上的感应电流经前端放大器、数字化器与触发判选记录为电压波形，由收集到的电荷与入射粒子在灵敏区电离产生的初始电荷之比给出电荷收集效率。

在 RASER 中，单个事例的电荷收集效率 $\eta$ 与重建定时时刻相对真实沉积时刻的时间差 $\Delta t$ 分别为：

$$\eta = \frac{\left|\sum_{j} Q_{j}\right|}{N_{\text{pairs}}\,e_0} \tag{1}$$

$$\Delta t = t_{\text{reco}} - t_{\text{truth}}, \qquad t_{\text{truth}} = \min_{k} t_{k} \tag{2}$$

其中：

- $\eta$：单事例电荷收集效率（无量纲；存在雪崩倍增时 $\eta > 1$）；
- $Q_j$：第 $j$ 个读出电极的带符号净感应电荷，$\text{C}$（由 `current` 节点的 `current.h5` 的 `charge` 数据集给出，含时间窗前后的欠流箱与溢流箱）；
- $N_{\text{pairs}}$：该事例进入漂移的电子-空穴对数（倍增前），对（由 `current` 节点的 `current.h5` 的 `sensitive_pairs` 数据集给出，含生在非导电区、因场强过低没有移动的对；缺这一列时报错）；
- $e_0$：元电荷，代码中常数 `ELEMENTARY_CHARGE` 取 $1.602176634\times 10^{-19}\ \text{C}$；
- $t_{\text{reco}}$：由重建波形提取的脉冲定时时刻（过阈时刻 `ToA`、时间重心 `CoG` 或各恒比分数时刻 `CFD10`–`CFD90`），$\text{s}$；
- $t_k$：该事例在 `deposit` 节点的 `deposit.h5` 中第 $k$ 个能量沉积步的全局时刻，$\text{s}$，$t_{\text{truth}}$ 为该事例最早沉积步的时刻 `truth`，$\text{s}$；
- $\Delta t$：重建时刻相对真实最早沉积时刻的时间差，$\text{s}$。

式 (1) 由 [`core/analysis/collection.py`](../core/analysis.md) 的 `collection_efficiency(charge, pairs)` 对 `current` 节点里有对进入漂移（`sensitive_pairs > 0`）的事例计算，并由 [`core/analysis/collection.py`](../core/analysis.md) 的 `efficiency_spread` 汇总样本均值 `mean`、均值标准误 `mean_error` 与样本标准差 `spread`（自由度修正 `ddof=1`）。式 (2) 由 [`core/analysis/timing.py`](../core/analysis.md) 的 `event_times` 与 `time_widths` 计算，对 `trigger` 记录下来且在 `reconstruction` 中找到团簇种子的 `selected` 事例调用 [`core/analysis/resolution.py`](../core/analysis.md) 的 `core_width` 做截断高斯最大似然迭代拟合，给出核心宽度 `sigma` 与 `sigma68`（单位 $\text{s}$）。半导体探测器信号形成与电荷收集测量原理见文献 [1]（G. Lutz, *Semiconductor Radiation Detectors: Device Physics*, Springer (2007), doi:10.1007/978-3-540-71679-2）。

局限：式 (2) 直接以仿真记录的真实最早沉积时刻 $t_{\text{truth}}$ 为参考，不含参考探测器时间抖动与符合触发，在真实实验中不可直接观测。

### Geant4 装置几何

默认装置为 `device_alone`（`raser/components/g4setup/device_alone.py`，见 [`../components/deposit.md`](../components/deposit.md)）：世界立方体材料为真空 `"G4_Galactic"`，以 `along_beam` 一列的中点为中心，半边长不小于 `WORLD_HALF_SIDE = 25000` $\mu\text{m}$。世界坐标原点 $(0, 0, 0)\ \mu\text{m}$ 在源上（带准直孔时在准直孔出口面中心，准直孔本体在 $z < 0$ 一侧，装置里各 `gap` 从准直孔出口面算起），$z$ 轴沿束流指向下游；装置通过 `"along_beam": ["source", {"gap": 17000}, {"slot": "Device"}]`（`"materials": {}`、`"objects": {}`）在源下游 $17\ \text{mm}$ 处放置被测器件逻辑体 `"Device"`，前表面中心位于 $(0, 0, 17000)\ \mu\text{m}$，有源层占据 $x \in [-l_x/2, l_x/2]$、$y \in [-l_y/2, l_y/2]$、$z \in [17000, 17000 + l_z]\ \mu\text{m}$（器件如含灵敏层以外的各层则紧接在其下游），器件内最大步长 `maxstep = 2` $\mu\text{m}$。

电荷收集效率就由这个装置给出，和时间分辨用同一批事例，测效率不另换装置。

`device_alone` 的 `source` 块写 `{"name": "decay/Sr90"}`：默认 `decay/Sr90` 源在铜准直孔入口轴线上等概率选择静止的 Sr-90 或 Y-90 核素，按全空间衰变；铜准直孔长 `3000` $\mu\text{m}$，孔半径 `500` $\mu\text{m}$，方形外截面边长 `8000` $\mu\text{m}$，装置中的源位置表示出口中心，后续间距从出口面算起，作业按完整出射块的统计量记录 `emission_probability`。此外，`signal` 组件目录（`src/raser_bench/signal/components/g4setup/`，见 [`../components/deposit.md`](../components/deposit.md)）还提供 `pcb_readout_gdml`（`"geant4_model": "gdml_import"`，导入外部 `pcb_readout.gdml`，世界半边长 `world_half_size_um = 2000000` $\mu\text{m}$，`source` 块写 `{"name": "decay/Sr90", "at": [0, 0, -60000], "towards": [0, 0, 10000]}`）。

### 四类信号源

换源就是换装置 `source` 块指的源组件，链和输出不变：

- **$\beta$ 源**：`device_alone` 写的是 `decay/Sr90`（`raser/components/source/decay/Sr90.json`，`"kind": "decay_source"`）。每个事例等概率抽取 $^{90}\text{Sr}$（`[38, 90]`）或子核 $^{90}\text{Y}$（`[39, 90]`）在所带铜准直孔（`par_radius = 0`，孔半径 `500` $\mu\text{m}$、长 `3000` $\mu\text{m}$、方形外截面边长 `8000` $\mu\text{m}$，见 [`../components/deposit.md`](../components/deposit.md)）入口轴线上静止按全空间衰变，实验从准直孔出口面的共享出射块逐次重放衰变粒子，并按完整出射块统计量记录 `emission_probability`。电子穿透器件，整条径迹穿过灵敏区，近似最小电离粒子。
- **$\alpha$ 源**：例如 `decay/Am241`（`raser/components/source/decay/Am241.json`，`"kind": "decay_source"`，`nuclides = [[95, 241]]`，Geant4 模拟 $^{241}\text{Am}$ 衰变，$\alpha$ 主线 $5.486\ \text{MeV}$）。$\alpha$ 粒子在器件表层很浅的深度内停下，能量沉积集中在入射面附近。
- **激光**：单光子吸收（`"SPA"`）或双光子吸收（`"TPA"`），从顶面、底面或侧面（`"top"`、`"bottom"`、`"edge"`）入射，在焦点 $(x_{\text{focus}}, y_{\text{focus}}, z_{\text{focus}}) = (\text{fx\_rel}\cdot l_x,\, \text{fy\_rel}\cdot l_y,\, \text{fz\_rel}\cdot l_z)$（单位 $\mu\text{m}$）附近产生载流子。激光组件的键见 [`../components/deposit.md`](../components/deposit.md)。

- **束流**：单能粒子束（`"kind": "beam"`），例如质子束 `beam/proton`（`raser/components/source/beam/proton.json`，`par_type = "proton"`，动能 `par_energy = 1000.0` $\text{MeV}$，横向随机偏移半宽 `par_randx = par_randy = 0` $\mu\text{m}$）。一个事例里可以发射单个粒子，也可以通过 `particles` 列表同时发射多个粒子（见 [`../apps/bmos.md`](../apps/bmos.md)）。

![HPK-Si-PiN 单事例载流子漂移路径](../../images/current/drift-path-HPK-Si-PiN.png)

`HPK-Si-PiN` 在 `device_alone` 写的 `decay/Sr90` 源下一个事例的电子和空穴漂移路径：$\beta$ 电子穿透整个器件，沿径迹产生的载流子分别向两极漂移。

图由 `raser signal my-PiN -s 2 --seed 1` 画出（`my-PiN` 由 `raser new --from HPK-Si-PiN` 复制，`config.json` 里 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`），取自 `200 V` 第 `0` 个作业 `current` 节点的 `plots/drift_path_1055.png`。

![HPK-Si-PiN 单事例感应电流](../../images/current/event-HPK-Si-PiN.png)

同一个 Sr90 $\beta$ 电子事例在读出电极 `top` 上的感应电流：电子分量、空穴分量和总电流，横轴 `Time [ns]`，纵轴 `Current [μA]`。

图由 `raser signal my-PiN -s 2 --seed 1` 画出（`my-PiN` 由 `raser new --from HPK-Si-PiN` 复制，`config.json` 里 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`），取自 `200 V` 第 `0` 个作业 `current` 节点的 `plots/current_1055.png`。

### 代码执行步骤与内置常数

单个 `signal` 作业按以下顺序执行：

1. **检查与求解共享场（`field`）**：主命令在作业开始前检查 `<project>/field/` 下是否存在匹配当前器件、偏压 `voltage`（$\text{V}$）与辐照注量 `irradiation_flux`（$\text{cm}^{-2}$，$1\ \text{MeV}$ 中子等效注量）的场节点；未就绪则在作业开始前补算，存进 `<project>/field/nodes/<节点号>/`（写入期间带 `.part` 后缀，完成后落盘并含 `node.json`）。实验在 `points.json` 中记录该节点号，并用视图软链接 `points/<点名>/field` 指向它。
2. **能量沉积与电离对生成（`deposit`）**：`stages/deposit.py` 调用 `write_simulated_deposits` 运行 Geant4（或 `toy_mip`）。仅保留在 `"Device"` 内总沉积能量 $E_{\text{tot}} > 0$ 且满足 $\text{edep\_min} \le E_{\text{tot}} \le \text{edep\_max}$ （单位 $\text{MeV}$，未设上下限时仅要求 $E_{\text{tot}} > 0$）的事例，直至录满 `events_per_job` 个事例（最多生成 `generated_limit` 个源事例，超过仍未录满则抛出 `RuntimeError`）或生成满 `generated_per_job` 个源事例。每步沉积能量 $E_k$（$\text{MeV}$）在 `ionized_pairs` 中除以材料平均电离能 $\varepsilon_{\text{pair}}\times 10^{-6}$（$\text{MeV}$）并按 `fano` 开关抽样电子-空穴对数，将每步坐标从 Geant4 世界坐标按式 (18) 的逆变换（见 [`core/deposit`](../core/deposit.md#沿束流的一列)）换到器件坐标 $[0, l_x] \times [0, l_y] \times [0, l_z]\ \mu\text{m}$ 写入 `deposit` 节点的 `deposit.h5`，并按 `deposit.plots` 在节点内绘制几何与径迹图。若录得 `0` 个事例，抛出 `Ended` 提前结束作业。
3. **载流子漂移与感应电流分箱（`current`）**：`stages/current.py` 加载 `DevsimField`，调用 `write_induced_currents`（默认开启热扩散 `diffusion=True`）对每个记录事例在器件与电极阵列边界内推进电子、空穴漂移（含辐照俘获与雪崩倍增），按 Shockley-Ramo 定理在时间箱宽 `t_bin`（1D 为 $5\ \text{ps}$，2D/3D 为 $50\ \text{ps}$）上分箱累加感应电流并写出 `current` 节点的 `current.h5`，同时在节点内为前 `current.plots` 个事例绘制漂移路径与电流图。
4. **等效电路与前端放大器读出（`readout`）**：`stages/readout.py` 构建器件等效电路 `DeviceCircuit` 并按 `+` 拆分加载 `amplifier` 指定的 SPICE 子电路链，调用 `ngspice` 求解瞬态响应与频域热噪声谱（以由作业种子派生的 `readout` 噪声种子独立合成时域高斯热噪声叠入波形），仅保存最大电压摆幅 $\ge 10^{-3} V_{\max}$ 的通道写入 `readout` 节点的 `readout.h5`。
5. **数字化与触发（`digitizer`、`trigger`）**：`digitizer` 按 `digitizer.device` 指定的数字化器组件（如示例配置中的 `MXR608A`）的模拟带宽、采样和量化（时钟相位与孔径抖动由作业种子派生的 `digitizer` 种子抽取）把模拟波形转为量化码写入 `digitizer` 节点的 `digitizer.h5`；`trigger` 按触发条件判定记录哪些事例，将被记录事例的事例号数据集 `event`（`int64`）写入 `trigger` 节点的 `trigger.h5`。
6. **波形特征提取与成簇（`reconstruction`）**：`stages/reconstruction.py` 读取 `digitizer.h5` 中被 `trigger.h5` 记录的事例，按 `lsb_V`、`offset_V` 把量化码换回电压（$\text{V}$），采样时刻为 `t0 + k·sampling_period`；将 `threshold` 与 `amplitude_threshold` 从 $\text{mV}$ 乘以 $10^{-3}$ 换为 $\text{V}$，扣除前段内 [$N_{\text{base}}$](../core/reconstruction.md#基线扣除与极性翻转) 个采样点的均值基线并按脉冲边沿 `edge` 翻正，提取幅度、`ToA`、`ToT`、`CoG`、`area` 及各 `fractions` 对应的 `CFD` 时刻，以幅度不低于 `amplitude_threshold` 的电极为种子跨电极成簇并将找到种子的事例记为 `selected`，写入 `reconstruction` 节点的 `reconstruction.h5`。
7. **收集效率与时间分辨统计（`analysis`）**：`stages/analysis` 汇总各扫描点所有已完成作业，用 `current` 节点里有对进入漂移的全部事例按式 (1) 计算收集效率分布（其余事例的个数记为 `left_out`），用 `selected` 事例按式 (2) 计算时间分辨，在各扫描点的 `analysis` 节点（`nodes/analysis/<节点号>/`，不扫描时为 `analysis/`，扫描时为 `points/<点名>/analysis/`）写出单点 `result.json`、`events.h5` 与分布图，并在 `<实验>/analysis/` 下写出多扫描点对比文件 `points.json`、`plots/trend.png`、`plots/trend.pdf`。

全链路涉及的内置常数如下表：

| 常数名 | 取值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `WORLD_HALF_SIDE` | `25000` | $\mu\text{m}$ | `src/raser/core/deposit/simulate_deposits.py`，Geant4 世界立方体默认最小半边长 |
| `PAIR_ENERGY_EV` | `"Si": 3.6`, `"SiC": 7.83`, `"Diamond": 13.1` | $\text{eV}$ | `src/raser/core/deposit/ionization.py`，各材料产生一对电子-空穴对的平均电离能；Si 取 PDG 第 35.8 节表 35.10 的 $3.65\ \text{eV}$ 的近似（S. Navas et al., Phys. Rev. D 110 (2024) 030001, doi:10.1103/PhysRevD.110.030001），4H-SiC 取 $(7.83 \pm 0.02)\ \text{eV}$（A. Gsponer et al., NIM A 1064 (2024) 169412, doi:10.1016/j.nima.2024.169412） |
| `FANO_FACTOR` | `"Si": 0.115`, `"SiC": 0.128`, `"Diamond": 0.382` | 无量纲 | `src/raser/core/deposit/ionization.py`，各材料电离对数涨落的 Fano 因子；Si 取渐近值 0.115（K. Ramanathan, N. Kurinsky, Phys. Rev. D 102 (2020) 063026, doi:10.1103/PhysRevD.102.063026；实测 0.1161 见 B. G. Lowe, NIM A 399 (1997) 354, doi:10.1016/S0168-9002(97)00965-0），4H-SiC 取 0.128（S. K. Chaudhuri, K. J. Zavalla, K. C. Mandal, Appl. Phys. Lett. 102 (2013) 031109, doi:10.1063/1.4776703） |
| `t_bin`, `delta_t` | 1D: `5e-12`, `2e-12`；2D/3D: `50e-12`, `20e-12` | $\text{s}$ | `src/raser/core/current/cal_current.py`，感应电流时间箱宽与单步漂移时间步长 |
| `PART_EDGE` | `1e-3` | 无量纲 | `src/raser/core/readout/job.py`，保存输出波形通道所需的最小电压摆幅占最大通道摆幅比例 |
| `MILLIVOLT` | `1.0e-3` | $\text{V/mV}$ | `src/raser/stages/reconstruction.py`，将 `threshold` 与 `amplitude_threshold` 从 $\text{mV}$ 换算为 $\text{V}$ 的系数 |
| `ELEMENTARY_CHARGE` | `1.602176634e-19` | $\text{C}$ | `src/raser/core/analysis/collection.py`，式 (1) 计算电荷收集效率使用的元电荷 |
| `MINIMUM_EVENTS`, `ROUNDS` | `20`, `6` | 事例, 轮 | `src/raser/core/analysis/resolution.py`，截断高斯时间分辨拟合所需最少样本数与最大窗口收缩迭代轮数 |
| `PICOSECOND` | `1.0e-12` | $\text{s/ps}$ | `src/raser/core/analysis/plots.py`，时间差与时间分辨作图的秒到皮秒换算系数 |

## 用到的环节和组件

### 环节

- [`field`](../stages/field.md)：求解或复用被测器件在目标偏压与辐照注量下的电场、权重场、导电区标志及结电容/未耗尽层参数，存放在 `<project>/field/nodes/<节点号>/`。
- [`deposit`](../stages/deposit.md)：根据所选源与 Geant4 装置模拟粒子在被测器件内的能量沉积步并转化为初始电子-空穴对，写入 `deposit.h5`。
- [`current`](../stages/current.md)：将沉积产生的电子-空穴对放入求解场中漂移、扩散与倍增，算出各读出电极上的时域感应电流与净感应电荷，写入 `current.h5`。
- [`readout`](../stages/readout.md)：把感应电流送入器件等效电路与 SPICE 前端放大器链，求解输出电压波形并叠加电路热噪声，写入 `readout.h5`。
- [`digitizer`](../stages/digitizer.md)：按数字化器模拟带宽、采样率与量化位数把模拟输出波形转换为量化码数字波形，写入 `digitizer.h5`。
- [`trigger`](../stages/trigger.md)：按触发设备判选条件筛选记录事例，将被记录事例的事例号写入 `trigger.h5`。
- [`reconstruction`](../stages/reconstruction.md)：读取 `digitizer.h5` 中被 `trigger` 记录的事例，按 `lsb_V`、`offset_V` 把量化码换回电压（$\text{V}$），扣除前段内的基线，提取脉冲幅度、`ToA`、`ToT`、`CoG`、`area`、`CFD` 与多电极团簇特征，将找到种子的事例记为 `selected`，写入 `reconstruction.h5`。
- [`analysis`](../stages/analysis.md)：汇总各扫描点的已完成作业，拟合电荷收集效率与相对真实沉积时刻的时间分辨，在各扫描点的 `analysis` 节点写出单点结果和分布图，并在 `<实验>/analysis/` 下写出跨点统计和趋势图。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供被测器件的尺寸、材料、掺杂、偏压、温度、辐照模型、雪崩模型与等效电路参数（如 `HPK-Si-PiN.json`、`NJU-PiN.json`）。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：提供放射源与束流（如 `decay/Sr90.json`、`decay/Am241.json`、`beam/proton.json`）、激光（如 `PIL037_top_SiC.json`）及 Geant4 装置（如默认 `device_alone.py`、`pcb_readout_gdml.py`）。
- [前端读出电路组件（`components/readout`）](../components/readout.md)：提供以 `+` 串联的 SPICE 放大器级与终端负载子电路（默认 `SantaCruz+Gali52+Termination50`）。
- [数字化器组件（`components/digitizer`）](../components/digitizer.md)：提供示波器或数字化板的采样和量化设置；示波器的触发条件写在 `config.json` 的 `trigger` 段。
- [触发组件（`components/trigger`）](../components/trigger.md)：提供独立触发设备的触发判选条件定义。

## 跑法与配置

要在同一偏压比较内置网格与自定义网格，在 `signal/config.json` 的 `field` 段写入 `"mesh": [null, "fine"]`。实验视图 `signal/points/` 下的两个点分别叫作 `mesh_None` 和 `mesh_fine`。表中的轴值仍为 `null` 和 `"fine"`。`fine` 指向项目的 `components/mesh/fine.json`。也可以使用绝对路径或相对 `signal/` 的显式路径。文件只能包含 `{"ps": {...}}`，每个键对应 `mesh.1D_mesh.mesh_line` 的一个 `tag`，步长为有限正数（cm）。标签必须完整且无额外键。非一维器件、Gmsh、SDE、`direct_edep` 或其他格式会引发 `ValueError`。完整示例见[场求解环节](../stages/field.md)。

单点省略 `field.mesh` 与写 `null` 都选择内置网格，所有节点号和种子保持一致。场视图和 `field/points.json` 沿用 `voltage_<V>`，自定义网格使用 `mesh_<M[:12]>_voltage_<V>`，其中 `M` 是步长表的规范 JSON 指纹。单点把 `"coarse"` 换成同内容的 `"alias"` 或 `"../components/mesh/coarse.json"` 时，物理场和沉积节点复用。`current` 的 `inputs.settings` 保留引用原串，因此节点号不同，种子相同。列表扫描保留 `field.mesh` 轴的 `null` 或原始字符串，电流及后续随机环节按轴值派生种子。各点共享沉积节点及种子。

直接对被测器件运行 `signal`（快速入门示例，链上每一步的结果和图见[快速入门第 4 节](../getting-started.md#4-链上每一步的结果)）；当前文件夹下没有 `HPK-Si-PiN` 时先把内置模板 `HPK-Si-PiN` 复制成 `./HPK-Si-PiN/`，结果存在 `./HPK-Si-PiN/` 下：

```bash
raser signal HPK-Si-PiN
```

在 `config.json` 的 `deposit.g4setup` 对象里写 `"source": "<源名>"` 切换信号源（例如换为 $\alpha$ 源 `"decay/Am241"`），装置里的 `at` 与 `towards` 沿用；再运行：

```bash
raser signal HPK-Si-PiN
```

在 `config.json` 里把 `field.voltage`、源能量或激光脉冲能量与波长写成列表即可在 `signal` 里展开扫描（例如 `"voltage": [100, 200]`）；当激光相对器件的位置作为扫描轴时，改用 [`tct`](tct.md)：

```bash
raser signal HPK-Si-PiN
```

按 [架构总纲](../architecture.md#project) 的分段格式，实验文件夹 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 按环节分段记录配置。下面只摘和本页有关的段；内置模板 `HPK-Si-PiN` 的 `signal/config.json` 里八段都写全。

```json
{
  "workflow": "signal",
  "device": "HPK-Si-PiN",
  "field": {
    "voltage": 200.0,
    "irradiation_flux": null
  },
  "deposit": {
    "g4setup": "device_alone",
    "events_per_job": 1,
    "fano": true,
    "plots": 100
  },
  "current": {
    "plots": 100
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50",
    "sheet_resistance": null
  },
  "reconstruction": {
    "threshold": 10.0,
    "amplitude_threshold": 10.0,
    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
    "edge": null
  }
}
```

使用者在 `signal` 中能设的配置键如下表（`digitizer`、`trigger` 等各段其余设置见 [仿真链与环节入口（`stages`）](../stages/README.md)）。“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.mesh` | 省略 | 步长用 cm | 可选的一维步长表名称或路径。省略或写 `null` 时使用器件内置网格。 |
| `field.device.srh_lifetime.tau_n`、`field.device.srh_lifetime.tau_p` | 省略时沿用器件设置 | s | 硅器件可分别固定或扫描电子和空穴的 SRH 寿命。两个列表给出全部组合，详见[场求解](../stages/field.md)。 |
| `field.voltage` | `200.0`（写 `null` 时取器件文件里的偏压） | $\text{V}$ | 被测器件反向偏置电压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 被测器件辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `deposit.g4setup` | `"device_alone"` | 无 | Geant4 装置组件名称或路径；装置的 `source` 块写明它用的源 |
| `deposit.g4setup.source` | 不写（取 `device_alone` 的 `"decay/Sr90"`） | 无 | 整套换源：放射源或束流组件名称或路径；装置里的 `at` 与 `towards` 沿用 |
| `deposit.events_per_job` | `1`（做统计分析时按 [stages/analysis.md](../stages/analysis.md#运行) 调大，如 `50`） | 事例 | 每作业需记录的有效沉积事例数（与 `deposit.generated_per_job` 互斥） |
| `deposit.generated_per_job` | `null`（不用） | 事例 | 每作业由源生成的总事例数（与 `deposit.events_per_job` 互斥） |
| `deposit.generated_limit` | `10000000` | 事例 | 为录满 `events_per_job` 允许生成的最大源事例数上限 |
| `deposit.edep_min` | `null`（不设下限） | $\text{MeV}$ | 记录事例在器件内总沉积能量下限 |
| `deposit.edep_max` | `null`（不设上限） | $\text{MeV}$ | 记录事例在器件内总沉积能量上限 |
| `deposit.fano` | `true` | 无 | 电离对数转化是否开启 Fano 涨落抽样 |
| `deposit.plots` | `100` | 事例 | 每作业画 Geant4 几何与径迹图的前若干个记录事例数 |
| `current.plots` | `100` | 事例 | 每作业画载流子漂移路径图与电流图的前若干个记录事例数 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `+` 连接的前端放大器与终端负载组件链 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖含 `resistive_layer` 器件的阻性层方阻 |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 提取 `ToA`、`ToT`、`CoG`、`area` 及邻近电极入簇的过阈阈值 |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的脉冲幅度阈值；在 `trigger` 记录的事例里找到种子的记为 `selected`（事例记不记录由 `trigger` 按触发条件决定） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例列表，每项须位于 `(0, 1)` 开区间内 |
| `reconstruction.edge` | `null`（沿用 `readout` 写出的 `pulse_edge`） | 无 | 阈值作用的脉冲边沿方向，可选 `"rising"` 或 `"falling"` |

其余参数（Geant4 世界默认半边长 `WORLD_HALF_SIDE = 25000 um`、材料平均电离能 `PAIR_ENERGY_EV` 与 Fano 因子 `FANO_FACTOR`、漂移时间窗与时间步长档位 `t_bin`/`delta_t`、热扩散开关 `diffusion = True`、`ngspice` 频域噪声起始频率 `1e3 Hz` 与前端温度 `27 °C`、保存波形通道最小摆幅比 `PART_EDGE = 1e-3`、截断高斯拟合初窗 `median ± 8 * MAD`、最少样本数 `MINIMUM_EVENTS = 20` 与最大迭代轮数 `ROUNDS = 6`）全部写死在代码里。

## 输出

实验结果位于 `<project>/signal/`。`points.json` 记录各点使用的节点号。程序按输入指纹复用 `nodes/<环节>/<节点号>/` 里的结果，每个节点都有 `node.json`。详见[结果目录](../architecture.md#结果)。

以 `./HPK-Si-PiN/signal/` 为例，不扫描时，`trigger/plots/trigger_amplitude.png` 是单作业的触发图，`analysis/result.json` 保存统计结果。`field/` 指向 `<project>/field/nodes/<节点号>/` 中的共享场。

同一点有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。扫描时，程序在 `points/<点名>/` 下分别展示各环节和该点的 `analysis/`。多个点的汇总表位于 `analysis/points.json`，趋势图位于 `analysis/plots/`。

### 数据文件

| 路径 | 写出环节 | 内容与主要字段 | 单位 |
| --- | --- | --- | --- |
| `nodes/deposit/<节点号>/deposit.h5` | [`deposit`](../stages/deposit.md) | 沉积步数据：属性 `generated_events`、`recorded_events`、直接发射时的 `generated_fraction`（束流、toy MIP 与无锥源为 `1.0`，带 `par_cone` 的核素源为 $(1 - \cos(\texttt{par\_cone})) / 2$）或准直源重放时的 `emission_probability`（按完整出射块出射衰变总数除以完整衰变总数，见 [`core/deposit`](../core/deposit.md) 式 (24)）、`edep_min`/`edep_max`；数据集 `event`、`count`、`detector`、`x`/`y`/`z`、`t`、`e`、`pairs` | 坐标 $\mu\text{m}$，时间 $\text{s}$，能量 $\text{MeV}$，`pairs` 为对 |
| `nodes/current/<节点号>/current.h5` | [`current`](../stages/current.md) | 感应电流与净电荷：属性 `electrodes`、`dt`；数据集 `event`、`t0`、`count`、`pairs`、`sensitive_pairs`、`carriers_without_field`、`charge`、`stored`、`index`、`current` | `dt`、`t0` 为 $\text{s}$，`charge` 为 $\text{C}$，`current` 为 $\text{A}$ |
| `nodes/readout/<节点号>/readout.h5` | [`readout`](../stages/readout.md) | 前端读出电压波形：属性 `electrodes`、`dt`、`pulse_edge`、`pre_window`、`device_circuit`；数据集 `event`、`t0`、`count`、`stored`、`index`、`voltage` | `dt`、`pre_window`、`t0` 为 $\text{s}$，`voltage` 为 $\text{V}$ |
| `nodes/digitizer/<节点号>/digitizer.h5` | [`digitizer`](../stages/digitizer.md) | 数字化量化码波形：属性 `electrodes`、`sampling_period`、`lsb_V`、`offset_V`、`bits`、`pulse_edge`、`pre_window`、`device`；数据集 `event`、`t0`、`count`、`stored`、`index`、`clipped`、`code`（`int16`） | `sampling_period`、`pre_window`、`t0` 为 $\text{s}$，`lsb_V`、`offset_V` 为 $\text{V}$，`bits` 为位，`code` 无量纲 |
| `nodes/trigger/<节点号>/trigger.h5` | [`trigger`](../stages/trigger.md) | 触发记录事例：数据集 `event`（`int64`，被记录事例的事例号） | 无量纲 |
| `nodes/reconstruction/<节点号>/reconstruction.h5` | [`reconstruction`](../stages/reconstruction.md) | 重建事件特征表：属性 `electrodes`、`threshold`、`amplitude_threshold`、`fractions`、`edge`；数据集 `event`、`selected`、`cluster_size`、`cluster_center`、`traced`、`baseline`、`noise`、`amplitude`、`above`、`ToA`、`ToT`、`CoG`、`area`、`CFD` | 电压与阈值 $\text{V}$，时间 $\text{s}$，面积 $\text{V}\cdot\text{s}$ |
| `nodes/analysis/<节点号>/result.json`（不扫描时为 `analysis/result.json`，扫描时为 `points/<点名>/analysis/result.json`） | [`analysis`](../stages/analysis.md) | 单扫描点汇总：含 `reconstruction` 设置、`collection`（`events`、`mean`、`mean_error`、`spread`）和 `timing`（`events`、`selected`、`polarity` 及 `ToA`、`CoG`、`CFD*` 的 `mean`、`sigma`、`sigma_error`、`sigma68`、`window`） | 阈值 $\text{mV}$，效率无量纲，时间与分辨 $\text{s}$ |
| `nodes/analysis/<节点号>/events.h5`（不扫描时为 `analysis/events.h5`，扫描时为 `points/<点名>/analysis/events.h5`） | [`analysis`](../stages/analysis.md) | 单扫描点全部 `selected` 事例的一维数据集：`job`、`event`、`ToA`、`ToT`、`amplitude`、`baseline`、`noise`、`truth`、`CoG`、`CFD<percent>` | 电压 $\text{V}$，时间 $\text{s}$ |
| `analysis/points.json` | [`analysis`](../stages/analysis.md) | 多扫描点（已完成点数 $> 1$）对比表：每点一行，含 `"point"`、扫描键值、`"events"`（收集效率样本的事例数）、`"left_out"`、`"efficiency"`、`"efficiency_error"`、`"selected"` 及各定时通道的 `"sigma68"`、`"sigma"`、`"sigma_error"` | 效率无量纲，时间分辨 $\text{s}$ |

### 图像文件

| 路径 | 写出环节 | 内容 | 坐标与物理量单位 |
| --- | --- | --- | --- |
| `nodes/deposit/<节点号>/plots/g4_geometry.png` | [`deposit`](../stages/deposit.md) | `deposit.plots > 0` 且使用 Geant4 源时离屏绘出的装置几何与前 `deposit.plots` 个记录事例径迹图 | 空间尺寸 $\mu\text{m}$ |
| `nodes/current/<节点号>/plots/drift_path_<event>.png`, `.pdf` | [`current`](../stages/current.md) | 前 `current.plots` 个记录事例的三维器件边界与载流子漂移轨迹图（上）及 $x$-$z$ 平面投影图（下） | 空间轴 $\mu\text{m}$ |
| `nodes/current/<节点号>/plots/current_<event>.png`, `.pdf`（多个读出电极时为 `current_<event>_electrode_<k>`） | [`current`](../stages/current.md) | 前 `current.plots` 个记录事例中非零电流电极 $k$ 的 `electrons`、`holes`、`total`（及雪崩增益）感应电流波形 | 横轴 `Time [ns]`，纵轴 `Current [μA]` |
| `nodes/current/<节点号>/plots/charge_per_electrode_<event>.png`, `.pdf` | [`current`](../stages/current.md) | 条形（`strip`）或像素（`pixel`）器件在前 `current.plots` 个记录事例中各电极收集到的电荷分布 | 电极编号（无量纲），电荷 `Charge [fC]` |
| `nodes/analysis/<节点号>/plots/efficiency.png`、`.pdf`（不扫描时为 `analysis/plots/efficiency.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/efficiency.png`、`.pdf`） | [`analysis`](../stages/analysis.md) | 扫描点 `current` 节点里有对进入漂移的全部事例（收集效率样本事例数 $\ge 2$）的电荷收集效率 `60` 箱直方图，黑色虚线标出均值；没有对进入漂移、记在 `left_out` 的事例不在图中；图例写事例数 `<N> events` 与均值 `mean <均值>` | 横轴 `Charge collection efficiency`（无量纲），纵轴 `Events` |
| `nodes/analysis/<节点号>/plots/amplitude.png`、`.pdf`（不扫描时为 `analysis/plots/amplitude.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/amplitude.png`、`.pdf`） | [`analysis`](../stages/analysis.md) | 扫描点全部 `selected` 事例基线以上脉冲幅度的 `60` 箱直方图，黑色虚线标出 `amplitude_threshold`；图例写 `<n> of <N> events` 与 `threshold <阈值> mV` | 横轴 `Amplitude [mV]`，纵轴 `Events` |
| `nodes/analysis/<节点号>/plots/time_difference.png`、`.pdf`（不扫描时为 `analysis/plots/time_difference.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/time_difference.png`、`.pdf`） | [`analysis`](../stages/analysis.md) | `3 × 4` 子图展示 `ToA`、`CoG` 与各 `CFD*` 通道的 `time - truth` 分布（`mean ± 8 * sigma` 内 `64` 箱）、末轮拟合窗口阴影与黑色截断高斯拟合曲线；每幅小标题写通道名，左上角写 `sigma68`、`sigma` 与窗内事例数 | 横轴 `<通道> - truth [ps]`，纵轴 `Events` |
| `nodes/analysis/<节点号>/plots/resolution_of_fraction.png`、`.pdf`（不扫描时为 `analysis/plots/resolution_of_fraction.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/resolution_of_fraction.png`、`.pdf`） | [`analysis`](../stages/analysis.md) | 各 `CFD*` 通道的时间分辨 `sigma`（黑色实心圆，带误差棒）与 `sigma68`（黑色空心方块）随恒比分数变化的曲线 | 横轴 `CFD fraction`（无量纲），纵轴 `Time resolution [ps]` |
| `analysis/plots/trend.png`、`.pdf` | [`analysis`](../stages/analysis.md) | 单一数值扫描轴下多扫描点的电荷收集效率（左）与各 `CFD*` 通道时间分辨 `sigma`（右）随扫描变量的变化曲线，右幅每个 `CFD*` 通道一条线 | 横轴为扫描变量名，左纵轴 `Charge collection efficiency`（无量纲），右纵轴 `Time resolution [ps]` |
