"""Create the three local accounts and deterministic observations once."""
import json

from src.config import settings
from src.database import pool
from src.domain.contract import SAMPLE_FILE
from src.domain.fixture import sample_rows
from src.domain.outsourcing import round_two_float
from src.enums import Role
from src.models import datasets, outsourcing as store, users
from src.schemas.datasets import DatasetInput
from src.schemas.outsourcing import FilmRegisterInput, FilmSampleInput, VendorReading
from src.security import password_digest
from src.services.datasets import prepare
from src.services import outsourcing as outsourcing_service

REEL_CODE = "reel-F38"
# Deterministic ledger incidents: films the outsourcing station never measured.
MISSING_VENDOR = {"film-sp-017", "film-sp-088", "film-sp-143"}
# Urgent cleared films used to demonstrate split delivery prioritisation.
URGENT_FILMS = {"film-sp-001", "film-sp-002", "film-sp-005"}
# Crafted two-decimal boundary ledger entries that reproduce the precision
# divergence: archive rule says slow, the vendor's 2dp view routes standard.
CRAFTED_MISMATCH = {
    "film-sp-044": {"seam_um": 156.00, "curl_mm": 0.30, "adhesive_score": 20.00},
    "film-sp-090": {"seam_um": 120.00, "curl_mm": 7.90, "adhesive_score": 85.66},
    "film-sp-161": {"seam_um": 156.00, "curl_mm": 0.50, "adhesive_score": 25.00},
    "film-sp-003": {"seam_um": 100.00, "curl_mm": 7.90, "adhesive_score": 84.70},
}


def build_outsourcing_input(dataset_id=None):
    samples = []
    for row in sample_rows():
        code = row["id"]
        common = {
            "id": code,
            "reel_code": REEL_CODE,
            "urgent": code in URGENT_FILMS,
            "seam_um": row["seam_um"],
            "curl_mm": row["curl_mm"],
            "adhesive_score": row["adhesive_score"],
        }
        if code in MISSING_VENDOR:
            samples.append(FilmSampleInput(**common, vendor_reading=None))
        elif code in CRAFTED_MISMATCH:
            samples.append(FilmSampleInput(**common, vendor_reading=VendorReading(**CRAFTED_MISMATCH[code])))
        else:
            # The vendor instrument reports the same measurements at 2 dp.
            vendor = VendorReading(
                seam_um=round_two_float(row["seam_um"]),
                curl_mm=round_two_float(row["curl_mm"]),
                adhesive_score=round_two_float(row["adhesive_score"]),
            )
            samples.append(FilmSampleInput(**common, vendor_reading=vendor))
    return FilmRegisterInput(
        reel_code=REEL_CODE, reel_label=SAMPLE_FILE,
        samples=samples, dataset_id=dataset_id,
    )


def seed_outsourcing(dataset_id=None):
    with pool.connection() as conn:
        reel = store.get_reel_by_code(conn, REEL_CODE)
        if reel is not None:
            count = conn.execute("SELECT count(*) AS n FROM films WHERE reel_id=%s", (reel["id"],)).fetchone()["n"]
            if count >= 180:
                return {"outsourcing": "already seeded", "reel_code": REEL_CODE, "films": count}
    result = outsourcing_service.register_films(build_outsourcing_input(dataset_id), None)
    audit = result["audit"]
    return {
        "outsourcing": "seeded", "reel_code": REEL_CODE,
        "films": audit["total"], "allowed": audit["allowed"],
        "mismatched": audit["mismatched"], "missing": audit["missing"],
    }


def seed():
    if len(settings.demo_password) < 12:
        raise RuntimeError("Set DEMO_PASSWORD before seeding.")
    rows, checksum = prepare(DatasetInput(name=SAMPLE_FILE, rows=sample_rows()))
    with pool.connection() as conn:
        for role in Role:
            if users.by_username(conn, role.value) is None:
                users.insert(conn, role.value, role.value, password_digest(settings.demo_password))
        dataset, _created = datasets.insert(conn, SAMPLE_FILE, checksum, rows, None)
        users_count = conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"]
        datasets_count = conn.execute("SELECT count(*) AS n FROM datasets").fetchone()["n"]
    outsourcing = seed_outsourcing(dataset["id"] if dataset else None)
    return {"users": users_count, "datasets": datasets_count, **outsourcing}


if __name__ == "__main__":
    pool.open(wait=True)
    try:
        print(json.dumps(seed(), ensure_ascii=False))
    finally:
        pool.close()
