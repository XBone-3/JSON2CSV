# JSON2CSV Web Data Explorer — Design

Date: 2026-12-19 · Status: draft, awaiting approval

## 1. Intent

Today JSON2CSV is a Tkinter exe (`main_lite.py`): pick a JSON file, pick the data key, export CSV / Excel / clipboard. Users cannot see or shape the data before converting.

Teammates need to **look at the data first** — choose columns, filter, sort, group — and then export **exactly what they see**. It stays a per-user exe on each teammate's own machine.

## 2. Users and constraints (decided)

- Teammates, each running the exe on their own Windows machine. One user, one dataset at a time.
- Files are not sensitive.
- Files up to 50 MB routinely, sometimes larger.
- Delivery: one exe that starts a local Python server and opens the default browser.
- Data work happens on the server in **DuckDB** (chosen over in-browser grids and FINOS Perspective, see §4).

## 3. Goals, non-goals, anti-goals

**Goals (v1)**
1. Open a JSON file (file picker or drag-and-drop) using today's parsing rules: list of objects, list of rows with header first, either one under a key (key picker shown when the root is an object).
2. See the data as a paged table with total row count. A 50 MB file feels as fast as a 1 MB file.
3. Column chooser: show/hide, reorder, search by name (files can have 100+ columns), all/none.
4. Sort: click a header to sort, Ctrl+click to add more sort columns.
5. Filter: one input per column with a small syntax, plus a global search box.
6. Group by one or more columns, with chosen aggregates per column. Click a group to drill down to its rows.
7. Column stats on demand: type, distinct count, empty count, min/max, top 10 values.
8. Export the current view (columns, filters, sort, grouping) to CSV, Excel, or clipboard.

**Non-goals (v1, candidates for later)**
- Saved or shared views, charts, SQL box, cell editing, joining several files.
- Flattening nested objects into separate columns. Nested values stay JSON text, as today.
- Multi-user or hosted deployment, authentication.

**Anti-goals (failure even if it "works")**
- Freezing the browser tab or taking more than about 10 s to open a 50 MB file.
- An export that differs from what is on screen.
- Breaking the current parsing rules (column order is first-seen; missing keys are empty; nested values are JSON text).
- Any endpoint that reads or writes a server-side path given in a request.

## 4. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| A | **Python + DuckDB does the work; the browser shows one page at a time** | About 5 endpoints to write; the exe grows by about 30 MB. Speed does not depend on file size, and export reuses the view query. | **Chosen** |
| B | Server sends the whole table; a browser grid (Tabulator local mode) does everything | Least code, but past about 100–200k rows the tab slows down and 50 MB+ files freeze it | Rejected: fails the size requirement |
| C | FINOS Perspective (WASM pivot engine) in the browser | Very powerful, but brings its own UI that is hard to fit to "pick columns, group, export"; more to learn | Rejected: more than needed |

## 5. Tech stack

| Layer | Choice | Why |
|---|---|---|
| Server | Python stdlib `http.server.ThreadingHTTPServer` | Five JSON endpoints on localhost need no framework; no new dependencies |
| Engine | `duckdb` (pip) | In-process SQL, fast group-by and sort over millions of rows, `COPY` for CSV export |
| Excel | `openpyxl` (already used), `write_only=True` | Streams rows, so large exports don't hold the whole workbook in memory |
| Frontend | One `index.html` + vanilla JS, no build step | Keeps PyInstaller packaging trivial |
| Grid | **Tabulator 6.x**, vendored into `static/vendor/` (MIT) | Remote pagination, remote sort and filter, header filters, movable columns, header menus. Works offline |
| Packaging | PyInstaller (already used), `static/` bundled via `datas` | Existing build flow |

## 6. Architecture

```
exe ─► app.py
        ├─ binds 127.0.0.1 on a free port (port 0), opens the browser at http://127.0.0.1:<port>/
        ├─ serves static/ (index.html, app.js, vendor/tabulator)
        ├─ /api/*  ─► loader (reuses main_lite: load_json, get_table_data, write_csv)
        │           ─► DuckDB in-memory table "t"  (one dataset; opening a new file replaces it)
        │           ─► build_sql(view) ─► query / stats / export
        └─ console window: "JSON2CSV running at … — close this window to stop"
```

### 6.1 Loading (keeps today's rules)

