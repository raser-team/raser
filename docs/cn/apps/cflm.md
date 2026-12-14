# CEPC 快速亮度监测器（`apps/cflm`）

`cflm`（CEPC Fast Luminosity Monitor，CEPC 快速亮度监测器，`raser_app` 包）模拟对撞机束团中的丢失电子撞击铜束流管后，在管外壁两侧 `24` 块探测焊盘（pad）中留下的信号响应。它以单块探测焊盘器件（Si 或 4H-SiC）为主体，读取 [探测器组件（`components/device`）](../components/device.md)、组件 `source/cflm_p1.json`（铜束流管与丢失电子配置）、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md) 与 [触发组件（`components/trigger`）](../components/trigger.md)，依次走完从 [`field`](../stages/field.md) 到 [`reconstruction`](../stages/reconstruction.md) 的七个环节：全部焊盘共用同 `1` 个单焊盘 [`field`](../stages/field.md) 场节点，每个作业有 `1` 个 [`deposit`](../stages/deposit.md) 节点（运行 Geant4 一次算出全部 `24` 块焊盘的能量沉积，写入同一个 `deposit.h5`），而 [`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md) 与 [`reconstruction`](../stages/reconstruction.md) 则由 `chain.expand` 按 `24` 个焊盘位置 `<pos>`（`I_-3_0` 至 `II_2_1`）各建 `24` 个切片 `current.<pos>`、`readout.<pos>`、`digitizer.<pos>`、`trigger.<pos>`、`reconstruction.<pos>`（每个切片各自落在 `nodes/<环节>/<节点号>/` 节点内，分别写出 `current.<pos>.h5`、`readout.<pos>.h5`、`digitizer.<pos>.h5`、`trigger.<pos>.h5`、`reconstruction.<pos>.h5`）；输出各焊盘的感应电流、读出电压波形与重建特征表。局限：`cflm` 尚未接入 [`analysis`](../stages/analysis.md)（`Cflm.stages` 不含 `analysis` 且 `Workflow.analysis` 为 `None`），通用 `analysis` 的多焊盘汇总（例如 cflm 各焊盘的汇总）也还没做。

## 装置与通用范式

### 通用做法与坐标变换

在环形正负电子对撞机（CEPC）中，对撞区附近的辐射巴巴散射或束流损失会产生偏离束流包络的高能丢失电子。这些丢失电子以小掠射角撞击铜束流管内壁并在管壁中产生电磁簇射，次级正负电子与 $\gamma$ 光子穿出铜管外壁。快速亮度监测器（CFLM）在铜束流管外壁左右两侧对称贴装快速耐辐照半导体探测焊盘阵列（如 4H-SiC PiN 二极管），逐束团测量两侧各焊盘的信号脉冲幅度与到达时刻，从而实时监测对撞亮度与束流损失空间分布。

在 `src/raser_app/cflm/cflm_p1.py` 与 `deposits.py` 中，铜束流管外壁两侧共排布 `24` 块尺寸为 $l_x \times l_y \times l_z$（单位 $\mu\text{m}$）的探测焊盘，位置编号为 `<side>_<i>_<j>`。第 `(side, i, j)` 块焊盘中心在束流管全局坐标系（单位 $\mu\text{m}$）中的位置 $(x_{\text{pad}}, y_{\text{pad}}, z_{\text{pad}})$ 为：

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

式 (1) 由 `src/raser_app/cflm/cflm_p1.py` 的 `cflmDetectorConstruction.pads` 实现，式 (2) 由 `src/raser_app/cflm/deposits.py` 的 `pad_frame` 实现。`cflm` 采用与 4H-SiC PIN 时间分辨研究相同的 UCSC（`SantaCruz`）加宽带放大器读出链，见文献 [1]（T. Yang et al., “Time Resolution of the 4H-SiC PIN Detector”, *Front. Phys.* 10 (2022) 718071, doi:10.3389/fphy.2022.718071）。

### 铜束流管、24 块焊盘与丢失电子配置（`cflm_p1.json`）

组件 `src/raser_app/cflm/components/source/cflm_p1.json` 与 `cflm_p1.py` 定义了 Geant4 束流管几何与丢失电子粒子枪参数；`cflm` 像 `bmos` 一样把 `src/raser_app/cflm` 登记为自己的组件根（`Cflm.components = ("raser_app/cflm",)`），`config.json` 的 `deposit.source` 写它的组件名 `cflm_p1`，命令起作业前经统一的组件加载器（`load_component("source", "cflm_p1")`，见[公共基础设施（`supports`）](../supports/README.md)）读出它的内容记进 `deposit` 切片的输入，`deposits.py` 只用记下的这份；文件内容一变，`deposit` 节点就变，不复用旧结果。查找顺序：先找当前项目的 `components/source/cflm_p1.json`，再找 `cflm` 自己的这一份，再找 `RASER_COMPONENT_PATH`，最后找包内 `raser/components/source/`；项目里放同名文件即可换掉铜束流管与丢失电子配置：

- **世界与铜束流管（`world`、`pipe`、`vacuum`）**：
  - 世界立方体 `world`：材料 `"G4_AIR"`，半尺寸为 $2000\ \text{mm} \times 2000\ \text{mm} \times 2000\ \text{mm}$；
  - 铜束流管 `pipe`：`G4Tubs` 圆柱管，材料 `"G4_Cu"`，内半径 `Rmin = 28` $\text{mm}$，外半径 `Rmax = 31` $\text{mm}$（管壁厚 $3\ \text{mm}$），全长 `Pipe_Z = 700` $\text{mm}$（半长 $350\ \text{mm}$），起始方位角 `PipeSphi = 0` $\text{deg}$、张角 `PipeDphi = 360` $\text{deg}$，中心坐标 `[0, 0, 250]` $\text{mm}$（沿束流方向覆盖 $z \in [-100, 600]\ \text{mm}$）；
  - 管内真空 `vacuum`：`G4Tubs` 圆柱，材料 `"G4_Galactic"`，内半径 `VACmin = 0` $\text{mm}$，外半径 `VACmax = 28` $\text{mm}$，全长 `VAC_Z = 700` $\text{mm}$，中心坐标 `[0, 0, 250]` $\text{mm}$。
- **24 块探测焊盘（`detector_<side>_<i>_<j>`）**：两侧（`I` 在 $x \le -31\ \text{mm}$，`II` 在 $x \ge +31\ \text{mm}$）各排 $6\text{ 行} \times 2\text{ 列} = 12$ 块焊盘，共 `24` 块，沿束流方向从 `pads_from_z_mm = 225` $\text{mm}$ 开始排布。`pad_material` 仅支持器件材料 `material == "Si"`（取 `"G4_Si"`）或 `"SiC"`（用核心的 `material_of`（`src/raser/core/deposit/geant4/detector_construction.py`）按 `SIC` 构建 `G4Material`：4H-SiC 密度 $3.211\ \text{g/cm}^3$（Ioffe NSM 数据库），Si 与 C 原子数 $1 : 1$，即质量分数 Si $0.7005$、C $0.2995$；传入其他材料抛出 `ValueError`），焊盘内最大步长 `maxStep = 2` $\mu\text{m}$。
- **丢失电子粒子枪（`cflmPrimaryGeneratorAction`）**：每次运行模拟 `BeamOn = 1` 个束团（事例），每个束团通过 `G4ParticleGun` 同时发射 `NumofGun = 3` 个丢失电子（`par_type = "e-"`），3 个丢失电子的动能 `par_energy`（$\text{GeV}$）、起始位置 `par_in`（$\text{mm}$）与动量方向向量 `par_direct`（无量纲方向分量）如下表：

| 电子序号 | 动能 `par_energy`（$\text{GeV}$） | 起始坐标 `par_in` $[X_0, Y_0, Z_0]$（$\text{mm}$） | 动量方向向量 `par_direct` $[d_x, d_y, d_z]$ |
| --- | --- | --- | --- |
| `0` | `21.906` | `[27.913, -2.7834, 98.2917]` | `[0.0321, -0.0023, 21.906]` |
| `1` | `25.9726` | `[-27.893, 2.647, 108.2917]` | `[-0.0483, 0.003, 25.9725]` |
| `2` | `24.7832` | `[27.8585, 2.8364, 78.2917]` | `[0.0434, 0.003, 24.7832]` |

局限：`cflm_p1.py` 的 `RecordDetector` 仅记录每个沉积步的步首位置 `point_in` 与沉积能量 `edep`，不记录 Geant4 全局时刻，因此 `deposits.py` 将所有沉积步的时刻 `t` 固定写入 `0.0 s`，不反映束团内不同电子及次级簇射粒子到达不同焊盘的飞行时间差。

### 代码执行步骤与内置常数

`cflm` 在 `src/raser_app/cflm/__init__.py` 中定义，由 `chain.expand(devices, deposit=_deposits, application=cls.application, deposit_keys=("deposit.source",), deposit_kinds=("source",), deposit_counts=())` 为全部 `24` 块焊盘位置 `PADS`（`I_-3_0` 至 `II_2_1`）展开七个环节的切片（`Cflm.stages` 为 `field` 至 `reconstruction`，未接 `analysis`）：每个扫描点共用 `1` 个单焊盘共享 `field` 切片（对应器件 project 下的场节点）；每个作业有 `1` 个 `deposit` 切片（`1` 个 `deposit` 节点，全部 `24` 块焊盘的沉积写在同一个 `deposit.h5`），以及 `current.<pos>`、`readout.<pos>`、`digitizer.<pos>`、`trigger.<pos>`、`reconstruction.<pos>` 各 `24` 个按焊盘拆分的切片（共 `120` 个位置切片，各自落在对应的 `nodes/<环节>/<节点号>/` 节点内），按以下顺序执行：

1. **模拟束团丢失电子并写出 24 块焊盘沉积（`deposit` 节点，`deposits.deposits`）**：构造单焊盘 `Detector`，取运行记录里 `deposit.source` 指的组件内容（`kwargs["_files"]["source"]`），调用 `cflm_p1.simulate_bunches(g4_dic, seed, my_d)` 运行 Geant4 `FTFP_BERT` 物理列表与 `G4StepLimiterPhysics`。`simulate_bunches` 先占用本进程唯一的一次 Geant4 运行（已被占用时抛 `RuntimeError`，见[能量沉积与电离（`core/deposit`）](../core/deposit.md)的“Geant4 分支”第 4 步）；运行结束或中途失败，建出的物理列表、几何、动作初始化及其动作都交给 Geant4 删除，随机引擎留到进程结束（CLHEP 只借用它的指针），Python 都不再删；探测器的构造函数自己出错时，交给 Geant4 的是已建出的物理体、逻辑体和实体，探测器对象仍由 Python 删除。在 `bunch_deposits` 中遍历每个束团和全部 `24` 块焊盘，跳过 `energy <= 0` 的占位步（无沉积焊盘在 `simulate_bunches` 中填 `[[0, 0, 0]]` 和 `[0]`），对其余有效步用式 (2) 的 `pad_frame` 转为焊盘局部坐标 $(x, y, z)$，将 `detector` 记为 `<side>_<i>_<j>`、时刻 `t` 记为 `0.0` $\text{s}$，调用 `ionized_pairs(event, my_d.material)`（默认 `fano=True`）抽样电子-空穴对数 `pairs`，写入 `deposit` 节点的 `deposit.h5`。若所有束团在 24 块焊盘中均无有效沉积（`not found.events`），抛出 `Ended` 提前结束作业。
2. **复用或补算单焊盘共享场（`field` 节点）**：复用单焊盘器件在 `work/<det_name>/field/nodes/<节点号>/` 下的电场、权重场与等效电路参数，由全部 `24` 块焊盘共用；找不到场时，所需的场在作业开始前补算，存进器件 project 的 `field/`。
3. **24 路载流子漂移（`current.<pos>` 切片）**：为 `24` 个焊盘位置 `<pos>`（`I_-3_0` 至 `II_2_1`）各建 `1` 个 `current.<pos>` 切片，各自对应 `nodes/current/<节点号>/` 下的独立节点并派生各自切片种子；每个 `current.<pos>` 切片先检查 `deposit.h5` 中是否存在 `detector == <pos>` 的沉积步：若该焊盘在本作业无沉积，返回 `{"events": 0}` 且不写 `current.<pos>.h5`；若有沉积，调用 `write_induced_currents(..., detector=position)` 仅漂移属于该焊盘的沉积步，写出 `nodes/current/<节点号>/current.<pos>.h5`（当 `current.plots > 0` 时在该节点的 `plots/` 下绘图）。
4. **24 路电子学读出、数字化、触发与事件重建（`readout.<pos>`、`digitizer.<pos>`、`trigger.<pos>`、`reconstruction.<pos>` 切片）**：每个焊盘位置 `<pos>` 在这四个环节各自拥有独立切片与各自对应的 `nodes/<环节>/<节点号>/` 节点（并各用独立派生切片种子）；上游 `<pos>` 未留下对应 `.h5` 文件时，下游切片直接返回 `{"events": 0}` 且不写 `.h5` 文件；否则依次在各自节点内执行：`readout.<pos>` 调用 `ngspice` 求解前端放大器链输出电压波形并叠加频域热噪声，写出 `readout.<pos>.h5`；`digitizer.<pos>` 按模拟带宽、采样率与量化位数把波形量化为码，写出 `digitizer.<pos>.h5`（格式见[`stages/digitizer`](../stages/digitizer.md)）；`trigger.<pos>` 按触发条件判选被记录的事例，写出含事例号数据集 `event`（`int64`）与 `trigger_time`（`float64`）的 `trigger.<pos>.h5`；`reconstruction.<pos>` 读 `digitizer.<pos>.h5` 里被 `trigger.<pos>.h5` 记录的事例，按 `lsb_V`、`offset_V` 把量化码换回电压（$\text{V}$，采样时刻为 `t0 + k·sampling_period`），扣除前段内的基线提取幅度与定时特征，将找到团簇种子的事例记为 `selected`，写出 `reconstruction.<pos>.h5`。
5. **统计（尚未接入）**：`Cflm.stages` 不含 `analysis` 且 `Workflow.analysis` 为 `None`，运行 `raser cflm` 不执行 `analysis`（`examples/cflm/config.json` 中保留 `"analysis": {}` 仅因配置段全集取自 `chain.SECTIONS`，该段处于空闲状态）。局限：`cflm` 尚未接入 `analysis`，通用 `analysis` 对 cflm 24 块焊盘的汇总统计也还没做。

`cflm` 中的内置常数如下表：

| 常数名或固定项 | 取值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `PADS` | `24` 个位置（`I_-3_0` 至 `II_2_1`） | 个 | `src/raser_app/cflm/__init__.py`，两侧（`I`、`II`）$\times$ `6` 行（`i = -3..2`）$\times$ `2` 列（`j = 0..1`）焊盘位置元组 |
| 环节切片与节点布局 | 每扫描点 `1` 个共享 `field` 切片；每作业 `1` 个 `deposit` 切片，`current` 至 `reconstruction` 各 `24` 个 `<环节>.<pos>` 切片（共 `122` 个切片）；未设 `analysis` | 切片 / 节点 | `src/raser_app/cflm/__init__.py` 与 `src/raser/stages/chain.py` 的 `chain.expand`，`deposit` 节点写单份 `deposit.h5`，`current.<pos>` 至 `reconstruction.<pos>` 各在自己的 `nodes/<环节>/<节点号>/` 节点内写对应 `.<pos>.h5` |
| 世界立方体半边长 | `2000` | $\text{mm}$ | `src/raser_app/cflm/cflm_p1.py`，Geant4 世界体半尺寸 |
| 束流管与焊盘旋转角 | `3 * pi / 2`（`270`） | $\text{rad}$（$\text{deg}$） | `src/raser_app/cflm/cflm_p1.py`，将焊盘局部坐标旋转贴合铜管两侧外壁的绕 $Z$ 轴旋转角 |
| Geant4 `"SiC"` 密度与配比 | `3.211`（Ioffe NSM 数据库），原子数 `1 : 1`（质量分数 Si `0.7005`、C `0.2995`） | $\text{g/cm}^3$ | `src/raser/core/deposit/geant4/detector_construction.py` 的 `SIC`，cflm 的 `pad_material` 由 `material_of` 构建碳化硅焊盘材料 |
| 沉积步固定时刻 `t` | `0.0` | $\text{s}$ | `src/raser_app/cflm/deposits.py`，`cflm_p1` 沉积步未携带时间戳时写入 `deposit.h5` 的固定时刻 |

## 用到的环节和组件

### 环节

- [`deposit`](../stages/deposit.md)：由 `src/raser_app/cflm/deposits.py` 替换标准单器件沉积，每个作业 `1` 个节点，在铜束流管几何下模拟束团丢失电子簇射并把全部 `24` 块焊盘的沉积步写入同一个 `deposit.h5`。
- [`field`](../stages/field.md)：复用单块焊盘器件在 `work/<det_name>/field/nodes/<节点号>/` 下的场节点，供全部 `24` 块焊盘共用；找不到场时在作业开始前补算，存进器件 project 的 `field/`。
- [`current`](../stages/current.md)：按 `24` 个焊盘位置 `<pos>` 各建 `1` 个 `current.<pos>` 切片（各自对应独立节点），筛选 `deposit.h5` 中属于该焊盘的沉积步并在共享场中漂移载流子，写出对应节点的 `current.<pos>.h5`（该焊盘无沉积时不写 `.h5`）。
- [`readout`](../stages/readout.md)：按 `24` 个焊盘位置各建 `1` 个 `readout.<pos>` 切片（各自对应独立节点），把有对应 `current.<pos>.h5` 焊盘的感应电流送入器件等效电路与前端放大器链，求解输出电压波形并叠加频域热噪声，写出 `readout.<pos>.h5`。
- [`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)：按 `24` 个焊盘位置各建 `1` 个 `digitizer.<pos>` 与 `trigger.<pos>` 切片（各自对应独立节点），对有上游文件的焊盘执行数字化采样量化写出 `digitizer.<pos>.h5`，再按触发条件判选被记录的事例写出 `trigger.<pos>.h5`。
- [`reconstruction`](../stages/reconstruction.md)：按 `24` 个焊盘位置各建 `1` 个 `reconstruction.<pos>` 切片（各自对应独立节点），读各焊盘 `digitizer.<pos>.h5` 中被 `trigger.<pos>.h5` 记录的事例，把量化码换回电压（$\text{V}$），提取脉冲幅度、`ToA`、`ToT`、`CoG`、`area` 与 `CFD` 特征表，写出 `reconstruction.<pos>.h5`。
- [`analysis`](../stages/analysis.md)：`cflm` 尚未接入 `analysis`（`Cflm.stages` 不含该环节且 `Workflow.analysis` 为 `None`），不运行该环节。局限：多电极、多位置的汇总统计（例如 cflm 各焊盘的汇总）还没做。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供单块探测焊盘的尺寸 `l_x`、`l_y`、`l_z`（$\mu\text{m}$）、材料 `material`（`"Si"` 或 `"SiC"`）、掺杂、偏压与温度定义（如 `NJU-PiN.json`、`HPK-Si-PiN.json`）。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：由组件 `src/raser_app/cflm/components/source/cflm_p1.json` 定义铜束流管、真空与 3 个高能丢失电子参数。
- [前端读出电路组件（`components/readout`）](../components/readout.md)：提供以 `+` 串联的 SPICE 放大器级与终端负载子电路（默认 `SantaCruz+Gali52+Termination50`）。
- [数字化器组件（`components/digitizer`）](../components/digitizer.md) 与 [触发组件（`components/trigger`）](../components/trigger.md)：提供数字化采样量化与触发阈值定义。

