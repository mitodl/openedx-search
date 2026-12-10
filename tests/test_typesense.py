"""Tests for the Typesense adapter."""

import base64
import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import override_settings

from openedx_search.adapters import (
    AdapterError,
    CredentialScope,
    DriftStatus,
    FilterGroup,
    FilterOperator,
    FilterTerm,
    IncompatibleChange,
    IndexDrift,
    RebuildTarget,
    SearchCredential,
    SearchQuery,
    SearchResult,
    UnsupportedSchema,
    WriteFailed,
    WriteReceipt,
    get_adapter,
)
from openedx_search.config import BackendConfig
from openedx_search.registry import UseCaseRegistration
from openedx_search.schema import Capabilities, Field, FieldType, IndexSchema, Searchable
from openedx_search.transport import TransportError
from openedx_search.typesense import (
    DELETE_BATCH_SIZE,
    EXACT_SUFFIX,
    INDEX_FIELD,
    MAX_PAGE_SIZE,
    MAX_SEARCHABLE_FIELDS,
    TypesenseAdapter,
    register,
)
from tests.fixtures import STUDIO_COURSE, STUDIO_LIBRARY

MOMENT = datetime(2026, 1, 1, tzinfo=UTC)
MOMENT_SECONDS = 1767225600
SEARCH_KEY = "test-search-key"
# typesense-python 2.2.0: Client.keys.generate_scoped_search_key(SEARCH_KEY, <the
# parameters test_mint_credential_matches_the_typesense_reference embeds>).
SCOPED_KEY = (
    "eTlCNlYzd1BYVkVWNEhIWGFsWlY4YS9uN21JSmtNREFRRW5BaEdNSlRoMD10ZXN0eyJleHBpcmVzX2F0IjogMTc5ODg0ODAwMCwgInF1"
    "ZXJ5X2J5IjogImRpc3BsYXlfbmFtZSxibG9ja19pZCxjb250ZW50LGRlc2NyaXB0aW9uLHRhZ3MsdGFncy50YXhvbm9teSx0YWdzLmxl"
    "dmVsMCx0YWdzLmxldmVsMSx0YWdzLmxldmVsMix0YWdzLmxldmVsMyIsICJxdWVyeV9ieV93ZWlnaHRzIjogIjEyNywxMjYsMTI1LDEy"
    "NCwxMjMsMTIyLDEyMSwxMjAsMTE5LDExOCIsICJmaWx0ZXJfYnkiOiAiX19pbmRleDo9W2A0MWJhYmExYTNlNTU3ODU0NjAwYjU3ZDFk"
    "YjQzMDgzNWRjMmM3NmQ0YTU3YmExYzFkNTU2NGM5Nzg5ZDRhYzU4YF0gJiYgKG9yZ19fZXhhY3Q6PVtgYjhjY2JlNDU2NmM2Y2RhY2Qy"
    "MWRlYzY5YzJmMDMyNzYzMjE4NWVlN2VmMTEzOTc5MDgxOTcyYTAzM2ExN2M4ZmBdIHx8IGFjY2Vzc19pZDo9WzddKSIsICJleGNsdWRl"
    "X2ZpZWxkcyI6ICJibG9ja19pZF9fZXhhY3QsYmxvY2tfdHlwZV9fZXhhY3QsYnJlYWRjcnVtYnMudXNhZ2Vfa2V5X19leGFjdCxjb250"
    "ZW50LnByb2JsZW1fdHlwZXNfX2V4YWN0LGNvbnRleHRfa2V5X19leGFjdCxvcmdfX2V4YWN0LHRhZ3MubGV2ZWwwX19leGFjdCx0YWdz"
    "LmxldmVsMV9fZXhhY3QsdGFncy5sZXZlbDJfX2V4YWN0LHRhZ3MubGV2ZWwzX19leGFjdCx0YWdzLnRheG9ub215X19leGFjdCx1c2Fn"
    "ZV9rZXlfX2V4YWN0In0="
)
LIVE = "studio_content_v1_abc"


def sha(value):
    """Return the digest the adapter stores and filters on."""
    return hashlib.sha256(value.encode()).hexdigest()


STUDIO_TAG = sha("studio_content")


class FakeTransport:
    """Records requests and replays queued responses."""

    def __init__(self, responses=None):
        """Start with the given responses, in order."""
        self.responses = list(responses or [])
        self.requests = []

    def _next(self, method, path):
        """Return or raise the next queued response."""
        if not self.responses:
            raise AssertionError(f"unexpected request {method} {path}")  # pragma: no cover
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def request(self, method, path, body=None):
        """Record a JSON request."""
        self.requests.append((method, path, body))
        return self._next(method, path)

    def request_lines(self, method, path, items):
        """Record a JSON Lines request."""
        self.requests.append((method, path, list(items)))
        return self._next(method, path)

    def paths(self):
        """Return the method and path of every request, in order."""
        return [(method, path) for method, path, _ in self.requests]


def _missing():
    """Build the engine's not-found error."""
    return TransportError("missing", status=404)


def _backend(**kwargs):
    """Build a Typesense backend configuration."""
    return BackendConfig(
        name="default",
        engine="typesense",
        url="http://engine:8108",
        api_key="secret",
        **kwargs,
    )


def _adapter(registration=STUDIO_COURSE, transport=None, **backend):
    """Build an adapter that talks to the given fake transport."""
    return TypesenseAdapter(registration, _backend(**backend), transport=transport or FakeTransport())


def _registration(*fields, version=1):
    """Build a registration around the given fields plus ``id``."""
    schema = IndexSchema(
        name="small",
        version=version,
        fields=(Field("id", FieldType.STRING, required=True),) + fields,
    )
    return UseCaseRegistration(use_case="small", index="small", schema=schema)


