"""Conformance: the rebuild lifecycle swaps a new index in and never disturbs the live one."""

from uuid import uuid4

import pytest

from openedx_search import api
from openedx_search.adapters import AdapterError, RebuildTarget, get_adapter
from openedx_search.registry import get_registration

from .support import doc, ids, write


class SourceFailed(RuntimeError):
    """A document source failed part way through."""


def target_for(use_case: str) -> RebuildTarget:
    """Mint a rebuild target for the use case, as ``api.rebuild`` does."""
    return RebuildTarget(index=use_case, version=1, generation=uuid4().hex)


def test_rebuild_swaps_in_the_new_documents(engine, use_case):
    """
    The live index serves its documents until the commit, then only the rebuilt ones.

    A write during the rebuild reaches both the live index and the target, so it
    survives the swap. The commit deletes the index it replaced.
    """
    api.reconcile(use_case)
    write(use_case, [doc("old")])
    observed = {}

    def source():
        yield api.SourceBatch(unit="first", documents=[doc("new-1")])
        observed["during"] = ids(use_case)
        write(use_case, [doc("concurrent")])
        observed["after concurrent write"] = ids(use_case)
        yield api.SourceBatch(unit="second", documents=[doc("new-2")])

    result = api.rebuild(use_case, source)

    assert result.documents == 2
    assert observed == {"during": {"old"}, "after concurrent write": {"old", "concurrent"}}
    assert ids(use_case) == {"new-1", "new-2", "concurrent"}
    assert len(engine.physical_names(use_case)) == 1


def test_rebuild_creates_a_missing_index(use_case):
    """A rebuild of an index that was never reconciled leaves it live."""
    api.rebuild(use_case, lambda: iter([api.SourceBatch(unit="only", documents=[doc("a")])]))

    assert ids(use_case) == {"a"}


def test_failed_rebuild_discards_the_target(engine, use_case):
    """A source failure aborts the rebuild: the target is gone and the live index is untouched."""
    api.reconcile(use_case)
    write(use_case, [doc("old")])
    live = engine.physical_names(use_case)

    def source():
        yield api.SourceBatch(unit="first", documents=[doc("new")])
        raise SourceFailed

    with pytest.raises(SourceFailed):
        api.rebuild(use_case, source)

    assert engine.physical_names(use_case) == live
    assert ids(use_case) == {"old"}


def test_begin_rebuild_removes_leftover_targets(engine, use_case):
    """A new target of the same version replaces a crashed rebuild's target, and abort removes it."""
    api.reconcile(use_case)
    live = engine.physical_names(use_case)
    adapter = get_adapter(get_registration(use_case))
    crashed, current = target_for(use_case), target_for(use_case)

    adapter.begin_rebuild(crashed)
    adapter.begin_rebuild(current)
    assert engine.physical_names(use_case) - live == {current.name}

    adapter.abort_rebuild(current)
    assert engine.physical_names(use_case) == live


def test_commit_of_a_removed_target_fails_without_touching_the_live_index(engine, use_case):
    """A stale rebuild whose target a newer rebuild removed cannot swap it in."""
    api.reconcile(use_case)
    write(use_case, [doc("old")])
    adapter = get_adapter(get_registration(use_case))
    stale, current = target_for(use_case), target_for(use_case)
    adapter.begin_rebuild(stale)
    adapter.begin_rebuild(current)

    with pytest.raises(AdapterError):
        adapter.commit_rebuild(stale)

    assert ids(use_case) == {"old"}
    adapter.abort_rebuild(current)
    assert len(engine.physical_names(use_case)) == 1


def test_abort_after_commit_leaves_the_target_live(engine, use_case):
    """Aborting a target that a commit already swapped in is a no-op, as after a failed cleanup."""
    api.reconcile(use_case)
    write(use_case, [doc("old")])
    adapter = get_adapter(get_registration(use_case))
    target = target_for(use_case)
    adapter.begin_rebuild(target)
    adapter.upsert([doc("new")], target=target)

    adapter.commit_rebuild(target)
    adapter.abort_rebuild(target)

    assert ids(use_case) == {"new"}
    assert len(engine.physical_names(use_case)) == 1
