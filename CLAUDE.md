# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`workgraph` is a thin layer over [graphify](https://github.com/Graphify-Labs/graphify) (PyPI package `graphifyy`, used as a library) that builds a NetworkX knowledge graph of the software lifecycle and surrounding knowledge. Behavior is adapted per **area pack** (YAML). Early hackathon prototype; see README.md for vision and roadmap (README's "planned" markers can lag the code: `ask` and `viz` exist now).

## Commands

```bash
conda create -n graf python=3.11 pip -y && conda activate graf   # dedicated env; always use `python -m pip`
python -m pip install -e ".[dev]"      # extras: dev, bedrock, leiden, mcp, viz (pyvis). streamlit, dd-llm, graflang and dd-embed[sentence-transformers,ollama] (PyTorch) are default dependencies
workgraph utils doctor                      # warns [!!] if running in conda base

python -m pytest                       # all tests (tests/)
python -m pytest tests/test_pipeline.py::test_name   # single test

workgraph utils areas
workgraph gaps --src <path-or-git-url>              # ad-hoc: no workspace file needed (URLs are shallow-cloned into <home>/src)
workgraph init / track <path>                       # home folder + default workspace; `claude-setup` installs the Claude Code hooks
workgraph status / search "text" [--semantic] / show NODE / ui / viz [--engine E]   # query the built graph
workgraph build -c examples/workspace.yaml          # writes <home>/out/graph.json (home = ~/workgraph or $WORKGRAPH_HOME)
workgraph gaps  -c examples/workspace.yaml
workgraph utils clones -c examples/workspace.yaml
workgraph utils check -c examples/workspace.yaml          # domain files + cross-graph references (helper commands live under `utils`; `llm` is `utils show-llm`; export/import are `dump`/`load`)
workgraph utils convert examples/graphs/org.json          # JSON <-> YAML via the comment store
workgraph utils domains                                    # the domain map (domains as nodes) with the last build's counts
workgraph utils validate-pack develop ./my-pack.yaml         # every problem in an area pack, exit 1 if any
workgraph open --semantic --adapter cc_cli -c examples/acme-shop/workspace.yaml   # LLM work items
workgraph utils show-llm -c workspace.yaml       # resolved backend / billing / readiness per processor
```

No linter is configured. LLM processors only run with `--semantic`; the structural build needs no LLM.

## Architecture

Pipeline (`src/workgraph/pipeline.py::build_workspace`): for each project in a `Workspace` → `processors.run_processors` (per artifact type) → tag nodes with stages (`_tag`) → resolve cross-references (`_resolve_refs`) → `links.cross_project_links` → `derive_flow_edges` → graphify `build`/`cluster`. Clustering/analysis run on `knowledge_nodes()` only, since stage/project hub nodes would skew it.

