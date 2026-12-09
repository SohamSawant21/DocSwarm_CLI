import json
from pathlib import Path
from unittest import mock
import pytest
from typer.testing import CliRunner

from cli.main import app
from core.models import FileNode, Dependency, GraphModel, AnalysisResult, ParsingReport
from architecture.analyzer import ArchitectureAnalysis, Metrics, RoleClassification, canonicalize_cycle
from parsers.registry import ParserRegistry
from reports.html_reporter import HTMLReporter
from scanner.scanner import WorkspaceScanner

runner = CliRunner()


def test_e2e_custom_roles_and_rules_applied(tmp_path):
    (tmp_path / ".docswarm.yaml").write_text(
        """schema_version: "1.0"
roles:
  - role_name: Domain
    patterns:
      - "*domain*"
  - role_name: Gatekeeper
    patterns:
      - "*gate*"
rules:
  - id: CUSTOM-999
    source_role: Domain
    forbidden_target_role: Gatekeeper
    severity: high
    penalty: 25
    message: "Domain must not import Gatekeeper."
""",
        encoding="utf-8",
    )
    (tmp_path / "my_domain.py").write_text("import my_gate\n", encoding="utf-8")
    (tmp_path / "my_gate.py").write_text("def allow():\n    return True\n", encoding="utf-8")

    result = runner.invoke(app, ["analyze", str(tmp_path)])
    assert result.exit_code == 0

    data = json.loads((tmp_path / ".docswarm" / "graph.json").read_text(encoding="utf-8"))
    roles = data["analysis"]["role_classifications"]
    assert roles["my_domain.py"]["role"] == "Domain"
    assert roles["my_gate.py"]["role"] == "Gatekeeper"

    violations = data["analysis"]["violations"]
    assert len(violations) == 1
    assert violations[0]["rule_id"] == "CUSTOM-999"
    assert data["analysis"]["health_score"] == 75


def test_ci_gate_flags_artifact_first(tmp_path):
    (tmp_path / "my_model.py").write_text("import my_controller\n", encoding="utf-8")
    (tmp_path / "my_controller.py").write_text("pass\n", encoding="utf-8")

    # Fails on violations, yet still writes artifacts
    res_fail = runner.invoke(app, ["analyze", str(tmp_path), "--fail-on-violations"])
    assert res_fail.exit_code == 1
    assert "CI Gate Failed" in res_fail.stdout
    assert (tmp_path / ".docswarm" / "graph.json").exists()
    assert (tmp_path / ".docswarm" / "report.md").exists()

    # Default ARCH-002 penalty is 10 -> score 90
    res_min_fail = runner.invoke(app, ["analyze", str(tmp_path), "--min-health", "95"])
    assert res_min_fail.exit_code == 1
    assert "90/100" in res_min_fail.stdout

    res_min_pass = runner.invoke(app, ["analyze", str(tmp_path), "--min-health", "90"])
    assert res_min_pass.exit_code == 0

    # Invalid min-health bounds rejected
    res_bad = runner.invoke(app, ["analyze", str(tmp_path), "--min-health", "101"])
    assert res_bad.exit_code == 2

    # Clean workspace passes --fail-on-violations
    clean_dir = tmp_path / "clean"
    clean_dir.mkdir()
    (clean_dir / "app.py").write_text("x = 1\n", encoding="utf-8")
    res_clean = runner.invoke(app, ["analyze", str(clean_dir), "--fail-on-violations", "--min-health", "100"])
    assert res_clean.exit_code == 0


