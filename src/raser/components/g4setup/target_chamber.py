"""The target chamber of a laser-driven p + 11B shot: the device in vacuum,
the source 1 m in front of its front face.

The distance L_ToF is an assumption: the papers of the setup do not give it
(Giuffrida et al., Phys. Rev. E 101 (2020) 013204, doi:10.1103/PhysRevE.101.013204, the SiC detectors used
as time-of-flight monitors). What surrounds the device in Geant4; reading it
imports no Geant4."""

G4SETUP = {
    "name": "target_chamber",
    "description": "The device in vacuum, 1 m from the target",
    "geant4_model": "device",
    "materials": {},
    "objects": {},
    "source": {"name": "fusion/pB11_alpha"},
    "along_beam": ["source", {"gap": 1000000}, {"slot": "Device"}],
    "world": "G4_Galactic",
    "maxstep": 2,
    "g4_vis": False,
}
