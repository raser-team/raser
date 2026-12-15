import json
from pathlib import Path
import signal

import h5py
import numpy as np
import pytest
import raser
from scipy.stats import multivariate_normal, norm

from raser.core.analysis.pairs import event_rates
from raser.core.analysis.pairs import noise_coincidence_rate
from raser.core.deposit.deposits import Deposits
from raser.core.deposit.deposits import EventDeposits
from raser.core.deposit.deposits import write_deposits
from raser.core.deposit.simulate_deposits import generated_fraction
from raser.core.trigger.coincidence import parse_require
from raser.stages.analysis import deposit_summaries
from raser.stages.analysis import pair_timing as _pair_timing

PERIOD_S, COUNT, GENERATED = 1e-10, 1000, 1000
SIGMA_V, CORRELATION, LEVEL_V, AMPLITUDE_V, BASELINE = 1e-3, 0.5, 3e-3, 2e-3, 100
SR90 = {
    "name": "Sr90",
    "nuclides": [[38, 90], [39, 90]],
    "activity": 3.7e7,
    "par_cone": 15,
}
AM241 = json.loads(
    (
        Path(raser.__file__).parent / "components" / "source" / "decay" / "Am241.json"
    ).read_text()
)


def _job(
    folder: Path,
    source: dict,
    noise: dict,
    events: int | dict = 70,
    spectrum: tuple | None = (SIGMA_V, CORRELATION, PERIOD_S),
    level: float = LEVEL_V,
) -> list:
    """`events` events of GENERATED, windows of COUNT samples (`events` a
    dict: the first so many events at each position), noise of the
    sigma [V], correlation and sampling period [s] of `spectrum` where `noise`
    says, of an ideal digitizer and a baseline of no spread, BASELINE
    samples; for `spectrum` None the digitizer drew no noise, sampling every
    PERIOD_S. Each position triggers on a rising edge through `level` [V]."""
    sigma, correlation, period = spectrum or (None, None, PERIOD_S)
    rows = events if isinstance(events, dict) else dict.fromkeys(noise, events)
    for position, flags in noise.items():
        written = rows[position]
        (folder / "nodes" / "digitizer" / position).mkdir(parents=True)
        with h5py.File(folder / "nodes" / "digitizer" / position / f"digitizer.{position}.h5", "w") as file:
            file["event"], file["count"] = np.arange(written), np.full(written, COUNT)
            file["stored"], file["noise_only"] = (
                np.ones(written, dtype=int),
                np.isin(np.arange(written), flags),
            )
            (
                file.attrs["sampling_period"],
                file.attrs["pre_window"],
                file.attrs["ideal"],
            ) = period, BASELINE * period, True
            file.attrs["electrodes"], file.attrs["pulse_edge"] = ["e"], ["rising"]
            file.attrs.update({"bits": 0, "lsb_V": np.nan, "offset_V": np.nan})
            if spectrum is not None:
                (
                    file.attrs["noise_rms_V"],
                    file.attrs["noise_count"],
                    file.attrs["noise_correlation"],
                ) = [sigma], [COUNT], [[correlation]]
                file.attrs["noise_baseline_rms_V"] = [[0.0]]
        (folder / "nodes" / "trigger" / position).mkdir(parents=True)
        with h5py.File(
            folder / "nodes" / "trigger" / position / f"trigger.{position}.h5", "w"
        ) as file:
            file.attrs.update(
                {"mode": "edge", "source": "CH1", "slope": "rising", "level_V": level}
            )
    deposit = folder / "nodes" / "deposit" / "d"
    deposit.mkdir(parents=True)
    (deposit / "node.json").write_text(json.dumps({"inputs": {"components": {"source": source}}}))
    steps = []
    for n in range(max(rows.values())):
        hits = [p for p in noise if n < rows[p] and n not in noise[p]]
        steps.append(
            EventDeposits(
                n,
                hits,
                *([[0.0] * len(hits)] * 4),
                [0.1] * len(hits),
                [100.0] * len(hits),
            )
        )
    write_deposits(
        str(deposit / "deposit.h5"),
        Deposits(
            GENERATED,
            {},
            "any",
            None,
            steps,
            generated_fraction=generated_fraction(source),
        ),
    )
    return [
        (
            folder,
            {
                "deposit": "d",
                "digitizer.a": "a",
                "digitizer.b": "b",
                "trigger.a": "a",
                "trigger.b": "b",
            },
        )
    ]


