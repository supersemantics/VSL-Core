"""Small result checks shared by the constructs, the ledger and the adapters."""

from __future__ import annotations

from typing import Any


def require_bool(value: Any, what: str) -> bool:
    """`value` as a real bool, or TypeError.

    Nothing is judged by truthiness: "false", 0 and None are errors, not
    answers. A NumPy boolean is an answer, so it is accepted and converted
    (recognised by type name, because vsl-core does not depend on NumPy).
    `what` names the source in the error, e.g. "Invariant 'cap' rule".
    """
    if isinstance(value, bool):
        return value
    if type(value).__module__ == "numpy" and type(value).__name__ in ("bool", "bool_"):
        return bool(value)
    raise TypeError(f"{what} must return a bool, got {value!r}.")
