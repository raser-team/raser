# 仿真链与环节入口（`stages`）

`src/raser/stages/` 承接[命令行接口（`raser`）](../cli.md)分发的环节命令，以及测试、应用的整链运行。仿真链由八个环节组成，依次是 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`，地位相同。每个环节本身是完整的工作流，可以单独跑，也可以从后往前拼起来跑。本包把链组装起来，为每个环节注册命令和选项，把环节命令的路径解析成实验文件夹，并把运行截到目标环节。每个环节在一组输入下算出的结果是一个节点，存在实验文件夹的 `nodes/<环节>/<节点号>/` 下，由视图 `[points/<点名>/]<环节>/[<作业号>/]` 指向（`deposit` 到 `reconstruction` 每个作业一个节点，`field`、`analysis` 每个扫描点一个）；器件的场节点存在 `<器件 project>/field/nodes/<节点号>/` 下，被这块器件的各个实验共用。被测槽位与参考槽位见[实验、扫描点与种子](../lifecycle/experiments.md)。节点、参数表 `points.json` 与复用交给[片与重跑](../lifecycle/slices.md)，配置与扫描点交给[实验、扫描点与种子](../lifecycle/experiments.md)，作业交给[作业与集群](../lifecycle/jobs.md)。各环节分别是[场求解环节（`stages/field`）](field.md)、[能量沉积环节（`stages/deposit`）](deposit.md)、[载流子输运与感应电流环节（`stages/current`）](current.md)、[电子学读出环节（`stages/readout`）](readout.md)、[数字化环节（`stages/digitizer`）](digitizer.md)、[触发环节（`stages/trigger`）](trigger.md)、[事件重建环节（`stages/reconstruction`）](reconstruction.md)和[统计分析环节（`stages/analysis`）](analysis.md)。

链按槽位选出共享场的 project。参考槽位使用槽位声明的器件 project，应用的被测槽位使用已解析的器件文件中 `det_name` 对应的 project，测试的被测槽位使用当前器件 project。检查场是否就绪、启动求解、记录节点号、更新视图和作业读取场时，都按这套规则选用 project。按名字选的器件 project 都是命令所在目录下的 `./<器件>/`；为补算共享场建它时不复制内置模板，安装目录里不写任何东西。

## 行为

### 链

```mermaid
flowchart LR
    FLD["1. field"] --> CUR["3. current"]
    DEP["2. deposit"] --> CUR
    FLD --> RDO["4. readout"]
    CUR --> RDO
    RDO --> DIG["5. digitizer"]
    DIG --> TRG["6. trigger"]
    TRG --> RECO["7. reconstruction"]
    DEP --> ANA["8. analysis"]
    CUR --> ANA
    RECO --> ANA
