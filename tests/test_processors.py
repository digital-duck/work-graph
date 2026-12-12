"""Branches of src/workgraph/processors.py that the pipeline tests do not reach: odd files, odd front matter, bad graphs."""
import dataclasses

import pytest

from workgraph import processors
from workgraph.area import Area, Processor, Project


def project(tmp_path, area="develop", **kw):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    return Project("p", root, Area.load(area), **kw)


# --- walking

def test_the_walk_skips_what_gitignore_names_and_symlinks_that_leave_the_project(tmp_path):
    p = project(tmp_path)
    (p.path / "keep.py").write_text("x = 1\n")
    (p.path / "secret.py").write_text("x = 2\n")
    (p.path / ".gitignore").write_text("secret.py\n# a comment\n\n")
    outside = tmp_path / "outside.py"
    outside.write_text("x = 3\n")
    (p.path / "link.py").symlink_to(outside)
    (p.path / "inner.py").symlink_to(p.path / "keep.py")                                  # a link that stays inside is kept
    assert [processors._rel(p, f) for f in processors.walk_project(p)] == ["inner.py", "keep.py"]


def test_a_path_reached_through_a_link_is_still_named_relative_to_the_project(tmp_path):
    p = project(tmp_path)
    (p.path / "a.py").write_text("x = 1\n")
    alias = tmp_path / "alias"
    alias.symlink_to(p.path)
    assert processors._rel(p, alias / "a.py") == "a.py"


# --- front matter and annotations

def test_front_matter_that_is_not_usable_still_gives_a_document_node(tmp_path):
    p = project(tmp_path)
    for name, text in {"broken.md": "---\nid: [unclosed\n---\n# From the heading\n", "list.md": "---\n- a\n- b\n---\nbody\n",
                       "open.md": "---\nid: X\nno closing line\n", "plain.md": "# Plain\n"}.items():
        (p.path / name).write_text(text)
    out = processors.p_frontmatter(p, sorted(p.path.glob("*.md")), Processor("fm", "frontmatter"))
    assert {n["source_file"]: n["label"] for n in out["nodes"]} == {"broken.md": "From the heading", "list.md": "list", "open.md": "open", "plain.md": "Plain"}
    assert out["refs"] == []


def test_an_annotation_in_a_file_that_cannot_be_read_is_skipped(tmp_path):
    p = project(tmp_path)
    (p.path / "folder.py").mkdir()                                                          # reading a folder raises an OSError
    (p.path / "t.py").write_text("# verifies: REQ-1\n")
    out = processors.p_annotations(p, [p.path / "folder.py", p.path / "t.py"], Processor("a", "annotations"))
    assert [(r["source"], r["relation"], r["target"]) for r in out["refs"]] == [(("path", "t.py"), "verifies", "REQ-1")]


def test_an_unknown_processor_in_a_pack_stops_the_run_naming_it(tmp_path):
    p = project(tmp_path)
    p.area = dataclasses.replace(p.area, processors=[Processor("odd", "no_such_processor")])
    with pytest.raises(ValueError, match=r"\[develop\] processor 'odd' uses unknown processor 'no_such_processor'"):
        processors.run_processors(p)


# --- architecture graphs

ARCH = "arch: 1\nname: demo\nlayers:\n  - {id: apps, rank: 2, nodes: [{id: shop}, {name: no id}]}\n  - {id: libs, rank: 1, nodes: [{id: core}]}\nedges:\n  - {from: core, to: shop}\n"


def test_the_arch_processor_warns_for_files_it_cannot_use_and_for_rule_violations(tmp_path):
    p = project(tmp_path)
    (p.path / "bad.arch.yaml").write_text("layers: [unclosed\n")
    (p.path / "other.arch.yaml").write_text("name: no arch key\n")
    (p.path / "ok.arch.yaml").write_text(ARCH)
    out = processors.p_arch(p, sorted(p.path.glob("*.arch.yaml")), Processor("arch", "arch"))
    warnings = out["warnings"]
    assert any(w.startswith("bad.arch.yaml: not valid YAML") for w in warnings)
    assert "other.arch.yaml: not an architecture graph (needs `arch: 1`)" in warnings
    assert [n["kind"] for n in out["nodes"]].count("component") == 2                         # the entries without an id are left out
    assert any(w.startswith("ok.arch.yaml: ") for w in warnings if "not valid" not in w and "needs `arch" not in w)   # an upward edge breaks the graph's own rules


