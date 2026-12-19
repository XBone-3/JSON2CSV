import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.parse
import webbrowser
from tkinter import filedialog, font as tkfont, messagebox, ttk
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import csv
import io
from openpyxl import Workbook

def determine_json_structure(data):
	if isinstance(data, list):
		return 'list'
	elif isinstance(data, dict):
		return 'dict'
	else:
		return 'unknown'

def load_json(file_path):
	try:
		# utf-8-sig also reads UTF-8 files saved with a BOM (e.g. by Notepad)
		with open(file_path, 'r', encoding='utf-8-sig') as f:
			data = json.load(f)
	except (json.JSONDecodeError, UnicodeDecodeError):
		data = None
	return data

def dict_table(items):
	# Headers from every item in first-seen order; rows looked up by name so key order and missing keys can't shift columns.
	headers = list(dict.fromkeys(k for item in items for k in item))
	return headers, [[item.get(h) for h in headers] for item in items]

def get_table_data(data, json_type, data_key=None):
	# A dict root just points at the list to convert; the same list rules apply either way.
	if json_type == 'dict':
		data = data.get(data_key)
	if isinstance(data, list) and data:
		if isinstance(data[0], list):
			return data[0], data[1:]
		if isinstance(data[0], dict):
			return dict_table(data)
	return [], []

def cell(v):
	# Nested values become JSON text: openpyxl rejects dict/list cells, and csv would write Python repr
	return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v

def save_to_excel(path, headers, rows):
	# write_only streams rows to disk, so large exports don't hold the whole sheet in memory
	wb = Workbook(write_only=True)
	ws = wb.create_sheet()
	ws.append(headers)
	for row in rows:
		ws.append([cell(v) for v in row])
	wb.save(path)

def write_csv(f, headers, rows):
	writer = csv.writer(f)
	writer.writerow(headers)
	writer.writerows(rows)

def save_to_csv(path, headers, rows):
	with open(path, 'w', newline='', encoding='utf-8') as f:
		write_csv(f, headers, rows)

def copy_to_clipboard(root, headers, rows):
	# Same writer as the file export, so commas, quotes and line breaks in values are quoted properly
	output = io.StringIO()
	write_csv(output, headers, rows)
	root.clipboard_clear()
	root.clipboard_append(output.getvalue())
	messagebox.showinfo("Copied", "Data copied to clipboard as CSV.")

# Fixed types: Windows registry mimetypes can serve .js as text/plain, which browsers refuse to run
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8"}

def static_dir():
	# PyInstaller unpacks bundled data under sys._MEIPASS
	return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "static")

def make_server(ds, port=0, log=None):
	from data import DataError  # not at top: data imports this module

	class Handler(BaseHTTPRequestHandler):
		def log_message(self, fmt, *args):
			# Called from server threads; log must be thread-safe (the GUI passes a queue's put)
			if log:
				log(f"{self.log_date_time_string()}  {fmt % args}")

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
				if path == "/api/curl":
					from fetch import CurlError, fetch, label, parse_curl
					try:
						req = parse_curl(body.get("command") or "")
						raw = fetch(req)
					except CurlError as e:
						raise DataError(str(e))
					# The command may hold tokens: only the URL goes to the log, never the headers or body
					if log:
						log(f"{self.log_date_time_string()}  cURL {req['method']} {req['url'].split('?')[0]}")
					return self.send_json(200, {**ds.open_bytes(raw, label(req["url"])), "name": label(req["url"])})
				if path == "/api/info":
					return self.send_json(200, ds.info())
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

# Same palette as static/app.css, so the window and the web explorer look like one app
LIGHT = dict(paper="#eef1f5", surface="#ffffff", surface_2="#f6f8fb", line="#d7dde6", line_strong="#b9c2cf",
	ink="#1b2433", muted="#5b6577", focus="#2f5bd3", focus_hover="#2848b3", focus_soft="#e3eafb", danger="#b42318", on_focus="#ffffff")
DARK = dict(paper="#12161d", surface="#1a2029", surface_2="#212834", line="#2e3746", line_strong="#445064",
	ink="#e6eaf0", muted="#98a2b3", focus="#7c9cf5", focus_hover="#6984d0", focus_soft="#233050", danger="#f97066", on_focus="#0e1420")

def windows_dark_mode():
	# The page follows prefers-color-scheme; this is the setting Windows feeds it from
	try:
		import winreg
		with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
			return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
	except (ImportError, OSError):
		return False

