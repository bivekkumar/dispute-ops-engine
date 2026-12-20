# `app/shared/llm.py`

The only file that creates an AI model.

Source: [app/shared/llm.py](../../../../app/shared/llm.py)

```mermaid
flowchart TD
    N["supervisor, extraction, pdf, reply"] --> A["ask()<br/>fixed-shape answer"]
    AG["extraction agent node"] --> T["ask_with_tools()"]
    A --> CL["Gate.clean(), check_image(), add_note()"]
    T --> CL
    CL --> CM["chat_model()<br/>LangChain ChatOpenAI"]
    CM --> API["AI model endpoint"]
    API --> R["Gate.restore()<br/>ask() only"]
    API --> D["drop garbled tool requests<br/>ask_with_tools() only"]
```
