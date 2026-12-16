# 束流望远镜空间分辨测试（`bench/telescope`）

`telescope`（`raser_bench` 包）是继承 `raser` 实验基类的测试类（见[架构总纲](../architecture.md#实验是-python-类)），用束流望远镜测量位置灵敏被测器件（DUT）在 $x$、$y$ 方向的空间分辨。望远镜固定 8 个槽位，沿束流依次是 3 层参考层 `ref1`–`ref3`、两块被测器件 `dut1`、`dut2`、3 层参考层 `ref4`–`ref6`，每块都是按器件文件建成的真实器件。参考层默认是 `TAICHU3`（太初 3 号 CMOS 像素探测器），命令行给定的器件替换两块被测器件。每个槽位的器件可以换成别的独立读出像素器件，层间距可调，每一层的板子可以朝 $x$-$y$ 平面内四个方向之一摆放；槽位数由 `telescope` 实验类定，配置不能增减。

`telescope` 读取[探测器组件（`components/device`）](../components/device.md)、[能量沉积组件（`components/deposit`）](../components/deposit.md)、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md)和[触发组件（`components/trigger`）](../components/trigger.md)，依次走完 [`field`](../stages/field.md)、[`deposit`](../stages/deposit.md)、[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md) 和 [`analysis`](../stages/analysis.md) 八个环节。全部探测平面共用同一次 [`deposit`](../stages/deposit.md) 模拟高能粒子束流依次穿过各层。每一层各自走一遍 `field`、`current`、`readout`、`digitizer`、`trigger`、`reconstruction`，其中 `reconstruction` 在每层做团簇聚类求击中位置。`analysis` 把各层的击中拼成径迹，求被测器件的残差并拟合宽度，给出残差标准差 $\sigma_{\text{Tol}}$。

## 装置与通用范式

### 通用做法与物理模型

学术界在束流测试中测量位置灵敏探测器的空间分辨时，将被测器件放置在由前后各若干层高精度像素参考探测器（如 `TAICHU3`、MIMOSA26 或 ALPIDE）组成的束流望远镜中间。高能粒子束穿过全部探测平面后，各层对过阈击中像素做连通团簇聚类（clustering）求出击中重心；用参考层上的击中位置拟合直线径迹并外推到被测器件所在平面，统计被测器件击中位置相对外推位置的残差（residual），残差分布的高斯标准差反映被测器件的空间分辨。

望远镜由前 $N_{\text{front}}$ 层参考层、中间 $N_{\text{DUT}}$ 块被测器件与后 $N_{\text{back}}$ 层参考层组成，这里固定为 3 + 2 + 3（前后各 3 层，参考层默认 `TAICHU3`，中间 2 块被测器件），参考层总数为 $N_{\text{ref}} = N_{\text{front}} + N_{\text{back}}$（参考层索引集合记为 $\mathcal{R}$），望远镜总层数为 $N = N_{\text{front}} + N_{\text{DUT}} + N_{\text{back}}$。在每层的局部坐标系中，[`reconstruction`](../stages/reconstruction.md) 按像素几何中心坐标、八邻域连通判据与算术平均重心对过阈击中像素做团簇聚类：

$$(x_{p}, y_{p}) = \bigl((i_x + 0.5)\,p_x,\; (i_y + 0.5)\,p_y\bigr), \qquad \Delta x^{2} + \Delta y^{2} \le p_x^{2} + p_y^{2} + \epsilon, \qquad (\bar{x}_{c}, \bar{y}_{c}) = \frac{1}{n_c}\sum_{m=1}^{n_c}(x_{p,m}, y_{p,m}) \tag{1}$$

各层的局部团簇重心按该层板子在 $x$-$y$ 平面内的摆放朝向变换到望远镜全局 $(x, y)$ 坐标系，第 $j$ 层参考层（$j \in \mathcal{R}$）与第 $d$ 块被测器件（$d = 1, \dots, N_{\text{DUT}}$）的击中位置分别记为 $(\bar{x}_{c,j}, \bar{y}_{c,j})$ 与 $(\bar{x}_{c,d}, \bar{y}_{c,d})$。[`analysis`](../stages/analysis.md) 选取参考层与被测器件均给出单团簇的事例，用全部 $N_{\text{ref}}$ 层参考层的灵敏层中面坐标 $z_j + s_j l_{z,j}/2$ 与击中位置 $(\bar{x}_{c,j}, \bar{y}_{c,j})$ 分别对 $x$-$z$ 和 $y$-$z$ 做最小二乘直线拟合：

$$\hat{x}(z) = k_x z + b_x, \qquad \hat{y}(z) = k_y z + b_y \tag{2}$$

将参考径迹外推到第 $d$ 块被测器件的中面 $z_d + s_d l_{z,d}/2$，计算被测器件与各参考层上的残差 $(r_{x,d}, r_{y,d})$、$(r_{x,j}, r_{y,j})$，并以 $N_{\text{ref}}$ 层参考层上的拟合残差计算参考径迹卡方 $\chi^2$：

$$\begin{aligned}
r_{x,d} &= \hat{x}\!\left(z_d + s_d\frac{l_{z,d}}{2}\right) - \bar{x}_{c,d}, & r_{y,d} &= \hat{y}\!\left(z_d + s_d\frac{l_{z,d}}{2}\right) - \bar{y}_{c,d}, \\
r_{x,j} &= \hat{x}\!\left(z_j + s_j\frac{l_{z,j}}{2}\right) - \bar{x}_{c,j}, & r_{y,j} &= \hat{y}\!\left(z_j + s_j\frac{l_{z,j}}{2}\right) - \bar{y}_{c,j}, & \chi^{2} &= \sum_{j \in \mathcal{R}}\left(\frac{r_{x,j}^{2}}{p_{x,j}^{2}/12} + \frac{r_{y,j}^{2}}{p_{y,j}^{2}/12}\right)
\end{aligned} \tag{3}$$

