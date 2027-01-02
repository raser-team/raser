# 事件重建（`core/reconstruction`）

`src/raser/core/reconstruction/` 承接[触发环节](../stages/trigger.md)记录的事例：从[数字化](digitizer.md)写出的 `digitizer.h5` 里读取 `trigger.h5` 所列事例的波形（真实数字化器取量化码 `code` 并按 `lsb_V`、`offset_V` 换回电压，理想数字化器直接读取 `voltage`，单位 $\text{V}$），第 $k$ 个采样点的时刻是 `t0 + k·sampling_period`（$\text{s}$）。该包从每条波形中扣除脉冲前基线并估计电子学基线噪声，按各电极所选触发边沿将负向脉冲翻转为正向脉冲，提取峰值幅度、前沿过阈到达时间（`ToA`）、过阈持续时间（`ToT`）、过阈区间时间重心（`CoG`）、正向主瓣积分面积（`area`）、恒比定时（`CFD`）以及跨电极团簇（cluster）大小与空间重心，并写出 `reconstruction.h5` 文件（多位置实验为 `reconstruction.<位置>.h5`；另保留供外部 Python 脚本直接处理的单事例独立重建类 `InputWaveform`，仿真链不调用它）。输出的事件汇总表 `EventTable` 交给 [统计分析](analysis.md)。

## 物理

### 基线扣除与极性翻转

读出电子学输出的离散电压波形包含前端静态直流偏置与电子学随机噪声，且脉冲方向随收集载流子极性与放大级反相特性而呈现上升沿（正脉冲）或下降沿（负脉冲）。特征提取前，取脉冲到达前的平稳采样段计算基线均值与基线噪声（总体标准差），从原始波形中扣除基线后乘以边沿极性符号，统一转化为基线以上的正向脉冲：

$$t_i = t_0 + i\,\Delta t \tag{1}$$

$$B = \frac{1}{N_{\text{base}}} \sum_{i=0}^{N_{\text{base}}-1} V_i, \qquad \sigma_{\text{noise}} = \sqrt{\frac{1}{N_{\text{base}}} \sum_{i=0}^{N_{\text{base}}-1} (V_i - B)^2} \tag{2}$$

$$v_i = s_{\text{edge}}\,(V_i - B) \tag{3}$$

其中：

- $t_i$：第 $i$ 个采样点（$i = 0, 1, \dots, N-1$）的标称时刻，$\text{s}$；
- $t_0$：该电极第一个采样点的时刻（`digitizer.h5` 的 `t0`，已含时钟相位），$\text{s}$；
- $\Delta t$：采样间隔（`digitizer.h5` 的 `sampling_period`），$\text{s}$；
- $V_i$：第 $i$ 个采样点由码换回的电压（`samples`），$V_i = (c_i - 2^{N_{\text{bit}}-1} + 0.5)\cdot$`lsb_V`$ + $`offset_V`，$\text{V}$，其中 $c_i$ 为码，$N_{\text{bit}}$ 为属性 `bits`；
- $N_{\text{base}} = \lfloor (T_{\text{pre}} / \Delta t)\,(1+10^{-12}) \rfloor$：脉冲前基线采样点数，$T_{\text{pre}}$ 为 `digitizer.h5` 的属性 `pre_window`（$\text{s}$）。如果前窗长度恰好是采样间隔的整数倍，浮点除法的商可能略小于该整数，乘上这个因子可以避免向下取整时少计一个点。第 $i$ 点的时刻是读出波形的起点加时钟相位 $\varphi \in [0, \Delta t)$ 再加 $i\Delta t$，所以前 $N_{\text{base}}$ 个点都在前窗内；
- $B$：脉冲前基线均值（`baseline`），$\text{V}$；
- $\sigma_{\text{noise}}$：脉冲前基线噪声总体标准差（`noise`），$\text{V}$；
- $s_{\text{edge}}$：触发边沿极性系数（无量纲），由 `EDGE_SIGN` 给出，上升沿 `"rising"` 取 $+1.0$，下降沿 `"falling"` 取 $-1.0$；
- $v_i$：扣除基线并翻转为正向后的净电压采样值（`net`），$\text{V}$。

基线扣除与噪声计算对应 `event.py` 中的 `net_pulse(samples, count)`，`count` 必填，由 `baseline_points(pre_window, dt)` 按上式算出，`event_table` 与重建入口共用这一个函数；`samples` 为复数或含非有限值时报错，不让基线变成 NaN 后把脉冲当作未过阈。采样时刻计算与极性翻转在 `event_table.py` 的 `event_table` 中执行；各电极边沿方向由 `chosen_edges` 确定，`reconstruction.edge` 为 `null` 时沿用输入波形文件为各电极记下的 `pulse_edge`（读出链按器件与电子学派生）。所选边沿与某电极脉冲的实际方向相反时，该电极的脉冲留在基线以下：`amplitude` 是基线以上最大的采样，只有噪声或过冲的量级，通常低于 `threshold`，于是 `above = False`，定时与面积列为 `NaN`；过冲达到 `threshold` 时，定时量按过冲算出。`InputWaveform` 则假定输入 `voltage` 已为扣除基线后的正向脉冲。半导体探测器脉冲基线恢复与噪声表征见文献 [1]。

局限：数字化器取 `"brickwall"` 响应时，在整条记录上做频域截断，这是非因果的，脉冲前沿的振铃会漏进前段末尾，正负交替；它对基线均值影响小，会抬高基线噪声的估计。

### 峰值幅度与固定阈值过零定时（ToA 与 ToT）

前沿固定阈值甄别（leading-edge discrimination）在脉冲跨越预设电压阈值 $V_{\text{th}}$ 时产生时间标记。净波形的最大采样值给出脉冲峰值幅度；从峰值所在采样点分别向前、向后搜索首次低于阈值的采样点，在与相邻过阈采样点的连线上作线性插值，得到上升沿过阈到达时间（`ToA`）与下降沿过阈时刻，两者之差即为过阈持续时间（`ToT`）：

$$A = v_{i_{\text{peak}}}, \qquad i_{\text{peak}} = \operatorname{argmax}_{0 \le i < N} v_i \tag{4}$$

$$t_{\text{cross}}(V_{\text{th}};\, i_{\text{below}},\, i_{\text{above}}) = t_{i_{\text{below}}} + \frac{V_{\text{th}} - v_{i_{\text{below}}}}{v_{i_{\text{above}}} - v_{i_{\text{below}}}}\bigl(t_{i_{\text{above}}} - t_{i_{\text{below}}}\bigr) \tag{5}$$

$$t_{\text{ToA}} = t_{\text{cross}}\bigl(V_{\text{th}};\, i_{\text{lead}},\, i_{\text{lead}} + 1\bigr) \tag{6}$$

$$t_{\text{ToT}} = t_{\text{cross}}\bigl(V_{\text{th}};\, i_{\text{trail}},\, i_{\text{trail}} - 1\bigr) - t_{\text{ToA}} \tag{7}$$

其中：

- $A$：基线以上最大脉冲幅度（`amplitude`），$\text{V}$；
- $i_{\text{peak}}$：峰值所在采样点下标（`peak`，无量纲，存在并列最大值时取首个下标）；
- $V_{\text{th}}$：固定过阈电压阈值（`threshold`），$\text{V}$；
- $i_{\text{below}}, i_{\text{above}}$：阈值两侧相邻采样点下标（无量纲），满足 $v_{i_{\text{below}}} < V_{\text{th}} \le v_{i_{\text{above}}}$；
- $t_{\text{cross}}$：相邻两采样点连线越过阈值 $V_{\text{th}}$ 的线性插值时刻，$\text{s}$；
- $i_{\text{lead}}$：从 $i_{\text{peak}} - 1$ 向 $0$ 反向搜索遇到的首个满足 $v_i < V_{\text{th}}$ 的采样点下标（无量纲）；
- $i_{\text{trail}}$：从 $i_{\text{peak}} + 1$ 向 $N - 1$ 正向搜索遇到的首个满足 $v_i < V_{\text{th}}$ 的采样点下标（无量纲）；
- $t_{\text{ToA}}$：上升沿过阈到达时间（`ToA`），$\text{s}$；
- $t_{\text{ToT}}$：脉冲在阈值以上的持续时间（`ToT`），$\text{s}$。

峰值幅度由 `event.py` 中的 `get_amplitude` 计算，阈值过零插值、到达时间与过阈持续时间分别由 `crossing`、`get_ToA` 与 `get_ToT` 计算。仅当 $A > 0$ 且 $A \ge V_{\text{th}}$（`above = True`）时执行定时计算；示例 `config.json` 里 `reconstruction.threshold` 写 `10.0` $\text{mV}$（换算后为 $0.01\ \text{V}$，见 [../stages/reconstruction.md](../stages/reconstruction.md)）。前沿甄别与 `ToT` 测量原理见文献 [1, 2]。

### 恒比定时（CFD）

固定阈值定时会因脉冲幅度涨落引入幅度时间游走（time walk）。恒比定时（constant-fraction discrimination，`CFD`）将甄别阈值设为单个脉冲峰值幅度的固定比例 $f \in (0, 1)$，在峰值前的上升沿上寻找跨过目标高度 $f A$ 的相邻采样箱并作线性插值，从而消除同形状脉冲幅度变化引起的定时游走：

