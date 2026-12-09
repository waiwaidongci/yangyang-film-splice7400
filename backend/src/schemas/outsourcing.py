"""Request schemas for the outsourcing scan-gate and handover workflow."""
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.domain.contract import Observation


class VendorReading(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True, allow_inf_nan=False)

    seam_um: float = Field(ge=0, le=300)
    curl_mm: float = Field(ge=0, le=35)
    adhesive_score: float = Field(ge=0, le=100)


class FilmSampleInput(BaseModel):
    """One retained film reading.

    ``vendor_reading`` omitted means the vendor view is derived by rounding
    the archive reading to two decimals; an explicit ``null`` means the sample
    was never collected at the outsourcing station (it still counts and blocks).
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True, allow_inf_nan=False)

    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    reel_code: str | None = Field(default=None, min_length=1, max_length=120)
    urgent: bool = False
    seam_um: float = Field(ge=0, le=300)
    curl_mm: float = Field(ge=0, le=35)
    adhesive_score: float = Field(ge=0, le=100)
    vendor_reading: VendorReading | None = None
    collected: bool | None = None

    def judgment_payload(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "reel_code": self.reel_code,
            "urgent": self.urgent,
            "seam_um": self.seam_um,
            "curl_mm": self.curl_mm,
            "adhesive_score": self.adhesive_score,
        }
        if "vendor_reading" in self.model_fields_set:
            data["vendor_reading"] = self.vendor_reading.model_dump() if self.vendor_reading else None
        if "collected" in self.model_fields_set and self.collected is False:
            data["collected"] = False
        return data


class AuditInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    samples: list[FilmSampleInput] | None = Field(default=None, min_length=1, max_length=5000)
    dataset_id: UUID | None = None
    derive_vendor: bool = True
    persist: bool = False
    reel_code: str | None = Field(default=None, max_length=120)

    @model_validator(mode="before")
    @classmethod
    def _accept_ledger_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "samples" not in data:
                for alias in ("rows", "observations", "records", "items"):
                    if alias in data and data[alias]:
                        data = {**data, "samples": data[alias]}
                        break
        return data

    @model_validator(mode="after")
    def require_source(self):
        if not self.samples and self.dataset_id is None:
            raise ValueError("Provide either samples/rows or dataset_id.")
        return self


class FilmRegisterInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reel_code: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    reel_label: str | None = Field(default=None, max_length=200)
    samples: list[FilmSampleInput] | None = Field(default=None, min_length=1, max_length=5000)
    dataset_id: UUID | None = None
    # Optional ledger for dataset-backed registration: film code -> 2dp reading
    # or null for a sample the vendor never collected.
    vendor_readings: dict[str, VendorReading | None] | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("reel_code") and data.get("reel"):
                data["reel_code"] = data["reel"]
            if data.get("samples") is None:
                for alias in ("rows", "observations", "records"):
                    if data.get(alias):
                        data["samples"] = data[alias]
                        break
        return data

    @model_validator(mode="after")
    def require_source(self):
        if not self.samples and self.dataset_id is None:
            raise ValueError("Provide either samples or dataset_id.")
        return self


class VendorReadingItemInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    vendor_reading: VendorReading


class VendorReadingIngestInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reel_code: str | None = Field(default=None, max_length=120)
    readings: list[VendorReadingItemInput] = Field(min_length=1, max_length=5000)


class HandoverInput(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    reel_code: str = Field(min_length=3, max_length=120, pattern=r"^[^/\\]+$")
    film_codes: list[str] | None = Field(default=None, max_length=5000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=96)
    note: str = Field(default="", max_length=600)
    # When true, only gate-cleared films are shipped and blocked films stay.
    # Explicit film_codes that are not cleared always fail the request.
    auto_select: bool = True

    @model_validator(mode="before")
    @classmethod
    def _accept_aliases(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data = dict(data)
            if not data.get("reel_code") and data.get("reel"):
                data["reel_code"] = data["reel"]
            if data.get("film_codes") is None and data.get("films"):
                films = data["films"]
                if isinstance(films, list) and films and isinstance(films[0], dict):
                    data["film_codes"] = [f.get("code") or f.get("film_code") or f.get("id") for f in films]
                else:
                    data["film_codes"] = films
            if not data.get("idempotency_key") and data.get("idempotencyKey"):
                data["idempotency_key"] = data["idempotencyKey"]
        return data


class ReadBackInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    film_codes: list[str] | None = Field(default=None, max_length=5000)
    film_ids: list[UUID] | None = Field(default=None, max_length=5000)
    note: str = Field(default="", max_length=600)
    # Optional vendor read-back measurements keyed by film code.
    readings: dict[str, VendorReading] | None = None


class ReelPlanInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    film_codes: list[str] | None = Field(default=None, max_length=5000)
