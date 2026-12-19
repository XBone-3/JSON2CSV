"use strict";
// One view object drives every query and export; the server builds the SQL from it.
// where: exact filters set by a drilldown; filters: the typed header-filter boxes
const view = { columns: [], sort: [], filters: [], where: [], search: "", group_by: [], aggregates: [] };
let allColumns = [];   // [{name, type}] in panel order
let fileTotal = 0;     // rows in the file, for "filtered from"
let lastTotal = 0;
let version = 0;       // which load of the file this page shows; a group page sends it so a newer file can't answer
let table = null;
// A group page is this same page opened in a new tab with its view in the URL hash
const groupPage = location.hash.length > 1;
const stamped = (v) => ({ ...v, version: groupPage ? version : undefined });

const $ = (id) => document.getElementById(id);
const NUMERIC = ["TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT",
	"UINTEGER", "UBIGINT", "UHUGEINT", "FLOAT", "DOUBLE", "DECIMAL"];
const isNumeric = (name) => {
	const c = allColumns.find((c) => c.name === name);
	return !!c && NUMERIC.includes(c.type.split("(")[0]);
};
const FNS = { count: "count", count_distinct: "count distinct", sum: "sum", avg: "average", min: "min", max: "max" };

async function api(path, body, raw) {
	const res = await fetch(path, {
		method: "POST",
		body: raw ? body : JSON.stringify(body),
		headers: raw ? { "X-Filename": encodeURIComponent(raw) } : { "Content-Type": "application/json" },
	});
	if (!res.ok) {
		let msg = `${res.status} ${res.statusText}`;
		try { msg = (await res.json()).error || msg; } catch (e) { /* not JSON */ }
		throw new Error(msg);
	}
	return res;
}

let toastTimer;
function toast(msg, info) {
	const t = $("toast");
	t.textContent = msg;
	t.className = info ? "info" : "";
	t.hidden = false;
	clearTimeout(toastTimer);
	toastTimer = setTimeout(() => { t.hidden = true; }, info ? 3000 : 6000);
}

// ---------- open a file or an API response ----------
async function openFile(file) {
	if (!file) return;
	try {
		await openSource(`Loading ${(file.size / 1048576).toFixed(1)} MB…`, () => api("/api/file", file, file.name), file.name);
	} catch (e) {
		toast(e.message);
	}
}

// Both a file and a fetched response arrive as JSON the server loads. Throws what went wrong for the caller to show.
async function openSource(loading, request, name) {
	if (groupPage) return;  // a group page shows the main page's data; loading other data would change that page too
	setStatus(loading);
	// If the new data fails, the old data stays loaded, so put its name and keys back too
	const before = { name: $("file-name").textContent, keys: [...$("key").options], key: $("key").value, hidden: $("key-wrap").hidden };
	try {
		const r = await (await request()).json();
		name = r.name || name;
		$("file-name").textContent = name;
		if (r.keys) {
			const sel = $("key");
			sel.replaceChildren(...r.keys.map((k) => new Option(k, k)));
			$("key-wrap").hidden = false;
			if (!r.keys.length) throw new Error("No table found. Expected a list of objects, or a list of rows with a header row first.");
			// Start on the key the server found a table under (API responses put counts and links beside the list)
			const key = r.suggested ?? r.keys[0];
			sel.value = key;
			// No key holds a table: show this data's key picker, and stop showing the old data
			if (!(await chooseKey(key))) clearData(`Pick a data key for ${name}`);
		} else {
			$("key-wrap").hidden = true;
			loaded(r);
		}
	} catch (e) {
		if (table) {
			$("file-name").textContent = before.name;
			$("key").replaceChildren(...before.keys);
			$("key").value = before.key;
			$("key-wrap").hidden = before.hidden;
		}
		setStatus(table ? statusText() : "");
		throw e;
	}
}

// ---------- load from an API with a pasted cURL command ----------
// The server makes the request: the browser itself may not call other sites (CORS), and the command often carries cookies or tokens
const isCurl = (text) => /^\s*curl(\.exe)?\s/i.test(text);

