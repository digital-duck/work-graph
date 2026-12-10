"""The `utils` group: areas, check, convert, doctor, domains, migrate, show-llm, validate-pack."""
from __future__ import annotations

from pathlib import Path

import click

from .. import domains, paths
from ..area import Area, available_areas, custom_area_files, validate_pack
from ..llm import BILLING, check_backend, resolve_backend
from ..pipeline import build_workspace
from ..refs import assign_uids, load_domains, missing_uids, stale_notes
from ._common import _ADAPTER, _AREA_SRC, _CONFIG, _SRC, _cmd, _workspace


def cmd_areas(args) -> None:
    for name in available_areas():
        d = Area.load(name)
        mark = "  (custom)" if name in custom_area_files() else ""
        print(f"{name:<11} {d.label}: " + " → ".join(d.stages) + mark)


def cmd_migrate(args) -> None:
    """Rewrite a home folder and workspace files from the words of 0.2.x to those of 0.3.0 (see migrate.py)."""
    from ..migrate import migrate
    done = migrate([Path(c) for c in args.config or []], dry=args.dry_run)
    for line in done:
        print(("would do: " if args.dry_run else "") + line)
    print(f"{'nothing to migrate' if not done else ('%d change(s) %s' % (len(done), 'found (dry run)' if args.dry_run else 'made'))}")


def cmd_domains(args) -> None:
    """Print the domain map: coarsest domain first, its dependencies, and the counts of the last build."""
    G = domains.domain_map()
    out = Path(args.out) if args.out else None
    meta = domains.load_meta(out) if domains.available(out) else None
    counts = {x["id"]: x for x in meta["domains"]} if meta else {}
    print("domains, coarsest first (rank 0 = finest):")
    for n in domains.by_coarseness(G):
        c = counts.get(n)
        print(f"  {n:<9} rank {G.nodes[n]['rank']}" + (f"   {c['nodes']} nodes, {c['edges']} edges" if c else ""))
    print("dependencies (source points at the coarser target):")
    deps = {(x["source"], x["target"], x["relation"]): x["edges"] for x in meta["dependencies"]} if meta else {}
    for u, v, d in G.edges(data=True):
        for r in d["relations"]:
            n = deps.get((u, v, r))
            print(f"  {u} -{r}-> {v}" + (f"   {n} edges" if n is not None else ""))
    if meta and meta["undeclared"]:
        print("cross-domain edges outside the declared dependencies (informational):")
        for x in meta["undeclared"]:
            print(f"  {x['source']} -{x['relation']}-> {x['target']}   {x['edges']} edges")
    if not meta:
        print("(no build found: run `workgraph build` to see counts)")


def cmd_validate_pack(args) -> None:
    """Check area packs (files or names) and list every problem; exit 1 if any pack has one."""
    bad = 0
    for pack in args.pack:
        errs = validate_pack(pack)
        if errs:
            bad += 1
            print(f"[!!] {pack}: {len(errs)} problem(s)")
            for e in errs:
                print(f"     - {e}")
        else:
            print(f"[ok] {pack}")
    if bad:
        raise SystemExit(1)


def cmd_llm(args) -> None:
    """Show which backend each project's LLM processors will use, and whether it looks ready."""
    ws = _workspace(args)
    for p in ws.projects:
        for proc in p.area.processors:
            if proc.use in ("llm", "llm_items"):
                b = resolve_backend(None, p.backend, proc.backend)
                print(f"{p.name}/{proc.name} ({proc.use}) -> {b}   billing: {BILLING.get(b, 'see provider')}")
                for name, ok, detail in check_backend(b):
                    print(f"    [{'ok' if ok else '!!'}] {name}" + (f": {detail}" if detail else ""))


def cmd_doctor(args) -> None:
    """Where is this running, and is it the environment you meant? Catches installs into conda base."""
    import importlib.metadata as md
    import sys
    from pathlib import Path

    import graphify

    prefix = Path(sys.prefix)
    in_env = sys.prefix != getattr(sys, "base_prefix", sys.prefix) or "envs" in prefix.parts
    base_like = "conda" in str(prefix).lower() and "envs" not in prefix.parts and sys.prefix == sys.base_prefix
    gpath = Path(graphify.__file__).resolve().parent
    editable = "site-packages" not in gpath.parts
    try:
        import graspologic  # noqa: F401
        cluster = "Leiden (graspologic)"
    except ImportError:
        cluster = "Louvain fallback (install the `leiden` extra for Leiden)"
    rows = [
        ("python", f"{sys.version.split()[0]} at {sys.executable}" + ("" if sys.version_info >= (3, 11) else " (workgraph needs 3.11 or newer)"),
         sys.version_info >= (3, 11)),
        ("environment", str(prefix), not base_like),
        ("graphify", f"{md.version('graphifyy')} ({'editable fork at ' + str(gpath.parent) if editable else 'PyPI release'})", True),
        ("workgraph", md.version("workgraph"), True),
        ("clustering", cluster, True),
        ("default LLM backend", resolve_backend(None), True),
    ]
    for name, value, ok in rows:
        print(f"[{'ok' if ok else '!!'}] {name:<20} {value}")
    if base_like:
        print("\nThis looks like your conda *base* environment. Create and activate a dedicated one "
              "(docs/GUIDE/SETUP.md, section 3) so installs do not change base packages.")
    elif not in_env:
        print("\nNot inside a virtual or conda environment.")


