"""Smoke tests for the openedx_search package and its Django app."""

import pytest
from django.apps import apps
from django.core.management.sql import emit_post_migrate_signal
from django.test import override_settings

import openedx_search
from openedx_search.adapters import DriftStatus, IncompatibleChange, get_adapter
from openedx_search.apps import reconcile_on_migrate
from openedx_search.meilisearch import MeilisearchAdapter
from openedx_search.typesense import TypesenseAdapter
from tests.fixtures import STUDIO_COURSE


def test_version_is_set() -> None:
    """The package exposes the version it was installed with."""
    assert openedx_search.__version__


def test_app_is_installed() -> None:
    """The Django app loads under its expected label."""
    app_config = apps.get_app_config("openedx_search")
    assert app_config.verbose_name == "Open edX Search"


@pytest.mark.parametrize(
    "engine, adapter_class",
    [("meilisearch", MeilisearchAdapter), ("typesense", TypesenseAdapter)],
)
def test_app_ready_registers_the_engine_adapters(engine, adapter_class):
    """App initialization makes every shipped engine adapter resolvable."""
    apps.get_app_config("openedx_search").ready()
    with override_settings(
        OPENEDX_SEARCH_BACKENDS={
            "default": {
                "engine": engine,
                "url": "http://engine:7700",
                "api_key": "secret",
            }
        },
        OPENEDX_SEARCH_DEFAULT_BACKEND="default",
    ):
        adapter = get_adapter(STUDIO_COURSE)

    assert isinstance(adapter, adapter_class)


def _migrate():
    """Send ``post_migrate`` the way ``migrate`` does at the end of a run."""
    emit_post_migrate_signal(verbosity=0, interactive=False, db="default", apps=apps, plan=[])


@pytest.mark.django_db
def test_flush_does_not_reconcile(fake_adapter):
    """``flush`` sends ``post_migrate`` without a plan, and test teardown calls it."""
    fake_adapter.drift_status = DriftStatus.MISSING

    emit_post_migrate_signal(verbosity=0, interactive=False, db="default")

    assert fake_adapter.calls == []


@pytest.mark.django_db
def test_migrate_of_another_database_does_not_reconcile(fake_adapter):
    """The indexes do not depend on the database, so only the default one reconciles."""
    fake_adapter.drift_status = DriftStatus.MISSING

    reconcile_on_migrate(apps.get_app_config("openedx_search"), using="other", apps=apps, plan=[])

    assert fake_adapter.calls == []


@pytest.mark.django_db
def test_migrate_reconciles_the_registered_indexes(fake_adapter):
    """``migrate`` reaches the adapter of every registered use case."""
    fake_adapter.drift_status = DriftStatus.MISSING

    _migrate()

    assert fake_adapter.calls == [("drift",), ("reconcile",)]


@pytest.mark.django_db
def test_migrate_fails_on_an_incompatible_index(fake_adapter):
    """An index that cannot change in place makes ``migrate`` fail."""
    fake_adapter.drift_status = DriftStatus.INCOMPATIBLE

    with pytest.raises(IncompatibleChange, match="simple_index"):
        _migrate()


@pytest.mark.django_db
def test_migrate_skips_a_deployment_without_search(fake_adapter):
    """Without ``OPENEDX_SEARCH_BACKENDS`` no engine is contacted."""
    with override_settings(OPENEDX_SEARCH_BACKENDS={}):
        _migrate()

    assert fake_adapter.calls == []
