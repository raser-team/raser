"""Cable parameters for inline readout solving and the terminal waveform filter."""

import hashlib
import json
import math
from dataclasses import dataclass

import numpy as np

from raser.core.model.constants import LIGHT_SPEED_M_S
from raser.supports.paths import component_path

# speed of light in vacuum [m/s]
SPEED_OF_LIGHT = LIGHT_SPEED_M_S
# decibel per neper, 20 / ln 10
DB_PER_NEPER = 20.0 / math.log(10.0)
KEYS = ("impedance_ohm", "velocity_factor", "attenuation_db_per_m", "source")


@dataclass(frozen=True)
class CableComponent:
    """A cable of the data sheet.

    impedance_ohm : characteristic impedance [Ohm].
    velocity : speed of the signal on the cable [m/s].
    skin : a_s [Np / (m sqrt(Hz))], the loss of the conductor.
    dielectric : a_d [Np / (m Hz)], the loss of the dielectric.
    """

    name: str
    impedance_ohm: float
    velocity: float
    skin: float
    dielectric: float


@dataclass(frozen=True)
class Cable:
    """The cable of a read-out: the component and the length of the cable
    behind each output.

    length_m : length [m] of the cable of each output, by the name of the
        output; an output of length zero has no cable.
    """

    component: CableComponent
    length_m: dict[str, float]

    @property
    def impedance_ohm(self):
        return self.component.impedance_ohm

    def delay_s(self, output):
        """Delay [s] of the signal on the cable of the output."""
        return self.length_m[output] / self.component.velocity

    def transfer(self, output, frequencies_hz):
        """Transfer factor H of the cable of the output, complex, at the
        frequencies [Hz]."""
        return transfer_factor(self.component, self.length_m[output], frequencies_hz)

    def line_parameters(self, output):
        """Z0 [ohm], flight [s], skin and dielectric exponents per sqrt(Hz) and Hz."""
        length = self.length_m.get(output)
        if (
            isinstance(length, bool)
            or not isinstance(length, (int, float))
            or not math.isfinite(length)
            or length < 0
        ):
            raise ValueError(f"Invalid or missing cable length [m] for output {output}")
        model = self.component
        if not (
            0 < model.impedance_ohm < math.inf
            and 0 < model.velocity <= SPEED_OF_LIGHT
            and 0 <= model.skin < math.inf
            and 0 <= model.dielectric < math.inf
        ):
            raise ValueError(f"Invalid passive cable parameters for {model.name}")
        params = (
            self.impedance_ohm,
            self.delay_s(output),
            length * model.skin,
            length * model.dielectric,
        )
        if not all(map(math.isfinite, params)):
            raise ValueError(f"Nonfinite cable parameters for output {output}")
        return params


def loss_coefficients(attenuation_db_per_m):
    """The skin and the dielectric coefficients (a_s [Np / (m sqrt(Hz))],
    a_d [Np / (m Hz)]) that give the attenuation [dB / m] at two frequencies,
    as A = 8.686 (a_s sqrt(f) + a_d f).

    attenuation_db_per_m : {frequency [MHz] as text: attenuation [dB / m]},
        of two frequencies.
    """
    if len(attenuation_db_per_m) != 2:
        raise ValueError(
            "attenuation_db_per_m has to give the attenuation at two "
            f"frequencies, not {len(attenuation_db_per_m)}"
        )
    frequencies = np.array([float(f) * 1e6 for f in attenuation_db_per_m])
    nepers = np.array(list(attenuation_db_per_m.values()), dtype=np.float64)
    nepers = nepers / DB_PER_NEPER
    if frequencies[0] == frequencies[1]:
        raise ValueError("attenuation_db_per_m has to give two different frequencies")
    skin, dielectric = np.linalg.solve(
        np.column_stack([np.sqrt(frequencies), frequencies]), nepers
    )
    return float(skin), float(dielectric)


