"""One event: from the waveforms of its electrodes to its quantities."""

import math

import numpy as np

CFD = 0.5 # partition
#TODO: get threshold and CFD from electronics setting


def cfd_label(fraction):
    """The key of the constant-fraction time at `fraction`: its percentage
    to six significant digits, CFD50 for 0.5 and CFD12.5 for 0.125."""
    return f"CFD{100 * float(fraction):g}"


def cfd_labels(fractions):
    """The key of each of `fractions`; two fractions of one key are refused."""
    labels = [cfd_label(part) for part in fractions]
    if len(set(labels)) < len(labels):
        raise ValueError(f"fractions {list(fractions)}: two of them have the same key among {labels}")
    return labels


class InputWaveform:
    """
    ToA : time of arrival
    ToT : time over threshold
    amplitude : peak amplitude for charge sensitive preamp
    charge : total charge for current sensitive preamp
    CFD<percent> : time at the constant-fraction discriminator crossing, under the key `cfd_label(CFD)`

    voltage : (electrodes, bins), the value of each electrode at the centre
        of each time bin, above its baseline and with the pulse positive;
        the thresholds are in its unit
    t0 : left edge of the first time bin [s]
    dt : width of a time bin [s]
    original_x : x of the track, in the same length unit as pitch_x [um]
    """
    def __init__(self, voltage, t0, dt, original_x, threshold, amplitude_threshold, pitch_x, pitch_y, CFD=CFD,):
        read_ele_num = len(voltage)
        times = t0 + (np.arange(len(voltage[0])) + 0.5) * dt
        self.times = times # centres of the time bins
        self.waveforms = [None for _ in range(read_ele_num)]
        self.read_ele_num = read_ele_num
        self.pitch_x = pitch_x
        self.pitch_y = pitch_y
        self.CFD = CFD
        self.peak_time = [0 for i in range(read_ele_num)]
        self.ToA: list = [0 for i in range(read_ele_num)]
        self.ToT = [0 for i in range(read_ele_num)]
        self.amplitude = [0 for i in range(read_ele_num)] # for charge sensitive pre amp
        self.charge = [0 for i in range(read_ele_num)] # for current sensitive pre amp
        self.CFD50: list = [0 for i in range(read_ele_num)]
        self.threshold = threshold
        self.amplitude_threshold = amplitude_threshold

        self.original_x = original_x

        for i in range(read_ele_num):
            # only available for strip detector
            self.waveforms[i] = voltage[i]
            self.amplitude[i], self.peak_time[i] = get_amplitude(self.waveforms[i])
            if self.amplitude[i] < self.threshold:
                self.amplitude[i] = 0
                self.ToA[i] = None
                self.ToT[i] = 0
                self.charge[i] = 0
                self.CFD50[i] = None
            else:
                self.ToA[i] = get_ToA(times, self.waveforms[i], self.threshold, self.peak_time[i])
                self.ToT[i] = get_ToT(times, self.waveforms[i], self.threshold, self.peak_time[i])
                self.charge[i] = get_charge(self.waveforms[i])
                self.CFD50[i] = get_CFD50(times, self.waveforms[i], CFD, self.peak_time[i])

        self.get_total_data()

    def get_total_data(self):
        self.data: dict = {}
        label = cfd_label(self.CFD)
        if max(self.amplitude) < self.amplitude_threshold:
            self.data["ToA"] = None
            self.data["ToT"] = None
            self.data["amplitude"] = None
            self.data["charge"] = None
            self.data[label] = None
            self.data["gravity_center_ToT"] = None
            self.data["gravity_center_amplitude"] = None
            self.data["gravity_center_charge"] = None
            self.data["cluster_size_ToT"] = 0
            self.data["cluster_size_amplitude"] = 0
            self.data["cluster_charge"] = 0
            self.data["gravity_center_ToT_error"] = None
            self.data["gravity_center_amplitude_error"] = None
            self.data["gravity_center_charge_error"] = None
        elif self.read_ele_num == 1:
            self.data["ToA"] = self.ToA[0]
            self.data["ToT"] = self.ToT[0]
            self.data["amplitude"] = self.amplitude[0]
            self.data["charge"] = self.charge[0]
            self.data[label] = self.CFD50[0]
            self.data["gravity_center_ToT"] = 0 # No spacial resolution
            self.data["gravity_center_amplitude"] = 0
            self.data["gravity_center_charge"] = 0
            self.data["cluster_size_ToT"] = 1
            self.data["cluster_size_amplitude"] = 1
            self.data["cluster_charge"] = 1
            self.data["gravity_center_ToT_error"] = 0
            self.data["gravity_center_amplitude_error"] = 0
            self.data["gravity_center_charge_error"] = 0
        else:
            # assume strip, one dimensional spacial resolution
            no_ToT = any(tot is None for tot in self.ToT)
            self.data["ToA"] = get_conjoined_time(self.ToA, self.amplitude) # TODO: conjoint measurement
            self.data["ToT"] = None if no_ToT else get_total_amp(self.ToT, 10e-9)
            self.data["amplitude"] = get_total_amp(self.amplitude, self.amplitude_threshold)
            self.data["charge"] = get_total_amp(self.charge, 0.0)
            self.data[label] = get_conjoined_time(self.CFD50, self.amplitude) # TODO: conjoint measurement
            if no_ToT:
                self.data["gravity_center_ToT"] = None
                self.data["cluster_size_ToT"] = 0
            else:
                self.data["gravity_center_ToT"], self.data["cluster_size_ToT"] = ( get_gravity_center_and_cluster_size(self.ToT, 10e-9)
                )  # TODO: assign a proper value for all DAQ systems
            ( # TODO: assign a proper value for all DAQ systems
            self.data["gravity_center_amplitude"], self.data["cluster_size_amplitude"],
            ) = get_gravity_center_and_cluster_size(self.amplitude, self.amplitude_threshold)
            self.data["gravity_center_charge"], self.data["cluster_charge"] = ( get_gravity_center_and_cluster_size(self.charge, 0.0)) # TODO: assign a proper value for all DAQ systems

            if self.data["gravity_center_ToT"] is not None:
                self.data["gravity_center_ToT_error"] = ( self.data["gravity_center_ToT"] - self.original_x/self.pitch_x
                )
            else:
                self.data["gravity_center_ToT_error"] = None
            if self.data["gravity_center_amplitude"] is not None:
                self.data["gravity_center_amplitude_error"] = ( self.data["gravity_center_amplitude"] - self.original_x/self.pitch_x
                )
            else:
                self.data["gravity_center_amplitude_error"] = None
            if self.data["gravity_center_charge"] is not None:
                self.data["gravity_center_charge_error"] = ( self.data["gravity_center_charge"] - self.original_x/self.pitch_x
                )
            else:
                self.data["gravity_center_charge_error"] = None

        self.data["original_x"] = self.original_x

