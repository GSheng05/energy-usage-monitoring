"""Serve the analysis result over HTTP for the local Node-RED flow."""

from pathlib import Path

from flask import Flask, Response, jsonify, redirect, url_for

from .config import DATABASE_PATH
from .data_loader import DataLoadError, load_readings
from .pipeline import analyze_readings


def create_app(database_path: str | Path = DATABASE_PATH) -> Flask:
    """Create the analysis API, optionally reading an isolated database."""
    app = Flask(__name__)

    @app.get("/")
    def index() -> Response:
        """Send browsers opening the server URL to the analysis result."""
        return redirect(url_for("get_analysis"))

    @app.get("/favicon.ico")
    def favicon() -> Response:
        """Acknowledge the browser's icon request without serving an icon."""
        return Response(status=204)

    @app.get("/analysis")
    def get_analysis() -> tuple[Response, int]:
        """Return the agreed dashboard payload or a separate JSON error."""
        try:
            result = analyze_readings(load_readings(database_path))
            return jsonify(result), 200
        except DataLoadError as exc:
            app.logger.warning("Analysis database unavailable: %s", exc)
            return jsonify(error="Analysis database unavailable"), 503
        except Exception:
            app.logger.exception("Unexpected analysis failure")
            return jsonify(error="Internal analysis error"), 500

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000)
