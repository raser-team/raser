# 作业、日志、锁、断点续跑与集群提交

`src/raser/lifecycle/jobs.py`、`src/raser/lifecycle/scheduler.py` 与 `src/raser/lifecycle/workflow.py` 的作业调度部分承接 [命令行接口（`raser`）](../cli.md) 分发的实验命令和 [仿真链与环节入口（`stages`）](../stages/README.md) 的环节命令。[实验、扫描点与种子](experiments.md) 展开扫描点、[片与重跑](slices.md) 定下哪些节点要新算之后，这三个模块接手执行：先求解还没有的器件场，再按本地进程或 `hep_sub`/HTCondor/Slurm 集群调度器拆分并启动编号作业，写作业日志和提交记录，并在中断、失败或前置作业完成后续跑。单个作业按依赖顺序运行各环节；写好的节点供下游环节读取，供 `raser status` 查看进度，供后续运行复用。

## 行为

### 本地运行与作业拆分

不传 `-b` 时，主命令按扫描点数目和是否给了 `-s`（`--jobs`），分三种方式在本地执行待跑作业：

- **单个扫描点且省略 `-s`**：在当前进程内直接运行作业 `0`。作业出错时直接抛出原异常。
- **多个扫描点且省略 `-s`**：逐个为每个扫描点启动独立子进程，运行作业 `0`。某个扫描点失败时，主命令打印异常回溯，继续跑完其余扫描点，全部结束后汇总报错退出：

  ```text
  1 of 2 points failed:
    <扫描点>: RuntimeError('the job failed: <异常行> (<作业日志>)')
  ```

  原因是对应作业的子进程返回了非零退出码。打开括号里的作业日志看完整回溯，排除故障后原样重跑原命令（带同一个 `--seed`），已算完的节点按指纹复用。

- **传入 `-s <数量>`**：无论扫描点是一个还是多个，每个扫描点都用本地进程池（`ProcessPoolExecutor`）并行运行待执行的作业（作业号 `0` 到 `<数量> - 1`；仅 1 个待跑作业时直接运行，不建进程池）。最大并发进程数为 $\min(\text{待运行作业数},\, \text{可用核数})$，其中可用核数由 `raser.supports.process.available_cpus(fallback=4)` 计算：取进程 CPU 亲和性允许的核数（不可用或为空时取 `os.cpu_count()`，仍取不到时回退 `4`）与批作业分配核数上限（正整数环境变量 `PYTHON_CPU_COUNT`、`SLURM_CPUS_PER_TASK`、`PBS_NP`、`NSLOTS`，以及 `_CONDOR_JOB_AD` 指向的不超过 64 KiB 的常规文件内的数值字面量 `CpusProvisioned`/`RequestCpus`——超限时忽略整份文件，不求值 ClassAd 表达式）中的最小值，不受 `OMP_NUM_THREADS` 等库内线程数变量裁剪。进程池通过子进程的环境变量 `RASER_LOCAL_WORKERS` 传递并发进程数，父进程环境保持不变。嵌套进程池将各层的并发数相乘。各子进程按这个总数均分可用核数。求场时，程序据此计算默认装配线程数。[读出](../core/readout.md)时，程序据此限制每个作业同时计算的事例数，最多为 4 个。池中某个作业退出码非零时，其余作业继续运行到结束，全部结束后主命令报错退出，附上失败作业的异常摘要与日志路径：

  ```text
  RuntimeError: Local jobs failed for indices [1]
    job 1: <异常行> (<作业日志>)
  ```

  原因是进程池内对应作业的子进程返回了非零退出码。打开括号里的作业日志排查，修复后原样重跑原命令，只补算没算完的节点。

启动各扫描点的作业前，若这块器件的场还没有，主命令先在本地求解；同样输入的场只求解一次。本地刚求解完、却仍判定不可用时，主命令直接中止：

```text
RuntimeError: <环节> was made in this process and is still not ready for a point of <实验文件夹>: waiting would not help
```

原因是刚求解出的场缺少当前扫描点需要的结果，或校验没有通过。查看这个场节点的 `node.json` 和作业日志后再重跑。

加上 `--dry-run` 时，只打印将要运行的扫描点、环节和作业状态，打印完即返回。对 `raser field <实验文件夹>`，打印各扫描点的器件场是 `ready`、`to be made`，还是做不出来的原因。

以双偏压扫描为例（`config.json` 的 `field.voltage` 写成 `[100, 200]`），下面这条命令在两个偏压点各并行启动作业 `0` 和 `1`：

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

本地独立子作业和池内子作业都使用 [`worker_env`](../supports/README.md)。子作业启动时尝试将 nice 值增加 10，让正常优先级的任务优先使用 CPU。多个作业并发时，每个子作业的 BLAS 和 OpenMP 各使用一个线程。主命令的环境和优先级保持不变。

### 作业日志与失败摘要

本地运行的每个作业都写一份作业日志。

- 独立子进程模式与进程池模式（多扫描点或传了 `-s`）把子进程的标准输出与标准错误合并，同时写到终端和作业日志。
- 单扫描点省略 `-s` 的当前进程模式，把 Python 的标准输出、标准错误和异常回溯同时写到终端和作业日志；Geant4 与 ROOT 从 C++ 层直接打印的内容只出在终端。
- 作业跑完本次请求的全部环节后，在日志末尾打印正常结束行 `raser: the job ran its slices: <逗号分隔的环节名>`。
- 本地作业失败时，主命令从作业日志末尾反向查找最后一行 Python 异常（异常名以 `Error`、`Exception`、`Exit`、`Interrupt` 结尾），跳过进程退出时 Geant4 和 ROOT 刷出的 C++ 尾行，拼进终端的报错摘要；没有匹配行时取最后一行非空文本。

### 节点锁

每个节点单独加锁。写到一半的节点带 `.part` 后缀，写完才改成正式的名字，正式名字的节点都是完整结果。

场节点和运行目录使用非阻塞排他文件锁（`fcntl.flock`）。Gmsh 网格缓存使用阻塞锁，详见下文。非阻塞锁已被另一进程持有时，命令只打印下面这一行就直接退出：

```text
<对象> is run by another process now; run the command again when it is done
```

原因是另一个 `raser` 进程正在写同一份结果。等对方结束后再重跑，可用 `raser status` 查看进度。

底层文件系统不支持 `flock`（系统调用返回 `ENOLCK`、`ENOTSUP`、`EOPNOTSUPP` 或 `EINVAL`）时，程序打印一行警告后继续运行：

```text
warning: <锁文件> cannot be locked here (No locks available): nothing keeps another command off it
```

原因是实验目录所在的网络文件系统不支持文件锁，并发写入失去保护。此时需人工避免同时向同一实验发起写命令；可以用 `raser status` 或 `--dry-run` 查看进度。`raser status` 仅在成功取得运行目录锁并重读确认记录仍指向同一个已离开集群的作业时才删除提交记录（锁繁忙、文件系统不支持锁或记录已被替换为新作业时保留原记录，且尚未就绪的共享环节仍报 `waiting`）。对有视图代的运行，即使运行目录锁降级未持有，命令在清理旧标记/目录、过滤提交记录、写入 `run.json` 与启动或提交作业前仍会在视图锁下核对当前代是否仍是活跃代；若已被新命令接管，则立即打印接管提示并停止，且未持运行目录锁时绝不删除别的代或当前代的提交记录（也不会凭阴性查询结果自动删除并重提），防止无锁并发下删掉新代或同代刚写出的活作业记录、将 `run.json` 倒回旧代或重复提交。

Gmsh 网格缓存目录的锁见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。

### 集群提交与宿主机提交队列

传入 `-b`（`--batch`）时，主命令把待运行作业交给 `RASER_SCHEDULER` 指定的集群调度器提交；省略 `-s` 时提交作业 `0`。一个扫描点仅有 `1` 个待运行作业时，主命令写出单作业脚本 `<command_name>.job`（权限 `0o755`）并单次提交；有 `2` 个及以上待运行作业时，主命令合并写出 **1 份共享参数化脚本** `<batch_name>.job`（权限 `0o755`），通过单次调度器批量提交以同一个作业簇号启动全部作业（`hep_sub`/HTCondor 按 `ClusterId.ProcId` 追踪，Slurm 作业数组按 `JobId_TaskId` 追踪）。`-b` 写在子命令前作全局选项时可连写为 `-b`、`-bb`、`-bbb` 等，内存档位取 $\max(\text{-mem},\, \text{全局 } \texttt{b} \text{ 的个数})$，未设 `RASER_CLUSTER_MEMORY_MB` 时向调度器申请 $8000 \times \text{档位}\ \text{MB}$ 内存；设了 `RASER_CLUSTER_MEMORY_MB` 时直接以该正整数（单位 $\text{MB}$）覆写申请内存。每作业核数由 `RASER_CLUSTER_CPUS` 指定（默认 `1`），墙钟上限可由 `RASER_CLUSTER_WALLTIME` 指定并自动映射到对应后端。顶层 `-t`（`--test`）在与 `-b` 同时给出时生效（`-b` 写在子命令前作全局选项或写在子命令后都算），只检查并预览提交信息（多作业时预览 1 份共享批脚本、可选 `.sub` 与 1 条批提交命令），不写脚本也不提交；不带 `-b` 单独给出时报错退出。

作业脚本与提交文件放在 `<实验>/jobs/`，路径解析见 [公共基础设施（`supports`）](../supports/README.md)。脚本开头清理登录节点的 X11 环境变量与容器 X11 挂载项、导出 `RASER_CLUSTER_JOB=1` 与规划时的绝对目录环境变量（详见下文规则与接口表）；从源码树运行时，脚本先 `cd` 到仓库根目录激活 `env/setup_cvmfs.sh <路线名>`（未设 `RASER_ENV_ROUTE` 时执行 `env/setup.sh`），再切回提交时的当前工作目录执行命令；以 Python 包安装运行时，直接 `cd` 到提交时的当前工作目录，沿用调度器环境。

以申请两档内存（`16000 MB`）提交两个作业为例：

```bash
raser -bb signal HPK-Si-PiN -s 2 --seed 1
```

默认调度器 `hep_sub` 下，单作业执行 `hep_sub -o <jobs目录> -e <jobs目录> <job文件> -mem 16000 -g <当前目录用户组>`（若 `RASER_CLUSTER_CPUS > 1` 追加 `-cpu <核数>`，若设了 `RASER_CLUSTER_WALLTIME` 追加映射后的 `-wt <档位>`）；两个及以上待运行作业在相同资源参数后再追加 `-n 2 -argu "%{ProcId}"` 合并单次提交，共享脚本把传入的 `ProcId` 映射为真实 `--job-index` 后运行。`RASER_SCHEDULER=condor` 下，额外生成 `<command_name>.sub`（多作业为 `<batch_name>.sub`）并执行 `condor_submit <sub文件>`，多作业 `.sub` 内容形如：

```text
executable = /.../HPK-Si-PiN/signal/jobs/<batch_name>.job
arguments = $(job_index)
output = /.../HPK-Si-PiN/signal/jobs/<batch_name>.job_$(job_index).$(ClusterId).out
error = /.../HPK-Si-PiN/signal/jobs/<batch_name>.job_$(job_index).$(ClusterId).err
log = /.../HPK-Si-PiN/signal/jobs/<batch_name>.$(ClusterId).log
request_cpus = 1
request_memory = 16000
getenv = True
+JobFlavour = "workday"
queue job_index from (
0
1
)
```

单作业 `.sub` 不写 `arguments`，日志为 `<command_name>.out`/`.err`/`.log`，末尾为 `queue`。非 CERN 的 HTCondor 站点（如 DESY NAF、Fermilab 或高校集群）可显式设置 `RASER_CONDOR_JOB_FLAVOUR=""` 省略 `+JobFlavour` 行，并用 `RASER_CONDOR_EXTRA` 追加站点专有 ClassAd（如 `+RequestRuntime = 3600`）。

在 `slurm` 后端下，不生成 `.sub` 文件，直接调用 `sbatch --parsable` 提交 `<command_name>.job`（单作业）或带 `--array=<压缩索引表>` 的共享 `<batch_name>.job`（多作业）：

```text
sbatch --parsable --job-name=<batch_name> \
  --output=/.../HPK-Si-PiN/signal/jobs/<batch_name>.job_%a.%A.out \
  --error=/.../HPK-Si-PiN/signal/jobs/<batch_name>.job_%a.%A.err \
  --cpus-per-task=1 --mem=16000M [--time=...] \
  [--partition=...] [--account=...] [--qos=...] \
  --array=0-1 [RASER_SLURM_EXTRA...] /.../HPK-Si-PiN/signal/jobs/<batch_name>.job
```

共享批脚本直接从 `$SLURM_ARRAY_TASK_ID` 读取真实 `--job-index`；Slurm 自动向工作节点导出 `SLURM_CPUS_PER_TASK`，与 `raser.supports.process.available_cpus()` 协同控制单作业内部并发度。

配置校验失败或集群提交出错时，程序按触发点报错（配置校验产生的 `ValueError` 直接抛出，不经外层包成 `RuntimeError`）：

