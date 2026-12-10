"""Commands about this machine and Claude Code: init, track, import-claude, dump, load, sync, hook, `utils claude-setup`."""
from __future__ import annotations

from pathlib import Path

import click

from .. import paths
from ._common import _WITH_PARTS, _cmd


def cmd_init(args) -> None:
    from ..tracking import init_home
    h = init_home()
    print(f"workgraph home: {h}")
    for name in ("workspace.yaml", "workgraph.sqlite3", "custom/ (your domain files go in custom/graphs/)", "out/", "cache/",
                 "src/ (created on first --src URL)"):
        print(f"  {name}")


def cmd_track(args) -> None:
    from ..tracking import track_project
    added = track_project(args.path, args.name, args.area)
    print(f"{'tracking' if added else 'already tracking'} {Path(args.path).resolve()} in {paths.default_workspace()}")


def cmd_import_claude(args) -> None:
    """Backfill from Claude Code: track the projects it has worked in and load session metadata."""
    from .. import claude_import as ci
    from ..claude_code import _project_name
    from ..store import Store
    from ..tracking import track_project
    root = Path(args.projects_dir).expanduser() if args.projects_dir else ci.claude_dir() / "projects"
    if not root.is_dir():
        raise SystemExit(f"workgraph: no Claude Code projects folder at {root}")
    ws_file = paths.default_workspace()
    import yaml
    tracked = set()
    if ws_file.exists():
        for p in (yaml.safe_load(ws_file.read_text()) or {}).get("projects") or []:
            if p.get("path"):
                tracked.add((ws_file.parent / str(p["path"])).resolve())
    found = ci.plan(ci.scan(root), tracked, args.include_nested)
    print(f"{len(found)} Claude Code project folders in {root}\n")
    for f in found:
        shown = str(f.path) if f.path else f"({f.slug})"
        print(f"  {f.action:<46} {shown}   [{f.memory_files} memory, {len(f.sessions)} sessions]")
    todo = sum(1 for f in found if f.action == "track")
    if not args.apply:
        print(f"\ndry run: nothing changed. `--apply` would track {todo} folders and import session metadata"
              f"{' with titles' if args.with_titles else ''}. Memory files are read at build time for tracked folders.")
        return
    with Store(paths.store_path()) as store:
        done = ci.import_claude(store, found, with_titles=args.with_titles, track=track_project)
    print(f"\ntracked {done['tracked']} folders, imported {done['sessions']} sessions. Run `workgraph build` to ingest them.")


def _sync_store():
    from ..store import Store
    return Store(paths.store_path())


def _print_report(rep: dict) -> None:
    for k, v in rep.items():
        if v not in ([], 0, None, {}):
            print(f"  {k}: {', '.join(v) if isinstance(v, list) else v}")


def cmd_dump(args) -> None:
    from .. import syncing
    parts = syncing.parse_parts(args.with_parts)
    with _sync_store() as store:
        counts = syncing.export_archive(Path(args.out), parts, store)
    print(f"wrote {args.out}  (parts: {', '.join(sorted(parts))})")
    _print_report(counts)
    print("The archive holds your authored graph data as text, never the database. Treat it as private.")


def cmd_load(args) -> None:
    from .. import syncing
    with _sync_store() as store:
        rep = syncing.import_archive(Path(args.file), store)
    print(f"imported {args.file}")
    _print_report(rep)
    if rep.get("unresolved"):
        print("projects with no folder on this machine: " + ", ".join(rep["unresolved"])
              + "\n  bind each with `workgraph track <folder>`, or clone them with `workgraph sync pull --clone-missing`")


