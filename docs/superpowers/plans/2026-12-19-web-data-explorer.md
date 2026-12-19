# JSON2CSV Web Data Explorer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A per-user exe that starts a local web server where teammates open a JSON file, shape it (columns, filters, sort, group-by), and export exactly what they see to CSV, Excel or the clipboard.

**Architecture:** Python stdlib `ThreadingHTTPServer` on 127.0.0.1 serves one static page. The JSON is parsed with the existing `main_lite` rules and loaded into an in-memory DuckDB table. Every query and export goes through one SQL builder that is driven by a `view` object the browser sends. The browser uses Tabulator 6.x in remote mode, so it only ever holds one page of rows.

**Tech Stack:** Python 3.8+, duckdb, openpyxl, stdlib http.server, vanilla JS, Tabulator 6.x (vendored), PyInstaller.

**Spec:** `docs/superpowers/specs/2026-12-19-web-data-explorer-design.md`

## Global Constraints

- Bind only `127.0.0.1`, on port 0 (a free port). No endpoint takes a server-side file path from a request.
- Parsing rules are unchanged: columns in first-seen order, missing keys empty, nested dict/list values written as JSON text (`json.dumps(v, ensure_ascii=False)`).
- Reuse these error messages verbatim: `"Unsupported or invalid JSON structure."` and `"No table found. Expected a list of objects, or a list of rows with a header row first."`
- All SQL is built in `build_sql`. Column names must be in the dataset's columns, identifiers are quoted with `"` doubled, values are bound with `?`, and operators and aggregates are whitelisted.
- Aggregates: `count, sum, avg, min, max, count_distinct`. `sum`/`avg` only on numeric columns. Alias format: `count`, or `<fn>_<col>`.
- Excel limit: 1,048,575 data rows. Above it, show `"Too many rows for Excel; use CSV"`.
- Clipboard asks for confirmation above 100,000 rows. Page size is 100 (server cap 1000). Filter debounce is ~300 ms.
- No frontend build step. Tabulator is vendored under `static/vendor/` with its LICENSE.
- Tests are assert-based scripts that print `ok`, the same style as `test_main_lite.py`. Run them with `python <file>`.
- New runtime dependency: `duckdb` only.
- Work on a feature branch, not `main`.

## Review Focus

1. **Column names with `.`, `"`, spaces, or blank/duplicate headers.** Expected: they show and sort correctly. Tabulator treats `.` as a nested path unless `nestedFieldSeparator: false` is set; SQL must quote names. Tests: Task 2 (`a"b` and `x.y` columns), Task 5 manual check.
2. **A numeric comparison filter with non-numeric text (`>abc` on a number column).** Expected: a 400 with `Not a number: abc`, not a 500. Test: Task 2.
3. **Dates, decimals, booleans in results** (DuckDB sniffs `2024-01-01` as DATE). Expected: `/api/query` returns 200 and values serialize as strings. Test: Task 4.
4. **Opening a bad file after a good one.** Expected: an error message, with the previous dataset still loaded and queryable. Test: Task 1.
5. **A dict root whose chosen key holds a non-table** (`{"meta": 5, "items": [...]}`, user picks `meta`). Expected: the no-table message, and they can still pick `items` afterwards. Test: Task 1.

---

## File map

| File | Responsibility |
|---|---|
| `main_lite.py` (modify) | Add `cell(v)`; make `save_to_excel` use `write_only` and accept any iterable of rows |
| `data.py` (new) | `Dataset`: load into DuckDB, `build_sql`, query, stats, export. No HTTP. |
| `app.py` (new) | HTTP handler, static serving, browser launch, `main()` |
| `static/index.html`, `static/app.js`, `static/app.css` (new) | UI |
| `static/vendor/tabulator.min.js`, `tabulator.min.css`, `LICENSE` (new) | Vendored grid |
| `test_data.py`, `test_app.py` (new) | Engine tests; HTTP tests against a real server on port 0 |
| `app.spec`, `requirements.txt`, `README.md` | Packaging and docs |