def _component(name, values, path=None):
    """The CableComponent of the data sheet `values`, read from the file
    `path`; a key it lacks is refused, with that path when there is one."""
    missing = [key for key in KEYS if key not in values]
    if missing:
        where = path if path is not None else name
        raise ValueError(f"{where} has no {missing}: it needs all of {list(KEYS)}")
    skin, dielectric = loss_coefficients(values["attenuation_db_per_m"])
    return CableComponent(
        name=name,
        impedance_ohm=float(values["impedance_ohm"]),
        velocity=SPEED_OF_LIGHT * float(values["velocity_factor"]),
        skin=skin,
        dielectric=dielectric,
    )


def read_cable(name):
    """The cable component of that name: the JSON file among the afe
    components, with the keys impedance_ohm, velocity_factor,
    attenuation_db_per_m and source."""
    path = component_path("afe", f"{name}.json")
    return _component(name, json.loads(path.read_text(encoding="utf-8")), path)


def read_cable_snapshot(name):
    """Snapshot of the cable component `name` for run.json and node.json: its
    "name", the SHA-256 hex digest "sha256" of its JSON file bytes, and the
    data-sheet values impedance_ohm, velocity_factor, attenuation_db_per_m and
    source, without its path. Content enters the fingerprint; editing the file
    gives a new fingerprint, identical content reuses the node."""
    path = component_path("afe", f"{name}.json")
    raw = path.read_bytes()
    values = json.loads(raw)
    _component(name, values, path)
    return {
        "name": name,
        "sha256": hashlib.sha256(raw).hexdigest(),
        **{key: values[key] for key in KEYS},
    }


def component_of_snapshot(snapshot):
    """The CableComponent of the data-sheet values a snapshot of
    read_cable_snapshot holds."""
    return _component(str(snapshot["name"]), snapshot)


def attenuation_db_per_m(component, frequency_hz):
    """Attenuation [dB / m] of the component at the frequency [Hz]."""
    return DB_PER_NEPER * (
        component.skin * np.sqrt(frequency_hz) + component.dielectric * frequency_hz
    )


def loss_exponent(skin, dielectric, frequency_hz):
    """Complex attenuation per length or for a whole section, excluding flight."""
    return skin * np.sqrt(frequency_hz) * (1 + 1j) + dielectric * frequency_hz


def transfer_factor(component, length_m, frequencies_hz):
    """Transfer factor of a cable of that length [m] at the frequencies [Hz],
    complex: exp(-length (a_s sqrt(f) (1 + i) + a_d f)). It is 1 at zero
    frequency and for length zero."""
    frequencies_hz = np.asarray(frequencies_hz, dtype=np.float64)
    return np.exp(
        -length_m * loss_exponent(component.skin, component.dielectric, frequencies_hz)
    )


def through_cable(component, length_m, voltage, dt):
    """Waveform after a cable of that length [m]: the waveform [V] on bins of
    width dt [s] with the losses and the dispersion of the cable, as long as
    the waveform.

    The first bin is the reference and stays as it is: what follows it is
    transformed on a record of twice the length, padded with zeros, so that
    the dispersion does not wrap round to the start of the waveform.
    """
    voltage = np.asarray(voltage, dtype=np.float64)
    bins = voltage.shape[-1]
    reference = voltage[..., :1]
    record = 2 * bins
    spectrum = np.fft.rfft(voltage - reference, n=record)
    factor = transfer_factor(component, length_m, np.fft.rfftfreq(record, d=dt))
    return np.fft.irfft(spectrum * factor, n=record)[..., :bins] + reference


def propagate_wave(wave, dt, delay_s, skin, dielectric):
    """Propagate a perturbation traveling wave [V] on `bins` of width `dt` [s]
    through one trip of a uniform cable:
        p(f) = exp(-2j * pi * f * delay_s - skin * sqrt(f) * (1 + 1j) - dielectric * f).

    A short smooth cosine taper is appended strictly after the end of the record
    before zero-padding so slow tails do not ring at the right boundary under
    zero-phase dielectric attenuation while keeping wrap-around negligible.
    """
    wave = np.asarray(wave, dtype=np.float64)
    bins = wave.shape[-1]
    if bins == 0 or (delay_s == 0 and skin == 0 and dielectric == 0):
        return wave.copy()
    if not wave.any():
        return np.zeros_like(wave)
    delay_bins = int(math.ceil(delay_s / dt))
    taper = min(bins, 128)
    nfft = 1 << (bins + taper + max(bins, delay_bins)).bit_length()
    padded = np.zeros((*wave.shape[:-1], nfft), dtype=np.float64)
    padded[..., :bins] = wave
    end_val = wave[..., -1:]
    if np.any(end_val != 0) and taper > 0:
        ramp = 0.5 * (1.0 + np.cos(np.pi * (np.arange(1, taper + 1) / taper)))
        padded[..., bins : bins + taper] = end_val * ramp
    freqs = np.fft.rfftfreq(nfft, d=dt)
    exponent = 2j * np.pi * freqs * delay_s + loss_exponent(skin, dielectric, freqs)
    factor = np.exp(-exponent)
    return np.fft.irfft(np.fft.rfft(padded, n=nfft) * factor, n=nfft)[..., :bins]