function openCurlDialog(text) {
	if (groupPage) return;
	if (text !== undefined) $("curl-text").value = text.trim();
	$("curl-error").hidden = true;
	if (!$("curl").open) $("curl").showModal();
	$("curl-text").focus();
}

let fetching = false;
async function fetchCurl() {
	const command = $("curl-text").value.trim();
	if (fetching) return;
	if (!isCurl(command)) {
		$("curl-error").textContent = "Paste a command that starts with curl.";
		$("curl-error").hidden = false;
		return;
	}
	fetching = true;
	$("curl-go").disabled = true;
	$("curl-go").firstChild.textContent = "Fetching… ";
	$("curl-error").hidden = true;
	try {
		await openSource("Fetching from the API…", () => api("/api/curl", { command }));
		$("curl").close();
	} catch (e) {
		$("curl-error").textContent = e.message;
		$("curl-error").hidden = false;
	} finally {
		fetching = false;
		$("curl-go").disabled = false;
		$("curl-go").firstChild.textContent = "Fetch ";
	}
}

for (const b of document.querySelectorAll("[data-curl]")) b.addEventListener("click", () => openCurlDialog());
$("curl-go").addEventListener("click", fetchCurl);
$("curl-cancel").addEventListener("click", () => $("curl").close());
$("curl-text").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); fetchCurl(); } });
// Pasting a cURL command anywhere outside a text box fetches it straight away; the dialog shows progress and any error
document.addEventListener("paste", (e) => {
	if (e.target.closest("input, textarea, select, [contenteditable]") || groupPage) return;
	const text = e.clipboardData.getData("text");
	if (!isCurl(text)) return;
	e.preventDefault();
	openCurlDialog(text);
	fetchCurl();
});

function clearData(message) {
	if (table) { table.destroy(); table = null; }
	$("table").hidden = true;
	$("columns-panel").hidden = true;
	$("controls").hidden = true;
	$("no-cols").hidden = true;
	$("drop").hidden = false;
	for (const id of ["export-csv", "export-xlsx", "copy"]) $(id).disabled = true;
	setStatus(message);
}

let keyRequest = 0;
async function chooseKey(key) {
	const mine = ++keyRequest;
	try {
		const r = await (await api("/api/table", { key })).json();
		if (mine === keyRequest) loaded(r);  // a slower, older key choice must not win
		return true;
	} catch (e) {
		toast(e.message);
		setStatus(table ? statusText() : "");
		return false;
	}
}

function loaded(r, start) {
	allColumns = r.columns;
	fileTotal = r.total;
	version = r.version;
	Object.assign(view, { columns: r.columns.map((c) => c.name), sort: [], filters: [], where: [], search: "", group_by: [], aggregates: [] }, start);
	$("search").value = view.search;
	$("drop").hidden = true;
	$("table").hidden = false;
	$("columns-panel").hidden = false;
	$("controls").hidden = false;
	for (const id of ["export-csv", "export-xlsx", "copy"]) $(id).disabled = false;
	renderPanel();
	renderGroupControls();
	buildTable();
}

// ---------- the table ----------
const emptyGroup = (cell) => {
	const v = cell.getValue();
	if (v !== null && v !== "") return String(v);
	const s = document.createElement("span");
	s.className = "empty-value";
	s.textContent = "(empty)";
	return s;
};
const titleText = (cell) => { const s = document.createElement("span"); s.textContent = cell.getValue(); return s; };