(The spec listed one `app.py`. It is split into `data.py` (engine) and `app.py` (HTTP) so the engine can be tested without a server.)

---

### Task 1: Loader — JSON bytes into DuckDB

**Files:**
- Modify: `main_lite.py` (add `cell`, use it in `save_to_excel`), `requirements.txt` (add `duckdb`)
- Create: `data.py`, `test_data.py`

**Interfaces:**
- Consumes: `main_lite.get_table_data(data, json_type, data_key=None) -> (headers, rows)`, `main_lite.write_csv(f, headers, rows)`, `main_lite.determine_json_structure(data)`
- Produces:
  - `main_lite.cell(v) -> object`: returns `json.dumps(v, ensure_ascii=False)` for dict/list, otherwise `v`
  - `class DataError(Exception)`: its message is shown to the user
  - `class Dataset`, with:
    - `.con`: a duckdb in-memory connection
    - `.lock`: a `threading.Lock`
    - `.name`: the source file stem
    - `.columns`: `list[dict]` of `{"name": str, "type": str}` (DuckDB type names)
  - `Dataset.open_bytes(raw: bytes, name: str) -> dict`: returns `{"keys": [...]}` for a dict root, otherwise `{"columns": [...], "total": int}`
  - `Dataset.choose_key(key: str) -> dict`: returns `{"columns", "total"}`
  - Table name is `t`.

- [ ] **Step 1: Write failing tests in `test_data.py`**

```python
from data import Dataset, DataError
import json
def load(obj, key=None):
    ds = Dataset(); r = ds.open_bytes(json.dumps(obj).encode(), 'f.json')
    if key: r = ds.choose_key(key)
    return ds, r
def rows(ds): return ds.con.execute('SELECT * FROM t').fetchall()

items = [{"a": 1, "b": "x"}, {"b": "y", "a": 4}, {"a": 5, "c": {"k": [1]}}]
ds, r = load(items)
assert [c["name"] for c in r["columns"]] == ["a", "b", "c"] and r["total"] == 3
assert rows(ds)[2] == (5, None, '{"k": [1]}')            # nested -> JSON text
assert ds.columns[0]["type"] in ("BIGINT", "INTEGER")    # numbers stay numeric
ds, r = load({"meta": 5, "items": items})
assert r == {"keys": ["meta", "items"]}
try: ds.choose_key("meta"); assert False
except DataError as e: assert str(e).startswith("No table found")
assert ds.choose_key("items")["total"] == 3              # still possible after the error
ds, r = load([["h1", "h2"], [1, 2]]); assert rows(ds) == [(1, 2)]
ds, r = load([["h1"]]); assert r["total"] == 0           # header-only
ds, r = load([["a", "a"], [1, 2]]); assert len({c["name"] for c in r["columns"]}) == 2
ds, r = load([{"m": 1}] * 2000 + [{"m": "text"}]); assert ds.columns[0]["type"] == "VARCHAR"
ds = Dataset(); ds.open_bytes(b'\xef\xbb\xbf[{"n": "caf\xc3\xa9"}]', 'bom.json')
assert rows(ds) == [("café",)]
good = Dataset(); good.open_bytes(b'[{"a":1}]', 'g.json')
for bad in (b'not json', b'5', b'\xff\xfe'):
    try: good.open_bytes(bad, 'b.json'); assert False
    except DataError as e: pass
assert rows(good) == [(1,)] and good.name == 'g'          # bad file keeps previous dataset
print("ok")
```

- [ ] **Step 2: Run `python test_data.py`.** Expected: fails with `ModuleNotFoundError: No module named 'data'`.

