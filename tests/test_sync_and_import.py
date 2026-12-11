import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

from workgraph import claude_import as ci
from workgraph import paths, syncing
from workgraph.cli import main
from workgraph.convert import json_to_yaml
from workgraph.area import Workspace
from workgraph.store import Store
from workgraph.tracking import init_home, track_project

EX = Path(__file__).parent.parent / "examples"


def _make_home(home: Path, monkeypatch, with_org=True):
    """A populated home: domain files, a tracked project, a YAML comment, a session."""
    monkeypatch.setenv("WORKGRAPH_HOME", str(home))
    init_home()
    for f in (EX / "graphs").glob("*"):
        if f.suffix in (".json", ".yaml") and (with_org or not f.name.startswith("org")):
            shutil.copy2(f, paths.graphs_dir() / f.name)
    track_project(EX / "acme-shop")
    with Store(paths.store_path()) as st:
        y = paths.graphs_dir() / "product.yaml"
        json_to_yaml(paths.graphs_dir() / "product.json", y, st)
        y.write_text(y.read_text().replace("  - id: product:acme/retail/shop\n", "  # flagship\n  - id: product:acme/retail/shop\n", 1))
        from workgraph.convert import yaml_to_json
        yaml_to_json(y, paths.graphs_dir() / "product.json", st)
        st.session_import("s1", "acme-shop", "/x", "main", 1.0, 2.0, ["src/cart.py"], "a title")
        st.remember_ids("org", [{"uid": "aaaaaaaa", "id": "org:acme"}])


def test_guard_blocks_databases_and_secrets(tmp_path):
    (tmp_path / "a.sqlite3").write_bytes(b"SQLite format 3\x00" + b"0" * 100)
    (tmp_path / "b.txt").write_text("key = sk-ant-api03-" + "x" * 40)
    (tmp_path / "ok.json").write_text("{}")
    problems = syncing.guard_tree(tmp_path)
    assert any("database" in p or "SQLite" in p for p in problems) and any("Anthropic" in p for p in problems)
    assert not any("ok.json" in p for p in problems)


def test_database_lives_outside_synced_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    assert paths.store_path() == tmp_path / "h" / "workgraph.sqlite3"
    assert paths.sync_dir() not in paths.store_path().parents and paths.graphs_dir() not in paths.store_path().parents
    assert syncing.GITIGNORE.startswith("# Allowlist") and "\n*\n" in syncing.GITIGNORE
    old = paths.graphs_dir() / "store.sqlite"                       # a database from before the rename moves over
    old.parent.mkdir(parents=True)
    with Store(old):
        pass
    with Store(paths.store_path()):
        pass
    assert paths.store_path().exists() and not old.exists()


def test_archive_round_trip_between_machines_excludes_org_by_default(tmp_path, monkeypatch):
    _make_home(tmp_path / "a", monkeypatch)
    arc = tmp_path / "wg.tar.gz"
    with Store(paths.store_path()) as st:
        syncing.export_archive(arc, syncing.parse_parts(None), st)
    with tarfile.open(arc) as t:
        names = t.getnames()
    assert any(n.endswith("graphs/product.json") for n in names) and not any("org." in n or "sqlite" in n for n in names)
    assert not any("sessions" in n for n in names)                  # opt-in
    # machine B
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "b"))
    with Store(paths.store_path()) as st:
        rep = syncing.import_archive(arc, st)
        assert "product.json" in rep["added"] and rep["comments added"] >= 1
    assert (paths.graphs_dir() / "product.yaml").read_text().count("# flagship") == 1
    ws = yaml.safe_load(paths.default_workspace().read_text())
    assert ws["projects"][0]["name"] == "acme-shop" and "path" not in ws["projects"][0]    # no machine path travels
    assert Workspace.load(paths.default_workspace()).unresolved == ["acme-shop"]
    track_project(EX / "acme-shop")                                  # bind the project to a local folder
    assert Workspace.load(paths.default_workspace()).unresolved == []


def test_opt_in_parts(tmp_path, monkeypatch):
    _make_home(tmp_path / "a", monkeypatch)
    arc = tmp_path / "wg.tar.gz"
    with Store(paths.store_path()) as st:
        syncing.export_archive(arc, syncing.parse_parts("org,sessions"), st)
    with tarfile.open(arc) as t:
        names = t.getnames()
    assert any(n.endswith("org.json") for n in names) and any(n.endswith("sessions.jsonl") for n in names)
    with pytest.raises(syncing.SyncError):
        syncing.parse_parts("everything")


