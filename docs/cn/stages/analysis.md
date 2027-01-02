# 统计分析环节（`stages/analysis`）

`src/raser/stages/analysis.py` 是仿真链的第八个环节，命令是 `raser analysis`（短别名 `raser ana`），由[命令行接口（`raser`）](../cli.md)分发。它读取同一扫描点上[能量沉积环节（`stages/deposit`）](deposit.md)、[载流子输运与感应电流环节（`stages/current`）](current.md)、[电子学读出环节（`stages/readout`）](readout.md)与[事件重建环节（`stages/reconstruction`）](reconstruction.md)的节点，调用[统计分析（`core/analysis`）](../core/analysis.md)计算电荷收集效率、能量分辨率估计量、脉冲时间分辨、基于作业级事件表的朗道拟合、分箱定时高斯拟合、多电极团簇大小统计，以及多电极条形器件的一维重心、空间残差、Turchetta $\eta$ 位置修正与二维 $\eta$ 校准图。每个扫描点的结果是一个 `analysis` 节点，不扫描时通过 `analysis/` 查看，扫描时通过 `points/<点名>/analysis/` 查看；跨扫描点的汇总表和趋势图写在 `<实验文件夹>/analysis/` 下。结果的存放方式见[架构总纲](../architecture.md#结果)。

## 行为

### 双道时间差拟合与逐事例表

`raser analysis` 与其他环节共用[实验选择规则](README.md#环节命令)。`analysis` 本身按扫描点跨全部种子汇总、没有随机种子，也不设单独的 `--refit` 开关。上游已完成时（例如跑完 `raser timeres` 或 `raser reconstruction` 后，不论此前使用单个、随机或多个种子），直接运行 `raser analysis ./timeres`（无需 `-s` 或 `--seed`）即可只执行第 8 环节，汇总当前 `config.json` 对应的全部已完成作业并刷新视图，不会新抽随机种子或重跑上游。若上游作业变化、分析格式或拟合版本升级（例如本版的 `single_trigger_counts=1` 与 `coincidence_fit=2`），或（在声明了 `analysis` 设置的实验中，如 `cflm`、`hbf`、`telescope`；`signal` 与 `timeres` 不声明该段键，须保持 `{}`）`config.json` 的 `analysis` 段变化，节点指纹随之改变，程序自动重新拟合并写出新的 `analysis` 节点、保留旧节点；指纹完全相同时与前 7 环节一样复用已有节点。若当前 `config.json` 存在未算完上游的扫描点（且实验已有历史运行），或存在不早于最新匹配完成运行的活跃运行尚未写出 `points.json`、或对当前 `config.json` 任一扫描点（含更宽扫描中的对应点）仍有未完成上游作业，未传作业选项时程序报错提示，不会混入半完成批次或静默新抽种子重跑上游（针对其他无关配置的已完成或未完成运行不阻止当前已完整配置的分析）；无运行历史的实验目录或显式传入 `-s`/`--seed`/`-b`/`-mem`（例如 `raser analysis ./timeres -s 3 --seed 1`）时按整链补算缺失上游。对于恰好包含 `dut` 和 `ref` 的单点，分析时就会拟合双道时间差，并将拟合图、逐事例表 `pair_events.csv` 和汇总表写入 `analysis/plots/`。扫描时，各点的结果位于 `points/<点名>/analysis/plots/`。

程序按作业号和事例号核对 `trigger_stages.h5` 中的符合与记录清单、两道的 `events.*.h5` 及原有计数。`pair_events.csv` 逐条列出记录、双道选中、沉积分类和时间差（ps）。任一道缺少选中记录时，程序保留该行，并将 `class` 留空。双道都选中且有有效时间差才进入拟合。寻找主峰和拟合都不使用 S/B 标签。`fit_rounds.csv` 的 `low_ps` 和 `high_ps` 是本轮实际使用的双道时间差下限和上限（ps），两端都计入。表中分列本轮的 S、B 数量、试算宽度、相对变化和停止原因。未能拟合的轮次保留窗口与事例数，试算宽度留空。两道独立触发时，逐事例表列出任一道记录的事例。没有配置触发器时，逐事例表只列出至少一道选中的事例，`coincidence` 留空。

在 `pair_events.csv` 中，`coincidence=1` 表示两道通过符合，`both_selected=1` 表示两道都通过重建筛选。两道都有正能量沉积时，`class=S`。筛选双道选中的背景时，使用 `both_selected=1` 且 `class=B`，表示至少一道没有正能量沉积。`dut_noise_only` 和 `ref_noise_only` 分别记录波形是否只有噪声，不影响沉积分类。`CFD70_in_fit` 为 1 表示事例进入 CFD 70% 末轮窗口，0 表示有有效时间差但在窗口外。该方法没有收敛或该事例缺少有效时间差时留空。图例中每类的前一个数是末轮计数，后一个数是输入计数。重绘旧结果不会重建缺失的逐轮历史。

### 从已有结果重新绘图

`raser analysis --draw TARGET` 只重绘已保存的拟合并导出表格。`TARGET` 可以是实验目录、已完成的分析节点或指向节点的软链接。对于单点，程序读取 `node.json`、`result.json`、`events.dut.h5` 和 `events.ref.h5`。包含逐事例表的节点还需 `trigger_stages.h5`，程序按作业号和事例号核对触发与选中记录。旧节点按原有统计重绘。程序不执行仿真、重建或拟合。默认更新节点 `plots/` 下的同名文件，只有重绘时可以用 `--plot-dir DIR` 另存。缺少必需文件或事例数不一致时，程序报错并保留原图。

单点的 `pair_time_difference_dut_ref`（PNG 和 PDF）显示两道均选中且定时有效的事例。每道的 `truth` 是最早一次正能量沉积的时刻，没有正沉积时为 `NaN`。两道的 `truth` 都有效时计为 S，否则计为 B。横轴覆盖 S+B 末轮拟合窗口。直方图按 S 和 B 堆叠，橙色短线标出每个 B 的时间差，黑线表示该窗口的 S+B 截断高斯拟合。`fit_counts.csv` 分列输入和末轮的 S、B 数量。末轮包含窗口两端，合计须与 `window_events` 一致。

单点和扫描都输出以下三张表。缺失的数值留空。输出目录不得为空字符串，也不能直接指定含 `node.json` 的节点根目录。

- `selection.csv` 按本通道有无正沉积统计数字化、触发记录、单道选中、双道均选中的 S 和 B。`single_trigger` 统计符合前本通道的实际触发次数。S 表示本通道有正能量沉积，B 表示本通道没有正能量沉积。即使数字化波形只有噪声，只要本通道有正沉积，仍然计入 S。经过预筛的通道只统计参与触发判断的窗口。当 `trigger_mode=coincidence` 且 `require=all` 时，`recorded` 表示通过双道符合触发的窗口。单道选中不保证另一道也选中。
  程序按作业号和事例号核对触发清单与沉积记录，在 `result.json` 的 `trigger_stages.single_trigger.<槽位>` 中保存 `S` 和 `B`，两者之和等于 `events`。旧节点没有这两项时，重绘时这两列留空。要获得分类并按当前版本重新拟合，请保留上游数据，直接对实验目录运行 `raser analysis ./timeres`（无需指定 `-s` 或 `--seed`）。若已有历史运行但上游节点缺失或不匹配当前配置，不传作业选项时程序会报错提醒，需先补齐上游或带原 `-s`、`--seed` 重跑上游。
  若需按原运行补跑缺失上游，可从 `timeres/runs/default/seed_1/run.json` 中的 `jobs` 和 `seed` 查看作业数和种子。在 `timeres` 目录中，按以下步骤核对 DUT 的假触发。
  1. 在 `analysis/plots/selection.csv` 中找到 `channel=dut`、`stage=single_trigger` 的一行，`B` 就是符合前 DUT 的假触发数。
  2. 执行 `h5dump -d /single_trigger/dut analysis/trigger_stages.h5` 查看每次触发的分析作业号和事例号。将 `analysis/node.json` 的 `inputs.jobs` 中各组的 `deposit` 节点号按字典序升序排列，从 0 开始编号。这个编号可能与提交时的作业号、JSON 中的顺序都不同。
  3. 在 `nodes/deposit/<节点号>/deposit.h5` 中按 `event` 找到该事例。前面各事例的 `count` 之和是第一步的下标（从 0 开始），本事例的 `count` 是步数。其中只要有一步满足 `detector=dut` 且 `e > 0`，这次触发就计入 S。
- `event_rates.csv` 分列单道和符合事例率。若 `timeres` [先用被测道预筛](../bench/timeres.md#惰性预筛)，参考道只处理被测道触发的窗口，无法计算参考道独立的 S 率。
- `timing_resolution.csv` 列出各定时方法的单道真值残差及双道时间差的核心宽度、误差、拟合窗口和迭代轮数。双道分别列出 S、B 和 S+B。没有拟合时保留错误原因。

对于阈值扫描，`raser analysis --draw scan/analysis` 按 `across` 节点保存的清单读取各点。独立保存的多个分析节点也可以放在同一目录下，使用 `raser analysis --draw scan`。此时程序读取目录下的全部直接子目录或节点链接，忽略没有节点的 `plots/` 和指定的图片输出目录。扫描只需各点的 `node.json` 和 `result.json`，只输出上述三张汇总表。各点必须共用沉积节点和两道的数字化节点，预筛选方向与跳过的窗口数也须相同。如果预筛选使参考道数字化节点随被测道电平变化，单个节点仍可绘图，程序拒绝将这些节点合并为一次阈值扫描。触发方式为 `coincidence`，`require` 为 `all`，符合时间窗、参考道电平和重建设置保持相同。每个点的被测道触发电平必须唯一，表中按被测道的实际触发电平（mV）升序排列。

### 运行

`raser analysis [路径]` 在当前文件夹或给定路径的实验上执行 `analysis`。上游已完成时，省略 `-s`、`--seed`、`-b`、`-mem` 直接汇总已有已完成作业；空实验目录或显式传入作业选项时按链补算缺失上游。`raser signal` 等测试命令跑完整条链，`analysis` 是最后一步。

下面的例子先用 `raser new --from HPK-Si-PiN ./my-PiN` 复制示例，把副本 `config.json` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`，每点跑 `2` 个作业；再单独重跑一次统计分析（无需再给 `-s` 与 `--seed`）：

```bash
raser signal my-PiN -s 2 --seed 1
raser analysis ./my-PiN/signal
```

实验文件夹是 `./my-PiN/signal`。第二条命令识别各点已完成的上游并直接运行第 8 环节，不新抽随机种子、不重跑前 7 个环节；`analysis` 节点指纹相同时直接复用，上游作业、格式号或（在声明了 `analysis` 设置的实验中）`analysis` 段变化时生成新节点并原子切换视图。若实验尚无运行历史，直接执行 `raser analysis ./my-PiN/signal` 也会按链补算上游（随机选主种子）；需要指定种子或向已有实验追加新种子作业时，传入 `-s` 与 `--seed`（如 `raser analysis ./my-PiN/signal -s 2 --seed 2`）。每个点写完后打印它的 `result.json` 路径；样本不足时，先打印缺了哪项结果及原因。

### 单点统计与分布图

每个扫描点汇总测的是同一件事的全部已完成作业，不论种子、每个作业的事例数和 `plots`，规则见[片与重跑](../lifecycle/slices.md)。程序先算有对进入漂移（`sensitive_pairs > 0`）的事例的电荷收集效率（这样的事例不少于 `2` 个时画出 `efficiency.png`、`efficiency.pdf`）。再从各选中事例的团簇种子电极读取定时量与最早沉积时刻 `truth`，写入 `events.h5`，选中事例不少于 `2` 个时画出 `amplitude.png`、`amplitude.pdf`，单事例不画几乎空白的统计直方图。最后对 `ToA`、`CoG` 与各 `CFD*` 通道计算 `time - truth` 的核心宽度，画出 `time_difference` 与 `resolution_of_fraction`，各有 `.png`、`.pdf`。

样本不足时作业照常完成：效率不足 `2` 个事例、全点 `0` 事例，或任一时间通道有效样本不足 `20` 个，原因写进 `result.json` 对应的 `error` 字段，相应的图跳过。某个作业在 `deposit` 里录得 `0` 个事例时，它的下游环节随之跳过，统计时也跳过它。

每个点还对收集电荷与读出幅度各算两个能量分辨率估计量（式见[统计分析](../core/analysis.md#能量分辨率估计量)），写入 `result.json` 的 `energy_resolution`：全体样本的 FWHM/均值 `resolution`，和只取中位数 ± 5 σ_MAD 以内核心样本的 FWHM/均值 `core_resolution`，其中 σ_MAD = 1.4826 × 中位绝对偏差，系数 `5` 无出处。收集电荷取全部记录事例各电极净电荷代数和的绝对值：事例取重建表里的全部行（被 `trigger` 记录的事例，不论是否 `selected`），电荷取自电流文件，不用重建出的幅度、定时等特征；读出幅度取选中事例的 `amplitude`，已扣基线，且只含不低于幅度阈值的事例，分布在下端被阈值截去。样本不足 `2` 个，或过半样本等于中位数使核心无法确定时，该量只写 `events` 与 `error`，不影响其余结果，也不进入点结束时打印的缺项说明。每点还把全部记录事例在灵敏层内的沉积能量（各沉积步 `e` 之和）的事例数、平均值与样本标准差（`ddof=1`，$\text{MeV}$）写入 `result.json` 的 `deposited_energy`；事例不足 `2` 个时只写 `events` 与 `error`。

加噪声的点还把每个读出电极的[等效噪声电荷](../core/readout.md#等效噪声电荷)（ENC，瞬间注入，电子数）按电极名写入 `result.json` 的 `equivalent_noise_charge`。程序根据电路响应和噪声谱计算注入 ENC，即使没有事例通过触发，分析也能读取文件中的 `enc_injection`。同一点的作业只有记录窗长不同，窗在脉冲到峰之前结束时 ENC 偏高，所以有多个作业时取其中最小的。各事例自己的 ENC 仍在 `readout.h5` 的 `enc` 里，这里不汇总。重算本环节因此要用到各作业的 `readout.h5`，记录了事例的作业缺这个文件时报错。以前算过的实验再跑时，本环节和跨点汇总重算，场、沉积和电流照常复用；`readout` 节点的[格式版本](../lifecycle/slices.md)早于 `8` 的，文件里没有 ENC，`readout` 及其下游也重算。

对于成排的读出条，`result.json` 中的 `strip_capacitance_pF` 记录读出电路实际使用的电容，单位为 pF。`total` 按电极名给出单条总电容，已包含条间电容。`nearest_neighbour` 是一对相邻条之间的电容。对于左右各有一根邻条且两侧耦合相同的条，两侧最近邻电容之和是该值的两倍。`ac_coupling` 是单条收集电极与其读出端之间的交流耦合电容。即使关闭噪声或没有事例通过触发，只要读出文件记录了条形行的电路，仍可查看这些值。

每点另直接从事件表及上游文件读取列调用[统计分析](../core/analysis.md#波形统计量与位置校准)的 `waveform_stats`，不再经 `InputWaveform` 逐事例重扫波形：对记录事例收集电荷 `charge`（$\text{fC}$）及选中事例的主瓣积分面积 `area`（$\text{mV}\cdot\text{ns}$）、读出幅度 `amplitude`（$\text{mV}$，多电极取团簇成员之和）与过阈时间 `ToT`（$\text{ns}$，团簇成员之和）做 `100` 箱朗道拟合，写入 `result.json` 的 `landau` 并画出 `landau_charge`、`landau_area`、`landau_amplitude`、`landau_tot`；对 `ToA`、`CoG` 与 `CFD*` 的 `time - truth` 做分箱 ROOT 高斯拟合，写入 `timing.binned_times` 并画出 `binned_time_difference`；多电极器件画出团簇大小直方图 `cluster_size` 并写 `clusters`。朗道拟合不设样本数下限，优化成功即写 `mpv`、`xi` 及各自误差并在图上画拟合曲线，不按误差大小取舍；没有尝试或没有成功时写 `error`，图上只留分布；两种情况都写诊断量（见[统计分析](../core/analysis.md#波形统计量与位置校准)）；分箱高斯拟合有效样本不足 `20` 个、零展宽或拟合失败时，该子项只写 `events` 与 `error` 并跳过对应图。多电极条形器件（`device.is_strip` 且不少于 `2` 根读出条）联立 `deposit.h5` 的能量加权（激光 `e == 0` 时取 `pairs` 加权）真值横坐标与读出条中心坐标（[统计分析](../core/analysis.md#波形统计量与位置校准)式 (11a)–(11b)），对 `amplitude`、`area`、`ToT` 三种权重画出每条 `10` 子箱的一维重心分布 `gravity_center_<权重>`、重心空间残差高斯拟合 `gravity_center_error_<权重>`、Turchetta $\eta$ 修正后残差高斯拟合 `eta_corrected_error_<权重>`（写入 `spatial_resolution`，修正子项标 `in_sample: true`；真值不足 `5` 个相异偏移组、圆周覆盖弧长不足 `0.5` 条距或重建中心无单元内展宽时不作修正并写原因）及等间距条的二维 $\eta$ 位置校准图 `eta_calibration_<权重>`，各图均有 `.png`、`.pdf`、`.root`，文件名里的 `ToT` 写作 `tot`。

多位置实验按每个位置的沉积真值区分 **S** 和 **B**。该位置有正能量沉积步就是 S，否则就是 B；槽位的能量范围（`hits_slot`）只决定这个事例在该位置有没有 `current` 记录，不改 S/B。`digitizer` 的 `noise_only` 描述电极波形。有沉积但没有载流子进入漂移区时，波形可以全是噪声，这个窗仍是 S。`positions.<槽位>.timing.windows` 以数字化器在该位置写出的全部窗为分母，按 S、B 分别给 `windows`、`triggered`（触发记录了的）、`selected`（重建选中的）和 `unselected`（其余，含未触发的）；该位置一个窗也没触发时这些计数照写，`events.<位置>.h5` 写成各列长度为 `0` 的空表，顶层 `timing` 照算。选中 S 的 `truth` 取本位置正能量沉积步的最早时刻，B 的 `truth` 为 `NaN`。

顶层 `timing` 按作业与事例号取所有位置 `selected` 的交集。`<槽位>.signal` 和 `<槽位>.noise_only` 分别统计配对中该位置的 S 和 B。`differences.<a>-<b>` 对每个定时通道按位置名顺序计算 $t_a-t_b$ 的 `S`（全部位置命中）、`B`（至少一处未命中）和 `S+B`（全部配对）三组核心宽度、`sigma68` 和拟合误差。`dut-ref` 使用上述 S+B 拟合图。其他位置对的 `pair_time_difference_<a>_<b>` 叠加三组直方图，S 的曲线按末轮窗内事例数归一化。无有效时间差时标注 `no timing value`。

B 的事例率由噪声谱算出：纯噪声窗要被本位置的触发记下、又被重建选中，概率按离散采样的上穿概率合成；相邻两采样的相关系数与基线均值的标准差按每个窗的长度取数字化文件 `noise_count`、`noise_correlation`、`noise_baseline_rms_V` 里那一行，触发取 `trigger.<位置>.h5` 的 `mode`、`source`、`slope`、`level_V`（缺一项，或理想数字化器的 `bits`、`lsb_V`、`offset_V` 不是 0、NaN、NaN，或信源通道超出电极数，都报错），期望的假 hit 数与实际数并列写在 `timing.false_hits.<槽位>`，式子见[统计分析（`core/analysis`）](../core/analysis.md#噪声假-hit)。

在上面的例子中（每点 `2` 个作业、共 `100` 个事例），两个点的 `result.json` 关键结果如下；这些数字是收集效率分母仍取全部对数 `pairs` 时的历史结果，现在的分母 `sensitive_pairs` 下效率会变高、样本可能少几个事例：

- `200 V`（`./my-PiN/signal/points/voltage_200/analysis/result.json`）：全部 `100` 个事例的电荷收集效率 `mean = 0.9341`（`0.9340594905887982`）、`mean_error = 0.01479`、`spread = 0.1479`；其中 `98` 个由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5`，这 `98` 个里找到不低于 `10 mV` 幅度阈值的团簇种子的选中事例 `65` 个（`polarity = -1.0`），`ToA` 经 `3` 轮迭代在窗口内保留 `55` 个事例得 `sigma = 96.41 ps`（`9.6413e-11 s`）、`sigma68 = 92.90 ps`，`CFD30` 得 `sigma = 41.49 ps`、`sigma68 = 33.18 ps`。
- `100 V`（`./my-PiN/signal/points/voltage_100/analysis/result.json`）：`100` 个事例的收集效率 `mean = 0.9261`（`0.92611169437806`）、`mean_error = 0.01754`、`spread = 0.1754`；选中事例 `60` 个，`CFD30` 得 `sigma = 50.80 ps`、`sigma68 = 47.22 ps`。

`200 V` 点的三张分布图如下，是 `./my-PiN/signal/points/voltage_200/analysis/plots/` 里的 `efficiency.png`、`amplitude.png` 和 `time_difference.png`：

![HPK-Si-PiN 电荷收集效率分布](../../images/analysis/efficiency-HPK-Si-PiN.png)

`200 V` 下 `100` 个事例的电荷收集效率分布直方图，虚线标出平均收集效率 `0.9341`。

![HPK-Si-PiN 脉冲幅度分布](../../images/analysis/amplitude-HPK-Si-PiN.png)

`200 V` 下 `65` 个选中事例（被 `trigger` 记录且团簇种子幅度不低于 `10 mV`）的脉冲幅度分布直方图，虚线标出幅度阈值；图例 `65 of 98 events` 中 `65` 是选中数，`98` 是 `100` 个事例中由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5` 的事例数。

![HPK-Si-PiN 时间差分布与截断高斯拟合](../../images/analysis/time-difference-HPK-Si-PiN.png)

`200 V` 下 `ToA`、`CoG` 与 `CFD10`–`CFD90` 相对 `truth` 的时间差分布、拟合窗口阴影与截断高斯拟合曲线。

### 跨扫描点汇总与趋势图

有结果的扫描点多于 `1` 个时，程序在跨点的 `across` 节点 `nodes/across/<节点号>/` 里写出 `points.json`，这一代视图里的 `analysis` 链到它，最近一次完整运行的经固定软链接 `<实验文件夹>/analysis` 查看。它只保留各点之间取值不同的扫描选项，并汇集每点的效率与时间分辨。取值不同的扫描选项恰好只有 `1` 个、且取值都是非布尔数值时，再按该变量升序画出左右双图 `plots/trend.png`、`plots/trend.pdf`。

上面的例子写出的 `./my-PiN/signal/analysis/points.json` 节选如下（`CoG` 与 `CFD10`–`CFD90` 通道结构与 `ToA` 相同，此处略去）：

```json
[
  {
    "point": "voltage_100",
    "field.voltage": 100,
    "events": 100,
    "efficiency": 0.92611169437806,
    "efficiency_error": 0.017539211110076437,
    "selected": 60,
    "ToA": {
      "sigma68": 1.2887025227254873e-10,
      "sigma": 1.4017925186445982e-10,
      "sigma_error": 2.3932015350134113e-11
    }
  },
  {
    "point": "voltage_200",
    "field.voltage": 200,
    "events": 100,
    "efficiency": 0.9340594905887982,
    "efficiency_error": 0.01479325148371303,
    "selected": 65,
    "ToA": {
      "sigma68": 9.290190663006142e-11,
      "sigma": 9.641324900096915e-11,
      "sigma_error": 1.4197379693951387e-11
    }
  }
]
```

下面另附一次独立运行（用 `raser new --from HPK-Si-PiN ./my-PiN` 复制示例，仅改 `field.voltage` 为 `[100, 200]`、保持默认每点 `1` 个作业 `200` 事例，运行 `raser signal my-PiN --seed 12345`，并非上面 `400` 事例 `--seed 1` 的 `points.json` 节选）得到的 `./my-PiN/signal/analysis/plots/trend.png`：

![HPK-Si-PiN 电荷收集效率与时间分辨随偏压变化](../../images/analysis/trend-HPK-Si-PiN.png)

`100 V` 与 `200 V` 两个偏压点（每点 `200` 事例、`--seed 12345`）的电荷收集效率（左：`0.9423 ± 0.0087` 与 `0.9430 ± 0.0087`）与各 `CFD` 通道时间分辨（右：`CFD30` 为 `44.8 ps` 与 `32.3 ps`；浅灰竖虚线标出真实偏压，各通道在其两侧对称横向错开以缓解误差棒横向叠压）对比图。

在前述 `plots/trend.png` 的触发条件（单一数值扫描变量且多于 `1` 个有结果的点）下，还写出 `plots/energy_resolution.png`、`plots/energy_resolution.pdf`：左图收集电荷、右图读出幅度，各画 `resolution`（黑色圆点实线）与 `core_resolution`（蓝色方点虚线）随扫描变量的变化。前文 `400` 事例示例的 `points.json` 每行也带 `energy_resolution`，节选中未列出。

程序将每个点的 `strip_capacitance_pF` 原样写入 `analysis/points.json` 的对应行，趋势图仍以扫描变量为横轴。各点有 ENC 时，`points.json` 每行带 `equivalent_noise_charge`；同一条件下另写出 `plots/equivalent_noise_charge.png`、`plots/equivalent_noise_charge.pdf`，画各电极的 ENC 随扫描变量的变化。在所有点上都相差不超过千分之一的电极（例如一行条中间的各条）合成一条线。

有结果的扫描点多于 `1` 个时，另写出两张各点叠画的图，一点一条曲线：`plots/currents.png`、`plots/currents.pdf` 是该点全部记录事例的平均感应电流随时间的曲线；`plots/deposited_energy.png`、`plots/deposited_energy.pdf` 是该点全部记录事例在灵敏层内沉积能量的直方图，各点用同一组 `60` 个箱。这两张图不要求变化选项恰有一个数值：曲线名写各点变化选项的取值，变化选项恰有一个且为数值时按它升序、用渐变色。没有记录事例的点没有曲线，所有点都没有时不画这张图。

## 规则

### 节点

默认多位置分析在节点指纹中记录 `single_trigger_counts=1`，恰好包含 `dut` 和 `ref` 的分析还记录 `coincidence_fit=2`，表示双道拟合同时输出逐事例表。`analysis` 节点的其他输入包括 `config.json` 中 `analysis` 段用到的设置值，这个点各作业的切片名和节点号，以及 `result.json` 的格式号 `form`：默认写法单位置点用 `RESULT_FORM`，多位置点用 `POSITIONS_FORM`；应用自带写法时由应用给出格式号与 `settings` 的内容（例如 [cflm](../apps/cflm.md) 用 `form=4`，`settings` 另含固定均值与出处）。指纹相同就复用。上游任一节点变了，或格式号变了，节点号跟着变，`analysis` 重算成新节点，原来的节点留在原处。节点单独加锁，写到一半带 `.part` 后缀，每个写者写自己的一份（见[片与重跑](../lifecycle/slices.md#加锁)）。代码版本和 `node.json` 记录的不一致时只给一条提示，结果照常复用。

### 内置常数

下表列出 `src/raser/stages/analysis.py` 及其调用的 `src/raser/core/analysis/` 统计绘图模块中使用的全部内置常数与写死参数：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `RESULT_FORM` | `17` | 无 | `stages/analysis.py`；`result.json` 的基础格式号，`analysis` 节点的输入之一。格式 `17` 增加 `strip_capacitance_pF`。旧多位置结果使用过 `16`。`15`：新增 `equivalent_noise_charge`，其余各键数值与 `14` 相同，使旧 `14` 及更早节点重算；`14`：边沿触发的每个位置新画合并全部作业的 `trigger_amplitude`（见[绘图输出](#绘图输出)），`result.json` 各键数值与 `13` 相同，使旧 `13` 及更早节点重算；`13`：收集效率纳入无重建表作业的电流文件，程序要求已记录的触发节点提供触发文件，并在零触发时也汇总 `drift_losses`（使旧单位置 `12` 及更早节点重算）；`12`：作业留有逐步漂移记录（`drift_steps.h5`）的点新增 `drift_losses`（各组载流子在漂移路上的损失，按组与深度统计），其中 `loss` 不为 `"none"` 且损失数之和大于 `0` 的点另画图 `drift_loss_depth`（见[绘图输出](#绘图输出)），使旧 `11` 及更早节点均重算，没有记录的点重算出的各键数值与 `11` 相同；`11`：逐像素读出的器件新增 `spatial_resolution`（团簇在 $x$、$y$ 上的残差）与四张像素图，使旧 `10` 及更早节点均重算，其他器件重算出的各键数值与 `10` 相同；`10`：`landau` 各量写 `attempted`、`converged` 与 `diagnostics`，优化成功的拟合都写参数及误差（含 `mpv_error`），不再要求 `20` 个样本，使旧 `9` 及更早节点均重算；`9`：曾按可信度略去部分朗道拟合结果的格式，已撤回，其节点不复用；`8`：在组合版 `7` 之上并入符合触发分析，多位置实验新增三级触发统计 `trigger_stages`、`trigger_stages.h5` 及纯噪声偶然符合率 `noise_and_noise_hz`，使旧 `7` 及更早节点均重算；`7`：组合版，合入 `WaveformStatistics` 朗道拟合 `landau`、分箱定时 `timing.binned_times`、多电极 `clusters`、条形器件 `spatial_resolution` 与多位置 S+B（按正能量沉积判 S/B、`windows` 以全部数字化窗为分母、顶层 `timing` 配对/`false_hits`（`level_V` 以作业下标为键）/`event_rates`）；历史编号 `6`、`5`、`4` 分别曾由旧 S+B 分支或 L42 分支使用；`3`：收集效率的分母是进入漂移的对数，`collection` 有 `left_out`；`2`：恒比定时的键名由 `cfd_label` 给出（`0.201` 为 `"CFD20.1"`）；此前的节点输入里没有格式号，键名是四舍五入的整数百分数（`0.201` 为 `"CFD20"`） |
| `POSITIONS_FORM` | `RESULT_FORM + 1`（`18`） | 无 | 默认的多位置分析按位置记录条电容和沉积能量，`trigger_stages.trigger.level_V` 按作业下标保存（含空作业占位 `None`）。程序重新分析旧版单位置和多位置结果，按新的分析节点号更新跨点表。应用自行指定的 `form` 保持原值 |
| `PICOSECOND` | `1.0e-12` | $\text{s}$ | `core/analysis/plots.py`、`core/analysis/across_points.py`（通过 `figures.UNIT["ps"]`）；将时间差、拟合窗口与时间分辨由 $\text{s}$ 换算为 $\text{ps}$ |
| `MILLIVOLT` | `1.0e-3` | $\text{V}$ | `core/analysis/plots.py`（通过 `figures.UNIT["mV"]`）；将脉冲幅度与幅度阈值由 $\text{V}$ 换算为 $\text{mV}$（`core/analysis/timing.py` 的 `table_setting` 同按 `1.0e-3` 换算为 $\text{mV}$ 并 `round(..., 9)`） |
| `KEV_PER_MEV` | `1.0e3` | $\text{keV}/\text{MeV}$ | `core/analysis/across_points.py`；将沉积能量由 $\text{MeV}$ 换算为 $\text{keV}$ |
| `ENC_ALIKE` | `1e-3` | 无 | `core/analysis/across_points.py`；两个电极的 ENC 在每个点上的相对差都不超过它时，图上合成一条线；只影响画图 |
| `EDGE_SIGN` | `{"rising": 1.0, "falling": -1.0}` | 无 | 导入自 `raser.core.reconstruction.event_table`，在 `core/analysis/timing.py` 的 `event_times` 中将用于取时的种子电极脉冲边沿映射为极性符号 `polarity` |
| 效率最少事例数（字面量） | `2` | 个 | `core/analysis/collection.py` 的 `efficiency_spread`；计算收集效率均值、均值标准误与样本标准差（`ddof=1`）所需的最少事例数 |
| 能量分辨率最少样本数（字面量） | `2` | 个 | `core/analysis/resolution.py` 的 `fwhm_over_mean`；收集电荷与读出幅度的 FWHM/均值所需的最少样本数 |
| `MINIMUM_EVENTS` | `20` | 个 | 定义于 `raser.core.analysis.resolution`，在 `core/analysis/timing.py` 的 `time_widths` 调用 `core_width` 时生效；单通道非 `NaN` 样本数及首轮窗口内样本数下限 |
| 分布图分箱与曲线采样数（字面量） | 效率、幅度与跨点沉积能量直方图 `60` 箱（幅度的 `60` 箱取在幅度与阈值合起来的范围上）；时间差在 `mean ± 8 * sigma` 内 `64` 箱、`200` 个拟合曲线点、最多 `3 × 4` 子图 | 箱 / 点 / 格 | `core/analysis/plots.py`、`core/analysis/across_points.py`；写死在 `draw_efficiencies`、`draw_amplitudes`、`draw_differences`、`write_signals` 中 |
| 图像画幅与分辨率（统一由 `supports/figures` 给出） | 单图 `6 × 4 in`；跨点双图默认 `12 × 4 in`（趋势图超过 `9` 个 `CFD` 通道时按四列图例每行增高 `0.28 in`）；时间差 `3 × 4` 子图 `24 × 12 in`；PNG 均 `200 dpi` | $\text{in}$ / $\text{dpi}$ | `core/analysis/plots.py`、`core/analysis/across_points.py` 通过 `figures.new` 与 `figures.save` 统一设置 |

### 0 事例作业与缺失文件

`stages/analysis.py` 的 `job_file(experiment, nodes, name, *, deposits=None)` 按作业各片的节点号找一个作业 `<name>` 节点里的 `<name>.h5`。文件存在时直接返回。不存在时读取同一作业 `deposit` 节点里的 `deposit.h5`（经 `read_deposits`；调用方已读过时可经 `deposits` 传入，同一作业不必反复解析），统计 `recorded = len(deposits.events)`：

- 当 `recorded == 0` 时，函数返回 `None`。这份作业仍参与扫描点统计。
- 若 `name` 不含位置后缀（单位置链）且 `recorded > 0`，抛出：

  ```text
  FileNotFoundError: <path>: the job recorded <recorded> events but left no <name> file
  ```

  原因是该作业本应生成下游文件却缺失（例如文件被误删）；补齐缺失文件。
- 文件名带位置后缀且 `recorded > 0` 时，若切片记录了非零事例数，或沉积节点有记录而已列出的切片缺少节点记录，`job_file` 抛出 `FileNotFoundError`。对 `current.<位置>`，即使 `notes.events == 0`，函数也会核对沉积。应有电流文件的事例由 `core/deposit/deposits.py` 的 `drifted(deposits, position)` 给出，`current` 切片选事例用的是同一个函数：没有能窗时，只要存在该位置的沉积步就应有电流文件；设置了能窗 `[下限, 上限]`（MeV）时，还要求该位置的事例总能量为正的有限值且落在闭区间内。满足条件却缺少文件时，函数抛出 `FileNotFoundError`。对下游位置切片，零事例记录表示没有文件。没有事例数记录时，函数按位置和 `hits_slot` 检查命中。合法的空切片返回 `None`。

0 事例作业仍是这个点的作业。`points.json` 里一个点的作业都已完成，节点里却找不到任何测这个点的已完成作业时，`collect` 不写这个点的分析节点，抛出 `ValueError: <实验文件夹>: <点名>: its jobs are done, but no finished job in nodes/ measures it`，有不计入的已完成作业时，后面接它们的个数；这说明节点与 `points.json` 对不上，例如多位置链的各位置没有拼成一个作业。

默认的多位置分析按位置各算一份统计，写在 `result.json` 的 `positions.<position>` 下，每份的键与单位置时相同；各位置共用作业的 `deposit.h5`，`truth` 取自它，而单点 `deposited_energy`（经 `summarize_deposits` 按位置计算）与跨点 `plots/deposited_energy.png`（经 `event_energies(deposit_paths, position=position)`）均按 `detector == position` 仅累加属于该位置的沉积步能量（该位置无沉积的事例不混入，不重复计算其他位置的能量；`position=None` 时累加全部探测器保持原行为）。这类点的格式号是 `POSITIONS_FORM`。`write_point` 在点开头先用 `point_tables` 读出并校验各位置的重建表，再经 `deposit_summaries(jobs, 位置列表)`（单位置为 `[None]`）对每个作业的 `deposit.h5` 只调用一次 `core/analysis/timing.py` 的 `summarize_deposits`，得到不含沉积步的摘要 `DepositSummary`：按位置分别给出的各记录事例沉积能量、各位置的 `hit_times`、各位置未命中（`hits_slot` 为假）的事例；本页下文的沉积能量、真值、未命中事例与窗的 S/B 共用这一份摘要，不再重读 `deposit.h5`。独立汇总入口 `point_resolution` 只为有行的重建表、在核对其 CFD 形状之后读该作业的 `deposit.h5`。位置 `<position>` 的统计读该作业的 `reconstruction.<position>.h5` 与 `current.<position>.h5`（无沉积位置合法视为 0 事例），不扫描时，事例表和图分别位于 `analysis/events.<position>.h5` 和 `analysis/plots/<position>/`。扫描时，对应路径为 `points/<点名>/analysis/events.<position>.h5` 和 `points/<点名>/analysis/plots/<position>/`。跨点统计表位于 `analysis/<position>/points.json`，趋势图位于 `analysis/plots/<position>/`。位置取自作业的 `current.<position>` 节点；一个点的作业都在 `deposit` 就结束（都没录到事例）、没有这些节点时，取实验 `config.json` 选定的片里的 `current.<position>`，这个点照样按位置写结果。

### 单点统计与绘图

`collect(root, generation, write=write_point, settings=None, *, form=None, check_result=..., summary=..., write_across=None, check_across=None)` 统一管理节点指纹、加锁、复用和视图发布。应用通过 `write(jobs, folder)` 写出单点结果，例如 [hbf](../apps/hbf.md) 的 `write_hbf_point`。函数返回因样本不足而缺少的统计量说明，结果齐全时返回 `None`。若它抛出 `NotImplementedError`，`collect` 打印原因并跳过该点。节点指纹包含实际使用的 `settings` 和格式号 `form`。不传 `form` 时，单位置点用 `RESULT_FORM`，`write_point` 写的多位置点用 `POSITIONS_FORM`。

`check_result(result, folder)` 在新节点发布前和复用已有节点时检查 `result.json`。默认检查要求每份结果包含 `collection.events`、`collection.mean`、`collection.mean_error`（样本不足时后两项由 `collection.error` 代替）、`timing.selected` 和 `energy_resolution`。结构不符时抛出 `ValueError`。`summary(result)` 返回单点或单个位置的摘要文字。应用可提供 `write_across(points, results, folder)` 写出跨点结果，默认按位置调用 `write_points` 和 `write_signals`。下面介绍默认的 `write_point`：

1. **读取并校验重建表（`point_tables`）**：以 `enumerate(jobs)` 迭代 `(place, (experiment, nodes))`，调用 `job_file(experiment, nodes, "reconstruction")`；返回 `None` 时跳过，否则调用 `read_event_table` 并将 `(place, experiment, nodes, table)` 存入 `tables`（因此 `place` 保留了 0 事例作业在 `jobs` 中的占位下标）。随后对所有表计算 `table_setting(table)`：
   ```python
   (round(table.threshold / 1.0e-3, 9), round(table.amplitude_threshold / 1.0e-3, 9), table.fractions, tuple(table.edges))
   ```
   两个阈值、`fractions` 的值及顺序、各电极边沿须在作业间一致。零行表可省略边沿，其余设置仍参与比较。设置不一致时抛出：
   ```text
   ValueError: the jobs of the point were reconstructed with different settings: <settings>
   ```
   原因是同一扫描点内不同作业使用了不同的重建参数；用统一参数重跑重建后再分析。
2. **核对电流文件并计算逐事例收集效率（`event_collection`）**：收集效率按作业 `current` 节点里有对进入漂移（`sensitive_pairs > 0`）的事例算，不经过触发；重建表里只有被 `trigger` 记录的事例，是电流文件事例的一个子集。对这个点的**每个作业**调用 `job_file(experiment, nodes, "current.<position>")`（单位置链为 `"current"`），与该作业有没有重建表无关，给出 `(电流文件, 该作业的重建表或 None)` 交 `event_collection`（`hbf` 经 `job_currents(jobs, tables)` 同理调用）：触发一个事例也没记下、重建表为空或没有文件的作业，其电流事例照样计入收集效率；`drifted(deposits, position)` 给出该位置应有电流文件的事例（有能窗时要求事例总能量为正的有限值且落在闭区间内）却缺 `current.<position>.h5` 时，`job_file` 抛出 `FileNotFoundError`，不会因为重建切片记为 `0` 事例而被当作空位置跳过；某作业有重建表而 `job_file` 返回 `None` 时抛出 `FileNotFoundError: <path>: the job has a reconstruction table but left no <name> file`。对每份电流文件经 `read_sparse_charges(path)` 一遍读出净电荷（不解码波形），记 `numbers = {event.event for event in currents.events}`、`rows = set()`（无重建表）或 `{int(number) for number in table.columns["event"]}`；多位置链的槽位从非空 `rows` 里去掉这个位置未命中的事例（取自沉积摘要的 `missed`），它们在这里没有电流记录：
   - 若 `rows - numbers` 非空，抛出：

     ```text
     ValueError: <path>: events <list> are in the reconstruction of the job, not in its currents
     ```

     其中 `<list>` 为 `sorted(rows - numbers)`；原因是该作业的重建表不是由这份电流文件算出来的，重跑该作业的 `current` 及下游即可。电流文件里有、重建表里没有的事例是没被触发记录的事例，属于正常情形。
   - 否则以 `_drifted_pairs(event, path)` 给出分母，即进入漂移的对数 `event.sensitive_pairs`；它为 `None`（文件缺这一列或值为 `NaN`）或负数时抛出 `ValueError: <path>: event <事例号>: sensitive_pairs is <值>, not the number of pairs that entered the drift`，不退回全部对数 `event.pairs`；每个事例的净电荷是各电极有符号净电荷之和（按全部电极的电荷向量求和，例如 `+3` 与 `-2` fC 得 `1` fC），对分母为正的事例调用 `collection_efficiency([净电荷 ...], [分母 ...])` 计算无量纲收集效率，全部作业拼接为一维数组 `efficiencies`（没有任何作业留下电流文件时返回空数组；`tables` 为空而有电流文件时照常计算）。分母不为正的事例（求解场漂移下全部电子-空穴对都生在导电区，没有对进入漂移、也感应不出电荷）没有收集效率，不计入样本，其事例号收集到 `no_drift`。
3. **记录重建参数并统计效率展宽（`efficiency_spread`）**：若 `tables` 非空，将 `table_setting(tables[0][3])` 写入 `result["reconstruction"]`（两阈值单位 `mV`）。对 `efficiencies` 统计样本数 `count = len(efficiencies)`：
   - 若 `count < 2`，`efficiency_spread` 抛出 `TooFewValues`，消息为 `<count> events in the point, a mean and a spread need at least 2`。`write_point` 捕获后写入 `result["collection"] = {"events": count, "error": str(too_few)}`，向 `missing` 追加 `no efficiency: <too_few>`，并跳过 `efficiency.png`。
   - 若 `count >= 2`，计算样本标准差 `spread = float(np.std(efficiencies, ddof=1))`、均值 `mean = float(np.mean(efficiencies))` 与均值标准误 `mean_error = spread / np.sqrt(count)`，写入 `result["collection"]`，并调用 `plots.draw_efficiencies` 画出 `efficiency.png`（`60` 箱直方图，均值处画虚线，`200 dpi`）。
   - 第 2 步的 `no_drift` 非空时，把它的长度写入 `result["collection"]["left_out"]`，与 `events`、`mean` 等并列。
   - 当这个点的作业在 `current` 节点里留有逐步漂移记录 `drift_steps.h5`（`current.record_steps` 为 `true` 时写出，见[载流子输运与感应电流环节](current.md)）时，`write_drift_losses` 读各作业的记录，经 `core/analysis/drift_losses.py` 的 `losses_by_depth` 把每一步的损失数按步中点的深度 $z$ 分箱（`0` 到器件厚度 `l_z` 等分 `50` 箱），按电子、空穴以及增益产生的电子、空穴分组累加，写入 `result["drift_losses"]`，属性 `loss` 不为 `"none"` 且有损失时画 `drift_loss_depth`。损失的种类取自记录的属性 `loss`，图的纵轴与结果里都照写：`"trapping"` 是俘获，`"lifetime"` 是寿命衰减，`"trapping_and_lifetime"` 是两者之和，不拆分。没有任何作业留有记录时不写这个键、不画图，`result.json` 与没有这项分析时相同；同一个点里有的作业有记录、有的没有，或各作业的 `loss`、`mode` 不同，抛 `ValueError`。
4. **全点 0 事例提前结束**：若重建表的总行数为 `0`（没有作业记录事例，`tables` 里可能仍是零行表），写入 `result["timing"] = {"events": 0, "selected": 0, "error": "the jobs recorded no event"}`，向 `missing` 追加 `"no time resolution: the jobs recorded no event"`，写出 `result.json` 并返回 `"; ".join(missing)`，不画幅度图；单位置或多位置里该位置没有重建表时不写 `events.h5`，多位置里该位置有重建表时写出各列长度为 `0` 的 `events.<位置>.h5`，列类型同第 6 步；`left_out` 照第 2 步写出。收集效率样本为空而有记录事例时（例如全部事例都没有对进入漂移）不提前结束，定时与幅度照常从重建表算出。
5. **提取种子电极时间与真值（`event_times`）**。
   - 定时使用 `hits="signal"` 的波形表。`point_tables` 读到 `hits` 为 `deposit` 或 `charge` 的表时，先于其他核对抛出 `ValueError`：`job <作业序号> in <实验文件夹>: hits = '<hits>'; waveform timing requires hits = 'signal'`；这样的位置由声明 `reconstruction.hits` 的实验自己分析。通常按 `selected` 取事例。含 `clusters` 的像素表只取恰有一个团簇的事例，发现多团簇时抛出 `ValueError`。
   - 从 `cluster_seed` 读取该事例的种子电极下标。只有旧表缺少这列时，才从该事例的电极中选幅度最大的电极，忽略 `NaN`，并列时取最小下标。旧表中待取时事例幅度全为 `NaN` 时抛出 `ValueError`。种子下标越界，或者待取时事例的种子为 `-1`，也抛出 `ValueError`。
   - 对每条 `(place, experiment, nodes, table)`，从该作业的沉积摘要取 `earliest`（`core/analysis/timing.py` 的 `hit_times(deposits, position)`）：事例号到本位置探测器（单位置时为全部探测器）中能量为正的沉积步的最早 `t`（单位 `s`），该处没有这样的步时为 `NaN`。逐条检查 `table.columns["event"]` 中的全部事例号 `number`（含未选中事例）；若 `number not in earliest`，抛出：

     ```text
     ValueError: <deposits>: event <number> is not among the deposits of the job
     ```

     原因是同一作业的沉积文件与重建表不匹配；清理并重跑该作业。
   - 从同一个种子电极读取 `ToA`、`ToT`、`amplitude`、`baseline`、`noise`、`CoG` 和每项 `CFD`，并记录作业下标、事例号与最早沉积时刻 `truth`。`CFD` 的形状必须与事例数、电极数及比例数一致，比例须通过 `constant_fractions` 校验，并由 `cfd_labels` 按百分数的六位有效数字生成互异的 `CFD<percent>` 键名。
   - 按作业拼接结果，`count` 包含重建表里的所有事例。种子边沿须一致，否则抛出 `ValueError`。统一边沿决定 `polarity` 为 `+1.0` 或 `-1.0`。没有可用于定时的事例时，沿用元数据里统一的边沿，缺少统一边沿时返回 `None`。零行表参与设置校验，并贡献空数组，跳过读取该作业的沉积文件。
6. **写出 `events.h5` 与幅度直方图**：创建 `events.h5`（多位置时每个位置一个 `events.<位置>.h5`），将 `job` 与 `event` 转为 `int64`、多位置时的 `noise_only` 为 `bool`、其余列保持 `float64` 写入同名一维数据集。初始化 `result["timing"] = {"events": count, "selected": len(times["truth"]), "polarity": polarity}`，选中事例不少于 `2` 个时调用 `plots.draw_amplitudes` 画出 `amplitude.png`、`amplitude.pdf`（幅度与 `tables[0][3].amplitude_threshold` 均除以 `figures.UNIT["mV"]` 换算为 `mV`，自幅度与阈值中的最小值到最大值均分 `60` 箱，使阈值线与每根柱都在轴内、柱宽恒为该范围的 `1/60`，图例写 `<n> of <N> events`，阈值处画黑色虚线，图例写 `threshold <阈值> mV`，图例画在最高一格上方留出的空带里）；选中事例少于 `2` 个时跳过这张统计直方图。
7. **计算各通道时间分辨与绘制时间图（`time_widths`）**：按 `["ToA", "CoG"]` 及 `times` 中全部 `CFD*` 键顺序遍历通道 `name`：
   - 计算时间差 `difference = times[name] - times["truth"]`（`s`），令 `found = ~np.isnan(difference)`，调用 `core_width(difference[found])`（算法见 `core/analysis`）并附带 `"missing": int(np.sum(~found))`。
   - 若任一通道抛出 `TooFewValues`（`<len> values, fewer than 20` 或 `<inside> of <len> values are inside [<low>, <high>], fewer than 20`），`write_point` 捕获后写入 `result["timing"]["error"] = str(too_few)`，向 `missing` 追加 `no time resolution: <too_few>`，跳过 `time_difference` 与 `resolution_of_fraction` 两张图。
   - 若样本数不少于 `20` 但拟合层抛出其他异常（如窗口内样本零展宽抛出 `NoSpread: the values in the window have zero spread`、首轮默认窗口为空抛出 `NoSpread: the window [<low>, <high>] is empty`、显式窗口为空抛出 `ValueError`，或截断高斯拟合未收敛抛出 `ArithmeticError: the fit in [<low>, <high>] did not converge: <message>`），异常直接上抛，作业中止；需检查该点波形与重建阈值设置或增大统计量后重跑。
   - 若全部通道拟合成功，写入 `result["timing"]["times"] = widths` 并绘制两张图：
     - `plots.draw_differences` 写出 `time_difference.png`、`time_difference.pdf`：用 `figures.new(3, 4)` 在 `3 × 4` 网格上绘制前 `12` 个通道（`ToA`、`CoG` 与前 `10` 个 `CFD*`，其余空子图隐藏）。每个通道将非 `NaN` 的 `difference` 除以 `figures.UNIT["ps"]` 换算为 `ps`，在 `[mean - 8 * sigma, mean + 8 * sigma]` 内均分为 `64` 箱（`65` 个边界，填充 `figures.HISTOGRAM`），用浅灰阴影标出末轮窗口 `[low, high]`，在 `[low, high]` 上取 `200` 个等距点绘出黑色实线的归一化截断高斯曲线：横轴 `<通道名> - truth [ps]`，纵轴 `Events`，小标题只写通道名，每幅左上角（`fontsize` 为 `9`）写 `sigma68`、`sigma ± sigma_error` 与窗内事例数 `<window_events> of <events> events in the window`：
       $$y(x) = N_{\text{win}}\,\Delta x_{\text{bin}}\,\frac{\exp\!\left(-\frac{(x - \mu)^2}{2\sigma^2}\right)}{\sqrt{2\pi}\,\sigma \cdot \frac{1}{2}\left[\operatorname{erf}\!\left(\frac{\text{high} - \mu}{\sqrt{2}\,\sigma}\right) - \operatorname{erf}\!\left(\frac{\text{low} - \mu}{\sqrt{2}\,\sigma}\right)\right]}$$
       其中 $x$ 为时间差（$\text{ps}$），$\mu$、$\sigma$ 为该通道末轮拟合的 `mean`、`sigma`（$\text{ps}$），$N_{\text{win}}$ 为末轮窗口内的事例数 `window_events`（个），$\Delta x_{\text{bin}}$ 为直方图箱宽（$\text{ps}$），$y(x)$ 为每箱的期望事例数（个）。
     - `plots.draw_fractions` 写出 `resolution_of_fraction.png`、`resolution_of_fraction.pdf`：筛选所有 `CFD*` 通道，按 `float(name[3:]) / 100` 还原恒比比例，以黑色实心圆和误差棒绘出 `sigma ± sigma_error`（`ps`，图例 `sigma of the Gaussian`）、黑色空心方点绘出 `sigma68`（`ps`，图例 `sigma68`），横轴 `CFD fraction`，纵轴 `Time resolution [ps]`，纵轴下限设为 `0`。
8. **执行波形朗道拟合、分箱定时高斯拟合、多电极团簇统计、条形位置分析与像素位置分析（`waveform_distributions`、`strip_position`、`pixel_position` 与 `waveform_stats`）**：
   - 从各作业 `deposit` 节点的 `node.json` 的 `inputs.components` 读取器件定义，并逐作业由该位置 `current` 节点 `node.json` 的 `inputs.upstream` 定位器件槽位：`"field.<slot>"` 严格取该 `<slot>` 的器件文件（即使工作流未注册、只剩一个器件或存在同名位置也不借错槽位）；无后缀 `"field"` 取 `inputs.components` 中唯一确定的器件文件（顶层 `components["device"]`，或 `components["plane"]["device"]` 这类单参考器件），0 个或多个时直接报错。两个阶段共用这一解析函数，校验跨作业器件定义一致并直接由该 `node.json` 构造 `Detector`；缺少 `deposit` 节点、`node.json`、`components` 或对应器件定义时直接报错并指出路径。条形位置分析在 `deposit/node.json` 存在时用同一函数读取该位置 `current` 节点定位出的槽位，遇到非 `"signal"` 表、缺 `deposit/node.json`、非条形器件或读出条少于 `2` 根时不写入也不调用 ROOT。
   - 对记录事例收集电荷（`event_collection` 给出，$\text{C}$，图面 $\text{fC}$）以及选中事例在团簇成员集合 $\mathcal{M}$ 上求和（条形器件共用 `event_table.cluster_members`，二维像素含 `clusters` 列时做 8 邻域连通求和，缺 `clusters` 列的像素跳过团簇求和）的主瓣积分 `area`（$\text{V}\cdot\text{s}$，图面 $\text{mV}\cdot\text{ns}$）、幅度 `amplitude`（$\text{V}$，图面 $\text{mV}$）与过阈时间 `ToT`（$\text{s}$，图面 $\text{ns}$；任一成员 `ToT` 为 `NaN` 时该事例记 `NaN`）调用 `amplitude_fit`（`100` 箱），写入 `result["landau"]` 与 `landau_<量>.png`、`.pdf`、`.root`（`ToT` 的文件名写 `landau_tot`）；对 `ToA`、`CoG` 与 `CFD*` 的 `time - truth` 调用 `time_resolution_fit`，写入 `result["timing"]["binned_times"]` 与 `binned_time_difference.png`、`.pdf`、`.root`。朗道拟合的每个量都记录 `events`、`attempted`、`converged`，优化成功时另记拟合参数及误差，否则另记 `error`；有限值有展宽时另记 `diagnostics` 并出图，没有成功时图上只有分布。分箱定时有限样本 `< 20`、零展宽或拟合失败（状态非 `0`、参数非有限、`sigma <= 0`）的通道记录 `{"events": n, "error": ...}` 并跳过对应图；分箱定时对每个通道只拟合一次，成功通道复用该次拟合的直方图与曲线画到至多 `12` 个画板。
   - 当 `len(electrodes) > 1` 且有选中团簇时，由选中事例团簇大小（条形读 `cluster_size`，二维像素读 `cluster_pixels`）写入 `result["clusters"]`（`events`、`mean`、`std`，`ddof=1`）并调用 `cluster_size_fill` 写出 `cluster_size.png`、`.pdf`、`.root`。当 `device.is_strip` 且 `readout_strip_count(device) >= 2` 时，按 `event` 号从同作业 `deposit.h5` 提取该槽位内能量加权（全步 `e == 0` 时取 `pairs` 加权）真值横坐标 $x_{\text{truth}}$（$\mu\text{m}$），经 `eta_position.weighted_cluster_centers`（式 (11a)–(11b)）对 `amplitude`、`area`、`ToT` 三种权重调用 `gravity_center_fill` 写出 `gravity_center_<权重>.png`、`.pdf`、`.root`、调用 `gravity_center_error_fit` 写入 `result["spatial_resolution"][<权重>]` 与 `gravity_center_error_<权重>.png`、`.pdf`、`.root`；当真值存在、至少 `5` 个相异偏移组、圆周覆盖弧长 `>= 0.5` 条距且重建单元内偏移不全时同时计算同一样本 Turchetta $\eta$ 修正并写 `eta_corrected`（含 `in_sample: true` 与 `eta_corrected_error_<权重>.png`、`.pdf`、`.root`，否则写 `events` 与 `error`），并在读出条等间距时调用 `ita_calibration` 写出 `eta_calibration_<权重>.png`、`.pdf`、`.root`；文件名里的 `<权重>` 用小写，`ToT` 写作 `tot`。
   - 当表的 `hits == "signal"`、各作业 `deposit` 节点都记有器件、`device.is_pixel`、器件无 `resistive_layer` 且 `x_ele_num * y_ele_num >= 2` 时，环节层的 `write_pixel_position` 经 `_resolve_device` 取本点各作业共用的器件（各作业 `deposit` 节点记的器件定义不一致时抛出 `ValueError`），把各作业的事件表与 `deposit.h5` 路径交给 `pixel_position.write_pixel_position`。后者取每个事例在二维阵列上的团簇：表里有 `clusters` 列（实验声明了 `reconstruction.hits`）就读表，否则由表的 `above` 与 `amplitude` 经 `fired_from_table` 与 `pixel_cluster_columns` 在内存里算出，`reconstruction.h5` 不改。真值 $(x_{\text{truth}}, y_{\text{truth}})$（$\mu\text{m}$）与条形位置分析同法，按 `event` 号从同作业 `deposit.h5` 取该槽位内能量加权（全步 `e == 0` 时取 `pairs` 加权）的 $x$ 与 $y$。被测事例为表的 `selected` 为真且恰有一个团簇的事例：以 `cluster_x - x_truth`、`cluster_y - y_truth` 各做一次 `core_width`，连同事例计数写入 `result["spatial_resolution"]` 并画 `pixel_residual`；再按真值所在像素（`incident_pixels`）逐像素统计，画记录事例数 `pixel_events`、被测事例的平均团簇幅度 `pixel_response` 与平均分享比例 `pixel_sharing`（`shared_fraction`，见[统计分析](../core/analysis.md#像素团簇的残差响应与分享)）。
9. **落盘单点结果并打印摘要**：以 2 空格缩进写出 `result.json` 并返回 `"; ".join(missing) or None`。回到 `collect`，若返回值非 `None`，先打印 `<点的输出文件夹>: <error>`，随后打印 `result.json` 的路径，再把这个点的选项与解析后的 `result.json` 留给跨点汇总。

### 能量分辨率估计量

`write_point` 在算出效率之后，先于全点 `0` 事例的提前结束，对 `event_collection` 与效率同一遍算出的全部记录事例收集电荷调用 `energy_resolution`，结果存入 `result["energy_resolution"]["charge"]`；对沉积摘要里该位置的各作业沉积能量（单位置链 `position=None` 累加全部探测器，多位置链仅累加 `detector == position` 的沉积步，与 `event_energies(deposit_paths, position=position)` 一致）调用 `energy_spread`，存入 `result["deposited_energy"]`；有记录事例时，对选中事例的 `times["amplitude"]` 同样处理，存入 `result["energy_resolution"]["amplitude"]`。收集电荷与效率共用 `event_collection` 的同一套核对（效率对没有重建表的作业不做这项核对）：重建表里的事例须都在作业的电流文件里，否则抛出上文的 `ValueError`；收集电荷只取重建表里的事例，即被 `trigger` 记录的事例。`energy_resolution(values)` 调用 `core/analysis` 的 `mad_core_resolution`，只把 `TooFewValues` 与 `NoSpread` 转成 `{"events": len(values), "error": <原因>}`；非有限值、均值为 `0` 等其他 `ValueError` 照常抛出，让点失败。

在全点 `0` 事例的提前结束之前，`write_enc` 读取各作业的 `readout.h5`（多位置时为 `readout.<position>.h5`）。程序略过没有 `readout` 节点的作业。已有节点且记录了事例的作业缺少读出文件时，程序抛出 `FileNotFoundError`。

- 程序从 `device_circuit` 属性中提取条电容，按 $1\,\mathrm{F}=10^{12}\,\mathrm{pF}$ 换算。只有 `between_electrodes` 为对象的文件提供条形行数据。同一点同一位置的多份条电容记录必须相同，发生冲突时程序抛出 `ValueError` 并指出文件。所有作业都缺少此记录时，结果省略 `strip_capacitance_pF`。如果旧文件缺少 `device_circuit`，需要用原器件和电路重新生成含该属性的读出文件，才能从中提取电容。
- 文件含 `enc_injection` 时，程序按照 `electrodes` 属性对应的电极名，取各作业的最小 ENC，写入 `equivalent_noise_charge`。某个电极在各作业中都是 NaN 时，其结果为 `null`。所有作业都缺少 `enc_injection` 时，结果省略 `equivalent_noise_charge`。

### 跨扫描点汇总

全部完成扫描点的 `analysis` 节点写好后，若还有多于 `1` 个点有结果，`collect` 先在新的 `across` 节点里写好跨点汇总，再在视图锁下经 `link_across`（单点时直接经 `workflow.link_analyses`）把这一代全部单点的 `analysis` 链接与（若有）跨点 `analysis` 链接一次核对并切换过去：只要任意一点已链到统计了更多作业的节点，或这一代 `analysis` 已链到更多点，就全部保持原状、打印原因并停下，不让已发布的单点与跨点结果错配，也不让中途失败改写已公开视图。在新的 `across` 节点里 `write_points(done, results, folder)` 按以下步骤执行：

- 调用 `scanned_options(done)`：取所有点 `options` 键的排序并集，保留满足 `len({json.dumps(options.get(key)) for _, options in done}) > 1` 的键列表 `scanned`。
- 为每个点构造一行记录，包含 `"point"`、每个变化扫描选项的当前值、`"events"`、`"efficiency"`（无 `mean` 时为 `None`）、`"efficiency_error"`（无 `mean_error` 时为 `None`）、`"selected"`，以及 `timing.times` 中每个通道的 `{"sigma68", "sigma", "sigma_error"}`（单位 `s`；有 `times` 时才写时间键），以 2 空格缩进写出 `points.json`。
- 每行再加 `"energy_resolution"`：对 `charge`、`amplitude` 中有结果（无 `error`）的量，写 `{"resolution", "core_resolution"}`，没有结果的量省略。
- 将点的结果中已有的 `equivalent_noise_charge` 和 `strip_capacitance_pF` 分别复制到该行。
- 每行另摘录 `"landau"`（`charge` 与 `amplitude` 中有朗道拟合结果者各写 `{"mpv", "xi"}`）以及条形器件有结果时的 `"spatial_resolution"`（幅度重心残差的 `{"sigma_um", "sigma_error_um"}`）（设计，未实现）。
- 判定是否作图：`len(scanned) == 1` 且对所有行均满足 `isinstance(row[scanned[0]], (int, float)) and not isinstance(row[scanned[0]], bool)`。不满足时直接返回。
- 满足时按 `key = scanned[0]` 升序排列各行，横轴标题由 `scan_axis_label(key)` 按已知数值扫描键写为带单位的物理量（例如 `field.voltage` 写作 `Reverse bias [V]`、`readout.sheet_resistance` 写作 `Sheet resistance [Ω]`，未登记键名原样显示）。用 `figures.new(1, 2)` 建立 `1 × 2` 画幅：左图筛选 `row["efficiency"] is not None` 的行，以黑色圆点连线和误差棒绘制，纵轴由 `collection_label` 按传入各点均值决定（全部不大于 `1 + 10⁻⁶` 时写 `Charge collection efficiency`，存在任一点均值大于 `1 + 10⁻⁶` 时写 `Collected charge per pair`）；右图筛选 `"ToA" in row` 的行记为 `timed`，若 `timed` 非空则取 `timed[0]` 中所有 `CFD*` 通道名，逐通道绘制 `sigma / figures.UNIT["ps"]` 及误差棒 `sigma_error / figures.UNIT["ps"]`（`ps`），颜色取 `figures.series(通道数, True)`，通道数多于 `1` 且扫描点不少于 `2` 时以相邻扫描点最小间距的 `±14%` 对称横向错开各通道以缓解横向叠压（并在真实扫描值处画浅灰竖虚线、留 `25%` 边距；扫描点不多于 `8` 个时直接将横轴刻度设在各真实扫描值上），纵轴 `Time resolution [ps]`、下限 `0`，上限按所有有限中心值及有限 `sigma + |sigma_error|` 确定（`NaN`/`Inf` 误差不截断有限点）；通道数不超过 `9` 时留 `38%` 顶空将至多三列图例置于顶部居中，通道数多于 `9` 时按图例行数同步增高画幅、留 `8%` 顶空并将四列图例置于坐标轴上方外侧以避免遮挡误差棒或压缩数据区。存为 `plots/trend.png`、`plots/trend.pdf`。
- 同一条件下再用 `figures.new(1, 2)` 画 `energy_resolution`：左、右图依次为 `charge`、`amplitude`；每幅取该量有结果的行，以 `resolution`（黑色圆点实线，图例 `FWHM / mean`）与 `core_resolution`（`figures.HISTOGRAM` 色方点虚线，图例 `FWHM / mean of the core`）对扫描键作图，横轴同为 `scan_axis_label(key)`，纵轴 `Energy resolution of the charge` 或 `Energy resolution of the amplitude`，下限设为 `0`，存为 `plots/energy_resolution.png`、`plots/energy_resolution.pdf`。
- 同一条件下，至少一行有 `equivalent_noise_charge` 时再用 `figures.new()` 画 `equivalent_noise_charge`：取有它的行，按电极在文件里的次序，逐个与已有各组的第一个电极比较：在每个点上与它之差都不超过它的 `ENC_ALIKE` 倍（同为 `null` 也算相同）的归入该组，否则自成一组；每组画第一个电极的值；图例在一组不超过 `3` 个电极时列出名字，更多时写 `<第一个> and <其余个数> alike`；组数超过 `figures.OKABE_ITO` 的 `8` 种颜色时不画图例，各电极的值见 `points.json`。横轴同为 `scan_axis_label(key)`，纵轴 `Equivalent noise charge [electrons]`、下限 `0`；值为 `null` 的点断开。
- 再调用 `write_signals(done, point_files, folder, position=position)`（`point_files` 为各点各作业的电流文件与 `deposit.h5`，单位置链 `position=None`）画 `currents` 与 `deposited_energy`，不要求变化选项恰有一个。曲线名是各变化选项的 `<键> = <值>` 用 `, ` 连接（没有变化选项时用点名）；变化选项恰有一个且取值均为非布尔数值时，按它升序并取 `figures.series(点数, True)` 的渐变色，否则保持点的顺序、取 `figures.series(点数, False)` 的颜色。
  - `currents`：对每点调用 `mean_current(jobs, position)`。对每个作业经 `job_file(experiment, nodes, "current")`（多位置链为 `"current.<position>"`）读 `current.h5`（`current.<position>.h5`），返回 `None` 的 `0` 事例作业跳过，作业之间 `dt` 不同时抛出 `ValueError: <path>: time bins of <dt> s, those of the other jobs are <step> s wide`。每个事例的电流取各电极电流之和（$\text{A}$）。公共时间轴的箱中心为 `start + (j + 0.5) * dt`（$\text{s}$，自 primary 产生起算），`start` 为全点最早的事例 `t0`。一个事例的 `t0` 比 `start` 迟 $p = (t_0 - \text{start})/\text{dt}$ 个箱，$p$ 先舍入到 $10^{-9}$ 个箱，使整数箱的偏移不受浮点误差影响，再记 $i = \lfloor p \rfloor$、$f = p - i$，它的第 $k$ 箱电流 $c_k$ 按重叠比例分给公共轴的第 $i + k$ 箱（$(1 - f)\,c_k$）与第 $i + k + 1$ 箱（$f\,c_k$），事例的总电荷不变。事例没有的箱电流为 $0$，该事例仍计入分母：平均电流是各事例叠加之和除以该点记录事例数。没有记录事例的点没有曲线，没有曲线时不画图。横轴 `Time [ns]`，纵轴 `Mean induced current [μA]`。
  - `deposited_energy`：对每点调用 `event_energies(deposit_paths, position=position)`，读 `deposit.h5`，每个记录事例取沉积步 `e` 之和（$\text{MeV}$；该文件只含灵敏层内的沉积；单位置链各器件相加，多位置链只计 `detector == position` 的沉积步，该位置无沉积的事例不计），乘 `KEV_PER_MEV` 换为 $\text{keV}$。事例数为 `0` 的点没有曲线，没有曲线时不画图。用 `np.histogram_bin_edges` 在全部点的全部事例上取 `60` 个等宽箱的边界，各点以同一组边界画 `histtype="step"` 的直方图，图例 `<曲线名>: <N> events`。横轴 `Deposited energy [keV]`，纵轴 `Events`。

## 软件实现

### 模块与文件分工

- `src/raser/stages/analysis.py`：单文件分析环节入口（子命令 `analysis` / `ana` 由 `src/raser/stages/stage_commands.py` 统一注册）：
  - 节点与切片文件定位：`positions`（作业的位置，见上文）、`slice_name`、`slice_file`、`trigger_file`（含共享 `trigger` 节点下的 `trigger.<位置>.h5`，且要求已登记触发节点的文件存在）、`job_file`（缺失时核查 `deposit.h5` 区分正常 0 事例作业与缺失报错，带位置后缀时按 `drifted` 与 `hits_slot` 核对该位置）、`job_currents`（点的每个作业的电流文件与重建表，供收集效率用）、`field_slot`（含惰性预筛节点从上游场集合排除预筛槽位自身场的处理）与 `device_of`（从作业 `deposit` 与 `current` 节点的 `node.json` 解析对应槽位的 `Detector`）。
  - 节点到核心层的衔接：`point_tables`（定位各作业 `reconstruction` 文件并委托 `core/analysis/timing.py` 读表与校验设置）、独立汇总入口 `point_resolution`、单点落盘函数 `write_point`（写出 `events.h5` 与 `result.json` 并调用 `core/analysis/` 计算与绘图）。
  - 节点锁、复用与视图发布：`collect(root, generation, write=write_point, settings=None, *, form=None, check_result=..., summary=..., write_across=None, check_across=None)`（先算齐全部单点与跨点节点，再在视图锁下统一切换这一代视图；单点写法由参数 `write` 给出，缺省 `write_point`；可选参数 `check_across` 原样交给 `link_across`）与 `link_across(root, generation, done, analysed, write, check_across=None)`（写 `across` 节点并经 `workflow.link_analyses` 统一链入这一代各点与跨点 `analysis` 视图，[`telescope`](../bench/telescope.md) 的跨点汇总也用它）。跨点节点的校验由传入 `check_across(folder)` 的应用执行：无论节点是本次写出、首次查询即已完成，还是等待节点锁后才完成，都在链接之前对最终使用的节点调用一次，抛出 `ValueError` 时不链接也不发布（例如 [cflm](../apps/cflm.md) 拒绝含非有限数的 `points.json`）；默认分析不传，含 `NaN` 拟合误差的跨点节点照常复用。
- 统计计算与绘图全部位于 [`src/raser/core/analysis/`](../core/analysis.md#模块与函数分工)：`collection.py`（收集效率、收集电荷与能量分辨率汇总）、`signals.py`（沉积能量展宽与平均感应电流）、`timing.py`（事件表参数校验、种子电极取时与核心宽度汇总）、`plots.py`（单点分布图）、`across_points.py`（跨点汇总 `points.json`、`trend`、`energy_resolution`、`equivalent_noise_charge`、`currents`、`deposited_energy`）、`waveform_distributions.py`（朗道拟合、分箱定时高斯拟合与团簇大小统计绘图）、`strip_position.py`（条形器件真值横坐标、重心分布、残差拟合与 $\eta$ 位置校准绘图），以及 `resolution.py`、`eta_position.py`、`waveform_stats.py`。
- `src/raser/stages/analysis.py` 的 `write_pixel_position` 只取文件与器件：核对各作业都有 `deposit` 节点记录、经 `_resolve_device` 取共用器件，再调用 `core/analysis/pixel_position.py` 的同名函数；真值经 `strip_position.incident_place` 读取，图由 `plots.py` 的 `draw_pixel_residuals` 与 `draw_pixel_map` 画。
- `src/raser/stages/analysis.py` 的 `write_drift_losses` 只取文件与器件：在各作业 `current` 节点里找 `drift_steps.h5`（多位置为 `drift_steps.<位置>.h5`），读回后交 `core/analysis/drift_losses.py` 的 `losses_by_depth` 与 `merged_losses` 统计，图由 `core/analysis/plots.py` 的 `draw_loss_depth` 画。
- 作业调度、节点复用与加锁由 `src/raser/lifecycle/` 承担。

### 核心数据结构

| 数据结构 | 字段或元素 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| 单作业重建条目（`point_tables` 返回元素） | `(place, experiment, nodes, table)` | `(int, Path, dict, EventTable)` | 无（`table` 内阈值为 $\text{V}$） | 作业在 `jobs` 中的 0 基下标、实验文件夹、该作业各片名到节点号的映射与读出的 `EventTable` |
| 重建参数键（`table_setting` 返回值） | `(threshold, amplitude_threshold, fractions, edge)` | `(float, float, tuple[float, ...], tuple[str, ...])` | $\text{mV}$、$\text{mV}$、无、无 | 用于校验同点一致性的可哈希参数四元组（两阈值已四舍五入至 `9` 位小数） |
| 选中事例时间字典 `times`（`event_times` 返回） | `job`, `event` | `ndarray`（`float64`，写 `events.h5` 时转 `int64`） | 无 | 选中事例所属作业下标与 Geant4 事例号 |
| 选中事例时间字典 `times`（`event_times` 返回） | `ToA`, `ToT`, `truth`, `CoG`, `CFD<percent>` | `ndarray`（`float64`） | $\text{s}$ | 选中事例的各重建时刻、过阈持续时间与最早沉积真值时刻 |
| 选中事例时间字典 `times`（`event_times` 返回） | `amplitude`, `baseline`, `noise` | `ndarray`（`float64`） | $\text{V}$ | 选中事例基线以上脉冲幅度、基线均值与基线总体标准差 |
| 单点结果字典 `result`（`stages/analysis.py`） | `reconstruction`, `collection`, `energy_resolution`, `deposited_energy`, `equivalent_noise_charge`, `strip_capacitance_pF`, `timing`, `landau`, `clusters`, `spatial_resolution` | `dict` | `reconstruction` 阈值 $\text{mV}$；`collection` 无量纲；`timing` 时间量 $\text{s}$；`landau` 按各量 SI 单位；`spatial_resolution` 为条距与 $\mu\text{m}$ | 与单点 `result.json` 一一对应的内存汇总结构 |
| 跨点汇总行 `row`（`core/analysis/across_points.py`） | `point`, `<变化扫描选项>`, `events`, `left_out`, `efficiency`, `efficiency_error`, `selected`, `energy_resolution`, `equivalent_noise_charge`, `strip_capacitance_pF`, `landau`, `spatial_resolution`, `<通道>` | `dict` | 选项按原单位；效率无量纲；通道 `sigma68`/`sigma`/`sigma_error` 为 $\text{s}$；`spatial_resolution` 为 $\mu\text{m}$ | 与 `points.json` 中每个扫描点元素一一对应的字典（`landau` 与 `spatial_resolution` 为设计，未实现） |

## 接口

### 命令行与运行选项

`raser analysis [路径]`：不给路径就是当前文件夹，给了就是相对或绝对路径，例如 `HPK-Si-PiN/signal`。全局选项和共用运行参数见[命令行接口](../cli.md)：

| 选项 | 默认值 | 含义 |
| --- | --- | --- |
| `-b` | 关闭 | 把作业提交到集群队列（集群机制见[作业、日志、锁、断点续跑与集群提交](../lifecycle/jobs.md)） |
| `-t` | 关闭 | 与 `-b` 联用，只检查并预览提交信息 |
| `-mem` | `1` | 集群提交的内存档位 |
| `-s`、`--seed` | 见[命令行接口](../cli.md) | 作用于要补跑的上游测量环节 |
| `--dry-run` | 关闭 | 只打印将要运行的扫描点、环节和作业状态 |

收集效率最少事例数 `2`、截断高斯拟合最少事例数 `20` 与最大轮数 `6`、直方图箱数与拟合曲线点数、`3 × 4` 子图上限以及 PNG 分辨率都写死在代码里。定时阈值、团簇种子的幅度阈值、恒比比例与脉冲沿方向是 `reconstruction` 段的设置，`analysis` 直接读取 `reconstruction` 节点里 `reconstruction.h5` 记录的值；改了它们，`reconstruction` 节点号变，`analysis` 跟着重算。

### 读入的文件

- **`.views/<代>/points.json`**：这一代的参数表（链到 `nodes/table/<节点号>/points.json`），给出每个扫描点各环节的节点号。
- **`deposit` 节点里的 `deposit.h5` 与 `node.json`**：文件格式见[能量沉积与电离（`core/deposit`）](../core/deposit.md)。本环节读取事例数 `len(events)`、每个事例在本位置探测器（`detector` 等于位置名；单位置时为全部）中能量为正的最早沉积步时刻 `t`（$\text{s}$）与各沉积步能量 `e`（$\text{MeV}$）之和；另从 `node.json` 的 `inputs.components` 读取器件定义（波形分析缺少 `node.json` 或对应槽位/位置器件定义时直接报错并带路径），并在多电极条形器件上读取沉积步 `detector`、`x`（$\mu\text{m}$）、`e`、`pairs` 计算真值横坐标 $x_{\text{truth}}$。
- **`current` 节点里的 `current.h5` 与 `node.json`**：文件格式见[载流子漂移与感应电流（`core/current`）](../core/current.md)。本环节读取每个事例的 `event`、`charge`（$\text{C}$）与进入漂移的对数 `sensitive_pairs`（对），并从 `node.json` 的 `inputs.upstream`（`field` 或 `field.<槽位>`）定位条形测点所属器件槽位；跨点的电流叠图另读 `dt`、每个事例的 `t0`（$\text{s}$）与各电极电流 `current`（$\text{A}$）。
- **`readout` 节点里的 `readout.h5`**：文件格式见[前端读出（`core/readout`）](../core/readout.md)。本环节读取属性 `device_circuit`、`electrodes` 和数据集 `enc_injection`（$e$）。
- **`reconstruction` 节点里的 `reconstruction.h5`**：文件格式见[事件重建（`core/reconstruction`）](../core/reconstruction.md)。本环节读取属性 `electrodes`、`threshold`（$\text{V}$）、`amplitude_threshold`（$\text{V}$）、`fractions`、`edge`、`hits` 及数据集 `event`、`selected`、`cluster_seed`（旧表可缺）、`clusters` 与 `cluster_pixels`（像素表）、`cluster_size`（条形团簇统计）、`above`、`area`、`ToA`、`ToT`、`amplitude`、`baseline`、`noise`、`CoG`、`CFD`。

### 写出的文件

不扫描时，`analysis/` 指向该点的分析节点。扫描时，`points/<点名>/analysis/` 指向各点的分析节点。只有实验汇总多个扫描点时，根目录才有跨点的 `analysis/`，其中 `points.json` 保存统计表，`plots/` 保存趋势图。 `across` 节点的输入按表中顺序记录各点名称、取值与分析节点号。`form: 2` 标识图放在 `plots/` 的格式，旧版节点保留，首次使用新格式时只重新生成跨点汇总。多位置的图位于 `analysis/plots/<位置>/`，各位置的表位于 `analysis/<位置>/points.json`。

#### 不扫描时为 `analysis/result.json`，扫描时为 `points/<点名>/analysis/result.json`

每个扫描点一份（2 空格缩进 JSON）：

| 顶层键 | 子键 | 类型 | 单位 | 写入条件与含义 |
| --- | --- | --- | --- | --- |
| `reconstruction` | `threshold`, `amplitude_threshold`, `fractions`, `edge` | `float`, `float`, `list[float]`, `list[str]` | $\text{mV}$、$\text{mV}$、无、无 | 有重建表时写入，零行的表也算；两阈值按 `round(val / 1e-3, 9)` 舍入 |
| `collection` | `events` | `int` | 个 | 总写入；该点收集效率样本的事例数，不含没有对进入漂移的事例 |
| `collection` | `left_out` | `int` | 个 | 有没有对进入漂移的事例时写入；这类事例没有收集效率，不计入样本，这里记其个数 |
| `collection` | `mean`, `mean_error`, `spread` | `float` | 无 | `events >= 2` 时写入；电荷收集效率均值、均值标准误与样本标准差（`ddof=1`） |
| `collection` | `error` | `str` | 无 | `events < 2` 时替代 `mean`/`mean_error`/`spread` 写入，原文为 `<count> events in the point, a mean and a spread need at least 2` |
| `timing` | `events`, `selected` | `int` | 个 | 总写入；总事例数与选中事例数 |
| `timing` | `windows.S`, `windows.B` | `dict` | 个 | 多位置定时实验写入；数字化器写出的窗里 S 与 B 各有多少 `windows`、`triggered`、`selected`、`unselected` |
| 顶层 `pre_screened` | `<槽位>.by`, `<槽位>.skipped` | `str`, `int` | 无、个 | 多位置惰性预筛（如 `timeres` 的 `ref` 按 `dut` 触发预筛）时写入，记录被预筛槽位、预筛槽位与全点跳过的命中事例数；全量运行时不写此键（沿用 `POSITIONS_FORM`，因上游节点号已区分预筛与全量节点）。被预筛槽位的 `positions.<槽位>` 与 `trigger_stages.single_trigger.<槽位>`（及 `trigger_stages.h5` 对应数据集属性）同时带 `pre_screened_by`、`pre_screened_skipped`；同一个点混用预筛与全量作业时抛出 `ValueError` |
| 顶层 `trigger_stages` | `before_trigger`, `single_trigger`, `coincidence_trigger`, `triggered` | `dict` | 个、无、$\text{Hz}$ | 多位置定时实验写入（某位置 0 触发时仍保留）；同一批事例在触发前、各槽位单触发、全槽位符合与实际触发四级的计数、占生成数比例 `fraction` 及事例率 `rate_hz`（$w \times \text{events}$，源缺 `activity` 时写 `rate_error`），对应 `(job, event)` 事例号存进 `trigger_stages.h5`；`trigger` 写触发的 `mode`、`require`、`coincidence_window_s` 和各槽位的 `level_V`（按作业下标排列，每个作业一项，提前结束或没有电平的作业保留 `null`）。作业记录了 `trigger.<位置>` 或共享 `trigger` 节点却缺少对应的触发文件时，分析抛出 `FileNotFoundError`。各作业的 `require` 或符合窗不同时，分析在写出 `trigger_stages.h5` 前抛出 `ValueError` |
| `timing` | `polarity` | `float` | 无 | 至少有 `1` 个事例时写入；`+1.0` 对应 `"rising"`，`-1.0` 对应 `"falling"` |
| 顶层 `timing` | `<槽位>.signal`, `<槽位>.noise_only` | `int` | 个 | 多位置定时实验写入；在全部槽位都被选中的事例里，该槽位为 S 与 B 的事例数 |
| 顶层 `timing` | `differences.<a>-<b>.S`, `differences.<a>-<b>.B`, `differences.<a>-<b>.S+B` | `dict` | $\text{s}$ | 多位置定时实验写入；每个定时通道 $t_a - t_b$ 的 `core_width` 结果，事例太少时为 `error` |
| 顶层 `timing` | `false_hits.<槽位>` | `dict` | 见含义 | 多位置定时实验写入，只给有作业在该槽位抽过噪声（数字化文件有 `noise_rms_V`）的槽位；`level_V`（$\text{V}$，作业下标的字符串 → 该作业的电平，只含在该槽位抽过噪声的作业）、`rate_hz`（$\text{Hz}$）、`candidates`、`expected`、`observed`（个），式子见上文。当其他槽位（如 `ref`）经本槽位（如 `dut`）惰性预筛时，`candidates` 与 `expected` 记为 `null`，另以 `deposit.h5` 中真实对方命中且本槽位未命中的窗数给出 `candidates_upper_bound`、`expected_upper_bound` 并标注 `pre_screened_by`、`pre_screened_skipped`；在固定量程、固定电平、同窗长档位且无 `dut` 扫描条件下 `level_V`、`rate_hz`、`observed` 与全量一致（自动量程/电平时随预筛定标结果变化，见 [`timeres`](../bench/timeres.md#惰性预筛)） |
| 顶层 `timing` | `event_rates` | `dict` | $\text{Hz}$ | 多位置定时实验写入；`recorded_hz`，`positions.<槽位>` 与 `coincidence` 各含 `S_hz`、`B_hz`、`noise_share`（无量纲），`coincidence` 另有 `noise_and_noise_hz`（没有槽位被击中的偶然符合率，已计入其 `B_hz`），式子见[统计分析（`core/analysis`）](../core/analysis.md#噪声假-hit)；源组件没有 `activity` 时只有 `error`；被惰性预筛的槽位在 `positions.<槽位>` 中将 `S_hz` 与 `noise_share` 记为 `null` 并标注 `pre_screened_by`、`pre_screened_skipped`，计算 `noise_and_noise_hz` 与被预筛槽位 `B_hz` 时按全部应有窗长恢复样本权重，在固定量程/电平且同窗长档位下与全量一致（自动量程/电平时随预筛定标结果变化） |
| `timing` | `times.<通道>` | `dict` | 见含义 | 全部通道拟合成功时写入；`<通道>` 为 `"ToA"`、`"CoG"` 与各 `"CFD<percent>"`，含 `events`（`int`，个）、`window`（`[low, high]`，$\text{s}$）、`window_events`（`int`，个）、`rounds`（`int`，轮）、`mean`、`mean_error`、`sigma`、`sigma_error`、`sigma68`（均为 `float`，$\text{s}$）与 `missing`（`int`，个，为 `NaN` 的选中事例数）；多位置定时实验里各槽位的这一项只用 S |
| `timing` | `binned_times.<通道>` | `dict` | $\text{s}$ | 至少一个定时通道有效样本 $\ge 20$（或无 `timing.error`）时写入；`WaveformStatistics.time_resolution_fit` 对 `time - truth` 分箱 ROOT 高斯拟合的 `events`（个）、`mean`、`mean_error`、`sigma`、`sigma_error`（个别通道样本 `< 20` 时该通道写 `events` 与 `error`；所有通道均 `< 20` 且已有 `timing.error` 时不写入） |
| `timing` | `error` | `str` | 无 | 全点 `0` 事例时写入 `"the jobs recorded no event"`；有事例但任一通道触发 `TooFewValues` 时替代 `times` 写入 `<len> values, fewer than 20` 或 `<inside> of <len> values are inside [<low>, <high>], fewer than 20` |
| `energy_resolution` | `charge` | `dict` | 见含义 | 总写入；全部记录事例收集电荷（$\text{C}$，各电极净电荷代数和的绝对值）的 `mad_core_resolution`：`events`（个）、`mean`、`sigma`、`median`、`mad_sigma`、`core_mean`、`core_sigma`（$\text{C}$）、`core_events`（个）、`resolution`、`core_resolution`（无量纲）；样本不足 `2` 个或过半样本等于中位数时只写 `events` 与 `error` |
| `energy_resolution` | `amplitude` | `dict` | 见含义 | 点上至少有 `1` 个记录事例时写入；选中事例读出幅度的 `mad_core_resolution`，键同 `charge`，带单位的量为 $\text{V}$；同样可只写 `events` 与 `error` |
| `equivalent_noise_charge` | `<电极名>` | `float \| null` | $e$ | 有作业的 `readout.h5` 含 `enc_injection` 时写入；该电极对瞬间注入的等效噪声电荷，取各作业中最小的；`null` 表示注入的电荷不使该输出变化 |
| `strip_capacitance_pF` | `total.<电极名>` | `float` | pF | 每条的总电容，取自 `junction_capacitance.farad.<电极名>` |
| `strip_capacitance_pF` | `nearest_neighbour` | `float \| null` | pF | 单侧最近邻条间电容，取自 `between_electrodes.farad[0]`，列表为空时为 `null` |
| `strip_capacitance_pF` | `ac_coupling` | `float \| null` | pF | 单条交流耦合电容，取自 `coupling_capacitance.farad`，直连时为 `null` |
| `landau` | `charge`, `area`, `amplitude`, `ToT` | `dict` | $\text{C}$、$\text{V}\cdot\text{s}$、$\text{V}$、$\text{s}$ | `WaveformStatistics.amplitude_fit` 的 `100` 箱朗道拟合结果：`events`（个）、`attempted`、`converged`（`bool`）；优化成功时另有 `mpv`、`mpv_error`、`location`、`location_error`、`xi`、`xi_error`（`mpv_error` 不可得时为 `null` 并附 `mpv_error_missing`），否则另有 `error`；有限值有展宽时另有 `diagnostics`（`bins_filled`、`bin_width`、`data_min`、`data_max`，拟合执行后加 `status`、`valid`、`covariance_status`、`chi2`、`ndf`、`covariance`） |
| `clusters` | `events`, `mean`, `std` | `int`, `float`, `float` | 个 | 多电极器件（`len(electrodes) > 1`）且有选中事例时由 `WaveformStatistics.cluster_size_fill` 写入选中事例团簇大小的均值与样本标准差（`ddof=1`，`< 2` 时只写 `events` 与 `mean`） |
| `spatial_resolution` | `<权重>`（`amplitude`, `area`, `ToT`） | `dict` | 条距倍数与 $\mu\text{m}$ | 多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）写入 `gravity_center_error_fit` 分箱高斯拟合的 `events`（个）、`mean`、`mean_error`、`sigma`、`sigma_error`（条距倍数）、`sigma_um`、`sigma_error_um`（$\mu\text{m}$）与 `eta_corrected`（同上各键加 `in_sample: true`；有效/配对样本 `< 20`、零展宽、拟合失败、缺真值、真值不足 `5` 个相异偏移组或圆周覆盖弧长不足 `0.5` 条距、重建中心无单元内展宽时写 `events` 与 `error`） |
| `spatial_resolution` | `events`, `selected`, `one_cluster`, `no_cluster`, `several_clusters`, `x`, `y`, `outside_array`, `sharing` | `dict` | 个、$\mu\text{m}$、无量纲 | 像素器件（`hits == "signal"`、`device.is_pixel`、无 `resistive_layer`、像素数 $\ge 2$）写入：记录事例数 `events`，其中表选中的 `selected`、没有团簇的 `no_cluster`、多于一个团簇的 `several_clusters`，以及被测事例数 `one_cluster`（选中且恰有一个团簇）；`x`、`y` 为被测事例 `cluster - truth`（$\mu\text{m}$）的 `core_width` 结果（`events`、`sigma68`、`mean`、`sigma`、`sigma_error`、`window`、`window_events` 等），不足 `20` 个值时写 `events` 与 `error`，全部相等时写 `events`、`mean`、`sigma: 0` 与 `error`；`outside_array` 为真值不在阵列内或无真值的记录事例数；`sharing` 为被测事例分享比例的 `events`、`mean`、`std`（`ddof=1`），少于 `2` 个时写 `events` 与 `error` |
| `drift_losses` | `loss`, `mode`, `clusters`, `electron`, `hole`, `gain_electron`, `gain_hole` | `dict` | 个、无量纲 | 只要作业留有逐步漂移记录，分析就会写入此项，即使重建表只有零行。`loss`、`mode` 取自记录；`clusters` 为团簇总数；每个有团簇的组写 `clusters`、出发时的载流子数 `set_off`、路上损失数 `lost`、其中步中点落在 `[0, l_z]` 之外的 `lost_outside` 与 `lost_fraction = lost / set_off`（`set_off` 为 `0` 时不写）。`loss` 为 `"trapping_and_lifetime"` 时 `lost` 是俘获与寿命衰减之和 |
| `deposited_energy` | `events`, `mean`, `std` | `int`, `float`, `float` | 个、$\text{MeV}$、$\text{MeV}$ | 总写入；全部记录事例在灵敏层内沉积能量（各沉积步 `e` 之和）的事例数、均值与样本标准差（`ddof=1`）；`events < 2` 时只写 `events` 与 `error`，原文为 `<count> events in the point, a mean and a spread need at least 2` |

#### 不扫描时为 `analysis/events.h5`，扫描时为 `points/<点名>/analysis/events.h5`

扫描点至少有 `1` 个事例时写出。文件只含该点全部 `selected` 个选中事例的一维数据集：

| 数据集名 | 形状与类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `job` | `(selected,)`, `int64` | 无 | 事例所在作业在该点作业列表中的 0 基下标 |
| `event` | `(selected,)`, `int64` | 无 | 事例在所属作业中的 Geant4 编号 |
| `ToA` | `(selected,)`, `float64` | $\text{s}$ | 过阈到达时间 |
| `ToT` | `(selected,)`, `float64` | $\text{s}$ | 过阈持续时间 |
| `amplitude` | `(selected,)`, `float64` | $\text{V}$ | 基线以上最大脉冲幅度 |
| `baseline` | `(selected,)`, `float64` | $\text{V}$ | 基线均值 |
| `noise` | `(selected,)`, `float64` | $\text{V}$ | 基线总体标准差 |
| `truth` | `(selected,)`, `float64` | $\text{s}$ | 事例在本位置探测器（单位置时为全部）中最早能量沉积步的时刻 |
| `CoG` | `(selected,)`, `float64` | $\text{s}$ | 过阈区间的时间重心 |
| `CFD<percent>` | `(selected,)`, `float64` | $\text{s}$ | 恒比定时时刻，`<percent>` 为 `100 * part` 取六位有效数字 |
| `noise_only`（多位置为每个槽位一列） | `(selected,)`, `bool` | 无 | 多位置定时实验写入；该槽位在该事例是否为纯噪声道（所有电极都是噪声） |

#### `<实验文件夹>/analysis/points.json`

有结果的扫描点多于 `1` 个时写出（2 空格缩进 JSON 数组，每个点占一个对象）：

| 键名 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- |
| `point` | `str` | 无 | 点名 |
| `<变化扫描选项>` | 原选项类型 | 原选项单位 | 仅列出各点之间取值有差异的选项键（按字典序） |
| `events` | `int` | 个 | 该点收集效率样本的事例数 |
| `left_out` | `int` | 个 | 该点未计入收集效率样本的事例数，没有时为 `0` |
| `efficiency`, `efficiency_error` | `float \| null` | 无 | 收集效率均值及均值标准误；无效率结果时为 `null` |
| `selected` | `int` | 个 | 选中事例数 |
| `<通道>`（`ToA`、`CoG`、`CFD<percent>`） | `{"sigma68", "sigma", "sigma_error"}`（各为 `float`） | $\text{s}$ | 该点存在 `timing.times` 时写入 |
| `energy_resolution` | `dict` | 无量纲 | 总写入；`charge`、`amplitude` 中有结果者各为 `{"resolution", "core_resolution"}`，没有结果者省略 |
| `equivalent_noise_charge` | `{<电极名>: float \| null}` | $e$ | 该点的 `result.json` 有它时写入，内容相同 |
| `strip_capacitance_pF` | `dict` | pF | 单点结果提供条电容时，保留 `total`、`nearest_neighbour`、`ac_coupling` |
| `landau` | `dict` | $\text{C}$、$\text{V}$ | 设计，未实现；`charge`、`amplitude` 中有朗道拟合结果者各为 `{"mpv", "xi"}`，无结果者省略 |
| `spatial_resolution` | `dict` | $\mu\text{m}$ | 设计，未实现；多电极条形器件存在幅度重心残差拟合结果时写入 `{"sigma_um", "sigma_error_um"}` |

#### 绘图输出

| 文件路径 | 生成条件 | 内容 | 坐标单位 |
| --- | --- | --- | --- |
| 不扫描时为 `analysis/plots/efficiency.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/efficiency.png`、`.pdf` | 收集效率样本数 $\ge 2$ | 收集效率样本里全部事例每进入漂移的对收集电荷（无增益时即电荷收集效率）的 `60` 箱直方图、均值黑色虚线；没有对进入漂移、记在 `left_out` 的事例不在图中；图例写事例数 `<N> events` 与均值 `mean <均值>` | 横轴 `Charge collection efficiency`（存在任一事例值大于 `1 + 10⁻⁶` 时为 `Collected charge per pair`，均无量纲），纵轴 `Events` |
| 不扫描时为 `analysis/plots/amplitude.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/amplitude.png`、`.pdf` | 选中事例数 $\ge 2$ | 选中事例基线以上脉冲幅度的 `60` 箱直方图（箱取在幅度与阈值合起来的范围上）、`amplitude_threshold` 黑色虚线；图例写 `<n> of <N> events`（`<n>` 为选中数，`<N>` 为由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5` 的事例数）和阈值 `threshold <阈值> mV` | 横轴 `Amplitude [mV]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/time_difference.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/time_difference.png`、`.pdf` | `timing.times` 全部算出 | 最多 `3 × 4` 子图展示 `ToA`、`CoG` 与前 `10` 个 `CFD*` 通道相对 `truth` 的时间差分布（`mean ± 8 * sigma` 分 `64` 箱）、末轮拟合窗口阴影与黑色截断高斯拟合曲线；每幅小标题写通道名，左上角写 `sigma68`、`sigma` 与窗内事例数；多位置定时实验每个位置的这张图在 `plots/<位置>/` 下，$\Delta t$ 每对位置另画一张 `plots/pair_time_difference_<a>_<b>.png`、`.pdf`，`dut-ref` 显示 S+B 末轮窗口内的 64 箱直方图及其拟合，其他位置对叠加 S + B（各位置都选中的事例）、S、B 三条分布（图例写各自事例数和落在横轴之外的个数），拟合曲线画 S 的，相对 `truth` 的分布只用 S | 横轴 `<通道名> - truth [ps]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/resolution_of_fraction.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/resolution_of_fraction.png`、`.pdf` | `timing.times` 全部算出 | 各 `CFD*` 通道的截断高斯拟合 `sigma`（黑色实心圆，带误差棒）与 `sigma68`（黑色空心方块）随恒比比例变化 | 横轴 `CFD fraction`（无量纲），纵轴 `Time resolution [ps]` |
| 不扫描时为 `analysis/plots/landau_<量>.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/landau_<量>.png`、`.pdf`、`.root` | 对应量的有限值有展宽 | `<量>` 取 `charge`、`area`、`amplitude`、`tot`（`ToT` 的图）：`100` 箱直方图；朗道拟合优化成功时加 ROOT 朗道拟合曲线并标明 `MPV` 与尺度宽度 $\xi$ 及各自误差，否则标 `no Landau fit` | 横轴依次为 `Collected charge [fC]`、`Pulse area [mV ns]`、`Amplitude [mV]`、`ToT [ns]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/binned_time_difference.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/binned_time_difference.png`、`.pdf`、`.root` | 至少一个定时通道有效样本 $\ge 20$ 且高斯拟合成功 | 调用 `WaveformStatistics.time_resolution_fit` 绘制各定时通道 `time - truth` 分箱直方图（`CFD*` 取 `[2%, 98%]` 分位 `30` 箱，其余 `100` 箱）与 ROOT `'gaus'` 拟合曲线 | 横轴 `<通道名> - truth [ps]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/cluster_size.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/cluster_size.png`、`.pdf`、`.root` | `len(electrodes) > 1` 且选中事例 $\ge 1$ | 调用 `WaveformStatistics.cluster_size_fill` 绘制选中事例团簇大小在 `[0, max(11, max_size + 2))` 上的整型直方图 | 横轴 `Cluster size`（个），纵轴 `Events` |
| 不扫描时为 `analysis/plots/gravity_center_<权重>.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/gravity_center_<权重>.png`、`.pdf`、`.root` | 多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）且有效样本 $\ge 1$ | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：每根读出条细分 `10` 箱（封顶 `[20, 1000]`）的一维重心分布 | 横轴 `Cluster centre [strip]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/gravity_center_error_<权重>.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/gravity_center_error_<权重>.png`、`.pdf`、`.root` | 多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）且有效配对样本 $\ge 20$ 且拟合成功 | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：中位数 `± 1` 条距内 `100` 箱空间残差直方图与 ROOT `'gaus'` 拟合曲线，标出条距与 $\mu\text{m}$ 下的 $\sigma$ | 横轴 `Centroid residual [pitch]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/eta_corrected_error_<权重>.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/eta_corrected_error_<权重>.png`、`.pdf`、`.root` | 多电极条形器件、真值至少 `5` 个相异偏移组且圆周覆盖弧长 `>= 0.5` 条距、重建偏移非单一值、配对样本 $\ge 20$ 且拟合成功 | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：经 Turchetta $\eta$ 位置修正后的空间残差直方图与 ROOT `'gaus'` 拟合曲线 | 横轴 `Centroid residual after eta [pitch]`，纵轴 `Events` |
| 不扫描时为 `analysis/plots/eta_calibration_<权重>.png`、`.pdf`、`.root`，扫描时为 `points/<点名>/analysis/plots/eta_calibration_<权重>.png`、`.pdf`、`.root` | 等间距多电极条形器件（`hits == "signal"` 且读出条 $\ge 2$）且有效配对样本 $\ge 1$ | `<权重>` 取 `amplitude`、`area`、`tot`（`ToT` 权重的图）：真值与重建重心的单元内偏移 `[-0.5, 0.5)` 二维 `20 × 20` 箱 $\eta$ 位置校准直方图 | 横轴 `True intra-cell offset [pitch]`，纵轴 `Reconstructed intra-cell offset [pitch]`，色标 `Events` |
| 不扫描时为 `analysis/plots/pixel_residual.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/pixel_residual.png`、`.pdf` | 像素器件（`hits == "signal"`、`device.is_pixel`、无 `resistive_layer`、像素数 $\ge 2$） | 左右两幅：被测事例 `cluster_x - x_truth` 与 `cluster_y - y_truth` 的直方图，两幅共用同一横轴范围与 `60` 箱；有核心宽度时灰带为最后一轮拟合窗，黑线为拟合高斯，并标出 `sigma68`、`sigma` 及误差（$\mu\text{m}$） | 横轴 `Cluster x - truth [μm]`、`Cluster y - truth [μm]`，纵轴 `Events`（线性） |
| 不扫描时为 `analysis/plots/pixel_events.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/pixel_events.png`、`.pdf` | 同上 | 每个像素一格、$x$ 与 $y$ 等比例：真值落在该像素内的记录事例数 | 横轴 `True x [μm]`，纵轴 `True y [μm]`，色标 `Events`（线性） |
| 不扫描时为 `analysis/plots/pixel_response.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/pixel_response.png`、`.pdf` | 同上 | 每个像素一格、$x$ 与 $y$ 等比例：真值落在该像素内的被测事例的平均团簇幅度（团簇各像素 `amplitude` 之和）；没有这样事例的像素留白 | 横轴 `True x [μm]`，纵轴 `True y [μm]`，色标 `Mean cluster amplitude [mV]`（线性） |
| 不扫描时为 `analysis/plots/pixel_sharing.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/pixel_sharing.png`、`.pdf` | 同上 | 每个像素一格、$x$ 与 $y$ 等比例：真值落在该像素内的被测事例的平均分享比例 $1 - A_{\text{seed}} / \sum A$；没有这样事例的像素留白 | 横轴 `True x [μm]`，纵轴 `True y [μm]`，色标 `Mean shared fraction`（线性） |
| 不扫描时为 `analysis/plots/drift_loss_depth.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/drift_loss_depth.png`、`.pdf` | 这个点的作业留有逐步漂移记录、`loss` 不为 `"none"` 且损失数之和大于 `0` | 各组（电子、空穴、增益电子、增益空穴，有团簇的才画）每个深度箱里损失的载流子数，阶梯线；深度是步中点，是估计的位置 | 横轴 `Estimated depth of the loss [μm]`，纵轴按 `loss` 为 `Carriers lost to trapping`、`Carriers lost to lifetime decay` 或 `Carriers lost to trapping and lifetime decay`（线性） |
| 不扫描时为 `analysis/plots/<位置>/trigger_amplitude.png`、`.pdf`，扫描时为 `points/<点名>/analysis/plots/<位置>/trigger_amplitude.png`、`.pdf` | 多位置点，该位置各作业的触发文件都是 `mode = "edge"`（`all` 模式不画）；各作业的 `source` 与 `slope` 不同则报错 | 与每个 `trigger` 节点的同名图同法（见[触发](../core/trigger.md)），但合并这个点全部作业的事例：触发通道朝触发方向的幅度，被记录（事例号在 `trigger.<位置>.h5` 中）与被丢弃的事例各一条直方图，共用 `60` 个箱；各作业的电平相同画一条黑色虚线，不同则把最低到最高涂成灰带，图例写 `level <电平> mV` 或 `level <最低> to <最高> mV` | 横轴 `Amplitude [mV]`，纵轴 `Events` |
| `<实验文件夹>/analysis/plots/trend.png`、`.pdf` | 有结果的扫描点多于 `1` 个、变化选项恰有 `1` 个且取值均为非布尔数值 | 按扫描变量升序绘制左右双图：左图为收集效率或每沉积对收集电荷及误差棒，右图为各 `CFD*` 通道的 `sigma` 及误差棒（多通道对称横向错开以缓解横向叠压，≤9 通道图例置顶部留白区、>9 通道置轴上方外侧），每个通道一条线 | 横轴为已知物理量与单位（如 `Reverse bias [V]`），未登记键写原键名；左图纵轴 `Charge collection efficiency`（存在任一点均值大于 `1 + 10⁻⁶` 时为 `Collected charge per pair`），右图纵轴 `Time resolution [ps]` |
| `<实验文件夹>/analysis/plots/energy_resolution.png`、`.pdf` | 同 `trend` | 按扫描变量升序，左图收集电荷、右图读出幅度，各画 `resolution`（黑色圆点实线）与 `core_resolution`（蓝色方点虚线）；缺该量结果的点在该幅中省略 | 横轴同 `trend`；纵轴 `Energy resolution of the charge`、`Energy resolution of the amplitude`（无量纲，下限 `0`） |
| `<实验文件夹>/analysis/plots/equivalent_noise_charge.png`、`.pdf` | 同 `trend`，且至少一个点有 `equivalent_noise_charge` | 按扫描变量升序，各电极的等效噪声电荷，圆点连线；在每个点上相对差都不超过 `1e-3` 的电极合成一条线，图例写出电极名或 `<第一个> and <其余个数> alike`，超过 `8` 条线时没有图例 | 横轴同 `trend`；纵轴 `Equivalent noise charge [electrons]`，下限 `0` |
| `<实验文件夹>/analysis/plots/currents.png`、`.pdf` | 有结果的扫描点多于 `1` 个，且至少一个点有记录事例 | 每个点一条曲线：该点全部记录事例的平均感应电流（各电极电流之和，对事例取平均）随时间；输入为各作业 `current` 节点里的 `current.h5`；没有记录事例的点省略 | 横轴 `Time [ns]`（自 primary 产生起算，箱中心），纵轴 `Mean induced current [μA]` |
| `<实验文件夹>/analysis/plots/deposited_energy.png`、`.pdf` | 有结果的扫描点多于 `1` 个，且至少一个点有记录事例 | 每个点一条阶梯直方图：该点全部记录事例在灵敏层内的沉积能量分布，各点同用 `60` 个箱；输入为各作业 `deposit` 节点里的 `deposit.h5`；图例 `<曲线名>: <N> events`；没有记录事例的点省略 | 横轴 `Deposited energy [keV]`，纵轴 `Events` |
