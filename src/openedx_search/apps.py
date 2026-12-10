"""
openedx_search Django application initialization.
"""

from django.apps import AppConfig
from django.conf import settings
from django.db import DEFAULT_DB_ALIAS
from django.db.models.signals import post_migrate


class OpenEdxSearchConfig(AppConfig):
    """
    Django app configuration for openedx_search.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "openedx_search"
    verbose_name = "Open edX Search"

    def ready(self) -> None:
        """Register the engine adapters the library ships and the deploy-time reconcile."""
        # Imported here so the app module stays free of engine code until the
        # settings are loaded, and so a consumer cannot import an adapter by
        # accident through this module.
        # pylint: disable=import-outside-toplevel
        from .meilisearch import register as register_meilisearch
        from .typesense import register as register_typesense

        register_meilisearch()
        register_typesense()
        post_migrate.connect(
            reconcile_on_migrate,
            sender=self,
            dispatch_uid="openedx_search.reconcile_on_migrate",
        )


def reconcile_on_migrate(sender, **kwargs) -> None:  # pylint: disable=unused-argument
    """
    Reconcile every registered index after ``migrate`` on the default database.

    ``post_migrate`` also fires once per ``migrate --database`` and from
    ``flush``, which test teardown calls. The indexes do not depend on the
    database, so only a ``migrate`` of the default database reconciles; ``flush``
    is told apart by the migration ``plan`` it does not send.

    A deployment without ``OPENEDX_SEARCH_BACKENDS`` has not set up search, so
    there is nothing to reconcile. Otherwise any failure propagates: an
    unreachable engine, an unsupported schema or an incompatible index makes
    ``migrate`` exit non-zero and stops the deploy.
    """
    if kwargs.get("using") != DEFAULT_DB_ALIAS or "plan" not in kwargs:
        return
    if not getattr(settings, "OPENEDX_SEARCH_BACKENDS", None):
        return
    from .api import reconcile_all  # pylint: disable=import-outside-toplevel

    reconcile_all()