def test_import_never_overwrites_local_work(tmp_path, monkeypatch):
    _make_home(tmp_path / "a", monkeypatch)
    tree = tmp_path / "tree"
    with Store(paths.store_path()) as st:
        syncing.export_tree(tree, syncing.parse_parts(None), st)
        # unchanged locally, changed remotely -> take theirs
        doc = json.loads((tree / "graphs" / "process.json").read_text())
        doc["nodes"][0]["label"] = "Renamed remotely"
        (tree / "graphs" / "process.json").write_text(json.dumps(doc, indent=2))
        rep = syncing.import_tree(tree, st)
        assert "process.json" in rep["updated"]
        assert "Renamed remotely" in (paths.graphs_dir() / "process.json").read_text()
        # changed on both sides -> keep local, park the incoming copy
        local = json.loads((paths.graphs_dir() / "process.json").read_text())
        local["nodes"][0]["label"] = "Edited locally"
        (paths.graphs_dir() / "process.json").write_text(json.dumps(local, indent=2))
        doc["nodes"][0]["label"] = "Edited remotely again"
        (tree / "graphs" / "process.json").write_text(json.dumps(doc, indent=2))
        rep = syncing.import_tree(tree, st)
    assert rep["conflicts"] and "Edited locally" in (paths.graphs_dir() / "process.json").read_text()
    assert "Edited remotely again" in (paths.graphs_dir() / "process.incoming.json").read_text()


def test_unsafe_archive_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    bad = tmp_path / "bad.tar.gz"
    with tarfile.open(bad, "w:gz") as t:
        data = b"x"
        info = tarfile.TarInfo("../escape.txt")
        info.size = 1
        t.addfile(info, io.BytesIO(data))
    with Store(paths.store_path()) as st, pytest.raises(syncing.SyncError):
        syncing.import_archive(bad, st)
    assert not (tmp_path / "escape.txt").exists()


def _git_env(monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}.items():
        monkeypatch.setenv(k, v)


def test_git_sync_between_two_machines(tmp_path, monkeypatch):
    _git_env(monkeypatch)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    _make_home(tmp_path / "a", monkeypatch)
    with pytest.raises(syncing.SyncError):                            # cannot prove it is private
        syncing.sync_init(str(remote), syncing.parse_parts(None), False)
    syncing.sync_init(str(remote), syncing.parse_parts(None), True)
    with Store(paths.store_path()) as st:
        assert syncing.sync_push(st)["pushed"] is True
        assert syncing.sync_push(st)["pushed"] is False               # nothing changed
    tracked = subprocess.run(["git", "ls-files"], cwd=paths.sync_dir(), capture_output=True, text=True).stdout
    assert "graphs/product.json" in tracked and "sqlite" not in tracked and "org." not in tracked
    # machine B
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "b"))
    syncing.sync_init(str(remote), syncing.parse_parts(None), True)
    with Store(paths.store_path()) as st:
        rep = syncing.sync_pull(st)
    assert "product.json" in rep["added"] and rep["unresolved"] == ["acme-shop"]
    # an edit on A reaches B
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "a"))
    doc = json.loads((paths.graphs_dir() / "process.json").read_text())
    doc["nodes"][0]["label"] = "From A"
    (paths.graphs_dir() / "process.json").write_text(json.dumps(doc, indent=2))
    with Store(paths.store_path()) as st:
        assert syncing.sync_push(st)["pushed"]
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "b"))
    with Store(paths.store_path()) as st:
        rep = syncing.sync_pull(st)
    assert "process.json" in rep["updated"] and "From A" in (paths.graphs_dir() / "process.json").read_text()


def test_push_is_refused_when_a_secret_is_present(tmp_path, monkeypatch):
    _git_env(monkeypatch)
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    _make_home(tmp_path / "a", monkeypatch)
    syncing.sync_init(str(remote), syncing.parse_parts(None), True)
    p = paths.graphs_dir() / "product.json"
    doc = json.loads(p.read_text())
    doc["nodes"][0]["label"] = "token ghp_" + "a" * 36
    p.write_text(json.dumps(doc))
    with Store(paths.store_path()) as st, pytest.raises(syncing.SyncError, match="GitHub token"):
        syncing.sync_push(st)


# --- Claude Code import

