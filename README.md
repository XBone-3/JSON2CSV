# JSON2CSV
Converts a JSON file to CSV or Excel, or copies it to the clipboard as CSV.

Two versions:
- **Web explorer** (`app.py`): opens in your browser so you can view, filter, sort and group the data before exporting.
- **Simple converter** (`main_lite.py`): a small window that converts the whole file in one click.

## Supported JSON

- A list of objects: `[{"name": "A", "age": 1}, {"name": "B", "age": 2}]`
  Columns come from all keys, in the order they first appear. Missing keys stay empty.
- A list of rows with a header row first: `[["name", "age"], ["A", 1], ["B", 2]]`
- An object holding one of the above under a key: `{"items": [...]}`
  After you pick the file, choose the key in the window.

Nested values (objects or lists inside a cell) are written as JSON text.
In the web explorer, a column that holds only numbers (or only true/false) sorts and filters as numbers. Anything else, including text that looks like a number such as `"00123"` or `"2.50"`, stays text exactly as written.

## Getting Started

### Prerequisites
- Python 3.8 or higher

### Installation

```bash
git clone <repository-url>
cd JSON2CSV
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

### Running

```bash
python main_lite.py
```

1. Click **Browse** and pick a `.json` file.
2. If the file is an object, choose the data key.
3. Click **Convert to Excel**, **Convert to CSV** or **Copy to Clipboard**.

A save dialog opens in the input file's folder with the name filled in (`data.json` → `data.csv` / `data.xlsx`). You can change the folder or name, and you are asked before an existing file is replaced.

### Web explorer

```bash
python app.py
```

This starts a local server on your machine only (127.0.0.1) and opens the browser. Close the console window to stop it.

1. Drop a `.json` file on the page, or click **Open file…**. If the file is an object, pick the data key.
2. Shape the data:
   - **Columns** panel: tick columns to show or hide them, drag them to reorder, search by name, All / None.
   - **Sort**: click a header. Ctrl+click adds more sort columns.
   - **Filter**: type in the box under a header (syntax below). **Search all** looks in every visible column.
   - **Group by**: pick one or more columns and add aggregates (count, count distinct, sum, average, min, max). Click a group to see its rows; **← Back to groups** returns.
   - **Header menu** (⋮): sort, hide, group by this column, show stats (distinct, empty, min/max, top 10 values).
3. **CSV**, **Excel** or **Copy** exports exactly what is on screen: visible columns, filters, sort and grouping (all pages, not just the current one). Excel is limited to 1,048,575 rows; use CSV for more.

Filter syntax:

| Type | Meaning |
|---|---|
| `lon` | contains (ignores case) |
| `=x` / `!=x` | equals / not equals |
| `>5` `>=5` `<5` `<=5` | compare (as numbers in number columns) |
| `empty` / `!empty` | blank / not blank |

A 50 MB file opens in under 10 seconds. Memory use is about 6–8 times the file size while it opens.

### Testing

```bash
python test_main_lite.py
python test_data.py
python test_app.py
```

Each prints `ok` when all checks pass.

### Building the Windows exe

```bash
pyinstaller app.spec        # web explorer -> dist/JSON2CSV-Explorer.exe
pyinstaller main_lite.spec  # simple converter -> dist/main_lite.exe
```