def baseline_points(pre_window, dt):
    """The samples before the pulse: floor(pre_window / dt), with the factor
    that keeps an integer quotient, such as 15e-9 / 62.5e-12, from falling
    to 239.999... in floating point."""
    return math.floor(pre_window / dt * (1 + 1e-12))


def net_pulse(samples, count):
    """The samples without their baseline.

    The baseline is the mean of the first `count` samples, which lie in the
    part before the pulse (`baseline_points` of the pre-window), and the
    noise their standard deviation about it.

    Complex samples and a sample that is not finite are a ValueError,
    checked before the baseline is averaged: converting a complex sample
    would drop its imaginary part, and a NaN in the baseline would turn
    every net sample into NaN, which reads as no pulse.

    Returns (net, baseline, noise); net = samples - baseline.
    """
    raw = np.asarray(samples)
    if np.iscomplexobj(raw) or (
        raw.dtype == object
        and any(isinstance(item, (complex, np.complexfloating)) for item in raw.flat)
    ):
        raise ValueError(f"samples of type {raw.dtype}, not real voltages")
    samples = raw.astype("float64", copy=False)
    if len(samples) <= count:
        raise ValueError(
            f"{len(samples)} samples, not more than the {count} of the baseline"
        )
    bad = np.flatnonzero(~np.isfinite(samples))
    if bad.size:
        raise ValueError(
            f"sample {bad[0]} of {len(samples)} is {samples[bad[0]]}, not a finite voltage"
        )
    baseline = samples[:count].mean()
    noise = samples[:count].std()
    return samples - baseline, baseline, noise