def apply_theme(root):
	c = DARK if windows_dark_mode() else LIGHT
	families = set(tkfont.families(root))
	pick = lambda *names: next((n for n in names if n in families), "TkDefaultFont")
	ui = pick("Segoe UI Variable Text", "Segoe UI")
	f = dict(ui=(ui, 10), bold=(ui, 10, "bold"), label=(pick("Bahnschrift", ui), 12, "bold"),
		brand=(pick("Bahnschrift", ui), 16, "bold"), mono=(pick("Cascadia Mono", "Consolas", "Courier New"), 9))
	root.configure(bg=c["paper"])
	# The combobox dropdown is a plain Tk listbox, styled through the option database
	root.option_add("*TCombobox*Listbox.background", c["surface"])
	root.option_add("*TCombobox*Listbox.foreground", c["ink"])
	root.option_add("*TCombobox*Listbox.selectBackground", c["focus"])
	root.option_add("*TCombobox*Listbox.selectForeground", c["on_focus"])
	root.option_add("*TCombobox*Listbox.font", f["ui"])

	s = ttk.Style(root)
	s.theme_use("clam")  # the native Windows theme ignores colours; clam takes them all
	flat = lambda bg: dict(background=bg, lightcolor=bg, darkcolor=bg)  # clam draws a bevel in these
	s.configure(".", foreground=c["ink"], font=f["ui"], bordercolor=c["line_strong"], focuscolor=c["focus"],
		troughcolor=c["surface"], selectbackground=c["focus"], selectforeground=c["on_focus"], insertcolor=c["ink"], **flat(c["paper"]))
	for name, bg in (("TFrame", c["paper"]), ("Card.TFrame", c["surface"]), ("TLabel", c["paper"]), ("Card.TLabel", c["surface"])):
		s.configure(name, background=bg)
	s.configure("Muted.TLabel", background=c["surface"], foreground=c["muted"])
	s.configure("Title.TLabel", background=c["surface"], font=f["label"])
	s.configure("Brand.TLabel", background=c["surface"], font=f["brand"])
	s.configure("Brace.TLabel", background=c["surface"], foreground=c["focus"], font=(f["brand"][0], 16))

	s.configure("TButton", padding=(12, 5), **flat(c["surface"]))
	s.map("TButton", bordercolor=[("disabled", c["line"]), ("active", c["ink"])], foreground=[("disabled", c["muted"])],
		background=[("pressed", c["surface_2"])], lightcolor=[("pressed", c["surface_2"])], darkcolor=[("pressed", c["surface_2"])])
	s.configure("Primary.TButton", foreground=c["on_focus"], bordercolor=c["focus"], font=f["bold"], **flat(c["focus"]))
	s.map("Primary.TButton", **{k: [("active", c["focus_hover"])] for k in ("background", "lightcolor", "darkcolor", "bordercolor")})
	s.configure("Quiet.TButton", foreground=c["focus"], bordercolor=c["surface"], padding=(10, 4), **flat(c["surface"]))
	s.map("Quiet.TButton", foreground=[("disabled", c["line_strong"])],
		**{k: [("disabled", c["surface"]), ("active", c["focus_soft"])] for k in ("background", "lightcolor", "darkcolor", "bordercolor")})

	s.configure("TEntry", fieldbackground=c["surface"], padding=6, lightcolor=c["surface"], darkcolor=c["surface"])
	s.map("TEntry", bordercolor=[("focus", c["focus"])], lightcolor=[("focus", c["focus"])])
	s.configure("TCombobox", fieldbackground=c["surface"], arrowcolor=c["muted"], padding=5, **flat(c["surface"]))
	s.map("TCombobox", fieldbackground=[("readonly", c["surface"])], foreground=[("readonly", c["ink"])],
		selectbackground=[("readonly", c["surface"])], selectforeground=[("readonly", c["ink"])],
		bordercolor=[("focus", c["focus"]), ("active", c["ink"])], background=[("active", c["surface_2"])])
	s.configure("Vertical.TScrollbar", arrowcolor=c["muted"], bordercolor=c["surface"], troughcolor=c["surface"], gripcount=0, **flat(c["line"]))
	# clam paints a disabled (nothing to scroll) thumb light grey; blend it into the trough instead
	s.map("Vertical.TScrollbar", **{k: [("disabled", c["surface"]), ("active", c["line_strong"])] for k in ("background", "lightcolor", "darkcolor")})
	return c, f

def card(parent, c, **pack):
	# A white panel with a 1px border, like the page's panels
	outer = tk.Frame(parent, bg=c["surface"], highlightthickness=1, highlightbackground=c["line"], highlightcolor=c["line"])
	outer.pack(fill=tk.X, **pack)
	inner = ttk.Frame(outer, style="Card.TFrame", padding=14)
	inner.pack(fill=tk.BOTH, expand=True)
	return inner

