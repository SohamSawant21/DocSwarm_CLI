import json
from pathlib import Path
from core.models import AnalysisResult

class HTMLReporter:
    @staticmethod
    def export(result: AnalysisResult, output_dir: str = ".docswarm"):
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        
        file_path = out_path / "interactive_report.html"
        if not file_path.resolve().is_relative_to(Path(output_dir).resolve()):
            raise ValueError("Output path escapes target directory")
        
        # Serialize and escape payload
        data = result.model_dump()
        json_str = json.dumps(data)
        
        # Safe escape for script blocks
        json_str = json_str.replace("<", "\\u003c")
        json_str = json_str.replace(">", "\\u003e")
        json_str = json_str.replace("&", "\\u0026")
        
        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>DocSwarm Architecture Report</title>
    <style>
        body {{ margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; overflow: hidden; background: #1e1e1e; color: #e6e6e6; }}
        #info {{ position: absolute; top: 12px; left: 12px; background: rgba(18,18,18,0.85); border: 1px solid #333; padding: 8px 12px; border-radius: 6px; font-size: 13px; pointer-events: none; }}
        #legend {{ position: absolute; bottom: 12px; left: 12px; background: rgba(18,18,18,0.85); border: 1px solid #333; padding: 8px 12px; border-radius: 6px; font-size: 12px; display: flex; flex-wrap: wrap; gap: 10px; max-width: 70vw; }}
        .legend-item {{ display: inline-flex; align-items: center; gap: 6px; }}
        .legend-swatch {{ width: 10px; height: 10px; border-radius: 50%; display: inline-block; border: 1px solid rgba(255,255,255,0.4); }}
        canvas {{ display: block; }}
    </style>
</head>
<body>
    <div id="info">Hover over a node</div>
    <div id="legend"></div>
    <canvas id="graphCanvas"></canvas>
    <script id="docswarm-data" type="application/json">{json_str}</script>
    <script>
        const rawData = document.getElementById('docswarm-data').textContent;
        const data = JSON.parse(rawData);
        
        const canvas = document.getElementById('graphCanvas');
        const ctx = canvas.getContext('2d');
        let width = window.innerWidth;
        let height = window.innerHeight;
        canvas.width = width;
        canvas.height = height;
        
        const ROLE_COLORS = {{
            'Controller': '#4ea1ff',
            'Service': '#3ddc97',
            'Model': '#ffb84d',
            'Repository': '#b388ff',
            'Utility': '#56cfe1',
            'Component': '#ff6b9d',
            'Entry Point': '#ffd166',
            'Unknown': '#8d99ae',
            'Other': '#8d99ae'
        }};
        const FALLBACK_PALETTE = ['#64dfdf', '#f78c6b', '#c77dff', '#80ed99', '#f9c74f', '#90be6d'];
        function getRoleColor(roleName) {{
            if (ROLE_COLORS[roleName]) return ROLE_COLORS[roleName];
            let hash = 0;
            for (let i = 0; i < roleName.length; i++) {{
                hash = ((hash << 5) - hash) + roleName.charCodeAt(i);
                hash |= 0;
            }}
            return FALLBACK_PALETTE[Math.abs(hash) % FALLBACK_PALETTE.length];
        }}
        
        // Build graph
        const nodes = [];
        const edges = [];
        const nodeMap = {{}};
        const roleClassifications = (data.analysis && data.analysis.role_classifications) || {{}};
        
        // Deterministic sorting of node IDs for consistent initial positions
        const sortedNodeIds = Object.keys(data.graph.nodes).sort();
        
        // Seeded RNG for deterministic positions
        let seed = 12345;
        function random() {{
            seed = (seed * 9301 + 49297) % 233280;
            return seed / 233280;
        }}
        
        const activeRoles = new Set();
        for (const id of sortedNodeIds) {{
            const node = data.graph.nodes[id];
            const classified = roleClassifications[id];
            const roleName = (classified && classified.role) || node.role || 'Other';
            activeRoles.add(roleName);
            const n = {{
                id: id,
                name: node.name,
                role: roleName,
                color: getRoleColor(roleName),
                x: random() * width,
                y: random() * height,
                vx: 0,
                vy: 0
            }};
            nodes.push(n);
            nodeMap[id] = n;
        }}
        
        // Populate restrained role legend
        const legendEl = document.getElementById('legend');
        for (const roleName of Array.from(activeRoles).sort()) {{
            const item = document.createElement('span');
            item.className = 'legend-item';
            const swatch = document.createElement('span');
            swatch.className = 'legend-swatch';
            swatch.style.background = getRoleColor(roleName);
            const label = document.createElement('span');
            label.textContent = roleName;
            item.appendChild(swatch);
            item.appendChild(label);
            legendEl.appendChild(item);
        }}
        
        for (const node of nodes) {{
            const rawNode = data.graph.nodes[node.id];
            for (const dep of rawNode.dependencies) {{
                if (dep.type === 'import' && nodeMap[dep.target_id]) {{
                    edges.push({{ source: node, target: nodeMap[dep.target_id] }});
                }}
            }}
        }}
        
        // Bounded cooled force layout
        let alpha = 1.0;
        const alphaDecay = 0.02;
        const minAlpha = 0.01;
        const maxFrames = 300;
        const velocityThreshold = 0.05;
        let frameCount = 0;
        let simulationActive = nodes.length > 0;
        
        function simulationStep() {{
            if (nodes.length === 0) return 0;
            const k = Math.sqrt((width * height) / nodes.length) || 100;
            
            // Repulsion
            for (let i = 0; i < nodes.length; i++) {{
                for (let j = i + 1; j < nodes.length; j++) {{
                    const u = nodes[i];
                    const v = nodes[j];
                    const dx = u.x - v.x;
                    const dy = u.y - v.y;
                    const distSq = dx * dx + dy * dy;
                    if (distSq > 0 && distSq < k * k * 10) {{
                        const dist = Math.sqrt(distSq);
                        const force = ((k * k) / dist) * alpha;
                        const fx = (dx / dist) * force;
                        const fy = (dy / dist) * force;
                        u.vx += fx;
                        u.vy += fy;
                        v.vx -= fx;
                        v.vy -= fy;
                    }}
                }}
            }}
            
            // Attraction
            for (const edge of edges) {{
                const u = edge.source;
                const v = edge.target;
                const dx = v.x - u.x;
                const dy = v.y - u.y;
                const dist = Math.sqrt(dx * dx + dy * dy);
                if (dist > 0) {{
                    const force = ((dist * dist) / k) * alpha;
                    const fx = (dx / dist) * force;
                    const fy = (dy / dist) * force;
                    u.vx += fx;
                    u.vy += fy;
                    v.vx -= fx;
                    v.vy -= fy;
                }}
            }}
            
            // Gravity to center
            const cx = width / 2;
            const cy = height / 2;
            for (const node of nodes) {{
                const dx = cx - node.x;
                const dy = cy - node.y;
                node.vx += dx * 0.05 * alpha;
                node.vy += dy * 0.05 * alpha;
            }}
            
            // Update positions with damping
            let maxSpeed = 0;
            for (const node of nodes) {{
                node.vx *= 0.75;
                node.vy *= 0.75;
                const stepX = node.vx * 0.1;
                const stepY = node.vy * 0.1;
                node.x += stepX;
                node.y += stepY;
                const speed = Math.sqrt(stepX * stepX + stepY * stepY);
                if (speed > maxSpeed) maxSpeed = speed;
            }}
            alpha *= (1 - alphaDecay);
            return maxSpeed;
        }}
        
        let hoveredNode = null;
        
        function render() {{
            ctx.clearRect(0, 0, width, height);
            
            // Draw edges
            ctx.strokeStyle = '#4a4a4a';
            ctx.lineWidth = 1;
            for (const edge of edges) {{
                ctx.beginPath();
                ctx.moveTo(edge.source.x, edge.source.y);
                ctx.lineTo(edge.target.x, edge.target.y);
                ctx.stroke();
            }}
            
            // Draw nodes
            for (const node of nodes) {{
                ctx.beginPath();
                ctx.arc(node.x, node.y, node === hoveredNode ? 12 : 9, 0, 2 * Math.PI);
                ctx.fillStyle = node.color;
                ctx.fill();
                ctx.lineWidth = node === hoveredNode ? 2.5 : 1;
                ctx.strokeStyle = node === hoveredNode ? '#fff' : '#222';
                ctx.stroke();
            }}
        }}
        
        window.addEventListener('resize', () => {{
            width = window.innerWidth;
            height = window.innerHeight;
            canvas.width = width;
            canvas.height = height;
            render();
        }});
        
        canvas.addEventListener('mousemove', (e) => {{
            const rect = canvas.getBoundingClientRect();
            const mouseX = e.clientX - rect.left;
            const mouseY = e.clientY - rect.top;
            
            let nextHovered = null;
            for (const node of nodes) {{
                const dx = mouseX - node.x;
                const dy = mouseY - node.y;
                if (dx * dx + dy * dy < 400) {{
                    nextHovered = node;
                    break;
                }}
            }}
            
            if (nextHovered !== hoveredNode) {{
                hoveredNode = nextHovered;
                if (hoveredNode) {{
                    document.getElementById('info').textContent = hoveredNode.id + ' (' + hoveredNode.role + ')';
                }} else {{
                    document.getElementById('info').textContent = 'Hover over a node';
                }}
                render();
            }}
        }});
        
        function animate() {{
            if (!simulationActive) {{
                render();
                return;
            }}
            let maxSpeed = 0;
            for (let i = 0; i < 3; i++) {{
                maxSpeed = simulationStep();
            }}
            frameCount += 1;
            render();
            if (frameCount >= maxFrames || alpha < minAlpha || (frameCount > 10 && maxSpeed < velocityThreshold)) {{
                simulationActive = false;
                return;
            }}
            requestAnimationFrame(animate);
        }}
        
        animate();
    </script>
</body>
</html>"""
        
        file_path.write_text(html_content, encoding="utf-8")
        return str(file_path)