// Same output order as build_sql in data.py: group columns, count, totals, then the other shown columns
function columnDefs() {
	const grouped = view.group_by.length > 0;
	const measures = grouped ? [countAlias(), ...view.aggregates.map((a) => `${a.fn}_${a.col}`)] : [];
	const keys = [...view.group_by, ...measures];
	const others = grouped ? view.columns.filter((n) => !keys.includes(n)) : [];
	const names = grouped ? [...keys, ...others] : view.columns;
	return names.map((name) => ({
		title: name,
		field: name,
		titleFormatter: titleText,
		headerFilter: grouped ? false : "input",
		headerFilterPlaceholder: "filter…",
		headerMenu: grouped ? undefined : headerMenu,
		hozAlign: measures.includes(name) || (!grouped && isNumeric(name)) ? "right" : "left",
		// Other columns hold a group's distinct values joined; hover shows the whole list when the cell cuts it off
		tooltip: others.includes(name),
		// An empty group value gets a visible label, so it can be found and clicked
		formatter: grouped && view.group_by.includes(name) ? emptyGroup : "plaintext",
	}));
}

// Same rule as count_alias in data.py
function countAlias() {
	let name = "count", i = 0;
	while (view.group_by.includes(name) || view.columns.includes(name)) name = `count_${++i}`;
	return name;
}

const headerMenu = [
	{ label: "Sort ascending", action: (e, col) => table.setSort(col.getField(), "asc") },
	{ label: "Sort descending", action: (e, col) => table.setSort(col.getField(), "desc") },
	{ label: "Hide column", action: (e, col) => { view.columns = view.columns.filter((n) => n !== col.getField()); renderPanel(); buildTable(); } },
	{ label: "Group by this column", action: (e, col) => addGroup(col.getField()) },
	{ label: "Show stats", action: (e, col) => showStats(col.getField()) },
];

function buildTable() {
	if (table) { table.destroy(); table = null; }
	const empty = !view.group_by.length && !view.columns.length;
	$("no-cols").hidden = !empty;
	$("table").hidden = empty;
	$("table").classList.toggle("grouped", view.group_by.length > 0);
	// The marigold "lens" styling shows while the view is a summary or a drilled-in slice
	document.body.classList.toggle("is-grouped", view.group_by.length > 0);
	document.body.classList.toggle("is-drilled", view.where.length > 0);
	if (empty) { setStatus(statusText()); return; }
	const defs = columnDefs();
	const fields = new Set(defs.map((d) => d.field));
	// Drop sorts on columns the new layout doesn't have
	view.sort = view.sort.filter((s) => fields.has(s.col));
	table = new Tabulator("#table", {
		height: "100%",
		layout: view.group_by.length ? "fitDataFill" : "fitDataStretch",
		nestedFieldSeparator: false,  // column names like "a.b" are plain names, not paths
		movableColumns: !view.group_by.length,
		columns: defs,
		placeholder: "No rows match",
		pagination: true,
		paginationMode: "remote",
		paginationSize: 100,
		paginationCounter: "rows",
		sortMode: "remote",
		filterMode: "remote",
		headerFilterLiveFilterDelay: 300,
		initialSort: view.sort.map((s) => ({ column: s.col, dir: s.dir })),
		initialHeaderFilter: view.group_by.length ? [] : view.filters.map((f) => ({ field: f.col, value: f.expr })),
		ajaxURL: "/api/query",
		ajaxRequestFunc: query,
	});
	table.on("columnMoved", () => {
		view.columns = table.getColumns().map((c) => c.getField());
		reorderPanel();
	});
	table.on("rowClick", (e, row) => { if (view.group_by.length) openGroup(row.getData()); });
}

async function query(url, config, params) {
	// Tabulator owns sort and header filters; copy them into the view so export and stats see them
	view.sort = (params.sort || []).map((s) => ({ col: s.field, dir: s.dir }));
	if (!view.group_by.length) view.filters = (params.filter || []).map((f) => ({ col: f.field, expr: String(f.value ?? "") }));
	const size = params.size || 100;
	try {
		const r = await (await api("/api/query", { ...stamped(view), offset: ((params.page || 1) - 1) * size, limit: size })).json();
		lastTotal = r.total;
		setStatus(statusText());
		const data = r.rows.map((row) => Object.fromEntries(r.columns.map((c, i) => [c, row[i]])));
		return { last_page: Math.max(1, Math.ceil(r.total / size)), last_row: r.total, data };
	} catch (e) {
		toast(e.message);
		return { last_page: 1, last_row: 0, data: [] };
	}
}

