"""Outsourcing scan-gate, reel split delivery and handover sheet workflow."""
import logging
from datetime import datetime, timezone
from uuid import uuid4

from psycopg import errors as pg_errors

from src.database import pool
from src.domain import outsourcing as gate
from src.errors import Problem
from src.models import audit, datasets, outsourcing as store, runs
from src.schemas.outsourcing import (
    AuditInput,
    FilmRegisterInput,
    HandoverInput,
    ReadBackInput,
    VendorReadingIngestInput,
)

logger = logging.getLogger(__name__)

# A handover sheet may only release films that appear on its manifest.
SCOPE_CODE = "film_not_on_handover"


# --------------------------------------------------------------------------- audit

def _summary_view(summary: dict, *, audit_id=None) -> dict:
    view = dict(summary)
    if audit_id is not None:
        view["audit_id"] = str(audit_id)
    return view


def run_audit(payloads, *, derive_vendor=True, actor_id=None, mode="ledger",
              persist=False, run_id=None, dataset_id=None, reel_id=None):
    summary = gate.audit_samples(payloads, derive_vendor=derive_vendor)
    audit_id = None
    if persist:
        audit_id = uuid4()
        with pool.connection() as conn:
            store.insert_scan_audit(
                conn, audit_id=audit_id, actor_id=actor_id, mode=mode,
                summary=summary, results=summary["items"],
                run_id=run_id, dataset_id=dataset_id, reel_id=reel_id,
            )
            if actor_id is not None:
                audit.record(conn, actor_id, "outsourcing.scan_audited", audit_id, {
                    "mode": mode, "total": summary["total"], "allowed": summary["allowed"],
                    "mismatched": summary["mismatched"], "missing": summary["missing"],
                    "elapsed_ms": summary["elapsed_ms"],
                })
    return _summary_view(summary, audit_id=audit_id)