$$V_{\text{CFD}} = f\,A = f\,v_{i_{\text{peak}}} \tag{8}$$

$$t_{\text{CFD}}(f) = \begin{cases} t_{i-1}, & v_i = v_{i-1} \\ t_{i-1} + \dfrac{V_{\text{CFD}} - v_{i-1}}{v_i - v_{i-1}}\bigl(t_i - t_{i-1}\bigr), & v_i \ne v_{i-1} \end{cases} \tag{9}$$

其中：

- $f$：恒比甄别比例（`CFD` 或 `fractions` 的元素，无量纲），满足 $0 < f < 1$；
- $A = v_{i_{\text{peak}}}$：脉冲峰值幅度，$\text{V}$（要求 $A > 0$）；
- $V_{\text{CFD}}$：恒比触发目标电压（`target`），$\text{V}$；
- $i$：从 $i_{\text{peak}}$ 向 $1$ 反向搜索遇到的首个满足 $v_{i-1} \le V_{\text{CFD}} \le v_i$ 的采样点下标（无量纲）；
- $t_{\text{CFD}}(f)$：比例 $f$ 对应的恒比定时时刻（`CFD` 或 `CFD50`），$\text{s}$。

恒比定时由 `event.py` 中的 `get_CFD50(times, samples, CFD, peak)` 计算。`InputWaveform` 缺省取模块常数 `CFD = 0.5`（字典键为 `cfd_label(CFD)`，即 `"CFD50"`）；`electrode_row`（由 `event_table` 对每个已存电极调用）对 `fractions` 中的每个比例分别调用 `get_CFD50`，示例 `config.json` 里 `reconstruction.fractions` 写 `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]`（见 [../stages/reconstruction.md](../stages/reconstruction.md)）。恒比定时甄别原理见文献 [1, 3]。

### 时间重心（CoG）与脉冲积分（area 与 charge）

脉冲在时间轴上的能量集中时刻由过阈区间的时间重心（centre of gravity，`CoG`）表征，脉冲总强度则由主瓣面积积分（`area`）或离散采样点绝对值之和（`charge`）表征。代码从峰值下标 $i_{\text{peak}}$ 向左、右两侧分别扩展连续满足 $v_i \ge V_{\text{th}}$ 的连通区间 $[i_{\text{first}}^{\text{th}},\, i_{\text{last}}^{\text{th}}]$ 与连续满足 $v_i > 0$ 的正向主瓣区间 $[i_{\text{first}}^{0},\, i_{\text{last}}^{0}]$，按下列各式计算：

$$t_{\text{CoG}} = \frac{\sum_{i = i_{\text{first}}^{\text{th}}}^{i_{\text{last}}^{\text{th}}} t_i\,v_i}{\sum_{i = i_{\text{first}}^{\text{th}}}^{i_{\text{last}}^{\text{th}}} v_i} \tag{10}$$

$$S_{\text{area}} = \Delta t \sum_{i = i_{\text{first}}^{0}}^{i_{\text{last}}^{0}} v_i \tag{11}$$

$$Q_{\text{sum}} = \sum_{i = 0}^{N - 1} |v_i| \tag{12}$$

其中：

- $i_{\text{first}}^{\text{th}}, i_{\text{last}}^{\text{th}}$：包含 $i_{\text{peak}}$ 且连续满足 $v_i \ge V_{\text{th}}$ 的起止采样点下标（无量纲）；
- $t_{\text{CoG}}$：过阈脉冲段按采样值加权的时间重心（`CoG`），$\text{s}$；
- $i_{\text{first}}^{0}, i_{\text{last}}^{0}$：包含 $i_{\text{peak}}$ 且连续满足 $v_i > 0$（基线以上）的正向脉冲主瓣起止采样点下标（无量纲）；
- $S_{\text{area}}$：正向主瓣的矩形数值积分面积（`area`），$\text{V}\cdot\text{s}$；
- $Q_{\text{sum}}$：整条波形全部采样点绝对值的离散总和（`InputWaveform.charge`），$\text{V}$。

时间重心由 `event.py` 中的 `get_CoG` 计算，主瓣积分面积由 `event_table.py` 中的 `lobe_area` 计算，两者均在 $A > 0$ 且 $A \ge V_{\text{th}}$ 时由 `electrode_row` 调用。离散绝对值总和式 (12) 由 `event.py` 中的 `get_charge` 计算，仅用于 `InputWaveform`。脉冲积分与质心定时测量见文献 [1]。

### 跨电极团簇与空间重心（cluster）

当载流子在相邻读出电极间发生电荷共享或容性耦合时，单次入射会在多个相邻电极上产生过阈信号。跨电极成簇以幅度为正且达到种子阈值 $V_{\text{amp}}$ 的电极为种子，将每个种子及其紧邻（默认按电极列表下标相差 $1$，含 `resistive_layer` 的器件按一跳物理拓扑邻接）中幅度为正且达到邻近阈值的电极合并为团簇成员集合 $\mathcal{M}$，由此计算团簇电极数、总特征量、一维电极下标重心以及相对真实入射位置的空间误差：

$$N_{\text{clu}} = |\mathcal{M}|, \qquad W_{\text{clu}} = \sum_{j \in \mathcal{M}} w_j, \qquad x_{\text{clu}} = \frac{\sum_{j \in \mathcal{M}} j\,w_j}{\sum_{j \in \mathcal{M}} w_j} \tag{13}$$

$$\Delta x_{\text{clu}} = x_{\text{clu}} - \frac{x_{\text{true}}}{p_x} \tag{14}$$

其中：

- $\mathcal{M}$：并入团簇的读出电极下标集合（从 $0$ 起，无量纲）；
- $w_j$：第 $j$ 号电极的特征权重（`event_table.py` 的 `cluster` 中取峰值幅度 $A_j$ [$\text{V}$]；`event.py` 的 `InputWaveform` 中分别取 `ToT` [$\text{s}$]、`amplitude` [$\text{V}$] 或 `charge` [$\text{V}$]）；
- $N_{\text{clu}}$：团簇包含的电极个数（`cluster_size`），个；
- $W_{\text{clu}}$：团簇内各成员电极特征量之和（`InputWaveform` 中的汇总 `"ToT"`、`"amplitude"`、`"charge"`），单位与 $w_j$ 相同；
- $x_{\text{clu}}$：团簇的一维加权中心（`cluster_center` 或 `gravity_center_*`），以从 $0$ 起的电极下标为单位（无量纲）；
- $x_{\text{true}}$：入射粒子真实 $x$ 坐标（`original_x`），与电极间距 $p_x$（`pitch_x`）同单位；
- $\Delta x_{\text{clu}}$：重建电极重心与归一化真实坐标之差（`gravity_center_*_error`），以电极间距 $p_x$ 为单位（无量纲）。

作业级事件表中的成簇由 `event_table.py` 的 `cluster(amplitudes, threshold, amplitude_threshold, *, neighbors=None)` 计算，输出 $N_{\text{clu}}$、幅度加权的 $x_{\text{clu}}$ 与种子下标 `cluster_seed`（含 `resistive_layer` 时传入一跳物理拓扑 `neighbors`），示例 `config.json` 里 `reconstruction.amplitude_threshold` 与 `reconstruction.threshold` 都写 `10.0` $\text{mV}$（见 [../stages/reconstruction.md](../stages/reconstruction.md)）；下游统计分析直接读取事件表的列，不再经 `InputWaveform` 逐事例重算。单事例独立类 `InputWaveform` 则调用 `event.py` 的 `get_total_amp` 与 `get_gravity_center_and_cluster_size` 计算式 (13)，在 `get_total_data` 中按式 (14) 计算位置误差，并用 `get_conjoined_time` 取 `ToA` 与 `cfd_label(CFD)`；外部脚本可将其 `data` 字典交给 [统计分析](analysis.md) 的 `WaveformStatistics.fill_data`。微条探测器电荷共享与重心位置重建见文献 [4]。

### 像素团簇

独立像素器件（`electrodes == "pixel"` 且不含 `resistive_layer`）的团簇在二维像素阵列上找：权重为正且过阈的像素按八邻域连通成簇，含有种子像素（权重为正且达到种子阈值 $V_{\text{amp}}$）的才算团簇；团簇位置取成员像素几何中心的算术平均，这一层的击中时刻取团簇里幅度最大的像素（种子）的定时量（含 `resistive_layer` 的二维多焊盘器件不走八邻域像素成簇，而走下文阻性层物理四邻域与振幅加权几何重心，表中不含 `clusters` 与 `cluster_pixels` 列）：

$$(x_p, y_p) = \bigl(x_0+(i_x+0.5)\,p_x,\ y_0+(i_y+0.5)\,p_y\bigr), \qquad (\bar{x}_c, \bar{y}_c) = \frac{1}{n_c}\sum_{m=1}^{n_c}(x_{p,m}, y_{p,m}) \tag{15}$$

沉积档在器件平面上居中放置像素阵列，原点为 $x_0=(L_x-n_xp_x)/2$、$y_0=(L_y-n_yp_y)/2$，其中 $L_x,L_y$ 是器件长度，$n_x,n_y$ 是像素数。直接用波形数组成簇时，原点默认为 $(0,0)$。

其中：

