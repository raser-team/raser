# 载流子输运与感应电流环节（`stages/current`）

`src/raser/stages/current.py` 是八环节仿真链的第 3 个环节 `current`。它承接[能量沉积环节（`stages/deposit`）](deposit.md)节点里的电子-空穴对沉积，以及[场求解环节（`stages/field`）](field.md)在 `<器件 project>/field/nodes/<节点号>/` 下算好的场节点。本环节用器件文件构造器件模型和插值场，调用[载流子漂移与感应电流（`core/current`）](../core/current.md)让电子-空穴对在电场与权重场中漂移，把各读出电极的时域感应电流写进自己的节点 `nodes/current/<节点号>/`，并为每个作业的前 `plots` 个事例画漂移路径与电流图。感应电流交给下游[电子学读出环节（`stages/readout`）](readout.md)；净感应电荷 `charge` 与进入漂移的对数 `sensitive_pairs`（全部对数另记在 `pairs`）交给[统计分析环节（`stages/analysis`）](analysis.md)算电荷收集效率。

多排条形器件通过 `AssembledField.from_central_section` 载入共享节点，按有效偏压和排内位置查询中央场。

## 行为

### 跑到感应电流环节，缺的上游自动补上

`raser current`（短命令 `raser cur`）在当前文件夹或给定路径的实验上跑到 `current` 为止，缺的 `field`、`deposit` 节点先补上：

```bash
raser current [路径]
raser cur [路径]
```

`tct` 的 `current` 环节在标准漂移的基础上再与激光时间脉冲卷积，见[瞬态电流技术测试（`bench/tct`）](../bench/tct.md)。

例如在 `HPK-Si-PiN` 上把 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（改的是 `./HPK-Si-PiN/signal/config.json`），每个扫描点跑 $2$ 个作业，只跑到感应电流环节：

```bash
raser current ./my-PiN/signal -s 2 --seed 1
```

程序先确认器件 `field/` 里有两档偏压的场节点，没有就在作业开始前补算，存进器件 project 的 `field/`；`deposit` 不读 `field.voltage`，因此同 `--seed` 下两个扫描点在参数树上共用同 `2` 个 `deposit` 节点，到 `current` 起分叉为 `voltage_100`、`voltage_200` 共 `4` 个节点（每点 $2$ 个，各分支派生独立子种子），`points/voltage_100/current/<作业号>`、`points/voltage_200/current/<作业号>` 指向各作业的 `current` 节点。之后再跑完整的 `raser signal`，这些节点指纹不变，直接复用，只接着算 `readout` 及以后的环节。

### 找到场节点，构造插值场

所需的场在作业开始前补算，存进器件 project 的 `field/`。作业开始时若场还没就绪，作业报错：

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

这通常发生在跳过了主命令的自动补算，或场节点被中途改动之后。按提示运行 `raser field` 补齐对应偏压与辐照注量的场，再重跑本命令；场的就绪条件、节点命名与补算见[场求解环节（`stages/field`）](field.md)。

随后本环节取本次运行的辐照注量（`field.irradiation_flux` 不为 `null` 时用它，为 `null` 时取器件文件的 `defect.irradiation_flux`，器件文件没有 `defect` 块时为 $0\ \text{cm}^{-2}$）和偏压（单位 $\text{V}$），用 `folder_of` 取该偏压、辐照注量与 `field.mode` 下已就绪的场，构造[场求解与加载（`core/field`）](../core/field.md)的 `DevsimField`，向漂移计算提供插值电场、导电区标志、俘获率、权重电势与一维平面增益接口。

### 零沉积事例与多位置按探测器过滤

上游 `deposit` 在本作业录得 $0$ 个有效事例时，`current` 随之跳过本作业。