def cmd_check(args) -> None:
    """Validate the domain files and every cross-graph reference; report renames, stale YAML, missing uids."""
    from ..store import Store
    ws = _workspace(args)
    if not ws.graphs_dir:
        raise SystemExit("workgraph: no graphs directory (add `graphs: <dir>` to the workspace file)")
    if args.assign_uids:
        print(f"assigned {assign_uids(ws.graphs_dir)} uids")
    with Store(paths.store_path()) as store:
        docs, errors = load_domains(ws.graphs_dir)
        for name, doc in docs.items():
            store.remember_ids(doc["domain"], doc["nodes"])
        M, _, warnings = build_workspace(ws)
        merge_problems = [w for w in warnings if w.split(":")[0].endswith(".json")]
        notes = stale_notes(ws.graphs_dir, store) + missing_uids(docs)
    problems = errors + [w for w in merge_problems if w not in errors]
    for p in problems:
        print(f"error: {p}")
    for n in dict.fromkeys(notes):
        print(f"note: {n}")
    print(f"{len(docs)} domain files, {sum(len(d['nodes']) for d in docs.values())} nodes, "
          f"{sum(len(d['edges']) for d in docs.values())} edges; {len(problems)} errors, {len(set(notes))} notes")
    if problems:
        raise SystemExit(1)


def cmd_convert(args) -> None:
    """JSON <-> YAML for a domain file; YAML comments are saved in, and restored from, the SQLite store."""
    from ..convert import json_to_yaml, yaml_to_json
    from ..store import Store
    src = Path(args.file)
    if src.suffix not in (".json", ".yaml", ".yml"):
        raise SystemExit("workgraph: convert takes a .json or .yaml file")
    to_json = src.suffix != ".json"
    dst = Path(args.out) if args.out else src.with_suffix(".json" if to_json else ".yaml")
    with Store(args.db or paths.store_path()) as store:
        info = (yaml_to_json if to_json else json_to_yaml)(src, dst, store)
    msg = f"wrote {dst} ({info['comments']} comments saved)" if to_json else \
        f"wrote {dst} ({info['comments']} comments restored" + (f", {info['orphans']} orphaned" if info["orphans"] else "") + ")"
    print(msg)


def register(cli, utils) -> None:
    """Add the commands of the `utils` group (the top-level group is unused here)."""
    _cmd(utils, "areas", cmd_areas, "list area packs")
    _cmd(utils, "check", cmd_check, "validate domain files and cross-graph references", _CONFIG,
         click.option("--assign-uids", is_flag=True, help="write a uid into domain nodes that lack one"))
    _cmd(utils, "convert", cmd_convert, "convert a domain file between JSON and YAML, keeping YAML comments",
         click.argument("file"), click.option("-o", "--out"),
         click.option("--db", help="comment store (default: <home>/workgraph.sqlite3)"))
    _cmd(utils, "doctor", cmd_doctor, "show python/environment/graphify details and warn about conda base")
    _cmd(utils, "domains", cmd_domains, "show the domain map (domains as nodes, dependencies as edges) and build counts",
         click.option("-o", "--out", help="domain partitions folder (default: <home>/out/domains)"))
    _cmd(utils, "migrate", cmd_migrate, "rewrite the home folder and workspace files from the 0.2.x words (domain -> area, layer -> domain)",
         click.option("-c", "--config", multiple=True,
                      help="another workspace file to rewrite (the default workspace is always included); repeatable"),
         click.option("--dry-run", is_flag=True, help="only say what would change"))
    _cmd(utils, "show-llm", cmd_llm, "show the resolved LLM backend per processor and check readiness",
         _CONFIG, _ADAPTER, _SRC, _AREA_SRC)
    _cmd(utils, "validate-pack", cmd_validate_pack, "check area packs (files or names) and list every problem",
         click.argument("pack", nargs=-1, required=True))
