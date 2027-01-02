# 时间分辨测试（`bench/timeres`）

`timeres`（Time Resolution，时间分辨测试，`raser_bench` 包）继承 `raser` 实验基类，给出被测器件与参考器件的时间差分布，以及两块器件各自相对真实沉积时刻的时间差分布。当前有固定的 `ref`、`dut` 两个槽位。参考器件为 `HPK-Si-LGAD`，被测器件由命令行指定。在默认的 `time_resolution` Geant4 装置里，`decay/Sr90` 放射源发出的 β 粒子先后穿过参考器件和被测器件。见[架构总纲](../architecture.md#实验是-python-类)。

**器件列表（设计，当前未实现）。** 列表有几块器件，装置就按各自的器件文件建成几块实体。β 粒子要依次穿过列表里的全部器件才能触发，所以列表不宜太长。三块器件时可以从三对时间差解出各自的时间分辨。见[三块器件](#三块器件设计当前未实现)。

`timeres` 读取 [探测器组件（`components/device`）](../components/device.md)、[能量沉积组件（`components/deposit`）](../components/deposit.md)、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md) 和 [触发组件（`components/trigger`）](../components/trigger.md)，依次走完 [`field`](../stages/field.md)、[`deposit`](../stages/deposit.md)、[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md) 和 [`analysis`](../stages/analysis.md) 八个环节。除两块器件共用的 [`deposit`](../stages/deposit.md) 外，两块器件各自走一遍 `field`、`current`、`readout`、`digitizer`、`reconstruction`；示例里 `trigger` 也是每块器件各走一遍，按自己的边沿触发，独立触发设备时两块器件合用一个 `trigger` 片（见[执行步骤](#执行步骤与内置常数)第 4 步）。示例每作业记录 `10000` 个有效事例、启用 `readout.small_signal` 并关闭逐事例绘图（`deposit.plots = 0`、`current.plots = 0`），给出被测器件在过阈定时（`ToA`）、时间重心（`CoG`）与各恒比定时分数（`CFD`）下的时间分辨。

## 装置与通用范式

### 通用做法与物理模型

实验室用 $^{90}\text{Sr}$ $\beta$ 放射源测量快速半导体探测器（如 LGAD、4H-SiC PiN 或 SiC LGAD）的时间分辨时，将被测器件（Device Under Test，DUT）与参考探测器沿粒子入射轴上下对齐，安装在中心开有准直圆孔的上下两块读出 PCB 板上，对同时穿透两块器件的 $\beta$ 电子做双器件符合触发，逐事例测量两块器件脉冲到达时刻之差。

`timeres` 对每个通过双器件符合的事例、每个定时通道（`ToA`、`CoG`、`CFD10`–`CFD90`），给出三个时间差：

$$\Delta t = t_{\text{DUT}} - t_{\text{ref}}, \qquad \Delta t_{\text{DUT}} = t_{\text{DUT}} - t_{\text{truth,DUT}}, \qquad \Delta t_{\text{ref}} = t_{\text{ref}} - t_{\text{truth,ref}} \tag{1}$$

第一个是实验里能测到的量，后两个是仿真才有的、各自相对真实沉积时刻的量。

数字化器写出的每个窗，按 `deposit` 的击中真值分成两类：**S**（signal，该槽位在这个事例有正能量沉积，不论沉积能量是否在该槽位的能量范围内）和 **B**（background，该槽位在这个事例没有击中）；这是对写出的窗的分类，而 **B** 的事例率由噪声谱直接给出，与事例是否生成、是否击中无关（见[噪声假 hit](../core/analysis.md#噪声假-hit)）。有击中而没有载流子进入漂移区时，窗里只有噪声，仍是 S；`digitizer` 的 `noise_only` 只表示窗里的电极波形全是噪声。S/B 与是否过阈无关；是否被触发记录、是否被选中另计，`positions.<槽位>.timing.windows` 以全部数字化窗为分母给出 S/B × 选中/未选中四格的窗数和其中触发了的窗数。对式 (1) 的 $\Delta t = t_{\text{DUT}} - t_{\text{ref}}$，在全部槽位都被选中的事例上，同时给出“全部槽位都是 S”（S）、“至少一个槽位是 B”（B）与“全部”（S + B）三套核心宽度、`sigma68` 和拟合误差；相对真实沉积时刻的 $\Delta t_{\text{DUT}}$ 与 $\Delta t_{\text{ref}}$ 只对 S 有定义（B 的 `truth` 为 `NaN`），只用选中的 S。实测里分不开 S 和 B，仿真里能分开，对比三套宽度就能看出假触发对实测宽度的影响。

三个分布分别用同一种截断高斯迭代拟合（[`core/analysis/resolution.py`](../core/analysis.md) 的 `core_width` 与 `truncated_gaussian`）求核心宽度，在迭代收缩窗口 $[a, b]$ 内最小化负对数似然：

$$\mathcal{L}(\tilde{\mu}, \ln\tilde{\sigma}) = \frac{1}{2}\sum_{i=1}^{n}\left(\frac{\tilde{x}_i - \tilde{\mu}}{\tilde{\sigma}}\right)^{2} + n\ln\tilde{\sigma} + n\ln\!\left[\frac{1}{2}\operatorname{erf}\!\left(\frac{\tilde{b} - \tilde{\mu}}{\sqrt{2}\,\tilde{\sigma}}\right) - \frac{1}{2}\operatorname{erf}\!\left(\frac{\tilde{a} - \tilde{\mu}}{\sqrt{2}\,\tilde{\sigma}}\right)\right] \tag{2}$$

其中：

- $t_{\text{DUT}}$、$t_{\text{ref}}$：同一符合事例中被测器件与参考器件在某一定时通道的重建定时时刻，$\text{s}$；
- $t_{\text{truth,DUT}}$、$t_{\text{truth,ref}}$：该事例在被测器件、参考器件内最早能量沉积步的真实全局时刻，$\text{s}$；
- $\Delta t$、$\Delta t_{\text{DUT}}$、$\Delta t_{\text{ref}}$：上面三个时间差，$\text{s}$；
- $x_i$：落在当前拟合窗口 $[a, b]$（单位 $\text{s}$）内的第 $i$ 个样本，取三个时间差中正在拟合的那一个，$\text{s}$；$n$ 为窗口内样本数（无量纲）；$s$ 为窗口内样本的总体标准差（$\text{s}$），$\tilde{x}_i = x_i / s$、$\tilde{a} = a / s$、$\tilde{b} = b / s$ 为按 $s$ 缩放的无量纲量；
- $\mu$、$\sigma$：截断高斯分布的均值与标准差（核心宽度），$\text{s}$；$\tilde{\mu} = \mu / s$、$\tilde{\sigma} = \sigma / s$ 为无量纲缩放参数；同时给出窗口内 $16\%$ 至 $84\%$ 分位数间距一半的 `sigma68`（$\text{s}$）；
- $\mathcal{L}(\tilde{\mu}, \ln\tilde{\sigma})$：略去与参数无关常数项的负对数似然函数（无量纲）。

式 (2) 由 [`stages/analysis`](../stages/analysis.md) 调用 [`core/analysis/resolution.py`](../core/analysis.md) 的 `core_width` 和 `truncated_gaussian` 实现。用参考器件与被测器件符合测时间差的做法见文献 [1]（N. Cartiglia et al., “Beam test results of a 16 ps timing system based on ultra-fast silicon detectors”, *Nucl. Instrum. Methods Phys. Res. A* 850 (2017) 83, doi:10.1016/j.nima.2017.01.021，这篇用的是 180 GeV/c π 束流）及 4H-SiC PIN 探测器时间分辨研究文献 [2]（T. Yang et al., “Time Resolution of the 4H-SiC PIN Detector”, *Front. Phys.* 10 (2022) 718071, doi:10.3389/fphy.2022.718071）。

双道 S+B 使用[主峰初窗与收敛规则](../core/analysis.md#核心宽度多轮缩窗迭代与事例不足处理)。程序从全部有效时间差估计初窗，逐轮重新居中，宽度相对变化不超过 0.5% 才报告结果。下文六轮上限仅适用于原有的其他分布。

### `time_resolution` 装置几何

`timeres` 默认加载 Geant4 装置 `time_resolution`（`src/raser_bench/timeres/components/g4setup/time_resolution.py`，见 [能量沉积组件（`components/deposit`）](../components/deposit.md)）。世界体材料为真空 `"G4_Galactic"`，以 `along_beam` 一列的中点为中心，半边长不小于 `WORLD_HALF_SIDE = 25000` $\mu\text{m}$。装置的 `source` 块写 `{"name": "decay/Sr90"}`：默认 `decay/Sr90` 源在铜准直孔（`par_radius = 0`，孔长 `3000` $\mu\text{m}$、孔半径 `500` $\mu\text{m}$、方形外截面边长 `8000` $\mu\text{m}$，见 [`../components/deposit.md`](../components/deposit.md)）入口轴线上等概率选择静止的 Sr-90 或 Y-90 核素按全空间衰变，世界坐标原点 $(0, 0, 0)$ 在准直孔出口面中心，$z$ 轴沿孔轴指向下游，准直孔本体在 $z < 0$ 一侧，后续间距从出口面算起。

装置用 `along_beam` 从源开始沿 $+z$ 依次排布铝片 `Al`、参考器件（槽位 `ref`）、中心开圆孔的上层 PCB 板 `pcb1`、被测器件（槽位 `dut`）和中心开圆孔的下层 PCB 板 `pcb2`：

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

按沿束流放置规则（见 [`core/deposit`](../core/deposit.md#沿束流的一列)），器件几何按深度分层，灵敏层以外的各层（衬底等）见 [探测器组件](../components/device.md)。两个槽位 `ref`（参考器件，默认 `HPK-Si-LGAD`，有源层尺寸 $1300 \times 1300 \times 50\ \mu\text{m}$，灵敏层以外各层总厚 $t_{\text{ref}}$）和 `dut`（被测器件，命令行给定，有源层尺寸 $l_x \times l_y \times l_z$，灵敏层以外各层总厚 $t$）均取缺省 `"facing": "upstream"`、`"offset": [0, 0]`、`"rotation_z": 0`，紧贴在对应下游 PCB 板 `pcb1`、`pcb2` 朝源的一面（不留 `gap`）：有源层在朝源外侧，灵敏层以外的各层紧贴板面，有源层内最大步长均为 `maxstep = 2` $\mu\text{m}$；Geant4 建出全部层，只记录有源层里的沉积步。

Geant4 完整模拟 $\beta$ 电子穿过铝片、参考器件（含衬底）、上层 PCB 板、被测器件（含衬底）和下层 PCB 板时的能量沉积、多次散射与次级粒子产生，同时记录参考器件与被测器件有源层内的能量沉积步。装置沿 $+z$ 方向各项的尺寸、厚度与到前一项的间隔如下表：

| 项（按沿束流顺序） | 类型 | 材料与密度 | 到前一项的间隔 `gap`（$\mu\text{m}$） | 横向尺寸 `size[0] × size[1]`（$\mu\text{m}$） | 厚度 `size[2]` 或 $l_z + t$（$\mu\text{m}$） | 中心圆孔 `hole`（$\mu\text{m}$） |
| --- | --- | --- | --- | --- | --- | --- |
| `"source"`（`decay/Sr90`） | 源 | — | — | 铜准直孔出口面（`par_radius = 0`，孔半径 `500` $\mu\text{m}$、长 `3000` $\mu\text{m}$、外边长 `8000` $\mu\text{m}$） | `0` | 无 |
| `Al` | 周边物体（`box`） | `"G4_Al"` | `1990`（从准直孔出口面算起） | $5000 \times 5000$ | `10` | 无 |
| 参考器件（槽位 `ref`，默认 `HPK-Si-LGAD`） | 器件（含灵敏层与以外各层） | 取器件文件 | `0`（紧贴） | 取器件文件（$l_{x,\text{ref}} \times l_{y,\text{ref}}$） | 取器件文件（有源层 $l_{z,\text{ref}}$ 加以外各层 $t_{\text{ref}}$） | 无 |
| `pcb1` | 周边物体（`box`） | `"SiO2"`（`Si:O = 1:2`，`2.2 g/cm^3`） | `0`（紧贴） | $20000 \times 20000$ | `1500` | `500` |
| 被测器件（槽位 `dut`，命令行给定） | 器件（含灵敏层与以外各层） | 取器件文件 | `500` | 取器件文件（$l_x \times l_y$） | 取器件文件（有源层 $l_z$ 加以外各层 $t$） | 无 |
| `pcb2` | 周边物体（`box`） | `"SiO2"`（`Si:O = 1:2`，`2.2 g/cm^3`） | `0`（紧贴） | $20000 \times 20000$ | `1500` | `500` |

### 三块器件（设计，当前未实现）

三器件设计可以使用一块被测器件和两块参考器件，也可以使用三块被测器件。器件沿 $+z$ 入射轴依次摆放，每块按自己的器件文件建成实体，周边的铝片和 PCB 板沿用双器件装置的摆放方法。设计中的符合触发要求三块器件在同一事例里均过阈。

记三块器件为 1、2、3。对每个定时通道，[`analysis`](../stages/analysis.md) 拟合三对时间差 $\Delta t_{12} = t_1 - t_2$、$\Delta t_{13} = t_1 - t_3$、$\Delta t_{23} = t_2 - t_3$ 的分布，得到核心宽度 $\sigma_{12}$、$\sigma_{13}$、$\sigma_{23}$。三块器件的定时互相独立时：

$$\sigma_{12}^2 = \sigma_1^2 + \sigma_2^2, \qquad \sigma_{13}^2 = \sigma_1^2 + \sigma_3^2, \qquad \sigma_{23}^2 = \sigma_2^2 + \sigma_3^2 \tag{3}$$

由三对核心宽度估计各器件的定时方差：

$$\sigma_1^2 = \frac{\sigma_{12}^2 + \sigma_{13}^2 - \sigma_{23}^2}{2}, \qquad \sigma_2^2 = \frac{\sigma_{12}^2 + \sigma_{23}^2 - \sigma_{13}^2}{2}, \qquad \sigma_3^2 = \frac{\sigma_{13}^2 + \sigma_{23}^2 - \sigma_{12}^2}{2} \tag{4}$$

其中：

- $t_1$、$t_2$、$t_3$：同一事例中三块器件在某一定时通道的重建定时时刻，$\text{s}$；
- $\sigma_{12}$、$\sigma_{13}$、$\sigma_{23}$：三对时间差分布的核心宽度，用式 (2) 拟合，$\text{s}$；
- $\sigma_1$、$\sigma_2$、$\sigma_3$：三块器件各自的时间分辨，$\text{s}$。

统计涨落可能让式 (4) 右边小于 $0$。设计要求保留负的方差估计（单位 $\text{s}^2$）并给出警告。这种情况下没有实数时间分辨率。

三块器件各自相对自身真实沉积时刻的时间差分布使用与双器件相同的拟合方法。该设计中，每个定时通道共有六个分布：三对时间差 $\Delta t_{12}$、$\Delta t_{13}$、$\Delta t_{23}$，以及 $t_1 - t_{\text{truth},1}$、$t_2 - t_{\text{truth},2}$、$t_3 - t_{\text{truth},3}$。

### 执行步骤与内置常数

下面是当前双槽位 `timeres` 的执行步骤。

1. **求解或复用共享场（`field`）**：分别为被测器件和参考器件定位各自在目标偏压 `voltage`（$\text{V}$）与辐照注量 `irradiation_flux`（$\text{cm}^{-2}$，$1\ \text{MeV}$ 中子等效注量）下的电场、权重场与等效电路参数，未就绪时在作业开始前补算。两块器件的共享场节点各自存放在对应器件 project 的 `field/nodes/<节点号>/` 下。
2. **在 `time_resolution` 装置下模拟双器件沉积（`deposit`）**：按各自器件文件同时建出参考器件与被测器件实体，并放置 `Al`、`pcb1`、`pcb2`。从 `decay/Sr90` 铜准直孔出口面的共享出射块逐次重放衰变产物（按完整出射块统计量记录 `emission_probability`），记录任一器件有沉积的事例（双器件符合由 `trigger` 判）直到录满 `events_per_job` 个事例（示例里为 `10000`；最多生成 `generated_limit` 个源事例），按 `ionized_pairs` 抽样电子-空穴对数写入 `deposit` 节点的同一份 `deposit.h5`，并以 `detector` 字段区分参考器件和被测器件的沉积步。
3. **两块器件各自漂移、读出与数字化（`current`、`readout`、`digitizer`）**：被测器件与参考器件各自在对应求解场中漂移载流子算出感应电流（示例里 `current.plots = 0`，不画逐事例图），经各自器件等效电路与前端放大器链（默认 `SantaCruz+Gali52+Termination50`）求解输出电压波形并按由作业种子派生的 `readout` 噪声种子叠加频域热噪声，再按 `digitizer.device` 指定的数字化器组件（如示例配置中的 `MXR608A`）的模拟带宽、采样和量化设置（时钟相位与孔径抖动由作业种子派生的 `digitizer` 种子抽取）生成两路量化码数字波形写入 `digitizer` 节点。若某个槽位在 `deposit` 记录的某事例未命中（没有沉积步，或沉积能量低于该槽位的能量下限 `deposit.<槽位>.edep_min`，没设时取 `deposit.edep_min`），该槽位在该事例不走 `current`、`readout`，`digitizer` 按它的噪声谱资产抽出纯噪声的数字波形，点数、时钟相位与同一事例其他槽位相同；在全量模式（例如 `require = "ref"`）下每个位置的 `digitizer.<位置>.h5` 含 `deposit` 记录的全部事例，未命中的事例其电极标 `noise_only`。在需要 `dut` 触发才能进入双器件符合的模式下，`timeres` 自动启用[惰性预筛](#惰性预筛)：先完整运行 `dut` 至触发判定，再仅对 `dut` 触发的事例执行 `ref` 的漂移、读出与数字化，完整保留 `deposit.require = "any"` 的分母与 `dut` 纯噪声假触发（`B`）。
4. **触发（`trigger`）**：示例中，每块器件在 `CH1` 上独立触发。`slope` 和 `level_V` 均为 `null` 时，每块器件沿用 `pulse_edge`，根据脉冲前样点计算 5σ 电平，再向远离基线的方向取整到 3 位有效数字。取整规则与量程无关。各器件将越过电平的事例写入各自的 `trigger.<位置>.h5`，分析时只配对两块器件都选中的事例。`trigger.device` 写独立触发设备 `coincidence` 时，链条把两块器件合并为一个 `trigger` 片，读两路量化数字波形，按它的符合条件判断：默认 `require = "all"` 要求全部器件在同一事例过阈，也可设 `require = "ref"` 只由参考道开窗、被测道整窗读出；槽位在某事例是纯噪声道时，照常拿它的数字波形判阈值，噪声造成的假触发会自然出现。各位置在同一 `trigger` 节点下写出含同一批事例号的 `trigger.<位置>.h5`（另保存触发前 `seen_event`、各槽位单触发 `slot_event` 和全槽位符合 `coincidence_event`）。三种设置记录的事例不同：设事例 1、2、3 里参考器件越过电平的是 1、2，被测器件是 1、3，示例的各自触发重建参考器件 `[1, 2]`、被测器件 `[1, 3]`；`examples/HPK-Si-PiN/timeres-coincidence/config.json`（`require = "all"`）两块都重建 `[1]`；`examples/HPK-Si-PiN/timeres-ref/config.json`（`require = "ref"`）两块都重建 `[1, 2]`。各槽位四格表的触发数随之不同。
5. **两块器件各自提取脉冲定时（`reconstruction`）**：读取 `digitizer.h5` 中被 `trigger.<位置>.h5` 记录的符合事例，按 `lsb_V`、`offset_V` 将量化码换回电压（$\text{V}$），采样时刻为 `t0 + k·sampling_period`；分别对被测器件与参考器件的波形扣除前段内 [$N_{\text{base}}$](../core/reconstruction.md#基线扣除与极性翻转) 个采样点的均值基线并按脉冲边沿翻正，在相邻采样点间线性插值求出过阈到达时间 `ToA`、过阈时长 `ToT`、过阈区间时间重心 `CoG` 以及越过 `fractions`（示例里 `0.1` 至 `0.9` 共 `9` 档）乘以峰值幅度 `amplitude` 的恒比定时时刻 `CFD10`–`CFD90`，找到团簇种子的事例记为 `selected` 并写入 `reconstruction` 节点。
6. **截断高斯迭代拟合（`analysis`）**：汇总全部已完成作业的 `selected` 符合事例，按沉积真值对每个槽位分出 S（有击中）和 B（没有击中），每个槽位的结果写在 `result.json` 的 `positions.<槽位>` 下，其中 `timing.windows` 给全部数字化窗在 S/B × 选中/未选中四格里的个数和其中触发了的个数，选中的 S 相对 `truth` 的核心宽度在 `timing.times`；在顶层 `trigger_stages` 里写触发前、各槽位单触发、全槽位符合与实际触发四级的事例数、占比和事例率，对应 `(job, event)` 事例号写进 `trigger_stages.h5`；在顶层 `timing` 里对每个槽位写两个槽位都选中的事例中 S 与 B 的个数 `signal`、`noise_only`，在 `timing.false_hits` 里按[分析环节](../stages/analysis.md)的式子写各槽位噪声被选中的率和期望与实际的假 hit 数（每个作业按自己的触发电平与噪声算），在 `timing.event_rates` 写逐级事例率（源没有 `activity` 时只有 `error`，配对与宽度照算；双触发的 `B_hz` 另含全部槽位都未击中的纯噪声偶然符合率 `noise_and_noise_hz`）；每个槽位的选中事例写在 `events.<槽位>.h5`，含一列 `noise_only`（`bool`，该槽位的窗是否全是噪声）。选中的 B 没有 `truth`，它对宽度的影响由 $\Delta t$ 的 S、B、S + B 三套宽度给出。对每个定时通道（`ToA`、`CoG`、`CFD10`–`CFD90`）分别构造式 (1) 的样本（三块器件时是上面列的六套）：$\Delta t = t_{\text{DUT}} - t_{\text{ref}}$ 给出 S、B、S + B 三套样本，相对真实沉积时刻的两个时间差只对 S 有定义（B 没有 `truth`），只用 S（滤除 `NaN`，样本总数少于 `MINIMUM_EVENTS = 20` 时记入 `timing.error`）。双道 `dut-ref` 的 S+B 使用上文的主峰初窗和收敛规则。其他样本各自以中位数加减 $8$ 倍中位绝对偏差 $\text{median} \pm 8\,\text{MAD}$ 作为首轮窗口 $[a, b]$，在最多 `ROUNDS = 6` 轮迭代中执行 `core_width`：筛选窗口内样本（首轮少于 `20` 个则抛出 `TooFewValues`，后续轮次少于 `20` 个则终止并返回上一轮结果），用 `L-BFGS-B`（均值约束于 $[a, b]$）最小化式 (2) 求出 $(\mu, \sigma)$ 并由步长 `step = 1e-4` 的二阶中心差分海森矩阵求逆得到标准误；当相邻两轮 $|\sigma - \sigma_{\text{prev}}| \le 5\times 10^{-3}\,\sigma_{\text{prev}}$、新窗口 $[\mu - 2\sigma, \mu + 2\sigma]$ 超出旧窗口或窗口宽度缩减量 $\le 10^{-3}(b - a)$ 时收敛停止。拟合成功时得到核心宽度、`sigma68` 和拟合误差，在各扫描点的 `analysis` 节点写出单点 `result.json`、各槽位的 `events.<槽位>.h5` 与分布图（$\Delta t$ 每对槽位一张 `pair_time_difference_<a>_<b>`，双道 `dut-ref` 显示 S+B 末轮窗口内的直方图与拟合，其他位置对叠加 S+B、S 和 B 分布及 S 的拟合曲线，没有有效时间差时标 `no timing value`），并在 `<project>/timeres/analysis/` 下写出跨点 `points.json`、`plots/trend.png`、`plots/trend.pdf`。

### 惰性预筛

在默认 `deposit.require = "any"` 设置下，`deposit.h5` 记录任一器件有沉积的全部事例以保留完整分母。实际统计中大量事例仅击中上游参考器件 `ref` 而未击中被测器件 `dut`，其中绝大多数不会触发 `dut`，因而不进入双器件符合与时间差分布。当触发逻辑要求 `dut` 必须触发才能成符合时，`timeres` 自动重排切片顺序执行惰性预筛（无需额外开关，保持 `deposit.require = "any"` 完整分母不变）：

- **自动启用条件**：
  - 独立示波器触发（`trigger.device` 为 `null`，`trigger.mode` 为 `"edge"`、`"pattern"` 或 `"all"`）：进入 `pair_timing` 要求 `dut` 必须触发并被选中，自动启用预筛。
  - 独立符合触发设备（`trigger.device` 非空）：解析逻辑式 `require`（已规划作业优先读取 `run.json` 中固化的触发组件快照，规划期或首次读配置时按实验目录解析组件文件，缺失或非法触发组件直接报错），**仅当去掉 `dut` 后 `require` 必为假**（即 `not require.value({"ref"})`，例如 `require = "all"`、`"ref AND dut"` 或 `"dut"`）时启用。当 `require` 不依赖 `dut` 也能为真时（例如 `timeres-ref` 的 `require = "ref"`，或 `"any"`、`"ref OR dut"`），自动保持原有全量 `ref` 流程。
- **执行顺序、窗长估计与重算边界**：
  1. `dut` 先走完 `current.dut` → `readout.dut` → `digitizer.dut`（独立示波器模式另走 `trigger.dut`）。`digitizer.dut` 为 `ref`-only 事例补纯噪声窗时，直接由 `deposit.h5`、`field.ref` 与 `readout` 设置算出每个 `ref`-hit 事例的起点 $t_0 = \min(t_{\text{ref}}) - n_{\text{pre,ref}}\,\Delta t_{\text{ref}}$ 及 `ref` 自身的标准 `ceil_step` 窗长（只看 `ref` 自身的 $n_{\text{pre,ref}} + n_{\text{post,ref}} + n_{\text{delay,ref}}$ 加物理漂移时间上界余量 `drift_window_margin_of`——器件给出 `max_drift_time_ns` 时取该值，否则由 `field.ref` 沿活性厚度积分零扩散电子/空穴穿越时间 $(t_e, t_h)$，雪崩器件取 $2(t_e + t_h)$、非雪崩器件取 $2\max(t_e, t_h)$——不再受更长的 `dut` 窗口拉长；即使 `dut` 本作业零沉积、`readout.dut` 为空也照常算出有效窗长）。
  2. `current.ref` 仅漂移 `drifted(deposits, "ref")` 中属于 `dut` 触发集合 $K_{\text{dut}}$ 的事例（示波器模式读 `trigger.dut.h5`；独立符合设备模式复用 [`core/trigger/job.py`](../core/trigger.md) 的槽位过阈判定在 `digitizer.dut.h5` 上算出 $K_{\text{dut}}$），并在 `current.ref.h5` 属性与 `node.json` 的 `notes` 中写入 `pre_screened_by = "dut"` 与 `pre_screened_skipped`。若 $K_{\text{dut}}$ 为空，写出空电流、空读出（含噪声谱）、空数字化与零事例触发文件，全链正常结束。
  3. 随后的 `readout.ref`（不依赖 `readout.dut`）用同一个 `donor_duration` 算出 `ref` 的标准窗长作为严格下界 `min_duration_s`，保证 `digitizer.dut` 的 `ref` 补噪声窗与 `readout.ref` 波形窗长逐箱一致；若实际最长漂移超出该窗长，直接抛出 `ValueError` 拒绝，不静默截断。`digitizer.ref` 仅对 $K_{\text{dut}}$ 中的事例接收 `readout.dut` 的纯噪声供窗（不把被预筛跳过的 `ref`-hit 事例合成假噪声窗）；若 `deposit.h5` 含未击中 `ref` 的事例且 `digitizer.ref` 非空、读出含噪声谱，仍经 `force_noise_stats=True` 与 `extra_noise_counts` 写出涵盖全部应有窗长的噪声统计属性。
  4. **重算与复用边界**：启用惰性预筛时，`current.ref`、`readout.ref` 与 `digitizer.ref` 位于 `digitizer.dut` / `trigger` 之后，修改 `digitizer.dut` 或 `trigger` 设置会同时重算 `ref` 的这三个环节；扫描 `dut` 物理参数（如 `field.dut.voltage`）时，各扫描点不再共用同一个 `readout.ref` 节点。
- **与全量运行的一致性口径**：
  - **逐样点严格一致（`0.0 ps`）的条件**：同时满足以下四项时，进入符合的每个事例在 `ref` 与 `dut` 上逐样点相同，`timing.differences.dut-ref`（`S`/`B`/`S+B`）、`timing.dut`、`timing.ref`、`timing.event_rates.coincidence`（含按全部应有窗长恢复计权的 `noise_and_noise_hz`）、`positions.ref.B_hz`、`timing.false_hits.dut` 的 `level_V`/`rate_hz`/`observed`、`trigger_stages`（`before_trigger`/`single_trigger.dut`/`coincidence_trigger`/`triggered`）及 `positions.dut.*` 与全量运行一致：① 固定 `digitizer` 的 `full_scale_V` 与 `offset_V`；② 固定 `trigger` 电平 `level_V`；③ 预筛与全量落在同一标准窗长档位；④ `dut` 侧没有物理参数扫描。
  - **默认自动量程/自动 5σ 电平（`full_scale_V = null` 或 `level_V = null`）**：`ref` 仅对通过 `dut` 触发的 $K_{\text{dut}}$ 事例定标（$K_{\text{dut}}$ 为空时 `range_from`/`level_from` 为 `"none"`），可能排除被跳过 `ref`-only 事例中的极高朗道尾峰，从而使 `ref` 自动量程更细（LSB 变小）、自动 5σ 电平微移，进而使 `timing`、`noise_and_noise_hz` 与 `positions.ref.B_hz` 的数值相对全量有所变化；当 $K_{\text{dut}}$ 样本数很小时，由少数波形确定的自动量程和 5σ 电平统计涨落会明显增大。需要严格逐样点对照时请显式固定量程与触发电平。
  - **扫描 `dut` 物理参数**：`ref` 成为 `dut` 扫描参数的下游，各扫描点使用各自派生的噪声种子、不再共用同一 `ref` 节点，与全量统计等价而非逐样点相同。
  - **贴近标准窗档位边界**：预筛窗长包含物理漂移上界余量，当 `ref` 基础窗贴近 `ceil_step` 档位上限时，预筛窗长可能比全量高一档（例如由 `20 ns` 升至 `25 ns`），此时两者的噪声实现与窗长统计等价而非逐样点相同。
  - **整点零 `dut` 触发（$K_{\text{dut}} = \emptyset$）**：若某扫描点全部作业都没有任何 `dut` 触发事例，`digitizer.ref` 为空且 `result.json` 不含 `timing` 段（提示 `"the jobs recorded no event"`），不再从被跳过的 `ref`-only 窗报告 `positions.ref.B_hz`。
- **`result.json` 预筛标注**：
  - 未在被跳过 `ref`-only 事例上评估的 `ref` 单道诊断项均显式标注 `pre_screened_by: "dut"` 与 `pre_screened_skipped`：顶层写 `pre_screened.ref`，`positions.ref` 与 `trigger_stages.single_trigger.ref`（及 `trigger_stages.h5` 对应数据集属性）带该标记；`timing.event_rates.positions.ref` 将未全量评估的 `S_hz` 与 `noise_share` 写为 `null`；`timing.false_hits.dut` 将 `candidates` 与 `expected` 写为 `null`（绝不把跳过事例误算为 `ref` 未选中），同时按 `deposit.h5` 中真实的 `ref`-hit 且 `dut`-miss 窗给出 `candidates_upper_bound` 与 `expected_upper_bound`。

`timeres` 涉及的内置常数如下表：

| 常数名或固定项 | 取值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `WORLD_HALF_SIDE` | `25000` | $\mu\text{m}$ | Geant4 世界立方体默认最小半边长 |
| `maxstep` | `2` | $\mu\text{m}$ | 被测器件与参考器件逻辑体内的最大步长限制 |
| `MINIMUM_EVENTS` | `20` | 事例 | `core_width` 进行截断高斯拟合所需的最少有效样本数 |
| `ROUNDS` | `6` | 轮 | `core_width` 将拟合窗口更新为 $\mu \pm 2\sigma$ 的默认迭代上限。双道 `dut-ref` 的 S+B 以有效时间差个数为限 |
| 初窗 MAD 倍数 | `8` | 无量纲 | 首轮拟合窗口取 $\text{median} \pm 8\,\text{MAD}$ |
| 拟合收敛阈值 | `5e-3`, `1e-3` | 无量纲 | $\sigma$ 相对变化收敛阈值与窗口宽度最小相对缩减量。双道 `dut-ref` 的 S+B 只使用前者 |
| 海森差分步长 `step` | `1e-4` | 无量纲 | 归一化似然函数二阶中心差分求参数误差的步长 |

## 用到的环节和组件

### 环节

- [`field`](../stages/field.md)：分别为被测器件与参考器件求解或复用目标偏压与辐照注量下的电场、权重场与等效电路参数，各自保存在对应器件 project 的 `field/nodes/<节点号>/` 下。
- [`deposit`](../stages/deposit.md)：在 `time_resolution` 装置下用 Geant4 模拟粒子依次穿过铝片、参考器件、上层 PCB 板、被测器件和下层 PCB 板，记录任一器件有沉积的事例（示例里每作业录满 `10000` 个事例，双器件符合由 `trigger` 判）。
- [`current`](../stages/current.md)：分别在被测器件和参考器件的求解场中漂移载流子，算出各自读出电极上的感应电流与净电荷，示例里不画单事例图（`current.plots = 0`）。
- [`readout`](../stages/readout.md)：分别将两块器件的感应电流送入各自器件等效电路和前端放大器链，求解输出电压波形并叠加频域热噪声。
- [`digitizer`](../stages/digitizer.md)：按示波器或数字化板的模拟带宽、采样与量化设置，将两块器件的模拟输出波形分别转换为量化码数字波形。
- [`trigger`](../stages/trigger.md)：按 `trigger` 段的边沿触发各自记录，或按独立触发设备 `trigger.device` 的符合条件（如 `require = "all"` 或 `"ref"`）合用一个 `trigger` 片记录同一批事例，将被记录事例号写入各位置的 `trigger.<位置>.h5`。
- [`reconstruction`](../stages/reconstruction.md)：读取 `digitizer.h5` 中被 `trigger` 记录的符合事例，按 `lsb_V`、`offset_V` 将量化码换回电压（$\text{V}$），分别对被测器件与参考器件波形扣除基线并翻正，提取各自的幅度、`ToA`、`ToT`、`CoG` 与 `9` 档 `CFD` 定时时刻，将找到团簇种子的事例记为 `selected`。
- [`analysis`](../stages/analysis.md)：对每个定时通道拟合式 (1) 的三个时间差分布，在各扫描点的 `analysis` 节点输出单点统计表、事例表与分布图，并在 `<project>/timeres/analysis/` 下输出跨点统计表与趋势图。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供被测器件和参考器件的几何、材料、掺杂、偏压、温度、辐照与雪崩倍增参数。参考器件默认使用 `HPK-Si-LGAD`（`HPK-Si-LGAD.json`），被测器件由命令行给定（如 `HPK-Si-PiN`、`NJU-PiN`、`SICAR-1`）。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：提供默认 Geant4 装置 `time_resolution`（`src/raser_bench/timeres/components/g4setup/time_resolution.py`）和装置写明的 $\beta$ 放射源 `decay/Sr90`（`raser/components/source/decay/Sr90.json`）。
- [前端读出电路组件（`components/readout`）](../components/readout.md)：提供以 `+` 串联的 SPICE 放大器级与终端负载子电路（默认 `SantaCruz+Gali52+Termination50`）。
- [数字化器组件（`components/digitizer`）](../components/digitizer.md)：提供示波器或数字化板的采样与量化设置（如 `MXR608A`）。
- [触发组件（`components/trigger`）](../components/trigger.md)：触发条件定义；`timeres` 示例用 `trigger` 段的边沿触发，`timeres-coincidence`、`timeres-ref` 两份示例用独立触发设备 `coincidence`，`require` 分别为 `"all"` 与 `"ref"`。

## 跑法与配置

可以直接指定被测器件运行时间分辨测试，也可以先在 `config.json` 里修改阈值等设置。扫描被测器件的偏压时，将 `field` 段的 `dut.voltage` 设成列表，例如 `[-300, -500]`。参考器件默认取 `HPK-Si-LGAD`。

```bash
raser timeres HPK-Si-PiN
raser timeres NJU-PiN
```

高阈值符合示例使用内置模板 `SICAR-1.4-PiN`。请在空目录中执行以下命令。已有同名项目时，程序沿用本地配置。第一条命令复制模板并预览作业，第二条在配置好批处理环境的集群上提交作业。

```bash
raser timeres SICAR-1.4-PiN -s 3 --seed 1 --dry-run
raser timeres SICAR-1.4-PiN -s 3 --seed 1 -b
```

`-s 3` 指定三个作业，主种子为 `1`。每个作业记录任一器件有能量沉积的 10 000 个事例。被测道（−300 V）上穿 +9.17 mV、参考道（+80 V）下穿 −11.3 mV，且两道在同一事例内都触发时才记录符合。示例没有额外电缆，也不限制两次触发的时间差。

请用 `raser status ./SICAR-1.4-PiN` 查看作业进度，集群设置见[作业与集群提交](../lifecycle/jobs.md)。三个作业完成后，`timeres` 会自动执行统计分析。请在 `SICAR-1.4-PiN/timeres/analysis/plots/` 查看双道拟合图、逐事例表 `pair_events.csv` 和汇总表。其他器件恰好包含 `dut` 和 `ref` 的单点也会生成这些文件，详见[统计分析](../stages/analysis.md)。

以下两条命令可以按需单独使用。第一条直接对已完成的上游作业运行第 8 环节分析（无需 `-s` 或 `--seed`，不重跑上游；上游作业或分析版本变化时自动重新拟合生成新节点并切换视图，输入完全相同时复用已有节点）。第二条只重绘已保存的拟合，将图和表另存到 `saved/`。

```bash
raser analysis SICAR-1.4-PiN/timeres
raser analysis --draw SICAR-1.4-PiN/timeres --plot-dir saved
```

重复使用输出目录会覆盖同名结果。若要保留原项目，请在另一个空目录中先执行预览命令。调整阈值时，请修改 `SICAR-1.4-PiN/timeres/config.json` 中的 `trigger.device.level_V`，然后重新执行上面的 `timeres` 提交命令。

**各器件的设置（设计，当前未实现）。** 器件列表写在 `timeres` 实验类里，命令行给定被测器件，参考器件默认是 `HPK-Si-LGAD`。列表里的每块器件分别设置偏压、辐照注量、放大器链、触发阈值和重建阈值，每块器件各有一组配置。

实验文件夹 `<project>/timeres/config.json` 按环节分段写设置（格式见 [架构总纲](../architecture.md#project)）。`ref` 和 `dut` 各自配置偏压与辐照注量（`field.<位置>.voltage`、`field.<位置>.irradiation_flux`），触发电平写在 `trigger.level_V`（独立触发设备时按槽位写在 `trigger.device` 的 `level_V`），重建阈值可按位置覆写（`reconstruction.<位置>.threshold`、`reconstruction.<位置>.amplitude_threshold`），共用 `readout.amplifier`。“示例里的值”来自内置模板 `HPK-Si-PiN` 的 `timeres/config.json`。缺少必填键时，错误信息会指出缺少的“段.键”。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.ref.voltage`、`field.dut.voltage` | 均为 `null`（取对应器件文件里的偏压） | $\text{V}$ | 各槽位的器件偏置电压 |
| `field.ref.irradiation_flux`、`field.dut.irradiation_flux` | 均为 `null`（取对应器件文件里的辐照注量，文件没有`defect` 块时为 `0`） | $\text{cm}^{-2}$ | 各槽位的器件辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `deposit.g4setup` | `"time_resolution"` | 无 | Geant4 装置组件名称或路径；装置的 `source` 块写明它用的源 |
| `deposit.g4setup.source` | 不写（取 `time_resolution` 的 `"decay/Sr90"`） | 无 | 整套换源：放射源或束流组件名称或路径；装置里的 `at` 与 `towards` 沿用 |
| `deposit.events_per_job` | `10000` | 事例 | 每作业需记录的有效沉积事例数（与 `deposit.generated_per_job` 互斥） |
| `deposit.generated_per_job` | `null`（不用） | 事例 | 每作业由源生成的总事例数（与 `deposit.events_per_job` 互斥） |
| `deposit.generated_limit` | `10000000` | 事例 | 为录满 `events_per_job` 允许生成的最大源事例数上限 |
| `deposit.edep_min` | `null`（不设下限） | $\text{MeV}$ | 记录事例的最小沉积能量下限 |
| `deposit.ref.edep_min` | 不写（沿用 `deposit.edep_min`） | $\text{MeV}$ | 只对该槽位生效的沉积能量下限，覆盖 `deposit.edep_min`（显式写 `null` 取消下限）；沉积低于下限时该槽位不算命中（见 [`stages/deposit`](../stages/deposit.md)），它在这个事例是纯噪声道，有正能量沉积仍算 S |
| `deposit.dut.edep_min` | 不写（沿用 `deposit.edep_min`） | $\text{MeV}$ | 只对该槽位生效的沉积能量下限，覆盖 `deposit.edep_min`（显式写 `null` 取消下限）；沉积低于下限时该槽位不算命中（见 [`stages/deposit`](../stages/deposit.md)），它在这个事例是纯噪声道，有正能量沉积仍算 S |
| `deposit.edep_max` | `null`（不设上限） | $\text{MeV}$ | 记录事例的最大沉积能量上限 |
| `deposit.require` | `"any"` | 无 | 记录任一器件有沉积的事例；双器件符合由 `trigger` 判（需要省下游计算时可设成 `"ref AND dut"`：在默认装置上被测器件有沉积的事例里约四分之三参考器件没有沉积，设成 `"ref AND dut"` 后这些事例不进下游，但也就不能用来比较别的触发条件），见 [`stages/deposit`](../stages/deposit.md) |
| `deposit.coincidence_window_ns` | `null`（不卡时间） | $\text{ns}$ | 符合时间窗宽度（把命中时刻落在同一 $[t_0, t_0 + W]$ 区间内的槽位算作命中；`null` 表示不卡时间） |
| `deposit.fano` | `true` | 无 | 电离对数转化是否开启 Fano 涨落抽样 |
| `deposit.plots` | `0` | 事例 | 每作业画 Geant4 几何与径迹图的前若干个记录事例数 |
| `current.plots` | `0` | 事例 | 每作业画载流子漂移路径图与电流图的前若干个记录事例数 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 两槽位共用的前端放大器与终端负载组件链，以 `+` 连接 |
| `readout.amplifier_temperature_K` | 省略 | $\text{K}$ | 放大级与末级负载的[电阻热噪声温度](../stages/readout.md)。支持调温时默认采用各自的器件温度，显式设定时 `ref` 和 `dut` 共用指定值。含 `SantaCruz` 的电路沿用原电路温度，请省略此项 |
| `readout.small_signal` | `true`（省略时环节默认 `false`） | 无 | 两槽位共用；在静态工作点附近用冲激响应卷积代替逐事例瞬态求解（见 [`stages/readout`](../stages/readout.md)）。在输出幅度至约 $400\ \text{mV}$ 内，`SantaCruz+Gali52+Termination50` 的小信号卷积与逐事例瞬态幅度差 $< 0.2\%$、CFD/ToA 时间差 $< 0.6\ \text{ps}$（HPK-Si-LGAD 与 HPK-Si-PiN $200\ \text{V}$、SICAR-1.4-PiN $-300\ \text{V}$ 对照）；研究更高电荷或放大器饱和区时可改回 `false` |
| `trigger.device` | `null` | 无 | `null` 时每块器件按 `trigger` 段的 `mode`、`source`、`slope`、`level_V` 各自触发。指定独立触发设备组件（见[触发组件](../components/trigger.md#符合条件)）时两块器件按它的符合条件共用一个片，`trigger` 段其余键填写 `null`。`timeres-coincidence` 示例使用 `{"name": "coincidence", "slope": null, "level_V": null}`（沿用组件默认值 `require = "all"`）。`timeres-ref` 示例使用 `{"name": "coincidence", "require": "ref", "slope": null, "level_V": null}`（只由参考道开窗）。两个示例中，各槽位都自动确定触发沿和 5σ 电平，再将电平向远离基线的方向取整到 3 位有效数字。取整规则与量程无关。对象里还可覆写按槽位的 `level_V` 与 `coincidence_window_ns` |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 提取 `ToA`、`ToT`、`CoG`、`area` 及邻近电极入簇的过阈阈值；各槽位可用 `reconstruction.<槽位>.threshold` 单独覆写 |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的脉冲幅度阈值；在 `trigger` 记录的事例里找到种子的记为 `selected`；各槽位可用 `reconstruction.<槽位>.amplitude_threshold` 单独覆写（例如只改 `dut` 的幅度选择时不重算 `trigger` 与 `ref`） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例列表，每项须位于 `(0, 1)` 开区间内 |
| `reconstruction.edge` | `null`（各自沿用对应器件 `readout` 写出的 `pulse_edge`） | 无 | 阈值作用的脉冲边沿方向，可选 `"rising"` 或 `"falling"` |

其余参数（`time_resolution.py` 中 `Al`、`pcb1`、`pcb2` 的尺寸、材料与间隔，世界默认半边长 `25000 um`，两器件内最大步长 `2 um`，材料平均电离能与 Fano 因子，漂移时间窗与时间步长档位，`ngspice` 噪声分析频率范围，截断高斯拟合初窗 `median ± 8 * MAD`，最少样本数 `20` 与最大迭代轮数 `6`）固定在代码与默认装置脚本中；重建基线按脉冲前段 `pre_window` 内的 [$N_{\text{base}}$](../core/reconstruction.md#基线扣除与极性翻转) 个采样点估计（由 `readout.pre_window_ns` 与采样周期 $\Delta t$ 按 $\lfloor \text{pre\_window} / \Delta t \cdot (1 + 10^{-12}) \rfloor$ 算出，少于 `2` 点时报错）。

## 输出

实验结果位于 `<project>/timeres/`。`points.json` 记录各点使用的节点号。程序按输入指纹复用 `nodes/<环节>/<节点号>/` 里的结果，每个节点都有 `node.json`。详见[结果目录](../architecture.md#结果)。

不扫描时，`field.dut/` 和 `field.ref/` 分别指向被测器件和参考器件各自项目的 `field/nodes/<节点号>/`。`analysis/result.json` 保存时间差统计。

同一点有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。扫描时，程序在 `points/<点名>/` 下分别展示各环节和该点的 `analysis/`。多点汇总表按槽位存放在 `analysis/<槽位>/points.json`，趋势图位于 `analysis/plots/<槽位>/`。

### 数据与图像文件

上游各环节节点的数据文件结构与 [`signal`](signal.md#输出) 一致，两块器件各有一份；`deposit` 节点的 `deposit.h5` 按 `detector` 区分两块器件的沉积步，每个位置的 `digitizer.<位置>.h5` 含 `deposit` 记录的全部事例，未命中的事例其电极标 `noise_only`。[`analysis`](../stages/analysis.md) 写出：

- `nodes/analysis/<节点号>/result.json`（不扫描时为 `analysis/result.json`，扫描时为 `points/<点名>/analysis/result.json`）：单扫描点的总事例数、通过符合并选中的事例数、`positions.<槽位>.timing.windows` 的四格计数，顶层 `timing` 里每个槽位的 `signal`（S 的事例数）与 `noise_only`（B 的事例数）、`differences.dut-ref`、`false_hits` 和 `event_rates`，以及 `ToA`、`CoG`、`CFD10`–`CFD90` 每个定时通道的三个时间差分布各自的核心宽度、`sigma68` 和拟合误差，单位 $\text{s}$；其中 $t_{\text{DUT}} - t_{\text{ref}}$ 给出 S、B、S + B 三套（`differences.dut-ref.S`、`.B`、`.S+B`），$t_{\text{DUT}} - t_{\text{truth,DUT}}$ 和 $t_{\text{ref}} - t_{\text{truth,ref}}$ 只用 S。
- `nodes/analysis/<节点号>/events.<槽位>.h5`（不扫描时为 `analysis/events.<槽位>.h5`，扫描时为 `points/<点名>/analysis/events.<槽位>.h5`）：单扫描点该槽位每个 `selected` 事例的 `ToA`、`ToT`、`amplitude`、`baseline`、`noise`、`truth`、`CoG`、`CFD10`–`CFD90` 和 `noise_only`（`bool`，窗是否全是噪声；B 的 `truth` 为 `NaN`），电压 $\text{V}$，时间 $\text{s}$。
- `nodes/analysis/<节点号>/plots/<槽位>/time_difference.png`、`.pdf`（不扫描时为 `analysis/plots/<槽位>/time_difference.png`，扫描时为 `points/<点名>/analysis/plots/<槽位>/time_difference.png`）：单扫描点该槽位各定时通道相对 `truth` 的时间差分布、末轮拟合窗口和截断高斯拟合曲线，横轴 `<通道> - truth [ps]`，纵轴 `Events`；$\Delta t$ 的分布每对槽位另画一张 `plots/pair_time_difference_<a>_<b>.png`、`.pdf`，双道 `dut-ref` 在 S+B 末轮窗口内显示 S 和 B 堆叠直方图、B 的时间差标记和 S+B 拟合曲线。其他位置对的每个子图叠画 S + B（两个槽位都选中的事例）、S、B 三条，横轴取 S 的 ±8σ（S 没有宽度时取全部值中位数 ±8 倍标准差，标准差为 0 时取 ±8 ps），图例写各自事例数和落在横轴之外的个数，高斯曲线画 S 的。
- `nodes/analysis/<节点号>/plots/<槽位>/resolution_of_fraction.png`、`.pdf`（不扫描时为 `analysis/plots/<槽位>/resolution_of_fraction.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/<槽位>/resolution_of_fraction.png`、`.pdf`）：该槽位各 `CFD*` 通道的时间分辨率随恒比分数的变化，横轴 `CFD fraction`，纵轴 `Time resolution [ps]`。
- 三块器件时，已有的是每对槽位的时间差：`result.json` 的 `differences.<a>-<b>` 给三对的核心宽度 $\sigma_{12}$、$\sigma_{13}$、$\sigma_{23}$，每对一张 `pair_time_difference_<a>_<b>`；每块器件相对真实沉积时刻的分布在各自的 `plots/<槽位>/time_difference`。按式 (4) 解出 $\sigma_1$、$\sigma_2$、$\sigma_3$ 未实现：代码里没有这一步，`result.json` 里没有这三个值，也没有右边小于 $0$ 时的警告。
- `analysis/<槽位>/points.json`：存放在 `<project>/timeres/analysis/`，每个扫描点一行，含扫的选项、效率及其误差、选中事例数、各定时通道的 `sigma68`、`sigma`、`sigma_error`（$\text{s}$）和能量分辨，总是写。`analysis/plots/<槽位>/trend.png`、`analysis/plots/<槽位>/trend.pdf` 只在只扫一个数值选项时写：左边是效率，右边是各 `CFD` 比例的 $\sigma$（$\text{ps}$），都随该选项变化。