def _claude_home(tmp_path, monkeypatch, project: Path):
    cd = tmp_path / "claude"
    monkeypatch.setenv("WORKGRAPH_CLAUDE_DIR", str(cd))
    d = cd / "projects" / ci.slug(project)
    (d / "memory").mkdir(parents=True)
    (d / "memory" / "MEMORY.md").write_text("- [x](x.md)\n")
    (d / "memory" / "prefs.md").write_text("---\nname: prefs\ndescription: user likes short answers\nmetadata:\n  type: feedback\n---\nBody text.\n")
    recs = [
        {"type": "user", "sessionId": "sess1", "timestamp": "2026-10-01T10:00:00.000Z", "cwd": str(project), "gitBranch": "main",
         "message": {"role": "user", "content": "SECRET PROMPT TEXT"}},
        {"type": "assistant", "sessionId": "sess1", "timestamp": "2026-10-01T10:05:00.000Z", "cwd": str(project), "gitBranch": "dev",
         "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": str(project / "src" / "cart.py")}}]}},
        {"type": "ai-title", "sessionId": "sess1", "aiTitle": "Fix the cart"},
    ]
    (d / "sess1.jsonl").write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    return cd


def test_memory_files_become_untagged_nodes(tmp_path, monkeypatch):
    proj = tmp_path / "proj"
    shutil.copytree(EX / "acme-shop", proj)
    _claude_home(tmp_path, monkeypatch, proj)
    from workgraph.pipeline import build_workspace
    track_project(proj)
    M, _, _ = build_workspace(Workspace.load(paths.default_workspace()))
    mem = [d for _, d in M.nodes(data=True) if d.get("kind") == "memory"]
    assert len(mem) == 1 and mem[0]["label"] == "memory: prefs" and mem[0]["memory_type"] == "feedback"
    assert mem[0]["stages"] == [] and "short answers" in mem[0]["summary"]


def test_import_claude_plan_and_session_metadata_only(tmp_path, monkeypatch, capsys):
    proj = tmp_path / "proj"
    shutil.copytree(EX / "acme-shop", proj)
    _claude_home(tmp_path, monkeypatch, proj)
    monkeypatch.setattr(ci, "TEMP_PREFIXES", ())                     # pytest's tmp_path lives under /tmp
    (Path(os.environ["WORKGRAPH_CLAUDE_DIR"]) / "projects" / "-no-such-folder-here").mkdir()
    main(["import-claude"])
    out = capsys.readouterr().out
    assert "dry run" in out and "folder no longer exists" in out and "track" in out
    assert not paths.default_workspace().exists() or "proj" not in paths.default_workspace().read_text()
    main(["import-claude", "--apply", "--with-titles"])
    assert "proj" in paths.default_workspace().read_text()
    with Store(paths.store_path()) as st:
        s = st.recent_sessions("proj")[0]
        rows = st.db.execute("SELECT * FROM sessions").fetchall()
    assert s["title"] == "Fix the cart" and s["branch"] == "dev" and s["changed"] == ["src/cart.py"]
    assert "SECRET PROMPT TEXT" not in json.dumps(rows)              # message text is never stored
    main(["import-claude", "--apply"])                               # idempotent
    with Store(paths.store_path()) as st:
        assert st.db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1


def test_slug_decoding_finds_folders_with_dots_and_dashes(tmp_path):
    d = tmp_path / "digital-duck" / "SPL.py"
    d.mkdir(parents=True)
    assert ci.decode_slug(ci.slug(d)) == d


def test_a_sync_tree_from_the_older_workgraph_is_refused_whole_with_what_to_do(tmp_path):
    """0.3.0 renamed `domain` -> `area` and `layer` -> `domain`; a tree written before it (format 1) would be misread, so nothing of it is applied."""
    import json
    import pytest
    from workgraph.store import Store
    from workgraph.syncing import SyncError, import_tree
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "manifest.json").write_text(json.dumps({"format": 1, "parts": [], "counts": {}}), encoding="utf-8")
    with Store(tmp_path / "db.sqlite3") as store, pytest.raises(SyncError) as e:
        import_tree(tree, store)
    assert "older workgraph" in str(e.value) and "workgraph utils migrate" in str(e.value) and "Nothing was applied" in str(e.value)
    (tree / "manifest.json").write_text(json.dumps({"format": 3, "parts": [], "counts": {}}), encoding="utf-8")
    with Store(tmp_path / "db.sqlite3") as store, pytest.raises(SyncError) as e:
        import_tree(tree, store)
    assert "newer workgraph" in str(e.value)


