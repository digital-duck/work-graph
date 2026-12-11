from pathlib import Path

from workgraph.analyze import find_gaps
from workgraph.area import Workspace
from workgraph.pipeline import build_workspace, stage_summary

EX = Path(__file__).parent.parent / "examples"


def test_multi_area_workspace_gaps():
    ws = Workspace.load(EX / "workspace.yaml")
    M, _, warnings = build_workspace(ws)
    assert set(stage_summary(M)) == {"develop", "research"}
    got = {(g["area"], g["message"], g["label"].split(":")[0]) for g in find_gaps(M, ws)}
    assert ("develop", "spec has no design", "REQ-003") in got
    assert ("develop", "spec has no test", "REQ-003") in got
    # tests/test_checkout.py declares `# verifies: REQ-002`, so REQ-002 and src/checkout.py are covered, not gaps
    assert ("develop", "spec has no test", "REQ-002") not in got
    assert not any(m == "code file has no test" for _, m, _ in got)
    assert ("research", "question has no hypothesis", "Q2") in got
    # covered items are not flagged
    assert not any(g[2] in ("REQ-001", "cart.py", "Q1", "H1") for g in got)
    assert any("REQ-099" in w for w in warnings)


def test_derived_verifies_edge_is_inferred():
    M, _, _ = build_workspace(Workspace.load(EX / "acme-shop" / "workspace.yaml"))
    derived = [d for *_, d in M.edges(data=True) if d.get("relation") == "verifies" and d["confidence"] == "INFERRED"]
    assert derived  # test_cart.py imports cart.py


def _ws(tmp_path, projects):
    cfg = tmp_path / "workspace.yaml"
    lines = ["area: develop", "projects:"] + [f"  - {{name: {n}, path: {n}}}" for n in projects]
    cfg.write_text("\n".join(lines) + "\n")
    return Workspace.load(cfg)


def test_cross_project_clone_links(tmp_path):
    body = "def helper():\n    return 'shared logic that is long enough to count as a real file'\n"
    for name, extra in (("a", ""), ("b", ""), ("c", "# local tweak\n")):
        (tmp_path / name / "src").mkdir(parents=True)
        (tmp_path / name / "src" / "util.py").write_text(extra + body)
    M, _, _ = build_workspace(_ws(tmp_path, ["a", "b", "c"]))
    rels = {d["relation"] for *_, d in M.edges(data=True)}
    assert {"identical_to", "variant_of"} <= rels
    assert M.graph["clones"][0]["path"] == "src/util.py"
    assert M.graph["clones"][0]["projects"] == ["a", "b", "c"]


def test_llm_items_area_prompt_cache_and_gap_exemption(tmp_path, monkeypatch):
    import json
    calls = []

    def fake(prompt, *, backend, max_tokens):
        calls.append(prompt)
        return "Sure!\n" + json.dumps({"items": [
            {"title": "Support SSO", "kind": "requirement", "stages": ["spec", "bogus"], "status": "open"},
            {"title": "Ignore me", "kind": "nonsense", "stages": ["build"]},
        ]})

    from workgraph import llm
    monkeypatch.setattr(llm, "complete", lambda prompt, **kw: fake(prompt, backend="cc_cli", max_tokens=0))
    monkeypatch.setenv("WORKGRAPH_CACHE", str(tmp_path / "cache"))
    (tmp_path / "p" / "docs").mkdir(parents=True)
    (tmp_path / "p" / "docs" / "ROADMAP.md").write_text("# Roadmap\n- [ ] Support SSO\n")
    ws = _ws(tmp_path, ["p"])
    M, _, warnings = build_workspace(ws, semantic=True)
    items = [(n, d) for n, d in M.nodes(data=True) if d.get("origin") == "llm"]
    assert len(items) == 1                               # invalid kind dropped
    n, d = items[0]
    assert d["stages"] == ["spec"] and d["status"] == "open"   # unknown stage tag rejected
    assert any(e["relation"] == "derived_from" and e["confidence"] == "INFERRED"
               for *_, e in M.out_edges(n, data=True))
    assert "allowed stages" in calls[0].lower() and "idea, spec, design, build" in calls[0]
    assert not [g for g in find_gaps(M, ws) if g["node"] == n]        # LLM items don't trigger gap rules
    build_workspace(ws, semantic=True)
    assert len(calls) == 1                               # second run served from cache