- **Area packs** (`src/workgraph/areas/{develop,research,publish}.yaml`, loaded by `area.py`) have two halves: *vocabulary* (`stages`, `flow_relations`, `expectations` for gap rules, path `classifiers` → stage tags, `ignore`) and *processing* (artifact type → processor + LLM backend). Adding an area = adding a YAML file (packaged via `package-data`). A workspace can mix areas per project. `develop` is the product lifecycle `idea -> spec -> design -> build -> test -> release -> operate` for software, hardware or both; it replaced the packs `sdlc` and `design`, and `publishing` became `publish` (areas are named with a verb); the old names still load them (`area.LEGACY_AREAS`, with a warning; `utils migrate` rewrites `area: sdlc|design` and `process:sdlc|design`).
- **Workspace files** (`workspace.yaml`, see `examples/`) list projects, each with an area, optional `backend:` and `ignore:`.
- **Architecture graphs** (`processors.py::p_arch`, listed as `use: arch` by the `develop` pack): the design step of a hardware-and-software product. The `arch` processor reads `*.arch.yaml` (plain YAML; schema and tools are GraphLang's: `graf util arch2mmd | mmd2arch | arch-drift`) into an `architecture` node, a `component` node per graph node (doc_id = its id, so code says `# implements: <id>`; keep ids unique across arch files) and `contains` / `requires` / `optional` / `network` edges; the graph's own rule violations become warnings when GraphLang is importable. Gap rules: a component with no build artifact or no test. If it stabilises it becomes a `design-graph` app.
- **GraphLang files** (`processors.py::p_graflang`, listed as `use: graflang` by the `develop` and `research` packs, plain YAML, no GraphLang runtime): nodes `recipe`/`part` (doc_id = project-relative path, because a doc_id beats the path slot that graphify's own `file` node holds), `bindings` (label is `NAME (bindings)`: a label equal to the file name is merged away), `error_code`, `policy`, `procedure`; refs `uses`, `reads_prompt`, `runs`, `may_add`, `governed_by`, `runs_procedure`, `raises`, `binds`, INFERRED `verifies` from tests. `area.PROCESSOR_RELATIONS` are the relations a gap rule may `need` besides the flow relations. Targets in folders the walk ignores are skipped, not warned.
- **Embeddings** (`query.py`): `semantic_search` tries `ollama`, then `sbert`, then TF-IDF (`auto`); the first two are dd-embed adapters (`_adapter`; `adapter.ready()` says why one is skipped; `WORKGRAPH_EMBED_MODEL`, `OLLAMA_HOST`, `WORKGRAPH_EMBED_DEVICE`). The vector cache stays workgraph's own: JSON under `<home>/cache/embeddings`, keyed by a content hash and safe to sync; dd-embed's cache is a pickle keyed by the full text, so it is not used.
- **Ask** (`cli/explore.py::cmd_ask`, recipe `recipes/ask/`): keywords (model) -> `tools/ask_tool.py context` (program: `query.keyword_search`, optional `semantic_search`, neighbours, edges among them) -> answer citing `[node id]` (model) -> `verify` (program: every cited id must be in the facts given; one repair) -> report `grounded`/`ungrounded`/`empty`. The model never decides the status. `recipes.Recipe` runs it through GraphLang's `graphlang.recipes.Recipe` (shared with app-graph), which runs a recipe's `python3` as this interpreter, so the tool can import workgraph.
- **Processors** (`processors.py`): `ast` (tree-sitter via graphify), `frontmatter`, `annotations` (`# verifies: REQ-1`), `llm`, `llm_items` (runs the GraphLang recipe `recipes/extract_items/` through `recipes.Recipe`; model calls go through `llm.complete`; a processor's `prompt:`/`recipe:` or files in `<home>/custom/{prompts,recipes}/` override it; `WORKGRAPH_LLM_ITEMS=python` selects the old in-code path until it is removed). Relation names in frontmatter/annotations come from the pack's `flow_relations`; a test importing a code file yields an `INFERRED` `verifies` edge derived from those rules, not hardcoded. File walking honors `.gitignore`, `.graphifyignore`, the pack's `ignore`, and the project's `ignore`; symlinks leaving the project root are skipped.
- **Graph model**: process nodes (`stage:<area>:<id>`, `project:<name>` nodes) plus knowledge nodes. Nodes carry `kind`, `project`, and `stages` (a *list* of tags validated against the pack). Edges carry `relation` and `confidence` (`EXTRACTED` / `INFERRED` / `AMBIGUOUS`). LLM-extracted items are `origin: llm`, `INFERRED`, and skipped by gap rules unless `include_llm`.
- **LLM seam** (`llm.py`, the only code that calls a model: every backend is a dd-llm adapter via `get_adapter`; `cc_cli`/`claude-cli` -> `claude_cli`, `claude` -> `anthropic`): backend resolution order is explicit arg → `WORKGRAPH_BACKEND` env → project `backend:` → processor `backend:` in pack → default `cc_cli`. dd-llm's `claude_cli` deliberately strips `ANTHROPIC_API_KEY`/Bedrock/etc. env vars so it never bills the API (fix billing or launch behaviour in dd-llm, shared with GraphLang and SPL.py, not here). Env knobs: `WORKGRAPH_MODEL`, `WORKGRAPH_CC_MODEL`, `WORKGRAPH_CC_TIMEOUT`. A `BackendLimitError` (a failure of `error_type` `ModelOverloaded`) stops the LLM pass with a warning rather than failing the build; results are cached by backend + prompt hash.
- `analyze.py::find_gaps` evaluates pack `expectations` as graph queries (plus broken references); `cli/` is the click entry point (`FullHelpGroup` from zinet; each `cmd_*` takes an args namespace, `_cmd` registers it), one module per command group (`build`, `explore`, `tools` = `utils`, `home`; shared helpers in `_common`; each has `register(cli, utils)`, called from `cli/__init__.py`, whose docstring lists the groups) (`workgraph.cli:main`).

`examples/acme-shop` (develop) and `examples/rq-demo` (research) contain deliberate gaps that tests and demos rely on; changing them can break tests, and so does `examples/plant-waterer` (develop: a plant waterer, hardware and software; its README lists the 9 gaps and `tests/test_plant_waterer_demo.py` pins them). So does `examples/senior-watcher` (develop: a home-care watcher built from reused phones; its README lists the 9 gaps and `tests/test_senior_watcher_demo.py` pins them). Each hardware-and-software demo has its own `workspace.yaml` because `examples/workspace.yaml` must keep exactly two areas for the multi-area tests.

**Domains** (design: `docs/DEV/README-design.md`): besides the repo graph, `graphs/*.json` next to the workspace file hold org/product/process domains (`schema.py` validates; ids are `<domain>:<path>`, nodes carry a `uid` used only for rename hints). `refs.merge_domains` runs at the end of `build_workspace`: it adds `process:<area>` nodes from the packs, resolves cross-domain edges (including `/**` sub-graph endpoints) and tags every node with `domain`. JSON is canonical and what the loader reads; YAML is for review. `convert.py` moves between them, saving YAML comments in the database (`workgraph.sqlite3`) (`store.py`) anchored by item id so they are restored on JSON -> YAML.

**Domain map** (`domains.py`, design: `docs/DEV/README-design.md` section 15): the domains themselves are nodes of a small graph derived from `schema.py` (`DOMAIN_KINDS`, `RELATION_RULES`, `BUILD_RELATIONS`); dependencies are edges and `rank` (coarseness, finest 0) is computed, never stored. `build` also writes `<out>/domains/` (`domains.json`, one `<domain>.json` each, `cross.json`), and `domains.load_domain/load_scope/context/below` read only the partitions they need; the Streamlit Domains tab (parent canvas, child canvas) is built on them. Say "domain graph", not "leveled" or "macro/micro". `workgraph utils validate-pack` (`area.validate_pack`) reports every problem in an area pack.

**Home folder** (`paths.py`): all data lives under `$WORKGRAPH_HOME` (default `~/workgraph`): `workspace.yaml`, `custom/` (everything the user authors: `custom/graphs/` domain files and `custom/areas/` packs (looked up by name, override built-ins), with a README; old `<home>/graphs/` is moved there by `init_home`), `workgraph.sqlite3` (the database; top of the home folder, never inside `graphs/` or `sync/`), `sync/` (git tree for `syncing.py`), `out/graph.json`, `cache/` (LLM results and graphify's AST cache, passed as `cache_root` so nothing is written into projects or the cwd), `src/` (URL clones). Workspace resolution: `--src` > `-c` > `./workspace.yaml` > `<home>/workspace.yaml`. Tests redirect the home via an autouse fixture in `tests/conftest.py`.

**Claude Code integration** (`claude_code.py`, `tracking.py`): `workgraph hook session-start|session-end` are Claude Code hook handlers (JSON on stdin). Start tracks the project, logs the session and prints a graph summary that becomes session context; end records changed files and rebuilds in the background. Handlers must never raise or block. `claude-setup --write` merges them into `~/.claude/settings.json`; do not run that without the user asking.

**Search and UI** (`query.py`, `ui/streamlit/app.py`): `query.py` is UI-free (load graph.json, `build_docs`, `keyword_search`, `semantic_search` with ollama / sbert / TF-IDF backends and an embedding cache in `<home>/cache/embeddings`, `neighbors`, `to_dot`, `gaps_for`). The Streamlit app only calls it, and works with both old and new Streamlit (`WIDE` helper). `ui/` tests use `streamlit.testing.v1.AppTest` and need a working numpy/pyarrow, so run them in a clean env.

**Claude Code import** (`claude_import.py`, read-only on `~/.claude`): the `claude_memory` processor turns a project's Claude Code memory files into `memory` nodes; `workgraph import-claude` tracks the projects Claude Code has worked in and loads session metadata into the journal (never message text).

**Sync** (`syncing.py`, `workgraph sync` / `dump` / `load`): a text "sync tree" of what cannot be rebuilt (portable workspace, domain files, the database's comment/uid/session records as JSONL, optionally the LLM cache), committed to a private git repo or packed as tar.gz. The database itself, built graphs, AST/embedding caches and clones are never shared.

**Format version** (`migrate.py`): `graph.json` carries `graph["workgraph_format"]` (`FORMAT`); an older file is refused with a "rebuild" message. `workgraph utils migrate [--dry-run]` upgrades 0.2.x home folders and workspace keys (idempotent); the loader still accepts old keys with a warning for one release.

**Plugin** (`plugin/`; deliberately NOT published: no `.claude-plugin/marketplace.json` in the repo, the draft is `docs/DEV/marketplace.draft.json`; do not add one or advertise `/plugin marketplace add` until the owner says so): hooks plus `commands/workgraph.md`, which must stay identical to `src/workgraph/data/workgraph-command.md` (a test checks). Plugin commands are namespaced (`/workgraph:workgraph`); `claude-setup --write` installs the plain `/workgraph` as a user command. Validate with `claude plugin validate plugin`. Background rebuilds always pass `-c <home>/workspace.yaml`, never the cwd's.

**Visualization** (`viz.py`, design: `docs/DEV/README-vis.md`): `workgraph viz --engine cytoscape|graphviz|mermaid|ascii|pyvis|graphify`. `viz.py` is only a `Style` (`workgraph_style`: colour by domain, circles sized by connections, force layout, dashed INFERRED edges) and `select()` predicates (hides symbols and hub edges, caps nodes); the engines, `select` and Cytoscape.js are the sibling **zinet** library's (`zinet.vis`), shared with GraphLang. Cytoscape.js is inlined into the page, so the default engine works offline; pyvis is the optional `viz` extra. `convert.py` keeps the canonical dump and the store, and uses zinet's comment harvest / attach (`zinet.roundtrip`) with this repo's `nodes` / `edges` layout.

**Progress** (`progress.py`): `build_workspace(..., progress=Progress())` prints per-project and per-phase progress to stderr and collects timings; the default is a no-op `NullProgress`, so library use and tests are silent. `processors.walk_project` must keep passing graphify's `_cache` to `_is_ignored` (without it a scan of a mid-size project takes 30 s instead of 6).

Further docs: `docs/GUIDE/Setup.md` (install, backends, troubleshooting), `docs/GUIDE/User-Guide.md` (workspace files, linking conventions, customizing packs) and `docs/GUIDE/Tutorial.md` (hands-on walk-through).

## OpenSpec

OpenSpec specs and changes for this repo live in the shared `graph-store` store (`~/openspec/graph-store`), not in this repo; `openspec/config.yaml` holds only the pointer. Use the `graph-store` skill (or the store README) for the rules. The ones that matter most:

- Changes are named `work-graph__<kebab-change>` (two underscores), and capabilities `work-graph/<capability>`. `openspec list` shows every repo's changes, so ignore the ones with another prefix.
- Do not edit the store's `config.yaml` for work-graph alone; it applies to every repo. Put work-graph-specific constraints in this file.
- Commit and push the store first, then this repo; OpenSpec never pulls or pushes. Name the change in code commits and docs, never a local path.
