"""Response of the network of a resistive layer to an impulse on a point of
the device, and admittance between its read-outs."""

import json
import math
import subprocess
import tempfile
from pathlib import Path

import h5py
import numpy as np

from raser.core.device.geometry import current_channels, first_edge
from raser.core.field.resistive_layer import shares

from . import linear_mna
from .spice import _ngspice, solve

# The network of a resistive layer on a point: 1 fC in one bin of 10 ps.
NETWORK_DT_S = 10e-12
NETWORK_BINS = 2000
NETWORK_CHARGE_C = 1e-15


def impulse_point(my_d, spec):
    """The point x, y [um] of --at, one or two finite numbers; a single x
    lies on the middle line y = l_y / 2. None when --at is not given."""
    if spec is None:
        return None
    try:
        numbers = [float(part) for part in str(spec).split(",")]
    except ValueError:
        numbers = []
    if len(numbers) not in (1, 2) or not all(math.isfinite(n) for n in numbers):
        raise ValueError(
            f"--at {spec!r}: give x or x,y in um, one or two finite numbers"
        )
    x_um = numbers[0]
    y_um = numbers[1] if len(numbers) == 2 else float(my_d.l_y) / 2.0
    point = np.array([x_um, y_um], dtype=np.float64)
    shares(my_d, point)  # a point off the RC cells raises here
    return point


