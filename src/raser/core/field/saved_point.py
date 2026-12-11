"""A bias point that a field solve has saved, taken up again."""

import json
import os
import re
import stat
from decimal import Decimal, InvalidOperation
from pathlib import Path

import devsim
import numpy as np

from . import small_signal
from .loop_section import check_balance
from .physics_drift_diffusion import GetContactBiasName
from .physics_irradiation import HURKX_FIELD_SQUARED, register_hurkx_assembly


def _plain(names, value_of, *, skip=()):
    """The parameters among `names` whose value json can hold as it is."""
    kept = {}
    for name in names:
        if name in skip:
            continue
        value = value_of(name)
        if isinstance(value, (bool, int, float, str)):
            kept[name] = value
    return kept


# The permittivity is a property of each region: a global one is read by every
# region that has no value of its own, so no path here writes one.
GLOBAL_PERMITTIVITY = "Permittivity"

# The threads in which devsim evaluates the models of a mesh, at most; the
# linear solver keeps one. A model on few nodes or edges is not split.
ASSEMBLY_THREADS = 4
ASSEMBLY_TASK_SIZE = 1024
THREAD_PARAMETERS = ("threads_available", "threads_task_size")
SKIPPED_GLOBALS = (GLOBAL_PERMITTIVITY, *THREAD_PARAMETERS)


_BATCH_CPU_ENV_VARS = (
    "PYTHON_CPU_COUNT",
    "SLURM_CPUS_PER_TASK",
    "PBS_NP",
    "NSLOTS",
)
_POS_INT_RE = re.compile(r"^[0-9]+$")
_CONDOR_CPU_RE = re.compile(
    r"^\s*(?:CpusProvisioned|RequestCpus)\s*=\s*"
    r"([+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*$",
    re.IGNORECASE,
)
_MAX_JOB_AD_BYTES = 64 * 1024


def _positive_env_int(text: str | None) -> int | None:
    if not text:
        return None
    stripped = text.strip()
    if not _POS_INT_RE.fullmatch(stripped):
        return None
    value = int(stripped)
    return value if value >= 1 else None


def _condor_cpu_cap(text: str) -> int | None:
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    # A fractional positive CPU share still needs at least one thread; whole
    # allocations truncate downward.
    return max(1, int(value))


def _read_regular_file_bounded(path: str, max_bytes: int) -> str | None:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, max_bytes - total + 1)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                return None
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="ignore")
    except OSError:
        return None
    finally:
        os.close(fd)


def _batch_cpu_limit(current_cap: int | None = None) -> int | None:
    """Smallest positive CPU cap advertised by batch environment variables or
    the HTCondor job ClassAd, if any."""
    caps: list[int] = []
    for var in _BATCH_CPU_ENV_VARS:
        cap = _positive_env_int(os.environ.get(var))
        if cap is not None:
            caps.append(cap)
    known_min = min(caps) if caps else None
    if current_cap is not None:
        known_min = current_cap if known_min is None else min(known_min, current_cap)
    job_ad = os.environ.get("_CONDOR_JOB_AD")
    if job_ad and (known_min is None or known_min > 1):
        content = _read_regular_file_bounded(job_ad, _MAX_JOB_AD_BYTES)
        if content is not None:
            for line in content.splitlines():
                match = _CONDOR_CPU_RE.match(line)
                if match:
                    cap = _condor_cpu_cap(match.group(1))
                    if cap is not None:
                        caps.append(cap)
    return min(caps) if caps else None


def assembly_threads() -> int:
    """ASSEMBLY_THREADS, or the number of CPUs the process may run on if that
    is smaller: a batch job that is given one CPU takes one thread."""
    cpus = 0
    if hasattr(os, "sched_getaffinity"):
        try:
            cpus = len(os.sched_getaffinity(0))
        except OSError:
            cpus = 0
    if cpus < 1:
        cpus = os.cpu_count() or 1
    batch_cap = _batch_cpu_limit(current_cap=cpus)
    if batch_cap is not None:
        cpus = min(cpus, batch_cap)
    return max(1, min(ASSEMBLY_THREADS, cpus))


def parameters_file(saved):
    """<V>V.parameters.json beside the saved <V>V.devsim."""
    saved = Path(saved)
    return saved.with_name(saved.name[: -len(".devsim")] + ".parameters.json")