- [ ] **Step 3: `pip install duckdb`, add `duckdb` to `requirements.txt`, then implement `cell` and `data.py`.**
  - `open_bytes`: decode with `utf-8-sig`, then `json.loads`. Decode or parse errors and scalar roots raise `DataError("Unsupported or invalid JSON structure.")`.
  - For a dict root, store the parsed data in `self._pending` and return its keys. For a list root, call `_load`. Only replace `name` once loading succeeds.
  - `_load(headers, rows)`:
    - Write to a temp CSV with `write_csv`, with every cell mapped through `cell()`.
    - Under `lock`, run `CREATE OR REPLACE TABLE t AS SELECT * FROM read_csv(?, header=true, sample_size=-1)`.
    - Fill `columns` from `DESCRIBE t`, delete the temp file in `finally`.
    - Empty headers raise `DataError` with the no-table message.
    - Load into a new table name and rename it only on success, so a failure keeps the previous `t`.
  - Change `save_to_excel` to `Workbook(write_only=True)` + `ws = wb.create_sheet()`, iterate `rows` (any iterable), and apply `cell`.

- [ ] **Step 4: Run `python test_data.py && python test_main_lite.py`.** Expected: `ok` twice.

- [ ] **Step 5: Commit** `git add main_lite.py data.py test_data.py requirements.txt && git commit -m "Load JSON into DuckDB with existing parsing rules"`

---

### Task 2: `build_sql` and `Dataset.query`

**Files:** Modify `data.py`, `test_data.py`

**Interfaces:**
- Consumes: `Dataset` from Task 1.
- Produces:
  - `parse_filter(expr: str) -> tuple[str, str|None]`: returns op ∈ `contains, eq, ne, gt, gte, lt, lte, empty, not_empty` and the value.
  - `build_sql(view: dict, columns: list[dict]) -> tuple[str, list]`: the full SELECT without LIMIT; raises `DataError`.
  - `Dataset.query(view: dict) -> {"columns": list[str], "rows": list[list], "total": int}`
  - `view` keys, all optional: `columns, sort[{col,dir}], filters[{col,expr}], search, group_by, aggregates[{col,fn}], offset, limit`. Missing `columns` means all columns.

- [ ] **Step 1: Add failing tests**

```python
from data import build_sql, parse_filter
assert parse_filter("lon") == ("contains", "lon") and parse_filter(">=5") == ("gte", "5")
assert parse_filter("!=x") == ("ne", "x") and parse_filter("empty") == ("empty", None)
assert parse_filter("!empty") == ("not_empty", None)
data = [{"name": "Ann", "city": "London", "amt": 10, 'a"b': 1, "x.y": "p"},
        {"name": "Bob", "city": "Paris",  "amt": 200, 'a"b': 2, "x.y": "q"},
        {"name": "Cy",  "city": "London", "amt": 30, 'a"b': 3, "x.y": None}]
ds = Dataset(); ds.open_bytes(json.dumps(data).encode(), 'd.json')
q = ds.query
assert q({"filters": [{"col": "city", "expr": "lon"}]})["total"] == 2
assert q({"filters": [{"col": "amt", "expr": ">20"}]})["total"] == 2
assert q({"filters": [{"col": "amt", "expr": "=10"}]})["total"] == 1
assert q({"filters": [{"col": "x.y", "expr": "empty"}]})["total"] == 1
assert q({"search": "par", "columns": ["name", "city"]})["total"] == 1
r = q({"columns": ["name"], "sort": [{"col": "amt", "dir": "desc"}]})
assert r["columns"] == ["name"] and r["rows"] == [["Bob"], ["Cy"], ["Ann"]]
assert q({"columns": ['a"b'], "sort": [{"col": 'a"b', "dir": "desc"}]})["rows"][0] == [3]
g = q({"group_by": ["city"], "aggregates": [{"col": "amt", "fn": "sum"}],
       "sort": [{"col": "sum_amt", "dir": "desc"}]})
assert g["columns"] == ["city", "count", "sum_amt"]
assert g["rows"] == [["Paris", 1, 200], ["London", 2, 40]] and g["total"] == 2
assert q({"group_by": ["city"], "aggregates": [{"col": "name", "fn": "count_distinct"}]})["total"] == 2
assert q({"limit": 1, "offset": 1, "sort": [{"col": "name", "dir": "asc"}]})["rows"][0][0] == "Bob"
for bad in [{"columns": ["nope"]}, {"filters": [{"col": "amt", "expr": ">abc"}]},
            {"group_by": ["city"], "aggregates": [{"col": "name", "fn": "sum"}]},
            {"group_by": ["city"], "aggregates": [{"col": "amt", "fn": "drop"}]},
            {"sort": [{"col": "amt", "dir": "sideways"}]}]:
    try: q(bad); assert False, bad
    except DataError: pass
```

