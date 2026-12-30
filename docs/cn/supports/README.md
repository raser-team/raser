# 公共基础设施（`supports`）

`src/raser/supports/` 处于 RASER 软件分层的最底层（分层边界见[架构总纲](../architecture.md)），只导入 Python 标准库和 `psutil`；出图（`figures`）另外导入 matplotlib，随机数播种（`seeding`）另外导入 NumPy 与 SciPy；ROOT 经 `root` 取用，用到时才导入。它承接[命令行接口（`raser`）](../cli.md)传入的命令目标参数、运行环境变量、退出清理请求与异常拦截，执行项目路径解析与内置模板复制（`paths`）、项目内输出边界检查与目录创建（`output`）、缺失依赖报告（`dependency`）、进程退出清理回调（`process`）、函数内存占用采样（`memory_decorator`）、作业随机数播种与种子派生（[`seeding`](seeding.md)）及各环节共用的出图样式与存图（[`figures`](figures.md)），把解析好的 `Path` 对象、目录操作、依赖异常及内存诊断交给[实验、扫描点与种子](../lifecycle/experiments.md)、[仿真链与环节入口（`stages`）](../stages/README.md)、[器件模型（`core/device`）](../core/device.md)等上层模块，以及 `components` 和测试包 `raser_bench`、应用包 `raser_app`。

## 行为

### 项目、模板与组件路径解析（`paths`）

无论 RASER 从源码树运行还是作为已安装包运行，命令行启动、实验初始化与各环节读取组件时，都通过 `raser.supports.paths` 解析当前项目根目录、内置模板、测试类与应用类的包内文件，并按四级优先级查找组件文件。当实验配置里的 `field.voltage` 设为 `[100, 200]` 并运行下面这条命令时：

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

命令行入口在进入子命令前调用 `infer_project_root("HPK-Si-PiN")`（解析到命令所在目录下的 `./HPK-Si-PiN/`，它还不存在时先由内置模板 `HPK-Si-PiN` 复制出来）并通过 `project_root_context()` 设定路径上下文，使各层解析到如下路径：

```text
calling_folder()      -> ./
project_root()        -> ./HPK-Si-PiN/
component_file_path() -> src/raser/components/device/HPK-Si-PiN.json
                         src/raser/components/source/    放射源 decay/Sr90
                         src/raser/components/g4setup/   Geant4 装置 device_alone
                         src/raser/components/afe/       SantaCruz、Gali52、Termination50
```

组件按类别分文件夹：`device/` 放器件，`source/` 放放射源和束流，`g4setup/` 放 Geant4 装置，`g4macro/` 放 Geant4 可视化宏，`laser/` 放激光与吸收系数表，`afe/` 放前端放大器、端接电路与线缆，`digitizer/` 放采样和量化设置，`trigger/` 放触发条件。

### 项目内输出路径保护（`output`）

各环节与核心模块在当前项目下构造输出目录时，通过 `raser.supports.output` 校验相对路径片段。路径片段含绝对路径或 `".."` 时，操作在访问磁盘前即抛出 `ValueError` 中止：

```text
output(__file__, "nodes", "<节点号>") -> <器件 project>/<模块工作目录>/nodes/<节点号>/
output(__file__, "../out")            -> ValueError: Output label must remain inside the project: ../out
```

### 缺失依赖捕获与提示（`dependency`）

当子命令运行所需的外部程序或 Python 包在当前环境中未安装时，模块构造并抛出 `raser.supports.dependency.MissingDependency`（或由命令行入口拦截 `ROOT_MODULES` 中的 `ModuleNotFoundError` 并替换为 `ROOT_MISSING`）。命令行入口捕获该异常后，向标准错误输出单行原因与安装命令，并以退出码 `1` 结束进程：

```text
raser: ROOT's Python bindings are not available in this Python. Install them with conda install -c conda-forge root_base
```

### 工作进程的资源分配与退出清理（`process`）

`worker_budget` 将 `available_cpus` 给出的可用核数除以上层并发数 `RASER_LOCAL_WORKERS`，向下取整，再按任务数、调用方给出的上限和内存预算限制并发数。没有任务时返回 0，有任务时至少运行一个。没有批作业分配或 `PYTHON_CPU_COUNT` 限制时，单作业可以使用全部可用核。

调用方提供每个工作进程的内存估算（字节）时，各上层作业均分可用内存的 80%。`available_memory_bytes` 取可读上限中的最小值，包括 Slurm 的 `SLURM_MEM_PER_NODE` 和 `SLURM_MEM_PER_CPU` 乘以分配核数（两者均按 MiB 换算）、Linux cgroup v1/v2 限额减去已用量、`/proc/meminfo` 的 `MemAvailable`。macOS 按物理内存的 75% 估算。无法取得任何上限时返回 `None`，仅按核数、任务数和调用方上限分配。

`worker_env` 要求 `workers` 至少为 1，否则抛出 `ValueError`。它复制环境，将各层并发数相乘。并发数大于 1 时，子进程的 `OMP_NUM_THREADS`、`OPENBLAS_NUM_THREADS`、`MKL_NUM_THREADS`、`NUMEXPR_NUM_THREADS`、`VECLIB_MAXIMUM_THREADS` 均为 1。