def save_point(device, saved):
    """Write the state of `device` into `saved`, a <V>V.devsim file, and every
    parameter devsim holds into <V>V.parameters.json beside it: the file of
    devsim keeps the mesh, the models and the solution, not the parameters."""
    devsim.write_devices(file=str(saved), type="devsim")
    parameters = {
        "global": _plain(
            devsim.get_parameter_list(),
            lambda name: devsim.get_parameter(name=name),
            skip=SKIPPED_GLOBALS,
        ),
        "device": _plain(
            devsim.get_parameter_list(device=device),
            lambda name: devsim.get_parameter(device=device, name=name),
        ),
        "regions": {
            region: _plain(
                devsim.get_parameter_list(device=device, region=region),
                lambda name, region=region: devsim.get_parameter(device=device, region=region, name=name),
            )
            for region in devsim.get_region_list(device=device)
        },
    }
    with open(parameters_file(saved), "w") as stream:
        json.dump(parameters, stream, indent=1)


def load_point(device, saved):
    """Read the state `save_point` wrote back into devsim: the global
    parameters, the device, then its parameters and those of its regions.
    The electron and hole densities are held no lower than the smallest
    positive float, as at the start of every step of the ramp: a density
    that underflowed is read back as 0, which devsim does not start from.
    Re-register the Python assembly callback for each HPTM region."""
    saved = Path(saved)
    if not parameters_file(saved).exists():
        raise FileNotFoundError(
            f"{saved} has no {parameters_file(saved).name} beside it: the point was "
            "saved without its parameters and has to be solved again"
        )
    with open(parameters_file(saved)) as stream:
        parameters = json.load(stream)
    for name, value in parameters["global"].items():
        # a point saved before the permittivity was per region still has one,
        # and thread counts belong to the current process, not the saved point
        if name in SKIPPED_GLOBALS:
            continue
        devsim.set_parameter(name=name, value=value)
    devsim.set_parameter(name="threads_available", value=assembly_threads())
    devsim.set_parameter(name="threads_task_size", value=ASSEMBLY_TASK_SIZE)
    devsim.load_devices(file=str(saved))
    for name, value in parameters["device"].items():
        devsim.set_parameter(device=device, name=name, value=value)
    for region, of_region in parameters["regions"].items():
        for name, value in of_region.items():
            devsim.set_parameter(device=device, region=region, name=name, value=value)
    for region in devsim.get_region_list(device=device):
        models = devsim.get_node_model_list(device=device, region=region)
        for name in ("Electrons", "Holes"):
            if name in models:
                values = np.maximum(
                    devsim.get_node_model_values(device=device, region=region, name=name),
                    np.finfo(float).tiny,
                )
                devsim.set_node_values(device=device, region=region, name=name, values=list(values))
        if HURKX_FIELD_SQUARED in models:
            register_hurkx_assembly(device, region)


def capacitance(my_d, folder, voltage, solver):
    """The specific capacitance at one saved bias in V, as the mesh gives it:
    pF/cm^2 of a one-dimensional mesh, pF/cm of a two-dimensional one, pF of
    a three-dimensional one. The saved state is read back, settled at its
    bias, and given one small-signal solve."""
    saved = Path(folder) / f"{float(voltage)}V.devsim"
    if not saved.exists():
        have = sorted(point.name for point in Path(folder).glob("*V.devsim"))
        raise FileNotFoundError(f"no field saved at {voltage} V in {folder}: {have}")
    bias = my_d.device_dict["bias"]["electrode"]
    frequency, excitation = small_signal.settings(
        my_d.device_dict.get("frequency", solver["ac"]["frequency"]),
        solver["ac"]["real"],
        solver["ac"]["imaginary"],
    )
    step = solver["voltage_step"]
    # The saved contact equations name the circuit node, so the source comes first.
    devsim.circuit_element(
        name="V1",
        n1=GetContactBiasName(bias),
        n2=0,
        value=0.0,
        acreal=excitation.real,
        acimag=excitation.imag,
    )
    load_point(my_d.device, saved)
    for contact in devsim.get_contact_list(device=my_d.device):
        devsim.set_parameter(
            device=my_d.device,
            name=GetContactBiasName(contact),
            value=float(voltage) if contact == bias else 0.0,
        )
    devsim.solve(
        type="dc",
        absolute_error=float(step["absolute_error"]),
        relative_error=float(step["relative_error"]),
        maximum_iterations=int(step["maximum_iterations"]),
    )
    check_balance(my_d.device, float(voltage))
    devsim.circuit_alter(name="V1", value=float(voltage))
    devsim.solve(type="ac", frequency=frequency)
    current = complex(
        devsim.get_circuit_node_value(node="V1.I", solution="ssac_real"),
        devsim.get_circuit_node_value(node="V1.I", solution="ssac_imag"),
    )
    return 1e12 * small_signal.capacitance(current, excitation, frequency), frequency
