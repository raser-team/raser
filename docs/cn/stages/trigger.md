# 触发环节（`stages/trigger`）

`trigger` 是仿真链的第 6 个环节，排在[数字化环节（`stages/digitizer`）](digitizer.md)之后、[事件重建环节（`stages/reconstruction`）](reconstruction.md)之前，命令是 `raser trigger`（短命令 `raser trig`）。它读 `digitizer` 节点里的 `digitizer.h5`、`config.json` 的 `trigger` 段写的触发条件，或[触发组件（`components/trigger`）](../components/trigger.md)里独立触发设备的符合条件，像真实触发设备（例如示波器的触发）那样决定哪些事例被记录。被记录事例的事例号写进本环节节点的 `trigger.h5`（位于 `nodes/trigger/<节点号>/`），由视图 `[points/<点名>/]trigger/[<作业号>/]` 指向，交给 `reconstruction`（`reconstruction` 据此从 `digitizer.h5` 读出这些事例的数字波形）。真实设备里属于触发的事都归这里。

## 行为

### 跑到触发

`raser trigger` 在当前文件夹或给定路径的实验上跑到 `trigger`，缺的上游自动补上：

```bash
raser trigger [路径]
raser trig [路径]
```

不给路径就是当前文件夹，给了就是相对或绝对路径。上游的 `field`、`deposit`、`current`、`readout`、`digitizer` 节点指纹相同就复用，不管它们是在哪个点、哪次运行里算出来的；缺的按链的顺序先算。`trigger` 节点同样按指纹复用。代码版本和节点记录的不一致时，只给一条提示，结果照常复用。节点、参数表与复用见[片与重跑](../lifecycle/slices.md)。

### 按幅度阈值触发

