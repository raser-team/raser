# 命令行接口（`raser`）

`raser` 是统一命令行入口，`cli` 只负责把命令和参数分发给对应的环节、测试、应用或生命周期模块；实验自带、不走工作流的命令（如 `raser telescope joint-strip`）按实验类的 `tools` 分发，见[实验、扫描点与种子](lifecycle/experiments.md)。环节名和它们的短命令、`status`、`new`、`model`、`device` 是保留字，实验文件夹不用这些名字。凡是只写名字的命令（实验命令 `raser signal HPK-Si-PiN`、`raser bmos`，环节命令 `raser current bmos`，`raser field`、`raser field --draw`、`raser device --draw`、`raser readout --draw network`），都在读实验设置、查任何器件之前定下 project；此前只为识别当前实验读当前文件夹 `config.json` 的 `workflow` 与 `device`。设了 `RASER_PROJECT_PATH` 时用它；否则先看当前文件夹是不是这条命令的实验：实验命令看当前文件夹的 `config.json`，`workflow` 的第一个词是这条命令、带器件时 `device` 也是这个名字，就在当前文件夹运行，不复制模板；`raser field <器件>` 看当前文件夹是不是这个器件的 `field` 文件夹。不是时按[实验、扫描点与种子](lifecycle/experiments.md)的同一条规则定下 project：命令所在目录下的 `./<名字>/`，没有而名字是内置模板时先复制模板，两样都不是时报错并列出模板。环节命令不看当前实验，只写名字时只用这条规则给的 project。其中 `raser field`、`field --draw`、`device --draw`、`readout --draw network` 收组件库里的任一器件：名字不是模板时不报错，用 `./<器件>/`，没有就在写入时建出。`raser field <器件>` 在该器件的 field 文件夹里运行时用它所在的 project，见[场](stages/field.md)。显式路径参数中的相对路径按命令所在目录解析（见[公共基础设施（`supports`）](supports/README.md)）。

## 命令

