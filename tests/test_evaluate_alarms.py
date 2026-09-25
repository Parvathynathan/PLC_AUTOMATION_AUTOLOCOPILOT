"""Regression test for the offline golden alarm SCL evaluator."""

from __future__ import annotations

from scripts.evaluate_alarms import evaluate_cases

from plc_ai.scl.generator import TEMPLATES


def test_all_golden_alarm_cases_pass() -> None:
    """All deterministic control-semantic cases must pass in-process."""
    results = evaluate_cases()

    assert len(results) == 10
    assert {result.template for result in results} == set(TEMPLATES)
    failures = {result.name: result.failures for result in results if not result.passed}
    assert failures == {}