def test_an_export_with_nothing_new_keeps_the_manifest_time(tmp_path, monkeypatch):
    """Otherwise every `sync push` would be a commit, whenever the clock's second had changed since the last one."""
    from workgraph import syncing
    from workgraph.store import Store
    ticks = iter(["2026-01-01T00:00:01+0000", "2026-01-01T00:00:09+0000", "2026-01-01T00:00:20+0000"])
    monkeypatch.setattr(syncing.time, "strftime", lambda fmt: next(ticks))
    with Store(tmp_path / "db.sqlite3") as store:
        dest = tmp_path / "tree"
        syncing.export_tree(dest, {"workspace"}, store)
        first = (dest / "manifest.json").read_text(encoding="utf-8")
        syncing.export_tree(dest, {"workspace"}, store)
        assert (dest / "manifest.json").read_text(encoding="utf-8") == first


# --- archives: what _safe_extract refuses

def _tar(path: Path, *entries):
    """entries: (name, bytes) for a file, (name, None, linkname) for a symlink."""
    with tarfile.open(path, "w:gz") as t:
        for e in entries:
            info = tarfile.TarInfo(e[0])
            if len(e) == 3:
                info.type, info.linkname = tarfile.SYMTYPE, e[2]
                t.addfile(info)
            else:
                info.size = len(e[1])
                t.addfile(info, io.BytesIO(e[1]))
    return path


@pytest.mark.parametrize("entry", [("/abs.txt", b"x"), ("workgraph-sync/link", None, "/etc/passwd")], ids=["absolute path", "symlink"])
def test_hostile_archive_entries_are_refused(tmp_path, entry):
    bad = _tar(tmp_path / "bad.tar.gz", entry)
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(syncing.SyncError, match="unsafe entry"):
        syncing._safe_extract(bad, dest)
    assert list(dest.iterdir()) == []


def test_archive_over_the_size_limit_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(syncing, "MAX_ARCHIVE", 10)
    big = _tar(tmp_path / "big.tar.gz", ("workgraph-sync/manifest.json", b"x" * 50))
    with pytest.raises(syncing.SyncError, match="too large"):
        syncing._safe_extract(big, tmp_path / "o")


def test_an_archive_that_is_not_a_dump_is_refused(tmp_path):
    other = _tar(tmp_path / "o.tar.gz", ("stuff/readme.txt", b"hi"))
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(syncing.SyncError, match="not a workgraph dump"):
        syncing._safe_extract(other, dest)


def test_a_plain_archive_extracts_under_its_one_folder(tmp_path):
    ok = _tar(tmp_path / "ok.tar.gz", ("workgraph-sync/manifest.json", b"{}"))
    dest = tmp_path / "out"
    dest.mkdir()
    top = syncing._safe_extract(ok, dest)
    assert top == dest / "workgraph-sync" and (top / "manifest.json").read_text() == "{}"


def test_import_archive_refuses_a_dump_that_carries_a_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    bad = _tar(tmp_path / "s.tar.gz", ("workgraph-sync/manifest.json", b'{"format": 2}'),
               ("workgraph-sync/graphs/a.json", b"ghp_" + b"a" * 36))
    with Store(paths.store_path()) as st, pytest.raises(syncing.SyncError, match="refusing to import"):
        syncing.import_archive(bad, st)


# --- guard_tree: each kind of refusal, and a clean tree

def test_guard_names_each_kind_of_problem(tmp_path, monkeypatch):
    monkeypatch.setattr(syncing, "MAX_FILE", 100)
    (tmp_path / "x.db").write_bytes(b"anything")
    (tmp_path / "renamed.json").write_bytes(b"SQLite format 3\x00" + b"0" * 20)
    (tmp_path / "big.txt").write_text("a" * 500)
    (tmp_path / "ok.json").write_text("{}")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("ghp_" + "a" * 36)         # git's own folder is not part of the tree
    got = dict(p.split(": ", 1) for p in syncing.guard_tree(tmp_path))
    assert got == {"x.db": "database file", "renamed.json": "SQLite database", "big.txt": "larger than 0 MB"}


def test_guard_passes_a_clean_tree(tmp_path):
    (tmp_path / "a.json").write_text('{"nodes": []}')
    assert syncing.guard_tree(tmp_path) == []


# --- check_private

class _Run:
    def __init__(self, rc, out=""):
        self.returncode, self.stdout = rc, out


