---
description: Open the page where the user approves or discards what a rehearsal has held back, or say what has happened to it. Use this when the user wants to see, review, approve or discard those changes, or says that they have decided.
context: fork
agent: rehearse:rehearsal
background: false
allowed-tools:
  - mcp__plugin_rehearse_rehearse__rehearse_review
  - mcp__plugin_rehearse_rehearse__rehearse_status
disallowed-tools: Bash, PowerShell, Write, Edit, NotebookEdit, Agent
---

There is no job to do now. The user wants to look at what is waiting, or to know what has happened to it.

Call rehearse_review with user_asked set to true. It opens the review page in the user's browser and says what is waiting there. If nothing is waiting, it says what has happened to the changes so far.

Then tell the user in a few sentences or a short list what is waiting, or what has happened. Only they can approve or discard a change, on that page.
