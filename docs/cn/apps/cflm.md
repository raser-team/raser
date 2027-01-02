# CEPC 快速亮度监测器（`apps/cflm`）

`cflm`（CEPC Fast Luminosity Monitor，CEPC 快速亮度监测器，`raser_app` 包）模拟对撞机束团中的丢失电子撞击铜束流管后，在管外壁两侧 `24` 块探测焊盘（pad）中留下的信号响应与逐束团亮度统计分析。它以单块探测焊盘器件（Si 或 4H-SiC）为主体，读取 [探测器组件（`components/device`）](../components/device.md)、组件 `source/cflm_p1.json`（铜束流管与丢失电子配置）、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md) 与 [触发组件（`components/trigger`）](../components/trigger.md)，依次走完从 [`field`](../stages/field.md) 到 [`analysis`](../stages/analysis.md) 的八个环节。全部焊盘共用一个单焊盘场节点；每个作业一次 Geant4 运行写出全部焊盘的 `deposit.h5`，`current` 至 `reconstruction` 按焊盘位置 `<pos>`（`I_-3_0` 至 `II_2_1`）各建一个切片 `<环节>.<pos>`；第 8 环节 `analysis` 汇总全部焊盘与全部生成束团（含空束团与无沉积焊盘）。

## 装置与通用范式

### 通用做法与坐标变换

在环形正负电子对撞机（CEPC）中，对撞区附近的辐射巴巴散射或束流损失会产生偏离束流包络的高能丢失电子。这些丢失电子以小掠射角撞击铜束流管内壁并在管壁中产生电磁簇射，次级正负电子与 $\gamma$ 光子穿出铜管外壁。快速亮度监测器（CFLM）在铜束流管外壁左右两侧对称贴装快速耐辐照半导体探测焊盘阵列（如 4H-SiC PiN 二极管），逐束团测量两侧各焊盘的信号脉冲幅度与到达时刻，从而实时监测对撞亮度与束流损失空间分布。

在 `src/raser_app/cflm/geant4.py` 与 `deposits.py` 中，铜束流管外壁两侧共排布 `24` 块尺寸为 $l_x \times l_y \times l_z$（单位 $\mu\text{m}$）的探测焊盘，位置编号为 `<side>_<i>_<j>`。第 `(side, i, j)` 块焊盘中心在束流管全局坐标系（单位 $\mu\text{m}$）中的位置 $(x_{\text{pad}}, y_{\text{pad}}, z_{\text{pad}})$ 为：

$$x_{\text{pad}} = s_{\text{side}}\!\left(1000\,R_{\max} + \frac{l_z}{2}\right), \qquad y_{\text{pad}} = (i + 0.5)\,l_x, \qquad z_{\text{pad}} = 1000\,z_{\text{from}} + (j + 0.5)\,l_y \tag{1}$$

焊盘逻辑体绕全局 $Z$ 轴旋转 $3\pi/2\ \text{rad}$（$270^\circ$）后，紧贴铜管外壁 $|X| = 1000\,R_{\max}$ 放置。Geant4 记录的全局步起点 $(X, Y, Z)$（单位 $\mu\text{m}$）通过 `pad_frame` 变换为该焊盘局部坐标系 $(x, y, z)$（单位 $\mu\text{m}$）：

$$x = \frac{l_x}{2} - Y + (i + 0.5)\,l_x, \qquad y = \frac{l_y}{2} + Z - \bigl(1000\,z_{\text{from}} + (j + 0.5)\,l_y\bigr), \qquad z = s_{\text{side}}\,X - 1000\,R_{\max} \tag{2}$$

其中：

- $\text{side} \in \{\text{"I"}, \text{"II"}\}$：束流管两侧标识，符号因子 $s_{\text{side}}$ 在 `"I"` 侧（$-x$ 侧）取 $-1$、在 `"II"` 侧（$+x$ 侧）取 $+1$；
- $i \in \{-3, -2, -1, 0, 1, 2\}$：焊盘沿竖直方向（全局 $y$ 轴）的 `6` 行下标 `pixelAreaYIndex`（无量纲）；
- $j \in \{0, 1\}$：焊盘沿束流方向（全局 $z$ 轴）的 `2` 列下标 `pixelAreaZIndex`（无量纲）；
- $R_{\max}$：铜束流管外半径 `pipe.Rmax`，$\text{mm}$（默认 $31\ \text{mm}$，乘以 $1000$ 换算为 $31000\ \mu\text{m}$）；
- $z_{\text{from}}$：焊盘阵列沿束流方向的起始 $z$ 坐标 `pads_from_z_mm`，$\text{mm}$（默认 $225\ \text{mm}$，乘以 $1000$ 换算为 $225000\ \mu\text{m}$）；
- $l_x, l_y, l_z$：单块焊盘器件（`Detector`）的三维全尺寸，$\mu\text{m}$；在 `cflmDetectorConstruction.pads` 中，`G4Box` 半尺寸定义为 $(l_x/2,\, l_z/2,\, l_y/2)$ 并绕全局 $Z$ 轴旋转 $3\pi/2\ \text{rad}$，使焊盘的 $l_x$ 沿全局 $y$ 方向、$l_y$ 沿全局 $z$（束流）方向、厚度 $l_z$ 沿全局 $\pm x$（垂直管壁向外）方向；
- $(X, Y, Z)$：Geant4 步起点 `point_in` 在束流管全局坐标系中的位置，$\mu\text{m}$；
- $(x, y, z)$：写入 `deposit.h5` 的焊盘局部坐标，$\mu\text{m}$，其中 $x \in [0, l_x]$、$y \in [0, l_y]$，深度 $z \in [0, l_z]$ 从紧贴铜管外壁的入射面（$z = 0$）指向焊盘内部。

式 (1) 由 `src/raser_app/cflm/geant4.py` 的 `cflmDetectorConstruction.pads` 实现，式 (2) 由 `src/raser_app/cflm/deposits.py` 的 `pad_frame` 实现。`cflm` 的前端读出链沿用 4H-SiC PIN 时间分辨研究的 UCSC（`SantaCruz`）加宽带放大器结构，见文献 [1]（T. Yang et al., “Time Resolution of the 4H-SiC PIN Detector”, *Front. Phys.* 10 (2022) 718071, doi:10.3389/fphy.2022.718071）；第 8 环节 `analysis` 的 24 焊盘 OR 触发、泊松修正亮度精度与总信号电流采样和（TSC）定义依据 CFLM 原文文献 [2]（Yanpeng Li et al., “A simulation-based design of the CEPC fast luminosity monitor detector using 4H-SiC”, *JINST* 21 (2026) T02009, doi:10.1088/1748-0221/21/02/T02009, arXiv:2507.23368）。

