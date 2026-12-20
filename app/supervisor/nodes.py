"""The supervisor's one step: decide, then apply safety rules in plain code."""

from __future__ import annotations

import re
from typing import Any

import openai
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict

from app.shared.email import render_thread
from app.shared.llm import ask
from app.state import ThreadState
from app.supervisor.prompts import SUPERVISOR_PROMPT

# Addresses nobody reads replies on.
AUTOMATED_SENDER = re.compile(r"^(no[-._]?reply|do[-._]?not[-._]?reply|mailer-daemon|postmaster)\b")


# The exact answer shape the model must return.
class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    extract: bool
    reply: bool
    reason: str


async def decide(state: ThreadState, config: RunnableConfig) -> dict[str, Any]:
    """Node: choose extract, reply, both or neither."""
    settings = config["configurable"]["settings"]
    bundle, gate = state["email"].bundle, state["gate"]
    source = "supervisor"
    try:
        decision = await ask(
            gate, settings, settings.supervisor_model, Decision, SUPERVISOR_PROMPT, render_thread(bundle)
        )
    except (ValueError, openai.LengthFinishReasonError):
        # Unreadable answer: play safe. Extract, but never draft on a guess.
        decision = Decision(extract=True, reply=False, reason="unusable answer")
        source = "fallback"

    extract, reply, reason = decision.extract, decision.reply, decision.reason
    # Safety rule: never reply to a machine.
    if reply and AUTOMATED_SENDER.match(bundle.messages[-1].sender.strip().lower()):
        reply, reason = False, "automated sender"
    # Safety rule: suspicious text is still extracted, but never answered.
    if gate.injection_suspected:
        extract, reply, reason = True, False, "possible prompt injection"
    return {"extract": extract, "reply": reply, "reason": reason, "source": source}