FILTERABLE = _registration(
    Field("org", FieldType.STRING, capabilities=Capabilities(filterable=True)),
    Field("access_id", FieldType.INT64, capabilities=Capabilities(filterable=True)),
    Field("published", FieldType.BOOL, capabilities=Capabilities(filterable=True)),
    Field("score", FieldType.FLOAT, capabilities=Capabilities(filterable=True)),
    Field("modified", FieldType.DATETIME, capabilities=Capabilities(filterable=True)),
    Field("title", FieldType.STRING, capabilities=Capabilities(searchable=True)),
)


def _collection(adapter, name=LIVE, **overrides):
    """Describe a live collection that matches the adapter's schema."""
    return {**adapter.collection_schema(name), **overrides}


def _filter_by(path):
    """Return the decoded ``filter_by`` query parameter of a request path."""
    return parse_qs(urlsplit(path).query)["filter_by"][0]


def _embedded(api_key):
    """Decode the parameters a scoped key embeds (after a 44-character digest and 4-character prefix)."""
    return json.loads(base64.b64decode(api_key).decode()[48:])


def test_fields_render_the_schema():
    """Types, requiredness, capabilities, nested paths, hidden fields and free-form keys."""
    fields = {field["name"]: field for field in _adapter().fields()}

    assert "id" not in fields
    assert fields["usage_key"] == {
        "name": "usage_key",
        "type": "string",
        "index": True,
        "optional": False,
        "facet": False,
        "sort": False,
        "store": True,
    }
    assert fields["display_name"]["sort"] is True
    assert fields["modified"] == {
        "name": "modified",
        "type": "int64",
        "index": True,
        "optional": True,
        "facet": False,
        "sort": True,
        "store": True,
    }
    assert fields["org"]["facet"] is True
    assert fields["access_id"]["type"] == "int64"
    assert fields["tags.level0"]["type"] == "string[]"
    assert fields["breadcrumbs"]["type"] == "object[]"
    assert fields["content\\..*"] == {
        "name": "content\\..*",
        "type": "string",
        "index": True,
        "optional": True,
        "facet": False,
        "sort": False,
        "store": True,
    }
    assert fields[INDEX_FIELD] == {
        "name": INDEX_FIELD,
        "type": "string",
        "index": True,
        "optional": True,
        "facet": False,
        "sort": False,
        "store": False,
    }


def test_filterable_strings_get_hidden_digest_companions():
    """Each filterable string field is followed by its unstored, optional companion."""
    names = [field["name"] for field in _adapter().fields()]
    fields = {field["name"]: field for field in _adapter().fields()}

    assert names[names.index("org") + 1] == "org" + EXACT_SUFFIX
    assert fields["tags.level0" + EXACT_SUFFIX] == {
        "name": "tags.level0" + EXACT_SUFFIX,
        "type": "string[]",
        "index": True,
        "optional": True,
        "facet": False,
        "sort": False,
        "store": False,
    }
    # Not a string, not filterable, or the primary key: no companion.
    assert "access_id" + EXACT_SUFFIX not in fields
    assert "display_name" + EXACT_SUFFIX not in fields
    assert "tags" + EXACT_SUFFIX not in fields
    assert "id" + EXACT_SUFFIX not in fields


def test_free_form_keys_follow_every_declared_field():
    """A declared child must precede the pattern that would also match it."""
    names = [field["name"] for field in _adapter(STUDIO_LIBRARY).fields()]

    assert names.index("content.problem_types" + EXACT_SUFFIX) < names.index("content\\..*")
    assert names[-3:] == [INDEX_FIELD, "content\\..*", "published\\.content\\..*"]


def test_indexing_follows_capabilities_and_object_paths():
    """Capabilities index a field; so do a searchable ancestor and an indexed child."""
    fields = {field["name"]: field for field in _adapter(STUDIO_LIBRARY).fields()}

    # No capability anywhere on the path.
    assert fields["num_children"]["index"] is False
    assert fields["units"]["index"] is False
    assert fields["units.key"]["index"] is False
    assert fields["published.content"]["index"] is False
    assert fields["published\\.content\\..*"]["index"] is False
    # A filterable child indexes its object array parent, but not its sibling.
    assert fields["breadcrumbs"]["index"] is True
    assert fields["breadcrumbs.usage_key"]["index"] is True
    assert fields["breadcrumbs.display_name"]["index"] is False
    # Every child of a searchable object is searched, so it is indexed.
    assert fields["content.child_usage_keys"]["index"] is True
    # A searchable leaf indexes its unsearchable parent.
    assert fields["published"]["index"] is True
    assert fields["published.num_children"]["index"] is False


def test_free_form_keys_inside_an_object_array_are_arrays():
    """Typesense requires array types for every field inside an object array."""
    registration = _registration(
        Field("items", FieldType.OBJECT, array=True),
        Field(
            "items.extra",
            FieldType.OBJECT,
            array=True,
            additional_properties=True,
            capabilities=Capabilities(searchable=True),
        ),
    )
    fields = {field["name"]: field for field in _adapter(registration).fields()}

    assert fields["items\\.extra\\..*"]["type"] == "string[]"


def test_nested_fields_are_enabled_only_for_object_schemas():
    """``enable_nested_fields`` follows whether the schema declares an object."""
    flat = _registration(Field("title", FieldType.STRING))

    assert _adapter().collection_schema("x")["enable_nested_fields"] is True
    schema = _adapter(flat).collection_schema("x")
    assert schema["enable_nested_fields"] is False
    assert [field["name"] for field in schema["fields"]] == ["title", INDEX_FIELD]


def test_search_parameters_follow_the_searchable_order():
    """Ordered fields first, unordered last in declaration order, weights descending."""
    registration = _registration(
        Field("body", FieldType.STRING, capabilities=Capabilities(searchable=True)),
        Field("title", FieldType.STRING, capabilities=Capabilities(searchable=Searchable(order=1))),
        Field("summary", FieldType.STRING, capabilities=Capabilities(searchable=True)),
    )

    assert _adapter(registration).search_parameters() == {
        "query_by": "title,body,summary",
        "query_by_weights": "127,126,125",
    }