- **`-mem` 为 `0` 或负数**：抛出 `ValueError: Indexed job memory level must be positive`（直接调用 `scheduler.plan_job` 或 `scheduler.plan_batch` 时为 `ValueError: Batch memory level must be positive`）。把 `-mem` 改为正整数即可。
- **`RASER_SCHEDULER` 非法或 `"auto"` 探测失败**：取值不在 `"hep_sub"`、`"condor"`、`"slurm"`、`"auto"` 中时抛出 `ValueError: Unknown scheduler: <值>`；设为 `"auto"` 但 `PATH` 中既无 `hep_sub`、也无 `condor_submit` 与 `sbatch` 时抛出 `ValueError: Cannot auto-detect a cluster scheduler: none of hep_sub, condor_submit, sbatch found in PATH; set RASER_SCHEDULER explicitly`。
- **`RASER_CLUSTER_CPUS` 不是正整数**：抛出 `ValueError: Invalid RASER_CLUSTER_CPUS: <值!r>; expected a positive integer`。
- **`RASER_CLUSTER_MEMORY_MB` 不是正整数**：抛出 `ValueError: Invalid RASER_CLUSTER_MEMORY_MB: <值!r>; expected a positive integer (MB)`。
- **`RASER_CLUSTER_WALLTIME` 格式非法或超出映射上限**：格式非法或总秒数 $\le 0$ 时抛出 `ValueError: Invalid RASER_CLUSTER_WALLTIME: <值!r>; expected duration like 30m, 2h, 1d, or HH:MM:SS`；超出 `hep_sub` 最大档（`2592000 s` / `30 d`）时抛出 `ValueError: RASER_CLUSTER_WALLTIME exceeds hep_sub maximum (2592000 s / 30 d): <值!r>`；在 `condor` 未显式设置 `RASER_CONDOR_JOB_FLAVOUR` 时超出 `JobFlavour` 最大档（`604800 s` / `7 d`）时抛出 `ValueError: RASER_CLUSTER_WALLTIME exceeds HTCondor JobFlavour maximum (604800 s / 7 d): <值!r>`（显式设了 `RASER_CONDOR_JOB_FLAVOUR`，包括置空 `""` 时，仍校验 `RASER_CLUSTER_WALLTIME` 格式，但不触发 `JobFlavour` 上限校验）；`slurm` 直接格式化精确的 `--time=HH:MM:SS` 或 `--time=D-HH:MM:SS`，不做档位截断（Slurm 调度器执行上限时按整分钟向上取整，例如 `45s` 生成 `00:00:45`）。
- **`RASER_CONDOR_JOB_FLAVOUR` 非空且不在允许取值内**：抛出 `ValueError: Unknown HTCondor job flavour: <值>`（允许值见下文接口表，或显式置为 `""` 省略 `+JobFlavour`）。
- **`RASER_CONDOR_EXTRA` 包含 `queue` 指令行**：抛出 `ValueError: RASER_CONDOR_EXTRA must not contain a queue directive`。
- **`RASER_SLURM_PARTITION` / `RASER_SLURM_ACCOUNT` / `RASER_SLURM_QOS` 去除首尾空白后仍含空白字符**：抛出 `ValueError: Invalid <变量名>: <去首尾空白后的值!r>; must not contain whitespace`（纯空白视为未设并省略）。
- **`RASER_SLURM_EXTRA` 引号不匹配、含禁用的 Slurm 选项，或冲突的原生 Slurm 环境变量存在**：引号非法时抛出 `ValueError: Invalid RASER_SLURM_EXTRA: <原因>`；逐词扫描全部参数（不因独立 `--` 停止，不盲跳过后续 `-` 开头的词；以连字符开头的值请写 `--opt=-val`；覆盖 `getopt_long` 唯一缩写与短选项连写）检出 `--array`/`-a` 时抛出 `ValueError: RASER_SLURM_EXTRA must not contain --array/-a`，检出 `--clusters`/`-M` 时抛出 `ValueError: RASER_SLURM_EXTRA must not contain --clusters/-M`，检出改变回执或执行模式的 `--quiet`/`-Q`、`--wait`/`-W`、`--test-only`、`--help`/`-h`、`--usage`、`--version`/`-V`、`--json` 时抛出 `ValueError: RASER_SLURM_EXTRA must not contain --quiet/-Q, --wait/-W, --test-only, --help/-h, --usage, --version/-V, or --json`；环境中只要定义了 `SBATCH_ARRAY_INX`/`SBATCH_CLUSTERS`/`SBATCH_WAIT`/`SBATCH_QUIET`/`SBATCH_TEST_ONLY`/`SLURM_CLUSTERS`（含空串，如 `SBATCH_WAIT=""`）即抛出 `ValueError: Unsupported Slurm environment variable <变量名> is set; unset it before submitting with RASER`；启用 `RASER_SUBMIT_QUEUE` 时若任意提交参数含换行符（`\n`/`\r`），抛出 `ValueError: Cluster submit command arguments must not contain newlines when RASER_SUBMIT_QUEUE is set`。
- **集群提交失败**：落盘或调用 `hep_sub`/`condor_submit`/`sbatch` 返回非零（或写队列文件失败）时，抛出：

  ```text
  RuntimeError: Cluster accepted indices []; failed indices [0, 1]
  ```

  启用 `RASER_SUBMIT_QUEUE` 时报错中的 `accepted` 为 `queued`：

  ```text
  RuntimeError: Cluster queued indices []; failed indices [0, 1]
  ```

  看链式引发的原始异常（如调度器临时拒绝、作业数超配额、组权限或队列文件路径不可写），排除故障后重跑命令。若调度器输出（stdout 或 stderr）无法按 UTF-8 解码、`sbatch` 返回 `0` 但未输出可解析的作业号，或 `sbatch` 已输出作业号后非零退出，则抛出 `SubmissionStatusUnknownError: Cluster submission status unknown for indices <全部索引> (<原因>); check the cluster queue before retrying`（对 `sbatch`，即使 `stderr` 或其他输出行含非法字节，仍从独立可解码的 `stdout` 行提取并保留有效部分作业号）；直接提交模式下，`_start` 在调用调度器之前即在运行目录锁内（支持文件锁的文件系统上）为本批索引预写带 `"status": "unknown"` 的 `.submitted` 意图记录——若预写失败则撤销已写意图且不调用调度器；若调度器明确拒绝则自动清除意图记录；若提交成功则替换为正式记录（若作业已极速完工并清掉记录则不再重建）；若遇到 `SubmissionStatusUnknownError`，则保留预写记录并在记录仍在且属于本次尝试时尽量更新写入部分作业号（更新失败时原 `"status": "unknown"` 记录仍留盘保护），命令行以退出码 `86` 退出。集群自动续跑一旦收到 `86` 即停止后续重试，后续其他上游作业续跑和同代/同 `run_id` 重跑都会因该记录跳过这些索引且 `raser status` 报 `uncertain`，避免重复提交；人工核查恢复时，请按告警打印的部分作业号（或当 `"job"` 为 `null` 时按用户名、提交时间与作业名，结合记录路径定位本地上下文）查询集群队列（如 `squeue`/`sacct`）——若作业正在排队或运行则等待其完成（完工后自动删除该记录），仅在确认作业既未排队也未运行且目标环节尚未完成时，才删除对应 `.submitted` 文件后再同代续跑（或对有视图实验不带 `--generation` 重跑开启新代并复用已完成节点）。若整批提交已被调度器接受，但写入个别提交记录回调时发生 `Exception`（如磁盘满），程序仍会继续尝试记录其余已接受的索引（失败索引的预写 `"status": "unknown"` 记录仍留盘保护），并在结束后抛出 `RuntimeError: Cluster <accepted|queued> indices <全部索引>, recorded indices <已记录索引>, but failed to record indices [<失败索引 (作业号)>]`（链式附带首个底层异常），避免将其误报为整批未接受；重试前应先按报错中列出的真实作业号核查集群队列，避免重复提交该失败索引。在直接提交模式下，**同代续跑**（带 `--seed-folder` 与 `--generation`）或复用同一 `run_id` 的无视图运行（如 `raser field`）会跳过此前已留有有效或未知状态提交记录的作业；对有视图实验直接重跑原命令则会建立新代、复用已完成的节点并重提未完成作业（见下文）。

在不含调度器客户端的 SIF 容器内运行时，宿主机封装函数设置 `RASER_SUBMIT_QUEUE` 指向临时队列文件。该变量非空时，程序把每个扫描点的提交命令（多作业合并为 1 条批提交命令）追加写入队列文件；仅当容器内命令以退出码 `0` 结束时，宿主机才逐行提交队列文件（若因等待未就绪前置等原因非零退出，宿主机不自动提交）。写队列时拿不到集群作业号，所以主运行跳过记录自身原命令 `"command"`（等待中的共享场记录仍按既有逻辑保留外部 `waiting` 条目），并在提交前打印：

```text
the jobs go to the queue the host submits: a job that waits for others is not started again by itself; run the command again when those are done
```

跳过原命令的记录，是为了防止作业跑完后重复提交整批作业。用集群命令或 `raser status` 确认前置的器件场或上游节点全部跑完后，在宿主机重新运行原命令即可。这种模式跳过提交记录的写入，已入队的作业算完之前再跑同一条 `-b` 命令，会重复入队。

### 提交记录与集群自动续跑

直接向调度器提交并取得作业号后，主命令为每个作业的本次提交原子写出一份提交记录 `batch/<首环节>_<作业号>.<代>.submitted`（按本次提交的首个环节命名，使互不重叠的分片提交各自留档，同时避免多通道作业按环节重复写大量文件），名字里带这次运行的那一代；单作业提交记录 `"job"` 为 `"<ClusterId>"`（Slurm 为 `"<JobId>"`），批量提交按提交索引记录精确的每任务标识——`hep_sub`/HTCondor 为 `"<ClusterId>.<ProcId>"`（如 `"123456.0"`、`"123456.1"`），Slurm 为 `"<JobId>_<job_index>"`（如 `"4800102_1"`、`"4800102_4"`）——使同批单个任务失败退出时能精确识别并单独补提；记录同时包含提交时间、这一代、本次提交涵盖的环节列表 `"slices"` 以及实际提交后端 `"scheduler"`（兼容不带 `"slices"`、`"scheduler"` 的旧版记录与不带子任务后缀的旧版作业号）。没有视图代的运行（如 `raser field` 或为别的实验补算的场）分配独立的运行标识 `run_id`，记录为 `batch/<首环节>_<作业号>.<run_id>.submitted`，内容里 `"generation"` 为 `null` 并附加 `"run_id"`：

```json
{"job": "123456.0", "time": "2026-11-22 04:30:00", "generation": ".seed_1.20261122_043000_3fa2c1", "slices": ["deposit", "current", "readout"], "scheduler": "hep_sub"}
```

不同提交按代号或运行标识写入各自的 `run.<代>.json` 或 `run.<run_id>.json`（`<代>` 去掉前导 `.`），再原子切换软链接 `run.json` 指过去；已有作业通过 `--generation` 或 `--run-id` 读取属于自己那一次提交的记录，保证**作业读取的内容不被另一次提交改写**（即使在 `RASER_SUBMIT_QUEUE` 宿主机队列无 `.submitted`、仅改 `analysis` 标志、或在检查与写入之间切换配置的并发窗口下亦如此）。同一次运行内允许原地更新可变控制字段：无代运行若未过期且作业读取的内容未变，沿用同一 `run_id` 原地更新 `run.<run_id>.json`（如作业数或 `waiting` 列表）；集群自动续跑沿用同一代更新 `run.<代>.json`；`_start_again` 也在锁内原地更新当前记录的 `waiting` 列表。作业跑完对应环节后，只删除自己那一代/`run_id` 名下的提交记录；同一种子标签的新命令接过运行目录或切换 `run_id` 后，写的是名字带新代号/新 `run_id` 的记录，旧作业删不到；旧记录由直接向集群提交的切代命令清掉，本地执行和 `RASER_SUBMIT_QUEUE` 排队不经过这一步。

集群作业脚本导出了 `RASER_CLUSTER_JOB=1`。集群作业在本次执行中新算完了至少一个所请求的环节时，退出前按顺序自动重新拉起等待它的命令：

