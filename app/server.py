import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from app.store import DataStore, ToolError
from app.tools import TOOL_SCHEMAS, execute_tool

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = ROOT_DIR / "data"
DEFAULT_LOG_PATH = ROOT_DIR / "actions_log.jsonl"


class ToolHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send_json(self, status, body):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ToolError("invalid_request", "Malformed JSON request body.")

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/tools":
            self._send_json(200, {"tools": TOOL_SCHEMAS})
            return
        self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": f"Unknown route '{path}'."}})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/reset":
            self.server.store.reset()
            self._send_json(200, {"ok": True, "data": {"reset": True}})
            return

        if path.startswith("/tools/") and len(path) > len("/tools/"):
            tool_name = path[len("/tools/"):]
            if "/" not in tool_name:
                try:
                    payload = self._read_json()
                    data = execute_tool(self.server.store, tool_name, payload)
                    self._send_json(200, {"ok": True, "data": data})
                except ToolError as err:
                    self._send_json(200, {"ok": False, "error": {"code": err.code, "message": err.message}})
                return

        self._send_json(404, {"ok": False, "error": {"code": "not_found", "message": f"Unknown route '{path}'."}})

    def log_message(self, format, *args):
        return


def create_server(host="0.0.0.0", port=8000, data_dir=None, log_path=None):
    server = ThreadingHTTPServer((host, port), ToolHandler)
    server.store = DataStore(data_dir or DEFAULT_DATA_DIR, log_path or DEFAULT_LOG_PATH)
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    args = parser.parse_args()

    srv = create_server(host=args.host, port=args.port)
    print(f"Listening on http://{args.host}:{args.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
