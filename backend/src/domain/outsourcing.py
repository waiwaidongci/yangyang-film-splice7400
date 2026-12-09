"""Outsourcing scan-start gate (外包开扫限制).

The archive keeps full-precision splice readings and a fixed, auditable lane
rule. The outsourcing station (外包台) records readings *and* applies the same
rule at two decimal places. A film may be released for vendor scanning only
when the two sides route it to the same lane.

Every retained sample is judged -- rows the vendor never measured
(``vendor_reading is None`` / ``collected is False``) are returned with
``parity="missing"`` and block scan start instead of being silently dropped.

The module is intentionally pure (stdlib only) so the 180 retained samples can
be adjudicated well inside the two-second budget and unit-tested without a
database.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Iterable, Mapping, Sequence

VENDOR_DECIMALS = 2
AUDIT_LIMIT_SECONDS = 2.0

SLOW = "slow"
STANDARD = "standard"
ROUTES = (SLOW, STANDARD)

MATCH = "match"
MISMATCH = "mismatch"
MISSING = "missing"
PARITIES = (MATCH, MISMATCH, MISSING)

# Block reasons (stable codes used by the API and audit trail).
REASON_ROUTE_MISMATCH = "route_mismatch"
REASON_PRECISION_CROSSING = "precision_rounding_crossed_threshold"
REASON_VENDOR_READING_MISSING = "vendor_reading_missing"

FIELDS: tuple[str, ...] = ("seam_um", "curl_mm", "adhesive_score")

# The shared lane rule -- identical semantics to the deterministic acceptance
# fixture (domain/fixture.py): slow repair lane when the seam thickness
# deviation exceeds 156 um, or when curl exceeds 7.9 mm and adhesive score
# exceeds 41. The archive evaluates it at full precision; the vendor evaluates
# it with every number rounded to two decimal places.
DEFAULT_THRESHOLDS: Mapping[str, str] = {
    "seam_um": "156",
    "curl_mm": "7.9",
    "adhesive_score": "41",
}

TWO_PLACES = Decimal("0.01")


def as_decimal(value: Any) -> Decimal:
    """Convert JSON/float/str input to an exact Decimal via its shortest repr."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def round_two(value: Any) -> Decimal:
    """Round to two decimal places with conventional half-up (四舍五入)."""
    return as_decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def round_two_float(value: Any) -> float:
    return float(round_two(value))


@dataclass(frozen=True)
class LaneRule:
    """The shared routing rule, with thresholds given as decimal strings."""

    thresholds: Mapping[str, str] = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))

    def threshold(self, field: str, vendor_precision: bool = False) -> Decimal:
        raw = Decimal(self.thresholds[field])
        return raw.quantize(TWO_PLACES, rounding=ROUND_HALF_UP) if vendor_precision else raw

    def evaluate(self, reading: Mapping[str, Any], *, vendor_precision: bool = False) -> tuple[str, dict[str, Decimal], dict[str, Decimal]]:
        """Return (route, effective_values, effective_thresholds).

        ``vendor_precision=True`` rounds both readings and thresholds to two
        decimal places, exactly as the outsourcing station's instruments and
        rules represent them.
        """
        values: dict[str, Decimal] = {}
        thresholds: dict[str, Decimal] = {}
        for field in FIELDS:
            number = as_decimal(reading[field])
            threshold = self.threshold(field, vendor_precision)
            if vendor_precision:
                number = number.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
            values[field] = number
            thresholds[field] = threshold
        seam_slow = values["seam_um"] > thresholds["seam_um"]
        combo_slow = values["curl_mm"] > thresholds["curl_mm"] and values["adhesive_score"] > thresholds["adhesive_score"]
        route = SLOW if (seam_slow or combo_slow) else STANDARD
        return route, values, thresholds

    def atomic_predictions(self, reading: Mapping[str, Any], *, vendor_precision: bool) -> dict[str, bool]:
        """Evaluate each atomic comparison of the rule."""
        _, values, thresholds = self.evaluate(reading, vendor_precision=vendor_precision)
        return {
            "seam_um_gt": values["seam_um"] > thresholds["seam_um"],
            "curl_mm_gt": values["curl_mm"] > thresholds["curl_mm"],
            "adhesive_score_gt": values["adhesive_score"] > thresholds["adhesive_score"],
        }


DEFAULT_RULE = LaneRule()


