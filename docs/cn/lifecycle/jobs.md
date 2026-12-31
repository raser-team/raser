# 作业、日志、锁、断点续跑与集群提交

`src/raser/lifecycle/jobs.py`、`src/raser/lifecycle/scheduler.py` 与 `src/raser/lifecycle/workflow.py` 的作业调度部分承接 [命令行接口（`raser`）](../cli.md) 分发的实验命令和 [仿真链与环节入口（`stages`）](../stages/README.md) 的环节命令。[实验、扫描点与种子](experiments.md) 展开扫描点、[片与重跑](slices.md) 定下哪些节点要新算之后，这三个模块接手执行：先求解还没有的器件场，再按本地进程或 `hep_sub`/HTCondor 集群调度器拆分并启动编号作业，写作业日志和提交记录，并在中断、失败或前置作业完成后续跑。单个作业按依赖顺序运行各环节；写好的节点供下游环节读取，供 `raser status` 查看进度，供后续运行复用。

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

原因是实验目录所在的网络文件系统不支持文件锁，并发写入失去保护。此时需人工避免同时向同一实验发起写命令；可以用 `raser status` 或 `--dry-run` 查看进度。`raser status` 会删除调度器确认已离开集群的作业提交记录。对有视图代的运行，即使运行目录锁降级未持有，命令在清理旧标记/目录、过滤提交记录、写入 `run.json` 与启动或提交作业前仍会在视图锁下核对当前代是否仍是活跃代；若已被新命令接管，则立即打印接管提示并停止，且未持运行目录锁时绝不删除别的代的提交记录，防止无锁并发下删掉新代刚写出的记录、将 `run.json` 倒回旧代或重复提交。

Gmsh 网格缓存目录的锁见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)。

### 集群提交与宿主机提交队列

传入 `-b`（`--batch`）时，主命令把每个待运行作业写成可执行脚本 `<command_name>.job`（权限 `0o755`），交给 `RASER_SCHEDULER` 指定的集群调度器提交；省略 `-s` 时提交作业 `0`。`-b` 写在子命令前作全局选项时可连写为 `-b`、`-bb`、`-bbb` 等，内存档位取 $\max(\text{-mem},\, \text{全局 } \texttt{b} \text{ 的个数})$，实际向调度器申请 $8000 \times \text{档位}\ \text{MB}$ 内存。顶层 `-t`（`--test`）在与 `-b` 同时给出时生效（`-b` 写在子命令前作全局选项或写在子命令后都算），只检查并预览提交信息，不写脚本也不提交；不带 `-b` 单独给出时报错退出。

作业脚本与提交文件放在 `<实验>/jobs/`，路径解析见 [公共基础设施（`supports`）](../supports/README.md)。脚本开头先清除登录节点的 X11 环境变量、导出 `RASER_CLUSTER_JOB=1`，并把规划时的命令所在目录 `RASER_CALL_PATH` 导出成绝对路径，设了 `RASER_PROJECT_PATH` 或 `RASER_COMPONENT_PATH` 时也把它们按命令所在目录化成绝对路径一并导出（宿主机稍后在别处执行时可能未设或仍持有相对值），再从容器绑定变量中滤掉 X11 挂载项。从源码树运行时，脚本先 `cd` 到仓库根目录，再激活 `env/setup_cvmfs.sh <路线名>`（未设 `RASER_ENV_ROUTE` 时执行 `env/setup.sh`）；以 Python 包安装运行时，脚本 `cd` 到提交时的当前工作目录，沿用调度器环境。

以申请两档内存（`16000 MB`）提交两个作业为例：

```bash
raser -bb signal HPK-Si-PiN -s 2 --seed 1
```

默认调度器 `hep_sub` 下，每个作业执行 `hep_sub -o <jobs目录> -e <jobs目录> <job文件> -mem 16000 -g <当前目录用户组>`。`RASER_SCHEDULER=condor` 下，额外生成 `<command_name>.sub` 并执行 `condor_submit <sub文件>`，`.sub` 内容形如：

```text
executable = /.../HPK-Si-PiN/signal/jobs/<command_name>.job
output = /.../HPK-Si-PiN/signal/jobs/<command_name>.out
error = /.../HPK-Si-PiN/signal/jobs/<command_name>.err
log = /.../HPK-Si-PiN/signal/jobs/<command_name>.log
request_memory = 16000
getenv = True
+JobFlavour = "workday"
queue
```

配置校验失败或批量提交部分出错时，程序按触发点报错：

- **`-mem` 为 `0` 或负数**：抛出 `ValueError: Indexed job memory level must be positive`（直接调用 `scheduler.plan_job` 时为 `ValueError: Batch memory level must be positive`）。把 `-mem` 改为正整数即可。
- **`RASER_SCHEDULER` 不是 `"hep_sub"` 或 `"condor"`**：写出脚本与提交前抛出 `ValueError: Unknown scheduler: <值>`。改回 `"hep_sub"` 或 `"condor"` 后重跑。
- **`RASER_CONDOR_JOB_FLAVOUR` 不在允许的 `7` 个取值内**：`condor` 模式下抛出 `ValueError: Unknown HTCondor job flavour: <值>`。改为 `"espresso"`、`"microcentury"`、`"longlunch"`、`"workday"`、`"tomorrow"`、`"testmatch"`、`"nextweek"` 之一即可。
- **批量提交时部分作业失败**：主命令仍逐个尝试提交同批其余作业，全部尝试完后抛出：

  ```text
  RuntimeError: Cluster accepted indices [0, 2]; failed indices [1]
  ```

  启用 `RASER_SUBMIT_QUEUE` 时报错中的 `accepted` 为 `queued`：

  ```text
  RuntimeError: Cluster queued indices [0, 2]; failed indices [1]
  ```

  原因是部分作业调用 `hep_sub`/`condor_submit` 返回非零，或写队列文件失败；其余作业已正常提交。看紧随其后的原始异常（如调度器临时拒绝、作业数超配额、组权限或队列文件路径不可写），排除故障后重跑原 `-b` 命令。直接提交模式下，已接受的作业留有提交记录，会自动跳过。

