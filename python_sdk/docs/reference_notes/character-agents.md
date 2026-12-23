### Weighted profile compatibility

The SDK reads `dispositions-v3-points-perspectives`,
`dispositions-v4-weighted-scenes`, and `dispositions-v5-neutral-prior`. New profile grouping fields are
`observation_groups` and `unresolved_observation_ids`. Evidence adds `source`,
`observation_group_id`, and `independence_status`; old evidence defaults to canonical.
New v5 profiles permit `baseline` for all nine estimates: point 5 with zero
observations and empty observation IDs. Historical v3/v4 permit it only for
Steadiness. Directional smoothing is 6 in v5; historical calculations and separate
Steadiness smoothing 4 are preserved. A baseline does not claim observed direction,
balance, equal action probabilities, or consistency. Upgrade strict clients before deploying new responses.
See [the canonical trait contract](../../../Documentation/Agents/CharacterAgent/Dispositional%20Traits.md).

`observation_group_positions` snapshots the earliest recorded event-group position
across traits, preserving event recency when a stronger retelling becomes the
representative or historical reads select only contributing perspectives.

### Model-target search option

`LLMModelTarget` (Shrecknet) and `ShreckWorldModelTarget` (ShreckWorld) accept
`web_search_enabled: bool = False`. Saved targets preserve the option independently
of reasoning. See [shared agent web search](../../../Documentation/Architecture/LLM_WEB_SEARCH.md)
for capability discovery and supported provider behavior.

#### Generate summaries for a manual character

After `client.character_agents.create(...)`, call
`await client.character_agents.generate_identity_summary(agent.id)` to generate
missing identity and psychological summaries. This administrator-only operation
waits for generation and returns `CharacterAgentRead`; it requires enabled AI and
configured ShreckLLM. It preserves manual traits, aspects, goals, and memories.
On generation failure, keep the created agent ID and retry this method. A stored
summary is returned without another model call. The backend must provide
`POST /character-agents/{id}/identity-summary`; existing creation APIs are unchanged.

For generation calls, construct `AsyncShrecknetClient(..., timeout=600.0)` rather
than using its default 30-second request timeout.