本环节从 `deposit.h5` 的 `edep_min.<槽位>`、`edep_max.<槽位>` 属性读取能量窗；设有任一边界时按槽位累加同一事例的沉积能量（MeV），仅漂移总能量大于零且落在含端点区间内的事例。省略一侧边界时不检查该侧；两侧都未设置时不过滤。无名的单器件使用 `Device`；有命名槽位时使用该槽位。某位置无合格事例时写出不含事例的电流文件、记 0 个事例，其他位置照常运行，下游 `readout` 照样为它写出噪声谱，`digitizer` 给它补纯噪声窗；单电流切片没有合格事例时结束依赖该切片的作业步骤。

不给位置时，沉积文件没有标记提前结束却不含任何记录事例（例如被手动改过），计算入口报错：

```text
ValueError: <deposits_path> holds no event: there is no current to write
```

这说明输入的沉积文件为空或已损坏。删掉这个 `deposit` 节点后重跑。

### 逐事例漂移、写出感应电流与单事例绘图

有沉积事例时，本环节用器件文件构造[器件模型（`core/device`）](../core/device.md)的 `Detector`，逐事例筛选器件边界与电极阵列投影范围内的沉积步（多位置只保留 `detector` 等于该位置的沉积步，只为该位置有沉积的事例写行）。它在 `DevsimField` 中推进载流子漂移、热扩散、辐照俘获衰减及可选的雪崩倍增，按 Shockley-Ramo 定理累计各读出电极的时域感应电流与净感应电荷，逐事例将稀疏行追加写入同目录下的临时文件。全部事例写完并完成绘图后才替换目标电流文件。对前 `plots` 个事例，程序在清除上次留下的同类图后绘制漂移路径图、非零电流电极的波形图，以及（条形或像素器件时）电极收集电荷图。图放在本环节自己的输出里。

全部事例写完后，作业日志汇总各类停止原因的团簇数和载流子数；有团簇停在无场区（`"no_field"`）时打印警告：

```text
<clusters> clusters (<carriers> carriers) stopped where the field has no value, the first in event <event> at x, y, z = <x>, <y>, <z> um: what they would have induced further on is missing
```

这说明漂移路径落到了场网格没覆盖的坐标，后面的感应电流缺了。检查器件尺寸与场网格范围是否一致。

以上例 $200\ \text{V}$ 点作业 `0` 的 `current.h5` 为例：`current` 读入 `deposit` 节点的 `deposit.h5`（$200$ 个事例）和场节点里 $200\ \text{V}$ 的电场与 `top` 电极权重场，写出 `current.h5`，并在节点内 `plots/` 下为前 $100$ 个记录事例各画 `drift_path_<事例号>` 与 `current_<事例号>`（各有 `.png`、`.pdf`；`HPK-Si-PiN` 是单电极 `pad` 器件，`charge_per_electrode_<事例号>` 只为条形或像素器件画）。这个旧版示例的文件属性（`attrs`）为 `dt = 5e-12`（1D 器件默认时间箱宽度，单位 $\text{s}$）和 `electrodes = ['top']`（读出电极名列表），数据集（`datasets`）如下：

| 数据集名 | 示例形状 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `event` | `(200,)` | `int64` | 无 | 记录事例的 Geant4 编号 |
| `t0` | `(200,)` | `float64` | $\text{s}$ | 首个时间箱左边界时刻 |
| `count` | `(200,)` | `int64` | 箱 | 每个事例的时间箱数 |
| `pairs` | `(200,)` | `float64` | 对 | 倍增前的输入电子-空穴对总数 |
| `sensitive_pairs` | `(200,)` | `float64` | 对 | 器件内且电极阵列上方非导电区产生、实际参与漂移的对数 |
| `carriers_without_field` | `(200,)` | `float64` | 个 | 因遇到无场区（`"no_field"`）停止的未俘获载流子总数 |
| `charge` | `(200, 1)` | `float64` | $\text{C}$ | 各电极带符号净感应电荷 |
| `stored` | `(200,)` | `int64` | 个 | 每个事例中存储的非零电流电极数 |
| `index` | `(196,)` | `int64` | 无 | 被存储电极在 `electrodes` 中的下标（$200$ 个事例中有 $196$ 个产生非零电流） |
| `current` | `(245196,)` | `float64` | $\text{A}$ | 所有存储电极按时间箱展开拼接的一维平均感应电流 |

