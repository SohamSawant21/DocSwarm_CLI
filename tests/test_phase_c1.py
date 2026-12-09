import json
import socket
from pathlib import Path
from unittest import mock
import pytest
from typer.testing import CliRunner

from cli.main import app
from core.models import AnalysisResult, Dependency, FileNode, GraphModel, ParsingReport
from architecture.analyzer import ArchitectureAnalysis, Metrics, RoleClassification
from architecture.rules import RuleViolation
from architecture.impact import compute_impact
from architecture.diff import compute_graph_diff
from reports.sarif_reporter import SARIFReporter

runner = CliRunner()


def _make_snapshot(
    files: list[str],
    edges: list[tuple[str, str]],
    health_score: int = 100,
    cycles: list[list[str]] | None = None,
    violations: list[RuleViolation] | None = None,
    roles: dict[str, str] | None = None,
    analysis_state: str = "complete",
) -> AnalysisResult:
    gm = GraphModel()
    deps_by_src: dict[str, list[Dependency]] = {f: [] for f in files}
    fan_in = {f: 0 for f in files}
    fan_out = {f: 0 for f in files}
    for s, t in edges:
        deps_by_src[s].append(Dependency(target_id=t, type="import"))
        fan_out[s] += 1
        fan_in[t] += 1

    for f in files:
        gm.add_node(
            FileNode(
                id=f,
                path=f,
                name=Path(f).name,
                language="Python",
                role="Other",
                dependencies=deps_by_src[f],
            )
        )

    role_map = {
        f: RoleClassification(
            role=(roles or {}).get(f, "Unknown"),
            confidence="suspected" if f in (roles or {}) else "none",
            reason="test",
        )
        for f in files
    }
    cyc = cycles or []
    analysis = ArchitectureAnalysis(
        health_score=health_score,
        analysis_state=analysis_state,
        metrics=Metrics(
            num_nodes=len(files),
            num_edges=len(edges),
            num_cycles=len(cyc),
            fan_in=fan_in,
            fan_out=fan_out,
        ),
        cycles=cyc,
        hotspots=[],
        role_classifications=role_map,
        violations=violations or [],
    )
    return AnalysisResult(graph=gm, analysis=analysis, parsing_report=ParsingReport())


# ---------------------------------------------------------------------------
# 1. Local Blast Radius (impact)
# ---------------------------------------------------------------------------

