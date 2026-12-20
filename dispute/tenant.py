"""Client rules: what happens to a record after the AI extracts it.

The AI extracts the same fields for every client. Each client then decides,
in ordinary code, what to clean, what to reject and what to call each field.
A client is called a "tenant". This file has the base class and one example
client, Acme Finserv (fictional, with dummy values).

Order of steps for each record:
    normalize -> validate -> derive -> dedupe_key -> to_output
"""

from __future__ import annotations

import re
from abc import ABC
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

from dispute.models import Channel, FieldSpec
from dispute.toolkit import (
    clean_date,
    clean_int,
    clean_number,
    fullmatch_any,
    has_prefix,
    in_list,
    strip_or_none,
    upper,
)

#: One record in flight: flat, snake_case, standard field names plus this
#: tenant's extras, plus whatever the wrapper itself adds in `derive`.
Record = dict[str, Any]

_DROP_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


@dataclass(frozen=True)
class RecordContext:
    """Background information about a record: which client, channel and email thread."""

    tenant_slug: str
    channel: Channel
    conversation_id: str
    subject: str | None = None
    received_at: datetime | None = None


@dataclass(frozen=True)
class Keep:
    """Answer from validate(): this record is good."""


@dataclass(frozen=True)
class Drop:
    """Answer from validate(): throw this record away, and why."""

    reason: str

    def __post_init__(self) -> None:
        """Make sure the reason is a short label such as "missing_utr"."""
        if not _DROP_REASON_RE.match(self.reason):
            raise ValueError(
                f"drop reason {self.reason!r} must be a short lower_snake_case slug "
                "(it becomes a Prometheus label value)"
            )


Verdict = Keep | Drop


@dataclass(frozen=True)
class TenantWrapper(ABC):
    """Base class for client rules. Override only the steps a client needs."""

    #: Short name used in logs, storage keys and the database.
    slug: ClassVar[str]

    #: Who the draft-reply agent writes as, and how it signs.
    company_name: ClassVar[str] = "our company"
    reply_signature: ClassVar[str] = "Regards,\nDispute Resolution Team"

    #: Every reason this wrapper may return from `validate`, declared up front.
    #: Keeps the set of metric label values knowable up front.
    drop_reasons: ClassVar[frozenset[str]] = frozenset()

    def extra_fields(self) -> Sequence[FieldSpec]:
        """Extra fields this client wants the AI to extract."""
        return ()

    def normalize(self, record: Record, ctx: RecordContext) -> Record:
        """Step 1: clean up the values."""
        return record

    def validate(self, record: Record, ctx: RecordContext) -> Verdict:
        """Step 2: keep the record or drop it."""
        return Keep()

    def derive(self, record: Record, ctx: RecordContext) -> Record:
        """Step 3: add calculated or fixed values."""
        return record

    def dedupe_key(self, record: Record, ctx: RecordContext) -> Hashable | None:
        """Step 4: two records with the same key count as one dispute."""
        return None

    def to_output(self, record: Record, ctx: RecordContext) -> Mapping[str, Any] | None:
        """Step 5: the final shape, using the client's own field names."""
        return record


@dataclass(frozen=True)
class KeptRecord:
    """A record that passed the rules."""
    record: Record  # after normalize and derive — what to_sink_payload receives
    core: Record  # exactly as extracted, before any hook ran


@dataclass(frozen=True)
class DroppedRecord:
    """A record that was rejected, with the reason."""
    record: Record  # as normalize() left it
    reason: str


@dataclass(frozen=True)
class WrapperOutcome:
    """The result of applying the rules to all records of one thread."""
    kept: list[KeptRecord] = field(default_factory=list)
    dropped: list[DroppedRecord] = field(default_factory=list)
    duplicates: int = 0


def apply_wrapper(
    wrapper: TenantWrapper, records: list[Record], ctx: RecordContext
) -> WrapperOutcome:
    """Run every record through the client's steps, in order."""
    kept: list[KeptRecord] = []
    dropped: list[DroppedRecord] = []
    seen: set[Hashable] = set()
    duplicates = 0

    # Handle one record at a time.
    for raw in records:
        normalized = wrapper.normalize(dict(raw), ctx)
        verdict = wrapper.validate(normalized, ctx)
        if isinstance(verdict, Drop):
            dropped.append(DroppedRecord(record=normalized, reason=verdict.reason))
            continue
        derived = wrapper.derive(normalized, ctx)
        key = wrapper.dedupe_key(derived, ctx)
        if key is not None:
            if key in seen:
                duplicates += 1
                continue
            seen.add(key)
        kept.append(KeptRecord(record=derived, core=dict(raw)))

    return WrapperOutcome(kept=kept, dropped=dropped, duplicates=duplicates)


