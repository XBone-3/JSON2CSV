import json
import math
import os
import tempfile
import threading

import duckdb

from main_lite import cell, determine_json_structure, get_table_data, save_to_excel, write_csv

INVALID = "Unsupported or invalid JSON structure."
NO_TABLE = "No table found. Expected a list of objects, or a list of rows with a header row first."

EXCEL_MAX_ROWS = 1048575  # Excel's sheet limit minus the header row
MAX_LISTED = 20  # distinct values a grouped cell lists before "… (+N more)"; keeps cells under Excel's 32,767-character limit

class DataError(Exception):
	"""A problem to show the user as-is."""

class Dataset:
	def __init__(self):
		self.con = duckdb.connect()
		self.lock = threading.Lock()
		self.name = ''
		self.columns = []
		self.row_col = ROW_COL
		self.version = 0  # bumped per load, so a group page opened on an older file can tell
		self._pending = None  # (parsed dict root, file stem) until a key is chosen

	def open_bytes(self, raw, name):
		try:
			data = json.loads(raw.decode('utf-8-sig'))
		except (UnicodeDecodeError, json.JSONDecodeError):
			raise DataError(INVALID)
		json_type = determine_json_structure(data)
		stem = os.path.splitext(os.path.basename(name))[0]
		if json_type == 'dict':
			self._pending = (data, stem)
			# API responses wrap the list beside counts and links ({"meta": ..., "data": [...]}): start on the first key holding a table
			tables = [k for k, v in data.items() if isinstance(v, list) and v and isinstance(v[0], (dict, list))]
			return {"keys": list(data.keys()), "suggested": tables[0] if tables else None}
		if json_type != 'list':
			raise DataError(INVALID)
		result = self._load(*get_table_data(data, 'list'), stem)
		self._pending = None  # only once loaded, so a failed file leaves the old key list usable
		return result

	def choose_key(self, key):
		if not self._pending or key not in self._pending[0]:
			raise DataError("Please select a data key.")
		data, stem = self._pending
		return self._load(*get_table_data(data, 'dict', key), stem)

	def _load(self, headers, rows, stem):
		if not headers:
			raise DataError(NO_TABLE)
		# Ragged list-of-rows files: pad short rows and name extra cells, or DuckDB reads one garbage column
		rows = [r if isinstance(r, list) else [r] for r in rows]
		width = max([len(headers)] + [len(r) for r in rows])
		headers = list(headers) + [f"column{i + 1}" for i in range(len(headers), width)]
		rows = [r + [None] * (width - len(r)) for r in rows]
		# One path for every JSON shape: write today's CSV, typed from the JSON values (not sniffed from text)
		kinds = [set() for _ in headers]
		def typed_rows():
			for row in rows:
				for i, v in enumerate(row):
					if v is not None:
						kinds[i].add(kind(v))
				yield [cell(v) for v in row]
		fd, tmp = tempfile.mkstemp(suffix='.csv')
		try:
			with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
				write_csv(f, headers, typed_rows())
			types = "[" + ", ".join(f"'{column_type(k)}'" for k in kinds) + "]"  # fixed type names only
			# Hidden file-order column for a stable tiebreak; DuckDB's rowid is shadowed by a user column named rowid
			row_col = ROW_COL
			while row_col in headers:
				row_col += "_"
			with self.lock:
				# Build under a new name and swap only on success, so a failed load keeps the old table
				self.con.execute(f"CREATE OR REPLACE TABLE t_new AS SELECT row_number() OVER () AS {quote(row_col)}, * "
					"FROM read_csv(?, header=true, sample_size=1, "
					f"delim=',', quote='\"', escape='\"', types={types})", [tmp])
				# One transaction, so a query running at the same time sees the old table or the new one, never neither
				self.con.execute("BEGIN")
				try:
					self.con.execute("DROP TABLE IF EXISTS t")
					self.con.execute("ALTER TABLE t_new RENAME TO t")
					self.con.execute("COMMIT")
				except Exception:
					self.con.execute("ROLLBACK")
					raise
				self.columns = [{"name": r[0], "type": r[1]} for r in self.con.execute("DESCRIBE t").fetchall() if r[0] != row_col]
				self.row_col = row_col
				self.version += 1
				total = self.con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
				self.name = stem
		finally:
			os.remove(tmp)
		return {"columns": self.columns, "total": total, "version": self.version}

	def info(self):
		# What a group page needs to show the dataset the main page already loaded
		columns, row_col = self._snapshot()
		total = self.con.cursor().execute("SELECT COUNT(*) FROM t").fetchone()[0]
		return {"columns": columns, "total": total, "version": self.version, "name": self.name}

	def query(self, view):
		columns, row_col = self._snapshot(view)
		sql, params = build_sql(view, columns, row_col)
		try:
			limit = min(int(view.get("limit") or 100), 1000)
			offset = max(int(view.get("offset") or 0), 0)
		except (TypeError, ValueError):
			raise DataError("limit and offset must be numbers")
		cur = self.con.cursor()
		total = cur.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
		res = cur.execute(f"{sql} LIMIT ? OFFSET ?", params + [limit, offset])
		return {"columns": [d[0] for d in res.description], "rows": [[jsonable(v) for v in r] for r in res.fetchall()], "total": total}

	def stats(self, col, view):
		columns, row_col = self._snapshot(view)
		if not isinstance(col, str):
			raise DataError(f"Unknown column: {col}")
		shown = names(view, "columns") or [c["name"] for c in columns]
		# Same filters and search as the table, without grouping, sorting or paging
		sql, params = build_sql({"columns": shown + ([col] if col not in shown else []),
			"filters": view.get("filters"), "where": view.get("where"), "search": view.get("search")}, columns, row_col)
		c = quote(col)
		cur = self.con.cursor()
		distinct, empty, lo, hi = cur.execute(
			f"SELECT COUNT(DISTINCT {c}), COUNT(*) FILTER ({c} IS NULL OR CAST({c} AS VARCHAR) = ''), MIN({c}), MAX({c}) FROM ({sql})",
			params).fetchone()
		top = cur.execute(f"SELECT {c}, COUNT(*) AS n FROM ({sql}) GROUP BY {c} ORDER BY n DESC, {c} LIMIT 10", params).fetchall()
		col_type = next(x["type"] for x in columns if x["name"] == col)
		return {"type": col_type, "distinct": distinct, "empty": empty, "min": jsonable(lo), "max": jsonable(hi),
			"top": [[jsonable(v), n] for v, n in top]}

	def export(self, view, fmt, path):
		columns, row_col = self._snapshot(view)
		sql, params = build_sql(view, columns, row_col)  # offset/limit are never part of build_sql
		cur = self.con.cursor()
		if fmt == "xlsx":
			if cur.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0] > EXCEL_MAX_ROWS:
				raise DataError("Too many rows for Excel; use CSV")
		elif fmt != "csv":
			raise DataError(f"Unknown format: {fmt}")
		res = cur.execute(sql, params)
		headers = [d[0] for d in res.description]
		def batches():
			while True:
				chunk = res.fetchmany(10000)
				if not chunk:
					return
				yield from chunk
		if fmt == "csv":
			with open(path, 'w', newline='', encoding='utf-8') as f:
				write_csv(f, headers, batches())
		else:
			save_to_excel(path, headers, batches())

	def _snapshot(self, view=None):
		with self.lock:
			if not self.columns:
				raise DataError("Open a JSON file first.")
			if view and view.get("version") not in (None, self.version):
				raise DataError("A different file is open now. Open the group again from the main page.")
			return list(self.columns), self.row_col