在不含调度器客户端的 SIF 容器内运行时，宿主机封装函数设置 `RASER_SUBMIT_QUEUE` 指向临时队列文件。该变量非空时，程序把每条提交命令追加写入队列文件，等容器内命令退出后由宿主机逐行提交。写队列时拿不到集群作业号，所以程序跳过原命令的记录，并在提交前打印：

```text
the jobs go to the queue the host submits: a job that waits for others is not started again by itself; run the command again when those are done
```

跳过原命令的记录，是为了防止作业跑完后重复提交整批作业。用集群命令或 `raser status` 确认前置的器件场或上游节点全部跑完后，在宿主机重新运行原命令即可。这种模式跳过提交记录的写入，已入队的作业算完之前再跑同一条 `-b` 命令，会重复入队。

### 提交记录与集群自动续跑

直接向调度器提交、并从调度器标准输出中匹配到 `submitted to cluster (\d+)` 后，主命令为这个作业的每次提交原子写出一份提交记录 `batch/<首环节>_<作业号>.<代>.submitted`（按本次提交的首个环节命名，使互不重叠的分片提交各自留档，同时避免多通道作业按环节重复写大量文件），名字里带这次运行的那一代；内容是集群作业号、提交时间、这一代以及本次提交涵盖的环节列表 `"slices"`（同时兼容不带 `"slices"` 的旧版按环节记录）。没有视图代的运行（如 `raser field` 或为别的实验补算的场）分配独立的运行标识 `run_id`，记录为 `batch/<首环节>_<作业号>.<run_id>.submitted`，内容里 `"generation"` 为 `null` 并附加 `"run_id"`：

```json
{"job": "123456", "time": "2026-11-22 04:30:00", "generation": ".seed_1.20261122_043000_3fa2c1", "slices": ["deposit", "current", "readout"]}
```

不同提交按代号或运行标识写入各自的 `run.<代>.json` 或 `run.<run_id>.json`（`<代>` 去掉前导 `.`），再原子切换软链接 `run.json` 指过去；已有作业通过 `--generation` 或 `--run-id` 读取属于自己那一次提交的记录，保证**作业读取的内容不被另一次提交改写**（即使在 `RASER_SUBMIT_QUEUE` 宿主机队列无 `.submitted`、仅改 `analysis` 标志、或在检查与写入之间切换配置的并发窗口下亦如此）。同一次运行内允许原地更新可变控制字段：无代运行若未过期且作业读取的内容未变，沿用同一 `run_id` 原地更新 `run.<run_id>.json`（如作业数或 `waiting` 列表）；集群自动续跑沿用同一代更新 `run.<代>.json`；`_start_again` 也在锁内原地更新当前记录的 `waiting` 列表。作业跑完对应环节后，只删除自己那一代/`run_id` 名下的提交记录；同一种子标签的新命令接过运行目录或切换 `run_id` 后，写的是名字带新代号/新 `run_id` 的记录，旧作业删不到；旧记录由直接向集群提交的切代命令清掉，本地执行和 `RASER_SUBMIT_QUEUE` 排队不经过这一步。

集群作业脚本导出了 `RASER_CLUSTER_JOB=1`。集群作业在本次执行中新算完了至少一个所请求的环节时，退出前按顺序自动重新拉起等待它的命令：

1. **外部等待命令**：例如实验在 `-b` 模式下触发了还没有的器件场求解（见 [场求解环节（`stages/field`）](../stages/field.md)），这个实验的命令和工作目录记为等待场作业的命令。命令所在的 project（`RASER_PROJECT_PATH`）、命令所在目录（`RASER_CALL_PATH`）与组件搜索路径（`RASER_COMPONENT_PATH`）也一并记下。场作业跑完后在原工作目录、原 project 与原命令所在目录下重启该命令，不沿用场作业自己的 project、调用目录或组件路径；记下时没有 project 或组件路径的，重启时环境里也没有。退出码为 `0` 后把它从等待列表中移除。递归深度上限为 `8` 层。等待列表写在 `run.json` 所指的场运行记录里；命令往列表里添加、场作业从列表里移除，都先拿场文件夹旁的一把锁（拿不到就等），在锁里经 `run.json` 软链接定位实际目标文件重读列表再写回，两边不会互相覆盖；场重跑时这次没有命令要等的，原有的等待列表照留。`run.<代>.json`/`run.<run_id>.json`、`run.json` 软链接和 `config.json` 都先写进同目录的临时文件，再整体替换原文件或原链接，同时读它的命令或作业看到的是旧记录或新记录，读不到写了一半的，新写入也绝不改写旧代或旧 `run_id` 的独立记录文件。
2. **本实验命令**：`-b` 直接提交时，仅当同次运行中有其他扫描点在 `before` 中等待该目录的上游环节时，主命令才记下原命令和工作目录（没有下游点等待的独立批作业不记原命令，避免每个完工的集群作业重复拉起完整 CLI）。用于跨扫描点共用的上游节点算完后，自动提交等待它的下游扫描点。命令在记录的工作目录、作业自己的 project 下重启，成功重启后由重启方完成汇总发布、不再重复执行分析。递归深度上限等于链上环节的个数。

每次自动拉起前打印 `starting the command again: raser <命令>`，并把子进程环境变量 `RASER_RESUBMIT_DEPTH` 加 `1`。为应对同时结束的另一作业还占着锁，每次拉起最多尝试 `4` 次，相邻两次之间等待 `30 s`。自动拉起运行在集群节点上，`RASER_CLUSTER_JOB=1` 仍有效，因此已有提交记录的作业直接跳过，只提交此前没提交过的作业。

