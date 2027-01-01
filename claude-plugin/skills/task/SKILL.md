---
name: task
description: Do a job as a rehearsal. Claude works through all of it, and every change (files, database, web requests, email) is held back until the user approves it on a review page. Use this only when the user asks for a rehearsal, or asks to hold changes back until they have looked at them. The rehearsal doesn't see this conversation, so put the whole job in the arguments, with everything it needs to know.
argument-hint: the job, in your own words
context: fork
agent: rehearse:rehearsal
background: false
allowed-tools:
  - mcp__plugin_rehearse_rehearse__read_file
  - mcp__plugin_rehearse_rehearse__write_file
  - mcp__plugin_rehearse_rehearse__copy_file
  - mcp__plugin_rehearse_rehearse__move_file
  - mcp__plugin_rehearse_rehearse__edit_file
  - mcp__plugin_rehearse_rehearse__list_directory
  - mcp__plugin_rehearse_rehearse__delete_file
  - mcp__plugin_rehearse_rehearse__sql
  - mcp__plugin_rehearse_rehearse__http_request
  - mcp__plugin_rehearse_rehearse__send_email
  - mcp__plugin_rehearse_rehearse__run_program
  - mcp__plugin_rehearse_rehearse__rehearse_status
  - mcp__plugin_rehearse_rehearse__rehearse_take_back
  - mcp__plugin_rehearse_rehearse__rehearse_apply_now
  - mcp__plugin_rehearse_rehearse__rehearse_review
disallowed-tools: Bash, PowerShell, Write, Edit, NotebookEdit, Agent
---

Rehearse this job for the user, from beginning to end. If you have a tool that changes files or runs commands at once, such as Bash, Edit or Write, you aren't the agent that this job is for: do nothing, and tell the user that Rehearse needs a newer Claude Code, which `claude update` brings.

The job:

$ARGUMENTS
