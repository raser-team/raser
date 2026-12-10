from dataclasses import replace

import pytest

from raser.core.device.build_device import Detector
from raser.core.field.simple import strip_pixel_field_from_detector
from raser.core.model.material import Material


def test_the_analytic_column_uses_silicon_permittivity_in_poissons_equation():
    detector = Detector("3d_column_series")
    default = strip_pixel_field_from_detector(detector)
    silicon = replace(default, relative_permittivity=Material("Si").permittivity)
    point = (12.0, 3.0, 50.0)

    assert default.get_potential(*point) == pytest.approx(silicon.get_potential(*point), rel=1e-12)
