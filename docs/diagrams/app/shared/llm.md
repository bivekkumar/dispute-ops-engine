# `app/shared/llm.py`

The only file that creates an AI model.

Source: [app/shared/llm.py](../../../../app/shared/llm.py)

```mermaid
flowchart TD
    N["reply, extraction, pdf"] --> A["ask()<br/>fixed-shape answer"]
    AG["extraction agent node"] --> T["ask_with_tools()"]
    SU["supervisor agent"] --> W["gate_middleware()"]
    A --> CL["Gate.clean(), check_image(), add_note()<br/>also on the supervisor's instructions"]
    T --> CL
    W --> CL
    CL --> CM["chat_model()<br/>LangChain ChatOpenAI"]
    CM --> API["AI model endpoint"]
    API --> R["Gate.restore()<br/>ask() only"]
    API --> D["garbled tool requests<br/>dropped or marked unusable"]
```
