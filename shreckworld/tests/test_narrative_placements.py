from app.db.narrative_placements import normalize_narrative_entries


def entry(id, level, parent, sources):
    return dict(id=id, parent_id=parent, level=level, order=0, title=id,
                description='kept', image_key=None, source_ids=sources)


def test_normalization_keeps_existing_leaf_and_recovers_folder_documents():
    old = [entry('adventure', 0, None, ['source-a']), entry('arc', 1, 'adventure', []),
           entry('story', 2, 'arc', ['source-b', 'source-c'])]
    result = normalize_narrative_entries('collection', old, ['Adventure', 'Year', 'Chronicle'])
    assert result[0]['source_ids'] == []
    assert result[0]['description'] == 'kept'
    assert result[2]['id'] == 'story' and result[2]['source_ids'] == ['source-b']
    assert sorted(s for n in result for s in n['source_ids']) == ['source-a', 'source-b', 'source-c']
    assert all(n['level'] == 2 for n in result if n['source_ids'])
    assert normalize_narrative_entries('collection', result, ['Adventure', 'Year', 'Chronicle']) == result
    assert old[0]['source_ids'] == ['source-a']


def test_simple_and_custom_hierarchies_need_no_rewrite():
    rows = [entry('Sessão', 0, None, ['source'])]
    assert normalize_narrative_entries('collection', rows, ['Sessão']) == rows
