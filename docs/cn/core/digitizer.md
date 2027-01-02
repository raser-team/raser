# 数字化器（`core/digitizer`）

`src/raser/core/digitizer/` 是[数字化环节（`stages/digitizer`）](../stages/digitizer.md)的底层模块。它接[电子学读出](readout.md)给出的各电极放大后电压波形，按[数字化器组件](../components/digitizer.md)里示波器或数字化板的设置，依次做模拟带宽、采样和量化，得到每个事例的码和每个电极被截的点数。数字化环节把结果写成数字波形文件，交给[触发环节（`stages/trigger`）](../stages/trigger.md)。

## 物理

### 带宽

组件的 `response` 选带宽的响应：

$$|H(f)| = \begin{cases} 1, & f \le B \\ 0, & f > B \end{cases}\quad(\texttt{"brickwall"}),\qquad |H(f)| = 1\quad(\texttt{"none"}) \tag{1}$$

其中：

- $f$：频率，$\text{Hz}$；
- $B$：模拟带宽，$\text{Hz}$，取组件的 `bandwidth_GHz`（乘 $10^9$）；
- $H(f)$：响应（无量纲），零相位。

`"brickwall"` 是理想砖墙，阶跃响应的 $10\%$–$90\%$ 上升时间为 $0.446/B$（$B = 6\ \text{GHz}$ 时 $74\ \text{ps}$），前后各有约 $9\%$ 的振铃。RASER 用砖墙近似 `MXR608A` 的模拟前端。Keysight 数据手册 [1] 第 21 页列出 $50\ \Omega$ 输入下的 $-3\ \text{dB}$ 带宽 $6\ \text{GHz}$ 和典型 $10\%$–$90\%$ 上升时间 $71.7\ \text{ps}$。实际频率响应的形状仍待测定。`"none"` 不限带宽，用于 toy 设备。

### 采样

设备的采样时钟自由运行，和信号没有同步关系，所以每个事例第一个采样点相对信号的相位是随机的；每个采样时刻还带孔径抖动。第 $k$ 个采样时刻为：

$$t_k = t_0 + \varphi + k\,T_s + \delta_k,\qquad \varphi \sim U[0, T_s),\qquad \delta_k \sim \mathcal{N}(0, \sigma_a^2),\qquad k = 0, 1, \dots, K-1,\qquad K = \left\lfloor \frac{n_{\text{bin}}\,\Delta t}{T_s} \right\rfloor \tag{2}$$

其中：

- $t_0$：`readout` 波形里该事例第一个时间箱的左沿 `t0`，$\text{s}$；`readout` 的电压取在各时间箱的中心 $t_0 + (i + \tfrac12)\Delta t$；
- $T_s$：采样间隔，$T_s = 10^{-9}/$`sampling_rate_GSps`，$\text{s}$；
- $\varphi$：该事例、该台设备的时钟相位，$\text{s}$；同一台设备的各通道共用；
- $\delta_k$：第 $k$ 个采样点的孔径抖动，$\text{s}$；$\sigma_a$ 取组件的 `aperture_jitter_ps`（乘 $10^{-12}$），见文献 [2]；
- $n_{\text{bin}}$、$\Delta t$：该事例 `readout` 波形的时间箱数和箱宽（$\text{s}$）；
- $K$：每个电极的采样点数，同一事例各电极相同。

记录窗由上游的波形长度决定。

### 量化

$N$ 位 ADC 把满量程分成 $2^N$ 档。量化前先把电压钳位到轨限 $V_{\pm}=V_{\text{off}}\pm V_{\text{FS}}/2$。

$$\text{LSB} = \frac{V_{\text{FS}}}{2^N} \tag{3}$$

$$V_{\text{clamp}} = \min(\max(V,V_-),V_+), \qquad c = \min\!\left(\max\!\left(\left\lfloor \frac{V_{\text{clamp}} - V_{\text{off}}}{\text{LSB}} \right\rfloor + 2^{N-1},\ 0\right),\ 2^N - 1\right) \tag{4}$$

$$\hat V = \left(c - 2^{N-1} + 0.5\right)\text{LSB} + V_{\text{off}} \tag{5}$$

其中：

