# Common Infrastructure (`supports`)

`src/raser/supports/` sits at the bottom layer of the RASER software hierarchy (see [Architecture Overview](../architecture.md) for layer boundaries) and imports only the Python standard library and `psutil`; plotting (`figures`) additionally imports matplotlib, and random seeding (`seeding`) additionally imports NumPy and SciPy; ROOT is taken through `root` and imported when it is first used. It handles command target arguments, runtime environment variables, exit cleanup requests, and exception interception passed from [Command-Line Interface (`raser`)](../cli.md); performs project path resolution and copying of the built-in templates (`paths`), in-project output boundary checks and directory creation (`output`), missing-dependency reporting (`dependency`), process-exit cleanup callbacks (`process`), function memory-usage sampling (`memory_decorator`), job random seeding and seed derivation ([`seeding`](seeding.md)), and shared figure styling and saving across stages ([`figures`](figures.md)); and supplies resolved `Path` objects, directory operations, dependency exceptions, and memory diagnostics to upper layers such as [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md), [Simulation Chain and Stage Entry Points (`stages`)](../stages/README.md), and [Device Model (`core/device`)](../core/device.md), as well as `components`, the benchmark package `raser_bench`, and the application package `raser_app`.

## Behavior

### Project, Template, and Component Path Resolution (`paths`)

Whether RASER is run from a source tree or as an installed package, CLI startup, experiment initialization, and component loading across stages all use `raser.supports.paths` to resolve the active project root, the built-in templates, and packaged files of benchmark and application classes, and to locate component files across a four-level priority order. When running the following command:

```bash
raser signal HPK-Si-PiN -s 2 --seed 1
```

Before entering the subcommand, the CLI entry point calls `infer_project_root("HPK-Si-PiN")` (resolving to `./HPK-Si-PiN/` in the folder the command is given in, first copied from the built-in template `HPK-Si-PiN` when it is not there yet) and sets the path context via `project_root_context()`, so each layer resolves the following paths:

```text
calling_folder()      -> ./
project_root()        -> ./HPK-Si-PiN/
component_file_path() -> src/raser/components/device/HPK-Si-PiN.json
                         src/raser/components/source/    source decay/Sr90
                         src/raser/components/g4setup/   Geant4 setup device_alone
                         src/raser/components/afe/       SantaCruz, Gali52, Termination50
```

Components are grouped into folders by kind: `device/` holds devices, `source/` holds radioactive sources and beams, `g4setup/` holds Geant4 setups, `g4macro/` holds Geant4 visualization macros, `laser/` holds lasers and absorption tables, `afe/` holds front-end amplifiers, termination circuits, and cables, `digitizer/` holds sampling and quantization settings, and `trigger/` holds trigger conditions.

### In-Project Output Path Protection (`output`)

When stages and core modules construct output directories under the active project, they validate relative path segments through `raser.supports.output`. If a path segment is an absolute path or contains `".."`, the operation aborts with `ValueError` before touching disk:

```text
output(__file__, "nodes", "<node_id>") -> <device_project>/<module_work_dir>/nodes/<node_id>/
output(__file__, "../out")             -> ValueError: Output label must remain inside the project: ../out
```

### Missing Dependency Catching and Reporting (`dependency`)

When an external program or Python package required by a subcommand is not installed in the current environment, modules construct and raise `raser.supports.dependency.MissingDependency` (or the CLI entry point intercepts a `ModuleNotFoundError` whose module name is in `ROOT_MODULES` and substitutes `ROOT_MISSING`). Upon catching the exception, the CLI prints a single-line reason and installation command to standard error and exits with status code `1`:

```text
raser: ROOT's Python bindings are not available in this Python. Install them with conda install -c conda-forge root_base
```

### Worker resources and process-exit callbacks (`process`)

`worker_budget` divides the CPU count from `available_cpus` by the inherited concurrency in `RASER_LOCAL_WORKERS`, rounding down. The task count, an optional caller limit and the memory budget also cap concurrency. Zero tasks use no workers. Any positive count gets at least one. Without a batch allocation or a `PYTHON_CPU_COUNT` limit, one job can use all available CPUs.

When the caller estimates bytes per worker, outer jobs share 80% of available memory equally. `available_memory_bytes` takes the smallest available bound from Slurm (`SLURM_MEM_PER_NODE` or `SLURM_MEM_PER_CPU` times allocated CPUs, in MiB), Linux cgroup v1/v2 limits minus usage, and `MemAvailable` in `/proc/meminfo`. On macOS it estimates 75% of physical memory. If no bound is available it returns `None`, leaving only the CPU, task and caller limits.

`worker_env` raises `ValueError` if `workers` is less than 1. It copies the environment and multiplies concurrency across levels. For multiple workers it sets `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMEXPR_NUM_THREADS` and `VECLIB_MAXIMUM_THREADS` to 1 in the children.

On its first import of `process`, a worker with the internal marker `RASER_WORKER_NICE=10` calls `lower_worker_priority` to attempt `os.nice(10)` once, then changes the marker to `applied`. Execution continues if the system does not support or permit the adjustment. Descendants inherit the priority and the `applied` marker. Even if an intermediate process never calls `worker_env`, subsequent calls preserve the marker so descendants do not lower their priority again. The module clears invalid markers on import.