### 泊松修正亮度统计精度与 TSC 采样和

一个扫描点的 `bunches.total_bunches` 是各作业 `generated_events` 之和，包含没有沉积的束团。示例每个作业生成一个束团，粒子枪固定发射三个电子。下式采用文献 [2] Table 1、Position 1 的模型参数 $N_0=3.4$，即每次束团交叉打到 PEL 区的初级电子平均数。此参数独立于粒子枪设置。分析固定使用该值，配置文件不能修改它。

1. **逐束团触发与统计精度**（文献 [2] 式 (1)）。对每档电流阈值，任一焊盘的 $\max_t |i(t)|$（$i(t)$ 为该焊盘各电极电流之和，先求和再取绝对值的峰）严格超过阈值时，双侧 OR 对该束团计数一次。阈值取 `config.json` 经 JSON 读入后浮点数的最短十进制表示（`str(value)`），乘 $10^{-6}$（μA）或 $10^{-3}$（mV），一次舍入成国际单位的浮点数（配置里写出更多有效数字时，以读入后的浮点数为准，例如 `0.10000000000000001` 按 `0.1` 换算），即与 `float("1.9e-6")` 这类十进制科学记数法写法相同；峰值恰等于该值时不计，严格大于才计。空焊盘峰值为零。文献 [2] 的 $N_0=3.4$ 是两侧合计值，因此原文式 (1) 只用于两侧 OR 计数。每侧只记录触发束团数和触发率。可选的电压扫描取该焊盘各读出通道 $e$ 各自绝对峰中的最大值 $\max_{t,e}|V(t,e)|$，不先对通道求和。式中 $N_b=N_{\rm trig}$ 为过阈束团数（`triggered_bunches`），仅 `trigger_rate` 需要除以生成束团总数。`zero_probability` 是模型概率 $e^{-N_0}$。

$$P(X=k)=\frac{N_0^k}{k!}e^{-N_0}, \qquad N_d=\frac{N_0 N_b}{1-P(X=0)}, \qquad \nu=\frac{1}{\sqrt{N_d}} \tag{3}$$

文献 [2] Table 3 在 3 cm、1 µA 下给出 $N_b=738$，代入得到 $N_d=2595.83$，$\nu=0.01963$。文献正文报告 2594.3/ms 和约 2%。全部束团过阈时仍按式 (3) 计算。没有触发时，`effective_counts` 和 `relative_precision` 均为 `null`，状态为 `no_triggers`。没有生成束团时，状态为 `no_bunches`，触发率也为 `null`。

文献的时间窗为 1 ms，按 Table 1 约有 $2830/3.4\approx832$ 次束团交叉。`result.json` 在 `window` 中记录作业数 `jobs` 和统计范围 `scope=simulated_bunches`，`normalized_to_1ms` 为 `false`。计数、$N_d$、$\nu$ 和 TSC 均对应本次模拟的实际束团数。

2. **总信号电流原始采样和 TSC（对应文献 [2] 式 (2)）**：

$$\text{TSC}=\sum_{j=1}^2\sum_{s\in\mathcal{S}}\sum_{p\in\mathcal{P}} i_j(s,p) \tag{4}$$

式 (4) 中，$j$ 表示侧别，$p$ 表示每侧 12 个通道（焊盘）之一，$s$ 表示原文 1 ms 窗内的采样点。对所有模拟束团，程序先把每个焊盘各电极的电流相加，再对采样点 $s$、焊盘和两侧按符号求和，正负采样值可以抵消。原文在 1 ms 内按 10 GHz 采样（间隔 0.1 ns）。`tsc` 使用 `current` 的原始时间箱，记录 `dt_s`、`sampling_rate_Hz` 和 `matches_paper_10GHz`。最后一项只比较采样间隔，与数字化器采样率和时间窗无关。无含事例的电流文件时前两项为 `null`，匹配标记为 `false`，HDF5 的 `dt_s` 为 `NaN`，`integrated_charge_C` 的三项按步长 0 记为 `0.0`。

`tsc.total_A` 是有符号采样和（A）。`integrated_charge_C` 等于 TSC 乘以 `dt_s`（C），`collected_charge_C` 则逐束团逐焊盘读取电流文件中的各电极净电荷，先求代数和再取绝对值并累加（C）。这两个电荷量在 `current` 切片中同源：电流文件中的 `charge` 是全部时间箱的 $\sum_s i_s\,\Delta t$，而文件保存的波形去掉了首尾两个溢出箱；此外 `integrated_charge_C` 有符号，`collected_charge_C` 逐束团逐焊盘先取绝对值再累加、非负，负脉冲使两者反号，异号脉冲在前者中相互抵消。因此首尾溢出贡献合计为零且每个束团每个焊盘的净电荷均非负时，两者相等（忽略舍入误差）。三者均记录两侧各自的值和总计。

### 铜束流管、24 块焊盘与丢失电子配置（`cflm_p1.json`）

组件 `src/raser_app/cflm/components/source/cflm_p1.json` 与 `cflm_p1.py` 定义了 Geant4 束流管几何与丢失电子粒子枪参数；`cflm` 像 `bmos` 一样把 `src/raser_app/cflm` 登记为自己的组件根（`Cflm.components = ("raser_app/cflm",)`），`config.json` 的 `deposit.source` 写它的组件名 `cflm_p1`，命令起作业前经统一的组件加载器（`load_component("source", "cflm_p1")`，见[公共基础设施（`supports`）](../supports/README.md)）读出它的内容记进 `deposit` 切片的输入，`deposits.py` 只用记下的这份；文件内容一变，`deposit` 节点就变，不复用旧结果。查找顺序：先找当前项目的 `components/source/cflm_p1.json`，再找 `cflm` 自己的这一份，再找 `RASER_COMPONENT_PATH`，最后找包内 `raser/components/source/`；项目里放同名文件即可换掉铜束流管与丢失电子配置：

