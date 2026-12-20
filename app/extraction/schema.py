"""The form the model fills in for every dispute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


# Base class: the model may not add fields of its own.
class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# "raw" is the text as written, "value" is how the model understood it.
class Amount(Strict):
    raw: str | None
    value: float | None


class Date(Strict):
    raw: str | None
    value: str | None


class Layer(Strict):
    raw: str | None
    value: int | None


# One dispute. Every field may be empty; the client rules decide what is required.
class DisputeRecord(Strict):
    utr: str | None
    transaction_amount: Amount
    dispute_amount: Amount
    transaction_date: Date
    fir_number: str | None
    complaint_number: str | None
    acknowledgement_number: str | None
    fir_date: Date
    dispute_reason: str | None
    layer: Layer
    complainant_city: str | None
    complainant_state: str | None
    police_station_name: str | None
    police_station_city: str | None
    police_station_state: str | None
    police_officer_name: str | None
    police_officer_contact: str | None
    police_officer_email: str | None
    bank_account_number: str | None
    ifsc_code: str | None
    # Extra fields for this client.
    district_name: str | None
    address: str | None
    bank_complaint_number: str | None


# The model's whole answer.
class Disputes(Strict):
    disputes: list[DisputeRecord]


def flatten(record: DisputeRecord) -> dict:
    """Turn each two-part value into ``name`` and ``name_raw``."""
    out = {}
    for name, value in record:
        if isinstance(value, Amount | Date | Layer):
            out[name], out[f"{name}_raw"] = value.value, value.raw
        else:
            out[name] = value
    return out