#: The accounts Acme actually owns. A dispute naming anything else belongs to
#: another business and must not enter Acme's payout queue.
# ----- Acme Finserv starts here. All values below are dummy examples. -----
OUR_ACCOUNTS: tuple[str, ...] = ("000111222333", "000111222444")

#: Virtual accounts Acme issues are prefixed rather than enumerated.
VIRTUAL_ACCOUNT_PREFIXES: tuple[str, ...] = ("zacme",)

#: The branch IFSC that identifies an Acme account when the account number
#: itself didn't survive extraction.
OUR_IFSC: tuple[str, ...] = ("DEMO0000001",)

#: A UTR/RRN is one of exactly three lengths depending on the rail that issued
#: it. Anything else is an extraction artefact, not a transaction reference.
# A UTR is a bank transaction reference. It is 12, 16 or 22 characters long.
UTR_PATTERNS: tuple[str, ...] = (
    r"[A-Za-z0-9]{12}",
    r"[A-Za-z0-9]{16}",
    r"[A-Za-z0-9]{22}",
)

#: Constant on every Acme dispute — its portal requires them and they never
#: vary, so asking the model to extract them would only invite hallucination.
STATIC_FIELDS: dict[str, str] = {
    "disputeMode": "Payout",
    "bankName": "Demo Bank",
    "bankDisputeReason": "Cyber Complaint",
    "disputeReason": "CC001 - Cyber complaint lodged by customer",
    "isCyber": "true",
}

#: How the dispute reached Acme, as its portal spells it.
DISPUTE_SOURCE_BY_CHANNEL: dict[Channel, str] = {
    "email": "Email",
    "whatsapp": "WhatsApp",
    "upload": "Upload",
}


EXTRA_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec(
        "district_name",
        "string",
        "District named in the FIR, when given separately from the city",
    ),
    FieldSpec(
        "address",
        "string",
        "Complainant's address exactly as written in the complaint",
    ),
    FieldSpec(
        "bank_complaint_number",
        "string",
        "Complaint number issued by the bank, when different from the FIR "
        "or NCRP acknowledgement number",
    ),
)


#: Core (and derived) field name -> Acme's own name for it.
PORTAL_NAMES: dict[str, str] = {
    # transaction identity
    "utr": "utrRrn",
    "transaction_amount": "transactionAmount",
    "transaction_amount_raw": "transactionAmountRaw",
    "dispute_amount": "disputeAmount",
    "dispute_amount_raw": "disputeAmountRaw",
    "transaction_date": "transactionDate",
    "transaction_date_raw": "transactionDateRaw",
    # the case
    "fir_number": "firNumber",
    "complaint_number": "complaintNumber",
    "acknowledgement_number": "acknowledgementNumber",
    "fir_date": "firDate",
    "fir_date_raw": "firDateRaw",
    "layer": "layer",
    "layer_raw": "layerRaw",
    # complainant
    "complainant_city": "cityName",
    "complainant_state": "stateName",
    # police
    "police_station_name": "policeStationName",
    "police_station_city": "policeStationCity",
    "police_station_state": "policeStationState",
    "police_officer_name": "policeOfficerName",
    "police_officer_contact": "policeOfficerContactNumber",
    "police_officer_email": "policeOfficerEmail",
    # the account
    "bank_account_number": "bankAccountNumber",
    "ifsc_code": "bankifsc",
    # tenant extras
    "district_name": "districtName",
    "address": "address",
    "bank_complaint_number": "bankComplaintNumber",
    # derived
    "virtual_bank_account_number": "VirtualBankAccountNumber",
    "dispute_source": "disputeSource",
    # static fields are already written in Acme's own names. `dispute_reason`
    # has no entry: `derive` replaces it with the fixed `disputeReason` code,
    # so one reaching this map is a bug that should raise.
    **{
        name: name
        for name in ("disputeMode", "bankName", "bankDisputeReason", "disputeReason", "isCyber")
    },
}


class UnmappedFieldError(KeyError):
    """A field has no client name, so it cannot be sent out safely."""


def to_portal_names(record: Mapping[str, Any]) -> dict[str, Any]:
    """Rename our field names to the client's field names."""
    try:
        return {PORTAL_NAMES[key]: value for key, value in record.items()}
    except KeyError as exc:
        raise UnmappedFieldError(
            f"field {exc.args[0]!r} has no Acme portal name — add it to PORTAL_NAMES "
            "in dispute/tenant.py (silently passing it through would "
            "create an unrecognised portal column; dropping it would lose the value)"
        ) from None


