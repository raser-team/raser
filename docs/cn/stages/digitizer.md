# 数字化环节（`stages/digitizer`）

`digitizer` 是仿真链的第 5 个环节，排在[电子学读出环节（`stages/readout`）](readout.md)之后、[触发环节（`stages/trigger`）](trigger.md)之前，命令是 `raser digitizer`（短命令 `raser digi`）。它读 `readout` 节点里放大后的波形、`config.json` 的 `digitizer` 段，以及 `digitizer` 段选用的[数字化器组件（`components/digitizer`）](../components/digitizer.md)，即一台示波器或数字化板的设置。它让每个电极的波形依次经过设备的模拟带宽、采样和量化，得到每个事例整段的数字波形，计算交给[数字化器（`core/digitizer`）](../core/digitizer.md)。数字波形写进本环节的节点 `nodes/digitizer/<节点号>/`，由视图 `[points/<点名>/]digitizer/[<作业号>/]` 指向，交给 `trigger`。真实设备里属于模拟带宽、采样、量化的事都归这里。

## 行为

### 跑到数字化

`raser digitizer` 在当前文件夹或给定路径的实验上跑到 `digitizer`，缺的上游自动补上：

```bash
raser digitizer [路径]
raser digi [路径]
```

不给路径就是当前文件夹，给了就是相对或绝对路径。上游的 `field`、`deposit`、`current`、`readout` 节点指纹相同就复用，不管它们是在哪个点、哪次运行里算出来的；缺的按链的顺序先算。`digitizer` 节点同样按指纹复用。代码版本和节点记录的不一致时，只给一条提示，结果照常复用。节点、参数表与复用见[片与重跑](../lifecycle/slices.md)。

### 换设备与改面板设置

`digitizer` 段的 `device` 选用一台设备，设备的固定参数来自组件文件。默认模板的 `full_scale_V` 和 `offset_V` 为 `null`（按波形自动定量程）；要改为固定量程（例如满量程 `0.08 V`、量程中心 `-0.02 V`），在 `config.json` 的 `digitizer` 段同时给出 `full_scale_V` 和 `offset_V` 后再运行：

```bash
raser digi
```

