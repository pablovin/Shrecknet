# World management

World cards provide Edit (dialog), Manage (inventory and bulk reset), Import and Export. The management screen is for administrators; individual records remain editable on their respective pages.

## Reset workflow

Select one or more categories (or Clean All), review the impact and dependencies, explicitly allow dependent categories if necessary, then type the confirmation shown in the UI. A fresh preview fingerprint is required. Cleanup is asynchronous and its job status is persisted. The world identity is retained. The API reports blockers, errors and verification results; never interpret an interrupted or failed job as successful.

Categories: blueprints, ledgers, rulesets, play interfaces, tables, scenes, milestones, narrative sources, books and character agents. Source cleanup includes scoped chunks, bookmaps and vectors. Graph cleanup removes scoped nodes and relationships, with foreign-world reference checks. Shared user accounts, reusable definitions and shared assets are retained.

## Delete a world

`POST /api/v1/world-management/{world_id}/cleanup/preview` and `POST …/cleanup` accept `"mode": "delete"` with `"categories": ["all"]`. The confirmation is `DELETE <world name>`. A preview of a reset cannot confirm a deletion, or the other way around: the mode is part of the fingerprint.

The job runs a complete reset, verifies it, and deletes the world last. If a step fails the world still exists, and a fresh preview retries it. After the deletion, `GET …/cleanup/job` still returns the finished job although the world no longer resolves.

The last step calls Shrecknet's `POST /worlds/{world_id}/management/delete` (administrator, confirmation `DELETE <world id>`). It refuses a world that still has graph content or active jobs; it does not clean ShreckWorld data, so use the job instead of calling it directly. It removes:

- the world, its ontology and definitions, legacy library items with their PDFs and bookmarks, favorites, and run and job history;
- Elder chats that are only about this world. Chats that also name other worlds keep those;
- the default world of Foundry keys that pointed here. The ID stays in `allowed_world_ids`, because an empty list means every world.

User accounts, character companions and their chats, shared agents, shared rulesets and uploaded cover images are retained. The deletion is written to the audit log.

Child rows are deleted explicitly: SQLite does not enforce foreign keys in Shrecknet, and can give a deleted ontology's number to the next world.

Cleanup is not a distributed transaction. SQL, graph, vector, filesystem and remote calendar operations can fail independently. After a partial failure, inspect the result and obtain a fresh preview before retrying. Back up the data before enabling production use. Unknown legacy ownership and external shared data may require separate reconciliation. Validate the maintenance gate across deployment workers and stores in staging before production cleanup.

Deploy backend and frontend changes together. The cleanup endpoints require admin privileges and reject stale confirmations.