def test_search_parameters_are_empty_without_searchable_fields():
    """A schema with nothing searchable embeds no query parameters."""
    assert not _adapter(_registration(Field("title", FieldType.STRING))).search_parameters()


def test_validate_schema_accepts_the_studio_schemas():
    """Both consumer schemas fit the ranking levels and use no reserved names."""
    _adapter(STUDIO_COURSE).validate_schema()
    _adapter(STUDIO_LIBRARY).validate_schema()


def test_validate_schema_rejects_more_searchable_fields_than_ranking_levels():
    """Typesense ranks weights into 16 levels, so a 17th field would tie."""
    fields = tuple(
        Field(f"f{position}", FieldType.STRING, capabilities=Capabilities(searchable=True))
        for position in range(MAX_SEARCHABLE_FIELDS + 1)
    )

    with pytest.raises(UnsupportedSchema, match="17 searchable fields"):
        _adapter(_registration(*fields)).validate_schema()


def test_validate_schema_rejects_reserved_field_names():
    """Declared fields cannot collide with the hidden fields."""
    registration = _registration(
        Field("__index", FieldType.STRING),
        Field("org__exact", FieldType.STRING),
    )

    with pytest.raises(UnsupportedSchema, match="reserved field names __index, org__exact"):
        _adapter(registration).validate_schema()


def test_reconcile_creates_a_collection_and_points_the_alias(monkeypatch):
    """The first collection is named like a rebuild target and the alias points at it."""
    generation = uuid.UUID(int=0xABC)
    monkeypatch.setattr("openedx_search.typesense.uuid.uuid4", lambda: generation)
    transport = FakeTransport([_missing(), _missing(), {}, {}])
    adapter = _adapter(transport=transport)

    result = adapter.reconcile()

    name = f"studio_content_v1_{generation.hex}"
    assert result.changed is True
    assert result.version == 1
    assert transport.paths() == [
        ("GET", "/aliases/studio_content"),
        ("GET", "/collections/studio_content"),
        ("POST", "/collections"),
        ("PUT", "/aliases/studio_content"),
    ]
    assert transport.requests[2][2] == adapter.collection_schema(name)
    assert transport.requests[3][2] == {"collection_name": name}


def test_reconcile_reports_no_change_for_a_matching_collection():
    """Engine-reported extras, field order and materialized free-form keys are not drift."""
    adapter = _adapter()
    collection = _collection(adapter)
    collection["fields"] = [
        {**field, "locale": "", "stem": False, "infix": False} for field in reversed(collection["fields"])
    ] + [{"name": "content.html_content", "type": "string", "index": True, "optional": True}]
    transport = FakeTransport([{"collection_name": LIVE}, collection])
    adapter = _adapter(transport=transport)

    assert adapter.reconcile().changed is False
    assert transport.paths() == [("GET", "/aliases/studio_content"), ("GET", f"/collections/{LIVE}")]


def test_reconcile_patches_one_change_per_request():
    """Changed and removed fields are separate requests; new fields share one."""
    adapter = _adapter()
    collection = _collection(adapter)
    fields = [field for field in collection["fields"] if field["name"] != "description"]
    fields = [{**field, "facet": False} if field["name"] == "org" else field for field in fields]
    fields.append({"name": "legacy", "type": "string", "index": True, "optional": True})
    collection["fields"] = fields
    transport = FakeTransport([{"collection_name": LIVE}, collection, {}, {}, {}])
    adapter = _adapter(transport=transport)
    wanted = {field["name"]: field for field in adapter.fields()}

    assert adapter.reconcile().changed is True
    assert [request[:2] for request in transport.requests[2:]] == [("PATCH", f"/collections/{LIVE}")] * 3
    assert [request[2] for request in transport.requests[2:]] == [
        {"fields": [{"name": "org", "drop": True}, wanted["org"]]},
        {"fields": [{"name": "legacy", "drop": True}]},
        {"fields": [wanted["description"]]},
    ]


def test_reconcile_changes_parents_before_children():
    """Typesense rejects one request that changes an object and its child."""
    registration = _registration(
        Field("obj", FieldType.OBJECT),
        Field("obj.a", FieldType.INT32, capabilities=Capabilities(filterable=True)),
    )
    adapter = _adapter(registration)
    collection = _collection(adapter, name="small_v1_g")
    collection["fields"] = [
        {**field, "index": False} if field["name"] in ("obj", "obj.a") else field
        for field in reversed(collection["fields"])
    ]
    transport = FakeTransport([{"collection_name": "small_v1_g"}, collection, {}, {}])

    _adapter(registration, transport).reconcile()

    assert [request[2]["fields"][0]["name"] for request in transport.requests[2:]] == ["obj", "obj.a"]


def _without_org_companion(num_documents):
    """Return a live collection whose ``org`` is not yet filterable, holding ``num_documents``."""
    collection = _collection(_adapter(), num_documents=num_documents)
    collection["fields"] = [field for field in collection["fields"] if field["name"] != "org" + EXACT_SUFFIX]
    return collection


def test_drift_reports_a_hidden_field_for_existing_documents_as_incompatible():
    """Typesense fills an added field from stored values, so a hidden one would miss every existing document."""
    transport = FakeTransport([{"collection_name": LIVE}, _without_org_companion(num_documents=3)])

    report = _adapter(transport=transport).drift()

    assert report == IndexDrift("studio_content", 1, DriftStatus.INCOMPATIBLE, ("org__exact",), 1)


def test_reconcile_refuses_a_hidden_field_for_existing_documents():
    """Filters on the companion would silently miss the stored documents, so nothing is patched."""
    transport = FakeTransport([{"collection_name": LIVE}, _without_org_companion(num_documents=3)])

    with pytest.raises(IncompatibleChange, match="would gain org__exact.*bump the schema version"):
        _adapter(transport=transport).reconcile()

    assert [method for method, _ in transport.paths()] == ["GET", "GET"]