## 跑法与配置

运行 `cflm` 应用，或在 `config.json` 中扫描偏压、器件、前端放大器与改写阈值参数（器件写在 `config.json` 中，不作为命令行位置参数，可作扫描轴；命令行用法见[命令行接口](../cli.md#命令)）：

```bash
raser cflm
```

按 [架构总纲](../architecture.md#project) 的分段格式，实验文件夹 `work/cflm/config.json` 的配置结构如下。下面只摘和本页有关的段；`examples/cflm/config.json` 里八段都写全。

```json
{
  "workflow": "cflm",
  "device": "NJU-PiN",
  "field": {
    "voltage": -500.0,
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
  }
}
```

使用者在 `cflm` 工作流中能设的配置键及 `src/raser_app/cflm/components/source/cflm_p1.json` 中的装置键如下表（各环节设置的详细说明见[仿真链与环节入口（`stages`）](../stages/README.md#设置)）。环节设置的“示例里的值”是 `examples/cflm/config.json` 写的值，`config.json` 缺了要用的键时报错，指出缺的“段.键”；`cflm_p1.json` 的键列的是文件里的值：

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `-500.0`（写 `null` 时取器件文件里的偏压） | $\text{V}$ | 24 块焊盘共用的反向偏置电压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有辐照块时为 `0`） | $\text{cm}^{-2}$ | 24 块焊盘共用的辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `deposit.source` | `"cflm_p1"` | 无 | 铜束流管与丢失电子配置的组件名（`components/source/<名字>.json`），必填；缺了报 `config.json has no deposit.source` |
| `current.plots` | `0` | 束团 | 每个焊盘位置画载流子漂移路径图与电流图的前若干个有沉积束团数 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `+` 连接的前端放大器与终端负载组件链 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖含 `resistive_layer` 焊盘器件的阻性层方阻 |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 提取 `ToA`、`ToT`、`CoG`、`area` 及邻近电极入簇的过阈阈值 |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子通道的幅度阈值；在被 `trigger` 记录的事例里找到种子的记为 `selected`（事例记不记录由 `trigger` 决定） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例列表，每项须位于 `(0, 1)` 开区间内 |
| `reconstruction.edge` | `null`（沿用 `readout` 写出的 `pulse_edge`） | 无 | 阈值作用的脉冲边沿方向，可选 `"rising"` 或 `"falling"` |
| `pipe`, `vacuum`, `world`（`cflm_p1.json`） | `G4_Cu`（$R_{\min}=28$, $R_{\max}=31$, $Z=700\ \text{mm}$）, `G4_Galactic`, `"G4_AIR"` | $\text{mm}$, $\text{deg}$ | 铜束流管、管内真空圆柱与世界材料定义 |
| `pads_from_z_mm`（`cflm_p1.json`） | `225` | $\text{mm}$ | 24 块焊盘沿束流方向的起始 $z$ 坐标 |
| `BeamOn`, `NumofGun`（`cflm_p1.json`） | `1`, `3` | 束团, 粒子 | 每作业模拟的束团数与每束团同时发射的丢失电子数 |
| `par_type`, `par_energy`, `par_in`, `par_direct`, `maxStep`（`cflm_p1.json`） | `"e-"`, `[21.906, 25.9726, 24.7832]`, 3 组起点与方向, `2` | 无, $\text{GeV}$, $\text{mm}$, 无量纲, $\mu\text{m}$ | 丢失电子粒子类型、各粒子能量、起点坐标、动量方向与焊盘内最大步长 |

其余参数（24 个焊盘位置命名 `I_-3_0` 至 `II_2_1` 及 6 行 2 列索引范围、世界立方体半边长 `2000 mm`、绕 $Z$ 轴旋转角 $3\pi/2\ \text{rad}$、沉积步固定时刻 `0.0 s`、电离对数 Fano 抽样开关 `fano = True`、漂移时间窗与时间步长档位、`ngspice` 噪声分析频率范围与前端温度 `27 °C`）全部写死在代码里。

所有焊盘属于 `Device` 槽位。在 `digitizer` 段填写 `"Device.full_scale_V": 0.08` 时，全部焊盘使用该满量程。见[数字化环节](../stages/digitizer.md#按槽位设置满量程)。

## 输出

结果存放在 `work/cflm/` 下（存放结构见[架构总纲](../architecture.md#结果)）：各环节节点在 `work/cflm/nodes/<环节>/<节点号>/`（各含一份 `node.json`；每作业 `deposit` 占 `1` 个节点，`current`、`readout`、`digitizer`、`trigger`、`reconstruction` 按 `24` 个焊盘位置 `<pos>` 各占 `24` 个节点，即按 `stage_of("<环节>.<pos>") == "<环节>"` 存放在各自指纹节点下），按扫描点视图为 `work/cflm/points/latest/<点名>/deposit/<作业号>` 以及 `work/cflm/points/latest/<点名>/<环节>.<pos>/<作业号>`（软链接，`points/latest/<点名>/field` 是指向共享场节点的软链接），参数表为 `work/cflm/points.json`，单焊盘器件的场节点存放在 `work/<器件>/field/nodes/<节点号>/`；因未接入 `analysis`，不生成 `analysis` 节点、`points/latest/<点名>/analysis` 或 `work/cflm/analysis/`。

### 数据与图像文件

`<pos>` 取 `I_-3_0` 至 `II_2_1` 共 `24` 个焊盘位置名（以下 `current` 至 `reconstruction` 各自在对应 `<环节>.<pos>` 切片的独立节点 `<节点号>` 下写出）：

| 文件名 | 写出环节 / 脚本 | 内容与主要字段 | 单位 |
| --- | --- | --- | --- |
| `nodes/deposit/<节点号>/deposit.h5` | [`deposit`](../stages/deposit.md)（`src/raser_app/cflm/deposits.py`） | 单次 Geant4 运行记录的全部 `24` 块焊盘能量沉积步：属性 `generated_events`（等于 `BeamOn`）、`recorded_events`、`generated_fraction`（取 `1.0`；`emission_probability` 为规划中属性，现行代码尚未实现）；数据集 `event`、`count`、`detector`（取 `<side>_<i>_<j>`）、焊盘局部坐标 `x`/`y`/`z`、固定时刻 `t = 0.0`、`e`、`pairs` | 坐标 $\mu\text{m}$，时间 $\text{s}$，能量 $\text{MeV}$，`pairs` 为对 |
| `nodes/current/<节点号>/current.<pos>.h5` | [`current`](../stages/current.md) | 焊盘 `<pos>` 在有沉积束团中的感应电流与净电荷（该焊盘无沉积时不写对应 `.h5`）：属性 `electrodes`、`dt`；数据集 `event`、`t0`、`count`、`pairs`、`sensitive_pairs`、`carriers_without_field`、`charge`、`stored`、`index`、`current` | `dt`、`t0` 为 $\text{s}$，`charge` 为 $\text{C}$，`current` 为 $\text{A}$ |
| `nodes/readout/<节点号>/readout.<pos>.h5` | [`readout`](../stages/readout.md) | 焊盘 `<pos>` 经器件等效电路与前端放大器链求解并叠加频域热噪声后的输出电压波形（无对应电流文件时不写对应 `.h5`）：属性 `electrodes`、`dt`、`pulse_edge`、`device_circuit`；数据集 `event`、`t0`、`count`、`stored`、`index`、`voltage` | `dt`、`t0` 为 $\text{s}$，`voltage` 为 $\text{V}$ |
| `nodes/digitizer/<节点号>/digitizer.<pos>.h5` | [`digitizer`](../stages/digitizer.md) | 焊盘 `<pos>` 经模拟带宽、采样与量化得到的数字波形（无对应读出文件时不写对应 `.h5`；格式见[`stages/digitizer`](../stages/digitizer.md)）：属性 `electrodes`、`sampling_period`、`lsb_V`、`offset_V`、`bits`、`pulse_edge`、`device`；数据集 `event`、`t0`、`count`、`stored`、`index`、`clipped`、`code` | `sampling_period`、`t0` 为 $\text{s}$，`lsb_V`、`offset_V` 为 $\text{V}$，`bits` 为位，`code` 无量纲 |
| `nodes/trigger/<节点号>/trigger.<pos>.h5` | [`trigger`](../stages/trigger.md) | 焊盘 `<pos>` 按触发条件判选后被记录事例的事例号数据集 `event`（`int64`）与 `trigger_time`（`float64`；无对应数字波形文件时不写对应 `.h5`） | 时间 $\text{s}$ |
| `nodes/reconstruction/<节点号>/reconstruction.<pos>.h5` | [`reconstruction`](../stages/reconstruction.md) | 焊盘 `<pos>` 对 `digitizer.<pos>.h5` 中被 `trigger.<pos>.h5` 记录事例重建的事件特征表（无对应输入时不写对应 `.h5`）：属性 `electrodes`、`threshold`、`amplitude_threshold`、`fractions`、`edge`；数据集 `event`、`selected`、`cluster_size`、`cluster_center`、`traced`、`baseline`、`noise`、`amplitude`、`above`、`ToA`、`ToT`、`CoG`、`area`、`CFD` | 电压与阈值 $\text{V}$，时间 $\text{s}$，面积 $\text{V}\cdot\text{s}$ |
| 无输出文件（未接入 `analysis`） | [`analysis`](../stages/analysis.md) | 局限：`Cflm.stages` 不含 `analysis` 且 `Workflow.analysis` 为 `None`，cflm 多焊盘汇总统计尚未实现，不生成 `analysis` 节点、单点 `analysis` 视图或 `work/cflm/analysis/`。 | 无 |
| `nodes/current/<节点号>/plots/drift_path_<event>.png`, `.pdf`, `.root` 与 `current_<event>.png`, `.pdf`, `.root` | [`current`](../stages/current.md) | 当 `current.plots > 0` 时，在对应 `current.<pos>` 节点内为焊盘 `<pos>` 的前 `plots` 个有沉积束团绘制的三维/$x$-$z$ 载流子漂移路径图与电极感应电流波形图 | 空间坐标 $\mu\text{m}$，时间 `Time [ns]`，电流 `Current [μA]` |
