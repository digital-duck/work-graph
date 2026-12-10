"""Shared by every command module: workspace resolution, the build step, the click helpers and the shared options."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import click

from .. import paths
from ..area import Workspace
from ..llm import resolve_backend
from ..pipeline import build_workspace
from ..progress import NullProgress, Progress
from ..sources import workspace_from_sources


def _workspace(args) -> Workspace:
    """--src paths/URLs, else -c FILE, else ./workspace.yaml, else the default workspace in the work-graph home.
    A relative -c that is not in the current folder is also looked for in the home folder, so `-c workspace.yaml`
    finds the default workspace from anywhere."""
    if getattr(args, "src", None):
        if args.config:
            raise ValueError("use either --src or -c, not both")
        return workspace_from_sources(args.src, args.area)
    if args.config:
        cfg = Path(args.config)
        if not cfg.exists() and not cfg.is_absolute() and (paths.home() / cfg).exists():
            cfg = paths.home() / cfg
        where = f"{args.config!r} (looked in the current folder and in {paths.home()})"
    else:
        cfg = Path("workspace.yaml") if Path("workspace.yaml").exists() else paths.default_workspace()
        where = str(cfg)
    if not cfg.exists():
        raise FileNotFoundError(f"no workspace file {where}: pass -c FILE (the examples have one: examples/workspace.yaml) "
                                f"or --src PATH_OR_URL, or run `workgraph init` and `workgraph track <path>`")
    ws = Workspace.load(cfg)
    if not ws.projects:
        why = (f"its projects have no folder on this machine yet ({', '.join(ws.unresolved)}): "
               f"`workgraph track <folder>` binds one, `workgraph sync pull --clone-missing` clones them") if ws.unresolved \
            else "it lists no projects yet: `workgraph track <folder>` adds one, or use --src PATH_OR_URL"
        raise ValueError(f"nothing to build in {cfg}: {why}")
    return ws


def _build(args, final: bool = True):
    """Build the graph with progress on stderr. `final=False` leaves the closing timing to the caller (`build`)."""
    ws = _workspace(args)
    quiet = getattr(args, "quiet", False) or os.environ.get("WORKGRAPH_QUIET")
    args.progress = NullProgress() if quiet else Progress()
    M, communities, warnings = build_workspace(ws, semantic=args.semantic, progress=args.progress)
    if final:
        args.progress.finish_line()
    return ws, M, communities, warnings

# ---- the click command line -------------------------------------------------------------------------------
# Each `cmd_*` above takes one `args` object (attributes named after the options), so tests and other code can call
# them directly. `_cmd` wraps one in a click command: click parses, `_bind` hands the parsed values over as a namespace.

_CONFIG = click.option("-c", "--config", help="workspace file (default: ./workspace.yaml, else <home>/workspace.yaml)")
_ADAPTER = click.option("--adapter", help="LLM backend, e.g. cc_cli (subscription) or bedrock; overrides config")
_SRC = click.option("--src", multiple=True, metavar="URL_OR_PATH",
                    help="build from a local folder or a git URL instead of a workspace file (repeatable)")
_AREA_SRC = click.option("--area", default="develop", show_default=True, help="area pack for --src projects")
_GRAPH = click.option("--graph", help="graph file (default: <home>/out/graph.json)")
_WITH_PARTS = click.option("--with", "with_parts", help="extra parts, comma separated: org, sessions, llm-cache")


def _bind(fn):
    """A click callback that runs `fn(args)`: options become attributes of `args`, errors become `workgraph: message`."""
    def callback(**kw):
        args = SimpleNamespace(**{k: list(v) if isinstance(v, tuple) else v for k, v in kw.items()})
        if getattr(args, "adapter", None):
            try:
                resolve_backend(args.adapter)                   # fail fast on a typo
            except ValueError as e:
                raise SystemExit(f"workgraph: {e}")
            os.environ["WORKGRAPH_BACKEND"] = args.adapter     # same effect as exporting it
        try:
            fn(args)
        except (ValueError, RuntimeError, FileNotFoundError) as e:   # SyncError is a RuntimeError
            raise SystemExit(f"workgraph: {e}")
    callback.__name__, callback.__doc__ = fn.__name__, fn.__doc__
    return callback


def _cmd(group, name, fn, short_help, *params, hidden=False):
    """Register `fn` as the command `name` of `group`; `params` are click.option / click.argument, in help order."""
    callback = _bind(fn)
    for p in reversed(params):
        callback = p(callback)
    return group.command(name, short_help=short_help, hidden=hidden)(callback)


def _workspace_options(*extra):
    """The options of every command that builds from a workspace: build, gaps, open and `utils clones`."""
    return (_CONFIG, _ADAPTER, click.option("--semantic", is_flag=True, help="also run LLM processors (needs a backend/API key)"),
            _SRC, _AREA_SRC, click.option("-o", "--out", help="output folder (default: <home>/out)"),
            click.option("-q", "--quiet", is_flag=True, help="no progress or timing output"), *extra)
