# 器件模型（`core/device`）

`src/raser/core/device/` 从 [探测器组件](../components/device.md) 的器件 JSON 文件（或节点记录 `node.json` 里的器件字典）读取探测器定义，按 [工程支撑](../supports/README.md) 的路径规则定位文件，并从 [材料与物理模型](model.md) 获取半导体相对介电常数。该包校验读出电极布局与雪崩倍增开关，计算器件边界、电极阵列参数与平行板结电容，在内存中构造 `Detector` 对象。生成的 `Detector` 实例交给 [器件场求解](field.md)、[能量沉积](deposit.md)、[载流子漂移与感应电流](current.md) 与 [电子学读出](readout.md)（并经这些环节服务于 [单器件信号测试](../bench/signal.md) 与 [束流望远镜测试](../bench/telescope.md)）。

## 物理

### 平行板结电容

全耗尽或给定耗尽层厚度的平面、条形和像素半导体探测器中，单个读出电极与背电极之间的耗尽区可近似为平行板电容器，结电容与单个读出电极面积成正比、与耗尽层厚度成反比。代码中单个读出电极面积 $A$ 与平行板结电容 $C$ 的计算式为：

$$A = \begin{cases} p_x L_y, & \text{启用 electrode\_rc 的 strip} \\ p_x p_y, & \text{其余 strip 或 pixel} \\ l_x l_y, & \text{pad} \end{cases} \tag{1}$$

$$C = \frac{\varepsilon_0 \varepsilon_r \left(A \times 10^{-12}\right)}{d \times 10^{-6}} \times 10^{12} \tag{2}$$

其中：

- $A$：单个读出电极面积，$\mu\text{m}^2$；
- $L_y$ 是 `y_um` 中终点与起点之差，单位为 µm。
- $p_x, p_y$：$x$、$y$ 方向读出电极间距，$\mu\text{m}$（单排条形布局下 $p_y = l_y$）；
- $l_x, l_y$：器件在 $x$、$y$ 方向的全尺寸，$\mu\text{m}$（`"pad"` 布局下同时赋给 $p_x, p_y$）；
- $C$：单个读出电极的结电容，$\text{pF}$（式中等号右侧分式先算出单位为 $\text{F}$ 的电容 `capacitance_f`，再乘以换算因子 $10^{12}\ \text{pF/F}$）；
- $\varepsilon_0$：真空介电常数，代码中常数 `EPSILON_0_F_PER_M` 取 $8.8541878128\times 10^{-12}\ \text{F/m}$；
- $\varepsilon_r$：半导体材料相对介电常数（无量纲），$10^{-12}$ 为 $\text{m}^2/\mu\text{m}^2$ 面积换算因子；
- $d$：耗尽层厚度 `depletion_depth`，$\mu\text{m}$（$10^{-6}$ 为 $\text{m}/\mu\text{m}$ 长度换算因子）。

面积式 (1) 与电容式 (2) 分别对应 `Detector._readout_area_um2` 与缓存属性 `Detector.capacitance`。当器件 JSON 显式给出 `capacitance_pF` 时，`Detector.capacitance` 直接返回该值；当 `det_model`（转小写后）包含 `"3d"` 时返回 `None`，3D 器件的结电容由器件文件的 `capacitance_pF` 或场求得的电容给出；其余情况按式 (2) 计算，其中耗尽层厚度 `depletion_depth` 缺省取器件厚度 `l_z`（$\mu\text{m}$）。相对介电常数 $\varepsilon_r$ 由 [model.md](model.md) 的 `RELATIVE_PERMITTIVITY[material]` 提供（按材料名查 `RELATIVE_PERMITTIVITY`：`"Si"` 取 `11.9`，`"SiC"` 取 `9.76`，`"Diamond"` 取 `5.7`）；表中只有这三种材料，其他材料的器件要取结电容，须在器件文件里给出 `capacitance_pF`。半导体耗尽层平行板结电容与相对介电常数见文献 [1]，真空介电常数 `EPSILON_0_F_PER_M` 取值见文献 [2]。

### 器件坐标与沿深度的范围

器件局部坐标 $\mathbf r = (x, y, z)$ 的单位是 $\mu\text{m}$。盒形器件的正面在 $z = 0$，深度沿 $+z$，$x$、$y$ 从器件的两条低端边起算。槽位保存世界与器件之间的刚体变换，`PlacedSlot.to_world` 与 `to_device` 互为逆变换，倾斜的槽位也一样（见 [能量沉积](deposit.md)）。

一个器件沿深度有四个范围，各有用途，可以取不同的值：

| 范围 | 含义 | 现行取值 |
| --- | --- | --- |
| 材料占据 | 装置里放了材料的体积 | $0 \le z \le l_z$，外加 `metal_layers` |
| 能损记录 | 记录能损步的体积 | $0 \le z \le l_z$ |
| 载流子输运 | 允许载流子漂移的体积 | $0 \le z \le l_z$ |
| 场网格 | 场节点覆盖的范围 | 由网格决定，可以超过 $l_z$ |

各层（有源层、缓冲层、衬底）在器件定义里分别给出、前三个范围分别取用，是规划设计，现行代码尚未实现。

### 场截面的放置

场节点是在一个截面上解出的：节点坐标 $\mathbf u$ 的单位是 cm，各列沿 `node.json` 的 `axes` 所列的器件轴。放置（`Placement`）把器件里的点换成节点坐标，把节点上的电场换回器件系：

$$\mathbf u = \mathbf u_0 + 10^{-4}\, B^{\mathsf T} (\mathbf r - \mathbf r_0) \tag{3}$$

$$\mathbf E_{\text{器件}} = B\, \mathbf E_{\text{截面}} \tag{4}$$

其中 $\mathbf r_0$ 是放在器件里的截面参考点（$\mu\text{m}$），$\mathbf u_0$ 是它对应的节点坐标（cm），$B$ 的每一列是节点一个轴在器件系里的单位方向，取某一器件轴的正向或反向。反向的列就是镜像：镜面法向的电场分量变号，切向分量保持。电势与权重势是标量，按式 (3) 查到什么就是什么。截面没有的方向上电场分量为 $0$，二维直截面适用于沿这个方向近似平移不变的区间。

沿一个横向轴周期重复的截面，$\mathbf r_0$ 取该点所在单元的左边 $e_0 + k p$（$e_0$ 为第一个读出电极的左边，$p$ 为节距，$k = \lfloor (r - e_0)/p \rfloor$），$\mathbf u_0$ 取网格中间那个单元的左边。相隔整数个节距的两点因此查到相同的节点坐标。

反过来，`to_device_um` 把某个轴上的截面坐标换回器件坐标（截面没有的轴原样返回）；电流级用它找出场里那个重复电极放在器件的哪里（见 [感应电流](current.md)）。

放置可以给出它在器件里的有效范围（默认默认包含两端。以微米输入时，在换算为厘米之前判断。端点外一个浮点间隔仍在范围内，两个间隔即超出范围。对 `open_axes` 中的轴，坐标必须严格位于两端之间）；范围外的点抛出 `OutsideSection`，写明器件坐标、轴和范围。读某个电极的权重势要把查询位置平移到场里那个电极上，范围仍按器件里的原始点判断，报错写的也是原始点。`reference_um` 不是三个分量、`origin_cm` 或待换算矢量的分量数与节点列数不同、周期不是有限的正数时，抛出 `ValueError`。

