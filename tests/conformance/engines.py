"""
Live engine connections for the conformance suite.

The suite drives the adapters through the library. This module holds the few
operations a test needs outside the contract: creating the parent search key a
deployment would provision, listing and dropping what an adapter created, and
querying the engine with a minted credential the way a browser does.

An engine runs when both ``OPENEDX_SEARCH_TEST_<ENGINE>_URL`` and
``OPENEDX_SEARCH_TEST_<ENGINE>_API_KEY`` are set. The key must be the admin or
master key, because the suite creates and deletes a search key.
"""

from __future__ import annotations

import json
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import pytest

from openedx_search.adapters import SearchCredential

ENGINES = ("meilisearch", "typesense")
HTTP_TIMEOUT_SECONDS = 10


def _setting(engine: str, name: str) -> str:
    """Return one connection setting, or an empty string when it is unset."""
    return os.environ.get(f"OPENEDX_SEARCH_TEST_{engine.upper()}_{name}", "")


def engine_params() -> list[Any]:
    """Return one parameter per engine, skipped when its connection is not configured."""
    return [
        pytest.param(
            engine,
            marks=()
            if _setting(engine, "URL") and _setting(engine, "API_KEY")
            else pytest.mark.skip(
                reason=f"set OPENEDX_SEARCH_TEST_{engine.upper()}_URL and _API_KEY to run against {engine}"
            ),
        )
        for engine in ENGINES
    ]


@dataclass(frozen=True)
class Response:
    """Status and decoded body of one engine request."""

    status: int
    body: Any


def http(method: str, url: str, headers: dict[str, str], body: object = None) -> Response:
    """Send one JSON request and return the status instead of raising on an error status."""
    data = None if body is None else json.dumps(body).encode()
    request = Request(url, data=data, headers={"Content-Type": "application/json", **headers}, method=method)
    try:
        with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            status, content = response.status, response.read()
    except HTTPError as error:
        status, content = error.code, error.read()
        error.close()
    return Response(status, json.loads(content) if content else None)


class LiveEngine(ABC):
    """One configured engine and the requests the suite makes outside the adapter."""

    name: str

    def __init__(self) -> None:
        """Read the connection settings."""
        self.url = _setting(self.name, "URL").rstrip("/")
        self.api_key = _setting(self.name, "API_KEY")
        self.search_api_key = ""

    def admin(self, method: str, path: str, body: object = None) -> Response:
        """Send one request with the admin key."""
        return http(method, self.url + path, self.auth(self.api_key), body)

    def backend(self) -> dict[str, str]:
        """Return the ``OPENEDX_SEARCH_BACKENDS`` entry for this engine."""
        return {
            "engine": self.name,
            "url": self.url,
            "api_key": self.api_key,
            "search_api_key": self.search_api_key,
        }

    @abstractmethod
    def auth(self, key: str) -> dict[str, str]:
        """Return the header that presents ``key``."""

    @abstractmethod
    def create_search_key(self) -> None:
        """Create the parent key for minted credentials, as a deployment provisions it."""

    @abstractmethod
    def delete_search_key(self) -> None:
        """Delete the key ``create_search_key`` made."""

    @abstractmethod
    def physical_names(self, index: str) -> set[str]:
        """Return the engine indexes or collections the adapter created for ``index``."""

    @abstractmethod
    def drop(self, index: str) -> dict[str, int]:
        """Delete everything the adapter created for ``index`` and return the deletes that failed, by status."""

    @abstractmethod
    def direct_search(self, credential: SearchCredential, index_name: str, id_filter: str | None) -> Response:
        """Query ``index_name`` with the credential, optionally sending a filter on ``id``."""

    @abstractmethod
    def hit_ids(self, response: Response) -> set[str]:
        """Return the document ids of a successful direct search."""

    @abstractmethod
    def direct_write(self, credential: SearchCredential) -> Response:
        """Try to add a document with the credential."""


