"""The commands about this machine and Claude Code (src/workgraph/cli/home.py): init, track, hook, claude-setup, dump, load, sync, import-claude."""
import io
import json
import subprocess
import tarfile

import pytest

from workgraph import paths
from workgraph.cli import main


def test_init_creates_the_home_and_can_be_run_again(capsys):
    main(["init"])
    out = capsys.readouterr().out
    assert f"workgraph home: {paths.home()}" in out and "workspace.yaml" in out and "workgraph.sqlite3" in out
    assert paths.default_workspace().exists() and paths.store_path().exists()
    main(["init"])
    assert "workgraph home" in capsys.readouterr().out


def test_track_adds_a_folder_once(tmp_path, capsys):
    (tmp_path / "proj").mkdir()
    main(["track", str(tmp_path / "proj")])
    assert capsys.readouterr().out.startswith("tracking ")
    main(["track", str(tmp_path / "proj")])
    assert capsys.readouterr().out.startswith("already tracking ")


def test_hook_prints_nothing_for_an_unknown_session_and_never_fails(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    main(["hook", "session-end"])
    assert capsys.readouterr().out == ""


def test_claude_setup_shows_the_settings_and_writes_them_only_when_asked(tmp_path, capsys):
    settings = tmp_path / ".claude" / "settings.json"
    main(["utils", "claude-setup", "--settings", str(settings)])
    out = capsys.readouterr().out
    assert "Plain settings" in out and '"hooks"' in out and not settings.exists()
    main(["utils", "claude-setup", "--write", "--settings", str(settings)])
    out = capsys.readouterr().out
    assert "added hooks" in out and "installed /workgraph" in out
    assert "hooks" in json.loads(settings.read_text()) and (settings.parent / "commands" / "workgraph.md").exists()
    main(["utils", "claude-setup", "--write", "--settings", str(settings)])
    out = capsys.readouterr().out
    assert "hooks already present" in out and "/workgraph command already present" in out


def test_sync_explains_what_is_missing_before_it_is_set_up():
    with pytest.raises(SystemExit, match="sync init needs the URL of a private git repository"):
        main(["sync", "init"])
    with pytest.raises(SystemExit, match="sync is not set up"):
        main(["sync", "status"])


def test_dump_writes_an_archive_that_load_reads_back(tmp_path, capsys):
    (tmp_path / "proj").mkdir()
    main(["track", str(tmp_path / "proj")])
    archive = tmp_path / "wg.tar.gz"
    main(["dump", "-o", str(archive)])
    out = capsys.readouterr().out
    assert f"wrote {archive}" in out and "never the database" in out
    with tarfile.open(archive) as t:
        assert any(n.endswith("workspace.yaml") for n in t.getnames())
    main(["load", str(archive)])
    assert f"imported {archive}" in capsys.readouterr().out


def test_import_claude_stops_when_there_is_no_projects_folder(tmp_path):
    with pytest.raises(SystemExit, match="no Claude Code projects folder"):
        main(["import-claude", "--projects-dir", str(tmp_path / "none")])


def test_import_claude_without_apply_only_prints_the_plan(tmp_path, capsys):
    (tmp_path / "projects").mkdir()
    main(["import-claude", "--projects-dir", str(tmp_path / "projects")])
    out = capsys.readouterr().out
    assert "0 Claude Code project folders" in out and "dry run: nothing changed" in out


def test_sync_init_status_push_and_pull_through_the_command_line(tmp_path, monkeypatch, capsys):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}.items():
        monkeypatch.setenv(k, v)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    main(["init"])
    capsys.readouterr()
    main(["sync", "init", str(remote), "--confirm-private"])
    assert f"sync repository ready in {paths.sync_dir()}" in capsys.readouterr().out
    main(["sync", "push", "-m", "first"])
    assert capsys.readouterr().out.startswith("pushed")
    main(["sync", "push"])
    assert capsys.readouterr().out.startswith("nothing to push")
    main(["sync", "status"])
    out = capsys.readouterr().out
    assert f"remote: {remote}" in out and "uncommitted: 0" in out
    main(["sync", "pull"])
    assert capsys.readouterr().out.startswith("pulled")