`index` 长度为 `196`，表示 $200$ 个记录事例中有 $196$ 个的感应电流写进了 `current`，其余 $4$ 个在全部时间箱上都为零。下游读取时按 `stored` 与 `count` 切分 `index` 和 `current`，把未存储的电极还原为零。

下面两张图不出自上表的 $200$ 事例样本，而是另一次每作业 $50$ 个事例的独立运行（副本 `./my-PiN`，$200\ \text{V}$ 点作业 `0` 的事例 `1055`）。

![HPK-Si-PiN 单事例载流子漂移路径](../../images/current/drift-path-HPK-Si-PiN.png)

`HPK-Si-PiN` 单个事例的载流子漂移路径图，上方为器件三维体区内的轨迹，下方为 $x$-$z$ 平面内的沉积点、电子与空穴轨迹（坐标单位 $\mu\text{m}$）。

图由 `raser signal my-PiN -s 2 --seed 1` 画出（`my-PiN` 由 `raser new --from HPK-Si-PiN` 复制，`config.json` 里 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`），取自 `200 V` 第 `0` 个作业 `current` 节点的 `plots/drift_path_1055.png`。

![HPK-Si-PiN 单事例感应电流](../../images/current/event-HPK-Si-PiN.png)

`HPK-Si-PiN` 单个事例在 `top` 电极上的感应电流图，分别画出电子分量、空穴分量与总感应电流随时间的变化（横轴 `Time [ns]`，纵轴 `Current [μA]`）。

图由 `raser signal my-PiN -s 2 --seed 1` 画出（`my-PiN` 由 `raser new --from HPK-Si-PiN` 复制，`config.json` 里 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`），取自 `200 V` 第 `0` 个作业 `current` 节点的 `plots/current_1055.png`。

### 复用与重算

