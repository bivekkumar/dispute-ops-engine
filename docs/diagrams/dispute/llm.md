# `dispute/llm.py`

The only file that talks to the AI model.

Source: [dispute/llm.py](../../../dispute/llm.py)

```mermaid
flowchart TD
    CALLERS["supervisor, reply, extract, ocr"] --> GATE["security.SecureProvider"]
    GATE --> ST["OpenAICompatibleChatProvider.structured()"]
    AGENT["extraction agent loop"] --> GATE
    GATE --> CV["OpenAICompatibleChatProvider.converse()"]
    ST --> BK["build_request_kwargs()"]
    IMG["page images"] --> IP["image_part_to_content()"]
    IP --> ST
    BK --> API["OpenAI-compatible endpoint"]
    ST --> API
    CV --> API
    API --> EX["extract_structured_text()"]
    EX --> PS["parse_structured_output()"]
    PS -->|valid| SR["StructuredResult"]
    PS -->|invalid| ERR["StructuredOutputError"]
    API -->|answer cut off| T["OutputTruncatedError"]
    API -->|input too big| L["InputTooLargeError"]
    API -->|chat reply| AT["AssistantTurn with ToolCall list"]
```