def _fake_gh(monkeypatch, rc, out):
    monkeypatch.setattr(syncing.shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(syncing.subprocess, "run", lambda *a, **k: _Run(rc, out))


def test_check_private_trusts_gh_for_a_private_repository(monkeypatch):
    _fake_gh(monkeypatch, 0, "true\n")
    assert syncing.check_private("git@github.com:me/graph.git", False) == "private (checked with gh)"


def test_check_private_refuses_a_public_repository_even_when_confirmed(monkeypatch):
    _fake_gh(monkeypatch, 0, "false\n")
    with pytest.raises(syncing.SyncError, match="PUBLIC"):
        syncing.check_private("https://github.com/me/graph", True)


def test_check_private_needs_confirmation_when_it_cannot_tell(monkeypatch):
    _fake_gh(monkeypatch, 1, "")                                      # gh failed (not logged in, no access)
    with pytest.raises(syncing.SyncError, match="--confirm-private"):
        syncing.check_private("https://github.com/me/graph", False)
    assert syncing.check_private("https://github.com/me/graph", True) == "private (confirmed by you)"
    monkeypatch.setattr(syncing.shutil, "which", lambda name: None)    # no gh at all, and not GitHub
    assert syncing.check_private("git@example.org:me/graph.git", True) == "private (confirmed by you)"


# --- sync_init, sync_pull, sync_status: the edges

def _bare(tmp_path, monkeypatch, name="remote.git"):
    _git_env(monkeypatch)
    remote = tmp_path / name
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    return remote


def test_sync_init_refuses_to_reuse_a_folder(tmp_path, monkeypatch):
    remote = _bare(tmp_path, monkeypatch)
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    parts = syncing.parse_parts(None)
    paths.sync_dir().mkdir(parents=True)
    (paths.sync_dir() / "stray.txt").write_text("x")
    with pytest.raises(syncing.SyncError, match="not empty"):
        syncing.sync_init(str(remote), parts, True)
    (paths.sync_dir() / "stray.txt").unlink()
    syncing.sync_init(str(remote), parts, True)
    with pytest.raises(syncing.SyncError, match="already a sync repository"):
        syncing.sync_init(str(remote), parts, True)


def test_sync_init_reports_a_clone_that_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    with pytest.raises(syncing.SyncError, match="cannot clone"):
        syncing.sync_init(str(tmp_path / "no-such-repo"), syncing.parse_parts(None), True)


def test_sync_commands_need_a_setup_first(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    with Store(paths.store_path()) as st:
        for call in (lambda: syncing.sync_push(st), lambda: syncing.sync_pull(st), syncing.sync_status):
            with pytest.raises(syncing.SyncError, match="workgraph sync init"):
                call()


def test_status_counts_what_is_ahead_and_behind(tmp_path, monkeypatch):
    remote = _bare(tmp_path, monkeypatch)
    _make_home(tmp_path / "a", monkeypatch)
    syncing.sync_init(str(remote), syncing.parse_parts(None), True)
    with Store(paths.store_path()) as st:
        syncing.sync_push(st)
    st_ = syncing.sync_status()
    assert (st_["ahead"], st_["behind"], st_["uncommitted"]) == (0, 0, [])
    (paths.sync_dir() / "stray.txt").write_text("x")                  # not on the allowlist: never reported, never pushed
    assert syncing.sync_status()["uncommitted"] == []
    (paths.sync_dir() / "manifest.json").write_text("{}")
    assert syncing.sync_status()["uncommitted"] == [" M manifest.json"]
    subprocess.run(["git", "remote", "set-url", "origin", str(tmp_path / "gone")], cwd=paths.sync_dir(), check=True)
    gone = syncing.sync_status()                                       # the remote cannot be reached: unknown, not an error
    assert gone["ahead"] is None and gone["behind"] is None


def test_pull_clones_a_project_that_has_a_repo_and_no_folder(tmp_path, monkeypatch):
    sync_remote = _bare(tmp_path, monkeypatch)
    proj = tmp_path / "proj.git"                                       # a project's own repository
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path / "work")], check=True)
    (tmp_path / "work" / "README.md").write_text("# demo\n")
    subprocess.run(["git", "-C", str(tmp_path / "work"), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(tmp_path / "work"), "commit", "-q", "-m", "x"], check=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(tmp_path / "work"), str(proj)], check=True)
    # machine A publishes a workspace naming that repository
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "a"))
    init_home()
    paths.default_workspace().write_text(yaml.safe_dump({"area": "develop", "projects": [{"name": "proj", "repo": str(proj)}]}))
    syncing.sync_init(str(sync_remote), syncing.parse_parts(None), True)
    with Store(paths.store_path()) as st:
        syncing.sync_push(st)
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "b"))
    syncing.sync_init(str(sync_remote), syncing.parse_parts(None), True)
    with Store(paths.store_path()) as st:
        plain = syncing.sync_pull(st)
        assert plain["unresolved"] == ["proj"] and "cloned" not in plain
        rep = syncing.sync_pull(st, clone_missing=True)
    assert rep["cloned"] == ["proj"] and (paths.src_dir() / "proj" / "README.md").exists()


