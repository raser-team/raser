import math

import pytest

from raser.core.model.formula import Formula


def test_ifelse_evaluates_only_the_branch_taken() -> None:
    # At E = 0 the other branch divides by zero.
    formula = Formula("ifelse(E > 0, 1/E, ifelse(E < 0, -1/E, 0))", ["E"])

    assert formula.value(E=0.0) == 0.0
    assert formula.value(E=-4.0) == 0.25


def test_parameters_replace_whole_words_and_may_use_later_ones() -> None:
    # `h` must not be replaced inside `tanh`; `h` refers to `b`, given after it.
    formula = Formula("tanh(x)*h", ["x"], h="2*b", b=3)

    assert formula.value(x=1.0) == pytest.approx(6 * math.tanh(1.0))


def test_the_solver_text_is_the_same_formula_of_the_solver_variable() -> None:
    formula = Formula("ifelse(E > 1e5, a*exp(-b/E), 0)", ["E"], a=7.03e5, b=1.232e6)
    solver_text = formula.devsim(E="abs(ElectricField)")

    of_solver_variable = Formula(solver_text, ["ElectricField"])

    for field in (5e4, 3e5):
        assert of_solver_variable.value(ElectricField=-field) == formula.value(E=field)
    assert formula.value(E=3e5) > 0


@pytest.mark.parametrize("charge", [-1, +1])
def test_a_formula_evaluates_as_with_globals_built_for_each_call(charge) -> None:
    from raser.core.model.formula import _FUNCTIONS
    from raser.core.model.material import Material

    silicon = Material("Si")
    carrier = "hole" if charge > 0 else "electron"
    for field in (0.0, 2e4, 3e5):
        mobility = silicon.mobility[carrier]
        variables = {"T": 300.0, "N": 1e12, "E": field}
        built = eval(mobility._code, {"__builtins__": {}, **_FUNCTIONS}, variables)
        assert silicon.cal_mobility(300.0, 1e12, charge, field) == built
        ionization = silicon.impact_ionization[carrier]
        variables = {"E": field, "T": 300.0}
        built = eval(ionization._code, {"__builtins__": {}, **_FUNCTIONS}, variables)
        assert silicon.cal_coefficient(field, charge, 300.0) == built
    assert silicon.cal_coefficient(3e5, charge, 300.0) > 0.0


def test_a_formula_refuses_a_missing_or_an_extra_variable() -> None:
    formula = Formula("a*E + T", ["E", "T"], a=2)

    assert formula.value(E=1.0, T=3.0) == 5.0
    with pytest.raises(ValueError, match=r"takes \('E', 'T'\), not \('E',\)"):
        formula.value(E=1.0)
    with pytest.raises(ValueError, match=r"not \('E', 'T', 'N'\)"):
        formula.value(E=1.0, T=3.0, N=1.0)
    with pytest.raises(ValueError, match=r"not \('E',\)"):
        formula.devsim(E="ElectricField")
    with pytest.raises(ValueError, match=r"not \('E', 'T', 'N'\)"):
        formula.devsim(E="x", T="y", N="z")
