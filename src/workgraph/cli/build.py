"""Commands that build the graph from a workspace: build, gaps, open, and `utils clones`."""
from __future__ import annotations

import json
from itertools import groupby
from pathlib import Path

import networkx as nx

from .. import domains, paths
from ..analyze import find_gaps
from ..pipeline import stage_summary
from ..refs import domain_summary
from ._common import _build, _cmd, _workspace_options


def cmd_build(args) -> None:
    from ..tracking import init_home
    init_home()      # a build writes into the home folder, so make sure all of it exists, database included
    ws, M, communities, warnings = _build(args, final=False)
    print(f"{M.number_of_nodes()} nodes, {M.number_of_edges()} edges, {len(communities)} communities")
    for dom, stages in stage_summary(M).items():
        print(f"[{dom}]")
        for s in ws.areas[dom].stages:
            print(f"  {s:<12} {stages.get(s, {})}")
    counts = domain_summary(M)
    if len(counts) > 1:
        print("domains: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    clones = M.graph.get("clones", [])
    if clones:
        print(f"cross-project: {sum(g['identical'] for g in clones)} identical, "
              f"{sum(not g['identical'] for g in clones)} variant files (see `clones`)")
    for w in warnings:
        print(f"warning: {w}")
    out = Path(args.out) if args.out else paths.out_dir()
    out.mkdir(parents=True, exist_ok=True)
    with args.progress.phase("writing graph.json", "write graph"):
        (out / "graph.json").write_text(json.dumps(nx.node_link_data(M, edges="edges"), default=str), encoding="utf-8")
    print(f"wrote {out / 'graph.json'}")
    with args.progress.phase("writing domain partitions", "write domains"):
        print(f"wrote {domains.write_partitions(M, out / 'domains')}")
    if args.progress.enabled:
        print(args.progress.table())          # where the time went


def cmd_clones(args) -> None:
    ws, M, _, _ = _build(args)
    groups = M.graph.get("clones", [])
    same = [g for g in groups if g["identical"]]
    print(f"{len(same)} identical and {len(groups) - len(same)} variant files shared across projects")
    for g in groups:
        print(f"  {'=' if g['identical'] else '~'} {g['path']}  ({', '.join(g['projects'])})")


def cmd_open(args) -> None:
    """Open work items extracted by the LLM pass, grouped by source document."""
    ws, M, _, _ = _build(args)
    items = [d for _, d in M.nodes(data=True) if d.get("origin") == "llm" and d.get("status") == "open"]
    if not items:
        print("no open items (run with --semantic to extract them from planning docs)")
    for src, group in groupby(sorted(items, key=lambda d: (d["project"], d["source_file"])),
                              key=lambda d: (d["project"], d["source_file"])):
        group = list(group)
        print(f"\n{src[0]}:{src[1]} ({len(group)} open)")
        for d in group:
            print(f"  - [{d['kind']}/{','.join(d['stages'])}] {d['label']}")


def cmd_gaps(args) -> None:
    ws, M, _, warnings = _build(args)
    gaps = find_gaps(M, ws)
    for msg, items in groupby(gaps, key=lambda g: (g["area"], g["message"])):
        items = list(items)
        print(f"\n[{msg[0]}] {msg[1]} ({len(items)})")
        for g in items:
            print(f"  - {g['label']}  ({g['project']}:{g['source_file']})")
    if warnings:
        print(f"\n[warnings] ({len(warnings)})")
        for w in warnings:
            print(f"  - {w}")
    print(f"\n{len(gaps)} gaps, {len(warnings)} warnings")


def register(cli, utils) -> None:
    """Add this module's commands to the top-level group and to `utils`."""
    _cmd(utils, "clones", cmd_clones, "files shared across projects", *_workspace_options())
    _cmd(cli, "build", cmd_build, "build the graph", *_workspace_options())
    _cmd(cli, "gaps", cmd_gaps, "report gaps per area rules", *_workspace_options())
    _cmd(cli, "open", cmd_open, "open work items from planning docs (use with --semantic)", *_workspace_options())
