# 实验、扫描点与种子

`src/raser/lifecycle/workflow.py`、`src/raser/lifecycle/new.py`、`src/raser/lifecycle/nodes.py` 与 `src/raser/supports/seeding.py` 承接 [命令行接口（`raser`）](../cli.md) 分发的测试命令、应用命令、`raser new` 命令与 [仿真链与环节入口（`stages`）](../stages/README.md) 的八个环节命令，读取各实验类的定义。该模块负责从内置模板复制建立新 project，定位 project 与实验文件夹，读取按八个环节分段的配置文件 `config.json`，按段里写成列表的取值展开参数扫描点，计算各环节节点的输入指纹并维护节点目录 `nodes/<环节>/<节点号>/`（含 `node.json`）、存成节点的参数表 `points.json` 与软链接视图 `.views/<代>/[points/<点名>/]<环节>/[<作业号>/]`，同时在确定性参数树上为测量与带随机抽样的环节及作业初始化随机数生成器与命名随机流。规划出的节点与作业交给 [片与重跑](slices.md) 执行指纹复用与代码版本核对，交由 [作业、日志、锁、断点续跑与集群提交](jobs.md) 对节点加锁并启动本地或集群作业；各环节完成后由 [统计分析环节（`stages/analysis`）](../stages/analysis.md) 汇总各扫描点结果并把跨点趋势图写进 `across` 节点，经 `<实验>/analysis` 查看。

## 行为

### 实验类、project 与目录布局