def _vendor_payload(sample: Mapping[str, Any]) -> tuple[Mapping[str, Any] | None, bool]:
    """Extract the vendor (two-decimal) reading from a sample.

    Returns ``(vendor_reading, explicit)``. A present mapping is a measured
    vendor reading; an explicit ``None`` (or ``collected=False``) means the
    sample was never collected at the outsourcing station. When the key is
    absent entirely the caller may derive the vendor view by rounding the
    archive reading.
    """
    if sample.get("collected") is False:
        return None, True
    for key in ("vendor_reading", "vendor"):
        if key in sample:
            return sample[key], True
    return None, False


def judge_sample(sample: Mapping[str, Any], *, derive_vendor: bool = True, rule: LaneRule = DEFAULT_RULE) -> dict[str, Any]:
    """Adjudicate one retained film/sample.

    The returned item always carries the sample id and both route judgments;
    ``scan_allowed`` is true only when a vendor reading exists and the two
    routes agree.
    """
    film_id = str(sample["id"])
    in_house_route, full_values, _ = rule.evaluate(sample, vendor_precision=False)
    full_atomic = rule.atomic_predictions(sample, vendor_precision=False)

    vendor_reading, explicit = _vendor_payload(sample)
    reasons: list[str] = []

    if vendor_reading is None and explicit:
        parity = MISSING
        vendor_route: str | None = None
        vendor_values: dict[str, float] | None = None
        reasons.append(REASON_VENDOR_READING_MISSING)
        crossings: list[str] = []
    elif vendor_reading is None and derive_vendor:
        # No separate vendor ledger entry: the outsourcing station's view of the
        # same measurement is the archive reading truncated/rounded to 2 dp.
        vendor_route, vendor_decimals, _ = rule.evaluate(sample, vendor_precision=True)
        vendor_values = {field: float(vendor_decimals[field]) for field in FIELDS}
        parity = MATCH if vendor_route == in_house_route else MISMATCH
        vendor_atomic = rule.atomic_predictions(sample, vendor_precision=True)
        crossings = [
            name for name in full_atomic
            if full_atomic[name] != vendor_atomic[name]
        ]
        if parity == MISMATCH:
            reasons.append(REASON_ROUTE_MISMATCH)
            if crossings:
                reasons.append(REASON_PRECISION_CROSSING)
    else:
        assert vendor_reading is not None
        vendor_route, vendor_decimals, _ = rule.evaluate(vendor_reading, vendor_precision=True)
        vendor_values = {field: float(round_two(vendor_reading[field])) for field in FIELDS}
        parity = MATCH if vendor_route == in_house_route else MISMATCH
        # Compare atomic predicates on the archive reading rounded to 2 dp vs
        # the full-precision archive rule to locate a rounding boundary crossing.
        rounded_sample = {field: float(round_two(sample[field])) for field in FIELDS}
        rounded_atomic = rule.atomic_predictions(rounded_sample, vendor_precision=False)
        crossings = [name for name in full_atomic if full_atomic[name] != rounded_atomic[name]]
        if parity == MISMATCH:
            reasons.append(REASON_ROUTE_MISMATCH)
            if crossings:
                reasons.append(REASON_PRECISION_CROSSING)

    scan_allowed = parity == MATCH
    return {
        "id": film_id,
        "reel_code": sample.get("reel_code"),
        "urgent": bool(sample.get("urgent", False)),
        "in_house_route": in_house_route,
        "vendor_route": vendor_route,
        "parity": parity,
        "scan_allowed": scan_allowed,
        "reasons": reasons,
        "crossed_thresholds": crossings,
        "in_house_reading": {field: float(full_values[field]) for field in FIELDS},
        "vendor_reading": vendor_values,
        "collected": parity != MISSING,
    }


