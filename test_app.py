import json
import threading
import urllib.error
import urllib.request

from main_lite import make_server
from data import Dataset

logged = []
srv = make_server(Dataset(), log=logged.append)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"

def post(path, body, headers=None):
	data = body if isinstance(body, bytes) else json.dumps(body).encode()
	req = urllib.request.Request(base + path, data=data, headers=headers or {}, method="POST")
	try:
		with urllib.request.urlopen(req) as r:
			return r.status, r.headers, r.read()
	except urllib.error.HTTPError as e:
		return e.code, e.headers, e.read()

assert srv.server_address[0] == "127.0.0.1"
with urllib.request.urlopen(base + "/") as r:
	assert r.status == 200 and r.headers["Content-Type"].startswith("text/html")
s, _, b = post("/api/query", {})
assert s == 400 and json.loads(b)["error"] == "Open a JSON file first."
# Dates, decimals and booleans must serialize
s, _, b = post("/api/file", b'{"k": [{"d": "2024-01-01", "v": 1.5, "ok": true}]}', {"X-Filename": "my%20data.json"})
assert s == 200 and json.loads(b) == {"keys": ["k"], "suggested": "k"}, b
s, _, b = post("/api/table", {"key": "k"})
assert s == 200 and json.loads(b)["total"] == 1
s, _, b = post("/api/query", {})
assert s == 200 and json.loads(b)["rows"][0][0] == "2024-01-01", b
s, _, b = post("/api/info", {})
assert s == 200 and json.loads(b)["name"] == "my data" and json.loads(b)["total"] == 1, b
s, _, b = post("/api/stats", {"col": "v", "view": {}})
assert s == 200 and json.loads(b)["max"] == 1.5
s, _, b = post("/api/query", {"columns": ["nope"]})
assert s == 400 and "error" in json.loads(b)
s, h, b = post("/api/export", {"view": {}, "format": "csv"})
assert s == 200 and "my%20data.csv" in h["Content-Disposition"] and b.startswith(b"d,v"), (h, b)
s, h, b = post("/api/export", {"view": {}, "format": "xlsx"})
assert s == 200 and b[:2] == b"PK"
s, _, b = post("/api/file", b"oops")
assert s == 400 and json.loads(b)["error"] == "Unsupported or invalid JSON structure."
s, _, b = post("/api/query", {})
assert s == 200  # previous dataset still loaded
s, _, b = post("/api/query", b"not json")
assert s == 400
# NaN in the file must still give a valid JSON response
s, _, b = post("/api/file", b'[{"f": NaN}, {"f": 2}]')
assert s == 200
s, _, b = post("/api/query", {})
assert s == 200 and json.loads(b, parse_constant=lambda c: 1 / 0)["rows"] == [["nan"], [2.0]], b
# Only this app's own pages may talk to the server (DNS rebinding, cross-site POSTs)
s, _, b = post("/api/query", {}, {"Host": "evil.example:80"})
assert s == 403, s
s, _, b = post("/api/file", b"[]", {"Origin": "http://evil.example"})
assert s == 403, s
s, _, b = post("/api/query", {}, {"Origin": base})
assert s == 200, s
for path in ("/static/../app.py", "/static/..%2Fapp.py", "/static/%2e%2e/app.py", "/nope"):
	try:
		urllib.request.urlopen(base + path)
		assert False, path
	except urllib.error.HTTPError as e:
		assert e.code == 404, (path, e.code)
# Requests reach the GUI's log window
assert any('/api/query' in line for line in logged), logged
srv.shutdown()
print("ok")
