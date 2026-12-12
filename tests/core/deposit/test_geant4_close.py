import pytest

from raser.core.deposit.geant4.interaction import GeneralG4Interaction

pytestmark = pytest.mark.geant4


class Owned:
    """A stand-in for a cppyy object Python owns."""

    def __init__(self, **attributes: object) -> None:
        self.__python_owns__ = True
        vars(self).update(attributes)


def test_close_gives_the_geometry_and_the_actions_to_geant4() -> None:
    # Python still owning one of them when the run manager goes deletes it twice
    physical, world, logical = Owned(), Owned(), Owned()
    solids = [Owned(), Owned()]
    detector = Owned(
        physical={"Device": physical, "world": world},
        logical={"Device": logical},
        solids=solids,
    )
    gun = Owned()
    action = Owned(gun=gun)
    others = {
        "step_limiter_physics": Owned(),
        "decay_physics": Owned(),
        "physics_list": Owned(),
        "action_initialization": Owned(actions=[action]),
        "rand_engine": Owned(),
    }
    interaction = object.__new__(GeneralG4Interaction)
    vars(interaction).update(_closed=False, my_g4d=detector, **others)
    handed = [
        detector,
        physical,
        world,
        logical,
        *solids,
        action,
        gun,
        *others.values(),
    ]

    interaction.close()

    assert [item.__python_owns__ for item in handed] == [False] * len(handed)
