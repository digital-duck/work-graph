"""Reports and launchers of the `build` and `explore` command groups (src/workgraph/cli/build.py, explore.py), and viz."""
import sys
from pathlib import Path

import networkx as nx
import pytest

from workgraph import paths, viz
from workgraph.cli import main
import workgraph.cli.build as build_cmds
import workgraph.cli.explore as explore_cmds


@pytest.fixture
def two_projects(tmp_path):
    """Two projects that share one identical file and one file that differs."""
    a, b = tmp_path / "alpha", tmp_path / "beta"
    for p, version in ((a, "1"), (b, "2")):
        (p / "src").mkdir(parents=True)
        pad = "# padding so the file is big enough to compare\n" * 20
        (p / "src" / "util.py").write_text("def helper():\n    return 1\n" + pad)
        (p / "src" / "config.py").write_text(f"VERSION = {version}\n\ndef load():\n    return VERSION\n" + pad)
        (p / "README.md").write_text(f"# {p.name}\n")
    return a, b


def _build_two(a, b):
    return ["--src", str(a), "--src", str(b)]


def test_build_reports_what_the_projects_share(two_projects, capsys):
    main(["build", *_build_two(*two_projects)])
    out = capsys.readouterr().out
    assert "cross-project: 1 identical, 1 variant files (see `clones`)" in out
    assert f"wrote {paths.out_dir() / 'graph.json'}" in out and (paths.out_dir() / "graph.json").exists()


def test_clones_lists_identical_and_variant_files(two_projects, capsys):
    main(["utils", "clones", *_build_two(*two_projects)])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "1 identical and 1 variant files shared across projects"
    assert any(l.strip().startswith("=") and "util.py" in l and "alpha, beta" in l for l in lines)
    assert any(l.strip().startswith("~") and "config.py" in l for l in lines)


def test_clones_with_nothing_shared_says_so(tmp_path, capsys):
    (tmp_path / "solo").mkdir()
    (tmp_path / "solo" / "a.py").write_text("x = 1\n")
    main(["utils", "clones", "--src", str(tmp_path / "solo")])
    assert capsys.readouterr().out.splitlines()[0] == "0 identical and 0 variant files shared across projects"


def _fake_build(monkeypatch, graph):
    monkeypatch.setattr(build_cmds, "_build", lambda args, **k: (None, graph, [], []))


def test_open_groups_items_by_document(monkeypatch, capsys):
    M = nx.MultiDiGraph()
    def item(i, project, doc, kind, label, **extra):
        M.add_node(i, origin="llm", status="open", project=project, source_file=doc, kind=kind, stages=["build"], label=label, **extra)
    item("a", "shop", "docs/plan.md", "task", "wire the cart")
    item("b", "shop", "docs/plan.md", "risk", "stock drifts")
    item("c", "shop", "docs/other.md", "task", "write the ADR")
    M.add_node("d", origin="llm", status="done", project="shop", source_file="docs/plan.md", kind="task", stages=["build"], label="finished")
    _fake_build(monkeypatch, M)
    main(["open"])
    out = capsys.readouterr().out
    assert "shop:docs/other.md (1 open)" in out and "shop:docs/plan.md (2 open)" in out
    assert "- [task/build] wire the cart" in out and "- [risk/build] stock drifts" in out and "finished" not in out
    assert out.index("other.md") < out.index("plan.md")                         # grouped and ordered by document


def test_open_with_no_items_points_at_semantic(monkeypatch, capsys):
    _fake_build(monkeypatch, nx.MultiDiGraph())
    main(["open"])
    out = capsys.readouterr().out
    assert "no open items" in out and "--semantic" in out


# --- ui

def test_ui_without_streamlit_says_how_to_get_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "streamlit", None)                          # importing it now raises ImportError
    with pytest.raises(SystemExit, match="the UI needs streamlit"):
        main(["ui"])


