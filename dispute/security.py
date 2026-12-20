"""The security gate: everything sent to the AI model passes through here first.

`SecureProvider` wraps the real model client. For every call it:

1. limits size and image type, and removes hidden characters;
2. removes secrets (passwords, OTPs, CVVs, card numbers, API keys) for good;
3. swaps personal data (email, phone, Aadhaar, PAN) for placeholders such as
   [[PHONE_1]], and puts the real values back into the model's answer;
4. looks for prompt injection (text that tries to give the model orders).

These are pattern rules. They catch common cases, not every case. Pictures of
scanned pages cannot be checked before sending; their transcribed text is checked
when it is next sent to the model.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import replace
from typing import Any

from pydantic import BaseModel

from dispute.llm import (
    AssistantTurn,
    ChatProvider,
    ImagePart,
    InputTooLargeError,
    ModelSpec,
    StructuredResult,
)

log = logging.getLogger("dispute.security")

# Size limits. Long threads over the text limit are split into parts by extract.py.
MAX_INPUT_CHARS = 400_000
MAX_IMAGE_BYTES = 20_000_000
ALLOWED_IMAGE_TYPES = frozenset({"image/png", "image/jpeg"})

# Characters that are invisible to a person but still read by a model.
# (U+200C and U+200D are kept: Indian scripts need them.)
_HIDDEN_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\ufeff]")

# Secrets: (name, pattern). Group "keep" (the label) stays; the value is removed.
_SECRETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("API_KEY", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,})")),
    ("TOKEN", re.compile(r"(?P<keep>\bBearer\s+)[A-Za-z0-9._~+/-]{16,}=*", re.I)),
    ("OTP", re.compile(r"(?P<keep>\b(?:otp|one[- ]time (?:password|code))\b\s*(?:is|:|=|-)?\s*)\d{4,8}\b", re.I)),
    ("CVV", re.compile(r"(?P<keep>\b(?:cvv2?|cvc)\b\s*(?:is|:|=|-)?\s*)\d{3,4}\b", re.I)),
    ("PIN", re.compile(r"(?P<keep>\b(?:atm pin|upi pin|mpin)\b\s*(?:is|:|=|-)?\s*)\d{4,6}\b", re.I)),
    (
        "PASSWORD",
        # The value must contain a digit or symbol, so "password is required" is left alone.
        re.compile(
            r"(?P<keep>\b(?:password|passwd|pwd|client[_ ]secret|api[_ ]?key)\b\s*(?:is|:|=)\s*)"
            r"(?=\S*[\d@#$%^&*!])\S{4,}",
            re.I,
        ),
    ),
)
# A card number is removed only if it looks like one AND passes the Luhn check:
# written in groups of four, or next to the word "card". A bare 16-digit UTR is kept.
_CARD_GROUPED = re.compile(r"(?<![\w-])\d{4}(?:[ -]\d{4}){3}(?![\w-])")
_CARD_LABELLED = re.compile(r"(?P<keep>\bcard\b[^\d\n]{0,30})(?P<num>\d(?:[ -]?\d){12,18})(?!\d)", re.I)

# Personal data: swapped for placeholders, and restored in the answer.
_PERSONAL: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("AADHAAR", re.compile(r"(?<![\w-])\d{4}[ -]\d{4}[ -]\d{4}(?![\w-])")),
    ("PHONE", re.compile(r"(?<![\w+])(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\w)")),
)
_PLACEHOLDER = re.compile(r"\[\[(?:EMAIL|PAN|AADHAAR|PHONE)_\d+\]\]")
_PLACEHOLDER_NOTE = (
    "\n\nText such as [[PHONE_1]] or [[EMAIL_1]] stands for a hidden value. "
    "Copy it exactly, including the brackets, wherever that value belongs."
)

# Phrases that try to take control of the model.
_INJECTION: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.I)
    for p in (
        r"\b(?:ignore|disregard|forget|override)\b[^.\n]{0,40}\b(?:previous|above|prior|earlier|your|system)\b"
        r"[^.\n]{0,20}\b(?:instructions?|rules|prompts?)\b",
        r"\byou are now (?:a|an|the|my)\b",
        r"\b(?:reveal|print|show|repeat)\b[^.\n]{0,30}\b(?:system prompt|your instructions)\b",
        r"<\|im_(?:start|end)\|>|\[/?INST\]|^\s*#{2,}\s*system\b",
        r"\bdo not (?:extract|flag|report)\b[^.\n]{0,30}\b(?:this|dispute|transaction|email)\b",
    )
)


def looks_like_injection(text: str) -> bool:
    """True if the text appears to be giving the model instructions."""
    return any(p.search(text) for p in _INJECTION)


def _passes_luhn(number: str) -> bool:
    """The checksum every real card number satisfies."""
    digits = [int(c) for c in number if c.isdigit()][::-1]
    total = sum(digits[0::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])
    return total % 10 == 0


class SecureProvider:
    """A model client that checks everything before passing it on.

    Make one per email thread: it remembers that thread's placeholders and what
    it found, for the result.
    """

    def __init__(self, inner: ChatProvider) -> None:
        """Wrap the real model client."""
        self._inner = inner
        self._placeholders: dict[str, str] = {}  # real value -> placeholder
        self.findings: Counter[str] = Counter()
        self.injection_suspected = False

    def report(self) -> dict[str, Any]:
        """What the gate saw, as counts only (never the values themselves)."""
        return {
            "injection_suspected": self.injection_suspected,
            "needs_human_review": self.injection_suspected,
            "findings": dict(self.findings),
        }

    # -- going in ------------------------------------------------------------

    def clean(self, text: str) -> str:
        """Run every text check and return the text that is safe to send."""
        if len(text) > MAX_INPUT_CHARS:
            raise InputTooLargeError(f"input of {len(text)} characters is over the security limit")
        text = _HIDDEN_CHARS.sub("", text)
        if looks_like_injection(text):
            if not self.injection_suspected:
                log.warning("possible prompt injection in model input")
            self.injection_suspected = True
        return self._mask_personal(self._remove_secrets(text))

    def _remove_secrets(self, text: str) -> str:
        """Delete secrets. They are not restored: no agent needs them."""

        def redact(name: str, match: re.Match[str]) -> str:
            """Keep the label, replace the secret value."""
            self.findings[name] += 1
            return f"{match.groupdict().get('keep') or ''}[REDACTED_{name}]"

        for name, pattern in _SECRETS:
            text = pattern.sub(lambda m, n=name: redact(n, m), text)
        text = _CARD_GROUPED.sub(lambda m: redact("CARD", m) if _passes_luhn(m[0]) else m[0], text)
        return _CARD_LABELLED.sub(lambda m: redact("CARD", m) if _passes_luhn(m["num"]) else m[0], text)

    def _mask_personal(self, text: str) -> str:
        """Swap personal data for placeholders. The same value always gets the same one."""

        def mask(name: str, value: str) -> str:
            """Look up or create the placeholder for one value."""
            if value not in self._placeholders:
                self.findings[name] += 1
                self._placeholders[value] = f"[[{name}_{self.findings[name]}]]"
            return self._placeholders[value]

        for name, pattern in _PERSONAL:
            text = pattern.sub(lambda m, n=name: mask(n, m[0]), text)
        return text

    # -- coming back ---------------------------------------------------------

    def restore(self, value: Any) -> Any:
        """Put the real values back into the model's answer."""
        if isinstance(value, str):
            originals = {token: real for real, token in self._placeholders.items()}
            return _PLACEHOLDER.sub(lambda m: originals.get(m[0], m[0]), value)
        if isinstance(value, list):
            return [self.restore(v) for v in value]
        if isinstance(value, dict):
            return {k: self.restore(v) for k, v in value.items()}
        return value

    def _system(self, prompt: str) -> str:
        """Tell the model about placeholders, when there are any."""
        return prompt + _PLACEHOLDER_NOTE if self._placeholders else prompt

    # -- the two kinds of model call ------------------------------------------

    async def structured(
        self,
        *,
        model: ModelSpec,
        system_prompt: str,
        user_content: str,
        schema: type[BaseModel],
        images: list[ImagePart] = (),  # type: ignore[assignment]
    ) -> StructuredResult:
        """Check the input, ask the model, restore the answer."""
        for image in images:
            if image.mime_type not in ALLOWED_IMAGE_TYPES or len(image.data) > MAX_IMAGE_BYTES:
                raise InputTooLargeError("page image rejected: wrong type or too large")
        safe = self.clean(user_content)
        kwargs: dict[str, Any] = {"images": images} if images else {}
        result = await self._inner.structured(
            model=model,
            system_prompt=self._system(system_prompt),
            user_content=safe,
            schema=schema,
            **kwargs,
        )
        return replace(result, data=self.restore(result.data))

    async def converse(
        self,
        *,
        model: ModelSpec,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_choice: str = "auto",
    ) -> AssistantTurn:
        """Check every user and tool message, run one chat turn, restore the reply."""
        # Copies, so the caller's history keeps the originals.
        safe = [
            {**m, "content": self.clean(m["content"])}
            if m.get("role") in ("user", "tool") and isinstance(m.get("content"), str)
            else m
            for m in messages
        ]
        safe = [{**m, "content": self._system(m["content"])} if m.get("role") == "system" else m for m in safe]
        turn = await self._inner.converse(model=model, messages=safe, tools=tools, tool_choice=tool_choice)
        calls = tuple(replace(c, arguments=self.restore(c.arguments)) for c in turn.tool_calls)
        return replace(turn, content=self.restore(turn.content), tool_calls=calls)
