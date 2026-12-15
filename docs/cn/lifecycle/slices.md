# 片与重跑

`src/raser/lifecycle/slices.py`、`src/raser/lifecycle/status.py`、`src/raser/lifecycle/workflow.py` 与 `src/raser/stages/chain.py` 管链上各环节之间的依赖、结果的复用和 `raser status`。它承接 [实验、扫描点与种子](experiments.md) 展开的扫描点与分段配置，以及实验类写明的环节组成；链的组装见 [仿真链与环节入口（`stages`）](../stages/README.md)。本模块对每个环节的输入取指纹，决定哪些节点复用、哪些要新算，并在一个作业里按依赖顺序运行各环节。要新算的作业交给 [作业、日志、锁、断点续跑与集群提交](jobs.md) 在本地或集群上跑；写好的节点交给下游环节和 [统计分析环节（`stages/analysis`）](../stages/analysis.md) 读取。

## 行为

### 链上的环节

链上有八个环节，地位相同。每个环节读上游环节写出的结果：

| 环节 | 读哪些环节的结果 |
| --- | --- |
| `field` | 无 |
| `deposit` | 无 |
| `current` | `field`、`deposit` |
| `readout` | `field`、`current` |
| `digitizer` | `readout` |
| `trigger` | `digitizer` |
| `reconstruction` | `trigger` |
| `analysis` | `deposit`、`current`、`reconstruction` |

`field` 和 `deposit` 各自独立，是链的两个根。器件的场是这块器件的资产，放在 `./<器件>/field/`，被这块器件的各个实验共用。

只想跑到链上某一环节时，运行这个环节的命令，例如 `raser readout [路径]`、`raser digitizer [路径]`（`digi`）、`raser trigger [路径]`（`trig`）。程序补上缺的上游，在这个环节停下。命令清单见 [命令行接口（`raser`）](../cli.md)。

### 节点与指纹

一个环节在一组输入下算出的一份结果是一个节点，放在 `<实验>/nodes/<环节>/<节点号>/`。`deposit` 到 `reconstruction` 每个作业一个节点，`field` 和 `analysis` 每个扫描点一个节点；`analysis` 的上游是这个点各作业的节点，它的指纹因此记下了统计了哪些作业。节点的输入有四样：

