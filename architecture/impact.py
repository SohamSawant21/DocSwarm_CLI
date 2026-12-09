from collections import deque
from typing import Dict, List, Optional
import networkx as nx

from core.models import GraphModel, ImpactedFile, ImpactReport
from architecture.analyzer import ArchitectureAnalysis


def build_nx_graph_from_model(graph: GraphModel) -> nx.DiGraph:
    """Build a deterministic NetworkX DiGraph containing only resolved internal import edges."""
    nx_graph = nx.DiGraph()
    for node_id in sorted(graph.nodes.keys()):
        nx_graph.add_node(node_id)

    for node_id in sorted(graph.nodes.keys()):
        node = graph.nodes[node_id]
        for dep in sorted(node.dependencies, key=lambda d: (d.target_id, d.type)):
            if dep.type == "import" and dep.target_id in graph.nodes:
                nx_graph.add_edge(node_id, dep.target_id)

    return nx_graph


def _resolve_role(graph: GraphModel, analysis: ArchitectureAnalysis, file_id: str) -> str:
    if analysis and file_id in analysis.role_classifications:
        return analysis.role_classifications[file_id].role
    node = graph.nodes.get(file_id)
    if node and node.role:
        return node.role
    return "Other"


def compute_impact(
    graph: GraphModel,
    analysis: ArchitectureAnalysis,
    target_file: str,
    max_depth: Optional[int] = None,
) -> ImpactReport:
    """Compute reverse-BFS blast radius for changes to `target_file`."""
    if target_file not in graph.nodes:
        raise KeyError(f"File not found in graph: {target_file}")

    nx_graph = build_nx_graph_from_model(graph)

    visited = {target_file}
    distances: Dict[str, int] = {target_file: 0}
    next_hop: Dict[str, str] = {}
    queue = deque([target_file])

    while queue:
        curr = queue.popleft()
        curr_dist = distances[curr]
        if max_depth is not None and curr_dist >= max_depth:
            continue

        for pred in sorted(nx_graph.predecessors(curr)):
            if pred not in visited:
                visited.add(pred)
                distances[pred] = curr_dist + 1
                next_hop[pred] = curr
                queue.append(pred)

    direct_dependents: List[ImpactedFile] = []
    transitive_dependents: List[ImpactedFile] = []
    role_counts: Dict[str, int] = {}

    for fid in sorted(visited):
        if fid == target_file:
            continue

        hop = distances[fid]
        path_to_target = [fid]
        cursor = fid
        while cursor != target_file:
            cursor = next_hop[cursor]
            path_to_target.append(cursor)

        role = _resolve_role(graph, analysis, fid)
        role_counts[role] = role_counts.get(role, 0) + 1

        entry = ImpactedFile(
            file_path=fid,
            role=role,
            hop_distance=hop,
            path_to_target=path_to_target,
        )
        if hop == 1:
            direct_dependents.append(entry)
        else:
            transitive_dependents.append(entry)

    direct_dependents.sort(key=lambda item: (item.hop_distance, item.file_path))
    transitive_dependents.sort(key=lambda item: (item.hop_distance, item.file_path))

    sorted_impacted_roles = dict(
        sorted(role_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    direct_dependencies = sorted(
        n for n in nx_graph.successors(target_file) if n != target_file
    )

    total_files = len(graph.nodes)
    total_impacted_count = len(direct_dependents) + len(transitive_dependents)
    impact_percentage = (
        round((total_impacted_count / total_files) * 100.0, 2)
        if total_files > 0
        else 0.0
    )

    return ImpactReport(
        target_file=target_file,
        target_role=_resolve_role(graph, analysis, target_file),
        total_files=total_files,
        direct_dependents_count=len(direct_dependents),
        transitive_dependents_count=len(transitive_dependents),
        total_impacted_count=total_impacted_count,
        impact_percentage=impact_percentage,
        impacted_roles=sorted_impacted_roles,
        direct_dependents=direct_dependents,
        transitive_dependents=transitive_dependents,
        direct_dependencies=direct_dependencies,
    )
