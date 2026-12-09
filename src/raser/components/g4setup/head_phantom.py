"""A simplified FORBILD head phantom with three tracking layers on each
side and a calorimeter slot downstream, in vacuum.

The skull and the brain are both water, at 1.80 and 1.05 g/cm3; the beam runs
along z, through the left and right of the head. Reading it imports no
Geant4."""

G4SETUP = {
    "name": "head_phantom",
    "description": "A simplified FORBILD head phantom between six tracking layers, with a downstream calorimeter slot",
    "geant4_model": "device",
    "materials": {
        "skull_water": {"density": 1.80, "nist": "G4_WATER"},
        "brain_water": {"density": 1.05, "nist": "G4_WATER"},
    },
    "objects": {
        "head": {
            "shape": "ellipsoids",
            "shells": [
                {"semi_axes": [120000, 125000, 96000], "material": "skull_water"},
                {"semi_axes": [114000, 119000, 90000], "material": "brain_water"},
            ],
        }
    },
    "source": {"name": "beam/proton_field", "angle": 0},
    # A 49.6 mm face-to-face gap gives a 50 mm pitch for 400 um trackers.
    "along_beam": [
        "source",
        {"gap": 5000000},
        {"slot": "front1"},
        {"gap": 49600},
        {"slot": "front2"},
        {"gap": 49600},
        {"slot": "front3"},
        {"gap": 20000},
        "head",
        {"gap": 20000},
        {"slot": "rear1"},
        {"gap": 49600},
        {"slot": "rear2"},
        {"gap": 49600},
        {"slot": "rear3"},
        {"gap": 20000},
        {"slot": "calorimeter"},
    ],
    "world": "G4_Galactic",
    "maxstep": 200,
    "g4_vis": False,
}