- $i_x, i_y$：像素的列、行下标（从 $0$ 起）；电极列表下标 $k = i_x\,n_y + i_y$，$n_y$ 为器件的 `y_ele_num`；
- $p_x, p_y$：器件的像素间距 `p_x`、`p_y`，$\mu\text{m}$；
- $n_c$：团簇的像素数，个；
- $(\bar{x}_c, \bar{y}_c)$：团簇在器件坐标中的位置，$\mu\text{m}$。

由 `pixel_clusters.py` 实现。种子、团簇位置和击中时刻都是这块器件自己的量；把几块器件的团簇拼成径迹在 [统计分析](analysis.md) 里做。

## 算法

### 内置常数

下表列出 `event.py` 与 `event_table.py` 中的全部内置常数与写死在代码中的数值。它们均是模块常量或函数内硬编码值，器件文件与组件文件里没有对应的键：

| 常数或硬编码名 | 取值（按情形分列） | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `MILLIVOLT` | `1.0e-3` | $\text{V/mV}$（代码注释标为 `V`） | `event_table.py`：`tabulate` 将 `threshold` 与 `amplitude_threshold` 从 $\text{mV}$ 换算为 $\text{V}$ 的乘子 |
| `COORDINATE_TOLERANCE_UM` | `1.0e-9` | $\mu\text{m}$ | `event_table.py`：阻性层二维焊盘按同行同列坐标构建轴向正交四邻域时的坐标判等容差 |
| `EDGE_SIGN` | `"rising"`: `1.0`；`"falling"`: `-1.0` | 无量纲 | `event_table.py`：将扣除基线后的净波形 `net` 翻转为正向脉冲的极性乘子 |
| `CFD` | `0.5` | 无量纲 | `event.py`：`InputWaveform` 构造函数的默认恒比定时分数 |
| `cfd_label(fraction)` | `f"CFD{100 * float(fraction):g}"` | 无 | `event.py`：恒比定时结果的键名，比例先转成 Python `float`（`np.float32` 的比例与它存进表里的 `float64` 值同键），百分数取六位有效数字（`0.5` 为 `"CFD50"`，`0.125` 为 `"CFD12.5"`）；`InputWaveform.data` 用 `cfd_label(CFD)` |
| `EVENT_COLUMNS` | `("event", "selected", "cluster_size", "cluster_center", "cluster_seed")` | 无 | `event_table.py`：`EventTable` 中按事例的一维数据集列名元组 |
| `ELECTRODE_COLUMNS` | `("traced", "baseline", "noise", "amplitude", "above", "ToA", "ToT", "CoG", "area")` | 无 | `event_table.py`：`EventTable` 中按事例与电极的二维数据集列名元组 |
| `KINDS` | `"event"`, `"cluster_size"`, `"cluster_seed"`: `"int64"`；`"selected"`, `"traced"`, `"above"`: `"bool"`；其余列缺省: `"float64"` | 无 | `event_table.py`：`event_table` 生成各列 NumPy 数组的数据类型映射 |
| `InputWaveform` 多电极种子阈值 | `ToT` 成簇: `10e-9`；`amplitude` 成簇: `amplitude_threshold`；`charge` 成簇: `0.0` | $\text{s}$ / $\text{V}$ / $\text{V}$ | `event.py`：`InputWaveform.get_total_data` 调用 `get_total_amp` 与 `get_gravity_center_and_cluster_size` 时的硬编码阈值 |

### 每个电极的边沿确定与输入校验

构建事件表前，程序先通过 `chosen_edges` 确定每个电极的脉冲边沿，再在 `event_table` 入口校验全部输入参数：

1. **确定每个电极一个边沿（`chosen_edges(given, derived, electrodes)`）**：
   - 若 `given is None`，直接沿用读出文件为各电极记录的派生边沿列表 `list(derived)`，返回提示列表 `notes = []`。
   - 若 `given` 不为 `None` 且不是 `EDGE_SIGN` 的键（即不是字符串 `"rising"` 或 `"falling"`，列表、字典等不可哈希的值也如此），抛出 `ValueError("edge <given!r>: the thresholds are set on a rising (positive pulses) or a falling (negative pulses) edge")`。
   - 若 `given` 为 `"rising"` 或 `"falling"`，将全部电极的边沿统一设为 `[given] * len(electrodes)`；同时按 `zip(electrodes, derived)` 逐个检查，对所有满足 `edge != given` 的电极生成提示字符串 `"edge <given> given for <name>, whose pulse is <edge>: its pulses are not seen as the readout makes them"` 并收入 `notes` 返回（`tabulate` 会逐条打印该提示，不终止运行）。
2. **校验电极边沿列表（`event_table`）**：检查传入的 `edges` 是否满足 `len(edges) == len(waveforms.electrodes)` 且每个元素均属于 `EDGE_SIGN`。若不满足，抛出 `ValueError("edges <edges>: one of rising or falling for each of <waveforms.electrodes>")`。校验通过后，生成各电极极性符号列表 `polarity = [EDGE_SIGN[edge] for edge in edges]` 与电极名索引字典 `place = {name: k for k, name in enumerate(waveforms.electrodes)}`。
3. **校验恒比比例（`constant_fractions`）**。接受 `numbers.Real` 类型的有限值，包括 `np.float32` 和 `np.float64`，要求转换为 `float` 后严格位于 `(0, 1)`，并拒绝 `bool` 和 `np.bool_`。非法值触发 `ValueError("fractions <wrong>: a constant fraction lies between 0 and 1")`。`cfd_labels` 按百分数的六位有效数字生成 `CFD<percent>` 键名，键名重复时触发 `ValueError("fractions <fractions>: two of them have the same key among <labels>")`。
4. **校验非空事例列表（`event_table`）**：若 `not waveforms.events`（输入的 `Waveforms` 对象中没有任何事例），抛出 `ValueError("the readout holds no event")`。
5. **算基线采样点数（`event_table`）**：$N_{\text{base}} = \lfloor T_{\text{pre}}/\Delta t\,(1+10^{-12}) \rfloor$，$T_{\text{pre}}$ 为 `waveforms.pre_window`，$\Delta t$ 为 `waveforms.dt`；乘 $(1+10^{-12})$ 是为避免 `15e-9/62.5e-12` 这类恰为整数的商在浮点里落成 `239.999…`。$N_{\text{base}} < 2$ 时抛出 `ValueError("the baseline before the pulse holds <N_base> samples of <Ts> s in pre_window <T> s: lengthen readout.pre_window_ns")`，其中 `<Ts>` 是采样间隔、`<T>` 是 `pre_window`，数值都按 Python 的 `:g` 格式。

构造事例行时，电极名必须来自该文件的 `electrodes`，同一事例内各出现一次，并与电压矩阵的行逐一对应。读出波形可以用一个有限实数 `t0` 表示整个事例的起点。逐波形给出 `t0` 时，每条波形必须恰有一个有限实数起点。违反这些条件时，`ValueError` 会给出事例号，以及调用方传入的源文件路径。

### 单电极基线扣除、边沿搜索与插值特征提取

`event_table` 遍历 `waveforms.events` 中的每个事例 `record`（设总电极数为 $W = \text{len}(\text{waveforms.electrodes})$，当前事例采样点数为 $N = \text{record.voltage.shape}[1]$），按以下顺序处理各电极波形：

1. **计算采样时刻并预填未追踪电极**：对每个已保存电极（真实设备已由 `code` 换回电压，理想设备直接读取 `voltage`）按式 (1) 计算长度 $N$ 的采样时刻数组 `times = t0 + np.arange(N) * waveforms.dt`，`t0` 取该电极在 `digitizer.h5` 里的 `t0`，`waveforms.dt` 为 `sampling_period`。为全部 $W$ 个电极初始化未追踪缺省字典 `untraced`：`traced = False`、`above = False`，其余数值列（`baseline`、`noise`、`amplitude`、`ToA`、`ToT`、`CoG`、`area`）以及 `len(fractions)` 个 `CFD` 值均填 `NaN`。不在 `record.electrodes` 中的电极（读出环节未保存波形的通道）保持该缺省状态。
2. **扣除前段内 $N_{\text{base}}$ 点基线并算噪声（`net_pulse(samples, baseline_points)`，`baseline_points` 取 $N_{\text{base}}$）**：对 `zip(record.electrodes, record.voltage)` 中的每个已保存电极 `name`（对应全局列下标 $k = \text{place}[\text{name}]$）及其采样数组 `samples`：
   - `samples` 为复数时抛出 `ValueError("samples of type <dtype>, not real voltages")`，否则转换为 `float64` 数组；
   - 若 $\text{len}(\text{samples}) \le \text{baseline\_points}$（即 $N \le N_{\text{base}}$），抛出 `ValueError("<len(samples)> samples, not more than the <baseline_points> of the baseline")`；
   - 求均值之前检查全部样点，含非有限值时按首个坏点抛出 `ValueError("sample <i> of <len(samples)> is <value>, not a finite voltage")`；
   - 取前 $N_{\text{base}}$ 个点计算均值 `baseline = samples[:baseline_points].mean()` 与总体标准差 `noise = samples[:baseline_points].std()`（`ddof=0`），得到 `net = samples - baseline`。