每个测试或应用是一个继承 `raser` 实验基类的 Python 类，在类中写明它由哪些环节组成、有哪些器件、各器件是什么角色（如被测器件、参考器件）；类里不写设置的取值，取值只来自 `config.json`，代码不留默认值，缺了要用的键就报错并指出缺的“段.键”。命令行传入的器件替换被测器件（例如 `telescope` 默认以 `TAICHU3` 为参考层、中间放两块被测器件，命令行传入的器件把这两块都换掉）。官方测试类位于 `raser_bench` 包（`signal`、`timeres`、`tct`、`telescope`），输出放在器件的 project 下，即 `./<器件>/<测试>/`；官方应用类位于 `raser_app` 包（`bmos`、`cflm`、`hbf`、`hemt`、`pimg`），输出放在 `./<应用>/` 下，器件本身可以作为扫描轴（支持多个器件轴）以对比不同器件的结果。用户自定义的测试或应用同样写成继承实验基类的 Python 类，放在自有包里、在 `pyproject.toml` 的 `[project.entry-points."raser.experiments"]` 下按名字登记，写法见[架构总纲](../architecture.md#实验是-python-类)。环节名（`field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`）和它们的短命令（`fld`、`dep`、`cur`、`rdo`、`digi`、`trig`、`reco`、`ana`）、`status`、`new`、`model`、`device` 是保留字，实验文件夹不使用这些名字。

一个器件文件夹或一个应用文件夹构成一个 project。内置模板是随包安装、配好完整 `config.json` 的 project，共有 `HPK-Si-PiN`、`NJU-PiN`、`SICAR-1.4-PiN`、`Virtual-HEPHY-SiC-AC-LGAD`、`bmos`、`cflm`、`hbf`、`hemt`、`pimg`、`telescope`，只被读取，安装目录里不写任何东西：raser 写入之前，按跟随全部软链接后的真实路径检查写入处，落在内置模板里就报错退出，不论 project 是名字、显式路径还是当前文件夹找到的。检查放在写入共用的几处：实验运行与作业的文件夹、每把锁的锁文件（查看作业锁时只打开已在的，不建）、节点（场、network 等）、每张图的输出文件夹和文件、复制模板与 `raser new --from` 的目标；其中任一处是指向模板的软链接也一样拒绝。写的是名字还是路径，按[公共基础设施（`supports`）](../supports/README.md)第 2 步的判据定。实验命令给的是名字时（例如 `raser signal HPK-Si-PiN`、`raser bmos`），project 就是当前文件夹下的 `./<名字>/`，不到别处找；它不存在而 `<名字>` 是内置模板时，先把模板的全部文件复制成 `./<名字>/`，打印一行 `<路径>: a new project, from the built-in template <名字>: <复制的文件>`，再在这份副本上运行；`./<名字>/` 已存在时直接用它，不覆盖其中改过的文件。复制写完才整体出现在 `./<名字>/`：中途出错不留残缺的副本，两次首次运行同时开始时只有一次复制、打印那一行（见[公共基础设施（`supports`）](../supports/README.md)的 `copy_template`）。名字既不是已有的 `./<名字>/` 也不是内置模板时报错退出，不建任何文件夹，错误信息列出全部内置模板名：`<路径>: no such project, and <名字> is no built-in template (<全部模板名>); make one with raser new --from <template> <名字>`；只有收组件库任一器件的命令（`raser field`、`field --draw`、`device --draw`、`readout --draw network`）例外，器件不是模板时用 `./<器件>/`，写入时建出（见[场](../stages/field.md)与[命令行接口（`raser`）](../cli.md)）。命令只在当前文件夹下建 project、写结果，建议在新建的独立目录或 `work/` 下运行（例如 `cd work && raser field HPK-Si-PiN`）。使用 `raser new --from <模板> <路径>` 可将内置模板整个复制为另一个名字或另一处的新 project，配置完整，之后与模板各自独立；源码安装和 pip、conda 安装都可用：

```bash
raser new --from HPK-Si-PiN work/my-PiN
cd work && raser signal my-PiN
```

改设置就直接改 project 里的 `config.json`。引用器件时，project 根下的器件文件 `<project>/device.json` 优先；只写器件名字时先找 `<project>/components/device/<名字>.json`，再到内置 `raser/components/device/` 组件库中查找（文件格式见 [器件定义（`components/device`）](../components/device.md)）；其他组件（放大器、放射源等）同样先找 `<project>/components/`，与内置组件同名时 project 里的优先。组件库只用来找器件文件，不提供 project：例如组件库有 `Su2020-Diamond` 而没有同名模板，在没有 `./Su2020-Diamond/` 的目录里运行 `raser signal Su2020-Diamond` 报上面那句错退出，`raser field Su2020-Diamond` 则建出 `./Su2020-Diamond/` 并求它的场。运行记录与交给各环节的是器件 JSON 的内容，不记它的路径；单器件实验运行期间（`execute`、各作业、`make_shared` 与 `raser status`）`device_file_of_run()` 给出命令或 `config.json` 所指器件 JSON 的绝对路径：运行开始时在调用方的 project 与实验文件夹中解析一次，之后进入器件场项目也不再按名字重查（`config.json` 里写的相对路径，应用与测试一样以实验文件夹为基准；命令行直接给的相对路径以调用命令的文件夹为基准；运行开始时找不到这份 JSON，运行用到它时报 `FileNotFoundError`），器件 JSON 按相对路径点名的文件（如 Gmsh 网格）在它旁边找，不在同名的另一份 JSON 旁边找；没有器件或多器件的运行给 `None`。

一个实验的结果分两层存放：底下是按输入内容指纹存放的节点，上面是给人按扫描点查看的软链接视图。结果文件都在节点里；节点之外有 `config.json`、各环节和扫描点的软链接（`points.json` 也是链接，表本身是节点）和运行记录 `runs/`，记每次跑命令时的命令、种子、选项、作业数和各作业的日志，删掉不丢结果（静态布局预览结果亦存在 `nodes/deposit_vis/<节点号>/` 节点中）。器件 project 与实验文件夹的目录布局如下：

| 路径 | 内容 |
| --- | --- |
| `<器件 project>/field/nodes/<节点号>/` | 该器件的场节点（现行含电场、权重场、IV/CV、电容与未耗尽层数据文件及 `node.json`；规划中的器件参数电路图尚未实现），被这块器件的各个实验共用 |
| `<器件 project>/field/points.json`、`<器件 project>/field/points/<点名>` | 场的参数表和视图：每个点的偏压、辐照注量、场模式、硅器件 DEVSIM 求解使用的两种 SRH 寿命（秒）、实验自带的场设置和节点号，`points/<点名>` 是指向 `../nodes/<节点号>` 的软链接 |
| `<实验>/config.json` | 分段配置文件，写全本次运行用到的设置，按 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 八个环节分段 |
| `<实验>/points.json` | `points.json` 记录最近一次完整运行的参数表，每行包含一个点的扫描取值和各环节节点号。不扫描时，参数表和运行记录仍用 `default` 标识该点。 |
| `<实验>/nodes/<环节>/<节点号>/` | 环节节点文件夹，存放这一环节在该组输入下写出的文件、本环节图像和一份 `node.json`；`deposit` 到 `reconstruction` 每个作业一个节点，`analysis` 每个扫描点一个节点 |
| `<实验>/nodes/table/<节点号>/points.json` | 一次运行的参数表，存成节点，节点号由表的内容定 |
| `<实验>/.views/<代>/` | 一代视图，`<代>` 是 `.<种子标签>.<时间>_<随机数>`：每跑一次命令新建一代，建好后不改名；里面的 `points.json` 链到这次运行的参数表节点（`<实验>/nodes/table/<节点号>/points.json`）；集群作业在同一代里拉起的命令，在这一代还没发布时重写参数表并改链 `points.json`，因为期间做好的共享片（如场）改变了读它的环节的节点号；多于一个点有 `analysis` 节点、且实验把各点并排汇总时 `analysis` 链到 `<实验>/nodes/across/<节点号>`（[`pimg`](../apps/pimg.md) 不并排，没有） |
| `<实验>/<环节>/`、`<实验>/points/<点名>/<环节>/` | 不扫描时，直接从 `<实验>/<环节>/` 查看结果，例如 `trigger/plots/trigger_amplitude.png` 和 `analysis/result.json`。扫描时，各点的环节位于 `points/<点名>/<环节>/`，例如 `points/voltage_100/current/`。只有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。共享场和每个点的分析都不分作业。多槽位保留环节名中的槽位，例如 `reconstruction.front1`。 |
| `<实验>/.views/.<种子标签>` | 指向这个种子标签当前那一代的软链接；同一个种子标签再跑一次就改指新的一代 |
| `.views/current` | 每次运行在 `.views/` 下新建一代视图。程序在 `runs/latest.lock` 保护下核对种子标签、所有点的作业及所需的分析结果，再原子替换 `.views/current`。参数表、各环节和扫描目录共用这个指针。只运行到中间环节、运行失败或作业尚未完成时，已发布的结果保持不变。文件系统不支持加锁时，程序停止发布并报错。 |
| `<实验>/nodes/across/<节点号>/` | 跨扫描点的统计和趋势图；输入是有 `analysis` 节点的各点的点名、扫描取值和 `analysis` 节点号，按参数表里点的顺序排列；这组点回到原样时复用；更换链接前，程序逐行核对点名和待链接的 `analysis` 节点号，不一致时保留原有链接。发布时再按表中顺序核对这一代各点的 `analysis` 链接，不一致时不发布。跨点节点的指纹还包含 `form: 2`，用于区分将图保存在 `plots/` 下的新格式 |
| `analysis/` | 不扫描时，`analysis/` 指向该点的分析节点。扫描时，`points/<点名>/analysis/` 指向各点的分析节点。只有实验汇总多个扫描点时，根目录才有跨点的 `analysis/`，其中 `points.json` 保存统计表，`plots/` 保存趋势图。 |
| `<实验>/runs/<点名>/<种子标签>/` | 运行记录：每次不同提交按代号或运行标识写入各自的 `run.<代>.json`（无视图代时为 `run.<run_id>.json`，`<代>` 去掉前导 `.`），`run.json` 是指向最新那一份的软链接（详见 [jobs.md](jobs.md#提交记录与集群自动续跑)），记命令、主种子、各作业/各环节实际使用的明文整数种子 `job_seeds`、选项和作业数，`batch/` 放每个作业的日志 `job_<作业号>.log`、按运行隔离的作业锁 `job_<作业号>.<标识>.lock`（无标识旧格式为 `job_<作业号>.lock`）、完成标记和集群提交记录；给了 `--seed` 时种子标签是 `seed_<种子>`，没给时（仅执行第 8 环节的 `raser analysis` 例外，见[统计分析环节](../stages/analysis.md)）是开跑的时间加四位随机十六进制后缀（如 `2026_1129_161500_3fa2`），每次不带 `--seed` 启动上游运行时都新开一个；这个标签若已被占用（某个点已有它的运行记录或其锁，或已有 `.views/.<种子标签>`），就在后面加 `_2`、`_3`，标签在放开配置锁之前定下，所以同时开跑的两次也不重名；不扫描的实验点名是 `default`；`run.json` 还记下这次运行的那一代 `generation`（无视图代时记 `run_id`）；`runs/` 仅保存运行记录与作业日志；场不分种子，运行记录在 `<器件 project>/field/runs/<点名>/` |
| `<实验>/runs/latest.lock` | 视图锁：往一代里加链接、新建或退役一代、改 `.views/current` 都在这把锁下做；文件系统加不了锁时这些命令报错停下 |

当实验目录本身也是器件项目时，`field/` 包含共享场的 `nodes/`、`runs/` 和 `points/`。不扫描时，程序保留这些目录，通过 `field/plots/` 链接到本次使用的场图。

启动共享环节和作业前，程序会检查实验目录中各环节的入口。普通文件或目录占用入口时，程序会抛出 `FileExistsError`，指出冲突路径并保留原内容。请先移走占用入口的文件或目录，再重新运行。对于上述共享场目录，程序检查的是 `field/plots/`。程序不会在指向节点的软链接下创建新的作业链接。

在已含有效 `config.json` 的实验文件夹根目录下直接运行 `raser <选项>` 时，命令行入口会自动从 `config.json` 读出实验命令词和器件名，补在前导全局选项（`-b`、`-t` 等）之后。若未处于含有效 `config.json` 的实验文件夹根目录（例如进入了子文件夹，或当前目录没有 `config.json`）就直接运行 `raser -s 2`，命令行入口按原样解析参数并报错：

```text
raser: error: argument command: invalid choice: '2' (choose from ...)
```

原因是只有当前工作目录存在 `config.json`、其中记录的实验命令已注册，且命令行里没有出现其他命令名、短别名或 `-h`/`--help`/`--version` 时，`raser` 才会自动补全命令词和器件名。`cd` 回到实验文件夹根目录再执行，或写全 `raser <命令> <器件> ...` 即可。

#### 升级旧版实验目录

首次发布完整结果时，程序会把原来的 `points/` 目录改名为同级的 `.points.<随机串>`，并在终端打印归档路径。归档保留原有的相对链接、各个种子的历史视图和放在其中的个人文件。`.views/older_layout/` 保存旧参数表的副本以及指向原分析结果和归档目录的链接（如有），让旧结果在切换期间仍然可读。

如果 `.views/current` 仍指向 `older_layout`，请保留这两处内容，重新运行原命令完成切换。新结果发布成功、旧作业全部结束后，核对归档并另存需要保留的文件。确认不再需要旧视图时，可以手动删除 `.views/older_layout/` 和 `.points.<随机串>/`，不影响 `nodes/` 中的结果。程序不会自动删除这两处内容。

升级前提交、升级后才结束的集群作业可能只写入节点，无法更新新视图。请在作业结束后按原配置和种子重新运行原命令，程序会复用匹配的节点并重新发布视图。

### 分段配置与参数扫描

实验命令、环节命令和 `raser status` 都以 `config.json` 所在的实验目录为起点，解析配置里的显式相对组件路径。例如，`deposit.g4setup` 指定 `inputs/setup.py` 时，程序只读取 `<实验>/inputs/setup.py`。调用目录中的同名文件不会参与查找。按名称查找组件时，`RASER_COMPONENT_PATH` 中的相对目录仍按调用目录解析。

每个实验文件夹里的 `config.json` 是实验设置的唯一来源，按链上的八个环节分段（`field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 各一段），写全这次运行用到的全部设置；普通命令只读 `config.json`，不写回它。组件文件按类别分文件夹存放在 `raser/components/` 下（`device/` 放器件，`source/` 放放射源和束流，`g4setup/` 放 Geant4 装置，`g4macro/` 放 Geant4 可视化宏，`laser/` 放激光与吸收系数表，`afe/` 放前端放大器、端接电路与线缆，`digitizer/` 放采样和量化设置，`trigger/` 放触发条件）。

在 `config.json` 的可扫描环节段（`field`、`deposit`、`current`、`readout`）里，一个设置写单个值就是固定取值，写列表就是扫描取值：多个扫描轴的列表按笛卡尔积展开成一组扫描点（分析段 `digitizer`、`trigger`、`reconstruction`、`analysis` 里的列表仍是参数自身值，不是扫描）：

```bash
raser signal my-PiN   # config.json 中 field.voltage 写 100
raser signal my-PiN   # config.json 中 field.voltage 写 [100, 200]
```

每次运行时，程序从 `config.json` 算出这次运行的参数表，新建一代视图 `.views/<代>/`，在这一代的根目录（不扫描时）或 `points/<点名>/`（扫描时）链接已有节点。每个作业完成后，程序添加相应的链接。所有点都完成后，程序将 `.views/current` 切换到这一代，详见[架构总纲](../architecture.md#视图)。点名按扫描轴的取值命名（如 `voltage_100`、`voltage_200`），作为给人查看的入口；修改设置或增加扫描轴后，点名可能不变，但软链接指向的节点会随之更新，使参数与结果始终通过指纹严格对应。扫描或设定的取值要能写成文件夹名，只用字母、数字和 `._+-`；别的命令为自己补算时交来的对象取值（如实验自带的场设置）不起文件夹名，不受此限。点名里的取值格式如下：

- **数值（有限 `int` 或 `float`，不含 `bool`）**：经 `nodes.number_text` 保留完整精度，不做 6 位有效数字舍入，两个取值相等时写法相同，不等时写法不同（`int` 与 `float` 之间也如此）——`0`（含 `-0.0`）写为 `"0"`；以 $10$ 为底的指数在 $[-4, 6)$ 内写为不带末尾多余 `0` 的定点小数（如 `200`、`-200`、`0.05`、`200.0000001`、`0.05000001`、`0.0001`），其余写为指数形式 `<尾数>e±XX`（如 `1e+15`、`1.000000000000001e+15`、`1e-05`）；没有任何浮点数与之相等的大整数写出全部数位（如 `1000000000000000100`），超过 200 位报错拒绝；非有限浮点（`NaN`、`Inf`）报错拒绝。常见取值与旧写法逐字一致。
- **字符串取值**：去掉末尾 `/` 后取最后一段（如 `decay/Sr90` 取 `Sr90`）。各值文本仅允许 `[A-Za-z0-9._+-]` 字符，两个不同取值产生相同文本时在启动前报错拒绝。
- **长度**：一个点名最长 200 字节，超过时报错拒绝；扫描点的点名在启动前检查。

`config.json` 里一个键只有一个位置：把单值改成列表即开始扫描，把扫描着的键改回单个值，扫描就结束。

### 节点指纹、跨点复用、版本提示与节点锁

一个环节在一组输入下算出的一份结果是一个节点。节点的输入由四项组成：

1. 这个环节用到的设置值；
2. 组件文件里它用到的那一部分；
3. 上游各节点的节点号；
4. 测量环节（`deposit`、`current`）的随机种子，以及 `readout`（NGspice 噪声）、`digitizer`（时钟相位、孔径抖动）自己的种子，构成确定性参数树：按走到本环节为止实际读过的扫描参数分支，由主种子、作业号和环节名派生，规则见下面的“种子”一节。涉及前七个环节的命令不给 `--seed` 时以启动时间命名运行目录、由 `secrets.randbits(31)` 随机选定主种子，每次运行都是一次新的测量（上游已完成时仅执行第 8 环节的 `raser analysis` 不新抽种子，见[统计分析环节](../stages/analysis.md)）；要复用测量环节的节点或沿树分叉扩展扫描，带上同一个 `--seed`。

指纹由这四项输入算出，指纹就是节点号。节点文件夹 `nodes/<环节>/<节点号>/` 里的 `node.json` 把上述输入原样记下来，另外记下代码版本和运行状态。

只要指纹相同，节点即直接复用，不论它是在哪个扫描点、哪次运行里算出来的。有 `--seed` 的运行构成确定性参数树：上游不读下游扫描参数时，天然在树上共享同一节点（只算一次）；分叉后各分支各自独立派生子种子。若希望连上游也统计独立，换另一个 `--seed` 运行即可。例如在 `signal` 上同时把 `field.voltage` 写成 `[100, 200]`、把 `readout` 中某个电阻写成两档取值列表时：`deposit` 不读偏压和电阻，两档偏压、两档电阻共用同 `1` 个 `deposit` 节点；`current` 读 `field` 而不读 `readout` 电阻，各偏压下两档电阻共用，共产生 `2` 个 `current` 节点；`readout` 及下游环节同时读偏压和电阻，产生 `4` 个节点（两档偏压乘两档电阻），各分支各自派生独立子种子。

节点只增不减：若把每个作业的事例数从 `20` 改成 `40`，所有环节的指纹随之改变并写出新节点，旧节点保留在 `nodes/` 下；再把事例数改回 `20` 跑时，新一代的环节链接重新指向原有节点，全部直接复用。当代码版本与节点 `node.json` 记录的代码版本不一致时，程序只打印一条提示，已有结果照常复用。

并发运行时，每个节点单独加锁；写到一半的节点带 `.part` 后缀，写完才改成正式的名字，正式名字的节点都是完整结果。若底层网络文件系统不支持 `flock`，终端打印警告并继续执行：

```text
warning: <锁文件路径> cannot be locked here (Operation not supported): nothing keeps another command off it
```

看到该警告时，需人工避免同时向同一实验发起并发写命令。

### 种子

一次运行有一个主种子：`--seed <整数>` 给出，合法范围为闭区间 $[0, 2^{63}-1]$（即 `0` 至 `9223372036854775807`，对应 `MAX_SEED` / `seeding.MAX_INT64` 有符号 64 位非负整数上限，且使 `seed_<种子>` 标签不超过 `24` 字节）；命令行解析与运行入口拒绝负数、非整数或超上限值，并在报错中给出合法范围。涉及前七个环节的命令不给 `--seed` 时以启动时间命名运行目录，并由 `secrets.randbits(31)`（范围 $[0, 2^{31}-1]$）随机选定主种子，同时把选定的主种子打印一行，可用 `--seed <它>` 重跑同一次测量（上游已完成时仅执行第 8 环节的 `raser analysis` 例外，见[统计分析环节](../stages/analysis.md)）。带 `--seed` 的运行构成确定性参数树：每个作业的每个环节，它的种子由四项决定：

1. 主种子；
2. 作业号（`0` 至 `-s` 给的作业数减 `1`）；
3. 走到本环节为止实际读过的扫描轴取值（包含本环节及所有直接或间接上游环节读到的扫描参数，按“段.键”的字母序排列，值按规范 JSON 写法；未读到的下游扫描轴不计入）；
4. 环节名。

点显示名与 `names` 短名不参与派生：改了点名短名，或在下游加了一条本环节及上游都不读的扫描轴，本环节的分支键与种子不变。种子派生使用透明非加密的 `numpy.random.SeedSequence` 生成 $[1, 2^{31}-1]$ 范围内的正 31 位整数（因为 ROOT 的 `TRandom3` 把 `0` 当作随机种子）：`nodes.slice_seed` 将四项 `(主种子, 作业号, 分支参数串, 环节名)` 一次交给 `nodes._derive_seed`（将整数和 UTF-8 字符串按长度无歧义编码为 `entropy` 后，取 `SeedSequence(entropy).generate_state(1, dtype=np.uint32)[0]` 对 $2^{31}-1$ 取模加 `1`）：

$$\text{seed}_{\text{slice}} = 1 + \left(\operatorname{SeedSequence}\!\left(\text{master\_seed},\, \text{job},\, \text{branch},\, \text{slice}\right) \bmod (2^{31} - 1)\right) \tag{1}$$

例如，主种子 `123`、作业 `0`、扫描分支 `{"field.voltage": 100}`、环节 `"current"` 经 `nodes.slice_seed(123, 0, "current", {"field.voltage": 100})` 一次派生得到 `2086414499`。无分片工作流则调用 `nodes.job_seed(主种子, 作业号, 分支参数串)` 单步派生作业种子。环节内部按三种方式消费该种子：`deposit` 与 `current` 在 `seeding.py` 中经 `numpy.random.SeedSequence` 派生 63 位事例种子与子过程种子（式 (2)），并用 64 位 NumPy 生成器（`SeededGenerator`）抽样（详见下文“随机种子播种、命名随机流与集群自动续跑”以及 [能量沉积](../core/deposit.md)、[载流子输运与感应电流](../core/current.md)）；`readout` 与 `digitizer` 直接将环节种子与事例号、通道序号传入 `np.random.default_rng` 抽样热噪声、时钟相位与孔径抖动；物理模块若按名调用 `seeding.stream(name)`，同样经 `numpy.random.SeedSequence` 由当前种子派生正 31 位整数种子构造独立 `ROOT.TRandom3` 实例（式 (3)）。

每个作业、每个环节实际使用的整数种子都明文记录在 `runs/<点名>/<种子标签>/run.json` 的 `job_seeds` 字段，以及对应节点 `node.json` 的 `inputs.seed` 与 `job.seed` 字段中。高级用户可以直接取用该整数作为复现种子，或在独立脚本里按相同整数重建对应的随机序列。

- **加作业**：同一个 `--seed` 下把 `-s 3` 改成 `-s 5`，作业 `0`、`1`、`2` 的种子不变，节点照常复用，只新算作业 `3`、`4`；每个点的 `analysis` 统计的作业变了，算成新节点，跨点统计也算成新的 `across` 节点，`<实验>/analysis` 改指过去，旧节点留着。
- **扫偏压**：`config.json` 中 `field.voltage` 写成 `[100, 200]` 时，偏压在 `current` 及下游才被读到，而 `deposit` 不读 `field.voltage`，因此同一 `--seed` 下两档偏压在树上共用同一个 `deposit` 节点（只算一次），从 `current` 起分叉为两个分支，各分支独立派生子种子。若希望连 `deposit` 也统计独立（不共享上游样本），换另一个 `--seed` 运行即可。
- **扫读出电阻**：只把 `readout` 段的键写成列表时，`deposit` 与 `current` 都不读该键，在参数树上保持同一分支、共用同一节点与种子；到 `readout` 起分叉，各分支各自派生独立的噪声与采样种子。
- **带准直孔的核素源出射块**：第 0 块种子由主种子和作业号派生。在同一出射缓存根目录下（默认为命令调用目录，见[能量沉积环节](../stages/deposit.md)），源、世界材料、版本及块大小一致时，主种子和作业号相同的实验共享出射块，结果在统计上相关。不同作业号各自生成独立的块序列。出射版本与沉积切片版本分别记录。

### 多扫描点调度与集群重提检查

多扫描点实验中，程序先准备各点所需的共享节点（如 `./<器件>/field/nodes/<节点号>/`），再依次调度各扫描点的待跑作业。各扫描点彼此独立，某一点因前置依赖未就绪进入等待，或因作业执行抛出异常而失败时，程序会继续跑完其余扫描点，最后集中列出失败点退出：

```text
1 of 2 points failed:
  ...
```

在登录节点带 `-b` 同代续跑（带 `--seed-folder` 与 `--generation`）或复用同一 `run_id` 重跑时（直接提交且未启用 `RASER_SUBMIT_QUEUE`），对于具有确定回执的提交记录，程序向集群调度器（`hep_q`、`condor_q` 或 `squeue`，超时 `120` $\text{s}$）查询已提交作业的存活状态：若作业仍在集群中，打印 `are submitted already` 并跳过；若作业在集群中已消失且未完成，打印 `is no more on the cluster: it failed and is submitted again` 并自动重新提交；若调度器报错、超时或与记录的提交后端不匹配，打印 `the scheduler cannot be asked; left as it is` 并保持原状（带 `"status": "unknown"` 或 `"job": null` 的未知提交记录不查询调度器、始终原样保留并打印核查提示，见 [作业与集群（`lifecycle/jobs`）](jobs.md)；对有视图实验省略 `--generation` 原样重跑会开启新代，直接重提未完成作业而不查旧代状态）。

## 规则

### 内置常数

下表列出 `src/raser/cli/raser.py`、`src/raser/lifecycle/workflow.py`、`src/raser/lifecycle/nodes.py` 与 `src/raser/supports/seeding.py` 中的内置常数与固定运行参数。它们是模块级常量，写死在代码里：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `GLOBAL_OPTIONS` | `{"-t", "--test", "--batch"}`（另匹配正则 `r"-b+"`） | 无 | `cli/raser.py` 中 `_experiment_arguments` 在实验文件夹内自动补全命令词与器件名时保留在最前面的前导全局选项 |
| `SHORT` | `{"fld": "field", "dep": "deposit", "cur": "current", "rdo": "readout", "digi": "digitizer", "trig": "trigger", "reco": "reconstruction", "ana": "analysis"}` | 无 | `cli/raser.py` 中八个环节子命令的命令行短别名映射（写文件与文件夹时始终用全称） |
| `_STARTS` | `4` | 次 | `workflow.py` 中 `_run_again` 在集群作业结束时尝试重新拉起等待命令或本实验命令的最大次数 |
| `_PAUSE` | `30` | $\text{s}$ | `workflow.py` 中 `_run_again` 相邻两次重启尝试之间的休眠等待时间 |
| `_WAITING_DEPTH` | `8` | 层 | `workflow.py` 中 `_start_again` 在集群上自动拉起外部等待命令的最大递归深度上限 |
| `MAX_SEED` | $2^{63}-1$（`9223372036854775807`） | 无 | `workflow.py`（复用 `seeding.MAX_INT64`），`--seed` 允许的闭区间 $[0, 2^{63}-1]$ 主种子上限，使 `seed_<种子>` 与代目录/提交记录文件名远离 `NAME_MAX=255` 上限 |
| `SEED_MODULUS` | $2^{63}-1$（`9223372036854775807`） | 无 | `seeding.py`（等于 `MAX_INT64`），`derive_seed`、`event_seed` 与 `subprocess_seed` 经 `numpy.random.SeedSequence`（`uint64`）将派生整数映射为正 63 位整数种子的取模基数（加 `1` 后范围 $[1, 2^{63}-1]$） |
| `MAX_ROOT_SEED` | $2^{32}-1$（`4294967295`） | 无 | `seeding.py`，`seed_generators(seed)` 接受的闭区间 $[1, 2^{32}-1]$ 种子上限（匹配 `ROOT.gRandom.SetSeed` 的 32 位无符号整型上限） |
| 31 位派生种子模数 | $2^{31}-1$（`2147483647`） | 无 | `nodes._derive_seed` 与 `seeding.stream` 均经 `numpy.random.SeedSequence`（`uint32`）将整数映射为正 31 位整数种子的取模基数（加 `1` 后范围 $[1, 2^{31}-1]$） |

### 命令行补全与入口分发

`src/raser/cli/raser.py` 中的 `main(argv)` 按以下顺序解析并分发命令：

1. **实验文件夹内自动补全（`_experiment_arguments(argv)`）**：检查当前工作目录文件 `config = Path.cwd() / "config.json"`。若满足以下任一条件，原样返回 `argv`：
   - `not config.is_file()`；
   - `{"-h", "--help", "--version"}.intersection(argv)` 非空；
   - `argv` 中存在任一参数属于已注册命令表 `APPLICATIONS` 或短别名表 `SHORT`。
   否则读取 `config.json` 提取实验命令词 `words` 与器件名 `device`（应用的器件由它自己从 `config.json` 读取，这里为空列表 `[]`）；若 `words` 为空或首词未注册，原样返回 `argv`。否则从下标 `lead = 0` 起向右跳过满足 `argv[lead] in GLOBAL_OPTIONS` 或 `re.fullmatch(r"-b+", argv[lead])` 的全部前导全局选项，返回 `[*argv[:lead], *words, *device, *argv[lead:]]`。
2. **顶层全局选项归并**：调用 `build_parser().parse_args(argv)` 得字典 `kwargs`（`argv` 的前两个词是一个实验的命令词与它 `tools` 里的一个命令词时，其余参数改由该模块的 `parser()` 解析，`_run` 是该模块的 `main`），将子命令名还原为 `command = SHORT.get(kwargs["_command"], kwargs["_command"])`（为 `None` 时打印帮助并返回退出码 `1`）。若顶层 `-b`/`--batch` 累计计数 `kwargs["global_batch"] != 0`，执行：
   - `kwargs["dry_run"] = kwargs["dry_run"] or kwargs["test"]`；
   - `kwargs["batch"] = True`；
   - `kwargs["mem"] = max(kwargs["mem"], kwargs["global_batch"])`；
   - `kwargs["global_batch"] = 0`。
3. **设置 project 根目录上下文并执行命令**：写入 `kwargs["_argv"] = argv` 与 `kwargs["_entry_command_prefix"] = (command,)`。若设置了 `RASER_PROJECT_PATH`，按命令所在目录将其化为绝对路径；未显式设置 `RASER_PROJECT_PATH` 时，进入命令先按“实验类、project 与目录布局”一节的查找顺序定初始 project（测试命令按器件名、应用命令按应用名，取当前文件夹下的 `./<名字>/`，不存在而名字是内置模板时先复制模板）；实验命令、子作业（`--job-dir`）、环节命令、`raser field <实验目录>` 与 `raser status` 在确定实际实验目录 `root` 后，统一由 `project_of_experiment(workflow, root)` 定该实验的 project 根（应用实验取 `root` 本身；测试实验在 `root` 末尾匹配命令词且自身不含 `components/` 时取 `root.parents[len(words) - 1]`，否则取 `root` 本身），确保所有环节与子作业使用同一个 project 根（路径解析见 [公共基础设施（`supports`）](../supports/README.md)）。进入 `project_root_context(project, kwargs.get("_components", ()))` 上下文并调用 `kwargs["_run"](kwargs)`；若捕获 `MissingDependency` 或属于 `ROOT_MODULES` 的 `ModuleNotFoundError`，向标准错误打印提示并返回退出码 `1`；退出前在 `finally` 中调用 `process.close()`。

### 配置解析、节点规划与加锁调度

实验命令与环节命令启动后按以下步骤展开扫描点、计算节点指纹并调度作业：

1. **定位 project 与读取分段 `config.json`**：测试类实验的文件夹是 `<器件 project>/<测试>/`，应用类实验的文件夹就是 `<应用 project>/`，project 按上一节的规则定（如 `./HPK-Si-PiN/signal/`、`./bmos/`）。以只读方式读取实验根目录下的 `config.json`（含 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 八段），普通命令不改写它。实验根目录下没有 `config.json` 时抛 `FileNotFoundError`，信息里给出它的路径和 `raser new --from <模板> <路径>`，不新建文件。例外是只写器件名的 `raser field <器件>`（见[场求解环节](../stages/field.md)）：它的 `field/config.json` 不存在（不是空的 `{}`，也不是断开的软链接；这两种照样报上面的错，文件不动）时，命令以 `field.mode` 为 `"full"`、`field.irradiation_flux` 为 `null` 为设置，在持有配置锁、占住要写的点文件夹之后按八段写出这份 `config.json`（同 内置模板 `HPK-Si-PiN` 的 `field/config.json`），`--dry-run` 只打印、不写；锁内重读到别的进程已写出的配置时照用不改。为别的实验补算共享场时不读场的 `config.json`：它不存在时写出与上面相同的这份，已有的（含空的 `{}` 和断开的软链接）不读也不改。可扫描环节段里的单值是该设置的固定取值，列表是该设置的扫描取值；非扫描分析段里的列表是该参数自身的取值；同一地址不能既是单值又是列表。展开扫描点之前，实验类声明了按设置选环节时（目前只有链实验的 `reconstruction.hits`，见[仿真链与环节入口](../stages/README.md#跑整链的实验类)），按 `config.json` 的设置定一次这次运行跑哪些环节。
2. **展开扫描点并计算各环节节点号**：对扫描轴取值的笛卡尔积逐组合生成扫描点，按本环节用到的设置值、组件文件（project 自有器件文件或 `raser/components/` 下对应环节组件）中用到的部分、上游各节点号及种子（由主种子、作业号、走到本环节为止实际读过的扫描参数及环节名经 `numpy.random.SeedSequence` 在参数树上派生）计算各环节节点号。父实验提供的器件快照与磁盘文件使用相同的加载规则，节点号由加载后的配置决定。补算共享片后、写入参数表、给运行记录打上共享片指纹并判断作业是开工还是等待之前，程序对本次运行各点实际读取的共享片只采样一次就绪快照（所请求的扫描点采样全部共享片，只替其他点持有上游环节的点仅采样其自身运行环节所读取的共享片，不查询无关共享片）；参数表里的共享节点号与视图链接、下游环节节点号和 `measures`、以及开工/等待判断共用这同一份快照，不会出现表里写着新场、下游节点号和 `run.json` 却沿用旧空场指纹的分叉。随后把参数表写进 `nodes/table/<节点号>/` 并新建一代视图 `.views/<代>/`，链接已有的 `[points/<点名>/]<环节>/[<作业号>/]`；`run.json` 同时以 `job_seeds` 记录各作业/各环节实际使用的明文整数种子。
3. **比对节点指纹与代码版本 `_commit()`**：获取当前代码版本标识 `_commit()`（当 `REPO_ROOT is None` 时取 `f"raser {raser.__version__}"`；否则在 `REPO_ROOT` 下执行 `git rev-parse HEAD` 与 `git status --short`，工作树干净时取提交哈希，有未提交改动时附加 `"+dirty"`；源码树不是 git 仓库（例如从压缩包解出来的）时拿不到提交号，同样取 `f"raser {raser.__version__}"`）。若目标节点 `nodes/<环节>/<节点号>/`（或 `<器件 project>/field/nodes/<节点号>/`）已存在，直接复用该节点；若其 `node.json` 记录的代码版本与当前 `_commit()` 不一致，打印提示后照常复用。若 `--dry-run` 为真，打印各扫描点、环节和作业规划后直接返回；随 `-t` 给出时，再按 `-b` 的作业打印各作业的脚本、提交说明和提交命令，只打印、不提交。
4. **节点加锁、`.part` 写入与启动本地或集群作业**：对待计算的每个节点调用 `_lock` 以追加模式打开锁文件并执行 `fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)`（捕获 `BlockingIOError` 时关闭句柄并抛出 `Running`；捕获 `errno` 属于 `(errno.ENOLCK, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL)` 的 `OSError` 时打印警告并返回 `None`）。计算期间节点带 `.part` 后缀，写出数据文件与 `node.json` 后原子改名为正式节点目录。本地与集群作业按以下规则启动（详见 [作业、日志、锁、断点续跑与集群提交](jobs.md)）：
   - 单扫描点且省略 `-s`、不加 `-b`：在当前进程经 `_logged` 将 Python 标准输出与标准错误同步写入日志并直接执行 `_run_job`；
   - 多扫描点且省略 `-s`、不加 `-b`：调用 `_own_process` 为每个扫描点启动独立子进程 `jobs._run_local_job`；
   - 传入 `-s` 或 `-b`：调用 `jobs.run_indexed_jobs` 使用本地进程池并行运行或打包提交到集群调度器（启用 `RASER_SUBMIT_QUEUE` 时打印 `the jobs go to the queue the host submits: a job that waits for others is not started again by itself; run the command again when those are done`）。
   - 子作业命令依次包含 `workflow.command` 返回的选项和 `workflow.runtime_command` 返回的资源选项。计算共享运行目录 `shared_<编号>` 的指纹时，程序只采用前一组选项。本地进程池通过 `RASER_LOCAL_WORKERS` 传递并发进程数。求场时，程序据此计算默认装配线程数。读出时，程序据此限制单个作业同时计算的事例数。详见[本地作业](jobs.md)。
   - 在实验的一代视图中运行的独立进程作业，命令都带 `--generation <代>`，即这次运行的那一代；当前进程里跑的单个作业也拿这一代核对，并只读属于自己那次提交的记录 `run.<代>.json`（去掉前导 `.`）。无视图代的运行（如 `raser field` 或为别的实验补算的共享场）携带 `--run-id <run_id>` 读取属于自己的记录 `run.<run_id>.json`（同一运行在输入不变时沿用 `run_id` 原地更新 `waiting` 等控制字段，另一次不同提交则写新的 `run.<run_id>.json` 而不改写旧记录）。作业运行下游环节实际读取共享场时，核对与运行记录里该片记下的上游场指纹一致；若未记下场节点或与当前就绪场节点号不一致，直接报错拒绝而不混读。作业开始时若自身记录已不在（例如重跑挪走了旧目录）或 `run.json` 已不是这一代/`run_id` 的（同一种子标签的新命令或新 `run_id` 接过了这个运行目录）、这一代已不是种子标签当前的那一代、作业号不在这一代计划的作业之内（要求 `0 ≤ 作业号 <` 参数表里这个点的作业数；只替别的点持有上游环节的运行目录取表里各点作业数的最大值；只有共用环节的点只有作业 `0`），或作业没带代号（旧版排进队列的），就打印 `job <作业号> of <运行目录> was started for <代> and is no job of it there now (run.json is of <代>): another command of the seed label took it over; the job does nothing`（`--run-id` 找不到记录时亦同样退出）后退出，不跑环节、不写视图、也不再拉起命令；作业跑的过程中 `run.json` 改指新命令（或旧目录被挪走）时，它只保留自己算出的节点，只在本身仍有效时写完成标记、只删自己名下的提交记录（新命令的记录名字里是新代号/新 `run_id`，旧作业删不到），并打印 `<运行目录>: <标识> is no longer the run there (<新标识> is): the job starts no command`（有代与无代运行均如此），不拉起任何命令，新运行由它自己的作业拉起。

### 随机种子播种、命名随机流与集群自动续跑

测量环节与作业的随机数生成器在 `src/raser/supports/seeding.py` 中统一播种，集群作业结束后的自动续跑由 `src/raser/lifecycle/workflow.py` 中的 `_start_again` 与 `_run_again` 执行：

1. **重置全局随机数生成器（`seeding.seed_generators(seed)`）**：经 `as_positive_seed(seed, max_value=MAX_ROOT_SEED)` 校验 `seed` 为闭区间 $[1, 2^{32}-1]$ 内的正整数（拒绝布尔值、非整数、$\le 0$ 或超上限值并抛出 `ValueError`），写入模块变量 `_job_seed`（由 `current_seed()` 读取）并递增重置计数 `_reset_count`（由 `reset_count()` 读取），并调用 `_streams.clear()` 清空已缓存的命名随机流。
2. **63 位事例/子过程种子树与独立生成器（`derive_seed`、`event_seed`、`subprocess_seed`、`generator_for_seed`、`SeededGenerator`）**：`derive_seed(*parts)` 要求至少给出一个参数，仅接受整数或字符串（拒绝 `bool`/`np.bool_` 及其他类型），通过 `_parts(parts)` 按参数个数、类型标签（非负整数 `1`、负整数 `2` 及绝对值的小端 `uint32` 字表；字符串 `3` 及 UTF-8 字节长度与字节序列）编码并追加非零终止符 `1`（防止 NumPy `SeedSequence` 裁去尾部零字），以 `np.random.SeedSequence(_parts(parts)).generate_state(1, dtype=np.uint64)[0]` 取 64 位无符号整数并映射到 $[1, 2^{63}-1]$（`SEED_MODULUS = MAX_INT64`）：

   $$\text{seed}_{\text{derived}}(p_1, \dots, p_k) = 1 + \left(\operatorname{SeedSequence}\!\left(\texttt{\_parts}(p_1, \dots, p_k)\right)_{\text{u64}} \bmod (2^{63} - 1)\right) \tag{2}$$

   其中 `event_seed(slice_seed, event_id)` 校验 `slice_seed` 为正整数、`event_id` 为非布尔整数并返回 `derive_seed(base, "event", int(event_id))`，`subprocess_seed(ev_seed, *tags)` 校验 `ev_seed` 为正整数且至少给出一个标签并返回 `derive_seed(base, *tags)`（例如 `slice_seed = 2086414499` 时，`event_seed(2086414499, 0) == 6381931839950447186`，`subprocess_seed(6381931839950447186, "drift", "electron") == 720132999682264167`）。`generator_for_seed(seed)` 校验非空 `seed` 为 $[1, 2^{63}-1]$ 正整数（`None` 时构造未播种生成器），返回由 64 位 `np.random.default_rng(seed)`（PCG64）驱动的 `SeededGenerator`，暴露 `Rndm`、`Uniform`、`Gaus`、`Binomial`、`Integer` 与 `Landau`（全部方法不依赖 PyROOT，`Landau` 经 `scipy.stats.levy_stable` 抽样）。
3. **按名派生独立随机流（`seeding.stream(name)`）**：物理模块调用 `seeding.stream(name)` 获取名为 `name`（如 `"drift"`、`"diffusion"`、`"source"`、`"ionization/<event>"`）的 `SeededGenerator`（基于 `numpy.random.Generator`）实例时，若 `name in _streams` 则直接返回缓存实例；若 `name not in _streams`：
   - 当 `_job_seed is None`（调用 `seed_generators` 之前）时，不给种子（由操作系统熵随机初始化）；
   - 当 `_job_seed is not None` 时，以 `_parts((_job_seed, name))` 编码为熵构造 `np.random.SeedSequence`，取 `generate_state(1, dtype=np.uint32)[0]` 映射到 $[1, 2^{31}-1]$：

     $$\text{seed}_{\text{stream}}(name) = 1 + \left(\operatorname{SeedSequence}\!\left(\texttt{\_parts}(\_job\_seed,\, name)\right)_{\text{u32}} \bmod (2^{31} - 1)\right) \tag{3}$$

     其中 $\text{seed}_{\text{stream}}(name)$ 为传入 `SeededGenerator` 的正整数种子（无量纲，取值范围 $[1, 2^{31}-1]$），`_job_seed` 为当前整数种子（无量纲），`name` 为随机流名称字符串（例如 `_job_seed = 2086414499` 时，`seeding.stream("drift")` 的种子为 `1110250183`）。构造 `_streams[name] = SeededGenerator(seed)` 存入缓存并返回。
4. **集群作业完成后自动重新拉起命令（`_start_again`、`_run_again`）**：当环境变量 `RASER_CLUSTER_JOB` 非空且本次作业完成了新的计算进展时，读取当前递归深度 `depth = int(os.environ.get("RASER_RESUBMIT_DEPTH", "0"))`：
   - 先遍历等待当前共享结果的外部命令列表：没有 `generation` 键的等待项是旧版本写下的，拉起它会新建一代，所以只打印 `not starting raser <命令>: it waits from before the generations of the views; run it again`，留在列表里不动；其余的，若 `depth >= _WAITING_DEPTH`（`8` 层），打印 `not starting raser <命令>: <深度> starts deep`；否则调用 `_run_again` 拉起该外部命令，成功后将其从等待列表移除；
   - 再检查本实验待续跑命令（未启用 `RASER_SUBMIT_QUEUE` 时记录）：若 `depth` 已达到链的片数，打印 `not starting the command again: <深度> starts deep, ...` 并返回；否则调用 `_run_again` 重新拉起本实验命令以提交等待上游完成的下游作业；
   - `_run_again(words, cwd, depth, project, env_overrides=None)` 打印 `starting the command again: raser <命令>`，将子进程环境变量 `RASER_RESUBMIT_DEPTH` 设为 `str(depth + 1)` 并应用项目与调度环境快照，在 `cwd` 下最多尝试 `_STARTS = 4` 次（相邻两次间隔 `time.sleep(_PAUSE)` 即 `30` $\text{s}$）；返回码为 `0` 立即返回 `True`，返回码为 `86`（受理状态未知）立即停止并返回 `False`，`4` 次均失败则打印失败提示并返回 `False`（完整分支与恢复说明见 [作业与集群（`lifecycle/jobs`）](jobs.md)）。

## 软件实现

### 源文件分工

- `src/raser/lifecycle/experiment.py`：实验基类 `Experiment` 与器件槽位 `Slot`。
- `src/raser/lifecycle/new.py`：实现 `raser new --from` 从内置模板复制新 project。
- `src/raser/lifecycle/workflow.py`：提供并发占用退出异常 `Running`；实现公共运行选项注册 `run_arguments`、分段 `config.json` 只读解析与“段.键”设置校验、扫描点展开与参数树共享、节点指纹计算、参数表节点与一代视图 `.views/<代>/` 的新建、链接、发布（`.views/current`）与退役、旧版布局接管、`run.json` 明文 `job_seeds` 记录、共享场节点准备、多扫描点本地与集群作业调度，以及集群自动续跑 `_start_again`/`_run_again`。运行期间，`device_file_of_run()` 提供本次使用的器件 JSON 路径。
- `src/raser/lifecycle/nodes.py`：实现确定性规范 JSON 序列化、点名数值无损格式化（`number_text`）、节点指纹计算（`node_of`）、基于 `numpy.random.SeedSequence` 的透明非加密正 31 位种子派生（`_derive_seed`、`job_seed`、`stage_seed`、`slice_seed`）、节点锁与目录生命周期管理（`start`、`finish`、`found`）。
- `src/raser/supports/seeding.py`：维护模块级当前种子 `_job_seed`、重置计数 `_reset_count` 与命名随机流字典 `_streams`；提供 `as_positive_seed`、`current_seed`、`reset_count`、`derive_seed`、`event_seed`、`subprocess_seed`、`generator_for_seed` 与 64 位 NumPy 生成器封装 `SeededGenerator`（不依赖 PyROOT），经 `numpy.random.SeedSequence` 派生 $[1, 2^{63}-1]$ 事例与子过程种子；提供 `seed_generators(seed)` 校验 $[1, 2^{32}-1]$ 并写入 `_job_seed`、递增 `_reset_count` 及清空流缓存，提供 `stream(name)` 经 `numpy.random.SeedSequence` 派生 $[1, 2^{31}-1]$ 种子并缓存独立的 `SeededGenerator` 实例。
- `src/raser/cli/raser.py`：定义 `raser` 命令行入口 `main` 与参数解析器 `build_parser`，维护子命令映射表 `APPLICATIONS` 与八个环节短别名表 `SHORT`；提供 `_experiment_arguments` 在含 `config.json` 的实验文件夹根目录下自动补全命令词与器件名，并将顶层 `-b`/`-t` 全局选项归并至子命令参数。

### 核心数据结构

| 数据结构与字段 | 类型与默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| 实验基类与实验子类 | Python 类 | 无 | `raser_bench`、`raser_app` 及用户自定义实验继承的基类，声明实验包含的环节、器件清单、各器件角色（如被测器件、参考器件），通过包入口点 `raser.experiments` 按名字注册（见[架构总纲](../architecture.md#实验是-python-类)） |
| `Experiment` 的类属性 | `name`（命令词）、`stages`（环节）、`devices`（槽位名 → `Slot`，按实验里的顺序）、`components`、`application`（默认 `False`）、`tools`（命令词 → 模块名，默认空） | 无 | `tools` 的每一项是实验自带、不走工作流的命令：`raser <实验> <命令词> …` 由该模块的 `parser()` 解析其余参数、`main(kwargs)` 执行，不读 `config.json`，不接受 `-b`、`-t`；只有一个被测槽位的实验，槽位名是 `Device`；槽位名只用字母、数字、`_`、`-`；`application` 为 `True` 时输出放在 `./<名字>/`，命令不带器件：有被测槽位时被测器件取 `config.json` 的 `device`，缺这一项时在任何作业开始前报 `config.json has no device`；槽位全是参考槽位时不读 `device`，每个槽位读自己的器件文件；否则输出放在 `./<器件>/<名字>/` |
| `Slot(role, device, positions, direct_edep)` | `role` 为 `"tested"`（默认）或 `"reference"`；`device` 默认 `None`；`positions` 默认 `()`；`direct_edep` 默认 `False` | 无 | 被测槽位由命令行或 `config.json` 给的器件占用，不写 `device`；参考槽位必须写 `device`；测试至少有一个被测槽位，应用可以全是参考槽位；`positions` 是这块器件占的各个位置，不写时只有一个位置、名字同槽位；一个位置名只能出现在一个槽位里，否则报 `<实验>: the position <位置> is in the slots <槽位> and <槽位>; a position is in one slot`；`direct_edep = True` 的槽位只记录 `deposit` 里的沉积能量，没有 `field`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction` 环节，也没有 `field.<槽位>.*` 设置；它的器件文件也必须写 `"direct_edep": true`。核对的是 `config.json` 的设置写进器件文件之后的样子，单器件实验的隐式槽位 `Device` 也核对；文件里 `direct_edep` 只能是 `true`，写成 `1`、`"true"`、`false` 等其他值时报 `the device <器件> of the slot <槽位> has direct_edep = <值>; when present, direct_edep must be written as true`，与声明不一致时报 `the slot <槽位> is declared with direct_edep=…, its device <器件> has direct_edep=…`，都在任何作业开始前 |
| `Chain.validate` | `(options, files, left_out) -> None` 或 `None`（默认） | 无 | 实验自己的检查：全部要跑的扫描点的设置和文件都定下来后、任何作业开始前，对每个点调用一次，传入这个点完整的设置和文件（含下游环节读的组件），`left_out` 为空集合；抛异常即拒绝，这次命令一个作业也不启动 |
| `Running` | `SystemExit` 子类 | 无 | 目标锁文件已被另一进程持有时抛出的并发占用退出异常 |
| `seeding._job_seed` | `int \| None`，默认 `None` | 无 | 当前由 `seed_generators` 写入的整数随机种子（`seed_generators` 接受 $[1, 2^{32}-1]$，由 lifecycle 传入的作业/环节种子位于 $[1, 2^{31}-1]$；经 `current_seed()` 读取） |
| `seeding._reset_count` | `int`，默认 `0` | 无 | `seed_generators` 重置全局生成器的累计次数（经 `reset_count()` 读取） |
| `seeding._streams` | `dict[str, SeededGenerator]`，默认 `{}` | 无 | 当前作业或环节内按流名 `name` 缓存的独立 `SeededGenerator` 实例字典 |
| `seeding.SeededGenerator` | 封装 `np.random.Generator`（属性 `seed`、`rng`） | 无 | 由 `generator_for_seed(seed)` 构造的 64 位子过程随机数生成器封装（`seed` 为 $[1, 2^{63}-1]$ 正整数或 `None`），提供 `Rndm`、`Uniform`、`Gaus`、`Binomial`、`Integer`、`Landau` |

## 接口

### 命令行选项与配置分段

使用者在命令行与 `config.json` 中能设的公共运行选项和配置分段如下表所示；表外的运行控制参数（如派生种子模数、集群自动续跑重试次数 `_STARTS`、重试间隔 `_PAUSE`、外部等待递归深度上限 `_WAITING_DEPTH`）都写死在代码里。

| 选项或配置段 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `--version`（顶层位置） | 无 | 无 | 打印当前 `raser` 版本号并退出 |
| `-h`, `--help` | 无 | 无 | 打印顶层或子命令的帮助信息并退出 |
| `-b`, `--batch`（顶层位置） | `0` | 档（`8000 MB`/档） | 可连写累计计数（如 `-b`、`-bb`、`-bbb`）；计数非 `0` 时开启集群提交，并将内存档位更新为 `max(-mem, b 的个数)` |
| `-t`, `--test`（顶层位置） | `False` | 无 | 与 `-b` 联用时生效（`-b` 写在子命令前后都算）：将 `dry_run` 设为 `True`，只检查并预览提交信息；不带 `-b` 单独给出时报错退出 |
| `raser new --from <模板> <路径>` | 无（必选参数） | 无 | 将内置模板 `<模板>` 整个复制为 `<路径>` 下的新 project，带完整 `config.json`，之后与模板各自独立；`<路径>` 已存在时报错退出，`<模板>` 不是内置模板时报错退出并列出全部内置模板名：`raser new --from <模板>: no such built-in template; the templates are <全部模板名>`，与实验命令只写名字时的报错不是同一句 |
| `-s`, `--jobs <整数>` | `None`（按 `1` 处理；无参数 `raser analysis` 仅分析已完成上游时不新建作业） | 个 | 指定每个扫描点并行运行的作业数，作业号为 `0` 至 `<整数>-1` |
| `--seed <整数>` | `None`（前七环节以启动时间命名目录并由 `secrets.randbits(31)` 选主种子；`raser analysis` 仅分析已完成上游时不抽种子） | 无 | 指定整数随机种子（合法范围 $[0, 2^{63}-1]$，即 `0` 至 `9223372036854775807`；负数或超上限在参数解析时报错拒绝），按参数树确定性派生各作业与各环节的子种子并使结果可重复 |
| `--dry-run` | `False` | 无 | 只打印将要运行的扫描点、环节和作业状态，打印完即返回 |
| `-b`, `--batch`（子命令位置） | `False` | 无 | 将待运行作业提交到集群队列运行 |
| `-mem <档位>` | `1` | `8000 MB` | 集群模式下每个作业申请的内存档位（未设 `RASER_CLUSTER_MEMORY_MB` 时实际申请 `8000 * <档位>` $\text{MB}$），须为正整数；传入非正整数（含与全局 `-b` 联用或已设 `RASER_CLUSTER_MEMORY_MB`）时报错 `ValueError: Indexed job memory level must be positive` |
| `config.json`: `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 八个环节段 | 依实验类与内置模板而定 | 依各段键而定 | 按八个环节分段写出本次运行用到的全部设置；运行用到的每个设置均来自对应环节段（各环节段的键定义见 [仿真链与环节入口（`stages`）](../stages/README.md) 各页） |

### 读写的文件与目录

- **`<实验文件夹>/config.json`**：实验分段配置文件，按 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 八个环节分段记录完整设置；可扫描环节段里键写单值是固定取值，写列表是扫描取值；普通命令只读这个文件，不改写它。
- **`<实验文件夹>/nodes/table/<节点号>/points.json`**：参数表 JSON 文件，每次运行时由程序从 `config.json` 算出，一行一个这次要的扫描点（多器件时是各器件取值的每种组合），记录各扫描轴的取值以及每个环节所用的节点号；点做完 `analysis` 后，这一代发布时表里该点还记下它的 `analysis` 节点号，表因此改写成新节点、`.views/<代>/points.json` 改链到它；`raser status` 不读它，而是按 `config.json` 和 `runs/` 数作业。
- **`<实验文件夹>/nodes/<环节>/<节点号>/` 与 `<器件 project>/field/nodes/<节点号>/`**：按输入指纹命名的节点目录（写到一半时带 `.part` 后缀，写完后改为正式名字，每个节点单独加锁），存放该环节写出的数据文件（如 HDF5 文件与本环节图像，具体格式见 [仿真链与环节入口（`stages`）](../stages/README.md) 与 `docs/cn/core/` 各页）以及一份 `node.json`。`node.json` 原样记录决定节点指纹的四项输入（本环节用到的设置值、组件文件中用到的部分、上游各节点号、本环节的实际整数种子 `inputs.seed`），并在 `job` 下明文记下作业号 `index`、主种子 `master_seed`、实际使用的整数种子 `seed` 及运行标签 `run`，另记代码版本和运行状态。
- 不扫描时，直接从 `<实验>/<环节>/` 查看结果，例如 `trigger/plots/trigger_amplitude.png` 和 `analysis/result.json`。扫描时，各点的环节位于 `points/<点名>/<环节>/`，例如 `points/voltage_100/current/`。只有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。共享场和每个点的分析都不分作业。多槽位保留环节名中的槽位，例如 `reconstruction.front1`。
- 每次运行在 `.views/` 下新建一代视图。程序在 `runs/latest.lock` 保护下核对种子标签、所有点的作业及所需的分析结果，再原子替换 `.views/current`。参数表、各环节和扫描目录共用这个指针。只运行到中间环节、运行失败或作业尚未完成时，已发布的结果保持不变。文件系统不支持加锁时，程序停止发布并报错。 切换后即使清理旧链接失败，读者仍然读取新一代的结果。
- **`<实验文件夹>/nodes/across/<节点号>/`**：跨扫描点的统计与趋势图所在的节点，一代视图里的 `analysis` 指向它；有 `analysis` 节点的点不到两个或分析不把各点并排时没有。
- **`<实验文件夹>/runs/<点名>/<种子标签>/`** 与 **`<器件 project>/field/runs/<点名>/`**：运行记录，每次不同提交按代号或运行标识写入各自的 `run.<代>.json` 或 `run.<run_id>.json` 并让 `run.json` 软链接指向最新的一份（含主种子 `seed`、各作业/各环节实际整数种子表 `job_seeds` 及这次运行的那一代 `generation` 或 `run_id`）与 `batch/`，删掉不丢结果，节点照常复用（独立离屏预览存在 `nodes/deposit_vis/<节点号>/` 中）。器件与组件字典（`files`）随该运行记录冻结在对应的 `run.<代>.json` / `run.<run_id>.json`（由 `run.json` 指向）中，作业执行时直接从中读取，不另从环节节点获取。

### `config.json` 的格式

`config.json` 随 project 而来：`raser new --from <模板> <路径>` 和只写名字的首次运行都把模板里每个实验的 `config.json` 一起复制过来。每一段有哪些键、各是什么意思，见[仿真链与环节入口（`stages`）](../stages/README.md#设置)的设置表和各环节的页面。

`config.json` 是一个 JSON 对象。顶层的键分三组：

| 键 | 类型 | 含义 |
| --- | --- | --- |
| `workflow` | 字符串 | 实验的命令词，例如 `"signal"` |
| `device` | 字符串 | 器件名或路径（按 `is_path_input` 判，`sub/x` 是名字，`./sub/x.json` 是路径，相对路径相对实验目录）；不带器件的应用没有这一项 |
| `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` | 对象 | 八个环节各一段，写这个环节的全部设置；实验在某段没有设置（该段没有键也没有槽位，即使实验跑这个环节，如 `tct` 的 `current`、`analysis`）时，这一段写空对象 `{}` 或省略，写成别的值（非空对象、`null`、列表、数字、字符串）时报 `ValueError: <路径>: <实验> has no settings for <段>; <段> in config.json must be an empty object {}` |
| `names` | 对象 | 给长地址起的短名：“段.键”或“段.槽位.键” → 短名，例如 `{"readout.amplifier": "amp"}`；点名里用短名（`amp_SantaCruz`），段里写扫描或点名时两种写法都认 |

内置模板 `HPK-Si-PiN` 的 `signal/config.json` 中的部分设置：

```json
{
  "workflow": "signal",
  "device": "HPK-Si-PiN",
  "field": {"voltage": 200.0, "irradiation_flux": null},
  "deposit": {
    "g4setup": {"name": "device_alone", "source": "decay/Sr90"},
    "events_per_job": 200, "generated_per_job": null, "generated_limit": 10000000,
    "edep_min": null, "edep_max": null, "fano": true, "plots": 100
  },
  "current": {"plots": 100},
  "readout": {"amplifier": "SantaCruz+Gali52+Termination50", "sheet_resistance": null},
  "digitizer": {
    "device": "MXR608A", "sampling_rate_GSps": 16,
    "full_scale_V": 0.04, "offset_V": -0.01, "plots": 100
  },
  "trigger": {
    "device": null, "mode": "edge", "source": "CH1",
    "slope": "falling", "level_V": -0.002, "channels": null
  },
  "reconstruction": {
    "threshold": 10.0, "amplitude_threshold": 10.0,
    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9], "edge": null
  },
  "analysis": {},
  "names": {}
}
```

读写规则：

1. **一个设置只有一种给法**：`config.json` 是实验设置的唯一来源。在 `config.json` 的环节段里，键写单个值就是固定取值，写列表就是扫描取值；普通命令只读这个文件，不改写它，之后不带选项的命令照常用这些值。链上的设置没有各自单独的命令行选项；独立预览选项（如 `readout --draw network` 的 `--at`、`--set`）不进 `config.json`，也不转发到作业。
2. **两类设置**：`field`、`deposit`、`current`、`readout` 四段的设置定的是测什么，叫物理参数；`digitizer`、`trigger`、`reconstruction`、`analysis` 四段的设置定的是测到的事例怎么分析，叫分析参数。物理参数多给一个值就是多一组实验：它在段里写成列表就是扫描，每个取值一个点，例如 `"field": {"voltage": [100, 200]}`，点名按取值起（`voltage_100`、`voltage_200`）。分析参数不扫描：它的列表就是这个参数自己的值，例如 `reconstruction.fractions`，不是扫描。想换一个分析参数，直接修改 `config.json` 里的值、带上同一个 `--seed` 再跑一次，常规情况下已经测到的事例照常复用，只重做分析这几环；例外是启用[惰性预筛](../bench/timeres.md#惰性预筛)的 `timeres`，修改 `digitizer.dut` 或 `trigger` 设置会同时重算 `current.ref`、`readout.ref` 与 `digitizer.ref`，扫描 `dut` 物理参数时各扫描点也不再共用同一个 `ref` 节点；不给 `--seed` 时，涉及前七个环节的命令每次都会新抽主种子，若前七个环节已完成而只需执行第 8 环节，直接运行 `raser analysis [路径]`（不带 `-s`/`--seed`/`-b`/`-mem`）会汇总全部已完成作业而不新抽种子（见[统计分析环节](../stages/analysis.md)）。物理参数要固定一个值，就写单值；要扫描多个值，就写成列表。
3. **取消扫描与改回设置**：把扫描着的键在 `config.json` 里从列表改回单个值，扫描结束。不做扫描的实验只有一个点，叫 `default`；有扫描时没有 `default` 这个点。扫描结束或换了扫描的取值后，新的一代视图里只有这次要的点，`.views/current` 改指它之后旧的点就看不到了，节点留着。设置一直留在 `config.json` 里，没有“撤销”这个操作；要改回去，直接把原来的值写回 `config.json`。
4. **组件里的键**：段里选组件的键叫槽位，例如 `deposit.g4setup`、`digitizer.device`；器件是 `field.device`。槽位缺了或为 `null` 时命令在作业开始前报错，例如 `ValueError: config.json has no deposit.g4setup: it names the g4setup of the experiment`；只有环节页写明可以为 `null` 的槽位例外，它为 `null` 时不读组件文件，例如 `trigger.device` 为 `null` 表示用示波器自己的触发，条件由 `trigger` 段的其他键给出（见[触发环节（`stages/trigger`）](../stages/trigger.md)）。数字化环节按每个槽位选值之后的满量程和量程中心判断（槽位键逐键覆盖共用的 `digitizer.full_scale_V`、`digitizer.offset_V`）：两者都为 `null` 时，真实设备由采样数据确定量程（见[数字化环节](../stages/digitizer.md)）。放射源由装置文件的 `source` 块用名字指定（`"source": {"name": "decay/Sr90", ...}`），`config.json` 不写源时就用它；把 `g4setup` 写成 `"g4setup": {"name": "device_alone", "source": "decay/Am241"}` 即换成另一个源。组件文件内部的一个键在 `config.json` 里按“段.槽位.键”写进槽位的对象，和组件名并列：例如 `"g4setup": {"name": "device_alone", "source": {"par_radius": 1000}}` 改的是放射源文件里的 `par_radius`（源圆盘半径，$\mu\text{m}$），源仍是装置写的那个，只换掉它的 `par_radius`；源的名字和源里的键都给时，写成 `"source": {"name": "decay/Am241", "par_radius": 1000}`；扫描它时把取值写成列表，点名取地址的末两段（`source.par_radius_1000`）。给槽位换一个组件（把 `deposit.g4setup` 写成 `"time_resolution"`）时，原来写在对象里的键一并去掉，源也回到新装置自己写的那个。地址既不是设置、也不在某个槽位下面时，命令报错并列出该段全部设置。组件里本身是列表的键不能这样覆盖：给它列表时在任何作业开始前报 `ValueError: <地址> holds a list in its component file: …`；要改它，把组件文件复制到 project 里改。触发设备的 `slope` 和 `level_V` 省略时使用组件值，显式填写 `null` 时由波形决定。按槽位指定时，程序保留整个对象和其中的 `null` 值。每个对象须覆盖全部槽位，不能多写或遗漏。硅器件可以在 `field.device.srh_lifetime` 下分别扫描 `tau_n` 和 `tau_p`，即使器件文件省略了这两项。程序在启动作业前检查各组寿命。[场求解](../stages/field.md)给出了示例。
5. **每个环节读自己的段**：环节运行时拿到的是自己那一段的设置，所以 `deposit.plots` 和 `current.plots` 是两个设置。
6. **缺键与多余的键**：段里没写的键等于 `null`；环节要用它的值而它是 `null` 时报错，指出缺的“段.键”，例如 `ValueError: config.json has no deposit.generated_limit`，在任何作业开始前报出；用不到的键缺了不报错。段里有环节不认识的键会报错，例如 `config.json: no current.plot; the settings of current are plots`；顶层出现上表以外的键也报错。环节页写明的可选键（如独立 `field` 实验的 `field.bandgap_narrowing`）例外：省略即不存在，和写 `null` 含义不同。只交给为别的实验补算的运行的设置（如 `field.own`）不是配置键，写进 `config.json` 同样按不认识的键报错。程序写 `config.json` 时按上表的顺序写出全部八段，每个键都写出来，没有设置的段写 `{}`；可选键在键存在时写出（含显式 `null`），省略时不补出。
7. **`null` 是一个取值**：表里写明“`null` 时取……”的键（如 `field.voltage` 取器件文件里的偏压）写 `null` 就按表里说的取值。