自动续跑失败或达到嵌套深度上限时，作业 `.out` 日志末尾出现以下三行之一：

```text
the command did not start again in 4 tries: give it again when the jobs it waits for are done
not starting the command again: <深度> starts deep, as many as the slices of the chain
not starting raser ...: 8 starts deep
```

第一行说明 `4` 次尝试（每次间隔 `30 s`）都返回非零，常见于另一作业正占锁，或工作节点缺少运行环境与调度器客户端。后两行说明自动拉起已到嵌套深度上限（本实验命令为链上环节的个数，外部等待命令为 `8` 层），程序主动停下，防止循环提交。查看 `<实验>/jobs/` 下 `.out`/`.err` 中每次 `starting the command again: raser ...` 下方的输出；等前置作业完成后，在登录节点手动重跑原命令即可继续。

### 中断续跑

中断或失败后，原样重跑同一条命令（带同一个 `--seed`）即可续跑：已算完的节点按指纹复用，写到一半的节点带 `.part`，只有正式名字的节点算作结果。代码版本和节点记录的不一致时，只给一条提示，结果照常复用。

再次运行时，已提交到集群、还没算完的作业按调度器的回答分别处置。在登录节点重跑 `-b` 时，`hep_sub` 调用 `hep_q -u <当前用户>` 查询，`condor` 调用 `condor_q <集群作业号> -af ClusterId` 查询，单次查询超时 `120 s`：

