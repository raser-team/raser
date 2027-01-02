# 触发组件（`components/trigger`）

`components/trigger/` 放独立触发设备的触发条件，描述一台真实触发设备按什么条件决定记录哪些事例。[`trigger`](../stages/trigger.md) 环节读这里的组件，从 [`digitizer`](../stages/digitizer.md) 输出的数字波形里挑出满足条件的事例，交给 [`reconstruction`](../stages/reconstruction.md)；一个事例记不记录，由触发条件决定。示波器自己的触发不用组件，条件写在 `config.json` 的 `trigger` 段（见[触发环节的设置](../stages/trigger.md#设置)）。

查找组件时，project 文件夹里自己的组件优先，找不到再到组件库按名字找。

## 组件文件

一个组件文件描述一台触发设备，文件名就是组件名，在实验 `config.json` 的 `trigger` 段里用 `device` 按名字选用。需要几块器件同时过阈的符合触发（例如 [`timeres`](../bench/timeres.md)），符合条件也写在触发组件里。库里的 `coincidence.json` 是一台甄别加符合的逻辑单元：

```json
{
    "level_V": -0.002,
    "slope": "falling",
    "require": "all",
    "coincidence_window_ns": null
}
```

## 键的含义

| 键 | 单位 | 含义 | `coincidence` 的值 |
| --- | --- | --- | --- |
| `level_V` | $\text{V}$ | 幅度阈值。`null` 时各槽位按自身 `pulse_edge` 和脉冲前样点定 5σ 电平（$b \mp 5s$），真实数字化器再向远离基线的方向取到 3 位有效数字（见[触发（`core/trigger`）](../core/trigger.md#由波形定电平)）；单值时各槽位共用；写成按槽位名的字典时各槽位分别设（每项可为数值或 `null`），如 `{"dut": 0.002, "ref": -0.005}`；字典须恰好含全部槽位，缺、多或空字典报错 | `-0.002` |
| `slope` | 无 | 越过阈值的方向。`null` 时各槽位取各自 `digitizer.<槽位>.h5` 中由 `readout` 写出的 `pulse_edge`；`"falling"` 或 `"rising"` 时各槽位共用；写成按槽位名的字典时各槽位分别设（每项可为 `"falling"`、`"rising"` 或 `null`），支持负脉冲 `ref` 与正脉冲 `dut` 混合极性，如 `{"ref": "falling", "dut": "rising"}` | `"falling"` |
| `require` | 无 | 符合条件的逻辑式 | `"all"` |
| `coincidence_window_ns` | $\text{ns}$ | 符合时间窗，$\ge 0$；`null` 为不卡时间 | `null` |
| `cable_delay_ns` | $\text{ns}$ | 可选键，触发电缆传播延时，$\ge 0$。省略或 `null` 时各槽位为 $0$；单值时各槽位共用；写成按槽位名的字典时各槽位分别设（每项为非负有限数或表示 $0$ 的 `null`），如 `{"ref": 5.05, "dut": 0}`；字典须恰好含全部槽位，缺槽位、多槽位或空字典报错 | 省略（默认 `0`） |

### 符合条件

- **槽位与命中**：逻辑式的操作数是实验器件表里的槽位名（由字母、数字、`_`、`-` 组成）。一个槽位命中，指它的任一电极的波形按该槽位解析后的 `slope` 越过该槽位解析后的 `level_V`（`null` 取该槽位的 `pulse_edge` 和自身脉冲前样点所定的 5σ 电平；`level_V` 为 `null` 且本作业该槽位无波形时电平未定、不命中）；命中时刻取其中最早的越过时刻。越过的判断和时刻见[触发（`core/trigger`）](../core/trigger.md#越过电平)。
- **逻辑式**：槽位名用 `AND`、`OR` 和括号连接，例如 `"dut AND (ref1 OR ref2)"`，也可以只写部分槽位（例如只由参考道开窗的 `"ref"`）。`AND` 比 `OR` 先结合。`"all"` 是全部槽位用 `AND` 连接的简写，`"any"` 是全部槽位用 `OR` 连接的简写。式里出现器件表里没有的槽位名时报错；未出现在式里的槽位不参与触发判断，但整窗随同一批被记录事例读出。
- **时间窗与触发电缆延时**：各槽位本地命中时刻 $t_s$ 加上该槽位的 `cable_delay_ns` 传播延时 $\tau_{\text{trig},s}$（省略或 `null` 时为 $0$），得到到达外部符合器的时刻 $t_s' = t_s + \tau_{\text{trig},s}$。`coincidence_window_ns` 为 $W$ 时，只有到达时刻落在同一个宽 $W$ 的时间段里的槽位才一起算：存在一个时刻 $t$，到达时刻在 $[t - W,\ t]$ 里的那些槽位使逻辑式成立，这个事例才被记录，触发时刻取最早的这样的 $t$。`null` 时所有命中的槽位一起算，触发时刻取使逻辑式成立的最早到达时刻。模拟电缆延时已包含在数字波形中，此处只加数字化后的触发电缆延时；`cable_delay_ns` 可改变哪些事例通过符合，但不改变单槽位过阈记录（`slot_event`）、数字波形采样值和下游重建时刻。
- **$N$ 个里至少 $k$ 个**：`AT_LEAST(k: a, b, c)`，槽位 `a`、`b`、`c` 里至少 $k$ 个命中时为真，可以和 `AND`、`OR` 混用，例如 `"AT_LEAST(6: l1, l2, l3, l4, l5, l6, l7, l8) AND dut"`。

一个事例记不记录，由这里的触发条件决定；要调触发阈值，改触发条件。[`reconstruction`](../stages/reconstruction.md) 段里的 `reconstruction.threshold` 和 `reconstruction.amplitude_threshold` 是重建用的阈值，作用在已被记录的事例上：`reconstruction.threshold` 用于过阈定时；`reconstruction.amplitude_threshold` 是团簇种子通道的幅度阈值，被记录的事例里找到种子的记为 `selected`。

`trigger.device` 是槽位，组件里的量在 `config.json` 中按“段.槽位.键”寻址：独立触发设备的量写成 `trigger.device.<键>`（写入 `trigger.device` 对象的键下）；`trigger` 段是分析参数，其中的列表是参数自身值，不是扫描。选用独立触发设备时，`trigger` 段的其他键留空；示波器的触发条件写在 `config.json` 的 `trigger` 段。换设备时把 `trigger.device` 写成新的组件名字符串（或带新 `name` 的对象），原来对象里的覆盖键需一并去掉。环节本身的设置见[触发环节](../stages/trigger.md#设置)。

## 读进程序以后怎么用

`trigger` 环节读 `trigger` 段和触发条件，逐个事例判断，把被记录的事例写进 `nodes/trigger/<节点号>/`。`trigger.device` 选了独立触发设备时，由它按符合条件对整个事例判断一次，各位置记录同一批事例；`trigger.device` 为 `null` 时，各位置由各自示波器的触发条件判断。组件里它用到的部分进 `trigger` 节点的指纹，常规情况下改了触发条件得到新的 `trigger` 节点，下游的 `reconstruction`、`analysis` 跟着得到新节点，上游的 `digitizer` 节点照常复用；例外是启用[惰性预筛](../bench/timeres.md#惰性预筛)的 `timeres`（`require` 要求 `dut` 触发时），`current.ref`、`readout.ref` 与 `digitizer.ref` 依赖 `trigger.device` 与 `digitizer.dut`，修改触发条件也会重算这三个 `ref` 环节。节点、指纹与复用见[片与重跑](../lifecycle/slices.md)。

## 库里有哪些组件

| 组件名称 | 设备 | 出处 | 适用 |
| --- | --- | --- | --- |
| `coincidence` | 甄别加符合的逻辑单元 | 无（通用逻辑，阈值取 `MXR608A` 实测时的触发电平 $-2\ \text{mV}$） | 几块器件之间的符合，例如 `timeres` |

示波器自己的触发条件写在 `config.json` 的 `trigger` 段，见[触发环节的设置](../stages/trigger.md#设置)。