Modules that need to release external resources or finalize runtime state before process exit register zero-argument cleanup functions via `raser.supports.process.at_process_end()` during execution. The command calls `process.close()` in the `finally` block of `main()`, popping and executing registered callbacks in last-in, first-out (LIFO) order so that each callback runs only once:

```python
from raser.supports import process

process.at_process_end(cleanup_first)
process.at_process_end(cleanup_second)
process.close()  # Executes cleanup_second() first, then cleanup_first()
```

### Function Memory Usage Diagnostics (`memory_decorator`)

Before and after each call to a function decorated with `@memory_decorator`, the decorator reads the current process's resident set size (`rss`) and virtual memory size (`vms`) via `psutil`, converts them to $\text{MB}$, and prints before, after, and delta memory lines to standard output. `loop_solver` in `loop_section.py` of [Field Solving and Loading (`core/field`)](../core/field.md) uses this decorator (see [Field Solving Stage (`stages/field`)](../stages/field.md) for stage dispatch), producing terminal output such as:

```text
Memory usage before calling loop_solver: RSS = 357.12 MB, VMS = 402563.59 MB
...
Memory usage after calling loop_solver: RSS = 358.62 MB, VMS = 402563.59 MB
Memory increase: RSS = 1.50 MB, VMS = 0.00 MB
```

## Rules

### Built-in Constants

The table below lists all module-level constants and fixed conversion factors in `paths.py`, `dependency.py`, and `memory_decorator.py`:

| Constant Name | Value | Unit | Definition Location and Meaning |
| --- | --- | --- | --- |
| `PACKAGE_ROOT` | `Path(__file__).resolve().parents[1]` | None | `paths.py`: root directory of the `raser` package; `<REPO_ROOT>/src/raser` in a source tree, or the installed `raser` directory in package-install mode |
| `REPO_ROOT` | Return value of `source_tree()` (`Path` or `None`) | None | `paths.py`: repository root directory when running from a source checkout or `pip install -e`; `None` for a regular package installation |
| `DEFAULT_COMPONENT_ROOT` | `PACKAGE_ROOT / "components"` | None | `paths.py`: root directory of the built-in component library; `src/raser/components` in a source tree |
| `TEMPLATES` | `importlib.resources.files("raser") / "templates"` | None | `paths.py`: root of the built-in templates, read only; `src/raser/templates` in a source tree, `raser/templates` in the install directory in package-install mode |
| `ROOT_MODULES` | `{"ROOT", "cppyy"}` | None | `dependency.py`: set of top-level module names corresponding to ROOT's Python bindings |
| `ROOT_MISSING` | `MissingDependency("ROOT's Python bindings are not available in this Python", "Install them with conda install -c conda-forge root_base")` | None | `dependency.py`: preconstructed exception instance printed uniformly by the CLI entry point when PyROOT is missing |
| `1024**2` | `1048576` | $\text{B/MB}$ | `memory_decorator.py`: divisor converting `psutil` memory byte counts ($\text{B}$) to megabytes ($\text{MB}$) |

### Source Tree Detection and Project Root Resolution

`paths.py` determines the source tree, the folder the command is given in, and the project root in the following order:

