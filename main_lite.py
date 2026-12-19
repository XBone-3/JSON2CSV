import json
import os
import tkinter as tk
from tkinter import filedialog, messagebox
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

def save_to_excel(path, headers, rows):
	wb = Workbook()
	ws = wb.active
	ws.append(headers)
	for row in rows:
		# openpyxl rejects dict/list cells, so store nested values as JSON text
		ws.append([json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for v in row])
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

def run_gui():
	root = tk.Tk()
	root.title("JSON to Excel Converter (No pandas)")
	# The exe has no console, so show any error from a button as a dialog instead of losing it
	root.report_callback_exception = lambda exc, val, tb: messagebox.showerror("Error", f"{exc.__name__}: {val}")

	min_height = 170
	max_height = 240
	root.geometry(f"400x{min_height}")

	tk.Label(root, text="Select JSON file:").pack(pady=(10, 2))
	file_entry = tk.Entry(root, width=40)
	file_entry.pack(padx=10)
	browse_btn = tk.Button(root, text="Browse")
	browse_btn.pack(pady=(2, 10))

	key_label = tk.Label(root, text="Select data key:")
	key_var = tk.StringVar()
	key_radio_frame = tk.Frame(root)

	def show_data_key_widgets(show, keys=None):
		key_label.pack_forget()
		key_radio_frame.pack_forget()
		if show and keys:
			key_label.pack(pady=(0, 2))
			for widget in key_radio_frame.winfo_children():
				widget.destroy()
			for k in keys:
				tk.Radiobutton(key_radio_frame, text=k, variable=key_var, value=k).pack(anchor='w')
			key_radio_frame.pack(padx=10, pady=(0, 10))
			root.geometry(f"400x{max_height}")
		else:
			root.geometry(f"400x{min_height}")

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

	btn_frame = tk.Frame(root)
	btn_frame.pack(side=tk.BOTTOM, pady=15)
	tk.Button(btn_frame, text="Convert to Excel", command=lambda: on_convert(False)).pack(side=tk.LEFT, padx=10)
	tk.Button(btn_frame, text="Convert to CSV", command=lambda: on_convert(True)).pack(side=tk.LEFT, padx=10)
	tk.Button(btn_frame, text="Copy to Clipboard", command=on_copy).pack(side=tk.LEFT, padx=10)

	root.mainloop()

if __name__ == "__main__":
	run_gui()
