"""The tenant contract: what a client-specific wrapper may change about a
standard dispute record on its way to that client's sinks.

The platform extracts the same standard record for everybody. Everything after
that — what counts as valid, what gets dropped, what extra values get computed,
what the fields are called on the way out — is this class. A tenant is Python,
not configuration, because these decisions are genuinely programmatic.

A wrapper is instantiated once per process and shared across concurrently
processed conversations, so it must be stateless: hooks take a record and
return a new one, and never mutate ``self``. The base is a frozen dataclass to
make accidental state a runtime error rather than a race.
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
    """Everything about a record's provenance that a hook is allowed to branch
    on. Passed rather than looked up so hooks stay pure and trivially testable."""

    tenant_slug: str
    channel: Channel
    conversation_id: str
    subject: str | None = None
    received_at: datetime | None = None


@dataclass(frozen=True)
class Keep:
    """This record proceeds."""


@dataclass(frozen=True)
class Drop:
    """This record is discarded, and why.

    ``reason`` becomes the ``dispute_records_dropped_total{reason}`` Prometheus
    label, so it is constrained to a short slug: an unbounded reason string
    (one interpolating a UTR, say) would explode metric cardinality.
    """

    reason: str

    def __post_init__(self) -> None:
        if not _DROP_REASON_RE.match(self.reason):
            raise ValueError(
                f"drop reason {self.reason!r} must be a short lower_snake_case slug "
                "(it becomes a Prometheus label value)"
            )


Verdict = Keep | Drop


@dataclass(frozen=True)
class TenantWrapper(ABC):
    """Per-tenant behaviour over the standard record.

    Every hook has a no-op default, so a tenant that only needs the standard
    record delivered as-is is three lines. Hooks run in this order, per record:

        normalize → validate → derive → dedupe_key → to_output

    **That order is load-bearing, not arbitrary.** Validation runs before
    derivation because derivations may consume the very field a check depends
    on: Acme's account guard tests ``bank_account_number`` for a ``zacme``
    prefix, while its own derivation *moves* that value into a separate virtual
    account field and clears the original. Deriving first would hand the guard
    an empty field and silently admit records it exists to reject. Dedupe runs
    after validate (so a dropped record doesn't consume a key) and after derive
    (so a key may be built from a derived value).
    """

    #: Short name used in logs, storage keys and the database.
    slug: ClassVar[str]

    #: Who the draft-reply agent writes as, and how it signs.
    company_name: ClassVar[str] = "our company"
    reply_signature: ClassVar[str] = "Regards,\nDispute Resolution Team"

    #: Every reason this wrapper may return from `validate`, declared up front.
    #: Keeps the set of metric label values knowable up front.
    drop_reasons: ClassVar[frozenset[str]] = frozenset()

    def extra_fields(self) -> Sequence[FieldSpec]:
        """Fields this tenant needs extracted that the standard record lacks.

        Appended to the standard schema for a single extraction call, so the
        model fills them from the same reading of the same document. Must be
        stable — returning a different set per call would rebuild the schema
        and invalidate its cache on every conversation.
        """
        return ()

    def normalize(self, record: Record, ctx: RecordContext) -> Record:
        """Clean values into the shapes this tenant's sinks expect.

        Runs first, so every later hook sees normalized values. Use
        ``dispute.toolkit``; read a typed field's ``<name>_raw`` companion when
        the model's own parse looks wrong.
        """
        return record

    def validate(self, record: Record, ctx: RecordContext) -> Verdict:
        """Keep this record, or drop it with a reason.

        This is where required-ness lives: the core extracts everything as
        nullable, and what a *missing* value means is a tenant judgement.
        """
        return Keep()

    def derive(self, record: Record, ctx: RecordContext) -> Record:
        """Add computed, static and channel-dependent fields."""
        return record

    def dedupe_key(self, record: Record, ctx: RecordContext) -> Hashable | None:
        """What makes two records in one conversation the same dispute.

        ``None`` (the default) means never collapse — every extracted record is
        its own dispute. Returning a value keeps the first record seen with it.
        """
        return None

    def to_output(self, record: Record, ctx: RecordContext) -> Mapping[str, Any] | None:
        """The record's final shape, including this tenant's own field names.

        Returning ``None`` drops it from the response — a record the tenant
        extracted but does not want emitted.
        """
        return record


@dataclass(frozen=True)
class KeptRecord:
    record: Record  # after normalize and derive — what to_sink_payload receives
    core: Record  # exactly as extracted, before any hook ran


@dataclass(frozen=True)
class DroppedRecord:
    record: Record  # as normalize() left it
    reason: str


@dataclass(frozen=True)
class WrapperOutcome:
    kept: list[KeptRecord] = field(default_factory=list)
    dropped: list[DroppedRecord] = field(default_factory=list)
    duplicates: int = 0


def apply_wrapper(
    wrapper: TenantWrapper, records: list[Record], ctx: RecordContext
) -> WrapperOutcome:
    kept: list[KeptRecord] = []
    dropped: list[DroppedRecord] = []
    seen: set[Hashable] = set()
    duplicates = 0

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
OUR_ACCOUNTS: tuple[str, ...] = ("000111222333", "000111222444")

#: Virtual accounts Acme issues are prefixed rather than enumerated.
VIRTUAL_ACCOUNT_PREFIXES: tuple[str, ...] = ("zacme",)

#: The branch IFSC that identifies an Acme account when the account number
#: itself didn't survive extraction.
OUR_IFSC: tuple[str, ...] = ("DEMO0000001",)

#: A UTR/RRN is one of exactly three lengths depending on the rail that issued
#: it. Anything else is an extraction artefact, not a transaction reference.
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
    """A record reached the sink carrying a field with no portal name."""


def to_portal_names(record: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return {PORTAL_NAMES[key]: value for key, value in record.items()}
    except KeyError as exc:
        raise UnmappedFieldError(
            f"field {exc.args[0]!r} has no Acme portal name — add it to PORTAL_NAMES "
            "in dispute/tenant.py (silently passing it through would "
            "create an unrecognised portal column; dropping it would lose the value)"
        ) from None


class AcmeWrapper(TenantWrapper):
    slug = "acme"
    company_name = "Acme Finserv"
    reply_signature = "Regards,\nDispute Resolution Team\nAcme Finserv"
    drop_reasons = frozenset({"missing_utr", "invalid_utr", "account_guard"})

    def extra_fields(self) -> Sequence[FieldSpec]:
        return EXTRA_FIELDS

    def normalize(self, record: Record, ctx: RecordContext) -> Record:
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
        account = record.get("bank_account_number")
        if (
            in_list(account, OUR_ACCOUNTS)
            or has_prefix(account, VIRTUAL_ACCOUNT_PREFIXES)
            or in_list(record.get("ifsc_code"), OUR_IFSC)
        ):
            return Keep()
        return Drop("account_guard")

    def derive(self, record: Record, ctx: RecordContext) -> Record:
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
        """One UTR is one transaction, so two records sharing one inside a
        conversation are the same dispute described twice."""
        return record.get("utr")

    def to_output(self, record: Record, ctx: RecordContext) -> Mapping[str, Any] | None:
        return to_portal_names(record)


def _prefer[T](parsed: T | None, fallback: T | None) -> T | None:
    """Acme's own parse of the raw span wins; the model's parse is kept only
    when the raw text didn't parse at all."""
    return parsed if parsed is not None else fallback