- [ ] **Step 2: Run `python test_data.py`.** Expected: `ImportError: cannot import name 'build_sql'`.

- [ ] **Step 3: Implement.**

  **Filters:**
  - `parse_filter` checks prefixes in this order: `empty`, `!empty`, `>=`, `<=`, `!=`, `>`, `<`, `=`, else contains.
  - SQL per op:
    - contains: `CAST(c AS VARCHAR) ILIKE ?` with `%v%`
    - eq/ne/gt/…: `c <op> ?`. For numeric types (INTEGER, BIGINT, DOUBLE, DECIMAL…), `float(v)`; on failure raise `DataError(f"Not a number: {v}")`. Other types bind the value as text, comparing `CAST(c AS VARCHAR)`.
    - empty: `(c IS NULL OR CAST(c AS VARCHAR) = '')`; not_empty is its negation.
  - Search: OR across the selected columns, ANDed with the filters.

  **Grouping:**
  - Output is `SELECT g…, COUNT(*) AS "count", <FN>(c) AS "<fn>_<col>" … GROUP BY g…`. `count_distinct` maps to `COUNT(DISTINCT c)`.
  - Sort columns are validated against the output column names. `dir` must be `asc` or `desc`.

  **Paging:**
  - `query`: `limit` = min(view.limit or 100, 1000). Total = `SELECT COUNT(*) FROM (<sql>)`. Rows = `<sql> LIMIT ? OFFSET ?`.
  - Use `self.con.cursor()` per call, and hold `lock` only to snapshot `columns`.

- [ ] **Step 4: Run `python test_data.py`.** Expected: `ok`.

- [ ] **Step 5: Commit** `"Add view-driven SQL builder and paged query"`

---

### Task 3: Stats and export

**Files:** Modify `data.py`, `test_data.py`

**Interfaces:**
- Consumes: `build_sql`, `Dataset` (Task 2); `main_lite.save_to_excel(path, headers, rows_iterable)` (Task 1).
- Produces:
  - `Dataset.stats(col: str, view: dict) -> {"type", "distinct", "empty", "min", "max", "top": [[value, count], ...]}`: top 10, under the view's filters and search, ignoring grouping.
  - `Dataset.export(view: dict, fmt: "csv"|"xlsx", path: str) -> None`: ignores offset/limit.
  - `EXCEL_MAX_ROWS = 1048575` at module level.

- [ ] **Step 1: Add failing tests** (reusing the `ds` from Task 2)

```python
import csv, os, tempfile, data as D
from openpyxl import load_workbook
s = ds.stats("city", {}); assert s["distinct"] == 2 and s["top"][0] == ["London", 2]
assert ds.stats("amt", {"filters": [{"col": "city", "expr": "=Paris"}]})["max"] == 200
view = {"columns": ["name", "amt"], "filters": [{"col": "amt", "expr": ">20"}],
        "sort": [{"col": "amt", "dir": "asc"}]}
p = os.path.join(tempfile.gettempdir(), "exp.csv"); ds.export(view, "csv", p)
got = list(csv.reader(open(p, encoding="utf-8")))
assert got == [["name", "amt"]] + [[str(v) for v in r] for r in ds.query(view)["rows"]]
gv = {"group_by": ["city"]}; ds.export(gv, "csv", p)
assert next(csv.reader(open(p, encoding="utf-8"))) == ["city", "count"]; os.remove(p)
n = Dataset(); n.open_bytes(json.dumps([{"j": "{\"k\": 1}"}]).encode(), 'n.json')
x = p + ".xlsx"; n.export({}, "xlsx", x)
assert load_workbook(x).active["A2"].value == '{"k": 1}'; os.remove(x)
D.EXCEL_MAX_ROWS = 2
try: ds.export({}, "xlsx", x); assert False
except DataError as e: assert str(e) == "Too many rows for Excel; use CSV"
D.EXCEL_MAX_ROWS = 1048575
```