def cmd_sync(args) -> None:
    from .. import syncing
    if args.action == "init":
        if not args.url:
            raise SystemExit("workgraph: sync init needs the URL of a private git repository")
        status = syncing.sync_init(args.url, syncing.parse_parts(args.with_parts), args.confirm_private)
        print(f"sync repository ready in {paths.sync_dir()}: {args.url} ({status})\n"
              f"parts: {', '.join(sorted(syncing.parse_parts(args.with_parts)))}. The database is never inside it.")
    elif args.action == "status":
        st = syncing.sync_status()
        print(f"remote: {st['remote']}\nparts:  {', '.join(st['parts'])}")
        print(f"ahead {st['ahead']}, behind {st['behind']}" if st["ahead"] is not None else "remote not reachable")
        print(f"uncommitted: {len(st['uncommitted'])}")
    else:
        with _sync_store() as store:
            if args.action == "push":
                res = syncing.sync_push(store, args.message)
                print("pushed" if res["pushed"] else "nothing to push")
                _print_report(res["counts"])
            else:
                rep = syncing.sync_pull(store, args.clone_missing)
                print("pulled")
                _print_report(rep)
                if rep.get("unresolved"):
                    print("projects with no folder here: " + ", ".join(rep["unresolved"])
                          + "\n  `workgraph track <folder>` binds one, `workgraph sync pull --clone-missing` clones them")


def cmd_hook(args) -> None:
    import sys
    from ..claude_code import handle
    text = handle(args.event, sys.stdin.read())
    if text:
        print(text)


def cmd_claude_setup(args) -> None:
    import json
    from ..claude_code import hook_settings, install_command, install_hooks
    if not args.write:
        print("Plain settings (hooks + the /workgraph command). Add this to ~/.claude/settings.json,\n"
              "or run `workgraph utils claude-setup --write` to merge it and install the command.\n"
              "(A plugin version exists in plugin/ but is not published yet; try it with `claude --plugin-dir <repo>/plugin`.\n"
              "Use the plugin or these settings, not both.)\n")
        print(json.dumps(hook_settings(), indent=2))
        return
    path = Path(args.settings).expanduser()
    added = install_hooks(path)
    print(f"added hooks {added} to {path}" if added else f"hooks already present in {path}")
    cmd = install_command(path.parent / "commands")
    print(f"installed /workgraph at {path.parent / 'commands' / 'workgraph.md'}" if cmd else "/workgraph command already present")


def register(cli, utils) -> None:
    """Add this module's commands to the top-level group and to `utils`."""
    _cmd(utils, "claude-setup", cmd_claude_setup, "show, or with --write install, the Claude Code hooks that feed workgraph",
         click.option("--write", is_flag=True, help="merge the hooks into the user-level Claude Code settings"),
         click.option("--settings", default="~/.claude/settings.json", show_default=True))
    _cmd(cli, "dump", cmd_dump, "pack your authored graph data into a tar.gz (for a USB stick), without the database",
         click.option("-o", "--out", required=True, help="e.g. workgraph.tar.gz"), _WITH_PARTS)
    _cmd(cli, "hook", cmd_hook, "", click.argument("event", type=click.Choice(["session-start", "session-end"])),
         hidden=True)       # Claude Code hooks call it, so the name must stay; it is not for people
    _cmd(cli, "import-claude", cmd_import_claude, "backfill from Claude Code: track its projects, load session metadata",
         click.option("--apply", is_flag=True, help="do it (the default is a dry run that only prints the plan)"),
         click.option("--with-titles", is_flag=True, help="keep Claude's one-line session titles"),
         click.option("--include-nested", is_flag=True, help="also track folders that sit inside another project"),
         click.option("--projects-dir", help="default: ~/.claude/projects"))
    _cmd(cli, "init", cmd_init, "create the workgraph home folder and a starter workspace")
    _cmd(cli, "load", cmd_load, "merge a workgraph tar.gz into this machine", click.argument("file"))
    _cmd(cli, "sync", cmd_sync, "share your workgraph between machines through a PRIVATE git repository",
         click.argument("action", type=click.Choice(["init", "push", "pull", "status"])),
         click.argument("url", required=False),
         _WITH_PARTS,
         click.option("--confirm-private", is_flag=True, help="init: you checked that the repository is private"),
         click.option("--clone-missing", is_flag=True, help="pull: clone projects that have no folder here"),
         click.option("-m", "--message", help="push: commit message"))
    _cmd(cli, "track", cmd_track, "add a project folder to the default workspace",
         click.argument("path", default="."), click.option("--name"), click.option("--area"))