def inline_cables(chain):
    """List of ``(stage_name, Cable)`` stages in circuit order."""
    return [
        (name, stage)
        for name, stage in chain.get("stages", {}).items()
        if isinstance(stage, Cable)
    ]


def max_inline_delay_s(chain, outputs):
    """Maximum total propagation delay [s] across inline cable stages of ``chain``
    over ``outputs``."""
    cables = inline_cables(chain)
    if not cables or not outputs:
        return 0.0
    delays = []
    for output in outputs:
        total = 0.0
        for _, stage in cables:
            _, flight, _, _ = stage.line_parameters(output)
            total += flight
        delays.append(total)
    return max(delays, default=0.0)


def subset_chain(chain, outputs):
    """Return ``chain`` with every inline ``Cable`` restricted to ``outputs``."""
    if not inline_cables(chain):
        return chain
    selected = list(outputs)
    stages = {
        name: (
            Cable(stage.component, {out: stage.length_m[out] for out in selected})
            if isinstance(stage, Cable)
            else stage
        )
        for name, stage in chain["stages"].items()
    }
    return {**chain, "stages": stages}


def probe_chain(chain, output_name="probe"):
    """Map every inline ``Cable`` stage in ``chain`` onto a single probe output
    using its maximum channel length (validating all lengths first)."""
    if not inline_cables(chain):
        return chain
    stages = {}
    for name, stage in chain["stages"].items():
        if isinstance(stage, Cable):
            if not stage.length_m:
                raise ValueError(f"Inline cable {name} has no output lengths")
            for out in stage.length_m:
                stage.line_parameters(out)
            longest = max(float(val) for val in stage.length_m.values())
            stages[name] = Cable(stage.component, {output_name: longest})
        else:
            stages[name] = stage
    return {**chain, "stages": stages}


def cable_of(kwargs, det_name, outputs):
    """The cable.Cable the settings give behind the outputs of the device,
    or None for a read-out without cable.

    kwargs["cable"] is None or missing for no cable; otherwise the name of a
    cable component, or an object with its "name" and "length_m", the length
    [m] of the cable of each output by the name of the output. Every output
    needs a length, a finite number of at least zero.
    """
    given = kwargs.get("cable")
    if given is None:
        return None
    if isinstance(given, str):
        given = {"name": given}
    if "name" not in given:
        raise ValueError("readout.cable needs the name of a cable component")
    lengths = given.get("length_m", {})
    for channel in outputs:
        if channel not in lengths:
            raise ValueError(
                f"readout.cable.length_m.{channel} is missing: give a cable "
                f"length in m for each output of {det_name} ({outputs})"
            )
    unknown = [channel for channel in lengths if channel not in outputs]
    if unknown:
        raise ValueError(
            f"readout.cable.length_m has unknown channels {unknown}; "
            f"the outputs of {det_name} are {outputs}"
        )
    for channel, value in lengths.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise ValueError(
                f"readout.cable.length_m.{channel} must be a finite "
                f"non-negative number in m, not {value}"
            )
    snapshot = (kwargs.get("_files") or {}).get("cable")
    component = (
        component_of_snapshot(snapshot)
        if isinstance(snapshot, dict) and "sha256" in snapshot
        else read_cable(given["name"])
    )
    return Cable(
        component,
        {channel: float(lengths[channel]) for channel in outputs},
    )
