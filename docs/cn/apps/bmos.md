# 在线束流监测系统（`apps/bmos`）

`bmos`（Beam Monitor Online System，在线束流监测系统，`raser_app` 包）是 [`signal`](../bench/signal.md) 换用多粒子束团源 `bunch`（每个事例代表一个束团，同时发射 `3` 个 `80 MeV` 质子）并在示例里只为首个事例绘样图（`deposit.plots = 1`、`current.plots = 1`、`digitizer.plots = 1`）的一份配置。它以束流路径上的监测器件为主体，读取 [探测器组件（`components/device`）](../components/device.md)、[能量沉积组件（`components/deposit`）](../components/deposit.md)、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md) 和 [触发组件（`components/trigger`）](../components/trigger.md)，依次走完 [`field`](../stages/field.md)、[`deposit`](../stages/deposit.md)、[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md) 和 [`analysis`](../stages/analysis.md) 八个环节，输出束团在监测器件上产生的叠加电流脉冲、读出电压波形、电荷收集效率与时间分辨。

## 装置与通用范式

### 通用做法与物理定义

学术界在质子或重离子加速器束流线上做在线束流监测（Beam Monitor Online System）时，将耐辐照宽禁带半导体探测器（如 4H-SiC PiN 二极管 `NJU-PiN`）直接放置在束流路径上，逐束团（bunch）测量束团内多个带电粒子同时穿过探测器时叠加产生的瞬态感应电流脉冲与总收集电荷，从而在线监测每个束团的流强（粒子数）、到达时刻与脉冲幅度分布。

在 RASER 中，单个束团作为单个 Geant4 事例模拟。设一个束团同时发射 $M$ 个粒子，第 $m$ 个粒子及其次级产物在器件内留下的沉积步集合为 $\mathcal{S}_m$，第 $k$ 个沉积步转化的初始电子-空穴对数为 $N_{\text{pairs}, k}$，则单个束团在器件内产生的总初始电子-空穴对数 $N_{\text{bunch}}$ 与进入漂移区事例的束团电荷收集效率 $\eta$ 为：

$$N_{\text{bunch}} = \sum_{m=1}^{M}\sum_{k \in \mathcal{S}_m} N_{\text{pairs}, k}, \qquad \eta = \frac{\left|\sum_{j} Q_{j}\right|}{N_{\text{pairs}}\,e_0} \tag{1}$$

其中：

- $M$：单个束团（单个事例）同时发射的初级粒子数，个（默认 `bunch.json` 中 $M = 3$）；
- $N_{\text{pairs}, k}$：第 $k$ 个沉积步由沉积能量 $E_k$（$\text{MeV}$）除以平均电离能 $\varepsilon_{\text{pair}}\times 10^{-6}$ 并经 Fano 抽样得到的电子-空穴对数，对；
- $N_{\text{bunch}}$：单束团在器件内产生的总初始电子-空穴对数（写入 `current.h5` 的 `pairs` 数据集，含生在导电区的对，不作效率分母），对；
- $N_{\text{pairs}}$：该束团进入漂移区的电子-空穴对数（倍增前，由 `current.h5` 的 `sensitive_pairs` 数据集给出，含生在非导电区但因场强过低未移动的对；缺这一列或为 `NaN`、负数时报错），对；
- $Q_j$：第 $j$ 个读出电极在该束团全部载流子漂移过程中感应的带符号净电荷，$\text{C}$；
- $e_0$：元电荷，代码中常数 `ELEMENTARY_CHARGE` 取 $1.602176634\times 10^{-19}\ \text{C}$；
- $\eta$：单束团电荷收集效率（无量纲；存在雪崩倍增时 $\eta > 1$）。