- [ ] **Step 2: Run `python test_data.py`.** Expected: `AttributeError: 'Dataset' object has no attribute 'stats'`.

- [ ] **Step 3: Implement.**
  - csv: run `<sql>` with its bound parameters on a cursor, and write the header and `fetchmany(10000)` batches with `main_lite.write_csv` (UTF-8, `newline=''`). Use this instead of `COPY`, which cannot take bound parameters.
  - xlsx: count first and refuse above the limit, then `save_to_excel(path, cols, <generator over fetchmany(10000)>)`.

- [ ] **Step 4: Run `python test_data.py && python test_main_lite.py`.** Expected: `ok` twice.

- [ ] **Step 5: Commit** `"Add column stats and CSV/Excel export of the current view"`

---

### Task 4: HTTP server

**Files:** Create `app.py`, `test_app.py`, a placeholder `static/index.html` (`<!DOCTYPE html><title>JSON2CSV</title>`)

**Interfaces:**
- Consumes: `Dataset`, `DataError` (Tasks 1–3).
- Produces:
  - `make_server(ds: Dataset, port: int = 0) -> ThreadingHTTPServer` bound to `127.0.0.1`.
  - `static_dir() -> str`: `os.path.join(getattr(sys, "_MEIPASS", here), "static")`.
  - `main()`: creates the server, prints `JSON2CSV running at http://127.0.0.1:<port>/ — close this window to stop`, opens the browser, then `serve_forever()`.
  - Routes, with JSON bodies and JSON responses (`json.dumps(default=str)`):
    - `GET /`, `GET /static/<file>`
    - `POST /api/file`: raw body; file name in the `X-Filename` header, URL-encoded
    - `POST /api/table {key}`
    - `POST /api/query view`
    - `POST /api/stats {col, view}`
    - `POST /api/export {view, format}`: download as `<name>.csv|.xlsx`
  - `DataError` returns 400 `{"error": msg}`. Any other exception returns 500 `{"error": "<Type>: msg"}`. Unknown paths return 404.

- [ ] **Step 1: Write failing `test_app.py`**

```python
import json, threading, urllib.request, urllib.error
from app import make_server
from data import Dataset
srv = make_server(Dataset()); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
def post(path, body, headers=None):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, headers=headers or {}, method="POST")
    try:
        with urllib.request.urlopen(req) as r: return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e: return e.code, e.headers, e.read()
assert srv.server_address[0] == "127.0.0.1"
assert urllib.request.urlopen(base + "/").status == 200
s, _, b = post("/api/file", b'{"k": [{"d": "2024-01-01", "v": 1.5}]}', {"X-Filename": "my%20data.json"})
assert s == 200 and json.loads(b) == {"keys": ["k"]}
s, _, b = post("/api/table", {"key": "k"}); assert json.loads(b)["total"] == 1
s, _, b = post("/api/query", {}); assert s == 200 and json.loads(b)["rows"][0][0] == "2024-01-01"
s, _, b = post("/api/query", {"columns": ["nope"]}); assert s == 400 and "error" in json.loads(b)
s, h, b = post("/api/export", {"view": {}, "format": "csv"})
assert s == 200 and 'my data.csv' in h["Content-Disposition"] and b.startswith(b"d,v")
s, _, b = post("/api/file", b"oops"); assert s == 400
for path in ("/static/../app.py", "/static/..%2Fapp.py", "/nope"):
    try: urllib.request.urlopen(base + path); assert False, path
    except urllib.error.HTTPError as e: assert e.code == 404
srv.shutdown(); print("ok")
```