工作子进程首次加载 `process` 时，如果内部标记为 `RASER_WORKER_NICE=10`，就通过 `lower_worker_priority` 调用一次 `os.nice(10)`，随后将标记更新为 `applied`。系统不支持或拒绝调整时，子进程仍会继续运行。后代进程继承优先级和 `applied` 标记，即使中间进程没有调用 `worker_env`，后续调用也会保留标记，避免重复降低优先级。加载模块时会清除其他无效标记。

需要在进程结束前释放外部资源或收尾运行状态的模块，在运行期间调用 `raser.supports.process.at_process_end()` 注册无参清理函数。命令在 `main()` 的 `finally` 块中调用 `process.close()`，按后进先出（LIFO）顺序逐个弹出并执行已注册的回调，每个回调只运行一次：

```python
from raser.supports import process

process.at_process_end(cleanup_first)
process.at_process_end(cleanup_second)
process.close()  # 先执行 cleanup_second()，再执行 cleanup_first()
```

### 函数内存占用诊断（`memory_decorator`）

被 `@memory_decorator` 装饰的函数在每次调用前后，通过 `psutil` 读取当前进程的常驻集大小（`rss`）和虚拟内存大小（`vms`），换算为 $\text{MB}$ 后向标准输出打印调用前、调用后及增量的内存记录。[场求解与加载（`core/field`）](../core/field.md)中 `loop_section.py` 的 `loop_solver` 使用了该装饰器（环节调度见[场求解环节（`stages/field`）](../stages/field.md)），调用时终端输出如下：

```text
Memory usage before calling loop_solver: RSS = 357.12 MB, VMS = 402563.59 MB
...
Memory usage after calling loop_solver: RSS = 358.62 MB, VMS = 402563.59 MB
Memory increase: RSS = 1.50 MB, VMS = 0.00 MB
```

## 规则

### 内置常数

下表列出 `paths.py`、`dependency.py` 与 `memory_decorator.py` 中的全部模块级常数与固定换算因子：

| 常数名 | 值 | 单位 | 定义位置与含义 |
| --- | --- | --- | --- |
| `PACKAGE_ROOT` | `Path(__file__).resolve().parents[1]` | 无 | `paths.py`：`raser` 包所在的根目录；源码树下为 `<REPO_ROOT>/src/raser`，包安装模式下为安装目录中的 `raser` |
| `REPO_ROOT` | `source_tree()` 返回值（`Path` 或 `None`） | 无 | `paths.py`：源码检出或 `pip install -e` 运行时的仓库根目录；作为普通包安装时为 `None` |
| `DEFAULT_COMPONENT_ROOT` | `PACKAGE_ROOT / "components"` | 无 | `paths.py`：内置组件库根目录；源码树下为 `src/raser/components` |
| `TEMPLATES` | `importlib.resources.files("raser") / "templates"` | 无 | `paths.py`：内置模板的根目录，只读；源码树下为 `src/raser/templates`，包安装模式下为安装目录中的 `raser/templates` |
| `ROOT_MODULES` | `{"ROOT", "cppyy"}` | 无 | `dependency.py`：ROOT 的 Python 绑定对应的顶层模块名集合 |
| `ROOT_MISSING` | `MissingDependency("ROOT's Python bindings are not available in this Python", "Install them with conda install -c conda-forge root_base")` | 无 | `dependency.py`：缺少 PyROOT 时由命令行入口统一打印的预构造异常实例 |
| `1024**2` | `1048576` | $\text{B/MB}$ | `memory_decorator.py`：将 `psutil` 内存字节数（$\text{B}$）换算为兆字节（$\text{MB}$）的除数 |

### 源码树检测与项目根目录解析

`paths.py` 按以下顺序确定源码树、命令所在目录与项目根目录：

