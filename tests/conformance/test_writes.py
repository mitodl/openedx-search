"""Conformance: upsert, delete, ``check_write`` and ``check_writes`` against the live index."""

import time
from dataclasses import replace

from openedx_search import api
from openedx_search.adapters import FilterOperator, get_adapter
from openedx_search.registry import get_registration

from .support import WRITE_POLL_SECONDS, WRITE_TIMEOUT_SECONDS, any_of, compare, doc, ids, wait_for, write

# More receipts than a page of Meilisearch's task list, which defaults to 20.
RECEIPT_COUNT = 25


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


def test_delete_by_an_ordered_filter(use_case):
    """A comparison in a delete filter removes the documents on its side of the bound only."""
    api.reconcile(use_case)
    write(use_case, [doc("a", level=1), doc("b", level=2), doc("c", level=3), doc("d")])

    wait_for(use_case, api.delete(use_case, filter=(compare("level", FilterOperator.GE, 2),)))
    assert ids(use_case) == {"a", "d"}


def test_check_writes_confirms_every_receipt_in_order(use_case):
    """
    One check of many receipts returns each in order with its unit, until all complete.

    ``rebuild`` checks its window of unconfirmed batches this way, and
    ``OPENEDX_SEARCH_REBUILD_WINDOW`` can hold more receipts than an engine
    returns in one page of task statuses.
    """
    api.reconcile(use_case)
    adapter = get_adapter(get_registration(use_case))
    units = [f"unit-{number}" for number in range(RECEIPT_COUNT)]
    receipts = tuple(replace(adapter.upsert([doc(f"doc-{number}")]), unit=unit) for number, unit in enumerate(units))

    deadline = time.monotonic() + WRITE_TIMEOUT_SECONDS
    receipts = adapter.check_writes(receipts)
    while not all(receipt.complete for receipt in receipts) and time.monotonic() < deadline:
        time.sleep(WRITE_POLL_SECONDS)
        receipts = adapter.check_writes(receipts)

    assert [receipt.unit for receipt in receipts] == units
    assert all(receipt.complete for receipt in receipts)
    assert ids(use_case) == {f"doc-{number}" for number in range(RECEIPT_COUNT)}