1. **Source tree detection (`source_tree(package_root=PACKAGE_ROOT)`)**: Takes the directory two levels up, `tree = package_root.parents[1]`. If both `package_root.parent.name == "src"` and `(tree / "pyproject.toml").is_file()` are true, returns that repository root `tree` (`Path`); otherwise returns `None`. `source_tree()` is called at module import time to initialize `REPO_ROOT`.
2. **The folder the command is given in (`calling_folder()`)**: the environment variable `RASER_CALL_PATH`, or `Path.cwd()` when it is unset. Projects given by a bare name and the output of drawing commands all fall under it, in a source tree and in package-install mode alike.
3. **Finding a project by its name (`project_of(name)`, `named_project(name)`)**: `project_of(name)` returns `calling_folder() / name`, looks nowhere else and makes nothing. `named_project(name)`, when `project_of(name)` is not a directory and `name` is the name of a built-in template (`template_names()`, the folder names under `TEMPLATES`), first calls `copy_template(name, project_of(name))`, which copies every file of the template there at its relative path, prints one line `<path>: a new project, from the built-in template <name>: <the relative paths of the files, comma-separated>`, and then returns that path; when the directory is there it copies nothing and overwrites none of its files. A name that is neither a directory nor a template exits with an error listing all built-in templates (worded as under `infer_project_root` below); `named_project(name, device=True)`, for the commands that take any device of the component library (`raser field`, `field --draw`, `device --draw`, `readout --draw network`), returns `project_of(name)` instead, made by whoever writes there. Every command that takes a name calls it before it reads any experiment setting or looks up any device; experiment commands and applications first check whether the current folder is their experiment (the first word of the `workflow` of its `config.json` is this command and, with a device, its `device` is this name), and then use the current folder without calling it; `raser field <device>` run in the `field` folder of that device uses the folder above; with `RASER_PROJECT_PATH` set, that is used (see `infer_project_root` below and [Command-Line Interface (`raser`)](../cli.md)). A stage command given a bare name uses only the project it returns. The templates are read only through `importlib.resources`. `copy_template` first resolves the target to its real path and makes the missing folders above it there, not along a `..` as written, then writes every file into a temporary folder made with `mkdir` in the same parent folder (its mode set by the umask, as a folder made directly with `mkdir`) and, once all are written, renames it to the target with `os.rename`, publishing the copy at once; when it fails midway it removes the temporary folder, so no target with part of the files is left, and the next run copies the whole template again. When the target is there at the rename (another first run, started at the same time, published it first), this copy is removed and, once the target that is there passes `refuse_in_templates` (below) on its real path, `None` returned, and `named_project` uses the target that is there without printing the line; When the resolved target is a folder already (an empty one too), `copy_template` copies nothing and returns `None`; a file or a dangling link there is `FileExistsError`; it never replaces what is there. `raser new --from` goes through the same `copy_template` and still exits with an error when the target is there: anything at the path as written or at its real path (a file, a folder, a dangling link) counts as there. `refuse_in_templates(path)` returns the real path of the path (following every link), where the caller then makes folders and opens files; a part of the path that is there and no folder, with more parts after it (as `config.json/..`), is `NotADirectoryError`, not dropped by a `..` as it resolves; it exits with an error when the real path lies in `TEMPLATES`: `<path> is in the built-in templates (<TEMPLATES>), which are only read; copy one to a folder of your own with raser new --from <template> <path>`; It is called before a folder is made or a file opened or written, at the few places the writes share: `execute` on the folder of an experiment run and on the job folder of `--job-dir` (also with `--dry-run`); every lock of `workflow` (of a config, the views of `views_lock`, a run, a job) and the lock file of `nodes.lock`, each on the final path of the lock file, whose folders are made and which is opened at its real path (`nodes.lock` also on the node itself); `_running_jobs` and `status`, which look at job locks, check them too and open only a lock file that is there, making none; `figures.save`, `figures.save_canvas`, the impulse-response and network-schematic figures of readout and the transport figures of a HEMT field node, on the output folder or each output file (the figures of `raser field --draw`, `device --draw`, `model --draw` and `readout --draw` all pass there); `copy_template` on the target (before the rename, and before it takes a target that is there when the rename fails). So whether the project came from a name, an explicit path or the current folder, or a folder or file in it is a link to a template, none of these writes goes into the templates. Templates read from a zip file have no folder to write into and are not checked.
4. **Active project root and path joining (`project_root()`, `project_path(*parts)`)**: `project_root()` reads `os.environ.get("RASER_PROJECT_PATH")`; when set and non-empty, returns `calling_folder() / Path(given).expanduser()` (taking relative paths in the folder the command is given in), and falls back to `Path.cwd()` when unset or empty. `project_path(*parts)` passes relative path segments `*parts` to `project_root().joinpath(*parts)` and returns the resulting `Path`.

### Project Root Inference and Environment Variable Context Switching

When the CLI entry point infers the project root from an input argument and temporarily switches environment variables, it executes the following steps:

1. **Checking the environment variable and empty input (`infer_project_root(input_value)`)**:
   - If `os.environ.get("RASER_PROJECT_PATH")` is set and non-empty, returns `project_root()` directly;
   - If `input_value is None`, returns `project_root()` directly.
2. **Distinguishing paths from names (`is_path_input(input_value)`)**: This is the one criterion in the whole library for "is what is written a path or a name"; the stages, the experiments and the component loader all call it. An `input_value` that is not a string (such as a `Path` object) is always a path: `Path("world")` is a path. A string is judged by its text: with `text = input_value`, it is a path if any of the following holds:
   - `Path(text).is_absolute()` is true (absolute path);
   - `text` begins with `./`, `../` or `~` (`~`, `~/x`, `~user/x`, expanded by the caller with `expanduser`), or ends with `/` (`Path` turns both `./HPK-Si-PiN` and `HPK-Si-PiN/` into `HPK-Si-PiN`, so the string as written is looked at);
   - `text` is `.` or `..`;
   - `text` ends with a known file extension (case-insensitive; `PATH_EXTENSIONS`): `.json`, `.cir`, `.lib`, `.gdml`, `.xml`, `.mac`, `.msh`, `.tdr`, `.h5`, `.py`, `.txt`.

   Everything else is a name. A dot in the text does not make a path: the `.4-PiN` of `SICAR-1.4-PiN` is not a known extension, so it is a name; `SICAR-1.4-PiN.json` ends with `.json` and `./SICAR-1.4-PiN` begins with `./`, so both are paths. A `/` inside does not make a path either: `decay/Sr90` is a name, and the component is found under `components/source/` at the subpath `decay/Sr90.json`; the project argument `some/dir` is a name, looked up below at `./some/dir/` in the folder the command is given in. To give a relative path, begin it with `./` or `../`, or give it a known extension.

   For a name (such as `"HPK-Si-PiN"` or `"bmos"`), returns `named_project(str(input_value))`, that is `./<name>/` in the folder the command is given in: when it is not there and the name is a built-in template, the template is copied first; a name that is not a template exits with an error and makes no folder: `<path>: no such project, and <name> is no built-in template (<all template names>); make one with raser new --from <template> <name>` (see [Experiments, Scan Points, and Seeds](../lifecycle/experiments.md)). For a path, `Path(input_value).expanduser()` expands `~`, step 3 extracts the project root from the input path (checking `calling_folder()` for directory detection on relative paths), and any relative result is anchored at `calling_folder()` before `.resolve()` makes it absolute.