1. **源码树判定（`source_tree(package_root=PACKAGE_ROOT)`）**：取上两级目录 `tree = package_root.parents[1]`。若同时满足 `package_root.parent.name == "src"` 且 `(tree / "pyproject.toml").is_file()` 为真，返回该仓库根目录 `tree`（`Path`）；否则返回 `None`。模块导入时调用 `source_tree()` 初始化 `REPO_ROOT`。
2. **命令所在目录（`calling_folder()`）**：取环境变量 `RASER_CALL_PATH`，未设置时取 `Path.cwd()`。只写名字的 project、绘图命令的输出都落在它下面，源码树与包安装模式相同。
3. **按名字找 project（`project_of(name)`、`named_project(name)`）**：`project_of(name)` 返回 `calling_folder() / name`，不查别处，也不建任何东西。`named_project(name)` 在 `project_of(name)` 不是目录、且 `name` 是内置模板名（`template_names()`，即 `TEMPLATES` 下的文件夹名）时，先调用 `copy_template(name, project_of(name))` 把模板下的全部文件按原相对路径复制过去，打印一行 `<路径>: a new project, from the built-in template <name>: <各文件相对路径，逗号分隔>`，再返回该路径；目录已存在时不复制、不覆盖其中任何文件。名字既不是目录也不是模板时报错退出并列出全部内置模板（措辞见下文 `infer_project_root`）；`named_project(name, device=True)` 给收组件库任一器件的命令（`raser field`、`field --draw`、`device --draw`、`readout --draw network`）用，这时不报错，返回 `project_of(name)`，由写入的一方建出。接受名字的命令都在读实验设置、查任何器件之前调用它；实验命令和应用先看当前文件夹是不是这条命令的实验（当前文件夹 `config.json` 的 `workflow` 第一个词是这条命令，带器件时 `device` 也是这个名字），是就用当前文件夹、不调用它；`raser field <器件>` 在这个器件的 `field` 文件夹里运行时用其上一级；设了 `RASER_PROJECT_PATH` 时用它（见下文 `infer_project_root` 与[命令行接口（`raser`）](../cli.md)）。环节命令只写名字时只用它返回的 project。模板只经 `importlib.resources` 读取。`copy_template` 先把目标解析成真实路径，在解析后的父目录下建缺的各级文件夹（不沿写出的 `..` 建），再把全部文件写进同一父目录下用 `mkdir` 建的临时文件夹（权限按 umask，与直接 `mkdir` 的文件夹一样），写完后用 `os.rename` 改名成目标，一次发布；中途出错时删掉临时文件夹，不留下只有部分文件的目标，下次运行重新完整复制。改名时目标已在（另一个同时开始的首次运行先发布了它），这次的副本删掉，已在的目标再按真实路径检查一次（见下文 `refuse_in_templates`）后返回 `None`，`named_project` 直接用已在的目标，不打印那一行；`copy_template` 遇到解析后的目标已是文件夹（含空文件夹）时不复制、返回 `None`，是文件或悬空软链接时报 `FileExistsError`，从不替换已在的东西。`raser new --from` 走同一个 `copy_template`，目标已在时照样报错：写出的路径或其解析后的真实路径上已有任何东西（文件、文件夹、悬空软链接）都算已在。`refuse_in_templates(path)` 返回路径的真实路径（跟随全部软链接），调用方随后在这个真实路径上建文件夹、打开文件；路径里已有的某一段不是文件夹而后面还有段时（如 `config.json/..`），报 `NotADirectoryError`，不让解析时的 `..` 把它消掉；真实路径落在 `TEMPLATES` 里就报错退出：`<路径> is in the built-in templates (<TEMPLATES>), which are only read; copy one to a folder of your own with raser new --from <template> <path>`；它在建文件夹、打开或写文件之前调用，放在各类写入共用的几处：`execute` 对实验运行的文件夹与 `--job-dir` 的作业文件夹（`--dry-run` 也查）；`workflow` 的每把锁（配置锁、`views_lock` 的视图锁、运行与作业的锁）与 `nodes.lock` 的锁文件，各对最终锁文件路径，并在它的真实路径上建父文件夹、打开（`nodes.lock` 也查节点本身）；查看作业锁的 `_running_jobs` 与 `status` 也查，只打开已在的锁文件，不建文件；`figures.save`、`figures.save_canvas`、readout 的冲激响应图与 network 原理图以及 HEMT 场节点的输运图对输出文件夹或每个输出文件（`raser field --draw`、`device --draw`、`model --draw`、`readout --draw` 的图都经过这里）；`copy_template` 对目标（改名前、改名失败接受已在的目标前各一次）。所以不论 project 来自名字、显式路径、当前文件夹，还是其中某个文件夹或文件是指向模板的软链接，这些写入都不会进模板。模板从 zip 包读取时没有可写的文件夹，不检查。
4. **读取生效项目根目录与拼接路径（`project_root()`、`project_path(*parts)`）**：`project_root()` 读取 `os.environ.get("RASER_PROJECT_PATH")`；设值且非空时返回 `calling_folder() / Path(given).expanduser()`（相对路径按命令所在目录解析），未设置或为空时返回当前工作目录 `Path.cwd()`。`project_path(*parts)` 将相对路径片段 `*parts` 传给 `project_root().joinpath(*parts)` 并返回对应的 `Path`。

### 项目根目录推断与环境变量上下文切换

命令行入口根据输入参数推断项目根目录并临时切换环境变量时，按以下步骤执行：

1. **检查环境变量与空输入（`infer_project_root(input_value)`）**：
   - 若 `os.environ.get("RASER_PROJECT_PATH")` 已设置且非空，直接返回 `project_root()`；
   - 若 `input_value is None`，直接返回 `project_root()`。
2. **区分路径输入与名字（`is_path_input(input_value)`）**：这是全库唯一的“写的是路径还是名字”的判据，环节、实验与组件加载器都调它。`input_value` 不是字符串（如 `Path` 对象）时一律是路径，`Path("world")` 是路径。是字符串时按文本判：令 `text = input_value`，满足以下任一条为路径：
   - `Path(text).is_absolute()` 为真（绝对路径）；
   - `text` 以 `./`、`../` 或 `~` 开头（`~`、`~/x`、`~user/x`，由调用方 `expanduser` 展开），或以 `/` 结尾（`Path` 会把 `./HPK-Si-PiN` 和 `HPK-Si-PiN/` 都化成 `HPK-Si-PiN`，所以看原样写的字符串）；
   - `text` 是 `.` 或 `..`；
   - `text` 以已知文件扩展名结尾（不分大小写，即 `PATH_EXTENSIONS`）：`.json`、`.cir`、`.lib`、`.gdml`、`.xml`、`.mac`、`.msh`、`.tdr`、`.h5`、`.py`、`.txt`。

   其余一律是名字。判据不看“有没有小数点”：`SICAR-1.4-PiN` 的 `.4-PiN` 不是已知扩展名，所以是名字；`SICAR-1.4-PiN.json` 以 `.json` 结尾、`./SICAR-1.4-PiN` 以 `./` 开头，都是路径。中间含 `/` 也不算路径：`decay/Sr90` 是名字，组件在 `components/source/` 下按子路径 `decay/Sr90.json` 找；项目参数 `some/dir` 是名字，按下文在命令所在目录下的 `./some/dir/` 找。要按相对路径给，写成以 `./` 或 `../` 开头，或带已知扩展名。

   判为名字时（例如 `"HPK-Si-PiN"`、`"bmos"`），返回 `named_project(str(input_value))`，即命令所在目录下的 `./<名字>/`：不存在而名字是内置模板时先复制模板；名字不是模板时报错退出，不建文件夹：`<路径>: no such project, and <名字> is no built-in template (<全部模板名>); make one with raser new --from <template> <名字>`（见[实验、扫描点与种子](../lifecycle/experiments.md)）。判为路径时，先对 `Path(input_value)` 调用 `.expanduser()` 展开 `~`，按第 3 步从输入路径提取项目根目录（判断是否为目录时对相对路径按 `calling_folder()` 解析），再对相对结果经 `calling_folder()` 补全并调用 `.resolve()` 化为绝对路径。
