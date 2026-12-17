"""Conformance: ``reconcile`` creates the index from the declared schema and converges."""

import logging
from dataclasses import replace

import pytest

from openedx_search import api
from openedx_search.registry import UseCaseRegistration, register_use_case
from openedx_search.schema import Field

from .support import CONFORMANCE_SCHEMA, any_of, doc, ids, write


def test_reconcile_creates_the_index_once(use_case):
    """The first reconcile creates an empty index; the second changes nothing."""
    first = api.reconcile(use_case)
    second = api.reconcile(use_case)

    assert (first.index, first.version, first.changed) == (use_case, 1, True)
    assert (second.index, second.version, second.changed) == (use_case, 1, False)
    assert ids(use_case) == set()


def test_text_matches_only_searchable_fields(use_case):
    """A word in a declared searchable field matches; the same word in an unsearchable field does not."""
    api.reconcile(use_case)
    write(use_case, [doc("in-title", "heron"), doc("in-body", body="heron"), doc("in-note", note="heron")])

    assert ids(use_case, text="heron") == {"in-title", "in-body"}


def test_reconcile_applies_a_new_filterable_field_in_place(make_use_case):
    """Declaring a field filterable later is applied by reconcile, and the filter then works."""
    unfilterable = replace(
        CONFORMANCE_SCHEMA,
        fields=tuple(Field("org") if field.name == "org" else field for field in CONFORMANCE_SCHEMA.fields),
    )
    use_case = make_use_case(unfilterable)
    api.reconcile(use_case)
    with pytest.raises(ValueError, match="not declared filterable"):
        ids(use_case, any_of("org", "mit"))

    register_use_case(UseCaseRegistration(use_case, use_case, CONFORMANCE_SCHEMA), replace=True)
    assert api.reconcile(use_case).changed is True
    assert api.reconcile(use_case).changed is False

    write(use_case, [doc("mit", org="mit"), doc("other", org="other")])
    assert ids(use_case, any_of("org", "mit")) == {"mit"}


def test_a_new_filterable_field_reaches_stored_documents(engine, make_use_case, caplog):
    """Meilisearch filters stored documents at once; Typesense warns that they need a rebuild."""
    unfilterable = replace(
        CONFORMANCE_SCHEMA,
        fields=tuple(Field("org") if field.name == "org" else field for field in CONFORMANCE_SCHEMA.fields),
    )
    use_case = make_use_case(unfilterable)
    api.reconcile(use_case)
    stored = [doc("mit", org="mit"), doc("other", org="other")]
    write(use_case, stored)

    register_use_case(UseCaseRegistration(use_case, use_case, CONFORMANCE_SCHEMA), replace=True)
    with caplog.at_level(logging.WARNING, logger="openedx_search"):
        api.reconcile(use_case)
    if engine.name == "meilisearch":
        assert not caplog.text
        assert ids(use_case, any_of("org", "mit")) == {"mit"}
    else:
        assert "documents written before now lack them until a rebuild" in caplog.text

    api.rebuild(use_case, lambda: iter([api.SourceBatch(unit="all", documents=stored)]))
    assert ids(use_case, any_of("org", "mit")) == {"mit"}