def crossing(times, samples, threshold, below, above):
    """Where the line between the centres of the bins `below` and `above`,
    one below and one not below the threshold, crosses the threshold."""
    part = (threshold - samples[below]) / (samples[above] - samples[below])
    return times[below] + part * (times[above] - times[below])

def get_ToA(times, samples, threshold, peak):
    """Where the rising edge crosses the threshold: between the first bin
    below it, going back from the bin `peak`, and the bin after that one."""
    for i in range(peak - 1, -1, -1):
        if samples[i] < threshold:
            return crossing(times, samples, threshold, i, i + 1)
    return None

def get_ToT(times, samples, threshold, peak):
    """From where the rising edge crosses the threshold to where the falling
    edge does: between the first bin below it after the bin `peak` and the
    bin before that one. None when the rising edge has no crossing or the
    pulse does not fall below the threshold before the record ends."""
    start = get_ToA(times, samples, threshold, peak)
    if start is None:
        return None
    for i in range(peak + 1, len(samples)):
        if samples[i] < threshold:
            return crossing(times, samples, threshold, i, i - 1) - start
    return None

def get_amplitude(samples):
    """Largest value and the bin it is in."""
    peak = int(np.argmax(samples))
    return samples[peak], peak

def get_charge(samples):
    return np.sum(np.abs(samples))

def get_CFD50(times, samples, CFD, peak):
    """Where the rising edge crosses the fraction CFD of the value in the bin
    `peak`, on the line between the two bin centres around it."""
    amplitude = samples[peak]
    target = amplitude * CFD
    if amplitude <= 0:
        return None
    for i in range(peak, 0, -1):
        previous_content = samples[i - 1]
        content = samples[i]
        if previous_content <= target <= content:
            if content == previous_content:
                return times[i - 1]
            fraction = (target - previous_content) / (content - previous_content)
            return times[i - 1] + fraction * (times[i] - times[i - 1])
    return None

def get_CoG(times, samples, threshold, peak):
    """Centre of gravity in time of the pulse: the centres of the bins above
    the threshold around the bin `peak`, weighted by their values."""
    first = peak
    while first > 0 and samples[first - 1] >= threshold:
        first -= 1
    last = peak
    while last < len(samples) - 1 and samples[last + 1] >= threshold:
        last += 1
    weights = samples[first:last + 1]
    return np.sum(times[first:last + 1] * weights) / np.sum(weights)

def get_conjoined_time(time_list, amplitude_list=None):
    # TODO: conjoint measurement
    if amplitude_list is None:
        new_list = remove_none(time_list)
        if len(new_list) == 0:
            return None
        return min(new_list)
    valid_indices = [
        index
        for index, value in enumerate(time_list)
        if value is not None and amplitude_list[index] > 0
    ]
    if not valid_indices:
        return None
    selected = max(valid_indices, key=lambda index: amplitude_list[index])
    return time_list[selected]

def get_total_amp(amp_list, amp_thres):
    max_amp = max(amp_list)
    if max_amp == 0:
        return None
    seeds = set()
    for i in range(len(amp_list)):
        if amp_list[i] > amp_thres:
            seeds.add(i)
    if len(seeds) == 0:
        return None
    new_seeds = set()
    for i in seeds:
        new_seeds.add(i)
        if i > 0 and amp_list[i-1] > 0:
            new_seeds.add(i-1)
        if i < len(amp_list) - 1 and amp_list[i+1] > 0:
            new_seeds.add(i+1)
    return sum([amp_list[i] for i in new_seeds])

def get_gravity_center_and_cluster_size(amp_list, amp_thres):
    max_amp = max(amp_list)
    if max_amp == 0:
        return None, 0
    seeds = set()
    for i in range(len(amp_list)):
        if amp_list[i] > amp_thres:
            seeds.add(i)
    if len(seeds) == 0:
        return None, 0
    new_seeds = set()
    for i in seeds:
        new_seeds.add(i)
        if i > 0 and amp_list[i-1] > 0:
            new_seeds.add(i-1)
        if i < len(amp_list) - 1 and amp_list[i+1] > 0:
            new_seeds.add(i+1)
    return sum([i * amp_list[i] for i in new_seeds]) / sum(amp_list[i] for i in new_seeds), len(new_seeds)

def remove_none(list):
    new_list = []
    for i in list:
        if i is None:
            continue
        new_list.append(i)
    return new_list
