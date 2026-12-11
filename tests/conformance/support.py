"""Schema, documents and helpers shared by the conformance tests."""

from __future__ import annotations

import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from openedx_search import api
from openedx_search.adapters import (
    CredentialScope,
    FilterGroup,
    FilterOperator,
    FilterTerm,
    FilterValue,
    SearchQuery,
    WriteReceipt,
)
from openedx_search.schema import Capabilities, Field, FieldType, IndexSchema, Searchable

WRITE_TIMEOUT_SECONDS = 30.0
WRITE_POLL_SECONDS = 0.05

MODIFIED = datetime(2024, 5, 1, 12, 0, 0, tzinfo=UTC)

CONFORMANCE_SCHEMA = IndexSchema(
    name="conformance",
    fields=(
        Field("id", FieldType.STRING, required=True),
        Field(
            "title",
            FieldType.STRING,
            required=True,
            capabilities=Capabilities(searchable=Searchable(order=1)),
        ),
        Field("body", FieldType.STRING, capabilities=Capabilities(searchable=Searchable(order=2))),
        Field("note", FieldType.STRING),
        Field("org", FieldType.STRING, capabilities=Capabilities(filterable=True)),
        Field("level", FieldType.INT64, capabilities=Capabilities(filterable=True)),
        Field("published", FieldType.BOOL, capabilities=Capabilities(filterable=True)),
        Field("modified", FieldType.DATETIME, capabilities=Capabilities(filterable=True)),
        Field("tags", FieldType.OBJECT),
        Field("tags.level0", FieldType.STRING, array=True, capabilities=Capabilities(filterable=True)),
    ),
)


def doc(doc_id: str, title: str = "untitled", **fields: Any) -> dict[str, Any]:
    """Build one document of the conformance schema."""
    return {"id": doc_id, "title": title, **fields}


def write(use_case: str, documents: list[dict[str, Any]]) -> None:
    """Upsert the documents through the API and wait until the write completes."""
    wait_for(use_case, api.upsert(use_case, documents))


def wait_for(use_case: str, receipt: WriteReceipt) -> WriteReceipt:
    """Poll ``check_write`` until the write completes, as an indexing worker would."""
    deadline = time.monotonic() + WRITE_TIMEOUT_SECONDS
    receipt = api.check_write(use_case, receipt)
    while not receipt.complete and time.monotonic() < deadline:
        time.sleep(WRITE_POLL_SECONDS)
        receipt = api.check_write(use_case, receipt)
    assert receipt.complete, f"{receipt} did not complete within {WRITE_TIMEOUT_SECONDS:g}s"
    return receipt


def ids(use_case: str, *groups: FilterGroup, text: str = "") -> set[str]:
    """Return the ids of the documents a search through the API finds."""
    result = api.search(use_case, SearchQuery(text=text, filters=groups, limit=100))
    return {document["id"] for document in result.documents}


def ranked(use_case: str, text: str) -> list[str]:
    """Return the ids of the documents a text search finds, in result order."""
    result = api.search(use_case, SearchQuery(text=text, limit=100))
    return [document["id"] for document in result.documents]


def any_of(field: str, *values: FilterValue) -> FilterGroup:
    """Build a group of one term matching any of ``values``."""
    return FilterGroup((FilterTerm(field, values),))


def compare(field: str, operator: FilterOperator, value: FilterValue) -> FilterGroup:
    """Build a group of one term comparing ``field`` with one value."""
    return FilterGroup((FilterTerm(field, (value,), operator),))


def either(*terms: tuple[str, Iterable[FilterValue]]) -> FilterGroup:
    """Build a group that ORs one term per ``(field, values)`` pair."""
    return FilterGroup(tuple(FilterTerm(field, tuple(values)) for field, values in terms))


def whole_index() -> CredentialScope:
    """
    Return the scope of a credential that may read the whole index.

    openedx/openedx-search#44 makes an empty ``CredentialScope()`` raise and
    spells this ``CredentialScope(unrestricted=True)``; only this line changes.
    """
    return CredentialScope()
