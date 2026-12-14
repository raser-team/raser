# 统计分析环节（`stages/analysis`）

`src/raser/stages/analysis/` 是仿真链的第八个环节，命令是 `raser analysis`（短别名 `raser ana`），由[命令行接口（`raser`）](../cli.md)分发。它读取同一扫描点上[能量沉积环节（`stages/deposit`）](deposit.md)、[载流子输运与感应电流环节（`stages/current`）](current.md)与[事件重建环节（`stages/reconstruction`）](reconstruction.md)的节点，调用[统计分析（`core/analysis`）](../core/analysis.md)计算电荷收集效率、能量分辨率估计量、脉冲时间分辨、基于作业级事件表的朗道拟合、分箱定时高斯拟合、多电极团簇大小统计，以及多电极条形器件的一维重心、空间残差、Turchetta $\eta$ 位置修正与二维 $\eta$ 校准图。每个扫描点的结果是一个 `analysis` 节点，从视图 `points/latest/<点名>/analysis` 查看；跨扫描点的汇总表和趋势图写在 `<实验文件夹>/analysis/` 下。结果的存放方式见[架构总纲](../architecture.md#结果)。

## 行为

### 运行

`raser analysis [路径]` 在当前文件夹或给定路径的实验上跑到 `analysis`，缺的上游自动补上。`raser signal` 等测试命令跑完整条链，`analysis` 是最后一步。

下面的例子先用 `raser new --from HPK-Si-PiN work/my-PiN` 复制示例，把副本 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`，每点跑 `2` 个作业；再以同样的作业数和种子单独重跑一次统计分析：

```bash
raser signal my-PiN -s 2 --seed 1
raser analysis work/my-PiN/signal -s 2 --seed 1
```

实验文件夹是 `work/my-PiN/signal`。链上的 `digitizer` 把每个作业的波形采样、量化，写出 `digitizer.h5`；`trigger` 按幅度阈值把越过阈值的事例号写进 `trigger.h5`，只有这些事例进入 `reconstruction`。第二条命令的上游节点指纹和原来相同，全部复用；`analysis` 节点指纹也相同时同样复用。每个点写完后打印它的 `result.json` 路径；样本不足时，先打印缺了哪项结果及原因。

### 单点统计与分布图

每个扫描点汇总测的是同一件事的全部已完成作业，不论种子、每个作业的事例数和 `plots`，规则见[片与重跑](../lifecycle/slices.md)。程序先算有对进入漂移（`sensitive_pairs > 0`）的事例的电荷收集效率（这样的事例不少于 `2` 个时画出 `efficiency.png`、`efficiency.pdf`）。再从各选中事例的团簇种子电极读取定时量与最早沉积时刻 `truth`，写入 `events.h5`，画出 `amplitude.png`、`amplitude.pdf`。最后对 `ToA`、`CoG` 与各 `CFD*` 通道计算 `time - truth` 的核心宽度，画出 `time_difference` 与 `resolution_of_fraction`，各有 `.png`、`.pdf`。

样本不足时作业照常完成：效率不足 `2` 个事例、全点 `0` 事例，或任一时间通道有效样本不足 `20` 个，原因写进 `result.json` 对应的 `error` 字段，相应的图跳过。某个作业在 `deposit` 里录得 `0` 个事例时，它的下游环节随之跳过，统计时也跳过它。

每个点还对收集电荷与读出幅度各算两个能量分辨率估计量（式见[统计分析](../core/analysis.md#能量分辨率估计量)），写入 `result.json` 的 `energy_resolution`：全体样本的 FWHM/均值 `resolution`，和只取中位数 ± 5 σ_MAD 以内核心样本的 FWHM/均值 `core_resolution`，其中 σ_MAD = 1.4826 × 中位绝对偏差，系数 `5` 无出处。收集电荷取全部记录事例各电极净电荷代数和的绝对值，不依赖重建；读出幅度取选中事例的 `amplitude`，已扣基线，且只含不低于幅度阈值的事例，分布在下端被阈值截去。样本不足 `2` 个，或过半样本等于中位数使核心无法确定时，该量只写 `events` 与 `error`，不影响其余结果，也不进入点结束时打印的缺项说明。每点还把全部记录事例在灵敏层内的沉积能量（各沉积步 `e` 之和）的事例数、平均值与样本标准差（`ddof=1`，$\text{MeV}$）写入 `result.json` 的 `deposited_energy`；事例不足 `2` 个时只写 `events` 与 `error`。

每点另直接从事件表及上游文件读取列调用[统计分析](../core/analysis.md#波形统计量与位置校准)的 `waveform_stats`，不再经 `InputWaveform` 逐事例重扫波形：对记录事例收集电荷 `charge`（$\text{fC}$）及选中事例的主瓣积分面积 `area`（$\text{mV}\cdot\text{ns}$）、读出幅度 `amplitude`（$\text{mV}$，多电极取团簇成员之和）与过阈时间 `ToT`（$\text{ns}$，团簇成员之和）做 `100` 箱朗道拟合，写入 `result.json` 的 `landau` 并画出 `landau_charge`、`landau_area`、`landau_amplitude`、`landau_tot`；对 `ToA`、`CoG` 与 `CFD*` 的 `time - truth` 做分箱 ROOT 高斯拟合，写入 `timing.binned_times` 并画出 `binned_time_difference`；多电极器件画出团簇大小直方图 `cluster_size` 并写 `clusters`。分箱拟合有效样本不足 `20` 个、零展宽或拟合失败/发散超界时，该子项只写 `events` 与 `error` 并跳过对应图。多电极条形器件（`device.is_strip` 且不少于 `2` 根读出条）联立 `deposit.h5` 的能量加权（激光 `e == 0` 时取 `pairs` 加权）真值横坐标与读出条中心坐标（[统计分析](../core/analysis.md#波形统计量与位置校准)式 (11a)–(11b)），对 `amplitude`、`area`、`ToT` 三种权重画出每条 `10` 子箱的一维重心分布 `gravity_center_<权重>`、重心空间残差高斯拟合 `gravity_center_error_<权重>`、Turchetta $\eta$ 修正后残差高斯拟合 `eta_corrected_error_<权重>`（写入 `spatial_resolution`，修正子项标 `in_sample: true`；真值不足 `5` 个相异偏移组、圆周覆盖弧长不足 `0.5` 条距或重建中心无单元内展宽时不作修正并写原因）及等间距条的二维 $\eta$ 位置校准图 `eta_calibration_<权重>`，各图均有 `.png`、`.pdf`、`.root`，文件名里的 `ToT` 写作 `tot`。

多位置定时实验里，对每个被 `trigger` 记录的事例、每个槽位，按 `digitizer` 的 `noise_only` 标记分两类：**S**（signal，该槽位在这个事例命中，波形里有信号）和 **B**（background，该槽位在这个事例是纯噪声道，它过阈值靠的是噪声）。`result.json` 的 `timing` 里，对每个槽位写 `signal`（S 的事例数）与 `noise_only`（B 的事例数）；对每个定时通道的槽位间时间差 $\Delta t = t_{\text{DUT}} - t_{\text{ref}}$，分别给出“两个槽位都是 S 的事例”与“全部被记录事例（S + B）”两套核心宽度、`sigma68` 和拟合误差；相对真实沉积时刻的时间差只对 S 有定义（B 没有 `truth`），只用 S。`events.h5` 每个槽位加一列 `noise_only`（`bool`），`time_difference` 图里 $\Delta t$ 的每个子图叠画 S + B（全部被记录事例）、S、B 三条分布，图例写各自事例数，拟合曲线画 S 的。

在上面的例子中（每点 `2` 个作业、共 `100` 个事例），两个点的 `result.json` 关键结果如下；这些数字是收集效率分母仍取全部对数 `pairs` 时的历史结果，现在的分母 `sensitive_pairs` 下效率会变高、样本可能少几个事例：

- `200 V`（`work/my-PiN/signal/points/latest/voltage_200/analysis/result.json`）：全部 `100` 个事例的电荷收集效率 `mean = 0.9341`（`0.9340594905887982`）、`mean_error = 0.01479`、`spread = 0.1479`；其中 `98` 个由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5`，这 `98` 个里找到不低于 `10 mV` 幅度阈值的团簇种子的选中事例 `65` 个（`polarity = -1.0`），`ToA` 经 `3` 轮迭代在窗口内保留 `55` 个事例得 `sigma = 96.41 ps`（`9.6413e-11 s`）、`sigma68 = 92.90 ps`，`CFD30` 得 `sigma = 41.49 ps`、`sigma68 = 33.18 ps`。
- `100 V`（`work/my-PiN/signal/points/latest/voltage_100/analysis/result.json`）：`100` 个事例的收集效率 `mean = 0.9261`（`0.92611169437806`）、`mean_error = 0.01754`、`spread = 0.1754`；选中事例 `60` 个，`CFD30` 得 `sigma = 50.80 ps`、`sigma68 = 47.22 ps`。

`200 V` 点的三张分布图如下，是 `work/my-PiN/signal/points/latest/voltage_200/analysis/plots/` 里的 `efficiency.png`、`amplitude.png` 和 `time_difference.png`：

![HPK-Si-PiN 电荷收集效率分布](../../images/analysis/efficiency-HPK-Si-PiN.png)

`200 V` 下 `100` 个事例的电荷收集效率分布直方图，虚线标出平均收集效率 `0.9341`。

![HPK-Si-PiN 脉冲幅度分布](../../images/analysis/amplitude-HPK-Si-PiN.png)

`200 V` 下 `65` 个选中事例（被 `trigger` 记录且团簇种子幅度不低于 `10 mV`）的脉冲幅度分布直方图，虚线标出幅度阈值；图例 `65 of 98 events` 中 `65` 是选中数，`98` 是 `100` 个事例中由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5` 的事例数。

![HPK-Si-PiN 时间差分布与截断高斯拟合](../../images/analysis/time-difference-HPK-Si-PiN.png)

`200 V` 下 `ToA`、`CoG` 与 `CFD10`–`CFD90` 相对 `truth` 的时间差分布、拟合窗口阴影与截断高斯拟合曲线。

### 跨扫描点汇总与趋势图

有结果的扫描点多于 `1` 个时，程序在跨点的 `across` 节点 `nodes/across/<节点号>/` 里写出 `points.json`，这一代视图里的 `analysis` 链到它，最近一次完整运行的经固定软链接 `<实验文件夹>/analysis` 查看。它只保留各点之间取值不同的扫描选项，并汇集每点的效率与时间分辨。取值不同的扫描选项恰好只有 `1` 个、且取值都是非布尔数值时，再按该变量升序画出左右双图 `trend.png`、`trend.pdf`。

上面的例子写出的 `work/my-PiN/signal/analysis/points.json` 节选如下（`CoG` 与 `CFD10`–`CFD90` 通道结构与 `ToA` 相同，此处略去）：

```json
[
  {
    "point": "voltage_100",
    "field.voltage": 100,
    "events": 100,
    "efficiency": 0.92611169437806,
    "efficiency_error": 0.017539211110076437,
    "selected": 60,
    "ToA": {
      "sigma68": 1.2887025227254873e-10,
      "sigma": 1.4017925186445982e-10,
      "sigma_error": 2.3932015350134113e-11
    }
  },
  {
    "point": "voltage_200",
    "field.voltage": 200,
    "events": 100,
    "efficiency": 0.9340594905887982,
    "efficiency_error": 0.01479325148371303,
    "selected": 65,
    "ToA": {
      "sigma68": 9.290190663006142e-11,
      "sigma": 9.641324900096915e-11,
      "sigma_error": 1.4197379693951387e-11
    }
  }
]
```

下面另附一次独立运行（用 `raser new --from HPK-Si-PiN work/my-PiN` 复制示例，仅改 `field.voltage` 为 `[100, 200]`、保持默认每点 `1` 个作业 `200` 事例，运行 `raser signal my-PiN --seed 12345`，并非上面 `400` 事例 `--seed 1` 的 `points.json` 节选）得到的 `work/my-PiN/signal/analysis/trend.png`：

![HPK-Si-PiN 电荷收集效率与时间分辨随偏压变化](../../images/analysis/trend-HPK-Si-PiN.png)

`100 V` 与 `200 V` 两个偏压点（每点 `200` 事例、`--seed 12345`）的电荷收集效率（左：`0.9423 ± 0.0087` 与 `0.9430 ± 0.0087`）与各 `CFD` 通道时间分辨（右：`CFD30` 为 `44.8 ps` 与 `32.3 ps`；浅灰竖虚线标出真实偏压，各通道在其两侧对称横向错开以缓解误差棒横向叠压）对比图。

在前述 `trend.png` 的触发条件（单一数值扫描变量且多于 `1` 个有结果的点）下，还写出 `energy_resolution.png`、`energy_resolution.pdf`：左图收集电荷、右图读出幅度，各画 `resolution`（黑色圆点实线）与 `core_resolution`（蓝色方点虚线）随扫描变量的变化。前文 `400` 事例示例的 `points.json` 每行也带 `energy_resolution`，节选中未列出。

有结果的扫描点多于 `1` 个时，另写出两张各点叠画的图，一点一条曲线：`currents.png`、`currents.pdf` 是该点全部记录事例的平均感应电流随时间的曲线；`deposited_energy.png`、`deposited_energy.pdf` 是该点全部记录事例在灵敏层内沉积能量的直方图，各点用同一组 `60` 个箱。这两张图不要求变化选项恰有一个数值：曲线名写各点变化选项的取值，变化选项恰有一个且为数值时按它升序、用渐变色。没有记录事例的点没有曲线，所有点都没有时不画这张图。

## 规则

### 节点

`analysis` 节点的输入只有 `config.json` 中 `analysis` 段用到的设置值，这个点上 `deposit`、`current`、`reconstruction` 的节点号，以及 `result.json` 的格式号 `RESULT_FORM`。指纹相同就复用。上游任一节点变了，或格式号变了，节点号跟着变，`analysis` 重算成新节点，原来的节点留在原处。节点单独加锁，写到一半带 `.part` 后缀，每个写者写自己的一份（见[片与重跑](../lifecycle/slices.md#加锁)）。代码版本和 `node.json` 记录的不一致时只给一条提示，结果照常复用。

### 内置常数

下表列出 `src/raser/stages/analysis/` 中使用的全部内置常数与写死参数：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `RESULT_FORM` | `4` | 无 | `__init__.py`；`result.json` 的格式号，`analysis` 节点的输入之一。`2`：恒比定时的键名由 `cfd_label` 给出（`0.201` 为 `"CFD20.1"`）；`3`：收集效率的分母是进入漂移的对数，`collection` 有 `left_out`；`4`：新增 `WaveformStatistics` 朗道拟合 `landau`、分箱定时 `timing.binned_times`、多电极 `clusters` 及条形器件 `spatial_resolution` |
| `PICOSECOND` | `1.0e-12` | $\text{s}$ | `plots.py`、`across_points.py`；将时间差、拟合窗口与时间分辨由 $\text{s}$ 换算为 $\text{ps}$ |
| `MILLIVOLT` | `1.0e-3` | $\text{V}$ | `plots.py`；将脉冲幅度与幅度阈值由 $\text{V}$ 换算为 $\text{mV}$（`timing.py` 的 `table_setting` 同按 `1.0e-3` 换算为 $\text{mV}$ 并 `round(..., 9)`） |
| `KEV_PER_MEV` | `1.0e3` | $\text{keV}/\text{MeV}$ | `across_points.py`；将沉积能量由 $\text{MeV}$ 换算为 $\text{keV}$ |
| `EDGE_SIGN` | `{"rising": 1.0, "falling": -1.0}` | 无 | 导入自 `raser.core.reconstruction.event_table`，在 `timing.py` 的 `event_times` 中将用于取时的种子电极脉冲边沿映射为极性符号 `polarity` |
| 效率最少事例数（字面量） | `2` | 个 | `collection.py` 的 `efficiency_spread`；计算收集效率均值、均值标准误与样本标准差（`ddof=1`）所需的最少事例数 |
| 能量分辨率最少样本数（字面量） | `2` | 个 | `core/analysis/resolution.py` 的 `fwhm_over_mean`；收集电荷与读出幅度的 FWHM/均值所需的最少样本数 |
| `MINIMUM_EVENTS` | `20` | 个 | 定义于 `raser.core.analysis.resolution`，在 `timing.py` 的 `time_widths` 调用 `core_width` 时生效；单通道非 `NaN` 样本数及首轮窗口内样本数下限 |
| 分布图分箱与曲线采样数（字面量） | 效率、幅度与跨点沉积能量直方图 `60` 箱；时间差在 `mean ± 8 * sigma` 内 `64` 箱、`200` 个拟合曲线点、最多 `3 × 4` 子图 | 箱 / 点 / 格 | `plots.py`、`across_points.py`；写死在 `draw_efficiencies`、`draw_amplitudes`、`draw_differences`、`write_signals` 中 |
| 图像画幅与分辨率（统一由 `supports/figures` 给出） | 单图 `6 × 4 in`；跨点双图默认 `12 × 4 in`（趋势图超过 `9` 个 `CFD` 通道时按四列图例每行增高 `0.28 in`）；时间差 `3 × 4` 子图 `24 × 12 in`；PNG 均 `200 dpi` | $\text{in}$ / $\text{dpi}$ | `plots.py`、`across_points.py` 通过 `figures.new` 与 `figures.save` 统一设置 |

### 0 事例作业与缺失文件

`files.py` 的 `job_file(experiment, nodes, name)` 按作业各片的节点号找一个作业 `<name>` 节点里的 `<name>.h5`。文件存在时直接返回。不存在时读取同一作业 `deposit` 节点里的 `deposit.h5`（经 `read_deposits`），统计 `recorded = len(deposits.events)`：

- `recorded == 0` 时返回 `None`，静默跳过该 0 事例作业；
- `recorded > 0` 时抛出：

  ```text
  FileNotFoundError: <path>: the job recorded <recorded> events but left no <name> file
  ```

  原因是该作业本应生成下游文件却缺失（例如文件被误删）；补齐缺失文件。

0 事例作业仍是这个点的作业。`points.json` 里一个点的作业都已完成，节点里却找不到任何测这个点的已完成作业时，`collect` 不写这个点的分析节点，抛出 `ValueError: <实验文件夹>: <点名>: its jobs are done, but no finished job in nodes/ measures it`，有不计入的已完成作业时，后面接它们的个数；这说明节点与 `points.json` 对不上，例如多位置链的各位置没有拼成一个作业。

多位置实验按位置各算一份统计，写在 `result.json` 的 `positions.<position>` 下，每份的键与单位置时相同；各位置共用作业的 `deposit.h5`，`truth` 与 `deposited_energy` 都取自它，所以各位置的 `deposited_energy` 相同。位置 `<position>` 的统计读该作业的 `reconstruction.<position>.h5` 与 `current.<position>.h5`，事例表写成 `points/latest/<点名>/analysis/events.<position>.h5`，单点图写在 `points/latest/<点名>/analysis/plots/<position>/` 下；跨点结果也按位置分开，写在 `<实验文件夹>/analysis/<position>/` 下。

### 单点统计与绘图

对这次运行的那一代 `generation` 里的每个扫描点，`collect(root, generation, write=write_point)` 调用 `write(jobs, <点的输出文件夹>)`。`write` 缺省是本节的 `write_point`；应用可以换成自己的单点写法，如 [`hbf`](../apps/hbf.md) 的 `write_hbf_point`。换上的写法收同样两个参数，返回这个点因事例太少而没有的结果（一个字符串，几项之间以 `; ` 隔开），都有时返回 `None`；遇到还没做的统计抛 `NotImplementedError`，`collect` 打印原因并跳过这个点。写法要读 `analysis` 段的设置时，应用把这些设置作为 `collect(root, generation, write=..., settings=...)` 的 `settings` 一并交给 `collect`，它们记进 `analysis` 节点的输入，换了设置就是另一个节点，不会读到旧结果。它写出的 `result.json` 带 `collection.events`、`collection.mean`、`collection.mean_error`（事例太少时这两项换成 `collection.error`）、`timing.selected` 和 `energy_resolution`，`collect` 的打印和跨点汇总至少需要这几项；校验在临时目录里先于节点发布与视图链接完成，缺了哪项 `collect` 报错并指出缺的项名，且不发布已完成节点。`write_point` 按以下步骤执行：

1. **读取并校验重建表（`point_tables`）**：以 `enumerate(jobs)` 迭代 `(place, (experiment, nodes))`，调用 `job_file(experiment, nodes, "reconstruction")`；返回 `None` 时跳过，否则调用 `read_event_table` 并将 `(place, experiment, nodes, table)` 存入 `tables`（因此 `place` 保留了 0 事例作业在 `jobs` 中的占位下标）。随后对所有表计算 `table_setting(table)`：
   ```python
   (round(table.threshold / 1.0e-3, 9), round(table.amplitude_threshold / 1.0e-3, 9), table.fractions, tuple(table.edges))
   ```
   两个阈值、`fractions` 的值及顺序、各电极边沿须在作业间一致。零行表可省略边沿，其余设置仍参与比较。设置不一致时抛出：
   ```text
   ValueError: the jobs of the point were reconstructed with different settings: <settings>
   ```
   原因是同一扫描点内不同作业使用了不同的重建参数；用统一参数重跑重建后再分析。
2. **核对电流文件并计算逐事例收集效率（`event_efficiencies`）**：收集效率按作业 `current` 节点里有对进入漂移（`sensitive_pairs > 0`）的事例算，不经过触发；重建表里只有被 `trigger` 记录的事例，是电流文件事例的一个子集。对 `tables` 中的每条 `(place, experiment, nodes, table)`，调用 `job_file(experiment, nodes, "current")` 与 `read_currents(path).events`，记 `numbers = {event.event for event in events}`、`rows = {int(number) for number in table.columns["event"]}`：
   - 若 `rows - numbers` 非空，抛出：

     ```text
     ValueError: <path>: events <list> are in the reconstruction of the job, not in its currents
     ```

     其中 `<list>` 为 `sorted(rows - numbers)`；原因是该作业的重建表不是由这份电流文件算出来的，重跑该作业的 `current` 及下游即可。电流文件里有、重建表里没有的事例是没被触发记录的事例，属于正常情形。
   - 否则以 `_drifted_pairs(event, path)` 给出分母，即进入漂移的对数 `event.sensitive_pairs`；它为 `None`（文件缺这一列或值为 `NaN`）或负数时抛出 `ValueError: <path>: event <事例号>: sensitive_pairs is <值>, not the number of pairs that entered the drift`，不退回全部对数 `event.pairs`；对分母为正的事例调用 `collection_efficiency([event.charge ...], [分母 ...])` 计算无量纲收集效率，全部作业拼接为一维数组 `efficiencies`（`tables` 为空时返回空数组）。分母不为正的事例（求解场漂移下全部电子-空穴对都生在导电区，没有对进入漂移、也感应不出电荷）没有收集效率，不计入样本，其事例号收集到 `no_drift`。
3. **记录重建参数并统计效率展宽（`efficiency_spread`）**：若 `tables` 非空，将 `table_setting(tables[0][3])` 写入 `result["reconstruction"]`（两阈值单位 `mV`）。对 `efficiencies` 统计样本数 `count = len(efficiencies)`：
   - 若 `count < 2`，`efficiency_spread` 抛出 `TooFewValues`，消息为 `<count> events in the point, a mean and a spread need at least 2`。`write_point` 捕获后写入 `result["collection"] = {"events": count, "error": str(too_few)}`，向 `missing` 追加 `no efficiency: <too_few>`，并跳过 `efficiency.png`。
   - 若 `count >= 2`，计算样本标准差 `spread = float(np.std(efficiencies, ddof=1))`、均值 `mean = float(np.mean(efficiencies))` 与均值标准误 `mean_error = spread / np.sqrt(count)`，写入 `result["collection"]`，并调用 `plots.draw_efficiencies` 画出 `efficiency.png`（`60` 箱直方图，均值处画虚线，`200 dpi`）。
   - 第 2 步的 `no_drift` 非空时，把它的长度写入 `result["collection"]["left_out"]`，与 `events`、`mean` 等并列。
4. **全点 0 事例提前结束**：若重建表的总行数为 `0`（没有作业记录事例，`tables` 里可能仍是零行表），写入 `result["timing"] = {"events": 0, "selected": 0, "error": "the jobs recorded no event"}`，向 `missing` 追加 `"no time resolution: the jobs recorded no event"`，写出 `result.json` 并返回 `"; ".join(missing)`，不写 `events.h5`、不画幅度图；`left_out` 照第 2 步写出。收集效率样本为空而有记录事例时（例如全部事例都没有对进入漂移）不提前结束，定时与幅度照常从重建表算出。
5. **提取种子电极时间与真值（`event_times`）**。
   - 定时使用 `hits="signal"` 的波形表。`point_tables` 读到 `hits` 为 `deposit` 或 `charge` 的表时，先于其他核对抛出 `ValueError`：`job <作业序号> in <实验文件夹>: hits = '<hits>'; waveform timing requires hits = 'signal'`；这样的位置由声明 `reconstruction.hits` 的实验自己分析。通常按 `selected` 取事例。含 `clusters` 的像素表只取恰有一个团簇的事例，发现多团簇时抛出 `ValueError`。
   - 从 `cluster_seed` 读取该事例的种子电极下标。只有旧表缺少这列时，才从该事例的电极中选幅度最大的电极，忽略 `NaN`，并列时取最小下标。旧表中待取时事例幅度全为 `NaN` 时抛出 `ValueError`。种子下标越界，或者待取时事例的种子为 `-1`，也抛出 `ValueError`。
   - 对每条 `(place, experiment, nodes, table)`，经 `slice_file(experiment, nodes, "deposit")` 找到该作业的沉积文件 `deposits`，构造映射 `earliest = {event.event: min(event.t) for event in read_deposits(str(deposits)).events}`（单位 `s`）。逐条检查 `table.columns["event"]` 中的全部事例号 `number`（含未选中事例）；若 `number not in earliest`，抛出：

     ```text
     ValueError: <deposits>: event <number> is not among the deposits of the job
     ```

     原因是同一作业的沉积文件与重建表不匹配；清理并重跑该作业。
   - 从同一个种子电极读取 `ToA`、`ToT`、`amplitude`、`baseline`、`noise`、`CoG` 和每项 `CFD`，并记录作业下标、事例号与最早沉积时刻 `truth`。`CFD` 的形状必须与事例数、电极数及比例数一致，比例须通过 `constant_fractions` 校验，并由 `cfd_labels` 按百分数的六位有效数字生成互异的 `CFD<percent>` 键名。
   - 按作业拼接结果，`count` 包含重建表里的所有事例。种子边沿须一致，否则抛出 `ValueError`。统一边沿决定 `polarity` 为 `+1.0` 或 `-1.0`。没有可用于定时的事例时，沿用元数据里统一的边沿，缺少统一边沿时返回 `None`。零行表参与设置校验，并贡献空数组，跳过读取该作业的沉积文件。
6. **写出 `events.h5` 与幅度直方图**：创建 `events.h5`，将 `job` 与 `event` 转为 `int64`、其余列保持 `float64` 写入同名一维数据集。初始化 `result["timing"] = {"events": count, "selected": len(times["truth"]), "polarity": polarity}`，并调用 `plots.draw_amplitudes` 画出 `amplitude.png`、`amplitude.pdf`（幅度与 `tables[0][3].amplitude_threshold` 均除以 `figures.UNIT["mV"]` 换算为 `mV`，`60` 箱直方图，图例写 `<n> of <N> events`，阈值处画黑色虚线，图例写 `threshold <阈值> mV`）。
7. **计算各通道时间分辨与绘制时间图（`time_widths`）**：按 `["ToA", "CoG"]` 及 `times` 中全部 `CFD*` 键顺序遍历通道 `name`：
   - 计算时间差 `difference = times[name] - times["truth"]`（`s`），令 `found = ~np.isnan(difference)`，调用 `core_width(difference[found])`（算法见 `core/analysis`）并附带 `"missing": int(np.sum(~found))`。
   - 若任一通道抛出 `TooFewValues`（`<len> values, fewer than 20` 或 `<inside> of <len> values are inside [<low>, <high>], fewer than 20`），`write_point` 捕获后写入 `result["timing"]["error"] = str(too_few)`，向 `missing` 追加 `no time resolution: <too_few>`，跳过 `time_difference` 与 `resolution_of_fraction` 两张图。
   - 若样本数不少于 `20` 但拟合层抛出其他异常（如窗口内样本零展宽抛出 `NoSpread: the values in the window have zero spread`、首轮默认窗口为空抛出 `NoSpread: the window [<low>, <high>] is empty`、显式窗口为空抛出 `ValueError`，或截断高斯拟合未收敛抛出 `ArithmeticError: the fit in [<low>, <high>] did not converge: <message>`），异常直接上抛，作业中止；需检查该点波形与重建阈值设置或增大统计量后重跑。
   - 若全部通道拟合成功，写入 `result["timing"]["times"] = widths` 并绘制两张图：
     - `plots.draw_differences` 写出 `time_difference.png`、`time_difference.pdf`：用 `figures.new(3, 4)` 在 `3 × 4` 网格上绘制前 `12` 个通道（`ToA`、`CoG` 与前 `10` 个 `CFD*`，其余空子图隐藏）。每个通道将非 `NaN` 的 `difference` 除以 `figures.UNIT["ps"]` 换算为 `ps`，在 `[mean - 8 * sigma, mean + 8 * sigma]` 内均分为 `64` 箱（`65` 个边界，填充 `figures.HISTOGRAM`），用浅灰阴影标出末轮窗口 `[low, high]`，在 `[low, high]` 上取 `200` 个等距点绘出黑色实线的归一化截断高斯曲线：横轴 `<通道名> - truth [ps]`，纵轴 `Events`，小标题只写通道名，每幅左上角（`fontsize` 为 `9`）写 `sigma68`、`sigma ± sigma_error` 与窗内事例数 `<window_events> of <events> events in the window`：
       $$y(x) = N_{\text{win}}\,\Delta x_{\text{bin}}\,\frac{\exp\!\left(-\frac{(x - \mu)^2}{2\sigma^2}\right)}{\sqrt{2\pi}\,\sigma \cdot \frac{1}{2}\left[\operatorname{erf}\!\left(\frac{\text{high} - \mu}{\sqrt{2}\,\sigma}\right) - \operatorname{erf}\!\left(\frac{\text{low} - \mu}{\sqrt{2}\,\sigma}\right)\right]}$$
       其中 $x$ 为时间差（$\text{ps}$），$\mu$、$\sigma$ 为该通道末轮拟合的 `mean`、`sigma`（$\text{ps}$），$N_{\text{win}}$ 为末轮窗口内的事例数 `window_events`（个），$\Delta x_{\text{bin}}$ 为直方图箱宽（$\text{ps}$），$y(x)$ 为每箱的期望事例数（个）。
     - `plots.draw_fractions` 写出 `resolution_of_fraction.png`、`resolution_of_fraction.pdf`：筛选所有 `CFD*` 通道，按 `float(name[3:]) / 100` 还原恒比比例，以黑色实心圆和误差棒绘出 `sigma ± sigma_error`（`ps`，图例 `sigma of the Gaussian`）、黑色空心方点绘出 `sigma68`（`ps`，图例 `sigma68`），横轴 `CFD fraction`，纵轴 `Time resolution [ps]`，纵轴下限设为 `0`。
8. **执行波形朗道拟合、分箱定时高斯拟合、多电极团簇统计与条形位置分析（`waveform_distributions`、`strip_position` 与 `waveform_stats`）**：
   - 从各作业 `deposit` 节点的 `node.json` 的 `inputs.components` 读取器件定义，并逐作业由该位置 `current` 节点 `node.json` 的 `inputs.upstream` 定位器件槽位：`"field.<slot>"` 严格取该 `<slot>` 的器件文件（即使工作流未注册、只剩一个器件或存在同名位置也不借错槽位）；无后缀 `"field"` 取 `inputs.components` 中唯一确定的器件文件（顶层 `components["device"]`，或 `components["plane"]["device"]` 这类单参考器件），0 个或多个时直接报错。两个阶段共用这一解析函数，校验跨作业器件定义一致并直接由该 `node.json` 构造 `Detector`；缺少 `deposit` 节点、`node.json`、`components` 或对应器件定义时直接报错并指出路径。条形位置分析在 `deposit/node.json` 存在时用同一函数读取该位置 `current` 节点定位出的槽位，遇到非 `"signal"` 表、缺 `deposit/node.json`、非条形器件或读出条少于 `2` 根时不写入也不调用 ROOT。
   - 对记录事例收集电荷 `event_charges(tables)`（$\text{C}$，图面 $\text{fC}$）以及选中事例在团簇成员集合 $\mathcal{M}$ 上求和（条形器件共用 `event_table.cluster_members`，二维像素含 `clusters` 列时做 8 邻域连通求和，缺 `clusters` 列的像素跳过团簇求和）的主瓣积分 `area`（$\text{V}\cdot\text{s}$，图面 $\text{mV}\cdot\text{ns}$）、幅度 `amplitude`（$\text{V}$，图面 $\text{mV}$）与过阈时间 `ToT`（$\text{s}$，图面 $\text{ns}$；任一成员 `ToT` 为 `NaN` 时该事例记 `NaN`）调用 `amplitude_fit`（`100` 箱），写入 `result["landau"]` 与 `landau_<量>.png`、`.pdf`、`.root`（`ToT` 的文件名写 `landau_tot`）；对 `ToA`、`CoG` 与 `CFD*` 的 `time - truth` 调用 `time_resolution_fit`，写入 `result["timing"]["binned_times"]` 与 `binned_time_difference.png`、`.pdf`、`.root`。有限样本 `< 20`、零展宽或拟合失败（状态非 `0`、参数非有限、朗道 `xi <= 0` 或 `mpv` 超出数据范围、高斯 `sigma <= 0`）的量或通道记录 `{"events": n, "error": ...}` 并跳过对应图；分箱定时对每个通道只拟合一次，成功通道复用该次拟合的直方图与曲线画到至多 `12` 个画板。
   - 当 `len(electrodes) > 1` 且有选中团簇时，由选中事例团簇大小（条形读 `cluster_size`，二维像素读 `cluster_pixels`）写入 `result["clusters"]`（`events`、`mean`、`std`，`ddof=1`）并调用 `cluster_size_fill` 写出 `cluster_size.png`、`.pdf`、`.root`。当 `device.is_strip` 且 `readout_strip_count(device) >= 2` 时，按 `event` 号从同作业 `deposit.h5` 提取该槽位内能量加权（全步 `e == 0` 时取 `pairs` 加权）真值横坐标 $x_{\text{truth}}$（$\mu\text{m}$），经 `eta_position.weighted_cluster_centers`（式 (11a)–(11b)）对 `amplitude`、`area`、`ToT` 三种权重调用 `gravity_center_fill` 写出 `gravity_center_<权重>.png`、`.pdf`、`.root`、调用 `gravity_center_error_fit` 写入 `result["spatial_resolution"][<权重>]` 与 `gravity_center_error_<权重>.png`、`.pdf`、`.root`；当真值存在、至少 `5` 个相异偏移组、圆周覆盖弧长 `>= 0.5` 条距且重建单元内偏移不全时同时计算同一样本 Turchetta $\eta$ 修正并写 `eta_corrected`（含 `in_sample: true` 与 `eta_corrected_error_<权重>.png`、`.pdf`、`.root`，否则写 `events` 与 `error`），并在读出条等间距时调用 `ita_calibration` 写出 `eta_calibration_<权重>.png`、`.pdf`、`.root`；文件名里的 `<权重>` 用小写，`ToT` 写作 `tot`。
9. **落盘单点结果并打印摘要**：以 2 空格缩进写出 `result.json` 并返回 `"; ".join(missing) or None`。回到 `collect`，若返回值非 `None`，先打印 `<点的输出文件夹>: <error>`，随后打印 `result.json` 的路径，再把这个点的选项与解析后的 `result.json` 留给跨点汇总。

### 能量分辨率估计量

`write_point` 在算出效率之后，先于全点 `0` 事例的提前结束，对 `event_energies(jobs)` 调用 `energy_spread`，存入 `result["deposited_energy"]`；再对 `event_charges(tables)` 的全部记录事例收集电荷调用 `energy_resolution`，结果存入 `result["energy_resolution"]["charge"]`；有记录事例时，对选中事例的 `times["amplitude"]` 同样处理，存入 `result["energy_resolution"]["amplitude"]`。`event_charges` 与 `event_efficiencies` 共用同一套核对：重建表里的事例须都在作业的电流文件里，否则抛出同样的 `ValueError`；收集电荷只取重建表里的事例，即被 `trigger` 记录的事例。`energy_resolution(values)` 调用 `core/analysis` 的 `mad_core_resolution`，只把 `TooFewValues` 与 `NoSpread` 转成 `{"events": len(values), "error": <原因>}`；非有限值、均值为 `0` 等其他 `ValueError` 照常抛出，让点失败。

### 跨扫描点汇总

全部完成扫描点的 `analysis` 节点写好后，若还有多于 `1` 个点有结果，`collect` 先在新的 `across` 节点里写好跨点汇总，再在视图锁下经 `link_across`（单点时直接经 `workflow.link_analyses`）把这一代全部单点的 `analysis` 链接与（若有）跨点 `analysis` 链接一次核对并切换过去：只要任意一点已链到统计了更多作业的节点，或这一代 `analysis` 已链到更多点，就全部保持原状、打印原因并停下，不让已发布的单点与跨点结果错配，也不让中途失败改写已公开视图。在新的 `across` 节点里 `write_points(done, results, folder)` 按以下步骤执行：

- 调用 `scanned_options(done)`：取所有点 `options` 键的排序并集，保留满足 `len({json.dumps(options.get(key)) for _, options in done}) > 1` 的键列表 `scanned`。
- 为每个点构造一行记录，包含 `"point"`、每个变化扫描选项的当前值、`"events"`、`"efficiency"`（无 `mean` 时为 `None`）、`"efficiency_error"`（无 `mean_error` 时为 `None`）、`"selected"`，以及 `timing.times` 中每个通道的 `{"sigma68", "sigma", "sigma_error"}`（单位 `s`；有 `times` 时才写时间键），以 2 空格缩进写出 `points.json`。
- 每行再加 `"energy_resolution"`：对 `charge`、`amplitude` 中有结果（无 `error`）的量，写 `{"resolution", "core_resolution"}`，没有结果的量省略。
- 每行另摘录 `"landau"`（`charge` 与 `amplitude` 中有朗道拟合结果者各写 `{"mpv", "xi"}`）以及条形器件有结果时的 `"spatial_resolution"`（幅度重心残差的 `{"sigma_um", "sigma_error_um"}`）（设计，未实现）。
- 判定是否作图：`len(scanned) == 1` 且对所有行均满足 `isinstance(row[scanned[0]], (int, float)) and not isinstance(row[scanned[0]], bool)`。不满足时直接返回。
- 满足时按 `key = scanned[0]` 升序排列各行，横轴标题由 `scan_axis_label(key)` 按已知数值扫描键写为带单位的物理量（例如 `field.voltage` 写作 `Reverse bias [V]`、`readout.sheet_resistance` 写作 `Sheet resistance [Ω]`，未登记键名原样显示）。用 `figures.new(1, 2)` 建立 `1 × 2` 画幅：左图筛选 `row["efficiency"] is not None` 的行，以黑色圆点连线和误差棒绘制，纵轴由 `collection_label` 按传入各点均值决定（全部不大于 `1 + 10⁻⁶` 时写 `Charge collection efficiency`，存在任一点均值大于 `1 + 10⁻⁶` 时写 `Collected charge per pair`）；右图筛选 `"ToA" in row` 的行记为 `timed`，若 `timed` 非空则取 `timed[0]` 中所有 `CFD*` 通道名，逐通道绘制 `sigma / figures.UNIT["ps"]` 及误差棒 `sigma_error / figures.UNIT["ps"]`（`ps`），颜色取 `figures.series(通道数, True)`，通道数多于 `1` 且扫描点不少于 `2` 时以相邻扫描点最小间距的 `±14%` 对称横向错开各通道以缓解横向叠压（并在真实扫描值处画浅灰竖虚线、留 `25%` 边距；扫描点不多于 `8` 个时直接将横轴刻度设在各真实扫描值上），纵轴 `Time resolution [ps]`、下限 `0`，上限按所有有限中心值及有限 `sigma + |sigma_error|` 确定（`NaN`/`Inf` 误差不截断有限点）；通道数不超过 `9` 时留 `38%` 顶空将至多三列图例置于顶部居中，通道数多于 `9` 时按图例行数同步增高画幅、留 `8%` 顶空并将四列图例置于坐标轴上方外侧以避免遮挡误差棒或压缩数据区。存为 `trend.png`、`trend.pdf`。
- 同一条件下再用 `figures.new(1, 2)` 画 `energy_resolution`：左、右图依次为 `charge`、`amplitude`；每幅取该量有结果的行，以 `resolution`（黑色圆点实线，图例 `FWHM / mean`）与 `core_resolution`（`figures.HISTOGRAM` 色方点虚线，图例 `FWHM / mean of the core`）对扫描键作图，横轴同为 `scan_axis_label(key)`，纵轴 `Energy resolution of the charge` 或 `Energy resolution of the amplitude`，下限设为 `0`，存为 `energy_resolution.png`、`energy_resolution.pdf`。
- 再调用 `write_signals(done, done_jobs, folder)`（`done_jobs` 为各点的作业列表）画 `currents` 与 `deposited_energy`，不要求变化选项恰有一个。曲线名是各变化选项的 `<键> = <值>` 用 `, ` 连接（没有变化选项时用点名）；变化选项恰有一个且取值均为非布尔数值时，按它升序并取 `figures.series(点数, True)` 的渐变色，否则保持点的顺序、取 `figures.series(点数, False)` 的颜色。
  - `currents`：对每点调用 `mean_current(jobs)`。对每个作业经 `job_file(experiment, nodes, "current")` 读 `current.h5`，返回 `None` 的 `0` 事例作业跳过，作业之间 `dt` 不同时抛出 `ValueError: <path>: time bins of <dt> s, those of the other jobs are <step> s wide`。每个事例的电流取各电极电流之和（$\text{A}$）。公共时间轴的箱中心为 `start + (j + 0.5) * dt`（$\text{s}$，自 primary 产生起算），`start` 为全点最早的事例 `t0`。一个事例的 `t0` 比 `start` 迟 $p = (t_0 - \text{start})/\text{dt}$ 个箱，$p$ 先舍入到 $10^{-9}$ 个箱，使整数箱的偏移不受浮点误差影响，再记 $i = \lfloor p \rfloor$、$f = p - i$，它的第 $k$ 箱电流 $c_k$ 按重叠比例分给公共轴的第 $i + k$ 箱（$(1 - f)\,c_k$）与第 $i + k + 1$ 箱（$f\,c_k$），事例的总电荷不变。事例没有的箱电流为 $0$，该事例仍计入分母：平均电流是各事例叠加之和除以该点记录事例数。没有记录事例的点没有曲线，没有曲线时不画图。横轴 `Time [ns]`，纵轴 `Mean induced current [μA]`。
  - `deposited_energy`：对每点调用 `event_energies(jobs)`，读 `deposit.h5`，每个记录事例取全部沉积步 `e` 之和（$\text{MeV}$；该文件只含灵敏层内的沉积，多器件时各器件相加），乘 `KEV_PER_MEV` 换为 $\text{keV}$。事例数为 `0` 的点没有曲线，没有曲线时不画图。用 `np.histogram_bin_edges` 在全部点的全部事例上取 `60` 个等宽箱的边界，各点以同一组边界画 `histtype="step"` 的直方图，图例 `<曲线名>: <N> events`。横轴 `Deposited energy [keV]`，纵轴 `Events`。

## 软件实现

### 模块与文件分工

- `src/raser/stages/analysis/__init__.py`：注册子命令 `analysis`（短别名 `ana`），实现作业函数 `collect`（先算齐全部单点与跨点节点，再在视图锁下统一切换这一代视图；单点写法由参数 `write` 给出，缺省 `write_point`）；`link_across(root, generation, done, analysed, write)` 把几个点并排写进 `across` 节点（`write(folder)` 写节点内容）并经 `workflow.link_analyses` 一次把这一代各点的 `analysis` 与跨点 `analysis` 链过去，[`telescope`](../bench/telescope.md) 的跨点汇总也用它。
- `src/raser/stages/analysis/files.py`：提供 `slice_file` 与 `job_file`，找到一个作业的上游文件，并在文件缺失时核查该作业 `deposit` 节点里的 `deposit.h5`，区分正常 0 事例作业与缺失报错。
- `src/raser/stages/analysis/collection.py`：提供 `event_efficiencies` 与 `efficiency_spread`，核对电流与重建事例号一致，调用 `collection_efficiency` 计算逐事例收集效率并汇总均值、均值标准误与样本标准差。 另提供 `event_charges`（逐事例收集电荷，与 `event_efficiencies` 共用事例号核对）与 `energy_resolution`（对一组样本调用 `mad_core_resolution`，把样本不足与无核心转成 `error`）。
- `src/raser/stages/analysis/signals.py`：提供 `event_energies`（逐事例灵敏层沉积能量）、`energy_spread`（均值与样本标准差）与 `mean_current`（一个点全部记录事例的平均感应电流，按重叠比例并到公共时间轴）。
- `src/raser/stages/analysis/timing.py`：提供 `table_setting`、`point_tables`、`event_times`、`time_widths` 与独立汇总接口 `point_resolution`，负责同点重建参数校验、种子电极取时、最早沉积时刻 `truth` 提取以及各时间通道核心宽度拟合。
- `src/raser/stages/analysis/point.py`：提供 `write_point`，串联单个扫描点的表加载、效率计算、时间提取、波形分布拟合（经 `waveform_distributions.py` 调用 `WaveformStatistics`）、`events.h5` 与 `result.json` 落盘以及单点图绘制，并捕获 `TooFewValues` 转为结果中的 `error` 字段。
- `src/raser/stages/analysis/plots.py`：封装四张单点分布图的 `matplotlib` 绘制函数：`draw_efficiencies`、`draw_amplitudes`、`draw_differences` 与 `draw_fractions`。
- `src/raser/stages/analysis/across_points.py`：提供 `scanned_options` 与 `write_points`，提取各点间变化的选项，写出 `points.json` 并在单一数值扫描变量下绘制 `trend`。 并在同一条件下写出收集电荷与读出幅度的 `energy_resolution` 图。另提供 `write_signals`，写出各点平均感应电流叠图 `currents` 与沉积能量叠图 `deposited_energy`。
- 作业调度、节点复用与加锁由 `src/raser/lifecycle/` 承担。

### 核心数据结构

| 数据结构 | 字段或元素 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| 单作业重建条目（`point_tables` 返回元素） | `(place, experiment, nodes, table)` | `(int, Path, dict, EventTable)` | 无（`table` 内阈值为 $\text{V}$） | 作业在 `jobs` 中的 0 基下标、实验文件夹、该作业各片名到节点号的映射与读出的 `EventTable` |
| 重建参数键（`table_setting` 返回值） | `(threshold, amplitude_threshold, fractions, edge)` | `(float, float, tuple[float, ...], tuple[str, ...])` | $\text{mV}$、$\text{mV}$、无、无 | 用于校验同点一致性的可哈希参数四元组（两阈值已四舍五入至 `9` 位小数） |
| 选中事例时间字典 `times`（`event_times` 返回） | `job`, `event` | `ndarray`（`float64`，写 `events.h5` 时转 `int64`） | 无 | 选中事例所属作业下标与 Geant4 事例号 |
| 选中事例时间字典 `times`（`event_times` 返回） | `ToA`, `ToT`, `truth`, `CoG`, `CFD<percent>` | `ndarray`（`float64`） | $\text{s}$ | 选中事例的各重建时刻、过阈持续时间与最早沉积真值时刻 |
| 选中事例时间字典 `times`（`event_times` 返回） | `amplitude`, `baseline`, `noise` | `ndarray`（`float64`） | $\text{V}$ | 选中事例基线以上脉冲幅度、基线均值与基线总体标准差 |
| 单点结果字典 `result`（`point.py`） | `reconstruction`, `collection`, `energy_resolution`, `deposited_energy`, `timing`, `landau`, `clusters`, `spatial_resolution` | `dict` | `reconstruction` 阈值 $\text{mV}$；`collection` 无量纲；`timing` 时间量 $\text{s}$；`landau` 按各量 SI 单位；`spatial_resolution` 为条距与 $\mu\text{m}$ | 与单点 `result.json` 一一对应的内存汇总结构 |
| 跨点汇总行 `row`（`across_points.py`） | `point`, `<变化扫描选项>`, `events`, `left_out`, `efficiency`, `efficiency_error`, `selected`, `energy_resolution`, `landau`, `spatial_resolution`, `<通道>` | `dict` | 选项按原单位；效率无量纲；通道 `sigma68`/`sigma`/`sigma_error` 为 $\text{s}$；`spatial_resolution` 为 $\mu\text{m}$ | 与 `points.json` 中每个扫描点元素一一对应的字典（`landau` 与 `spatial_resolution` 为设计，未实现） |

## 接口

### 命令行与运行选项

`raser analysis [路径]`：不给路径就是当前文件夹，给了就是相对或绝对路径，例如 `examples/HPK-Si-PiN/signal`。全局选项和共用运行参数见[命令行接口](../cli.md)：

| 选项 | 默认值 | 含义 |
| --- | --- | --- |
| `-b` | 关闭 | 把作业提交到集群队列（集群机制见[作业、日志、锁、断点续跑与集群提交](../lifecycle/jobs.md)） |
| `-t` | 关闭 | 与 `-b` 联用，只检查并预览提交信息 |
| `-mem` | `1` | 集群提交的内存档位 |
| `-s`、`--seed` | 见[命令行接口](../cli.md) | 作用于要补跑的上游测量环节 |
| `--dry-run` | 关闭 | 只打印将要运行的扫描点、环节和作业状态 |

收集效率最少事例数 `2`、截断高斯拟合最少事例数 `20` 与最大轮数 `6`、直方图箱数与拟合曲线点数、`3 × 4` 子图上限以及 PNG 分辨率都写死在代码里。定时阈值、团簇种子的幅度阈值、恒比比例与脉冲沿方向是 `reconstruction` 段的设置，`analysis` 直接读取 `reconstruction` 节点里 `reconstruction.h5` 记录的值；改了它们，`reconstruction` 节点号变，`analysis` 跟着重算。

### 读入的文件

- **`points/<代>/points.json`**：这一代的参数表（链到 `nodes/table/<节点号>/points.json`），给出每个扫描点各环节的节点号。
- **`deposit` 节点里的 `deposit.h5` 与 `node.json`**：文件格式见[能量沉积与电离（`core/deposit`）](../core/deposit.md)。本环节读取事例数 `len(events)`、每个事例最早沉积步时刻 `min(event.t)`（$\text{s}$）与各沉积步能量 `e`（$\text{MeV}$）之和；另从 `node.json` 的 `inputs.components` 读取器件定义（波形分析缺少 `node.json` 或对应槽位/位置器件定义时直接报错并带路径），并在多电极条形器件上读取沉积步 `detector`、`x`（$\mu\text{m}$）、`e`、`pairs` 计算真值横坐标 $x_{\text{truth}}$。
- **`current` 节点里的 `current.h5` 与 `node.json`**：文件格式见[载流子漂移与感应电流（`core/current`）](../core/current.md)。本环节读取每个事例的 `event`、`charge`（$\text{C}$）与进入漂移的对数 `sensitive_pairs`（对），并从 `node.json` 的 `inputs.upstream`（`field` 或 `field.<槽位>`）定位条形测点所属器件槽位；跨点的电流叠图另读 `dt`、每个事例的 `t0`（$\text{s}$）与各电极电流 `current`（$\text{A}$）。
- **`reconstruction` 节点里的 `reconstruction.h5`**：文件格式见[事件重建（`core/reconstruction`）](../core/reconstruction.md)。本环节读取属性 `electrodes`、`threshold`（$\text{V}$）、`amplitude_threshold`（$\text{V}$）、`fractions`、`edge`、`hits` 及数据集 `event`、`selected`、`cluster_seed`（旧表可缺）、`clusters` 与 `cluster_pixels`（像素表）、`cluster_size`（条形团簇统计）、`above`、`area`、`ToA`、`ToT`、`amplitude`、`baseline`、`noise`、`CoG`、`CFD`。

### 写出的文件

单点结果写在这个点的 `analysis` 节点里，从 `points/latest/<点名>/analysis/` 查看；节点里另有一份 `node.json`。跨点结果写在 `across` 节点 `nodes/across/<节点号>/` 里，从 `<实验文件夹>/analysis/`（经 `points/latest/analysis`）查看；这个节点也有一份 `node.json`，输入是各点的点名、扫描取值和 `analysis` 节点号，按参数表里点的顺序排列。同一组点按同样的分析再跑时复用这个节点。

#### `points/latest/<点名>/analysis/result.json`

每个扫描点一份（2 空格缩进 JSON）：

| 顶层键 | 子键 | 类型 | 单位 | 写入条件与含义 |
| --- | --- | --- | --- | --- |
| `reconstruction` | `threshold`, `amplitude_threshold`, `fractions`, `edge` | `float`, `float`, `list[float]`, `list[str]` | $\text{mV}$、$\text{mV}$、无、无 | 有重建表时写入，零行的表也算；两阈值按 `round(val / 1e-3, 9)` 舍入 |
| `collection` | `events` | `int` | 个 | 总写入；该点收集效率样本的事例数，不含没有对进入漂移的事例 |
| `collection` | `left_out` | `int` | 个 | 有没有对进入漂移的事例时写入；这类事例没有收集效率，不计入样本，这里记其个数 |
| `collection` | `mean`, `mean_error`, `spread` | `float` | 无 | `events >= 2` 时写入；电荷收集效率均值、均值标准误与样本标准差（`ddof=1`） |
| `collection` | `error` | `str` | 无 | `events < 2` 时替代 `mean`/`mean_error`/`spread` 写入，原文为 `<count> events in the point, a mean and a spread need at least 2` |
| `timing` | `events`, `selected` | `int` | 个 | 总写入；总事例数与选中事例数 |
| `timing` | `polarity` | `float` | 无 | 至少有 `1` 个事例时写入；`+1.0` 对应 `"rising"`，`-1.0` 对应 `"falling"` |
| `timing` | `<槽位>.signal`, `<槽位>.noise_only` | `int` | 个 | 多位置定时实验写入；各槽位在被记录事例中为 S（命中）与 B（纯噪声道）的事例数 |
| `timing` | `times.<通道>` | `dict` | 见含义 | 全部通道拟合成功时写入；`<通道>` 为 `"ToA"`、`"CoG"` 与各 `"CFD<percent>"`，含 `events`（`int`，个）、`window`（`[low, high]`，$\text{s}$）、`window_events`（`int`，个）、`rounds`（`int`，轮）、`mean`、`mean_error`、`sigma`、`sigma_error`、`sigma68`（均为 `float`，$\text{s}$）与 `missing`（`int`，个，为 `NaN` 的选中事例数）；多位置定时实验里，$\Delta t = t_{\text{DUT}} - t_{\text{ref}}$ 分别给出“两个槽位都是 S 的事例”与“全部被记录事例（S + B）”两套核心宽度、`sigma68` 和拟合误差，相对 `truth` 的时间差只用 S |
| `timing` | `binned_times.<通道>` | `dict` | $\text{s}$ | 至少一个定时通道有效样本 $\ge 20$（或无 `timing.error`）时写入；`WaveformStatistics.time_resolution_fit` 对 `time - truth` 分箱 ROOT 高斯拟合的 `events`（个）、`mean`、`mean_error`、`sigma`、`sigma_error`（个别通道样本 `< 20` 时该通道写 `events` 与 `error`；所有通道均 `< 20` 且已有 `timing.error` 时不写入） |
| `timing` | `error` | `str` | 无 | 全点 `0` 事例时写入 `"the jobs recorded no event"`；有事例但任一通道触发 `TooFewValues` 时替代 `times` 写入 `<len> values, fewer than 20` 或 `<inside> of <len> values are inside [<low>, <high>], fewer than 20` |
| `energy_resolution` | `charge` | `dict` | 见含义 | 总写入；全部记录事例收集电荷（$\text{C}$，各电极净电荷代数和的绝对值）的 `mad_core_resolution`：`events`（个）、`mean`、`sigma`、`median`、`mad_sigma`、`core_mean`、`core_sigma`（$\text{C}$）、`core_events`（个）、`resolution`、`core_resolution`（无量纲）；样本不足 `2` 个或过半样本等于中位数时只写 `events` 与 `error` |
| `energy_resolution` | `amplitude` | `dict` | 见含义 | 点上至少有 `1` 个记录事例时写入；选中事例读出幅度的 `mad_core_resolution`，键同 `charge`，带单位的量为 $\text{V}$；同样可只写 `events` 与 `error` |
| `landau` | `charge`, `area`, `amplitude`, `ToT` | `dict` | $\text{C}$、$\text{V}\cdot\text{s}$、$\text{V}$、$\text{s}$ | `WaveformStatistics.amplitude_fit` 的 `100` 箱朗道拟合结果：`events`（个）、`mpv`、`location`、`location_error`、`xi`、`xi_error`（有效样本 `< 20`、零展宽、拟合失败/`xi <= 0` 或 `mpv` 超出范围时写 `events` 与 `error`） |
| `clusters` | `events`, `mean`, `std` | `int`, `float`, `float` | 个 | 多电极器件（`len(electrodes) > 1`）且有选中事例时由 `WaveformStatistics.cluster_size_fill` 写入选中事例团簇大小的均值与样本标准差（`ddof=1`，`< 2` 时只写 `events` 与 `mean`） |
| `spatial_resolution` | `<权重>`（`amplitude`, `area`, `ToT`） | `dict` | 条距倍数与 $\mu\text{m}$ | 多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）写入 `gravity_center_error_fit` 分箱高斯拟合的 `events`（个）、`mean`、`mean_error`、`sigma`、`sigma_error`（条距倍数）、`sigma_um`、`sigma_error_um`（$\mu\text{m}$）与 `eta_corrected`（同上各键加 `in_sample: true`；有效/配对样本 `< 20`、零展宽、拟合失败、缺真值、真值不足 `5` 个相异偏移组或圆周覆盖弧长不足 `0.5` 条距、重建中心无单元内展宽时写 `events` 与 `error`） |
| `deposited_energy` | `events`, `mean`, `std` | `int`, `float`, `float` | 个、$\text{MeV}$、$\text{MeV}$ | 总写入；全部记录事例在灵敏层内沉积能量（各沉积步 `e` 之和）的事例数、均值与样本标准差（`ddof=1`）；`events < 2` 时只写 `events` 与 `error`，原文为 `<count> events in the point, a mean and a spread need at least 2` |

#### `points/latest/<点名>/analysis/events.h5`

扫描点至少有 `1` 个事例时写出。文件只含该点全部 `selected` 个选中事例的一维数据集：

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `job` | `(selected,)`, `int64` | 无 | 事例所在作业在该点作业列表中的 0 基下标 |
| `event` | `(selected,)`, `int64` | 无 | 事例在所属作业中的 Geant4 编号 |
| `ToA` | `(selected,)`, `float64` | $\text{s}$ | 过阈到达时间 |
| `ToT` | `(selected,)`, `float64` | $\text{s}$ | 过阈持续时间 |
| `amplitude` | `(selected,)`, `float64` | $\text{V}$ | 基线以上最大脉冲幅度 |
| `baseline` | `(selected,)`, `float64` | $\text{V}$ | 基线均值 |
| `noise` | `(selected,)`, `float64` | $\text{V}$ | 基线总体标准差 |
| `truth` | `(selected,)`, `float64` | $\text{s}$ | 事例在 `deposit` 中最早能量沉积步的时刻 |
| `CoG` | `(selected,)`, `float64` | $\text{s}$ | 过阈区间的时间重心 |
| `CFD<percent>` | `(selected,)`, `float64` | $\text{s}$ | 恒比定时时刻，`<percent>` 为 `100 * part` 取六位有效数字 |
| `noise_only`（多位置为每个槽位一列） | `(selected,)`, `bool` | 无 | 多位置定时实验写入；该槽位在该事例是否为纯噪声道（`True` 为 B，`False` 为 S） |

#### `<实验文件夹>/analysis/points.json`

有结果的扫描点多于 `1` 个时写出（2 空格缩进 JSON 数组，每个点占一个对象）：

| 键名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `point` | `str` | 无 | 点名 |
| `<变化扫描选项>` | 原选项类型 | 原选项单位 | 仅列出各点之间取值有差异的选项键（按字典序） |
| `events` | `int` | 个 | 该点收集效率样本的事例数 |
| `left_out` | `int` | 个 | 该点未计入收集效率样本的事例数，没有时为 `0` |
| `efficiency`, `efficiency_error` | `float \| null` | 无 | 收集效率均值及均值标准误；无效率结果时为 `null` |
| `selected` | `int` | 个 | 选中事例数 |
| `<通道>`（`ToA`、`CoG`、`CFD<percent>`） | `{"sigma68", "sigma", "sigma_error"}`（各为 `float`） | $\text{s}$ | 该点存在 `timing.times` 时写入 |
| `energy_resolution` | `dict` | 无量纲 | 总写入；`charge`、`amplitude` 中有结果者各为 `{"resolution", "core_resolution"}`，没有结果者省略 |
| `landau` | `dict` | $\text{C}$、$\text{V}$ | 设计，未实现；`charge`、`amplitude` 中有朗道拟合结果者各为 `{"mpv", "xi"}`，无结果者省略 |
| `spatial_resolution` | `dict` | $\mu\text{m}$ | 设计，未实现；多电极条形器件存在幅度重心残差拟合结果时写入 `{"sigma_um", "sigma_error_um"}` |

#### 绘图输出

| 文件路径 | 生成条件 | 内容 | 坐标单位 |
| --- | --- | --- | --- |
| `points/latest/<点名>/analysis/plots/efficiency.png`、`.pdf` | 收集效率样本数 $\ge 2$ | 收集效率样本里全部事例每进入漂移的对收集电荷（无增益时即电荷收集效率）的 `60` 箱直方图、均值黑色虚线；没有对进入漂移、记在 `left_out` 的事例不在图中；图例写事例数 `<N> events` 与均值 `mean <均值>` | 横轴 `Charge collection efficiency`（存在任一事例值大于 `1 + 10⁻⁶` 时为 `Collected charge per pair`，均无量纲），纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/amplitude.png`、`.pdf` | 事例数 $\ge 1$ | 选中事例基线以上脉冲幅度的 `60` 箱直方图、`amplitude_threshold` 黑色虚线；图例写 `<n> of <N> events`（`<n>` 为选中数，`<N>` 为由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5` 的事例数）和阈值 `threshold <阈值> mV` | 横轴 `Amplitude [mV]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/time_difference.png`、`.pdf` | `timing.times` 全部算出 | 最多 `3 × 4` 子图展示 `ToA`、`CoG` 与前 `10` 个 `CFD*` 通道相对 `truth` 的时间差分布（`mean ± 8 * sigma` 分 `64` 箱）、末轮拟合窗口阴影与黑色截断高斯拟合曲线；每幅小标题写通道名，左上角写 `sigma68`、`sigma` 与窗内事例数；多位置定时实验的 $\Delta t$ 每个子图叠画 S + B（全部被记录事例）、S、B 三条分布（图例写各自事例数），拟合曲线画 S 的，相对 `truth` 的分布只用 S | 横轴 `<通道名> - truth [ps]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/resolution_of_fraction.png`、`.pdf` | `timing.times` 全部算出 | 各 `CFD*` 通道的截断高斯拟合 `sigma`（黑色实心圆，带误差棒）与 `sigma68`（黑色空心方块）随恒比比例变化 | 横轴 `CFD fraction`（无量纲），纵轴 `Time resolution [ps]` |
| `points/latest/<点名>/analysis/plots/landau_<量>.png`、`.pdf`、`.root` | 对应量有效样本 $\ge 20$ 且朗道拟合成功（`mpv` 在数据范围内、`xi > 0`） | `<量>` 取 `charge`、`area`、`amplitude`、`tot`（`ToT` 的图）：`100` 箱直方图与 ROOT 朗道拟合曲线，标明 `MPV` 与尺度宽度 $\xi$ | 横轴依次为 `Collected charge [fC]`、`Pulse area [mV ns]`、`Amplitude [mV]`、`ToT [ns]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/binned_time_difference.png`、`.pdf`、`.root` | 至少一个定时通道有效样本 $\ge 20$ 且高斯拟合成功 | 调用 `WaveformStatistics.time_resolution_fit` 绘制各定时通道 `time - truth` 分箱直方图（`CFD*` 取 `[2%, 98%]` 分位 `30` 箱，其余 `100` 箱）与 ROOT `'gaus'` 拟合曲线 | 横轴 `<通道名> - truth [ps]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/cluster_size.png`、`.pdf`、`.root` | `len(electrodes) > 1` 且选中事例 $\ge 1$ | 调用 `WaveformStatistics.cluster_size_fill` 绘制选中事例团簇大小在 `[0, max(11, max_size + 2))` 上的整型直方图 | 横轴 `Cluster size`（个），纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/gravity_center_<权重>.png`、`.pdf`、`.root` | 多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）且有效样本 $\ge 1$ | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：每根读出条细分 `10` 箱（封顶 `[20, 1000]`）的一维重心分布 | 横轴 `Cluster centre [strip]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/gravity_center_error_<权重>.png`、`.pdf`、`.root` | 多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）且有效配对样本 $\ge 20$ 且拟合成功 | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：中位数 `± 1` 条距内 `100` 箱空间残差直方图与 ROOT `'gaus'` 拟合曲线，标出条距与 $\mu\text{m}$ 下的 $\sigma$ | 横轴 `Centroid residual [pitch]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/eta_corrected_error_<权重>.png`、`.pdf`、`.root` | 多电极条形器件、真值至少 `5` 个相异偏移组且圆周覆盖弧长 `>= 0.5` 条距、重建偏移非单一值、配对样本 $\ge 20$ 且拟合成功 | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：经 Turchetta $\eta$ 位置修正后的空间残差直方图与 ROOT `'gaus'` 拟合曲线 | 横轴 `Centroid residual after eta [pitch]`，纵轴 `Events` |
| `points/latest/<点名>/analysis/plots/eta_calibration_<权重>.png`、`.pdf`、`.root` | 等间距多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）且有效配对样本 $\ge 1$ | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：真值与重建重心的单元内偏移 `[-0.5, 0.5)` 二维 `20 × 20` 箱 $\eta$ 位置校准直方图 | 横轴 `True intra-cell offset [pitch]`，纵轴 `Reconstructed intra-cell offset [pitch]` |
| `<实验文件夹>/analysis/trend.png`、`.pdf` | 有结果的扫描点多于 `1` 个、变化选项恰有 `1` 个且取值均为非布尔数值 | 按扫描变量升序绘制左右双图：左图为收集效率或每沉积对收集电荷及误差棒，右图为各 `CFD*` 通道的 `sigma` 及误差棒（多通道对称横向错开以缓解横向叠压，≤9 通道图例置顶部留白区、>9 通道置轴上方外侧），每个通道一条线 | 横轴为已知物理量与单位（如 `Reverse bias [V]`），未登记键写原键名；左图纵轴 `Charge collection efficiency`（存在任一点均值大于 `1 + 10⁻⁶` 时为 `Collected charge per pair`），右图纵轴 `Time resolution [ps]` |
| `<实验文件夹>/analysis/energy_resolution.png`、`.pdf` | 同 `trend` | 按扫描变量升序，左图收集电荷、右图读出幅度，各画 `resolution`（黑色圆点实线）与 `core_resolution`（蓝色方点虚线）；缺该量结果的点在该幅中省略 | 横轴同 `trend`；纵轴 `Energy resolution of the charge`、`Energy resolution of the amplitude`（无量纲，下限 `0`） |
| `<实验文件夹>/analysis/currents.png`、`.pdf` | 有结果的扫描点多于 `1` 个，且至少一个点有记录事例 | 每个点一条曲线：该点全部记录事例的平均感应电流（各电极电流之和，对事例取平均）随时间；输入为各作业 `current` 节点里的 `current.h5`；没有记录事例的点省略 | 横轴 `Time [ns]`（自 primary 产生起算，箱中心），纵轴 `Mean induced current [μA]` |
| `<实验文件夹>/analysis/deposited_energy.png`、`.pdf` | 有结果的扫描点多于 `1` 个，且至少一个点有记录事例 | 每个点一条阶梯直方图：该点全部记录事例在灵敏层内的沉积能量分布，各点同用 `60` 个箱；输入为各作业 `deposit` 节点里的 `deposit.h5`；图例 `<曲线名>: <N> events`；没有记录事例的点省略 | 横轴 `Deposited energy [keV]`，纵轴 `Events` |