改的是 `digitizer` 用到的设置，所以得到新的 `digitizer` 节点；常规情况下 `readout` 及更早的节点指纹不变，照常复用。`digitizer` 段是分析参数，不展开扫描（其中的列表仍是参数自身值，不是扫描）；在 `config.json` 中改写一个值并带上同一个 `--seed` 重跑，常规情况下已经测到的事例复用，只重做 `digitizer` 及之后的环节；例外是启用[惰性预筛](../bench/timeres.md#惰性预筛)的 `timeres`，修改 `digitizer.dut`（或公共 `digitizer` 设置）会同时重算排在其后的 `current.ref`、`readout.ref` 与 `digitizer.ref`（见[实验、扫描点与种子](../lifecycle/experiments.md)）。

### 按槽位设置满量程和量程中心

在多位置实验中，`digitizer.full_scale_V` 是各槽位共用的满量程。要覆盖某个槽位，在 `config.json` 的 `digitizer` 段填写 `"<槽位>.full_scale_V"`。例如 `pimg` 的 `"tracker.full_scale_V": 0.08` 作用于 `tracker` 的所有跟踪层中运行数字化的位置。键中的名称取自实验的器件槽位表，如 `tracker`。量程中心同理：`digitizer.offset_V` 是共用值，`"<槽位>.offset_V"` 覆盖某个槽位，名称同样取自器件槽位表，写了不存在的槽位名时报错。两个键按键逐个继承：槽位键没写就取共用键的值，写了（包括显式 `null`）就用槽位键的值。成对要求作用在每个槽位最终生效的那一对上：两者都是数时为固定量程，都是 `null` 时真实设备由波形定、[理想示波器](#理想示波器)不定量程，一个数一个 `null` 是错误。槽位键的值既不是数也不是 `null`（如 `false`、字符串）同样是错误；这些错误，以及数值不合要求（如满量程不为正）和理想示波器下给了数的错误，都写出实际给值的键，来自槽位时是 `digitizer.<槽位>.<键>`，不只写共用键。例如共用值为 `(0.04, -0.01) V`、槽位两个键都写 `null` 时由波形定；共用两个键都留空、槽位写 `(0.012, 0.005) V` 时是固定量程；共用 `(0.04, -0.01) V` 而槽位只写 `offset_V` 为 `0.005` 时是 `(0.04, 0.005) V`。各位置的数字化切片在量化和计算节点指纹时读取所属槽位的覆盖值。

多位置实验中，参与数字化的槽位若与 `digitizer` 段名或其中的通用键同名，建立工作流时报错并指出有冲突的键名（`<槽位>.offset_V` 与 `<槽位>.full_scale_V` 共用这一槽位名检查）。

### 量程留空

槽位生效的满量程和量程中心（取值规则见[按槽位设置满量程和量程中心](#按槽位设置满量程和量程中心)）都是数时，位置按它们量化，量程不留空，`range_from` 为 `"config"`。真实设备上生效的两者都为 `null` 时，命令行流水线按作业调用 `digitized`，由本节点全部事例的采样值定一次量程，指定 `together` 时同一作业的这些位置按事例号合并极值，共用一套量程，同一扫描点的每个作业各定自己的 `lsb_V` 和 `offset_V`；若直接调用本模块的点级入口 `digitized_point`，它会为每个作业收集各自的其他位置供窗并按序传给低层函数 `resolve_point_range(..., others_per_file=...)`，由同一扫描点全部作业的全部事例定一次共享量程，各作业写同一组 `lsb_V` 和 `offset_V`；直接调用低层 `resolve_point_range` 时仅计算量程，需由调用方按需显式传入逐文件对齐的 `others_per_file`（点级入口尚未接入命令行单作业调度，不复用临时文件而在写出时按同种子重采）。先按主循环同样的参数和种子把每个事例的全部电极（含已存波形以及未存电极与 `others` 补窗的纯噪声道）采样一遍，逐作业与 `together` 路径顺手写入作业本地自动解链的临时文件供写出阶段直接复用，取每个事例全部电极上的最大值 $M_i$ 和最小值 $m_i$。量程直接取全部采样极值：

$$\text{upper} = \max_i M_i,\qquad \text{lower} = \min_i m_i$$

程序根据[全部采样极值](../core/digitizer.md#量程由波形定)确定所需跨度，满量程向上取标准档位，中心按满量程的 1/20 四舍五入。若有样本会削顶或量化码越界，程序将满量程升一档并重新计算中心。定好后打印一行：逐作业调用打印 `<digitizer.h5 路径>: range from the waveforms: <lower> V to <upper> V; <n> of <N> events go beyond it`，`together` 路径每个实际执行的位置打印 `<digitizer.h5 路径>: range from the waveforms of <M> positions: <lower> V to <upper> V; <n> of <N> events go beyond it`，点级入口 `digitized_point` 为整个点打印 `the scan point: range from the waveforms: <lower> V to <upper> V; <n> of <N> events go beyond it`，其中全采样极值下 $n$ 为 `0`，$N$ 是定了量程的事例数。该行打印的 $n$ 写入文件属性 `range_beyond`。实际超出 ADC 端码的采样点会被截断，逐电极的截断点数写入 `clipped`。数字波形文件的属性 `range_from` 记量程的来源：`"waveforms"` 表示由波形定，`"config"` 表示在 `config.json` 里给出，`"none"` 表示没有可采样事例、量程未定。下游按各自文件的 `lsb_V`、`offset_V` 把码换成电压（trigger 和 reconstruction 都用所读文件的属性换算），不同作业的码不直接比较。只写 `null` 一个、另一个给数，是错误。波形全平（`upper` 等于 `lower`）、跨度窄到浮点数无法把 `upper`、`lower` 分别放进最高码和码 0、`maxima` 或 `minima` 含非有限值、某个最小值大于其最大值、事例的采样点少于 2 个都报错；全平和窄跨度的报错要求把量程写进该槽位实际生效的两个键，来自槽位时是 `digitizer.<槽位>.full_scale_V` 和 `digitizer.<槽位>.offset_V`，否则是 `digitizer.full_scale_V` 和 `digitizer.offset_V`。没有任何可采样事例时照常写出文件，`lsb_V`、`offset_V` 写 NaN，`range_from` 写 `"none"`，逐作业打印 `<digitizer.h5 路径>: no waveform, the range stays unset`（`together` 路径打印 `<digitizer.h5 路径>: no waveform in the positions together, the range stays unset`，点级入口打印 `the scan point has no waveform, the range stays unset`）。

### 理想示波器

选[数字化器组件](../components/digitizer.md) `ideal` 得到不带仪器痕迹的基线。`"device": "ideal"`，每个槽位最终生效的 `full_scale_V` 和 `offset_V` 都为 `null`（按[按槽位设置满量程和量程中心](#按槽位设置满量程和量程中心)的规则选值，共用键给数而槽位两个键显式写 `null` 也可以），`sampling_rate_GSps` 留 `null` 时 `readout` 的时间箱原样透传，写正数时按它重采样但不限带宽、无抖动、无时钟相位。全程不裁剪不量化，文件存 `voltage`（`float64`）而不存 `code`，`range_from` 写 `"ideal"`。触发环节两种布局都能读；理想数字化器上 5σ 自动电平会被拒绝，所以通常配 `trigger.mode = "all"`。量程留空时的那两行提示也不出现：理想数字化器没有有限量程可定。

### 一个事例整段数字化

`digitizer` 对每个事例的整段波形采样、量化，`readout` 节点里的事例全部写进数字波形文件。记录窗就是上游波形的长度，示波器只定采样率。超出满量程的点截在最大或最小码，每个电极被截的点数记在文件里。

### 纯噪声道

两类道没有 `readout` 存下的波形，由 `digitizer` 按该道电子学的噪声谱直接在采样点上抽出噪声并量化，得到它的数字波形：一类是某事例里 `readout` 没存的电极（最大摆幅不到该事例最大摆幅的 `1e-3`，见[电子学读出环节](readout.md)），不另设能量 cut；另一类是多位置实验里在该事例未命中的槽位（没有沉积步，或沉积能量低于该槽位的能量下限 `deposit.<槽位>.edep_min`，没设时取 `deposit.edep_min`），它的全部电极。两类都不看在不在触发条件里（触发条件里的道照样拿这条纯噪声波形去过阈值，噪声造成的假触发自然出现）。前一类由本环节比对 `readout` 存了哪些电极判断；后一类由 `current` 按沉积判断、不写这个槽位的这个事例，本环节把别的位置的 `readout` 里有、本位置的 `readout` 里没有的事例补成纯噪声窗。一个事例都没命中的槽位，`current`、`readout` 照样写出不含事例的文件，`readout` 的文件存着噪声谱。噪声谱由 `readout` 算出、写在它的文件里（含电缆），与它给信号道加的噪声是同一个谱。式子和判断函数见[数字化器（`core/digitizer`）](../core/digitizer.md#纯噪声道)。

## 规则

### 执行流程

1. **读入**：读 `readout` 节点的波形文件、`digitizer` 段的设置（采样率、量程和量程中心也在这里），以及 `digitizer.device` 指定的数字化器组件。组件按名字查找：project 文件夹里自己的组件优先，找不到再到组件库找。
2. **分组与相位**：一台设备的所有通道共用一个采样时钟。`readout.h5` 属性 `electrodes` 里的通道数多于组件的 `channels` 时，按 `electrodes` 的顺序每 `channels` 个分为一组，每组一台同型号设备，各台的时钟相位各自抽取。
3. **带宽与采样**：按组件的 `response`（`"brickwall"` 或 `"none"`）限带宽，在采样时刻 $t_k = t_0 + \varphi + k\,T_s + \delta_k$ 按带限插值取电压（$\text{V}$）：$t_0$ 为 `readout.h5` 里该事例的 `t0`（$\text{s}$），$T_s = 10^{-9}/$`digitizer.sampling_rate_GSps`（$\text{s}$），$\varphi$ 在 $[0, T_s)$ 上均匀分布，$\delta_k$ 是均方根为 `aperture_jitter_ps`（$\text{ps}$）的高斯孔径抖动。每个电极取 $\lfloor n_{\text{bin}}\,\Delta t / T_s \rfloor$ 个点（$n_{\text{bin}}$、$\Delta t$ 为该事例 `readout` 波形的箱数和箱宽）。式子见[数字化器（`core/digitizer`）](../core/digitizer.md)。
4. **量化**：$\text{LSB} = $`digitizer.full_scale_V`$/2^N$（$\text{V}$，多位置实验中取该位置所属槽位生效的满量程，即 `digitizer.<槽位>.full_scale_V`，没写则取共用键），$N$ 为组件的 `bits`；码 $= \lfloor(V - $`digitizer.offset_V`（多位置实验中取所属槽位生效的量程中心，即 `digitizer.<槽位>.offset_V`，没写则取共用键）$)/\text{LSB}\rfloor + 2^{N-1}$，截到 $[0,\ 2^N - 1]$。每个电极被截的点数逐个记下。
5. **纯噪声道**：该事例列为纯噪声的道按其噪声谱资产抽出采样点上的噪声，再量化；点数和时钟相位与同一事例的其他道相同。多位置实验里，某槽位在某个事例未命中时，该槽位的全部电极均列为纯噪声道：窗的起点 `t0` 和长度取有这个事例的第一个别的位置（按片名排序）的窗，时钟相位由本位置的种子抽。写完后给每个电极记下数字化后噪声的均方根 $\sigma$ 和相邻两采样的相关系数 $\rho$：$\sigma^2 = \int S\,df$，$\rho = \int S \cos(2\pi f T_{\text{s}})\,df / \sigma^2$（Wiener–Khinchin），$S$ 是按本数字化器带宽和折叠采样后的噪声功率谱，$T_{\text{s}}$ 是采样周期；积分按抽噪声的 FFT 频点求和，直流格的频率取 0，最后一格取奈奎斯特频率；没有噪声功率的电极 $\sigma = 0$、$\rho = 1$。
6. **写出**：把数字波形文件 `digitizer.h5` 和本环节的图写进 `digitizer` 节点（多位置实验里每个位置的 `digitizer.<位置>.h5` 含任一位置的 `readout` 里有的全部事例，未命中的事例其电极标 `noise_only`）。图有两种：前 `digitizer.plots` 个存了波形的事例各一张 `samples_<事例号>`（带宽滤波后的模拟波形叠上数字化后的样点），以及真实数字化器每个节点一张 `adc_code`（各通道码的直方图；理想数字化器没有码，只画 `samples_<事例号>`）；`digitizer.plots` 为 `0` 时都不画。

### 种子

采样的随机量（时钟相位 $\varphi$、孔径抖动）和纯噪声道的噪声由 `digitizer` 自己的种子抽取。这个正 31 位整数由主种子、作业号、本环节及上游实际读取的扫描参数和片名派生（见[实验、扫描点与种子](../lifecycle/experiments.md#种子)）。这个种子进入本环节节点的指纹，与 `readout` 的 NGspice 噪声种子独立派生。

### 节点指纹

本环节节点的指纹由 `digitizer` 段里的设置值（`sampling_rate_GSps`、`full_scale_V`、`offset_V` 也在其中，`null` 也算一个取值）、所选数字化器组件的键、`digitizer` 自己的种子、上游 `readout` 节点的节点号组成；多位置实验里是全部位置的 `readout` 节点，未命中事例的窗来自它们。

## 软件实现

- `src/raser/stages/digitizer.py`：本环节的模块，读入 `readout` 节点的波形、`digitizer` 段和组件，按上面的流程调用 `core/digitizer` 的采样与量化，写出数字波形文件和图。函数 `digitized(kwargs, position=None, *, slot=None, together=None, donor_windows_of=None, screen_by=None, coincidence_positions=None)` 的设备名取自 `device`，采样率取自 `sampling_rate_GSps`，量程中心和满量程按键逐个取自 `slot` 指定的覆盖值，没有覆盖就取共用的 `offset_V`、`full_scale_V`，画图的事例数取 `plots`，种子取 `seed`，组件内容由 lifecycle 交来（已并入 `config.json` 中 `digitizer.device.<键>` 的覆盖）。`digitizer.plots` 缺失或写 `null` 时，主命令在作业开始前报出完整地址；`digitizer.sampling_rate_GSps` 属于可空设置，在选定真实数字化器组件并构建设置时要求为正数（理想示波器允许为 `null` 以原样透传读出时间箱）；`digitizer.device` 没给或写 `null` 时，主命令同样先报 `config.json has no digitizer.device: it names the digitizer of the experiment`。多位置实验里一个位置一片，别的位置的读出文件作为 `others` 交给 `core/digitizer` 的 `write_digitized`，由它补未命中事例的窗；启用惰性预筛（如 `timeres`）时，先运行槽位经 `donor_windows_of` 由 `stages/readout.py:donor_windows_from_deposits` 构造延迟槽位的 `DonorWindows` 供窗元数据，延迟槽位经 `screen_by` 仅接收通过预筛事例的供窗（避免把被跳过的命中事例误补为纯噪声窗，并在 `deposit` 含该槽位未命中事例且本文件非空、上游有噪声谱时经 `force_noise_stats=True` 与 `extra_noise_counts` 保留涵盖全部应有窗长的噪声统计属性）；上游在这个位置没留下 `readout.<位置>.h5` 时本片不写文件、记 0 个事例。别的位置有而本位置没有的事例，或有事例没存全部电极时，`write_digitized` 取 `readout` 文件的 `noise_frequency`、`noise_density` 给没存的电极抽噪声，并写 `noise_rms_V`、`noise_count`、`noise_correlation`、`noise_baseline_rms_V`；每个事例都存了全部电极、又有别的位置的全部事例时不读噪声谱，也不写这四个属性（读出关了噪声时也是这样）。两个位置都没命中的事例没有窗，它们的偶然符合率由 `analysis` 按噪声谱算（见 [`core/analysis`](../core/analysis.md#噪声假-hit)）。 `together` 给出同作业共用量程的位置，各位置用自己切片的种子采样。
- `src/raser/core/digitizer/`：带宽、采样与量化的计算，见[数字化器（`core/digitizer`）](../core/digitizer.md)。

## 接口

### 设置

`config.json` 的 `digitizer` 段有五个通用键。多位置实验还可填写各槽位的满量程和量程中心覆盖值。“示例里的值”是 `HPK-Si-PiN/signal/config.json` 写的值。未填写的槽位满量程继承共用值，未填写的共用量程键按 `null` 处理。槽位键各自独立：没写就继承共用键，写了（包括显式 `null`）就用槽位键。每个槽位生效的满量程和量程中心都为 `null` 时，真实设备按上面的规则从波形定量程，理想示波器不定量程；都为数时是固定量程，理想示波器下报错。理想示波器下 `sampling_rate_GSps` 也可省略（按 `null` 原样透传）。其他必填键缺失时，错误会指出缺失的“段.键”。

| 段.键 | 示例里的值 | 省略时 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `digitizer.device` | `"MXR608A"` | 必填 | 无 | 选用的数字化器组件名，对应 `components/digitizer/<组件名>.json`；也可写成带 `name` 的对象，其余键覆盖组件文件里的同名键 |
| `digitizer.sampling_rate_GSps` | `16` | 真实组件必填，`ideal` 取 `null` | $\text{GS/s}$ | 采样率；真实组件必填且不超过组件的 `max_sampling_rate_GSps`，理想示波器可省略或写 `null`（原样透传） |
| `digitizer.full_scale_V` | `null` | `null` | $\text{V}$ | 各槽位共用的满量程，可为 `null` |
| `digitizer.<槽位>.full_scale_V` | — | 继承共用值 | $\text{V}$ | 多位置实验中该器件槽位下所有数字化位置的满量程，可为 `null`；写了（包括 `null`）就覆盖共用值 |
| `digitizer.offset_V` | `null` | `null` | $\text{V}$ | 作业级量程中心，各槽位共用，可为 `null` |
| `digitizer.<槽位>.offset_V` | — | 继承共用值 | $\text{V}$ | 多位置实验中该器件槽位下所有数字化位置的量程中心，可为 `null`；写了（包括 `null`）就覆盖共用值 |
| `digitizer.plots` | `100`（`timeres`、`cflm` 示例为 `0`，`bmos` 示例为 `1`） | 必填 | 事例（个） | 每个作业画 `samples_<事例号>` 的事例数上限 |

设备的固定参数来自组件文件。在 `config.json` 中，可以把 `digitizer.device` 写成带 `name` 的对象来覆盖固定参数，例如 `{"name": "MXR608A", "bits": 12}`，等于换了一台假想的设备。采样率、满量程和量程中心直接写在 `digitizer` 段。换设备时把 `digitizer.device` 写成新的组件名字符串（或带新 `name` 的对象），原来对象里的覆盖键需一并去掉。各键的名字、单位和含义见[数字化器组件](../components/digitizer.md#键的含义)。示波器的触发条件写在 `trigger` 段（见[触发环节的设置](trigger.md#设置)）。公共运行参数见[命令行接口（`raser`）](../cli.md)，配置分段与扫描见[实验、扫描点与种子](../lifecycle/experiments.md)。

### 读写的文件

- **读：`readout` 节点的 `readout.h5`**（多位置实验里为同节点下的 `readout.<位置>.h5`）：放大后的波形，由[电子学读出环节（`stages/readout`）](readout.md)写出，本环节只读。
- **读：别的位置的 `readout.<位置>.h5`（多位置实验）**：本位置的读出里没有、别的位置里有的事例是本位置未命中的事例，窗取别的位置的；本位置各输出的噪声谱取自本位置读出文件的 `noise_frequency`、`noise_density`。
- **写：`nodes/digitizer/<节点号>/digitizer.h5`**（多位置实验里为同节点下的 `digitizer.<位置>.h5`）：数字波形文件，沿用 `readout.h5` 的稀疏存法，每个事例存全部电极，`readout.h5` 里没存波形的是纯噪声道；多位置实验里每个位置的 `digitizer.<位置>.h5` 含任一位置的 `readout` 里有的全部事例，未命中的事例其电极标 `noise_only`。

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
  | 属性（`attrs`） | `noise_rms_V` | `(outputs,)`，`float64` | $\text{V}$ | 各电极数字化后噪声的均方根 $\sigma$ |
  | 属性（`attrs`） | `noise_count` | `(lengths,)`，`int64` | 采样点 | 文件里各窗的长度，每种一个 |
  | 属性（`attrs`） | `noise_correlation` | `(lengths, outputs)`，`float64` | 无量纲 | 每种窗长、各电极噪声相邻两采样的相关系数 $\rho$ |
  | 属性（`attrs`） | `noise_baseline_rms_V` | `(lengths, outputs)`，`float64` | $\text{V}$ | 每种窗长、各电极噪声在脉冲前窗口内的均值（基线）的标准差 $\sigma_b$ |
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
- **写：本环节的图**：`samples_<事例号>` 和 `adc_code`（`adc_code` 只有真实数字化器），放在本环节节点的 `plots/` 里，样式见[出图](../supports/figures.md)。
- **写：`nodes/digitizer/<节点号>/node.json`**：记下本环节的输入、代码版本和运行状态。`digitizer` 采用节点版本 `6`（满量程与中心分档），版本 `5` 的自动量程计入含纯噪声窗在内的全部采样极值，版本 `4` 的自动量程未计入纯噪声窗，版本 `3` 没有 `noise_baseline_rms_V`，版本 `2` 的 `noise_correlation` 不分窗长、取 64 个采样的窗的频格，版本 `1` 的 `noise_correlation` 取的是频格两边界的中点，版本 `0` 的节点没有它，都重算。写到一半的节点带 `.part` 后缀，写完才改成正式的名字。
- 完整运行发布后，从 `digitizer/` 查看该环节的结果，扫描时使用 `points/<点名>/digitizer/`。只有多个作业才在环节下按作业号分目录。只运行到本环节时，程序保留原有的公开视图。
