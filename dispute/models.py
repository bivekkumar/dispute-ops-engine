"""The source-agnostic contract.

Every source adapter (Microsoft Graph, IMAP, WhatsApp Cloud)
normalizes into exactly these three shapes. Nothing downstream — text
extraction, the orchestrator, tenant wrappers — knows what a mailbox
is, or what a WhatsApp conversation is. They take a ``ConversationBundle`` and
nothing else.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

Channel = Literal["email", "whatsapp"]


class SourceDocument(BaseModel):
    """One file attached to a message.

    The bytes live alongside the bundle for the life of one run, not in a
    store — this engine is stateless, so a document is never addressed by a
    key or a URL.
    """

    model_config = ConfigDict(frozen=True)

    doc_id: str
    file_name: str | None = None
    mime_type: str

    extracted_text: str | None = None
    is_scanned: bool = False
    ocr_strategy: str | None = None  # which OCR strategy produced extracted_text


class SourceMessage(BaseModel):
    """One message in a conversation (an email, or a WhatsApp turn)."""

    model_config = ConfigDict(frozen=True)

    message_id: str
    body: str
    sender: str
    received_at: datetime
    documents: list[SourceDocument] = Field(default_factory=list)


class ConversationBundle(BaseModel):
    """The unit of work handed to the orchestrator: one conversation."""

    model_config = ConfigDict(frozen=True)

    conversation_id: str
    channel: Channel
    subject: str | None = None
    messages: list[SourceMessage] = Field(default_factory=list)


class Extracted[T](BaseModel):
    """One value the model found, as written and as parsed.

    ``raw`` is the span exactly as it appears in the document ("Rs. 45,000/-",
    "12-03-2026", "Layer 2"). ``value`` is the model's best-effort parse, or
    ``None`` when it could not parse it — which is information, not an error.

    This object is never itself null: an amount that does not appear at all is
    ``{"raw": null, "value": null}``. Allowing both a null object and a null
    ``value`` inside it would give the model two ways to say "absent", and it
    would not choose between them consistently.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    raw: str | None
    value: T | None


