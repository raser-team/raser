# 电子学读出（`core/readout`）

`src/raser/core/readout/` 承接 [载流子漂移与感应电流](current.md) 写出的电极时域感应电流（`current.h5`）、[器件场](field.md) 构造的器件等效电路 `DeviceCircuit`、[器件定义](device.md) 的偏置与读出电极配置，以及 [前端读出电路组件](../components/readout.md) 的 SPICE 子电路文件（`.cir`）。该包将器件等效电路与前端放大器链拼入同一张 SPICE 网表，求解各读出通道的瞬态输出电压与频域电压噪声谱，合成时域高斯热噪声并判定脉冲边沿极性，写出 `readout.h5` 文件（多位置实验为 `readout.<位置>.h5`；另提供器件输出端对地短路电流求解与放大级原理图绘制接口）。输出的电压波形与脉冲边沿方向交给 [数字化器](digitizer.md)。

## 物理

### 电流源注入器件电路节点

载流子在器件耗尽层中漂移与倍增时，在各接收极上产生时域分箱感应电流。在等效电路中，各接收极用独立电流源表示，跨接在器件电路对应节点对 $(n_{\text{from},k}, n_{\text{to},k})$ 之间：有非零感应电流的电极采用分段线性（PWL）波形，并在首个时间箱前补一个零电流箱使电路从静止稳态起算；全程为零的电极写成零直流电流源 `I<k> <from> <to> DC 0`：

$$t_{-1} = \frac{1}{2}\Delta t, \qquad t_m = \left(m + \frac{3}{2}\right)\Delta t \quad (m = 0, 1, \dots, n_{\text{bin}} - 1) \tag{1}$$

$$I_k(t_{-1}) = 0, \qquad I_k(t_m) = \bar{I}_{k,m} \tag{2}$$

其中：

- $\Delta t$：感应电流时间箱宽度（代码变量 `dt`），$\text{s}$；
- $n_{\text{bin}}$：单个事例的时间箱数（代码变量 `bins`），箱；
- $t_{-1}$：前置静默箱中心相对于仿真起点（$t = 0$）的时刻，$\text{s}$；`ngspice` 将 PWL 源在最小时间点上的初值视为 $t \le 0$ 一直流过的稳态直流电流，故在 $t_{-1}$ 处固定置零；
- $t_m$：感应电流第 $m$ 个时间箱中心相对于仿真起点的时刻，$\text{s}$；
- $\bar{I}_{k,m}$：第 $k$ 个电极在第 $m$ 个时间箱内的平均感应电流（代码变量 `currents[k - 1, m]`），$\text{A}$；
- $I_k(t)$：注入第 $k$ 个电极电流源节点对 $(n_{\text{from},k}, n_{\text{to},k})$ 的分段线性电流，$\text{A}$；正值表示电流在电流源内部从 $n_{\text{from},k}$ 流向 $n_{\text{to},k}$（平面器件中即从耗尽层背面节点流向接收极 `<e>_pad`；读出极隔着介质时电流也只注入接收极）。

时间箱中心与 PWL 电流源网表行由 `spice.py` 中的 `_bin_centres` 与 `_current_sources` 生成。器件等效电路 `DeviceCircuit` 及其电流源节点映射 `circuit.sources` 由 [器件场](field.md) 的 `planar_circuit`、`device_circuit`、`device_row` 与 `device_grid` 构建，涵盖耗尽层结电容、未耗尽层并联 RC、邻近条间互容、偏置电阻、交流耦合电容及阻性电荷共享层网络。半导体探测器等效电路与感应电流注入模型见文献 [1]，SPICE 独立分段线性源定义见文献 [2]。

### 器件电路与放大器链级联瞬态求解

`solve` 和 `output_noise_spectrum` 按组合后的电路自动选择求解器。器件 RC 网络、独立电流源、线性前端与终端（正电阻、电容、电感、直流电压源、压控电压源）以及读出线缆的无损传输线使用 SciPy 修正节点分析（MNA）。含非线性模型、未解析的子电路实例或行为源等超出这一集合的电路（如含晶体管和二极管的 `SantaCruz`）仍使用 `ngspice`。电阻值非正、子电路定义嵌套、元件参数不受支持或电路存在悬浮孤岛时，程序也交给 `ngspice` 求解。有非零直流激励时，若焊盘仅通过电容连接，程序使用 `ngspice` 求解直流工作点和瞬态。没有直流激励时，电容可以从零电压开始积分。其余奇异或病态的瞬态方程、缺失的电流源节点以及非有限结果会明确报错。

`linear_mna.py` 将各通道的内部节点分开编号。顶层和子电路中的 `gnd`（不区分大小写）均为全局地节点 `0`。程序直接以稀疏格式装配矩阵。矩阵阶数超过 96 时，频域计算在每个频点进行一次稀疏 LU 分解，每批最多求解 8 个输出的伴随方程。整行条形器件的噪声计算保留所有条之间的耦合。令 $G$ 为电导与电压约束矩阵，$C$ 为储能矩阵，$B$ 为按注入方向排列的源矩阵，$P$ 为输出选择矩阵。连续频域传递函数为 $H(s)=P(G+sC)^{-1}B$，其中 $s=j2\pi f$。对于有噪电阻 $k$，取两端之间单位电流到输出 $o$ 的转阻 $Z_{o,k}$，单边电压噪声功率谱为 $\sum_k |Z_{o,k}|^2 4k_B T_k/R_k$。温度为 $300.15$ K 加各电阻的 `dtemp`，`noisy=0` 只排除该电阻的噪声。接口仍返回功率谱的平方根，单位为 $\text{V}/\sqrt{\text{Hz}}$。

瞬态计算保留式 (1)–(2) 的分段线性输入。没有线缆时，程序用 Radau IIA 积分和步长倍增求出一个时间箱内的状态转移，得到各源在箱中心的因果冲激响应。它将响应和电流都补零至至少 $2n_{\text{bin}}-1$ 点，按 FFT 频点相乘并对各源求和，用 `irfft` 还原前 $n_{\text{bin}}$ 个电压值。慢衰减的尾部不会循环回到起点。电流仅在一个时间箱非零时，程序按注入时刻平移冲激响应，避免 FFT 舍入误差影响注入前的静态电压和极小的尾部。

含无损线缆时，程序把相邻箱中心之间的电流斜坡分为 100 个等长子步，用 Radau IIA 推进电路，在线缆两端交换延迟行波。延迟包含非整子步时，程序积分到行波实际出发的时刻，再在相邻子步之间线性插值入射波；余步方程经过行列缩放后检查条件数并求解，避免极短余步的量纲差异导致误报。完整子步仍检查原方程的条件数，奇异或病态方程仍报错。延迟短于子步时，程序联立求解同一步内的入射波。输出仍取原时间箱中心。两端都反射时，误差会随往返次数累积。

瞬态求解需要稠密状态转移矩阵。阶数超过 1024（包括地节点和支路未知量）或下列单个工作数组超过 256 MiB 时，程序在分配前改用 `ngspice`。设时间箱数为 $N$，阶数为 $d$，活跃源数为 $a$，输出数为 $o$，线缆端点数为 $e$。无线缆时，响应数组占用 $8Nd\min(a,o)$ 字节，卷积核占用 $8Nao$ 字节。有线缆时，行波历史占用 $8(100N+1)e$ 字节。该限制只适用于这些数组，FFT 临时数组及最多四个并发事例还会增加总内存。频域噪声与导纳计算不受瞬态限制。

感应电流注入器件电路节点后，在电极电容网络与偏置支路间分流，并经器件输出节点进入各级前端放大器子电路与末级终端负载。器件等效电路、各输出通道独立的放大级实例链与终端负载在同一张 SPICE 网表中联立，构成集总电路微分代数方程组。当电路需要 `ngspice` 时，程序在包含前置静默箱的瞬态区间 $[0, T_{\text{tran}}]$ 上求解输出节点电压，并按分段线性插值采样回各感应电流时间箱中心：

$$T_{\text{tran}} = (n_{\text{bin}} + 1)\,\Delta t \tag{3}$$

$$V_{r,m} = V_r(t_j) + \frac{t_m - t_j}{t_{j+1} - t_j}\bigl[V_r(t_{j+1}) - V_r(t_j)\bigr] \quad (t_j \le t_m \le t_{j+1}) \tag{4}$$

其中：

- $T_{\text{tran}}$：`ngspice` 瞬态分析总时长，$\text{s}$；
- $\Delta t$：时间箱宽度及 `ngspice` `tran` 命令的输出步长，$\text{s}$；
- $t_j, t_{j+1}$：`ngspice` 瞬态求解器写出的相邻离散时刻（代码变量 `solved_times`），$\text{s}$；
- $V_r(t_j)$：第 $r$ 个读出通道输出节点（链中含放大级时为末级放大器输出与负载输入共用的节点 `out<r>`，无放大级仅含负载时为器件输出节点 `circuit.outputs`）在时刻 $t_j$ 的瞬态电压，$\text{V}$；
- $V_{r,m}$：线性插值到第 $m$ 个时间箱中心 $t_m$ 处的通道输出电压，$\text{V}$。

级联网表构建与瞬态求解由 `spice.py` 中的 `_chain`、`write_netlist`、`_transient`、`_run` 与 `solve` 实现；另由 `write_short_circuit_netlist` 与 `short_circuit_currents` 提供将器件各输出端经零电压源 `Vshort<r> <output> 0 0` 对地短路的瞬态短路电流求解（命令行流程不出短路电流，两函数留作脚本与物理契约测试直接使用）。前端放大器链由 `circuit.py` 的 `named_chain` 从 [前端读出电路组件](../components/readout.md) 加载，示例 `config.json` 里 `readout.amplifier` 写的放大器链为 `"SantaCruz+Gali52+Termination50"`（见 [../stages/readout.md](../stages/readout.md)）。SPICE 改进节点分析与瞬态数值积分见文献 [2, 3]。需要 `ngspice` 时，瞬态积分使用其二阶 Gear 法（`.options method=gear`），不用默认的梯形法：耗尽电容接共用节点、该节点经电阻接地时，`ngspice` 41 的梯形法步长塌缩、求解不返回。最大步长取四分之一个时间箱：保留的 PWL 点可能是感应电流源的拐点，`ngspice` 在拐点后以低阶重新起步，求解的误差落在这些拐点上；以 $10\ \text{pF}$ 接 $1\ \text{k}\Omega$ 的单极点（时间常数 $10\ \text{ns}$）、$100\ \text{ps}$ 时间箱为例，按 `ngspice` 默认的一整个时间箱，输出与精确解之差最大为峰值的 $4\times10^{-4}$，取四分之一时为 $5\times10^{-5}$。

### 可选的小信号卷积

`write_waveforms(..., small_signal=False)` 默认对有电流的事例逐个求解瞬态。两种模式均通过 `solve` 自动选择求解器。在上述范围内，线性电路的瞬态和探针响应由 SciPy MNA 计算，`SantaCruz` 等非线性电路的瞬态和探针响应由 `ngspice` 计算。显式启用 `readout.small_signal` 后，程序假设整个电路在静态工作点附近线性且时不变（LTI）。只含线性器件和 `ABCStar`、`BroadBandCividec`、`ChargeSensitiveCremat`、`Gali52`、`Termination50` 这五种 LTI 组件的电路满足该假设，卷积在数学上精确，数值结果仍受瞬态积分、插值和浮点精度影响。`SantaCruz` 内的 BJT 和 ESD 二极管具有非线性，此时卷积只是工作点附近的小信号近似。大脉冲可能产生幅度和时间偏差，程序不会自动切换求解方式。

对每个有电流的源电极 $k$，程序测量各输出的静态电压 $V_{r,\mathrm{rest}}$（无线缆或仅含旧式末级线缆时取前一个零电流时间箱；含内联电缆时由 `dc_outputs` 给出精确直流工作点并在前置缓冲处注入探针），再向单个时间箱注入 $q=1\,\mathrm{fC}$，即电流 $q/\Delta t$。相邻箱中心之间沿用式 (1)、(2) 的分段线性插值。由此得到每安培输入的响应 $h_{r,k}$（V/A）和各事例的输出（V）：

$$h_{r,k}[j]=\frac{V_{r,k}^{\mathrm{probe}}[j]-V_{r,\mathrm{rest}}}{q/\Delta t},\qquad
V_r[m]=V_{r,\mathrm{rest}}+\sum_k\sum_{j=0}^{m}h_{r,k}[j]\,\bar I_{k,m-j}.$$

正向 $1\,\mathrm{fC}$ 探针本身也会引起非线性响应。在 `SantaCruz` 的测试中（3.608 pF、5 ps 时间箱），即使反向脉冲很小，最大波形偏差与参考峰值之比仍有约 $2\times10^{-4}$ 的下限，对应的电压偏差低于电子学噪声。

同一次写出中，完整电路对每个用到的源只求解一次探针响应，响应长度为统一记录窗扣除前段后的箱数。程序分批对事例执行 `rfft` 和 `irfft`，补零到至少 $N_{\mathrm{in}}+N_h-1$ 点，截取相同长度的因果区间，恢复一次静态电压。探针响应由 `solve` 求解，包含内联无损与有损电缆的延迟、反射、衰减与色散（含内联电缆时使用精确直流工作点 `dc_outputs` 与前置缓冲避免短有损电缆前振铃污染基线），以及旧式末级 `readout.cable` 的无损延迟与反射（其频域衰减随后照旧施加）。条形扩展与 `PART_EDGE` 筛选、同种子噪声合成及 HDF5 布局沿用原有流程。无电流事例不触发探针求解。若电流文件中有非零电流的电极在求解电路中没有对应的电流源，`small_signal=True` 会直接抛出 `ValueError`。默认逐事例模式只使用电路已有的源，因此可能写出没有通道的事例。

条形行使用 `part_of` 时，主线程对每个局部电路的每个活跃源串行求解探针。事例少或命中位置分散时，这可能慢于最多使用四核并发的逐事例求解。只有大量事例反复命中相同局部电路和源，复用响应才有机会节省时间。每次写出最多缓存 64 个局部电路与源的组合（`PART_RESPONSES`）。缓存已满时，程序淘汰最久未使用的响应，再次需要时重新求解。每项的复数频谱占用 $16\times N_{\mathrm{out}}\times(\mathrm{nfft}/2+1)$ 字节，其中 $N_{\mathrm{out}}$ 是局部电路的输出数，`nfft` 是变换长度。完整电路不受此上限限制。

### 阻性层网络对一点冲击的响应

电荷 $q$（缺省 $1\ \text{fC}$）落在有阻性电荷共享层的器件上一点 $(x, y)$（单位 $\mu\text{m}$，$0 \le x \le l_x$、$0 \le y \le l_y$；只给 $x$ 一个坐标时 $y$ 取器件中线 $l_y / 2$），按这一点到相邻 RC 格点中心的距离线性分给 RC 格点； RC 格点沿 $x$ 有 $N_x$（`x_ele_num`）个、间距 $p_x$（`p_x`），沿 $y$ 有 $N_y$（`y_ele_num`）个、间距 $p_y$（`p_y`），整体在器件上居中（ RC 格点网络的电路参数见 [器件场](field.md)）。

沿单个轴（以 $x$ 为例），位置换算为以 RC 格点宽度为单位、相对首 RC 格点中心的坐标 $u$，落在两相邻 RC 格点中心之间时按距离线性分给第 $i$ 个与第 $i+1$ 个 RC 格点，超出首 RC 格点中心或末 RC 格点中心时全部分给边缘 RC 格点；两轴的份额相乘得到各二维 RC 格点的份额 $s_{ij}$，并在第一个时间箱内作为矩形电流脉冲 $\bar{I}_{n,0} = s_{ij}\, q / \Delta t$ 注入对应 RC 格点电流源，其余时间箱置零，交给上一节的瞬态求解：

$$x_0 = \frac{l_x - N_x p_x}{2}, \qquad u = \frac{x - x_0}{p_x} - \frac{1}{2} \tag{5}$$

$$s_k^{(x)} = \begin{cases} 1, & u \le 0,\ k = 0 \\ 1 - (u - i), & 0 < u < N_x - 1,\ k = i \\ u - i, & 0 < u < N_x - 1,\ k = i + 1 \\ 1, & u \ge N_x - 1,\ k = N_x - 1 \end{cases} \quad (i = \lfloor u \rfloor) \tag{6}$$

$$s_{ij} = s_i^{(x)} s_j^{(y)}, \qquad n = i N_y + j, \qquad \bar{I}_{n,m} = \begin{cases} \dfrac{s_{ij}\, q}{\Delta t}, & m = 0 \\ 0, & m > 0 \end{cases} \tag{7}$$

其中：

