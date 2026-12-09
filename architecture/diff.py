from typing import Dict, List, Set, Tuple

from core.models import (
    AnalysisResult,
    CycleDiff,
    EdgeRef,
    GraphDiffReport,
    Hotspot,
    HotspotDiff,
    ViolationDiff,
    ViolationSummary,
)
from architecture.analyzer import canonicalize_cycle


def _extract_internal_edges(result: AnalysisResult) -> Set[Tuple[str, str]]:
    edges: Set[Tuple[str, str]] = set()
    nodes = result.graph.nodes
    for node_id, node in nodes.items():
        for dep in node.dependencies:
            if dep.type == "import" and dep.target_id in nodes:
                edges.add((node_id, dep.target_id))
    return edges


def compute_graph_diff(baseline: AnalysisResult, current: AnalysisResult) -> GraphDiffReport:
    """Compute a deterministic architectural drift diff between two AnalysisResult snapshots."""
    base_files = set(baseline.graph.nodes.keys())
    curr_files = set(current.graph.nodes.keys())
    added_files = sorted(curr_files - base_files)
    removed_files = sorted(base_files - curr_files)

    base_edges = _extract_internal_edges(baseline)
    curr_edges = _extract_internal_edges(current)
    added_edges = [EdgeRef(source=s, target=t) for s, t in sorted(curr_edges - base_edges)]
    removed_edges = [EdgeRef(source=s, target=t) for s, t in sorted(base_edges - curr_edges)]

    base_cycles = {tuple(canonicalize_cycle(c)) for c in baseline.analysis.cycles if c}
    curr_cycles = {tuple(canonicalize_cycle(c)) for c in current.analysis.cycles if c}
    added_cycles = [list(c) for c in sorted(curr_cycles - base_cycles)]
    resolved_cycles = [list(c) for c in sorted(base_cycles - curr_cycles)]
    cycles_diff = CycleDiff(
        added=added_cycles,
        resolved=resolved_cycles,
        unchanged_count=len(base_cycles & curr_cycles),
    )

    def _violation_map(res: AnalysisResult) -> Dict[Tuple[str, Tuple[str, ...]], ViolationSummary]:
        mapping: Dict[Tuple[str, Tuple[str, ...]], ViolationSummary] = {}
        for v in res.analysis.violations:
            sorted_affected = sorted(v.affected_files)
            key = (v.rule_id, tuple(sorted_affected))
            mapping[key] = ViolationSummary(
                rule_id=v.rule_id,
                severity=v.severity,
                message=v.message,
                penalty=v.penalty,
                affected_files=sorted_affected,
            )
        return mapping

    base_v_map = _violation_map(baseline)
    curr_v_map = _violation_map(current)
    base_v_keys = set(base_v_map.keys())
    curr_v_keys = set(curr_v_map.keys())

    added_violations = sorted(
        [curr_v_map[k] for k in (curr_v_keys - base_v_keys)],
        key=lambda v: (v.rule_id, tuple(v.affected_files), v.message),
    )
    resolved_violations = sorted(
        [base_v_map[k] for k in (base_v_keys - curr_v_keys)],
        key=lambda v: (v.rule_id, tuple(v.affected_files), v.message),
    )
    violations_diff = ViolationDiff(
        added=added_violations,
        resolved=resolved_violations,
        unchanged_count=len(base_v_keys & curr_v_keys),
    )

    base_h_map: Dict[Tuple[str, str], Hotspot] = {
        (h.node, h.metric): h for h in baseline.analysis.hotspots
    }
    curr_h_map: Dict[Tuple[str, str], Hotspot] = {
        (h.node, h.metric): h for h in current.analysis.hotspots
    }
    base_h_keys = set(base_h_map.keys())
    curr_h_keys = set(curr_h_map.keys())

    hotspots_diff = HotspotDiff(
        added=[curr_h_map[k] for k in sorted(curr_h_keys - base_h_keys)],
        resolved=[base_h_map[k] for k in sorted(base_h_keys - curr_h_keys)],
        unchanged_count=len(base_h_keys & curr_h_keys),
    )

    base_score = baseline.analysis.health_score
    curr_score = current.analysis.health_score
    health_score_delta = curr_score - base_score

    regression_reasons: List[str] = []
    if health_score_delta < 0:
        regression_reasons.append(
            f"Health score decreased from {base_score} to {curr_score} ({health_score_delta})"
        )
    if len(added_cycles) > 0:
        noun = "circular dependency" if len(added_cycles) == 1 else "circular dependencies"
        regression_reasons.append(f"{len(added_cycles)} new {noun} introduced")
    if len(added_violations) > 0:
        noun = "architectural rule violation" if len(added_violations) == 1 else "architectural rule violations"
        regression_reasons.append(f"{len(added_violations)} new {noun} introduced")

    return GraphDiffReport(
        baseline_schema_version=baseline.artifact_schema_version,
        current_schema_version=current.artifact_schema_version,
        baseline_analysis_state=baseline.analysis.analysis_state or baseline.analysis_state,
        current_analysis_state=current.analysis.analysis_state or current.analysis_state,
        baseline_health_score=base_score,
        current_health_score=curr_score,
        health_score_delta=health_score_delta,
        added_files=added_files,
        removed_files=removed_files,
        added_edges=added_edges,
        removed_edges=removed_edges,
        cycles=cycles_diff,
        violations=violations_diff,
        hotspots=hotspots_diff,
        has_regressions=len(regression_reasons) > 0,
        regression_reasons=regression_reasons,
    )
