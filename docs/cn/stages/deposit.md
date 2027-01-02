# 能量沉积环节（`stages/deposit`）

`src/raser/stages/deposit.py` 由 [仿真链与环节入口（`stages`）](README.md) 的 `raser deposit`（短命令 `raser dep`）或测试、应用实验命令调度，在八环节仿真链中与共享的 [场求解环节（`stages/field`）](field.md) 同处最前端。本环节读取 `config.json` 中 `deposit` 段的设置、[探测器组件（`components/device`）](../components/device.md) 的器件定义 `files["device"]`，以及 [能量沉积组件（`components/deposit`）](../components/deposit.md) 的 Geant4 装置脚本 `files["g4setup"]` 与装置 `source` 块指的粒子源或束流配置 `files["source"]`。它调用 [器件模型（`core/device`）](../core/device.md) 构造 `Detector` 实例，再调用 [能量沉积与电离（`core/deposit`）](../core/deposit.md) 模拟粒子在探测器中的能量沉积步并将沉积能量转化为电子-空穴对，在节点目录 `nodes/deposit/<节点号>/` 下写出 `deposit.h5` 与 `node.json`（也可在节点内附带绘出 Geant4 几何与径迹图 `g4_geometry.png`），并由视图软链接 `[points/<点名>/]deposit/[<作业号>/]` 指向该节点。写出的沉积步坐标、时间、能量和电子-空穴对数交给下游 [载流子输运与感应电流环节（`stages/current`）](current.md) 做载流子漂移，每个事例最早的沉积时刻（`truth`）交给 [统计分析环节（`stages/analysis`）](analysis.md) 计算时间分辨。

## 行为

### 单独运行沉积环节与节点复用

`raser deposit`（或 `raser dep`）在当前文件夹或给定路径的实验上跑到 `deposit` 环节为止。命令格式如下：

```bash
raser deposit [路径] [<source>]
raser dep [路径] [<source>]
```

