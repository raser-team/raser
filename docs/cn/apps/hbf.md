# 氢硼聚变（`apps/hbf`）

`hbf`（Hydrogen–Boron Fusion，氢硼聚变 $\text{p}\text{–}{}^{11}\text{B}$，在 `raser_app` 包里）是面向激光或加速器驱动氢硼聚变 $\alpha$ 粒子诊断的专用应用。它以 SiC AC-LGAD（碳化硅交流耦合低增益雪崩探测器）像素器件为主体，读取 [探测器组件（`components/device`）](../components/device.md)、[能量沉积组件（`components/deposit`）](../components/deposit.md)、[前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md) 和 [触发组件（`components/trigger`）](../components/trigger.md)，依次走完 [`field`](../stages/field.md)、[`deposit`](../stages/deposit.md)、[`current`](../stages/current.md)、[`readout`](../stages/readout.md)、[`digitizer`](../stages/digitizer.md)、[`trigger`](../stages/trigger.md)、[`reconstruction`](../stages/reconstruction.md) 和 [`analysis`](../stages/analysis.md) 八个环节，输出聚变 $\alpha$ 粒子在像素阵列上的击中时间和流强分布。

## 装置与通用范式

学术界在激光或质子束驱动的氢硼无中子聚变（$\text{p} + {}^{11}\text{B} \to 3\alpha + 8.68\ \text{MeV}$）实验中，在靶室周围布置耐强电磁脉冲、抗辐照且对可见光盲的宽禁带碳化硅（4H-SiC）探测器，利用飞行时间法（Time-of-Flight，ToF）与像素化空间读出同时测量聚变产生的几 $\text{MeV}$ $\alpha$ 粒子的到达时刻与角分布流强，以标定聚变反应产额与能谱。

在 RASER 的 `hbf` 中，聚变源 `fusion/pB11_alpha` 由 `raser_app.hbf.spectrum.alpha_energies` 按两步级联衰变 $\text{p} + {}^{11}\text{B} \to {}^{12}\text{C}^* \to \alpha_1 + {}^{8}\text{Be}^* \to 3\alpha$ 抽样生成：入射质子实验室动能取 $T_p = 0.675\ \text{MeV}$（对应 ${}^{12}\text{C}^*$ 的 $16.576\ \text{MeV}$、$J^\pi = 2^-$、$T = 1$ 共振态 [2, 3]）；中间态 ${}^{8}\text{Be}^*$ 取第一激发态 $2^+$ 的 Breit–Wigner 分布，激发能 $E_x = 3.03 \pm 0.01\ \text{MeV}$、质心全宽 $\Gamma = 1.513 \pm 0.015\ \text{MeV}$ [4]；基态 $\alpha_0$ 道因宇称守恒（$2^- \to 0^+ + 0^+$）禁戒而不计，衰变方向取各向同性并对 $4\pi$ 全立体角积分（给出实验室系 $4\pi$ 平均能谱而非单一探测器极角上的微分谱，未计文献 [5] 中的 $\ell = 3$ 角关联）；核质量由 AME2020 原子质量 [6] 与 CODATA 2018 常数 [7] 换算（反应 $Q = 8.682\ \text{MeV}$，初级 $\alpha$ 峰约在 $4.1\ \text{MeV}$，200 点等概率分位表覆盖 `0.0609` 至 `6.3229 MeV`）。$\alpha$ 粒子从聚变靶源射向距离为 $L_{\text{ToF}}$ 的 SiC AC-LGAD 像素器件。焊盘 $k$ 测得的 $\alpha$ 粒子击中时间 $t_{\text{hit}}$、由它反推的动能 $E_{\text{ToF}}$ 与时间箱 $[t, t + \Delta t)$ 内的粒子流强 $\Phi_k(t)$ 为：

$$\text{p} + {}^{11}\text{B} \longrightarrow 3\,{}^{4}\text{He} + 8.68\ \text{MeV}, \qquad t_{\text{hit}} = t_{0} + \frac{L_{\text{ToF}}}{\beta c}, \quad \beta = \sqrt{1 - \left(\frac{m_{\alpha} c^2}{m_{\alpha} c^2 + E_{\alpha}}\right)^2}, \qquad E_{\text{ToF}} = m_{\alpha} c^2 \left(\frac{1}{\sqrt{1 - \left(\frac{L_{\text{ToF}}}{c\,(t_{\text{hit}} - t_0)}\right)^2}} - 1\right), \qquad \Phi_k(t) = \frac{N_k(t,\, t + \Delta t)}{A_k\,\Delta t} \tag{1}$$