def kind(v):
	if isinstance(v, bool):
		return "bool"
	if isinstance(v, int):
		return "int" if -2 ** 63 <= v < 2 ** 63 else "huge" if -2 ** 127 <= v < 2 ** 127 else "text"
	if isinstance(v, float):
		return "float"
	return "text"  # strings, and nested values written as JSON text

def column_type(kinds):
	# Text stays text even when it looks numeric ("2.50", "00123", "true"), so values export as written
	if not kinds or "text" in kinds:
		return "VARCHAR"
	if kinds == {"bool"}:
		return "BOOLEAN"
	if "bool" in kinds:
		return "VARCHAR"
	if "float" in kinds:
		return "DOUBLE"
	return "HUGEINT" if "huge" in kinds else "BIGINT"

def jsonable(v):
	# Browsers round integers past Number.MAX_SAFE_INTEGER, and NaN/Infinity are not valid JSON: send those as text
	if isinstance(v, int) and not isinstance(v, bool) and abs(v) > 2 ** 53 - 1:  # Number.MAX_SAFE_INTEGER
		return str(v)
	if isinstance(v, float) and not math.isfinite(v):
		return str(v)
	return v

ROW_COL = "__row"

INTEGER = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER",
	"UBIGINT", "UHUGEINT")
NUMERIC = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER",
	"UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL")
