import json
import posixpath
from pathlib import Path
from typing import Optional
import typer
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from core.models import AnalysisResult, GraphModel, ParsingReport
from core.engine import AnalysisService
from architecture.analyzer import ArchitectureAnalysis
from architecture.impact import compute_impact
from architecture.diff import compute_graph_diff
from reports.markdown import MarkdownReporter
from reports.json_exporter import JSONExporter
from reports.graphviz import GraphvizReporter
from reports.html_reporter import HTMLReporter
from reports.sarif_reporter import SARIFReporter

app = typer.Typer(help="DocSwarm CLI for architecture analysis.")
console = Console()


def _normalize_rel_path(file_arg: str) -> str:
    return posixpath.normpath(file_arg.replace("\\", "/"))


def get_workspace_dir(path: str) -> Path:
    target = Path(path).resolve()
    if not target.exists():
        console.print(f"[red]Error: Target path '{target}' does not exist.[/red]")
        raise typer.Exit(code=1)
    if not target.is_dir():
        console.print(f"[red]Error: Target path '{target}' is not a directory.[/red]")
        raise typer.Exit(code=1)
    return target


def load_analysis_result(artifact_path: Path) -> AnalysisResult:
    if not artifact_path.exists():
        console.print("[red]Analysis artifacts not found. Run 'docswarm analyze' first.[/red]")
        raise typer.Exit(code=1)

    try:
        data = json.loads(artifact_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        console.print("[red]graph.json is corrupted or malformed.[/red]")
        raise typer.Exit(code=1)

    schema_version = data.get("artifact_schema_version")
    if not schema_version or schema_version == "1.0":
        console.print("[red]Artifact schema version 1.0 is not supported in v0.3.0. Please run 'docswarm analyze' to upgrade.[/red]")
        raise typer.Exit(code=1)
    elif schema_version != "1.1":
        console.print("[red]Unsupported artifact schema version. Please upgrade docswarm.[/red]")
        raise typer.Exit(code=1)

    try:
        domain_model = GraphModel.model_validate(data["graph"])
        analysis = ArchitectureAnalysis.model_validate(data["analysis"])
        parsing_report = ParsingReport.model_validate(data.get("parsing_report") or {})
        return AnalysisResult(
            artifact_schema_version=schema_version,
            docswarm_version=str(data.get("docswarm_version", "0.3.0")),
            analysis_state=str(data.get("analysis_state", analysis.analysis_state)),
            graph=domain_model,
            analysis=analysis,
            parsing_report=parsing_report,
        )
    except (KeyError, TypeError, ValidationError) as e:
        console.print(f"[red]Malformed artifact: invalid or incomplete graph.json ({e}). Please run 'docswarm analyze' again.[/red]")
        raise typer.Exit(code=1)


def load_graph_json(target: Path) -> tuple[GraphModel, ArchitectureAnalysis]:
    result = load_analysis_result(target / ".docswarm" / "graph.json")
    return result.graph, result.analysis


def _resolve_snapshot_path(snapshot: Path) -> Path:
    if snapshot.is_dir():
        return snapshot / ".docswarm" / "graph.json"
    return snapshot

@app.command("analyze")
def analyze(
    path: str = typer.Argument("."),
    fail_on_violations: bool = typer.Option(
        False,
        "--fail-on-violations",
        help="Exit with non-zero status if architectural rule violations are detected.",
    ),
    min_health: int | None = typer.Option(
        None,
        "--min-health",
        min=0,
        max=100,
        help="Exit with non-zero status if health score falls below this threshold.",
    ),
    sarif: Optional[Path] = typer.Option(
        None,
        "--sarif",
        help="Write an additional OASIS SARIF 2.1.0 report to this path.",
    ),
):
    """
    Run the complete architecture analysis pipeline.
    """
    target = get_workspace_dir(path)

    from core.config import load_config, ConfigValidationError
    try:
        config = load_config(target)
    except ConfigValidationError as e:
        console.print(f"[red]Configuration Error: {e}[/red]")
        raise typer.Exit(code=1)

    with console.status(f"[bold green]Analyzing workspace at {target}..."):
        try:
            service = AnalysisService(config=config)
            result = service.analyze(str(target))

            domain_model = result.graph
            analysis = result.analysis
            parsing_report = result.parsing_report
            file_nodes = list(domain_model.nodes.values())

            # 6. Reporting
            out_path = target / ".docswarm"
            out_dir = str(out_path)
            MarkdownReporter.render(domain_model, analysis, out_dir)
            JSONExporter.export(result, out_dir)
            HTMLReporter.export(result, out_dir)
            SARIFReporter().export(result, out_path / "results.sarif", allowed_root=out_path)
            if sarif is not None:
                SARIFReporter().export(result, sarif, allowed_root=None)

            dot_path = GraphvizReporter.export_dot(domain_model, analysis, out_dir)
            try:
                GraphvizReporter.render_svg(dot_path, out_dir)
                svg_status = "Generated"
            except RuntimeError as e:
                svg_status = "Failed (Graphviz not found)"

        except Exception as e:
            console.print(f"[red]Analysis failed: {e}[/red]")
            raise typer.Exit(code=1)

    # 7. Rich Summary
    summary = Table(title="Architecture Analysis Summary", show_header=False)
    summary.add_column("Metric", style="cyan")
    summary.add_column("Value", style="magenta")

    summary.add_row("Health Score", f"{analysis.health_score}/100")
    summary.add_row("Analysis State", f"[yellow]{result.analysis_state}[/yellow]" if result.analysis_state == "bounded" else f"[green]{result.analysis_state}[/green]")
    summary.add_row("Files Scanned", str(len(file_nodes)))
    summary.add_row("Graph Nodes", str(analysis.metrics.num_nodes))
    summary.add_row("Internal Edges", str(analysis.metrics.num_edges))
    summary.add_row("Cycles", str(analysis.metrics.num_cycles))
    summary.add_row("Hotspots", str(len(analysis.hotspots)))
    summary.add_row("Rule Violations", str(len(analysis.violations)))

    # Add parsing report details if any
    if parsing_report.parser_exceptions:
        summary.add_row("Parser Errors", str(len(parsing_report.parser_exceptions)))
    if parsing_report.syntax_errors:
        summary.add_row("Syntax Errors", str(len(parsing_report.syntax_errors)))
    if parsing_report.skipped_binary or parsing_report.skipped_oversized:
        skipped = len(parsing_report.skipped_binary) + len(parsing_report.skipped_oversized)
        summary.add_row("Skipped Files", str(skipped))

    console.print()
    console.print(Panel(summary, expand=False))

    if parsing_report.parser_exceptions:
        console.print("[yellow]Files with parser exceptions:[/yellow]")
        for f, err in parsing_report.parser_exceptions.items():
            console.print(f"  - {f}: {err}")

    if parsing_report.syntax_errors:
        console.print("[yellow]Files with syntax errors (parsed partially):[/yellow]")
        for f in parsing_report.syntax_errors[:5]:
            console.print(f"  - {f}")
        if len(parsing_report.syntax_errors) > 5:
            console.print(f"  ... and {len(parsing_report.syntax_errors) - 5} more.")

    console.print(f"[green]Artifacts saved to:[/green] {out_dir}")
    if svg_status != "Generated":
        console.print(f"[yellow]SVG Status: {svg_status}[/yellow]")

    gate_failures = []
    if fail_on_violations and len(analysis.violations) > 0:
        gate_failures.append(f"{len(analysis.violations)} architectural violation(s) detected")
    if min_health is not None and analysis.health_score < min_health:
        gate_failures.append(f"health score {analysis.health_score}/100 is below minimum {min_health}/100")

    if gate_failures:
        console.print(f"[red]CI Gate Failed: {'; '.join(gate_failures)}.[/red]")
        raise typer.Exit(code=1)

@app.command("deps")
def deps(file: str = typer.Argument(...), path: str = typer.Argument(".")):
    """
    Display dependency relationships for a single file.
    """
    target = get_workspace_dir(path)
    domain_model, _ = load_graph_json(target)

    # Normalize path separators and leading relative segments for lookups
    file_id = _normalize_rel_path(file)

    if file_id not in domain_model.nodes:
        console.print(f"[red]Error: File '{file_id}' not found in the graph.[/red]")
        raise typer.Exit(code=1)

    node = domain_model.nodes[file_id]

    # Calculate incoming by scanning others
    incoming = []
    for other_id, other_node in domain_model.nodes.items():
        for d in other_node.dependencies:
            if d.type == "import" and d.target_id == file_id:
                incoming.append(other_id)

    # Outgoing
    outgoing = [d.target_id for d in node.dependencies if d.type == "import"]
    external = [d.target_id for d in node.dependencies if d.type == "external"]
    unresolved = [d.target_id for d in node.dependencies if d.type in ("unresolved", "ambiguous")]

    t = Table(title=f"Dependencies: {file_id}")
    t.add_column("Category", style="cyan")
    t.add_column("Files", style="green")

    t.add_row("Incoming (Internal)", "\n".join(incoming) if incoming else "None")
    t.add_row("Outgoing (Internal)", "\n".join(outgoing) if outgoing else "None")
    t.add_row("External", "\n".join(external) if external else "None")
    t.add_row("Unresolved/Ambiguous", "\n".join(unresolved) if unresolved else "None")

    console.print(t)

@app.command("inspect")
def inspect(file: str = typer.Argument(...), path: str = typer.Argument(".")):
    """
    Display comprehensive architectural information for a file.
    """
    target = get_workspace_dir(path)
    domain_model, analysis = load_graph_json(target)

    # Normalize path separators and leading relative segments for lookups
    file_id = _normalize_rel_path(file)

    if file_id not in domain_model.nodes:
        console.print(f"[red]Error: File '{file_id}' not found in the graph.[/red]")
        raise typer.Exit(code=1)

    node = domain_model.nodes[file_id]
    role = analysis.role_classifications.get(file_id)
    fin = analysis.metrics.fan_in.get(file_id, 0)
    fout = analysis.metrics.fan_out.get(file_id, 0)

    hotspots = [h for h in analysis.hotspots if h.node == file_id]
    cycles = [c for c in analysis.cycles if file_id in c]
    violations = [v for v in analysis.violations if file_id in v.affected_files]

    t = Table(title=f"Inspection: {file_id}", show_header=False)
    t.add_column("Property", style="cyan")
    t.add_column("Value")

    t.add_row("Path", node.path)
    if role:
        t.add_row("Role", f"{role.role} (confidence: {role.confidence})")
    t.add_row("Fan-in", str(fin))
    t.add_row("Fan-out", str(fout))
    t.add_row("Hotspot", "Yes" if hotspots else "No")
    t.add_row("Involved in Cycles", str(len(cycles)))
    t.add_row("Architecture Violations", str(len(violations)))

    console.print(t)

@app.command("graph")
def graph(path: str = typer.Argument(".")):
    """
    Generate graph artifacts explicitly.
    """
    target = get_workspace_dir(path)
    domain_model, analysis = load_graph_json(target)

    out_dir = str(target / ".docswarm")
    try:
        dot_path = GraphvizReporter.export_dot(domain_model, analysis, out_dir)
        console.print(f"[green]DOT generated at:[/green] {dot_path}")
        try:
            svg_path = GraphvizReporter.render_svg(dot_path, out_dir)
            console.print(f"[green]SVG generated at:[/green] {svg_path}")
        except RuntimeError as e:
            console.print(f"[yellow]SVG failed: {e}[/yellow]")
            raise typer.Exit(code=1)
    except Exception as e:
        console.print(f"[red]Graph generation failed: {e}[/red]")
        raise typer.Exit(code=1)

@app.command("report")
def report(
    path: str = typer.Argument("."),
    sarif: Optional[Path] = typer.Option(
        None,
        "--sarif",
        help="Write an additional OASIS SARIF 2.1.0 report to this path.",
    ),
):
    """
    Regenerate Markdown, HTML, and SARIF reports from existing graph data.
    """
    target = get_workspace_dir(path)
    analysis_result = load_analysis_result(target / ".docswarm" / "graph.json")
    domain_model = analysis_result.graph
    analysis = analysis_result.analysis

    try:
        out_path = target / ".docswarm"
        out_dir = str(out_path)
        report_path = MarkdownReporter.render(domain_model, analysis, out_dir)
        HTMLReporter.export(analysis_result, out_dir)
        sarif_path = SARIFReporter().export(analysis_result, out_path / "results.sarif", allowed_root=out_path)
        if sarif is not None:
            SARIFReporter().export(analysis_result, sarif, allowed_root=None)
        console.print(f"[green]Report generated at:[/green] {report_path}")
        console.print(f"[green]SARIF generated at:[/green] {sarif_path}")
    except Exception as e:
        console.print(f"[red]Report generation failed: {e}[/red]")
        raise typer.Exit(code=1)


@app.command("impact")
def impact(
    file: str = typer.Argument(..., help="Target file path relative to workspace root."),
    path: Optional[Path] = typer.Argument(None, help="Target workspace directory."),
    json_output: bool = typer.Option(False, "--json", help="Emit deterministic JSON output to stdout."),
    max_depth: Optional[int] = typer.Option(None, "--max-depth", help="Maximum reverse-dependency hop depth."),
):
    """
    Compute the local reverse-dependency blast radius for a file.
    """
    if max_depth is not None and max_depth < 1:
        raise typer.BadParameter("--max-depth must be >= 1")

    target = get_workspace_dir(str(path) if path is not None else ".")
    domain_model, analysis = load_graph_json(target)
    file_id = _normalize_rel_path(file)

    try:
        impact_report = compute_impact(domain_model, analysis, file_id, max_depth=max_depth)
    except KeyError:
        Console(stderr=json_output).print(f"[red]Error: File '{file_id}' not found in the graph.[/red]")
        raise typer.Exit(code=1)

    if json_output:
        typer.echo(json.dumps(impact_report.model_dump(), indent=2, sort_keys=True))
        return

    roles_summary = ", ".join(
        f"{role}: {count}" for role, count in impact_report.impacted_roles.items()
    ) or "None"
    summary = Table(title=f"Impact Analysis: {impact_report.target_file}", show_header=False)
    summary.add_column("Metric", style="cyan")
    summary.add_column("Value", style="magenta")
    summary.add_row("Target Role", impact_report.target_role)
    summary.add_row(
        "Total Impacted",
        f"{impact_report.total_impacted_count} / {impact_report.total_files} ({impact_report.impact_percentage}%)",
    )
    summary.add_row("Direct Dependents (Hop 1)", str(impact_report.direct_dependents_count))
    summary.add_row("Transitive Dependents (Hop >= 2)", str(impact_report.transitive_dependents_count))
    summary.add_row("Impacted Roles", roles_summary)
    summary.add_row(
        "Direct Dependencies",
        ", ".join(impact_report.direct_dependencies) if impact_report.direct_dependencies else "None",
    )
    console.print(Panel(summary, expand=False))

    all_impacted = impact_report.direct_dependents + impact_report.transitive_dependents
    if not all_impacted:
        console.print("[green]No internal files depend on this file.[/green]")
        return

    table = Table(title="Impacted Dependents")
    table.add_column("Hop", style="cyan", justify="right")
    table.add_column("File", style="green")
    table.add_column("Role", style="yellow")
    table.add_column("Import Path")
    for item in all_impacted:
        table.add_row(
            str(item.hop_distance),
            item.file_path,
            item.role,
            " -> ".join(item.path_to_target),
        )
    console.print(table)


@app.command("diff")
def diff(
    baseline: Path = typer.Argument(..., help="Baseline workspace directory or graph.json path."),
    current: Path = typer.Argument(..., help="Current workspace directory or graph.json path."),
    json_output: bool = typer.Option(False, "--json", help="Emit deterministic JSON output to stdout."),
    fail_on_regression: bool = typer.Option(
        False,
        "--fail-on-regression",
        help="Exit with non-zero status if architectural regressions are detected.",
    ),
):
    """
    Compare two offline DocSwarm graph.json snapshots for architectural drift.
    """
    base_res = load_analysis_result(_resolve_snapshot_path(baseline))
    curr_res = load_analysis_result(_resolve_snapshot_path(current))

    if (
        base_res.analysis.analysis_state == "bounded"
        or curr_res.analysis.analysis_state == "bounded"
    ):
        Console(stderr=True).print(
            "Warning: One or both snapshots had bounded cycle analysis; cycle diff may be incomplete."
        )

    diff_report = compute_graph_diff(base_res, curr_res)

    if json_output:
        typer.echo(json.dumps(diff_report.model_dump(), indent=2, sort_keys=True))
    else:
        delta = diff_report.health_score_delta
        delta_str = f"+{delta}" if delta > 0 else str(delta)
        summary = Table(title="Architectural Drift Diff", show_header=False)
        summary.add_column("Metric", style="cyan")
        summary.add_column("Delta", style="magenta")
        summary.add_row(
            "Health Score",
            f"{diff_report.baseline_health_score} -> {diff_report.current_health_score} ({delta_str})",
        )
        summary.add_row(
            "Files",
            f"+{len(diff_report.added_files)} / -{len(diff_report.removed_files)}",
        )
        summary.add_row(
            "Internal Edges",
            f"+{len(diff_report.added_edges)} / -{len(diff_report.removed_edges)}",
        )
        summary.add_row(
            "Cycles",
            f"+{len(diff_report.cycles.added)} / -{len(diff_report.cycles.resolved)} (unchanged: {diff_report.cycles.unchanged_count})",
        )
        summary.add_row(
            "Violations",
            f"+{len(diff_report.violations.added)} / -{len(diff_report.violations.resolved)} (unchanged: {diff_report.violations.unchanged_count})",
        )
        summary.add_row(
            "Hotspots",
            f"+{len(diff_report.hotspots.added)} / -{len(diff_report.hotspots.resolved)} (unchanged: {diff_report.hotspots.unchanged_count})",
        )
        console.print(Panel(summary, expand=False))

        if diff_report.has_regressions:
            console.print("[red]Regressions Detected:[/red]")
            for reason in diff_report.regression_reasons:
                console.print(f"  - {reason}")
        else:
            console.print("[green]No architectural regressions detected.[/green]")

    if fail_on_regression and diff_report.has_regressions:
        if json_output:
            Console(stderr=True).print(
                f"Regression Gate Failed: {'; '.join(diff_report.regression_reasons)}"
            )
        raise typer.Exit(code=1)

@app.command("query")
def query(
    path: str = typer.Argument("."),
    role: str | None = typer.Option(None, "--role", help="Filter by role name"),
    has_cycles: bool = typer.Option(False, "--has-cycles", help="Filter nodes involved in cycles"),
    min_fan_in: int | None = typer.Option(None, "--min-fan-in", help="Minimum incoming dependencies"),
    min_fan_out: int | None = typer.Option(None, "--min-fan-out", help="Minimum outgoing dependencies"),
    hotspot: bool = typer.Option(False, "--hotspot", help="Filter nodes flagged as hotspots"),
    has_violations: bool = typer.Option(False, "--has-violations", help="Filter nodes violating rules")
):
    """
    Query the existing architecture graph based on architectural metrics.
    """
    # 1. Zero-filter check
    if not any([role, has_cycles, min_fan_in is not None, min_fan_out is not None, hotspot, has_violations]):
        raise typer.BadParameter("At least one filter must be provided.")

    # 2. Validation
    if min_fan_in is not None and min_fan_in < 0:
        raise typer.BadParameter("--min-fan-in must be >= 0")
    if min_fan_out is not None and min_fan_out < 0:
        raise typer.BadParameter("--min-fan-out must be >= 0")

    # 3. Load artifacts
    target = get_workspace_dir(path)
    domain_model, analysis = load_graph_json(target)

    # Pre-compute Sets for O(1) lookups

    # Cycles
    cycle_nodes = set()
    if has_cycles:
        if analysis.analysis_state == "bounded":
            Console(stderr=True).print("Warning: Artifact was bounded. --has-cycles results represent an incomplete subset of total cycles.")
        for cycle in analysis.cycles:
            for node_id in cycle:
                cycle_nodes.add(node_id)

    # Hotspots
    hotspot_nodes = set()
    if hotspot:
        for hs in analysis.hotspots:
            hotspot_nodes.add(hs.node)

    # Violations
    violation_nodes = set()
    if has_violations:
        for v in analysis.violations:
            for node_id in v.affected_files:
                violation_nodes.add(node_id)

    # 4. Strict AND Filtering
    matching_nodes = []

    for node_id, node_data in domain_model.nodes.items():
        match = True

        if role is not None:
            node_role = "Unknown"
            if node_id in analysis.role_classifications:
                node_role = analysis.role_classifications[node_id].role
            if node_role.lower() != role.lower():
                match = False

        if has_cycles and match:
            if node_id not in cycle_nodes:
                match = False

        if hotspot and match:
            if node_id not in hotspot_nodes:
                match = False

        if has_violations and match:
            if node_id not in violation_nodes:
                match = False

        if min_fan_in is not None and match:
            fin = analysis.metrics.fan_in.get(node_id, 0)
            if fin < min_fan_in:
                match = False

        if min_fan_out is not None and match:
            fout = analysis.metrics.fan_out.get(node_id, 0)
            if fout < min_fan_out:
                match = False

        if match:
            matching_nodes.append(node_id)

    # 5. Result Uniqueness and Output
    # Deduplication is natively handled since we iterate over unique node_ids from domain_model.nodes.keys()
    matching_nodes.sort()

    for node_id in matching_nodes:
        # stdout strictly for pipelining
        typer.echo(node_id)
