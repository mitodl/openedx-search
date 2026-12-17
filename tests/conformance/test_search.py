"""Conformance: text, exact filters and paging through ``search``."""

from datetime import timedelta, timezone

import pytest

from openedx_search import api
from openedx_search.adapters import AdapterError, FilterGroup, FilterOperator, FilterTerm, SearchQuery

from .support import MODIFIED, any_of, compare, doc, either, ids, ranked, wait_for, write

EQ, LE, LT, GE, GT = (FilterOperator.EQ, FilterOperator.LE, FilterOperator.LT, FilterOperator.GE, FilterOperator.GT)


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


def test_string_filter_compares_the_whole_value(engine, catalog):
    """Punctuation is significant on both engines; case is significant on Typesense only."""
    assert ids(catalog, any_of("org", "a-b")) == {"a"}
    assert ids(catalog, any_of("org", "AB")) == {"b"}
    assert ids(catalog, any_of("org", "a")) == set()
    assert ids(catalog, any_of("org", "ab")) == ({"b"} if engine.name == "meilisearch" else set())


def test_accents_are_significant_in_a_string_filter(use_case):
    """An accented value and its plain spelling are different values."""
    api.reconcile(use_case)
    write(use_case, [doc("accented", org="é"), doc("plain", org="e")])

    assert ids(use_case, any_of("org", "e")) == {"plain"}
    assert ids(use_case, any_of("org", "é")) == {"accented"}


def test_ids_differing_only_in_case(engine, use_case):
    """Meilisearch finds both with an id filter; a delete by primary key removes one on both engines."""
    api.reconcile(use_case)
    write(use_case, [doc("case"), doc("CASE")])

    assert ids(use_case, any_of("id", "case")) == ({"case", "CASE"} if engine.name == "meilisearch" else {"case"})

    wait_for(use_case, api.delete(use_case, "CASE"))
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


def test_text_and_filters_combine(catalog):
    """A text query is narrowed by the filters sent with it."""
    assert ids(catalog, text="untitled") == {"a", "b", "c", "d"}
    assert ids(catalog, any_of("org", "AB"), text="untitled") == {"b"}


def test_equality_is_one_value_membership(catalog):
    """EQ matches what a one-value IN list matches, on every field type."""
    assert ids(catalog, compare("org", EQ, "AB")) == {"b"}
    assert ids(catalog, compare("org", EQ, "ab")) == ids(catalog, any_of("org", "ab"))
    assert ids(catalog, compare("id", EQ, "c")) == {"c"}
    assert ids(catalog, compare("level", EQ, 1)) == {"a", "d"}
    assert ids(catalog, compare("published", EQ, False)) == {"b"}
    assert ids(catalog, compare("modified", EQ, MODIFIED)) == {"a"}
    assert ids(catalog, compare("tags.level0", EQ, "physics")) == {"a"}


def test_ordered_comparisons_on_an_integer_field(catalog):
    """LE and GE include the bound, and LT and GT exclude it."""
    assert ids(catalog, compare("level", LE, 2)) == {"a", "b", "d"}
    assert ids(catalog, compare("level", LT, 2)) == {"a", "d"}
    assert ids(catalog, compare("level", GE, 2)) == {"b", "c"}
    assert ids(catalog, compare("level", GT, 2)) == {"c"}


def test_fractional_bound_on_an_integer_field(request, engine, catalog):
    """A term takes any number, so a float bound on an integer field compares numerically."""
    if engine.name == "typesense":
        request.applymarker(
            pytest.mark.xfail(
                raises=AdapterError,
                strict=True,
                reason="Typesense refuses a float literal in a filter on an int64 field: 'Not an int64'",
            )
        )

    assert ids(catalog, compare("level", GT, 1.5)) == {"b", "c"}


def test_ordered_comparisons_on_a_datetime_field(catalog):
    """A datetime bound compares instants, whatever its zone, and a document without the field never matches."""
    later = MODIFIED + timedelta(seconds=1)

    assert ids(catalog, compare("modified", LE, MODIFIED)) == {"a"}
    assert ids(catalog, compare("modified", LT, later)) == {"a"}
    assert ids(catalog, compare("modified", GE, later)) == {"b"}
    assert ids(catalog, compare("modified", GT, MODIFIED)) == {"b"}
    assert ids(catalog, compare("modified", GE, MODIFIED - timedelta(days=365))) == {"a", "b"}
    assert ids(catalog, compare("modified", LE, MODIFIED.astimezone(timezone(timedelta(hours=-5))))) == {"a"}


def test_ordered_comparisons_combine_with_membership(catalog):
    """A comparison ORs with the other terms of its group and ANDs with the other groups."""
    group = FilterGroup((FilterTerm("level", (2,), GT), FilterTerm("org", ("mit",))))

    assert ids(catalog, group) == {"c", "d"}
    assert ids(catalog, group, any_of("published", True)) == {"c"}
    assert ids(catalog, compare("level", GE, 2), compare("modified", LE, MODIFIED + timedelta(days=1))) == {"b"}


@pytest.mark.parametrize("field", ["org", "published", "id"])
def test_ordered_comparison_on_an_unordered_field_is_refused(catalog, field):
    """Only numbers and datetimes have an order, so a comparison on another field raises."""
    with pytest.raises(AdapterError, match="cannot be compared"):
        ids(catalog, compare(field, GE, 1))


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