// Status is a row of separate items: a plain string, or [text, className] pairs
function setStatus(parts) {
	$("status").replaceChildren(...(typeof parts === "string" ? [[parts, ""]] : parts).map(([text, cls]) => {
		const span = document.createElement("span");
		span.textContent = text;
		if (cls) span.className = cls;
		return span;
	}));
}
const isNarrowed = () => view.filters.some((f) => f.expr.trim()) || view.search.trim() || view.where.length > 0;
function statusText() {
	const narrowed = isNarrowed();
	$("clear").hidden = !narrowed;
	const n = lastTotal.toLocaleString();
	const from = narrowed ? [[`filtered from ${fileTotal.toLocaleString()} rows`, ""]] : [];
	if (view.group_by.length) {
		return [[`${n} ${lastTotal === 1 ? "group" : "groups"}`, "count"], ...from, [`Grouped by ${view.group_by.join(", ")}`, "lens-note"]];
	}
	return [[`${n} ${lastTotal === 1 ? "row" : "rows"}`, "count"], ...from, [`${view.columns.length} of ${allColumns.length} columns shown`, ""]];
}

// ---------- column panel ----------
function renderPanel() {
	const shown = new Set(view.columns);
	// Visible columns first in table order, then hidden ones in file order
	const order = [...view.columns, ...allColumns.map((c) => c.name).filter((n) => !shown.has(n))];
	$("col-list").replaceChildren(...order.map((name) => {
		const li = document.createElement("li");
		li.draggable = true;
		li.dataset.name = name;
		const label = document.createElement("label");
		const box = document.createElement("input");
		box.type = "checkbox";
		box.checked = shown.has(name);
		box.addEventListener("change", () => { panelToView(); buildTable(); });
		label.append(box, " " + name);
		li.append(label);
		li.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/x-col", name); });
		li.addEventListener("dragover", (e) => { e.preventDefault(); li.classList.add("over"); });
		li.addEventListener("dragleave", () => li.classList.remove("over"));
		li.addEventListener("drop", (e) => {
			e.preventDefault();
			e.stopPropagation();
			li.classList.remove("over");
			const moved = [...$("col-list").children].find((x) => x.dataset.name === e.dataTransfer.getData("text/x-col"));
			if (moved && moved !== li) { li.before(moved); panelToView(); buildTable(); }
		});
		return li;
	}));
	$("col-count").textContent = `${view.columns.length} of ${allColumns.length}`;
	filterPanel();
}

function panelToView() {
	view.columns = [...$("col-list").children].filter((li) => li.querySelector("input").checked).map((li) => li.dataset.name);
}
function reorderPanel() { renderPanel(); }
function filterPanel() {
	const q = $("col-search").value.toLowerCase();
	for (const li of $("col-list").children) li.hidden = !li.dataset.name.toLowerCase().includes(q);
}
$("col-search").addEventListener("input", filterPanel);
$("col-all").addEventListener("click", () => { view.columns = [...$("col-list").children].map((li) => li.dataset.name); renderPanel(); buildTable(); });
$("col-none").addEventListener("click", () => { view.columns = []; renderPanel(); buildTable(); });

// ---------- clear ----------
$("clear").addEventListener("click", () => {
	clearTimeout(searchTimer);
	view.filters = [];
	view.search = $("search").value = "";
	removeWhere(view.where);  // rebuilds the table with empty header filters
});

// ---------- search ----------
let searchTimer;
$("search").addEventListener("input", () => {
	clearTimeout(searchTimer);
	searchTimer = setTimeout(() => { view.search = $("search").value; if (table) table.setData(); }, 300);
});

// ---------- group by ----------
function chip(text, onRemove) {
	const s = document.createElement("span");
	s.className = "chip";
	const x = document.createElement("button");
	x.textContent = "×";
	x.setAttribute("aria-label", `Remove ${text}`);
	x.addEventListener("click", onRemove);
	s.append(text, x);
	return s;
}

