"""Commands that read the built graph: ask, search, show, status, ui, viz, and `utils context`."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import click

from .. import paths, query
from ..llm import resolve_backend
from ._common import _GRAPH, _cmd, _workspace


def _docs(args):
    M = query.load_graph(args.graph)
    try:
        roots = query.roots_from_workspace(_workspace(SimpleNamespace(src=None, config=None, area="develop")))
    except (FileNotFoundError, ValueError, KeyError):
        roots = {}
    docs = query.filter_docs(query.build_docs(M, roots), domain=args.domain, project=args.project, kind=args.kind)
    return M, docs


def cmd_search(args) -> None:
    """Keyword or semantic search over the last built graph."""
    M, docs = _docs(args)
    if args.semantic:
        hits, used, note = query.semantic_search(docs, args.query, args.limit, args.backend)
        print(f"({note})")
    else:
        hits = query.keyword_search(docs, args.query, args.limit)
    if not hits:
        print("no matches")
    for score, d in hits:
        where = f"{d.project}:{d.source_file}" if d.source_file else d.project
        print(f"{score:7.2f}  [{d.domain}/{d.kind}] {d.label}   ({where})")
        print(f"         id: {d.id}")


def cmd_ask(args) -> None:
    """Answer a question from the built graph: the answer cites node ids and a program checks that they exist."""
    from .. import recipes
    from ..llm import BackendLimitError
    graph = Path(args.graph) if args.graph else paths.out_dir() / "graph.json"
    query.load_graph(graph)                                         # fail early, with the "run workgraph build" message
    backend = resolve_backend(args.adapter)
    try:
        out = recipes.Recipe(args.recipe or "ask").run(
            {"question": args.question, "graph": str(graph), "semantic": "yes" if args.semantic else "no"},
            backend=backend, max_llm_calls=args.max_calls)
    except BackendLimitError as e:
        raise SystemExit(f"workgraph: {e}; try again later")
    except RuntimeError as e:
        raise SystemExit(f"workgraph: the question was not answered: {e}")
    print(out["report"])
    print(f"\n[{out['status']}]")
    if out["status"] != "grounded":
        raise SystemExit(1)


def cmd_show(args) -> None:
    M = query.load_graph(args.graph)
    node = args.node
    if node not in M:
        want = node.casefold()
        label = lambda n: str(M.nodes[n].get("label", "")).casefold()  # noqa: E731
        matches = [n for n in M if label(n) == want] or [n for n in M if label(n).startswith(want + ":")] \
            or [n for n in M if n.casefold().endswith(want)]
        if len(matches) != 1:
            hint = "" if not matches else ": " + ", ".join(matches[:5])
            raise SystemExit(f"workgraph: {'no such node' if not matches else 'ambiguous'} {node}{hint}")
        node = matches[0]
    d = M.nodes[node]
    print(node)
    for k in ("label", "kind", "domain", "project", "area", "stages", "source_file", "status", "origin", "summary"):
        if d.get(k):
            print(f"  {k}: {d[k]}")
    nb = query.neighbors(M, node)
    for direction, arrow in (("out", "->"), ("in", "<-")):
        for rel, other, label in nb[direction]:
            if M.nodes[other].get("kind") not in query.HIDDEN_KINDS or args.all:
                print(f"  {arrow} {rel}: {label}  [{other}]")


def cmd_status(args) -> None:
    """What the last build knows: domains, projects, kinds, and the session journal."""
    graph = Path(args.graph) if args.graph else paths.out_dir() / "graph.json"
    M = query.load_graph(graph)
    s = query.summary(M)
    import time
    print(f"graph: {graph} (built {time.strftime('%Y-%m-%d %H:%M', time.localtime(graph.stat().st_mtime))})")
    print(f"{s['nodes']} nodes, {s['edges']} edges")
    print("domains:   " + ", ".join(f"{k} {v}" for k, v in sorted(s["domains"].items())))
    print("projects: " + (", ".join(f"{k} {v}" for k, v in sorted(s["projects"].items())) or "none"))
    gaps = query.gaps_for(M)
    by_rule: dict[str, int] = {}
    for g in gaps:
        by_rule[g["message"]] = by_rule.get(g["message"], 0) + 1
    print(f"gaps:     {len(gaps)}" + (f"  ({', '.join(f'{m} {n}' for m, n in sorted(by_rule.items()))})" if gaps else ""))
    ws = paths.default_workspace()
    print(f"home:     {paths.home()}  (default workspace: {'present' if ws.exists() else 'missing, run `workgraph init`'})")


def cmd_context(args) -> None:
    """The memory summary for the project at PATH (what the Claude Code session-start hook prints)."""
    from ..claude_code import _project_name, context_summary, project_root
    here = Path(args.path).resolve()
    root = project_root(str(here))
    name = _project_name(here) or (_project_name(root) if root else None)   # the folder itself, else its git root
    if not name:
        raise SystemExit(f"workgraph: {here} is not a tracked project (run `workgraph track {args.path}`)")
    print(context_summary(name))


def cmd_ui(args) -> None:
    import subprocess
    import sys
    try:
        import streamlit  # noqa: F401
    except ImportError:
        raise SystemExit("workgraph: the UI needs streamlit: python -m pip install workgraph")
    app = Path(__file__).parent.parent / "ui" / args.framework / "app.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port)]
    if args.no_browser:
        cmd += ["--server.headless", "true"]
    cmd += ["--", "--graph", str(Path(args.graph).resolve()) if args.graph else ""]
    raise SystemExit(subprocess.call(cmd))


def cmd_viz(args) -> None:
    from .. import viz
    if args.list_engines:
        for name, spec in viz.ENGINES.items():
            ok, why = spec["ready"]()
            print(f"{name:<10} {'ok ' if ok else '!! '} {viz.hint(spec['about'])}" + ("" if ok else f"  [{viz.hint(why)}]")
                  + ("  (default)" if name == viz.DEFAULT_ENGINE else ""))
        return
    graph = Path(args.graph) if args.graph else paths.out_dir() / "graph.json"
    if not graph.exists():
        raise SystemExit(f"workgraph: no graph at {graph}; run `workgraph build` first")
    M = query.load_graph(graph)
    try:
        out, note, n = viz.render(M, args.engine, args.out, domain=args.domain, project=args.project, kind=args.kind,
                                  stage=args.stage, node=args.node, hops=args.hops, include_code=args.all, hubs=args.hubs,
                                  max_nodes=args.max_nodes)
    except (ValueError, RuntimeError) as e:
        raise SystemExit(f"workgraph: {e}")
    print(f"{args.engine}: {n} nodes -> {out}" + (f"\n  {note}" if note else ""))
    if not args.no_open and viz.ENGINES[args.engine].get("open", True):
        viz.open_in_browser(out)


def register(cli, utils) -> None:
    """Add this module's commands to the top-level group and to `utils`."""
    _cmd(utils, "context", cmd_context, "what the graph knows about the project at PATH (default: current folder)",
         click.argument("path", default="."))
    _cmd(cli, "ask", cmd_ask, "answer a question from the built graph, with citations that are checked (a few model calls)",
         click.argument("question"), _GRAPH,
         click.option("--semantic", is_flag=True, help="also search by meaning (embeddings, else TF-IDF)"),
         click.option("--adapter", help="LLM backend, e.g. cc_cli (subscription) or bedrock; overrides config"),
         click.option("--recipe", help="a recipe of your own with the same inputs and outputs as `ask` (a folder in <home>/custom/recipes/)"),
         click.option("--max-calls", type=int, default=4, show_default=True,
                      help="the most model calls for this question (a full run uses 3)"))
    _cmd(cli, "search", cmd_search, "keyword (default) or --semantic search over the built graph",
         click.argument("query"),
         click.option("--semantic", is_flag=True, help="rank by meaning: ollama or sentence-transformers embeddings, else TF-IDF"),
         click.option("--backend", default="auto", show_default=True, type=click.Choice(["auto", "ollama", "sbert", "tfidf"])),
         click.option("--limit", type=int, default=15, show_default=True),
         click.option("--domain"), click.option("--project"), click.option("--kind"), _GRAPH)
    _cmd(cli, "show", cmd_show, "one node: attributes and its links",
         click.argument("node"), click.option("--all", "all", is_flag=True, help="include symbol and external neighbours"),
         click.option("--graph"))
    _cmd(cli, "status", cmd_status, "summary of the last built graph", click.option("--graph"))
    _cmd(cli, "ui", cmd_ui, "open the web app to review and search the graph",
         click.option("--framework", type=click.Choice(["streamlit"]), default="streamlit", show_default=True,
                      help="UI framework (only streamlit so far)"),
         _GRAPH, click.option("--port", type=int, default=8501, show_default=True),
         click.option("--no-browser", is_flag=True))
    _cmd(cli, "viz", cmd_viz, "draw the graph as a file you can open: cytoscape (default), graphviz, mermaid, ascii, pyvis, graphify",
         click.option("--engine", default="cytoscape", show_default=True,
                      type=click.Choice(["cytoscape", "graphviz", "mermaid", "ascii", "pyvis", "graphify"]),
                      help="drawing engine (cytoscape: interactive, bundled, works offline)"),
         click.option("--list-engines", is_flag=True, help="show the engines and whether each is ready"),
         click.option("--domain"), click.option("--project"), click.option("--kind"), click.option("--stage"),
         click.option("--node", help="draw this node (id or exact label) and its neighbourhood"),
         click.option("--hops", type=int, default=2, show_default=True, help="neighbourhood radius for --node"),
         click.option("--all", "all", is_flag=True, help="include symbol, external and rationale nodes (large)"),
         click.option("--hubs", is_flag=True, help="keep the in_stage / belongs_to edges to stage and project hubs"),
         click.option("--max-nodes", type=int, default=400, show_default=True, help="keep the best-connected N nodes"),
         click.option("-o", "--out", help="output file (default <home>/out/graph-<engine>.html)"),
         click.option("--no-open", is_flag=True, help="write the file but do not open a browser"),
         _GRAPH)
