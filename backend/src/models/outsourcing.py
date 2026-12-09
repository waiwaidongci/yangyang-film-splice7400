"""SQL access for reels, films, scan audits and outsourcing handovers."""
from uuid import uuid4

from psycopg.types.json import Jsonb


# --------------------------------------------------------------------------- reels

def upsert_reel(conn, code, label=None, dataset_id=None, actor_id=None):
    return conn.execute(
        """
        INSERT INTO reels (id, code, label, dataset_id, created_by)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (code) DO UPDATE SET
            label = COALESCE(EXCLUDED.label, reels.label),
            dataset_id = COALESCE(EXCLUDED.dataset_id, reels.dataset_id),
            updated_at = now()
        RETURNING *
        """,
        (uuid4(), code, label, dataset_id, actor_id),
    ).fetchone()


def get_reel_by_code(conn, code, lock=False):
    statement = "SELECT * FROM reels WHERE code=%s" + (" FOR UPDATE" if lock else "")
    return conn.execute(statement, (code,)).fetchone()


def list_reels(conn, limit, offset):
    return conn.execute(
        """
        SELECT r.*,
               (SELECT count(*) FROM films f WHERE f.reel_id = r.id) AS film_total,
               (SELECT count(*) FROM films f WHERE f.reel_id = r.id AND f.location = 'in_house') AS in_house_count,
               (SELECT count(*) FROM films f WHERE f.reel_id = r.id AND f.location = 'handed_out') AS handed_out_count,
               (SELECT count(*) FROM films f WHERE f.reel_id = r.id AND f.location = 'returned') AS returned_count,
               (SELECT count(*) FROM films f WHERE f.reel_id = r.id AND f.parity = 'match') AS matched_count,
               (SELECT count(*) FROM films f WHERE f.reel_id = r.id AND f.scan_allowed) AS allowed_count
        FROM reels r
        ORDER BY r.created_at DESC, r.id DESC
        LIMIT %s OFFSET %s
        """,
        (limit, offset),
    ).fetchall()


# --------------------------------------------------------------------------- films

def upsert_film(conn, *, code, reel_id, dataset_id, seq, urgent, judgment):
    """Insert or refresh a film's reading/parity snapshot.

    Lifecycle columns (location/current_handover_id) are intentionally not
    overwritten on conflict so re-registering readings never resurrects a
    film that is already on a trip.
    """
    return conn.execute(
        """
        INSERT INTO films (
            id, code, reel_id, dataset_id, seq, urgent,
            in_house_reading, vendor_reading, in_house_route, vendor_route,
            parity, scan_allowed, reasons, crossed_thresholds, location
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'in_house')
        ON CONFLICT (code) DO UPDATE SET
            reel_id = EXCLUDED.reel_id,
            dataset_id = EXCLUDED.dataset_id,
            seq = EXCLUDED.seq,
            urgent = EXCLUDED.urgent,
            in_house_reading = EXCLUDED.in_house_reading,
            vendor_reading = EXCLUDED.vendor_reading,
            in_house_route = EXCLUDED.in_house_route,
            vendor_route = EXCLUDED.vendor_route,
            parity = EXCLUDED.parity,
            scan_allowed = EXCLUDED.scan_allowed,
            reasons = EXCLUDED.reasons,
            crossed_thresholds = EXCLUDED.crossed_thresholds,
            updated_at = now()
        RETURNING *
        """,
        (
            uuid4(), code, reel_id, dataset_id, seq, bool(urgent),
            Jsonb(judgment["in_house_reading"]),
            Jsonb(judgment["vendor_reading"]) if judgment.get("vendor_reading") is not None else None,
            judgment["in_house_route"], judgment.get("vendor_route"),
            judgment["parity"], bool(judgment["scan_allowed"]),
            Jsonb(judgment.get("reasons", [])), Jsonb(judgment.get("crossed_thresholds", [])),
        ),
    ).fetchone()


def get_film_by_code(conn, code):
    return conn.execute(
        """
        SELECT f.*, r.code AS reel_code, r.label AS reel_label
        FROM films f JOIN reels r ON r.id = f.reel_id
        WHERE f.code = %s
        """,
        (code,),
    ).fetchone()


def lock_films_by_codes(conn, codes):
    if not codes:
        return []
    return conn.execute(
        "SELECT * FROM films WHERE code = ANY(%s) ORDER BY code FOR UPDATE",
        (list(codes),),
    ).fetchall()