对第 $d$ 块被测器件在 $x$、$y$ 方向的残差分布分别做高斯拟合，得到残差标准差 $\sigma_{\text{Tol},d}$（$\mu\text{m}$）。$\sigma_{\text{Tol},d}$ 包含被测器件自身的分辨和望远镜外推的不确定度，`telescope` 给出的就是这个分布和它的宽度。

各符号的含义与单位如下：

| 符号 | 含义 | 单位 |
| --- | --- | --- |
| $N_{\text{front}}, N_{\text{back}}$ | 被测器件之前与之后的参考层数（固定各 `3`） | 无量纲 |
| $N_{\text{ref}}$ | 参考层总层数，$N_{\text{ref}} = N_{\text{front}} + N_{\text{back}}$（$N_{\text{ref}} \ge 2$）；$\mathcal{R}$ 为全部参考层的索引集合 | 无量纲 |
| $N_{\text{DUT}}$ | 望远镜中间的被测器件层数（固定 `2`）；$d = 1, \dots, N_{\text{DUT}}$ 为被测器件索引 | 无量纲 |
| $N$ | 望远镜总层数，$N = N_{\text{front}} + N_{\text{DUT}} + N_{\text{back}}$ | 无量纲 |
| $i_x, i_y$ | 像素在所属器件阵列中的列、行下标（从 `0` 起） | 无量纲 |
| $p_x, p_y$ | 像素在层局部 $x$、$y$ 方向的间距（pitch） | $\mu\text{m}$ |
| $p_{x,j}, p_{y,j}$ | 第 $j$ 层参考层按其朝向映射到望远镜全局 $x$、$y$ 方向后的像素间距 | $\mu\text{m}$ |
| $(x_p, y_p)$ | 像素几何中心在层局部坐标系中的坐标；$(x_{p,m}, y_{p,m})$ 为团簇内第 $m$ 个像素的中心坐标 | $\mu\text{m}$ |
| $\Delta x, \Delta y$ | 同一层两击中像素中心在局部 $x$、$y$ 方向的距离 | $\mu\text{m}$ |
| $\epsilon$ | 连通判据浮点容差，取 $10^{-7}$，使八邻域内四正交与四对角紧邻像素均判为连通 | $\mu\text{m}^2$ |
| $n_c$ | 单个连通团簇包含的像素数 | 个 |
| $(\bar{x}_c, \bar{y}_c)$ | 团簇在层局部坐标系中的算术平均重心坐标 | $\mu\text{m}$ |
| $(\bar{x}_{c,j}, \bar{y}_{c,j}), (\bar{x}_{c,d}, \bar{y}_{c,d})$ | 第 $j$ 层参考层、第 $d$ 块被测器件变换到望远镜全局坐标后的团簇重心坐标 | $\mu\text{m}$ |
| $z_j, z_d$ | 第 $j$ 层参考层、第 $d$ 块被测器件沿束流轴的前表面位置坐标 | $\mu\text{m}$ |
| $l_{z,j}, l_{z,d}$ | 第 $j$ 层参考层、第 $d$ 块被测器件的灵敏层厚度 | $\mu\text{m}$ |
| $s_j, s_d$ | 板子朝向符号：前表面朝源（`facing` 为 `"upstream"`）取 $+1$，朝下游（`"downstream"`）取 $-1$，使 $z + s\,l_z/2$ 总是灵敏层中面 | 无量纲 |
| $k_x, k_y$ | 由参考层拟合得到的直线径迹在 $x$-$z$、$y$-$z$ 平面的斜率 | 无量纲 |
| $b_x, b_y$ | 由参考层拟合得到的直线径迹在 $x$-$z$、$y$-$z$ 平面的截距 | $\mu\text{m}$ |
| $\hat{x}(z), \hat{y}(z)$ | 直线径迹外推到束流轴位置 $z$（$\mu\text{m}$）处的全局横坐标 | $\mu\text{m}$ |
| $r_{x,d}, r_{y,d}$ | 第 $d$ 块被测器件中面 $z_d + s_d l_{z,d}/2$ 处外推位置与实测重心的 $x$、$y$ 残差 | $\mu\text{m}$ |
| $r_{x,j}, r_{y,j}$ | 第 $j$ 层参考层（$j \in \mathcal{R}$）中面 $z_j + s_j l_{z,j}/2$ 处的径迹拟合 $x$、$y$ 残差 | $\mu\text{m}$ |
| $\chi^2$ | 按各参考层像素均匀分布方差 $p_{x,j}^2/12$、$p_{y,j}^2/12$ 归一化的参考径迹拟合卡方 | 无量纲 |
| $\sigma_{\text{Tol},d}$ | 第 $d$ 块被测器件在 $x$ 或 $y$ 方向残差分布的高斯拟合总标准差 | $\mu\text{m}$ |

束流望远镜径迹拟合与空间分辨提取的通用范式见文献 [1]（H. Jansen et al., “Performance of the EUDET-type beam telescopes”, *EPJ Tech. Instrum.* 3 (2016) 7, doi:10.1140/epjti/s40485-016-0033-2），太初（TaichuPix）CMOS 像素传感器束流测试见文献 [2]（T. Wu et al., “Beam test of a 180 nm CMOS pixel sensor for the CEPC vertex detector”, *Nucl. Instrum. Methods Phys. Res. A* 1059 (2024) 168945, doi:10.1016/j.nima.2023.168945）。

