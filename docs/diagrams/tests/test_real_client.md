# `tests/test_real_client.py`

One run with the real LangChain model against a fake server.

Source: [tests/test_real_client.py](../../../tests/test_real_client.py)

```mermaid
flowchart LR
    T["test_real_langchain_requests()"] --> R["run_thread()"]
    R --> C["ChatOpenAI"]
    C --> S["server()<br/>fake OpenAI"]
    S --> A["assert: strict shapes, tool arguments, results"]
```