def test_drift_applies_a_nested_companion_in_place():
    """``store: false`` does not hide a nested field, so its stored parent fills it for existing documents."""
    collection = _collection(_adapter(), num_documents=3)
    collection["fields"] = [field for field in collection["fields"] if field["name"] != "tags.level0" + EXACT_SUFFIX]
    transport = FakeTransport([{"collection_name": LIVE}, collection])

    report = _adapter(transport=transport).drift()

    assert report == IndexDrift("studio_content", 1, DriftStatus.SETTINGS, ("tags.level0__exact",), 1)


def test_reconcile_adds_hidden_fields_to_an_empty_collection():
    """Nothing is missed when the collection holds no documents."""
    adapter = _adapter()
    collection = _collection(adapter, num_documents=0)
    collection["fields"] = [field for field in collection["fields"] if field["name"] != INDEX_FIELD]
    transport = FakeTransport([{"collection_name": LIVE}, collection, {}])

    assert _adapter(transport=transport).reconcile().changed is True
    assert [field["name"] for field in transport.requests[2][2]["fields"]] == [INDEX_FIELD]


def test_reconcile_leaves_another_schema_version_alone(caplog):
    """During a migration the old index keeps serving readers until the rebuild commits."""
    transport = FakeTransport([{"collection_name": "studio_content_v2_abc"}])

    with caplog.at_level(logging.WARNING, logger="openedx_search.typesense"):
        result = _adapter(transport=transport).reconcile()

    assert result.changed is False
    assert transport.paths() == [("GET", "/aliases/studio_content")]
    assert "serves schema version 2" in caplog.text


def test_reconcile_rejects_an_alias_it_did_not_create():
    """A collection name without the index and version prefix is not ours to patch."""
    transport = FakeTransport([{"collection_name": "hand_made"}])

    with pytest.raises(AdapterError, match="did not create"):
        _adapter(transport=transport).reconcile()


def test_reconcile_refuses_to_change_nested_fields():
    """``enable_nested_fields`` is fixed when a collection is created."""
    adapter = _adapter()
    transport = FakeTransport([{"collection_name": LIVE}, _collection(adapter, enable_nested_fields=False)])

    with pytest.raises(IncompatibleChange, match="rebuild the index"):
        _adapter(transport=transport).reconcile()


def test_reconcile_fails_when_typesense_refuses_a_field_change():
    """Typesense refuses a change the stored documents do not fit; the earlier ones stay applied."""
    adapter = _adapter()
    collection = _collection(adapter)
    collection["fields"] = [
        {**field, "facet": False} if field["name"] == "org" else field
        for field in collection["fields"]
        if field["name"] != "description"
    ]
    refused = TransportError("engine returned HTTP 400", status=400, detail="Field `description` is required.")
    transport = FakeTransport([{"collection_name": LIVE}, collection, {}, refused])

    with pytest.raises(
        IncompatibleChange,
        match=r"refused to change description .* after 1 of 2 changes \(Field `description` is required\.\)",
    ):
        _adapter(transport=transport).reconcile()


def test_reconcile_propagates_other_patch_failures():
    """Only a 400 is a refused change; an unavailable engine surfaces as itself."""
    adapter = _adapter()
    collection = _collection(adapter)
    collection["fields"] = [field for field in collection["fields"] if field["name"] != "description"]
    failure = TransportError("engine returned HTTP 503", status=503)
    transport = FakeTransport([{"collection_name": LIVE}, collection, failure])

    with pytest.raises(TransportError) as raised:
        _adapter(transport=transport).reconcile()

    assert not isinstance(raised.value, IncompatibleChange)


def test_drift_reports_a_missing_index():
    """No alias and no collection is what reconcile creates."""
    transport = FakeTransport([_missing(), _missing()])

    assert _adapter(transport=transport).drift() == IndexDrift("studio_content", 1, DriftStatus.MISSING)


def test_drift_reports_another_schema_version_as_a_rebuild():
    """The live version comes from the collection the alias points at."""
    transport = FakeTransport([{"collection_name": "studio_content_v2_abc"}])

    assert _adapter(transport=transport).drift() == IndexDrift(
        "studio_content", 1, DriftStatus.REBUILD_REQUIRED, live_version=2
    )


def test_drift_reports_a_matching_collection_in_sync():
    """A collection with the rendered fields is in sync."""
    adapter = _adapter()
    transport = FakeTransport([{"collection_name": LIVE}, _collection(adapter)])

    assert _adapter(transport=transport).drift() == IndexDrift("studio_content", 1, DriftStatus.IN_SYNC, live_version=1)


def test_drift_names_the_fields_reconcile_would_change_without_patching():
    """Changed, removed and new fields are reported; nothing is written."""
    adapter = _adapter()
    collection = _collection(adapter)
    fields = [field for field in collection["fields"] if field["name"] != "description"]
    fields = [{**field, "facet": False} if field["name"] == "org" else field for field in fields]
    fields.append({"name": "legacy", "type": "string", "index": True, "optional": True})
    collection["fields"] = fields
    transport = FakeTransport([{"collection_name": LIVE}, collection])

    report = _adapter(transport=transport).drift()

    assert report == IndexDrift("studio_content", 1, DriftStatus.SETTINGS, ("description", "legacy", "org"), 1)
    assert [method for method, _ in transport.paths()] == ["GET", "GET"]


def test_drift_reports_nested_fields_as_incompatible():
    """``enable_nested_fields`` cannot change on an existing collection."""
    adapter = _adapter()
    transport = FakeTransport([{"collection_name": LIVE}, _collection(adapter, enable_nested_fields=False)])

    assert _adapter(transport=transport).drift() == IndexDrift(
        "studio_content", 1, DriftStatus.INCOMPATIBLE, ("enable_nested_fields",), 1
    )


