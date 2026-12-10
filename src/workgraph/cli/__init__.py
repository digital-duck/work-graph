"""The workgraph command line (entry point `workgraph.cli:main`).

Command groups, one module each (`cmd_*` functions take one `args` object; `register` adds them to the click groups):
  build.py    build, gaps, open, `utils clones`        (they build the graph from a workspace)
  explore.py  ask, search, show, status, ui, viz, `utils context`   (they read the built graph)
  tools.py    `utils` areas, check, convert, doctor, domains, migrate, show-llm, validate-pack
  home.py     init, track, import-claude, dump, load, sync, hook, `utils claude-setup`   (this machine and Claude Code)
  _common.py  workspace resolution, the build step, `_cmd` / `_bind` and the shared options
"""
from __future__ import annotations

import click
from zinet.click_helpers import HELP_OPTION_NAMES, FullHelpGroup, version_option

from . import build, explore, home, tools
from ._common import _cmd  # noqa: F401  (kept importable from workgraph.cli)
from .tools import cmd_validate_pack  # noqa: F401  (tests call it directly)


def _graphify_version() -> str:
    import importlib.metadata as md
    try:
        return md.version("graphifyy")
    except md.PackageNotFoundError:
        return ""


@click.group(
    cls=FullHelpGroup, name="workgraph",
    context_settings={"help_option_names": HELP_OPTION_NAMES, "max_content_width": 100},
    help="A knowledge layer beside Claude Code. workgraph turns your projects, their lifecycle, products, "
         "teams and processes into one searchable graph, and gives your Claude Code sessions a memory of it.\n\n"
         f"Built on graphify {_graphify_version()} (https://github.com/Graphify-Labs/graphify, PyPI: graphifyy), "
         "which supplies code and document extraction, clustering and graph export.",
    epilog="Run `workgraph COMMAND -h` for the options of one command. Guides: docs/GUIDE in the repository.")
@version_option("workgraph", "workgraph")
def cli() -> None:
    pass


@cli.group("utils", cls=FullHelpGroup,
           short_help="helper commands (areas, check, claude-setup, clones, context, convert, doctor, domains, migrate, show-llm, validate-pack)",
           help="Helper commands: diagnostics, validation, conversion and setup.")
def utils() -> None:
    pass


for _module in (tools, build, explore, home):
    _module.register(cli, utils)


def main(argv: list[str] | None = None) -> None:
    """Run the command line. Returns on success; raises SystemExit on failure (so tests can call it with an argv)."""
    try:
        code = cli.main(args=argv, prog_name="workgraph", standalone_mode=False)
    except click.ClickException as e:           # usage errors: message on stderr, exit 2
        e.show()
        raise SystemExit(e.exit_code)
    except click.Abort:
        raise SystemExit("Aborted!")
    if isinstance(code, int) and code:
        raise SystemExit(code)