3. **翻转脉冲极性并定位峰值（`get_amplitude`）**：将净波形乘以该电极的边沿符号 $\text{net}^{+} = \text{polarity}[k] \cdot \text{net}$ 传入 `electrode_row`。调用 `get_amplitude` 求 `peak = int(np.argmax(net+))` 与 `amplitude = net+[peak]`。
4. **过阈判定与未过阈拒绝（`electrode_row`）**：
   - 只有 `amplitude > 0` 且 `amplitude >= threshold` 时才记 `above = True`，并执行步骤 5 至 9。
   - 其余情况记 `above = False`，保留实测 `amplitude`，并将 `ToA`、`ToT`、`CoG`、`area` 和所有 `CFD` 置为 `NaN`。常数零波形在 `threshold = 0` 时也走这条路径，跳过时间重心计算。
5. **前沿过阈搜索与线性插值（`get_ToA` 与 `crossing`）**：
   - 从下标 $i = \text{peak} - 1$ 起按步长 $-1$ 递减至 $0$；
   - 遇到首个满足 $\text{net}^{+}[i] < \text{threshold}$ 的下标 $i$ 时，立即调用 `crossing(times, net+, threshold, below=i, above=i + 1)`：因 $i$ 是从峰值向回看的首个低于阈值点，必有 $\text{net}^{+}[i+1] \ge \text{threshold}$ 且分母 $\text{net}^{+}[i+1] - \text{net}^{+}[i] > 0$，按式 (5) 与式 (6) 线性插值返回过阈时刻；
   - **拒绝情形**：若 $\text{peak} = 0$，或直至 $i = 0$ 仍有 $\text{net}^{+}[i] \ge \text{threshold}$（脉冲在首个采样箱中心已处于阈值之上，无上升沿过零点），`get_ToA` 返回 `None`，`electrode_row` 将 `ToA` 记为 `NaN`。
6. **后沿过阈搜索与 `ToT` 计算（`get_ToT`）**：
   - 内部先调用 `start = get_ToA(times, net+, threshold, peak)`；若 `start is None`（无前沿过阈点），直接返回 `None`；
   - 否则从下标 $i = \text{peak} + 1$ 起按步长 $+1$ 递增至 $N - 1$；
   - 遇到首个满足 $\text{net}^{+}[i] < \text{threshold}$ 的下标 $i$ 时，调用 `crossing(times, net+, threshold, below=i, above=i - 1)` 求下降沿过阈时刻并减去 `start` 返回（此时 `below = i`、`above = i - 1`，比例因子 `part` $\in (0, 1]$，与时间差 $\text{times}[i-1] - \text{times}[i] = -\Delta t$ 相乘为负偏移，交点落在 $\text{times}[i-1]$ 与 $\text{times}[i]$ 之间）；
   - **未回落情形**：若 $\text{peak} = N - 1$，或直至波形末尾 $i = N - 1$ 仍未降至 `threshold` 以下，`get_ToT` 返回 `None`。两种 `None` 都由 `electrode_row` 记为 `NaN`；`InputWaveform` 记为 `None`，多条事例里只要有一条过阈的条没有 `ToT`，`data` 里按 `ToT` 算的 `ToT`、`gravity_center_ToT`、`gravity_center_ToT_error` 都为 `None`，`cluster_size_ToT` 为 `0`。
7. **过阈区间扩展与时间重心（`get_CoG`）**：
   - 令 `first = peak`、`last = peak`；
   - 当 $\text{first} > 0$ 且 $\text{net}^{+}[\text{first} - 1] \ge \text{threshold}$ 时循环递减 `first`；当 $\text{last} < N - 1$ 且 $\text{net}^{+}[\text{last} + 1] \ge \text{threshold}$ 时循环递增 `last`；
   - 取切片 `weights = net+[first:last + 1]`，按式 (10) 返回 `np.sum(times[first:last + 1] * weights) / np.sum(weights)`。
8. **正向主瓣扩展与积分面积（`lobe_area`）**：
   - 令 `first = peak`、`last = peak`；
   - 当 $\text{first} > 0$ 且 $\text{net}^{+}[\text{first} - 1] > 0$ 时循环递减 `first`；当 $\text{last} < N - 1$ 且 $\text{net}^{+}[\text{last} + 1] > 0$ 时循环递增 `last`；
   - 按式 (11) 返回 `float(np.sum(net+[first:last + 1]) * dt)`。
9. **恒比定时搜索与线性插值（`get_CFD50`）**：
   对 `fractions` 中的每个比例 `part`：
   - 计算目标高度 $\text{target} = \text{net}^{+}[\text{peak}] \cdot \text{part}$；
   - **非正峰值拒绝情形**：若 $\text{net}^{+}[\text{peak}] \le 0$（仅当 `threshold <= 0` 时可能出现），返回 `None`，对应 `CFD` 记为 `NaN`；
   - 否则从 $i = \text{peak}$ 起按步长 $-1$ 递减至 $1$，取相邻采样值 $\text{previous\_content} = \text{net}^{+}[i - 1]$ 与 $\text{content} = \text{net}^{+}[i]$，判断闭区间条件 $\text{previous\_content} \le \text{target} \le \text{content}$：
     - 若成立且 $\text{content} == \text{previous\_content}$，返回左箱时刻 `times[i - 1]`；
     - 若成立且 $\text{content} \ne \text{previous\_content}$，按式 (9) 线性插值返回过零时刻；
   - **未命中拒绝情形**：若遍历至 $i = 1$ 仍无相邻采样对满足 $\text{net}^{+}[i - 1] \le \text{target} \le \text{net}^{+}[i]$（例如首箱已高于 `target`），返回 `None`，对应 `CFD` 记为 `NaN`。

### 跨电极成簇与事例选中规则

单个事例的全部电极行计算完毕后，`event_table` 提取各电极幅度列表 `amplitudes = [row["amplitude"] for row in rows]`，调用 `cluster(amplitudes, threshold, amplitude_threshold, neighbors=neighbors)`：

1. **寻找种子候选电极**。候选电极的幅度须为有限正值且达到 `amplitude_threshold`。
2. **并入紧邻过阈电极**。默认（`neighbors=None`）将候选电极与其幅度为有限正值且达到 `threshold` 的左右下标紧邻（$k - 1$ 与 $k + 1$）合并；传入显式对称物理邻接表 `neighbors`（如阻性层器件）时，并入 `neighbors[k]` 中幅度为有限正值且达到 `threshold` 的一跳物理邻居，按下标升序排列为 `members`。
3. **计算团簇量**。有成员时，按式 (13) 计算幅度加权下标重心（正常量程直接点积求和，仅在极端大权重存在浮点溢出风险时按最大权重缩放），取成员中幅度最大的电极下标为 `cluster_seed`，并列时取最小下标。无成员时，返回 `(0, NaN, -1)`，事例的 `selected` 为 `False`。两个阈值都为 `0` 时，常数零波形既不能当种子，也不能成为团簇成员。
4. **组装数组**：全部事例循环结束后，将各列按 `KINDS.get(name, "float64")` 转为 NumPy 数组，其中 `CFD` 重塑为三维形状 `(len(waveforms.events), W, len(fractions))`，封装为 `EventTable` 返回。

`cluster` 默认（`neighbors=None`）在一维电极列表下标上取 $k - 1$ 与 $k + 1$ 为紧邻，同一事例内所有种子候选电极及其过阈紧邻合并为一个团簇。对含 `resistive_layer` 的器件，事件重建严格区分三层独立机制：

1. **按名几何重心（机制 a）**：`resistive_layer_centers(device, electrodes)` 复用 `core/device/geometry.py:physical_electrodes` 校验整数 RC 格点下标、边界范围、非重叠性与文件头电极集合完备性，按 `table.electrodes` 名称直接绑定 `device.device_dict["resistive_layer"]` 物理中心——一维 `strips` 给 $x_{\text{ele}}(e) = x_0 + (m_0 + m_1 + 1)p_x/2$（`cluster_y` 填 `NaN`），二维 `pads` 给 $(x_{\text{ele}}(e), y_{\text{ele}}(e))$（其中 $x_0 = (L_x - N_x p_x)/2$、$y_0 = (L_y - N_y p_y)/2$）。对既定团簇成员集合 $\mathcal{M}$ 求振幅加权几何重心 $\bar{x} = \sum_{j \in \mathcal{M}} A_j x_{\text{ele}}(e_j) / \sum_{j \in \mathcal{M}} A_j$（二维同理求 $\bar{y}$）写入 `cluster_x`、`cluster_y`（$\mu\text{m}$；未选中为 `NaN`，零行表为 `(0,)`）；该定义适用于单条、非等间距、任意电极列序与二维焊盘，不以 `>= 2` 条、等间距或物理列序为前提，且保留既有列（`event`、`selected`、`cluster_size`、`cluster_center`、`cluster_seed`、`amplitude`）原义不变（该列为线性振幅加权几何重心，未做 $\eta$ 非线性校正）。
2. **物理拓扑构簇邻接（机制 b）**：`resistive_layer_neighbors(xs, ys, electrodes)` 与 `resistive_layer_geometry(device, electrodes)` 校验非空唯一电极名、一维有限坐标与中心唯一性，生成与电极列序无关的对称无自环物理邻接表传入 `event_table(..., neighbors=...)` 与 `cluster_members(..., neighbors=...)`（显式传入的 `neighbors` 同样校验非布尔整数、范围、无自环、无重复边与对称性）——一维 `strips` 按物理坐标 $x_{\text{ele}}$ 升序取左右紧邻，二维 `pads` 按轴向正交四邻域（在 `COORDINATE_TOLERANCE_UM` 组最大跨度容差内沿同 $y$ 按 $x$ 升序、沿同 $x$ 按 $y$ 升序取紧邻，拒绝跨容差传递歧义），消除 `threshold < amplitude_threshold` 下的一维列重排漂移和二维跨下标邻居漏吸纳。
3. **$\eta$ 校正与线性缩放前提（机制 c）**：`>= 2` 条、单调物理有序、等间距仅作为 `core/analysis/eta_position.py` 的 $\eta$ 校正与简化线性换算式前提，与阻性层一般几何重心严格分开。