3. **从路径输入提取项目根目录（`_project_root_from_path(path)`）**：取路径分段元组 `parts = path.parts`：
   - 若 `"components" in parts`，取首次出现的位置 `index = parts.index("components")`；当 `index > 0`（即 `"components"` 位于首段之后）时，返回第一个 `"components"` 之前的父路径 `Path(*parts[:index])`；
   - 否则检查 `path.is_dir()`：若路径本身是已存在的目录，返回 `path`；其余情况返回其父目录 `path.parent`。
4. **临时切换环境变量上下文（`project_root_context(project_path_value, component_apps=())`）**：
   - 计算目标项目路径字符串：`project_path_value is None` 时取 `project = None`，否则取 `project = str(project_path_value)`；
   - 计算附加组件路径字符串：先由 `resolved_component_path_env` 将原 `RASER_COMPONENT_PATH` 中的相对路径段按 `calling_folder().absolute()` 化为绝对路径记为 `previous`；若 `component_apps` 为空，取 `components = previous`；若 `component_apps` 非空，按顺序生成 `roots = [str(app_component_root(app)) for app in component_apps]`，当 `previous` 非空时将其追加到 `roots` 末尾，再令 `components = os.pathsep.join(roots)`；
   - 嵌套进入 `_environment("RASER_PROJECT_PATH", project)` 与 `_environment("RASER_COMPONENT_PATH", components)`：当传入值 `value is None` 时保持 `os.environ` 原样，直接 `yield`；当 `value is not None` 时保存进入前的 `previous = os.environ.get(name)` 并设 `os.environ[name] = value`，在 `finally` 块中，若 `previous is None` 则调用 `os.environ.pop(name, None)` 移除该变量，否则恢复 `os.environ[name] = previous`。