- **世界与铜束流管（`world`、`pipe`、`vacuum`）**：
  - 世界立方体 `world`：材料 `"G4_AIR"`，半尺寸为 $2000\ \text{mm} \times 2000\ \text{mm} \times 2000\ \text{mm}$；
  - 铜束流管 `pipe`：`G4Tubs` 圆柱管，材料 `"G4_Cu"`，内半径 `Rmin = 28` $\text{mm}$，外半径 `Rmax = 31` $\text{mm}$（管壁厚 $3\ \text{mm}$），全长 `Pipe_Z = 700` $\text{mm}$（半长 $350\ \text{mm}$），起始方位角 `PipeSphi = 0` $\text{deg}$、张角 `PipeDphi = 360` $\text{deg}$，中心坐标 `[0, 0, 250]` $\text{mm}$（沿束流方向覆盖 $z \in [-100, 600]\ \text{mm}$）；
  - 管内真空 `vacuum`：`G4Tubs` 圆柱，材料 `"G4_Galactic"`（由 `cflm_p1.py` 的 `create_vacuum` 写死，`cflm_p1.json` 的 `vacuum` 块没有材料键），内半径 `VACmin = 0` $\text{mm}$，外半径 `VACmax = 28` $\text{mm}$，全长 `VAC_Z = 700` $\text{mm}$，中心坐标 `[0, 0, 250]` $\text{mm}$。
- **24 块探测焊盘（`detector_<side>_<i>_<j>`）**：两侧（`I` 在 $x \le -31\ \text{mm}$，`II` 在 $x \ge +31\ \text{mm}$）各排 $6\text{ 行} \times 2\text{ 列} = 12$ 块焊盘，共 `24` 块，沿束流方向从 `pads_from_z_mm = 225` $\text{mm}$ 开始排布。`pad_material` 仅支持器件材料 `material == "Si"`（取 `"G4_Si"`）或 `"SiC"`（用核心的 `material_of`（`src/raser/core/deposit/geant4/detector_construction.py`）按 `SIC` 构建 `G4Material`：4H-SiC 密度 $3.211\ \text{g/cm}^3$（Ioffe NSM 数据库），Si 与 C 原子数 $1 : 1$，即质量分数 Si $0.7005$、C $0.2995$；传入其他材料抛出 `ValueError`），焊盘内最大步长 `maxStep = 2` $\mu\text{m}$。
- **丢失电子粒子枪（`cflmPrimaryGeneratorAction`）**：每次运行模拟 `BeamOn = 1` 个束团（事例），每个束团通过 `G4ParticleGun` 同时发射 `NumofGun = 3` 个丢失电子（`par_type = "e-"`），3 个丢失电子的动能 `par_energy`（$\text{GeV}$）、起始位置 `par_in`（$\text{mm}$）与动量方向向量 `par_direct`（无量纲方向分量）如下表：

| 电子序号 | 动能 `par_energy`（$\text{GeV}$） | 起始坐标 `par_in` $[X_0, Y_0, Z_0]$（$\text{mm}$） | 动量方向向量 `par_direct` $[d_x, d_y, d_z]$ |
| --- | --- | --- | --- |
| `0` | `21.906` | `[27.913, -2.7834, 98.2917]` | `[0.0321, -0.0023, 21.906]` |
| `1` | `25.9726` | `[-27.893, 2.647, 108.2917]` | `[-0.0483, 0.003, 25.9725]` |
| `2` | `24.7832` | `[27.8585, 2.8364, 78.2917]` | `[0.0434, 0.003, 24.7832]` |

说明：`cflm_p1.py` 的 `RecordDetector` 仅记录每个沉积步的步首位置 `point_in` 与沉积能量 `edep`，不记录 Geant4 全局时刻，因此 `deposits.py` 将所有沉积步的时刻 `t` 固定写入 `0.0 s`。电流起点和重建的 `ToA` 因而以束团交叉为零点，不含粒子在焊盘间的到达时间差；本页的峰值、过阈计数和 TSC 只用电流幅度与采样和，与该零点无关。同一束团中多个粒子击中同一焊盘时，它们的电流都从 `t = 0` 起同步叠加，实际到达时间不同的脉冲在峰值上的错开没有体现，峰值可能偏高。束流管与丢失电子配置经 `deposit.source` 从组件 `source/cflm_p1.json` 读取。

### 代码执行步骤与内置常数

`cflm` 在 `src/raser_app/cflm/__init__.py` 中定义，由 `chain.expand(devices, deposit=_deposits, application=cls.application, together=True, deposit_keys=("deposit.source",), deposit_kinds=("source",), deposit_counts=())` 为 `PADS` 展开八个环节，最后由 `Workflow.analysis = analyse` 驱动 `src/raser_app/cflm/analysis.py`，按以下顺序执行：