def _film_where(*, reel_code=None, location=None, parity=None, scan_allowed=None,
                urgent=None, query=None):
    clauses = []
    args: list = []
    if reel_code:
        clauses.append("r.code = %s")
        args.append(reel_code)
    if location:
        clauses.append("f.location = %s")
        args.append(location)
    if parity:
        clauses.append("f.parity = %s")
        args.append(parity)
    if scan_allowed is not None:
        clauses.append("f.scan_allowed = %s")
        args.append(bool(scan_allowed))
    if urgent is not None:
        clauses.append("f.urgent = %s")
        args.append(bool(urgent))
    if query:
        clauses.append("f.code ILIKE %s")
        args.append(f"%{query}%")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, args


def count_films(conn, **filters):
    where, args = _film_where(**filters)
    return conn.execute(
        f"SELECT count(*) AS n FROM films f JOIN reels r ON r.id = f.reel_id {where}",
        args,
    ).fetchone()["n"]


def list_films(conn, *, reel_code=None, location=None, parity=None, scan_allowed=None,
               urgent=None, query=None, limit=30, offset=0):
    where, args = _film_where(
        reel_code=reel_code, location=location, parity=parity,
        scan_allowed=scan_allowed, urgent=urgent, query=query,
    )
    args.extend([limit, offset])
    return conn.execute(
        f"""
        SELECT f.*, r.code AS reel_code, r.label AS reel_label
        FROM films f JOIN reels r ON r.id = f.reel_id
        {where}
        ORDER BY r.code, f.seq, f.code
        LIMIT %s OFFSET %s
        """,
        args,
    ).fetchall()


def update_vendor_judgment(conn, film_id, judgment):
    return conn.execute(
        """
        UPDATE films SET
            vendor_reading = %s, vendor_route = %s, parity = %s,
            scan_allowed = %s, reasons = %s, crossed_thresholds = %s,
            updated_at = now()
        WHERE id = %s
        RETURNING *
        """,
        (
            Jsonb(judgment["vendor_reading"]) if judgment.get("vendor_reading") is not None else None,
            judgment.get("vendor_route"), judgment["parity"], bool(judgment["scan_allowed"]),
            Jsonb(judgment.get("reasons", [])), Jsonb(judgment.get("crossed_thresholds", [])),
            film_id,
        ),
    ).fetchone()


def set_location(conn, film_ids, location, handover_id=None):
    if not film_ids:
        return
    conn.execute(
        "UPDATE films SET location=%s, current_handover_id=%s, updated_at=now() WHERE id = ANY(%s)",
        (location, handover_id, list(film_ids)),
    )


# ----------------------------------------------------------------- scan audits