- 这个环节用到的设置值；
- 组件文件的整文件内容：`.cir` 与线缆 JSON 按文件全部字节算摘要（注释、空白、键顺序都进指纹），其余组件按解析后的内容；Gmsh 场节点另将网格身份（自动生成的 `(generated, M, D)` 或外部文件的 `(external, D)`）纳入输入，缺此身份的旧 Gmsh 场节点不复用；
- 上游各节点的节点号；
- 测量环节（`deposit`、`current`）的种子，以及 `readout`（NGspice 噪声）、`digitizer`（时钟相位、孔径抖动）自己的种子，构成确定性参数树：只由主种子、作业号、环节名以及走到本环节为止实际读过的扫描参数经 `numpy.random.SeedSequence` 派生，且实际整数种子明文记入 `run.json`（`job_seeds`）与 `node.json`（`inputs.seed`、`job.seed`），见[实验、扫描点与种子](experiments.md#种子)。一个作业把本作业各环节的种子一并交给每个环节（`_slice_seeds`），读别的环节文件的环节按这些种子复现它们的抽样。

环节写出的文件格式改过时，它的格式版本 `Slice.version`（大于 `0`）也进输入，并记进 `run.json` 里这个环节读的东西：旧格式的节点不再复用，已跑完的运行原样再跑时这个环节和读它的下游重算，上游照常复用；若旧完成标记里记录的节点号与当前计划节点号不一致，该标记及其下游完成标记一并失效并重算；版本须为不小于 `0` 的整数。标准 `current` 为 `3`（2：能损步按导电边界切开；3：无击中位置也写出空事例文件）。`readout` 为 `5`（2：器件电阻热噪声按器件温度计算；3：噪声谱写入文件供数字化噪声窗使用；4：事例电流 PWL 源省略连续零段冗余零点。版本 5 使用作业内统一的标准窗长）。`digitizer` 为 `6`（满量程与中心分档，自动量程计入纯噪声窗在内的全部采样极值；含各窗口长度的噪声相关与基线 RMS）。`trigger` 为 `2`（自动电平取 3 位有效数字，记录 `mode`、`source` 等属性）。`reconstruction` 在取 `"signal"` 时为 `2`（1：声明了 `reconstruction.hits` 的像素表带二维团簇列；2：阻性层信号表按物理拓扑构簇并写出几何重心列 `cluster_x`/`cluster_y`），取 `"deposit"` 时为 `1`（按槽位能量窗筛选事例），取 `"charge"` 时为 `0`。带准直孔的核素源另通过 `deposit` 的附加输入分别记录出射版本（`emission_version`）与出射块种子流：第 0 块种子由主种子和作业号派生，在同一调用目录下，源、世界材料、版本及块大小一致时，主种子和作业号相同的实验共享出射块，结果在统计上相关，不同作业号各自生成独立的块序列，出射版本与沉积切片版本分别记录。

指纹由这些输入算出，指纹就是节点号。节点文件夹里有这个环节写出的文件和一份 `node.json`。`node.json` 原样记下输入，另记代码版本和运行状态。器件的场同样是节点，存在 `./<器件>/field/` 下。

上游的节点号是下游的输入。一个节点变了，直接或间接读它的环节都得到新节点号，其余环节的节点号保持不变。例如只改 `readout` 段的一个设置：`field`、`deposit`、`current` 的节点照常复用，`readout` 和下游的 `digitizer`、`trigger`、`reconstruction`、`analysis` 算成新节点。

### 复用

指纹相同就复用，不管它是在哪个扫描点、哪次运行里算出来的。原样再跑一次同一条命令（带同一个 `--seed`），已算完的节点直接复用，只算缺的。

节点只增不减。把设置改回去，视图重新指回原来的节点，直接复用。例如把每个作业的事例数从 20 改成 40，全部算成新节点，旧节点留着；再改回 20，视图指回旧节点，全部直接复用。

### 扫描点之间共用节点

在确定性参数树上，上游不读下游扫描参数时，天然在树上共享同一节点（只算一次）；分叉后各分支各自独立派生子种子。若希望连上游也统计独立，换另一个 `--seed` 运行即可。

在 `signal` 上同时在 `config.json` 中扫描两件事：`field.voltage` 写成 `[100, 200]`，和 `readout` 里一个电阻写成两档取值列表。

| 环节 | 节点数 | 原因 |
| --- | --- | --- |
| `deposit` | 1 | `deposit` 不读偏压也不读电阻，两档偏压、两档电阻在参数树上共用同 `1` 个节点与同 `1` 份种子 |
| `current` | 2 | `current` 读 `field` 的偏压但不读 `readout` 电阻，两档偏压各分叉出 `1` 个节点并各自派生子种子；两档电阻共用这两个节点 |
| `readout` 及以后 | 4 | 两档偏压乘两档电阻，各自派生独立的噪声与采样种子 |

每次运行时，程序从 `config.json` 算出这次运行的参数表 `points.json`：一行一个这次要的扫描点，写着各扫描轴的取值，以及每个环节用的节点号。表存成节点 `nodes/table/<节点号>/points.json`，这次运行那一代视图里的 `points.json` 链到它。同一轮命令在给运行记录打上共享片指纹、写参数表与视图链接以及判断下游作业是否就绪开工时，共用同一次共享片就绪快照；作业运行下游环节读取共享场时亦核对与运行记录中该片记下的场节点号一致。

### 视图

每次运行新建一代视图 `<实验>/points/<代>/`，`points/latest` 指向最近一次完整运行的那一代，规则见[架构总纲](../architecture.md#视图)。`<实验>/points/<代>/<点名>/<环节>/` 是一个文件夹，这个点的每个作业在里面有一个以作业号命名的软链接，指向这个作业在这一环节的节点；`field` 和 `analysis` 一个点只有一个节点，`<点名>/field`、`<点名>/analysis` 都是软链接。重新统计已发布的一代时，单点分析、跨点汇总与参数表[一起切换](experiments.md)。一个点的环节由别的点算时（交叉组合的点），程序按参数表补上它的链接。点名按扫描轴的取值起，例如 `voltage_100`，是给人看的入口。每个点都按全部扫描轴的取值起名；不做扫描的实验只有一个点，叫 `default`，有扫描时没有这个点。改了设置或加了扫描轴，点名可能不变，指向的节点会跟着变，参数和结果始终对得上。实验复用已经就绪的共享场时，也会更新场所在 project 的 `field/points`。检查、启动、记录和更新视图时，环节使用同一套[场 project 选择规则](../stages/README.md)。

### `analysis` 统计哪些作业

`analysis` 把一个扫描点上测的是同一件事的已完成作业都统计进来，不论是哪次运行、哪个种子算出来的；带 `.part` 后缀的节点还没写完，不算节点。换一个 `--seed` 再跑一次，是给这个点加统计量。设置分三类：

| 类别 | 例子 | 不同时 |
| --- | --- | --- |
| 物理设置 | 器件、偏压、源、装置、放大器、阈值 | 是另一个测量，不合并 |
| 统计量 | 种子、每个点的作业数、每个作业的事例数 | 合并统计 |
| 只管画图 | `plots` | 合并统计 |

点测的是什么，以最近一次运行为准。一次运行跑哪些环节由它自己的设置定（例如 `reconstruction.hits=deposit` 只跑 `deposit` 和各位置的 `reconstruction`），每个种子的作业按它自己的 `run.json` 读；环节与最近一次运行不同的作业不算进来，记在 `measured something else and is not counted` 那一行里，例如 `reconstruction.hits=signal`。`analysis` 段的设置不进 `deposit` 到 `reconstruction` 的节点，只改它再跑时这些节点全部复用。同一批事例只算一次，事例以作业最上游的环节 `deposit` 为准：读同一份沉积的两条链（例如一条画了图、一条没画）是一个作业；种子相同、测的是同一件事、事例数由同一个键给出（都是 `events_per_job`，或都是 `generated_per_job`）的几个作业，事例数少的是事例数多的开头一段，只统计事例数最多的那个（事例数按整数比较），事例数相同时取 `plots` 多的。同一个种子下不能混用两种计数方式：既有用 `events_per_job` 的作业、又有用 `generated_per_job` 的作业时，两者有重复的事例而数目不明，`raser ana` 报 `ValueError`，写明是哪个点和这样两个作业的 `deposit` 节点。`points.json` 里这个点的 `nodes` 列着的那个 `deposit` 节点是最近一次运行的，删了它这个点就算没跑完；删掉没列在那里的那个再统计，要留的是它时，先按它的计数方式把这个点重跑一遍，让 `points.json` 改列它，再删另一个。实验自己的环节里不读别的环节的不止一个时，作业没有唯一的最上游环节，`raser ana` 报 `NotImplementedError`。多位置时，上表的 `current` 到 `reconstruction` 每个位置各有一份，名字带上位置，如 `current.a`、`reconstruction.a`；它们都读同一个 `deposit` 节点，这个节点和各位置的节点合起来是一个作业，`raser ana` 按一个作业计。只改 `reconstruction` 的阈值再跑时，新阈值的各位置 `reconstruction` 节点和它们读的上游节点是一个新作业；旧阈值的那个作业不算进来，屏幕上记在 `measured something else and is not counted` 那一行里。一个点的结果写在它的 `analysis` 节点里；节点号由它统计的那些作业决定，换一组设置得到另一个节点，原来的结果留着，设置改回去再跑时，新一代视图的 `<点名>/analysis` 指回原来的节点。`raser ana` 在屏幕上写出每个点各次运行的作业数、收集效率样本的事例数和未计入样本的事例数，例如 `default: seed 1: 2 jobs, seed 2: 4 jobs: efficiency of 200 events, 0 left out`；没给 `--seed` 的运行按启动时间列出；因设置不同没算进来的作业另起一行，写明个数和不同的设置，例如 `default: 2 jobs measured something else and are not counted: source=decay/Am241`；属于这次扫描另一个点的作业算在那个点里，不在这一行里。

### 代码版本

代码版本和节点记录的不一致时，只给一条提示，结果照常复用。

### 加锁

每个节点单独加锁。写到一半的节点带 `.part` 后缀，写完才改成正式的名字，正式名字的节点都是完整结果。每个写者写自己的 `<节点号>.<进程号>_<随机数>.part`，不碰别人的；文件系统加不了锁、两个写者同时写同一个节点时，先写完的得名，后写完的删掉自己那份、用已得名的节点。中断的写者留下的 `.part` 留在原处，不算节点。

Gmsh 网格缓存目录 `<器件场项目>/field/mesh/<M[:12]>/` 的锁与发布见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。

### 提前结束

一个环节没给下游留下可算的东西时，这个作业到此结束。例如 `deposit` 一个事例也没记录：下游环节直接记为完成。记为完成的只是读它的环节（直接读，或经别的环节读）；不读它的环节，例如另一个位置的，仍要有自己的节点，作业才算完成。

作业要有节点的环节，是 `config.json` 的设置选中的那些：链实验按 `reconstruction.hits` 只跑能损时，没有电流、读出、数字化与触发环节，这几环不缺节点，作业照样完成，`analysis` 照常统计这个点。

### 查看进度

`raser status [路径]` 打印 project 各实验、各扫描点、各环节的状态和节点号。扫描点按 `config.json` 现在要的展开，已有运行记录的节点号按其 `run.json` 记下的片版本计算，作业的状态按 `runs/` 里的运行记录、完成标记（若标记记下的节点号与该运行计划不符，则不计为 `done`）、日志和锁数，不读 `points.json` 和视图；读一个文件夹的途中同一种子标签的另一条命令换了运行的代或 `run_id`（`run.json` 里的 `generation` / `run_id`）时，按新的 `run.json` 把这个文件夹重读一遍，连第一次在内至多读 3 次；若重读时旧目录刚被移走而新 `run.json` 尚未写出，则保留本次已读结果并继续。路径可以是实验文件夹、project 文件夹，或 project 的名字（即当前文件夹下的 `./<名字>/`）。

如果换代时目录改名，尚未打开的锁和日志按缺失处理，已经读取的作业状态仍然保留。首次读取前就已移走的运行记录不参与统计。当前配置的扫描点没有可用记录时，命令显示 `not started`。

```bash
raser status ./my-PiN
```

每一格写这个点在这个环节的状态和节点号。状态写成 `<已完成的作业数>/<作业数> done`，例如 `2/2 done`；没完成的作业在分号后按状态列出作业号；行末 `node <节点号>`，多个作业的节点号按作业号依次用逗号隔开，场写这次运行记录下的节点号，当前配置中尚未完成的运行没记录时在场就绪后才写；参数树之前留下、没记 `axes` 的运行，本身的环节写 `node unknown (legacy run)`。配置改成扫描以后，先前不扫描的运行照样列出，标 `not in this config`。不在当前配置里的运行，以及已经做完的共享环节，不按当前 `config.json` 的器件查场是否就绪（当前器件可能已换成另一个），只写运行记录下的节点号。作业的状态有七种：

- **`done`**：这个作业在这个环节的结果已经写完。
- **`running`**：正在运行。
- **`submitted`**：已提交到集群（运行记录那一代名下有提交记录），调度器确认它还在集群里。
- **`uncertain`**：已提交，但查询调度器报错或超过 `120 s`，确认不了。
- **`failed`**：已提交而调度器里已查不到它、结果又没写完；或本地作业留下了日志却没跑完。
- **`waiting`**：上游环节还没写完，或要用的场还没就绪。
- **`not started`**：上游都已写完，这个作业还没启动、没提交，也没有失败的日志。

启动前加 `--dry-run`，只打印将要运行的扫描点、环节和作业状态，打印完即返回。

## 规则

### 节点号的传递

1. 环节的输入只有四样：本环节用到的设置值、组件文件里它用到的部分、它直接读的上游节点的节点号、测量环节（`deposit`、`current`）的种子，以及 `readout`（NGspice 噪声）、`digitizer`（时钟相位、孔径抖动）自己的种子。
2. 节点号是这四样输入的指纹。代码版本和运行状态另记在 `node.json` 里。
3. 上游节点号进了下游的输入，所以变化沿“链上的环节”那张表向下传：一个环节的节点号变了，读它的环节的节点号跟着变，一直传到链尾。

### 复用与共用

1. 要算某个扫描点的某个环节时，先算出它的节点号。这个节点号的节点已经存在，就直接复用。
2. 两个扫描点在某个环节的输入相同，节点号就相同，两点共用这一个节点。
3. 节点只增不减。设置改回去，节点号回到原来的值，视图指回原来的节点。
4. 代码版本和节点记录的不一致时照常复用，只给一条提示。

## 软件实现

### 模块与文件分工

- `src/raser/lifecycle/slices.py`：环节之间的依赖查询（谁读谁、上游的传递闭包），以及一个作业里按依赖顺序逐个运行各环节。
- `src/raser/lifecycle/nodes.py`：节点本身：输入的规范写法与指纹（`fingerprint`、`node_of`）、基于 `numpy.random.SeedSequence` 的确定性参数树种子派生（`_derive_seed`、`job_seed`、`stage_seed`、`slice_seed`）、节点的加锁与写入（`lock`、`start`、`finish`、`found`）、视图链接（`link`）和参数表文件（`write_points`）。
- `src/raser/lifecycle/workflow.py`：判断哪些结果复用、哪些新算，安排扫描点之间的共用和各扫描点的运行顺序；按槽位读器件文件（包括全是参考槽位、不写顶层 `device` 的应用），核对槽位的 `direct_edep` 声明与器件文件，并在任何作业开始前对每个扫描点调用实验的 `validate`。
- `src/raser/lifecycle/status.py`：`raser status` 子命令。
- `src/raser/stages/chain.py`：把各环节组装成标准链；`expand` 的 `together=True` 把一个器件的各信号位置当作同一读出链：先跑完全部 `readout.<位置>`，再跑全部 `digitizer.<位置>`、全部 `trigger.<位置>`，每个 `digitizer.<位置>` 读全部 `readout.<位置>`，每个 `trigger.<位置>` 读全部 `digitizer.<位置>`，留空的量程与触发电平由全部位置共定。

## 接口

### 选项

| 选项 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `raser status [路径]` | 无 | 无 | 按 `config.json` 和 `runs/` 打印 project 各实验、各扫描点、各环节的状态和节点号 |
| `--seed` | 无 | 无 | 整数随机种子，按参数树确定性派生各作业与各环节的子种子并使结果可重复 |
| `--dry-run` | 关 | 无 | 只打印将要运行的扫描点、环节和作业状态，打印完即返回 |

扫描取值写在 `config.json` 的可扫描环节段里：键写列表就是扫描，例如 `"field": {"voltage": [100, 200]}`；普通命令只读 `config.json`、不写回它；扫描语法见 [实验、扫描点与种子](experiments.md)。

### 读写的文件

结果文件都在节点里；节点之外有 `config.json`、软链接视图 `points/`（`points.json` 也是链接，表本身是节点）和运行记录 `runs/`，记每次跑命令时的命令、种子、选项、作业数和各作业的日志，删掉不丢结果；独立离屏预览在 `nodes/deposit_vis/<节点号>/` 中保存 `node.json` 和 `plots/g4_geometry.png`，交互预览不创建节点。

- `<实验>/config.json`：本模块只读。写全这次运行用的设置，按 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis` 八段分开，格式见 [实验、扫描点与种子](experiments.md)。
- `<实验>/nodes/table/<节点号>/points.json`：参数表。每次运行时从 `config.json` 算出，一行一个这次要的扫描点，写着各扫描轴的取值和每个环节用的节点号。`<实验>/points.json` 是指向 `points/latest/points.json` 的固定软链接。
- `<实验>/nodes/<环节>/<节点号>/`：节点。内有这个环节写出的文件和 `node.json`；写到一半带 `.part` 后缀。
- `./<器件>/field/nodes/<节点号>/`：器件的场节点，被这块器件的各个实验引用。
- `./<器件>/field/mesh/<M[:12]>/`：已注册参数化 Gmsh 网格缓存目录（内含 `<file>` 与 `node.json`），见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。
- `./<器件>/field/points.json` 与 `./<器件>/field/points/<点名>`：场的参数表和视图，点名按偏压、辐照注量、场模式起，规则见[场求解环节（`stages/field`）](../stages/field.md)。
- `<实验>/points/<代>/<点名>/<环节>/<作业号>`：视图，指向 `../../../../nodes/<环节>/<节点号>` 的软链接；`<点名>/field` 指向 `../../../../field/nodes/<节点号>`，`<点名>/analysis` 指向 `<实验>/nodes/analysis/<节点号>`。`points/latest` 和 `points/.<种子标签>` 是指向某一代的软链接；不给 `--seed` 的一代被 `points/latest` 换下时删掉，从未成为 `points/latest` 的留着。
- `<实验>/nodes/across/<节点号>/` 与 `<实验>/analysis`：跨点节点，一代视图里的 `analysis` 指向它，`<实验>/analysis` 是指向 `points/latest/analysis` 的固定软链接；有 `analysis` 节点的点不到两个或分析不把各点并排时没有。
- `<实验>/runs/<点名>/<种子标签>/`：运行记录，每次运行写入自己的 `run.<代>.json` 或 `run.<run_id>.json` 并由 `run.json` 软链接指向最新的一份，以及放各作业日志、按运行隔离的作业锁、完成标记与集群提交记录的 `batch/`；`runs/` 仅保存运行记录和作业日志，`runs/latest.lock` 是视图锁；场的运行记录在 `./<器件>/field/runs/<点名>/`。

各作业把环节完成标记写入运行目录旁各自独立的临时文件 `<环节>_<作业号>.done.<随机串>.part`。旧运行目录改名时，临时文件仍在原处。作业取得等待列表锁，有视图代时再取得视图锁，在锁内核对运行标识、作业号和环节输入，再将临时文件原子替换为 `batch/<环节>_<作业号>.done`。即使两次运行复用同一节点，也只有当前运行的作业可以发布标记。上游没有记录到事例而跳过的环节也遵守这项规则。

节点里各环节写出的数据文件，格式见 [场求解与加载（`core/field`）](../core/field.md)、[能量沉积与电离（`core/deposit`）](../core/deposit.md)、[载流子漂移与感应电流（`core/current`）](../core/current.md)、[电子学读出（`core/readout`）](../core/readout.md)、[数字化器（`core/digitizer`）](../core/digitizer.md)、[触发环节（`stages/trigger`）](../stages/trigger.md) 和 [事件重建（`core/reconstruction`）](../core/reconstruction.md)。

### `node.json` 与 `points.json` 的格式

节点号是指纹的前 `12` 位十六进制；指纹是输入的规范 JSON 的 SHA-256。规范 JSON 的写法：键按字母序、不带空格；取整数值的浮点数写成整数（`100.0` 与 `100` 是同一个值），其余浮点数原样保留；布尔值不当数；`NaN`、无穷大报错。组件按路径引用的文件（网格、宏、`.cir`、GDML）以文件内容的 SHA-256 进输入，路径本身不进。

`node.json` 的键：

| 键 | 类型 | 进指纹 | 含义 |
| --- | --- | --- | --- |
| `stage` | 字符串 | 否 | 环节名 |
| `node` | 字符串 | 否 | 节点号 |
| `fingerprint` | 字符串 | 否 | 完整指纹，`64` 位十六进制；复用前核对它，同名而指纹不同时报错 |
| `inputs.settings` | 对象 | 是 | `config.json` 本段里这个环节读的键和取值 |
| `inputs.components` | 对象 | 是 | 槽位 → 组件文件的整文件内容快照（`.cir` 与线缆 JSON 为整文件字节摘要，其余为解析后的内容） |
| `inputs.upstream` | 对象 | 是 | 直接读的上游环节 → 节点号；场按槽位写；`analysis` 写这个点各作业的节点号列表 |
| `inputs.version` | 整数 | 是 | 环节的格式版本，只有大于 `0` 的环节有 |
| `inputs.seed` | 整数 | 是 | 这个环节实际使用的正 31 位整数种子，只有 `deposit`、`current`、`readout`、`digitizer` 有 |
| `job` | 对象 | 否 | 作业号 `index`、主种子 `master_seed`、本环节实际整数种子 `seed`（有种子时）及运行标签 `run` |
| `code` | 字符串 | 否 | 代码版本，工作树有未提交改动时带 `+dirty` |
| `state` | 字符串 | 否 | `running`（在 `.part` 里写）、`done`、`ended`（这个环节没给下游留下可算的东西，例如 `deposit` 一个事例也没记录；这个作业的下游环节没有节点） |
| `notes` | 对象 | 否 | 环节运行后留下的记录 |

环节自己要记的东西用自己的顶层键，例如 `field` 的 `axes`、`read`、`solved`（Gmsh 场节点还记录 `inputs.mesh`），写入时与上表的键合并。`field/mesh/<M[:12]>/node.json` 的 `inputs` 与 `notes` 字段定义见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。

`points.json` 是一个对象，键是点名，每个点有三项：`measures` 是各环节“测的是什么”的指纹（见上面“`analysis` 统计哪些作业”），`analysis` 靠它找这个点的作业；`values` 是各扫描轴的“段.键”和取值；`nodes` 是各环节的节点号，`field`、`analysis` 是一个节点号，`deposit` 到 `reconstruction` 是按作业号排列的节点号列表。

```json
{
  "voltage_100": {
    "values": {"field.voltage": 100},
    "nodes": {"field": "c41f0a9d2b7e", "deposit": ["3f9a0c1d22e4", "8b02e6f4a1c9"], "analysis": "e07d5b3a914c"}
  }
}
```

每个节点的锁文件是节点目录旁的 `.<节点号>.lock`。
