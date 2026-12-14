# 场求解环节（`stages/field`）

本环节由命令 `raser field [路径]`（短别名 `raser fld`，详见[命令行接口（`raser`）](../cli.md)）驱动，也在[仿真链与环节入口（`stages`）](README.md)的八环节仿真链（`field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`）中与[能量沉积环节（`stages/deposit`）](deposit.md)同处最前端。本环节调度 DEVSIM 求解（或从 Sentaurus TDR 文件导入）器件在给定偏压与辐照注量下的电势、电场、载流子浓度、俘获率、导电区标志、读出电极权重场、IV/CV 曲线与电极电容、未耗尽层数据文件（规划中的标上数值的器件参数电路图尚未实现），也支持通过 `raser field --draw <器件>` 不求解、只画出该器件的网格和网格节点上的掺杂。算出的场作为器件资产，按输入指纹存放在各实验共用的场节点 `work/<器件>/field/nodes/<节点号>/`（就地运行示例时为 `examples/<器件>/field/nodes/<节点号>/`）下，由实验的 `points.json` 参数表记录节点号并通过 `points/latest/<点名>/field` 软链接视图引用（结果布局见[架构总纲](../architecture.md#结果)）。它向[载流子输运与感应电流环节（`stages/current`）](current.md)交付电场、权重场、导电区与俘获率以漂移载流子，向[电子学读出环节（`stages/readout`）](readout.md)交付结电容、条间互容和未耗尽层数据文件，由 `readout` 在运行时组装器件等效电路（`field` 直接产出器件参数电路图属待实现规划设计）；场节点号变化时，上述下游环节以及[数字化环节（`stages/digitizer`）](digitizer.md)、[触发环节（`stages/trigger`）](trigger.md)、[事件重建环节（`stages/reconstruction`）](reconstruction.md)和[统计分析环节（`stages/analysis`）](analysis.md)随之算出新节点。

## 行为

器件设有 `direct_edep: true` 时，`signal_device` 在场求解和共享场检查的入口抛出 `ValueError`，报出器件名及 `direct_edep`。检查先于读取 TCAD 输入、查找或写入场节点。实验链里声明为 `Slot(direct_edep=True)` 的槽位没有 `field` 环节，也没有 `field.<槽位>.voltage`、`field.<槽位>.irradiation_flux` 设置。

### 独立求解、导入、绘图与按实验补算

独立运行 `raser field [路径]`（或 `raser fld [路径]`）时，不给路径即取当前文件夹，当前文件夹须含有 `config.json`；给出路径时取相对或绝对路径。传入 `--draw <器件>` 时 `<器件>` 取代路径，只能是器件名，命令不求解，只画该器件的网格和网格节点上的掺杂（见[选项与配置键](#选项与配置键)）；常规求解时根据目标路径是否属于某个实验（含实验 `config.json`）区分两类目标：

- **器件或工程路径**：按[器件模型（`core/device`）](../core/device.md)的规则查找器件定义（project 文件夹里有自己的器件文件就用自己的，只写名字时到内置[探测器组件（`components/device`）](../components/device.md)里找），在 `work/<器件>/field/nodes/<节点号>/`（或对应 project 根目录下的 `field/nodes/<节点号>/`）下求解或导入场节点。器件的几何写在器件文件里；现行实现从器件 JSON 的单一 `mesh` 段读取网格，同一器件多套网格并由 `field` 选项指定用哪一套属待实现规划设计。独立运行 `raser field <器件>` 时使用其自身的直接命令行选项（`-bias`、`-irr`、`--mode`、`-iv`、`-cv`、`-wf`、`-umf`、`-ext`、`-flip`）指定偏压、辐照注量、场模式及求解子任务与导入选项。器件或工程写的是名字还是路径按 [`supports`](../supports/README.md) 的 `is_path_input` 判：`some/dir` 是名字，`./some/dir` 是路径。只写器件名时，config、器件、节点与点表都在同一个 project 里，project 按以下顺序定：设了 `RASER_PROJECT_PATH` 时取它（相对路径按命令所在目录化成绝对路径，交给作业的也是这个绝对路径）；否则当前文件夹名为 `field`、其 `config.json` 是这个器件的场（`workflow` 为 `"field"`，`device` 为这个名字）时取它的上一级；否则按名字找 `work/<器件>/`、`examples/<器件>/`、`./<器件>/`，找到的 `examples/<器件>/` 有自己的 `field/config.json` 时就在那里求场；没有时，第一次自动写的 config 落到 `work/<器件>/field`，不往 `examples/` 写文件。这个 project 的 `field/config.json` 不存在时（第一次求这个器件的场），命令以 `{"mode": "full", "irradiation_flux": null}`（与示例的场配置相同）求解，在占住要写的节点文件夹之后写出这份 `config.json`；`--dry-run` 与 `-b -t` 只打印，不建文件夹或文件；空的 `{}` 或断开软链接的 `config.json` 不覆盖，照样报 `config.json` 不存在。目标写成路径（绝对路径、多段路径、带后缀、以 `./` 或 `../` 开头或以 `/` 结尾）而不存在时，命令在读任何文件之前报 `FileNotFoundError: <目标>: no such file or directory`，不按同名器件求解，不建文件夹或锁。
- **实验文件夹路径**：当目标下存在实验的 `config.json` 时，命令读取其中的实验类定义、器件与分段配置，切到该实验所属的工程根目录与组件路径，按 `config.json` 的设置定这次跑哪些环节（`reconstruction.hits=deposit` 的链实验不跑 `field`，见[仿真链与环节入口](README.md#跑整链的实验类)），再按 `config.json` 中各扫描点的需求逐点检查并补算尚未就绪的共享场节点（实验的 `config.json` 保持原样）；配合 `--dry-run` 只打印各点共享场是 `ready` 还是 `to be made`。

如果把共享场文件夹本身作为目标传入，命令立即中止：

```text
<folder>: this is the field itself; give its device, raser field <device>
```

原因：传入的是共享场文件夹本身。改传报错末尾给出的器件名（`raser field <device>`）即可。

最小示例：用 `raser new --from HPK-Si-PiN work/my-PiN` 建好 project 后，先预览实验各扫描点的共享场是否就绪，再在已保存的 `200.0V.devsim` 上补算单点小信号电容（`-cv 200` 打开单点电容求解）：

```bash
raser field work/my-PiN/signal --dry-run
raser field my-PiN -bias 200 -cv 200
```

第一条命令逐点打印 `<实验文件夹绝对路径>: field ready for <options>` 或 `to be made`。第二条命令加载 `200.0V.devsim`，写出 `200.0V.cv.json` 并把 `200.0` 记入已完成求解的 `capacitance`，同时在终端打印写入的点记录字典：

```text
{'voltage_V': 200.0, 'specific_capacitance_pF': ..., 'per': 'cm^2', 'area_factor': 0.0169, 'frequency_Hz': 1000.0}
```

### 两条求解路径与子任务

`field.mode` 写 `null` 时，命令在算场节点号、拼求解命令之前报 `config.json has no field.mode`。每次非 `--dry-run` 的场求解作业先核对 `field.mode`，再按 `field` 段的设置走外部 TCAD 导入或求解两条路径之一。`field.mode` 为 `"fast"` 且未安装 `devsim` 时，作业开始时先打印 `devsim is not installed: the field of <det_name> is found in the fast mode, not the full one`。当前只实现了 `"full"` 模式，`field.mode` 为 `"semi_fast"` 或 `"fast"` 时直接报错：

```text
NotImplementedError: the <mode> mode of a field is not there yet: only field.mode 'full' is
```

原因：当前只实现了 `"full"` 模式。请在已安装 DEVSIM 的环境下把 `field.mode` 设为 `"full"`。

两条求解路径的行为如下：

- **外部 TCAD 导入**：跳过 DEVSIM 偏压扫描，导入 Sentaurus TDR（HDF5）文件中的体区场与导电区，并在该网格上求解各读出电极权重电势；写盘并更新 `axes`、`read` 与 `solved` 记录后，打印 `<场目录>: the field of <TCAD_FILE> at <bias> V` 结束作业。场节点的偏压取 TDR 文件里偏压电极上的电压。同一文件、同一器件再导入一次时，节点已有正式名字：有读出电极缺 `Potential_<V>V.pkl` 或 `Capacitance_<V>V.json` 时（存电极电容之前导入的节点没有后者），作业从同一文件补写所缺的文件，打印 `<场目录>: the weighting field of <TCAD_FILE> at <bias> V`；都在时打印 `<场目录>: already solved`。
- **常规 DEVSIM 求解**：按固定顺序 `iv` → `cv` → `wf` 决定本次执行的子任务。启动 DEVSIM 前，作业逐项核对节点记录中的 `"solved"`（DEVSIM 从 0 V 升压到目标偏压途中的存盘点与已做的子任务）；一个场节点对应一个目标偏压，节点里存的中间偏压文件是升压途中的存盘点。目标偏压已在对应列表中的子任务直接跳过。若本次请求的全部子任务均已完成，作业打印 `<场目录>: already solved` 后结束；连续执行多个子任务时，两项之间会清空 DEVSIM 器件状态，同时保留已选定的线性求解器参数。

| `field` 段打开的子任务 | 做什么 | 核对并记录的 `solved` 键 |
| --- | --- | --- |
| 三个子任务都未打开（整套求解） | 从 `0 V` 扫到目标偏压（含沿途 CV 曲线），在目标偏压求单点电容，再求解各读出电极权重场 | `"potential"`、`"undepleted"`、`"capacitance"`、`"weighting"` |
| IV 扫描 | 从 `0 V` 扫到目标偏压并绘制 IV 曲线 | `"potential"`、`"undepleted"` |
| 单点电容 | 加载已保存的 `<V>V.devsim`，在单点求解小信号电容并写出 `<V>V.cv.json` | `"capacitance"` |
| 权重场 | 读取同偏压的 `Conductive_<V>V.pkl`，求解各读出电极权重场（单单元条形电极另算条间互容） | `"weighting"` |

单点电容子任务若在目录中找不到对应的 `<voltage>V.devsim` 状态归档，作业报错中止：

```text
FileNotFoundError: no field saved at <voltage> V in <folder>: <have>
```

原因：单点电容依赖偏压扫描保存的 `<V>V.devsim` 归档。先用 `raser field <device> -bias <voltage>` 做 IV 扫描或整套求解，保存该偏压后再求单点电容。

权重场子任务若找不到同偏压的导电区文件，作业报错中止：

```text
FileNotFoundError: the weighting field at <v_goal> V needs the field solved at that bias: <conductive_file> is missing; solve it with `raser field <simname> -bias <v_goal>`
```

原因：权重场求解需要同偏压的 `Conductive_<V>V.pkl` 来合并导电区。先按提示求解该偏压的电势场，再求权重场。

辐照注量不为 `0` 而器件文件没有辐照模型时，`raser field` 和读这个场的实验命令都在查找场节点之前报错中止：

```text
ValueError: <det_name> has no irradiation_model: its field cannot be solved at the irradiation flux <flux>
```

原因：辐照注量经器件文件 `irradiation` 段的 `irradiation_model` 才进入求解。在器件文件里写上辐照模型，或把注量设回 `0`。

### 仿真链中的共享场补算、等待与交付

在测试、应用或下游环节命令（如 `raser signal`、`raser current`、`raser readout`、`raser digitizer`、`raser trigger`、`raser reconstruction`、`raser analysis`）中，每个实验是一个继承 `raser` 实验基类的 Python 类，写明它包含的环节、器件与各器件角色。主命令在启动实验作业前，对去重后的各扫描点共享场需求逐项调用 `ready` 检查；未就绪时打印 `solving the field first: raser field <device> -bias <V> --mode <mode> ...`，以独立单作业进程（随主命令在本地运行或 `-b` 提交集群，已有的 `field` 配置保持原样）先行补算。各槽位的场在哪个器件 project 里查找和补算见[仿真链与环节入口](README.md)：应用的被测槽位和参考槽位用器件自己的 project；对实验文件夹运行 `raser field` 时也是这样。

如果另一进程正在求解同一个共享场节点（节点锁冲突），主命令打印 `<环节名>: <被占用对象> is run by another process now; run the command again when it is done`，随后下游实验作业进入等待（集群 `-b` 提交共享场尚未完成时同样进入等待）：

```text
<folder>: jobs <waiting> wait for <name>, shared with other experiments; run the command again when it is done
```

原因：该扫描点依赖的共享场节点尚未就绪或正由另一进程求解。本地运行需等对方结束后重跑原命令。集群 `-b` 模式下（未走宿主机提交队列时），场作业由本命令提交、本命令已记进它的等待列表的，打印的是

```text
<folder>: jobs <waiting> wait for <name>, shared with other experiments; they start again by themselves when it is done
```

这个扫描点不记失败，场作业完成后在原工作目录、原 project 下重新拉起本命令；场由另一条命令正在求解时，本命令没有记进等待列表，打印的仍是 `...; run the command again when it is done`，这个扫描点记失败，场算完后不会自动重拉，要自己再运行原命令。作业日志与集群自动续跑见[作业、日志、锁、断点续跑与集群提交](../lifecycle/jobs.md)。

如果本地进程跑完 `raser field` 后该共享场仍判定未就绪，主命令直接报错中止：

```text
RuntimeError: field was made in this process and is still not ready for a point of <root>: waiting would not help
```

原因：刚跑完的场求解结果里缺少当前扫描点所需的偏压或资产。检查场求解日志与节点记录查明缺少什么。

共享场节点就绪后，实验把该扫描点对应的 `field` 节点号记入这次运行的参数表，并将这一代视图里的软链接 `<点名>/field` 指向 `work/<器件>/field/nodes/<节点号>/`。作业执行 `field` 环节校验时再次确认该场节点就绪；若未找到满足当前偏压与辐照注量的就绪场，作业报错中止：

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

原因：共享场尚未求解、缺少该偏压的电势、权重场或电极电容，或期间器件文件已变动。按提示运行 `raser field <det_name>`（必要时附带 `-bias <值>`、`-irr <值>` 或 `--mode <模式>`）或重跑原链命令补算。

最小示例：在[快速入门](../getting-started.md)的示例里，把 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（要保留示例原样时先用 `raser new --from` 复制再改副本的 `config.json`），当 `HPK-Si-PiN` 的场节点尚未求解时，运行：

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

主命令在启动信号作业前依次打印：

```text
solving the field first: raser field HPK-Si-PiN -bias 100.0 --mode full
solving the field first: raser field HPK-Si-PiN -bias 200.0 --mode full
```

程序先后启动两个单作业进程求解 `100 V` 与 `200 V` 的场，结果存放在 `HPK-Si-PiN` project 的 `field/` 下，两个目标偏压各是一个场节点：

- 场节点的 `node.json` 记下输入（`field` 环节设置值与读取的器件部分）、代码版本与运行状态。
- 两个节点合起来写出的文件有体区场 `.pkl`（`Potential`、`Electrons`、`Holes`、`TrappingRate_n`、`TrappingRate_p`、`Conductive` 及 `NetDoping_0V.pkl`）、`0V`/`100.0V`/`200.0V` 的 `.devsim` 与 `.dd` 归档、`HPK-Si-PiN.dat`、`0.0V`/`100.0V`/`200.0V.undepleted.json`（`100.0 V` 与 `200.0 V` 均已全耗尽，`undepleted_width_um` 与 `specific_resistance_ohm_cm2` 均为 `0.0`，`specific_capacitance_pF` 为 `null`）、`weightingfield/top/Potential_100V.pkl`、`Potential_200V.pkl`、对应电容 `.json` 与 `plots/` 里对应的权重场图（现行只写电容与未耗尽层数据文件、不画电路图，由 `readout` 运行时组装器件等效电路；规划中的器件参数电路图尚未实现）。
- 曲线数据为 `simIV0to100.0.root`、`simIV0to200.0.root`、`simCV0to100.0.root`、`simCV0to200.0.root`；一维分布图都在 `plots/` 里，各有 `.png` 与 `.pdf`：`iv`、`cv`、`doping`，以及 `electric_field_0V`、`electric_field_100V`、`electric_field_200V`、`potential_0V`、`potential_100V`、`potential_200V`、`weighting_potential_top_100V`、`weighting_potential_top_200V`、`weighting_field_top_100V`、`weighting_field_top_200V`（未加辐照，不画俘获率图）。
- 实验在参数表 `points.json` 中为 `voltage_100` 和 `voltage_200` 两个扫描点记下各自的 `field` 节点号，并将 `points/latest/voltage_100/field`、`points/latest/voltage_200/field` 软链接指向对应的场节点（可用 `raser status` 查看各点各环节的状态和节点号）。
- 场文件夹自己也有给人看的视图：`field/points/voltage_100`、`field/points/voltage_200` 分别链到这两个节点，`field/points.json` 记下每个点的偏压、辐照注量、场模式和节点号。

下面三张图由 `raser new --from HPK-Si-PiN work/my-PiN` 复制示例、把副本 `config.json` 的 `field.voltage` 设为 `[100, 200]` 后运行 `raser signal my-PiN -s 2 --seed 1` 补算场时画出，取自 `200 V` 场节点的 `work/my-PiN/field/points/voltage_200/plots/iv.png`、`cv.png` 和 `electric_field_200V.png`。

![HPK-Si-PiN IV 曲线](../../images/field/iv-HPK-Si-PiN.png)

`10–200 V` 反向偏压下暗电流在 `7.5–8.4 pA` 之间。

![HPK-Si-PiN CV 曲线](../../images/field/cv-HPK-Si-PiN.png)

左图为电容 $C$、右图为 $1/C^2$ 随反向偏压变化；$1/C^2$ 在约 `10–20 V` 处拐平，器件在此全耗尽。

![HPK-Si-PiN 200 V 一维电场分布](../../images/field/efield-HPK-Si-PiN-200V.png)

电场只在 `1–50 μm` 的灵敏区里不为零，呈梯形，峰值约 `42.5 kV/cm`，在 `1 μm` 处。

### 节点指纹复用、过期提示与下游联动

场节点的身份由它的输入指纹决定（详见[片与重跑](../lifecycle/slices.md)与[架构总纲](../architecture.md#节点)）：

- **输入指纹与只增不减**：`field` 节点的输入包括本环节用到的设置值（偏压、辐照注量、场模式、实验自带的场设置、UMFPACK 线性求解器开关、TCAD 导入文件的 SHA-256 及其坐标是否翻转与俘获率导入模式等；规划中的 `field` 所选网格选项尚未实现）和器件组件文件里 `field` 用到的那一部分（含器件 `"field"` 段的求解器设置，以及求解期间经 `Reading` 读取的 `mesh` 段键、器件属性、JSON 键与外部网格文件 SHA-256）；`field` 的指纹只由这两部分输入算出。`read` 里没有记 `"field"` 段的 DEVSIM 场节点不复用，器件的场另算一个节点；`read` 的属性里没有记 `mobility_model`（迁移率改由器件 `Material` 给出之前求出）或没有记 `bandgap_narrowing`（硅能带与禁带变窄更新之前求出）的场节点同样不复用，TCAD 导入的节点不受此限。偏压在指纹里，每个偏压是一个场节点：补算一个新偏压就多一个节点，已有偏压的节点和读它们的实验照常复用。对这些输入取指纹，指纹就是节点号。指纹相同就复用已有场节点，不论它是在哪个点、哪次运行里算出来的。节点只增不减：修改设置后算出新节点，旧节点保留；把设置改回去，`points.json` 和 `points/latest/<点名>/field` 视图重新指回旧节点。
- **单节点加锁与 `.part` 后缀**：每个节点单独加锁。写到一半的场节点带 `.part` 后缀（每个写者一份 `<节点号>.<进程号>_<随机数>.part`，持锁的写者先删掉中断的写者留下的那些），写完才改成正式节点名，正式节点名下总是完整的结果；带 `.part` 后缀的节点不参与复用。正式节点名下的文件不重写：TCAD 导入的场只补它缺的权重场文件；其余子任务各写各的文件，写完才记进 `node.json` 的 `solved`：权重场在每个读出电极的 `weightingfield/<电极>/Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都写完之后才记，记了而缺文件的节点重求权重场，求解权重场用的网格文件 `<器件名>.dat` 写在 `weightingfield/` 下；`node.json` 每次整份替换。
- **视图与点名**：节点放在 `field/nodes/<节点号>/` 下，人看的是 `field/points/<点名>`，指向这个点现在的节点；`field/points.json` 记下每个点的偏压、辐照注量、场模式、禁带变窄覆盖（仅与器件文件不同时记录）、实验自带的场设置和节点号。点名把要写的键按键名的字母序写成 `<键>_<取值>`，用 `_` 连起来，取值的写法与长度上限同实验的点名：偏压和实验自带的场设置总是写；`bandgap_narrowing` 只在被覆盖为与器件文件不同时写（关闭记为 `null`）；辐照注量只在不取器件文件自带的值时写；场模式只在不是 `"full"` 时写。例如 `voltage_200`、`bandgap_narrowing_Slotboom_voltage_200`、`irradiation_flux_1e+15_voltage_200`。器件文件里场读到的内容变了，同一个点名解出新节点，视图改指新节点，旧节点留在 `nodes/` 下；改回去，视图又指回旧节点。`raser field`、实验补算场和实验复用已有场节点时都更新视图；复用时若另一个命令正在写 `field/points`，只打印一条提示。
- **代码版本不一致只提示**：代码版本和运行状态另记在 `node.json` 里，指纹只取输入。当前代码版本和 `node.json` 记录的不一致时，只给一条提示，已有场节点照常复用。
- **下游环节联动**：下游环节把上游各节点的节点号纳入自己的输入指纹。当 `field` 节点因输入改变而切换为新节点号时，依赖它的 `current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 指纹随之改变并算出新节点；`deposit` 节点只取自己的输入，照常复用。

## 规则

### 内置常数

下表列出 `src/raser/stages/field/__init__.py`、`src/raser/core/field/` 与 `src/raser/lifecycle/workflow.py` 中与场环节相关的内置常数与写死阈值：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `HAS_DEVSIM` | `importlib.util.find_spec("devsim") is not None` | 无 | `core/field/solved.py`（`stages/field/__init__.py` 导入）；当前环境是否安装 `devsim` |
| 无辐照回退注量 | `0` | $\text{cm}^{-2}$ | `core/device/build_device.py`；器件 JSON 无 `"irradiation"` 段时的默认注量 |
| `per` 维度映射 | `{1: "cm^2", 2: "cm", 3: "device"}` | 无 | `stages/field/__init__.py` `_capacitance`；按 `my_d.dimension` 写入 `<voltage>V.cv.json` 的比电容归一化基准 |
| 缺省 `area_factor` | `1.0` | 1D $\text{cm}^2$，2D $\text{cm}$，3D 无量纲 | `stages/field/__init__.py` `_capacitance`；器件 JSON 未给出 `area_factor` 时的默认换算因子 |
| DEVSIM 保留参数 | `("direct_solver", "solver_callback")` | 无 | `stages/field/__init__.py` `_empty_devsim`；调用 `devsim.reset_devsim()` 前后保留的全局参数名 |
| `_STARTS` | `4` | 次 | `lifecycle/workflow.py` `_run_again`；集群作业完成后重新拉起等待命令的最大尝试次数 |
| `_PAUSE` | `30` | $\text{s}$ | `lifecycle/workflow.py` `_run_again`；集群重试拉起等待命令的间隔时间 |
| `_WAITING_DEPTH` | `8` | 层 | `lifecycle/workflow.py` `_start_again`；集群作业链式拉起等待命令的最大递归深度（`RASER_RESUBMIT_DEPTH`） |

### 入口路由与目标解析

执行 `raser field [路径] [选项...]` 时，按以下顺序路由：

1. **建立工程上下文**：`register` 在解析器中挂接运行入口。`cli/raser.py` 用本环节的 `project_of(target)` 推算目标所属的工程根目录并进入 `project_root_context`（只写器件名时的规则见上文“器件或工程路径”，路径的解析见[公共基础设施（`supports`）](../supports/README.md)；不给路径时取当前文件夹）。若带有 `--draw <器件>`，先拒绝不支持的求解/导入/集群与预览选项（包括 `-b/--batch`、`-t/--test`、`--dry-run`、非默认 `-mem`、`-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr/--irradiation_flux`、`--mode`、`-ext/--extract`、`-flip`、`--tcad-trapping`）及同时传入的 `<路径>`，再搭出该器件的网格，画两张图后返回，不求解。
2. **检测目标类型（`run(kwargs)`）**：目标写成路径（`supports.paths.is_path_input`）而不存在时，先抛出 `FileNotFoundError(f"{target}: no such file or directory")`。再检查目标路径下是否存在实验的 `config.json`：
   - **为假（器件名或器件路径）**：新运行先读取器件定义，若出现 `direct_edep` 键则交给 `signal_device` 校验；只写器件名时把 `FIRST_SETTINGS`（`{"field.mode": "full", "field.irradiation_flux": null}`）交给 `execute`，`config.json` 不存在时用这组设置。带 `-ext` 时先由 `tcad.bias_of` 定出这次的偏压（取偏压电极上的电压，偏压电极是 `config.json` 的 `field.device.bias.electrode`，没写时是器件文件的 `bias.electrode`），直接选项 `-bias`、`-irr`、`--mode` 作为这次的 `field.voltage`、`field.irradiation_flux`、`field.mode` 交给 `execute`（见[选项与配置键](#选项与配置键)）。然后定位第 1 步定下的 project 的 `field/`，按 `field` 段设置进入场节点求解。
   - **为真（已有实验文件夹）**：读取 `config.json`，保留文件读取和解析错误。
3. **拦截场文件夹自身**：目标是场文件夹时，先检查 `device` 是非空字符串，再提示 `raser field <器件>`；配置无有效器件时指出配置错误。
4. **为实验准备共享场**：先拒绝 `-ext`、`--tcad-trapping`、`-flip`，再拒绝 `-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr`、`--mode`；其余运行选项照常使用。已注册且有自有 `field.*` 设置的应用提示在目标目录运行应用命令，普通实验提示使用 `raser field <器件>`（TCAD 导入选项提示 `raser field <器件> -ext=<文件>`），未注册的工作流只列出被拒选项。然后加载对应实验类定义，进入该实验所属的工程根目录与组件上下文，调用 `make_shared`：
   - 先像实验命令一样核对视图布局：`<实验>/analysis` 或 `<实验>/points.json` 是真文件夹、`points` 不是文件夹、`points/latest` 或 `points/.<种子标签>` 不是软链接时报 `SystemExit`，什么都不求；`--dry-run` 也一样。
   - 按实验 `config.json` 的分段设置展开目标扫描点，实验的 `config.json` **保持原样**。
   - 收集各扫描点所需的共享场需求。
   - 若 `kwargs["dry_run"]` 为真：逐点检查 `ready(options, files) is not None`，打印 `f"{root}: {piece.name} {state} for {options}"`（`state` 为 `"ready"` 或 `"to be made"`）后返回。
   - 否则调用 `_make_shared` 补算全部未就绪的共享场节点。

### 节点指纹、加锁与进程启动

求解场节点时，按以下顺序核对输入、加锁并启动作业进程：

1. **提取求解开关的指纹项（`settings(kwargs)`）**：先校验 `--tcad-trapping`（未带 `-ext`/`--extract` 传入即抛出 `ValueError`）。令 `imported = None`；若打开了 TCAD 导入（`kwargs.get("input") is not None`），读取 `Path(kwargs["input"]).read_bytes()` 的完整 64 位小写十六进制 SHA-256 摘要赋给 `imported`。返回 `{"umf": bool(kwargs.get("umf")), "imported": imported}`；只要是 TCAD 导入就**始终**再加入 `"tcad_trapping": <模式>`（默认也是 `"tdr"`）与 `"flip": bool(kwargs.get("flip"))`：旧节点没有 `tcad_trapping`，默认模式的旧节点——里面可能把复合率当俘获率——不会因指纹相同被复用，`-flip` 与不翻转也不会共用节点。UMFPACK 与 TCAD 导入都未打开时为 `{"umf": False, "imported": None}`，非 TCAD 的 DEVSIM 场节点不受影响。
2. **核对节点指纹与复用**：将 `field` 环节用到的设置值（含偏压、辐照注量、场模式、实验自带场设置，以及 `settings` 返回的线性求解器/TCAD 开关；规划中的 `field` 所选网格选项尚未实现）与器件组件文件中 `field` 读取的部分（器件 `"field"` 段，以及 `Reading` 记录进 `"read"` 的器件属性、顶层与一级嵌套 JSON 键及外部网格文件 SHA-256 哈希）汇总取指纹作为 `<节点号>`。设置值里的偏压在 TCAD 导入时取 `tcad.bias_of` 从 TDR 文件读到的偏压电极电压，辐照注量取 `_flux_of_run` 的返回值：
   - 若对应场节点在 `work/<器件>/field/nodes/<节点号>/` 下已存在且已完成求解，直接复用该节点；若当前代码版本与 `node.json` 记录不一致，打印一条提示，结果照常复用。
   - 若需要求解或补算子任务，对该节点单独加锁（写到一半的节点带 `.part` 后缀，写完才改为正式名字，`find` 跳过带 `.part` 后缀的目录），并在 `node.json` 中记录输入、代码版本与运行状态。已有正式名字的节点：TCAD 导入在 `_weighting_written(folder, device, asked["voltage"])` 为假时调用 `_complete_import`，由 `tcad.complete_weighting(kwargs["input"], my_d, folder, kwargs["bias"], kwargs["flip"], threads=kwargs.get("threads"))` 从同一文件补写所缺的权重场文件，打印 `f"{folder}: the weighting field of {kwargs['input']} at {bias} V"`，为真时打印 `f"{folder}: already solved"`；其余器件就地补算它缺的子任务。
3. **启动作业与构造子命令**
   - `job_runtime_command(kwargs)` 将显式指定的 `--threads <N>` 追加到 `job_command(kwargs)` 生成的参数之后。该选项只传给子作业，不参与共享场运行目录 `field/runs/shared_<编号>/` 的指纹计算。
   - 单个目标、未传 `jobs` 且非 `-b` 时，在当前进程通过 `_logged` 直接调用 `_run_job`；多目标或 `jobs=1`（仿真链 `start` 传入，确保 DEVSIM 只在独立子进程或集群作业里加载）且非 `-b` 时启动独立子进程；`-b` 时提交到集群。
   - 启动独立子进程或集群作业时，由 `job_command(kwargs)` 构造子命令参数，把本节点的 `-bias`、求解开关（`-iv`、`-cv`、`-wf`、`-umf`、`-flip`）与 TCAD 导入文件的绝对路径（`-ext`）传给子命令。

### 作业求解调度

场求解作业持节点锁进入 `solve(kwargs)`，按以下严格顺序执行：

1. **校验 `field.mode`**：
   - 若 `kwargs["mode"] == "fast"` 且 `not HAS_DEVSIM`，打印 `f"devsim is not installed: the field of {kwargs['det_name']} is found in the fast mode, not the full one"`。
   - 若 `kwargs["mode"] != "full"`，抛出 `NotImplementedError(f"the {kwargs['mode']} mode of a field is not there yet: only field.mode 'full' is")`。
2. **外部 TCAD 导入分支**：若 `kwargs["input"] is not None`，调用 `_import(kwargs)`：
   - 构造 `my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])`；
   - 调用 `bias = tcad.import_field(kwargs["input"], my_d, kwargs["_run_path"], kwargs["bias"], kwargs["flip"], trapping=_tcad_trapping(kwargs), threads=kwargs.get("threads"))` 导入体区场（默认 `tdr` 仅读取成对且单位为 `s^-1`/`1/s` 的自定义 `TrappingRate_n`/`TrappingRate_p`，缺失时记无俘获率而不静默兜底；显式指定 `--tcad-trapping lifetime` 时按 `1 / eLifetime`、`1 / hLifetime` 计算单有效寿命近似）、生成导电区、求解各读出电极权重场并更新节点记录中的 `axes`、`read`、`trapping` 与 `solved`；
   - 打印 `f"{kwargs['_run_path']}: the field of {kwargs['input']} at {bias} V"` 并直接返回（跳过 `_solved` 检查与 UMFPACK 加载）。
3. **切线性求解器与解析偏压、求解器配置**：
   - 若 `kwargs["umf"]` 为真，导入 `devsim.umfpack.umfshim` 将本进程 DEVSIM 线性求解器设为 UMFPACK。
   - `_bias(kwargs)`：若 `kwargs["bias"] is not None`，取 `float(kwargs["bias"])`（$\text{V}$）；否则取 `signal_device(kwargs["_files"]["device"], kwargs["det_name"]).voltage`（$\text{V}$）。
   - `_solver(kwargs)` 将加载后的 `field.solver` 逐层合并到 `SOLVER` 的独立副本。新旧运行的 `field` 设置也在按相同规则加载后比较。
4. **规划子任务并跳过已完成项**：
   - 按顺序生成 `named`：`kwargs["iv"]` 为真加 `"iv"`、`kwargs["cv"] is not None` 加 `"cv"`、`kwargs["wf"]` 为真加 `"wf"`。
   - 令 `cv_at = _bias(kwargs)`（当 `kwargs["cv"] is True`）或 `kwargs["cv"]`（$\text{V}$）。
   - 调用 `_solved(kwargs, asset, at)` 读取当前场节点记录中的 `"solved"`，判断：
     - `have["iv"] = _bias(kwargs) in solved.get("potential", [])`；
     - `have["cv"] = cv_at in solved.get("capacitance", [])`；
     - `have["wf"] = _bias(kwargs) in solved.get("weighting", [])`，且 `_weighting_written` 为真：每个读出电极的 `Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都在。
   - 令 `left = [part for part in (named or ["iv", "cv", "wf"]) if not have[part]]`。若 `left` 为空，打印 `f"{kwargs['_run_path']}: already solved"` 并返回。
5. **逐项求解并清空 DEVSIM 状态**：遍历 `done, part in enumerate(left)`：
   - 若 `done > 0`，调用 `_empty_devsim()`：从 `devsim.get_parameter_list()` 读取存在的 `"direct_solver"` 与 `"solver_callback"`，调用 `devsim.reset_devsim()`，再把这两个参数写回 DEVSIM。
   - 若 `part == "cv"`，调用 `_capacitance(kwargs)`：
     1. 令 `my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])`、`voltage = _bias(kwargs)`（`kwargs["cv"] is True`）或 `float(kwargs["cv"])`（$\text{V}$）、`folder = Path(kwargs["_run_path"])`；
     2. 调用 `value, frequency = saved_point.capacitance(my_d, folder, voltage, _solver(kwargs), threads=kwargs.get("threads"))` 加载 `folder / f"{float(voltage)}V.devsim"`（缺失时抛出 `FileNotFoundError`）；
     3. 构造 `point = {"voltage_V": voltage, "specific_capacitance_pF": value, "per": {1: "cm^2", 2: "cm", 3: "device"}[my_d.dimension], "area_factor": float(my_d.device_dict.get("area_factor", 1.0)), "frequency_Hz": frequency}`；
     4. 将 `point` 写入 `folder / f"{voltage}V.cv.json"`，调用 `save_solved(str(folder), "capacitance", voltage)` 更新节点记录，并打印 `point`。
   - 若 `part` 为 `"iv"` 或 `"wf"`，调用 `_ramp_or_weighting(kwargs, cv=not named, wf=(part == "wf"))`，将 `target=kwargs["det_name"]`、`bias=_bias(kwargs)`、`cv`、`wf`、`solver=_solver(kwargs)`、`_field_directory=kwargs["_run_path"]` 合并后传给 `solver_section.main`。
6. **原子落盘与集群唤醒**：`solve` 返回后，将写到一半带 `.part` 后缀的节点完成落盘并更新运行状态。若处于集群作业环境（`RASER_CLUSTER_JOB` 非空），`_start_again` 读取等待该场的下游命令列表：对每条等待记录，若 `RASER_RESUBMIT_DEPTH < _WAITING_DEPTH`（`8`），以深度 `+1` 重试最多 `_STARTS`（`4`）次、每次间隔 `_PAUSE`（`30` $\text{s}$）在 `entry["cwd"]` 下重新执行 `raser <command>`；拉起成功后将该条目从等待列表中移除。

### 仿真链共享场检查、补算与交付

八环节仿真链及多器件实验通过 `chain.py` 与 `stages/field` 按以下步骤与共享场节点交互：

1. **实验类组装与器件视图切换（`_of`）**：
   - 实验类声明其包含的环节、器件、各器件角色（如被测器件、参考器件），不写设置的取值。链上 `current` 读取 `deposit` 和 `field` 节点，`readout` 读取 `current` 和 `field` 节点，其后依次衔接 `digitizer`、`trigger`、`reconstruction`、`analysis`。多器件实验通过 `_of(kwargs, device)` 将配置与组件视图切换到对应器件。
2. **确定运行辐照注量（`_flux_of_run(my_d, options)`）**：若 `field` 段配置给出了辐照注量，返回 `float(...)`（$\text{cm}^{-2}$）；否则返回 `float(my_d.irradiation_flux)`（无辐照段时为 `0.0` $\text{cm}^{-2}$）。注量不为 `0` 而 `my_d.irradiation_model is None` 时抛出 `ValueError(f"{my_d.det_name} has no irradiation_model: its field cannot be solved at the irradiation flux {flux:g}")`。
3. **检查共享场节点就绪（`ready(options, files)`）**：
   - 取 `device = files["device"]`，调用 `asked = _settings(options, device)` 得到该点的设置值：偏压、`_flux_of_run` 给出的辐照注量、`field.mode`、线性求解器开关与 TCAD 导入文件。
   - 调用 `find(asked, device)` 在 `work/<器件>/field/nodes/` 下找设置值相同、已写完、`read` 与器件一致（`changed(read, my_d)` 逐项比对 `"attributes"`、`"keys"` 与外部网格文件 `"files"` 的 SHA-256 哈希）的节点，再核对 `solved.potential` 含该偏压；实验要权重场时（只取场的实验不要），还核对 `solved.weighting` 含该偏压，且每个读出电极的 `weightingfield/<电极>/Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都在；找不到节点或有一项不满足时返回 `None`，就绪时返回场节点目录 `folder`。
4. **去重补算与等待（`_make_shared` 与 `start`）**：
   - 主命令遍历每个待运行扫描点所需的共享场，按器件与 `field` 段设置去重；当某组需求未在本次命令中启动且 `ready(options, files) is None` 时，调用 `start(kwargs, options, files)`：
     1. 组装 `raser field <device> -bias <偏压> --mode <模式>` 命令参数，只求场的实验加上 `-iv`，显式指定线程数时加上 `--threads <N>`；把扫描点解析后的整份器件文件放进内部 `overlay` 的 `"files"` 交给子作业（`overlay["set"]["field.irradiation_flux"]` 是这个点的辐照注量，与器件文件里的值相同时为 `null`；实验自带的场设置合成一个对象，记在 `overlay["set"]["field.own"]`），不写回实验配置；子作业（`execute(..., register=False)`）不读场自己的 `config.json`，只有一个点，文件夹是 `field/runs/shared_<编号>/`，`<编号>` 是这个点的设置、器件文件与 `job_command` 选项的指纹（计算方法与节点号相同，不含 `--threads`）：输入相同的补算用同一个文件夹，输入不同的各有各的 `run.json`。场的 `config.json` 不存在时，子作业写出第一次 `raser field <器件>` 写的那份（`FIRST_SETTINGS`），供 `raser status` 读；已有的（含空的 `{}`、断开的软链接和旧格式）不读也不改。
     2. 写入 `batch=kwargs["batch"]`、`mem=kwargs["mem"]`、`jobs=1`（确保在独立子进程或集群作业中执行，DEVSIM 只在那里加载）、`_argv`（辐照注量不同于器件文件或有实验自带的场设置时为 `None`，否则为命令词）、`_first_settings=FIRST_SETTINGS`、`_entry_command_prefix=("field",)`、`overlay=overlay`、`_waiting=kwargs.get("_waiting")`（仅 `-b` 时非空）。
     3. 打印 `"solving the field first: " + " ".join(["raser", *words])`（辐照注量不同于器件文件时的 `field.irradiation_flux=<值>` 和实验自带的场设置在末尾括号中列出），启动场求解。
   - 若 `start` 因另一进程持有节点锁而抛出 `Running`，`_make_shared` 打印 `f"{piece.name}: {running}"` 并跳过；随后主命令检测到 `ready` 为 `None`，将对应下游作业移入等待并打印等待提示。
   - 若非 `-b` 且非 `--dry-run`，`start` 返回后再次检查 `ready(options, files)`；仍为 `None` 时抛出 `RuntimeError(f"{piece.name} was made in this process and is still not ready for a point of {root}: waiting would not help")`。
5. **参数表记录、视图链接与作业内校验（`chain._field`）**：
   - 共享场节点就绪后，主命令将该场节点的 `<节点号>` 写入这次运行的参数表，将这一代视图里的 `<点名>/field` 软链接指向该场节点，并将该 `<节点号>` 作为上游节点号传给 `current` 与 `readout` 计算各自的节点指纹。
   - 作业执行 `field` 校验时，`_field(kwargs, device)` 先经 `_of(kwargs, device)` 切换到对应器件视图，再调用 `ready(kwargs, kwargs["_files"])`；返回 `None` 时抛出 `FileNotFoundError(f"no field of {kwargs['det_name']} ready for this run: solve it with `raser field {kwargs['det_name']}`")`。
   - `current` 与 `readout` 作业找它们读的场时（`folder_of(kwargs)`），场模式取 `field.mode`：这两个环节看到的裸名 `mode` 是 `trigger.mode`；在作业内由仿真链传下运行记录记下的上游场节点号时，还会核对就绪场节点号与之完全一致，未记下场节点或节点号不符时抛出 `FileNotFoundError` 拒绝读取。

## 软件实现

### 源文件分工

- `src/raser/stages/field/__init__.py`：实现 `raser field`（`fld`）命令注册与入口路由（`register`、`run`）、场求解调度（`solve`、`settings`、`job_command`、`job_runtime_command`）、求解辅助与单点电容写出（`_solver`、`_bias`、`_solved`、`_ramp_or_weighting`、`_capacitance`、`_import`、`_empty_devsim`），以及面向仿真链的共享场就绪检查与补算接口（`_flux_of_run`、`ready`、`start`）。
- `src/raser/stages/chain.py`：组装仿真链中 `field` 与下游 `current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 的衔接，提供单/多器件视图切换 `_of`、场就绪校验函数 `_field`，以及只跑场的应用的片 `field_only`。
- `src/raser/lifecycle/`（`workflow.py`、`slices.py`）：管理分段 `config.json` 读取、参数表节点与一代视图 `points/<代>/<点名>/<环节>/<作业号>` 的建立与发布、节点指纹计算与 `node.json` 读写、单节点加锁与 `.part` 原子落盘、共享场预检与去重补算（`make_shared`、`_make_shared`），以及本地进程封装与集群唤醒等待命令（`_start`、`_run_job`、`_start_again`）。
- `src/raser/core/field/`（`solved.py`、`reading.py`、`solver_section.py`、`saved_point.py`、`tcad.py`、`save_milestone.py`、`circuit_parameters.py`、`device_circuit.py`）：被本环节及下游电路调用的底层模块，分别提供 `HAS_DEVSIM` 与场节点记录/电容/未耗尽层读取（`solved.py`）、器件读取追踪比对（`Reading`、`changed`）、默认求解器配置与 DEVSIM 入口（`SOLVER`、`main`）、单点电容求解（`capacitance`）、Sentaurus TDR 导入（`import_field`）、求解状态更新（`save_solved`）与器件参数等效电路构造。

### 核心数据结构

| 数据结构 | 字段 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `settings` 字典 | `umf` | `bool` | 无 | 是否打开 UMFPACK 线性求解器开关 |
| `settings` 字典 | `imported` | `str \| None` | 无 | TCAD 导入的 TDR 文件的完整 64 位 SHA-256 哈希，未导入为 `None` |
| `settings` 字典 | `tcad_trapping`（仅 TCAD 导入） | `str` | 无 | TCAD 导入时为 `"tdr"`（默认）或 `"lifetime"`，纳入场节点指纹 |
| `settings` 字典 | `flip`（仅 TCAD 导入） | `bool` | 无 | TCAD 导入时是否反转坐标列序（`-flip`），纳入场节点指纹 |
| `point` 电容字典 | `voltage_V` | `float` | $\text{V}$ | 单点小信号电容求解偏置电压 |
| `point` 电容字典 | `specific_capacitance_pF` | `float` | 1D $\text{pF/cm}^2$，2D $\text{pF/cm}$，3D $\text{pF}$ | 网格比电容（3D 为器件电容） |
| `point` 电容字典 | `per` | `str` | 无 | 比电容归一化基准：`"cm^2"`、`"cm"` 或 `"device"` |
| `point` 电容字典 | `area_factor` | `float` | 1D $\text{cm}^2$，2D $\text{cm}$，3D 无量纲 | 器件面积或长度换算因子（缺省 `1.0`） |
| `point` 电容字典 | `frequency_Hz` | `float` | $\text{Hz}$ | 小信号 AC 求解频率 |

## 接口

### 选项与配置键

命令是 `raser field [路径]`：不给路径就是当前文件夹，给了就是相对或绝对路径，可为器件名、器件 project 路径或含 `config.json` 的实验文件夹路径；传入场文件夹本身会中止。`raser field --draw <器件>` 不求解，不读实验设置，按器件文件 `mesh` 段写的那套网格搭出该器件的网格，画两张图存进 `work/<器件>/plots/`：`mesh.png` 是网格的形状（一维横轴是各节点的深度、纵轴是该节点到下一节点的距离，两轴都线性，二维画三角形网格，三维画器件表面的三角形面片），`mesh_doping.png` 是各网格节点上的净掺杂 $N_D-N_A$，按浓度着色：二维器件在网格的三角形上、三维器件在网格里离 $y$ 范围中点最近的那层节点上的四面体面上，按节点值线性插值，铺到在横向、深度上都比最小的三角形更细的规则网格上画出，所需像素超过 $5\times10^7$ 时报错退出，写出所需行列数、最窄三角形的横向跨度和最扁三角形的深度跨度；三维图内写出这层的 $y$，这层上没有四面体面时报错退出。二维纵深网格与三维切面都是横轴器件横向坐标 $x$、纵轴深度（0 在上向下增大）；二维横向网格（`mesh.plugin` 为真，如柱电极单元）按物理坐标画 $x$-$y$ 平面（横轴 $x$、纵轴 $y$，0 在下向上增大）。含多个半导体区域的器件会读取全部含 `NetDoping` 模型的区域、跳过无掺杂空气区，并逐区插值合成到同一张掺杂图上；任一节点的 `NetDoping` 为非有限值（NaN 或 Inf）时报错退出。器件文件 `mesh` 段写 `"mesher": "sde"` 的器件，网格来自 Sentaurus 的 TDR 文件，RASER 不自己搭网格，命令报错退出：`<器件>: its mesh is "mesher": "sde", read from a Sentaurus TDR file; RASER builds no mesh of it to draw`。`mesh` 段只有 `tcad_mesh` 或 `plugin`、没有 RASER 自己搭的网格（二维要 `gmsh_mesh` 或 `2D_mesh`，三维要 `gmsh_mesh`）的器件同样报错退出：`<器件>: its mesh is "<键>", which RASER does not build; RASER draws no mesh of this kind`。独立运行使用直接命令行选项 `-bias`、`-irr`、`--mode`、`-iv`、`-cv`、`-wf`、`-umf`、`-ext`、`-flip`；公共运行与集群选项 `-b`/`--batch`、`-t`、`-mem`、`--dry-run` 见[命令行接口（`raser`）](../cli.md)与[实验、扫描点与种子](../lifecycle/experiments.md)；其中 `-b`/`--batch`、`-t`/`--test`、`--dry-run`、非默认 `-mem` 以及独立场求解/导入选项（`-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr`/`--irradiation_flux`、`--mode`、`-ext`/`--extract`、`-flip`、`--tcad-trapping`）以及内部作业选项（`--generation`、`--run-id`、`--job-dir`、`--job-index`）与 `--draw` 联用时报错退出。

`raser field` 对器件和实验目录都接受 `--threads <N>`，与 `--draw` 同用时报错。`N` 必须是正整数。求解器直接使用指定数量的 DEVSIM 装配线程，可以超过 4。该设置同样适用于 `-cv` 恢复存点、HEMT 求场、TCAD 导入和计算缺少的权重场。省略该选项时，程序按照 CPU 亲和性和批作业核数中较小的值分配线程。本地进程池并行求场时，各作业均分可用核数，向下取整后限制在 1 到 4 之间。现有命令行按顺序求场，详见[装配线程的计算方法](../core/field.md)。

实验目录和集群提交入口把显式指定的线程数传给求场作业。`--threads` 不写入 `config.json`、`run.json`、场节点的 `node.json` 或存点的 `*.parameters.json`，也不参与 `field/runs/shared_<编号>/` 的指纹计算。只改变线程数时，程序复用相同的场节点和共享场运行目录，仍在排队或运行的作业不会重复提交。

`raser field` 对器件和实验目录都接受 `--threads <N>`，与 `--draw` 同用时报错。`N` 必须是正整数。求解器直接使用指定数量的 DEVSIM 装配线程，可以超过 4。该设置同样适用于 `-cv` 恢复存点、HEMT 求场、TCAD 导入和计算缺少的权重场。省略该选项时，程序按照 CPU 亲和性和批作业核数中较小的值分配线程。本地进程池并行求场时，各作业均分可用核数，向下取整后限制在 1 到 4 之间。现有命令行按顺序求场，详见[装配线程的计算方法](../core/field.md)。

实验目录和集群提交入口把显式指定的线程数传给求场作业。`--threads` 不写入 `config.json`、`run.json`、场节点的 `node.json` 或存点的 `*.parameters.json`，也不参与 `field/runs/shared_<编号>/` 的指纹计算。只改变线程数时，程序复用相同的场节点和共享场运行目录，仍在排队或运行的作业不会重复提交。

实验中的 `field` 段设置取自实验 `config.json`（单值是固定取值，列表是扫描取值；普通命令只读不写回）；独立求解 `raser field <器件>` 则由上述直接命令行选项指定。代码不留默认值（只写器件名第一次求场时写出的 `field/config.json` 例外，见上文“器件或工程路径”）：表里“示例里的值”是 `examples/HPK-Si-PiN/signal/config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `200.0`（写 `null` 时取器件文件里的偏压 `bias.voltage`） | $\text{V}$ | 目标偏置电压（`float`）；缺场时链命令以 `-bias <值> --mode <模式>` 调用 `raser field`；TCAD 导入时核对 TDR 电极电压，或在 TDR 无电极电压时指定偏压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有辐照块时为 `0`） | $\text{cm}^{-2}$ | 辐照注量（`float`，$1\ \text{MeV}$ 中子等效注量）；不为 `0` 时器件文件要有辐照模型 |
| `field.mode` | `"full"` | 无 | 场获取模式，可选 `"full"`、`"semi_fast"`、`"fast"`；当前只实现 `"full"` |

独立求解 `raser field <器件>` 时，`-bias`、`-irr`、`--mode` 依次作为这次的 `field.voltage`、`field.irradiation_flux`、`field.mode`，在展开扫描点之前盖过 `config.json` 里该键的单值或扫描（只用于这次，不写回）：`field.voltage` 写成 `[100, 200]` 而命令给 `-bias 150` 时只规划 `150 V` 一个点。`field.voltage` 就是器件文件里的偏压 `bias.voltage`；`config.json` 另用 `field.device.bias.voltage` 给出不同的值时，规划期报错，指出两者都是器件偏压、只能给一次。`field.mode` 没有值（省略或 `null`，且没给 `--mode`）时，规划期（含 `--dry-run`）报 `config.json has no field.mode`。带 `-ext` 导入 TCAD 文件时，一个文件只有一个偏压：先用 `tcad.bias_of` 定出它（TDR 记有电极电压就取偏压电极上的，偏压电极是 `field.device.bias.electrode`，没写时是器件文件的 `bias.electrode`；给了不同的 `-bias` 报错；没记时须给 `-bias`），这个偏压作为这次的 `field.voltage`，`config.json` 里的偏压扫描不展开。

独立场目录的 `field/config.json` 和实验一样按八段写；它的 `field` 段除 `voltage`、`irradiation_flux`、`mode` 外还接受可选键 `bandgap_narrowing`，只有独立的 `field` 接受（其他实验的 `field` 段写它时读配置即报错），覆盖器件文件的硅禁带变窄模型（省略时沿用器件文件；设为 `"Slotboom"` 或 `null` 时覆盖器件文件，覆盖后的值进入器件 `Reading` 指纹：与器件解析值不同则生成新节点，相同则复用已有节点；校验规则同 [../core/device.md](../core/device.md)）。实验自带的场设置（如 `raser hemt` 的 `drain_bias`）只由补算交给子作业，不是 `field/config.json` 的键，`field` 段写 `own` 时读配置即报错。示例：

```json
{
  "workflow": "field",
  "device": "HPK-Si-PiN",
  "field": {
    "voltage": null,
    "irradiation_flux": null,
    "mode": "full",
    "bandgap_narrowing": "Slotboom"
  },
  "deposit": {},
  "current": {},
  "readout": {},
  "digitizer": {},
  "trigger": {},
  "reconstruction": {},
  "analysis": {},
  "names": {}
}
```

（若需对比开启与关闭，可在 `field` 段写 `"bandgap_narrowing": ["Slotboom", null]`；覆盖值偏离器件文件默认解析值时，视图点名会在最前附加 `bandgap_narrowing_<值>_` 并在 `field/points.json` 中记录对应键值，避免两个扫描点互相覆盖。下游实验链自动触发 `raser field` 求共享场时，把实验端解析出的整份器件文件交给子作业，子作业不读独立 `field/config.json` 的设置，禁带变窄取这份器件文件的。）

`field` 段还有这几类设置，各自做的事如下：

- **网格（规划设计，尚未实现）**：规划同一器件可配多套网格并由 `field` 段的设置指定选用哪一套；现行实现无此 `field` 选项，直接读取器件 JSON 的单一 `mesh` 段。
- **子任务**：IV 扫描从 `0 V` 扫到目标偏压求解电势与电场并输出 IV 曲线；单点电容从已有 `<V>V.devsim` 重载该偏压做小信号电容求解，写出 `<V>V.cv.json`；权重场读取同偏压 `Conductive_<V>V.pkl` 求解各读出电极权重场并存下它到其余电极的电容（单节距重复排布的条形电极另算条间互容），读出取它作结电容。三个都不打开时做整套求解：含沿途 CV 的偏压扫描，在目标偏压求单点电容，再求权重场。
- **UMFPACK**：求解前加载 `devsim.umfpack.umfshim`，切至 UMFPACK 线性求解器。
- **TCAD 导入**：给出 Sentaurus TDR 文件（`-ext`/`--extract`），跳过 DEVSIM 偏压扫描，导入体区场并在其网格上求权重场；坐标翻转（`-flip`）只配合 TCAD 导入，反转节点坐标列序（2D 绘图交换 `x` 与 `y` 轴，3D 的 `points[:, ::-1]` 与导电区、权重势一致）；俘获率导入模式由 `--tcad-trapping {tdr,lifetime}` 指定（仅可配合 `-ext` 使用，未带 `-ext` 传入即报 `ValueError`）：默认 `tdr` 严格读取单位为 `s^-1` 或 `1/s` 的自定义 `TrappingRate_n`/`TrappingRate_p`（缺失时把该偏压记为 `trapping.by_bias.<V>.available = false` 而不写俘获率文件，重导时删除该偏压旧俘获文件和旧图，下游开启俘获时直接报 `ValueError`），显式传入 `--tcad-trapping lifetime` 时要求单位为 `s` 的正有限 `eLifetime`/`hLifetime` 并按 `1 / eLifetime`、`1 / hLifetime` 写出俘获率。实验目录入口先读取配置并识别场文件夹，再拒绝这些导入选项。
- **实验目录的直接选项**：`raser field <实验目录>` 拒绝 `-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr`、`--mode`；`--batch`、`-mem` 和 `--dry-run` 照常使用。

单场节点单作业执行、固定子任务顺序 `iv → cv → wf`、整套求解时沿途算 CV、只实现 `field.mode` 为 `"full"`、DEVSIM 重置保留参数列表、集群唤醒重试次数与递归深度上限都写死在代码里。

器件文件里 `field` 读的键：

| 键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.solver` | `SOLVER`（见[场求解与加载（`core/field`）](../core/field.md)） | 依子键而定 | 深度合并覆盖求解器配置 `SOLVER` |
| `area_factor` | `1.0` | 1D $\text{cm}^2$，2D $\text{cm}$，3D 无量纲 | `_capacitance` 写入 `<V>V.cv.json` 的器件面积/长度换算因子 |

### 读写的文件

以下共享场节点文件位于 `<场节点目录>`（即 `work/<器件>/field/nodes/<节点号>/`，示例就地运行时为 `examples/<器件>/field/nodes/<节点号>/`；写入期间目录带 `.part` 后缀并单独加锁）内，实验侧通过参数表和一代视图里的 `<点名>/field` 引用。

#### 本环节直接读写的文件

- **读入的输入文件**：
  - 器件 JSON（project 内的 `device.json` 或内置组件 `<器件名>.json`）：由本环节读取，其中被 `field` 用到的部分纳入场节点输入指纹并记入 `node.json`。
  - `<实验文件夹>/config.json`：按八个环节分段的完整配置文件；在 `raser field <实验文件夹>` 或链命令补算共享场时读取其中的 `field` 段及实验设置。
  - TCAD 导入的 TDR 文件（Sentaurus TDR，HDF5）：由 `settings` 读取全文计算 64 位 SHA-256 哈希，由 `tcad.import_field` 读取网格、电极电压与体区场。
  - `<场节点目录>/<voltage>V.devsim` 与 `<场节点目录>/Conductive_<V>V.pkl`：分别由单点电容（`saved_point.capacitance`）与权重场（`solver_section.main`）子任务读取。
- **`work/<器件>/field/config.json`**（写者：本环节，只在它不存在时写一次）：场自己的配置，和实验一样按八段写（见[实验、扫描点与种子](../lifecycle/experiments.md)），`field` 段有 `voltage`、`irradiation_flux`、`mode`，其余七段为 `{}`。只写器件名第一次求场时 `field` 段为 `{"voltage": null, "irradiation_flux": null, "mode": "full"}`，同 `examples/HPK-Si-PiN/field/config.json`，为别的实验补算共享场时写出的也是这份。
- **`<场节点目录>/node.json`**（写者：生命周期节点管理与场求解作业）：JSON 对象，原样记录该场节点的输入（`field` 环节用到的设置值与器件组件文件里用到的那一部分，指纹由它们算出），同时另记代码版本和运行状态。
- **`<场节点目录>/<voltage>V.cv.json`**（文件名保留浮点格式，如 `200.0V.cv.json`；写者：单点电容子任务 `_capacitance`）：JSON 对象，包含 `voltage_V`（`float`，$\text{V}$）、`specific_capacitance_pF`（`float`，1D $\text{pF/cm}^2$、2D $\text{pF/cm}$、3D $\text{pF}$）、`per`（`str`，`"cm^2"`/`"cm"`/`"device"`，无）、`area_factor`（`float`，1D $\text{cm}^2$、2D $\text{cm}$、3D 无量纲）、`frequency_Hz`（`float`，$\text{Hz}$）。
- **器件参数电路图资产（规划设计，尚未实现）**：规划由 `field` 环节在 `work/<器件>/field/` 下产出标上结电容、耦合电容与未耗尽层数值的器件参数电路图；现行实现不生成电路图文件，只写出电极权重场电容 `weightingfield/<电极>/Capacitance_<V>V.json` 与 `<V>V.undepleted.json`（DEVSIM 含 `z` 轴求解时）等数据文件，由 `readout` 运行时读取二者组装器件等效电路（单点电容另写 `<voltage>V.cv.json`）。
- **`work/<器件>/field/points.json` 与 `work/<器件>/field/points/<点名>`**（写者：本环节）：场的参数表与视图。`points.json` 是一个对象，键是点名，每个点有 `values`（`voltage`、`irradiation_flux`、`mode` 的取值）和 `node`（节点号）；`points/<点名>` 是指向 `../nodes/<节点号>` 的软链接。
- **`<实验文件夹>/points/<代>/points.json` 与 `<实验文件夹>/points/<代>/<点名>/field`**（写者：生命周期实验调度）：`points.json` 链到实验参数表节点 `nodes/table/<节点号>/points.json`，一行一个扫描点，记录各扫描轴取值与包括 `field` 在内的每个环节节点号；`<点名>/field` 为指向 `../../../../field/nodes/<节点号>` 的软链接视图。

#### `core/field` 写出的场数据、归档与图

在 `<场节点目录>` 内，`.pkl` 与 `Capacitance_<V>V.json` 对整数偏压省略小数点（如 `Potential_200V.pkl`），非零偏压的 `.devsim`、`.dd` 与全部 `.undepleted.json`、`.cv.json` 保留浮点格式（如 `200.0V.undepleted.json`），零偏归档写作 `0V.devsim` 与 `0V.dd`。DEVSIM 偏压扫描（在 `0 V`、每个 `saved_voltage_interval` 存盘点与目标偏压）或 TCAD 导入写出的体区场 `.pkl`（`Potential`、`Electrons`、`Holes`、`TrappingRate_n`、`TrappingRate_p`、`Conductive`、`NetDoping_0V.pkl` 或 TCAD 下的 `NetDoping_<V>V.pkl`）、未耗尽层文件 `<V>V.undepleted.json`、DEVSIM 与 Tecplot 归档（`0V`/`<V>V.devsim`、`0V`/`<V>V.dd`、`last_solvable.dd`、`<det_name>.dat`、`converted.devsim`），权重场子任务（含整套求解）或 TCAD 导入写出的权重场 `weightingfield/<电极>/Potential_<V>V.pkl` 与 `weightingfield/weightingfield.dat`，权重场子任务（含整套求解）或 TCAD 导入写出的电极电容 `weightingfield/<电极>/Capacitance_<V>V.json`，IV/CV 曲线数据（`simIV*`、`simCV*`）与各维度场分布图（一维的存进 `plots/`：`iv`、`cv`、`doping`、`potential_<V>V`、`electric_field_<V>V`、`trapping_rate_<V>V`、`weighting_potential_<电极>_<V>V`、`weighting_field_<电极>_<V>V`，各有 `.png` 与 `.pdf`），以及[转交另一求解器的器件的输出](../apps/hemt.md#输出)，其内部格式、键、形状、类型与单位以及物理求解与插值细节见[场求解与加载（`core/field`）](../core/field.md)。
