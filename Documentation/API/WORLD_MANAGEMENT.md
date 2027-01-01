# World management

Administrator-only endpoints:
- Shrecknet: GET /worlds/{world_id}/management/graph
- ShreckWorld: GET /api/v1/world-management/{world_id}/summary
- POST /api/v1/world-management/{world_id}/cleanup/preview?mode=reset|delete

The canonical world must resolve to one active ontology. Counts reflect the scope and
are not a transactional snapshot across services. Missing external stores yield null
metrics and warnings. SQL chunks are not equivalent to actual vector points. File
size is recorded upload size, not actual on-disk usage. Graph labels may overlap.
Table profiles are resolved with the existing authorized user summary contract.

Cleanup preview is read-only. Execution is deliberately blocked (HTTP 409) until
the full lifecycle orchestrator is implemented and tested. In particular:
- Durable cross-service job fencing for every producer, with retry/verification.
- Safe handling of shared graph nodes, media, agents, and user-owned histories.
- World-owned table calendar resources, generated files and legacy data.
- Post-cleanup isolation checks across both SQL stores, Neo4j, Qdrant and disk.
Do not replace this with an existing ontology delete or cascade.
