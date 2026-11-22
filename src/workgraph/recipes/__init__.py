"""GraphLang recipes shipped with workgraph, and the one function that runs them.

A recipe is a folder `<name>/<name>.graph.yaml` (prompts and tools beside it). A user can replace a shipped recipe, or add one, by putting a
folder of that name in `<home>/custom/recipes/`; the custom one wins. Every model call a recipe makes goes through `workgraph.llm.complete`
(the same seam, backends and billing rules as every other call), never through GraphLang's own adapter code.
"""
from __future__ import annotations

from pathlib import Path

from .. import llm, paths

SHIPPED = Path(__file__).parent


class SeamLLM:
    """What GraphLang calls to reach a model (`generate`), answered by `workgraph.llm.complete` for one backend."""

    default_model = None
    model_override = None

    def __init__(self, backend: str, max_tokens: int = 4096):
        self.name = self.adapter_name = backend
        self.backend, self.max_tokens = backend, max_tokens

    def generate(self, prompt: str, model: str | None = None, **opts) -> str:
        return llm.complete(prompt, backend=self.backend, max_tokens=self.max_tokens)


def recipe_path(name: str) -> Path:
    """The graph file of a recipe: the user's `custom/recipes/<name>/` first, else the shipped one."""
    for root in (paths.custom_dir() / "recipes", SHIPPED):
        p = root / name / f"{name}.graph.yaml"
        if p.exists():
            return p
    raise FileNotFoundError(f"no recipe named {name!r} (looked in {paths.custom_dir() / 'recipes'} and {SHIPPED})")


class Recipe:
    """A loaded recipe, run once per input set: workgraph's names and model seam over GraphLang's `graphlang.recipes.Recipe`
    (which loads once, runs each time on a copy, writes nothing beside the recipe and runs `python3` as this interpreter)."""

    def __init__(self, name: str, prompt: str | None = None):
        from graphlang.recipes import Recipe as GraphLangRecipe
        self.name, self.path = name, recipe_path(name)
        base = GraphLangRecipe(self.path)
        found = None
        if prompt:       # a processor's own prompt file replaces the recipe's first prompt (by name in its `resources.prompts`)
            found = prompt_path(prompt)
            if not found:
                raise FileNotFoundError(check_prompt(prompt))
            target = next(iter(base.graph.get("resources", {}).get("prompts", {})), None)
            if not target:
                raise ValueError(f"recipe {name!r} has no prompt to replace")
            base = base.with_bindings({"resources": {"prompts": {target: str(found)}}})
        self._recipe = base
        self.fingerprint = base.fingerprint(found) if found else base.fingerprint()     # the cache of model replies is keyed on it

    @property
    def graph(self) -> dict:
        """A copy of the loaded graph (inputs, outputs, resources, nodes)."""
        return self._recipe.graph

    def run(self, inputs: dict, *, backend: str, max_llm_calls: int | None = 2, max_tokens: int = 4096) -> dict:
        """Run the recipe on `inputs` and return its outputs. A model call is capped (`limits.max_llm_calls`; over it,
        `graphlang.recipes.RecipeError`, a RuntimeError); a backend limit (`llm.BackendLimitError`) is raised as it is."""
        return self._recipe.run(inputs, llm=SeamLLM(backend, max_tokens), max_llm_calls=max_llm_calls,
                                passthrough=(llm.BackendLimitError,)).outputs


def prompt_path(name: str) -> Path | None:
    """A processor's own prompt file: an absolute path, or a name in `<home>/custom/prompts/`; None when there is no such file."""
    p = Path(name).expanduser()
    if not p.is_absolute():
        p = paths.custom_dir() / "prompts" / name
    return p if p.is_file() else None


def check_prompt(name: str) -> str | None:
    return None if prompt_path(name) else f"prompt file {name!r} not found (looked for it as a path and in {paths.custom_dir() / 'prompts'})"


def check_recipe(name: str) -> str | None:
    """Offline check of a recipe name for `validate-pack`: it exists and `graf validate` would accept it. None when fine."""
    try:
        path = recipe_path(name)
    except FileNotFoundError as e:
        return str(e)
    try:
        from graphlang.grafr.runtime import load_graph
        g = load_graph(path)
    except Exception as e:      # a schema or structure error: the message says which
        return f"recipe {name!r} does not load: {e}"
    names = {i["name"] for i in g["workflow"].get("inputs", [])}
    need = set(INTERFACE["inputs"]) - names
    outs = {o["name"] for o in g["workflow"].get("outputs", [])}
    if need or INTERFACE["output"] not in outs:
        return f"recipe {name!r} must take the inputs {INTERFACE['inputs']} and give the output {INTERFACE['output']!r}" + (f" (missing inputs: {sorted(need)})" if need else "")
    return None


INTERFACE = {"inputs": ["area", "kinds", "stages", "flow", "max_items", "path", "text"], "output": "items"}
