import json
import os
import sys
import tempfile
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from data import DataError, Dataset

# Fixed types: Windows registry mimetypes can serve .js as text/plain, which browsers refuse to run
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}

def static_dir():
	# PyInstaller unpacks bundled data under sys._MEIPASS
	return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "static")

def make_server(ds, port=0):
	class Handler(BaseHTTPRequestHandler):
		def log_message(self, *args):
			pass

		def send(self, status, body, ctype="application/json", headers=()):
			self.send_response(status)
			self.send_header("Content-Type", ctype)
			self.send_header("Content-Length", str(len(body)))
			for k, v in headers:
				self.send_header(k, v)
			self.end_headers()
			self.wfile.write(body)

		def send_json(self, status, obj):
			self.send(status, json.dumps(obj, default=str).encode())

		def foreign(self):
			# Only pages served by this server may use it: a Host check stops DNS rebinding,
			# an Origin check stops other sites posting to 127.0.0.1
			port = self.server.server_address[1]
			hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
			origin = self.headers.get("Origin")
			if self.headers.get("Host") not in hosts or (origin and origin not in {f"http://{h}" for h in hosts}):
				self.send(403, b"Forbidden", "text/plain")
				return True
			return False

		def do_GET(self):
			if self.foreign():
				return
			path = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)
			if path == "/":
				path = "/static/index.html"
			root = os.path.realpath(static_dir())
			rel = path[len("/static/"):] if path.startswith("/static/") else ""
			# Reject drive letters and absolute or UNC paths before touching the filesystem (realpath on \\host would reach out over SMB)
			if not rel or ":" in rel or "\\" in rel or rel.startswith("/"):
				return self.send(404, b"Not found", "text/plain")
			full = os.path.realpath(os.path.join(root, rel))
			# realpath + prefix check blocks ../ escapes, encoded or not
			if not full.startswith(root + os.sep) or not os.path.isfile(full):
				return self.send(404, b"Not found", "text/plain")
			with open(full, "rb") as f:
				body = f.read()
			self.send(200, body, TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))

		def do_POST(self):
			if self.foreign():
				return
			try:
				raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
				path = urllib.parse.urlsplit(self.path).path
				if path == "/api/file":
					name = urllib.parse.unquote(self.headers.get("X-Filename") or "data.json")
					return self.send_json(200, ds.open_bytes(raw, name))
				try:
					body = json.loads(raw or b"{}")
				except ValueError:
					raise DataError("Request body is not valid JSON.")
				if not isinstance(body, dict):
					raise DataError("Request body must be a JSON object.")
				if path == "/api/table":
					return self.send_json(200, ds.choose_key(body.get("key")))
				if path == "/api/query":
					return self.send_json(200, ds.query(body))
				if path == "/api/stats":
					return self.send_json(200, ds.stats(body.get("col"), body.get("view") or {}))
				if path == "/api/export":
					return self.export(body.get("view") or {}, body.get("format"))
				self.send_json(404, {"error": "Not found"})
			except DataError as e:
				self.send_json(400, {"error": str(e)})
			except Exception as e:
				self.send_json(500, {"error": f"{type(e).__name__}: {e}"})

		def export(self, view, fmt):
			if fmt not in ("csv", "xlsx"):
				raise DataError(f"Unknown format: {fmt}")
			fd, tmp = tempfile.mkstemp(suffix="." + fmt)
			os.close(fd)
			try:
				ds.export(view, fmt, tmp)
				with open(tmp, "rb") as f:
					body = f.read()
			finally:
				os.remove(tmp)
			name = f"{ds.name or 'data'}.{fmt}"
			ascii_name = name.encode("ascii", "replace").decode().replace('"', "_")
			disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}"
			ctype = "text/csv; charset=utf-8" if fmt == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
			self.send(200, body, ctype, [("Content-Disposition", disposition)])

	return ThreadingHTTPServer(("127.0.0.1", port), Handler)

def main():
	srv = make_server(Dataset())
	url = f"http://127.0.0.1:{srv.server_address[1]}/"
	print(f"JSON2CSV running at {url} - close this window to stop")
	webbrowser.open(url)
	try:
		srv.serve_forever()
	except KeyboardInterrupt:
		pass

if __name__ == "__main__":
	main()