1. **模拟束团丢失电子并写出 24 块焊盘沉积（`deposit` 节点，`deposits.deposits`）**：构造单焊盘 `Detector`，取运行记录里 `deposit.source` 指的组件内容（`kwargs["_files"]["source"]`），调用 `geant4.simulate_bunches(g4_dic, seed, my_d)` 运行 Geant4 `FTFP_BERT` 物理列表与 `G4StepLimiterPhysics`。`simulate_bunches` 先占用本进程唯一的一次 Geant4 运行（已被占用时抛 `RuntimeError`，见[能量沉积与电离（`core/deposit`）](../core/deposit.md)的“Geant4 分支”第 4 步）；运行结束或中途失败，建出的物理列表、几何、动作初始化及其动作都交给 Geant4 删除，随机引擎留到进程结束（CLHEP 只借用它的指针），Python 都不再删；探测器的构造函数自己出错时，交给 Geant4 的是已建出的物理体、逻辑体和实体，探测器对象仍由 Python 删除。在 `bunch_deposits` 中遍历每个束团和全部 `24` 块焊盘，跳过 `energy <= 0` 的占位步（无沉积焊盘在 `simulate_bunches` 中填 `[[0, 0, 0]]` 和 `[0]`），对其余有效步用式 (2) 的 `pad_frame` 转为焊盘局部坐标 $(x, y, z)$，将 `detector` 记为 `<side>_<i>_<j>`、时刻 `t` 记为 `0.0` $\text{s}$，调用 `ionized_pairs(event, my_d.material)`（默认 `fano=True`）抽样电子-空穴对数 `pairs`，写入 `deposit` 节点的 `deposit.h5`。若所有束团在 24 块焊盘中均无有效沉积（`not found.events`），抛出 `Ended` 提前结束作业。
2. **复用或补算单焊盘共享场（`field` 节点）**：复用单焊盘器件在 `./<det_name>/field/nodes/<节点号>/` 下的电场、权重场与等效电路参数，由全部 `24` 块焊盘共用；找不到场时，所需的场在作业开始前补算，存进器件 project 的 `field/`。
3. **24 路载流子漂移（`current.<pos>` 切片）**：为 `24` 个焊盘位置 `<pos>`（`I_-3_0` 至 `II_2_1`）各建 `1` 个 `current.<pos>` 切片，各自对应 `nodes/current/<节点号>/` 下的独立节点并派生各自切片种子；每个 `current.<pos>` 切片先检查 `deposit.h5` 中是否存在 `detector == <pos>` 的沉积步：若该焊盘在本作业无沉积，写出不含事例的 `current.<pos>.h5` 并返回 `{"events": 0}`，下游 `readout.<pos>` 照样写出噪声谱，`digitizer.<pos>` 为本作业其他焊盘读出的事例补该焊盘的纯噪声窗；若有沉积，调用 `write_induced_currents(..., detector=position)` 仅漂移属于该焊盘的沉积步，写出 `nodes/current/<节点号>/current.<pos>.h5`（当 `current.plots > 0` 时在该节点的 `plots/` 下绘图）。
4. **24 路电子学读出、数字化、触发与事件重建（`readout.<pos>`、`digitizer.<pos>`、`trigger.<pos>`、`reconstruction.<pos>` 切片）**：每个焊盘位置 `<pos>` 在这四个环节各自拥有独立切片与各自对应的 `nodes/<环节>/<节点号>/` 节点（并各用独立派生切片种子）；上游 `<pos>` 未留下对应 `.h5` 文件时，下游切片直接返回 `{"events": 0}` 且不写 `.h5` 文件；否则依次在各自节点内执行：`readout.<pos>` 调用 `ngspice` 求解前端放大器链输出电压波形并叠加频域热噪声，写出 `readout.<pos>.h5`；`digitizer.<pos>` 按模拟带宽、采样率与量化位数把波形量化为码，写出 `digitizer.<pos>.h5`（格式见[`stages/digitizer`](../stages/digitizer.md)）；`trigger.<pos>` 按触发条件判选被记录的事例，写出含事例号数据集 `event`（`int64`）与 `trigger_time`（`float64`）的 `trigger.<pos>.h5`；`reconstruction.<pos>` 读 `digitizer.<pos>.h5` 里被 `trigger.<pos>.h5` 记录的事例，按 `lsb_V`、`offset_V` 把量化码换回电压（$\text{V}$，采样时刻为 `t0 + k·sampling_period`），扣除前段内的基线提取幅度与定时特征，将找到团簇种子的事例记为 `selected`，写出 `reconstruction.<pos>.h5`。
5. **统计与发布**。`analyse` 将有效设置、`write_cflm_point`、结果检查函数、摘要函数和 `write_cflm_points` 交给共用的 `collect`。程序通过 `job_file` 查找电流和读出波形，逐个焊盘检查重建表。无沉积的焊盘也可能记录纯噪声事例。每个作业、每个焊盘的文件按下列规则核对，任一不符时整个点抛错，不写出节点（先读的文件此时可能已填入矩阵）：事例集合与类型的校验在各文件的数据写入逐束团矩阵之前完成，不符时抛 `ValueError`；各作业各焊盘的电流采样间隔不一致时，在读取该文件的采样间隔时抛 `ValueError`，信息含该文件路径与两种步长；有应漂移事例的焊盘缺电流文件时，由 `job_file` 抛 `FileNotFoundError`。
   - 写入单点结果时，程序照常读取已有的重建表，包括零行表。读完全部 `24` 个焊盘的读出波形后，程序再统一核对缺表的焊盘，不解码波形。下列四项满足任一项，无论焊盘是否有沉积，程序都会报出 `FileNotFoundError`，列出作业号、焊盘名、重建表路径、触发文件路径、数字化文件路径、读出文件路径和记有事例的节点：触发文件（焊盘自己的 `trigger.<pos>` 节点，或共享 `trigger` 节点下的 `trigger.<pos>.h5`）至少记录一个事例；数字化文件至少含一个事例；该焊盘的 `reconstruction.<pos>`、`trigger.<pos>`（或共享 `trigger`）或 `digitizer.<pos>` 节点的 `node.json` 中 `notes.events` 为正整数；该焊盘留有读出文件，且本作业至少有一个焊盘读出过事例。四项都不满足时可以没有重建表，计 `0`：作业在沉积阶段结束；本作业没有读出任何事例；焊盘没有读出文件，节点记 `events: 0` 或从未生成；空数字化和空触发同时存在；符合触发中缺少读出、只有空触发文件。四项都不满足、而这些节点中有 `node.json` 不是对象或其 `notes` 存在却不是对象（如 `null`、列表）时，程序抛出 `ValueError`，列出作业号、焊盘名、重建表路径和这些 `node.json` 的路径，不计 `0`；缺少 `notes` 键按没有记录处理。
   - `deposit.h5` 只允许 `PADS` 中的焊盘，能量列 `e` 须全有限；`deposit.h5` 与读出波形的事例号列须是一维整数（`[0.9, 1.9]`、`[false, true]` 不会被当成 0、1），电流文件同样由其读取器检查；沉积事例号须属于 `[0, generated_events)` 且不重复。
   - 应有事例集合按电流阶段的漂移规则 `drifted` 得出：该焊盘有沉积步，该焊盘设了能窗时还须总能量为正、有限且落在能窗内。
   - 电流事例号须各出现一次且恰为该集合；集合为空时电流文件不含事例（或不存在）；只有含事例的电流文件给出采样间隔，因此全空作业的 `tsc.dt_s` 保持 `null`。读出波形事例须各出现一次且等于电流事例。重建表须有 `event`（一维整数）与 `selected`（每行一个布尔值）两列，事例须是本作业任一焊盘读出波形事例的无重复子集（`digitizer.<pos>` 为本焊盘未读出、其他焊盘读出的事例补了噪声窗），允许零行。各作业各焊盘含事例的电流文件采样间隔须一致。
   - 只比较事例号集合，不核对行序：文件允许整行连同载荷以任意顺序存储。带种子的电流文件由读取器核对每行 `event_seed` 等于 `event_seed(seed, event)`，因此只改事例号标签的行会被拒绝。不带种子的电流文件、读出波形和重建表没有逐行凭据，同一焊盘内只互换两行事例号标签而不动载荷时无法识别。

   新节点发布前和复用已有节点时，程序从 `events.h5` 的逐束团矩阵重算 `result.json`，逐键、按顺序、按类型逐值核对，不再读上游波形：
   - `events.h5` 只能含写出的数据集与属性。`job`、`event` 为一维整数列，每个作业的束团按 0、1、… 顺序排列，因此 `(job, event)` 不重复。各逐焊盘矩阵全有限。`dt_s` 为正有限值；无含事例的电流文件时为 `NaN`，此时电流、电荷与 TSC 矩阵须全零。`current_or`、`voltage_or` 须等于峰值矩阵按各档阈值重算的布尔矩阵。
   - `events.h5` 不含的量从 `result.json` 读取并核查：`bunches.recorded` 为非负整数，不少于有沉积的束团数、不多于总束团数；`window.jobs` 为非负整数，`events.h5` 的每个作业号满足 `0 ≤ job < window.jobs`（没有生成行的作业可留下编号间隔）；各焊盘的 `reconstructed_events`、`selected_events` 为非负整数，满足 `selected_events ≤ reconstructed_events ≤ total_bunches`。
   - 其余各项由重算得出：各档阈值的国际单位值、双侧与单侧触发数、有效计数、精度、状态、触发率，焊盘汇总，以及 `tsc`（含 `total_A = side_I_A + side_II_A` 与两类电荷）。缺键、多键、键序不同、计数写成 `4.5` 或布尔值、非有限值都算不符。
   - 任一不符时，程序报出 `ValueError`。`result.json` 和 `points.json` 均以 `allow_nan=False` 写出。CFLM 在完成单点节点前检查 `result.json` 原文，在链接跨点节点前通过 `_check_across` 检查 `points.json` 原文。普通复用和等待节点锁后复用也会检查对应文件。即使后续同名键覆盖了原值，只要出现 `NaN`、`Infinity`、`-Infinity` 或解码时溢出为无穷的数（如 `1e999`），程序就会报出 `ValueError`，不创建分析链接，也不更新 `.views/current`。