阈值超出量程可达幅度时的报错与记 0 规则见[事件重建环节](../stages/reconstruction.md#单作业重建reconstructionrun-与-reconstruct)第 5 步。

### 单事例独立重建类 `InputWaveform`

`InputWaveform(voltage, t0, dt, original_x, threshold, amplitude_threshold, pitch_x, pitch_y, CFD=0.5)`（`event.py`）供 Python 脚本对已扣除基线且翻正的二维电压矩阵 `voltage`（形状 `(read_ele_num, bins)`）直接提取单事例量：

1. **单电极扫描**：以 `t0` 为首采样箱左边界、`dt` 为采样箱宽，计算箱中心时刻 `times = t0 + (np.arange(len(voltage[0])) + 0.5) * dt`。对每个电极 $i \in \{0, \dots, \text{read\_ele\_num} - 1\}$ 调用 `get_amplitude(voltage[i])` 得 `(amplitude[i], peak_time[i])`（其中 `peak_time[i]` 存的是峰值箱整数下标 `peak`）：
   - 若 $\text{amplitude}[i] < \text{threshold}$，拒绝该电极，将 `amplitude[i]`、`ToT[i]`、`charge[i]` 置为 `0`，将 `ToA[i]`、`CFD50[i]` 置为 `None`；
   - 否则分别调用 `get_ToA`、`get_ToT`、`get_charge`（按式 (12) 计算 `np.sum(np.abs(voltage[i]))`）与 `get_CFD50`（比例为 `CFD`）；`get_ToT` 在前沿无过阈点、或记录结束前未降到 `threshold` 以下时返回 `None`，`ToT[i]` 随之为 `None`。
2. **多通道特征汇总（`get_total_data`）**：初始化 `self.data = {}`，在末尾固定写入 `self.data["original_x"] = original_x`，其余 14 个键按以下三档赋值：
   - **未达种子阈值拒绝档（$\max(\text{self.amplitude}) < \text{self.amplitude\_threshold}$）**：`"cluster_size_ToT"`、`"cluster_size_amplitude"`、`"cluster_charge"` 置为 `0`，其余 11 个键（`"ToA"`、`"ToT"`、`"amplitude"`、`"charge"`、`cfd_label(CFD)`、3 个 `"gravity_center_*"`、3 个 `"gravity_center_*_error"`）全部置为 `None`。
   - **单电极退化档（$\max(\text{self.amplitude}) \ge \text{self.amplitude\_threshold}$ 且 $\text{read\_ele\_num} == 1$）**：`"ToA"`、`"ToT"`、`"amplitude"`、`"charge"`、`cfd_label(CFD)` 取第 `0` 号电极值；3 个 `"gravity_center_*"` 与 3 个 `"gravity_center_*_error"` 均置为 `0`；`"cluster_size_ToT"`、`"cluster_size_amplitude"`、`"cluster_charge"` 均置为 `1`。
   - **多电极条形档（$\text{read\_ele\_num} > 1$）**：
     - `"ToA"` 与 `cfd_label(CFD)` 调用 `get_conjoined_time(time_list, self.amplitude)`：在所有满足 `time_list[idx] is not None` 且 `amplitude[idx] > 0` 的电极中，返回 `amplitude[idx]` 最大的电极对应的时间（无有效电极时返回 `None`；若调用 `get_conjoined_time` 时未传 `amplitude_list`，则在 `remove_none(time_list)` 非空时返回最小值 `min`）。
     - 若 `self.ToT` 里任一条过阈电极的 `ToT` 为 `None`，`"ToT"` 与 `"gravity_center_ToT"` 置为 `None`、`"cluster_size_ToT"` 置为 `0`，不再对 `self.ToT` 求和或求重心；否则分别对 `(self.ToT, 10e-9)`、`(self.amplitude, self.amplitude_threshold)`、`(self.charge, 0.0)` 调用 `get_total_amp(amp_list, amp_thres)` 与 `get_gravity_center_and_cluster_size(amp_list, amp_thres)`：若 $\max(\text{amp\_list}) == 0$ 或不存在严格满足 $\text{amp\_list}[i] > \text{amp\_thres}$ 的种子电极，总和返回 `None`，重心与团簇大小返回 `(None, 0)`；否则将所有满足 $\text{amp\_list}[i] > \text{amp\_thres}$ 的种子 $i$ 及其左右满足 $\text{amp\_list}[i \pm 1] > 0$ 的紧邻并入集合 `new_seeds`，按式 (13) 计算总和、加权下标重心与成员个数（其中 `"cluster_charge"` 存的是 `charge` 团簇的成员电极数 `len(new_seeds)`）。
     - 对 `ToT`、`amplitude`、`charge` 的重心，若不为 `None`，按式 (14) 计算 `gravity_center_* - original_x / pitch_x` 存入 `"gravity_center_*_error"`，否则存 `None`。

`InputWaveform` 面向一维空间分辨的条形探测器（代码注释 `only available for strip detector`、`assume strip, one dimensional spacial resolution`），仅用于链外单事例脚本（仿真链内各环节统一使用 `EventTable`）；多电极的 `ToA` 与 `cfd_label(CFD)` 由 `get_conjoined_time` 取最大幅度通道的定时；`ToT` 与 `charge` 成簇的种子阈值写死为 `10e-9` $\text{s}$ 与 `0.0` $\text{V}$；`threshold`、`amplitude_threshold` 与 `CFD` 由构造参数给出。

### 像素成簇（`pixel_clusters.py`）

独立像素器件（`electrodes` 为 `"pixel"` 且不含 `resistive_layer`）的事件表用同名 `cluster_seed` 列记录二维团簇种子，并提供 `clusters`、`cluster_x`、`cluster_y` 与 `cluster_pixels` 四列，由 `pixel_cluster_columns(fired, weight, seed_threshold, p_x, p_y)` 给出（含 `resistive_layer` 的二维多焊盘器件走上文阻性层物理四邻域与振幅加权几何重心，不含 `clusters` 与 `cluster_pixels` 列）：`fired` 是每个事例过阈像素的布尔数组，`weight` 是各像素用来找种子的量，形状都是 `(events, n_x, n_y)`；`seed_threshold` 是种子阈值：

1. **取过阈像素与找种子的量**：
   - `fired_from_table(table, n_x, n_y)`：`fired` 取事件表的 `above`，`weight` 取 `amplitude`（$\text{V}$），按 $k = i_x\,n_y + i_y$ 重排成 `(events, n_x, n_y)`，`seed_threshold` 取 `amplitude_threshold`；电极数不等于 $n_x n_y$ 时抛 `ValueError`。
2. **成簇与找种子**（`pixel_clusters(fired_event, weight_event, seed_threshold, p_x, p_y)`）：仅在 `fired_event` 为真且 `weight > 0` 的像素上按八邻域找连通分量，并保留至少有一个像素达到 `seed_threshold` 的分量；每个分量按式 (15) 给出 $(\bar{x}_c, \bar{y}_c, n_c)$，种子取分量里 `weight` 最大的像素（并列时取电极下标小的），按种子的电极下标 $k$ 升序排列。
3. **写列**：`clusters` 为团簇数；恰有 `1` 个团簇时 `cluster_x`、`cluster_y`、`cluster_pixels`、`cluster_seed` 取这个团簇的 $\bar{x}_c$、$\bar{y}_c$、$n_c$ 与种子的电极下标 $k$，否则为 `NaN`、`NaN`、`0`、`-1`。单团簇事例按行读取种子电极的定时量，例如 `ToA[row, cluster_seed[row]]`。启用二维成簇的像素波形表（实验声明 `reconstruction.hits` 且取 `"signal"`）里，`cluster_seed` 被二维种子替换，`cluster_size`、`cluster_center` 仍是式 (13) 按电极下标的一维摘要，不随二维成簇改写：两个分开的团簇时 `cluster_center` 可落在两者之间。像素的团簇数、位置与大小读 `clusters`、`cluster_x`、`cluster_y`、`cluster_pixels`。

`table_from_deposits(deposits, slot, device)` 从 `deposit.h5` 读取指定槽位的能量窗。每个事例在该槽位的沉积能量之和必须大于零，并且处于文件所给的上下限内（含边界）。通过判定的事例取该槽位中位于器件与居中像素阵列内且 `pairs > 0` 的步，按 $(\lfloor(x-x_0)/p_x\rfloor,\lfloor(y-y_0)/p_y\rfloor)$ 归入像素，护边区域的步不计入，阵列最远边界上的步归入最后一格。每个像素的权重取这些步的电子-空穴对数之和，用于选种子，种子阈值为 `0`。有权重的像素成簇，团簇坐标按式 (15) 取成员像素中心的算术平均。输出为 `hits="deposit"` 的事件表，含 `event`、`selected`（`clusters > 0`）和五个团簇列。该槽位有合格事例时仍保留每个记录事例一行，窗外事例的团簇数为零。整份作业没有合格事例时写出保留七列的零行表。这个沉积入口只接受独立像素器件，其他器件会引发 `ValueError`。

`table_from_charges(currents, device, threshold, seed_threshold)` 用电流文件里各电极的净电荷 $Q_k$（$\text{C}$）成簇。事例的符号 $s=\operatorname{sign}(\sum_k Q_k)$，像素权重 $w_k = sQ_k$，$w_k \ge$ `threshold` 的像素过阈，团簇须含 $w_k \ge$ `seed_threshold` 的像素；总净电荷为 `0` 的事例没有过阈像素。求和用 `math.fsum`，近零净电荷的符号不随像素顺序变；净电荷非有限（`NaN`、`inf`）时抛出 `ValueError`，报出事例号与电极名。阈值须有限、`threshold > 0`、`seed_threshold >= threshold`，电极数须等于 $n_x n_y$，否则抛出 `ValueError`；只接受独立像素器件。输出 `hits="charge"` 的事件表，每个事例一行，含 `event`、`selected`、五个团簇列和形状为 `(events, electrodes)` 的 `charge`（$\text{C}$），未分段时 `electrodes` 使用电流文件的电极名，两个阈值写进 `charge_threshold` 与 `seed_charge_threshold`。

启用 `electrode_rc` 的独立像素先按电流文件中的源名称核对位置顺序，逐像素累加所有格点的带符号净电荷，再判断像素阈值和种子阈值。事件表的 `electrodes` 使用器件定义的物理像素名，`charge` 每个像素占一列。电流源名称或顺序与器件不符时程序报错。


## 软件实现

### 模块与函数分工

- `event.py`：实现单电极脉冲基线扣除、阈值过零线性插值、恒比定时、时间重心计算以及单事例独立重建类。`net_pulse` 计算并扣除脉冲前 $N_{\text{base}}$ 点基线、给出基线噪声；`get_amplitude`、`crossing`、`get_ToA`、`get_ToT`、`get_CFD50`、`get_CoG` 与 `get_charge` 提取单条正向波形的特征量；`InputWaveform` 配合 `get_conjoined_time`、`get_total_amp`、`get_gravity_center_and_cluster_size` 与 `remove_none` 汇总单事例多条形通道特征。
- `pixel_clusters.py`：实现像素器件的二维成簇。`pixel_clusters` 按八邻域成簇；`fired_from_table` 给出过阈像素；`pixel_cluster_columns` 给出事件表的五列；`table_from_deposits` 由沉积文件、`table_from_charges` 由电流文件的净电荷直接给出事件表；`draw_hitmap` 按像素网格绘制独立像素器件单团簇的二维击中分布（线性坐标轴与线性色标，$x$ 与 $y$ 等比例）。
- `event_table.py`：实现触发筛选解码、作业级多事例特征提取、跨电极成簇、阻性层与独立条/焊盘/像素团簇坐标写入与 `reconstruction.h5` 文件读写。`recorded_waveforms` 按 `trigger.h5` 记录的事例号从 `digitizer.h5` 解码电压波形并校验完整性，返回 `Waveforms`；`lobe_area` 计算包含峰值的正向主瓣积分面积；`electrode_row` 汇总单电极的过阈判定与全部特征列；`resistive_layer_centers`、`resistive_layer_neighbors` 与 `resistive_layer_geometry` 按电极名绑定阻性层一维条或二维焊盘的物理中心并构建与列序无关的物理拓扑邻接表；`cluster_members` 与 `cluster` 执行跨电极成簇（默认按一维下标 `k ± 1`，传入 `neighbors` 时按物理拓扑）并计算幅度加权中心；`chosen_edges` 解析并校验各电极触发边沿；`event_table` 将整个作业的 `Waveforms` 重建为 `EventTable`；`empty_signal_event_table` 构造零行信号表；`write_event_table` 与 `read_event_table` 负责 HDF5 事件表文件的一次性写出与读取；`tabulate` 将毫伏阈值乘以 `MILLIVOLT` 换算为 $\text{V}$、为阻性层器件启用物理邻接构簇并按名写入几何重心 `cluster_x`/`cluster_y`、为独立条/焊盘或启用 `pixels=True` 的独立像素器件写入位置或二维团簇列并写盘，同时打印反向边沿与缺 `ToT` 提示；`reconstruct` 串联 `recorded_waveforms` 与 `tabulate` 完成单作业信号波形事件重建（零触发时打印空表提示）。`recorded_waveforms` 同时返回波形和所有阈值是否可达的判断结果。
- `draw.py`（规划设计，现行代码尚未实现）：规划提供 `draw_features`，调用 `raser.supports.figures` 在数字波形的上升沿一段上标出基线、幅度、阈值线上的 `ToA` 与 `reconstruction.fractions` 各比例的 `CFD` 时刻，并存为 `.png` 与 `.pdf`。

### 核心数据结构

- `EventTable`（`event_table.py`）：单作业重建结果数据类（`@dataclass`），支持 `len(table)` 返回事例行数，包含以下字段：
  - `electrodes`（`list[str]`，无单位）：读出电极名称列表，顺序与二维、三维数据集的电极列顺序一致；
  - `threshold`（`float`，$\text{V}$）：过阈时间、时间重心、主瓣面积及紧邻电极入簇的基线以上电压阈值；
  - `amplitude_threshold`（`float`，$\text{V}$）：团簇种子电极的基线以上幅度阈值；被 `trigger` 记录的事例里找到种子的记为 `selected`；
  - `fractions`（`tuple[float, ...]`，无量纲）：恒比定时的比例元组；
  - `edges`（`list[str]`，无单位）：各电极使用的触发边沿方向列表，元素为 `"rising"` 或 `"falling"`；
  - `columns`（`dict[str, np.ndarray]`）：将列名映射到对应 NumPy 数组的字典，各数组形状、类型与单位见下节 `reconstruction.h5` 数据集表；
  - `hits`（`str`，默认 `"signal"`）：击中来源，`"deposit"` 表示沉积，`"charge"` 表示电流文件的净电荷，`"signal"` 表示波形。
  - `charge_threshold`、`seed_charge_threshold`（`float`，$\text{C}$，默认 `NaN`）：`"charge"` 表的像素过阈与种子阈值，其余表为 `NaN`。
- `InputWaveform`（`event.py`）：单事例独立重建对象，包含以下属性字段：
  - `times`（`np.ndarray`，形状 `(bins,)`，$\text{s}$）：各采样点时刻；
  - `waveforms`（`list[np.ndarray]`，长度为 `read_ele_num`，$\text{V}$）：各电极基线以上正向电压波形；
  - `read_ele_num`（`int`，个）：读出电极数量；
  - `pitch_x`, `pitch_y`（`float`，与 `original_x` 同单位）：$x$、$y$ 方向电极间距；
  - `CFD`（`float`，无量纲）：恒比定时比例（默认 `0.5`）；
  - `threshold`, `amplitude_threshold`（`float`，$\text{V}$）：单电极过阈阈值与团簇种子幅度阈值；
  - `original_x`（`float`，与 `pitch_x` 同单位）：入射径迹真实 $x$ 坐标；
  - `peak_time`（`list[int]`，无量纲）：各电极峰值所在的采样点下标列表；
  - `ToA`, `ToT`, `CFD50`（`list[float | None]`，$\text{s}$）：各电极过阈到达时间、过阈持续时间与比例 `CFD` 处的恒比定时列表（属性名对任何比例都是 `CFD50`）；
  - `amplitude`, `charge`（`list[float]`，$\text{V}$）：各电极峰值幅度与采样点绝对值总和列表；
  - `data`（`dict[str, float | int | None]`）：单事例汇总字典，含 `"ToA"`（$\text{s}$）、`"ToT"`（$\text{s}$）、`"amplitude"`（$\text{V}$）、`"charge"`（$\text{V}$）、`cfd_label(CFD)`（缺省为 `"CFD50"`，$\text{s}$）、`"gravity_center_ToT"` / `"_amplitude"` / `"_charge"`（从 `0` 起的电极下标）、`"cluster_size_ToT"` / `"_amplitude"` / `"cluster_charge"`（个）、`"gravity_center_ToT_error"` / `"_amplitude_error"` / `"_charge_error"`（以 `pitch_x` 为单位的相对位置误差）及 `"original_x"`（与 `pitch_x` 同单位）。

## 接口

使用者能设的只有下表列出的 4 个设置，写在 `config.json` 的 `reconstruction` 段（单值是固定取值，列表是该参数自己的值，不展开扫描）；其余参数（边沿极性系数 `EDGE_SIGN` 及 `InputWaveform` 内部阈值）都写死在代码里。命令与用法见 [../stages/reconstruction.md](../stages/reconstruction.md)。

### 重建配置键与函数参数

`event_table.py` 中的 `tabulate` 与 `reconstruct` 接收以 $\text{mV}$ 为单位的 `reconstruction.threshold` 与 `reconstruction.amplitude_threshold`，乘以 `MILLIVOLT = 1.0e-3` 换算为 $\text{V}$ 后传入 `event_table`（或零触发时的 `empty_signal_event_table`）：

| 段.键 / 参数名 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `reconstruction.threshold` | `10.0` | `config.json`：$\text{mV}$；`event_table` 与文件属性：$\text{V}$ | 单电极过阈判定（`above`）、`ToA`、`ToT`、`CoG`、`area` 计算及团簇紧邻电极并入的基线以上阈值 |
| `reconstruction.amplitude_threshold` | `10.0` | `config.json`：$\text{mV}$；`event_table` 与文件属性：$\text{V}$ | 团簇种子电极的基线以上峰值幅度阈值；被 `trigger` 记录的事例里找到种子的记为 `selected` |
| `reconstruction.fractions` | `[0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]` | 无量纲 | 恒比定时（`CFD`）的幅度比例序列，每个元素须严格位于 $(0, 1)$ 开区间内 |
| `reconstruction.edge` | `null`（沿用输入波形文件的 `pulse_edge`） | 无 | 触发边沿方向，取 `"rising"`、`"falling"` 或 `null`；为 `null` 时 `chosen_edges` 沿用输入波形文件的 `pulse_edge` 属性 |

### 输入文件属性与数据集

`recorded_waveforms(digitizer_path, trigger_path, amplitudes=(), slot="digitizer", edge=None)` 解码 `trigger` 记录事例的数字波形并交给 `event_table`；`amplitudes` 的每项 `(名称, 阈值)`（$\text{V}$）须有限且不超过槽位 `slot` 的 ADC 在 `edge`（取法同 `chosen_edges`）所选边沿上相对基线能给出的幅度，否则经 `require_reachable_amplitude` 抛出 `ValueError`，`reconstruct` 以此核对 `reconstruction.threshold` 与 `reconstruction.amplitude_threshold`：读 `trigger` 节点 `trigger.h5` 的数据集 `event`（`(recorded,)`，`int64`，被记录事例的事例号），再从 `digitizer` 节点的 `digitizer.h5`（多位置实验为 `digitizer.<位置>.h5`，格式见[数字化器](digitizer.md#输出digitizerh5)）取出这些事例，校验文件非空且每个被触发事例均存有非空波形，按式 (1) 的时刻和码换回的电压还原为 `Waveforms(electrodes, dt, events, pulse_edge, pre_window)` 对象，`dt` 取 `sampling_period`，`pre_window` 取同名属性；事件表每一行对应其中一个事例。`digitizer.h5` 的属性与数据集如下：

**输入文件属性（Attributes）**

| 属性名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | 字符串数组 | 无 | 电路全部读出电极名称列表，决定 `EventTable.electrodes` 的列顺序 |
| `sampling_period` | `float64` | $\text{s}$ | 采样间隔 $\Delta t$ |
| `lsb_V` | `float64` | $\text{V}$ | 每档电压，码换回电压用 |
| `offset_V` | `float64` | $\text{V}$ | 量程中心，码换回电压用 |
| `bits` | 整数 | 位 | ADC 位数 $N_{\text{bit}}$ |
| `pre_window` | `float64` | $\text{s}$ | 前段长度，照抄 `readout` 文件；决定基线采样点数 $N_{\text{base}}$ |
| `pulse_edge` | 字符串数组 | 无 | 读出链派生的各电极脉冲边沿方向（`"rising"` 或 `"falling"`），供 `chosen_edges` 作为默认边沿与比对基准 |
| `device` | 字符串 | 无 | 所用的数字化器组件名 |

**输入数据集（Datasets）**

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | 无 | 事例编号，还原为 `EventWaveforms.event` |
| `count` | `(events,)`, `int64` | 点 | 该事例每条已存波形的采样点数 $N$ |
| `stored` | `(events,)`, `int64` | 个 | 该事例存了数字波形的电极数 $M$ |
| `index` | `(sum(stored),)`, `int64` | 无 | 每个已存电极在 `electrodes` 中的下标（从 `0` 起），还原为 `EventWaveforms.electrodes` |
| `t0` | `(sum(stored),)`, `float64` | $\text{s}$ | 该电极第一个采样点的时刻，已含所属设备的时钟相位 |
| `clipped` | `(sum(stored),)`, `int64` | 点 | 该电极被截在最大或最小码的点数 |
| `code` | `(sum(stored * count),)`, `int16` | 无 | 各已存电极的码，按事例切分并换回电压后重塑为 `(M, N)` 的 `EventWaveforms.voltage`（$\text{V}$） |

### 输出 `reconstruction.h5` 文件格式

文件写在 `nodes/reconstruction/<节点号>/reconstruction.h5`（多位置实验为同节点下的 `reconstruction.<位置>.h5`），由 `write_event_table(path, table)` 一次性写出，由 `read_event_table(path)` 读回为 `EventTable` 对象。

**文件属性（Attributes）**

| 属性名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | 字符串数组 | 无 | 读出电极名称列表，与二维、三维数据集的电极维顺序一致 |
| `threshold` | `float64` | $\text{V}$ | 过阈定时、时间重心、主瓣面积及紧邻电极入簇阈值（基线以上） |
| `amplitude_threshold` | `float64` | $\text{V}$ | 团簇种子电极的幅度阈值（基线以上） |
| `fractions` | `float64` 一维数组，形状 `(fractions,)` | 无量纲 | 恒比定时比例数组，与 `CFD` 数据集第 3 维顺序一致 |
| `edge` | 字符串数组 | 无 | 各电极实际使用的触发边沿方向，元素为 `"rising"` 或 `"falling"`（对应 `EventTable.edges`） |
| `hits` | 字符串 | 无 | 击中来源，`"deposit"`、`"charge"` 或 `"signal"`，其余值写入时报错。读取缺少该属性的旧表时，含 `clusters` 且没有 `traced` 和 `amplitude` 的文件识别为沉积表，其余识别为波形表 |
| `charge_threshold`、`seed_charge_threshold` | `float64` | $\text{C}$ | `"charge"` 表的像素过阈与种子净电荷阈值；其余表及缺该属性的旧表为 `NaN` |

沉积表的 `electrodes`、`edge` 和 `fractions` 为空数组，两个电压阈值均为 `0.0`。零行沉积表也写入这些属性和七个形状为 `(0,)` 的数据集。

`empty_signal_event_table(threshold=0.0, amplitude_threshold=0.0, fractions=(), electrodes=(), edges=())` 构造 `hits="signal"` 的零行表。它保留传入的阈值（单位 V）、恒比比例、电极顺序和边沿。若提供边沿，每个电极须有一个有效边沿。各事例列的形状为 `(0,)`，各电极列为 `(0, len(electrodes))`，`CFD` 为 `(0, len(electrodes), len(fractions))`。

**数据集（Datasets）**

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | 无 | Geant4 事例编号 |
| `selected` | `(events,)`, `bool` | 无 | 沉积表为 `clusters > 0`。波形表为 `cluster_size > 0` |
| `cluster_size` | `(events,)`, `int64` | 个 | 团簇包含的电极数（无团簇时为 `0`） |
| `cluster_center` | `(events,)`, `float64` | 电极下标（从 `0` 起） | 团簇的幅度加权电极下标中心（无团簇时为 `NaN`） |
| `clusters` | `(events,)`, `int64` | 个 | 独立像素器件（不含 `resistive_layer`）才有：二维团簇数（式 (15)） |
| `cluster_x`, `cluster_y` | `(events,)`, `float64` | $\mu\text{m}$ | 团簇在器件坐标中的位置。独立像素要求恰有一个团簇（式 (15)），独立条只给出 `cluster_x`，独立单焊盘给出有效面中心；阻性层一维条按名物理中心振幅加权给出 `cluster_x`（`cluster_y` 为 `NaN`），阻性层二维多焊盘按名物理中心振幅加权给出 `(cluster_x, cluster_y)`。未选中或无坐标的轴填 `NaN` |
| `cluster_pixels` | `(events,)`, `int64` | 个 | 独立像素器件（不含 `resistive_layer`）才有：团簇的像素数；团簇数不是 `1` 时为 `0` |
| `cluster_seed` | `(events,)`, `int64` | 无 | 唯一团簇的种子电极下标，从 0 起。波形表按幅度选种子，沉积表按正对数之和选种子，并列时取最小下标。无唯一团簇时为 `-1` |
| `traced` | `(events, len(electrodes))`, `bool` | 无 | 输入 `digitizer.h5` 在该事例中是否存有该电极波形；为 `False` 时该电极所有数值列为 `NaN`、`above` 为 `False` |
| `baseline` | `(events, len(electrodes))`, `float64` | $\text{V}$ | 原始波形开头 $N_{\text{base}}$ 个采样点的算术平均值 |
| `noise` | `(events, len(electrodes))`, `float64` | $\text{V}$ | 原始波形开头 $N_{\text{base}}$ 个采样点的总体标准差 |
| `amplitude` | `(events, len(electrodes))`, `float64` | $\text{V}$ | 扣除基线并按 `edge` 翻正后的最大采样值 |
| `above` | `(events, len(electrodes))`, `bool` | 无 | 波形幅度为正且达到 `threshold` 时为 `True`。为 `False` 时，`ToA`、`ToT`、`CoG`、`area` 和 `CFD` 均为 `NaN` |
| `ToA` | `(events, len(electrodes))`, `float64` | $\text{s}$ | 上升沿越过 `threshold` 的线性插值时刻（未找到过零点或 `above` 为假时为 `NaN`） |
| `ToT` | `(events, len(electrodes))`, `float64` | $\text{s}$ | 从 `ToA` 到下降沿越过 `threshold` 的时间差（无 `ToA`、记录结束前未降到阈值以下或 `above` 为假时为 `NaN`） |
| `CoG` | `(events, len(electrodes))`, `float64` | $\text{s}$ | 包含峰值且连续满足净电压 $\ge \text{threshold}$ 的区间内按采样值加权的时间重心 |
| `area` | `(events, len(electrodes))`, `float64` | $\text{V}\cdot\text{s}$ | 包含峰值且连续满足净电压 $> 0$ 的正向主瓣矩形积分面积 |
| `CFD` | `(events, len(electrodes), len(fractions))`, `float64` | $\text{s}$ | 上升沿越过各 `fractions * amplitude` 的线性插值时刻（未找到过零点、峰值 $\le 0$ 或 `above` 为假时为 `NaN`） |

第 $k$ 号电极（按属性 `electrodes` 的顺序，从 `0` 起）比例 $f$ 的恒比时刻是 `CFD[:, k, j]`，$j$ 为 $f$ 在属性 `fractions` 中的下标。`ToA`、`CoG`、`CFD` 与输入事例的 `t0` 在同一时间轴上（式 (1)），`t0` 留在输入波形文件里。

### 绘图输出

`pixel_clusters.py` 的 `draw_hitmap(table, device, path, slot=None)` 按[出图](../supports/figures.md)约定绘制像素器件单团簇击中的二维空间分布（`hitmap.png` 与 `.pdf`；传入 `slot` 时为 `hitmap_<位置>.png` 与 `.pdf`：`<位置>` 符合正则 `[a-z0-9]+(?:_[a-z0-9]+)*`——小写字母、数字 `0–9` 及单个内部 `_`，如 `ref1`、`dut1`——时原样保留不加哈希；否则把连续非 `[a-z0-9]` 字符折叠为 `_`、去掉首尾 `_`（为空时取 `slot`），再附原始槽位名 UTF-8 字节的 SHA-256 小写十六进制前 6 位，如 `DUT` 变为 `hitmap_dut_<6位哈希>`、`dut-1` 变为 `hitmap_dut_1_<6位哈希>`）：从事件表 `table` 筛选 `clusters == 1` 的全部事例，按 `x`（范围 `[0, device.l_x]`，共 `device.x_ele_num` 个等宽像素箱）与 `y`（范围 `[0, device.l_y]`，共 `device.y_ele_num` 个等宽像素箱；落在该范围之外的坐标不计入）统计每个像素的团簇数，以线性、$x$ 与 $y$ 等比例的坐标绘制：器件任一边长不小于 `HITMAP_MM_SIDE`（$10000\ \mu\text{m}$）时坐标轴为 `x [mm]`、`y [mm]`，否则为 `x [μm]`、`y [μm]`；器件的长边占一个图幅的长边（$6$ 英寸）。没有团簇的像素留白；任一方向的像素数超过 `HITMAP_MARKED_PIXELS`（$300$）时单个像素小到看不见，每个有团簇的像素改在其中心画一个固定大小的圆点，否则逐像素着色。采用 `viridis` 色表与线性色标 `Clusters per pixel`（整数刻度，下限 $1$，上限取最大像素计数与 $2$ 中较大者）。标题为 `<位置>: <N> single-cluster events`（未传 `slot` 时为 `<N> single-cluster events`），$N$ 是画入图中的团簇数。[事件重建环节](../stages/reconstruction.md)仅在独立像素器件的二维成簇表（`"deposit"`、`"charge"`，或声明 `reconstruction.hits` 的 `"signal"`）且至少存在 1 个单团簇事例时将该图写入节点 `plots/` 目录，不满足时不写图、不报错。

> **规划设计（现行代码尚未实现）**：以下单事例波形特征图 `features_<事例号>`（`draw.py` 的 `draw_features` 及 `reconstruction.plots`）尚未实现，当前配置与 `event_table` 无 `plots` / `plot_path` 参数。

`event_table`（规划设计）有两个必给参数 `plots`（`int`，每个作业最多绘制特征图的事例数，单位为个）和 `plot_path`（`str | Path`，输出图片目录路径，无单位；由[事件重建环节](../stages/reconstruction.md)传入 `reconstruction.plots` 与该节点下的 `plots/` 目录）。当 `plots <= 0` 时不画图，也不使用 `plot_path`；当 `plots > 0` 时，程序为每个作业的前 `plots` 个事例调用 `core/reconstruction/draw.py` 中的 `draw_features`，按该事例存了数字波形的电极逐个绘图，并经 `raser.supports.figures` 在 `plot_path` 下同时存为 `.png`（200 dpi）和 `.pdf` 两份文件：单个存波形电极时文件名为 `features_<事例号>`（`<事例号>` 为 `record.event`，无单位）；有多个存波形电极时每个电极画一张，文件名后接 `_electrode_<编号>`（`<编号>` 为该电极在 `waveforms.electrodes` 中从 `1` 起的序号，无量纲）。

每张图以采样时刻 `Time [ns]` 为横轴（按式 (1) 由 $t_0$ [$\text{s}$] 与采样间隔 $\Delta t$ [$\text{s}$] 算出并换算为 $\text{ns}$），以电压 `Amplitude [mV]` 为纵轴（由 $\text{V}$ 换算为 $\text{mV}$）。图上只画脉冲的上升沿一段：从过阈时刻之前到峰值之后，画的是由 `digitizer` 量化码换回的电压，保持原来的极性，不翻正、不扣基线（黑色实线）。在这段波形上标出以下重建量（未算出而取 `NaN` 的量不画）：

- **基线**：基线均值（式 (2) 的 `baseline`）画为灰色点线水平线，图例写 `baseline`；
- **幅度**：峰值所在的电压（基线加上按原极性的 `amplitude`，式 (4)）画为灰色虚线水平线，图例写 `amplitude`；
- **阈值与 `ToA`**：定时阈值 `threshold`（见[峰值幅度与固定阈值过零定时（ToA 与 ToT）](#峰值幅度与固定阈值过零定时toa-与-tot)）画为红色虚线水平线；前沿过阈时刻 $t_{\text{ToA}}$（式 (6) 的 `ToA`）在阈值线上画一个红色方块，图例写 `ToA`；
- **恒比定时 `CFD`**：设置 `reconstruction.fractions` 里的每个比例 $f$ 各画一个点，位于上升沿上时刻 $t_{\text{CFD}}(f)$（式 (8)–(9) 的 `CFD`，见[恒比定时（CFD）](#恒比定时cfd)）、电压为基线加 $f$ 倍幅度处；点旁写比例（如 `30%`），不画竖线，图例写 `CFD` 和比例的范围。

| 文件名 | 内容 | 单位 |
| --- | --- | --- |
| `hitmap.png`, `.pdf`（多位置实验为 `hitmap_<位置>.png`, `.pdf`；`<位置>` 不符合 `[a-z0-9]+(?:_[a-z0-9]+)*` 时转为小写下划线并附原始名 UTF-8 SHA-256 前 6 位十六进制） | 独立像素器件中 `clusters == 1` 事例的 $(\bar{x}_c, \bar{y}_c)$ 二维像素击中计数分布（线性坐标轴、线性色标，$x$ 与 $y$ 等比例，标题写位置与团簇数） | `x`, `y`（`[μm]` 或 `[mm]`）, `Clusters per pixel` |
| `features_<事例号>.png`, `.pdf`（或带 `_electrode_<编号>`；规划设计，待实现） | 数字波形的上升沿一段（原极性），标出基线、幅度、阈值线上的 `ToA` 方块和 `reconstruction.fractions` 各比例的 `CFD` 点（`NaN` 不画）；多个存波形电极时每个电极一张，`<编号>` 从 `1` 起 | `Time [ns]`, `Amplitude [mV]` |

仿真链内的波形统计图由 [统计分析](analysis.md) 直接读取 `EventTable`（`reconstruction.h5`）并联立 `current.h5`、`deposit.h5` 绘制。链外 Python 脚本将 `InputWaveform.data` 传给 `WaveformStatistics.fill_data`，设置实例的 `output_path` 后，直接调用 `WaveformStatistics` 的各拟合与填充方法，绘制时间分辨高斯拟合图、幅度与电荷朗道拟合图、团簇大小分布图、空间重心误差图及 $\eta$ 校准图。

## 参考文献

- [1] H. Spieler, *Semiconductor Detector Systems*, Oxford University Press (2005), ISBN 978-0-19-852784-8, doi:10.1093/acprof:oso/9780198527848.001.0001
- [2] I. Kipnis, T. Collins, J. DeWitt, S. Dow, A. Frey, A. Grillo, R. Johnson, W. Kroeger, A. Leona, L. Luo, et al., “A time-over-threshold machine: the readout integrated circuit for the BABAR Silicon Vertex Tracker”, IEEE Trans. Nucl. Sci. 44 (1997) 289, doi:10.1109/23.603658
- [3] D. A. Gedcke, W. J. McDonald, “Design of the Constant Fraction of Pulse Height Trigger for Optimum Time Resolution”, Nucl. Instrum. Methods 58 (1968) 253, doi:10.1016/0029-554X(68)90473-4
- [4] R. Turchetta, “Spatial resolution of silicon microstrip detectors”, Nucl. Instrum. Methods Phys. Res. A 335 (1993) 44, doi:10.1016/0168-9002(93)90255-G