def audit_samples(
    samples: Sequence[Mapping[str, Any]] | Iterable[Mapping[str, Any]],
    *,
    derive_vendor: bool = True,
    rule: LaneRule = DEFAULT_RULE,
    limit_seconds: float = AUDIT_LIMIT_SECONDS,
) -> dict[str, Any]:
    """Judge every sample and return the bounded audit summary.

    Timing covers adjudication only; callers wrapping HTTP/DB work can measure
    the whole request separately. With 180 samples this is typically a few
    milliseconds.
    """
    rows = list(samples)
    started = time.perf_counter()
    items = [judge_sample(row, derive_vendor=derive_vendor, rule=rule) for row in rows]
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    matched = sum(item["parity"] == MATCH for item in items)
    mismatched = sum(item["parity"] == MISMATCH for item in items)
    missing = sum(item["parity"] == MISSING for item in items)
    allowed = sum(item["scan_allowed"] for item in items)
    elapsed_seconds = elapsed_ms / 1000.0
    return {
        "total": len(items),
        "audited": len(items),
        "matched": matched,
        "same_route": matched,
        "mismatched": mismatched,
        "route_mismatch": mismatched,
        "missing": missing,
        "uncollected": missing,
        "allowed": allowed,
        "approved": allowed,
        "blocked": len(items) - allowed,
        "denied": len(items) - allowed,
        "elapsed_ms": round(elapsed_ms, 3),
        "elapsed_seconds": round(elapsed_seconds, 6),
        "limit_seconds": limit_seconds,
        "within_limit": elapsed_seconds <= limit_seconds,
        "vendor_decimals": VENDOR_DECIMALS,
        "rule": {"fields": list(FIELDS), "thresholds": dict(DEFAULT_THRESHOLDS), "logic": "seam_um > 156 OR (curl_mm > 7.9 AND adhesive_score > 41)"},
        "items": items,
    }


@dataclass(frozen=True)
class DeliveryPlan:
    reel_code: str | None
    selected: list[str]
    retained: list[dict[str, Any]]
    split: bool
    extra_reassembly: int
    deliverable_count: int

    @property
    def retained_codes(self) -> list[str]:
        return [row["code"] for row in self.retained]

    def as_dict(self) -> dict[str, Any]:
        return {
            "reel_code": self.reel_code,
            "selected": self.selected,
            "delivering": self.selected,
            "retained": self.retained,
            "retained_codes": [row["code"] for row in self.retained],
            "split_reel": self.split,
            "split": self.split,
            "extra_reassembly": self.extra_reassembly,
            "reassembly_required": self.split,
            "deliverable_count": self.deliverable_count,
        }


def plan_delivery(
    films: Sequence[Mapping[str, Any]],
    *,
    reel_code: str | None = None,
    selected_codes: Sequence[str] | None = None,
) -> DeliveryPlan:
    """Plan a (possibly split) reel handover.

    ``films`` are registry rows/dicts with ``code``, ``scan_allowed`` and
    ``location``. Without an explicit selection the plan ships every
    gate-cleared film that is currently in the archive; blocked or unmeasured
    films stay in the archive instead of holding the whole reel (which would
    delay urgent films). Shipping a proper subset of a reel incurs exactly one
    extra reassembly (复装).
    """
    by_code = {str(film["code"]): film for film in films}
    reel_total = len(films)

    def shippable(film: Mapping[str, Any]) -> bool:
        return bool(film.get("scan_allowed")) and film.get("location", "in_house") in ("in_house", "returned") and not film.get("active_handover_id")

    if selected_codes is None:
        selected = [str(film["code"]) for film in films if shippable(film)]
    else:
        selected = [str(code) for code in selected_codes]
        unknown = [code for code in selected if code not in by_code]
        if unknown:
            raise ValueError(f"Films not found in reel registry: {', '.join(unknown)}")
        blocked = [code for code in selected if not shippable(by_code[code])]
        if blocked:
            raise ValueError(f"Films are not cleared for outsourcing scan: {', '.join(blocked)}")

    selected_set = set(selected)
    retained = [
        {
            "code": str(film["code"]),
            "reason": film.get("block_reason") or ("scan_gate_blocked" if not film.get("scan_allowed") else "not_selected"),
            "parity": film.get("parity"),
            "location": film.get("location", "in_house"),
            "urgent": bool(film.get("urgent", False)),
        }
        for film in films
        if str(film["code"]) not in selected_set
    ]
    split = 0 < len(selected) < reel_total
    return DeliveryPlan(
        reel_code=reel_code,
        selected=selected,
        retained=retained,
        split=split,
        extra_reassembly=1 if split else 0,
        deliverable_count=len(selected),
    )


def assert_manifest_scope(manifest_codes: Sequence[str], requested_codes: Sequence[str] | None) -> list[str]:
    """Validate a read-back/release request against one trip's manifest.

    The handover sheet may only release films handed out on that trip. Returns
    the ordered, de-duplicated target codes or raises ``ValueError`` listing
    out-of-scope films.
    """
    manifest = list(manifest_codes)
    if requested_codes is None:
        return manifest
    targets: list[str] = []
    for code in requested_codes:
        code = str(code)
        if code not in manifest:
            raise ValueError(f"Film {code} is not on this handover sheet; the sheet can only release this trip's films.")
        if code not in targets:
            targets.append(code)
    return targets
