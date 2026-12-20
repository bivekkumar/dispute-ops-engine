"""Acme's plain-code rules, applied after extraction."""

from __future__ import annotations

from conftest import OWN_ACCOUNT, record

from app.extraction.rules import apply_rules
from app.extraction.schema import DisputeRecord, flatten


def apply(*records):
    """Run records through the rules."""
    return apply_rules([flatten(DisputeRecord.model_validate(r)) for r in records])


def test_account_and_utr_checks():
    """Wrong account or bad UTR gets dropped."""
    kept, dropped = apply(
        record(utr="111111111111", bank_account_number=OWN_ACCOUNT),
        record(utr="222222222222", bank_account_number="999", ifsc_code="OTHR0000001"),
        record(utr="bad", bank_account_number=OWN_ACCOUNT),
        record(bank_account_number=OWN_ACCOUNT),
    )

    assert [k["record"]["utr"] for k in kept] == ["111111111111"]
    assert [d["reason"] for d in dropped] == ["account_guard", "invalid_utr", "missing_utr"]


def test_virtual_account_moves_and_duplicates_collapse():
    """Virtual accounts get their own field, and one UTR counts once."""
    virtual = record(utr="333333333333", bank_account_number="ZACME000123")

    kept, _ = apply(virtual, virtual)

    assert len(kept) == 1
    assert kept[0]["output"]["VirtualBankAccountNumber"] == "ZACME000123"
    assert kept[0]["output"]["bankAccountNumber"] is None


def test_our_reading_of_the_amount_wins():
    """The original text beats the AI's number."""
    kept, _ = apply(
        record(utr="444444444444", bank_account_number=OWN_ACCOUNT, dispute_amount=("Rs. 45,000/-", 45.0))
    )

    assert kept[0]["record"]["dispute_amount"] == 45000.0