1. The browser sends the file bytes: `POST /api/file` with the raw body.
2. The server calls `json.loads` (utf-8-sig, same as `load_json`). If the root is an object, it keeps the parsed data and returns `{keys: [...]}`. The UI shows the key picker, then calls `POST /api/table {key}`.
3. `get_table_data` → `write_csv` to a temp file → `CREATE TABLE t AS SELECT * FROM read_csv(tmp, header=true, sample_size=-1)`. The temp file is deleted afterwards.
   - Why a CSV round-trip: one code path for all three JSON shapes, with exactly today's column order, missing keys and nested-as-JSON-text. Writing it is fast, DuckDB sniffs the types (numbers stay sortable as numbers), and the stdlib alone needs no pandas or pyarrow.
   - `sample_size=-1` scans the whole file for types, so a mixed column becomes VARCHAR instead of failing on row 900k.
   - Duplicate or blank headers (possible in list-of-rows files) take DuckDB's renaming (`a`, `a_1`, `column0`). The UI shows the names DuckDB gives.
4. Response: `{columns: [{name, type}], total}`.

> shortcut: `json.loads` holds the whole file in memory (about 8–10× the file size), which is fine at 50 MB (~0.5 GB). Upgrade if files above ~300 MB become common: for a list of objects at the root, load with DuckDB `read_json(path, format='array')` directly, raising `maximum_object_size` above its 16 MB default. Check that column order still matches first-seen.

### 6.2 The view object (single source of truth)

The browser holds one `view` and sends it with every query and export:

```json
{
  "columns":   ["name", "city", "amount"],
  "sort":      [{"col": "amount", "dir": "desc"}],
  "filters":   [{"col": "city", "expr": "lon"}, {"col": "amount", "expr": ">100"}],
  "search":    "smith",
  "group_by":  ["city"],
  "aggregates":[{"col": "amount", "fn": "sum"}],
  "offset": 0, "limit": 100
}
```

`build_sql(view, known_columns) -> (sql, params)` is the only place SQL is built:
- Every column name must be in `known_columns`, or the request is rejected (400). Identifiers are quoted as `"` + name.replace('"','""') + `"`.
- Every value is a bound parameter (`?`), never pasted into the SQL.
- Operators and aggregate functions come from fixed whitelists.
- With `group_by`, the result is `SELECT g…, COUNT(*) AS count, fn(col)… GROUP BY g…`. `sort` may name group columns, `count` or aggregate outputs.
- Paging uses `LIMIT ? OFFSET ?`. The total comes from `SELECT COUNT(*)` over the same `FROM/WHERE` (wrapped as a subquery when grouped).

**Filter syntax** (one header input per column, parsed server-side):

| Input | Meaning |
|---|---|
| `lon` | contains, case-insensitive (`CAST(col AS VARCHAR) ILIKE '%lon%'`) |
| `=x` / `!=x` | equals / not equals |
| `>5` `>=5` `<5` `<=5` | comparisons (numeric when the column is numeric) |
| `empty` / `!empty` | IS NULL or '' / not |

A `?` tooltip next to the filter row explains this syntax.

**Global search** matches visible columns: `CAST(c AS VARCHAR) ILIKE ?` across all of them, joined with OR.

**Aggregates:** count, sum, avg, min, max, count_distinct. Sum and avg are offered only for numeric columns.

### 6.3 Endpoints

| Method + path | Body | Returns |
|---|---|---|
| `GET /` and `/static/*` | — | page and assets |
| `POST /api/file` | raw JSON bytes | `{keys}` if the root is an object, else `{columns, total}` |
| `POST /api/table` | `{key}` | `{columns, total}` |
| `POST /api/query` | `view` | `{columns, rows, total}` (`columns` differ when grouped) |
| `POST /api/stats` | `{col, view}` | `{type, distinct, empty, min, max, top: [[value, count]…]}` under the current filters |
| `POST /api/export` | `{view, format: "csv"\|"xlsx"}` | file download (`Content-Disposition`, name derived from the JSON file name) |

Errors are returned as `{error: "message"}` with status 400 or 500, and the UI shows them in a toast. The current "No table found…" and "invalid JSON" messages are reused verbatim.

DuckDB thread safety: one connection; each request uses `con.cursor()`. Loading takes a lock so a query never sees a half-built table.

### 6.4 Export

- Export always ignores `offset/limit` and uses the full view, including grouping (a grouped view exports the summary table).
- **CSV:** `COPY (<view sql>) TO tmp (HEADER)`, then the file is streamed to the browser and deleted.
- **Excel:** fetch rows from DuckDB in batches of about 10k and write them with openpyxl `write_only`. If there are more than 1,048,575 rows, refuse with "Too many rows for Excel; use CSV". Existing `save_to_excel` is updated to `write_only` and given an iterator; it keeps converting nested values to JSON text.
- **Clipboard:** the browser fetches the CSV export and calls `navigator.clipboard.writeText` (allowed because localhost is a secure context). It asks for confirmation above 100k rows.