def test_gap_filters_skip_trivial_files(tmp_path):
    (tmp_path / "p" / "src").mkdir(parents=True)
    (tmp_path / "p" / "src" / "__init__.py").write_text("")
    (tmp_path / "p" / "src" / "core.py").write_text("def run():\n    return 1\n")
    ws = _ws(tmp_path, ["p"])
    M, _, _ = build_workspace(ws)
    flagged = {g["label"] for g in find_gaps(M, ws)}
    assert "core.py" in flagged and "__init__.py" not in flagged


def test_backend_resolution_order(monkeypatch):
    import pytest
    from workgraph.llm import resolve_backend

    monkeypatch.delenv("WORKGRAPH_BACKEND", raising=False)
    assert resolve_backend(None, None, None) == "cc_cli"                      # default
    assert resolve_backend(None, None, "gemini") == "gemini"                  # processor value
    assert resolve_backend(None, "ollama", "gemini") == "ollama"              # project beats processor
    monkeypatch.setenv("WORKGRAPH_BACKEND", "bedrock")
    assert resolve_backend(None, "ollama", "gemini") == "bedrock"             # env beats config files
    assert resolve_backend("claude-cli", "ollama", "gemini") == "claude-cli"  # explicit beats env
    with pytest.raises(ValueError, match="unknown LLM backend"):
        resolve_backend("nope")


def test_every_node_is_owned_including_the_stubs_graphify_adds_for_unresolved_imports(tmp_path):
    (tmp_path / "p" / "src").mkdir(parents=True)
    (tmp_path / "p" / "src" / "app.py").write_text("import os\nimport fastapi\n\n\ndef run():\n    return os.getcwd()\n")
    M, _, _ = build_workspace(_ws(tmp_path, ["p"]))
    knowledge = [d for _, d in M.nodes(data=True) if d.get("kind") not in ("stage", "process")]   # the pack's own nodes belong to no project
    assert knowledge and all(d.get("kind") and d.get("project") and d.get("area") for d in knowledge)
    assert any(d["kind"] == "external" and d["project"] == "p" for _, d in M.nodes(data=True))


def test_stage_and_project_nodes_are_left_out_of_the_communities():
    M, communities, _ = build_workspace(Workspace.load(EX / "workspace.yaml"))
    clustered = {n for members in communities.values() for n in members}
    assert clustered and not any(M.nodes[n]["kind"] in ("stage", "project") for n in clustered)


def test_an_unknown_stage_tag_is_dropped_and_reported(tmp_path):
    from workgraph.area import Area, Project
    from workgraph.pipeline import _tag
    project, warnings = Project("p", tmp_path, Area.load("develop")), []
    ex = {"nodes": [{"id": "n", "label": "n", "source_file": "notes.md", "stages": ["bogus", "spec"]}], "edges": []}
    node = next(n for n in _tag(project, ex, warnings)["nodes"] if n["id"] == "p:n")
    assert "bogus" not in node["stages"] and "spec" in node["stages"]
    assert len(warnings) == 1 and "notes.md" in warnings[0] and "'bogus'" in warnings[0] and "'develop'" in warnings[0]


def test_nodes_of_an_area_outside_the_workspace_never_yield_gaps():
    import networkx as nx
    ws = Workspace.load(EX / "acme-shop" / "workspace.yaml")
    M = nx.MultiDiGraph()
    M.add_node("org:team", kind="requirement", project="p", area="org", stages=["spec"], label="team")   # a domain node: no area pack
    assert find_gaps(M, ws) == []


# --- the model passes: what a failing or chatty model does to the build (src/workgraph/processors.py)

def _proc(use, **kw):
    from workgraph.area import Processor
    return Processor("p", use, **kw)


def _docs_project(tmp_path, n=1):
    from workgraph.area import Area, Project
    root = tmp_path / "proj"
    (root / "docs").mkdir(parents=True)
    for i in range(n):
        (root / "docs" / f"d{i}.md").write_text(f"# Doc {i}\n- [ ] do thing {i}\n")
    return Project("p", root, Area.load("develop")), sorted((root / "docs").glob("*.md"))


def _reply(*titles):
    import json
    return json.dumps({"items": [{"title": t, "kind": "task", "stages": ["build"], "status": "open"} for t in titles]})