def test_pull_with_clone_missing_does_not_hide_a_clone_that_fails(tmp_path, monkeypatch):
    sync_remote = _bare(tmp_path, monkeypatch)
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "a"))
    init_home()
    paths.default_workspace().write_text(yaml.safe_dump({"area": "develop", "projects": [{"name": "ghost", "repo": str(tmp_path / "nope.git")}]}))
    syncing.sync_init(str(sync_remote), syncing.parse_parts(None), True)
    with Store(paths.store_path()) as st:
        syncing.sync_push(st)
        with pytest.raises(RuntimeError, match="nope.git"):
            syncing.sync_pull(st, clone_missing=True)


# --- the tree: the branches an ordinary round trip does not reach

def test_import_refuses_what_is_not_a_sync_tree(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    with Store(paths.store_path()) as st:
        with pytest.raises(syncing.SyncError, match="no manifest.json"):
            syncing.import_tree(tmp_path, st)
        (tmp_path / "manifest.json").write_text(json.dumps({"format": syncing.FORMAT + 1}))
        with pytest.raises(syncing.SyncError, match="newer workgraph"):
            syncing.import_tree(tmp_path, st)


def test_export_writes_remotes_domains_and_the_llm_cache(tmp_path, monkeypatch):
    _git_env(monkeypatch)
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    init_home()
    repo = tmp_path / "code"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://user:pw@example.org/me/code.git"], check=True)
    paths.default_workspace().write_text(yaml.safe_dump({"domain": "sdlc", "projects": [
        {"name": "code", "path": str(repo), "domain": "sdlc"}, {"name": "named", "repo": "https://example.org/n.git", "path": "x"}]}))
    (paths.graphs_dir() / "mine.yaml").write_text("domain: product\nnodes: []\n")               # a YAML file with no JSON beside it
    (paths.graphs_dir() / "org.yaml").write_text("layer: org\nnodes: []\n")                      # the 0.2.x key, left out unless asked
    (paths.graphs_dir() / "broken.json").write_text("{not json")                                  # unreadable: kept, since its domain is unknown
    paths.cache_dir().mkdir(parents=True, exist_ok=True)
    (paths.cache_dir() / "llm_items-abc.json").write_text("{}")
    dest = tmp_path / "tree"
    with Store(paths.store_path()) as st:
        counts = syncing.export_tree(dest, syncing.parse_parts("llm-cache"), st)
    ws = yaml.safe_load((dest / "workspace.yaml").read_text())
    assert ws["area"] == "sdlc" and [p["name"] for p in ws["projects"]] == ["code", "named"]
    assert ws["projects"][0]["repo"] == "https://example.org/me/code.git"                         # credentials never travel
    assert ws["projects"][0]["area"] == "sdlc" and all("path" not in p for p in ws["projects"])
    assert sorted(f.name for f in (dest / "graphs").iterdir()) == ["broken.json", "mine.yaml"]
    assert (dest / "cache" / "llm" / "llm_items-abc.json").exists() and counts["llm cache files"] == 1


def test_import_merges_workspaces_and_the_llm_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    init_home()
    paths.default_workspace().write_text("area: develop\nprojects:\n- {name: have, path: ./have}\n")
    tree = tmp_path / "tree"
    (tree / "cache" / "llm").mkdir(parents=True)
    (tree / "cache" / "llm" / "llm_items-1.json").write_text("{}")
    (tree / "manifest.json").write_text(json.dumps({"format": syncing.FORMAT}))
    (tree / "workspace.yaml").write_text(yaml.safe_dump({"projects": [{"name": "have", "repo": "https://x/have.git"}, {"name": "new", "repo": "https://x/new.git"}]}))
    with Store(paths.store_path()) as st:
        rep = syncing.import_tree(tree, st)
        again = syncing.import_tree(tree, st)
    assert rep["projects added"] == ["new"] and rep["llm cache files added"] == 1
    assert again["projects added"] == [] and again["llm cache files added"] == 0                  # nothing is added twice
    live = yaml.safe_load(paths.default_workspace().read_text())["projects"]
    assert live[0] == {"name": "have", "path": "./have", "repo": "https://x/have.git"}              # a missing repo is filled in, the path kept


def test_merge_workspace_copes_with_an_empty_projects_key(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    init_home()
    paths.default_workspace().write_text("area: develop\nprojects:\n")
    assert syncing._merge_workspace({"projects": [{"name": "a", "repo": "r"}]}) == ["a"]


def test_import_keeps_ours_when_only_the_other_side_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    init_home()
    live = paths.graphs_dir() / "g.json"
    live.write_text('{"v": "ours"}')
    tree = tmp_path / "tree"
    (tree / "graphs").mkdir(parents=True)
    (tree / "graphs" / "g.json").write_text('{"v": "base"}')
    (tree / "manifest.json").write_text(json.dumps({"format": syncing.FORMAT}))
    with Store(paths.store_path()) as st:
        st.set_synced("graphs/g.json", syncing._sha(tree / "graphs" / "g.json"))                 # the last sync saw "base"
        rep = syncing.import_tree(tree, st)
    assert rep["conflicts"] == [] and rep["updated"] == [] and live.read_text() == '{"v": "ours"}'


def test_a_failing_git_command_is_reported_with_its_arguments(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    with pytest.raises(syncing.SyncError, match="git rev-parse --verify nope failed"):
        syncing._git(["rev-parse", "--verify", "nope"], tmp_path)
    assert syncing._git(["rev-parse", "--verify", "nope"], tmp_path, check=False).returncode != 0


# --- Claude Code import: odd and unreadable input (src/workgraph/claude_import.py)

def _slug_dir(tmp_path, monkeypatch, project: Path):
    cd = tmp_path / "claude"
    monkeypatch.setenv("WORKGRAPH_CLAUDE_DIR", str(cd))
    d = cd / "projects" / ci.slug(project)
    d.mkdir(parents=True)
    return d


def _line(**kw):
    return json.dumps(kw)


def test_memory_with_broken_front_matter_still_becomes_a_node(tmp_path, monkeypatch):
    from workgraph.area import Project, Area
    project = tmp_path / "p"
    project.mkdir()
    d = _slug_dir(tmp_path, monkeypatch, project)
    (d / "memory").mkdir()
    (d / "memory" / "bad.md").write_text("---\nname: [unclosed\n---\nbody\n")                  # YAML that does not parse
    (d / "memory" / "list.md").write_text("---\n- just\n- a list\n---\nbody\n")                 # parses, but is not a mapping
    (d / "memory" / "plain.md").write_text("no front matter at all\n")
    out = ci.p_claude_memory(Project("p", project, Area.load("develop")), [], None)
    assert sorted(n["label"] for n in out["nodes"]) == ["memory: bad", "memory: list", "memory: plain"]
    assert ci.parse_memory("---\nname: x\ntype: feedback\n---\n") == {"name": "x", "description": None, "type": "feedback"}


def test_a_project_without_memory_has_no_memory_nodes(tmp_path, monkeypatch):
    from workgraph.area import Project, Area
    monkeypatch.setenv("WORKGRAPH_CLAUDE_DIR", str(tmp_path / "none"))
    out = ci.p_claude_memory(Project("p", tmp_path, Area.load("develop")), [], None)
    assert out["nodes"] == []


def test_a_session_file_with_junk_lines_keeps_only_what_it_can_read(tmp_path):
    f = tmp_path / "s.jsonl"
    f.write_text("\n".join([
        "not json at all", "[1, 2, 3]",                                                               # a line that is not an object
        _line(type="user", timestamp="not a date", gitBranch="main"),                                   # a time that does not parse
        _line(type="assistant", timestamp="2026-10-01T10:00:00Z", message={"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": str(tmp_path / "in.py")}},
            {"type": "tool_use", "name": "Write", "input": {"file_path": "/elsewhere/out.py"}},          # outside the project: kept as given
            {"type": "tool_use", "name": "NotebookEdit", "input": {"notebook_path": str(tmp_path / "n.ipynb")}},
            {"type": "tool_use", "name": "Read", "input": {"file_path": str(tmp_path / "read.py")}},     # reading is not changing
            {"type": "text", "text": "SECRET"}, "loose string"]}),
        _line(type="assistant", timestamp="2026-10-01T11:00:00Z", message="a plain string"),
        _line(type="ai-title", aiTitle="T" * 300)]) + "\n")
    meta = ci.read_session(f, tmp_path, with_titles=True)
    assert meta["changed"] == ["in.py", "/elsewhere/out.py", "n.ipynb"] and meta["branch"] == "main"
    assert meta["ended"] - meta["started"] == 3600 and len(meta["title"]) == 120
    assert ci.read_session(f, tmp_path)["title"] == ""                                                   # titles only on request
    assert "SECRET" not in json.dumps(meta)


