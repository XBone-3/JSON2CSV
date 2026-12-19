import json

from data import Dataset, DataError

def load(obj, key=None):
	ds = Dataset()
	r = ds.open_bytes(json.dumps(obj).encode(), 'f.json')
	if key:
		r = ds.choose_key(key)
	return ds, r

def rows(ds):
	return ds.con.execute('SELECT * FROM t').fetchall()

# --- Loader: same rules as main_lite (first-seen columns, missing keys empty, nested as JSON text)
items = [{"a": 1, "b": "x"}, {"b": "y", "a": 4}, {"a": 5, "c": {"k": [1]}}]
ds, r = load(items)
assert [c["name"] for c in r["columns"]] == ["a", "b", "c"] and r["total"] == 3
assert rows(ds)[2] == (5, None, '{"k": [1]}'), rows(ds)
assert ds.columns[0]["type"] in ("BIGINT", "INTEGER"), ds.columns  # numbers stay numeric

# Dict root: keys first; a key holding no table errors but another key still works
ds, r = load({"meta": 5, "items": items})
assert r == {"keys": ["meta", "items"]}
try:
	ds.choose_key("meta")
	assert False
except DataError as e:
	assert str(e).startswith("No table found")
assert ds.choose_key("items")["total"] == 3

ds, r = load([["h1", "h2"], [1, 2]])
assert rows(ds) == [(1, 2)]
ds, r = load([["h1"]])
assert r["total"] == 0  # header-only is still a table
ds, r = load([["a", "a"], [1, 2]])
assert len({c["name"] for c in r["columns"]}) == 2  # duplicate headers get distinct names
# A type change late in the file must not fail the load
ds, r = load([{"m": 1}] * 2000 + [{"m": "text"}])
assert ds.columns[0]["type"] == "VARCHAR"

ds = Dataset()
ds.open_bytes(b'\xef\xbb\xbf[{"n": "caf\xc3\xa9"}]', 'bom.json')
assert rows(ds) == [("café",)]

# A bad file keeps the previous dataset loaded
good = Dataset()
good.open_bytes(b'[{"a":1}]', 'g.json')
for bad in (b'not json', b'5', b'\xff\xfe', b'[]'):
	try:
		good.open_bytes(bad, 'b.json')
		assert False, bad
	except DataError:
		pass
assert rows(good) == [(1,)] and good.name == 'g'

# --- build_sql / query
from data import build_sql, parse_filter
assert parse_filter("lon") == ("contains", "lon") and parse_filter(">=5") == ("gte", "5")
assert parse_filter("!=x") == ("ne", "x") and parse_filter("empty") == ("empty", None)
assert parse_filter("!empty") == ("not_empty", None) and parse_filter("<3") == ("lt", "3")
data = [{"name": "Ann", "city": "London", "amt": 10, 'a"b': 1, "x.y": "p"},
        {"name": "Bob", "city": "Paris", "amt": 200, 'a"b': 2, "x.y": "q"},
        {"name": "Cy", "city": "London", "amt": 30, 'a"b': 3, "x.y": None}]
ds = Dataset()
ds.open_bytes(json.dumps(data).encode(), 'd.json')
q = ds.query
assert q({"filters": [{"col": "city", "expr": "lon"}]})["total"] == 2
assert q({"filters": [{"col": "amt", "expr": ">20"}]})["total"] == 2
assert q({"filters": [{"col": "amt", "expr": "=10"}]})["total"] == 1
assert q({"filters": [{"col": "city", "expr": "!=Paris"}]})["total"] == 2
assert q({"filters": [{"col": "x.y", "expr": "empty"}]})["total"] == 1
assert q({"filters": [{"col": "x.y", "expr": "!empty"}]})["total"] == 2
assert q({"filters": [{"col": "x.y", "expr": ""}]})["total"] == 3  # blank filter is ignored
assert q({"search": "par", "columns": ["name", "city"]})["total"] == 1
r = q({"columns": ["name"], "sort": [{"col": "amt", "dir": "desc"}]})
assert r["columns"] == ["name"] and r["rows"] == [["Bob"], ["Cy"], ["Ann"]], r
assert q({"columns": ['a"b'], "sort": [{"col": 'a"b', "dir": "desc"}]})["rows"][0] == [3]
g = q({"group_by": ["city"], "aggregates": [{"col": "amt", "fn": "sum"}],
       "sort": [{"col": "sum_amt", "dir": "desc"}]})
assert g["columns"] == ["city", "count", "sum_amt"]
assert g["rows"] == [["Paris", 1, 200], ["London", 2, 40]] and g["total"] == 2, g
assert q({"group_by": ["city"], "aggregates": [{"col": "name", "fn": "count_distinct"}]})["total"] == 2
assert q({"limit": 1, "offset": 1, "sort": [{"col": "name", "dir": "asc"}]})["rows"][0][0] == "Bob"
for bad in [{"columns": ["nope"]}, {"filters": [{"col": "amt", "expr": ">abc"}]},
            {"group_by": ["city"], "aggregates": [{"col": "name", "fn": "sum"}]},
            {"group_by": ["city"], "aggregates": [{"col": "amt", "fn": "drop"}]},
            {"sort": [{"col": "amt", "dir": "sideways"}]}]:
	try:
		q(bad)
		assert False, bad
	except DataError:
		pass
try:
	q({"filters": [{"col": "amt", "expr": ">abc"}]})