- $V_{\text{FS}}$：满量程，$\text{V}$，取该位置所属槽位生效的 `digitizer.<槽位>.full_scale_V`，槽位没写时取共用的 `digitizer.full_scale_V`；它与量程中心同为 `null` 时由波形定（见[量程由波形定](#量程由波形定)）；
- $N$：ADC 位数，取组件的 `bits`，范围为 1 至 15 位；
- $V$：采样时刻的电压，$\text{V}$；
- $V_{\text{off}}$：量程中心，$\text{V}$，取该位置所属槽位生效的 `digitizer.<槽位>.offset_V`，槽位没写时取共用的 `digitizer.offset_V`，与满量程同为数或同为 `null`；
- $c$：码，取值 $0, 1, \dots, 2^N - 1$；
- $\hat V$：由码换回的电压，$\text{V}$，取该档的中点。

下轨限对应码 $0$，上轨限对应码 $2^N-1$。被截点数统计 $V<V_-$ 或 $V\ge V_+$ 的点。ADC 要求有限的量程中心、有限且分居中心两侧的轨限，以及正且有限的 $\text{LSB}$。输入电压必须为有限值。量化码在转换为 `int16` 前限制在 $[0, 2^N-1]$。未被截的点上，量化误差 $V - \hat V$ 的均方根为 $\text{LSB}/\sqrt{12}$（文献 [3]）。

### 理想示波器

组件写 `"ideal": true` 时，式 (1)–(5) 换成一步透传：不限带宽、无抖动、无时钟相位、不裁剪、不量化。`digitizer.sampling_rate_GSps` 为 `null` 时，`readout` 的时间箱原样复制成 `float64` 电压，全动态范围都不经过量程和码；给正数采样率时，在 $t_k = t_0 + (k + \tfrac12)T_s$ 处做带限插值，不限带宽、无抖动、无随机相位；$T_s$ 等于 `readout` 步长时这些时刻正是时间箱中心，插值不引入振铃。每个电极的第一个采样点在 $t_0 + \tfrac12 T_s$，下游减去半个周期就精确还原 `t0`。理想文件没有有限量程、位数和通道数：`lsb_V`、`offset_V` 写 NaN，`bits`、`channels` 写 0，`range_from` 写 `"ideal"`，文件存 `voltage`（`float64`）而不建 `code`。理想数字化器要求每个槽位最终生效的满量程和量程中心都为空（槽位键逐键覆盖共用的 `digitizer.full_scale_V`、`digitizer.offset_V`），否则报错并写出给了数的键。调用自动量程接口或使用 5σ 自动触发时报错。可以使用 `trigger.mode = "all"`，或为边沿触发明确设置 `trigger.level_V`。

### 量程由波形定

槽位生效的满量程和量程中心都为 `null` 时（两个键各自按槽位键优先、缺省取共用键的规则取值，显式写 `null` 的槽位键也算写了），`job.py` 的 `range_from_readout_files` 按传入的一个或多个读出文件定一次量程：先把各文件中每个事例的全部电极（含已存波形按式 (2) 采样以及未存电极与 `others_per_file` 逐文件对应补窗的纯噪声道按式 (6) 抽取，种子与主循环一致）采样一遍，取每个事例全部电极上的最大值 $M_i$ 和最小值 $m_i$；若传入作业本地的自动解链临时文件映射 `spool`，同时流式写入供写出阶段单次复用。同一作业的多个位置共用量程时（`same_job=True`），先按事例号合并各位置的极值，每个事例只计一次。其他情况下，单个作业调用 `write_digitized` 时，程序直接使用已读入的波形、合并了 `others` 供窗的事例和噪声谱计算量程，并用本地临时文件保存采样值，无需再次读取输入文件；点级调用由 `stages/digitizer.py` 的 `digitized_point` 自动为每个作业收集各自的其他位置供窗，传给低层函数 `resolve_point_range(..., others_per_file=...)`（低层函数本身只计算量程，按调用方显式传入的逐文件 `others_per_file` 调用 `range_from_readout_files`，不从单个 `kwargs` 推断其他作业的供窗，也不复用临时文件而在写出阶段按同种子重采），再把唯一的 `resolved_range` 原样写进每个作业，使各作业共用同一组 `lsb_V`、`offset_V`。量程直接取全部采样极值：

$$\text{upper} = \max_i M_i,\qquad \text{lower} = \min_i m_i$$

$$S = (\text{upper} - \text{lower})\,\frac{2^N}{2^N - 1},\qquad V_{\text{FS}} = \operatorname{ceil\_step}(S),\qquad h = V_{\text{FS}}/20$$

$$V_{\text{off}} = h\,\operatorname{round}\left(\frac{\text{upper} + \text{lower}}{2h}\right)$$

先按最小跨度 $S$ 和极值中点检查浮点精度，确保两端能分别放进码 0 和最高码且不削顶。随后将 $S$ 向上取到 $(1,2,2.5,4,5,8)\times 10^k$ V 中最近的一档，量程中心按步长 $h$ 四舍五入，恰好半步时远离零。例如满量程 0.5 V 时中心步长为 0.025 V。两个极值必须都在 $[V_{\text{off}} - V_{\text{FS}}/2,V_{\text{off}} + V_{\text{FS}}/2)$ 内，且截断前的量化码均在 $[0,2^N-1]$ 内。若中心舍入后不满足这两个条件，满量程升到下一档，重新计算中心并检查。因此所有样本均无削顶，`range_beyond` 为 `0`。

波形全平（`upper` 等于 `lower`）、跨度窄到浮点数无法把 `upper`、`lower` 分别放进最高码和码 0、`maxima` 或 `minima` 含非有限值、某个最小值大于其最大值、位数不合法、以及事例的采样点少于 2 个，都报错。所传入的读出文件没有任何可采样事例时量程留空，`lsb_V` 和 `offset_V` 写 NaN、`range_from` 写 `"none"`，文件照常写出；临时文件在对应位置消费完、切换共量程键、当前作业定量程/打印/写出过程异常退出或进程正常退出时关闭释放（若上组共量程仅部分位置执行、残留未消费临时文件，随后调用在进入定量程前因参数或文件校验失败提前抛错，不会主动清空上一组残留缓存）。

某电极的采样电压超出量程轨（该电极的 `clipped` 大于 0）时，其码中出现码 0 记为下轨削顶，出现最高码记为上轨削顶；脉冲方向有削顶（下降沿看下轨，上升沿看上轨）即为“该方向有样点削顶”。统计范围是本作业该槽位数字波形文件里的全部事例：若有样点削顶，无法判断波形是否达到轨外的电平或阈值，触发与重建照常报错（见[触发](trigger.md#算法)、[事件重建环节](../stages/reconstruction.md)）；没有任何样点削顶时，波形没有到达轨外的电平或阈值，记 0 触发或 0 选中。样点只落在端码而没有超出量程（`clipped` 为 0）不算削顶。

### 纯噪声道

`readout` 的噪声是平稳高斯噪声，按单边幅度谱密度 $S_V(f)$ 抽取，和信号线性相加，各输出之间互不相关（见[电子学读出](readout.md#给定谱的频域热噪声与时域合成)）。只有噪声的道经带宽和采样后仍是平稳高斯序列，它的谱是：

$$S_d^2(f) = \sum_{m=-\infty}^{\infty} Q\!\left(|f + m f_s|\right)\,\bigl|H(|f + m f_s|)\bigr|^2,\qquad 0 < f < \frac{f_s}{2} \tag{6}$$

其中：

- $f_s = 1/T_s$：采样率，$\text{Hz}$；
- $Q(f)$：将噪声谱资产的幅度谱密度平方后分段线性插值所得的功率谱密度，$\text{V}^2/\text{Hz}$，资产频段之外取零；
- $S_d(f)$：采样后序列的单边幅度谱密度，$\text{V}/\sqrt{\text{Hz}}$。

纯噪声道只积分正频率通带。每个基带 FFT 频格映射到各混叠分支，与噪声谱资产的频段和滤波器通带求交后分别积分。映射到同一格的分支直接相加功率。所得格功率交给 [电子学读出](readout.md#给定谱的频域热噪声与时域合成)的等价精确平稳高斯噪声合成（`prepare_noise_plan` / `noise_from_bin_power`，与式 (10)–(13) 定义的扩展记录分布完全一致；`prepare_sampled_power` 在同一作业的多个线程间按 `(count, period)` 缓存不可变抽样计划），以 $T_s$ 为步长抽出 $K$ 个采样电压，再按式 (4) 量化。孔径抖动不改变平稳噪声的统计，这里不加。一个事例里 `readout` 没存波形的电极（最大摆幅不到该事例最大摆幅的 `PART_EDGE`，见[电子学读出](readout.md)）都走纯噪声道，无论在不在触发条件里；`readout` 存道的规则就是能量 cut，这里不另设。多位置实验里某位置在某事例未命中、而别的位置的 `readout` 有这个事例时，该位置的全部电极都走纯噪声道：`stages/digitizer` 把别的位置的读出文件以 `others` 交给 `write_digitized`，由它补窗。谱取本位置 `readout` 文件存下的噪声谱；没有事例的位置的 `readout` 文件也存谱。

### 如何核对基线均值的标准差

比较同一通道的实测与仿真波形时，先核对读出电路、模拟带宽、采样间隔 $T_s$ 和基线点数 $n=N_{\text{base}}$。对每条未扣基线的波形，计算脉冲前 $n$ 点的均值 $b_e$，再对各事例的 $b_e$ 求样本标准差。以 $16\ \text{GS/s}$ 为例，$26$ 点和 $240$ 点分别平均了 $1.625\ \text{ns}$ 和 $15\ \text{ns}$ 的噪声。即使采样率相同，这两种平均也会保留不同比例的低频噪声。

式 (6) 给出量化前的谱。设 $C_{ij}$ 为基线采样 $X_i$ 和 $X_j$ 跨事例的协方差。对平稳噪声，从时域和频域计算基线均值的方差，结果相同。

$$\sigma_b^2=\frac{1}{n^2}\sum_{i,j=0}^{n-1}C_{ij}=\int_0^{f_s/2} S_d^2(f)\left|\frac{\sin(\pi n f T_s)}{n\sin(\pi f T_s)}\right|^2\,df.$$

直流处的权重为 1。用 ADC 码还原的波形核对时，还要检查量化和截顶。逐点扣除基线后，样点的方差含有 $-2\operatorname{Cov}(X_i,b_e)$ 项，不能用基线段内外的中位绝对偏差（MAD）代替方差来反推 $\sigma_b$。

### 纯噪声道与完整路径的对照

同一批纯噪声道分别走完整路径（在 `readout` 的时间步上合成噪声，再限带宽、采样、量化）和纯噪声道，用 `MXR608A`（砖墙 $6\ \text{GHz}$、$16\ \text{GS/s}$、孔径抖动 $0.15\ \text{ps}$）、$40\ \text{ns}$ 的记录、约 $1\ \text{mV}$ rms 的合成噪声谱（$1/f$ 加白噪声，在 $2\ \text{GHz}$ 或 $6\ \text{GHz}$ 以上滚降）。每条谱 5000 道：

| `readout` 时间步 | 谱 | 采样值方差之比（完整/纯噪声道） | 每道耗时：完整 | 每道耗时：纯噪声道 |
| --- | --- | --- | --- | --- |
| $50\ \text{ps}$ | $2\ \text{GHz}$ 滚降 | $0.9997$ | $23\ \text{ms}$ | $7.8\ \text{ms}$ |
| $50\ \text{ps}$ | $6\ \text{GHz}$ 滚降 | $1.0016$ | $23\ \text{ms}$ | $7.7\ \text{ms}$ |
| $10\ \text{ps}$ | $2\ \text{GHz}$ 滚降 | $0.9986$ | $607\ \text{ms}$ | $7.5\ \text{ms}$ |
| $10\ \text{ps}$ | $6\ \text{GHz}$ 滚降 | $1.0003$ | $398\ \text{ms}$ | $7.5\ \text{ms}$ |

每道最大幅值超过 3 倍 rms 的比例，三组独立种子、每组 2000 道（$50\ \text{ps}$）：$6\ \text{GHz}$ 滚降时完整路径 $0.461$、$0.461$、$0.479$，纯噪声道 $0.455$、$0.472$、$0.469$（每个 $\pm 0.011$）；$2\ \text{GHz}$ 滚降时完整路径 $0.408$、$0.401$、$0.417$，纯噪声道 $0.410$、$0.425$、$0.405$。相邻采样点之间的自协方差在前 8 个延迟上一致。耗时不含 `current` 的漂移和 `readout` 的瞬态求解。

局限：完整路径的砖墙作用在有限长的记录上，记录的第一个和最后一个采样点的方差比中段高（$6\ \text{GHz}$ 滚降的谱上高 $16\%$，$2\ \text{GHz}$ 滚降的谱上看不出）；纯噪声道没有这个端点效应。

### 纯噪声窗的条件抽样（离散 $1/K$）

纯噪声窗在高电平下越阈的概率很小（$5\sigma$ 时约 $10^{-5}$），自由抽样要约 $1/P$ 个窗才见到一次。`conditional_noise.py` 只抽至少有一个采样点越过固定模拟阈值的窗，再用权重还原自由窗的概率。它默认关闭，不进 `write_digitized` 和数字化环节，只由显式开关的调用方使用（见[触发](trigger.md#噪声窗的条件触发离散-1k)）。本节 $n$ 记窗的采样点数（式 (2) 的 $K$），$K$ 专指越阈点数。

窗取自式 (6) 的格功率 $P_k$，是零均值平稳高斯序列 $X_0, \dots, X_{n-1}$，自协方差为

$$R_l = \sum_k P_k \cos\!\left(\frac{2\pi k l}{N}\right),\qquad N = \texttt{RECORD}\cdot n,\qquad l = 0, \dots, n-1 \tag{8}$$

由一次逆实 FFT 求得（`stationary_autocovariance`）。记 $Z = sX$（$s = +1$ 或 $-1$），阈值为 $u$（可正可负），每点越阈概率相同，$p = Q(u/\sqrt{R_0})$，$Q$ 为标准正态上尾函数。每个条件窗按下列步骤抽：$J$ 在 $0, \dots, n-1$ 上均匀取；$z^*$ 取自 $Z_J$ 在 $Z_J \ge u$ 下的截断正态分布；另抽一个自由窗 $W$（与[纯噪声道](#纯噪声道)同一合成），按高斯条件分布精确校正到 $Z_J = z^*$：

$$Z_i^{\text{cond}} = W_i + \frac{R_{|i-J|}}{R_0}\,\bigl(z^* - W_J\bigr),\qquad K = \sum_{i=0}^{n-1} \mathbf{1}\bigl(Z_i^{\text{cond}} \ge u\bigr) \ge 1,\qquad w = \frac{S}{K},\qquad S = n\,p \tag{9}$$

其中：

- $S$：自由窗里越阈点数的期望（**是点数，不是概率**，低阈值时可大于 1）；
- $K$：条件窗的越阈点数，至少 1（$Z_J^{\text{cond}} = z^* \ge u$）；
- $w$：该条件窗的权重，返回的窗为 $X^{\text{cond}} = sZ^{\text{cond}}$。

对任一在 $K = 0$ 处为零的泛函 $f$（如“有边沿触发”或“触发并重建选中”的指示函数及其上的时刻、幅度），

$$\mathrm{E}\bigl[f(X)\bigr] = \sum_{j} p\,\mathrm{E}\!\left[\frac{f(X)}{K}\,\middle|\,Z_j \ge u\right] = S\,\mathrm{E}_{\text{cond}}\!\left[\frac{f(X^{\text{cond}})}{K}\right] \tag{10}$$

所以 $M$ 个条件窗上 $w\,f$ 的均值是自由窗 $\mathrm{E}[f]$ 的无偏估计。式 (10) 对在 $K = 0$ 处为零的任意整窗泛函成立；不满足这个条件的 $f$（如常数 1），$w f$ 的均值估计的是 $\mathrm{E}[f\,\mathbf{1}\{K > 0\}]$。固定标定下保留多维联合分布；用有限样本对时刻、幅度等做的一维边际 KS 检验只能检查实现，不能当作多维联合分布相同的证明。

截断正态在 $z_0 = u/\sqrt{R_0} < 3$ 时按上尾函数求逆（跳过恰好为 0 的原始均匀数并在逆函数舍入为 $-\infty$ 时重抽，不压到 $z_0$ 上），$z_0 \ge 3$ 时用 Robert 的指数拒绝法 [4]：速率 $\lambda = (z_0 + \sqrt{z_0^2 + 4})/2$ 用 `hypot` 求，提议 $z_0 + E/\lambda$ 的接受指数用增量写出，都不先平方 $z_0$，直到最大双精度数仍有限并立即返回；增量小于 $z_0$ 处浮点间距的一半时按最近浮点数舍入回 $z_0$ 本身。$S = \exp(\ln n + \ln Q(z_0))$ 由对数上尾函数求，只在小于最小正双精度数时（$n = 16$ 时 $z_0 \gtrsim 38.6$）下溢为 0，此时权重也为 0，这是不可表示，不是物理上不可能；$u/\sqrt{R_0}$ 超出双精度范围时报错。式 (8) 按最大格功率归一后再做 FFT，条件校正的相关系数直接由归一化滞后相除得到，避免次正规格功率先乘回尺度再相除损失精度；按非零频格的整数相位严格识别确定性周期与反周期（纯直流直接全窗取 $z^*$，纯奈奎斯特直接逐点交替取 $\pm z^*$，其余短周期谱按同相位类精确复用，消除长窗 FFT 舍入引入的假边沿或漏触发）；对 $|\rho_l|$ 极接近 1 的非退化滞后，在双精度可表示差量范围内直接由正项和 $1 - \rho_l = 2\sum_k P_k \sin^2(\pi k l/N)/\sum_k P_k$（或 $1 + \rho_l$ 的对称正项和）计算差量并按残差优先顺序施加，避免该范围内非退化高相关谱被舍入成 $\pm 1$；自由窗合成与自协方差共用同一份校验后的双精度格功率数组，复数、布尔、时间差与含缺失项的掩码数组报错，窗含非有限值时报错。没有噪声功率（$R_0 = 0$）时窗恒为 0：$u \le 0$ 时 $K = S = n$、$w = 1$（直接取 1，不经 $S/K$ 舍入）；$u > 0$ 时 $K = S = 0$，$1/K$ 与权重记 0。

**适用边界**。阈值 $u$ 由 ADC 标定（$\text{LSB}$、$V_{\text{off}}$）和触发电平定（见[触发](trigger.md#噪声窗的条件触发离散-1k)），所以只用于量程来自配置的真实示波器：`require_fixed_range_settings` 要求 `range_from` 为 `"config"` 且给出 `full_scale_V`、`offset_V` 和正有限的 $\text{LSB}$，否则报错；理想示波器没有码，也报错。[量程由波形定](#量程由波形定)时，量程取决于所采的窗，而 $u$ 又要在采窗之前由量程定，形成循环依赖；两种绕法都不保留分布：跳过条件窗定量程（反例 A）会收窄轨限，条件噪声窗被削顶，触发电平还可能落出轨限；把条件窗也送去定量程（反例 B）会拉宽轨限、放大 $\text{LSB}$，并改写同一作业里真实信号窗的码。在 4638672 谱上的隔离压力试验中，反例 A 使 200 个作业中的 200 个触发电平落出下轨；反例 B 使 $\text{LSB}$ 平均放大 $11.4\%$，200 个作业里有 200 个改写了信号窗的码（最大码移中位数 107 LSB）。

## 算法

单个事例按以下顺序处理：

1. **读入**：该事例各存了波形的电极的电压序列（`readout` 文件的 `voltage`，时间步 `dt`）、`t0`，组件的各键，以及 `digitizer` 段的采样率与量程。
2. **分组与相位**：`readout` 文件属性 `electrodes` 里的通道数多于 `channels` 时，按 `electrodes` 的顺序每 `channels` 个分为一组，每组一台同型号设备。每台设备从 $U[0, T_s)$ 抽一个 $\varphi$，每个电极的每个采样点从 $\mathcal{N}(0, \sigma_a^2)$ 抽一个 $\delta_k$。
3. **带宽与采样**：每个电极的电压序列减去连接首末两点的直线 $l(t)$，余下部分做离散傅里叶变换得 $X_j$，在式 (2) 的各采样时刻求

   $$V(t) = l(t) + \frac{1}{n_{\text{bin}}}\operatorname{Re}\sum_{j} w_j\,X_j\,|H(f_j)|\,\mathrm{e}^{\mathrm{i}2\pi f_j (t - t_{c})} \tag{7}$$

   其中 $f_j = j/(n_{\text{bin}}\Delta t)$，$t_c = t_0 + \Delta t/2$，$w_0 = 1$、内部频点 $w_j = 2$、$n_{\text{bin}}$ 为偶数时奈奎斯特频点 $w = 1$。式 (7) 是带限插值：`readout` 的波形只含其奈奎斯特频率以下的成分，带限插值对它是精确的。
4. **量化**：按式 (3)、(4) 得码，逐电极记录原始电压超出 $[V_-,V_+)$ 的点数。
5. **纯噪声道**：按式 (6) 在各分支上求频格功率，再抽取并量化 $K$ 个电压。$K$、$\varphi$ 与同一事例的其他道相同。本位置未命中时，数字化器采用 `others` 中首个记录该事例的位置的 $t_0$、箱数和箱宽，按式 (2) 和本位置的采样周期直接计算 $K$。理想示波器未指定采样率时，采样周期为本位置的 `readout.dt`。
6. **写出**：码、被截点数和各电极第一个采样点的时刻 $t_0 + \varphi$ 交给数字化环节写进数字波形文件。

$\varphi$、$\delta_k$ 和纯噪声由 `digitizer` 自己的种子抽取。这个种子由作业的种子派生（见[实验、扫描点与种子](../lifecycle/experiments.md#种子)），进 `digitizer` 节点的指纹，和 `readout` 的种子各自独立。每台设备的 $\varphi$ 由种子、事例号和设备号决定；每个电极的 $\delta_k$ 和纯噪声由种子、事例号和该电极在 `electrodes` 里的下标决定。多位置实验里每个位置各用一个种子，由作业的种子、环节名和位置名派生，各位置的 $\varphi$、$\delta_k$ 和纯噪声互不相同。一个事例的采样点数 $K < 2$ 时报错。

### 多线程采样

`job.py` 在自动量程计算、没有临时采样文件的量化以及理想示波器记录中按事例并行。每个文件按每线程至少 16 个事例计算线程数上限，`worker_budget` 再按可用核数、批作业限制、`PYTHON_CPU_COUNT`、外层并发数 `RASER_LOCAL_WORKERS` 和可用内存的 80% 限制线程数，每线程按 192 MiB 估算。预算不足两个线程时串行处理。线程池不修改环境变量或进程优先级。

`_NoisePowerCache` 按电极和噪声谱共享积分器，`_SampledPower` 缓存只读频格功率和抽样计划。两者用锁保护缓存，线程各自使用对应事例和电极的随机数生成器，在锁外抽样。等待写出的任务最多为线程数的两倍。主线程按原事例顺序合并极值、写入临时文件和 HDF5、收集绘图数据，并按此顺序报告首个失败事例。临时文件的回读和量化保持串行。同一输入和种子下，数据集和属性与串行计算逐位一致。

## 软件实现

### 模块与函数分工

- `__init__.py`：包文档字符串。
- `settings.py`：`DigitizerSettings`，由组件字典和 `digitizer` 段的采样率与量程建成，缺键、多键或取值越界时报错。
- `range_from_waveforms.py`：量程留空时由各事例的采样最大值、最小值定出量程和中心。
- `bandwidth.py`：式 (1) 的响应与式 (7) 的带限插值。 `samples_before_pulse` 计算触发所用的脉冲前样点数。
- `sampling.py`：分组、相位与式 (2)。
- `quantize.py`：式 (3)–(5)。
- `noise_only.py`：式 (6)、纯噪声道的码，以及 `noise_statistics`：按式 (6) 的格功率 $P_k$ 给出每条谱采样后的 $\sigma$（$\sigma^2 = \sum_k P_k$）与相邻两采样的相关系数 $\rho = \sum_k P_k \cos(2\pi k / N) / \sigma^2$（Wiener–Khinchin），$N$ 是 $K$ 个采样的窗所取自的记录长度 `RECORD` $\cdot K$（式 (6)），$k$ 是格号（直流为 0，最后一格为奈奎斯特频率）；$\rho$ 按窗长 $K$ 各算一个，$\sigma$ 与窗长无关；没有噪声功率时 $\sigma = 0$、$\rho = 1$。`baseline_rms` 给前 $N_{\text{base}}$ 个采样的均值（基线）的标准差 $\sigma_b$，$\sigma_b^2 = \sum_k P_k \bigl[\sin(N_{\text{base}}\omega_k/2) / (N_{\text{base}} \sin(\omega_k/2))\bigr]^2$，$\omega_k = 2\pi k/N$（Fejér 核），按窗长 $K$ 各算一个；没有噪声功率时 $\sigma_b = 0$。
- `conditional_noise.py`：式 (8)–(10)：`stationary_autocovariance`、`require_fixed_range_settings`、`sample_truncated_standard_normal_ge` 与 `sample_conditional_noise_volts`（返回冻结的 `ConditionalNoiseSample`：窗 `waveforms`（$(M, n)$，$\text{V}$）、`exceedance_counts`（$K$）、`expected_exceedances`（$S$）、`inv_k`、`envelope_weights`（$S/K$））；默认不被任何环节调用。
- `digital_waveforms.py`：`DigitizedWriter` 逐事例写出数字波形，`append_digitized` 供脚本和测试单次追加，`read_digitized` 读取文件。读入时，码超出该文件 `bits` 的 $0$ 到 $2^N-1$、`pulse_edge` 不是一条条文本或取值不是 `"rising"`/`"falling"`、`range_from` 不是单个 UTF-8 文本或不是该文件可有的来源（真实 ADC 为 `"config"`、`"waveforms"`、`"none"`，理想文件为 `"ideal"`）、有码却写着 `range_from = "none"`、写着 `"none"` 而 `lsb_V`、`offset_V` 不都是 NaN、`bits`、`channels`、`range_beyond` 不是单个非布尔整数、`pre_window`、`sampling_period`、`lsb_V`、`offset_V` 不是单个非布尔实数（按文件存的原值核对，复数、文本和数组不转换）、`pre_window` 不是非负有限值、`sampling_period` 不是正有限值、真实 ADC 的 `bits` 不在 1 至 15 或 `channels` 小于 1，以及真实 ADC 已定量程（`range_from` 不是 `"none"`）而 `lsb_V` 不是正有限值、`offset_V` 不是有限值或由二者与 `bits` 算出的 `rails_V` 两端不都有限、不分居 `offset_V` 两侧，都报错并写明文件、槽位、电极、给定值和应有范围；非法方向不当作下降沿。`rails_V` 给出文件能表示的电压区间 $[\texttt{offset\_V} - \texttt{lsb\_V}\cdot 2^N/2,\ \texttt{offset\_V} + \texttt{lsb\_V}\cdot 2^N/2]$。`require_representable` 在触发入口检查电平，规则见[触发](trigger.md#算法)；`require_reachable_amplitude` 在重建入口检查阈值，规则见[事件重建环节](../stages/reconstruction.md)。
- `job.py`：`DonorWindows(dt, event, t0, count)` 冻结数据类与 `write_digitized`，每个作业通过 `DigitizedWriter` 把 `readout` 波形写成数字波形，每个事例里没存波形的电极补成纯噪声道；给了 `others`（别的位置的读出文件路径或预计算的 `DonorWindows`）时，它们有、本文件没有的事例按事例号并入，补成纯噪声窗（读出文件路径只经 `read_windows` 读：交给数字化的是箱宽 `dt` 和各事例的事例号、`t0` 与窗长；为校验这些值另读 `stored` 列以及 `index`、`voltage` 两个数据集的形状；不读电压样点），写完后记下 `noise_statistics` 给的 `noise_rms_V`、文件里各窗长 `noise_count`（传入 `extra_noise_counts` 时一并纳入该窗长集合）与每个窗长一行的 `noise_correlation`，以及 `baseline_rms` 给的每个窗长一行的 `noise_baseline_rms_V`（$N_{\text{base}} = \lfloor T_{\text{pre}}/T_{\text{s}}\,(1+10^{-12})\rfloor$，$T_{\text{pre}}$ 为 `readout` 的 `pre_window`）；噪声谱只在要抽噪声时读（`others` 里有本文件没有的事例，或有事例没存全部电极），或在 `force_noise_stats=True` 且至少写出一个事例时读出并写出上述噪声统计属性（供惰性预筛在被筛选槽位全部留存事例均有信号时仍保留噪声统计）。
- `draw.py`：本环节的图。
- `regincr.py`：保留的 legacy 示例，用 `pymtl3` 实现 8 位寄存器自增，供纯数字逻辑开发参考。

## 接口

### 设置

本模块用到组件里的键：`channels`、`bits`、`max_sampling_rate_GSps`、`response`、`bandwidth_GHz`、`aperture_jitter_ps`，单位与含义见[数字化器组件](../components/digitizer.md#键的含义)；采样率、量程和量程中心 `sampling_rate_GSps`、`full_scale_V`、`offset_V` 取自实验的 `digitizer` 段。

### 输入

`readout` 节点的 `readout.h5`（多位置实验为同节点下的 `readout.<位置>.h5`），由[电子学读出环节（`stages/readout`）](../stages/readout.md)写出：本模块用到属性 `electrodes`、`dt`（$\text{s}$）、`pulse_edge`、`pre_window`（$\text{s}$），数据集 `event`、`t0`（$\text{s}$）、`count`、`stored`、`index`、`voltage`（$\text{V}$）。

纯噪声道另需：

- **噪声谱资产**：一种器件、偏压和放大器链唯一确定各输出的噪声谱 $S_V(f)$，由 `readout` 算出，实验通用；本模块只读。每个输出一条谱（频率、幅度谱密度），频段从 $10^3\ \text{Hz}$ 到 `readout` 时间步的奈奎斯特频率 $1/(2\Delta t)$，和走 `readout` 的道所含的噪声成分相同。
- **别的位置的读出文件**（多位置实验）：它们有、本文件没有的事例，本位置的全部电极走纯噪声道。

### 输出：`digitizer.h5`

数字化环节把本模块的结果写进 `nodes/digitizer/<节点号>/digitizer.h5`（多位置实验为同节点下的 `digitizer.<位置>.h5`），沿用 `readout` 波形文件的稀疏存法：每个事例存全部电极：`readout` 文件里存了波形的电极，其余为纯噪声道。

批量写出时，使用 `with DigitizedWriter(path, electrodes, attributes, pulse_edge) as writer`，逐事例调用 `writer.append(record)`。首次追加时，写入器检查已有文件的文件头或创建新文件，随后复用打开的 HDF5 文件和数据集。每次追加都先校验整个事例，再直接写入各列。写入失败时，写入器将本次扩展的列恢复到原长度。调用 `writer.create()` 可以在没有事例时创建空文件。作业入口和 `create_digitized` 使用 `writer.create(overwrite=True)` 重新创建输出文件。写入器关闭后，再次调用 `create`、`append` 或重新进入上下文都会抛出带文件路径的 `ValueError`。

**文件属性（Attributes）**

| 属性名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `electrodes` | 变长字符串数组 | 无 | 读出通道名，照抄 `readout` 文件 |
| `sampling_period` | `float64` | $\text{s}$ | 采样间隔 $T_s$ |
| `lsb_V` | `float64` | $\text{V}$ | 每档电压 $\text{LSB}$ |
| `offset_V` | `float64` | $\text{V}$ | 量程中心 $V_{\text{off}}$ |
| `range_from` | 字符串 | 无 | 量程来源：`"config"`、`"waveforms"`、`"ideal"` 或 `"none"` |
| `ideal` | 布尔 | 无 | 是否由理想示波器写出；为真时文件存 `voltage`、不存 `code` |
| `range_beyond` | 整数 | 个 | 由波形定量程时，采样极值超出 `lower` 或 `upper` 的事例数；`range_from` 为 `"config"`、`"ideal"` 或 `"none"` 时为 0 |
| `bits` | 整数 | 位 | ADC 位数 $N$ |
| `channels` | 整数 | 个 | 一台设备的通道数 |
| `pre_window` | `float64` | $\text{s}$ | 前段长度，照抄 `readout` 文件 |
| `pulse_edge` | 变长字符串数组 | 无 | 与 `electrodes` 一一对应的脉冲方向，照抄 `readout` 文件 |
| `device` | 字符串 | 无 | 所用的数字化器组件名 |

读取仅固定量程的旧版稀疏 `digitizer.h5` 时，若全部核心属性齐全且有效（非负有限 `pre_window`、正有限 `sampling_period` 与 `lsb_V`、有限 `offset_V`、正整数 `bits`（$1$–$15$）与 `channels`、非空 `device`、合法 `electrodes` 及逐通道匹配的 `pulse_edge`）而同时缺少 `range_from` 与 `range_beyond`，按旧固定量程布局视为 `range_from = "config"`、`range_beyond = 0`；仅缺其一或任一核心属性缺失或非法仍报错。

**数据集（Datasets）**

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `event` | `(events,)`, `int64` | 无 | 事例编号 |
| `count` | `(events,)`, `int64` | 点 | 该事例每个电极的采样点数 $K$ |
| `stored` | `(events,)`, `int64` | 个 | 该事例存了数字波形的电极数 |
| `index` | `(sum(stored),)`, `int64` | 无 | 存了的电极在 `electrodes` 中从 `0` 起的下标，按 `stored` 切分到各事例 |
| `t0` | `(sum(stored),)`, `float64` | $\text{s}$ | 该电极第一个采样点的时刻 $t_0 + \varphi$；同一台设备上的电极取值相同 |
| `noise_only` | `(sum(stored),)`, `bool` | 无 | 该电极是纯噪声道 |
| `clipped` | `(sum(stored),)`, `int64` | 点 | 该电极的采样电压超出 $[V_-,V_+)$ 的点数 |
| `code` | `(sum(stored * count),)`, `int16` | 无 | 码 $c$，按事例与存了的电极依次展开，每个电极占所属事例的 `count` 个点；只有真实数字化器 |
| `voltage` | `(sum(stored * count),)`, `float64` | $\text{V}$ | 存下的电压，展开方式同 `code`；只有理想数字化器（`file.attrs["ideal"]` 为真） |

码按式 (5) 换回电压；电极第 $k$ 点的时刻为该电极的 `t0` $+ k\cdot$`sampling_period`。理想文件直接存电压，不建 `code` 数据集。

读写时核对文件格式：写了 `ideal` 就必须是布尔标量，没写视为 `False`；为 `False` 的文件只能有 `code`（有符号 16 位整数），为 `True` 的只能有 `voltage`（64 位浮点），两种字节序都可读，读入后为本机字节序；`ideal` 为真的文件属性必须是[理想示波器](#理想示波器)一节写的取值，`voltage` 必须有限，`clipped` 必须全为 0。`range_from` 是变长或定长字符串都按内容比较。`clipped` 在写入前逐项核对，须为 0 到 $2^{63}-1$ 的整数值，布尔值和日期、时长数组不算；读取时有负的 `clipped` 也报错。写入时在建文件前按读取的同一规则核对给定设置，首次追加被拒时不留下文件；向已有文件追加前也按此规则核对文件属性，被拒时不扩展任何数据集。不符合的都报错。新建文件以 HDF5 `track_order=True` 启用密集属性存储，使多电极、多窗长下的 `noise_correlation`、`noise_baseline_rms_V` 等属性不受 64 KiB 对象头消息上限限制；读取未开启该选项的既有旧文件保持不变。

每个事例的 `count` 和 `stored` 都是非负整数。`index`、`t0`、`clipped` 和 `noise_only` 各有 `sum(stored)` 行，真实数字化器的量化码 `code` 和理想数字化器保存的电压 `voltage` 都有 `sum(stored * count)` 个采样值。每个事例的 `index` 是互异的整数，范围为 `[0, len(electrodes))`，布尔值和浮点数视为非法下标。每条存储波形恰有一个有限实数 `t0`。读取时拒绝坏计数、缺行、多行及非法数据，并在 `ValueError` 中报告路径和可确定的事例号。追加事例前，先检查波形行对应的电极名称和 `t0`。

`write_digitized` 也按相同规则校验纯噪声道的下标。一个电极在同一事例中只能存一条波形。

### 绘图输出

样式、文件名和存放位置见[出图](../supports/figures.md)。

- `samples_<事例号>`：前 `plots` 个存了波形的事例各一张。每个走 `readout` 的电极一条线（限带宽后的模拟波形，画在 `readout` 的时间箱中心）和同色的点（码按式 (5) 换回的电压，理想数字化器为存下的电压，画在各自的采样时刻）；横轴时间（$\text{ns}$），纵轴电压（$\text{mV}$），图例写电极名。纯噪声道没有模拟波形，不画在这张图上。同一节点的各张 `samples_<事例号>` 共用一个时间窗，不随单个事例的峰移动：从本节点 `readout` 各条记录最早的起点画到最晚的终点，每张图都画整条记录。时间窗只由本节点的 `readout` 文件决定，与画哪几个事例无关。
- `adc_code`：真实数字化器在 `plots` 大于 `0` 时每个节点一张；理想数字化器没有码，不画。每个通道一个子图（每行至多 $4$ 个），子图标题是通道名 `CH<n>`（`readout` 电极顺序里的第 $n$ 个，与[触发](trigger.md)的通道名相同）；子图是该通道在本节点全部采样点的码的直方图，每个码一格（$0$ 至 $2^N - 1$），纯噪声道的码也算在内；横轴标题 `ADC code`，计数轴标题写 `Samples`（一格计的是采样点而不是事例），线性轴，只有整数刻度。一个事例贡献它存了的每个电极的 $K$ 个点，所以一格里数的是采样点。被截的点堆在码 $0$ 或码 $2^N - 1$ 上。

## 参考文献

- [1] Keysight Technologies, “Infiniium MXR-Series Oscilloscopes (A-Series)”, Data Sheet 7120-1115.EN, https://www.keysight.com/us/en/assets/7120-1115/data-sheets/Infiniium-MXR-Series.pdf
- [2] M. Shinagawa, Y. Akazawa, T. Wakimoto, “Jitter analysis of high-speed sampling systems”, IEEE J. Solid-State Circuits 25 (1990) 220, doi:10.1109/4.50307
- [3] W. R. Bennett, “Spectra of Quantized Signals”, Bell Syst. Tech. J. 27 (1948) 446, doi:10.1002/j.1538-7305.1948.tb01340.x
- [4] C. P. Robert, “Simulation of truncated normal variables”, Statistics and Computing 5 (1995) 121, doi:10.1007/BF00143942
