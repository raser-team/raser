from __future__ import annotations

from pathlib import Path

import h5py
import numpy as np
import pytest

from raser.core.field import tdr_import
from raser.core.field.tdr_reader import read_dataset_metadata
from raser.core.field.tdr_reader import read_tdr


def _write_tdr(path: Path) -> None:
    with h5py.File(path, "w") as target:
        collection = target.create_group("collection")
        geometry = collection.create_group("geometry_0")
        geometry.attrs["dimension"] = 2
        geometry.attrs["number of regions"] = 1
        geometry.create_dataset(
            "vertex",
            data=np.array(
                [(0.0, 0.0), (10.0, 0.0), (0.0, 20.0)],
                dtype=[("x", "f8"), ("y", "f8")],
            ),
        )

        region = geometry.create_group("region_0")
        region.attrs["name"] = np.bytes_("bulk")
        region.attrs["material"] = np.bytes_("Silicon")
        region.attrs["type"] = 0
        region.attrs["number of parts"] = 1
        region.create_dataset("elements_0", data=np.array([2, 0, 1, 2]))

        state = geometry.create_group("state_0")
        dataset = state.create_group("dataset_0")
        dataset.attrs["name"] = np.bytes_("ElectrostaticPotential")
        dataset.attrs["region"] = 0
        dataset.attrs["structure type"] = 0
        dataset.attrs["location type"] = 0
        dataset.attrs["number of values"] = 3
        dataset.attrs["number of rows"] = 1
        dataset.attrs["unit:name"] = np.bytes_("V")
        dataset.attrs["conversion factor"] = 1.0
        dataset.create_dataset("values", data=np.array([1.0, 2.0, 3.0]))

        scaled = state.create_group("dataset_1")
        scaled.attrs["name"] = np.bytes_("TrappingRate_n")
        scaled.attrs["region"] = 0
        scaled.attrs["structure type"] = 0
        scaled.attrs["location type"] = 0
        scaled.attrs["number of values"] = 3
        scaled.attrs["number of rows"] = 1
        scaled.attrs["unit:name"] = np.bytes_("s^-1")
        scaled.attrs["conversion factor"] = 2.5
        scaled.create_dataset("values", data=np.array([1e8, 2e8, 3e8]))

        unitless = state.create_group("dataset_2")
        unitless.attrs["name"] = np.bytes_("CustomField")
        unitless.attrs["region"] = 0
        unitless.attrs["structure type"] = 0
        unitless.attrs["location type"] = 0
        unitless.attrs["number of values"] = 3
        unitless.attrs["number of rows"] = 1
        unitless.create_dataset("values", data=np.array([0.0, 1.0, 2.0]))


def test_tdr_reader_materializes_scaled_geometry_and_dataset(tmp_path: Path) -> None:
    source = tmp_path / "sensor.tdr"
    _write_tdr(source)

    data = read_tdr(str(source), scale=1.0e-4)

    assert data["dimension"] == 2
    assert data["physical_names"] == ["bulk"]
    assert data["coordinates"] == pytest.approx(
        [0.0, 0.0, 0.0, 1.0e-3, 0.0, 0.0, 0.0, 2.0e-3, 0.0]
    )
    assert data["elements"] == [2, 0, 0, 1, 2]
    assert data["regions"][0]["material"] == "Silicon"
    by_name = {ds["name"]: ds for ds in data["datasets"]}
    assert by_name["ElectrostaticPotential"]["values"][0] == pytest.approx(
        [1.0, 2.0, 3.0]
    )
    assert by_name["ElectrostaticPotential"]["unit"] == "V"
    assert by_name["ElectrostaticPotential"]["conversion_factor"] == pytest.approx(1.0)
    assert by_name["TrappingRate_n"]["unit"] == "s^-1"
    assert by_name["TrappingRate_n"]["conversion_factor"] == pytest.approx(2.5)
    assert by_name["CustomField"]["unit"] is None
    assert by_name["CustomField"]["conversion_factor"] == pytest.approx(1.0)

    metadata = read_dataset_metadata(source)
    assert metadata[("bulk", "ElectrostaticPotential")]["unit"] == "V"
    assert metadata[("bulk", "TrappingRate_n")]["unit"] == "s^-1"
    assert metadata[("bulk", "TrappingRate_n")]["conversion_factor"] == pytest.approx(
        2.5
    )
    assert metadata[("bulk", "CustomField")]["unit"] is None
    assert metadata[("bulk", "CustomField")]["conversion_factor"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("attribute", "value", "said"),
    [
        ("location type", 0.5, "integer location type"),
        ("structure type", 0.5, "integer structure type"),
        ("region", 0.5, "integer region"),
        ("location type", True, "integer location type"),
    ],
)
def test_a_fractional_or_boolean_dataset_placement_is_refused(
    tmp_path: Path, attribute: str, value: object, said: str
) -> None:
    source = tmp_path / "sensor.tdr"
    _write_tdr(source)
    with h5py.File(source, "a") as target:
        target["collection"]["geometry_0"]["state_0"]["dataset_0"].attrs[attribute] = (
            value
        )

    with pytest.raises(ValueError, match=said):
        read_dataset_metadata(source)
    with pytest.raises(ValueError, match=said):
        read_tdr(str(source))