节点轴由 `mesh_axes` 按器件定义给出。场读取载入电势时建出放置（见 [器件场](field.md#插值与查询)）：$\mathbf r_0$、$\mathbf u_0$ 为零，$B$ 按 `axes` 取正向，器件比网格宽的轴按周期重复。在器件定义里指定原点与镜像、并把实际用的放置记进场节点，是规划设计，现行代码尚未实现。

### 物理电极与输出

物理电极（`Electrode`）是器件布局里的一个条、焊盘或像素电极：有自己的名字、读出它的输出名（没有读出的电极如场整形条输出名为 `None`），和两类沿 $x$、$y$ 的范围（器件系，$\mu\text{m}$）：

| 字段 | 含义 | 没有时 |
| --- | --- | --- |
| `cell_x`、`cell_y` | 单元范围：阵列里分给这个电极的一个节距单元。用于判断沉积在哪个电极下、给通道排序，它比电极本身宽 | 阻性层上的焊盘和条没有单元，两项为空 |
| `extent_x`、`extent_y` | 器件文件给出的电极本身的范围；`extent_of` 说明它是什么 | 器件文件没给的轴为空；两个轴都没给时 `extent_of` 也为空 |

`extent_of` 取值：`"contact window"` 是求场用的接触窗，不代表金属的外形（金属外形器件文件里没有）；`"pad"`、`"strip"` 是阻性层列出的焊盘和条。

`physical_electrodes` 按器件定义给出这张表。它只覆盖按单元阵列或阻性层读出的器件：HEMT（`AlGaN_GaN_HEMT_TRANSPORT_V1`，三个端口对一个单元，抛出 `ValueError`）和直接能损器件（`pCT_calorimeter`，没有 `read_out_contact`，抛出 `AttributeError`）不在其内。器件上的单元阵列有 $N_x \times N_y$ 个单元，居中排在器件上，沿一个轴的第一个单元左边为 $e_0 = (l - N p)/2$。

- 没有 `resistive_layer` 和多排布局的器件，每个单元上一个电极，第 $(i, j)$ 个单元的序号是 $i N_y + j$。名字由 `electrode_names` 给出：`read_out_contact` 逐个列出时取各项的 `name`；只列一个时取 `<name>1` 到 `<name><N>`。表的顺序就是这个名字顺序；逐个列出且有接触窗的电极，单元取它的同名接触窗中点所在的那个，与列出顺序无关；中点在阵列外，或两个电极落在同一单元（例如一个按接触窗、另一个没有接触窗而按列出位置），抛出 `ValueError`，写明接触名和各自的单元从何而来。输出名与电极名相同。默认情况下，电流文件也使用该名称。启用 `electrode_rc` 后，电流文件按电极内的[位置](current.md)分别记录电流，输出名不变。接触窗取自 `mesh.2D_mesh` 里同名接触的 `yl`、`yh`（截面横向即器件的 $x$；`yl` 大于 `yh` 时抛出 `ValueError`，写明接触名）：只列一个读出电极代表整排时，要求这套网格横向正好是从 $0$ 起的一个节距，接触窗从每个单元左边算起。看器件实际求场用的网格：不是这种内置二维截面（一维、Gmsh、`mesh.plugin`，哪怕器件文件里另写了一份 `2D_mesh`）、或没有这个接触的 `yl`、`yh` 时，范围为空。沿 $y$ 的范围二维截面给不出，为空。
- 有 `resistive_layer` 的器件，单元阵列是阻性层的 RC 格点，电极是阻性层列出的焊盘（`pads`）或条（`strips`），各盖住整数个格点；条沿 $y$ 盖满阵列。焊盘跨度须为 4 个整数格点序号 `[x_first, x_last, y_first, y_last]`，满足 $0 \le x_{\text{first}} \le x_{\text{last}} < N_x$ 且 $0 \le y_{\text{first}} \le y_{\text{last}} < N_y$；条跨度须为 2 个整数格点序号 `[first, last]`，满足 $0 \le \text{first} \le \text{last} < N_x$。`resistive_layer` 同时给出 `pads` 与 `strips` 或两者都缺、跨度非整数或长度不符、起止倒置、越出 RC 格点范围，或两个焊盘（或两条）重叠在同一 RC 格点上时，抛出 `ValueError`，写明器件名与相关电极（及重叠格点）。输出名是它的名字，即器件电路里的输出。电流文件的通道是 RC 格点，仍由 `electrode_names` 命名。阻性层的接地环不在这张表里。

单焊盘的 `outer_edge_section` 在 `outer_edge.py` 中校验二维半截面、`boundary_conditions` 的直流与信号端口、有效剖面和接触范围。`Detector` 从 `doping.profiles_cm3` 的分项表达式分别求和得到 `Donors` 与 `Acceptors`。缺少分项、重复提供的总式不一致或端口与网格登记不同都会触发 `ValueError`。表面边界分别校验正面固定电荷与切面载流子复合模型的参数。半截面固定使用深度和横向两轴，拒绝 `mesh.plugin=true`。[器件文献](../components/device.md#cnm-run-9088-s1m-2-外缘截面)第 2.1 节给出的单焊盘有源区边长为 1.3 mm，半宽为 650 µm。文献未给出 `p-stop` 的中心和宽度。作为截面内部的网格分界，有源区半宽须满足 `0 < active_half_width_um < cut_edge_um`，否则抛出 `ValueError`。

### 多排条形布局与中央截面

`layout.rows` 按纵向坐标列出各排。每排的名称唯一，`y_um` 是位于整片内、首尾相接的分区，单位为 µm。各排的跨度 Δy 和读出条数相同，合计为 `read_ele_num`。`field_shaping_strips` 给出两侧非负整数条数及 AC 接线。场整形条没有读出通道。读出条按排、条依次编号，零基序号为排号乘以每排读出条数再加条号。

`layout.inter_row_regions` 逐项关联相邻排的端点。构造器件、确定中央查询区和提取求解输入时，均须在使用排间尺寸之前检查 `evidence`。本型号依据为 `direct`。采用 `predecessor_inheritance` 时，用户必须在自己的器件定义中明确设置布尔值 `layout.allow_predecessor_inheritance=true`。缺少许可、来源不明、用字符串或数字替代布尔值均报错。许可只适用于提供的尺寸，不能授权镜像或填充局部场。

`layout_rows` 根据焊盘中心、间距与半长排除整个焊盘。轨区独立。无轨区需要对称依据才可对两侧使用同一退让距离。端部尺寸未知时，`unresolved` 仅允许查询排中点。全部排界明确选择 `nominal_partition` 时，中央截面近似适用于各排名义开区间。排界和外端均在区间之外。`electrode_under` 对未覆盖的纵向位置返回排号 −1，`channel_index` 拒绝越界编号。

`central_section_placements` 沿横向节距重复中央截面，深度止于 `layout.sections.central.depth_um`，不得超过物理厚度 `l_z`。`section_solve_device` 只接受沿条长平移不变的截面，按统一的区域名、场深及 1 cm 面外长度生成求解输入。几何、材料、温度、辐照、有效偏压和接线相同时，各排共用同一场节点。

## 算法

### 内置常数

下表列出 `build_device.py` 中的全部模块级常数、布局约束表与写死在公式中的换算系数。`EPSILON_0_F_PER_M`、`LAYOUT_KEYS` 及单位换算系数在器件或组件文件里没有对应的键；各电极布局下的派生电极数与缺省尺寸由器件文件的 `electrodes`、`read_ele_num`、`x_ele_num`、`y_ele_num`、`p_x`、`p_y`、`l_x`、`l_y` 决定：

| 常数或内置设置 | `"pad"` 档位 / 通用值 | `"strip"` 档位 | `"pixel"` 档位 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- | --- | --- |
| `EPSILON_0_F_PER_M` | `8.8541878128e-12` | `8.8541878128e-12` | `8.8541878128e-12` | $\text{F/m}$ | 模块常量，平行板电容计算使用的真空介电常数 $\varepsilon_0$（器件文件无对应键） |
| `LAYOUT_KEYS` | `()` | `('read_ele_num', 'p_x')` | `('x_ele_num', 'y_ele_num', 'p_x', 'p_y')` | 无 | 模块常量，各 `electrodes` 布局在器件 JSON 中必须出现且仅能出现的专属键元组（器件文件无对应键） |
| `x_ele_num`, `y_ele_num`, `read_ele_num` 派生值 | `1, 1, 1` | `read_ele_num / N, N, read_ele_num` | `x_ele_num, y_ele_num, x_ele_num * y_ele_num` | 个 | `Detector.__init__` 按布局写死的电极数派生关系 |
| `p_x`, `p_y` 派生值 | `l_x, l_y` | `p_x, Δy` | `p_x, p_y` | $\mu\text{m}$ | `Detector.__init__` 按布局写死的电极间距派生关系 |
| 面积、厚度、电容换算因子 | `1e-12`, `1e-6`, `1e12` | `1e-12`, `1e-6`, `1e12` | `1e-12`, `1e-6`, `1e12` | $\text{m}^2/\mu\text{m}^2$, $\text{m}/\mu\text{m}$, $\text{pF/F}$ | `Detector.capacitance` 中写死的单位换算系数（器件文件无对应键） |

### 器件文件查找与读取

`device_file(device_name)` 与 `device_json(device_name)` 按以下顺序定位并读取器件 JSON 文件：

1. **路径还是名字**：按原样的参数调用 `is_path_input(device_name)`，判据只写在[公共基础设施（`supports`）](../supports/README.md)一处；是路径走步骤 2、3，是名字走步骤 4、5。当前目录里与裸名同名的子目录不算路径，只是步骤 4 里 `project_of` 最后找的 `./<名字>/`。
2. **路径指向目录**：计算 `candidate = Path(device_name).expanduser()`，`candidate.is_dir()` 为真时返回 `candidate / "device.json"`。
3. **路径指向文件**：否则直接返回 `candidate`，`./<无后缀文件>` 也按文件读；这个路径不存在时不再去组件库里找同名器件。步骤 2、3 的相对路径按当前目录取；应用在 `config.json` 里写的 `device` 是路径时，`_point` 先经 `config_path` 把它接在实验目录下再交给 `device_json`，因此相对实验目录。
4. **项目分支**：设了 `RASER_PROJECT_PATH` 时先在这个选定的工程里找：它的 `device.json` 的 `det_name` 就是该名字时返回它，否则有 `<工程>/components/device/<名字>.json` 时返回它，不会先去读别处同名 project 的 `device.json`。都没有时，调用 [../supports/README.md](../supports/README.md) 的 `project_of(device_name)` 取当前文件夹下的 project `./<名字>/`（只找不建，不复制模板）；project 下有自己的 `device.json` 时返回它；没有时，若 project 里某个实验的 `config.json` 写的 `device` 是另一个名字（从内置模板复制、改了名的 project），返回组件库里那个器件的文件。`raser field --draw` 调用 `device_file(device_name, experiments=False)`，跳过实验配置查找。
5. **组件目录查找分支**：调用 `component_file_path("device", str(device_name))`，依次在项目组件目录 `<项目根>/components/device/`（项目根取环境变量 `RASER_PROJECT_PATH`，未设时为当前目录，见 [工程支撑](../supports/README.md)）、测试类或应用类自己的 `components/device/`（由 `project_root_context` 前置到 `RASER_COMPONENT_PATH`）、用户在 `RASER_COMPONENT_PATH` 中给的目录与内置 `src/raser/components/device/` 下查找 `<device_name>.json`。若所有候选目录均不存在该文件，`component_file_path` 抛出 `FileNotFoundError`（报错信息为 `Cannot find RASER component device/<device_name>.json (looked up as a name; to give a path, begin it with ./):` 及搜索路径列表）。
6. **加载并校验 JSON 字典**：`device_json(device_name)` 打开 `device_file(device_name)` 返回的路径，调用 `json.load` 解析，再调用 `validate_device_keys(data, path)` 校验顶层及全部固定结构嵌套段：包含 `bias`、`doping`（常规器件仅放行 `Donors`/`Acceptors`/`Donors_ir`/`Acceptors_ir`，仅当 `hemt_physics.transport_model == "drift_diffusion_v1"` 时放行 `by_region`、区域名 `AlGaN_barrier`/`GaN_buffer` 及区域内四键）、`irradiation`、`field` 及 `field.solver`（对照默认 `SOLVER` 树逐层校验）、`mesh` 及 `1D_mesh`/`2D_mesh`/`gmsh_mesh`/`tcad_mesh` 及其网格条目、`parameter`、`read_out_contact` 条目、`electrode_rc`、`resistive_layer` 及 `coupling`、`hemt_physics` 及 `transport_v1`、`metal_layers` 及 `front`/`back` 条目、`trapping_model`（对照 `TRAPPING_MODEL_TREE` 逐层校验）。加载器会移除器件文件任意层级的 `comment`，因此说明不影响计算结果和节点复用。程序将值为空对象的成员按缺省处理，但会保留空的 `electrode_rc`。`Detector` 遇到空的 `electrode_rc` 时抛出 `ValueError`。列表中的空对象保留在原索引处，供后续校验。出现未知键时在加载阶段（`device_json` 与 `Detector` 两入口）即抛出 `ValueError` 并写出文件名、段路径与未知键名（格式 `<path>: unknown key(s) <键>` 或 `<path>: <段>: unknown key(s) <键>`）；`metal_layers` 的必填键与几何检查在构造 `Detector` 时执行，`trapping_model` 的取值与开关检查在电流阶段 `Trapping.from_device` 执行，若绕过加载器直接调用其未知键报错同样带上器件或文件标识。若步骤 2 或步骤 3 返回的路径在磁盘上不存在，打开文件时抛出 `FileNotFoundError`；若该路径指向目录而非文件，抛出 `IsADirectoryError`。

多排条形器件的 `layout` 包含中央截面（`sections.central`）、各排（`rows`）、排间区域（`inter_row_regions`）和焊盘参数。加载器逐层检查键名，保留外端焊盘资料说明 `layout.outer_pad_provenance` 和二维网格选项 `mesh.2D_mesh.symmetric_triangles`。

外缘截面器件是 `outer_edge_section` 或 `boundary_conditions` 去掉 `comment` 后非空的器件。它另有 `outer_edge_section`（截面尺寸，`mesh_lateral_spacing_um` 只放行 `core_um`/`edge_fine_um`/`guard_ring_um`/`outer_um`）、`boundary_conditions`（`cut_edge`、`front_passivation` 两段逐层检查，`ports` 只放行 `bias_ring`/`guard_ring`/`back`/`channel_stop`，每个端口只放行 `dc`/`signal`/`provenance`），顶层 `doping` 另放行 `profiles_cm3`（只放行 `front`/`jte`/`guard_ring`/`bulk`/`gain`/`p_stop`/`channel_stop`/`back`）与 `provenance` 两个键；其他器件和 `by_region` 的各区域出现这两个键按未知键报错。这些键名在加载时检查，取值与必填项在构造 `Detector` 时校验。

### `Detector` 构造、派生属性与布局校验

`Detector(device_name, device_dict=None, files=None)` 按以下严格顺序初始化实例属性；`files` 是本次运行已就绪的附属文件映射 `{器件 JSON 里的文件名: {"path": 绝对路径, "sha256": 字节摘要, ...}}`，存为 `self.ready_files`，供 `Detector.file()` 先查：

1. **解析路径与保存字典副本**：调用 `path = device_file(device_name)`（按名称查找失败时在此步抛出 `FileNotFoundError`）。若 `device_dict is None`，调用 `device_json(device_name)` 从磁盘读取并校验字典；否则调用 `validate_device_keys(device_dict, path)` 对传入字典做同样的未知键校验。将加载器返回的独立字典保存为 `self.device_dict`，并将 `path.resolve()` 保存为 `self.definition_path`。
2. **映射顶层键为同名属性**：执行 `self.__dict__.update(self.device_dict)`，将 JSON 顶层的所有键值直接写入实例属性字典。
3. **校验直接沉积开关并提取偏压与缺陷键**：
   - 省略 `direct_edep` 时，`Detector.direct_edep` 为 `False`。写入该键时只接受 JSON 布尔值 `true`，其他值抛出 `ValueError`。
   - 直接沉积器件可以省略 `bias`，`self.voltage` 为 `None`。常规器件计算 `self.voltage = float(self.device_dict['bias']['voltage'])`（$\text{V}$）。若缺少 `'bias'` 或 `'voltage'`，抛出 `KeyError`；若电压值无法转换为 `float`，抛出 `TypeError` 或 `ValueError`。
   - `device_json` 和 `Detector` 对传入的器件定义调用 `validate_device_keys`。旧顶层键 `irradiation` 会触发 `ValueError`。`Detector` 从 `defect` 取得 `irradiation_model` 和 `irradiation_flux`。没有该块时两者分别为 `None` 和 `0`。
4. **计算名称、求解维度与三维边界**：
   - 令 `self.det_name = self.device_dict.get('det_name', path.stem)`，并同时令 `self.device = self.det_name`。
   - 直接沉积器件可以省略 `field_dimension` 和 `default_dimension`，`self.dimension` 为 `None`。常规器件有 `field_dimension` 时取它，否则取 `default_dimension`；此时 `default_dimension` 必填，缺少时抛出 `KeyError`。
   - 构造边界字典 `self.bound = {'x': (0, self.l_x), 'y': (0, self.l_y), 'z': (0, self.l_z)}`（$\mu\text{m}$）。若 JSON 顶层缺少 `l_x`、`l_y`、`l_z` 中任一键，此处访问同名属性时抛出 `AttributeError`。
5. **校验读出电极布局与专属键**：
   - 读取 `self.electrodes = self.device_dict.get('electrodes', 'pad')`。直接沉积器件仅接受 `"pad"`，其他布局抛出 `ValueError`。若 `self.electrodes not in ('pad', 'strip', 'pixel')`，抛出 `ValueError`（`` `electrodes` must be pad, strip or pixel, not <electrodes> ``）。
   - 取 `own = LAYOUT_KEYS[self.electrodes]`，构造缺失必选键列表 `missing = [key for key in own if key not in self.device_dict]`，以及混入的其他布局专属键列表 `foreign = [key for key in ('read_ele_num', 'x_ele_num', 'y_ele_num', 'p_x', 'p_y') if key in self.device_dict and key not in own]`。
   - 若 `missing` 或 `foreign` 非空，抛出 `ValueError`（``<path>: `electrodes` is <electrodes>, which takes the keys <list(own)>; missing <missing>, keys of another layout <foreign>``）。
6. **派生读出电极数量**：
   - 条形布局有 $N$ 排读出条。`x_ele_num = read_ele_num / N`，`y_ele_num = N`。未声明多排时 $N=1$。
   - 否则若 `self.is_pixel`（即 `self.electrodes == 'pixel'`）为真，令 `self.read_ele_num = self.x_ele_num * self.y_ele_num`。
   - 否则（即 `self.electrodes == 'pad'`），令 `self.x_ele_num = 1`、`self.y_ele_num = 1`、`self.read_ele_num = 1`。
7. **校验并计算雪崩倍增开关**：
   - 读取原始值 `raw_mobility_model = self.device_dict.get('mobility_model')`。当 `device_dict.get('material')` 属于 `RELATIVE_PERMITTIVITY`（`"Si"`、`"SiC"`、`"Diamond"`）时，构造 `Material(self.material, mobility_model=raw_mobility_model)` 并把其 `mobility_model` 赋给 `self.mobility_model`，在构造时即校验并归一化为具体模型名（不写或写 `None` 归一化为材料缺省模型，未知或不属于该材料的名字抛出 `ValueError`）；其他材料保留 JSON 原值。再读取 `self.has_avalanche = bool(self.device_dict.get('enable_gain', False))`。
   - 若 `self.has_avalanche` 为真，令 `self.avalanche_model = Material(self.material, avalanche_model=self.device_dict.get('avalanche_model')).avalanche_model`（不写时为材料缺省模型；名字不认识时由 `Material` 抛出 `ValueError`）；为 `None`（`"Diamond"`）时抛出 `ValueError`（``gain is enabled but <material> has no avalanche model``）。
   - 若 `self.has_avalanche` 为假，令 `self.avalanche_model = self.device_dict.get('avalanche_model')`，不使用。
8. **派生单电极间距**：
   - 若 `self.electrodes == 'pad'`，令 `self.p_x = self.device_dict['l_x']`、`self.p_y = self.device_dict['l_y']`（$\mu\text{m}$）。
   - 条形布局沿用 `p_x`，`p_y` 取各排共同的分区跨度 Δy，单排默认取 `l_y`。
   - 若 `self.is_pixel` 为真，令 `self.p_x = self.device_dict['p_x']`、`self.p_y = self.device_dict['p_y']`（$\mu\text{m}$）。

### 电容计算与辅助查询

`Detector` 实例在运行期提供以下按需计算属性与方法：

1. **结电容计算（`Detector.capacitance`，`@cached_property`）**：首次读取 `capacitance` 时按以下顺序求值并缓存到实例字典：
   - 若 `"capacitance_pF" in self.device_dict`，返回 `float(self.device_dict["capacitance_pF"])`（$\text{pF}$）。
   - 若 `"3d" in self.det_model.lower()`，返回 `None`（若 JSON 未提供 `det_model`，访问 `self.det_model` 抛出 `AttributeError`）。
   - 计算耗尽层厚度 `depletion_depth = float(self.device_dict.get("depletion_depth", self.l_z))`（$\mu\text{m}$）；若 `depletion_depth <= 0`，抛出 `ValueError`（`depletion_depth must be positive`）。
   - 从 `RELATIVE_PERMITTIVITY` 取材料的相对介电常数；缺少相对介电常数时抛出 `ValueError`，提示为该器件提供 `capacitance_pF`。调用 `self._readout_area_um2()` 按式 (1) 计算有效读出面积，再按式 (2) 返回结电容。
2. **附属文件定位与已就绪映射（`Detector.file(name)`）**：
   - 先检查 `Detector` 上挂接的运行期只读映射（逻辑文件名到已解析路径的映射，不写回器件 JSON 或 `config.json`）；命中时校验该目标为已存在的文件，且其字节的 SHA-256 仍是映射记下的 `sha256`，再返回其 `Path` 对象；文件不在时抛出 `FileNotFoundError`，摘要不符时抛出 `RuntimeError`，不交出该文件。DEVSIM 每次建网与求解预读都经这一步取网格：交出私有副本路径前复核摘要，防止运行期间原文件被替换后仍被读；DEVSIM 只收路径，这一复核不能防止有权限的同用户进程在 DEVSIM 打开该路径的瞬间篡改私有临时副本。映射由 [`stages/field` 的 `ensure_gmsh_mesh()`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh) 给出，含在项目 `components/device/` 里找到的网格，因此内置器件不改 JSON 也读项目里的文件。
   - 未命中映射时，计算 `path = Path(name).expanduser()`；若 `not path.is_absolute()`，以器件 JSON 所在目录为基准拼接 `Path(self.definition_path).parent / path` 并调用 `path = path.resolve()`（即使器件 JSON 是 `src/raser/components/device/` 下的内置组件，相对路径仍以其所在包目录为基准）。若 `not path.is_file()`，抛出 `FileNotFoundError`（`Cannot find <resolved_path>, named by <self.definition_path>`）；缺失的 `.msh` 以裸名写出时（直接调用 `Detector.file()`，不论该名是否已注册），报错仅追加两条出路：把 `.msh` 放到 `<项目根>/components/device/`，或把 `mesh.gmsh_mesh.file` 改成显式路径。`Detector.file()` 本身保持纯只读，不调用 Gmsh、不建目录、不加锁。

## 软件实现

### 模块与函数分工

- `__init__.py`：包说明文件。
- `build_device.py`：实现器件 JSON 路径定位函数 `device_file`、JSON 读取函数 `device_json` 以及探测器数据结构 `Detector`（含构造校验、电极布局判断属性 `is_strip` 与 `is_pixel`、单电极面积计算 `_readout_area_um2`、缓存结电容属性 `capacitance`、材料区域量 `material_values`（只有带 `hemt_physics` 的器件有，见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支)） 与外部文件解析方法 `file`）。
- `geometry.py`：器件坐标到场节点坐标的放置 `Placement`（周期重复 `Repeat`、范围外报错 `OutsideSection`）、节点轴序 `mesh_axes`、物理电极表 `physical_electrodes`（数据结构 `Electrode`）、通道名 `electrode_names`/`channel_names`/`channel_index`、阵列首边 `first_edge`、点所在单元的序号 `electrode_under`，以及多排条形布局的 `StripRow`, `InterRowRegion`, `layout_rows`, `inter_row_regions`, `central_section_placements`, `section_solve_device`。
- `draw.py`：提供 `raser device --draw` 的纯绘图与输入投影逻辑（命令行入口与 1:1 节点化落盘由 `stages/device.py` 经 `lifecycle/nodes.py` 调度）。`doping_at` 在 numpy 数组上求器件文件里的 DEVSIM 掺杂表达式，认得数字、四则与乘方、比较、`&&`、`||`、`!` 和函数 `step`、`ifelse`、`exp`、`log`、`sqrt`、`abs`、`erf`、`erfc`、`min`、`max`、`pow`，遇到别的名字报错并指名；`strip_bands_um` 取读出电极的横向范围，`doping_profile`、`doping_section` 取一维剖面和一个周期的截面，`figure_names` 定一个器件画哪几张图，`draw_inputs` 提取节点指纹输入，`geometry`、`doping`、`draw` 画图。

### 核心数据结构

`Detector`（`build_device.py`）是使用者和下游环节直接读取的内存对象。除将 `device_dict` 的全部顶层键展开为同名属性外，`Detector` 固定提供以下派生字段与方法：

| 字段或方法 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `device_dict` | `dict` | 无 | 器件 JSON 字典的深拷贝 |
| `definition_path` | `Path` | 无 | `device_file(device_name)` 解析并 `resolve()` 后的器件 JSON 绝对路径 |
| `det_name`, `device` | `str` | 无 | 探测器名称（两者同值，缺省取 `device_file(device_name)` 返回路径的 `stem`，即 `resolve()` 之前的文件名词干） |
| `direct_edep` | `bool` | 无 | 器件是否直接记录能量沉积 |
| `dimension` | `int \| None` | 无 | 常规器件的场求解维度（优先取 `field_dimension`，缺省取 `default_dimension`）。直接沉积器件为 `None` |
| `voltage` | `float \| None` | $\text{V}$ | 常规器件的偏置电压 `float(device_dict["bias"]["voltage"])`。直接沉积器件为 `None` |
| `irradiation_model` | `str \| None` | 无 | 缺陷模型名称（无 `defect` 块时为 `None`） |
| `irradiation_flux` | `float \| int` | $\text{cm}^{-2}$ | 辐照注量（无 `defect` 块时为 `0`） |
| `bound` | `dict[str, tuple]` | $\mu\text{m}$ | 器件三维坐标边界 `{'x': (0, l_x), 'y': (0, l_y), 'z': (0, l_z)}` |
| `electrodes` | `str` | 无 | 读出电极排布方式（`"pad"`、`"strip"` 或 `"pixel"`） |
| `is_strip`, `is_pixel` | `bool` | 无 | `electrodes` 是否为 `"strip"` 或 `"pixel"` |
| `x_ele_num`, `y_ele_num`, `read_ele_num` | `int` | 个 | $x$ 方向、$y$ 方向及总读出电极数 |
| `p_x`, `p_y` | `float \| int` | $\mu\text{m}$ | 单个读出电极在 $x$、$y$ 方向的间距或尺寸 |
| `mobility_model` | `str \| None` | 无 | 迁移率模型名称；`"Si"`、`"SiC"`、`"Diamond"` 在构造时归一化为具体模型名，其他材料保留 JSON 原值（`None` 表示材料缺省模型） |
| `avalanche_model` | `str \| None` | 无 | 碰撞电离倍增模型名称；`has_avalanche` 为真时已换成材料缺省模型 |
| `has_avalanche` | `bool` | 无 | `bool(enable_gain)` |
| `capacitance` | `float \| None` | $\text{pF}$ | 单个读出电极结电容（直接指定值、平行板估算值，或 3D 模型返回 `None`） |
| `material_values` | `dict` | 各项自带单位 | 只有带 `hemt_physics` 的器件有，见 [`apps/hemt`](../apps/hemt.md#场求解里的-hemt-分支) |
| `file(name)` | `Path` | 无 | 优先从运行期已就绪映射、否则相对 `definition_path` 只读解析附属文件路径并校验存在 |

## 接口

使用者能设的是下表列出的器件 JSON 键；真空介电常数 `EPSILON_0_F_PER_M`、布局专属键约束 `LAYOUT_KEYS` 及单位换算系数均写死在代码里。`core/device` 没有独立的命令行环节入口，它在各仿真环节启动时被调用；`raser device --draw <器件>` 只画器件本身（见下文绘图输出）。命令行用法分别见 [../stages/field.md](../stages/field.md)、[../stages/deposit.md](../stages/deposit.md)、[../stages/current.md](../stages/current.md) 与 [../stages/readout.md](../stages/readout.md)。

### 器件文件读取的键

#### 几何、材料与电极

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `det_name` | JSON 文件名词干（`path.stem`） | 无 | 探测器名称，构造时同时赋给 `det_name`、`device` |
| `det_model` | 无（未给 `capacitance_pF` 时访问 `capacitance` 必选；下游必填） | 无 | 探测器模型标识，取 `"planar"`、`"lgad"`、`"ilgad_planar"`、`"strip"`、`"lgadstrip"`、`"pixel"`、`"lgad_pixel"`、`"lgadpixel"`、`"3D_column_series"` 之一；转小写后含 `"3d"` 时平行板电容分支返回 `None` |
| `material` | 无（`capacitance` 平行板分支及下游必填） | 无 | 半导体材料，取 `"Si"`、`"SiC"`、`"Diamond"` 或 `"GaN"`；平行板电容分支查询 [model.md](model.md) 的 `RELATIVE_PERMITTIVITY`，相对介电常数只有 `"Si"`、`"SiC"`、`"Diamond"` 三种；`"GaN"` 见 [`apps/hemt`](../apps/hemt.md#组件) |
| `l_x`, `l_y`, `l_z` | 无（必填） | $\mu\text{m}$ | 探测器沿 $x$、$y$、$z$ 方向的全尺寸（$z$ 为厚度方向），用于构造 `bound`、缺省电极尺寸与缺省耗尽层深度 |
| `window_um` | 无（可选） | $\mu\text{m}$ | 像素正面注入窗的边长 |
| `implant_depth_um` | 无（可选） | $\mu\text{m}$ | n++ 注入的深度 |
| `back_layer_depth_um` | 无（可选） | $\mu\text{m}$ | 背面 p+ 层的厚度 |
| `p_stop_width_um` | 无（可选） | $\mu\text{m}$ | 相邻窗之间 p-stop 的宽度 |
| `gain_layer_depths_um` | 无（可选） | $\mu\text{m}$ | 各增益层的峰深，列表 |
| `gain_layer_sigma_um` | 无（可选） | $\mu\text{m}$ | 增益层掺杂高斯分布的标准差 |
| `direct_edep` | 省略时使用常规器件 | 无 | 写为 `true` 时直接记录能量沉积，电极布局须为 `"pad"` |
| `metal_layers` | 无（可选） | $\mu\text{m}$ | `Detector` 校验并计算每层的局部中心。`device_dict` 保留加载时移除说明后的记录。见 [器件组件](../components/device.md)。 |
| `cross_section` | 无（可选） | $\mu\text{m}$、$\text{cm}^{-3}$ | 条形器件一个节距的横截面。`device/cross_section.py` 的 `complete` 在 `validate_device_keys` 末尾检查它，并生成 `doping` 与 `mesh.2D_mesh`；`front_layers` 给出各层的高度、横向区间和材料，`coupled_electrodes` 给出金属都压在介质上的电极。`Detector` 由它得到 `metal_layers["front"]`，其中图形化的层带 `Strips`（条材料、节距、条数、节距内区间）。见[器件组件](../components/device.md#条形器件的横截面)。 |
| `electrodes` | `"pad"` | 无 | 读出电极排布方式，取 `"pad"`、`"strip"` 或 `"pixel"` |
| `read_ele_num` | `"pad"` 下为 `1`；`"pixel"` 下为 `x_ele_num * y_ele_num` | 个 | 读出电极总数，`"strip"` 布局必填（`"pad"` 与 `"pixel"` 布局禁止在 JSON 中出现） |
| `x_ele_num`, `y_ele_num` | `"pad"` 下为 `1, 1`；`"strip"` 下为 `read_ele_num / N, N` | 个 | $x$、$y$ 方向的读出电极数，`"pixel"` 布局必填（`"pad"` 与 `"strip"` 布局禁止在 JSON 中出现） |
| `p_x` | `"pad"` 下取 `l_x` | $\mu\text{m}$ | $x$ 方向读出电极间距，`"strip"` 或 `"pixel"` 布局必填（`"pad"` 布局禁止在 JSON 中出现） |
| `p_y` | `"pad"` 取 `l_y`，`"strip"` 取 Δy | $\mu\text{m}$ | $y$ 方向读出电极间距，`"pixel"` 布局必填（`"pad"` 与 `"strip"` 布局禁止在 JSON 中出现） |
| `read_out_contact` | 无（下游必填） | 无 | 读出接触电极列表，每项含 `"name"` 及可选邻近扩展单元数 `"x_span"`、`"y_span"`（原样映射为同名属性） |
| `comment` | 无（可选） | 无 | 器件说明文本（加载时移除） |

在 `SCIPP-DJ-LGAD-3x3-pixel` 中指定这六个可选几何参数时，`Detector` 会将它们保存为同名属性。修改这些值不会改变已有的外部网格。

#### 偏压、掺杂、缺陷与倍增

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `bias` | 无（常规器件必填，含必填子键 `"voltage"`） | `"voltage"` 为 $\text{V}$ | 偏置对象，含加偏压电极名 `"electrode"` 和偏置电压 `"voltage"`；构造时将 `float(bias["voltage"])` 提取为 `voltage` 属性 |
| `temperature` | 无（下游必填） | $\text{K}$ | 探测器工作温度（原样映射为同名属性） |
| `doping` | 无（场求解或纯扩散收集必填） | $\text{cm}^{-3}$ | 掺杂对象，含沿深度（单位 $\text{cm}$）的 `"Acceptors"`、`"Donors"` 表达式及可选辐照掺杂项 `"Acceptors_ir"`、`"Donors_ir"`（原样映射为同名属性） |
| `G_const` | `0` | $\text{cm}^{-3}\,\text{s}^{-1}$ | 正值表示均匀体载流子产生率，与 TCAD 的 `ConstantCarrierGeneration` 同号。内部使用 `U_const = -G_const`。数值或 DEVSIM 节点表达式字符串适用于所有半导体区域。按材料设置时使用字典，例如 `{"GaN": 1e12, "AlGaN": 0}`。省略该键或某种材料时，该材料取 `0`。材料键使用 `Si`、`SiC`、`Diamond`、`GaN` 或 `AlGaN`。加载器拒绝旧键 `U_const`，迁移时将数值取反，表达式整体取反。加载器忽略材料表中的 `comment`。每个材料的产生率必须是有限数值或非空节点表达式，空对象也会触发 `ValueError`。 |
| `defect` | 可省略；空对象或只含 `comment` 时等同省略，即无缺陷 | 注量为 cm⁻² | 内置表须给出 `irradiation_model` 和 `irradiation_flux`。`custom` 须给出 `levels`，注量默认 `0`，`density_scale` 默认 `1`。各字段见[器件组件](../components/device.md) |
| `bandgap_narrowing` | `null`（使用 `"Schwandt"` 且未显式写出时自动取 `"Slotboom"`） | 无 | 硅禁带变窄模型名称，可选 `null` 或 `"Slotboom"`（仅 `"Si"` 支持且需 $T \ge 250\ \text{K}$）；构造 `Detector` 时依次校验取值合法性、`"Schwandt"` 显式非 `"Slotboom"`（含显式 `null`）冲突、材料 `"Si"` 与 $T \ge 250\ \text{K}$，不符即抛出 `ValueError` |
| `mobility_model` | 材料缺省模型 | 无 | 迁移率模型名称，见 [model.md](model.md)；`"Si"`、`"SiC"`、`"Diamond"` 在构造 `Detector` 时校验并归一化为具体模型名，未知名字抛出 `ValueError` |
| `avalanche_model` | 材料缺省模型 | 无 | 碰撞电离倍增模型名称，取该材料 `AVALANCHE_MODELS` 里的名字（见 [model.md](model.md)） |
| `enable_gain` | `False` | 无 | 是否启用载流子倍增，转为布尔值即 `has_avalanche` |

#### 器件电路

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `capacitance_pF` | 无（可选） | $\text{pF}$ | 单个读出电极的结电容；给出时 `Detector.capacitance` 直接返回 `float(capacitance_pF)`；未给定时，读出取场在运行偏压下解出的电容，场没有给出电容时取 `Detector.capacitance` 的平行板估算 |
| `depletion_depth` | `l_z` | $\mu\text{m}$ | `Detector.capacitance` 按平行板公式估算结电容时使用的耗尽层深度（必须 $> 0$） |
| `bias_resistance_ohm` | 无（下游缺省取 `None`） | $\Omega$ | 单个读出电极的偏置电阻（给出时原样映射为同名属性，由 [field.md](field.md) 读取）；不为 `null` 时不能与 `resistive_layer` 同写 |
| `coupling_capacitance_pF` | 无（下游缺省取 `None`） | $\text{pF}$ | 单个读出电极的交流耦合电容，给出时须同时提供 `bias_resistance_ohm`（原样映射为同名属性）；不为 `null` 时不能与 `resistive_layer` 同写 |
| `metal_resistance_ohm_per_cm` | 无（下游缺省取 `None`） | $\Omega/\text{cm}$ | 条形器件金属条单位长度的电阻（由 [field.md](field.md) 读取）；不为 `null` 时不能与 `resistive_layer` 同写 |
| `undepleted_resistance_ohm`, `undepleted_capacitance_pF` | 无（下游缺省取 `None`） | $\Omega$, $\text{pF}$ | 未耗尽体区的等效电阻与电容；通常由 [field.md](field.md) 按运行时偏压从场算出，器件文件给出时优先采用给定值，两个键须同时给出或同时省略 |
| `electrode_rc` | 可选 | µm、Ω/cm、Ω/□ | 独立电极内的电阻分布与接触位置。字段及单位见下文 |
| `resistive_layer` | 无（可选） | 无 | 阻性层定义对象，含方阻 `"sheet_resistance"`（$\Omega$）或注入参数、单元跨度（`"strips"` 或 `"pads"`）及可选 `"grounded"`、`"coupling"`（原样映射为同名属性） |

#### 物理模型与求解维度

现行实现中，网格仍写在器件 JSON 的单一 `mesh` 段里（如 `mesh.1D_mesh`、`mesh.2D_mesh`、`mesh.gmsh_mesh`、`mesh.plugin`、`mesh.mesher`），供 [field.md](field.md) 求解时及 `raser device --draw` 按需读取；规划设计是将网格从器件文件拆出（器件文件只保留各层厚度、材料、电极在哪一面等固有几何，网格归属 `field` 并由 `field` 段的设置在多套网格间指定），但该拆出与多套网格选配在现行代码中尚未实现。物理模型按名字注册，器件文件按名字选用；每种材料有缺省选用的模型（见 [model.md](model.md)）。

| 键名 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `default_dimension` | 无（未给 `field_dimension` 的常规器件必填） | 无 | 默认场求解维度，取 `1`、`2` 或 `3` |
| `field_dimension` | `default_dimension` | 无 | 覆盖 `default_dimension` 的场求解维度，构造时赋给 `Detector.dimension` |
| `area_factor` | 无（下游 `field` 缺省取 `1.0`） | 1D 为 $\text{cm}^2$，2D 为 $\text{cm}$，3D 无量纲 | 将一维或二维求解的 IV、CV 与比阻抗换算为整块器件总值的面积或长度因子（给出时原样映射为同名属性） |

### 在独立电极内保留击中位置

器件文件可以提供 `electrode_rc`。省略时，程序沿用原来的电路。整面共用一个权重势的连续阻性层仍使用 `resistive_layer`，两种定义互斥。直接使用沉积能量的 `direct_edep` 器件不接受 `electrode_rc`。电极种类由原有的 `electrodes` 确定。下列数量均为正整数，电阻、电容和尺寸必须为有限正数。程序不按材料名称推算电阻。

- 微条在 `electrode_rc` 中给出等分段数 `segments`、每排实际导体范围 `y_um` 和读出端 `readout_end`，在顶层给出 `metal_resistance_ohm_per_cm`（Ω/cm）。按排依次列出递增的 `[起点, 终点]`（µm），单排也列一项。各排的导体长度和分段数相同，导体不能超出本排或共用端点。没有 `layout.rows` 时，单排范围为 `[0, l_y]`。各排使用相同的端点设置，`low` 和 `high` 分别表示 y 较小和较大的一端。
- 程序根据 `cross_section.front_layers` 中读出金属与硅的接触关系确定读出方式，无需另设选项。金属直接接触注入区时，两者属于同一导体，前端直接读出并提供直流通路。若另有偏置电阻，顶层的 `bias_resistance_ohm`（Ω）与 `electrode_rc.bias_end` 必须成对提供。偏置和读出可以同端或异端。
- 当一个电极的全部读出金属都与硅隔着介质时，注入条和金属分别导电，通过电容耦合。交流读出需要 `electrode_rc.implant_resistance_ohm_per_cm`（Ω/cm）、偏置电阻、偏置端和耦合电容。优先使用顶层的 `coupling_capacitance_pF`（单条总耦合电容，单位 pF），否则使用重复条阵列场解的 `metal.coupling`。单条或逐条列出读出接触时，必须显式提供耦合电容。
- 如果截面没有描述读出金属，只要器件或场解给出耦合电容，或器件单列了注入条电阻，程序就要求提供完整的交流读出参数。其余情况按直接读出处理。
- 直接读出的 pad 或像素提供 `grid`（`[nx, ny]`）、`sheet_resistance`（Ω/□）和一个金属接触。单 pad 覆盖器件平面，像素按各自节距单元重复同一结构。矩形接触 `contact` 指定从零开始的 `[x首格, x末格, y首格, y末格]`，包含两端。圆形开窗使用 `opening_radius_um`（µm）。两种接触必须且只能选择一种。圆心在单元中心，半径不能超过短边的一半，格点中心在圆周上或圆外时属于金属。构造 `Detector` 时，若开窗内或金属覆盖区没有格点中心，程序抛出 `ValueError`。每个单元只有一个直接读出端，不支持另外指定条形金属电阻、偏置电阻或耦合电容。
- 缺少必填项、类型错误、截面与电路矛盾、两类设置混用、接触或导体超出范围时，程序抛出 `ValueError`。构建器件电路时，程序检查交流读出是否有可用的耦合电容。

平行板估算使用微条节距乘实际导体长度。垂直条长的二维截面给出 F/cm 时，单条、逐条列出的电极和重复条阵列均使用这段长度换算。器件文件已给出每条总电容时，程序直接使用该值。

在 `electrode_rc` 配置下，`current` 的器件输入记录保留其中的 `grid` 或 `segments` 与 `y_um`。`deposit` 和共享的 `field` 阶段记录省略整个配置。这三个阶段都省略顶层的金属电阻、偏置电阻和耦合电容。运行记录与读出节点始终保留完整参数。

### 库中组件

完整器件清单、尺寸和来源见[器件组件](../components/device.md)。

### 输入输出文件与绘图输出

- **输入文件**：UTF-8 编码的器件 JSON 文件（`<project>/device.json`、`components/device/<device_name>.json` 或显式路径）以及通过 `Detector.file(name)` 解析的附属文件。
- **输出文件与数据集**：无。`core/device` 仅在内存中构造 `Detector` 实例，不写出磁盘数据文件、属性或数据集。
- `raser device --draw <器件>` 不求解场。它根据几何绘图版本 `geometry_version`（`2`）、掺杂图版式 `doping_layout`（`front_implants`）、器件尺寸、电极布局、材料和掺杂计算指纹 `D`；不画掺杂图的器件，`D` 另含 `figures`（`["geometry"]`）。节点记录位于 `<project>/device_draw/<D[:12]>/node.json`，图保存在同一节点的 `plots/` 下，每张都有 PNG 和 PDF 两种格式。命令通过 `<project>/device_draw/plots/` 链接到本次节点的图像目录，并打印这个链接下的文件路径。相同输入复用已完成的节点，输入变化时另建节点。命令先加锁，绘图完成后再原子发布。裸名可触发内置模板复制，路径输入使用所在工程，详见[命令行接口](../cli.md)。命令拒绝向内置模板写入节点或图片。
- `geometry.png` 左侧按所示窗口的真实长、宽和厚度绘制三维视图，正面在 $z=0$。右侧两轴等比例，空间坐标均为线性。底部图例区分读出电极、半导体体区或电极间隙、背电极或偏置接触。局部视图从窗口边缘起算。右图左右两侧的 ⋯ 或上下两侧的 ⋮ 表示该方向只显示了局部。
  - 单焊盘右图是 $x$–$z$ 纵截面，标注材料、宽度、厚度及正背电极。没有单独窗口尺寸的单像素器件也使用纵截面，读出侧按整个节距单元表示。器件提供 `metal_layers` 时，焊盘范围取各面最靠近体区的金属层。二维接触窗位于背面时，读出电极也标在背面。左图只显示底面电极与前侧或右侧底棱重合的部分。内缩的底面电极被体区遮挡，右图仍显示其实际位置和宽度。
  - 条形器件的局部窗口最多显示六条，沿条长方向最多显示与窗口宽度相同的长度。读出条范围取自 `resistive_layer.strips` 占用的格点，或 `2D_mesh` 中同名接触的 `yl`、`yh`。重复接触和阻性层格点阵列均在芯片上居中。超过六条时，重复接触显示六个节距，逐条给出范围的器件选取中间六条，窗口边界取相邻条带间隙的中点，外侧没有相邻条时取芯片边缘。图中只显示条带与窗口相交的部分。缺少横向范围或选中的条带与窗口完全不相交时抛出 `ValueError`。单排右图标明总条数、节距和实际条长。多排右图显示整片芯片，按 `layout.rows` 的 `y_um` 分区，标注每排条数、名义排长和横向节距。分界线表示排界，不能据此推断注入区端点。第一排名义中心处的 `3D slice` 标框按左图窗口的实际尺寸绘制，位于中央平移不变区。
  - 像素阵列最多显示 $6 \times 6$ 个单元。窗口尺寸取自 `e_width_x`、`e_width_y` 或 `window_um`，未提供时标示节距单元。阻性层焊盘按 `resistive_layer.pads` 的格点范围绘制。柱电极使用器件给出的 `column_radius_um`、`readout_column_x_um`、`readout_column_y_um` 和 `ground_columns_um`，只显示单元内的部分。
- `doping.png` 直接计算器件的掺杂表达式，只在器件文件给出一对掺杂表达式、且它在所画的剖面或截面内随位置变化时绘制。没有单对掺杂表达式的器件（未写 `doping`，或分区掺杂 `by_region`）和处处同一浓度的器件只画 `geometry.png`，命令打印一行说明。非有限浓度触发 `ValueError`，错误信息包含变量和器件名。
  - 一维图沿深度显示施主和受主的原始浓度。取两条曲线中不低于 $10^{10}\,\mathrm{cm}^{-3}$ 的最小值 $m$ 和最大值 $M$。没有达到阈值的样本时使用全部正值。对数纵轴范围为 $[10^{\lfloor\log_{10}m\rfloor-1},10^{\lceil\log_{10}M\rceil+0.5}]$，单一正值时上限取 $10M$。零值保持原样，阶跃延伸至图框底边，零区不显示水平线。两条曲线全零时改用线性轴。
  - 二维和三维图显示一个节距内的净掺杂 $N_D-N_A$（$\mathrm{cm}^{-3}$），正值为 n 型，负值为 p 型。横轴是 $x$，深度从零向下增加。三维图取另一横向节距的中点。横向二维器件（`mesh.plugin` 为真）显示 $x$–$y$ 平面，$y$ 从零向上增加。色标使用对称的 `AsinhNorm`，对净掺杂绝对值按上述规则选取 $m,M$，线性宽度为 $10^{\lfloor\log_{10}m\rfloor-1}$，两端为 $\pm 10^{\lceil\log_{10}M\rceil}$。刻度从线性宽度的十倍起，按十的整数次幂对称标出实际浓度和零点。全零时线性宽度和色标半幅均为 1，只标零。
  - 对含深度的截面，`front_implant_limit` 以厚度 35% 至 65% 之间的净掺杂中位数为体区参考值。程序检查前半片内偏离参考值超过其绝对值 10% 的样本。如果存在这类样本，且它们都位于厚度的前 15% 以内，最后一个样本之后首次恢复到体区范围的采样点也不超过厚度的 15%，图中就会并排显示全厚截面和 `Front implants`。放大图从正面重新采样到该恢复点深度的 1.5 倍，两幅图共用同一条色标。背面注入不影响判定。均匀掺杂和横向截面只显示一幅图。

## 参考文献

- [1] S. M. Sze, K. K. Ng, *Physics of Semiconductor Devices*, 3rd ed., Wiley-Interscience (2007), doi:10.1002/0470068329
- [2] E. Tiesinga, P. J. Mohr, D. B. Newell, B. N. Taylor, “CODATA recommended values of the fundamental physical constants: 2018”, Rev. Mod. Phys. 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010
