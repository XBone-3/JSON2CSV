"""Run a pasted cURL command's request from Python: parsed with shlex, never passed to a shell."""
import base64
import gzip
import re
import shlex
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zlib

class CurlError(Exception):
	"""A problem to show the user as-is."""

CURL_AGENT = "curl/8.9.1"
MAX_BYTES = 512 * 1024 * 1024  # a JSON response this big would not fit in memory as a table anyway

# Flags that take a value we don't use, so the value is not mistaken for the URL
SKIP_VALUE = {"-o", "--output", "-w", "--write-out", "--retry", "--connect-timeout", "-x", "--proxy",
	"-c", "--cookie-jar", "-D", "--dump-header", "-r", "--range", "--cacert", "--cert", "--key", "-E"}
ANSI_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "'": "'", '"': '"', "\\": "\\", "e": "\x1b", "0": "\0"}

def normalize(command):
	"""Turn the shell flavours browsers copy (bash, cmd) into text shlex can split."""
	text = command.strip()
	if '^"' in text or re.search(r"\^\r?\n", text):
		# Chrome/Edge "Copy as cURL (cmd)": ^ escapes the next character, ^ at a line end continues the line
		text = re.sub(r"\^\r?\n", " ", text)
		text = re.sub(r"\^(.)", r"\1", text)
	text = re.sub(r"\\\r?\n", " ", text)  # bash line continuations
	# $'...' (bash ANSI-C quoting, used by "Copy as cURL" for bodies with special characters)
	def ansi(m):
		body = re.sub(r"\\(x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|.)",
			lambda e: chr(int(e.group(1)[1:], 16)) if e.group(1)[0] in "xu" and len(e.group(1)) > 1 else ANSI_ESCAPES.get(e.group(1), "\\" + e.group(1)),
			m.group(1))
		return shlex.quote(body)
	return re.sub(r"\$'((?:[^'\\]|\\.)*)'", ansi, text)

def is_http(text):
	return re.match(r"https?://", text, re.I) is not None

def default(headers, name, value):
	# Header names ignore case: a copied "content-type" must not get a second, different Content-Type
	if not any(k.lower() == name.lower() for k in headers):
		headers[name] = value

def parse_curl(command):
	"""Returns dict(url, method, headers, data, insecure, timeout)."""
	try:
		args = shlex.split(normalize(command))
	except ValueError as e:
		raise CurlError(f"Could not read the command: {e}.")
	if not args or not re.fullmatch(r"curl(\.exe)?", args[0], re.I):
		raise CurlError("Paste a command that starts with curl.")
	url, method, headers, data, get, insecure, timeout = None, None, {}, [], False, False, 60
	# --flag=value is the same as --flag value
	expanded = []
	for a in args[1:]:
		name, sep, inline = a.partition("=")
		expanded += [name, inline] if a.startswith("--") and sep else [a]
	it = iter(expanded)
	def value(flag):
		v = next(it, None)
		if v is None:
			raise CurlError(f"{flag} needs a value.")
		return v
	for a in it:
		if a in ("-X", "--request"):
			method = value(a).upper()
		elif a in ("-H", "--header"):
			name, sep, v = value(a).partition(":")
			if sep:
				headers[name.strip()] = v.strip()
		elif a in ("-d", "--data", "--data-raw", "--data-binary", "--data-ascii"):
			v = value(a)
			if v.startswith("@") and a != "--data-raw":
				raise CurlError("Reading the request body from a file (@file) isn't supported. Paste the body itself.")
			data.append(v)
		elif a == "--data-urlencode":
			name, sep, v = value(a).partition("=")
			data.append(f"{name}={urllib.parse.quote(v, safe='')}" if sep else urllib.parse.quote(name, safe=""))
		elif a == "--json":
			data.append(value(a))
			default(headers, "Content-Type", "application/json")
			default(headers, "Accept", "application/json")
		elif a in ("-u", "--user"):
			headers["Authorization"] = "Basic " + base64.b64encode(value(a).encode()).decode()
		elif a in ("-b", "--cookie"):
			v = value(a)
			if "=" not in v:
				raise CurlError("Reading cookies from a file isn't supported. Paste the cookie text itself.")
			headers["Cookie"] = v
		elif a in ("-A", "--user-agent"):
			headers["User-Agent"] = value(a)
		elif a in ("-e", "--referer"):
			headers["Referer"] = value(a)
		elif a in ("-G", "--get"):
			get = True
		elif a in ("-k", "--insecure"):
			insecure = True
		elif a in ("-m", "--max-time"):
			try:
				timeout = float(value(a))
			except ValueError:
				raise CurlError(f"{a} needs a number of seconds.")
		elif a == "--url":
			url = value(a)
		elif a in ("-F", "--form", "-T", "--upload-file"):
			raise CurlError(f"File uploads ({a}) aren't supported.")
		elif a in SKIP_VALUE:
			value(a)
		elif a.startswith("-"):
			continue  # display options (-s, -L, --compressed…) don't change the response; unknown flags are skipped too
		elif url is None or (is_http(a) and not is_http(url)):
			url = a  # an unknown option's value (--max-redirs 5) may land here first; a real http(s) URL replaces it
	if not url:
		raise CurlError("No URL found in the command.")
	if not is_http(url):
		if "://" in url:
			raise CurlError("Only http and https URLs are supported.")
		url = "http://" + url  # curl's default for a bare host
	body = "&".join(data) if data else None
	if get and body is not None:
		url += ("&" if "?" in url else "?") + body
		body = None
	if body is not None:
		default(headers, "Content-Type", "application/x-www-form-urlencoded")  # what curl -d sends
	return {"url": url, "method": method or ("POST" if body is not None else "GET"), "headers": headers,
		"data": body, "insecure": insecure, "timeout": timeout}