`HPK-Si-PiN` 示例默认在 `CH1` 上自动边沿触发（`slope` 与 `level_V` 均为 `null`，见下方[由波形定电平](#由波形定电平)）。若要手动固定面板触发条件（例如下降沿、电平 $-2\ \text{mV}$），在 `config.json` 里写成：

```json
"trigger": {"device": null, "mode": "edge", "source": "CH1", "slope": "falling", "level_V": -0.002}
```

`CH1` 的数字波形向下越过电平的事例记入 `trigger.h5`，没越过的就丢掉。改电平就改 `level_V`。改的是触发条件，所以只得到新的 `trigger` 节点，`digitizer` 及更早的节点照常复用。

### 记录全部有效事例

`mode = "all"` 记录所有至少存了一个电极、且不是只有纯噪声道的事例。不判阈值，所以 `trigger_time` 写 `NaN`，文件写属性 `mode = "all"`，不画 `trigger_amplitude` 图。`source`、`slope`、`level_V`、`channels` 必须都不写（`null`）；配[理想示波器](digitizer.md#理想示波器)时用这个模式，它没有已验证噪声可定 5σ 电平。

### 由波形定电平

`slope` 写 `null` 时，取信源电极的脉冲方向：`digitizer.h5` 的属性 `pulse_edge`，由 [`readout`](readout.md) 按收集电荷的符号和电子学链是否反相定。写明的 `slope` 与信源电极的 `pulse_edge` 相反时照样触发，并打印一行提示：

```text
<trigger 文件>: trigger.slope rising is against the pulses of CH1, which go falling (pulse_edge)
```

`level_V` 写 `null` 时，电平由波形定（式子见[触发（`core/trigger`）](../core/trigger.md#由波形定电平)）：命令行流水线按作业调用 `triggered`，基线取本节点（一个作业、一个位置）全部事例中信源通道脉冲前样点的平均值，噪声取它们的样本标准差，电平取基线减（下降沿）或加（上升沿）5 倍噪声，再向远离基线的方向取到 3 位有效数字，同一扫描点的每个作业各定自己的电平（`hbf` 等示例这样定电平）。若直接调用本模块的点级入口 `triggered_point`（或 `resolve_point_edge`），则汇合同一扫描点全部作业的脉冲前样点定一个共享电平（汇合后按同一规则取整），各作业都用这同一个电平触发（点级入口尚未接入命令行单作业调度）。只用脉冲前窗口，并减去数字化器零相位砖墙带宽滤波在脉冲前的 1 ns 预振铃。

有留空的键时打印一行，例如：

```text
<trigger 文件>: trigger on CH1 falling at -0.0021 V (slope from pulse_edge, level from the waveforms: baseline 0 V, noise 0.00042 V)
```

脉冲前样点全部相同或样本标准差为 0 时，触发时报错。可写出 `trigger.level_V`，或将理想示波器与 `trigger.mode = "all"` 一起使用。信源通道上没有任何波形时电平不定，照常写出没有事例的文件，打印的那一行写 `level unset, no waveform`；这一步在查脉冲前窗口之前，所以 `pre_window <= 1 ns` 也不会把它变成错误。波形短于脉冲前窗口、脉冲前样点少于 2 个或含非有限值时，触发时报错。

自动电平只用于带已验证噪声的真实数字化器。理想数字化器上边沿触发的 `level_V` 留 `null` 时报错，要求写出 `trigger.level_V` 或改用 `mode = "all"`。

量程来自配置（`range_from = "config"`）或该极性方向有样点削顶在轨上（见[数字化器](../core/digitizer.md#量程由波形定)）时，电平（写明的或由波形定出的）超出该槽位数字波形文件能表示的电压区间（`offset_V` ± `full_scale_V`/2）报错，写明槽位、给定值和区间，例如 `ValueError: <digitizer.h5 路径>: slot digitizer.<位置>: trigger.level_V of CH1 = -5 V is outside the -1 V to 1 V the ADC of the slot represents`；量程来自波形（`range_from = "waveforms"`）且该极性方向没有样点削顶在轨上时，波形本身没有达到设定的触发电平，这一分片记 0 触发，不报错。码型触发各通道的电平、独立触发设备各槽位的 `level_V` 同样按此规则检查，方向取边沿的 `slope`、槽位解析后的 `slope`，码型通道 `"low"` 按下降沿、`"high"` 按上升沿；码型触发只要有一个通道的电平这样越界，整个分片记 0 触发，不再求各通道状态的交集；独立触发设备里这样越界的槽位在所有事例里都不命中，记不记录由逻辑式决定。

### 几块器件之间的符合

当前的 `timeres` 使用 `ref`、`dut` 两个槽位。以下提到的三块器件使用相同的符合设备，属于尚未实现的设计。见[三块器件](../bench/timeres.md#三块器件设计当前未实现)。

`timeres` 用独立触发设备 `coincidence`：显式设置 `"level_V": null, "slope": null`，各槽位按自身 `pulse_edge` 和脉冲前样点定 5σ 电平，也可写成按槽位名的字典以支持负脉冲 `ref` 与正脉冲 `dut` 混合极性，按逻辑式和符合时间窗判断整个事例记不记录，各位置记录同一批事例。若各路经不同长度的触发电缆接入外部符合器，可在 `trigger.device` 中写出可选键 `cable_delay_ns`（非负值，单位 $\text{ns}$，可为共享单值、按槽位名的字典或 `null`），把各槽位的触发电缆传播延时加到本地过阈时刻后再判符合；数字化前的模拟电缆延时已包含在波形中，触发电缆延时只改变符合判定与 `trigger_time`，不改变同一被记录事例的数字波形采样值或下游重建时刻。`slope` 或 `level_V` 留空的槽位各打印一行，写法与上面边沿触发的那一行相同，通道处写槽位名。写法见[触发组件](../components/trigger.md#符合条件)。

## 规则

### 执行流程

1. 读 `digitizer` 节点的 `digitizer.h5`（真实数字化器按 `lsb_V`、`offset_V` 把量化码 `code` 换回电压，理想数字化器直接读电压 `voltage`，单位 $\text{V}$），以及 `trigger` 段的触发条件或触发组件里的符合条件。
2. 边沿触发留空的 `slope`、`level_V` 按[由波形定电平](#由波形定电平)定好。
3. 按触发条件逐个事例判断，决定哪些事例被记录：`trigger.device` 为 `null` 时用各位置示波器的边沿、码型触发或 `all` 模式，否则用独立触发设备的符合条件。式子见[触发（`core/trigger`）](../core/trigger.md)。
4. 把被记录事例的事例号数据集 `event`（`int64`）和触发时刻 `trigger_time`（$\text{s}$）写进 `nodes/trigger/<节点号>/trigger.h5`（多位置实验里同节点下每个位置一个文件 `trigger.<位置>.h5`），边沿和码型触发另画本环节的图 `trigger_amplitude`；`all` 模式的 `trigger_time` 为 `NaN`，不画这张图。一个事例也没记下时打印 `<digitizer.h5 的路径>: the trigger recorded 0 of <N> events: <触发条件>`，`<N>` 是 `events_seen`；边沿触发写成 `edge CH1 falling at -0.002 V` 这样（`slope` 或 `level_V` 留空时写由波形定出的斜率与电平，无处可定时写 `level unset, no waveform`），码型触发写成 `pattern CH1 low at -0.002 V, CH2 high at 0.002 V` 这样，`all` 模式写成 `the all trigger`；示波器触发的多位置实验里每个位置各打一行，按扫描点触发时每个作业的日志里各打自己的一行。独立触发设备写成 `the coincidence of trigger.device`，各位置记录同一批事例，只打一行，路径取实验列出的位置里第一个有 `digitizer.<位置>.h5` 的位置的文件，`<N>` 是各位置 `digitizer.<位置>.h5` 里事例号的并集个数。

本环节节点的指纹由 `trigger` 段里用到的设置值、触发组件里用到的部分，以及上游 `digitizer` 节点的节点号组成。

## 软件实现

- `src/raser/stages/trigger.py`：本环节的模块。`triggered(kwargs, position=None, *, together=None)` 用示波器自己的触发，多位置实验里一个位置一片：读本位置的 `digitizer.h5`，触发条件取 `trigger` 段的 `mode`、`source`、`slope`、`level_V`、`channels`，`together` 为与本位置共定电平的全部位置（`chain.expand` 以 `together=True` 展开时给出，否则为 `None`）；上游在这个位置没留下数字波形文件时，本片不写文件，记 0 个事例。`coincident(kwargs, positions)` 用独立触发设备，一片读各位置的 `digitizer.<位置>.h5`、写各位置的 `trigger.<位置>.h5`，设置取 `trigger.device` 的组件内容，没有这个组件时报错；整个位置没留下数字波形文件时，它的槽位在所有事例里都不命中；槽位在某事例是纯噪声道时，照常拿它的数字波形判阈值。两个函数都返回被记录的事例数。`screened_events(kwargs, screen_by, *, coincidence_positions=None)` 为惰性预筛提供触发事例集合：示波器模式读 `trigger.<screen_by>.h5`，独立符合设备模式复用 `core/trigger/job.py:slot_hit_events` 直接在 `digitizer.<screen_by>.h5` 上按同一槽位边沿与过阈逻辑求命中事例。
- `src/raser/core/trigger/`：越过电平、边沿、码型、槽位之间的符合与写出，见[触发（`core/trigger`）](../core/trigger.md)。

## 接口

### 设置

`config.json` 的 `trigger` 段有这些键（单位与示例的值见下表）：

| 键 | 单位 | 含义 | `HPK-Si-PiN` 示例的值 |
| --- | --- | --- | --- |
| `device` | 无 | 槽位：`null` 为示波器自己的触发，条件由下面几个键给；否则是独立触发设备的组件名或带 `name` 的对象 | `null` |
| `mode` | 无 | `"edge"`（边沿触发）、`"pattern"`（码型触发）或 `"all"`（记录全部有效事例） | `"edge"` |
| `source` | 无 | 边沿触发的信源通道 | `"CH1"` |
| `slope` | 无 | 边沿触发越过电平的方向，`"falling"` 或 `"rising"`；`null` 取信源电极的 `pulse_edge` | `null` |
| `level_V` | $\text{V}$ | 边沿触发的电平；`null` 由波形定 | `null` |
| `channels` | 无 | 码型触发各通道的条件 | 不写 |

- **边沿触发**：信源通道 `source` 按 `slope` 越过电平 `level_V` 时触发。`mode`、`source` 必写，`channels` 不写。
- **全通触发**：记录所有至少存了一个电极、且不是纯噪声道的事例，`trigger_time` 写 `NaN`，文件写 `mode = "all"`，不画图；`source`、`slope`、`level_V`、`channels` 都不写。
- **码型触发**：`channels` 里列几个通道，每个给电平 `level_V`（$\text{V}$）和状态 `state`（`"low"`：低于电平，`"high"`：高于电平）；所有通道同时处在各自状态的那一刻触发。`mode`、`channels` 必写，各通道的电平和状态必写，`source`、`slope`、`level_V` 不写。例如：

  ```json
  "trigger": {
      "device": null,
      "mode": "pattern",
      "channels": {
          "CH1": {"level_V": -0.002, "state": "low"},
          "CH2": {"level_V": -0.003, "state": "low"}
      }
  }
  ```

通道写成 `CH1`、`CH2`……，第 $n$ 通道是 `readout.h5` 属性 `electrodes` 里下标为 $n-1$ 的电极；电极多于一台设备的 `channels` 时，编号接着排到下一台。缺了必写的键时报错，指出缺的 `trigger.<键>`；这种触发不用的键写 `null` 与不写等价，写了值就报错。`device` 不为 `null` 时 `mode`、`source`、`slope`、`level_V`、`channels` 都不写，写了就报错：两种触发只能选一种。数字化器组件文件里仍写 `trigger` 时 `digitizer` 环节报错（见[数字化器组件](../components/digitizer.md#键的含义)）。

本环节自身的设置写在 `config.json` 的 `trigger` 段里。它们是分析参数，常规情况下修改配置后重新运行时，已测到的事例可以复用，只重做 `trigger` 及之后的环节；例外是启用[惰性预筛](../bench/timeres.md#惰性预筛)的 `timeres`（需要 `dut` 触发成符合时），`current.ref`、`readout.ref` 与 `digitizer.ref` 排在 `dut` 触发之后，因此修改 `trigger` 设置会同时重算这三个 `ref` 环节。独立触发设备的组件放在 `components/trigger/` 下，由槽位 `trigger.device` 选用，组件内的参数写在该槽位对象中。换设备时，将槽位改成新组件的名字或带新 `name` 的对象，并一并移除原来的覆盖键。公共运行参数见[命令行接口（`raser`）](../cli.md)，配置分段与扫描见[实验、扫描点与种子](../lifecycle/experiments.md)。

### 读写的文件

- **读：`digitizer` 节点的 `digitizer.h5`**（多位置实验为 `digitizer.<位置>.h5`）：数字波形（真实数字化器为量化码 `code` 与 `sampling_period`、`lsb_V`、`offset_V`、`bits` 等，理想数字化器为电压 `voltage` 与 `sampling_period`，属性 `ideal` 区分两者），由[数字化环节（`stages/digitizer`）](digitizer.md)写出，本环节只读。
- **写：`nodes/trigger/<节点号>/trigger.h5`**（多位置实验独立触发设备为同一 `trigger` 节点下的 `trigger.<位置>.h5`，示波器各自触发为各位置节点下的 `trigger.<位置>.h5`）：被记录事例清单，含形状为 `(recorded,)`、类型 `int64`、无单位的数据集 `event`，存通过触发条件的事例编号；形状相同、类型 `float64` 的数据集 `trigger_time`（$\text{s}$），存触发时刻；属性 `events_seen` 为 `digitizer.h5` 里的事例总数；示波器触发写属性 `mode`（`"edge"`、`"pattern"` 或 `"all"`）与 `source`（边沿触发的信源通道，其余模式为空字符串）；边沿触发另有属性 `slope`、`level_V`（$\text{V}$），是实际用的触发沿和电平，`slope_from`（`"config"` 或 `"pulse_edge"`）和 `level_from`（`"config"`、`"waveforms"` 或 `"none"`）记它们从哪里来，`"none"` 时 `level_V` 为 NaN；独立触发设备另有数据集 `seen_event`、`slot_event`、`coincidence_event`（`int64`）与属性 `mode = "coincidence"`、`require`、`slope`、`level_V`、`coincidence_window_s`、`cable_delay_s`、`slots`；下游[事件重建环节（`stages/reconstruction`）](reconstruction.md)据此从 `digitizer.h5` 读取这些事例的数字波形。
- **写：本环节的图与 `nodes/trigger/<节点号>/node.json`**：节点里另含本环节的图与 `node.json`，记下本环节的输入、代码版本和运行状态。`trigger` 采用节点版本 `2`，边沿和符合触发的自动电平取 3 位有效数字。版本 `1` 使用原来的自动电平，版本 `0` 的文件没有 `mode`、`source`，重算。写到一半的节点带 `.part` 后缀，写完才改成正式的名字。
- 完整运行发布后，从 `trigger/` 查看该环节的结果，扫描时使用 `points/<点名>/trigger/`。只有多个作业才在环节下按作业号分目录。只运行到本环节时，程序保留原有的公开视图。
