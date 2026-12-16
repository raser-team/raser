# 快速入门

## 1. 安装

纯 Python 主包可直接安装（Python 3.11）：

```bash
pip install raser
```

主包包含 `raser`、`raser_bench`、`raser_app` 三个包及器件、场求解（DEVSIM）、网格（Gmsh，Linux `aarch64` 平台除外）、载流子输运、绘图等依赖。Geant4 粒子输运是可选高级扩展：用 `pip install "raser[geant4]"` 安装 `g4ppyy` 绑定，并另备 Geant4 本体（`env/install_conda.sh` 或设置 `RASER_GEANT4_INSTALL`）；`ngspice` 是外部可执行程序，当电路超出[线性求解范围](core/readout.md)时，`readout` 波形和噪声谱求解以及 `readout --draw impulse|impulse_response|network` 才需要它，可用 `env/install-ngspice.sh` 或 conda 单独安装。未安装这些可选扩展时，运行到相应命令会报出缺失依赖及安装提示。

需要从源码搭建包含 Geant4、ROOT 与 ngspice 的完整环境时，在干净 shell（例如集群登录节点）里，`conda` 默认不在 `PATH` 中，直接运行会报错退出（`Put conda on PATH or source its conda.sh before running this script.`）；需先把 `conda` 加入 `PATH` 或先 `source <conda>/etc/profile.d/conda.sh`（例如在 IHEP 集群上先执行 `source /cvmfs/common.ihep.ac.cn/software/anaconda/miniconda3-202505/etc/profile.d/conda.sh`），再运行安装脚本：

```bash
env/install_conda.sh
```

## 2. 激活

在本地终端激活环境，集群上改用 CVMFS 激活脚本，然后检查版本：

```bash
source env/setup.sh
# 集群上使用：
source env/setup_cvmfs.sh

raser --version
```

在集群上如果运行本地脚本 `source env/setup.sh`，`raser --version` 虽会打印版本，但会输出 `Warning from raser setup: put geant4-config on PATH, or set RASER_GEANT4_INSTALL, GEANT4_INSTALL, or GEANT4_DIR`（此时 Geant4 不可用）；改用 `source env/setup_cvmfs.sh`（或显式设置 `RASER_GEANT4_INSTALL`）即可消除该告警。

## 3. 第一次运行

命令把 project 建在当前目录下，所以先进入一个专门放结果的空目录（例如 `work/`），以下命令都在这里运行：

```bash
mkdir -p work && cd work
raser signal HPK-Si-PiN
```

它模拟 Sr90 放射源发出的电子穿过 `HPK-Si-PiN`：电子在器件里留下电荷，电荷漂移产生电流，经放大、采样、触发后被记录，最后统计出电荷收集效率和相对真实时刻的时间分辨。当前目录下还没有 `HPK-Si-PiN/` 时，命令先把内置模板 `HPK-Si-PiN` 复制成 `./HPK-Si-PiN/`，打印一行 `<当前目录>/HPK-Si-PiN: a new project, from the built-in template HPK-Si-PiN: field/config.json, signal/config.json, timeres/config.json, timeres-coincidence/config.json, timeres-ref/config.json`，再接着运行。所有设置都写在 `./HPK-Si-PiN/signal/config.json` 里，结果也存在 `./HPK-Si-PiN/` 下；以后再运行同一条命令直接用这份，改过的设置不会被模板覆盖。

## 4. 链上每一步的结果

### 4.1 field

第一次用到这块器件时，先算它的电场、IV 和 CV，存在 `./HPK-Si-PiN/field/`，这块器件的其他实验也用这一份。

![HPK-Si-PiN IV 曲线](../images/field/iv-HPK-Si-PiN.png)

反向偏压下的暗电流。

![HPK-Si-PiN CV 曲线](../images/field/cv-HPK-Si-PiN.png)

左图为电容 $C$、右图为 $1/C^2$ 随反向偏压变化：电容随偏压下降，器件全耗尽后趋于平缓。

![HPK-Si-PiN 200 V 一维电场分布](../images/field/efield-HPK-Si-PiN-200V.png)

