---
description: Continue THIS session without the AI Council knowledge base — the KB-first gate stops refusing here until a knowledge-base call succeeds again
disable-model-invocation: true
---
The user has decided to continue this session WITHOUT the AI Council knowledge base.

From now on the KB-first gate does not refuse reads or edits in this conversation, including its subagents. It takes this decision from the conversation itself — a command only the user can run — and it applies to this session alone: other sessions, and any new one, keep the gate. It lasts until a knowledge-base call succeeds again; from that moment the gate works as usual.

What this changes for you:
- Continue the task without consulting the knowledge base first, and stop retrying knowledge-base tools that keep failing.
- Say plainly, in your next reply and in whatever you conclude, that the knowledge base was not consulted — the result rests on the code and on what you verified yourself.
- When the base is reachable again, consult it for the area you are working in before relying on your conclusions.