def insert_scan_audit(conn, *, audit_id, actor_id, mode, summary, results,
                      run_id=None, dataset_id=None, reel_id=None):
    conn.execute(
        """
        INSERT INTO scan_audits (
            id, run_id, dataset_id, reel_id, actor_id, mode,
            total, allowed, blocked, matched, mismatched, missing,
            elapsed_ms, within_limit, results
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            audit_id, run_id, dataset_id, reel_id, actor_id, mode,
            summary["total"], summary["allowed"], summary["blocked"],
            summary["matched"], summary["mismatched"], summary["missing"],
            summary["elapsed_ms"], bool(summary["within_limit"]), Jsonb(results),
        ),
    )


def list_scan_audits(conn, limit, offset):
    return conn.execute(
        """
        SELECT a.*, u.username AS actor
        FROM scan_audits a LEFT JOIN users u ON u.id = a.actor_id
        ORDER BY a.created_at DESC, a.id DESC
        LIMIT %s OFFSET %s
        """,
        (limit, offset),
    ).fetchall()


def get_scan_audit(conn, audit_id):
    return conn.execute("SELECT * FROM scan_audits WHERE id=%s", (audit_id,)).fetchone()


# ------------------------------------------------------------------ handovers

def insert_handover(conn, *, handover_id, trip_no, reel_id, actor_id, key, note,
                    film_count, split_reel, extra_reassembly):
    return conn.execute(
        """
        INSERT INTO handovers (
            id, trip_no, reel_id, issued_by, status, idempotency_key, note,
            film_count, split_reel, extra_reassembly
        ) VALUES (%s,%s,%s,%s,'issued',%s,%s,%s,%s,%s)
        ON CONFLICT (issued_by, idempotency_key) DO NOTHING
        RETURNING *
        """,
        (handover_id, trip_no, reel_id, actor_id, key, note or "", film_count,
         bool(split_reel), int(extra_reassembly)),
    ).fetchone()


def get_handover(conn, handover_id, lock=False):
    statement = """
        SELECT h.*, r.code AS reel_code, r.label AS reel_label, u.username AS issuer
        FROM handovers h
        JOIN reels r ON r.id = h.reel_id
        JOIN users u ON u.id = h.issued_by
        WHERE h.id = %s
    """ + (" FOR UPDATE" if lock else "")
    return conn.execute(statement, (handover_id,)).fetchone()


def get_handover_by_key(conn, actor_id, key):
    return conn.execute(
        """
        SELECT h.*, r.code AS reel_code, r.label AS reel_label, u.username AS issuer
        FROM handovers h
        JOIN reels r ON r.id = h.reel_id
        JOIN users u ON u.id = h.issued_by
        WHERE h.issued_by = %s AND h.idempotency_key = %s
        """,
        (actor_id, key),
    ).fetchone()


def list_handovers(conn, *, reel_code=None, status=None, limit=30, offset=0):
    clauses = []
    args: list = []
    if reel_code:
        clauses.append("r.code = %s")
        args.append(reel_code)
    if status:
        clauses.append("h.status = %s")
        args.append(status)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    args.extend([limit, offset])
    return conn.execute(
        f"""
        SELECT h.*, r.code AS reel_code, r.label AS reel_label, u.username AS issuer
        FROM handovers h
        JOIN reels r ON r.id = h.reel_id
        JOIN users u ON u.id = h.issued_by
        {where}
        ORDER BY h.created_at DESC, h.id DESC
        LIMIT %s OFFSET %s
        """,
        args,
    ).fetchall()


def insert_items(conn, handover_id, items):
    for item in items:
        conn.execute(
            """
            INSERT INTO handover_items (handover_id, film_id, reel_id, seq)
            VALUES (%s,%s,%s,%s)
            """,
            (handover_id, item["id"], item["reel_id"], item.get("seq", 0)),
        )


def list_items(conn, handover_id, lock=False):
    statement = """
        SELECT i.*, f.code AS film_code, f.urgent AS urgent,
               f.parity AS parity, f.scan_allowed AS scan_allowed,
               f.in_house_route AS in_house_route, f.vendor_route AS vendor_route,
               f.in_house_reading AS in_house_reading, f.vendor_reading AS vendor_reading
        FROM handover_items i
        JOIN films f ON f.id = i.film_id
        WHERE i.handover_id = %s
        ORDER BY i.seq, i.id
    """ + (" FOR UPDATE OF i" if lock else "")
    return conn.execute(statement, (handover_id,)).fetchall()


def release_item(conn, item_id, actor_id, read_back=None):
    return conn.execute(
        """
        UPDATE handover_items
        SET released_at = now(), release_by = %s, read_back = COALESCE(%s, read_back)
        WHERE id = %s AND released_at IS NULL AND voided_at IS NULL
        RETURNING id, film_id
        """,
        (actor_id, Jsonb(read_back) if read_back is not None else None, item_id),
    ).fetchone()


def mark_read_back(conn, handover_id):
    return conn.execute(
        "UPDATE handovers SET status='read_back', read_back_at=now() WHERE id=%s RETURNING *",
        (handover_id,),
    ).fetchone()


def mark_cancelled(conn, handover_id):
    conn.execute(
        "UPDATE handover_items SET voided_at=now() WHERE handover_id=%s AND released_at IS NULL",
        (handover_id,),
    )
    return conn.execute(
        "UPDATE handovers SET status='cancelled' WHERE id=%s RETURNING *",
        (handover_id,),
    ).fetchone()


# ------------------------------------------------------------- reel reassembly

def mark_reel_split(conn, reel_id, extra_reassembly):
    return conn.execute(
        """
        UPDATE reels
        SET assembly_state='split',
            extra_reassembly = extra_reassembly + %s,
            reassembly_pending = true,
            updated_at = now()
        WHERE id = %s
        RETURNING *
        """,
        (int(extra_reassembly), reel_id),
    ).fetchone()


def mark_reel_reassembled(conn, reel_id):
    return conn.execute(
        """
        UPDATE reels SET assembly_state='reassembled', reassembly_pending=false, updated_at=now()
        WHERE id=%s RETURNING *
        """,
        (reel_id,),
    ).fetchone()


def insert_reassembly_event(conn, reel_id, handover_id, kind, detail):
    conn.execute(
        "INSERT INTO reassembly_events (reel_id, handover_id, kind, detail) VALUES (%s,%s,%s,%s)",
        (reel_id, handover_id, kind, Jsonb(detail)),
    )


def list_reassembly_events(conn, reel_id):
    return conn.execute(
        "SELECT * FROM reassembly_events WHERE reel_id=%s ORDER BY id DESC", (reel_id,),
    ).fetchall()
