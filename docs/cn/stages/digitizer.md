# 数字化环节（`stages/digitizer`）

`digitizer` 是仿真链的第 5 个环节，排在[电子学读出环节（`stages/readout`）](readout.md)之后、[触发环节（`stages/trigger`）](trigger.md)之前，命令是 `raser digitizer`（短命令 `raser digi`）。它读 `readout` 节点里放大后的波形、`config.json` 的 `digitizer` 段，以及 `digitizer` 段选用的[数字化器组件（`components/digitizer`）](../components/digitizer.md)，即一台示波器或数字化板的设置。它让每个电极的波形依次经过设备的模拟带宽、采样和量化，得到每个事例整段的数字波形，计算交给[数字化器（`core/digitizer`）](../core/digitizer.md)。数字波形写进本环节的节点 `nodes/digitizer/<节点号>/`，由视图 `points/latest/<点名>/digitizer/<作业号>` 指向，交给 `trigger`。真实设备里属于模拟带宽、采样、量化的事都归这里。

## 行为

### 跑到数字化

`raser digitizer` 在当前文件夹或给定路径的实验上跑到 `digitizer`，缺的上游自动补上：

```bash
raser digitizer [路径]
raser digi [路径]
```

不给路径就是当前文件夹，给了就是相对或绝对路径。上游的 `field`、`deposit`、`current`、`readout` 节点指纹相同就复用，不管它们是在哪个点、哪次运行里算出来的；缺的按链的顺序先算。`digitizer` 节点同样按指纹复用。代码版本和节点记录的不一致时，只给一条提示，结果照常复用。节点、参数表与复用见[片与重跑](../lifecycle/slices.md)。

### 换设备与改面板设置

`digitizer` 段的 `device` 选用一台设备，设备的固定参数来自组件文件。要把满量程从 `0.04 V` 放大到 `0.08 V`，在 `config.json` 的 `digitizer` 段把 `full_scale_V` 改成 `0.08` 后再运行：

```bash
raser digi
```

改的是 `digitizer` 用到的设置，所以得到新的 `digitizer` 节点；`readout` 及更早的节点指纹不变，照常复用。`digitizer` 段是分析参数，不展开扫描（其中的列表仍是参数自身值，不是扫描）；在 `config.json` 中改写一个值并带上同一个 `--seed` 重跑，已经测到的事例复用，只重做 `digitizer` 及之后的环节（见[实验、扫描点与种子](../lifecycle/experiments.md)）。

### 按槽位设置满量程

在多位置实验中，`digitizer.full_scale_V` 是各槽位共用的满量程。要覆盖某个槽位，在 `config.json` 的 `digitizer` 段填写 `"<槽位>.full_scale_V"`。例如 `pimg` 的 `"tracker.full_scale_V": 0.08` 作用于 `tracker` 的所有跟踪层中运行数字化的位置。键中的名称取自实验的器件槽位表，如 `tracker`。各槽位共用 `offset_V`。各位置的数字化切片在量化和计算节点指纹时读取所属槽位的覆盖值。

多位置实验中，参与数字化的槽位若与 `digitizer` 段名或其中的通用键同名，建立工作流时报错并指出有冲突的键名。

### 量程留空

多位置实验中某个槽位写了 `digitizer.<槽位>.full_scale_V` 时，该槽位下的位置按它量化，量程不留空。`digitizer.full_scale_V` 和 `digitizer.offset_V` 都写 `null` 时，命令行流水线按作业调用 `digitized`，由本节点（一个作业、一个位置）全部事例的采样值定一次量程，同一扫描点的每个作业各定自己的 `lsb_V` 和 `offset_V`；若直接调用本模块的点级入口 `digitized_point`（或 `resolve_point_range`），则由同一扫描点全部作业的全部事例定一次共享量程，各作业写同一组 `lsb_V` 和 `offset_V`（点级入口尚未接入命令行单作业调度）。先按主循环同样的参数和种子把每个带电极的事例采样一遍，取每个事例各电极上的最大值 $M_i$ 和最小值 $m_i$。用 Tukey 远栅栏挡掉离群的几个事例，$M$、$m$ 为各事例的 $M_i$、$m_i$ 的集合，分位数取 `np.percentile(..., [25, 75])`：

$$Q_1, Q_3 = \operatorname{percentile}(M, [25, 75]),\qquad \text{upper} = \max\{M_i : M_i \le Q_3 + 3(Q_3 - Q_1)\}$$