式 (1) 由 [`core/deposit/ionization.py`](../core/deposit.md) 的 `ionized_pairs` 算出各沉积步电子-空穴对数，并由 [`core/analysis/collection.py`](../core/analysis.md) 的 `collection_efficiency`（经 `event_collection`）仅对有载流子进入漂移区的事例（`sensitive_pairs > 0`）以 `sensitive_pairs` 为分母计算收集效率；无载流子进入漂移区的事例（`sensitive_pairs <= 0`）不计入效率分布（在 [`analysis`](../stages/analysis.md) 中计入 `left_out`）。束团到达时间差 $\Delta t = t_{\text{reco}} - t_{\text{truth}}$ 及截断高斯时间分辨拟合与 [`signal`](../bench/signal.md#通用做法与物理定义) 的式 (2) 完全一致。用碳化硅半导体探测器进行带电粒子束流监测的综述见文献 [1]（M. De Napoli, “SiC detectors: A review on the use of silicon carbide as radiation detection material”, *Front. Phys.* 10 (2022) 898833, doi:10.3389/fphy.2022.898833）。

### 束团源 `bunch` 与装置几何

`bmos` 的示例使用 `device_alone` Geant4 装置（`raser/components/g4setup/device_alone.py`）和专属束团源 `bunch`（`src/raser_app/bmos/components/source/bunch.json`，均见[能量沉积组件（`components/deposit`）](../components/deposit.md)）：

- **Geant4 装置（`device_alone`）**：世界立方体材料为真空 `"G4_Galactic"`，以 `along_beam` 一列的中点为中心，半边长不小于 `WORLD_HALF_SIDE = 25000` $\mu\text{m}$；世界坐标原点 $(0, 0, 0)\ \mu\text{m}$ 在源上（带准直孔时在准直孔出口面中心；准直孔功能规划中，现行代码尚未实现），$z$ 轴沿束流指向下游。装置通过 `"along_beam": ["source", {"gap": 17000}, {"slot": "Device"}]`（`"materials": {}`、`"objects": {}`）在源下游 $17\ \text{mm}$ 处放置监测器件逻辑体 `"Device"`，前表面中心位于 $(0, 0, 17000)\ \mu\text{m}$、有源层占据 $x \in [-l_x/2, l_x/2]$、$y \in [-l_y/2, l_y/2]$、$z \in [17000, 17000 + l_z]\ \mu\text{m}$（器件如含灵敏层以外的各层则紧接在其下游），器件内最大步长 `maxstep = 2` $\mu\text{m}$；源基准发射起点 `par_in = [0, 0, 0]` $\mu\text{m}$，瞄准器件前表面中心 `par_out = [0, 0, 17000]` $\mu\text{m}$。
- **束团源（`bunch.json`）**：源类型 `"kind": "beam"`，粒子种类 `"par_type": "proton"`（质子），单粒子动能 `"par_energy": 80` $\text{MeV}$，横向方向随机偏移半宽 `par_randx = 0`、`par_randy = 0` $\mu\text{m}$。`"particles"` 列表包含 `3` 个同时发射的质子项，相对于基准发射起点 `par_in = [0, 0, 0]` $\mu\text{m}$ 和瞄准点 `par_out = [0, 0, 17000]` $\mu\text{m}$ 的平移向量 `"offset"` 依次为：
  - 质子 1：`offset = [-1, 1, 0]` $\mu\text{m}$（从 `[-1, 1, 0]` $\mu\text{m}$ 沿 $+z$ 射向器件前表面 `[-1, 1, 17000]` $\mu\text{m}$）；
  - 质子 2：`offset = [0, 1, 0]` $\mu\text{m}$（从 `[0, 1, 0]` $\mu\text{m}$ 沿 $+z$ 射向器件前表面 `[0, 1, 17000]` $\mu\text{m}$）；
  - 质子 3：`offset = [1, 1, 0]` $\mu\text{m}$（从 `[1, 1, 0]` $\mu\text{m}$ 沿 $+z$ 射向器件前表面 `[1, 1, 17000]` $\mu\text{m}$）。

  三个 $80\ \text{MeV}$ 质子在 $y = +1\ \mu\text{m}$ 平面内沿 $x$ 方向以 $1\ \mu\text{m}$ 间距并排同时射入器件。

局限：`bunch.json` 中同一束团的 `3` 个质子在完全相同的初始时刻（`0.0 s`）沿平行方向发射，不含真实加速器束团的纵向时间宽度（bunch length）与横向束斑高斯角散；`current` 环节将同一束团内 `3` 个质子产生的载流子团簇在静态外加电场中各自独立漂移并线性叠加感应电流，不计高密度径迹之间的等离子体与空间电荷互屏蔽效应。

### 代码执行步骤与内置常数

`bmos` 在 `src/raser_app/bmos/` 中定义，直接复用八环节链的执行流程，内置模板 `bmos` 的 `config.json` 里 `deposit.g4setup` 写 `{"name": "device_alone", "source": "bunch"}`（装置仍是 `device_alone`，源换成 `bunch`，装置里的 `at` 与 `towards` 沿用）、`deposit.events_per_job` 写 `200`（满足时间分辨统计样本下限 `MINIMUM_EVENTS = 20`）、`deposit.plots`、`current.plots` 与 `digitizer.plots` 写 `1`（各环节为首个记录束团绘样图，避免 `200` 张逐事例图刷屏），并挂载 `src/raser_app/bmos/components/` 组件路径：

1. **共享场检查与求解（`field`）**：复用监测器件在目标偏压 `field.voltage`（$\text{V}$）与辐照注量 `field.irradiation_flux`（$\text{cm}^{-2}$，$1\ \text{MeV}$ 中子等效注量）下的场节点；找不到场时，所需的场在作业开始前补算，存进器件 project 的 `field/`。
2. **单束团多粒子 Geant4 沉积（`deposit`）**：`GeneralPrimaryGeneratorAction` 在每个 Geant4 事例中循环遍历 `bunch.json` 的 `particles` 列表，对每个粒子调用 `beam.GeneratePrimaryVertex(event)`（`beam` 取自 `shot["guns"]`），同时发射 `3` 个 `80 MeV` 质子；汇总整个束团在 `"Device"` 内的全部沉积步，当束团总沉积能量满足能量窗时记为 `1` 个有效束团事例，直至录满 `deposit.events_per_job`（示例里为 `200`）个束团并写入 `deposit` 节点的 `deposit.h5`（示例里 `deposit.plots = 1`，画出几何与首个记录束团的径迹）。
3. **漂移、读出、数字化、触发、重建与统计（`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`）**：将同一束团的全部电子-空穴对团簇在求解场中漂移并累加为单条束团感应电流写入 `current` 节点的 `current.h5`（示例里 `current.plots = 1`，只画首个记录束团的漂移路径与电流图）；随后经 [`readout`](../stages/readout.md) 写出模拟电压波形 `readout.h5`，经 [`digitizer`](../stages/digitizer.md) 按采样率与量化位数把波形量化为码写入 `digitizer.h5`（示例里 `digitizer.plots = 1`，只画首个记录束团的采样样点图），经 [`trigger`](../stages/trigger.md) 按触发条件挑出被记录事例写入 `trigger.h5`（含事例号数据集 `event`，`int64`）；[`reconstruction`](../stages/reconstruction.md) 读 `digitizer.h5` 里被 `trigger` 记录的事例，按 `lsb_V`、`offset_V` 把量化码换回电压（$\text{V}$，采样时刻为 `t0 + k·sampling_period`），提取脉冲特征并将找到团簇种子的事例记为 `selected` 写入 `reconstruction.h5`；最后 [`analysis`](../stages/analysis.md) 仅对 `current` 节点中有载流子进入漂移区的事例（`sensitive_pairs > 0`）按 `sensitive_pairs` 计算电荷收集效率（无载流子进入漂移区的事例不计入效率分布）、用 `selected` 事例算时间分辨，步骤及内置常数（`WORLD_HALF_SIDE = 25000 um`、`t_bin`/`delta_t`、`PART_EDGE = 1e-3`、`ELEMENTARY_CHARGE = 1.602176634e-19 C`、`MINIMUM_EVENTS = 20`、`ROUNDS = 6`）与 [`signal`](../bench/signal.md#代码执行步骤与内置常数) 完全相同。

## 用到的环节和组件

### 环节

- [`field`](../stages/field.md)、[`deposit`](../stages/deposit.md)、[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md)、[`analysis`](../stages/analysis.md)：与 [`signal`](../bench/signal.md#用到的环节和组件) 完全相同，其中 [`deposit`](../stages/deposit.md) 每事例同时输运一个束团内的 `3` 个 `80 MeV` 质子、示例里只为第 1 个记录束团画图（`deposit.plots = 1`），[`current`](../stages/current.md) 与 [`digitizer`](../stages/digitizer.md) 示例里同样只画第 1 个记录束团的样图（`current.plots = 1`、`digitizer.plots = 1`）。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供在线束流监测器件定义（如 4H-SiC PiN 器件 `NJU-PiN.json`，尺寸 $5000 \times 5000 \times 100\ \mu\text{m}$，默认偏压 `-500.0 V`）。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：提供默认多粒子束团源 `bunch.json`（`src/raser_app/bmos/components/source/bunch.json`）及默认 Geant4 装置 `device_alone.py`（`raser/components/g4setup/device_alone.py`）。
- [前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md)、[触发组件（`components/trigger`）](../components/trigger.md)：提供 SPICE 前端放大器链（默认 `SantaCruz+Gali52+Termination50`）、数字化采样量化与触发阈值定义。

## 跑法与配置

运行 `bmos` 应用，或在 `config.json` 中修改和扫描偏压、器件与束流参数（器件写在 `config.json` 中，可作扫描轴；命令行用法见[架构总纲](../architecture.md#实验是-python-类)与[命令行接口](../cli.md#命令)）：

```bash
raser bmos
```

按 [架构总纲](../architecture.md#project) 的分段格式，实验文件夹 `./bmos/config.json` 的配置结构如下。下面只摘和本页有关的段；内置模板 `bmos` 的 `config.json` 里八段都写全。

```json
{
  "workflow": "bmos",
  "device": "NJU-PiN",
  "field": {
    "voltage": -500.0,
    "irradiation_flux": null
  },
  "deposit": {
    "g4setup": {"name": "device_alone", "source": "bunch"},
    "events_per_job": 200,
    "fano": true,
    "plots": 1
  },
  "current": {
    "plots": 1
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50",
    "sheet_resistance": null
  },
  "digitizer": {
    "device": "MXR608A",
    "sampling_rate_GSps": 16,
    "full_scale_V": null,
    "offset_V": null,
    "plots": 1
  },
  "reconstruction": {
    "threshold": 10.0,
    "amplitude_threshold": 10.0,
    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
    "edge": null
  }
}
```

使用者在 `bmos` 中能设的配置键如下表（各环节设置的详细说明见[仿真链与环节入口（`stages`）](../stages/README.md#设置)）。“示例里的值”是 内置模板 `bmos` 的 `config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”：

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `-500.0`（写 `null` 时取器件文件里的偏压） | $\text{V}$ | 监测器件反向偏置电压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 监测器件辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `deposit.g4setup` | `"device_alone"` | 无 | Geant4 装置组件名称或路径 |
| `deposit.g4setup.source` | `"bunch"` | 无 | 信号源组件名称或路径；整套换掉 `device_alone` 里写的 `decay/Sr90`，装置里的 `at` 与 `towards` 沿用 |
| `deposit.events_per_job` | `200` | 事例（束团） | 每作业需记录的有效沉积束团数（与 `deposit.generated_per_job` 互斥） |
| `deposit.generated_per_job` | `null`（不用） | 事例（束团） | 每作业由源生成的总束团数（与 `deposit.events_per_job` 互斥） |
| `deposit.generated_limit` | `10000000` | 事例（束团） | 为录满 `deposit.events_per_job` 允许生成的最大束团数上限 |
| `deposit.edep_min` | `null`（不设下限） | $\text{MeV}$ | 记录束团在器件内总沉积能量下限 |
| `deposit.edep_max` | `null`（不设上限） | $\text{MeV}$ | 记录束团在器件内总沉积能量上限 |
| `deposit.fano` | `true` | 无 | 电离对数转化是否开启 Fano 涨落抽样 |
| `deposit.plots` | `1` | 事例（束团） | 每作业画 Geant4 几何与径迹图的前若干个记录束团数 |
| `current.plots` | `1` | 事例（束团） | 每作业画载流子漂移路径图与电流图的前若干个记录束团数 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `+` 连接的前端放大器与终端负载组件链 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖含 `resistive_layer` 器件的阻性层方阻 |
| `digitizer.device` | `"MXR608A"` | 无 | 选用的数字化器组件名（见[`stages/digitizer`](../stages/digitizer.md)） |
| `digitizer.sampling_rate_GSps` | `16` | $\text{GS/s}$ | 采样率 |
| `digitizer.full_scale_V` | `null`（由波形自动定量程） | $\text{V}$ | 满量程电压 |
| `digitizer.offset_V` | `null`（由波形自动定量程） | $\text{V}$ | 量程中心电压 |
| `digitizer.plots` | `1` | 事例（束团） | 每作业画 `samples_<事例号>` 样点图的前若干个记录束团数 |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 提取 `ToA`、`ToT`、`CoG`、`area` 及邻近电极入簇的过阈阈值 |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的幅度阈值；在被 `trigger` 记录的事例里找到种子的记为 `selected`（事例记不记录由 `trigger` 决定） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例列表，每项须位于 `(0, 1)` 开区间内 |
| `reconstruction.edge` | `null`（沿用 `readout` 写出的 `pulse_edge`） | 无 | 阈值作用的脉冲边沿方向，可选 `"rising"` 或 `"falling"` |

其余参数（Geant4 世界默认半边长 `25000 um`、材料平均电离能与 Fano 因子、漂移时间窗与时间步长档位、热扩散开关 `diffusion = True`、`ngspice` 噪声分析频率范围与前端温度 `27 °C`、截断高斯拟合最少样本数 `20` 与最大迭代轮数 `6`）全部写死在代码里。

## 输出

实验结果位于 `./bmos/`。`points.json` 记录各点使用的节点号。程序按输入指纹复用 `nodes/<环节>/<节点号>/` 里的结果，每个节点都有 `node.json`。详见[结果目录](../architecture.md#结果)。

默认命令生成的触发图位于 `./bmos/trigger/plots/trigger_amplitude.png`。运行两个作业时，两个文件分别位于 `trigger/0/plots/` 和 `trigger/1/plots/`。`field/` 指向 `./<器件>/field/nodes/<节点号>/` 中的监测器件场。

扫描时，程序在 `points/<点名>/` 下分别展示各环节和该点的 `analysis/`。多个点的汇总表位于 `analysis/points.json`，趋势图位于 `analysis/plots/`。

每个作业各环节节点内写出的数据文件为 `deposit.h5`、`current.h5`、`readout.h5`、`digitizer.h5`（量化码，格式见[`stages/digitizer`](../stages/digitizer.md)）、`trigger.h5`（被记录事例的事例号数据集 `event`，`int64`，见[`stages/trigger`](../stages/trigger.md)）和 `reconstruction.h5`；各环节自己的图放在这一环节的节点里（如 `deposit.plots > 0` 时的 `nodes/deposit/<节点号>/plots/g4_geometry.png`，`current.plots > 0` 时 `nodes/current/<节点号>/plots/` 下的 `drift_path_<事例号>`、`current_<事例号>`，以及 `digitizer.plots > 0` 时 `nodes/digitizer/<节点号>/plots/` 下的 `samples_<事例号>`，各有 `.png`、`.pdf`）。每个扫描点的 [`analysis`](../stages/analysis.md) 节点（经 `points/<点名>/analysis/` 查看）内写出单点统计结果（`result.json`、`events.h5`）与单点图（`efficiency`、`amplitude`、`time_difference`、`resolution_of_fraction`，各有 `.png`、`.pdf`），跨点统计表 `points.json` 与趋势图 `plots/trend.png`、`plots/trend.pdf` 写在 `./bmos/analysis/`。各文件的字段与单位同 [`signal`](../bench/signal.md#输出)，其中每个记录事例对应一个束团。
