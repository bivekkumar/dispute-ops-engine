"""The supervisor: an autonomous agent that decides what to do with a thread.

It reads the email, calls the tools it wants, looks at the results and stops when
it is done. A few safety rules are checked in plain code around it.
"""

from __future__ import annotations

from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import wrap_model_call
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from app.config import Settings
from app.reply.agent import save_draft
from app.shared import llm
from app.shared.email import render_thread
from app.shared.outlook import FetchedConversation
from app.shared.security import Gate
from app.supervisor.prompts import SUPERVISOR_PROMPT
from app.supervisor.state import SupervisorState
from app.supervisor.tools import TOOLS, run_extraction, run_parsing

MODEL = "gpt-4o-mini"
# The most times the supervisor may think about one thread.
MAX_TURNS = 5
TURN_LIMIT = "turn limit reached"


@wrap_model_call
async def turn_limit(request, handler):
    """Stop the supervisor after MAX_TURNS turns. Treated like an unusable answer."""
    if sum(isinstance(m, AIMessage) for m in request.messages) >= MAX_TURNS:
        return AIMessage(TURN_LIMIT)
    return await handler(request)


def build_supervisor(gate: Gate, settings: Settings):
    """Create the agent. One per thread, because each thread has its own gate."""
    return create_agent(
        llm.chat_model(MODEL, settings),
        tools=TOOLS,
        system_prompt=SUPERVISOR_PROMPT,
        state_schema=SupervisorState,
        middleware=[turn_limit, llm.gate_middleware(gate)],
    )


async def supervise(email: FetchedConversation, gate: Gate, config: RunnableConfig) -> dict[str, Any]:
    """Let the supervisor handle one thread, then apply the safety rules."""
    agent = build_supervisor(gate, config["configurable"]["settings"])
    start = {"messages": [HumanMessage(render_thread(email.bundle))], "email": email, "gate": gate}
    state = await agent.ainvoke(start, config)

    last = str(state["messages"][-1].content)
    reason, source = gate.restore(last), "supervisor"
    unusable = last in (llm.UNUSABLE, TURN_LIMIT)
    if unusable:
        source = "fallback"
    # Rule: always extract if the supervisor failed, the text looks like an injection,
    # or it parsed the documents and then forgot to extract.
    if not state.get("extracted") and (unusable or gate.injection_suspected or state.get("parsed")):
        if not state.get("parsed"):
            state.update(await run_parsing(email, gate, config))
        state.update(await run_extraction(email, state["documents"], state["warnings"], gate, config))
        source = "fallback" if unusable else "safety rule"
    # Rule: suspicious text is never answered, even if the draft was written first.
    if gate.injection_suspected:
        state.pop("draft_reply", None)
    # Saving comes last, after every check.
    state.update(await save_draft(state, config))

    state["routing"] = {
        "extract": bool(state.get("extracted")),
        "reply": bool(state.get("drafted")),
        "reason": reason,
        "source": source,
    }
    return state
