# 触发（`core/trigger`）

`src/raser/core/trigger/` 是[触发环节（`stages/trigger`）](../stages/trigger.md)的底层模块。它接[数字化器（`core/digitizer`）](digitizer.md)写出的数字波形，按触发条件逐个事例判断记不记录，并给出被记录事例的触发时刻。示波器自己的触发条件写在 `config.json` 的 `trigger` 段（[触发环节的设置](../stages/trigger.md#设置)），独立触发设备的符合条件写在它的组件里（[触发组件](../components/trigger.md#符合条件)）。

## 物理

### 越过电平

一个通道的码按[数字化器](digitizer.md#量化)式 (5) 换回电压 $\hat V_k$，第 $k$ 点的时刻为 $t_k$（该电极的 `t0` $+ k\cdot$`sampling_period`）。相邻两点之间线性插值，电压等于电平 $L$ 的时刻为：

$$t_{\text{x}} = t_{k-1} + \frac{L - \hat V_{k-1}}{\hat V_k - \hat V_{k-1}}\,(t_k - t_{k-1}) \tag{1}$$

按这些时刻，把一个通道的记录分成低于 $L$ 和高于 $L$ 的若干段。

### 边沿触发

信源通道第一次按所设方向越过电平时触发：下降沿为 $\hat V_{k-1} > L \ge \hat V_k$，上升沿为 $\hat V_{k-1} < L \le \hat V_k$（$k \ge 1$）。触发时刻是这次越过按式 (1) 的时刻。记录的第一个点已经在电平另一侧时，要先回到这一侧，之后的越过才算。

### 码型触发

码型里每个通道有自己的电平和状态（低于或高于电平）。所有通道同时处在各自状态的时段，是各通道相应时段的交集；交集里第一个时段的起点就是触发时刻：“低于”“高于”取严格不等号：电压正好等于电平的时刻是两个时段的分界。

$$t_{\text{trig}} = \min\Bigl\{\, t \;:\; t \in \bigcap_{s} I_s \Bigr\},\qquad t > t_{\text{first}} \tag{2}$$

其中：

- $I_s$：通道 $s$ 处在所设状态的时段（由式 (1) 的越过时刻和正好等于电平的采样点分段）；
- $t_{\text{first}}$：各通道第一个采样点时刻中最晚的一个。

码型在记录开头就已成立时，要先不成立，之后再成立才触发。各通道可以在不同设备上，时刻都按各自的 `t0` 算。

### 由波形定电平

边沿触发（以及 `coincidence` 中 `level_V` 留空的槽位）电平留空时，按所传入波形中信源通道的脉冲前样点 $\hat V_j$ 定一次电平：一次调用传入同一作业的多个文件时，汇合这些文件的脉冲前样点共定一个 5σ 电平；逐作业的执行方式见[触发环节](../stages/trigger.md#由波形定电平)。只用脉冲前的样点：从记录起点起按 `sampling_period` 取样，取 `pre_window` 减去 1 ns 的长度，即扣掉紧邻脉冲的最后 1 ns；这 1 ns 是数字化器零相位砖墙带宽滤波（及带限重采样）在脉冲前的预振铃，`response` 取 `"brickwall"` 或 `"none"` 都扣：

$$b = \frac{1}{n}\sum_j \hat V_j,\qquad s = \sqrt{\frac{1}{n-1}\sum_j (\hat V_j - b)^2},\qquad L = b \mp k s \tag{4}$$

其中：

- $b$：基线（$\text{V}$）；
- $s$：脉冲前样点的样本标准差（$\text{V}$）；
- $n$：所传入波形合起来的脉冲前样点数，$n \ge 2$；
- $k = 5$；下降沿取减号，上升沿取加号。

真实数字化器将式 (4) 的电平 $L$ 向远离基线的方向取到 3 位有效数字。下降沿向下取整，$L_{\text{out}}\le L$，例如 $-0.013427$ V 取 $-0.0135$ V。上升沿向上取整，$L_{\text{out}}\ge L$，例如 $0.013427$ V 取 $0.0135$ V。方向由电平相对于基线的位置决定，零电平保持为零。多文件汇合样点后只取整一次，即使量程不同也使用同一个结果。电平可以位于两个 ADC 码中心之间，即使靠近量程边界，实际门限也至少为 5σ。`require_representable` 检查取整后的电平。超过固定量程时报错，超过自动量程且相应方向没有削顶时记零触发。用户指定的 `trigger.level_V` 保持原值。

程序根据电平的绝对值 $\lvert L\rvert$ 确定 3 位有效数字的取整步长，交流耦合且基线接近零时，取整的影响通常可以忽略，但在直流偏置较大时，实际门限 $\lvert L_{\text{out}}-b\rvert$ 可能远高于 5σ。固定量程下，若取整后的电平落在端码中心与量程轨之间的最外半个码格内，自动电平与同值的显式 `level_V` 一样，即使波形削顶也记录零次触发。

日志、`trigger.h5` 的 `level_V` 和 `trigger_amplitude` 的虚线使用同一个电平。越阈时刻按该电平插值，靠近门限的事例和有限时间窗的符合结果可能随之变化。

信源通道在所传入的波形上都没有数据时，电平留空（`NaN`、`level_from = "none"`），随后直接写出结果。真实数字化器有波形时，脉冲前样点少于 2 个、波形短于脉冲前窗口、样点含非有限值、样点全部相同（噪声为 0）或 $L$ 超出双精度范围都报错。量程很宽而 $\text{LSB}$ 大于噪声时（例如 `hbf` 的伏级 $\alpha$ 脉冲），脉冲前样点可能落在同一码上，报 `the samples before the pulse have no noise (sigma = 0)`；这时写出 `trigger.level_V`，或将 `digitizer.device = "ideal"` 与 `trigger.mode = "all"` 一起使用。留空的触发沿取信源电极的 `pulse_edge`；多文件调用时，各文件的信源电极名称、理想标志与 `pulse_edge` 必须一致。

### 全通触发

`trigger.mode = "all"` 记录所有至少存了一个电极、且至少有一个电极不是纯噪声道的事例，跳过没有存电极的事例和全部电极都是纯噪声道的事例。没有阈值也没有越过，所以触发时刻写 `NaN`，不伪造一个时刻；文件写属性 `mode = "all"`，不画 `trigger_amplitude` 图。`source`、`slope`、`level_V`、`channels` 必须全为 `null`，写了任何一个都报错。理想示波器没有可用于定 5σ 电平的已验证噪声，应当用这个模式。

式 (4) 的 5σ 电平只用于带已验证噪声的真实数字化器。理想数字化器上边沿触发的 `level_V` 留 `null` 是 `ValueError`；写出 `trigger.level_V` 或改用 `mode = "all"`。

### 槽位之间的符合

独立触发设备对每个槽位求本地命中时刻 $t_s$：该槽位各电极按该槽位解析后的方向第一次越过该槽位电平的时刻（边沿触发的判断）里最早的一个；没有电极越过时该槽位不命中。符合触发 `coincidence` 的 `slope` 可以是 `null`（各槽位取自身 `digitizer.<槽位>.h5` 中由 `readout` 写出的 `pulse_edge`）、`"falling"` / `"rising"`（各槽位共用），或按槽位名的字典（支持负脉冲 `ref` 与正脉冲 `dut` 等混合极性，每项可为 `"falling"`、`"rising"` 或 `null`）；`level_V` 可以是 `null`（各槽位按自身解析后的 `slope` 和自身脉冲前样点经式 (4) 定 5σ 电平）、单值，或按槽位名的字典（每项可为数值或 `null`）；`level_V` 留空而本作业在该槽位没有波形数据的槽位电平未定、不命中。可选键 `cable_delay_ns` 给出各路触发电缆的传播延时 $\tau_{\text{trig},s} \ge 0$（$\text{ns}$）：省略或 `null` 时各槽位为 $0$，单值时各槽位共用，写成按槽位名的字典时各槽位分别设（每项为非负有限数或表示 $0$ 的 `null`，字典须恰好含全部槽位）。每个命中的槽位在外部符合器处的到达时刻为 $t_s' = t_s + \tau_{\text{trig},s}$。符合时间窗为 $W$ 时，触发时刻是

$$t_{\text{trig}} = \min\Bigl\{\, t \in \{t_s'\} \;:\; E\bigl(\{\, s : t - W \le t_s' \le t \,\}\bigr)\ \text{为真} \Bigr\} \tag{3}$$

其中 $E(\cdot)$ 是把给定的槽位当作命中、其余当作不命中时逻辑式的值；不卡时间窗时 $W = \infty$。时刻与时间窗按双精度比较，$t - t_s'$ 超出 $W$ 不超过 $10^{-9}\,W$ 的命中算在窗内，正好落后一个时间窗的命中因此留在窗内。式 (3) 没有解的事例不记录。数字化前的模拟电缆延时已经包含在数字波形中，此处只加数字化后的触发电缆延时；`cable_delay_ns` 只改变符合判定（可改变记录哪些事例及 `trigger_time`），不改变单槽位过阈集合（`slot_event`）、数字波形采样值或下游重建时刻。逻辑式的写法见[触发组件](../components/trigger.md#符合条件)。

### 噪声窗的条件触发（离散 $1/K$）

`conditional.py` 估计纯噪声窗在固定电平 $L$ 上被边沿触发的小概率。在理想实数模型下，码经式 (1) 的边沿穿越 $L$ 对应 $Z = sX$（上升沿 $s = +1$，下降沿 $s = -1$）越过名义等效模拟阈值 $u$（上升沿为 $Z \ge u$，下降沿因目标码上界属于下一个码而为严格 $Z > u$，连续非退化模型下单点等号概率为零）：

$$u = \begin{cases} V_{\text{off}} + (c - 2^{N-1})\,\text{LSB}, & \text{上升沿，}c = \min\{c : \hat V_c \ge L\} \\ -\bigl[V_{\text{off}} + (c + 1 - 2^{N-1})\,\text{LSB}\bigr], & \text{下降沿，}c = \max\{c : \hat V_c \le L\} \end{cases} \tag{5}$$

其中 $\hat V_c$ 是码 $c$ 的中点（[数字化器](digitizer.md#量化)式 (5)），$c$ 在码中点上二分求得（`code_level`，与 `core/analysis/pairs.py` 的 `code_level` 逐值相同；触发层不能导入分析层，故另写一份）。两种取法与式 (1) 的等号一致：上升沿要求前一点 $< L$、当前点 $\ge L$，下降沿要求前一点 $> L$、当前点 $\le L$。上升沿要求 $0 < c \le 2^N - 1$，下降沿要求 $0 \le c < 2^N - 1$，否则没有一对码能越过 $L$，永远不触发，$u$ 为空：电平越出轨限，或落在轨内但端码中点以外的半码区间，或上升沿的 $L$ 正好落在最低码中点上、下降沿的 $L$ 正好落在最高码中点上（上升沿落在最高码中点、下降沿落在最低码中点仍可触发）。

式 (5) 是实数运算下的名义分界，与分析层一致。真实 `quantize` 先裁剪，再做浮点减法、除法和 `floor`，与式 (5) 不能逐点互逆：分界附近个别样点的码与 $Z_i \ge u$ 的判断相反，触发窗可能 $K = 0$，被条件抽样漏掉。抽样因此不用名义值，而用 `_quantized_analog_threshold` 求的实际浮点谓词分界 $u_q$：在按序排列的双精度数上二分至多 64 步，求真实 `quantize`、`to_volts` 把样点量化到触发侧（上升沿码中点 $\ge L$，下降沿码中点 $\le L$）的最小 $Z$。两侧判断对 $Z$ 单调，所以 $Z_i \ge u_q$ 与“码在触发侧”逐点等价，每个触发窗都有 $K \ge 1$。$u_q$ 与式 (5) 只差浮点舍入，下文的截断、$S$ 和 $K$ 都用它，`analog_threshold_V` 返回的也是它。噪声与量化减法在 $-V_{\text{off}}$ 处的浮点间距同量级时差别才显著：偏置 $-0.01\ \text{V}$ 下减法在 $0.01\ \text{V}$ 处的半间距为 $h = 8.7 \times 10^{-19}\ \text{V}$，当 $\sigma = h$、两点窗、0 V 上升沿时，真实分界 $u_q$ 约在 $-1\sigma$，名义分界 0 会漏掉约 80% 的触发。

边沿触发要求窗内至少有一点 $Z_i \ge u_q$，即 $K \ge 1$，所以以 $u_q$ 按[数字化器](digitizer.md#纯噪声窗的条件抽样离散-1k)式 (9) 抽条件窗，量化、换回电压，用真实的 `first_crossing` 判边沿；第 $m$ 个窗触发记 $\mathbf{1}_m$，

$$\hat P_{\text{trig}} = \frac{1}{M}\sum_{m=1}^{M} w_m \mathbf{1}_m,\qquad \widehat{\text{SE}} = \frac{s_y}{\sqrt{M}},\qquad y_m = w_m \mathbf{1}_m \tag{6}$$

$s_y$ 为 $y_m$ 的样本标准差（$M = 1$ 时为 NaN）。入口按 $S$ 乘无量纲 $\mathbf{1}_m/K_m$ 的均值和标准误求式 (6)，避免小 $S$ 下中间平方提前下溢；当最终乘积接近或小于最小正双精度数 $m = 2^{-1074}$ 时，按最近偶数舍入（且 $S$ 与无量纲因子分步舍入），落在 $(m/2, m)$ 的值可能舍入为 $m$，落在 $(0, m/2]$ 或经分步舍入后的值仍可能舍入为 0（这是双精度表示限制，非物理零概率）。$w f$ 的均值（`weighted_mean_and_se`）估计的是 $\mathrm{E}[f\,\mathbf{1}\{K > 0\}]$，只对在 $K = 0$ 处为零的 $f$ 等于自由窗的 $\mathrm{E}[f]$。触发及“触发并重建选中”等触发之后的指示函数都满足这个条件（每个触发窗 $K \ge 1$），所以式 (6) 是自由窗触发概率的无偏估计；常数 $f = 1$ 不满足，它的加权均值是 $P(K > 0)$，不是 1。触发窗上某量的条件均值 $\mathrm{E}[f \mid \text{触发}]$ 是两个这样均值之比 $\sum w f / \sum w$（`weighted_conditional_mean`），只是一致估计，有限样本下不是无偏的，两者不能混用。触发窗上的条件均值要传 `trigger_weights`，而不是 `envelope_weights`；`trigger_times_s` 在未触发处为 NaN，求平均触发时刻前先只取触发窗。

入口 `sample_conditional_triggered_noise` 默认 `enabled=False`、`range_from="waveforms"`，按以下顺序检查，不符即报错：`enabled` 不是 `True` 本身（字符串 `"False"`、`1` 等都拒绝）；不是量程来自配置的真实示波器（理想示波器、`range_from` 不是 `"config"`、`full_scale_V` 或 `offset_V` 为空、两轨不有限或不分居 `offset_V` 两侧，或带宽与响应不合法：`response = "none"` 时 `bandwidth_GHz` 必须为空，其余已知响应须给正有限实数 `bandwidth_GHz`，见[数字化器](digitizer.md#纯噪声窗的条件抽样离散-1k)的适用边界）；`level_V` 为空（式 (4) 的自动 $5\sigma$ 电平由所采波形定，同样有循环依赖，不支持）或不是有限实数；`slope` 不是 `"rising"`/`"falling"`、`bins` 不是不小于 2 的整数、`period_s` 不是正有限实数、`n_draws` 不是正整数、`t0_s` 不是有限实数，或 `frequencies_hz`/`density` 含布尔、复数、时间差、掩码缺失项或不合法的谱/响应配置。布尔值与时间差均不当作数值。完整谱与响应校验在判断无交叉空批之前执行；$u_q$ 为空时不积分也不抽窗，返回 0 行的空批：码形状为 $(0, n)$，各逐窗数组长 0，概率与标准误为 0，$S$ 为 0。

在 4638672 的 $6\ \text{GHz}$ 谱（$16\ \text{GS/s}$、$\sigma = 2.598\ \text{mV}$、$n = 64$）与固定标定（10 位、$\text{LSB} = 39.0625\ \mu\text{V}$、$V_{\text{off}} = -10\ \text{mV}$）上，下降沿 $L = -3\sigma$、重建幅度阈值 $8\ \text{mV}$（前 16 点基线，正式 `event_table`）：自由 20000 窗的“触发并重建选中”概率为 $0.0404 \pm 0.0014$，条件 2500 窗为 $0.0393 \pm 0.0007$（$z = -0.69$）；自由窗触发而 $K = 0$ 的 0 个，量化与模拟越阈判断不一致的 0 个。上升沿 $3.5\sigma$、下降沿 $4\sigma$、$5\sigma$ 的条件估计都落在离散精确界的 4 倍标准误之内。

## 算法

1. **读入**：数字波形文件和触发条件。触发条件里的通道超出 `electrodes` 时报错。边沿触发留空的触发沿取信源电极的 `pulse_edge`，留空的电平按式 (4) 定；符合触发留空或按槽位字典留空的 `slope`、`level_V` 按各槽位自身的 `pulse_edge` 与脉冲前样点分别解析。量程来自配置（`range_from = "config"`）或该极性方向有样点削顶在轨上（见[数字化器](digitizer.md#量程由波形定)）时，电平（写明的或按式 (4) 定出的）超出该槽位文件能表示的电压区间（`rails_V`，见[数字化器](digitizer.md)）报错，写明槽位、给定值和区间；量程来自波形（`range_from = "waveforms"`）且该极性方向没有样点削顶在轨上时，波形本身未达到设定电平只使该分片记 0 触发，不报错。
2. **逐事例判断**：示波器的触发条件：用到的通道在该事例没有数字波形时，这个事例不记录；否则取这些通道的电压（真实数字化器把码换回电压，理想数字化器直接用存下的电压），按边沿或码型求触发时刻，求不出来就不记录。全通模式记录每个存了非纯噪声电极的事例，触发时刻写 `NaN`。独立触发设备：对各槽位的数字波形求本地命中时刻 $t_s$，加上各自的触发电缆延时 $\tau_{\text{trig},s}$ 得到到达时刻 $t_s' = t_s + \tau_{\text{trig},s}$，按式 (3) 求触发时刻；在该事例没有数字波形的槽位不命中，整个数字波形文件都没有的槽位（上游在这个位置没留下波形）在所有事例里都不命中。
3. **写出**：被记录事例的事例号和触发时刻交给触发环节写进 `trigger.h5`。

## 软件实现

### 模块与函数分工

- `__init__.py`：包文档字符串。
- `conditions.py`：`TriggerConditions`，由 `trigger` 段的 `mode`、`source`、`slope`、`level_V`、`channels` 建成，边沿触发的 `slope`、`level_V` 可以留空；缺键、多键或取值不合法时报错。
- `level.py`：式 (4)；脉冲前样点数由 `core/digitizer` 的 `bandwidth.py` 中的 `samples_before_pulse` 给出。
- `coincidence.py`：逻辑式的解析和求值、式 (3)，以及支持 `null` 和按槽位字典的 `slope`、`level_V` 与可选 `cable_delay_ns` 解析。
- `crossing.py`：式 (1) 与按电平分段。
- `conditional.py`：式 (5)、(6)：`code_level`、抽样分界 `_quantized_analog_threshold`、`weighted_mean_and_se`、`weighted_conditional_mean` 与显式开关入口 `sample_conditional_triggered_noise`（返回冻结的 `ConditionalTriggerBatch`：`level_V`、`slope`、`analog_threshold_V`（$u_q$）、`expected_exceedances`（$S$）、`codes`、`exceedance_counts`、`envelope_weights`、`triggered`、`trigger_times_s`（未触发为 NaN）、`trigger_weights`、`trigger_probability`、`trigger_probability_se`）；默认不被触发环节调用。
- `job.py`：`write_triggered`（示波器的触发：先定好留空的触发沿和电平，再判边沿或式 (2)，返回用的触发沿、电平、它们的来源和信源电极的 `pulse_edge`）、`write_coincidence`（独立触发设备：按槽位解析留空或字典形式的 `slope`、`level_V` 与 `cable_delay_ns`，把各槽位触发电缆延时加到本地命中时刻后按式 (3) 一次判读所有槽位的文件）与 `slot_hit_events(digitizer_path, settings, slot)`（与 `write_coincidence` 共享同一套单槽位解析与过阈判定，直接从单个槽位的 `digitizer.<slot>.h5` 返回过阈事例号集合，供独立符合触发设备下的惰性预筛使用），一个作业从数字波形文件到 `trigger.h5`。
- `draw.py`：本环节的图。

## 接口

### 设置

示波器的触发条件是 `trigger` 段的键，见[触发环节的设置](../stages/trigger.md#设置)；独立触发设备的键见[触发组件](../components/trigger.md#键的含义)。

### 输入

`digitizer` 节点的 `digitizer.h5`（多位置实验为各位置的 `digitizer.<位置>.h5`，一个位置是一个槽位），格式见[数字化器](digitizer.md)的“输出”一节。

### 输出：`trigger.h5`

多位置实验里每个位置一个 `trigger.<位置>.h5`。

| 类别 | 名称 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| 属性 | `events_seen` | 整数 | 个 | `digitizer.h5` 里的事例总数；独立触发设备为各槽位文件里出现过的事例号的个数 |
| 属性 | `mode` | 字符串 | 无 | 示波器触发写 `"edge"`、`"pattern"` 或 `"all"`；独立触发设备写 `"coincidence"` |
| 属性 | `source` | 字符串 | 无 | 边沿触发的信源通道，示波器其余模式为空字符串；示波器触发写 |
| 属性 | `slope` | 字符串 | 无 | 边沿触发或独立触发设备实际用的触发沿；码型和全通不写 |
| 属性 | `level_V` | 浮点数 | $\text{V}$ | 边沿触发或独立触发设备本槽位实际用的电平，未定时为 NaN |
| 属性 | `slope_from` | 字符串 | 无 | `"config"` 或 `"pulse_edge"`；只有边沿触发写 |
| 属性 | `level_from` | 字符串 | 无 | `"config"`、`"waveforms"`，或没有波形时的 `"none"`；只有边沿触发写 |
| 属性 | `require` | 字符串 | 无 | 独立触发设备的符合逻辑式；只有独立触发设备写 |
| 属性 | `coincidence_window_s` | 浮点数 | $\text{s}$ | 独立触发设备的符合时间窗，不卡时间时为 NaN；只有独立触发设备写 |
| 属性 | `cable_delay_s` | 浮点数 | $\text{s}$ | 独立触发设备本槽位的触发电缆传播延时（省略或 `null` 时为 `0.0`）；只有独立触发设备写 |
| 属性 | `slots` | 字符串数组 | 无 | 独立触发设备覆盖的全部槽位名；只有独立触发设备写 |
| 数据集 | `event` | `(recorded,)`, `int64` | 无 | 被记录事例的事例号 |
| 数据集 | `trigger_time` | `(recorded,)`, `float64` | $\text{s}$ | 被记录事例的触发时刻 |
| 数据集 | `seen_event` | `(events_seen,)`, `int64` | 无 | 触发前全部见过事例的事例号；只有独立触发设备写 |
| 数据集 | `slot_event` | `(slot_hits,)`, `int64` | 无 | 本槽位单触发通过的事例号；只有独立触发设备写 |
| 数据集 | `coincidence_event` | `(coinc,)`, `int64` | 无 | 全部槽位在符合时间窗内同时触发的事例号；只有独立触发设备写 |

下游按 `event` 从 `digitizer.h5` 读出被记录事例的数字波形。

### 绘图输出

`trigger_amplitude`：每个节点一张（`all` 模式不画；触发用到的通道在节点的所有事例里都没有波形时也不画），触发用到的每个通道（独立触发设备为每个槽位）一幅。横轴是幅度（$\text{mV}$）：该通道换回的电压朝触发方向的极值（下降沿或 `"low"` 取最小值，上升沿或 `"high"` 取最大值；槽位取各电极里最朝触发方向的一个），被记录与被丢弃的事例各一条直方图，触发电平画成黑色虚线，图例写 `level <电平> mV`（电平未定的槽位，即没有文件或没有波形的槽位，不画虚线，分格只用有限值；[analysis](../stages/analysis.md#绘图输出) 合并各作业时电平可有多个：相同画一条虚线，不同则把最低到最高涂成灰带，图例写 `level <最低> to <最高> mV`）；两条直方图共用同一组格，计数轴写 `Events`，线性轴，只有整数刻度。样式、文件名和存放位置见[出图](../supports/figures.md)。