AMPLITUDES = {position: AMPLITUDE_V for position in "ab"}


def pair_timing(jobs, times, amplitudes, folder):
    return _pair_timing(jobs, times, amplitudes, folder, deposit_summaries(jobs, sorted(times)))


def _times(events, values, job=0) -> dict:
    events = np.asarray(events, dtype=float)
    return {"job": np.full_like(events, job), "event": events, "ToA": values, "CoG": values, "CFD50": values}


def _timing(folder: Path, source: dict) -> dict:
    """a: S but event 5, selects all but 45; b: 0-39 S, selects 0-59. Pairs: 39 SS, 20 mixed."""
    jobs = _job(folder, source, {"a": [5], "b": list(range(40, 70))})
    generator = np.random.default_rng(1)
    at_a, at_b = [event for event in range(70) if event != 45], list(range(60))
    truth = generator.uniform(0, 1e-9, 70)
    t_a = truth[at_a] + generator.normal(0, 10e-12, len(at_a))
    t_b = np.concatenate(
        [
            truth[:40] + generator.normal(0, 10e-12, 40),
            generator.uniform(-40e-9, 40e-9, 20),
        ]
    )
    return pair_timing(
        jobs,
        {"a": _times(at_a, t_a), "b": _times(at_b, t_b)},
        AMPLITUDES,
        folder / "plots",
    )


# Deliberate changes, each red: q of uncorrelated samples (rho 0); the false
# hits observed counted without the other position selected; the B of the
# coincidence without the pairs whose reference (a) is B.
def test_the_pairs_split_into_s_and_b_and_their_rates_add_up(tmp_path: Path) -> None:
    timing = _timing(tmp_path, SR90)

    assert timing["a"] == {"signal": 58, "noise_only": 1} and timing["b"] == {"signal": 40, "noise_only": 19}
    pair = timing["differences"]["a-b"]
    assert pair["S"]["CFD50"]["events"] == 39 and pair["S+B"]["CFD50"]["events"] == 59
    assert pair["B"]["CFD50"]["events"] == 20 and pair["B"]["CFD50"]["sigma"] > 1e-9
    z = LEVEL_V / SIGMA_V
    crossing = norm.cdf(z) - multivariate_normal.cdf([z, z], cov=[[1, CORRELATION], [CORRELATION, 1]], abseps=1e-12, releps=1e-12)
    hits = timing["false_hits"]["b"]
    # events 40-69 but 45, which a did not select; of them b selected 40-59
    assert (hits["candidates"], hits["observed"]) == (29, 19)
    assert hits["rate_hz"] == pytest.approx(
        -np.expm1(-(COUNT - 1) * crossing) / (COUNT * PERIOD_S), rel=1e-4
    )
    assert hits["expected"] == pytest.approx(
        29 * -np.expm1(-(COUNT - 1) * crossing), rel=1e-4
    )
    assert (
        timing["false_hits"]["a"]["candidates"],
        timing["false_hits"]["a"]["observed"],
    ) == (1, 1)
    rates = timing["event_rates"]
    per_event = 2 * 3.7e7 * (1 - np.cos(np.radians(15))) / 2 / GENERATED
    assert rates["recorded_hz"] == pytest.approx(70 * per_event, rel=1e-9)
    assert rates["positions"]["b"]["S_hz"] == pytest.approx(40 * per_event, rel=1e-9)
    both = rates["coincidence"]
    noise_hz = (-np.expm1(-(COUNT - 1) * crossing)) ** 2 / (COUNT * PERIOD_S)
    assert both["noise_and_noise_hz"] == pytest.approx(noise_hz, rel=1e-4)
    assert (both["S_hz"], both["B_hz"]) == pytest.approx((39 * per_event, 20 * per_event + noise_hz), rel=1e-4)
    assert (tmp_path / "plots" / "pair_time_difference_a_b.png").exists()


def test_a_source_without_an_activity_still_has_its_pairs(tmp_path: Path) -> None:
    timing = _timing(tmp_path, AM241)

    assert list(timing["event_rates"]) == ["error"]
    assert timing["differences"]["a-b"]["S"]["CFD50"]["events"] == 39
    assert timing["false_hits"]["b"]["observed"] == 19
    assert event_rates(1.0, 0, {"a": 0}, 0, 0, {"a": 0.0}, 0.0)["positions"]["a"]["noise_share"] is None


