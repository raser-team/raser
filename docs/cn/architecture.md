# 架构总纲

本页说明 RASER 的源码布局、实验类机制、project 与配置、结果怎么存放、八环节仿真链、组件与物理模型，以及资产放在哪。文件格式、字段、单位与选项细节分别见 [stages/README.md](stages/README.md)、[lifecycle/experiments.md](lifecycle/experiments.md)、[core/model.md](core/model.md) 与 [components/device.md](components/device.md) 等各页。

## 布局

```text
src/
├── raser/        # 库本体：core、stages、lifecycle、components、templates、cli、supports，以及供继承的实验基类
├── raser_bench/  # 测试类：signal、timeres、tct、telescope
└── raser_app/    # 应用类：bmos、cflm、hbf、pimg
```

`raser/templates/` 是内置模板：配好的 project，随包安装（见[实验、扫描点与种子](lifecycle/experiments.md)）。用户的 project 在运行命令的目录里，例如一个专门放结果的空目录 `work/`。

```mermaid
flowchart TD
    BENCH["raser_bench<br/>signal, timeres, tct, telescope"] --> RASER
    APP["raser_app<br/>bmos, cflm, hbf, pimg"] --> RASER

    subgraph RASER["raser（库本体与实验基类）"]
        direction TB
        CLI["cli"] --> STAGES["stages"]
        CLI --> LIFECYCLE["lifecycle"]
        STAGES --> LIFECYCLE
        STAGES --> CORE["core<br/>analysis → reconstruction → digitizer → readout → current → deposit → field → device → model"]
        STAGES --> COMPONENTS["components"]
        LIFECYCLE --> CORE
        LIFECYCLE --> COMPONENTS
        CORE --> SUPPORTS["supports"]
        COMPONENTS --> SUPPORTS
        LIFECYCLE --> SUPPORTS
        STAGES --> SUPPORTS
        CLI --> SUPPORTS
    end
```

- **一个分发**：`pip install raser` 同时装上 `raser`、`raser_bench`、`raser_app` 三个包。主包安装纯 Python 核心、DEVSIM 与 Gmsh（Linux `aarch64` 平台除外）；Geant4 输运经可选依赖 `raser[geant4]`（`g4ppyy`）启用，`ngspice` 是外部可执行程序，两者都是可选高级扩展。
- **依赖单向**：`raser_bench`、`raser_app` 导入 `raser`；`raser` 只含库和机制，具体的测试和应用都在两个平行包里。分层由 `pyproject.toml` 的 `import-linter` 契约检查。
- **测试与应用全称**：测试类里，`timeres` 是 Time Resolution，`tct` 是 Transient Current Technique；应用类里，`bmos` 是 Beam Monitor Online System（在线束流监测系统），`cflm` 是 CEPC Fast Luminosity Monitor，`hbf` 是 Hydrogen–Boron Fusion（p–¹¹B，氢硼聚变），`pimg` 是 Proton Imaging（质子成像）。

## 实验是 Python 类

- **继承实验基类**：每个测试或应用是一个继承 `raser` 实验基类的 Python 类。类里写明它由哪些环节组成、有哪些器件、各器件是什么角色（例如被测器件、参考器件）。类里不写设置的取值：取值只来自实验文件夹的 `config.json`，内置模板里的 `config.json` 就是各实验的起点；代码不留默认值，`config.json` 缺了要用的键就报错，并指出缺的是哪个“段.键”。
- **被测器件是主体**：命令行给的器件替换的是被测器件。例如 `telescope` 默认用 `TAICHU3` 做参考层，中间放两块被测器件，命令行给的器件把这两块都换掉。
- **测试类的输出**：放在器件的 project 下，即 `./<器件>/<测试>/`，同一块器件的各种测试结果放在一起。
- **应用类的输出**：放在 `./<应用>/` 下，器件可以是扫描轴（可以有多个器件轴），用来比较不同器件放上去的结果。全是参考槽位的应用，`config.json` 不写顶层 `device`，每个槽位读自己的器件文件。
- **自定义实验注册**：用户自己的测试或应用就是写一个这样的类，按名字注册，与官方的 `raser_bench`、`raser_app` 一样放在自己的包里，在包的 `pyproject.toml` 里用入口点登记，每行一个实验，名字就是命令词：

  ```toml
  [project.entry-points."raser.experiments"]
  my-scan = "mypackage.experiments:MyScan"
  ```

  装好这个包后，`raser my-scan` 就能用。名字和环节名、短命令、`status`、`new`、`model`、`device` 或其他已注册实验重名时报错。

