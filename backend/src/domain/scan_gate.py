"""Alias module for the outsourcing scan-start parity gate.

The implementation lives in :mod:`src.domain.outsourcing`; this module exposes
the same adjudication entry points under the ``scan_gate`` vocabulary used in
the handoff rules.
"""
from src.domain.outsourcing import (
    AUDIT_LIMIT_SECONDS,
    DEFAULT_RULE,
    DEFAULT_THRESHOLDS,
    FIELDS,
    MATCH,
    MISMATCH,
    MISSING,
    VENDOR_DECIMALS,
    DeliveryPlan,
    LaneRule,
    audit_samples,
    assert_manifest_scope,
    judge_sample,
    plan_delivery,
    round_two,
    round_two_float,
)


def evaluate_scan_gate(samples, *, derive_vendor=True, limit_seconds=AUDIT_LIMIT_SECONDS):
    """Adjudicate retained samples for the outsourcing scan-start restriction."""
    return audit_samples(samples, derive_vendor=derive_vendor, limit_seconds=limit_seconds)


def scan_gate(samples, *, derive_vendor=True):
    return audit_samples(samples, derive_vendor=derive_vendor)


__all__ = [
    "AUDIT_LIMIT_SECONDS", "DEFAULT_RULE", "DEFAULT_THRESHOLDS", "FIELDS",
    "MATCH", "MISMATCH", "MISSING", "VENDOR_DECIMALS", "DeliveryPlan", "LaneRule",
    "audit_samples", "assert_manifest_scope", "judge_sample", "plan_delivery",
    "round_two", "round_two_float", "evaluate_scan_gate", "scan_gate",
]