- [ ] **Step 2: Run `python test_app.py`.** Expected: `ModuleNotFoundError: No module named 'app'`.

- [ ] **Step 3: Implement `app.py`.**
  - Static files: resolve with `os.path.realpath` and require the result to start with `static_dir()`, otherwise 404. Content types via `mimetypes`.
  - Export: write to a temp file, send it with `Content-Disposition: attachment; filename*=UTF-8''<quoted name>` plus a plain `filename="<name>"`, then delete the file.
  - Silence `log_message`.

- [ ] **Step 4: Run `python test_app.py && python test_data.py`.** Expected: `ok` twice.

- [ ] **Step 5: Commit** `"Add local HTTP server and API"`

---

### Task 5: UI — open, table, columns, sort, filter, search

**Files:** Create `static/index.html`, `static/app.js`, `static/app.css`, `static/vendor/{tabulator.min.js,tabulator.min.css,LICENSE}`

**Interfaces:**
- Consumes: the API from Task 4.
- Produces, in `app.js`:
  - one `view` object (spec §6.2 shape)
  - `refresh()`: reloads the table from `view`
  - `api(path, body)`: returns parsed JSON, or throws `Error(body.error)`
  - `toast(msg)`
  - `#toolbar`, `#columns-panel`, `#status` elements for Task 6.

- [ ] **Step 1: Vendor Tabulator.** Download the latest 6.x `dist/js/tabulator.min.js`, `dist/css/tabulator.min.css` and `LICENSE` from `https://unpkg.com/tabulator-tables@6/` into `static/vendor/`. Record the exact version in a comment at the top of `index.html`.

- [ ] **Step 2: Build the page to the spec §7 sketch.** It has:
  - An empty state with a drop zone and an `Open file…` button (`<input type=file accept=".json">`).
  - On file pick or drop: `POST /api/file` with `X-Filename`. If the response has `keys`, show a `<select>` and post `/api/table`. Show "Loading <size> MB…" while waiting.
  - The column panel: labelled checkboxes, a name search, All/None buttons. Dragging rows reorders `view.columns`.
  - A global search input, debounced 300 ms.
  - A Tabulator configured with:
    - `paginationMode`, `sortMode`, `filterMode` set to `"remote"`
    - `paginationSize: 100`
    - `nestedFieldSeparator: false`
    - `movableColumns: true` (on `columnMoved`, update `view.columns`)
    - `headerFilter: "input"` with `headerFilterLiveFilterDelay: 300`
    - an `ajaxRequestFunc` that maps `params.page/size/sort/filter` into `view` and POSTs `/api/query`. It returns `{last_page: ceil(total/size), last_row: total, data: rows mapped to objects}`.
  - The status bar: `N rows (filtered from M) · k of n columns`.
  - A `?` tooltip that explains the filter syntax.
  - API errors go to `toast`.

  Check option names against the vendored version's docs (they changed between 4.x, 5.x and 6.x).

- [ ] **Step 3: Verify in the browser.** Run `python -c "import app; app.main()"` with a test file that has these columns: `name`, `x.y`, `a"b`, `amount`, `city`, and 300 rows. Check each item:
  1. The drop zone loads the file.
  2. A dict-root file shows the key picker.
  3. Hiding, showing and reordering columns updates the table.
  4. Shift/Ctrl-click sorts by several columns.
  5. `>100` on amount filters, and `>abc` shows the toast `Not a number: abc`.
  6. The `x.y` and `a"b` columns show values and sort.
  7. The search box filters.
  8. Status bar counts are correct.
  9. Tab reaches every control.

- [ ] **Step 4: Run `python test_app.py`.** Expected: `ok`.

