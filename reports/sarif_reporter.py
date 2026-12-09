import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from architecture.analyzer import canonicalize_cycle
from core.models import AnalysisResult


_SEVERITY_TO_SARIF_LEVEL = {
    "critical": "error",
    "high": "error",
    "medium": "warning",
    "low": "note",
}


def _to_sarif_location(uri: str, location_id: Optional[int] = None) -> Dict[str, Any]:
    loc: Dict[str, Any] = {
        "physicalLocation": {
            "artifactLocation": {
                "uri": uri.replace("\\", "/"),
                "uriBaseId": "%SRCROOT%",
            },
            "region": {"startLine": 1},
        }
    }
    if location_id is not None:
        loc["id"] = location_id
    return loc


class SARIFReporter:
    """Exports architectural findings as OASIS SARIF 2.1.0 JSON."""

    SCHEMA_URI = "https://json.schemastore.org/sarif-2.1.0.json"
    SARIF_VERSION = "2.1.0"
    INFORMATION_URI = "https://github.com/SohamSawant21/DocSwarm_CLI"

    @staticmethod
    def build_sarif_dict(result: AnalysisResult) -> Dict[str, Any]:
        rules_by_id: Dict[str, Dict[str, Any]] = {}
        results: List[Dict[str, Any]] = []

        analysis = result.analysis
        violations = analysis.violations if analysis else []
        cycles = analysis.cycles if analysis else []

        for v in violations:
            level = _SEVERITY_TO_SARIF_LEVEL.get(v.severity.lower(), "warning")
            if v.rule_id not in rules_by_id:
                rules_by_id[v.rule_id] = {
                    "id": v.rule_id,
                    "shortDescription": {"text": v.reason or v.message},
                    "defaultConfiguration": {"level": level},
                }

            sorted_files = sorted(f.replace("\\", "/") for f in v.affected_files)
            entry: Dict[str, Any] = {
                "ruleId": v.rule_id,
                "level": level,
                "message": {"text": v.message},
                "locations": [_to_sarif_location(sorted_files[0])] if sorted_files else [],
            }
            if len(sorted_files) > 1:
                entry["relatedLocations"] = [
                    _to_sarif_location(uri, location_id=idx)
                    for idx, uri in enumerate(sorted_files[1:], start=1)
                ]
            results.append(entry)

        if len(cycles) > 0:
            rules_by_id["ARCH-CYCLE"] = {
                "id": "ARCH-CYCLE",
                "shortDescription": {"text": "Circular dependency detected"},
                "defaultConfiguration": {"level": "warning"},
            }
            canonical_cycles = sorted(
                [canonicalize_cycle([n.replace("\\", "/") for n in c]) for c in cycles if c],
                key=tuple,
            )
            for cycle in canonical_cycles:
                closed_loop = cycle + [cycle[0]]
                entry = {
                    "ruleId": "ARCH-CYCLE",
                    "level": "warning",
                    "message": {"text": f"Circular dependency: {' -> '.join(closed_loop)}"},
                    "locations": [_to_sarif_location(cycle[0])],
                }
                if len(cycle) > 1:
                    entry["relatedLocations"] = [
                        _to_sarif_location(uri, location_id=idx)
                        for idx, uri in enumerate(cycle[1:], start=1)
                    ]
                results.append(entry)

        sorted_rules = sorted(rules_by_id.values(), key=lambda r: r["id"])
        sorted_results = sorted(
            results,
            key=lambda r: (
                r["ruleId"],
                r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
                if r["locations"]
                else "",
                r["message"]["text"],
            ),
        )

        return {
            "$schema": SARIFReporter.SCHEMA_URI,
            "version": SARIFReporter.SARIF_VERSION,
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "DocSwarm CLI",
                            "version": result.docswarm_version,
                            "informationUri": SARIFReporter.INFORMATION_URI,
                            "rules": sorted_rules,
                        }
                    },
                    "results": sorted_results,
                }
            ],
        }

    @staticmethod
    def export(
        result: AnalysisResult,
        output_path: Path,
        allowed_root: Optional[Path] = None,
    ) -> Path:
        out_file = Path(output_path)
        if allowed_root is not None:
            if not out_file.resolve().is_relative_to(Path(allowed_root).resolve()):
                raise ValueError("Output path escapes target directory")

        out_file.parent.mkdir(parents=True, exist_ok=True)
        payload = SARIFReporter.build_sarif_dict(result)
        out_file.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return out_file
