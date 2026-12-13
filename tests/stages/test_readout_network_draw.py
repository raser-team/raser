import json
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from raser.cli.raser import build_parser
from raser.cli.raser import main
from raser.core.device.build_device import Detector
from raser.core.device.build_device import device_file
from raser.core.field.assets import field_pickle_path
from raser.lifecycle import nodes
from raser.stages import chain
from raser.stages import field
from raser.stages import readout
from raser.supports import paths

DT_S = readout.NETWORK_DT_S
BINS = readout.NETWORK_BINS


def _strip_device():
    """A strip device with 20 RC cells of 10 um on 200 by 1000 um, two strips
    of three cells each and 1 kOhm a square."""
    content = json.loads(device_file("SiC_DC-RSD_strip").read_text(encoding="utf-8"))
    content.update(
        {
            "read_ele_num": 20,
            "read_out_contact": [{"x_span": 0, "y_span": 0, "name": "node"}],
            "p_x": 10,
            "l_x": 200,
            "l_y": 1000,
            "capacitance_pF": 0.0123,
            "resistive_layer": {
                "sheet_resistance": 1000.0,
                "strips": {"left": [1, 3], "right": [16, 18]},
            },
        }
    )
    return content


def _lbnl_device():
    return json.loads(device_file("LBNL-SiC-AC-LGAD").read_text(encoding="utf-8"))


def _fake_response(my_d, circuit, chain, points_um, dt=DT_S, bins=BINS, charge=1e-15):
    """Unit output of every read-out in the first bin, for a fast node test."""
    voltage = np.zeros((len(points_um), len(circuit.outputs), bins), dtype=np.float64)
    voltage[:, :, 0] = 1e-3
    return voltage


def _network(kwargs, monkeypatch, project, field_dir):
    (project / "device.json").write_text(json.dumps(_strip_device()))
    monkeypatch.setattr(readout, "folder_of", lambda _: field_dir)
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, None, None))
    monkeypatch.setattr(readout, "impulse_response", _fake_response)
    kwargs["target"] = str(project)
    kwargs.setdefault("set", ["readout.amplifier=Termination50"])
    return readout.draw_network(kwargs)


def test_the_short_readout_command_takes_draw_network_at_and_set(monkeypatch, tmp_path):
    seen = []

    def draw(kwargs):
        seen.append(kwargs)
        return tmp_path

    monkeypatch.setattr(readout, "draw_network", draw)

    assert (
        main(
            [
                "rdo",
                "--draw",
                "network",
                "LBNL-SiC-AC-LGAD",
                "--at",
                "250,500",
                "--set",
                "readout.amplifier=Termination50",
            ]
        )
        == 0
    )

    assert len(seen) == 1
    assert seen[0]["target"] == "LBNL-SiC-AC-LGAD"
    assert seen[0]["draw"] == "network"
    assert seen[0]["at"] == "250,500"
    assert seen[0]["set"] == ["readout.amplifier=Termination50"]


def test_at_without_draw_network_is_refused():
    with pytest.raises(SystemExit, match="--at can only be used with --draw network"):
        main(["rdo", "--at", "250,500", "LBNL-SiC-AC-LGAD"])


def test_set_without_draw_network_is_refused():
    with pytest.raises(SystemExit, match="--set can only be used with --draw network"):
        main(["rdo", "LBNL-SiC-AC-LGAD", "--set", "readout.amplifier=Termination50"])


def test_an_object_readout_cannot_draw_is_refused():
    with pytest.raises(SystemExit) as exc_info:
        main(["rdo", "--draw", "unsupported", "LBNL-SiC-AC-LGAD"])
    assert exc_info.value.code == 2


@pytest.mark.parametrize(
    "extra",
    [
        ["-b"],
        ["--dry-run"],
        ["-s", "2"],
        ["--seed", "1"],
        ["-mem", "2"],
    ],
)
def test_chain_run_options_are_refused_by_draw_network(extra):
    with pytest.raises(SystemExit, match="--draw network does not take"):
        main(["rdo", "--draw", "network", "LBNL-SiC-AC-LGAD", *extra])