1. **外部等待命令**：例如实验在 `-b` 模式下触发了还没有的器件场求解（见 [场求解环节（`stages/field`）](../stages/field.md)），这个实验的命令和工作目录记为等待场作业的命令。命令所在的 project（`RASER_PROJECT_PATH`）、命令所在目录（`RASER_CALL_PATH`）、组件搜索路径（`RASER_COMPONENT_PATH`）以及调度与缓存环境快照（`scheduler_env`：`RASER_SCHEDULER`、`RASER_CLUSTER_CPUS`、`RASER_CLUSTER_MEMORY_MB`、`RASER_CLUSTER_WALLTIME`、`RASER_CONDOR_JOB_FLAVOUR`、`RASER_CONDOR_EXTRA`、`RASER_SLURM_PARTITION`、`RASER_SLURM_ACCOUNT`、`RASER_SLURM_QOS`、`RASER_SLURM_EXTRA`、`RASER_EMISSION_CACHE`）也一并记下。场作业跑完后在原工作目录、原 project、原命令所在目录与原调度设置下重启该命令，不沿用场作业自己的 project、调用目录、组件路径或资源配置；记下时未设的键在重启时也会从子进程环境中移除（显式置空的 `RASER_CONDOR_JOB_FLAVOUR=""` 保持为空串）。退出码为 `0` 后把它从等待列表中移除。递归深度上限为 `8` 层。等待列表写在 `run.json` 所指的场运行记录里；命令往列表里添加、场作业从列表里移除，都先拿场文件夹旁的一把锁（拿不到就等），在锁里经 `run.json` 软链接定位实际目标文件重读列表再写回，两边不会互相覆盖；场重跑时这次没有命令要等的，原有的等待列表照留。`run.<代>.json`/`run.<run_id>.json`、`run.json` 软链接和 `config.json` 都先写进同目录的临时文件，再整体替换原文件或原链接，同时读它的命令或作业看到的是旧记录或新记录，读不到写了一半的，新写入也绝不改写旧代或旧 `run_id` 的独立记录文件。
2. **本实验命令**：`-b` 直接提交时，仅当同次运行中有其他扫描点在 `before` 中等待该目录的上游环节时，主命令才记下原命令和工作目录（没有下游点等待的独立批作业不记原命令，避免每个完工的集群作业重复拉起完整 CLI）。用于跨扫描点共用的上游节点算完后，自动提交等待它的下游扫描点。命令在记录的工作目录、作业自己的 project 下重启，成功重启后由重启方完成汇总发布、不再重复执行分析。递归深度上限等于链上环节的个数。

每次自动拉起前打印 `starting the command again: raser <命令>`，并把子进程环境变量 `RASER_RESUBMIT_DEPTH` 加 `1`。为应对同时结束的另一作业还占着锁，每次拉起最多尝试 `4` 次，相邻两次之间等待 `30 s`。自动拉起运行在集群节点上，`RASER_CLUSTER_JOB=1` 仍有效，因此已有提交记录的作业直接跳过，只提交此前没提交过的作业。

自动续跑失败、遇受理状态未知或达到嵌套深度上限时，作业 `.out` 日志末尾出现以下四行之一：

```text
the command did not start again in 4 tries: give it again when the jobs it waits for are done
not starting the command again: cluster submission status is unknown; check the cluster queue before running the command again
not starting the command again: <深度> starts deep, as many as the slices of the chain
not starting raser ...: 8 starts deep
```

第一行说明 `4` 次尝试（每次间隔 `30 s`）都返回非零，常见于另一作业正占锁，或工作节点缺少运行环境与调度器客户端。第二行说明子进程因受理状态未知以退出码 `86` 返回：无论在第几次尝试收到 `86`，自动续跑均立即停止不再继续重试，且调用调度器前预写的 `"status": "unknown"` `.submitted` 记录（在作业尚未完成清理前）会留在磁盘上，使后续其他上游作业完成续跑时跳过这些索引；此时须先用集群命令核查作业是否正在排队或运行，确认其既未排队也未运行且目标环节未完成时，再删除对应 `.submitted` 记录后手动重跑。后两行说明自动拉起已到嵌套深度上限（本实验命令为链上环节的个数，外部等待命令为 `8` 层），程序主动停下，防止循环提交。查看 `<实验>/jobs/` 下 `.out`/`.err` 中每次 `starting the command again: raser ...` 下方的输出；等前置作业完成（或核查清未知提交）后，在登录节点手动重跑原命令即可继续。

### 中断续跑

中断或失败后，原样重跑同一条命令（带同一个 `--seed`）即可续跑：已算完的节点按指纹复用，写到一半的节点带 `.part`，只有正式名字的节点算作结果。代码版本和节点记录的不一致时，只给一条提示，结果照常复用。

再次运行时，已提交到集群、还没算完的作业按调度器的回答分别处置。在登录节点重跑 `-b`（每次 `_run_points` 遍历，例如同代续跑或共享 `run_id` 重跑）或运行 `raser status`（每次 `status.run`）时，程序会先读出当前目录的全部候选提交记录，再于首次遇到待核对记录时批量查询一次调度器（`hep_sub` 调用 `hep_q -u <当前用户>`，`condor` 调用 `condor_q -af ClusterId ProcId`，`slurm` 剥离全部 `SQUEUE_*` 筛选环境变量后调用 `squeue -u <当前用户> -a -h -r -o %i`，单次查询超时 `120 s`），并在无并发变更且全量命中的常态下复用这份快照（无待核对记录时零次调用；若后续目录中出现旧快照未命中的作业、发生并发切代或替换提交，则刷新快照一次以防误删新提交的活作业；若记录的 `"scheduler"` 或作业号分隔符与当前查询后端不一致，则判定为不确定并保留原记录，绝不跨后端误删；多个独立 `execute` 调用如多组共享场各自持有独立快照）：

| 作业的情况 | 本地再运行 | 登录节点 `-b` 再运行 | 集群节点自动续跑 |
| --- | --- | --- | --- |
| 所请求的环节都已算完 | 跳过 | 跳过 | 跳过 |
| 没算完，没有提交记录 | 补算缺的节点 | 提交 | 提交 |
| 没算完，有提交记录，但记录不是这次运行那一代的（旧代的，或不带代号的旧格式） | 直接运行 | 删除提交记录并重新提交 | 删除提交记录并重新提交 |
| 没算完，有提交记录，调度器确认仍在集群中 | 直接运行 | 跳过，打印 `are submitted already` | 跳过 |
| 没算完，有提交记录，调度器确认已不在集群中 | 直接运行 | 删除提交记录并重新提交 | 跳过 |
| 没算完，有提交记录，调度器报错或 `120 s` 超时 | 直接运行 | 保持原状 | 跳过 |
| 没算完，有 `"status": "unknown"` 提交记录（上次受理状态未知） | 直接运行 | 保持原状并打印核查路径 | 跳过并打印核查路径 |
| 要读的器件场或上游节点还没算完 | 跳过并打印等待原因 | 跳过并打印等待原因 | 跳过并打印等待原因 |

各种情况的终端提示如下。行首的 `<位置>` 是作业所在的扫描点。

- **仍在集群中**：

  ```text
  <位置>: jobs [0, 1] are submitted already
  ```

  对应作业已在集群排队或运行，命令跳过它们以免重复提交；等它们完成即可。

- **记录不是这次运行的**：

  ```text
  <位置>: <记录名> was submitted for another run: its job is submitted again
  ```

  同一条命令再跑一次就是新的一代，旧代排着的作业开始时发现自己不属于这一代，什么也不做就退出。所以直接向集群提交的切代命令在持有运行目录锁时先删掉 `batch/` 里不是这一代的记录（旧代的，和名字里不带代号的旧格式），再按这一代重新提交，不问调度器；未持运行目录锁（`flock` 降级）时跳过跨代清理，并在进入清理和写 `run.json` 前后复核当前代是否仍活跃，已被接管则立即停止；本地执行和 `RASER_SUBMIT_QUEUE` 排队不经过这一步。

- **集群上已消失**：

  ```text
  <位置>: job 0 (123456.0) is no more on the cluster: it failed and is submitted again
  ```

  调度器确认集群上已无该作业（单作业记录显示 `123456`，批提交记录显示 `123456.0` 或 Slurm 的 `4800102_0`），而它没有算完。程序已删掉旧提交记录并重新提交，重提后仍复用已算完的上游节点。到 `<实验>/jobs/` 查看上次作业的 `.out`/`.err` 排查原因，例如被内存限制杀掉时调高 `-mem` 或 `RASER_CLUSTER_MEMORY_MB`。

- **调度器无法查询**：

  ```text
  <位置>: job 0 (123456): the scheduler cannot be asked; left as it is
  ```

  调度器配置非法或自动探测失败，或调用 `hep_q`、`condor_q`、`squeue` 报错、找不到命令或超过 `120 s` 时，程序保留提交记录，保持原状。切到有调度器客户端的登录节点、核对 `RASER_SCHEDULER`，待调度器恢复后再跑；已人工确认该作业结束时，删掉它的提交记录后重跑。

- **读记录时记录已被删**：

  ```text
  <位置>: job 0: its record went while it was read; not submitted this time
  ```

  记录在列出和读取之间被删了：作业刚好跑完，或 `raser status` 判它已离开集群。这次不提交，接着处理其余作业；下次续跑按那时的实况处理。

- **等待器件场或上游节点**：

  ```text
  <位置>: jobs <作业号列表> wait for <依赖说明>; run the command again when it is done
  ```

  要读的器件场还没求解完，或另一个扫描点要算的上游节点还没写好。命令跳过这些作业。`-b` 直接提交时，只要本点等待的全部未就绪器件场均已记进场作业的等待列表，且等待的全部未就绪上游扫描点均已在本次运行中安排提交（两类依赖同时存在时须同时满足），打印的是 `<位置>: jobs <作业号列表> wait for <依赖说明>; they start again by themselves when it is done`，**不记入失败列表**；另一条命令正在求解同一个场的，本命令没有记进它的等待列表，记入失败列表，场算完后不会自动重拉本命令。其余情形（本地运行、用宿主机提交队列、本地另一进程占锁）均记入失败列表，等前置作业完成后再运行原命令即可。嵌套递归深度上限是在上游作业完成后的 `_start_again` 中检查的（达到上限时完工作业停止续跑并打印提示，见上文；原提交命令本身不会因此把等待点记入失败列表）。

## 规则

### 内置常数

下表是 `jobs.py`、`scheduler.py` 与 `workflow.py` 作业调度部分的内置常数。它们写死在代码中：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| 默认进程池回退并发数 | `4` | 个 | `jobs.py` `run_indexed_jobs` 中 `available_cpus(fallback=4)` 在亲和性与 `os.cpu_count()` 均不可用时的回退核数 |
| `_RAISED` | `^[A-Za-z_][\w.]*(Error\|Exception\|Exit\|Interrupt)\b` | 无 | `jobs.py`，从日志末尾反向匹配 Python 异常行的正则表达式 |
| 单档内存基准 | `8000` | $\text{MB/档}$ | `scheduler.py` `cluster_resources` 中默认 `memory_mb = 8000 * batch_level`（未设 `RASER_CLUSTER_MEMORY_MB` 时），每档内存对应的兆字节数 |
| `_NAME_BYTES` | `200` | $\text{B}$ | `scheduler.py`，集群脚本基名（`command_name` 与 `batch_name`）的 UTF-8 最大字节数；超长时截断前缀至 `183` $\text{B}$，拼 `_` 与 `16` 位十六进制 SHA-256 摘要 |
| 脚本文件权限 | `0o755` | 无 | `scheduler.py` `gen_job`，写出的 `.job` 脚本权限 |
| `_ALLOWED_CONDOR_FLAVOURS` | `{"espresso", "microcentury", "longlunch", "workday", "tomorrow", "testmatch", "nextweek"}` | 无 | `scheduler.py`，`condor` 后端允许的 `+JobFlavour` 取值 |
| `hep_sub` 墙钟上限表 | `test: 300`, `short: 1800`, `mid: 360000`, `long: 2592000` | $\text{s}$ | `scheduler.py`，`RASER_CLUSTER_WALLTIME` 按闭区间 `<=` 向上映射到 `hep_sub -wt` 的各档秒数上限（全站各组共用保底值） |
| `condor` 墙钟档位上限表 | `espresso: 1200`, `microcentury: 3600`, `longlunch: 7200`, `workday: 28800`, `tomorrow: 86400`, `testmatch: 259200`, `nextweek: 604800` | $\text{s}$ | `scheduler.py`，未显式设置 `RASER_CONDOR_JOB_FLAVOUR` 时按闭区间 `<=` 把 `RASER_CLUSTER_WALLTIME` 映射到 `+JobFlavour` 的各档秒数上限 |
| 集群作业号正则 | `submitted to cluster (\d+)`（`hep_sub`/`condor`）；`^([0-9]+)(?:;[^\s;]+)?$`（`slurm`） | 无 | `scheduler.py` `submit_job`/`submit_batch`，从调度器标准输出提取集群 `ClusterId` 或 `sbatch --parsable` 返回的 `JobId` |
| 调度器查询超时 | `120` | $\text{s}$ | `scheduler.py` `alive_jobs` 中 `timeout=120`，单次调用 `hep_q`、`condor_q` 或 `squeue` 的超时 |
| `_WORKER_UNSET` | `("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "APPTAINERENV_DISPLAY", "APPTAINERENV_XAUTHORITY", "SINGULARITYENV_DISPLAY", "SINGULARITYENV_XAUTHORITY")` | 无 | `scheduler.py`，作业脚本开头用 `unset` 清除的 `7` 个显示环境变量 |
| `_WORKER_BIND_VARIABLES` | `("APPTAINER_BIND", "APPTAINER_BINDPATH", "SINGULARITY_BIND", "SINGULARITY_BINDPATH", "BINDPATH", "RASER_SIF_BIND", "RASER_SIF_EXTRA_BINDS")` | 无 | `scheduler.py`，作业脚本中滤掉 X11 挂载项的 `7` 个容器绑定环境变量 |
| `JOB_ENDED` | `"raser: the job ran its slices"` | 无 | `workflow.py`，作业跑完请求的环节后打印的正常结束行前缀 |
| `_STARTS` | `4` | 次 | `workflow.py` `_run_again`，集群作业结束后自动重拉命令的最大尝试次数 |
| `_PAUSE` | `30` | $\text{s}$ | `workflow.py` `_run_again`，自动重拉相邻两次尝试之间的等待 |
| `_WAITING_DEPTH` | `8` | 层 | `workflow.py` `_start_again`，自动拉起外部等待命令的最大递归深度 |
| 本实验续跑深度上限 | 链上环节的个数 | 层 | `workflow.py` `_start_again`，自动拉起本实验命令的最大递归深度 |
| 忽略的加锁 `errno` 集合 | `{ENOLCK, ENOTSUP, EOPNOTSUPP, EINVAL}` | 无 | `workflow.py` `_lock`，文件系统不支持 `flock` 时只打印警告并继续运行的错误号 |

