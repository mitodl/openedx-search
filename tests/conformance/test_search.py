"""Conformance: text, exact filters and paging through ``search``."""

from datetime import timedelta

import pytest

from openedx_search import api
from openedx_search.adapters import AdapterError, SearchQuery

from .support import MODIFIED, any_of, doc, either, ids, ranked, wait_for, write


@pytest.fixture(name="catalog")
def fixture_catalog(use_case):
    """Index a small catalog with every filterable field type."""
    api.reconcile(use_case)
    write(
        use_case,
        [
            doc("a", org="a-b", level=1, published=True, modified=MODIFIED, tags={"level0": ["math", "physics"]}),
            doc("b", org="AB", level=2, published=False, modified=MODIFIED + timedelta(seconds=1)),
            doc("c", org="a_b", level=3, published=True, tags={"level0": ["history"]}),
            doc("d", org="mit", level=1),
        ],
    )
    return use_case


def test_empty_text_matches_every_document(catalog):
    """An empty query string matches the whole index."""
    assert ids(catalog) == {"a", "b", "c", "d"}


def test_string_filter_is_exact(catalog):
    """A string term matches the exact value only: case and punctuation are significant."""
    assert ids(catalog, any_of("org", "a-b")) == {"a"}
    assert ids(catalog, any_of("org", "ab")) == set()
    assert ids(catalog, any_of("org", "AB")) == {"b"}


def test_id_filter_is_exact(use_case):
    """Ids differing only in case are different documents to an id filter and to a delete."""
    api.reconcile(use_case)
    write(use_case, [doc("case"), doc("CASE")])

    assert ids(use_case, any_of("id", "case")) == {"case"}

    wait_for(use_case, api.delete(use_case, filter=(any_of("id", "CASE"),)))
    assert ids(use_case) == {"case"}


def test_filter_on_each_field_type(catalog):
    """Integer, boolean, datetime, id and nested array terms are equality matches."""
    assert ids(catalog, any_of("level", 1)) == {"a", "d"}
    assert ids(catalog, any_of("published", False)) == {"b"}
    assert ids(catalog, any_of("modified", MODIFIED)) == {"a"}
    assert ids(catalog, any_of("id", "c")) == {"c"}
    assert ids(catalog, any_of("tags.level0", "physics")) == {"a"}


def test_terms_in_a_group_are_ored_and_groups_are_anded(catalog):
    """Several values are an IN list, terms in a group OR, and groups AND."""
    assert ids(catalog, any_of("level", 1, 3)) == {"a", "c", "d"}
    assert ids(catalog, either(("org", ["mit"]), ("published", [False]))) == {"b", "d"}
    assert ids(catalog, any_of("level", 1, 3), any_of("published", True)) == {"a", "c"}


def test_paging_covers_every_match_once(catalog):
    """Consecutive pages partition the matches, and an exact total counts all of them."""
    pages = [api.search(catalog, SearchQuery(offset=offset, limit=3)) for offset in (0, 3, 6)]

    assert [len(page.documents) for page in pages] == [3, 1, 0]
    seen = [document["id"] for page in pages for document in page.documents]
    assert sorted(seen) == ["a", "b", "c", "d"]
    assert all(page.total == 4 for page in pages if page.total_is_exact)


def test_page_beyond_the_engine_cap_is_rejected(catalog):
    """A page the engine cannot return in full raises instead of returning a short page."""
    with pytest.raises(AdapterError):
        api.search(catalog, SearchQuery(limit=100_000))


@pytest.mark.parametrize("title_first", [True, False])
def test_declared_searchable_order_ranks_matches(use_case, title_first):
    """A match in the first searchable field outranks one in the second, whatever the write order."""
    api.reconcile(use_case)
    in_title, in_body = doc("in-title", "osprey"), doc("in-body", body="osprey")

    write(use_case, [in_title, in_body] if title_first else [in_body, in_title])

    assert ranked(use_case, "osprey") == ["in-title", "in-body"]