@pytest.mark.parametrize(
    "extra",
    [
        ["--scan", "readout.sheet_resistance=500,1000"],
        ["--same-seeds"],
    ],
)
def test_removed_chain_options_are_refused_by_argument_parsing(extra, capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["rdo", "--draw", "network", "LBNL-SiC-AC-LGAD", *extra])
    assert exc_info.value.code == 2
    assert f"unrecognized arguments: {extra[0]}" in capsys.readouterr().err


def test_experiment_folder_uses_its_own_project_not_work_root(tmp_path, monkeypatch):
    # Even if RASER_WORK_PATH holds a project for the same device, an explicit
    # experiment folder must look for its field and write its network node
    # under its own project (folder.parents[len(workflow) - 1]).
    work = tmp_path / "work"
    (work / "SiC_DC-RSD_strip").mkdir(parents=True)
    monkeypatch.setenv("RASER_WORK_PATH", str(work))

    custom_project = tmp_path / "custom_project"
    experiment = custom_project / "signal"
    experiment.mkdir(parents=True)
    dev_dir = custom_project / "components" / "device"
    dev_dir.mkdir(parents=True)
    (dev_dir / "SiC_DC-RSD_strip.json").write_text(json.dumps(_strip_device()))
    (experiment / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "SiC_DC-RSD_strip",
                "readout": {
                    "amplifier": {
                        "name": "Termination50",
                        "Termination50": {"R1": 75.0},
                    }
                },
            }
        )
    )
    field_dir = custom_project / "field" / "nodes" / "f1"
    field_dir.mkdir(parents=True)
    seen_chains = []

    def capture(my_d, circuit, chain, points_um, **kw):
        seen_chains.append(chain)
        return _fake_response(my_d, circuit, chain, points_um, **kw)

    monkeypatch.setattr(readout, "folder_of", lambda _: field_dir)
    monkeypatch.setattr(readout, "field_circuit", lambda *_: (None, None, None))
    monkeypatch.setattr(readout, "impulse_response", capture)

    assert main(["rdo", "--draw", "network", str(experiment), "--at", "75"]) == 0

    assert not (work / "SiC_DC-RSD_strip" / "network").exists()
    (node,) = [p for p in (custom_project / "network").iterdir() if p.is_dir()]
    assert (node / "network.h5").is_file()
    # Config element override on the final load (addressed by .cir stem) applied!
    assert seen_chains[0]["load"]["elements"]["R1"]["ohm"] == pytest.approx(75.0)


def test_field_device_override_in_config_is_refused(tmp_path):
    project = tmp_path / "proj"
    experiment = project / "signal"
    experiment.mkdir(parents=True)
    (project / "device.json").write_text(json.dumps(_strip_device()))
    (experiment / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "SiC_DC-RSD_strip",
                "field": {"device": {"temperature": 250.0}},
                "readout": {"amplifier": "Termination50"},
            }
        )
    )

    with pytest.raises(ValueError, match="field.device"):
        main(["rdo", "--draw", "network", str(experiment)])


def test_draw_network_of_a_device_without_a_resistive_layer_is_refused(tmp_path):
    experiment = tmp_path / "signal"
    experiment.mkdir()
    (experiment / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": "HPK-Si-PiN",
                "readout": {"amplifier": "Termination50"},
            }
        )
    )

    with pytest.raises(ValueError, match="no resistive_layer"):
        main(["readout", "--draw", "network", str(experiment)])


@pytest.mark.parametrize("spec", ["bad", "1,2,3", "1,,2", "nan,5", "inf,5"])
def test_an_impulse_point_that_is_not_one_or_two_finite_numbers_is_refused(
    spec, tmp_path
):
    device = tmp_path / "device.json"
    device.write_text(json.dumps(_lbnl_device()))

    with pytest.raises(ValueError, match="--at"):
        main(
            [
                "rdo",
                "--draw",
                "network",
                str(device),
                "--at",
                spec,
                "--set",
                "readout.amplifier=Termination50",
            ]
        )