### 望远镜装置几何

望远镜由沿 $+z$ 方向依次排布的 8 层探测平面组成：前 3 层参考层、中间 2 块被测器件、后 3 层参考层。8 个槽位写在 `telescope` 实验类里，每块按对应器件文件在 Geant4 装置中建成实体；配置里能改的是层间距和每层的板子朝向，层数不能改。命令行给定的器件替换中间的两块被测器件，两块都换成它；参考层也可替换为其他器件。每个槽位只接受独立读出的像素器件：击中按式 (1) 在像素阵列上做二维团簇聚类，条形器件和带阻性层的器件不在这条流程的范围内。

参考层默认使用 `TAICHU3`（`TAICHU3.json`）：硅（`"Si"`）像素探测器，全尺寸 $l_x = 1500\ \mu\text{m}$、$l_y = 1500\ \mu\text{m}$、$l_z = 20\ \mu\text{m}$，阵列 $60 \times 60$ 像素（共 `3600` 个），像素间距 $p_x = p_y = 25.0\ \mu\text{m}$，单像素中心矩形收集区 $10.0 \times 10.0\ \mu\text{m}$，工作温度 $300.0\ \text{K}$，默认偏压 `-1.8` $\text{V}$，受主浓度 `1e12` $\text{cm}^{-3}$、施主浓度 `0` $\text{cm}^{-3}$。

