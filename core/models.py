from pydantic import BaseModel, Field
from typing import List, Dict, Any, Optional

class Dependency(BaseModel):
    """Represents a dependency between two files/nodes."""
    target_id: str
    type: str = "import"  # e.g., 'import', 'dynamic_import', etc.
    metadata: Dict[str, Any] = Field(default_factory=dict)

class FileNode(BaseModel):
    """Represents a parsed file in the codebase."""
    id: str  # Unique identifier, usually the relative path
    path: str
    name: str
    language: Optional[str] = None
    role: str = "Other"
    size: int = 0
    imports: List[str] = Field(default_factory=list)
    dependencies: List[Dependency] = Field(default_factory=list)
    file_hash: Optional[str] = None
    
    # Custom metadata or analysis results
    metadata: Dict[str, Any] = Field(default_factory=dict)

class GraphModel(BaseModel):
    """Represents the complete architecture graph of the codebase."""
    nodes: Dict[str, FileNode] = Field(default_factory=dict)
    
    def add_node(self, node: FileNode) -> None:
        self.nodes[node.id] = node
        
    def add_dependency(self, source_id: str, dependency: Dependency) -> None:
        if source_id in self.nodes:
            self.nodes[source_id].dependencies.append(dependency)
            
    def get_edges(self) -> List[Dict[str, str]]:
        edges = []
        for node_id, node in self.nodes.items():
            for dep in node.dependencies:
                edges.append({
                    "source": node_id,
                    "target": dep.target_id,
                    "type": dep.type
                })
        return edges

class ParsingReport(BaseModel):
    """Tracks errors and skips during the analysis pipeline."""
    skipped_binary: List[str] = Field(default_factory=list)
    skipped_oversized: List[str] = Field(default_factory=list)
    syntax_errors: List[str] = Field(default_factory=list)
    parser_exceptions: Dict[str, str] = Field(default_factory=dict)

class AnalysisResult(BaseModel):
    """Result of the complete analysis pipeline."""
    artifact_schema_version: str = "1.1"
    docswarm_version: str = "0.3.0"
    analysis_state: str = "complete"
    graph: GraphModel
    analysis: Any = None # Will be ArchitectureAnalysis, use Any to avoid circular import or define it here
    parsing_report: ParsingReport = Field(default_factory=ParsingReport)


class Hotspot(BaseModel):
    node: str
    metric: str
    value: float
    reason: str


class ImpactedFile(BaseModel):
    file_path: str
    role: str
    hop_distance: int
    path_to_target: List[str]


class ImpactReport(BaseModel):
    target_file: str
    target_role: str
    total_files: int
    direct_dependents_count: int
    transitive_dependents_count: int
    total_impacted_count: int
    impact_percentage: float
    impacted_roles: Dict[str, int]
    direct_dependents: List[ImpactedFile]
    transitive_dependents: List[ImpactedFile]
    direct_dependencies: List[str]


class EdgeRef(BaseModel):
    source: str
    target: str


class CycleDiff(BaseModel):
    added: List[List[str]]
    resolved: List[List[str]]
    unchanged_count: int


class ViolationSummary(BaseModel):
    rule_id: str
    severity: str
    message: str
    penalty: int
    affected_files: List[str]


class ViolationDiff(BaseModel):
    added: List[ViolationSummary]
    resolved: List[ViolationSummary]
    unchanged_count: int


class HotspotDiff(BaseModel):
    added: List[Hotspot]
    resolved: List[Hotspot]
    unchanged_count: int


class GraphDiffReport(BaseModel):
    baseline_schema_version: str
    current_schema_version: str
    baseline_analysis_state: str
    current_analysis_state: str
    baseline_health_score: int
    current_health_score: int
    health_score_delta: int
    added_files: List[str]
    removed_files: List[str]
    added_edges: List[EdgeRef]
    removed_edges: List[EdgeRef]
    cycles: CycleDiff
    violations: ViolationDiff
    hotspots: HotspotDiff
    has_regressions: bool
    regression_reasons: List[str]
