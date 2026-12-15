# 事件重建环节（`stages/reconstruction`）

`src/raser/stages/reconstruction.py` 是八环节仿真链的第 7 个环节 `reconstruction`，由 `raser reconstruction`（短命令 `raser reco`）或测试、应用的实验命令调度。它排在[触发环节（`stages/trigger`）](trigger.md)之后，读 `trigger` 节点里被记录的事例号，以及[数字化环节（`stages/digitizer`）](digitizer.md)节点里这些事例的数字波形。本环节按 `lsb_V`、`offset_V` 把量化码换回电压（$\text{V}$），把阈值从 $\text{mV}$ 换算为 $\text{V}$，确定各电极的脉冲方向，调用[事件重建（`core/reconstruction`）](../core/reconstruction.md)扣除基线、估计噪声、提取脉冲幅度、定时量、主瓣面积与跨电极团簇，把每个被记录的事例写成事件表的一行，存进自己的节点 `nodes/reconstruction/<节点号>/` 的 `reconstruction.h5`。事件表交给下游[统计分析环节（`stages/analysis`）](analysis.md)统计时间分辨。

## 行为

### 跑到重建环节

`raser reconstruction`（或 `raser reco`）在当前文件夹或给定路径的实验上跑到 `reconstruction` 为止，缺的上游节点先补上：

```bash
raser reconstruction [路径]
raser reco [路径]
```

多位置实验（如 `cflm` 的 `24` 个位置或 `timeres` 的 `ref` 与 `dut`）按位置分别重建，默认共用同一组重建设置，也可用 `reconstruction.<位置>.threshold` 与 `reconstruction.<位置>.amplitude_threshold` 为单个位置单独覆写阈值（只重算该位置的重建节点）。

例如在 `HPK-Si-PiN` 上把 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（改的是 `./HPK-Si-PiN/signal/config.json`），运行：

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

当前文件夹下没有 `HPK-Si-PiN` 时，命令先把内置模板 `HPK-Si-PiN` 复制成 `./HPK-Si-PiN/`，实验文件夹是 `./HPK-Si-PiN/signal`。在 `reconstruction` 之前，`digitizer` 按 `MXR608A` 的采样率、带宽和量程把每个作业的波形采样、量化，写出 `digitizer.h5`；`trigger` 按幅度阈值把越过阈值的事例号写进 `trigger.h5`。`voltage_100`、`voltage_200` 两个点都按示例里的参数 `threshold = 10.0` $\text{mV}$、`amplitude_threshold = 10.0` $\text{mV}$、9 个恒比比例 `[0.1, ..., 0.9]` 重建，沿用 `readout` 给出的 `pulse_edge = ['falling']`。`points/latest/voltage_200/reconstruction/0` 指向的节点里，`reconstruction.h5` 的属性为 `threshold = 0.01`（单位 $\text{V}$）、`amplitude_threshold = 0.01`（单位 $\text{V}$）、`edge = ['falling']`、`electrodes = ['top']`、`fractions = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]`，17 个数据集如下（每行是一个被 `trigger` 记录的事例，`recorded` 是这个作业 `trigger.h5` 里 `event` 的长度）：