传入路径时可为相对或绝对路径，指向含 `config.json` 的实验文件夹；不给路径时操作当前实验文件夹。常规模式下，`deposit` 环节对本环节用到的设置值、组件文件里用到的部分和随机种子（在确定性参数树上由主种子、作业号、走到本环节为止实际读过的扫描参数与环节名经 `numpy.random.SeedSequence` 派生，明文记入 `run.json` 的 `job_seeds` 与 `node.json` 的 `inputs.seed`、`job.seed`，见[实验、扫描点与种子](../lifecycle/experiments.md#种子)）取指纹作为 `<节点号>`，按随机种子执行粒子输运与电离转化；每个节点单独加锁，写到一半的节点带 `.part` 后缀，写完后改为正式节点目录 `nodes/deposit/<节点号>/`，内含 `deposit.h5` 与记录输入、代码版本和运行状态的 `node.json`。当 `deposit.plots` 大于 `0` 且使用 Geant4 源（`"beam"` 或 `"decay_source"`）时，同一次 Geant4 运行会用离屏驱动 `TSG_OFFSCREEN` 把器件、周边装置和前 `deposit.plots` 个记录事例的径迹画成该节点输出目录下的 `g4_geometry.png`；图为白底；普通装置的视角为 $(70^\circ, 25^\circ)$，镜头自动对到全部槽位与物体的包围盒中心，源到首层的空束流段落在画面之外，非探测器 `objects` 以线框绘制；`gdml_import` 装置沿用 `vis.mac` 的视角 $(150^\circ, 140^\circ)$ 与全场景。程序同时把参数表存成节点 `nodes/table/<节点号>/points.json`，并将这次运行那一代视图里的软链接 `[points/<点名>/]deposit/[<作业号>/]` 指向 `../../../../nodes/deposit/<节点号>`。后续无论在哪个扫描点或哪次运行中执行整链或下游环节命令，只要 `deposit` 节点的输入指纹相同就照常复用；把设置改回原值时视图重新指回旧节点，代码版本与 `node.json` 记录不一致时只给一条提示、已有结果照常复用，节点与复用规则见 [片与重跑](../lifecycle/slices.md)。

例如只对器件 `HPK-Si-PiN` 的 `signal` 实验运行 `2` 个作业的能量沉积，每个作业记录 `200` 个有效事例（示例 `config.json` 中 `deposit.events_per_job` 为 `200`）：

```bash
raser deposit HPK-Si-PiN/signal -s 2 --seed 1
```

命令只运行到 `deposit`，在 `./HPK-Si-PiN/signal/nodes/deposit/<节点号>/` 写出 `deposit.h5`、`node.json` 和 `plots/g4_geometry.png`。这次运行的视图保存在 `.views/`，原有公开结果保持不变。

当在 `config.json` 里把 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（改的是 `./HPK-Si-PiN/signal/config.json`）并运行整链偏压扫描命令时：

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

示例使用 `device_alone`、`fano = true` 和内置 `decay/Sr90` 铜准直点源。`deposit` 不读取 `field.voltage`，因此 100 V 和 200 V 两个扫描点在相同种子下共用同一组沉积节点，每个作业号只计算一次。独立样本需要分别指定不同的 `--seed`。当一个作业记录 200 个有效事例时，`deposit.h5` 的 `generated_events` 统计下游重放次数，`recorded_events = 200`，`emission_probability` 统计整块出射概率，`require = "any"`。下表列出数据集和示例形状。

| 数据集名 | 示例形状 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `event` | `(200,)` | `int64` | 无 | 记录事例的 Geant4 编号 |
| `count` | `(200,)` | `int64` | 步 | 每个记录事例包含的沉积步数 |
| `primary_count` | `(200,)` | `int64` | 粒子 | 每个记录事例的初级粒子数 |
| `primary_dx`, `primary_dy`, `primary_dz` | `(P,)` | `float64` | 无 | 各初级粒子在世界坐标系中的单位方向余弦 |
| `primary_track_id` | `(P,)` | `int64` | 无 | 事例内的 Geant4 初级径迹编号 |
| `detector` | `(5476,)` | `object`（变长字符串） | 无 | 沉积步所在探测器逻辑体名 |
| `x`, `y`, `z` | `(5476,)` | `float64` | `μm` | 沉积步中点局部坐标（`cflm` 下为起点坐标） |
| `x_start`, `y_start`, `z_start` | `(5476,)` | `float64` | `μm` | 沉积步起点局部坐标（可选列） |
| `track_id`, `parent_id`, `pdg` | `(5476,)` | `int64` | 无 | 沉积步所属 Geant4 轨迹号、父轨迹号与 PDG 编码（可选列，Geant4 步默认写出） |
| `t` | `(5476,)` | `float64` | `s` | 沉积步全局时间 |
| `e` | `(5476,)` | `float64` | `MeV` | 沉积能量 |
| `pairs` | `(5476,)` | `float64` | 对 | 转化的电子-空穴对数 |

这里的 `5476` 是 `200` 个记录事例的 `count` 之和，`x`、`y`、`z` 等按沉积步平铺存放，`current` 环节按 `count` 把它们重新切回逐个事例的沉积步列表，并把 `pairs` 交给载流子漂移计算。

这里的 `P = sum(primary_count)` 包含每次重放衰变的全部出口粒子。新生成的 Geant4 作业自动记录筛选后实际发射的初级方向和编号。直接发射的静止核素保留一个编号，方向三分量均为 `NaN`。`toy_mip` 每个事例记录一个世界方向，省略编号。零记录时相应列为空。激光和 CFLM 省略全部初级列。复用历史节点时，文件可能缺少这些可选列。分析时使用 [初级方向与局部斜率接口](../core/deposit.md) 区分缺失、多初级、无方向和掠射。

### 按记录事例或生成事例运行与零事例提前结束

单个作业在 `deposit.events_per_job` 与 `deposit.generated_per_job` 之间二选一。使用 `deposit.events_per_job` 时，粒子源持续生成事例，直到满足记录条件（各槽位有源层内总沉积能量非零且落在各自能量窗内、通过 `deposit.require` 与 `deposit.coincidence_window_ns` 判选）的记录事例数达到目标值（最多生成 `deposit.generated_limit` 个源事例）；使用 `deposit.generated_per_job` 时，粒子源固定生成指定数目的源事例后停止，实际记录的有效事例数可少于该值甚至为 `0`。

当单个作业录得的有效事例数为 `0`（例如用 `deposit.generated_per_job` 生成少量事例且无一击中器件或落入能量窗）时，`deposit` 环节仍会在节点内写出记录了 `generated_events` 的 `deposit.h5`，随后抛出 `Ended` 提前结束本作业。生命周期捕获该异常后记录该次提前结束状态，下游环节随之跳过对该作业的计算。

### 静态布局图（`--draw`）

`raser deposit --draw [实验]` 只凭配置画装置与源的静态布局图，不启动 Geant4、不读取随机种子。省略目标时，命令读取当前实验目录的 `config.json`。也可以指定实验目录、器件名或应用名。首次使用内置模板名时，命令把模板复制到当前目录。器件名默认选择其 `signal` 实验。

```bash
raser deposit --draw HPK-Si-PiN
raser dep --draw HPK-Si-PiN/timeres
```

命令读取 `config.json`、`deposit` 段用到的 `g4setup`（`along_beam` 中各槽位的位置、朝向与倾角、器件几何与前后金属层，`objects` 中的 `box`/`tube`/`ellipsoids` 支撑与头模几何，以及 `source.at`/`source.towards` 放置）与解析后的 `source` 组件；`beam`、`decay_source`、`toy_mip` 均可画出，`tct` 的激光配置也按其源配置绘制，缺少 `g4setup` 坐标映射的自定义源按其单位与坐标元数据在右侧注记参数说明而不虚构原点入射束轨迹；实验自己搭 Geant4 世界时（如 `cflm`），由实验给出的布局函数代替下述通用画法，见该实验的页面。图由 matplotlib 画成：左为 Geant4 视角（$\theta = 70^\circ$、$\varphi = 25^\circ$）的三维斜视主图，$x$、$y$、$z$ 同一比例；右上为等比例 `y-z` 侧视图，器件远小于侧视范围时右下另有等比例局部放大；坐标轴均为 `mm`，底部有图例、右侧有 setup 与源信息注记（粒子类型与能量、核素、准直器尺寸、GDML 文件与摘要、槽位与物体清单）。侧视图画出每个槽位与物体、准直器外框与孔径、源位置星标和发射方向箭头；源到首个装置的距离超过装置跨度 `2.5` 倍时（如 `pimg` 的 `5 m`、`hbf` 的 `1 m`、`signal` 的 `17 mm`），侧视图截取装置区并在图内标出上游来源距离和按真实斜率投影到可视窗口内的入射方向，横截面图也标出上游来源。`ellipsoids`（如 `head_phantom` 的头模）画成椭圆并画出内层壳；`gdml_import` 装置在绘制前读取并校验 GDML 摘要，图和注记标明 GDML 文件，器件框表示包络。

图写入 `<实验>/deposit_vis/plots/g4_geometry.png`，并打印路径。节点号取 `inputs` 规范 JSON 的 SHA-256 前 12 位；`inputs` 包含 `slice="deposit_vis"`、`version=3` 与 `components` 中按位置记录的全部器件快照、装置快照（含脚本摘要和适用时的 `gdml.sha256`）、解析后的源快照（激光或自定义源时含其配置快照）。完整指纹匹配、状态为 `done` 且 PNG 文件非空时直接复用；否则等待节点锁，再次检查后才绘制，校验图片后发布节点；渲染失败会清理本次的 `.part` 目录。预览不启动任何仿真、不生成能量沉积、不读写 `emission.h5` 或 `deposit.h5`，也不读取 `deposit.plots`。装置、源、激光、`field.device` 或器件设置的扫描，以及装置或源的多值列表都会报错（`raser deposit --draw requires a single value for <键>, not a scan`）；`deposit --draw` 拒绝 `-b/--batch`、`-t/--test`、`--dry-run`、`-s/--jobs`、`--seed`、`-mem` 和 `--run-job`，也不再接受 `--driver` 选项。查看带记录事例径迹的 Geant4 图时，请设置 `deposit.plots > 0` 并运行 `raser deposit`。

## 规则

### 内置常数与链配置常量

下表列出 `src/raser/stages/deposit.py`、`src/raser/stages/chain.py` 与 `src/raser/stages/stage_commands.py` 中同 `deposit` 环节相关的全部内置常数与模块级配置常量：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `DEPOSIT_KEYS` | `("g4setup", "events_per_job", "generated_per_job", "generated_limit", "edep_min", "edep_max", "require", "coincidence_window_ns", "fano", "plots")` | 无 | `stages/chain.py`，归属 `deposit` 环节计算节点指纹的设置键元组（另含按槽位覆盖的 `<槽位>.edep_min`、`<槽位>.edep_max`）；`direct_edep` 槽位与其他槽位一样放进装置、有自己的能量窗，实验的槽位全是 `direct_edep` 时整个实验只有这些设置 |
| `COMPONENTS` | `{"g4setup": "deposit.g4setup", "afe": "readout.amplifier", "cable": "readout.cable", "digitizer": "digitizer.device", "trigger": "trigger.device"}` | 无 | `stages/chain.py`，标准仿真链中组件类别（对应 `components/<类别>/`，`deposit` 环节用 `g4setup/`）到命名该组件的设置键的映射 |
| `READERS` | `{"g4setup": read_g4setup, "afe": read_afe, "cable": _read_cable}` | 无 | `stages/chain.py`，非 JSON 组件类别的自定义读取器映射 |
| `STAGES["deposit"]` | `("dep", "the energy deposited by the source")` | 无 | `stages/stage_commands.py`，`raser deposit` 子命令的短别名与帮助说明 |

### 环节命令目标解析与调度（`stage_commands.py`）

执行 `raser deposit [路径]`（或 `raser dep [路径]`）时，`stage_commands.run("deposit", kwargs)` 按以下步骤执行：

1. **解析目标路径（`_experiment(target)`）**：
   - 命令通过 `named_project` 查找或复制内置模板。应用使用项目根目录，器件默认使用项目下的 `signal`。显式相对路径以调用目录为准。
   - 若 `config.is_file()` 为真，读取 JSON 为 `record`，返回 `(folder.resolve(), record["workflow"].split(), record.get("device"))`。
2. **校验目标实验类是否包含 `deposit` 环节**：
   - 查找目标实验对应的实验类（每个测试或应用是继承 `raser` 实验基类的 Python 类，类内写明它由哪些环节组成），收集该实验包含的环节名列表 `names`。
   - 判断 `"deposit"` 是否属于 `{name.split(".")[0] for name in names}`。若不属于（即目标实验类不含 `deposit` 环节），抛出 `SystemExit`：
     ```text
     <folder>: the experiment <workflow> has no deposit slice; its slices: <names>
     ```
     原因是该实验不包含 `deposit` 环节；改用报错末尾列出的环节名或运行原实验命令即可。
3. **构造运行选项并展开集群目标路径**：
   - `active_project_root` 确定项目目录。指定 `--draw` 时，命令在项目与实验的组件目录中执行 `deposit.draw`，正常返回后不再调度作业。
   - 构造字典 `options = {**kwargs, "det_name": device, "until": "deposit", "_entry_command_prefix": (words[0],)}`。
   - 若 `(folder / "config.json").is_file()` 为真，取 `argv = kwargs.get("_argv") or []`，将其中等于 `kwargs["target"]` 的参数词替换为 `str(folder)` 写入 `options["_argv"]`。
4. **切入工程上下文与实验目录运行**：
   - 保存当前目录 `here = os.getcwd()`，进入 `project_root_context(project, kwargs["_components_of"][words[0]])`。
   - 若 `folder.is_dir()` 为真，执行 `os.chdir(folder)`；调用 `execute(workflow, options)` 启动生命周期，并在 `finally` 块中执行 `os.chdir(here)` 恢复原工作目录。

### 仿真链中 `deposit` 环节的组装与辅助回调（`chain.py`）

1. **接入八环节仿真链与运行入口（`_deposits`）**：
   - 八环节仿真链依次为 `field`、`deposit`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`、`analysis`。`deposit` 无上游环节，读取 `DEPOSIT_KEYS` 设置项及 `"g4setup"` 组件定义（`files["source"]` 由装置的 `source` 块读出，见下一步），并作为测量环节将随机种子纳入节点指纹。
   - 默认运行回调 `_deposits(kwargs)` 在环节执行时执行 `from . import deposit` 并调用 `deposit.deposits(kwargs)`（`cflm` 等自定义沉积的实验传入自己的 `deposit` 函数，环节名仍为 `"deposit"`）。
2. **加载 `g4setup` 脚本快照（`read_g4setup(selector)`）**：
   - 主命令准备 `files["g4setup"]` 组件快照并记入节点输入时调用 `READERS["g4setup"]`（即 `read_g4setup`）。
   - 若 `selector` 是以 `.json` 结尾的显式路径，或在遍历 `component_roots()` 查找 `g4setup/<selector>.py` 时在首个命中根目录发现 `g4setup/<selector>.json` 文件，抛出 `ValueError`：
     ```text
     ValueError: <stale>: a g4setup is a script now; write it as <name>.py with its keys in G4SETUP
     ```
     原因是 Geant4 装置已改为 Python 脚本；需将其改写为导出 `G4SETUP` 字典的 `.py` 文件，并移除同目录的 `.json` 文件。
   - 校验通过后，读取 `.py` 文件字节流并计算 SHA-256 哈希，在独立模块命名空间执行后返回 `{**module.G4SETUP, "file": str(selector), "sha256": module.SHA256}`。
   - 当 `geant4_model` 为 `"gdml_import"` 时，程序在应用 `config.json` 的覆盖值后解析 `gdml.file`。规划和 `--dry-run` 都会将文件内容的 SHA-256 记入 `files["g4setup"]["gdml"]["sha256"]`，与脚本本身的摘要一起计入沉积节点指纹。原路径上的材料发生变化时，节点号随之改变。缺少路径或文件不可读时抛出 `ValueError`，找不到文件时抛出 `FileNotFoundError`。这个过程不加载 Geant4 或 PyROOT，其他装置的快照保持不变。
   - 沉积环节在写入结果前核对规划时的摘要，构造几何时再次核对。文件被移走或摘要不一致时，作业报错并停止，不发布该沉积节点。
3. **读出装置的源（`files["source"]`）**：
   - 取 `files["g4setup"]["source"]`：`name` 指向 `source/<名称>.json` 的源组件（组件库查找规则同其他组件）；`name`、`at`、`towards` 以外的键覆盖源组件的同名键；`at` 与 `towards` 留在装置里，由 `simulate_deposits` 取用。结果记作 `files["source"]`，传给 `simulate_deposits` 的 `source` 参数。
   - 在 `config.json` 中把 `deposit.g4setup` 写成 `{"name": "device_alone", "source": "<源组件名>"}` 只换 `name`，装置里的 `at` 与 `towards` 沿用；把 `"source"` 写成对象 `{"par_radius": ...}`（或同时写 `"name"`）可覆盖源组件里的键。

### 单作业 `deposit` 环节执行流程（`deposit.py`）

进入单个作业的 `deposit` 环节时，生命周期已按确定性参数树将该环节的随机种子（取值位于 $[1, 2^{31}-1]$，经 `numpy.random.SeedSequence` 派生并明文记入 `run.json` 的 `job_seeds` 与 `node.json` 的 `inputs.seed`、`job.seed`；上游不读下游扫描参数时天然共享同一节点与种子，分叉后各分支各自派生子种子）写入 `kwargs["seed"]`（配置分段、扫描展开与随机种子规则见 [实验、扫描点与种子](../lifecycle/experiments.md)）。每个节点单独加锁，写到一半的节点带 `.part` 后缀，写完才改为正式节点名 `nodes/deposit/<节点号>/`。`deposits(kwargs)` 按以下严格顺序执行：

1. **构造器件模型并读取事例数选项**：
   - 取 `files = kwargs["_files"]`，调用 `my_d = bdv.Detector(kwargs["det_name"], files["device"])` 构造器件对象。
   - 读取 `events = kwargs.get("events_per_job")` 与 `generated = kwargs.get("generated_per_job")`。
2. **校验记录事例数与生成事例数二选一**：
   - 若 `(events is None) == (generated is None)` 为真（两者同时为 `None` 或同时非 `None`），立即抛出 `ValueError`：
     ```text
     ValueError: events_per_job (<events>) and generated_per_job (<generated>): a job records a number of events or generates one, so exactly one of them is set
     ```
     原因是单个作业只能指定目标记录事例数或指定生成事例数之一（例如手动修改了 `config.json` 的 `deposit` 段导致两者同时为空或同时非空）；在配置或命令中仅设置其一即可。
   - 校验 `events`、`generated` 与 `kwargs["generated_limit"]` 均为非布尔正整数（拒绝布尔值、`float` 如 `2.5` 或 `2.0`、以及字符串如 `"2"`），并取 `limit = int(kwargs["generated_limit"])`。`deposit.generated_limit` 写 `null` 时主命令在任何作业开始前报 `config.json has no deposit.generated_limit`。
3. **准备常规运行径迹图路径与绘制事例数（`_picture(kwargs)`）**
   - `_picture` 读取 `drawn = int(kwargs["plots"])`。
   - 若 `not drawn`（即 `drawn == 0`），返回 `(None, 0)`。
   - 若 `drawn != 0`，在本环节节点输出目录 `nodes/deposit/<节点号>/` 下准备图像输出路径 `plots/g4_geometry`，返回该路径与 `drawn`。
4. **调用 `write_simulated_deposits` 模拟并保存结果**：
   - 调用 `output(kwargs, "deposit")` 取得本环节节点目录 `nodes/deposit/<节点号>/` 下的 `deposit.h5` 输出路径。
   - 按各槽位构造 `windows`（每个槽位默认取 `(deposit.edep_min, deposit.edep_max)`，若给了 `deposit.<槽位>.edep_min` 或 `deposit.<槽位>.edep_max` 则覆盖对应一侧），读取 `require = kwargs["require"]` 与 `coincidence_window_ns = kwargs.get("coincidence_window_ns")`。
   - 带 `collimator` 的源使用 `writer = write_replayed_deposits`。它启动独立下游进程，在该进程内将按需读取的 `Replay` 传给 `write_simulated_deposits`。其他源直接使用 `writer = write_simulated_deposits`。
   - 重放先单独读取或生成第 0 块。仅当请求后续块且缓存缺失时，程序才根据已完成各块的平均出射数和实际记录数，估算达到 `generated_per_job` 或 `events_per_job` 还需要多少块。按记录数运行时，估算同时受 `generated_limit` 限制。上一块为空或尚无可用统计时，程序只生成当前块。每批最多生成 80 块，并遵守[工作进程的核数与内存预算](../supports/README.md)。每个 Geant4 子进程按 1.5 GiB 估算，依据是 20 万次衰变的 Sr90 测试中单进程峰值为 738248 KiB，预留约一倍余量。
   - 同一批中缺失的块由独立子进程并行生成，各自加锁并原子发布。任何一个子进程失败都会使作业失败。程序按块号重放，`node.json` 的 `emission_blocks` 只记录实际使用的块。估算多出的块保留在共享缓存中，不参与本次统计。
   - 调用 `recorded = writer(output(kwargs, "deposit"), devices, files["source"], files.get("g4setup"), None if events is None else int(events), kwargs["seed"], windows, require, coincidence_window_ns, kwargs["fano"], None if generated is None else int(generated), generated_limit=limit, picture=picture, drawn=drawn)`（单器件时 `devices` 为 `{"Device": my_d}`）。
   - `write_simulated_deposits` 按 `files["source"]["kind"]` 执行 Geant4 输运（`"beam"`、`"decay_source"`）或直线最小电离粒子计算（`"toy_mip"`），按 `windows`、`require` 与 `coincidence_window_ns` 筛选有效事例并调用 `ionized_pairs` 转化为电子-空穴对，将结果写入 `deposit.h5`，返回记录事例数 `recorded`。
5. **判定记录事例数并发布节点**：
   - 若 `not recorded`（即 `recorded == 0`），执行 `raise Ended`。生命周期捕获 `Ended` 后记录提前结束状态，并跳过本作业后续所有环节。
   - 若 `recorded > 0`，`deposits(kwargs)` 返回 `None`，生命周期将写完的 `.part` 节点改为正式节点目录 `nodes/deposit/<节点号>/`（内含 `node.json`），并在这次运行的一代视图里建立软链接 `[points/<点名>/]deposit/[<作业号>/]`。

## 软件实现

### 源文件分工

- `src/raser/stages/deposit.py` 中的 `draw` 读取配置快照并调用静态布局绘图 `core/deposit/static_draw.py:draw_layout`。常规作业通过 `deposits` 调用 `write_simulated_deposits`，没有记录事例时抛出 `Ended`。
- `src/raser/core/deposit/static_draw.py` 只按配置画静态布局图（Geant4 视角三维斜视主图、等比例 `y-z` 侧视与局部放大，`mm` 坐标、图例与注记），不启动 Geant4。
- `src/raser/stages/chain.py` 定义 `DEPOSIT_KEYS`、`COMPONENTS` 和 `READERS`，通过 `_deposits` 调度常规作业。
- `src/raser/stages/stage_commands.py` 注册 `raser deposit`（短命令 `dep`）与 `--draw`，解析实验并选择静态布局预览或常规运行。
- `src/raser/stages/files.py`：实现 `output(kwargs, name)` 与 `plots(kwargs, name)`，返回 `deposit` 环节节点内 `deposit.h5` 与图像的输出路径。

### 核心数据结构

| 数据结构 | 字段名 | 类型或固定值 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `files["g4setup"]`（`read_g4setup` 返回值） | `G4SETUP` 各键 | `dict` | `μm`、度、`g/cm^3` | 装置脚本导出的 `G4SETUP` 字典项（含 `maxstep`、`along_beam`、`materials`、`objects` 等） |
| `files["g4setup"]`（`read_g4setup` 返回值） | `"file"` | `str` | 无 | 传入的 `deposit.g4setup` 组件名称或 `.py` 文件路径 |
| `files["g4setup"]`（`read_g4setup` 返回值） | `"sha256"` | `str` | 无 | 装置脚本文件字节流的 64 位十六进制 SHA-256 摘要 |
| `kwargs`（`deposits` 入参字典） | `"det_name"` | `str` | 无 | 探测器名称，传给 `Detector(det_name, files["device"])` |
| `kwargs`（`deposits` 入参字典） | `"_files"` | `dict` | 无 | 组件快照字典，含 `"device"`、`"source"` 及可选 `"g4setup"` |
| `kwargs`（`deposits` 入参字典） | `"seed"` | `int` | 无 | 生命周期为本环节派生的随机种子（$[1, 2^{31}-1]$） |
| `kwargs`（`deposits` 入参字典） | `DEPOSIT_KEYS` 各键及 `<槽位>.edep_min`、`<槽位>.edep_max` | `str \| int \| float \| bool \| None` | 事例、`MeV`、`ns` | `config.json` 中 `deposit` 段与命令行合并后的本环节设置值（见下节接口表） |

## 接口

### 命令行选项与配置键

使用者在本环节能设的只有下表列出的参数、命令行选项与 `config.json` 中 `deposit` 段的配置键（共用运行参数 `-s`、`--seed`、`-b`、`-t`、`-mem`、`--dry-run` 见 [命令行接口（`raser`）](../cli.md) 和 [实验、扫描点与种子](../lifecycle/experiments.md)）。`config.json` 的 `deposit` 段支持按“段.键”或槽位对象配置与扫描（如 `"events_per_job": 200`、`"g4setup": {"name": "device_alone", "source": ["decay/Sr90", "bunch"]}`），普通命令只读 `config.json`、不写回它。表外参数（如环节名 `"deposit"`、常规运行离屏驱动 `TSG_OFFSCREEN`、节点路径与图像文件名 `g4_geometry.png`）都写死在代码里。常规运行的沉积设置来自 `config.json` 的 `deposit` 段并计入 `deposit` 节点的指纹与 `node.json`。改其中任何一个，包括 `deposit.plots`，`deposit` 及全部下游都算成新节点。表里配置键的“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值，括号里是别的示例写的不同值；这些键（含 `deposit.require`）都要在 `config.json` 里写出，缺键报错并指出缺的“段.键”（按槽位覆盖的 `deposit.<槽位>.edep_min`、`deposit.<槽位>.edep_max` 未写时沿用不带槽位的值）。命令行选项一行写的是不给这个选项时的取值。

| 段.键或命令行选项 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `[路径]`（仅 `raser deposit` / `dep` 位置参数） | 当前文件夹 | 无 | 含 `config.json` 的实验文件夹路径（不给路径时为当前文件夹） |
| `deposit.g4setup` | `"device_alone"`（`timeres` 示例为 `"time_resolution"`） | 无 | Geant4 装置脚本名称（在组件目录 `g4setup/` 下查找 `<名称>.py`，见[能量沉积组件（`components/deposit`）](../components/deposit.md)）或 `.py` 文件路径，决定沿束流排布的源、槽位与周围物体（`along_beam`）、最大步长 `maxstep`（`μm`），以及装置的 `source` 块（源组件名 `name` 及可选的世界坐标 `at` 与 `towards`） |
| `deposit.g4setup.source` | `"decay/Sr90"`（装置 `source` 块的 `name`；`bmos` 示例为 `"bunch"`） | 无 | 整套换源：粒子源或束流组件名称（在组件目录 `source/` 下查找 `<名称>.json`，见[能量沉积组件（`components/deposit`）](../components/deposit.md)）或 JSON 文件路径，支持 `"beam"`、`"decay_source"` 和 `"toy_mip"`；装置里的 `at` 与 `towards` 沿用 |
| `deposit.g4setup.source.<键>` | 无（不写则不覆盖） | 随键 | 覆盖源组件里的一个键，例如 `deposit.g4setup.source.activity`；`name`、`at`、`towards` 以外的键都可写 |
| `deposit.events_per_job` | `200`（`timeres` 示例为 `10000`，`telescope` 示例为 `1000`） | 事例 | 每个作业需记录的有效沉积事例数（不小于 `1` 的整数）；粒子源持续生成事例直到器件内录满该数目（受 `deposit.generated_limit` 约束），与 `deposit.generated_per_job` 互斥，使用 `deposit.generated_per_job` 时写 `null` |
| `deposit.generated_per_job` | `null`（不用） | 事例 | 每个作业由粒子源生成的总事例数（不小于 `1` 的整数），用于替代 `deposit.events_per_job`；粒子源固定生成该数目后停止，器件内实际记录的有效事例数可少于该值甚至为 `0` |
| `deposit.generated_limit` | `10000000` | 事例 | 使用 `deposit.events_per_job` 时，为凑够目标记录事例数允许单个作业最多生成的源事例数上限（不小于 `1` 的整数） |
| `deposit.edep_min` | `null`（不设下限） | `MeV` | 不带槽位时对所有槽位生效的最小总沉积能量下限（`null` 表示不检查）；槽位有源层内总沉积须大于 `0` 且不低于该值才算命中 |
| `deposit.edep_max` | `null`（不设上限） | `MeV` | 不带槽位时对所有槽位生效的最大总沉积能量上限（`null` 表示不检查）；槽位有源层内总沉积须不高于该值才算命中 |
| `deposit.<槽位>.edep_min` | 不写（沿用 `deposit.edep_min`） | `MeV` | 给指定槽位单独设置的最小总沉积能量下限，覆盖不带槽位的 `deposit.edep_min`；`null` 表示该槽位不检查下限 |
| `deposit.<槽位>.edep_max` | 不写（沿用 `deposit.edep_max`） | `MeV` | 给指定槽位单独设置的最大总沉积能量上限，覆盖不带槽位的 `deposit.edep_max`；`null` 表示该槽位不检查上限 |
| `deposit.require` | `"any"` | 无 | 记录事例的槽位逻辑式，以槽位名为操作数，运算为 `AND`、`OR` 与括号（`AND` 比 `OR` 结合得紧），`"any"`、`"all"` 分别为全部槽位相或、相与的简写；`timeres` 下设成 `"ref AND dut"` 可省下游计算但失去比较其他触发条件的事例，见[能量沉积与电离（`core/deposit`）](../core/deposit.md#多器件的记录条件) |
| `deposit.coincidence_window_ns` | `null`（不卡时间） | `ns` | 时间窗宽度（正数，`null` 表示不卡时间）；仅将命中时刻落在同一长度为该值的区间 $[t_0, t_0 + W]$ 内的槽位算作命中时 `deposit.require` 为真才记录 |
| `deposit.fano` | `true` | 无 | 控制电离电子-空穴对数是否开启 Fano 涨落抽样，取 `true` 或 `false`（`false` 时直接取平均电离对数） |
| `deposit.plots` | `100`（`timeres`、`cflm` 示例为 `0`，`bmos` 示例为 `1`） | 事例 | 每个作业画 `deposit` 自己的图：大于 `0` 时，Geant4 源在常规运行里离屏绘制几何和前 `N` 个记录事例的径迹（`g4_geometry.png`）；`0` 表示不画。`current` 的图由 `current.plots` 管，见[载流子输运与感应电流环节（`stages/current`）](current.md) |
| `--draw` | 关闭 | 无 | 只按配置画装置与源的静态布局图，不启动 Geant4，不接受 `--seed` 与 `--driver` |

`deposit` 环节目前不从实验类读取或转发 `observers`，也不把回调文件的内容摘要纳入 `deposit` 节点的指纹。实验脚本若需使用 `observers`（例如 `WatchedEnergy`、`PrimaryStart`），需直接调用核心入口 `simulate_deposits` 或 `write_simulated_deposits`（见 [能量沉积与电离（`core/deposit`）](../core/deposit.md#实验脚本的入口)）；观察者的写法见该页“实验脚本的入口”一节。

各选项在配置或运行出错时触发的终端报错如下：

- **`deposit.g4setup.source` 指的源组件的 `"kind"` 不受支持**：
  ```text
  ValueError: no simulation of deposits for a source of kind '<kind>'; known: ['toy_mip', 'beam', 'decay_source']
  ```
  原因是源 JSON 中的 `"kind"` 字段不在上述三类支持范围内；检查组件文件里的 `"kind"` 字段并改为合法值即可。
- **`deposit.g4setup` 指向或命中了旧版 `.json` 文件**：
  ```text
  ValueError: <stale>: a g4setup is a script now; write it as <name>.py with its keys in G4SETUP
  ```
  原因是装置定义已改为 Python 脚本；需将其改写为导出 `G4SETUP` 字典的 `.py` 文件，并移除同目录残留的 `.json` 文件。
- **`deposit.events_per_job` 与 `deposit.generated_per_job` 冲突或取值越界**：
  - 运行时两者同时为空或同时非空（例如手动修改了配置文件）：
    ```text
    ValueError: events_per_job (<events>) and generated_per_job (<generated>): a job records a number of events or generates one, so exactly one of them is set
    ```
    需在配置或命令中仅设置其中一个。
  - 取值不是非布尔整数（如布尔值、浮点数 `2.5` 或 `2.0`、字符串 `"2"`）：
    ```text
    ValueError: the recorded events asked for must be an integer, not <value>
    ValueError: the generated events asked for must be an integer, not <value>
    ```
  - 取值小于 `1`：
    ```text
    ValueError: the recorded events asked for are <number>: at least 1
    ValueError: the generated events asked for are <number>: at least 1
    ```
    将 `deposit.events_per_job` 或 `deposit.generated_per_job` 改为不小于 `1` 的正整数即可。
- **`deposit.generated_limit` 达到上限仍未录满 `deposit.events_per_job` 或取值越界**：
  - 生成事例数达到上限仍未录满目标记录事例数：
    ```text
    RuntimeError: <recorded> of the <events> events asked for were recorded when the limit of <generated> generated events was reached: <ratio> of the generated events are recorded. Ask for fewer events, or raise generated_limit
    ```
    原因是记录率过低（如放射源立体角小、器件薄、能量窗过窄或记录条件苛刻）；可减小 `deposit.events_per_job`、放宽 `deposit.edep_min`/`deposit.edep_max`（或各槽位能量窗）、放宽 `deposit.require` / `deposit.coincidence_window_ns` 或调大 `deposit.generated_limit`。
  - 取值不是非布尔整数或小于 `1`：
    ```text
    ValueError: the generated_limit asked for must be an integer, not <value>
    ValueError: the generated_limit asked for are <number>: at least 1
    ```
    将 `deposit.generated_limit` 改为不小于 `1` 的正整数即可。
- **`config.json` 缺少必填设置键或记录条件设置非法**：
  - `config.json` 缺少 `deposit` 段中要用的键（如 `deposit.require`、`deposit.coincidence_window_ns`、`deposit.edep_min`、`deposit.edep_max` 等）时抛 `ValueError`，报错指出缺少的“段.键”（如 `<config_path> has no deposit.require`）。
  - 某槽位能量窗下限大于上限、`deposit.require` 语法错误、出现非槽位名操作数或有槽位没用到、`deposit.coincidence_window_ns` 非正数时抛 `ValueError`，报错格式见 [能量沉积与电离（`core/deposit`）](../core/deposit.md#simulate_deposits-的分支)。
- **`--draw` 不接受运行或驱动选项**：传入 `--seed`、`-b/--batch`、`-t/--test`、`--dry-run`、`-s/--jobs`、`-mem` 或 `--run-job` 时以 `raser deposit --draw: does not support <选项>` 退出；`--driver` 已从命令行移除，传入时由参数解析报错。
- **GDML 文件被改动或不可读**：预览绘制前重新读取 `gdml.file` 并核对摘要，摘要不一致抛 `ValueError`（`GDML SHA-256 mismatch ...`），文件缺失抛 `FileNotFoundError`。

### 读写的文件

常规作业写入 `nodes/deposit/<节点号>/`，视图中的 `[points/<点名>/]deposit/[<作业号>/]` 指向该节点。独立预览使用 `deposit_vis`。

- **`config.json` 的 `deposit` 段与组件定义 `files["device"]`、`files["source"]`、`files["g4setup"]`（输入，用到的部分记入 `nodes/deposit/<节点号>/node.json`）**：生命周期读取 `config.json` 中 `deposit` 段的设置值、器件 JSON、`read_g4setup` 返回的装置快照以及装置 `source` 块指的源组件连同覆盖的键，取本环节用到的部分连同测量环节随机种子算出指纹（即 `<节点号>`）；`deposit` 环节从 `kwargs["_files"]` 读取器件、源与装置快照。其中 `files["g4setup"]` 同时记录脚本导出的 `G4SETUP` 与脚本文件的 `"sha256"` 摘要，修改脚本内容会改变节点指纹并生成新节点。
- **`<出射缓存根目录>/<源名>/emission/<节点号>/emission.h5`**（默认 `./<源名>/emission/<节点号>/emission.h5`）。只有显式设置 `nuclides` 和 `collimator` 的 `decay_source` 按需读取共享块。共享根目录由环境变量 `RASER_EMISSION_CACHE` 指定：设为非空白值时按 `expanduser()` 展开（相对路径以命令调用目录 `calling_folder()` 为基准）并解析为真实路径；未设置或仅含空白时回退为命令调用目录；两种情况均经 `refuse_in_templates` 校验，拒绝指向内置模板目录。`RASER_EMISSION_CACHE` 路径不进入出射块或沉积节点的指纹与 `node.json` 的 `inputs`，因此不同工作目录指向同一缓存目录（或其副本）时节点指纹完全一致、可直接跨目录复用。在集群提交前须 `export RASER_EMISSION_CACHE`；使用 SIF 容器时须将该缓存目录绑定进容器；由上游作业唤醒的等待重启命令沿用触发它的作业环境；若多个计算节点并发冷算同一块，共享缓存目录须支持跨节点 `flock`。块指纹包含 `slice="emission"`、`version=3`、`settings` 中的世界材料 `world` 和块号 `block`、源组件的有效设置（排除路径、姿态和空发射锥）、空 `upstream` 和块种子；默认块大小（`200_000` 次衰变）省略 `block_decays`，非默认块大小另计 `block_decays`，并与旧版 `version=2`（`1_000_000` 次衰变）块指纹隔离、可在同一缓存目录安全共存（相比旧版单块 100 万次衰变，单块 20 万次衰变的出射概率统计误差增大约 $\sqrt{5}$ 倍；且同一主种子与作业号下 `version=2` 与 `version=3` 第 0 块种子相同、前 20 万次衰变重合，不可作为独立样本合并）。第 0 块由主种子 `master` 和作业号 `j` 派生种子 `s0 = nodes.slice_seed(master, j, "emission", {})`，后续块使用 `nodes.stage_seed(s0, f"block/{b}")`。在同一出射缓存根目录、源、世界材料、版本和块大小下，主种子和作业号相同的实验（即使位于不同工作目录）共享出射块，统计涨落彼此相关。不同作业号各自生成独立块序列。
- 只有准直源的沉积节点增加 `emission_version`、`emission_seed` 和非默认的 `block_decays`，沉积切片自己的 `version` 独立保留。`node.json` 的 `emission_blocks` 按顺序列出 `node`、`block`、`seed`、行区间 `[first_row, stop_row)`、`emitted` 和 `decays`。连续 80 个空块会触发 `RuntimeError`。
- **`nodes/deposit/<节点号>/deposit.h5`（输出，写它的环节：`deposit`）**：由 `deposit` 环节在常规模式下调用 `write_simulated_deposits` 写出（录得 `0` 个事例时也写出），文件里只有通过记录条件的事例（被记录的事例保留所有槽位的沉积步），通过视图软链接 `[points/<点名>/]deposit/[<作业号>/]` 供下游 [载流子输运与感应电流环节（`stages/current`）](current.md) 与 [统计分析环节（`stages/analysis`）](analysis.md) 读取。文件为 HDF5 格式：属性包含 `generated_events`（`int`，单位：事例）、`recorded_events`（`int`，单位：事例）、直接发射的 `generated_fraction` 或重放的 `emission_probability`（`float`，无量纲，直接发射时束流、toy MIP 与无锥源为 `1.0`，带 `par_cone` 的核素源为 $(1 - \cos(\texttt{par\_cone})) / 2$）、`dropped_primaries`（`int`，单位：粒子）、`vetoed_events`（`int`，单位：事例）、`require`（`str`，无量纲）、设置了对应槽位能量窗时的 `edep_min.<槽位>`、`edep_max.<槽位>`（`float`，单位：`MeV`）以及设置了时间窗时的 `coincidence_window_ns`（`float`，单位：`ns`）；数据集包含形状为 `(recorded_events,)` 的 `event`（`int64`，无量纲）和 `count`（`int64`，单位：步），以及形状为 `(sum(count),)` 的 `detector`（变长 `str`，无量纲，单器件写 `"Device"`，多器件写槽位名）、`x`/`y`/`z`（`float64`，单位：`μm`，标准 Geant4 为步中点局部坐标，`cflm` 为步起点局部坐标）、`t`（`float64`，单位：`s`）、`e`（`float64`，单位：`MeV`）、`pairs`（`float64`，单位：对），当所有记录事例均含步起点、产生时间展宽或轨迹标识时另写出形状为 `(sum(count),)` 的可选数据集 `x_start`/`y_start`/`z_start`（`float64`，单位：`μm`）、`t_fwhm`（`float64`，单位：`s`）与 `track_id`/`parent_id`/`pdg`（`int64`，无量纲；Geant4 步默认带出）。该文件的底层读写函数 `write_deposits` / `read_deposits` 规范见 [能量沉积与电离（`core/deposit`）](../core/deposit.md)。
- 不扫描时，直接从 `<实验>/<环节>/` 查看结果，例如 `trigger/plots/trigger_amplitude.png` 和 `analysis/result.json`。扫描时，各点的环节位于 `points/<点名>/<环节>/`，例如 `points/voltage_100/current/`。只有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。共享场和每个点的分析都不分作业。多槽位保留环节名中的槽位，例如 `reconstruction.front1`。
- **`nodes/deposit/<节点号>/plots/g4_geometry.png`（输出图像，写它的环节：`deposit`）**：在常规 Geant4 运行期间（`deposit.plots` 大于 `0` 且 `source["kind"]` 为 `"beam"` 或 `"decay_source"`）由 `deposit` 环节用离屏驱动 `TSG_OFFSCREEN` 写出，存放在该环节自己的节点输出里，内容为器件、周围装置和前 `deposit.plots` 个记录事例径迹的 PNG 视图：白底；普通装置视角 $(70^\circ, 25^\circ)$，镜头对到器件与周围装置的包围盒中心（不含源到首层的空束流段），周围物体以线框绘制；`gdml_import` 装置沿用 `vis.mac` 的视角 $(150^\circ, 140^\circ)$ 与全场景。
- **`nodes/deposit_vis/<节点号>/plots/g4_geometry.png` 与同一节点的 `node.json`**（输出图像与节点记录，写它的模块：`stages/deposit` 与 `core/deposit/static_draw`）：`raser deposit --draw` 按配置指纹写出静态布局图；`node.json` 的 `inputs` 为 `slice="deposit_vis"`、`version=3` 与 `components` 中的器件、装置、源（激光或自定义源含其快照）快照，不含种子、驱动或事例数，完整指纹一致且 PNG 非空时复用。
