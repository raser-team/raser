"""Which readout nodes of a job hold the circuit figures of its front end."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from raser.core.readout import draw_chain
from raser.core.readout.circuit import named_chain
from raser.stages import readout

CHAIN = "Termination50"


@pytest.fixture
def drawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """The schematic and the impulse responses as files that say what they
    were drawn for, with no ngspice: (figure, plots folder) of every drawing."""
    monkeypatch.chdir(tmp_path)  # no ./afe/<chain>/nodes to read figures from
    calls: list[tuple[str, str]] = []

    def schematic(chain_name, plots_dir, **kwargs):
        calls.append(("schematic", Path(plots_dir).parent.name))
        Path(plots_dir).mkdir(parents=True, exist_ok=True)
        for name in draw_chain.chain_figures("schematic"):
            (Path(plots_dir) / name).write_text(chain_name, encoding="utf-8")

    def impulse_responses(chain_name, plots_dir, det_name, capacitance_pf, **kwargs):
        calls.append(("impulse_response", Path(plots_dir).parent.name))
        Path(plots_dir).mkdir(parents=True, exist_ok=True)
        for name in draw_chain.chain_figures("impulse_response", det_name):
            (Path(plots_dir) / name).write_text(
                f"{chain_name} on {det_name} of {capacitance_pf:.6g} pF",
                encoding="utf-8",
            )

    monkeypatch.setattr(draw_chain, "schematic", schematic)
    monkeypatch.setattr(draw_chain, "impulse_responses", impulse_responses)
    return calls


def _draw(
    tmp_path: Path,
    node: str,
    job_cache,
    farad: float = 5.0e-12,
    det_name: str = "NJU-PiN",
) -> Path:
    plots = tmp_path / node / "plots"
    kwargs = {} if job_cache is None else {"_job_cache": job_cache}
    device = SimpleNamespace(det_name=det_name, device_dict={})
    readout._draw_runtime_circuit_plots(
        kwargs, device, CHAIN, named_chain(CHAIN), None, farad, None, None, plots
    )
    return plots


def test_pads_of_one_front_end_leave_one_set_of_circuit_figures(
    tmp_path: Path, drawn
) -> None:
    """24 pads of a job on one chain, device and capacitance have one impulse
    response: the first pad's node holds the figures, the other 23 hold none."""
    job_cache: dict[object, object] = {}
    pads = [f"pad_{i:02d}" for i in range(24)]
    for pad in pads:
        _draw(tmp_path, pad, job_cache)

    assert [pad for pad in pads if (tmp_path / pad / "plots").exists()] == ["pad_00"]
    assert sorted(p.name for p in (tmp_path / "pad_00" / "plots").iterdir()) == sorted(
        draw_chain.chain_figures("schematic")
        + draw_chain.chain_figures("impulse_response", "NJU-PiN")
    )
    assert drawn == [("schematic", "pad_00"), ("impulse_response", "pad_00")]


def test_a_pad_of_another_capacitance_or_device_has_its_own_figures(
    tmp_path: Path, drawn
) -> None:
    """The loaded impulse response follows the capacitance and the device: a
    pad that differs in either is not the same response and is drawn."""
    job_cache: dict[object, object] = {}
    first = _draw(tmp_path, "pad_00", job_cache)
    other_c = _draw(tmp_path, "pad_01", job_cache, farad=7.0e-12)
    other_device = _draw(tmp_path, "pad_02", job_cache, det_name="HPK-Si-PiN")
    _draw(tmp_path, "pad_03", job_cache, farad=7.0e-12)

    assert (
        (first / "impulse_response_NJU-PiN.png")
        .read_text(encoding="utf-8")
        .endswith("of 5 pF")
    )
    assert (
        (other_c / "impulse_response_NJU-PiN.png")
        .read_text(encoding="utf-8")
        .endswith("of 7 pF")
    )
    assert (other_device / "impulse_response_HPK-Si-PiN.png").is_file()
    assert not (tmp_path / "pad_03" / "plots").exists()  # as pad_01


def test_each_job_and_a_slice_without_a_job_draw_their_own_figures(
    tmp_path: Path, drawn
) -> None:
    """What a job drew is known within that job only: another job, and a
    slice run with no job around it, write the figures into their node."""
    _draw(tmp_path, "job0_pad", {})
    _draw(tmp_path, "job1_pad", {})
    _draw(tmp_path, "alone_a", None)
    _draw(tmp_path, "alone_b", None)

    for node in ("job0_pad", "job1_pad", "alone_a", "alone_b"):
        assert (tmp_path / node / "plots" / "schematic.png").is_file()
        assert (tmp_path / node / "plots" / "impulse_response_NJU-PiN.png").is_file()
