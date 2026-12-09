import pytest

from raser.core.model.material import Material


@pytest.mark.parametrize("material", ["Diamond", "SiC"])
def test_an_avalanche_model_of_silicon_is_refused_for_another_material(material: str) -> None:
    with pytest.raises(ValueError, match=f"vanOverstraeten is not defined for {material}"):
        Material(material, avalanche_model="vanOverstraeten")


@pytest.mark.parametrize(
    ("material", "model", "field"),
    [
        ("Si", "vanOverstraeten", 3.0e5),
        ("Si", "Okuto", 3.0e5),
        ("SiC", "Hatakeyama", 3.0e6),
        ("SiC", "Thornber", 3.0e6),
    ],
)
def test_a_material_ionizes_with_its_own_avalanche_models(material: str, model: str, field: float) -> None:
    coefficient = Material(material, avalanche_model=model).cal_coefficient

    assert coefficient(field, -1, 300.0) > 0.0
    assert coefficient(field, +1, 300.0) > 0.0


def test_the_retired_name_of_the_thornber_model_is_refused() -> None:
    # The device-file name the model had: no compatibility shim keeps it.
    old_name = "Fine_exponential_" + "models"
    with pytest.raises(ValueError, match=old_name + " is not defined for SiC"):
        Material("SiC", avalanche_model=old_name)


@pytest.mark.parametrize(
    ("material", "model"),
    [
        ("Si", "vanOverstraeten"),
        ("Si", "Okuto"),
        ("SiC", "Hatakeyama"),
        ("SiC", "Thornber"),
    ],
)
def test_a_negative_field_is_refused_by_the_avalanche_models(material: str, model: str) -> None:
    coefficient = Material(material, avalanche_model=model).cal_coefficient

    with pytest.raises(ValueError, match="electric_field must be non-negative, got -300000.0"):
        coefficient(-3e5, -1, 300.0)
