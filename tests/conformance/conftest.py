"""
Fixtures that give each conformance test its own use case on a live engine.

``engine`` is parametrized over every engine in ``engines.ENGINES`` and skips the
ones without a configured connection. Each use case gets a unique logical index,
and everything the adapter created for it is dropped after the test, whether it
passed or not.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from uuid import uuid4

import pytest
from django.apps import apps
from django.test import override_settings

from openedx_search.registry import UseCaseRegistration, register_use_case
from openedx_search.schema import IndexSchema

from .engines import LIVE_ENGINES, LiveEngine, engine_params
from .support import CONFORMANCE_SCHEMA


@pytest.fixture(name="engine", scope="session", params=engine_params())
def fixture_engine(request) -> Iterator[LiveEngine]:
    """Connect to one engine and provision its search key for the session."""
    live = LIVE_ENGINES[request.param]()
    live.create_search_key()
    yield live
    live.delete_search_key()


@pytest.fixture(name="make_use_case")
def fixture_make_use_case(engine: LiveEngine) -> Iterator[Callable[..., str]]:
    """
    Return a factory that registers a use case with a unique index on ``engine``.

    The factory takes an optional schema and returns the use case name. The
    adapters are registered the way the app does at startup, after the
    autouse fixture in ``tests/conftest.py`` cleared them.
    """
    indexes: list[str] = []

    def factory(schema: IndexSchema = CONFORMANCE_SCHEMA) -> str:
        name = f"conformance_{uuid4().hex[:12]}"
        register_use_case(UseCaseRegistration(use_case=name, index=name, schema=schema))
        indexes.append(name)
        return name

    apps.get_app_config("openedx_search").ready()
    with override_settings(
        OPENEDX_SEARCH_BACKENDS={"conformance": engine.backend()},
        OPENEDX_SEARCH_DEFAULT_BACKEND="conformance",
    ):
        try:
            yield factory
        finally:
            failures = {index: engine.drop(index) for index in indexes}
            assert not any(failures.values()), failures


@pytest.fixture(name="use_case")
def fixture_use_case(make_use_case: Callable[..., str]) -> str:
    """Register one use case with the conformance schema."""
    return make_use_case()