`200 V` 下沿器件深度的电场：只在 `1–50 μm` 的灵敏区里不为零，呈梯形，峰值约 `42.5 kV/cm`，在 `1 μm` 处。

### 4.2 deposit 和 current

deposit 用 Geant4 算出电子在器件里留下多少能量、留在哪里；current 让这些电荷在电场中漂移，算出电极上的感应电流。

![HPK-Si-PiN 单事例载流子漂移路径](../images/current/drift-path-HPK-Si-PiN.png)

一个事例里电子和空穴的漂移轨迹：上幅是三维的 `x/y/z [μm]`，下幅是在 `x–z` 面上的投影。

![HPK-Si-PiN 单事例感应电流](../images/current/event-HPK-Si-PiN.png)

同一个事例在读出电极上的感应电流：电子分量、空穴分量和总电流。

### 4.3 readout

readout 把感应电流送进器件的等效电路，再经过前端放大器，算出放大器输出端的电压波形。这个示例用的放大器是 SantaCruz 板加 Gali52，末端接 50 Ω：

![SantaCruz 放大器原理图](../images/readout/schematic-SantaCruz.png)

放大器的噪声也在这一步算出来，叠在输出波形上。上面这张单级 SantaCruz 原理图不是由 `raser signal` 产出的：可先用 `raser new --from HPK-Si-PiN ./santacruz-schematic` 建一个独立副本，把其中的 `readout.amplifier` 设为 `"SantaCruz"` 后运行 `raser readout --draw schematic ./santacruz-schematic/signal`，写入 `./afe/SantaCruz/nodes/<节点号>/plots/schematic.png`（不要改第 5 节用于仿真的 `./my-PiN`，仿真读出要求链末为终端负载）。直接对第 3 节建出的 project 运行 `raser readout --draw schematic ./HPK-Si-PiN/signal`，画出的是整条链 `SantaCruz+Gali52+Termination50` 三个并排的子电路，写入 `./afe/SantaCruz+Gali52+Termination50/nodes/<节点号>/plots/schematic.png`；此外，正常 `raser signal` 的 `readout` 节点 `plots/` 现亦 1:1 自带整条链的原理图与冲激响应。

### 4.4 digitizer

digitizer 像示波器或数字化板那样，按固定的采样率取点，把每个点的电压量化成有限的几档，得到数字波形。采样率和量程写在配置的 `digitizer` 段里，位数等器件参数写在 `digitizer.device` 指定的组件文件里。

### 4.5 trigger

trigger 像真实的触发设备那样，决定哪些事例被记录。这个示例按幅度阈值触发：波形越过阈值的事例被记录，没越过的就丢掉。

### 4.6 reconstruction

reconstruction 在每个被记录的事例里，从波形上取出这些量：基线、幅度、过阈时刻（ToA）、恒比定时时刻（CFD），以及脉冲面积和过阈时长。

### 4.7 analysis

