# Mairon message format

Mairon can draft a message for a selected recipient or send it through a configured relay. The first line of a request identifies it:

```text
MAIRON <id>
```

For the response to match that request, put the same ID on the first line of the reply:

```text
MAIRON <id> | <your reply>
```

The rest of the reply can appear below that line. Keep the request ID unchanged. A new draft can generate an ID; a request about an existing work item can reuse that item's ID. The correlation ID identifies a request. It is not proof of who sent it, what the sender approved, or whether a message was delivered.

This document defines a message format. It does not grant authority to send messages, run work, change approvals, merge, release, spend money, or share private information. Keep destinations and deployment-specific instructions in access-controlled settings outside the public repository. Do not put credentials or unrelated private information in message text.