def test_reconcile_rejects_an_alias_to_a_missing_collection():
    """A dangling alias needs a person, not a new collection."""
    transport = FakeTransport([{"collection_name": LIVE}, _missing()])

    with pytest.raises(AdapterError, match="missing collection"):
        _adapter(transport=transport).reconcile()


def test_reconcile_refuses_a_collection_named_like_the_index():
    """Typesense cannot create an alias whose name a collection already uses."""
    transport = FakeTransport([_missing(), {"name": "studio_content", "fields": []}])

    with pytest.raises(AdapterError, match="without an alias"):
        _adapter(transport=transport).reconcile()


@pytest.mark.parametrize("response", [{"name": "x"}, []])
def test_reconcile_rejects_an_invalid_alias(response):
    """An alias without a collection name is not usable."""
    with pytest.raises(AdapterError, match="invalid alias"):
        _adapter(transport=FakeTransport([response])).reconcile()


@pytest.mark.parametrize(
    "collection, message",
    [
        ([], "invalid collection description"),
        ({"enable_nested_fields": True, "fields": None}, "invalid collection fields"),
        ({"enable_nested_fields": True, "fields": [{"type": "string"}]}, "invalid collection field"),
    ],
)
def test_reconcile_rejects_an_invalid_collection(collection, message):
    """A collection description the adapter cannot read is an error."""
    transport = FakeTransport([{"collection_name": LIVE}, collection])

    with pytest.raises(AdapterError, match=message):
        _adapter(transport=transport).reconcile()


@pytest.mark.parametrize("call", ["alias", "collection"])
def test_reconcile_propagates_transport_failures(call):
    """Only a 404 means missing; any other failure surfaces."""
    failure = TransportError("engine returned HTTP 503", status=503)
    responses = [failure] if call == "alias" else [_missing(), failure]

    with pytest.raises(TransportError):
        _adapter(transport=FakeTransport(responses)).reconcile()


def test_begin_rebuild_removes_leftovers_and_creates_the_target():
    """Old targets of this version go; anything an alias points at stays."""
    target = RebuildTarget("studio_content", 1, "new")
    transport = FakeTransport([
        {
            "aliases": [
                {"name": "studio_content", "collection_name": LIVE},
                # Another index whose name extends this index's prefix.
                {"name": "studio_content_v1_x", "collection_name": "studio_content_v1_x_v1_g"},
                {"name": "broken"},
            ]
        },
        [
            {"name": LIVE},
            {"name": "studio_content_v1_x_v1_g"},
            {"name": "studio_content_v1_crashed"},
            {"name": "studio_content_v1_gone"},
            {"name": "studio_content_v2_other"},
            {"name": "unrelated"},
            {"num_documents": 3},
        ],
        {},
        _missing(),
        {},
    ])
    adapter = _adapter(transport=transport)

    adapter.begin_rebuild(target)

    assert transport.paths() == [
        ("GET", "/aliases"),
        ("GET", "/collections?exclude_fields=fields"),
        ("DELETE", "/collections/studio_content_v1_crashed"),
        ("DELETE", "/collections/studio_content_v1_gone"),
        ("POST", "/collections"),
    ]
    assert transport.requests[-1][2] == adapter.collection_schema("studio_content_v1_new")


@pytest.mark.parametrize(
    "responses, message",
    [
        ([[]], "invalid alias list"),
        ([{"aliases": []}, {"collections": []}], "invalid collection list"),
    ],
)
def test_begin_rebuild_rejects_invalid_listings(responses, message):
    """The alias and collection listings must have the documented shape."""
    with pytest.raises(AdapterError, match=message):
        _adapter(transport=FakeTransport(responses)).begin_rebuild(RebuildTarget("studio_content", 1, "new"))


def test_commit_rebuild_points_the_alias_and_deletes_the_old_collection():
    """Readers move to the target in one alias update."""
    target = RebuildTarget("studio_content", 1, "new")
    transport = FakeTransport([{"name": target.name}, {"collection_name": LIVE}, {}, _missing()])

    _adapter(transport=transport).commit_rebuild(target)

    assert transport.paths() == [
        ("GET", "/collections/studio_content_v1_new"),
        ("GET", "/aliases/studio_content"),
        ("PUT", "/aliases/studio_content"),
        ("DELETE", f"/collections/{LIVE}"),
    ]
    assert transport.requests[2][2] == {"collection_name": "studio_content_v1_new"}


def test_commit_rebuild_refuses_a_missing_target():
    """A stale rebuild whose target was cleaned up must not repoint the alias."""
    transport = FakeTransport([_missing()])

    with pytest.raises(AdapterError, match="does not exist"):
        _adapter(transport=transport).commit_rebuild(RebuildTarget("studio_content", 1, "stale"))

    assert transport.paths() == [("GET", "/collections/studio_content_v1_stale")]


@pytest.mark.parametrize(
    "responses",
    [
        [{"name": "t"}, _missing(), _missing(), {}],
        [{"name": "t"}, {"collection_name": "studio_content_v1_new"}, {}],
    ],
)
def test_commit_rebuild_deletes_nothing_without_another_live_collection(responses):
    """A first rebuild, or a retried commit, only points the alias."""
    transport = FakeTransport(responses)

    _adapter(transport=transport).commit_rebuild(RebuildTarget("studio_content", 1, "new"))

    assert transport.paths()[-1] == ("PUT", "/aliases/studio_content")


def test_abort_rebuild_deletes_the_target():
    """A failed rebuild discards its target, and a missing one is fine."""
    transport = FakeTransport([{"collection_name": LIVE}, _missing()])

    _adapter(transport=transport).abort_rebuild(RebuildTarget("studio_content", 1, "new"))

    assert transport.paths()[-1] == ("DELETE", "/collections/studio_content_v1_new")


