# JSON2CSV
A small desktop tool that converts a JSON file to CSV or Excel, or copies it to the clipboard as CSV.

## Supported JSON

- A list of objects: `[{"name": "A", "age": 1}, {"name": "B", "age": 2}]`
  Columns come from all keys, in the order they first appear. Missing keys stay empty.
- A list of rows with a header row first: `[["name", "age"], ["A", 1], ["B", 2]]`
- An object holding one of the above under a key: `{"items": [...]}`
  After you pick the file, choose the key in the window.

Nested values (objects or lists inside a cell) are written as JSON text in Excel.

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

### Testing

```bash
python test_main_lite.py
```

Prints `ok` when all checks pass.

### Building the Windows exe

```bash
pyinstaller main_lite.spec
```

The exe is written to `dist/main_lite.exe`.
