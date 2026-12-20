"""The reply agent: writes a draft answer, and saves it if switched on. Nothing is sent."""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict

from app.reply.prompts import REPLY_PROMPT
from app.shared.email import render_thread
from app.shared.llm import ask
from app.supervisor.state import SupervisorState

log = logging.getLogger("app.reply")

MODEL = "gpt-4o"


# The exact answer shape the model must return.
class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str


async def write_draft(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
    """Write the reply text. The supervisor calls this through its draft_reply tool."""
    settings = config["configurable"]["settings"]
    text = render_thread(state["email"].bundle)
    if state.get("kept"):
        records = [k["output"] for k in state["kept"]]
        text += "\n\nExtracted dispute records:\n" + json.dumps(records, default=str)
    try:
        draft = await ask(state["gate"], settings, MODEL, Draft, REPLY_PROMPT, text)
    except Exception as exc:  # noqa: BLE001 - a failed draft must not lose extracted records
        log.warning("draft reply failed: %s", type(exc).__name__)
        return {"reply_error": type(exc).__name__}
    # If the gate became suspicious during this call, throw the draft away.
    if state["gate"].injection_suspected:
        return {}
    return {"draft_reply": draft.body.strip()}


async def save_draft(state: SupervisorState, config: RunnableConfig) -> dict[str, Any]:
    """Put the draft in the Outlook Drafts folder, if switched on. Never sends.

    The supervisor calls this last, after every safety check.
    """
    settings, mail = config["configurable"]["settings"], config["configurable"].get("mail")
    if not (state.get("draft_reply") and settings.save_drafts_to_outlook and mail):
        return {}
    bundle = state["email"].bundle
    try:
        status = await mail.save_reply_draft(
            message_id=bundle.messages[-1].message_id,
            conversation_id=bundle.conversation_id,
            body=state["draft_reply"],
        )
    except Exception as exc:  # noqa: BLE001 - the draft text is still in the result
        log.warning("saving the draft to Outlook failed: %s", type(exc).__name__)
        status = "failed"
    return {"draft_status": status}