def test_an_impulse_point_off_the_rc_cells_is_refused(tmp_path):
    device = tmp_path / "device.json"
    device.write_text(json.dumps(_lbnl_device()))

    with pytest.raises(ValueError, match="RC nodes of the layer"):
        main(
            [
                "rdo",
                "--draw",
                "network",
                str(device),
                "--at",
                "5000,500",
                "--set",
                "readout.amplifier=Termination50",
            ]
        )


def test_scan_mode_writes_the_network_node_and_its_figures(
    tmp_path, monkeypatch, capsys
):
    project = tmp_path / "project"
    project.mkdir()
    field = tmp_path / "field-node"

    node = _network({}, monkeypatch, project, field)

    assert node.parent == project / "network"
    with h5py.File(str(node / "network.h5"), "r") as file:
        assert file.attrs["dt"] == pytest.approx(DT_S)
        assert file.attrs["charge"] == pytest.approx(1e-15)
        assert list(file.attrs["electrodes"]) == ["left", "right"]
        values = json.loads(file.attrs["device_circuit"])
        assert values["sheet_resistance"]["ohm"] == pytest.approx(1000.0)
        assert file["point"].shape == (20, 2)
        assert file["voltage"].shape == (20, 2, BINS)
        assert file["point"].dtype == np.float64
        assert file["voltage"].dtype == np.float64
    record = json.loads((node / "node.json").read_text())
    assert record["state"] == "done"
    assert record["stage"] == "network"
    assert record["notes"] == {"mode": "scan", "points": 20}
    assert record["inputs"]["mode"] == "scan"
    assert record["inputs"]["dt"] == pytest.approx(DT_S)
    assert record["inputs"]["bins"] == BINS
    assert record["inputs"]["charge"] == pytest.approx(1e-15)
    plots = node / "plots"
    for name in (
        "network_layout.png",
        "network_sharing.png",
        "network_waveforms.png",
        "network_schematic.png",
    ):
        assert (plots / name).is_file()
        assert (plots / name).stat().st_size > 0
    assert (plots / "network_layout.pdf").is_file()
    assert (plots / "network_sharing.pdf").is_file()
    assert (plots / "network_waveforms.pdf").is_file()

    again = _network({}, monkeypatch, project, field)
    assert again == node
    assert "reusing its node" in capsys.readouterr().out


