# 质子成像（`apps/pimg`）

`pimg`（Proton Imaging，质子成像，在 `raser_app` 包里）是面向质子束流照相与断层成像的应用。它继承 [`chain.Chain`](../stages/README.md#跑整链的实验类)，所有槽位都是参考器件：前后各三层硅像素跟踪层（`front1`–`front3`、`rear1`–`rear3`，共用参考器件 `pCT_tracker`）夹着人头模型（装置 `head_phantom`），末端是聚苯乙烯量能器（槽位 `calorimeter`，参考器件 `pCT_calorimeter`，`direct_edep = true`）。每个跟踪层按 `reconstruction.hits` 或按层覆写的 `reconstruction.<层名>.hits` 在 `"deposit"`、`"charge"`、`"signal"` 三档中取一档出击中，最后输出质子穿过人头模型后的径迹位置、能量损失与水等效路径长度（WEPL）二维成像图。

## 装置与通用范式

学术界做单粒子跟踪质子成像（Proton Radiography / Proton CT）时，采用与束流望远镜一致的前后双臂位置灵敏跟踪探测器（front/rear trackers）加末端残余能量/射程探测器（energy/range detector），把被成像物体（如人头模型）放在前后跟踪臂之间。高能质子束（动能通常为 $150\ \text{MeV}$ 至 $250\ \text{MeV}$）穿过人头模型时，由上游跟踪层测出每个质子的入射位置 $\mathbf{r}_{\text{in}}$ 与方向，由下游跟踪层测出出射位置 $\mathbf{r}_{\text{out}}$ 与散射角，同时由残余能量探测器测出质子出射动能 $E_{\text{out}}$；对路径上的能量损失求积分即可重建出被测物体在投影平面 $(x, y)$ 上的水等效路径长度（Water Equivalent Path Length，WEPL）：

$$\Delta E = E_{\text{in}} - E_{\text{out}}, \qquad \text{WEPL}(x, y) = \int_{\text{MLP}} \rho_{s}(\mathbf{r})\,dl = \int_{E_{\text{out}}}^{E_{\text{in}}} \frac{dE}{S_{\text{water}}(E)} \tag{1}$$

其中：

- $E_{\text{in}}$、$E_{\text{out}}$：质子进入人头模型前的入射动能（束流能量减去 `front1`–`front3` 的沉积能量）与穿出后的残余动能（`rear1`–`rear3` 与 `calorimeter` 的沉积能量之和），$\text{MeV}$；$\Delta E$ 为质子穿过模型损失的能量，$\text{MeV}$；
- $dl$：沿质子路径（MLP，Most Likely Path，最可能路径）的路径微元，$\text{mm}$；
- $\rho_{s}(\mathbf{r}) = S(\mathbf{r}, E) / S_{\text{water}}(E)$：位置 $\mathbf{r}$ 处组织材料相对于液态水的相对阻止本领（Relative Stopping Power，RSP，无量纲），其中 $S(\mathbf{r}, E)$ 为该处组织材料的线阻止本领，$\text{MeV/mm}$；
- $S_{\text{water}}(E) = -(dE/dl)_{\text{water}}$：质子在液态水中的线阻止本领，$\text{MeV/mm}$；
- $\text{WEPL}(x, y)$：投影坐标 $(x, y)$（$\text{mm}$）处沿质子路径积分的水等效路径长度，$\text{mm}$，由 [`core/analysis`](../core/analysis.md#水等效路径长度) 的 `wepl` 数值积分求得。

在 RASER 的 `pimg` 中，默认装置 `head_phantom` 在真空中沿束流依次放三层前置跟踪层 `front1`–`front3`（层距 $50\ \text{mm}$）、由两层同心椭球壳构成的简化 FORBILD 人头模型 `head`（外层颅骨为密度 $1.80\ \text{g/cm}^3$ 的水，内层脑为密度 $1.05\ \text{g/cm}^3$ 的水；束流沿 $z$，半轴 $z$ 向外层 $96\ \text{mm}$、内层 $90\ \text{mm}$，束轴上理论 WEPL 为 $2 \times 6 \times 1.80 + 2 \times 90 \times 1.05 = 210.6\ \text{mm}$）、三层后置跟踪层 `rear1`–`rear3` 和末端量能器 `calorimeter`。束流为 `beam/proton_field`：$200\ \text{MeV}$ 质子，横向瞄准展宽半宽 `par_randx = 40498 um`、`par_randy = 161049 um`，按直线传播时束流包络到 `rear3` 背面仍落在跟踪层有效面内。质子照相与断层成像的物理范式与探测器系统见文献 [1]（R. P. Johnson, “Review of medical radiography and tomography with proton beams”, *Rep. Prog. Phys.* 81 (2018) 016701, doi:10.1088/1361-6633/aa8b1d）。

局限：束流包络只按直线传播选在有效面内。多次库仑散射会把靠近有效面边缘的质子散出后置层，而 `deposit.require` 要求七个槽位全部命中，这些质子被整件丢弃，成像图边缘一带每箱的质子数偏少。$x$ 向跟踪层半宽 $44.004\ \text{mm}$，在束流半宽给定的瞄准面（`front1` 前表面）上只多 $3.5\ \text{mm}$，$y$ 向多 $13.9\ \text{mm}$；束流自源点发散，到 `rear3` 背面时直线包络已贴满有效面，两向余量都不到 $1\ \mu\text{m}$，散射造成的边带丢失主要发生在下游各层。

局限：$E_{\text{out}}$ 取后三层与量能器的沉积之和，是残余动能的估计，前提是质子在量能器里停下、能量全部留下。在 $255\ \text{mm}$ 聚苯乙烯量能器与 $200\ \text{MeV}$ 质子束的一次 2000 事例实跑（2 mm 筛选保留 1974 个有效事例）中，头模外真空区 601 个保留事例的逐事例残差中位数在 $0.01\ \text{mm}$ 精度下为零（$0.00\ \text{mm}$，其中 225 例精确为零、438 例四舍五入至 $0.01\ \text{mm}$ 为零），表明前后六层硅跟踪器与量能器在这批保留事例上中位能量闭合无系统偏置。在人头模型内，纯电子 ICRU-90 Bethe 阻止本领换算出的 WEPL 相对直线解析值存在小幅残余正偏（例如脑区 1296 个 2 mm 保留事例的逐事例残差中位数为 $+0.63\ \text{mm}$；中心 $r \le 15\ \text{mm}$ 52 个保留事例实测中位数 $210.02\ \text{mm}$、解析中位数 $209.71\ \text{mm}$，两个中位数差 $+0.31\ \text{mm}$，逐事例残差中位数 $+0.45\ \text{mm}$），物理上可能源于 Geant4 `FTFP_BERT` 中的多次库仑散射路径微弯及核反应次级粒子/结合能等不可见能损。

局限：`result.json` 中的 `wepl.center_mm` 取中心单个箱 `(0, 0)`（宽 `analysis.wepl_bin`）内保留质子的中位 WEPL。全视场下（`front1` 前表面瞄准面标称束宽 $81 \times 322\ \text{mm}^2$，头模中心投影跨度约 $84.9 \times 335.7\ \text{mm}^2$）若总事例数偏少，单箱只落入极少质子：如上述 2000 质子按 $2\ \text{mm}$ 分箱时，中心箱 `(0, 0)` 仅落入 1 个质子，单事例箱内 $\sigma_{\text{MAD}} = 0$，$5\,\sigma_{\text{MAD}}$ 剔除无法识别低 $E_{\text{out}}$ 离群尾事例（该单事例得 $222.98\ \text{mm}$，解析值为 $210.59\ \text{mm}$）；同一批 1983 个有效事例按 `analysis.wepl_bin = 20.0` mm 重新分箱并在箱内重做 $5\,\sigma_{\text{MAD}}$ 筛选时，中心 20 mm 箱 28 个有效事例剔除 3 个、保留 25 个，实测中位数 $209.97\ \text{mm}$ 对解析中位数 $210.30\ \text{mm}$（两中位数差 $-0.33\ \text{mm}$，逐事例残差中位数 $-0.17\ \text{mm}$）。需要稳定的单箱中心 WEPL 时应增大总事例数或调宽 `analysis.wepl_bin`。内置模板现取 `deposit.events_per_job = 5000` 与 `analysis.wepl_bin = 5.0`，使全视场投影箱内质子数足够，头模内部的投影图保持连续可读。

## 用到的环节和组件

### 环节

- [`field`](../stages/field.md)：只在至少一层跟踪层取 `"charge"` 或 `"signal"` 档时为 `tracker` 求解或复用场节点；全部跟踪层取 `"deposit"` 档时不跑 `field`。`calorimeter` 是 `direct_edep` 槽位，不求场。
- [`deposit`](../stages/deposit.md)：用 Geant4 模拟质子束依次穿过 `front1`–`front3`、`head`、`rear1`–`rear3` 与 `calorimeter` 的能量沉积步。`pCT_tracker` 槽位按硅电离产生电子-空穴对；`calorimeter` 只记录沉积能量，对数为 `0`。
- [`current`](../stages/current.md)：只为取 `"charge"` 或 `"signal"` 档的跟踪层运行；`calorimeter` 不跑。
- [`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)：只为取 `"signal"` 档的跟踪层运行；`calorimeter` 不跑。
- [`reconstruction`](../stages/reconstruction.md)：与 [`telescope`](../bench/telescope.md) 共用二维像素聚类。`"deposit"` 档取沉积所在的像素，`"charge"` 档取像素的净收集电荷，`"signal"` 档取被 `trigger` 记录的数字化波形。默认 `reconstruction.hits = "deposit"`，`reconstruction.<层名>.hits`（`front1`–`rear3`）为 `null` 时继承它；`calorimeter` 不进重建。
- `pimg` 自己的分析（`raser_app.pimg.analysis`）：汇总一个扫描点全部作业的 `deposit.h5` 与六层 `reconstruction.<层名>.h5`。束流必须是 `kind = "beam"` 的单能单质子源（`par_type`、`par_energy` 写标量或单元素列表均可；其他 `kind`、非质子、多粒子源、放射源、非正能量与超出浮点范围的能量都拒绝）。分析选六层都恰有 `1` 个团簇的质子，用前三层团簇拟合的直线外推到人头中心的 $z$ 得 $(x, y)$（$\text{mm}$）；后三层只用于要求恰有一个团簇和画残差，不参与位置估计，也没有用双臂的最可能路径（MLP）。由各层与量能器的沉积求 $E_{\text{in}}$、$E_{\text{out}}$ 与 WEPL。不满足 $10\ \text{MeV} \le E_{\text{in}} \le 250\ \text{MeV}$ 且 $10\ \text{MeV} \le E_{\text{out}} \le E_{\text{in}} + 10^{-9}\ \text{MeV}$ 的质子没有 WEPL（$10$ 与 $250\ \text{MeV}$ 是 `wepl` 的积分范围），计入 `result.json` 的 `wepl.invalid`，不进任何箱，同一作业的其他质子照常计算。其余质子按 `analysis.wepl_bin` 分进二维网格箱，每箱在 $E_{\text{out}}$ 中位数的 $5\,\sigma_{\text{MAD}}$ 以外的质子被剔除，箱的颜色取保留质子的中位数；网格单元超过 `20000000` 个时报错，要求加大 `analysis.wepl_bin`。一个作业没有记录任何事例时，它不贡献质子；全部作业都没有事例时，成像图为空，`wepl.center_mm` 为 `null`。二维投影图的总标题分别为 `Proton CT: Water-Equivalent Path Length (WEPL)` 与 `Proton CT: Energy Loss in Head Phantom`，颅骨内外轮廓的黑色弧线图例为 `Skull boundary`；单质子径迹图以 `Front tracker`、`Rear tracker` 和 `Incoming track (front fit)` 标注前置层、后置层与拟合直线，团簇上的竖线为一个像素节距（图例 `Pixel pitch 228 μm`）。头模的浅灰半透明竖带逐事例画：前三层拟合直线穿过头模外表面（由布局几何读出：椭球取最外层，圆筒取外半径，长方体取边长）时，竖带只覆盖直线位于外表面以内的 `z` 区间，图例 `Head phantom on this track`，总标题 `pimg event <事例号>: incoming track crosses the head phantom`；直线不穿过头模时不画竖带，总标题 `pimg event <事例号>: incoming track passes outside the head phantom`。二维投影图的长边占一个图幅的长边（$6$ 英寸），色标紧贴图。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：`pCT_tracker.json`（$386 \times 1535$ 像素、间距 $228\ \mu\text{m}$、厚 $400\ \mu\text{m}$ 的硅跟踪层，有效面 $88.008 \times 349.980\ \text{mm}^2$）与 `pCT_calorimeter.json`（聚苯乙烯量能器，`"direct_edep": true`）。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：质子束 `beam/proton_field.json` 与人头模型装置 `head_phantom.py`。
- [前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md)、[触发组件（`components/trigger`）](../components/trigger.md)：只在跟踪层取 `"signal"` 档时读取。

## 跑法与配置

`pimg` 的槽位都是参考器件，命令行不传器件名，配置顶层不写 `"device"`（命令行用法见[命令行接口](../cli.md#命令)）：

```bash
raser pimg
```

实验配置写在 `./pimg/config.json` 中，按环节分段，内置模板 `pimg` 的 `config.json` 里八段都写全。作业开始前检查两件事：`deposit.require` 必须要求七个槽位全部命中（`"all"` 或等价的 `AND` 表达式，如 `"front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 AND calorimeter"`；`"any"` 和允许缺槽位的表达式都拒绝），束流必须是单能单质子源。局限：内置 `pCT_tracker.json` 还没有场求解网格，跟踪层现在只能取 `"deposit"` 档。

下面摘 内置模板 `pimg` 的 `config.json` 中与本页最相关的键：

```json
{
  "workflow": "pimg",
  "deposit": {
    "g4setup": {
      "name": "head_phantom",
      "source": "beam/proton_field"
    },
    "events_per_job": 5000,
    "require": "front1 AND front2 AND front3 AND rear1 AND rear2 AND rear3 AND calorimeter"
  },
  "reconstruction": {
    "hits": "deposit",
    "front1.hits": null,
    "rear3.hits": null
  },
  "analysis": {
    "wepl_bin": 5.0,
    "plots": 10
  }
}
```

使用者能设的主要配置键如下表。“示例里的值”是 内置模板 `pimg` 的 `config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”：

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.tracker.voltage`, `field.tracker.irradiation_flux` | `null`, `null` | $\text{V}$, $\text{neq/cm}^2$ | 跟踪层偏压与辐照注量，只在有跟踪层取 `"charge"` 或 `"signal"` 档时读取 |
| `deposit.g4setup` | `{"name": "head_phantom", "source": "beam/proton_field"}` | 无 | 人头模型装置与质子束 |
| `deposit.events_per_job` | `5000` | 事例 | 每个作业生成的质子数；模板取 `5000`，使 `5 mm` 箱内有足够的质子数 |
| `deposit.require` | 七个槽位的 `AND` | 无 | 事例记录条件，必须要求七个槽位全部命中 |
| `deposit.<槽位>.edep_min`, `deposit.<槽位>.edep_max` | 不写（沿用全局值） | $\text{MeV}$ | 各槽位（`front1`–`rear3`、`calorimeter`）的沉积能量窗，显式写 `null` 取消对应一侧限制 |
| `reconstruction.hits` | `"deposit"` | 无 | 六层跟踪层的默认击中档：`"deposit"`、`"charge"` 或 `"signal"` |
| `reconstruction.<层名>.hits` | `null` | 无 | 单个跟踪层（`front1`–`rear3`）的击中档，`null` 继承 `reconstruction.hits` |
| `reconstruction.charge_threshold_fC`, `reconstruction.seed_charge_threshold_fC` | `null`, `null` | $\text{fC}$ | `"charge"` 档像素入簇阈值与种子阈值，有层取 `"charge"` 时必填 |
| `reconstruction.threshold`, `reconstruction.amplitude_threshold` | `10.0`, `10.0` | $\text{mV}$ | `"signal"` 档波形过阈阈值与种子幅度阈值 |
| `analysis.wepl_bin` | `5.0` | $\text{mm}$ | WEPL 与能量损失二维图的箱宽，须为正有限数；模板取 `5.0`，与 `events_per_job = 5000` 配合使头模内部投影连续可读 |
| `analysis.plots` | `10` | 张 | 单质子径迹图 `track_job<作业号>_<event>` 的张数，按作业顺序在全部作业中累计，非负整数 |

## 输出

结果存放在 `./pimg/` 下（存放结构见[架构总纲](../architecture.md#结果)）：各环节节点按输入指纹存放在 `./pimg/nodes/<环节>/<节点号>/`（各带一份 `node.json`；`deposit` 到 `reconstruction` 每个作业一个节点，`analysis` 每个扫描点一个节点），按扫描点命名的软链接视图位于 `./pimg/points/latest/<点名>/<环节>/<作业号>`（`points/latest/<点名>/analysis` 是一个软链接），参数表为 `./pimg/points.json`。分析节点由扫描点的作业和 `analysis` 段的两个设置共同命名，换箱宽或张数是另一个节点。`pimg` 不写跨扫描点的汇总，没有 `across` 节点和 `./pimg/analysis`；这次运行的每个点都有了分析节点，`points/latest` 就改指这一代。

输出的数据文件与图像如下表：

| 文件名 | 写出环节 | 内容 | 单位 |
| --- | --- | --- | --- |
| `deposit.h5` | [`deposit`](../stages/deposit.md) | 七个槽位的能量沉积步与电离对数（`calorimeter` 的对数为 `0`） | 坐标 $\mu\text{m}$，时间 $\text{s}$，能量 $\text{MeV}$ |
| `reconstruction.<层名>.h5` | [`reconstruction`](../stages/reconstruction.md) | 六层跟踪层各自的二维像素团簇事例表（`event`、`selected`、`clusters`、`cluster_x`、`cluster_y` 等） | 坐标 $\mu\text{m}$ |
| `events.h5` | `pimg` 分析 | 扫描点的全部选中质子：`job`、`event`、`x_mm`、`y_mm`、`e_in`、`e_out`、`delta_e`、`wepl_mm`（无 WEPL 时为 `NaN`）、`kept` | 坐标与 WEPL $\text{mm}$，能量 $\text{MeV}$ |
| `result.json` | `pimg` 分析 | `wepl.center_mm`（中心箱 `(0, 0)` 的中位 WEPL，箱里没有保留的质子时为 `null`）、`wepl.invalid`（没有 WEPL 的质子数）、`wepl.protons_per_bin`（各箱保留质子数的 `min` 与 `median`） | $\text{mm}$，个 |
| `plots/wepl.{png,pdf}`, `plots/energy_loss.{png,pdf}`, `plots/residual_energy.{png,pdf}`, `plots/track_job<作业号>_<event>.{png,pdf}` | `pimg` 分析 | WEPL 与能量损失二维图（带标题，叠颅骨内外轮廓并标 `Skull boundary` 图例）、$E_{\text{out}}$ 的保留与剔除直方图、单质子径迹图（`Front tracker`、`Rear tracker`、`Incoming track (front fit)`、`Pixel pitch 228 μm` 图例，入射直线位于头模内的 `z` 区间浅灰竖带 `Head phantom on this track`，总标题写明入射直线是否穿过头模） | $\text{mm}$，$\text{MeV}$，$\mu\text{m}$ |