3. **Extracting the project root from a path input (`_project_root_from_path(path)`)**: Takes the path segment tuple `parts = path.parts`:
   - If `"components" in parts`, takes its first occurrence `index = parts.index("components")`; when `index > 0` (i.e., `"components"` appears after the first segment), returns the parent path preceding the first `"components"`, `Path(*parts[:index])`;
   - Otherwise checks `path.is_dir()`: if the path itself is an existing directory, returns `path`; in all other cases, returns its parent directory `path.parent`.
4. **Temporarily switching environment-variable context (`project_root_context(project_path_value, component_apps=())`)**:
   - Computes the target project path string: `project = None` when `project_path_value is None`, otherwise `project = str(project_path_value)`;
   - Computes the additional component path string: first resolves relative entries in any existing `RASER_COMPONENT_PATH` against `calling_folder().absolute()` via `resolved_component_path_env` into `previous`; sets `components = previous` when `component_apps` is empty; when `component_apps` is non-empty, builds `roots = [str(app_component_root(app)) for app in component_apps]` in order, appends `previous` to the end of `roots` if non-empty, and sets `components = os.pathsep.join(roots)`;
   - Enters nested `_environment("RASER_PROJECT_PATH", project)` and `_environment("RASER_COMPONENT_PATH", components)`: when the passed `value is None`, leaves `os.environ` unchanged and yields directly; when `value is not None`, saves `previous = os.environ.get(name)`, sets `os.environ[name] = value`, and in the `finally` block either calls `os.environ.pop(name, None)` if `previous is None` or restores `os.environ[name] = previous`.