### 加锁与器件场准备

1. **分流单作业入口**：主命令派发出的单个作业进程若同时带了 `--dry-run`（或 `-t` 与 `-b`），只打印一行预演说明后直接返回，不加锁、不写文件也不提交；否则直接转入 `_run_job` 运行这个作业。作业与在本进程里跑扫描点的命令一样，在实验的 project 上下文和 `component_directory(<实验目录>)` 里跑各环节，环节运行时读到的相对路径（如 `gdml.file` 的 `geom/pcb.gdml`）相对实验目录，不相对作业启动时所在的目录（见[公共基础设施（`supports`）](../supports/README.md)）。
2. **加锁（`_lock`）**：打开锁文件后执行 `fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)`：
   - 捕获 `BlockingIOError` 时关闭句柄，抛出 `Running(f"{what} is run by another process now; run the command again when it is done")`。`Running` 继承 `SystemExit`，只输出这一行就退出。
   - 捕获 `OSError` 且 `error.errno` 在 `{ENOLCK, ENOTSUP, EOPNOTSUPP, EINVAL}` 中时，打印 `warning: <path> cannot be locked here (<error.strerror>): nothing keeps another command off it` 并返回 `None`；其他 `OSError` 原样抛出。场与运行目录锁使用非阻塞模式，Gmsh 网格缓存目录的锁策略见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。
3. **预览返回**：`kwargs["dry_run"]` 为真时，打印规划后直接返回；带 `-t` 时再打印每个还有剩余作业的点对应的候选作业脚本、提交说明和提交命令（单个剩余作业走 `scheduler.main(..., is_test=True)`，多个剩余作业走 `scheduler.main_batch(..., is_test=True)` 仅预览 1 份共享批脚本与 1 条批提交命令；预览先于 `_make_shared` 与等待、已提交过滤执行，缺共享场时真实提交会先启动场作业并延后下游作业，且真实提交会按本次运行的新一代写 `--generation`，而预览沿用 `run.json` 里的已有代号），只打印、不写脚本也不提交（网格的只读边界见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)）。
4. **准备器件场（`_make_shared`）**：
   - 遍历各扫描点要读的器件场，同样输入的只处理一次；
   - 对还没有的器件场调用其求解入口（`-b` 时连同等待它的本实验命令和工作目录一起传入）；若捕获 `Running`，打印 `f"{名字}: {running}"` 并继续，下游扫描点随后进入等待；
   - 求解前后各问一次器件场为什么做不出来（`Shared.refused`，现有的原因只有[电流达到上限时提前停止](../stages/field.md)）；有原因时打印 `f"{名字}: {why}"`，不求解也不等待；
   - 若不是 `-b`、也不是 `--dry-run`，求解结束后器件场仍不可用，抛出 `RuntimeError(f"{名字} was made in this process and is still not ready for a point of {root}: waiting would not help")`。
5. **执行各扫描点并汇总**：逐个扫描点启动作业。若有扫描点失败，全部结束后拼出 `summary = "\n".join([f"{len(failed)} of {len(todo)} points failed:", *failed])`：若其中任一点抛出过 `SubmissionStatusUnknownError`，先将 `summary` 输出到 `stderr` 再抛出 `SystemExit(86)`（`SUBMISSION_STATUS_UNKNOWN_EXIT`）；否则抛出 `SystemExit(summary)`。

单独运行 `raser field <实验文件夹>` 时，入口调用 `workflow.make_shared`：以只读方式读取 `config.json`，按其中的设置与扫描取值展开扫描点；`dry_run` 为真时逐点打印 `<root>: <名字> <状态> for <options>`，状态为 `ready`、`to be made` 或器件场做不出来的原因；否则直接调用 `_make_shared`，有做不出来的器件场时在全部处理完后以 `SystemExit` 报出原因（下一节第 1 条的两种命令除外）。

### 扫描点调度与作业启动

对每个扫描点，按以下顺序执行（有代时，在清理标记或旧运行目录、写 `run.json` 与启动作业前均在 `views_lock` 下核对 `generation_active(root, generation)`；写 `run.json` 时亦在 `_waiting_lock` 内复核；若当前代已非活跃代，打印 `<实验目录>: <代> is no longer the run of <种子标签>: a newer command took it over; nothing to go on with` 并立即中止调度，后续也不再分析或发布视图）：

1. **筛出等待前置的作业**：要读的器件场不可用，或另一个扫描点要算的上游还没写好时，把这些作业从待跑列表中移出并打印等待提示；仅当提交时不满足 `-b` 直接提交且所等共享场与跨点上游均已安排自动重拉（不在此处检查递归深度）时才记入 `failed`。器件场做不出来的点（`_make_shared` 给出了原因）不启动任何作业，原因记入 `failed`；两种命令只打印原因，不记失败：由集群作业重新拉起的（带 `--generation`），否则 `_run_again` 会当作没拉起来而再试几次；`-b` 且 `RASER_SUBMIT_QUEUE` 非空的，否则宿主机不提交队列里其他点的作业。
2. **记下续跑信息、过滤已提交作业与复核完成标记**：`-b` 且 `RASER_SUBMIT_QUEUE` 非空时，跳过续跑命令记录与 `_not_submitted`；`-b` 且 `RASER_SUBMIT_QUEUE` 未设或为空时，仅当同次运行有其他扫描点在 `before` 中等待本目录上游环节时记下去掉内部续跑参数的原命令词与 `os.getcwd()`，再调用 `_not_submitted` 过滤待跑作业：
   - 这次运行有代或 `run_id` 且持有该运行目录锁（`_lock(_folder_lock(folder), ...)` 返回非 `None` 句柄）时，先删掉 `batch/` 里名字不以 `.<这一代或 run_id>.submitted` 结尾的全部提交记录（别的代的，和名字不带代号的旧格式），每条打印 `<记录名> was submitted for another run: its job is submitted again`；未持运行目录锁时跳过这一步，不删其他代的记录；
   - 按记录中的 `"slices"` 列表（兼容无 `"slices"` 的旧格式按文件名前缀匹配）先一次性预读当前目录全部待跑作业的候选记录：没有匹配记录的作业保留；
   - 列出候选记录后，在 `is_file()` 或 `read_text()` 时所有匹配候选记录均消失（`FileNotFoundError`）的，打印 `job <作业号>: its record went while it was read; not submitted this time`，这次不提交；
   - 任意匹配记录带有 `"status": "unknown"` 或 `"job": null` 时（无论是否设置 `RASER_CLUSTER_JOB`），打印提示（含已记录的部分作业号与该 `.submitted` 文件路径）、不调用 `alive_jobs()`、不删除记录并跳过该索引，也不计入 `are submitted already` 提示；
   - 环境变量 `RASER_CLUSTER_JOB` 非空时直接跳过；
   - 未设 `RASER_CLUSTER_JOB` 时，在整次 `_run_points` 遍历中于首次需要核对记录时懒调用 `scheduler.alive_jobs()` 获取 `LiveJobs` 快照并在各点各作业间复用（若后续扫描点出现未命中早先快照的作业，在该点全部记录已预读的前提下刷新 `alive_jobs()` 一次，绝不凭早于本目录预读的旧快照判定死亡）；对记录中的 `"job"` 调 `live.status(job, recorded_scheduler=saved.get("scheduler"))` 判定存活：未持目录锁（`locked=False`）时遇到阴性结果绝不删除记录也不自动重提，打印提示保留原记录以防无锁并发删掉新提交的活作业；持锁确认死亡时，若该作业全部覆盖记录均已消失且无活记录/不确定记录，先按磁盘完成标记核对是否已在查询期间完工（非过期运行复核规则见下）：若已完工则静默删除死记录并留给后续完成复核剔除（打印 `are done already` 而不误报失败），否则打印 `is no more on the cluster: it failed and is submitted again`、删除死记录并保留重提；若仍有其他覆盖记录在轨或不确定则只删除该死记录并打印 `is no more on the cluster; removing stale record`；快照为 `None`（调度器无法查询）或与记录后端不匹配返回 `None` 时打印 `the scheduler cannot be asked; left as it is` 并跳过；仍在集群中时静默跳过；
   - 独立地，`raser status` 在检查每个含未完成且未持锁作业的目录前同样先一次性预读该目录全部候选提交记录，常态跨目录复用 `scheduler.alive_jobs()` 快照（无待核对记录时零次调用），并在以下三种情形按需刷新以防误删活作业：① 某目录出现早先快照未命中的作业时刷新一次；② `_settled` 检测到目录并发切代重读时清空旧快照；③ `_on_cluster` 在目录锁内发现记录已被替换为新作业号或新后端时刷新复查。带 `"status": "unknown"` / `"job": null` 或与当前查询后端不匹配的记录一律判为 `uncertain` 并保留磁盘记录；仅当成功取得运行目录锁且重读仍指向同一 `(job, scheduler)` 且非 `"unknown"` 状态时才删除记录，否则保留记录（仍可报 `failed`，共享环节未就绪时则报 `waiting`）；
   - 循环结束后若有作业因已提交被跳过，打印 `<位置>: jobs <已跳过作业号升序列表> are submitted already`；

   随后（所有运行模式，包括直接提交、队列与本地模式），在写 `run.json` 与启动作业前，对非过期运行再按磁盘当前完成标记复核仍待跑的索引：分片流程要求本次请求的全部环节均有 `.done` 标记且其中记录的 `"node"` 未与当前计划节点号冲突（节点号冲突会向下游传播，缺失任一环节或节点号冲突均保留）；带 `seeds` 的无分片流程核对 `batch/job_<作业号>.done` 是否存在；无分片且无 `seeds` 流程（如 `raser field`）不做完成标记跳过以允许同目录重跑。若有已完工的索引被剔除，打印 `<位置>: jobs <已完工作业号升序列表> are done already`；直接提交模式下再核对一次 `generation_active`，若已非活跃代则立即停止，不覆写 `run.json` 也不提交；随后写出本轮 `run.json`，若过滤后没有作业可跑则进入下一个扫描点。