| 作业的情况 | 本地再运行 | 登录节点 `-b` 再运行 | 集群节点自动续跑 |
| --- | --- | --- | --- |
| 所请求的环节都已算完 | 跳过 | 跳过 | 跳过 |
| 没算完，没有提交记录 | 补算缺的节点 | 提交 | 提交 |
| 没算完，有提交记录，但记录不是这次运行那一代的（旧代的，或不带代号的旧格式） | 直接运行 | 删除提交记录并重新提交 | 删除提交记录并重新提交 |
| 没算完，有提交记录，调度器确认仍在集群中 | 直接运行 | 跳过，打印 `are submitted already` | 跳过 |
| 没算完，有提交记录，调度器确认已不在集群中 | 直接运行 | 删除提交记录并重新提交 | 跳过 |
| 没算完，有提交记录，调度器报错或 `120 s` 超时 | 直接运行 | 保持原状 | 跳过 |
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
  <位置>: job 0 (123456) is no more on the cluster: it failed and is submitted again
  ```

  调度器确认集群上已无该作业，而它没有算完。程序已删掉旧提交记录并重新提交，重提后仍复用已算完的上游节点。到 `<实验>/jobs/` 查看上次作业的 `.out`/`.err` 排查原因，例如被内存限制杀掉时调高 `-mem`。

- **调度器无法查询**：

  ```text
  <位置>: job 0 (123456): the scheduler cannot be asked; left as it is
  ```

  调用 `hep_q` 或 `condor_q` 报错、找不到命令或超过 `120 s`，程序保留提交记录，保持原状。切到有调度器客户端的登录节点、核对 `RASER_SCHEDULER`，待调度器恢复后再跑；已人工确认该作业结束时，删掉它的提交记录后重跑。

- **读记录时记录已被删**：

  ```text
  <位置>: job 0: its record went while it was read; not submitted this time
  ```

  记录在列出和读取之间被删了：作业刚好跑完，或 `raser status` 判它已离开集群。这次不提交，接着处理其余作业；下次续跑按那时的实况处理。

- **等待器件场或上游节点**：

  ```text
  <位置>: jobs <作业号列表> wait for <依赖说明>; run the command again when it is done
  ```

  要读的器件场还没求解完，或另一个扫描点要算的上游节点还没写好。命令跳过这些作业。`-b` 直接提交时，这个扫描点只在等器件场、命令已记进场作业的等待列表的，打印的是 `<位置>: jobs <作业号列表> wait for <依赖说明>; they start again by themselves when it is done`，不记失败，场作业跑完后自动重拉本命令；在等另一个扫描点的上游节点的，记入失败列表，那个作业算完后通常会自动重拉本实验命令；另一条命令正在求解同一个场的，本命令没有记进它的等待列表，记入失败列表，场算完后不会自动重拉本命令。其余情形（本地运行、用宿主机提交队列、达到递归上限、本地另一进程占锁）都记入失败列表，等前置作业完成后再运行原命令即可。

## 规则

### 内置常数

下表是 `jobs.py`、`scheduler.py` 与 `workflow.py` 作业调度部分的内置常数。它们写死在代码中：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| 默认进程池回退并发数 | `4` | 个 | `jobs.py` `run_indexed_jobs` 中 `available_cpus(fallback=4)` 在亲和性与 `os.cpu_count()` 均不可用时的回退核数 |
| `_RAISED` | `^[A-Za-z_][\w.]*(Error\|Exception\|Exit\|Interrupt)\b` | 无 | `jobs.py`，从日志末尾反向匹配 Python 异常行的正则表达式 |
| 单档内存基准 | `8000` | $\text{MB/档}$ | `scheduler.py` `plan_job` 中 `memory_mb = 8000 * batch_level`，每档内存对应的兆字节数 |
| `_NAME_BYTES` | `200` | $\text{B}$ | `scheduler.py`，集群作业脚本基名 `command_name` 的 UTF-8 最大字节数；超长时截断前缀至 `183` $\text{B}$，拼 `_` 与 `16` 位十六进制 SHA-256 摘要 |
| 脚本文件权限 | `0o755` | 无 | `scheduler.py` `gen_job`，写出的 `<command_name>.job` 的权限 |
| `allowed_flavours` | `{"espresso", "microcentury", "longlunch", "workday", "tomorrow", "testmatch", "nextweek"}` | 无 | `scheduler.py` `plan_job`，`condor` 后端允许的 `+JobFlavour` 取值 |
| 集群作业号正则 | `submitted to cluster (\d+)` | 无 | `scheduler.py` `submit_job`，从调度器标准输出提取集群作业号 |
| 调度器查询超时 | `120` | $\text{s}$ | `scheduler.py` `job_alive` 中 `timeout=120`，单次调用 `hep_q` 或 `condor_q` 的超时 |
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
3. **预览返回**：`kwargs["dry_run"]` 为真时，打印规划后直接返回；带 `-t` 时再打印每个还有剩余作业的点对应的候选作业脚本、提交说明和提交命令（预览先于 `_make_shared` 与等待、已提交过滤执行，缺共享场时真实提交会先启动场作业并延后下游作业，且真实提交会按本次运行的新一代写 `--generation`，而预览沿用 `run.json` 里的已有代号），只打印、不写脚本也不提交（网格的只读边界见[`stages/field`](../stages/field.md#gmsh-网格准备指纹与发布ensure_gmsh_mesh)）。
4. **准备器件场（`_make_shared`）**：
   - 遍历各扫描点要读的器件场，同样输入的只处理一次；
   - 对还没有的器件场调用其求解入口（`-b` 时连同等待它的本实验命令和工作目录一起传入）；若捕获 `Running`，打印 `f"{名字}: {running}"` 并继续，下游扫描点随后进入等待；
   - 求解前后各问一次器件场为什么做不出来（`Shared.refused`，现有的原因只有[电流达到上限时提前停止](../stages/field.md)）；有原因时打印 `f"{名字}: {why}"`，不求解也不等待；
   - 若不是 `-b`、也不是 `--dry-run`，求解结束后器件场仍不可用，抛出 `RuntimeError(f"{名字} was made in this process and is still not ready for a point of {root}: waiting would not help")`。
5. **执行各扫描点并汇总**：逐个扫描点启动作业。若有扫描点失败，全部结束后抛出 `SystemExit("\n".join([f"{len(failed)} of {len(todo)} points failed:", *failed]))`。

单独运行 `raser field <实验文件夹>` 时，入口调用 `workflow.make_shared`：以只读方式读取 `config.json`，按其中的设置与扫描取值展开扫描点；`dry_run` 为真时逐点打印 `<root>: <名字> <状态> for <options>`，状态为 `ready`、`to be made` 或器件场做不出来的原因；否则直接调用 `_make_shared`，有做不出来的器件场时在全部处理完后以 `SystemExit` 报出原因（下一节第 1 条的两种命令除外）。

### 扫描点调度与作业启动

对每个扫描点，按以下顺序执行（有代时，在清理标记或旧运行目录、写 `run.json` 与启动作业前均在 `views_lock` 下核对 `generation_active(root, generation)`；写 `run.json` 时亦在 `_waiting_lock` 内复核；若当前代已非活跃代，打印 `<实验目录>: <代> is no longer the run of <种子标签>: a newer command took it over; nothing to go on with` 并立即中止调度，后续也不再分析或发布视图）：

1. **筛出等待前置的作业**：要读的器件场不可用，或另一个扫描点要算的上游还没写好时，把这些作业从待跑列表中移出，打印等待提示并记入 `failed`。器件场做不出来的点（`_make_shared` 给出了原因）不启动任何作业，原因记入 `failed`；两种命令只打印原因，不记失败：由集群作业重新拉起的（带 `--generation`），否则 `_run_again` 会当作没拉起来而再试几次；`-b` 且 `RASER_SUBMIT_QUEUE` 非空的，否则宿主机不提交队列里其他点的作业。
2. **记下续跑信息**：`-b` 且 `RASER_SUBMIT_QUEUE` 非空时，跳过这一步；`-b` 且 `RASER_SUBMIT_QUEUE` 未设或为空时，记下去掉内部续跑参数的原命令词与 `os.getcwd()`，再调用 `_not_submitted` 过滤待跑作业：
   - 这次运行有代且持有该运行目录锁（`_folder_lock` 返回非 `None`）时，先删掉 `batch/` 里名字不以 `.<这一代>.submitted` 结尾的全部提交记录（别的代的，和名字不带代号的旧格式），每条打印 `<记录名> was submitted for another run: its job is submitted again`；未持运行目录锁时跳过这一步，不删其他代的记录；
   - 作业没有这一代名下的提交记录时保留；
   - 读首个记录时它已被删掉（`FileNotFoundError`）的，打印 `job <作业号>: its record went while it was read; not submitted this time`，这次不提交；
   - 环境变量 `RASER_CLUSTER_JOB` 非空时直接跳过；
   - 未设 `RASER_CLUSTER_JOB` 时，读出首个记录的 `"job"`，按作业号去重缓存调用 `scheduler.job_alive(job)`：返回 `False` 时打印 `is no more on the cluster`、删除该作业全部提交记录并保留；返回 `None` 时打印 `the scheduler cannot be asked; left as it is` 并跳过；返回 `True` 时静默跳过；
   - 循环结束后若有作业因已提交被跳过，打印 `<位置>: jobs <已跳过作业号升序列表> are submitted already`；
   - 调用 `_not_submitted` 返回后再次核对 `generation_active`，若已非活跃代则立即停止，不覆写 `run.json` 也不提交；
   - 过滤后没有作业可跑时，进入下一个扫描点。
3. **分三路启动作业（`_start`）**：记 `single = kwargs.get("jobs") is None and not kwargs["batch"]`，`alone = len(todo) == 1`；`_start` 直接沿用当前运行记录的代号（不再从可能被并发覆写的 `run.json` 重读）：
   - **当前进程模式（`single and alone`）**：在 `with _logged(<作业日志>):` 上下文中直接调用 `_run_job`。`_logged` 用 `_Both` 把 `sys.stdout` 和 `sys.stderr` 同时写向终端与日志文件；捕获 `BaseException` 时把 `traceback.format_exc()` 写入日志后原样重抛，并在 `finally` 恢复标准流。
   - **独立子进程模式（`single and not alone`）**：拼出作业的子命令词，调用 `_own_process` 转调 `jobs._run_local_job(words, <作业日志>)`。`_run_local_job` 用当前 Python 解释器以 `subprocess.Popen(..., stdout=PIPE, stderr=STDOUT, text=True, bufsize=1)` 行缓冲转发输出到终端与日志。退出码非零时调用 `jobs.last_line(log)`（先取非空行，无文件为 `"no log"`、全空为 `"an empty log"`，逆序找首个匹配 `_RAISED` 的行，未命中取末行），抛出 `RuntimeError(f"the job failed: {jobs.last_line(log)} ({log})")`。
   - **本地进程池或集群模式（`not single`）**：`-b` 且 `RASER_SUBMIT_QUEUE` 非空时，先打印宿主机队列提示行。随后调用 `jobs.run_indexed_jobs(..., count=len(left), use_cluster=kwargs["batch"], mem=kwargs["mem"], destination=<应用的实验为 "."，其余为命令首词>, indices=left, ...)`：
     - `use_cluster=False` 时，仅 1 个作业直接调用 `_run_local_job(..., workers=1)`；多个作业时启动 `ProcessPoolExecutor(max_workers=min(len(plan.commands), available_cpus(fallback=4)))` 并行执行 `_run_local_job`。全部任务结束后若有异常，为每个带日志的失败作业拼出 `\n  job <index>: <last_line(log)> (<log>)`，抛出 `RuntimeError`（链接首个底层异常）。
     - `use_cluster=True` 时，逐个作业调用 `scheduler.main(destination, command, mem, is_test=False)`；成功时记入 `accepted` 并触发 `submitted(index, getattr(plan, "job_id", None))` 回调写提交记录，失败时记入 `failed` 并继续提交其余作业。循环结束后若 `failed` 非空，按 `RASER_SUBMIT_QUEUE` 是否非空选 `"queued"` 或 `"accepted"` 抛出 `RuntimeError`（链接首个底层异常）。
4. **多点错误汇总**：`_start` 抛出 `Exception` 时，若只有一个扫描点，立即重抛；若有多个，打印异常回溯，把 `f"  {folder}: {error!r}"` 追加到 `failed`，继续处理其余扫描点。

### 集群脚本生成、提交与状态查询

1. **校验与生成作业计划（`jobs.plan_indexed_jobs`）**：检查 `count > 0`（否则抛 `ValueError("Indexed job count must be positive")`）与 `mem > 0`（否则抛 `ValueError("Indexed job memory level must be positive")`）。按 `range(count)`（`indices is None` 时）或 `indices` 为每个编号拼接 `(*command_prefix, *tail, "--job-index", str(index))`，返回 `IndexedJobPlan`；`jobs.run_indexed_jobs` 带 `dry_run=True` 时直接返回这份计划。辅助函数 `jobs.command_tail(argv, command_prefix, remove_options)` 去掉匹配的前缀、`remove_options`（含 `--opt val` 与 `--opt=val` 两种写法）以及 `-b`、`--batch`、`--dry-run`。
2. **规划单作业脚本与提交命令（`scheduler.plan_job`）**：
   - 检查 `batch_level > 0`（否则抛 `ValueError("Batch memory level must be positive")`）及 `_tokens(command)` 非空（否则抛 `ValueError("Batch worker command must contain tokens")`）；
   - 计算申请内存 `memory_mb = 8000 * batch_level`（$\text{MB}$），输出目录 `directory = project_path(destination_subfolder, "jobs")`；
   - 构造 `command_name = "_".join(command_tokens).replace("/", "_")`。若 `len(command_name.encode()) > 200`，取其 UTF-8 字节的 SHA-256 十六进制前 `16` 位为 `digest`，把前缀截断至前 `183` 字节（`decode(errors="ignore")`），拼成 `<前缀>_<digest>`；
   - 令 `job_file = directory / f"{command_name}.job"`、`worker = ("raser", *command_tokens)`，读 `RASER_SCHEDULER`（默认 `"hep_sub"`）：
     - 为 `"hep_sub"` 时，取 `group_name = group or grp.getgrgid(os.stat(".").st_gid)[0]`，拼出 `("hep_sub", "-o", str(directory), "-e", str(directory), str(job_file), "-mem", str(memory_mb), "-g", group_name)`，返回 `ClusterJobPlan`；
     - 为 `"condor"` 时，读 `RASER_CONDOR_JOB_FLAVOUR`（默认 `"workday"`），不在 `allowed_flavours` 中时抛 `ValueError(f"Unknown HTCondor job flavour: {flavour}")`；用 `directory.resolve()` 与 `job_file.resolve()` 构造绝对路径的 `submit_description`（含 `executable`、`output`、`error`、`log`、`request_memory`、`getenv = True`、`+JobFlavour`、`queue`），令 `submit_file = directory / f"{command_name}.sub"`、`submit = ("condor_submit", str(submit_file))`，返回 `ClusterJobPlan`；
     - 为其他值时抛 `ValueError(f"Unknown scheduler: {scheduler}")`。
3. **生成工作节点脚本（`scheduler.worker_script`）**：
   - 写出 `#!/bin/bash` 后先记录 `raser_x11_sources`（`/tmp/.X11-unix`、`/tmp/.X11-unix/`、`$HOME/.Xauthority`、`${XDG_RUNTIME_DIR:-}`、`${XAUTHORITY:-}`、`${APPTAINERENV_XAUTHORITY:-}`、`${SINGULARITYENV_XAUTHORITY:-}`）；
   - 执行 `unset` 清除 `_WORKER_UNSET` 中的 `7` 个变量，再执行 `export RASER_CLUSTER_JOB=1`，并导出 `RASER_CALL_PATH=<calling_folder() 的绝对路径>`；若当前环境设了非空的 `RASER_PROJECT_PATH` 或 `RASER_COMPONENT_PATH`，也分别把 `project_root().absolute()` 与 `resolved_component_path_env(...)` 的绝对路径一并导出；
   - 遍历 `_WORKER_BIND_VARIABLES` 中的 `7` 个变量，对非空变量按 `,` 拆分，滤掉源路径 `${raser_bind%%:*}` 命中 `raser_x11_sources` 的项后重新导出；
   - `REPO_ROOT is not None`（源码树）时，先 `cd <REPO_ROOT> || exit 1`，再按 `RASER_ENV_ROUTE` 非空与否执行 `. env/setup_cvmfs.sh <route> || exit $?` 或 `. env/setup.sh || exit $?`；无论是否为源码树，执行命令前均切回提交时的当前工作目录 `cd <os.getcwd()> || exit 1`；
   - 末尾在提交目录原样执行 `shlex.join(worker_command)`（在 `conda` 路由、SIF 路由 `ubuntu`/`el9` 与包安装下均在该目录运行；SIF 路由下 `raser-exec` 在容器内激活环境后切回调用目录）。