def run_gui():
	root = tk.Tk()
	root.title("JSON2CSV")
	# The exe has no console, so show any error from a button as a dialog instead of losing it
	root.report_callback_exception = lambda exc, val, tb: messagebox.showerror("Error", f"{exc.__name__}: {val}")
	root.minsize(520, 200)
	c, f = apply_theme(root)

	header = ttk.Frame(root, style="Card.TFrame", padding=(16, 10))
	header.pack(fill=tk.X)
	ttk.Label(header, text="{ }", style="Brace.TLabel").pack(side=tk.LEFT, padx=(0, 6))
	ttk.Label(header, text="JSON2CSV", style="Brand.TLabel").pack(side=tk.LEFT)
	tk.Frame(root, height=1, bg=c["line"]).pack(fill=tk.X)
	body = ttk.Frame(root, padding=16)
	body.pack(fill=tk.BOTH, expand=True)

	convert = card(body, c)
	ttk.Label(convert, text="Convert a JSON file", style="Title.TLabel").pack(anchor=tk.W)
	ttk.Label(convert, text="Writes the whole table to CSV or Excel, or copies it as CSV.", style="Muted.TLabel").pack(anchor=tk.W, pady=(0, 10))
	file_row = ttk.Frame(convert, style="Card.TFrame")
	file_row.pack(fill=tk.X)
	file_entry = ttk.Entry(file_row, width=48)
	file_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
	browse_btn = ttk.Button(file_row, text="Browse…")
	browse_btn.pack(side=tk.LEFT, padx=(8, 0))

	key_row = ttk.Frame(convert, style="Card.TFrame")
	ttk.Label(key_row, text="Data key", style="Muted.TLabel").pack(side=tk.LEFT, padx=(0, 8))
	key_var = tk.StringVar()
	# A dropdown stays one line tall for any number of keys; its list scrolls when long
	key_combo = ttk.Combobox(key_row, textvariable=key_var, state='readonly', width=37)
	key_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
	actions = ttk.Frame(convert, style="Card.TFrame")
	actions.pack(fill=tk.X, pady=(14, 0))

	def show_data_key_widgets(show, keys=None):
		key_row.pack_forget()
		if show and keys:
			key_combo['values'] = keys
			key_row.pack(fill=tk.X, pady=(10, 0), before=actions)
		# Drop any size the user dragged to, so the height fits the content again (never below minsize)
		root.geometry('')

	def on_browse():
		file_path = filedialog.askopenfilename(filetypes=[("JSON files", "*.json")])
		if file_path:
			file_entry.delete(0, tk.END)
			file_entry.insert(0, file_path)
			data = load_json(file_path)
			if determine_json_structure(data) == 'dict':
				show_data_key_widgets(True, list(data.keys()))
				key_var.set(list(data.keys())[0] if data.keys() else '')
			else:
				show_data_key_widgets(False)

	browse_btn.config(command=on_browse)
	show_data_key_widgets(False)

	def get_selected_table():
		file_path = file_entry.get().strip()
		if not file_path or not os.path.isfile(file_path):
			messagebox.showerror("Error", "Please select a valid JSON file.")
			return None, None, None
		data = load_json(file_path)
		# No "if data" guard here: an empty [] or {} is valid JSON and should get the "no table" message, not "invalid"
		json_type = determine_json_structure(data)
		if json_type == 'dict':
			data_key = key_var.get()
			if not data_key:
				messagebox.showerror("Error", "Please select a data key.")
				return None, None, None
			headers, rows = get_table_data(data, json_type, data_key)
		elif json_type == 'list':
			headers, rows = get_table_data(data, json_type)
		else:
			messagebox.showerror("Error", "Unsupported or invalid JSON structure.")
			return None, None, None
		if not headers:
			messagebox.showerror("Error", "No table found. Expected a list of objects, or a list of rows with a header row first.")
			return None, None, None
		return file_path, headers, rows

	def on_convert(to_csv=False):
		file_path, headers, rows = get_selected_table()
		if not file_path:
			return
		ext, label = ('.csv', 'CSV') if to_csv else ('.xlsx', 'Excel')
		# Save dialog opens next to the input file and asks before replacing an existing file
		out_path = filedialog.asksaveasfilename(
			initialdir=os.path.dirname(os.path.abspath(file_path)),
			initialfile=os.path.splitext(os.path.basename(file_path))[0] + ext,
			defaultextension=ext,
			filetypes=[(f"{label} files", f"*{ext}")],
		)
		if not out_path:
			return  # user cancelled
		(save_to_csv if to_csv else save_to_excel)(out_path, headers, rows)
		messagebox.showinfo("Success", f"{label} file saved:\n{out_path}")

	def on_copy():
		file_path, headers, rows = get_selected_table()
		if file_path:
			copy_to_clipboard(root, headers, rows)

	ttk.Button(actions, text="Convert to Excel", style="Primary.TButton", command=lambda: on_convert(False)).pack(side=tk.LEFT)
	ttk.Button(actions, text="Convert to CSV", command=lambda: on_convert(True)).pack(side=tk.LEFT, padx=8)
	ttk.Button(actions, text="Copy to Clipboard", command=on_copy).pack(side=tk.LEFT)

	explore = card(body, c, pady=(12, 0))
	ttk.Label(explore, text="Web explorer", style="Title.TLabel").pack(anchor=tk.W)
	ttk.Label(explore, text="View, filter, sort and group the data in your browser before exporting.", style="Muted.TLabel").pack(anchor=tk.W, pady=(0, 10))
	explore_row = ttk.Frame(explore, style="Card.TFrame")
	explore_row.pack(fill=tk.X)
	status = ttk.Label(explore, text="Not running", style="Muted.TLabel")
	status.pack(anchor=tk.W, pady=(8, 0))

	# Started once on demand, runs on a daemon thread until the main window closes.
	# No console in the exe, so activity goes to a log window fed through a queue (Tk is not thread-safe).
	server = {}
	log_queue = queue.SimpleQueue()

	def drain_log():
		text = server['text']
		while not log_queue.empty():
			when, _, msg = log_queue.get().partition("  ")
			text.insert(tk.END, when + "  ", "time")
			text.insert(tk.END, msg + "\n", "error" if re.search(r'" [45]\d\d |^code [45]', msg) else ())
			text.see(tk.END)
		root.after(200, drain_log)

	def show_log():
		server['win'].deiconify()
		server['win'].lift()

	def build_log_window(url):
		win = tk.Toplevel(root, bg=c["paper"])
		win.title("JSON2CSV - server log")
		win.minsize(480, 200)
		win.protocol("WM_DELETE_WINDOW", win.withdraw)  # hide only; the server keeps running, "Server log" brings it back
		top = ttk.Frame(win, style="Card.TFrame", padding=(16, 10))
		top.pack(fill=tk.X)
		ttk.Label(top, text="Server log", style="Title.TLabel").pack(side=tk.LEFT)
		ttk.Label(top, text=url, style="Muted.TLabel").pack(side=tk.LEFT, padx=10)
		text = tk.Text(win, width=90, height=20, wrap=tk.NONE, bg=c["surface"], fg=c["ink"], font=f["mono"], relief=tk.FLAT,
			padx=10, pady=8, highlightthickness=1, highlightbackground=c["line"], highlightcolor=c["line"],
			insertbackground=c["ink"], selectbackground=c["focus"], selectforeground=c["on_focus"])
		ttk.Button(top, text="Clear", style="Quiet.TButton", command=lambda: text.delete("1.0", tk.END)).pack(side=tk.RIGHT)
		ttk.Button(top, text="Open in browser", command=lambda: webbrowser.open(url)).pack(side=tk.RIGHT, padx=8)
		tk.Frame(win, height=1, bg=c["line"]).pack(fill=tk.X)
		text.tag_configure("time", foreground=c["muted"])
		text.tag_configure("error", foreground=c["danger"])
		bar = ttk.Scrollbar(win, command=text.yview)
		text.configure(yscrollcommand=bar.set)
		bar.pack(side=tk.RIGHT, fill=tk.Y, pady=12, padx=(0, 12))
		text.pack(fill=tk.BOTH, expand=True, padx=(12, 0), pady=12)
		server.update(win=win, text=text)

	def on_server():
		if not server:
			from data import Dataset  # lazy: data imports this module, and duckdb is slow to load
			srv = make_server(Dataset(), log=log_queue.put)
			url = f"http://127.0.0.1:{srv.server_address[1]}/"
			threading.Thread(target=srv.serve_forever, daemon=True).start()
			server['url'] = url
			build_log_window(url)
			log_queue.put(f"{time.strftime('%d/%b/%Y %H:%M:%S')}  Server started at {url}")
			drain_log()
			status.configure(text=f"Running at {url} \u2014 stops when this window closes")
			log_btn.state(["!disabled"])
		webbrowser.open(server['url'])

	ttk.Button(explore_row, text="Open Web Explorer", style="Primary.TButton", command=on_server).pack(side=tk.LEFT)
	log_btn = ttk.Button(explore_row, text="Server log", style="Quiet.TButton", command=show_log, state="disabled")
	log_btn.pack(side=tk.LEFT, padx=8)

	root.mainloop()

if __name__ == "__main__":
	run_gui()