3. **分三路启动作业（`_start`）**：记 `single = kwargs.get("jobs") is None and not kwargs["batch"]`，`alone = len(todo) == 1`；`_start` 优先沿用调用方显式传入的 `_generation` / `_run_id`（未传入时才回退读取 `run.json`）：
   - **当前进程模式（`single and alone`）**：在 `with _logged(<作业日志>):` 上下文中直接调用 `_run_job`。`_logged` 用 `_Both` 把 `sys.stdout` 和 `sys.stderr` 同时写向终端与日志文件；捕获 `BaseException` 时把 `traceback.format_exc()` 写入日志后原样重抛，并在 `finally` 恢复标准流。
   - **独立子进程模式（`single and not alone`）**：拼出作业的子命令词，调用 `_own_process` 转调 `jobs._run_local_job(words, <作业日志>)`。`_run_local_job` 用当前 Python 解释器以 `subprocess.Popen(..., stdout=PIPE, stderr=STDOUT, text=True, bufsize=1)` 行缓冲转发输出到终端与日志。退出码非零时调用 `jobs.last_line(log)`（先取非空行，无文件为 `"no log"`、全空为 `"an empty log"`，逆序找首个匹配 `_RAISED` 的行，未命中取末行），抛出 `RuntimeError(f"the job failed: {jobs.last_line(log)} ({log})")`。
   - **本地进程池或集群模式（`not single`）**：`-b` 且 `RASER_SUBMIT_QUEUE` 非空时，先打印宿主机队列提示行。随后调用 `jobs.run_indexed_jobs(..., count=len(left), use_cluster=kwargs["batch"], mem=kwargs["mem"], destination=<应用的实验为 "."，其余为命令首词>, indices=left, ...)`：
     - `use_cluster=False` 时，仅 1 个作业直接调用 `_run_local_job(..., workers=1)`；多个作业时启动 `ProcessPoolExecutor(max_workers=min(len(plan.commands), available_cpus(fallback=4)))` 并行执行 `_run_local_job`。全部任务结束后若有异常，为每个带日志的失败作业拼出 `\n  job <index>: <last_line(log)> (<log>)`，抛出 `RuntimeError`（链接首个底层异常）。
     - `use_cluster=True` 时，直接提交模式（未设 `RASER_SUBMIT_QUEUE`）下 `_start` 在调用 `jobs.run_indexed_jobs` 前先为每个待提交索引原子预写带 `"status": "unknown"` 与本次 `"attempt"` 标识的 `.submitted` 意图记录（若预写失败则撤销本次已写记录并中止、绝不调用调度器；清理失败不掩盖原异常并在 `stderr` 报出残留路径）。随后仅 `1` 个待运行作业调用 `scheduler.main(destination, plan.commands[0], mem, is_test=False)`，有 `2` 个及以上待运行作业时调用 `scheduler.main_batch(destination, (*command_prefix, *tail), list(numbers), mem, is_test=False)` 单次批量提交。规划阶段配置校验抛出的 `ValueError` 直接原样向外传播并清理本次意图记录；落盘或执行提交命令抛出的 `SubmissionStatusUnknownError` 或输出 UTF-8 解码失败报受理状态未知并提示先查集群队列，`_start` 保留预写记录并在同代/同 `run_id` 专属的短时 `_submitted_lock(folder, tag)`（`batch/.submitted.<hash>.lock`，与完工作业删除 `.submitted` 互斥且独立于 `run.json` 锁，在支持 `flock` 的文件系统上避免检查与替换之间被完工穿插重建过时记录）内核对本次 `attempt` 后尽量更新写入部分作业号（仅将 `FileNotFoundError` 视作作业已极速完工清理；若读取或更新抛异常则向 `stderr` 告警并保留原预写记录且不掩盖退出码 `86`）；其余未进入成功回调的异常在清理本次意图记录后按 `RASER_SUBMIT_QUEUE` 是否非空选 `"queued"` 或 `"accepted"` 包装为 `RuntimeError(f"Cluster {submission_state} indices []; failed indices {list(numbers)}")` 并链接底层异常。提交成功后按 `job_id` / `result.job_ids` 逐个调用 `submitted(index, job_id)`，在同一把短时 `_submitted_lock(folder, tag)` 内将匹配本次 `attempt` 的意图记录替换为正式提交记录（仅将 `FileNotFoundError` 视作极速完工已删档、不再重建，其他读取/解析异常按该索引记录失败上报且保留预写 `"status": "unknown"` 记录；非 `sbatch` 未匹配返回 `None` 时清理该索引意图记录；仅在未进入回调的正常返回时清理本次残余意图记录）；若个别记录写入抛 `Exception`，继续尝试记录其余已接受索引（失败索引保留预写 `"status": "unknown"` 记录），全部尝试后抛出 `RuntimeError` 报告全部已接受索引、已记录索引与失败索引（含对应作业号，链接首个异常；`BaseException` 如 `KeyboardInterrupt` 原样传播）。
4. **多点错误汇总**：`_start` 抛出 `Exception` 时，若只有一个扫描点，立即重抛；若有多个，打印异常回溯，把 `f"  {folder}: {error!r}"` 追加到 `failed`，继续处理其余扫描点。

### 集群脚本生成、提交与状态查询

1. **校验与生成作业计划（`jobs.plan_indexed_jobs`）**：检查 `count > 0`（否则抛 `ValueError("Indexed job count must be positive")`）与 `mem > 0`（否则抛 `ValueError("Indexed job memory level must be positive")`）。按 `range(count)`（`indices is None` 时）或 `indices` 为每个编号拼接 `(*command_prefix, *tail, "--job-index", str(index))`，返回 `IndexedJobPlan`；`jobs.run_indexed_jobs` 带 `dry_run=True` 时直接返回这份计划。辅助函数 `jobs.command_tail(argv, command_prefix, remove_options)` 去掉匹配的前缀、`remove_options`（含 `--opt val` 与 `--opt=val` 两种写法）以及 `-b`、`--batch`、`--dry-run`。
2. **解析调度器与资源（`scheduler.resolve_scheduler`、`cluster_resources`）**：
   - `resolve_scheduler()` 读取 `RASER_SCHEDULER`（先 `.strip()`，未设或纯空白时默认 `"hep_sub"`，区分大小写）：为 `"hep_sub"`、`"condor"` 或 `"slurm"` 时直接返回；为 `"auto"` 时按 `shutil.which` 依次探测 `hep_sub` → `condor_submit` → `sbatch` 并映射为对应后端名，均未找到时抛 `ValueError("Cannot auto-detect a cluster scheduler: none of hep_sub, condor_submit, sbatch found in PATH; set RASER_SCHEDULER explicitly")`；其他值抛 `ValueError(f"Unknown scheduler: {scheduler}")`；
   - `cluster_resources(batch_level)` 先校验 `type(batch_level) is int and batch_level > 0`（否则抛 `ValueError("Batch memory level must be positive")`；命令行在顶层全局 `-b` 与 `-mem` 归并前先校验 `-mem > 0`，即使设了 `RASER_CLUSTER_MEMORY_MB` 仍执行此校验），再返回冻结 dataclass `ClusterResources(cpus, memory_mb, walltime_s=None, walltime_raw=None)`：
     - `cpus`：读 `RASER_CLUSTER_CPUS` 并 `.strip()`，未设或为空时取 `1`；非空时须匹配 ASCII 正整数 `^[1-9][0-9]*$`（拒绝 `0`、负号、`+` 与非 ASCII 数字），否则抛 `ValueError(f"Invalid RASER_CLUSTER_CPUS: {raw!r}; expected a positive integer")`；
     - `memory_mb`：读 `RASER_CLUSTER_MEMORY_MB` 并 `.strip()`，未设或为空时取 `8000 * batch_level`；非空时须匹配 `^[1-9][0-9]*$` 并直接覆写内存（$\text{MB}$），否则抛 `ValueError(f"Invalid RASER_CLUSTER_MEMORY_MB: {raw!r}; expected a positive integer (MB)")`；
     - `walltime_s`：读 `RASER_CLUSTER_WALLTIME` 并 `.strip()`，未设或为空时为 `None`（同时记下规范化后的原始字符串 `walltime_raw` 供超上限报错 `<值!r>` 展示）；非空时接受三种格式并解析为正整数秒数（不满足或总秒数 $\le 0$ 抛 `ValueError(f"Invalid RASER_CLUSTER_WALLTIME: {raw!r}; expected duration like 30m, 2h, 1d, or HH:MM:SS")`）：① `^([1-9][0-9]*)([smhdSMHD])$`；② `^([0-9]+):([0-5][0-9]):([0-5][0-9])$`（`HH:MM:SS`，`HH >= 0`）；③ `^([0-9]+)-([0-1]?[0-9]|2[0-3]):([0-5][0-9]):([0-5][0-9])$`（`D-HH:MM:SS`）。
3. **规划单作业与批量作业（`scheduler.plan_job`、`plan_batch`）**：
   - 字符串命令经 `shlex.split` 拆词，序列命令逐项转 `str`；输出目录 `directory = project_path(destination_subfolder, "jobs")`，超长基名统一走 `_clip_name`（UTF-8 字节数 `> 200` 时取完整名的 SHA-256 前 `16` 位十六进制 `digest`，前缀按字节截断至 `183` 字节并 `decode("utf-8", errors="ignore")` 拼成 `<前缀>_<digest>`）；
   - 单作业 `plan_job(destination_subfolder, command, batch_level, *, group=None)`：校验 `_tokens(command)` 非空（否则抛 `ValueError("Batch worker command must contain tokens")`）并调用 `cluster_resources(batch_level)` 与 `resolve_scheduler()`；令 `command_name = _clip_name("_".join(command_tokens).replace("/", "_"))`、`job_file = directory / f"{command_name}.job"`、`worker = ("raser", *command_tokens)`：
     - `"hep_sub"`：取 `group_name = group or grp.getgrgid(os.stat(".").st_gid)[0]`，按固定顺序拼出 `("hep_sub", "-o", str(directory), "-e", str(directory), str(job_file), "-mem", str(memory_mb), "-g", group_name)`，随后在 `cpus > 1` 时追加 `("-cpu", str(cpus))`，在 `walltime_s is not None` 时按 `hep_sub` 墙钟上限表闭区间 `<=` 向上映射追加 `("-wt", tier)`（超 `2592000 s` 抛 `ValueError`，`<值!r>` 为 `walltime_raw`），返回 `ClusterJobPlan`；
     - `"condor"`：按规则解析 `+JobFlavour`——当 `"RASER_CONDOR_JOB_FLAVOUR" in os.environ` 时取 `.strip()`：为空串则省略 `+JobFlavour`（不触发 `walltime_s` 档位上限校验），非空则区分大小写校验在 `_ALLOWED_CONDOR_FLAVOURS` 内（否则抛 `ValueError(f"Unknown HTCondor job flavour: {flavour}")`）；当该键未设于环境时，若 `walltime_s is not None` 则按 `condor` 墙钟上限表闭区间 `<=` 向上映射（超 `604800 s` 抛 `ValueError`，`<值!r>` 为 `walltime_raw`），否则取 `"workday"`。同时解析 `RASER_CONDOR_EXTRA`：`splitlines()` 兼容 `\r\n`/`\n`，逐行 `.strip()` 后跳过空行与 `#` 开头行；任意行忽略大小写匹配 `^queue\b` 时抛 `ValueError("RASER_CONDOR_EXTRA must not contain a queue directive")`；若存在行忽略大小写匹配 `^getenv\s*=` 则不再追加默认 `getenv = True`，过滤并去首尾空白后的全部附加行按原顺序追加在 `queue` 行前（不做其他键去重）。令 `submit_file = directory / f"{command_name}.sub"`、`submit_command = ("condor_submit", str(submit_file))`，用 `directory.resolve()` 与 `job_file.resolve()` 构造不含末尾换行的 `submit_description`（含绝对路径 `executable`/`output`/`error`/`log`、`request_cpus = <cpus>`、`request_memory = <memory_mb>`、默认 `getenv = True`、可选 `+JobFlavour`、可选附加行及 `queue`），返回 `ClusterJobPlan`；
     - `"slurm"`：忽略 `group` 参数且不调用 `grp.getgrgid`，不生成 `.sub` 文件（`submit_file=None`、`submit_description=None`）。先检查环境中是否定义了冲突原生变量 `SBATCH_ARRAY_INX`、`SBATCH_CLUSTERS`、`SBATCH_WAIT`、`SBATCH_QUIET`、`SBATCH_TEST_ONLY`、`SLURM_CLUSTERS`（存在即抛 `ValueError(f"Unsupported Slurm environment variable {var} is set; unset it before submitting with RASER")`，含空串如 `SBATCH_WAIT=""`）；读取 `RASER_SLURM_PARTITION`、`RASER_SLURM_ACCOUNT`、`RASER_SLURM_QOS`（先 `.strip()` 得 `val`，为空则省略；非空但含任意空白字符时抛 `ValueError(f"Invalid {name}: {val!r}; must not contain whitespace")`）；用 `shlex.split(raw, comments=True)` 解析非空 `RASER_SLURM_EXTRA`（引号错误抛 `ValueError(f"Invalid RASER_SLURM_EXTRA: {exc}")`）并逐词扫描全部参数（不因独立 `--` 停止，不盲跳过后续以 `-` 开头的词，以连字符开头的值应使用 `--opt=-val` 形式，短选项遇带参短旗标仅停止本词余下字符的扫描）：拒绝 `--array`/`-a`（含 `len >= 2` 的唯一长前缀如 `--arra` 与短选项连写如 `-va2-3`）、`--clusters`/`-M`（含 `--clu`..`--clusters` 及 `-vMremote`，放行 `--cluster-constraint`）以及改变回执或执行模式的 `--quiet`/`-Q`、`--wait`/`-W`、`--test-only`、`--help`/`-h`、`--usage`、`--version`/`-V`（`len >= 4` 放行 `--verbose`）、`--json`；其余选项如 `-A`、`--account`、`--nice`、`--export` 等不拦截、不去重，按原顺序透传。用 `directory.resolve()` 与 `job_file.resolve()` 按固定顺序拼出 `("sbatch", "--parsable", f"--job-name={command_name}", f"--output={escaped_dir}/{escaped_base}.%j.out", f"--error={escaped_dir}/{escaped_base}.%j.err", f"--cpus-per-task={cpus}", f"--mem={memory_mb}M")`（其中日志路径中用户提供的目录与基名里的字面 `%` 转义为 `%%`，`--job-name` 与脚本路径保持字面原样）；若 `walltime_s is not None` 追加两位补零的 `--time=HH:MM:SS`（`< 86400 s`，如 `2h` → `02:00:00`；Slurm 执行上限按整分钟向上取整）或天数不补零的 `--time=D-HH:MM:SS`（`>= 86400 s`，如 `36h` → `1-12:00:00`）；随后依次追加可选 `--partition=...`、`--account=...`、`--qos=...`、`RASER_SLURM_EXTRA` 词项，末尾为 `str(abs_job)`，返回 `ClusterJobPlan`；
   - 批量作业 `plan_batch(destination_subfolder, shared_command, indices, batch_level, *, group=None)`：校验 `shared_tokens = _tokens(shared_command)` 非空（否则抛 `ValueError("Batch worker command must contain tokens")`）且不含 `--job-index` 或 `--job-index=` 前缀词（否则抛 `ValueError("Batch shared command must not contain --job-index")`）；校验 `indices` 非空、每项满足 `type(idx) is int and idx >= 0` 且互不重复（否则抛 `ValueError("Batch job indices must be unique non-negative integers")`），保留传入顺序 `ordered = tuple(indices)`（直接调用时允许仅含 1 个索引）；其余资源与调度器校验同 `plan_job`。令 `base = "_".join(shared_tokens).replace("/", "_")`、`idx_digest = sha256(",".join(map(str, ordered)).encode("utf-8")).hexdigest()[:12]`、`batch_name = _clip_name(f"{base}_batch_{idx_digest}")`、`job_file = directory / f"{batch_name}.job"`、`shared_worker = ("raser", *shared_tokens)`，初始 `job_ids={}`：
     - `"hep_sub"`：在单作业相同顺序的资源参数（含可选 `-cpu`、`-wt`）末尾追加 `("-n", str(len(ordered)), "-argu", "%{ProcId}")`，返回 `ClusterBatchPlan(..., index_mode="proc_id")`；
     - `"condor"`：令 `submit_file = directory / f"{batch_name}.sub"`、`submit_command = ("condor_submit", str(submit_file))`，构造不含末尾换行的 `submit_description`（含绝对路径 `executable`、`arguments = $(job_index)`、`output = .../<batch_name>.job_$(job_index).$(ClusterId).out`、`error = .../<batch_name>.job_$(job_index).$(ClusterId).err`、`log = .../<batch_name>.$(ClusterId).log`、与单作业相同的资源/环境/额外行，以及 `queue job_index from (\n<按 ordered 逐行写出索引>\n)`），返回 `ClusterBatchPlan(..., index_mode="direct")`；
     - `"slurm"`：同样忽略 `group` 参数且不调用 `grp.getgrgid`，不生成 `.sub` 文件（`submit_file=None`、`submit_description=None`）。将 `sorted(ordered)` 压缩为连续区间与逗号分隔的 Slurm 数组串（如 `(1, 4, 5, 6, 9)` → `"1,4-6,9"`，相邻仅 `2` 个元素 `(0, 1)` → `"0-1"`），按与单作业相同的固定顺序拼出 `sbatch --parsable` 命令，作业名与日志模板改为 `f"--job-name={batch_name}"`、`f"--output={escaped_dir}/{escaped_base}.job_%a.%A.out"` 与 `f"--error={escaped_dir}/{escaped_base}.job_%a.%A.err"`，在可选 `--partition`/`--account`/`--qos` 之后、`RASER_SLURM_EXTRA` 与 `str(abs_job)` 之前插入 `f"--array={spec}"`，返回 `ClusterBatchPlan(..., index_mode="slurm_array")`。