```

| 环节 | 命令 | 读哪几个环节的节点 | 做什么 |
| --- | --- | --- | --- |
| `field` | `raser field`（`fld`） | 无 | 算器件里的电场、权重场、IV/CV |
| `deposit` | `raser deposit`（`dep`） | 无 | 用 Geant4 算粒子沉积的能量 |
| `current` | `raser current`（`cur`） | `field`、`deposit` | 让载流子在场中漂移，算电极上的感应电流 |
| `readout` | `raser readout`（`rdo`） | `field`、`current` | 根据感应电流和电路计算波形。支持调温的前端默认采用所在槽位的传感器温度，也可以单独指定温度 |
| `digitizer` | `raser digitizer`（`digi`） | `readout` | 按示波器或数字化板的采样和量化把波形变成数字波形 |
| `trigger` | `raser trigger`（`trig`） | `digitizer` | 按真实触发设备的条件决定记录哪些事例 |
| `reconstruction` | `raser reconstruction`（`reco`） | `trigger` | 从波形里取击中时间和幅度，束流测试里做径迹拟合 |
| `analysis` | `raser analysis`（`ana`） | `deposit`、`current`、`readout`、`reconstruction` | 统计效率和时间分辨，将读出电路的条电容和等效噪声电荷写入单点结果和跨点统计表，在 `<实验>/analysis/` 下绘制趋势图 |

`readout` 从 `field` 取器件的等效电路。`analysis` 对整个实验的结果负责：每个扫描点有自己的结果，跨点的统计和趋势图直接放在 `<实验>/analysis/` 下。其余每个环节的图放在这个环节自己的节点里。

实验有多个器件时，每个器件各有自己的场（只有一个参考槽位时也按槽位名取器件和场）；`direct_edep` 槽位只在 `deposit` 里记录沉积能量，没有场，也没有 `current` 及其下游；实验有多个位置时（例如 `cflm` 的 `1` 个器件 `24` 个位置或 `timeres` 的 `ref` 与 `dut`），每个位置各跑一遍 `current` 及其下游，读的是同一份沉积和对应器件的场；选用独立触发设备 `trigger.device` 时，各信号位置合并成一个共享的 `trigger` 片（同一 `trigger` 节点写出各位置的 `trigger.<位置>.h5`，记录同一批事例），各位置还可用 `reconstruction.<位置>.threshold` 与 `reconstruction.<位置>.amplitude_threshold` 分别覆写重建阈值。`deposit` 只跑一份（`cflm` 用自己的沉积计算替换它）。

### 整链运行

在 `HPK-Si-PiN`（示例默认偏压 `200 V`）上把 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（改的是 `./HPK-Si-PiN/signal/config.json`），每点跑 `2` 个作业：

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

当前文件夹下没有 `HPK-Si-PiN` 时，命令先把内置模板 `HPK-Si-PiN` 复制成 `./HPK-Si-PiN/`。它先补算 `100 V` 和 `200 V` 的场，存进 `./HPK-Si-PiN/field/`；再在 `points/voltage_100/` 和 `points/voltage_200/` 两个扫描点上按链的顺序跑各环节，每个作业在每个环节的节点写进 `./HPK-Si-PiN/signal/nodes/<环节>/<节点号>/`。`200 V` 点作业 `0` 的结果：

- **`deposit`**：Geant4 生成 `7359` 个事例，记录 `200` 个有效事例（`5476` 条沉积步）。
- **`current`**：`dt = 5e-12 s`，`electrodes = ['top']`；`200` 个事例的 `charge` 形状 `(200, 1)`，`current` 形状 `(245196,)`；前 `100` 个事例画图。
- **`readout`**：用器件电容 `3.6078997e-12 F` 与 `SantaCruz+Gali52+Termination50`，写出 `pulse_edge = ['falling']` 和 `voltage`，形状 `(245196,)`。
- **`digitizer`**：按 `MXR608A` 的采样率、带宽和量程把 `200` 个事例的波形采样、量化，写出 `digitizer.h5`。
- **`trigger`**：按幅度阈值判断，把越过阈值的事例号写进 `trigger.h5`，只有它们进入 `reconstruction`。
- **`reconstruction`**：按 `threshold = 0.01 V`、`amplitude_threshold = 0.01 V` 写出被记录事例的特征表，`CFD` 形状 `(<被记录事例数>, 1, 9)`（`9` 档恒比分数）。
- **`analysis`**：汇总两个扫描点全部已完成的作业，每个点写一个 `analysis` 节点（内有 `result.json`），在 `./HPK-Si-PiN/signal/analysis/` 下写出跨点的统计和趋势图。

换偏压是重新测，两个点的 `deposit`、`current` 各测各的；下游各环节的指纹含上游节点号，也各有各的节点。

### 环节命令

每个环节命令都在当前文件夹或给定路径的实验上跑到这个环节，缺的上游自动补上：

```bash
raser <环节> [路径]
```

不给路径就是当前文件夹，给了就是相对或绝对路径。命令读实验文件夹的 `config.json`，找到这个实验属于哪个测试或应用、用哪块器件，再在该实验的 project 和组件搜索路径下运行。例如在已有实验上只跑到 `readout`：

```bash
raser readout HPK-Si-PiN/signal
```

运行只包含目标环节和它直接、间接读到的上游环节。上游节点指纹相同就复用，不管它是在哪个点、哪次运行里算出来的；缺的按链的顺序先算，所需的场在作业开始前补算。多位置实验上，环节命令跑完这一环节的全部位置：例如在 `cflm` 上运行 `raser current`，会跑完 `deposit`、`field` 和全部 `24` 个位置的 `current`。实验类里没有这个环节时，命令报错退出，并列出这个实验有哪些环节。

`field` 没有上游，`raser field [路径]` 就是只算这个实验各器件、各扫描点要用的场。`analysis` 本身按扫描点跨全部种子汇总、没有随机种子：不传 `-s`、`--seed`、`-b`、`-mem` 时，若当前 `config.json` 各点已有完整上游（不论此前是否指定种子，也不论是否只跑到 `reconstruction`），`raser analysis [路径]` 直接只执行第 8 环节；若已有历史运行但上游尚未完成或不匹配当前配置，则报错而不静默新抽种子；空目录或显式传入 `-s`/`--seed`/`-b`/`-mem` 时照常补算上游。`raser <环节> --draw <对象>` 画本环节的对象，例如 `readout` 画原理图和冲击响应，`field` 画器件的网格和网格节点上的掺杂。

### 节点、视图与复用

每个环节节点的输入有四样：本环节用到的设置值、组件文件里它用到的那一部分、上游各节点的节点号、测量环节（`deposit`、`current`）的种子，以及 `readout`（NGspice 噪声）、`digitizer`（时钟相位、孔径抖动）自己的种子。指纹由这些输入算出，指纹就是节点号。节点文件夹里有本环节写出的文件和 `node.json`；`node.json` 把输入原样记下来，另记代码版本和运行状态。

- **复用**：指纹相同就复用。扫描只影响下游的设置时，上游节点在各点之间共用。节点只增不减：把设置改回去，视图重新指回原来的节点，直接复用。
- **过期**：代码版本和节点记录的不一致时，只给一条提示，结果照常复用。
- **加锁**：每个节点单独加锁。写到一半的节点带 `.part` 后缀，写完才改成正式的名字。

## 规则

### 环节命令的执行

`chain.py` 按以下步骤运行一个环节命令：

1. **解析实验**：目标是名字时（不写成路径），不看命令进程所在目录下同名文件夹，先按[实验、扫描点与种子](../lifecycle/experiments.md)的规则定下 project `./<名字>/`（没有而名字是内置模板时先复制模板，两样都不是时报错并列出模板），project 根下有 `config.json` 时实验文件夹就是 project（应用），实验名和器件名取自它的 `config.json`；否则实验文件夹是 `<project>/signal`，实验是 `signal`，器件就是这个名字。目标是含 `config.json` 的文件夹时，实验名和器件名取自它的 `config.json`。
2. **校验环节**：实验里没有目标环节时报错退出，并列出实验有哪些环节。
3. **截断运行**：把目标环节交给执行器，执行器只运行目标环节和它的全部上游。
4. **进入实验**：按实验所属命令设好 project 根目录和组件搜索路径（见[公共基础设施（`supports`）](../supports/README.md)的 `project_root_context`），把命令所在目录定成切换前的绝对路径（`fixed_calling_folder`；按名字找的 `./<名字>/` 按它算，本机子进程与作业脚本带着同一个值），切到实验文件夹下运行，结束后切回原目录。按名字找的器件 project 因此与在命令所在目录运行 `raser field <实验目录>` 时找到的相同。
5. **集群续跑**：只把命令行中位置参数里的实验路径改写成绝对路径（保留 `--seed` 等选项取值不变）。集群上的作业从实验文件夹重新运行原命令时，按这个绝对路径找到同一个实验。

### 环节的运行回调

每个环节一个模块，`field` 是第 1 个环节，和其余七个一样注册命令、提供运行回调。回调在运行时才导入对应模块，Geant4、ROOT 等重依赖到环节运行时才载入：

| 环节 | 模块 | 作业里做什么 |
| --- | --- | --- |
| `field` | `raser.stages.field` | 取这个点要用的场节点；缺的场在作业开始前已经补算好 |
| `deposit` | `raser.stages.deposit` | 写这个作业的沉积节点 |
| `current` | `raser.stages.current` | 写这个作业的电流节点 |
| `readout` | `raser.stages.readout` | 写这个作业的波形节点 |
| `digitizer` | `raser.stages.digitizer` | 写这个作业的数字波形节点 |
| `trigger` | `raser.stages.trigger` | 写这个作业被记录的事例 |
| `reconstruction` | `raser.stages.reconstruction` | 写这个作业的特征表 |
| `analysis` | `raser.stages.analysis` | 汇总这个点各作业的节点，写这个点的 `analysis` 节点 |

### 跑整链的实验类

跑整条链的测试或应用继承 `chain.Chain`，类里除了环节和器件（槽位，见[实验、扫描点与种子](../lifecycle/experiments.md#核心数据结构)的 `Slot`），还可以写两样：

- **`analysis`**：实验的最后一环，写成 `analysis = staticmethod(<函数>)`。所有扫描点的作业跑完后调用一次，传入实验文件夹（`Path`）；不写时用 [`analysis`](analysis.md) 环节的跨点汇总。
- **`own_keys`**：只有这个实验有的设置，写成八段之一的“段.键”地址的元组，例如 `telescope` 的 `("reconstruction.hits", "analysis.plots")`。它们和链的设置一样要写在 `config.json` 里，缺了报错。`analysis` 段的设置只给最后的 `analysis`，不进前七个环节的节点指纹，改它们只重算 `analysis` 节点而不重跑已有的上游节点。

只跑 `field` 一个环节的应用以 `chain.field_only(keys, own)` 作唯一的片：`keys` 是它的设置，`own` 是其中只有它有的 `field.` 段设置。这些设置以去掉 `field.` 的键名进场节点的设置值和 `field/points/<点名>`，取值不同就是不同的场节点（见[场环节](field.md#节点指纹复用过期提示与下游联动)）。场只求到偏压并带 IV（`raser field <器件> -iv`），就绪只看这个偏压的电势，不要权重场。器件的求解不读这些设置时，场求解报错。

`own_keys` 里有 `reconstruction.hits` 的实验，读完 `config.json` 之后、任何环节开跑之前，按它的值定这次跑哪些环节：`"signal"` 时是整条链；`"charge"` 时每个位置只跑 `current`，`reconstruction` 读 `current` 节点，`field` 照常、`readout`、`digitizer`、`trigger` 不跑，这时还须有 `reconstruction.charge_threshold_fC` 与 `reconstruction.seed_charge_threshold_fC`；信号位置多于 `1` 个时，`reconstruction.<位置>.hits` 可给这个位置另定三者之一，`null` 时沿用 `reconstruction.hits`，一块器件的位置全取 `"deposit"` 时它的场不跑；`"deposit"` 时只有 `deposit`、每个槽位各位置的 `reconstruction` 和最后的 `analysis`，`reconstruction` 直接读 `deposit` 节点，`field`、`current`、`readout`、`digitizer`、`trigger` 不跑，场也不补算，这几段的设置和它们点名的组件文件也不进任何节点。别的值报错。`reconstruction` 段的设置都是分析参数，不展开扫描（见[实验、扫描点与种子](../lifecycle/experiments.md)“`config.json` 的格式”第 2 条），所以一次运行里各点跑的环节相同；要比较两种击中，分别在 `config.json` 中设为 `"signal"` 和 `"deposit"` 各跑一次（或复制到两个实验文件夹分别运行）。每次运行按它自己 `run.json` 里的设置定环节；环节命令按 `config.json` 里的设置定。换了 `reconstruction.hits` 再跑的种子，和原来的种子不算同一个点的作业：统计只收与 `config.json` 现在的环节相同的运行，其余列为测了别的。声明了 `reconstruction.hits` 的实验要给自己的 `analysis`（不要最后的分析时写 `analysis = None`）：链默认的 `analysis` 只对波形定时，读不了 `"deposit"`、`"charge"` 的表，含 `clusters` 的表遇到多团簇事例也会报错；沿用默认时，取实验类的工作流时就报 `<实验>: it declares reconstruction.hits and keeps the analysis of the chain, which times waveforms only; ...`，任何环节都不开跑。

## 软件实现

### 源文件分工

- `src/raser/stages/__init__.py`：`raser.stages` 包入口。
- `src/raser/stages/chain.py`：把八个环节组装成链（实验换上自己的 `deposit` 或 `current` 切片时，经 `expand` 的 `deposit_keys`、`deposit_kinds`、`deposit_counts` 与 `currents`、`current_keys`、`current_counts` 给出该切片读的键、文件种类与计数；不给时用环节自己的）及组件种类映射。粒子源的组件定义与装置覆盖由 `core/deposit/source_pose.py` 的 `source_of` 合并，`chain.DERIVED` 注册这个函数供生命周期读取源快照。
- `src/raser/stages/stage_commands.py`：注册除 `field` 外的七个环节命令与短别名，提供环节命令共用的实验解析（`_experiment`）、截断运行（`run`）以及 `field --draw`、`deposit --draw` 与 `readout --draw network` 共用的禁传选项表（`disallowed_draw_flags`）。
- `src/raser/stages/files.py`：提供切片输出路径 `output`、图像目录 `plots` 与多器件共享场项目切换 `field_project`。
- 各环节的模块：`field.py`、`deposit.py`、`current.py`、`readout.py`、`digitizer.py`、`trigger.py`、`reconstruction.py`、`analysis.py`。每个模块提供各自的运行回调；`field.py` 自行注册 `raser field`（`fld`）命令，其余七个环节命令由 `stage_commands.py` 注册。

## 接口

### 设置

`config.json` 按八个环节分段，链上的设置按下表归段。普通命令只读 `config.json`、不写回它：在可扫描段（`field`、`deposit`、`current`、`readout`）里键写单值是固定取值，写列表是扫描取值；其余四段是分析参数，其中的列表是参数自身值，不展开扫描。公共运行参数（`-s`、`--seed`、`--dry-run`）见[命令行接口（`raser`）](../cli.md)。`digitizer`、`trigger` 段的设置见各自的页面。除标有可选的设置外，表里“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值，括号里是别的示例写的不同值；`config.json` 缺了要用的键时报错，指出缺的“段.键”，例如 `ValueError: config.json has no deposit.generated_limit`；用不到的键（例如 `deposit.generated_per_job` 为 `null` 时）缺了不报错。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `200.0`（写 `null` 时取器件文件里的偏压） | $\text{V}$ | 器件偏置电压，决定所用的场 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 器件辐照注量（$1\ \text{MeV}$ 中子等效注量），决定所用的场 |
| `deposit.g4setup` | `"device_alone"`（`timeres` 示例为 `"time_resolution"`） | 无 | Geant4 装置组件名；装置的 `source` 块写明它用的源 |
| `deposit.g4setup.source` | `"decay/Sr90"`（`bmos` 示例为 `"bunch"`） | 无 | 整套换源：放射源、束流或直线 MIP 组件名；装置里的 `at` 与 `towards` 沿用 |
| `deposit.events_per_job` | `200`（`timeres` 示例为 `10000`，`telescope` 示例为 `1000`） | 事例/作业 | 每个作业要记录的有效沉积事例数 |
| `deposit.generated_per_job` | `null`（不用） | 事例/作业 | 每个作业固定生成的初级事例数，代替按记录事例数生成 |
| `deposit.generated_limit` | `10000000` | 事例/作业 | 按记录事例数生成时，单作业最多生成的初级事例数 |
| `deposit.edep_min` | `null`（不设下限） | $\text{MeV}$ | 单事例在器件内总沉积能量的记录下限 |
| `deposit.edep_max` | `null`（不设上限） | $\text{MeV}$ | 单事例在器件内总沉积能量的记录上限 |
| `deposit.fano` | `true` | 无 | 电离产生电子-空穴对时是否做 Fano 涨落抽样 |
| `deposit.plots` | `100`（`timeres`、`cflm` 示例为 `0`，`bmos` 示例为 `1`） | 事例/作业 | 每个作业 `deposit` 画 Geant4 几何和前若干个记录事例的径迹（$\le 0$ 不画） |
| `current.plots` | `100`（`timeres`、`cflm` 示例为 `0`，`bmos` 示例为 `1`） | 事例/作业 | 每个作业 `current` 画前若干个记录事例的漂移路径和电流图（$\le 0$ 不画） |
| `current.record_steps` | 不写（可选，只能写 `true` 或 `null`） | 无 | 每个作业 `current` 另写逐步漂移记录 `drift_steps.h5`；不写这个键时不记录、节点指纹不变 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 用 `+` 串起的前端放大器级与末级负载 SPICE 组件名 |
| `readout.small_signal` | 可选，默认 `false` | 无 | 仅接受布尔值。`true` 启用[小信号卷积](readout.md)，省略或填写 `false` 时逐事例求解瞬态 |
| `readout.amplifier_temperature_K` | 可选，默认取本槽位器件的 `temperature` | $\text{K}$ | 放大级与末级负载的[电阻热噪声温度](readout.md)，取有限正数。含 `SantaCruz` 的电路沿用原电路温度，请省略此项 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆写阻性层（AC-LGAD）方块电阻；器件没有阻性层时给非 `null` 值抛 `ValueError` |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 取过阈时间（`ToA`、`ToT`、`CoG`）、主瓣面积（`area`）和团簇邻近通道的阈值 |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的幅度阈值；被 `trigger` 记录的事例里找到种子的记为选中（`selected`），`analysis` 的时间统计用选中事例 |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无 | 恒比定时（`CFD`）的幅度比例 |
| `reconstruction.edge` | `null`（沿用 `readout` 写出的 `pulse_edge`） | 无 | 阈值所在的脉冲边沿，取 `"rising"` 或 `"falling"` |

`raser deposit --draw` 只凭配置画装置与源的静态布局图（等比例三维斜视图与 `y-z` 侧视图，`mm` 坐标），不启动 Geant4、不调度作业，写入 `deposit_vis/plots/g4_geometry.png`。

### 读写的文件

- **`<实验>/config.json`**：这次运行用的全部设置，按八个环节分段，由环节命令读取。
- **`<实验>/points.json`**：指向 `.views/current/points.json` 的固定软链接；参数表一行一个扫描点，写着各扫描轴的取值和每个环节用的节点号，每次运行时从 `config.json` 算出，存成节点 `nodes/table/<节点号>/points.json`。
- **`<实验>/nodes/<环节>/<节点号>/`**：一个环节节点，内有这一环节写出的文件和 `node.json`。
- 不扫描时，直接从 `<实验>/<环节>/` 查看结果，例如 `trigger/plots/trigger_amplitude.png` 和 `analysis/result.json`。扫描时，各点的环节位于 `points/<点名>/<环节>/`，例如 `points/voltage_100/current/`。只有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。共享场和每个点的分析都不分作业。多槽位保留环节名中的槽位，例如 `reconstruction.front1`。
- **`<器件 project>/field/nodes/<节点号>/`**：器件的场节点，格式见[场求解与加载（`core/field`）](../core/field.md)。
- **`deposit` 节点的沉积文件 `deposit.h5`**：能量沉积步与电子-空穴对；记录事例数为 `0` 时仍写出，并抛出 `Ended` 结束作业。属性有 `generated_events`、`recorded_events`、直接发射时的 `generated_fraction`（束流、toy MIP 与无锥源为 `1.0`，带 `par_cone` 的核素源为 $(1 - \cos(\texttt{par\_cone})) / 2$）或准直源重放时的 `emission_probability`（按[`core/deposit`](../core/deposit.md) 式 (24) 将用到的各块出射衰变总数除以对应的完整衰变总数；有生成事例的作业必须提供正的归一化因子），以及可选的 `edep_min`、`edep_max`（$\text{MeV}$）；数据集按事例存 `event`、`count`，按沉积步存 `detector`、`x`/`y`/`z`（$\mu\text{m}$，可选起点 `x_start`/`y_start`/`z_start`）、`t`（$\text{s}$，可选 `t_fwhm`）、`e`（$\text{MeV}$）、`pairs`（对）；Geant4 与 toy MIP 另按独立的 `primary_count` 列存初级世界方向 `primary_dx`/`primary_dy`/`primary_dz`（Geant4 另含 `primary_track_id`），历史节点、激光与 CFLM 可不含这些列（单径迹分析应区分缺失、多初级、静止与掠射事例，多径迹分析保留全部有效编号及投影状态）。形状、类型和单位见[能量沉积与电离（`core/deposit`）](../core/deposit.md)。
- **`current` 节点的电流文件 `current.h5`**：各读出电极的时域感应电流与净感应电荷；多位置实验里每个位置一个文件 `current.<位置>.h5`，放在同一个作业的节点里，某位置有沉积时才写。属性有 `electrodes`、`dt`（$\text{s}$）；数据集按事例存 `event`、`t0`（$\text{s}$）、`count`、`pairs`（对）、场漂移时另存 `sensitive_pairs`（对）与 `carriers_without_field`（个）、`charge`（$\text{C}$）、`stored`，按存储电极存 `index`，按时间箱展平存非零电流电极的 `current`（$\text{A}$）。见[载流子漂移与感应电流（`core/current`）](../core/current.md)。
- **`readout` 节点的波形文件 `readout.h5`**：经器件等效电路和前端放大器链求解后的输出电压波形；多位置实验里是 `readout.<位置>.h5`，有对应电流文件时才写。属性有 `electrodes`、`dt`（$\text{s}$）、`pulse_edge`（各电极 `"rising"` 或 `"falling"`）、`device_circuit`（JSON 字符串）；数据集按事例存 `event`、`t0`（$\text{s}$）、`count`、`stored`，按存储电极存 `index`，按采样点展平存 `voltage`（$\text{V}$）。见[电子学读出（`core/readout`）](../core/readout.md)。
- **`digitizer`、`trigger` 节点**：数字波形与被记录的事例，见[数字化环节（`stages/digitizer`）](digitizer.md)和[触发环节（`stages/trigger`）](trigger.md)。
- **`reconstruction` 节点的特征表 `reconstruction.h5`**：逐事例波形特征；多位置实验里是 `reconstruction.<位置>.h5`，有对应输入时才写。属性有 `electrodes`、`threshold`（$\text{V}$）、`amplitude_threshold`（$\text{V}$）、`fractions`、`edge`；数据集按事例存 `event`、`selected`、`cluster_size`、`cluster_center`，按事例与电极存 `traced`、`baseline`（$\text{V}$）、`noise`（$\text{V}$）、`amplitude`（$\text{V}$）、`above`、`ToA`（$\text{s}$）、`ToT`（$\text{s}$）、`CoG`（$\text{s}$）、`area`（$\text{V}\cdot\text{s}$），按事例、电极与恒比分数存 `CFD`（$\text{s}$）。见[事件重建（`core/reconstruction`）](../core/reconstruction.md)。
- **各环节的图**：`plots > 0` 时，`deposit` 和 `current` 把图写进各自的节点。
- **`analysis` 节点**：每个扫描点一个，内有 `result.json`、`events.h5` 和单点的图，见[统计分析环节（`stages/analysis`）](analysis.md)。
- 不扫描时，`analysis/` 指向该点的分析节点。扫描时，`points/<点名>/analysis/` 指向各点的分析节点。只有实验汇总多个扫描点时，根目录才有跨点的 `analysis/`，其中 `points.json` 保存统计表，`plots/` 保存趋势图。