class AcmeWrapper(TenantWrapper):
    """The rules for the example client, Acme Finserv."""
    slug = "acme"
    company_name = "Acme Finserv"
    reply_signature = "Regards,\nDispute Resolution Team\nAcme Finserv"
    drop_reasons = frozenset({"missing_utr", "invalid_utr", "account_guard"})

    def extra_fields(self) -> Sequence[FieldSpec]:
        """Ask the AI for three extra fields."""
        return EXTRA_FIELDS

    def normalize(self, record: Record, ctx: RecordContext) -> Record:
        """Tidy the UTR and IFSC, and re-read amounts, dates and layer from the original text."""
        out = dict(record)
        out["utr"] = upper(out.get("utr"))
        out["ifsc_code"] = upper(out.get("ifsc_code"))
        out["bank_account_number"] = strip_or_none(out.get("bank_account_number"))

        # Re-parse the typed fields from the raw span rather than trusting the
        # model's own parse. The model reads "Rs. 45,000/-" as a number without
        # knowing Acme's conventions; `clean_number` is the parse this tenant's
        # portal has always used, and the raw text is kept precisely so a
        # disagreement is recoverable here instead of being lost upstream.
        for name in ("transaction_amount", "dispute_amount"):
            out[name] = _prefer(clean_number(out.get(f"{name}_raw")), out.get(name))
        # A layer is never negative: the model's own value goes through the
        # same check, so neither parse can store "Layer -2" as -2.
        out["layer"] = _prefer(clean_int(out.get("layer_raw")), clean_int(out.get("layer")))
        # Day-first (India) in any common format; the model's value is kept
        # only when the raw text holds no single, possible date.
        for name in ("fir_date", "transaction_date"):
            out[name] = _prefer(clean_date(out.get(f"{name}_raw")), out.get(name))
        return out

    def validate(self, record: Record, ctx: RecordContext) -> Verdict:
        """Keep a record only if it has a valid UTR and belongs to one of our accounts."""
        # Check 1 and 2: the transaction reference exists and has the right length.
        utr = record.get("utr")
        if not utr:
            return Drop("missing_utr")
        if not fullmatch_any(utr, UTR_PATTERNS):
            # A partial match would accept a valid UTR with extraction noise
            # appended, which is exactly what this check exists to catch.
            return Drop("invalid_utr")

        # The account guard — "is this dispute even ours?". A record naming
        # another business's account must never reach Acme's payout queue.
        # Note this reads `bank_account_number` *before* `derive` moves a
        # virtual account out of it; see TenantWrapper's hook-order note.
        # Check 3: is the account ours? Otherwise it is another company's dispute.
        account = record.get("bank_account_number")
        if (
            in_list(account, OUR_ACCOUNTS)
            or has_prefix(account, VIRTUAL_ACCOUNT_PREFIXES)
            or in_list(record.get("ifsc_code"), OUR_IFSC)
        ):
            return Keep()
        return Drop("account_guard")

    def derive(self, record: Record, ctx: RecordContext) -> Record:
        """Add the fixed values the client needs, and move virtual accounts to their own field."""
        out = dict(record)

        # An Acme-issued virtual account lives in its own portal column, not in
        # the real-account column — so it moves rather than being copied.
        account = out.get("bank_account_number")
        if has_prefix(account, VIRTUAL_ACCOUNT_PREFIXES):
            out["virtual_bank_account_number"] = account
            out["bank_account_number"] = None
        else:
            out["virtual_bank_account_number"] = None

        # Acme's portal takes a fixed reason code (in STATIC_FIELDS), never the
        # reason as the document worded it.
        out.pop("dispute_reason", None)
        out.update(STATIC_FIELDS)
        # A channel the platform supports but this map doesn't cover is a bug in
        # this wrapper; raising beats silently writing an empty disputeSource.
        out["dispute_source"] = DISPUTE_SOURCE_BY_CHANNEL[ctx.channel]
        return out

    def dedupe_key(self, record: Record, ctx: RecordContext) -> Hashable | None:
        """One UTR is one transaction, so records sharing a UTR are duplicates."""
        return record.get("utr")

    def to_output(self, record: Record, ctx: RecordContext) -> Mapping[str, Any] | None:
        """Convert to the client's field names."""
        return to_portal_names(record)


def _prefer[T](parsed: T | None, fallback: T | None) -> T | None:
    """Use our own reading of a value, or the AI's if ours found nothing."""
    return parsed if parsed is not None else fallback
