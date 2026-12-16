"""Linear readout on the assembled SPICE circuit, before adding PWL sources."""

import math

import numpy as np
from scipy import constants, fft, linalg, sparse

from raser.core.field.device_circuit import CIRCUIT_TEMPERATURE_C

from .circuit import spice_number


def _elements(lines):
    """Expand the stage/load instances and any nested linear subcircuits.
    Keep the global ground and namespace internal nodes by instance path."""
    definitions: dict = {}
    top: list = []
    body = top
    for block in lines:
        for text in block.splitlines():
            row = text.partition(";")[0].lower().split()
            if not row or row[0].startswith("*"):
                continue
            if row[0] == ".model":
                yield row
                return
            if row[0] == ".subckt" and body is top:
                body = []
                definitions[row[1]] = row[2:], body
            elif row[0] == ".ends":
                body = top
            else:
                body.append(row)

    def expand(rows, scope, path):
        for row in rows:
            kind = row[0][0]
            end = -1 if kind == "x" else 5 if kind in "et" else 3
            pins = [scope.get(n, (path, n) if path else n) for n in row[1:end]]
            if kind == "x" and row[-1] in definitions and len(path) < len(definitions):
                ports, elements = definitions[row[-1]]
                if len(ports) != len(pins):
                    yield row
                    return
                local = dict(zip(ports, pins, strict=True))
                local["0"] = "0"
                yield from expand(elements, local, (*path, row[0]))
            else:
                yield [row[0], *pins, *row[end:]]

    yield from expand(top, {}, ())


def assemble(lines, outputs, *, ports=False):
    """Return None for a deck outside the supported linear SPICE subset.
    The circuit alone may instead be clamped by ideal port voltage sources."""
    parts = []
    nodes: dict = {"0": 0}
    for row in _elements(lines):
        kind = row[0][0]
        if kind not in "rclveit":
            return None
        end = 5 if kind in "et" else 3
        args = row[end:]
        if kind in "vi" and args[:1] == ["dc"]:
            args = args[1:]
        if kind == "t":
            if (
                len(args) != 2
                or not args[0].startswith("z0=")
                or not args[1].startswith("td=")
            ):
                return None
        elif len(args) != 1 and not (
            kind == "r"
            and args
            and all(t == "noisy=0" or t.startswith("dtemp=") for t in args[1:])
        ):
            return None
        try:
            values = [spice_number(arg.split("=", 1)[-1]) for arg in args]
        except ValueError:
            return None
        if not all(map(math.isfinite, values)):
            raise ValueError(f"Nonfinite element {row[0]}")
        pins = [nodes.setdefault(n, len(nodes)) for n in row[1:end]]
        parts.append((kind, pins, values, args))
    out = [nodes.setdefault(n.lower(), len(nodes)) for n in outputs]
    # One extra unknown per branch with an imposed voltage relation.
    branches = sum(2 if k == "t" else int(k in "lev") for k, *_ in parts)
    size = len(nodes) + branches + (len(out) if ports else 0)
    unit = np.eye(size)
    unit[0] = 0
    g = np.zeros_like(unit)
    c = np.zeros_like(unit)
    dc = np.zeros(size)
    noise = []
    lines_out = []
    branch = len(nodes)
    for kind, pins, values, args in parts:
        a, b, *other = pins
        value = values[0]
        if kind in "rc":
            if kind == "r" and value <= 0:
                raise ValueError("A linear resistor needs a positive resistance")
            matrix = g if kind == "r" else c
            weight = 1 / value if kind == "r" else value
            matrix[a, a] += weight
            matrix[b, b] += weight
            matrix[a, b] -= weight
            matrix[b, a] -= weight
            if kind == "r" and "noisy=0" not in args:
                kelvin = CIRCUIT_TEMPERATURE_C + 273.15 + sum(values[1:])
                if kelvin <= 0:
                    raise ValueError("A resistor needs a positive temperature in K")
                noise.append((a, b, 4 * constants.Boltzmann * kelvin / value))
        elif kind == "i":
            dc[b] += value
            dc[a] -= value
        elif kind == "t":
            # At either end, V - Z I is V + Z I from the far end one
            # flight earlier. I is positive into the lossless line.
            z, delay = values
            if z <= 0 or delay <= 0:
                raise ValueError("A line needs positive impedance and delay")
            for j, (p, n) in enumerate(((a, b), other)):
                k = branch + j
                g[:, k] = unit[p] - unit[n]
                g[k] = unit[p] - unit[n] - z * unit[k]
                lines_out.append(
                    (branch + 1 - j, delay, unit[p] - unit[n] + z * unit[k])
                )
            branch += 2
        else:
            g[:, branch] = unit[a] - unit[b]
            g[branch] = unit[a] - unit[b]
            if kind == "l":
                c[branch, branch] = -value
            elif kind == "e":
                p, n = other
                g[branch] -= value * (unit[p] - unit[n])
            else:
                dc[branch] = value
            branch += 1
    if ports:
        for i, node in enumerate(out, branch):
            g[i] = g[:, i] = unit[node]
        out = list(range(branch, size))
    # Keep index zero as a fixed ground, including grounded RC grid sources.
    g[0] = g[:, 0] = 0
    g[0, 0] = 1
    c[0] = c[:, 0] = 0
    dc[0] = 0
    return Circuit(nodes, g, c, dc, out, noise, lines_out)