# Deliberate changes, each red: the smallest sets of the logic summed (any
# counts the window of both twice); a window W used without the cap of the
# window length L; the positions outside the logic left out.
def test_noise_coincidences_count_each_window_once() -> None:
    names = ["ref", "dut", "c"]
    either = noise_coincidence_rate(
        parse_require("ref OR dut", names), {"ref": 0.1, "dut": 0.2}, {"ref": 0.3, "dut": 0.4}, 1.0, None
    )
    # ref alone 0.1 (0.4 - 0.2), dut alone (0.3 - 0.1) 0.2, both 0.1 0.2: once
    assert either == pytest.approx(0.08, rel=1e-12)
    two = noise_coincidence_rate(
        parse_require("AT_LEAST(2: ref, dut, c)", names),
        {"ref": 0.1, "dut": 0.2, "c": 0.3},
        dict.fromkeys(names, 0.5),
        1.0,
        None,
    )
    assert two == pytest.approx(0.1 * 0.2 * 0.2 + 0.1 * 0.3 * 0.3 + 0.2 * 0.3 * 0.4 + 0.1 * 0.2 * 0.3, rel=1e-12)
    assert noise_coincidence_rate(parse_require("ref", names), {"ref": 0.1}, {"ref": 0.3, "dut": 0.2}, 1.0, None) == pytest.approx(0.02)
    # AT_LEAST(2) of four in a window W < L: no single smallest set,
    # refused naming the first three slots by name, the first such set
    four = ["d", "c", "b", "a"]
    with pytest.raises(
        ValueError, match=r"\['a', 'b', 'c'\] has more than one smallest set"
    ):
        noise_coincidence_rate(
            parse_require("AT_LEAST(2: d, c, b, a)", four),
            dict.fromkeys(four, 0.1),
            dict.fromkeys(four, 0.5),
            1.0,
            0.5,
        )

    # two positions of 1 kHz in windows of 100 ns: r1 r2 L once per window
    length, chance = 1e-7, 1e-4
    both = parse_require("all", ["ref", "dut"])

    def rate(window_s):
        return noise_coincidence_rate(both, {"ref": chance, "dut": chance}, {"ref": chance, "dut": chance}, length, window_s)

    assert rate(None) == pytest.approx(0.1, rel=1e-12)
    assert [rate(window) for window in (1e-7, 2e-7, 1e-6)] == pytest.approx([0.1] * 3, rel=1e-12)
    assert rate(1e-10) == pytest.approx(2 * 1e-10 * 1e3 * 1e3, rel=1e-3)


# Deliberate change, red: a window W >= L refused for its several smallest
# sets, though every first crossing of a window of length L lies within W.
@pytest.mark.parametrize("require", ["AT_LEAST(2: ref, dut, c)", "(ref AND dut) OR (dut AND c) OR (ref AND c)"])
def test_a_coincidence_window_as_long_as_the_window_holds_every_crossing(require: str) -> None:
    names = ["ref", "dut", "c"]
    logic = parse_require(require, names)
    opened, selected = {"ref": 0.1, "dut": 0.2, "c": 0.3}, dict.fromkeys(names, 0.5)

    def rate(window_s):
        return noise_coincidence_rate(logic, opened, selected, 1.0, window_s)

    assert rate(None) == pytest.approx(0.043, rel=1e-12)
    assert rate(1.0) == rate(None)
    assert rate(2.0) == rate(None)
    with pytest.raises(ValueError, match="more than one smallest set"):
        rate(0.5)