def test_point_mode_writes_no_sharing_figure(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()

    node = _network({"at": "75,500"}, monkeypatch, project, tmp_path / "field-node")

    with h5py.File(str(node / "network.h5"), "r") as file:
        assert file["point"].shape == (1, 2)
        assert file["voltage"].shape == (1, 2, BINS)
        np.testing.assert_allclose(file["point"][0], [75.0, 500.0])
    record = json.loads((node / "node.json").read_text())
    assert record["notes"] == {"mode": "point", "points": 1}
    plots = node / "plots"
    assert (plots / "network_layout.png").is_file()
    assert (plots / "network_waveforms.png").is_file()
    assert not (plots / "network_sharing.png").exists()


@pytest.mark.ngspice
def test_a_real_strip_device_draws_a_network_of_one_real_impulse(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    device = _strip_device()
    (project / "device.json").write_text(json.dumps(device))
    # The field solved no capacitance and a fully depleted device at its bias.
    field = project / "field" / "nodes" / "fixed"
    field.mkdir(parents=True)
    bias = float(device["bias"]["voltage"])
    (field / "node.json").write_text(json.dumps({"solved": {"undepleted": [bias]}}))
    (field / f"{bias}V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    monkeypatch.setattr(readout, "folder_of", lambda _: field)

    assert (
        main(
            [
                "rdo",
                "--draw",
                "network",
                str(project),
                "--at",
                "75,500",
                "--set",
                "readout.amplifier=Termination50",
            ]
        )
        == 0
    )

    (node,) = [path for path in (project / "network").iterdir() if path.is_dir()]
    with h5py.File(str(node / "network.h5"), "r") as file:
        point = np.asarray(file["point"], dtype=np.float64)
        voltage = np.asarray(file["voltage"], dtype=np.float64)
    np.testing.assert_allclose(point, [[75.0, 500.0]])
    assert voltage.shape == (1, 2, BINS)
    assert np.abs(voltage).max() > 0
    charge_fc = np.abs(voltage.sum(axis=-1)).sum() * DT_S / 50.0 * 1e15
    assert charge_fc == pytest.approx(1.0, rel=0.05)
    plots = node / "plots"
    assert (plots / "network_layout.png").is_file()
    assert (plots / "network_waveforms.png").is_file()


def test_a_project_folder_without_device_json_reads_as_its_signal_experiment(tmp_path):
    build_parser()  # registers the workflows, as the raser command does
    # the layout of `raser new --from Virtual-HEPHY-SiC-AC-LGAD <project>`
    project = tmp_path / "project"
    (project / "signal").mkdir(parents=True)
    config = {
        "workflow": "signal",
        "device": "Virtual-HEPHY-SiC-AC-LGAD",
        "readout": {"amplifier": "SantaCruz+Gali52+Termination50"},
    }
    (project / "signal" / "config.json").write_text(json.dumps(config))

    from_project = readout._network_config(str(project))
    from_signal = readout._network_config(str(project / "signal"))

    assert from_project == from_signal
    assert from_project == ("Virtual-HEPHY-SiC-AC-LGAD", project.resolve(), "signal", config)


@pytest.mark.parametrize(
    ("workflow", "inside", "refusal"),
    [
        ("not-a-workflow dummy", "", "is not a workflow"),
        ("not-a-workflow dummy", "signal", "is not a workflow"),
    ],
)
def test_a_signal_config_of_no_workflow_or_another_project_is_refused(
    tmp_path, workflow, inside, refusal
):
    # `raser new --from Virtual-HEPHY-SiC-AC-LGAD`, with the workflow of its signal changed
    project = tmp_path / "parent" / "project"
    (project / "signal").mkdir(parents=True)
    config = {
        "workflow": workflow,
        "device": "Virtual-HEPHY-SiC-AC-LGAD",
        "readout": {"amplifier": "SantaCruz+Gali52+Termination50"},
    }
    (project / "signal" / "config.json").write_text(json.dumps(config))

    with pytest.raises(SystemExit, match=refusal):
        main(["rdo", "--draw", "network", str(project / inside), "--at", "100"])

    # no node is written, neither in the project nor above it
    assert not [path for path in tmp_path.rglob("network") if path.is_dir()]


def _interrupted(tmp_path, monkeypatch, plots_gone):
    """A finished scan node, then the state a swap of its figures leaves when
    it is stopped after the new figures are in (or before they are) and the
    old ones are still in plots.old: the next run recovers and reuses it."""
    project = tmp_path / "project"
    project.mkdir()
    field = tmp_path / "field-node"
    node = _network({}, monkeypatch, project, field)
    plots = node / "plots"
    figures = {path.name: path.read_bytes() for path in plots.iterdir()}
    retired = node / "plots.old"
    if plots_gone:
        plots.rename(retired)
    else:
        retired.mkdir()
        (retired / "network_layout.png").write_text("stale")
    (node / "plots.part").mkdir()
    (node / "plots.part" / "network_layout.png").write_text("half drawn")

    def no_drawing(*_):
        raise AssertionError("a complete node is drawn again")

    monkeypatch.setattr(readout, "_draw_network_figures", no_drawing)
    again = _network({}, monkeypatch, project, field)
    assert again == node
    assert {path.name: path.read_bytes() for path in plots.iterdir()} == figures
    assert not retired.exists()
    assert not (node / "plots.part").exists()


def test_a_complete_node_left_with_plots_old_is_cleaned_and_reused(
    tmp_path, monkeypatch, capsys
):
    _interrupted(tmp_path, monkeypatch, plots_gone=False)
    assert "reusing its node" in capsys.readouterr().out


def test_a_node_whose_plots_were_moved_aside_gets_them_back_and_is_reused(
    tmp_path, monkeypatch, capsys
):
    _interrupted(tmp_path, monkeypatch, plots_gone=True)
    assert "reusing its node" in capsys.readouterr().out


def _circuit(rc_nodes):
    """A stand-in circuit of `rc_nodes` RC nodes in a row, two read-outs."""
    return SimpleNamespace(
        lines=[f"Rxlayer_{k} n{k} n{k + 1} 1k" for k in range(rc_nodes - 1)],
        sources={f"cell{k}": (f"n{k}", "0") for k in range(rc_nodes)},
        outputs={"left": "n0", "right": f"n{rc_nodes - 1}"},
    )


SMALL = _circuit(3)
LARGE = _circuit(readout.network_plots.MAX_SCHEMATIC_1D_NODES + 1)
SCAN_FIGURES = [
    f"{stem}{suffix}"
    for stem in ("network_layout", "network_waveforms", "network_sharing")
    for suffix in (".png", ".pdf")
]


def _node(folder, names):
    (folder / "plots").mkdir(parents=True)
    (folder / "network.h5").write_bytes(b"h5")
    for name in names:
        (folder / "plots" / name).write_text("old")
    return folder


def test_a_node_is_complete_only_with_every_figure_of_its_mode(tmp_path):
    assert readout.network_plots.schematic_drawn(SMALL)
    assert not readout.network_plots.schematic_drawn(LARGE)
    every = [*SCAN_FIGURES, "network_schematic.png"]

    assert readout._network_complete(_node(tmp_path / "all", every), "scan", SMALL)
    no_pdf = [name for name in every if name != "network_sharing.pdf"]
    assert not readout._network_complete(_node(tmp_path / "pdf", no_pdf), "scan", SMALL)
    no_schematic = _node(tmp_path / "schematic", SCAN_FIGURES)
    assert not readout._network_complete(no_schematic, "scan", SMALL)
    # a circuit too large for a schematic is complete without it
    assert readout._network_complete(no_schematic, "scan", LARGE)


def _draw_all(folder, my_d, circuit, points_um, voltage, mode, sheet_ohm, *, skip=()):
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name in [*SCAN_FIGURES, "network_schematic.png"]:
        if name not in skip:
            (folder / name).write_text("new")
            written.append(folder / name)
    return written


def _replace(plots):
    return readout._replace_plots(plots, None, SMALL, None, None, "scan", 1000.0)


def test_replacing_the_figures_never_loses_the_old_ones(tmp_path, monkeypatch):
    every = [*SCAN_FIGURES, "network_schematic.png"]
    plots = _node(tmp_path / "node", every[:2]) / "plots"
    monkeypatch.setattr(readout, "_draw_network_figures", _draw_all)

    # the rename of the new figures into place fails: the old ones come back
    real_replace = readout.os.replace

    def failing(source, target):
        if str(source).endswith("plots.part"):
            raise OSError("rename refused")
        return real_replace(source, target)

    monkeypatch.setattr(readout.os, "replace", failing)
    with pytest.raises(OSError, match="rename refused"):
        _replace(plots)
    assert sorted(path.name for path in plots.iterdir()) == sorted(every[:2])
    assert all(path.read_text() == "old" for path in plots.iterdir())
    assert not (plots.parent / "plots.old").exists()
    monkeypatch.setattr(readout.os, "replace", real_replace)

    # a figure that is not drawn stops the swap before the old ones are touched
    def drawn_without_a_pdf(*arguments):
        return _draw_all(*arguments, skip=("network_layout.pdf",))

    monkeypatch.setattr(readout, "_draw_network_figures", drawn_without_a_pdf)
    with pytest.raises(RuntimeError, match="network_layout.pdf"):
        _replace(plots)
    assert all(path.read_text() == "old" for path in plots.iterdir())

    monkeypatch.setattr(readout, "_draw_network_figures", _draw_all)
    _replace(plots)
    assert sorted(path.name for path in plots.iterdir()) == sorted(every)
    assert all(path.read_text() == "new" for path in plots.iterdir())
    assert not (plots.parent / "plots.part").exists()
    assert not (plots.parent / "plots.old").exists()


def _solved_strip_field(project, device):
    """Create a complete ready field node for `device` under `project/field`."""
    device = dict(device)
    device.setdefault("resistive_layer", {})
    my_d = Detector(device["det_name"], device)
    bias = float(device["bias"]["voltage"])
    read = {
        "attributes": {
            "mobility_model": my_d.mobility_model,
            "bandgap_narrowing": my_d.bandgap_narrowing,
        },
        "keys": {"field": ["absent"]},
        "files": {},
    }
    inputs = {"settings": field._settings({"mode": "full"}, device), "read": read}
    folder = project / "field" / "nodes" / nodes.node_of(inputs)
    part = nodes.start(folder, "field", inputs, {"code": "abc"})
    record = nodes.read(part)
    (part / "node.json").write_text(
        json.dumps(
            {
                **record,
                "solved": {
                    "potential": [bias],
                    "weighting": [bias],
                    "undepleted": [bias],
                },
            }
        )
    )
    (part / f"{bias}V.undepleted.json").write_text(
        json.dumps({"undepleted_width_um": 0.0})
    )
    wf = part / "weightingfield" / "top"
    wf.mkdir(parents=True, exist_ok=True)
    field_pickle_path(wf, "Potential", bias).touch()
    field_pickle_path(wf, "Capacitance", bias).with_suffix(".json").write_text("{}")
    return nodes.finish(part)


def _strip_device_with_contact():
    device = _strip_device()
    device["resistive_layer"]["contact"] = "top"
    return device


@pytest.mark.parametrize("app", ["hbf", "bmos", "cflm"])
def test_application_folder_finds_shared_field_in_device_project(
    tmp_path, monkeypatch, app
):
    work = tmp_path / "work"
    examples = tmp_path / "examples"
    examples.mkdir()
    monkeypatch.setattr(paths, "work_root", lambda: work)
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    monkeypatch.setattr(chain, "work_root", lambda: work)
    monkeypatch.setattr(chain, "examples_root", lambda: examples)
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(readout, "impulse_response", _fake_response)

    device = _strip_device_with_contact()
    device_project = work / device["det_name"]
    device_project.mkdir(parents=True)
    (device_project / "device.json").write_text(json.dumps(device))
    field_node = _solved_strip_field(device_project, device)

    app_dir = work / app
    app_dir.mkdir(parents=True)
    (app_dir / "config.json").write_text(
        json.dumps(
            {
                "workflow": app,
                "device": device["det_name"],
                "field": {"voltage": None, "irradiation_flux": None, "mode": "full"},
                "readout": {"amplifier": "Termination50"},
            }
        )
    )

    assert main(["rdo", "--draw", "network", str(app_dir), "--at", "75"]) == 0

    assert not (work / "network").exists()
    assert not (device_project / "network").exists()
    (node,) = [p for p in (app_dir / "network").iterdir() if p.is_dir()]
    record = json.loads((node / "node.json").read_text())
    assert record["inputs"]["field_node"] == field_node.name
    assert (node / "plots" / "network_layout.png").is_file()
    assert (node / "plots" / "network_waveforms.png").is_file()


def test_application_alias_device_uses_det_name_field_and_never_reads_examples(
    tmp_path, monkeypatch
):
    work = tmp_path / "work"
    examples = tmp_path / "examples"
    monkeypatch.setattr(paths, "work_root", lambda: work)
    monkeypatch.setattr(paths, "examples_root", lambda: examples)
    monkeypatch.setattr(chain, "work_root", lambda: work)
    monkeypatch.setattr(chain, "examples_root", lambda: examples)
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(readout, "impulse_response", _fake_response)

    device = _strip_device_with_contact()
    # An example field exists, but work/hbf must never read from examples/.
    ex_dev = examples / device["det_name"]
    ex_dev.mkdir(parents=True)
    (ex_dev / "device.json").write_text(json.dumps(device))
    _solved_strip_field(ex_dev, device)

    alias = work / "tested-alias"
    alias.mkdir(parents=True)
    (alias / "device.json").write_text(json.dumps(device))

    app_dir = work / "hbf"
    app_dir.mkdir(parents=True)
    (app_dir / "config.json").write_text(
        json.dumps(
            {
                "workflow": "hbf",
                "device": "tested-alias",
                "field": {"voltage": None, "irradiation_flux": None, "mode": "full"},
                "readout": {"amplifier": "Termination50"},
            }
        )
    )

    with pytest.raises(FileNotFoundError, match=device["det_name"]):
        main(["rdo", "--draw", "network", str(app_dir), "--at", "75"])

    # Once solved in the device project under work/, it succeeds; never in alias/.
    work_dev = work / device["det_name"]
    work_dev.mkdir(parents=True)
    (work_dev / "device.json").write_text(json.dumps(device))
    field_node = _solved_strip_field(work_dev, device)

    assert main(["rdo", "--draw", "network", str(app_dir), "--at", "75"]) == 0
    (node,) = [p for p in (app_dir / "network").iterdir() if p.is_dir()]
    assert json.loads((node / "node.json").read_text())["inputs"]["field_node"] == field_node.name
    assert not (alias / "network").exists()

    # Running directly on an example application folder may use the example device field
    # when no work/<device> overrides it.
    ex_app = examples / "hbf"
    ex_app.mkdir(parents=True)
    (ex_app / "config.json").write_text(
        json.dumps(
            {
                "workflow": "hbf",
                "device": device["det_name"],
                "field": {"voltage": None, "irradiation_flux": None, "mode": "full"},
                "readout": {"amplifier": "Termination50"},
            }
        )
    )
    monkeypatch.setattr(paths, "work_root", lambda: tmp_path / "empty_work")
    monkeypatch.setattr(chain, "work_root", lambda: tmp_path / "empty_work")
    monkeypatch.setenv("RASER_WORK_PATH", str(tmp_path / "empty_work"))
    ex_field_node = next((ex_dev / "field" / "nodes").iterdir())

    assert main(["rdo", "--draw", "network", str(ex_app), "--at", "75"]) == 0
    (ex_node,) = [p for p in (ex_app / "network").iterdir() if p.is_dir()]
    assert json.loads((ex_node / "node.json").read_text())["inputs"]["field_node"] == ex_field_node.name


def test_standard_test_experiment_finds_field_in_its_own_project(
    tmp_path, monkeypatch
):
    work = tmp_path / "work"
    monkeypatch.setenv("RASER_WORK_PATH", str(work))
    monkeypatch.delenv("RASER_PROJECT_PATH", raising=False)
    monkeypatch.setattr(readout, "impulse_response", _fake_response)

    device = _strip_device_with_contact()
    # A work/<device> field exists, yet a custom test project must use its own field.
    work_dev = work / device["det_name"]
    work_dev.mkdir(parents=True)
    (work_dev / "device.json").write_text(json.dumps(device))
    _solved_strip_field(work_dev, device)

    custom = tmp_path / "custom_project"
    exp = custom / "signal"
    exp.mkdir(parents=True)
    (custom / "device.json").write_text(json.dumps(device))
    (exp / "config.json").write_text(
        json.dumps(
            {
                "workflow": "signal",
                "device": device["det_name"],
                "field": {"voltage": None, "irradiation_flux": None, "mode": "full"},
                "readout": {"amplifier": "Termination50"},
            }
        )
    )
    custom_field = _solved_strip_field(custom, device)

    assert main(["rdo", "--draw", "network", str(exp), "--at", "75"]) == 0
    (node,) = [p for p in (custom / "network").iterdir() if p.is_dir()]
    assert json.loads((node / "node.json").read_text())["inputs"]["field_node"] == custom_field.name


def test_redirected_signal_config_with_another_workflow_is_refused(tmp_path):
    project = tmp_path / "project"
    (project / "signal").mkdir(parents=True)
    (project / "signal" / "config.json").write_text(
        json.dumps(
            {
                "workflow": "hbf",
                "device": "Virtual-HEPHY-SiC-AC-LGAD",
                "readout": {"amplifier": "SantaCruz+Gali52+Termination50"},
            }
        )
    )

    with pytest.raises(SystemExit, match="is not the signal experiment"):
        main(["rdo", "--draw", "network", str(project), "--at", "100"])

    assert not [path for path in tmp_path.rglob("network") if path.is_dir()]