class Circuit:
    """Modified nodal equations G x + C dx/dt = dc + B u, in SI units."""

    def __init__(self, nodes, g, c, dc, out, noise, lines):
        self.nodes, self.g, self.c, self.dc = nodes, g, c, dc
        self.out, self.noise = out, noise
        self.ends = np.array([k for k, _, _ in lines], dtype=int)
        self.delay = np.array([t for _, t, _ in lines])
        self.waves = np.array([w for _, _, w in lines])

    def _ac(self, frequencies, outputs):
        """Adjoint transfer from all injections to selected outputs.
        Transpose, not conjugate transpose, also for controlled sources."""
        size = len(self.g)
        rhs = np.eye(size)[:, outputs]
        # Bound the workspace for a long strip row. One factorization per
        # frequency serves every output and every resistor.
        if size > 96 and not self.ends.size:
            g, c = sparse.csc_matrix(self.g.T), sparse.csc_matrix(self.c.T)
            for frequency in frequencies:
                lu = sparse.linalg.splu(g + (2j * np.pi * frequency) * c)
                yield lu.solve(rhs).T[None]
            return
        batch = max(1, 262144 // size**2)
        for start in range(0, len(frequencies), batch):
            s = (2j * np.pi * frequencies[start : start + batch])[:, None, None]
            matrix = self.g + s * self.c
            if self.ends.size:
                matrix[:, self.ends] -= np.exp(-s * self.delay[:, None]) * self.waves
            yield np.linalg.solve(matrix.transpose(0, 2, 1), rhs[None]).transpose(
                0, 2, 1
            )

    def admittance(self, frequencies):
        return -np.concatenate(
            [z[:, :, self.out] for z in self._ac(frequencies, self.out)]
        )

    def spectrum(self, frequencies, indices):
        outputs = [self.out[i] for i in indices]
        if not self.noise:
            return np.zeros((len(outputs), len(frequencies)))
        a, b, power = zip(*self.noise)
        density = []
        for z in self._ac(frequencies, outputs):
            psd = np.dot(abs(z[:, :, a] - z[:, :, b]) ** 2, power)
            density.append(np.sqrt(psd))
        result = np.concatenate(density).T
        if not np.isfinite(result).all():
            raise RuntimeError("Nonfinite linear noise spectrum")
        return result

    def transient(self, sources, dt, currents):
        """Current rows [A] to output rows [V, or A for a short]."""
        bins = currents.shape[1]
        active = np.flatnonzero(currents.any(axis=1))
        inputs = np.zeros((len(self.g), len(active) + self.ends.size))
        for k, i in enumerate(active):
            a, b = sources[i]
            inputs[self.nodes[b.lower()], k] += 1
            inputs[self.nodes[a.lower()], k] -= 1
        inputs[0] = 0
        inputs[self.ends, len(active) + np.arange(self.ends.size)] = 1
        rest = np.zeros(len(self.g))
        if self.dc.any():
            g = self.g.copy()
            if self.ends.size:
                g[self.ends] -= self.waves
            rest = linalg.solve(g, self.dc)
        baseline = rest[self.out, None]
        if not active.size:
            return np.repeat(baseline, bins, axis=1)
        step, left, right = _ramp(self.g, self.c, inputs, dt)
        if self.ends.size:
            signal = self._delayed(step, left, right, inputs, currents[active], dt)
        else:
            signal = _convolve(step, left, right, currents[active], self.out)
        if not np.isfinite(signal).all():
            raise RuntimeError("Nonfinite linear circuit response")
        return baseline + signal

    def _delayed(self, step, left, right, inputs, currents, dt):
        """Exchange incident and reflected waves at the two ends of each line.
        Sample the outgoing wave at its actual fractional departure time.
        Linear interpolation of endpoint voltages misses fast RC edges."""
        bins = currents.shape[1]
        flight = np.minimum(self.delay / dt, bins)
        whole = flight.astype(int)
        part = 1 - (flight - whole)
        # Departures are linear in the previous state and both drive samples.
        a = self.waves.dot(step)
        b = self.waves.dot(left)
        d = self.waves.dot(right)
        for fraction in np.unique(part[part < 1]):
            which = part == fraction
            w = self.waves[which]
            partial, start, end = _ramp(self.g, self.c, inputs, dt * fraction)
            a[which] = w.dot(partial)
            b[which] = w.dot(start + (1 - fraction) * end)
            d[which] = w.dot(fraction * end)

        count = len(currents)
        same = whole == 0
        closure = None
        if same.any():
            # A sub-bin flight couples the present arrivals algebraically.
            closure = linalg.lu_factor(np.eye(same.sum()) - d[same, count:][:, same])
        previous = np.zeros(left.shape[1])
        state = np.zeros(len(self.g))
        history = np.zeros((len(whole), bins + 1))
        rows = np.arange(len(whole))
        signal = np.empty((len(self.out), bins))
        for i in range(bins):
            arrivals = history[rows, np.maximum(i - whole, -1)]
            departure = a @ state + b @ previous + d[:, :count] @ currents[:, i]
            if closure is not None:
                arrivals[same] = linalg.lu_solve(
                    closure, departure[same] + d[same, count:] @ arrivals
                )
            history[:, i] = departure + d[:, count:] @ arrivals
            now = np.concatenate((currents[:, i], arrivals))
            state = step @ state + left @ previous + right @ now
            previous = now
            signal[:, i] = state[self.out]
        return signal


def _ramp(g, c, inputs, dt):
    """One bin of PWL drive: x[n] = A x[n-1] + L u[n-1] + R u[n].

    Apply two-stage Radau IIA at 1/3 and 1 of a short ramp. Its inverse
    Butcher matrix acts on C, so algebraic constraints need no artificial
    capacitance. Ten doublings compose 1024 substeps with just one solve.
    """
    halves = 10
    d = c * (2**halves / dt)
    system = np.block([[g + 1.5 * d, 0.5 * d], [-4.5 * d, g + 2.5 * d]])
    # Solve for increments. Forming the full state on the RHS would
    # subtract nearly equal capacitor currents at slow poles.
    rhs = np.block(
        [[-g, 2 * inputs / 3, inputs / 3], [-g, np.zeros_like(inputs), inputs]]
    )
    result = linalg.solve(system, rhs)[len(g) :]
    step, left, right = np.split(result, [len(g), len(g) + inputs.shape[1]], axis=1)
    step += np.eye(len(g))
    for _ in range(halves):
        # The shared endpoint sees the average of the two outer currents.
        middle = (step.dot(right) + left) * 0.5
        left, right = step.dot(left) + middle, right + middle
        step = step.dot(step)
    return step, left, right


def _convolve(step, left, right, currents, outputs):
    """Finite causal transfer on the FFT grid, including the first ramp."""
    bins = currents.shape[1]
    # h[0]=R, h[1]=A R+L, h[k+1]=A h[k]. Generate consecutive powers
    # by doubling the known prefix instead of looping over time samples.
    # Propagate the smaller of the source and output bases. A grid can
    # have hundreds of current sources for only a few readout pads.
    first = step.dot(right) + left
    adjoint = len(outputs) < len(currents)
    if adjoint:
        initial = np.eye(len(step))[outputs]
        factor = step
    else:
        initial = first.T
        factor = step.T
    response = np.zeros((bins, *initial.shape))
    if bins > 1:
        response[1] = initial
    length = 1
    while length < bins - 1:
        end = min(length, bins - 1 - length)
        prefix = response[1 : 1 + end].reshape(-1, len(step))
        tail = response[1 + length : 1 + length + end]
        np.dot(prefix, factor, out=tail.reshape(prefix.shape))
        length *= 2
        factor = factor.dot(factor)
    if adjoint:
        kernel = (
            response.reshape(-1, len(step)).dot(first).reshape(bins, len(outputs), -1)
        )
        kernel = kernel.transpose(1, 2, 0)
    else:
        kernel = response[:, :, outputs].transpose(2, 1, 0)
    kernel[:, :, 0] = right[outputs]
    # Small-signal probes leave one bin at rest before the impulse. Shift
    # the kernel directly so an FFT cannot contaminate that bin or the tail.
    active = np.flatnonzero(currents.any(axis=0))
    if active.size == 1:
        start = active[0]
        signal = np.zeros((len(outputs), bins))
        np.einsum(
            "ost,s->ot",
            kernel[:, :, : bins - start],
            currents[:, start],
            out=signal[:, start:],
        )
        return signal
    nfft = fft.next_fast_len(2 * bins - 1, real=True)
    transfer = fft.rfft(kernel, nfft)
    current = fft.rfft(currents, nfft)
    return fft.irfft(np.einsum("osf,sf->of", transfer, current), nfft)[:, :bins]