5. **Fixing the folder the command is given in (`fixed_calling_folder()`)**: on entry takes `calling_folder().absolute()` and, through `_environment("RASER_CALL_PATH", ...)`, sets that absolute path inside the context, restoring the original value on exit. `./<name>/` is taken from it: after the current folder changes inside the context, `project_of()` still points to the same place; processes started inside inherit the variable, and job scripts export it too (see [Jobs](../lifecycle/jobs.md)). A stage command enters it before changing into the experiment folder (see [Simulation Stages (`stages`)](../stages/README.md#execution-of-stage-commands)).

### Component Search Priority and File Lookup

Component files and packaged files of benchmark and application classes are located in the following steps:

1. **Assembling and deduplicating search root directories (`component_roots(extra_roots=None)`)**:
   - Collects four tiers of directories into list `roots` in fixed order from highest to lowest priority:
     1. `project_path("components")`: the `components/` directory of the active project;
     2. `_as_path_list(extra_roots)`: `[]` when `extra_roots` is `None`, `[Path(extra_roots)]` for a single `str | os.PathLike`, or item-by-item `Path` conversion for a list; benchmark and application classes live in the sibling packages `raser_bench` (`src/raser_bench/`) and `raser_app` (`src/raser_app/`) alongside `raser`, and `app_component_root(name)` (resolved from each package's own root, i.e., `<package_root>/<name>/components`) can be passed in `extra_roots` to `component_roots()`;
     3. `os.environ.get("RASER_COMPONENT_PATH", "")`: split by `os.pathsep` (`:` on Linux and macOS, `;` on Windows), dropping empty string segments and resolving each remaining entry as `calling_folder() / Path(path).expanduser()`;
     4. `DEFAULT_COMPONENT_ROOT`: the package's built-in `PACKAGE_ROOT / "components"`.
   - Iterates over `roots`, deduplicating by string `key = str(root)` in set `seen` while preserving first appearance, and returns `deduped` (`list[Path]`).
2. **Generating candidate paths (`component_candidates(*parts, roots=None)`)**: Uses `search_roots = component_roots()` when `roots is None`, or `search_roots = list(roots)` when `roots` is explicitly provided. Appends relative path segments `*parts` to each root and returns `[root.joinpath(*parts) for root in search_roots]`.
3. **Searching candidates in order (`component_path(*parts, roots=None)`, `optional_component_path(*parts, roots=None)`)**:
   - Iterates over `component_candidates(*parts, roots=roots)` and returns the first `Path` that is there. The name is compared level by level as it is written, capitals included: `HPK-Si-PIN` does not find `HPK-Si-PiN.json`, on a file system that does not tell capitals apart (as of macOS) either, so one command gives the same result on every machine;
   - If none of the candidates exist: `optional_component_path()` returns `None`; `component_path()` raises `FileNotFoundError` listing all inspected paths:

     ```text
     FileNotFoundError: Cannot find RASER component <parts> (looked up as a name; to give a path, begin it with ./):
       - <candidate_1>
       - <candidate_2>
     ```

     where `<parts>` is the passed segments joined with `/`. This happens because no search root contains the component file; verify the component name and subdirectory, or place a custom component in the active project's `components/` directory or `RASER_COMPONENT_PATH`.
4. **Resolving a file path by component kind (`component_file_path(kind, name_or_path, suffix=".json")`)**:
   - Calls `is_path_input(name_or_path)` to check whether `name_or_path` is a path or a name (criterion in step 2 above: `SICAR-1.4-PiN` is a name, `./SICAR-1.4-PiN.json` is a path);
   - If it is a path input, sets `path = Path(name_or_path).expanduser()` and checks the filesystem directly:
     - Returns `path` when `path.is_file()` is true;
     - Raises `IsADirectoryError: RASER <kind> input must be a file: <path>` when `path.exists()` is true but it is not a file (for example, a directory was passed), so the caller should point to a specific file instead;
     - Raises `FileNotFoundError: Cannot find RASER <kind> file: <path>` when `path.exists()` is false, indicating the file path should be checked.
   - If `name_or_path` is a plain component name, delegates to and returns `component_path(kind, str(name_or_path) + suffix)`; if not found, raises `component_path()`'s `FileNotFoundError` as in step 3.

### Reading Component Files (`components`)

`src/raser/components/` holds only the components themselves: JSON, `.cir` netlists, GDML, `.mac` macros, `.txt` absorption tables, and the `g4setup/*.py` files, which are scripts by design. The code that reads them is in `src/raser/supports/components.py`; `component_roots` and `component_path`, which find the files, are next to it in `supports/paths.py`. A component is addressed by kind and name, and its file is `<kind>/<name><suffix>` (`device/HPK-Si-PiN.json`, `g4setup/device_alone.py`). The search order is the one of the previous section: the current project's `components/<kind>/` first, then the benchmark's or application's own `components/<kind>/` (placed by the command at the front of `RASER_COMPONENT_PATH`), then the directories the user gave in `RASER_COMPONENT_PATH`, and last the packaged `raser/components/<kind>/`.

A JSON component is read with `from raser.supports.components import load_component` and `load_component(kind, selector)`: `kind` is the name of the kind folder (`device`, `source` and so on), `selector` a component name (such as `"cflm_p1"` or `"decay/Sr90"`) or a path (such as `"./my_source.json"`); it returns `(path of the file, dictionary of its content)`. A `g4setup` is a script and is not read here: `read_g4setup(selector)` reads it and refuses a JSON file.

1. **Name or path**: `selector` goes to `is_path_input` (step 2 of the previous section), the only criterion. A name goes to `component_path(kind, f"{selector}{suffix}")` and is searched in the order above; a path is first placed by `config_path(selector)` and then handed to `component_file_path`: inside a `component_directory(root)` context `config_path` anchors a relative path at the experiment folder `root`, outside it the path is used as written, an experiment command running its points in its own process and a job process on its own (`--job-dir`, local or on a cluster) both enter that context, so an explicit relative path in `config.json` is relative to the experiment folder, not to the folder the command is given in.
2. **Reading JSON (`load_component(kind, selector)`)**: the suffix is `.json`; returns `(path, content)`. A content that is not a JSON object raises `TypeError: Component definition must be a JSON object: <path>`.
3. **Reading a script (`load_python_component(kind, selector)`)**: the suffix is `.py`; finds `<kind>/<name>.py` (or the path given). The bytes of the file are read once and their SHA-256 is computed; the script runs once per (path, digest), and its module is kept under a name of its own, not in `sys.modules`, so scripts of the same name in two experiments do not take each other's place; the module carries the attribute `SHA256`.
4. **Reading a g4setup (`read_g4setup(selector)`)**: returns a copy of the `G4SETUP` of the script, with `"file"` (the name or path as written) and `"sha256"` added; the `build()` of the script is not called here, the `deposit` stage takes it when it runs. For a name, each search root is looked at for `g4setup/<name>.json` and `g4setup/<name>.py`: when the first root that has the g4setup holds a `.json` (alone, or beside the `.py` in the same root), or the path given ends with `.json`, it raises `ValueError: <path>: a g4setup is a script now; write it as <name>.py with its keys in G4SETUP`; a g4setup can only be a script.

A name that is not found raises `FileNotFoundError: Cannot find RASER component <kind>/<name><suffix> (looked up as a name; to give a path, begin it with ./):` followed by every path searched; a path that is not found raises `FileNotFoundError: Cannot find RASER <kind> file: <path>`, and a path that points at a directory raises `IsADirectoryError` (step 4 of the previous section).

GDML files are components too: when `gdml.file` of a `gdml_import` apparatus is only a file name (with `.gdml`, such as `pcb_readout.gdml`), the same search as `component_path("g4setup", <file name>)` finds it under `components/g4setup/` (the project, the benchmark's or application's own, `RASER_COMPONENT_PATH`, the package) and nowhere else; an absolute path or a path containing `/` is used as a path, and a relative one (such as `geom/pcb.gdml`) is taken by `config_path` like the other explicit paths of `config.json`: in the experiment folder while the experiment runs, in the current folder outside an experiment. The value of `gdml.file` is always a file, so it does not go through the path-or-name criterion of `is_path_input`; see [Energy Deposition and Ionization](../core/deposit.md).

### Module Work Paths and In-Project Output Boundary Protection

`paths.py` and `output.py` derive module work directories and enforce directory-creation boundaries in the following steps:

1. **Computing module work directory name and path (`module_work_name(current_file_path)`, `module_work_path(current_file_path, *labels)`)**:
   - Resolves `current_file_path` to an absolute path `path = Path(current_file_path).resolve()`;
   - If the file lies under the root directory of the `raser_bench` (`src/raser_bench/`) or `raser_app` (`src/raser_app/`) package, computes `relative` relative to that `<package_root>`: if it is under `<package_root>/<name>/...` (i.e., `len(relative.parts) >= 2`), returns `<name>` (`relative.parts[0]`, such as `"signal"` or `"bmos"`), otherwise returns `path.stem`;
   - If the file lies under `PACKAGE_ROOT` (the `raser` package root), computes `relative = path.relative_to(PACKAGE_ROOT)` and takes `parts = relative.parts`: if `len(parts) >= 2` and `parts[0] == "core"`, returns the second segment `parts[1]` (such as `"field"` or `"current"`); if `parts` is non-empty and `parts[0] == "cli"`, returns `"cli"`; otherwise returns `path.stem`;
   - If the file does not lie under any of the three package roots above, returns the filename stem `path.stem`;
   - `module_work_path(current_file_path, *labels)` returns `project_path(module_work_name(current_file_path), *labels)`.
2. **Validating in-project relative path segments (`_relative_parts(parts)`)**: Converts each segment into string tuple `values = tuple(str(part) for part in parts)` and sets `path = Path(value)` for each entry. If `path.is_absolute()` is true or `".." in path.parts`, raises `ValueError: Output label must remain inside the project: <value>`. Output paths must stay within the project directory, so relative path segments inside the project must be used. Returns `values` once all checks pass.
3. **Creating directories and legacy module output directories (`create_path(path)`, `output(current_file_path, *label)`)**:
   - `create_path(path)` calls `destination.mkdir(parents=True, exist_ok=True)` on `destination = Path(path)`, creating the target directory and any missing parent directories as needed, and returns `destination` (`Path`);
   - `output(current_file_path, *label)` first validates all subdirectory labels via `_relative_parts(label)` (likewise raising `ValueError: Output label must remain inside the project: <value>` if any is absolute or contains `".."`, resolved by passing valid relative subdirectory labels), constructs `path = module_work_path(current_file_path, *_relative_parts(label))`, ensures the directory exists with `create_path(path)`, and returns the resolved absolute path string `str(path.resolve())`.

### Missing Dependency Reporting, Process-Exit Cleanup, and Memory Sampling

`dependency.py`, `process.py`, and `memory_decorator.py` execute as follows:

1. **Constructing and catching missing-dependency exceptions (`MissingDependency(what, how)`)**:
   - Initialization stores `self.what = what` (such as `"devsim is not installed"`) and `self.how = how` (such as `"Install it with pip install devsim"`), and calls `super().__init__(f"{what}. {how}")` to set the exception message;
   - When `MissingDependency` is raised during command execution, the CLI entry point `main()` catches it and prints one line to standard error `sys.stderr`:

     ```text
     raser: <what>. <how>
     ```

     and exits with code `1`. Upon seeing this error, install the missing dependency using the command in `<how>` or verify that the environment containing it is activated;
   - Modules requiring ROOT write `from raser.supports.root import ROOT` and then `ROOT.TH1F(...)`, `ROOT.TF1(...)` as usual. That line does not start PyROOT: the first read or write of an attribute of `ROOT` imports it. A PyROOT imported by that step is put in batch mode; a ROOT the caller imported before keeps its mode until `figures.canvas()` makes a canvas and sets batch mode. Seeding and sampling (`supports/seeding.py`) do not use ROOT; only a command that reaches a line using ROOT (such as the fits and figures of `analysis`) loads PyROOT, and one that reaches none (`raser --help`, `raser readout --draw`) does not. Without PyROOT a command fails at the first line that uses ROOT; what ran before it is complete. Modules that drive Geant4 execute `import cppyy` themselves. If `ModuleNotFoundError as error` is raised during command execution with `error.name in ROOT_MODULES` (i.e., in `{"ROOT", "cppyy"}`), the CLI entry point catches it, prints `ROOT_MISSING` to `sys.stderr`, and exits with code `1`; all other `ModuleNotFoundError` exceptions are re-raised unchanged.
2. **Deduplicated registration and reverse-order cleanup execution (`at_process_end(callback)`, `close()`)**:
   - `at_process_end(callback)` checks `if callback not in _callbacks`; only when `callback` is not already in the module list `_callbacks` is it appended to the end, so repeated registrations of the same callback keep only its first insertion;
   - `close()` is called in the `finally` block of the CLI entry point `main()`, triggering on both normal completion and error exit. It loops, popping the latest registered callback with `_callbacks.pop()` and then running it, and returns when the list is empty (`IndexError`), so callbacks are popped in last-in, first-out (LIFO) order and each runs at most once: a callback is popped before it runs, so a callback that calls `close()` itself, or several threads calling `close()` at once, never run a callback twice, and one of those `close()` calls may return while a callback popped by another is still running; if any callback raises an exception, cleanup stops immediately and propagates the exception, that callback is not run again, and unpopped callbacks stay in `_callbacks`.
3. **Process memory sampling before and after function calls (`memory_decorator(func)`)**:
   - Wraps `func` with `functools.wraps(func)`. On each call to `wrapper(*args, **kwargs)`, gets `process = psutil.Process()` and reads `mem_info_before = process.memory_info()`;
   - Converts pre-call resident set size and virtual memory size from bytes ($\text{B}$) to megabytes ($\text{MB}$):

     $$\text{rss} = \frac{\text{mem\_info.rss}}{1024^2}, \qquad \text{vms} = \frac{\text{mem\_info.vms}}{1024^2} \tag{1}$$

     where:
     - $\text{mem\_info.rss}$: process resident set size, $\text{B}$;
     - $\text{mem\_info.vms}$: process virtual memory size, $\text{B}$;
     - $\text{rss}$, $\text{vms}$: converted resident set size and virtual memory size, $\text{MB}$.
   - Prints the first line to standard output before calling `func`: `Memory usage before calling <func.__name__>: RSS = <rss_before:.2f> MB, VMS = <vms_before:.2f> MB`;
   - Executes `result = func(*args, **kwargs)`. If the decorated function raises an exception, only the first pre-call line appears on the terminal and the original exception propagates normally;
   - After normal return, reads `mem_info_after = process.memory_info()`, computes `rss_after` and `vms_after` ($\text{MB}$) by Eq. (1), prints the remaining two lines to standard output, and returns `result`:

     ```text
     Memory usage before calling <func.__name__>: RSS = <rss_before:.2f> MB, VMS = <vms_before:.2f> MB
     Memory usage after calling <func.__name__>: RSS = <rss_after:.2f> MB, VMS = <vms_after:.2f> MB
     Memory increase: RSS = <rss_after - rss_before:.2f> MB, VMS = <vms_after - vms_before:.2f> MB
     ```

## Software Implementation

### Source File Responsibilities

- `src/raser/supports/paths.py`: defines `PACKAGE_ROOT`, `REPO_ROOT`, and `DEFAULT_COMPONENT_ROOT`; implements source tree detection (`source_tree`), project root resolution (`project_root`, `project_path`, `infer_project_root`, `is_path_input`, which tells whether what is written is a path or a name, and `project_of`, `named_project`, which find a project by its name), the built-in templates (`TEMPLATES`, `template_names`, `copy_template`), the folder the command is given in (`calling_folder`), environment-variable context management (`resolved_component_path_env`, `project_root_context`, `fixed_calling_folder`, `_environment`), component and benchmark/app packaged file lookup (`component_roots`, `app_component_root`, `app_file_path`, `component_candidates`, `component_path`, `optional_component_path`, `component_file_path`), and module work directory derivation (`module_work_name`, `module_work_path`).
- `src/raser/supports/components.py`: reading of component files (`component_directory`, `config_path`, `load_component`, `load_python_component`, `read_g4setup`); it finds files with `component_path` and `is_path_input` of `paths.py`.
- `src/raser/supports/output.py`: implements in-project relative path segment validation (`_relative_parts`), backward-compatible module output directory creation (`output`), and on-demand directory creation (`create_path`).
- `src/raser/supports/dependency.py`: defines the missing-dependency exception `MissingDependency`, the PyROOT module name set `ROOT_MODULES`, and the preconstructed exception instance `ROOT_MISSING`.
- `src/raser/supports/process.py`: maintains the module-level cleanup callback list `_callbacks`, providing deduplicated registration `at_process_end` and LIFO cleanup `close`. For resource environment variables, `positive_env_int` reads positive integers and caps them at the caller's limit, and `available_cpus` combines process CPU affinity, `os.cpu_count()` (falling back to the caller's default), and batch CPU allocation hints (`PYTHON_CPU_COUNT`, `SLURM_CPUS_PER_TASK`, `PBS_NP`, `NSLOTS`, and numeric literals for `CpusProvisioned`/`RequestCpus` in the regular file named by `_CONDOR_JOB_AD` up to 64 KiB, ignoring larger files) for both the local job pool and DEVSIM assembly threads.
  - `stages/emission.py` calls `worker_budget`, which uses `available_cpus` and `available_memory_bytes` to determine how many emission blocks to generate concurrently.
  - `lifecycle/jobs.py` and `stages/emission.py` call `worker_env` to prepare child environments. On import in each child, `process` checks the marker to decide whether to call `lower_worker_priority`.
- `src/raser/supports/memory_decorator.py`: provides the function decorator `memory_decorator`, sampling and printing process `RSS` and `VMS` before and after function execution via `psutil.Process().memory_info()`.
- `ceil_step` in `src/raser/supports/steps.py` rounds a finite positive value up to the nearest decimal step for [readout](../core/readout.md) and [digitization](../core/digitizer.md). `round_away_sigfigs` rounds the [automatic trigger level](../core/trigger.md) away from baseline to a given number of significant figures.
- `src/raser/supports/seeding.py`: seeds the random generators of a job, derives event and subprocess seeds, and keeps named random streams, shared by `core/deposit`, `core/current`, and `lifecycle`; its names and what they do are in [Seeding](seeding.md).

### Core Data Structures

| Data Structure or State | Field or Element | Type | Unit | Meaning |
| --- | --- | --- | --- | --- |
| `MissingDependency` (`dependency.py`) | `what` | `str` | None | Description of the missing external program or Python package (such as `"devsim is not installed"`) |
| `MissingDependency` (`dependency.py`) | `how` | `str` | None | Installation command hint for the missing dependency (such as `"Install it with pip install devsim"`) |
| `MissingDependency` (`dependency.py`) | `args` | `tuple[str]` | None | Message tuple passed to the `Exception` base class, with first item `f"{what}. {how}"` |
| `_callbacks` (`process.py`) | List element `callback` | `Callable[[], None]` | None | Zero-argument process-exit cleanup callbacks ordered by registration and deduplicated by equality |
| `memory_decorator` sampled quantities (`memory_decorator.py`) | `mem_info_before.rss`, `mem_info_after.rss` | `int` | $\text{B}$ | Process resident set size in bytes before and after the function call |
| `memory_decorator` sampled quantities (`memory_decorator.py`) | `mem_info_before.vms`, `mem_info_after.vms` | `int` | $\text{B}$ | Process virtual memory size in bytes before and after the function call |
| `memory_decorator` sampled quantities (`memory_decorator.py`) | `rss_before`, `rss_after` | `float` | $\text{MB}$ | Resident set size before and after the call converted by $1024^2\ \text{B/MB}$ |
| `memory_decorator` sampled quantities (`memory_decorator.py`) | `vms_before`, `vms_after` | `float` | $\text{MB}$ | Virtual memory size before and after the call converted by $1024^2\ \text{B/MB}$ |

## Interface

### Environment Variables

Users need to set no environment variable (for the optional cross-directory emission cache variable `RASER_EMISSION_CACHE`, see [`stages/deposit`](../stages/deposit.md)). The two variables of the table below are set by the CLI entry point through `project_root_context()` and exported by job scripts, carrying the project and the component paths inside the program; `RASER_CALL_PATH` is written by `fixed_calling_folder()` and exported by job scripts to carry the folder the command is given in inside the program; all other parameters—such as package path constants, the four-tier component search order, `ROOT_MODULES`, and the memory conversion factor—are hardcoded in the code.

| Option or Key | Default | Unit | Meaning |
| --- | --- | --- | --- |
| `RASER_PROJECT_PATH` | Unset (`project_root()` falls back to `Path.cwd()`) | None | Active project root directory path read by `project_root()` and `infer_project_root()`; a relative path is taken in the folder the command is given in; when set and non-empty, adopted directly by `infer_project_root()`; temporarily overridden inside `project_root_context()` and restored on exit |
| `RASER_COMPONENT_PATH` | `""` | None | List of additional component search root directories read by `component_roots()`; multiple directories are separated by `os.pathsep` (`:` on Linux and macOS, `;` on Windows) with empty segments ignored and relative entries taken in the folder the command is given in; `project_root_context()` first resolves existing relative entries to absolute paths, prepends each `<package_root>/<name>/components` directory when given a benchmark or app list, and restores the original value on exit |

### Files and Directories Read, Written, and Checked

`supports` checks or creates the following paths for stages and commands:

- **`<REPO_ROOT>/pyproject.toml`**: checked read-only for existence via `.is_file()` by `source_tree()`, paired with `PACKAGE_ROOT.parent.name == "src"` to determine whether RASER is running from a source tree (TOML text file).
- **Built-in templates `<TEMPLATES>/<template>/**`**: listed by `template_names()` and read only (`importlib.resources`) by `copy_template()`, which copies them to `./<template>/` in the folder the command is given in or to the path `raser new` is given.
- **Component candidate files `<component_root>/<kind>/<name><suffix>`**: checked via `.exists()` or `.is_file()` by `component_path()`, `optional_component_path()`, and `component_file_path()` in order `<project_root>/components/`, `extra_roots`, `RASER_COMPONENT_PATH`, `<PACKAGE_ROOT>/components/`, returning `Path` (`suffix` defaults to `".json"`); file contents and field units are parsed by the calling stage or component module.
- **In-project output directories `<project_root>/<module_work_name>/<label...>`**: constructed by `module_work_path()`, and created via `mkdir(parents=True, exist_ok=True)` by `create_path()` and `output()`.
