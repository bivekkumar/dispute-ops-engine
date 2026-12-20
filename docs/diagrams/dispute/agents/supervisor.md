# `dispute/agents/supervisor.py`

Decides which agents handle an email thread.

Source: [dispute/agents/supervisor.py](../../../../dispute/agents/supervisor.py)

```mermaid
flowchart TD
    IN["ConversationBundle<br/>from api._process"] --> RC["render_conversation()<br/>subject, senders, bodies, file names"]
    RC --> RT["route()"]
    P["SUPERVISOR_SYSTEM_PROMPT"] --> RT
    RT --> LLM["llm.structured()<br/>answer shape: _Decision"]
    LLM --> Q{"Answer?"}
    Q -->|valid| OK["Route: extract, reply, reason<br/>source = supervisor"]
    Q -->|unreadable| FB["Route: extract only<br/>source = fallback"]
    Q -->|service down| ERR["error raised to caller"]
    OK --> OUT["back to api._process"]
    FB --> OUT
```