# Deliberate change, red: the sets that make the logic true found by going
# through all 2^24 - 1 subsets of the slots (16 slots alone take about 1 s).
def test_the_chance_coincidence_of_many_slots_needs_no_subsets() -> None:
    names = [f"s{index}" for index in range(24)]
    opened = {name: 0.1 + 0.01 * index for index, name in enumerate(names)}
    selected = {name: 0.5 + 0.01 * index for index, name in enumerate(names)}

    def late(*_):
        raise TimeoutError("the chance coincidence of 24 slots took more than 1 s")

    signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 1.0)
    try:
        every = noise_coincidence_rate(parse_require("all", names), opened, selected, 1.0, 1e-3)
        one = noise_coincidence_rate(parse_require("any", names), opened, selected, 1.0, 1e-3)
        none_left = noise_coincidence_rate(
            parse_require(f"AT_LEAST(24: {', '.join(names)})", names), opened, selected, 1.0, None
        )
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
    # all 24 open the window, their first crossings within 1e-3 of it
    x = 1e-3
    # rates of 1e-85 and 1e-17: abs=0, or the default 1e-12 would pass 0
    assert every == pytest.approx(
        np.prod(list(opened.values())) * (24 * x**23 - 23 * x**24), rel=1e-12, abs=0
    )
    # any: every window but those where no slot opens it
    assert one == pytest.approx(
        np.prod(list(selected.values())) - np.prod([selected[name] - opened[name] for name in names]), rel=1e-12
    )
    assert none_left == pytest.approx(np.prod(list(opened.values())), rel=1e-12, abs=0)


# Deliberate change, red: the rates and chances of the jobs averaged before
# they are multiplied.
@pytest.mark.parametrize("require", ["a", "all"])
def test_jobs_whose_noise_never_meets_make_no_chance_coincidence(tmp_path: Path, require: str) -> None:
    jobs = [job for index in range(2) for job in _job(tmp_path / str(index), SR90, {"a": [], "b": []})]
    for index, quiet in enumerate("ba"):
        with h5py.File(tmp_path / str(index) / "nodes" / "digitizer" / quiet / f"digitizer.{quiet}.h5", "a") as file:
            file.attrs["noise_rms_V"] = [1e-9]
        (tmp_path / str(index) / "nodes" / "trigger" / "t").mkdir(parents=True)
        for position in "ab":
            with h5py.File(tmp_path / str(index) / "nodes" / "trigger" / "t" / f"trigger.{position}.h5", "w") as file:
                file.attrs.update(
                    mode="coincidence",
                    require=require,
                    slope="rising",
                    level_V=LEVEL_V,
                    coincidence_window_s=1e-7,
                )
    jobs = [
        (folder, {k: v for k, v in nodes.items() if not k.startswith("trigger.")} | {"trigger": "t"})
        for folder, nodes in jobs
    ]
    generator = np.random.default_rng(3)
    times = {
        position: {
            key: np.concatenate(values)
            for key, values in zip(
                _times([], []),
                zip(*(_times(range(70), generator.normal(0, 1e-11, 70), job).values() for job in range(2))),
            )
        }
        for position in "ab"
    }

    timing = pair_timing(jobs, times, AMPLITUDES, tmp_path / "plots")

    assert timing["false_hits"]["a"]["rate_hz"] > 1e5
    assert timing["event_rates"]["coincidence"]["noise_and_noise_hz"] == 0.0


def _expected(level: float, spectrum: tuple, candidates: int) -> tuple[float, float]:
    """The false hits expected in `candidates` windows of COUNT samples of
    noise of `spectrum` triggered at `level` [V], and the rate [Hz] of one."""
    sigma, correlation, period = spectrum
    z = level / sigma
    crossing = norm.cdf(z) - multivariate_normal.cdf(
        [z, z], cov=[[1, correlation], [correlation, 1]], abseps=1e-12, releps=1e-12
    )
    one = -np.expm1(-(COUNT - 1) * crossing)
    return candidates * one, one / (COUNT * period)


def test_each_job_rates_its_false_hits_at_its_own_level(tmp_path: Path) -> None:
    """Two jobs of one point, b triggered at 3 and at 4 sigma; a is S in every event, b in 0-39."""
    jobs = [
        job
        for index, level in enumerate((LEVEL_V, 4 * SIGMA_V))
        for job in _job(
            tmp_path / str(index),
            SR90,
            {"a": [], "b": list(range(40, 70))},
            level=level,
        )
    ]
    times: dict = {position: {} for position in "ab"}
    generator = np.random.default_rng(2)
    for job in range(2):
        for position in "ab":
            part = _times(range(70), generator.normal(0, 10e-12, 70), job)
            times[position] = {
                key: np.concatenate([times[position].get(key, []), value])
                for key, value in part.items()
            }

    hits = pair_timing(jobs, times, AMPLITUDES, tmp_path / "plots")["false_hits"]["b"]

    spectrum = (SIGMA_V, CORRELATION, PERIOD_S)
    (low, low_hz), (high, high_hz) = _expected(LEVEL_V, spectrum, 30), _expected(4 * SIGMA_V, spectrum, 30)
    assert hits["level_V"] == {"0": LEVEL_V, "1": 4 * SIGMA_V}
    assert hits["expected"] == pytest.approx(low + high, rel=1e-4)
    assert hits["rate_hz"] == pytest.approx((low_hz + high_hz) / 2, rel=1e-4)