function renderGroupControls() {
	const names = allColumns.map((c) => c.name);
	$("group-chips").replaceChildren(...view.group_by.map((g) => chip(g, () => {
		view.group_by = view.group_by.filter((x) => x !== g);
		if (!view.group_by.length) view.aggregates = [];
		renderGroupControls();
		buildTable();
	})));
	$("group-add").replaceChildren(new Option("Add column", ""), ...names.filter((n) => !view.group_by.includes(n)).map((n) => new Option(n, n)));
	$("agg-row").hidden = !view.group_by.length;
	$("where-row").hidden = !view.where.length;
	$("where-chips").replaceChildren(...view.where.map((w) => chip(whereText(w), () => removeWhere([w]))));
	$("agg-chips").replaceChildren(...view.aggregates.map((a) => chip(`${FNS[a.fn]}(${a.col})`, () => {
		view.aggregates = view.aggregates.filter((x) => x !== a);
		renderGroupControls();
		buildTable();
	})));
	$("agg-col").replaceChildren(new Option("Column…", ""), ...names.map((n) => new Option(n, n)));
	renderFns();
}

function renderFns() {
	const col = $("agg-col").value;
	// sum and average only make sense on numbers
	const fns = Object.keys(FNS).filter((f) => !["sum", "avg"].includes(f) || isNumeric(col));
	$("agg-fn").replaceChildren(...fns.map((f) => new Option(FNS[f], f)));
}
$("agg-col").addEventListener("change", renderFns);
$("agg-add").addEventListener("click", () => {
	const col = $("agg-col").value, fn = $("agg-fn").value;
	if (!col || view.aggregates.some((a) => a.col === col && a.fn === fn)) return;
	view.aggregates.push({ col, fn });
	renderGroupControls();
	buildTable();
});

function addGroup(name) {
	if (!name || view.group_by.includes(name)) return;
	view.group_by.push(name);
	renderGroupControls();
	buildTable();
}
$("group-add").addEventListener("change", (e) => addGroup(e.target.value));

function openGroup(row) {
	syncPending();
	// Exact filters, not "=value" text: values with spaces or a leading "=" or ">" must match only themselves
	// A group column this page is already limited to would only repeat that limit
	const where = view.group_by.filter((g) => !view.where.some((w) => w.col === g))
		.map((g) => (row[g] === null || row[g] === "" ? { col: g, op: "empty" } : { col: g, op: "eq", value: row[g] }));
	// A group column that was hidden is shown, so the rows' reason for being here is visible
	const columns = [...view.columns, ...view.group_by.filter((g) => !view.columns.includes(g))];
	const start = { columns, filters: view.filters, search: view.search, where: [...view.where, ...where], version };
	// One named tab for every group: a later click, from here or from that tab itself, reuses it
	window.open(`/#${encodeURIComponent(JSON.stringify(start))}`, "json2csv-group")?.focus();
}

const whereText = (w) => `${w.col}: ${w.op === "empty" ? "(empty)" : w.value}`;
let pageName = "";
function pageLabel() {
	if (!groupPage) return;
	const label = view.where.map(whereText).join(", ") || "all rows";
	$("file-name").textContent = `${pageName} \u2014 ${label}`;
	$("file-name").title = label;  // the toolbar cuts long labels short
	document.title = `${label} \u2014 JSON2CSV`;
	// Keep the URL in step, so reloading shows the same limits rather than the ones the page opened with
	const start = { columns: view.columns, filters: view.filters, search: view.search, where: view.where, version };
	history.replaceState(null, "", `#${encodeURIComponent(JSON.stringify(start))}`);
}

function removeWhere(drop) {
	view.where = view.where.filter((w) => !drop.includes(w));
	renderGroupControls();
	pageLabel();
	buildTable();
}

