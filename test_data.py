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

print("ok")
