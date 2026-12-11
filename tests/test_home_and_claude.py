import json
import subprocess
from pathlib import Path

import pytest
import yaml

from workgraph import claude_code, paths, sources
from workgraph.cli import main
from workgraph.area import Workspace
from workgraph.tracking import init_home, track_project

EX = Path(__file__).parent.parent / "examples"



def _node_count() -> int:
    import json
    return len(json.loads((paths.out_dir() / "graph.json").read_text())["nodes"])


def test_home_defaults_and_override(tmp_path, monkeypatch):
    assert paths.home() == tmp_path / "wg-home"
    monkeypatch.delenv("WORKGRAPH_HOME")
    assert paths.home() == Path("~/workgraph").expanduser()


def test_init_and_track_are_idempotent_and_keep_comments():
    h = init_home()
    assert paths.graphs_dir().is_dir() and (h / "workspace.yaml").exists()
    assert paths.graphs_dir() == h / "custom" / "graphs" and (h / "custom" / "README.md").exists()
    assert paths.store_path().exists()                 # the database exists from the start
    assert track_project(EX / "acme-shop") is True
    assert track_project(EX / "acme-shop") is False
    assert track_project(EX / "rq-demo", area="research") is True
    text = paths.default_workspace().read_text()
    assert text.startswith("# workgraph default workspace")        # comments survive the edit
    projects = yaml.safe_load(text)["projects"]
    assert [p["name"] for p in projects] == ["acme-shop", "rq-demo"] and projects[1]["area"] == "research"


def test_build_uses_default_workspace_and_writes_to_home(capsys):
    track_project(EX / "acme-shop")
    main(["build"])
    assert (paths.out_dir() / "graph.json").exists()
    assert f"{_node_count()} nodes" in capsys.readouterr().out      # the count the build reports is the graph's own (it depends on the parser's version)


def test_src_local_path_and_url_helpers(capsys):
    main(["gaps", "--src", str(EX / "acme-shop")])
    assert "spec has no design" in capsys.readouterr().out      # REQ-003 has no design (checkout.py is tested, so no code-file gap)
    assert sources.is_url("https://github.com/a/b.git") and sources.is_url("git@github.com:a/b.git")
    assert not sources.is_url("/some/path") and not sources.is_url("file:///x")
    assert sources.project_name("git@github.com:digital-duck/work-graph.git") == "work-graph"
    with pytest.raises(SystemExit):
        main(["gaps", "--src", str(EX / "acme-shop"), "-c", str(EX / "workspace.yaml")])
    with pytest.raises(SystemExit):
        main(["gaps", "--src", "/does/not/exist"])


