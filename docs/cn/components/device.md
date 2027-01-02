# 探测器组件（`components/device`）

器件组件文件（`components/device/<器件名>.json` 或项目文件夹下的 `device.json`）由 [`core/device`](../core/device.md) 的 `device_file` 与 `Detector` 定位并读入内存，定义探测器的三维尺寸、半导体材料、读出电极排布、掺杂分布、偏置电压、工作温度、辐照缺陷、雪崩倍增模型及器件等效电路参数，交给 [`field`](../stages/field.md)（[`core/field`](../core/field.md)）、[`deposit`](../stages/deposit.md)（[`core/deposit`](../core/deposit.md)）、[`current`](../stages/current.md)（[`core/current`](../core/current.md)）和 [`readout`](../stages/readout.md)（[`core/readout`](../core/readout.md)）四个环节使用。按 [架构总纲](../architecture.md#组件)，规划设计是将几何与网格分离、网格归属 [`field`](../stages/field.md)（现行代码中，器件若配置了自建求解网格，仍写在器件 JSON 的单一 `mesh` 段并由 [`field`](../stages/field.md) 按需读取，拆出尚待实现）。

```mermaid
flowchart LR
    FILE["器件文件 (.json)"] --> DET["Detector 器件对象 (core/device)"]
    DET -- "doping, bias, temperature, area_factor, default_dimension / field_dimension, read_out_contact, defect, material, mobility_model, enable_gain, avalanche_model" --> FLD["field"]
    DET -- "l_x, l_y, l_z, material, metal_layers" --> DEP["deposit"]
    DET -- "read_out_contact, electrodes, defect, enable_trapping, trapping_model, enable_gain, avalanche_model, mobility_model, material, temperature" --> CUR["current"]
    DET -- "capacitance_pF, undepleted_resistance_ohm, undepleted_capacitance_pF, bias, read_out_contact" --> RDO["readout"]
    FLD -- "电场、权重势、俘获率、导电标志" --> CUR
    FLD -- "结电容、条间互容、未耗尽层电阻和电容" --> RDO
```

查找组件时，project 文件夹里自己的组件优先，找不到再到组件库按名字找。

## 组件文件原文

下面是库里的 `components/device/HPK-Si-PiN.json` 核心配置摘录（本例源文件还包含单一 `mesh` 段，即 `mesh.1D_mesh`，此处略去；规划设计是将网格拆出器件文件、只留各层厚度、材料与电极面等固有几何，由 [`field`](../stages/field.md) 段的设置在多套网格间指定，但现行代码尚未实现）。

```json
{
    "det_name" : "HPK-Si-PiN",
    "det_model" : "planar",
    "material" : "Si",

    "l_x" : 1300,
    "l_y" : 1300,
    "l_z" : 50,

    "doping":{
        "Acceptors" : "5e12*(step((50e-4)-x)-step(1e-4-x)) + 1.0e18*(step((151e-4)-x)-step((50e-4)-x))",
        "Donors" : "1.0e19*step(1e-4-x)"
    },

    "bias" : {
        "electrode" : "top",
        "voltage" : 200.0
    },

    "temperature" : 300.0,
    "field_dimension" : 1,

    "area_factor" : 0.0169,
    "default_dimension" : 1,
    "read_out_contact" : [{"x_span":0, "y_span":0, "name":"top"}]
}
```

库中的 `HPK-Si-PiN`、`HPK-Si-LGAD` 和 `NJU-PiN` 省略 `capacitance_pF`。读出优先使用该偏压下的权重场电容。没有权重场时，平行板估算与场求解共用材料表中的相对介电常数（Si 为 11.9，SiC 为 9.76）。两个 HPK 器件的估算值均为 3.56133 pF，NJU 为 21.60422 pF。用户显式指定的电容仍优先。

## 键的含义

下表列出器件 JSON 文件的通用键；配置了自建求解网格的器件另在单一 `mesh` 段定义网格（详见 [`core/field`](../core/field.md#网格)；规划将网格拆出器件文件、由 `field` 段设置在多套网格间指定，尚未实现）。读入器件 JSON 时（`device_json` 与 `Detector` 两个入口），顶层与各固定结构嵌套段（含 `bias`、`doping`（`by_region` 及其区域名仅对 HEMT `drift_diffusion_v1` 放行）、`defect` 及 `defect.levels[]` 条目、`field` 及按默认 `SOLVER` 树逐层校验的 `field.solver`、`mesh` 及 `1D_mesh`/`2D_mesh`/`gmsh_mesh`/`tcad_mesh` 及其网格条目、`parameter`、`read_out_contact` 条目、`resistive_layer` 及 `coupling`、`hemt_physics` 及 `transport_v1`、`metal_layers` 及 `front`/`back` 条目、`trapping_model` 整棵子树）只接受代码读取的键。出现未知键时加载即抛 `ValueError` 并写出文件名、段路径与错键（`metal_layers` 的必填键与几何约束在构造 `Detector` 时校验，`trapping_model` 的取值与开关约束在电流阶段 `Trapping.from_device` 校验，说明键的处理见[器件文件加载规则](../core/device.md#器件文件查找与读取)）。

### 几何、材料与电极

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `det_name` | JSON 文件名词干（`path.stem`） | 无 | 探测器名称，同时赋给 `Detector` 的 `det_name`、`device` 属性；网格里的区域不以它命名，见 [`core/field`](../core/field.md) 的建网格一步 |
| `det_model` | 无（必填） | 无 | 探测器结构模型标识，库中取 `"planar"`、`"lgad"`、`"ilgad_planar"`、`"strip"`、`"lgadstrip"`、`"pixel"`、`"lgad_pixel"`、`"lgadpixel"`、`"3D_column_series"`、`"pad"` 之一；转小写后含 `"3d"` 时不做平行板结电容估算 |
| `material` | 无（必填） | 无 | 半导体材料名，取 `"Si"`、`"SiC"`、`"Diamond"`（传入 [`core/model`](../core/model.md) 的 `Material` 及 [`core/deposit`](../core/deposit.md)）或 `"GaN"`（见 [`apps/hemt`](../apps/hemt.md#组件)）；`direct_edep: true` 的器件写 Geant4 材料名（如 `"G4_POLYSTYRENE"`） |
| `direct_edep` | 省略（常规器件） | 无 | 只允许写 `true`（写其他值抛 `ValueError`）；为 `true` 时器件直接记录 Geant4 沉积能量（电离对数为 `0`），电极布局须为 `"pad"`，可省略 `bias` 与 `default_dimension`（即使写出也忽略，`voltage`、`dimension` 均为 `None`），并被 `field`、`current`、`readout` 拒绝 |
| `l_x`, `l_y`, `l_z` | 无（必填） | `um` | 探测器沿 $x$、$y$、$z$ 方向的全尺寸，$z$ 为厚度方向 |
| `metal_layers` | 无（可选） | `um` | 敏感体两面的矩形金属层。每条记录给出 `name`、`material`、`size: [lx, ly, lz]` 和 `offset: [ox, oy]`，偏移相对于本面的中心。 |
| `cross_section` | 无（可选） | `um`、`cm^-3` | 条形器件一个节距的横截面：体区、注入区与正面各层，见[条形器件的横截面](#条形器件的横截面) |
| `electrodes` | `"pad"` | 无 | 读出电极排布方式，取 `"pad"`、`"strip"` 或 `"pixel"`，由 `LAYOUT_KEYS` 校验专属键 |
| `read_ele_num` | `"pad"` 为 `1`，`"pixel"` 为 `x_ele_num * y_ele_num` | 个 | 读出电极总数，`"strip"` 布局必填 |
| `x_ele_num`, `y_ele_num` | `"pad"` 为 `1, 1`，`"strip"` 为 `read_ele_num, 1` | 个 | $x$、$y$ 方向的读出电极数，`"pixel"` 布局必填 |
| `p_x` | `"pad"` 取 `l_x` | `um` | $x$ 方向读出电极间距，`"strip"` 或 `"pixel"` 布局必填 |
| `p_y` | `"pad"`、`"strip"` 取 `l_y` | `um` | $y$ 方向读出电极间距，`"pixel"` 布局必填 |
| `e_width_x`, `e_width_y` | 无（`collect_by_diffusion` 必填） | `um` | 无场像素纯扩散收集模式下每个像素中心矩形收集区的 $x$、$y$ 尺寸 |
| `read_out_contact` | 无（必填） | `x_span`、`y_span` 为个 | 读出接触电极字典列表，每项含 `"name"` 及单电极重复排布时的可选邻近扩展单元数 `"x_span"`（默认 `0`）、`"y_span"`（默认 `0`） |
| `comment` | 无（可选） | 无 | 器件说明文本 |

#### 条形器件的横截面

`cross_section` 用 µm 和 cm⁻³ 写出条形器件垂直于条的一个节距里有什么。横向位置从条的中心量起，周期为 `p_x`。下例的层厚只用来说明写法：

```json
"p_x": 75.5, "l_z": 305,
"cross_section": {
  "bulk": {"type": "p", "concentration_cm3": 3.2e12},
  "implants": [
    {"name": "strip",  "type": "n", "concentration_cm3": 1e19, "width_um": 16, "depth_um": 1, "electrode": "top"},
    {"name": "p_stop", "type": "p", "concentration_cm3": 4e16, "width_um": 6, "centre_um": 37.75, "depth_um": 1},
    {"name": "back", "side": "back", "type": "p", "concentration_cm3": 1e15, "depth_um": 1, "electrode": "bot"}
  ],
  "front_layers": [
    {"name": "oxide",       "material": "SiO2", "thickness_um": 1},
    {"name": "metal",       "material": "Al",   "thickness_um": 1, "width_um": 22, "electrode": "top"},
    {"name": "passivation", "material": "SiO2", "thickness_um": 1}
  ]
}
```

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `bulk` | 无（必填） | 无 | 体区：`type`（`"n"` 或 `"p"`）与 `concentration_cm3`（cm⁻³） |
| `implants[]` | 无（必填） | 无 | 每个矩形注入区需提供 `name`、`type`、`concentration_cm3` 和 `depth_um`。`side` 默认为 `"front"`，背面使用 `"back"`。指定 `electrode` 时，接触窗须在一个节距内。 |
| `front_layers[]` | `[]` | 无 | 从硅面向外依次列出各层。每层需提供 `name`、`material`（`"SiO2"`、`"air"` 或 `"Al"`）和 `thickness_um`。 |
| `width_um` | 铺满整个面 | `um` | 横向宽度，小于 `p_x` |
| `centre_um` | `0` | `um` | 区间中点相对条中心的偏移量。指定 `centre_um` 时须提供 `width_um`。若区间跨过节距边界，超出的部分从另一侧延续。 |
| `electrode` | 无 | 无 | 金属层必须提供 `width_um` 和 `electrode`。后者必须与正面注入区的 `electrode` 同名，名称不能为空。介质层不填写 `electrode`。 |

一层只覆盖部分宽度时，旁边填的是外侧下一个铺满的层的材料，外侧没有铺满的层时是空气。上例的铝条两侧因此是钝化层的 `SiO2`。

同一电极只要有一层金属直接接触硅面，程序就将该电极的金属与注入条视为同一个导体，采用直流读出。如果该电极的所有金属层都与硅面隔着介质（如上例），注入条负责收集电荷，金属负责读出信号。这种结构要求 `read_out_contact` 只列一个重复排列的电极，`read_ele_num` 大于 1，且器件没有 `resistive_layer`。器件还需提供 `bias_resistance_ohm`。程序优先使用器件文件中的 `coupling_capacitance_pF`，省略时使用场求解得到的耦合电容。电路见 [`core/field`](../core/field.md#器件电路参数)。

读入器件文件时由它生成 `doping` 与 `mesh.2D_mesh`；文件里另写了这两项且与生成的不同时，抛出 `ValueError`。`cross_section` 用于 `electrodes` 为 `"strip"` 的硅器件；它与 `metal_layers.front` 只能写其一，与 `metal_layers.back` 可以同时写。权重场在各层与外面的空气里也求解（见 [`core/field`](../core/field.md#分区域求解)），Geant4 按同一份剖面建各层和每一根金属条（见 [`core/deposit`](../core/deposit.md)）。

### 偏压、掺杂、缺陷与倍增

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `bias` | 无（常规器件必填） | `voltage` 为 `V` | 偏置对象，含施加偏压的电极名 `"electrode"` 和偏置电压 `"voltage"`；`direct_edep: true` 时可省略（写出时忽略） |
| `temperature` | 无（必填） | `K` | 探测器工作温度 $T$ |
| `doping` | 无（场求解与纯扩散收集必填） | `cm^-3` | 掺杂对象，场求解读取以网格坐标（`cm`）为变量的 `"Acceptors"`、`"Donors"` 公式及可选辐照附加项 `"Acceptors_ir"`、`"Donors_ir"`，可用 `"define"` 给公式里的量取名（见[掺杂公式](#掺杂公式)）；纯扩散收集读取数值型 `"Donors"`、`"Acceptors"` |
| `defect` | 省略时无缺陷，注量为 `0` | `irradiation_flux` 为 `neq/cm^2` | `irradiation_model` 选择内置表 `Perugia`、`Schwandt`、`CommonDefect` 或自定义模式 `custom` |
| `bandgap_narrowing` | `null`（使用 `"Schwandt"` 且未显式写出时自动取 `"Slotboom"`） | 无 | 硅禁带变窄模型名称，可选 `null` 或 `"Slotboom"`（仅 `"Si"` 支持且需 $T \ge 250\ \text{K}$）；`"Schwandt"` 下显式写非 `"Slotboom"`（含显式 `null`）、非 `"Si"` 写 `"Slotboom"` 或 $T < 250\ \text{K}$ 时抛出 `ValueError` |
| `enable_trapping` | 缺省时按 `irradiation_model` 是否非 `None` | 无 | 为真时载流子按场里的俘获率被俘获，写了就与 `irradiation_model` 无关 |
| `enable_lifetime_decay` | `False` | 无 | 为真时载流子按 `electron_lifetime`、`hole_lifetime` 作有限寿命衰减 |
| `electron_lifetime`, `hole_lifetime` | 无（`enable_lifetime_decay` 为真时必填） | `s` | 电子、空穴的寿命，大于 `0` |
| `trapping_model` | 缺省时确定性模式、俘获率倍率 `1`、无空间涨落 | 见 [current.md](../core/current.md#器件文件读取的键) | 俘获模型块，含 `mode`（`"deterministic"`、`"stochastic"`，随机模式仅计单向俘获与有限寿命损失，不提供沿原未俘获轨迹的释放）、`trapping_rate_scale`（`electron`、`hole`）与 `spatial_variation`；各键含义、缺省与待拟合的数值见 [current.md](../core/current.md#俘获) |
| `mobility_model` | 材料缺省模型（`"Si"`: `"Selberherr"`；`"SiC"`: `"Das"`；`"Diamond"`: `"Pernegger"`） | 无 | 迁移率模型名称，`"Si"` 另可取 `"Reggiani"`；场求解与 current 用同一个模型，名字不认识时抛出 `ValueError` |
| `avalanche_model` | 材料缺省模型（`"Si"`: `"vanOverstraeten"`；`"SiC"`: `"Hatakeyama"`；`"Diamond"`: 无） | 无 | 碰撞电离倍增模型名称，`"Si"` 取 `"vanOverstraeten"`、`"Okuto"`，`"SiC"` 取 `"Hatakeyama"`、`"Thornber"`；场求解与 current 用同一个模型，名字不认识时抛出 `ValueError` |
| `enable_gain` | `False` | 无 | 是否启用载流子雪崩倍增；为 `true` 而材料没有雪崩模型（`"Diamond"`）时抛出 `ValueError` |
| `gain_pair_threshold` | `0.05` | 对 | 多维场 `"local_path"` 倍增模式下触发发射新增益团簇的最小累积对数（负值截断为 `0.0`） |
| `gain_max_carriers` | `50000` | 团簇 | 多维场 `"local_path"` 倍增模式下单事例允许生成的最大增益团簇数；$\le 0$ 时不设上限 |
| `local_gain_emit_slices` | `1` | 团簇 | 多维场 `"local_path"` 倍增模式下每次发射沿子段等分生成的子团簇数（至少为 `1`） |
| `G_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | 正值表示均匀体载流子产生率，与 TCAD 的 `ConstantCarrierGeneration` 同号。内部使用 `U_const = -G_const`。数值或 DEVSIM 节点表达式字符串适用于所有半导体区域。按材料设置时使用字典，例如 `{"GaN": 1e12, "AlGaN": 0}`。省略该键或某种材料时，该材料取 `0`。材料键使用 `Si`、`SiC`、`Diamond`、`GaN` 或 `AlGaN`。加载器拒绝旧键 `U_const`，迁移时将数值取反，表达式整体取反。 |
| `srh_lifetime` | 硅的两种寿命各 `0.001` | s | 硅器件可指定 `{"tau_n":0.002,"tau_p":0.001}`，分别表示电子和空穴的 SRH 寿命。任一项可省略。每项须为有限正数，同一载流子不能再通过 `parameter` 指定。扫描方法见[场求解](../stages/field.md)。 |
| `parameter` | 无（可选） | 依参数而定 | `{"name": <str>, "value": <float>}` 覆盖一个已有的区域参数。对于 4H-SiC，还可以使用 `taun` 或 `taup` 将对应载流子的局部寿命替换为固定秒数 |

### 掺杂公式

`Donors`、`Acceptors`、`Donors_ir`、`Acceptors_ir` 各是一个公式，由网格坐标算出浓度（`cm^-3`）。公式长时，在 `doping.define` 里给其中的距离、半径和区域各取一个名字，公式里只写名字。下面摘自 `3d_column_series`，只列出受主一项用到的键：离读出柱中心 `doped_radius_um` 以内掺受主，其余地方为 0。

```json
"column_radius_um": 3,
"column_diffusion_um": 0.5,
"readout_column_x_um": 25,
"readout_column_y_um": 25,

"doping": {
    "define": {
        "tolerance_um": 1e-4,
        "x_um": "1e4*x",
        "y_um": "1e4*y",
        "from_readout_um": "((x_um - readout_column_x_um)^2 + (y_um - readout_column_y_um)^2)^0.5",
        "doped_radius_um": "column_radius_um + column_diffusion_um"
    },
    "Acceptors": "ifelse(from_readout_um <= doped_radius_um + tolerance_um, 1e19, 0)"
}
```

`tolerance_um` 让恰好落在边界上的节点不因浮点舍入被算到界外；这样写的器件，边界都外扩 0.0001 µm。

**能写什么。** 四个公式和 `define` 的值里都可以写：

- 坐标 `x`、`y`、`z`，单位 `cm`。它们与 `l_x`、`l_y`、`l_z` 不是同字母对应，写错不会报错：

  | 坐标 | 一般器件 | `mesh.plugin` 为真的二维横截面（如上例） |
  | --- | --- | --- |
  | `x` | 深度，对应 `l_z` | 横向，对应 `l_x` |
  | `y` | 横向，对应 `l_x` | 横向，对应 `l_y` |
  | `z` | 横向，对应 `l_y`（仅三维） | 不用 |

- `define` 里的名字，书写顺序不限。名字由字母、数字和下划线组成，首字符不能是数字，也不能与 `x`、`y`、`z` 或器件文件的顶层键相同。名字的值是公式或数。
- 器件文件顶层值为数的键，按文件里的单位取值。`l_x`、`l_y`、`l_z` 和以 `_um` 结尾的键都是 `µm`，所以坐标要写成 `1e4*x` 再与它们比较。
- 运算 `+ - * / ^`，比较 `< <= > >= ==`，逻辑 `&&`、`||`、`!`，函数 `ifelse(条件, 真, 假)`、`step(a)`（`a >= 0` 时为 1，否则为 0）、`min(a, b)`、`max(a, b)`、`pow(a, b)`、`exp`、`log`（自然对数）、`abs`、`erf`、`erfc`。

DEVSIM 的两处写法要留意：没有 `sqrt`，开方写 `^0.5`；开头的负号先于乘方，`exp(-a^2)` 会算成 `exp((-a)^2)`，要写 `exp(-(a^2))`。两项相减的 `b - a^2` 不受影响。

**扫描尺寸。** 公式引用了的键，扫描时掺杂跟着变。例如在 `config.json` 里写

```json
"field": {"device": {"column_radius_um": [3, 4]}}
```

两个点各按自己的柱半径生成网格和掺杂。`define` 里的数也能这样扫，写在 `field.device.doping.define` 下。项目 `components/device/` 里自备的网格不会重新生成，改尺寸后须重写它，否则网格与掺杂对不上。

**报错。**

- 名字不合上面的规则、几个名字循环引用，或值既不是公式也不是数：读入器件时抛出 `ValueError`。
- 拼错的名字读入时查不出，到求解或画图时才报错，并写出这个名字。求解前可以先用 `raser device --draw <器件>` 画出掺杂看一眼。
- [HEMT](../apps/hemt.md#场求解里的-hemt-分支) 的 `by_region` 掺杂和[外缘截面](#cnm-run-9088-s1m-2-外缘截面)的 `profiles_cm3` 不能用 `define`，写了按未知键报错。

### 自定义缺陷能级

在 `defect` 中设置 `"irradiation_model": "custom"` 并提供非空数组 `levels`。Si、SiC 和 Diamond 都可以使用自定义能级。程序不提供默认能级。内置表只接受 `irradiation_model` 和 `irradiation_flux`，两项都必填。`Perugia` 和 `Schwandt` 仅适用于硅；`CommonDefect` 按区域材料查表，目前仅有碳化硅表，缺表时求解器抛出 `ValueError`。

自定义模式下，`irradiation_flux` 默认为 `0`，`density_scale` 是正数，默认为 `1`。每个能级的浓度等于 `density_scale × (density_cm3 + g_int_cm1 × irradiation_flux)`。注量、浓度、引入率和截面均须为非负有限数。`levels` 的每一项都是对象，只有最后两项可以省略。

| 键 | 含义 |
| --- | --- |
| `name` | 唯一的非空名称，只用英文字母、数字和下划线 |
| `kind` | 施主 `donor` 或受主 `acceptor` |
| `band_edge` | 参考带边，导带 `Ec` 或价带 `Ev` |
| `energy_from_band_ev` | 从 `Ec` 向下或从 `Ev` 向上的距离（eV），须大于零且小于每个节点的有效禁带宽度 |
| `density_cm3` | 零注量时的本底浓度（cm⁻³） |
| `sigma_n_cm2`、`sigma_p_cm2` | 电子、空穴俘获截面（cm²），至少一项大于零 |
| `g_int_cm1` | 缺陷引入率（cm⁻¹），默认为 `0` |
| `reference` | 字符串，记录参数出处 |

加载器件时，旧顶层键 `irradiation`、缺陷块或能级里的未知键以及无效参数都会触发 `ValueError`。求解时还会检查禁带变窄后的能级位置。

### 器件电路

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `capacitance_pF` | 无（可选） | `pF` | 单个读出电极的结电容；未给定时依次取场求解结果或平行板公式估算值 |
| `depletion_depth` | 取 `l_z` | `um` | 平行板结电容估算使用的耗尽层深度（须大于 `0`） |
| `bias_resistance_ohm` | `None` | `Ohm` | 单个读出电极到信号地的偏置电阻；不为 `null` 时不能与 `resistive_layer` 同写 |
| `coupling_capacitance_pF` | `None` | `pF` | 单个读出电极到放大器输入端的交流耦合电容，给出时须同时提供 `bias_resistance_ohm`；金属压在介质上的 `cross_section` 已给出耦合电容，写了这个键时取这个键；不为 `null` 时不能与 `resistive_layer` 同写 |
| `metal_resistance_ohm_per_cm` | `None` | `Ohm/cm` | 金属条单位长度的电阻，省略时忽略金属电阻。非条形器件或带有 `resistive_layer` 的器件提供非 `null` 值时，构建电路会抛出 `ValueError`。 |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | `None` | `Ohm`, `pF` | 偏压未耗尽体区的等效并联电阻与电容；未给定时由一维 `field` 按运行时偏压从场解算出，两个键须同时给出或同时省略 |
| `resistive_layer` | 无（可选） | `sheet_resistance` 为 `Ohm`，`implanted` 为 `cm^-2`，`thickness` 为 `um`，`anneal` 为 `°C` | 阻性电荷共享层定义对象，含方阻 `"sheet_resistance"`（或铝注入参数 `"implanted"`、`"thickness"`、`"anneal"`）、RC 格点跨度（`"strips"` 或 `"pads"`）、层所在的网格接触名 `"contact"` 及可选接地接触 `"grounded"`、介电耦合层 `"coupling"`（含 `"thickness"` [`um`] 与无量纲 `"permittivity"`） |

### 物理模型与求解维度

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `default_dimension` | 无（未给 `field_dimension` 的常规器件必填） | 无 | 默认场求解维度，取 `1`、`2` 或 `3`；`direct_edep: true` 时可省略（写出时忽略） |
| `field_dimension` | 取 `default_dimension` | 无 | 覆盖 `default_dimension` 的场求解维度 |
| `area_factor` | `1.0` | 1D 为 `cm^2`，2D 为 `cm`，3D 无量纲 | 将一维或二维求解的比电流、比电容与未耗尽层比阻抗换算为整块器件总值的面积或长度因子 |
| `frequency` | `field.solver.ac.frequency`（`1000.0`） | `Hz` | 覆盖场求解中小信号交流电容的频率 |
| `field.solver` | `SOLVER`（见 [`../core/field.md`](../core/field.md)） | 电压 `V`、频率 `Hz`、次数为次 | 深度合并覆盖 DEVSIM 默认求解器参数 `SOLVER` |
| `hemt_physics` | 无（可选） | — | 见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支) |

物理模型按名字注册，器件文件按名字选用；每种材料有缺省选用的模型（见 [`core/model`](../core/model.md)）。其余与器件物理和等效电路相关的参数（真空介电常数、导电区判定阈值、权重场导电边介电常数放大倍数、铝注入碳化硅阻性层拟合参数）均写死在代码里，器件文件中没有对应的键：

| 常数名或固定项 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `EPSILON_0_F_PER_M` / `VACUUM_PERMITTIVITY_F_M` | `8.8541878128e-12` | `F/m` | `src/raser/core/device/build_device.py:20`、`src/raser/core/field/circuit_parameters.py:17`，平行板结电容与阻性层介电耦合电容计算使用的真空介电常数 |
| `ELEMENTARY_CHARGE` / `ELEMENTARY_CHARGE_C` | `1.602176634e-19` | `C` | `src/raser/core/field/conductive.py:9`、`src/raser/core/field/implanted_aluminium.py:15`，电导率与阻性层方阻换算使用的元电荷 |
| `RESISTIVITY` | `10.0` | `Ohm cm` | `src/raser/core/field/conductive.py:10`，判定网格节点为高导电区的电阻率上限 |
| `UNDEPLETED` | `0.5` | 无量纲 | `src/raser/core/field/conductive.py:11`，判定有净掺杂节点尚未耗尽的载流子浓度与净掺杂浓度之比下限 |
| `CONDUCTOR_PERMITTIVITY` | `1e10` | 无量纲 | `src/raser/core/field/weighting.py:15`，求解权重场时两个导电节点之间边的介电常数放大倍数 |
| `BOLTZMANN_EV_K` | `8.617333262e-5` | `eV/K` | `src/raser/core/field/implanted_aluminium.py:16`，铝注入碳化硅激活率 Arrhenius 拟合使用的玻尔兹曼常数 |
| `IMPLANTED_CM3`, `THICKNESS_CM`, `MEASURED_K`, `ZERO_CELSIUS_K` | `1e20`, `300e-7`, `300.0`, `273.15` | `cm^-3`, `cm`, `K`, `K` | `src/raser/core/field/implanted_aluminium.py:19-30`，铝注入 4H-SiC 阻性层方阻实验标定基准参数 |

## 读进程序以后怎么用

### 定位文件与构造 `Detector`（`core/device/build_device.py`）

1. **解析文件路径（`device_file`）**：
   - 若输入路径是已存在的文件夹，返回该文件夹下的 `device.json`；
   - 若 `is_path_input` 判输入为路径（判据见[公共基础设施（`supports`）](../supports/README.md)），直接返回该路径；
   - 若 `./<device_name>/device.json` 存在，返回该项目自定义的器件文件；
   - 否则调用 `component_file_path("device", str(device_name))` 在组件搜索路径下返回 `device/<device_name>.json`。
2. **校验布局与生成派生属性（`Detector.__init__`）**：
   - 将 JSON 字典深拷贝为 `device_dict`，把所有顶层键写入 `Detector` 同名属性。若 JSON 含 `"direct_edep"`，要求其严格为 `true` 且 `electrodes == "pad"`，否则抛 `ValueError`；`direct_edep: true` 器件忽略 `bias`、`field_dimension` 与 `default_dimension`，直接设 `voltage = None`、`dimension = None`；常规器件提取 `voltage = float(device_dict["bias"]["voltage"])`（单位 `V`），`dimension` 在有 `field_dimension` 时取它、否则取 `default_dimension`（后者缺失时抛 `KeyError`）。
   - 校验 `electrodes` 必须属于 `("pad", "strip", "pixel")`，且 `device_dict` 必须完整包含 `LAYOUT_KEYS[electrodes]` 中的键、不得包含其他布局的专属键，否则抛出 `ValueError`。
   - 读取可选键 `mobility_model`；`"Si"`、`"SiC"`、`"Diamond"` 在构造时经 `Material` 校验并归一化为具体模型名（不写时为材料缺省模型，名字不认识时抛出 `ValueError`），其他材料保留原值；雪崩标志 `has_avalanche = bool(enable_gain)`；`has_avalanche` 为真时 `avalanche_model` 取 `Material(material, avalanche_model=...)` 的模型（不写时为材料缺省），材料没有雪崩模型时抛出 `ValueError`。

### `field` 环节（`stages/field`、`core/field`）

1. **读取追踪与掺杂求值（`reading.py`、`create_mesh.py`）**：`solver_section.main` 用 `Reading(Detector(...))` 包装器件对象，自动记录求解期间访问的器件属性与 JSON 键并写入场节点 `<器件 project>/field/nodes/<节点号>/node.json` 的 `"read"` 字段。`DevsimMesh.setDoping` 在网格节点上对 `doping` 里的 `Acceptors`、`Donors`（以及可选的辐照附加项 `Acceptors_ir`、`Donors_ir`）求值，计算净掺杂浓度：
   $$N_{\text{net}}(x) = N_D(x) - N_A(x) \tag{1}$$
   其中：
   - $N_{\text{net}}(x)$：网格节点处的净掺杂浓度，$\text{cm}^{-3}$；
   - $N_D(x)$、$N_A(x)$：节点处的施主与受主浓度（含可选 `_ir` 项），$\text{cm}^{-3}$；
   - $x$：沿深度方向的 DEVSIM 一维网格坐标，$\text{cm}$，对应 `deposit` 和 `current` 中的 $z$ 坐标（单位 `um`）；表达式中 `step(a)` 在 $a > 0$ 时取 $1$、$a < 0$ 时取 $0$，两个 `step` 相减表示一段掺杂区间。
2. **求解电势、电场、权重势与俘获率（`create_parameter.py`、`solver_section.py`、`loop_section.py`）**：`bias` 和 `temperature` 定出接触边界条件与半导体参数（热电压、禁带宽度、本征载流子浓度），在 `dimension` 维网格上求出电势和电场，并按 `read_out_contact` 求出各读出电极的权重势；给定 `defect` 时同时求出缺陷空间电荷与电子、空穴俘获率。`area_factor` 将一维（乘以面积 $l_x l_y$，单位 `cm^2`）或二维（乘以垂直于求解平面的长度，单位 `cm`）网格求出的比电流、比电容换算为整块器件的 IV、CV 值。
3. **未耗尽体区阻抗提取（`conductive.py`、`save_milestone.py`）**：一维 DEVSIM 求解在偏压未耗尽整块器件时，将满足 $|N_{\text{net}}| > 0$、$n + p > 0.5|N_{\text{net}}|$ 且电阻率 $\rho = [e(\mu_n n + \mu_p p)]^{-1} \ge 10.0\ \Omega\cdot\text{cm}$ 的相邻节点区间积分为未耗尽层厚度 $w_{\text{undep}}$（`cm`）、比电阻 $r_{\text{undep}} = \sum \bar{\rho}\,\Delta x$（`Ohm cm^2`）和比电容 $c_{\text{undep}} = 10^{12}\varepsilon / w_{\text{undep}}$（`pF/cm^2`），其中 $e$ 为元电荷（C），$\mu_n$、$\mu_p$ 为电子、空穴迁移率（$\text{cm}^2/(\text{V}\cdot\text{s})$），$n$、$p$ 为电子、空穴浓度（$\text{cm}^{-3}$），$\varepsilon$ 为材料介电常数（F/cm），存入 `<V>V.undepleted.json`，并在读出环节通过 `area_factor` 换算为整块器件的未耗尽层电阻和电容。

![HPK-Si-PiN 掺杂沿深度分布](../../images/field/doping-HPK-Si-PiN.png)

`HPK-Si-PiN` 沿深度分布的三段掺杂：表面 `0–1 um` 为 `Donors` 的 $1.0\times 10^{19}\ \text{cm}^{-3}$ $n^+$ 层，`1–50 um` 为 `Acceptors` 的 $5\times 10^{12}\ \text{cm}^{-3}$ 灵敏体区，`50–150 um`（图示范围）为 $1.0\times 10^{18}\ \text{cm}^{-3}$ $p^+$ 衬底（`l_z = 50` `um` 为灵敏层厚度，`field` 网格延伸到衬底底部 `150 um` 处的背电极；器件文件的掺杂表达式写到 `151 um`，网格之外的部分不进图）。

图由 `raser field HPK-Si-PiN` 画出，是场节点里的 `plots/doping.png`。

`Virtual-HEPHY-SiC-AC-LGAD` 的二维场使用 $20\ \mu\text{m}$ 的横向网格间距，与 RC 格点节距相同。掺杂沿深度变化，顶面和底面的直流接触覆盖器件全宽。独立求解用 `raser field Virtual-HEPHY-SiC-AC-LGAD`，读取示例中的 `field/config.json`，偏压取器件文件中的默认值。

### `deposit` 环节（`stages/deposit`、`core/deposit`）

`GeneralDetectorConstruction`（`detector_construction.py`）读取 `l_x`、`l_y`、`l_z`（单位 `um`）和 `material`（支持 `"Si"`、`"SiC"`、`"Diamond"`），在 Geant4 世界中心构建名为 `"Device"` 的长方体实体，占据 $x \in [-l_x/2, l_x/2]$、$y \in [-l_y/2, l_y/2]$、$z \in [0, l_z]$，原点位于顶面中心（细节见 [`deposit.md`](deposit.md)）。直线最小电离径迹（`mip_deposits`）、激光注入（`LaserInjection`）与电离对转化（`ionized_pairs`）同样读取这四个键，确定器件空间边界、材料平均电离能、Fano 因子与带间吸收系数表。

`metal_layers.front` 从敏感面 `z=0` 向负方向堆叠，`back` 从 `z=l_z` 向正方向堆叠。两面列表均可省略，第一层与敏感体贴合。每层尺寸必须为有限正数，偏移必须有限，矩形投影必须处于器件面内，名称在两面之间也必须唯一。Geant4 用 `槽位:层名` 命名体积，材料取 NIST 或装置中定义的材料。金属参与粒子输运和重叠检查，只有敏感体记录沉积并计算电离产对。器件场仍从 `mesh` 与接触配置求解。加载后的 `metal_layers` 非空时，GDML 装置会拒绝该器件。

### `current` 环节（`stages/current`、`core/current`）

1. **通道命名与权重势平移（`cal_current.py`）**：`electrode_names(read_out_contact, read_ele_num)` 在 `len(read_out_contact) == read_ele_num` 时直接取各项 `"name"`，在 `len(read_out_contact) == 1` 时生成 `"<name>1"` 至 `"<name><read_ele_num>"`。配合 `electrodes`（`"pad"`、`"strip"` 或 `"pixel"`）及 `x_ele_num`、`y_ele_num`、`p_x`、`p_y`（`um`）定出居中电极阵列范围。`read_out_contact` 列出全部电极时，每个通道用各自的权重势计算 Shockley-Ramo 感应电荷；只列 1 个电极并重复排布时，`electrodes_near` 按载流子轨迹起点所在电极编号 $(i_x, i_y)$，把第 `0` 号权重势平移到 $i \in [\max(i_x - s_x, 0),\, \min(i_x + s_x, N_x - 1)]$、$j \in [\max(i_y - s_y, 0),\, \min(i_y + s_y, N_y - 1)]$ 的近邻电极（其中 $s_x$ 取场对象 `cells_either_side` 或 `x_span`，$s_y$ 取 `y_span`）。
2. **漂移、俘获与雪崩倍增（`drift.py`、`cal_current.py`、`diffusion.py`）**：单步漂移按 `material` 和 `mobility_model` 选择迁移率模型，并使用 `temperature`（`K`）计算迁移率和热扩散步长标准差。`surviving` 沿漂移路径积分场中的电子或空穴俘获率，按指数衰减扣除被俘获的载流子；`enable_trapping`（缺省为 `irradiation_model is not None`）为真时计入俘获，`enable_lifetime_decay` 为真时另计有限寿命衰减，`trapping_model.mode` 为 `"stochastic"` 时改为逐个载流子单向随机俘获与有限寿命湮灭（不提供沿原未俘获轨迹的释放）。当 `has_avalanche` 为真时，`CalCurrentGain` 在原生载流子漂移后计算倍增载流子并叠回总电流：一维场（`len(my_f.axes) == 1`）走 `"planar_integral"` 沿深度积分碰撞电离系数，在载流子首次穿过峰值场强区间中心深度时发射倍增对；多维场走 `"local_path"` 沿轨迹按网格单元切段，用各单元的精确电场积分碰撞电离系数，待发射对数达到 `gain_pair_threshold` 时按 `local_gain_emit_slices` 切分发射新增益团簇（总数超过 `gain_max_carriers` 时抛出 `ValueError`）。无场像素纯扩散收集 `collect_by_diffusion` 则读取 `e_width_x`、`e_width_y`（`um`）与数值型 `doping.Donors`、`doping.Acceptors`（`cm^-3`）。

### `readout` 环节（`stages/readout`、`core/field`、`core/readout`）

1. **单电极结电容优先级（`circuit_parameters.junction_capacitance`、`build_device.Detector.capacitance`）**：
   - 若器件文件给定 `capacitance_pF`，直接取 `float(capacitance_pF) * 1e-12`（单位 `F`，来源记为 `"device file"`，该值固定不随偏压变化；若需结电容随偏压变化，应省略该键）；
   - 否则若 `field` 在当前偏压下存了权重场的电容（`Capacitance_<voltage>V.json` 的 `total`，条形行为互容总和），取这个场电容（单位 `F`，来源记为 `"field"`）；
   - 否则当 `det_model`（小写）不含 `"3d"` 时，由 `Detector.capacitance` 按平行板公式估算单电极结电容（3D 器件返回 `None` 并抛出 `ValueError`）：
     $$C_{\text{est}} = \varepsilon_0\,\varepsilon_r\,\frac{A \times 10^{-12}}{d \times 10^{-6}} \times 10^{12} \tag{2}$$
     其中：
     - $C_{\text{est}}$：单电极平行板估算结电容，`pF`（`junction_capacitance` 再乘以 $10^{-12}$ 转为 `F`，来源记为 `"parallel plate"`）；
     - $\varepsilon_0$：真空介电常数，`8.8541878128e-12` `F/m`；
     - $\varepsilon_r$：`Material(material).permittivity` 给出的材料相对介电常数（无量纲）；
     - $A$：单电极读出面积，`um^2`，`"strip"` 或 `"pixel"` 布局取 $p_x p_y$，`"pad"` 布局取 $l_x l_y$；
     - $d$：耗尽层深度 `depletion_depth`（缺省取 `l_z`），`um`。
2. **未耗尽层与附加器件电路（`circuit_parameters.py`、`device_circuit.py`、`pulse_edge.py`）**：未耗尽层并联电阻与电容优先取器件文件成对给出的 `undepleted_resistance_ohm`（`Ohm`）和 `undepleted_capacitance_pF`（`pF`）；未给定时取 `field` 解出的 `<V>V.undepleted.json`（比电阻除以器件面积、比电容乘以器件面积，一维取 `area_factor`，二维、三维取 `l_x`×`l_y`；参见 W. Riegler, *Nucl. Instrum. Methods Phys. Res. A* 940 (2019) 453, doi:10.1016/j.nima.2019.06.056），全耗尽时无此层。若器件文件还配置了 `bias_resistance_ohm`、`coupling_capacitance_pF`、`metal_resistance_ohm_per_cm` 或 `resistive_layer`（由 `device_row` 或 `device_grid` 构建阻性网格电路，铝注入碳化硅方阻模型来自 M. Spera et al., *Materials* 12 (2019) 3468, doi:10.3390/ma12213468 / `arXiv:2001.08021`），一并接在放大器链前面（网表结构见 [`readout.md`](readout.md#读进程序以后怎么用)）。有 `resistive_layer` 时，条或 pad 经 `resistive_layer.coupling` 耦合到层上（不写则直接接在层上），层经 `resistive_layer.grounded`（可选）接地；再写不为 `null` 的顶层 `bias_resistance_ohm`、`coupling_capacitance_pF` 或 `metal_resistance_ohm_per_cm` 会报错。`pulse_edges` 根据 `bias.electrode`、`bias.voltage` 与 `read_out_contact` 判定读出电极收集电子还是空穴，确定输出脉冲边沿是 `"rising"` 还是 `"falling"`。

`bias.electrode` 和 `read_out_contact` 里的 `name` 须与 `field` 网格中的接触名一致；有 `resistive_layer` 的器件例外：权重势解在 `resistive_layer.contact` 上，`read_out_contact` 的 `name` 只给 RC 格点命名，不必是网格接触，只写一项时它是前缀，`node` 给出 `node1` … `node<read_ele_num>`。

## CNM Run 9088 S1M-2 外缘截面

IMB-CNM Barcelona 的 RD50 Common Project Run 9088 样片 `S1M-2`（`W5 LGA33`）为单焊盘硅 LGAD，原始文献为 C. Allaire 等，`arXiv:1804.00622v3`（第 2.1、2.2、2.4、3、4.1、4.2、5.2 节，图 1、图 2、图 13(c)，表 1–3）。

### 文献直接给出的物理量与单位

| 物理量 | 文献值与单位 | 原始出处 |
| --- | --- | --- |
| 晶圆与 SOI 层栈 | 4 英寸 SOI；名义有源硅 $50\ \mu\text{m}$、埋氧 $1\ \mu\text{m}$、支撑晶圆 $300\ \mu\text{m}$；背面经湿法刻蚀深孔接触 $\text{p}^+$ | Allaire 等，第 2.1 节（文内第 3 页），图 1（右） |
| 实测有效活性厚度 $w$ | $45\ \mu\text{m}$（由正面 $\text{n}^+$ 与背面 $\text{p}^+$ 扩散减薄；按 $\varepsilon_r = 11.7$ 与 $C = 3.9\ \text{pF}$ 推得） | Allaire 等，第 2.1 节（文内第 3–4 页），表 1 题注（文内第 7 页） |
| $\text{p}$ 型高阻体区电阻率 | $12\ \text{k}\Omega\cdot\text{cm}$ | Allaire 等，第 2.1 节（文内第 3 页） |
| 倍增层元素与名义注入剂量 | 硼（$\text{p}$ 型），$1.9 \times 10^{13}\ \text{cm}^{-2}$（中等剂量 `"M"`） | Allaire 等，第 2.1 节（文内第 4 页），表 1（文内第 7 页） |
| 倍增区与总体活性区尺寸 | 倍增区 $1.0 \times 1.0\ \text{mm}^2$（半宽 $500\ \mu\text{m}$）；活性区 $1.3 \times 1.3\ \text{mm}^2$（半宽 $650\ \mu\text{m}$） | Allaire 等，第 2.1 节（文内第 3 页） |
| 正面径向结构顺序 | 中心圆孔金属开窗 / $\text{n}^+$ + $\text{p}$ 型倍增层 $\to$ 外周深 $\text{n}^+$ JTE（"NRing"）与偏置环 $\to$ `p-stop` $\to$ 钝化间隙 $\to$ 保护环（`Guard Ring`）$\to$ 外钝化间隙 $\to$ `Channel Stop` $\to$ 切割面 | Allaire 等，第 2.1 节（文内第 3 页），图 1 |
| 实验室 CV 与 IV 基准 | CV（保护环接地）：$C = 3.9\ \text{pF}$，耗尽电压 $< 50\ \text{V}$；IV（偏置环与保护环分测）：拐点 $35\ \text{V}$、强倍增起始 $\sim 150\ \text{V}$、击穿 $V_{\text{BD}} \approx 250\ \text{V}$ | Allaire 等，第 2.1 节（文内第 4 页），图 2，表 1 |
| 束流测试与效率宽度基准 | $120\ \text{GeV}$ $\pi$ 介子、约 $25\,^\circ\text{C}$、读出板 `#1` 总跨阻 $4700\ \Omega$（$\pm 10\%$）、噪声 $2.2\ \text{mV}$；$220\ \text{V}$、$40\ \text{mV}$ 阈值下平台效率 $(98.6 \pm 0.1)\%$、$99.9\%$ 宽 $898\ \mu\text{m}$、$50\%$ 宽 $958\ \mu\text{m}$ | Allaire 等，第 2.2、2.4、3、4.1、5.2 节，表 1–3，图 13(c) |

### 显式外缘截面、端口与测量接法

调用者向 `CNM-Run9088-S1M-2.py` 的 `generate(definition, output, refinement=1.0)` 提供器件字典、MSH 路径和网格细化倍数。脚本入口接受 `--device`、`--output`、`--refinement` 与 `--audit-json`。生成的网格通过 `mesh.gmsh_mesh.file` 交给 `raser field`。工程目录包含 `device.json` 与相邻的网格文件。IV 接法使用 `raser field CNM-Run9088-S1M-2 -bias -220 -iv`，束流接法用 `-iv -wf` 求直流和权重场。默认任务包括 CV 扫描，需要 CV 接法。

`outer_edge_section` 的长度单位为 µm。填写 `optical_opening_radius_um`、`bias_ring_contact_um`、`jte_outer_um`、`p_stop_center_um`、`p_stop_width_um`、两个环各自的 `guard_ring_implant_um`、`guard_ring_contact_um`、`channel_stop_implant_um`、`channel_stop_contact_um` 及 `cut_edge_um`。接触与注入区间均写作内、外边界二元数组，无通道截止环接触时显式填写 `null`。第 2.1 节给出的单焊盘有源区边长为 1.3 mm，半宽为 650 µm。文献未给出 `p-stop` 的中心和宽度。作为截面内部的网格分界，有源区半宽须满足 `0 < active_half_width_um < cut_edge_um`，否则抛出 `ValueError`。`l_x` 等于中心至切割面的距离，`l_z` 为 45 µm。网格用 `mesh_depth_breaks_um` 指定内部深度分界，`mesh_depth_spacing_um` 逐层指定步长，`mesh_lateral_spacing_um` 分别指定 `core_um`、`edge_fine_um`、`guard_ring_um` 与 `outer_um`。

脚本按 `outer_edge_section` 与 `boundary_conditions` 构建半宽二维外缘截面（DEVSIM `(深度, 横向)` 坐标，单位 `cm`）：深度覆盖有源硅 $z \in [0, w_{\text{active}}]$，横向从焊盘中心对称轴 $r = 0$ 延伸至外侧切割面 $r = r_{\text{cut}}$，依次包含中心开窗、`bias_ring` 接触、倍增区边缘、外周深 $\text{n}^+$ JTE、`p-stop`、`guard_ring`、`channel_stop` 与 `cut_edge`。

输出 MSH 2.2 网格的二维物理面为 `silicon`，一维外边界物理组完整覆盖截面周界，包括顶面各区（`optical_window`、`passivation_core`、`bias_ring`、`passivation_inner`、`guard_ring`、`passivation_outer`、`channel_stop`、`passivation_edge`）、底面 `back`、中心对称轴 `symmetry_axis` 与机械切割面 `cut_edge`。`boundary_conditions.measurement_mode` 区分三种真实端口接法并校验与 `mesh.gmsh_mesh.contact`、`bias.electrode`、`read_out_contact` 的一致性：

| 测量模式 | `bias_ring` | `guard_ring` | `back` | `channel_stop` 与 `cut_edge` |
| --- | --- | --- | --- | --- |
| `cv` | 直流参考 / 信号读出端（在 `read_out_contact` 与网格接触中） | 直流与信号均接地（Allaire 第 2.1 节明示保护环接地，须在网格接触中） | 施加反偏压（直流偏置、信号地） | `channel_stop` 按调用者声明接地、浮空或未接；`cut_edge` 须显式声明电势与载流子边界 |
| `iv` | 独立直流电流表通道（须在网格接触中，与 `guard_ring` 分测） | 独立直流电流表通道（Allaire 图 2 分列偏置环与保护环电流，须在网格接触中） | 施加反偏压 | 同上 |
| `beam` | 正面经 1 MΩ 接地，信号读出（Allaire 第 2.2 节） | 接线为「文献未给出」，调用方指定接地 `ground`、浮空金属 `floating` 或无接触 `unconnected` | 背面负高压，信号地 | 同上 |

硅半截面使用 `back_negative_front_ground` 和 `planar_effective_active_45um`，背面偏压非正，正面参考电位为零。IV 两环可分别使用 `ammeter_ground` 或 `ground`。这里的零电位电表是调用者指定的近似，IV 实际参考电位为「文献未给出」。切面电势选择 `neumann`，载流子通量显式选择 `insulating` 或 `surface_recombination`。后者要求 `model="symmetric_midgap_srh"` 和 `surface_recombination_velocity_cm_s`（电子和空穴使用同一速度，cm/s）。正面 `front_passivation` 选择 `insulating_neumann` 时 `fixed_interface_charge_cm2` 必须为零，选择 `fixed_charge` 时显式提供带符号的固定电荷面密度（以元电荷为单位，cm⁻²）。这两种模型均将钝化层等效为硅表面的边界。二维 `area_factor` 以 cm 表示等效挤出长度，方形全环的角部与长度换算须另有依据。

`doping.profiles_cm3` 逐项提供 `front`、`jte`、`guard_ring` 施主及 `bulk`、`gain`、`p_stop`、`channel_stop`、`back` 受主的退火后有效浓度表达式，单位 cm⁻³。每项须包含其自身的深度和横向分布，DEVSIM 以 cm 为单位，`x` 表示深度，`y` 表示距中心的横向距离。调用方填写 `doping.provenance`、`temperature`（K）、`mobility_model` 和 `enable_gain`，开启雪崩时还须给出 `avalanche_model`。测试文件中的单位标记只检验区域顺序，实物净掺杂和切割坐标均为「文献未给出」。

### 文献未给出的外部工艺与边界输入

调用方须为上述半截面提供有效剖面、几何尺寸和边界条件，缺项会触发 `ValueError`。本文用“文献未给出”标明缺失资料。钝化层与背部深孔采用等效边界，实际膜厚与孔形是评估近似误差所需的独立资料。

1. **工艺掺杂剖面（文献未给出）**：退火后硼倍增层的激活浓度分布（峰深、宽度、激活剂量）、正面 $\text{n}^+$ 与深 $\text{n}^+$ JTE（"NRing"）的结深/浓度/横向重叠、`p-stop` / `Guard Ring` / `Channel Stop` 的结深与浓度、$12\ \text{k}\Omega\cdot\text{cm}$ 体区电阻率换算受主浓度所用的迁移率与温度模型。
2. **外缘掩膜细部与开窗尺寸（文献未给出文字值）**：除原文给出的 $1.0\ \text{mm}$ 倍增区与 $1.3\ \text{mm}$ 活性区外，中心圆孔开窗半径、JTE 外缘、保护环内外径、`Channel Stop` 与芯片切割总宽均需由调用方显式给出。
3. **表面钝化、切割面与 SOI 背部近似（文献未给出）**：钝化层厚度与界面固定电荷 $Q_{\text{ox}}$、切割面缺陷态与表面复合速度、平面等效背接触对 $1\ \mu\text{m}$ 埋氧与 $300\ \mu\text{m}$ 支撑晶圆蚀刻深孔的近似范围。
4. **束流测试保护环与通道截止环接线（文献未给出）**：Allaire 第 2.2 节未写明束流下 `guard_ring` 与 `channel_stop` 是否接地或未接，由调用方在 `boundary_conditions.ports` 中显式声明，并在对照中保留不同接法的真实差异。
5. **介电常数差异**：Allaire 第 2.1 节由 $C = 3.9\ \text{pF}$ 反推 $w = 45\ \mu\text{m}$ 取 $\varepsilon_r = 11.7$，RASER 内置硅相对介电常数为 $11.9$（同厚平行板电容差约 $1.7\%$），对照时须分别注明。

### 电流与束流对照

`compare_ring_iv(record, *, bias_v, observed_na, lengths_cm)` 比较同一偏压绝对值的两环电流。输入来自 IV 模式的 `contact_currents.json` 单行，含原始 A/cm、背面和两环的有符号电流与守恒限值。程序复核全端口电流和，按调用方分别提供的两环等效长度（cm）计算电流幅值（nA），返回各环计算值、观测值和两者之差。图 2 中缺少偏置环零偏压读数，该点仅列保护环观测。

`beam_profile(y_um, peak_mv, *, bias_v, bin_edges_um, plateau_window_um)` 使用图 13(c) 的 220 V 工作点和表 3 的 40 mV 阈值。每条重建径迹提供一个 y 坐标（µm）和一个非负峰值（mV），包括零信号。程序返回分箱效率、平台均值和 RMS、左右半平台交点、宽度及相对表 3 的效率与宽度差。重建坐标已含望远镜分辨率（第 4.2 节约 3 µm）。截面的横向距离对应中心线上相对焊盘中心的绝对距离，效率分箱保留原有符号。

`beam_from_currents` 接受相同的坐标与分箱设置、`time_s` 和逐径迹的 `currents_a`（径迹数 × 时间箱数）。以表 1、2 的 4700 Ω、1.6 GHz 和 2.2 mV RMS 为线性近似，调用方显式指定 `scope_bandwidth_hz`（2 或 3 GHz）和随机数生成器 `rng`。示波器实际档位和传递函数为「文献未给出」。已有整套读出峰值时直接使用 `beam_profile`。

`beam_from_current_file(path, event_ids, y_um, ..., window_bins=...)` 从 `current.h5` 读取 `bias_ring` 波形，按事例号与重建径迹一一匹配。调用方指定从各事例起点开始的统一读出窗口 `window_bins`（至少两个时间箱），须覆盖完整漂移和读出峰值。程序使用文件中的箱宽，将较短的漂移记录以零电流延长至窗口末端，再按箱右端采样滤波响应并叠加一次噪声。零信号事例必须有事例记录，稀疏存储省略的零波形由读入函数还原。窗口短于记录、重复或遗漏的事例号、缺少漂移完整性记录或 `carriers_without_field` 非零时抛出 `ValueError`。

## 库里有哪些组件

文件名和 `det_name` 以 `Virtual-` 开头的器件是基于已发表器件构造的虚拟设计。机构名标明参考设计的来源。使用旧版 HEPHY 示例的工程需要同步更新 `device` 和器件目录名。

`components/device/` 包含以下 25 个探测器组件：

| 组件名 | 说明 | 出处 | 适用的器件或实验 |
| --- | --- | --- | --- |
| `3D-LGAD` | Si `lgad_pixel` 器件（$35 \times 35 \times 30\ \mu\text{m}$，3D） | 刘曼文团队（IMECAS）8 英寸 CMOS 兼容工艺在 $30\ \mu\text{m}$ 外延硅上的 3D 探测器：M. Liu et al., `arXiv:2412.13016`；H. Ji, M. Liu et al., `arXiv:2510.10031`；四周封闭深槽围一根中心柱，三维 Gmsh 网格自动生成（见表下） | |
| `3d_column_series` | Si `3D_column_series` 器件（$50 \times 50 \times 100\ \mu\text{m}$ 的一个柱单元，柱半径 $3\ \mu\text{m}$；节距 `p_x`、`p_y` 等于单元宽 $50\ \mu\text{m}$；二维横截面，Gmsh 网格） | 无公开论文：横截面设计由维护者提供；`3d_column_series.msh` 在 [`core/field/gmsh_mesh`](../core/field.md#参数化-gmsh-网格生成与校验gmsh_mesh) 中注册参数化生成 | |
| `AlGaN_GaN_HEMT_TRANSPORT_V1` | GaN `planar` 器件（二维 AlGaN/GaN HEMT 直流转移特性模型），输运模型验证夹具，非实测辐射探测器。源极和漏极分别覆盖 GaN 缓冲层的整条左、右侧壁。 | 迁移率取 H.-T. Kwak 等，*Appl. Sci.* 8, 974 (2018)，doi:[10.3390/app8060974](https://doi.org/10.3390/app8060974) 表 2；极化与能带取 O. Ambacher 等，*J. Appl. Phys.* 85, 3222 (1999)，doi:[10.1063/1.369664](https://doi.org/10.1063/1.369664) 与 87, 334 (2000)，doi:[10.1063/1.371866](https://doi.org/10.1063/1.371866)；`hemt_physics.comment` 记这一步的来源 | [`raser hemt`](../apps/hemt.md)（`drift_diffusion_v1` 直流转移扫描） |
| `ATLAS18LS` | Si `strip` 器件（整片物理包络 $97950 \times 97621 \times 320\ \mu\text{m}$，2 排 × 1280 读出条 = 2560 通道，每排外侧另计 2 根 AC 焊盘接地场整形条，节距 $75.5\ \mu\text{m}$，单排分区跨度 $48360.5\ \mu\text{m}$、标称条长约 $4.8\ \text{cm}$；与 `ATLAS18SS` 共用深度 $305\ \mu\text{m}$ 中央周期截面，配 `"Schwandt"` 辐照模型） | Y. Unno 等，*2023 JINST 18 T03008*，doi:[10.1088/1748-0221/18/03/T03008](https://doi.org/10.1088/1748-0221/18/03/T03008) 表 1、表 3、表 5 与图 4（整片 $97950\pm 20 \times 97621\pm 20\ \mu\text{m}^2$、物理厚度 $320\pm 15\ \mu\text{m}$、有源厚度规格 $>270\ \mu\text{m}$ / 期望均值 $290$–$300\ \mu\text{m}$、偏置环内缘至切边横向 $550\pm 20\ \mu\text{m}$ / 纵向 $450\pm 20\ \mu\text{m}$、n⁺ 注入宽 $16\ \mu\text{m}$、AC 铝条宽 $22\ \mu\text{m}$、p-stop 宽 $6$–$8\ \mu\text{m}$、最大工作电压 $-500\ \text{V}$、表 5 辐照后规范温度 $-20\ ^\circ\text{C}=253.15\ \text{K}$ 与注量 $1.6\times 10^{15}\ \text{n}_{\text{eq}}/\text{cm}^2$）；中央场域 $305\ \mu\text{m}$ 与体掺杂 $3.2\times 10^{12}\ \text{cm}^{-3}$ 沿用库内中央模型并对照 C. Jessiman 等，`ATL-ITK-PROC-2024-012` 第 3.1 节 CV 拟合（$304\ \mu\text{m}$、$3.2\times 10^{12}\ \text{cm}^{-3}$）。LS 在名义排内使用中央截面近似 | `raser field`（与 `ATLAS18SS` 复用中央截面） |
| `ATLAS18SS` | Si `strip` 器件（整片物理包络 $97950 \times 97621 \times 320\ \mu\text{m}$，4 排 × 1280 读出条 = 5120 通道，每排外侧另计 2 根 AC 焊盘接地场整形条，节距 $75.5\ \mu\text{m}$，单排分区跨度 $24180.25\ \mu\text{m}$、标称条长约 $2.4\ \text{cm}$；含无轨排间 `1B/2A`、`3B/4A` 与有中央偏置轨排间 `2B/3A`；与 `ATLAS18LS` 共用深度 $305\ \mu\text{m}$ 中央周期截面，配 `"Schwandt"` 辐照模型） | Y. Unno 等，*2023 JINST 18 T03008*，doi:[10.1088/1748-0221/18/03/T03008](https://doi.org/10.1088/1748-0221/18/03/T03008) 图 2(a)、表 1、表 3、表 5（整片 $97950\pm 20 \times 97621\pm 20\ \mu\text{m}^2$，图 2(a) 标 $97950.5\pm 20\ \mu\text{m}$；物理厚度 $320\pm 15\ \mu\text{m}$；无轨排间 `1B/2A`、`3B/4A` 条端间隙 $70\ \mu\text{m}$、条端至近 AC 焊盘中心 $410\ \mu\text{m}$、间隙中心至近/远交错 AC 焊盘中心 $445/795\ \mu\text{m}$；中央有轨排间 `2B/3A` 轨中心至 2B 近 AC 焊盘中心 $675\ \mu\text{m}$、两侧带多晶硅电阻；表 5 温度 $253.15\ \text{K}$、注量 $1.6\times 10^{15}\ \text{n}_{\text{eq}}/\text{cm}^2$、偏压 $-500\ \text{V}$）；中央场域 $305\ \mu\text{m}$ 与体掺杂 $3.2\times 10^{12}\ \text{cm}^{-3}$ 沿用库内中央模型并对照 C. Jessiman 等，`ATL-ITK-PROC-2024-012` 第 3.1 节 | `raser field`（与 `ATLAS18LS` 复用中央截面） |
| `SCIPP-DJ-LGAD-1D` | Si `lgad` 器件，默认由 `top` 施加 $+300\ \text{V}$ 反偏。两层高斯增益层峰位分别为 $4.0$ 和 $5.5\ \mu\text{m}$，标准差均为 $0.17\ \mu\text{m}$。$3.5$–$6.0\ \mu\text{m}$ 内的网格间距为 $0.05\ \mu\text{m}$ | Y. Zhao, S. Ayyoub et al., *J. Phys. Conf. Ser.* 2374 (2022) 012171，doi:[10.1088/1742-6596/2374/1/012171](https://doi.org/10.1088/1742-6596/2374/1/012171)，`arXiv:2101.00511`。论文 Table 1 的标称峰浓 $3.0\times 10^{16}\ \text{cm}^{-3}$ 在先前的 RASER 一维 DEVSIM、`vanOverstraeten` 计算中给出 300 V 的 MIP 增益 1.79。库中两层峰浓均取 $4.0\times10^{16}\ \text{cm}^{-3}$，这是该器件文件自 2026-08-14 起沿用的值，没有记录其依据，且高于 Table 1 的 $3.0\times10^{16}\ \text{cm}^{-3}$。本器件未完全复现论文的模拟结果。PR #51 的报告对加密网格在 300 V 下给出峰场 $314.6\ \text{kV/cm}$、MIP 增益 7.57（MIP 沿 50 µm 均匀注入 200 簇，`CalCurrent` 关闭扩散，增益取 `top` 积分电荷与同网格无增益层 pin 的电荷之比：200 簇 7.56552，400 簇 7.56677）；论文 Fig. 3 的读图值约为 $310\ \text{kV/cm}$；Fig. 5 的 11.3 读图值是 MIP 注入下 DJ-LGAD 与无增益层 pin 二极管的积分信号电荷比。 | |
| `Virtual-HEPHY-SiC-AC-LGAD` | SiC `lgadstrip` 器件（$300 \times 300 \times 45\ \mu\text{m}$，2D 场；阻性层切成 $15$ 个 $20\ \mu\text{m}$ 的 RC 格点，3 个宽 $60\ \mu\text{m}$ 的电极经 $0.2\ \mu\text{m}$ 氧化层交流耦合，间距 $100\ \mu\text{m}$，阻性层两端的 RC 格点 0 与 14 接地） | 基于 HEPHY Vienna / IMB-CNM 的 4H-SiC DC-LGAD 外延堆叠设计（S. Onder et al., `arXiv:2510.14531`）外推的 AC-LGAD 设计（无对应 AC-LGAD 流片实测；刘阔源提交，raser-team/raser PR 27）。阻性层的直流接地取 SiC AC-LGAD 的外圈 DC ring 直接接触 P++ 层的做法（T. Yang et al., `arXiv:2610.27535`，Device Structure 节）。估算值：阻性层方阻 $7000\ \Omega$ 由 p 型 4H-SiC 电阻率实测拟合（Asada et al., *Jpn. J. Appl. Phys.* 57 (2018) 088002）外推到 $3 \times 10^{19}\ \text{cm}^{-3}$ 得约 $0.2112\ \Omega\cdot\text{cm}$，除以 $0.3\ \mu\text{m}$ 的 P++ 层扣除电荷平衡耗尽约 $5\ \text{nm}$ 后的 $0.295\ \mu\text{m}$ 导电厚度，算得 $7159\ \Omega$，按千位取整为 $7000\ \Omega$，未有实测；P++ 层厚 $0.3\ \mu\text{m}$、氧化层相对介电常数 3.9 是假设 | [`signal`](../bench/signal.md)：`raser signal Virtual-HEPHY-SiC-AC-LGAD`，读 内置模板 `Virtual-HEPHY-SiC-AC-LGAD` 的 `signal/config.json`，电流按 RC 格点给出，读出在三个电极上；示例把数字化器量程设为 $-100 \ldots +700\ \text{mV}$，在 CH2 上以 $+10\ \text{mV}$ 上升沿触发 |
| `HPK-Si-LGAD` | Si `lgad` 器件（$1300 \times 1300 \times 50\ \mu\text{m}$，1D） | HPK（Hamamatsu Photonics）硅 LGAD，厂家真实；具体型号待补 | |
| `HPK-Si-PiN` | Si `planar` 器件（$1300 \times 1300 \times 50\ \mu\text{m}$，1D） | HPK（Hamamatsu Photonics）硅 PiN，厂家真实；具体型号待补 | [快速入门](../getting-started.md) 与内置模板 `HPK-Si-PiN`（[`signal`](../bench/signal.md) 等示例默认器件） |
| `IMB-CNM-iLGAD` | Si `ilgad_planar` 器件（$10000 \times 10000 \times 285\ \mu\text{m}$，1D；$285\ \mu\text{m}$ 高阻 p 型衬底加一维理想化增益层） | A. Doblas et al., *Sensors* 23 (2023) 3450，doi:[10.3390/s23073450](https://doi.org/10.3390/s23073450)，`arXiv:2202.01552` | |
| `ITk-md8` | Si `planar` 器件（$8000 \times 8000 \times 320\ \mu\text{m}$，1D，配 `"Schwandt"` 辐照模型） | ATLAS ITk MD8 硅平面二极管（组件型号 `ITk-md8`）；厚度见 arXiv:2504.20755 第 2 节 | |
| `ITk-Si-strip` | Si `strip` 器件（保留旧单排简化入口：$96791 \times 48000 \times 305\ \mu\text{m}$，$1282$ 条，间距 $75.5\ \mu\text{m}$，配 `"Schwandt"` 辐照模型，未分排且未区分场整形条与外缘） | 历史单排中央简化模型（对应单排有效条区与 $305\ \mu\text{m}$ 中央场域；整片多排布局请用 `ATLAS18SS` 或 `ATLAS18LS`） | 保留旧单排入口与回归测试 |
| `LBNL-SiC-AC-LGAD` | SiC `lgad_pixel` 器件（$1000 \times 1000 \times 75.8\ \mu\text{m}$，1D 场；阻性层切成 $20 \times 20$ 个 $50\ \mu\text{m}$ 的 RC 格点，4 个 $100\ \mu\text{m}$ 电极经 $0.3\ \mu\text{m}$ 氧化层交流耦合，间距 $500\ \mu\text{m}$，外圈接地） | LBNL / NCSU / BNL 合作：T. Yang et al., `arXiv:2610.27535`；层结构见 IEEE Electron Device Lett. 46 (2025) 845, doi:10.1109/LED.2025.3548509；文献值：P++ 层 $0.3\ \mu\text{m}$、$10^{20}\ \text{cm}^{-3}$，增益层 $0.5\ \mu\text{m}$、标称 $4 \times 10^{17}\ \text{cm}^{-3}$，漂移层 $75\ \mu\text{m}$、约 $2 \times 10^{14}\ \text{cm}^{-3}$；文献实测值：$500\ \text{V}$ 下增益 7 到 8。库里取的值：增益层的施主取 $3.6 \times 10^{17}\ \text{cm}^{-3}$，是标称值的 90%；这个比例是假设，文献没有给出激活浓度的实测值。取它的理由是算出来的：用 Hatakeyama 系数，标称值在约 $330\ \text{V}$ 就击穿，而 $3.6 \times 10^{17}\ \text{cm}^{-3}$ 在 $500\ \text{V}$ 给体区产生的电子空穴对 6.7 倍的增益。估算值：阻性层方阻 $630\ \Omega$ 按掺杂估算，未有实测；缓冲层 $10^{18}\ \text{cm}^{-3}$、衬底 $10^{19}\ \text{cm}^{-3}$、氧化层相对介电常数 3.9 是假设 | [`signal`](../bench/signal.md)：`raser signal LBNL-SiC-AC-LGAD`，电流按 RC 格点给出，读出在四个电极上 |
| `Virtual-LBNL-SiC-DC-RSD` | SiC `lgad_pixel` 虚拟器件。沿用 `LBNL-SiC-AC-LGAD` 的全部层结构、掺杂、体载流子产生率（`G_const = 5e10` cm⁻³ s⁻¹）、500 V 偏压、20 × 20 RC 网格、四个方形焊盘及接地环。仅移除 `resistive_layer.coupling`，让四个焊盘直接接触 P++ 阻性层。 | 原 AC 模型假设增益层施主激活比例为 90%，接地环宽一格，方阻估算值为 630 Ω/□。虚拟器件沿用这些假设和估算值。 | 使用相同的注入位置和前端比较交流与直流读出 |
| `NJU-PiN` | SiC `planar` 器件（$5000 \times 5000 \times 100\ \mu\text{m}$，1D/2D） | 南京大学（NJU）4H-SiC PiN（组件型号 `NJU-PiN`） | [`signal`](../bench/signal.md)、[`tct`](../bench/tct.md) 碳化硅示例器件；[`bmos`](../apps/bmos.md) |
| `pCT_tracker` | Si `pixel` 器件（`88008 × 349980 × 400 um`、`386 × 1535` 像素、两个方向的间距均为 `228 um`，像素阵列覆盖整个横截面） | 头模追踪器模型 | [`head_phantom`](deposit.md) 的六个追踪器槽位 |
| `Su2020-Diamond` | 单晶 CVD 金刚石（`planar`，4600 × 4600 × 300 µm），双面居中 Au（4000 × 4000 × 0.15 µm），底电极 +200 V，顶电极读出。2D 截面两侧各有 300 µm 自由绝缘边，`area_factor = 0.4 cm` 为电极垂直于截面的宽度。 | K. Su 等，*Appl. Phys. Lett.* 116, 092104 (2020)，doi:[10.1063/1.5135105](https://doi.org/10.1063/1.5135105)；通讯联系方式 `ksu@xidian.edu.cn` | 通用槽位使用 `facing: "downstream"`，从顶电极一侧入射 |
| `SCIPP-DJ-LGAD-3x3-pixel` | Si 3×3 像素模型（`lgadpixel`），在两个方向采用 20 µm 节距。模型选取 18 × 18 µm² 的 n++ 注入区和金属窗、2 µm 间隙及网格状 p-stop。外部网格 `SCIPP-DJ-LGAD-3x3-pixel.msh` 的硅体物理组名为 `bulk`。读出使用各像素在工作偏压下的权重场总电容。没有场电容时，程序用单个节距面积和硅厚度估算平行板电容。 | 表 1 给出两个埋层的峰浓度均为 3 × 10¹⁶ cm⁻³，峰位为 4.0 和 5.5 µm。原文将 0.17 µm 称为高斯宽度，模型按标准差计算，每层的积分面密度为 1.278 × 10¹² cm⁻²。表 1 给出的 p 型漂移区浓度为 3 × 10¹² cm⁻³。表中 n 型隔离层止于 n+ 层起点，p 型漂移区始于 p+ 层末端。对于两者之间的背景掺杂，RASER 选取 p+ 峰所在的 5.5 µm 深度作为 n 型与 p 型的分界。Ayyoub 等的模拟给出 50 µm 厚度、20 µm 节距、连续的低掺杂 n 型隔离层和宽、深各 1 µm 的 p-stop。[arXiv:2101.00511，图 2、表 1 和第 5 页](https://arxiv.org/pdf/2101.00511#page=4)；[Zhao 等，JPCS 2374 (2022) 012171](https://doi.org/10.1088/1742-6596/2374/1/012171) | |
| `SICAR-1` | SiC `lgad` 器件（$1000 \times 1000 \times 51.3\ \mu\text{m}$，1D；网格到 $66.3\ \mu\text{m}$ 处的背电极） | IHEP 全外延 4H-SiC LGAD：K. Wang et al., `arXiv:2306.09576`；S. Zhao et al., `arXiv:2405.18112`。文献值：P++ 层 $0.3\ \mu\text{m}$，增益层 $1\ \mu\text{m}$、$1.4$–$1.48 \times 10^{17}\ \text{cm}^{-3}$，N⁻ 体区 $50\ \mu\text{m}$；`l_z` 是这三层之和。库里取的值：体区分三段 $2.1 \times 10^{14}$、$4.8 \times 10^{14}$、$1.8 \times 10^{16}\ \text{cm}^{-3}$，沿用组里早先的器件文件，没有出处，耗尽止于约 $25\ \mu\text{m}$；缓冲层 $5\ \mu\text{m}$、$10^{18}\ \text{cm}^{-3}$ 和网格里 $10\ \mu\text{m}$ 的 $10^{19}\ \text{cm}^{-3}$ 衬底是假设。S. Zhao et al., `arXiv:2507.12238` 给的体区 $3.8 \times 10^{14}\ \text{cm}^{-3}$、增益层 $8.6 \times 10^{16}\ \text{cm}^{-3}$ 与此不同 | |
| `SICAR-1.4-PiN` | 4H-SiC `planar` 器件，1D。`l_z` 为阳极和外延层的总厚度 50.3 µm，场网格延伸至 352.3 µm。顶面默认偏压 −300 V，小信号频率 1 MHz | [Fu 等，2026](https://doi.org/10.1109/TNS.2026.3745348) 图 1 和第 II 节给出从顶面到底面的层厚，依次为 p++ 阳极 0.3 µm、外延层 50 µm、n+ 缓冲层 2 µm、n++ 衬底 300 µm。深度扫描表明耗尽区从缓冲层一侧向阳极扩展，因此外延层采用弱 p 型，均匀受主浓度取 1 MHz C–V 给出的净掺杂浓度 $4.24\times10^{13}\,\mathrm{cm}^{-3}$。阳极受主、缓冲层施主、衬底施主浓度分别取 $10^{19}$、$10^{18}$、$10^{20}\,\mathrm{cm}^{-3}$，这三个值目前没有出处，等原文核对。横向范围采用图 1 标出的 880 µm 圆形开口直径，`area_factor` 按开口面积 $\pi(440\,\mu\mathrm{m})^2$ 换算。论文没有给出实测结面积，比较耗尽宽度时按原文使用 $50\,\mu\mathrm{m}\times C_{\rm FD}/C(V)$ | |
| `SiC_DC-RSD_strip` | SiC `lgadstrip` 器件，直流耦合阻性读出（DC-RSD）（$420 \times 420 \times 65\ \mu\text{m}$，2D 场，开雪崩增益，额定偏压 $600\ \text{V}$；外延层厚 $50\ \mu\text{m}$：P++ $0.3\ \mu\text{m}$、增益层 $0.5\ \mu\text{m}$、漂移层 $49.2\ \mu\text{m}$，下接 $5\ \mu\text{m}$ 缓冲层与 $10\ \mu\text{m}$ 衬底；P++ 阻性层切成 21 个 $20\ \mu\text{m}$ 的 RC 格点，默认方阻 $1000\ \Omega$，3 条 $60\ \mu\text{m}$ 的条直接接在层上，间距 $120\ \mu\text{m}$，层不另接地，`area_factor` 取垂直于求解平面的长度 $0.042\ \text{cm}$） | DC-RSD 读出方式见 L. Menzio et al., *Nucl. Instrum. Methods Phys. Res. A* 1041 (2022) 167374, doi:10.1016/j.nima.2022.167374。结构掺杂：P++ 受主 $3 \times 10^{19}\ \text{cm}^{-3}$（$0$–$0.3\ \mu\text{m}$），增益层活性施主 $3.6 \times 10^{17}\ \text{cm}^{-3}$（$0.3$–$0.8\ \mu\text{m}$，假设标称 $4 \times 10^{17}\ \text{cm}^{-3}$ 中 90% 激活，与 `LBNL-SiC-AC-LGAD` 一致），漂移层施主 $1.8 \times 10^{14}\ \text{cm}^{-3}$（$0.8$–$50\ \mu\text{m}$），缓冲层与衬底施主均取 $10^{19}\ \text{cm}^{-3}$；默认方阻 `resistive_layer.sheet_resistance` 选定为 $1000\ \Omega$（非实测，可由 `readout.sheet_resistance` 覆盖）。工作点依据：以 Hatakeyama 模型在 $300\ \text{K}$ 下用 DEVSIM 求解，器件在 $500\ \text{V}$ 前全耗尽，$600\ \text{V}$ 下峰值电场 $3.524\ \text{MV/cm}$、击穿积分 $I_{\text{bd}} = 0.860 < 1$、体区倍增 $M = 7.14$（`planar_gain` $= M - 1 = 6.14$） | |
| `SCIPP-DJ-LGAD-3-strip` | Si 三条带模型（`lgadstrip`），采用内置单节距二维网格。模型选取 5 mm 条长、18 µm 宽的 n++ 注入区和金属窗，窗间距为 2 µm。权重场文件的 `neighbour1` 是左右两侧之和（F/cm），乘以条长并除以二得到单侧互容。 | 表 1 给出两个埋层的峰浓度均为 3 × 10¹⁶ cm⁻³，峰位为 4.0 和 5.5 µm。原文将 0.17 µm 称为高斯宽度，模型按标准差计算，每层的积分面密度为 1.278 × 10¹² cm⁻²。表 1 给出的 p 型漂移区浓度为 3 × 10¹² cm⁻³。表中 n 型隔离层止于 n+ 层起点，p 型漂移区始于 p+ 层末端。对于两者之间的背景掺杂，RASER 选取 p+ 峰所在的 5.5 µm 深度作为 n 型与 p 型的分界。Ayyoub 等的模拟给出 50 µm 厚度、20 µm 节距、连续的低掺杂 n 型隔离层和宽、深各 1 µm 的 p-stop。[arXiv:2101.00511，图 2、表 1 和第 5 页](https://arxiv.org/pdf/2101.00511#page=4)；[Zhao 等，JPCS 2374 (2022) 012171](https://doi.org/10.1088/1742-6596/2374/1/012171) | |
| `pCT_calorimeter` | 聚苯乙烯（`G4_POLYSTYRENE`）`pad` 量能器（$110000 \times 410000 \times 255000\ \mu\text{m}$），`direct_edep: true`：只记录 Geant4 沉积能量，不做场、电流与读出 | 无公开论文：来源为 `pimg` 头模的末端量能器构型 | [`pimg`](../apps/pimg.md)（末端量能器槽 `calorimeter`） |
| `TAICHU3` | Si `pixel` 器件（$1500 \times 1500 \times 20\ \mu\text{m}$，$60 \times 60$ 像素，间距 $25 \times 25\ \mu\text{m}$） | TAICHU3（太初 3 号）CMOS 像素传感器（组件型号 `TAICHU3`） | [`telescope`](../bench/telescope.md)（默认参考层与示例传感器）。器件没有内置场网格，也没有配置 `defect`，默认辐照注量为 `0` |
| `X1` | Si `strip` 器件（40 条，节距 $76.2\ \mu\text{m}$、条长 $2825\ \mu\text{m}$、衬底厚 $150\ \mu\text{m}$） | 参数由维护者提供（40 条、节距 $76.2\ \mu\text{m}$、条长 $2825\ \mu\text{m}$、厚 $150\ \mu\text{m}$、$18\ \mu\text{m}$ n⁺、$2\ \mu\text{m}$ p-stop、中央 32 条读出、$50.05\ \text{pF}$ / $1.82\ \text{M}\Omega$，背偏 $-200\ \text{V}$）；体区与盒形注入浓度为通用理想化假设 | `raser field` |

`X1` 的二维截面包含全部 40 条，n⁺ 注入宽 $18\ \mu\text{m}$，相邻条之间的 p-stop 宽 $2\ \mu\text{m}$。只为中间 32 条（`C05`–`C36`）计算读出权重场，两侧各 4 条自由条（`T01`–`T08`）在场求解中取参考电位（对最外读出条 `C05`/`C36` 存在额外屏蔽边界）。每个读出通道使用 $50.05\ \text{pF}$ 交流耦合电容和 $1.82\ \text{M}\Omega$ 偏置电阻。p 型体区按假设电阻率 $2\ \text{k}\Omega\,\text{cm}$ 估算为 $6.7\times10^{12}\ \text{cm}^{-3}$，n⁺、背部 p⁺（$10^{19}\ \text{cm}^{-3}$）及 p-stop（$4\times10^{16}\ \text{cm}^{-3}$）均采用 $1\ \mu\text{m}$ 理想化均匀盒形分布，未建表面氧化层与界面电荷（权重场中 p-stop 按浮空导体处理，条间电容视为下限）。截面沿条长外推，侧边和表面间隙视为绝缘边界。全宽 40 条网格共 20,735 节点 / 39,984 三角形，可使用 `raser field X1 -bias -200 -iv` 完成 $0 \to -200\ \text{V}$ 扫压。

`3d_column_series` 是 n 型体（施主 $10^{13}\ \text{cm}^{-3}$）里一个 $50 \times 50\ \mu\text{m}$ 柱单元的二维横截面：中心是 $p^+$ 读出柱 `readout`，四角是 $n^+$ 接地柱 `ground`，柱半径 $3\ \mu\text{m}$（网格里挖去的圆，即电极），柱外 `column_diffusion_um = 0.5` µm（即柱心 $3.5\ \mu\text{m}$ 以内）掺杂 $10^{19}\ \text{cm}^{-3}$（读出柱为受主，接地柱为施主），偏压 $-50\ \text{V}$ 加在读出柱上。场只在横截面内、沿深度为零，漂移时限由器件文件的 `max_drift_time_ns`（$20\ \text{ns}$）给出。网格 `3d_column_series.msh` 不随库提供，在求解或绘图前由器件文件旁的 `3d_column_series.py` 按几何键 `column_cell_x_um`、`column_cell_y_um`、`column_radius_um`、`column_diffusion_um`、`readout_column_x_um`、`readout_column_y_um` 和 `ground_columns_um`（四个 `[x, y]` 坐标，均以 `µm` 计）自动生成为贴合圆电极与扩散壳边界的二维结构化 O-grid `transfinite` 网格（节点与三角形均满足 8 折镜像对称）。生成器要求正方形单胞、读出柱在中心、四个接地柱在四角，`column_diffusion_um` 为 `0` 或不小于 $10^{-3}\ \mu\text{m}$，柱半径与它之和小于 $(W/2)/\sqrt{2}$ 的一半（$W$ 为单胞边长），三角形最大内角不超过 $95^\circ$，否则抛出 `ValueError`。查找生成器的规则与缓存路径见 [`core/field`](../core/field.md#参数化-gmsh-网格生成与校验gmsh_mesh) 与 [`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。横截面假定柱贯穿全厚，柱端与正背面的效应不在内。

加载器允许为 `SCIPP-DJ-LGAD-3x3-pixel` 指定六个可选的[几何参数](../core/device.md)。该器件未在 `core/field/gmsh_mesh` 注册，仍只使用外部网格文件 `SCIPP-DJ-LGAD-3x3-pixel.msh`。

配置了 `mesh.gmsh_mesh.file` 的器件，网格从哪里来见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。

#### 电极与接触窗示例（µm）

| 器件、电极 | 单元范围 $x$ / $y$ | 电极范围 $x$ / $y$ | `extent_of` |
| --- | --- | --- | --- |
| `ITk-Si-strip` 的 `top641`（共 1282 条） | 48320–48395.5 / 0–48000 | 48349.75–48365.75 / 未知 | `"contact window"` |
| `ATLAS18SS` 的 `row1_top1`（4 排，每排 1280 读出条 + 2 根接地场整形条） | 655–730.5 / 450–24630.25 | 684.75–700.75 / 未知 | `"contact window"` |
| `ATLAS18LS` 的 `row1_top1`（2 排，每排 1280 读出条 + 2 根接地场整形条） | 655–730.5 / 450–48810.5 | 684.75–700.75 / 未知 | `"contact window"` |
| `LBNL-SiC-AC-LGAD` 的 `pad1`（共 4 个焊盘，电流通道 400 个） | 无 | 200–300 / 200–300 | `"pad"` |

#### `ATLAS18SS` 与 `ATLAS18LS` 的厚度分工及文献未给出的外部参数说明

Unno 2023 第 5 页图 2(a) 只给出 SS 细部。`1B/2A` 和 `3B/4A` 两组尺寸标注中，70 µm 是相对条端的总间隙，35 µm 是半间隙，410 µm 从本侧注入端量至近 AC 焊盘中心。这些标注不适用于 LS。

两款布局按 Unno 等（JINST 18 T03008，表 1、图 2(a)）的标称宽度 97950 µm 将 1282 个节距居中放置，首个读出单元从 x = 655 µm 开始。沿 y 将两端各 450 µm 以外的 96721 µm 等分，分区长度与实际注入长度分开计算。中央电容按原文摘要和第 2 节的名义条长（SS 2.4 cm、LS 4.8 cm）乘以每厘米结果。精确长度需要两端注入坐标。

SS 无轨区的注入端离中心 35 µm，近侧 AC 焊盘中心距本侧条端 410 µm，故距间隙中心 445 µm，远侧再增加 350 µm 到 795 µm。交错使同一条两侧的次序相反。外端及有轨区 2B 的近侧标注为 675 µm。表 1 给出 AC 焊盘尺寸 56 × 200 µm²。中央场避开整块焊盘，故在无轨端预留 795 + 100 = 895 µm，在外端和有轨端预留 675 + 350 + 100 = 1125 µm。这是中央模型的查询范围。3A 的独立焊盘尺寸、轨宽、接触窗轮廓及精确场过渡位置，文献未给出。有轨区两侧均排除 1125 µm，作为查询限制，不据此推算 3A 尺寸。排间、焊盘和场整形条处直接查询中央场会报错。

SS、LS 与 `ITk-Si-strip` 使用相同的左右对称的横向网格定义。两个 p-stop 边界至接触窗各有 26.75 µm，按旧模型 1 µm 的目标步长分成 26 段，剩余 0.75 µm 均放在靠接触窗的一侧。因此在距单元左边界 29 和 46.5 µm 处增加网格线。两条线只决定网格分点。三款器件均启用 `symmetric_triangles`，沿 37.75 µm 的节距中线反射网格连接，使两个半节距的三角形逐一对应。历史单排节点保留原值。请重新求解直流和权重场以使用对称网格。

中央对照沿用 `ITk-Si-strip` 的 −500 V、254 K 和 Schwandt 注量 1.7×10¹⁵ n_eq/cm²，供重复既有计算。Unno 表 5 的辐照后测试规格为 253.15 K 和 1.6×10¹⁵ n_eq/cm²。阶跃注入参数沿用该对照，文献未给出这两种器件的实测深度剖面。体掺杂另有 Jessiman 等 ATL-ITK-PROC-2024-012 第 3.1 节的未辐照样件 CV 拟合。直流求解把条注入端视作 0 V，背接触承担全部偏压，忽略 305–320 µm 的压降。该段能损计入沉积总量，输运从中央场域内开始。权重求解将目标条的等效接触置于单位电势，其余读出接触和背面接地。两侧场整形条的 AC 焊盘接地。定量比较金属端信号还需提供实际介质叠层、局部端口接线和 LS 端部、边缘的同工况信号扫描。

- **物理厚度与中央场域分工**：两款器件的整片物理厚度均取 Unno 2023 表 1 规格 $l_z = 320\ \mu\text{m}$（公差 $\pm 15\ \mu\text{m}$），供器件包络与物质预算使用；当前随库二维中央截面采用 $305\ \mu\text{m}$ 场域深度（处于 $320\pm 15\ \mu\text{m}$ 下公差边界，接近 Jessiman 等 2024 未辐照 CV 拟合的 $304\ \mu\text{m}$，与 Unno 2023 表 5 有源厚度规格 $>270\ \mu\text{m}$、期望均值 $290$–$300\ \mu\text{m}$ 明确区分）。$305\ \mu\text{m}$ 为等效背接触面，背面 p⁺ 扩散层精确剖面厚度**文献未给出**，$305$–$320\ \mu\text{m}$ 处于当前中央场截面有效域之外（查询抛出 `OutsideSection`）。
- **中央截面与文献未给出的局部工艺参数**：中央二维截面沿用既定阶跃掺杂剖面（体受主 $3.2\times 10^{12}\ \text{cm}^{-3}$、背面受主 $10^{15}\ \text{cm}^{-3}$、居中 $6\ \mu\text{m}$ p-stop 受主 $4\times 10^{16}\ \text{cm}^{-3}$、$16\ \mu\text{m}$ 正面 n⁺ 施主 $10^{19}\ \text{cm}^{-3}$，各结深 $1\ \mu\text{m}$）与 $16\ \mu\text{m}$ 接触窗。Unno 2023 表 1、表 5 仅给出注入宽 $16\ \mu\text{m}$、AC 铝条宽 $22\ \mu\text{m}$、p-stop 宽 $6$–$8\ \mu\text{m}$、耦合电容下限 $C_{\text{AC}} > 20\ \text{pF/cm}$ 及电阻率 $>3.5\ \text{k}\Omega\cdot\text{cm}$。

两款器件的轨宽、两侧注入端至轨的距离、电阻长度、环宽与间隔、边缘金属、介质层、界面电荷和切边复合参数尚不完整。表 1 仅规定穿通保护间隙不超过 20 µm。当前没有局部截面求解入口。

Unno 2021 图 4 的 70 µm 间隙和 410 µm 焊盘偏移属于 ATLAS17LS。Unno 2023 图 4 给出 ATLAS18LS 的两排布局，第 2.1 节缺少端部和排间焊盘尺寸。LS 选择 `nominal_partition`，将两端偏置环内沿之间的长度等分。两排分别在 450 < y < 48810.5 和 48810.5 < y < 97171 µm 内沿条长复用中央截面。横向范围为 655 ≤ x ≤ 97295 µm，深度为 0 ≤ z ≤ 305 µm。排号决定读出通道，同一排内的场只随横向位置和深度变化。此近似适合远离端部与侧边的条区。排界是名义分界，靠近端部或最外读出条的结果仅代表周期条模型。实际焊盘、排间、场整形条及保护环附近的局部场需要相应的截面和接线资料。

### 从硅器件的实测 I–V 估算 SRH 寿命

#### 未辐照的 `ITk-md8`

[Mikeštíková 等，图 2a 和第 2、3.1 节](https://arxiv.org/abs/2504.20755)在 $(20\pm0.1)\,°\mathrm{C}$、相对湿度低于 1% 时分别测量了体电流和表面电流。这里只取 MD8 的绿色菱形（`I_Bulk MD8`），排除 MD8p、总电流和表面电流。按原文使用 320 µm 厚度和 0.545 cm² 有效面积。为避开图中电流迅速上升的区间，拟合只使用反偏 300–500 V 的 11 个点，间隔为 20 V。

在这个一维模型和这组条件下，电子与空穴的**有效寿命之和约为 140 ms**。下面的算例把这个和等分，保留更多位数以便复算。配置只影响这个工程的场求解。硅的默认寿命仍为各 1 ms，普通仿真不读取实测文件，漂移衰减寿命保持原设置。

在未设置 `RASER_PROJECT_PATH` 的新目录中创建 `ITk-md8/field/config.json`，写入以下内容，然后从该新目录运行 `raser field ITk-md8 -bias -500 -iv`。去掉 `srh_lifetime` 成员并保留温度、面积和零注量，即可计算同条件下的默认寿命曲线。各组结果见 `ITk-md8/field/points/` 下对应点的 `iv.csv`。

```json
{
  "workflow": "field", "device": "ITk-md8",
  "field": {
    "voltage": -500, "irradiation_flux": 0, "mode": "full",
    "device": {
      "temperature": 293.15, "area_factor": 0.545,
      "srh_lifetime": {"tau_n": 0.069826, "tau_p": 0.069826}
    }
  }
}
```

**读图误差。** 原论文的 1910 × 1310 像素图以左上角为原点。横坐标 204 到 1812 对应 0 到 −600 V，纵坐标 1131 到 115 对应 0 到 1.4 nA。每个偏压取中心列及左右各三列，取各列绿色菱形上下边缘中点的中位数。中心上下移动 2 像素对应 ±0.00276 nA。所有点同向移动后重新拟合，寿命之和为 136.8–142.7 ms。这个范围只反映读图灵敏度，不含温度、仪器或模型误差。

**拟合与复算。** 记 $S=\tau_n+\tau_p$。先令两种寿命相等，各取 60 ms 和 70 ms 分别求解。对每个偏压，用这两次求解确定 $|I(V)|\simeq b_V+a_V/S$ 的两个系数，对应的 $S$ 分别为 120 和 140 ms。记实测电流的绝对值为 $M_V$，对 11 个点做等权最小二乘拟合，得到 $S=\sum_V a_V^2/\sum_V[a_V(M_V-b_V)]=139.652$ ms。

下表中各组寿命均由 DEVSIM 2.10.0 单独求解。电流取绝对值，单位为 nA。偏差为各 69.826 ms 的新解减去读图值，使用未舍入的电流计算。六位小数便于复算，不代表测量精度。

| 偏压 (V) | 实测读图 | 默认各 1 ms | 各 60 ms | 各 70 ms | 各 69.826 ms | 偏差 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| −300 | 0.385138 | 9.279302 | 0.430640 | 0.409214 | 0.409535 | +0.024397 |
| −320 | 0.396850 | 9.393416 | 0.435138 | 0.413448 | 0.413772 | +0.016922 |
| −340 | 0.405118 | 9.432175 | 0.438668 | 0.416892 | 0.417218 | +0.012099 |
| −360 | 0.413386 | 9.451894 | 0.441886 | 0.420070 | 0.420396 | +0.007011 |
| −380 | 0.421654 | 9.463350 | 0.444763 | 0.422927 | 0.423253 | +0.001600 |
| −400 | 0.427165 | 9.473507 | 0.447371 | 0.425516 | 0.425842 | −0.001323 |
| −420 | 0.434055 | 9.477789 | 0.449714 | 0.427854 | 0.428181 | −0.005874 |
| −440 | 0.439567 | 9.482024 | 0.451985 | 0.430121 | 0.430448 | −0.009119 |
| −460 | 0.445079 | 9.488647 | 0.454297 | 0.432422 | 0.432749 | −0.012329 |
| −480 | 0.450591 | 9.495643 | 0.456673 | 0.434787 | 0.435114 | −0.015477 |
| −500 | 0.454724 | 9.500233 | 0.459115 | 0.437223 | 0.437551 | −0.017174 |

这 11 个点的均方根误差从默认寿命下的 9.0242 nA 降至 0.0131 nA。反偏从 300 V 增至 500 V 时，实测电流增加 0.0696 nA，仿真只增加 0.0280 nA。仅调整寿命仍无法解释斜率差异。把电子和空穴寿命分别设为 20 和 119.652 ms，再交换两者独立求解，11 个点的两次仿真最大差值为 0.000444 nA，小于读图误差。因此，这组实测数据不足以分别确定两种寿命。

**适用范围。** 反偏 100 V 没有参与拟合。这个点的读数为 0.12953 nA，同一组拟合参数给出 0.32906 nA，高出 0.19953 nA。即使在拟合区间内，温度也会影响比较。固定两种寿命各 69.826 ms，在 293.05 K 和 293.25 K 分别重新求解，反偏 500 V 的电流为 0.43126 和 0.44393 nA。与 293.15 K 相比，最大变化为 0.00638 nA，超过读图误差。

#### 哪些实测曲线还不能用来确定寿命

**条形器件。** [Unno 等，表 5、图 10a–b、图 11 和脚注 16](https://doi.org/10.1088/1748-0221/18/03/T03008)给出未辐照整片探测器的总漏电流。按 20 °C 归一，反偏 500 V 时，`ATLAS18SS` 和 `ATLAS18LS` 样品最多的电流密度区间分别为 (1.7, 1.8] 和 (1.6, 1.7] nA/cm²。横坐标标出每个区间的上限。用中点表示时，半个区间宽度为 0.05 nA/cm²，无法由此确定仪器误差或单片的体电流。

复算条形器件和三维像素时，分别按上例创建 `<器件名>/field/config.json`，把 `device` 改为对应器件名，删除 `field.device.area_factor`，保留零注量和 `full` 模式。按下文设置偏压、温度和两种寿命。命令中的 `-bias` 会覆盖文件中的偏压。

两种器件共用 305 µm 深的中央周期截面。设置 `field.device.temperature` 为 293.15 K，运行 `raser field ATLAS18SS -bias -500 -iv` 或 `raser field ATLAS18LS -bias -500 -iv`。将电流绝对值除以节距和单位条长的乘积（75.5 µm × 1 cm = 0.00755 cm²），得到电流密度。

在反偏 500 V 时，电子、空穴寿命各为 10 ms 的 SS 算例得到 5.163007 nA/cm²，各为 20 ms 的 LS 算例得到 4.347420 nA/cm²。用这两次求解确定中央截面的电流密度与寿命之和的近似关系 $J=b+a/S$，预测各 40 ms 时为 3.93963 nA/cm²。将 SS 的两项寿命均设为 `0.04` 秒重新求解，得到 3.93951 nA/cm²。三个算例采用不同的寿命，不能用电流之差判断布局的影响。中央截面没有包含整片边缘，不能由这组对照给两种器件指定寿命。

**三维像素。** [Liu 等，第 IV-A 节和图 7a](https://arxiv.org/abs/2412.13016)给出 A21-21 在 25 °C 下的反向 I–V。黑色实线在 10、15、20 V 约为 9.56、11.10、12.20 pA。按矢量图半个线宽估算，纵向读图误差约 ±2.2%（对数轴上四个数量级占 321.84 pt，半线宽为 0.75 pt）。论文描述的是 5 × 5 阵列，没有明确 I–V 测量时并联的像素数。库内 `3D-LGAD` 仅模拟一个像素，不能直接使用阵列电流或假定均分给 25 个像素。[Ji 等，表 II 和图 9c](https://arxiv.org/abs/2510.10031)给出了同尺寸单像素 DL6 在 20 V 的 10.4 pA。表中没有标明测量温度，图中也没有 DL6 的完整曲线。两篇论文均未分离体电流和表面电流。

在 `3D-LGAD/field/config.json` 中设置 `field.device.temperature` 为 298.15 K，省略 `srh_lifetime`，两种寿命均使用默认的 1 ms，运行 `raser field 3D-LGAD -bias 20 -iv`。单像素在 10 V 和 20 V 分别得到 0.0109 和 0.0168 pA。仿真远低于上述两组读数，现有数据无法确定其中多少差异来自体产生寿命。

**其他硅器件。** [Doblas 等，图 9d、9f](https://arxiv.org/abs/2202.01552)报告的 `IMB-CNM-iLGAD` 焊盘漏电约 10 nA，70 V 全耗尽时已经存在倍增，且缺少该焊盘的有效面积。[Allaire 等，图 2](https://arxiv.org/abs/1804.00622v3)分别测量了 `CNM-Run9088-S1M-2` 的偏置环和保护环电流，复算还缺少注入剖面和边缘尺寸。`SCIPP-DJ-LGAD` 系列所引[图 12](https://arxiv.org/abs/2101.00511)给出的是仿真结果。`HPK-Si-PiN` 和 `HPK-Si-LGAD` 没有具体样品型号，其余简化模型也缺少能与库内条件对应的实测曲线。

### `3D-LGAD` 的贴体网格

`raser field 3D-LGAD -bias 57 -iv` 自动生成、校验并缓存网格，不必先准备。生成器是器件文件旁的 `3D-LGAD.py`（[查找规则](../core/field.md#参数化-gmsh-网格生成与校验gmsh_mesh)），网格不随库提供。只想查看网格而不求解时，直接运行这个文件：它另写一份 `3D-LGAD.msh`，默认写在自己所在的目录，`--output <路径>` 可另选文件。`raser field` 不读库内目录里的这一份；放进项目 `components/device/` 的同名网格则直接使用（[来源解析顺序](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)）。

生成器只支持方形像素，从 JSON 顶层读取 `l_x`、`l_y`、`l_z`、`column_width_um`（柱直径）、`column_depth_um`、`column_diffusion_um`（壳厚）、`trench_width_um` 和 `trench_depth_um`。几何尺寸放不下，有四面体跨过柱、柱端球或壳的表面，或相邻四面体没有共用整个面时，抛出 `ValueError`。默认分段在柱直径 0.1–0.6 µm、壳厚 0.15–0.5 µm（其余尺寸取本器件的值）时能通过这些检查，精度只对本器件的尺寸做过加密对照；单独把壳厚改为 0.1 µm，或把柱直径改为 0.7 µm，就通不过跨面检查。`doping` 的[公式](#掺杂公式)引用这些尺寸，改尺寸后掺杂随网格一起变。

更粗的柱要在 Python 里调小径向公比，再把写出的网格连同改好的器件文件放进项目 `components/device/`。例如直径 1.0 µm：

```python
from importlib import import_module
from pathlib import Path

from raser.core.device.build_device import device_json

lgad_3d = import_module("raser.components.device.3D-LGAD")
device = device_json("3D-LGAD")
device["column_width_um"] = 1.0
lgad_3d.build_3d_lgad_mesh(
    device, device["mesh"]["gmsh_mesh"], Path("3D-LGAD.msh"), prog_trans=1.2
)
```

示例只写网格；器件文件里的 `column_width_um` 也要改成新尺寸。壳厚为 0.5 µm 时，直径 0.8 和 1.0 µm 取 `prog_trans=1.2`，2.0 µm 再加 `prog_shell=1.0`，网格能通过检查，但没有做过加密对照；壳更薄时这些取值不一定够用。

网格把像素分成两部分。以柱为轴、边长 $4\ \mu\text{m}$ 的方形区从内到外是柱、扩散壳和由圆过渡到方的外延层，柱端附近壳接成同心的半球；方形区以外由切成四面体的长方体填满外延层、像素内的半个沟槽和衬底。这样安排有三个理由：

- **掺杂的分界都落在网格面上。** 单元按重心处的浓度计入，跨过分界的单元会把界面变成锯齿形。柱面、柱底、壳的柱面与半球面、沟槽内壁和衬底顶面都有贴合的网格面；柱端球与柱身壳在壳内以一段球面分界，柱身最下面几层的深度就取在这段球面与壳内各径向节点的交点上，没有单元跨过它。圆周和球面由平直的单元面近似，壳在球内、球外两段的体积与精确值相差约 1%。
- **峰场在壳的外表面，** 所以径向步长从两侧向它收缩，紧贴该面的首层厚几十纳米。
- **载流子浓度不能解成负值，** 这要求每条边的[带符号 Voronoi 面面积](../core/field.md)都不为负。网格因此用 Delaunay 剖分，柱身段的网格线沿径向；只剖分像素的八分之一，再镜像到其余七份，网格与像素有同样的对称性。

全网格约 2.6 万个节点。柱端附近有少量近扁的四面体，单元内的常数场在那里没有意义，峰场取恢复后的节点场。Gmsh 2.2 的坐标依次为深度、像素 x、像素 y（cm）。外延层和衬底连同电极都属于 `bulk`，掺杂区共用硅节点。掺杂在重叠处以柱优先，其次是柱端球，再次是壳。

`center` 只含正面中心柱内的三角形，`trench` 包括正面的方形槽环和深 $35\ \mu\text{m}$ 的整个背面。深槽接地，`center` 按 [场求解](../core/field.md) 的默认步进从 0 升至 +57 V。

导入按 x、y、深度排列的 Sentaurus 外场时，应使用保留 `mesh.mesher = "sde"` 的独立器件文件。

本器件启用[四面体积分](../core/field.md)（`mesh.gmsh_mesh.tetrahedral_quadrature`），固定电荷按各单元的几何体积和重心处的掺杂计入。

**击穿电压约 60 V，这个器件不应用到 60 V 以上；** 器件文件的默认偏压是 57 V。这是本模型在现有柱端掺杂下的值，不能当作实物的偏压上限（见表下）。击穿指沿电场线的碰撞电离积分达到 1，局部模型此后不再有有限的稳态倍增。50 V 以上峰场在壳柱面的下端，紧挨柱端球。把网格分段数加到 1.3、1.5、1.75 倍，峰场只高 1%–2%，击穿电压只高约 0.5 V：求这两个量，默认网格够用，给出的击穿电压略偏保守。默认网格从 0 升到 60 V（不算电容）在集群单线程上用了约 3 小时，占内存约 5.7 GB；从 60 V 再升到 63.2 V 的一步不收敛。

峰场和电离积分没有现成命令，由场节点里的 `Potential_<V>V.pkl` 计算：先求各四面体内的常数场，再按体积平均到节点；电离积分取 300 K 的 `vanOverstraeten` 系数，沿这个场的电场线从电子离开的一端（柱一侧）起累积。插值到均匀网格会削低柱周的峰场，不能代替节点值。

`raser current` 及之后各级的[击穿检查](../core/current.md)只沿深度方向积分，结果偏小，要比上述击穿电压高约 1 V 才抛出 `ValueError`。

与论文对照：`arXiv:2412.13016` 第 IV 节给出该布局（A21-21）的全耗尽电压约 10 V，本器件的电容也在约 10 V 后变平；论文的收集电荷在 40–50 V 因碰撞电离上升，波形测到 55 V，本器件算得的击穿电压高于这个电压。按论文的照明方式（1064 nm 照满 $5 \times 5$ 阵列，以 10 V 为 1）计算，5–20 V 的收集电荷与论文一致，30 V 起偏低：本器件 50 V 只升到 1.45，明显低于论文图 11。差别的来源没有查明，30 V 以上的增益不能当作预测。50 V 时柱底的最大电场论文约为 $3.5 \times 10^5\ \text{V/cm}$，本器件的峰场约为 $4.3 \times 10^5\ \text{V/cm}$，高出两成多；论文没有给出仿真用的掺杂剖面和扩散深度，差别的来源没有查明。

`tests/components/test_3d_lgad_mesh.py` 检查网格、接触、掺杂、固定电荷和边耦合，不求解偏压；上面的结果在集群上单独计算。

| 量 | 取值 | 来源 |
| --- | --- | --- |
| 像素、外延层厚、外延掺杂 | $35 \times 35\ \mu\text{m}$（版图 A21-21）、$30\ \mu\text{m}$、p 型 $2 \times 10^{13}\ \text{cm}^{-3}$ | `arXiv:2412.13016` 表 I 与第 III 节 |
| 槽宽、柱直径、柱深、槽深 | $0.5\ \mu\text{m}$、$0.5\ \mu\text{m}$、$25\ \mu\text{m}$、$35\ \mu\text{m}$ | `arXiv:2412.13016` 表 I 与第 III 节 |
| p 型衬底掺杂 | $2 \times 10^{19}\ \text{cm}^{-3}$ | `arXiv:2412.13016` 第 III 节 |
| 中心柱施主 | 圆柱，$2 \times 10^{20}\ \text{cm}^{-3}$ | 钟岱的 TCAD 仿真 `57V.tdr`（见表下） |
| 柱外扩散壳（柱身） | 厚 $0.5\ \mu\text{m}$，施主 $5 \times 10^{17}\ \text{cm}^{-3}$ | 同上 |
| 柱端软化 | 球心在柱底以上半个柱直径处、半径 $0.75\ \mu\text{m}$（柱半径加壳厚）的球内，施主降为 $1 \times 10^{17}\ \text{cm}^{-3}$。球在柱底以下 $0.5\ \mu\text{m}$ 处封住壳，沿柱面向上到柱底以上 $0.96\ \mu\text{m}$ | 钟岱的特殊贡献，取自其 TCAD 仿真 `tipsoft_V61_coupled_noav_des.tdr`；两篇论文均未提及（见表下） |
| 深槽受主 | $2 \times 10^{19}\ \text{cm}^{-3}$ | 钟岱的 TCAD 仿真 `57V.tdr` |
| 重掺杂的禁带变窄 | `"bandgap_narrowing": "Slotboom"` | Slotboom 与 de Graaff，*Solid-State Electron.* 19 (1976) 857 |
| 衬底厚度（论文值 $695\ \mu\text{m}$） | 网格取到深槽底部的 $5\ \mu\text{m}$，背面接触与深槽同电位 | 简化 |
| 槽、多晶硅 | 像素只含一半槽宽；多晶硅按硅处理 | 简化 |
| 正面 | 无氧化层与界面电荷 | 简化 |

电极掺杂取自钟岱对该器件的 TCAD 仿真，用 HDF5 读出各区域的 `DonorConcentration` 与 `AcceptorConcentration`。中心柱、柱身扩散壳和深槽取自 `output/field/3d_lgad_pixel/57V.tdr`（2026-04-23，sha256 `b479f88c…ad6be7`），柱端取自 `output/tipsoft_V61_coupled_noav_des.tdr`（2026-04-19，sha256 `7c779ca4…b23494`）。两个文件的几何相同，均未入版本库。

**柱端软化是钟岱的特殊贡献。** 柱底的 pn 结做成球面，球内施主降到柱身扩散壳的五分之一，以缓和柱底的电场集中。`arXiv:2412.13016` 与 `arXiv:2510.10031` 都没有提到这种处理，也没有给出柱端形状；前者的 v1 写过相关的线索：实测击穿约 $60\ \text{V}$、仿真约 $46\ \text{V}$，认为差别来自仿真与实物在柱底 pn 结的尖锐程度不同，v2 删去了这一句。$1 \times 10^{17}\ \text{cm}^{-3}$ 是钟岱仿真的取值，不是实测值；较晚的 `57V.tdr` 里同一球面内是 $3 \times 10^{17}\ \text{cm}^{-3}$，两个取值的依据都未见记录。这个值对结果影响很大：改取 $3 \times 10^{17}\ \text{cm}^{-3}$，击穿电压降到约 50 V，低于论文测到波形的 55 V，所以这里取 $1 \times 10^{17}\ \text{cm}^{-3}$。也因此，算得的击穿电压与 v1 的实测值相近，不算对模型的验证。两个 TDR 里 $2 \times 10^{20}\ \text{cm}^{-3}$ 的柱体底部也是半球；本器件是平底。

**这套掺杂只是等效模型，不是实物的剖面，算得的击穿电压不能当作对实物的预测。** 上述 TDR 里柱、壳、柱端球的施主各是一个常数，而磷从多晶硅柱向外扩散，浓度应从柱面起连续下降。换成这样的渐变剖面，击穿反而提前：施主从柱面的 $2 \times 10^{20}$ 按高斯或余误差函数降到壳外缘的 $2 \times 10^{13}\ \text{cm}^{-3}$、柱端不另设球时，壳厚 0.5 µm 的击穿电压不到 50 V；高斯剖面的壳厚减半，还要再低约 10 V。原因是本器件的低浓度球在柱底以下已耗尽，分担了电压；渐变剖面在柱面附近很浓，电场更集中。

公开的工艺仿真支持渐变剖面，实测的击穿电压却没有支持它，所以暂不换掉现在的掺杂。Jožef Stefan 研究所与中国科学院微电子研究所合作仿真过这种器件，工艺仿真图里退火后的扩散层连续包住柱身和柱底，没有单独的低掺杂球；器件仿真仍用突变的柱，并写明柱的掺杂剖面尚未实现（G. Kramberger 的报告，[第 4 届 DRD3 周，2025 年 11 月](https://indico.cern.ch/event/1581713/contributions/6759412)，第 15 页）。同一合作的测试结构（$35 \times 35\ \mu\text{m}$，柱径 0.5 µm、柱深 20 µm）实测约 62 V 击穿（M. Puklavec 的报告，[第 21 届 Trento Workshop，2026 年 2 月](https://indico.cern.ch/event/1586892/contributions/6846212)，第 2、4 页）。只把柱深改为 20 µm、其余不变，本器件的击穿电压比实测高约 3 V，高斯剖面（壳厚 0.5 µm）比实测低约 11 V：渐变剖面更接近工艺，却离实测更远，原因没有查明，退火条件和扩散深度也未见公开数值。有了工艺剖面就应替换这套掺杂。

柱深用论文的刻蚀深度 $25\ \mu\text{m}$，钟岱的模型是 $23.25\ \mu\text{m}$。`arXiv:2412.13016` 第 II 节写柱的刻蚀停在距衬底 $5$–$10\ \mu\text{m}$ 处，第 IV 节认为实际柱深小于 $25\ \mu\text{m}$；柱若更浅，击穿电压会更高（柱深 20 µm 时约 65 V）。论文给的多晶硅浓度是磷约 $4 \times 10^{20}$、硼约 $2.8 \times 10^{21}\ \text{cm}^{-3}$（`arXiv:2510.10031` 第 II 节），没有给扩散深度；这里沿用钟岱的取值。