def test_a_limit_stops_the_item_pass_with_one_warning_and_keeps_what_came_before(tmp_path, monkeypatch):
    from workgraph import llm, processors
    monkeypatch.setenv("WORKGRAPH_CACHE", str(tmp_path / "cache"))
    project, files = _docs_project(tmp_path, 3)
    replies = iter([_reply("first"), llm.BackendLimitError("session limit reached")])
    calls = []

    def fake(prompt, **kw):
        calls.append(prompt)
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(llm, "complete", fake)
    out = processors.p_llm_items(project, files, _proc("llm_items"))
    assert [n["label"] for n in out["nodes"]] == ["first"] and len(calls) == 2           # the third document was never tried
    assert out["warnings"] == ["docs/d1.md: session limit reached; skipping remaining LLM documents (rerun later, results are cached)"]


def test_one_failed_document_is_skipped_and_not_cached(tmp_path, monkeypatch):
    from workgraph import llm, processors
    monkeypatch.setenv("WORKGRAPH_CACHE", str(tmp_path / "cache"))
    project, files = _docs_project(tmp_path, 2)
    state = {"fail": True}

    def fake(prompt, **kw):
        if state["fail"] and "d0.md" in prompt:
            raise RuntimeError("model hiccup")
        return _reply("ok")

    monkeypatch.setattr(llm, "complete", fake)
    out = processors.p_llm_items(project, files, _proc("llm_items"))
    assert [n["source_file"] for n in out["nodes"]] == ["docs/d1.md"]
    assert out["warnings"] == ["docs/d0.md: LLM extraction failed (model hiccup); skipped"]
    state["fail"] = False                                                                # the failure was not cached: a rerun asks again
    assert {n["source_file"] for n in processors.p_llm_items(project, files, _proc("llm_items"))["nodes"]} == {"docs/d0.md", "docs/d1.md"}


def test_a_reply_that_is_not_json_yields_no_items_and_is_still_cached(tmp_path, monkeypatch):
    from workgraph import llm, processors
    monkeypatch.setenv("WORKGRAPH_CACHE", str(tmp_path / "cache"))
    project, files = _docs_project(tmp_path)
    calls = []
    monkeypatch.setattr(llm, "complete", lambda prompt, **kw: calls.append(1) or "I could not find anything.")
    for _ in range(2):
        assert processors.p_llm_items(project, files, _proc("llm_items")) == {"nodes": [], "edges": [], "hyperedges": [], "refs": [], "warnings": []}
    assert len(calls) == 1
    assert processors._json_object('{not json}') == {} and processors._json_object("[1, 2]") == {} and processors._json_object("} {") == {}


def test_the_plain_llm_pass_sends_five_files_a_call_and_merges_the_fragments(tmp_path, monkeypatch):
    import json
    from workgraph import llm, processors
    project, files = _docs_project(tmp_path, 7)
    seen = []

    def fake(prompt, **kw):
        seen.append(prompt)
        return json.dumps({"nodes": [{"id": f"n{len(seen)}", "label": f"N{len(seen)}", "file_type": "document", "source_file": "docs/d0.md"}],
                           "edges": [], "hyperedges": []})

    monkeypatch.setattr(llm, "complete", fake)
    out = processors.p_llm(project, files, _proc("llm"))
    assert len(seen) == 2 and [n["id"] for n in out["nodes"]] == ["n1", "n2"] and out["warnings"] == []
    assert processors.p_llm(project, [], _proc("llm")) == {"nodes": [], "edges": [], "hyperedges": [], "refs": [], "warnings": []}


def test_the_plain_llm_pass_reports_a_failed_batch_and_stops_at_a_limit(tmp_path, monkeypatch):
    import json
    from workgraph import llm, processors
    project, files = _docs_project(tmp_path, 12)                                         # three batches
    replies = iter([RuntimeError("bad batch"), json.dumps({"nodes": [{"id": "x", "label": "X", "file_type": "document", "source_file": "docs/d5.md"}]}),
                    llm.BackendLimitError("out of quota")])

    def fake(prompt, **kw):
        r = next(replies)
        if isinstance(r, Exception):
            raise r
        return r

    monkeypatch.setattr(llm, "complete", fake)
    out = processors.p_llm(project, files, _proc("llm"))
    assert [n["id"] for n in out["nodes"]] == ["x"]
    assert out["warnings"] == ["LLM extraction failed (bad batch); batch skipped", "out of quota; skipping remaining files"]
