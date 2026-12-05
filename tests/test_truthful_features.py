from autoharness import probe, reviewers, slots


def test_probe_without_runner_has_no_measurements(tmp_path):
    baseline = slots.inspect_harness_slots(tmp_path)
    result = probe.run_propose_probe_compose(baseline, 'task')
    assert result['status'] == 'unavailable'
    assert result['composed_result']['trajectories'] == []
    assert result['composed_result']['winner_score'] is None
    assert result['composed_result']['composed_slots'] == baseline


def test_matching_words_and_author_references_do_not_overrule():
    challenge = reviewers.create_peer_challenge(
        '- Finding: Missing balance validation', 'missing',
        'implemented in line 2 and tested in tests',
        {'broken.py': '# balance validation missing'},
    )
    result = reviewers.synthesize_peer_resolution(challenge)
    assert result['resolution'] == 'unresolved'
    assert result['revised_verdict'] == 'missing'
    assert result['points_overruled'] == 0


def test_slots_use_runtime_paths_without_fabricated_policies(tmp_path, monkeypatch):
    global_home = tmp_path / 'global'
    monkeypatch.setenv('AUTOHARNESS_HOME', str(global_home))
    recipes = global_home / 'recipes'
    recipes.mkdir(parents=True)
    (recipes / 'actual.json').write_text('{}')
    inspection = slots.inspect_harness_slots(tmp_path, {'agent': 'claude'})
    data = inspection['slots']
    assert inspection['read_only'] is True
    assert data['scripts']['recipes_directory'] == str(recipes)
    assert data['scripts']['available_recipes'] == ['actual.json']
    assert data['skills']['skills_directory'] == str(tmp_path / '.claude' / 'skills')
    assert 'strict_powershell' not in data['tool_guidance']
    assert 'NoGitPushWithoutConsent' not in str(data['guardrails'])
    assert data['middleware']['enforcement_status'] == 'unknown'
    assert not (tmp_path / '.autoharness').exists()

def test_probe_runner_must_identify_the_candidate():
    import pytest
    with pytest.raises(ValueError, match='variant_id'):
        probe.probe_variants(
            [{'id': 'actual', 'name': 'Actual'}],
            lambda _: probe.ProbeTrajectory('other', 'Other'),
        )


def test_slots_hook_settings_are_observed_without_enforcement_claim(tmp_path, monkeypatch):
    monkeypatch.setenv('AUTOHARNESS_HOME', str(tmp_path / 'global'))
    settings = tmp_path / '.claude' / 'settings.json'
    settings.parent.mkdir()
    settings.write_text('{"hooks": {"PreToolUse": []}}')
    data = slots.inspect_harness_slots(tmp_path, {'agent': 'claude'})['slots']
    assert {'path': str(settings), 'configured': True} in data['middleware']['hook_sources']
    assert data['middleware']['enforcement_status'] == 'unknown'
    assert not (tmp_path / 'global').exists()


def test_no_contested_claims_retains_original_verdict():
    result = reviewers.synthesize_peer_resolution({'original_verdict': 'partial', 'claims': []})
    assert result['revised_verdict'] == 'partial'
    assert result['points_evaluated'] == 0
    assert '`partial`' in reviewers.format_peer_challenge_report(result)
