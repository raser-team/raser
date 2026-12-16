# AlGaN/GaN 高电子迁移率晶体管（`apps/hemt`）

`raser hemt` 求解二维 AlGaN/GaN 晶体管的直流转移特性。应用只有场一个环节：从 `config.json` 读器件、漏偏压和栅压扫描，在每个栅压记录漏流，并保存扫描终点的电势、电子浓度和界面过剩电子面密度估算。

## 装置与通用范式

示例器件的横截面宽 5 µm。AlGaN 势垒层厚 20 nm，GaN 缓冲层厚 1980 nm，Al 摩尔分数为 0.24。栅极覆盖顶面横向 2 至 3 µm，源极和漏极分别覆盖 GaN 缓冲层的整条左、右侧壁，从异质界面延伸至缓冲层底部（深度 20 至 2000 nm）。网格在每侧外各留一列 `air` 单元，使整条侧壁都成为可定义欧姆接触的区域边界。空气不参与输运求解。器件文件保留两层区域、电极和异质界面在 `mesh.2D_mesh` 中的坐标，单位为 cm。二维漏极电流按垂直于横截面的单位宽度归一化，求解器以 A/cm 记录电流，转移特性使用 mA/mm。

`drift_diffusion_v1` 求解 Ga 面赝晶异质结中的电子漂移扩散，要求电势和电子准费米势连续。输运使用 DEVSIM 的三维费米统计近似。极化面电荷以 GaN 侧的归一化半高斯体电荷表示，缺省宽度为 5 nm。结果适用于检查输运模型的数值行为。模型省略空穴输运、量子限域、自热、栅极漏电、碰撞电离和辐照陷阱。电子连续性方程的体产生项为 $q$ 乘以该区域的 [`G_const`](../core/field.md)，缺省为零。

### 材料公式

