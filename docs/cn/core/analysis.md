# 统计分析（`core/analysis`）

`src/raser/core/analysis/` 承接 [载流子输运](current.md) 写出的各读出电极净感应电荷与进入漂移的电子-空穴对数、[事件重建](reconstruction.md) 写出的作业级事件表 `EventTable`（`reconstruction.h5`，及链外脚本可选传入的单事例字典 `InputWaveform.data`）、[能量沉积](deposit.md) 记录的最早沉积时刻与沉积步坐标能量，以及 [器件定义](device.md) 提供的 `Detector` 几何属性。该包计算逐事例电荷收集效率，使用无分箱截断高斯最大似然迭代拟合提取分布核心宽度作为分辨率，并通过 PyROOT 对事件表脉冲特征做分箱高斯拟合、朗道拟合、团簇大小统计，以及条形一维重心、空间残差高斯拟合与 $\eta$ 位置校准。算出的效率、核心宽度、朗道与空间分辨统计量交由 [统计分析环节](../stages/analysis.md) 汇总写出单点与跨点结果文件及 `.png`、`.pdf` 分布图；链外直接调用 `WaveformStatistics` 的各拟合与填充方法时另可输出 `.pdf`、`.C` 图像。

## 物理

### 电荷收集效率

半导体探测器在单个事例中的电荷收集效率（Charge Collection Efficiency, CCE）定义为全部读出电极收集到的带符号净感应电荷代数和的绝对值与该事例进入漂移的电子-空穴对（雪崩倍增前）总电荷量之比。该定义不区分电极所收集载流子的极性；当器件存在雪崩倍增时，收集效率可大于 $1$：

$$\eta = \frac{\left|\sum_{j=1}^{N_{\text{ele}}} Q_j\right|}{N_{\text{pairs}}\,e} \tag{1}$$

其中：

- $\eta$：单个事例的电荷收集效率（无量纲）；
- $Q_j$：第 $j$ 个读出电极在该事例中的带符号净感应电荷，$\text{C}$（由 [current.md](current.md) 写出）；
- $N_{\text{ele}}$：读出电极总数（无量纲）；
- $N_{\text{pairs}}$：该事例进入漂移的电子-空穴对数（雪崩倍增前），对：`current.h5` 把它记为 `sensitive_pairs`，即器件内、电极阵列上方且生于非导电区的对（见 [current.md](current.md)）；生在非导电区、因场强过低在移动前就停下的对也算在内，它们是真实的收集损失，在分子里贡献零电荷。[../stages/analysis.md](../stages/analysis.md) 取它作分母，文件缺这一列或值为 `NaN`、负数时报错；全部对数 `pairs`（由 [deposit.md](deposit.md) 电离产生并经 [current.md](current.md) 记录）含生在导电区的对，不作分母；
- $e$：元电荷，代码中常数 `ELEMENTARY_CHARGE` 取 $1.602176634\times 10^{-19}\ \text{C}$，由 `core/model/constants.py` 的 `ELEMENTARY_CHARGE_C` 导入。

式 (1) 由 `collection.py` 中的 `collection_efficiency(charge, pairs)` 计算。半导体辐射探测器的电荷收集效率定义见文献 [1]，元电荷 SI 定值见文献 [2]。

### 分布核心宽度与截断高斯拟合

探测器定时残差（如重建时刻减最早沉积时刻 $t_{\text{reco}} - t_{\text{truth}}$）的分布常带有非高斯长尾，时间分辨率由分布核心区（core）的宽度表征。代码先围绕样本中位数构建鲁棒初始窗口，再在有限窗口 $[a, b]$ 内仅利用落在窗内的样本，将条件概率密度建模为在 $[a, b]$ 上归一化的截断高斯分布，通过无分箱最大似然估计还原完整高斯分布的均值 $\mu$ 与标准差 $\sigma$，并同时以窗口内样本的 $16\%$ 与 $84\%$ 分位数间距之半给出非参数核心半宽 $\sigma_{68}$：

$$m = \operatorname{median}(X), \qquad \text{MAD} = \operatorname{median}\bigl(|X - m|\bigr), \qquad [a_1, b_1] = [m - 8\,\text{MAD},\, m + 8\,\text{MAD}] \tag{2}$$

$$p(x \mid \mu, \sigma; a, b) = \frac{1}{\sqrt{2\pi}\,\sigma\,P_{\text{in}}(\mu, \sigma; a, b)}\exp\!\left(-\frac{(x - \mu)^2}{2\sigma^2}\right), \qquad x \in [a, b] \tag{3}$$

$$P_{\text{in}}(\mu, \sigma; a, b) = \frac{1}{2}\left[\operatorname{erf}\!\left(\frac{b - \mu}{\sqrt{2}\,\sigma}\right) - \operatorname{erf}\!\left(\frac{a - \mu}{\sqrt{2}\,\sigma}\right)\right] \tag{4}$$

$$\mathcal{L}(\tilde{\mu}, \ln\tilde{\sigma}) = \frac{1}{2}\sum_{i=1}^{n}\left(\frac{\tilde{x}_i - \tilde{\mu}}{\tilde{\sigma}}\right)^2 + n\bigl(\ln\tilde{\sigma} + \ln P_{\text{in}}(\tilde{\mu}, \tilde{\sigma}; \tilde{a}, \tilde{b})\bigr) \tag{5}$$

$$\sigma_{\mu} = s\sqrt{\bigl(H^{-1}\bigr)_{00}}, \qquad \sigma_{\sigma} = \sigma\sqrt{\bigl(H^{-1}\bigr)_{11}} \tag{6}$$

$$\sigma_{68} = \frac{q_{0.84}(X_{\text{in}}) - q_{0.16}(X_{\text{in}})}{2} \tag{7}$$

其中：

- $X$：输入的全体一维观测样本序列，与输入量同单位（在 [../stages/analysis.md](../stages/analysis.md) 中为时间差 $t_{\text{reco}} - t_{\text{truth}}$，单位 $\text{s}$）；
- $m, \text{MAD}$：全体样本 $X$ 的中位数与中位绝对偏差，与输入量同单位；$[a_1, b_1]$ 为首轮默认窗口边界；
- $a, b$：当前拟合窗口的下界 `low` 与上界 `high`，与输入量同单位；
- $X_{\text{in}} = \{x_1, \dots, x_n\}$：落在闭区间 $[a, b]$ 内的窗口子样本，$n$ 为窗口内样本数（无量纲）；
- $s$：窗口内子样本 $X_{\text{in}}$ 的总体标准差 `np.std(values)`（`ddof=0`），与输入量同单位；$\tilde{x}_i = x_i / s$、$\tilde{a} = a / s$、$\tilde{b} = b / s$ 为按 $s$ 缩放的无量纲量；
- $\mu, \sigma$：截断前完整高斯分布的均值与标准差（核心宽度），与输入量同单位；$\tilde{\mu} = \mu / s$、$\tilde{\sigma} = \sigma / s = \exp(\ln\tilde{\sigma})$ 为缩放后的无量纲拟合参数；
- $P_{\text{in}}$：完整高斯分布在窗口 $[a, b]$ 内的累积概率（无量纲，代码中记为 `inside`），$\operatorname{erf}$ 为误差函数；
- $\mathcal{L}(\tilde{\mu}, \ln\tilde{\sigma})$：略去与参数无关常数项的无分箱负对数似然函数（无量纲）；
- $H$：$\mathcal{L}$ 在极小值点处关于 $(\tilde{\mu}, \ln\tilde{\sigma})$ 的 $2\times 2$ 海森矩阵（曲率矩阵，无量纲）；$\sigma_{\mu}$ 与 $\sigma_{\sigma}$ 分别为由逆海森矩阵和指数误差传递还原的均值标准误 `mean_error` 与核心宽度标准误 `sigma_error`，与输入量同单位；
- $q_{0.16}(X_{\text{in}}), q_{0.84}(X_{\text{in}})$：窗口内子样本 $X_{\text{in}}$ 的 $16\%$ 与 $84\%$ 分位数，与输入量同单位；$\sigma_{68}$ 为分位数半宽，与输入量同单位（理想未截断高斯分布下等于 $\sigma$）。

单轮截断高斯最大似然拟合由 `resolution.py` 中的 `truncated_gaussian(values, low, high)` 调用 `scipy.optimize.minimize` 的 `"L-BFGS-B"` 算法求解；多轮缩窗迭代由 `core_width(values, window=None)` 执行，缺省 `window=None` 时取式 (2) 为初窗，每轮拟合后将窗口收缩为 $[\mu - 2\sigma,\, \mu + 2\sigma]$，默认最多迭代 `ROUNDS = 6` 轮。双道 `dut-ref` 的 S+B 沿用式 (2) 的初窗，`coincidence_width` 将迭代上限设为有效时间差的个数。双侧截断正态分布的最大似然参数估计见文献 [3]，无分箱似然拟合与曲率协方差估计见文献 [4]，有界限内存拟牛顿算法 L-BFGS-B 见文献 [5]。

### 直线径迹与残差