4. **生成工作节点脚本（`scheduler.worker_script`、`batch_worker_script`）**：
   - `worker_script(worker_command, route: str | None)` 与 `batch_worker_script(plan: ClusterBatchPlan, route: str | None)` 均由调用方（如 `main`/`main_batch`）显式传入 `route = os.environ.get("RASER_ENV_ROUTE") or None`，函数内不直接重读 `RASER_ENV_ROUTE`；返回字符串均不含末尾换行（由 `gen_job` 统一加 `\n`），所有路径与命令均经 `shlex.quote`/`shlex.join` 转义，命令前不加 `exec`；
   - 批脚本 `batch_worker_script` 在 `#!/bin/bash` 后、执行环境初始化前立即捕获并校验任务索引（按 `index_mode` 从 `$1` 或 `$SLURM_ARRAY_TASK_ID` 读取）为 `raser_job_index` 并执行 `set --` 清空位置参数（防止不带参数的 `. env/setup.sh` 误将位置参数读入或改写；未知 `index_mode` 抛 `ValueError(f"Unknown batch index mode: {plan.index_mode!r}")`）：
     - `"direct"`（`condor`）：`raser_job_index=${1:?missing job index}`，以 `[[ "$raser_job_index" =~ ^[0-9]+$ ]] || { echo "invalid job index: $raser_job_index" >&2; exit 2; }` 校验，随后 `set --`；
     - `"proc_id"`（`hep_sub`）：`raser_proc_id=${1:?missing ProcId}`，校验 `[[ "$raser_proc_id" =~ ^[0-9]+$ ]] && [ "$raser_proc_id" -lt <N> ] || { echo "invalid ProcId: $raser_proc_id" >&2; exit 2; }`；若 `plan.indices` 为步长 `1` 的连续区间（含单元素）且末项 $\le 2^{62}$ 则写 `raser_job_index=$((<start> + 10#$raser_proc_id))`，否则写 `raser_job_indices=(<空格分隔索引>)` 与 `raser_job_index=${raser_job_indices[10#$raser_proc_id]}`，随后 `set --`；
     - `"slurm_array"`（`slurm`）：`raser_job_index=${SLURM_ARRAY_TASK_ID:?missing SLURM_ARRAY_TASK_ID}`，先以 `[[ "$raser_job_index" =~ ^[0-9]+$ ]] || { echo "invalid SLURM_ARRAY_TASK_ID: $raser_job_index" >&2; exit 2; }` 校验非负数字，再校验该值确实属于本批 `plan.indices`（连续区间且末项 $\le 2^{62}$ 用范围比较，否则用 `case` 枚举，否则输出 `unexpected SLURM_ARRAY_TASK_ID: $raser_job_index` 并 `exit 2`），随后 `set --`；
   - 共用前导环境准备：
     - 记录 `raser_x11_sources`（`/tmp/.X11-unix`、`/tmp/.X11-unix/`、`$HOME/.Xauthority`、`${XDG_RUNTIME_DIR:-}`、`${XAUTHORITY:-}`、`${APPTAINERENV_XAUTHORITY:-}`、`${SINGULARITYENV_XAUTHORITY:-}`）；
     - 执行 `unset` 清除 `_WORKER_UNSET` 中的 `7` 个变量，导出 `RASER_CLUSTER_JOB=1` 与 `RASER_CALL_PATH=<calling_folder().absolute()>`；若当前环境设了非空的 `RASER_PROJECT_PATH`、`RASER_COMPONENT_PATH`，分别导出 `project_root().absolute()` 与 `resolved_component_path_env(...)`；随后对 `scheduler_env_snapshot()` 中值为 `None` 的键（以及未设的 `RASER_RESUBMIT_DEPTH`）显式执行 `unset`（防止计算节点登录环境里预置的旧 `RASER_*` 泄漏进来），再按返回顺序以 `export KEY=<shlex.quote(val)>` 导出非 `None` 项——`scheduler_env_snapshot()` 无论当前后端为何，统一返回含 `11` 个键的 `dict[str, str | None]`：`RASER_SCHEDULER`（去空白非空时调用 `resolve_scheduler()`，失败则保留去空白原值，空白为 `None`）、`RASER_CLUSTER_CPUS`/`RASER_CLUSTER_MEMORY_MB`/`RASER_CLUSTER_WALLTIME`/`RASER_SLURM_PARTITION`/`RASER_SLURM_ACCOUNT`/`RASER_SLURM_QOS`（`.strip() or None`）、`RASER_CONDOR_JOB_FLAVOUR`（键存在于 `os.environ` 时取 `.strip()` 含 `""`，否则 `None`）、`RASER_CONDOR_EXTRA`/`RASER_SLURM_EXTRA`（`.strip()` 非空时保留原串，否则 `None`）及 `RASER_EMISSION_CACHE`（`.strip()` 非空时按 `calling_folder()` 解析为绝对路径，否则 `None`）——并导出非空的 `RASER_RESUBMIT_DEPTH`，使 `getenv = False` 或 `--export=NONE` 下工作节点自动续跑既不丢调度上下文、也不串用节点默认登录配置；
     - 过滤 `_WORKER_BIND_VARIABLES` 中源路径 `${raser_bind%%:*}` 命中 `raser_x11_sources` 的项后重新导出；
     - `REPO_ROOT is not None`（源码树）时，先 `cd <REPO_ROOT> || exit 1` 并按传入的 `route` 执行 `. env/setup_cvmfs.sh <route> || exit $?`（`route` 非空）或 `. env/setup.sh || exit $?`（`route` 为 `None` 或空）；无论是否为源码树，执行命令前均切回提交目录 `cd <os.getcwd()> || exit 1`；
   - 末尾执行命令：单作业脚本执行 `shlex.join(worker_command)`；批脚本执行 `shlex.join(plan.shared_worker_command) + ' --job-index "$raser_job_index"'`。
5. **落盘与提交（`scheduler.main`、`main_batch`、`gen_job`、`submit_job`、`submit_batch`）**：
   - `main(destination_subfolder, command, batch_level, is_test=False)` 与 `main_batch(destination_subfolder, shared_command, indices, batch_level, is_test=False)` 在 `is_test=True` 时按固定格式向标准输出打印 `# <job_file>`、脚本正文、（若有 `submit_file`）`# <submit_file>` 与描述正文，以及 `shlex.join(submit_command)`，返回计划且不写盘也不提交；
   - `is_test=False` 时由 `gen_job` 创建父目录、以 UTF-8 写出 `.job`（末尾附换行）并设权限 `0o755`；有 `submit_file` 时以 UTF-8 写出 `submit_description + "\n"` 到 `.sub`；
   - `submit_job(plan)` / `submit_batch(plan)` 先在 `plan.submit_command[0] == "sbatch"` 时复核冲突原生 Slurm 环境变量，再检查 `RASER_SUBMIT_QUEUE`：非空时先拒绝含 `\n`/`\r` 的提交参数（抛 `ValueError`），否则按 `calling_folder() / Path(queue).expanduser()` 解析队列路径（父目录不存在时创建），以追加模式写入 `shlex.join(plan.submit_command) + "\n"`，单作业返回 `None`、批提交返回 `{idx: None for idx in plan.indices}`；未设时执行 `subprocess.run(plan.submit_command, shell=False, check=False, capture_output=True)` 捕获原始字节并分别严格按 UTF-8 解码 `stdout` 与 `stderr`：任一流解码失败时抛 `SubmissionStatusUnknownError`（对 `sbatch` 仍从独立可按 UTF-8 解码的 `stdout` 行提取最后一个有效 `JobId` 存入 `partial_job_id`）；解码均通过但返回码非 `0` 时，若 `sbatch` 已在 `stdout` 输出作业号则抛带 `partial_job_id` 的 `SubmissionStatusUnknownError`，否则抛 `subprocess.CalledProcessError`（其他执行期 `ValueError` 包装为 `RuntimeError`）；返回码为 `0` 且解码成功时按三步处理：① 先解析作业号——对 `sbatch` 取最后一个去首尾空白后匹配 `^([0-9]+)(?:;[^\s;]+)?$` 的行提取 `JobId`，否则用 `re.search(r"submitted to cluster (\d+)", stdout)` 取首个匹配 `ClusterId`（未匹配为 `None`）；② 向标准输出原样打印 `stdout`，忽略打印时的 `OSError`（如 `BrokenPipeError`）；③ 若为 `sbatch` 且未匹配到 `JobId`，抛 `SubmissionStatusUnknownError`。单作业返回该 `ClusterId`/`JobId`；批提交在 `RASER_SUBMIT_QUEUE` 入队或非 `sbatch` 未匹配时各项返回 `None`，匹配成功时对 `plan.index_mode == "slurm_array"` 返回 `{idx: f"{job_id}_{idx}" for idx in plan.indices}`，否则返回 `{idx: f"{cluster_id}.{pos}" for pos, idx in enumerate(plan.indices)}`（遇到 `SubmissionStatusUnknownError` 时同步把对应每索引映射写入异常的 `job_ids`）；`main` 与 `main_batch` 均通过 `dataclasses.replace` 返回带回填作业号的新计划对象（`ClusterBatchPlan` 为浅冻结 dataclass，其 `job_ids` 仍为可变 `dict`）。
