"""Runtime path helpers for package components."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
# The folder raser, raser_bench and raser_app are installed in, side by side.
PACKAGES_ROOT = PACKAGE_ROOT.parent


def source_tree(package_root=PACKAGE_ROOT):
    """The source tree raser runs from, <tree>/src/raser beside <tree>/pyproject.toml,
    as from a checkout or after pip install -e; None when it is installed as a package."""
    tree = package_root.parents[1]
    return (
        tree
        if package_root.parent.name == "src" and (tree / "pyproject.toml").is_file()
        else None
    )


REPO_ROOT = source_tree()
DEFAULT_COMPONENT_ROOT = PACKAGE_ROOT / "components"


def calling_folder():
    """The folder the command was given in: the current folder, or the one
    fixed_calling_folder holds while a command runs in another."""
    return Path(os.environ.get("RASER_CALL_PATH") or Path.cwd())


def default_work_root(tree=REPO_ROOT, cwd=None):
    """work/ of the source tree; installed as a package, work/ of the folder
    the command was given in: never the folder the package is installed in."""
    return tree / "work" if tree is not None else Path(cwd or calling_folder()) / "work"


def work_root():
    """RASER_WORK_PATH, a relative one taken in the folder the command was
    given in; default_work_root() when it is not set."""
    given = os.environ.get("RASER_WORK_PATH")
    return calling_folder() / given if given is not None else default_work_root()


def examples_root(tree=REPO_ROOT):
    """examples/ of the source tree, the example projects; None when raser
    is installed as a package, which carries no examples."""
    return tree / "examples" if tree is not None else None


def named_projects(name: str) -> list[Path]:
    """The places a project given by its name is looked up in, in order:
    work/<name>, examples/<name>, ./<name> of the folder the command was
    given in."""
    examples = examples_root()
    return [
        work_root() / name,
        *([examples / name] if examples is not None else []),
        calling_folder() / name,
    ]


def project_of(name: str) -> Path:
    """The project `name` names: the first of named_projects that is a
    folder; work/<name>, where a first run makes it, when none is."""
    for project in named_projects(str(name)):
        if project.is_dir():
            return project
    return work_root() / str(name)


def project_root():
    given = os.environ.get("RASER_PROJECT_PATH")
    return calling_folder() / Path(given).expanduser() if given else Path.cwd()


def project_path(*parts: str):
    return project_root().joinpath(*parts)


# The extensions that make a string a file path, of any case.
PATH_EXTENSIONS = (".json", ".cir", ".lib", ".gdml", ".xml", ".mac", ".msh", ".tdr", ".h5", ".py", ".txt")


def is_path_input(value: str | os.PathLike):
    """Whether `value` is written as a path, not a name; the one rule of
    raser for it. Anything that is not a string, a Path, is a path. A
    string is a path when it is absolute, . or .., begins with ./ or ../
    or ~ (~, ~/x, ~user/x), ends with /, or ends with one of PATH_EXTENSIONS; anything else is a
    name, also one with a / inside, decay/Sr90 or some/dir, and one with a
    dot that is no extension, SICAR-1.4-PiN."""
    if not isinstance(value, str):
        return True
    return (
        Path(value).is_absolute()
        or value in (".", "..")
        or value.startswith(("./", "../", "~"))
        or value.endswith("/")
        or value.lower().endswith(PATH_EXTENSIONS)
    )


def _project_root_from_path(path: Path, base: Path | None = None):
    parts = path.parts
    if "components" in parts:
        index = parts.index("components")
        if index > 0:
            return Path(*parts[:index])
    target = base / path if base is not None and not path.is_absolute() else path
    return path if target.is_dir() else path.parent


def infer_project_root(input_value: str | os.PathLike | None):
    if os.environ.get("RASER_PROJECT_PATH"):
        return project_root()
    if input_value is None:
        return project_root()
    if is_path_input(input_value):
        raw = Path(input_value).expanduser()
        base = calling_folder()
        extracted = _project_root_from_path(raw, base=base)
        return (extracted if extracted.is_absolute() else base / extracted).resolve()
    return project_of(str(input_value))


@contextmanager
def _environment(name: str, value: str | None):
    if value is None:
        yield
        return

    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


@contextmanager
def fixed_calling_folder():
    """Holds calling_folder() at the folder it is now, as RASER_CALL_PATH, so
    that work_root() and the ./<name> of named_projects stay where they were
    when the current folder changes inside, and in the processes and jobs
    started there."""
    with _environment("RASER_CALL_PATH", str(calling_folder().absolute())):
        yield


def resolved_component_path_env(value: str | None) -> str | None:
    """Resolve relative entries in a RASER_COMPONENT_PATH string against calling_folder()."""
    if not value:
        return value
    base = calling_folder().absolute()
    parts = [str(base / Path(part).expanduser()) for part in value.split(os.pathsep) if part]
    return os.pathsep.join(parts)


@contextmanager
def project_root_context(
    project_path_value: str | os.PathLike | None,
    component_apps: tuple[str, ...] = (),
):
    project = None if project_path_value is None else str(project_path_value)
    previous = resolved_component_path_env(os.environ.get("RASER_COMPONENT_PATH"))
    components: str | None = previous
    if component_apps:
        roots = [str(app_component_root(app)) for app in component_apps]
        if previous:
            roots.append(previous)
        components = os.pathsep.join(roots)
    with _environment("RASER_PROJECT_PATH", project):
        with _environment("RASER_COMPONENT_PATH", components):
            yield


def _as_path_list(paths: str | os.PathLike | list[str | os.PathLike] | None):
    if paths is None:
        return []
    if isinstance(paths, (str, os.PathLike)):
        return [Path(paths)]
    return [Path(path) for path in paths]


def component_roots(
    extra_roots: str | os.PathLike | list[str | os.PathLike] | None = None,
):
    roots = [project_path("components")]
    roots.extend(_as_path_list(extra_roots))
    env_paths = os.environ.get("RASER_COMPONENT_PATH", "")
    base = calling_folder()
    roots.extend(base / Path(path).expanduser() for path in env_paths.split(os.pathsep) if path)
    roots.append(DEFAULT_COMPONENT_ROOT)

    deduped = []
    seen = set()
    for root in roots:
        key = str(root)
        if key not in seen:
            deduped.append(root)
            seen.add(key)
    return deduped


def app_component_root(app_name: str):
    """The components of an app; `app_name` is its folder beside raser, "raser_bench/signal"."""
    return PACKAGES_ROOT / app_name / "components"


def component_candidates(*parts: str, roots=None):
    search_roots = component_roots() if roots is None else list(roots)
    return [root.joinpath(*parts) for root in search_roots]


def _is_there_as_written(root: Path, parts) -> bool:
    """Whether root/<parts> is there with the letters of `parts` as they are
    written: a file system that takes HPK-Si-PIN for HPK-Si-PiN finds a
    component here that the same command does not find on another machine."""
    if Path(*parts).is_absolute():
        return root.joinpath(*parts).exists()  # a path of its own, not a name under the root
    path = root
    for name in Path(*parts).parts:
        if name not in (".", "..") and (not path.is_dir() or name not in os.listdir(path)):
            return False
        path = path / name
    return path.exists()


def component_path(*parts: str, roots=None):
    search_roots = component_roots() if roots is None else list(roots)
    candidates = component_candidates(*parts, roots=search_roots)
    for root, candidate in zip(search_roots, candidates, strict=True):
        if _is_there_as_written(root, parts):
            return candidate
    searched = "\n  - ".join(str(candidate) for candidate in candidates)
    raise FileNotFoundError(
        f"Cannot find RASER component {'/'.join(parts)} (looked up as a name; "
        f"to give a path, begin it with ./):\n  - {searched}"
    )


def optional_component_path(*parts: str, roots=None):
    search_roots = component_roots() if roots is None else list(roots)
    for root, candidate in zip(search_roots, component_candidates(*parts, roots=search_roots), strict=True):
        if _is_there_as_written(root, parts):
            return candidate
    return None


def component_file_path(
    kind: str,
    name_or_path: str | os.PathLike,
    suffix: str = ".json",
):
    if is_path_input(name_or_path):
        path = Path(name_or_path).expanduser()
        if path.is_file():
            return path
        if path.exists():
            raise IsADirectoryError(f"RASER {kind} input must be a file: {path}")
        raise FileNotFoundError(f"Cannot find RASER {kind} file: {path}")
    return component_path(kind, str(name_or_path) + suffix)


def module_work_name(current_file_path: str | os.PathLike):
    path = Path(current_file_path).resolve()
    try:
        relative = path.relative_to(PACKAGES_ROOT)
    except ValueError:
        return path.stem

    parts = relative.parts
    if len(parts) >= 2 and parts[0] in {"raser_app", "raser_bench"}:
        return parts[1]
    if len(parts) >= 3 and parts[:2] == ("raser", "core"):
        return parts[2]
    if parts[:2] == ("raser", "cli"):
        return "cli"
    return path.stem


def module_work_path(current_file_path: str | os.PathLike, *labels: str):
    return project_path(module_work_name(current_file_path), *labels)