def label(url):
	"""A short name for the data: the last path part that reads as a name, else its host.

	APIs often end the path with values (/getDocuments/7925/"null"/"Y"); the name is the part before them."""
	parts = urllib.parse.urlsplit(url)
	names = [p for p in map(urllib.parse.unquote, parts.path.split("/")) if re.fullmatch(r"[A-Za-z][\w.-]+", p)]
	return names[-1] if names else parts.hostname or "api"

def fetch(req):
	"""Make the request; returns the response body. Raises CurlError with what went wrong."""
	headers = {k: v for k, v in req["headers"].items() if k.lower() not in ("accept-encoding", "content-length", "host")}
	headers["Accept-Encoding"] = "gzip, deflate"  # only what we can decode (a copied header may ask for br or zstd)
	# Send what curl would: firewalls such as Cloudflare refuse Python's default agent (error code 1010)
	default(headers, "User-Agent", CURL_AGENT)
	data = req["data"].encode() if req["data"] is not None else None
	r = urllib.request.Request(req["url"], data=data, headers=headers, method=req["method"])
	ctx = ssl._create_unverified_context() if req["insecure"] else None  # curl -k: the user asked to skip the check
	try:
		with urllib.request.urlopen(r, timeout=req["timeout"], context=ctx) as res:
			raw = res.read(MAX_BYTES + 1)
			encoding = (res.headers.get("Content-Encoding") or "").lower()
			ctype = res.headers.get("Content-Type") or ""
	except urllib.error.HTTPError as e:
		detail = e.read(300).decode("utf-8", "replace").strip()
		raise CurlError(f"The API answered {e.code} {e.reason}" + (f": {detail}" if detail else "."))
	except urllib.error.URLError as e:
		raise CurlError(f"Could not reach {urllib.parse.urlsplit(req['url']).netloc}: {e.reason}")
	except TimeoutError:
		raise CurlError(f"The API did not answer within {req['timeout']:g} seconds.")
	if len(raw) > MAX_BYTES:
		raise CurlError("The response is larger than 512 MB.")
	try:
		if encoding == "gzip":
			raw = gzip.decompress(raw)
		elif encoding == "deflate":
			raw = zlib.decompress(raw, -zlib.MAX_WBITS) if raw[:1] != b"\x78" else zlib.decompress(raw)
	except (OSError, zlib.error):
		raise CurlError("The response could not be decompressed.")
	if raw.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] not in (b"{", b"["):
		start = raw[:120].decode("utf-8", "replace").strip()
		raise CurlError(f"The response isn't JSON ({ctype or 'no content type'}): {start}")
	return raw