@pytest.mark.parametrize("flags, headless, graph", [
    ([], False, ""),
    (["--no-browser", "--port", "9000", "--graph", "some/graph.json"], True, str(Path("some/graph.json").resolve())),
])
def test_ui_hands_streamlit_the_app_and_the_graph(monkeypatch, flags, headless, graph):
    calls = []
    monkeypatch.setitem(sys.modules, "streamlit", object())
    monkeypatch.setattr("subprocess.call", lambda cmd: calls.append(cmd) or 0)
    with pytest.raises(SystemExit) as e:
        main(["ui", *flags])
    cmd = calls[0]
    assert e.value.code == 0 and cmd[1:4] == ["-m", "streamlit", "run"] and cmd[4].endswith("ui/streamlit/app.py")
    assert ("--server.headless" in cmd) is headless and cmd[-2:] == ["--graph", graph]
    assert cmd[cmd.index("--server.port") + 1] == ("9000" if flags else "8501")


# --- utils context, search

def test_context_for_a_folder_that_is_not_tracked(tmp_path):
    (tmp_path / "loose").mkdir()
    with pytest.raises(SystemExit, match="is not a tracked project"):
        main(["utils", "context", str(tmp_path / "loose")])


def test_search_works_without_any_workspace_file(two_projects, tmp_path, monkeypatch, capsys):
    main(["build", *_build_two(*two_projects)])
    monkeypatch.chdir(tmp_path)                                                  # no ./workspace.yaml, none in the home either
    capsys.readouterr()
    main(["search", "util"])
    out = capsys.readouterr().out
    assert "util.py" in out and "id:" in out
    main(["search", "util", "--semantic", "--backend", "tfidf"])
    out = capsys.readouterr().out
    assert out.startswith("(") and "util.py" in out
    main(["search", "zzzqqqxxx"])
    assert capsys.readouterr().out.strip() == "no matches"


# --- viz

@pytest.fixture
def built(two_projects):
    main(["build", *_build_two(*two_projects)])
    return paths.out_dir() / "graph.json"


def test_viz_lists_the_engines_and_marks_the_default(capsys):
    main(["viz", "--list-engines"])
    out = capsys.readouterr().out
    assert all(name in out for name in viz.ENGINES) and out.count("(default)") == 1


def test_viz_without_a_graph_says_to_build_first(tmp_path):
    with pytest.raises(SystemExit, match="run `workgraph build` first"):
        main(["viz", "--graph", str(tmp_path / "none.json")])


def test_viz_writes_a_file_and_opens_it_unless_told_not_to(built, tmp_path, monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(viz, "open_in_browser", lambda p: opened.append(p))
    target = tmp_path / "g.html"
    main(["viz", "--out", str(target), "--max-nodes", "20"])
    out = capsys.readouterr().out
    assert out.startswith("cytoscape: ") and "nodes ->" in out and target.exists() and opened == [target]
    main(["viz", "--out", str(tmp_path / "h.html"), "--no-open"])
    assert opened == [target]


def test_viz_reports_a_filter_that_matches_nothing(built):
    with pytest.raises(SystemExit, match="nothing to draw"):
        main(["viz", "--project", "no-such-project", "--no-open"])


def test_viz_reports_an_engine_that_is_not_installed(built, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("pyvis is not installed")
    monkeypatch.setattr(viz.vis, "render", broken)
    with pytest.raises(SystemExit, match="workgraph: .*pyvis"):
        main(["viz", "--engine", "pyvis", "--no-open"])


def test_viz_rejects_an_unknown_engine_and_opens_the_file_in_a_browser(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="unknown engine"):
        viz.render(nx.MultiDiGraph(), "paint")
    seen = []
    monkeypatch.setattr("webbrowser.open", lambda uri: seen.append(uri) or True)
    f = tmp_path / "x.html"
    f.write_text("<html>")
    assert viz.open_in_browser(f) is True and seen == [f.resolve().as_uri()]