- $q$：注入的点电荷量（代码变量 `charge`，缺省 $10^{-15}\ \text{C}$），$\text{C}$；
- $(x, y)$：冲击点的器件平面坐标（代码变量 `point_um` 解析为 `x_um`、`y_um`），$\mu\text{m}$；
- $l_x, l_y$：器件在 $x$、$y$ 方向的尺寸（代码属性 `my_d.l_x`、`my_d.l_y`），$\mu\text{m}$；
- $N_x, N_y$： RC 格点沿 $x$、$y$ 方向的个数（代码属性 `my_d.x_ele_num`、`my_d.y_ele_num`），个；
- $p_x, p_y$： RC 格点沿 $x$、$y$ 方向的间距（代码属性 `my_d.p_x`、`my_d.p_y`），$\mu\text{m}$；
- $x_0$：居中 RC 格点阵列在 $x$ 轴上的左边界坐标（代码变量 `first_edge`，右边界为 `last_edge` $= x_0 + N_x p_x$），$\mu\text{m}$；$y$ 轴对应边界 $y_0$ 定义相同；
- $u$：以 RC 格点宽度为单位、相对首 RC 格点中心的归一化位置（代码变量 `place`），无量纲；
- $i, j$： RC 格点沿 $x$、$y$ 轴的 `0` 起下标（代码变量 `number = int(np.floor(place))`），无量纲；
- $s_k^{(x)}, s_k^{(y)}$：单轴第 $k$ 个 RC 格点分得的电荷份额（`_along` 返回字典，仅保留非零项，在 $u = i$ 时仅返回 `{i: 1.0}`），无量纲；$y$ 轴用 $l_y, N_y, p_y, y_0$ 按同一公式求得；
- $s_{ij}$：二维 RC 格点 $(i, j)$ 分得的总电荷份额（代码表达式 `part_x * part_y`），无量纲；
- $n$：二维 RC 格点在 `circuit.sources` 中的 `0` 起序号（代码变量 `number = i * y_ele_num + j`），无量纲；
- $\Delta t$：时间箱宽度（代码变量 `dt`，缺省 $10^{-11}\ \text{s}$），$\text{s}$；
- $\bar{I}_{n,m}$：第 $n$ 个 RC 格点在第 $m$ 个时间箱内的平均注入电流（代码变量 `currents[n, m]`；总时间箱数 `bins` 缺省 $2000$），$\text{A}$。

若冲击点落在 RC 格点阵列范围之外（不满足 `first_edge <= here_um <= last_edge`），`shares` 抛出 `ValueError("The point lies at <axis> = <here_um> um, and the RC nodes of the layer reach from <first_edge> to <last_edge> um")`，写明越界坐标与阵列在该轴上的范围；若电路的电流源数 `len(circuit.sources)` 与器件 RC 格点总数 `x_ele_num * y_ele_num` 不等，`impulse_response` 抛出 `ValueError("The circuit has the currents of <len(rc_nodes)> RC nodes, and <det_name> has <count>")`。

多点脉冲响应注入与 RC 格点份额分配分别由 `core/field` 的 `resistive_layer.py` 中的 `shares` 与 `network.py` 的 `impulse_response` 实现。

### 读出端口之间的导纳

器件电路各读出端口（`circuit.outputs`）之间的导纳矩阵按频率给出：第 $j$ 个读出端口加 $1\ \text{V}$ 的交流小信号电压，其余读出端口交流接地，所有感应电流源开路，由此从外面流进第 $i$ 个读出端口的电流即 $Y_{ij}$：

$$Y_{ij}(f) = \left.\frac{I_i}{V_j}\right|_{V_{k \ne j} = 0} \tag{8}$$

其中：

- $Y_{ij}$：第 $i$ 个读出端口对第 $j$ 个读出端口的导纳，$\text{S}$；
- $I_i$：流进第 $i$ 个读出端口的交流电流，$\text{A}$；
- $V_j$：第 $j$ 个读出端口上的交流电压，$\text{V}$；
- $f$：频率，$\text{Hz}$。

`network.py` 的 `admittance(circuit, frequencies_hz)` 在线性电路上用 SciPy 联立求出所有列。其他电路用 `ngspice` 的交流小信号分析逐列求得：对每个 $j$，在器件电路网表上给每个读出端口 $k$ 接一个电压源 `Vport<k> <节点> 0 dc 0 ac <1 或 0>`，仅第 $j$ 个的交流幅度为 $1$，在每个给定频率上读各电压源电流的复数值，其相反数即流进器件的电流。返回形状 `(frequencies, outputs, outputs)` 的复数数组，读出端口次序同 `circuit.outputs`；`frequencies_hz` 为空、含非有限值、非正数或不递增时抛出 `ValueError`。`ngspice` 的 AC 控制块在写出前执行 `unset wr_singlescale wr_vecnames`。每个频点的表格必须恰有一行，每个端口占频率、实部、虚部三列，所有值必须有限，各端口频率须相同，与请求值的差不得超过 `wrdata` 默认九位有效数字的末位半个单位，再加上十进制读写舍入所需的 4 个浮点间隔。数值表不符合要求时抛出 `RuntimeError`。命令行噪声谱不调用该函数，噪声按各通道自身谱独立抽取；`admittance` 留作库函数，供脚本与测试直接使用。

### 给定谱的频域热噪声与时域合成

器件电路与前端放大器链中的有噪电阻及有源器件模型在工作温度下产生平稳高斯电子学噪声。代码先由小信号频域噪声分析求得离散频率点上的单边输出电压噪声幅度谱密度 $S_V(f)$。在长度为波形箱数 $M_{\text{rec}}$ 倍的扩展记录上，代码按频格直接积分功率谱密度，由此唯一确定长度为 $n_{\text{bin}}$ 的零均值平稳多元高斯目标分布 $\mathcal{N}\bigl(0,\,T_{n_{\text{bin}}}(R)\bigr)$，其 Toeplitz 自协方差矩阵由下式定义（滞后 $\ell = 0, 1, \dots, n_{\text{bin}} - 1$）：

$$Q(f) = \operatorname{interp}_{\mathrm{linear}}\!\left(f;\{f_l,S_V^2(f_l)\}_{l=0}^{L-1}\right) \quad (f_0\le f\le f_{L-1}), \qquad Q(f)=0 \quad (f\notin[f_0,f_{L-1}]) \tag{9}$$

$$\Delta P_k = \int_{\max(0,f_k-\Delta f/2)}^{\min(1/(2\Delta t),f_k+\Delta f/2)} Q(f)\,\mathrm{d}f \quad \left(k = 0, 1, \dots, \left\lfloor \frac{N_{\text{rec}}}{2} \right\rfloor\right), \qquad R[\ell] = \sum_{k=0}^{N_{\text{rec}}/2} \Delta P_k \cos\!\left(\frac{2\pi k \ell}{N_{\text{rec}}}\right) \tag{10}$$

定义该目标分布的扩展记录参考构造为在 $N_{\text{rec}}$ 点上独立抽取复高斯傅里叶系数并取逆变换前 $n_{\text{bin}}$ 个点：

$$\sigma_k = \frac{1}{2}\,N_{\text{rec}}\sqrt{\Delta P_k} \tag{11}$$

$$X_k = \begin{cases} \mathcal{N}\!\left(0,\, N_{\text{rec}}^2 \Delta P_0\right), & k = 0 \\[4pt] \mathcal{N}(0, \sigma_k^2) + \mathrm{i}\,\mathcal{N}(0, \sigma_k^2), & 0 < k < \dfrac{N_{\text{rec}}}{2} \\[4pt] \mathcal{N}\!\left(0,\, N_{\text{rec}}^2 \Delta P_{N_{\text{rec}}/2}\right), & k = \dfrac{N_{\text{rec}}}{2}\ (\text{当 } N_{\text{rec}}\ \text{为偶数}) \end{cases} \tag{12}$$

$$v_{\text{noise}}[m] = \frac{1}{N_{\text{rec}}} \sum_{n=0}^{N_{\text{rec}}-1} \widetilde{X}_n\,\mathrm{e}^{\mathrm{i} 2\pi n m / N_{\text{rec}}} \quad (m = 0, 1, \dots, n_{\text{bin}} - 1) \tag{13}$$

其中：

- $f_0 < f_1 < \dots < f_{L-1}$：单边噪声谱的递增采样频率序列（代码变量 `frequencies_hz`），$\text{Hz}$；
- $S_V(f_l)$：频率 $f_l$ 处的单边输出电压噪声幅度谱密度（代码变量 `density`），$\text{V}/\sqrt{\text{Hz}}$；$[f_0, f_{L-1}]$ 范围外谱密度置零；
- $Q(f)$：在给定频率点之间分段线性插值的单边噪声功率谱密度，$\text{V}^2/\text{Hz}$；
- $N_{\text{rec}} = M_{\text{rec}}\,n_{\text{bin}}$：扩展时域记录点数（代码变量 `record`），其中扩展倍数 $M_{\text{rec}} = 256$（代码常量 `RECORD`，无量纲）；
- $\Delta f = 1 / (N_{\text{rec}}\,\Delta t)$：扩展记录的傅里叶频率步长，$\text{Hz}$；$f_k = k\,\Delta f$ 为实傅里叶变换频格中心，$\text{Hz}$；
- $\Delta P_k$：频格内的噪声功率（代码变量 `in_band`），$\text{V}^2$。直流格承接低于 $\Delta f / 2$ 的全部功率，使低频噪声表现为逐事例变化的基线偏移。最后一格止于精确的奈奎斯特频率，频率更高的谱不贡献功率；
- $R[\ell]$：目标平稳高斯序列在滞后 $\ell$ 处的精确自协方差，$\text{V}^2$；
- $\sigma_k$：参考构造中内部频率点复谱实部与虚部各自独立抽取零均值高斯分布的标准差（代码变量 `sigma`），$\text{V}$；在 `irfft` 的 $1/N_{\text{rec}}$ 归一化约定下，内部频率点对时域方差的贡献为 $4\langle(\operatorname{Re} X_k)^2\rangle / N_{\text{rec}}^2 = \Delta P_k$，直流与奈奎斯特实分量的贡献为 $\langle X_k^2\rangle / N_{\text{rec}}^2 = \Delta P_k$；
- $X_k$：单边复傅里叶谱系数（代码变量 `spectrum`），$\text{V}$；$\widetilde{X}_n$ 为按共轭对称展开的双边频谱；
- $v_{\text{noise}}[m]$：第 $m$ 个时间箱中心合成的时域高斯噪声电压，$\text{V}$。

实现中，`prepare_noise_plan` 从 $\Delta P_k$ 构建与式 (10)–(13) 分布数学上精确等价的不可变抽样计划：全零谱或纯直流谱直接走端点快路径（保证纯直流窗严格常值）；短窗（$n_{\text{bin}} \le 32$）直接按最大功率归一化后的式 (11)–(13) 在 $N_{\text{rec}}$ 点上抽样；其余情形（$n_{\text{bin}} > 32$）先分离直流（$k=0$）与奈奎斯特（$k = N_{\text{rec}}/2$）实分量独立叠加，避免大直流拖垮内谱动态范围，再对按最大值归一化的内部频格（$1 \le k < N_{\text{rec}}/2$）按以下两条等价路径之一合成：

- **Wood–Chan 循环嵌入**：当非零内频格占比不低于 $95\%$ 时，一次性以 $N_{\text{rec}}$ 点 `irfft` 求出归一化精确自协方差 $R_{\text{int}}$，依次尝试不小于 $2 n_{\text{bin}}, 4 n_{\text{bin}}, 8 n_{\text{bin}}$ 的偶数快速 FFT 长度 $M$（$M < N_{\text{rec}}/2$）的对称循环延拓。当循环特征值 $\lambda \ge 0$（或极微小浮点舍入负值 $\ge -10^{-14}\lambda_{\max}$ 且截零后重构的前 $n_{\text{bin}}$ 个滞后误差不超过 $10^{-13} R_{\text{int}}[0]$）时采用，每次抽样仅需一次 $M$ 点 `irfft`；
- **切比雪夫频域分组展开**：对含阻带（如砖墙滤波）、长电缆高频截断、窄带谱线或循环嵌入出现负特征值的任意非负谱，将非零内频格归入粗 FFT 网格 $q \in \{0, \dots, M/2\}$（取满足快速长度的偶数 $M$），将中心化后的相位余量 $\mathrm{e}^{\mathrm{i}\theta_k u_m}$ 按 Jacobi–Anger 切比雪夫级数展开至截断误差 $2|J_D(\Theta)| < 10^{-15}$，在各活跃粗格上由归一化切比雪夫矩构造必为半正定的实对称协方差矩阵 $C^{(q)} = G H^{(q)} G^{\mathsf{T}}$ 并取其唯一对称半正定平方根 $C^{(q)1/2} = V \Lambda_+^{1/2} V^{\mathsf{T}}$（消除不同 LAPACK 实现间特征向量符号与简并子空间取向差异），抽样时对每个活跃粗格抽取 $D$ 组复标准正态并经批处理 $M$ 点 `irfft` 与切比雪夫基加权求和还原时域波形。

频域噪声谱由 `spice.py` 的 `output_noise_spectrum` 与 `job.py` 的 `noise_spectra` 在频段 $10^3\ \text{Hz}$（`LOWEST_NOISE_HZ`）至 $0.5 / \Delta t$ 上求解。器件等效电路的电阻取器件文件的 `temperature`（K），生成电阻行时就写进行内（见[器件场](field.md)的器件电路参数）。对支持调温的放大器链，读出环节默认采用本槽位的器件温度，显式设置 `readout.amplifier_temperature_K` 时采用指定值。`chain_at` 通过 `dtemp` 调整前端与终端有噪电阻的温度，只改变热噪声 $4k_B T/R$ 中的 $T$，保持元件值和增益不变。频带功率积分与时域随机合成由 `spectral_noise.py` 的 `band_power`、`prepare_noise_plan`、`noise_from_bin_power` 与 `noise_from_spectrum` 实现。`write_waveforms` 的 `noise_seed` 是必给参数，由环节传入 `readout` 自己的种子（热噪声），这个种子进 `readout` 节点的指纹；为整数时叠加噪声，为 `None` 时输出无噪声波形。导体热噪声与频域传输噪声分析见文献 [2, 4, 5]，由单边功率谱密度经复高斯频谱逆变换生成平稳高斯噪声时序的方法见文献 [6]。

### 等效噪声电荷

等效噪声电荷（ENC）是信号电荷除以信噪比 [10]。信噪比是未加噪声的输出脉冲峰值与输出噪声均方根之比：

$$\text{ENC} = \frac{|Q|}{e}\,\frac{\sigma_V}{\max_t\left|V(t)-V_{\mathrm{rest}}\right|}, \qquad \sigma_V^2 = \int S_V^2(f)\,\mathrm{d}f, \qquad Q = \int I(t)\,\mathrm{d}t$$

其中：

- $I(t)$：电极的感应电流，$\text{A}$；$Q$ 是它的净电荷，$\text{C}$；
- $V(t)$：记录窗内的输出电压，$\text{V}$；$V_{\mathrm{rest}}$ 是没有电流时的输出；
- $S_V(f)$：输出噪声幅度谱密度，$\text{V}/\sqrt{\text{Hz}}$；接有线缆时，$V$ 与 $S_V$ 都取线缆之后的；
- $e$：元电荷，$\text{C}$；ENC 以电子数计。

`readout.h5` 给出两种 ENC：

- **瞬间注入**（`enc_injection`）：每个输出一个数。电荷在一个时间箱内注入同名电极，对应实验中经标定电容注入电荷的测量。注入点是器件电路里的电极；电极与前放之间有耦合电容时，这与在前放输入端注入不同。
- **事例**（`enc`）：每个事例一个数，取净电荷绝对值最大的电极。$Q$ 是这个电极自己的净电荷，$V(t)$ 是本事例所有电极的电流共同产生的输出。

只有一个电极有电流时，`enc` 与 `enc_injection` 之差来自电荷收集时间：收集越慢，峰值越低，`enc` 越大。几个电极都有电流时，其余电极的信号也耦合进峰值，`enc` 会比这个电极单独有电流时大或小，这时比较噪声应看 `enc_injection`。

使用时注意：

- 噪声来自器件电路的电阻和前端，不含器件漏电流的散粒噪声；
- 噪声只计 $10^3\ \text{Hz}$ 至 $0.5/\Delta t$。没有成形级的前放，更低频的噪声不可忽略，这时得到的 ENC 偏低；
- 记录窗在脉冲到峰之前就结束时，两种 ENC 都偏高。记录窗的后段由 `readout.max_post_window_ns` 限制，见“读出的时间窗”；
- 输出与电流文件的电极不同名的器件（阻性层）不写 ENC。

### 读出线缆