| 命令 | 做什么 | 页面 |
| --- | --- | --- |
| `raser signal <器件>` | 对这块器件跑 signal 测试：整条链跑完，给出电荷收集效率 | [bench/signal.md](bench/signal.md) |
| `raser timeres <器件>` | 对这块器件跑时间分辨（Time Resolution）测试 | [bench/timeres.md](bench/timeres.md) |
| `raser tct <器件>` | 对这块器件跑瞬态电流技术（Transient Current Technique）测试 | [bench/tct.md](bench/tct.md) |
| `raser telescope <器件>` | 把束流望远镜中间的两块被测器件都换成这块器件，跑空间分辨测试 | [bench/telescope.md](bench/telescope.md) |
| `raser bmos` | 跑在线束流监测系统（Beam Monitor Online System） | [apps/bmos.md](apps/bmos.md) |
| `raser cflm` | 跑 CEPC 快速亮度监测器（CEPC Fast Luminosity Monitor） | [apps/cflm.md](apps/cflm.md) |
| `raser hbf` | 模拟氢硼聚变（Hydrogen–Boron Fusion，p–¹¹B）产生的 α 粒子在配置所选器件上的信号 | [apps/hbf.md](apps/hbf.md) |
| `raser pimg` | 跑质子成像（Proton Imaging） | [apps/pimg.md](apps/pimg.md) |
| `raser hemt` | 求解二维 AlGaN/GaN 晶体管的直流转移特性，应用只有场一个环节 | [apps/hemt.md](apps/hemt.md) |
| `raser field [路径]`（短命令 `fld`） | 不给路径就是当前文件夹，给了就是相对或绝对路径；算器件里的电场、权重场、IV/CV | [stages/field.md](stages/field.md) |
| `raser deposit [路径] [<source>]`（短命令 `dep`） | 在当前文件夹或给定路径的实验上跑到 `deposit`（用 Geant4 算粒子沉积的能量），缺的上游自动补上；`<source>` 可在命令行直接指定能量沉积源 | [stages/deposit.md](stages/deposit.md) |
| `raser deposit --draw [路径]` | 只凭配置画装置与源的静态布局图，不启动 Geant4：等比例三维斜视图与 `y-z` 侧视图（坐标轴 `mm`、带图例与注记），画出槽位、物体、头模、准直器、源位置与发射方向箭头；图片写入 `deposit_vis/plots/g4_geometry.png`、`node.json` 位于指纹节点根目录 `nodes/deposit_vis/<节点号>/`；支持 `beam`、`decay_source`、`toy_mip`、自定义源与激光布局；拒绝 `-b/--batch`、`-t/--test`、`--dry-run`、`-s/--jobs`、`--seed`、`-mem` 和 `--run-job`，不接受 `--driver` | [stages/deposit.md](stages/deposit.md) |
| `raser current [路径]`（短命令 `cur`） | 在当前文件夹或给定路径的实验上跑到 `current`（让载流子在场中漂移，算电极上的感应电流），缺的上游自动补上 | [stages/current.md](stages/current.md) |
| `raser readout [路径]`（短命令 `rdo`） | 在当前文件夹或给定路径的实验上跑到 `readout`（把电流送进器件等效电路和前端放大器，得到波形），缺的上游自动补上；新建 `readout` 节点的 `plots/` 带本次生效的前端电路图（同一作业内链、器件与电容相同的槽位只在第一个节点留一份；既有已完成旧节点复用时不回补） | [stages/readout.md](stages/readout.md) |
| `raser readout --draw [模式] [路径]` | 省略模式或 `schematic` 默认画放大器链静态前端原理图（不启动 `ngspice`），`impulse`（等同 `impulse_response`）按电路选择 SciPy MNA 或 `ngspice`，绘制 $1\ \text{fC}$ 确定性冲激响应，`network` 在 `<project>/network/plots/` 展示器件阻性层网络；`schematic` 与 `impulse_response` 将图写入 `./afe/<链名>/plots/`（`node.json` 位于指纹节点根目录 `./afe/<链名>/nodes/<节点号>/`）：`schematic` 仅按模式与放大器链快照定指纹（保持同一链及参数时换器件仍复用），`impulse_response` 另计入器件名称与电容等输入（改放大器参数或换器件均分叉新节点、同输入复用） | [stages/readout.md](stages/readout.md) |
| `raser digitizer [路径]`（短命令 `digi`） | 在当前文件夹或给定路径的实验上跑到 `digitizer`（按示波器或数字化板的采样和量化把波形变成数字波形），缺的上游自动补上 | [stages/digitizer.md](stages/digitizer.md) |
| `raser trigger [路径]`（短命令 `trig`） | 在当前文件夹或给定路径的实验上跑到 `trigger`（按真实触发设备的条件决定记录哪些事例），缺的上游自动补上 | [stages/trigger.md](stages/trigger.md) |
| `raser reconstruction [路径]`（短命令 `reco`） | 在当前文件夹或给定路径的实验上跑到 `reconstruction`（从波形里取击中时间和幅度，束流测试里做径迹拟合），缺的上游自动补上 | [stages/reconstruction.md](stages/reconstruction.md) |
| `raser analysis --draw TARGET [--plot-dir DIR]` | 重绘双道 S+B 拟合直方图，导出汇总 CSV。阈值扫描只导出 CSV。默认更新 `plots/`。 | [stages/analysis.md](stages/analysis.md) |
| `raser analysis [路径]`（短命令 `ana`） | 在当前文件夹或给定路径的实验上执行 `analysis`（统计效率、时间分辨，并在 `<实验>/analysis/` 下出趋势图）。省略 `-s`、`--seed`、`-b`、`-mem` 时，若 `config.json` 全部扫描点已有完整上游（不论此前使用何种或多少个种子），直接汇总已有已完成作业并跳过上游模拟；已有历史运行但不匹配当前配置或尚未完成时报错提醒，空实验目录或显式传入作业选项时按链补算上游 | [stages/analysis.md](stages/analysis.md) |
| `raser status [路径]` | 打印 project 的参数表：各实验、各扫描点、各环节的状态和节点号 | [lifecycle/slices.md](lifecycle/slices.md) |
| `raser new --from <模板> <路径>` | 把内置模板 `<模板>` 的 `config.json` 原位复制成新 project `<路径>`，之后和模板互不影响 | [lifecycle/experiments.md](lifecycle/experiments.md) |
| `raser model --draw <材料>` | 画材料（`Si`、`SiC` 或 `Diamond`）的漂移速度随电场、温度的曲线和碰撞电离系数随电场的曲线，图片写入 `./model/<材料>/plots/`，`node.json` 保存在指纹节点根目录 `./model/<材料>/<M>/` | [core/model.md](core/model.md) |
| `raser device --draw <器件>` | 画几何、电极、掺杂解析预览图（没有单对掺杂表达式或掺杂处处相同的器件只画几何），图片写入 `<project>/device_draw/plots/`，`node.json` 保存在指纹节点根目录 `<project>/device_draw/<D>/`；当前目录下没有 `./<器件>/` 时同 `field --draw` | [core/device.md](core/device.md) |
| `raser field --draw <器件>` | 画器件的网格和网格节点上的掺杂，图片写入 `<project>/field/mesh_check/plots/`（`mesh.png`、`mesh_doping.png`；一维器件只有 `mesh_doping.png`），`node.json` 保存在指纹节点根目录 `<project>/field/mesh_check/<P>/`，不求解；当前目录下没有 `./<器件>/` 时，名字是内置模板就先复制模板，其他器件按需创建绘图目录和网格缓存。指定器件文件（如 `./supplier/device.json`）时，网格检查节点与 Gmsh 网格资产同属 `<project>` 目录，不再向 `./<det_name>/plots/` 分裂输出。 | [stages/field.md](stages/field.md) |
| `raser field --draw NODE [--plot-dir DIR]` | 从可信的已解场目录或指向该目录的软链接重画单偏压图和多偏压对比图等。命令不会导入 `devsim` 或修改求解数据。默认在原处更新图片。`field` 命令只在重画已解场时接受 `--plot-dir`。 | [stages/field.md](stages/field.md) |