async function openGroupPage() {
	document.body.classList.add("group-page");
	try {
		const start = JSON.parse(decodeURIComponent(location.hash.slice(1)));
		const r = await (await api("/api/info", {})).json();
		if (r.version !== start.version) throw new Error("A different file is open now. Open the group again from the main page.");
		pageName = r.name;
		delete start.version;
		loaded(r, start);
		pageLabel();
	} catch (e) {
		clearData("");
		toast(e.message);
	}
}

// Header filters and search reach the view after a 300 ms debounce; catch up before export or stats
function syncPending() {
	view.search = $("search").value;
	if (table && !view.group_by.length) view.filters = table.getHeaderFilters().map((f) => ({ col: f.field, expr: String(f.value ?? "") }));
}

// Database type names in words people use
function typeName(t) {
	if (t === "VARCHAR") return "text";
	if (t === "BOOLEAN") return "true or false";
	if (t === "DOUBLE") return "number";
	return NUMERIC.includes(t.split("(")[0]) ? "whole number" : t.toLowerCase();
}

// ---------- stats ----------
async function showStats(col) {
	syncPending();
	try {
		const s = await (await api("/api/stats", { col, view: stamped(view) })).json();
		$("stats-title").textContent = `${col} (${typeName(s.type)})`;
		const rows = [["Distinct values", s.distinct], ["Empty", s.empty], ["Smallest", s.min], ["Largest", s.max], ["Most common", "", "section"],
			...s.top.map(([v, n]) => [v === null ? "(empty)" : String(v), n])];
		$("stats-body").replaceChildren(...rows.map(([k, v, cls]) => {
			const tr = document.createElement("tr");
			if (cls) tr.className = cls;
			for (const x of [k, v === null ? "" : typeof v === "number" ? v.toLocaleString() : v]) {
				const td = document.createElement("td");
				td.textContent = x;
				tr.append(td);
			}
			return tr;
		}));
		$("stats").showModal();
	} catch (e) {
		toast(e.message);
	}
}

// ---------- export ----------
async function exportView(format) {
	syncPending();
	const res = await api("/api/export", { view: stamped(view), format });
	const cd = res.headers.get("Content-Disposition") || "";
	const m = cd.match(/filename\*=UTF-8''([^;]+)/);
	return { blob: await res.blob(), name: m ? decodeURIComponent(m[1]) : `data.${format}` };
}

for (const fmt of ["csv", "xlsx"]) {
	$(`export-${fmt}`).addEventListener("click", async () => {
		try {
			const { blob, name } = await exportView(fmt);
			const a = document.createElement("a");
			a.href = URL.createObjectURL(blob);
			a.download = name;
			a.click();
			setTimeout(() => URL.revokeObjectURL(a.href), 10000);
		} catch (e) {
			toast(e.message);
		}
	});
}

$("copy").addEventListener("click", async () => {
	if (lastTotal > 100000 && !confirm(`Copy ${lastTotal.toLocaleString()} rows to the clipboard?`)) return;
	try {
		const { blob } = await exportView("csv");
		await navigator.clipboard.writeText(await blob.text());
		toast(`Copied ${lastTotal.toLocaleString()} ${view.group_by.length ? "groups" : "rows"}`, true);
	} catch (e) {
		toast(e.message);
	}
});

// ---------- file picking and drag-and-drop ----------
for (const input of [$("file"), document.querySelector("[data-open]")]) {
	input.addEventListener("change", (e) => { openFile(e.target.files[0]); e.target.value = ""; });
}
$("key").addEventListener("change", (e) => chooseKey(e.target.value));
document.addEventListener("dragover", (e) => {
	if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); document.body.classList.add("dragging"); }
});
document.addEventListener("dragleave", (e) => { if (!e.relatedTarget) document.body.classList.remove("dragging"); });
document.addEventListener("drop", (e) => {
	document.body.classList.remove("dragging");
	if (e.dataTransfer.files.length) { e.preventDefault(); openFile(e.dataTransfer.files[0]); }
});
if (groupPage) {
	openGroupPage();
	// Reusing the tab only changes the hash, which doesn't reload the page by itself
	window.addEventListener("hashchange", () => location.reload());
}