except DataError as e:
	assert str(e) == "Not a number: abc"
# Unsorted pages need a stable order: file order for rows, group keys for groups
assert [r[0] for r in q({"columns": ["name"]})["rows"]] == ["Ann", "Bob", "Cy"]
assert [r[0] for r in q({"group_by": ["city"]})["rows"]] == ["London", "Paris"]
assert [r[0] for r in q({"group_by": ["city"], "sort": [{"col": "count", "dir": "asc"}]})["rows"]] == ["Paris", "London"]

# --- stats and export
import csv, os, tempfile
import data as D
from openpyxl import load_workbook
s = ds.stats("city", {})
assert s["distinct"] == 2 and s["top"][0] == ["London", 2] and s["empty"] == 0, s
assert ds.stats("x.y", {})["empty"] == 1
assert ds.stats("amt", {"filters": [{"col": "city", "expr": "=Paris"}]})["max"] == 200
assert ds.stats("amt", {"group_by": ["city"]})["distinct"] == 3  # grouping is ignored
view = {"columns": ["name", "amt"], "filters": [{"col": "amt", "expr": ">20"}],
        "sort": [{"col": "amt", "dir": "asc"}], "offset": 1, "limit": 1}
p = os.path.join(tempfile.gettempdir(), "json2csv_exp.csv")
ds.export(view, "csv", p)
with open(p, encoding="utf-8", newline="") as f:
	got = list(csv.reader(f))
full = dict(view, offset=0, limit=1000)
assert got == [["name", "amt"]] + [[str(v) for v in r] for r in ds.query(full)["rows"]], got  # offset/limit ignored
assert len(got) == 3
ds.export({"group_by": ["city"]}, "csv", p)
with open(p, encoding="utf-8", newline="") as f:
	assert next(csv.reader(f)) == ["city", "count"]
os.remove(p)
n = Dataset()
n.open_bytes(json.dumps([{"j": {"k": 1}}]).encode(), 'n.json')
x = p + ".xlsx"
n.export({}, "xlsx", x)
assert load_workbook(x).active["A2"].value == '{"k": 1}'
os.remove(x)
D.EXCEL_MAX_ROWS = 2
try:
	ds.export({}, "xlsx", x)
	assert False
except DataError as e:
	assert str(e) == "Too many rows for Excel; use CSV"
finally:
	D.EXCEL_MAX_ROWS = 1048575
assert not os.path.exists(x)

# --- review fixes
# Ragged list-of-rows: short rows padded, extra cells get generated column names
ds, r = load([["a", "b"], [1, 2, 3], [1]])
assert [c["name"] for c in r["columns"]] == ["a", "b", "column3"], r
assert rows(ds) == [(1, 2, 3), (1, None, None)], rows(ds)
# Drilldown uses exact structured filters: spaces and operator-looking values match only themselves
ds, r = load([{"v": " x "}, {"v": "x"}, {"v": "=5"}, {"v": "empty"}, {"v": None}])
for value, want in ((" x ", [" x "]), ("x", ["x"]), ("=5", ["=5"]), ("empty", ["empty"])):
	got = ds.query({"where": [{"col": "v", "op": "eq", "value": value}]})["rows"]
	assert [r[0] for r in got] == want, (value, got)
assert ds.query({"where": [{"col": "v", "op": "empty"}]})["total"] == 1
for bad in ({"where": [{"col": "v", "op": "gt", "value": "1"}]}, {"where": [{"col": "nope", "op": "eq", "value": 1}]}):
	try:
		ds.query(bad)
		assert False, bad
	except DataError:
		pass
# Big integers: exact filtering, and sent as text so the browser can't round them
big = [{"id": 9007199254740993}, {"id": 9007199254740992}, {"id": "12345678901234567890123"}]
ds, r = load(big)
assert ds.query({"filters": [{"col": "id", "expr": "=9007199254740993"}]})["total"] == 1
got = ds.query({"sort": [{"col": "id", "dir": "asc"}]})["rows"]
assert got == [["9007199254740992"], ["9007199254740993"], ["12345678901234567890123"]], got
assert ds.query({"where": [{"col": "id", "op": "eq", "value": "12345678901234567890123"}]})["total"] == 1
assert ds.stats("id", {})["max"] == "12345678901234567890123"
# NaN / Infinity become text so the response stays valid JSON
ds = Dataset()
ds.open_bytes(b'[{"f": NaN}, {"f": 1.5}, {"f": Infinity}]', 'n.json')
assert json.loads(json.dumps(ds.query({})["rows"], allow_nan=False)) == [["nan"], [1.5], ["inf"]]
# Grouping by a column named "count" keeps both columns
ds, r = load([{"count": 1}, {"count": 1}, {"count": 2}])
g = ds.query({"group_by": ["count"], "sort": [{"col": "count", "dir": "asc"}]})
assert g["columns"] == ["count", "count_1"] and g["rows"] == [[1, 2], [2, 1]], g
# Stats after a drilldown use the drilldown filter too
assert ds.stats("count", {"where": [{"col": "count", "op": "eq", "value": 2}]})["distinct"] == 1

# A failed file leaves the previous file's key list usable
ds, r = load({"a": [{"x": 1}], "b": [{"y": 2}]})
ds.choose_key("a")
try:
	ds.open_bytes(b"[]", "bad.json")
	assert False
except DataError:
	pass
assert [c["name"] for c in ds.choose_key("b")["columns"]] == ["y"]

print("ok")