其中：

- $t_0$：聚变反应发生时刻，$\text{s}$，模拟里取 $0$；$L_{\text{ToF}}$ 为靶源到像素器件入射面的飞行距离，$\text{m}$（仅支持 `along_beam` 中 `source` 到首个无倾角槽位间全为 `gap` 且无自定义 `source.at`/`towards` 的轴向装置，否则报错）；
- $m_{\alpha} c^2$、$E_{\alpha}$：$\alpha$ 粒子静止能量（$3727.379\ \text{MeV}$）与动能，$\text{MeV}$；$c = 299792458\ \text{m/s}$。用非相对论的 $L_{\text{ToF}}\sqrt{m_{\alpha}/2E_{\alpha}}$ 在 $1$ 至 $5.8\ \text{MeV}$、$1\ \text{m}$ 上会短 $29$ 至 $70\ \text{ps}$；
- $t_{\text{hit}}$：$\alpha$ 粒子的击中时刻，取被击中焊盘（幅度最大的焊盘）的过阈时刻 `ToA`，$\text{s}$；$E_{\text{ToF}}$ 是它按飞行距离反推的动能，$\text{MeV}$；
- $N_k(t, t + \Delta t)$：焊盘 $k$ 在时间箱 $[t, t + \Delta t)$ 内的击中数，个，即 $t \le t_{\text{hit}} < t + \Delta t$ 的击中；恰好落在边界上的击中计入右侧的箱，最晚的击中落在最后一个箱内；每个事例一颗 $\alpha$，只记一个击中，不处理堆积；没有 `ToA` 的击中只计入 `hits`，不进 $N_k$；
- $A_k$：焊盘 $k$ 的面积，$\text{cm}^2$，按器件文件 `resistive_layer.pads` 里它所占的 RC 格点数乘格点的 $p_x p_y$（$\mu\text{m}^2$）再乘 $10^{-8}$；
- $\Delta t$：流强统计时间箱宽度，$\text{s}$；
- $\Phi_k(t)$：焊盘 $k$ 在时刻 $t$ 的 $\alpha$ 粒子流强，按该扫描点的击中数、焊盘面积和时间箱宽度计算，$\text{cm}^{-2}\cdot\text{s}^{-1}$。

SiC AC-LGAD 器件中的雪崩倍增由 [`core/current`](../core/current.md) 的 `CalCurrentGain`（配合 4H-SiC `"Hatakeyama"` 碰撞电离模型）计算，阻性层与介电耦合层的电荷共享网络由 [`core/field/circuit_parameters.py`](../core/field.md) 的 `device_grid` 构建。文献出处：

- [1] L. Giuffrida et al., “High-current stream of energetic $\alpha$ particles from laser-driven proton-boron fusion”, *Phys. Rev. E* 101 (2020) 013204, doi:10.1103/PhysRevE.101.013204（氢硼聚变 $\alpha$ 粒子产生与 SiC 飞行时间诊断）。
- [2] J. H. Kelley, J. E. Purcell, C. G. Sheu, “Energy levels of light nuclei $A = 12$”, *Nucl. Phys. A* 968 (2017) 71–253, Table 12.19, doi:10.1016/j.nuclphysa.2017.07.015（${}^{12}\text{C}$ $16.576\ \text{MeV}$、$2^-$ 共振态）。
- [3] H. W. Becker, C. Rolfs, H. P. Trautvetter, “Low-energy cross sections for $^{11}\text{B}(p, 3\alpha)$”, *Z. Phys. A* 327 (1987) 341–355, doi:10.1007/BF01284459（$T_p = 0.675\ \text{MeV}$ 共振截面与反应道）。
- [4] D. R. Tilley et al., “Energy levels of light nuclei $A = 8, 9, 10$”, *Nucl. Phys. A* 745 (2004) 155–362, Table 8.9, doi:10.1016/j.nuclphysa.2004.09.059（${}^{8}\text{Be}$ $2^+$ 能级 $3.03 \pm 0.01\ \text{MeV}$、$\Gamma_{\text{c.m.}} = 1513 \pm 15\ \text{keV}$）。
- [5] S. Stave et al., “Understanding the $^{11}\text{B}(p,\alpha)\alpha\alpha$ reaction at the 0.675 MeV resonance”, *Phys. Lett. B* 696 (2011) 26–29, doi:10.1016/j.physletb.2010.12.015（级联衰变机制、$2^-$ 态 $\alpha_0$ 宇称禁戒与 $\ell = 3$ 角关联）。
- [6] M. Wang et al., “The AME 2020 atomic mass evaluation (II)”, *Chin. Phys. C* 45 (2021) 030003, doi:10.1088/1674-1137/abddaf（${}^{1}\text{H}$、${}^{4}\text{He}$、${}^{8}\text{Be}$、${}^{11}\text{B}$ 原子质量）。
- [7] E. Tiesinga et al., “CODATA Recommended Values of the Fundamental Physical Constants: 2018”, *Rev. Mod. Phys.* 93 (2021) 025010, doi:10.1103/RevModPhys.93.025010（原子质量单位 $u$ 与电子质量 $m_e$）。

