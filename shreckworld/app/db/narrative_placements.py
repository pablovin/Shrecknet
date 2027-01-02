"""Non-destructive normalization of legacy narrative collection placements.

The existing JSON tree remains the compatibility projection for old Atlas links,
packages and Architect source paths. Original entry IDs and source IDs survive.
"""
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5


def normalize_narrative_entries(collection_id: str, entries: list[dict], levels: list[str]) -> list[dict]:
    if not levels:
        return entries
    nodes = deepcopy(entries)
    last = len(levels) - 1
    by_id = {node['id']: node for node in nodes}
    if len(by_id) != len(nodes):
        return entries  # malformed legacy data is left for operator recovery

    def append(parent, level, title, source_ids, key):
        identifier = 'story-' + uuid5(NAMESPACE_URL, f'{collection_id}/{key}').hex
        if identifier in by_id:
            raise ValueError('A recovered entry ID already exists')
        row = dict(id=identifier, parent_id=parent, level=level,
                   order=max((n['order'] for n in nodes if n.get('parent_id') == parent), default=-1)+1,
                   title=title[:255], description='', image_key=None, source_ids=source_ids)
        nodes.append(row)
        by_id[identifier] = row
        return identifier

    for node in list(nodes):
        sources = list(dict.fromkeys(node.get('source_ids') or []))
        if not sources or node['level'] > last:
            continue
        if node['level'] == last:
            node['source_ids'] = sources[:1]
            for i, source in enumerate(sources[1:], 2):
                append(node.get('parent_id'), last, f"{node['title']} ({i})", [source], f"{node['id']}/{source}")
        else:
            node['source_ids'] = []
            parent = node['id']
            for level in range(node['level'] + 1, last):
                parent = append(parent, level, f'Recovered {levels[level]}', [], f"{node['id']}/folder/{level}")
            for i, source in enumerate(sources, 1):
                title = node['title'] if i == 1 else f"{node['title']} ({i})"
                append(parent, last, title, [source], f"{node['id']}/{source}")
    if len(nodes) > 2000:
        return entries  # keep every original source reachable rather than truncate
    return nodes
