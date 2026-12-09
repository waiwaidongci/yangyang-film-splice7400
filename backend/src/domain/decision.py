"""Handoff criterion for 胶片接缝数字化分流."""

from src.domain.outsourcing import audit_samples, judge_sample, plan_delivery


RULE = {"metric": 'holdout_recall', "operator": '>=', "threshold": 0.68,
        "success_action": 'release_scanner_routing', "fallback_action": 'inspect_rare_splices'}

# Outsourcing scan-start gate: the archive and the two-decimal vendor station
# must route every cleared reading to the same lane. Missing vendor readings
# count as blocked rather than being skipped.
SCAN_GATE_RULE = {
    "vendor_decimals": 2,
    "limit_seconds": 2.0,
    "condition": "in_house_route == vendor_route",
    "missing_counts": True,
}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }


def scan_gate_audit(samples, **kwargs):
    """Delegate to the shared two-precision parity audit."""
    return audit_samples(samples, **kwargs)


__all__ = ["RULE", "SCAN_GATE_RULE", "handoff", "scan_gate_audit", "audit_samples",
           "judge_sample", "plan_delivery"]
