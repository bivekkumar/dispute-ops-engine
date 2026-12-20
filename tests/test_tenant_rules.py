"""Acme's deterministic rules, applied after extraction."""

from __future__ import annotations

from conftest import OWN_ACCOUNT, record

from dispute import models, tenant

WRAPPER = tenant.AcmeWrapper()
SCHEMA = models.build_extraction_schema(tuple(WRAPPER.extra_fields()), tenant_slug="acme")
CTX = tenant.RecordContext(tenant_slug="acme", channel="email", conversation_id="c1")


def apply(*records):
    """Run records through Acme's rules."""
    flat = [SCHEMA.record_model.model_validate(r).to_storage_dict() for r in records]
    return tenant.apply_wrapper(WRAPPER, flat, CTX)


def test_account_guard_and_utr_checks():
    """Wrong account or bad UTR gets dropped."""
    outcome = apply(
        record(utr="111111111111", bank_account_number=OWN_ACCOUNT),
        record(utr="222222222222", bank_account_number="999", ifsc_code="OTHR0000001"),
        record(utr="bad", bank_account_number=OWN_ACCOUNT),
        record(bank_account_number=OWN_ACCOUNT),
    )
    assert [k.record["utr"] for k in outcome.kept] == ["111111111111"]
    assert [d.reason for d in outcome.dropped] == ["account_guard", "invalid_utr", "missing_utr"]


def test_virtual_account_moves_to_its_own_field_and_duplicates_collapse():
    """Virtual accounts move, and duplicates merge."""
    virtual = record(utr="333333333333", bank_account_number="ZACME000123")
    outcome = apply(virtual, virtual)

    assert outcome.duplicates == 1
    kept = outcome.kept[0].record
    assert kept["virtual_bank_account_number"] == "ZACME000123"
    assert kept["bank_account_number"] is None


def test_raw_amount_wins_over_the_model_parse():
    """Our reading of the amount beats the AI's."""
    outcome = apply(
        record(
            utr="444444444444",
            bank_account_number=OWN_ACCOUNT,
            dispute_amount=("Rs. 45,000/-", 45.0),
        )
    )
    assert outcome.kept[0].record["dispute_amount"] == 45000.0
