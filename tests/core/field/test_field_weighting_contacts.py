from __future__ import annotations

from types import SimpleNamespace

import pytest

from raser.core.field.assets import weighting_contacts
from raser.core.field.reading import Reading


def test_a_resistive_layer_is_one_electrode_on_its_contact_whatever_the_nodes_listed() -> (
    None
):
    device = {
        "det_name": "layered",
        "read_out_contact": [{"name": "node"}],
        "resistive_layer": {"sheet_resistance": 630.0, "contact": "top"},
    }

    assert weighting_contacts(device) == ["top"]


# Deliberate change: weighting_contacts refusing only a layer without the key
# (`if contact is None` or `"contact" not in layer` for `if not contact`).
@pytest.mark.parametrize("layer", [{}, {"contact": None}, {"contact": ""}])
def test_a_resistive_layer_without_its_contact_is_an_error_that_names_the_device_and_the_key(
    layer: dict[str, object],
) -> None:
    device = {
        "det_name": "layered",
        "read_out_contact": [{"name": "node"}],
        "resistive_layer": {"sheet_resistance": 630.0, **layer},
    }

    with pytest.raises(ValueError, match=r"layered.*resistive_layer\.contact"):
        weighting_contacts(device)


# Deliberate change: weighting_contacts asking `"resistive_layer" in device_dict`,
# which notes the layer whole, its sheet resistance with it.
def test_of_a_resistive_layer_only_its_contact_is_noted_as_read() -> None:
    device = {
        "det_name": "layered",
        "read_out_contact": [{"name": "node"}],
        "resistive_layer": {"sheet_resistance": 630.0, "contact": "top"},
    }
    reading = Reading(SimpleNamespace(device_dict=device))

    assert weighting_contacts(reading.device_dict) == ["top"]
    assert reading.read["keys"] == {"resistive_layer": {"contact": "top"}}


def test_a_device_without_a_resistive_layer_has_its_readout_contacts() -> None:
    device = {"read_out_contact": [{"name": "a", "x_span": 0}, {"name": "b"}]}

    assert weighting_contacts(device) == ["a", "b"]