4. **落盘与提交（`scheduler.main`、`gen_job`、`submit_job`）**：
   - `is_test=True` 时只把脚本、可选 `.sub` 正文与提交命令打印到标准输出并返回 `plan`；
   - `is_test=False` 时由 `gen_job` 创建父目录、以 UTF-8 写出 `<command_name>.job`（末尾附换行）并设权限 `0o755`；有 `submit_file` 时以 UTF-8 写出 `.sub`；
   - `submit_job` 检查 `RASER_SUBMIT_QUEUE`：非空时按 `calling_folder() / Path(queue).expanduser()` 解析队列路径（相对路径写在命令所在目录，不随 `cd` 落进实验目录），以追加模式写入 `shlex.join(plan.submit_command) + "\n"` 并返回 `None`；未设时调用 `subprocess.run(plan.submit_command, shell=False, check=True, capture_output=True, text=True)`，原样打印 `result.stdout`，用 `submitted to cluster (\d+)` 提取作业号（未匹配时为 `None`），经 `replace(plan, job_id=...)` 返回。
5. **原子写提交记录（`workflow._note_submitted`）**：`job is None` 时直接返回。否则拼出 JSON 行 `{"job": <job>, "time": "<YYYY-MM-DD HH:MM:SS>", "generation": <代或 null>}`（无视图代时附带 `"run_id"`）加换行，记录名由 `_submitted(<运行目录>, <作业号>, <环节>, <代或 run_id>)` 给出（见上文；代是 `points/` 下那一代视图的目录名，只占路径的一段。由于 `--seed` 限定在 $[0, 2^{63}-1]$ 内、`seed_<种子>` 至多 `24` 字节，代目录名 `.seed_<种子>.<时间>_<6位十六进制>` 约 `48` 字节、无 `--seed` 时间标签约 `45` 字节，组合 `<环节>_<作业号>.<代>.submitted` 及其同目录临时文件名 `<记录名>.<pid>.part` 均远低于常见文件系统的 `NAME_MAX = 255` 字节上限，不会因种子过长触发 `ENAMETOOLONG`）；先写同目录临时文件 `<记录名>.<pid>.part`，再经 `os.replace(part, path)` 整体换上（同名旧记录被新记录替换）。
6. **查询集群作业存活（`scheduler.job_alive`）**：按 `RASER_SCHEDULER`（默认 `"hep_sub"`）选 `["hep_q", "-u", getpass.getuser()]` 或 `["condor_q", str(job_id), "-af", "ClusterId"]`，以 `timeout=120` 执行子进程。抛出 `OSError`、`subprocess.TimeoutExpired` 或返回码非 `0` 时返回 `None`；否则收集所有首词以数字开头的输出行中 `words[0].split(".")[0]` 构成集合 `held`，返回 `str(job_id) in held`。

