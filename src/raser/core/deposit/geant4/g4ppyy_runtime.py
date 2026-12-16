"""The Geant4 runtime: g4ppyy, the one run of a process and the release of
the global managers."""

import functools
import threading

# h5py first: a Geant4 built against another HDF5 (the LCG one on CVMFS)
# brings that library into the process, and an h5py imported after it
# resolves HDF5 calls into it ("ValueError: Not a datatype").
import h5py  # noqa: F401

from raser.supports import process
from raser.supports.dependency import MissingDependency

try:
    import g4ppyy as g4b
except ModuleNotFoundError as error:
    if error.name != "g4ppyy":
        raise
    raise MissingDependency(
        "Geant4's Python bindings, g4ppyy, are not installed in this Python",
        "Install the optional Geant4 extension with pip install 'raser[geant4]' "
        "(or uv pip install -r env/uv.txt), and Geant4 with env/install_conda.sh "
        "or by setting RASER_GEANT4_INSTALL to a Geant4 installation",
    ) from error


# Taken by the run of this process, and never given back.
_the_run = threading.Lock()


def claim_run():
    """Takes the one Geant4 run of this process. Geant4 cannot bring its
    kernel back to the state before a run, whether the run succeeded or
    failed: a second claim is an error."""
    if not _the_run.acquire(blocking=False):
        raise RuntimeError(
            "Geant4 has already run in this process and cannot run again; "
            "give every Geant4 run a process of its own"
        )


def hand_to_geant4(value):
    """Gives the C++ objects of value to Geant4 to delete: those of a dict,
    list, tuple or set, through any depth of them. Geant4 deletes what it
    was given when the run manager goes; what Python still owns then is
    deleted twice."""
    if isinstance(value, dict):
        for item in value.values():
            hand_to_geant4(item)
        return
    if isinstance(value, (list, tuple, set)):
        for item in value:
            hand_to_geant4(item)
        return
    if hasattr(value, "__python_owns__"):
        value.__python_owns__ = False


def volumes_to_geant4_on_error(construct):
    """For the constructor of a detector that keeps its volumes in the dicts
    physical, logical and solid. Geant4 has every volume in its stores from
    the moment it is made, and a placed volume refers to its mother: when
    the constructor raises, the volumes made so far are Geant4's to delete.
    The detector itself was given to nobody and stays Python's."""

    @functools.wraps(construct)
    def constructed(self, *arguments, **keywords):
        try:
            construct(self, *arguments, **keywords)
        except BaseException:
            hand_to_geant4([vars(self).get(n) for n in ("physical", "logical", "solid")])
            raise

    return constructed


def reseed_clhep(seed: int) -> None:
    """Reset the active CLHEP random engine and clear cached Box-Muller draws."""
    clhep = g4b.cppyy.gbl.CLHEP
    clhep.HepRandom.setTheSeed(int(seed))
    clhep.RandGauss.setFlag(False)
    if hasattr(clhep, "RandGaussQ"):
        clhep.RandGaussQ.setFlag(False)
    if hasattr(clhep, "RandGaussT"):
        clhep.RandGaussT.setFlag(False)


def _release():
    # no run starts once the managers are gone
    _the_run.acquire(blocking=False)
    # g4ppyy creates both managers on import
    managers = g4b._managers
    vis, managers.VisExecutive = managers.VisExecutive, None
    run, managers.RunManager = managers.RunManager, None
    try:
        # Geant4 visualization keeps pointers into the run manager: it goes
        # first. It deletes the graphics systems registered on it, which
        # g4ppyy keeps as its attributes; Disable() takes it out of
        # G4VVisManager::GetConcreteInstance().
        hand_to_geant4(vars(vis))
        vis.Disable()
        vis.__destruct__()
    finally:
        run.__destruct__()


process.at_process_end(_release)
