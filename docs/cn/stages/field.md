# 场求解环节（`stages/field`）

本环节由命令 `raser field [路径]`（短别名 `raser fld`，详见[命令行接口（`raser`）](../cli.md)）驱动，也在[仿真链与环节入口（`stages`）](README.md)的八环节仿真链（`field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`）中与[能量沉积环节（`stages/deposit`）](deposit.md)同处最前端。本环节调度 DEVSIM 求解（或从 Sentaurus TDR 文件导入）器件在给定偏压与辐照注量下的电势、电场、载流子浓度、俘获率、导电区标志、读出电极权重场、IV/CV 曲线、运行期网格/掺杂图（`mesh.png`、`mesh_doping.png`，一维不画 `mesh.png`，`-ext` 与 `sde` 显式跳过）、电极电容与未耗尽层数据文件及器件参数等效电路图（`device_circuit_<V>V.png`），也支持通过 `raser field --draw <器件>` 不求解、只按 1:1 输入指纹在 `<器件场项目>/field/mesh_check/plots/` 下画出该器件的网格和网格节点上的掺杂；对需要已注册参数化 Gmsh 网格的器件，本环节在求解与绘图前通过单文件 `stages/field.py` 中的 `ensure_gmsh_mesh()` 自动生成并按偏压无关的输入指纹缓存到 `<器件场项目>/field/mesh/<M[:12]>/`（一并产出纯网格图 `plots/mesh.png`，不含掺杂）。算出的场作为器件资产，按输入指纹存放在各实验共用的场节点 `./<器件>/field/nodes/<节点号>/` 下，由实验的 `points.json` 参数表记录节点号并通过 `points/<点名>/field` 软链接视图引用（结果布局见[架构总纲](../architecture.md#结果)）。它向[载流子输运与感应电流环节（`stages/current`）](current.md)交付电场、权重场、导电区与俘获率以漂移载流子，向[电子学读出环节（`stages/readout`）](readout.md)交付结电容、条间互容和未耗尽层数据文件，由 `readout` 在运行时组装器件等效电路（`field` 同时在场节点的 `plots/` 中写出标有真实数值与单位的 `device_circuit_<V>V.png/.pdf`）；场节点号变化时，上述下游环节以及[数字化环节（`stages/digitizer`）](digitizer.md)、[触发环节（`stages/trigger`）](trigger.md)、[事件重建环节（`stages/reconstruction`）](reconstruction.md)和[统计分析环节（`stages/analysis`）](analysis.md)随之算出新节点。

## 行为

器件设有 `direct_edep: true` 时，`signal_device` 在场求解和共享场检查的入口抛出 `ValueError`，报出器件名及 `direct_edep`。检查先于读取 TCAD 输入、查找或写入场节点。实验链里声明为 `Slot(direct_edep=True)` 的槽位没有 `field` 环节，也没有 `field.<槽位>.voltage`、`field.<槽位>.irradiation_flux` 设置。

### 独立求解、导入、绘图与按实验补算

`raser field --draw TARGET [--plot-dir DIR]` 根据目标选择绘图方式。两种方式都不求解，均与求解、导入、批处理和预览选项互斥。

- 目标为已解场目录或指向它的软链接（例如 `field/points/<点名>`）时，程序从已保存的数据重画。程序按场节点路径、`node.json` 场记录、已解场 `.pkl` 或 `HEMT_TRANSPORT_*.csv` 识别目录。请只使用可信目录，因为程序会读取 pickle。重画不会导入 `devsim`，也不会修改场数据、节点记录或点表。默认输出到节点的 `plots/`，HEMT 输运图默认保存在节点根目录。`--plot-dir DIR` 可将图片另存到指定目录。缺少必要输入时，程序报错并保留已有图片，不创建输出目录。
- 目标为器件名、器件文件或工程目录时，程序绘制求解前的网格和节点净掺杂。此时指定 `--plot-dir` 会报错。

常规求解和重画均保留单偏压图。一个节点记录至少两档电势时，还会生成 `potential_by_bias`、`electric_field_by_bias` 和有非零俘获率时的一维 `trapping_rate_by_bias`（PNG 和 PDF）。重画还读取已有的 IV、CV、网格和 DEVSIM 权重场数据。一维节点不画 `mesh.png`，重画时删去目标目录里旧版留下的那张。电路图从附带的 JSON 重画，保留各自的电路指纹。旧版电路 JSON 若缺少绘图信息，命令会提示并保留原图。对于旧版一维 DEVSIM 场，命令按相邻节点的电势差恢复有符号边电场。旧节点若缺少施主和受主各自的浓度，命令只绘制净掺杂。若缺少准确的未耗尽区间或电极位置，命令会提示并省略相应的阴影或权重图。缺少必需的场文件或网格连接信息时报错。详见[器件场](../core/field.md)。

在新目录中，未设置 `RASER_PROJECT_PATH` 时，下面的命令先求解 `HPK-Si-PiN` 的 IV 曲线，再通过 `200 V` 的点名重画并将图片另存到 `comparison`。

```bash
raser field HPK-Si-PiN -bias 200 -iv
raser field --draw ./HPK-Si-PiN/field/points/voltage_200 --plot-dir ./comparison
```

独立运行 `raser field [路径]`（或 `raser fld [路径]`）时，可以提供相对或绝对路径。省略路径时，当前目录必须包含 `config.json`。使用 `--draw` 时，绘图目标取代位置参数。器件网格图统一保存在 `<器件场项目>/field/mesh_check/plots/`，详见[选项与配置键](#选项与配置键)。常规求解根据目标路径是否属于某个实验（含实验 `config.json`）区分两类目标。

- **器件或工程路径**：按[器件模型（`core/device`）](../core/device.md)的规则查找器件定义（project 里有自己的器件文件 `<project>/components/device/<名字>.json` 就用自己的，只写名字时到内置[探测器组件（`components/device`）](../components/device.md)里找），在 `./<器件>/field/nodes/<节点号>/`（或对应 project 根目录下的 `field/nodes/<节点号>/`）下求解或导入场节点。器件 JSON 保留几何和默认网格。求解一维场时，可以用 `field.mesh` 选择另一份步长表。独立运行 `raser field <器件>` 时使用其自身的直接命令行选项（`-bias`、`-irr`、`--mode`、`-iv`、`-cv`、`-wf`、`-umf`、`-ext`、`-flip`）指定偏压、辐照注量、场模式及求解子任务与导入选项。器件或工程写的是名字还是路径，按[公共基础设施（`supports`）](../supports/README.md)第 2 步的判据定。只写器件名时，config、器件、节点与点表都在同一个 project 里，project 按以下顺序定：设了 `RASER_PROJECT_PATH` 时取它（相对路径按命令所在目录化成绝对路径，交给作业的也是这个绝对路径）；否则当前文件夹名为 `field`、其 `config.json` 是这个器件的场（`workflow` 为 `"field"`，`device` 为这个名字）时取它的上一级；否则取命令所在目录下的 `./<器件>/`，它不存在而名字是内置模板时先把模板复制成 `./<器件>/`（模板带的 `field/config.json` 随之而来），不是模板时直接用 `./<器件>/`，没有就由这次运行建出。这个 project 的 `field/config.json` 不存在时（第一次求这个器件的场），命令以 `{"mode": "full", "irradiation_flux": null}`（与内置模板的场配置相同）求解，在占住要写的节点文件夹之后写出这份 `config.json`；`--dry-run` 与 `-b -t` 只打印，不建文件夹或文件；空的 `{}` 或断开软链接的 `config.json` 不覆盖，照样报 `config.json` 不存在。目标按这条判据是路径而不存在时，命令在读任何文件之前报 `FileNotFoundError: <目标>: no such file or directory`，不按同名器件求解，不建文件夹或锁。本页的 `<器件场项目>` 指按上述规则选定的项目，路径参数由 `project_of` 推断项目根目录。按名称绘图时跳过当前 `field/config.json` 的检查。网格缓存位于 `<器件场项目>/field/mesh/<M[:12]>/`，通常为 `./<器件>/field/mesh/<M[:12]>/`。
- **实验文件夹路径**：当目标下存在实验的 `config.json` 时，命令读取其中的实验类定义、器件与分段配置，切到该实验所属的工程根目录与组件路径，按 `config.json` 的设置定这次跑哪些环节（`reconstruction.hits=deposit` 的链实验不跑 `field`，见[仿真链与环节入口](README.md#跑整链的实验类)），再按 `config.json` 中各扫描点的需求逐点检查并补算尚未就绪的共享场节点（实验的 `config.json` 保持原样）；配合 `--dry-run` 只打印各点共享场是 `ready`、`to be made`，还是因[电流上限](../core/field.md#偏压扫描与收敛)做不出来的原因。

如果把共享场文件夹本身作为目标传入，命令立即中止：

```text
<folder>: this is the field itself; give its device, raser field <device>
```

原因：传入的是共享场文件夹本身。改传报错末尾给出的器件名（`raser field <device>`）即可。

最小示例：用 `raser new --from HPK-Si-PiN ./my-PiN` 建好 project 后，先预览实验各扫描点的共享场是否就绪，再在已保存的 `200.0V.devsim` 上补算单点小信号电容（`-cv 200` 打开单点电容求解）：

```bash
raser field ./my-PiN/signal --dry-run
raser field my-PiN -bias 200 -cv 200
```

第一条命令逐点打印 `<实验文件夹绝对路径>: field ready for <options>`，未就绪时把 `ready` 换成 `to be made` 或场做不出来的原因。第二条命令加载 `200.0V.devsim`，写出 `200.0V.cv.json` 并把 `200.0` 记入已完成求解的 `capacitance`，同时在终端打印写入的点记录字典：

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
| 三个子任务都未打开（整套求解） | 从 `0 V` 扫到目标偏压（含沿途 CV 曲线，写出 `iv.csv`、`cv.csv`），在目标偏压求单点电容，再求解各读出电极权重场 | `"potential"`、`"undepleted"`、`"capacitance"`、`"weighting"` |
| IV 扫描 | 从 `0 V` 扫到目标偏压，写出 `iv.csv` 并绘制 IV 曲线，不写 `cv.csv` | `"potential"`、`"undepleted"` |
| 单点电容 | 加载已保存的 `<V>V.devsim`，在单点求解小信号电容并写出 `<V>V.cv.json`，不写 `cv.csv` | `"capacitance"` |
| 权重场 | 读取同偏压的 `Conductive_<V>V.pkl`，求解各读出电极权重场（单单元条形电极另算条间互容） | `"weighting"` |

跳过的子任务不重算，节点里没有的 `iv.csv`、`cv.csv` 也不补写；只求过 IV 的节点再做整套求解时，CV 按单点电容补算，不写 `cv.csv`。

**电流达到上限时提前停止。** 升压途中偏压电极的电流达到 `current_limit`（缺省 100 µA）就停下，曲线保留到这一点，目标偏压没有场。以下是一次运行 `raser field SCIPP-DJ-LGAD-1D -bias 900 -iv` 的输出。

```text
the ramp stopped at 399.64599609375 V, where the current 0.000205 A reaches field.solver.current_limit = 0.0001 A: there is no field at 900.0 V, the curve is in <场目录>/iv.csv
```

这次扫描在 0、100、200、300 V 各保存一份场。程序将停止时的电流记入 `iv.csv`，只有停止偏压恰好是存盘点时才保存该处的场。

- 整套求解和 IV 扫描打印上述限流提示后正常结束。整套求解跳过 900 V 的单点电容和权重场。再次运行时，程序打印相同的提示，不重新升压。
- `raser field <device> -bias 900 -wf`、`-cv`、`-cv=500` 要的是没有到达的偏压处的结果，以这句话报 `RuntimeError`，曲线和已求出的场照常留在场节点里。`-cv=100` 要的是升压途中存过的 100 V，照常求解。
- `raser signal`、`raser current` 等要用 900 V 场的扫描点记为失败，原因就是这句话，不再求解这个场；同一次扫描里其他偏压的点照常运行，命令最后以非零退出码列出失败的点。由集群作业重新拉起的命令，和 `-b` 且 `RASER_SUBMIT_QUEUE` 非空的命令只打印这句话，不因此以非零退出码结束，所以它们的退出码 0 不表示这个点有结果。
- 集群（`-b`）上场作业正常结束，这句话在它的日志里；要用这个场的点不会再启动，其他偏压的点照常运行，`raser status` 在它的场一行写 `waiting [0]: ` 和这句话。

停下时的电流可能远大于上限，要停得更准就调小 `voltage_step.maximum`，见[偏压扫描与收敛](../core/field.md#偏压扫描与收敛)第 10 步。

上限写在器件文件里，单位 A，`null` 表示不设上限。它是整个器件的电流，所以器件文件要有 `area_factor`（3D 器件除外）：没有时不设上限，`current_limit` 写了数值则报 `ValueError`。改了上限会从 0 V 另算一个场节点，原来的节点保留，改回去仍可用：

```json
"field": {"solver": {"current_limit": 1e-3}}
```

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

原因：器件的 `defect.irradiation_model` 决定如何使用注量。请配置缺陷表或将注量设为 `0`。`field.irradiation_flux` 和命令行 `-irr` 覆盖本次求解的 `defect.irradiation_flux`，显式 `0` 仅消除注量贡献，自定义本底浓度仍然有效。

本次求解的辐照注量为负数、`inf` 或 `nan` 时，`raser field` 和读这个场的实验命令同样在查找场节点之前报错中止：

```text
ValueError: field.irradiation_flux must be finite and nonnegative
```

原因：注量来自 `field.irradiation_flux`、命令行 `-irr` 或器件的 `defect.irradiation_flux`，单位为 $\text{cm}^{-2}$，只能是有限的非负数。改正这个取值后重新运行。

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

共享场节点就绪后，实验把该扫描点对应的 `field` 节点号记入这次运行的参数表，并将这一代视图里的软链接 `<点名>/field` 指向 `./<器件>/field/nodes/<节点号>/`。作业执行 `field` 环节校验时再次确认该场节点就绪；若未找到满足当前偏压与辐照注量的就绪场，作业报错中止：

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

原因：共享场尚未求解、缺少该偏压的电势、权重场或电极电容，或期间器件文件已变动。按提示运行 `raser field <det_name>`（必要时附带 `-bias <值>`、`-irr <值>` 或 `--mode <模式>`）或重跑原链命令补算。

最小示例：在[快速入门](../getting-started.md)的示例里，把 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（改的是 `./HPK-Si-PiN/signal/config.json`），当 `HPK-Si-PiN` 的场节点尚未求解时，运行：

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
- 两个节点合起来写出的文件有体区场 `.pkl`（`Potential`、`Electrons`、`Holes`、`TrappingRate_n`、`TrappingRate_p`、`Conductive` 及 `NetDoping_0V.pkl`）、`0.0V`/`100.0V`/`200.0V` 的 `.devsim` 与 `.dd` 归档、`HPK-Si-PiN.dat`、`0.0V`/`100.0V`/`200.0V.undepleted.json`（`100.0 V` 与 `200.0 V` 均已全耗尽，`undepleted_width_um` 与 `specific_resistance_ohm_cm2` 均为 `0.0`，`specific_capacitance_pF` 为 `null`）、`weightingfield/top/Potential_100V.pkl`、`Potential_200V.pkl`、对应电容 `.json` 与 `plots/` 里对应的权重场图及器件参数等效电路图 `device_circuit_100V`、`device_circuit_200V`。
- 曲线数据为每个节点各一份 `iv.csv`、`cv.csv`；一维分布图都在 `plots/` 里，各有 `.png` 与 `.pdf`：`iv`、`cv`、`doping`、`mesh_doping`，以及 `electric_field_0V`、`electric_field_100V`、`electric_field_200V`、`potential_0V`、`potential_100V`、`potential_200V`、`weighting_potential_top_100V`、`weighting_potential_top_200V`、`weighting_field_top_100V`、`weighting_field_top_200V`、`device_circuit_100V`、`device_circuit_200V`（未加辐照，不画俘获率图）。
- 实验在参数表 `points.json` 中为 `voltage_100` 和 `voltage_200` 两个扫描点记下各自的 `field` 节点号，并将 `points/voltage_100/field`、`points/voltage_200/field` 软链接指向对应的场节点（可用 `raser status` 查看各点各环节的状态和节点号）。
- 场文件夹自己也有给人看的视图：`field/points/voltage_100`、`field/points/voltage_200` 分别链到这两个节点，`field/points.json` 记下每个点的偏压、辐照注量、场模式和节点号。

下面三张图由 `raser new --from HPK-Si-PiN ./my-PiN` 复制示例、把副本 `config.json` 的 `field.voltage` 设为 `[100, 200]` 后运行 `raser signal my-PiN -s 2 --seed 1` 补算场时画出，取自 `200 V` 场节点的 `./my-PiN/field/points/voltage_200/plots/iv.png`、`cv.png` 和 `electric_field_200V.png`。

![HPK-Si-PiN IV 曲线](../../images/field/iv-HPK-Si-PiN.png)

`10–200 V` 反向偏压下暗电流在 `63–71 pA` 之间。

![HPK-Si-PiN CV 曲线](../../images/field/cv-HPK-Si-PiN.png)

左图为电容 $C$、右图为 $1/C^2$ 随反向偏压变化；$1/C^2$ 在约 `10–20 V` 处拐平，器件在此全耗尽。

![HPK-Si-PiN 200 V 一维电场分布](../../images/field/efield-HPK-Si-PiN-200V.png)

电场只在 `1–50 μm` 的灵敏区里不为零，呈梯形，峰值约 `42.5 kV/cm`，在 `1 μm` 处。

### 分别扫描硅的电子和空穴寿命

在未设置 `RASER_PROJECT_PATH` 的新目录中，运行 `raser new --from HPK-Si-PiN ./HPK-Si-PiN` 创建工程。已有同名工程时直接使用该工程。在 `HPK-Si-PiN/field/config.json` 的 `field` 段内加入以下成员，保留原来的偏压、辐照注量和模式设置。

```json
"device": {"srh_lifetime": {"tau_n": [0.001, 0.007], "tau_p": [0.001, 0.007]}}
```

在工程的上一级运行 `raser field HPK-Si-PiN -bias 200 -iv --dry-run` 预览，再去掉 `--dry-run` 求解。电子寿命 `tau_n` 和空穴寿命 `tau_p` 的单位都是秒。程序计算两个列表的全部组合，本例得到 1/1、1/7、7/1、7/7 ms 四条 I–V。只扫描电子时，省略 `tau_p` 即可保留器件的空穴寿命，也可以把它设为固定秒数。两项均可用单值。在 `config.json` 中，`srh_lifetime` 至少要指定 `tau_n`、`tau_p` 中的一项，且只允许这两项。每个值都必须是有限正数，不能使用 `null`、空对象或空列表。若器件文件已用 `parameter` 指定 `taun` 或 `taup`，请先移除同一载流子的旧设置，再用新写法固定或扫描该项。沿用旧写法时，`parameter.value` 也必须提供有限正数。程序在启动作业前检查全部组合。

每组寿命复用匹配的场，缺少时单独求解。硅器件的 DEVSIM 场在 `field/points.json` 的 `values.srh_lifetime` 中记录实际使用的两种秒数。例如 `field/points/tau_n_0.001_tau_p_0.007_voltage_200/iv.csv` 对应电子 1 ms、空穴 7 ms。`iv.csv` 保留 `voltage_V,current_A` 两列。导入 TCAD 场时，`field.device.srh_lifetime` 既不能设单值，也不能指定扫描列表。

下表比较了未辐照的 `HPK-Si-PiN` 在 300 K 下的两组仿真。两组的电子和空穴寿命之和均为 8 ms。交换两种寿命后，反偏 200 V 时的整片漏电流只相差约 0.0033 pA。0 V 时，两个准中性区的[局部小信号 SRH 复合寿命](../core/model.md#为什么要分别设置电子和空穴寿命)向相反方向变化。

| DEVSIM 2.10.0 仿真结果 | 电子 1 ms，空穴 7 ms | 电子 7 ms，空穴 1 ms |
| --- | ---: | ---: |
| 反偏 200 V，整片漏电流 (pA) | 17.7106 | 17.7139 |
| 0 V，p 型区，深度 25.03 µm，局部寿命 (ms) | 1.02 | 7.02 |
| 0 V，n 型区，深度 0.50 µm，局部寿命 (ms) | 7.00 | 1.00 |

在 `field/points.json` 中核对这两个点的 `values.irradiation_flux` 均为 0。各点目录的 `0.0V.parameters.json` 中，`regions` 下 `HPK-Si-PiN` 的 `T` 均为 300 K。

在每组的点目录中，读取 `iv.csv` 在 200 V 处的 `current_A`，取绝对值后乘以 $10^{12}$ 得到 pA。局部寿命来自同一目录下的 `0.0V.dd`。这个 Tecplot 文件按 `VARIABLES` 的顺序分块存储，每个节点变量有 `NODES` 个值。在 `x` 块中找到最接近表中深度的节点（单位为 cm，乘以 $10^4$ 换算为 µm），再从 `USRH:Electrons` 和 `USRH:Holes` 两个块中读取相同序号的偏导数（s⁻¹）。两者相加后取倒数，再乘以 1000 就得到毫秒数。

### 节点指纹复用、过期提示与下游联动

场节点的身份由它的输入指纹决定（详见[片与重跑](../lifecycle/slices.md)与[架构总纲](../architecture.md#节点)）：

- **输入指纹与只增不减**：`field` 节点的输入包括本环节用到的设置值（偏压、辐照注量、场模式、实验自带的场设置、UMFPACK 线性求解器开关、TCAD 导入文件的 SHA-256 及其坐标是否翻转与俘获率导入模式等）和器件组件文件里 `field` 用到的那一部分（含器件 `"field"` 段的求解器设置，以及求解期间经 `Reading` 读取的 `mesh` 段键（包括选定的一维步长）、器件属性、JSON 键与外部网格文件 SHA-256）；对 Gmsh 场节点，`inputs.mesh` 另记网格身份：来源与完整 `M`（外部文件只记来源），文件字节 SHA-256 `D` 只在 `inputs.read.files` 按逻辑名记一次，合起来是 `(generated, M, D)` 或 `(external, D)`；`field` 的指纹只由上述输入算出。`read` 里没有记 `"field"` 段的 DEVSIM 场节点不复用，器件的场另算一个节点；`read` 的属性里没有记 `mobility_model`（迁移率改由器件 `Material` 给出之前求出）或没有记 `bandgap_narrowing`（硅能带与禁带变窄更新之前求出）的场节点，硅器件没有记 `srh_lifetime`（硅寿命默认值还是 7 ms 时求出）的场节点，二维、三维带增益的器件没有记 `impact_generation`（雪崩产生率还用边上的场强和电流求出）的场节点，以及没有网格身份、或 `inputs.read.files` 未记本网格 `D` 的 Gmsh 场节点，同样不复用；这几条都不适用于 TCAD 导入的节点。偏压在指纹里，每个偏压是一个场节点：补算一个新偏压就多一个节点，已有偏压的节点和读它们的实验照常复用。对这些输入取指纹，指纹就是节点号。指纹相同就复用已有场节点，不论它是在哪个点、哪次运行里算出来的。节点只增不减：修改设置后算出新节点，旧节点保留；把设置改回去，工程内的 `field/points.json` 和 `field/points/<点名>` 重新指向原来的场节点。实验目录下的 `points/<点名>/field` 也指向这个场节点。器件含有 `defect` 块时，程序不会复用未记录该块的旧求解节点，即使两次注量都为零。
- **单节点加锁与 `.part` 后缀**：每个节点单独加锁。写到一半的场节点带 `.part` 后缀（每个写者一份 `<节点号>.<进程号>_<随机数>.part`，持锁的写者先删掉中断的写者留下的那些），写完才改成正式节点名，正式节点名下总是完整的结果；带 `.part` 后缀的节点不参与复用。正式节点名下的文件不重写：TCAD 导入的场只补它缺的权重场文件；其余子任务各写各的文件，写完才记进 `node.json` 的 `solved`：权重场在每个读出电极的 `weightingfield/<电极>/Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都写完之后才记，记了而缺文件的节点重求权重场，求解权重场用的网格文件 `<器件名>.dat` 写在 `weightingfield/` 下；`node.json` 每次整份替换。
- **视图与点名**：节点放在 `field/nodes/<节点号>/` 下，人看的是 `field/points/<点名>`，指向这个点现在的节点；`field/points.json` 记下每个点的偏压、辐照注量、场模式、禁带变窄覆盖（仅与器件文件不同时记录）、实验自带的场设置和节点号。硅器件的 DEVSIM 场还记录 `values.srh_lifetime`。器件文件或本次配置只要明确指定了任一种寿命（包括旧的 `parameter` 写法），点名就包含 `tau_n` 和 `tau_p`。两者都未指定时仍使用原点名。自定义步长表的点名有 `mesh_<M[:12]>_` 前缀，表中另记 `values.mesh_id`。其余部分把要写的键按键名的字母序写成 `<键>_<取值>`，用 `_` 连起来，取值的写法与长度上限同实验的点名：偏压和实验自带的场设置总是写；`bandgap_narrowing` 只在被覆盖为与器件文件不同时写（关闭记为 `null`）；辐照注量只在不取器件文件自带的值时写；场模式只在不是 `"full"` 时写。例如 `voltage_200`、`bandgap_narrowing_Slotboom_voltage_200`、`irradiation_flux_1e+15_voltage_200`。器件文件里场读到的内容变了，同一个点名解出新节点，视图改指新节点，旧节点留在 `nodes/` 下；改回去，视图又指回旧节点。`raser field`、实验补算场和实验复用已有场节点时都更新视图；复用时若另一个命令正在写 `field/points`，只打印一条提示。
- **跨布局共享截面复用**：当器件文件通过 `layout.sections.central` 声明了可复用的平移不变二维中央截面时，`stages/field` 在查找、指纹计算与求解前检查排间来源和继承许可，再经 `section_solve_device` 将其归约为规范化截面输入（统一截面区域名、采用截面深度 `depth_um` 与单位面外长度 `area_factor = 1.0 cm`，省略与该截面边界条件无关的器件名、排数和条长）。在相同几何、材料、温度、辐照、有效偏压与端口条件下，两种布局命中同一节点号，第二次请求不再触发 DEVSIM 求解（新求解次数为 `0`）；改变有效偏压或任一截面物理输入后，指纹变化并触发实际重算。当命令在显式 `RASER_PROJECT_PATH` 工程内运行时，共享截面节点存放在该工程的 `field/nodes/`；当未设 `RASER_PROJECT_PATH` 而分别运行 `raser field <器件>` 时，共享截面节点存放在 `work/<截面名>/field/nodes/`，各器件的 `field/points/<点名>` 软链接指向该共享节点。

同一进程内再次求解共享截面时，`_parts` 在每个待求解部分开始前清除 DEVSIM 的上一个网格，保留线性求解器设置。已有完整结果时直接读取原节点。
- **代码版本不一致只提示**：代码版本和运行状态另记在 `node.json` 里，指纹只取输入。当前代码版本和 `node.json` 记录的不一致时，只给一条提示，已有场节点照常复用。
- **下游环节联动**：下游环节把上游各节点的节点号纳入自己的输入指纹。当 `field` 节点因输入改变而切换为新节点号时，依赖它的 `current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 指纹随之改变并算出新节点；`deposit` 节点只取自己的输入，照常复用。

## 规则

### 内置常数

下表列出 `src/raser/stages/field.py`、`src/raser/core/field/` 与 `src/raser/lifecycle/workflow.py` 中与场环节相关的内置常数与写死阈值：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `HAS_DEVSIM` | `importlib.util.find_spec("devsim") is not None` | 无 | `core/field/solved.py`（`stages/field.py` 导入）；当前环境是否安装 `devsim` |
| 无辐照回退注量 | `0` | $\text{cm}^{-2}$ | `core/device/build_device.py`；器件 JSON 无 `"irradiation"` 段时的默认注量 |
| `per` 维度映射 | `{1: "cm^2", 2: "cm", 3: "device"}` | 无 | `stages/field.py` `_capacitance`；按 `my_d.dimension` 写入 `<voltage>V.cv.json` 的比电容归一化基准 |
| 缺省 `area_factor` | `1.0` | 1D $\text{cm}^2$，2D $\text{cm}$，3D 无量纲 | `stages/field.py` `_capacitance`；器件 JSON 未给出 `area_factor` 时的默认换算因子 |
| DEVSIM 保留参数 | `("direct_solver", "solver_callback")` | 无 | `stages/field.py` `_empty_devsim`；调用 `devsim.reset_devsim()` 前后保留的全局参数名 |
| `_STARTS` | `4` | 次 | `lifecycle/workflow.py` `_run_again`；集群作业完成后重新拉起等待命令的最大尝试次数 |
| `_PAUSE` | `30` | $\text{s}$ | `lifecycle/workflow.py` `_run_again`；集群重试拉起等待命令的间隔时间 |
| `_WAITING_DEPTH` | `8` | 层 | `lifecycle/workflow.py` `_start_again`；集群作业链式拉起等待命令的最大递归深度（`RASER_RESUBMIT_DEPTH`） |

### 入口路由与目标解析

执行 `raser field [路径] [选项...]` 时，按以下顺序路由：

1. **建立工程上下文**：`register` 在解析器中挂接运行入口。`cli/raser.py` 用本环节的 `project_of(target)` 推算目标所属的[器件场项目](#独立求解导入绘图与按实验补算)并进入 `project_root_context`（绑定 `RASER_PROJECT_PATH`；路径解析见[公共基础设施（`supports`）](../supports/README.md)，不给路径时取当前文件夹）。若带有 `--draw TARGET`，先拒绝不支持的求解/导入/集群与预览选项（包括 `-b/--batch`、`-t/--test`、`--dry-run`、非默认 `-mem`、`-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr/--irradiation_flux`、`--mode`、`-ext/--extract`、`-flip`、`--tcad-trapping`）及同时传入的 `<路径>`。已解场目录直接交给 `field_plots.redraw`，其余目标以绘图器件 `<器件>` 的`<器件场项目>`建立项目上下文，先校验网格是否由 RASER 构建，除 SDE 器件外调用 `ensure_gmsh_mesh()` 准备所需的 Gmsh 网格并将逻辑名→已解析路径的映射挂接到 `Detector`，再按覆尽网格、掺杂与已解析网格身份的输入指纹 `P` 通过 `lifecycle/nodes.py`（加锁 + `.part` + `node.json` 原子落盘与复用）交给 `core/field/mesh_draw.py` 搭网格并把 `mesh.png`、`mesh_doping.png`（一维只有 `mesh_doping.png`）保存到 `<器件场项目>/field/mesh_check/plots/` 后返回，不求解、不建场节点也不写点表。
2. **检测目标类型（`run(kwargs)`）**：目标写成路径（`supports.paths.is_path_input`）而不存在时，先抛出 `FileNotFoundError(f"{target}: no such file or directory")`。再检查目标路径下是否存在实验的 `config.json`：
   - **为假（器件名或器件路径）**：新运行先读取器件定义，若出现 `direct_edep` 键则交给 `signal_device` 校验；只写器件名时把 `FIRST_SETTINGS`（`{"field.mode": "full", "field.irradiation_flux": null}`）交给 `execute`，`config.json` 不存在时用这组设置。带 `-ext` 时先由 `tcad.bias_of` 定出这次的偏压（取偏压电极上的电压，偏压电极是 `config.json` 的 `field.device.bias.electrode`，没写时是器件文件的 `bias.electrode`），直接选项 `-bias`、`-irr`、`--mode` 作为这次的 `field.voltage`、`field.irradiation_flux`、`field.mode` 交给 `execute`（见[选项与配置键](#选项与配置键)）。然后定位第 1 步定下的 project 的 `field/`，按 `field` 段设置进入场节点求解。
   - **为真（已有实验文件夹）**：读取 `config.json`，保留文件读取和解析错误。
3. **拦截场文件夹自身**：目标是场文件夹时，先检查 `device` 是非空字符串，再提示 `raser field <器件>`；配置无有效器件时指出配置错误。
4. **为实验准备共享场**：先拒绝 `-ext`、`--tcad-trapping`、`-flip`，再拒绝 `-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr`、`--mode`；其余运行选项照常使用。已注册且有自有 `field.*` 设置的应用提示在目标目录运行应用命令，普通实验提示使用 `raser field <器件>`（TCAD 导入选项提示 `raser field <器件> -ext=<文件>`），未注册的工作流只列出被拒选项。然后加载对应实验类定义，进入该实验所属的工程根目录与组件上下文，调用 `make_shared`：
   - 先检查实验视图布局。普通文件或目录占用 `analysis`、隐藏指针不是软链接或 `points.json` 是目录时，程序在求解前报错。
   - 按实验 `config.json` 的分段设置展开目标扫描点，实验的 `config.json` **保持原样**。
   - 收集各扫描点所需的共享场需求。
   - 若 `kwargs["dry_run"]` 为真：逐点检查 `ready(options, files) is not None`，打印 `f"{root}: {piece.name} {state} for {options}"`（`state` 为 `"ready"`、`refused(options, files)` 给出的原因或 `"to be made"`）后返回。
   - 否则调用 `_make_shared` 补算全部未就绪的共享场节点。

### 节点指纹、加锁与进程启动

求解场节点时，按以下顺序核对输入、加锁并启动作业进程：

1. **提取求解开关的指纹项（`settings(kwargs)`）**：先校验 `--tcad-trapping`（未带 `-ext`/`--extract` 传入即抛出 `ValueError`）。令 `imported = None`；若打开了 TCAD 导入（`kwargs.get("input") is not None`），读取 `Path(kwargs["input"]).read_bytes()` 的完整 64 位小写十六进制 SHA-256 摘要赋给 `imported`。返回 `{"umf": bool(kwargs.get("umf")), "imported": imported}`；只要是 TCAD 导入就**始终**再加入 `"tcad_trapping": <模式>`（默认也是 `"tdr"`）与 `"flip": bool(kwargs.get("flip"))`：旧节点没有 `tcad_trapping`，默认模式的旧节点——里面可能把复合率当俘获率——不会因指纹相同被复用，`-flip` 与不翻转也不会共用节点。UMFPACK 与 TCAD 导入都未打开时为 `{"umf": False, "imported": None}`，非 TCAD 的 DEVSIM 场节点不受影响。
2. **核对节点指纹与复用**：将 `field` 环节用到的设置值（含偏压、辐照注量、场模式、实验自带场设置，以及 `settings` 返回的线性求解器/TCAD 开关）与 `field` 从器件副本读取的部分（含选定的一维步长、器件 `"field"` 段，以及 `Reading` 记录进 `"read"` 的器件属性、顶层与一级嵌套 JSON 键及外部网格文件 SHA-256 哈希）汇总取指纹作为 `<节点号>`。设置值里的偏压在 TCAD 导入时取 `tcad.bias_of` 从 TDR 文件读到的偏压电极电压，辐照注量取 `_flux_of_run` 的返回值：
   - 若对应场节点在 `./<器件>/field/nodes/<节点号>/` 下已存在且已完成求解，直接复用该节点；若当前代码版本与 `node.json` 记录不一致，打印一条提示，结果照常复用。
   - 若需要求解或补算子任务，对该节点单独加锁（写到一半的节点带 `.part` 后缀，写完才改为正式名字，`find` 跳过带 `.part` 后缀的目录），并在 `node.json` 中记录输入、代码版本与运行状态。已有正式名字的节点：持锁后先用 `find` 的同一项核对（`_not_reusable`）复核其 `node.json`：记有 `inputs` 对象，否则报错 `<节点> records no inputs: remove it and run again`；顶层 `stage` 为 `field`、`node` 为其目录名，否则报错 `<节点> is not recorded as the field node of its folder: remove it and run again`；状态为 `done`，否则报错 `<节点> is not done: remove it and run again`；`inputs.settings` 就是本次设置，否则报错 `<节点> was not asked with the settings of this solve: remove it and run again`；记录的网格身份（`inputs.mesh` 与 `inputs.read.files` 里的 `D`）就是本次网格，否则报错 `<节点> does not record the mesh it is solved for now: remove it and run again`；记录的完整 `fingerprint` 等于由其 `inputs` 重算的指纹且目录名为其前 12 位，否则报错 `<节点> does not have the fingerprint of the inputs it records: remove it and run again`。任一不符都不补算。补算与新建节点时，每次建网都经 [`Detector.file()`](../core/device.md#电容计算与辅助查询) 取网格，文件字节已不是本次的 `D` 时报错 `<文件>, made ready for <file> of <器件 JSON>, is no longer the file it was made ready as: nothing is read from it`，在求解与登记 `solved` 之前停下（这是交出私有副本路径前的复核，不能防止有权限的同用户进程在 DEVSIM 打开该路径的瞬间篡改私有临时副本）；TCAD 导入在 `_weighting_written(folder, device, asked["voltage"])` 为假时调用 `_complete_import`，由 `tcad.complete_weighting(kwargs["input"], my_d, folder, kwargs["bias"], kwargs["flip"], threads=kwargs.get("threads"))` 从同一文件补写所缺的权重场文件，打印 `f"{folder}: the weighting field of {kwargs['input']} at {bias} V"`，为真时打印 `f"{folder}: already solved"`；其余器件就地补算它缺的子任务。
3. **启动作业与构造子命令**
   - `job_runtime_command(kwargs)` 将显式指定的 `--threads <N>` 追加到 `job_command(kwargs)` 生成的参数之后。该选项只传给子作业，不参与共享场运行目录 `field/runs/shared_<编号>/` 的指纹计算。
   - 单个目标、未传 `jobs` 且非 `-b` 时，在当前进程通过 `_logged` 直接调用 `_run_job`；多目标或 `jobs=1`（仿真链 `start` 传入，确保 DEVSIM 只在独立子进程或集群作业里加载）且非 `-b` 时启动独立子进程；`-b` 时提交到集群。
   - 启动独立子进程或集群作业时，由 `job_command(kwargs)` 构造子命令参数，把本节点的 `-bias`、求解开关（`-iv`、`-cv`、`-wf`、`-umf`、`-flip`）与 TCAD 导入文件的绝对路径（`-ext`）传给子命令。

### Gmsh 网格准备、指纹与发布（`ensure_gmsh_mesh`）

参数化 Gmsh 网格的生命周期由单文件 `src/raser/stages/field.py` 中的 `ensure_gmsh_mesh()` 管理，按器件 JSON 中原有的 `mesh.gmsh_mesh.file` 键解析网格来源。仅当求解器实际需要 Gmsh 网格（二维非空 `mesh.gmsh_mesh` 或三维配置了 `mesh.gmsh_mesh`）时才准备网格；三维 `sde` 器件（其 `mesh.mesher` 为 `"sde"` 且无 `mesh.gmsh_mesh`）只走 `-ext=<TCAD_FILE>` 外部 TCAD 导入分支，跳过 `DevsimMesh`，不调用 `ensure_gmsh_mesh()`；未给 `-ext` 求解时 `ensure_gmsh_mesh()` 因没有 `mesh.gmsh_mesh` 给出空映射，随后在预读或 `DevsimMesh` 报错退出，`--draw` 不调用它，由 `mesh_draw` 报错退出；其余一维、内置二维网格、TCAD 导入、HEMT 与无需场实验同样不准备 Gmsh 网格，直接返回空映射，不建任何目录。

1. **来源解析顺序（命中即停）**：
   - ① `mesh.gmsh_mesh.file` 按原文带目录（绝对路径、含目录的相对路径，`./<file>` 也算）：按显式路径只读读取，不调用生成器；相对路径以器件定义文件（`raser field <路径>` 给出的那份 JSON，求解全程沿用）所在目录为基准，见 [`Detector.file()`](../core/device.md#电容计算与辅助查询)。文件缺失时直接抛出 `FileNotFoundError: Cannot find <resolved_path>, named by <definition_path>`，不退回生成也不查 `components/device/`；场节点记 `(external, D)`。
   - ② `<器件场项目>/components/device/<file>` 存在：直接只读使用该外部网格，不调用生成器，器件 JSON 不用修改；若 `<file>` 已注册，打印一行提示 `note: <文件> is the mesh of <器件>: no mesh is made from its geometry`；场节点记 `(external, D)`。命中的文件与①③④一样经已就绪映射交给 [`Detector.file()`](../core/device.md#电容计算与辅助查询)，因此内置器件不改 JSON 也读项目 `components/device/` 里的网格。
   - ③ `<file>` 已注册，即内置器件目录里有[同名的生成器脚本](../core/field.md#参数化-gmsh-网格生成与校验gmsh_mesh)（目前是 `3d_column_series.msh` 与 `3D-LGAD.msh`）：自动生成到 `<器件场项目>/field/mesh/<M[:12]>/<file>` 并写同目录 `node.json`，不查找包目录 `src/raser/components/device/`；场节点记 `(generated, M, D)`。生成前先核对器件的有效维度、`mesh_axes` 与 `mesh.plugin` 和生成器声明的一致（`3d_column_series.msh` 为 2 维、`("x", "y")`、`plugin` 为真；`3D-LGAD.msh` 为 3 维、`("z", "x", "y")`、`plugin` 为假），不一致抛出 `ValueError`，不生成；只读入口同样报错。
   - ④ `<file>` 为未注册的裸名（如 `SCIPP-DJ-LGAD-3x3-pixel.msh`）：走 [`Detector.file()`](../core/device.md#电容计算与辅助查询) 只读查找；找不到时抛出 `FileNotFoundError` 且报错只给出两条出路——把 `.msh` 放到 `<器件场项目>/components/device/`，或把 `mesh.gmsh_mesh.file` 改成显式路径，原文为 `Cannot find <resolved_path>, named by <definition_path>; put <file> in <器件场项目>/components/device, or give its path in mesh.gmsh_mesh.file`。
   - ①②④ 的外部网格在 `ensure_gmsh_mesh()` 里只读一次字节、由这份字节算出 `D`，写进本次运行独有的临时目录（标准库 `tempfile.TemporaryDirectory`，在 `TMPDIR` 下，不在项目里）；校验、`_read_of` 预读、求解（含已有节点的补算）与 `--draw` 都读这份私有副本，运行结束或出错时临时目录随之删除，不留共享缓存。`ensure_gmsh_mesh()` 是上下文管理器，映射只在 `with` 块内有效。求解中原文件被改写，场节点所读与所记仍是同一份字节；私有副本被改写时，下一次建网在 `Detector.file()` 处拒绝。只读入口（`ready()`、`find()`、`stamp()`、`outdated`）不写副本，直接对原文件算 `D`。
   - ①②④ 的外部网格（私有副本）在 `ensure_gmsh_mesh()` 里同样经 [`validate_msh`](../core/field.md#参数化-gmsh-网格生成与校验gmsh_mesh) 校验：不是 MSH 2.2、缺少 `mesh.gmsh_mesh` 声明的物理组或物理组维数不符时抛出 `ValueError` 退出；文件里不记坐标单位，是否为 cm 无从核对。
2. **偏压无关输入指纹 `M` 与缓存 `node.json`**：
   - `M = nodes.fingerprint(mesh_inputs)`，由规范 JSON 的 SHA-256 计算；指纹与缓存目录**只增不减**——改参数产生新 `M` 后只新建并发布对应目录，旧的 `field/mesh/<M[:12]>/` 目录保留在磁盘上、不自动清理。**不含** `voltage`、`irradiation_flux`、`mode`、`gmsh.__version__`、项目路径与整仓提交号；运行环境的 `gmsh` 版本与缓存中 `notes.gmsh_version` 不一致时，既不打印提示也不触发重算，已有网格照常复用。
   - 正式目录 `<器件场项目>/field/mesh/<M[:12]>/` 与 `field/nodes/`、`field/points/` 并列，内含 `<file>`、`plots/mesh.png`（与 `.pdf`，纯网格图，不含掺杂，严格 1:1 绑定 `<M[:12]>`）与 `node.json`。`node.json` 顶层含 `stage`（`"field"`）、`node`（`M[:12]`）、完整 64 位 `fingerprint`（`M`）、`code`、`inputs`、`state`（`"done"`）与 `notes`；它是网格的记录，与场节点 `field/nodes/<节点号>/node.json` 是两份文件，顶层 `code` 只是旁注、不进 `M`，进 `M` 的代码版本是 `inputs.code_hashes`。各嵌套键如下：
     - `inputs`（全部纳入 `M`）：`spec_version`（`int`）、`generator`（注册裸文件名 `str`）、`code_hashes`（`{"generator": "<sha256>", "validator": "<sha256>", ...}`，生成器声明了共用模块时另含对应键如 `"transfinite"`，来自 [`core/field/gmsh_mesh`](../core/field.md#参数化-gmsh-网格生成与校验gmsh_mesh)）、`dimension`（`int`）、`unit`（`"cm"`）、`axes`（`list[str]`）、`plugin`（`bool`）、`geometry`（生成器声明读取的几何键投影 `dict`）、`gmsh_mesh`（规范化的 `mesh.gmsh_mesh` 字典）。
     - `notes`（生成与校验后记录，不进 `M`）：`file`（裸文件名 `str`）、`sha256`（文件字节 64 位 SHA-256 `D`）、`bytes`（文件大小 `int`，单位字节）、`plot`（`"plots/mesh.png"`）、`gmsh_version`（实际 `gmsh.__version__` `str`）、`nodes`（节点数 `int`）、`elements`（单元数 `int`）、`physical_groups`（`{<gmsh_name>: {"dim": int, "elements": int}}`）、`elapsed_s`（生成与校验耗时 `float`，单位 $\text{s}$）。
3. **并发加锁与原子发布顺序**：
   - ① 只读查正式目录：目录不在即未命中；在则读其 `node.json`：`state == "done"`、完整 64 位 `M` 相符且 `<file>` 实际字节摘要等于 `notes.sha256`（`D`）即命中复用；前 12 位短名相同而完整 `M` 不同或目录残缺、摘要不符时报错退出，不覆盖；忽略所有 `.part` 目录。
   - ② 未命中时调用 `nodes.lock(mesh_dir, wait=True)` 阻塞等待（锁文件 `.<M[:12]>.lock` 在正式目录之外），拿到锁后先重查一次正式目录。若文件系统不支持 `flock`（`nodes.lock` 打印警告并返回 `None`），并发进程继续走下述生成与发布流程。
   - ③ 仍缺失时调用 `nodes.start(mesh_dir, "field", mesh_inputs, noted)`（不传 `held`），在 `field/mesh/` 下建进程独有的 `<M[:12]>.<pid>_<随机值>.part/`，调用 `core/field/gmsh_mesh.generate_mesh` 生成 `<file>` 并完成有限坐标、非空非退化单元与物理组校验，再调用 `core/field/mesh_draw.draw_msh` 在该 `.part/plots/` 中写出不含掺杂的纯网格图 `mesh.png`（与 `.pdf`），计算 `D`。
   - ④ 调用 `nodes.finish(part, state="done", notes=...)`，写完 `node.json` 后经 `os.rename` 原子改名发布。无锁竞争下并发进程可能各自剖分一次且各自 `.msh` 的字节不必完全一致；无论是否持锁，只要竞争落败（`EEXIST`/`ENOTEMPTY`），仅先改名成功的那一份成为正式目录，落败者核对正式目录完整指纹一致后删掉自己的 `.part` 目录（不一致则报错）。
   - ⑤ 发布或竞争后，所有进程（含胜出者与落败者）统一重读正式目录的 `node.json`，复核完整 `M`、`state == "done"` 与正式目录 `<file>` 的实际摘要等于该正式 `notes.sha256`（`D`），核验通过后释放锁句柄，并统一使用正式目录中的 `<file>` 与 `D`。生成或校验失败不发布。任何文件系统上都只发布一份，“只剖分一次”仅在 `flock` 有效时承诺。
4. **调用时机、只读边界与映射传递**：
   - `--dry-run`、`-b -t`、`-b` 提交端主进程，以及 `ready()`、`find()`、`stamp()`、`snapshot()`、`folder_of()` 均只读计算 `M`（或外部 `D`）并核对已发布的正式 `node.json`，**不调用 `ensure_gmsh_mesh()`、不调 Gmsh、不建 `field/mesh/` 目录也不加锁**；已注册网格未发布即该场未就绪，`-b` 提交端照常为每个未就绪偏压提交 1 个场作业。
   - 只有在**实际执行场求解**的作业进入 `solve()` 时（含独立 `raser field`、本地子进程及 `-b` 提交到集群运行的各偏压场作业），在校验模式与器件输入之后、启动 `_read_of` 子进程之前，才调用 `ensure_gmsh_mesh()`；`raser field --draw <器件>` 也在调用 `mesh_draw` 之前调用同一个 `ensure_gmsh_mesh()`（`mesh.mesher` 为 `"sde"` 的器件不调用，由 `mesh_draw` 报错），生成网格两者共用同一个 `<器件场项目>/field/mesh/<M[:12]>/` 缓存目录，外部网格各读本次运行自己的私有副本；`--draw` 只按器件 JSON 的绝对路径构造一次 `Detector`，把 `ensure_gmsh_mesh()` 给出的映射挂到它上面交给 `mesh_draw`，所画网格就是校验过的那一份；求解与 `--draw` 拿到的映射缺少器件 `mesh.gmsh_mesh.file` 那个名字时报错 `the Gmsh mesh <名字> of <器件 JSON> was not made ready for this run: nothing is read`，不退回器件 JSON 旁的文件。`-b` 冷启动时，各偏压场作业在计算节点上同时进入 `ensure_gmsh_mesh()`，第一个获锁的作业剖分 1 次并发布，其余作业在阻塞锁上等待该次剖分完成后复用。`ensure_gmsh_mesh()` 返回的可 JSON 序列化「逻辑名→已解析路径（及摘要）」映射传入 `_read_of` 子进程与场求解进程，挂接到 `Detector`，贯穿 `Reading.file`、`changed`、`DevsimMesh` 与 `mesh_draw`。

### 作业求解调度

场求解作业进入 `solve(kwargs)` 后按以下严格顺序执行（非 TCAD 求解在 `find` 与 `_read_of` 之后、正式写盘前取得该场节点锁）：

1. **校验 `field.mode`**：
   - 若 `kwargs["mode"] == "fast"` 且 `not HAS_DEVSIM`，打印 `f"devsim is not installed: the field of {kwargs['det_name']} is found in the fast mode, not the full one"`。
   - 若 `kwargs["mode"] != "full"`，抛出 `NotImplementedError(f"the {kwargs['mode']} mode of a field is not there yet: only field.mode 'full' is")`。
2. **外部 TCAD 导入分支**：若 `kwargs["input"] is not None`，调用 `_import(kwargs)`：
   - 构造 `my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])`；
   - 调用 `bias = tcad.import_field(kwargs["input"], my_d, kwargs["_run_path"], kwargs["bias"], kwargs["flip"], trapping=_tcad_trapping(kwargs), threads=kwargs.get("threads"))` 导入体区场（默认 `tdr` 仅读取成对且单位为 `s^-1`/`1/s` 的自定义 `TrappingRate_n`/`TrappingRate_p`，缺失时记无俘获率而不静默兜底；显式指定 `--tcad-trapping lifetime` 时按 `1 / eLifetime`、`1 / hLifetime` 计算单有效寿命近似）、生成导电区、求解各读出电极权重场并更新节点记录中的 `axes`、`read`、`trapping` 与 `solved`；
   - 打印 `f"{kwargs['_run_path']}: the field of {kwargs['input']} at {bias} V"` 并直接返回（跳过 `_solved` 检查与 UMFPACK 加载）。
3. **准备 Gmsh 网格、切换线性求解器并解析偏压、求解器配置**：
   - 对实际执行求解的非 TCAD 场作业，在 `solve` 里统一使用 `_solve_device(device, asked)`（与 `find`、`outdated` 一致）于 `find` 与 `_read_of` 子进程之前调用 `ensure_gmsh_mesh()` 准备 Gmsh 网格（`-b` 冷启动时各偏压场作业在此阻塞等待 1 次剖分完成，提交端自身不调用），并将可 JSON 序列化的逻辑名→已解析路径（及摘要）映射传入 `_read_of` 与后续求解；场节点 `inputs.mesh` 只记来源与 `M`，既不记路径也不记 `D`（`D` 由 `Reading` 记在 `inputs.read.files`）；若 `find` 未命中，再在 `_read_of` 返回后持场节点锁新建场节点。
   - 若 `kwargs["umf"]` 为真，导入 `devsim.umfpack.umfshim` 将本进程 DEVSIM 线性求解器设为 UMFPACK。
   - `_bias(kwargs)`：若 `kwargs["bias"] is not None`，取 `float(kwargs["bias"])`（$\text{V}$）；否则取 `signal_device(kwargs["_files"]["device"], kwargs["det_name"]).voltage`（$\text{V}$）。
   - `_solver(kwargs)` 将加载后的 `field.solver` 逐层合并到 `SOLVER` 的独立副本。新旧运行的 `field` 设置也在按相同规则加载后比较。
4. **规划子任务并跳过已完成项**：
   - 按顺序生成 `named`：`kwargs["iv"]` 为真加 `"iv"`、`kwargs["cv"] is not None` 加 `"cv"`、`kwargs["wf"]` 为真加 `"wf"`。
   - 令 `cv_at = _bias(kwargs)`（当 `kwargs["cv"] is True`）或 `kwargs["cv"]`（$\text{V}$）。
   - 调用 `_solved(kwargs, asset, at)` 读取当前场节点记录中的 `"solved"`，判断：
     - `have["iv"]`：`_bias(kwargs) in solved.get("potential", [])`，或 `_stopped` 给出原因（节点记有 `stopped`，升压因电流上限停在目标偏压之前）；
     - `have["cv"] = cv_at in solved.get("capacitance", [])`；
     - `have["wf"] = _bias(kwargs) in solved.get("weighting", [])`，且 `_weighting_written` 为真：每个读出电极的 `Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都在。
   - 令 `left = [part for part in (named or ["iv", "cv", "wf"]) if not have[part]]`。若 `left` 为空，打印 `f"{kwargs['_run_path']}: already solved"` 并返回。
5. **逐项求解并清空 DEVSIM 状态**：遍历 `done, part in enumerate(left)`：
   - 升压因电流上限停下时，跳过没有到达的偏压处的 `"cv"` 和 `"wf"`；`solve` 在节点写完、视图更新后打印原因，命令指定了这两项之一时改为抛出 `RuntimeError`。
   - 若 `done > 0`（或共用中心截面），先调用 `_empty_devsim()`：从 `devsim.get_parameter_list()` 读取存在的 `"direct_solver"` 与 `"solver_callback"`，调用 `devsim.reset_devsim()`，再把这两个参数写回 DEVSIM；每个实际运行的 `_capacitance` 与 `_ramp_or_weighting` 子任务也会在 `finally` 中（`devsim` 已加载时）调用 `_empty_devsim()`，使 `solve` 正常返回或中途抛出后 DEVSIM 中均无残留器件与网格。
   - 若 `part == "cv"`，调用 `_capacitance(kwargs)`：
     1. 令 `my_d = signal_device(kwargs["_files"]["device"], kwargs["det_name"])`、`voltage = _bias(kwargs)`（`kwargs["cv"] is True`）或 `float(kwargs["cv"])`（$\text{V}$）、`folder = Path(kwargs["_run_path"])`；
     2. 调用 `value, frequency = saved_point.capacitance(my_d, folder, voltage, _solver(kwargs), threads=kwargs.get("threads"))` 加载 `folder / bias_file_name(voltage, ".devsim")`（零偏含 $-0.0$ 为 `0.0V.devsim`；缺失时抛出 `FileNotFoundError`）；
     3. 构造 `point = {"voltage_V": voltage, "specific_capacitance_pF": value, "per": {1: "cm^2", 2: "cm", 3: "device"}[my_d.dimension], "area_factor": float(my_d.device_dict.get("area_factor", 1.0)), "frequency_Hz": frequency}`；
     4. 将 `point` 写入 `folder / bias_file_name(voltage, ".cv.json")`，调用 `save_solved(str(folder), "capacitance", voltage)` 更新节点记录，并打印 `point`。
   - 若 `part` 为 `"iv"` 或 `"wf"`，调用 `_ramp_or_weighting(kwargs, cv=not named, wf=(part == "wf"))`，将 `target=kwargs["det_name"]`、`bias=_bias(kwargs)`、`cv`、`wf`、`solver=_solver(kwargs)`、`_field_directory=kwargs["_run_path"]` 合并后传给 `solver_section.main`。
6. **原子落盘与集群唤醒**：`solve` 返回后，将写到一半带 `.part` 后缀的节点完成落盘并更新运行状态。若处于集群作业环境（`RASER_CLUSTER_JOB` 非空），`_start_again` 读取等待该场的下游命令列表：对每条等待记录，若 `RASER_RESUBMIT_DEPTH < _WAITING_DEPTH`（`8`），以深度 `+1` 重试最多 `_STARTS`（`4`）次、每次间隔 `_PAUSE`（`30` $\text{s}$）在 `entry["cwd"]` 下重新执行 `raser <command>`；拉起成功后将该条目从等待列表中移除。

### 仿真链共享场检查、补算与交付

八环节仿真链及多器件实验通过 `chain.py` 与 `stages/field` 按以下步骤与共享场节点交互：

1. **实验类组装与器件视图切换（`_of`）**：
   - 实验类声明其包含的环节、器件、各器件角色（如被测器件、参考器件），不写设置的取值。链上 `current` 读取 `deposit` 和 `field` 节点，`readout` 读取 `current` 和 `field` 节点，其后依次衔接 `digitizer`、`trigger`、`reconstruction`、`analysis`。多器件实验通过 `_of(kwargs, device)` 将配置与组件视图切换到对应器件。
2. **确定运行辐照注量（`_flux_of_run(my_d, options)`）**：若 `field` 段配置给出了辐照注量，返回 `float(...)`（$\text{cm}^{-2}$）；否则返回 `float(my_d.irradiation_flux)`（无 `defect` 块时为 `0.0` $\text{cm}^{-2}$）。注量为负数、`inf` 或 `nan` 时抛出 `ValueError("field.irradiation_flux must be finite and nonnegative")`；注量不为 `0` 而 `my_d.irradiation_model is None` 时抛出 `ValueError(f"{my_d.det_name} has no irradiation_model: its field cannot be solved at the irradiation flux {flux:g}")`。
3. **检查共享场节点就绪（`ready(options, files)`）**：
   - 取 `device = files["device"]`，调用 `asked = _settings(options, device)` 得到该点的设置值：偏压、`_flux_of_run` 给出的辐照注量、`field.mode`、线性求解器开关与 TCAD 导入文件。
   - 调用 `find(asked, device, device_name=device_file_of_run())` 在 `./<器件>/field/nodes/` 下找（器件 JSON 按相对路径点名的网格在本次运行的器件 JSON 旁边找，见 [`device_file_of_run()`](../lifecycle/experiments.md)；`outdated` 同样）设置值相同、已写完、记录的完整指纹等于由其 `inputs` 重算的指纹且目录名为其前 12 位、网格身份与当前只读解析结果（`(generated, M, D)` 或 `(external, D)`，且没有网格身份的旧 Gmsh 场节点不复用）一致、`read` 与器件一致（`changed(read, my_d)` 逐项比对 `"attributes"`、`"keys"` 与网格文件 `"files"` 的 SHA-256 哈希）的节点，再核对 `solved.potential` 含该偏压；实验要权重场时（只取场的实验不要），还核对 `solved.weighting` 含该偏压，且每个读出电极的 `weightingfield/<电极>/Potential_<V>V.pkl` 与 `Capacitance_<V>V.json` 都在；找不到节点、内置已注册网格尚未发布或有一项不满足时返回 `None`（只读，见上文[第 4 步](#gmsh-网格准备指纹与发布ensure_gmsh_mesh)），就绪时返回场节点目录 `folder`。
4. **去重补算与等待（`_make_shared` 与 `start`）**：
   - 主命令遍历每个待运行扫描点所需的共享场，按器件与 `field` 段设置去重；当某组需求未在本次命令中启动且 `ready(options, files) is None` 时，调用 `start(kwargs, options, files)`：
     1. 组装 `raser field <device> -bias <偏压> --mode <模式>` 命令参数（`<device>` 是器件名；按名字找到的器件 JSON 不是本次运行的那份（[`device_file_of_run()`](../lifecycle/experiments.md)）时改给那份 JSON 的绝对路径，场在它旁边找网格），只求场的实验加上 `-iv`，显式指定线程数时加上 `--threads <N>`；把扫描点解析后的整份器件文件放进内部 `overlay` 的 `"files"` 交给子作业（`overlay["set"]["field.irradiation_flux"]` 是这个点的辐照注量，与器件文件里的值相同时为 `null`；实验自带的场设置合成一个对象，记在 `overlay["set"]["field.own"]`），不写回实验配置；子作业（`execute(..., register=False)`）不读场自己的 `config.json`，只有一个点，文件夹是 `field/runs/shared_<编号>/`，`<编号>` 是这个点的设置、器件文件与 `job_command` 选项的指纹（计算方法与节点号相同，不含 `--threads`）：输入相同的补算用同一个文件夹，输入不同的各有各的 `run.json`。场的 `config.json` 不存在时，子作业写出第一次 `raser field <器件>` 写的那份（`FIRST_SETTINGS`），供 `raser status` 读；已有的（含空的 `{}`、断开的软链接和旧格式）不读也不改。
     2. 写入 `batch=kwargs["batch"]`、`mem=kwargs["mem"]`、`jobs=1`（确保在独立子进程或集群作业中执行，DEVSIM 只在那里加载）、`_argv`（辐照注量不同于器件文件或有实验自带的场设置时为 `None`，否则为命令词）、`_first_settings=FIRST_SETTINGS`、`_entry_command_prefix=("field",)`、`overlay=overlay`、`_waiting=kwargs.get("_waiting")`（仅 `-b` 时非空）。
     3. 打印 `"solving the field first: " + " ".join(["raser", *words])`（辐照注量不同于器件文件时的 `field.irradiation_flux=<值>` 和实验自带的场设置在末尾括号中列出），启动场求解。
   - 调用 `start` 之前和它返回之后，`_make_shared` 各问一次 `refused(options, files)`：这个点的场节点因电流上限停在目标偏压之前时，它返回原因，否则返回 `None`。有原因就打印 `f"{piece.name}: {why}"`，不求解，主命令把用这个场的点记为失败，其余点照常运行；只打印、不记失败的两种命令见[扫描点调度与作业启动](../lifecycle/jobs.md#扫描点调度与作业启动)第 1 条。
   - 若 `start` 因另一进程持有节点锁而抛出 `Running`，`_make_shared` 打印 `f"{piece.name}: {running}"` 并跳过；随后主命令检测到 `ready` 为 `None`，将对应下游作业移入等待并打印等待提示。
   - 若非 `-b` 且非 `--dry-run`，`start` 返回后再次检查 `ready(options, files)`；仍为 `None` 时抛出 `RuntimeError(f"{piece.name} was made in this process and is still not ready for a point of {root}: waiting would not help")`。
5. **参数表记录、视图链接与作业内校验（`chain._field`）**：
   - 共享场节点就绪后，主命令将该场节点的 `<节点号>` 写入这次运行的参数表，将这一代视图里的 `<点名>/field` 软链接指向该场节点，并将该 `<节点号>` 作为上游节点号传给 `current` 与 `readout` 计算各自的节点指纹。
   - 作业执行 `field` 校验时，`_field(kwargs, device)` 先经 `_of(kwargs, device)` 切换到对应器件视图，再调用 `ready(kwargs, kwargs["_files"])`；返回 `None` 时抛出 `FileNotFoundError(f"no field of {kwargs['det_name']} ready for this run: solve it with `raser field {kwargs['det_name']}`")`。
   - `current` 与 `readout` 作业找它们读的场时（`folder_of(kwargs)`），场模式取 `field.mode`：这两个环节看到的裸名 `mode` 是 `trigger.mode`；在作业内由仿真链传下运行记录记下的上游场节点号时，还会核对就绪场节点号与之完全一致，未记下场节点或节点号不符时抛出 `FileNotFoundError` 拒绝读取。

## 软件实现

### 源文件分工

- `src/raser/stages/field.py`：实现 `raser field`（`fld`）命令注册与入口路由（`register`、`run`，`--draw` 校验选项后将已解场交给 `field_plots.redraw`，对器件则在非 SDE 绘图器件上下文下调用 `ensure_gmsh_mesh()` 后委托 `core/field/mesh_draw.py` 画图）、Gmsh 网格解析、指纹与缓存发布（`ensure_gmsh_mesh`）、场求解调度（`solve`、`settings`、`job_command`、`job_runtime_command`）、TCAD 命令行互斥校验（`_tcad_trapping` 保留 `--tcad-trapping` 与 `-ext/--extract` 联用检查并委托 `core/field/solved.py` 校验模式值）、求解辅助与单点电容写出（`_solver`、`_bias`、`_solved`、`_ramp_or_weighting`、`_capacitance`、`_import`、`_empty_devsim`），以及面向仿真链的共享场就绪检查与补算接口（`_flux_of_run`、`ready`、`start`）。命令从 `stages/stage_commands.py` 的共用参数表读取 `field --draw` 禁用的运行选项。
- `src/raser/stages/chain.py`：组装仿真链中 `field` 与下游 `current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 的衔接，提供单/多器件视图切换 `_of`、场就绪校验函数 `_field`，以及只跑场的应用的片 `field_only`。
- `src/raser/lifecycle/`（`nodes.py`、`workflow.py`、`slices.py`）：管理分段 `config.json` 读取、参数表节点与一代视图 `.views/<代>/[points/<点名>/]<环节>/[<作业号>/]` 的建立与发布、节点指纹计算与 `node.json` 读写、节点加锁与 `.part` 原子落盘（包括网格缓存复用的 `nodes.lock(..., wait=True)`、`nodes.start`、`nodes.finish`）、共享场预检与去重补算（`make_shared`、`_make_shared`），以及本地进程封装与集群唤醒等待命令（`_start`、`_run_job`、`_start_again`）。
- `src/raser/core/field/`（`gmsh_mesh/`、`solved.py`、`reading.py`、`solver_section.py`、`saved_point.py`、`tcad.py`、`save_milestone.py`、`circuit_parameters.py`、`device_circuit.py`、`mesh_draw.py`）：被本环节及下游电路调用的底层模块，分别提供参数化 Gmsh 网格生成与发布前校验（`gmsh_mesh/`）、`HAS_DEVSIM`、TCAD 俘获模式校验与场节点记录/电容/未耗尽层读取（`solved.py`）、器件读取追踪比对（`Reading`、`changed`）、默认求解器配置与 DEVSIM 入口（`SOLVER`、`main`）、单点电容求解（`capacitance`）、Sentaurus TDR 导入（`import_field`）、求解状态更新（`save_solved`）、器件参数等效电路构造，以及 `raser field --draw` 所需的无求解网格提取与净掺杂绘图（`mesh_draw.py`）。
- `src/raser/core/field/field_plots.py` 从已保存的场数据生成单偏压图和多偏压对比图，并在重画时检查输入、调度各类绘图和更新目标目录。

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

### 一维网格步长

独立命令 `raser field <器件>` 读取 `field/config.json`，使用公共 `Chain` 的单器件实验（如 `signal`）读取自己的 `config.json`。在 `field` 段中设置 `"mesh": "fine"` 时，程序按组件搜索顺序查找 `components/mesh/fine.json`，项目内的文件优先。绝对路径直接使用，显式相对路径（如 `../components/mesh/fine.json`）从这份配置所在目录解析。实验补算场时直接传递已选步长的器件副本，不会改写已有的独立场配置。

例如，`NJU-PiN` 各行步长减半后的 `fine.json` 如下。

```json
{"ps": {"top": 5e-5, "jun_up": 5e-6, "mid": 5e-6, "jun_down": 5e-6, "bot_bulk": 5e-5, "bot": 5e-5}}
```

文件顶层只能有 `ps`，其中的键要与器件 `mesh.1D_mesh.mesh_line` 的 `tag` 一一对应，每个步长都是有限正数（cm）。缺少或多出标签、附带几何键或使用其他格式都会引发 `ValueError`。非空选择只适用于一维 DEVSIM 网格。二维、三维、Gmsh、SDE、TCAD 导入或 `direct_edep` 器件会明确报错。

单点省略 `field.mesh` 与显式写 `null` 都使用内置网格，场、沉积和所有下游环节的节点号及种子完全相同。场本身没有随机种子。选择自定义步长表时，`M = nodes.fingerprint({"ps": ...})` 是该表规范 JSON 的 SHA-256。相同偏压下，`field/points/` 和 `field/points.json` 都使用 `voltage_<V>` 和 `mesh_<M[:12]>_voltage_<V>` 区分内置网格与自定义网格。相同步长表共用同一个前缀。

单点把 `"coarse"` 改成内容相同的 `"alias"` 或 `"../components/mesh/coarse.json"` 时，物理场和沉积节点保持不变。`current` 的 `inputs.settings` 保留 `field.mesh` 引用原串，因此节点号不同，单点种子相同。写成 `"mesh": [null, "fine"]` 即可并列扫描。沉积不读取该轴，`current` 和后续随机环节按实际轴值（`null` 或引用字符串）派生种子。

### 选项与配置键

命令是 `raser field [路径]`：不给路径就是当前文件夹，给了就是相对或绝对路径，可为器件名、器件 project 路径或含 `config.json` 的实验文件夹路径；传入场文件夹本身会中止。`raser field --draw <器件>` 不求解，不读实验设置：先拒绝与它冲突的选项，再按 `<器件>` 确定 `<器件场项目>`（不读当前场文件夹的 `config.json`），器件按名字只取项目自己的 `device.json` 或组件库里的同名器件，不按该项目实验的 `config.json` 去找改名前的器件（`device_file(<器件>, experiments=False)`），找到后只用它的绝对路径（`./<无后缀文件>` 不会退成器件名再查一次），先校验网格是否由 RASER 构建，除 SDE 器件外在该上下文中先调用 [`ensure_gmsh_mesh()`](#gmsh-网格准备指纹与发布ensure_gmsh_mesh) 准备所需的 Gmsh 网格，再按覆尽网格、掺杂与网格身份的输入指纹 `P` 通过 `lifecycle/nodes.py`（加锁 + `.part` 原子落盘 + `node.json`，输入相同时复用、任一网格或掺杂输入变化时写出新节点不覆盖旧图）把网格图与节点掺杂图（一维只有后者）存进 `<器件场项目>/field/mesh_check/plots/`（不再写出裸 `./<器件>/plots/`；指定外部器件文件如 `./supplier/device.json` 时，Gmsh 网格资产 `field/mesh/<M[:12]>/` 与 `field/mesh_check/plots/` 统一位于同一 `<器件场项目>`。求解结果图另存于场节点的 `plots/`。按名称绘图时，`./<器件>/` 不存在而名字是内置模板时，先把模板复制成 `./<器件>/`，同上文“器件或工程路径”；`field/mesh_check` 或其中要写的某张图的真实路径落在内置模板里时，写之前报错退出，不往模板里写）：`mesh.png` 是网格的形状（一维横轴是各节点的深度、纵轴是该节点到下一节点的距离，两轴都线性，二维画三角形网格，三维画器件表面的三角形面片），`mesh_doping.png` 是各网格节点上的净掺杂 $N_D-N_A$，按浓度着色：二维器件在网格的三角形上、三维器件优先在离 $y$ 范围中点最近且无跨层四面体的共面节点层四面体面上（否则对跨越切面的四面体在切面处精确求交并去重共面三角形），按节点值线性插值，铺到在横向、深度上都比最小的三角形更细的规则网格上画出，所需像素超过 $5\times10^7$ 时报错退出，写出所需行列数、最窄三角形的横向跨度和最扁三角形的深度跨度；三维图内写出切面的 $y$，仅在切面无非退化二维截面时报错退出。二维纵深网格与三维切面都是横轴器件横向坐标 $x$、纵轴深度（0 在上向下增大）；二维横向网格（`mesh.plugin` 为真，如柱电极单元）按物理坐标画 $x$-$y$ 平面（横轴 $x$、纵轴 $y$，0 在下向上增大）。含多个半导体区域的器件会读取全部含 `NetDoping` 模型的区域、跳过无掺杂空气区，并逐区插值合成到同一张掺杂图上；任一节点的 `NetDoping` 为非有限值（NaN 或 Inf）时报错退出。器件文件 `mesh` 段写 `"mesher": "sde"` 的器件，网格来自 Sentaurus 的 TDR 文件，RASER 不自己搭网格，命令报错退出：`<器件>: its mesh is "mesher": "sde", read from a Sentaurus TDR file; RASER builds no mesh of it to draw`。`mesh` 段只有 `tcad_mesh` 或 `plugin`、没有 RASER 自己搭的网格（二维要 `gmsh_mesh` 或 `2D_mesh`，三维要 `gmsh_mesh`）的器件同样报错退出：`<器件>: its mesh is "<键>", which RASER does not build; RASER draws no mesh of this kind`。独立运行使用直接命令行选项 `-bias`、`-irr`、`--mode`、`-iv`、`-cv`、`-wf`、`-umf`、`-ext`、`-flip`；公共运行与集群选项 `-b`/`--batch`、`-t`、`-mem`、`--dry-run` 见[命令行接口（`raser`）](../cli.md)与[实验、扫描点与种子](../lifecycle/experiments.md)；其中 `-b`/`--batch`、`-t`/`--test`、`--dry-run`、非默认 `-mem` 以及独立场求解/导入选项（`-iv`、`-cv`、`-wf`、`-umf`、`-bias`、`-irr`/`--irradiation_flux`、`--mode`、`-ext`/`--extract`、`-flip`、`--tcad-trapping`）以及内部作业选项（`--generation`、`--run-id`、`--job-dir`、`--job-index`）与 `--draw` 联用时报错退出。

`raser field` 对器件和实验目录都接受 `--threads <N>`，与 `--draw` 同用时报错。`N` 必须是正整数。求解器直接使用指定数量的 DEVSIM 装配线程，可以超过 4。该设置同样适用于 `-cv` 恢复存点、HEMT 求场、TCAD 导入和计算缺少的权重场。省略该选项时，程序按照 CPU 亲和性和批作业核数中较小的值分配线程。本地进程池并行求场时，各作业均分可用核数，向下取整后限制在 1 到 4 之间。现有命令行按顺序求场，详见[装配线程的计算方法](../core/field.md)。

实验目录和集群提交入口把显式指定的线程数传给求场作业。`--threads` 不写入 `config.json`、`run.json`、场节点的 `node.json` 或存点的 `*.parameters.json`，也不参与 `field/runs/shared_<编号>/` 的指纹计算。只改变线程数时，程序复用相同的场节点和共享场运行目录，仍在排队或运行的作业不会重复提交。

实验中的 `field` 段设置取自实验 `config.json`（单值是固定取值，列表是扫描取值；普通命令只读不写回）；独立求解 `raser field <器件>` 读取 `field/config.json`，直接命令行选项可以覆盖相应设置。代码不留默认值（只写器件名第一次求场时写出的 `field/config.json` 例外，见上文“器件或工程路径”）：表里“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `200.0`（写 `null` 时取器件文件里的偏压 `bias.voltage`） | $\text{V}$ | 目标偏置电压（`float`）；缺场时链命令以 `-bias <值> --mode <模式>` 调用 `raser field`；TCAD 导入时核对 TDR 电极电压，或在 TDR 无电极电压时指定偏压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 辐照注量（`float`，$1\ \text{MeV}$ 中子等效注量）；不为 `0` 时器件文件要有 `defect` 块 |
| `field.device.srh_lifetime.tau_n`、`field.device.srh_lifetime.tau_p` | 省略 | s | 硅的电子、空穴 SRH 寿命。各自接受有限正数或有限正数列表。 |
| `field.mesh` | 省略 | 步长用 cm | 可选的一维步长表名称或路径。省略或写 `null` 时使用器件内置网格。 |
| `field.mode` | `"full"` | 无 | 场获取模式，可选 `"full"`、`"semi_fast"`、`"fast"`；当前只实现 `"full"` |

独立求解 `raser field <器件>` 时，`-bias`、`-irr`、`--mode` 依次作为这次的 `field.voltage`、`field.irradiation_flux`、`field.mode`，在展开扫描点之前盖过 `config.json` 里该键的单值或扫描（只用于这次，不写回）：`field.voltage` 写成 `[100, 200]` 而命令给 `-bias 150` 时只规划 `150 V` 一个点。`field.voltage` 就是器件文件里的偏压 `bias.voltage`；`config.json` 另用 `field.device.bias.voltage` 给出不同的值时，规划期报错，指出两者都是器件偏压、只能给一次。`field.mode` 没有值（省略或 `null`，且没给 `--mode`）时，规划期（含 `--dry-run`）报 `config.json has no field.mode`。带 `-ext` 导入 TCAD 文件时，一个文件只有一个偏压：先用 `tcad.bias_of` 定出它（TDR 记有电极电压就取偏压电极上的，偏压电极是 `field.device.bias.electrode`，没写时是器件文件的 `bias.electrode`；给了不同的 `-bias` 报错；没记时须给 `-bias`），这个偏压作为这次的 `field.voltage`，`config.json` 里的偏压扫描不展开。

独立场目录的 `field/config.json` 和实验一样按八段写；它的 `field` 段除 `voltage`、`irradiation_flux`、`mode` 和可选的 `mesh` 外还接受可选键 `bandgap_narrowing`，只有独立的 `field` 接受（其他实验的 `field` 段写它时读配置即报错），覆盖器件文件的硅禁带变窄模型（省略时沿用器件文件；设为 `"Slotboom"` 或 `null` 时覆盖器件文件，覆盖后的值进入器件 `Reading` 指纹：与器件解析值不同则生成新节点，相同则复用已有节点；校验规则同 [../core/device.md](../core/device.md)）。实验自带的场设置（如 `raser hemt` 的 `drain_bias`）只由补算交给子作业，不是 `field/config.json` 的键，`field` 段写 `own` 时读配置即报错。示例：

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

（若需对比开启与关闭，可在 `field` 段写 `"bandgap_narrowing": ["Slotboom", null]`；覆盖值偏离器件文件默认解析值时，视图点名会在网格前缀之后（无前缀时在最前）附加 `bandgap_narrowing_<值>_` 并在 `field/points.json` 中记录对应键值，避免两个扫描点互相覆盖。下游实验链自动触发 `raser field` 求共享场时，把实验端解析出的整份器件文件交给子作业，子作业不读独立 `field/config.json` 的设置，禁带变窄取这份器件文件的。）

`field` 段还有这几类设置，各自做的事如下：

- **网格**：`field.mesh` 只改变一维求解使用的步长。器件的坐标、区域、接触和面积保持不变。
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

以下共享场节点文件位于 `<场节点目录>`（即 `./<器件>/field/nodes/<节点号>/`；写入期间目录带 `.part` 后缀并单独加锁）内，实验侧通过参数表和一代视图里的 `<点名>/field` 引用。

#### 本环节直接读写的文件

- **读入的输入文件**：
  - 器件 JSON（project 内的 `device.json` 或内置组件 `<器件名>.json`）：由本环节读取，其中被 `field` 用到的部分纳入场节点输入指纹并记入 `node.json`。
  - `<实验文件夹>/config.json`：按八个环节分段的完整配置文件；在 `raser field <实验文件夹>` 或链命令补算共享场时读取其中的 `field` 段及实验设置。
  - TCAD 导入的 TDR 文件（Sentaurus TDR，HDF5）：由 `settings` 读取全文计算 64 位 SHA-256 哈希，由 `tcad.import_field` 读取网格、电极电压与体区场。
  - `<场节点目录>/<voltage>V.devsim` 与 `<场节点目录>/Conductive_<V>V.pkl`：分别由单点电容（`saved_point.capacitance`）与权重场（`solver_section.main`）子任务读取。
- **`./<器件>/field/config.json`**（写者：本环节，只在它不存在时写一次）：场自己的配置，和实验一样按八段写（见[实验、扫描点与种子](../lifecycle/experiments.md)），`field` 段有 `voltage`、`irradiation_flux`、`mode`，其余七段为 `{}`。只写器件名第一次求场时 `field` 段为 `{"voltage": null, "irradiation_flux": null, "mode": "full"}`，同 内置模板 `HPK-Si-PiN` 的 `field/config.json`，为别的实验补算共享场时写出的也是这份。
- **`<场节点目录>/node.json`**（写者：生命周期节点管理与场求解作业）：JSON 对象，原样记录该场节点的输入（`field` 环节用到的设置值、器件组件文件里用到的那一部分以及 Gmsh 网格身份，指纹由它们算出），同时另记代码版本和运行状态。
- **`<器件场项目>/field/mesh/<M[:12]>/<file>`、`plots/mesh.png`（与 `.pdf`）及 `node.json`**（写者：`ensure_gmsh_mesh()`、`mesh_draw.draw_msh` 与 `lifecycle/nodes.py`）：已注册参数化 Gmsh 网格的缓存目录、纯网格图（不含掺杂，严格 1:1 绑定 `<M[:12]>`）及其发布记录（仅在生成注册网格时按 `M` 增量创建，旧目录保留；对早于 `notes.plot` 写出的旧缓存，在 `make=True` 路径下持锁补画 `plots/mesh.{png,pdf}` 并更新 `notes.plot`，而已记 `notes.plot` 但图件缺失时显式报错拒绝）；`inputs`、`notes` 各键及单位见上文“[Gmsh 网格准备、指纹与发布（`ensure_gmsh_mesh`）](#gmsh-网格准备指纹与发布ensure_gmsh_mesh)”。
- **`<器件场项目>/field/mesh_check/plots/{mesh,mesh_doping}.png`（与 `.pdf`）及 `<器件场项目>/field/mesh_check/<P[:12]>/node.json`**（写者：`raser field --draw` 与 `lifecycle/nodes.py`）：不求解仅校验网格与节点掺杂的 1:1 节点目录，输入指纹 `P` 覆盖网格、掺杂与已解析网格身份；相同输入且 `.png`/`.pdf` 齐全时复用，残缺节点持锁显式报错。`P` 还包括 `net_doping_scale`（`asinh`）和 `doping_layout`（`front_implants`）。浅表注入双面板使用新节点，旧图仍然保留。这两项都不参与场求解指纹。一维网格没有 `mesh.png`，其 `P` 另含 `figures`（`["mesh_doping"]`），与旧版画过 `mesh.png` 的一维节点分开。命令通过相对软链接 `<器件场项目>/field/mesh_check/plots/` 展示本次节点的图。
- **`<场节点目录>/<voltage>V.cv.json`**（文件名保留浮点格式，如 `200.0V.cv.json`；写者：单点电容子任务 `_capacitance`）：JSON 对象，包含 `voltage_V`（`float`，$\text{V}$）、`specific_capacitance_pF`（`float`，1D $\text{pF/cm}^2$、2D $\text{pF/cm}$、3D $\text{pF}$）、`per`（`str`，`"cm^2"`/`"cm"`/`"device"`，无）、`area_factor`（`float`，1D $\text{cm}^2$、2D $\text{cm}$、3D 无量纲）、`frequency_Hz`（`float`，$\text{Hz}$）。
- **`<场节点目录>/plots/device_circuit_<V>V.{png,pdf}`（软链接至 `device_circuit_<V>V_<C[:12]>.{png,pdf}`，附 `.json`）**（写者：`core/field/circuit_draw.py`）：在权重场电容 `weightingfield/<电极>/Capacitance_<V>V.json` 及所需未耗尽层数据（有 `z` 轴且未由器件文件自带未耗尽层时需 `<V>V.undepleted.json`；无 `z` 轴或器件自带未耗尽层时只需权重场）就绪后，按 `field_circuit` 与 `device_circuit_of` 真实网表支路生成的器件参数等效电路原理图与参数表；复用已有场节点但电路参数变化时生成新 `<C[:12]>` 产物并更新软链接、保留旧图且场节点指纹不变；`direct_edep`、HEMT、`outer_edge_section`、无 `strips`/`pads` 合成阻性层与不含条间互容的 TCAD 重复条行导入显式跳过。
- **`./<器件>/field/points.json` 与 `./<器件>/field/points/<点名>`**（写者：本环节）：场的参数表与视图。`points.json` 是一个对象，键是点名，每个点有 `values`（`voltage`、`irradiation_flux`、`mode` 的取值，硅器件的 DEVSIM 场另有 `srh_lifetime`，自定义步长表另有 `mesh_id`）和 `node`（节点号）；`points/<点名>` 是指向 `../nodes/<节点号>` 的软链接。
- 实验的 `field` 或 `points/<点名>/field` 指向本点使用的共享场节点，`points.json` 记录节点号。

#### `core/field` 写出的场数据、归档与图

在 `<场节点目录>` 内，`.pkl` 与 `Capacitance_<V>V.json` 对整数偏压省略小数点（如 `Potential_200V.pkl`），`.devsim`、`.dd` 与全部 `.undepleted.json`、`.cv.json` 保留浮点格式（如 `200.0V.undepleted.json`，零偏归档为 `0.0V.devsim` 与 `0.0V.dd`）。DEVSIM 偏压扫描（在 `0 V`、每个 `saved_voltage_interval` 存盘点与目标偏压）或 TCAD 导入写出的体区场 `.pkl`（`Potential`、`Electrons`、`Holes`、`TrappingRate_n`、`TrappingRate_p`、`Conductive`、`NetDoping_0V.pkl` 或 TCAD 下的 `NetDoping_<V>V.pkl`）、未耗尽层文件 `<V>V.undepleted.json`、DEVSIM 与 Tecplot 归档（`<V>V.devsim`、`<V>V.dd`、`last_solvable.dd`、`<det_name>.dat`、`converted.devsim`），权重场子任务（含整套求解）或 TCAD 导入写出的权重场 `weightingfield/<电极>/Potential_<V>V.pkl` 与 `weightingfield/weightingfield.dat`，权重场子任务（含整套求解）或 TCAD 导入写出的电极电容 `weightingfield/<电极>/Capacitance_<V>V.json`，IV/CV 曲线数据（`iv.csv`、`cv.csv`）与各维度场分布图（一维的存进 `plots/`：`iv`、`cv`、`doping`、`potential_<V>V`、`electric_field_<V>V`、`trapping_rate_<V>V`、`weighting_potential_<电极>_<V>V`、`weighting_field_<电极>_<V>V`，各有 `.png` 与 `.pdf`），以及[转交另一求解器的器件的输出](../apps/hemt.md#输出)，其内部格式、键、形状、类型与单位以及物理求解与插值细节见[场求解与加载（`core/field`）](../core/field.md)。