5. **固定命令所在目录（`fixed_calling_folder()`）**：进入时取 `calling_folder().absolute()`，经 `_environment("RASER_CALL_PATH", ...)` 在上下文内写成这个绝对路径，退出时恢复原值。`./<名字>/` 由它算，上下文内切换当前目录后 `project_of()` 仍指向同一处；上下文内起的子进程继承这个变量，作业脚本也导出它（见[作业](../lifecycle/jobs.md)）。环节命令在切到实验文件夹之前进入它（见[仿真环节（`stages`）](../stages/README.md#环节命令的执行)）。

### 组件搜索优先级与文件定位

定位组件文件与测试类、应用类的包内文件时，按以下步骤执行：

1. **组装并去重搜索根目录（`component_roots(extra_roots=None)`）**：
   - 按从高到低的固定顺序收集四层目录到列表 `roots`：
     1. `project_path("components")`：当前项目的 `components/` 目录；
     2. `_as_path_list(extra_roots)`：`extra_roots` 为 `None` 时取 `[]`，为单个 `str | os.PathLike` 时取 `[Path(extra_roots)]`，为列表时逐项转为 `Path`；测试类与应用类分别在与 `raser` 平级的 `raser_bench`（`src/raser_bench/`）和 `raser_app`（`src/raser_app/`）包里，可通过 `app_component_root(name)`（按各自包的根目录定位，即 `<包根>/<名字>/components`）将测试或应用的组件目录作为 `extra_roots` 传给 `component_roots()`；
     3. `os.environ.get("RASER_COMPONENT_PATH", "")`：按 `os.pathsep`（Linux 与 macOS 上为 `:`，Windows 上为 `;`）切分，过滤掉空字符串片段后逐项按 `calling_folder()` 解析为 `calling_folder() / Path(path).expanduser()`；
     4. `DEFAULT_COMPONENT_ROOT`：包内置的 `PACKAGE_ROOT / "components"`。
   - 遍历 `roots`，以字符串 `key = str(root)` 在集合 `seen` 中去重，保留首次出现的位置，返回 `deduped`（`list[Path]`）。
2. **生成候选路径列表（`component_candidates(*parts, roots=None)`）**：`roots is None` 时取 `search_roots = component_roots()`，显式传入 `roots` 时取 `search_roots = list(roots)`。依次把相对路径片段 `*parts` 拼接到每个根目录后，返回 `[root.joinpath(*parts) for root in search_roots]`。
3. **按候选顺序查找组件（`component_path(*parts, roots=None)`、`optional_component_path(*parts, roots=None)`）**：
   - 遍历 `component_candidates(*parts, roots=roots)`，返回第一个存在的 `Path`。名字按写法逐级核对，大小写也要一致：`HPK-Si-PIN` 找不到 `HPK-Si-PiN.json`，在不区分大小写的文件系统（如 macOS）上也一样，同一条命令在各台机器上结果相同；
   - 若所有候选路径都不存在：`optional_component_path()` 返回 `None`；`component_path()` 抛出 `FileNotFoundError` 并列出检查过的全部路径：

     ```text
     FileNotFoundError: Cannot find RASER component <parts> (looked up as a name; to give a path, begin it with ./):
       - <candidate_1>
       - <candidate_2>
     ```

     其中 `<parts>` 是用 `/` 拼接的传入片段。原因是各级搜索根目录里都没有这个组件文件；核对组件名称与子目录，或把自定义组件放到当前项目的 `components/` 目录或 `RASER_COMPONENT_PATH` 中。
4. **按组件类别解析文件路径（`component_file_path(kind, name_or_path, suffix=".json")`）**：
   - 调用 `is_path_input(name_or_path)` 判断 `name_or_path` 是路径还是名字（判据见上文第 2 步，`SICAR-1.4-PiN` 是名字，`./SICAR-1.4-PiN.json` 是路径）；
   - 若属于路径输入，令 `path = Path(name_or_path).expanduser()` 直接检查文件系统：
     - `path.is_file()` 为真时，返回 `path`；
     - `path.exists()` 为真但不是文件（例如传了目录）时，抛出 `IsADirectoryError: RASER <kind> input must be a file: <path>`，应改为指向具体文件；
     - `path.exists()` 为假时，抛出 `FileNotFoundError: Cannot find RASER <kind> file: <path>`，应核对文件路径。
   - 若 `name_or_path` 是纯组件名，转调并返回 `component_path(kind, str(name_or_path) + suffix)`；未找到时按第 3 步抛出 `component_path()` 的 `FileNotFoundError`。

### 组件文件的读取（`components`）

`src/raser/components/` 只放组件本身：JSON、网表 `.cir`、GDML、宏文件 `.mac`、吸收系数表 `.txt`，以及设计上就是脚本的 `g4setup/*.py`；读取它们的代码在 `src/raser/supports/components.py`，找文件用的 `component_roots`、`component_path` 在相邻的 `supports/paths.py`。组件按“类别 + 名字”寻址，文件是 `<类别>/<名字><后缀>`（`device/HPK-Si-PiN.json`、`g4setup/device_alone.py`），查找顺序见上一节：先当前项目的 `components/<类别>/`，再测试类或应用类自己的 `components/<类别>/`（经 `RASER_COMPONENT_PATH` 前部），再 `RASER_COMPONENT_PATH` 中用户给的目录，最后包内的 `raser/components/<类别>/`。

读一个 JSON 组件用 `from raser.supports.components import load_component`，调 `load_component(kind, selector)`：`kind` 是类别文件夹名（`device`、`source` 等），`selector` 是组件名（如 `"cflm_p1"`、`"decay/Sr90"`）或路径（如 `"./my_source.json"`），返回 `(文件路径, 内容字典)`。`g4setup` 是脚本，不走这里，由 `read_g4setup(selector)` 读，给它 JSON 会报错。

1. **名字还是路径**：`selector` 交给 `is_path_input`（见上节第 2 步），只有这一处判据。名字走 `component_path(kind, f"{selector}{suffix}")`，按上述顺序找；路径先经 `config_path(selector)` 定位，再交给 `component_file_path`：`config_path` 在 `component_directory(root)` 上下文内把相对路径接到实验目录 `root` 下，上下文外原样使用，实验命令在本进程里跑扫描点时和独立作业进程（`--job-dir`，本地或集群）都进入这个上下文，因此 `config.json` 里的显式相对路径相对实验目录，不相对命令所在目录。
2. **读 JSON（`load_component(kind, selector)`）**：后缀为 `.json`，返回 `(路径, 内容)`。内容不是 JSON 对象时抛 `TypeError: Component definition must be a JSON object: <path>`。
3. **读脚本（`load_python_component(kind, selector)`）**：后缀为 `.py`，找到 `<类别>/<名字>.py`（或给定的路径）。文件字节读一次，计算 SHA-256，按（路径，摘要）各执行一次，模块以自己的名字存放，不进 `sys.modules`，所以两个实验里同名的脚本互不顶替；模块上带 `SHA256` 属性。
4. **读 g4setup（`read_g4setup(selector)`）**：返回脚本的 `G4SETUP` 的副本，加 `"file"`（按写法的名字或路径）与 `"sha256"`，不调用脚本里的 `build()`，由 `deposit` 环节运行时取用。按名字找时，先在各搜索根里看 `g4setup/<名字>.json` 与 `g4setup/<名字>.py`：第一个有这个 g4setup 的根里若是 `.json`（单独，或与 `.py` 同根并存），或给定的路径以 `.json` 结尾，抛 `ValueError: <路径>: a g4setup is a script now; write it as <名字>.py with its keys in G4SETUP`；g4setup 只能是脚本。

找不到的名字抛 `FileNotFoundError: Cannot find RASER component <类别>/<名字><后缀> (looked up as a name; to give a path, begin it with ./):`，后面列出检查过的全部路径；找不到的路径抛 `FileNotFoundError: Cannot find RASER <类别> file: <路径>`，路径指向目录时抛 `IsADirectoryError`（见上一节第 4 步）。

GDML 文件也是组件：`gdml_import` 装置里的 `gdml.file` 只写文件名（带 `.gdml`，如 `pcb_readout.gdml`）时，由 `component_path("g4setup", <文件名>)` 的同一套查找在 `components/g4setup/` 下找（项目、测试类或应用类自己的、`RASER_COMPONENT_PATH`、包内），不到别处找；写绝对路径或含 `/` 的路径则按路径用，其中相对路径（如 `geom/pcb.gdml`）与 `config.json` 里其他显式路径一样经 `config_path` 解析：实验运行时相对实验目录，在实验之外相对当前目录。`gdml.file` 的值总是文件，不经 `is_path_input` 的路径与名字判据；见[能量沉积与电离](../core/deposit.md)。

### 模块工作路径与项目内输出边界保护

`paths.py` 与 `output.py` 按以下步骤推导模块工作目录并约束目录创建：

1. **计算模块工作目录名与路径（`module_work_name(current_file_path)`、`module_work_path(current_file_path, *labels)`）**：
   - 将 `current_file_path` 解析为绝对路径 `path = Path(current_file_path).resolve()`；
   - 若文件在 `raser_bench`（`src/raser_bench/`）或 `raser_app`（`src/raser_app/`）包的根目录之下，求相对该 `<包根>` 的路径 `relative`：属于 `<包根>/<名字>/...`（即 `len(relative.parts) >= 2`）时返回 `<名字>`（`relative.parts[0]`，例如 `"signal"`、`"bmos"`），其余情况返回 `path.stem`；
   - 若文件在 `PACKAGE_ROOT`（`raser` 包根目录）之下，求 `relative = path.relative_to(PACKAGE_ROOT)` 并取 `parts = relative.parts`：若 `len(parts) >= 2` 且首段 `parts[0] == "core"`，返回第二段 `parts[1]`（例如 `"field"`、`"current"`）；若 `parts` 非空且首段 `parts[0] == "cli"`，返回 `"cli"`；其余情况返回 `path.stem`；
   - 若文件不在上述三个包的根目录之下，返回文件名词干 `path.stem`；
   - `module_work_path(current_file_path, *labels)` 返回 `project_path(module_work_name(current_file_path), *labels)`。
2. **校验项目内相对路径片段（`_relative_parts(parts)`）**：将各段转为字符串元组 `values = tuple(str(part) for part in parts)`，对每一项令 `path = Path(value)`。若 `path.is_absolute()` 为真或 `".." in path.parts`，抛出 `ValueError: Output label must remain inside the project: <value>`。原因是输出路径必须留在项目目录之内，应改用项目内的相对路径片段。校验全部通过后返回 `values`。
3. **创建目录与兼容模块输出目录（`create_path(path)`、`output(current_file_path, *label)`）**：
   - `create_path(path)` 对 `destination = Path(path)` 执行 `destination.mkdir(parents=True, exist_ok=True)`，按需创建目标目录及所有缺失的父目录，并返回 `destination`（`Path`）；
   - `output(current_file_path, *label)` 先调用 `_relative_parts(label)` 校验所有子目录标签（若含绝对路径或 `".."`，同样抛出 `ValueError: Output label must remain inside the project: <value>`，改为合法的相对子目录标签即可），再按 `path = module_work_path(current_file_path, *_relative_parts(label))` 生成路径，调用 `create_path(path)` 确保目录存在，最后返回解析后的绝对路径字符串 `str(path.resolve())`。

### 缺失依赖报告、进程退出清理与内存采样

`dependency.py`、`process.py` 与 `memory_decorator.py` 的执行流程如下：

1. **构造与捕获缺失依赖异常（`MissingDependency(what, how)`）**：
   - 初始化时保存 `self.what = what`（如 `"devsim is not installed"`）和 `self.how = how`（如 `"Install it with pip install devsim"`），并调用 `super().__init__(f"{what}. {how}")` 设置异常消息；
   - 命令执行期间抛出 `MissingDependency` 时，命令行入口 `main()` 捕获它并向标准错误 `sys.stderr` 输出一行：

     ```text
     raser: <what>. <how>
     ```

     随后以退出码 `1` 结束。遇到这类报错时，按 `<how>` 中的命令安装缺失依赖，或检查是否激活了包含该依赖的环境；
   - 需要 ROOT 的模块写 `from raser.supports.root import ROOT`，之后照常写 `ROOT.TH1F(...)`、`ROOT.TF1(...)`。这一行不启动 PyROOT：第一次读或写 `ROOT` 的属性时才导入它。PyROOT 由这一步导入时设为批处理模式；调用方先前自己导入的 ROOT 保持原有模式，到 `figures.canvas()` 建画布时才设为批处理。随机种子与抽样（`supports/seeding.py`）不用 ROOT；只有执行到用 ROOT 的语句（如 `analysis` 的拟合与出图）的命令才加载 PyROOT，执行不到的（如 `raser --help`、`raser readout --draw`）不加载。没装 PyROOT 时，命令运行到第一处用 ROOT 的语句才报错，此前的环节照常完成。驱动 Geant4 的模块自行 `import cppyy`。命令执行期间若抛出 `ModuleNotFoundError as error` 且 `error.name in ROOT_MODULES`（即属于 `{"ROOT", "cppyy"}`），命令行入口捕获它并改用 `ROOT_MISSING` 向 `sys.stderr` 打印提示后以退出码 `1` 退出；其余 `ModuleNotFoundError` 原样重新抛出。
2. **去重注册与逆序执行清理回调（`at_process_end(callback)`、`close()`）**：
   - `at_process_end(callback)` 检查 `if callback not in _callbacks`；仅当 `callback` 尚未存在于模块列表 `_callbacks` 中时将其追加到末尾，同一个回调多次注册只保留首次加入的那一条；
   - `close()` 在命令行入口 `main()` 的 `finally` 块中调用，命令成功或出错退出时都会触发。函数循环用 `_callbacks.pop()` 弹出最后注册的回调再执行它，列表弹空（`IndexError`）时返回，回调按后进先出（LIFO）顺序弹出，每个至多运行一次：弹出先于执行，所以回调里再调 `close()`、或几个线程同时调 `close()`，都不会让一个回调运行两次，其中一次 `close()` 可以在另一次弹出的回调还在运行时就返回；若某个回调抛出异常，清理立即停止并把异常向外抛出，该回调不再运行，尚未弹出的回调留在 `_callbacks` 列表里。
3. **函数调用前后的进程内存采样（`memory_decorator(func)`）**：
   - 通过 `functools.wraps(func)` 包装 `func`。每次调用 `wrapper(*args, **kwargs)` 时，先取 `process = psutil.Process()` 并读取 `mem_info_before = process.memory_info()`；
   - 将调用前的常驻集大小与虚拟内存大小由字节（$\text{B}$）换算为兆字节（$\text{MB}$）：

     $$\text{rss} = \frac{\text{mem\_info.rss}}{1024^2}, \qquad \text{vms} = \frac{\text{mem\_info.vms}}{1024^2} \tag{1}$$

     其中：
     - $\text{mem\_info.rss}$：进程常驻集大小，$\text{B}$；
     - $\text{mem\_info.vms}$：进程虚拟内存大小，$\text{B}$；
     - $\text{rss}$、$\text{vms}$：换算后的常驻集大小与虚拟内存大小，$\text{MB}$。
   - 调用 `func` 前向标准输出打印第一行：`Memory usage before calling <func.__name__>: RSS = <rss_before:.2f> MB, VMS = <vms_before:.2f> MB`；
   - 执行 `result = func(*args, **kwargs)`。若被装饰函数在执行中抛出异常，终端只保留调用前的第一行输出，随后原异常照常向外传播；
   - 函数正常返回后再次读取 `mem_info_after = process.memory_info()`，按式 (1) 计算 `rss_after` 与 `vms_after`（$\text{MB}$），向标准输出打印后两行并返回 `result`：

     ```text
     Memory usage before calling <func.__name__>: RSS = <rss_before:.2f> MB, VMS = <vms_before:.2f> MB
     Memory usage after calling <func.__name__>: RSS = <rss_after:.2f> MB, VMS = <vms_after:.2f> MB
     Memory increase: RSS = <rss_after - rss_before:.2f> MB, VMS = <vms_after - vms_before:.2f> MB
     ```

## 软件实现

### 源文件分工

- `src/raser/supports/paths.py`：定义 `PACKAGE_ROOT`、`REPO_ROOT`、`DEFAULT_COMPONENT_ROOT`；实现源码树判定（`source_tree`）、项目根目录解析（`project_root`、`project_path`、`infer_project_root`、判断写的是路径还是名字的 `is_path_input`，按名字找 project 的 `project_of`、`named_project`）、内置模板（`TEMPLATES`、`template_names`、`copy_template`）、命令所在目录（`calling_folder`）、环境变量上下文管理器（`resolved_component_path_env`、`project_root_context`、`fixed_calling_folder`、`_environment`）、组件与测试、应用包内文件路径定位（`component_roots`、`app_component_root`、`app_file_path`、`component_candidates`、`component_path`、`optional_component_path`、`component_file_path`）以及模块工作目录推导（`module_work_name`、`module_work_path`）。
- `src/raser/supports/components.py`：组件文件的读取（`component_directory`、`config_path`、`load_component`、`load_python_component`、`read_g4setup`），找文件用 `paths.py` 的 `component_path` 与 `is_path_input`。
- `src/raser/supports/output.py`：实现项目内相对路径片段校验（`_relative_parts`）、兼容旧调用的模块输出目录创建（`output`）以及按需目录创建（`create_path`）。
- `src/raser/supports/dependency.py`：定义缺失依赖异常 `MissingDependency`，以及 PyROOT 模块名集合 `ROOT_MODULES` 和预构造异常实例 `ROOT_MISSING`。
- `src/raser/supports/process.py` 维护模块级清理回调列表 `_callbacks`，提供去重注册函数 `at_process_end` 和后进先出清理函数 `close`。`positive_env_int` 读取正整数并按调用方上限截断。`available_cpus` 综合进程 CPU 亲和性、`os.cpu_count()`（缺省回退至调用方给定值）及批作业核数提示（`PYTHON_CPU_COUNT`、`SLURM_CPUS_PER_TASK`、`PBS_NP`、`NSLOTS` 与 `_CONDOR_JOB_AD` 指向的不超过 64 KiB 常规文件中的数值字面量 `CpusProvisioned`/`RequestCpus`，超限文件忽略）给出当前进程可用核数，供本地作业池与 DEVSIM 装配线程共用。
  - `stages/emission.py` 调用 `worker_budget`，结合 `available_cpus` 和 `available_memory_bytes` 的结果确定同时生成的出射块数。
  - `lifecycle/jobs.py` 和 `stages/emission.py` 调用 `worker_env` 准备子进程环境。子进程加载 `process` 时按标记调用 `lower_worker_priority`。
- `src/raser/supports/memory_decorator.py`：提供函数装饰器 `memory_decorator`，通过 `psutil.Process().memory_info()` 在函数执行前后采样并打印进程的 `RSS` 与 `VMS`。
- `src/raser/supports/steps.py` 的 `ceil_step` 将正有限数向上取到最近的十进制工程档位，供[读出](../core/readout.md)和[数字化](../core/digitizer.md)使用。`round_away_sigfigs` 将[自动触发电平](../core/trigger.md)向远离基线的方向取到指定位数的有效数字。
- `src/raser/supports/seeding.py`：作业随机数的统一播种、事例与子过程种子派生及命名随机流，供 `core/deposit`、`core/current` 与 `lifecycle` 共用；名字与用途见[播种](seeding.md)。

### 核心数据结构

| 数据结构或状态 | 字段或元素 | 类型 | 单位 | 含义 |
| --- | --- | --- | --- | --- |
| `MissingDependency`（`dependency.py`） | `what` | `str` | 无 | 缺少的外部程序或 Python 包描述（如 `"devsim is not installed"`） |
| `MissingDependency`（`dependency.py`） | `how` | `str` | 无 | 补装该依赖的命令提示（如 `"Install it with pip install devsim"`） |
| `MissingDependency`（`dependency.py`） | `args` | `tuple[str]` | 无 | 传给 `Exception` 基类的消息元组，首项为 `f"{what}. {how}"` |
| `_callbacks`（`process.py`） | 列表元素 `callback` | `Callable[[], None]` | 无 | 按注册先后排列、按相等性去重的无参进程退出清理回调 |
| `memory_decorator` 采样量（`memory_decorator.py`） | `mem_info_before.rss`, `mem_info_after.rss` | `int` | $\text{B}$ | 函数调用前后的进程常驻集字节数 |
| `memory_decorator` 采样量（`memory_decorator.py`） | `mem_info_before.vms`, `mem_info_after.vms` | `int` | $\text{B}$ | 函数调用前后的进程虚拟内存字节数 |
| `memory_decorator` 采样量（`memory_decorator.py`） | `rss_before`, `rss_after` | `float` | $\text{MB}$ | 按 $1024^2\ \text{B/MB}$ 换算后的调用前后常驻集大小 |
| `memory_decorator` 采样量（`memory_decorator.py`） | `vms_before`, `vms_after` | `float` | $\text{MB}$ | 按 $1024^2\ \text{B/MB}$ 换算后的调用前后虚拟内存大小 |

## 接口

### 环境变量

使用者不需要设置任何环境变量（可选的跨目录出射块缓存变量 `RASER_EMISSION_CACHE` 见 [`stages/deposit`](../stages/deposit.md)）。下表两个变量由命令行入口经 `project_root_context()` 设置、作业脚本导出，在程序内部传递 project 和组件路径；`RASER_CALL_PATH` 由 `fixed_calling_folder()` 写入、作业脚本导出，在程序内部传递命令所在目录；表外的包路径常量、四级组件搜索顺序、`ROOT_MODULES` 与内存换算因子等参数都写死在代码里。

| 选项或键 | 默认值 | 单位 | 含义 |
| --- | --- | --- | --- |
| `RASER_PROJECT_PATH` | 未设置（`project_root()` 回退到 `Path.cwd()`） | 无 | 当前项目根目录路径，由 `project_root()` 和 `infer_project_root()` 读取；相对路径按命令所在目录解析；设置且非空时 `infer_project_root()` 直接采用它；`project_root_context()` 在上下文内临时覆盖并在退出时恢复该变量 |
| `RASER_COMPONENT_PATH` | `""` | 无 | 附加组件搜索根目录列表，由 `component_roots()` 读取；多个目录用 `os.pathsep`（Linux 与 macOS 上为 `:`，Windows 上为 `;`）分隔，空片段忽略，相对路径按命令所在目录解析；`project_root_context()` 会先将原有相对目录化为绝对路径，传入测试或应用列表时再把对应的 `<包根>/<名字>/components` 目录前置到该变量中，退出时恢复原值 |

### 读写与检查的文件及目录

`supports` 为各环节与命令检查或创建以下路径：

- **`<REPO_ROOT>/pyproject.toml`**：由 `source_tree()` 通过 `.is_file()` 只读检查是否存在，配合 `PACKAGE_ROOT.parent.name == "src"` 判定当前是否运行于源码树中（TOML 文本文件）。
- **内置模板 `<TEMPLATES>/<模板名>/**`**：由 `template_names()` 列出、`copy_template()` 只读读取（`importlib.resources`），复制到命令所在目录下的 `./<模板名>/` 或 `raser new` 给的路径。
- **组件候选文件 `<component_root>/<kind>/<name><suffix>`**：由 `component_path()`、`optional_component_path()` 与 `component_file_path()` 按 `<project_root>/components/`、`extra_roots`、`RASER_COMPONENT_PATH`、`<PACKAGE_ROOT>/components/` 的顺序检查 `.exists()` 或 `.is_file()` 并返回 `Path`（`suffix` 默认为 `".json"`），文件内容与字段单位由调用方环节或组件模块解析。
- **项目内输出目录 `<project_root>/<module_work_name>/<label...>`**：由 `module_work_path()` 构造路径，`create_path()` 与 `output()` 调用 `mkdir(parents=True, exist_ok=True)` 创建目录。