### 单作业执行与集群自动续跑

1. 作业进入 `workflow._run_job` 后，按 `--generation` 或 `--run-id` 取得作业锁 `batch/job_<作业号>.<标识>.lock`（无标识时为 `batch/job_<作业号>.lock`）。程序核对作业携带的标识、本次提交的 `run.<标识>.json` 和当前 `run.json`。缺少标识、记录缺失或三者不一致时，作业直接退出，即使旧记录仍在也不执行。通过检查的作业按依赖顺序执行请求的环节，跳过已经完成的环节。
2. 分片作业结束时打印 `f"{JOB_ENDED}: {','.join(wanted)}"`。作业只删除自己这一代或 `run_id` 名下已完成环节的提交记录。程序取得运行目录旁的等待列表锁，有视图代时再取得视图锁。在锁内重读 `run.json`，核对运行标识和作业号，全部环节完成且作业仍有效时才写入 `job_<作业号>.done`。无视图代的命令切换 `run_id` 时，在同一把等待列表锁内清除旧的整作业完成标记，再切换 `run.json`。这样，旧作业在切换前写入的标记会被清除，切换后结束的旧作业也无法写入标记。
   已被接管的作业打印 `<运行目录>: <标识> is no longer the run there (<标识> is): the job starts no command` 后退出。仍然有效的作业释放锁后调用 `_start_again(..., progress=<本次是否新算完了所请求的环节>)`，续跑命令带 `--seed-folder <种子标签>` 与 `--generation <代>`。在集群上且有代时，程序再按运行记录发布。不要求发布的只写这一代的视图，有分析的调用分析，否则调用 `publish_latest`。
