# 出图（`supports/figures`）

RASER 画的每一张图，不论出自哪个环节、实验还是资产，也不论用 matplotlib 还是 ROOT 画，都经 `raser.supports.figures` 取样式、存文件。

## 格式

每张图同时存两份：

- `.png`：200 dpi，给文档和快速查看；
- `.pdf`：矢量图，给细看和放进文章。

用 ROOT 画的图再多存一份 `.root`，里面是画布本身，可以在 ROOT 里重新打开、改坐标范围或取数据。Geant4 离屏画出的几何与径迹图只有 `.png`。

## 尺寸与字体

- 单幅图名义画幅 6 × 4 英寸（200 dpi 下名义 1200 × 800 像素，matplotlib 保存时带 `bbox_inches="tight"` 实际像素略有浮动）；ROOT 画布同为 1200 × 800 像素。几幅并排时默认每幅仍是 6 × 4 英寸、整张图按行列放大（外置长图例时可按需增高画幅）。
- 无衬线字体：matplotlib 用默认的 DejaVu Sans，ROOT 用 Helvetica（字体号 43，字号按像素计）。轴标题 12 pt，刻度和图例 10 pt。
- 常规图不写总标题，图是什么由文件名和文档里的图注说明；单对象 `--draw` 图（如器件、网格、材料和放大器链图）在上方写以对象名开头的标题。几幅并排时，每幅可以有一行小标题，只写区分这几幅的量，例如 `CFD 30%`。
- 刻度朝内，四边都有刻度；图例无边框；ROOT 不画统计框。
- 二维分布用 viridis 色表（ROOT 为 `kViridis`）。

## 坐标轴与单位