def test_a_session_with_no_usable_time_or_that_cannot_be_read_is_skipped(tmp_path):
    empty = tmp_path / "e.jsonl"
    empty.write_text(_line(type="user", message={"content": "hi"}) + "\n")
    assert ci.read_session(empty, tmp_path) is None
    assert ci.read_session(tmp_path / "missing.jsonl", tmp_path) is None
    assert ci._ts(None) is None and ci._ts("garbage") is None


def test_scan_finds_the_folder_from_the_session_or_from_the_slug(tmp_path, monkeypatch):
    real = tmp_path / "real-proj"
    real.mkdir()
    d = _slug_dir(tmp_path, monkeypatch, real)
    (d / "a.jsonl").write_text("not json\n" + _line(cwd=str(real)) + "\n")                       # the cwd line is found past a bad one
    other = d.parent / "-gone-nowhere-at-all"
    other.mkdir()
    (other / "b.jsonl").write_text(_line(cwd="/gone/nowhere/at/all") + "\n")
    unreadable = d.parent / ci.slug(tmp_path / "second")
    (tmp_path / "second").mkdir()
    unreadable.mkdir()
    (unreadable / "c.jsonl").mkdir()                                                             # a folder named like a session: cannot be read
    found = {f.slug: f for f in ci.scan()}
    assert found[d.name].path == real and found["-gone-nowhere-at-all"].path is None
    assert found[unreadable.name].path == (tmp_path / "second")                                  # no cwd in any file: decoded from the slug
    assert ci._first_cwd([tmp_path / "does-not-exist.jsonl"]) is None
    assert ci.scan(tmp_path / "no-such-folder") == []