3. **集群自动续跑（`_start_again` 与 `_run_again`）**：
   - 未设 `RASER_CLUSTER_JOB` 或 `progress` 为假时直接返回；
   - 程序读取当前递归深度 `depth = int(os.environ.get("RASER_RESUBMIT_DEPTH", "0"))`。读取等待列表和移除等待项时，程序再次核对运行标识。标识已经变化时，旧作业停止处理，保留新运行的等待列表。
   - **外部等待命令**：逐条读出等待列表的命令词：`depth >= 8` 时打印 `not starting raser <words>: <depth> starts deep`；否则把等待条目里记录的 `RASER_CALL_PATH` 与 `RASER_COMPONENT_PATH`（若记录有对应字段）连同 `entry.get("project")` 一起作为位置参数传给 `_run_again(words, entry["cwd"], depth, entry.get("project"), overrides)`，返回 `True` 后把该条目从等待列表移除；
   - **本实验命令**：记有原命令时，先检查 `depth >= <链上环节的个数>`，满足时打印 `not starting the command again: <depth> starts deep, as many as the slices of the chain` 并返回；否则调用 `_run_again(<原命令词>, <原工作目录>, depth, <当前 RASER_PROJECT_PATH>)`；
   - `_run_again(words, cwd, depth, project, env_overrides=None)` 打印 `starting the command again: raser <words>`，在子进程环境中把 `RASER_RESUBMIT_DEPTH` 置为 `str(depth + 1)`，`project` 非空时把 `RASER_PROJECT_PATH` 置为它，为空时从环境中去掉 `RASER_PROJECT_PATH`，对 `env_overrides` 中的键非空时设为该值、为空时从环境中去掉，循环 `attempt` $\in \{0, 1, 2, 3\}$：非首次尝试前 `time.sleep(30)`，以 `cwd` 启动 `raser` 子进程（`check=False`），返回码为 `0` 立即返回 `True`；`4` 次全非零则打印 `the command did not start again in 4 tries: give it again when the jobs it waits for are done` 并返回 `False`。

## 软件实现

### 模块与函数分工

- `src/raser/lifecycle/jobs.py`：编号作业的计划构建、命令行尾参数清理与本地/集群批量派发。`command_tail` 剥离命令前缀、`--batch`/`--dry-run` 及指定选项；`plan_indexed_jobs` 校验作业数与内存档位，生成 `IndexedJobPlan`；`_run_local_job` 与 `last_line` 负责子进程执行、终端与日志双写，以及跳过 C++ 尾行提取 Python 异常摘要；`run_indexed_jobs` 按 `use_cluster` 经 `scheduler.main` 串行提交集群，或经 `ProcessPoolExecutor` 本地并行执行，并汇总失败作业。
- `src/raser/lifecycle/scheduler.py`：集群作业目录定位、脚本生成、调度器提交与在轨状态查询。`job_dir` 定位 `<实验>/jobs/`；`plan_job` 组装 `hep_sub` 或 HTCondor 的 `ClusterJobPlan`（含 `200` 字节脚本名截断与内存换算）；`worker_script` 与 `gen_job` 生成清理 X11 变量与容器绑定、导出 `RASER_CLUSTER_JOB=1` 与规划时的绝对命令所在目录和工作区根目录、装好环境后切回提交目录运行命令、权限 `0o755` 的 bash 脚本；`submit_job` 写宿主机队列 `RASER_SUBMIT_QUEUE` 或调用调度器并解析集群作业号；`main` 统筹规划、预览、写盘与提交；`job_alive` 经 `hep_q` 或 `condor_q` 查询作业是否还在；`run_cmd` 提供通用外部命令的预览与执行。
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
| `ClusterJobPlan` | `scheduler.py` | `submit_command` | `tuple[str, ...]` | 无 | 调度器提交命令词（`hep_sub ...` 或 `condor_submit ...`） |
| `ClusterJobPlan` | `scheduler.py` | `submit_file` | `Path \| None` | 无 | HTCondor 的 `<command_name>.sub` 路径（`hep_sub` 为 `None`） |
| `ClusterJobPlan` | `scheduler.py` | `submit_description` | `str \| None` | 无 | `.sub` 文件正文（`hep_sub` 为 `None`） |
| `ClusterJobPlan` | `scheduler.py` | `job_id` | `str \| None` | 无 | 调度器返回的集群作业号（未提交、入队或未匹配时为 `None`；`as_dict()` 略去此字段） |
| `Running` | `workflow.py` | 继承 `SystemExit` | 异常类 | 无 | 锁被其他进程持有时抛出，只输出一行占用提示就退出 |
| `_Both` | `workflow.py` | `stream`, `log` | 文本流 | 无 | 当前进程模式下同时写终端流与作业日志的双写代理 |

## 接口

### 选项与环境变量

使用者能设的作业与集群参数只有下表这些命令行选项和环境变量。其余参数（单档内存基准 `8000 MB`、进程池回退并发数 `4`、脚本基名 `200 B` 截断上限与 `16` 位摘要、调度器查询超时 `120 s`、自动续跑重试 `4` 次与间隔 `30 s`、外部等待递归上限 `8` 层、本实验续跑递归上限等于链上环节的个数，以及清空的 X11 变量与过滤的挂载路径清单）都写死在代码里。

