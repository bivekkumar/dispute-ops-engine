# `app/shared/outlook.py`

Reads mail and saves drafts through Microsoft Graph.

Source: [app/shared/outlook.py](../../../../app/shared/outlook.py)

```mermaid
flowchart TD
    CALL["main.py, reply and sync"] --> C["OutlookClient"]
    C --> TOK["access_token()"]
    TOK --> AAD["Microsoft login"]
    C --> PING["ping()"]
    C --> F["fetch()"]
    C --> IT["iter_message_pages()"]
    C --> FC["fetch_conversation()"]
    F --> BC["_build_conversation()"]
    FC --> BC
    BC --> AT["_attachments()<br/>PDFs under the size limit"]
    BC --> OUT["FetchedConversation<br/>bundle + PDF bytes"]
    IT --> MP["MessagePage of MessageRef"]
    PING --> G["_get()"]
    F --> G
    IT --> G
    AT --> G
    G --> GRAPH["Microsoft Graph"]
    C --> SD["save_reply_draft()"]
    SD --> Q{"draft already there?"}
    Q -->|yes| EX["exists"]
    Q -->|no| NEW["createReply: saved, not sent"]
    NEW --> GRAPH
```