class StandardDisputeRecord(BaseModel):
    """One dispute, as extracted. Every field is nullable and nothing here is
    enforced — required-ness, formats and filtering are the tenant layer's job.

    Note every field is declared required-but-nullable: nullable in its type,
    but with **no default**. That distinction is load-bearing. Pydantic omits a
    defaulted field from JSON Schema's ``required`` list and emits a ``default``
    keyword for it; OpenAI's strict structured-output mode rejects both, and the
    gateway sends ``"strict": True``. Giving these fields ``= None`` would
    reintroduce the 400 this shape exists to avoid.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    # What each field means lives in STANDARD_FIELD_DOCS below, rendered into
    # the extraction prompt — not in field descriptions, because a description
    # beside a `$ref` (every Extracted[T] field) is a sibling key OpenAI strict
    # mode does not accept.

    # --- transaction identity -------------------------------------------------
    utr: str | None
    transaction_amount: Extracted[float]
    dispute_amount: Extracted[float]
    transaction_date: Extracted[str]

    # --- the case -------------------------------------------------------------
    fir_number: str | None
    complaint_number: str | None
    acknowledgement_number: str | None
    fir_date: Extracted[str]
    dispute_reason: str | None
    layer: Extracted[int]

    # --- the complainant ------------------------------------------------------
    complainant_city: str | None
    complainant_state: str | None

    # --- the police station ---------------------------------------------------
    police_station_name: str | None
    police_station_city: str | None
    police_station_state: str | None
    police_officer_name: str | None
    police_officer_contact: str | None
    police_officer_email: str | None

    # --- the account under dispute --------------------------------------------
    bank_account_number: str | None
    ifsc_code: str | None

    def to_storage_dict(self) -> dict[str, Any]:
        """Flatten to the shape everything downstream uses: each typed field
        becomes ``<name>`` (the parsed value) plus ``<name>_raw`` (the span)."""
        out: dict[str, Any] = {}
        for name, value in self:
            if isinstance(value, Extracted):
                out[name] = value.value
                out[f"{name}_raw"] = value.raw
            else:
                out[name] = value
        return out


#: The five fields carrying a raw/parsed pair, in declaration order.
TYPED_FIELD_NAMES: tuple[str, ...] = tuple(
    name
    for name, field in StandardDisputeRecord.model_fields.items()
    if getattr(field.annotation, "__origin__", None) is Extracted
    or (isinstance(field.annotation, type) and issubclass(field.annotation, Extracted))
)

#: Every key ``to_storage_dict`` can produce — the flat core contract. Tenant
#: extra-field names are checked against this so an extra can't shadow a standard field.
STANDARD_FIELD_NAMES: frozenset[str] = frozenset(
    name for name in StandardDisputeRecord.model_fields
) | frozenset(f"{name}_raw" for name in TYPED_FIELD_NAMES)

#: What the model is told each field means. One entry per standard field,
#: enforced by a test, so adding a field without explaining it fails CI.
STANDARD_FIELD_DOCS: dict[str, str] = {
    "utr": "Unique Transaction Reference (UTR) or RRN — the payment rail's own "
    "identifier for the transaction. Also written 'Transaction ID' or 'Reference Number'.",
    "transaction_amount": "Amount of the transaction as written, and parsed as a number.",
    "dispute_amount": "Amount under dispute (often called the hold or lien amount), "
    "as written and parsed as a number. May differ from the transaction amount.",
    "transaction_date": "Date of the transaction, as written, and parsed to ISO YYYY-MM-DD.",
    "fir_number": "FIR (First Information Report) number registered by the police.",
    "complaint_number": "Complaint or reference number that is neither the FIR number "
    "nor the NCRP acknowledgement number.",
    "acknowledgement_number": "NCRP / cybercrime.gov.in acknowledgement number. A different "
    "identifier from the FIR number — never copy one into the other.",
    "fir_date": "Date the FIR or complaint was filed, as written, and parsed to ISO YYYY-MM-DD.",
    "dispute_reason": "The reason given for the dispute, in the document's own words.",
    "layer": "Layer number in the money trail, as written ('Layer 2') and as an integer. "
    "Layer 2 is the second account the funds moved through, not a severity.",
    "complainant_city": "City where the complainant (the victim) is located.",
    "complainant_state": "State where the complainant is located. Often a different "
    "place from the police station.",
    "police_station_name": "Name of the police station or cyber cell handling the case.",
    "police_station_city": "City of that police station.",
    "police_station_state": "State of that police station.",
    "police_officer_name": "Name of the investigating or requesting officer.",
    "police_officer_contact": "That officer's phone number.",
    "police_officer_email": "That officer's email address.",
    "bank_account_number": "The beneficiary account number the disputed funds reached "
    "(may be a virtual account number).",
    "ifsc_code": "IFSC code of that beneficiary account's branch.",
}

#: The fields whose accuracy decides whether a dispute can be actioned at all.
#: Scored separately by the record_extraction eval suite.
CRITICAL_FIELDS: tuple[str, ...] = (
    "utr",
    "bank_account_number",
    "transaction_amount",
    "dispute_amount",
    "fir_number",
)

#: The UTR/RRN shapes the Indian payment rails issue (12, 16 or 22
#: alphanumerics). A scoring heuristic for evals only — whether a record with
#: some other shape is dropped is each tenant's decision.
UTR_FORMAT_RE = re.compile(r"[A-Za-z0-9]{12}|[A-Za-z0-9]{16}|[A-Za-z0-9]{22}")


FieldType = Literal["string", "number", "integer", "bool"]

_TYPE_MAP: dict[FieldType, type] = {
    "string": str,
    "number": float,
    "integer": int,
    "bool": bool,
}


class ExtractionSchemaError(ValueError):
    """A tenant's extra fields can't be turned into an extraction schema.
    Always names the tenant and the offending field."""


@dataclass(frozen=True)
class FieldSpec:
    """One extra field a tenant wants extracted alongside the standard record.

    Deliberately not a Pydantic model with a rule vocabulary attached: this
    says *what to extract*, nothing about how to clean or check it. That is the
    wrapper's own Python.
    """

    name: str
    type: FieldType = "string"
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name.isidentifier():
            raise ExtractionSchemaError(f"extra field name {self.name!r} is not a valid identifier")
        if self.type not in _TYPE_MAP:
            raise ExtractionSchemaError(
                f"extra field {self.name!r}: unknown type {self.type!r} "
                f"(known: {', '.join(sorted(_TYPE_MAP))})"
            )


@dataclass(frozen=True)
class ExtractionSchema:
    tenant_slug: str
    record_model: type[BaseModel]  # one dispute, standard fields + this tenant's extras
    envelope_model: type[BaseModel]  # {"disputes": [record_model, ...]}
    field_docs: str  # the per-field block rendered into the extraction prompt
    extra_field_names: tuple[str, ...]

    @property
    def field_names(self) -> tuple[str, ...]:
        """Every flat field name a record carries after `to_storage_dict`."""
        return (*sorted(STANDARD_FIELD_NAMES), *self.extra_field_names)


def build_extraction_schema(
    extra_fields: tuple[FieldSpec, ...], *, tenant_slug: str
) -> ExtractionSchema:
    """Standard record + ``extra_fields`` as one model, plus its envelope.

    ``extra_fields`` is a tuple so this is hashable and therefore cacheable —
    model classes are expensive to build and immutable once built.
    """
    return _build_cached(extra_fields, tenant_slug)


@lru_cache(maxsize=64)
def _build_cached(extra_fields: tuple[FieldSpec, ...], tenant_slug: str) -> ExtractionSchema:
    seen: set[str] = set()
    for spec in extra_fields:
        if spec.name in STANDARD_FIELD_NAMES:
            raise ExtractionSchemaError(
                f"tenant {tenant_slug!r}: extra field {spec.name!r} collides with a standard "
                "field — the standard one is already extracted, use it instead"
            )
        if spec.name in seen:
            raise ExtractionSchemaError(
                f"tenant {tenant_slug!r}: extra field {spec.name!r} is declared twice"
            )
        seen.add(spec.name)

    # Required-but-nullable (`...`, not a None default) for the same reason the
    # standard record uses it: a defaulted field is omitted from JSON Schema's
    # `required` and gains a `default` keyword, both of which OpenAI strict
    # structured-output mode rejects.
    extras: dict[str, Any] = {
        spec.name: (_TYPE_MAP[spec.type] | None, ...) for spec in extra_fields
    }

    prefix = _pascal(tenant_slug)
    record_model = create_model(
        f"{prefix}DisputeRecord",
        __base__=StandardDisputeRecord,
        **extras,
    )
    envelope_model = create_model(
        f"{prefix}DisputeRecordEnvelope",
        __config__=ConfigDict(extra="forbid"),
        disputes=(list[record_model], ...),
    )
    return ExtractionSchema(
        tenant_slug=tenant_slug,
        record_model=record_model,
        envelope_model=envelope_model,
        field_docs=render_field_docs(extra_fields),
        extra_field_names=tuple(spec.name for spec in extra_fields),
    )


def render_field_docs(extra_fields: tuple[FieldSpec, ...]) -> str:
    """Every field the model must fill, and what it means, as prompt text."""
    lines = ["Fields to extract for each dispute:"]
    lines += [f"- {name}: {doc}" for name, doc in STANDARD_FIELD_DOCS.items()]
    if extra_fields:
        lines += ["", "This client also needs the following, extracted from the same documents:"]
        lines += [
            f"- {spec.name} ({spec.type})" + (f": {spec.description}" if spec.description else "")
            for spec in extra_fields
        ]
    return "\n".join(lines)


def _pascal(slug: str) -> str:
    return "".join(part.capitalize() for part in slug.replace("-", "_").split("_")) or "Tenant"
