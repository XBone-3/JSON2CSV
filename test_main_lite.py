import json
import os
import tempfile

from main_lite import get_table_data, load_json

# Mixed key order and a missing key must not shift values into the wrong column.
items = [{"a": 1, "b": 2}, {"b": 3, "a": 4}, {"a": 5, "c": 6}]
expected = (["a", "b", "c"], [[1, 2, None], [4, 3, None], [5, None, 6]])
assert get_table_data(items, 'list') == expected
assert get_table_data({"k": items}, 'dict', 'k') == expected

# UTF-8 text (with and without BOM) must read back unchanged.
for enc in ('utf-8', 'utf-8-sig'):
	with tempfile.NamedTemporaryFile('w', encoding=enc, suffix='.json', delete=False) as f:
		json.dump([{"name": "café 東京"}], f, ensure_ascii=False)
	try:
		assert load_json(f.name) == [{"name": "café 東京"}], enc
	finally:
		os.remove(f.name)

# Nested values must save to Excel as JSON text instead of raising.
from openpyxl import load_workbook
from main_lite import save_to_excel
base = os.path.join(tempfile.gettempdir(), 'json2csv_test')
save_to_excel(base, ["x"], [[{"k": [1, 2]}]])
try:
	assert load_workbook(base + '.xlsx').active['A2'].value == '{"k": [1, 2]}'
finally:
	os.remove(base + '.xlsx')

# A list of rows works the same at the root and under a key; header-only is still a table.
rows = [["h1", "h2"], [1, 2]]
assert get_table_data(rows, 'list') == (["h1", "h2"], [[1, 2]])
assert get_table_data({"k": rows}, 'dict', 'k') == (["h1", "h2"], [[1, 2]])
assert get_table_data([["h1"]], 'list') == (["h1"], [])
# No table: empty list, scalars, missing key, key pointing at a non-list.
for data, key in [([], None), ([1, 2], None), ({"k": []}, 'k'), ({"k": 5}, 'k'), ({}, 'x')]:
	assert get_table_data(data, 'dict' if key else 'list', key) == ([], []), (data, key)

# Clipboard CSV must quote commas, quotes and line breaks so it parses back unchanged.
import csv, io
from main_lite import copy_to_clipboard
class FakeRoot:
	def clipboard_clear(self): pass
	def clipboard_append(self, s): self.text = s
from unittest import mock
fake = FakeRoot()
tricky = [["Smith, John", 'say "hi"', "two\nlines"]]
with mock.patch('main_lite.messagebox.showinfo'):
	copy_to_clipboard(fake, ["a", "b", "c"], tricky)
assert list(csv.reader(io.StringIO(fake.text))) == [["a", "b", "c"]] + tricky

print("ok")
