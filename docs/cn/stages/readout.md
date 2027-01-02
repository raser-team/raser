# 电子学读出环节（`stages/readout`）

`src/raser/stages/readout.py` 是八环节仿真链的第 4 个环节 `readout`，由 `raser readout`（短命令 `raser rdo`）或测试、应用的实验命令调度。它承接[载流子输运与感应电流环节（`stages/current`）](current.md)节点里的电极感应电流，以及[场求解环节（`stages/field`）](field.md)在 `<器件 project>/field/nodes/<节点号>/` 下的场节点给出的器件电路参数。本环节调用[场求解与加载（`core/field`）](../core/field.md)组装器件等效电路，调用[电子学读出（`core/readout`）](../core/readout.md)加载前端放大器链、判定各输出通道的脉冲方向、求解每个事例的瞬态输出电压波形并叠加电路热噪声，把波形写进自己的节点 `nodes/readout/<节点号>/`。写出的波形交给下游[数字化环节（`stages/digitizer`）](digitizer.md)按示波器或数字化板的采样和量化变成数字波形。

普通器件沿用 `electrode_names`，多排器件用 `channel_names` 读取与电流文件一致的排和条编号。同排条间电容按名义条长换算，排尾和下一排排首分别属于两个电路。

## 行为

### 器件等效电路与前端波形

程序根据器件与前端组成的完整电路自动选择求解器。`Termination50` 单独使用或与 `ABCStar`、`BroadBandCividec`、`Gali52`、`ChargeSensitiveCremat` 组合时，单通道、条形行和阻性层 RC 网络均可使用 SciPy 修正节点分析（MNA）。瞬态采用时域 Radau IIA 积分，无线缆时通过 FFT 卷积或直接平移冲激响应计算波形，含无损线缆时按子步计算延迟和反射，含有损内联电缆时按电缆切分电路并用 Bergeron 行波松弛迭代（非线性子块调用 `ngspice`，线性子块调用 SciPy MNA）。热噪声谱与端口导纳采用频域求解。含 `SantaCruz` 等非线性模型或超出[线性求解范围](../core/readout.md)的电路使用 `ngspice`，缺少程序时会提示安装方法。

`readout.small_signal` 是选填布尔值。省略或设为 `false` 时，程序逐事例求解瞬态。设为 `true` 时，程序在静态工作点计算冲激响应，再对事例分批卷积。两种模式都根据电路选择求解器。对于线性时不变电路，卷积在数学上精确。`SantaCruz` 含 BJT 和 ESD 二极管，程序使用 `ngspice` 求解瞬态或探针响应。它的卷积仅适用于小信号，大脉冲可能出现非线性偏差，程序不会自动切换模式。计算方法见[电子学读出](../core/readout.md)。

对于 `ABCStar+Termination50` 等支持调温的电路，放大级和末级负载默认采用本槽位器件文件中的 `temperature`（K）计算电阻热噪声。这是前端和传感器同温的近似。在 `config.json` 的 `readout` 段设置 `amplifier_temperature_K` 可以单独指定前端温度。例如，设置 `300.15` 可恢复原来的前端噪声基准（27 °C），设置 `[243.15, 300.15]` 可扫描两档温度。此参数只接受所有槽位共用的值。含 `SantaCruz` 的电路沿用整条放大器链的原电路温度，请省略此项。

每个有噪电阻的实际温度等于所用前端温度加上原有的 `dtemp`。前端温度和各电阻的实际温度都必须是有限正数。单独调整前端温度会改变热噪声及相应的 ENC，器件电阻仍采用传感器温度。无噪声脉冲和增益保持不变。计算方法见[电子学读出](../core/readout.md)。

省略 `small_signal` 或 `amplifier_temperature_K` 时，读出节点的设置中省去对应的键。显式值进入节点指纹。在支持调温的电路中，如果其他输入和噪声种子相同，显式指定与传感器相同的温度和省略该项会得到相同结果。两者共用上游电流，分别计算和保存读出及后续结果，恢复原配置时可以复用。列表扫描的温度值参与生成读出种子，噪声样本可能不同。