def test_src_url_clones_into_home(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        dest = Path(cmd[-1])
        (dest / ".git").mkdir(parents=True)
        (dest / "a.py").write_text("def f():\n    return 1\n")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(sources.subprocess, "run", fake_run)
    ws = sources.workspace_from_sources(["https://example.com/team/demo.git"])
    assert calls[0][:4] == ["git", "clone", "--depth", "1"]
    assert ws.projects[0].name == "demo" and ws.projects[0].path == paths.src_dir() / "demo"


def _repo(tmp_path):
    r = tmp_path / "myproj"
    r.mkdir()
    (r / "a.py").write_text("def f():\n    return 1\n")
    for cmd in (["init", "-q"], ["add", "-A"], ["-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "i"]):
        subprocess.run(["git", "-C", str(r), *cmd], check=True)
    return r


def test_session_hooks_track_log_and_summarize(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_code, "rebuild_in_background", lambda: calls.append("rebuild"))
    calls = []
    r = _repo(tmp_path)
    out = claude_code.handle("session-start", json.dumps({"session_id": "s1", "cwd": str(r)}))
    assert "myproj" in out and calls == ["rebuild"]                    # first session: no graph yet
    assert "myproj" in paths.default_workspace().read_text()
    (r / "a.py").write_text("def f():\n    return 2\n")
    claude_code.handle("session-end", json.dumps({"session_id": "s1", "cwd": str(r)}))
    assert calls == ["rebuild", "rebuild"]                              # files changed -> rebuild
    main(["build"])
    out = claude_code.handle("session-start", json.dumps({"session_id": "s2", "cwd": str(r)}))
    assert "memory for project myproj" in out and "Earlier session" in out and "a.py" in out


def test_hooks_ignore_home_folder_and_never_raise(tmp_path):
    assert claude_code.handle("session-start", json.dumps({"cwd": str(paths.home())})) == ""
    assert claude_code.handle("session-start", "not json") == ""
    assert claude_code.handle("nonsense", "{}") == ""


def test_install_hooks_merges_without_clobbering(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"model": "x", "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}))
    assert claude_code.install_hooks(settings) == ["SessionStart", "SessionEnd"]
    data = json.loads(settings.read_text())
    assert data["model"] == "x" and len(data["hooks"]["SessionStart"]) == 2
    assert claude_code.install_hooks(settings) == []                    # second run adds nothing
    assert settings.with_suffix(".json.bak").exists()


def test_plain_command_install_and_plugin_copy_in_sync(tmp_path):
    cmds = tmp_path / "commands"
    assert claude_code.install_command(cmds) is True
    assert claude_code.install_command(cmds) is False                  # never overwrites
    plugin_copy = Path(__file__).parent.parent / "plugin" / "commands" / "workgraph.md"
    assert (cmds / "workgraph.md").read_text() == plugin_copy.read_text()


def test_background_rebuild_pins_the_default_workspace(monkeypatch):
    seen = {}

    class P:
        pid = 1

    monkeypatch.setattr(claude_code.subprocess, "Popen", lambda cmd, **kw: seen.update(cmd=cmd) or P())
    claude_code.rebuild_in_background()
    assert seen["cmd"][-2:] == ["-c", str(paths.default_workspace())]


def test_build_creates_the_whole_home_including_the_database():
    main(["build", "--src", str(EX / "acme-shop")])
    assert paths.store_path().exists() and paths.default_workspace().exists() and (paths.out_dir() / "graph.json").exists()


def test_relative_config_falls_back_to_the_home_workspace(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)                                  # a folder with no workspace.yaml
    with pytest.raises(SystemExit) as e:
        main(["build", "-c", "nothere.yaml"])
    assert "nothere.yaml" in str(e.value) and "looked in the current folder" in str(e.value)
    with pytest.raises(SystemExit) as e:                         # the home's starter workspace has no projects
        main(["build", "-c", "workspace.yaml"])
    assert "lists no projects yet" in str(e.value)
    track_project(EX / "acme-shop")
    main(["build", "-c", "workspace.yaml"])                      # found in the home folder
    assert f"{_node_count()} nodes" in capsys.readouterr().out


def test_legacy_graphs_folder_moves_into_custom(tmp_path):
    old = paths.legacy_graphs_dir()
    old.mkdir(parents=True)
    (old / "product.json").write_text("{}")
    init_home()
    assert not old.exists() and (paths.graphs_dir() / "product.json").exists()
    assert yaml.safe_load(paths.default_workspace().read_text())["projects"] == []
    assert Workspace.load(paths.default_workspace()).graphs_dir == paths.graphs_dir().resolve()   # the default workspace finds custom/graphs


def test_custom_area_pack_is_found_by_name_and_wins_over_builtin(tmp_path):
    from workgraph.area import Area, available_areas
    init_home()
    src = (Path(__file__).parent.parent / "src/workgraph/areas/research.yaml").read_text(encoding="utf-8")
    (paths.custom_areas_dir() / "mine.yaml").write_text(src.replace("area: research", "area: mine"), encoding="utf-8")
    assert "mine" in available_areas()
    assert Area.load("mine").name == "mine"
    (paths.custom_areas_dir() / "sdlc.yaml").write_text(src, encoding="utf-8")
    assert Area.load("sdlc").name == "research"


# --- Claude Code hooks: the edges (src/workgraph/claude_code.py)

def _write_graph(nodes, edges=(), fmt=None):
    import networkx as nx
    from workgraph.migrate import FORMAT
    M = nx.MultiDiGraph(workgraph_format=FORMAT if fmt is None else fmt)
    for n, d in nodes:
        M.add_node(n, **d)
    for u, v, d in edges:
        M.add_edge(u, v, **d)
    paths.out_dir().mkdir(parents=True, exist_ok=True)
    (paths.out_dir() / "graph.json").write_text(json.dumps(nx.node_link_data(M, edges="edges")))


def test_git_failures_fall_back_to_the_folder_itself(tmp_path, monkeypatch):
    def no_git(*a, **k):
        raise FileNotFoundError("git")
    monkeypatch.setattr(claude_code.subprocess, "run", no_git)
    assert claude_code._git(str(tmp_path), "status") == ""
    assert claude_code.project_root(str(tmp_path)) == tmp_path.resolve()          # no git: the folder is the project
    assert claude_code.project_root(str(tmp_path / "missing")) is None             # not a folder at all


def test_project_name_is_none_before_anything_is_tracked(tmp_path):
    assert claude_code._project_name(tmp_path) is None


def test_a_running_build_is_not_started_twice(monkeypatch):
    import os
    started = []
    monkeypatch.setattr(claude_code.subprocess, "Popen", lambda *a, **k: started.append(1))
    paths.out_dir().mkdir(parents=True)
    lock = paths.out_dir() / ".build.lock"
    lock.write_text(str(os.getpid()))                                              # a live process
    assert claude_code.build_running() is True
    claude_code.rebuild_in_background()
    assert started == []
    lock.write_text("not a pid")
    assert claude_code.build_running() is False


def test_the_summary_says_when_there_is_no_graph_or_an_old_one(tmp_path, monkeypatch):
    rebuilt = []
    monkeypatch.setattr(claude_code, "rebuild_in_background", lambda: rebuilt.append(1))
    init_home()
    assert "no graph built yet" in claude_code.context_summary("p")
    _write_graph([("old", {"layer": "repo", "project": "p"})], fmt=1)       # an old graph: no format mark and the old `layer` key
    assert "built by an older workgraph" in claude_code.context_summary("p") and rebuilt == [1]


def test_the_summary_says_when_the_project_is_not_in_the_build_yet():
    init_home()
    _write_graph([("project:other", {"kind": "project", "project": "other"})])
    out = claude_code.context_summary("p")
    assert out.splitlines()[0].startswith("[workgraph] memory for project p") and "not in the last build yet" in out


def test_the_summary_lists_gaps_items_product_and_earlier_sessions(tmp_path, monkeypatch):
    import time
    from workgraph import analyze
    track_project(tmp_path)
    name = claude_code._project_name(tmp_path.resolve())
    _write_graph(
        [(f"{name}:r{i}", {"kind": "requirement", "project": name, "stages": ["spec"], "label": f"R{i}"}) for i in range(3)]
        + [(f"{name}:item", {"kind": "task", "project": name, "stages": ["build"], "label": "wire it", "origin": "llm", "status": "open"}),
           (f"project:{name}", {"kind": "project", "project": name, "label": name}),
           ("product:shop", {"kind": "product", "domain": "product", "label": "Shop"}),
           ("org:team", {"kind": "team", "domain": "org", "label": "Team A"}),
           ("process:develop", {"kind": "process", "domain": "process", "label": "Develop"})],
        [(f"project:{name}", "product:shop", {"relation": "belongs_to"}), ("product:shop", "org:team", {"relation": "owned_by"}),
         ("product:shop", "process:develop", {"relation": "follows"})])
    monkeypatch.setattr(analyze, "find_gaps", lambda M, ws: [{"project": name, "label": f"R{i}", "message": "no design"} for i in range(10)])
    with claude_code._store() as st:
        st.session_import("s1", name, str(tmp_path), "main", time.time() - 60, time.time(), ["a.py", "b.py", "c.py", "d.py", "e.py"], "Fix it")
    out = claude_code.context_summary(name)
    assert "Gaps (10):" in out and "... 2 more (run `workgraph gaps`)" in out and out.count("no design") == 8
    assert "Open work items (1):" in out and "[task] wire it" in out
    assert "Product: Shop; owner: Team A; process: Develop" in out
    assert 'Earlier session' in out and '"Fix it"' in out and "5 files changed (a.py, b.py, c.py, d.py...)" in out


def test_a_failing_gap_check_never_breaks_the_summary(tmp_path, monkeypatch):
    from workgraph import analyze
    track_project(tmp_path)
    name = claude_code._project_name(tmp_path.resolve())
    _write_graph([(f"{name}:x", {"kind": "requirement", "project": name, "stages": ["spec"], "label": "X"})])
    monkeypatch.setattr(analyze, "find_gaps", lambda M, ws: 1 / 0)
    out = claude_code.context_summary(name)
    assert "Artifacts by stage: spec 1" in out and "Gaps" not in out


def test_session_start_survives_a_store_that_cannot_open_and_session_end_needs_no_start(tmp_path, monkeypatch):
    r = _repo(tmp_path)
    monkeypatch.setattr(claude_code, "rebuild_in_background", lambda: None)
    assert claude_code.handle("session-end", json.dumps({"session_id": "never-started", "cwd": str(r)})) == ""
    def broken():
        raise OSError("database is locked")
    monkeypatch.setattr(claude_code, "_store", broken)
    assert claude_code.handle("session-start", json.dumps({"session_id": "s", "cwd": str(r)})) == ""     # a hook never raises
    assert claude_code.handle("session-end", json.dumps({"session_id": "s", "cwd": str(r)})) == ""


def test_a_tracked_workspace_does_not_name_a_folder_it_does_not_hold(tmp_path):
    track_project(tmp_path)
    (tmp_path.parent / "elsewhere").mkdir(exist_ok=True)
    assert claude_code._project_name((tmp_path.parent / "elsewhere").resolve()) is None
    assert claude_code._project_name(tmp_path.resolve()) == tmp_path.name


def test_a_store_that_cannot_open_only_drops_the_session_lines_from_the_summary(tmp_path, monkeypatch):
    track_project(tmp_path)
    name = claude_code._project_name(tmp_path.resolve())
    _write_graph([(f"{name}:x", {"kind": "requirement", "project": name, "stages": ["spec"], "label": "X"})])
    def broken():
        raise OSError("locked")
    monkeypatch.setattr(claude_code, "_store", broken)
    out = claude_code.context_summary(name)
    assert "Artifacts by stage: spec 1" in out and "Earlier session" not in out


def test_session_end_in_the_home_folder_does_nothing():
    assert claude_code.handle("session-end", json.dumps({"session_id": "s", "cwd": str(paths.home())})) == ""