def _coincidence_trigger(jobs: list, level: float) -> list:
    """The jobs of `_job` triggered instead by one coincidence of a and b at
    `level` [V], rising, in a window of 100 ns: the trigger node t."""
    for folder, _ in jobs:
        (folder / "nodes" / "trigger" / "t").mkdir(parents=True)
        for position in "ab":
            with h5py.File(folder / "nodes" / "trigger" / "t" / f"trigger.{position}.h5", "w") as file:
                file.attrs.update(
                    mode="coincidence", require="all", slope="rising", level_V=level, coincidence_window_s=1e-7
                )
    return [
        (folder, {k: v for k, v in nodes.items() if not k.startswith("trigger.")} | {"trigger": "t"})
        for folder, nodes in jobs
    ]


# Deliberate changes, each red: the level of the last job read for every job;
# that level read for the coincidence trigger only.
@pytest.mark.parametrize("mode", ["edge", "coincidence"])
def test_the_noise_coincidences_of_each_job_are_at_its_own_level(tmp_path: Path, mode: str) -> None:
    """Job 0: 70 windows at a and b triggered at 8 mV, job 1: 40 at a and 30
    at b at 10 mV, both of a noise of 3 mV; b missed in 40-69 and 20-29. The
    point gives what each job gives alone, the false hits expected added, the
    rates weighted by the windows of each job (70 + 70 and 40 + 30 at the two
    positions; those of a alone or b alone weigh the jobs otherwise). Each
    position triggers on its own edge, or both on one coincidence."""
    spectrum = (3e-3, CORRELATION, PERIOD_S)
    plan = [
        (8e-3, {"a": 70, "b": 70}, list(range(40, 70))),
        (10e-3, {"a": 40, "b": 30}, list(range(20, 30))),
    ]

    def times_of(counts):
        times: dict = {position: {} for position in "ab"}
        for job, rows in enumerate(counts):
            for position, count in rows.items():
                part = _times(range(count), np.random.default_rng(job).normal(0, 10e-12, count), job)
                times[position] = {
                    key: np.concatenate([times[position].get(key, []), value]) for key, value in part.items()
                }
        return times

    jobs = [
        _job(tmp_path / str(index), SR90, {"a": [], "b": missed}, events=events, spectrum=spectrum, level=level)
        for index, (level, events, missed) in enumerate(plan)
    ]
    if mode == "coincidence":
        jobs = [_coincidence_trigger(job, level) for job, (level, _, _) in zip(jobs, plan)]
    alone = [
        pair_timing(job, times_of([events]), AMPLITUDES, tmp_path / f"plots{index}")
        for index, (job, (_, events, _)) in enumerate(zip(jobs, plan))
    ]
    both = pair_timing(
        jobs[0] + jobs[1],
        times_of([events for _, events, _ in plan]),
        AMPLITUDES,
        tmp_path / "plots",
    )

    rates = [timing["event_rates"]["coincidence"]["noise_and_noise_hz"] for timing in alone]
    hits = [timing["false_hits"]["b"] for timing in alone]
    # the higher level opens fewer windows of noise alone
    assert rates[1] < 0.5 * rates[0]
    assert both["event_rates"]["coincidence"]["noise_and_noise_hz"] == pytest.approx(
        (140 * rates[0] + 70 * rates[1]) / 210, rel=1e-12
    )
    assert both["false_hits"]["b"]["level_V"] == {"0": 8e-3, "1": 10e-3}
    assert both["false_hits"]["b"]["expected"] == pytest.approx(hits[0]["expected"] + hits[1]["expected"], rel=1e-12)
    assert both["false_hits"]["b"]["rate_hz"] == pytest.approx(
        (70 * hits[0]["rate_hz"] + 30 * hits[1]["rate_hz"]) / 100, rel=1e-12
    )