analysis 汇总所有事例。示例默认每个作业 `1` 个事例，上面的单点运行只用来走通流程：效率分布至少要 `2` 个事例，定时拟合至少要 `20` 个有效值，样本不足时相应的图跳过。下面三张图出自 [stages/analysis.md](stages/analysis.md#运行) 的两点扫描：副本 `./my-PiN` 的 `field.voltage` 设为 `[100, 200]`、`deposit.events_per_job` 设为 `50`，运行 `raser signal my-PiN -s 2 --seed 1`，取 200 V 点。

![HPK-Si-PiN 电荷收集效率分布](../images/analysis/efficiency-HPK-Si-PiN.png)

电荷收集效率的分布，虚线是平均值。

![HPK-Si-PiN 脉冲幅度分布](../images/analysis/amplitude-HPK-Si-PiN.png)

选中事例的脉冲幅度，虚线是幅度阈值。200 V 点共 `100` 个事例，其中 `98` 个由 `trigger` 记录事例号、再由 `reconstruction` 写入 `reconstruction.h5`，`65` 个被选中，所以图例写 `65 of 98 events`。

![HPK-Si-PiN 时间差分布与截断高斯拟合](../images/analysis/time-difference-HPK-Si-PiN.png)

各种定时方法给出的时刻相对真实沉积时刻的差。仿真知道每个事例真实的沉积时刻，所以能这样算出时间分辨；实验里拿不到真实时刻，要测时间分辨得用参考器件，见 timeres。

首次运行的每一步结果按扫描点放在 `./HPK-Si-PiN/signal/points/latest/<点名>/<环节>/` 下（不扫描时点名是 `default`），各点统计在 `points/latest/<点名>/analysis/` 下；上面三张分布图来自两点扫描副本的 `./my-PiN/signal/points/latest/voltage_200/analysis/plots/`，该次扫描的跨点趋势图位于 `./my-PiN/signal/analysis/`（这一代里至少两个扫描点完成 `analysis` 后才写跨点结果；经根下的 `analysis` 第一次看到它，要等这次请求的全部扫描点都完成、这一代发布），存放方式见 [architecture.md](architecture.md#结果)。

## 5. 建自己的 project

把内置模板复制成另一个名字的 project `./my-PiN`，配置是完整的，之后和模板、和 `./HPK-Si-PiN/` 互不影响，再在自己的 project 上跑 `signal`：

```bash
raser new --from HPK-Si-PiN my-PiN
raser signal my-PiN
```

只写名字的命令只在当前目录下找 project，`raser signal my-PiN` 要在 `my-PiN/` 所在的目录里运行。要换设置，直接改 project 里的 `config.json`；要用自己的器件，写成 `./my-PiN/components/device/<名字>.json`（格式见[器件定义](components/device.md)），放大器等其他组件同样放在 `./my-PiN/components/` 下，与内置组件同名时优先用 project 里的。

单点运行后，结果存在 `./my-PiN/signal/` 里（下有 `nodes/`、`points/`、`runs/` 和指向 `points/latest/points.json` 的固定软链接 `points.json`；跨点结果 `./my-PiN/signal/analysis` 是指向 `points/latest/analysis` 的固定软链接，要在第 6 节展开扫描、这次请求的全部扫描点都完成 `analysis` 并发布后才有），器件场存在 `./my-PiN/field/` 里。

## 6. 改点东西再跑

把 `./my-PiN/signal/config.json` 里 `field` 段的 `voltage` 改为 `100` 再跑，新节点写入 `./my-PiN/signal/nodes/` 并新建一代视图，跑完后 `./my-PiN/signal/points/latest` 改指它，`./my-PiN/signal/points.json` 和 `./my-PiN/signal/points/latest/<点名>/` 随之更新：

```bash
raser signal my-PiN
```

把 `field` 段的 `voltage` 改成列表 `[100, 200]` 即展开偏压扫描；再次运行后可在 `./my-PiN/signal/points/latest/voltage_100/` 和 `./my-PiN/signal/points/latest/voltage_200/` 下按点看各环节结果，并在跨点结果目录 `./my-PiN/signal/analysis/` 下看趋势图 `trend.png`；默认 1 个事例画不出时间分辨，要像第 4.7 节那样把 `deposit.events_per_job` 调大：

```bash
raser signal my-PiN --seed 12345
```

![HPK-Si-PiN 电荷收集效率与时间分辨随偏压变化](../images/analysis/trend-HPK-Si-PiN.png)

`100 V` 与 `200 V` 两点扫描（默认每点 `200` 事例、`--seed 12345`）的 `trend.png`：左图为电荷收集效率（`0.9423 ± 0.0087` 与 `0.9430 ± 0.0087`），右图为 `CFD10`–`CFD90` 时间分辨（浅灰竖虚线为真实偏压，各通道在其两侧对称横向错开以缓解遮挡）。

打印 `./my-PiN` 的参数表（各实验、各扫描点、各环节的状态和节点号）：

```bash
raser status ./my-PiN
```

不跑仿真，只画器件本身的几何、电极和掺杂：俯视图 `geometry.png` 和掺杂图 `doping.png` 存进 `./HPK-Si-PiN/plots/`，图上画什么见 [core/device.md](core/device.md)：

```bash
raser device --draw HPK-Si-PiN
```

加 `--seed <整数>` 结果可重复（更多参数与扫描用法见 [cli.md](cli.md) 和 [lifecycle/experiments.md](lifecycle/experiments.md)）。
