from app.diff import canonical_fingerprint, diff_configs


def paths(drifts):
    return {d.path: d for d in drifts}


def test_identical_configs_have_no_drift():
    assert diff_configs({"a": {"b": 1}}, {"a": {"b": 1}}) == []


def test_changed_leaf_reports_dotted_path_and_values():
    drifts = diff_configs({"a": {"b": 1}}, {"a": {"b": 2}})
    assert len(drifts) == 1
    assert drifts[0].path == "a.b"
    assert drifts[0].change_type == "changed"
    assert drifts[0].desired_value == 1
    assert drifts[0].observed_value == 2
    assert drifts[0].severity == "warning"


def test_added_subtree_is_one_info_drift():
    drifts = diff_configs({}, {"extra": {"x": 1, "y": 2}})
    assert len(drifts) == 1
    assert drifts[0].change_type == "added"
    assert drifts[0].severity == "info"
    assert drifts[0].observed_value == {"x": 1, "y": 2}


def test_removed_subtree_is_one_warning_drift():
    drifts = diff_configs({"gone": {"x": 1}}, {})
    assert len(drifts) == 1
    assert drifts[0].change_type == "removed"
    assert drifts[0].severity == "warning"
    assert drifts[0].desired_value == {"x": 1}


def test_ignore_paths_exact_and_wildcard():
    desired = {"tags": {"env": "prod", "last_seen": "a"}, "meta": {"ts": 1}}
    observed = {"tags": {"env": "prod", "last_seen": "b"}, "meta": {"ts": 2}}
    drifts = diff_configs(desired, observed, ignore_paths=["tags.last_seen", "meta.*"])
    assert drifts == []


def test_ignored_subtree_is_skipped_entirely():
    drifts = diff_configs({}, {"volatile": {"a": 1}}, ignore_paths=["volatile"])
    assert drifts == []


def test_critical_paths_raise_severity():
    drifts = diff_configs(
        {"network": {"public_ip": False}},
        {"network": {"public_ip": True}},
        critical_paths=["network.*"],
    )
    assert drifts[0].severity == "critical"


def test_list_order_is_a_change():
    drifts = diff_configs({"ports": [80, 443]}, {"ports": [443, 80]})
    assert len(drifts) == 1
    assert drifts[0].path == "ports"


def test_type_change_counts_even_when_equal_by_value():
    drifts = diff_configs({"replicas": 1}, {"replicas": "1"})
    assert len(drifts) == 1
    assert drifts[0].change_type == "changed"


def test_dict_replaced_by_scalar_is_changed_not_recursed():
    drifts = diff_configs({"a": {"b": 1}}, {"a": "flat"})
    assert len(drifts) == 1
    assert drifts[0].path == "a"


def test_multiple_drifts_are_sorted_by_path():
    drifts = diff_configs({"b": 1, "a": 1}, {"b": 2, "a": 2})
    assert [d.path for d in drifts] == ["a", "b"]


def test_fingerprint_ignores_key_order_but_not_values():
    assert canonical_fingerprint({"a": 1, "b": {"c": 2}}) == canonical_fingerprint(
        {"b": {"c": 2}, "a": 1}
    )
    assert canonical_fingerprint({"a": 1}) != canonical_fingerprint({"a": 2})
