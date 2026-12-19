import gzip
import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from fetch import CurlError, fetch, label, parse_curl

def fails(command, start):
	try:
		parse_curl(command)
		assert False, command
	except CurlError as e:
		assert str(e).startswith(start), (command, str(e))

# --- parsing: the shapes browsers' "Copy as cURL" produce
r = parse_curl("curl 'https://api.example.com/v1/items?page=2' -H 'accept: application/json' -H 'authorization: Bearer abc' --compressed")
assert r["url"] == "https://api.example.com/v1/items?page=2" and r["method"] == "GET"
assert r["headers"] == {"accept": "application/json", "authorization": "Bearer abc"} and r["data"] is None
# bash line continuations and $'...' bodies
r = parse_curl("curl 'https://x.test/q' \\\n  -H 'content-type: application/json' \\\n  --data-raw $'{\"a\":\"it\\'s\\\\n\"}'")
assert r["method"] == "POST" and r["data"] == '{"a":"it\'s\\n"}', r["data"]
assert r["headers"]["content-type"] == "application/json" and "Content-Type" not in r["headers"]
# Windows cmd flavour: ^ escapes and ^ line continuations
r = parse_curl('curl ^"https://x.test/a?b=1^&c=2^" ^\n  -H ^"accept: */*^" ^\n  --data-raw ^"^{^\\^"k^\\^":1^}^"')
assert r["url"] == "https://x.test/a?b=1&c=2" and r["headers"] == {"accept": "*/*", "Content-Type": "application/x-www-form-urlencoded"}, r
assert r["data"] == '{"k":1}', r["data"]
# -X, -u, -b, -G, --json, --flag=value, -k, -m, curl.exe, bare host
r = parse_curl("curl.exe -X put --url=https://x.test/p -u user:pw -b 'sid=1' -k -m 5 --json '{\"x\":1}'")
assert r["method"] == "PUT" and r["url"] == "https://x.test/p" and r["insecure"] and r["timeout"] == 5
assert r["headers"]["Authorization"] == "Basic dXNlcjpwdw==" and r["headers"]["Cookie"] == "sid=1"
assert r["headers"]["Content-Type"] == "application/json" and r["data"] == '{"x":1}'
r = parse_curl("curl -G https://x.test/s -d q=a --data-urlencode 'name=a b&c'")
assert r["method"] == "GET" and r["url"] == "https://x.test/s?q=a&name=a%20b%26c" and r["data"] is None, r
assert parse_curl("curl example.com/x")["url"] == "http://example.com/x"
# Output options take a value that must not be read as the URL
assert parse_curl("curl -o out.json -w '%{http_code}' https://x.test/u")["url"] == "https://x.test/u"
fails("wget https://x.test", "Paste a command that starts with curl")
fails("curl -H 'a: b'", "No URL found")
fails("curl ftp://x.test/f", "Only http and https")
fails("curl -F file=@a.json https://x.test", "File uploads")
fails("curl -d @body.json https://x.test", "Reading the request body from a file")
fails("curl 'https://x.test", "Could not read the command")
assert label("https://api.example.com/v1/items?x=1") == "items" and label("https://api.example.com/") == "api.example.com"
# Trailing values are skipped: the real API from the 1010 bug was named "Y"
assert label('https://x.test/EBS/20D/getDocumentsForReceiving/7925/%22null%22/%22Y%22') == "getDocumentsForReceiving"
# An unknown option's value is not kept as the URL once the real one comes
assert parse_curl("curl --max-redirs 5 https://x.test/u")["url"] == "https://x.test/u"
assert parse_curl("curl https://x.test/u --max-redirs 5")["url"] == "https://x.test/u"

# --- fetching, against a local server
seen = {}
class API(BaseHTTPRequestHandler):
	def log_message(self, *a):
		pass
	def reply(self, code, body, headers=()):
		self.send_response(code)
		for k, v in headers:
			self.send_header(k, v)
		self.send_header("Content-Length", str(len(body)))
		self.end_headers()
		self.wfile.write(body)
	def do_GET(self):
		seen["headers"] = dict(self.headers)
		path = self.path.split("?")[0]
		if path == "/gz":
			return self.reply(200, gzip.compress(b'{"data": [{"a": 1}], "count": 1}'), [("Content-Encoding", "gzip")])
		if path == "/html":
			return self.reply(200, b"<html>login</html>", [("Content-Type", "text/html")])
		if path == "/denied":
			return self.reply(401, b'{"error": "bad token"}')
		self.reply(200, b'[{"a": 1}]')
	def do_POST(self):
		seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
		self.reply(200, b'[{"ok": true}]')

api = ThreadingHTTPServer(("127.0.0.1", 0), API)
threading.Thread(target=api.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{api.server_address[1]}"

# A copied accept-encoding asking for br/zstd is replaced by what we can decode
assert fetch(parse_curl(f"curl {base}/gz -H 'accept-encoding: gzip, deflate, br, zstd'")) == b'{"data": [{"a": 1}], "count": 1}'
assert seen["headers"]["Accept-Encoding"] == "gzip, deflate"
# curl's agent unless the command sets one (Cloudflare blocks Python's default with "error code: 1010")
assert seen["headers"]["User-Agent"] == "curl/8.9.1", seen["headers"]
fetch(parse_curl(f"curl {base}/x -H 'user-agent: Mozilla/5.0'"))
assert seen["headers"]["User-Agent"] == "Mozilla/5.0", seen["headers"]
assert fetch(parse_curl(f"curl {base}/p -d 'x=1'")) == b'[{"ok": true}]' and seen["body"] == b"x=1"
for path, start in (("/html", "The response isn't JSON (text/html): <html>login"), ("/denied", 'The API answered 401 Unauthorized: {"error": "bad token"}')):
	try:
		fetch(parse_curl(f"curl {base}{path}"))
		assert False, path
	except CurlError as e:
		assert str(e).startswith(start), str(e)
try:
	fetch(parse_curl("curl http://127.0.0.1:1/x"))
	assert False
except CurlError as e:
	assert str(e).startswith("Could not reach 127.0.0.1:1"), str(e)

# --- the explorer endpoint: loads the response like a file, logs the URL without query or headers
from data import Dataset
from main_lite import make_server
logged = []
srv = make_server(Dataset(), log=logged.append)
threading.Thread(target=srv.serve_forever, daemon=True).start()
def post(body):
	req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/api/curl", data=json.dumps(body).encode(), method="POST")
	try:
		with urllib.request.urlopen(req) as res:
			return res.status, json.loads(res.read())
	except urllib.error.HTTPError as e:
		return e.code, json.loads(e.read())
s, b = post({"command": f"curl '{base}/gz?token=secret' -H 'Authorization: Bearer hidden'"})
assert s == 200 and b == {"keys": ["data", "count"], "suggested": "data", "name": "gz"}, b
assert not any("secret" in line or "hidden" in line for line in logged) and any("cURL GET" in line for line in logged), logged
s, b = post({"command": f"curl {base}/denied"})
assert s == 400 and b["error"].startswith("The API answered 401"), b
s, b = post({"command": "ls -la"})
assert s == 400 and b["error"] == "Paste a command that starts with curl.", b
srv.shutdown()
api.shutdown()
print("ok")