## 用到的环节和组件

### 环节

- [`field`](../stages/field.md)：复用 SiC AC-LGAD 像素器件在工作偏压下的电场、增益层分布与权重场节点；找不到场时在作业开始前补算，存进 `./<器件>/field/nodes/<节点号>/`。
- [`deposit`](../stages/deposit.md)：用 Geant4 模拟氢硼聚变源发出的 $\alpha$ 粒子在靶室几何与 SiC AC-LGAD 像素器件表层的能量沉积与电离对生成。
- [`current`](../stages/current.md)：模拟电子和空穴在 SiC 倍增场中的漂移与 `"Hatakeyama"` 雪崩倍增，计算各 RC 格点的感应电流。
- [`readout`](../stages/readout.md)：将感应电流送入 AC-LGAD 的二维阻性层与交流耦合电容网格（`device_grid`）及前端放大器链，求解各像素通道的输出电压波形。
- [`digitizer`](../stages/digitizer.md) 与 [`trigger`](../stages/trigger.md)：对各像素通道波形做数字化采样量化与过阈触发判选。
- [`reconstruction`](../stages/reconstruction.md)：读 `digitizer.h5` 里被 `trigger` 记录的事例，把量化码换回电压（$\text{V}$），从像素波形中提取每个击中的到达时刻（`ToA`、`CFD`）、幅度与像素团簇位置。
- [`analysis`](../stages/analysis.md)：`hbf` 自带每个扫描点的写法：每个被选中的事例取幅度最大的焊盘为击中焊盘，记下它的 `ToA`、`CFD50` 与幅度，按式 (1) 由 `ToA` 和 `target_chamber` 的飞行距离反推 $E_{\text{ToF}}$，再按 `analysis.time_bin_ns` 分箱统计各焊盘的流强。

### 组件

- [探测器组件（`components/device`）](../components/device.md)：提供配置了 `"material": "SiC"`、`"electrodes": "pixel"`、`"enable_gain": true`、`"avalanche_model": "Hatakeyama"` 与 `"resistive_layer"`（含 `"coupling"` 介电层）的 SiC AC-LGAD 像素器件定义。
- [能量沉积组件（`components/deposit`）](../components/deposit.md)：提供氢硼聚变 $\alpha$ 粒子源与飞行时间靶室 Geant4 装置定义。
- [前端读出电路组件（`components/readout`）](../components/readout.md)、[数字化器组件（`components/digitizer`）](../components/digitizer.md)、[触发组件（`components/trigger`）](../components/trigger.md)：提供多通道前端放大器链、数字化采样和触发阈值配置。

## 跑法与配置

