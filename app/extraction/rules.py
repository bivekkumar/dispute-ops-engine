"""Client rules for Acme Finserv (fictional, with dummy values). Plain code, no AI.

For every extracted record:  clean -> check -> add fixed values -> remove
duplicates -> rename to the client's field names.
"""

from __future__ import annotations

from typing import Any

from app.shared.cleaners import (
    clean_date,
    clean_int,
    clean_number,
    fullmatch_any,
    has_prefix,
    in_list,
    strip_or_none,
    upper,
)
from app.sync.service import KeptRow, kept_row

CLIENT_SLUG = "acme"

# Accounts the client owns. A dispute naming any other account is not ours.
OUR_ACCOUNTS = ("000111222333", "000111222444")
VIRTUAL_ACCOUNT_PREFIXES = ("zacme",)
OUR_IFSC = ("DEMO0000001",)

# A UTR (bank transaction reference) is 12, 16 or 22 letters and digits.
UTR_PATTERNS = (r"[A-Za-z0-9]{12}", r"[A-Za-z0-9]{16}", r"[A-Za-z0-9]{22}")

# Values the client's portal always needs. They never come from the AI.
STATIC_FIELDS = {
    "disputeMode": "Payout",
    "bankName": "Demo Bank",
    "bankDisputeReason": "Cyber Complaint",
    "disputeReason": "CC001 - Cyber complaint lodged by customer",
    "isCyber": "true",
}

# Extra fields this client wants, stored separately in the database.
EXTRA_FIELD_NAMES = ("district_name", "address", "bank_complaint_number")

# Our field name -> the client's field name.
PORTAL_NAMES = {
    "utr": "utrRrn",
    "transaction_amount": "transactionAmount",
    "transaction_amount_raw": "transactionAmountRaw",
    "dispute_amount": "disputeAmount",
    "dispute_amount_raw": "disputeAmountRaw",
    "transaction_date": "transactionDate",
    "transaction_date_raw": "transactionDateRaw",
    "fir_number": "firNumber",
    "complaint_number": "complaintNumber",
    "acknowledgement_number": "acknowledgementNumber",
    "fir_date": "firDate",
    "fir_date_raw": "firDateRaw",
    "layer": "layer",
    "layer_raw": "layerRaw",
    "complainant_city": "cityName",
    "complainant_state": "stateName",
    "police_station_name": "policeStationName",
    "police_station_city": "policeStationCity",
    "police_station_state": "policeStationState",
    "police_officer_name": "policeOfficerName",
    "police_officer_contact": "policeOfficerContactNumber",
    "police_officer_email": "policeOfficerEmail",
    "bank_account_number": "bankAccountNumber",
    "ifsc_code": "bankifsc",
    "district_name": "districtName",
    "address": "address",
    "bank_complaint_number": "bankComplaintNumber",
    "virtual_bank_account_number": "VirtualBankAccountNumber",
    "dispute_source": "disputeSource",
    **{name: name for name in STATIC_FIELDS},
}


def clean(record: dict[str, Any]) -> dict[str, Any]:
    """Tidy the values, re-reading amounts, dates and layer from the original text."""
    out = dict(record)
    out["utr"] = upper(out.get("utr"))
    out["ifsc_code"] = upper(out.get("ifsc_code"))
    out["bank_account_number"] = strip_or_none(out.get("bank_account_number"))
    # Our own reading wins; the model's value is used only if we find nothing.
    for name, read in (
        ("transaction_amount", clean_number),
        ("dispute_amount", clean_number),
        ("transaction_date", clean_date),
        ("fir_date", clean_date),
    ):
        ours = read(out.get(f"{name}_raw"))
        out[name] = ours if ours is not None else out.get(name)
    layer = clean_int(out.get("layer_raw"))
    out["layer"] = layer if layer is not None else clean_int(out.get("layer"))
    return out


def why_drop(record: dict[str, Any]) -> str | None:
    """Return the reason to reject a record, or None to keep it."""
    if not record.get("utr"):
        return "missing_utr"
    if not fullmatch_any(record["utr"], UTR_PATTERNS):
        return "invalid_utr"
    # Is this dispute even ours?
    account = record.get("bank_account_number")
    if (
        in_list(account, OUR_ACCOUNTS)
        or has_prefix(account, VIRTUAL_ACCOUNT_PREFIXES)
        or in_list(record.get("ifsc_code"), OUR_IFSC)
    ):
        return None
    return "account_guard"


def add_fixed_values(record: dict[str, Any]) -> dict[str, Any]:
    """Add what the client's portal needs, and move virtual accounts to their own field."""
    out = dict(record)
    account = out.get("bank_account_number")
    virtual = has_prefix(account, VIRTUAL_ACCOUNT_PREFIXES)
    out["virtual_bank_account_number"] = account if virtual else None
    if virtual:
        out["bank_account_number"] = None
    # The portal takes a fixed reason code, not the document's wording.
    out.pop("dispute_reason", None)
    out.update(STATIC_FIELDS)
    out["dispute_source"] = "Email"
    return out


def apply_rules(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Run all the rules. Returns (kept, dropped)."""
    kept, dropped, seen = [], [], set()
    for raw in records:
        record = clean(raw)
        if reason := why_drop(record):
            dropped.append({"record": record, "reason": reason})
            continue
        # One UTR is one transaction.
        if record["utr"] in seen:
            continue
        seen.add(record["utr"])
        final = add_fixed_values(record)
        output = {PORTAL_NAMES[key]: value for key, value in final.items()}
        kept.append({"record": final, "output": output})
    return kept, dropped


def database_row(item: dict[str, Any]) -> KeptRow:
    """Turn one kept record into the row the scheduled sync saves."""
    return kept_row(item["record"], item["output"], EXTRA_FIELD_NAMES)