def test_the_arch_processor_runs_without_graphlang_installed(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def blocked(name, *a, **k):
        if name.startswith("graphlang"):
            raise ImportError(name)
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", blocked)
    p = project(tmp_path)
    (p.path / "ok.arch.yaml").write_text(ARCH)
    out = processors.p_arch(p, [p.path / "ok.arch.yaml"], Processor("arch", "arch"))
    assert out["warnings"] == [] and len(out["nodes"]) == 3                                  # the architecture and two components


# --- GraphLang files

def test_a_graph_that_is_not_yaml_is_reported_and_the_rest_still_load(tmp_path, monkeypatch):
    monkeypatch.setattr(processors, "_shipped_error_codes", lambda: (set(), None))
    p = project(tmp_path)
    (p.path / "broken.graph.yaml").write_text("workflow: [unclosed\n")
    (p.path / "ok.graph.yaml").write_text('version: "1.0-graph"\nworkflow: {name: ok}\nresources: {}\nsteps: []\n')
    out = processors.p_graflang(p, sorted(p.path.glob("*.graph.yaml")), Processor("g", "graflang"))
    assert any(w.startswith("broken.graph.yaml: not valid YAML") for w in out["warnings"])
    assert any(n["source_file"] == "ok.graph.yaml" for n in out["nodes"])


def test_graph_resources_outside_the_project_or_missing_are_named_in_a_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(processors, "_shipped_error_codes", lambda: (set(), None))
    p = project(tmp_path)
    (tmp_path / "outside.md").write_text("elsewhere\n")
    (p.path / "g.graph.yaml").write_text(
        'version: "1.0-graph"\nworkflow: {name: g}\nresources:\n  prompts: {out: ../outside.md, gone: ./nope.md, used: ./p.tmpl}\n'
        '  policies: {pol: ./nope.cedar}\nsteps:\n  - {ask: {generate: prompts.used, out: a}}\n')
    (p.path / "p.tmpl").write_text("prompt text\n")
    out = processors.p_graflang(p, [p.path / "g.graph.yaml", p.path / "p.tmpl"], Processor("g", "graflang"))
    msgs = " | ".join(out["warnings"])
    assert "`out` names '../outside.md', which is not a file in the project" in msgs and "`gone` names './nope.md'" in msgs
    assert "`pol` names './nope.cedar'" in msgs
    assert "prompt `out` is declared but no node uses it" in msgs
    assert any(n["kind"] == "prompt" and n["source_file"] == "p.tmpl" for n in out["nodes"])      # a prompt that is not a document becomes a node


@pytest.mark.parametrize("layers", [
    '[{id: apps, rank: 1, nodes: ["not a mapping", {id: ok}]}]',                      # a node
    '["not a mapping", {id: apps, rank: 1, nodes: [{id: ok}]}]',                      # a layer
    '[{id: apps, rank: 1, groups: ["not a mapping", {id: g, nodes: [{id: ok}]}]}]',   # a group
], ids=["node", "layer", "group"])
def test_a_malformed_architecture_graph_is_a_warning_not_a_crash(tmp_path, layers):
    p = project(tmp_path)
    (p.path / "odd.arch.yaml").write_text(f"arch: 1\nname: odd\nlayers: {layers}\nedges: []\n")
    out = processors.p_arch(p, [p.path / "odd.arch.yaml"], Processor("arch", "arch"))
    assert [n["label"] for n in out["nodes"] if n["kind"] == "component"] == ["ok"]
    assert sum(w.startswith("odd.arch.yaml: the architecture check could not run (") for w in out["warnings"]) <= 1


def test_a_failing_architecture_check_is_one_warning_naming_the_cause(tmp_path, monkeypatch):
    import graphlang.grafu.arch2mmd as a2m
    monkeypatch.setattr(a2m, "validate", lambda data: 1 / 0)
    p = project(tmp_path)
    (p.path / "ok.arch.yaml").write_text(ARCH)
    out = processors.p_arch(p, [p.path / "ok.arch.yaml"], Processor("arch", "arch"))
    assert out["warnings"] == ["ok.arch.yaml: the architecture check could not run (ZeroDivisionError: division by zero)"]
    assert len([n for n in out["nodes"] if n["kind"] == "component"]) == 2
