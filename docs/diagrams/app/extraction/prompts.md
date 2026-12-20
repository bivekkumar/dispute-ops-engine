# `app/extraction/prompts.py`

What the extraction agent is told.

Source: [app/extraction/prompts.py](../../../../app/extraction/prompts.py)

```mermaid
flowchart LR
    E["EXTRACT_PROMPT"] --> X["nodes.extract()"]
    A["AGENT_PROMPT"] --> G["nodes.agent()"]
    V["VISION_PROMPT"] --> P["pdf.read_pdf()"]
```
