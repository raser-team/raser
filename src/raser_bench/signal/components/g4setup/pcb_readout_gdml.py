"""The readout board of the PCB, imported from pcb_readout.gdml, which the
repository does not carry: put it in components/g4setup/ of the project,
or write its path in gdml.file.

What surrounds the device in Geant4; reading it imports no Geant4."""

G4SETUP = {
    "geant4_model": "gdml_import",
    "total_events": 1,
    "materials": {},
    "objects": {},
    "world": "G4_Galactic",
    "world_half_size_um": 2000000,
    "par_type": "proton",
    "par_energy": 3000,
    "maxstep": 2,
    "g4_vis": False,
    "source": {"name": "decay/Sr90", "at": [0, 0, -60000], "towards": [0, 0, 10000]},
    "par_randx": 300,
    "par_randy": 300,
    "gdml": {
        "file": "pcb_readout.gdml",
        "top_volume": "World_Wrapper",
        "validate": False,
        "auto_center": False,
        "position_um": [0, 0, 0],
        "rotation_xyz": [0, 0, 0],
        "placement_name": "PCB_Readout",
    },
}
