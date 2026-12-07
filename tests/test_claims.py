# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import json

import pytest

from super_bee.claims import ClaimError, ClaimRecord, ClaimStore


def _read(store: ClaimStore, repo: str, number: int = 7) -> ClaimRecord:
    record = store.read(repo, number)
    assert record is not None
    return record


def test_claim_round_trip(tmp_path):
    s = ClaimStore(tmp_path)
    s.write("acme/widgets", ClaimRecord(7, "queue", "agent/issue-7-x", "/w"))
    assert _read(s, "acme/widgets").source == "queue"
    s.remove("acme/widgets", 7)
    assert s.read("acme/widgets", 7) is None


def test_claim_is_stored_as_json_under_the_repo_slug(tmp_path):
    store = ClaimStore(tmp_path)
    path = store.write(
        "acme/widgets", ClaimRecord(7, "queue", "agent/issue-7-fix", "/w/issue-7")
    )

    assert path == tmp_path / "acme__widgets" / "7.json"
    assert json.loads(path.read_text()) == {
        "issue": 7,
        "source": "queue",
        "branch": "agent/issue-7-fix",
        "worktree": "/w/issue-7",
        "pr_url": "",
    }


def test_claim_record_round_trips_the_pr_url(tmp_path):
    store = ClaimStore(tmp_path)
    store.write(
        "acme/widgets",
        ClaimRecord(7, "explicit", "fix/callback", "/w/issue-7", "https://x/pull/1"),
    )

    record = store.read("acme/widgets", 7)

    assert record is not None
    assert record.pr_url == "https://x/pull/1"


def test_claim_round_trips_every_field(tmp_path):
    store = ClaimStore(tmp_path)
    record = ClaimRecord(12, "explicit", "agent/issue-12-add-cache", "/w/issue-12")
    store.write("acme/widgets", record)
    assert store.read("acme/widgets", 12) == record


def test_claim_read_missing_returns_none(tmp_path):
    assert ClaimStore(tmp_path).read("acme/widgets", 99) is None


def test_claim_repositories_are_isolated(tmp_path):
    store = ClaimStore(tmp_path)
    store.write("acme/widgets", ClaimRecord(7, "queue", "b", "/w"))
    store.write("acme/gadgets", ClaimRecord(7, "explicit", "c", "/x"))

    assert _read(store, "acme/widgets").branch == "b"
    assert _read(store, "acme/gadgets").branch == "c"


def test_claim_overwrite_replaces_the_record(tmp_path):
    store = ClaimStore(tmp_path)
    store.write("acme/widgets", ClaimRecord(7, "queue", "agent/issue-7-a", "/a"))
    store.write("acme/widgets", ClaimRecord(7, "explicit", "agent/issue-7-b", "/b"))

    record = _read(store, "acme/widgets")
    assert record.source == "explicit"
    assert record.branch == "agent/issue-7-b"
    assert record.worktree == "/b"


def test_claim_remove_is_idempotent(tmp_path):
    store = ClaimStore(tmp_path)
    store.remove("acme/widgets", 7)
    store.write("acme/widgets", ClaimRecord(7, "queue", "b", "/w"))
    store.remove("acme/widgets", 7)
    store.remove("acme/widgets", 7)
    assert store.read("acme/widgets", 7) is None


def test_claim_write_leaves_no_temporary_files(tmp_path):
    store = ClaimStore(tmp_path)
    store.write("acme/widgets", ClaimRecord(7, "queue", "b", "/w"))
    assert [path.name for path in (tmp_path / "acme__widgets").iterdir()] == ["7.json"]


def test_claim_read_rejects_malformed_json(tmp_path):
    path = tmp_path / "acme__widgets"
    path.mkdir()
    (path / "7.json").write_text("{not json")
    with pytest.raises(ClaimError, match="invalid claim sidecar"):
        ClaimStore(tmp_path).read("acme/widgets", 7)


def test_claim_read_rejects_incomplete_records(tmp_path):
    path = tmp_path / "acme__widgets"
    path.mkdir()
    (path / "7.json").write_text(json.dumps({"issue": 7}))
    with pytest.raises(ClaimError, match="invalid claim sidecar"):
        ClaimStore(tmp_path).read("acme/widgets", 7)


def test_claim_read_rejects_non_utf8_sidecars(tmp_path):
    path = tmp_path / "acme__widgets"
    path.mkdir()
    (path / "7.json").write_bytes(b"\xff\xfe{\x00}\x00")
    with pytest.raises(ClaimError, match="cannot read claim sidecar"):
        ClaimStore(tmp_path).read("acme/widgets", 7)


def test_claim_reads_a_sidecar_written_before_the_pr_url(tmp_path):
    path = tmp_path / "acme__widgets"
    path.mkdir()
    (path / "7.json").write_text(
        json.dumps({"issue": 7, "source": "queue", "branch": "b", "worktree": "/w"})
    )

    record = ClaimStore(tmp_path).read("acme/widgets", 7)

    assert record is not None
    assert record.pr_url == ""


def test_claim_read_rejects_unknown_sources(tmp_path):
    path = tmp_path / "acme__widgets"
    path.mkdir()
    (path / "7.json").write_text(
        json.dumps({"issue": 7, "source": "someday", "branch": "b", "worktree": "/w"})
    )
    with pytest.raises(ClaimError, match="invalid claim sidecar"):
        ClaimStore(tmp_path).read("acme/widgets", 7)
