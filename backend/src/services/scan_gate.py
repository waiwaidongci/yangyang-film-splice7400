"""Alias service module for the outsourcing scan-gate workflow.

The implementation lives in :mod:`src.services.outsourcing`; this module keeps
the ``scan_gate`` entry-point name available to callers and tests.
"""
from src.services.outsourcing import (
    SCOPE_CODE,
    audit_input,
    audit_run,
    film_detail,
    get_handover,
    ingest_vendor_readings,
    issue_handover,
    list_audits,
    list_films,
    list_handovers,
    list_reels,
    plan_reel,
    read_back,
    register_films,
    reel_detail,
    run_audit,
)

__all__ = [
    "SCOPE_CODE", "audit_input", "audit_run", "film_detail", "get_handover",
    "ingest_vendor_readings", "issue_handover", "list_audits", "list_films",
    "list_handovers", "list_reels", "plan_reel", "read_back", "register_films",
    "reel_detail", "run_audit",
]