def scan_points(my_d):
    """Scan the first row along a strip or across the centres of sheet cells."""
    if getattr(my_d, "electrode_rc", None) is not None:
        rc = my_d.electrode_rc
        x0 = first_edge(my_d.l_x, my_d.p_x, my_d.x_ele_num)
        if my_d.is_strip:
            x = x0 + (my_d.x_ele_num // 2 + 0.5) * my_d.p_x
            low, high = rc["y_um"][0]
            y = np.linspace(low, high, rc["segments"] + 1)
            return np.column_stack((np.full_like(y, x), y))
        pitch = my_d.p_x / rc["grid"][0]
        x = x0 + (np.arange(my_d.x_ele_num * rc["grid"][0]) + 0.5) * pitch
        y = first_edge(my_d.l_y, my_d.p_y, my_d.y_ele_num) + my_d.p_y / 2
        x = x[(x >= 0) & (x <= my_d.l_x)]
        if not len(x) or not 0 <= y <= my_d.l_y:
            raise ValueError("No grid centres in the first row inside the device")
        return np.column_stack((x, np.full_like(x, y)))
    count = int(my_d.x_ele_num)
    pitch = float(my_d.p_x)
    first = (float(my_d.l_x) - count * pitch) / 2.0
    y_um = float(my_d.l_y) / 2.0
    return np.array(
        [[first + (number + 0.5) * pitch, y_um] for number in range(count)],
        dtype=np.float64,
    )


def impulse_response(
    my_d,
    circuit,
    chain,
    points_um,
    dt=NETWORK_DT_S,
    bins=NETWORK_BINS,
    charge=NETWORK_CHARGE_C,
):
    """Output voltages [V] of the read-outs of a device with a resistive
    layer for a charge injected at each of several points, shape
    (points, outputs, bins), the outputs in the order of circuit.outputs.

    my_d : the Detector, whose electrodes are the RC nodes of the layer.
    circuit : DeviceCircuit of the device, its sources those of the RC nodes.
    chain : the amplifier chain, as named_chain gives it.
    points_um : the points, each as shares takes it.
    dt : width of a time bin [s].
    bins : number of time bins.
    charge : the charge [C], injected as a rectangular current pulse in the
        first bin, shared among the RC nodes as shares gives it.
    """
    rc_nodes = list(circuit.sources)
    count = len(rc_nodes)
    if getattr(my_d, "electrode_rc", None) is not None:
        if rc_nodes != current_channels(my_d):
            raise ValueError("The position inputs do not match the ordered device circuit sources")
    elif count != int(my_d.x_ele_num) * int(my_d.y_ele_num):
        raise ValueError(
            f"The circuit has the currents of {len(rc_nodes)} RC nodes, and "
            f"{my_d.det_name} has {int(my_d.x_ele_num) * int(my_d.y_ele_num)}"
        )
    voltages = []
    for point_um in points_um:
        currents = np.zeros((count, bins))
        for number, part in shares(my_d, point_um).items():
            currents[number, 0] = part * charge / dt
        voltages.append(solve(chain, rc_nodes, dt, currents, circuit))
    return np.array(voltages)


def _port_netlist(circuit, driven, frequencies_hz, raws):
    """Netlist of the AC analysis of the circuit with 1 V on the read-out
    driven and the other read-outs on AC ground, the induced current sources
    open. raws are the files ngspice writes the currents of the voltage
    sources to, one per frequency, as frequency, real and imaginary part of
    each, in the order of circuit.outputs."""
    lines = ["device > ports", *circuit.lines]
    vectors = []
    for k, node in enumerate(circuit.outputs.values()):
        lines.append(f"Vport{k} {node} 0 dc 0 ac {1 if k == driven else 0}")
        vectors.append(f"i(Vport{k})")
    lines.extend([".control", "unset wr_singlescale wr_vecnames"])
    for frequency, raw in zip(frequencies_hz, raws):
        lines.append(f"ac lin 1 {frequency:.17g} {frequency:.17g}")
        lines.append(f"wrdata {raw} {' '.join(vectors)}")
    lines.extend([".endc", ".end"])
    return "\n".join(lines) + "\n"


def admittance(circuit, frequencies_hz):
    """Admittance [S] between the read-outs of the circuit of a device,
    from AC small-signal analysis, shape (frequencies, outputs,
    outputs), complex, the outputs in the order of circuit.outputs. Y[f, i, j]
    is the current [A] that flows from outside into the i-th read-out when 1 V
    of AC is put on the j-th, the other read-outs on AC ground and the induced
    current sources open.

    circuit : DeviceCircuit.
    frequencies_hz : increasing positive frequencies [Hz].
    """
    frequencies = np.asarray(frequencies_hz, dtype=np.float64)
    if frequencies.ndim != 1 or frequencies.size == 0:
        raise ValueError("The admittance needs a non-empty list of frequencies")
    if not np.isfinite(frequencies).all() or np.any(frequencies <= 0):
        raise ValueError(
            "The frequencies of the admittance must be finite and positive"
        )
    if np.any(np.diff(frequencies) <= 0):
        raise ValueError("The frequencies of the admittance must increase")
    linear = linear_mna.assemble(circuit.lines, circuit.outputs.values(), ports=True)
    if linear is not None:
        return linear.admittance(frequencies)
    count = len(circuit.outputs)
    result = np.empty((frequencies.size, count, count), dtype=np.complex128)
    with tempfile.TemporaryDirectory() as folder:
        for driven in range(count):
            raws = [
                Path(folder) / f"ac{driven}_{n}.raw" for n in range(frequencies.size)
            ]
            netlist = Path(folder) / f"ac{driven}.cir"
            netlist.write_text(
                _port_netlist(circuit, driven, frequencies, raws), encoding="utf-8"
            )
            subprocess.run(
                [_ngspice(), "-b", str(netlist)],
                check=True,
                capture_output=True,
                text=True,
            )
            for n, raw in enumerate(raws):
                # wrdata writes the frequency, the real and the imaginary part
                # of each vector
                data = np.loadtxt(raw, dtype=np.float64, ndmin=2)
                # Half a unit in the last of wrdata's nine significant digits,
                # plus rounding when ngspice parses .17g and we read wrdata.
                frequency = frequencies[n]
                tolerance = 5e-9 * 10 ** np.floor(np.log10(frequency))
                tolerance += 4 * np.spacing(frequency)
                if (
                    data.shape != (1, 3 * count)
                    or not np.isfinite(data).all()
                    or (data[0, ::3] != data[0, 0]).any()
                    or abs(data[0, 0] - frequency) > tolerance
                ):
                    raise RuntimeError(
                        f"Invalid ngspice AC table {raw}: expected one row of "
                        f"{count} frequency/real/imaginary triples at {frequency} Hz"
                    )
                currents = data[0, 1::3] + 1j * data[0, 2::3]
                # the current of a voltage source flows through it from the
                # positive node; what flows into the device is the opposite
                result[n, :, driven] = -currents
    return result


def write_network_file(path, points_um, voltage, electrodes, values):
    """network.h5 of the points and the voltages, as the docs give it."""
    with h5py.File(str(path), "w") as file:
        file.attrs["dt"] = float(NETWORK_DT_S)
        file.attrs["charge"] = float(NETWORK_CHARGE_C)
        file.attrs.create(
            "electrodes",
            np.asarray(list(electrodes), dtype=h5py.string_dtype()),
            dtype=h5py.string_dtype(),
        )
        file.attrs["device_circuit"] = json.dumps(values, sort_keys=True)
        file.create_dataset(
            "point", data=np.asarray(points_um, dtype=np.float64), dtype="float64"
        )
        file.create_dataset(
            "voltage", data=np.asarray(voltage, dtype=np.float64), dtype="float64"
        )
