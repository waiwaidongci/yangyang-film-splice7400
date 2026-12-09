from typing import Annotated

from fastapi import APIRouter, Depends, Query

from src.cache import client
from src.database import pool
from src.domain import contract, decision, outsourcing
from src.enums import Role
from src.models import audit
from src.principal import require


router = APIRouter(tags=["Operations"])


SCAN_GATE_RULE = {
    "resource": "/api/outsourcing/audit",
    "vendor_decimals": outsourcing.VENDOR_DECIMALS,
    "limit_seconds": outsourcing.AUDIT_LIMIT_SECONDS,
    "lane_rule": {
        "logic": "seam_um > 156 OR (curl_mm > 7.9 AND adhesive_score > 41)",
        "thresholds": dict(outsourcing.DEFAULT_THRESHOLDS),
        "archive_precision": "full",
        "vendor_precision": outsourcing.VENDOR_DECIMALS,
    },
    "allow_condition": "in_house_route == vendor_route AND vendor_reading collected",
    "missing_counts": "Samples without a vendor reading are parity=missing and block scan start.",
    "handovers": "/api/outsourcing/handovers",
    "films": "/api/films",
}


@router.get("/healthz")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1").fetchone()
    client.ping()
    return {"status": "healthy", "project": contract.SLUG, "postgres": "ready", "redis": "ready"}


@router.get("/api/workflow")
def workflow():
    return {
        "project": contract.SLUG, "title": contract.TITLE, "method": contract.METHOD,
        "team": contract.TEAM, "workflow": contract.WORKFLOW, "downstream": contract.DOWNSTREAM,
        "resource": f"/api/{contract.RESOURCE}", "sample_file": contract.SAMPLE_FILE,
        "observation": contract.Observation.model_json_schema(),
        "parameters": contract.Parameters.model_json_schema(),
        "handoff_rule": decision.RULE,
        "scan_gate": SCAN_GATE_RULE,
    }


@router.get("/api/audit")
def recent_audit(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    _user=Depends(require(Role.REVIEWER)),
):
    with pool.connection() as conn:
        return audit.recent(conn, limit)
