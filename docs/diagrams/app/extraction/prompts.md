# `app/extraction/prompts.py`

What the extraction model is told.

Source: [app/extraction/prompts.py](../../../../app/extraction/prompts.py)

```mermaid
flowchart LR
    E["EXTRACT_PROMPT"] --> X["nodes.extract()"]
    V["VISION_PROMPT"] --> P["pdf.read_pdf()"]
```