## project

- **project**：一个器件文件夹或一个应用文件夹。只写名字的命令用当前目录下的 `./<名字>/`。
- **内置模板**：每个内置模板是一个配好的 project，例如 `HPK-Si-PiN`（下有 `signal/`、`timeres/` 等，每个带一份完整的 `config.json`）、`bmos`。模板随包安装；只写名字运行而当前目录下还没有这个 project 时，先把同名模板复制成 `./<名字>/` 再运行，之后一直用这份副本。
- **分段配置文件**：每个实验文件夹里的 `config.json` 写全这次运行用的设置，按环节分段（`field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 各一段），命令只读这个文件，不改写它。环节段里，键写单个值是固定取值，写列表是扫描取值（按笛卡尔积展开成扫描点）；分析段（`digitizer`、`trigger`、`reconstruction`、`analysis` 等非扫描段）里的列表仍是参数自身值，不是扫描。运行用到的每个设置都来自配置文件，八段在文件里都写全；页面上的示例只摘和那一页有关的段。
- **新建 project**：`raser new --from <模板> <路径>` 把内置模板整个复制成另一个名字的 project，配置是完整的，之后和模板互不影响。例如 `raser new --from HPK-Si-PiN my-PiN`。
- **引用器件与组件**：自己的器件写成 `<project>/components/device/<名字>.json`（格式见[器件定义](components/device.md)），其他组件也放在 `<project>/components/` 下；只写名字时先找这里，再到内置组件库里找，同名时 project 里的优先。
- **组件槽位**：段里选组件的键是槽位，例如 `deposit.g4setup`、`deposit.laser`、`readout.amplifier`、`digitizer.device`。槽位写成组件名字符串，或写成带 `name` 的对象，对象里其余的键覆盖组件文件里的同名键：`"laser": {"name": "PIL037_top_SiC", "fz_rel": 0.5}`。在 `config.json` 里按“段.槽位.键”寻址，例如把 `deposit.laser` 下的 `fz_rel` 写成 `[0.1, 0.5]` 扫描，或把 `digitizer.device` 下的 `bits` 写成 `12`；`readout.amplifier` 由几级串成，地址再加一层级名，例如 `readout.amplifier.SantaCruz.R1`。
- **换组件就是换整套**：把槽位写成组件名字符串（或组件名列表，如 `["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]` 扫描多个组件）时，槽位整个换成那个组件文件；要同时覆盖内部键，就把该槽位写成带 `name` 的对象，例如 `"laser": {"name": "LA01IR_top_Si", "fz_rel": 0.3}`（扫描槽位组件名列表时不能同时在对象里写内部键覆盖）。要让换上的组件带着别的取值，就另写一个组件文件放进 project，或在 `config.json` 里给它写整套对象。

配置合并、扫描点展开与作业调度的细节见 [lifecycle/experiments.md](lifecycle/experiments.md) 和 [lifecycle/jobs.md](lifecycle/jobs.md)。

## 结果

一个实验的结果分两层存：底下是按内容存放的节点，上面是给人按扫描点看的视图。参数和结果靠指纹对应，不靠文件夹的名字。结果文件都在节点里。节点之外有设置文件 `config.json`、各环节和扫描点的软链接（参数表 `points.json` 也是链接，表本身是节点），以及运行记录 `runs/`：每跑一次命令，运行记录记下命令、种子、选项、作业数和各作业的日志；删掉不丢结果，下次照样复用节点。常规 Geant4 作业把几何与径迹图保存在 `deposit` 节点里，静态布局预览保存在 `deposit_vis` 节点里，两者都位于节点内的 `plots/g4_geometry.png`。结果存在 project 自己的文件夹里，和 SWB 的 project 一样。

```text
./HPK-Si-PiN/                      # 器件 project
├── field/                            # 这块器件的场，各实验共用
│   ├── points.json                   # 参数表：点名 → 偏压、辐照注量、场模式，和节点号
│   ├── points/                       # 视图，全是软链接
│   │   └── voltage_200 -> ../nodes/<节点号>
│   ├── nodes/<节点号>/                # 节点
│   └── runs/<点名>/                  # 运行记录；场不分种子
└── signal/                           # 一个实验
    ├── config.json                   # 设置，按环节分段
    ├── points.json -> .views/current/points.json
    ├── analysis -> .views/current/analysis
    ├── nodes/                        # 节点，按环节分开；结果文件都在这里
    │   ├── deposit/<节点号>/          #   这一环节写出的文件，加一份 node.json
    │   ├── deposit_vis/<节点号>/      #   静态布局预览 plots/g4_geometry.png，加一份 node.json
    │   ├── current/<节点号>/
    │   ├── …
    │   ├── across/<节点号>/          #   跨点的统计和趋势图
    │   └── table/<节点号>/           #   一次运行的参数表 points.json
    ├── points -> .views/current/points
    │   ├── voltage_100/
    │   │   ├── field/
    │   │   ├── deposit/plots/
    │   │   ├── trigger/plots/
    │   │   └── analysis/plots/
    │   └── voltage_200/
    ├── .views/
    │   ├── current -> .seed_1.20261210_120000_3fa2c1
    │   ├── .seed_1 -> .seed_1.20261210_120000_3fa2c1
    │   └── .seed_1.20261210_120000_3fa2c1/
    │       ├── points.json -> ../../nodes/table/<节点号>/points.json
    │       ├── analysis -> ../../nodes/across/<节点号>
    │       └── points/
    └── runs/                         # 运行记录，每个点每个种子标签一个文件夹
        ├── latest.lock               #   视图锁
        └── voltage_100/seed_1/
            ├── run.json              #   命令、种子、选项、作业数、这次运行的那一代视图
            └── batch/                #   每个作业的日志、作业锁、完成标记和集群提交记录
```

### 节点

一个环节在一组输入下算出的一份结果是一个节点。`deposit` 到 `reconstruction` 按作业算，一个扫描点跑几个作业，每个环节就有几个节点；`field` 和 `analysis` 一个扫描点一个节点；跨点的统计是 `across` 节点，输入是有 `analysis` 节点的各点的点名、扫描取值和 `analysis` 节点号，按参数表里点的顺序排列。节点的输入有四样：

- 这个环节用到的设置值；
- 组件文件里它用到的那一部分；
- 上游各节点的节点号；`analysis` 的上游是这个点各作业的节点，所以它的指纹记下了它统计了哪些作业；
- 测量环节（deposit、current）的种子，以及 readout（NGspice 噪声）、digitizer（时钟相位、孔径抖动）自己的种子。这些种子构成确定性参数树：由主种子（`--seed`）、作业号、环节名以及走到本环节为止实际读过的扫描参数共同派生，不用点名，规则见 [lifecycle/experiments.md](lifecycle/experiments.md#种子)。

对这些输入取指纹，指纹就是节点号。节点文件夹里的 `node.json` 把输入原样记下来；代码版本和运行状态也记在里面，但不进指纹。器件的场同样是节点，存在 `./<器件>/field/nodes/` 下，被这块器件的各个实验引用；`./<器件>/field/points/` 是给人看的视图，按偏压、辐照注量和场模式起点名，规则见 [stages/field.md](stages/field.md)。

### 参数表

每次运行时，程序从 `config.json` 算出这次运行的参数表 `points.json`：一行一个这次要的扫描点（多器件实验含交叉组合的每一个），写着各扫描轴的取值，以及每个环节用的节点号。表本身存成节点 `nodes/table/<节点号>/points.json`，节点号由表的内容定；这次运行的那一代视图里的 `points.json` 链接到它，`<实验>/points.json` 再经 `.views/current` 链到最近一次完整运行的那一张。`raser status` 不读这张表，它按 `config.json` 和 `runs/` 里的运行记录逐环节数作业，见 [lifecycle/slices.md](lifecycle/slices.md)。

### 视图

不扫描时，直接从 `<实验>/<环节>/` 查看结果，例如 `trigger/plots/trigger_amplitude.png` 和 `analysis/result.json`。扫描时，各点的环节位于 `points/<点名>/<环节>/`，例如 `points/voltage_100/current/`。只有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。共享场和每个点的分析都不分作业。多槽位保留环节名中的槽位，例如 `reconstruction.front1`。

不扫描时，`analysis/` 指向该点的分析节点。扫描时，`points/<点名>/analysis/` 指向各点的分析节点。只有实验汇总多个扫描点时，根目录才有跨点的 `analysis/`，其中 `points.json` 保存统计表，`plots/` 保存趋势图。

每次运行在 `.views/` 下新建一代视图。程序在 `runs/latest.lock` 保护下核对种子标签、所有点的作业及所需的分析结果，再原子替换 `.views/current`。参数表、各环节和扫描目录共用这个指针。只运行到中间环节、运行失败或作业尚未完成时，已发布的结果保持不变。文件系统不支持加锁时，程序停止发布并报错。

`.views/.<种子标签>` 指向该标签当前运行的一代。相同标签再次运行后，旧作业不能再更新视图。切换前程序先撤销上一代的发布资格。切换后，程序删除已被替换且没有指定 `--seed` 的那一代，保留指定种子的各代和未发布的各代。删除视图不会删除节点。

扫描点名包含所有扫描轴的取值，例如 `voltage_100`。作业完成后，程序根据参数表为共用同一节点的其他点建立链接。重新统计已发布的一代时，所有点的分析、跨点汇总和参数表也一起切换。

旧目录在下一次完整运行发布时迁移。程序先保留原有参数表和分析结果，再切换视图。已有的普通文件或目录占用环节入口时，程序会报错并保留原内容。

`runs/` 保存运行记录和作业日志；常规 Geant4 作业与静态布局预览的 `g4_geometry.png` 分别保存在 `nodes/deposit/<节点号>/plots/` 与 `nodes/deposit_vis/<节点号>/plots/`。

独立绘图命令在绘图完成或复用节点后，通过相对软链接展示结果并打印公开路径。读出绘图在 `plots/` 下为每张图建立链接，其他独立绘图节点通过 `plots/` 目录链接展示。图和 `node.json` 仍保存在指纹节点中。

### 复用

指纹相同就复用，不管它是在哪个点、哪次运行里算出来的。扫描只影响下游的设置时，上游节点在各点之间共用。节点只增不减：把设置改回去再跑，新的一代视图指回原来的节点，不用重算。

### 加锁

每个节点单独加锁。写到一半的节点带 `.part` 后缀，写完才改成正式的名字，中断不会留下半份结果。

### 过期

代码版本和节点记录的不一致时，只给一条提示，结果照常复用。

### 例子

在 signal 上同时扫两件事：`field.voltage=100,200`，和 readout 里一个电阻的两档取值。

| 环节 | 节点数 | 原因 |
| --- | --- | --- |
| deposit、current | 2 | 换偏压是重新测，两档偏压各测各的；电阻只有 readout 读，两档电阻共用这两个节点 |
| readout 及以后 | 4 | 两档偏压乘两档电阻 |

之后把每个作业的事例数从 20 改成 40：所有指纹都变了，全部算成新节点，旧节点留着。再改回 20 时，视图指回旧节点，一个都不用重算。

把每点的作业数从 `-s 3` 改成 `-s 5`（同一个 `--seed`）：作业 0、1、2 的种子不变，它们的节点照常复用，只新算作业 3、4；`analysis` 统计的作业变了，每个点的 `analysis` 算成新节点，跨点统计也算成新的 `across` 节点，`<实验>/analysis` 改指过去，旧节点留着。

## 链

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

八个环节依次是 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`，地位相同。每个环节本身是完整的工作流，可以单独跑，也可以从后往前拼起来跑；命令和参数由各环节自己管理，交给 `cli` 分发：

1. `field`：算器件里的电场、权重场、IV/CV。
2. `deposit`：用 Geant4 算粒子沉积的能量。
3. `current`：让载流子在场中漂移，算电极上的感应电流。
4. `readout`：把电流送进器件等效电路和前端放大器，得到波形。
5. `digitizer`：按示波器或数字化板的采样和量化把波形变成数字波形。
6. `trigger`：按真实触发设备的条件决定记录哪些事例。
7. `reconstruction`：从波形里取击中时间和幅度，束流测试里做径迹拟合。
8. `analysis`：统计效率、时间分辨。

- **结果与图像归属**：`analysis` 对整个实验的结果负责，每个扫描点有自己的结果，并在跨点的 `across` 节点里出统计各点、看趋势的图，经 `<实验>/analysis` 查看。每个环节的图放在这个环节自己的输出里。
- **共享场**：同一器件的场是这个器件的资产，放在 `./<器件>/field/`，被它的各个实验共用。
- 硅器件可以分别指定电子和空穴的 SRH 寿命。用户可以扫描其中一种，也可以组合两组取值。场求解器按每对寿命分别保存场和 I–V，并在结果中注明实际取值。用户可以选用器件说明中的拟合值，普通仿真不读取实测曲线。载流子漂移时的衰减寿命仍由输运设置决定。
- **过期提示与节点指纹**：过期判断只提示，代码版本和节点记录的不一致时给一条提示，已有结果照常复用。每个环节节点的身份由它读到的输入指纹（`node.json`）确定，各扫描点用到的节点号记录在 `points.json` 中。

各环节读写的数据文件与切片依赖规则见 [stages/README.md](stages/README.md) 和 [lifecycle/slices.md](lifecycle/slices.md)。

### 电缆与符合时刻

- **数字化之前**，每个读出位置按实际连接顺序列出器件输出与终端负载之间的元件。每段电缆都是双端口元件，可以位于前放之前、放大级之间或末级之后。同一路可以使用多段电缆。单输出只需指定电缆型号和长度，多输出在本位置内按输出通道区分。原有电缆设置仍表示负载前的一段电缆（沿用原有的末级滤波近似，不含电缆自身热噪声）。`readout` 按同一电路计算信号与各噪声源对输出的贡献，将波形和噪声谱交给 `digitizer`。
- **数字化后按触发脉冲到达时刻判定符合**时，`trigger` 将各路触发电缆的传播延时分别加到本地触发时刻，再比较脉冲到达外部符合器的时刻。模拟电缆的延时已包含在波形中，只计算一次。触发电缆可以改变记录哪些事例，同一事例的采样值和重建时间保持不变。
- **按时间戳配对**时，若各路时钟已同步，且数据在配对截止前到齐，程序使用发送前记录的事例时间戳。数据电缆的传输时间不计入事例时间差。

## 组件

- **组件目录**：组件放在 `raser/components/`，随包安装，只放定义。按类别分文件夹：`device/` 放器件，`source/` 放放射源和束流，`g4setup/` 放 Geant4 装置，`g4macro/` 放 Geant4 可视化宏，`laser/` 放激光与吸收系数表，`afe/` 放前端放大器、端接电路与线缆，`digitizer/` 放采样和量化设置，`trigger/` 放独立触发设备的符合条件（示波器自己的触发条件写在 `config.json` 的 `trigger` 段）。
- **出处与对照**：每个组件注明出处；对应真实器件的组件和实测对照；用户可以把自己的设计放进组件库。
- **几何与网格分离**：器件的几何（各层厚度和材料、电极在哪一面）是器件的固有性质，写在器件文件里，Geant4 用同一份几何。网格属于 `field`：同一个器件可以有几套网格，用哪一套由 `field` 的选项指定。
- **物理模型与算法开关**：物理模型的代码在 `raser.core.model`，每个模型按名字注册；用户自己的模型同样注册。器件文件里按名字选用模型。每个物理算法都带开关。
- **实验装置范式**：每个实验的装置按学术界做这个实验的通用范式搭建。

各组件定义与物理模型公式见 [components/device.md](components/device.md) 等 `components/` 各页和 [core/model.md](core/model.md)。

## 资产

有些结果不属于某一个实验，而是被很多实验反复引用，这类结果叫资产。资产跟着它依赖的东西走：只取决于器件的，放在器件的 project 里；只取决于电路或装置的，各自单立一个文件夹，像器件一样被各实验引用。

| 资产 | 谁算出来 | 取决于什么 | 放在哪 | 谁用 |
| --- | --- | --- | --- | --- |
| 器件参数电路图：结电容、耦合电容、未耗尽层，标上数值 | field | 器件和偏压 | `./<器件>/field/` | readout 接进器件电路 |
| 前端电路图和冲击响应 | readout | 电路和它的参数 | `./afe/<链名>/plots/` | 各实验的 readout |
| 阻性层器件网络的响应：冲击器件上一点时各读出电极的波形 | readout | 器件、方阻和放大器链 | `./<器件>/network/plots/` | 核对阻性层的电荷分配 |
| 放射源的出射分布 | deposit | 源组件、世界材料、出射版本、块大小与块种子 | `<出射缓存根目录>/<源名>/emission/<节点号>/emission.h5`（默认根目录为 `./`） | 带准直孔的核素源按需生成共享出射块，各实验从准直孔出口逐次重放衰变，保留同一衰变的多个粒子和相对时间 |