| 选项或键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `-s`, `--jobs` | 无（按 `1` 处理） | 个 | 每个扫描点并行运行的作业数，作业号为 `0` 到 `<数量> - 1` |
| `--dry-run` | 关 | 无 | 只打印将要运行的扫描点、环节和作业状态，打印完即返回；对 `raser field <实验文件夹>` 打印器件场是 `ready`、`to be made`，还是做不出来的原因 |
| `-b`, `--batch`（子命令选项） | 关 | 无 | 把待运行作业提交到集群；省略 `-s` 时提交作业 `0` |
| `-b`, `--batch`（顶层全局选项） | `0`（计数） | 档（`8000 MB`） | 写在子命令前，可连写为 `-b`、`-bb`、`-bbb` 等；开启集群提交，内存档位取 $\max(\text{-mem},\, \text{计数})$ |
| `-mem` | `1` | 档（`8000 MB`） | 每个集群作业申请的内存档位，须为正整数；实际申请 $8000 \times \text{档位}\ \text{MB}$ |
| `-t`, `--test`（顶层全局选项） | 关 | 无 | 只能写在子命令前，与 `-b`/`--batch` 同时给出时生效（`-b` 写在子命令前后都算）：只检查并预览提交信息，不写脚本也不提交；不带 `-b` 单独给出时报错退出 |
| `RASER_SCHEDULER` | `"hep_sub"` | 无 | 集群调度器后端：`"hep_sub"`（调用 `hep_sub`/`hep_q`）或 `"condor"`（调用 `condor_submit`/`condor_q`） |
| `RASER_CONDOR_JOB_FLAVOUR` | `"workday"` | 无 | 只在 `RASER_SCHEDULER=condor` 时生效，写入 `.sub` 的 `+JobFlavour`；允许值为 `"espresso"`、`"microcentury"`、`"longlunch"`、`"workday"`、`"tomorrow"`、`"testmatch"`、`"nextweek"` |
| `RASER_ENV_ROUTE` | 未设置 | 无 | 只在从源码树提交集群作业时读取：非空（如 `conda`、`ubuntu`、`el9`）则脚本执行 `. env/setup_cvmfs.sh <路线名>`，未设或为空则执行 `. env/setup.sh` |
| `RASER_SUBMIT_QUEUE` | 未设置 | 无 | 宿主机提交队列文件路径（SIF 路线由 `env/setup.sh` 的 `raser` 封装自动设置）；相对路径按命令所在目录解析；非空时把提交命令追加写入该文件，由宿主机提交，并跳过原命令的记录 |
| `RASER_CLUSTER_JOB` | 未设置 | 无 | 集群作业脚本自动导出为 `"1"`，表示当前进程在集群工作节点上；开启作业完成后的自动续跑，并跳过已有提交记录的作业；通常由程序自动设置 |
| `RASER_RESUBMIT_DEPTH` | `"0"` | 层 | 集群自动重新拉起命令的当前递归深度，每拉起一层加 `1`；通常由程序自动设置 |

主命令派发作业时还自动传递隐藏的内部选项 `--job-dir <运行目录>`、`--job-index <作业号>`，以及按运行隔离记录时使用的 `--generation <代>` 或 `--run-id <run_id>`。`--job-dir` 使用相对路径时，预演和实际执行都以调用目录为起点解析路径。

### 读写的文件

- **节点**：作业把各环节的结果写进 `<实验>/nodes/<环节>/<节点号>/`；写到一半的节点带 `.part` 后缀，写完才改成正式的名字。每个节点单独加锁。节点与 `node.json` 见 [片与重跑](slices.md)。
- **作业日志**：每个作业一份纯文本日志，记录标准输出与标准错误（当前进程模式只含 Python 层的输出与回溯）。作业跑完请求的环节后，末尾打印 `raser: the job ran its slices: <逗号分隔的环节名>`；本地作业失败时由 `jobs.last_line` 读出摘要。
- **提交记录**：集群直接提交并取得作业号后写出的 JSON，`batch/<环节>_<作业号>.<代>.submitted`（无视图代的运行为 `batch/<环节>_<作业号>.<run_id>.submitted`，旧版无标识格式为 `batch/<环节>_<作业号>.submitted`），含 `"job"`（集群作业号）、`"time"`（本地时间，格式 `YYYY-MM-DD HH:MM:SS`）和 `"generation"`（代或 `null`，有 `run_id` 时另含 `"run_id"`）。写入时先写同目录 `<记录名>.<pid>.part`，再经 `os.replace` 整体换上；因 `--seed` 限定在 $[0, 2^{63}-1]$（见 [实验、扫描点与种子](experiments.md#种子)），提交记录与 `.part` 临时文件名长度均保持在 `NAME_MAX = 255` 字节内。作业算完对应环节后删自己这一代/`run_id` 的；持有运行目录锁且直接向集群提交的切代命令删别的代/别的 `run_id` 的和旧格式的（未持运行目录锁降级时不删别代记录），本地执行和 `RASER_SUBMIT_QUEUE` 排队不经过这一步；登录节点或 `raser status` 确认该作业已离开集群后删除。
- **`<实验>/jobs/<command_name>.job`**：`scheduler.gen_job` 写出的 UTF-8 可执行 bash 脚本（权限 `0o755`）。它清理 X11 环境变量与容器绑定、导出 `RASER_CLUSTER_JOB=1`、`RASER_CALL_PATH` 及已设置的绝对 `RASER_PROJECT_PATH`/`RASER_COMPONENT_PATH`、按源码树或包安装模式切换目录并激活环境，再执行 `raser <作业命令>`。
- **`<实验>/jobs/<command_name>.sub`**：只在 `RASER_SCHEDULER=condor` 时由 `scheduler.main` 写出的 UTF-8 HTCondor 提交描述，记录绝对路径的 `executable`、`output`、`error`、`log`，内存请求 `request_memory`（单位 $\text{MB}$）、`getenv = True`、`+JobFlavour` 与 `queue`。
- **`<实验>/jobs/<command_name>.out`、`.err`（及 `.log`）**：集群作业的标准输出、标准错误及调度器事件日志（纯文本）。`hep_sub` 按 `-o`/`-e` 在 `<jobs目录>` 下写出带集群作业号的 `.out`/`.err`；`condor` 按 `.sub` 写出 `<command_name>.out`、`<command_name>.err` 与调度器日志 `<command_name>.log`。
- **`RASER_SUBMIT_QUEUE` 指向的队列文件**：`scheduler.submit_job` 追加写入的 UTF-8 文本，每行一条经 `shlex.join` 转义的调度器提交命令，供宿主机 `raser` 封装函数在容器退出后逐行提交。

`config.json` 与 `points.json` 见 [实验、扫描点与种子](experiments.md) 和 [片与重跑](slices.md)。