| 数据集名 | 示例形状 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `event` | `(recorded,)` | `int64` | 无 | 被 `trigger` 记录的事例的 Geant4 编号 |
| `selected` | `(recorded,)` | `bool` | 无 | 事例是否找到团簇种子：至少一个电极的幅度为正且不低于 `amplitude_threshold` |
| `cluster_size` | `(recorded,)` | `int64` | 个 | 团簇包含的电极数 |
| `cluster_center` | `(recorded,)` | `float64` | 电极下标（从 `0` 起） | 团簇的幅度加权中心位置（无团簇时为 `NaN`） |
| `cluster_seed` | `(recorded,)` | `int64` | 电极下标（从 `0` 起） | 团簇中幅度最大的种子电极下标（并列取最小下标；无唯一团簇时为 `-1`） |
| `cluster_x`, `cluster_y` | `(recorded,)` | `float64` | $\mu\text{m}$ | 焊盘命中在器件坐标中的横坐标和纵坐标，未选中时为 `NaN` |
| `traced` | `(recorded, 1)` | `bool` | 无 | 该事例是否存有该电极的波形 |
| `above` | `(recorded, 1)` | `bool` | 无 | 波形峰值是否为正且达到 `threshold` |
| `baseline` | `(recorded, 1)` | `float64` | $\text{V}$ | 波形前段内 $N_{\text{base}}$ 个点的基线均值（[定义](../core/reconstruction.md#基线扣除与极性翻转)） |
| `noise` | `(recorded, 1)` | `float64` | $\text{V}$ | 波形前段内 $N_{\text{base}}$ 个点的基线总体标准差（[定义](../core/reconstruction.md#基线扣除与极性翻转)） |
| `amplitude` | `(recorded, 1)` | `float64` | $\text{V}$ | 基线以上最大脉冲幅度 |
| `ToA` | `(recorded, 1)` | `float64` | $\text{s}$ | 过阈到达时间 |
| `ToT` | `(recorded, 1)` | `float64` | $\text{s}$ | 过阈持续时间 |
| `CoG` | `(recorded, 1)` | `float64` | $\text{s}$ | 过阈区间的时间重心 |
| `area` | `(recorded, 1)` | `float64` | $\text{V}\cdot\text{s}$ | 正向脉冲主瓣积分面积 |
| `CFD` | `(recorded, 1, 9)` | `float64` | $\text{s}$ | 各恒比比例 `fractions` 对应的定时结果 |

### 改重建设置，上游节点全部复用

重建设置只有 `reconstruction` 读。只改这一段时，`deposit`、`current`、`readout`、`digitizer`、`trigger` 的指纹都和原来相同，节点全部复用，只算新的 `reconstruction` 节点。在 `config.json`（或经 `raser new --from` 复制出的实验副本）的 `reconstruction` 段里把 `threshold` 改为 `15`、`amplitude_threshold` 改为 `20` 后运行：

```bash
raser reco ./my-PiN/signal
```

之后的 `raser analysis` 按新阈值统计。节点只增不减：把阈值改回 `10`，视图指回原来的节点。代码版本和节点记录的不一致时只给一条提示，结果照常复用。每个节点单独加锁，写到一半的节点带 `.part` 后缀。正式运行前可加 `--dry-run`，只打印将要运行的扫描点、环节和作业状态。节点与复用规则见[片与重跑](../lifecycle/slices.md)。

### 上游零事例与多位置空输入

上游 `deposit` 在本作业录得 `0` 个有效事例时，`reconstruction` 随之跳过本作业。多位置实验里某个位置本作业没有能量沉积、也就没有波形时，这个位置直接记 `0` 个事例；同一作业的其他位置照常计算。

触发文件存在且没有记录事例时，写出零行事件表，保留电极顺序、实际使用的边沿、电压阈值、恒比比例和 `hits="signal"`，各列的其余维度与非空表一致。可达幅度检查（第 5 步）先于写零行表：量程来自配置，或该极性方向有样点削顶在轨上（见[数字化器](../core/digitizer.md#量程由波形定)）而阈值超出可达幅度时，触发文件没有记录事例也报错；量程来自波形（`range_from = "waveforms"`）且没有这样的削顶时，波形没有到达轨外的触发电平或重建阈值，这一分片同样记 0 触发或 0 选中，不报错。触发列表中的事例缺少数字波形时，抛出包含数字化文件路径及事例号的 `ValueError`。

### 条、焊盘与阻性层器件的命中位置

独立条、单电极焊盘及含 `resistive_layer` 的阻性层器件均添加 `cluster_x` 和 `cluster_y` 两个 `float64` 列，单位为 $\mu\text{m}$：

- **独立条与单电极焊盘**：条阵列沿 $x$ 轴居中，命中的 `cluster_x` 为 $(l_x - N p_x)/2 + (\bar{i}+1/2)p_x$，其中 $N$ 是条数，$p_x$ 是条间距，$\bar{i}$ 为 `cluster_center`，沿条方向的 `cluster_y` 填 `NaN`。焊盘命中的两列分别为 $l_x/2$ 和 $l_y/2$。
- **阻性层器件（`resistive_layer`）**：按电极名绑定 `device_dict["resistive_layer"]` 物理中心，并在构簇选邻时采用与列序无关的物理拓扑（一维 `strips` 按物理坐标 $x_{\text{ele}}$ 升序取左右紧邻，只写 `cluster_x`、`cluster_y` 填 `NaN`；二维 `pads` 按轴向正交四邻域取紧邻，同时写 `cluster_x` 与 `cluster_y`），对团簇成员求振幅加权几何重心。该计算支持单条、非等间距、任意电极列序与二维焊盘，保留既有 `event`、`selected`、`cluster_size`、`cluster_center`、`cluster_seed`、`amplitude` 原义不变（$\eta$ 校正的 `>= 2` 条、单调有序、等间距前提仍由 `eta_position` 独立要求，见[事件重建（`core/reconstruction`）](../core/reconstruction.md#跨电极成簇与事例选中规则)）。

上述所有几何中，未选中事例的两列均填 `NaN`，零触发时两列均为 `(0,)`。

### 沿用脉冲方向与反向提示

`reconstruction.edge` 写 `null` 时，每个电极沿用 `readout` 给出的 `pulse_edge`（如负脉冲取 `"falling"`，重建时先把扣除基线后的净波形乘以 `-1.0` 翻正，再提取特征）。用 `reconstruction.edge` 指定 `"rising"` 或 `"falling"` 时，这个方向统一用于所有电极；某电极的 `pulse_edge` 与它相反时，计算照常继续，终端为该电极打印一行提示：

```text
<readout_path>: edge <edge> given for <electrode>, whose pulse is <pulse_edge>: its pulses are not seen as the readout makes them
```

这说明所选方向与读出链实际给出的脉冲极性相反。不是有意反向检查时，删掉 `reconstruction.edge`，或改成与 `pulse_edge` 一致的方向。

## 规则

### 内置常数

下表的常数写死在模块代码里：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `MILLIVOLT` | `1.0e-3` | $\text{V/mV}$（代码注释标为 `V`） | `src/raser/core/reconstruction/event_table.py`：把 `threshold` 与 `amplitude_threshold` 从 $\text{mV}$ 换算为 $\text{V}$ 的乘子 |
| `EDGE_SIGN` | `{"rising": 1.0, "falling": -1.0}` | 无 | `src/raser/core/reconstruction/event_table.py`：把净波形按所选方向翻成正向脉冲的极性乘子 |

### 环节命令的解析与启动（`stage_commands.run`）

1. **挂载参数（`register`）**：注册 `reconstruction`（别名 `reco`），挂上共用运行参数及本环节命令选项（上游各环节的设置写在各自的段里，见[电子学读出环节（`stages/readout`）](readout.md)、[数字化环节（`stages/digitizer`）](digitizer.md)和[触发环节（`stages/trigger`）](trigger.md)），执行入口绑定为 `partial(run, "reconstruction")`。
2. **解析实验**：读实验文件夹的 `config.json`，找到它的实验类。
3. **核对环节**：实验类不含 `reconstruction` 环节时退出：

   ```text
   <folder>: the experiment <workflow> has no reconstruction slice; its slices: <names>
   ```

   改用该实验具备的环节命令，或换用含重建环节的实验。
4. **启动**：截止环节设为 `reconstruction`，进入实验所在 project 的上下文、切到实验文件夹后执行，结束后切回原目录。实验文件夹带 `config.json` 时，命令行里的目标被改写成绝对路径，集群上的作业从实验文件夹重新运行原命令时用它。

### 单作业重建（`reconstruction.run` 与 `reconstruct`）

实验的 `reconstruction.hits` 为 `"deposit"` 时（见[跑整链的实验类](README.md#跑整链的实验类)），外层仿真链只构建并运行 `deposit` → `reconstruction`（不排布也不补跑 `field`、`current`、`readout`、`digitizer`、`trigger`），本环节不读波形，下面 1–6 步都不做：读本作业的 `deposit.h5`，取沉积步标为这个位置的能损（没有一步标为这个位置时，取它所属槽位的，即同一槽位各位置共用的能损），调用[事件重建（`core/reconstruction`）](../core/reconstruction.md)的 `table_from_deposits`，把事件表写进 `reconstruction.h5`，再执行第 7 步写出像素击中图。为 `"charge"` 时外层仿真链只构建并运行 `deposit` → `field` → `current` → `reconstruction`（不排布也不补跑 `readout`、`digitizer`、`trigger`），本环节同样不读波形：读本位置的 `current.h5`（多位置为 `current.<位置>.h5`），对这块像素器件调用 `table_from_charges`，阈值从 $\text{fC}$ 乘 `1e-15` 换成 $\text{C}$，写进 `reconstruction.h5` 后执行第 7 步；该位置本作业没有电流文件时记 `0` 个事例且不画图。

1. **多位置预检**：给了位置且该位置本作业没有输入波形时，直接返回 `{"events": 0}`：没有触发文件，或触发一个事例也没记录、而数字化文件不存在或一个事例也没有（例如符合触发里没有波形的槽位）。触发记录了事例而数字化文件缺这些事例时，照常在第 3 步报错。
2. **调用重建**：`reconstruct(数字波形, 被记录事例, 输出事件表, float(threshold), float(amplitude_threshold), tuple(float(part) for part in fractions), edge, device=device, pixels=..., slot=...)`。
3. **读入被记录事例的数字波形**：读 `trigger.h5` 的数据集 `event`，从 `digitizer.h5` 取出这些事例的码，按 $V = (\texttt{code} - 2^{N-1} + 0.5)\cdot\texttt{lsb\_V} + \texttt{offset\_V}$ 换回电压（单位 $\text{V}$，$N$ 为属性 `bits`）；理想示波器写出的文件没有 `code`，直接取它存下的 `voltage`（单位 $\text{V}$）；每个电极第 $k$ 个点（从 `0` 起）的时刻为该电极的 `t0` $+ k\cdot$`sampling_period`（单位 $\text{s}$）。脉冲方向取 `digitizer.h5` 的属性 `pulse_edge`。`digitizer.h5` 里一个事例也没有时抛出

   ```text
   ValueError: <digitizer.h5 的路径> holds no event
   ```

   检查同一作业 `digitizer` 节点及其上游 `readout`、`current` 节点写出的事例数。数字波形的格式见[数字化环节（`stages/digitizer`）](digitizer.md)。
4. **选定脉冲方向（`chosen_edges(edge, waveforms.pulse_edge, waveforms.electrodes)`）**：
   - `edge is None` 时，返回 `list(waveforms.pulse_edge)` 和空提示列表。
   - `edge` 只接受字符串 `"rising"`、`"falling"`（`EDGE_SIGN` 的键）；其他值，包括列表、字典等非字符串，都抛出

     ```text
     ValueError: edge <值>: the thresholds are set on a rising (positive pulses) or a falling (negative pulses) edge
     ```

     改成 `"rising"`、`"falling"`，或删掉这个键让它沿用 `pulse_edge`。
   - `edge` 为 `"rising"` 或 `"falling"` 时，所有电极都用它；对 `pulse_edge` 与它不同的每个电极生成一条提示，`reconstruct` 逐条打印 `f"{readout_path}: {note}"`。
5. **换算阈值、提取特征（`event_table`）**：
   - 传入 `threshold * MILLIVOLT` 与 `amplitude_threshold * MILLIVOLT`（单位 $\text{V}$）。
   - 这两个阈值不是有限数（含 `NaN`，理想示波器也一样）时直接抛出 `ValueError`。量程来自配置（`range_from = "config"`），或量程来自波形（`range_from = "waveforms"`）且该极性方向有样点削顶在轨上（见[数字化器](../core/digitizer.md#量程由波形定)）时，阈值超出该槽位在这个边沿上扣基线后能达到的最大幅度（上升沿取最高码中心减基线，下降沿取基线减最低码中心，基线取重建实际使用的每条已存迹线的脉冲前均值（纯噪声迹线也计入，用 `net_pulse` 算，样点数由共用函数 `baseline_points` 给出），每条基线只与自己电极的边沿配对后取最大）时，抛出 `ValueError`，写明槽位、给定值、区间和边沿，例如 `<digitizer.h5 的路径>: slot digitizer.<位置>: reconstruction.threshold = 5 V is outside the 0 V to 1 V of amplitude above the baseline the falling pulses of this slot can reach`。阈值按扣基线、并按所选边沿翻正之后的正幅度比较，所以非对称量程下合法的下降沿事例照常选中；阈值在这个区间之内、而某个事例的幅度没到它，只是该事例不选中，不是错误。量程来自波形且该方向没有削顶时，超出可达幅度的阈值不报错：任一个阈值（`threshold` 或 `amplitude_threshold`）这样够不到时，事件表照常保留每个被记录的事例，`selected` 全为 `False`、`cluster_size` 为 0、`cluster_center` 为 `NaN`、`cluster_seed` 为 −1（像素团簇列同样清空），另一个阈值选中的事例也不算，并打印 `<digitizer.h5 的路径>: a threshold no amplitude reaches: none of the <N> events is selected`。
   - `fractions` 里有不在 $(0, 1)$ 开区间内的元素时抛出 `ValueError: fractions <非法列表>: a constant fraction lies between 0 and 1`。
   - 触发文件中的事例列表为空时，打印 `<trigger.h5 的路径>: the trigger recorded 0 of <N> events: the event table is empty`（`<N>` 是 `trigger.h5` 的属性 `events_seen`，即 `digitizer.h5` 见过的事例数），照常写出零行表、退出码 0，本点的分析继续；触发条件由 `trigger` 环节在同一份作业日志里打出。调用 `empty_signal_event_table`，沿用同一组阈值、电极、边沿和恒比比例。
   - 对每个事例每个存了波形的电极调用 `net_pulse(samples, baseline_points)`，`baseline_points` 为 $N_{\text{base}}$。采样点数 `<= N_base` 时抛出 `ValueError: <点数> samples, not more than the <baseline_points> of the baseline`，检查模拟时间窗长度与采样间隔 `sampling_period` 是否太短。点数大于 $N_{\text{base}}$ 时扣除前 $N_{\text{base}}$ 点均值 `baseline`（$\text{V}$）、求前 $N_{\text{base}}$ 点总体标准差 `noise`（$\text{V}$），乘以 `EDGE_SIGN[edge]` 翻正后由 `electrode_row` 与 `cluster` 算出单电极特征和跨电极团簇，组成 `EventTable`。
6. **写出（`write_event_table(path, table)`）**。有阻性层几何、独立条或焊盘几何时，先加入位置列 `cluster_x`、`cluster_y`，再把 `EventTable` 写进 `reconstruction.h5`。写完后，某个电极有 $k > 0$ 个事例 `above` 为真而 `ToT` 为 `NaN` 时打印 `<digitizer.h5 的路径>: electrode <电极名>: <k> of <m> events above threshold have no ToT: the pulse is above threshold at the start or the end of the record`，`<m>` 是该电极 `above` 为真的事例数；这些事例照样在表里，`ToT` 为 `NaN` 不改变其他列的值。
7. **写出像素击中图（`_draw_pixel_hitmap` → `draw_hitmap`）**。若器件为独立像素器件（`electrodes == "pixel"` 且不含 `resistive_layer`）、事件表含二维团簇列（`"deposit"`、`"charge"` 或声明了 `reconstruction.hits` 的 `"signal"`），且至少存在 1 个单团簇事例（`clusters == 1` 且 `cluster_x`、`cluster_y` 有限），则向本节点 `plots/` 目录写出 `hitmap.png` 与 `hitmap.pdf`（多位置/多槽位实验为 `hitmap_<位置>.png` 与 `hitmap_<位置>.pdf`；`<位置>` 符合 `[a-z0-9]+(?:_[a-z0-9]+)*` 时原样保留，否则转为小写下划线并附原始槽位名 UTF-8 SHA-256 前 6 位十六进制；采用线性坐标轴与线性色标）。不满足上述任一条件时直接跳过且不报错。本环节没有 `reconstruction.plots` 开关。

## 软件实现

### 源文件分工

- `src/raser/stages/reconstruction.py`：定义 `FEMTOCOULOMB`（飞库到国际单位制换算）、像素击中图分发 `_draw_pixel_hitmap` 和环节入口 `run`；单作业重建函数 `reconstruct`（含反向提示打印）在 [`core/reconstruction/event_table.py`](../core/reconstruction.md)。
- `src/raser/stages/chain.py`：定义按需导入 `reconstruction` 模块的入口 `_reconstruction`。
- `src/raser/stages/stage_commands.py`：注册各环节命令；解析目标实验，核对实验含目标环节，设截止环节并切入实验文件夹执行。
- `src/raser/stages/files.py`：给出各环节在当前作业下的输入输出文件路径（`output`）和图片目录路径（`plots`）。

### 核心数据结构

`EventTable`（`src/raser/core/reconstruction/event_table.py`）：

| 字段 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | `list[str]` | 无 | 读出电极名称，与二维、三维数组第 2 维顺序一致 |
| `threshold` | `float` | $\text{V}$ | 换算为 $\text{V}$ 后的过阈阈值 |
| `amplitude_threshold` | `float` | $\text{V}$ | 换算为 $\text{V}$ 后找团簇 seed 的幅度阈值 |
| `fractions` | `tuple[float, ...]` | 无 | 恒比定时比例，各元素位于 $(0, 1)$ |
| `edges` | `list[str]` | 无 | 各电极实际用的脉冲方向（`"rising"` 或 `"falling"`） |
| `columns` | `dict[str, np.ndarray]` | `baseline`、`noise`、`amplitude` 为 $\text{V}$；`ToA`、`ToT`、`CoG`、`CFD` 为 $\text{s}$；`area` 为 $\text{V}\cdot\text{s}$；`cluster_size` 为个；`cluster_center`、`cluster_seed` 为电极下标；`cluster_x`、`cluster_y` 为 $\mu\text{m}$；其余无单位 | 输出数据集名称到 NumPy 数组的映射 |

## 接口

### 选项与配置键

本环节能设的只有下表这些，写在 `config.json` 的 `reconstruction` 段，普通命令只读不写回。“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `[路径]` | 当前文件夹 | 无 | 实验文件夹 |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 脉冲过阈阈值（环节内乘以 `1e-3` 换算为 $\text{V}$）；用来判定单电极 `above`、计算 `ToA`、`ToT`、`CoG`、`area`，以及种子紧邻电极的入簇条件（默认按列表左右下标，阻性层器件按一跳物理拓扑紧邻） |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的幅度阈值（环节内乘以 `1e-3` 换算为 $\text{V}$）；幅度为正且不低于它的电极作种子，被 `trigger` 记录的事例里找到种子的记为 `selected`，`analysis` 的时间统计用 `selected` 事例 |
| `reconstruction.<位置>.threshold` | 可省略（沿用 `reconstruction.threshold`） | $\text{mV}$ | 多信号位置实验可选：覆写该位置的过阈阈值；省略或写 `null` 时沿用 `reconstruction.threshold` |
| `reconstruction.<位置>.amplitude_threshold` | 可省略（沿用 `reconstruction.amplitude_threshold`） | $\text{mV}$ | 多信号位置实验可选：覆写该位置的团簇种子幅度阈值；省略或写 `null` 时沿用 `reconstruction.amplitude_threshold`，只改该位置阈值时不重算上游和其他位置的重建 |
| `reconstruction.edge` | `null`（各电极沿用 `readout` 给出的 `pulse_edge`） | 无 | 阈值作用的脉冲方向：`"rising"`（正脉冲）、`"falling"`（负脉冲）或 `null`（各电极沿用 `readout` 给出的 `pulse_edge`） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无 | 恒比定时（`CFD`）的幅度比例，每个元素严格位于 $(0, 1)$；写在 `config.json` 的 `reconstruction` 段里 |
| `reconstruction.hits` | 这份示例没有这个键（只有声明了它的实验有，`telescope` 示例写 `"signal"`） | 无 | 击中从哪里来：`"signal"` 读 `trigger` 记录的数字波形；`"charge"` 读 `current` 节点，净电荷按事例总净电荷的符号翻正后达到 `charge_threshold_fC` 的像素记为过阈；`"deposit"` 直接读 `deposit` 节点，沉积了电子-空穴对的像素记为过阈；声明了它的实验缺了报错 |
| `reconstruction.<位置>.hits` | 无 | 无 | 声明了 `reconstruction.hits` 且信号位置多于 `1` 个的实验才有：这个位置自己的击中来源，取值同上；`null` 时沿用 `reconstruction.hits` |
| `reconstruction.charge_threshold_fC`、`reconstruction.seed_charge_threshold_fC` | 无 | $\text{fC}$ | 声明了 `reconstruction.hits` 的实验才有，只给 `"charge"` 的位置：像素过阈与团簇种子的净电荷阈值；有位置取 `"charge"` 时须为有限数、前者大于 `0`、后者不小于前者，否则开跑前报错，没有位置取 `"charge"` 时可为 `null` |

位置自己的击中来源在 `reconstruction` 段里写成以位置名开头的一个键 `"<位置>.hits"`，不写成嵌套对象；省略或写 `null` 时沿用 `hits`。下面这段让位置 `rear` 读净电荷、位置 `front` 沿用 `"deposit"`（`reconstruction` 段的其余设置照常写）。声明了 `reconstruction.hits` 的实验要给自己的 `analysis`，见[跑整链的实验类](README.md#跑整链的实验类)。这类实验里取 `"signal"` 的重建格式版本为 `2`（标准信号重建同为 `2`，兼含阻性层物理邻接构簇、`cluster_x`/`cluster_y` 重心列与像素二维团簇列）：此前写下的旧版本同输入节点不复用，重建重算，`trigger` 及上游节点照常复用（见[节点与指纹](../lifecycle/slices.md#节点与指纹)）。取 `"deposit"` 时使用版本 `1`。以前的同输入节点会重算，按 `deposit.h5` 中的槽位能量窗筛选事例。

```json
"reconstruction": {
  "hits": "deposit",
  "rear.hits": "charge",
  "front.hits": null,
  "charge_threshold_fC": 0.5,
  "seed_charge_threshold_fC": 1.0
}
```

`reconstruction` 段属于分析参数：在 `config.json` 的 `reconstruction` 段里把 `fractions` 写成列表就是该参数自身的取值，不会展开为扫描点。

上游各环节的设置写在各自的段里，见[能量沉积环节（`stages/deposit`）](deposit.md)、[载流子输运与感应电流环节（`stages/current`）](current.md)、[电子学读出环节（`stages/readout`）](readout.md)、[数字化环节（`stages/digitizer`）](digitizer.md)和[触发环节（`stages/trigger`）](trigger.md)。共用运行参数（`-s`、`--seed`、`-b`、`-t`、`-mem`、`--dry-run`）见[命令行接口（`raser`）](../cli.md)和[实验、扫描点与种子](../lifecycle/experiments.md)。

### 读写的文件

- **读：`trigger` 节点的 `trigger.h5` 与 `digitizer` 节点的 `digitizer.h5`**（多位置实验里为同节点下的 `trigger.<位置>.h5`、`digitizer.<位置>.h5`）。`trigger.h5` 的数据集 `event`（`(recorded,)`，`int64`）给出被记录的事例号；`digitizer.h5` 给出这些事例的量化码 `code`（`int16`，理想示波器的文件改存 `voltage`，`float64`）及属性 `electrodes`、`sampling_period`（$\text{s}$）、`lsb_V`（$\text{V}$）、`offset_V`（$\text{V}$）、`bits`、`pulse_edge`、`pre_window`（$\text{s}$，前段长度，定基线采样点数），格式见[数字化环节（`stages/digitizer`）](digitizer.md)。
- **写：`nodes/reconstruction/<节点号>/reconstruction.h5`**（多位置实验里同节点下每个位置一个文件 `reconstruction.<位置>.h5`）。波形表的结构见[事件重建（`core/reconstruction`）](../core/reconstruction.md)。触发文件和数字化输入齐备时，零行表也写入相同的八个属性（含 `charge_threshold` 与 `seed_charge_threshold`）与各数据集。
- **写：`nodes/reconstruction/<节点号>/plots/hitmap.png`、`.pdf`**（多位置/多槽位实验为同节点 `plots/` 下的 `hitmap_<位置>.png`、`.pdf`；触发条件、槽位名哈希与绘图规格见上文第 7 步）。
- **写：`nodes/reconstruction/<节点号>/node.json`**。记下本节点的输入，以及代码版本和运行状态。
- **写：这一代的 `points/<代>/points.json` 与 `points/<代>/<点名>/reconstruction/<作业号>`**。参数表记各点 `reconstruction` 用的节点号；视图软链接指向该节点。只跑到本环节的命令不发布这一代；跑完整条链发布后，同样的内容经 `points/latest/` 查看。