轴标题用英文，写成 `量名 [单位]`：量名首字母大写、用完整的词；无量纲量不加方括号，例如 `Charge collection efficiency`。直方图等计数的纵轴写 `Events`，刻度只取整数，由 `events(axis)` 设好；ADC 码直方图 `adc_code` 的每格计的是采样点数，纵轴写 `Samples`，见[数字化器](../core/digitizer.md)。计数轴一律用线性轴。电极编号这类只取整数的量，轴刻度也只取整数，由 `integers(axis)` 设好。单事例波形的时间轴以时间零点为基准，不随单个事例或单个电极的峰移动：感应电流图同一节点画的各事例共用一条时间轴，从时间零点到其中最晚的电流末端，记录窗外画零电平（见[载流子漂移与感应电流](../core/current.md)）；采样波形图 `samples_<事例号>` 同一节点共用一个时间窗，是本节点各条记录的整个跨度（见[数字化器](../core/digitizer.md#绘图输出)）。

画图时把数据换算成下表的单位：先把数据化成国际单位制（场求解给出的长度是 cm、电场是 V/cm、掺杂是 cm⁻³，要先化成 m、V/m、m⁻³），再除以 `UNIT[<单位>]`。刻度上不出现 `×10⁻⁹` 这类公共乘子；跨好几个数量级的量（漏电流、掺杂浓度、俘获率）用对数轴。

| 量 | 单位 | 轴标题示例 |
| --- | --- | --- |
| 单事例波形的时间 | ns | `Time [ns]` |
| 时间差、时间分辨 | ps | `CFD 30% - truth [ps]` |
| 感应电流 | μA | `Current [μA]` |
| 漏电流 | A，对数轴 | `Leakage current [A]` |
| 偏压 | V，取绝对值 | `Reverse bias [V]` |
| 放大器输出、数字化后的电压 | mV | `Amplitude [mV]` |
| 器件内的位置、深度 | μm | `Depth [μm]` |
| 装置的尺寸 | mm | `x [mm]` |
| 电场 | kV/cm | `Electric field [kV/cm]` |
| 电势、权重势 | V，权重势无量纲 | `Weighting potential` |
| 权重场 | cm⁻¹ | `Weighting field [cm⁻¹]` |
| 掺杂浓度 | cm⁻³，对数轴 | `Doping [cm⁻³]` |
| 俘获率 | s⁻¹，对数轴 | `Trapping rate [s⁻¹]` |
| 电容 | pF | `Capacitance [pF]` |
| 电荷 | fC | `Charge [fC]` |
| 沉积能量 | keV | `Deposited energy [keV]` |

μ 写成 Unicode 字符 `μ`，在 ROOT 里写成 `#mu`。

## 颜色

同一种东西在所有图里用同一种颜色：

| 画的是 | 颜色 |
| --- | --- |
| 电子 | 蓝 `#1f6fb4` |
| 空穴 | 红 `#d1352b` |
| 雪崩倍增产生的电子 | 浅蓝 `#5bb6e8` |
| 雪崩倍增产生的空穴 | 橙 `#f08a3c` |
| 总和（总电流、总电荷） | 黑 |
| 初始沉积点 | 灰 `#808080` |
| 阈值、均值等参考线 | 黑色虚线 |
| 器件内部的分界 | 灰色细虚线 |
| 拟合曲线 | 黑色实线 |
| 直方图 | 灰蓝 `#6c8ebf` 填充 |

一张图里画几条同类曲线时：按数值排列的（扫描点的偏压、CFD 分数）从 viridis 色表等距取色；没有先后的（几块器件、几种定时方法）按 Okabe–Ito 八色依次取。ROOT 用同一组颜色，由 `root_color` 换成颜色号。

## 文件名

- 小写英文，词之间用 `_`，说清画的是什么，例如 `electric_field`、`drift_path`。
- 不写器件名、实验名和节点号：图所在的节点已经说明这些。
- 单事例的图在图名后接事例号：`current_17` 是事例 17 的感应电流。事例号与本节点数据文件里的 `event` 一致。
- 同一节点里按偏压、电极等区分的图，在图名后接带单位的取值或编号：`electric_field_200V`、`current_17_electrode_2`。数值写成最短形式：`200.0` 写作 `200`，`0.5` 写作 `0.5`，负数保留负号：`electric_field_-200V`。单位照它本来的大小写。

## 放在哪

| 图 | 位置 |
| --- | --- |
| 环节的图 | 本环节节点里的 `plots/`：`<实验>/nodes/<环节>/<节点号>/plots/` |
| 器件的场的图 | `./<器件>/field/nodes/<节点号>/plots/`（Gmsh 网格资产纯网格图在 `./<器件>/field/mesh/<M>/plots/mesh.{png,pdf}`） |
| 单个扫描点的统计图 | 这个点的 `analysis` 节点里的 `plots/` |
| 跨扫描点的趋势图 | `<实验>/analysis/plots/` |
| 前端电路的原理图和冲击响应（`--draw`） | `./afe/<链名>/plots/`（正常仿真写入 `nodes/readout/<节点号>/plots/`） |
| 材料模型的曲线（`raser model --draw <材料>`） | `./model/<材料>/plots/`（`node.json` 位于指纹节点根目录 `./model/<材料>/<M>/`） |
| 独立绘图命令的链接（`--draw`） | `raser field --draw` 写入 `<project>/field/mesh_check/plots/`，`raser device --draw` 写入 `<project>/device_draw/plots/`，`raser deposit --draw` 写入 `deposit_vis/plots/`（`node.json` 均保存在各指纹节点根目录） |

不扫描时，直接从 `<实验>/<环节>/` 查看结果，例如 `trigger/plots/trigger_amplitude.png` 和 `analysis/result.json`。扫描时，各点的环节位于 `points/<点名>/<环节>/`，例如 `points/voltage_100/current/`。只有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。共享场和每个点的分析都不分作业。多槽位保留环节名中的槽位，例如 `reconstruction.front1`。 不扫描时，`analysis/` 指向该点的分析节点。扫描时，`points/<点名>/analysis/` 指向各点的分析节点。只有实验汇总多个扫描点时，根目录才有跨点的 `analysis/`，其中 `points.json` 保存统计表，`plots/` 保存趋势图。 独立绘图命令在绘图完成或复用节点后，通过相对软链接展示结果并打印公开路径。读出绘图在 `plots/` 下为每张图建立链接，其他独立绘图节点通过 `plots/` 目录链接展示。图和 `node.json` 仍保存在指纹节点中。

## 各环节的图

除各实验和应用特有的图外，各环节按以下清单出图。“单事例”的图画前 `<环节>.plots` 个记录事例，这个选项和它的默认值写在各环节页里；其余每个节点画一张。实验和应用（telescope、tct、bmos、cflm 等）自己特有的图照同样的规矩画，放在它们读写的那个环节的节点里。field 沿深度的各张剖面图（`doping`、`potential`、`electric_field`、`trapping_rate`、`weighting_potential`、`weighting_field`）在器件内部的每一处分界画一条竖线；分界取掺杂浓度在相邻网格点之间变化一个数量级以上的位置，例如 PN 结、高阻层与衬底的交界。

| 环节 | 图名 | 画的是 | 张数 |
| --- | --- | --- | --- |
| field | `mesh`、`mesh_doping` | DEVSIM 1D/2D/3D 场节点建网自动产出的网格与节点净掺杂图（1D 不画 `mesh`，同时保留 `doping.{png,pdf}`；外接 TCAD `-ext` 与 `sde` 跳过 `mesh_draw`）；Gmsh 网格资产发布时在 `field/mesh/<M>/plots/mesh.{png,pdf}` 产出纯网格图；`raser field --draw <器件>` 写入 `<project>/field/mesh_check/plots/` | 每个 DEVSIM 场节点一张 / 每个 Gmsh 网格资产或 `mesh_check` 节点一张 |
| field | `doping` | 掺杂浓度沿深度的剖面 | 每个节点一张 |
| field | `iv` | 漏电流随反向偏压 | 每个节点一张 |
| field | `cv` | 左：电容随反向偏压；右：$1/C^2$ 随反向偏压 | 每个节点一张 |
| field | `electric_field_<V>V`、`potential_<V>V` | 电场、电势沿深度的剖面；二维、三维器件再加一条横向剖面和一张二维切面 | 每个偏压一张 |
| field | `weighting_potential_<电极>_<V>V`、`weighting_field_<电极>_<V>V` | 权重势、权重场沿深度的剖面，二维、三维同上 | 每个读出电极、每档算了权重场的偏压一张 |
| field | `trapping_rate_<V>V` | 电子和空穴的俘获率沿深度的剖面 | 有辐照时每个偏压一张 |
| field | `device_circuit_<V>V` | 器件侧等效电路原理图与溯源参数表：按实际 SPICE 网表支路生成，为指向不可变电路指纹产物 `device_circuit_<V>V_<C[:12]>.{png,pdf}`（附 `.json`）的软链接；复用场节点但电路参数变化时新建 `<C[:12]>` 并更新软链接、不覆盖旧图且不改变场节点指纹（显式跳过 `direct_edep`、HEMT、`outer_edge_section`、无 `strips`/`pads` 合成阻性层及重复条带 TCAD 导入） | 权重场电容与所需未耗尽层就绪后每个适用偏压一张 |
| deposit | `g4_geometry` | Geant4 装置几何和前 `deposit.plots` 个记录事例的径迹，白底 | 使用 Geant4 源且 `deposit.plots > 0` 时每个沉积节点一张 PNG |
| deposit_vis | `g4_geometry` | 只凭配置画出的装置与源静态布局图：等比例三维斜视图与 `y-z` 侧视图，`mm` 坐标，槽位/物体/头模/准直器/源位置与发射方向箭头、图例与注记；不启动 Geant4，不写沉积或出射文件（带记录事例径迹的 Geant4 图请设 `deposit.plots > 0` 并运行 `raser deposit`） | `raser deposit --draw` 写出 `deposit_vis/plots/g4_geometry.png` |
| deposit | `deposited_energy` | 本节点全部事例在器件里的沉积能量分布（规划设计，现行代码尚未生成） | 每个节点一张（待实现） |
| current | `drift_path_<事例号>` | 上：器件三维边界和电子、空穴的漂移轨迹；下：在 $x$-$z$ 平面的投影 | 单事例 |
| current | `current_<事例号>` | 读出电极上电子、空穴、雪崩倍增载流子和总的感应电流；多个电极时每个电极一张，后接 `_electrode_<编号>` | 单事例 |
| current | `charge_per_electrode_<事例号>` | 条形、像素器件各电极收集的电荷 | 单事例 |
| current | `collected_charge` | 本节点全部事例收集的总电荷分布（规划设计，现行代码尚未生成） | 每个节点一张（待实现） |
| readout | `schematic`、`impulse_response`、`impulse_response_<安全器件名>`（阻性层器件另附 `network_layout`，规模未超上限时另附 `network_schematic.png`） | 前端放大器链各部件原理图与 $1\ \text{fC}$ 冲激响应（有器件结电容时额外产出 `impulse_response_<安全器件名>.{png,pdf}`，无电容器件仅画空载 `impulse_response.{png,pdf}`；文件名对特殊字符作单文件名编码）；正常仿真写入 `nodes/readout/<节点号>/plots/`，同一作业内链、器件与电容相同的槽位只画一份、写进第一个槽位的节点（由 `_job_cache` 记下，其余槽位不留副本），并优先取用已有独立节点（命中时 0 次额外 `ngspice` 求解；未命中时先求 1 次空载响应，仅器件有电容时再做第 2 次求解），独立 `raser readout --draw`（默认 `schematic`）或 `--draw impulse\|impulse_response` 按指纹节点写入 `./afe/<链名>/plots/` | 每个作业每组相同的链、器件与电容一份 / 每组指纹输入一个节点 |
| readout | `network_layout`、`network_waveforms`、`network_sharing`、`network_schematic` | `raser readout --draw network` 绘制阻性层俯视布局和响应波形，扫描时另绘电荷共享图，小型网络另绘电路图 | 每个网络节点一组 |
| digitizer | `samples_<事例号>` | 模拟波形叠上数字化后的样点 | 单事例 |
| trigger | `trigger_amplitude` | 记录与丢弃的事例的幅度分布，画出触发阈值 | 每个节点一张 |
| reconstruction | `hitmap`、`hitmap_<位置>` | 独立像素器件单团簇击中 $(\bar{x}_c, \bar{y}_c)$ 二维像素分布（线性坐标轴、线性色标，$x$ 与 $y$ 等比例；`<位置>` 仅含 `[a-z0-9]` 及单个内部 `_` 时原样保留，否则转为小写下划线并附原始槽位名 UTF-8 SHA-256 前 6 位十六进制） | 每个独立像素重建节点（有单团簇事例时）一张 |
| reconstruction | `features_<事例号>` | 数字波形的上升沿一段，标出基线、幅度、阈值线上的 ToA，以及配置里 `reconstruction.fractions` 各比例的 CFD 时刻（规划设计，现行代码尚未生成） | 单事例（待实现） |
| analysis | `efficiency` | 电荷收集效率（任一事例值大于 `1 + 10⁻⁶` 时标为每沉积对收集电荷 `Collected charge per pair`）分布，虚线为均值 | 每个扫描点一张 |
| analysis | `amplitude` | 记录事例的幅度分布，虚线为幅度阈值 | 每个扫描点一张 |
| analysis | `time_difference` | 每种定时方法的时刻减真实时刻的分布和截断高斯拟合，一种方法一幅 | 每个扫描点一张 |
| analysis | `resolution_of_fraction` | 时间分辨随 CFD 分数 | 每个扫描点一张 |
| analysis | `pair_time_difference_dut_ref` | S+B 末轮拟合窗口内的时间差直方图和拟合曲线 | 每个双道定时点一张 |
| analysis | `pixel_residual` | 逐像素读出器件单团簇事例的团簇位置减真值，$x$、$y$ 各一幅，带截断高斯拟合 | 每个扫描点一张 |
| analysis | `pixel_events`、`pixel_response`、`pixel_sharing` | 按真值所在像素：记录事例数、单团簇事例的平均团簇幅度与平均分享比例，一个像素一格 | 每个扫描点各一张 |
| analysis | `drift_loss_depth` | 留有逐步漂移记录的点：各组载流子在每个深度箱里的损失数，纵轴写明损失的种类 | 每个扫描点一张，有记录且有损失时画 |
| analysis | `trend` | 左：电荷收集效率（任一扫描点均值大于 `1 + 10⁻⁶` 时标为每沉积对收集电荷 `Collected charge per pair`）随扫描量；右：各 `CFD*` 通道的时间分辨随扫描量 | 每个实验一张，只扫一个数值量时画 |

## 用法

```python
from raser.supports import figures

figure, axis = figures.new()                       # 单幅，6 × 4 英寸，样式已设好
axis.step(time / figures.UNIT["ns"], current / figures.UNIT["uA"], color=figures.ELECTRON, label="electrons")
axis.set_xlabel(figures.label("Time", "ns"))       # "Time [ns]"
axis.set_ylabel(figures.label("Current", "uA"))    # "Current [μA]"
figures.save(figure, folder, "current", 17)        # folder/current_17.png、current_17.pdf
```

用 ROOT 画时，`ROOT` 取自 `raser.supports.root`。本模块里只有 `canvas`、`root_color` 用到 ROOT，`new`、`save` 等 matplotlib 一侧不加载它：

```python
from raser.supports.root import ROOT

graph = ROOT.TGraph(len(depth), depth, charge)
canvas = figures.canvas()                          # 1200 × 800 像素，gStyle 已设好
graph.SetLineColor(figures.root_color(figures.HOLE))
graph.GetXaxis().SetTitle(figures.label("Depth", "um", root=True))   # "Depth [#mum]"
figures.save_canvas(canvas, folder, "charge_depth", 17)   # charge_depth_17.png、.pdf、.root
```

| 名字 | 作用 |
| --- | --- |
| `new(rows=1, columns=1)` | 新建 matplotlib 图，每幅 6 × 4 英寸，返回图和轴（多幅时为轴的数组） |
| `canvas(columns=1, rows=1)` | 把 ROOT 设为批处理模式，新建 ROOT 画布，每幅 1200 × 800 像素，并设好 `gStyle` |
| `save(figure, folder, name, *suffixes)` | 存 `<名字>.png` 和 `<名字>.pdf`，返回 png 的路径；`folder` 不存在时建好；`folder` 或要写的文件按真实路径落在内置模板里时，建文件夹之前报错退出（`refuse_in_templates`，见[公共基础设施](README.md)） |
| `save_canvas(canvas, folder, name, *suffixes)` | 存 `.png`、`.pdf`、`.root` 三份，返回 png 的路径 |
| `file_name(name, *suffixes)` | 按上面的规则拼出文件名（不含扩展名）。后缀可以是数、小写词，或“数和单位”的二元组：`file_name("electric_field", (200.0, "V"))` 为 `electric_field_200V`，`file_name("current", 17, "electrode", 2)` 为 `current_17_electrode_2` |
| `label(quantity, unit=None, root=False)` | 拼轴标题：`label("Depth", "um")` 为 `Depth [μm]`，不给单位时只有量名 |
| `events(axis, which="y")` | 把计数轴的标题设为 `Events`，线性轴，刻度只取整数 |
| `integers(axis, which="x")` | 让这根轴的刻度只取整数 |
| `signal_window(time, values)` | 返回波形里信号所在的一段 `(起, 止)`，单位同 `time`：幅度超过峰值 1% 的第一个到最后一个时刻，两边各加这段长度的 20%，不超出 `time` 的范围；整条波形都是零时是全程 |
| `UNIT` | 单位到国际单位制的倍数，例如 `UNIT["ns"] == 1e-9`；画图时用国际单位制的数据除以它。键为单位表里的全部单位，用 ASCII 写：`ns`、`ps`、`uA`、`A`、`V`、`mV`、`um`、`mm`、`kV/cm`、`cm-1`、`cm-3`、`s-1`、`pF`、`fC`、`keV` |
| `ELECTRON`、`HOLE`、`GAIN_ELECTRON`、`GAIN_HOLE`、`TOTAL`、`DEPOSIT`、`HISTOGRAM` | 上面颜色表里的颜色 |
| `series(count, ordered)` | 一张图里几条同类曲线的颜色：`ordered=True` 从 viridis 等距取，否则按 Okabe–Ito 依次取 |
| `root_color(color)` | 把上面的颜色换成 ROOT 颜色号 |

出错时：

- 图名或作后缀的词含大写字母、空格或 `_` 以外的符号，`file_name` 抛 `ValueError: figure name must be lowercase words joined by _: <名字>`；
- 单位不在 `UNIT` 里，`label` 抛 `ValueError: unknown unit: <单位>`。
