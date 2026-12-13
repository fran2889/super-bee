# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

from super_bee.targets import IssueSpec, RepoSpec, parse_target


def test_parse_issue_url():
    t = parse_target("https://github.com/acme/widgets/issues/42")
    assert isinstance(t, IssueSpec)
    assert t.repo.slug == "acme/widgets"
    assert t.number == 42


def test_parse_repo_forms():
    assert parse_target("acme/widgets") == parse_target(
        "https://github.com/acme/widgets"
    )
    t = parse_target("git@github.com:acme/widgets.git")
    assert isinstance(t, RepoSpec)
    assert t.slug == "acme/widgets"


def test_repo_spec_normalizes_clone_url_and_name():
    t = parse_target("git@github.com:acme/widgets.git")
    assert isinstance(t, RepoSpec)
    assert t.owner == "acme"
    assert t.name == "widgets"
    assert t.clone_url == "https://github.com/acme/widgets.git"


def test_issue_spec_normalizes_repo_url():
    t = parse_target("https://github.com/acme/widgets/issues/7")
    assert isinstance(t, IssueSpec)
    assert t.url == "https://github.com/acme/widgets/issues/7"
    assert t.repo.clone_url == "https://github.com/acme/widgets.git"


def test_reject_bad_targets():
    for raw in (
        "http://github.com/acme/widgets",
        "https://gitlab.com/a/b/issues/1",
        "https://github.com/acme/widgets/pull/1",
        "acme/widgets/extra",
    ):
        try:
            parse_target(raw)
        except ValueError:
            continue
        raise AssertionError(raw)


def test_reject_path_and_option_components():
    for raw in (
        "owner/..",
        "../repo",
        "./repo",
        "-owner/repo",
        "owner/-repo",
        "https://github.com/owner/.git",
        "git@github.com:../repo.git",
    ):
        try:
            parse_target(raw)
        except ValueError:
            continue
        raise AssertionError(raw)