从源码仓库复制 `hbf` 示例后运行应用。器件由 `config.json` 的 `device` 指定。要扫描器件偏压或阻性层方阻，在对应环节填写列表，例如 `field` 中的 `"voltage": [400, 500]`。命令行用法见[命令行接口](../cli.md#命令)。

```bash
raser new --from hbf ./hbf
raser hbf
```

实验配置写在 `./hbf/config.json` 中，按环节分段。这个情景需要三类组件：SiC AC-LGAD 像素器件（器件组件），氢硼聚变产生的 α 粒子源 `fusion/pB11_alpha` 和靶室到器件的飞行距离装置 `target_chamber`（都是能量沉积组件），示例在 `deposit.g4setup` 用 `name` 选择靶室，用字符串 `source` 选择粒子源。下面只摘和本页有关的段；内置模板 `hbf` 的 `config.json` 里八段都写全。

```json
{
  "workflow": "hbf",
  "device": "LBNL-SiC-AC-LGAD",
  "field": {
    "voltage": null,
    "irradiation_flux": null,
    "mode": "full"
  },
  "deposit": {
    "g4setup": {
      "name": "target_chamber",
      "source": "fusion/pB11_alpha"
    }
  },
  "readout": {
    "amplifier": "SantaCruz+Gali52+Termination50",
    "sheet_resistance": null
  },
  "digitizer": {
    "device": "MXR608A",
    "sampling_rate_GSps": 16,
    "full_scale_V": null,
    "offset_V": null
  },
  "trigger": {
    "device": null,
    "mode": "edge",
    "source": "CH1",
    "slope": "rising",
    "level_V": null
  },
  "reconstruction": {
    "threshold": 10.0,
    "amplitude_threshold": 10.0
  },
  "analysis": {
    "time_bin_ns": 1.0
  }
}
```

使用者能设的配置键如下表。“示例里的值”是 内置模板 `hbf` 的 `config.json` 写的值；`config.json` 缺了要用的键时报错，指出缺的“段.键”：

| 段.键 | 示例里的值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `field.voltage` | `null`（取器件文件里的偏压） | $\text{V}$ | SiC AC-LGAD 像素器件反向偏置电压 |
| `field.irradiation_flux` | `null`（取器件文件里的辐照注量，器件文件没有 `defect` 块时为 `0`） | $\text{cm}^{-2}$ | 器件辐照注量（$1\ \text{MeV}$ 中子等效注量） |
| `field.mode` | `"full"` | 无 | 场的解法，见 [`field`](../stages/field.md) |
| `deposit.g4setup` | `{"name": "target_chamber", "source": "fusion/pB11_alpha"}` | 无 | Geant4 装置与它的源 |
| `readout.amplifier` | `"SantaCruz+Gali52+Termination50"` | 无 | 以 `+` 连接的前端放大器与终端负载组件链 |
| `readout.sheet_resistance` | `null`（取器件文件里阻性层的方块电阻） | $\Omega$ | 覆盖 AC-LGAD 阻性电荷共享层的方块电阻 |
| `digitizer.device` | `"MXR608A"` | 无 | 数字化器组件 `MXR608A` |
| `digitizer.full_scale_V`, `digitizer.offset_V` | `null`, `null` | $\text{V}$ | 量程由每个作业的波形各定一次（见[数字化环节](../stages/digitizer.md)）；$\alpha$ 脉冲高到伏量级，事先不知道大小 |
| `digitizer.sampling_rate_GSps` | `16` | $\text{GS/s}$ | 采样率 |
| `trigger.mode`, `trigger.source`, `trigger.slope` | `"edge"`, `"CH1"`, `"rising"` | 无 | 在 `CH1` 上升沿触发 |
| `trigger.level_V` | `null` | $\text{V}$ | 每个作业根据波形确定一次触发电平。程序将基线与 5 倍噪声相加，再将电平向上取整到 3 位有效数字，取整方向远离基线。取整规则与量程无关（见[触发环节](../stages/trigger.md#由波形定电平)）。噪声均方根 $2.2$ 至 $2.7\ \text{mV}$，电平约 $11$ 至 $14\ \text{mV}$ |
| `reconstruction.threshold`, `reconstruction.amplitude_threshold` | `10.0`, `10.0` | $\text{mV}$ | 像素波形过阈定时阈值与团簇种子通道幅度阈值（在被 `trigger` 记录的事例里找到种子的记为 `selected`） |
| `analysis.time_bin_ns` | `1.0` | $\text{ns}$ | 式 (1) 流强的时间箱宽 $\Delta t$，须为正有限实数（非布尔、换算为秒后大于零，且所涉时间箱数乘焊盘数不超过 $10^7$），否则在写结果前报错 |

其余底层物理与数值参数（4H-SiC 电子-空穴对产生能 `7.83 eV`（A. Gsponer et al., NIM A 1064 (2024) 169412, doi:10.1016/j.nima.2024.169412）与 Fano 因子 `0.128`（S. K. Chaudhuri, K. J. Zavalla, K. C. Mandal, Appl. Phys. Lett. 102 (2013) 031109, doi:10.1063/1.4776703）、漂移时间窗与时间步长档位、`ngspice` 噪声分析频率下限 `1e3 Hz` 与前端温度 `27 °C`）写死在 `core` 各模块代码里。迁移率模型按名字注册，器件文件按名字选用；4H-SiC 缺省选用 `"Das"`。

## 输出

结果存放在 `./hbf/` 下（存放结构见[架构总纲](../architecture.md#结果)）：各环节节点按输入指纹存放在 `./hbf/nodes/<环节>/<节点号>/`（各带一份 `node.json`；`deposit` 到 `reconstruction` 每个作业一个节点，`analysis` 每个扫描点一个节点），按扫描点命名的软链接视图位于 `./hbf/points/latest/<点名>/<环节>/<作业号>`（`points/latest/<点名>/field` 和 `points/latest/<点名>/analysis` 各是一个软链接），参数表为 `./hbf/points.json`，器件场节点存放在 `./<器件>/field/nodes/<节点号>/`，跨点统计与趋势图存放在 `./hbf/analysis/` 下。

输出的数据文件与图像如下表：

| 文件名 | 写出环节 | 内容 | 单位 |
| --- | --- | --- | --- |
| `deposit.h5`, `current.h5`, `readout.h5`, `digitizer.h5`, `trigger.h5`, `reconstruction.h5` | `deposit` 至 `reconstruction` | 各作业节点内记录的 $\alpha$ 粒子沉积步、AC-LGAD 各像素感应电流、耦合读出电压波形、数字化量化码（格式见[`stages/digitizer`](../stages/digitizer.md)）、被触发记录的事例号 `event`（`int64`）与逐事例像素定时/幅度重建表 | 坐标 $\mu\text{m}$，时间 $\text{s}$，能量 $\text{MeV}$，电流 $\text{A}$，电压 $\text{V}$ |
| `points/latest/<点名>/analysis/result.json` | [`analysis`](../stages/analysis.md) | `collection` 为每进入漂移的沉积对收集电荷（各电极净感应电荷之和的绝对值除以进入漂移的对数与元电荷 $e$ 之积，开启倍增时可超过 `1`；对子全生在导电区、没有对进入漂移的事例没有收集效率，不计入样本，其个数记在 `left_out`）；另含电荷与击中幅度的能量分辨、沉积能量、选中事例数，`pads` 下各焊盘的击中数 `hits` 和其中带 `ToA` 的 `timed`、`ToA` 均值与标准差（流强与击中时刻图只统计 `timed` 的击中），`tof` 下的飞行距离与时间箱 | 时间 $\text{s}$，距离 $\text{m}$，能量 $\text{MeV}$ |
| `points/latest/<点名>/analysis/hits.h5` | [`analysis`](../stages/analysis.md) | 每个击中一行：`job`、`event`、`pad`（`int64`，属性 `pads` 是焊盘名）、`ToA`、`CFD50`、`truth`（该事例最早的沉积时刻）、`amplitude`、`energy_tof` | 时间 $\text{s}$，电压 $\text{V}$，能量 $\text{MeV}$ |
| `points/latest/<点名>/analysis/plots/` 中的 `hit_time`、`flux`、`energy_tof`（各有 `.png` 和 `.pdf`） | [`analysis`](../stages/analysis.md) | 各焊盘 `ToA` 直方图、各焊盘流强 $\Phi_k(t)$（两张图都是每个焊盘一栏、共用时间轴）、$E_{\text{ToF}}$ 直方图 | |

关于 `collection` 的示例数值：默认器件 `LBNL-SiC-AC-LGAD` 在 `500 V`、无辐照俘获下采用一维平面倍增模型（前表面起 `P++` `0–0.3 μm`、`N+` 增益层 `0.3–0.8 μm`、`N-` 体区 `0.8–75.8 μm`，体区额外倍增对数 $G_{\text{bulk}} \approx 5.6650$，即平台 $1 + G_{\text{bulk}} \approx 6.6650$）。实跑默认 `5` 事例（`--seed 12345`）时，在 `target_chamber` 设 `maxstep = 2 μm` 的离散步长下，5 颗 $\alpha$ 记录到的最浅沉积步中点深度为 `0.899 μm`（均落在 `0.8 μm` 之后的体区增益平台且充分收集），因此给出 `collection.mean = 6.6650`、`collection.spread = 5.3e-13`（与数值舍入误差量级相符，并非程序出错；5 个事例的对子全部进入漂移，分母 `sensitive_pairs` 与全部对数 `pairs` 相等）；当事例间的沉积加权增益或收集程度存在差异时，可能产生物理展宽（例如另一组不同种子与历史版本的 20 事例运行 `-s 4 --seed 1` 给出 `mean = 6.16`、`spread = 1.64`）。