def test_plan_names_why_a_folder_is_not_tracked(tmp_path, monkeypatch):
    monkeypatch.setattr(ci, "TEMP_PREFIXES", ("/tmp/x",))                                           # pytest's own folders live under /tmp
    outer, inner = tmp_path / "outer", tmp_path / "outer" / "inner"
    inner.mkdir(parents=True)
    found = [ci.Found("a", outer, 0), ci.Found("b", inner, 0), ci.Found("c", None, 0), ci.Found("d", Path.home(), 0),
             ci.Found("e", Path("/tmp/x"), 0)]
    ci.plan(found, tracked=set())
    assert [f.action for f in found] == ["track", "skip: inside another project (use --include-nested)", "skip: folder no longer exists",
                                         "skip: home or temporary folder", "skip: home or temporary folder"]
    ci.plan(found, tracked={outer.resolve()}, include_nested=True)
    assert [f.action for f in found][:2] == ["already tracked", "track"]
    (inner / ci.NESTED_OK_MARKER).write_text("")
    assert ci.plan(found, tracked=set())[1].action == "track"                                      # an opt-in marker inside the folder


def test_import_counts_tracked_folders_and_sessions_and_never_stores_text(tmp_path, monkeypatch):
    project = tmp_path / "p"
    project.mkdir()
    sess = tmp_path / "s.jsonl"
    sess.write_text(_line(type="user", timestamp="2026-10-01T10:00:00Z", message={"content": "PRIVATE WORDS"}) + "\n")
    found = [ci.Found("p", project, 0, [sess, tmp_path / "unreadable.jsonl"], "track"), ci.Found("q", None, 0, [sess], "skip: folder no longer exists")]
    tracked = []
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "h"))
    with Store(paths.store_path()) as st:
        rep = ci.import_claude(st, found, track=lambda p: tracked.append(p) or True)
        dump = json.dumps(st.dump_sessions())
    assert rep == {"tracked": 1, "sessions": 1} and tracked == [project] and "PRIVATE" not in dump


def test_a_memory_entry_that_cannot_be_read_is_left_out(tmp_path, monkeypatch):
    from workgraph.area import Project, Area
    project = tmp_path / "p"
    project.mkdir()
    d = _slug_dir(tmp_path, monkeypatch, project)
    (d / "memory" / "folder.md").mkdir(parents=True)                                              # reading it raises an OSError
    (d / "memory" / "ok.md").write_text("---\nname: ok\n---\n")
    out = ci.p_claude_memory(Project("p", project, Area.load("develop")), [], None)
    assert [n["label"] for n in out["nodes"]] == ["memory: ok"]


def test_the_session_cwd_is_only_looked_for_in_the_first_lines(tmp_path):
    f = tmp_path / "long.jsonl"
    f.write_text("\n".join(["{}"] * 450 + [_line(cwd="/too/late")]) + "\n")
    assert ci._first_cwd([f]) is None


def test_a_slug_cannot_be_decoded_when_a_folder_cannot_be_listed(monkeypatch):
    def denied(path):
        raise PermissionError(path)
    monkeypatch.setattr(ci.os, "scandir", denied)
    assert ci.decode_slug("-any-folder") is None