6. **原子写提交记录（`workflow._note_submitted`）**：`not names` 或（`job is None` 且 `status != "unknown"`）时直接返回。否则拼出 JSON 行 `{"job": <job 或 null>, "time": "<YYYY-MM-DD HH:MM:SS>", "generation": <代或 null>, "slices": [...], "scheduler": <后端名>}`（当 `status == "unknown"` 时另写 `"status": "unknown"`，预写意图时附带 `"attempt"` 并在正式提交替换后移除，当 `resolve_scheduler()` 有效时写入 `"scheduler"`，无视图代时附带 `"run_id"`）加换行，记录名由 `_submitted(<运行目录>, <作业号>, <首环节>, <代或 run_id>)` 给出（见上文；`--seed` 限定在 $[0, 2^{63}-1]$ 保证文件名及临时文件 `<记录名>.<pid>.part` 始终低于 `NAME_MAX = 255` 字节）；先写临时文件再经 `os.replace(part, path)` 整体换上（写入或替换失败时清理临时 `.part` 文件并重抛）。
7. **批量查询集群作业存活（`scheduler.alive_jobs`、`job_alive`）**：
   - `alive_jobs()` 按 `resolve_scheduler()` 选 `["hep_q", "-u", getpass.getuser()]`、`["condor_q", "-af", "ClusterId", "ProcId"]` 或 `["squeue", "-u", getpass.getuser(), "-a", "-h", "-r", "-o", "%i"]`（`slurm` 在环境中定义了 `SLURM_CLUSTERS`（含空串）时直接返回 `None` 以防跨集群漏查误删默认集群记录；否则剔除全部 `SQUEUE_*` 环境变量以免疫终端筛选变量，`-a` 覆盖隐藏分区），以严格 UTF-8（`encoding="utf-8"`）与 `timeout=120` 执行子进程。解析后端、获取用户名、执行子进程或严格 UTF-8 解码抛出 `OSError`、`KeyError`、`ValueError`（含 `UnicodeDecodeError` 与 `"auto"` 探测失败）或 `subprocess.TimeoutExpired`，或返回码非 `0` 时返回 `None`（绝不把损坏输出当成空队列误判死亡）；
   - 否则逐行拆词解析（不按作业状态列过滤；`slurm` 后端只要首词匹配 `^[0-9]+_\[` 的未展开数组前缀即令整次查询返回 `None`；跳过空行、表头、`19 jobs; ...` 汇总行及非法格式如 `123.0.1`、`123abc` 与非 ASCII 数字）：
     - 首词严格匹配 `^[0-9]+\.[0-9]+$`（如 `hep_q` 输出的 `85284262.0`）：把完整值加入 `procs`，点前部分加入 `clusters`；
     - 整行恰为一词且匹配 `^[0-9]+_[0-9]+$`（`squeue -a -h -r -o %i` 输出的数组任务如 `4800102_4`）：把完整值加入 `procs`，下划线前部分加入 `clusters`；
     - 整行恰为两词且均匹配 `^[0-9]+$`（`condor_q -af ClusterId ProcId` 输出）：把 `<c>.<p>` 加入 `procs`，`<c>` 加入 `clusters`；
     - 整行恰为一词且匹配 `^[0-9]+$`（兼容单列纯 `ClusterId` 或 Slurm 单作业 `JobId`）：加入 `clusters`；
     - 其余行一律忽略，最终返回冻结 dataclass `LiveJobs(clusters=frozenset(...), procs=frozenset(...), scheduler=<后端名>)`；
   - `LiveJobs.contains(job_id)`：若 `str(job_id)` 含 `"."` 或 `"_"` 则查 `str(job_id) in self.procs`，否则查 `str(job_id) in self.clusters`；`LiveJobs.status(job_id, *, recorded_scheduler=None)` 在 `self.scheduler` 非 `None` 时先检查跨后端不匹配（无论是否带有 `recorded_scheduler`：若 `recorded_scheduler` 非 `None` 且与 `self.scheduler` 不同，或 `"_"` 出现在非 `slurm` 快照、或 `"."` 出现在 `slurm` 快照，均返回 `None` 表示不确定），否则返回 `self.contains(job_id)`；
   - `job_alive(job_id, *, live=None, recorded_scheduler=None)`：未传入 `live` 时先调一次 `alive_jobs()`，快照为 `None` 返回 `None`，否则返回 `live.status(str(job_id), recorded_scheduler=recorded_scheduler)`。

### 单作业执行与集群自动续跑

1. 作业进入 `workflow._run_job` 后，按 `--generation` 或 `--run-id` 取得作业锁 `batch/job_<作业号>.<标识>.lock`（无标识时为 `batch/job_<作业号>.lock`）。程序核对作业携带的标识、本次提交的 `run.<标识>.json` 和当前 `run.json`。缺少标识、记录缺失或三者不一致时，作业直接退出，即使旧记录仍在也不执行。通过检查的作业按依赖顺序执行请求的环节，跳过已经完成的环节。
2. 分片作业在已完成环节的 `.done` 标记落盘后打印 `f"{JOB_ENDED}: {','.join(wanted)}"`，随后在 `_submitted_lock(folder, tag)` 内只删除自己这一代或 `run_id` 名下已完成环节的提交记录；接着取得运行目录旁的等待列表锁（有视图代时再取得视图锁），在锁内重读 `run.json` 核对运行标识和作业号，全部环节完成且作业仍有效时才写入 `batch/job_<作业号>.done` 并释放上述锁。无分片作业则先在等待列表锁（及视图锁）内完成上述有效性与 `batch/job_<作业号>.done` 写入、释放上述锁后，再在 `_submitted_lock(folder, tag)` 内删除自己这一代或 `run_id` 名下的提交记录（即使已被新运行接管而未写 `batch/job_<作业号>.done`，仍只删自己旧标识名下的记录）。无视图代的命令切换 `run_id` 时，在同一把等待列表锁内清除旧的整作业完成标记，再切换 `run.json`。这样，旧作业在切换前写入的标记会被清除，切换后结束的旧作业也无法写入标记。
   已被接管的作业打印 `<运行目录>: <标识> is no longer the run there (<标识> is): the job starts no command` 后退出。仍然有效的作业（期间仍持自身作业锁）调用 `_start_again(..., progress=<本次是否新算完了所请求的环节>)`，续跑命令带 `--seed-folder <种子标签>` 与 `--generation <代>`。在集群上且有代时，程序再按运行记录发布。不要求发布的只写这一代的视图，有分析的调用分析，否则调用 `publish_latest`。
3. **集群自动续跑（`_start_again` 与 `_run_again`）**：
   - 未设 `RASER_CLUSTER_JOB` 或 `progress` 为假时直接返回；
   - 程序读取当前递归深度 `depth = int(os.environ.get("RASER_RESUBMIT_DEPTH", "0"))`。读取等待列表和移除等待项时，程序再次核对运行标识。标识已经变化时，旧作业停止处理，保留新运行的等待列表。
   - **外部等待命令**：逐条读出等待列表的命令词：若旧条目缺少 `"generation"` 键则打印提示并跳过；`depth >= 8` 时打印 `not starting raser <words>: <depth> starts deep`；否则把等待条目里记录的 `RASER_CALL_PATH`、`RASER_COMPONENT_PATH` 及 `scheduler_env` 合并为 `overrides`，连同 `entry.get("project")` 一起调用 `_run_again(words, entry["cwd"], depth, entry.get("project"), env_overrides=overrides or None)`，返回 `True` 后把该条目从等待列表移除；
   - **本实验命令**：记有原命令时，先检查 `depth >= <链上环节的个数>`，满足时打印 `not starting the command again: <depth> starts deep, as many as the slices of the chain` 并返回；否则调用 `_run_again(<原命令词>, <原工作目录>, depth, <当前 RASER_PROJECT_PATH>)`；
   - `_run_again(words, cwd, depth, project, env_overrides=None)` 打印 `starting the command again: raser <words>`，在子进程环境中把 `RASER_RESUBMIT_DEPTH` 置为 `str(depth + 1)`，`project` 非 `None` 时把 `RASER_PROJECT_PATH` 置为 `str(project)`、为 `None` 时从环境中去掉 `RASER_PROJECT_PATH`，对 `env_overrides` 中的键非 `None` 时设为 `str(value)`（显式空串 `""` 保留）、为 `None` 时从环境中去掉，循环 `attempt` $\in \{0, 1, 2, 3\}$：非首次尝试前 `time.sleep(30)`，以 `cwd` 启动 `raser` 子进程（`check=False`），返回码为 `0` 立即返回 `True`；返回码为 `SUBMISSION_STATUS_UNKNOWN_EXIT`（`86`）时打印 `not starting the command again: cluster submission status is unknown; check the cluster queue before running the command again` 并立即返回 `False`（不重复提交）；`4` 次全非零则打印 `the command did not start again in 4 tries: give it again when the jobs it waits for are done` 并返回 `False`。

## 软件实现

### 模块与函数分工

- `src/raser/lifecycle/jobs.py`：编号作业的计划构建、命令行尾参数清理与本地/集群批量派发。`command_tail` 剥离命令前缀、`--batch`/`--dry-run` 及指定选项；`plan_indexed_jobs` 校验作业数与内存档位，生成 `IndexedJobPlan`；`_run_local_job` 与 `last_line` 负责子进程执行、终端与日志双写，以及跳过 C++ 尾行提取 Python 异常摘要；`run_indexed_jobs` 按 `use_cluster` 经 `scheduler.main`（单作业）或 `scheduler.main_batch`（多作业批量）提交集群，或经 `ProcessPoolExecutor` 本地并行执行，并汇总失败作业。
- `src/raser/lifecycle/scheduler.py`：集群作业目录定位、后端与资源解析、单作业/批量脚本生成、调度器提交与批量快照在轨状态查询（常态每轮至多 1 次外部调度器调用）。`resolve_scheduler`、`cluster_resources` 与 `scheduler_env_snapshot` 解析后端、资源并捕获续跑环境快照；`job_dir` 定位 `<实验>/jobs/`；`plan_job`/`plan_batch` 组装单作业与批量计划；`worker_script`/`batch_worker_script`/`gen_job` 生成并写出工作节点脚本；`submit_job`/`submit_batch` 处理宿主机队列或调用调度器；`main`/`main_batch` 统筹规划、预览、写盘与提交；`alive_jobs`/`job_alive` 执行批量在轨状态查询与 `ClusterId.ProcId`/`JobId_TaskId`/旧单作业 ID 匹配；`run_cmd` 提供通用外部命令的预览与执行。
- `src/raser/lifecycle/workflow.py`（作业调度、锁、日志与续跑部分）：`Running` 与 `_lock` 实现非阻塞文件锁；`_make_shared` 与 `make_shared` 去重触发还没有的器件场求解；`_start`、`_logged`（`_Both`）、`_own_process` 实现三路启动；`_run_job` 运行单个作业并打印 `JOB_ENDED`；`_note_submitted` 与 `_not_submitted` 管理提交记录的原子写入与登录节点重提判定；`_start_again`、`_run_again` 与 `waited_for_by` 实现集群自动重拉与外部等待列表。

### 核心数据结构

| 数据结构 | 定义文件 | 字段 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- | --- |
| `IndexedJobPlan` | `jobs.py` | `commands` | `tuple[tuple[str, ...], ...]` | 无 | 每个编号作业的完整命令词元组（末尾含 `--job-index <index>`） |
| `IndexedJobPlan` | `jobs.py` | `backend` | `str` | 无 | 执行后端，`"cluster"` 或 `"local"` |
| `IndexedJobPlan` | `jobs.py` | `destination` | `str` | 无 | 作业脚本目录归属的子目录名：应用的实验（含对应用目录跑的环节命令）为 `"."`，脚本在 `<应用目录>/jobs/`；其余为命令首词 |
| `IndexedJobPlan` | `jobs.py` | `memory_level` | `int` | 档（`8000 MB`） | 集群作业申请的内存档位（`as_dict()` 导出以上四个字段） |
| `ClusterJobPlan` | `scheduler.py` | `job_file` | `Path` | 无 | 生成的可执行集群脚本 `<command_name>.job` 路径 |
| `ClusterJobPlan` | `scheduler.py` | `worker_command` | `tuple[str, ...]` | 无 | 工作节点执行的 `("raser", *command_tokens)` 命令词 |
| `ClusterJobPlan` | `scheduler.py` | `submit_command` | `tuple[str, ...]` | 无 | 调度器提交命令词（`hep_sub ...`、`condor_submit ...` 或 `sbatch ...`） |
| `ClusterJobPlan` | `scheduler.py` | `submit_file` | `Path \| None` | 无 | HTCondor 的 `<command_name>.sub` 路径（`hep_sub` 与 `slurm` 为 `None`） |
| `ClusterJobPlan` | `scheduler.py` | `submit_description` | `str \| None` | 无 | `.sub` 文件正文（`hep_sub` 与 `slurm` 为 `None`） |
| `ClusterJobPlan` | `scheduler.py` | `job_id` | `str \| None` | 无 | 调度器返回的集群作业号（未提交、入队或未匹配时为 `None`；`as_dict()` 略去此字段） |
| `ClusterResources` | `scheduler.py` | `cpus`, `memory_mb`, `walltime_s`, `walltime_raw` | `int`, `int`, `int \| None`, `str \| None` | 核、$\text{MB}$、$\text{s}$、无 | 冻结 dataclass；解析后的单作业资源请求（`walltime_raw` 保留去首尾空白的原始时长字符串供超上限报错展示） |
| `ClusterBatchPlan` | `scheduler.py` | `job_file`, `shared_worker_command`, `indices`, `index_mode`, `submit_command`, `submit_file`, `submit_description`, `job_ids` | `Path`, `tuple[str, ...]`, `tuple[int, ...]`, `str`, `tuple[str, ...]`, `Path \| None`, `str \| None`, `dict[int, str \| None]` | 无 | 浅冻结 dataclass；多作业批量提交计划与逐作业号映射（`index_mode` 为 `"direct"`、`"proc_id"` 或 `"slurm_array"`；未提交前 `job_ids` 为 `{}`，提交后经 `replace` 回填为 `"<ClusterId>.<ProcId>"`、`"<JobId>_<job_index>"` 或 `None`，`job_ids` 字典内容仍可变；`as_dict()` 将 `Path` 转 `str`、`tuple` 转 `list`，导出除 `job_ids` 外的非 `None` 字段） |
| `LiveJobs` | `scheduler.py` | `clusters`, `procs`, `scheduler` | `frozenset[str]`, `frozenset[str]`, `str \| None` | 无 | 单次 `alive_jobs()` 得到的在轨集群/作业号与 `ClusterId.ProcId`/`JobId_TaskId` 集合及来源后端名，提供 `contains(job_id)` 与跨后端保护的 `status(job_id, *, recorded_scheduler=None)` |
| `SubmissionStatusUnknownError` | `scheduler.py` | 继承 `RuntimeError`；附 `partial_job_id`（`str \| None`）、`job_ids`（`dict[int, str \| None] \| None`） | 异常类 | 无 | 调度器可能已受理作业但输出损坏、缺少可解析 `JobId` 或回执后非零退出时抛出，保留可解析的部分作业号与每索引映射，外层报受理状态未知并提示先核查队列 |
| `Running` | `workflow.py` | 继承 `SystemExit` | 异常类 | 无 | 锁被其他进程持有时抛出，只输出一行占用提示就退出 |
| `_Both` | `workflow.py` | `stream`, `log` | 文本流 | 无 | 当前进程模式下同时写终端流与作业日志的双写代理 |