$$Q_1', Q_3' = \operatorname{percentile}(m, [25, 75]),\qquad \text{lower} = \min\{m_i : m_i \ge Q_1' - 3(Q_3' - Q_1')\}$$

量程和中心取 $V_{\text{FS}} = (\text{upper} - \text{lower})\,2^N/(2^N - 1)$、$V_{\text{off}} = (\text{upper} + \text{lower})/2$：`upper` 落在最高码内、`lower` 落在码 0 内，多留的一档让两者都不算被截。定好后打印一行：逐作业调用打印 `<digitizer.h5 路径>: range from the waveforms: <lower> V to <upper> V; <n> of <N> events go beyond it`，点级入口 `digitized_point` 为整个点打印 `the scan point: range from the waveforms: <lower> V to <upper> V; <n> of <N> events go beyond it`，其中 $n$ 是 $M_i > \text{upper}$ 或 $m_i < \text{lower}$ 的事例数，$N$ 是定了量程的事例数。该行打印的 $n$ 写入文件属性 `range_beyond`。实际超出 ADC 端码的采样点会被截断，逐电极的截断点数写入 `clipped`。数字波形文件的属性 `range_from` 记量程的来源：`"waveforms"` 表示由波形定，`"config"` 表示在 `config.json` 里给出，`"none"` 表示没有波形、量程未定。下游按各自文件的 `lsb_V`、`offset_V` 把码换成电压（trigger 和 reconstruction 都用所读文件的属性换算），不同作业的码不直接比较。只写 `null` 一个、另一个给数，是错误。波形全平（`upper` 等于 `lower`）、跨度窄到浮点数无法把 `upper`、`lower` 分别放进最高码和码 0、`maxima` 或 `minima` 含非有限值、某个最小值大于其最大值、事例的采样点少于 2 个都报错；窄跨度的报错要求把量程写进 `digitizer.full_scale_V` 和 `digitizer.offset_V`。没有带电极的事例时照常写出文件，每个事例都没有道，`lsb_V`、`offset_V` 写 NaN，`range_from` 写 `"none"`，逐作业打印 `<digitizer.h5 路径>: no waveform, the range stays unset`（点级入口打印 `the scan point has no waveform, the range stays unset`）。

### 理想示波器

选[数字化器组件](../components/digitizer.md) `ideal` 得到不带仪器痕迹的基线。`"device": "ideal"`，`full_scale_V` 和 `offset_V` 都留 `null`，`sampling_rate_GSps` 留 `null` 时 `readout` 的时间箱原样透传，写正数时按它重采样但不限带宽、无抖动、无时钟相位。全程不裁剪不量化，文件存 `voltage`（`float64`）而不存 `code`，`range_from` 写 `"ideal"`。触发环节两种布局都能读；理想数字化器上 5σ 自动电平会被拒绝，所以通常配 `trigger.mode = "all"`。量程留空时的那两行提示也不出现：理想数字化器没有有限量程可定。

### 一个事例整段数字化

`digitizer` 对每个事例的整段波形采样、量化，`readout` 节点里的事例全部写进数字波形文件。记录窗就是上游波形的长度，示波器只定采样率。超出满量程的点截在最大或最小码，每个电极被截的点数记在文件里。

### 纯噪声道

两类道不走 `current`、`readout`，由 `digitizer` 按该道电子学的噪声谱直接在采样点上抽出噪声并量化，得到它的数字波形：一类是不在触发条件里、沉积能量低于使用者给的能量 cut 的道；另一类是多位置实验里在该事例未命中的槽位（没有沉积步，或沉积能量低于该槽位的能量下限 `deposit.<槽位>.edep_min`，没设时取 `deposit.edep_min`），无论该槽位在不在触发条件里（触发条件里的槽位照样拿这条纯噪声波形去过阈值，噪声造成的假触发自然出现）。两类的区别在于：前一类是不参与触发的道，后一类是槽位整个未命中，使用者用能量下限选择不算它的信号。前一类由上游在 `current` 之前判断，后一类由本环节按 `deposit.h5` 的 `detector`、`e` 两列和能量下限判断，`current`、`readout` 按同一判断跳过这个槽位的这个事例，`digitizer` 按给定的列表处理；噪声谱是实验通用的资产，一种器件、偏压和放大器链只算一次。式子和判断函数见[数字化器（`core/digitizer`）](../core/digitizer.md#纯噪声道)。

## 规则

### 执行流程

1. **读入**：读 `readout` 节点的波形文件、`digitizer` 段的设置（采样率、量程和量程中心也在这里），以及 `digitizer.device` 指定的数字化器组件。组件按名字查找：project 文件夹里自己的组件优先，找不到再到组件库找。
2. **分组与相位**：一台设备的所有通道共用一个采样时钟。`readout.h5` 属性 `electrodes` 里的通道数多于组件的 `channels` 时，按 `electrodes` 的顺序每 `channels` 个分为一组，每组一台同型号设备，各台的时钟相位各自抽取。
3. **带宽与采样**：按组件的 `response`（`"brickwall"` 或 `"none"`）限带宽，在采样时刻 $t_k = t_0 + \varphi + k\,T_s + \delta_k$ 按带限插值取电压（$\text{V}$）：$t_0$ 为 `readout.h5` 里该事例的 `t0`（$\text{s}$），$T_s = 10^{-9}/$`digitizer.sampling_rate_GSps`（$\text{s}$），$\varphi$ 在 $[0, T_s)$ 上均匀分布，$\delta_k$ 是均方根为 `aperture_jitter_ps`（$\text{ps}$）的高斯孔径抖动。每个电极取 $\lfloor n_{\text{bin}}\,\Delta t / T_s \rfloor$ 个点（$n_{\text{bin}}$、$\Delta t$ 为该事例 `readout` 波形的箱数和箱宽）。式子见[数字化器（`core/digitizer`）](../core/digitizer.md)。
4. **量化**：$\text{LSB} = $`digitizer.full_scale_V`$/2^N$（$\text{V}$，多位置实验中取该位置所属槽位的 `digitizer.<槽位>.full_scale_V`），$N$ 为组件的 `bits`；码 $= \lfloor(V - $`digitizer.offset_V`$)/\text{LSB}\rfloor + 2^{N-1}$，截到 $[0,\ 2^N - 1]$。每个电极被截的点数逐个记下。
5. **纯噪声道**：该事例列为纯噪声的道按其噪声谱资产抽出采样点上的噪声，再量化；点数和时钟相位与同一事例的其他道相同。多位置实验里，某槽位在 `deposit` 记录的某个事例未命中时，该槽位的全部电极均列为纯噪声道，点数、时钟相位与同一事例其他槽位相同。
6. **写出**：把数字波形文件 `digitizer.h5` 和本环节的图写进 `digitizer` 节点（多位置实验里每个位置的 `digitizer.<位置>.h5` 含 `deposit` 记录的全部事例，未命中的事例其电极标 `noise_only`）。图有两种：前 `digitizer.plots` 个存了波形的事例各一张 `samples_<事例号>`（带宽滤波后的模拟波形叠上数字化后的样点），以及真实数字化器每个节点一张 `codes`（码的直方图；理想数字化器没有码，只画 `samples_<事例号>`）；`digitizer.plots` 为 `0` 时都不画。

### 种子

采样的随机量（时钟相位 $\varphi$、孔径抖动）和纯噪声道的噪声由 `digitizer` 自己的种子抽取。这个正 31 位整数由主种子、作业号、本环节及上游实际读取的扫描参数和片名派生（见[实验、扫描点与种子](../lifecycle/experiments.md#种子)）。这个种子进入本环节节点的指纹，与 `readout` 的 NGspice 噪声种子独立派生。

### 节点指纹

本环节节点的指纹由 `digitizer` 段里的设置值（`sampling_rate_GSps`、`full_scale_V`、`offset_V` 也在其中，`null` 也算一个取值）、所选数字化器组件的键、`digitizer` 自己的种子、上游 `readout` 节点的节点号，以及纯噪声道所用噪声谱资产的指纹组成。

## 软件实现

- `src/raser/stages/digitizer.py`：本环节的模块，读入 `readout` 节点的波形、`digitizer` 段和组件，按上面的流程调用 `core/digitizer` 的采样与量化，写出数字波形文件和图。函数 `digitized(kwargs, position=None, *, slot=None)` 的设备名取自 `device`，采样率和量程中心分别取自 `sampling_rate_GSps` 和 `offset_V`，满量程取自 `slot` 指定的覆盖值或共用的 `full_scale_V`，画图的事例数取 `plots`，种子取 `seed`，组件内容由 lifecycle 交来（已并入 `config.json` 中 `digitizer.device.<键>` 的覆盖）。`digitizer.plots` 缺失或写 `null` 时，主命令在作业开始前报出完整地址；`digitizer.sampling_rate_GSps` 属于可空设置，在选定真实数字化器组件并构建设置时要求为正数（理想示波器允许为 `null` 以原样透传读出时间箱）；`digitizer.device` 没给或写 `null` 时，主命令同样先报 `config.json has no digitizer.device: it names the digitizer of the experiment`。多位置实验里一个位置一片；上游在这个位置没留下 `readout.<位置>.h5` 时，本片不写文件，记 0 个事例。纯噪声道的列表暂不接：现在每个事例都没有纯噪声道。
- `src/raser/core/digitizer/`：带宽、采样与量化的计算，见[数字化器（`core/digitizer`）](../core/digitizer.md)。

## 接口

### 设置

`config.json` 的 `digitizer` 段有五个通用键。多位置实验还可填写各槽位的满量程覆盖值。“示例里的值”是 `examples/HPK-Si-PiN/signal/config.json` 写的值。未填写的槽位满量程继承共用值，未填写的共用量程键按 `null` 处理。对每个槽位，最终的满量程和共用的量程中心同时为 `null` 时，按上面的规则从波形定量程。理想示波器下 `sampling_rate_GSps` 也可省略（按 `null` 原样透传）。其他必填键缺失时，错误会指出缺失的“段.键”。

| 段.键 | 示例里的值 | 省略时 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `digitizer.device` | `"MXR608A"` | 必填 | 无 | 选用的数字化器组件名，对应 `components/digitizer/<组件名>.json`；也可写成带 `name` 的对象，其余键覆盖组件文件里的同名键 |
| `digitizer.sampling_rate_GSps` | `16` | 真实组件必填，`ideal` 取 `null` | $\text{GS/s}$ | 采样率；真实组件必填且不超过组件的 `max_sampling_rate_GSps`，理想示波器可省略或写 `null`（原样透传） |
| `digitizer.full_scale_V` | `0.04` | `null` | $\text{V}$ | 各槽位共用的满量程，可为 `null` |
| `digitizer.<槽位>.full_scale_V` | — | 继承共用值 | $\text{V}$ | 多位置实验中该器件槽位下所有数字化位置的满量程，可为 `null` |
| `digitizer.offset_V` | `-0.01` | `null` | $\text{V}$ | 作业级量程中心，可为 `null` |
| `digitizer.plots` | `100`（`timeres`、`bmos`、`cflm` 示例为 `0`） | 必填 | 事例（个） | 每个作业画 `samples_<事例号>` 的事例数上限 |

设备的固定参数来自组件文件。在 `config.json` 中，可以把 `digitizer.device` 写成带 `name` 的对象来覆盖固定参数，例如 `{"name": "MXR608A", "bits": 12}`，等于换了一台假想的设备。采样率、满量程和量程中心直接写在 `digitizer` 段。换设备时把 `digitizer.device` 写成新的组件名字符串（或带新 `name` 的对象），原来对象里的覆盖键需一并去掉。各键的名字、单位和含义见[数字化器组件](../components/digitizer.md#键的含义)。示波器的触发条件写在 `trigger` 段（见[触发环节的设置](trigger.md#设置)）。公共运行参数见[命令行接口（`raser`）](../cli.md)，配置分段与扫描见[实验、扫描点与种子](../lifecycle/experiments.md)。

### 读写的文件

- **读：`readout` 节点的 `readout.h5`**（多位置实验里为同节点下的 `readout.<位置>.h5`）：放大后的波形，由[电子学读出环节（`stages/readout`）](readout.md)写出，本环节只读。
- **读：`deposit` 节点的 `deposit.h5`（多位置实验）、纯噪声道列表与噪声谱资产**：多位置实验按 `deposit.h5` 的 `detector`、`e` 两列和能量下限判断各事例哪些槽位未命中；其余纯噪声道列表由上游给出；各输出的噪声谱由 `readout` 算出、作为资产存放，本环节只读。
- **写：`nodes/digitizer/<节点号>/digitizer.h5`**（多位置实验里为同节点下的 `digitizer.<位置>.h5`）：数字波形文件，沿用 `readout.h5` 的稀疏存法，存 `readout.h5` 里存了波形的电极和纯噪声道；多位置实验里每个位置的 `digitizer.<位置>.h5` 含 `deposit` 记录的全部事例，未命中的事例其电极标 `noise_only`。

  | 类别 | 名称 | 形状与类型 | 单位 | 含义 |
  | --- | --- | --- | --- | --- |
  | 属性（`attrs`） | `electrodes` | `(outputs,)`，变长字符串数组 | 无 | 读出通道名，照抄 `readout.h5` |
  | 属性（`attrs`） | `sampling_period` | 标量，`float64` | $\text{s}$ | 采样间隔 $T_s$ |
  | 属性（`attrs`） | `lsb_V` | 标量，`float64` | $\text{V}$ | 每档电压 LSB；理想数字化器为 NaN |
  | 属性（`attrs`） | `offset_V` | 标量，`float64` | $\text{V}$ | 量程中心；理想数字化器为 NaN |
  | 属性（`attrs`） | `range_from` | 标量，字符串 | 无 | 量程的来源，`"config"`、`"waveforms"`、`"ideal"` 或 `"none"`（读回同时缺 `range_from` 与 `range_beyond` 且核心属性齐全有效的旧稀疏文件时视为 `"config"`） |
  | 属性（`attrs`） | `ideal` | 标量，布尔 | 无 | 是否由理想示波器写出、没有码 |
  | 属性（`attrs`） | `range_beyond` | 标量，整数 | 个 | 由波形定量程时，采样极值超出 `lower` 或 `upper` 的事例数；`range_from` 为 `"config"`、`"ideal"` 或 `"none"` 时为 0（读回上述旧稀疏文件时视为 `0`） |
  | 属性（`attrs`） | `bits` | 标量，整数 | 位 | ADC 位数 $N$；理想数字化器为 0 |
  | 属性（`attrs`） | `channels` | 标量，整数 | 个 | 一台设备的通道数；理想数字化器为 0 |
  | 属性（`attrs`） | `pulse_edge` | `(outputs,)`，变长字符串数组 | 无 | 与 `electrodes` 一一对应的脉冲方向，照抄 `readout.h5` |
  | 属性（`attrs`） | `pre_window` | 标量，`float64` | $\text{s}$ | 前段长度，照抄 `readout.h5` |
  | 属性（`attrs`） | `device` | 标量，字符串 | 无 | 所用的数字化器组件名 |
  | 数据集（`datasets`） | `event` | `(events,)`，`int64` | 无 | 事例编号 |
  | 数据集（`datasets`） | `count` | `(events,)`，`int64` | 点 | 该事例每个电极的采样点数 |
  | 数据集（`datasets`） | `stored` | `(events,)`，`int64` | 个 | 该事例存了数字波形的电极数 |
  | 数据集（`datasets`） | `index` | `(sum(stored),)`，`int64` | 无 | 存了的电极在 `electrodes` 中从 `0` 起的下标，按 `stored` 切分到各事例 |
  | 数据集（`datasets`） | `t0` | `(sum(stored),)`，`float64` | $\text{s}$ | 该电极第一个采样点的时刻（$t_0 + \varphi$），已含所属设备的时钟相位，按 `stored` 切分到各事例；同一台设备上的电极取值相同 |
  | 数据集（`datasets`） | `noise_only` | `(sum(stored),)`，`bool` | 无 | 该电极是纯噪声道 |
  | 数据集（`datasets`） | `clipped` | `(sum(stored),)`，`int64` | 点 | 该电极被截在最大或最小码的点数 |
  | 数据集（`datasets`） | `code` | `(sum(stored * count),)`，`int16` | 无 | 按事例和存了的电极依次展开的码，每个电极占所属事例的 `count` 个点；只有真实数字化器 |
  | 数据集（`datasets`） | `voltage` | `(sum(stored * count),)`，`float64` | $\text{V}$ | 按 `code` 的方式展开的电压；只有理想数字化器，属性 `ideal` 为真 |

  码换回电压：$V = (\texttt{code} - 2^{N-1} + 0.5)\cdot\texttt{lsb\_V} + \texttt{offset\_V}$（单位 $\text{V}$），其中 $N$ 为属性 `bits`；每个存了波形的电极第 $k$ 个点（从 `0` 起）的标称时刻为该电极对应的 `t0` $+ k\cdot$`sampling_period`（单位 $\text{s}$）。第 $i$ 个事例（从 `0` 起）的码从 `code` 里前 $i$ 个事例 `stored * count` 之和处起，依次是该事例 `index` 所列各电极的 `count` 个点。
- **写：本环节的图**：`samples_<事例号>` 和 `codes`（`codes` 只有真实数字化器），放在本环节节点的 `plots/` 里，样式见[出图](../supports/figures.md)。
- **写：`nodes/digitizer/<节点号>/node.json`**：记下本环节的输入、代码版本和运行状态。写到一半的节点带 `.part` 后缀，写完才改成正式的名字。
- **写：这一代的 `points/<代>/points.json` 与 `points/<代>/<点名>/digitizer/<作业号>`**：参数表记各点 `digitizer` 用的节点号；视图软链接指向 `../../../../nodes/digitizer/<节点号>`。只跑到本环节的命令不发布这一代；跑完整条链发布后，同样的内容经 `points/latest/` 查看。