def test_tdr_import_creates_devsim_device_and_writes_conversion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "sensor.tdr"
    output = tmp_path / "converted.devsim"
    _write_tdr(source)
    calls = []

    for name in (
        "create_gmsh_mesh",
        "add_gmsh_region",
        "finalize_mesh",
        "create_device",
        "node_solution",
        "set_node_value",
        "set_node_values",
        "write_devices",
    ):
        monkeypatch.setattr(
            tdr_import.devsim,
            name,
            lambda _name=name, **kwargs: calls.append((_name, kwargs)),
        )

    device = tdr_import.import_tdr(source, output)

    assert device == "device"
    assert [name for name, _ in calls[:4]] == [
        "create_gmsh_mesh",
        "add_gmsh_region",
        "finalize_mesh",
        "create_device",
    ]
    assert calls[0][1]["physical_names"] == ["bulk"]
    assert calls[3][1] == {"mesh": "mesh", "device": "device"}
    created_solutions = {
        kwargs["name"] for name, kwargs in calls if name == "node_solution"
    }
    assert created_solutions == {
        "ElectrostaticPotential",
        "TrappingRate_n",
        "CustomField",
    }
    assert calls[-1] == ("write_devices", {"file": str(output)})


# Deliberate change: the pair taken for the electric field alone, as Sentaurus
# writes the current densities twice too; or for any name, so that a density
# stored twice is renamed and its region no longer looks like one with carriers.
@pytest.mark.parametrize("quantity", ["ElectricField", "eCurrentDensity"])
@pytest.mark.parametrize("vector_first", [True, False])
def test_a_vector_and_its_modulus_survive_in_either_order(tmp_path, vector_first, quantity):
    path = tmp_path / "sensor.tdr"
    _write_tdr(path)
    vector = np.array([[3.0, 4.0], [-5.0, 12.0], [0.0, 0.0]])
    magnitude = np.linalg.norm(vector, axis=1, keepdims=True)
    with h5py.File(path, "a") as f:
        state = f["collection/geometry_0/state_0"]
        pair = (vector, magnitude) if vector_first else (magnitude, vector)
        for i, values in enumerate(pair, 3):
            ds = state.create_group(f"dataset_{i}")
            ds.attrs["name"] = np.bytes_(quantity)
            ds.attrs["region"] = ds.attrs["location type"] = 0
            ds.attrs["structure type"] = values.shape[1] - 1
            ds.attrs["number of rows"] = values.shape[1]
            ds.attrs["unit:name"] = np.bytes_("V*cm^-1")
            ds.create_dataset("values", data=values.ravel())
    data = {d["name"]: d for d in read_tdr(path)["datasets"]}
    meta = read_dataset_metadata(path)
    for name, expected in [
        (quantity, vector),
        (f"{quantity}Magnitude", magnitude),
    ]:
        np.testing.assert_array_equal(data[name]["values"].T, expected)
        assert meta["bulk", name]["dataset"] == data[name]["dataset"]
        assert meta["bulk", name]["nrows"] == expected.shape[1]
    with h5py.File(path, "a") as f:
        state = f["collection/geometry_0/state_0"]
        for i in (3, 4):
            state[f"dataset_{i}"].attrs["name"] = np.bytes_("eDensity")
    for read in (read_tdr, read_dataset_metadata):
        with pytest.raises(ValueError, match="dataset eDensity .* is repeated"):
            read(path)
    with h5py.File(path, "a") as f:
        state = f["collection/geometry_0/state_0"]
        for i in (3, 4):
            state[f"dataset_{i}"].attrs["name"] = np.bytes_(quantity)
    for conflict in (f"{quantity}Magnitude", f"{quantity}_0", quantity):
        with h5py.File(path, "a") as f:
            state = f["collection/geometry_0/state_0"]
            state["dataset_2"].attrs["name"] = np.bytes_(conflict)
        for read in (read_tdr, read_dataset_metadata):
            with pytest.raises(ValueError, match=conflict):
                read(path)


# Deliberate change: a region index taken as Python indexes a list, -1 being
# the last region; or an error that does not say where the dataset is.
def test_a_negative_region_and_a_repeated_dataset_are_refused_by_both_readers(tmp_path: Path) -> None:
    path = tmp_path / "sensor.tdr"
    _write_tdr(path)
    for name, region, said in [
        ("ElectrostaticPotential", 0, r"in region bulk of .*sensor\.tdr is repeated: dataset_0, dataset_2"),
        ("ElectricField_0", -1, "region must not be negative, got -1"),
    ]:
        with h5py.File(path, "a") as f:
            f["collection/geometry_0/state_0/dataset_2"].attrs.update(name=np.bytes_(name), region=region)
        for read in (read_tdr, read_dataset_metadata):
            with pytest.raises(ValueError, match=said):
                read(path)