几块器件沿束流排成望远镜时（见 [束流望远镜](../bench/telescope.md)），各槽位的团簇位置（[事件重建](reconstruction.md) 的 `cluster_x`、`cluster_y`）按槽位的摆放换到全局坐标（[能量沉积与电离](deposit.md#沿束流的一列) 的式 (17)–(18)，取器件坐标 $z = l_z/2$ 的中面）：

$$\begin{pmatrix} X \\ Y \\ Z' \end{pmatrix} = \mathbf{P} + M \begin{pmatrix} \bar{x}_c - l_x/2 \\ \bar{y}_c - l_y/2 \\ l_z/2 \end{pmatrix}, \qquad Z = P_z + M_{zz}\,\frac{l_z}{2} \tag{12}$$

对每个槽位都恰有一个团簇的事例，用参考层集合 $\mathcal{R}$ 的 $(Z_j, X_j)$ 与 $(Z_j, Y_j)$ 各做一次不加权的最小二乘直线拟合，再求各槽位的残差和参考径迹的卡方：

$$k_x = \frac{\sum_{j \in \mathcal{R}}(Z_j - \bar{Z})(X_j - \bar{X})}{\sum_{j \in \mathcal{R}}(Z_j - \bar{Z})^2}, \qquad b_x = \bar{X} - k_x \bar{Z} \tag{13}$$

$$r_{x,s} = k_x Z_s + b_x - X_s, \qquad r_{y,s} = k_y Z_s + b_y - Y_s, \qquad \chi^2 = \sum_{j \in \mathcal{R}}\left(\frac{r_{x,j}^2}{q_{x,j}^2/12} + \frac{r_{y,j}^2}{q_{y,j}^2/12}\right) \tag{14}$$

其中：

- $(\bar{x}_c, \bar{y}_c)$：团簇在槽位器件坐标中的位置，$\mu\text{m}$；
- $\mathbf{P}$：槽位器件前表面中心的世界坐标，$M$：槽位的转动，均见 [能量沉积与电离](deposit.md#沿束流的一列) 的式 (17)–(18)；$M_{zz}$：$M$ 第三行第三列的元素；不倾斜的槽位 $M$ 只含 `rotation_z` 的转角 $\phi$ 与 `facing` 的翻转，$Z' = Z$，式 (12) 即 $X = P_x + \cos\phi\, s(\bar{x}_c - l_x/2) - \sin\phi\,(\bar{y}_c - l_y/2)$、$Y = P_y + \sin\phi\, s(\bar{x}_c - l_x/2) + \cos\phi\,(\bar{y}_c - l_y/2)$、$Z = P_z + s\, l_z/2$，$s$ 在 `facing` 为 `"upstream"` 时取 $+1$、为 `"downstream"` 时取 $-1$；
- $Z'$：团簇所在中面点的世界 $z$，倾斜的槽位上随团簇位置变；$Z$：槽位中面中心的世界 $z$；$l_x, l_y, l_z$：该槽位器件的尺寸，$\mu\text{m}$；
- $(X, Y, Z')$：团簇的全局坐标，$\mu\text{m}$；$\bar{X}, \bar{Z}$：参考层上 $X_j$、$Z_j$ 的算术平均；$k_y$、$b_y$ 把式 (13) 的 $X$ 换成 $Y$；
- $k_x, k_y$：径迹斜率，无量纲；$b_x, b_y$：径迹截距，$\mu\text{m}$；
- $r_{x,s}, r_{y,s}$：槽位 $s$（参考层或被测器件）上径迹位置减团簇位置的残差，$\mu\text{m}$；
- $q_{x,j}, q_{y,j}$：参考层 $j$ 的像素间距在全局 $x$、$y$ 方向的取值，$\mu\text{m}$：$\phi$ 为 $0$ 或 $180$ 时是 $(p_x, p_y)$，为 $90$ 或 $270$ 时是 $(p_y, p_x)$；
- $\chi^2$：参考层残差按像素均匀分布方差归一化的和，无量纲。

被测器件倾斜（`rotation_x` 或 `rotation_y` 不为 `0`）时，残差不在 $Z$ 处取，而在径迹与它的中面相交处取：记团簇点 $\mathbf{H} = (X, Y, Z')$，中面法向 $\mathbf{n}$ 为 $M$ 的第三列，径迹 $\mathbf{T}(\lambda) = (b_x, b_y, 0) + \lambda (k_x, k_y, 1)$，

$$\lambda^* = \frac{(\mathbf{H} - \mathbf{T}(0)) \cdot \mathbf{n}}{(k_x, k_y, 1) \cdot \mathbf{n}}, \qquad \begin{pmatrix} r_{x,s} \\ r_{y,s} \\ \cdot \end{pmatrix} = M_0\, M^{\mathsf{T}} \bigl(\mathbf{T}(\lambda^*) - \mathbf{H}\bigr) \tag{14a}$$

其中 $M_0$ 是同一槽位去掉倾角后的转动（只含 `rotation_z` 与 `facing`）。$\mathbf{T}(\lambda^*) - \mathbf{H}$ 落在中面内，$M_0 M^{\mathsf{T}}$ 把它转回不倾斜时的方向，所以 $r_{x,s}$、$r_{y,s}$ 仍沿槽位不倾斜时的全局 $x$、$y$，倾角为 $0$ 时式 (14a) 与式 (14) 相同。参考层不能倾斜：径迹只按参考层的 $Z$ 拟合。

被测器件 $x$、$y$ 方向残差分布的宽度用上一节的截断高斯拟合求，得到残差标准差 $\sigma_{\text{Tol}}$。由 `tracking.py` 实现。束流望远镜的径迹拟合与残差见文献 [9]。

### 像素团簇的残差、响应与分享

逐像素读出的单个器件不拟合径迹，直接拿团簇位置与入射真值比较。像素 $(i_x, i_y)$ 的电极序号为 $k = i_x n_y + i_y$，阵列左下角在 `pixel_origin(device)`，像素距为 $p_x$、$p_y$。真值 $(x_{\text{truth}}, y_{\text{truth}})$ 所在的像素为 $i_x = \lfloor (x_{\text{truth}} - x_0) / p_x \rfloor$、$i_y = \lfloor (y_{\text{truth}} - y_0) / p_y \rfloor$，落在阵列之外或无真值的事例不归入任何像素。

被测事例是事件表选中（`selected`）且恰有一个团簇的事例，与定时、幅度所用的选中事例同出一个集合。残差为 $\Delta x = x_{\text{cluster}} - x_{\text{truth}}$、$\Delta y = y_{\text{cluster}} - y_{\text{truth}}$，宽度用「分布核心宽度与截断高斯拟合」一节的方法求。一个团簇的幅度取其各像素幅度之和 $\sum_{k \in \text{cluster}} A_k$；分享比例是没落在种子像素上的那部分幅度，$f = 1 - A_{\text{seed}} / \sum_{k \in \text{cluster}} A_k$，单像素团簇为 $0$。逐像素的响应与分享是真值落在该像素内的被测事例的平均值。由 `pixel_position.py` 实现。

### 漂移路上的损失按深度的分布

逐步漂移记录（[载流子漂移与感应电流](current.md#drift_stepsh5-文件格式)的 `drift_steps.h5`）给出每个团簇出发时的载流子数 $N_0$ 和每一步结束时的存活数 $N_m$。第 $m$ 步损失 $\Delta_m = |N_{m-1}| - |N_m|$，记在这一步两端点 $z$ 的平均处；这个深度是估计的位置，损失实际发生在这一步路径上的某处。按深度分箱后，一个组的损失数是它各步 $\Delta_m$ 之和，等于出发数减停止时的存活数。损失的种类由记录的属性 `loss` 给出，俘获与寿命衰减都开时 $\Delta_m$ 是两者之和，记录里不分开。由 `drift_losses.py` 实现。

### 波形统计量与位置校准

面向作业级事件表 `EventTable`（`reconstruction.h5`）联立 `current.h5`、`deposit.h5` 与 `Detector` 读出条几何提取的多事例特征（同时兼容链外单事例类 `InputWaveform.data`，见 [reconstruction.md](reconstruction.md)），`core/analysis` 对分箱直方图分别采用高斯分布拟合定时残差与条形一维空间重心残差、采用朗道分布拟合收集电荷、脉冲主瓣积分面积、读出幅度与过阈持续时间，并由读出条中心物理坐标建立真实入射位置与重建重心的单元内偏移量二维 $\eta$ 位置校准与 Turchetta 无参数 CDF 反演修正：

$$f_{\text{gaus}}(x) = C \exp\!\left(-\frac{(x - \mu)^2}{2\sigma^2}\right) \tag{8}$$

$$\sigma_{\text{ps}} = 10^{12}\,\sigma, \qquad \sigma_{\sigma,\text{ps}} = 10^{12}\,\sigma_{\sigma} \tag{9}$$

$$f_{\text{landau}}(x) = C\,\phi_{\text{Landau}}\!\left(\frac{x - x_0}{\xi}\right), \qquad \text{MPV} = x_0 - 0.22278298\,\xi \tag{10}$$

$$x_{\text{ele},k} = \begin{cases} x_0 + (k + 0.5)\,p_x, & \text{独立条} \\ x_0 + \tfrac{1}{2}(m_{\text{first},k} + m_{\text{last},k} + 1)\,p_x, & \text{阻性层条} \end{cases}, \qquad x_0 = \frac{l_x - N_x\,p_x}{2} \tag{11a}$$

$$x_{\text{truth},i} = \frac{\sum_{s} w_{i,s}\,x_{i,s}}{\sum_{s} w_{i,s}}, \qquad u_{\text{truth},i} = \frac{x_{\text{truth},i} - x_{\text{ele},0}}{p_{\text{read},x}}, \qquad \Delta g_i = g_i - u_{\text{truth},i}, \qquad \Delta x_i = p_{\text{read},x}\,\Delta g_i \tag{11b}$$

$$\delta u_{\text{truth},i} = \operatorname{cell\_offset}(u_{\text{truth},i}), \qquad \delta g_i = \operatorname{cell\_offset}(g_i) \tag{11}$$

其中：

- $f_{\text{gaus}}(x), f_{\text{landau}}(x)$：分箱直方图的高斯拟合函数与朗道拟合函数（事例数/箱，无量纲）；
- $C$：直方图拟合幅度常数（ROOT 参数 `0`，无量纲）；
- $\mu, \sigma$：分箱高斯拟合均值（ROOT 参数 `1`）与标准差（ROOT 参数 `2`），单位与被拟合量一致（分析环节拟合时间差 $t_{\text{reco}} - t_{\text{truth}}$ 或链外拟合 `ToA`、`CFD<percent>` 时为 $\text{s}$；拟合条形重心残差 $\Delta g_i$ 时为读出条间距倍数，无量纲）；
- $\sigma_{\text{ps}}, \sigma_{\sigma,\text{ps}}$：`time_resolution_fit` 中将定时标准差 $\sigma$ 及其拟合误差 $\sigma_\sigma$ 由 $\text{s}$ 乘以 $10^{12}$ 换算至图注显示的数值，$\text{ps}$；
- $x_0, \xi$：朗道分布的位置参数（ROOT 参数 `1`，`location`）与尺度宽度参数（ROOT 参数 `2`，代码中记为 `sigma` 或 `xi`），与被拟合量同单位；$\text{MPV}$：密度最大处（最可几值），位于 $x_0$ 之下 $0.22278298\,\xi$（模块常数 `LANDAU_PEAK`）；分析环节中收集电荷 `charge` 为 $\text{C}$（图面 $\text{fC}$）、主瓣积分 `area` 为 $\text{V}\cdot\text{s}$（图面 $\text{mV}\cdot\text{ns}$）、幅度 `amplitude` 为 $\text{V}$（图面 $\text{mV}$）、`ToT` 为 $\text{s}$（图面 $\text{ns}$）（链外未传单位时图注标 `a.u.`）；$\phi_{\text{Landau}}$ 为标准朗道核函数（`TMath::Landau`）；
- $l_x, N_x, p_x$：器件 $x$ 方向全宽 `l_x`（$\mu\text{m}$）、条数或阻性层 RC 格数 `x_ele_num`（个）与单格间距 `p_x`（$\mu\text{m}$），给出居中阵列左边界 $x_0$（$\mu\text{m}$）；$m_{\text{first},k}, m_{\text{last},k}$：阻性层器件 `resistive_layer.strips` 中第 $k$ 根读出条覆盖的首末 RC 格 0 基下标（无量纲）；
- $x_{\text{ele},k}, p_{\text{read},x}$：第 $k$ 根读出条（$k = 0, \dots, N_{\text{read}}-1$）在器件坐标系中的中心横坐标（$\mu\text{m}$）与等间距读出条的有效中心间距 $p_{\text{read},x} = x_{\text{ele},1} - x_{\text{ele},0}$（$\mu\text{m}$，独立条即 $p_x$）；
- $x_{i,s}, w_{i,s}, x_{\text{truth},i}$：`deposit.h5` 中第 $i$ 个事例落在该探测器槽位内第 $s$ 个沉积步的中点横坐标 $x_{i,s}$（$\mu\text{m}$）与权重 $w_{i,s}$（沉积步能量 `e`［$\text{MeV}$］；全步 `e == 0` 如激光脉冲时取电离对数 `pairs`），加权平均给出真实入射横坐标 $x_{\text{truth},i}$（$\mu\text{m}$；链外 `InputWaveform` 单调缺省 `origin_x = 0` 时退化为 $u_{\text{truth},i} = x_{\text{orig},i}/p_x$）；
- $u_{\text{truth},i}, g_i$：真实入射位置与重建一维团簇重心在 0 基读出条中心下标轴上的坐标（无量纲；分析环节中幅度加权 $g_i$ 直接读 `EventTable` 的 `cluster_center`，`area` 与 `ToT` 加权 $g_i$ 在同一幅度团簇成员集合 $\mathcal{M}$ 上由 $\sum_{j\in\mathcal{M}} j\,w_j / \sum_{j\in\mathcal{M}} w_j$ 算出；链外由 `get_gravity_center_and_cluster_size` 给出）；
- $\Delta g_i, \Delta x_i$：第 $i$ 个事例的一维重心空间残差，分别以读出条有效间距 $p_{\text{read},x}$ 为单位（无量纲）与以 $\mu\text{m}$ 为单位；
- $\delta u_{\text{truth},i}, \delta g_i$：真实位置与重建重心各自相对最近整数读出条中心的单元内归一化偏移量（无量纲，范围 $[-0.5, 0.5)$；正好在两根读出条正中的 $+0.5$ 由 `cell_offset` 折回 $-0.5$）。

式 (8) 与式 (10) 分别由 `waveform_stats.py` 中的 `fit_data_normal` 与 `fit_data_landau` 调用 `ROOT.TF1` 内置模型 `'gaus'` 与 `'landau'`（配合 `TH1.Fit` 的 `"ROQ+SN"` 选项）拟合；式 (9) 由 `time_resolution_fit` 实现；式 (11a) 与权重重心由 `eta_position.py` 的 `strip_electrode_centers`、`weighted_cluster_centers`、`eta_correct_positions`、`truth_covers_a_cell` 实现，式 (11b) 由 `strip_position.py` 实现，式 (11) 由 `cell_offset` 与 `ita_calibration` 实现。薄层电离能损的朗道分布见文献 [6]，半导体条形探测器电荷共享重心、空间残差与 $\eta$ 位置校准方法见文献 [7, 13]，ROOT 数据分析与拟合框架见文献 [8]。

### 能量分辨率估计量

扫描点上每个事例的收集电荷与读出幅度，其分布宽度与均值之比是能量分辨率的估计量。代码给出两种：一是对全部样本直接取高斯 FWHM 与均值之比；二是先去掉远离分布中心的样本，再对核心样本取同一比值，使少量离群样本不决定结果。

$$R = \frac{2\sqrt{2\ln 2}\,s}{|\bar{x}|} \approx \frac{2.3548\,s}{|\bar{x}|}, \qquad \bar{x} = \frac{1}{n}\sum_{i=1}^{n} x_i, \qquad s = \sqrt{\frac{1}{n}\sum_{i=1}^{n}(x_i - \bar{x})^2} \tag{15}$$

$$m = \operatorname{median}(X), \qquad \sigma_{\text{MAD}} = 1.4826\,\operatorname{median}\bigl(|x_i - m|\bigr), \qquad \mathcal{C} = \bigl\{x_i : |x_i - m| \le 5\,\sigma_{\text{MAD}}\bigr\} \tag{16}$$

$$R_{\text{core}} = R(\mathcal{C}) \tag{17}$$

- $x_i$、$n$：输入的一维样本（收集电荷 $\text{C}$ 或读出幅度 $\text{V}$）及其个数（无量纲）；$X$ 为全体样本；
- $\bar{x}$、$s$：样本均值与总体标准差（`ddof=0`），与样本同单位；$R$ 为全体样本的 FWHM/均值（无量纲，代码中键名 `resolution`）；$2\sqrt{2\ln 2}$ 是高斯分布 FWHM 与标准差之比，对非高斯分布 $R$ 只是等效高斯宽度；
- $m$、$\sigma_{\text{MAD}}$：全体样本的中位数与由中位绝对偏差换算的标准差（键名 `median`、`mad_sigma`），与样本同单位；$1.4826 = 1/\Phi^{-1}(3/4)$（$\Phi$ 为标准正态分布函数），使高斯分布的 $\sigma_{\text{MAD}}$ 等于其标准差；
- $\mathcal{C}$：核心样本集，$R_{\text{core}}$ 为核心样本的 FWHM/均值（键名 `core_resolution`）；核心判据中的系数 $5$ 无出处。

式 (15) 由 `resolution.py` 中的 `fwhm_over_mean(values)` 计算，式 (16)–(17) 由 `mad_core_resolution(values)` 计算。式 (15) 用 $s$ 而不用 $\sigma$ 是因为它不依赖拟合；它与 `core_width` 的截断高斯 $\sigma$（式 (3)–(6)）是两种不同的宽度，不可互换。

### 水等效路径长度

质子从入射动能 $E_{\text{in}}$ 降到出射动能 $E_{\text{out}}$，在液态水中产生同样能量损失所需的路程就是水等效路径长度（WEPL）。水的电子质量阻止本领采用 Bethe 公式，省略壳修正和密度修正 [10, 11]。

$$\frac{S(E)}{\rho_{\text{w}}} = \frac{K(Z/A)}{\beta^2}\left[\frac{1}{2}\ln\frac{2m_ec^2\beta^2\gamma^2 T_{\max}}{I^2} - \beta^2\right],\qquad T_{\max} = \frac{2m_ec^2\beta^2\gamma^2}{1 + 2\gamma m_e/M + (m_e/M)^2} \tag{18}$$

$$\frac{\mathrm{WEPL}}{\mathrm{mm}} = \frac{10}{\rho_{\text{w}}/(\mathrm{g/cm^3})} \int_{E_{\text{out}}/\mathrm{MeV}}^{E_{\text{in}}/\mathrm{MeV}} \frac{\mathrm{d}(E/\mathrm{MeV})}{(S(E)/\rho_{\text{w}})/(\mathrm{MeV\,cm^2/g})} \tag{19}$$

- $E$ 是质子动能，单位为 MeV。$\gamma = 1 + E/(Mc^2)$，$\beta^2 = 1-1/\gamma^2$，质子和电子的静止能量分别为 $Mc^2 = 938.272\ \mathrm{MeV}$ 和 $m_ec^2 = 0.510999\ \mathrm{MeV}$。
- $S/\rho_{\text{w}}$ 是电子质量阻止本领，单位为 $\mathrm{MeV\,cm^2/g}$。$K = 0.307075\ \mathrm{MeV\,cm^2/mol}$，水的 $Z/A = 0.55509\ \mathrm{mol/g}$，平均激发能 $I = 78\ \mathrm{eV}$，$T_{\max}$ 是单次碰撞可传给电子的最大能量，单位为 MeV。
- 水密度取 $\rho_{\text{w}} = 1\ \mathrm{g/cm^3}$。阻止本领倒数对能量的积分给出质量厚度（$\mathrm{g/cm^2}$），除以密度得到 cm，再乘以 10 得到 mm。

模型使用 10–250 MeV 的闭区间。下限用于避开低能区显著的壳修正，上限取质子成像的典型入射能量上界。用 NIST PSTAR 液态水表 [12] 的连续慢化近似（CSDA）射程相减，200→10 MeV 和 200→100 MeV 分别得到 258.37 mm 和 182.42 mm，作为模型的量级对照。

### 噪声假 hit

B 的事例率由噪声谱定，不靠大量抽样。槽位 $s$ 的纯噪声窗算一次假 hit，要它被本槽位的触发记下、又被重建选中。按 `digitizer` 写下的各电极数字化前噪声的 $\sigma_e$、相邻两采样的相关系数 $\rho_e$ 与基线均值的标准差 $\sigma_{b,e}$（后两者按窗长 $K$ 取，见 [`core/digitizer`](digitizer.md) 的 `noise_statistics` 与 `baseline_rms`），扣基线后基线段内、段外两档的宽度与相邻相关为 $\sigma_{\text{in}}^2 = \sigma^2 - \sigma_b^2$、$\rho_{\text{in}} = (\rho\sigma^2 - \sigma_b^2)/\sigma_{\text{in}}^2$，$\sigma_{\text{out}}^2 = \sigma^2 + \sigma_b^2$、$\rho_{\text{out}} = (\rho\sigma^2 + \sigma_b^2)/\sigma_{\text{out}}^2$（设计页“三级触发与假 hit”第四节）。宽度 $\sigma$、相关 $\rho$ 的采样序列相邻两点从电平 $v$ 之下到 $v$ 及以上（上穿）的概率为 $q(v) = \Phi(z) - \Phi_2(z, z; \rho) = 2T\bigl(z, \sqrt{(1-\rho)/(1+\rho)}\bigr)$，$z = v/\sigma$（$T$ 为 Owen 函数，D. B. Owen, *Ann. Math. Statist.* **27** (1956) 1075）；$\rho = -1$ 时下一点是前一点的相反数，$q = Q(|z|)$，相关系数超出 $\pm 1$ 不多于舍入的 $10^{-9}$ 时取 $\pm 1$（两个点的基线给 $-1$），超出更多就报错；$\sigma = 0$ 的电极没有上穿。窗有 $N_{\text{base}} = \lfloor T_{\text{pre}}/T_{\text{s}}\,(1+10^{-12})\rfloor$ 个基线点（同 [`core/reconstruction`](reconstruction.md)），段内 $N_{\text{base}}-1$ 步、段外 $K - N_{\text{base}}$ 步，按泊松合成：
- **幅度判决**（重建的 `amplitude_threshold` $a$，按脉冲方向）：电极 $e$ 的净峰值过 $a$ 的概率 $S_e = 1 - [1 - Q(a/\sigma_{\text{in}})]\exp\{-[(N_{\text{base}}-1)\,q_{\text{in}}(a) + (K - N_{\text{base}})\,q_{\text{out}}(a)]\}$，$Q(z) = 1 - \Phi(z)$。白噪声（$|\rho| \le 10^{-9}$）基线后的采样与基线均值 $b$ 独立，段外不用泊松项，取 $S_e = 1 - [1 - Q(a/\sigma_{\text{in}})]\,e^{-(N_{\text{base}}-1)\,q_{\text{in}}(a)}\,\mathrm{E}_b\bigl[\Phi\bigl((a+b)/\sigma\bigr)^{K - N_{\text{base}}}\bigr]$，$b \sim N(0, \sigma_b^2)$，32 点 Gauss–Hermite 求积；有色噪声段外仍用泊松项，它把段外各点共用的 $b$ 先平均掉，基线越短（$\sigma_b/\sigma$ 越大）给出的 $S_e$ 越高（白噪声 $K = 40$、$N_{\text{base}} = 4$、$a = 3\sigma$ 两电极时泊松项给 0.229，上式给 0.199）。各电极独立，合成 $S = 1 - \prod_e (1 - S_e)$；概率都按 $1 - e^{x}$ 用 `expm1` 算，很小时不被舍入成 0。
- **触发判决**按 `trigger.<槽位>.h5` 的 `mode`：作业没有触发节点时，分析只按幅度判决，概率为 $S$。作业记录了 `trigger.<槽位>` 或共享 `trigger` 节点却缺少对应的触发文件时，分析抛出 `FileNotFoundError`。`all` 只记有非纯噪声电极的事例，纯噪声窗概率为 0；`edge` 只看 `source` 电极，在码值换回的电压上判 `slope` 的沿过 `level_V`（$L$），码在 `to_volts` 给出的各码中点上查找：上升沿取码中点不低于 $L$ 的最小码 $c^*$，模拟电平 $u = \texttt{offset\_V} + (c^* - 2^{\texttt{bits}-1})\,\texttt{lsb\_V}$；下降沿取码中点不高于 $L$ 的最大码 $c_*$，$u = \texttt{offset\_V} + (c_* + 1 - 2^{\texttt{bits}-1})\,\texttt{lsb\_V}$，按对称取 $-u$ 作上穿；没有这样的码，或全部码都在 $L$ 的同一侧时永不触发；理想数字化器 $u = L$。`coincidence` 对不在 `require` 里的槽位只用幅度判决（概率为 $S$，忽略该槽位自己的触发电平）；对在 `require` 里的槽位按同一码中点公式求 $u$ 并对全部电极判 `slope`（各电极的 `pulse_edge` 须与 `slope` 一致，否则报错）。$u < 0$（按上穿计，在噪声均值之下）时报错：上穿低于均值的电平不必从它之下出发，下面的联合式会超出触发概率本身。触发沿须与信源电极的 `pulse_edge` 一致，否则报错；`pattern` 报错，其假 hit 尚未计算。
- **联合**（`edge` 与 `coincidence`）：对电极的基线均值 $B = b$ 取条件，段内 $X_n - b$ 的宽度与相关取 $\sigma_{\text{in}}$、$\rho_{\text{in}}$，段外 $X_n$ 取 $\sigma$、$\rho$。被触发的条件是段内上穿 $u - b$、段外上穿 $u$，$m_T(b) = (N_{\text{base}}-1)\,q_{\text{in}}(u - b) + (K - N_{\text{base}})\,q(u)$；又被该电极选中，是段内上穿 $\max(u - b, a)$、段外上穿 $\max(u, a + b)$，记为 $m_{TS}(b)$。`edge` 仅信源电极参与触发，设其余电极的 $S_{\text{其余}}$ 如上，则窗的假 hit 概率 $P = \mathrm{E}_b\{1 - e^{-m_{TS}(b)} + [e^{-m_{TS}(b)} - e^{-m_T(b)}]\,S_{\text{其余}}\}$，$b \sim N(0, \sigma_{b}^2)$，取 32 点 Gauss–Hermite 求积；`coincidence` 对独立各电极按「任一电极触发且任一电极被选中」由同套 32 点求积合成（单电极时与 `edge` 相同）。

没有一个作业在该槽位抽过噪声时，不写 `false_hits.<槽位>`。单槽位噪声自己被选中的率（0 → 1 级，$\text{Hz}$）为 $P/(K\,T_{\text{s}})$，在抽过噪声的作业于该槽位写下的各窗上求平均。在“$s$ 是 B、其余槽位都是 S 且被选中”的事例 $C_s$ 上（1 → 2 级，即真单触发再做一次事例选择），期望的假 hit 数 $E_s = \sum_{i \in C_s} P_i$（$P_i$ 取事例 $i$ 所在作业与它的窗长 $K_i$），与其中 $s$ 也被选中的实际数 $O_s$ 并列。各作业各自定触发电平，`level_V` 以作业下标为键给出各作业的触发电平 $L$（没有触发电平或槽位在 `require` 之外时为 $a$）。`digitizer` 的 `pre_window`、`noise_baseline_rms_V`、`bits`、`lsb_V`、`offset_V`（理想数字化器须为 0、NaN、NaN），触发文件的 `mode`（示波器触发另需 `source`，`all` 为空字符串，`edge` 为不超出电极数的信源通道 `CH<n>`），以及 `edge`/`coincidence` 的 `slope`、`level_V`；缺一项或取值不符就报错。只有过阈值的这部分由真实抽出的波形定时间。单槽位率、$E_s$、$O_s$ 写在 `timing.false_hits.<槽位>`。

全部槽位都未击中、单靠纯噪声开窗并被选中的偶然符合率（`noise_and_noise_hz`）按作业算（取该作业的电平、噪声与窗长），再按各作业的窗数加权平均（对同窗长按频次计数求平均、单作业免除权重乘除往返以消除浮点舍入漂移；当某槽位经另一槽位惰性预筛时，结合预筛槽位已记录的全部事例与 `deposit_hits` 按各应有窗长恢复被跳过事例的权重，使固定量程与固定电平下 `noise_and_noise_hz` 及被预筛槽位的 `B_hz` 与全量运行保持一致，即使双器件窗长不同）；各作业的 `require` 与符合时间窗须一致，否则报错。时间切成宽 $L$ 的读出窗，每窗只读一次，$L$ 取该作业各槽位窗长 $K\,T_{\text{s}}$ 的平均。一个窗里各槽位独立：设 $P^u_s$ 为槽位 $s$ 在本作业里被触发且被选中的平均窗概率，$P^a_s$ 为只按幅度阈值被选中的平均窗概率（$P^u_s \le P^a_s$），$N$ 是触发逻辑式里的槽位集合。对每一个让逻辑式为真的集合 $H \subseteq N$（其中槽位同时满足触发与选中，其余在 $N$ 里的只满足选中），每个这样的窗只计一次（不把同窗里多个最小集合重复相加）：
$$R = \frac{1}{L}\sum_{H} \prod_{s \in H} P^u_s \prod_{s \in N \setminus H} \bigl(P^a_s - P^u_s\bigr)\, g(H) \prod_{s \notin N} P^a_s .$$
没有符合时间窗（按整窗计，或各槽位各自触发）时 $g = 1$。有符合时间窗 $W$ 时，$H$ 里让逻辑式为真的那些槽位的首次过阈时刻（各自在 $L$ 上均匀分布）还须落在宽 $W$ 的区间里：$H$ 含单槽位最小集合时 $g = 1$；只有一个 $n$ 槽位最小集合时 $g = n x^{n-1} - (n-1)\,x^n$，$x = \min(W/L, 1)$，即 $n$ 个均匀随机时刻极差不超过 $x$ 的概率；有多个多槽位最小集合时，$W \ge L$ 下各首次过阈都在 $W$ 内，$g = 1$，$W < L$ 尚未推导，报错。两槽位、`require = "all"`、单槽位率 $r_s \approx P^u_s/L$ 时：无符合窗为 $r_1 r_2 L$；有符合窗为 $r_1 r_2\,(2W - W^2/L)$，$W \ll L$ 时即两个分辨时间为 $W$ 的计数器的偶然符合率 $2W r_1 r_2$（C. Eckart and F. R. Shonka, *Phys. Rev.* **53** (1938) 752；G. F. Knoll, *Radiation Detection and Measurement*, 4th ed., ch. 17），$W \ge L$ 时由读出窗长本身决定，与无符合窗相同。$R$ 写在 `timing.event_rates.coincidence.noise_and_noise_hz`，并计入它的 `B_hz` 与 `noise_share`；四格表只记实际写出的窗，不含这一项。

S 的事例率由源活度定。每个生成的事例代表的率为 $w = n_{\text{nuclides}} \cdot \texttt{activity} / N_{\text{eq}}$（$\text{Hz}$），其中直接发射在 `deposit.h5` 中记录 `generated_fraction`（发射锥半角 $\theta$ 时为 $(1 - \cos\theta)/2$），准直源重放记录 `emission_probability`（按 [`core/deposit`](deposit.md) 式 (24) 将用到的各块出射衰变总数除以对应的完整衰变总数）；当各作业生成数为 $N_i$、归一化因子为 $p_i$（有生成事例的作业必须提供正的归一化因子）时，合并作业的等效衰变数为 $N_{\text{eq}} = \sum_i (N_i / p_i)$（当各作业 $p_i \equiv f$ 相同且 $N_{\text{gen}} = \sum_i N_i$ 时即 $w = n_{\text{nuclides}} \cdot \texttt{activity} \cdot f / N_{\text{gen}}$）。逐级事例率写在 `timing.event_rates`：没有触发时为 $w$ 乘记录的事例数（`recorded_hz`）；单触发时槽位 $s$ 的 S 为 $w$ 乘在 $s$ 被选中且是 S 的事例数，B 为上文单槽位噪声自己被选中的率，各窗 $P/(K\,T_{\text{s}})$ 的平均；双触发时 S 为 $w$ 乘在全部槽位被选中且都是 S 的事例数，B 为 $w$ 乘其中至少一个槽位是 B 的事例数再加上一段全部槽位都未击中的偶然符合率（该项另记为 `noise_and_noise_hz`）。每级的纯噪声占比为 $B/(S+B)$（`noise_share`，两者都为 0 时为 `null`）。源组件没有 `activity` 时 `event_rates` 只有 `error`，配对、宽度与 `false_hits` 照算。局限：$\sigma$ 不含量化噪声。

## 算法

### 内置常数

下表列出 `collection.py`、`resolution.py` 与 `waveform_stats.py` 中的全部内置物理常数与写死的算法数值。它们均为模块常量或函数内字面量，在器件文件或组件文件中没有对应的配置键：

| 常数或写死数值 | 取值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `ELEMENTARY_CHARGE` | `1.602176634e-19` | $\text{C}$ | `collection.py` 中换算初始电离总电荷使用的元电荷 $e$，取自 `core/model/constants.py` 的 `ELEMENTARY_CHARGE_C` |
| `ROUNDS` | `6` | 轮 | `resolution.py` 中 `core_width` 的默认迭代上限，双道 `dut-ref` 的 S+B 除外 |
| `MINIMUM_EVENTS` | `20` | 个 | `resolution.py` 中 `core_width` 要求的最小总样本数与单轮窗口内最小样本数 |
| 初窗半宽倍数 | `8` | 无量纲 | `core_width` 在 `window=None` 时围绕中位数 `median` 展开 `deviation`（$\text{MAD}$）的倍数 |
| 缩窗半宽倍数 | `2` | 无量纲 | `core_width` 每轮拟合后围绕 `mean` 更新下一轮窗口边界 `mean ± 2 * sigma` 的倍数 |
| `sigma` 收敛容差 | `5e-3` | 无量纲 | `core_width` 判定相邻两轮 `sigma` 相对变化已收敛的阈值（$0.5\%$） |
| 窗口收缩容差 | `1e-3` | 无量纲 | `core_width` 在双道 `dut-ref` 的 S+B 以外判定新窗口相对当前窗口宽度不再显著收缩的阈值（$0.1\%$） |
| 分位数区间 | `[0.16, 0.84]` | 无量纲 | `core_width` 计算窗口内样本 `sigma68` 所取的分位数端点 |
| `step` | `1e-4` | 无量纲 | `truncated_gaussian` 计算负对数似然二阶中心差分海森矩阵的无量纲参数步长 |
| `FWHM_OVER_SIGMA` | $2\sqrt{2\ln 2}$ | 无量纲 | `resolution.py`；高斯分布 FWHM 与标准差之比，式 (15) |
| `MAD_TO_SIGMA` | `1.4826` | 无量纲 | `resolution.py`；中位绝对偏差换算为标准差的系数 $1/\Phi^{-1}(3/4)$，式 (16) |
| `CORE_SIGMAS` | `5` | 无量纲 | `resolution.py`；核心判据 $\lvert x - m\rvert \le 5\,\sigma_{\text{MAD}}$ 的倍数，式 (16)；无出处 |
| 恒比定时键前缀 | `"CFD"` | 无 | `waveform_stats.py` 按此前缀在 `data` 里找恒比定时通道，键名 `CFD<percent>` 由 `raser.core.reconstruction.event.cfd_label` 给出 |
| `n2_bin`（常规 / `CFD<percent>`） | `100` / `30` | 箱 | `time_resolution_fit`（常规 `100` 箱；`model` 以 `"CFD"` 开头且样本数 $\ge 20$ 时在 `[2%, 98%]` 排序分位区间分 `30` 箱）、`amplitude_fit`（`100` 箱）与 `gravity_center_error_fit`（`100` 箱）的 `TH1F` 箱数 |
| `n2_bin`（重心分布） | `min(max(10 * N_read, 20), 1000)` | 箱 | `gravity_center_fill` 中一维重心直方图 `TH1F` 按读出条数 $N_{\text{read}}$ 每条细分 `10` 箱（封顶 `[20, 1000]`） |
| 团簇大小分箱 | `[0, max(11, max_size + 2))` | 箱, 个 | `cluster_size_fill` 中整型直方图 `TH1I` 按最大团簇大小动态扩界、每箱宽 `1` |
| 重心残差半窗宽 | `1` | 电极间距倍数 | `gravity_center_error_fit` 围绕中位样本 `mid` 构建拟合区间 `[mid - 1, mid + 1]` 的半宽 |
| 箱宽下限（字面量） | `4` | `float64` 间距 | `bin_edges` 中每箱宽度的下限，间距取范围两端绝对值较大者处的 `np.spacing` 与最小的正规 `float64`（`np.finfo(float).tiny`）中较大的一个；更窄的箱边界不能全部互异 |
| `n_bin`, `edges` | `20`, `np.linspace(-0.5, 0.5, 21)` | 箱, 电极间距倍数 | `ita_calibration` 中二维直方图 `TH2F` 每轴的箱数与两轴共用的 `float64` 箱边界 |
| `LANDAU_PEAK` | `-0.22278298` | 无 | `waveform_stats.py`：ROOT 的朗道密度在位置参数 `0`、宽度 `1` 时最大处的位置（`TMath::Landau`） |
| `LANDAU_PARAMETERS` | `3` | 个 | `waveform_stats.py`：ROOT `'landau'` 的自由参数个数（高度、位置、宽度）；`amplitude_fit` 在非空箱数大于它时才拟合 |

### 电荷收集效率计算与少事例处理

`collection_efficiency(charge, pairs)`（`collection.py`）按以下步骤执行：

1. 将输入转为 `float64` 数组。`charge` 可为 `(events, electrodes)` 的带符号电极净电荷或 `(events,)` 的逐事例带符号总净电荷，单位为库仑。`pairs` 的形状必须为 `(events,)`，其事例数须与 `charge` 一致。形状不符或任一输入含 `NaN` 或无穷值时抛出 `ValueError`。
2. `pairs` 中每个事例的初始电子-空穴对数必须为正。存在零或负值时抛出 `ValueError`，消息列出对应事例下标。
3. 二维 `charge` 沿电极轴求代数和，一维 `charge` 直接提供代数和，两者都按式 (1) 先取绝对值再除以 `pairs * ELEMENTARY_CHARGE`，返回形状为 `(events,)` 的无量纲数组。
4. **扫描点汇总与少事例处理**：在 `collection.py` 的 `efficiency_spread(efficiencies)` 中，当扫描点收集效率样本的事例数 `count = len(efficiencies) < 2` 时，抛出 `TooFewValues: <count> events in the point, a mean and a spread need at least 2`；[../stages/analysis.md](../stages/analysis.md) 入口 `write_point` 捕获该异常后，在 `result.json` 的 `"collection"` 段记录 `{"events": count, "error": str(too_few)}` 并跳过生成 `efficiency.png`。当 `count >= 2` 时，计算无偏样本标准差 `spread = float(np.std(efficiencies, ddof=1))` 与均值标准误 `spread / np.sqrt(count)`。

### 单轮截断高斯拟合与拟合失败处理

`truncated_gaussian(values, low, high)`（`resolution.py`）对已筛入窗口 `[low, high]` 的样本数组 `values` 按以下顺序拟合：

1. 当 `low < high` 不成立时抛出 `ValueError`。窗口内的样本全部相等或其总体标准差 `scale` 为 `0` 时抛出 `NoSpread`。其余样本按 `x = values / scale`、`a = low / scale`、`b = high / scale` 归一化，样本数为 `n = len(x)`。
2. **有界负对数似然最小化**：定义参数向量 `parameters = [mean, ln_sigma]`，其中 $\tilde{\sigma} = \exp(\text{parameters}[1])$。在每次求值时计算标准化残差 `z = (x - mean) / sigma` 与式 (4) 的窗口累积概率 `inside`，按式 (5) 返回 `float(0.5 * np.dot(z, z) + n * (parameters[1] + math.log(inside)))`。对它除以 `n` 的每个值的平均负对数似然调用 `scipy.optimize.minimize`（窗宽远大于样本展宽、样本很多时，初值已是极小，整和在初值处的舍入误差会让 L-BFGS-B 找不到下降步而报失败），初值取 `[float(x.mean()), 0.0]`，算法设为 `method="L-BFGS-B"`，参数边界设为 `bounds=[(a, b), (None, None)]` 以强制均值留在窗口 `[a, b]` 内。
3. **未收敛抛错**：若优化器返回 `not fit.success`，立即抛出 `ArithmeticError: the fit in [<low>, <high>] did not converge: <fit.message>`。
4. **中心差分海森矩阵求逆与量纲还原**：在最优参数 `fit.x` 处取步长 `step = 1e-4`，遍历对称指标 `(i, j) in ((0, 0), (0, 1), (1, 1))`，以 $\mathbf{d}_i = \text{step}\cdot\mathbf{e}_i$、$\mathbf{d}_j = \text{step}\cdot\mathbf{e}_j$ 按四点二阶中心差分公式计算 $2\times 2$ 曲率矩阵 `curvature`：
   $$\text{curvature}[i, j] = \text{curvature}[j, i] = \frac{\mathcal{L}(\hat{\boldsymbol{\theta}} + \mathbf{d}_i + \mathbf{d}_j) - \mathcal{L}(\hat{\boldsymbol{\theta}} + \mathbf{d}_i - \mathbf{d}_j) - \mathcal{L}(\hat{\boldsymbol{\theta}} - \mathbf{d}_i + \mathbf{d}_j) + \mathcal{L}(\hat{\boldsymbol{\theta}} - \mathbf{d}_i - \mathbf{d}_j)}{4 \times (10^{-4})^2}$$
   计算逆矩阵对角线平方根 `mean_error, ln_sigma_error = np.sqrt(np.diag(np.linalg.inv(curvature)))`，令 `mean = fit.x[0]`、`sigma = math.exp(fit.x[1])`，返回还原量纲后的 `(mean * scale, mean_error * scale, sigma * scale, sigma * ln_sigma_error * scale)`。

### 核心宽度多轮缩窗迭代与事例不足处理

被测道减参考道的 S+B 初窗取全部有限时间差的中位数加减 8 倍中位绝对偏差。每轮在全部有效时间差中按窗口重新选取，沿用无分箱截断高斯似然和 20 个事例的下限。峰搜索不读取沉积真值。若背景主导分布，宽度收敛也不能证明拟合的是信号峰。

每轮用本轮均值加减两倍拟合宽度作为下一轮窗口。相邻两轮宽度的相对变化不超过 0.5% 时才报告宽度。程序允许窗口重新居中。如果下一轮窗口超出初窗，或其两个端点与某一轮完全相同，程序停止迭代。遇到上述情况、样本不足、拟合失败或达到迭代上限时，程序保留诊断记录和错误原因，不报告宽度。迭代轮数以输入的有限时间差个数为上限。下述六轮限制和原有初窗、停止规则继续用于其他分布。

`core_width(values, window=None)`（`resolution.py`）按以下步骤迭代提取分布核心宽度：

1. **输入维度与总样本数检查**：将 `values` 转为 `float64` 数组。若 `values.ndim != 1`，抛出 `ValueError: values have shape <values.shape>, expected (events,)`。若总样本数 `len(values) < MINIMUM_EVENTS`（`20`），抛出 `TooFewValues: <len(values)> values, fewer than 20`。
2. **设定并校验初始窗口**：
   - 若 `window is None`，按式 (2) 从中位数和中位绝对偏差计算初始窗口。默认窗口的有限上下界相等时抛出 `NoSpread`，例如过半样本等于中位数时。异常消息仍为 `the window [<low>, <high>] is empty`。
   - 若 `window` 非 `None`，解包 `low, high = window`。
   - 若 `not low < high`（含 `low >= high` 或存在 `NaN`），抛出 `ValueError: the window [<low>, <high>] is empty`。
3. **迭代缩窗拟合（最多 `ROUNDS = 6` 轮）**：初始化 `fit = None`，对 `round_ = 1, ..., 6` 依次执行：
   - **取窗口内样本**：筛出闭区间子集 `inside = values[(values >= low) & (values <= high)]`。
   - **判断窗口内样本数是否足够**：若 `len(inside) < MINIMUM_EVENTS`（`20`）：
     - 若 `fit is None`（首轮窗口内样本数即少于 `20`），抛出 `TooFewValues: <len(inside)> of <len(values)> values are inside [<low>, <high>], fewer than 20`；
     - 若 `fit is not None`（后续轮次缩窗后样本数少于 `20`），立即 `break` 终止循环，返回上一轮已完成的 `fit`。
   - **单轮拟合与统计记录**：令 `previous = fit`，调用 `truncated_gaussian(inside, low, high)` 获取 `mean, mean_error, sigma, sigma_error`，并按式 (7) 计算 `sigma68 = float(np.diff(np.quantile(inside, [0.16, 0.84]))[0] / 2)`，写入本轮结果字典 `fit`（含 `"events"`、`"window"`、`"window_events"`、`"rounds"`、`"mean"`、`"mean_error"`、`"sigma"`、`"sigma_error"`、`"sigma68"`）。
   - **检查三项收敛与终止条件**：
     1. 若 `previous is not None` 且 `abs(sigma - previous["sigma"]) <= 5e-3 * previous["sigma"]`，`break` 停止迭代；
     2. 计算下一轮候选窗口 `new_low = mean - 2 * sigma`、`new_high = mean + 2 * sigma`，若 `new_low < low` 或 `new_high > high`（新窗口任一端超出旧窗口），`break` 停止迭代；
     3. 若 `(high - low) - (new_high - new_low) <= 1e-3 * (high - low)`（窗口宽度缩减量不超过旧宽度的 $0.1\%$），`break` 停止迭代。
   - **更新窗口**：令 `low, high = new_low, new_high`，进入下一轮。
4. 循环结束后返回 `fit`。[统计分析环节](../stages/analysis.md) 在每个时间通道去除 `NaN` 后调用 `core_width`，将 `TooFewValues` 写入 `result.json` 的 `timing.error`，并跳过时间分布图。`NoSpread` 和其他拟合错误会继续向上传递。可用 `events.h5` 中该通道与 `truth` 的差检查重复值。样本仍有展宽时，可以用 `core_width(values, window=(low, high))` 指定更宽的初始窗口。

### 能量分辨率估计量计算与少样本处理

`mad_core_resolution(values)`（`resolution.py`）按以下步骤执行，第 1 步即 `fwhm_over_mean(values)`：

1. **全体样本的 FWHM/均值**：将 `values` 转为 `float64` 数组。`values.ndim != 1` 时抛出 `ValueError: values have shape <values.shape>, expected (events,)`；样本数少于 `2` 时抛出 `TooFewValues: <n> values, a mean and a width need at least 2`（与 `efficiency_spread` 的下限一致，是样本的结果状态）；存在非有限值时抛出 `ValueError: values <indices> are not finite`，不静默剔除；全部为 `0` 时抛出 `NoSpread: <n> values, all of them 0`（如没有一个电子–空穴对进入漂移的点）；其余均值为 `0` 时抛出 `ValueError: the mean of the values is 0, FWHM / mean is not defined`。否则按式 (15) 返回 `events`、`mean`、`sigma`、`resolution`。
2. **核心判据**：取 `median = np.median(values)` 与 `mad_sigma = 1.4826 * np.median(np.abs(values - median))`。`mad_sigma == 0`（过半样本等于中位数）时抛出 `NoSpread: <n> values, more than half of them equal <median>`，不以全体样本代替核心。
3. **核心样本的 FWHM/均值**：取 `np.abs(values - median) <= 5 * mad_sigma` 的样本，对它们再做第 1 步，按式 (17) 得 `core_events`、`core_mean`、`core_sigma`、`core_resolution`；与第 1 步的键以及 `median`、`mad_sigma` 并成一个字典返回。

`collection.py` 的 `energy_resolution(values)` 只捕获 `TooFewValues` 与 `NoSpread`，把它们转为结果中的 `events` 与 `error`；其余 `ValueError` 照常抛出。

### 径迹拟合与被测器件残差宽度（`tracking.py`）

`track_events(hits, placements, roles)` 把一个作业各槽位的重建结果拼成径迹。三个参数都是按槽位名取值的字典，槽位顺序取 `placements` 的顺序；函数只用传入的数据。`hits[槽位]` 是 `SlotHits(event, clusters, cluster_x, cluster_y)`，取自该槽位事件表的同名列。`placements[槽位]` 是 `Placement(front, facing, rotation_z, l_x, l_y, l_z, p_x, p_y, rotation_x, rotation_y)`（`rotation_x`、`rotation_y` 为度，缺省 `0`），`front` 为式 (12) 的 $\mathbf{P}$（`[x, y, z]`，$\mu\text{m}$），由调用方从装置的 `along_beam` 求出。`roles[槽位]` 是 `"reference"` 或 `"dut"`。

1. **输入检查**：三个字典的槽位名不相同时抛 `ValueError`（`the slots of hits, placements and roles differ`）；参考层少于 `2` 个，或参考层的 $Z$ 全相同时抛 `ValueError`（`a track needs reference layers at two or more z`）；`rotation_z` 是布尔值或超出 `0`、`90`、`180`、`270` 的集合，或 `facing` 不是 `"upstream"`、`"downstream"` 时抛 `ValueError`；`rotation_x` 或 `rotation_y` 不是绝对值小于 `90` 的数（`NaN`、布尔值都不算）时抛 `ValueError`（`slot '<槽位>' has rotation_x <值>: expected degrees below 90 in magnitude`，与 [能量沉积与电离](deposit.md) 解析槽位时同一判据）；参考层倾斜时抛 `ValueError`（`reference slot <槽位> is tilted: the track is fitted to untilted layers`）。
2. **事例对齐**：全部槽位事例号的并集升序排列，作为结果的行；某槽位没有记录的事例，该槽位团簇数记 `0`。
3. **选中**：每个槽位都恰有 `1` 个团簇的事例记 `selected = True`。
4. **坐标变换与拟合**：团簇数为 `1` 的槽位按式 (12) 求 $(X, Y, Z')$，否则为 `NaN`。选中的事例按式 (13) 求 $k_x, b_x, k_y, b_y$，按式 (14) 求全部槽位的残差与 $\chi^2$，倾斜的被测器件的残差改按式 (14a)；未选中的事例这些量为 `NaN`。当 $|(k_x,k_y,1)\cdot\mathbf{n}| \le 10^{-12}\|(k_x,k_y,1)\|$ 时，径迹按平行于中面处理，该槽位在这个事例中的两个残差记为 `NaN`，参考层拟合和其他事例照常计算。
5. 返回 `TrackEvents`：`slots`、`roles`、`z`（各槽位中面中心的 $Z$）、`pitch`（`(slots, 2)`，各槽位沿全局 $X$、$Y$ 的像素节距，单位 $\mu\text{m}$）与各列 `event`、`selected`、`x`、`y`、`z`（`(events, slots)`，其中 `columns["z"]` 为团簇的世界 $Z'$）、`kx`、`bx`、`ky`、`by`、`chi2`（`(events,)`）、`residual_x`、`residual_y`（`(events, slots)`）。

`residual_widths(tracks)` 读一个扫描点各作业的 `TrackEvents`。各作业的 `slots`、`roles` 不相同时抛 `ValueError`。对每个角色为 `"dut"` 的槽位，把各作业选中事例的 `residual_x`、`residual_y` 分别合成一列，去掉非有限值后各调用一次 `core_width`，返回 `{槽位: {"x": 结果, "y": 结果}}`，结果是 `core_width` 的返回字典，单位 $\mu\text{m}$，其中 `"sigma"` 就是该方向的 $\sigma_{\text{Tol}}$。`core_width` 抛 `TooFewValues` 时，该方向的结果换成 `{"events": 样本数, "error": 报错文字}`。

某个方向触发 `NoSpread` 时，该方向记录 `events`、`degenerate=True`、`sigma=0.0`、`mean`、`median`、`sigma68`、`std` 和 `error`。其中均值、中位数、16% 至 84% 分位数间距的一半和总体标准差均按该方向的全部有限选中残差计算，单位为 $\mu\text{m}$。另一方向独立计算。

### 水的阻止本领与路径长度积分（`wepl.py`）

`water_stopping_power(energy)` 逐元素计算式 (18)，返回与输入形状相同的 `float64` 数组。`wepl(e_in, e_out)` 按 NumPy 规则广播两组能量，逐对用 `scipy.integrate.quad` 计算式 (19)，对质量厚度积分采用绝对容差 `1e-12 g/cm²` 和相对容差 `1e-10`。结果是广播形状的 `float64` 数组，单位为 mm。标量调用返回零维数组。命令行流程只调用 `wepl`（其内部经 `_water_stopping_power` 积分），`water_stopping_power` 留作库函数，供脚本与测试直接调用。

能量输入接受实数标量或数组形式的数据，按 `float64` 检查。布尔值、复数、字符串、被遮蔽的值、非有限值和区间外的能量都会触发 `ValueError`。能量区间检查在广播前进行，范围错误指出对应参数及其输入下标。形状无法广播时同样抛出 `ValueError`。

在两个端点均有效时，`e_out == e_in` 返回 0。若 `e_in < e_out <= e_in + 1e-9` MeV，函数将出射能量视为等于入射能量，返回 0。更大的反向能差会触发 `ValueError`，错误消息列出广播后的下标。任一元素无效时，整次调用报错。

### 波形统计累积与 ROOT 直方图拟合

`waveform_stats.py` 提供面向作业级事件表（经 [../stages/analysis.md](../stages/analysis.md) 批量传入数组）与面向链外单事例字典 `InputWaveform.data`（经 `WaveformStatistics` 逐条累积）的两套入口，共用同一组 PyROOT 直方图与拟合函数：

1. **按器件布局确定读出电极数与条中心坐标（`strip_electrode_centers` 与 `WaveformStatistics.__init__`）**：
   - 分析环节读取 `Detector.electrodes`（`'pad'`、`'strip'`、`'pixel'`，不再按自由字符串 `det_model` 分支或原地篡改 `my_d.read_ele_num`）：`'pad'`（$N_{\text{read}} = 1$）跳过条形空间重心、团簇大小、空间残差与 $\eta$ 校准；`'pixel'` 在含 `clusters` 列时统计二维团簇大小与团簇求和（缺 `clusters` 列时跳过团簇求和，二维空间分辨走 `pixel_clusters.py` 与 `tracking.py`）；`'strip'` 且读出条数 $N_{\text{read}} > 1$ 时按 `event_table.cluster_members` 求团簇并按式 (11a) 求出各读出条中心横坐标 $x_{\text{ele},k}$（$\mu\text{m}$）与有效间距 $p_{\text{read},x}$（要求读出电极按条坐标升序且等间距）。
   - 实例化 `WaveformStatistics(my_d, threshold, amplitude_threshold)` 时，若 `my_d` 带 `resistive_layer`，直接调用 `core/device/geometry.py` 的 `physical_electrodes(my_d)` 取得实际读出电极数 `self.read_ele_num`（读出条或焊盘个数，而非 RC 格点数）与有效间距 `self.pitch_x`、`self.pitch_y`（$\mu\text{m}$；沿各轴去重排序后的电极中心等距时取相邻间距、仅有单一坐标时取电极跨度、非等距时取 `NaN`）；其余器件优先读取 `my_d.electrodes`（`'pad'`、`'strip'`、`'pixel'`，不原地覆写 `my_d.read_ele_num`），无 `electrodes` 时回退按 `my_d.det_model.lower()`（`'planar'`/`'lgad'`、含 `'strip'`、含 `'pixel'`）设定 `self.pitch_x`、`self.pitch_y`，并初始化 `self.data = {}`（不立即导入 `ROOT`）。模块函数 `electrode_coordinates(device, electrodes=None)` 与方法 `WaveformStatistics.electrode_coordinates(electrodes=None)` 通过 `physical_electrodes(device)` 返回形状为 `(N, 2)` 的 `float64` 数组，给出器件坐标系下各读出电极的中心坐标 `(x, y)`（$\mu\text{m}$，覆盖 `'pad'`、`'strip'`、`'pixel'` 及阻性层 `strips`/`pads`）；给定 `electrodes` 名称序列时按名称对齐输出顺序，数量不符、名称重复或未知名称时抛出 `ValueError`。
2. **输入特征准备（事件表列提取或 `fill_data`）**：
   - 分析环节直接从同扫描点各已完成作业的 `reconstruction.h5`、`current.h5` 与 `deposit.h5` 提取一维数组，不再调用 `InputWaveform` 重扫波形：全部数据先统一滤除 `None` 与非有限值（`NaN`、`Inf`）；分箱高斯拟合函数在有效样本数 `< MINIMUM_EVENTS`（`20`）或展宽为零时直接返回 `{"events": len(data), "error": ...}` 并跳过绘图（朗道拟合不设样本数下限，判据见第 5 步），不再对 `[0, 0]` 强跑 `TH1.Fit`。
   - 链外脚本调用 `fill_data(data)` 时，遍历单事例字典 `data` 的每个键 `key`，将 `data[key]` 追加至 `self.data[key]`。
3. **输出目录（`output_path`）**：
   - 实例的 `output_path` 接受 `str` 或 `Path`，初始值为 `""`（当前工作目录）。分析环节将它设置为本点的图目录。链外脚本在调用各拟合与填充方法前自行设置输出目录。
4. **定时分布分箱高斯拟合（`time_resolution_fit`）**：分析环节对 `ToA`、`CoG` 与各 `CFD<percent>` 的时间差 $t_{\text{reco}} - t_{\text{truth}}$（$\text{s}$）执行：
   - 滤除 `None` 与非有限值后，若有效样本数 `< min_events`（默认 `20`）或零展宽则返回 `{"events": len(data), "error": ...}` 并跳过出图；否则取 `x2_min = min(scaled)`、`x2_max = max(scaled)`，默认 `n2_bin = 100`。
   - 若通道名以 `"CFD"` 开头且 `len(data) >= 20`，在排序列表 `sorted_data` 中取下标 `int(0.02 * (len(sorted_data) - 1))` 与 `int(0.98 * (len(sorted_data) - 1))` 对应的值作为 `x2_min` 与 `x2_max`，并改取 `n2_bin = 30`。
   - 填充 `ROOT.TH1F("", "", n2_bin, bin_edges(x2_min, x2_max, n2_bin))`（`bin_edges` 给出 `n2_bin + 1` 个严格递增的 `float64` 箱边界：从 `x2_min` 等距排到紧邻 `x2_max` 之上的 `float64`，等于 `x2_max` 的值落在最后一箱；`x2_min` 与 `x2_max` 相等时范围取以该值为中心、宽 `1`；范围窄于每箱 `4` 个 `float64` 间距——间距不小于最小正规 `float64`——时下端向下放宽到该宽度；范围非有限或 `x2_max < x2_min` 时抛出 `ValueError: histogram range <x2_min> to <x2_max>: a finite range, the lower bound first`），调用内部 `_fit_data_normal`（保留 `fit_data_normal` 原有返回签名）在 `[x2_min, x2_max]` 上用 `'gaus'`（选项 `"ROQ+SN"`）拟合；若拟合返回状态非 `0`、任一参数非有限或 `sigma <= 0`，返回 `{"events": len(data), "error": ...}` 且不保存图像。拟合的输入与返回值单位均为 $\text{s}$，图注按式 (9) 乘 `1e12` 显示为 $\text{ps}$；返回 `{"events", "mean", "mean_error", "sigma", "sigma_error"}`（$\text{s}$），分析环节对每个通道只调用一次本方法，把拟合出的直方图与曲线收进 `keep` 列表，再由 `draw_time_resolution_fit` 画到至多 `12` 个成功通道的画板，写出 `binned_time_difference.png`、`.pdf`、`.root`（链外直接调用时由本方法出图，写出 `<tag>_<model>.pdf` 与 `.C`）。
5. **收集电荷、脉冲面积、幅度与过阈时间分箱朗道拟合（`amplitude_fit`）**：分析环节依次对记录事例收集电荷 `charge`（来自 `current.h5` 的 $|\sum_j Q_j|$，$\text{C}$，图面换算为 $\text{fC}$）、选中事例主瓣积分面积 `area`（来自 `reconstruction.h5` 团簇成员求和，$\text{V}\cdot\text{s}$，图面 $\text{mV}\cdot\text{ns}$）、读出幅度 `amplitude`（单电极取第 `0` 列、多电极条形按 `event_table.cluster_members` 求和、二维像素按 8 邻域团簇求和，缺 `clusters` 列的像素跳过团簇求和，$\text{V}$，图面 $\text{mV}$）与过阈时间 `ToT`（团簇成员之和，任一成员为 `NaN` 时该事例记 `NaN`，$\text{s}$，图面 $\text{ns}$）执行：滤除无效值后在 `[min(scaled), max(scaled)]` 上按 `bin_edges` 分 `100` 箱填充 `ROOT.TH1F`，调用 `_fit_data_landau`（保留 `fit_data_landau` 原有返回签名，其第 3 项仍为位置参数误差 `GetParError(1)`，峰位误差由 `amplitude_fit` 用协方差矩阵传播）用 `'landau'`（选项 `"ROQ+SN"`）拟合并按式 (10) 计算 $\text{MPV} = x_0 - 0.22278298\,\xi$。函数区分两件事：**可尝试**（`attempted`）：有限值不全相等，且非空箱数大于自由参数个数 `LANDAU_PARAMETERS`（卡方拟合只读非空箱，自由度至少为 `1`）；**优化成功**（`converged`）：拟合状态为 `0`、结果有效、参数均有限且 `xi > 0`。返回字典总含 `events`、`attempted`、`converged`；优化成功时含 `mpv`、`mpv_error`、`location`、`location_error`、`xi`、`xi_error`（SI 单位），原样给出，不按误差大小、协方差质量或峰位是否在数据范围内取舍；否则含 `error`，写明没有尝试或没有成功的原因。`location_error` 与 `xi_error` 取拟合函数的参数误差（ROOT `GetParError`）；`mpv_error` 只用拟合结果的协方差矩阵 $C$ 按式 (10) 传播：$\sigma_{\text{MPV}}^2 = C_{x_0 x_0} + 0.22278298^2\,C_{\xi\xi} - 2 \times 0.22278298\,C_{x_0 \xi}$，三项出自同一个矩阵，矩阵的对角元可以不等于参数误差的平方；拟合没有算出协方差矩阵或算得方差为负时 `mpv_error` 为 `null`，并在 `mpv_error_missing` 写明原因。有限值有展宽时另含 `diagnostics`：`bins_filled`、`bin_width`、`data_min`、`data_max`（SI 单位），拟合执行后加 `status`、`valid`、`covariance_status`（`0` 未计算、`1` 近似、`2` 强制正定、`3` 完整准确）、`chi2`、`ndf` 与 `covariance`（协方差矩阵元 `location_location`、`xi_xi`、`location_xi`，即 $C_{x_0 x_0}$、$C_{\xi\xi}$、$C_{x_0 \xi}$，未计算时为 `null`），供读者自行判断拟合质量。有限值有展宽时都出图：优化成功时画分布、拟合曲线并标明 `MPV = ... ± ... <unit>`（没有 `mpv_error` 时不标误差）与 `ξ = ... ± ... <unit>`（链外未传 `unit` 时标 `a.u.`），否则只画分布并标 `no Landau fit`；分析环节写出 `landau_<量>.png`、`.pdf`、`.root`（`ToT` 的文件名写 `landau_tot`；链外直接调用时写出 `<tag>_<model>.pdf` 与 `.C`）。
6. **团簇重心与团簇大小直方图（`gravity_center_fill`、`cluster_size_fill`）**：
   - `gravity_center_fill` 在分析环节仅对多电极条形信号表（`hits == "signal"`、`device.is_strip` 且读出条数 $\ge 2$）执行，依次取选中事例的幅度重心（`reconstruction.h5` 的 `cluster_center`）、`area` 重心与 `ToT` 重心（经 `eta_position.weighted_cluster_centers` 在同一幅度团簇成员集合 $\mathcal{M}$ 上加权）。非空时按 `bin_edges(min(data), max(data), n2_bin)` 填充 `ROOT.TH1F`，箱数取 `min(max(10 * N_read, 20), 1000)`，返回 `{"events", "mean", "std"}`（空样本返回 `{"events": 0}` 且不出图），分析环节写出 `gravity_center_<权重>.png`、`.pdf`、`.root`（链外写出 `<tag>_<model>.pdf` 与 `.C`）。
   - `cluster_size_fill` 在分析环节对多电极器件（`strip` 读选中事例 `cluster_size`，`pixel` 读 `cluster_pixels`）填入区间 `[0, max(11, max_size + 2))`、每箱宽 `1` 的 `ROOT.TH1I`，分析环节写出 `cluster_size.png`、`.pdf`、`.root`（链外写出 `<tag>_<model>.pdf` 与 `.C`），并返回 `{"events", "mean"}`（`events >= 2` 时附带样本标准差 `"std"`，`ddof=1`；空数据时返回 `{"events": 0}`）。
7. **重心位置残差分箱高斯拟合（`gravity_center_error_fit`）**：分析环节对多电极条形信号表按式 (11a)–(11b) 计算幅度、`area`、`ToT` 三种重心的空间残差 $\Delta g_i = g_i - u_{\text{truth},i}$（读出条有效间距 $p_{\text{read},x}$ 倍数），同时对满足 Turchetta 均匀照射与重建偏移多值条件的样本计算经 `eta_correct_positions` 修正后的残差（将靠近 $+0.5$ 的单元内偏移折回 $-0.5$ 侧并按组内平均秩次重映射，附 `"in_sample": True` 标记）。滤除无效值后取排序中位值 `mid = sorted(data)[int(len(data) / 2)]`，按 `bin_edges(mid - 1, mid + 1, 100)` 分 `100` 箱填充 `ROOT.TH1F`，要求窗内 `[mid - 1, mid + 1]` 有效样本 $\ge 20$ 且分布跨至少两箱；拟合状态非 `0`、参数或误差非有限或 `sigma <= 0` 时返回 `{"events", "error"}` 且不出图；成功时返回以条距为单位的 `mean`、`mean_error`、`sigma`、`sigma_error` 及乘 `pitch_um` 换算为 $\mu\text{m}$ 的 `sigma_um`、`sigma_error_um`、`pitch_um`，写出 `gravity_center_error_<权重>.png`、`.pdf`、`.root` 与 `eta_corrected_error_<权重>.png`、`.pdf`、`.root`（链外写出 `<tag>_<model>.pdf` 与 `.C`）。
8. **$\eta$ 位置校准二维直方图（`ita_calibration`）**：对多电极条形信号表，将幅度、`area`、`ToT` 三种有限重心 $g_i$ 与同事例归一化真值条坐标 $u_{\text{truth},i} = (x_{\text{truth},i} - x_{\text{ele},0}) / p_{\text{read},x}$ 配对（函数关键字参数 `origin_x` 缺省 `0.0` 以兼容链外 `original_x / pitch_x` 调用，分析环节传入首根读出条中心 $x_{\text{ele},0}$ 与 $p_{\text{read},x}$），按式 (11)（`cell_offset`）填入 `20 × 20` 箱的 `ROOT.TH2F("", "", 20, edges, 20, edges)`（`edges = np.linspace(-0.5, 0.5, 21)`，两轴均从 `-0.5` 到 `0.5`），以 `"COLZ"` 绘制并返回 `{"events": len(pairs)}`；分析环节写出 `eta_calibration_<权重>.png`、`.pdf`、`.root`（链外写出 `<tag>_<model>.pdf` 与 `.C`）。

## 软件实现

### 模块与函数分工

- `collection.py`：从 `core/model/constants.py` 导入元电荷 `ELEMENTARY_CHARGE_C` 作为 `ELEMENTARY_CHARGE`，实现逐事例电荷收集效率计算 `collection_efficiency`，以及按 `(current_path, table)` 对核对事例号（多位置链给出各作业未命中该位置的事例 `missed` 时，先去掉它们；表为 `None` 的作业即触发未记录事例的作业，不核对、其电流事例照样计入效率）、经 `read_sparse_charges` 一遍读出净电荷（每事例对各电极有符号净电荷求和，不解码波形）并同时给出收集效率与收集电荷样本的 `event_collection`、效率展宽汇总 `efficiency_spread` 与能量分辨率包装 `energy_resolution`。
- `signals.py`：按 `deposit.h5` 与 `current.h5` 路径序列实现逐事例灵敏层沉积能量 `event_energies(deposit_paths, position=None)`（给出 `position` 时只累加 `detector == position` 的沉积步，该位置无沉积的事例不计）、沉积能量展宽 `energy_spread` 与按重叠比例重分箱的平均感应电流 `mean_current`（经 `read_sparse_currents` 只对存储的电极求和；只有一个时间箱的事例按全电极列求和，与稠密读取逐位一致）。
- `timing.py`：实现同点重建表读取与一致性校验 `load_tables`、`table_setting`、`check_table_settings`，每作业只读一次 `deposit.h5` 的沉积摘要 `summarize_deposits(deposit_path, positions)`（`DepositSummary`：按位置分别给出的各事例沉积能量、各位置 `hit_times`、各位置未命中事例），种子电极定时与最早沉积时刻提取 `event_times`（条目带取该摘要的无参函数，只对有行的表、在核对 CFD 形状之后调用，真值取自其中的 `hit_times(deposits, position)`：该位置能量为正的最早沉积步；多位置时另由 `noise_only(digitizer_path)` 读出各事例的纯噪声窗标记）、各通道核心宽度汇总 `time_widths` 与独立汇总入口 `point_resolution`。
- `plots.py`：封装四张单点分布图的 Matplotlib 绘制函数：`collection_label`、`draw_efficiencies`、`draw_amplitudes`、`draw_differences` 与 `draw_fractions`。
- `across_points.py`：提供 `scan_axis_label`、`scanned_options`、`write_points`（写出 `points.json`、绘制 `trend`、`energy_resolution` 与 `equivalent_noise_charge`）与 `write_signals(points, point_files, folder, position=None)`（接收各点文件路径序列，绘制 `currents` 与 `deposited_energy`；`position` 交给 `event_energies`）。
- `waveform_distributions.py`：面向作业级事件表数组实现单/条/二维像素团簇成员求和（`_pixel_cluster_mask`、`_strip_cluster_mask`、`_cluster_quantities`）、多通道分箱定时高斯拟合画板（`_fit_binned_times`）以及 `write_waveform_distributions`。
- `strip_position.py`：实现多电极条形器件沉积真值横坐标提取（`incident_place`，按轴取 $x$ 或 $y$）以及调用 `eta_position` 与 `WaveformStatistics` 完成多权重重心、空间残差高斯拟合、Turchetta $\eta$ 修正与二维 $\eta$ 校准图的 `write_strip_position`。
- `pixel_position.py`：逐像素读出器件的团簇位置分析。`incident_pixels` 给每个真值点所在的像素 $(i_x, i_y)$（阵列外或非有限值为 `-1`）；`mean_by_pixel` 给每个像素的事例数与某量的平均值（没有事例的像素为 `NaN`）；`shared_fraction` 给团簇的分享比例，种子不在团簇里或团簇幅度之和不为正时报错；`write_pixel_position` 收到各作业的事件表、`deposit.h5` 路径与器件，取被测事例求两轴残差的核心宽度、按入射像素统计响应与分享，并经 `plots.py` 的 `draw_pixel_residuals` 与 `draw_pixel_map` 出图；事件表的电极数不等于 $n_x n_y$ 时报 `ValueError`。
- `drift_losses.py`：逐步漂移记录的损失统计。`losses_by_depth(record, edges)` 给每个组（`electron`、`hole`、`gain_electron`、`gain_hole`）的团簇数、出发数、损失数、箱外损失数与各深度箱的损失数；`merged_losses` 把几个作业的结果相加。
- `efficiency_profile.py`：实现按空间位置分箱的过阈探测效率剖面 `threshold_efficiency_profile`（以穿过该箱的全部重建径迹为分母，保留未过阈与零信号事例）、半高交点/宽度提取 `profile_half_width`（按平台值的指定比例计算交点和宽度，另行报告平台 RMS 弥散）以及线性跨阻带宽滤波峰值计算 `linear_transimpedance_peak`（由调用方显式给出跨阻、模拟带宽、可选示波器带宽与噪声）。
- `resolution.py`：实现单窗口截断高斯拟合 `truncated_gaussian`、多轮缩窗核心宽度估计 `core_width`，以及全体样本与核心样本的 FWHM/均值估计 `fwhm_over_mean`、`mad_core_resolution`。拟合使用 `TooFewValues` 和 `NoSpread` 报告样本不足与零展宽。
- `strip_angle/`：单层条形器件由多条电极波形估计径迹投影斜率 $q = \mathrm{d}x/\mathrm{d}z$ 与入射位置的估计器。`features.py`（需至少三根条的波形）与 `joint_features.py`（支持两根或三根按位置排序的条波形）从波形取特征，两者都要求波形时间轴完整覆盖基线窗与信号窗（否则抛出 `ValueError`），信号窗两端在采样点之间线性插值到窗口边界；`joint_features.py` 对 `current_A` 输入的噪声下限取 `current_noise_floor_A`（默认 `1e-12` A），对 `frontend_mV` 输入取 `noise_floor`；`strip_regression.py` 的 `StripRegressor` 做 `difference-peak`、`difference-waveform`、`ridge`、`mlp` 四种回归；`response.py`、`joint_strip.py` 做模板响应与分裂共形区间，未标定的模型不能保存，联合标定在全部分位数算成后才一次写入模型、失败后可用更多事例重试；`metrics.py` 的 `score` 与 `evaluate` 对真值打分，并在 `rows` 为空（以及 `evaluate` 中 `rows` 与 `fs` 长度不等）时抛出 `ValueError`，参与统计的真值、候选与区间宽度须为维数正确的有限值，否则抛出写明事例号和字段的 `ValueError`；联合区只在 `response.Sublevel` 定义一处：损失不超过上限的点在区内；构造时某个顶点、边或三角形的最小损失只因舍入超出上限（超出不到上限的 $10^{-10}$ 倍加该最小值各平方项之和的 $10^{-28}$ 倍）时，只把这个最小点并入联合区，不加宽度；投影的半宽与偏移由同一个上限算出，`evaluate` 经 `JointStripResponse.covers` 判覆盖：真值的损失不超过同一个上限，且斜率与入射位置落在这个上限给出的两个投影之内，才计为覆盖，所以判为覆盖的真值必在两个投影之内；损失超过上限的真值不计为覆盖，损失增量小于求和舍入、总和仍等于上限但落在投影外的真值也不计；`evaluate` 的 `rejection_reasons` 只数未接受的事例，按 `projected_cell_crossings` 分的每组同样给接受数、拒绝原因、误差与各置信水平的联合覆盖率和区宽。这些估计器由 [`raser telescope joint-strip`](../bench/telescope.md#单层条形测角raser-telescope-joint-strip) 调用，它的 `evaluate` 子命令就用 `metrics.py` 的 `score`（回归）与 `evaluate`（模板）打分，上面这些检查对命令行同样成立。`timing.py` 对每个事例取过阈且幅度最大的电极为中间条 C、它前后两根为 L 与 R（两旁都要有读出，否则不计；表里不足三个电极时每个比例都返回空数组），对事件表的每个恒比比例由 `CFD` 列求 $t_C - t_L$、$t_R - t_C$、$t_R - t_L$［s］与先后类型：`ranks` 给三者的名次（最早为 `0`，相同时刻同名次，`NaN` 为 `-1`），`order_of` 采用严格不等号（`left < centre < right` 为 `LCR`，`right < centre < left` 为 `RCL`，平局或含 `NaN` 均归 `other`）；`summary` 按真值角与比例汇总各类型的占比与各时间差的均值、样本标准差（`ddof=1`），输入为空（无扫描点、无作业或无比例）、同一点不同作业或各扫描点之间的恒比比例集合不一致时抛出 `ValueError`；`draw_order_vs_angle(entries, path)` 与 `draw_dt_vs_angle(entries, path)` 将 `.png` 与 `.pdf` 写入调用者传入的目录 `path`，在空输入或各角度比例集合不一致时抛出 `ValueError`。`opposite_area` 要求调用方先完成脉冲翻正与扣基线，求其最大一个负瓣的面积（取正，［V·s］），拒绝非有限样本或非正/非有限 `dt`（抛出 `ValueError`）；`aligned_samples` 把一个事例的各条脉冲在同一组时刻上线性插值（C 的 CFD 时刻前 $0.3\ \text{ns}$ 到后 $2.5\ \text{ns}$ 取 `32` 点），拒绝非有限 `anchor`、不等长或非严格递增时间轴以及窗口超出波形（抛出 `ValueError`）。这些量都由 analysis 从 CFD 列与数字化波形现算，事件表里没有。还没有环节调用它。
- `tracking.py`：实现望远镜的实验级统计。`track_events` 把各槽位的团簇换到全局坐标、拟合直线径迹并求残差；`residual_widths` 求各被测器件残差的核心宽度；`draw_track`、`draw_residual` 画图。
- `pairs.py`：多位置定时的配对计时与噪声假 hit。`pair_timing` 取在全部位置都被选中的事例，按沉积真值分别计算 S、B 和 S+B 的配对时间差核心宽度（某一套少于 20 个值，或中位绝对偏差为 0 时（例如过半的值相等，其余各不相同），这一套写 `events` 与 `error`，其余各套照算；双道 `dut-ref` 的 S+B 拟合失败时记录 `error` 和 `iterations`，其他有展宽的样本拟合失败时抛出异常），并按上文给出 `false_hits`；支持可选的 `pre_screened` 与 `deposit_hits` 参数：当其他槽位被惰性预筛时，将 `false_hits.<槽位>` 的 `candidates` 与 `expected` 记为 `None` 并按 `deposit_hits` 给出 `candidates_upper_bound` 与 `expected_upper_bound`、`pre_screened_by`、`pre_screened_skipped`，将被预筛槽位在 `event_rates.positions` 中的 `S_hz` 与 `noise_share` 记为 `None` 并加注预筛字段，同时恢复被跳过窗的窗长计权以计算 `noise_and_noise_hz` 与被预筛槽位的 `rate_hz`；`crossing_probability` 给 $q(v)$，`code_level` 给 $u$，`false_hit_probability` 给 $P$，`noise_coincidence_rate` 给单作业的纯噪声偶然符合率 $R$；`event_rate` 给 $w$，源组件没有 `activity` 时为 `None`；`event_rates` 给 `event_rates`。
- `wepl.py` 提供 `water_stopping_power` 和 `wepl`，分别计算水的电子质量阻止本领和质子的水等效路径长度（命令行流程调用 `wepl`，`water_stopping_power` 供脚本与测试直接调用）。
- `eta_position.py`：实现多电极条形器件读出条数 `readout_strip_count`、读出条中心物理坐标 `strip_electrode_centers`、按权重计算的团簇一维重心 `weighted_cluster_centers`（共用 `event_table.cluster_members`）、Turchetta 无参数 $\eta$ 位置修正 `eta_correct_positions` 与周期单元覆盖检验 `truth_covers_a_cell`。
- `waveform_stats.py`：实现基于 PyROOT 的分箱高斯拟合函数 `fit_data_normal`、分箱朗道拟合函数 `fit_data_landau`、直方图箱边界 `bin_edges`、单元内偏移 `cell_offset`、通用读出电极中心坐标查询 `electrode_coordinates`，以及面向事件表数组和单事例字典的统计绘图类 `WaveformStatistics`（延迟导入 PyROOT）。

### 核心数据结构

- `threshold_efficiency_profile`、`profile_half_width` 与 `linear_transimpedance_peak` 返回字典（`efficiency_profile.py`）：`threshold_efficiency_profile(positions_um, amplitudes, threshold, bin_edges_um)` 返回 `bin_edges_um`、`bin_centers_um`（$\mu\text{m}$）、`total_tracks`、`passed_tracks`（个）、`efficiency` 与二项标准误 `uncertainty`（无量纲，空箱为 `NaN`）；`profile_half_width(positions_um, efficiency, *, plateau_window_um=None, plateau_value=None, fraction=0.5)` 返回 `plateau_mean`、`plateau_rms`、`target_efficiency`、`left_um`、`right_um`、`width_um`、`center_um`（$\mu\text{m}$）以及左右插值括号区间 `left_bracket_um`、`right_bracket_um`（横坐标重复、缺失交点、非有限输入或非正平台时抛出 `ValueError`）；`linear_transimpedance_peak(time_s, current_a, *, transimpedance_ohm, bandwidth_hz, scope_bandwidth_hz=None, noise_rms_v=0.0, rng=None)` 对均匀时间网格上的感应电流作一阶单极低通跨阻滤波并叠加可选高斯噪声，返回 `peak_v`（$\text{V}$）、`peak_mv`（$\text{mV}$）、`signed_peak_v`（$\text{V}$）、`t_peak_s`（$\text{s}$）与积分电荷 `charge_c`（$\text{C}$）。
- 分箱范围须覆盖每条径迹，末箱包含右端点。幅度与阈值同单位，幅度严格大于阈值才计入分子。提取宽度时输入须为有限值，空箱会引发 `ValueError`。目标值为 `fraction` 乘以平台窗口内各点的效率均值或给定的 `plateau_value`。前者以窗口中点为平台中心，后者以达到目标的最左、最右采样点的中点为平台中心。`plateau_rms` 只用于报告离散程度，给定平台值时为 `None`。程序按横坐标排序，从距平台中心最近的采样点出发，该点的效率须高于目标。向两侧分别寻找第一对跨过目标的相邻点，线性插值得到交点。采样点恰好达到目标时直接使用该点。宽度为右交点减去左交点，中心为两交点的中点。
- 跨阻计算把每个电流样本（A）视为一个等宽时间箱内的常量，`time_s` 为箱右端时刻（s），初始输出为零。程序在每个箱末计算模拟低通和可选示波器低通串联后的电压，取绝对值最大的样本，同时保留符号。非零噪声要求调用方提供 `numpy.random.Generator`，程序只在末级叠加一次独立高斯噪声。输入时间轴至少包含两个严格递增的等间隔时刻。
- `core_width` 返回字典（`resolution.py`）：单通道分布核心宽度的拟合结果字典，包含输入总样本数 `"events"`（个）、末轮拟合窗口 `"window"`（`(low, high)` 二元浮点元组，与输入 `values` 同单位）、末轮窗口内样本数 `"window_events"`（个）、实际执行的拟合轮数 `"rounds"`（轮）、截断高斯拟合均值 `"mean"` 及标准误 `"mean_error"`（与输入同单位）、截断高斯拟合标准差 `"sigma"` 及标准误 `"sigma_error"`（与输入同单位），以及末轮窗口内样本 $16\%$ 至 $84\%$ 分位数间距之半 `"sigma68"`（与输入同单位）。
- `TooFewValues`（`resolution.py`）：继承自 `ValueError` 的异常类，表示样本总数或首轮窗口内样本数低于统计下限（`core_width` 中为 `< 20` 个，`collection.py` 的 `efficiency_spread` 中为 `< 2` 个），属于样本统计量的结果状态而非拟合算法崩溃。
- `NoSpread`（`resolution.py`）继承自 `ValueError`，表示样本无法提供核心展宽，例如中位绝对偏差为 `0` 或拟合窗口内样本全部相等。显式空窗口会抛出普通 `ValueError`。
- `mad_core_resolution` 返回字典（`resolution.py`）：`"events"`（个）、`"mean"`、`"sigma"`（与样本同单位）、`"resolution"`（无量纲）为全体样本的 `fwhm_over_mean`；`"median"`、`"mad_sigma"`（与样本同单位）；`"core_events"`（个）、`"core_mean"`、`"core_sigma"`（与样本同单位）、`"core_resolution"`（无量纲）为核心样本的 `fwhm_over_mean`。
- `WaveformStatistics` 及批量拟合返回字典（`waveform_stats.py`）：分箱朗道拟合 `amplitude_fit` 返回 `{"events", "attempted", "converged", "diagnostics"}`，优化成功时另有 `{"mpv", "mpv_error", "location", "location_error", "xi", "xi_error"}`（SI 单位；`"mpv_error"` 不可得时为 `None` 并附 `"mpv_error_missing"`），否则另有 `"error"`（没有有限值或零展宽时无 `"diagnostics"`），分箱高斯拟合 `time_resolution_fit` 返回 `{"events", "mean", "mean_error", "sigma", "sigma_error"}`（失败或 `sigma <= 0` 时返回 `{"events", "error"}`），团簇大小 `cluster_size_fill` 返回 `{"events", "mean", "std"}`，条形一维重心 `gravity_center_fill` 返回 `{"events", "mean", "std"}`（空样本返回 `{"events": 0}`），条形重心残差 `gravity_center_error_fit` 返回 `{"events", "mean", "mean_error", "sigma", "sigma_error"}` 并按 `pitch_um` 附 `"sigma_um"`、`"sigma_error_um"`、`"pitch_um"`（$\mu\text{m}$；`eta_corrected` 子项成功时另附 `"in_sample": True`；不满足窗口样本或拟合条件时返回 `{"events", "error"}`），`ita_calibration` 返回 `{"events"}`。`WaveformStatistics` 实例本身同时支持链外脚本经 `fill_data` 累积单事例特征后调用各方法绘图，包含器件对象 `detector`（`Detector`）、读出电极数 `read_ele_num`（阻性层器件取实际读出条/焊盘数而非 RC 格点数）、读出电极有效间距 `pitch_x` 与 `pitch_y`（$\mu\text{m}$；非等距阻性层轴取 `NaN`）、读出电极坐标查询方法 `electrode_coordinates(electrodes=None)`（返回形状 `(N, 2)`、`float64`、单位 $\mu\text{m}$）、阈值 `threshold` 与 `amplitude_threshold`、输出目录 `output_path`，以及按特征名汇集各事例数值的字典 `data`。

## 接口

命令行入口与实验多扫描点汇总流程见 [../stages/analysis.md](../stages/analysis.md)。`collection_efficiency` 与 `core_width` 的输入全部来自函数参数，统计分析环节以缺省 `window=None` 调用 `core_width`，首轮窗口只能在 Python 中直接调用时给定（[../stages/analysis.md](../stages/analysis.md) 所需的重建阈值、恒比比例与边沿方向均从上游 `reconstruction.h5` 的属性中读取）；在 Python 中调用 `WaveformStatistics(my_d, threshold, amplitude_threshold)` 时从 `Detector` 实例读取下表中的器件键，其余拟合轮数、最小事例数、窗口倍数、海森差分步长与直方图分箱参数全部写死在代码里。

### 器件文件读取的键

| 键或派生属性 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | `'pad'`（见 [device.md](device.md)） | 无 | 读出电极布局（`'pad'`、`'strip'` 或 `'pixel'`）；分析环节据此启用多电极团簇大小统计，并在多于 `1` 根条的条形信号表上启用条形一维重心、残差与 $\eta$ 校准 |
| `det_model` | 无（无 `electrodes` 时必选） | 无 | `WaveformStatistics.__init__` 优先读取 `electrodes`；仅在轻量对象未设 `electrodes` 时回退按其小写值（`'planar'`、`'lgad'` 或含 `'strip'`、`'pixel'`）设间距 |
| `l_x`, `l_y` | 无（必选） | $\mu\text{m}$ | 器件横向全宽；`'pad'` 下作为有效间距，`'strip'` 下由 $x_0 = (l_x - N_x p_x)/2$ 定阵列左边界并以 `l_y` 为 `pitch_y` |
| `p_x`, `p_y` | 见 [device.md](device.md) | $\mu\text{m}$ | `'strip'` 或 `'pixel'` 下条/RC 格或像素间距；独立条的有效读出间距 $p_{\text{read},x} = p_x$ |
| `read_ele_num`, `x_ele_num`, `y_ele_num` | 见 [device.md](device.md) | 个 | 独立条读出条数或阻性层 RC 网格数；`WaveformStatistics.__init__` 不原地覆写 `my_d.read_ele_num` |
| `resistive_layer.strips`, `resistive_layer.pads` | 可选 | RC 格下标对 | 带阻性层器件各读出条（`[first, last]`）或焊盘（`[x0, x1, y0, y1]`）覆盖的首末 RC 格，供 `strip_electrode_centers`、`electrode_coordinates` 与 `WaveformStatistics` 经 `physical_electrodes` 计算实际读出电极数、物理中心坐标与有效间距 |

### 输入与输出文件

[../stages/analysis.md](../stages/analysis.md) 调用 `collection_efficiency` 与 `core_width` 时读取同一扫描点上 `deposit`、`current`、`reconstruction` 三个节点里的 HDF5 文件，分别从 `points/<点名>/deposit/`、`points/<点名>/current/`、`points/<点名>/reconstruction/` 查看。单点结果 `events.h5` 与 `result.json` 写在这个点的 `analysis` 节点里，从 `points/<点名>/analysis/` 查看；跨点结果 `points.json` 写在 `<实验文件夹>/analysis/` 下。

#### 上游输入文件的属性与数据集

| 来源文件 | 名称与类别 | 形状与类型 | 单位 | 用途 |
| --- | --- | --- | --- | --- |
| `current.h5`（[current.md](current.md)） | 数据集 `event` | `(events,)`, `int64` | 无 | 与 `reconstruction.h5` 的 `event` 核对事例号集合完全一致 |
| `current.h5`（[current.md](current.md)） | 数据集 `charge` | `(events, len(electrodes))`, `float64` | $\text{C}$ | 作为 `collection_efficiency(charge, pairs)` 的 `charge` 输入，其各电极代数和的绝对值也是逐事例收集电荷，交给 `mad_core_resolution` |
| `current.h5`（[current.md](current.md)） | 数据集 `sensitive_pairs` | `(events,)`, `float64` | 对 | 进入漂移的对数，作为 `collection_efficiency(charge, pairs)` 的 `pairs` 输入；缺这一列或值为 `NaN`、负数时报错 |
| `reconstruction.h5`（[reconstruction.md](reconstruction.md)） | 属性 `electrodes` | 字符串数组 | 无 | 读出电极名称顺序，与 `cluster_seed` 电极下标及二维/三维电极列对应 |
| `reconstruction.h5`（[reconstruction.md](reconstruction.md)） | 属性 `threshold`, `amplitude_threshold`, `fractions`, `edge` | `float64`, `float64`, `float64[]`, 字符串数组 | $\text{V}$, $\text{V}$, 无量纲, 无 | 校验同扫描点各作业重建参数一致，并将两个阈值除以 `1e-3` 换算为 $\text{mV}$ 写入 `result.json` |
| `reconstruction.h5`（[reconstruction.md](reconstruction.md)） | 数据集 `event`, `selected`, `cluster_seed`, `cluster_size`, `cluster_center` | `(events,)`, `int64` / `bool` / `int64` / `int64` / `float64` | 无（后两项为个、电极下标） | 筛选 `selected == True`（像素表为单团簇）的事例，按 `cluster_seed` 取定时种子，并直接读取多电极团簇大小与条形幅度加权一维重心 |
| `reconstruction.h5`（[reconstruction.md](reconstruction.md)） | 数据集 `ToA`, `ToT`, `CoG`, `amplitude`, `area`, `above`, `baseline`, `noise` | `(events, electrodes)`, `float64`（`above` 为 `bool`） | 前三项 $\text{s}$；`amplitude`, `baseline`, `noise` 为 $\text{V}$；`area` 为 $\text{V}\cdot\text{s}$ | 提取种子电极定时量与电压量，并在团簇成员集合 $\mathcal{M}$ 上求和算朗道拟合输入及条形 `area`、`ToT` 加权一维重心 |
| `reconstruction.h5`（[reconstruction.md](reconstruction.md)） | 数据集 `CFD` | `(events, electrodes, fractions)`, `float64` | $\text{s}$ | 提取选中事例在团簇种子电极（旧表取最大幅度电极）上各恒比分数 `part` 对应的 `CFD<percent>` 时刻（键名取自 `cfd_labels`） |
| `deposit.h5`（[deposit.md](deposit.md)） | 数据集 `event`, `count`, `t`, `detector`, `x`, `e`, `pairs` | `(recorded_events,)`, `int64` / `(sum(count),)`, 见右 | `t`: $\text{s}$；`x`: $\mu\text{m}$；`e`: $\text{MeV}$；`pairs`: 对 | 取每个事例在本位置探测器（单位置时为全部探测器）中能量为正的沉积步的最小 `t` 作 `truth`（$\text{s}$），将 `time - truth` 传入 `core_width`；条形器件另按式 (11b) 对该槽位沉积步算能量（或电离对）加权真值横坐标 $x_{\text{truth}}$ |

局限：多电极逐电极分别汇总（例如 cflm 各焊盘的独立汇总）尚未接入通用单点统计；定时分析对每个选中事例只取团簇种子电极。

多槽位的望远镜读同一扫描点各作业 `reconstruction` 节点里每个槽位的 `reconstruction.<槽位>.h5`，取 `event`、`clusters`、`cluster_x`、`cluster_y` 四列交给 `track_events`；种子和各层的击中时刻由 `reconstruction` 给出，这里只读。这时 `events.h5` 每个选中事例一行，数据集为 `job`、`event`、`kx`、`ky`（无量纲）、`bx`、`by`（$\mu\text{m}$）、`chi2`（无量纲），以及每个槽位的 `x.<槽位>`、`y.<槽位>`、`residual_x.<槽位>`、`residual_y.<槽位>`（$\mu\text{m}$）；`result.json` 的 `residual.<槽位>.x`、`residual.<槽位>.y` 是 `residual_widths` 对各被测器件给出的结果。

#### 输出文件 `events.h5`

当扫描点总记录事例数 $\ge 1$ 时，写出 `points/<点名>/analysis/events.h5`。文件无 HDF5 属性，包含以下长度等于选中事例数 `selected` 的一维数据集：

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `job` | `(selected,)`, `int64` | 无 | 事例所属作业在该扫描点作业列表 `jobs` 中的下标（从 `0` 起） |
| `event` | `(selected,)`, `int64` | 无 | 事例在所属作业中的 Geant4 事例编号 |
| `ToA` | `(selected,)`, `float64` | $\text{s}$ | 脉冲越过 `threshold` 的到达时刻（未找到时为 `NaN`） |
| `ToT` | `(selected,)`, `float64` | $\text{s}$ | 脉冲在 `threshold` 以上的持续时间 |
| `amplitude` | `(selected,)`, `float64` | $\text{V}$ | 基线以上的最大脉冲幅度 |
| `baseline` | `(selected,)`, `float64` | $\text{V}$ | 前段内 [$N_{\text{base}}$](../core/reconstruction.md#基线扣除与极性翻转) 个采样点的算术平均值 |
| `noise` | `(selected,)`, `float64` | $\text{V}$ | 前段内 [$N_{\text{base}}$](../core/reconstruction.md#基线扣除与极性翻转) 个采样点的总体标准差 |
| `truth` | `(selected,)`, `float64` | $\text{s}$ | 事例在 `deposit.h5` 中本位置探测器（单位置时为全部探测器）能量为正的最早沉积步的时刻 |
| `CoG` | `(selected,)`, `float64` | $\text{s}$ | 过阈区间内按采样值加权的时间重心 |
| `CFD<percent>` | `(selected,)`, `float64` | $\text{s}$ | 恒比定时时刻，`<percent>` 为 `100 * part` 取六位有效数字（未找到时为 `NaN`） |

#### 输出文件 `result.json` 与 `points.json` 中的统计量

下表中 `result.json` 指 `points/<点名>/analysis/result.json`，`points.json` 指 `<实验文件夹>/analysis/points.json`。

| 文件与键路径 | 类型或形状 | 单位 | 含义 |
| --- | --- | --- | --- |
| `result.json`: `reconstruction.threshold`, `amplitude_threshold` | `float` | $\text{mV}$ | 重建过阈阈值与团簇种子通道的幅度阈值（有记录事例时写入） |
| `result.json`: `reconstruction.fractions`, `edge` | `list[float]`, `list[str]` | 无量纲, 无 | 恒比定时比例列表与各电极脉冲边沿方向（有记录事例时写入） |
| `result.json`: `collection.events` | `int` | 个 | 进入收集效率样本的事例数（没有对进入漂移的事例不计入，见 `collection.left_out`） |
| `result.json`: `collection.left_out` | `int` | 个 | 该扫描点没有对进入漂移、因而没有收集效率而未计入样本的事例数（有这类事例时写入） |
| `result.json`: `collection.mean`, `mean_error`, `spread` | `float` | 无量纲 | 全部把对送进漂移的记录事例 `collection_efficiency` 的均值、均值标准误与样本标准差（`ddof=1`；`events >= 2` 时写入） |
| `result.json`: `collection.error` | `str` | 无 | `events < 2` 时替代 `mean`、`mean_error`、`spread` 写入的 `TooFewValues` 信息 |
| `result.json`: `timing.events`, `selected` | `int` | 个 | 该扫描点的记录事例总数与选中事例数 |
| `result.json`: `timing.polarity` | `float` | 无量纲 | 脉冲边沿极性符号，`"rising"` 为 `1.0`，`"falling"` 为 `-1.0`（有记录事例时写入） |
| `result.json`: `timing.times.<channel>` | `dict` | 见右 | `<channel>` 为 `"ToA"`、`"CoG"` 及各 `"CFD<percent>"`；含 `core_width` 对非 `NaN` 的 `time - truth` 算出的 `"events"`（个）、`"window"`（`[low, high]`，$\text{s}$）、`"window_events"`（个）、`"rounds"`（轮）、`"mean"`、`"mean_error"`、`"sigma"`、`"sigma_error"`、`"sigma68"`（均为 $\text{s}$），以及该通道值为 `NaN` 的选中事例数 `"missing"`（个） |
| `result.json`: `timing.error` | `str` | 无 | 全点 `0` 事例或任一时间通道触发 `TooFewValues` 时替代 `timing.times` 写入的说明 |
| `result.json`: `energy_resolution.charge` | `dict` | 见右 | 总写入；全部记录事例收集电荷的 `mad_core_resolution`：`events`、`mean`、`sigma`、`median`、`mad_sigma`、`core_mean`、`core_sigma`（$\text{C}$）、`core_events`（个）、`resolution`、`core_resolution`（无量纲）；样本不足或无核心时只写 `events` 与 `error` |
| `result.json`: `energy_resolution.amplitude` | `dict` | 见右 | 点上至少有 `1` 个记录事例时写入；选中事例读出幅度的 `mad_core_resolution`，键同 `charge`，带单位的量为 $\text{V}$；样本不足或无核心时只写 `events` 与 `error` |
| `result.json`: `landau.<quantity>` | `dict` | 见右 | `<quantity>` 为 `charge`（$\text{C}$）、`area`（$\text{V}\cdot\text{s}$）、`amplitude`（$\text{V}$）、`ToT`（$\text{s}$），含分箱朗道拟合 `events`（个）、`attempted`、`converged`、`diagnostics`；优化成功时另有 `mpv`、`mpv_error`、`location`、`location_error`、`xi`、`xi_error`（`mpv_error` 不可得时为 `null` 并附 `mpv_error_missing`），否则另有 `error` |
| `result.json`: `clusters`, `spatial_resolution.<weight>` | `dict` | 个 / 条距与 $\mu\text{m}$ | 多电极器件写 `clusters`（选中事例团簇大小的 `events`, `mean`, `std`）；多电极条形信号表写 `spatial_resolution.<weight>`（`amplitude`, `area`, `ToT`），含重心残差分箱高斯拟合 `events`, `mean`, `mean_error`, `sigma`, `sigma_error`（条距倍数）、`sigma_um`, `sigma_error_um`, `pitch_um`（$\mu\text{m}$）与 `eta_corrected`（同格式并附 `"in_sample": True`；不满足条件时写 `events` 与 `error`） |
| `result.json`: `equivalent_noise_charge`、`points.json`: `[i].equivalent_noise_charge` | `dict` | $e$ | 有等效噪声电荷时写入；键为电极名，值为对瞬间注入的等效噪声电荷，注入的电荷不使该输出变化时为 `null`（见[统计分析环节](../stages/analysis.md)） |
| `result.json` 和 `points.json` 第 `i` 行的 `strip_capacitance_pF` | `dict` | pF | 读出电路提供条形行数据时，保留按电极名记录的单条总电容 `total`、一对相邻条之间的电容 `nearest_neighbour` 和单条交流耦合电容 `ac_coupling`。总电容已包含条间电容。后两项缺值时分别为 `null`，详见[统计分析环节](../stages/analysis.md) |
| `points.json`: `[i].energy_resolution` | `dict` | 无量纲 | 总写入；键 `charge`、`amplitude`，各为 `{"resolution", "core_resolution"}`；没有结果的量省略，二者都没有时为 `{}` |
| `points.json`: `[i].landau`, `[i].spatial_resolution` | `dict` | 随物理量 / $\mu\text{m}$ | 设计，未实现；有结果时摘录 `charge` 与 `amplitude` 的 `{"mpv", "xi"}`，条形器件另摘录 `amplitude` 重心残差的 `{"sigma_um", "sigma_error_um"}` |
| `points.json`: `[i].point`, `[i].<scanned_key>` | `str`, 随选项 | 无, 随选项 | 有结果的扫描点多于 `1` 个时写出；点名与在各点间取值变化的扫描选项键值 |
| `points.json`: `[i].events`, `left_out`, `efficiency`, `efficiency_error`, `selected` | `int`, `float \| null` | 个, 无量纲 | 该点收集效率样本的事例数、未计入样本的事例数（没有时为 `0`）、平均电荷收集效率及标准误（无结果时为 `null`）与选中事例数 |
| `points.json`: `[i].<channel>` | `dict` | $\text{s}$ | 该点各时间通道的 `{"sigma68", "sigma", "sigma_error"}`（该点无时间分辨结果时省略） |

### 绘图输出

[`raser analysis --draw`](../stages/analysis.md#从已有结果重新绘图) 直接导出 `timing.windows` 的计数与 `timing.event_rates` 的 Hz 值。单道 S 表示该道有正能量沉积，即使噪声先过阈也归入 S。符合 S 要求两道都有沉积。程序按源活度将 S 计数换算成事例率。单道 B 率来自噪声模型，程序将纯噪声窗口通过触发和重建的概率除以窗长，再对窗口取平均。符合 B 率已经包含双道纯噪声偶然符合率，表中单列这一分量。解析噪声率没有逐事例时间，不能填入时间差谱。若沉积筛选要求两道都有沉积，单道有沉积、另一道由噪声触发的事例无法从这些文件恢复。

定时表使用末轮截断高斯拟合的核心宽度 `sigma` 和由负对数似然曲率计算的拟合标准误差 `sigma_error`，单位从秒换算为 ps。单道宽度只使用该道选中、且有沉积真值和有效定时的 S 事例，时间残差为重建时刻减去该道最早沉积时刻。两道时间差为被测道减参考道。时间差谱按两道的 `truth` 是否都有效区分 S 和 B，黑线表示 S+B 末轮拟合。解析噪声率不参与拟合。

下表列出链外直接调用 `WaveformStatistics` 各方法生成的 ROOT 统计图、`strip_angle/timing.py` 写入调用者传入目录 `path` 的 Matplotlib 定时图，以及 [../stages/analysis.md](../stages/analysis.md) 基于 `collection_efficiency` 与 `core_width` 输出生成的 Matplotlib 统计图；后两类各有 `.png`、`.pdf`，其中 stage 输出的 `trend`、`energy_resolution` 与 `equivalent_noise_charge` 写在 `<实验文件夹>/analysis/` 下，其余 stage 图写在 `points/<点名>/analysis/` 下。计数直方图的图例与图注都画在最高一格（及拟合曲线顶）上方留出的空带里，不压数据：`WaveformStatistics` 的 ROOT 图计数轴高度取最高处的 `HEADROOM = 1.35` 倍，图注自图框左上角起排、图例在右上角；`efficiency`、`amplitude` 与 `time_difference` 的纵轴上限取最高一格的 `1.35` 倍：

| 文件名 | 内容 | 坐标单位 |
| --- | --- | --- |
| `<tag>_ToA.pdf`, `.C`；`<tag>_CFD<percent>.pdf`, `.C` | `WaveformStatistics.time_resolution_fit` 绘制定时量一维直方图（`ToA` `100` 箱；`CFD<percent>` 在样本数 $\ge 20$ 时取 `[2%, 98%]` 分位区间 `30` 箱）与 `'gaus'` 拟合曲线，图注标出 $\sigma \pm \sigma_\sigma$（$\text{ps}$） | 横轴 `<model> [s]`，纵轴 `Events`（个） |
| `<tag>_charge.pdf`, `.C`；`<tag>_amplitude.pdf`, `.C`；`<tag>_ToT.pdf`, `.C` | `WaveformStatistics.amplitude_fit` 绘制 `100` 箱一维直方图；优化成功时加 `'landau'` 拟合曲线，图注标出 `MPV = <值> ± <误差> <unit>` 与 `ξ = <值> ± <误差> <unit>`（链外默认 `a.u.`），否则标 `no Landau fit` | 横轴 `<model> [<unit>]`（默认 `a.u.`，`ToT` 填入值单位为 $\text{s}$），纵轴 `Events`（个） |
| `<tag>_gravity_center_ToT.pdf`, `.C`；`..._amplitude.pdf`, `.C`；`..._charge.pdf`, `.C` | `WaveformStatistics.gravity_center_fill` 在非空数据下按读出条数分 `min(max(10 * N_read, 20), 1000)` 箱绘制一维团簇重心直方图 | 横轴 `<model>`（电极下标，无量纲），纵轴 `Events`（个） |
| `<tag>_cluster_size_ToT.pdf`, `.C`；`..._amplitude.pdf`, `.C`；`..._charge.pdf`, `.C` | `WaveformStatistics.cluster_size_fill` 在 `[0, max(11, max_size + 2))` 区间绘制团簇大小整型直方图 `TH1I` | 横轴 `<model>`（电极数，个），纵轴 `Events`（个） |
| `<tag>_gravity_center_ToT_error.pdf`, `.C`；`..._amplitude_error.pdf`, `.C`；`..._charge_error.pdf`, `.C` | `WaveformStatistics.gravity_center_error_fit` 在非空数据下围绕中位点 `mid ± 1` 绘制 `100` 箱一维位置残差直方图与 `'gaus'` 拟合曲线 | 横轴 `<model>`（电极间距倍数，无量纲），纵轴 `Events`（个） |
| `<tag>_ita_calibration_ToT.pdf`, `.C`；`..._amplitude.pdf`, `.C`；`..._charge.pdf`, `.C` | `WaveformStatistics.ita_calibration` 绘制 `20 × 20` 箱二维 $\eta$ 位置校准图 `TH2F`（`"COLZ"`） | 横轴 `True intra-cell offset [pitch]`（`[-0.5, 0.5]`，电极间距倍数），纵轴 `Reconstructed intra-cell offset [pitch]`（`[-0.5, 0.5]`，电极间距倍数），色标 `Events` |
| `track_<event>` 或 `track_job<job>_<event>` | 绘制前 `analysis.plots` 个选中事例时，每个事例调用一次 `draw_track(tracks, event, path, *, job=None, ref_label="Reference", dut_label="DUT", fit_label="Fit to reference layers", highlight_z_mm=None, title=None)`。左侧绘制 $X$-$Z$，右侧绘制 $Y$-$Z$，参考层用实心点，被测器件用空心点，直线采用式 (13)；每个团簇带一根竖线，长为该槽位沿该方向的一个像素节距（上下各半个节距，即 $\chi^2$ 取作展宽的宽度），各槽位节距相同时图例写 `Pixel pitch <节距> μm`，否则写 `Pixel pitch`；`ref_label`、`dut_label`、`fit_label` 改写图例，`highlight_z_mm=(lo, hi, label)` 在 `z` 轴 [mm] 的 `[lo, hi]` 区间画浅灰半透明竖带并标 `label`，`title` 写总标题。提供作业号 `job` 时，文件名包含作业号，避免同事例号的图互相覆盖。每个点使用该事例团簇的世界 $Z'$。 | 横轴 `z [mm]`，纵轴 `x [μm]`、`y [μm]` |
| `residual_<槽位>` | `draw_residual` 对每块被测器件用有限残差绘制 `64` 箱直方图，左侧为 `residual_x`，右侧为 `residual_y`。拟合成功时采用 `mean ± 8 * sigma` 的范围，绘制末轮窗口阴影和截断高斯曲线，并在图例标出 $\sigma_{\text{Tol}}$。样本不足或退化时按样本最小值和最大值绘制直方图，相等时向两侧各扩展 `max(abs(min) * 0.1, 1.0)` μm。 | 横轴 `Residual x [μm]`、`Residual y [μm]`，纵轴 `Events` |
| `strip_order_vs_angle.png`、`.pdf` | `strip_angle/timing.py` 的 `draw_order_vs_angle(entries, path)` 将图片写入调用者传入的目录 `path`（非 stage 输出）：画 `LCR`、`RCL`、`other` 各一列小图，该类事例占比随真值角的变化，每个比例一条线 | 横轴 `true angle [degree]`，纵轴 `share of events`（`0` 到 `1`） |
| `strip_dt_vs_angle.png`、`.pdf` | `strip_angle/timing.py` 的 `draw_dt_vs_angle(entries, path)` 将图片写入调用者传入的目录 `path`（非 stage 输出）：画 $t_R - t_L$ 的均值（误差棒为标准差）随真值角的变化，每个比例一条线 | 横轴 `true angle [degree]`，纵轴 `t_R - t_L [ns]` |
| `efficiency.png`、`.pdf` | `stages/analysis` 在收集效率样本事例数 $\ge 2$ 时绘制样本内全部事例的电荷收集效率 `60` 箱直方图与均值黑色竖虚线；图例写 `<N> events` 与 `mean <均值>` | 横轴 `Charge collection efficiency`（无量纲），纵轴 `Events` |
| `amplitude.png`、`.pdf` | `stages/analysis` 在选中事例数 $\ge 2$ 时绘制选中事例脉冲幅度直方图与 `amplitude_threshold` 黑色竖虚线：`60` 箱取在幅度与阈值合起来的最小值到最大值上，阈值线与每根柱都在轴内，柱宽恒为该范围的 `1/60`；图例写 `<n> of <N> events` 与 `threshold <阈值> mV` | 横轴 `Amplitude [mV]`，纵轴 `Events` |
| `time_difference.png`、`.pdf` | `stages/analysis` 在时间通道拟合成功时以 `3 × 4` 子图绘制 `ToA`、`CoG` 及前 `10` 个 `CFD*` 通道在 `mean ± 8 * sigma` 内的 `64` 箱时间差直方图、末轮窗口阴影与黑色截断高斯曲线；每幅小标题写通道名，左上角写 `sigma68`、`sigma` 与窗内事例数 | 横轴 `<channel> - truth [ps]`，纵轴 `Events` |
| `resolution_of_fraction.png`、`.pdf` | `stages/analysis` 绘制各 `CFD*` 通道的截断高斯 `sigma`（黑色实心圆，带误差棒）与 `sigma68`（黑色空心方块）随恒比比例变化图 | 横轴 `CFD fraction`（无量纲），纵轴 `Time resolution [ps]` |
| `plots/trend.png`、`.pdf` | `stages/analysis` 在多扫描点且唯一变化扫描项为数值时，绘制收集效率（左）与各 `CFD*` 通道 `sigma`（右）随扫描变量的变化曲线，右幅每个 `CFD*` 通道一条线 | 横轴 `<scanned_key>`，左纵轴 `Charge collection efficiency`（无量纲），右纵轴 `Time resolution [ps]` |
| `plots/energy_resolution.png`、`.pdf` | `stages/analysis` 在与 `trend` 相同的条件下，按扫描变量升序绘制左图收集电荷、右图读出幅度的两条曲线：全体样本 FWHM/均值（黑色圆点实线）与核心样本 FWHM/均值（蓝色方点虚线）；缺该量结果的点在该幅中省略 | 横轴 `<scanned_key>`，纵轴 `Energy resolution of the charge`、`Energy resolution of the amplitude`（无量纲，下限 `0`） |
| `plots/equivalent_noise_charge.png`、`.pdf` | `stages/analysis` 在与 `trend` 相同的条件下，且至少一个点有等效噪声电荷时，按扫描变量升序绘制各电极的等效噪声电荷 | 横轴 `<scanned_key>`，纵轴 `Equivalent noise charge [electrons]`（下限 `0`） |
| `landau_charge`、`landau_area`、`landau_amplitude`、`landau_tot`（`.png`、`.pdf`、`.root`） | `stages/analysis` 在有限值有展宽时调用 `waveform_stats` 绘制 `100` 箱分布；优化成功时加朗道拟合曲线并标明 `MPV` 与朗道尺度宽度 $\xi$ 及各自误差，否则标 `no Landau fit` | 横轴依次为 `Collected charge [fC]`、`Pulse area [mV ns]`、`Amplitude [mV]`、`ToT [ns]`，纵轴 `Events` |
| `binned_time_difference.png`、`.pdf`、`.root` | `stages/analysis` 在至少一个定时通道有效样本 $\ge 20$ 且拟合收敛时调用 `time_resolution_fit` 绘制各定时通道 `time - truth` 的分箱直方图与 `'gaus'` 拟合曲线，标出 $\sigma \pm \sigma_\sigma$（$\text{ps}$） | 横轴 `<channel> - truth [ps]`，纵轴 `Events` |
| `cluster_size`（`.png`、`.pdf`、`.root`）；`gravity_center_<weight>`、`gravity_center_error_<weight>`、`eta_corrected_error_<weight>`、`eta_calibration_<weight>`（`.png`、`.pdf`、`.root`） | `stages/analysis` 对多电极器件绘 `cluster_size` 整型直方图；对多电极条形信号表按 `<weight>`（`amplitude`、`area`、`ToT`，文件名里写 `tot`）绘每条 `10` 子箱一维重心分布、`mid ± 1` 内 `100` 箱修正前/后重心残差高斯拟合及 `20 × 20` 箱二维 $\eta$ 校准图 | 横轴依次为 `Cluster size`（个）、`Cluster centre [strip]`、`Centroid residual [pitch]`、`Centroid residual after eta [pitch]`、`True intra-cell offset [pitch]`（纵轴 `Reconstructed intra-cell offset [pitch]`、色标 `Events`，其余纵轴 `Events`） |
| `pixel_residual`、`pixel_events`、`pixel_response`、`pixel_sharing`（`.png`、`.pdf`） | `write_pixel_position` 对逐像素读出的多像素器件绘制：`pixel_residual` 左右两幅为被测事例 $\Delta x$、$\Delta y$ 的直方图，两幅共用同一横轴范围（两轴残差的并集各留 `5%` 余量）与 `60` 箱，计数轴线性，有核心宽度时画最后一轮拟合窗（灰带）与拟合高斯（黑线）；其余三张每个像素一格、$x$ 与 $y$ 等比例、`viridis` 线性色标，分别为真值落在该像素内的记录事例数、被测事例的平均团簇幅度与平均分享比例，没有事例的像素留白 | 残差 $\mu\text{m}$；坐标 $\mu\text{m}$；幅度 $\text{mV}$ |
| `drift_loss_depth`（`.png`、`.pdf`） | `draw_loss_depth` | 各组每个深度箱里损失的载流子数，纵轴按记录的 `loss` 写明是俘获、寿命衰减还是两者之和 |

## 参考文献

- [1] H. Spieler, *Semiconductor Detector Systems*, Oxford University Press (2005), ISBN 978-0-19-852784-8, doi:10.1093/acprof:oso/9780198527848.001.0001
- [2] E. Tiesinga, P. J. Mohr, D. B. Newell, B. N. Taylor, “CODATA recommended values of the fundamental physical constants: 2018”, Rev. Mod. Phys. 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010
- [3] A. C. Cohen, “Estimating the Mean and Variance of Normal Populations from Singly Truncated and Doubly Truncated Samples”, Ann. Math. Statist. 21 (1950) 557, doi:10.1214/aoms/1177729751
- [4] F. James, *Statistical Methods in Experimental Physics*, 2nd ed., World Scientific (2006), doi:10.1142/6096
- [5] R. H. Byrd, P. Lu, J. Nocedal, C. Zhu, “A Limited Memory Algorithm for Bound Constrained Optimization”, SIAM J. Sci. Comput. 16 (1995) 1190, doi:10.1137/0916069
- [6] L. D. Landau, “On the energy loss of fast particles by ionisation”, in *Collected Papers of L. D. Landau*, Elsevier (1965) 417, doi:10.1016/B978-0-08-010586-4.50061-4
- [7] E. Belau, R. Klanner, G. Lutz, E. Neugebauer, H. J. Seebrunner, A. Wylie, T. Böhringer, L. Hubbeling, P. Weilhammer, J. Kemmer, U. Kötz, M. Riebesell, “Charge collection in silicon strip detectors”, Nucl. Instrum. Methods Phys. Res. 214 (1983) 253, doi:10.1016/0167-5087(83)90591-4
- [8] R. Brun, F. Rademakers, “ROOT — An object oriented data analysis framework”, Nucl. Instrum. Methods Phys. Res. A 389 (1997) 81, doi:10.1016/S0168-9002(97)00048-X
- [9] H. Jansen et al., “Performance of the EUDET-type beam telescopes”, EPJ Tech. Instrum. 3 (2016) 7, doi:10.1140/epjti/s40485-016-0033-2
- [10] ICRU Report 90, *Key Data for Ionizing-Radiation Dosimetry: Measurement Standards and Applications*, J. ICRU 14 (1), doi:10.1093/jicru_ndw043
- [11] S. Navas et al. (Particle Data Group), *Review of Particle Physics*, Phys. Rev. D 110 (2024) 030001, “Passage of particles through matter”, doi:10.1103/PhysRevD.110.030001
- [12] NIST, [PSTAR: Stopping Power and Range Tables for Protons](https://physics.nist.gov/PhysRefData/Star/Text/PSTAR-t.html)，液态水（材料 276）。
- [13] R. Turchetta, “Spatial resolution of silicon microstrip detectors”, Nucl. Instrum. Methods Phys. Res. A 335 (1993) 44, doi:10.1016/0168-9002(93)90255-G
