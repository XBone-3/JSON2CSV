import json
import os
import tempfile
import threading

import duckdb

from main_lite import cell, determine_json_structure, get_table_data, write_csv

INVALID = "Unsupported or invalid JSON structure."
NO_TABLE = "No table found. Expected a list of objects, or a list of rows with a header row first."

class DataError(Exception):
	"""A problem to show the user as-is."""

class Dataset:
	def __init__(self):
		self.con = duckdb.connect()
		self.lock = threading.Lock()
		self.name = ''
		self.columns = []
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
			return {"keys": list(data.keys())}
		self._pending = None
		if json_type != 'list':
			raise DataError(INVALID)
		return self._load(*get_table_data(data, 'list'), stem)

	def choose_key(self, key):
		if not self._pending or key not in self._pending[0]:
			raise DataError("Please select a data key.")
		data, stem = self._pending
		return self._load(*get_table_data(data, 'dict', key), stem)

	def _load(self, headers, rows, stem):
		if not headers:
			raise DataError(NO_TABLE)
		# One path for every JSON shape: write today's CSV, let DuckDB sniff types over the whole file
		fd, tmp = tempfile.mkstemp(suffix='.csv')
		try:
			with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
				write_csv(f, headers, ([cell(v) for v in row] for row in rows))
			with self.lock:
				# Build under a new name and swap only on success, so a failed load keeps the old table
				self.con.execute("CREATE OR REPLACE TABLE t_new AS SELECT * FROM read_csv(?, header=true, sample_size=-1)", [tmp])
				self.con.execute("DROP TABLE IF EXISTS t")
				self.con.execute("ALTER TABLE t_new RENAME TO t")
				self.columns = [{"name": r[0], "type": r[1]} for r in self.con.execute("DESCRIBE t").fetchall()]
				total = self.con.execute("SELECT COUNT(*) FROM t").fetchone()[0]
				self.name = stem
		finally:
			os.remove(tmp)
		return {"columns": self.columns, "total": total}