def test_abort_rebuild_keeps_a_target_the_alias_points_at():
    """A commit that failed after repointing the alias left the target live."""
    transport = FakeTransport([{"collection_name": "studio_content_v1_new"}])

    _adapter(transport=transport).abort_rebuild(RebuildTarget("studio_content", 1, "new"))

    assert transport.paths() == [("GET", "/aliases/studio_content")]


def test_abort_rebuild_propagates_a_transport_failure():
    """Only a missing target is ignored."""
    transport = FakeTransport([_missing(), _missing(), TransportError("down")])

    with pytest.raises(TransportError):
        _adapter(transport=transport).abort_rebuild(RebuildTarget("studio_content", 1, "new"))


def test_upsert_imports_the_batch_and_returns_a_complete_receipt():
    """Whole documents are replaced, tagged with the index, and every result is checked."""
    transport = FakeTransport([[{"success": True}, {"success": True}]])

    receipt = _adapter(transport=transport).upsert([{"id": "a"}, {"id": "b"}])

    assert receipt == WriteReceipt(complete=True)
    assert transport.requests == [
        (
            "POST",
            "/collections/studio_content/documents/import?action=upsert",
            [{"id": "a", INDEX_FIELD: STUDIO_TAG}, {"id": "b", INDEX_FIELD: STUDIO_TAG}],
        )
    ]


def test_upsert_adds_digest_companions():
    """Scalars, arrays and fields inside object arrays each get their digests."""
    transport = FakeTransport([[{"success": True}]])
    document = {
        "id": "a",
        "org": "MITx",
        "display_name": "Not filterable",
        "tags": {"level0": ["Colors", "Colors > Red"]},
        "breadcrumbs": [{"display_name": "Course", "usage_key": "block-v1:x"}],
    }

    _adapter(transport=transport).upsert([document])

    assert transport.requests[0][2] == [
        {
            "id": "a",
            "org": "MITx",
            "org__exact": sha("MITx"),
            "display_name": "Not filterable",
            "tags": {"level0": ["Colors", "Colors > Red"], "level0__exact": [sha("Colors"), sha("Colors > Red")]},
            "breadcrumbs": [
                {"display_name": "Course", "usage_key": "block-v1:x", "usage_key__exact": sha("block-v1:x")}
            ],
            INDEX_FIELD: STUDIO_TAG,
        }
    ]


def test_upsert_can_target_a_rebuild():
    """A rebuild batch goes to the target collection, not through the alias."""
    transport = FakeTransport([[{"success": True}]])

    _adapter(transport=transport).upsert([{"id": "a"}], target=RebuildTarget("studio_content", 1, "new"))

    assert transport.paths() == [("POST", "/collections/studio_content_v1_new/documents/import?action=upsert")]


def test_upsert_renders_datetimes_as_whole_posix_seconds():
    """Datetimes and float seconds become int64, nested and inside arrays too."""
    registration = _registration(
        Field("modified", FieldType.DATETIME),
        Field("events", FieldType.OBJECT, array=True),
        Field("events.at", FieldType.DATETIME, array=True),
        Field("events.label", FieldType.STRING, array=True),
        Field("count", FieldType.FLOAT),
    )
    transport = FakeTransport([[{"success": True}]])
    document = {
        "id": "a",
        "modified": MOMENT_SECONDS + 0.9,
        "events": [{"at": MOMENT, "label": "x"}, {"at": MOMENT_SECONDS + 1, "label": "y"}],
        "count": 1.5,
    }

    _adapter(registration, transport).upsert([document])

    assert transport.requests[0][2] == [
        {
            "id": "a",
            "modified": MOMENT_SECONDS,
            "events": [{"at": MOMENT_SECONDS, "label": "x"}, {"at": MOMENT_SECONDS + 1, "label": "y"}],
            "count": 1.5,
            INDEX_FIELD: sha("small"),
        }
    ]


def test_upsert_raises_for_rejected_documents():
    """A 200 import with a failed line is a failed write, without echoing the document."""
    transport = FakeTransport([
        [
            {"success": True},
            {"success": False, "code": 400, "error": "bad", "document": '{"secret": 1}'},
            "garbage",
        ]
    ])

    with pytest.raises(WriteFailed) as excinfo:
        _adapter(transport=transport).upsert([{"id": "a"}, {"id": "b"}, {"id": "c"}])

    assert str(excinfo.value) == ("Typesense rejected 2 of 3 documents at positions 1 (HTTP 400), 2 (HTTP None)")


def test_upsert_requires_one_result_per_document():
    """A short result list means the import cannot be trusted."""
    transport = FakeTransport([[{"success": True}]])

    with pytest.raises(AdapterError, match="1 import results for 2 documents"):
        _adapter(transport=transport).upsert([{"id": "a"}, {"id": "b"}])


def test_delete_by_primary_keys_filters_on_id():
    """Primary keys become one exact-match filter on the implicit id."""
    transport = FakeTransport([{"num_deleted": 1}])

    receipt = _adapter(transport=transport).delete(["a", "b-c"])

    assert receipt == WriteReceipt(complete=True)
    method, path, body = transport.requests[0]
    assert (method, urlsplit(path).path, body) == ("DELETE", "/collections/studio_content/documents", None)
    assert _filter_by(path) == "id:=[`a`,`b-c`]"