`current` 是测量环节，它的指纹包括本环节用到的设置值、器件文件里它用到的部分、上游 `deposit` 与场的节点号，以及种子（由作业种子派生，见[实验、扫描点与种子](../lifecycle/experiments.md#种子)）。指纹相同就复用，不论是在哪个点、哪次运行里算的；改了偏压、注量或 `current.plots`，算成新节点，旧节点留着，改回去时视图指回旧节点。`current.record_steps` 是可选设置：`config.json` 里不写它时它不进指纹，已有节点照常复用且没有 `drift_steps.h5`；写成 `true` 后它进指纹，算成新节点并写 `drift_steps.h5`。从没开这个设置的旧节点里读逐步记录会报错，不会当成没有损失。代码版本和节点记录的不一致时只给一条提示，结果照常复用。每个节点单独加锁，写到一半的节点带 `.part` 后缀，写完才改成正式的名字。节点与复用规则见[片与重跑](../lifecycle/slices.md)。

## 规则

### 内置常数

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `STAGES["current"]` | `("cur", "the induced currents, after the deposits and the field", ...)` | 无 | `src/raser/stages/stage_commands.py`：`raser current` 的短命令与帮助说明 |

### 环节命令的解析与启动（`stage_commands.run`）

1. **挂载参数（`register`）**：注册 `current`（别名 `cur`），挂上共用运行参数及本环节命令选项（上游各环节的设置写在各自的段里，见[场求解环节（`stages/field`）](field.md)和[能量沉积环节（`stages/deposit`）](deposit.md)），执行入口绑定为 `partial(run, "current")`。
2. **解析实验**：读实验文件夹的 `config.json`，找到它的实验类。
3. **核对环节**：实验类不含 `current` 环节时退出：

   ```text
   <folder>: the experiment <workflow> has no current slice; its slices: <names>
   ```

4. **启动**：截止环节设为 `current`，进入实验所在 project 的上下文、切到实验文件夹后执行，结束后切回原目录。实验文件夹带 `config.json` 时，命令行里的目标被改写成绝对路径，集群上的作业从实验文件夹重新运行原命令时用它。

### 场定位与插值场构造（`current.solved`）

1. **定位场目录（`folder_of(kwargs)`）**：按本次运行的偏压、`field.irradiation_flux`（为 `null` 时取器件文件的 `defect.irradiation_flux`，无 `defect` 块时为 $0\ \text{cm}^{-2}$）与 `field.mode` 取已就绪的场节点；没有时报

   ```text
   FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
   ```

   场的就绪条件、节点命名与补算见 [场求解环节（`stages/field`）](field.md)。
2. **构造插值场**：调用 `devfield.DevsimField`，传入器件、偏压、读出电极、器件范围、场目录、节距与电极数。普通器件传入读出接触、节距和电极数。器件有 `resistive_layer` 时使用该层的 `contact`，以器件横向尺寸和每轴一个电极检查整面权重势的网格。感应电荷仍按原有 RC 格点的节距和数量分配。

### 感应电流计算（`current.currents`）

1. **校验器件**。提供器件定义时先调用 `signal_device`。器件设有 `direct_edep: true` 时抛出含器件名及 `direct_edep` 的 `ValueError`。
2. **槽位筛选**。读取作业沉积，按槽位能量窗筛选事例；标准 `current` 切片使用版本 `3`（版本 `2` 按导电边界切分能损步，版本 `3` 对没有事例的位置也写文件），使旧的电流节点重新计算。
3. **写出感应电流（`write_induced_currents`）**：
   - 传入已选事例；直接调用写入函数时可从沉积文件读取事例。不给 `detector` 时空输入会抛出 `ValueError(f"{deposits_path} holds no event: there is no current to write")`。
   - 给了 `detector=position` 时，用 `deposits_in(record, detector)` 只留 `record.detector` 等于该位置的沉积步，并滤掉没有沉积步的事例；该函数按保留索引一并保留 `x_start`、`y_start`、`z_start` 等可选列。过滤后为空时写出只有电极名和 `dt`、不含事例的文件，不读场（`my_f` 可为 `None`）。
   - 逐事例构造 `CalCurrent(my_d, my_f, record.pairs, positions, keep_drift_paths=(count < plots))`：事例同时带 `x_start`、`y_start`、`z_start` 时按这三列传 `step_starts`，让跨越导电边界的能损步先切分；三列全无时传 `None`，只有一部分时抛出 `ValueError` 并写明缺哪一列。激光沉积的起点与位置重合，零长步不切分；`CalCurrentLaser` 直接构造时不传 `step_starts`。由同一个 `CurrentsWriter` 经 `writer.append_sparse(sparse_event(record.event, my_current))` 追加写进同目录的临时文件夹，全部事例写完、画完才替换已有的电流文件，中途失败时它不变；`plots > 0` 时开画前先删掉 `plot_path` 里上次留下的 `current_`、`drift_path_`、`charge_per_electrode_` 开头的 `.png`、`.pdf`、`.root` 图（`.root` 是以前版本画的），其他文件不动；`count < plots` 时画轨迹图、波形图，以及（`my_d.is_strip` 或 `my_d.is_pixel` 为真时的）各电极电荷图。
   - 非空事例使用 `DevsimField` 或 `AssembledField` 时，`currents` 将已加载场的绝对目录和器件参数交给 `_SolvedFieldLoader`。子进程据此重建同一份场解。分片条件和进程预算见[感应电流](../core/current.md#按事例分片计算)。空位置仍不加载场。
   - 全部事例结束后调用 `log_ends(ends, without_field)` 汇总停止原因。

## 软件实现

### 源文件分工

- `src/raser/stages/current.py`：`solved(my_d, kwargs)` 调用 `folder_of` 取场目录并构造 `DevsimField`；`currents(kwargs, position=None, *, detector=None, screen_by=None, coincidence_positions=None)` 复用 `core/deposit/deposits.py:hits_slot` 做槽位能量窗筛选、构造 `Detector`、拼出输出与绘图路径并调用 `write_induced_currents`。当多位置实验（如 `timeres`）传入 `screen_by` 时，先按 `stages/trigger.py:screened_events` 取得触发事例集合并只漂移落入该集合的合格事例，同时在 `current.<位置>.h5` 属性与 `node.json` 的 `notes` 中写入 `pre_screened_by` 和 `pre_screened_skipped`；筛选后无事例时同样按版本 `3` 写出不含事例的电流文件且不读场。
- `src/raser/stages/chain.py`：定义按需导入 `current` 模块的入口 `_currents` 和作业开始时核对场是否就绪的 `_field`。
- `src/raser/stages/stage_commands.py`：注册各环节命令；解析目标实验，核对实验含目标环节，设截止环节并切入实验文件夹执行。
- `src/raser/stages/files.py`：给出本环节在当前作业下的输出文件路径。

### 核心数据结构

`currents(kwargs, position=None)` 与 `solved(my_d, kwargs)` 从运行字典 `kwargs` 读取：

| `kwargs` 键名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `"det_name"` | `str` | 无 | 当前器件名称 |
| `"_files"` | `dict` | 无 | 组件文件内容，`kwargs["_files"]["device"]` 是已写入本次偏压（单位 $\text{V}$）的器件 JSON 字典 |
| `"irradiation_flux"` | `float \| None` | $\text{cm}^{-2}$ | 本次运行的辐照注量（$1\ \text{MeV}$ 中子等效注量）；由 `folder_of` 用于定位场节点（为 `None` 时取器件文件的 `defect.irradiation_flux`） |
| `"plots"` | `int` | 事例（个） | 每个作业画单事例漂移路径与电流图的事例数上限 |
| `"record_steps"` | `bool`（可缺） | 无 | 是否另写逐步漂移记录 `drift_steps.h5`；`config.json` 没写时不在 `kwargs` 里 |

## 接口

### 选项与配置键

本环节能设的只有下表这些；截止环节、传给 `CalCurrent` 的热扩散开关 `diffusion=True` 和绘图文件名都写死在代码里。设置在 `config.json` 中按“段.键”分置，普通命令只读 `config.json`、不写回它（如在 `field` 段写 `"voltage": 100` 或写成列表展开扫描）。共用运行参数（`-s`、`--seed`、`-b`、`-t`、`-mem`、`--dry-run`）见[命令行接口（`raser`）](../cli.md)和[实验、扫描点与种子](../lifecycle/experiments.md)；上游各环节的设置写在各自的段里，见[场求解环节（`stages/field`）](field.md)和[能量沉积环节（`stages/deposit`）](deposit.md)；器件几何、电极、温度、材料、掺杂、辐照模型与雪崩倍增键见[载流子漂移与感应电流（`core/current`）](../core/current.md)。配置键的“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值，括号里是别的示例写的不同值；`config.json` 缺了要用的键时报错，指出缺的“段.键”。

| 段.键或命令行选项 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `[路径]` | 当前文件夹 | 无 | 实验文件夹 |
| `current.plots` | `100`（`timeres`、`cflm` 示例为 `0`，`bmos` 示例为 `1`） | 事例（个） | 每个作业画 `current` 自己的图：漂移路径、电极电流和（条形/像素器件）收集电荷图的事例数上限，$\le 0$ 时不画；漂移路径用 `deposit` 交来的沉积列表画。多位置实验中每个位置各自从该位置有沉积的事例数起；改它让 `current` 及下游重算 |
| `current.record_steps` | 不写（可选设置，只能写 `true` 或 `null`） | 无 | 写 `true` 时每个作业另写逐步漂移记录 `drift_steps.h5`：每个团簇的路径、出发时的载流子数与各步末存活数（见[载流子漂移与感应电流](../core/current.md#drift_stepsh5-文件格式)）；文件大小随“团簇数 × 步数”增长。写 `null` 也不记录，但 `null` 是节点的一个输入值，与不写这个键不是同一个节点；写 `false` 或别的值报 `ValueError`，不要记录就不写这个键。`tct` 与 `cflm` 的 `config.json` 没有这个键 |
| `field.voltage` | `200.0`（写 `null` 时取器件文件里的偏压） | $\text{V}$ | 器件偏压，属于 `field` 段；决定取哪一档偏压的场，改它会让场、`current` 及下游重算 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 器件辐照注量（$1\ \text{MeV}$ 中子等效注量），属于 `field` 段；决定取哪一个注量的场，改它会让场、`current` 及下游重算 |

### 读写的文件

- **读：`deposit` 节点里的 `deposit.h5`**。`current` 从中读记录事例的 Geant4 编号 `event`、沉积步所属逻辑体名 `detector`、局部坐标 `x`/`y`/`z`（$\mu\text{m}$）、全局时间 `t`（$\text{s}$）及电子-空穴对数 `pairs`（对）；格式见[能量沉积环节（`stages/deposit`）](deposit.md)。
- **读：`<器件 project>/field/nodes/<节点号>/` 里的场节点**。由 `raser field` 写出。`DevsimField` 读 `Potential_<V>V.pkl`、`Conductive_<V>V.pkl`、`NetDoping_0V.pkl`（TCAD 导入为 `NetDoping_<V>V.pkl`）、`TrappingRate_n_<V>V.pkl`、`TrappingRate_p_<V>V.pkl` 及 `weightingfield/<电极>/Potential_<V>V.pkl`；各文件的数据结构与单位见[场求解与加载（`core/field`）](../core/field.md)。
- **写：`nodes/current/<节点号>/current.h5`**（多位置实验里同节点下每个位置一个文件 `current.<位置>.h5`）。上游 `deposit` 有记录事例、且（多位置实验中）该位置本作业有沉积步时写出，逐事例写入临时文件，全部写入和绘图成功后才替换旧文件。它交给 `readout` 求输出波形，`charge`（$\text{C}$）与 `sensitive_pairs`（对，进入漂移的对数；全部对数 `pairs` 同样写出）也交给 `analysis` 算电荷收集效率；HDF5 属性（`n_electrodes`、`dt`［$\text{s}$］）与全部数据集的形状、类型与单位见[载流子漂移与感应电流（`core/current`）](../core/current.md)。
- **写：`nodes/current/<节点号>/plots/` 里的单事例图**。`plots > 0` 时为前 `plots` 个事例写出（写前先删掉这个文件夹里上次留下的同类图），每张图有 `.png`、`.pdf` 两份：三维与 $x$-$z$ 平面漂移路径图 `drift_path_<事例号>`（坐标单位 $\mu\text{m}$；沉积带 `track_id` 时同一径迹的沉积点按步序连成线）、电流分量波形图 `current_<事例号>`（多个读出电极时各非零电流电极一张 `current_<事例号>_electrode_<k>`，`<k>` 从 `1` 起；横轴 `Time [ns]`、纵轴 `Current [μA]`），以及条形（`strip`）或像素（`pixel`）器件的各电极电荷图 `charge_per_electrode_<事例号>`（数值为各电极的净电荷，单位 $\text{fC}$）；内容与坐标单位见[载流子漂移与感应电流（`core/current`）](../core/current.md)。
- **写：`nodes/current/<节点号>/drift_steps.h5`**（多位置实验里为 `drift_steps.<位置>.h5`）。只在 `current.record_steps` 为 `true` 时写出，与 `current.h5` 同时换成正式文件；该位置没有事例时写一个没有团簇的文件。
- **写：`nodes/current/<节点号>/node.json`**。记下本节点的输入，以及代码版本和运行状态。
- 完整运行发布后，从 `current/` 查看该环节的结果，扫描时使用 `points/<点名>/current/`。只有多个作业才在环节下按作业号分目录。只运行到本环节时，程序保留原有的公开视图。
