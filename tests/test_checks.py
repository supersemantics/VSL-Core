"""Results are real booleans or errors, and NumPy's booleans and numbers count as real."""

import asyncio
import json

import pytest

from vsl_core import Cluster, ClusterInadmissibleState, ClusterKey, GammaEstimate, IdentityKey, Invariant, VerbaLedger, require_bool
from vsl_core.conformance.reference_adapter import PlainPythonReferenceAdapter
from vsl_core.exceptions import InvariantViolation


class Bool_:
    """Stands in for NumPy's boolean, so these tests don't need NumPy."""

    def __init__(self, value):
        self.value = value

    def __bool__(self):
        return self.value


Bool_.__module__, Bool_.__name__ = "numpy", "bool_"


def numpy_bools():
    try:
        import numpy
    except ImportError:
        return [Bool_]
    return [Bool_, numpy.bool_]


@pytest.mark.parametrize("make", numpy_bools())
def test_numpy_booleans_are_answers(make):
    assert require_bool(make(True), "x") is True and require_bool(make(False), "x") is False


@pytest.mark.parametrize("value", ["false", "", 0, 1, None, [], {}])
def test_anything_else_is_an_error(value):
    with pytest.raises(TypeError, match="the rule must return a bool"):
        require_bool(value, "the rule")


def test_another_types_truthiness_is_not_an_answer():
    class bool_(Bool_):
        pass
    with pytest.raises(TypeError):
        require_bool(bool_(True), "x")


@pytest.mark.parametrize("make", numpy_bools())
def test_numpy_false_violates_an_invariant_everywhere(make):
    async def rule(_):
        return make(False)

    async def detector(_):
        return make(True)
    invariant = Invariant(name="cap", description="d", rule=rule)
    with pytest.raises(InvariantViolation):
        asyncio.run(PlainPythonReferenceAdapter().compile_invariant(invariant)(None))
    members = (IdentityKey("a"), IdentityKey("b"))
    held = []

    async def hold(broken):
        held.append(broken.name)
    report = asyncio.run(Cluster(
        name="c", cluster_key=ClusterKey.from_constituents(members), constituents=members, invariants=(invariant,),
        cluster_inadmissible_states=(ClusterInadmissibleState("s", "d", "sig", detector=detector),),
    ).evaluate(None, _on_invariant_violation=hold))
    assert held == ["cap"] and report.invariants[0].holds is False and report.inadmissible_states[0].detected is True


@pytest.mark.parametrize("kind", ["float32", "float64", "int64"])
def test_numpy_numbers_become_plain_ones(kind):
    numpy = pytest.importorskip("numpy")
    estimate = GammaEstimate(gamma_hat=getattr(numpy, kind)(2), delta_estimation_error=numpy.float32(0.5))
    assert type(estimate.gamma_hat) is float and type(estimate.delta_estimation_error) is float
    assert estimate.sufficient(numpy.float64(1.1)) is True
    entry = VerbaLedger().write_gate_decision(identity_key="a", primitive_name="g", estimate=estimate, gamma_threshold=1.1)
    assert json.loads(json.dumps(entry.payload))["gamma_hat"] == 2.0