def test_custom_excludes_extend_defaults_and_opt_out(tmp_path):
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "lib.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("export const x = 1;\n", encoding="utf-8")
    (tmp_path / "generated").mkdir()
    (tmp_path / "generated" / "gen.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("pass\n", encoding="utf-8")

    # Default behavior: custom_excludes extends DEFAULT_EXCLUDES
    (tmp_path / ".docswarm.yaml").write_text(
        "scanner:\n  custom_excludes:\n    - 'generated/**'\n",
        encoding="utf-8",
    )
    res1 = runner.invoke(app, ["analyze", str(tmp_path)])
    assert res1.exit_code == 0
    nodes1 = set(json.loads((tmp_path / ".docswarm" / "graph.json").read_text(encoding="utf-8"))["graph"]["nodes"].keys())
    assert "src/app.py" in nodes1
    assert ".venv/lib.py" not in nodes1
    assert "node_modules/pkg.js" not in nodes1
    assert "generated/gen.py" not in nodes1

    # Opt-out behavior: use_default_excludes: false
    (tmp_path / ".docswarm.yaml").write_text(
        "scanner:\n  use_default_excludes: false\n  custom_excludes:\n    - 'generated/**'\n",
        encoding="utf-8",
    )
    res2 = runner.invoke(app, ["analyze", str(tmp_path)])
    assert res2.exit_code == 0
    nodes2 = set(json.loads((tmp_path / ".docswarm" / "graph.json").read_text(encoding="utf-8"))["graph"]["nodes"].keys())
    assert "node_modules/pkg.js" in nodes2
    assert "generated/gen.py" not in nodes2


def test_directed_cycle_order_preserved(tmp_path):
    assert canonicalize_cycle(["c.py", "b.py", "a.py"]) == ["a.py", "c.py", "b.py"]
    assert canonicalize_cycle([]) == []

    # Asymmetric 3-node cycle: a.py -> c.py -> b.py -> a.py
    (tmp_path / "a.py").write_text("import c\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("import b\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("import a\n", encoding="utf-8")

    res = runner.invoke(app, ["analyze", str(tmp_path)])
    assert res.exit_code == 0

    data = json.loads((tmp_path / ".docswarm" / "graph.json").read_text(encoding="utf-8"))
    assert data["analysis"]["cycles"] == [["a.py", "c.py", "b.py"]]

    md = (tmp_path / ".docswarm" / "report.md").read_text(encoding="utf-8")
    assert "a.py -> c.py -> b.py -> a.py" in md


def test_html_report_roles_convergence_xss_and_path_safety(tmp_path):
    model = GraphModel()
    model.add_node(FileNode(id="a.py", path="a.py", name="</script><script>alert(1)</script>", role="Other", dependencies=[Dependency(target_id="b.py", type="import")]))
    model.add_node(FileNode(id="b.py", path="b.py", name="b.py", role="Other"))

    analysis = ArchitectureAnalysis(
        health_score=100,
        metrics=Metrics(num_nodes=2, num_edges=1, num_cycles=0, fan_in={"b.py": 1}, fan_out={"a.py": 1}),
        cycles=[],
        hotspots=[],
        role_classifications={
            "a.py": RoleClassification(role="Domain", confidence="suspected", reason="pattern"),
            "b.py": RoleClassification(role="Service", confidence="suspected", reason="pattern"),
        },
        violations=[],
    )
    result = AnalysisResult(graph=model, analysis=analysis, parsing_report=ParsingReport())

    out_dir = tmp_path / ".docswarm"
    html_path = Path(HTMLReporter.export(result, str(out_dir)))
    content = html_path.read_text(encoding="utf-8")

    assert "role_classifications" in content
    assert '"Domain"' in content
    assert "alphaDecay" in content
    assert "maxFrames" in content
    assert "\\u003c/script\\u003e" in content
    assert "</script><script>alert(1)</script>" not in content

    with mock.patch("pathlib.Path.is_relative_to", return_value=False):
        with pytest.raises(ValueError, match="Output path escapes"):
            HTMLReporter.export(result, str(out_dir))


def test_scanner_reset_and_utf16_gitignore(tmp_path):
    ws1 = tmp_path / "ws1"
    ws1.mkdir()
    (ws1 / "bin.dat").write_bytes(b"\x00\x01\x02")
    (ws1 / "ok.py").write_text("x = 1\n", encoding="utf-8")

    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    (ws2 / ".gitignore").write_bytes("ignored.py\n".encode("utf-16"))
    (ws2 / "ignored.py").write_text("x = 1\n", encoding="utf-8")
    (ws2 / "kept.py").write_text("x = 2\n", encoding="utf-8")

    scanner = WorkspaceScanner()
    nodes1 = scanner.scan(str(ws1))
    assert [n.id for n in nodes1] == ["ok.py"]
    assert scanner.skipped_binary == ["bin.dat"]

    # Second scan must reset skipped_binary and handle UTF-16 .gitignore
    nodes2 = scanner.scan(str(ws2))
    assert [n.id for n in nodes2] == ["kept.py"]
    assert "bin.dat" not in scanner.skipped_binary
    assert scanner.skipped_binary == [".gitignore"]

    # Third scan with no binary files clears skipped_binary completely
    ws3 = tmp_path / "ws3"
    ws3.mkdir()
    (ws3 / "clean.py").write_text("x = 3\n", encoding="utf-8")
    nodes3 = scanner.scan(str(ws3))
    assert [n.id for n in nodes3] == ["clean.py"]
    assert scanner.skipped_binary == []


def test_parser_registry_instance_isolation():
    reg1 = ParserRegistry()
    reg2 = ParserRegistry()
    reg1.register("custom", object())

    assert reg1.get_parser("custom") is not None
    with pytest.raises(NotImplementedError):
        reg2.get_parser("custom")
    with pytest.raises(NotImplementedError):
        ParserRegistry.get_parser("custom")


def test_analysis_service_registers_jsx_and_tsx_explicitly(tmp_path):
    from core.engine import AnalysisService

    service = AnalysisService()
    assert service.registry is not ParserRegistry.get_default_registry()
    assert service.registry.get_parser("jsx") is not None
    assert service.registry.get_parser("tsx") is not None

    (tmp_path / "App.tsx").write_text("import { Btn } from './Btn';\nexport const App = () => <Btn />;\n", encoding="utf-8")
    (tmp_path / "Btn.jsx").write_text("export const Btn = () => <button />;\n", encoding="utf-8")

    res = service.analyze(str(tmp_path))
    deps = {d.target_id: d.type for d in res.graph.nodes["App.tsx"].dependencies}
    assert deps.get("Btn.jsx") == "import"


def test_cli_hardening_file_target_malformed_schema_and_path_norm(tmp_path):
    # 1. File path passed to analyze fails cleanly
    file_target = tmp_path / "not_a_dir.py"
    file_target.write_text("pass\n", encoding="utf-8")
    res_file = runner.invoke(app, ["analyze", str(file_target)])
    assert res_file.exit_code == 1
    assert "not a directory" in res_file.stdout

    # 2. ValidationError in graph.json handled cleanly without traceback
    ws = tmp_path / "ws"
    (ws / ".docswarm").mkdir(parents=True)
    (ws / ".docswarm" / "graph.json").write_text(
        json.dumps({"artifact_schema_version": "1.1", "graph": {"nodes": "invalid"}, "analysis": {}}),
        encoding="utf-8",
    )
    res_bad_schema = runner.invoke(app, ["inspect", "a.py", str(ws)])
    assert res_bad_schema.exit_code == 1
    assert "Malformed artifact" in res_bad_schema.stdout
    assert "Traceback" not in res_bad_schema.stdout

    # 3. Path normalization in deps and inspect (./ and \)
    (ws / "src").mkdir()
    (ws / "src" / "a.py").write_text("from . import b\n", encoding="utf-8")
    (ws / "src" / "b.py").write_text("pass\n", encoding="utf-8")
    assert runner.invoke(app, ["analyze", str(ws)]).exit_code == 0

    res_inspect = runner.invoke(app, ["inspect", "./src/a.py", str(ws)])
    assert res_inspect.exit_code == 0
    assert "Inspection: src/a.py" in res_inspect.stdout

    res_deps = runner.invoke(app, ["deps", r"src\a.py", str(ws)])
    assert res_deps.exit_code == 0
    assert "Dependencies: src/a.py" in res_deps.stdout