AGGREGATES = {"count": "COUNT({})", "sum": "SUM({})", "avg": "AVG({})", "min": "MIN({})", "max": "MAX({})",
	"count_distinct": "COUNT(DISTINCT {})"}
COMPARE = {"eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
# Longest prefixes first so ">=" is not read as ">"
PREFIXES = [(">=", "gte"), ("<=", "lte"), ("!=", "ne"), (">", "gt"), ("<", "lt"), ("=", "eq")]

def number(value, col_type):
	# Integer columns compare as exact ints: float() would make 2**53 + 1 equal 2**53
	try:
		if col_type in INTEGER:
			try:
				return int(value)
			except ValueError:
				pass
		return float(value)
	except (TypeError, ValueError):
		raise DataError(f"Not a number: {value}")

def is_numeric(col_type):
	return col_type.split("(")[0] in NUMERIC

def quote(name):
	return '"' + name.replace('"', '""') + '"'

def parse_filter(expr):
	expr = expr.strip()
	if expr.lower() == "empty":
		return "empty", None
	if expr.lower() == "!empty":
		return "not_empty", None
	for prefix, op in PREFIXES:
		if expr.startswith(prefix):
			return op, expr[len(prefix):].strip()
	return "contains", expr

def items(view, key):
	# The view comes from the browser: check its shape so bad input is a 400, not a crash
	value = view.get(key) or []
	if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
		raise DataError(f"{key} must be a list of objects")
	return value

def names(view, key):
	value = view.get(key) or []
	if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
		raise DataError(f"{key} must be a list of column names")
	return value

def like(text):
	# "contains" pattern with % and _ matched literally
	return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

def count_alias(taken):
	# "count", unless a group or shown column already has that name (static/app.js mirrors this rule)
	name, i = "count", 0
	while name in taken:
		i += 1
		name = f"count_{i}"
	return name

def build_sql(view, columns, row_col=None):
	"""The only place SQL is built: names are checked against the table, values are bound with ?."""
	types = {c["name"]: c["type"] for c in columns}
	def col(name):
		if not isinstance(name, str) or name not in types:
			raise DataError(f"Unknown column: {name}")
		return quote(name)

	where, params = [], []
	for f in items(view, "filters"):
		c = col(f.get("col"))
		expr = str(f.get("expr") or "")
		if not expr.strip():
			continue
		op, value = parse_filter(expr)
		text = f"CAST({c} AS VARCHAR)"
		if op == "contains":
			where.append(f"{text} ILIKE ? ESCAPE '\\'")
			params.append(like(value))
		elif op in ("empty", "not_empty"):
			cond = f"({c} IS NULL OR {text} = '')"
			where.append(cond if op == "empty" else f"NOT {cond}")
		elif is_numeric(types[f["col"]]):
			params.append(number(value, types[f["col"]]))
			where.append(f"{c} {COMPARE[op]} ?")
		else:
			where.append(f"{text} {COMPARE[op]} ?")
			params.append(value)

	# Exact filters from a drilldown: values never go through the typed filter syntax
	for w in items(view, "where"):
		c = col(w.get("col"))
		op, value = w.get("op"), w.get("value")
		if op == "empty" or (op == "eq" and value is None):
			where.append(f"({c} IS NULL OR CAST({c} AS VARCHAR) = '')")
		elif op != "eq":
			raise DataError(f"Unknown filter: {op}")
		elif is_numeric(types[w["col"]]):
			where.append(f"{c} = ?")
			params.append(number(value, types[w["col"]]))
		else:
			where.append(f"CAST({c} AS VARCHAR) = ?")
			params.append(str(value).lower() if isinstance(value, bool) else str(value))

	shown = names(view, "columns") or list(types)
	shown_sql = [col(n) for n in shown]
	search = str(view.get("search") or "").strip()
	if search:
		where.append("(" + " OR ".join(f"CAST({c} AS VARCHAR) ILIKE ? ESCAPE '\\'" for c in shown_sql) + ")")
		params += [like(search)] * len(shown_sql)

	group_by = names(view, "group_by")
	aggregates = items(view, "aggregates")
	if group_by:
		groups = [col(g) for g in group_by]
		# Unlike the plain table, no columns here means none beside the groups, so the export matches the screen
		extra = names(view, "columns")
		count_name = count_alias(group_by + extra)
		select, outputs = list(groups) + [f"COUNT(*) AS {quote(count_name)}"], list(group_by) + [count_name]
		for a in aggregates:
			fn, name = a.get("fn"), a.get("col")
			c = col(name)
			if fn not in AGGREGATES:
				raise DataError(f"Unknown aggregate: {fn}")
			if fn in ("sum", "avg") and not is_numeric(types[name]):
				raise DataError(f"{fn} needs a number column: {name}")
			alias = f"{fn}_{name}"
			select.append(f"{AGGREGATES[fn].format(c)} AS {quote(alias)}")
			outputs.append(alias)
		# The other shown columns stay: each group's distinct values, sorted and joined (empty values left out).
		# Capped: a column with a value per row would otherwise put every row of the group into one cell.
		for name in extra:
			if name not in outputs:
				c = col(name)
				values = f"list_sort(list(DISTINCT {c}) FILTER (WHERE {c} IS NOT NULL))"
				select.append(f"CASE WHEN len({values}) > {MAX_LISTED} "
					f"THEN array_to_string(list_slice({values}, 1, {MAX_LISTED}), ', ') || ', … (+' || (len({values}) - {MAX_LISTED}) || ' more)' "
					f"ELSE array_to_string({values}, ', ') END AS {quote(name)}")
				outputs.append(name)
	else:
		select, outputs = shown_sql, list(types)  # may sort by a hidden column

	sql = f"SELECT {', '.join(select)} FROM t"
	if where:
		sql += " WHERE " + " AND ".join(where)
	if group_by:
		sql += " GROUP BY " + ", ".join(groups)
	order = []
	for s in items(view, "sort"):
		if s.get("col") not in outputs:
			raise DataError(f"Unknown column: {s.get('col')}")
		if s.get("dir") not in ("asc", "desc"):
			raise DataError(f"Unknown sort direction: {s.get('dir')}")
		order.append(f"{quote(s['col'])} {s['dir'].upper()}")
	# Tiebreak so LIMIT/OFFSET pages never overlap: group keys, or file order
	order += groups if group_by else [quote(row_col or ROW_COL)]
	sql += " ORDER BY " + ", ".join(order)
	return sql, params
