# Ledger Architect lifecycle

Use the world workshop, not agent-scoped legacy generation.

```python
from shrecknet_client.models import ArchitectAnalysisRequest
from shrecknet_client.architect_ledger import LedgerApproval

run = await client.architect.analyze_world(world_id, ArchitectAnalysisRequest(
    source_id=source_id, section_id=section_id))
await client.architect.wait_for_analysis(run.id)
review = await client.architect.review_ledger(run.id)
# Inspect review.plan and choose exact proposal/event/association IDs.
# The human-reviewed JSON is validated by LedgerApproval.
approval = LedgerApproval.model_validate(reviewed_decisions)
result = await client.architect.apply_ledger(run.id, approval)
```

The server validates the saved proposal plan, fresh source and Blueprint, world
scope, creation permissions, and association dependencies. No mechanical values
are accepted. Repeating the identical approval retrieves the prior receipt.
Historical `analyze(agent_id,...)` and `generate(...)` routes return 410.