class Meilisearch(LiveEngine):
    """A Meilisearch server reached with its master key."""

    name = "meilisearch"

    def __init__(self) -> None:
        """Start without a search key."""
        super().__init__()
        self.search_key_uid = ""

    def auth(self, key: str) -> dict[str, str]:
        """Present the key as a bearer token."""
        return {"Authorization": f"Bearer {key}"}

    def create_search_key(self) -> None:
        """Create a listed key that allows search, which a tenant token needs as its parent."""
        response = self.admin(
            "POST",
            "/keys",
            {"description": "openedx-search conformance", "actions": ["search"], "indexes": ["*"], "expiresAt": None},
        )
        assert response.status == 201, response
        self.search_api_key = response.body["key"]
        self.search_key_uid = response.body["uid"]

    def delete_search_key(self) -> None:
        """Delete the search key."""
        assert self.admin("DELETE", f"/keys/{self.search_key_uid}").status == 204

    def physical_names(self, index: str) -> set[str]:
        """Return the live index and any rebuild targets."""
        response = self.admin("GET", "/indexes?limit=1000")
        assert response.status == 200, response
        return {
            entry["uid"]
            for entry in response.body["results"]
            if entry["uid"] == index or entry["uid"].startswith(f"{index}_v")
        }

    def drop(self, index: str) -> dict[str, int]:
        """Delete the live index and any rebuild targets."""
        statuses = {
            name: self.admin("DELETE", f"/indexes/{quote(name, safe='')}").status for name in self.physical_names(index)
        }
        return {name: status for name, status in statuses.items() if status != 202}

    def direct_search(self, credential: SearchCredential, index_name: str, id_filter: str | None) -> Response:
        """Search the way the frontend does, sending the tenant token."""
        body = {} if id_filter is None else {"filter": f"id IN [{json.dumps(id_filter)}]"}
        return http(
            "POST",
            f"{credential.url.rstrip('/')}/indexes/{quote(index_name, safe='')}/search",
            self.auth(credential.api_key),
            body,
        )

    def hit_ids(self, response: Response) -> set[str]:
        """Read the ids from the hits."""
        assert response.status == 200, response
        return {hit["id"] for hit in response.body["hits"]}

    def direct_write(self, credential: SearchCredential) -> Response:
        """Try to add a document with the tenant token."""
        return http(
            "POST",
            f"{credential.url.rstrip('/')}/indexes/{quote(credential.index_name, safe='')}/documents",
            self.auth(credential.api_key),
            [{"id": "intruder", "title": "intruder"}],
        )


class Typesense(LiveEngine):
    """A Typesense server reached with its bootstrap admin key."""

    name = "typesense"

    def __init__(self) -> None:
        """Start without a search key."""
        super().__init__()
        self.search_key_id = 0

    def auth(self, key: str) -> dict[str, str]:
        """Present the key in Typesense's header."""
        return {"X-TYPESENSE-API-KEY": key}

    def create_search_key(self) -> None:
        """Create a search-only key, the only kind Typesense derives scoped keys from."""
        response = self.admin(
            "POST",
            "/keys",
            {"description": "openedx-search conformance", "actions": ["documents:search"], "collections": ["*"]},
        )
        assert response.status == 201, response
        self.search_api_key = response.body["value"]
        self.search_key_id = response.body["id"]

    def delete_search_key(self) -> None:
        """Delete the search key."""
        assert self.admin("DELETE", f"/keys/{self.search_key_id}").status == 200

    def physical_names(self, index: str) -> set[str]:
        """Return the collections behind the alias, live or rebuild targets."""
        response = self.admin("GET", "/collections?exclude_fields=fields")
        assert response.status == 200, response
        return {entry["name"] for entry in response.body if entry["name"].startswith(f"{index}_v")}

    def drop(self, index: str) -> dict[str, int]:
        """Delete the alias and every collection behind it."""
        statuses = {
            f"alias {index}": self.admin("DELETE", f"/aliases/{quote(index, safe='')}").status,
            **{
                name: self.admin("DELETE", f"/collections/{quote(name, safe='')}").status
                for name in self.physical_names(index)
            },
        }
        return {name: status for name, status in statuses.items() if status not in (200, 404)}

    def direct_search(self, credential: SearchCredential, index_name: str, id_filter: str | None) -> Response:
        """Search the way the frontend does, sending the scoped key."""
        parameters = {"q": "*"} if id_filter is None else {"q": "*", "filter_by": f"id:=[`{id_filter}`]"}
        return http(
            "GET",
            f"{credential.url.rstrip('/')}/collections/{quote(index_name, safe='')}/documents/search?"
            + urlencode(parameters),
            self.auth(credential.api_key),
        )

    def hit_ids(self, response: Response) -> set[str]:
        """Read the ids from the hits."""
        assert response.status == 200, response
        return {hit["document"]["id"] for hit in response.body["hits"]}

    def direct_write(self, credential: SearchCredential) -> Response:
        """Try to add a document with the scoped key."""
        return http(
            "POST",
            f"{credential.url.rstrip('/')}/collections/{quote(credential.index_name, safe='')}/documents",
            self.auth(credential.api_key),
            {"id": "intruder", "title": "intruder"},
        )


LIVE_ENGINES: dict[str, type[LiveEngine]] = {"meilisearch": Meilisearch, "typesense": Typesense}
