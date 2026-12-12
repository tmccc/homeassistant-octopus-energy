from copy import deepcopy

import pytest

from scripts.check_customer_graphql_catalog import changes


def test_ignores_reference_version_and_unrelated_counts():
    operations = {"query": {"account": {}}, "mutation": {}}
    before = {"source": {"reference_site_versions": ["1"]}, "operations": operations}
    after = {"source": {"documented_counts": {"query": 5}}, "operations": operations}
    assert list(changes(before, after)) == []


def test_reports_customer_access_changes_even_when_counts_match():
    before = {"operations": {"query": {"old": {}}, "mutation": {"keep": {}}}}
    after = {"operations": {"query": {"new": {}}, "mutation": {"keep": {}}}}
    assert list(changes(before, after)) == ["Added query new", "Removed query old"]


@pytest.mark.parametrize("field,value", [
    ("arguments", {"input": {"type": "Int!", "required": True}}),
    ("return_type", "Boolean"),
    ("selection_required", False),
    ("permissions", ["new_permission"]),
    ("permission_expression", "new_permission"),
    ("deprecated", True),
])
def test_reports_signature_and_permission_changes(field, value):
    before = {"operations": {"query": {}, "mutation": {"save": {}}}}
    after = deepcopy(before)
    after["operations"]["mutation"]["save"][field] = value
    assert list(changes(before, after)) == [f"Changed mutation save ({field})"]
