# The demo on this repository's pull requests

This folder is a tiny pretend shop: support notes (`workspace/notes.md`) and a database (`workspace/shop.db`). The
**Rehearse demo** workflow runs a scripted support agent through Rehearse on any pull request from a branch whose
name starts with `demo/` (or labelled `demo`): it
refunds a customer through a pretend helpdesk, emails her the case link, updates the notes and the database, and
tells a manager only if the refund is over $100. Its changeset is posted on the pull request.

Comment `/rehearse apply` (with write access) and the **Rehearse** workflow applies it: the helpdesk creates the
ticket and the refund, the placeholders become the real ticket link and refund number, the email is saved to
`outbox/`, and the notes and database change on the pull request's branch. The manager's email is skipped, because
its condition doesn't hold.

Nothing here touches anything real: the helpdesk runs inside the workflow, and emails are saved as files.

This pull request runs the live demo: the changeset below was posted by the Rehearse Action.
