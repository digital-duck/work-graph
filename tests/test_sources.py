import subprocess
from pathlib import Path

import pytest

from workgraph import paths, sources


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A repository with one commit that can be cloned without a network."""
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("WORKGRAPH_HOME", str(tmp_path / "home"))
    repo = tmp_path / "demo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (repo / "README.md").write_text("# demo\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "one"], check=True)
    return repo


def test_names_come_from_the_last_path_segment():
    assert sources.project_name("https://github.com/me/graph.git") == "graph"
    assert sources.project_name("git@github.com:me/graph/") == "graph"
    assert sources.project_name("/tmp/a/b") == "b"
    assert sources.is_url("git@github.com:me/graph.git") and not sources.is_url("./relative/folder")


def test_fetch_clones_once_then_updates_the_clone(remote, capsys):
    url = f"file://{remote}"
    dest = sources.fetch(url)
    assert dest == paths.src_dir() / "demo" and (dest / "README.md").exists()
    (remote / "new.txt").write_text("more")
    subprocess.run(["git", "-C", str(remote), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(remote), "commit", "-q", "-m", "two"], check=True)
    assert sources.fetch(url) == dest and (dest / "new.txt").exists()                  # the second call pulls
    assert capsys.readouterr().out == ""


def test_a_clone_that_cannot_be_updated_is_still_used_with_a_warning(remote, capsys):
    dest = sources.fetch(f"file://{remote}")
    subprocess.run(["git", "-C", str(dest), "remote", "set-url", "origin", str(remote.parent / "gone")], check=True)
    assert sources.fetch(f"file://{remote}") == dest                                   # same folder, old content
    out = capsys.readouterr().out
    assert "warning: could not update" in out and str(dest) in out and (dest / "README.md").exists()


def test_a_url_that_cannot_be_cloned_names_the_url(remote):
    url = f"file://{remote.parent / 'missing'}"
    with pytest.raises(RuntimeError, match="git clone .*missing failed"):
        sources.fetch(url)


def test_a_workspace_from_sources_has_one_project_each(tmp_path, monkeypatch):
    local, clone = tmp_path / "local", tmp_path / "clone"
    local.mkdir()
    clone.mkdir()
    asked = []
    monkeypatch.setattr(sources, "fetch", lambda url: asked.append(url) or clone)       # fetch itself is tested above
    ws = sources.workspace_from_sources([str(local), "https://example.org/me/demo.git"])
    assert asked == ["https://example.org/me/demo.git"]
    assert [(p.name, p.path) for p in ws.projects] == [("local", local), ("demo", clone)]


def test_two_sources_with_one_name_are_refused(tmp_path):
    a, b = tmp_path / "x" / "app", tmp_path / "y" / "app"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    with pytest.raises(ValueError, match="both called 'app'"):
        sources.workspace_from_sources([str(a), str(b)])


def test_a_source_that_is_not_a_folder_is_refused(tmp_path):
    f = tmp_path / "file.txt"
    f.write_text("x")
    with pytest.raises(FileNotFoundError, match="not a directory"):
        sources.workspace_from_sources([str(f)])