- [ ] **Step 5: Commit** `"Add web UI: open, columns, sort, filter, search"`

---

### Task 6: UI — group-by, aggregates, drilldown, stats, export, copy

**Files:** Modify `static/index.html`, `static/app.js`, `static/app.css`

**Interfaces:**
- Consumes: `view`, `refresh()`, `api()`, `toast()` (Task 5); `/api/stats`, `/api/export` (Task 4).

- [ ] **Step 1: Implement.**

  **Group by:**
  - Group chips (`[city ×] [+ add]`) set `view.group_by`.
  - Aggregate pickers set `view.aggregates`. `sum`/`avg` are only offered for numeric types from `columns[].type`.
  - In grouped mode, call `setColumns` from the response columns.
  - Clicking a group row:
    - saves the current view
    - adds `=value` filters for each group column (`empty` when the value is null)
    - clears `group_by`
    - shows `← Back to groups`, which restores the saved view

  **Header menu:** Sort asc, Sort desc, Hide column, Group by this column, Show stats. Stats appear in a popover.

  **Export:**
  - `CSV` / `Excel`: POST `/api/export` and save the blob via `<a download>`, using the name from `Content-Disposition`.
  - `Copy`: `confirm()` when total > 100000, then fetch the CSV and call `navigator.clipboard.writeText`, then toast `Copied N rows`.
  - The status bar adds `· grouped by <cols>`.

- [ ] **Step 2: Verify in the browser** with the Task 5 file plus a nested-value column. Check each item:
  1. Group by city with sum(amount) matches a hand count.
  2. Drilldown and back both work.
  3. Stats show for a text column and a number column.
  4. The CSV export opened in Excel matches the screen (columns, order, filter, sort).
  5. A grouped export is the summary table.
  6. Excel export keeps nested values as JSON text.
  7. Copy then paste into Excel gives the same rows.

- [ ] **Step 3: Run `python test_app.py && python test_data.py`.** Expected: `ok` twice.

- [ ] **Step 4: Commit** `"Add group-by, drilldown, stats and export to the web UI"`

---

### Task 7: Exe, performance check, README

**Files:** Create `app.spec`. Modify `README.md`, `.gitignore` (if `build/`/`dist/` are not ignored).

- [ ] **Step 1: Write `app.spec`.** Copy `main_lite.spec`, then change:
  - entry point: `app.py`
  - `datas=[('static', 'static')]`
  - `console=True`
  - name: `JSON2CSV-Explorer`

  If the frozen exe fails to import duckdb, add `hiddenimports` found with `--debug=imports`.

- [ ] **Step 2: Build and smoke-test.** Run `pyinstaller app.spec`. Run `dist/JSON2CSV-Explorer.exe`. Expected: the console prints the URL, the browser opens, and the Task 6 checklist items 1 and 4 pass. Also test on a machine or VM without Python, if one is available. If none is, say so in the PR description.

- [ ] **Step 3: Measure performance.** Generate synthetic 50 MB and 300 MB files (~40 columns, mixed types, some nested) with a throwaway script in the scratchpad. Time each in the exe:
  - open (target under 10 s for 50 MB)
  - sort, filter, group (target under 1 s)
  - CSV export of 500k rows (target under 10 s)

  Record the numbers and the peak memory (Task Manager) in the PR description. If 300 MB needs more than about 4 GB of RAM, note it as the trigger for the spec §6.1 upgrade. Do not implement that upgrade in this plan.

- [ ] **Step 4: Update the README.** Add a "Web explorer" section covering:
  - run: `python app.py`
  - what each feature does
  - the filter syntax table from spec §6.2
  - the build command
  - stopping the app by closing the console window

  Keep the Tk instructions.

- [ ] **Step 5: Run `python test_data.py && python test_app.py && python test_main_lite.py`.** Expected: `ok` ×3.

- [ ] **Step 6: Commit** `"Package web explorer as exe and document it"`