## 全局选项

- `-b` 将作业提交到集群队列。绘图命令（`model --draw`、`device --draw`、`field --draw`、`deposit --draw`、`readout --draw`、`analysis --draw`）拒绝这个选项。
- `-t`：与 `-b` 联用，只检查并预览提交信息，不真正提交作业；`-t` 只能写在子命令之前（`raser -b -t signal HPK-Si-PiN`，`-b` 在子命令前后都可以），写在子命令之后报 `unrecognized arguments`；不带 `-b` 单独给出时报 `-t/--test requires -b/--batch`，与上述绘图命令联用同样报错退出。
- `-mem <档位>`：只能写在子命令之后；与 `-b` 联用，未设 `RASER_CLUSTER_MEMORY_MB` 时每个作业申请 `8000 × <档位>` MB 内存，默认 `1`（设了 `RASER_CLUSTER_MEMORY_MB` 时直接覆写为对应正整数 MB，`-mem` 仍须为正整数）；`-bb`、`-bbb` 连写时档位取 `b` 的个数和 `-mem` 中较大的一个。
- `--help`：打印顶层或子命令的帮助信息并退出。
- `--version`：打印当前 `raser` 版本号并退出。

## 共用运行参数

- `-s`：指定每个扫描点并行运行的作业数；`deposit` 至 `analysis` 的环节命令、`signal`、`timeres`、`tct`、`telescope`、`bmos`、`cflm`、`hbf`、`pimg` 接受，`field`、`hemt`、`status`、`new`、`model`、`device` 不接受。
- `--seed` 指定整数随机种子，适用命令与 `-s` 相同。`deposit --draw` 和 `analysis --draw` 不接受这两个选项。常规运行省略种子时，程序以启动时间命名运行目录，并用 `secrets.randbits(31)` 随机选定主种子；对已有完整上游的实验直接运行 `raser analysis` 时不抽取新种子，直接汇总全部已完成作业。
- `--dry-run` 仅打印扫描点、环节和作业状态，不启动实际计算。`status`、`new`、`model`、`device` 及上述绘图命令不接受这个选项。

`config.json` 是实验设置的唯一来源，普通命令只读 `config.json`、不写回它；环节段里键写单个值是固定取值，写列表是扫描取值（按笛卡尔积展开成扫描点）。当集群提交可能已受理但回执无法确认（`SubmissionStatusUnknownError`）时，命令行以退出码 `86` 退出，防止集群自动续跑重复提交。配置文件分段规则、扫描点展开与集群作业调度的细节见 [lifecycle/experiments.md](lifecycle/experiments.md) 和 [lifecycle/jobs.md](lifecycle/jobs.md)。