示例配置用的装置是 [能量沉积组件](../components/deposit.md#库中-geant4-装置) 里的 `telescope`：真空中沿束流从源往下游排一列（写法见 [能量沉积与电离](../core/deposit.md#沿束流的一列)），源后隔 $260\ \text{mm}$ 是第一层，此后每层与前一层的背面相隔 $40\ \text{mm}$，8 个槽位都在束流轴上、前表面朝源，`rotation_z` 都为 `0`：

```python
"along_beam": [
    "source",
    {"gap": 260000}, {"slot": "ref1"},
    {"gap": 40000}, {"slot": "ref2"},
    {"gap": 40000}, {"slot": "ref3"},
    {"gap": 40000}, {"slot": "dut1"},
    {"gap": 40000}, {"slot": "dut2"},
    {"gap": 40000}, {"slot": "ref4"},
    {"gap": 40000}, {"slot": "ref5"},
    {"gap": 40000}, {"slot": "ref6"},
]
```

| 槽位 | 角色 | 默认器件 | 前面的间隔（$\text{mm}$） | `rotation_z`（度） |
| --- | --- | --- | --- | --- |
| `ref1` | 参考层 | `TAICHU3` | `260` | `0` |
| `ref2` | 参考层 | `TAICHU3` | `40` | `0` |
| `ref3` | 参考层 | `TAICHU3` | `40` | `0` |
| `dut1` | 被测器件 | 命令行给定的器件 | `40` | `0` |
| `dut2` | 被测器件 | 命令行给定的器件 | `40` | `0` |
| `ref4` | 参考层 | `TAICHU3` | `40` | `0` |
| `ref5` | 参考层 | `TAICHU3` | `40` | `0` |
| `ref6` | 参考层 | `TAICHU3` | `40` | `0` |

`telescope` 装置写的默认束流是 `beam/electron_5GeV_spread`（示例配置改用直线 MIP 源 `toy/MIP_telescope`，见[快速跑法](#快速跑法)）：$5\ \text{GeV}$ 电子从源沿 $+z$ 射出，方向在 $x$、$y$ 上各有 $\pm 1.5\ \text{mrad}$ 的均匀展宽（`par_randx = par_randy = 390 um`，加在指向第一层前表面的 $260\ \text{mm}$ 方向向量上），在最后一层处横向散开约 $\pm 0.8\ \text{mm}$，与参考层 $1.5 \times 1.5\ \text{mm}$ 的灵敏面相当。

每一层的探测器板子都垂直于束流轴 $z$ 摆放，并可在 $x$-$y$ 平面内朝四个方向之一摆放（绕 $z$ 轴旋转 $0^\circ$、$90^\circ$、$180^\circ$ 或 $270^\circ$）。按学术界束流望远镜的通用做法，这一自由度用于两类需求：

- **测量 $x$、$y$ 两个方向的空间分辨**：非方形像素探测器（$p_x \ne p_y$）只在短边方向具备高位置分辨。将板子旋转 $90^\circ$（例如把两块被测器件分别按 $0^\circ$ 与 $90^\circ$ 正交摆放，或将部分参考层旋转 $90^\circ$），即可在同一望远镜坐标系下测出 $x$、$y$ 两个方向的空间分辨，或为两个正交坐标同时提供高精度径迹约束。
- **匹配束流实验中的机械安装与出线方向**：实验现场受支架、冷却接口与读出 PCB 引线位置限制，相邻探测板常旋转 $90^\circ$、$180^\circ$ 或 $270^\circ$ 安装以错开读出芯片与线缆。指定各层板子朝向后，各层局部像素坐标即可正确变换到统一的望远镜全局 $(x, y)$ 坐标系。

### 执行步骤

`telescope` 按八环节链条依次执行：

1. **求解或复用各层共享场（[`field`](../stages/field.md)）**：为器件列表中的每一层器件定位其在目标偏压 `voltage`（$\text{V}$）与辐照注量 `irradiation_flux`（$\text{cm}^{-2}$，$1\ \text{MeV}$ 中子等效注量）下的电场、权重场与等效电路参数，未就绪时在作业开始前补算。各层器件的共享场节点各自存放在对应器件 project 下的 `field/nodes/<节点号>/` 中。
2. **全望远镜能量沉积（[`deposit`](../stages/deposit.md)）**：在 Geant4 望远镜装置中按器件列表与各层板子朝向建出前 $N_{\text{front}}$ 层参考层、中间 $N_{\text{DUT}}$ 块被测器件与后 $N_{\text{back}}$ 层参考层的实体。高能粒子束流沿 $+z$ 方向依次穿过全部 $N$ 层平面，统一记录各层内的能量沉积步并转化为初始电子-空穴对，写入 `deposit` 节点的 `deposit.h5`，按层区分归属。
3. **逐层漂移、读出、数字化与触发（[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)）**：每一层各自在对应的求解场中漂移载流子，计算各像素电极的感应电流与净电荷，经各自的器件等效电路与前端放大器链求解模拟电压波形并按由作业种子派生的 `readout` 噪声种子叠加电路热噪声。随后各层分别按数字化器的模拟带宽、采样率与量化位数（时钟相位与孔径抖动由作业种子派生的 `digitizer` 种子抽取）生成量化码数字波形写入 `digitizer` 节点，并经触发判选将被记录事例的事例号数据集 `event`（`int64`）写入 `trigger` 节点的 `trigger.h5`。
4. **团簇聚类（[`reconstruction`](../stages/reconstruction.md)）**：读取 `digitizer.h5` 中被 `trigger.h5` 记录的事例，按 `lsb_V`、`offset_V` 将量化码换回电压（$\text{V}$），采样时刻为 `t0 + k·sampling_period`；在每一层上提取像素信号特征，以 `amplitude_threshold` 找团簇种子并将找到种子的事例记为 `selected`，按式 (1) 对过阈击中像素做连通团簇聚类，求出该层在局部坐标系中的击中位置 $(\bar{x}_c, \bar{y}_c)$（$\mu\text{m}$）与团簇大小 $n_c$（个）。
5. **径迹拟合与空间分辨提取（[`analysis`](../stages/analysis.md)）**：读各作业每一层的击中位置，按各层朝向变换到望远镜全局坐标系，用全部 $N_{\text{ref}}$ 层参考层的击中位置按式 (2) 拟合直线径迹并外推到各块被测器件所在平面，按式 (3) 求残差；对每块被测器件 $x$、$y$ 方向的残差分布各做一次截断高斯拟合（[统计分析](../core/analysis.md) 的 `residual_widths`），得到残差标准差 $\sigma_{\text{Tol}}$（$\mu\text{m}$）。

### 快速跑法

`reconstruction.hits = "deposit"` 时，`telescope` 不跑 `field`、`current`、`readout`、`digitizer`、`trigger`，[`reconstruction`](../stages/reconstruction.md) 直接读 `deposit` 节点：一层上沉积了电子-空穴对的像素记为过阈击中像素，其余照第 4、5 步。配合直线 MIP 源 `toy/MIP_telescope`（不启动 Geant4，无多次散射），残差只来自像素的离散化，可以很快地扫被测器件的像素间距、层间距和朝向，看几何本身给出的分辨。

## 用到的环节和组件

### 环节

- [`field`](../stages/field.md)：分别为每一层器件求解或复用目标偏压与辐照注量下的电场、权重场与等效电路参数，存放在对应器件 project 的 `field/nodes/<节点号>/` 下。
- [`deposit`](../stages/deposit.md)：在束流望远镜装置中用 Geant4 模拟高能粒子束依次穿过前 $N_{\text{front}}$ 层参考层、中间 $N_{\text{DUT}}$ 块被测器件与后 $N_{\text{back}}$ 层参考层，统一记录全部层的能量沉积步并转化为初始电子-空穴对，写入 `deposit.h5`。
- [`current`](../stages/current.md)：在每一层各自的求解场中模拟载流子漂移、扩散与收集，计算该层各电极上的感应电流与净感应电荷。
- [`readout`](../stages/readout.md)：将每一层的电极感应电流分别送入对应器件等效电路与前端放大器链，求解输出模拟电压波形并叠加电路热噪声。
- [`digitizer`](../stages/digitizer.md)：按数字化器的模拟带宽、采样率与量化位数，将每一层的模拟输出波形分别转换为量化码数字波形。
- [`trigger`](../stages/trigger.md)：对每一层的数字波形按触发条件判选需要记录的事例，将被记录事例的事例号写入 `trigger.h5`。
- [`reconstruction`](../stages/reconstruction.md)：读取 `digitizer.h5` 中被 `trigger` 记录的事例，按 `lsb_V`、`offset_V` 将量化码换回电压（$\text{V}$），在每一层上对过阈击中像素按式 (1) 做团簇聚类求击中位置并将找到种子的事例记为 `selected`。
- [`analysis`](../stages/analysis.md)：用参考层的击中位置按式 (2) 拟合直线径迹并外推到被测器件所在平面，按式 (3) 求残差，对每块被测器件 $x$、$y$ 方向的残差分布各做一次截断高斯拟合，输出单点的 $\sigma_{\text{Tol}}$。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供望远镜参考层像素探测器（默认 `TAICHU3`，尺寸 $1500 \times 1500 \times 20\ \mu\text{m}$，间距 $25.0 \times 25.0\ \mu\text{m}$）和放在中间的被测器件定义；每个槽位都可以选用组件库或用户 project 中独立读出的像素器件。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：提供高能粒子束流组件与按器件列表排布多层探测平面的束流望远镜 Geant4 装置。
- [前端读出电路组件（`components/readout`）](../components/readout.md)：提供各层探测器使用的前端放大器与终端负载 SPICE 子电路链。
- [数字化器组件（`components/digitizer`）](../components/digitizer.md)：提供各层读出波形的模拟带宽、采样率与量化位数设置（如 `MXR608A`）。
- [触发组件（`components/trigger`）](../components/trigger.md)：提供望远镜事例记录使用的触发条件定义。

## 跑法与配置

命令行传入放在望远镜中间的被测器件名称即可运行空间分辨测试（见[命令行接口](../cli.md#命令)）；可以在 `config.json` 中修改阈值（$\text{mV}$）、击中来源等配置，或在可扫描段里把偏压（$\text{V}$）等参数写成列表展开扫描（如在 `field` 段写 `"dut1.voltage": [-100, -200]`，或在 `deposit.g4setup` 写 `"source": "toy/MIP_telescope"`、`reconstruction` 段写 `"hits": "deposit"`）：

```bash
raser telescope <器件>
```

示例配置是内置模板 `telescope` 的 `TAICHU3/config.json`，中间两块被测器件也取 `TAICHU3`，按快速跑法写好；先用 `raser new --from telescope telescope` 复制模板，再在 `telescope/TAICHU3/` 下运行 `raser telescope TAICHU3` 即可跑示例。

上述 `toy/MIP_telescope` 与 `"hits": "deposit"` 的组合是快速跑法。改层间距或朝向，在 `config.json` 的 `deposit` 段把装置写成带 `name` 的对象、给出整列 `along_beam`，8 个槽位一个不少、一个不多，例如把第二块被测器件转 $90^\circ$：

```json
"g4setup": {"name": "telescope", "along_beam": ["source", {"gap": 260000}, {"slot": "ref1"}, {"gap": 40000}, {"slot": "ref2"}, {"gap": 40000}, {"slot": "ref3"}, {"gap": 40000}, {"slot": "dut1"}, {"gap": 40000}, {"slot": "dut2", "rotation_z": 90}, {"gap": 40000}, {"slot": "ref4"}, {"gap": 40000}, {"slot": "ref5"}, {"gap": 40000}, {"slot": "ref6"}]}
```

实验文件夹 `<project>/telescope/config.json` 按环节分段记录配置（格式见[架构总纲](../architecture.md#project)）。望远镜的器件列表写在 `telescope` 实验类里，前后各 3 层默认取 `TAICHU3`，中间默认放两块被测器件，命令行给定的器件替换被测器件。器件列表、每层朝向和每层器件各自的偏压等设置分别设。

下表列出 `telescope` 与其他测试页共用的环节配置键；`deposit` 段由全部层共用，其余各段在多层望远镜中按层分别设置。“示例里的值”是 内置模板 `telescope` 的 `TAICHU3/config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”：

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.<槽位>.voltage` | 每个槽位都是 `null`（取对应器件文件里的偏压） | $\text{V}$ | 该槽位器件偏置电压，如 `field.dut1.voltage` |
| `field.<槽位>.irradiation_flux` | 每个槽位都是 `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 该槽位器件辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `deposit.g4setup.source` | `"toy/MIP_telescope"`（不写时取 `telescope` 装置写的源 `beam/electron_5GeV_spread`） | 无 | 入射粒子束流组件名称或路径 |
| `deposit.g4setup` | `{"name": "telescope", "source": "toy/MIP_telescope"}` | 无 | Geant4 束流望远镜装置组件名称或路径 |
| `deposit.events_per_job` | `1000` | 事例 | 每作业需记录的有效沉积事例数（与 `deposit.generated_per_job` 互斥） |
| `deposit.generated_per_job` | `null`（不用） | 事例 | 每作业由束流源生成的总事例数（与 `deposit.events_per_job` 互斥） |
| `deposit.generated_limit` | `10000000` | 事例 | 为录满 `events_per_job` 允许生成的最大源事例数上限 |
| `deposit.edep_min` | `null`（不设下限） | $\text{MeV}$ | 记录事例的最小沉积能量下限 |
| `deposit.edep_max` | `null`（不设上限） | $\text{MeV}$ | 记录事例的最大沉积能量上限 |
| `deposit.fano` | `true` | 无 | 电离对数转化是否开启 Fano 涨落抽样 |
| `deposit.plots` | `0` | 事例 | 每作业画 Geant4 几何与径迹图的前若干个记录事例数 |
| `current.plots` | `0` | 事例 | 每作业画载流子漂移路径与电流图的前若干个记录事例数 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `+` 连接的前端放大器与终端负载组件链 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖含 `resistive_layer` 器件的阻性层方阻 |
| `reconstruction.threshold` | `10.0` | $\text{mV}$ | 像素信号过阈与邻近像素入簇阈值 |
| `reconstruction.amplitude_threshold` | `10.0` | $\text{mV}$ | 团簇种子像素的脉冲幅度阈值；在 `trigger` 记录的事例里找到种子的记为 `selected`（事例记不记录由 `trigger` 按触发条件决定） |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例列表，每项须位于 `(0, 1)` 开区间内 |
| `reconstruction.edge` | `null`（沿用对应层 `readout` 写出的 `pulse_edge`） | 无 | 阈值作用的脉冲边沿方向，可选 `"rising"` 或 `"falling"` |
| `reconstruction.hits` | `"deposit"` | 无 | 击中像素从哪里来：`"signal"` 为 `trigger` 记录的数字波形过 `reconstruction.threshold`，`"deposit"` 为沉积了电子-空穴对的像素（快速跑法）；写 `null` 报错 |
| `analysis.plots` | `10` | 事例 | 每个扫描点跨作业依次取选中事例画径迹拟合图，最多画这么多张；须为非负整数 |


## 输出

测试结果存放在被测器件 project 下的 `<project>/telescope/`（如 `./<被测器件>/telescope/`），存放结构见[架构总纲](../architecture.md#结果)。各环节按输入指纹写入底层节点 `<project>/telescope/nodes/<环节>/<节点号>/`（内含该环节输出文件、本环节图像与 `node.json`；`deposit` 到 `reconstruction` 每个作业一个节点，`analysis` 每个扫描点一个节点），上层按扫描点在 `<project>/telescope/points/latest/<点名>/<环节>/<作业号>` 生成软链接视图（`points/latest/<点名>/field`、`points/latest/<点名>/analysis` 各是一个软链接），并在 `<project>/telescope/points.json` 记录参数表；各扫描点的单点统计汇总与分布图存放在各自的 `analysis` 节点（视图 `<project>/telescope/points/latest/<点名>/analysis/`）中，跨扫描点汇总与趋势图写在跨点的 `across` 节点 `<project>/telescope/nodes/across/<节点号>/` 里，这一代视图里的 `analysis` 链到它，最近一次完整运行的从 `<project>/telescope/analysis`（链到 `points/latest/analysis`）查看，每个环节自己的图放在该环节各自的节点输出里。

望远镜各层器件的共享场节点各自存放在对应器件 project 下的 `field/nodes/<节点号>/` 中（如 `./<被测器件>/field/nodes/<节点号>/` 与 `./TAICHU3/field/nodes/<节点号>/`）。

各环节与统计分析写出的主要内容如下：

- **上游各环节节点（[`deposit`](../stages/deposit.md) 至 [`reconstruction`](../stages/reconstruction.md)）**：`deposit` 节点的 `deposit.h5` 记录全部 $N$ 层平面的能量沉积步与电离对（坐标 $\mu\text{m}$、时间 $\text{s}$、能量 $\text{MeV}$、电离对数 对）。各层在作业节点里分别保存对应的感应电流与净收集电荷（`current.<位置>.h5`，时间 $\text{s}$、电流 $\text{A}$、电荷 $\text{C}$）、前端读出模拟电压波形（`readout.<位置>.h5`，时间 $\text{s}$、电压 $\text{V}$）、数字化量化码波形（`digitizer.<位置>.h5`，量化整型码 `code`［`int16`，无量纲］与换算属性 `lsb_V`［$\text{V}$］、`offset_V`［$\text{V}$］、`sampling_period`［$\text{s}$］、`bits`［位］，格式见 [`stages/digitizer.md`](../stages/digitizer.md)）、触发记录事例（`trigger.h5`，被记录事例的事例号数据集 `event`［`int64`］），以及逐事例团簇聚类得到的击中位置（$\mu\text{m}$）与团簇大小（个）（`reconstruction.<位置>.h5`）。信号模式下一个槽位整批没有沉积、未生成上游触发文件时，它的 `reconstruction.<位置>` 节点记 `events` 为 `0`、不写文件；若上游已写出零行触发文件，`reconstruction.<位置>` 写出零行重建表。直线径迹参数不在这里，写在 `analysis` 的 `events.h5`。
- **空间分辨统计与图像（[`analysis`](../stages/analysis.md)）**：`events.h5` 每个选中事例一行，记作业号、事例号、径迹参数 `kx`、`bx`、`ky`、`by`、`chi2` 与各层的全局击中位置、残差。总事例数 `events` 是至少一个槽位的重建表记下的事例数：上面那样没有文件的槽位按空表参加，别的槽位记下的事例照计入 `events`、因这一层没有团簇而不选中；所有槽位都没有记下事例的作业不计入，哪怕它有沉积。`result.json` 给出总事例数 `events`、选中事例数 `selected`、选中率 `selection_rate`（没有事例时为 `null`）、槽位顺序 `slots` 与角色 `roles`，以及 `residual.<槽位>.x`、`residual.<槽位>.y`：各块被测器件 $x$、$y$ 方向残差的截断高斯拟合结果，其中 `sigma` 为残差标准差 $\sigma_{\text{Tol}}$（$\mu\text{m}$）；选中事例太少时该项只记事例数与 `error`，残差全部相同时记 `degenerate`；`residual_<槽位>` 图画出残差分布与拟合曲线，没有选中事例时不画。扫了多个点时，`across` 节点里（经 `<project>/telescope/analysis/` 查看）写 `points.json`，每点每块被测器件每个方向记 `events`，拟合成的记 `sigma`、`sigma_error`、`sigma68`，没拟合成的记 `error`（退化的另记 `degenerate` 与 `sigma`）。只扫一个数值键、且至少有一个点拟合出有限的 `sigma` 与 `sigma_error` 时，再画各被测器件 $\sigma$ 随它变化的 `trend` 图，图上只画这样的点。

各环节节点的 `plots/` 里画下面这些图（规矩见[出图](../supports/figures.md)）：

| 环节 | 图名 | 画的是 | 张数 |
| --- | --- | --- | --- |
| deposit | `g4_geometry` | 望远镜的 Geant4 几何和前 `deposit.plots` 个事例的径迹 | 每个节点一张 |
| analysis | `track_job<作业号>_<事例号>` | 左：$x$-$z$；右：$y$-$z$。各层团簇重心（参考层实心、被测器件空心；竖线为一个像素节距，图例 `Pixel pitch <节距> μm`）与式 (2) 的拟合直线（`z [mm]`、`x [μm]`、`y [μm]`）；总标题 `Job <作业号>, event <事例号>: χ²/ndf = <chi2>/<自由度>`，自由度为 $2(N_{\text{ref}}-2)$ | 跨作业依次取，最多 `analysis.plots` 个选中事例 |
| analysis | `residual_<槽位>` | 左：$r_x$；右：$r_y$。被测器件残差分布（`Residual x [μm]`、`Events`）与高斯拟合曲线，标出 $\sigma_{\text{Tol}}$ | 每块被测器件一张 |

## 单层条形测角（`raser telescope joint-strip`）

`raser telescope joint-strip` 不跑链条，直接读一层条形器件相邻一到三根条的读出波形，估计径迹在条宽方向上的投影斜率 $q = \mathrm{d}x/\mathrm{d}z$（同时给出角度 $\arctan q$，单位度），除 `difference-peak`、`difference-waveform` 外还估计入口横向位置（$\mu\text{m}$）。特征与估计器是[统计分析](../core/analysis.md)的 `strip_angle/`；本命令只管数据清单、标签、标定与打分。

### 输入

波形清单是一个 JSON 文件：

~~~json
{
  "schema": "raser-joint-strip-dataset-v1",
  "kind": "strip",
  "response_id": "<64 位小写十六进制 SHA256>",
  "waveform_kind": "frontend_mV",
  "channels": ["1", "2", "3"],
  "positions_um": [[-20, 0], [0, 0], [20, 0]],
  "entrance_reference_um": 0,
  "entrance_z_um": 0,
  "events": [
    {"event_id": "run1-event1", "particle_id": "particle1", "waveforms": "events/event1.npz"}
  ]
}
~~~

- `channels` 写一到三根条，`positions_um` 是它们的 $(x, y)$（$\mu\text{m}$），$x$ 严格递增、$y$ 相同；L、C、R 依次是 `1`、`2`、`3`。
- `waveform_kind` 为 `frontend_mV` 时，每个 NPZ 对每根条给 `frontend_time_s_<条>`（$\text{s}$）与 `frontend_mV_<条>`（有符号 $\text{mV}$）；为 `current_A` 时给 `time_s_<条>` 与 `current_A_<条>`。只读清单里写的条，波形哈希也只算这些条。
- `response_id` 标识产生这批波形的器件、场、源、输运与前端设置；标定与预测要求 `response_id`、`waveform_kind`、`channels`、`positions_um`、`entrance_reference_um`、`entrance_z_um` 完全相同。入口位置相对 `entrance_reference_um`，取在 $z$ = `entrance_z_um` 的平面上。
- `particle_id` 缺省等于 `event_id`。同一粒子的不同读出、噪声或输运变体用同一个 `particle_id`。训练集、区间标定集与预测集之间有相同的事例号、波形哈希或 `particle_id` 时报错。

真值另放一个标签文件，必须恰好覆盖清单里的全部事例：

~~~json
{"events": {"run1-event1": {"slopes": [0.12], "entrance_um": [-1.0], "projected_cell_crossings": ["2"]}}}
~~~

`slopes` 与 `entrance_um` 各一个有限值；`projected_cell_crossings` 是直线径迹按节距穿过的条，只在 `evaluate` 分组时用。

### 子命令与参数

| 子命令 | 必给参数 | 可选参数 | 作用 |
| --- | --- | --- | --- |
| `features` | `--dataset`、`--output` | `--estimator`、`--feature-config` | 写出逐事例特征表 |
| `calibrate` | `--dataset`、`--labels`、`--output` | `--estimator`（默认 `template`）、`--feature-config`、`--interval-dataset`、`--interval-labels`、`--representation`（`summary` 或 `waveform`，默认 `waveform`）、`--seed`（默认 `20261120`）、`--epochs`（默认 `220`） | 训练并保存模型 `.npz` |
| `predict` | `--dataset`、`--model`、`--output` | 无 | 对清单逐事例给候选 |
| `evaluate` | `--dataset`、`--labels`、`--model`、`--output` | 无 | 同 `predict`，另对真值打分 |

`--output` 必须是不存在的文件。`predict` 与 `evaluate` 按模型里记下的类型选估计器。`--feature-config` 是一个 JSON 文件，键为 `FeatureConfig`（模板为 `JointFeatureConfig`）的字段；不给的键取默认值：模板对 `frontend_mV` 输入的噪声下限是 `noise_floor`，默认 `0.001` $\text{mV}$；对 `current_A` 输入是 `current_noise_floor_A`，默认 `1e-12` $\text{A}$。`current_A` 输入的配置里出现 `noise_floor` 时报错，提示改用 `current_noise_floor_A`。

| `--estimator` | 读出 | 估计量 |
| --- | --- | --- |
| `difference-peak` | 必须三根条 `1`、`2`、`3` | R−L 有符号极值经线性标定给斜率 |
| `difference-waveform` | 同上 | R−L 差分波形 `shape_samples` 个点经岭回归给斜率 |
| `ridge` | C、L+C、C+R 或 L+C+R | 斜率与入口位置；`--representation summary` 依次用 20 个摘要量：L、C、R 的负瓣面积占比，L、C、R 的正瓣面积占比，L、C、R 的峰值占比，`time_C_minus_L_ns`、`time_R_minus_C_ns`，L、C、R 的 20–80 % 上升时间，L、C、R 的定时有效标记，再接 `log_total_peak`、`log_minimum_timing_snr`、`active_channel_count`；`waveform` 在前 17 个之后插入 4 个组合波形矩（`odd_mean`、`odd_first_moment`、`even_mean`、`even_first_moment`）和 L、C、R 各 `shape_samples` 个波形点，末尾仍是那 3 个量 |
| `mlp` | 同 `ridge` | 输入同 `ridge`，一层 24 个 tanh 单元的网络 |
| `template` | L+C、C+R 或 L+C+R | 联合响应模板，给角度与位置候选、68 % 与 95 % 联合区和严格判定；`calibrate` 必须另给独立的 `--interval-dataset` 与 `--interval-labels` |

回归估计器只接受 `frontend_mV`。每种估计器的读出只能是表中所列的相邻视图；清单（模板的 `calibrate` 还包括区间清单）的 `channels` 是别的组合（例如只有 L、R，或差分方法少一道，或模板只有一道）时，`features` 与 `calibrate` 报错并列出该估计器允许的视图。换一种读出视图（例如由 L+C+R 改为 L+C）要另训一个模型。

### 训练与判定条件

- 脉冲与对齐：基线窗 $[-10, -1]$ ns，信号窗 $[-0.5, 5]$ ns。一道有脉冲要同时满足两条：信号窗内的峰值不低于其基线噪声（不小于噪声下限）的 5 倍；信号窗内峰值之前有一个上升沿穿过半高，即有相邻两点前一点低于峰值的一半、后一点不低于它。峰值够高而窗内没有这样的上升沿（如脉冲在信号窗起点之前已过半高）的道算没有脉冲。至少一道有脉冲的事例才可用。各道以有脉冲道中峰值最大一道的半高时刻对齐；回归每道取对齐后 $[-0.3, 2.5]$ ns 的 32 点，除以各道峰值之和；模板每道取 $[-0.5, 4.5]$ ns 的 256 点，除以各道绝对值最大值之和。回归视图里没有的道按全零波形填入它的 L、C、R 位置。
- 回归训练：输入与标签都按训练集的均值与标准差（标准差下限 $10^{-6}$）标准化，输入再截断到 $\pm 8$；`difference-peak` 例外，输入不标准化、不截断，用不加罚的最小二乘。`difference-waveform` 与 `ridge` 用罚系数 0.1 的岭回归，截距不加罚。`mlp` 是 24 个 tanh 单元的单隐层网络，Adam 学习率 0.003、批大小 64，轮数取 `--epochs`，随机种子取 `--seed`。
- 模板训练：标签必须是斜率与入口位置的笛卡尔积，两者各至少 3 个取值，沿一条斜率—位置关联曲线取点会报错；可用训练事例至少 16 个。可用重复不足 8 个的网格点被剔除并记进模型，剩下的点至少 6 个且不共线。脉冲形状只用训练事例做主成分分析，保留至多 24 个主成分。
- 区间标定：特征不可用或真值落在响应域之外的事例不计。响应域是剔除之后保留的网格点在斜率—位置平面上的 Delaunay 三角剖分覆盖的区域，即这些点的凸包；剔除了角点时，它比原网格小一块。68 %、95 % 联合区与 99 % 响应支持阈值都取分裂共形分位数，99 % 一档要求至少 99 个计入的事例，少了报错。
- 严格通过（状态 `ok`）：最优拟合距离不超过 99 % 响应支持阈值，否则为 `outside_response_support`；95 % 联合区只有一个连通块，否则为 `multiple_joint_solutions`；它的斜率区间下端与上端不碰保留点中斜率的最小值与最大值，位置区间也不碰保留点中位置的最小值与最大值（差小于 $10^{-8}$ 算碰），否则为 `support_limited_joint_region`。只比较这两轴的极值：剔除点后响应域多出的斜边不算边界，区间碰到斜边也不判为受限。
- 积分单位：`current_A` 输入为 $\text{fC}$；`frontend_mV` 输入为 $\text{mV}\cdot\text{ns}$，只是电荷的代理量，换成电荷要另做前端传递标定。
- 误差统计：角度 RMSE 为 $\sqrt{\overline{(\hat\theta - \theta)^2}}$，平均只在给出候选的事例上取，模板的 `accepted` 一栏只在严格通过的事例上取；候选比例与联合覆盖率 `joint_coverage_on_inputs` 的分母是全部输入事例。

### 输出

- `features`：JSON，逐事例的特征值、能否使用与原因。
- `calibrate`：模型 `.npz`，存数值参数、特征设置、上面那组清单约定、训练（与区间标定）事例的身份与哈希，以及所用源文件（特征、模型、打分用的 `metrics.py` 与工作流本身）的 SHA256。源文件改过后，`predict` 与 `evaluate` 拒绝这个模型，须重新标定。
- `predict`：JSON，每个输入事例一行，含状态与候选（斜率、角度、入口位置）；回归的 `strict_accepted` 为 `null`，模板另给联合区与严格判定，判定不过时仍保留候选与原因。
- `evaluate`：`predict` 的内容加 `evaluation`。回归给角度 RMSE、偏置、标准差、绝对误差 90 % 分位与入口位置 RMSE，并按 `projected_cell_crossings` 的条数分组；模板给接受数、未接受事例的各拒绝原因计数（`rejection_reasons`，不含通过的事例）、全部候选与已接受候选的角度与位置误差、各置信水平的联合覆盖率与区宽；按穿过的条分的每一组（`truth_only_evaluation_strata`，如 `projected_cells_12`）同样给出这些量。分母分三种：候选比例与 `joint_coverage_on_inputs` 除以清单里的全部事例（组内则为该组全部事例）；误差只在给出候选的事例上平均，`accepted` 一栏只在严格通过的事例上平均；区宽只在有联合区的事例上平均，`joint_coverage_with_region` 也只除以有联合区的事例数。
