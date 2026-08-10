import os
import uuid
import json

from flask import Flask, request, jsonify, send_from_directory

import jira_graph_visualizer


app = Flask(__name__)

# --------------------------------------------------
# Directories
# --------------------------------------------------

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
GRAPH_DIR = os.path.join(BASE_DIR, "graphs")

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(GRAPH_DIR, exist_ok=True)


# --------------------------------------------------
# Health Check
# --------------------------------------------------

@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "status": "running",
        "message": "JIRA Graph Visualizer API is running"
    })


# --------------------------------------------------
# Process PDF
# --------------------------------------------------

@app.route("/api/process", methods=["POST"])
def process_pdf():

    # Check PDF
    if "pdf" not in request.files:
        return jsonify({
            "status": "error",
            "message": "PDF file is required"
        }), 400

    pdf_file = request.files["pdf"]

    if pdf_file.filename == "":
        return jsonify({
            "status": "error",
            "message": "No PDF selected"
        }), 400

    # --------------------------------------------------
    # Create unique graph ID
    # --------------------------------------------------

    graph_id = uuid.uuid4().hex[:8]

    pdf_path = os.path.join(
        UPLOAD_DIR,
        f"{graph_id}.pdf"
    )

    output_dir = os.path.join(
        GRAPH_DIR,
        graph_id
    )

    os.makedirs(output_dir, exist_ok=True)

    try:

        # --------------------------------------------------
        # Save uploaded PDF
        # --------------------------------------------------

        pdf_file.save(pdf_path)

        print(f"Received PDF: {pdf_file.filename}")

        # --------------------------------------------------
        # Load your offline vendor libraries
        # --------------------------------------------------

        vendor_assets = (
            jira_graph_visualizer.load_vendor_assets()
        )

        # --------------------------------------------------
        # Run your existing graph logic
        # --------------------------------------------------

        G, source_files = (
            jira_graph_visualizer.build_graph(
                [pdf_path]
            )
        )

        # --------------------------------------------------
        # Calculate statistics
        # --------------------------------------------------

        stats = (
            jira_graph_visualizer.compute_stats(G)
        )

        # --------------------------------------------------
        # Create Vis.js data
        # --------------------------------------------------

        nodes, edges = (
            jira_graph_visualizer.build_vis_payload(G)
        )

        # --------------------------------------------------
        # Create timeline
        # --------------------------------------------------

        timeline_items = (
            jira_graph_visualizer.build_timeline_items(G)
        )

        # --------------------------------------------------
        # Generate graph.html
        # --------------------------------------------------

        html_path = os.path.join(
            output_dir,
            "graph.html"
        )

        jira_graph_visualizer.build_html(
            nodes,
            edges,
            stats,
            source_files,
            timeline_items,
            html_path,
            vendor_assets
        )

        # --------------------------------------------------
        # Generate graph.json
        # --------------------------------------------------

        json_path = os.path.join(
            output_dir,
            "graph.json"
        )

        with open(
            json_path,
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                {
                    "nodes": nodes,
                    "edges": edges,
                    "stats": stats
                },
                f,
                indent=2
            )

        # --------------------------------------------------
        # Generate graph.graphml
        # --------------------------------------------------

        graphml_path = os.path.join(
            output_dir,
            "graph.graphml"
        )

        import networkx as nx

        G_export = nx.DiGraph()

        for node, data in G.nodes(data=True):

            clean_data = {
                key: (
                    ""
                    if value is None
                    else value
                )
                for key, value in data.items()
            }

            G_export.add_node(
                node,
                **clean_data
            )

        for src, dst, data in G.edges(
            data=True
        ):

            G_export.add_edge(
                src,
                dst,
                relation=data.get(
                    "relation",
                    "default"
                )
            )

        nx.write_graphml(
            G_export,
            graphml_path
        )

        # --------------------------------------------------
        # Delete temporary PDF
        # --------------------------------------------------

        try:
            os.remove(pdf_path)
        except OSError:
            pass

        # --------------------------------------------------
        # Create webpage URL
        # --------------------------------------------------

        graph_url = (
            request.host_url.rstrip("/")
            + f"/graph/{graph_id}"
        )

        print(
            f"Graph generated: {graph_url}"
        )

        # --------------------------------------------------
        # Return URL to AI Agent
        # --------------------------------------------------

        return jsonify({
            "status": "success",
            "graph_id": graph_id,
            "url": graph_url
        })

    except Exception as e:

        print(
            f"Error processing PDF: {e}"
        )

        # Cleanup PDF
        try:
            if os.path.exists(pdf_path):
                os.remove(pdf_path)
        except OSError:
            pass

        return jsonify({
            "status": "error",
            "message": str(e)
        }), 500


# --------------------------------------------------
# Display Graph
# --------------------------------------------------

@app.route(
    "/graph/<graph_id>",
    methods=["GET"]
)
def view_graph(graph_id):

    graph_dir = os.path.join(
        GRAPH_DIR,
        graph_id
    )

    graph_file = os.path.join(
        graph_dir,
        "graph.html"
    )

    if not os.path.exists(graph_file):

        return jsonify({
            "status": "error",
            "message": "Graph not found"
        }), 404

    return send_from_directory(
        graph_dir,
        "graph.html"
    )


# --------------------------------------------------
# Run locally
# --------------------------------------------------

if __name__ == "__main__":

    port = int(
        os.environ.get(
            "PORT",
            5000
        )
    )

    app.run(
        host="0.0.0.0",
        port=port,
        debug=True
    )