"""Linear readout on the assembled SPICE circuit, before adding PWL sources."""

import math

import numpy as np
from scipy import constants, fft, linalg, sparse

from raser.core.field.device_circuit import CIRCUIT_TEMPERATURE_C

from .cable import loss_exponent
from .circuit import spice_number

MAX_TRANSIENT_ORDER = 1024
MAX_ARRAY_BYTES = 256 * 2**20
LINE_STEPS = 100


def _node(name):
    name = name.lower()
    return "0" if name == "gnd" else name


def _elements(lines):
    """Expand stage/load instances and calls to other linear subcircuits.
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
            if row[0] == ".subckt":
                if (
                    body is not top
                    or len(row) < 3
                    or row[1] in definitions
                    or any("=" in p for p in row[2:])
                ):
                    yield row
                    return
                body = []
                definitions[row[1]] = row[2:], body
            elif row[0] == ".ends":
                if body is top:
                    yield row
                    return
                body = top
            else:
                body.append(row)
    if body is not top:
        yield [".subckt"]
        return

    def expand(rows, scope, path):
        for row in rows:
            kind = row[0][0]
            end = -1 if kind == "x" else 5 if kind in "et" else 3
            pins = [
                scope.get(n, (path, n) if path else n) for n in map(_node, row[1:end])
            ]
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


def _floating(parts, nodes, grounded, biased):
    """Without bias, capacitors can start at zero. With bias, check for
    a ground path at DC, where only conducting branches constrain voltage."""
    edges = [(node, 0) for node in grounded]
    for kind, pins, *_ in parts:
        a, b, *other = pins
        if kind == "t":
            edges.extend(((a, other[0]), (b, other[1])))
        elif kind in "rlev" or (kind == "c" and not biased):
            edges.append((a, b))
    if not edges:
        return len(nodes) > 1
    graph = sparse.coo_matrix(
        (np.ones(len(edges)), tuple(zip(*edges))), shape=(len(nodes), len(nodes))
    )
    components = sparse.csgraph.connected_components(
        graph, directed=False, return_labels=False
    )
    return components > 1


def _matrix(entries, size, *, ground=False):
    """Sum shared-node stamps and discard ground terms, retaining only
    the fixed reference equation at index zero in the conductance matrix."""
    if ground:
        entries.append((0, 0, 1.0))
    if not entries:
        return sparse.csc_matrix((size, size))
    row, col, data = map(np.asarray, zip(*entries))
    keep = (row != 0) & (col != 0)
    if ground:
        keep[-1] = True
    return sparse.coo_matrix(
        (data[keep], (row[keep], col[keep])), shape=(size, size)
    ).tocsc()


def assemble(lines, outputs, *, ports=False, line_losses=None):
    """Return None for a deck outside the supported linear SPICE subset.
    The circuit alone may instead be clamped by ideal port voltage sources."""
    losses = {}
    for tag, values in (line_losses or {}).items():
        if (
            tag.lower() in losses
            or len(values) != 2
            or not all(0 <= value < math.inf for value in values)
        ):
            raise ValueError(f"Invalid or duplicate line loss for {tag}")
        losses[tag.lower()] = values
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
        elif not args or "=" in args[0]:
            return None
        elif len(args) > 1:
            options = args[1:]
            if (
                kind != "r"
                or not all(t == "noisy=0" or t.startswith("dtemp=") for t in options)
                or len({t.partition("=")[0] for t in options}) != len(options)
            ):
                return None
        try:
            values = [spice_number(arg.split("=", 1)[-1]) for arg in args]
        except ValueError:
            return None
        if not all(map(math.isfinite, values)):
            raise ValueError(f"Nonfinite element {row[0]}")
        if kind == "r" and values[0] <= 0:
            return None
        pins = [nodes.setdefault(n, len(nodes)) for n in row[1:end]]
        if kind == "t" and row[0] in losses:
            values.extend(losses.pop(row[0]))
        parts.append((kind, pins, values, args, row[0]))
    if losses:
        raise ValueError(f"Unknown transmission lines for loss: {sorted(losses)}")
    out = [nodes.setdefault(_node(n), len(nodes)) for n in outputs]
    # One extra unknown per branch with an imposed voltage relation.
    branches = sum(2 if k == "t" else int(k in "lev") for k, *_ in parts)
    size = len(nodes) + branches + (len(out) if ports else 0)
    g: list = []
    c: list = []
    waves: list = []
    dc = np.zeros(size)
    noise = []
    delays = {}
    vsources: dict[str, int] = {}
    branch = len(nodes)

    def voltage(k, a, b):
        # KCL column and voltage constraint row for an unknown current.
        g.extend(((a, k, 1), (b, k, -1), (k, a, 1), (k, b, -1)))

    for kind, pins, values, args, elem_name in parts:
        a, b, *other = pins
        value = values[0]
        if kind in "rc":
            matrix = g if kind == "r" else c
            weight = 1 / value if kind == "r" else value
            matrix.extend(
                ((a, a, weight), (b, b, weight), (a, b, -weight), (b, a, -weight))
            )
            if kind == "r" and "noisy=0" not in args:
                kelvin = CIRCUIT_TEMPERATURE_C + 273.15 + sum(values[1:])
                if kelvin <= 0:
                    raise ValueError("A resistor needs a positive temperature in K")
                noise.append((a, b, 4 * constants.Boltzmann * kelvin / value))
        elif kind == "i":
            dc[b] += value
            dc[a] -= value
        elif kind == "t":
            # V - Z I is V + Z I from the far end one flight earlier.
            z, delay, *loss = values
            if z <= 0 or delay <= 0:
                raise ValueError("A line needs positive impedance and delay")
            for j, (p, n) in enumerate(((a, b), other)):
                k, far = branch + j, branch + 1 - j
                voltage(k, p, n)
                g.append((k, k, -z))
                delays[far] = (delay, z, *(loss or (0.0, 0.0)))
                waves.extend(((far, p, 1), (far, n, -1), (far, k, z)))
            branch += 2
        else:
            voltage(branch, a, b)
            if kind == "l":
                c.append((branch, branch, -value))
            elif kind == "e":
                p, n = other
                g.extend(((branch, p, -value), (branch, n, value)))
            else:
                dc[branch] = value
                vsources[elem_name] = branch
            branch += 1
    if ports:
        for i, node in enumerate(out, branch):
            voltage(i, node, 0)
    dc[0] = 0
    if _floating(parts, nodes, out if ports else [], dc.any()):
        return None
    if ports:
        out = list(range(branch, size))
    return Circuit(
        nodes,
        _matrix(g, size, ground=True),
        _matrix(c, size),
        dc,
        out,
        noise,
        delays,
        _matrix(waves, size),
        vsources=vsources,
    )


class Circuit:
    """Modified nodal equations G x + C dx/dt = dc + B u, in SI units."""

    def __init__(self, nodes, g, c, dc, out, noise, delays, waves, *, vsources=None):
        self.nodes, self.g, self.c, self.dc = nodes, g, c, dc
        self.out, self.noise = out, noise
        self.vsources = dict(vsources or {})
        self.ends = np.array(list(delays), dtype=int)
        self.delay, self.impedance, self.skin, self.dielectric = (
            np.asarray(list(delays.values()), dtype=float).reshape(-1, 4).T
        )
        self.lossy = bool(self.skin.any() or self.dielectric.any())
        self.waves = waves

    def _propagation(self, frequencies):
        f = np.asarray(frequencies)[..., None]
        exponent = 2j * np.pi * f * self.delay
        if self.lossy:
            exponent += loss_exponent(self.skin, self.dielectric, f)
        return np.exp(-exponent)

    def _ac(self, frequencies, outputs):
        """Adjoint transfer from all injections to selected outputs.
        Transpose, not conjugate transpose, also for controlled sources."""
        size = self.g.shape[0]
        if size > 96:
            # One sparse factorization per frequency. Consume bounded groups
            # of RHS columns even when every output has its own spectrum.
            for i, frequency in enumerate(frequencies):
                s = 2j * np.pi * frequency
                matrix = self.g + s * self.c
                if self.ends.size:
                    phase = np.ones(size, dtype=complex)
                    phase[self.ends] = self._propagation(frequency)
                    matrix -= sparse.diags(phase) @ self.waves
                try:
                    lu = sparse.linalg.splu(matrix.T.tocsc())
                except RuntimeError as exc:
                    raise RuntimeError(
                        f"Cannot factor linear circuit at {frequency} Hz: {exc}"
                    ) from exc
                for j in range(0, len(outputs), 8):
                    group = outputs[j : j + 8]
                    rhs = np.zeros((size, len(group)), dtype=complex)
                    rhs[group, np.arange(len(group))] = 1
                    yield slice(i, i + 1), slice(j, j + 8), lu.solve(rhs).T[None]
            return
        g, c = self.g.toarray(), self.c.toarray()
        rhs = np.zeros((size, len(outputs)))
        rhs[outputs, np.arange(len(outputs))] = 1
        batch = max(1, 262144 // size**2)
        for start in range(0, len(frequencies), batch):
            block = slice(start, start + batch)
            s = (2j * np.pi * frequencies[block])[:, None, None]
            matrix = g + s * c
            if self.ends.size:
                matrix[:, self.ends] -= (
                    self._propagation(frequencies[block])[:, :, None]
                    * self.waves[self.ends].toarray()
                )
            try:
                z = np.linalg.solve(matrix.transpose(0, 2, 1), rhs[None])
            except np.linalg.LinAlgError as exc:
                raise RuntimeError("The linear AC circuit is singular") from exc
            yield block, slice(None), z.transpose(0, 2, 1)

    def admittance(self, frequencies):
        result = np.empty(
            (len(frequencies), len(self.out), len(self.out)), dtype=complex
        )
        for block, group, z in self._ac(frequencies, self.out):
            result[block, group] = -z[:, :, self.out]
        if not np.isfinite(result).all():
            raise RuntimeError("Nonfinite linear admittance")
        return result

    def spectrum(self, frequencies, indices):
        outputs = [self.out[i] for i in indices]
        result = np.zeros((len(outputs), len(frequencies)))
        if not self.noise and not self.lossy:
            return result
        if self.noise:
            a, b, power = map(np.asarray, zip(*self.noise))
        for block, group, z in self._ac(frequencies, outputs):
            psd = np.zeros(z.shape[:2])
            if self.noise:
                psd = np.dot(abs(z[:, :, a] - z[:, :, b]) ** 2, power)
            if self.lossy:
                # Each independent emitted power wave drives V - Z0 I
                # with twice its voltage, hence a factor of 4 Z0 in V²/Hz.
                loss = loss_exponent(
                    self.skin, self.dielectric, frequencies[block, None]
                )
                kt = constants.Boltzmann * (CIRCUIT_TEMPERATURE_C + 273.15)
                emitted = 4 * kt * self.impedance * -np.expm1(-2 * loss.real)
                psd += np.sum(
                    abs(z[:, :, self.ends]) ** 2 * emitted[:, None, :], axis=2
                )
            result[group, block] = np.sqrt(psd).T
        if not np.isfinite(result).all():
            raise RuntimeError("Nonfinite linear noise spectrum")
        return result

    def dc_solution(self) -> np.ndarray:
        """DC operating point vector ``x`` solving ``(G - W) x = dc``."""
        size = self.g.shape[0]
        if not self.dc.any():
            return np.zeros(size)
        if size > MAX_TRANSIENT_ORDER:
            try:
                sol = sparse.linalg.splu((self.g - self.waves).tocsc()).solve(self.dc)
            except RuntimeError as exc:
                raise RuntimeError(
                    f"Cannot solve linear DC operating point: {exc}"
                ) from exc
            if not np.isfinite(sol).all():
                raise RuntimeError("Nonfinite linear DC operating point")
            return sol
        return _solve((self.g - self.waves).toarray(), self.dc, "DC operating point")

    def transient(self, sources, dt, currents):
        """Current rows [A] to output rows [V, or A for a short].
        Return None before dense allocation when ngspice must take over."""
        if self.lossy:
            raise ValueError(
                "Frequency-dependent cable losses require a noise analysis"
            )
        bins = currents.shape[1]
        active = np.flatnonzero(currents.any(axis=1))
        size = self.g.shape[0]
        ends = self.ends.size
        count = len(active)
        if ends:
            entries = (LINE_STEPS * bins + 1) * ends
        else:
            entries = bins * max(
                size * min(count, len(self.out)), count * len(self.out)
            )
        if size > MAX_TRANSIENT_ORDER or 8 * entries > MAX_ARRAY_BYTES:
            return None

        inputs = np.zeros((size, count + ends))
        for k, i in enumerate(active):
            a, b = sources[i]
            try:
                inputs[self.nodes[_node(b)], k] += 1
                inputs[self.nodes[_node(a)], k] -= 1
            except KeyError as exc:
                raise ValueError(f"Unknown current source node {exc}") from exc
        inputs[0] = 0
        inputs[self.ends, count + np.arange(ends)] = 1
        rest = np.zeros(size)
        if self.dc.any():
            rest = _solve(
                (self.g - self.waves).toarray(), self.dc, "DC operating point"
            )
        baseline = rest[self.out, None]
        if not count:
            return np.repeat(baseline, bins, axis=1)
        g, c = self.g.toarray(), self.c.toarray()
        if ends:
            signal = self._delayed(g, c, inputs, currents[active], dt)
        else:
            step, left, right = _ramp(g, c, inputs, dt)
            signal = _convolve(step, left, right, currents[active], self.out)
        signal += baseline
        if not np.isfinite(signal).all():
            raise RuntimeError("Nonfinite linear circuit response")
        return signal

    def _delayed(self, g, c, inputs, currents, dt):
        """Resolve the incident waves within each bin, including repeated
        reflections. Precompute a block of substeps as one linear map."""
        count, bins = currents.shape
        ends = self.ends.size
        h = dt / LINE_STEPS
        flight = np.minimum(self.delay / h, LINE_STEPS * bins)
        # Keep roundoff at integer delays out of tiny fractional solves.
        flight = np.where(
            np.abs(flight - np.rint(flight)) < 8 * np.spacing(flight),
            np.rint(flight),
            flight,
        )
        whole = flight.astype(int)
        part = 1 - (flight - whole)
        step, left, right = _ramp(g, c, inputs, h, halves=4)
        waves = self.waves[self.ends].toarray()
        a, b, d = waves.dot(step), waves.dot(left), waves.dot(right)
        for fraction in np.unique(part[part < 1]):
            which = part == fraction
            w = waves[which]
            partial, start, end = _ramp(
                g, c, inputs, h * fraction, halves=4, equilibrate=True
            )
            a[which] = w.dot(partial)
            b[which] = w.dot(start + (1 - fraction) * end)
            d[which] = w.dot(fraction * end)

        # A block divides a bin and ends before a departure can come
        # back. Bound its history columns for circuits with many cables.
        limit = min(whole.min(), 256 // ends)
        block = max(
            (k for k in range(1, LINE_STEPS + 1) if LINE_STEPS % k == 0 and k <= limit),
            default=1,
        )
        size = len(g)
        carry = size + count + ends
        width = carry + count + block * ends
        # Columns: initial state, preceding drive, current increment per
        # substep and arriving waves. Apply the recurrence to basis vectors
        # once, then use a single matrix-vector product per block.
        basis = np.eye(width)
        state = basis[:size]
        previous = basis[size:carry]
        delta = basis[carry : carry + count]
        departures = []
        same = whole == 0
        for arrivals in basis[carry + count :].reshape(block, ends, width):
            drive = previous[:count] + delta
            departure = a.dot(state) + b.dot(previous) + d[:, :count].dot(drive)
            if same.any():
                # Flight shorter than h: solve the simultaneous arrivals.
                arrivals[same] = 0
                closure = np.eye(same.sum()) - d[same, count:][:, same]
                arrivals[same] = _solve(
                    closure,
                    departure[same] + d[same, count:].dot(arrivals),
                    "line feedback",
                )
            departures.append(departure + d[:, count:].dot(arrivals))
            now = np.vstack((drive, arrivals))
            state = step.dot(state) + left.dot(previous) + right.dot(now)
            previous = now
        advance = np.vstack((state, previous, *departures))

        history = np.zeros((LINE_STEPS * bins + 1, ends))
        offsets = np.arange(block)[:, None] - whole
        columns = np.arange(ends)
        work = np.zeros(width)
        signal = np.empty((len(self.out), bins))
        for i in range(bins):
            work[carry : carry + count] = (
                currents[:, i] - work[size : size + count]
            ) / LINE_STEPS
            for j in range(i * LINE_STEPS, (i + 1) * LINE_STEPS, block):
                work[carry + count :] = history[
                    np.maximum(j + offsets, -1), columns
                ].ravel()
                result = advance.dot(work)
                work[:carry] = result[:carry]
                history[j : j + block] = result[carry:].reshape(block, ends)
            signal[:, i] = work[self.out]
        return signal


def _solve(matrix, rhs, context, *, equilibrate=False):
    """Check LAPACK's reciprocal condition estimate explicitly, without
    changing process-wide warning filters in concurrent event threads."""
    if equilibrate:
        row = np.max(np.abs(matrix), axis=1)
        if np.any(row == 0):
            raise RuntimeError(f"The linear {context} is singular")
        matrix = matrix / row[:, None]
        rhs = rhs / row[:, None]
        col = np.max(np.abs(matrix), axis=0)
        if np.any(col == 0):
            raise RuntimeError(f"The linear {context} is singular")
        matrix = matrix / col
    lu, pivots, info = linalg.lapack.dgetrf(matrix)
    if info:
        raise RuntimeError(f"The linear {context} is singular")
    rcond, info = linalg.lapack.dgecon(lu, linalg.norm(matrix, 1))
    if info or not rcond > np.finfo(float).eps:
        raise RuntimeError(f"The linear {context} is ill-conditioned (rcond={rcond:g})")
    result, info = linalg.lapack.dgetrs(lu, pivots, rhs)
    if equilibrate:
        result = result / col[:, None]
    if info or not np.isfinite(result).all():
        raise RuntimeError(f"Cannot solve linear {context}")
    return result


def _ramp(g, c, inputs, dt, *, halves=10, equilibrate=False):
    """One bin of PWL drive: x[n] = A x[n-1] + L u[n-1] + R u[n].

    Apply two-stage Radau IIA at 1/3 and 1 of a short ramp. Its inverse
    Butcher matrix acts on C, so algebraic constraints need no artificial
    capacitance. Ten doublings compose 1024 substeps with just one solve.
    A cable already splits each bin into 100 ramps, so use four doublings.
    """
    d = c * (2**halves / dt)
    system = np.block([[g + 1.5 * d, 0.5 * d], [-4.5 * d, g + 2.5 * d]])
    # Solve for increments. Forming the full state on the RHS would
    # subtract nearly equal capacitor currents at slow poles.
    rhs = np.block(
        [[-g, 2 * inputs / 3, inputs / 3], [-g, np.zeros_like(inputs), inputs]]
    )
    result = _solve(system, rhs, "Radau step", equilibrate=equilibrate)[len(g) :]
    step, left, right = np.split(result, [len(g), len(g) + inputs.shape[1]], axis=1)
    step[np.diag_indices(len(g))] += 1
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
        initial = np.zeros((len(outputs), len(step)))
        initial[np.arange(len(outputs)), outputs] = 1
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