# Deliberate changes, each red: the spectrum of one job for all jobs; the
# rate of each job weighted alike instead of by the windows it wrote.
def test_each_job_rates_its_false_hits_by_its_own_spectrum_and_windows(tmp_path: Path) -> None:
    """Job 0: 70 windows, b missed in 40-69; job 1: 40 windows of a noise
    1.5 times as large, less correlated and sampled half as often, b missed in 20-39."""
    other = (1.5 * SIGMA_V, 0.2, 2 * PERIOD_S)
    jobs = _job(tmp_path / "0", SR90, {"a": [], "b": list(range(40, 70))}) + _job(
        tmp_path / "1", SR90, {"a": [], "b": list(range(20, 40))}, events=40, spectrum=other
    )
    times: dict = {position: {} for position in "ab"}
    generator = np.random.default_rng(3)
    for job, count in enumerate((70, 40)):
        for position in "ab":
            part = _times(range(count), generator.normal(0, 10e-12, count), job)
            times[position] = {
                key: np.concatenate([times[position].get(key, []), value])
                for key, value in part.items()
            }

    hits = pair_timing(jobs, times, AMPLITUDES, tmp_path / "plots")["false_hits"]["b"]

    (first, first_hz), (second, second_hz) = (
        _expected(LEVEL_V, (SIGMA_V, CORRELATION, PERIOD_S), 30),
        _expected(LEVEL_V, other, 20),
    )
    assert (hits["candidates"], hits["observed"]) == (50, 50)
    assert hits["expected"] == pytest.approx(first + second, rel=1e-4)
    assert hits["rate_hz"] == pytest.approx((70 * first_hz + 40 * second_hz) / 110, rel=1e-4)


