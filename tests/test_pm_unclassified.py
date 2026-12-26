"""Observation-dependent unknown methods are reported separately from review sites."""

from unittest.mock import Mock

from tools import pm_signal_review as signals


def test_sorted_unique_sites_for_control_arguments_and_bound_alias():
    sources = {
        "z.py": """\
result = engine.inspect(job)
payload = result.stdout
apply = ledger.reconcile
apply(payload)
ledger.annotate(value=payload)
ledger.annotate(value="local")
""",
        "a.py": """\
if engine.inspect(job):
    ledger.reconcile(job); ledger.annotate(job)
ledger.reconcile(job)
""",
    }
    assert tuple(signals.unclassified(sources)) == (
        ("a.py", 2, "unclassified"),
        ("z.py", 4, "unclassified"),
        ("z.py", 5, "unclassified"),
    )


def test_nested_functions_keep_observation_dependencies_local():
    sources = {"nested.py": """\
def outer():
    def observed():
        value = client.lookup(key)
        ledger.annotate(value)
        if value:
            ledger.reconcile(key)
    def independent(value):
        ledger.annotate(value)
        if value:
            ledger.reconcile(key)
"""}
    assert tuple(signals.unclassified(sources)) == (
        ("nested.py", 4, "unclassified"),
        ("nested.py", 6, "unclassified"),
    )


def test_unknown_call_does_not_itself_establish_an_observation():
    sources = {"local.py": """\
value = helper.transform(key)
ledger.annotate(value)
if value:
    ledger.reconcile(key)
"""}
    assert tuple(signals.unclassified(sources)) == ()


def test_excludes_known_calls_even_under_observed_control():
    sources = {"known.py": """\
value = client.lookup(key)
if value:
    engine.inspect(value)
    logger.debug(value)
    logger.info(value)
    logger.warning(value)
    print(str(value))
    size = len(value)
    event.wait(value)
    store.commit()
"""}
    assert tuple(signals.unclassified(sources)) == ()


def test_unknown_only_preserves_inventory_and_skips_single_review():
    sources = {"job.py": "if engine.inspect(job):\n    ledger.reconcile(job)"}
    inventory, selected = signals.classify(sources)
    assert inventory == (
        ("job.py", 1, "external"),
        ("job.py", 1, "state"),
        ("job.py", 2, "external"),
    )
    assert selected == ()
    explore = Mock()
    result = signals.single_review(sources, target_version="5.4.1", explore=explore)
    explore.assert_not_called()
    assert result == "外部の結果や状態を受けて判定または変更する処理が見つかりませんでした。"
    assert tuple(signals.unclassified(sources)) == (("job.py", 2, "unclassified"),)


def test_mixed_single_review_selects_only_existing_effects():
    sources = {"job.py": """\
value = engine.inspect(job)
ledger.annotate(value)
if value:
    store.finalize(job)
    store.close_job(job)
"""}
    effects = (("job.py", 4, "irreversible"), ("job.py", 5, "irreversible"))
    assert signals.classify(sources)[1] == effects
    explore = Mock(return_value="reviewed")
    result = signals.single_review(sources, target_version="5.4.1", explore=explore)
    explore.assert_called_once_with(sources, effects, "5.4.1", signals.RULES)
    assert result == "reviewed"
    assert tuple(signals.unclassified(sources)) == (("job.py", 2, "unclassified"),)
