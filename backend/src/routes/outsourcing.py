"""HTTP routes for the outsourcing scan-gate and handover workflow."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.enums import Role
from src.principal import current_user, require
from src.schemas.outsourcing import (
    AuditInput,
    FilmRegisterInput,
    HandoverInput,
    ReadBackInput,
    ReelPlanInput,
    VendorReadingIngestInput,
)
from src.services import outsourcing as service

films_router = APIRouter(prefix="/films", tags=["Outsourcing film registry"])
reels_router = APIRouter(prefix="/reels", tags=["Outsourcing reel registry"])
# Paths are relative; the application mounts this router at /api/outsourcing
# (canonical) and at /api (short aliases such as /api/handovers).
outsourcing_router = APIRouter(tags=["Outsourcing scan gate & handovers"])


# ------------------------------------------------------------------ film registry

@films_router.post("", status_code=201)
def register_films(data: FilmRegisterInput, user=Depends(require(Role.ANALYST))):
    return service.register_films(data, user["id"])


@films_router.post("/vendor-readings")
def ingest_vendor_readings(data: VendorReadingIngestInput, user=Depends(require(Role.ANALYST))):
    return service.ingest_vendor_readings(data, user["id"])


@films_router.get("")
def list_films(
    reel_code: str | None = None,
    location: str | None = Query(default=None, pattern="^(in_house|handed_out|returned)$"),
    parity: str | None = Query(default=None, pattern="^(match|mismatch|missing)$"),
    scan_allowed: bool | None = None,
    urgent: bool | None = None,
    q: str | None = Query(default=None, max_length=120),
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return service.list_films(
        reel_code=reel_code, location=location, parity=parity,
        scan_allowed=scan_allowed, urgent=urgent, query=q,
        limit=limit, offset=offset,
    )


@films_router.get("/{film_code}")
def film_detail(film_code: str, _user=Depends(current_user)):
    return service.film_detail(film_code)


# ------------------------------------------------------------------------- reels

@reels_router.get("")
def list_reels(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return {"items": service.list_reels(limit, offset), "limit": limit, "offset": offset}


@reels_router.get("/{reel_code}")
def reel_detail(reel_code: str, _user=Depends(current_user)):
    return service.reel_detail(reel_code)


@reels_router.post("/{reel_code}/plan")
def plan_reel(reel_code: str, data: ReelPlanInput | None = None, _user=Depends(current_user)):
    return service.plan_reel(reel_code, data.film_codes if data else None)


# ------------------------------------------------------------- scan-gate audit

@outsourcing_router.post("/audit")
def audit(data: AuditInput, _user=Depends(current_user)):
    return service.audit_input(data, _user["id"])


# Readable alias for the same adjudication endpoint.
outsourcing_router.add_api_route("/scan-gate", audit, methods=["POST"])


@outsourcing_router.get("/audits")
def list_audits(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(require(Role.REVIEWER)),
):
    return {"items": service.list_audits(limit, offset), "limit": limit, "offset": offset}


# ------------------------------------------------------------------ handovers

@outsourcing_router.post("/handovers", status_code=201)
def issue_handover(
    data: HandoverInput,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    return service.issue_handover(data, user["id"], idempotency_key)


@outsourcing_router.get("/handovers")
def list_handovers(
    reel_code: str | None = None,
    status: str | None = Query(default=None, pattern="^(issued|read_back|cancelled)$"),
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return {"items": service.list_handovers(reel_code, status, limit, offset),
            "limit": limit, "offset": offset}


@outsourcing_router.get("/handovers/{handover_id}")
def handover_detail(handover_id: UUID, _user=Depends(current_user)):
    return service.get_handover(handover_id)


@outsourcing_router.post("/handovers/{handover_id}/readback")
def read_back(handover_id: UUID, data: ReadBackInput, user=Depends(require(Role.REVIEWER))):
    return service.read_back(handover_id, data, user["id"])


# Alias matching the "release the sheet" vocabulary of the existing release API.
outsourcing_router.add_api_route(
    "/handovers/{handover_id}/release", read_back, methods=["POST"],
)

# Singular-path aliases for the same workflow (mounted under both namespaces).
outsourcing_router.add_api_route("/handover", issue_handover, methods=["POST"], status_code=201)
outsourcing_router.add_api_route("/handover/{handover_id}", handover_detail, methods=["GET"])
outsourcing_router.add_api_route("/handover/{handover_id}/readback", read_back, methods=["POST"])
outsourcing_router.add_api_route("/handover/{handover_id}/release", read_back, methods=["POST"])

# Delivery / trip vocabulary aliases for the same handover-sheet resource.
for alias_path in ("/deliveries", "/trips"):
    outsourcing_router.add_api_route(alias_path, issue_handover, methods=["POST"], status_code=201)
    outsourcing_router.add_api_route(alias_path, list_handovers, methods=["GET"])
    outsourcing_router.add_api_route(f"{alias_path}/{{handover_id}}", handover_detail, methods=["GET"])
    outsourcing_router.add_api_route(f"{alias_path}/{{handover_id}}/readback", read_back, methods=["POST"])
    outsourcing_router.add_api_route(f"{alias_path}/{{handover_id}}/release", read_back, methods=["POST"])

# Additional top-level-style aliases for the parity adjudication.
outsourcing_router.add_api_route("/parity-audit", audit, methods=["POST"])
outsourcing_router.add_api_route("/scan_gate_audit", audit, methods=["POST"])