# Deliberate change: the correlation of the first window length for every
# window.
def test_each_window_takes_the_correlation_of_its_length(tmp_path: Path) -> None:
    """b: events 0-39 in windows of COUNT samples, of correlation 0.5; 40-69,
    which b missed, in windows of half as many, of correlation 0.2."""
    jobs = _job(tmp_path, SR90, {"a": [], "b": list(range(40, 70))})
    with h5py.File(tmp_path / "nodes" / "digitizer" / "b" / "digitizer.b.h5", "a") as file:
        file["count"][40:] = COUNT // 2
        file.attrs["noise_count"], file.attrs["noise_correlation"] = (
            [COUNT // 2, COUNT],
            [[0.2], [CORRELATION]],
        )
        file.attrs["noise_baseline_rms_V"] = [[0.0], [0.0]]
    times = {
        position: _times(range(70), np.random.default_rng(4).normal(0, 10e-12, 70))
        for position in "ab"
    }

    hits = pair_timing(jobs, times, AMPLITUDES, tmp_path / "plots")["false_hits"]["b"]

    z = LEVEL_V / SIGMA_V
    long, short = (
        norm.cdf(z)
        - multivariate_normal.cdf(
            [z, z], cov=[[1, rho], [rho, 1]], abseps=1e-12, releps=1e-12
        )
        for rho in (CORRELATION, 0.2)
    )
    long, short = -np.expm1(-(COUNT - 1) * long), -np.expm1(-(COUNT // 2 - 1) * short)
    assert hits["expected"] == pytest.approx(30 * short, rel=1e-4)
    assert hits["rate_hz"] == pytest.approx(
        (40 * long / COUNT + 30 * short / (COUNT // 2)) / 70 / PERIOD_S, rel=1e-4
    )


# Deliberate change: the levels of the jobs that drew noise listed in job
# order, without the job they are of.
def test_the_level_of_a_job_is_named_by_the_job_when_another_drew_no_noise(tmp_path: Path) -> None:
    """Job 0 drew no noise at b, job 1 did, at 4 sigma; b missed 40-69 in both."""
    jobs = _job(
        tmp_path / "0", SR90, {"a": [], "b": list(range(40, 70))}, spectrum=None
    ) + _job(
        tmp_path / "1", SR90, {"a": [], "b": list(range(40, 70))}, level=4 * SIGMA_V
    )
    times: dict = {position: {} for position in "ab"}
    for job in range(2):
        for position in "ab":
            part = _times(
                range(70), np.random.default_rng(job).normal(0, 10e-12, 70), job
            )
            times[position] = {
                key: np.concatenate([times[position].get(key, []), value])
                for key, value in part.items()
            }

    hits = json.loads(
        json.dumps(
            pair_timing(jobs, times, AMPLITUDES, tmp_path / "plots")["false_hits"]["b"]
        )
    )

    assert hits["level_V"] == {"1": 4 * SIGMA_V}


# Deliberate change: the B outside the 8 sigma of S left out of the legend.
def test_the_pair_figure_tells_the_b_it_cannot_show(tmp_path: Path, monkeypatch) -> None:
    from raser.core.analysis import plots

    legends: list[str] = []
    monkeypatch.setattr(plots.figures, "save", lambda figure, folder, name: legends.extend(
        text.get_text() for axis in figure.axes if axis.get_legend() for text in axis.get_legend().get_texts()
    ))
    s = np.random.default_rng(2).normal(0, 166e-12, 100)
    values = np.concatenate([s, [10e-9, 20e-9, 30e-9]])
    width = {"mean": 0.0, "sigma": 166e-12, "window": (-332e-12, 332e-12), "window_events": 95}
    plots.draw_pair_differences("a-b", {"CFD50": values}, np.arange(103) < 100, {"S": {"CFD50": width}}, tmp_path)
    assert "B 3, 3 outside" in legends and "S+B 103, 3 outside" in legends


# Deliberate change: the axis of a pair whose S has no width 8 ps wide around
# the median, whatever the spread of the values.
def test_the_pair_figure_of_no_s_spans_the_values(tmp_path: Path, monkeypatch) -> None:
    from raser.core.analysis import plots

    legends: list[str] = []
    monkeypatch.setattr(plots.figures, "save", lambda figure, folder, name: legends.extend(
        text.get_text() for axis in figure.axes if axis.get_legend() for text in axis.get_legend().get_texts()
    ))
    values = np.random.default_rng(5).uniform(-40e-9, 40e-9, 30)
    plots.draw_pair_differences("a-b", {"CFD50": values}, np.zeros(30, dtype=bool), {"S": {"CFD50": {"events": 0, "error": "none"}}}, tmp_path)
    assert "B 30, 0 outside" in legends and "S+B 30, 0 outside" in legends


def _set(path: Path, **attrs) -> None:
    with h5py.File(path, "a") as file:
        for key, value in attrs.items():
            if value is None:
                del file.attrs[key]
            else:
                file.attrs[key] = value


# Deliberate changes, each red: the attributes of an ideal digitizer left
# unchecked; the source of an all trigger left unchecked; the channel of the
# source cut by its first two characters, without its range.
@pytest.mark.parametrize(
    "stage, attrs, message",
    [
        ("digitizer", {"lsb_V": None}, "no attribute lsb_V"),
        ("digitizer", {"offset_V": 0.0}, "not 0, NaN, NaN"),
        ("trigger", {"mode": "all", "source": None, "slope": None, "level_V": None}, "no attribute source"),
        ("trigger", {"mode": "all", "source": "CH1", "slope": None, "level_V": None}, "all trigger with the source"),
        ("trigger", {"source": "CH0"}, "CH<n>"),
        ("trigger", {"source": "CH2"}, "source CH2 of 1 electrodes"),
    ],
)
def test_a_false_hit_is_not_computed_from_files_that_do_not_say_what_it_needs(
    tmp_path: Path, stage: str, attrs: dict, message: str
) -> None:
    jobs = _job(tmp_path, SR90, {"a": [5], "b": [6]})
    _set(tmp_path / "nodes" / stage / "a" / f"{stage}.a.h5", **attrs)
    with pytest.raises(ValueError, match=message):
        pair_timing(jobs, {"a": _times([0], np.zeros(1)), "b": _times([0], np.zeros(1))}, AMPLITUDES, tmp_path / "plots")


def test_an_all_trigger_without_slope_or_level_makes_no_false_hit(tmp_path: Path) -> None:
    jobs = _job(tmp_path, SR90, {"a": [5], "b": [6]})
    for position in "ab":
        _set(tmp_path / "nodes" / "trigger" / position / f"trigger.{position}.h5", mode="all", source="", slope=None, level_V=None)
    result = pair_timing(jobs, {"a": _times([0], np.zeros(1)), "b": _times([0], np.zeros(1))}, AMPLITUDES, tmp_path / "plots")
    assert all(result["false_hits"][position]["rate_hz"] == 0.0 for position in "ab")