def test_delete_by_primary_keys_is_batched():
    """The ids travel in the query string, so a long list is split."""
    keys = [f"k{position}" for position in range(DELETE_BATCH_SIZE * 2 + 1)]
    transport = FakeTransport([{"num_deleted": 0}] * 3)

    _adapter(transport=transport).delete(keys)

    batches = [_filter_by(path) for _, path, _ in transport.requests]
    assert [batch.count("`") // 2 for batch in batches] == [DELETE_BATCH_SIZE, DELETE_BATCH_SIZE, 1]
    assert batches[2] == f"id:=[`k{DELETE_BATCH_SIZE * 2}`]"


def test_delete_by_filter_renders_the_expression():
    """The abstract expression reaches the engine in its own syntax, on a target."""
    transport = FakeTransport([{"num_deleted": 0}])
    expression = (FilterGroup((FilterTerm("org", ("openedx",)),)),)

    _adapter(transport=transport).delete(filter=expression, target=RebuildTarget("studio_content", 1, "new"))

    path = transport.requests[0][1]
    assert urlsplit(path).path == "/collections/studio_content_v1_new/documents"
    assert _filter_by(path) == f"(org__exact:=[`{sha('openedx')}`])"


def test_delete_requires_a_form():
    """A bare delete is refused before any request."""
    with pytest.raises(ValueError, match="primary_keys or filter"):
        _adapter().delete()


@pytest.mark.parametrize("response", [{}, {"num_deleted": True}, None])
def test_delete_rejects_an_invalid_response(response):
    """The engine must report how many documents it deleted."""
    transport = FakeTransport([response])

    with pytest.raises(AdapterError, match="invalid delete response"):
        _adapter(transport=transport).delete(["a"])


def test_render_filter_keeps_group_and_term_precedence():
    """Terms are ORed inside a group, groups are ANDed, and strings match on digests."""
    expression = (
        FilterGroup((FilterTerm("org", ("openedx", "a, (b) && c")), FilterTerm("access_id", (1, 2)))),
        FilterGroup((FilterTerm("published", (True, False)), FilterTerm("score", (1.5,)))),
        FilterGroup((FilterTerm("modified", (MOMENT,)), FilterTerm("id", ("x",)))),
    )

    assert _adapter(FILTERABLE).render_filter(expression) == (
        f"(org__exact:=[`{sha('openedx')}`,`{sha('a, (b) && c')}`] || access_id:=[1,2])"
        " && (published:=[true,false] || score:=[1.5])"
        f" && (modified:=[{MOMENT_SECONDS}] || id:=[`x`])"
    )


def test_render_filter_renders_equality_as_one_value_membership():
    """EQ is IN with one value, so strings still match on their digests."""
    expression = (
        FilterGroup((FilterTerm("org", ("openedx",), FilterOperator.EQ),)),
        FilterGroup((FilterTerm("access_id", (3,), "="), FilterTerm("id", ("x",), FilterOperator.EQ))),
    )

    assert _adapter(FILTERABLE).render_filter(expression) == (
        f"(org__exact:=[`{sha('openedx')}`]) && (access_id:=[3] || id:=[`x`])"
    )


def test_render_filter_renders_ordered_comparisons():
    """A comparison reaches the engine as one, with a datetime as POSIX seconds."""
    expression = (
        FilterGroup((FilterTerm("modified", (MOMENT,), FilterOperator.LE),)),
        FilterGroup((FilterTerm("access_id", (2,), FilterOperator.GT), FilterTerm("score", (1.5,), FilterOperator.LT))),
        FilterGroup((FilterTerm("access_id", (7,), FilterOperator.GE),)),
    )

    assert _adapter(FILTERABLE).render_filter(expression) == (
        f"(modified:<={MOMENT_SECONDS}) && (access_id:>2 || score:<1.5) && (access_id:>=7)"
    )


@pytest.mark.parametrize(
    "term, message",
    [
        (FilterTerm("missing", ("x",)), "not declared"),
        (FilterTerm("title", ("x",)), "not filterable"),
        (FilterTerm("org", (1,)), "takes string filter values"),
        (FilterTerm("id", ("a`b",)), "backtick"),
        (FilterTerm("org", (1,), FilterOperator.GE), "cannot be compared with >="),
        (FilterTerm("published", (1,), FilterOperator.LT), "cannot be compared with <"),
        (FilterTerm("id", (1,), FilterOperator.LE), "cannot be compared with <="),
    ],
)
def test_render_filter_refuses_what_it_cannot_match_exactly(term, message):
    """Undeclared, unfilterable and unquotable terms fail before reaching the engine."""
    with pytest.raises(AdapterError, match=message):
        _adapter(FILTERABLE).render_filter((FilterGroup((term,)),))


def test_check_write_returns_a_complete_receipt_without_a_request():
    """Typesense writes are complete when they return."""
    transport = FakeTransport()
    receipt = WriteReceipt(complete=True)

    assert _adapter(transport=transport).check_write(receipt) is receipt
    assert not transport.requests


def test_check_write_rejects_an_incomplete_receipt():
    """Only an asynchronous engine issues an incomplete receipt."""
    with pytest.raises(AdapterError, match="not from Typesense"):
        _adapter().check_write(WriteReceipt(task_id=3))


def test_check_writes_keeps_each_receipt_and_its_unit_without_a_request():
    """The rebuild window's batch check passes complete receipts through, units intact."""
    transport = FakeTransport()
    receipts = (WriteReceipt(complete=True, unit="course-1"), WriteReceipt(complete=True, unit="course-2"))

    assert _adapter(transport=transport).check_writes(receipts) == receipts
    assert not transport.requests


def _found(*documents, found=None, **extra):
    """Build a ``/multi_search`` response holding one search result."""
    hits = [{"document": document, "highlights": []} for document in documents]
    return {"results": [{"found": len(documents) if found is None else found, "hits": hits, **extra}]}


def test_search_sends_the_text_page_and_filters():
    """Text queries the ranked fields; filters render against the digests; companions stay out."""
    transport = FakeTransport([_found({"id": "a", "display_name": "Intro"}, found=41)])
    query = SearchQuery(
        text="intro",
        filters=(FilterGroup((FilterTerm("org", ("openedx",)),)),),
        offset=20,
        limit=10,
    )

    result = _adapter(transport=transport).search(query)

    assert result == SearchResult(
        documents=({"id": "a", "display_name": "Intro"},),
        total=41,
        total_is_exact=True,
    )
    method, path, body = transport.requests[0]
    assert (method, path) == ("POST", "/multi_search")
    adapter = _adapter()
    assert body == {
        "searches": [
            {
                "collection": "studio_content",
                "q": "intro",
                "offset": 20,
                "limit": 10,
                **adapter.search_parameters(),
                "filter_by": f"(org{EXACT_SUFFIX}:=[`{sha('openedx')}`])",
                "exclude_fields": (
                    "block_id__exact,block_type__exact,breadcrumbs.usage_key__exact,"
                    "content.problem_types__exact,context_key__exact,org__exact,tags.level0__exact,"
                    "tags.level1__exact,tags.level2__exact,tags.level3__exact,tags.taxonomy__exact,"
                    "usage_key__exact"
                ),
            }
        ]
    }


def test_search_without_text_matches_every_document():
    """An empty text is Typesense's wildcard, which needs no ``query_by``."""
    transport = FakeTransport([_found()])

    result = _adapter(_registration(Field("title", FieldType.STRING)), transport=transport).search(SearchQuery())

    assert result == SearchResult(documents=(), total=0, total_is_exact=True)
    assert transport.requests[0][2] == {"searches": [{"collection": "small", "q": "*", "offset": 0, "limit": 20}]}


def test_search_rejects_a_page_over_the_engine_cap():
    """Typesense refuses more than 250 hits per page; the adapter refuses first."""
    transport = FakeTransport()

    with pytest.raises(AdapterError, match="at most 250"):
        _adapter(transport=transport).search(SearchQuery(limit=MAX_PAGE_SIZE + 1))
    assert not transport.requests


def test_search_rejects_text_without_a_searchable_field():
    """Typesense needs ``query_by`` for anything but the wildcard."""
    adapter = _adapter(_registration(Field("title", FieldType.STRING)))

    with pytest.raises(AdapterError, match="no searchable field"):
        adapter.search(SearchQuery(text="hello"))


def test_search_reports_a_cut_off_total_as_inexact():
    """A search stopped by ``search_cutoff_ms`` counted only part of the matches."""
    transport = FakeTransport([_found({"id": "a"}, found=9, search_cutoff=True)])

    result = _adapter(transport=transport).search(SearchQuery())

    assert result.total_is_exact is False


def test_search_raises_the_error_inside_a_successful_response():
    """``/multi_search`` answers HTTP 200 and puts the failed search's code in the result."""
    transport = FakeTransport([{"results": [{"code": 404, "error": "Collection not found"}]}])

    with pytest.raises(AdapterError, match=r"HTTP 404\): Collection not found"):
        _adapter(transport=transport).search(SearchQuery())


@pytest.mark.parametrize(
    "response",
    [
        None,
        {"results": []},
        {"results": ["x"]},
        {"results": [{"hits": []}]},
        {"results": [{"found": True, "hits": []}]},
        {"results": [{"found": 1, "hits": None}]},
        {"results": [{"found": 1, "hits": [{"document": "x"}]}]},
    ],
)
def test_search_rejects_an_invalid_response(response):
    """A malformed response fails instead of returning a wrong page."""
    with pytest.raises(AdapterError, match="Typesense returned"):
        _adapter(transport=FakeTransport([response])).search(SearchQuery())


def test_mint_credential_matches_the_typesense_reference(monkeypatch):
    """The scoped key is byte-identical to the official client's output."""
    monkeypatch.setattr(
        "openedx_search.typesense._now",
        lambda: datetime(2027, 1, 1, tzinfo=UTC),
    )
    transport = FakeTransport()
    scope = CredentialScope(filters=(FilterGroup((FilterTerm("org", ("openedx",)), FilterTerm("access_id", (7,)))),))
    adapter = _adapter(
        transport=transport,
        search_api_key=SEARCH_KEY,
        public_url="https://search.example.com",
    )

    credential = adapter.mint_credential(scope, timedelta(days=1))

    assert credential == SearchCredential(
        url="https://search.example.com",
        index_name="studio_content",
        api_key=SCOPED_KEY,
    )
    assert not transport.requests


def test_mint_credential_always_binds_the_index(monkeypatch):
    """An empty scope still filters on the index tag; the connection URL is the fallback."""
    monkeypatch.setattr("openedx_search.typesense._now", lambda: MOMENT)
    adapter = _adapter(_registration(Field("title", FieldType.STRING)), search_api_key=SEARCH_KEY)

    credential = adapter.mint_credential(CredentialScope(unrestricted=True), timedelta(seconds=60))

    assert _embedded(credential.api_key) == {
        "expires_at": MOMENT_SECONDS + 60,
        "filter_by": f"{INDEX_FIELD}:=[`{sha('small')}`]",
    }
    assert credential.url == "http://engine:8108"


def test_mint_credential_expires_after_the_requested_lifetime():
    """The embedded expiry is the current time plus ``expires_in``."""
    before = int(datetime.now(UTC).timestamp())
    adapter = _adapter(_registration(Field("title", FieldType.STRING)), search_api_key=SEARCH_KEY)

    credential = adapter.mint_credential(CredentialScope(unrestricted=True), timedelta(hours=1))

    assert before + 3600 <= _embedded(credential.api_key)["expires_at"] <= before + 3601


def test_mint_credential_requires_a_search_key():
    """Typesense refuses a scoped key derived from the write key."""
    with pytest.raises(AdapterError, match="search_api_key"):
        _adapter().mint_credential(CredentialScope(unrestricted=True), timedelta(minutes=5))


def test_register_resolves_the_adapter():
    """Registering the engine lets the library resolve it from settings."""
    register()
    with override_settings(
        OPENEDX_SEARCH_BACKENDS={
            "default": {
                "engine": "typesense",
                "url": "http://engine:8108",
                "api_key": "secret",
                "search_api_key": SEARCH_KEY,
            }
        },
        OPENEDX_SEARCH_DEFAULT_BACKEND="default",
    ):
        adapter = get_adapter(STUDIO_COURSE)

    assert isinstance(adapter, TypesenseAdapter)
    assert adapter.backend.engine == "typesense"