def test_impact_linear_chain_and_roles(tmp_path):
    (tmp_path / ".docswarm.yaml").write_text(
        """schema_version: "1.0"
scanner:
  custom_excludes:
    - ".docswarm.yaml"
roles:
  - role_name: Entry Point
    patterns: ["app.py"]
  - role_name: Controller
    patterns: ["routes.py"]
  - role_name: Service
    patterns: ["service.py"]
  - role_name: Repository
    patterns: ["db.py"]
""",
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text("import routes\n", encoding="utf-8")
    (tmp_path / "routes.py").write_text("import service\n", encoding="utf-8")
    (tmp_path / "service.py").write_text("import db\n", encoding="utf-8")
    (tmp_path / "db.py").write_text("def query():\n    return 1\n", encoding="utf-8")

    assert runner.invoke(app, ["analyze", str(tmp_path)]).exit_code == 0

    res = runner.invoke(app, ["impact", "db.py", str(tmp_path), "--json"])
    assert res.exit_code == 0
    payload = json.loads(res.stdout)

    assert payload["target_file"] == "db.py"
    assert payload["target_role"] == "Repository"
    assert payload["total_files"] == 4
    assert payload["direct_dependents_count"] == 1
    assert payload["transitive_dependents_count"] == 2
    assert payload["total_impacted_count"] == 3
    assert payload["impact_percentage"] == 75.0
    assert payload["impacted_roles"] == {"Controller": 1, "Entry Point": 1, "Service": 1}

    assert payload["direct_dependents"] == [
        {
            "file_path": "service.py",
            "role": "Service",
            "hop_distance": 1,
            "path_to_target": ["service.py", "db.py"],
        }
    ]
    assert payload["transitive_dependents"] == [
        {
            "file_path": "routes.py",
            "role": "Controller",
            "hop_distance": 2,
            "path_to_target": ["routes.py", "service.py", "db.py"],
        },
        {
            "file_path": "app.py",
            "role": "Entry Point",
            "hop_distance": 3,
            "path_to_target": ["app.py", "routes.py", "service.py", "db.py"],
        },
    ]

    # Top-level entry point has 0 impacted dependents
    res_app = runner.invoke(app, ["impact", "app.py", str(tmp_path), "--json"])
    assert res_app.exit_code == 0
    app_payload = json.loads(res_app.stdout)
    assert app_payload["total_impacted_count"] == 0
    assert app_payload["direct_dependencies"] == ["routes.py"]


def test_impact_diamond_shortest_hop_no_duplicates():
    # app.py -> a.py -> db.py; app.py -> b.py -> db.py; app.py -> db.py (direct)
    snap = _make_snapshot(
        files=["app.py", "a.py", "b.py", "db.py"],
        edges=[("app.py", "a.py"), ("app.py", "b.py"), ("app.py", "db.py"), ("a.py", "db.py"), ("b.py", "db.py")],
        roles={"app.py": "Entry Point", "a.py": "Service", "b.py": "Service", "db.py": "Repository"},
    )
    report = compute_impact(snap.graph, snap.analysis, "db.py")
    assert report.direct_dependents_count == 3
    assert report.transitive_dependents_count == 0
    assert [d.file_path for d in report.direct_dependents] == ["a.py", "app.py", "b.py"]

    # Diamond without direct shortcut: app.py at hop 2 via deterministic shortest path
    snap2 = _make_snapshot(
        files=["app.py", "a.py", "b.py", "db.py"],
        edges=[("app.py", "a.py"), ("app.py", "b.py"), ("a.py", "db.py"), ("b.py", "db.py")],
    )
    report2 = compute_impact(snap2.graph, snap2.analysis, "db.py")
    assert report2.direct_dependents_count == 2
    assert report2.transitive_dependents_count == 1
    assert report2.transitive_dependents[0].file_path == "app.py"
    assert report2.transitive_dependents[0].hop_distance == 2
    assert report2.transitive_dependents[0].path_to_target == ["app.py", "a.py", "db.py"]


def test_impact_max_depth_and_path_normalization_and_errors(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "app.py").write_text("import mid\n", encoding="utf-8")
    (tmp_path / "mid.py").write_text("import sub.db\n", encoding="utf-8")
    (tmp_path / "sub" / "db.py").write_text("pass\n", encoding="utf-8")

    assert runner.invoke(app, ["analyze", str(tmp_path)]).exit_code == 0

    # --max-depth 1 limits to hop 1
    res_d1 = runner.invoke(app, ["impact", "./sub/db.py", str(tmp_path), "--max-depth", "1", "--json"])
    assert res_d1.exit_code == 0
    d1 = json.loads(res_d1.stdout)
    assert d1["direct_dependents_count"] == 1
    assert d1["transitive_dependents_count"] == 0

    # Windows backslash normalization
    res_win = runner.invoke(app, ["impact", r"sub\db.py", str(tmp_path)])
    assert res_win.exit_code == 0
    assert "Impact Analysis: sub/db.py" in res_win.stdout

    # --max-depth 0 exits 2
    res_bad_depth = runner.invoke(app, ["impact", "sub/db.py", str(tmp_path), "--max-depth", "0"])
    assert res_bad_depth.exit_code == 2

    # Unknown file exits 1
    res_missing = runner.invoke(app, ["impact", "nope.py", str(tmp_path)])
    assert res_missing.exit_code == 1


# ---------------------------------------------------------------------------
# 2. Offline Architectural Drift Diff (diff)
# ---------------------------------------------------------------------------

def test_diff_identical_improvement_regression_and_cycle_rotation(tmp_path):
    v1_dir = tmp_path / "v1"
    v2_dir = tmp_path / "v2"
    v3_dir = tmp_path / "v3"
    for d in (v1_dir, v2_dir, v3_dir):
        d.mkdir()

    # v1: Model -> Controller violation (ARCH-002, score 90)
    (v1_dir / "my_model.py").write_text("import my_controller\n", encoding="utf-8")
    (v1_dir / "my_controller.py").write_text("pass\n", encoding="utf-8")

    # v2: Fixed violation (score 100)
    (v2_dir / "my_model.py").write_text("pass\n", encoding="utf-8")
    (v2_dir / "my_controller.py").write_text("import my_model\n", encoding="utf-8")

    # v3: Introduces cycle + violation (score 75)
    (v3_dir / "my_model.py").write_text("import my_controller\n", encoding="utf-8")
    (v3_dir / "my_controller.py").write_text("import my_model\n", encoding="utf-8")

    assert runner.invoke(app, ["analyze", str(v1_dir)]).exit_code == 0
    assert runner.invoke(app, ["analyze", str(v2_dir)]).exit_code == 0
    assert runner.invoke(app, ["analyze", str(v3_dir)]).exit_code == 0

    # Identical diff
    res_same = runner.invoke(app, ["diff", str(v1_dir), str(v1_dir), "--json", "--fail-on-regression"])
    assert res_same.exit_code == 0
    same_data = json.loads(res_same.stdout)
    assert same_data["health_score_delta"] == 0
    assert same_data["has_regressions"] is False

    # Improvement diff passes --fail-on-regression
    res_imp = runner.invoke(app, ["diff", str(v1_dir), str(v2_dir), "--fail-on-regression", "--json"])
    assert res_imp.exit_code == 0
    imp_data = json.loads(res_imp.stdout)
    assert imp_data["health_score_delta"] == 10
    assert len(imp_data["violations"]["resolved"]) == 1
    assert imp_data["has_regressions"] is False

    # Regression diff exits 1 and keeps stdout strictly valid JSON
    res_reg = runner.invoke(app, ["diff", str(v2_dir), str(v3_dir), "--json", "--fail-on-regression"])
    assert res_reg.exit_code == 1
    reg_data = json.loads(res_reg.stdout)
    assert reg_data["has_regressions"] is True
    assert reg_data["health_score_delta"] == -25
    assert len(reg_data["cycles"]["added"]) == 1
    assert len(reg_data["violations"]["added"]) == 2
    assert len(reg_data["regression_reasons"]) == 3

    # Cycle rotation invariance
    snap_a = _make_snapshot(["a.py", "b.py"], [("a.py", "b.py"), ("b.py", "a.py")], health_score=85, cycles=[["b.py", "a.py"]])
    snap_b = _make_snapshot(["a.py", "b.py"], [("a.py", "b.py"), ("b.py", "a.py")], health_score=85, cycles=[["a.py", "b.py"]])
    rot_diff = compute_graph_diff(snap_a, snap_b)
    assert rot_diff.cycles.added == []
    assert rot_diff.cycles.resolved == []
    assert rot_diff.cycles.unchanged_count == 1
    assert rot_diff.has_regressions is False

    # Corrupt snapshot exits 1
    bad_json = tmp_path / "corrupt.json"
    bad_json.write_text("{bad", encoding="utf-8")
    res_bad = runner.invoke(app, ["diff", str(bad_json), str(v1_dir)])
    assert res_bad.exit_code == 1


# ---------------------------------------------------------------------------
# 3. SARIF 2.1.0 Reporter & CLI Wiring
# ---------------------------------------------------------------------------

def test_sarif_reporter_structure_severities_determinism_and_path_safety(tmp_path):
    violations = [
        RuleViolation(rule_id="R-CRIT", severity="critical", message="crit msg", penalty=30, affected_files=["z.py", "a.py"], status="suspected", reason="Crit rule"),
        RuleViolation(rule_id="R-MED", severity="medium", message="med msg", penalty=10, affected_files=["m.py"], status="suspected", reason="Med rule"),
        RuleViolation(rule_id="R-LOW", severity="low", message="low msg", penalty=5, affected_files=[], status="suspected", reason="Low rule"),
    ]
    snap = _make_snapshot(
        files=["a.py", "b.py", "c.py", "m.py", "z.py"],
        edges=[("a.py", "c.py"), ("c.py", "b.py"), ("b.py", "a.py")],
        health_score=40,
        cycles=[["c.py", "b.py", "a.py"]],
        violations=violations,
    )

    out1 = tmp_path / "run1" / "results.sarif"
    out2 = tmp_path / "run2" / "results.sarif"
    SARIFReporter.export(snap, out1, allowed_root=tmp_path)
    SARIFReporter.export(snap, out2, allowed_root=tmp_path)

    assert out1.read_bytes() == out2.read_bytes()

    sarif = json.loads(out1.read_text(encoding="utf-8"))
    assert sarif["version"] == "2.1.0"
    assert sarif["$schema"] == "https://json.schemastore.org/sarif-2.1.0.json"

    run = sarif["runs"][0]
    rules = {r["id"]: r for r in run["tool"]["driver"]["rules"]}
    assert set(rules.keys()) == {"ARCH-CYCLE", "R-CRIT", "R-LOW", "R-MED"}
    assert rules["R-CRIT"]["defaultConfiguration"]["level"] == "error"
    assert rules["R-MED"]["defaultConfiguration"]["level"] == "warning"
    assert rules["R-LOW"]["defaultConfiguration"]["level"] == "note"

    results_by_rule = {r["ruleId"]: r for r in run["results"]}
    assert results_by_rule["R-CRIT"]["level"] == "error"
    assert results_by_rule["R-CRIT"]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "a.py"
    assert results_by_rule["R-CRIT"]["relatedLocations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "z.py"
    assert results_by_rule["R-LOW"]["locations"] == []

    cycle_res = results_by_rule["ARCH-CYCLE"]
    assert cycle_res["level"] == "warning"
    assert cycle_res["message"]["text"] == "Circular dependency: a.py -> c.py -> b.py -> a.py"
    assert cycle_res["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "a.py"
    assert [
        loc["physicalLocation"]["artifactLocation"]["uri"]
        for loc in cycle_res["relatedLocations"]
    ] == ["c.py", "b.py"]

    # Path-escape check when allowed_root is supplied
    with pytest.raises(ValueError, match="Output path escapes"):
        SARIFReporter.export(snap, tmp_path / ".." / "escape.sarif", allowed_root=tmp_path)


def test_cli_sarif_export_on_analyze_and_report(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "my_model.py").write_text("import my_controller\n", encoding="utf-8")
    (ws / "my_controller.py").write_text("pass\n", encoding="utf-8")

    custom_sarif = tmp_path / "external_ci" / "docswarm.sarif"
    res = runner.invoke(app, ["analyze", str(ws), "--sarif", str(custom_sarif)])
    assert res.exit_code == 0
    assert (ws / ".docswarm" / "results.sarif").exists()
    assert custom_sarif.exists()
    assert json.loads(custom_sarif.read_text(encoding="utf-8"))["version"] == "2.1.0"

    # report regenerates .docswarm/results.sarif and optional --sarif copy
    (ws / ".docswarm" / "results.sarif").unlink()
    custom_sarif2 = tmp_path / "external_ci" / "regen.sarif"
    res_rep = runner.invoke(app, ["report", str(ws), "--sarif", str(custom_sarif2)])
    assert res_rep.exit_code == 0
    assert (ws / ".docswarm" / "results.sarif").exists()
    assert custom_sarif2.exists()


# ---------------------------------------------------------------------------
# 4. Strict Offline Guarantee across analyze (SARIF), impact, and diff
# ---------------------------------------------------------------------------

def test_phase_c1_strictly_offline(monkeypatch, tmp_path):
    class BlockedSocket:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("Network disabled")

    monkeypatch.setattr(socket, "socket", BlockedSocket)

    ws1 = tmp_path / "ws1"
    ws2 = tmp_path / "ws2"
    ws1.mkdir()
    ws2.mkdir()
    (ws1 / "a.py").write_text("import b\n", encoding="utf-8")
    (ws1 / "b.py").write_text("pass\n", encoding="utf-8")
    (ws2 / "a.py").write_text("import b\n", encoding="utf-8")
    (ws2 / "b.py").write_text("import a\n", encoding="utf-8")

    assert runner.invoke(app, ["analyze", str(ws1)]).exit_code == 0
    assert runner.invoke(app, ["analyze", str(ws2)]).exit_code == 0
    assert (ws2 / ".docswarm" / "results.sarif").exists()

    res_impact = runner.invoke(app, ["impact", "b.py", str(ws1), "--json"])
    assert res_impact.exit_code == 0
    assert json.loads(res_impact.stdout)["direct_dependents_count"] == 1

    res_diff = runner.invoke(app, ["diff", str(ws1), str(ws2), "--json", "--fail-on-regression"])
    assert res_diff.exit_code == 1
    assert json.loads(res_diff.stdout)["has_regressions"] is True
