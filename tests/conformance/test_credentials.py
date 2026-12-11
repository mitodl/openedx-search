"""
Conformance: a minted credential works against the engine directly and only within its scope.

These tests query the engine over HTTP with the returned url, index name and key,
the way the browser does, because the library never proxies those searches.
"""

import time
from datetime import timedelta

import pytest

from openedx_search import api
from openedx_search.adapters import CredentialScope, FilterOperator

from .support import MODIFIED, any_of, compare, doc, whole_index, write

ONE_HOUR = timedelta(hours=1)
REFUSED = (401, 403)


@pytest.fixture(name="tenants")
def fixture_tenants(use_case):
    """Index documents for two orgs."""
    api.reconcile(use_case)
    write(use_case, [doc("mit-1", org="mit"), doc("mit-2", org="mit"), doc("harvard-1", org="harvard")])
    return use_case


def test_scope_filter_is_enforced(engine, tenants):
    """The embedded filter hides other tenants, and a filter the client sends cannot widen it."""
    credential = api.mint_credential(tenants, CredentialScope((any_of("org", "mit"),)), ONE_HOUR)

    assert credential.index_name == tenants
    assert engine.hit_ids(engine.direct_search(credential, credential.index_name, None)) == {"mit-1", "mit-2"}
    assert engine.hit_ids(engine.direct_search(credential, credential.index_name, "mit-1")) == {"mit-1"}
    assert engine.hit_ids(engine.direct_search(credential, credential.index_name, "harvard-1")) == set()


def test_ordered_scope_filter_is_enforced(engine, use_case):
    """A release cutoff in the scope hides documents past it, even from a client filter that names them."""
    api.reconcile(use_case)
    write(use_case, [doc("released", modified=MODIFIED), doc("unreleased", modified=MODIFIED + timedelta(days=1))])
    scope = CredentialScope((compare("modified", FilterOperator.LE, MODIFIED),))

    credential = api.mint_credential(use_case, scope, ONE_HOUR)

    assert engine.hit_ids(engine.direct_search(credential, credential.index_name, None)) == {"released"}
    assert engine.hit_ids(engine.direct_search(credential, credential.index_name, "unreleased")) == set()


def test_credential_cannot_write(engine, tenants):
    """A minted credential is refused for a document write."""
    credential = api.mint_credential(tenants, whole_index(), ONE_HOUR)

    assert engine.direct_write(credential).status in REFUSED
    assert engine.hit_ids(engine.direct_search(credential, credential.index_name, None)) == {
        "mit-1",
        "mit-2",
        "harvard-1",
    }


def test_credential_is_bound_to_its_index(engine, make_use_case, tenants):
    """A whole-index credential for one index returns nothing from another index on the same engine."""
    other = make_use_case()
    api.reconcile(other)
    write(other, [doc("elsewhere")])
    credential = api.mint_credential(tenants, whole_index(), ONE_HOUR)

    response = engine.direct_search(credential, other, None)

    assert response.status in REFUSED or engine.hit_ids(response) == set()


def test_expired_credential_is_refused(engine, tenants):
    """A credential stops working once its lifetime passes."""
    credential = api.mint_credential(tenants, whole_index(), timedelta(seconds=2))
    assert engine.direct_search(credential, credential.index_name, None).status == 200

    time.sleep(3.5)

    assert engine.direct_search(credential, credential.index_name, None).status in REFUSED