`cflm` 中的内置常数如下表：

| 常数名或固定项 | 取值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `PADS` | `24` 个位置（`I_-3_0` 至 `II_2_1`） | 个 | `src/raser_app/cflm/__init__.py`、`analysis.py`，两侧（`I`、`II`）$\times$ `6` 行（`i = -3..2`）$\times$ `2` 列（`j = 0..1`）焊盘位置元组 |
| `RESULT_FORM` | `4` | 无 | `src/raser_app/cflm/analysis.py` 中 CFLM 分析节点的格式号，参与节点指纹计算。格式 3 将阈值改为十进制一次舍入。格式 4 重新检查缺失的重建表，避免复用格式 3 中可能错误的零计数。旧节点保留在原处 |
| 沉积步固定时刻 `t` | `0.0` | $\text{s}$ | `src/raser_app/cflm/deposits.py`，`geant4` 沉积步未携带时间戳时写入 `deposit.h5` 的固定时刻 |

## 用到的环节和组件

### 环节

- [`deposit`](../stages/deposit.md)：由 `src/raser_app/cflm/deposits.py` 替换标准单器件沉积，见上文第 1 步。
- [`field`](../stages/field.md)：全部焊盘共用的单焊盘场节点。

`raser deposit --draw cflm` 不启动 Geant4，只凭 `source/cflm_p1.json` 与焊盘器件文件，由 `src/raser_app/cflm/layout.py` 的 `draw_layout` 画出整个装置，三幅图都按真实比例（`mm`）：上为整根铜束流管的 `x-z` 侧视，画出两侧焊盘与 3 个丢失电子（从 `par_in` 沿 `par_direct` 画直线，到穿出管外表面或管尾为止，不含簇射）；左下为焊盘所在 $z$ 范围的 `x-y` 横截面，两侧各 6 块焊盘；右下为 `II` 侧焊盘附近的 `x-z` 局部放大。图写入 `deposit_vis/plots/g4_geometry.png`。按 `cflm_p1.json` 的起点，3 个丢失电子都从铜管壁内（$R = 28.00$–$28.05$ $\text{mm}$，介于 `Rmin` 与 `Rmax` 之间）出发，以 $1.5$–$1.9$ $\text{mrad}$ 的掠射角沿管壁前进，从焊盘下方经过。
- [`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md)：每个焊盘位置各一个切片 `<环节>.<pos>`，见上文第 3、4 步。
- [`analysis`](../stages/analysis.md)：由 `src/raser_app/cflm/analysis.py` 实现，见上文第 5 步与“输出”。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供单块探测焊盘的尺寸 `l_x`、`l_y`、`l_z`（$\mu\text{m}$）、材料 `material`（`"Si"` 或 `"SiC"`）、掺杂、偏压与温度定义（如 `NJU-PiN.json`、`HPK-Si-PiN.json`）。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：由组件 `src/raser_app/cflm/components/source/cflm_p1.json` 定义铜束流管、真空与 3 个高能丢失电子参数。
- [前端读出电路组件（`components/readout`）](../components/readout.md)：提供以 `+` 串联的 SPICE 放大器级与终端负载子电路（默认 `SantaCruz+Gali52+Termination50`）。
- [数字化器组件（`components/digitizer`）](../components/digitizer.md) 与 [触发组件（`components/trigger`）](../components/trigger.md)：提供数字化采样量化与触发阈值定义。

## 跑法与配置

运行 `cflm` 应用，或单独重跑第 8 环节 `analysis`（命令行用法见[命令行接口](../cli.md#命令)）：

```bash
raser cflm -s 8 --seed 1
raser analysis ./cflm
```

`-s` 是每个扫描点的作业数，`--seed` 是主种子。前 7 环节已完成时，直接运行 `raser analysis ./cflm`（无需 `-s` 或 `--seed`）即可只执行第 8 环节，汇总全部已完成作业而不新抽随机种子；只改 `analysis` 段的阈值再运行 `raser analysis ./cflm` 时，前 7 环节的节点全部复用，`analysis` 按新设置建新节点并原子切换视图；随后将阈值改回原值再跑同一命令时，只要原节点仍完整并通过复用核对，程序直接复用原节点并切回视图。需要追加新种子作业时再显式传入 `-s` 与 `--seed`（如 `raser analysis ./cflm -s 8 --seed 2`）。`analysis` 段的值在第 8 环节开始时由 `settings_of` 检查，非法值抛出 `ValueError`，信息写明 `config.json` 路径与键名。

通用的扫描段是 `field`、`deposit`、`current`、`readout`（`chain.SCANNED`），扫描轴是这些段中写成列表的键。`cflm` 的 `deposit` 段没有使用者可设的键，须省略或写成空对象 `{}`，写入任何键都会报 `cflm has no settings for deposit`；因此本应用只有 `field`、`current`、`readout` 三段有可扫描的键。顶层 `device` 写一个器件名，全部焊盘使用该器件。

按 [架构总纲](../architecture.md#project) 的分段格式，实验文件夹 `./cflm/config.json` 的配置结构如下。下面只摘和本页有关的段；内置模板 `cflm` 的 `config.json` 里八段都写全。

```json
{
  "workflow": "cflm",
  "device": "NJU-PiN",
  "field": {
    "voltage": null,
    "irradiation_flux": null
  },
  "current": {
    "plots": 0
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50",
    "sheet_resistance": null
  },
  "reconstruction": {
    "threshold": 10.0,
    "amplitude_threshold": 10.0,
    "fractions": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
    "edge": null
  },
  "analysis": {
    "current_thresholds_uA": [0.0, 0.05, 0.5, 1.0, 3.0, 5.0]
  }
}
```

使用者在 `cflm` 工作流中能设的主要配置键（不是完整清单，例如 `field.mode`、`readout.pre_window_ns`、`readout.max_post_window_ns`、`readout.cable` 未列出，见各环节页面）及 `src/raser_app/cflm/components/source/cflm_p1.json` 中的装置键如下表（各环节设置的详细说明见[仿真链与环节入口（`stages`）](../stages/README.md#设置)）。环节设置的“示例里的值”是内置模板 `cflm` 的 `config.json` 写的值，`config.json` 缺了要用的键时报错，指出缺的“段.键”；`cflm_p1.json` 的键列的是文件里的值：

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `null`（采用 NJU-PiN 器件文件中的 −500 V） | V | 24 块焊盘共用的反向偏置电压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有辐照块时为 `0`） | $\text{cm}^{-2}$ | 24 块焊盘共用的辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `deposit.source` | `"cflm_p1"` | 无 | 铜束流管与丢失电子配置的组件名（`components/source/<名字>.json`），必填；缺了报 `config.json has no deposit.source` |
| `current.plots` | `0` | 束团 | 每个焊盘位置画载流子漂移路径图与电流图的前若干个有沉积束团数 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `+` 连接的前端放大器与终端负载组件链 |
| `readout.small_signal` | 省略（默认 `false`） | 无 | 设为 `true` 时使用[小信号卷积](../stages/readout.md)，大脉冲经过非线性电路时可能出现偏差 |
| `readout.amplifier_temperature_K` | 省略 | $\text{K}$ | 放大级与末级负载的[电阻热噪声温度](../stages/readout.md)。支持调温时默认采用本槽位的器件温度。含 `SantaCruz` 的电路沿用原电路温度，请省略此项 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖含 `resistive_layer` 焊盘器件的阻性层方阻 |
| `digitizer.device`, `sampling_rate_GSps`, `full_scale_V`, `offset_V` | `"MXR608A"`, `16`, `null`, `null` | 无, GSa/s, V, V | 数字化器型号（10 位）、采样率、满量程与偏置（均为 `null` 时按全作业 24 焊盘采样极值自动共定量程） |
| `trigger.mode`, `source`, `slope`, `level_V` | `"edge"`, `"CH1"`, `null`, `null` | 无, 无, 无, V | 每个焊盘在 `CH1` 上使用边沿触发。`slope` 和 `level_V` 均为 `null` 时，触发方向由 `pulse_edge` 决定。程序汇总 24 个焊盘的脉冲前样点，计算共用的 5σ 电平，再向远离基线的方向取整到 3 位有效数字。取整规则与量程无关 |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 提取 `ToA`、`ToT`、`CoG`、`area` 及邻近电极入簇的过阈阈值。默认自动量程按 24 焊盘全采样极值定出并覆盖上升脉冲；若手动改为窄固定量程（例如 `full_scale_V = 0.04`、`offset_V = -0.01`，最高码中心约 $0.00998\ \text{V}$），当单条上升轨迹基线高于 $-0.01953125\ \text{mV}$ 使可达幅度不足 10 mV 时，`reconstruction` 以阈值超出可达范围抛出 `ValueError` |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的幅度阈值；在被 `trigger` 记录的事例里找到种子的记为 `selected`（事例记不记录由 `trigger` 决定） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例列表，每项须位于 `(0, 1)` 开区间内 |
| `reconstruction.edge` | `null`（沿用 `readout` 写出的 `pulse_edge`） | 无 | 阈值作用的脉冲边沿方向，可选 `"rising"` 或 `"falling"` |
| `analysis.current_thresholds_uA` | `[0.0, 0.05, 0.5, 1.0, 3.0, 5.0]` | $\mu\text{A}$ | 文献 [2] Table 3 给出这六档阈值。24 焊盘逐束团 OR 触发扫描的感应电流峰值阈值列表（非空、有限非负、无重复；缺键报错） |
| `analysis.voltage_thresholds_mV` | 省略 | mV | 电压阈值由用户指定。省略与设为 `null` 等价，结果 `settings` 中记为 `null`，仅扫描电流。显式配置时要求列表非空，阈值有限、非负且互不重复。两组阈值列表均按写出的顺序保留，顺序不同即为不同的 `analysis` 节点。 |
| `pipe`, `vacuum`, `world`（`cflm_p1.json`） | `G4_Cu`（$R_{\min}=28$, $R_{\max}=31$, $Z=700\ \text{mm}$）, `G4_Galactic`, `"G4_AIR"` | $\text{mm}$, $\text{deg}$ | 铜束流管、管内真空圆柱与世界材料定义 |
| `pads_from_z_mm`（`cflm_p1.json`） | `225` | $\text{mm}$ | 24 块焊盘沿束流方向的起始 $z$ 坐标 |
| `BeamOn`, `NumofGun`（`cflm_p1.json`） | `1`, `3` | 束团, 粒子 | 每作业模拟的束团数与每束团同时发射的丢失电子数 |
| `par_type`, `par_energy`, `par_in`, `par_direct`, `energy_unit`, `position_unit`, `maxStep`（`cflm_p1.json`） | `"e-"`, `[21.906, 25.9726, 24.7832]`, 3 组起点与方向, `"GeV"`, `"mm"`, `2` | 无, $\text{GeV}$, $\text{mm}$, 无量纲, 无, 无, $\mu\text{m}$ | 丢失电子粒子类型、各粒子能量、起点坐标、动量方向、能量/位置单位元数据与焊盘内最大步长 |

其余参数（电离对数 Fano 抽样开关 `fano = True`、漂移时间窗与时间步长档位、`ngspice` 噪声分析频率范围）由代码设定。

所有焊盘属于 `Device` 槽位。若改用固定量程，须在 `digitizer` 段同时填写 `"Device.full_scale_V"` 与 `"Device.offset_V"`（例如 `"Device.full_scale_V": 0.08`、`"Device.offset_V": 0.02`），全部焊盘共用该量程。见[数字化环节](../stages/digitizer.md#按槽位设置满量程和量程中心)。 同一作业的 24 个焊盘共用一套量程。满量程和量程中心都为 `null` 时，程序按事例号合并各焊盘的采样极值。边沿触发的电平为 `null` 时，程序汇总各焊盘的脉冲前样点，计算共用电平。

## 输出

实验结果位于 `./cflm/`。`points.json` 记录各点使用的节点号。程序按输入指纹复用 `nodes/<环节>/<节点号>/` 里的结果，每个节点都有 `node.json`。详见[结果目录](../architecture.md#结果)。

每个作业使用一个 `deposit` 节点。其余五个环节从 `current` 到 `reconstruction` 各按 24 个焊盘分别保存节点。不扫描、只有一个作业时，可以直接查看 `deposit/` 和 `trigger.I_0_0/` 等目录。`field/` 指向 `./<器件>/field/nodes/<节点号>/` 中的单焊盘共享场。

同一点有多个作业时，按作业执行的环节才分为 `0/`、`1/` 等子目录。扫描时，程序在 `points/<点名>/` 下分别展示各环节和该点的 `analysis/`。多个点的汇总表位于 `analysis/points.json`，趋势图位于 `analysis/plots/`。

单点 `result.json` 节选如下（一个作业、两个束团、仅 `I_0_0` 在束团 0 有 −2 µA 单采样电流的合成输入，电流阈值 `[1.0]`）。节选省略了顶层 `reference`，其余 23 块焊盘，每块焊盘的 `side`、`row`、`col`、`edep_mean_MeV`、`edep_mean_per_bunch_MeV`、`mean_peak_current_A`、`total_charge_C`、`max_voltage_V`、`mean_peak_voltage_V`，每档的 `zero_probability`、`side_I_triggered_bunches`、`side_II_triggered_bunches`，以及 `tsc` 的 `matches_paper_10GHz`、`paper_sampling_rate_Hz`、`sampling_rate_Hz`、`integrated_charge_C`、`collected_charge_C`。这些键在实际文件中都存在，不是可选键，复用检查要求键齐全、顺序一致；字段含义见下表：

```json
{
  "bunches": {"total_bunches": 2, "recorded": 1, "empty": 1},
  "window": {"scope": "simulated_bunches", "normalized_to_1ms": false, "paper_duration_s": 0.001, "jobs": 1},
  "settings": {"current_thresholds_uA": [1.0], "voltage_thresholds_mV": null,
               "mean_primaries_per_bunch": 3.4, "mean_primaries_per_bunch_source": "Li et al., JINST 21 (2026) T02009, Table 1, Position 1"},
  "pads": {"I_0_0": {"hit_bunches": 1, "edep_sum_MeV": 0.2, "max_current_A": 2e-06, "tsc_A": -2e-06, "reconstructed_events": 1, "selected_events": 1}},
  "current_threshold_scan": [{"threshold_uA": 1.0, "threshold_A": 1e-06, "triggered_bunches": 1, "trigger_rate": 0.5,
                              "effective_counts": 3.5173866957521973, "relative_precision": 0.533199755648325, "status": "ok",
                              "side_I": {"triggered_bunches": 1, "trigger_rate": 0.5}, "side_II": {"triggered_bunches": 0, "trigger_rate": 0.0}}],
  "voltage_threshold_scan": [],
  "tsc": {"formula": "sum_signed_current", "dt_s": 1e-10, "total_A": -2e-06, "side_I_A": -2e-06, "side_II_A": 0.0}
}
```

### 数据与图像文件

`<pos>` 为焊盘位置名：

| 文件名 | 写出环节 / 脚本 | 内容与主要字段 | 单位 |
| --- | --- | --- | --- |
| `nodes/deposit/<节点号>/deposit.h5` | [`deposit`](../stages/deposit.md)（`src/raser_app/cflm/deposits.py`） | 单次 Geant4 运行记录的全部 `24` 块焊盘能量沉积步：属性 `generated_events`（等于 `BeamOn`）、`recorded_events`、`generated_fraction`（取 `1.0`）；数据集 `event`、`count`、`detector`（取 `<side>_<i>_<j>`）、焊盘局部坐标 `x`/`y`/`z`、固定时刻 `t = 0.0`、`e`、`pairs` | 坐标 $\mu\text{m}$，时间 $\text{s}$，能量 $\text{MeV}$，`pairs` 为对 |
| `nodes/current/<节点号>/current.<pos>.h5` | [`current`](../stages/current.md) | 焊盘 `<pos>` 在有沉积束团中的感应电流与净电荷（该焊盘无沉积时文件不含事例）：属性 `dt`、`n_electrodes`，作业带种子时另有 `seed`；数据集 `electrodes`、`event`、`t0`、`count`、`pairs`、`sensitive_pairs`、`carriers_without_field`、`charge`、`stored`、`index`、`current`，带种子时另有 `event_seed` | `dt`、`t0` 为 $\text{s}$，`charge` 为 $\text{C}$，`current` 为 $\text{A}$ |
| `nodes/readout/<节点号>/readout.<pos>.h5` | [`readout`](../stages/readout.md) | 焊盘 `<pos>` 经器件等效电路与前端放大器链求解并叠加频域热噪声后的输出电压波形（无对应电流文件时不写对应 `.h5`）：属性 `electrodes`、`dt`、`pre_window`（信号前基线段长度，$\text{s}$，读取时必需）、`pulse_edge`，以及按写入参数决定是否存在的 `device_circuit`；数据集 `event`、`t0`、`count`、`stored`、`index`、`voltage` | `dt`、`t0` 为 $\text{s}$，`voltage` 为 $\text{V}$ |
| `nodes/digitizer/<节点号>/digitizer.<pos>.h5` | [`digitizer`](../stages/digitizer.md) | 焊盘 `<pos>` 经模拟带宽、采样与量化得到的数字波形（无对应读出文件时不写对应 `.h5`；格式见[`stages/digitizer`](../stages/digitizer.md)）：属性 `electrodes`、`sampling_period`、`lsb_V`、`offset_V`、`bits`、`pulse_edge`、`device`；数据集 `event`、`t0`、`count`、`stored`、`index`、`clipped`、`code` | `sampling_period`、`t0` 为 $\text{s}$，`lsb_V`、`offset_V` 为 $\text{V}$，`bits` 为位，`code` 无量纲 |
| `nodes/trigger/<节点号>/trigger.<pos>.h5` | [`trigger`](../stages/trigger.md) | 焊盘 `<pos>` 按触发条件判选后被记录事例的事例号数据集 `event`（`int64`）与 `trigger_time`（`float64`；无对应数字波形文件时不写对应 `.h5`） | 时间 $\text{s}$ |
| `nodes/reconstruction/<节点号>/reconstruction.<pos>.h5` | [`reconstruction`](../stages/reconstruction.md) | 焊盘 `<pos>` 对 `digitizer.<pos>.h5` 中被 `trigger.<pos>.h5` 记录事例重建的事件特征表（无对应输入时不写对应 `.h5`）：属性 `electrodes`、`threshold`、`amplitude_threshold`、`fractions`、`edge`；数据集 `event`、`selected`、`cluster_size`、`cluster_center`、`traced`、`baseline`、`noise`、`amplitude`、`above`、`ToA`、`ToT`、`CoG`、`area`、`CFD` | 电压与阈值 $\text{V}$，时间 $\text{s}$，面积 $\text{V}\cdot\text{s}$ |
| `nodes/analysis/<节点号>/result.json`（不扫描时为 `analysis/result.json`，扫描时为 `points/<点名>/analysis/result.json`） | [`analysis`](../stages/analysis.md)（`src/raser_app/cflm/analysis.py`） | 单扫描点汇总 JSON：文献出处 `reference`、总/命中/空束团数 `bunches`、统计范围 `window`、阈值、固定的 $N_0$ 及其文献出处 `settings`、固定 24 块焊盘逐路统计 `pads.<pos>`（`side`、`row`、`col`、`hit_bunches`、`edep_sum_MeV`、`edep_mean_MeV`、`edep_mean_per_bunch_MeV`、`max_current_A`、`mean_peak_current_A`、`total_charge_C`、`tsc_A`、`max_voltage_V`、`mean_peak_voltage_V`、`reconstructed_events`、`selected_events`）、`current_threshold_scan` 与 `voltage_threshold_scan`（每档均记录双侧 OR 和 `side_I`/`side_II` 的 `triggered_bunches`、`trigger_rate`，另以 `side_I_triggered_bunches`、`side_II_triggered_bunches` 重复记两侧触发束团数，仅双侧 OR 另有 `zero_probability`、`effective_counts`、`relative_precision`、`status`）、以及 `tsc`（`formula`, `matches_paper_10GHz`、`paper_sampling_rate_Hz`、`dt_s`、`sampling_rate_Hz`、`total_A`/`side_I_A`/`side_II_A`、`integrated_charge_C`、`collected_charge_C`） | 能量 $\text{MeV}$，电流与 TSC $\text{A}$，电荷 $\text{C}$，电压 $\text{V}$，时间 $\text{s}$，采样率 $\text{Hz}$，精度无量纲 |
| `nodes/analysis/<节点号>/events.h5`（不扫描时为 `analysis/events.h5`，扫描时为 `points/<点名>/analysis/events.h5`） | [`analysis`](../stages/analysis.md)（`src/raser_app/cflm/analysis.py`） | 逐束团（全部 `total_bunches` 行，含空束团）二维与布尔数据集：属性 `pads`（24 焊盘名）、`current_thresholds_uA`、`voltage_thresholds_mV`、`dt_s`；数据集 `job`（`int64`）、`event`（`int64`）、`edep_MeV`/`peak_current_A`/`charge_C`/`tsc_A`/`peak_voltage_V`（均 `(total_bunches, 24)` `float64`）、`current_or`/`voltage_or`（`bool` 矩阵，列数等于阈值数。关闭电压扫描时 `voltage_or` 有零列，电压阈值属性与 JSON 的 `voltage_threshold_scan` 为空数组） | 能量 $\text{MeV}$，电流与 TSC $\text{A}$，电荷 $\text{C}$，电压 $\text{V}$ |
| `nodes/analysis/<节点号>/plots/pad_edep`, `pad_max_current`, `pad_max_voltage`, `threshold_scan`（各含 `.png` 与 `.pdf`，不扫描时在 `analysis/plots/`，扫描时在 `points/<点名>/analysis/plots/`） | [`analysis`](../stages/analysis.md)（`src/raser_app/cflm/analysis.py`） | 三张双侧（Side I `-x` / Side II `+x`）`6 × 2` 焊盘空间热图（总沉积能量、最大峰值电流、最大峰值读出电压）与一张电流阈值扫描图（配置电压阈值时增加一行），显示触发束团数 $N_{\text{trig}}$ 与相对统计精度 $\nu$ | 能量 $\text{MeV}$，电流 $\mu\text{A}$，电压 $\text{mV}$，触发数（束团），$\nu$ 无量纲 |
| `./cflm/analysis/points.json` 与 `plots/trend.png`, `.pdf`（`nodes/across/<节点号>/`） | [`analysis`](../stages/analysis.md)（`src/raser_app/cflm/analysis.py`） | 多扫描点跨点汇总：`points.json` 记录各点变化扫描选项、`total_bunches`、`recorded_bunches`、`window`、`settings`、`tsc` 及各档阈值的扫描结果；单一数值扫描轴时另绘制 `1 × 3` 趋势图 `trend.{png,pdf}`（触发束团数、TSC 与相对统计精度 $\nu$ 随扫描变量变化） | 横轴为扫描变量物理量与单位，未登记物理单位的扫描键（如 `readout.pre_window_ns`）以键名显示；TSC $\mu\text{A}$；$\nu$ 无量纲 |
| `nodes/current/<节点号>/plots/drift_path_<event>.png`, `.pdf` 与 `current_<event>.png`, `.pdf` | [`current`](../stages/current.md) | 当 `current.plots > 0` 时，在对应 `current.<pos>` 节点内为焊盘 `<pos>` 的前 `plots` 个有沉积束团绘制的三维/$x$-$z$ 载流子漂移路径图与电极感应电流波形图 | 空间坐标 $\mu\text{m}$，时间 `Time [ns]`，电流 `Current [μA]` |