## 接口

### 选项与环境变量

使用者能设的作业与集群参数只有下表这些命令行选项和环境变量。其余参数（见上文「内置常数」表与批脚本 `12` 位索引摘要）都写死在代码里。

| 选项或键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `-s`, `--jobs` | 无（按 `1` 处理） | 个 | 每个扫描点并行运行的作业数，作业号为 `0` 到 `<数量> - 1` |
| `--dry-run` | 关 | 无 | 只打印将要运行的扫描点、环节和作业状态，打印完即返回；对 `raser field <实验文件夹>` 打印器件场是 `ready`、`to be made`，还是做不出来的原因 |
| `-b`, `--batch`（子命令选项） | 关 | 无 | 把待运行作业提交到集群；省略 `-s` 时提交作业 `0` |
| `-b`, `--batch`（顶层全局选项） | `0`（计数） | 档（`8000 MB`） | 写在子命令前，可连写为 `-b`、`-bb`、`-bbb` 等；开启集群提交，内存档位取 $\max(\text{-mem},\, \text{计数})$ |
| `-mem` | `1` | 档（`8000 MB`） | 每个集群作业申请的内存档位，须为正整数；未设 `RASER_CLUSTER_MEMORY_MB` 时实际申请 $8000 \times \text{档位}\ \text{MB}$ |
| `-t`, `--test`（顶层全局选项） | 关 | 无 | 只能写在子命令前，与 `-b`/`--batch` 同时给出时生效（`-b` 写在子命令前后都算）：只检查并预览提交信息，不写脚本也不提交；不带 `-b` 单独给出时报错退出 |
| `RASER_SCHEDULER` | `"hep_sub"` | 无 | 集群调度器后端：`"hep_sub"`（调用 `hep_sub`/`hep_q`）、`"condor"`（调用 `condor_submit`/`condor_q`）、`"slurm"`（调用 `sbatch`/`squeue`）或 `"auto"`（按 `PATH` 中 `hep_sub` → `condor_submit` → `sbatch` 顺序自动识别；未设或为空时按 `"hep_sub"` 处理） |
| `RASER_CLUSTER_CPUS` | `"1"` | 核 | 每个集群作业申请的 CPU 核数，须为正整数；`hep_sub` 在大于 `1` 时传 `-cpu <核数>`，`condor` 写入 `request_cpus = <核数>`，`slurm` 传 `--cpus-per-task=<核数>` |
| `RASER_CLUSTER_MEMORY_MB` | 未设置 | $\text{MB}$ | 每个集群作业申请的精确内存（正整数，单位 $\text{MB}$）；设了非空值时覆盖 `-mem` / `-b` 档位的 $8000 \times \text{档位}\ \text{MB}$ |
| `RASER_CLUSTER_WALLTIME` | 未设置 | 时长 | 每个集群作业的墙钟上限，接受 `<正整数><s\|m\|h\|d>`、`HH:MM:SS` 或 `D-HH:MM:SS`；`hep_sub` 向上映射到 `-wt test/short/mid/long`，`condor` 在未显式设置 `RASER_CONDOR_JOB_FLAVOUR` 时向上映射到 `7` 档 `+JobFlavour`，`slurm` 直接格式化为精确的 `--time=HH:MM:SS` 或 `--time=D-HH:MM:SS`（Slurm 执行上限按整分钟向上取整） |
| `RASER_CONDOR_JOB_FLAVOUR` | `"workday"` | 无 | 只在 `RASER_SCHEDULER=condor`（或 `"auto"` 命中 `condor`）时生效：未设置且未设 `RASER_CLUSTER_WALLTIME` 时默认 `"workday"`；显式置为空字符串 `""` 时省略 `+JobFlavour`（适配非 CERN 站点）；显式设非空值时优先级高于 `RASER_CLUSTER_WALLTIME`，允许值为 `"espresso"`、`"microcentury"`、`"longlunch"`、`"workday"`、`"tomorrow"`、`"testmatch"`、`"nextweek"` |
| `RASER_CONDOR_EXTRA` | 未设置 | 无 | 只在 `condor` 后端生效：按换行拆分、逐行去首尾空白并跳过空行与 `#` 注释行后的附加 `.sub` 行，按原顺序插入 `queue` 指令前；禁止包含 `queue` 行；若其中显式设置了 `getenv = ...` 则不再追加默认 `getenv = True` |
| `RASER_SLURM_PARTITION` | 未设置 | 无 | 只在 `slurm` 后端生效：指定分区 `--partition=<值>`（去首尾空白，非空时禁止含空白字符） |
| `RASER_SLURM_ACCOUNT` | 未设置 | 无 | 只在 `slurm` 后端生效：指定计费账户 `--account=<值>`（去首尾空白，非空时禁止含空白字符） |
| `RASER_SLURM_QOS` | 未设置 | 无 | 只在 `slurm` 后端生效：指定服务质量 `--qos=<值>`（去首尾空白，非空时禁止含空白字符） |
| `RASER_SLURM_EXTRA` | 未设置 | 无 | 只在 `slurm` 后端生效：经 `shlex.split(raw, comments=True)` 解析的附加 `sbatch` 命令行参数（如 `--constraint=el9 --gres=gpu:1`），插入作业脚本路径前；逐词扫描全部参数（不因独立 `--` 停止），禁止包含 `--array`/`-a`、`--clusters`/`-M`、`--quiet`/`-Q`、`--wait`/`-W`、`--test-only`、`--help`/`-h`、`--usage`、`--version`/`-V`、`--json`（含缩写与短选项连写；以连字符开头的值请写 `--opt=-val`） |
| `RASER_EMISSION_CACHE` | 未设置 | 路径 | 共享出射块缓存根目录（见 [沉积环节](../stages/deposit.md)）；非空时由集群作业脚本按命令所在目录解析为绝对路径导出 |
| `RASER_ENV_ROUTE` | 未设置 | 无 | 只在从源码树提交集群作业时读取：非空（如 `conda`、`ubuntu`、`el9`）则脚本执行 `. env/setup_cvmfs.sh <路线名>`，未设或为空则执行 `. env/setup.sh` |
| `RASER_SUBMIT_QUEUE` | 未设置 | 无 | 宿主机提交队列文件路径（SIF 路线由 `env/setup.sh` 的 `raser` 封装自动设置）；相对路径按命令所在目录解析；非空时把提交命令追加写入该文件，由宿主机提交，并跳过原命令的记录 |
| `RASER_CLUSTER_JOB` | 未设置 | 无 | 集群作业脚本自动导出为 `"1"`，表示当前进程在集群工作节点上；开启作业完成后的自动续跑，并跳过已有提交记录的作业；通常由程序自动设置 |
| `RASER_RESUBMIT_DEPTH` | `"0"` | 层 | 集群自动重新拉起命令的当前递归深度，每拉起一层加 `1`；通常由程序自动设置 |

主命令派发作业时还自动传递隐藏的内部选项 `--job-dir <运行目录>`、`--job-index <作业号>`，以及按运行隔离记录时使用的 `--generation <代>` 或 `--run-id <run_id>`。`--job-dir` 使用相对路径时，预演和实际执行都以调用目录为起点解析路径。

### 读写的文件

- **节点**：作业把各环节的结果写进 `<实验>/nodes/<环节>/<节点号>/`；写到一半的节点带 `.part` 后缀，写完才改成正式的名字。每个节点单独加锁。节点与 `node.json` 见 [片与重跑](slices.md)。
- **作业日志**：每个作业一份纯文本日志，记录标准输出与标准错误（当前进程模式只含 Python 层的输出与回溯）。作业跑完请求的环节后，末尾打印 `raser: the job ran its slices: <逗号分隔的环节名>`；本地作业失败时由 `jobs.last_line` 读出摘要。
- **提交记录**：集群直接提交前预写、并在提交成功后替换（或遇未知状态/记录失败时留盘保护）的 JSON，`batch/<首环节>_<作业号>.<代>.submitted`（无视图代的运行为 `batch/<首环节>_<作业号>.<run_id>.submitted`，旧版无标识格式为 `batch/<环节>_<作业号>.submitted`），包含三种状态：① **预写意图记录**（调用调度器前写入）：`"job": null`、`"status": "unknown"`、`"attempt": "<16 位十六进制>"`；② **正式提交记录**（提交成功替换后）：`"job"` 为单作业 `"<ClusterId>"`/`"<JobId>"` 或批提交 `"<ClusterId>.<ProcId>"` / Slurm `"<JobId>_<job_index>"`，不含 `"status"` 与 `"attempt"`；③ **保留的未知状态记录**（遇 `SubmissionStatusUnknownError` 或个别写入/更新失败留盘）：`"status": "unknown"`，`"job"` 为已解析的部分作业号或 `null`（若更新部分作业号或替换正式记录失败，原预写记录的 `"job": null` 与 `"attempt"` 会原样保留在磁盘文件中）。通用字段另含 `"time"`（本地时间，格式 `YYYY-MM-DD HH:MM:SS`）、`"generation"`（代或 `null`，有 `run_id` 时另含 `"run_id"`）、`"slices"`（本次提交覆盖的环节列表）以及可选 `"scheduler"`（记录提交后端名，用于防止跨调度器误删）。写入时经同目录 `<记录名>.<pid>.part` 原子替换（失败时自动清理 `.part`）；作业算完所请求的环节后删自己这一代/`run_id` 的记录；切代命令、登录节点与 `raser status` 的清理规则见上文。
- **`<实验>/jobs/<command_name>.job` 与 `<batch_name>.job`**：`scheduler.gen_job` 写出的 UTF-8 可执行 bash 脚本（权限 `0o755`），清理 X11 环境并导出绝对路径变量，激活环境并切回提交目录后执行 `raser`（批脚本根据传入参数或 `$SLURM_ARRAY_TASK_ID` 解析真实 `--job-index`）。
- **`<实验>/jobs/<command_name>.sub` 与 `<batch_name>.sub`**：只在 `condor` 后端由 `scheduler.main` / `main_batch` 写出的 UTF-8 HTCondor 提交描述，记录绝对路径、核数/内存请求、`getenv`、可选 `+JobFlavour`、可选附加行与 `queue`（多作业为 `queue job_index from (...)`）。
- **`<实验>/jobs/<command_name>.out`/`.err`/`.log` 与 `<batch_name>` 批日志**：集群作业的标准输出、标准错误及调度器事件日志（纯文本）。`hep_sub` 按 `-o`/`-e` 在 `<jobs目录>` 下写出带 `ClusterId.ProcId` 的 `.out`/`.err`；`condor` 单作业写出 `<command_name>.out`/`.err`/`.log`，批作业按作业号与集群号写出 `<batch_name>.job_<index>.<ClusterId>.out`/`.err` 与共享事件日志 `<batch_name>.<ClusterId>.log`；`slurm` 单作业写出 `<command_name>.<JobId>.out`/`.err`，批数组作业写出 `<batch_name>.job_<index>.<ArrayJobId>.out`/`.err`。
- **`RASER_SUBMIT_QUEUE` 指向的队列文件**：`scheduler.submit_job` / `submit_batch` 追加写入的 UTF-8 文本，每行一条经 `shlex.join` 转义的调度器提交命令，供宿主机 `raser` 封装函数在容器退出后逐行提交。

`config.json` 与 `points.json` 见 [实验、扫描点与种子](experiments.md) 和 [片与重跑](slices.md)。