信号从前端放大器经同轴电缆送往示波器，电缆会带来传输延迟、阻抗失配时的信号反射，以及随频率增大的衰减与色散。本节给出所有电缆共用的分布参数与损耗公式 (14)–(16)，并说明旧式末级配置 `readout.cable`（位于末级放大器与终端负载之间）的两段式算法：延迟与反射在电路中用无损传输线求解，频率相关的衰减与色散在电路求解完成后在频域乘以由产品数据表拟合的解析传递因子。若在放大器链中将电缆写成内联 `cable` 级，则采用下一节[电缆作为电路中的一级](#电缆作为电路中的一级)的完整端口耦合求解（含多次反射损耗与电缆自身热噪声）。延迟因此成为读出波形的一部分，下游 [数字化器](digitizer.md)、触发与重建都不必感知模拟线缆的存在。

线缆视作特性阻抗为 $Z_0$（$\Omega$）、传播速度为 $v$（$\text{m/s}$）的传输线，由真空光速 $c = 299792458\ \text{m/s}$ 与无量纲速度因子 $\text{VF}$ 确定；第 $r$ 个输出通道的线长为 $\ell_r$（$\text{m}$），其单位长度电感 $L'$（$\text{H/m}$）、单位长度电容 $C'$（$\text{F/m}$）与纯传输延迟 $\tau_r$（$\text{s}$）为：

$$v = c \cdot \text{VF}, \qquad L' = \frac{Z_0}{v}, \qquad C' = \frac{1}{Z_0 v}, \qquad \tau_r = \frac{\ell_r}{v} \tag{14}$$

高频损耗与色散按频率 $f$（$\text{Hz}$）的复传递因子作用在信号上，两个损耗系数 $a_s$、$a_d$ 由组件给定的两个频率 $f_1, f_2$（$\text{Hz}$）处的单位长度衰减 $A_1, A_2$（$\text{dB/m}$）联立解出：

$$H_r(f) = \exp\!\left(-\ell_r \bigl[a_s \sqrt{f}\,(1 + \mathrm{i}) + a_d f\bigr]\right) \tag{15}$$

$$A_j = 8.686\,(a_s \sqrt{f_j} + a_d f_j) \quad (j = 1, 2) \tag{16}$$

其中：

- $Z_0$：线缆特性阻抗，$\Omega$；
- $c$：真空光速，取精确值 $299792458\ \text{m/s}$；
- $\text{VF}$：线缆速度因子（无量纲）；
- $v$：信号在线缆中的传播速度，$\text{m/s}$；
- $L', C'$：线缆单位长度分布电感（$\text{H/m}$）与分布电容（$\text{F/m}$）；
- $\ell_r$：第 $r$ 个输出通道对应的线缆长度，$\text{m}$；
- $\tau_r$：第 $r$ 个输出通道线缆的纯传输延迟，$\text{s}$；
- $f$：频率，$\text{Hz}$；
- $H_r(f)$：第 $r$ 个输出通道线缆的频域复传递因子（无量纲，且 $H_r(0) = 1$）；
- $a_s$：导体趋肤效应损耗系数，$\text{Np}\cdot\text{m}^{-1}\cdot\text{Hz}^{-1/2}$；其衰减项与相移项同为 $a_s\sqrt{f}$（乘以 $1 + \mathrm{i}$），是因果的趋肤效应形式；
- $a_d$：介质损耗系数，$\text{Np}\cdot\text{m}^{-1}\cdot\text{Hz}^{-1}$；
- $f_1, f_2$ 与 $A_1, A_2$：组件提供的两个参考频率（$\text{Hz}$）及其对应的单位长度衰减（$\text{dB/m}$），换算系数 $8.686 = 20 / \ln 10$（$\text{dB/Np}$）。

为什么分两部分：`ngspice` 46 的有损传输线元件（`LTRA`）只接受常数的单位长度电阻与电导，不包含随频率变化的趋肤效应与介质损耗；同时 `ngspice` 不支持 HSPICE 中支持频变 RLGC 的 `W` 元件（实测报错）。常数电阻的 `LTRA` 在 $1\text{–}3\ \text{m}$ 线缆上会漏掉色散带来的 $6\text{–}57\ \text{ps}$ 的 CFD 推迟，并把幅度损失高估 $3\text{–}14\%$（在 $0.2\text{–}2\ \text{ns}$ 上升时间的脉冲上比较），因此不采用；而分段 RLGC 加趋肤效应梯形网络虽可在 `ngspice` 中搭建，但每米需要上百段，在几百上千个通道时会导致网表过大。

旧式末级 `readout.cable` 两段式算法的近似与局限（内联 `cable` 级不受第 1、3 条限制，见下一节）：

- 损耗只作用在从放大器到示波器的那一趟上，阻抗失配时反射回来的波的额外损耗不计，两端接近匹配时可以忽略。
- 介质损耗按常数损耗角处理，略去它带来的很小的相移修正。
- 放大器噪声经过电缆，输出噪声谱密度乘 $|H_r(f)|$，电缆自身的热噪声不计。

例子：Belden 8259（RG58，$Z_0 = 50\ \Omega$，$\text{VF} = 0.66$）产品数据表给出 $100\ \text{MHz}$ 处衰减为 $17.7\ \text{dB}/100\ \text{m}$、$1000\ \text{MHz}$ 处为 $74.8\ \text{dB}/100\ \text{m}$，由式 (16) 解得 $a_s = 1.72\times 10^{-6}\ \text{Np}\cdot\text{m}^{-1}\cdot\text{Hz}^{-1/2}$、$a_d = 3.17\times 10^{-11}\ \text{Np}\cdot\text{m}^{-1}\cdot\text{Hz}^{-1}$；回算 $400\ \text{MHz}$ 为 $40.9\ \text{dB}/100\ \text{m}$，与数据表 $40.7\ \text{dB}/100\ \text{m}$（$12.4\ \text{dB}/100\ \text{ft}$）相符。其单位长度参数为 $L' = 2.53\times 10^{-7}\ \text{H/m}$、$C' = 101\ \text{pF/m}$（数据表 $30.8\ \text{pF/ft}$，一致），$1\ \text{m}$ 纯延迟为 $5.05\ \text{ns}$（`ngspice` 实测 $5.06\ \text{ns}$）。见文献 [7]。10 pF 器件经 1 m 线缆直连 50 Ω 负载时，5 ps 分箱、衰减时间为 1 ns 的指数脉冲在陡峭前沿到达处的无损线电压误差约为参考峰值的 1.7×10⁻⁴（参考解使用稠密 PWL 和 `dt/32` 最大步长）。

### 电缆作为电路中的一级

以下关系适用于线性电路与含晶体管/二极管等非线性器件的电路（涵盖逐事例大信号瞬态 `small_signal=False`、小信号卷积 `small_signal=True` 与频域热噪声分析）。对每段内联电缆，在实际连接的两个节点之间使用式 (14)–(16) 的参数。以该段特性阻抗 $Z_0$ 为参考，令 $a_1,a_2$ 为两端入射功率波，$b_1,b_2$ 为出射功率波。对 $f\geq0$，单程传输系数为 $p=H_r(f)\exp(-2\pi\mathrm{i} f\tau_r)$。在两端联立求解

$$
b_1=p\,a_2+n_1,\qquad b_2=p\,a_1+n_2.
$$

端口失配引起的反射每次通过电缆都乘一次 $p$。器件、放大器及负载产生的噪声从各自的节点进入电路。前放之前的电缆改变器件看到的输入阻抗。以单向的 `Gali52` 模型为例，主放前的电缆传输前放信号和噪声，主放自身的输出噪声不经过这段线。电缆移到主放之后，主放的输出噪声也经过电缆。两种情况下都按负载所在节点的响应计算负载噪声。

每段均匀无源电缆沿用电路温度 $T=300.15\,\mathrm K$（27 °C）计算热噪声 [4,5]。在上述匹配参考下，两端自身发出的噪声波互不相关，各自的单边功率谱密度为 $k_\mathrm{B}T(1-|p|^2)$，单位为 $\mathrm{W/Hz}$。各段独立。零长度表示直接相连，既无传播延时也无附加噪声或衰减。

**时域瞬态求解（`spice.solve` 与 `job.write_waveforms`）**：

- 零长度内联电缆直接短接两端节点；无损内联电缆（$a_s = a_d = 0$）在组合电路中作为无损传输线 `T` 元件直接联立求解（线性电路走 `linear_mna`，非线性电路走 `ngspice`）。
- 含有损内联电缆（$a_s > 0$ 或 $a_d > 0$）时，`spice.solve` 按有损电缆所在位置将电路划分为若干连通子块，先用零伏直流源短接各切口求出精确直流工作点及两端稳态直流行波，再在各子块之间执行 Bergeron 行波 Gauss–Seidel 波形松弛（多轮强反射时启用 Anderson 加速；无器件源且入射波恒为直流的子块直接保持直流不启动求解，各切口按电缆级名共享同级幅度尺度使多通道单侧激励下静默通道不受数值噪声拖累且不受下游增益遮蔽；相对残差容限 $10^{-5}$，相邻含 `ngspice` 的切口及含 `ngspice` 系统的输出残差额外允许 $10^{-9}\,\text{V}$ 绝对容限，纯线性切口为 $0$）：
  - 每个切口在两端各自接以匹配阻抗 $Z_0$ 及等效入射波源（线性子块用 Norton 电流源走 SciPy `linear_mna`，含晶体管/二极管等非线性子块用 Thévenin PWL 电压源走 `ngspice`），单块内完整保留大信号非线性行为；
  - 离开端口的扰动电压行波 $v_{\text{out}} - v_{\text{out,dc}}$ 经 `cable.propagate_wave` 在频域乘以精确单程传递因子 $p(f) = H_r(f)\exp(-2\pi\mathrm{i} f\tau_r)$ 传至对端（在窗口末端之后附加至多 128 箱的 $C^1$ 余弦平滑过渡段再补零，避免慢衰减尾在零相位介质损耗下产生边界振铃）；
  - 每次经过有损电缆的反射波都同样承受色散与频变衰减，且与 `noise_spectra`、`through_cable` 采用完全一致的 $p(f)$；
  - `write_waveforms` 在 `small_signal=False`（默认逐事例大信号）和 `small_signal=True`（分批小信号卷积，采用 `dc_outputs` 精确直流工作点与前置缓冲避免极短有损电缆的频域前振铃污染基线）两种模式下均通过 `solve` 支持内联有损与无损电缆，并在窗口长度中计入所有通道的最大内联传播延迟（$n_{\text{extra}}$），在条形行局部电路扩展（`part_of`）与小信号模式中经 `subset_chain` 将内联电缆按子电路输出集合切片；`chain_sign`、`post_window` 与 `draw_chain.impulse_response` 通过 `probe_chain` 取各段最大通道长度映射到单通道探针并扣除传播延迟（`post_window` 同时保证末次越界之后经过至少一个完整往返延时 $2\tau$ 均低于回落阈值，确保长电缆失配回波不被漏检），`network.impulse_response`（`--draw network`）经 `network_bins` 按最大内联传播延迟自动扩窗；`schematic.connected` 与 `draw_chain.schematic` 将内联 `Cable` 级绘作两端口同轴电缆方块。
  - 内联 `Cable` 级不能与旧式末级 `readout.cable` 同时使用，否则抛出 `ValueError`；单张瞬态网表导出接口 `write_netlist` 不支持有损内联电缆，调用时抛出 `ValueError` 并提示改用 `spice.solve`。

**频域噪声谱（`job.noise_spectra`）**：`noise_spectra` 按 `stages` 的顺序处理各段 `Cable`，按每个输出的线长分别求谱。以流入电缆的电流为正，入射波和出射波分别为

$$
a=\frac{V+Z_0 I}{2\sqrt{Z_0}},\qquad b=\frac{V-Z_0 I}{2\sqrt{Z_0}}.
$$

因此，线性求解器在两端的 $V-Z_0 I$ 方程中分别加入 $2\sqrt{Z_0}\,n_i$，其单边电压噪声功率谱密度为 $4 Z_0 k_\mathrm{B} T(1-|p|^2)$，单位为 $\mathrm{V^2/Hz}$。

含晶体管的电路由 `ngspice` 逐频点计算。谐振回路按当前分析频率 $f>0$ 设置，直流工作点单独求解。令 $A=-\ln|p|$，在无损传输线上串联匹配的 T 型衰减器，两臂各为 $Z_0\tanh(A/2)$，中间对地电阻为 $Z_0/\sinh A$。传输线承担全部相移。每臂并联一个并联谐振回路，中间支路串联一个串联谐振回路，都在当前频率谐振，取 $L=Z_0/(2\pi f)$、$C=1/(2\pi f Z_0)$。这样直流直接通过，三个电阻在分析频率提供所需损耗与热噪声，无需再加入 $n_i$。无损时只使用传输线。两种求解器都不再对输出谱额外施加线损。

为避免大衰减下对地电阻过小影响直流工作点，电容位于对地支路的输入端，电阻位于地端。`ngspice` 将衰减器等分为串联的匹配衰减器，每段的电压传输系数至少为双精度机器精度的平方根。传输线仍只计算一次相移。若该段电缆在最高分析频点的电压传输系数已下溢为零，程序抛出 `ValueError`。

核心函数 `named_chain(amplifier, outputs=...)` 接受[按位置连接电缆](../stages/readout.md#按位置连接电缆)中单个位置的 `amplifier` 对象，`outputs` 提供该位置的实际输出名。调用 `solve`、`write_waveforms` 或 `noise_spectra(chain, circuit, lowest_hz, highest_hz)` 时，`chain` 是返回的电路，`circuit` 是器件等效电路，频率上下限满足 $0<f_\mathrm{min}<f_\mathrm{max}<\infty$。`noise_spectra` 返回频率序列（Hz）和按 `circuit.outputs` 排列的单边电压噪声幅度谱密度（V/√Hz），数组形状为 `(输出数, 频点数)`。电缆长度不全、含负值或组件损耗系数为负时，计算会报错。原有 `readout.cable` 仍使用上一节的末级滤波算法。

单频校验取等温的 $50\,\Omega$ 源和负载。令 $G=|p|^2$，以 $k_\mathrm{B}TZ_0$ 为单位，负载两端的电压噪声功率谱中，源、电缆和负载分别贡献 $G$、$1-G$ 和 $1$，总和为 $2$。用 1 m Belden 8259 在 1 GHz 的插入损耗构造匹配的电阻 T 型衰减器，可以独立核对这三项。该校验只涉及匹配条件下的单频噪声功率。

### 输出脉冲的极性

读出通道输出电压脉冲相对静态基线的偏离方向（向上为正脉冲 `"rising"`，向下为负脉冲 `"falling"`）由读出电极收集的载流子电荷符号与前端放大器链的净传递极性共同决定。相对背电极处于高电势的读出电极收集电子（负电荷），处于低电势的读出电极收集空穴（正电荷）；放大器链对正输入电荷产生正响应或反相产生负响应，两者符号相乘给出输出脉冲极性：

$$V_{\text{above}} = \begin{cases} V_{\text{bias}}, & \text{若读出电极为偏置电极 } \text{bias.electrode} \\ -V_{\text{bias}}, & \text{其余读出电极（非偏置电极接地）} \end{cases} \tag{17}$$

$$s_q = \begin{cases} -1, & V_{\text{above}} > 0\ (\text{收集电子}) \\ +1, & V_{\text{above}} < 0\ (\text{收集空穴}) \end{cases}, \qquad s_{\text{chain}} = \operatorname{sgn}\!\bigl(V_{\text{probe}}(t^*) - V_{\text{probe}}(t_0)\bigr) \tag{18}$$

$$\text{edge} = \begin{cases} \text{"rising"}, & s_q \cdot s_{\text{chain}} > 0 \\ \text{"falling"}, & s_q \cdot s_{\text{chain}} < 0 \end{cases} \tag{19}$$

其中：

- $V_{\text{bias}}$：器件文件 `bias.voltage` 设定的偏置电压，$\text{V}$；
- $V_{\text{above}}$：读出电极相对于另一电极的电势差（代码变量 `above`），$\text{V}$；
- $s_q \in \{-1, +1\}$：读出电极收集的载流子电荷符号（`collected_charge_sign` 返回值，无量纲）；
- $V_{\text{probe}}(t)$：在结电容 $C_{\text{probe}} = 10^{-12}\ \text{F}$ 的探针平板电路上注入 $Q_{\text{probe}} = +10^{-15}\ \text{C}$ 正电荷时放大器链的瞬态输出电压，$\text{V}$；静止参考电平 $V_{\text{probe}}(t_0)$ 在不含内联电缆时取电荷注入前首箱（下标 `0`），含内联电缆时取精确直流工作点 `dc_outputs`（且探针窗口自动按最大内联延时延长），$t^* = \arg\max_t |V_{\text{probe}}(t) - V_{\text{probe}}(t_0)|$ 为输出偏离静态值绝对值最大的时刻；
- $s_{\text{chain}} \in \{-1, +1\}$：放大器链对正输入电荷的净传递极性符号（`chain_sign` 返回值，同相为 $+1$，反相为 $-1$，无量纲）；
- $\text{edge}$：读出通道输出脉冲极性标识（`pulse_edges` 返回值，`"rising"` 或 `"falling"`）。

收集电荷符号判定、放大器链极性探测与各通道极性列表生成分别由 `pulse_edge.py` 中的 `collected_charge_sign`、`chain_sign` 与 `pulse_edges` 实现，探针平板电路由 [器件场](field.md) 的 `planar_circuit("probe", 1e-12)` 构造。`write_waveforms` 的 `pulse_edge` 参数缺省为 `None`（[../stages/readout.md](../stages/readout.md) 调用时传入 `pulse_edges` 的结果），写入 `readout.h5`，由 [数字化器](digitizer.md) 照抄进数字波形文件，下游据此翻转脉冲极性。探测器读出极性与前端脉冲响应见文献 [1]。

## 算法

### 读出的时间窗

[载流子漂移与感应电流](current.md) 写出的窗从最早产生时刻起、到最后一个团簇停下时止，前后不留空白（见其“感应电荷分箱”一节的式 (10)、(11)）。同一作业中，同一位置的所有事例共用一个记录窗长，包括没有信号的事例。读出在电流窗前后分别添加基线段和回落段，末尾还预留最大线缆延迟和向上分档所需的时间。默认模式的瞬态求解和两种模式的噪声合成都覆盖整个记录窗。小信号模式在零电流前段直接使用静态电压，从电流窗起点卷积到统一记录窗的末端。

前段是信号前的基线段，长度 $T_{\text{pre}}$（$\text{ns}$）由 `readout` 段的键 `readout.pre_window_ns` 给出，是非负有限数，必填，没有默认值；这一段里感应电流为零，下游用它估基线，噪声在这一段同样合成。后段是放大器的回落段，长度 $T_{\text{post}}$（$\text{ns}$）取放大器链的回落时间 $T_{\text{settle}}$ 与 `readout.max_post_window_ns`（记为 $T_{\max}$，$\text{ns}$，正的有限数，必填，没有默认值）中较小的一个。$T_{\text{settle}}$ 是 $1\ \text{fC}$ 电荷在第一个时间箱注入探针电路后，放大器链输出偏离静止电平最后一次超过最大偏离 $10^{-3}$ 倍的时刻：

$$T_{\text{settle}} = \max\Bigl\{\,t : \bigl|V_{\text{probe}}(t) - V_{\text{rest}}\bigr| > 10^{-3} \max_{t'} \bigl|V_{\text{probe}}(t') - V_{\text{rest}}\bigr|\,\Bigr\} \tag{20}$$

$$T_{\text{post}} = \min(T_{\text{settle}},\ T_{\max}), \qquad n_{\text{pre}} = \left\lceil \frac{T_{\text{pre}}}{\Delta t} \right\rceil, \qquad n_{\text{post}} = \left\lceil \frac{T_{\text{post}}}{\Delta t} \right\rceil \tag{21}$$

$$n_{\text{need}} = n_{\text{pre}} + n_{\text{bin,max}} + n_{\text{post}} + n_{\text{extra}}, \qquad T_{\text{win}} = \operatorname{ceil\_step}(n_{\text{need}}\,\Delta t)$$

$$t_0^{\text{out}} = t_0 - n_{\text{pre}}\,\Delta t, \qquad \text{count} = n_{\text{tot}} = \max\left(n_{\text{need}}, \operatorname{round}(T_{\text{win}} / \Delta t)\right) \tag{22}$$

其中：

- $V_{\text{probe}}(t)$：探针电路上注入 $1\ \text{fC}$ 电荷时放大器链的输出电压，$\text{V}$；探针电路是电容取器件等效电路里结电容 $C_j$（$\text{F}$）的平板电路（`pulse_edge.py` 判极性用的 `planar_circuit`），电荷在第一个时间箱注入，以 $\Delta t$ 为步长求解；$t$ 从第一个时间箱的左边界起算，$\text{s}$；
- $V_{\text{rest}}$：注入前的静止输出电压（无内联电缆时取 $V_{\text{probe}}(0)$，含内联电缆时由 `dc_outputs` 给出精确直流工作点），$\text{V}$；
- $T_{\text{pre}}$、$T_{\text{post}}$、$T_{\max}$、$T_{\text{settle}}$：键里以 $\text{ns}$ 给出，进式 (20)、(21) 时乘 $10^{-9}$ 换成 $\text{s}$；
- $\Delta t$：感应电流时间箱宽度，$\text{s}$；$n_{\text{bin}}$：`current` 的窗的时间箱数，箱；$t_0$：`current` 的窗首个时间箱的左边界，$\text{s}$；
- $n_{\text{pre}}$、$n_{\text{post}}$：前段与后段的时间箱数，箱，感应电流在这两段为零；
- $n_{\text{extra}} = \lceil \tau_{\max} / \Delta t \rceil$，其中 $\tau_{\max}$ 取所有输出通道中各段电缆单程延时之和的最大值（无线缆时为零）。
- $n_{\text{bin,max}}$ 是本作业最长的感应电流记录的箱数。`ceil_step` 将所需时长向上取到 $(1,2,2.5,4,5,8)\times 10^k$ 秒中的最近一档，档位比较的相对容差为 $10^{-12}$。例如，5 ps 的 18917 箱需要 94.585 ns，取 100 ns（20000 箱）。额外的箱在末尾填零电流，不改变前段或回落时间的上限。
- $t_0^{\text{out}}$：写进 `readout.h5` 的 `t0`，$\text{s}$；`count` 为每条保存波形的时间箱数，箱，$n_{\text{tot}}$ 是补长后的总箱数，式 (3)、(4)、(12) 与噪声合成里的箱数 $n_{\text{bin}}$ 都取 $n_{\text{tot}}$。

$T_{\text{settle}}$ 每个作业对本作业的放大器链算一次。无内联电缆时求解窗从 $20\ \text{ns}$ 起、未回落就加倍（$20, 40, 80, \dots\ \text{ns}$），含内联电缆时探针按各段最大通道长度单程延时 $\tau$ 延长求解窗并扣除飞行时间，起始回落窗为 $20\ \text{ns} + 2\tau$，要求末次越界之后经过至少一个完整往返延时 $2\tau$ 均低于阈值（或窗长达到 $T_{\max}$）才判定回落；窗长达到 $T_{\max}$ 仍未回落时，$T_{\text{settle}}$ 只知道不小于该窗内最后一次超过阈值的时刻。$T_{\text{settle}} > T_{\max}$ 时后段被 $T_{\max}$ 截断，打印一行 INFO，写明 $T_{\text{settle}}$ 至少多长、取用的后段长度，不静默截断：

```text
INFO: readout: the amplifier chain settles in at least <T_settle> ns; the post-window is <T_post> ns (readout.max_post_window_ns)
```

电荷灵敏放大器的衰减在百微秒量级（库内 `ChargeSensitiveCremat` 为 $140\ \mu\text{s}$），回落时间可以比信号本身长几个数量级，所以需要 `readout.max_post_window_ns` 给后段设上限。回落比例 $10^{-3}$ 与 $20\ \text{ns}$ 的起始窗是固定值，没有对应的键。链对 $1\ \text{fC}$ 没有响应时，沿用 `chain_sign` 的报错（见“脉冲极性判定与波形文件写出”）。

### 内置常数

下表列出 `job.py`、`spice.py`、`spectral_noise.py`、`pulse_edge.py`、`circuit.py`、`network.py`、`draw_network.py` 与 `schematic.py` 中的全部内置常数与写死的数值。它们是模块常量或函数内固定参数，在器件文件和 `.cir` 组件文件里都没有对应的键：

| 常数名或固定参数 | 取值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `LOWEST_NOISE_HZ` | `1e3` | $\text{Hz}$ | `job.py`，频域噪声分析的起始频率下限（上限为 $0.5 / \Delta t$） |
| `PART_EDGE` | `1e-3` | 无量纲 | `job.py`，存储输出通道波形及停止条形行局部电路扩展的摆幅占当事例最大摆幅的比例阈值 |
| `PER_DECADE` | `50` | 点/十倍频程 | `spice.py`，噪声分析每十倍频程的对数采样频率点数 |
| 前置静默箱点 `(t, I)` | `(dt / 2, 0)` | $\text{s}$, $\text{A}$ | `spice.py`，`_current_sources` 在每个 PWL 电流源开头添加的零电流锚点 |
| 噪声分析交流源与温度 | `dc 0 ac 1`, `27` | $\text{A}$, $^\circ\text{C}$ | `spice.py`，`write_noise_netlist` 写进网表的小信号源幅值与电路温度 `.temp`；各电阻的 `dtemp` 相对它计，没有 `dtemp` 的电阻就在这个温度 |
| `RECORD` | `256` | 无量纲 | `spectral_noise.py`，`noise_from_spectrum` 频域合成记录长度相对于波形箱数 `bins` 的倍数 |
| `NO_ANSWER_V` | `1e-9` | $\text{V}$ | `pulse_edge.py`，`chain_sign` 判定放大器链对探针电荷有响应的最小输出摆幅阈值 |
| `chain_sign` 探针参数 | `dt = 10e-12`, `bins = 2000`, 第 `5` 箱注入 `1e-15` $\text{C}$, 电容 `1e-12` $\text{F}$ | $\text{s}$, 箱, $\text{C}$, $\text{F}$ | `pulse_edge.py`，测试放大器链净极性的单电极平板探针输入 |
| `SCALES` | `t`: `1e12`, `g`: `1e9`, `meg`: `1e6`, `k`: `1e3`, `mil`: `25.4e-6`, `m`: `1e-3`, `u`: `1e-6`, `n`: `1e-9`, `p`: `1e-12`, `f`: `1e-15`, `a`: `1e-18` | 无量纲 | `circuit.py`，`spice_number` 解析 SPICE 元件数值词头的缩放因子 |
| `COLLECTOR`, `EMITTER` | `(2, 1)`, `(2, -1)` | 网格步 | `schematic.py`，NPN 晶体管集电极与发射极相对于基极坐标的网格偏移 |
| 原理图排布与导出参数 | 默认跨度 `2.0`, 旁路横移步距 `1.5`, `dpi = 160` | 网格步, 网格步, $\text{dpi}$ | `schematic.py`，元件默认跨度、并联支路避碰平移步长及 `savefig` 导出分辨率 |
| `MAX_SCHEMATIC_1D_NODES`, `MAX_SCHEMATIC_2D_NODES`, `MAX_SCHEMATIC_ELEMENTS` | `40`, `16`, `80` | 个 | `draw_network.py`，`schematic` 绘制器件网络电路图的 RC 格点数（一维条阵、二维网格，按是否含 `Rylayer_` 区分）与元件数上限；超过时打印一行 INFO 并跳过 |
| `WAVEFORM_LINESTYLES` | `("-", "--", "-.", ":")` | 无 | `draw_network.py`，`waveforms` 按读出电极序号每 4 个一循环取用的线型，有助于辨认线型不同的重合波形（与 8 色 Okabe–Ito 色板组合时，每 8 个电极颜色与线型同时重复） |
| `NETWORK_DT_S`, `NETWORK_BINS`, `NETWORK_CHARGE_C` | `10e-12`, `2000`, `1e-15` | $\text{s}$, 箱, $\text{C}$ | `network.py`，`--draw network` 阻性层冲激响应求解的时间箱宽度、箱数与注入电荷量 |

### 子电路链解析与网表拼接

`circuit.py` 与 `spice.py` 按以下步骤解析 `.cir` 组件文件并拼接 `ngspice` 网表：

1. **解析单级 SPICE 文件（`read_subcircuit`、`spice_number`）**：
   - 以词干名 `name = Path(path).stem` 作为目标主子电路名，逐行读取文件，按 `";"` 切去行尾的原理图布局提示并去除首尾空白；忽略空行与 `"*"` 开头的注释行。
   - 处于 `.subckt <name> <ports...>` 与 `.ends` 块**之外**的所有非空、非注释原始行，按原样顺序存入列表 `models`（保存晶体管等辅助 `.subckt` 与 `.MODEL` 定义）。
   - 处于主子电路块**之内**时，按首词首字母（转大写）解析元件并存入 `elements[words[0]]`：
     - `"X"`：`{"model": words[-1], "nodes": words[1:-1]}`；
     - `"E"` 且 `len(words) == 6`：`{"between": words[1:3], "follows": words[3:5], "gain": spice_number(words[5])}`；
     - `"R"` 且 `len(words) == 5` 且 `words[4].lower() == "noisy=0"`：`{"between": words[1:3], "ohm": spice_number(words[3]), "noiseless": True}`；
     - `"R"` 且 `len(words) == 5` 且 `words[4]` 以 `dtemp=` 开头（不分大小写）：`{"between": words[1:3], "ohm": spice_number(words[3]), "dtemp": spice_number(<等号后>)}`；
     - 首字母属于 `{"R": "ohm", "C": "farad", "L": "henry", "V": "volt"}` 且恰有四个词。`V` 也允许五个词，此时第四个词必须是 `dc`（不区分大小写）。解析结果为 `{"between": words[1:3], <quantity>: spice_number(words[-1])}`。程序拒绝 `V1 rail 0 DC 5 AC 1` 这样的混合源。
     - 其余行无法识别，立即抛出 `ValueError("Cannot read the element <line> of <path>")`；若数值不匹配正则 `([-+]?\d*\.?\d+(?:e[-+]?\d+)?)(meg|mil|[tgkmunpfa])?[a-z]*`，`spice_number` 抛出 `ValueError("<text> is not a SPICE number")`。
   - 读完文件后检查主子电路端口列表 `ports`：若未找到 `.subckt <name>` 或 `len(ports) not in (1, 2)`，抛出 `ValueError("<path> has to hold .subckt <name> with the nodes in, or in and out")`。将 `ports` 映射为 `dict(zip(("in", "out"), ports))` 返回。
2. **组装放大级与末级负载链（`named_chain`、`read_chain`）**：
   - `named_chain(name)` 按 `"+"` 拆分链名，通过 `component_path("readout", f"{part}.cir")` 定位各文件路径后调用 `read_chain(paths)`。
   - `read_chain` 将路径序列拆为前序放大级 `*stage_paths` 与末项负载 `load_path`：
     - 遍历 `stage_paths`：若某级 `"out" not in stage["ports"]`，抛出 `ValueError("<path> has no output: it can only be the load, the last of the chain, not its part <place> of <len>")`。级名默认取 `path.stem`；若与前面已有的放大级重名，则从 `2` 起递增追加后缀 `f"{path.stem}_{number}"`（如 `Gali52`、`Gali52_2`）。
     - 读取 `load = read_subcircuit(load_path)`：若 `"out" in load["ports"]`，抛出 `ValueError("<load_path> is the last of the chain and has to be a load, with the node in alone")`。返回 `{"stages": stages, "load": load}`。
3. **将子电路字典还原为 SPICE 文本（`subcircuit`）**：
   - 检查端口：若 `ports.get("out") == ports["in"]`，抛出 `ValueError("The stage <name> has the node <in> as input and as output; give the output a node of its own")`。
   - 写出 `.subckt <name> <in> [<out>]`。遍历 `stage["elements"]`：
     - 含 `"model"` 时写出 `X_<designator> <nodes...> <model>`；
     - 含 `"gain"` 时写出 `E_<designator> <between...> <follows...> <gain:.9g>`；
     - 其余元件检查匹配的物理量键（`"ohm"`、`"farad"`、`"henry"`、`"volt"`）：若匹配数不等于 `1`，抛出 `ValueError("Element <designator> of <name> has to carry one of ['ohm', 'farad', 'henry', 'volt'], a gain or a model, not ...")`；若带有 `"noiseless": True` 但物理量不是 `"ohm"`，抛出 `ValueError("Element <designator> of <name> is noiseless: only a resistor can be")`。写出 `<LETTER>_<designator> <first> <second> <value:.9g>[ noisy=0][ dtemp=<dtemp:.17g>]`。
   - 末尾写出 `.ends <name>`。
4. **拼接完整瞬态网表（`_chain`、`_current_sources`、`_transient`、`write_netlist`）**：`write_netlist` 先调用 `_current_sources` 生成电流源行（其校验先于阶段名校验执行），再调用 `_chain` 生成放大级、负载与器件电路行，电流源行接在 `circuit.lines` 之后。`solve` 和 `output_noise_spectrum` 各自只组装一次电路。若需要 `ngspice`，程序复用选择求解器时已组装的电路，追加对应的源和控制命令。
   - **校验阶段名**：在 `_chain(chain, circuit)` 中，若 `"load" in chain["stages"]`，抛出 `ValueError('A stage cannot be named "load"')`。
   - **首行标题与外部模型去重**：首行写 `" > ".join(["device", *stages, "load"])`。按顺序收集各放大级与负载中的 `"models"` 块，完全相同的模型块只保留首次出现的一份，原样展开到网表顶部。
   - **子电路定义与通道串联实例**：依次写出各放大级的 `subcircuit(name, stage)` 与末级负载的 `subcircuit("load", chain["load"])`。随后对 `circuit.outputs.values()` 中的第 $k$ 个器件输出节点 `output`（$k = 1, \dots, N_{\text{out}}$）：
     - 若 `stages` 非空，构造节点序列 `nodes = [output, "in<k>_2", ..., "in<k>_<N_stages>", "out<k>"]`，对每个普通放大级依次实例化 `X<k>_<j> <nodes[j-1]> <nodes[j]> <stage_name>`（$j = 1, \dots, N_{\text{stages}}$），对内联无损 `Cable` 级在对应位置按该通道长度写无损传输线 `T` 元件（零长直连；有损内联 `Cable` 级不由单张网表序列化，而是由 `spice.solve` 分块迭代求解）；若 `stages` 为空，`nodes = [output]`；
     - 若配置了旧式末级 `readout.cable` 且该通道线长 $\ell_r > 0$，在末级负载之前插入一段无损传输线（`ngspice` 的 `T` 元件，参数 `Z0` $= Z_0$ 与 `TD` $= \tau_r$，`T<k> <nodes[-1]> 0 <cable_out> 0 Z0=<Z_0> TD=<tau_r>`），并将 `<cable_out>` 作为接向末级负载的节点（$\ell_r = 0$ 的通道不插 `T` 元件）；
     - 实例化末级负载 `Xload<k> <nodes[-1]> load`（接入传输线时为 `Xload<k> <cable_out> load`），并将该输入节点记录为该通道待测输出节点。
   - **器件等效电路与 PWL 电流源**：`_chain` 末尾追加 `circuit.lines`，其后接 `_current_sources(electrodes, dt, currents, circuit, *, compress_zeros=False)` 生成的电流源行（该函数在 `_chain` 之前已被调用）：
     - 若电流不是有限的二维数组（单电极的一维输入先转换成一行），抛出 `ValueError`。
     - 若 `dt` 非有限或 `not dt > 0`，抛出 `ValueError("The bin width must be positive, not <dt> s")`；
     - 若 `currents.shape[1] == 0`，抛出 `ValueError("The currents have no time bin")`；
     - 若 `len(electrodes) != len(currents)`，抛出 `ValueError("<len(currents)> currents for <len(electrodes)> electrodes")`；
     - 若 `sorted(electrodes) != sorted(circuit.sources)`，抛出 `ValueError("The currents are of the electrodes <electrodes>; the device has current sources for <sources>")`；
     - 按式 (1)、式 (2) 为第 $k$ 个电极（从 `1` 起）写出电流源：若电流至少有一箱非零，写出 `I<k> <source_from> <source_to> PWL(<dt/2:.9g> 0 <t_m:.9g> <i_m:.9g> ...)`；若全程为零，写出 `I<k> <source_from> <source_to> DC 0`。`job._solve` 和 `job._small_signals` 都向 `solve` 传入 `compress_zeros=True`。该选项只影响 `ngspice` 网表中事例电流与卷积探针的 PWL 写法，省略连续零电流段内的冗余点。卷积探针只保留注入箱及其相邻箱，避免让 `ngspice` 在长尾的每个时间箱重新起步。前置零点之后保留所有非零箱及其左右相邻箱。点间线性插值，末点之后保持末值，整个窗口内的注入电流保持不变。默认逐箱写入 PWL，回落和极性探针、阻性层冲激响应、放大器链绘图和短路电流求解都保留每个箱中心，避免改变探针的积分步序和后窗箱数。
   - **控制块（`_transient`）**：追加 `.save v(<node_1>) ...`（仅保存待导出的输出节点向量，避免多通道网表耗尽内存）、`.control`、`tran <dt:.9g> <dt * (bins + 1):.9g> 0 <dt / 4:.9g>`（依次为输出步长、终止时间、起始时间、最大步长）、`unset wr_singlescale wr_vecnames`、`wrdata <raw> v(<node_1>) ...`、`.endc`、`.end`。`wr_singlescale`（只写一列时间）与 `wr_vecnames`（加一行向量名）是 `ngspice` 里改变 `wrdata` 表格的两个变量，使用者的 `.spiceinit` 可能设了它们，这里取消。

短路电流网表 `write_short_circuit_netlist` 只含器件电路与短路支路，首行写 `device > short`，在电流源后对每个器件输出节点接入零电压源 `Vshort<k> <output> 0 0`，并在 `_transient` 中保存和导出支路电流向量 `i(Vshort<k>)`（命令行不出短路电流，留作脚本与物理契约测试使用）。

### 调用 `ngspice`、时间步与输出采样

1. **定位可执行程序（`_ngspice`）**：调用 `shutil.which("ngspice")`。若返回 `None`，抛出 `MissingDependency("ngspice is not installed", "Install it with conda install -c conda-forge ngspice on x86 Linux, or with env/install-ngspice.sh on macOS arm64 and Linux aarch64")`。
2. **批处理求解与时间箱中心插值（`_run`、`solve`、`short_circuit_currents`）**：
   - 在 `tempfile.TemporaryDirectory()` 创建的临时目录中，将网表写入 `run.cir`，调用 `subprocess.run([_ngspice(), "-b", str(netlist)], check=True, capture_output=True, text=True)` 执行批处理仿真（`ngspice` 返回非零退出码时抛出 `subprocess.CalledProcessError`）。
   - 用 `np.loadtxt(raw, dtype=np.float64, ndmin=2)` 读取 `wrdata` 输出文件 `out.raw`。`ngspice` 的 `wrdata` 在每个导出向量前都写一列时间，共 `2 * len(circuit.outputs)` 列，因此第 `0` 列 `solved_times = data[:, 0]` 为求解时刻序列，各输出通道的电压（或短路电流）位于奇数列 `column = 1, 3, 5, ...`。
   - 读回的内容先检查，有下列情形之一时抛出 `RuntimeError`：没有数据，或含非有限值；列数不是 `2 * len(circuit.outputs)`；某个向量前的时间列与第 `0` 列不同，或时间倒退（相邻时刻相等不算，`wrdata` 写出的位数有限）；`solved_times` 的首尾没有包住第一个到最后一个时间箱中心。跑完的瞬态止于 $(n_{\text{bin}} + 1)\,\Delta t$，比最后一个时间箱中心晚半个时间箱。
   - 对每个奇数列，调用 `np.interp(since_start, solved_times, data[:, column])` 按式 (4) 线性插值到时间箱中心 $t_m = (m + 1.5)\,\Delta t$（$m = 0, \dots, n_{\text{bin}} - 1$），返回形状为 `(outputs, bins)` 的二维 `float64` 数组。
3. **条形行局部电路自适应扩展（`_solve_part`，`job.py`）**：
   - 当 `write_waveforms` 收到非 `None` 的回调函数 `part_of(hit, margin)`（用于单接触重复条形行探测器，见 [field.md](field.md) 的 `part_of_row`）且当事例存在非零电流电极列表 `hit` 时，围绕受击条动态扩展局部电路求解：
   - 初始化边界余量 `margin = 1`，构造局部电路 `part = part_of(hit, margin)` 并调用 `_solve` 求得输出电压字典 `before`。
   - 进入循环：每步将余量倍增 `margin *= 2`，构造更宽的局部电路 `wider = part_of(hit, margin)`：
     - 若 `list(wider.outputs) == list(part.outputs)`（局部电路已到达行首与行尾、不再扩大），立即返回 `before`；
     - 求解 `after = _solve(chain, currents, event, wider)`，计算各通道最大绝对电压摆幅 $S_r = \max_m |V_{r,m}|$ 及全局最大摆幅 $V_{\max} = \max_r S_r$；
     - 在满足 $S_r \ge \text{PART\_EDGE} \cdot V_{\max}$（$\text{PART\_EDGE} = 10^{-3}$）的待存储通道中，计算相邻两次扩展间的最大电压变动（前一次未包含的新增通道按从 `0.0` 变动起算）：
       $$\Delta V_{\text{moved}} = \max_{r:\, S_r \ge 10^{-3} V_{\max}}\ \max_{m} \bigl|V^{\text{after}}_{r,m} - V^{\text{before}}_{r,m}\bigr|$$
     - 更新 `part, before = wider, after`；若 $\Delta V_{\text{moved}} < 10^{-3} V_{\max}$，收敛并返回 `after`。

### 频域噪声求解与随机流合成

`noise_seed` 是 `readout` 自己的种子（热噪声），由作业的种子派生（见[实验、扫描点与种子](../lifecycle/experiments.md#种子)）。当 `write_waveforms` 的 `noise_seed` 为整数时，按以下步骤求解噪声谱并抽取各通道时域噪声：

1. **对称通道分组与噪声网表求解（`noise_spectra`、`write_noise_netlist`、`output_noise_spectrum`）**：
   - 无内联 `cable` 级时，遍历 `circuit.alike` 中的每个对称通道组 `group`，将该组内所有输出通道映射到组内居中通道 `group[len(group) // 2]`；不在任何组内的通道映射到自身。含内联 `cable` 级时，各输出通道均映射到自身以保留每通道线缆与损耗差异。按 `circuit.outputs` 顺序去重得到实际需要分析的通道列表 `analysed`。
   - 线性电路按上述电阻噪声公式直接求解。以下网表与外部命令仅用于需要 `ngspice` 的电路。
   - `write_noise_netlist` 调用 `_chain(chain, circuit)` 写出包含**完整器件电路**与全部通道放大器链的网表。器件电路与放大级的元件行原样写入，网表另加一行 `.temp 27` 定下电路温度。器件电阻的温度已在它自己的行里：`ngspice` 41 的电阻热噪声只认实例参数 `dtemp`（相对电路温度的差，°C）[8, 9]，`temp=` 不改变它的噪声。脚本里直接用 `DeviceCircuit(lines=...)` 给手写元件行时，行照原样进网表；电阻不在电路温度上的，由写的人在行内给 `dtemp=<T - 300.15>`。取 `circuit.sources.values()` 的第一对节点接入小信号参考源 `I1 <source_from> <source_to> dc 0 ac 1`。
   - 在 `.control` 块中先执行 `unset wr_singlescale wr_vecnames`，再对 `analysed` 中的第 $k$ 个待分析通道（从 `1` 起）依次写入：
     - `noise v(<node>) I1 dec 50 <lowest_hz:.9g> <highest_hz:.9g>`，其中 $f_{\min} = \text{LOWEST\_NOISE\_HZ} = 10^3\ \text{Hz}$，$f_{\max} = 0.5 / \Delta t$；
     - `setplot noise<2*k - 1>`（每次 `noise` 命令生成两个 plot，奇数号为谱密度，偶数号为积分总噪声）；
     - `wrdata <raw_k> onoise_spectrum`。
   - 调用 `ngspice -b` 执行噪声网表，读取各通道的频率列（$\text{Hz}$）与单边输出电压噪声幅度谱密度列（$\text{V}/\sqrt{\text{Hz}}$），按对称映射还原为形状 `(len(circuit.outputs), frequencies)` 的谱密度数组 `densities`。每张表必须恰有两列，所有值都必须有限，各通道的频率列必须相同。数值表为空或不符合要求时抛出 `RuntimeError`。
   - 两种求解器的频域噪声分析采用上述电阻温度，噪声谱覆盖 `LOWEST_NOISE_HZ = 1e3` $\text{Hz}$ 至 $0.5 / \Delta t$；每个输出通道给出其自身的总输出噪声谱。接有旧式末级 `readout.cable` 时，每个通道的输出噪声幅度谱密度先乘以对应线缆传递因子的模 $|H_r(f)|$，再按补长后的总箱数 $n_{\text{tot}}$ 调用 `noise_from_bin_power` 合成时域噪声；各通道线长不同时各自使用自己的 $|H_r(f)|$ 加权谱（内联 `cable` 级已在 `noise_spectra` 中计入衰减与电缆热噪声，不再额外乘 $|H_r(f)|$）。
2. **频带功率积分与精确平稳高斯抽样（`band_power`、`prepare_noise_plan`、`noise_from_bin_power`、`noise_from_spectrum`）**：
   - `band_power(frequencies_hz, power_density, edges_hz)` 在谱的采样点处切分频格，对重叠的各段求梯形面积并在格内相加。
   - `prepare_noise_plan(in_band, bins)` 校验一维有限非负格功率并构建不可变只读抽样计划（内部数组均设为只读，可安全跨线程共享，不保留 `in_band` 原数组）：按上一节规则选择端点快路径、短窗归一化扩展记录 FFT（$n_{\text{bin}} \le 32$）、Wood–Chan 循环嵌入或对称平方根切比雪夫频域分组展开，返回提供 `draw(generator)` 的计划对象。
   - `noise_from_bin_power(in_band, bins, generator)` 接受原始格功率数组或已构建的抽样计划（前者每次即时校验并构建计划，无模块级全局缓存），返回独立拥有内存的 `float64` 波形数组。`noise_from_spectrum` 先按长度 $N_{\text{rec}} = 256\,n_{\text{bin}}$ 计算 `in_band`，再调用 `noise_from_bin_power`。
3. **每事例每通道独立随机流（`write_waveforms`）**：
   - 对事例 `event` 中被保留的第 `name` 号输出通道，使用三维整数种子列表构造独立的 NumPy 随机数生成器：
     $$\text{generator} = \text{np.random.default\_rng}\bigl([\text{noise\_seed},\, \text{event.event},\, \text{place}[\text{name}]]\bigr)$$
     其中 `place[name]` 是该通道在完整 `circuit.outputs` 中的固定下标（$0, 1, \dots, N_{\text{out}} - 1$）。
   - 这样任意通道在任意事例中的噪声序列仅由 `(noise_seed, event.event, place[name])` 唯一决定，与当事例保存了哪些其他通道无关，且任意两个不同通道的噪声相互统计独立。

### 等效噪声电荷的求解

`write_waveforms` 在过线缆之后、加噪声之前取峰值。事例的峰值取自它已经解出的波形；瞬间注入在进入事例循环之前由 `_injected` 另解。注入的电荷是 `PROBE_CHARGE_C`（$10^{-15}\ \text{C}$），放在事例电流开始的那个时间箱（前段长度为零时放在第二个），记录与事例等长；无内联 `cable` 级时取第一个时间箱的输出作为 $V_{\mathrm{rest}}$，含内联 `cable` 级时由 `dc_outputs` 给出该电路的精确直流工作点作为 $V_{\mathrm{rest}}$。如果记录窗内没有可供注入的时间箱，`enc_injection` 为 NaN。条形行用 `part_of` 给出的局部电路。

瞬间注入按输出逐个求解，`small_signal` 为 `true` 时也一样；链中含非线性组件时，这些求解都要运行 `ngspice`。无内联 `cable` 级时，同一对称组（`circuit.alike`）里末级线缆与中间通道等长的输出不另求解，直接复用中间通道的瞬间注入响应；末级线缆不等长的只共用中间通道的电路噪声谱，信号各自求解。含内联 `cable` 级时，各输出均使用各自求解的噪声谱；若所有内联 `cable` 级在全部通道上等长，同一对称组内仍复用中间通道的瞬间注入响应；若任一内联 `cable` 级存在通道长度不均，则所有输出的瞬间注入也各自独立求解。

$\sigma_V$ 由 `total_noise` 计算，从 `LOWEST_NOISE_HZ` 积到噪声谱的最后一个频点。

### 脉冲极性判定与波形文件写出

1. **脉冲边沿极性判定（`pulse_edges`、`collected_charge_sign`、`chain_sign`）**：
   - 提取器件读出接触名称列表 `contacts = [contact["name"] for contact in my_d.read_out_contact]`。若 `len(contacts) == 1`，将其重复扩展为 `contacts * len(outputs)`；若扩展后 `len(contacts) != len(outputs)`，抛出 `ValueError("<det_name> lists the read-out electrodes <contacts>, not one for each of the outputs <outputs>")`。
   - `chain_sign(chain)` 先经 `probe_chain` 将内联电缆按各段最大通道长度映射到单探针通道，构造 $\Delta t = 10^{-11}\ \text{s}$、形状 `(1, 2000 + ceil(delay / dt))` 的全零电流数组，置 `current[0, 5] = 1e-15 / dt`（$10^{-4}\ \text{A}$），在 `planar_circuit("probe", 1e-12)` 上调用 `solve` 求输出电压 `voltage`。计算相对静止电平的摆动 `swing = voltage - rest`（含内联电缆时 `rest` 由 `dc_outputs` 给出，否则取 `voltage[0]`），取最大绝对偏离处的带符号值 `largest = swing[np.argmax(np.abs(swing))]`：若 `abs(largest) < NO_ANSWER_V`（$10^{-9}\ \text{V}$），抛出 `ValueError("The chain moves its output by <largest:.3g> V for 1 fC: it does not answer, so the way its pulses go is not known")`；否则 `largest > 0` 返回 `+1`，`largest < 0` 返回 `-1`。报这条错时，检查自定义放大级的信号能否从 `in` 端口经各元件到达 `out` 端口（节点名是否接对、压控源 `E` 的跟随节点是否接在信号节点上、增益是否为 `0`、输出是否被接到地），以及输出在探针窗口（$20\ \text{ns}$ 加最大内联电缆延时）内能否摆动 $10^{-9}\ \text{V}$ 以上。
   - 对每个 `contact`，`collected_charge_sign(my_d, contact)` 按式 (17) 计算 `above`：若 `above == 0`，抛出 `ValueError("<electrode> of <det_name> and its other electrode are at one potential")`；`above > 0` 返回 `-1`，`above < 0` 返回 `+1`。按式 (19) 将两者乘积大于 `0` 记为 `"rising"`、小于 `0` 记为 `"falling"`。
2. **事例循环、通道摆幅筛选与叠加噪声（`write_waveforms`）**：
   - 调用 `read_currents(currents_path)` 读取整批感应电流。进入事例循环前，程序先按设置计算噪声谱、检查各通道的线缆长度、计算时间窗箱数，并求解等效噪声电荷的瞬间注入。换算箱数前，`write_waveforms` 会检查 `pre_window_s` 和 `post_window_s`，任一时长为负或非有限值时抛出 `ValueError`，即使所有事例都没有信号。检查通过后，`write_waveforms` 打开 `waveforms_path`，替换原文件并写入文件头和空数据集。主线程在整个作业中复用同一个 HDF5 文件句柄，即使没有事例也会创建文件。
   - 对本作业的放大器链算一次回落时间 $T_{\text{settle}}$，按式 (20)、(21) 得后段长度 $T_{\text{post}}$ 与时间箱数 $n_{\text{pre}}$、$n_{\text{post}}$（见“读出的时间窗”）；链对 $1\ \text{fC}$ 没有响应时沿用 `chain_sign` 的报错，后段被 `readout.max_post_window_ns` 截断时打印 INFO。
   - 令 `events = currents.events`。每个作业进程最多同时计算 `min(len(events), available_cpus() // RASER_LOCAL_WORKERS, 4)` 个事例。这里的 `RASER_LOCAL_WORKERS` 是[本地作业](../lifecycle/jobs.md)的并发进程数，未设置或不是正整数时按 1 计算，超过可用核数时按可用核数计算。并发上限不超过 1 时直接串行执行，无需创建线程池。
   - 默认模式下，不同事例可以并发求解瞬态并合成噪声。线性电路在进程内计算，需要 `ngspice` 的电路为每次求解启动独立进程。小信号模式下，主线程按电路分组计算响应和卷积，每批最多 32 个事例。工作线程在上述并发限制内完成通道筛选、线缆损耗和噪声合成。单条去重频谱在作业内只构建一次不可变抽样计划（构建期间临时占用扩展记录长度的工作数组，抽样阶段只占用约 $2 n_{\text{bin}}$ 级复频谱数组）；不同频谱按各自键锁可并发构建。安排多个作业时，仍应考虑所有作业同时计算的事例总数。
   - 主线程严格按 `currents.events` 的原始顺序写入结果。探针求解或卷积失败时，当前批次不写入。单个事例计算失败时，主线程保留此前写入的事例并抛出异常，失败事例及后续事例均不写入。
   - 每个事例 `event` 的处理步骤如下。
     - 找出存在非零电流的电极列表 `hit = [name for name, current in zip(currents.electrodes, event.current, strict=True) if np.any(current)]`；
     - 在感应电流前添加 $n_{\text{pre}}$ 个零电流箱，末尾按式 (22) 添加零电流箱，直到总箱数达到 $n_{\text{tot}}$。
     - 若 `hit` 为空（无信号事例），令 `solved = {}`，保留时间窗长度和起点，无需分配补长后的电流数组；有信号时，小信号模式使用上述卷积结果，默认模式下当 `part_of is None` 时调用 `_solve` 求解全电路，当 `part_of` 非 `None` 时调用 `_solve_part` 求解局部扩展电路（均按补长后的总箱数 $n_{\text{tot}}$ 求解）；
     - 计算已求解通道的最大绝对电压摆幅 `swing = {name: np.abs(voltage).max() for name, voltage in solved.items()}` 与最大值 `largest = max(swing.values(), default=0.0)`；
     - 按 `circuit.outputs` 的顺序筛选满足 `name in solved and largest > 0 and swing[name] >= PART_EDGE * largest` 的通道列表 `names`，组装电压矩阵 `voltage`。所有事例的列数均为式 (22) 的 $n_{\text{tot}}$，矩阵形状为 `(len(names), n_tot)`。无信号事例的 `names = []`，矩阵形状为 `(0, n_tot)`。
     - 若配置了旧式末级 `readout.cable` 且 `names` 非空，对每个存储通道以第一个时间箱的电压 $V_{r,0}$ 为参照，将 $V_r - V_{r,0}$ 在两倍长度上补零后做实傅里叶变换，乘以式 (15) 的传递因子 $H_r(f)$，逆变换回时域取前 $n_{\text{tot}}$ 个点，再加回 $V_{r,0}$（因 $H_r(0) = 1$，参照电平不变；补零到两倍长度使色散不绕回窗口开头）；内联 `cable` 级的损耗与色散已在 `spice.solve` 中算完，不走这一步；
     - 若 `noise_seed is not None` 且 `names` 非空，程序按线缆损耗加权后的唯一频谱在作业内缓存 `prepare_noise_plan` 生成的不可变抽样计划。相同频谱只积分与构建一次，`noise_from_bin_power` 仍按事例和通道独立抽取噪声并加到 `voltage` 上。
     - 主线程将该事例追加到 HDF5 文件。`t0` 为 `current` 的 `t0` 减 $n_{\text{pre}}\,\Delta t$，`count` 为 $n_{\text{tot}}$（式 (22)），`readout.h5` 写入属性 `pre_window`（$n_{\text{pre}}\Delta t$，式 (21)）。
3. **波形文件校验与追加写入（`append_waveforms`、`read_waveforms`、`read_circuit_values`）**：
   - **输入参数校验**：`append_waveforms` 取 `names = electrodes if record.electrodes is None else list(record.electrodes)`。若 `names` 含有不在 `electrodes` 中的名字或存在重复名字，抛出 `ValueError("the event <event> has traces of <names>, not each once of the electrodes <electrodes>")`。将 `record.voltage` 转为 `float64` 数组：若 `voltage.ndim != 2 or voltage.shape[0] != len(names)`，抛出 `ValueError("voltage has shape <shape>, expected (<len(names)>, bins)")`。若 `pulse_edge is not None` 且（`len(pulse_edge) != len(electrodes)` 或元素不全属于 `{"rising", "falling"}`），抛出 `ValueError("pulse_edge <pulse_edge> is not one of rising and falling for each of the electrodes <electrodes>")`。
   - **建表或校验已有文件结构**：若文件尚不存在，创建 HDF5 文件，写入属性 `electrodes`、`dt`、`pre_window`（$n_{\text{pre}}\Delta t$）、可选 `device_circuit`（`json.dumps(circuit_values)`）和可选 `pulse_edge`，并创建一维可扩展数据集 `event`、`t0`、`count`、`stored`、`index` 与启用 `compression="gzip"` 的 `voltage`。若文件已存在，先调用 `_check_layout` 检查 `DATASETS = ("event", "t0", "count", "stored", "index", "voltage")` 是否齐全且 `file["voltage"].ndim == 1`，不满足时抛出 `ValueError("<path> is a readout file of an older layout (no ...): run the readout again")`；再核对文件属性 `electrodes`、`dt` 与 `pre_window` 是否与本次传入一致，不一致时抛出 `ValueError("<path> holds waveforms of electrodes <in_file> with dt <dt_file> s and pre_window <pre_window_file> s, not of <electrodes> with dt <dt> s and pre_window <pre_window> s")`。
   - **追加数据行**：将当事例的 `event`、`t0`、`count = voltage.shape[1]`、`stored = len(names)` 追加到对应数据集末尾，将 `[electrodes.index(name) for name in names]` 追加到 `index`，将 `voltage.reshape(-1)` 展平追加到 `voltage`。
   - **读取还原（`read_waveforms`）**：先执行 `_check_layout`，若文件属性缺少 `"pulse_edge"`，抛出 `ValueError("<path> has no pulse_edge: the readout of this version did not write it; run the readout again")`；缺少 `"pre_window"` 时抛出 `ValueError("<path> has no pre_window: the readout of this version did not write it; run the readout again")`。遇到这几条或旧布局的报错，按[片与重跑](../lifecycle/slices.md)让 `readout` 片重算，新文件替换同路径的旧文件。`event` 须是一维整数列（布尔、浮点都不算），否则抛出 `ValueError: <path>: event is <dtype> of shape <shape>, not a column of integers`。随后按每个事例的 `stored` 与 `count` 游标切分一维 `index` 与 `voltage`，还原各事例的 `EventWaveforms` 列表并返回 `Waveforms`。`count` 和 `stored` 必须非负。每个事例必须有 `stored` 个互不重复的下标，范围为 `[0, len(electrodes))`，允许乱序和空事例。计数或下标无效、下标或电压数据截断或多余时，程序抛出 `ValueError`。
   - **只读窗口（`read_windows`）**：执行 `_check_layout` 后只读属性 `dt`、数据集 `event`、`t0`、`count`、`stored` 以及 `index` 与 `voltage` 的长度，返回 `(dt, event, t0, count)`，不读 `voltage` 的样点；数字化用它从别的位置的读出文件取本位置未命中事例的窗。`event`、`count`、`stored` 不是整数类型，这四列或 `index` 不是一维数据集（标量、多维和无形状的 `h5py.Empty` 都不是），这四列行数不同，`count` 或 `stored` 有负值或大于 int64 的最大值，`stored` 之和不等于 `index` 的长度，或 `stored` 与 `count` 逐行乘积之和不等于 `voltage` 的长度时（乘积与求和用不回绕的 Python 整数），抛出写明文件路径与出问题的列的 `ValueError`。

### 放大级原理图网格排布与绘制

`schematic.py` 中的 `draw(path, figure_path, stage=None, *, hints=None, title=None, ports=None)` 从 `.cir` 文件生成放大级或负载的原理图（传入已覆写的 `stage` 字典时使用其中的元件数值，仍从 `path` 读取布局提示；`ports` 可选，用显示端口名到节点名的映射替换 `stage["ports"]` 的端口标签）：

1. **提取行尾布局提示（`read_hints`）**：读取主子电路 `.subckt <stem>` 块内每行 `;` 后的文本，存入字典 `hints[designator]`。
2. **自动推断未给定元件的排布提示（`arrange`、`_main_path`）**：
   - 对只有一行的阻性层 RC 网络，先沿电阻链排列格点，再在对应格点上方排列耦合电容及读出端；同一读出端的中间电容确定端口位置。这样保留网表连接关系，并使对称的格点按左右顺序展示。
   - 将元件分为接地元件 `grounded` 与非接地连接 `links`（子电路实例 `X` 与压控源 `E` 标记为有源放大元件 `active = True`）。若子电路实例 `X` 未在文件中给出行尾提示，抛出 `ValueError("What <name>, an instance of <model>, is cannot be told from its nodes: say it behind the element, as in '; npn'")`；若压控源 `E` 的控制负端与输出负端不共地（节点 `"0"`），`_amplifier` 抛出 `ValueError("<name> can only be drawn as 'amp' where it is a source that follows a voltage to ground and gives one to ground")`。
   - 若子电路含 `"out"` 端口，`_main_path` 从 `"in"` 到 `"out"` 执行深度优先搜索（有源元件单向通行，无源元件双向通行），选取经过有源放大元件最多、而在有源元件数相同时总元件数最少的路径作为主通路；若无通路可达 `"out"`，抛出 `ValueError("No way leads from the input of the stage to its output")`。
   - 沿主通路从左向右依次放置元件（文件中已给定提示的保持原提示，否则有源 `E` 取 `"amp"`，无源元件取 `"right"` 或 `"left"`，并按节点挂载的接地元件与旁路分支数预留向右平移量 `room(node) = 2 * max(beside - 1, 0)`）。
   - 循环放置剩余无源元件：接地元件向 `"down"`（或 `"up"`）悬挂并按 `2 * beside` 向右错开；两端节点均已定位的元件沿两节点连线跨越，每次向旁侧步进 `1.5` 网格步直至 `_taken` 判定不与已有元件或导线重叠；一端在主通路上的分支首元件向上延伸至当前最高坐标上方 `top = ceil(max_y) + 1`（若向右避碰步数 `aside > room(node)`，抛出 `ValueError("There is no free place for <name> to go up from the node <node>: say behind it where to draw it")`），分支后续元件向右延伸。若某轮循环未能放置任何剩余元件，抛出 `ValueError("Where to draw the elements <left> cannot be told from the stage: say it behind them")`。
3. **计算网格坐标与折线连接（`layout`）**：
   - 若 `hints` 含有不在 `stage["elements"]` 中的元件名，抛出 `ValueError("The drawing hints <unknown> are of no element of the stage")`。
   - 将输入端口节点置于坐标原点 `(0.0, 0.0)`。按提示顺序解析各元件的方向与步数（`_step` 要求方向属于 `{"right", "left", "up", "down"}` 且词数不超过 2，缺省步数为 `2.0`，否则抛出 `ValueError`；逗号后的附加提示必须以 `"shift"` 开头，否则抛出 `ValueError`；子电路实例 `X` 的主提示必须为 `"npn"` 且恰好含集电极、基极、发射极 3 个节点，否则抛出 `ValueError`）。
   - 已有一个端点坐标已知的元件立即落位，未知节点由首个到达它的元件赋予坐标，非接地端若与节点已有坐标不重合则由 `_wire` 生成先直行再折弯的直角导线。若某轮循环无新元件落位，抛出 `ValueError("The elements <left> hang on no node that the input reaches: they cannot be drawn")`。
4. **符号绘制与图片导出（`draw`、`value_text`）**：
   - 使用 Matplotlib 绘制各元件符号（电阻矩形框、电容双竖线、电感四半圆弧、电压源圆圈加 `"+"`、`"amp"` 三角形放大器、`"npn"` 带发射极箭头的三极管）、接地三横线符号、文字标签 `<name>\n<value_text>`（无噪电阻追加换行 `"no noise"`）、三条及以上线段交汇处的实心黑点，以及 `"in"`、`"out"` 端口空心圆圈，按 `(0.75 * width + 1, 0.75 * height + 1)` 英寸尺寸与 `dpi=160` 保存至 `figure_path`。

## 软件实现

### 模块与函数分工

- `cable.py`：负责读出线缆组件的读取、内联辅助与频域传播。`read_cable` 读取 `afe/<线缆名>.json` 并校验 `impedance_ohm`、`velocity_factor`、`attenuation_db_per_m`、`source` 四个键；`read_cable_snapshot` 另对文件字节流算 SHA-256 摘要，返回 `{"name": <str>, "sha256": <hex_str>, "impedance_ohm": <number>, "velocity_factor": <float>, "attenuation_db_per_m": <dict>, "source": <str>}` 供节点指纹与 `node.json` 快照使用（文件内容进指纹，文件路径不进）；`component_of_snapshot` 把快照还原为 `CableComponent`；`cable_of` 校验 `readout.cable` 与 `length_m` 并构造 `Cable`；`loss_coefficients` 由两个频率处的衰减解出 $a_s$、$a_d$；`attenuation_db_per_m`、`transfer_factor`、`through_cable` 与 `propagate_wave` 给出单位长度衰减、频域传递因子、末级波形滤波与内联行波传播；`inline_cables`、`max_inline_delay_s`、`subset_chain` 与 `probe_chain` 供时域求解、窗口计算与探针复用内联电缆链。
- `circuit.py`：负责前端放大器 SPICE 子电路文件的解析、元件数值覆写与重写。`spice_number` 解析带词头的 SPICE 数值；`read_subcircuit` 将单个 `.cir` 文件解析为端口、元件与外部模型字典；`chain_paths`、`read_chain`、`named_chain` 与 `read_afe` 定位并组装多级放大器与末级负载链，并生成带各 `.cir` 字节流 `"sha256"` 摘要的组件快照；`afe_element_value` 与 `set_afe_element_value` 按 `<级名>.<元件名>`（末级负载可用其 `.cir` 文件名词干或 `"load"`）读写快照中对应元件唯一的国际单位制数值；`finite` 与 `amplifier_overrides` 校验有限数值并按 `readout.amplifier.<级>.<元件>` 经 `set_afe_element_value` 覆盖子电路元件值（元件值为 `None`/JSON `null` 时经 `afe_element_value` 校验地址后保留组件默认值）；`chain_at` 在放大器链副本上给每个有噪电阻的 `dtemp` 加上目标温度与 300.15 K 的差值，保留 `noisy=0` 的电阻与内联 `Cable` 级（保持 300.15 K 参考温度）不变。目标温度和换算后的电阻绝对温度都须为有限正数，否则抛出 `ValueError`。若任一主子电路含 `X` 实例或外部有非注释内容，`from_device=True` 时返回整条原链，显式调温时抛出 `ValueError`。`subcircuit` 将子电路字典转换为 SPICE `.subckt` 文本。
- `linear_mna.py` 负责线性电路的矩阵装配、瞬态卷积、端口导纳与电阻热噪声计算。
- `spice.py`：负责拼接完整网表、选择求解器并按需驱动 `ngspice` 批处理求解。`_bin_centres`、`_current_sources`、`_chain`、`_transient`、`write_netlist`、`write_short_circuit_netlist` 与 `write_noise_netlist` 生成瞬态、短路电流与频域噪声网表；`_ngspice` 与 `_run` 调用 `ngspice -b` 并插值采样；`solve`、`short_circuit_currents` 与 `output_noise_spectrum` 为对外求解入口（其中 `write_short_circuit_netlist` 与 `short_circuit_currents` 命令行不出短路电流，留作脚本与物理契约测试使用）。
- `spectral_noise.py`：`fft_bin_edges` 生成扩展记录频格边界，`power_spectrum` 校验并平方单边幅度谱，`band_power` 直接积分各格功率，`total_noise` 给出整个谱的均方根，`prepare_noise_plan` 构建端点快路径、Wood–Chan 循环嵌入或对称平方根切比雪夫频域分组的不可变抽样计划，`noise_from_bin_power` 与 `noise_from_spectrum` 生成与式 (10)–(13) 分布等价的时域平稳高斯噪声波形。
- `pulse_edge.py`：负责判定各读出通道的输出脉冲极性。`collected_charge_sign` 由器件偏压判定收集载流子符号，`chain_sign` 用 $1\ \text{pF}$ 平板探针电路测定放大器链同相或反相，`pulse_edges` 返回各通道的 `"rising"` 或 `"falling"` 列表。
- `job.py`：负责单作业从感应电流文件到读出波形文件的批处理调度。`_solve` 与 `_solve_part` 执行单事例全电路或条形行局部自适应扩展求解，电路各级均无 `Cable` 时，`noise_spectra` 按 `circuit.alike` 复用对称通道噪声谱，`_small_signals` 分批计算小信号卷积，`write_waveforms` 选择求解方式并完成通道筛选、独立随机流噪声叠加与写出；可选参数 `min_duration_s`（默认 `0.0`，单位 $\text{s}$）为 `ceil_step` 设定最低标准窗长，配合 `strict_min_duration=True` 时若本作业实际最长漂移所需窗长超出该预设档位则抛出 `ValueError`（绝不静默截断）。
- `waveforms.py`：定义 `EventWaveforms`、`Waveforms` 数据类及 `_check_layout`、`create_waveforms`（写文件头和空数据集，`write_waveforms` 一开始就调用，电流文件不含事例时文件也在）、`append_waveforms`、`read_waveforms`、`read_windows`、`read_circuit_values`，负责 `readout.h5` 的稀疏追加写入与读取，以及 `write_noise_spectra`、`read_noise_spectra`：写入与读回各输出在电缆之后的噪声幅度谱密度（数据集 `noise_frequency`、`noise_density`），供数字化给未命中的事例抽纯噪声。`raser.core.readout.waveforms.read_enc(path)` 依次返回 `enc`、`enc_index`、`enc_injection` 三个数组，文件里没有时返回 `None`。`create_waveforms`、`append_waveforms` 和 `write_noise_spectra` 的 `path` 参数只接受文件路径。
- `schematic.py`：提供 `read_hints_text`、`read_hints`、`validate_stage`、`arrange`、`layout`、`value_text` 与 `draw`，支持直接基于内存 `.cir` 文本与预解析 `stage`/`hints` 校验排布并绘制原理图，不二次读盘；`draw` 可选 `ports` 参数用真实端口名映射节点替代原理图通用的 `in`/`out` 标签。
- `network.py`：计算阻性层网络对点冲击的响应，并将结果写入文件。`NETWORK_DT_S`、`NETWORK_BINS` 与 `NETWORK_CHARGE_C` 给出默认时间箱宽度、基础箱数（`2000`）与注入电荷量，`network_bins(chain, outputs, dt)` 在基础箱数上按各输出最大内联电缆延时自动扩窗；`impulse_point` 与 `scan_points` 解析 `--at` 单点坐标并生成中线扫描点数组；`impulse_response(my_d, circuit, chain, points_um, dt=10e-12, bins=None, charge=1e-15)`（`bins=None` 时取 `network_bins`）逐点将各 RC 格点份额作为首箱矩形脉冲电流调用 `spice.solve`，按 `circuit.outputs` 顺序返回形状 `(points, outputs, bins)` 的输出电压（$\text{V}$）；`write_network_file` 将冲击点、输出电压与电路参数写出 `network.h5`；`admittance(circuit, frequencies_hz)` 对每个读出端口加 $1\ \text{V}$ 交流小信号、其余端口交流接地、感应电流源开路，按式 (8) 返回形状 `(frequencies, outputs, outputs)` 的复数导纳矩阵（$\text{S}$）；命令行噪声谱不调 `admittance`，噪声按各通道自身谱独立抽取，该函数留作脚本与测试接口。
- `draw_network.py`：绘制阻性层的物理布局、网络冲击响应图与器件网络电路图。`layout_geometry` 返回居中 RC 格点阵列、读出条/焊盘与接地接触的物理坐标矩形（$\mu\text{m}$）；`layout` 绘出阻性层俯视图（遵循 [出图](../supports/figures.md) 规范，不写总标题，在图右侧图例下方以 10 pt 注记尺寸、网格、方阻、耦合介质与接地情况，长宽比大于 `2.5` 的细长条阵不强行等比例），读出条/焊盘标注带白底衬框，单点模式冲击星标落在该条/焊盘附近时把文字移到远离星标的一端，经 `raser.supports.figures.save` 在 `folder` 下存为 `network_layout.png` 与 `.pdf`；`sharing` 绘制各读出电极波形最大绝对值及积分随冲击点 $x$ 的变化，经 `raser.supports.figures.save` 在 `folder` 下存为 `network_sharing.png` 与 `.pdf`；`waveforms` 绘制单个冲击点上各读出电极的输出波形，各电极按 Okabe–Ito 色板取色并按 `WAVEFORM_LINESTYLES` 的 `-`、`--`、`-.`、`:` 每 4 个电极循环线型，有助于辨认线型不同的重合波形（每 4 个电极线型重复、每 8 个电极颜色与线型同时重复），经 `raser.supports.figures.save` 存为 `network_waveforms.png` 与 `.pdf`；`schematic` 生成临时 `.cir` 子电路（一般情况下取前两个输出节点选主通路，单行 RC 网络按电阻链排列），把 `circuit.outputs` 的全部真实输出名作为 `ports` 传给 `schematic.draw` 标注每个端口，按元件名前缀添加步长 3 的布局提示（`Rxlayer_`、`Rlayer_` 标 `; right 3`，`Rylayer_`、`Cpad_` 标 `; up 3`，`Clayer_` 标 `; down 3`）留出标签与走线间距，绘成 `network_schematic.png`；RC 格点数超过 `MAX_SCHEMATIC_1D_NODES`（一维条阵）或 `MAX_SCHEMATIC_2D_NODES`（二维网格，按含 `Rylayer_` 判定），或元件数超过 `MAX_SCHEMATIC_ELEMENTS` 时，打印一行 INFO 并返回 `None`，不进入 `schematic.draw`；`schematic_drawn(circuit)` 按同一上限返回 `schematic` 是否会画这张图；`draw_network_figures`、`network_figures`、`missing_figures`、`network_complete`、`recover_plots` 与 `replace_plots` 负责整套网络图编排、节点图完备性检查与 `plots.part`/`plots.old` 原子换图恢复。
- `draw_chain.py`：放大器链的原理图与冲激响应。`BARE_PF`、`IMPULSE_DT_S`、`IMPULSE_BINS` 与 `IMPULSE_CHARGE_C` 给出默认空载电容（$0.001\ \text{pF}$）、时间箱宽（$10\ \text{ps}$）、箱数（$2000$）与注入电荷（$1\ \text{fC}$）；`device_figure_stem` 将器件名规范化为 `plots/` 下长度受限（不超过 `MAX_DEVICE_STEM_BYTES` 字节，超长时截断并附 12 位 SHA-256 摘要）的单一安全文件名词干 `impulse_response_<安全器件名>`（图例保留原名）；`impulse_response` 用 `planar_circuit` 在链的输入端接一个电容，在第一个时间箱置入非零电流并经 `spice.solve` 的箱中心 PWL 电流源注入（峰值 $Q/\Delta t$、底宽 $2\Delta t$、面积为 $Q$ 的对称三角电流脉冲），求负载上的输出电压；`schematic` 在同一坐标系中按网表顺序连接每一级的输出端和下一级的输入端。多部件链的输入端用感应电流源与并联电容表示单通道等效输入，图中不列参数表。单独绘制一级时保留其端口。图保存为 `schematic.png`/`.pdf`（支持 `chain`、`stages` 与 `hints_by_part` 直接复用内存快照）；`impulse_responses` 画 `impulse_response.png`/`.pdf` 和 `impulse_response_<安全器件名>.png`/`.pdf`（电容为 `None` 时器件图仅含空载曲线；均接受可选仅关键字参数 `chain`）；`chain_figures`、`missing_figures`、`draw_chain_figures` 与 `replace_plots` 提供 `--draw` 节点的图件清单、完备性检查与 `plots.part`/`plots.old` 原子换图恢复。

### 核心数据结构

- `CableComponent`（`cable.py`）：冻结数据类，包含名称 `name`、特性阻抗 `impedance_ohm`（$\Omega$）、传播速度 `velocity`（$\text{m/s}$）、趋肤效应损耗系数 `skin`（$\text{Np}\cdot\text{m}^{-1}\cdot\text{Hz}^{-1/2}$）与介质损耗系数 `dielectric`（$\text{Np}\cdot\text{m}^{-1}\cdot\text{Hz}^{-1}$）；`read_cable_snapshot` 返回的快照字典为 `{"name": <str>, "sha256": <hex_str>, "impedance_ohm": <number>, "velocity_factor": <float>, "attenuation_db_per_m": <dict>, "source": <str>}`。
- 子电路与放大器链字典（`circuit.py`）：`read_subcircuit` 返回 `{"ports": {"in": <str>, Optional["out"]: <str>}, "elements": {<designator>: <dict>}, Optional["models"]: list[str]}`，其中电阻值键 `"ohm"` 单位为 $\Omega$、电容值键 `"farad"` 单位为 $\text{F}$、电感值键 `"henry"` 单位为 $\text{H}$、直流电压源键 `"volt"` 单位为 $\text{V}$、压控电压源键 `"gain"` 无量纲；`read_chain` 与 `named_chain` 返回 `{"stages": {<name>: <stage_dict>}, "load": <load_dict>}`，其中 `named_chain` 的电缆级用 `Cable` 实例表示；`read_afe` 返回 `{"name": <str>, "sha256": {<part>: <hex_str>}, "stages": ..., "load": ...}` 供生命周期 `files["afe"]` 记入 `node.json`。
- `DeviceCircuit`（定义于 `src/raser/core/field/device_circuit.py`，见 [field.md](field.md)）：冻结数据类，包含器件 SPICE 元件行元组 `lines: tuple[str, ...]`、感应电流源节点对映射 `sources: dict[str, tuple[str, str]]`、读出通道输出节点映射 `outputs: dict[str, str]` 以及共享噪声谱的对称输出通道分组 `alike: tuple[tuple[str, ...], ...]`。
- `EventWaveforms`（`waveforms.py`）：单事例读出波形记录，包含事例编号 `event: int`（无量纲）、首个时间箱左边界时刻 `t0: float`（$\text{s}$）、存储通道的时间箱中心输出电压矩阵 `voltage: np.ndarray`（形状 `(stored_electrodes, bins)`，`float64`，$\text{V}$）以及与 `voltage` 各行对应的通道名称列表 `electrodes: list[str] | None`（写入时若为 `None` 表示包含文件的全部 `electrodes`）。
- `Waveforms`（`waveforms.py`）：`read_waveforms` 返回的整文件波形容器，包含全部输出通道名称列表 `electrodes: list[str]`、时间箱宽度 `dt: float`（$\text{s}$）、事例波形列表 `events: list[EventWaveforms]` 与 `electrodes` 顺序对应的脉冲边沿方向列表 `pulse_edge: list[str]`（每项为 `"rising"` 或 `"falling"`），以及前段长度 `pre_window: float`（$\text{s}$）。

## 接口

命令与 `readout` 段的设置（如 `readout.amplifier`、`readout.sheet_resistance`）见 [../stages/readout.md](../stages/readout.md)，器件等效电路 `DeviceCircuit` 的参数提取与构建见 [field.md](field.md)，前端读出电路组件的详细图文说明见 [../components/readout.md](../components/readout.md)。使用者能设的只有下表列出的器件文件键、`.cir` 组件文件键，以及放大级元件数值的覆盖；页内其余参数（`LOWEST_NOISE_HZ`、`PART_EDGE`、`PER_DECADE`、`RECORD`、`NO_ANSWER_V`、探针电路参数）均写死在代码里。

放大级元件数值的覆盖：`read_subcircuit` 读出的各放大级描述（元件名下的纯数值）写进 `readout` 节点的 `node.json`，实验 `config.json` 在 `readout.amplifier` 槽位里按 `readout.amplifier.<放大级名>.<元件名>` 寻址改写或扫描这些数值（`readout.amplifier` 是槽位，放大器链加一层级名），例如写成 `{"name": "ChargeSensitiveCremat", "ChargeSensitiveCremat": {"Cf": 2e-12}}` 或把 `Cf` 写成 `[1.4e-12, 2e-12, 3e-12]`。`<放大级名>` 是放大级在链中的名字，即 `.cir` 文件名词干，同一文件在链中重复出现时第二个起带后缀（`Gali52_2`）；`<元件名>` 是 `.cir` 里的元件名（如 `Cf`、`Rf`、`E1`）。值是国际单位制下的纯数字，按元件种类分别为电阻 $\Omega$、电容 $\text{F}$、电感 $\text{H}$、直流电压源 $\text{V}$、压控电压源增益（无量纲），写成 `2e-12` 这样的十进制数；SPICE 词头写法（`2p`）用在 `.cir` 文件里。改电路结构（增删元件、改节点）则复制 `.cir` 另存为新名字（文件名词干与 `.subckt` 名一致），放进 project 的 `components/afe/`，组件查找先查 project 再查库内，链名里换成新名字。换放大器链时把 `readout.amplifier` 写成新的组件名字符串，扫放大器链时写成组件名列表（如 `["SantaCruz+Gali52+Termination50", "BroadBandCividec+Termination50"]`），这时槽位整个换成那套组件（扫描槽位组件名列表时不能同时在对象里写内部元件覆盖）。

### 器件文件读取的键

| 键或派生属性 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `det_name` | 器件文件名词干 | 无 | 器件名称，用于 `pulse_edge.py` 报错信息 |
| `bias.electrode` | 无（必选） | 无 | 施加偏置电压的电极名称（其余电极接地），由 `collected_charge_sign` 读取 |
| `bias.voltage` | 无（必选） | $\text{V}$ | 偏置电压，与 `bias.electrode` 共同决定读出电极收集电子（`-1`）或空穴（`+1`） |
| `read_out_contact` | 无（必选） | 无 | 读出电极字典列表，每项含 `"name"`；长度为 `1` 时扩展到全部输出通道，否则长度须等于 `len(circuit.outputs)` |
| `temperature` | 无（仿真链必选） | $\text{K}$ | 器件电阻的工作温度，也是支持调温的前端的默认温度 |
| `capacitance_pF`, `bias_resistance_ohm`, `coupling_capacitance_pF`, `metal_resistance_ohm_per_cm`, `undepleted_resistance_ohm`, `undepleted_capacitance_pF`, `resistive_layer` | 见 [field.md](field.md) | $\text{pF}$, $\Omega$, $\Omega/\text{cm}$ | 由 [field.md](field.md) 的 `circuit_parameters.py` 读取以构建传入本包的 `DeviceCircuit` 与 `circuit_values`（写入 `readout.h5` 的 `device_circuit` 属性） |

### 组件文件的键

#### 元件语法与布局提示

每个 `.cir` 组件文件须包含一个与文件名词干同名的主子电路 `.subckt <文件名> ...`（接地节点固定为 `"0"`），主子电路之外的非注释行原样存入 `"models"`。主子电路内支持的声明、元件行语法及行尾 `;` 后的原理图布局提示如下：

| 键或元件行格式 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `.subckt <文件名> in out` / `.subckt <文件名> in` | 无（必选） | 无 | 主子电路端口声明：前序放大级必须声明双端口 `in out`，末级终端负载必须仅声明单端口 `in` |
| `R<名> <节点1> <节点2> <数值>` | 无 | $\Omega$ | 含热噪声的电阻（解析为 `{"between": [n1, n2], "ohm": R}`） |
| `R<名> <节点1> <节点2> <数值> noisy=0` | 无 | $\Omega$ | 无热噪声的电阻（解析为 `{"between": [n1, n2], "ohm": R, "noiseless": True}`） |
| `R<名> <节点1> <节点2> <数值> dtemp=<差>` | 无 | $\Omega$, $^\circ\text{C}$ | 热噪声温度比电路温度高 `<差>` 的电阻（解析为 `{"between": [n1, n2], "ohm": R, "dtemp": <差>}`） |
| `C<名> <节点1> <节点2> <数值>` | 无 | $\text{F}$ | 电容（解析为 `{"between": [n1, n2], "farad": C}`） |
| `L<名> <节点1> <节点2> <数值>` | 无 | $\text{H}$ | 电感（解析为 `{"between": [n1, n2], "henry": L}`） |
| `V<名> <正节点> <负节点> [dc] <数值>` | 无 | $\text{V}$ | 直流电压源（解析为 `{"between": [n+, n-], "volt": V}`） |
| `E<名> <输出+> <输出-> <跟随+> <跟随-> <增益>` | 无 | 无量纲 | 压控电压源（解析为 `{"between": [o+, o-], "follows": [f+, f-], "gain": G}`） |
| `X<名> <节点...> <子电路模型名>` | 无 | 无 | 调用同一文件主子电路外定义的子电路实例（解析为 `{"model": <模型名>, "nodes": [...]}`） |
| `; <方向> [<步数>]` | 自动排布（给定方向时默认 `2.0`） | 网格步 | `schematic.py` 布局提示：指定从元件第一节点到第二节点的方向（`right`、`left`、`up`、`down`）与网格步数 |
| `; <主提示>, shift <方向> [<步数>]` | 无偏移（给定方向时默认 `2.0`） | 网格步 | `schematic.py` 布局提示：将元件整体平移并通过直角折线导线连回两端节点 |
| `; npn` | 无（`X` 实例绘图必选） | 无 | `schematic.py` 布局提示：将三节点（依次为集电极、基极、发射极）的 `X` 实例绘制为基极在左的 NPN 双极晶体管符号 |
| `; amp` | 主通路上共地 `E` 自动采用 | 网格步（固定向右 `2.0`） | `schematic.py` 布局提示：将控制负端与输出负端共地的压控电压源 `E` 绘制为三角形放大器符号 |

元件数值支持科学计数法与不区分大小写的 SPICE 词头：`t`（$10^{12}$）、`g`（$10^{9}$）、`meg`（$10^{6}$）、`k`（$10^{3}$）、`m`（$10^{-3}$）、`u`（$10^{-6}$）、`n`（$10^{-9}$）、`p`（$10^{-12}$）、`f`（$10^{-15}$），词头后紧跟的单位字母会被忽略。

#### 库中组件

`raser/components/afe/`（详见 [../components/readout.md](../components/readout.md)）包含以下 6 个 SPICE 组件：

| 组件名称 | 端口数 | 电路描述 |
| --- | --- | --- |
| `ABCStar` | 2（放大器级：`in`, `out`） | ATLAS ITk 条形探测器读出芯片的一个通道，各级为理想源，达峰 `22 ns`，增益 `85 mV/fC` |
| `BroadBandCividec` | 2（放大器级：`in`, `out`） | CIVIDEC C2 宽带同相电流放大器，带宽 `1 MHz - 2 GHz`，增益 `40 dB` |
| `ChargeSensitiveCremat` | 2（放大器级：`in`, `out`） | Cremat CR-110-R2.2 电荷灵敏前放，空载增益 `1.4 V/pC`，衰减时间 `140 us` |
| `Gali52` | 2（放大器级：`in`, `out`） | Mini-Circuits GALI-52+ 反相增益模块，低频增益 `22.66 dB`，极点 `1.41 GHz` |
| `SantaCruz` | 2（放大器级：`in`, `out`） | UC Santa Cruz 单通道 LGAD 读出板，基于 `BFR840L3RHESD` 的 `475 Ohm` 反馈反相跨阻级 |
| `Termination50` | 1（终端负载：`in`） | `50 Ohm` 接地终端电阻 |

![BroadBandCividec 原理图](../../images/readout/schematic-BroadBandCividec.png)

CIVIDEC C2 宽带电流放大器，带宽 `1 MHz - 2 GHz`，增益 `40 dB`。`Rbias` 是输入端的 `1 MΩ` 直流偏置，`Cin` 是 `1 nF` 交流耦合；输入的 `50 Ohm` 拆成产生噪声的 `Rn`（`325.4 Ohm`）和无噪声的 `Rq`（`59.08 Ohm`，`noisy=0`）两个并联电阻，使 `2 GHz` 单极点带宽内的输入电流噪声等于厂家给的 `0.4 uA rms`。`E1` 的增益是 `200`，经 `50 Ohm` 输出电阻 `Rout` 与 `50 Ohm` 负载分压后为 `100`，即 `40 dB`；`Rp`（`1 Ohm`）、`Cp`（`79.58 pF`）给出 `2 GHz` 的单极点。

图由 `raser readout --draw schematic <实验文件夹>` 画出，该实验 `config.json` 的 `readout.amplifier` 写 `"BroadBandCividec"`，图存为 `./afe/BroadBandCividec/plots/schematic.png`。

![ChargeSensitiveCremat 原理图](../../images/readout/schematic-ChargeSensitiveCremat.png)

Cremat CR-110-R2.2 电荷灵敏前放，空载增益 `1.4 V/pC`，衰减时间 `140 us`。输入电容 `Cin`（`12.24 pF`）与等效输入电压噪声电阻 `Rs`（`43.1 Ohm`）接在反相增益 `-3000` 的第一级 `E1` 前，跨接 `Cf`（`1.4 pF`）与 `Rf`（`100 MOhm`）并联反馈以及无噪声极点 `Rp`（`1 kOhm`，`noisy=0`）、`Cp`（`401.3 pF`），再经增益 `+2` 的第二级 `E3` 与 `50 Ohm` 输出电阻 `Rout` 输出。

图由 `raser readout --draw schematic <实验文件夹>` 画出，该实验 `config.json` 的 `readout.amplifier` 写 `"ChargeSensitiveCremat"`，图存为 `./afe/ChargeSensitiveCremat/plots/schematic.png`。

### 输入与输出文件格式

`write_waveforms` 通过 [current.md](current.md) 的 `read_currents(currents_path)` 读取上游 `current.h5` 的属性 `electrodes`（字符串数组）、`dt`（`float64`，$\text{s}$）以及各事例的 `event`（`int64`）、`t0`（`float64`，$\text{s}$）和还原为全电极形状 `(len(electrodes), count)` 的时域感应电流 `current`（`float64`，$\text{A}$）。

输出文件 `readout.h5` 按四步产生：带噪声种子时先计算各输出的噪声谱（内联 `cable` 级直接由 `noise_spectra` 计入衰减与电缆热噪声，旧式末级 `readout.cable` 另乘传递因子幅值 $|H_r(f)|$）。仅当每个输出在电流文件中都有同名电极时，才计算瞬间注入响应和 ENC。程序随后写入文件头，然后按输入顺序为每个事例追加一行。事例有输入（任一电极有非零感应电流）才求解电路，解出的各输出中最大电压摆幅大于零时，只存摆幅不小于这一最大摆幅 `PART_EDGE = 1e-3` 倍的输出通道（旧式末级 `readout.cable` 在末级滤波前判断，内联 `cable` 级已在电路求解中完成传播），存下的通道按需施加末级线缆滤波再加噪声，无输入或解全为零的事例也追加一行但 `stored = 0`；最后，程序写入已计算的噪声谱和适用的三个 `enc` 数据集，即使电流文件中没有事例也会写入。`read_waveforms` 读出时按各事例实际保存的通道列表还原为 `EventWaveforms`。直接用 h5py 读取时，第 $e$ 个事例的通道下标是 `index[a:a + stored[e]]`，其中 $a$ 为前 $e$ 个事例 `stored` 之和；其中第 $j$ 条通道的波形是 `voltage[b + j*count[e] : b + (j+1)*count[e]]`，其中 $b$ 为前 $e$ 个事例 `stored * count` 之和；某通道下标不在该事例的 `index` 段里，即该事例未存这条通道。

新建 `readout.h5` 和 `network.h5` 时，程序使用 `track_order=True`，使 HDF5 可以在对象头外存储超过 64 KiB 的属性，例如 `electrodes` 和波形文件的 `pulse_edge`。h5py 按创建顺序列出新文件的根属性和数据集。现有格式的旧文件可以直接读取，`append_waveforms` 向旧波形文件追加事例时保留原文件头。

通道顺序由 `electrodes` 数组指定。波形文件中，`noise_density[k, :]` 对应第 `k` 个通道在 `noise_frequency` 各频点的噪声谱。重新绘制网络响应时，程序从 `network.h5` 读取注入位置 `point`（µm）和电压 `voltage`（V）。`voltage[i, k, :]` 是在 `point[i]` 注入时第 `k` 个通道的波形。

**`readout.h5` 文件属性（Attributes）**

| 属性名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | 字符串数组 | 无 | `circuit.outputs` 定义的全部读出输出通道名称列表 |
| `dt` | `float64` | $\text{s}$ | 时间箱宽度（与输入 `current.h5` 的 `dt` 相同） |
| `pre_window` | `float64` | $\text{s}$ | 前段长度 $n_{\text{pre}}\Delta t$（式 (21)）；这一段没有感应电流，重建用它估基线 |
| `pulse_edge` | 字符串数组（写入时可选，读取时必选） | 无 | 与 `electrodes` 顺序一一对应的输出脉冲极性，每项为 `"rising"` 或 `"falling"` |
| `device_circuit` | JSON 字符串（可选） | $\text{F}$, $\Omega$, $\text{F/m}^2$ | `write_waveforms` 收到 `circuit_values` 时写入器件电路的元件取值及来源。`read_circuit_values` 返回解析后的字典，属性缺失时返回 `None`。[统计分析环节](../stages/analysis.md)从该属性提取条电容 |

**`readout.h5` 数据集（Datasets）**

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | 无 | 事例编号（与输入 `current.h5` 的 `event` 一致） |
| `t0` | `(events,)`, `float64` | $\text{s}$ | 该事例首个时间箱左边界时刻 |
| `count` | `(events,)`, `int64` | 箱 | 该事例中每条保存波形的时间箱数（等于补长后的总箱数 $n_{\text{tot}}$，见“读出的时间窗”） |
| `stored` | `(events,)`, `int64` | 个 | 该事例中保存波形的输出通道数（无信号事例为 `0`） |
| `index` | `(sum(stored),)`, `int64` | 无 | 每个被保存输出通道在 `electrodes` 属性中的下标（从 `0` 起），按 `stored` 切分到各事例 |
| `voltage` | `(sum(stored * count),)`, `float64`（gzip） | $\text{V}$ | 各被保存通道在 `count` 个时间箱中心的输出电压，按事例与保存通道顺序首尾拼接 |
| `enc` | `(events,)`, `float64`（可选） | $e$ | 各事例中净电荷绝对值最大的电极的等效噪声电荷；所有电极的净电荷都为零，或该电极没有保存波形时为 NaN。三个 `enc` 数据集只在加噪声、且各输出与电流文件的电极同名时写入 |
| `enc_index` | `(events,)`, `int64`（可选） | 无 | 该电极在 `electrodes` 属性中的下标；净电荷都为零，或该电极没有保存波形时为 `-1` |
| `enc_injection` | `(len(electrodes),)`, `float64`（可选） | $e$ | 各输出对瞬间注入的等效噪声电荷，顺序同 `electrodes` 属性；注入电荷后输出不动的为 NaN |

### 绘图输出

`schematic.py` 中的 `draw(path, figure_path, stage=None)` 将单个 `.cir` 子电路文件（或已覆写的 `stage` 字典配 `path` 布局提示）渲染为原理图文件：

| 文件名 | 内容 | 单位 |
| --- | --- | --- |
| `draw` 传入的 `figure_path`（文档图像为 `afe-schematic-<组件名>.png`） | 子电路原理图：包含标题 `<文件名词干>`、端口圆圈（`in`、`out`）、各元件符号、元件名与格式化数值标签（`value_text`，无噪电阻标注 `no noise`）、接地符号及直角连接导线（隐藏坐标轴，`dpi=160`） | 内部排布坐标为无量纲网格步（输入端口 `in` 位于 `(0.0, 0.0)`），图像尺寸为 `(0.75 * width + 1, 0.75 * height + 1)` $\text{in}$ |
| `network_layout.png`, `.pdf` | 阻性层俯视图（无总标题，符合 [出图](../supports/figures.md)）：器件外框与 RC 格点网格线、按格点跨度填充的读出焊盘或条（颜色与 `sharing`、`waveforms` 一致，标注带白底衬框）、斜线填充的接地接触，图右侧图例下方以 10 pt 注记尺寸、网格规格、方阻及来源、耦合介质或直接接触、接地情况（无接地接触时显式标出提示）；单点模式标出冲击点并把附近读出标注移到远离星标处，扫描模式画中线扫描路径（由 `draw_network.layout` 经 `raser.supports.figures.save` 写出；长宽比大于 `2.5` 的细长条阵不强行等比例） | `x [μm]`, `y [μm]`；右侧注记中的 $\Omega$/sq、$\mu\text{m}$、$\text{pF/mm}^2$ |
| `network_sharing.png`, `.pdf` | 左右两幅共用冲击点横坐标：左幅为各读出电极波形的最大绝对值随冲击点 $x$，右幅为各读出电极波形对时间的积分随 $x$（由 `draw_network.sharing` 经 `raser.supports.figures.save` 写出） | `x of the impulse [μm]`, `Amplitude [mV]`, `Integral of the waveform [mV ns]` |
| `network_waveforms.png`, `.pdf` | 一个冲击点上各读出电极的输出波形，各电极按 Okabe–Ito 色板取色并按 `-`、`--`、`-.`、`:` 每 4 个电极循环线型（有助于辨认线型不同的重合波形；每 4 个电极线型重复、每 8 个电极颜色与线型同时重复），时间轴取到所有电极最后一次超过全局最大绝对值 `1%` 时刻的 `1.5` 倍（不超过总窗口；全零时画满总窗口；由 `draw_network.waveforms` 经 `raser.supports.figures.save` 写出） | `Time [ns]`, `Amplitude [mV]` |
| `network_schematic.png` | 器件网络的电路图，以 `circuit.outputs` 全部真实输出名（如 `pad1`、`pad2`、`pad3`）标注每个输出端口，标各元件名与数值（由 `draw_network.schematic` 按元件名前缀加步长 3 的布局提示后调用 `schematic.draw(..., ports=outputs)` 绘制）；超过 RC 格点数或元件数上限时打印一行 INFO 并跳过 | 内部排布坐标为无量纲网格步（元件数值标注 $\Omega$、$\text{F}$ 等单位） |

## 参考文献

- [1] W. Riegler, “An application of extensions of the Ramo-Shockley theorem to signals in silicon sensors”, Nucl. Instrum. Methods Phys. Res. A 940 (2019) 453, doi:10.1016/j.nima.2019.06.056
- [2] L. W. Nagel, *SPICE2: A Computer Program to Simulate Semiconductor Circuits*, Memorandum No. ERL-M520, Electronics Research Laboratory, University of California, Berkeley (1975), https://www2.eecs.berkeley.edu/Pubs/TechRpts/1975/9602.html
- [3] C.-W. Ho, A. E. Ruehli, P. A. Brennan, “The Modified Nodal Approach to Network Analysis”, IEEE Trans. Circuits Syst. 22 (1975) 504, doi:10.1109/TCS.1975.1084079
- [4] J. B. Johnson, “Thermal Agitation of Electricity in Conductors”, Phys. Rev. 32 (1928) 97, doi:10.1103/PhysRev.32.97
- [5] H. Nyquist, “Thermal Agitation of Electric Charge in Conductors”, Phys. Rev. 32 (1928) 110, doi:10.1103/PhysRev.32.110
- [6] S. O. Rice, “Mathematical Analysis of Random Noise”, Bell Syst. Tech. J. 23 (1944) 282, doi:10.1002/j.1538-7305.1944.tb00874.x
- [7] Belden, *Belden 8259 产品数据表*, https://www.belden.com/products/cable/coax-triax-cable/50-ohm-coax-cable/8259
- [8] ngspice User’s Manual, §3.3.1, “Resistors”, https://ngspice.sourceforge.io/docs/ngspice-manual.pdf
- [9] ngspice 41, `RESnoise`, https://github.com/ngspice/ngspice/blob/ngspice-41/src/spicelib/devices/res/resnoise.c
- [10] H. Spieler, *Semiconductor Detector Systems*, Oxford University Press (2005), §3.7.2, §4.2
