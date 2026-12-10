"""The `utils` commands (src/workgraph/cli/tools.py): areas, migrate, show-llm, doctor, check, convert, domains."""
import shutil
from pathlib import Path

import pytest

from workgraph import paths
from workgraph.cli import main

EX = Path(__file__).parent.parent / "examples"


def test_utils_areas_lists_every_pack_and_marks_your_own(capsys):
    main(["utils", "areas"])
    out = capsys.readouterr().out
    assert all(name in out for name in ("develop", "publish", "research")) and "(custom)" not in out
    paths.custom_areas_dir().mkdir(parents=True)
    (paths.custom_areas_dir() / "mine.yaml").write_text("area: mine\nlabel: Mine\nstages: [{id: a}]\n", encoding="utf-8")
    main(["utils", "areas"])
    assert any(line.startswith("mine") and line.endswith("(custom)") for line in capsys.readouterr().out.splitlines())


def test_utils_migrate_says_when_there_is_nothing_to_do(capsys):
    main(["utils", "migrate", "--dry-run"])
    assert capsys.readouterr().out.strip() == "nothing to migrate"


def test_utils_show_llm_names_the_backend_and_each_readiness_check(monkeypatch, capsys):
    import workgraph.cli.tools as tools
    monkeypatch.setattr(tools, "check_backend", lambda b: [("login", True, "fine"), ("model set", False, "set WORKGRAPH_MODEL")])
    main(["utils", "show-llm", "-c", str(EX / "acme-shop" / "workspace.yaml"), "--adapter", "bedrock"])
    out = capsys.readouterr().out
    assert "acme-shop/doc-items (llm_items) -> bedrock" in out
    assert "[ok] login: fine" in out and "[!!] model set: set WORKGRAPH_MODEL" in out


def test_utils_doctor_reports_the_environment(capsys):
    main(["utils", "doctor"])
    out = capsys.readouterr().out
    for row in ("python", "environment", "graphify", "workgraph", "clustering", "default LLM backend"):
        assert any(line[5:].startswith(row) for line in out.splitlines()), row


def test_utils_check_needs_a_graphs_folder():
    with pytest.raises(SystemExit, match="no graphs directory"):
        main(["utils", "check", "-c", str(EX / "acme-shop" / "workspace.yaml")])


def test_utils_check_counts_what_it_validated(capsys):
    main(["utils", "check", "-c", str(EX / "workspace.yaml")])
    out = capsys.readouterr().out
    assert "3 domain files" in out and "0 errors" in out


def test_utils_check_exits_1_and_names_the_broken_file(tmp_path, capsys):
    (tmp_path / "p").mkdir()
    shutil.copytree(EX / "graphs", tmp_path / "graphs")
    (tmp_path / "graphs" / "org.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "workspace.yaml").write_text("area: develop\ngraphs: graphs\nprojects:\n  - {name: p, path: p}\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        main(["utils", "check", "-c", str(tmp_path / "workspace.yaml")])
    assert e.value.code == 1
    assert "error: org.json: invalid JSON" in capsys.readouterr().out


def test_utils_convert_round_trips_a_domain_file(tmp_path, capsys):
    db = str(tmp_path / "comments.sqlite3")
    yml, back = tmp_path / "org.yaml", tmp_path / "org.json"
    main(["utils", "convert", str(EX / "graphs" / "org.json"), "-o", str(yml), "--db", db])
    assert "comments restored" in capsys.readouterr().out and yml.exists()
    main(["utils", "convert", str(yml), "-o", str(back), "--db", db])
    assert "comments saved" in capsys.readouterr().out
    import json
    assert json.loads(back.read_text()) == json.loads((EX / "graphs" / "org.json").read_text())


def test_utils_convert_refuses_other_file_types(tmp_path):
    (tmp_path / "x.txt").write_text("x")
    with pytest.raises(SystemExit, match="convert takes a .json or .yaml file"):
        main(["utils", "convert", str(tmp_path / "x.txt")])


def test_utils_domains_before_any_build_says_so(capsys):
    main(["utils", "domains"])
    out = capsys.readouterr().out
    assert "coarsest first" in out and "no build found" in out
