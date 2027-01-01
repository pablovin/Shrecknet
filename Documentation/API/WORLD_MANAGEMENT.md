# World management

World cards provide Edit (dialog), Manage (inventory and bulk reset), Import and Export. The management screen is for administrators; individual records remain editable on their respective pages.

## Reset workflow

Select one or more categories (or Clean All), review the impact and dependencies, explicitly allow dependent categories if necessary, then type the confirmation shown in the UI. A fresh preview fingerprint is required. Cleanup is asynchronous and its job status is persisted. The world identity is retained. The API reports blockers, errors and verification results; never interpret an interrupted or failed job as successful.

Categories: blueprints, ledgers, rulesets, play interfaces, tables, scenes, milestones, narrative sources, books and character agents. Source cleanup includes scoped chunks, bookmaps and vectors. Graph cleanup removes scoped nodes and relationships, with foreign-world reference checks. Shared user accounts, reusable definitions and shared assets are retained.

Cleanup is not a distributed transaction. SQL, graph, vector, filesystem and remote calendar operations can fail independently. After a partial failure, inspect the result and obtain a fresh preview before retrying. Back up the data before enabling production use. Unknown legacy ownership and external shared data may require separate reconciliation. Validate the maintenance gate across deployment workers and stores in staging before production cleanup.

Deploy backend and frontend changes together. The cleanup endpoints require admin privileges and reject stale confirmations.