## 7. UI

```
┌───────────────────────────────────────────────────────────────────────────┐
│ JSON2CSV   [Open file…]  orders.json · key: items ▾      [CSV][Excel][Copy] │
├──────────────┬────────────────────────────────────────────────────────────┤
│ COLUMNS  🔍__ │ Search all: [________]      Group by: [city ×][+ add]       │
│ [All] [None] │ Aggregates: amount: sum ▾  [+ add]                          │
│ ☑ name       ├────────────────────────────────────────────────────────────┤
│ ☑ city       │ name ▲      │ city        │ amount ▼²  │ ⋮                  │
│ ☐ id         │ [filter…]   │ [lon     ]  │ [>100   ]  │                    │
│ ☑ amount     │ Ann Smith   │ London      │ 1,200      │                    │
│ ☐ meta       │ …           │ …           │ …          │                    │
│  (drag to    │                                                             │
│   reorder)   │  ◄ 1 2 3 … 1,235 ►                                          │
├──────────────┴────────────────────────────────────────────────────────────┤
│ 123,456 rows (filtered from 500,000) · 3 of 5 columns · grouped by city    │
└───────────────────────────────────────────────────────────────────────────┘
```

- Header menu (⋮): Sort asc/desc, Hide column, Group by this column, Show stats.
- Grouped mode: the table shows group columns, `count` and aggregates. Clicking a group row adds `=value` filters for each group column, clears `group_by`, and shows a breadcrumb "← Back to groups" that restores the previous view.
- An empty state with a drop zone appears before any file is opened. A spinner with "Loading 52 MB…" shows while uploading and parsing.
- Accessibility: all controls are reachable by keyboard; the column list uses real checkboxes with labels.

## 8. Files

| File | Change |
|---|---|
| `main_lite.py` | Unchanged except `save_to_excel` → `write_only` + accepts an iterator of rows. Its pure functions are reused. The Tk GUI stays for now. |
| `app.py` (new) | Server, loader, `build_sql`, endpoints, browser launch |
| `static/index.html`, `static/app.js`, `static/app.css` (new) | UI |
| `static/vendor/tabulator.min.js/.css` + `LICENSE` (new) | Vendored Tabulator 6.x |
| `app.spec` (new) | PyInstaller onefile, `console=True`, `datas=[('static','static')]`; resolves `static/` via `sys._MEIPASS` when frozen |
| `requirements.txt` | Add `duckdb` |
| `test_app.py` (new) | Assert-based, same style as `test_main_lite.py` |
| `README.md` | Run, use and build instructions for the web app |

## 9. Testing and success criteria

**Automated (`test_app.py`, prints `ok`):**
- The loader yields the same columns and rows as `get_table_data` for all three JSON shapes, including the mixed-key-order case.
- `build_sql`: an unknown column is rejected; a column named `a"; DROP TABLE t; --` round-trips safely; every filter operator returns the expected rows on a small dataset.
- Group-by with aggregates returns the correct numbers; drilldown filters return the group's rows.
- A CSV export of a filtered, sorted view equals the rows `/api/query` returns for the same view.
- Excel export of nested values still writes JSON text; the over-limit check fires.

**Manual / performance (synthetic files: 50 MB and 300 MB, about 40 columns):**
- 50 MB opens in under 10 s; sort, filter or group returns in under 1 s; a CSV export of 500k rows takes under 10 s.
- The exe starts on a clean Windows machine without Python and opens the browser.

## 10. Decisions made by the designer (check these)

1. **Upload through the browser** rather than a native file dialog on the server. This allows drag-and-drop, and over localhost a 50 MB upload is instant.
2. **Stop the app by closing the console window.** No tray icon or idle timeout in v1.
3. **Keep the Tk exe** until the web exe is proven, then retire it.
4. **Filters use a typed syntax in header inputs** instead of a filter-builder panel: one UI, less code.
5. **Excel over 1,048,575 rows is refused** rather than split across sheets.
6. Empty strings and nulls are treated the same (a consequence of the CSV load; the output is CSV/Excel anyway).

## 11. Left to the builder

- Exact Tabulator wiring (`paginationMode/sortMode/filterMode: "remote"`, `ajaxRequestFunc` posting `view`). Check option names against the vendored 6.x docs, because they changed between 4.x, 5.x and 6.x.
- Page size (default 100) and the debounce on filter inputs (about 300 ms).
- PyInstaller hidden imports if DuckDB needs any (build with `--debug=imports` and test the frozen exe on a clean machine).
- Number and date formatting in cells.
