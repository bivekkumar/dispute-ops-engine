# `app/supervisor/nodes.py`

The supervisor decides who works on a thread.

Source: [app/supervisor/nodes.py](../../../../app/supervisor/nodes.py)

```mermaid
flowchart TD
    S["state: email, gate"] --> D["decide()"]
    D --> R["render_thread()"] --> A["llm.ask(Decision)"]
    A -->|unusable answer| FB["fallback: extract only"]
    A --> C{"safety rules in code"}
    FB --> C
    C -->|AUTOMATED_SENDER| NR["reply = false"]
    C -->|injection suspected| INJ["extract = true, reply = false"]
    C --> OUT["state: extract, reply, reason, source"]
    NR --> OUT
    INJ --> OUT
```
