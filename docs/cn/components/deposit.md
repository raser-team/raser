# 能量沉积组件（`components/deposit`）

能量沉积组件按类别存放在 `components/g4setup/`、`components/g4macro/`、`components/source/` 与 `components/laser/` 下（见[架构总纲](../architecture.md#组件)），由 [`supports/components.py`](../supports/README.md#组件文件的读取components) 的 `read_g4setup` 与 `load_component`（按 `"source"`、`"laser"` 类别）定位加载。它们结合 [探测器组件](device.md) 的几何尺寸与材料，分别描述 Geant4 周边几何装置（Python 脚本）、放射源与粒子束流（JSON）以及激光脉冲与材料带间吸收系数表（JSON 与 `.txt`），由 [`deposit`](../stages/deposit.md) 环节（[`core/deposit`](../core/deposit.md)）读取并算出器件内的能量沉积步与初始电子-空穴对，结果交给 [`current`](../stages/current.md)（[`core/current`](../core/current.md)）和 [`analysis`](../stages/analysis.md)（[`core/analysis`](../core/analysis.md)）。

```mermaid
flowchart LR
    G4S["Geant4 装置 (.py)"] --> G4["Geant4 输运 (core/deposit)"]
    SRC["放射源 / 束流 (.json)"] -- "kind: beam / decay_source" --> G4
    SRC -- "kind: toy_mip" --> MIP["直线 MIP (mip_deposits)"]
    LAS["激光 (.json + 吸收系数表)"] --> LA["激光吸收 (LaserInjection)"]
    G4 --> RES["沉积结果 (每步位置、时刻、能量、电子-空穴对数)"]
    MIP --> RES
    LA --> RES
    RES --> CUR["current / analysis"]
```

查找组件时，project 文件夹里自己的 `components/<类别>/` 优先，找不到再到测试类或应用类自己的 `components/<类别>/`、`RASER_COMPONENT_PATH` 与包内 `raser/components/<类别>/` 按名字找（写的是名字还是路径，由[公共基础设施（`supports`）](../supports/README.md)的 `is_path_input` 判定：`SICAR-1.4-PiN` 是名字，`./SICAR-1.4-PiN.json` 是路径）；`RASER_COMPONENT_PATH` 中的相对目录按命令所在目录（`calling_folder()`，见[公共基础设施（`supports`）](../supports/README.md)）解析，写在 `config.json` 里的显式相对组件文件路径仍相对实验目录解析。

## 组件文件原文

### Geant4 装置：`device_alone.py`

下面是库里的 `device_alone.py` 原文：

```python
"""The device alone in vacuum, the source 17 mm upstream of its front surface.

What surrounds the device in Geant4; reading it imports no Geant4."""

G4SETUP = {
    "name": "device_alone",
    "description": "The device alone in vacuum",
    "source": {"name": "decay/Sr90"},
    "geant4_model": "device",
    "materials": {},
    "objects": {},
    "along_beam": ["source", {"gap": 17000}, {"slot": "Device"}],
    "world": "G4_Galactic",
    "maxstep": 2,
}
```

带周边几何体时，在 `materials` 中定义自定义材料（也可用以 `"G4_"` 开头的 Geant4 NIST 材料名），在 `objects` 中按名称列出物体（长方体 `"box"` 或圆柱/圆管 `"tube"`），并在 `along_beam` 中排布位置。例如：

```python
G4SETUP = {
    "world": "G4_Galactic",
    "maxstep": 2,
    "materials": {
        "SiO2": {"density": 2.2, "elements": {"Si": 1, "O": 2}},
    },
    "objects": {
        "Al":   {"shape": "box", "size": [5000, 5000, 10], "material": "G4_Al"},
        "pcb1": {"shape": "box", "size": [20000, 20000, 1500], "hole": 500, "material": "SiO2"},
        "pipe": {"shape": "tube", "inner_radius": 10000, "outer_radius": 10500, "length": 200000, "material": "G4_Al"},
    },
    "along_beam": [...],
}
```

### 放射源：`decay/Sr90.json`

以下为带铜准直孔的规划设计示例（`collimator`、`emission.h5` 与 `emission_probability` 均在规划中，现行代码尚未实现）：

```json
{
    "name" : "Sr90",
    "kind" : "decay_source",
    "description" : "Sr-90 beta source: every event is one decay, of Sr-90 or of its daughter Y-90 with the same chance, at the entrance of a 3 mm copper collimator with a 1 mm bore",
    "nuclides" : [[38, 90], [39, 90]],
    "par_radius" : 0,
    "collimator" : {
        "material" : "G4_Cu",
        "length" : 3000,
        "radius" : 500,
        "outer_side" : 8000
    }
}
```

这是常用的铜准直孔的尺寸，实际使用的源以实物为准。在规划设计中，库里的放射源可带着它的准直盖一起描述；按该规划设计，没有 `collimator` 键（且不设发射锥）的放射源仍可写并朝全空间发射，而现行核素源仅在未设 `par_cone` 时朝全空间发射。现行代码中的 `src/raser/components/source/decay/Sr90.json` 尚未启用 `collimator`，实际使用 `par_radius: 2500`（直径 $5\ \text{mm}$ 圆盘）与 `par_cone: 15`（轴向 $15^\circ$ 锥），且现行 `deposit.h5` 写 `generated_fraction` 而非 `emission_probability`。

### 粒子束流：`beam/proton.json`

```json
{
    "name" : "proton",
    "kind" : "beam",
    "par_type" : "proton",
    "par_energy" : 1000.0,
    "par_randx" : 0,
    "par_randy" : 0
}
```

### 激光：`LA01IR_top_Si.json`

```json
{
    "description" : "Particulars LA-01 IR FC, 1064 nm: pulse <350 ps to 4 ns, spot at focus <11 um FWHM, few to 100 MIP in 300 um Si (https://www.particulars.si/products.php?prod=scanTCT.html); pulse_energy is about 10 MIP in 300 um Si",
    "tech" : "SPA",
    "direction" : "top",

    "refractionIndex" : 3.51,

    "wavelength" : 1064,
    "temporal_FWHM" : 350e-12,
    "pulse_energy" : 1.8e-13,
    "spacial_FWHM" : 11,
    "central_time" : 1e-9,

    "pairs_per_group" : 1000,
    "groups" : 3200,

    "fx_rel" : 0.25,
    "fy_rel" : 0.5,
    "fz_rel" : 0.0
}
```

## 键的含义

使用者在三类沉积组件文件中能设的只有下表列出的键。

### 装置

#### `G4SETUP` 顶层键

未指定装置组件时，代码使用内置默认字典 `DEVICE_ALONE`。

| 键名 | `DEVICE_ALONE` 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `name` | 无（可选） | 无 | 装置名称 |
| `description` | 无（可选） | 无 | 装置几何的文字说明 |
| `geant4_model` | `"device"`（Geant4 源必填） | 无 | 几何模型标识；取 `"gdml_import"` 时导入外部 GDML，其余值按 `materials` 与 `objects` 构建周边几何体 |
| `world` | `"G4_Galactic"`（Geant4 源必填） | 无 | 世界立方体的 Geant4 NIST 材料名 |
| `maxstep` | `2`（必填） | `um` | 器件有源层逻辑体内的最大步长限制（`toy_mip` 未指定 `packets` 时也读取该值） |
| `source` | `{"name": "decay/Sr90"}` | µm | `name` 指定源组件。`at` 和 `towards` 同时给出，表示世界坐标中两个不同的有限三维点，单位 µm。省略两点时，源从原点沿 `along_beam` 的 +z 轴发射。GDML 要求两点。`source.angle` 已移除。原零角删掉该键，斜入射用两点指定。其余键覆盖源组件。 |
| `materials` | `{}`（可选） | `density` 为 `g/cm^3` | 自定义材料字典：材料名映射到 `{"density": <g/cm3>, "elements": {<元素符号>: <原子数份额>, ...}}`（元素个数不限）；与以 `"G4_"` 开头的 Geant4 NIST 材料名一样只用于 `objects` 的 `material`（器件的 `material` 只取 `"Si"`、`"SiC"`、`"Diamond"`） |
| `objects` | `{}`（Geant4 源必填） | `um` | 周边物体字典，无周边物体时为 `{}`；各物体只定义形状（`"box"` 或 `"tube"`）、尺寸、材料与可选 `colour`，不写位置，在 `along_beam` 中放置 |
| `along_beam` | `["source", {"gap": 17000}, {"slot": "Device"}]`（必填，`"gdml_import"` 除外） | 无 | 从 `"source"` 开始沿 $+z$ 指向下游的一列，按顺序排布源、间隔、物体与器件槽位（支持并排列表）；每个槽位放哪块器件由实验给出，放置公式见 [能量沉积与电离](../core/deposit.md#沿束流的一列) |
| `slots` | `{}`（可选） | 同槽位的键 | 省略或设为 `None` 时无覆盖项。给出其他值时，须使用以槽位名为键的映射，例如 `{"dut1": {"rotation_y": 20}}`；键只能是槽位的键（不含 `slot`），名字必须是 `along_beam` 里的槽位；装置写进这一块的键才能用 `--set`、`--scan` 改 |

#### `along_beam` 各项键

`along_beam` 从 `"source"` 出发沿世界 $+z$ 依次列出各项。相邻两项之间省略 `gap` 时，两项的包围盒沿世界 $z$ 相接。下例中的器件槽位倾角为零，器件与相邻板的表面贴合。

```python
"along_beam": [
    "source",
    {"gap": 1990}, "Al",
    {"gap": 0},
    {"slot": "ref"}, "pcb1",
    {"gap": 500},
    {"slot": "dut"}, "pcb2",
]
```

| 项的种类 | 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `"source"` | 无（字符串） | 无（首项必填） | 无 | 世界坐标原点处的零厚度标记。几何沿世界 +z 累加。 |
| `{"gap": d}` | `gap` | 无 | `um` | 间隔，沿 $z$ 占长度 $d \ge 0$ |
| `"<物体名>"` 或 `{"object": "<物体名>", ...}` | `object`、`offset` | `offset` 默认 `[0, 0]` | `offset` 为 `um` | `objects` 中的一个物体，沿 $z$ 占其厚度（`"box"` 取 `size[2]`，`"tube"` 取 `length`，`"ellipsoids"` 取最外层的 $2c$），横向中心位于 `offset`；简写为 `"<物体名>"` 时等同于 `offset = [0, 0]` |
| `{"slot": "<槽位名>", ...}` | `slot`、`facing`、`offset`、`rotation_x`、`rotation_y`、`rotation_z`、`colour` | `facing` 默认 `"upstream"`，`offset` 默认 `[0, 0]`，`rotation_x`、`rotation_y`、`rotation_z` 默认 `0`，`colour` 默认 `[1, 0.1, 0.8]` | `offset` 为 `um`，三个转角为 `degree` | 一块器件（只有一块器件的装置槽位名写 `"Device"`），沿 $z$ 占其几何全部层的盒子转动后的长度（不倾斜时为总厚 $l_z + t$）；`facing` 取 `"upstream"`（前表面朝源）或 `"downstream"`（绕 $y$ 轴翻转 $180^\circ$，前表面朝下游）；`rotation_x`、`rotation_y` 是绕 $x$、$y$ 轴的倾角，绝对值小于 `90`，转轴过槽位盒子中心，先 $x$ 后 $y$；`rotation_z` 绕 $z$ 轴转角只取 `0`、`90`、`180`、`270`，最后转；`colour` 为可视化 RGB 颜色列表 `[r, g, b]`（`0` 至 `1`） |
| `[项, 项, ...]` | 列表中各项 | 无 | 无 | 并排放置的几项，起始世界 $z$（物体前端面或旋转后槽位包围盒的最小世界 $z$）对齐在同一个 $z$，沿 $z$ 占其中最厚一项的厚度，靠各自的 `offset` 横向错开 |

槽位将器件的 [`metal_layers`](device.md) 算入外部厚度，敏感体与金属层采用相同的翻面与旋转。槽位名只标识敏感体；金属层使用 `槽位:层名`。GDML 模式由 GDML 提供金属几何，给器件配置 `metal_layers` 会报 `ValueError`。

`along_beam` 第一项不是 `"source"`、`gap` 为负、物体名不在 `objects` 里、同一物体或槽位出现两次、`facing` 不是 `"upstream"` 或 `"downstream"`、`rotation_z` 是布尔值或超出允许的集合、`rotation_x` 或 `rotation_y` 的绝对值不小于 `90`、`slots` 覆盖块不合法、并排的几项横向重叠，以及槽位名与实验器件表对不上时，均抛 `ValueError`。

#### `materials` 与 `objects` 键

`materials` 中的每种材料都指定 `density`，并从 `elements`、`mass_fractions` 和 `nist` 中选择一项。程序按原子量转换 `elements`，直接传入 `mass_fractions`，或以指定密度克隆 `nist`。省略 `I_eV` 时，Geant4 根据元素组成计算平均激发能，或沿用 NIST 原材料的值。Geant4 的进程级材料表持有新材料，拒绝名称冲突。公式见 [`core/deposit`](../core/deposit.md#装置) 式 (25)。

| 键名 | 所属字典 / 适用形状 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `density` | `materials.<材料名>` | 无（必填） | `g/cm^3` | 材料密度，须为正有限实数 |
| `elements` | `materials.<材料名>` | 无（三选一） | 无 | 元素符号到正有限原子数份额的字典 |
| `mass_fractions` | `materials.<材料名>` | 无（三选一） | 无 | 元素符号到正有限质量分数的字典，每项不超过 1，总和与 1 的绝对误差不超过 `1e-12` |
| `nist` | `materials.<材料名>` | 无（三选一） | 无 | 要克隆的 Geant4 NIST 材料名，新材料使用指定密度并保留原组成 |
| `I_eV` | `materials.<材料名>` | Geant4 默认值 | `eV` | 正有限平均激发能 |
| `shape` | `objects.<物体名>` | 无（必填） | 无 | 物体形状，取 `"box"`（长方体）、`"tube"`（轴沿 $z$ 的圆柱或圆管），或 `"ellipsoids"`（同心椭球壳层） |
| `material` | `objects.<物体名>`（`box`、`tube`） | 无（必填） | 无 | 材料名称，取 `materials` 中定义的名字或以 `"G4_"` 开头的 Geant4 NIST 材料名 |
| `size` | `objects.<物体名>`（`"box"`） | 无（`"box"` 必填） | `um` | 长方体沿 $x$、$y$、$z$ 方向的全尺寸列表 `[x, y, z]`（沿 $z$ 厚度为 `size[2]`） |
| `hole` | `objects.<物体名>`（`"box"`） | 无（可选） | `um` | 沿 $z$ 贯穿长方体整个厚度、位于中心的圆孔半径（须大于 `0` 且小于盒子横向半尺寸 $\min(\texttt{size[0]}, \texttt{size[1]})/2$） |
| `outer_radius` | `objects.<物体名>`（`"tube"`） | 无（`"tube"` 必填） | `um` | 圆柱外半径（须为正数） |
| `length` | `objects.<物体名>`（`"tube"`） | 无（`"tube"` 必填） | `um` | 圆柱沿 $z$ 的总长度（沿 $z$ 厚度为 `length`，须为正数） |
| `inner_radius` | `objects.<物体名>`（`"tube"`） | `0`（可选） | `um` | 圆柱内半径（缺省 `0` 为实心圆柱；大于 `0` 时为管子或圆环，须满足 $0 \le \texttt{inner\_radius} < \texttt{outer\_radius}$） |
| `shells` | `objects.<物体名>`（`"ellipsoids"`） | 无（必填） | 无 | 至少一层，按从外到内的顺序填写 |
| `semi_axes` | `shells` | 无（必填） | `um` | 沿 $x$、$y$、$z$ 的正有限半轴 `[a, b, c]`，对应直径须为有限值，半轴至少为 Geant4 表面容差的两倍，内层的每个半轴都须严格小于上一层 |
| `material` | `shells` | 无（必填） | 无 | 本层的自定义材料名或 Geant4 NIST 材料名 |
| `colour` | `objects.<物体名>` | 无（可选） | 无 | 可视化 RGB 颜色列表 `[r, g, b]`（无量纲，`0` 至 `1`） |

`shape` 不在支持的三种形状中、椭球壳层半轴或包含关系不符合要求、缺尺寸键、尺寸不是正数、`hole` 不小于盒子横向半尺寸、`inner_radius` 不小于 `outer_radius`，或 `material` 既不在 `materials` 里也不是有效的 NIST 名时，均抛 `ValueError`。

#### `"gdml_import"` 附加键

可以在 `config.json` 中用 `deposit.g4setup.gdml.file` 覆盖装置指定的路径。规划时，RASER 读取最终选定的文件，把原始字节的 SHA-256 记入装置快照的 `gdml.sha256`，并计入沉积节点指纹。这个值由程序计算，无需填写。缺少文件或无法读取时，连 `--dry-run` 也会报错。执行时，程序会再次核对摘要。

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `world_half_size_um` | 无（可选） | `um` | 覆盖非包装世界模式下世界立方体的半边长 |
| `gdml.file` | 无（必填） | 无 | 要导入的 GDML 文件名或路径；只写文件名时在 `components/g4setup/` 下找，规则见 [能量沉积与电离](../core/deposit.md) |
| `gdml.top_volume` | `None` | 无 | 要导入的顶层逻辑体积名，未指定时取 GDML 的世界体积，给出文件中不存在的逻辑体积名时抛 `ValueError` |
| `gdml.validate` | `False` | 无 | 读取时是否校验 GDML schema |
| `gdml.auto_center` | `True` | 无 | 是否把导入内容（各子体，没有时为导入体自己）由 Geant4 给出的包围盒中心放到 `gdml.position_um`，见 [能量沉积与电离](../core/deposit.md) |
| `gdml.position_um` | `[0.0, 0.0, 0.0]` | `um` | 导入几何体的平移向量 `[x, y, z]` |
| `gdml.rotation_xyz` | `[0.0, 0.0, 0.0]` | `degree` | 导入几何体绕 $X$、$Y$、$Z$ 轴的旋转角 |
| `gdml.placement_name` | `"ImportedGDML"` | 无 | 导入几何体的物理体积名称 |
| `visualization` | `{}` | 无 | 导入几何体与器件的可视化样式字典（含 `imported_visible`、`imported_force_wireframe`、`imported_force_solid`、`imported_colour_rgba`、`device_visible`、`hide_device`、`device_force_wireframe`、`device_force_solid`、`device_colour_rgba`） |

### 放射源和束流

#### 公共键

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `name` | 无（可选） | 无 | 信号源名称 |
| `kind` | 无（必填） | 无 | 源类型，取 `"beam"`、`"decay_source"` 或 `"toy_mip"` |
| `description` | 无（可选） | 无 | 信号源文字说明 |

#### `beam` 与 `decay_source` 键

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `par_type` | 无（`beam` 及不含 `nuclides` 的单能 `decay_source` 必填） | 无 | Geant4 粒子名（如 `"e-"`、`"mu-"`、`"pi-"`、`"proton"`、`"alpha"`）或等概率抽样的粒子名列表 |
| `par_energy` | 无（与 `par_type` 同步必填） | `MeV` | 粒子动能，或与 `par_type` 等长的动能列表 |
| `par_randx`, `par_randy` | `0`, `0` | `um` | 加在发射方向向量（$\mathbf{r}_{\text{out}} - \mathbf{r}_{\text{in}}$，单位 `um`）的 $x$、$y$ 分量上的均匀随机偏移半宽 |
| `par_num` | `1` | 无 | 未给 `particles` 时每个事例顺序发射的初级粒子数（正整数；拒绝布尔、非整数或小于 `1`；不能与 `particles` 或 `nuclides` 同时给出，也不能写在 `particles` 子项内，否则抛 `ValueError`） |
| `particles` | 无（可选） | `offset` 为 `um` | 多粒子束团字典列表，每事例同时发射列表中的所有粒子；每项可设平移 `"offset"`（默认 `[0, 0, 0]` `um`）并覆盖 `par_type`、`par_energy`、`par_randx`、`par_randy` |
| `nuclides` | 无（核素衰变 `decay_source` 必填） | 无 | 静止放射性核素 `[Z, A]` 列表，每事例等概率抽取一种核素衰变一次 |
| `par_radius` | `0` | `um` | 垂直于发射轴线的圆形平面衰变源半径；带 `collimator`（规划中，现行代码尚未实现）时圆盘位于准直孔入口面上、圆心在孔轴上 |
| `collimator` | 无（可选） | `length`、`radius`、`outer_side` 为 `um` | （规划中，现行代码尚未实现）准直孔字典 `{"material": <Geant4 NIST 材料名>, "length": <um>, "radius": <孔半径 um>, "outer_side": <外边长 um>}`；出口面中心在世界原点 $z = 0$，准直孔本体在 $z < 0$ 一侧；现行代码不含实体准直孔，省略此键时仅在未设 `par_cone` 时朝全空间 $4\pi$ 各向同性发射（设 `par_cone` 如现行 `decay/Sr90.json` 时将衰变直接产物限制在轴向锥内）；在规划方案中，省略 `collimator` 且不设发射锥时朝全空间各向同性发射 |
| `activity` | 无（可选） | `Bq` | 每种核素每秒的衰变数；Sr-90 与 Y-90 处于长期平衡，两种核素各按该活度衰变 |

#### `toy_mip` 键

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `landau_sampling` | 无（必填） | 无 | 是否按 Landau 分布抽样每段沉积能量；为 `false` 时取固定平均能量损失 |
| `start` | `[l_x / 2, l_y / 2, 0.0]` | `um` | 直线径迹在器件坐标系中的起点 `[x, y, z]` |
| `end` | `[l_x / 2, l_y / 2, l_z]` | `um` | 直线径迹在器件坐标系中的终点 `[x, y, z]` |
| `position_range_um` | 无（可选） | `um` | 起点横向均匀抽样范围 `{"x": [lo, hi], "y": [lo, hi]}`（`x`、`y` 两键均须给出） |
| `direction_sigma_mrad` | 无（可选） | `mrad` | 径迹斜率 $dx/dz$、$dy/dz$ 围绕 `0` 高斯抽样的标准差 `{"x": sigma_x, "y": sigma_y}` |
| `packets` | `ceil(length / maxstep)` | 段 | 单条径迹等分的沉积段数 |

### 激光与吸收系数表

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `description` | 无（可选） | 无 | 激光器型号与参数说明 |
| `tech` | 无（必填） | 无 | 吸收机制，取 `"SPA"`（单光子吸收）或 `"TPA"`（双光子吸收） |
| `direction` | 无（必填） | 无 | 入射面：`"top"`（从 $z = 0$ 沿 $+z$）、`"bottom"`（从 $z = l_z$ 沿 $-z$）或 `"edge"`（从 $x = 0$ 沿 $+x$） |
| `refractionIndex` | 无（必填） | 无 | 器件材料在该波长下的折射率 $n$ |
| `wavelength` | 无（必填） | `nm` | 激光波长（读入后乘以 `1e-3` 转为 `um`） |
| `alpha` | 硅查 `laser/absorption/<material>.txt` 对数插值；碳化硅按器件温度由 4H-SiC 间接吸收模型计算（见 [`core/deposit`](../core/deposit.md) 式 (7a)、(7b)） | `1/m` | 线性吸收系数 $\alpha$ |
| `beta_2` | 无（`"TPA"` 必填） | `m/W` | 双光子吸收系数 $\beta_2$ |
| `temporal_FWHM` | 无（必填） | `s` | 激光脉冲时间半高全宽 $\text{FWHM}_t$ |
| `pulse_energy` | 无（必填） | `J` | 单次激光脉冲能量 $E_{\text{pulse}}$ |
| `spacial_FWHM` | 无（必填） | `um` | 焦点处高斯光斑的空间半高全宽 $\text{FWHM}_{\text{sp}}$ |
| `l_Rayleigh` | 由 `spacial_FWHM`、`refractionIndex` 与 `wavelength` 计算 | `um` | 介质内的瑞利长度 $l_R$ |
| `central_time` | 无（必填） | `s` | 激光脉冲中心到达时刻 $t_c$ |
| `pairs_per_group` | 无（必填） | 对 | 单个载流子群包含的电子-空穴对数上限 |
| `groups` | 无（必填） | 群 | 每种吸收机制划分的最少载流子群数 |
| `fx_rel`, `fy_rel`, `fz_rel` | 无（必填） | 无 | 焦点在器件坐标系中的相对坐标，绝对位置为 `(fx_rel * l_x, fy_rel * l_y, fz_rel * l_z)`（单位 `um`） |

吸收系数表（`laser/absorption/<material>.txt`）是空白分隔的两列文本文件，`#` 开头为注释行：第一列是波长（单位 `nm`），第二列是 `300 K` 下的带间吸收系数（单位 `1/cm`）。

其余参数（世界默认半边长、Geant4 中金刚石与碳化硅的内置密度、放射性衰变寿命阈值、材料平均电离能、Fano 因子、`toy_mip` 的平均线电离率与 Landau 宽度、激光横截面切分的 `4` 环 $\times$ `8` 扇区及光路积分加密步数）全部写死在代码里，组件文件中不能设置：

| 常数名或固定项 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `WORLD_HALF_SIDE` | `25000` | `um` | `src/raser/core/deposit/simulate_deposits.py`，器件、周边物体与源未超出该范围时的 Geant4 世界立方体默认半边长 |
| `EMISSION_BLOCK_DECAYS` | `1000000` | 衰变 | 带准直孔放射源出射分布每块实际送进 Geant4 的衰变数（落在被发射方向内；规划中，现行代码尚未实现） |
| Geant4 `"Diamond"` 密度 | `3.52` | `g/cm^3` | `src/raser/core/deposit/geant4/detector_construction.py`，用碳（`"G4_C"`）构建金刚石探测器材料时的固定密度（PDG 原子与核性质表，diamond） |
| Geant4 `"SiC"` 密度与原子配比 | `3.211`，`50 : 50` | `g/cm^3`, 无量纲 | `src/raser/core/deposit/geant4/detector_construction.py`，构建碳化硅探测器材料时的固定密度与硅、碳原子数配比（4H-SiC 在 300 K 的密度，引自 Ioffe NSM 数据库 <https://www.ioffe.ru/SVA/NSM/Semicond/SiC/basic.html>，原始出处 Gomes de Mesquita (1967)） |
| 放射性衰变时间阈值 | `1.0e60` | `year` | `src/raser/core/deposit/geant4/interaction.py`，传给 `SetTimeThresholdForRadioactiveDecay` 以允许任意长寿命核素衰变 |
| `RADIOACTIVE_DECAY` | `210` | 无量纲 | `src/raser/core/deposit/geant4/nuclide_source.py`，`DecayStackingAction` 识别 `G4RadioactiveDecay` 产物的子过程编号 |
| `PAIR_ENERGY_EV` | `"Si": 3.6`，`"SiC": 7.83`，`"Diamond": 13.1` | `eV` | `src/raser/core/deposit/ionization.py`，各材料产生一对电子-空穴对的平均电离能（硅值是 S. Navas et al. (PDG), *Phys. Rev. D* 110 (2024) 030001, doi:10.1103/PhysRevD.110.030001 第 35.8 节所给 3.65 eV 的近似；碳化硅值引自 A. Gsponer et al., *Nucl. Instrum. Methods Phys. Res. A* 1064 (2024) 169412, doi:10.1016/j.nima.2024.169412；金刚石值引自 T. Shimaoka et al., *Phys. Status Solidi A* 213 (2016) 2629, doi:10.1002/pssa.201600195） |
| `FANO_FACTOR` | `"Si": 0.115`，`"SiC": 0.128`，`"Diamond": 0.382` | 无量纲 | `src/raser/core/deposit/ionization.py`，各材料电离对数涨落的 Fano 因子（硅值引自 K. Ramanathan, N. Kurinsky, *Phys. Rev. D* 102 (2020) 063026, doi:10.1103/PhysRevD.102.063026；碳化硅值引自 S. K. Chaudhuri, K. J. Zavalla, K. C. Mandal, *Appl. Phys. Lett.* 102 (2013) 031109, doi:10.1063/1.4776703；金刚石值引自 Shimaoka et al.，同上） |
| `PAIRS_PER_UM` | `"Si": 80.0`，`"SiC": 55.0` | `对/um` | `src/raser/core/deposit/mip_track.py`，`toy_mip` 模式下单位径迹长度产生的平均电子-空穴对数（硅值见 PDG 第 35.8 节与 H. Bichsel, *Rev. Mod. Phys.* 60 (1988) 663, doi:10.1103/RevModPhys.60.663；碳化硅值按 7.83 eV 与 MIP 能损换算） |
| `LANDAU_WIDTH_MEV_PER_UM` | `"Si": 1.78e-5`，`"SiC": 2.46e-5` | `MeV/um` | `src/raser/core/deposit/mip_track.py`，`toy_mip` 模式下单位径迹长度沉积能量 Landau 抽样的宽度参数，按 PDG 第 34 章 $\xi = (K/2)\langle Z/A\rangle\rho x/\beta^2$（$\beta = 1$）算出（见 [`core/deposit`](../core/deposit.md#toy-mip-径迹)） |
| 光子能量常数 $h$, $c$ | `6.626e-34`, `2.998e8` | `J s`, `m/s` | `src/raser/core/deposit/laser.py`，计算单光子能量 $h c / \lambda$ 使用的普朗克常数与光速 |
| 激光光路积分步数倍数 | `50` | 步 | `src/raser/core/deposit/laser.py`，沿光路长度除以最小特征尺度 $\min(L, l_R, 10^6/\alpha)$ 后的积分细分倍数 |
| `rings`, `sectors` | `4`, `8` | 环, 扇区 | `src/raser/core/deposit/laser.py`，激光横截面等份额切分的同心环数与方位角扇区数（每层共 `32` 群） |

## 读进程序以后怎么用

### Geant4 装置构建与坐标变换（`simulate_deposits.py`、`geant4/`）

1. **合并装置与源配置**。`read_g4setup` 加载脚本与其 SHA-256，`g4_configuration` 使用装置的世界坐标及源组件粒子参数。
2. **计算世界尺寸并搭建几何（`world_half_side`、`GeneralDetectorConstruction`、`GDMLDetectorConstruction`）**：
   - `world_half_side` 以 `along_beam` 一列的中点 $(0, 0, L_{\text{col}}/2)$ 为世界立方体中心，求一列总长的一半 $L_{\text{col}}/2$、所有项的横向半尺寸加 `offset` 以及源圆盘半径 `par_radius` 的最大延伸距离 `reach`（`um`）：若 $\text{reach} \le 25000\ \mu\text{m}$，世界立方体半边长取 $25000\ \mu\text{m}$，否则取 $2 \times \text{reach}$。
   - 装置从世界原点沿 +z 累加 `along_beam`。敏感体与金属共用 [局部到世界变换](../core/deposit.md)。
   - `GeneralDetectorConstruction` 按 `materials` 建出自定义材料（可用原子数份额、质量分数或 NIST 克隆定义组成；`materials` 中定义的名字和以 `"G4_"` 开头的 NIST 材料名只用于 `objects` 的 `material`，器件的 `material` 只取 `"Si"`、`"SiC"`、`"Diamond"`），并按 `along_beam` 依次在世界体中放置各槽位器件与引用的 `objects` 物体；每个物体在 $z$ 上占据 $[z_i, z_i + d_i]$（`"box"` 取 `size[2]`，`"tube"` 取 `length`，`"ellipsoids"` 取最外层的 $2c$），横向中心位于 `offset`。当 `"box"` 物体给出 `hole` 时，用 `G4SubtractionSolid` 从长方体中心沿 $z$ 轴减去半径为 `hole`（`um`）的贯穿圆柱孔；`"tube"` 物体用 `G4Tubs` 按 `inner_radius`（缺省 `0`）、`outer_radius` 与 `length`（`um`）构建。`"ellipsoids"` 物体使用同心嵌套的 `G4Ellipsoid` 体积。若 `geant4_model == "gdml_import"`，则改由 `GDMLDetectorConstruction` 导入 `gdml.file` 指定的外部 GDML 几何（不用 `along_beam`）。
3. 源的局部 +z 从 `at` 指向 `towards`。局部 +x 取世界 +x 在横截面上的投影，接近平行时取世界 +y 的投影，局部 +y 由右手规则确定。每粒子偏移、束流发散、核素源发射圆盘及准直锥采用这一坐标系。规划中带 `collimator` 使用出口面坐标时（现行代码尚未实现），`at` 表示出口中心。单槽位 `toy_mip` 省略两点时使用器件局部径迹。显式放置时沿世界射线发射，不可同时设 `start`、`end` 或 `position_range_um`。
4. **步长限制、能量窗口筛选与坐标平移（`GeneralSteppingAction`, `GeneralEventAction`, `GeneralG4Interaction`）**：粒子在槽位有源层逻辑体内的单步长度受 `maxstep`（`um`）限制，每一步记下中点位置 $\frac{1}{2}(\mathbf{r}_{\text{in}} + \mathbf{r}_{\text{out}})$、起点位置 $\mathbf{r}_{\text{in}}$（`um`）、全局时刻（`s`）、沉积能量（`MeV`）以及轨迹号 `track_id`、父轨迹号 `parent_id` 与 PDG 编码 `pdg`；写沉积文件时，`deposits.py` 只保留沉积能量大于 $0$ 的步。单个事例按各槽位能量窗 `windows`、逻辑式 `require` 与时间窗 `coincidence_window_ns` 判定是否记录（见 [能量沉积与电离](../core/deposit.md#多器件的记录条件)，被记录的事例保留所有槽位的沉积步）。Geant4 运行结束后，`GeneralG4Interaction` 将每一步的中点和起点从 Geant4 世界坐标按所在槽位的 `facing`、`offset` 与三个转角逆变换到该槽位器件自己的器件坐标（原点在器件前表面一角，有源层范围 $x \in [0, l_x]$、$y \in [0, l_y]$、$z \in [0, l_z]$ `um`），沉积文件的探测器名写槽位名（单器件为 `"Device"`）。

### 放射源、束流与电离对转化（`nuclide_source.py`、`primary_generator_action.py`、`mip_track.py`、`ionization.py`）

1. **放射性核素衰变源（`kind == "decay_source"` 且含 `nuclides`）**：`NuclideGeneratorAction` 在每个事例中等概率选取 `nuclides` 列表中的一种核素 $[Z, A]$，在垂直于发射轴、半径为 `par_radius`（`um`）的圆盘上均匀抽样静止衰变点，由 Geant4 `G4RadioactiveDecayPhysics` 模拟衰变；`DecayStackingAction` 将衰变留下的基态反冲核（子类型为 `generic` 的离子）直接截断（`fKill`），处于激发能级的反冲核（如 Am-241 衰变留下的 Np-237）停在原地退激，$\alpha$ 粒子（子类型 `static`）照常输运；衰变直接发出的粒子全局起始时刻归零（`0.0 s`），退激发出的保留相对衰变的延迟。**现行代码行为**：目前尚未实现 `collimator`、`emission.h5` 与 `emission_probability`，全部核素源直接进入实验模拟（不带 `par_cone` 时在全空间 $4\pi$ 各向同性发射，带 `par_cone` 如现行 `decay/Sr90` 的 `par_cone = 15` 度时将衰变直接发出的粒子限制在轴向锥内），沉积文件 `deposit.h5` 写入属性 `generated_fraction`（无锥源为 `1.0`，带 `par_cone` 的核素源为 $(1 - \cos(\texttt{par\_cone})) / 2$）。**规划中的准直孔与出射分布路径（现行代码尚未实现）**：该规划方案不再在源组件中另设实验发射角，因此不带 `collimator` 时，源在全空间 $4\pi$ 各向同性发射并直接进入实验模拟，沉积文件属性记 `emission_probability = 1.0`。带 `collimator` 时，准直孔本体建在 $z \in [-L, 0]$、入口圆盘中心位于 $(0, 0, -L)$（装置中各 `gap` 从准直孔出口面 $z = 0$ 算起），程序仅发射在材料内直线长度 $\ell(\mathbf{r}_0, \hat{\mathbf{d}}) \le R_{\text{CSDA}}(E_{\max})$ 的方向（$E_{\max}$ 取源中各核素 $\beta$ 谱端点能量中最大的一个；占全空间比例写作 `emission.h5` 属性 `generated_fraction`），电子在孔壁材料中实行射程截断（见 [`core/deposit`](../core/deposit.md#放射源) 式 (23)），并在出口面 $z = 0$ 记录非中微子粒子写入按块缓存的出射分布资产 `./<源名>/emission/<节点号>/emission.h5`（每块实际送进 Geant4 的衰变数固定为 `EMISSION_BLOCK_DECAYS = 1000000`，对应的全空间衰变数为 `decays = EMISSION_BLOCK_DECAYS / generated_fraction`；第 `0` 块另跑前半球对照检验写入 `node.json` 的 `emission_check`）。各实验的 `deposit` 从出口面 $z = 0$ 逐衰变发射出射分布里的粒子，并将出射概率写入沉积文件属性 `emission_probability`（用到多块时取所用各块的 $\sum\texttt{emitted} / \sum\texttt{decays}$）：
   $$\varepsilon = \frac{\texttt{emitted}}{\texttt{decays}} \tag{3}$$
   其中 $\varepsilon$ 为无量纲出射概率，`emitted` 为穿过出口面的衰变数，`decays` 为本块对应的全空间衰变数（`EMISSION_BLOCK_DECAYS / generated_fraction`；详见 [`core/deposit`](../core/deposit.md#放射源)）。不含 `nuclides` 而给出 `par_type`、`par_energy` 的衰变源按下面粒子束流方式发射单能粒子，不生成出射分布。
2. **粒子束流（`kind == "beam"`）**：`GeneralPrimaryGeneratorAction` 在每个事例中同时发射 `particles` 列表中的所有粒子；未给 `particles` 时，按正整数 `par_num`（缺省 `1`）顺序创建同一事例内的 `par_num` 个初级顶点，每个初级粒子的起始时刻均为 `0 s`：对每个粒子从本事例独立随机流抽取横向均匀偏移 $\Delta x \sim \mathcal{U}(-\text{par\_randx}, \text{par\_randx})$、$\Delta y \sim \mathcal{U}(-\text{par\_randy}, \text{par\_randy})$（`um`），沿源的局部横向平面两个方向加到方向向量 `par_out - par_in` 上（若 `par_type` 与 `par_energy` 为等长列表，每个粒子各自等概率抽取其中一种粒子与对应动能），从 `par_in + offset`（`um`）发射。
3. **直线最小电离径迹（`kind == "toy_mip"`）**：`mip_deposits` 不启动 Geant4。单槽位配置要求 `rotation_x` 和 `rotation_y` 均为零，并在器件坐标系中确定径迹起点 $\mathbf{r}_{\text{start}}$（默认 $[l_x/2, l_y/2, 0.0]$ `um`；若给 `position_range_um` 则从 `stream("toy_mip")` 在区间内均匀抽样 $x_0, y_0$）和终点 $\mathbf{r}_{\text{end}}$（默认 $[l_x/2, l_y/2, l_z]$ `um`；若给 `direction_sigma_mrad` 则按 $\mathcal{N}(0, (\sigma_{\text{mrad}}\times 10^{-3})^2)$ 抽取斜率 $s_x, s_y$，并只要抽样过起点或斜率就令 $x_{\text{end}} = x_{\text{start}} + s_x(z_{\text{end}} - z_{\text{start}})$、$y_{\text{end}} = y_{\text{start}} + s_y(z_{\text{end}} - z_{\text{start}})$）。只有径迹在有源盒 $x \in [0, l_x]$、$y \in [0, l_y]$、$z \in [0, l_z]$ 内的一段沉积：把起点到终点的线段裁到盒内，裁后两端的距离为盒内长度 $L$（`um`）；盒内没有长度时这条径迹没有沉积段。将 $L$ 等分为 $N_{\text{pkt}}$ 段（给定 `packets` 时取 `int(packets)`，否则取 $\lceil L / \text{maxstep} \rceil$），每段长 $\Delta s = L / N_{\text{pkt}}$（`um`），平均沉积能量为 $\bar{E}_{\text{seg}} = \text{PAIRS\_PER\_UM}[\text{material}] \times \varepsilon_{\text{pair}} \times 10^{-6} \times \Delta s$（`MeV`）。其中 $\varepsilon_{\text{pair}}$ 为材料平均电离能 `PAIR_ENERGY_EV[material]`（`eV`，见式 (4)）。当 `landau_sampling` 为 `true` 时，每段能量从 `stream("toy_mip")` 按 $\max(0.0,\, \text{Landau}(\bar{E}_{\text{seg}},\, w_{\text{Landau}}\Delta s))$ 抽样，$w_{\text{Landau}}$ 为单位径迹长度的 Landau 宽度 `LANDAU_WIDTH_MEV_PER_UM[material]`（`MeV/um`）；为 `false` 时固定取 $\bar{E}_{\text{seg}}$。所有沉积段的产生时刻均设为 `0.0 s`。
4. **电离对数转化（`ionized_pairs`）**：Geant4 和 `toy_mip` 得到的每步沉积能量 $E_k$（`MeV`）在 `ionized_pairs(event, material, fano=True)` 中除以材料平均电离能转化为平均电子-空穴对数 $\bar{N}_k$：
   $$\bar{N}_k = \frac{E_k}{\varepsilon_{\text{pair}} \times 10^{-6}}, \qquad N_k = \begin{cases} \max\!\left(0.0,\, \mathcal{N}\bigl(\bar{N}_k,\, F\,\bar{N}_k\bigr)\right), & \text{fano} = \text{True} \\ \bar{N}_k, & \text{fano} = \text{False} \end{cases} \tag{4}$$
   其中：
   - $E_k$：第 $k$ 个沉积步的沉积能量，`MeV`；
   - $\varepsilon_{\text{pair}}$：材料平均电离能 `PAIR_ENERGY_EV[material]`，`eV`；
   - $F$：材料 Fano 因子 `FANO_FACTOR[material]`（无量纲）；
   - $\bar{N}_k$、$N_k$：平均与最终写入 `pairs` 的电子-空穴对数，对；开启 Fano 抽样时，事例 `event.event` 从独立随机流 `stream(f"ionization/{event.event}")` 抽取高斯随机数。

### 激光吸收与载流子群切分（`laser.py`）

1. **吸收系数与高斯光束包络（`absorption_coefficient`、`LaserInjection`）**：`LaserInjection` 将输入的 `wavelength`（`nm`）乘以 $10^{-3}$ 换为波长 $\lambda$（`um`）。若激光文件未给 `alpha`（`1/m`），`absorption_coefficient` 读取 `laser/absorption/<material>.txt`，在相邻波长间对吸收系数的自然对数做线性插值并乘以 `100.0` 换为 `1/m`（波长大于表上限时取 `0.0`，小于表下限时抛出 `ValueError`）。焦点光斑束腰半径 $w_0$、介质内瑞利长度 $l_R$（未给 `l_Rayleigh` 时）以及沿光路距离 $s$（`um`）处的光斑半径平方 $w^2(s)$ 为：
   $$w_0 = \frac{\text{FWHM}_{\text{sp}}}{\sqrt{2\ln 2}}, \qquad l_R = \frac{\pi w_0^2 n}{\lambda}, \qquad w^2(s) = w_0^2\!\left[1 + \left(\frac{s - s_{\text{focus}}}{l_R}\right)^2\right] \tag{5}$$
   其中：
   - $\text{FWHM}_{\text{sp}}$：焦点处光斑空间半高全宽 `spacial_FWHM`，`um`；
   - $w_0$、$w(s)$：焦点处束腰半径与光路位置 $s$ 处的光斑半径，`um`；
   - $n$：折射率 `refractionIndex`（无量纲）；
   - $\lambda$：激光波长，`um`；
   - $l_R$：介质内瑞利长度 `l_Rayleigh`，`um`；
   - $s_{\text{focus}}$：焦点沿光束传播方向距入射面的距离，`um`（`"top"` 入射为 $z_{\text{focus}}$，`"bottom"` 入射为 $l_z - z_{\text{focus}}$，`"edge"` 入射为 $x_{\text{focus}}$，其中绝对焦点坐标 $(x_{\text{focus}}, y_{\text{focus}}, z_{\text{focus}}) = (\text{fx\_rel}\cdot l_x,\, \text{fy\_rel}\cdot l_y,\, \text{fz\_rel}\cdot l_z)$ 直接位于器件坐标系内）。
2. **单光子与双光子吸收线密度（`LaserInjection.__init__`）**：单光子能量为 $E_{\text{ph}} = h c / (\lambda \times 10^{-6})$（`J`），单脉冲总光子数为 $N_{\text{ph}} = E_{\text{pulse}} / E_{\text{ph}}$。沿光路在位置 $s$（`um`）处单位长度（每米）经横截面积分产生的电子-空穴对数分别为：
   - 当 $\alpha \ne 0$ 时，计入单光子吸收（横向分布正比于 $\exp(-2r^2/w^2)$，时间展宽为 $\text{FWHM}_t$）：
     $$\left(\frac{dN}{ds_{\text{m}}}\right)_{\text{SPA}} = \alpha\,N_{\text{ph}}\,\exp\!\left(-\alpha\,s \times 10^{-6}\right) \tag{6}$$
   - 当 `tech == "TPA"` 时，额外计入双光子吸收（横向分布正比于 $\exp(-4r^2/w^2)$，时间展宽为 $\text{FWHM}_t / \sqrt{2}$）：
     $$\left(\frac{dN}{ds_{\text{m}}}\right)_{\text{TPA}} = \frac{\beta_2\,E_{\text{pulse}}^2\,\exp\!\left(-2\alpha\,s \times 10^{-6}\right)}{2\,E_{\text{ph}}\,\pi\,w^2(s)\times 10^{-12}}\sqrt{\frac{2\ln 2}{\pi}}\,\frac{1}{\text{FWHM}_t} \tag{7}$$
   其中：
   - $(dN/ds_{\text{m}})_{\text{SPA}}$、$(dN/ds_{\text{m}})_{\text{TPA}}$：单光子与双光子吸收在光路位置 $s$ 处每米产生的电子-空穴对数，$\text{m}^{-1}$；
   - $\alpha$：线性吸收系数 `alpha`，`1/m`；
   - $\beta_2$：双光子吸收系数 `beta_2`，`m/W`；
   - $E_{\text{pulse}}$：单脉冲能量 `pulse_energy`，`J`；
   - $E_{\text{ph}}$：单光子能量，`J`；
   - $\text{FWHM}_t$：激光脉冲时间半高全宽 `temporal_FWHM`，`s`。
3. **等份额网格切分与沉积写出（`_add_groups`、`laser_deposits`）**：对每种生效的吸收机制，沿器件内光路总长 $L$（`"top"`、`"bottom"` 为 $l_z$，`"edge"` 为 $l_x$，单位 `um`）取 $\lceil 50 L / \min(L, l_R, 10^6/\alpha) \rceil + 1$ 个采样点梯形积分得到累积对数曲线与总对数 $N_{\text{tot}}$。将横截面按 `4` 个等载流子份额同心环（无量纲归一化半径 $\rho_r = \sqrt{-\ln(1 - (r + 0.5)/4)/k}$，$r = 0, 1, 2, 3$，单光子 $k=2$，双光子 $k=4$）和 `8` 个等角扇区（$\phi_m = (m + 0.5)\pi/4$，$m = 0, \dots, 7$）切分为 `32` 个横截面单元，沿光路按等份额切分为 $N_{\text{slab}} = \lceil \max(N_{\text{tot}} / \text{pairs\_per\_group},\, \text{groups}) / 32 \rceil$ 层。每个单元中心放置一个携带 $N_{\text{tot}} / (32 N_{\text{slab}})$ 对电子-空穴的载流子群，产生时刻为 `central_time`（`s`），落在器件横向边界外的群被舍弃。`laser_deposits` 将所有群封装为事例 `0` 的 `Deposits`（每群沉积能量按 $N_{\text{group}}\,\varepsilon_{\text{pair}}\times 10^{-6}\ \text{MeV}$ 写入）。

## 库里有哪些组件

### 库中 Geant4 装置

| 组件名称 | 说明 | 出处 | 适用的器件或实验 |
| --- | --- | --- | --- |
| `device_alone` | 器件单独放在真空（`"G4_Galactic"`）中，源（`decay/Sr90`）在器件前表面上游 `17 mm`，`maxstep = 2 um` | `description`：`The device alone in vacuum` | [`deposit`](../stages/deposit.md)、[`signal`](../bench/signal.md)、[`bmos`](../apps/bmos.md) 默认装置 |
| `pcb_readout_gdml` | 导入外部 `pcb_readout.gdml`（仓库不带，使用者自备并放进项目的 `components/g4setup/`，或在 `gdml.file` 写它的路径）的 PCB 读出板装置（`"geant4_model": "gdml_import"`），源 `decay/Sr90` | 文件文档字符串：`The readout board of the PCB, imported from pcb_readout.gdml` | [`signal`](../bench/signal.md) |
| `head_phantom` | `G4_Galactic` 真空中的双层椭球头模，前后各三层追踪器，末端为量能器槽位。源为 `beam/proton_field`，`maxstep = 200 um` | 简化的 FORBILD 头模 | 六层 `pCT_tracker` 的头模几何 |
| `target_chamber` | 真空（`"G4_Galactic"`）中源 `fusion/pB11_alpha` 在器件前表面上游 `1000000 um`（1 m），`maxstep = 2 um` | 文件文档字符串：飞行距离 1 m 是假设（Giuffrida et al., PRE 101 (2020) 013204，doi:[10.1103/PhysRevE.101.013204](https://doi.org/10.1103/PhysRevE.101.013204)） | [`hbf`](../apps/hbf.md) |
| `telescope` | 真空（`"G4_Galactic"`）中沿束流排布 8 个槽位 `ref1`、`ref2`、`ref3`、`dut1`、`dut2`、`ref4`、`ref5`、`ref6`，源后隔 `260 mm` 是第一层，此后每层与前一层背面相隔 `40 mm`，`rotation_z` 都为 `0`，`maxstep = 2 um` | 文件文档字符串 | [`telescope`](../bench/telescope.md) 默认装置 |
| `time_resolution` | `along_beam` 沿束流依次放置 `Al`（`10 um`）、参考硅器件（槽位 `ref`）、上层开孔板 `pcb1`（`1500 um`）、被测器件（槽位 `dut`）与下层开孔板 `pcb2`（`1500 um`），间隔依次为 `1990`、`0`、`500 um`（见 [`timeres`](../bench/timeres.md)），源 `decay/Sr90` | 文件文档字符串：`The setup of the time-resolution experiment: a reference silicon device and boards` | [`timeres`](../bench/timeres.md) 默认装置 |

为 `head_phantom` 提供 `front1`、`front2`、`front3`、`rear1`、`rear2`、`rear3` 和 `calorimeter` 七个槽位的器件。源到 `front1` 前表面为 `5000 mm`。每组三层追踪器的层间净距为 `49.6 mm`，`front3` 到头模、头模到 `rear1`、`rear3` 到 `calorimeter` 的净距均为 `20 mm`。头模外层 `skull_water` 的半轴为 `[120000, 125000, 96000] um`，密度为 `1.80 g/cm³`。内层 `brain_water` 的半轴为 `[114000, 119000, 90000] um`，密度为 `1.05 g/cm³`。两层均克隆 `G4_WATER`，沿中心轴的颅骨及脑组织总弦长分别为 `12 mm` 和 `180 mm`。

复现 [Su 等](https://doi.org/10.1063/1.5135105) 的 α 入射时，使用真空通用槽位与 `Su2020-Diamond`。从源到器件外表面的间隔约为 10000 µm，令 `facing: "downstream"` 使顶电极朝向入射粒子，并选 `decay/Am241`。确定性损能对照可用 5.486 MeV 的单能 α 束。

### 库中放射源和束流

| 分类 | 组件名称 | 说明 | 出处 | 适用的器件或实验 |
| --- | --- | --- | --- | --- |
| 粒子束流（`beam`） | `beam/electron` | `1000.0 MeV` 电子束（`"e-"`，`par_randx = par_randy = 0`） | 未注明 | |
| 粒子束流（`beam`） | `beam/muon` | `1000.0 MeV` $\mu^-$ 束（`"mu-"`，`par_randx = par_randy = 0`） | 未注明 | |
| 粒子束流（`beam`） | `beam/pion` | `1000.0 MeV` $\pi^-$ 束（`"pi-"`，`par_randx = par_randy = 0`） | 未注明 | |
| 粒子束流（`beam`） | `beam/proton` | `1000.0 MeV` 质子束（`"proton"`，`par_randx = par_randy = 0`） | 未注明 | [`signal`](../bench/signal.md) 质子束流测试 |
| 粒子束流（`beam`） | `beam/proton_3GeV_spread` | `3000 MeV` 质子束，横向瞄准展宽半宽 `par_randx = par_randy = 728.6 um` | `description`：`3 GeV protons whose directions spread uniformly by up to 300/7000 = 0.0429 along x and along y...` | 配合 `device_alone` 的 `3 GeV` 展宽质子束测试 |
| 粒子束流（`beam`） | `beam/proton_field` | `200 MeV` 质子束，横向瞄准展宽半宽为 `par_randx = 40498 um`、`par_randy = 161049 um` | 按 `head_phantom` 中六层 `pCT_tracker` 的有效面选取，在直线传播下，束流的横向包络到 `rear3` 背面仍位于有效面内 | `head_phantom` 默认源 |
| 放射源（`decay`） | `decay/Am241` | $^{241}\text{Am}$（`[95, 241]`）静止衰变 $\alpha$ 源，`par_radius = 0`，衰变直接发出的粒子在轴向 `par_cone = 1` 度锥内各向同性发出，Np-237 退激发出的粒子不受此锥限制、在全空间各向同性 | `description`：`Am-241 alpha source: every event is one decay of Am-241 at rest, at a point; what the decay emits goes isotropically within 1 degree of the axis` | [`signal`](../bench/signal.md) $\alpha$ 源测试 |
| 放射源（`decay`） | `decay/Sr90` | $^{90}\text{Sr}$（`[38, 90]`）与 $^{90}\text{Y}$（`[39, 90]`）等概率静止衰变 $\beta$ 源；现行组件 `decay/Sr90.json` 使用 `par_radius = 2500 um`、`par_cone = 15` 度（不含 `collimator`），`activity = 3.7e7` Bq，取 Sr-90 $\beta$ 源常见标称值 $37\ \text{MBq}$（$1\ \text{mCi}$；同一标称值见 arXiv:2112.07633 与 arXiv:2406.08144），Sr-90 与 Y-90 各按此衰变（组里实物源记录为 base 库 `content/equipment/Sr90-1.md`，$5.44 \times 10^{7}\ \text{Bq}$，2021-03-01，此处取标称值）；规划设计为 `par_radius = 0` 配铜（`"G4_Cu"`）准直孔（`length = 3000 um`、`radius = 500 um`、`outer_side = 8000 um`，常用铜准直孔尺寸，实际使用的源以实物为准；准直孔路径规划中，现行代码尚未实现） | 现行 `description`：`Sr-90 beta source: every event is one decay, of Sr-90 or of its daughter Y-90 with the same chance, on a disk 5 mm across; what the decay emits goes isotropically within 15 degrees of the axis; activity is the decays per second of each nuclide, ...`（规划准直孔版 `description`：`... at the entrance of a 3 mm copper collimator with a 1 mm bore`） | [`deposit`](../stages/deposit.md)、[`signal`](../bench/signal.md)、[`timeres`](../bench/timeres.md) 装置写明的源 |
| 粒子束流（`beam`） | `fusion/pB11_alpha` | $T_p = 0.675\ \text{MeV}$（$^{12}\text{C}^*$ $16.576\ \text{MeV}$ $2^-$ 共振，Kelley et al., *Nucl. Phys. A* 968 (2017) 71, Table 12.19；Becker et al., *Z. Phys. A* 327 (1987) 341）的 p + $^{11}\text{B}$ → 3α 的 α，`par_type` 与 `par_energy` 各列 `200` 个等概率候选条目供每事例均匀抽取一颗 `"alpha"`（实验室系 $4\pi$ 全立体角积分能量 `0.0609` 至 `6.3229 MeV`），由 `raser_app.hbf.spectrum` 的 `alpha_energies(0.675, 200, 1000000, 1)`（依次为质子动能 $\text{MeV}$、分位点数、反应抽样数、随机种子）算出：经 $^{8}\text{Be}$ 2⁺（$3.03 \pm 0.01\ \text{MeV}$，宽 $1.513 \pm 0.015\ \text{MeV}$，Tilley et al., *Nucl. Phys. A* 745 (2004) 155, Table 8.9）的级联衰变，不含宇称禁戒的 α0、各向同性（未计 $\ell = 3$ 角关联，Stave et al., *Phys. Lett. B* 696 (2011) 26），质量取 AME2020（Wang et al., *Chin. Phys. C* 45 (2021) 030003）与 CODATA 2018；`par_randx = par_randy = 400 um` | `description` | [`hbf`](../apps/hbf.md) |
| 直线 MIP（`toy`） | `toy/MIP` | 穿过器件中心的直线最小电离径迹，`landau_sampling = true` | `description`：`Straight toy MIP through the active sensor volume with Landau and Fano fluctuations.` | 任意硅或碳化硅器件快速直线 MIP 测试 |
| 直线 MIP（`toy`） | `toy/MIP_pixel_edge` | 从 `[600.0, 450.0, 0.0]` 到 `[600.0, 450.0, 300.0] um` 的 `50` 段直线 MIP，`landau_sampling = true` | `description`：`Straight toy MIP crossing a pixel boundary.` | 固定垂直径迹 `(600, 450, 0 → 300) µm` 的几何夹具，贯穿全厚度需 `l_x > 600 µm`、`l_y > 450 µm`、`l_z = 300 µm`（厚度更薄时仅部分截断、横向更小时整条径迹在器件外；仅当像素边界恰落在 `x=600 µm` 或 `y=450 µm` 时才位于像素边缘，如 `300 µm` 间距像素阵列） |
| 直线 MIP（`toy`） | `toy/MIP_pixel_edge_fast` | 从 `[600.0, 450.0, 0.0]` 到 `[600.0, 450.0, 300.0] um` 的 `5` 段直线 MIP，`landau_sampling = false` | `description`：`Low-statistics toy MIP crossing a pixel boundary for field-shape checks.` | 固定垂直径迹 `(600, 450, 0 → 300) µm` 的几何夹具，贯穿全厚度需 `l_x > 600 µm`、`l_y > 450 µm`、`l_z = 300 µm`（厚度更薄时仅部分截断、横向更小时整条径迹在器件外；仅当像素边界恰落在 `x=600 µm` 或 `y=450 µm` 时才位于像素边缘，如 `300 µm` 间距像素阵列） |
| 直线 MIP（`toy`） | `toy/MIP_strip_edge` | 深度 `0.0` 至 `65.0 um`、起点 $x \in [150.0, 270.0]\ \mu\text{m}$、$y = 270.0\ \mu\text{m}$、$x$ 向斜率标准差 `10.0 mrad` 的直线 MIP，`landau_sampling = true` | `description`：`Straight toy MIP crossing a strip boundary.` | `SiC_DC-RSD_strip`（$65.0\ \mu\text{m}$ 厚条形边界测试） |
| 粒子束流（`beam`） | `beam/electron_5GeV_spread` | `5000 MeV` 电子束（`"e-"`），横向瞄准展宽半宽 `par_randx = par_randy = 390 um`，在 `telescope` 装置里是 $\pm 1.5\ \text{mrad}$ 的方向展宽 | `telescope` 束流设置（$260\ \text{mm}$ 距离处 $\pm 390\ \mu\text{m}$，对应 $\pm 1.5\ \text{mrad}$） | [`telescope`](../bench/telescope.md) 默认源 |
| 直线 MIP（`toy`） | `toy/MIP_telescope` | 从源所在世界原点沿 $+z$ 出发穿过全部槽位的直线 MIP，斜率标准差 $x$、$y$ 各 `1.0 mrad`，`landau_sampling = false` | 新增 | [`telescope`](../bench/telescope.md) 快速跑法 |
| 束团源（`bmos`） | `bunch` | 每事例同时发射 3 个 `80 MeV` 质子，`offset` 分别为 `[-1, 1, 0]`、`[0, 1, 0]`、`[1, 1, 0] um` | `description`：`A bunch of three 80 MeV protons side by side, 1 um apart along x and 1 um off the axis along y` | [`bmos`](../apps/bmos.md) 默认源 |

### 库中激光与吸收系数表

| 类别 | 组件名称 | 说明 | 出处 | 适用的器件或实验 |
| --- | --- | --- | --- | --- |
| 单光子硅（`Si`） | `LA01IR_edge_Si` | `"SPA"`，`1064 nm` 侧面（`"edge"`）入射，脉宽 `350 ps`，光斑 `11 um`，脉冲能量 `1.8e-13 J` | `description`：Particulars LA-01 IR FC（`1064 nm`）扫描 TCT 激光器参数 | 硅器件侧面 [`tct`](../bench/tct.md)（如 `HPK-Si-PiN`） |
| 单光子硅（`Si`） | `LA01IR_top_Si` | `"SPA"`，`1064 nm` 顶面（`"top"`）入射，脉宽 `350 ps`，光斑 `11 um`，脉冲能量 `1.8e-13 J` | `description`：Particulars LA-01 IR FC（`1064 nm`）扫描 TCT 激光器参数 | [`tct`](../bench/tct.md) 默认激光组件（如 `HPK-Si-PiN`） |
| 单光子硅（`Si`） | `LA01R_bottom_Si` | `"SPA"`，`660 nm` 底面（`"bottom"`）入射，脉宽 `350 ps`，光斑 `8 um`，脉冲能量 `7.2e-14 J` | `description`：Particulars LA-01 R FC（`660 nm`）扫描 TCT 激光器参数 | 硅器件底面 [`tct`](../bench/tct.md) |
| 单光子硅（`Si`） | `LA01R_top_Si` | `"SPA"`，`660 nm` 顶面（`"top"`）入射，脉宽 `350 ps`，光斑 `8 um`，脉冲能量 `7.2e-14 J` | `description`：Particulars LA-01 R FC（`660 nm`）扫描 TCT 激光器参数 | 硅器件顶面 [`tct`](../bench/tct.md) |
| 单光子碳化硅（`SiC`） | `PIL037_edge_SiC` | `"SPA"`，`375 nm` 侧面（`"edge"`）入射，$\alpha$ 由 4H-SiC 吸收模型计算（$300\ \text{K}$ 时 $905\ \text{m}^{-1}$），脉宽 `60 ps`，光斑 `20 um`，脉冲能量 `1.23e-12 J` | `description`：NKT Photonics PILAS PIL037（`375 nm`）数据手册 | 碳化硅器件侧面 [`tct`](../bench/tct.md)（如 `NJU-PiN`） |
| 单光子碳化硅（`SiC`） | `PIL037_top_SiC` | `"SPA"`，`375 nm` 顶面（`"top"`）入射，$\alpha$ 由 4H-SiC 吸收模型计算（$300\ \text{K}$ 时 $905\ \text{m}^{-1}$），脉宽 `60 ps`，光斑 `20 um`，脉冲能量 `1.23e-12 J` | `description`：NKT Photonics PILAS PIL037（`375 nm`）数据手册 | 碳化硅器件顶面 [`tct`](../bench/tct.md) 与 [`signal`](../bench/signal.md)（如 `NJU-PiN`） |
| 双光子硅（`Si`） | `TPA1550_edge_Si` | `"TPA"`，`1550 nm` 侧面（`"edge"`）入射，$\beta_2 = 1.5\times 10^{-11}\ \text{m/W}$，脉宽 `430 fs`，光斑 `1.448 um`，$l_R = 10.73\ \mu\text{m}$，脉冲能量 `5e-11 J` | `description`：TPA-TCT `1550 nm` 飞秒光纤激光器（`arXiv:2412.09017` 第 2.1 节） | 硅器件侧面双光子 [`tct`](../bench/tct.md) |
| 双光子硅（`Si`） | `TPA1550_top_Si` | `"TPA"`，`1550 nm` 顶面（`"top"`）入射，$\beta_2 = 1.5\times 10^{-11}\ \text{m/W}$，脉宽 `430 fs`，光斑 `1.448 um`，$l_R = 10.73\ \mu\text{m}$，脉冲能量 `1.5e-12 J` | `description`：TPA-TCT `1550 nm` 飞秒光纤激光器（`arXiv:2412.09017` 第 2.1 节） | 硅器件顶面双光子 [`tct`](../bench/tct.md) |
| 吸收系数表（`laser/absorption/`） | `Si.txt` | `300 K` 本征硅在波长 `250 nm` 至 `1450 nm` 的带间吸收系数（`1/cm`） | 文件头注释：M. A. Green, *Sol. Energy Mater. Sol. Cells* 92 (2008) 1305, Table 1（doi:10.1016/j.solmat.2008.06.009） | 未显式指定 `alpha` 的硅（`"Si"`）器件激光模拟 |