def audit_input(data: AuditInput, actor_id):
    if data.samples is not None:
        payloads = [sample.judgment_payload() for sample in data.samples]
        dataset_id = None
    else:
        with pool.connection() as conn:
            dataset = datasets.retrieve(conn, data.dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        payloads = [dict(row) for row in dataset["rows"]]
        dataset_id = dataset["id"]
    return run_audit(
        payloads, derive_vendor=data.derive_vendor, actor_id=actor_id,
        mode="ledger", persist=data.persist, dataset_id=dataset_id,
    )


def audit_run(run_id, actor_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        dataset = datasets.retrieve(conn, run["dataset_id"])
    if dataset is None:
        raise Problem(404, "dataset_missing", "Observation batch was not found.")
    payloads = [dict(row) for row in dataset["rows"]]
    result = run_audit(
        payloads, derive_vendor=True, actor_id=actor_id, mode="run",
        persist=True, run_id=run_id, dataset_id=dataset["id"],
    )
    result["run_id"] = str(run_id)
    result["dataset_id"] = str(dataset["id"])
    return result


def list_audits(limit, offset):
    with pool.connection() as conn:
        return store.list_scan_audits(conn, limit, offset)


# ----------------------------------------------------------------- film registry

def _dataset_payloads(dataset, vendor_readings):
    payloads = []
    for row in dataset["rows"]:
        payload = {key: row[key] for key in gate.FIELDS}
        payload["id"] = row["id"]
        if vendor_readings is not None and row["id"] in vendor_readings:
            reading = vendor_readings[row["id"]]
            payload["vendor_reading"] = reading.model_dump() if reading is not None else None
        payloads.append(payload)
    return payloads


def register_films(data: FilmRegisterInput, actor_id):
    dataset_id = data.dataset_id
    if data.samples is not None:
        payloads = [sample.judgment_payload() for sample in data.samples]
    else:
        with pool.connection() as conn:
            dataset = datasets.retrieve(conn, data.dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        vendor_map = data.vendor_readings or {}
        payloads = _dataset_payloads(dataset, vendor_map or None)
        dataset_id = dataset["id"]

    summary = gate.audit_samples(payloads, derive_vendor=True)
    judgments = {item["id"]: item for item in summary["items"]}

    with pool.connection() as conn:
        reel = store.upsert_reel(
            conn, data.reel_code, label=data.reel_label,
            dataset_id=dataset_id, actor_id=actor_id,
        )
        film_rows = []
        for seq, payload in enumerate(payloads):
            item = judgments[str(payload["id"])]
            row = store.upsert_film(
                conn,
                code=item["id"], reel_id=reel["id"], dataset_id=dataset_id,
                seq=seq, urgent=item.get("urgent", bool(payload.get("urgent", False))),
                judgment=item,
            )
            film_rows = film_rows or []
            film_rows.append(row)
        audit_id = uuid4()
        store.insert_scan_audit(
            conn, audit_id=audit_id, actor_id=actor_id, mode="ledger",
            summary=summary, results=summary["items"], dataset_id=dataset_id, reel_id=reel["id"],
        )
        audit.record(conn, actor_id, "outsourcing.films_registered", reel["id"], {
            "reel_code": data.reel_code, "films": summary["total"],
            "allowed": summary["allowed"], "mismatched": summary["mismatched"],
            "missing": summary["missing"],
        })
    return {
        "reel": reel,
        "reel_code": data.reel_code,
        "audit": _summary_view(summary, audit_id=audit_id),
        "films": [_film_view(row) for row in film_rows],
    }


def ingest_vendor_readings(data: VendorReadingIngestInput, actor_id):
    """Record actual two-decimal vendor readings and re-run parity."""
    updated = []
    with pool.connection() as conn:
        for entry in data.readings:
            film = store.get_film_by_code(conn, entry.id)
            if film is None:
                raise Problem(404, "film_missing", f"Film {entry.id} is not registered.")
            sample = {
                "id": film["code"],
                **{field: film["in_house_reading"][field] for field in gate.FIELDS},
                "vendor_reading": entry.vendor_reading.model_dump(),
            }
            judgment = gate.judge_sample(sample)
            row = store.update_vendor_judgment(conn, film["id"], judgment)
            updated.append(_film_view(row))
        audit.record(conn, actor_id, "outsourcing.vendor_readings_ingested", data.reel_code or "films", {
            "readings": len(data.readings),
        })
    return {"updated": len(updated), "films": updated}


def _film_view(row):
    view = dict(row)
    view["film_id"] = str(row["id"])
    view["film_code"] = row["code"]
    view["allowed_for_scan"] = bool(row["scan_allowed"])
    return view


def list_films(**filters):
    limit = filters.pop("limit", 100)
    offset = filters.pop("offset", 0)
    with pool.connection() as conn:
        total = store.count_films(conn, **filters)
        rows = store.list_films(conn, limit=limit, offset=offset, **filters)
    return {"total": total, "limit": limit, "offset": offset, "items": [_film_view(row) for row in rows]}


def film_detail(code):
    with pool.connection() as conn:
        row = store.get_film_by_code(conn, code)
    if row is None:
        raise Problem(404, "film_missing", f"Film {code} was not found in the registry.")
    return _film_view(row)


def list_reels(limit, offset):
    with pool.connection() as conn:
        return store.list_reels(conn, limit, offset)


def reel_detail(code):
    with pool.connection() as conn:
        reel = store.get_reel_by_code(conn, code)
        if reel is None:
            raise Problem(404, "reel_missing", f"Reel {code} was not found.")
        films = store.list_films(conn, reel_code=code, limit=5000, offset=0)
        events = store.list_reassembly_events(conn, reel["id"])
    view = dict(reel)
    view["films"] = [_film_view(row) for row in films]
    view["reassembly_events"] = events
    view["split"] = reel["assembly_state"] == "split"
    return view


def plan_reel(code, film_codes=None):
    with pool.connection() as conn:
        reel = store.get_reel_by_code(conn, code)
        if reel is None:
            raise Problem(404, "reel_missing", f"Reel {code} was not found.")
        films = store.list_films(conn, reel_code=code, limit=5000, offset=0)
    registry = [
        {
            "code": row["code"], "scan_allowed": row["scan_allowed"],
            "location": row["location"], "active_handover_id": row["current_handover_id"],
            "parity": row["parity"], "urgent": row["urgent"],
        }
        for row in films
    ]
    try:
        plan = gate.plan_delivery(registry, reel_code=code, selected_codes=film_codes)
    except ValueError as error:
        raise Problem(422, "delivery_plan_invalid", str(error)) from None
    return {"reel": dict(reel), "plan": plan.as_dict()}


# ------------------------------------------------------------------ handovers

def _sheet_view(conn, handover_id):
    handover = store.get_handover(conn, handover_id)
    if handover is None:
        raise Problem(404, "handover_missing", "Handover sheet was not found.")
    items = store.list_items(conn, handover_id)
    item_views = []
    released = 0
    for item in items:
        view = dict(item)
        view["item_id"] = str(item["id"])
        view["film_id"] = str(item["film_id"])
        view["film_code"] = item["film_code"]
        view["released"] = item["released_at"] is not None
        if item["released_at"] is not None:
            released += 1
        item_views.append(view)
    sheet = dict(handover)
    sheet["handover_id"] = str(handover["id"])
    sheet["handover_no"] = handover["trip_no"]
    sheet["items"] = item_views
    sheet["manifest_codes"] = [item["film_code"] for item in items]
    sheet["released_count"] = released
    sheet["all_released"] = bool(items) and released == len(items)
    return sheet


def issue_handover(data: HandoverInput, actor_id, header_key=None):
    key = data.idempotency_key or header_key
    with pool.connection() as conn:
        reel = store.get_reel_by_code(conn, data.reel_code, lock=True)
        if reel is None:
            raise Problem(404, "reel_missing", f"Reel {data.reel_code} was not found.")

        # Retry / duplicate submission with the same key returns the original sheet.
        if key:
            existing = store.get_handover_by_key(conn, actor_id, key)
            if existing is not None:
                sheet = _sheet_view(conn, existing["id"])
                sheet["created"] = False
                sheet["idempotent_replay"] = True
                return sheet

        all_films = store.list_films(conn, reel_code=data.reel_code, limit=5000, offset=0)
        total_in_reel = len(all_films)

        if data.film_codes:
            codes = list(dict.fromkeys(data.film_codes))
        else:
            codes = [
                row["code"] for row in all_films
                if row["scan_allowed"]
                and row["location"] in ("in_house", "returned")
                and row["current_handover_id"] is None
            ]
            if not codes:
                raise Problem(409, "no_deliverable_films",
                              "No gate-cleared films are available to ship from this reel.")

        locked = store.lock_films_by_codes(conn, codes)
        if len(locked) != len(codes):
            found = {row["code"] for row in locked}
            missing = [code for code in codes if code not in found]
            raise Problem(404, "film_missing", f"Films not found: {', '.join(missing)}")

        wrong_reel = [row["code"] for row in locked if row["reel_id"] != reel["id"]]
        if wrong_reel:
            raise Problem(409, "film_reel_mismatch",
                           f"Films belong to another reel: {', '.join(wrong_reel)}")

        blocked = [
            f"{row['code']}({','.join(row.get('reasons') or [row['parity']]) or row['parity']})"
            for row in locked if not row["scan_allowed"]
        ]
        if blocked:
            raise Problem(409, "scan_gate_blocked",
                          "Outsourcing scan-start gate rejected: " + "; ".join(blocked))

        already = [row["code"] for row in locked
                   if row["location"] == "handed_out" or row["current_handover_id"] is not None]
        if already:
            raise Problem(409, "film_already_handed",
                          f"Films are already on an open handover: {', '.join(already)}")

        plan = gate.plan_delivery(
            [{"code": row["code"], "scan_allowed": True, "location": row["location"],
              "active_handover_id": row["current_handover_id"]} for row in all_films],
            reel_code=data.reel_code, selected_codes=codes,
        )

        handover_id = uuid4()
        trip_no = f"TRIP-{datetime.now(timezone.utc):%Y%m%d}-{handover_id.hex[:8].upper()}"
        try:
            handover = store.insert_handover(
                conn, handover_id=handover_id, trip_no=trip_no, reel_id=reel["id"],
                actor_id=actor_id, key=key, note=data.note, film_count=len(codes),
                split_reel=plan.split, extra_reassembly=plan.extra_reassembly,
            )
        except pg_errors.UniqueViolation:
            # Concurrent insert with the same idempotency key (or a race on a
            # unique constraint) -- replay the winner instead of duplicating.
            conn.rollback()
            if key:
                winner = store.get_handover_by_key(conn, actor_id, key)
                if winner is not None:
                    sheet = _sheet_view(conn, winner["id"])
                    sheet["created"] = False
                    sheet["idempotent_replay"] = True
                    return sheet
            raise Problem(409, "handover_conflict", "A concurrent issuance conflicted; retry the request.") from None

        if handover is None:
            winner = store.get_handover_by_key(conn, actor_id, key) if key else None
            if winner is not None:
                sheet = _sheet_view(conn, winner["id"])
                sheet["created"] = False
                sheet["idempotent_replay"] = True
                return sheet
            raise Problem(409, "handover_conflict", "Handover could not be issued.")

        items = [
            {"id": row["id"], "reel_id": reel["id"], "seq": index}
            for index, row in enumerate(locked)
        ]
        try:
            store.insert_items(conn, handover_id, items)
        except pg_errors.UniqueViolation:
            raise Problem(409, "film_already_handed",
                           "Concurrent issuance placed a film on another live trip; no duplicate delivery was created.") from None

        store.set_location(conn, [row["id"] for row in locked], "handed_out", handover_id)

        if plan.split:
            store.mark_reel_split(conn, reel["id"], plan.extra_reassembly)
            store.insert_reassembly_event(conn, reel["id"], handover_id, "split_incurred", {
                "trip_no": trip_no,
                "delivered": codes,
                "retained_codes": plan.retained_codes,
                "extra_reassembly": plan.extra_reassembly,
                "reason": "partial reel delivery; urgent cleared films shipped before blocked remainder",
            })

        audit.record(conn, actor_id, "outsourcing.handover_issued", handover_id, {
            "trip_no": trip_no, "reel_code": data.reel_code,
            "film_count": len(codes), "split_reel": plan.split,
            "extra_reassembly": plan.extra_reassembly,
            "film_codes": codes, "idempotency_key": key,
        })
        sheet = _sheet_view(conn, handover_id)
        sheet["created"] = True
        return sheet


def list_handovers(reel_code=None, status=None, limit=30, offset=0):
    with pool.connection() as conn:
        return store.list_handovers(conn, reel_code=reel_code, status=status, limit=limit, offset=offset)


def get_handover(handover_id):
    with pool.connection() as conn:
        return _sheet_view(conn, handover_id)


def read_back(handover_id, data: ReadBackInput, actor_id):
    with pool.connection() as conn:
        handover = store.get_handover(conn, handover_id, lock=True)
        if handover is None:
            raise Problem(404, "handover_missing", "Handover sheet was not found.")
        if handover["status"] == "cancelled":
            raise Problem(409, "handover_cancelled", "A cancelled handover sheet cannot release films.")

        items = store.list_items(conn, handover_id, lock=True)
        by_code = {item["film_code"]: item for item in items}
        by_id = {str(item["film_id"]): item for item in items}
        manifest_codes = [item["film_code"] for item in items]

        requested: list[str] = []
        if data.film_codes:
            requested.extend(str(code) for code in data.film_codes)
        if data.film_ids:
            for film_id in data.film_ids:
                item = by_id.get(str(film_id))
                if item is None:
                    raise Problem(409, SCOPE_CODE,
                                   f"Film {film_id} is not on handover {handover['trip_no']}; "
                                   "the read-back sheet can only release this trip's films.")
                requested.append(item["film_code"])
        if not requested:
            requested = [item["film_code"] for item in items if item["released_at"] is None]

        try:
            targets = gate.assert_manifest_scope(manifest_codes, requested)
        except ValueError as error:
            raise Problem(409, SCOPE_CODE, str(error)) from None

        readings = data.readings or {}
        released_film_ids = []
        released_codes = []
        for code in targets:
            item = by_code[code]
            if item["released_at"] is not None:
                released_codes.append(code)
                released_film_ids.append(item["film_id"])
                continue
            read_back = readings[code].model_dump() if code in readings else None
            updated = store.release_item(conn, item["id"], actor_id, read_back)
            if updated is not None:
                released_film_ids.append(updated["film_id"])
                released_codes.append(code)

        if released_film_ids:
            store.set_location(conn, released_film_ids, "returned", None)

        remaining_live = [item for item in items if item["released_at"] is None]
        # Re-read release state for the items we just updated.
        fresh = store.list_items(conn, handover_id)
        all_done = all(item["released_at"] is not None or item["voided_at"] is not None for item in fresh)
        if all_done and handover["status"] == "issued":
            store.mark_read_back(conn, handover_id)
            reel = store.get_reel_by_code(conn, handover["reel_code"])
            out_count = conn.execute(
                "SELECT count(*) AS n FROM films WHERE reel_id=%s AND location='handed_out'",
                (handover["reel_id"],),
            ).fetchone()["n"]
            if reel is not None and reel["assembly_state"] == "split" and out_count == 0:
                store.mark_reel_reassembled(conn, reel["id"])
                store.insert_reassembly_event(conn, reel["id"], handover_id, "reassembled", {
                    "trip_no": handover["trip_no"], "released_codes": released_codes,
                })

        audit.record(conn, actor_id, "outsourcing.readback_released", handover_id, {
            "trip_no": handover["trip_no"], "released_codes": released_codes,
            "scope": "manifest_only",
        })
        return _sheet_view(conn, handover_id)
