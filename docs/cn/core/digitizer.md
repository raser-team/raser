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

- $V_{\text{FS}}$：满量程，$\text{V}$，取槽位覆盖值或共用的 `digitizer.full_scale_V`，生效值为 `null` 时由波形定（见[量程由波形定](#量程由波形定)）；
- $N$：ADC 位数，取组件的 `bits`，范围为 1 至 15 位；
- $V$：采样时刻的电压，$\text{V}$；
- $V_{\text{off}}$：量程中心，$\text{V}$，取 `digitizer.offset_V`，同样可为 `null`；
- $c$：码，取值 $0, 1, \dots, 2^N - 1$；
- $\hat V$：由码换回的电压，$\text{V}$，取该档的中点。

下轨限对应码 $0$，上轨限对应码 $2^N-1$。被截点数统计 $V<V_-$ 或 $V\ge V_+$ 的点。ADC 要求有限的量程中心、有限且分居中心两侧的轨限，以及正且有限的 $\text{LSB}$。输入电压必须为有限值。量化码在转换为 `int16` 前限制在 $[0, 2^N-1]$。未被截的点上，量化误差 $V - \hat V$ 的均方根为 $\text{LSB}/\sqrt{12}$（文献 [3]）。

### 理想示波器

组件写 `"ideal": true` 时，式 (1)–(5) 换成一步透传：不限带宽、无抖动、无时钟相位、不裁剪、不量化。`digitizer.sampling_rate_GSps` 为 `null` 时，`readout` 的时间箱原样复制成 `float64` 电压，全动态范围都不经过量程和码；给正数采样率时，在 $t_k = t_0 + (k + \tfrac12)T_s$ 处做带限插值，不限带宽、无抖动、无随机相位；$T_s$ 等于 `readout` 步长时这些时刻正是时间箱中心，插值不引入振铃。每个电极的第一个采样点在 $t_0 + \tfrac12 T_s$，下游减去半个周期就精确还原 `t0`。理想文件没有有限量程、位数和通道数：`lsb_V`、`offset_V` 写 NaN，`bits`、`channels` 写 0，`range_from` 写 `"ideal"`，文件存 `voltage`（`float64`）而不建 `code`。理想数字化器要求 `digitizer.full_scale_V` 和 `digitizer.offset_V` 都留空。调用自动量程接口或使用 5σ 自动触发时报错。可以使用 `trigger.mode = "all"`，或为边沿触发明确设置 `trigger.level_V`。

### 量程由波形定

`digitizer.full_scale_V` 和 `digitizer.offset_V` 都为 `null` 时，`job.py` 的 `range_from_readout_files` 按传入的一个或多个读出文件定一次量程：先把各文件中每个带电极事例按式 (2) 采样一遍（种子与主循环一致），取每个事例各电极上的最大值 $M_i$ 和最小值 $m_i$。命令行逐作业入口 `write_digitized` 传入本作业的单个读出文件，各作业独立定量程；点级调用由 `stages/digitizer.py` 的 `digitized_point` / `resolve_point_range` 先把同一扫描点全部作业的文件传给 `range_from_readout_files` 定一次量程，再以 `resolved_range` 传给各作业的 `write_digitized`，把唯一的 `(full_scale_V, offset_V)` 原样写进每个作业，使各作业共用同一组 `lsb_V`、`offset_V`。$M$、$m$ 为各事例 $M_i$、$m_i$ 的集合，$Q_1$、$Q_3$ 为用 `np.percentile(..., [25, 75])` 取的四分位数，$\mathrm{IQR} = Q_3 - Q_1$，远栅栏取

$$\text{upper} = \max\{M_i : M_i \le Q_3(M) + 3\,\mathrm{IQR}(M)\},\qquad \text{lower} = \min\{m_i : m_i \ge Q_1(m) - 3\,\mathrm{IQR}(m)\}$$

$$V_{\text{FS}} = (\text{upper} - \text{lower})\,\frac{2^N}{2^N - 1},\qquad V_{\text{off}} = \frac{\text{upper} + \text{lower}}{2}$$

乘 $2^N/(2^N - 1)$ 让 `upper` 落在最高码内、`lower` 落在码 0 内，多留的一档使两者都不算被截。$M_i > \text{upper}$ 或 $m_i < \text{lower}$ 的事例记为超出量程。波形全平（`upper` 等于 `lower`）、跨度窄到浮点数无法把 `upper`、`lower` 分别放进最高码和码 0、`maxima` 或 `minima` 含非有限值、某个最小值大于其最大值、位数不合法、以及事例的采样点少于 2 个，都报错。所传入的读出文件都没有带电极的事例时量程留空，`lsb_V` 和 `offset_V` 写 NaN、`range_from` 写 `"none"`，文件照常写出。

### 纯噪声道

`readout` 的噪声是平稳高斯噪声，按单边幅度谱密度 $S_V(f)$ 抽取，和信号线性相加，各输出之间互不相关（见[电子学读出](readout.md#给定谱的频域热噪声与时域合成)）。只有噪声的道经带宽和采样后仍是平稳高斯序列，它的谱是：

$$S_d^2(f) = \sum_{m=-\infty}^{\infty} Q\!\left(|f + m f_s|\right)\,\bigl|H(|f + m f_s|)\bigr|^2,\qquad 0 < f < \frac{f_s}{2} \tag{6}$$

其中：

- $f_s = 1/T_s$：采样率，$\text{Hz}$；
- $Q(f)$：将噪声谱资产的幅度谱密度平方后分段线性插值所得的功率谱密度，$\text{V}^2/\text{Hz}$，资产频段之外取零；
- $S_d(f)$：采样后序列的单边幅度谱密度，$\text{V}/\sqrt{\text{Hz}}$。

纯噪声道只积分正频率通带。每个基带 FFT 频格映射到各混叠分支，与噪声谱资产的频段和滤波器通带求交后分别积分。映射到同一格的分支直接相加功率。所得格功率用于 [电子学读出](readout.md#给定谱的频域热噪声与时域合成)的式 (11)–(13)，以 $T_s$ 为步长抽出 $K$ 个采样电压，再按式 (4) 量化。孔径抖动不改变平稳噪声的统计，这里不加。一条道走不走纯噪声道，对不在触发条件里且沉积能量低于能量 cut 的道由上游在 `current` 之前决定，判断函数见“接口”；多位置实验里某槽位在某事例未命中时，该槽位的全部电极列为纯噪声道（无论该槽位在不在触发条件里），由 `stages/digitizer` 按 `deposit.h5` 的 `detector`、`e` 两列和能量下限判断。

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

## 算法

单个事例按以下顺序处理：

1. **读入**：该事例各存了波形的电极的电压序列（`readout` 文件的 `voltage`，时间步 `dt`）、`t0`，组件的各键，以及 `digitizer` 段的采样率与量程。
2. **分组与相位**：`readout` 文件属性 `electrodes` 里的通道数多于 `channels` 时，按 `electrodes` 的顺序每 `channels` 个分为一组，每组一台同型号设备。每台设备从 $U[0, T_s)$ 抽一个 $\varphi$，每个电极的每个采样点从 $\mathcal{N}(0, \sigma_a^2)$ 抽一个 $\delta_k$。
3. **带宽与采样**：每个电极的电压序列减去连接首末两点的直线 $l(t)$，余下部分做离散傅里叶变换得 $X_j$，在式 (2) 的各采样时刻求

   $$V(t) = l(t) + \frac{1}{n_{\text{bin}}}\operatorname{Re}\sum_{j} w_j\,X_j\,|H(f_j)|\,\mathrm{e}^{\mathrm{i}2\pi f_j (t - t_{c})} \tag{7}$$

   其中 $f_j = j/(n_{\text{bin}}\Delta t)$，$t_c = t_0 + \Delta t/2$，$w_0 = 1$、内部频点 $w_j = 2$、$n_{\text{bin}}$ 为偶数时奈奎斯特频点 $w = 1$。式 (7) 是带限插值：`readout` 的波形只含其奈奎斯特频率以下的成分，带限插值对它是精确的。
4. **量化**：按式 (3)、(4) 得码，逐电极记录原始电压超出 $[V_-,V_+)$ 的点数。
5. **纯噪声道**：按式 (6) 在各分支上求频格功率，再抽取并量化 $K$ 个电压。$K$、$\varphi$ 与同一事例的其他道相同。
6. **写出**：码、被截点数和各电极第一个采样点的时刻 $t_0 + \varphi$ 交给数字化环节写进数字波形文件。

$\varphi$、$\delta_k$ 和纯噪声由 `digitizer` 自己的种子抽取。这个种子由作业的种子派生（见[实验、扫描点与种子](../lifecycle/experiments.md#种子)），进 `digitizer` 节点的指纹，和 `readout` 的种子各自独立。每台设备的 $\varphi$ 由种子、事例号和设备号决定；每个电极的 $\delta_k$ 和纯噪声由种子、事例号和该电极在 `electrodes` 里的下标决定。多位置实验里每个位置各用一个种子，由作业的种子、环节名和位置名派生，各位置的 $\varphi$、$\delta_k$ 和纯噪声互不相同。一个事例的采样点数 $K < 2$ 时报错。

## 软件实现

### 模块与函数分工

- `__init__.py`：包文档字符串。
- `settings.py`：`DigitizerSettings`，由组件字典和 `digitizer` 段的采样率与量程建成，缺键、多键或取值越界时报错。
- `range_from_waveforms.py`：量程留空时由各事例的采样最大值、最小值定出量程和中心。
- `bandwidth.py`：式 (1) 的响应与式 (7) 的带限插值。
- `sampling.py`：分组、相位与式 (2)。
- `quantize.py`：式 (3)–(5)。
- `noise_only.py`：式 (6) 与纯噪声道的码。
- `digital_waveforms.py`：数字波形文件的写与读。读入时，码超出该文件 `bits` 的 $0$ 到 $2^N-1$、`pulse_edge` 不是一条条文本或取值不是 `"rising"`/`"falling"`、以及有码却写着 `range_from = "none"`，都报错并写明文件、槽位、电极、给定值和应有范围；非法方向不当作下降沿。`rails_V` 给出文件能表示的电压区间 $[\texttt{offset\_V} - \texttt{lsb\_V}\cdot 2^N/2,\ \texttt{offset\_V} + \texttt{lsb\_V}\cdot 2^N/2]$：`require_representable` 用它在触发入口拒绝区间外的电平；`require_reachable_amplitude` 先在重建入口拒绝非有限阈值，再按边沿和基线定可达幅度：基线取重建实际使用的每条已存迹线的脉冲前均值（直接复用 `core/reconstruction` 的 `net_pulse`，纯噪声迹线也计入，不另筛迹线；链条静止电平是多少就取多少，不由常量假定），每条基线只与它自己电极在 `chosen_edges` 里的边沿配对、再对这些配对取最大（不把一条基线配到别的电极的边沿上）；一条迹线都没有时上限取 $(2^N-1)\cdot\texttt{lsb\_V}$（码中心跨度，任意两个码中心之差都不超过它），样点只落在码中心，上升沿最多到（最高码中心 − 基线）、下降沿最多到（基线 − 最低码中心），阈值超出这些迹线与所用边沿给出的最大可达幅度就报错。
- `job.py`：`write_digitized`，一个作业从 `readout` 文件到数字波形文件。
- `draw.py`：本环节的图。
- `regincr.py`：保留的 legacy 示例，用 `pymtl3` 实现 8 位寄存器自增，供纯数字逻辑开发参考。

## 接口

### 设置

本模块用到组件里的键：`channels`、`bits`、`max_sampling_rate_GSps`、`response`、`bandwidth_GHz`、`aperture_jitter_ps`，单位与含义见[数字化器组件](../components/digitizer.md#键的含义)；采样率、量程和量程中心 `sampling_rate_GSps`、`full_scale_V`、`offset_V` 取自实验的 `digitizer` 段。

### 输入

`readout` 节点的 `readout.h5`（多位置实验为同节点下的 `readout.<位置>.h5`），由[电子学读出环节（`stages/readout`）](../stages/readout.md)写出：本模块用到属性 `electrodes`、`dt`（$\text{s}$）、`pulse_edge`、`pre_window`（$\text{s}$），数据集 `event`、`t0`（$\text{s}$）、`count`、`stored`、`index`、`voltage`（$\text{V}$）。

纯噪声道另需：

- **噪声谱资产**：一种器件、偏压和放大器链唯一确定各输出的噪声谱 $S_V(f)$，由 `readout` 算出，实验通用；本模块只读。每个输出一条谱（频率、幅度谱密度），频段从 $10^3\ \text{Hz}$ 到 `readout` 时间步的奈奎斯特频率 $1/(2\Delta t)$，和走 `readout` 的道所含的噪声成分相同。
- **纯噪声道列表**：每个事例列为纯噪声的电极下标，由上游或 `stages/digitizer` 给出。某槽位在某事例未命中时，该槽位的全部电极列为纯噪声道，由 `stages/digitizer` 按 `deposit.h5` 的 `detector`、`e` 两列和能量下限判断。

### 输出：`digitizer.h5`

数字化环节把本模块的结果写进 `nodes/digitizer/<节点号>/digitizer.h5`（多位置实验为同节点下的 `digitizer.<位置>.h5`），沿用 `readout` 波形文件的稀疏存法：存 `readout` 文件里存了波形的电极和纯噪声道。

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

读写时核对文件格式：写了 `ideal` 就必须是布尔标量，没写视为 `False`；为 `False` 的文件只能有 `code`（有符号 16 位整数），为 `True` 的只能有 `voltage`（64 位浮点），两种字节序都可读，读入后为本机字节序；`ideal` 为真的文件属性必须是[理想示波器](#理想示波器)一节写的取值，`voltage` 必须有限，`clipped` 必须全为 0。`range_from` 是变长或定长字符串都按内容比较。`clipped` 在写入前逐项核对，须为 0 到 $2^{63}-1$ 的整数值，布尔值和日期、时长数组不算。理想设置在建文件前就核对，首次追加被拒时不留下文件。不符合的都报错。

每个事例的 `count` 和 `stored` 都是非负整数。`index`、`t0`、`clipped` 和 `noise_only` 各有 `sum(stored)` 行，真实数字化器的量化码 `code` 和理想数字化器保存的电压 `voltage` 都有 `sum(stored * count)` 个采样值。每个事例的 `index` 是互异的整数，范围为 `[0, len(electrodes))`，布尔值和浮点数视为非法下标。每条存储波形恰有一个有限实数 `t0`。读取时拒绝坏计数、缺行、多行及非法数据，并在 `ValueError` 中报告路径和可确定的事例号。追加事例前，先检查波形行对应的电极名称和 `t0`。

`write_digitized` 也按相同规则校验纯噪声道的下标。一个电极在同一事例中只能存一条波形。

### 绘图输出

样式、文件名和存放位置见[出图](../supports/figures.md)。

- `samples_<事例号>`：前 `plots` 个存了波形的事例各一张。每个走 `readout` 的电极一条线（限带宽后的模拟波形，画在 `readout` 的时间箱中心）和同色的点（码按式 (5) 换回的电压，理想数字化器为存下的电压，画在各自的采样时刻）；横轴时间（$\text{ns}$），纵轴电压（$\text{mV}$），图例写电极名。纯噪声道没有模拟波形，不画在这张图上。
- `codes`：真实数字化器在 `plots` 大于 `0` 时每个节点一张；理想数字化器没有码，不画。本节点全部采样点的码的直方图，每个码一格（$0$ 至 $2^N - 1$），纯噪声道的码也算在内；横轴是码，计数轴按出图规范写 `Events`：各格计数相差悬殊时是对数轴，否则是只有整数刻度的线性轴。一个事例贡献它存了的每个电极的 $K$ 个点，所以一格里数的是采样点。被截的点堆在码 $0$ 或码 $2^N - 1$ 上。

## 参考文献

- [1] Keysight Technologies, “Infiniium MXR-Series Oscilloscopes (A-Series)”, Data Sheet 7120-1115.EN, https://www.keysight.com/us/en/assets/7120-1115/data-sheets/Infiniium-MXR-Series.pdf
- [2] M. Shinagawa, Y. Akazawa, T. Wakimoto, “Jitter analysis of high-speed sampling systems”, IEEE J. Solid-State Circuits 25 (1990) 220, doi:10.1109/4.50307
- [3] W. R. Bennett, “Spectra of Quantized Signals”, Bell Syst. Tech. J. 27 (1948) 446, doi:10.1002/j.1538-7305.1948.tb01340.x
