"""Conformance: upsert, delete and ``check_write`` against the live index."""

from openedx_search import api

from .support import any_of, doc, ids, wait_for, write


def test_upsert_is_confirmed_and_searchable(use_case):
    """An upsert polled to completion with check_write is visible to search."""
    api.reconcile(use_case)

    receipt = wait_for(use_case, api.upsert(use_case, [doc("a"), doc("b")]))

    assert receipt.complete is True
    assert ids(use_case) == {"a", "b"}


def test_upsert_replaces_the_whole_document(use_case):
    """A second upsert of an id replaces the stored document rather than merging into it."""
    api.reconcile(use_case)
    write(use_case, [doc("a", "first", body="kept only by a merge")])

    write(use_case, [doc("a", "second")])

    (stored,) = api.search(use_case, api.SearchQuery()).documents
    assert stored["title"] == "second"
    assert "body" not in stored


def test_delete_by_primary_key(use_case):
    """Deleting one key and then a batch removes exactly those documents."""
    api.reconcile(use_case)
    write(use_case, [doc(name) for name in ("a", "b", "c", "d")])

    wait_for(use_case, api.delete(use_case, "a"))
    assert ids(use_case) == {"b", "c", "d"}

    wait_for(use_case, api.delete(use_case, ["b", "c", "missing"]))
    assert ids(use_case) == {"d"}


def test_delete_by_filter(use_case):
    """A filter delete removes the matching documents and nothing else."""
    api.reconcile(use_case)
    write(use_case, [doc("a", org="mit"), doc("b", org="mit", level=2), doc("c", org="harvard")])

    wait_for(use_case, api.delete(use_case, filter=(any_of("org", "mit"), any_of("level", 2))))
    assert ids(use_case) == {"a", "c"}

    wait_for(use_case, api.delete(use_case, filter=(any_of("org", "mit"),)))
    assert ids(use_case) == {"c"}