`core/model/hemt_material_params.py` 根据 Al 摩尔分数 $x$、晶面、应变和文献参数集计算 300 K 的各区域材料参数，供场求解写入 DEVSIM。GaN 对应 $x=0$。示例器件使用 `ambacher_1999` 参数集。该参数集对晶格、弹性、压电和自发极化常数做组分插值，使用 1 eV 弯曲参数计算带隙，取带隙差的 70% 作为导带偏移，并取 Ni 栅势垒高度 $0.84+1.3x$ eV。GaN 相对介电常数为 9.5，AlGaN 为 $9.5-0.5x$。Lee 参数集使用其表 1 的介电常数、极化和能带参数，`eps_GaN`、`eps_AlGaN` 为 $10$ 与 $10-1.5x$。$N_c$ 按电子有效质量 $0.22m_0$ 计算，只有 Lee 能带参数集让 AlGaN 的有效质量随组分变为 $(0.22+0.11x)m_0$；价带有效态密度 $N_v$ 固定为 $4.6\times 10^{19}\ \mathrm{cm^{-3}}$。Ibbetson 能带参数集使用其 $x=0.34$ 样品的近似导带偏移和带隙，只用于 $|x-0.34|\le 0.002$。肖特基势垒在各参数集下都取 $0.84+1.3x$ eV。 [Ambacher 等，1999](https://doi.org/10.1063/1.369664)，[Ambacher 等，2000](https://doi.org/10.1063/1.371866)，[K. S. Lee 等，2002，表 1](https://doi.org/10.4218/etrij.02.0102.0402)，[J. P. Ibbetson 等，2000](https://doi.org/10.1063/1.126940)。

两个区域的电子迁移率是器件文件 `hemt_physics.transport_v1` 里的两个常数，求解期间不随场和掺杂变化。示例器件 GaN 取 1000、AlGaN 取 300 cm²/(V·s)，是 H.-T. Kwak 等人表 2 的低场迁移率（Appl. Sci. 8, 974 (2018)，doi:10.3390/app8060974）。

## 用到的环节和组件

### 环节

- 应用只调度[场求解](../stages/field.md)的共享切片。`raser hemt` 的四个扫描电压是它独有的场设置，进入场节点的指纹和场的点视图名（写法见[输出](#输出)），换一组扫描得到另一个节点；场只求到偏压处的电势和 IV，不求权重场。
- 求解先建立无极化平衡，将栅极接触电势从 0 V 逐步调至肖特基基线，然后逐步施加界面极化和漏极偏压。正式扫描前，外加栅压从 0 V 逐步调至扫描起点，之后按递增栅压求解。关断区的沟道电子浓度很低，电子准费米势受到的约束较弱。电势和电子准费米势的牛顿迭代都使用 `log_damp` 限制大步长，降低电子浓度计算溢出的风险。阻尼不改变输运方程。
- GaN 和 AlGaN 可以同时设置非零 `G_const`。求解器只计算电子输运，势垒区的产生项没有配对的空穴项。势垒区电子浓度很低时，产生项可能使电子准费米势的牛顿步过大。
- 如果某一步达到迭代上限 `maximum_iterations` 时仍未收敛，求解器会停止扫描并抛出 `RuntimeError`，其中注明失败的步骤。
- `hemt_plots.py` 生成图像和面密度估算。扫描写完后发布场节点，`node.json` 记录网格轴 `axes`、器件读取项 `read` 和 `solved.potential`。

### 场求解里的 HEMT 分支

`hemt_physics.transport_model` 为 `"drift_diffusion_v1"` 的器件由 `solver_section` 转交 `hemt_solver_2d_transport_v1.run_hemt_transport`，其余器件仍由 DEVSIM 的通用路径求解，它们收到实验独有的场设置时抛出 `ValueError`。

1. **核对扫描**：转交前 `hemt_sweep.sweep_settings` 核对 `raser hemt` 给的四个扫描电压，缺一项时抛出 `ValueError`，指向 `raser hemt` 的 `config.json`。所以 `raser field AlGaN_GaN_HEMT_TRANSPORT_V1` 和以本器件跑的链式实验都在读器件时报错并指向 `raser hemt`。
2. **读进节点号的键**：`hemt_physics` 的 `transport_v1`、`al_mole_fraction`、`ga_face`、`pseudomorphic_barrier`、`polarization_parameter_set`、`band_parameter_set`、`polarization_spread_nm`；`mesh.2D_mesh`、`mesh.plugin`、`mesh.gmsh_mesh`；`doping` 及其 `by_region`、`Donors`、`Acceptors`、`Donors_ir`、`Acceptors_ir`；`area_factor`、按 `AlGaN` 和 `GaN` 分别解析的 `G_const`、`parameter` 的存在性；温度与维数。其中 `transport_v1`、`mesh.2D_mesh`、`doping` 与 `doping.by_region` 按整块 JSON 哈希计入。另记下器件的 `mobility_model`、`bandgap_narrowing`（GaN 器件两者都是 `null`）和 `material_values`，即按[材料公式](#材料公式)给 `AlGaN`、`GaN` 两种材料各算出的、求解原样写入 DEVSIM 的全部区域量的哈希：器件文件不变而模型给出的任一区域量变了，场节点也过期。这条分支没有权重场，节点号只按求电场建一次器件读到的内容算。
3. **掺杂**：只建在 `AlGaN_barrier`、`GaN_buffer` 两个区域上，各取 `doping.by_region.<区域>` 的值，那里没写的取 `doping` 里的同名键，都没写取 `"0"`；有 `Acceptors_ir`、`Donors_ir` 时同样先取区域里的、再取 `doping` 里的，以 `+` 相接。顶层 `doping` 只允许 `Acceptors`、`Donors`、`Acceptors_ir`、`Donors_ir`、`by_region`，`by_region` 只允许区域名 `AlGaN_barrier`、`GaN_buffer`，每个区域条目只允许上述四个掺杂键；写了别的键或拼错区域名时，在器件加载（`device_json` 与 `Detector`）即抛出 `ValueError` 并写出文件名、段路径和错键（网格缺这两个区域时求解亦抛出 `ValueError`）；`doping`、`by_region` 或 `by_region.<区域>` 不是映射，或掺杂值是 `null`、布尔值，抛出 `TypeError`；非零的 `Acceptors_ir`、`Donors_ir`（顶层或区域级）抛出 `NotImplementedError`，只有数值零放行。
4. **异质界面**：2D 网格另加器件 `mesh.2D_mesh` 中的 `interface`，没有界面时抛出 `ValueError`。
5. **材料量**：`create_parameter` 把 `material_values` 里该区域材料的各量原样写入两个区域，其中有按上节公式算出的 $N_c$、禁带、介电常数、导带偏移 `EcOffset_eV`、极化面电荷 `SigmaPol_C_cm2` 与肖特基势垒 `SchottkyPhiBn_eV`。`al_mole_fraction` 与 `temperature` 须为数值，布尔值和数字字符串抛出 `TypeError`；缺键抛出 `KeyError`，开关不是布尔值抛出 `TypeError`；温度不是 300 K、$x$ 不在 $[0, 1]$、参数集名字不认得、两个区域的材料不是 `AlGaN`、`GaN` 时抛出 `ValueError`。材料参数模块本身支持 `ga_face` 为 `false`，但 `drift_diffusion_v1` 只支持 Ga 面赝晶势垒：`ga_face` 或 `pseudomorphic_barrier` 取 `false` 时抛出 `NotImplementedError`。器件文件写了 `parameter` 时抛出 `NotImplementedError`。
6. **只读建过的**：求解结束时把求解读到的内容与 `build` 结束时的比一遍，多读任何一项抛出 `RuntimeError`。这条分支只做直流转移扫描，求解器收到 `-cv` 或 `-wf` 时抛出 `NotImplementedError`；`raser field <实验目录>` 入口拒绝这些开关，并提示在该实验目录运行 `raser hemt`。

### 组件

| 组件名 | 材料及供验证的结构 |
| --- | --- |
| `AlGaN_GaN_HEMT_TRANSPORT_V1` | GaN `planar`。带 AlGaN 势垒、GaN 缓冲层、源栅漏和异质界面的二维输运算例。库里只有它取材料 `"GaN"`。 |

| 器件键 | 缺省 | 单位 | 含义 |
| --- | --- | --- | --- |
| `doping.by_region.<region>` | 无 | cm⁻³ | 区域级掺杂，`<region>` 取 `AlGaN_barrier` 或 `GaN_buffer`；可写 `Acceptors`、`Donors`、`Acceptors_ir`、`Donors_ir`，覆盖顶层同名值 |
| `hemt_physics.transport_model` | 无 | — | `"drift_diffusion_v1"`（必填） |
| `hemt_physics.al_mole_fraction` | 无（必填） | 无 | Al 组分 $x$，取 $[0, 1]$ |
| `hemt_physics.pseudomorphic_barrier` | 无（必填） | 无 | 势垒是否赝晶，取布尔；只支持 `true` |
| `hemt_physics.ga_face` | 无（必填） | 无 | 是否 Ga 面，取布尔；只支持 `true` |
| `hemt_physics.polarization_parameter_set` | 无（必填） | 无 | `"ambacher_1999"` 或 `"lee_2002"` |
| `hemt_physics.band_parameter_set` | 无（必填） | 无 | `"ambacher_1999"`、`"lee_2002"` 或 `"ibbetson_2000_x034"`（仅 $|x-0.34|\le 0.002$） |
| `hemt_physics.polarization_spread_nm` | `5.0` | nm | 界面极化电荷在 GaN 侧的高斯展宽 |
| `hemt_physics.transport_v1` | 见含义栏 | cm²/(V·s)、次 | 电子迁移率 `mu_n_gan_cm2_Vs`（`1000`）、`mu_n_algan_cm2_Vs`（`300`）；渐变步数 `drain_ramp_steps`（`5`）、`gate_ramp_steps`（`20`）、`polarization_ramp_steps`（`20`）；收敛容差 `absolute_error`（`1e-12`）、`relative_error`（`1e-7`）；迭代上限 `maximum_iterations`（`100`） |

## 运行与配置

`raser hemt` 用命令所在目录下的 `./hemt/`；它不存在时，命令先把内置模板 `hemt` 复制成 `./hemt/`。命令也可直接在已有 `hemt` 配置的工程目录中运行。建议在独立目录（如 `work/`）下运行：

```bash
mkdir -p work && cd work
raser hemt
raser status hemt
```

在 `./hemt/config.json` 修改扫描电压。修改材料参数或掺杂时，可将[内置器件 JSON](../../../src/raser/components/device/AlGaN_GaN_HEMT_TRANSPORT_V1.json) 复制到 `./my-hemt/device.json`，将其 `det_name` 和应用配置的 `device` 都改为 `"my-hemt"`，然后编辑该器件文件。选用的器件须由 HEMT 分支求解。

`config.json` 包含八个环节段。示例的 `field` 段包含设置，其余七段为 `{}`。四个扫描电压均为必填的有限数字，单位为 V。栅压序列取 `gate_start + i·gate_step`（i = 0, 1, 2, …）中低于 `gate_stop` 且距它大于步长 10⁻⁶ 的各点，最后总加上 `gate_stop` 本身；距终点不超过步长 10⁻⁶ 的点算作终点、不重复取，所以序列严格递增、不出 `[gate_start, gate_stop]`，起点距终点也不超过这个容差时序列只有终点一点。距 0 V 不超过步长 10⁻⁶ 的点取 0 V。是否含 0 V 按最终序列判断：序列须含 0 V，最多 10001 点。例如 `gate_start = -0.5`、`gate_stop = 1e-7`、`gate_step = 0.5` 时 0 V 这一点距终点不超过步长 10⁻⁶，算作终点，序列为 `[-0.5, 1e-7]`，因不含 0 V 而报错。

| 配置键 | 示例值 | 单位 | 含义 |
| --- | ---: | --- | --- |
| `field.mode` | `"full"` | — | 运行二维直流求解 |
| `field.voltage` | `null` | V | 取器件偏压，示例器件为 0 V。非零值会使求解报错 |
| `field.irradiation_flux` | `null` | cm⁻² | 取器件辐照注量。此求解使用零注量，可填 `0` |
| `field.drain_bias` | `0.05` | V | 漏极相对源极的偏压，范围 0 至 0.2 V |
| `field.gate_start` | `-7.0` | V | 栅压扫描起点，小于或等于 0 V。示例从夹断区开始扫描，以便识别漏极电流跨过 1 mA/mm 的栅压。 |
| `field.gate_stop` | `1.0` | V | 栅压扫描终点，大于或等于 0 V |
| `field.gate_step` | `0.25` | V | 栅压扫描步长，须为正值 |

## 输出

应用的点在未扫描时是 `points/latest/default/field`，扫描时是各点的 `points/latest/<点名>/field`，指向 `./AlGaN_GaN_HEMT_TRANSPORT_V1/field/nodes/<节点号>/`。器件的场点视图名按键名字母序写出 `drain_bias`、`gate_start`、`gate_step`、`gate_stop` 和 `voltage` 的值，数值经 `nodes.number_text` 保留完整有效数字（见[实验、扫描点与种子](../lifecycle/experiments.md#分段配置与参数扫描)）：只要两场扫描的任一电压取值不同，就在 `field/points/<视图名>` 下各自拥有独立的视图软链接与 `field/points.json` 记录，互不覆盖。数值文件和图片直接保存在场节点目录。

阈值电压采用 1 mA/mm 定电流法，在相邻栅压点间线性插值。电流未达到该阈值或整段高于阈值时，摘要记录 `null`。跨导由漏极电流对栅压的差分得到，内部点用两侧相邻点，端点用单侧相邻点。相对电流平衡误差用源、漏电流幅值之差的绝对值除以较大幅值，两者均小于 10⁻¹⁸ A/cm 时记为 0。

2DEG 面密度为经典过剩电子积分。从异质界面向 GaN 积分 60 nm，每列以界面下至少 480 nm 处网格电子浓度的中位数作为背景。被积量为 $\max(n-n_{\mathrm{bulk}},0)$。全部列均无足够深度时，面密度 CSV 只含表头，面密度图只在有估算值时生成。

| 文件 | 内容 |
| --- | --- |
| `HEMT_TRANSPORT_IdVg.csv` | 扫描电压 `Vg_V`、`Vds_V`（V），源漏有符号电流 `Is_signed_A_per_cm`、`Id_signed_A_per_cm`（A/cm），漏极电流幅值 `Id_mA_per_mm`（mA/mm），相对平衡误差 `source_drain_current_mismatch_relative` |
| `HEMT_TRANSPORT_final_profile.csv` | 末态的区域 `region`、位置 `x_um`（µm）、深度 `y_nm`（nm）、`potential_V` 与 `electron_quasi_fermi_V`（V）、`electrons_cm3`（cm⁻³）、`polarization_C_cm3`（C/cm³） |
| `HEMT_TRANSPORT_final.devsim` | 末态 DEVSIM 器件状态 |
| `HEMT_TRANSPORT_summary.json` | 包含 `status`、`gate_sweep_V`、`drain_bias_V`、`number_of_gate_points`、`mobility_GaN_cm2_Vs`、`mobility_AlGaN_cm2_Vs`、`polarization_sigma_C_cm2`、`threshold_constant_current_1mA_per_mm_V`、`peak_gm_mS_per_mm` 和 `maximum_source_drain_current_mismatch_relative` |
| `HEMT_TRANSPORT_2DEG_sheet_density.csv` | `x_um`（µm）、背景 `background_cm3`（cm⁻³）和过剩电子面密度 `sheet_density_cm-2`（cm⁻²） |
| `HEMT_TRANSPORT_IdVg.png/.pdf` | 转移特性，V 和 mA/mm |
| `HEMT_TRANSPORT_electron_density_2D.png/.pdf` | 程序从末态 CSV 读取各网格节点的电子浓度，在 AlGaN 和 GaN 内分别连续着色。两侧共用对数色标（cm⁻³），界面处各自保留原值。横坐标为横向位置（µm），纵坐标为深度（nm），正面朝上。负浓度会触发 `ValueError`。零值按下溢处理，使用最小正浓度的颜色，原始数据保持不变。浓度全为零时不生成此图。 |
| `HEMT_TRANSPORT_2DEG_profile.png/.pdf` / `HEMT_TRANSPORT_2DEG_interface_zoom.png/.pdf` | 最接近横向中点的网格列的 GaN 深度剖面及界面以下 100 nm 放大图，nm 和 cm⁻³ |
| `HEMT_TRANSPORT_2DEG_sheet_density.png/.pdf` | 各横向网格列的末态过剩电子面密度估算，µm 和 cm⁻² |
| `<器件名>.dat` | Tecplot 网格，坐标单位 cm |
| `node.json` | 节点号、指纹、设置（含四个扫描电压）、器件读取记录和 `solved.potential` |
