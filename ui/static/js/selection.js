/* ══════════════════════════════════════════════════════════════════════════
   Row selection, shared by every list in the dashboard (27 Oct 2026).

   The owner's ask: the common things every dashboard has. One behaviour
   everywhere instead of each view's own variant:
     click a box        select / unselect that row
     Shift+click        select (or unselect) every row between it and the last click
     header box         every loaded row; shows "partly" when only some are
     Esc                clear the selection
   Plus a CSV download of whatever rows a view hands over.
   ══════════════════════════════════════════════════════════════════════════ */

/**
 * Wire the checkboxes under `root`. `ids` is the rows' order on screen,
 * `selected` the view's Set, `onChange` repaints. Row boxes carry
 * class="row-select" and data-id; the header box class="select-all".
 */
export function wireSelection(root, { ids, selected, onChange,
                                      rowSel = ".row-select", allSel = ".select-all" }) {
  root.querySelectorAll(rowSel).forEach((cb) => {
    cb.checked = selected.has(cb.dataset.id);
    cb.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = cb.dataset.id;
      const from = ids.indexOf(root.__selAnchor), to = ids.indexOf(id);
      if (e.shiftKey && from >= 0 && to >= 0) {
        const [lo, hi] = from < to ? [from, to] : [to, from];
        ids.slice(lo, hi + 1).forEach((x) => (cb.checked ? selected.add(x) : selected.delete(x)));
      } else if (cb.checked) {
        selected.add(id);
      } else {
        selected.delete(id);
      }
      root.__selAnchor = id;
      onChange();
    });
  });
  const all = root.querySelector(allSel);
  if (all) {
    const n = ids.filter((i) => selected.has(i)).length;
    all.checked = ids.length > 0 && n === ids.length;
    all.indeterminate = n > 0 && n < ids.length;
    all.addEventListener("click", (e) => {
      e.stopPropagation();
      ids.forEach((i) => (all.checked ? selected.add(i) : selected.delete(i)));
      onChange();
    });
  }
}

/** Esc clears a selection (not while typing). Returns the unsubscribe. */
export function clearOnEscape(selected, onChange) {
  const h = (e) => {
    if (e.key !== "Escape" || !selected.size) return;
    // Not while typing — but a just-clicked checkbox has focus too, and Esc
    // must still clear then.
    const a = document.activeElement;
    const typing = a && (a.tagName === "TEXTAREA" || a.tagName === "SELECT" ||
      (a.tagName === "INPUT" && !["checkbox", "radio", "button"].includes(a.type)));
    if (typing) return;
    selected.clear();
    onChange();
  };
  document.addEventListener("keydown", h);
  return () => document.removeEventListener("keydown", h);
}

/**
 * Download rows as a CSV Excel opens correctly: UTF-8 with BOM (umlauts),
 * semicolons (German Excel's list separator), every cell quoted.
 * columns: [{ label, get: (row) => value }]
 */
export function downloadCsv(filename, columns, rows) {
  const cell = (v) => {
    if (v === null || v === undefined) return '""';
    const s = Array.isArray(v) ? v.join(", ") : String(v);
    return `"${s.replace(/"/g, '""')}"`;
  };
  const lines = [columns.map((c) => cell(c.label)).join(";"),
                 ...rows.map((r) => columns.map((c) => cell(c.get(r))).join(";"))];
  const blob = new Blob(["﻿" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

/** "Personio, Forto, RobCo and 5 more" — for confirm dialogs. */
export function nameList(names, max = 6) {
  const shown = names.slice(0, max).join(", ");
  return names.length > max ? `${shown} and ${names.length - max} more` : shown;
}