本环节把各电极的感应电流送进器件等效电路和 `amplifier` 指定的前端放大器链，算出每个事例各输出通道的电压波形、器件电路参数记录及脉冲方向（`"rising"` 或 `"falling"`），写进波形文件。`readout` 有自己的种子，在确定性参数树上由主种子、作业号、走到本环节为止实际读过的扫描参数和环节名经 `numpy.random.SeedSequence` 派生（明文记入 `run.json` 的 `job_seeds` 与 `node.json` 的 `inputs.seed`、`job.seed`，见[实验、扫描点与种子](../lifecycle/experiments.md#种子)），控制热噪声抽样，和 `deposit`、`current` 的种子一样进本环节节点的指纹；只有带种子的运行为每个被存储的通道独立抽样叠加时域热噪声。每个事例只存最大绝对电压摆幅不小于该事例最大通道摆幅 `1e-3` 倍的输出通道；没有非零感应电流的事例存 `0` 个通道。读出阶段沿用沉积事例的相对时间；准直源重放保留同一次衰变中各粒子的时间差，源出射概率只用于计数率换算，不改变单条波形的幅度。

例如在 `HPK-Si-PiN` 上把 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `200`（改的是 `./HPK-Si-PiN/signal/config.json`），运行：

```bash
raser signal ./my-PiN/signal -s 2 --seed 1
```

当前文件夹下没有 `HPK-Si-PiN` 时，命令先把内置模板 `HPK-Si-PiN` 复制成 `./HPK-Si-PiN/`，实验文件夹是 `./HPK-Si-PiN/signal`。`HPK-Si-PiN` 是常规单电极平面器件，在 `200 V` 下使用权重场给出的结电容（本例约 `3.60790 pF`）。`voltage_200` 点用示例里的放大器链 `SantaCruz+Gali52+Termination50`，`points/voltage_200/readout/0` 指向的节点里，作业 `0` 的 `readout.h5` 属性（`attrs`）为：

- `dt = 5e-12`（单位 `s`）
- `pre_window = 1.5e-08`（单位 `s`）
- `electrodes = ['top']`
- `pulse_edge = ['falling']`
- `device_circuit = '{"junction_capacitance": {"farad": {"top": 3.6078997035238106e-12}, "from": "field"}, "between_electrodes": null, "bias_resistance": null, "coupling_capacitance": null, "metal_resistance": null, "between_ports": null, "undepleted_layer": null}'`

数据集（`datasets`）如下：

| 数据集名 | 示例形状 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `event` | `(200,)` | `int64` | 无 | 记录事例的 Geant4 编号 |
| `t0` | `(200,)` | `float64` | `s` | 首个时间箱左边界时刻 |
| `count` | `(200,)` | `int64` | 箱 | 每个事例的波形采样点数 |
| `stored` | `(200,)` | `int64` | 个 | 每个事例中存储波形的电极数 |
| `index` | `(196,)` | `int64` | 无 | 被存储电极在 `electrodes` 中的下标 |
| `voltage` | `(245196,)` | `float64` | `V` | 按事例与存储电极依次拼接的时间箱中心输出电压 |

`device_circuit` 中的 `undepleted_layer` 为 `null`，说明 `200 V` 下器件已全耗尽。`pulse_edge` 为 `['falling']`，因为 `top` 电极加 `+200 V` 收集电子，两级放大器串联后净极性同相，输出脉冲向下走。`200` 个记录事例中 `index` 长度为 `196`，说明有 `4` 个事例在 `top` 电极上的感应电流全为零，它们的 `stored` 为 `0`，其余 `196` 个事例的波形依次拼接在 `voltage` 中。

### 跑到读出环节，上游节点在各点之间共用

`raser readout`（或 `raser rdo`）在当前文件夹或给定路径的实验上跑到 `readout` 为止，缺的 `field`、`deposit`、`current` 节点先补上：

```bash
raser readout [路径]
raser rdo [路径]
```

放大器链只有 `readout` 读。在上面实验的 `config.json` 中再把 `readout.amplifier` 改为列表 `["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]` 扫描两条放大器链并运行：

```bash
raser rdo ./my-PiN/signal -s 2 --seed 1
```

扫描只影响下游的设置时，上游节点在参数树上自动共用。`deposit` 不读偏压和放大器链，共 $2$ 个节点；`current` 只读偏压而不读放大器链，仍是两档偏压各 $2$ 个作业、共 $4$ 个节点，指纹没变，直接复用；`readout` 是两档偏压乘两条链、每点 $2$ 个作业，共 $8$ 个节点，其中 `SantaCruz+Gali52+Termination50` 的 $4$ 个已经算过，只为 `BroadBandCividec+Termination50` 新算 $4$ 个，并为其派生独立的噪声种子。下游的 `digitizer`、`trigger`、`reconstruction` 读 `readout` 的节点号，同样各有 $8$ 个节点；`analysis` 每个扫描点一个节点，共 $4$ 个。节点只增不减，把链改回去时视图指回原来的节点。代码版本和节点记录的不一致时只给一条提示，结果照常复用。每个节点单独加锁，写到一半的节点带 `.part` 后缀。节点与复用规则见[片与重跑](../lifecycle/slices.md)。

### 上游零事例与多位置空电流

上游 `deposit` 在本作业录得 `0` 个有效事例时，`readout` 随之跳过本作业。多位置实验里某个位置本作业没有沉积步、也就没有电流文件时，这个位置直接记 `0` 个事例；同一作业的其他位置照常计算。

### 画原理图和冲击响应

`raser readout --draw [<实验文件夹>]` 默认画放大器链上各部件的静态原理图（等价于 `--draw schematic`），不需要 `ngspice`。`raser readout --draw impulse [<实验文件夹>]`（别名 `--draw impulse_response`）画放大器链对 $1\ \text{fC}$ 冲击的确定性输出电压。程序按上文的规则选择 SciPy MNA 或 `ngspice`。在第一个时间箱置入非零电流，经 `spice.solve` 的箱中心 PWL 电流源在链输入端注入底宽 $20\ \text{ps}$、峰值 $100\ \mu\text{A}$、面积为 $1\ \text{fC}$ 的对称三角电流脉冲，时间箱宽 $10\ \text{ps}$、默认 $2000$ 箱（含内联电缆时自动按各段最大传播延迟再追加对应箱数），不加噪声。原理图与冲激响应分属不同的节点模式（`schematic` 与 `impulse_response`）。放大器链取实验文件夹 `config.json` 里的 `readout.amplifier`（支持单一链名字符串或单值元件覆写对象，对象内取 `null` 的元件校验地址合法后保留组件文件默认值；多链列表或元件多值扫描报错退出、不取第一项），没写时报错退出；省略实验文件夹时的规则同其他环节命令（见 [命令行接口](../cli.md)）。图按指纹节点存进当前目录下的 `./afe/<链名>/nodes/<节点号>/plots/`（伴随 `node.json`，写到一半是持锁写者自己的 `<节点号>.<进程号>_<随机数>.part`，通过 `lifecycle/nodes.py` 的 `node_of`、`lock`、`start`、`finish` 原子落盘；含内联电缆的链与普通链一样，所有配置、拓扑与原理图布局提示校验均在加锁建目录之前对同一份内存 `.cir` 快照完成，失败时不遗留 `.lock`/`.part` 且不改动已有节点与图件，后续绘图与求解全程使用该快照而不二次读盘）。`--draw schematic`（默认）的节点指纹覆盖放大器链各 `.cir` 字节流 SHA-256 摘要及应用 `readout.amplifier.<级名>.<元件名>` 覆写后的实际子电路定义（单级无负载组件如 `"SantaCruz"` 仅在单组件 `--draw schematic` 下允许，且支持合法 `null` 或数值元件覆写；多级链始终严格校验前级双端口、末级单端口负载拓扑），写出 `schematic.png` 与 `.pdf`；`--draw impulse_response`（或 `--draw impulse`）的节点指纹在此基础上额外覆盖器件名（`Detector.det_name`）、器件结电容（`Detector.capacitance`，优先取器件文件的 `capacitance_pF`，否则按平行板估算，见 [core/device.md](../core/device.md)；`det_model` 含 `3d` 且无 `capacitance_pF` 时为 `null`）以及 `bare_pf`、`dt`、`bins`、`charge`，一次调用分别求解空载（$0.001\ \text{pF}$）和带器件电容的响应（电容为 `null` 时只求解空载响应），写出只含空载曲线的 `impulse_response.png`/`.pdf`，有器件时再写出 `impulse_response_<安全器件名>.png`/`.pdf`（图例保留原 `det_name`，文件名经单一安全文件名规则规范化以防路径分隔符越界；电容非 `null` 时叠加器件曲线，电容为 `null` 时仅画空载曲线）。修改任一元件覆写、`.cir` 内容或切换器件/电容时自动分叉新节点号而不覆盖旧图；同输入重跑直接复用已有节点；节点已有记录但缺少任一张图时，按与 `--draw network` 相同的 `plots.part/` → `plots.old/` 原子换图与恢复机制重画并复用该节点。

`./afe/<链名>/plots/` 是普通目录。每次绘制、修复或复用后，命令为每张图建立指向对应节点文件的相对软链接，并打印公开路径。`schematic.{png,pdf}`、`impulse_response.{png,pdf}` 和各器件的 `impulse_response_<安全器件名>.{png,pdf}` 可以同时查看。再次绘图时，程序逐个原子替换同名链接，保留其他文件名的链接。换用器件后，空载图指向本次节点，原器件的专属图仍然可读。原节点可以继续复用。

`--draw network` 在 `<project>/network/plots/` 下按相同规则发布图像。单点绘图会更新同名的布局图、波形图和适用的电路图，保留上一次扫描的 `network_sharing.{png,pdf}`。旧版指向绘图节点的 `plots` 目录链接会转换为逐文件链接。若目录内有普通文件或其他不属于绘图的内容，命令会报错并保留原内容。

多部件原理图在同一张图中连接各级端口，左端的电流源与并联电容表示单通道等效输入。图中的符号不指定电容数值，也不代替阻性层器件的分布网络。`schematic` 绘图节点的输入包含 `layout: connected`，避免复用旧版分图。

阻性层器件（器件文件有 `resistive_layer`）另有一个对象 `network`：`raser readout --draw network [路径]` 只解器件电路与 `readout.amplifier` 的放大器链，不读 `deposit` 和 `current` 的结果。冲击的位置是器件上的一个点，用几何坐标 $(x, y)$ 给出，单位 $\mu\text{m}$，坐标系与 `current` 相同（$0 \le x \le l_x$，$0 \le y \le l_y$）；条形器件只用 $x$。$1\ \text{fC}$ 的电荷在第一个时间箱里以矩形电流脉冲注入这一点，按它到相邻 RC 格点中心的距离线性分给这些 RC 格点的节点；时间箱宽 $10\ \text{ps}$、默认 $2000$ 箱（含内联电缆时自动按各输出最大传播延迟追加对应箱数）；方阻取 `readout.sheet_resistance`，没有时取器件文件。给出 `--at <x>,<y>` 时冲击这一点，`network_waveforms.png` 画每个读出电极（条或焊盘）的输出波形；不给时沿 $x$ 以 RC 格点宽度为步长扫过器件中线（$y = l_y/2$），`network_waveforms.png` 画扫描中点那一个冲击点的波形，另画 `network_sharing.png`：各读出电极的波形幅度和波形积分随冲击点 $x$ 的曲线。两种情形都画 `network_layout.png`：按真实物理坐标（$\mu\text{m}$）画器件外框、RC 格点网格、读出条或焊盘、接地接触，并在图右侧图例下方以 10 pt 注记方阻、耦合介质与网格规格（图上不写总标题，符合 [出图](../supports/figures.md)）；读出条/焊盘标注带白底，单点模式冲击星标与标注错开（避免星标压住文字），扫描模式画出中线扫描路径。两种情形也都画 `network_schematic.png`：器件网络的电路图，按元件的实际名称标注每个真实输出端口（如 `pad1`、`pad2`、`pad3`，不再用通用二端口的 `in`/`out`）和元件数值，横向与纵向支路均留出 3 个网格步的节距与两行数值注记空间；RC 格点数或元件数超过阈值时打印一行 `INFO` 并跳过这张图，只保留 `network_layout.png`。

`--draw` 接受省略模式（默认 `schematic`，即静态前端原理图，不启动 `ngspice`）、`schematic`、`impulse`（等同 `impulse_response`，按电路选择求解器，计算 $1\ \text{fC}$ 确定性冲激响应）与 `network`；`raser readout --draw <实验文件夹>` 直接画原理图，`raser readout --draw impulse <实验文件夹>` 画冲激响应；`--at` 只与 `--draw network` 连用；仿真链专用运行参数（`-b/--batch`、`--dry-run`、`-t/--test`、`-s/--jobs`、`--seed`、`-mem`）传入 `--draw network` 时直接拒绝而不静默忽略。冲击点解析为 1 个或 2 个有限浮点数，多于 2 个、空值、`NaN` 或 `Inf` 都报错；点落在 RC 格点范围之外时按 `shares` 的报错写明越界坐标与阵列范围。实验文件夹的 `config.json` 给出器件与 `readout.amplifier` 等设置（支持 `readout.amplifier` 字典内的元件值覆盖，但不接受 `field.device` 覆盖），命令行用 `--set field.voltage=...`、`--set field.irradiation_flux=...`、`--set field.mode=...`、`--set readout.amplifier=...`、`--set readout.amplifier.<级>.<元件>=...`、`--set readout.sheet_resistance=...` 覆盖；以器件名、含 `device.json` 的器件项目目录或器件 JSON 文件为目标时读取 `<器件 project>/signal/config.json`，没有它时用 `--set readout.amplifier=<链名>` 给出放大器链；项目目录没有 `device.json` 而有 `signal/config.json` 时（如 `raser new --from Virtual-HEPHY-SiC-AC-LGAD` 复制出的项目），按其 `signal` 实验文件夹解析，与直接给 `signal` 子目录得到同一器件、放大器链与 project。实验文件夹 `config.json` 的 `workflow`（缺省 `"signal"`）不是已注册的工作流时报错，与 `raser readout <实验文件夹>` 一致；按 `signal` 解析项目目录时，由 `workflow` 得到的 project 不是该项目目录本身也报错，节点不会写到项目目录之外。实验文件夹按与主链相同的规则解析自身 project（测试实验取工作流路径之上的目录，应用与独立实验取实验目录本身）并在其中写出 `<project>/network/<节点号>/`，找场时沿用主链的共享场 project 规则（应用实验从已解析器件 `det_name` 对应的器件 project 读取共享场）；同参数的再次运行在节点有 `network.h5` 且 `plots/` 下有该模式应有的全部图（`network_layout`、`network_waveforms` 与扫描时 `network_sharing` 的 `.png` 和 `.pdf`，电路未超原理图上限时的 `network_schematic.png`）时复用该节点；缺任一张时从 `network.h5` 把全部图画进 `plots.part/`，核对齐全后先把旧 `plots/` 移到 `plots.old/`、再把 `plots.part/` 换成 `plots/`，最后删去 `plots.old/`。画图或核对失败时旧 `plots/` 原样保留；换入失败时把 `plots.old/` 换回 `plots/`；中断后遗留的 `plots.old/` 在下次运行时、判断能否复用节点之前，于 `plots/` 不在时换回、在时删去，遗留的 `plots.part/` 同时删去；恢复后图已齐全的节点直接复用，不再重画；已记录节点缺少 `network.h5` 时报错并保留原目录与既有图件，不删除节点。

## 规则

### 内置常数

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `STAGES["readout"]` | `("rdo", "the waveforms of the electronics, after all before them", ...)` | 无 | `src/raser/stages/stage_commands.py`：`raser readout` 的短命令、帮助说明与参数挂载函数 |
| `PART_EDGE` | `1e-3` | 无量纲 | `src/raser/core/readout/job.py`：`write_waveforms` 保存输出通道、以及条形行局部电路扩展收敛判定用的相对最大电压摆幅阈值 |
| `MAX_SCHEMATIC_1D_NODES`, `MAX_SCHEMATIC_2D_NODES`, `MAX_SCHEMATIC_ELEMENTS` | `40`, `16`, `80` | 个 | `src/raser/core/readout/draw_network.py`：绘制 `network_schematic.png` 的 RC 格点数（一维条阵、二维网格）与元件数上限，超过时打印 `INFO` 并跳过 |

### 环节命令的解析与启动（`stage_commands.run`）

`stage_commands.py` 为 `field --draw` 和 `readout --draw network` 分别列出禁用的运行选项，两者共用重复选项的判定规则。

1. **挂载参数（`register`）**：注册 `readout`（别名 `rdo`），挂上共用运行参数及本环节命令选项（上游各环节的设置写在各自的段里，见[场求解环节（`stages/field`）](field.md)、[能量沉积环节（`stages/deposit`）](deposit.md)和[载流子输运与感应电流环节（`stages/current`）](current.md)），执行入口设为 `partial(run, "readout")`。
2. **解析实验**：读实验文件夹的 `config.json`，找到它的实验类。
3. **核对环节**：实验类不含 `readout` 环节时退出：

   ```text
   <folder>: the experiment <workflow> has no readout slice; its slices: <names>
   ```

4. **启动**：截止环节设为 `readout`，进入实验所在 project 的上下文、切到实验文件夹后执行，结束后切回原目录。实验文件夹带 `config.json` 时，命令行里的目标被改写成绝对路径，集群上的作业从实验文件夹重新运行原命令时用它。

作业开始时器件的场还没就绪，作业报错：

```text
FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
```

按提示先运行 `raser field <det_name>` 补齐场，再重跑。

### 读出计算（`readout.waveforms`）

1. **校验设置、器件并检查位置**。先检查 `small_signal` 是否为布尔值，以及显式设置的 `amplifier_temperature_K` 是否为有限正数，不符合时抛出 `ValueError`。提供器件定义时先调用 `signal_device`。器件设有 `direct_edep: true` 时抛出含器件名及 `direct_edep` 的 `ValueError`。如果指定位置没有电流文件，但提供了器件或显式设置了温度，程序仍会执行第 4 步的温度检查。检查通过后返回 `{"events": 0}`。
2. **构造电极名**：
   - `electrodes = channel_names(my_d)`，命名规则见[载流子漂移与感应电流（`core/current`）](../core/current.md)。
   - `part_of = None`，`sheet_ohm = kwargs.get("sheet_resistance")`。
3. **组装器件等效电路**：
   - **器件文件有 `resistive_layer`（阻性层器件）**：
     1. `my_d.is_pixel` 为真时取 `build = device_grid`（二维阻性网格），否则取 `build = device_row`（一维阻性行）。
     2. 照下面常规器件第 1、2 步取该偏压的场文件夹，`row, solved_f, undepleted = field_circuit(...)`（阻性层器件的 `row` 为 `None`）；`circuit, values = build(my_d, electrodes, solved_f, sheet_ohm=sheet_ohm, solved_undepleted=undepleted)`：方阻依次按 `sheet_ohm` 非 `None`（来源记 `"chosen"`）→ `resistive_layer["sheet_resistance"]`（`"device file"`）→ 铝注入层参数推算（`"implanted layer"`）选取；RC 格点电容依次按 `capacitance_pF`（`"device file"`）→ 场在该偏压解出的电容乘一个 RC 格点占器件面积的比例 $p_x p_y / (l_x l_y)$（一维阻性行为 $p_x / l_x$；`"field"`）→ 器件平板电容估算（`"parallel plate"`）选取；器件在该偏压没有全耗尽时，各 RC 格点的电容和电流源接到共用的未耗尽节点，整块器件的未耗尽层电阻和电容从这个节点接地（见[器件场](../core/field.md)的“器件电路参数”）。

        器件文件在 `resistive_layer` 之外还写了顶层 `bias_resistance_ohm`、`coupling_capacitance_pF` 或 `metal_resistance_ohm_per_cm`（值不为 `null`）时，`build` 抛出（`<keys>` 是写了的键，逗号隔开）

        ```text
        ValueError: <det_name> writes <keys> with resistive_layer; the coupling of a resistive layer is resistive_layer.coupling and its contacts to ground are resistive_layer.grounded
        ```

        删去顶层键：耦合写进 `resistive_layer.coupling`，接地写进 `resistive_layer.grounded`。
   - **没有阻性层却给了 `sheet_ohm`**：抛出

     ```text
     ValueError: <det_name> has no resistive layer to give a sheet resistance of <sheet_ohm> Ohm
     ```

     去掉 `readout.sheet_resistance` 的设置或扫描后再运行。
   - **常规器件**：
     1. **辐照注量**：取 `my_d.irradiation_flux`（$\text{cm}^{-2}$）；`field.irradiation_flux` 不为 `null` 时改用 `float(irradiation_flux)`。
     2. **找场（`folder_of(kwargs)`）**：按偏压、辐照注量与 `field.mode` 取已就绪的场节点，记为 `folder`；没有时抛出

        ```text
        FileNotFoundError: no field of <det_name> ready for this run: solve it with `raser field <det_name>`
        ```

        场的就绪条件、节点命名与补算见 [场求解环节（`stages/field`）](field.md)。
     3. **读场里的电路参数（`row, solved_f, undepleted = field_circuit(folder, my_d)`）**：
        - `my_d.is_strip and len(my_d.read_out_contact) == 1 and my_d.read_ele_num > 1 and "resistive_layer" not in my_d.device_dict`（单读出接触重复排布的条形行）：读 `weightingfield/<electrode>/Capacitance_<bias>V.json` 为 `row`，`solved_f = None`。文件不存在时抛出

          ```text
          FileNotFoundError: the field in <folder> has no capacitances between the strips of <det_name> at <voltage> V: <path> is missing, and the readout of a row of strips needs it. A field solved by raser stores it with its weighting field: `raser field <det_name> -wf`. A field imported from TCAD (-ext) does not store inter-strip row couplings, so a repeated strip row from an imported field cannot be read out
          ```

          这个文件随 DEVSIM 解的权重场写出；运行 `raser field <det_name> -bias <voltage> --mode <mode> -wf` 由 DEVSIM 解权重场。文件里没有 `neighbours_coupled`（TCAD 导入的场不拼行，不存条间互容）时抛出 `ValueError`。
        - `row is None` 时：`solved_f = weighting_capacitance(folder, my_d)`，每个读出电极取 `weightingfield/<electrode>/Capacitance_<bias>V.json` 的 `total * area_factor`（$\text{F}$），DEVSIM 求解的场与 TCAD 导入的场都有这个文件；有 `resistive_layer` 的器件只取 `resistive_layer.contact` 的那一个值。器件文件写了 `capacitance_pF` 时 `solved_f = None`；缺文件时，该偏压记在节点的 `solved.weighting` 里则抛出 `ValueError`，不在则 `solved_f = None`；文件的 `unit` 与网格维数不符时抛出 `ValueError`。
        - 坐标轴含 `z` 的器件取未耗尽层：`undepleted_layer_of(my_d)` 先检查器件文件的成对键 `undepleted_resistance_ohm` 与 `undepleted_capacitance_pF`，只给一个抛出 `ValueError`；成对给出时 `undepleted = None`，组装电路时取器件文件这一对，不读场的未耗尽体区，场缺它也不报错。否则 `solved_undepleted(Path(folder), my_d.voltage, undepleted_area_cm2(my_d))` 读 `bias_file_name(voltage, ".undepleted.json")`：浮点格式，如 `-100.0V.undepleted.json`，零偏含 $-0.0$ 一律为 `0.0V.undepleted.json`。该偏压没登记在节点的 `solved.undepleted` 里时抛出

          ```text
          FileNotFoundError: the field in <folder> has no undepleted bulk at <voltage> V (solved at: <solved>): give <det_name> both undepleted_resistance_ohm and undepleted_capacitance_pF, or make the field again in a fresh node: while this node holds the potential at this bias, the original command does not make its undepleted bulk again (it prints already solved once every requested subtask is done; a TCAD node takes its original import arguments), so first move this folder out of field/nodes/ to keep it (renamed in place, it can still be matched as the old node), then run `raser field <det_name> -bias <voltage>` for a DEVSIM field, or import the original TDR file again for a TCAD field (...)
          ```

          已登记但文件缺失时抛出 `FileNotFoundError: the field in <folder> records an undepleted bulk at <voltage> V, but <V>V.undepleted.json is missing: ...`，补救相同。原节点已登记该偏压的电势时，执行原命令不会重新生成未耗尽层；若全部请求的子任务都已完成，程序会提示 `already solved`（TCAD 节点须沿用原导入参数）。需先把旧节点目录移到 `field/nodes/` 之外保留（仅在原处改名仍可能匹配旧节点），再重新求解或从原 TDR 导入。

     4. **组装电路（`circuit, values = device_circuit(my_d, electrodes, solved_f, row=row, solved_undepleted=undepleted)`）**：
        - 程序从器件文件读取 `bias_resistance_ohm`（$\Omega$）、`coupling_capacitance_pF * 1e-12`（$\text{F}$）和可选的 `metal_resistance_ohm_per_cm`（$\Omega/\text{cm}$）。如果 `cross_section` 中的金属与硅面隔着介质，且器件文件省略了耦合电容，程序将场解中的 `metal.coupling` 乘以条长（cm），得到单条耦合电容（F）。有耦合电容没给偏置电阻时抛出

          ```text
          ValueError: A coupling capacitance needs a bias resistance: without it the electrode has no DC potential
          ```

          在器件文件里补上 `bias_resistance_ohm`。
        - 未耗尽层参数 `undepleted_layer_of(my_d, undepleted)`：器件文件里 `undepleted_resistance_ohm` 与 `undepleted_capacitance_pF` 只给了一项时抛出

          ```text
          ValueError: <det_name> gives <key> alone: the undepleted layer has both undepleted_resistance_ohm and undepleted_capacitance_pF
          ```

          两项都给时取器件文件值（来源记 `"device file"`），否则取场里的 `undepleted`（`"field"`）。
        - 结电容 `junction_capacitance` 依次按器件文件 `capacitance_pF * 1e-12`（`"device file"`）→ 场电容（`row is None` 时为 `solved_f` 里各读出电极自己的值，只列一个读出电极时重复排布的各电极都取它；否则为 `float(row["total"]) * float(my_d.l_y) * 1e-4`，记 `"field"`）→ 器件平板估算 `my_d.capacitance * 1e-12`（`"parallel plate"`）选取。三者都没有时抛出

          ```text
          ValueError: <det_name> has no capacitance: its device file gives none, its field was not asked for one, and the device has no estimate
          ```

          在器件文件里补 `capacitance_pF`，或运行 `raser field <det_name> -bias <voltage> -cv <voltage>` 解电容。
        - `row` 非 `None` 时要求 `row["unit"] == "F/cm"`，否则抛出 `ValueError: The capacitances of the row are in <unit>`。通过后按条长 `l_y * 1e-4`（$\text{cm}$）换算近邻条间互容、组装 `row_of_electrodes`，并定义 `part_of(hit, margin) = part_of_row(my_d, electrodes, hit, margin, solved_f, row)`。
4. **放大器链与脉冲方向**：
   - 生命周期在准备节点输入时经 `READERS["afe"]`（`read_afe`）按 `"+"` 拆开 `amplifier`（多位置配置了 `readout.<位置>.amplifier` 时对应读入 `files["afe__<位置>"]`），对其中的非电缆子电路从组件目录（优先 project 的 `components/afe/`，再 `RASER_COMPONENT_PATH` 与内置 `afe/`）依次解析 `afe/<part>.cir`（子电路语法与内置组件见[前端读出电路组件（`components/readout`）](../components/readout.md)），算出各 `.cir` 文件字节流的 SHA-256 摘要 `"sha256"` 与解析后的 `"stages"`、`"load"`；若链中含内联 `cable`（按出现顺序记作 `cable`、`cable_2` 等），则同步经 `read_cable_snapshot` 读取对应 `afe/<型号>.json`，将其完整组件快照（含 JSON 文件字节流 `"sha256"` 及数据表键）与 `"length_m"` 嵌在 `stages.<电缆级>` 下，一并写入 `files["afe"]` 或 `files["afe__<位置>"]`（不含磁盘路径）；若 `config.json` 或覆盖项经槽位 `readout.amplifier`（或 `readout.<位置>.amplifier`）给出 `<级名>.<元件名>`，生命周期再经 `ACCESSORS["afe"]`（`afe_element_value` / `set_afe_element_value`）读写该快照里对应级（末级负载支持 `.cir` 词干或 `"load"`）唯一物理量键的有限国际单位制数值，改后的 `"stages"` / `"load"` 直接进入 `readout` 节点指纹（在对象里把 `"name"` 写成列表扫描链名时同时写内部元件覆盖会报错）；`waveforms` 优先取 `kwargs["_files"]` 中对应槽位快照的 `"stages"` 与 `"load"`，未传入时回退调用 `named_chain(...)`。找不到 `.cir` 或电缆 JSON 时分别抛出 `FileNotFoundError`，检查组件名拼写或确认文件放进了 `afe/`。
   - 程序在计算时间窗前调用 `chain_at`，快照和原理图保留原电路（内联 `Cable` 级沿用 300.15 K 参考温度保持不变）。只要有一级或末级负载的主子电路含 `X` 实例，或主子电路外有模型、元件等非注释内容，省略温度时整条链沿用原电路。此时显式设置 `amplifier_temperature_K` 会引发以下错误，即使指定 `300.15` 或省略噪声种子也一样。错误信息中的 `load` 表示末级负载。

     ```text
     ValueError: readout.amplifier_temperature_K: the stage <级名> has device models, X instances or content outside its subcircuit. Omit this setting
     ```

     若错误信息包含 `temperature in K of <级名>.<电阻名> must be a finite positive number`，请检查器件温度或显式指定的前端温度与该电阻的 `dtemp` 之和。
   - `pulse_edges(my_d, active_chain, list(circuit.outputs))` 按输出通道顺序给出脉冲方向。`active_chain` 是 `chain_at` 返回的求解电路。
5. **末级读出线缆（`readout.cable`）、校验线长与换算损耗**：
   - 本步仅适用于旧式末级线缆配置 `readout.cable`（内联 `cable` 级在放大器链 `readout.amplifier` / `readout.<位置>.amplifier` 内配置并在第 4 步快照与校验，二者不能同时启用）。生命周期在准备节点输入时经 `READERS["cable"]`（`_read_cable`，转调 `read_cable_snapshot`）读取 `readout.cable` 命名的 `afe/<线缆名>.json`，算出该文件字节流的 SHA-256 摘要 `"sha256"`，并连同校验过的数据表键 `"impedance_ohm"`、`"velocity_factor"`、`"attenuation_db_per_m"`、`"source"` 一起写入 `files["cable"]`（不含磁盘路径）；`waveforms` 调用 `core/readout/cable.py` 的 `cable_of`，优先取 `kwargs["_files"]["cable"]` 里记下的这个快照并按同一公式换算特性阻抗与损耗，未传入时回退调用 `read_cable(<线缆名>)`。`readout.cable` 为 `null` 时不接末级线缆；否则按槽位名字读取组件目录下的 `afe/<线缆名>.json`（键格式见[前端读出电路组件（`components/readout`）](../components/readout.md)），取特性阻抗 $Z_0$（$\Omega$）、速度因子 $\text{VF}$ 与两个频率处的衰减，按[电子学读出（`core/readout`）](../core/readout.md)式 (14)–(16) 换算传播速度 $v$（$\text{m/s}$）与损耗系数 $a_s$、$a_d$。
   - 校验 `readout.cable.length_m`（“通道名 $\to$ 线长（$\text{m}$）”映射）：
     - `circuit.outputs` 的每个输出通道都必须给值；缺某个通道时抛出：

       ```text
       ValueError: readout.cable.length_m.<channel> is missing: give a cable length in m for each output of <det_name> (<outputs>)
       ```

     - 给了电路里没有的通道名时抛出：

       ```text
       ValueError: readout.cable.length_m has unknown channels <unknown>; the outputs of <det_name> are <outputs>
       ```

     - 任意通道的值不是非负有限数（例如负数、`NaN`、`Inf` 或非数值）时抛出：

       ```text
       ValueError: readout.cable.length_m.<channel> must be a finite non-negative number in m, not <value>
       ```

   - 为每个输出通道换算纯延迟 $\tau_r = \ell_r / v$（$\text{s}$）及频域复传递因子 $H_r(f)$。
6. **读两个窗口键、算回落时间 $T_{\text{settle}}$**：
   - 读 `readout.pre_window_ns`（前段长度 $T_{\text{pre}}$，$\text{ns}$）与 `readout.max_post_window_ns`（后段长度上限 $T_{\max}$，$\text{ns}$），两个键都没有默认值。缺哪个就抛出：

     ```text
     ValueError: readout.pre_window_ns is missing: give the length of the baseline before the signal in ns
     ValueError: readout.max_post_window_ns is missing: give the longest settling segment after the signal in ns
     ```

   - 值不是规定范围的数（负数、`NaN`、`Inf`、非数值，`max_post_window_ns` 还不能为 `0`）时抛出：

     ```text
     ValueError: readout.pre_window_ns must be a finite non-negative number in ns, not <value>
     ValueError: readout.max_post_window_ns must be a positive finite number in ns, not <value>
     ```

   - 每个作业对本作业的放大器链算一次 $T_{\text{settle}}$：在电容取第 3 步得到的各电极结电容 `values["junction_capacitance"]["farad"]` 中最大的一个（阻性层器件取 `values["rc_node_capacitance"]["farad"]`）的平板探针电路 `planar_circuit` 上，$1\ \text{fC}$ 电荷在第一个时间箱注入，以 `dt` 为步长求解；求解窗从 $20\ \text{ns}$ 起，未回落就加倍，直到回落或窗长达到 $T_{\max}$。输出偏离静止电平最后一次超过最大偏离 $10^{-3}$ 倍的时刻即 $T_{\text{settle}}$，后段长度取它与 $T_{\max}$ 中较小的一个，定义见[电子学读出（`core/readout`）](../core/readout.md)式 (19)–(21)。链对 $1\ \text{fC}$ 没有响应时，沿用 `chain_sign` 现有的 `ValueError`（见[电子学读出（`core/readout`）](../core/readout.md)的“脉冲极性判定与波形文件写出”）。
   - $T_{\text{settle}} > T_{\max}$、后段被截断时打印一行 INFO，写明 $T_{\text{settle}}$ 至少多长、取用的后段长度，不静默截断：

     ```text
     INFO: readout: the amplifier chain settles in at least <T_settle> ns; the post-window is <T_post> ns (readout.max_post_window_ns)
     ```

7. **求解并写出（`write_waveforms`）**：检查设置后写入文件头和空数据集，再按所选方式计算各事例的电压（在 `current` 的窗前补 $n_{\text{pre}}$ 个、后补 $n_{\text{post}}$ 个零电流时间箱，写出的 `t0` 为 `current` 的 `t0` 减 $n_{\text{pre}}$ `dt`，`count` 按最长电流记录和全部输出的最大线缆延迟统一向上分档，末尾添加零电流箱，见[读出的时间窗](../core/readout.md#读出的时间窗)）。若使用旧式末级 `readout.cable`，程序在网表末级负载前插入无损 `T` 元件，先按未加噪、尚未做末级线缆损耗的电压筛掉最大绝对摆幅 `< 1e-3 * largest` 的通道（`largest > 0` 才保留任何通道），再对保留通道的电压频谱和噪声谱密度分别乘以 $H_r(f)$ 和 $|H_r(f)|$；若使用内联 `cable` 级，信号损耗、反射与电缆自身热噪声已在 `spice.solve` 和 `noise_spectra` 中直接按实际位置计入，按未加噪求解波形筛掉 `< 1e-3 * largest` 的通道后不再额外乘 $H_r(f)$ 或 $|H_r(f)|$。两种模式都按统一窗长合成噪声。程序对每种最终噪声谱仅计算一次 `band_power`，再按种子为各事例的每个通道独立生成时域热噪声，叠加到波形后写入文件。电流文件不含事例时也写出文件头，带种子时也写出噪声谱，`digitizer` 从它给这个位置补纯噪声窗。
8. **写出前端电路图（`_draw_runtime_circuit_plots`）**：在 `write_waveforms` 之后，新写出的 `readout` 节点在其 `nodes/readout/<节点号>/plots/` 下产出与 `--draw` 同源的电路图：按本次实际生效放大器链（含元件覆写，且核验 `.cir` 摘要与节点快照一致）画出 `schematic.png`/`.pdf`，按本次实际生效器件电容（常规器件取电极最大结电容，阻性层器件取单格点电容）画出 `impulse_response.png`/`.pdf` 与 `impulse_response_<安全器件名>.png`/`.pdf`；阻性层器件额外画出物理布局 `network_layout.png`/`.pdf`，电路未超过 `MAX_SCHEMATIC_*` 上限时再画出 `network_schematic.png`。同一作业多槽位共用相同放大器链、`.cir` 摘要、器件名与电容时（如 `cflm` 的 24 块焊盘），这些图完全相同，只画一份：写进其中第一个槽位的节点，并在单作业私有容器 `_job_cache` 里记下已画，其余槽位的节点不再写出副本（24 块焊盘只留 1 套图而非 24 套，同一作业内只执行 1 批 `impulse_responses`，即空载与带载共 2 次电路求解）；阻性层器件的 `network_layout` 与 `network_schematic` 按器件、方阻与电路相同同样只画一份。链、器件或电容任一不同的槽位各画各的；不同作业之间不去重，每个作业各留一套。画之前先只读查找当前目录下 `stage == "afe"` 且 `state == "done"` 的同指纹 `./afe/<链名>/nodes/<节点号>/plots/`，有则直接取用（读取期间发生并发换图缺文件时静默退回本节点重画，不影响主作业），绝不向本节点外写文件。已完成的旧 `readout` 节点在按指纹复用时会跳过 `waveforms()`、不会自动回补 `plots/`；如需为既有旧节点补看前端电路图，可单独运行 `raser readout --draw schematic|impulse_response` 或在新节点中重跑。

## 软件实现

### 源文件分工

- `src/raser/stages/readout.py`：`waveforms(kwargs, position=None, *, pre_screened_window=False)` 做多位置预检、构造 `Detector` 与电极名、定位场节点后委托 `core/field/circuit_parameters.py:device_circuit_of` 与 `core/readout/cable.py:cable_of` 组装器件等效电路与读出线缆，加载前端子电路链、判定脉冲方向并调用 `write_waveforms`；延迟预筛模式（如 `timeres`）通过共享辅助函数 `donor_duration` 与 `donor_windows_from_deposits` 在本槽位 `readout` 运行前只依据本槽位自身的 `deposit.h5`、求解场（含 `core/current/drift.py:drift_window_margin_of` 给出的物理漂移上界余量）与读出设置给出纯噪声供窗元数据，并在延迟运行 `readout.<位置>` 时经 `pre_screened_window=True` 向 `write_waveforms` 传入同一标准窗长作为严格下界 `min_duration_s`（实际漂移超出该下界时抛出 `ValueError`，不静默截断）；`draw_network(kwargs)` 解析目标与 `--set` 覆盖，委托 `core/readout/circuit.py:amplifier_overrides`、`core/readout/network.py` 与 `core/readout/draw_network.py` 求解冲激响应并绘制网络图，本模块只留切片读写、`--draw` 目标与选项解析以及 `network` 节点锁与复用。
- `src/raser/stages/chain.py`：定义按需导入 `readout` 模块的入口 `_waveforms`，在 `COMPONENTS["afe"]`、`SLOTS["readout.amplifier"]`、`READERS["afe"]` 与 `ACCESSORS["afe"]` 注册 `readout.amplifier` → `"afe"`、`read_afe` 与 `(afe_element_value, set_afe_element_value)`，在 `COMPONENTS["cable"]` 与 `READERS["cable"]` 注册 `readout.cable` → `_read_cable`（转调 `read_cable_snapshot`），并在 `readout` 切片设置 `kinds=("readout.amplifier", "readout.cable")`（`tct` 与 `cflm` 同样接入 `"readout.amplifier"` 槽位与 `"afe"`、`"cable"` 读取器/访问器）。
- `src/raser/stages/stage_commands.py`：注册各环节命令；解析目标实验，核对实验含目标环节，设截止环节并切入实验文件夹执行。
- `src/raser/stages/files.py`：给出各环节在当前作业下的输入输出文件路径。

### 核心数据结构

`readout.waveforms(kwargs, position)` 从 `kwargs` 读取：

| 键名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `"det_name"` | `str` | 无 | 当前器件名称 |
| `"_files"` | `dict` | 随器件键 | 组件文件内容，`_files["device"]` 是已写入本次偏压的器件配置字典；由生命周期调度时 `_files["afe"]` 还带放大器链快照（`name`、`sha256`、`stages`、`load`） |
| `"small_signal"` | `bool` | 无 | 是否使用小信号卷积，缺省为 `False` |
| `"amplifier_temperature_K"` | `float` | $\text{K}$ | 放大器链电阻的热噪声温度，支持调温时默认采用本槽位的器件温度 |
| `"amplifier"` | `str` | 无 | 以 `"+"` 连接的前端放大器与末级负载子电路链 |
| `"sheet_resistance"` | `float \| None` | $\Omega$ | 阻性层器件的方阻覆盖值 |
| `"irradiation_flux"` | `float \| None` | $\text{cm}^{-2}$ | 本次运行的辐照注量（`field.irradiation_flux`，$1\ \text{MeV}$ 中子等效注量）；为 `None` 时取 `my_d.irradiation_flux` |
| `"seed"` | `int \| None` | 无 | 热噪声的随机种子；无种子的工作流（如 `tct`）为 `None`，不叠加噪声 |

组装器件等效电路返回的 `values`（序列化写进波形文件的 `device_circuit` 属性）：

| 键名 | 适用器件与结构 | 单位 | 含义 |
| --- | --- | --- | --- |
| `"junction_capacitance"` | 常规器件：`{"farad": {电极名: float}, "from": str}` | $\text{F}$ | 各读出电极的耗尽层结电容及来源（`"device file"`、`"field"` 或 `"parallel plate"`） |
| `"between_electrodes"` | 常规器件：`{"farad": list[float], "from": "field"} \| None` | $\text{F}$ | `farad` 给出单侧第 $1, \dots, N$ 近邻的总互容。独立金属读出还记录金属间互容 `metals_farad` 和金属与相邻注入条的互容 `metal_to_implant_farad`。未使用条阵列场解时为 `null`。 |
| `"bias_resistance"` | 常规器件：`{"ohm": float} \| None` | $\Omega$ | 单电极偏置电阻（未配置为 `null`） |
| `"coupling_capacitance"` | 常规器件：`{"farad": float, "from": str} \| None` | $\text{F}$ | 单电极耦合电容，优先使用器件值 `"device file"`，其次使用场解 `"field"`，无耦合时为 `null`。 |
| `"metal_resistance"` | `{"ohm": float} \| None` | $\Omega$ | 金属条等效串联电阻 $r_{\mathrm m}L/3$，未设置时为 `null`。 |
| `"between_ports"` | `{"farad_per_cm": float, "frequency_hz": float} \| None` | F/cm，Hz | 构建整行电路时，程序按长条阵列模型计算中间读出极与左右两个近邻读出极的合计电容，记录单位长度电容及频率（100 kHz）。其他情况为 `null`。 |
| `"undepleted_layer"` | 常规器件：`{"ohm": float, "farad": float, "from": str} \| None` | $\Omega$, $\text{F}$ | 未耗尽层并联电阻、电容及来源（已全耗尽为 `null`） |
| `"rc_node_capacitance"` | 阻性层器件：`{"farad": float, "from": str}` | $\text{F}$ | 阻性层单个 RC 格点对背面的电容及来源 |
| `"sheet_resistance"` | 阻性层器件：`{"ohm": float, "from": str}` | $\Omega$ | 阻性层方阻及来源（`"chosen"`、`"device file"` 或 `"implanted layer"`） |
| `"coupling_per_area_f_m2"` | 阻性层器件：`float \| None` | $\text{F/m}^2$ | 读出条或焊盘下方介质层的单位面积耦合电容（直连时为 `null`） |

## 接口

### 选项与配置键

本环节能设的只有下表这些；保存通道的相对摆幅阈值 `PART_EDGE = 1e-3`、频域噪声分析的频段固定。设置在 `config.json` 的 `readout` 段中给出（单值是固定取值，列表是扫描取值），普通命令只读 `config.json`、不写回它。共用运行参数（`-s`、`--seed`、`-b`、`-t`、`-mem`、`--dry-run`）见[命令行接口（`raser`）](../cli.md)和[实验、扫描点与种子](../lifecycle/experiments.md)；上游各环节的设置写在各自的段里，见[能量沉积环节（`stages/deposit`）](deposit.md)和[载流子输运与感应电流环节（`stages/current`）](current.md)。配置键的“示例里的值”是 内置模板 `HPK-Si-PiN` 的 `signal/config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”。器件文件键一行写的是器件文件里的写法。

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `[路径]` | 当前文件夹 | 无 | 实验文件夹、器件项目目录，或一个器件名或器件文件。器件名先按[命令行接口（`raser`）](../cli.md)的规则定下 `./<器件>/`：没有而名字是内置模板时先复制模板，读它的 `signal/config.json`；不是模板的组件库器件用 `./<器件>/`。省略路径时，`--draw network` 使用当前目录，其余模式要求当前目录有 `config.json` |
| `--draw [模式]` | `schematic`（默认） | 无 | `schematic`（或不写模式）画放大器链静态前端原理图，不启动 `ngspice`；`impulse` 或 `impulse_response` 按电路选择求解器，计算 $1\ \text{fC}$ 确定性冲激响应；`network` 绘制阻性层器件的冲激响应、俯视布局和小型网络的电路图 |
| `--at <x,y>` | 无（沿中线扫描） | $\mu\text{m}$ | `--draw network` 的冲击点，2 个有限浮点数为 $(x, y)$，1 个为 $x$ 且 $y = l_y/2$；非数字、空值、多于 2 个或 `NaN`/`Inf` 报错，落在 RC 格点范围外报错；只与 `--draw network` 连用 |
| `--set <地址>=<值>` | 无（读取实验设置） | 随设置而定 | 只覆盖本次 `--draw network` 的设置，可重复传入 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `"+"` 连接的 `afe/<名称>.cir` 子电路链（前几项是双端口放大级或内联 `cable`，末项是单端口负载）；可写成带 `"name"` 的对象以 `readout.amplifier.<级名>.<元件名>` 覆盖或扫描主子电路内元件的国际单位制数值，或在 `cable`、`cable_2` 等键下配置内联电缆型号 `name` 与长度 `length_m`（扫描链名列表时不可同时在对象内写内部覆盖）。多位置实验中所有信号位置均给出各自 `<位置>.amplifier` 时可省略 |
| `readout.<位置>.amplifier` | 省略（继承公共 `readout.amplifier`） | 无 | 多位置实验的按位置完整放大器链槽位（如 `ref.amplifier`、`dut.amplifier`），写法与 `readout.amplifier` 相同（支持元件覆写与内联 `cable`）；设为 `null` 或省略时沿用公共 `readout.amplifier`；每个位置只将自身实际使用的链、元件覆写与组件摘要写入该位置的 `readout.<位置>` 节点指纹 |
| `readout.small_signal` | 省略（默认 `false`） | 无 | 仅接受布尔值，`true` 启用小信号卷积。字符串、数字和 `null` 均引发 `ValueError` |
| `readout.amplifier_temperature_K` | 省略（支持调温时采用器件 `temperature`） | $\text{K}$ | 各放大级和末级负载的电阻热噪声温度，可扫描。布尔值、字符串、`null`、非有限值和非正数均引发 `ValueError`。 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖阻性层器件的方阻；对常规器件给出会抛出 `ValueError` |
| `readout.cable` | `null`（不接线缆） | 无 | 读出线缆组件槽位：填线缆组件名（如 `"Belden8259"`）或含 `name` 与 `length_m` 的对象；显式写 `null` 时不接线缆 |
| `readout.cable.length_m` | 接 `readout.cable` 时必选（如 `{"top": 1.5}`，条形器件 `{"strip1": 2.0, "strip2": 2.0, ...}`） | $\text{m}$ | “通道名 $\to$ 线长”对象；`readout.cable` 不为 `null` 时必须覆盖电路全部输出通道，不能含电路里没有的通道名，值须为非负有限数 |
| `readout.pre_window_ns` | `15` | $\text{ns}$ | 前段（基线段）的长度，非负有限数，必填，没有默认值；在 `current` 的窗前补这么长的零电流段，下游用它估基线，噪声在这一段同样合成；示例取 `15`：SantaCruz+Gali52 链的噪声积分相关时间约 0.13 ns，15 ns 的前段约含 115 个独立噪声样本，基线均值的误差约为噪声的 1/11；前段长度随 `readout.h5` 的属性 `pre_window` 传给重建，重建只用前段里的采样估基线 |
| `readout.max_post_window_ns` | `1000` | $\text{ns}$ | 后段长度的上限，正的有限数，必填，没有默认值；后段取放大器链回落时间与它中较小的一个，电荷灵敏放大器的衰减在百微秒量级，所以需要这个上限 |
| `field.voltage` | `200.0`（写 `null` 时取器件文件里的偏压） | $\text{V}$ | 属于 `field` 段：偏压，用来找场并判定收集电荷的极性 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 属于 `field` 段：找场时用的辐照注量 |
| 器件文件键 `read_out_contact`、`read_ele_num`、`electrodes`、`l_y`、`p_x`、`p_y`、`x_ele_num`、`y_ele_num` | 见 `components/device` 页 | $\mu\text{m}$ / 个 | 决定读出电极名称、布局（`"pad"`、`"strip"`、`"pixel"`）、条长与 RC 格点尺寸 |
| 器件文件键 `temperature` | 见器件文件 | $\text{K}$ | 器件电阻的工作温度，也是支持调温的前端的默认温度。组装器件电路时就写入各电阻行，无噪声运行也需要这个键 |
| 器件文件键 `capacitance_pF` | 无（可选） | $\text{pF}$ | 直接给出的单电极耗尽层结电容（或阻性层 RC 格点电容），优先于场电容与平板估算 |
| 器件文件键 `bias_resistance_ohm` | 不写（可选） | $\Omega$ | 常规器件单电极偏置电阻；读出极经耦合电容接出时必须给 |
| 器件文件键 `coupling_capacitance_pF` | 不写（可选） | $\text{pF}$ | 常规器件单电极交流耦合电容，优先于场给出的值 |
| 器件文件键 `metal_resistance_ohm_per_cm` | 不写（可选） | $\Omega/\text{cm}$ | 条形器件金属条单位长度的电阻 |
| 器件文件键 `undepleted_resistance_ohm`、`undepleted_capacitance_pF` | 不写（可选） | $\Omega$, $\text{pF}$ | 常规器件未耗尽层并联电阻与电容，必须成对给出；不给时从场里读 |
| 器件文件键 `resistive_layer` | 无（可选） | $\Omega$, $\text{cm}^{-2}$, $\mu\text{m}$, $^\circ\text{C}$ | 阻性层配置块，含方阻 `sheet_resistance`（或铝注入参数 `implanted`、`thickness`、`anneal`）、读出条 `strips` 或焊盘 `pads`、接地接触 `grounded` 及可选介质层 `coupling`（`thickness`、`permittivity`） |

### 按位置连接电缆

`amplifier` 中的 `+` 按器件到负载的顺序连接元件。下面的 `readout` 片段只在被测道的前放和主放之间加入一段电缆。

```json
{
  "ref.amplifier": "SantaCruz+Gali52+Termination50",
  "dut.amplifier": {
    "name": "SantaCruz+cable+Gali52+Termination50",
    "cable": {"name": "Belden8259", "length_m": 1.0}
  }
}
```

- 每个信号位置优先使用自己的 `readout.<位置>.amplifier`，未指定或设为 `null` 的位置沿用公共 `readout.amplifier`。所有信号位置都已指定非空配置时可以省略公共 `readout.amplifier`。任一活动信号位置缺少电路时，程序在启动作业前报错并指出缺失的位置名。
- 把 `cable` 放在前放之前、两级之间或负载之前。最后一项必须是负载。每段都在连接顺序中写作 `cable`，参数按出现顺序分别写在 `cable`、`cable_2` 等对象下。每段都要指定型号 `name`（对应 `afe/<型号>.json`）和长度 `length_m`。单输出直接填写米数（或按该输出名给对象），多输出按本位置的输出名逐一填写。长度必须有限且非负，零长度表示直接相连；`cable.length_m` 与 `cable.name` 同样支持列表扫描。
- 旧配置的 `readout.cable` 仍对所有位置生效，沿用原有的负载前电缆算法。若它非空且任一活动位置的有效电路又列出内联 `cable`，在作业启动前报告冲突。每个位置只在自身的 `readout.<位置>` 节点中记录实际使用的元件顺序、参数与组件文件 SHA-256 摘要：未启用惰性预筛时（如 `timeres` 的 `require="ref"` 或一般多位置实验），修改 `dut.amplifier` 不改变 `readout.ref` 节点指纹，修改未使用的公共 `amplifier` 也不改变已单独配置的节点指纹；在启用[惰性预筛](../bench/timeres.md#惰性预筛)的 `timeres`（`require` 依赖 `dut` 触发）下，两道存在单向预筛依赖：`digitizer.dut` 的节点指纹直接包含参考道生效放大器链（`readout.ref.amplifier` 或回退到的公共 `readout.amplifier`）以计算含内联电缆延时的供窗元数据，因此修改 `ref.amplifier` 会复用 `readout.dut` 但使 `digitizer.dut`（及 `readout.ref`）重算；反过来，修改 `dut.amplifier` 虽不改变 `readout.ref` 自身的放大器配置，但因 `readout.dut` 与 `digitizer.dut` 变化，`current.ref`、`readout.ref` 与 `digitizer.ref` 仍会随预筛上游重算。

### 读写的文件

- **读：`<器件 project>/field/nodes/<节点号>/` 场节点里的电路文件**（`<V>V.undepleted.json`、`weightingfield/<electrode>/Capacitance_<bias>V.json`）。常规器件从中取结电容、未耗尽层的 RC 参数和条形行的条间互容；格式见[场求解与加载（`core/field`）](../core/field.md)。
- **读：`current` 节点里的 `current.h5`**（多位置实验里每个位置一个 `current.<位置>.h5`）。取 `electrodes`、`dt`（$\text{s}$）和逐事例感应电流；格式见[载流子漂移与感应电流（`core/current`）](../core/current.md)。
- **写：`nodes/readout/<节点号>/readout.h5`**（多位置实验里每个位置有各自的 `readout.<位置>` 切片节点，写各自节点下的 `readout.<位置>.h5`）。上游有记录事例、且（多位置下）该位置有电流文件时写出，先删旧文件再逐事例追加。底层读写函数见[电子学读出（`core/readout`）](../core/readout.md)，HDF5 属性与数据集如下：

  | 类别 | 名称 | 形状与类型 | 单位 | 含义 |
  | --- | --- | --- | --- | --- |
  | 属性（`attrs`） | `dt` | 标量，`float64` | $\text{s}$ | 采样时间箱宽度 |
  | 属性（`attrs`） | `electrodes` | `(outputs,)`，变长字符串数组 | 无 | 电路全部可能输出的读出通道名 |
  | 属性（`attrs`） | `pulse_edge` | `(outputs,)`，变长字符串数组 | 无 | 与 `electrodes` 一一对应的脉冲方向，`"rising"` 或 `"falling"` |
  | 属性（`attrs`） | `pre_window` | 标量，`float64` | $\text{s}$ | 前段长度，即配置键 `readout.pre_window_ns` 换算成秒 |
  | 属性（`attrs`） | `device_circuit` | 标量，JSON 字符串 | $\text{F}$, $\Omega$, $\text{F/m}^2$ | 器件等效电路各参数值及来源（结构见上文 `values` 表） |
  | 数据集（`datasets`） | `event` | `(events,)`，`int64` | 无 | 记录事例的 Geant4 编号 |
  | 数据集（`datasets`） | `t0` | `(events,)`，`float64` | $\text{s}$ | 每个事例首个时间箱的左边界时刻 |
  | 数据集（`datasets`） | `count` | `(events,)`，`int64` | 箱 | 每个事例的波形采样点数 |
  | 数据集（`datasets`） | `stored` | `(events,)`，`int64` | 个 | 该事例存储波形的通道数（无电流事例为 `0`） |
  | 数据集（`datasets`） | `index` | `(sum(stored),)`，`int64` | 无 | 被存储通道在 `electrodes` 中从 `0` 起的下标，按 `stored` 切分到各事例 |
  | 数据集（`datasets`） | `voltage` | `(sum(stored * count),)`，`float64`（`gzip` 压缩） | $\text{V}$ | 按事例和存储通道依次展开的时间箱中心输出电压，每通道占所属事例的 `count` 个点 |
  | 数据集（`datasets`） | `noise_frequency` | `(frequencies,)`，`float64` | $\text{Hz}$ | 噪声谱的频率点 |
  | 数据集（`datasets`） | `noise_density` | `(outputs, frequencies)`，`float64` | $\text{V}/\sqrt{\text{Hz}}$ | 各输出的噪声幅度谱密度，含电缆，即给存了的波形加噪声所用的谱；`digitizer` 从它抽未命中事例的纯噪声窗 |
  | 数据集（`datasets`） | `enc`、`enc_index` | `(events,)`，`float64`、`int64` | $e$、无 | 各事例的等效噪声电荷和对应电极的下标；加噪声且各输出与电极同名时才有，见[等效噪声电荷](../core/readout.md#等效噪声电荷) |
  | 数据集（`datasets`） | `enc_injection` | `(outputs,)`，`float64` | $e$ | 各输出对瞬间注入的等效噪声电荷，条件同上 |
  `readout` 采用节点版本 `9`，支持调温的前端默认跟随传感器温度。所有电路都需要重新计算旧版本的读出及下游结果，包括含 `SantaCruz` 的电路。上游输入相同时仍可复用已有电流。冲激响应图和阻性网络节点仍采用 `version: 1`。历次版本变化见[节点与指纹](../lifecycle/slices.md#节点与指纹)。

- **写：`nodes/readout/<节点号>/plots/`**。本次实际生效的前端电路图，同一作业内链、`.cir` 摘要、器件与电容相同的槽位只在第一个槽位的节点里留一份：`schematic.png`（与 `.pdf`）、`impulse_response.png`（与 `.pdf`）与 `impulse_response_<安全器件名>.png`（与 `.pdf`，文件名按 `device_figure_stem` 扁平编码并在过长时截断加摘要，图例保留原器件名）；阻性层器件额外含 `network_layout.png`（与 `.pdf`）及未超上限时的 `network_schematic.png`。
- **写：`./afe/<链名>/nodes/<节点号>/`**（只在 `--draw schematic` 或 `--draw impulse_response` 时；写到一半是持锁写者自己的 `<节点号>.<进程号>_<随机数>.part`）。含 `node.json` 与 `plots/` 下的 `schematic.png`/`.pdf`（`--draw schematic`）或 `impulse_response.png`/`.pdf` 及有器件时的 `impulse_response_<安全器件名>.png`/`.pdf`（`--draw impulse_response`）。
- **写：`nodes/readout/<节点号>/node.json`**。记下本节点的输入，以及代码版本和运行状态。其中放大器链快照由 `read_afe` 写入 `inputs.components.afe`（单位置或沿用公共 `readout.amplifier` 时）或 `inputs.components["afe__<位置>"]`（多位置配置了 `readout.<位置>.amplifier` 时），包含链名 `"name"`、链上每个不重复 `.cir` 组件文件字节流的 SHA-256 摘要映射 `"sha256"` 与解析后的 `"stages"`、`"load"`（不含磁盘路径）；若链中含有内联 `cable` / `cable_2` 级，每段电缆的完整组件快照（含 JSON 文件字节流 `"sha256"` 及 `"name"`、`"impedance_ohm"`、`"velocity_factor"`、`"attenuation_db_per_m"`、`"source"`）与 `"length_m"` 直接嵌在对应 `stages.<电缆级>.component` 和 `stages.<电缆级>.length_m` 下，即使旧式 `readout.cable` 为 `null` 也完整进入指纹；旧式末级线缆快照则由 `read_cable_snapshot` 写入 `inputs.components.cable`（不含磁盘路径；`readout.cable` 为 `null` 时没有这一项）。改动链中任意 `.cir` 文件或线缆 JSON 的内容、或用同名本地/`RASER_COMPONENT_PATH` 文件覆写时，`readout` 与下游节点都会算出新节点号并重算（内容未变时确定性复用原节点），上游 `deposit` 与各位置自身的 `current` 不读 `afe` 与 `cable`、照常复用（但在 `timeres` 惰性预筛下，`dut` 读出变化使 `digitizer.dut` 变化，从而连带重算 `current.ref`）。
- 完整运行发布后，从 `readout/` 查看该环节的结果，扫描时使用 `points/<点名>/readout/`。只有多个作业才在环节下按作业号分目录。只运行到本环节时，程序保留原有的公开视图。
- **写：`<project>/network/<节点号>/`**（只在 `--draw network` 时；器件目标时为 `<器件 project>`，实验目标时为实验自身的 `<project>`；写到一半是持锁写者自己的 `<节点号>.<进程号>_<随机数>.part`，见[片与重跑](../lifecycle/slices.md#加锁)）。`network.h5`、`node.json`，以及 `plots/` 下的 `network_layout.png`（与 `.pdf`）、`network_waveforms.png`（与 `.pdf`）和扫描时的 `network_sharing.png`（与 `.pdf`），小网络的 `network_schematic.png`；`network.h5` 的属性 `dt`（$\text{s}$）、`charge`（$\text{C}$）、`electrodes` 与 `device_circuit`，数据集 `point` 形状为 `(points, 2)`，单位 $\mu\text{m}$，是各冲击点的 $(x, y)$，数据集 `voltage` 形状为 `(points, outputs, bins)`，单位 $\text{V}$，是冲击各点时各读出电极在时间箱中心的输出电压。
