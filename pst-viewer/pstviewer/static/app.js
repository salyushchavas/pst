/* Outlook File Viewer: browser side. Plain JavaScript, no external code.
   Everything that came from a mailbox is inserted as text (textContent), never as HTML.
   Email bodies are shown in a sandboxed frame served with a strict Content-Security-Policy. */
"use strict";
(() => {
  // ================================================================ small helpers
  const $ = (sel, root = document) => root.querySelector(sel);
  const BOOL_PROPS = new Set(["hidden", "disabled", "checked", "multiple", "open", "selected", "required"]);

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "class") el.className = v;
        else if (k === "text") el.textContent = v;
        else if (k === "dataset") Object.assign(el.dataset, v);
        else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
        else if (BOOL_PROPS.has(k)) el[k] = !!v;
        else if (k === "value") el.value = v;
        else el.setAttribute(k, v === true ? "" : String(v));
      }
    }
    append(el, kids);
    return el;
  }
  function append(el, kids) {
    for (const kid of kids) {
      if (kid === null || kid === undefined || kid === false) continue;
      if (Array.isArray(kid)) append(el, kid);
      else el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
  }

  const SVGNS = "http://www.w3.org/2000/svg";
  const ICONS = {
    search: "M11 4a7 7 0 1 1 0 14a7 7 0 0 1 0-14zM21 21l-5-5",
    clip: "M21.4 11.1l-9.2 9.2a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5",
    flag: "M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7",
    lock: "M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4",
    mail: "M3 6h18v12H3zM3 7l9 6 9-6",
    calendar: "M3 5h18v16H3zM16 3v4M8 3v4M3 10h18",
    person: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M12 3a4 4 0 1 1 0 8a4 4 0 0 1 0-8z",
    task: "M9 11l3 3L22 4M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11",
    note: "M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9zM14 3v6h6M8 13h8M8 17h6",
    folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
    inbox: "M22 12h-6l-2 3h-4l-2-3H2M5.5 5.1L2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z",
    send: "M22 2L11 13M22 2l-7 20-4-9-9-4z",
    trash: "M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6",
    x: "M6 6l12 12M18 6L6 18",
    download: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3",
    upload: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12",
    print: "M6 9V2h12v7M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2M6 14h12v8H6z",
    chart: "M18 20V10M12 20V4M6 20v-6",
    chev: "M9 18l6-6-6-6",
    file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6",
    image: "M3 3h18v18H3zM8.5 10a1.5 1.5 0 1 0 0-3a1.5 1.5 0 0 0 0 3zM21 15l-5-5L5 21",
    back: "M19 12H5M12 19l-7-7 7-7",
    open: "M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
    filter: "M22 3H2l8 9.5V19l4 2v-8.5z",
    layers: "M12 2L2 7l10 5 10-5zM2 17l10 5 10-5M2 12l10 5 10-5",
    open: "M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6M15 3h6v6M10 14L21 3",
    thread: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z",
    all: "M4 6h16M4 12h16M4 18h16",
    mailOpen: "M3 10l9-6 9 6v10H3zM3 10l9 6 9-6",
    help: "M12 22a10 10 0 1 1 0-20a10 10 0 0 1 0 20zM9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3M12 17h.01",
    shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
    eyeOff: "M17.9 17.9A10 10 0 0 1 12 20c-7 0-11-8-11-8a18 18 0 0 1 5.1-5.9M9.9 4.2A9 9 0 0 1 12 4c7 0 11 8 11 8a18 18 0 0 1-2.2 3.2M1 1l22 22M14.1 14.1a3 3 0 1 1-4.2-4.2",
    laptop: "M4 5h16v11H4zM2 19h20",
    info: "M12 22a10 10 0 1 1 0-20a10 10 0 0 1 0 20zM12 16v-4M12 8h.01",
    table: "M3 4h18v16H3zM3 10h18M3 15h18M9 10v10",
    split: "M3 4h18v16H3zM9 4v16",
    arrowUp: "M12 19V5M5 12l7-7 7 7",
  };
  function icon(name, cls) {
    const svg = document.createElementNS(SVGNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    const p = document.createElementNS(SVGNS, "path");
    p.setAttribute("d", ICONS[name] || ICONS.file);
    svg.append(p);
    return svg;
  }

  const nf = new Intl.NumberFormat();
  const num = (n) => nf.format(n || 0);
  function plural(n, one, many) { return `${num(n)} ${n === 1 ? one : (many || one + "s")}`; }
  function size(bytes) {
    if (bytes === null || bytes === undefined) return "";
    const u = ["bytes", "KB", "MB", "GB", "TB"];
    let i = 0, v = bytes;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return i === 0 ? `${v} bytes` : `${v < 10 ? v.toFixed(1) : Math.round(v)} ${u[i]}`;
  }
  const dShort = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric" });
  // Times are shown in the viewer's own time zone, so no zone is written after them ("GMT+5:30" only adds noise).
  const dLong = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  const dTime = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
  const dTable = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  function fmtDateTime(iso) { const d = parseDate(iso); return d ? dTable.format(d) : ""; }
  const dMonth = new Intl.DateTimeFormat(undefined, { month: "short", year: "numeric", timeZone: "UTC" });
  function parseDate(iso) { if (!iso) return null; const d = new Date(iso); return isNaN(d) ? null : d; }
  function fmtDate(iso) { const d = parseDate(iso); return d ? dShort.format(d) : ""; }
  function fmtDateLong(iso) { const d = parseDate(iso); return d ? dLong.format(d) : ""; }
  function fmtMonth(ym) { const d = parseDate(ym + "-01T00:00:00Z"); return d ? dMonth.format(d) : ym; }
  // Date-only values (all-day events, task dates, birthdays) are stored as midnight UTC of the intended day.
  // Showing them in UTC keeps them on that day wherever the reader is; turning them into local time would move them.
  const dDay = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  const dDayLong = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  function fmtDay(iso) { const d = parseDate(iso); return d ? dDay.format(d) : ""; }
  // What plainDates never rewrites: a web or mailto address, a Windows share path, an email address, and a file
  // name holding a date ("Timesheet-2023-10-02.xlsx", "Invoice 2023-10-02.pdf"): a date in them is part of the name.
  const PLAIN_DATE = /(?:https?:\/\/|mailto:|www\.|\\\\)[^\s<>"]+|[\w.%+-]+@[\w-]+(?:\.[\w-]+)+|[^\s<>"'()[\]]*\d{4}-\d{2}-\d{2}[^\s<>"'()[\]]*?\.[A-Za-z][A-Za-z0-9]{0,5}(?![A-Za-z0-9])|(\d{4}-\d{2}-\d{2})/gi;
  /** Server text with ISO dates ("dates 2025-01-01 to 2025-12-31") in the app's usual date format. Only a date
   *  standing alone is rewritten: one touching a letter, digit, "/", "=", "&", "?", "#", "@", "\", "_" or a "-"
   *  (a piece of an address, a file name or a code) stays as written; "(2023-10-02)", "2023-10-02," and a sentence
   *  ending "2023-10-02." are days. */
  function plainDates(text) {
    return String(text || "").replace(PLAIN_DATE, (raw, iso, at, all) => {
      if (!iso) return raw;
      const before = all.charAt(at - 1), after = all.slice(at + raw.length, at + raw.length + 2);
      if (/[\w\/=&?#@~+\\.-]/.test(before) || /^[\w\/=&?#@~+\\-]/.test(after) || /^\.[A-Za-z0-9]/.test(after)) return raw;
      return fmtDay(`${iso}T00:00:00Z`) || iso;
    });
  }
  function fmtDayLong(iso) { const d = parseDate(iso); return d ? dDayLong.format(d) : ""; }
  /** All-day span: "Mon, 1 Jan 2012" or "Mon, 1 Jan 2012 – Wed, 3 Jan 2012" (Outlook stores the end as the next midnight). */
  function fmtDaySpan(startIso, endIso, long) {
    const f = long ? fmtDayLong : fmtDay;
    const a = parseDate(startIso), b = parseDate(endIso);
    if (!a) return "";
    if (!b || b - a <= 86400000) return f(startIso);
    return `${f(startIso)} – ${f(new Date(b.getTime() - 86400000).toISOString())}`;
  }

  /** 1,234,567 tokens as "1.2M", 45,600 as "46K". */
  function fmtTokens(n) {
    n = Number(n || 0);
    return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : `${Math.max(1, Math.round(n / 1000))}K`;
  }

  function fmtDuration(sec) {
    if (!isFinite(sec) || sec < 0) return "";
    if (sec < 60) return "less than a minute";
    if (sec < 3600) return plural(Math.round(sec / 60), "minute");
    const hrs = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60);
    return `${plural(hrs, "hour")}${m ? " " + plural(m, "minute") : ""}`;
  }
  function clockTime(ts) { return dTime.format(new Date(ts * 1000)); }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  function b64utf8(s) {
    const bytes = new TextEncoder().encode(s);
    let bin = "";
    for (const b of bytes) bin += String.fromCharCode(b);
    return btoa(bin);
  }
  function debounce(fn, ms) {
    let t;
    return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  }
  /** Re-draw part of the page without losing the keyboard position: the element with the same data-key gets focus back. */
  function keepFocus(root, render, fallback) {
    const a = document.activeElement;
    const had = !!a && a !== document.body && root.contains(a);
    const key = had ? a.dataset.key : null;
    render();
    if (!had || (document.activeElement && document.activeElement !== document.body && root.contains(document.activeElement))) return;
    let n = key ? root.querySelector(`[data-key="${CSS.escape(key)}"]`) : null;
    if (!n && fallback) n = fallback();
    if (n) n.focus({ preventScroll: true });
  }
  const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  /** Short one-way hash (cyrb53), so the browser's storage never holds a file name. */
  function hash53(str) {
    let h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (let i = 0; i < str.length; i++) {
      const ch = str.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 2654435761);
      h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
  }
  /** Turn server snippet markers (\x02 … \x03) into <mark> elements, as text. */
  function snippetNodes(s) {
    const out = [];
    const parts = String(s).split(/(\x02[^\x03]*\x03)/);
    for (const p of parts) {
      if (!p) continue;
      if (p.charCodeAt(0) === 2) out.push(h("mark", null, p.slice(1, -1)));
      else out.push(p.replace(/[\x02\x03]/g, ""));
    }
    return out;
  }

  // ================================================================ server calls
  class ApiError extends Error {
    constructor(message, status, code) { super(message); this.status = status; this.code = code || ""; }
  }
  async function api(path, { method = "GET", body, retried } = {}) {
    if (App.stopped) throw new ApiError(App.stopped, 401, "start_again");
    const opts = { method, headers: {}, credentials: "same-origin", cache: "no-store" };
    if (method !== "GET" && method !== "HEAD") opts.headers["X-PSTV"] = "1";
    if (App.page) opts.headers["X-PSTV-Page"] = App.page;
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let r;
    try { r = await fetch(path, opts); } catch (e) {
      throw new ApiError("Cannot reach the server. Please check your network connection.", 0);
    }
    let data = null;
    if ((r.headers.get("content-type") || "").includes("application/json")) data = await r.json().catch(() => null);
    if (!r.ok) {
      const msg = (data && data.error) || `Something went wrong (error ${r.status}).`;
      const code = (data && data.code) || "";
      // The desktop app was restarted or this tab was not opened by it: only a fresh start helps.
      if (r.status === 401 && code === "start_again") { startAgain(msg); throw new ApiError(msg, 401, code); }
      if (msg === "access_code_required" || code === "access_code_required") { App.cfg.access_ok = false; route(); }
      // An old browser cookie was just replaced by the server: the same request works the second time.
      else if (r.status === 401 && !code && !retried) return api(path, { method, body, retried: true });
      throw new ApiError(msg, r.status, code);
    }
    return data;
  }

  /** Shown when the desktop app no longer recognises this tab (it was restarted, or the tab was opened by hand). */
  function startAgain(message) {
    if (App.stopped) return;
    App.stopped = message || "Start PST Viewer again from its icon.";
    if (App.cleanup) { try { App.cleanup(); } catch (e) { /* ignore */ } App.cleanup = null; }
    if (dlg.open) dlg.close();
    document.body.classList.remove("in-viewer");
    setView(h("div", { class: "gate" },
      h("h1", null, "Start PST Viewer again"),
      h("p", null, App.stopped),
      h("p", { class: "muted" }, "Close this tab, then open PST Viewer the way you did before: double-click “Start PST Viewer”. Your Outlook file has not been changed.")));
  }

  function toast(message, kind) {
    const t = h("div", { class: "toast" + (kind === "error" ? " error" : ""), role: kind === "error" ? "alert" : "status" }, message);
    $("#toasts").append(t);
    setTimeout(() => t.remove(), kind === "error" ? 7000 : 3500);
  }

  // ================================================================ dialogs
  const dlg = $("#dlg");
  function openDialog({ title, body, foot, wide, onClose }) {
    dlg.className = wide ? "wide" : "";
    const closeBtn = h("button", { class: "btn ghost", type: "button", "aria-label": "Close", onclick: () => dlg.close() }, "✕");
    dlg.replaceChildren(...[
      h("div", { class: "dlg-head" }, h("h2", { id: "dlg-title" }, title), closeBtn),
      h("div", { class: "dlg-body" }, body),
      foot ? h("div", { class: "dlg-foot" }, foot) : null,
    ].filter(Boolean));
    dlg.setAttribute("aria-labelledby", "dlg-title");
    dlg.onclose = () => { if (onClose) onClose(); dlg.onclose = null; };
    if (!dlg.open) dlg.showModal();
    return dlg;
  }
  dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });

  // Outlook's own container folders; people never see these in Outlook, so they are left out of paths and the tree.
  const WRAPPER = /^(root - mailbox|ipm_subtree|top of (personal folders|information store|outlook data file))$/i;
  const readablePath = (path) => {
    const parts = String(path || "").split("/");
    while (parts.length > 1 && WRAPPER.test(parts[0].trim())) parts.shift();
    return parts.join(" / ");
  };

  const Device = {
    kind() {
      const ua = navigator.userAgent;
      if (/Android|iPhone|iPad|iPod/i.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "phone";
      if (/Windows/i.test(ua)) return "windows";
      if (/Mac OS X|Macintosh/i.test(ua)) return "mac";
      if (/Linux|X11|CrOS/i.test(ua)) return "linux";
      return "";
    },
  };

  // What "remove" means depends on where the viewer runs: on the office server it erases the uploaded
  // copy; on the person's own computer it only clears what the viewer read. The original is never changed.
  const Removal = {
    local: () => App.cfg.mode === "local",
    button: () => (Removal.local() ? "Close file" : "Remove file"),
    short: () => (Removal.local() ? "Close" : "Remove"),
    icon: () => (Removal.local() ? "x" : "trash"),
    hint: () => (Removal.local()
      ? "Close this file and clear what the viewer read. Your file is not changed."
      : "Erase your uploaded copy from this server now. Your own file is not changed."),
    confirm: (filename) => confirmDialog(Removal.local()
      ? { title: "Close this file?", okLabel: "Close file",
        text: `The viewer will clear what it read from “${filename}”. The file itself stays where it is and is not changed.` }
      : { title: "Remove this file from the server?", okLabel: "Remove file", danger: true,
        text: `Your uploaded copy of “${filename}” and everything read from it will be erased from this server now. Your own copy of the file and your Outlook are not touched. To look at it again, upload it again.` }),
    done: () => (Removal.local() ? "File closed." : "Removed from the server."),
  };

  function confirmDialog({ title, text, okLabel, danger }) {
    return new Promise((resolve) => {
      let ok = false;
      const okBtn = h("button", { class: danger ? "btn danger-solid" : "btn primary", type: "button", onclick: () => { ok = true; dlg.close(); } }, okLabel || "OK");
      const cancelBtn = h("button", { class: "btn", type: "button", onclick: () => dlg.close() }, "Cancel");
      openDialog({
        title, body: h("p", null, text),
        foot: [cancelBtn, okBtn],
        onClose: () => resolve(ok),
      });
      // Pressing Enter in a dialog that erases something must not erase it by accident.
      (danger ? cancelBtn : okBtn).focus();
    });
  }

  // ================================================================ app state & routing
  const App = { cfg: null, cleanup: null, page: "" };
  // The desktop app stops a few minutes after its last page was closed: that is all the time there is then.
  const keepMinutes = () => (App.cfg.exit_minutes > 0 ? Math.min(App.cfg.exit_minutes, App.cfg.idle_minutes) : App.cfg.idle_minutes);

  function parseHash() {
    const raw = location.hash.slice(1) || "/";
    const i = raw.indexOf("?");
    return { path: i < 0 ? raw : raw.slice(0, i), params: new URLSearchParams(i < 0 ? "" : raw.slice(i + 1)) };
  }

  async function route() {
    // Back or Forward between the list and an opened email (phones) stays in the open mailbox.
    if (Viewer.followHash()) return;
    if (App.cleanup) { try { App.cleanup(); } catch (e) { /* ignore */ } App.cleanup = null; }
    if (dlg.open) dlg.close();
    if (!App.cfg.access_ok) return renderGate();
    const { path, params } = parseHash();
    const m = path.match(/^\/f\/([A-Za-z0-9_-]{20,64})$/);
    // an answer's whole table, opened from the chat in its own tab
    const t = path.match(/^\/f\/([A-Za-z0-9_-]{20,64})\/ask\/([A-Za-z0-9_-]{8,64})$/);
    document.body.classList.toggle("in-viewer", !!(m || t));
    if (t && (params.has("table") || params.has("words"))) return TablePage.open(t[1], t[2], params);
    if (t) return AskPage.open(t[1], t[2]);
    if (m) return Viewer.open(m[1], params);
    return Home.render();
  }

  function setView(...nodes) {
    const v = $("#view");
    v.replaceChildren(...nodes);
    return v;
  }

  // ================================================================ access code
  function renderGate() {
    const input = h("input", { type: "password", autocomplete: "current-password", "aria-label": "Access code", required: true });
    const msg = h("p", { class: "muted small", role: "alert" });
    const form = h("form", {
      onsubmit: async (e) => {
        e.preventDefault();
        try {
          await api("/api/access", { method: "POST", body: { code: input.value } });
          App.cfg = await api("/api/config");
          route();
        } catch (err) { msg.textContent = err.message; input.select(); }
      },
    }, input, h("button", { class: "btn primary", type: "submit" }, "Continue"));
    setView(h("div", { class: "gate" },
      h("h1", null, "Enter the access code"),
      h("p", { class: "muted" }, "Your IT team set an access code for this page. Ask them if you do not have it."),
      form, msg));
    input.focus();
  }

  // ================================================================ uploads (tus protocol, resumable)
  // An interrupted upload can continue later. The browser keeps a one-way hash of the file's name, size and date
  // (never the name itself) with the upload's id, and forgets both once the server would have deleted the upload.
  const Resume = {
    key: (f) => "pstv-up:" + hash53(`${f.name}\u0000${f.size}\u0000${f.lastModified}`),
    get(f) {
      try { const v = JSON.parse(localStorage.getItem(this.key(f)) || "null"); return v && v.sid ? v.sid : null; } catch (e) { return null; }
    },
    set(f, sid) { try { localStorage.setItem(this.key(f), JSON.stringify({ sid, t: Date.now() })); } catch (e) { /* storage full or blocked */ } },
    drop(f) { try { localStorage.removeItem(this.key(f)); } catch (e) { /* ignore */ } },
    sweep(maxHours) {
      try {
        const limit = Date.now() - (maxHours || 12) * 3600e3;
        for (let i = localStorage.length - 1; i >= 0; i--) {
          const k = localStorage.key(i);
          if (!k) continue;
          if (k.startsWith("pstv-upload:")) { localStorage.removeItem(k); continue; } // older versions kept the file name
          if (!k.startsWith("pstv-up:")) continue;
          let t = 0;
          try { t = JSON.parse(localStorage.getItem(k)).t || 0; } catch (e) { /* unreadable: drop it */ }
          if (t < limit) localStorage.removeItem(k);
        }
      } catch (e) { /* storage blocked */ }
    },
  };
  // Compression of upload pieces, in a background worker when the browser allows one.
  const Gzip = {
    worker: null, seq: 0, waiting: new Map(),
    usable: () => typeof CompressionStream === "function" && !!(App.cfg && App.cfg.upload_gzip),
    compress(blob) {
      if (this.worker === null) {
        try {
          this.worker = new Worker("/static/gzip-worker.js");
          this.worker.onmessage = (e) => {
            const w = this.waiting.get(e.data.id);
            if (!w) return;
            this.waiting.delete(e.data.id);
            if (e.data.error) w.reject(new Error(e.data.error)); else w.resolve(e.data.blob);
          };
          this.worker.onerror = () => {
            for (const w of this.waiting.values()) w.reject(new Error("compression stopped"));
            this.waiting.clear();
            this.worker = false;
          };
        } catch (e) { this.worker = false; }
      }
      if (!this.worker) return new Response(blob.stream().pipeThrough(new CompressionStream("gzip"))).blob();
      const id = ++this.seq;
      return new Promise((resolve, reject) => { this.waiting.set(id, { resolve, reject }); this.worker.postMessage({ id, blob }); });
    },
  };

  const Uploads = {
    list: [],          // {key, file, sid, state: waiting|uploading|error|done, sent, error, rate}
    running: false,
    seq: 0,
    add(files) {
      const problems = [];
      let last = null;
      for (const f of files) {
        if (!/\.(pst|ost)$/i.test(f.name)) {
          problems.push(`“${f.name}” is not an Outlook data file. Choose a file whose name ends in .pst or .ost.`);
          continue;
        }
        if (f.size === 0) { problems.push(`“${f.name}” is empty, so there is nothing to read.`); continue; }
        // the same file dropped twice while it is still waiting or being sent goes up once
        if (this.list.some((u) => (u.state === "waiting" || u.state === "uploading") && u.file.name === f.name
          && u.file.size === f.size && u.file.lastModified === f.lastModified)) continue;
        const max = Home.uploadLimit();
        if (max && f.size > max) {
          problems.push([`“${f.name}” is larger than the ${size(max)} limit set for this website. `, Home.appHint()]);
          continue;
        }
        last = { key: ++this.seq, file: f, sid: null, state: "waiting", sent: 0, error: "", rate: 0, announced: -1 };
        this.list.push(last);
      }
      Home.showProblems(problems);
      if (last) Home.scrollToKey = "u" + last.key;
      this.pump();
      Home.refresh();
    },
    active() { return this.list.some((u) => u.state === "uploading" || u.state === "waiting"); },
    async pump() {
      if (this.running) return;
      this.running = true;
      try {
        let u;
        while ((u = this.list.find((x) => x.state === "waiting"))) await this.run(u);
      } finally { this.running = false; }
    },
    async cancel(u) {
      u.cancelled = true;
      if (u.ctrl) u.ctrl.abort();
      this.list = this.list.filter((x) => x !== u);
      Resume.drop(u.file);
      if (u.sid) await fetch(`/api/uploads/${u.sid}`, { method: "DELETE", headers: { "X-PSTV": "1", "Tus-Resumable": "1.0.0" } }).catch(() => {});
      Home.refresh();
    },
    async head(sid) {
      const r = await fetch(`/api/uploads/${sid}`, { method: "HEAD", headers: { "Tus-Resumable": "1.0.0" }, cache: "no-store" }).catch(() => null);
      if (!r) return { status: 0 };
      return { status: r.status, offset: parseInt(r.headers.get("Upload-Offset") || "0", 10) };
    },
    // An upload can go in the order the server's reader needs, so the mailbox is read while it comes in: the server then
    // says which parts of the file are next. Without an order the file goes from its first byte to its last.
    async next(sid) {
      const r = await fetch(`/api/uploads/${sid}/next`, { cache: "no-store" }).catch(() => null);
      return r && r.ok ? r.json().catch(() => null) : null;
    },
    order(d) {
      return d && Array.isArray(d.next) ? { at: d.offset, piece: d.piece, parts: d.next } : null;
    },
    // Bytes from..to of the upload: a part of the file itself, or several parts one after another.
    cut(f, order, from, to) {
      if (!order) return f.slice(from, to);
      const out = [];
      let at = order.at;
      for (const [pos, n] of order.parts) {
        const a = Math.max(from, at), b = Math.min(to, at + n);
        if (b > a) out.push(f.slice(pos + a - at, pos + b - at));
        at += n;
      }
      return out.length === 1 ? out[0] : new Blob(out);
    },
    async run(u) {
      const f = u.file;
      const chunk = App.cfg.chunk_bytes || 16 * 1024 * 1024;
      u.state = "uploading";
      u.ctrl = new AbortController();
      Home.refresh();
      try {
        let sid = Resume.get(f);
        let offset = 0;
        let order = null;
        if (sid) {
          const hd = await this.head(sid);
          if (hd.status === 200) { offset = hd.offset; order = this.order(await this.next(sid)); }
          else { sid = null; Resume.drop(f); }
        }
        if (!sid) {
          const create = () => fetch("/api/uploads", {
            method: "POST",
            headers: { "X-PSTV": "1", "X-PSTV-Order": "1", "Tus-Resumable": "1.0.0", "Upload-Length": String(f.size), "Upload-Metadata": "filename " + b64utf8(f.name) },
          });
          let r = await create();
          if (r.status === 401) r = await create(); // the server just replaced an old browser cookie
          const d = await r.json().catch(() => ({}));
          if ((r.status === 413 && d.code === "too_big") || (r.status === 507 && d.code === "no_room")) {
            // Refused before anything was sent: say why next to the other file messages, with the way out.
            this.list = this.list.filter((x) => x !== u);
            u.state = "refused";
            Home.addProblem([`“${f.name}”: ${d.error} `, !App.cfg.local_files && Home.hasApp() ? Home.appButton("Get the app") : null]);
            return;
          }
          if (!r.ok) throw new Error(d.error || `The upload could not start (error ${r.status}).`);
          sid = d.id;
          order = this.order(d);
          Resume.set(f, sid);
        }
        u.sid = sid;
        u.sent = offset;
        let failures = 0;
        let t0 = performance.now(), b0 = offset;
        // Speed: when the network is the slow part (anything under about 40 MB/s), each piece is compressed first
        // (Outlook files shrink to about a third) and the next piece is compressed while this one is on its way.
        // On a fast office network the pieces go as they are. A file that does not shrink is sent as it is.
        let squeeze = Gzip.usable() ? null : false; // null: not decided yet
        let poor = 0;
        let ahead = null; // { start, end, promise } the next piece, already being compressed
        const prepare = (start) => {
          const end = pieceEnd(start);
          return { start, end, promise: Gzip.compress(this.cut(f, order, start, end)).catch(() => null) };
        };
        // An order names the parts of about two pieces; near its end a piece is as long as what is named.
        const pieceEnd = (start) => (order ? Math.min(start + order.piece, order.at + order.parts.reduce((n, p) => n + p[1], 0))
          : Math.min(start + chunk, f.size));
        while (offset < f.size) {
          if (u.cancelled) return;
          const from = offset;
          const piece = ahead && ahead.start === from ? ahead : null;
          const end = piece ? piece.end : pieceEnd(from);
          let body = this.cut(f, order, from, end), packed = false;
          if (squeeze) {
            const z = await (piece || prepare(from)).promise;
            ahead = null;
            if (u.cancelled) return;
            if (z && z.size < (end - from) * 0.9) { body = z; packed = true; poor = 0; }
            else if (++poor >= 3) squeeze = false;
            if (squeeze && pieceEnd(end) > end) ahead = prepare(end);
          }
          const headers = { "X-PSTV": "1", "Tus-Resumable": "1.0.0", "Upload-Offset": String(from), "Content-Type": "application/offset+octet-stream" };
          if (packed) headers["Content-Encoding"] = "gzip";
          if (order) headers["X-PSTV-Order"] = "1";
          const sentAt = performance.now();
          let r = null;
          try {
            r = await fetch(`/api/uploads/${sid}`, { method: "PATCH", signal: u.ctrl.signal, headers, body });
          } catch (e) { if (u.cancelled) return; }
          if (r && (r.status === 204 || (order && r.status === 200))) {
            if (order) order = this.order(await r.json().catch(() => null)) || this.order(await this.next(sid)) || order;
            offset = parseInt(r.headers.get("Upload-Offset") || String(end), 10);
            failures = 0;
            u.sent = offset;
            const dt = (performance.now() - t0) / 1000;
            if (dt > 2) { u.rate = (offset - b0) / dt; }
            if (squeeze === null) {
              const secs = Math.max(0.001, (performance.now() - sentAt) / 1000);
              squeeze = (end - from) / secs < 40e6;
            }
            Home.updateUpload(u);
            continue;
          }
          const d = r ? await r.json().catch(() => ({})) : {};
          if (r && packed && ["bad_gzip", "gzip_truncated", "piece_too_large", "unsupported_encoding"].includes(d.code)) {
            // The server could not take a compressed piece: carry on without compression from where it got to.
            squeeze = false;
            ahead = null;
            const at = parseInt(r.headers.get("Upload-Offset") || "", 10);
            if (order) order = this.order(await this.next(sid)) || order;
            if (!isNaN(at)) { offset = at; u.sent = at; continue; }
            const hd = await this.head(sid);
            if (hd.status === 200) { offset = hd.offset; continue; }
          }
          if (r && r.status === 507) {
            // Out of space on the server: what arrived is kept, so the same file can continue later.
            throw new Error(`${d.error || "The server has no room for this file right now."} Choose the same file again later to continue where it stopped.`);
          }
          if (r && r.status >= 400 && r.status < 500 && r.status !== 409 && r.status !== 408 && r.status !== 429) {
            Resume.drop(f);
            throw new Error(d.error || `The upload was refused (error ${r.status}).`);
          }
          failures += 1;
          if (failures > 25) throw new Error("The connection to the server was lost. Choose the same file again to continue where it stopped.");
          u.error = "Connection problem. Retrying…";
          Home.updateUpload(u);
          await sleep(Math.min(30000, 1000 * 2 ** Math.min(failures, 5)));
          const hd = await this.head(sid);
          ahead = null;
          if (hd.status === 200 && order) order = this.order(await this.next(sid)) || order;
          if (hd.status === 200) { offset = hd.offset; t0 = performance.now(); b0 = offset; u.error = ""; }
          else if (hd.status === 404) { Resume.drop(f); throw new Error("This upload is no longer on the server. Please start again."); }
        }
        Resume.drop(f);
        u.state = "done";
      } catch (e) {
        u.state = "error";
        u.error = e.message || "The upload failed.";
      } finally {
        if (u.state === "done") this.list = this.list.filter((x) => x !== u);
        Home.refresh();
      }
    },
  };
  window.addEventListener("beforeunload", (e) => {
    if (Uploads.active()) { e.preventDefault(); e.returnValue = ""; }
  });

  // Can its emails be looked at? As soon as some are read, which can be while the file is still being uploaded.
  const readable = (s) => s.state === "ready" || ((s.state === "processing" || s.state === "uploading") && !!s.progress && s.progress.done > 0);

  // ================================================================ home page
  const Home = {
    timer: null,
    listEl: null,
    cards: new Map(),
    render() {
      const input = h("input", { type: "file", accept: ".pst,.ost", multiple: true, hidden: true,
        onchange: (e) => { Uploads.add([...e.target.files]); e.target.value = ""; } });
      // On this computer: the system's own file window, so the file is read in place (no copy).
      const activate = () => (App.cfg.local_files ? this.pick() : input.click());
      const drop = h("div", {
        class: "drop", tabindex: "0", role: "button", "aria-label": "Choose an Outlook data file to open",
        onclick: (e) => { if (e.target !== input) activate(); },
        onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); activate(); } },
        ondragover: (e) => { e.preventDefault(); drop.classList.add("over"); },
        ondragleave: () => drop.classList.remove("over"),
        // handled here once: the page's own drop handler (pageDrop) must not upload the same file again
        ondrop: (e) => { e.preventDefault(); e.stopPropagation(); drop.classList.remove("over"); Uploads.add([...e.dataTransfer.files]); },
      },
      icon("inbox", "hero"),
      h("div", { class: "big" }, App.cfg.local_files ? "Open an Outlook file from this computer"
        : window.matchMedia("(pointer: coarse)").matches ? "Choose your Outlook file" : "Drag your Outlook file here"),
      h("div", { class: "muted" }, App.cfg.local_files ? "Any .pst or .ost file, of any size. Password-protected files open too."
        : Home.uploadLimit() ? `Outlook .pst or .ost files of up to ${size(Home.uploadLimit())}. Password-protected files open too.`
        : "Any .pst or .ost file. Password-protected files open too."),
      h("button", { class: "btn primary", type: "button", tabindex: "-1" }, icon(App.cfg.local_files ? "folder" : "upload"), "Choose file…"),
      input);

      const cfg = App.cfg;
      let note;
      if (cfg.local_files) {
        const pathInput = h("input", { type: "text", placeholder: "For example  C:\\Users\\you\\Documents\\Outlook Files\\archive.pst", "aria-label": "File location" });
        const pathForm = h("form", { class: "path-form", hidden: true, onsubmit: async (e) => {
          e.preventDefault();
          try { const r = await api("/api/local/open", { method: "POST", body: { path: pathInput.value } }); this.opened(r); } catch (err) { toast(err.message, "error"); }
        } }, pathInput, h("button", { class: "btn", type: "submit" }, "Open"));
        note = h("div", { class: "drop-note" },
          "The file is read where it is: nothing is uploaded or copied, and your original file is never changed. ",
          h("button", { class: "linkish", type: "button", onclick: () => { pathForm.hidden = !pathForm.hidden; if (!pathForm.hidden) pathInput.focus(); } }, "Type the file location instead"),
          pathForm);
      } else if (cfg.draining) {
        note = h("p", { class: "drop-error" }, "This viewer is being updated, so it cannot open new files for a few minutes. Files that are already open keep working. Please try again shortly.");
      } else {
        // Say plainly where the file goes: on the website it is uploaded; the app keeps it on the computer and has no
        // size limit. How much space the server has is never shown (the site is public).
        // The size limit shown is the one IT set (PSTV_MAX_FILE_GB), never the server's own space.
        const limit = this.uploadLimit();
        const bigger = limit ? ["For files bigger than ", h("strong", null, size(limit)), ", or"] : ["For very large files, or"];
        note = h("p", { class: "drop-note" },
          "Your file is uploaded to this server to be read. ",
          bigger, " to keep your file on your own computer, ",
          this.hasApp()
            ? [this.appButton("download the desktop app"), ": it opens files of any size without uploading them. "]
            : "ask IT for the PST Viewer desktop app: it opens files of any size without uploading them. ",
          cfg.has_room === false ? "The server is busy right now, so new files may have to wait. Please try again later." : null);
      }
      this.listEl = h("div", { class: "files" });
      this.importEl = h("div");
      this.cards = new Map();
      this.seen = new Map();
      // Problems with a chosen file stay on screen (and are read out) until the next choice.
      this.errEl = h("div", { class: "drop-error", role: "alert" });
      // Upload and reading progress for screen readers, in steps rather than every second.
      this.liveEl = h("div", { class: "sr-only", "aria-live": "polite" });
      const keepText = cfg.local_files
        ? (cfg.exit_minutes > 0 && cfg.exit_minutes < cfg.idle_minutes
          ? `What the viewer reads is kept only while you use it. About ${cfg.exit_minutes} minutes after you close this page the viewer stops by itself and deletes it. Your file itself is never changed.`
          : `What the viewer reads is kept only while you use it, and deleted ${cfg.idle_minutes} minutes after you close this page, or when the viewer stops. Your file itself is never changed.`)
        : `Your file is deleted automatically ${cfg.idle_minutes} minutes after you close this page, and always within ${cfg.max_hours || 12} hours. You can remove it yourself at any time.`;
      setView(h("div", { class: "home" },
        h("h1", null, "Open an old Outlook file"),
        h("p", { class: "lead" }, "Read emails, calendar, contacts and attachments from a .pst or .ost file, without Outlook. Search, filter and sort everything, or download a readable copy."),
        drop,
        this.errEl,
        note,
        h("ul", { class: "assurances" },
          h("li", null, icon("shield"), h("b", null, "Nothing is kept"), h("span", null, keepText)),
          cfg.local_files
            ? h("li", null, icon("laptop"), h("b", null, "Stays on this computer"), h("span", null,
              "Nothing is sent over the internet or the network."))
            : h("li", null, icon("eyeOff"), h("b", null, "Only you can see it"), h("span", null,
              "Each file is linked to this browser. Other people using this page cannot see your files.")),
          h("li", null, icon("download"), h("b", null, "Take a copy with you"), h("span", null,
            "Save everything as web pages, email files or a spreadsheet list."))),
        h("h2", { class: "section-title" }, "Your files"),
        this.listEl,
        this.importEl,
        this.desktopSection(),
        this.liveEl));
      if (cfg.import_enabled) this.loadImports();
      document.addEventListener("dragover", this.pageDrag);
      document.addEventListener("drop", this.pageDrop);
      App.cleanup = () => {
        clearTimeout(this.timer);
        this.importEl = null;
        document.removeEventListener("dragover", this.pageDrag);
        document.removeEventListener("drop", this.pageDrop);
        this.listEl = null;
        this.errEl = null;
        this.liveEl = null;
      };
      this.refresh();
    },
    /** A size limit IT has set for the website (0 = none). The server's own space is never shown. */
    uploadLimit() { return App.cfg.local_files ? 0 : App.cfg.max_file_bytes || 0; },
    hasApp() { return (App.cfg.downloads || []).length > 0; },
    /** A link-style button that jumps to "Get the app" and puts focus on this computer's download. */
    appButton(label) {
      return h("button", { class: "linkish", type: "button", onclick: () => {
        const el = document.getElementById("get-app");
        if (!el) return;
        el.scrollIntoView({ behavior: reducedMotion() ? "auto" : "smooth", block: "start" });
        (el.querySelector(".app-row.mine a.btn") || el.querySelector("a.btn"))?.focus({ preventScroll: true });
      } }, label);
    },
    appHint() {
      return this.hasApp()
        ? ["Use the desktop app instead: it opens files of any size on your own computer, without uploading them. ", this.appButton("Get the app")]
        : "Ask IT for the PST Viewer desktop app: it opens files of any size on your own computer, without uploading them.";
    },
    /** Add one more message under the drop box, keeping the ones already there. */
    addProblem(m) {
      if (!this.errEl) { this.showProblems([m]); return; }
      this.errEl.append(h("p", null, m));
    },
    showProblems(list) {
      if (!this.errEl) {
        const text = (m) => (Array.isArray(m) ? m.map(text).join("") : m instanceof Node ? m.textContent : m == null ? "" : String(m));
        for (const m of list) toast(text(m), "error");
        return;
      }
      this.errEl.replaceChildren(...list.map((m) => h("p", null, m)));
    },
    announce(text) { if (this.liveEl) this.liveEl.textContent = text; },
    async pick() {
      if (this.picking) return;
      this.picking = true;
      toast("A window to choose the file has opened. It may be behind this browser window.");
      try {
        const r = await api("/api/local/pick", { method: "POST" });
        if (!r.cancelled) this.opened(r);
      } catch (e) { toast(e.message, "error"); } finally { this.picking = false; }
    },
    opened(r) {
      this.refresh();
      if (r && r.id) location.hash = `#/f/${r.id}`;
    },
    async loadImports() {
      let files = [];
      try { files = (await api("/api/imports")).files; } catch (e) { return; }
      if (!this.importEl || !files.length) return;
      const list = h("div", { class: "files" });
      for (const f of files) {
        list.append(h("div", { class: "file-card" }, h("span", { class: "fic" }, icon("file")), h("div", { class: "name" }, f.name),
          h("div", { class: "status" }, `${size(f.size)} · placed on the server by IT · opened without uploading`),
          h("div", { class: "actions" }, h("button", { class: "btn", type: "button", onclick: async () => {
            try { this.opened(await api("/api/imports/open", { method: "POST", body: { name: f.name } })); } catch (e) { toast(e.message, "error"); }
          } }, "Open"))));
      }
      this.importEl.replaceChildren(h("h2", { class: "section-title gap" }, "Large files shared by IT"), list);
    },
    desktopSection() {
      if (App.cfg.mode !== "server") return null; // this already is the app
      const by = {};
      for (const d of App.cfg.downloads || []) if (!by[d.system]) by[d.system] = d;
      const device = Device.kind();
      const rows = [
        { key: "windows", name: "Windows", note: "Windows 10 or 11" },
        { key: "mac", name: "Mac", note: "macOS 11 or newer, Apple or Intel chip" },
        { key: "linux", name: "Linux", note: "64-bit Intel or AMD" },
      ].sort((a, b) => (b.key === device) - (a.key === device));

      const list = h("div", { class: "apps", role: "list" });
      for (const r of rows) {
        const mine = r.key === device;
        let action;
        if (by[r.key]) {
          const d = by[r.key];
          action = h("a", { class: mine ? "btn primary" : "btn", href: d.url, download: "",
            "aria-label": `Download for ${r.name}, ${size(d.size)}` }, icon("download"), "Download", h("span", { class: "dl-size" }, size(d.size)));
        } else {
          action = h("span", { class: "app-missing" }, "Not on this server yet. Ask IT to add it.");
        }
        list.append(h("div", { class: "app-row" + (mine ? " mine" : ""), role: "listitem" },
          icon("laptop"),
          h("div", { class: "app-txt" },
            h("div", { class: "app-name" }, r.name, mine ? h("span", { class: "this-device" }, "This device") : null),
            h("div", { class: "app-note" }, r.note)),
          action));
      }
      const steps = (title, ...items) => h("div", { class: "how" }, h("h3", null, title), h("ol", null, items.map((t) => h("li", null, t))));
      return h("section", { class: "get-app", id: "get-app", "aria-labelledby": "get-app-title" },
        h("h2", { class: "section-title gap", id: "get-app-title" }, "Get the app"),
        h("p", { class: "muted app-lead" }, "Install the viewer on your computer for the fastest results. It opens the file where it already is, so nothing is uploaded, there is no waiting and there is no size limit. It works without the internet, and it looks and works the same as this page."),
        list,
        h("details", { class: "tech app-help" }, h("summary", null, "How to start it after downloading"),
          h("div", { class: "how-grid" },
            steps("Windows",
              "Right-click the downloaded file and choose “Extract All”.",
              "Open the new folder and double-click “Start PST Viewer”.",
              "If Windows shows “Windows protected your PC”, click “More info”, then “Run anyway”."),
            steps("Mac",
              "Double-click the downloaded file, then open the “PST Viewer” folder.",
              "Double-click “Start PST Viewer”.",
              "The first time, macOS says it cannot check the app. Open System Settings, choose Privacy & Security, scroll down and click “Open Anyway”."))),
        h("p", { class: "small muted app-foot" }, "Your browser opens the viewer by itself. It stops a few minutes after you close the browser tab and deletes what it read; the Outlook file itself is never changed."));
    },
    pageDrag(e) { e.preventDefault(); },
    pageDrop(e) {
      if (e.defaultPrevented) return;      // a drop box on the page already took this drop
      e.preventDefault();
      if (e.dataTransfer && e.dataTransfer.files.length) Uploads.add([...e.dataTransfer.files]);
    },
    async refresh() {
      if (!this.listEl) return;
      clearTimeout(this.timer);
      let sessions = [];
      try { sessions = (await api("/api/sessions")).sessions; } catch (e) { /* show what we have */ }
      if (!this.listEl) return;
      const bySid = new Map(sessions.map((s) => [s.id, s]));
      const entries = [];
      for (const u of Uploads.list) {
        if (u.sid && bySid.has(u.sid) && u.state !== "uploading" && u.state !== "error") continue;
        entries.push({ key: "u" + u.key, upload: u, session: u.sid ? bySid.get(u.sid) : null });
      }
      const shown = new Set(entries.filter((e) => e.session).map((e) => e.session.id));
      for (const s of sessions) if (!shown.has(s.id)) entries.push({ key: "s" + s.id, upload: null, session: s });
      if (!entries.length) {
        this.listEl.replaceChildren(h("div", { class: "empty-files" }, "No files yet. Choose a .pst or .ost file above to start."));
        this.cards.clear();
      } else {
        const keep = new Set();
        const nodes = entries.map((e) => { keep.add(e.key); return this.card(e); });
        keepFocus(this.listEl, () => this.listEl.replaceChildren(...nodes));
        for (const k of [...this.cards.keys()]) if (!keep.has(k)) this.cards.delete(k);
      }
      if (this.scrollToKey) {
        const el = this.listEl.querySelector(`[data-card="${this.scrollToKey}"]`);
        this.scrollToKey = null;
        if (el) el.scrollIntoView({ block: "nearest", behavior: reducedMotion() ? "auto" : "smooth" });
      }
      // Say when a file becomes ready or fails, without the person having to look.
      for (const s of sessions) {
        const before = this.seen.get(s.id);
        if (before && before !== s.state) {
          if (s.state === "ready") this.announce(`“${s.filename}” is ready to open.`);
          else if (s.state === "failed") this.announce(`“${s.filename}” could not be read.`);
        }
        this.seen.set(s.id, s.state);
      }
      const busy = Uploads.active() || sessions.some((s) => ["uploading", "queued", "processing"].includes(s.state));
      this.timer = setTimeout(() => this.refresh(), busy ? 1500 : 20000);
    },
    updateUpload(u) {
      const c = this.cards.get("u" + u.key);
      if (c) this.fillUpload(c, u);
    },
    setBar(c, pct) {
      c.bar.style.width = pct.toFixed(1) + "%";
      c.progress.setAttribute("aria-valuenow", String(Math.floor(pct)));
    },
    fillUpload(c, u) {
      const f = u.file;
      const pct = f.size ? (u.sent / f.size) * 100 : 0;
      this.setBar(c, pct);
      const step = Math.floor(pct / 10);
      if (u.state === "uploading" && step !== u.announced) {
        u.announced = step;
        this.announce(`Uploading “${f.name}”: ${Math.floor(pct)}%`);
      }
      if (u.state === "waiting") c.status.textContent = "Waiting to upload…";
      else if (u.error && u.state === "uploading") c.status.textContent = u.error;
      else {
        let t = `Uploading… ${Math.floor(pct)}% · ${size(u.sent)} of ${size(f.size)}`;
        if (u.rate > 0) t += ` · about ${fmtDuration((f.size - u.sent) / u.rate)} left`;
        c.status.textContent = t;
      }
    },
    card({ key, upload: u, session: s }) {
      const name = s ? s.filename : u.file.name;
      const status = h("div", { class: "status" });
      const bar = h("div");
      // No aria-valuenow while the length of a step is unknown: screen readers then say "busy" instead of a number.
      const progress = h("div", { class: "progress", role: "progressbar", "aria-label": `Progress of “${name}”`, "aria-valuemin": "0", "aria-valuemax": "100" }, bar);
      const actions = h("div", { class: "actions" });
      const card = h("div", { class: "file-card", dataset: { card: key } }, h("span", { class: "fic" }, icon("file")), h("div", { class: "name" }, name), status, progress, actions);
      const c = { status, bar, progress };
      this.cards.set(key, c);
      const k = (what) => ({ key: `${key}:${what}` });
      const del = () => h("button", { class: Removal.local() ? "btn" : "btn danger", type: "button", title: Removal.hint(), dataset: k("remove"),
        "aria-label": `${Removal.short()} “${name}”`, onclick: () => this.remove(s, u) }, icon(Removal.icon()), Removal.short());

      if (u && u.state === "error") {
        status.textContent = (s && s.state === "failed" && s.message) || u.error;
        status.classList.add("error");
        progress.hidden = true;
        actions.append(h("button", { class: "btn", type: "button", dataset: k("remove"), "aria-label": `Remove “${name}” from this list`, onclick: () => this.remove(s, u) }, "Remove"));
        return card;
      }
      if (u && (u.state === "uploading" || u.state === "waiting")) {
        this.fillUpload(c, u);
        if (s && readable(s)) actions.append(h("a", { class: "btn", href: `#/f/${s.id}`, dataset: k("open") }, "Start looking"));
        actions.append(h("button", { class: "btn", type: "button", dataset: k("cancel"), "aria-label": `Cancel the upload of “${name}”`, onclick: () => Uploads.cancel(u) }, "Cancel"));
        return card;
      }
      const st = s.state;
      if (st === "uploading") {
        const pct = s.size ? (s.uploaded / s.size) * 100 : 0;
        this.setBar(c, pct);
        status.textContent = `Upload stopped at ${Math.floor(pct)}%. Choose the same file again to continue where it stopped.`;
        actions.append(del());
      } else if (st === "queued") {
        progress.classList.add("indeterminate");
        status.textContent = s.queue_position > 1
          ? `Uploaded. Waiting for its turn (${s.queue_position - 1} ahead)…`
          : "Uploaded. Starting to read the file…";
        actions.append(del());
      } else if (st === "processing") {
        const p = s.progress || {};
        if (p.phase === "reading" && p.total) {
          this.setBar(c, Math.min(100, (p.done / p.total) * 100));
          status.textContent = `Reading… ${num(p.done)} of ${num(p.total)} items` + (p.folder ? ` (folder “${p.folder}”)` : "");
        } else if (p.phase === "finishing" || p.phase === "done") {
          progress.classList.add("indeterminate");
          status.textContent = "Almost done: building the search index…";
        } else {
          progress.classList.add("indeterminate");
          status.textContent = "Opening the file…";
        }
        if (p.done > 0) actions.append(h("a", { class: "btn", href: `#/f/${s.id}`, dataset: k("open") }, "Start looking"));
        actions.append(del());
      } else if (st === "ready") {
        progress.hidden = true;
        const st2 = s.stats || {};
        const bits = [`Ready · ${plural(st2.items || 0, "item")}`];
        if (s.size) bits.push(size(s.size));
        if (st2.file && st2.file.password_protected) bits.push("password not needed");
        if (s.in_place) bits.push("read where it is, no copy made");
        status.textContent = bits.join(" · ");
        status.append(h("br"), h("span", { class: "small" }, Removal.local() ? "Stays open here until you close it, or close this page."
          : `Erased from the server automatically at ${clockTime(s.expires_at)} unless you keep looking at it.`));
        actions.append(h("a", { class: "btn primary", href: `#/f/${s.id}`, dataset: k("open"), "aria-label": `Open “${name}”` }, "Open"), del());
      } else if (st === "failed") {
        progress.hidden = true;
        status.textContent = s.message || "This file could not be read.";
        status.classList.add("error");
        actions.append(h("button", { class: "btn", type: "button", dataset: k("remove"), "aria-label": `Remove “${name}” from this list`, onclick: () => this.remove(s, u) }, "Remove"));
      }
      return card;
    },
    async remove(s, u) {
      if (s && s.state === "ready") {
        if (!(await Removal.confirm(s.filename))) return;
      }
      if (u) Uploads.list = Uploads.list.filter((x) => x !== u);
      if (s) {
        try { await api(`/api/sessions/${s.id}`, { method: "DELETE" }); toast(Removal.done()); } catch (e) { if (e.status !== 404) toast(e.message, "error"); }
      }
      this.refresh();
    },
  };

  // ================================================================ labels
  const TYPE_VIEWS = [
    ["", "Everything", "all"], ["mail", "Email", "mail"], ["calendar", "Calendar", "calendar"],
    ["contacts", "Contacts", "person"], ["tasks", "Tasks", "task"], ["notes", "Notes", "note"], ["other", "Other", "file"],
  ];
  const TYPE_GROUPS = {
    mail: ["mail", "report", "post"], calendar: ["appointment", "meeting"], contacts: ["contact", "distlist"],
    tasks: ["task"], notes: ["note", "journal"], other: ["other"],
  };
  const TAG_LABELS = {
    newsletter: "Newsletters", automated: "Automatic messages", invitation: "Meeting invitations",
    encrypted: "Encrypted", signed: "Digitally signed", large: "Large items",
  };
  const DIRECTION_LABELS = { sent: "Sent by the mailbox owner", internal: "From colleagues", external: "From outside" };
  const KIND_LABELS = {
    pdf: "PDF", word: "Word", excel: "Excel", powerpoint: "PowerPoint", image: "Pictures", archive: "Zip files",
    text: "Text", email: "Emails", calendar: "Calendar files", contact: "Contact cards", audio: "Audio", video: "Video",
    other: "Other files", embedded: "Attached emails",
  };
  const SORT_LABELS = [
    ["relevance", "Best match"], ["newest", "Newest first"], ["oldest", "Oldest first"], ["sender", "Sender (A–Z)"],
    ["subject", "Subject (A–Z)"], ["largest", "Largest first"], ["attachments", "Most attachments"], ["conversation", "Biggest conversations"],
  ];
  const FOLDER_ICONS = { root: "layers", inbox: "inbox", sent: "send", deleted: "trash", calendar: "calendar", contacts: "person", tasks: "task", notes: "note", journal: "note", recovered: "layers", outbox: "send", drafts: "note", search: "search" };
  const ITEM_ICONS = { appointment: "calendar", meeting: "calendar", contact: "person", distlist: "person", task: "task", note: "note", journal: "note" };
  const FILTER_KEYS = ["sender", "domain", "year", "month", "after", "before", "has_att", "att_kind", "unread", "flagged",
    "important", "recovered", "damaged", "direction", "tag", "topic", "category", "hide_dups"];
  const PARAM_KEYS = ["q", "folder", "type", "sender", "domain", "year", "month", "after", "before", "has_att", "att_kind",
    "unread", "flagged", "important", "recovered", "damaged", "direction", "tag", "topic", "category", "hide_dups", "thread", "sort"];
  /** The browser's time zone, sent with every list, count and copy so dates are the user's own days (an email sent
   *  at 9 PM on May 31 in New York is May 31, as the list shows it): its name, so daylight saving is read for each
   *  date, and its offset now (minutes east of UTC), for a server with no zone data. Never in the address. */
  function zoneParams() {
    const out = { tz: String(-new Date().getTimezoneOffset()) };
    try { const name = Intl.DateTimeFormat().resolvedOptions().timeZone; if (name) out.tzname = name; } catch (e) { /* offset only */ }
    return out;
  }
  // Detail fields that hold a day rather than a moment (see fmtDay).
  const DATE_ONLY_KEYS = new Set(["due", "start", "start_date", "due_date", "date_completed", "completed", "birthday", "anniversary"]);
  const DETAIL_LABELS = {
    company: "Company", job_title: "Job title", department: "Department", emails: "Email", business_phone: "Work phone",
    mobile_phone: "Mobile", home_phone: "Home phone", business_address: "Work address", home_address: "Home address",
    birthday: "Birthday", web: "Website", notes: "Notes", organizer: "Organiser", attendees: "Attendees",
    due: "Due", status: "Status", percent_complete: "Done", percent: "Done", owner: "Owner", members: "Members", color: "Colour",
    start: "Starts", completed: "Completed", anniversary: "Anniversary", time_zone: "Time zone", list_name: "List name",
    changed_occurrences: "Changed dates", flag: "Follow up",
    nickname: "Nickname", display_name: "Name", given_name: "First name", surname: "Last name",
  };

  // ================================================================ viewer
  const LIST_TABLE_MIN = 480; // px: narrower lists show cards instead of the table
  const Viewer = {
    sid: null, s: null, params: {}, folders: [], fmap: new Map(), types: {}, collapsed: new Set(),
    items: [], total: 0, loadingMore: false, seq: 0, selected: null, detail: null, el: {}, timers: [],
    partial: false, showAllFacets: new Set(),
    // "columns": folders | table | message on the right (default). "stacked": the message below the table.
    layout: localStorage.getItem("pstv-layout") === "stacked" ? "stacked" : "columns",
    narrow: () => window.matchMedia("(max-width: 860px)").matches,
    // The table needs room; when the list itself is narrow (a small window with the message beside it) it shows cards.
    tableMode() { return !this.narrow() && this.listWide !== false; },

    async open(sid, hashParams) {
      this.sid = sid;
      this.params = {};
      for (const k of PARAM_KEYS) { const v = hashParams.get(k); if (v) this.params[k] = v; }
      this.selected = parseInt(hashParams.get("item") || "", 10) || null;
      this.items = []; this.total = 0; this.detail = null; this.folders = []; this.fmap = new Map();
      this.showAllFacets = new Set();
      App.cleanup = this.cleanupFn = () => this.close();
      setView(h("div", { class: "boot" }, "Opening…"));
      let s;
      try { s = await api(`/api/sessions/${sid}`); } catch (e) { return this.gone(e.message); }
      this.s = s;
      if (readable(s)) {
        this.partial = s.state !== "ready";
        this.build();
        if (App.openChat === sid) { App.openChat = null; Chat.open(true); }
        await Promise.all([this.loadFolders(), this.reload(true)]);
        if (this.selected) {
          this.select(this.selected, { keepHash: true });
          // Opened on a phone straight at an email (a reload): Back still goes to the list first.
          if (this.narrow() && !history.state) {
            const url = location.hash;
            history.replaceState(null, "", url.replace(/([?&])item=\d+&?/, "$1").replace(/[?&]$/, ""));
            history.pushState({ pstvRead: sid }, "", url);
          }
        }
      } else {
        this.waitScreen(s);
      }
      this.timers.push(setInterval(() => this.ping(), 60000));
      if (this.partial) this.timers.push(setInterval(() => this.pollProcessing(), 2500));
    },

    close() {
      Chat.detach();
      this.timers.forEach(clearInterval);
      this.timers = [];
      document.removeEventListener("keydown", this.onKey);
      window.removeEventListener("popstate", this.onPop);
      if (this.mql) this.mql.removeEventListener("change", this.onWidth);
      if (this.ro) { this.ro.disconnect(); this.ro = null; }
      this.tbody = null;
      this.sid = null;
    },

    gone(message) {
      setView(h("div", { class: "gate" },
        h("h1", null, "This file is not available"),
        h("p", { class: "muted" }, message || "It may have been deleted automatically. Files are removed when nobody has looked at them for a while."),
        h("a", { class: "btn primary", href: "#/" }, "Go to your files")));
    },

    async ping() {
      if (!this.sid) return;
      try {
        const r = await api(`/api/sessions/${this.sid}/ping`, { method: "POST" });
        if (this.el.expiry) this.el.expiry.textContent = `Auto-delete: ${keepMinutes()} min after you close this page`;
        return r;
      } catch (e) {
        if (e.status === 404) this.gone();
      }
    },

    waitScreen(s) {
      const status = h("p", { class: "muted" });
      const bar = h("div");
      const progress = h("div", { class: "progress indeterminate" }, bar);
      setView(h("div", { class: "gate" }, h("h1", null, s.filename), status, progress,
        h("p", null, h("a", { href: "#/" }, "Back to your files"))));
      const update = (x) => {
        if (x.state === "failed") { status.textContent = x.message || "This file could not be read."; progress.hidden = true; return true; }
        if (x.state === "uploading" && !readable(x)) { status.textContent = "This file has not finished uploading. Go back to your files and choose it again to continue."; progress.hidden = true; return true; }
        const p = x.progress || {};
        if (x.state === "queued") status.textContent = "Waiting for its turn to be read…";
        else if (p.phase === "reading" && p.total) {
          progress.classList.remove("indeterminate");
          bar.style.width = Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%";
          status.textContent = `Reading… ${num(p.done)} of ${num(p.total)} items`;
        } else status.textContent = "Opening the file…";
        if (readable(x)) { route(); return true; }
        return false;
      };
      if (update(s)) return;
      const t = setInterval(async () => {
        try { if (update(await api(`/api/sessions/${this.sid}`))) clearInterval(t); }
        catch (e) { clearInterval(t); this.gone(e.message); }
      }, 1500);
      this.timers.push(t);
    },

    async pollProcessing() {
      let s;
      try { s = await api(`/api/sessions/${this.sid}`); } catch (e) { return; }
      this.s = s;
      if (s.state === "ready") {
        this.partial = false;
        this.timers.forEach(clearInterval);
        this.timers = [setInterval(() => this.ping(), 60000)];
        toast("The whole file has been read.");
        this.damageBanner();
        this.el.title.lastChild.textContent = this.subtitle();
        await Promise.all([this.loadFolders(), this.reload(true)]);
      } else if (s.state === "failed") {
        this.el.banner.className = "banner warn";
        this.el.banner.replaceChildren(s.message || "Reading the file stopped. What was read so far is still shown.");
        this.timers.forEach(clearInterval);
        this.timers = [setInterval(() => this.ping(), 60000)];
      } else {
        this.fillBanner();
      }
    },

    /** What of the file could not be read is said where the emails are, not only in the overview. */
    damageBanner() {
      const st = (this.s && this.s.stats) || {}, lost = st.unreadable || 0, part = st.damaged || 0, b = this.el.banner;
      const short = st.file && st.file.stated_size > st.file.size;
      b.hidden = !(lost || part) || this.damageSeen === this.sid;
      if (b.hidden) return;
      b.className = "banner warn";
      b.replaceChildren(h("span", null, short ? `Only ${size(st.file.size)} of ${size(st.file.stated_size)} of this file are here: it was not copied to the end. ` : "This file is damaged. ",
        lost ? `${plural(lost, "item")} could not be read at all. ` : "",
        part ? `${plural(part, "item")} ${part === 1 ? "is" : "are"} shown but may have missing or wrong parts.` : ""),
        part ? h("button", { class: "btn small", type: "button", onclick: () => { this.params = { damaged: "1" }; this.changed(); } }, "Show them") : null,
        h("button", { class: "btn small ghost", type: "button", onclick: () => { this.damageSeen = this.sid; b.hidden = true; } }, "Close"));
    },

    fillBanner() {
      const p = (this.s && this.s.progress) || {};
      const bar = h("div");
      if (p.total) bar.style.width = Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%";
      this.el.banner.replaceChildren(
        h("span", null, p.total ? `Still reading the file: ${num(p.done)} of ${num(p.total)} items so far. Results will grow.` : "Still reading the file…"),
        h("div", { class: "progress" }, bar),
        h("button", { class: "btn small", type: "button", onclick: () => this.reload(true) }, "Refresh results"));
    },

    subtitle() {
      const st = (this.s && this.s.stats) || {};
      if (this.partial) return "still reading…";
      const bits = [plural(st.items || 0, "item")];
      if (st.attachments) bits.push(plural(st.attachments, "attachment"));
      return bits.join(" · ");
    },

    // ---------------------------------------------------------------- layout
    build() {
      const el = this.el = {};
      el.search = h("input", { type: "search", placeholder: "Search everything: names, words, attachment names…",
        "aria-label": "Search this file", value: this.params.q || "", autocomplete: "off", spellcheck: "false" });
      const doSearch = () => {
        const v = el.search.value.trim();
        if ((this.params.q || "") === v) return;
        if (v) this.params.q = v; else delete this.params.q;
        if (!v && this.params.sort === "relevance") delete this.params.sort;
        this.changed();
      };
      const debounced = debounce(doSearch, 500);
      el.search.addEventListener("input", debounced);
      el.search.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); doSearch(); }
        if (e.key === "Escape") { el.search.value = ""; doSearch(); }
      });
      el.title = h("div", { class: "title" }, h("h1", { class: "file-name", title: this.s.filename }, this.s.filename),
        h("span", null, this.subtitle()));
      // The name stays on the button even when its words are hidden, so screen readers always have it.
      const act = (ic, label, onclick, cls, hint, short) => h("button", { class: "btn" + (cls ? " " + cls : ""), type: "button", onclick, title: hint || label, "aria-label": label },
        icon(ic), h("span", { class: "lbl" }, label), h("span", { class: "lbl-short", "aria-hidden": "true" }, short || label));
      // The crocodile floats in the bottom-right corner, as a chat does on any site, and opens the chat. While the
      // site has no AI key it still shows, and says what is missing.
      const askOn = !!(App.cfg.ask && App.cfg.ask.enabled);
      el.askBtn = h("button", { class: "ask-fab ask-toggle", type: "button", "aria-label": "Any help? Ask about this mailbox",
        title: "Ask a question about this mailbox, in a chat", onclick: () => (askOn ? Chat.open(true) : askOffDialog()) },
        h("span", { class: "ask-fab-label", "aria-hidden": "true" }, "Any help?"), croc("croc-fab"));
      const vbar = h("header", { class: "vbar" },
        h("a", { class: "vbar-home", href: "#/", title: "Back to your files", "aria-label": "Back to your files" },
          h("img", { src: "/static/icon.svg", alt: "", width: "26", height: "26" })),
        el.title,
        h("div", { class: "searchbox", role: "search" }, icon("search"), el.search,
          h("button", { class: "tips", type: "button", onclick: () => Help.open(), title: "How to search" }, "Tips")),
        h("div", { class: "vbar-actions" },
          act("chart", "Overview", () => Overview.open(), "", "What is in this file: counts, people, dates"),
          act("download", "Save a copy", () => Exports.open(), "", "Save these emails to your computer as web pages, Outlook email files or a spreadsheet", "Save"),
          act(Removal.icon(), Removal.button(), () => this.deleteNow(), Removal.local() ? "" : "danger", Removal.hint(), Removal.short()),
          h("button", { class: "btn ghost icon-only", type: "button", title: "Help", "aria-label": "Help", onclick: () => Help.open() },
            icon("help"), h("span", { class: "lbl-short", "aria-hidden": "true" }, "Help"))));
      el.banner = h("div", { class: "banner info", hidden: !this.partial });
      if (this.partial) this.fillBanner(); else this.damageBanner();

      el.sideTabs = h("div", { class: "side-tabs", role: "tablist", "aria-label": "Folders or filters" });
      el.sideBody = h("div", { class: "side-body", role: "tabpanel" });
      // On phones the sort choice lives in this panel, so the list header keeps to one line.
      el.sideSort = h("div", { class: "side-sort only-narrow" });
      el.side = h("nav", { class: "pane side", id: "side-panel", "aria-label": "Folders and filters" }, el.sideTabs, el.sideBody, el.sideSort);
      this.sideTab = "folders";
      el.crumb = h("div", { class: "crumb" });
      el.total = h("div", { class: "total", role: "status" }, "Loading…");
      el.layoutBtn = h("button", { class: "btn small ghost icon-only layout-btn", type: "button", onclick: () => this.toggleLayout() });
      el.sort = h("select", { "aria-label": "Sort by", onchange: () => {
        this.params.sort = el.sort.value;
        this.changed({ keepFacets: true });
        if (this.narrow()) this.closeDrawer(el.sideBtn);
      } });
      el.sortLabel = h("label", { class: "sort-label" }, h("span", { class: "sort-word" }, "Sort"), el.sort);
      el.chips = h("div", { class: "chips", hidden: true });
      el.rows = h("div", { class: "rows", "aria-label": "Items", tabindex: "-1" });
      el.rows.addEventListener("scroll", () => {
        if (el.rows.scrollTop + el.rows.clientHeight > el.rows.scrollHeight - 400) this.loadMore();
      });
      // Phones show the folder tree and filters as a panel over the list.
      el.sideBtn = h("button", { class: "btn small only-narrow", type: "button", "aria-controls": "side-panel", "aria-expanded": "false",
        onclick: () => this.openDrawer(this.sideTab || "folders") }, icon("folder"), "Folders & filters");
      const listPane = h("section", { class: "pane list-pane", "aria-label": "Item list" },
        h("div", { class: "list-head" },
          el.sideBtn,
          h("div", { class: "list-title" }, el.crumb, el.total), el.sortLabel, el.layoutBtn),
        el.chips, el.rows);
      el.read = h("section", { class: "pane read-pane", "aria-label": "Reading pane" });
      el.splitter = h("div", { class: "splitter", role: "separator", "aria-orientation": "vertical", "aria-label": "Drag to resize the list", tabindex: "0" });
      this.emptyReader();
      el.main = h("div", { class: "main-col" }, listPane, el.splitter, el.read);
      const savedH = parseInt(localStorage.getItem("pstv-list-h") || "", 10);
      if (savedH > 120) el.main.style.setProperty("--list-h", savedH + "px");
      const savedW = parseInt(localStorage.getItem("pstv-list-w") || "", 10);
      if (savedW > 300) el.main.style.setProperty("--list-w", savedW + "px");
      this.setupSplitter();
      el.panes = h("div", { class: "panes" }, el.side, el.main);
      el.root = h("div", { class: "viewer" }, vbar, el.banner, el.panes, el.askBtn);
      if (askOn) Chat.attach(this.sid, el.askBtn, el.root, this.s.filename);
      this.applyLayout();
      setView(el.root);
      this.listWide = listPane.getBoundingClientRect().width >= LIST_TABLE_MIN;
      this.ro = new ResizeObserver(() => {
        const wide = listPane.getBoundingClientRect().width >= LIST_TABLE_MIN;
        if (wide === this.listWide) return;
        this.listWide = wide;
        if (this.items.length) this.renderRows(true);
      });
      this.ro.observe(listPane);
      document.addEventListener("keydown", this.onKey);
      window.addEventListener("popstate", this.onPop);
      this.mql = window.matchMedia("(max-width: 860px)");
      this.onWidth = () => { if (!this.narrow()) this.closeDrawer(null); this.placeSort(); this.renderRows(true); };
      this.placeSort();
      this.mql.addEventListener("change", this.onWidth);
    },

    /** The sort choice: in the list header, or in the "Folders & filters" panel on phones. */
    placeSort() {
      const el = this.el;
      if (this.narrow()) { if (el.sortLabel.parentNode !== el.sideSort) el.sideSort.append(el.sortLabel); }
      else if (el.sortLabel.parentNode !== el.layoutBtn.parentNode) el.layoutBtn.before(el.sortLabel);
    },

    applyLayout() {
      const cols = this.layout === "columns";
      this.el.panes.classList.toggle("layout-columns", cols);
      this.el.panes.classList.toggle("layout-stacked", !cols);
      this.el.splitter.setAttribute("aria-orientation", cols ? "vertical" : "horizontal");
      this.el.layoutBtn.replaceChildren(icon(cols ? "table" : "split"));
      const tip = cols ? "Show the message below the list" : "Show the message beside the list";
      this.el.layoutBtn.title = tip;
      this.el.layoutBtn.setAttribute("aria-label", tip);
    },

    toggleLayout() {
      this.layout = this.layout === "columns" ? "stacked" : "columns";
      localStorage.setItem("pstv-layout", this.layout);
      this.applyLayout();
      this.renderRows(true);
    },

    setupSplitter() {
      const sp = this.el.splitter, main = this.el.main;
      const cols = () => this.layout === "columns";
      const setH = (px) => {
        if (cols()) {
          const v = Math.max(320, Math.min(main.clientWidth - 320, px));
          main.style.setProperty("--list-w", v + "px");
          localStorage.setItem("pstv-list-w", String(Math.round(v)));
          return;
        }
        const max = main.clientHeight - 160;
        const v = Math.max(120, Math.min(max, px));
        main.style.setProperty("--list-h", v + "px");
        localStorage.setItem("pstv-list-h", String(Math.round(v)));
      };
      sp.addEventListener("pointerdown", (e) => {
        e.preventDefault();
        sp.setPointerCapture(e.pointerId);
        const r = main.getBoundingClientRect();
        const move = (ev) => setH(cols() ? ev.clientX - r.left : ev.clientY - r.top);
        const up = () => { sp.removeEventListener("pointermove", move); sp.removeEventListener("pointerup", up); main.classList.remove("dragging"); };
        main.classList.add("dragging");
        sp.addEventListener("pointermove", move);
        sp.addEventListener("pointerup", up);
      });
      sp.addEventListener("keydown", (e) => {
        const box = this.el.main.querySelector(".list-pane").getBoundingClientRect();
        const cur = cols() ? box.width : box.height;
        if (e.key === "ArrowUp" || e.key === "ArrowLeft") { e.preventDefault(); setH(cur - 40); }
        if (e.key === "ArrowDown" || e.key === "ArrowRight") { e.preventDefault(); setH(cur + 40); }
      });
    },

    // Keyboard shortcuts. They never act while someone types, uses a shortcut of the browser or screen reader,
    // or is inside another control: the arrow keys move through the list only when the list (or nothing) has focus.
    onKey: (e) => {
      const v = Viewer;
      if (!v.sid || Chat.isOpen || dlg.open || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape" && v.el.side.classList.contains("show")) { e.preventDefault(); v.closeDrawer(v.el.sideBtn); return; }
      const t = e.target;
      const tag = (t.tagName || "").toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea" || t.isContentEditable) return;
      if (e.key === "/") { e.preventDefault(); v.el.search.focus(); v.el.search.select(); return; }
      const inList = t === document.body || t === document.documentElement || (t.closest && t.closest(".rows"));
      if (!inList || (t.closest && t.closest(".grid thead"))) return;
      if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); v.step(1); }
      else if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); v.step(-1); }
      else if (e.key === "Home") { e.preventDefault(); v.step(-Infinity); }
      else if (e.key === "End") { e.preventDefault(); v.step(Infinity); }
    },

    step(delta) {
      if (!this.items.length) return;
      let i = this.items.findIndex((x) => x.id === this.selected);
      i = i < 0 ? 0 : Math.max(0, Math.min(this.items.length - 1, i + delta));
      if (delta === -Infinity) i = 0;
      if (delta === Infinity) i = this.items.length - 1;
      this.select(this.items[i].id);
      const row = this.el.rows.querySelector(`[data-id="${this.items[i].id}"]`);
      if (row) { row.scrollIntoView({ block: "nearest" }); row.focus({ preventScroll: true }); }
      if (i > this.items.length - 10) this.loadMore();
    },

    /** The address follows the list and the email. On phones, opening an email from the list is its own step in
     *  the browser's history (push), so Back returns to the list instead of leaving the mailbox. */
    writeHash(push = false) {
      const qs = new URLSearchParams();
      for (const k of PARAM_KEYS) if (this.params[k]) qs.set(k, this.params[k]);
      if (this.selected) qs.set("item", this.selected);
      const s = qs.toString();
      const url = `#/f/${this.sid}${s ? "?" + s : ""}`;
      if (push) history.pushState({ pstvRead: this.sid }, "", url);
      else history.replaceState(this.readStep() ? history.state : null, "", url);
    },
    readStep() { return !!(history.state && history.state.pstvRead && history.state.pstvRead === this.sid); },

    /** Back or Forward changed the address within this mailbox (only the email differs): follow it here instead
     *  of opening the mailbox again. True when handled. */
    followHash() {
      if (!this.sid || !this.el.root || !this.el.root.isConnected || App.cleanup !== this.cleanupFn) return false;
      const { path, params } = parseHash();
      const m = path.match(/^\/f\/([A-Za-z0-9_-]{20,64})$/);
      if (!m || m[1] !== this.sid) return false;
      for (const k of PARAM_KEYS) if ((params.get(k) || "") !== (this.params[k] || "")) return false;
      const item = parseInt(params.get("item") || "", 10) || null;
      if (this.readStep() && item) this.select(item, { keepHash: true });
      else if (this.narrow()) this.backToList(true);
      else if (item && item !== this.selected) this.select(item, { keepHash: true });
      return true;
    },
    onPop: () => {
      // the address may be the same on both steps (no hashchange then): the list comes back all the same
      const v = Viewer;
      if (v.sid && v.el.root && v.narrow() && !v.readStep() && v.el.root.classList.contains("reading")) v.backToList(true);
    },

    changed(opts = {}) {
      this.writeHash();
      this.reload(!opts.keepFacets);
    },

    setParam(k, v, extra) {
      if (v === null || v === undefined || v === "") delete this.params[k]; else this.params[k] = String(v);
      // in extra: null removes a filter, undefined leaves it as it is (a chart bar's month must not wipe itself)
      if (extra) for (const [ek, ev] of Object.entries(extra)) { if (ev === null) delete this.params[ek]; else if (ev !== undefined) this.params[ek] = ev; }
      this.closeDrawer(this.el.rows);
      this.changed();
    },

    async deleteNow() {
      if (!(await Removal.confirm(this.s.filename))) return;
      try { await api(`/api/sessions/${this.sid}`, { method: "DELETE" }); } catch (e) { if (e.status !== 404) return toast(e.message, "error"); }
      toast(Removal.done());
      location.hash = "#/";
    },

    // ---------------------------------------------------------------- folders & sidebar
    async loadFolders() {
      try {
        const d = await api(`/api/sessions/${this.sid}/folders`);
        this.folders = d.folders;
        this.types = d.types || {};
        this.fmap = new Map(this.folders.map((f) => [f.id, f]));
      } catch (e) { toast(e.message, "error"); }
    },

    sideItem({ label, count, active, iconName, onclick, depth = 0, unread, title, root, key, damaged }) {
      const b = h("button", { class: "tree-item" + (active ? " active" : "") + (root ? " root-item" : ""), type: "button", onclick, title: title || label,
        "aria-current": active ? "true" : null, dataset: key ? { key } : null },
        depth ? h("span", { class: "twist", "aria-hidden": "true" }) : null,
        iconName ? icon(iconName) : null,
        h("span", { class: "label" }, label),
        damaged ? h("span", { class: "damaged", title: `${plural(damaged, "item")} in this folder could not be read` },
          h("span", { "aria-hidden": "true" }, "!"), h("span", { class: "sr-only" }, `, ${plural(damaged, "item")} could not be read`)) : null,
        unread ? h("span", { class: "unread", title: `${plural(unread, "unread item")} of ${num(count || 0)}` }, `${num(unread)} unread`)
          : count !== undefined && count !== null ? h("span", { class: "count", "aria-label": plural(count, "item") }, num(count)) : null);
      if (depth) b.style.paddingLeft = `${8 + depth * 14}px`;
      return b;
    },

    openDrawer(tab) {
      this.sideTab = tab;
      this.renderSide(this.lastFacets);
      if (!this.narrow()) return;
      this.el.side.classList.add("show");
      // While the panel covers the list, nothing behind it can be reached by keyboard or screen reader.
      this.el.main.inert = true;
      this.el.sideBtn.setAttribute("aria-expanded", "true");
      const t = this.el.sideTabs.querySelector('[aria-selected="true"]');
      if (t) t.focus();
    },

    /** Close the phone panel; focus goes to `focusTo` (the opener, the list), or stays put when null. */
    closeDrawer(focusTo) {
      if (!this.el.side || !this.el.side.classList.contains("show")) return;
      const wasInside = this.el.side.contains(document.activeElement);
      this.el.side.classList.remove("show");
      this.el.main.inert = false;
      this.el.sideBtn.setAttribute("aria-expanded", "false");
      if (focusTo && wasInside) focusTo.focus({ preventScroll: true });
    },

    renderSide(facets) {
      const p = this.params;
      const nActive = FILTER_KEYS.filter((k) => p[k]).length;
      const ids = ["folders", "filters"];
      const pick = (id) => { this.sideTab = id; this.renderSide(this.lastFacets); };
      const tab = (id, label, badge) => {
        const on = this.sideTab === id;
        return h("button", { class: "side-tab", type: "button", role: "tab", id: `side-tab-${id}`, "aria-selected": on ? "true" : "false",
          "aria-controls": "side-body", tabindex: on ? "0" : "-1", dataset: { key: `tab-${id}` }, onclick: () => pick(id),
          onkeydown: (e) => {
            // tabs: the arrow keys move between them, as people expect from tabs everywhere else
            if (e.key !== "ArrowLeft" && e.key !== "ArrowRight" && e.key !== "Home" && e.key !== "End") return;
            e.preventDefault();
            const i = ids.indexOf(id);
            const next = e.key === "Home" ? 0 : e.key === "End" ? ids.length - 1 : (i + (e.key === "ArrowRight" ? 1 : -1) + ids.length) % ids.length;
            pick(ids[next]);
            const n = this.el.sideTabs.querySelector(`#side-tab-${ids[next]}`);
            if (n) n.focus();
          } },
        label, badge ? h("span", { class: "badge" }, h("span", { "aria-hidden": "true" }, String(badge)), h("span", { class: "sr-only" }, `, ${badge} in use`)) : null);
      };
      keepFocus(this.el.sideTabs, () => this.el.sideTabs.replaceChildren(tab("folders", "Folders"), tab("filters", "Filters", nActive)));
      this.el.sideBody.id = "side-body";
      this.el.sideBody.setAttribute("aria-labelledby", `side-tab-${this.sideTab}`);
      const out = [h("button", { class: "btn small only-narrow", type: "button", dataset: { key: "back" }, onclick: () => this.closeDrawer(this.el.sideBtn) },
        icon("back"), "Back to the list")];
      if (this.sideTab === "filters") this.renderFilters(out, facets);
      else this.renderFolders(out);
      keepFocus(this.el.sideBody, () => this.el.sideBody.replaceChildren(...out),
        () => this.el.sideBody.querySelector(".tree-item.active, .facet-item, .toggle input, .tree-item"));
    },

    renderFolders(out) {
      const p = this.params;
      const allCount = Object.values(this.types).reduce((a, b) => a + b, 0);
      out.push(this.sideItem({ label: this.s.filename, count: allCount, iconName: "file", title: `${this.s.filename}: everything`, root: true, key: "f-root",
        active: !p.folder && !p.type, onclick: () => this.setParam("folder", null, { type: null, thread: null }) }));
      if (this.folders.length) {
        const kids = new Map();
        for (const f of this.folders) {
          const k = f.parent_id || 0;
          if (!kids.has(k)) kids.set(k, []);
          kids.get(k).push(f);
        }
        // Outlook order: the standard folders first, then everything else A to Z.
        const RANK = ["inbox", "drafts", "sent items", "sent", "sent mail", "deleted items", "trash", "outbox",
          "junk email", "junk e-mail", "spam", "archive"];
        const rank = (f) => { const i = RANK.indexOf((f.name || "").trim().toLowerCase()); return i < 0 ? RANK.length : i; };
        const byName = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
        for (const list of kids.values()) list.sort((a, b) => rank(a) - rank(b) || byName.compare(a.name || "", b.name || ""));
        const root = this.folders.find((f) => f.kind === "root");
        // Hide folders with nothing in them (Outlook keeps many hidden system folders), and skip
        // wrapper folders such as "Root - Mailbox" or "IPM_SUBTREE" so real folders sit at the top.
        const visible = (f) => this.showEmpty || (f.total || f.count || f.errors || 0) > 0 || String(p.folder || "") === String(f.id);
        const hiddenCount = this.folders.filter((f) => f !== root && !(f.total || f.count || f.errors)).length;
        const walk = (f, depth) => {
          if (!visible(f)) return;
          const children = (kids.get(f.id) || []).filter(visible);
          if (WRAPPER.test(f.name || "") && !f.count && !this.showEmpty) { for (const c of children) walk(c, depth); return; }
          const open = !this.collapsed.has(f.id);
          let count = f.total !== undefined && f.total !== null && children.length && !open ? f.total : f.count;
          if (!count && children.length) count = null; // a folder that only holds other folders
          const name = f.name || "(no name)";
          const item = this.sideItem({ label: name, count, unread: f.unread, depth: Math.max(depth, 1), damaged: f.errors || 0,
            title: f.errors ? `${readablePath(f.path) || name}: ${plural(f.errors, "item")} could not be read` : readablePath(f.path) || name,
            iconName: FOLDER_ICONS[f.kind] || "folder", active: String(p.folder || "") === String(f.id), key: `f-${f.id}`,
            onclick: () => this.setParam("folder", f.id, { type: null, thread: null }) });
          if (children.length) {
            // The arrow is a button of its own next to the folder (a button inside a button cannot be used by keyboard).
            const tw = h("button", { class: "twist-btn", type: "button", "aria-expanded": open ? "true" : "false", "aria-label": `Folders inside ${name}`,
              title: open ? "Hide the folders inside" : "Show the folders inside", dataset: { key: `tw-${f.id}` },
              onclick: () => { if (open) this.collapsed.add(f.id); else this.collapsed.delete(f.id); this.renderSide(this.lastFacets); } }, icon("chev"));
            tw.style.left = `${8 + Math.max(depth, 1) * 14}px`;
            out.push(h("div", { class: "tree-row" }, tw, item));
          } else out.push(item);
          if (open) for (const c of children) walk(c, depth + 1);
        };
        if (root) {
          if (root.count) walk(root, 1);
          else for (const c of kids.get(root.id) || []) walk(c, 1);
        } else for (const c of kids.get(0) || []) walk(c, 1);
        for (const f of this.folders) if (!this.fmap.has(f.parent_id) && f !== root && f.parent_id && !root) walk(f, 1);
        if (hiddenCount) {
          out.push(h("button", { class: "linkish facet-more", type: "button", dataset: { key: "more-empty" },
            onclick: () => { this.showEmpty = !this.showEmpty; this.renderSide(this.lastFacets); } },
          this.showEmpty ? "Hide empty folders" : `Show ${plural(hiddenCount, "empty folder")}`));
        }
      }
      // item types (only when the file holds more than one kind)
      const types = TYPE_VIEWS.filter(([key]) => key).map(([key, label, ic]) => [key, label, ic, TYPE_GROUPS[key].reduce((a, t) => a + (this.types[t] || 0), 0)])
        .filter((x) => x[3] > 0);
      if (types.length > 1) {
        out.push(h("div", { class: "side-label" }, "By type"));
        for (const [key, label, ic, count] of types) {
          out.push(this.sideItem({ label, count, iconName: ic, active: p.type === key && !p.folder, key: `type-${key}`,
            onclick: () => this.setParam("type", key, { folder: null, thread: null }) }));
        }
      }
    },

    renderFilters(out, facets) {
      const p = this.params;
      if (!facets) { out.push(h("p", { class: "muted small", role: "status" }, "Counting…")); return; }
      {
        out.push(h("div", { class: "side-label" }, "Show only"));
        const fl = facets.flags || {};
        const toggles = h("div", { class: "toggles" });
        const tog = (key, label, count, always) => {
          if (!always && !count && !p[key]) return;
          const cb = h("input", { type: "checkbox", checked: !!p[key], dataset: { key: `tog-${key}` }, onchange: () => this.setParam(key, cb.checked ? "1" : null) });
          toggles.append(h("label", { class: "toggle" }, cb, h("span", { class: "label" }, label), h("span", { class: "count" }, num(count))));
        };
        tog("has_att", "Has attachments", fl.has_att);
        tog("unread", "Unread", fl.unread);
        tog("flagged", "Flagged", fl.flagged);
        tog("important", "Marked important", fl.important);
        tog("hide_dups", "Hide duplicate copies", fl.duplicates);
        tog("recovered", "Recovered (deleted) items", fl.recovered);
        out.push(toggles);
        const after = h("input", { type: "date", value: p.after || "", "aria-label": "From date", dataset: { key: "date-after" }, onchange: () => this.setParam("after", after.value) });
        const beforeVal = p.before ? addDays(p.before, -1) : "";
        const before = h("input", { type: "date", value: beforeVal, "aria-label": "To date", dataset: { key: "date-before" }, onchange: () => this.setParam("before", before.value ? addDays(before.value, 1) : "") });
        out.push(h("div", { class: "side-label" }, "Dates"));
        out.push(h("div", { class: "dates" }, h("span", { class: "muted" }, "From"), after, h("span", { class: "muted" }, "To"), before));

        this.facetGroup(out, "Year", "year", (facets.years || []).map(([y, n]) => [y, y, n]));
        this.facetGroup(out, "From", "sender", (facets.senders || []).map((x) => [x.email, x.name || x.email, x.count, x.email]));
        this.facetGroup(out, "Sender's organisation", "domain", (facets.domains || []).map(([d, n]) => [d, d, n]));
        this.facetGroup(out, "Attachment type", "att_kind", (facets.att_kinds || []).map(([k, n]) => [k, KIND_LABELS[k] || k, n]));
        this.facetGroup(out, "Topic (automatic)", "topic", (facets.topics || []).map(([k, n]) => [k, k, n]));
        this.facetGroup(out, "Kind of message", "tag", (facets.tags || []).map(([k, n]) => [k, TAG_LABELS[k] || k, n]));
        this.facetGroup(out, "Outlook categories", "category", (facets.categories || []).map(([k, n]) => [k, k, n]));
        this.facetGroup(out, "Direction", "direction", Object.entries(facets.direction || {}).map(([k, n]) => [k, DIRECTION_LABELS[k] || k, n]));
        if (FILTER_KEYS.some((k) => p[k])) {
          out.push(h("button", { class: "btn small clear-filters", type: "button", dataset: { key: "clear-filters" }, onclick: () => {
            for (const k of FILTER_KEYS) delete p[k];
            this.changed();
          } }, "Clear all filters"));
        }
      }
    },

    facetGroup(out, title, key, rows) {
      const p = this.params;
      if (!rows.length && !p[key]) return;
      out.push(h("div", { class: "side-label" }, title));
      const all = this.showAllFacets.has(key);
      const limit = all ? rows.length : 6;
      let shown = rows.slice(0, limit);
      if (p[key] && !shown.some((r) => String(r[0]) === p[key])) shown = [[p[key], p[key], null], ...shown];
      for (const [value, label, count, tip] of shown) {
        const active = String(p[key] || "") === String(value);
        out.push(h("button", { class: "facet-item" + (active ? " active" : ""), type: "button", title: tip || label, "aria-pressed": active ? "true" : "false",
          dataset: { key: `fac-${key}-${value}` }, onclick: () => this.setParam(key, active ? null : value) },
        h("span", { class: "label" }, label), count !== null ? h("span", { class: "count" }, num(count)) : null));
      }
      if (rows.length > 6) {
        out.push(h("button", { class: "linkish facet-more", type: "button", dataset: { key: `more-${key}` },
          onclick: () => { if (all) this.showAllFacets.delete(key); else this.showAllFacets.add(key); this.renderSide(this.lastFacets); } },
        all ? "Show fewer" : `Show all ${rows.length}`));
      }
    },

    // ---------------------------------------------------------------- list
    query(extra) {
      const qs = new URLSearchParams();
      for (const k of PARAM_KEYS) if (this.params[k]) qs.set(k, this.params[k]);
      for (const [k, v] of Object.entries(zoneParams())) qs.set(k, v);
      if (extra) for (const [k, v] of Object.entries(extra)) qs.set(k, v);
      return qs.toString();
    },

    async reload(withFacets) {
      const kept = withFacets === false && this.facetSeq === this.seq;   // only the order changed: same counts
      const seq = ++this.seq;
      if (kept) this.facetSeq = seq;
      this.items = [];
      this.el.total.textContent = this.params.q ? "Searching…" : "Loading…";
      this.renderChips();
      const listP = api(`/api/sessions/${this.sid}/items?${this.query({ offset: 0, limit: 100 })}`);
      const facetP = withFacets !== false ? api(`/api/sessions/${this.sid}/facets?${this.query()}`).catch(() => null) : null;
      let data;
      try { data = await listP; } catch (e) {
        if (seq !== this.seq) return;
        this.el.total.textContent = "";
        this.el.rows.replaceChildren(h("div", { class: "list-empty" }, h("b", null, "Something went wrong"), e.message));
        return;
      }
      if (seq !== this.seq) return;
      this.items = data.items;
      this.total = data.total;
      this.fillSort(data.sort);
      this.currentSort = data.sort;
      this.renderTotal();
      this.renderRows(true);
      if (facetP) {
        const f = await facetP;
        if (seq !== this.seq) return;
        this.lastFacets = f;
        this.facetSeq = seq;
        this.renderTotal();
        this.renderSide(f);
      } else if (!this.el.sideBody.childElementCount) this.renderSide(this.lastFacets);
    },

    async loadMore() {
      if (this.loadingMore || this.items.length >= this.total) return;
      this.loadingMore = true;
      const seq = this.seq;
      try {
        const data = await api(`/api/sessions/${this.sid}/items?${this.query({ offset: this.items.length, limit: 100 })}`);
        if (seq !== this.seq) return;
        this.items.push(...data.items);
        this.renderRows(false, data.items);
        this.renderTotal();
      } catch (e) { toast(e.message, "error"); } finally { this.loadingMore = false; }
    },

    fillSort(current) {
      const opts = SORT_LABELS.filter(([k]) => k !== "relevance" || this.params.q);
      this.el.sort.replaceChildren(...opts.map(([k, label]) => h("option", { value: k, selected: k === current }, label)));
    },

    renderTotal() {
      const n = this.total;
      const shown = this.items.length;
      const what = this.params.q ? "result" : this.params.type === "calendar" ? "calendar item" : this.params.type === "contacts" ? "contact"
        : this.params.type === "tasks" ? "task" : this.params.type === "mail" ? "email" : "item";
      const [kinds, whole] = this.totalKinds(n);
      this.el.total.textContent = plural(n, what) + kinds;
      this.el.total.title = whole;
      this.el.total.style.whiteSpace = kinds && this.narrow() ? "normal" : "";    // on a phone it may take two lines
      // breadcrumb: file > folder path (or the chosen view)
      const parts = [];
      const f = this.params.folder && this.fmap.get(Number(this.params.folder));
      if (f) {
        const chain = [];
        let cur = f;
        while (cur && cur.kind !== "root") { chain.unshift(cur.name); cur = this.fmap.get(cur.parent_id); }
        parts.push(...chain);
      } else if (this.params.type) parts.push((TYPE_VIEWS.find((t) => t[0] === this.params.type) || [0, ""])[1]);
      if (!parts.length) parts.push(this.params.thread ? "Conversation" : "All items");
      if (this.params.q) parts.push(`Search results`);
      const nodes = [];
      parts.forEach((x, i) => {
        if (i) nodes.push(h("span", { class: "sep", "aria-hidden": "true" }, "›"));
        nodes.push(h("span", { class: i === parts.length - 1 ? "last" : "part" }, x));
      });
      this.el.crumb.replaceChildren(...nodes);
      this.el.crumb.title = parts.join(" › ");
    },

    /** What a total is made of, once the counts for the same filters are in, so it reads beside the Ask's "N
     *  emails" (emails only, no copies): [" (146 emails; 3 duplicate copies)", the whole of it for the tooltip]. */
    totalKinds(n) {
      const f = this.facetSeq === this.seq ? this.lastFacets : null;
      if (!f || !n || f.total !== n) return ["", ""];
      const names = { mail: "email", calendar: "calendar item", contacts: "contact", tasks: "task", notes: "note", other: "other item" };
      const kinds = Object.keys(TYPE_GROUPS).map((g) => [g, TYPE_GROUPS[g].reduce((a, t) => a + ((f.types || {})[t] || 0), 0)])
        .filter(([, c]) => c > 0);
      const mail = kinds.length > 1 ? kinds.find(([g]) => g === "mail") : null;
      const dups = (f.flags || {}).duplicates || 0;
      const copies = dups && !this.params.hide_dups ? plural(dups, "duplicate copy", "duplicate copies") : "";
      const shown = [mail ? plural(mail[1], "email") : "", copies].filter(Boolean);
      if (!shown.length) return ["", ""];
      const whole = (kinds.length > 1 ? kinds.map(([g, c]) => plural(c, names[g])).join(", ") + ". " : "")
        + (copies ? `${copies} of another item: Hide duplicate copies (under Filters) leaves them out.` : "");
      return [` (${shown.join("; ")})`, whole.trim()];
    },

    renderChips() {
      const p = this.params;
      const chips = [];
      const chip = (label, keys) => chips.push(h("span", { class: "chip" }, h("span", { title: label }, label),
        h("button", { type: "button", "aria-label": `Remove filter: ${label}`, title: "Remove this filter", dataset: { key: `chip-${keys.join("-")}` }, onclick: () => {
          for (const k of keys) delete p[k];
          if (keys.includes("q")) this.el.search.value = "";
          if (keys.includes("q") && p.sort === "relevance") delete p.sort;
          this.changed();
        } }, "×")));
      if (p.q) chip(`Search: ${p.q}`, ["q"]);

      if (p.thread) chip("One conversation", ["thread"]);
      if (p.sender) chip(`From: ${p.sender}`, ["sender"]);
      if (p.domain) chip(`Organisation: ${p.domain}`, ["domain"]);
      if (p.year) chip(`Year: ${p.year}`, ["year"]);
      if (p.month) chip(`Month: ${fmtMonth(p.month)}`, ["month"]);
      if (p.after) chip(`From ${fmtDate(p.after + "T00:00:00")}`, ["after"]);
      if (p.before) chip(`To ${fmtDate(addDays(p.before, -1) + "T00:00:00")}`, ["before"]);
      if (p.has_att) chip("Has attachments", ["has_att"]);
      if (p.att_kind) chip(`Attachment: ${KIND_LABELS[p.att_kind] || p.att_kind}`, ["att_kind"]);
      if (p.unread) chip("Unread", ["unread"]);
      if (p.flagged) chip("Flagged", ["flagged"]);
      if (p.important) chip("Important", ["important"]);
      if (p.recovered) chip("Recovered items", ["recovered"]);
      if (p.damaged) chip("Damaged items", ["damaged"]);
      if (p.hide_dups) chip("Duplicates hidden", ["hide_dups"]);
      if (p.direction) chip(DIRECTION_LABELS[p.direction] || p.direction, ["direction"]);
      if (p.tag) chip(TAG_LABELS[p.tag] || p.tag, ["tag"]);
      if (p.topic) chip(`Topic: ${p.topic}`, ["topic"]);
      if (p.category) chip(`Category: ${p.category}`, ["category"]);
      if (chips.length > 1) {
        chips.push(h("button", { class: "linkish small", type: "button", dataset: { key: "chip-clear" }, onclick: () => {
          const sort = p.sort;
          this.params = sort && sort !== "relevance" ? { sort } : {};
          this.el.search.value = "";
          this.changed();
        } }, "Clear all"));
      }
      const box = this.el.chips;
      const hadFocus = box.contains(document.activeElement);
      keepFocus(box, () => { box.replaceChildren(...chips); box.hidden = !chips.length; },
        () => box.querySelector("button") || this.el.search);
      if (hadFocus && !chips.length) this.el.search.focus({ preventScroll: true });
    },

    renderRows(reset, added) {
      const rows = this.el.rows;
      if (reset && !this.items.length) {
        this.tbody = null;
        rows.scrollTop = 0;
        rows.removeAttribute("role");
        const p = this.params;
        const filtered = Object.keys(p).some((k) => !["sort", "folder", "type"].includes(k));
        const TYPE_WORDS = { mail: "emails", calendar: "calendar items", contacts: "contacts", tasks: "tasks", notes: "notes", other: "other items" };
        let title, hint = "";
        if (filtered) { title = "Nothing matches"; hint = "Try fewer words, or remove a filter above."; }
        else if (this.partial) { title = "Nothing read here yet"; hint = "Items appear here as the file is read."; }
        else if (p.folder && (this.fmap.get(Number(p.folder)) || {}).errors) {
          title = "The items in this folder could not be read";
          hint = "They are damaged inside the file. Everything that could be read is in the other folders.";
        } else if (p.folder) title = "This folder is empty";
        else if (p.type) title = `This file has no ${TYPE_WORDS[p.type] || "items of this kind"}`;
        else { title = "This file has no emails or other items"; hint = "It may be a new or empty Outlook file."; }
        rows.replaceChildren(h("div", { class: "list-empty", role: "status" }, h("b", null, title), hint));
        return;
      }
      if (this.tableMode()) { rows.removeAttribute("role"); return this.renderTable(reset, added); }
      this.tbody = null;
      // Cards: one list, one Tab stop (the chosen item); the arrow keys move inside it.
      rows.setAttribute("role", "listbox");
      if (reset) {
        rows.scrollTop = 0;
        keepFocus(rows, () => rows.replaceChildren(...this.items.map((it) => this.row(it))), () => rows);
      } else {
        const foot = rows.querySelector(".list-foot");
        if (foot) foot.remove();
        rows.append(...added.map((it) => this.row(it)));
      }
      if (this.items.length < this.total) rows.append(h("div", { class: "list-foot", role: "presentation" }, "Loading more…"));
      else if (this.total > 100) rows.append(h("div", { class: "list-foot", role: "presentation" }, `End of the list · ${plural(this.total, "item")}`));
      this.ensureTabStop();
    },

    /** Exactly one item of the list can be reached with Tab: the chosen one, or else the first. */
    ensureTabStop() {
      const all = this.el.rows.querySelectorAll("[data-id]");
      if (!all.length) return;
      let stop = null;
      for (const r of all) { if (r.tabIndex === 0) { if (stop) r.tabIndex = -1; else stop = r; } }
      if (!stop) all[0].tabIndex = 0;
    },

    tableColumns() {
      const n = { key: "n", label: "#", cls: "c-n" };
      const ic = { key: "icons", label: "", cls: "c-ic", sort: "attachments", title: "Sort by number of attachments" };
      const t = this.params.type;
      if (t === "calendar") return [n, ic, { key: "subject", label: "Subject", sort: "subject", cls: "c-subj" },
        { key: "start", label: "Starts", sort: "date", cls: "c-date" }, { key: "end", label: "Ends", cls: "c-date c-end" },
        { key: "location", label: "Where", cls: "c-loc" }, { key: "organizer", label: "Organiser", cls: "c-org" }];
      if (t === "contacts") return [n, { key: "name", label: "Name", sort: "subject", cls: "c-from" },
        { key: "company", label: "Company", cls: "c-to" }, { key: "job", label: "Job title", cls: "c-to" },
        { key: "email", label: "Email", cls: "c-subj" }];
      if (t === "tasks") return [n, ic, { key: "subject", label: "Subject", sort: "subject", cls: "c-subj" },
        { key: "due", label: "Due", cls: "c-date" }, { key: "status", label: "Status", cls: "c-to" }];
      return [n, ic, { key: "from", label: "From", sort: "sender", cls: "c-from" }, { key: "subject", label: "Subject", sort: "subject", cls: "c-subj" },
        { key: "to", label: "To", cls: "c-to" }, { key: "cc", label: "Cc", cls: "c-cc" },
        { key: "date", label: "Date", sort: "date", cls: "c-date" }, { key: "size", label: "Size", sort: "largest", cls: "c-size" }];
    },

    renderTable(reset, added) {
      const rows = this.el.rows;
      if (reset || !this.tbody || !this.tbody.isConnected) {
        if (reset) rows.scrollTop = 0;
        const cols = this.tableColumns();
        this.cols = cols;
        const sort = this.currentSort || "newest";
        const head = h("tr", null, cols.map((c) => {
          let active = false, arrow = "";
          // A to Z sorts go up; newest, largest and most go down.
          if (c.sort === "date") { active = sort === "newest" || sort === "oldest"; arrow = sort === "oldest" ? "▲" : "▼"; }
          else if (c.sort) { active = sort === c.sort; arrow = c.sort === "sender" || c.sort === "subject" ? "▲" : "▼"; }
          const what = c.key === "icons" ? [icon("clip"), h("span", { class: "sr-only" }, "Attachments")]
            : c.key === "n" ? [h("span", { "aria-hidden": "true" }, "#"), h("span", { class: "sr-only" }, "Number")] : [c.label];
          const th = h("th", { class: `${c.cls}${c.sort ? " sortable" : ""}${active ? " sorted" : ""}`, scope: "col",
            "aria-sort": active ? (arrow === "▲" ? "ascending" : "descending") : null });
          if (c.sort) {
            const go = () => {
              let next = c.sort;
              if (c.sort === "date") next = sort === "newest" ? "oldest" : "newest";
              this.params.sort = next;
              this.changed({ keepFacets: true });
            };
            th.append(h("button", { class: "th-btn", type: "button", onclick: go, dataset: { key: `sort-${c.key}` },
              title: c.title || (c.sort === "date" && active ? (sort === "newest" ? "Show the oldest first" : "Show the newest first") : `Sort by ${(c.label || "attachments").toLowerCase()}`) },
            what, active ? h("span", { class: "arrow", "aria-hidden": "true" }, arrow) : null));
          } else th.append(...what);
          return th;
        }));
        this.tbody = h("tbody");
        this.tbody.append(...this.items.map((it, i) => this.trow(it, i)));
        keepFocus(rows, () => rows.replaceChildren(h("table", { class: "grid", "aria-label": "Items", "aria-rowcount": String(this.total + 1) },
          h("thead", null, head), this.tbody)), () => rows);
      } else {
        const start = this.items.length - added.length;
        this.tbody.append(...added.map((it, i) => this.trow(it, start + i)));
      }
      const foot = rows.querySelector(".list-foot");
      if (foot) foot.remove();
      if (this.items.length < this.total) rows.append(h("div", { class: "list-foot" }, "Loading more…"));
      this.ensureTabStop();
    },

    trow(it, index) {
      const t = it.item_type;
      const unread = !it.is_read && (t === "mail" || t === "post" || t === "report");
      const det = it.contact || {};
      const td = (cls, ...kids) => h("td", { class: cls }, ...kids);
      const chosen = it.id === this.selected;
      const tr = h("tr", { class: "trow" + (unread ? " unread" : "") + (chosen ? " active" : ""), tabindex: chosen ? "0" : "-1",
        "aria-current": chosen ? "true" : null, "aria-rowindex": String(index + 2), dataset: { id: it.id, key: `row-${it.id}` },
        onclick: () => this.select(it.id), onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); this.select(it.id); } } });
      for (const c of this.cols) {
        switch (c.key) {
          case "n": tr.append(td(c.cls, num(index + 1))); break;
          case "icons": {
            // pictures for the eye, the same facts in words for screen readers
            const cell = td(c.cls);
            cell.append(icon(ITEM_ICONS[t] || (unread ? "mail" : "mailOpen")));
            if (it.att_count) cell.append(icon("clip"));
            if (it.is_flagged) cell.append(icon("flag", "flag"));
            if (it.crypto) cell.append(icon("lock"));
            if (it.importance === 2) cell.append(h("span", { class: "imp", title: "Important", "aria-hidden": "true" }, "!"));
            const said = this.statusWords(it, unread);
            if (said) cell.append(h("span", { class: "sr-only" }, said));
            tr.append(cell);
            break;
          }
          case "from": {
            const who = it.direction === "sent" ? "Me" : (it.sender_name || it.sender_email || "");
            tr.append(td(c.cls, h("span", { title: it.sender_email || who }, t === "contact" ? (it.subject || "") : who)));
            break;
          }
          case "subject": {
            const cell = td(c.cls, h("div", { class: "s" }, it.subject || "(no subject)"));
            if (it.snip) cell.append(h("div", { class: "snip" }, snippetNodes(it.snip)));
            const pills = [];
            if (it.dup_of) pills.push(h("span", { class: "pill" }, "Duplicate"));
            if (it.provenance === "orphan") pills.push(h("span", { class: "pill warn" }, "Recovered"));
            if (it.parent_item_id) pills.push(h("span", { class: "pill blue" }, "Inside another email"));
            if (pills.length) cell.append(h("div", { class: "pills" }, pills));
            if (it.thread_size > 1) cell.title = `${it.thread_size} messages in this conversation`;
            tr.append(cell);
            break;
          }
          case "to": tr.append(td(c.cls, h("span", { title: it.to_text || "" }, it.to_text || ""))); break;
          case "cc": tr.append(td(c.cls, h("span", { title: it.cc_text || "" }, it.cc_text || ""))); break;
          case "date": tr.append(td(c.cls, fmtDateTime(it.date))); break;
          case "size": tr.append(td(c.cls, size(it.size))); break;
          case "start": tr.append(td(c.cls, it.all_day ? fmtDay(it.start_at) : fmtDateTime(it.start_at || it.date))); break;
          case "end": tr.append(td(c.cls, it.all_day ? (parseDate(it.end_at) - parseDate(it.start_at) > 86400000
            ? `${fmtDay(new Date(parseDate(it.end_at).getTime() - 86400000).toISOString())} (all day)` : "all day") : fmtDateTime(it.end_at))); break;
          case "location": tr.append(td(c.cls, it.location || "")); break;
          case "organizer": tr.append(td(c.cls, it.sender_name || it.sender_email || "")); break;
          case "name": tr.append(td(c.cls, it.subject || it.sender_name || "(no name)")); break;
          case "company": tr.append(td(c.cls, det.company || "")); break;
          case "job": tr.append(td(c.cls, det.job_title || "")); break;
          case "email": tr.append(td(c.cls, det.emails ? [].concat(det.emails).join("; ") : "")); break;
          case "due": tr.append(td(c.cls, it.task && it.task.due ? fmtDay(it.task.due) : "")); break;
          case "status": tr.append(td(c.cls, (it.task && it.task.status) || "")); break;
          default: tr.append(td(c.cls, ""));
        }
      }
      return tr;
    },

    statusWords(it, unread) {
      const w = [];
      if (unread) w.push("Unread");
      if (it.att_count) w.push(plural(it.att_count, "attachment"));
      if (it.is_flagged) w.push("Flagged");
      if (it.importance === 2) w.push("Important");
      if (it.crypto) w.push("Encrypted or signed");
      return w.join(", ");
    },

    row(it) {
      const t = it.item_type;
      let who, when, subj, prev;
      if (t === "appointment" || t === "meeting") {
        who = it.subject || "(no title)";
        when = it.all_day ? fmtDay(it.start_at) : fmtDate(it.start_at || it.date);
        // the day is already on the right, so this line says the time (or "All day") and the place
        const a = parseDate(it.start_at), b = parseDate(it.end_at);
        const span = it.all_day
          ? (a && b && b - a > 86400000 ? `All day, until ${fmtDay(new Date(b.getTime() - 86400000).toISOString())}` : "All day")
          : a ? [dTime.format(a), b ? dTime.format(b) : ""].filter(Boolean).join(" – ") : "";
        subj = [span, it.location].filter(Boolean).join(" · ");
      } else if (t === "contact" || t === "distlist") {
        who = it.subject || it.sender_name || "(no name)";
        when = "";
        const c = it.contact || {};
        subj = [c.job_title, c.company].filter(Boolean).join(", ") || (c.emails ? [].concat(c.emails).join(", ") : "");
      } else if (t === "task") {
        who = it.subject || "(no title)";
        const tk = it.task || {};
        when = tk.due ? `Due ${fmtDay(tk.due)}` : fmtDate(it.date);
        subj = tk.status || "";
      } else {
        who = it.direction === "sent" && it.to_text ? `To: ${it.to_text}` : (it.sender_name || it.sender_email || "(unknown sender)");
        when = fmtDate(it.date);
        subj = it.subject || "(no subject)";
      }
      prev = it.snip ? snippetNodes(it.snip) : (it.preview || "");
      const icons = h("span", { class: "icons" });
      if (ITEM_ICONS[t] && t !== "appointment" && t !== "meeting") icons.append(icon(ITEM_ICONS[t]));
      if (t === "meeting") icons.append(icon("calendar"));
      if (it.importance === 2) icons.append(h("span", { class: "imp", title: "Important", "aria-hidden": "true" }, "!"));
      if (it.is_flagged) icons.append(icon("flag", "flag"));
      if (it.crypto) icons.append(icon("lock"));
      if (it.att_count) { const s = h("span", { title: plural(it.att_count, "attachment") }); s.append(icon("clip")); icons.append(s); }
      const pills = [];
      if (it.thread_size > 1) pills.push(h("span", { class: "pill" }, `${it.thread_size} in conversation`));
      if (it.dup_of) pills.push(h("span", { class: "pill" }, "Duplicate"));
      if (it.provenance === "orphan") pills.push(h("span", { class: "pill warn" }, "Recovered"));
      if (it.parent_item_id) pills.push(h("span", { class: "pill blue" }, "Inside another email"));
      for (const tag of (it.tags || []).slice(0, 2)) if (TAG_LABELS[tag]) pills.push(h("span", { class: "pill" }, TAG_LABELS[tag]));
      const unread = !it.is_read && (t === "mail" || t === "post" || t === "report");
      const chosen = it.id === this.selected;
      const said = this.statusWords(it, unread);
      const row = h("div", {
        class: "row" + (unread ? " unread" : "") + (chosen ? " active" : ""), role: "option", tabindex: chosen ? "0" : "-1",
        "aria-selected": chosen ? "true" : "false", dataset: { id: it.id, key: `row-${it.id}` },
        onclick: () => this.select(it.id),
        onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); this.select(it.id); } },
      },
      said ? h("span", { class: "sr-only" }, `${said}. `) : null,
      h("div", { class: "who" }, who), h("div", { class: "when" }, when),
      h("div", { class: "subj" }, subj), icons,
      prev && (typeof prev === "string" ? prev.trim() : prev.length) ? h("div", { class: "prev" }, prev) : null,
      pills.length ? h("div", { class: "meta" }, pills) : null);
      return row;
    },

    // ---------------------------------------------------------------- reading pane
    emptyReader() {
      this.el.read.replaceChildren(h("div", { class: "read-empty" }, icon("mail"), h("p", null, "Choose an item in the list to read it."),
        h("p", { class: "small" }, "Tip: use the ↑ and ↓ keys to move through the list, and / to search.")));
    },

    async select(id, { keepHash } = {}) {
      this.selected = id;
      const mark = (r, on) => {
        r.classList.toggle("active", on);
        r.tabIndex = on ? 0 : -1;
        if (r.tagName === "TR") { if (on) r.setAttribute("aria-current", "true"); else r.removeAttribute("aria-current"); }
        else r.setAttribute("aria-selected", on ? "true" : "false");
      };
      for (const r of this.el.rows.querySelectorAll('[data-id].active, [data-id][tabindex="0"]')) mark(r, false);
      const row = this.el.rows.querySelector(`[data-id="${id}"]`);
      if (row) {
        mark(row, true);
        if (row.classList.contains("unread")) {
          row.classList.remove("unread");
          const said = row.querySelector(".sr-only");
          if (said) said.textContent = said.textContent.replace(/^Unread(, |\. )?/, "");
        }
      } else this.ensureTabStop();
      // On phones the message replaces the list, so the reader's heading takes the focus.
      this.focusReader = this.narrow();
      if (!keepHash) this.writeHash(this.narrow() && !this.el.root.classList.contains("reading") && !this.readStep());
      this.el.root.classList.add("reading");
      const seq = ++this.readSeq || (this.readSeq = 1);
      let d;
      try { d = await api(`/api/sessions/${this.sid}/items/${id}`); } catch (e) {
        if (seq !== this.readSeq) return;
        this.el.read.replaceChildren(h("div", { class: "read-empty" }, h("p", null, e.message)));
        return;
      }
      if (seq !== this.readSeq) return;
      this.detail = d;
      this.renderReader(d);
      if (this.focusReader) {
        this.focusReader = false;
        const h2 = this.el.read.querySelector(".read-subject");
        if (h2) h2.focus({ preventScroll: true });
      }
    },

    backToList(fromHistory = false) {
      // The email was opened as its own step in the history (phones): going back is that step back.
      if (!fromHistory && this.readStep()) { history.back(); return; }
      if (!this.el.root.classList.contains("reading")) return;
      this.el.root.classList.remove("reading");
      const r = this.el.rows.querySelector(`[data-id="${this.selected}"]`) || this.el.rows.querySelector("[data-id]");
      if (r) { r.scrollIntoView({ block: "nearest" }); r.focus({ preventScroll: true }); } else this.el.rows.focus();
    },

    renderReader(d) {
      const base = `/api/sessions/${this.sid}`;
      const t = d.item_type;
      const ext = t === "appointment" ? ".ics" : t === "contact" ? ".vcf" : ".eml";
      const save = ext === ".ics" ? ["Save to calendar", "Save as a calendar file (.ics) that Outlook, Google Calendar and Apple Calendar can open"]
        : ext === ".vcf" ? ["Save contact card", "Save as a contact card (.vcf) that Outlook and phones can open"]
          : ["mail", "post", "report", "meeting"].includes(t) ? ["Save email", "Save as an email file (.eml) that opens in Outlook"]
            : ["Save item", "Save as a file (.eml) that opens in Outlook"];
      const tools = h("div", { class: "read-tools" },
        h("button", { class: "btn small only-narrow", type: "button", onclick: () => this.backToList() }, icon("back"), "Back to the list"),
        d.thread && d.thread.length > 1 && d.thread_key ? h("button", { class: "btn small", type: "button", title: "Show every message of this conversation in the list",
          onclick: () => this.setParam("thread", d.thread_key, { q: null, folder: null, type: null }) }, icon("thread"), "Conversation") : null,
        h("a", { class: "btn small", href: `${base}/items/${d.id}/print`, target: "_blank", rel: "noopener", title: "Open a printable page. Choose “Save as PDF” in the print window to keep a PDF." },
          icon("print"), "Print / PDF"),
        h("a", { class: "btn small", href: `${base}/items/${d.id}/download`, download: "", title: save[1] }, icon("download"), save[0]));

      const hdr = h("dl", { class: "hdr" });
      const row = (label, ...value) => { if (value.some((v) => v && (typeof v !== "string" || v.trim()))) hdr.append(h("dt", null, label), h("dd", null, value)); };
      const person = (name, email) => {
        const real = email && email.includes("@") ? email : "";
        return name && real && name.toLowerCase() !== real.toLowerCase() && !name.includes("@")
          ? [name, " ", h("span", { class: "addr" }, `<${real}>`)] : [name || real || ""];
      };

      if (t === "contact" || t === "distlist") {
        // a contact's own details are in the details table; a contact group lists its members here
        const members = (d.recipients || []).filter((x) => x.kind === "member");
        if (members.length) {
          const dd = [];
          members.forEach((x, i) => { if (i) dd.push("; "); dd.push(...person(x.name, x.email)); });
          row(`Members (${num(members.length)})`, ...dd);
        }
      } else {
        row("From", ...(d.sender_name || d.sender_email ? person(d.sender_name, d.sender_email) : [""]));
        for (const [kind, label] of [["to", "To"], ["cc", "Cc"], ["bcc", "Bcc"]]) {
          const list = d.recipients.filter((r) => r.kind === kind);
          if (!list.length) continue;
          const dd = [];
          const max = 8;
          list.slice(0, max).forEach((r, i) => { if (i) dd.push("; "); dd.push(...person(r.name, r.email)); });
          if (list.length > max) {
            const more = h("button", { class: "linkish", type: "button", onclick: () => {
              const rest = [];
              list.slice(max).forEach((r) => { rest.push("; "); rest.push(...person(r.name, r.email)); });
              more.replaceWith(...rest.map((x) => (x instanceof Node ? x : document.createTextNode(x))));
            } }, ` and ${list.length - max} more`);
            dd.push(more);
          }
          row(label, ...dd);
        }
      }
      if (t === "appointment" || t === "meeting") {
        const when = d.all_day ? `${fmtDaySpan(d.start_at, d.end_at, true)} (all day)` : `${fmtDateLong(d.start_at)}${d.end_at ? " – " + fmtDateLong(d.end_at) : ""}`;
        row("When", d.start_at ? when : "");
        row("Where", d.location || "");
        row("Repeats", d.recurrence || "");
      } else if (t === "task") row("Repeats", d.recurrence || "");
      if (t !== "contact" && t !== "distlist") row("Date", fmtDateLong(d.sent_at || d.received_at || d.date));
      row("Folder", readablePath(d.folder));

      const notices = [];
      if (d.details && d.details.note) notices.push(h("div", { class: "notice warn" }, icon("info"), h("span", null, d.details.note)));
      if (d.crypto_note) notices.push(h("div", { class: "notice warn" }, icon("lock"), h("span", null, d.crypto_note)));
      if (d.remote_images) notices.push(h("div", { class: "notice info" },
        `${plural(d.remote_images, "picture")} from the internet ${d.remote_images === 1 ? "was" : "were"} not loaded, to protect your privacy. Pictures included in the email are shown.`));
      if (d.provenance === "orphan") notices.push(h("div", { class: "notice warn" }, "Recovered item: this was found in the file's leftover space. It was probably deleted in Outlook."));
      if (d.duplicate_of) notices.push(h("div", { class: "notice info" }, "This is a duplicate copy of another email in this file. ",
        h("button", { class: "linkish", type: "button", onclick: () => this.select(d.duplicate_of) }, "Open the first copy")));
      if (d.parent) notices.push(h("div", { class: "notice info" }, "This email was attached to another email: ",
        h("button", { class: "linkish", type: "button", onclick: () => this.select(d.parent.id) }, d.parent.subject || "(no subject)")));

      const pills = [];
      if (d.importance === 2) pills.push(h("span", { class: "pill red" }, "Important"));
      if (d.is_flagged) pills.push(h("span", { class: "pill warn" }, "Flagged"));
      for (const c of d.categories || []) pills.push(h("span", { class: "pill blue" }, c));
      for (const x of d.topics || []) pills.push(h("span", { class: "pill" }, x));
      for (const x of d.tags || []) if (TAG_LABELS[x]) pills.push(h("span", { class: "pill" }, TAG_LABELS[x]));

      // details table (contacts, tasks, meetings, lists)
      let table = null;
      const det = d.details || {};
      const detRows = Object.entries(det).filter(([k, v]) => k !== "note" && v !== null && v !== "" && !(Array.isArray(v) && !v.length)
        && !/x500|legacy_dn|entry_id/i.test(k) && !/^\/o=/i.test(String(v)));
      if (detRows.length) {
        table = h("table", { class: "details-table" });
        for (const [k, v] of detRows) {
          let val = v;
          if (k === "changed_occurrences" && Array.isArray(v)) {
            // one changed date per line
            const td = h("td");
            v.forEach((x, i) => { if (i) td.append(h("br")); td.append(String(x)); });
            table.append(h("tr", null, h("th", null, DETAIL_LABELS[k]), td));
            continue;
          }
          if ((k === "percent" || k === "percent_complete") && typeof v === "number") val = `${v}%`;
          else if (Array.isArray(v)) val = v.map((x) => (typeof x === "object" && x ? [x.name, x.email].filter(Boolean).join(" ") : x)).join("; ");
          else if (typeof v === "object") val = Object.entries(v).map(([a, b]) => `${a}: ${b}`).join("; ");
          else if (typeof v === "boolean") val = v ? "Yes" : "No";
          else if (/^\d{4}-\d{2}-\d{2}T/.test(String(v))) val = DATE_ONLY_KEYS.has(k) ? fmtDayLong(v) : fmtDateLong(v);
          table.append(h("tr", null, h("th", null, DETAIL_LABELS[k] || capitalise(k.replace(/_/g, " "))), h("td", null, String(val))));
        }
      }

      // attachments
      const atts = d.attachments.filter((a) => !a.inline || !d.has_body);
      let attBox = null;
      if (atts.length) {
        const list = h("div", { class: "atts", role: "list", "aria-label": "Attachments" });
        const saveable = atts.filter((a) => a.available || a.embedded_item_id).length;
        attBox = h("section", { class: "att-box", "aria-label": "Attachments" },
          h("div", { class: "att-head" },
            h("span", null, plural(atts.length, "attachment")),
            saveable > 1 ? h("a", { class: "btn small", href: `${base}/items/${d.id}/attachments.zip`, download: "",
              title: "Download every attachment in one .zip file" }, icon("download"), "Download all") : null),
          list);
        for (const a of atts) {
          const kindIcon = a.kind === "image" ? "image" : a.embedded_item_id ? "mail" : "file";
          const acts = h("span", { class: "acts" });
          if (a.embedded_item_id) {
            acts.append(h("button", { class: "btn small", type: "button", onclick: () => this.select(a.embedded_item_id) }, "Open"));
            acts.append(h("a", { class: "btn small ghost", href: `${base}/items/${a.embedded_item_id}/download`, download: "",
              title: "Download this email (.eml, opens in Outlook)", "aria-label": `Download ${a.filename || "attached email"}` }, icon("download")));
          } else if (a.available) {
            if (a.previewable) acts.append(h("a", { class: "btn small ghost", href: `${base}/attachments/${a.id}?inline=1`, target: "_blank", rel: "noopener", title: "Open in a new tab" }, icon("open")));
            acts.append(h("a", { class: "btn small ghost", href: `${base}/attachments/${a.id}`, download: "", title: "Download",
              "aria-label": `Download ${a.filename || "attachment"}` }, icon("download")));
          }
          list.append(h("div", { class: "att" + (a.available || a.embedded_item_id ? "" : " unavailable"), role: "listitem", title: a.note || a.filename },
            icon(kindIcon), h("span", { class: "txt" }, h("span", { class: "nm" }, a.filename || "(no name)"),
              h("span", { class: "sz" }, a.available || a.embedded_item_id ? size(a.size) : (a.note || "Not stored in the file"))), acts));
        }
      }

      // conversation
      let thread = null;
      if (d.thread && d.thread.length > 1) {
        const ol = h("ol");
        for (const m of d.thread) {
          ol.append(h("li", null, h("button", { class: m.id === d.id ? "current" : "", type: "button", onclick: () => this.select(m.id) },
            h("span", { class: "t-who" }, m.sender_name || m.sender_email || "(unknown)"), h("span", { class: "t-when" }, fmtDate(m.date)),
            h("span", { class: "t-subj" }, `${m.subject || "(no subject)"} · ${m.folder}`))));
        }
        thread = h("details", { class: "thread", open: d.thread.length <= 6 }, h("summary", null, `Conversation: ${d.thread.length} messages`), ol);
      }

      const tech = h("details", { class: "tech" }, h("summary", null, "Technical details"),
        h("pre", null, [
          `Type: ${d.message_class || d.item_type}`,
          d.message_id ? `Message-ID: ${d.message_id}` : "",
          d.size ? `Size: ${size(d.size)}` : "",
          d.headers ? `\n${d.headers}` : "",
        ].filter(Boolean).join("\n")));

      const head = h("div", { class: "read-head" },
        tools, h("h2", { class: "read-subject", tabindex: "-1" }, d.subject || (t === "contact" ? "(no name)" : "(no subject)")),
        hdr, pills.length ? h("div", { class: "tagline" }, pills) : null, notices, table, attBox, thread, tech);
      const nodes = [head];
      if (d.has_body || !(t === "contact" || t === "distlist" || t === "task")) {
        nodes.push(h("iframe", { class: "body-frame", title: "Message text", src: `${base}/items/${d.id}/body`,
          sandbox: "allow-popups allow-popups-to-escape-sandbox", referrerpolicy: "no-referrer" }));
      }
      this.el.read.replaceChildren(...nodes);
      this.el.read.scrollTop = 0;
    },
  };

  function capitalise(s) { return s ? s[0].toUpperCase() + s.slice(1) : s; }
  function addDays(ymd, n) {
    const d = new Date(ymd + "T00:00:00Z");
    if (isNaN(d)) return ymd;
    d.setUTCDate(d.getUTCDate() + n);
    return d.toISOString().slice(0, 10);
  }

  // ================================================================ overview
  const Overview = {
    async open() {
      const v = Viewer;
      const body = h("div", null, h("p", { class: "muted" }, "Counting…"));
      openDialog({ title: `Overview of ${v.s.filename}`, body, wide: true });
      let o;
      try { o = await api(`/api/sessions/${v.sid}/overview?${new URLSearchParams(zoneParams())}`); } catch (e) { body.replaceChildren(h("p", null, e.message)); return; }
      const st = o.stats || {};
      const types = o.types || {};
      const sum = (g) => TYPE_GROUPS[g].reduce((a, t) => a + (types[t] || 0), 0);
      const tiles = h("ul", { class: "ov-summary" });
      const tile = (value, label) => tiles.append(h("li", null, h("b", null, value), label));
      tile(num(sum("mail")), sum("mail") === 1 ? "email" : "emails");
      if (sum("calendar")) tile(num(sum("calendar")), "calendar items");
      if (sum("contacts")) tile(num(sum("contacts")), "contacts");
      if (sum("tasks")) tile(num(sum("tasks")), "tasks");
      if (sum("notes")) tile(num(sum("notes")), "notes");
      tile(num(st.attachments || o.att_kinds.reduce((a, r) => a + r[1], 0)), "attachments");
      const [d0, d1] = o.date_range || [];
      if (d0) tiles.append(h("li", null, "from ", h("b", null, String(parseDate(d0).getFullYear())), "to ", h("b", null, String(parseDate(d1).getFullYear()))));

      const close = () => dlg.close();
      const filter = (k, val, extra) => { close(); Viewer.setParam(k, val, extra); };
      const parts = [tiles];
      if (o.by_month && o.by_month.length) parts.push(this.timeChart(o.by_month, filter));

      const grid = h("div", { class: "ov-grid" });
      const section = (title, content) => { if (content) grid.append(h("section", null, h("h3", null, title), content)); };
      section("Who sent the most", barList((o.top_senders || []).map((x) => ({ label: x.name && !x.name.includes("@") ? `${x.name} <${x.email}>` : (x.name || x.email), value: x.count, onclick: () => filter("sender", x.email, { type: null }) }))));
      section("Organisations they came from", barList((o.top_domains || []).map(([d, n]) => ({ label: d, value: n, onclick: () => filter("domain", d) }))));
      section("Topics (sorted automatically)", barList((o.topics || []).map(([t, n]) => ({ label: t, value: n, onclick: () => filter("topic", t) }))));
      section("Kinds of message", barList((o.tags || []).map(([t, n]) => ({ label: TAG_LABELS[t] || t, value: n, onclick: () => filter("tag", t) }))));
      section("Attachments by type", barList((o.att_kinds || []).map(([k, n, bytes]) => ({ label: `${KIND_LABELS[k] || k} · ${size(bytes)}`, value: n, onclick: () => filter("att_kind", k) }))));
      if (o.largest_attachments && o.largest_attachments.length) {
        const ul = h("div", { class: "barlist" });
        for (const a of o.largest_attachments) {
          ul.append(h("button", { type: "button", onclick: () => { close(); Viewer.select(a.item_id); } },
            h("span", { class: "bl-name", title: `${a.filename}, in “${a.subject || "(no subject)"}”` }, a.filename), h("span", { class: "bl-val" }, size(a.size))));
        }
        section("Largest attachments", ul);
      }
      // about the file
      const kv = h("dl", { class: "kv" });
      const add = (k, val) => { if (val) kv.append(h("dt", null, k), h("dd", null, val)); };
      const fi = st.file || v.s.file || {};
      add("File", `${v.s.filename} (${size(v.s.size)})`);
      if (fi.password_protected) add("Password", "Set in Outlook, not needed here");
      add("Mailbox owner", st.owner_email);
      if (st.read !== undefined) {
        // Outlook's own count = read + left out + damaged, so the numbers can be checked against Outlook.
        if (st.outlook_reported_items) add("Items Outlook lists", num(st.outlook_reported_items));
        add("Items read and shown", num(st.read));
        if (st.skipped) add("Outlook system items left out", num(st.skipped));
        if (st.unreadable) add("Damaged items that could not be read", num(st.unreadable));
        if (st.damaged) add("Items shown with damaged parts", num(st.damaged));
        if (st.recovered_items) add("Deleted items recovered", num(st.recovered_items));
        if (st.duplicates) add("Duplicate copies", num(st.duplicates));
      } else {
        add("Items read", st.items !== undefined ? num(st.items) : "");
        if (st.outlook_reported_items) add("Items Outlook listed", num(st.outlook_reported_items));
        if (st.recovered_items) add("Recovered deleted items", num(st.recovered_items));
        if (st.errors) add("Items that could not be read", num(st.errors));
      }
      const techKv = h("dl", { class: "kv" });
      const tech = (k, val) => { if (val) techKv.append(h("dt", null, k), h("dd", null, val)); };
      tech("Format", fi.format);
      tech("Scrambling", { none: "None", compressible: "Outlook \u201ccompressible\u201d scrambling, undone automatically",
        high: "Outlook \u201chigh\u201d scrambling, undone automatically" }[fi.encryption] || fi.encryption);
      tech("Read with", st.parser);
      if (st.search_folder_items) tech("Search folder entries", `${num(st.search_folder_items)} (shortcuts to items already counted)`);
      grid.append(h("section", null, h("h3", null, "About this file"), kv,
        techKv.childElementCount ? h("details", { class: "tech" }, h("summary", null, "Technical details"), techKv) : null));
      parts.push(grid);
      body.replaceChildren(...parts);
    },

    timeChart(byMonth, filter) {
      // Use months for up to 6 years, otherwise years. Bars are one colour: a single series needs no legend.
      let points = byMonth.map(([m, n]) => ({ key: m, label: fmtMonth(m), value: n, param: ["month", m] }));
      let unit = "month";
      if (points.length > 72) {
        const years = new Map();
        for (const [m, n] of byMonth) years.set(m.slice(0, 4), (years.get(m.slice(0, 4)) || 0) + n);
        points = [...years.entries()].map(([y, n]) => ({ key: y, label: y, value: n, param: ["year", y] }));
        unit = "year";
      } else if (points.length > 1) {
        // fill empty months so gaps show as gaps
        const filled = [];
        const byKey = new Map(points.map((p) => [p.key, p]));
        let [y, m] = points[0].key.split("-").map(Number);
        const [ye, me] = points[points.length - 1].key.split("-").map(Number);
        while (y < ye || (y === ye && m <= me)) {
          const k = `${y}-${String(m).padStart(2, "0")}`;
          filled.push(byKey.get(k) || { key: k, label: fmtMonth(k), value: 0, param: ["month", k] });
          m += 1; if (m > 12) { m = 1; y += 1; }
        }
        points = filled;
      }
      const max = Math.max(1, ...points.map((p) => p.value));
      const tip = h("div", { class: "chart-tip", hidden: true });
      const chart = h("div", { class: "chart", role: "list", "aria-label": `Emails per ${unit}` });
      for (const p of points) {
        const bar = h("div", { class: "bar" });
        bar.style.height = `${(p.value / max) * 100}%`;
        if (!p.value) bar.style.minHeight = "0";
        const slot = h("div", { class: "bar-slot", role: "listitem", tabindex: "0", "aria-label": `${p.label}: ${plural(p.value, "email")}`,
          // the bar's emails: that month (or year) of the whole file, type email, as the bar counts them
          onclick: () => filter(p.param[0], p.param[1], { month: p.param[0] === "year" ? null : undefined, year: p.param[0] === "month" ? null : undefined,
            type: "mail", folder: null, thread: null }),
          onkeydown: (e) => { if (e.key === "Enter") slot.click(); } }, bar);
        const show = () => {
          tip.textContent = `${p.label}: ${plural(p.value, "email")}`;
          tip.hidden = false;
          tip.style.left = `${slot.offsetLeft + slot.offsetWidth / 2}px`;
          tip.style.top = `${Math.max(0, bar.offsetTop - 6)}px`;
        };
        slot.addEventListener("mouseenter", show);
        slot.addEventListener("focus", show);
        slot.addEventListener("mouseleave", () => { tip.hidden = true; });
        slot.addEventListener("blur", () => { tip.hidden = true; });
        chart.append(slot);
      }
      chart.append(tip);
      const mid = points[Math.floor(points.length / 2)];
      const axis = h("div", { class: "chart-axis" }, h("span", null, points[0].label), points.length > 2 ? h("span", null, mid.label) : null, h("span", null, points[points.length - 1].label));
      const table = h("table", { class: "details-table" }, h("tr", null, h("th", null, unit === "year" ? "Year" : "Month"), h("th", null, "Emails")),
        points.filter((p) => p.value).map((p) => h("tr", null, h("td", null, p.label), h("td", null, num(p.value)))));
      return h("div", { class: "ov-chart" },
        h("h3", null, `Emails per ${unit} `, h("span", { class: "muted small" }, `(busiest: ${num(max)}; click a bar to see those emails)`)),
        chart, axis,
        h("details", { class: "tech" }, h("summary", null, "Show as a table"), table));
    },
  };

  function barList(rows) {
    if (!rows.length) return null;
    const max = Math.max(1, ...rows.map((r) => r.value));
    const box = h("div", { class: "barlist" });
    for (const r of rows) {
      const fill = h("div", { class: "bl-fill" });
      fill.style.width = `${(r.value / max) * 100}%`;
      box.append(h("button", { type: "button", onclick: r.onclick, title: r.label },
        h("span", { class: "bl-name" }, r.label), h("span", { class: "bl-val" }, num(r.value)), h("div", { class: "bl-track" }, fill)));
    }
    return box;
  }

  // ================================================================ downloads
  const Exports = {
    open() {
      const v = Viewer;
      if (v.partial) { toast("Please wait until the whole file has been read, then save a copy.", "error"); return; }
      const filtered = Object.keys(v.params).some((k) => k !== "sort");
      const fmt = (value, title, text, checked) => h("label", { class: "choice" },
        h("input", { type: "radio", name: "fmt", value, checked }), h("div", null, h("b", null, title), h("span", null, text)));
      const formats = h("div", null,
        fmt("html", "Readable copy (web pages)", "Opens in any web browser, no Outlook needed. Folders, emails and attachments as pages you can click through. Best for keeping or sharing.", true),
        fmt("eml", "Email files (.eml)", "One file per email, which opens in Outlook, Windows Mail or Apple Mail. Calendar items become .ics files and contacts .vcf files."),
        fmt("csv", "Spreadsheet list (.csv)", "One row per item with date, sender, recipients, subject and attachments. Opens in Excel."));
      const total = Object.values(v.types).reduce((a, b) => a + b, 0);
      const scope = h("div", { class: "radio-row" },
        h("label", null, h("input", { type: "radio", name: "scope", value: "all", checked: !filtered }), `Everything (${plural(total, "item")})`),
        h("label", null, h("input", { type: "radio", name: "scope", value: "shown", checked: filtered, disabled: !filtered }),
          filtered ? `Only what is shown now (${plural(v.total, "item")})` : "Only what is shown now (use search or filters first)"));
      const status = h("div", { class: "small muted", role: "status" });
      const bar = h("div");
      const progress = h("div", { class: "progress", hidden: true }, bar);
      const go = h("button", { class: "btn primary", type: "button" }, "Make the copy");
      const body = h("div", null,
        h("p", { class: "muted dlg-lead" }, "Keep these emails on your computer, to read later without this viewer or Outlook, or to hand to someone else."),
        h("h3", { class: "dlg-sub" }, "As"), formats, h("h3", { class: "dlg-sub" }, "What to include"), scope, h("div", { class: "export-progress" }, progress, status),
        h("p", { class: "small muted" }, Removal.local()
          ? "The copy is made on this computer, then saved to your Downloads folder."
          : "The copy is made on the server and then downloaded to your computer. The server deletes it together with this file."));
      let poll = null;
      openDialog({ title: "Save a copy to your computer", body, foot: [h("button", { class: "btn", type: "button", onclick: () => dlg.close() }, "Close"), go],
        onClose: () => clearInterval(poll) });
      go.onclick = async () => {
        const f = body.querySelector("input[name=fmt]:checked").value;
        const sc = body.querySelector("input[name=scope]:checked").value;
        const params = {};
        if (sc === "shown") for (const k of PARAM_KEYS) if (k !== "sort" && v.params[k]) params[k] = v.params[k];
        if (sc === "shown") Object.assign(params, zoneParams());
        go.disabled = true;
        progress.hidden = false;
        progress.classList.add("indeterminate");
        status.textContent = "Making the copy…";
        let eid;
        try { eid = (await api(`/api/sessions/${v.sid}/exports`, { method: "POST", body: { format: f, params } })).id; } catch (e) {
          status.textContent = e.message; go.disabled = false; progress.hidden = true; return;
        }
        poll = setInterval(async () => {
          let x;
          try { x = await api(`/api/sessions/${v.sid}/exports/${eid}`); } catch (e) { clearInterval(poll); status.textContent = e.message; go.disabled = false; return; }
          if (x.status === "running") {
            if (x.total) {
              progress.classList.remove("indeterminate");
              bar.style.width = `${Math.min(100, (x.done / x.total) * 100).toFixed(1)}%`;
              status.textContent = `Making the copy… ${num(x.done)} of ${num(x.total)} items`;
            }
          } else if (x.status === "ready") {
            clearInterval(poll);
            progress.classList.remove("indeterminate");
            bar.style.width = "100%";
            status.replaceChildren(`Ready: ${plural(x.items || 0, "item")}, ${size(x.size || 0)}. `);
            const link = h("a", { class: "btn primary", href: `/api/sessions/${v.sid}/exports/${eid}/download`, download: "" }, icon("download"), "Download the copy");
            go.replaceWith(link);
            link.focus();
            const open = "It arrives as one .zip file: open it (on Windows, right-click it and choose “Extract All”), then ";
            const tip = open + { html: "open index.html.", eml: "double-click any email to open it in Outlook.", csv: "open items.csv in Excel." }[f];
            status.append(tip);
          } else {
            clearInterval(poll);
            status.textContent = x.message || "The copy could not be made. Please try again.";
            progress.hidden = true;
            go.disabled = false;
          }
        }, 1000);
      };
    },
  };

  // ================================================================ ask the mailbox
  // Two places: a chat over the whole viewer (questions and short answers), and each answer's full table in its
  // own browser tab (#/f/<file>/ask/<question>). Everything from the mailbox, the person or the AI is set as text
  // through h(); never as HTML.
  const ASK_RUNNING = new Set(["planning", "searching", "reading"]);
  const ASK_WAITING = new Set(["queued_index", "queued", "paused"]);
  const ASK_FINAL = new Set(["done", "partial", "failed"]);
  const ASK_TABS = [["answer", "Answer"], ["review", "Needs review"], ["outside", "Outside your filter"], ["unread", "Not read yet"]];
  const ASK_PAGE = 100;
  const ASK_PREVIEW = 100;           // rows of an answer shown at first in the chat; more load as the reader scrolls
  const ASK_GRID_STEP = 200;         // rows loaded at a time (the server gives at most 200)
  const ASK_GRID_RETRIES = 3;        // rows of the AI's own table that did not load: asked for again this often by themselves
  /** What the chat redraws on: an answer's rows changed (worked out once a load, not on every redraw). */
  const askRowsSig = (p) => (p ? JSON.stringify([p.v, p.total, p.counts, p.columns, p.rows.length, p.rows.slice(0, ASK_GRID_STEP)]) : "");
  // Date columns hold a sortable ISO date ("norm"); they are shown like every other date in the viewer.
  const ASK_DATE_FIELDS = new Set(["event_date", "start_date", "end_date", "first_seen", "last_seen", "email_date"]);
  const ASK_MAX_ROWS = 50000;        // the server refuses bigger downloads
  const ASK_STATE_WORDS = {
    queued_index: "Preparing", queued: "Waiting", planning: "Understanding the question", searching: "Searching",
    reading: "Reading", paused: "Paused", done: "Done", partial: "Partly answered", failed: "Not answered",
  };
  const ASK_MATCHES = [
    ["contains", "contains"], ["equals", "is exactly"], ["not_contains", "does not contain"], ["empty", "is empty"],
    ["not_empty", "is not empty"], ["before", "is before (date)"], ["after", "is after (date)"], ["gte", "is at least"], ["lte", "is at most"],
  ];
  const ASK_DIRECTIONS = { from: "From them", to: "To them", mention: "Mentions them" };
  const ASK_DOC_TYPES = {
    hotlist: "hotlist", requirement: "job opening", submission: "submission", rtr: "right to represent",
    rate_confirmation: "rate confirmation", interview: "interview", offer: "offer", onboarding: "onboarding",
    po_sow: "PO or SOW", start_confirmation: "start confirmation", timesheet_invoice: "timesheet or invoice", newsletter: "newsletter",
  };
  const ASK_NOUNS = {
    candidate: ["candidate", "candidates"], event: ["event", "events"], requirement: ["job opening", "job openings"],
    person_event: ["fact", "facts"], mail: ["email", "emails"],
  };
  const ASK_STATIC = new Set(["directory", "mails", "files"]);   // built at once from the mailbox, without the AI
  // Measured live (gpt-oss-120b, test mailbox): 24 conversations took about 15 minutes and 70,000 tokens, so the
  // daily allowance (about 200,000 tokens) covers roughly 65 to 90 conversations (spec 7.5).
  const ASK_FREE_PLAN_CONVS = 65;
  const ASK_FREE_PLAN = "On the free plan about 65 to 90 conversations can be read before this file is deleted.";
  /** The plan as a running question last saw it (its state), else as the server's panel status says now: a
   *  finished question's plan may be from before the site's plan changed. */
  const askPlan = (st, x) => {
    const a = (x && x.allowance) || {};
    const own = !!(st && st.plan && !ASK_FINAL.has(st.state));
    const paid = (own ? st.plan : a.plan) === "paid";
    return { paid, cap: paid && !!(own ? st.daily_cap : a.daily_cap) };
  };
  /** Sets a node's text only when it changes, so a refresh does not clear someone's selection in it. */
  const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  const askSr = (text) => h("span", { class: "sr-only" }, text);
  const askUrlOf = (sid, aid) => `/api/sessions/${sid}/asks/${aid}`;
  const askDownloadHref = (sid, aid, fmt, v) =>
    `${askUrlOf(sid, aid)}/download?format=${fmt}&v=${v}&tab=answer&tz=${-new Date().getTimezoneOffset()}`;
  /** Fill {time} and {d} in a paused label from resume_at, in this computer's time. */
  function askFillTime(label, st) {
    const at = st && st.resume_at;
    label = String(label || "");
    if (!at) return label.replace(/\{time\}/g, "later").replace(/ ?\(in \{d\}\)/g, "");
    const left = at - Date.now() / 1000;
    if (left <= 0) {   // its time has come: it starts again as soon as the AI service is free
      const when = (st.ahead || 0) > 0 ? " once the question ahead of it has finished" : " in a moment";
      return label.replace(/ at \{time\}( \(in \{d\}\))?/g, when).replace(/\{time\}/g, clockTime(at));
    }
    return label.replace(/\{time\}/g, clockTime(at)).replace(/\{d\}/g, fmtDuration(left) || "a moment");
  }
  /** The state line to show: the state holds it with counts only ("95 emails matched · …"); the answer's details
   *  keep the same line naming what was searched for ("95 emails mention Java · …"), shown in its place. */
  function askSaid(st, d) {
    const w = d && d.label_words;
    return w && w.text && st && st.label && w.label === st.label ? w.text : (st && st.label) || "";
  }
  /** A cell's value as text, dates in the viewer's format. */
  function askCellText(cell, c) {
    if (!cell) return "";
    const flag = cell.flag || "ok";
    const v = cell.v === null || cell.v === undefined ? "" : String(cell.v);
    // the server sends the value as an ISO date ("norm" is left out of the page), shown in the viewer's format
    const norm = String(cell.norm || v);
    const iso = ASK_DATE_FIELDS.has(c.field) && flag !== "edited" && /^\d{4}-\d{2}-\d{2}$/.test(norm) && v === norm;
    return iso ? fmtDay(`${norm}T00:00:00Z`) : v;
  }
  // ---------------------------------------------------------------- an answer's rows per month, as a bar chart
  const ASK_CHART_MAX = 5000;        // rows counted for a chart; past this it says "the first N rows"
  // The downloaded picture is for documents and slides, so it always uses the light colours.
  const CHART_PAPER = { bg: "#ffffff", bar: "#257de0", grid: "#e3e6eb", axis: "#c9ced6", text: "#5d6572", title: "#252b36" };
  function niceStep(raw) {
    const p = Math.pow(10, Math.floor(Math.log10(Math.max(raw, 1))));
    const f = raw / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
  }
  /** Months between the first and the last (empty ones too, so gaps show); by year past six years. */
  function chartPoints(months) {
    const counts = new Map(months);
    let [y, m] = months[0][0].split("-").map(Number);
    const [ye, me] = months[months.length - 1][0].split("-").map(Number);
    const points = [];
    while (y < ye || (y === ye && m <= me)) {
      const k = `${y}-${String(m).padStart(2, "0")}`;
      points.push({ key: k, label: fmtMonth(k), value: counts.get(k) || 0 });
      m += 1; if (m > 12) { m = 1; y += 1; }
    }
    if (points.length <= 72) return { unit: "month", points };
    const years = new Map();
    for (const pt of points) years.set(pt.key.slice(0, 4), (years.get(pt.key.slice(0, 4)) || 0) + pt.value);
    return { unit: "year", points: [...years.entries()].map(([k, v]) => ({ key: k, label: k, value: v })) };
  }
  /** The chart as SVG. On screen its colours come from the page's tokens (light and dark); `paper` gives fixed
   *  colours, a background and a title for the downloaded picture. */
  function chartSvg(points, title, paper) {
    const n = points.length;
    // each bar is its slot less a 2px gap; a few months get wider slots so the chart is not a sliver
    const slot = n <= 36 ? Math.max(22, Math.min(36, Math.floor(480 / n))) : n <= 72 ? 12 : 10;
    const top = paper ? 40 : 12, left = 40, right = 30, bottom = 26, plotH = 180;
    const W = left + n * slot + right, H = top + plotH + bottom;
    const max = Math.max(1, ...points.map((p) => p.value));
    const step = niceStep(max / 4);
    const yMax = Math.ceil(max / step) * step;
    const y = (v) => top + plotH - (v / yMax) * plotH;
    const svg = svgNode("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "ac-svg", "aria-hidden": "true",
      "font-family": "Segoe UI, -apple-system, Helvetica Neue, Roboto, Arial, sans-serif" });
    const paint = (node, key) => { if (paper) node.setAttribute(key === "bar" ? "fill" : key === "grid" || key === "axis" ? "stroke" : "fill", paper[key]); return node; };
    if (paper) {
      svg.append(svgNode("rect", { x: 0, y: 0, width: W, height: H, fill: paper.bg }),
        paint(svgNode("text", { x: left, y: 22, "font-size": 14, "font-weight": 600 }, title), "title"));
    }
    for (let v = 0; v <= yMax; v += step) {
      if (v) svg.append(paint(svgNode("line", { class: "ac-grid", x1: left, x2: W - right, y1: y(v), y2: y(v) }), "grid"));
      svg.append(paint(svgNode("text", { class: "ac-label", x: left - 8, y: y(v) + 4, "text-anchor": "end", "font-size": 11 }, num(v)), "text"));
    }
    const every = Math.max(1, Math.ceil(58 / slot));
    const bars = [];
    points.forEach((p, i) => {
      const x = left + i * slot;
      const bh = (p.value / yMax) * plotH;
      const bar = paint(svgNode("rect", { class: "ac-bar", x: x + 1, y: top + plotH - bh, width: slot - 2, height: bh, rx: Math.min(2, (slot - 2) / 4) }), "bar");
      bars.push(bar);
      svg.append(bar);
      if (i % every === 0) svg.append(paint(svgNode("text", { class: "ac-label", x: x + slot / 2, y: H - 8, "text-anchor": "middle", "font-size": 11 }, p.label), "text"));
    });
    svg.append(paint(svgNode("line", { class: "ac-axis", x1: left, x2: W - right, y1: top + plotH + 0.5, y2: top + plotH + 0.5 }), "axis"));
    return { svg, bars, W, H, slot, left, top, plotH, y };
  }
  function saveBlob(blob, name) {
    const a = h("a", { href: URL.createObjectURL(blob), download: name, hidden: true });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }
  /** The chart as a PNG file (drawn on a canvas, twice the size for sharpness); as SVG if the browser cannot. */
  function saveChart(points, title) {
    const { svg, W, H } = chartSvg(points, title, CHART_PAPER);
    svg.setAttribute("xmlns", SVGNS);
    const xml = new XMLSerializer().serializeToString(svg);
    const base = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "chart";
    const asSvg = () => saveBlob(new Blob([xml], { type: "image/svg+xml" }), `${base}.svg`);
    const img = new Image();
    img.onload = () => {
      try {
        const c = document.createElement("canvas");
        c.width = W * 2; c.height = H * 2;
        const g = c.getContext("2d");
        g.scale(2, 2);
        g.drawImage(img, 0, 0, W, H);
        c.toBlob((b) => (b ? saveBlob(b, `${base}.png`) : asSvg()), "image/png");
      } catch (e) { asSvg(); }
    };
    img.onerror = asSvg;
    img.src = "data:image/svg+xml;base64," + btoa(unescape(encodeURIComponent(xml)));
  }
  /** Rows per month as thin bars of one colour, with the month and count on hover, focus or the arrow keys. */
  function askBarChart(months, title, noun) {
    const { unit, points } = chartPoints(months);
    const heading = unit === "year" ? title.replace(/per month/, "per year") : title;
    const c = chartSvg(points, heading, null);
    const tip = h("div", { class: "chart-tip", hidden: true, role: "status" });
    const busiest = points.reduce((a, b) => (b.value > a.value ? b : a), points[0]);
    const say = (p) => `${p.label}: ${plural(p.value, noun[0], noun[1])}`;
    let cur = -1;
    const show = (i) => {
      if (cur >= 0) c.bars[cur].classList.remove("on");
      cur = i;
      if (i < 0) { tip.hidden = true; return; }
      c.bars[i].classList.add("on");
      tip.textContent = say(points[i]);
      tip.hidden = false;
      tip.style.top = `${Math.max(0, c.y(points[i].value) - 6)}px`;
      place();
    };
    // over its bar, but never cut off by the edges of the part of the chart in view
    const place = () => {
      if (cur < 0) return;
      const x = c.left + cur * c.slot + c.slot / 2, half = tip.offsetWidth / 2;
      const min = box.scrollLeft + half + 2, max = box.scrollLeft + box.clientWidth - half - 2;
      tip.style.left = `${max < min ? x : Math.min(max, Math.max(min, x))}px`;
    };
    // scrolls just enough to show the bar with its tooltip and month; near the start, the axis's numbers too
    const reveal = (i) => {
      const w = box.clientWidth;
      if (!w) return;
      const x = c.left + i * c.slot + c.slot / 2, half = Math.max(c.slot, tip.offsetWidth, 64) / 2 + 4;
      let lo = x - half;
      const hi = x + half;
      if (lo <= c.left + c.slot) lo = 0;
      if (lo < box.scrollLeft) box.scrollLeft = lo;
      else if (hi > box.scrollLeft + w) box.scrollLeft = Math.min(lo, hi - w);
    };
    const box = h("div", { class: "ac-scroll", tabindex: "0", role: "group",
      "aria-label": `${heading}, ${points[0].label} to ${points[points.length - 1].label}. Busiest ${unit}: ${say(busiest)}. Use the left and right arrow keys to read each ${unit}.`,
      onkeydown: (e) => {
        const next = { ArrowRight: cur + 1, ArrowLeft: cur - 1, Home: 0, End: points.length - 1 }[e.key];
        if (next === undefined) return;
        e.preventDefault();
        show(Math.max(0, Math.min(points.length - 1, cur < 0 && e.key === "ArrowLeft" ? 0 : next)));
        reveal(cur);
        place();
      },
      onscroll: () => place(),
      onblur: () => show(-1) }, c.svg, tip);
    // hovering anywhere in a month's column (not only on its bar) shows it
    c.svg.addEventListener("mousemove", (e) => {
      const r = c.svg.getBoundingClientRect();
      const i = Math.floor((e.clientX - r.left - c.left) / c.slot);
      show(i >= 0 && i < points.length ? i : -1);
    });
    c.svg.addEventListener("mouseleave", () => show(-1));
    const save = h("button", { class: "btn small", type: "button", onclick: () => saveChart(points, heading) }, icon("download"), "Download chart (PNG)");
    return h("figure", { class: "ac" },
      h("figcaption", { class: "ac-head" }, h("span", { class: "ac-title" }, heading),
        h("span", { class: "small muted" }, `Busiest ${unit}: ${busiest.label}, ${plural(busiest.value, noun[0], noun[1])}`), save),
      box);
  }

  /** "Done: hid Rate." from a change's label, with its dates in the viewer's format. */
  const askDoneText = (label) => (label ? `Done: ${plainDates(label).replace(/[.\s]+$/, "")}.` : "Done.");

  // ---------------------------------------------------------------- the day's AI allowance, in plain words
  const ASK_SHARES = [[1 / 2, "about half"], [1 / 3, "about a third"], [1 / 4, "about a quarter"], [1 / 5, "about a fifth"], [1 / 10, "about a tenth"]];
  /** "about a third", "about 4%", "less than 1%": a part of the day's allowance; null when the day has no limit. */
  function askShareWords(tokens, perDay) {
    if (!(tokens > 0) || !(perDay > 0)) return null;
    const f = tokens / perDay;
    if (f >= 1) return "more than all";
    if (f < 0.01) return "less than 1%";
    for (const [x, words] of ASK_SHARES) if (Math.abs(f - x) / x < 0.12) return words;
    return `about ${Math.round(f * 100)}%`;
  }
  /** What one answer used: "Used about a third of today's AI allowance", the exact numbers in its title. */
  function askUsedNode(tokens, allowance, sofar) {
    const words = askShareWords(tokens, allowance && allowance.tokens_per_day);
    const tail = sofar ? " so far" : "";
    const text = words ? `Used ${words} of today's AI allowance${tail}` : `Used the AI${tail}`;
    return h("span", { class: "chat-used", title: `${num(tokens)} tokens${allowance && allowance.tokens_per_day ? ` of ${num(allowance.tokens_per_day)} a day` : ""}` }, text);
  }
  /** The usage bar's numbers: share used (0 to 1) and when some frees up, or null when unknown. */
  function askUsage(a) {
    if (!a) return null;
    let used = null;
    if (a.tokens_per_day > 0 && a.tokens_left !== null && a.tokens_left !== undefined) used = 1 - a.tokens_left / a.tokens_per_day;
    else if (a.requests_per_day > 0 && a.requests_left !== null && a.requests_left !== undefined) used = 1 - a.requests_left / a.requests_per_day;
    if (used === null) return null;
    if (a.resume_at) used = 1;
    return { used: Math.max(0, Math.min(1, used)), at: a.resume_at || a.frees_at || null, paused: !!a.resume_at };
  }
  /** "5:30 PM", or "tomorrow 5:30 PM" when that is not today. */
  function askWhen(ts) {
    const d = new Date(ts * 1000), now = new Date();
    return (d.toDateString() === now.toDateString() ? "" : "tomorrow ") + clockTime(ts);
  }

  // ---------------------------------------------------------------- the crocodile (the assistant's picture)
  let crocSeq = 0;
  function svgNode(tag, attrs, ...kids) {
    const e = document.createElementNS(SVGNS, tag);
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, String(v));
    e.append(...kids);
    return e;
  }
  /** A round badge with a crocodile's head, drawn from plain shapes; colours come from the --croc-* tokens. Its
   *  parts are grouped so the stylesheet can move them: it breathes, blinks, looks around, sniffs and blows a
   *  bubble now and then, and while a question is being worked on it reads, nods and snaps its jaw. */
  function croc(cls) {
    const clip = `croc-clip-${++crocSeq}`;
    return svgNode("svg", { viewBox: "0 0 48 48", class: "croc" + (cls ? " " + cls : ""), "aria-hidden": "true", focusable: "false" },
      svgNode("defs", null, svgNode("clipPath", { id: clip }, svgNode("circle", { cx: 24, cy: 24, r: 24 }))),
      svgNode("g", { "clip-path": `url(#${clip})` },
        svgNode("circle", { class: "croc-bg", cx: 24, cy: 24, r: 24 }),
        svgNode("g", { class: "croc-body" },
          // neck and head, facing right, the snout's tip inside the badge
          svgNode("path", { class: "croc-skin", d: "M1 48C2 39 4.5 31 9 26.5C9.5 19 13 13.5 18.5 13.5C22.5 13.5 25 15.8 26 18.6L36.8 18.6C38 17.1 40.6 17 41.8 19C43.7 19.6 44.6 21.4 44.6 23.4C44.6 26.6 42.7 28.8 39.4 28.8L24.5 30C20.6 30.4 18.4 33.4 18.6 37.4L19.4 48Z" }),
          // the lower jaw and throat, a lighter green
          svgNode("path", { class: "croc-belly", d: "M24.5 30L39.4 28.8C41.3 28.8 42.8 28 43.7 26.6C41 27.6 33 27.8 24 27.9C19.5 28 16.5 31 15.8 35.5L15.4 48H19.4L18.6 37.4C18.4 33.4 20.6 30.4 24.5 30Z" }),
          // scales along the back
          svgNode("circle", { class: "croc-scale", cx: 10.6, cy: 29.2, r: 1.9 }),
          svgNode("circle", { class: "croc-scale", cx: 8.4, cy: 35, r: 1.9 }),
          svgNode("circle", { class: "croc-scale", cx: 6.8, cy: 41, r: 1.9 }),
          // the mouth, with three teeth
          svgNode("g", { class: "croc-jaw" },
            svgNode("path", { class: "croc-line", d: "M22 25.6C28.5 26.3 35.5 26 42.6 24.6" }),
            svgNode("path", { class: "croc-tooth", d: "M26.2 26.1L27.4 28.3L28.6 26.2Z" }),
            svgNode("path", { class: "croc-tooth", d: "M31.4 26.2L32.6 28.3L33.8 26.1Z" }),
            svgNode("path", { class: "croc-tooth", d: "M36.5 25.9L37.6 27.9L38.8 25.6Z" })),
          // nostril and eye (the pupil and its shine move together)
          svgNode("ellipse", { class: "croc-ink croc-nostril", cx: 40.6, cy: 20.4, rx: 1.15, ry: 0.85 }),
          svgNode("g", { class: "croc-eyeball" },
            svgNode("circle", { class: "croc-eye", cx: 18.8, cy: 18.2, r: 4.3 }),
            svgNode("g", { class: "croc-pupil" },
              svgNode("ellipse", { class: "croc-ink", cx: 19.7, cy: 18.4, rx: 1.35, ry: 2.9 }),
              svgNode("circle", { class: "croc-eye", cx: 18.6, cy: 16.8, r: 0.9 })))),
        // bubbles from the nostril
        svgNode("circle", { class: "croc-bubble", cx: 40.4, cy: 15.2, r: 2.1 }),
        svgNode("circle", { class: "croc-bubble croc-bubble-2", cx: 42.4, cy: 13.2, r: 1.5 })));
  }
  /** The floating crocodile on a site whose AI is not switched on: what is missing, in plain words. */
  function askOffDialog() {
    openDialog({ title: "Ask is not switched on yet", body: [
      h("p", null, "Ask answers questions about this mailbox, in a chat. It is switched off on this site because no AI key has been added yet."),
      h("p", null, "Whoever runs the site adds the key, named GROQ_API_KEY, in the server's settings (on Railway: the service's Variables). After the site restarts, this button opens the chat."),
    ], foot: h("button", { class: "btn primary", type: "button", onclick: () => dlg.close() }, "OK") });
  }
  const crocDots = () => h("span", { class: "chat-dots", "aria-hidden": "true" }, h("i"), h("i"), h("i"));

  // ---------------------------------------------------------------- the chat
  // One box. A message after an answer goes to that answer first: the server makes it a change to the table, a
  // file of it ("in PDF"), or a question of its own, and keeps it, so the chat looks the same after a reload.

  const ASK_MENU_EXCEL = "Export the answer as Excel.";

  /** The file an answer starts by itself: only the one the AI that wrote it asked for (answer.file). No rule reads
   *  the question for a format (owner, 2026-12-17: "everything should be ai"): every format is a button under
   *  every reply. "zip": the files of a list of attachments, else the emails behind the answer. */
  function askWantFor(info) {
    const d = info.d || {};
    const files = d.route === "files" || d.kind === "files";
    let w = (d.answer && d.answer.agent && d.answer.file && d.answer.file !== "none") ? d.answer.file : null;
    // the answer-format menu's own "Excel" choice (its exact line, added by the menu, never read from the words)
    if (!w && d.answer && String(d.request || "").endsWith("\n" + ASK_MENU_EXCEL)) w = "xlsx";
    if (w === "zip") w = files ? "attachments" : "emails";
    // a zip that would hold nothing is never started (the chat says why when it is asked for there)
    return w && !askZipHolds(d, w) ? null : w;
  }
  /** A zip of an answer's emails or attachments is offered only when it holds something (the server counts
   *  them: d.zips); any other format, or a zip not counted, always. */
  function askZipHolds(d, fmt) {
    const z = (d || {}).zips;
    return !z || !(fmt === "emails" || fmt === "attachments") || typeof z[fmt] !== "number" || z[fmt] > 0;
  }
  // The four every answer shows as buttons, then the rest under "More formats"
  const ASK_FILES = [["xlsx", "Excel"], ["pdf", "PDF"]];
  const ASK_MORE_FILES = [["csv", "CSV"], ["docx", "Word"], ["json", "JSON"], ["txt", "Text"], ["html", "Web page"], ["md", "Markdown"],
    ["emails", "Emails (.zip)"], ["attachments", "Attachments (.zip)"]];
  const ASK_FILE_NAMES = Object.fromEntries([...ASK_FILES, ...ASK_MORE_FILES]);
  const ASK_FILE_A = { xlsx: "an Excel file", csv: "a CSV file", pdf: "a PDF", docx: "a Word document", json: "a JSON file",
    txt: "a text file", html: "a web page", md: "a Markdown file", emails: "a zip of its emails", attachments: "a zip of its attachments" };
  const askAttHref = (sid, att) => `/api/sessions/${sid}/attachments/${att}`;
  const ASK_BULLET = /^(?:[-*•]|\d{1,2}[.)])\s+/;
  /** "Rhea Kapoor <rhea@x.test>, Ben <ben@y.test>" as "Rhea Kapoor, Ben": names only where there are names. */
  function askNameOnly(t) {
    const r = String(t || "").replace(/"?([^",<>]+?)"?\s*<[^<>\s]+@[^<>\s]+>/g, "$1").trim();
    return r || String(t || "");
  }
  /** "Rhea Kapoor <rhea@x.test>, Ben <ben@y.test>" as [["Rhea Kapoor", "rhea@x.test"], ["Ben", "ben@y.test"]];
   *  null when the text holds no "name <address>". */
  function askPeople(t) {
    const out = [], re = /"?([^",<>]*?)"?\s*<([^<>\s]+@[^<>\s]+)>/g;
    for (let m = re.exec(String(t || "")); m; m = re.exec(String(t || ""))) out.push([m[1].trim(), m[2]]);
    return out.length ? out : null;
  }
  /** A chat entry's time ("2026-12-14T10:32:00Z" or seconds) as "14 Dec 2026, 10:32". */
  function askAt(t) {
    if (t === null || t === undefined || t === "") return "";
    return fmtDateTime(typeof t === "number" ? new Date(t * 1000).toISOString() : String(t));
  }
  const ASK_KEEP_SEEN = "pstv-chat-keep-seen";

  /** A written answer as nodes, in the shape the AI wrote it (askAgentNodes: paragraphs, headings, lists, tables,
   *  bold, code, links), then each point (In depth) with numbered links to the emails it came from, numbered as its
   *  Sources and every file number them (the server's n; each opens in a new tab). Never HTML. The AI's words as it
   *  wrote them: no date rewritten. */
  function askAnswerNodes(ans, base) {
    if (ans.agent) return askAgentNodes(ans, base);
    // its own words: a "[2]" in them is no link (its points cite the emails)
    const out = askAgentNodes(Object.assign({}, ans, { sources: [] }), base);
    const parts = ans.parts || [];
    if (parts.length) {
      out.push(h("ul", { class: "chat-list chat-points" }, parts.map((pt) => h("li", null, askInline(pt.text, { sources: [] }, base),
        (pt.src || []).filter((x) => x && x.item_id).map((x, j) => askCite(x, x.n || j + 1, base))))));
    }
    return out;
  }

  /** Where an email opens: the mailbox itself, at that email (its folder, attachments and all), in a new tab. */
  function askMailHref(base, id) {
    const m = /\/api\/sessions\/([^/]+)/.exec(String(base || ""));
    if (!m) return `${base}/items/${encodeURIComponent(id)}/print`;
    return `${location.pathname}${location.search}#/f/${m[1]}?item=${encodeURIComponent(id)}`;
  }

  /** The emails a row of a table came from, each once, in order: the row's own, then its cells'. */
  function askRowSources(r) {
    const seen = new Map();
    const add = (x) => { if (x && x.item_id !== null && x.item_id !== undefined && !seen.has(x.item_id)) seen.set(x.item_id, x); };
    ((r && r.src) || []).forEach(add);
    for (const c of Object.values((r && r.cells) || {})) ((c && c.src) || []).forEach(add);
    return [...seen.values()];
  }

  /** A row of a table the AI made from emails opens the one email it came from (its first), in the mailbox, in a
   *  new tab: a click anywhere on it (not on a link in it, not when text was selected to copy) or Enter. Never a
   *  list of several (owner, 2026-12-21: "it should only show that one email"). A row no email is named for is left
   *  as it is. */
  function askRowOpen(srcs, base) {
    const x = (srcs || []).find((s) => s && s.item_id !== null && s.item_id !== undefined);
    if (!x) return {};
    const go = () => { window.open(askMailHref(base, x.item_id), "_blank", "noopener"); };
    return {
      class: "chat-row-open", tabindex: "0",
      title: [`Open the email this row comes from`, fmtDate(x.date), x.subject].filter(Boolean).join(" · "),
      onclick: (e) => {
        if (e.target.closest("a, button, input, select, textarea, summary")) return;
        if (String((window.getSelection && window.getSelection()) || "").trim()) return;
        go();
      },
      onkeydown: (e) => {
        if ((e.key === "Enter" || e.key === " ") && e.target === e.currentTarget) { e.preventDefault(); go(); }
      },
    };
  }

  /** One numbered link to an email an answer used: [3] opens the third of its sources in a new tab. */
  function askCite(x, n, base) {
    if (!x || x.item_id === null || x.item_id === undefined) return null;
    return h("a", { class: "chat-cite", target: "_blank", rel: "noopener",
      href: askMailHref(base, x.item_id),
      title: [fmtDate(x.date) || x.date, askNameOnly(x.sender), x.subject].filter(Boolean).join(" · "),
      "aria-label": `Source ${n}: ${x.subject || "an email"} (opens in a new tab)` }, String(n));
  }

  // **bold**, `code`, *italic* and _italic_ as the AI writes them (a star or underscore inside a word, "5 * 3" or
  // snake_case, is left as written)
  const ASK_MARKS = /(\*\*(?=\S)([^*\n]*?\S)\*\*)|(`([^`\n]+)`)|(^|[^\w*])\*(?=\S)([^*\n]*?\S|\S)\*(?![\w*])|(^|[^\w])_(?=\S)([^_\n]*?\S|\S)_(?!\w)/g;
  /** A line as [kind, text] pieces: "b" bold, "i" italic, "code", "" plain. */
  function askMarks(text) {
    const t = String(text), out = [];
    let last = 0, m;
    ASK_MARKS.lastIndex = 0;
    while ((m = ASK_MARKS.exec(t))) {
      let at = m.index, kind, inner;
      if (m[1]) { kind = "b"; inner = m[2]; }
      else if (m[3]) { kind = "code"; inner = m[4]; }
      else if (m[6] !== undefined) { kind = "i"; inner = m[6]; at += m[5].length; }
      else { kind = "i"; inner = m[8]; at += m[7].length; }
      if (at > last) out.push(["", t.slice(last, at)]);
      out.push([kind, inner]);
      last = ASK_MARKS.lastIndex;
    }
    if (last < t.length) out.push(["", t.slice(last)]);
    return out;
  }

  const ASK_BR = /<\s*br\s*\/?\s*>/i;
  // the Start card when a read needs more than this browser's share has left today (askjob.OVER_SHARE)
  const ASK_OVER_SHARE = "That is more than your share has left today: the reading would stop part-way.";
  // under a typed "add their visa status" whose reading waits for Start (r4-product-3)
  const ASK_COLUMN_WAITS = "Filling this column is a big read. Nothing is read for it until you press Start reading on the card above.";
  /** The words above the grid and the words under it, when the AI's table stood inside its words (table_at, a
   *  number of characters); null: the grid goes after all of them. */
  function askTableSplit(ans) {
    const text = String((ans && ans.text) || ""), at = ans && ans.table_at;
    if (!ans || !ans.table || !Number.isInteger(at) || at < 0 || at >= text.length) return null;
    return [text.slice(0, at), text.slice(at)];
  }

  // a link the AI wrote: "[words](https://…)", or an address on its own ("https://…", "mailto:…")
  const ASK_LINK = /\[([^\]\n]{1,200})\]\(\s*((?:https?:\/\/|mailto:)[^\s()<>]{1,500})\s*\)|((?:https?:\/\/|mailto:)[^\s<>()\[\]"']{2,500}[^\s<>()\[\]"'.,;:!?])/gi;
  // a web link the answer writes that is in nothing Ask read for it (askagent.links_not_in_results): shown as its
  // words with this note, never as a link to open (it may be made up). The AI's words stay as written.
  const ASK_LINK_UNSEEN = "not found in the emails Ask read: check this link before you use it";
  const askLinkKey = (u) => String(u || "").trim().replace(/\/+$/, "").toLowerCase();
  /** Numbers the answer's words write that are in nothing Ask read for it (askagent.prose_numbers): said under the
   *  answer, its words left as written. The AI may have worked them out (a total, a share) or got them wrong. */
  function askNumbersNote(ans) {
    const c = ans && ans.checks, n = c ? Number(c.numbers_not_in_results) || 0 : 0;
    if (n <= 0) return null;
    const ex = (Array.isArray(c.examples) ? c.examples : []).slice(0, 3).map(String);
    return h("p", { class: "chat-stats chat-check" },
      `Check before you use it: ${n === 1 ? "1 number" : `${num(n)} numbers`} in this answer ${ex.length ? `(${ex.join(", ")}${n > ex.length ? ", …" : ""}) ` : ""}`
      + `${n === 1 ? "is" : "are"} not in what Ask read. The AI may have worked ${n === 1 ? "it" : "them"} out, or got ${n === 1 ? "it" : "them"} wrong.`);
  }
  /** What a sent-back answer still says that the data does not (askagent.unsettled): what the data has and where, said
   *  under the answer, its words left as written. */
  function askUnsettledNotes(ans) {
    const said = ans && ans.checks && Array.isArray(ans.checks.unsettled) ? ans.checks.unsettled : [];
    const notes = ans && ans.checks && Array.isArray(ans.checks.notes) ? ans.checks.notes : [];
    return [...said.slice(0, 8).map((t) => `Check before you use it. ${String(t)}`), ...notes.slice(0, 5).map((t) => plainDates(String(t)))]
      .map((t) => h("p", { class: "chat-stats chat-check" }, t));
  }
  function askLink(words, href, ans) {
    const unseen = ans && ans.checks && Array.isArray(ans.checks.links_not_in_results) ? ans.checks.links_not_in_results : [];
    if (/^https?:/i.test(href) && unseen.some((u) => askLinkKey(u) === askLinkKey(href))) {
      const shown = String(words) === String(href) ? [words] : [words, ` (${href})`];
      return h("span", { class: "chat-link-unseen" }, ...shown, h("span", { class: "chat-link-note" }, ` (${ASK_LINK_UNSEEN})`));
    }
    return h("a", { class: "chat-link-out", href, target: "_blank", rel: "noopener noreferrer" }, words);
  }

  // a markdown escape ("\$", "\*", "\_", "\[", "\#" …: any ASCII punctuation but the backtick): read as its
  // character, never as a mark; inside `code` it stays as written. Held as a private character while the line is read.
  const ASK_ESC = /\\([!-\/:-@\[\\\]^_{-~])/g;
  const ASK_HELD = /[\uF021-\uF07E]/g;
  const askHold = (t) => String(t).replace(ASK_ESC, (_, c) => String.fromCharCode(0xF000 + c.charCodeAt(0)));
  const askLetGo = (t) => String(t).replace(ASK_HELD, (c) => String.fromCharCode(c.charCodeAt(0) - 0xF000));
  const askLetGoCode = (t) => String(t).replace(ASK_HELD, (c) => "\\" + String.fromCharCode(c.charCodeAt(0) - 0xF000));
  // an HTML entity in the AI's words ("AT&amp;T", "&nbsp;", "&#8211;"): its character, as markdown shows it (never
  // inside `code`, where "&lt;b&gt;" is what it wrote)
  const ASK_ENTITY = /&(?:(amp|lt|gt|quot|apos|nbsp)|#(\d{1,7})|#[xX]([0-9a-fA-F]{1,6}));/g;
  const ASK_NAMED = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0" };
  const askEntities = (t) => String(t).replace(ASK_ENTITY, (m, name, dec, hex) => {
    if (name) return ASK_NAMED[name];
    const n = dec ? Number(dec) : parseInt(hex, 16);
    return n > 0 && n <= 0x10ffff ? String.fromCodePoint(n) : m;
  });
  // inline HTML the AI writes in its words or a cell: <b>x</b> as **x**, <i>x</i> as *x*, a <span …> or <u> left
  // out, as markdown shows them (never as tags in the text, never as HTML; never inside `code`)
  const ASK_TAGS = /<\s*(b|strong|i|em)\s*>([^<>\n]*?\S)\s*<\s*\/\s*\1\s*>|<\s*\/?\s*(?:u|span|font|small|sup|sub)(?:\s[^<>\n]{0,80})?\s*\/?\s*>/gi;
  const askTags = (t) => String(t).split(/(`[^`\n]+`)/).map((part, i) => (i % 2 ? part : part.replace(ASK_TAGS,
    (m, tag, inner) => (tag ? (/^(?:b|strong)$/i.test(tag) ? `**${inner.trim()}**` : `*${inner.trim()}*`) : "")))).join("");

  /** A line of an answer the AI looked up, as markdown shows it: **bold** as bold, *italic* as italic, `code` as
   *  code, [2] as a link to its second source, a markdown link (or an address) as a link, "<br>" as a line break,
   *  "\$" as "$", "&amp;" as "&", "<b>x</b>" as bold. Every other character as the AI wrote it (its dates, its
   *  "2 ** 3"). Text nodes and links only, never HTML. */
  function askInline(text, ans, base) {
    const src = ans.sources || [];
    // "<br>" (the AI joins two values in a cell with it): a line break, never the tag as text
    const breaks = (t) => String(t).split(ASK_BR).flatMap((x, i) => (i ? [h("br"), askLetGo(askEntities(x))] : [askLetGo(askEntities(x))]));
    // a cite never shown as nothing: [n] with no email to open stays as written
    const citesOnly = (t) => String(t).split(/(\[\d{1,4}\])/).filter((s) => s !== "").flatMap((s) => {
      const m = /^\[(\d{1,4})\]$/.exec(s);
      if (!m) return breaks(s);
      return askCite(src[Number(m[1]) - 1], Number(m[1]), base) || s;
    });
    const cites = (t) => {
      const out = [], str = String(t), re = new RegExp(ASK_LINK.source, "gi");
      let last = 0, m;
      while ((m = re.exec(str))) {
        if (m.index > last) out.push(...citesOnly(str.slice(last, m.index)));
        out.push(m[1] ? askLink(askLetGo(m[1]), askLetGo(m[2]), ans) : askLink(askLetGo(m[3]).replace(/^mailto:/i, ""), askLetGo(m[3]), ans));
        last = re.lastIndex;
      }
      if (last < str.length) out.push(...citesOnly(str.slice(last)));
      return out;
    };
    return askMarks(askTags(askHold(text))).flatMap(([kind, s]) => {
      // "**Rhea Kapoor [1]**": bold, with its [1] still a link
      if (kind === "b") return [h("strong", null, cites(s))];
      if (kind === "i") return [h("em", null, cites(s))];
      if (kind === "code") return [h("code", { class: "chat-mono" }, askLetGoCode(s))];
      return cites(s);
    });
  }

  /** "| a | b |" as its cells: "\|" is a "|" in a cell, never a cell's end. */
  function askPipeCells(line) {
    const t = String(line).trim().replace(/^\|/, ""), out = [];
    let cur = "", closed = false;
    for (let i = 0; i < t.length; i++) {
      const c = t[i];
      if (c === "\\" && t[i + 1] === "|") { cur += "|"; i++; closed = false; }
      else if (c === "|") { out.push(cur.trim()); cur = ""; closed = true; }
      else { cur += c; if (c.trim()) closed = false; }
    }
    if (!closed || cur.trim()) out.push(cur.trim());
    return out;
  }

  // an S.No column the AI wrote itself, its heading's ** and punctuation aside ("#", "No.", "S.No", "S/N", "Sr. No",
  // "Sl", "Serial #", "Number", "Row #", "Rank" …): one rule with the server and the files (askagent.sno_head)
  const ASK_SNO_WORDS = new Set(["no", "nos", "num", "number", "sno", "snum", "sn", "srno", "sr", "slno", "sl", "serial",
    "serialno", "serialnum", "serialnumber", "row", "rowno", "rownum", "rownumber", "rank"]);
  const ASK_SNO_HASH = new Set(["", "s", "sr", "sl", "row", "serial", "no"]);
  function askSnoHead(text) {
    const t = String(text || "").replace(/\*/g, "").trim();
    if (!t) return false;
    const key = t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, "");
    return ASK_SNO_WORDS.has(key) || (t.includes("#") && ASK_SNO_HASH.has(key));
  }
  /** Whether column 0 of these rows is an S.No the AI wrote: its header says so and its cells are exactly 1, 2, 3 … */
  function askOwnSno(head, body) {
    return head.length > 1 && askSnoHead(head[0]) && body.length > 0 &&
      body.every((r, i) => String(r[0] || "").replace(/\*/g, "").trim().replace(/[.)]$/, "") === String(i + 1));
  }

  /** The emails a row of a table in the AI's words cites ([2] in any cell, as askInline links it), each once. */
  function askRowCites(cells, ans) {
    const src = (ans && ans.sources) || [], out = [];
    // the row's own email first: the AI puts it in the row's last cell ("| a | b [#id] |")
    const last = [...cells].reverse().find((c) => /\[\d{1,4}\]/.test(String(c || "")));
    for (const c of [last, ...cells]) for (const m of String(c || "").matchAll(/\[(\d{1,4})\]/g)) {
      const x = src[Number(m[1]) - 1];
      if (x && x.item_id !== null && x.item_id !== undefined && !out.includes(x)) out.push(x);
    }
    return out;
  }

  /** The line over a table: its title, and the whole table in a tab of its own (owner, 2026-12-25). Every row stays in the
   *  chat too. href: "" on that page itself. */
  function askTableTop(title, href, what) {
    if (!title && !href) return null;
    return h("div", { class: "chat-table-top" }, title, href ? h("a", { class: "chat-link chat-open-table", href, target: "_blank", rel: "noopener",
      title: "Open the full table in a new tab", "aria-label": `Open full table${what ? `: ${what}` : ""} (opens in a new tab)` }, "Open full table", icon("open")) : null);
  }
  const askTableHref = (sid, aid, q) => `#/f/${sid}/ask/${aid}${q ? `?${new URLSearchParams(q)}` : ""}`;
  /** The tables written in an answer's words, in the order they stand. */
  const askWordTables = (nodes) => nodes.filter((n) => n && n.classList && n.classList.contains("chat-grid-text"));
  /** Each of them with its own "Open full table". */
  function askOpenable(nodes, sid, aid) {
    askWordTables(nodes).forEach((n, k) => n.prepend(askTableTop(null, askTableHref(sid, aid, { words: k }), `table ${k + 1}`)));
    return nodes;
  }

  /** "| a | b |" lines the AI wrote as a table: a real table, every row of it (the header row first, "|---|" lines
   *  skipped), as wide as its widest row (a cell past the header is never dropped), with one S.No column first. */
  function askPipeTable(lines, ans, base) {
    // its delimiter row ("|---|---|") is its second line only: a row of "-" cells further down is a row as written
    let rows = lines.filter((l, i) => !(i === 1 && ASK_DELIM.test(l) && l.includes("-"))).map(askPipeCells);
    if (rows.length < 2) return null;
    if (askOwnSno(rows[0], rows.slice(1))) rows = rows.map((r) => r.slice(1));
    const [head, ...body] = rows;
    const width = Math.max(...rows.map((r) => r.length));
    const at = (r, i) => r[i] || "";
    return h("div", { class: "chat-grid chat-grid-text" }, h("div", { class: "chat-table-wrap chat-table-all", tabindex: "0", role: "region", "aria-label": "Table in the answer" }, h("table", { class: "chat-table" },
      h("thead", null, h("tr", null, h("th", { scope: "col", class: "chat-sno" }, "S.No"), Array.from({ length: width }, (_, i) => h("th", { scope: "col" }, askInline(at(head, i), ans, base))))),
      h("tbody", null, body.map((r, k) => h("tr", askRowOpen(askRowCites(r, ans), base), h("td", { class: "chat-sno" }, num(k + 1)), Array.from({ length: width }, (_, i) => h("td", null, askInline(at(r, i), ans, base)))))))));
  }

  // "1. ", "2) ", "- ", "* ", "• " and the indent before it
  const ASK_ITEM = /^(\s*)(?:([-*•])|(\d{1,3})[.)])\s+(.*)$/;
  // a table's delimiter row (GFM): cells of "-" only, a ":" at either end, its outer "|" optional
  const ASK_DELIM = /^\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?$/;
  // a "|" that is a cell's edge (never an escaped "\|")
  const askHasPipe = (l) => /(^|[^\\])\|/.test(l);
  const ASK_RULE = /^\s*([-*_])(?:\s*\1){2,}\s*$/;

  /** The answer the AI looked up itself, in the shape it wrote it: paragraphs, "## " headings, "- " and "1. "
   *  lists (their own numbers, items indented under another nested, a blank line between items one list),
   *  "| a | b |" tables, "> " quotes, "---" rules, **bold**, *italic* and `code`, and [n] links to the emails it
   *  came from. A dim line says how many details were left out because no email showed them. */
  function askAgentNodes(ans, base) {
    const out = [];
    let para = [], pipe = [], quote = [], lists = [], code = null;
    const flushPara = () => { if (para.length) out.push(h("p", { class: "chat-answer" }, askInline(para.join("\n"), ans, base))); para = []; };
    const flushList = () => { if (lists.length) out.push(lists[0].node); lists = []; };
    const flushPipe = () => { if (pipe.length) out.push(askPipeTable(pipe, ans, base) || h("p", { class: "chat-answer" }, pipe.join("\n"))); pipe = []; };
    const flushQuote = () => { if (quote.length) out.push(h("blockquote", { class: "chat-quote" }, askInline(quote.join("\n"), ans, base))); quote = []; };
    const flush = () => { flushPara(); flushList(); flushPipe(); flushQuote(); };
    const indentOf = (raw) => raw.replace(/\t/g, "    ").length - raw.replace(/\t/g, "    ").trimStart().length;
    const lines = String(ans.text || "").split("\n");
    for (let k = 0; k < lines.length; k++) {
      const raw = lines[k], l = raw.trim();
      // a code block ("```" … "```", "~~~" … "~~~"): its lines exactly as written, in a box of their own, to a fence
      // of the same kind at least as long (as the server reads it: askagent._code_lines)
      if (code) {
        const close = /^(`{3,}|~{3,})\s*$/.exec(l);
        if (close && close[1][0] === code.fence[0] && close[1].length >= code.fence.length) {
          out.push(h("pre", { class: "chat-pre", tabindex: "0" }, h("code", null, code.lines.join("\n"))));
          code = null;
        } else code.lines.push(raw);
        continue;
      }
      const fence = /^(`{3,}|~{3,})/.exec(l);
      if (fence && !(fence[1][0] === "`" && l.slice(fence[1].length).includes("`"))) { flush(); code = { fence: fence[1], lines: [] }; continue; }
      if (!l) {
        // a blank line between two items (or an item and its indented next line) keeps one list going
        const next = lines.slice(k + 1).find((x) => x.trim());
        if (lists.length && next !== undefined && (ASK_ITEM.test(next) && !ASK_RULE.test(next) || indentOf(next) >= 2)) { flushPara(); continue; }
        flush();
        continue;
      }
      // a table: lines that start with "|", or a table written without its outer pipes ("Name | Rate" over
      // "--- | ---"); then each next line with a "|" in it, up to a blank line (as the server reads it)
      if (pipe.length && askHasPipe(l)) { pipe.push(l); continue; }
      const below = k + 1 < lines.length ? lines[k + 1].trim() : "";
      if (/^\|(?:[^|]*\|)+[^|]*$/.test(l) || (askHasPipe(l) && askHasPipe(below) && below.includes("-") && ASK_DELIM.test(below) &&
          askPipeCells(below).length === askPipeCells(l).length)) { flushPara(); flushList(); flushQuote(); pipe.push(l); continue; }
      flushPipe();
      if (ASK_RULE.test(l)) { flush(); out.push(h("hr", { class: "chat-rule" })); continue; }
      const q = /^>\s?(.*)$/.exec(l);
      if (q) { flushPara(); flushList(); quote.push(q[1]); continue; }
      flushQuote();
      // "## Title" (a closing "##" after a space is no part of it; "C#" or "F#" at its end is)
      const head = /^(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/.exec(l);
      if (head) {
        flush();
        out.push(h("p", { class: `chat-answer-h chat-h${Math.min(head[1].length, 4)}`, role: "heading", "aria-level": String(Math.min(head[1].length + 1, 6)) },
          askInline(head[2], ans, base)));
        continue;
      }
      const item = ASK_ITEM.exec(raw.replace(/\t/g, "    "));
      if (item) {
        flushPara();
        const ind = item[1].length, ordered = item[3] !== undefined;
        while (lists.length > 1 && ind < lists[lists.length - 1].indent - 1) lists.pop();
        let top = lists[lists.length - 1];
        if (top && ind >= top.indent + 2 && top.last) {
          // indented under the item above: a list of its own inside that item
          const node = h(ordered ? "ol" : "ul", { class: "chat-list", start: ordered && Number(item[3]) !== 1 ? item[3] : null });
          top.last.append(node);
          top = { ordered, node, indent: ind, last: null };
          lists.push(top);
        } else if (!top || top.ordered !== ordered) {
          const node = h(ordered ? "ol" : "ul", { class: "chat-list", start: ordered && Number(item[3]) !== 1 ? item[3] : null });
          if (top && lists.length > 1) {
            lists.pop();
            lists[lists.length - 1].last.append(node);
          } else flushList();
          top = { ordered, node, indent: ind, last: null };
          lists.push(top);
        }
        top.last = h("li", null, askInline(item[4], ans, base));
        top.node.append(top.last);
        continue;
      }
      const deepest = lists[lists.length - 1];
      if (deepest && deepest.last && indentOf(raw) >= 2) {
        // an item's next line, indented under it
        deepest.last.append(h("br"), ...askInline(l, ans, base));
        continue;
      }
      flushList();
      para.push(l);
    }
    flush();
    // a code block the answer left open: its lines all the same
    if (code) out.push(h("pre", { class: "chat-pre", tabindex: "0" }, h("code", null, code.lines.join("\n"))));
    return out;
  }

  // ---------------------------------------------------------------- answer v2: the AI's words with blocks in them
  // docs/ask-answer-contract.md. The AI's markdown is drawn as askAgentNodes draws it; a line of its own such as
  // "[[table:rs_3]]" is where that block goes. A marker naming no block draws nothing; a block no marker names comes
  // after the words (tables, then charts, then files). Every value is set as text, never as HTML.
  const ASK_V2_MARK = /^\s*\[\[([a-z]{1,20}):([A-Za-z0-9_.-]{1,120})\]\]\s*$/;
  const ASK_V2_KINDS = { table: "tables", chart: "charts", file: "files" };
  const ASK_V2_PAGE = 500;           // rows asked for at a time as a table scrolls (the server gives at most 2,000)
  const ASK_V2_ALL = 2000;           // rows asked for at a time by "Show all"
  const ASK_V2_ROW_H = 37;           // a row's height before it is measured (one line of text)
  const ASK_V2_OVER = 700;           // pixels of rows drawn above and below the part of a table in view
  const ASK_V2_FLAGS = {
    by_name: "Filled from the mailbox's contacts by name",
    conflict: "Sources disagree on this value",
    unverified: "Not found word for word in its email",
  };
  // the chart colours of charts.py (PALETTE, PALETTE_DARK), used only when a chart names none
  const ASK_V2_PALETTE = ["#257DE0", "#F47230", "#00B894", "#F2A600", "#EE7FAC", "#008A17", "#6A4CE2", "#EC4647"];
  const ASK_V2_PALETTE_DARK = ["#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#0AAC23", "#9887EF", "#EB6263"];
  const ASK_V2_OTHER = ["#8C8C8C", "#7A7A7A"];
  /** Custom properties and sizes set through the style object: the site's content security policy refuses style
   *  attributes, never the CSSOM. */
  function askStyle(node, props) {
    for (const [k, v] of Object.entries(props)) node.style.setProperty(k, String(v));
    return node;
  }
  const askHex = (c, k, dark) => (/^#[0-9a-fA-F]{3,8}$/.test(String(c || "")) ? c : (dark ? ASK_V2_PALETTE_DARK : ASK_V2_PALETTE)[k % 8]);

  /** The answer's text as pieces in order: {text} (the AI's words) and {type, id} (a marker). A marker line inside a
   *  ``` or ~~~ code block is code, as written. */
  function askV2Parts(text) {
    const out = [];
    let words = [], fence = null;
    for (const line of String(text || "").split("\n")) {
      const l = line.trim(), f = /^(`{3,}|~{3,})/.exec(l);
      if (fence) {
        if (f && f[1][0] === fence[0] && f[1].length >= fence.length && !l.slice(f[1].length).trim()) fence = null;
      } else if (f && !(f[1][0] === "`" && l.slice(f[1].length).includes("`"))) fence = f[1];
      const m = !fence && !f ? ASK_V2_MARK.exec(line) : null;
      if (m) {
        if (words.length) out.push({ text: words.join("\n") });
        words = [];
        out.push({ type: m[1], id: m[2] });
      } else words.push(line);
    }
    if (words.length) out.push({ text: words.join("\n") });
    return out;
  }

  /** "12 KB · Excel workbook" for a file card. */
  function askV2FileKind(name, media) {
    const ext = (/\.([A-Za-z0-9]{1,6})$/.exec(String(name || "")) || [])[1];
    const words = { xlsx: "Excel workbook", xls: "Excel workbook", csv: "CSV file", pdf: "PDF", docx: "Word document",
      doc: "Word document", json: "JSON file", txt: "Text file", md: "Markdown file", html: "Web page", zip: "Zip file",
      png: "Picture", svg: "Picture", pptx: "PowerPoint" };
    return words[String(ext || "").toLowerCase()] || (/^image\//.test(media || "") ? "Picture" : "");
  }

  // ---------------------------------------------------------------- a table block: every row, drawn as it scrolls
  /** A table of a result set, in the chat: S.No first, every row (pages of /results loaded as the table comes into
   *  view and as it scrolls, or all at once with "Show all"), a row click opening that row's email in a new tab.
   *  Only the rows near the part in view are in the page at a time, so 10,000 rows scroll as smoothly as 10; the
   *  rows' real heights are measured as they are drawn, and the place being read is kept when they differ.
   *  opts: { url, block, base, key, root (the chat's scrolling box), open (the address of its own page) }. Returns { node, restore }. */
  function askV2Table(opts) {
    const block = opts.block || {};
    let cols = Array.isArray(block.columns) ? block.columns.map(String) : [];
    let total = Math.max(0, Number(block.total) || 0);
    let rows = [], heights = [], cum = null, loaded = 0, err = "", all = false, seen = false, top = 0, left = 0;
    const busy = new Set();          // pages being loaded
    let range = null, frame = 0, widths = null;
    const head = h("thead"), body = h("tbody");
    const colgroup = h("colgroup");
    const table = h("table", { class: "chat-table v2-table" }, colgroup, head, body);
    const label = `${block.title || "Table"}, ${plural(total, "row")}`;
    const wrap = h("div", { class: "chat-table-wrap v2-wrap", tabindex: "0", role: "region", "aria-label": label,
      onscroll: () => { top = wrap.scrollTop; left = wrap.scrollLeft; schedule(); } }, table);
    const count = h("span", { class: "chat-grid-count" });
    const showAll = h("button", { class: "chat-link", type: "button", dataset: { key: `v2all-${opts.key || ""}` }, onclick: () => loadAll() }, "Show all");
    const side = h("span", { class: "chat-grid-side", hidden: true });
    const error = h("span", { class: "chat-error", role: "alert" });
    const again = h("button", { class: "chat-link", type: "button", hidden: true, onclick: () => { err = ""; draw(); } }, "Try again");
    const foot = h("div", { class: "chat-grid-foot" }, count, showAll, side, error, again);
    const flags = block.flags || {};
    const said = [["by_name", "filled from contacts by name"], ["conflict", "where sources disagree"],
      ["unverified", "not found word for word in their email"]].filter(([k]) => Number(flags[k]) > 0)
      .map(([k, w]) => `${num(flags[k])} ${w}`);
    const cover = [block.coverage ? String(block.coverage) : "", block.note ? String(block.note) : "",
      said.length ? `Dotted underline: ${said.join(", ")}` : ""].filter(Boolean);
    const title = block.title ? h("p", { class: "v2-title", role: "heading", "aria-level": "3" }, String(block.title)) : null;
    const node = h("div", { class: "chat-grid v2-grid" }, askTableTop(title, opts.open || "", block.title ? String(block.title) : ""), wrap, foot,
      cover.length ? h("p", { class: "chat-stats v2-cover" }, cover.join(" · ")) : null);

    const sno = () => `${Math.max(58, String(num(total)).length * 8 + 30)}px`;
    function header() {
      table.style.setProperty("--sno-w", sno());
      table.setAttribute("aria-rowcount", String(total + 1));
      head.replaceChildren(h("tr", { "aria-rowindex": "1" }, h("th", { scope: "col", class: "chat-sno" }, "S.No"),
        cols.map((c) => h("th", { scope: "col" }, c))));
    }
    /** Column widths from the header and the first rows loaded, set once, so they never jump as other rows are
     *  drawn: as wide as the longer of the heading's longest word and most of the cells, 6 to 40 characters. */
    function setWidths() {
      if (widths || !loaded) return;
      const sample = rows.filter(Boolean).slice(0, ASK_V2_PAGE);
      widths = cols.map((c, k) => {
        // of the cells that hold something: a column mostly blank is as wide as the values it does hold
        const lens = sample.map((r) => Math.min(60, String(((r.cells || [])[k]) ?? "").split("\n").reduce((a, x) => Math.max(a, x.length), 0)))
          .filter((n) => n > 0).sort((a, b) => a - b);
        const p90 = lens.length ? lens[Math.min(lens.length - 1, Math.floor(lens.length * 0.9))] : 0;
        const word = String(c).split(/\s+/).reduce((a, x) => Math.max(a, x.length), 0);
        return Math.max(6, Math.min(40, Math.max(word + 1, p90 + 1, Math.min(String(c).length, 18))));
      });
      colgroup.replaceChildren(askStyle(h("col"), { width: sno() }), ...widths.map((w) => askStyle(h("col"), { width: `calc(${w}ch + 28px)` })));
      table.classList.add("v2-fixed");
      table.style.width = `calc(${widths.reduce((a, w) => a + w, 0)}ch + ${widths.length * 28}px + ${sno()})`;
    }
    function sums() {
      if (cum) return cum;
      cum = new Float64Array(total + 1);
      for (let i = 0; i < total; i++) cum[i + 1] = cum[i] + (heights[i] || ASK_V2_ROW_H);
      return cum;
    }
    /** The row at a height from the top of the rows (binary search over the running heights). */
    function rowAt(y) {
      const c = sums();
      let lo = 0, hi = total;
      while (lo < hi) { const mid = (lo + hi) >> 1; if (c[mid + 1] <= y) lo = mid + 1; else hi = mid; }
      return Math.min(lo, Math.max(0, total - 1));
    }
    function cell(r, k) {
      const v = (r.cells || [])[k];
      const text = v === null || v === undefined ? "" : String(v);
      const flag = String((r.flags || [])[k] || "ok");
      const words = ASK_V2_FLAGS[flag];
      const also = Array.isArray(r.also) && Array.isArray(r.also[k]) ? r.also[k].filter((x) => x !== null && x !== "").map(String) : [];
      const note = Array.isArray(r.notes) && typeof r.notes[k] === "string" ? r.notes[k] : "";
      const tip = words ? words + (also.length ? `. Also found: ${also.join(", ")}` : "") + (note ? `. ${note}` : "") : (note || null);
      const lines = text.split("\n").flatMap((x, j) => (j ? [h("br"), x] : [x]));
      if (!words) return h("td", { class: flag === "missing" || !text ? "dim" : null, title: tip }, lines);
      return h("td", { class: `v2-flag v2-${flag}`, title: tip }, h("span", { class: "v2-flagged" }, lines), askSr(` (${tip})`));
    }
    function rowNode(i) {
      const r = rows[i];
      if (!r) {
        return h("tr", { class: "v2-wait", "aria-rowindex": String(i + 2) }, h("td", { class: "chat-sno" }, num(i + 1)),
          cols.map((_, k) => h("td", { class: "dim" }, k ? "" : "Loading…")));
      }
      const item = r.item ?? ((r.items || []).find((x) => Array.isArray(x) && x.length) || [])[0];
      const open = item !== null && item !== undefined ? askRowOpen([{ item_id: item }], opts.base) : {};
      return h("tr", Object.assign({ "aria-rowindex": String(i + 2) }, open), h("td", { class: "chat-sno" }, num(i + 1)),
        cols.map((_, k) => cell(r, k)));
    }
    const pad = (px) => h("tr", { class: "v2-pad", "aria-hidden": "true" }, askStyle(h("td", { colspan: String(cols.length + 1) }), { height: `${px}px` }));
    function schedule() { if (!frame) frame = requestAnimationFrame(() => { frame = 0; draw(); }); }

    async function load(offset, limit) {
      const pages = [];
      for (let p = Math.floor(offset / ASK_V2_PAGE); p * ASK_V2_PAGE < offset + limit; p++) pages.push(p);
      pages.forEach((p) => busy.add(p));
      try {
        const r = await api(`${opts.url}?offset=${offset}&limit=${limit}`);
        if (Array.isArray(r.columns) && r.columns.length && !cols.length) cols = r.columns.map(String);
        const t = Math.max(0, Number(r.total) || 0);
        if (t !== total) {
          total = t;
          rows.length = Math.min(rows.length, total);
          heights.length = Math.min(heights.length, total);
          loaded = rows.filter(Boolean).length;
          range = null;
          header();
        }
        (r.rows || []).forEach((row, j) => {
          const i = (Number.isInteger(r.offset) ? r.offset : offset) + j;
          if (i >= total) return;
          if (!rows[i]) loaded++;
          rows[i] = row;
        });
        cum = null;
        err = "";
        for (let i = offset; i < Math.min(total, offset + limit); i++) if (!rows[i]) { err = "Some rows did not load."; break; }
      } catch (e) {
        err = "Some rows did not load.";
      } finally {
        pages.forEach((p) => busy.delete(p));
      }
      setWidths();
      range = null;
      draw();
    }
    /** Every row not loaded yet, in turn ("Show all"). */
    async function loadAll() {
      if (all) return;
      all = true;
      err = "";
      seen = true;
      draw();
      let at = 0;
      while (at < total && !err) {
        while (at < total && rows[at]) at++;
        if (at >= total) break;
        const lo = Math.floor(at / ASK_V2_PAGE) * ASK_V2_PAGE;
        if (busy.has(lo / ASK_V2_PAGE)) { await sleep(120); continue; }
        await load(lo, ASK_V2_ALL);
        if (!rows[at]) { err = err || "Some rows did not load."; break; }
      }
      all = false;
      draw();
    }
    function need(a, b) {
      if (err) return;
      for (let p = Math.floor(a / ASK_V2_PAGE); p <= Math.floor(Math.max(a, b - 1) / ASK_V2_PAGE); p++) {
        const lo = p * ASK_V2_PAGE, hi = Math.min(total, lo + ASK_V2_PAGE);
        if (lo >= total || busy.has(p) || busy.size >= 2) continue;
        let gap = false;
        for (let i = lo; i < hi; i++) if (!rows[i]) { gap = true; break; }
        if (gap) load(lo, ASK_V2_PAGE);
      }
    }
    /** Draws the rows near the part in view, keeping the row at the top of the view where it was. */
    function draw() {
      if (!seen) {
        // not in view yet: the room its first rows take, so the chat does not jump when they come
        if (!body.firstChild && total) body.replaceChildren(pad(Math.min(total, 12) * ASK_V2_ROW_H));
        countText();
        return;
      }
      const view = wrap.clientHeight || 560;
      const y = wrap.scrollTop;
      const a = total ? rowAt(Math.max(0, y - ASK_V2_OVER)) : 0;
      const b = total ? rowAt(y + view + ASK_V2_OVER) + 1 : 0;
      need(a, b);
      const key = [a, b, loaded, total, cols.length].join(",");
      if (range !== key) {
        range = key;
        const c = sums();
        const anchor = total ? rowAt(y) : 0, offset = total ? y - c[anchor] : 0;
        const kids = [];
        if (c[a] > 0) kids.push(pad(c[a]));
        for (let i = a; i < b; i++) kids.push(rowNode(i));
        if (c[total] - c[b] > 0) kids.push(pad(c[total] - c[b]));
        body.replaceChildren(...kids);
        // the real heights of the rows drawn, and the row at the top of the view kept in its place
        const first = c[a] > 0 ? 1 : 0;
        let changed = false;
        for (let i = a; i < b; i++) {
          const tr = body.children[first + i - a];
          const ht = tr ? tr.getBoundingClientRect().height : 0;
          if (ht > 0 && Math.abs((heights[i] || ASK_V2_ROW_H) - ht) > 0.5) { heights[i] = ht; changed = true; }
        }
        if (changed) {
          cum = null;
          const c2 = sums();
          const padTop = body.firstChild && body.firstChild.classList.contains("v2-pad") ? body.firstChild.firstChild : null;
          if (padTop) padTop.style.height = `${c2[a]}px`;
          const padEnd = body.lastChild && body.lastChild.classList.contains("v2-pad") && body.lastChild !== body.firstChild ? body.lastChild.firstChild : null;
          if (padEnd) padEnd.style.height = `${c2[total] - c2[b]}px`;
          const want = c2[anchor] + offset;
          if (total && Math.abs(want - y) > 1 && y > 0) { wrap.scrollTop = want; top = want; }
        }
      }
      countText();
      side.hidden = wrap.scrollWidth <= wrap.clientWidth + 4;
      side.textContent = `Scroll sideways for all ${plural(cols.length, "column")}`;
    }
    function countText() {
      const every = total > 0 && loaded >= total;
      count.textContent = !total ? "No rows" : every ? (block.unfinished ? `${plural(total, "row")} found so far` : `All ${plural(total, "row")}`) : `${num(loaded)} of ${plural(total, "row")} loaded`;
      showAll.hidden = every || !total;
      showAll.disabled = all;
      showAll.textContent = all ? "Loading every row…" : "Show all";
      error.textContent = err;
      again.hidden = !err;
    }
    header();
    // the first rows are asked for when the table comes into view (or at once, where the browser cannot tell)
    const start = () => { if (!seen) { seen = true; range = null; draw(); } };
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { io.disconnect(); start(); } },
        { root: opts.root || null, rootMargin: "600px 0px" });
      io.observe(wrap);
    } else setTimeout(start, 0);
    if ("ResizeObserver" in window) new ResizeObserver(() => { if (seen) { range = null; schedule(); } }).observe(wrap);
    draw();
    return {
      node,
      /** Put back where it was read after the chat drew its answer again (a node put back scrolls to its top). */
      restore() {
        if (wrap.scrollTop !== top) wrap.scrollTop = top;
        if (wrap.scrollLeft !== left) wrap.scrollLeft = left;
        if (seen) { range = null; draw(); }
      },
      rows: () => rows,
    };
  }

  // ---------------------------------------------------------------- a chart block, drawn as SVG
  /** A value as its format writes it: "1,250", "$1,250.00", "25.0%". f: {type, decimals, symbol}. */
  function askV2Value(v, f) {
    if (v === null || v === undefined || v === "") return "";
    if (typeof v !== "number" || !isFinite(v)) return String(v);
    f = f || {};
    const kind = f.type || "number";
    let p = Number.isInteger(f.decimals) ? f.decimals : kind === "percent" ? 1 : kind === "currency" ? 2 : Number.isInteger(v) ? 0 : 2;
    p = Math.max(0, Math.min(6, p));
    const fmt = (x) => x.toLocaleString(undefined, { minimumFractionDigits: p, maximumFractionDigits: p });
    if (kind === "percent") return `${fmt(v * 100)}%`;
    const s = fmt(Math.abs(v));
    return (v < 0 ? "-" : "") + (kind === "currency" ? String(f.symbol || "$") : "") + s;
  }
  /** An axis tick, one style per axis: in full under 10,000, else 10K, 1.2M, 3B (as charts.NumberFormat.compact). */
  function askV2Tick(v, f, step, topV) {
    f = f || {};
    const dec = (s) => { if (!(s > 0) || s >= 1) return 0; return Math.min(4, Math.ceil(-Math.log10(s) - 1e-9)); };
    const fmt = (x, d) => x.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
    if (f.type === "percent") return `${fmt(v * 100, dec(step * 100))}%`;
    const sym = f.type === "currency" ? String(f.symbol || "$") : "", sign = v < 0 ? "-" : "";
    if (v === 0) return `${sym}0`;
    const t = Math.max(Math.abs(topV), Math.abs(v));
    for (const [div, unit] of [[1e12, "T"], [1e9, "B"], [1e6, "M"], [1e3, "K"]]) {
      if (t >= 10000 && t >= div) return `${sign}${sym}${fmt(Math.abs(v) / div, dec(step / div))}${unit}`;
    }
    return `${sign}${sym}${fmt(Math.abs(v), dec(step))}`;
  }
  /** Round ticks covering lo to hi (and zero), about `n` of them. */
  function askV2Ticks(lo, hi, n = 5) {
    lo = Math.min(0, lo); hi = Math.max(0, hi);
    if (hi === lo) hi = lo + 1;
    const raw = (hi - lo) / Math.max(1, n - 1), p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
    const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
    const a = Math.floor(lo / step + 1e-9) * step, b = Math.ceil(hi / step - 1e-9) * step;
    const ticks = [];
    for (let v = a; v <= b + step / 2; v += step) ticks.push(Math.abs(v) < step / 1e6 ? 0 : v);
    return { ticks, step, lo: a, hi: b };
  }
  const askV2Len = (s) => String(s).length * 6.6;     // the width of a 12px label, near enough to lay out by

  /** The chart's data as a table (charts.Chart.table): the category, then one column per series ("Other" last);
   *  scatter: the series (when several), x and y. */
  function askV2ChartTable(c) {
    const series = (c.series || []).slice().sort((x, y) => (x.other ? 1 : 0) - (y.other ? 1 : 0));
    const yf = (c.y || {}).format;
    if (c.type === "scatter") {
      const many = series.length > 1, xf = (c.x || {}).format;
      const headCols = (many ? ["Series"] : []).concat([(c.x || {}).label || "X", (c.y || {}).label || "Y"]);
      const body = [];
      for (const s of series) for (const [x, y] of s.points || []) body.push((many ? [s.name] : []).concat([xf ? askV2Value(x, xf) : String(x), askV2Value(y, yf)]));
      return [headCols, body];
    }
    const headCols = [(c.x || {}).label || "Category"].concat(series.map((s) => String(s.name || "")));
    return [headCols, (c.labels || []).map((lab, i) => [String(lab)].concat(series.map((s) => askV2Value((s.values || [])[i], yf))))];
  }

  /** A chart block: an accessible SVG (one value axis, the chart's own colours in order, thin marks, a legend for
   *  two or more series, the values on hover, focus and the arrow keys) and a switch to its data as a table.
   *  Redrawn at the width it has. Returns { node, restore }. */
  function askV2Chart(c, key) {
    c = c || {};
    const type = ["bar", "column", "line", "area", "scatter", "pie"].includes(c.type) ? c.type : "column";
    const series = (c.series || []).map((s, k) => ({ name: String(s.name || ""), other: !!s.other,
      values: (s.values || []).map((v) => (typeof v === "number" && isFinite(v) ? v : null)),
      points: (s.points || []).filter((p) => Array.isArray(p) && isFinite(p[0]) && isFinite(p[1])),
      c: s.other ? ASK_V2_OTHER[0] : askHex(s.color, k, false), cd: s.other ? ASK_V2_OTHER[1] : askHex(s.color_dark, k, true) }));
    const labels = (c.labels || []).map(String);
    const yf = (c.y || {}).format || {}, xf = (c.x || {}).format || null;
    const title = String(c.title || "Chart");
    const stack = !!c.stacked && series.length > 1 && type !== "scatter" && type !== "pie";
    const plot = h("div", { class: "v2c-plot", tabindex: "0", role: "img" });
    const tip = h("div", { class: "chart-tip v2c-tip", hidden: true, role: "status" });
    const box = h("div", { class: "v2c-box" }, plot, tip);
    const pieColors = (c.colors || []).map((x, k) => askHex(x, k, false)), pieDark = (c.colors_dark || []).map((x, k) => askHex(x, k, true));
    const legendItems = type === "pie"
      ? labels.map((l, k) => [l, pieColors[k] || askHex(null, k, false), pieDark[k] || askHex(null, k, true)])
      : series.length > 1 ? series.map((s) => [s.name, s.c, s.cd]) : [];
    const legend = legendItems.length ? h("ul", { class: "v2c-legend", "aria-label": "Legend" }, legendItems.map(([n, l, d]) =>
      h("li", null, askStyle(h("span", { class: "v2c-key", "aria-hidden": "true" }), { "--c": l, "--cd": d }), n))) : null;
    const [tHead, tBody] = askV2ChartTable(Object.assign({}, c, { series: c.series || [] }));
    const tableBox = h("div", { class: "chat-table-wrap v2c-table", hidden: true, tabindex: "0", role: "region", "aria-label": `${title}, the data` },
      h("table", { class: "chat-table" }, h("thead", null, h("tr", null, tHead.map((x) => h("th", { scope: "col" }, x)))),
        h("tbody", null, tBody.map((r) => h("tr", null, r.map((x, i) => h("td", { class: i ? "v2-num" : null }, x)))))));
    let asTable = false;
    const flip = h("button", { class: "chat-link v2c-flip", type: "button", "aria-pressed": "false", dataset: { key: `v2flip-${key || ""}` },
      onclick: () => { asTable = !asTable; show(); } }, "Table");
    const notes = (c.notes || []).filter(Boolean).map((n) => h("p", { class: "chat-stats" }, String(n)));
    const node = h("figure", { class: "v2-chart" },
      h("figcaption", { class: "v2c-head" }, h("span", { class: "v2-title" }, title), flip), legend, box, tableBox, ...notes);
    function show() {
      box.hidden = asTable;
      if (legend) legend.hidden = asTable;
      tableBox.hidden = !asTable;
      flip.textContent = asTable ? "Chart" : "Table";
      flip.setAttribute("aria-pressed", String(asTable));
      flip.setAttribute("aria-label", asTable ? "Show the chart" : "Show the chart's data as a table");
    }
    show();

    // what each point of the chart says, for the tooltip and the arrow keys
    let spots = [], cur = -1, width = 0;
    const say = (i) => spots[i] && spots[i].text;
    function mark(i) {
      for (const n of plot.querySelectorAll(".on")) n.classList.remove("on");
      cur = i;
      if (i < 0 || !spots[i]) { tip.hidden = true; return; }
      for (const n of spots[i].nodes || []) n.classList.add("on");
      tip.replaceChildren(...spots[i].text.split("\n").flatMap((x, j) => (j ? [h("br"), x] : [x])));
      tip.hidden = false;
      const half = tip.offsetWidth / 2, sp = spots[i];
      // beside the end of a bar laid sideways (over it, it would hide the next row's name); else above the mark
      const x = sp.side ? sp.x + half + 6 : sp.x, y = sp.side ? sp.y + tip.offsetHeight / 2 : sp.y;
      tip.style.left = `${Math.max(half + 2, Math.min(box.clientWidth - half - 2, x))}px`;
      tip.style.top = `${Math.max(tip.offsetHeight + 4, y)}px`;
    }
    plot.addEventListener("keydown", (e) => {
      const next = { ArrowRight: cur + 1, ArrowDown: cur + 1, ArrowLeft: cur - 1, ArrowUp: cur - 1, Home: 0, End: spots.length - 1 }[e.key];
      if (e.key === "Escape") { mark(-1); return; }
      if (next === undefined || !spots.length) return;
      e.preventDefault();
      mark(Math.max(0, Math.min(spots.length - 1, cur < 0 ? 0 : next)));
    });
    plot.addEventListener("blur", () => mark(-1));
    plot.addEventListener("mouseleave", () => mark(-1));

    // a mark in its series' colour: the light one, or the dark one in dark mode (app.css)
    const S = (tag, attrs, ...kids) => {
      const { paint, ...rest } = attrs || {};
      const n = svgNode(tag, rest, ...kids);
      if (paint) askStyle(n, { "--c": paint[0], "--cd": paint[1] });
      return n;
    };
    const fillOf = (l, d) => ({ class: "v2c-fill", paint: [l, d] });
    const txt = (x, y, s, anchor, cls) => S("text", { x, y, "text-anchor": anchor || "start", class: cls || "v2c-tick" }, s);
    /** A bar from v0 to v1 along its value axis, its data end a little rounded. */
    function bar(horizontal, at, thick, p0, p1) {
      const r = Math.min(2, thick / 2, Math.abs(p1 - p0) / 2);
      if (horizontal) {
        const [a, b] = [Math.min(p0, p1), Math.max(p0, p1)], end = p1 >= p0;
        return end
          ? `M${a} ${at}H${b - r}Q${b} ${at} ${b} ${at + r}V${at + thick - r}Q${b} ${at + thick} ${b - r} ${at + thick}H${a}Z`
          : `M${b} ${at}H${a + r}Q${a} ${at} ${a} ${at + r}V${at + thick - r}Q${a} ${at + thick} ${a + r} ${at + thick}H${b}Z`;
      }
      const [a, b] = [Math.min(p0, p1), Math.max(p0, p1)], up = p1 <= p0;     // y grows down
      return up
        ? `M${at} ${b}V${a + r}Q${at} ${a} ${at + r} ${a}H${at + thick - r}Q${at + thick} ${a} ${at + thick} ${a + r}V${b}Z`
        : `M${at} ${a}V${b - r}Q${at} ${b} ${at + r} ${b}H${at + thick - r}Q${at + thick} ${b} ${at + thick} ${b - r}V${a}Z`;
    }
    function draw() {
      const W = Math.max(260, Math.floor(plot.clientWidth || box.clientWidth || 600));
      if (Math.abs(W - width) < 2 && plot.firstChild) return;
      width = W;
      spots = [];
      cur = -1;
      tip.hidden = true;
      const svg = S("svg", { class: "v2c-svg", width: W, "aria-hidden": "true", focusable: "false",
        "font-family": "Segoe UI, -apple-system, Helvetica Neue, Roboto, Arial, sans-serif" });
      let H = 0;
      const n = labels.length;
      const lineFor = (i) => [labels[i]].concat(series.map((s) => `${s.name || (c.y || {}).label || "Value"}: ${askV2Value(s.values[i], yf) || "no value"}`)).join("\n");
      if (type === "pie") {
        const vals = ((series[0] || {}).values || []).map((v) => Math.max(0, v || 0));
        const sum = vals.reduce((a, b) => a + b, 0) || 1;
        const R = Math.min(W, 320) / 2 - 8, cx = W / 2, cy = R + 8;
        H = cy * 2;
        let a0 = -Math.PI / 2;
        vals.forEach((v, i) => {
          if (!(v > 0)) return;
          const a1 = a0 + (v / sum) * Math.PI * 2, big = a1 - a0 > Math.PI ? 1 : 0;
          const p = (a) => `${cx + R * Math.cos(a)} ${cy + R * Math.sin(a)}`;
          const d = vals.filter((x) => x > 0).length === 1 ? `M${cx - R} ${cy}a${R} ${R} 0 1 0 ${2 * R} 0a${R} ${R} 0 1 0 ${-2 * R} 0Z`
            : `M${cx} ${cy}L${p(a0)}A${R} ${R} 0 ${big} 1 ${p(a1)}Z`;
          const slice = S("path", Object.assign({ d }, fillOf(pieColors[i] || askHex(null, i), pieDark[i] || askHex(null, i, true)), { class: "v2c-fill v2c-slice" }));
          svg.append(slice);
          const mid = (a0 + a1) / 2;
          spots.push({ nodes: [slice], x: cx + R * 0.6 * Math.cos(mid), y: cy + R * 0.6 * Math.sin(mid),
            text: `${labels[i]}\n${askV2Value(v, yf)} (${(100 * v / sum).toLocaleString(undefined, { maximumFractionDigits: 1 })}%)` });
          slice.addEventListener("mouseenter", () => mark(spots.findIndex((s) => s.nodes[0] === slice)));
          a0 = a1;
        });
      } else if (type === "bar") {
        // categories down the side, values along: room for long names
        const thick = Math.min(24, Math.max(4, stack ? 18 : 18 / Math.max(1, series.length) * 1.2));
        const rowH = Math.max(28, (stack ? thick : thick * series.length) + 10);
        const lab = Math.min(W * 0.38, Math.max(40, ...labels.map(askV2Len)) + 8);
        const left = lab + 6, right = 16, topY = 24, plotW = W - left - right;
        H = topY + n * rowH + 8;
        const vals = stackVals();
        const ax = askV2Ticks(vals.lo, vals.hi, Math.max(2, Math.min(6, Math.floor(plotW / 80))));
        const X = (v) => left + ((v - ax.lo) / (ax.hi - ax.lo)) * plotW;
        for (const t of ax.ticks) {
          svg.append(S("line", { class: t === 0 ? "v2c-base" : "v2c-grid", x1: X(t), x2: X(t), y1: topY - 4, y2: H - 8 }));
          svg.append(txt(X(t), 14, askV2Tick(t, yf, ax.step, Math.max(Math.abs(ax.lo), Math.abs(ax.hi))), "middle"));
        }
        labels.forEach((l, i) => {
          const y0 = topY + i * rowH;
          const short = askV2Len(l) > lab - 8 ? l.slice(0, Math.max(3, Math.floor((lab - 14) / 6.6))) + "…" : l;
          svg.append(S("text", { x: lab, y: y0 + rowH / 2 + 4, "text-anchor": "end", class: "v2c-label" }, short));
          const nodes = [];
          let pos = 0, neg = 0;
          series.forEach((s, k) => {
            const v = s.values[i];
            if (v === null) return;
            let a, b, at;
            if (stack) { const base = v >= 0 ? pos : neg; a = X(base); b = X(base + v); if (v >= 0) pos += v; else neg += v; at = y0 + (rowH - thick) / 2; }
            else { a = X(0); b = X(v); at = y0 + (rowH - thick * series.length) / 2 + k * thick; }
            const p = S("path", Object.assign({ d: bar(true, at, stack ? thick : Math.max(1, thick - 1), a, b) }, fillOf(s.c, s.cd)));
            if (stack) p.classList.add("v2c-gap");
            nodes.push(p);
            svg.append(p);
          });
          const hit = S("rect", { class: "v2c-hit", x: 0, y: y0, width: W, height: rowH });
          svg.append(hit);
          const k = spots.length;
          const end = stack ? pos : Math.max(0, ...series.map((s) => s.values[i] || 0));
          spots.push({ nodes, side: true, x: X(end), y: y0 + rowH / 2, text: lineFor(i) });
          hit.addEventListener("mouseenter", () => mark(k));
        });
      } else if (type === "scatter") {
        const pts = series.flatMap((s) => s.points);
        const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
        const H0 = 260, topY = 12, bottom = 30;
        const ay = askV2Ticks(Math.min(...ys, 0), Math.max(...ys, 0));
        const lo = Math.min(...xs), hi = Math.max(...xs);
        const axx = askV2Ticks(lo === hi ? lo - 1 : lo, lo === hi ? hi + 1 : hi, Math.max(2, Math.min(6, Math.floor(W / 90))));
        const left = Math.max(...ay.ticks.map((t) => askV2Len(askV2Tick(t, yf, ay.step, ay.hi)))) + 12, right = 16;
        const plotW = W - left - right, plotH = H0 - topY - bottom;
        H = H0;
        const X = (v) => left + ((v - axx.lo) / (axx.hi - axx.lo)) * plotW, Y = (v) => topY + plotH - ((v - ay.lo) / (ay.hi - ay.lo)) * plotH;
        for (const t of ay.ticks) {
          svg.append(S("line", { class: t === 0 ? "v2c-base" : "v2c-grid", x1: left, x2: W - right, y1: Y(t), y2: Y(t) }));
          svg.append(txt(left - 6, Y(t) + 4, askV2Tick(t, yf, ay.step, Math.max(Math.abs(ay.lo), Math.abs(ay.hi))), "end"));
        }
        for (const t of axx.ticks) svg.append(txt(X(t), H - 10, xf ? askV2Tick(t, xf, axx.step, Math.max(Math.abs(axx.lo), Math.abs(axx.hi))) : String(t), "middle"));
        series.forEach((s) => s.points.forEach(([x, y]) => {
          const dot = S("circle", Object.assign({ cx: X(x), cy: Y(y), r: 4 }, fillOf(s.c, s.cd), { class: "v2c-fill v2c-dot" }));
          svg.append(dot);
          const k = spots.length;
          spots.push({ nodes: [dot], x: X(x), y: Y(y) - 6,
            text: `${series.length > 1 ? s.name + "\n" : ""}${(c.x || {}).label || "X"}: ${xf ? askV2Value(x, xf) : x}\n${(c.y || {}).label || "Y"}: ${askV2Value(y, yf)}` });
          dot.addEventListener("mouseenter", () => mark(k));
        }));
      } else {
        // column, line, area: categories along, one value axis up the side
        const H0 = W < 480 ? 220 : 260, topY = 12, bottom = 30;
        const vals = stackVals();
        const ay = askV2Ticks(vals.lo, vals.hi);
        const tickText = (t) => askV2Tick(t, yf, ay.step, Math.max(Math.abs(ay.lo), Math.abs(ay.hi)));
        const left = Math.max(...ay.ticks.map((t) => askV2Len(tickText(t)))) + 12, right = 12;
        const plotW = W - left - right, plotH = H0 - topY - bottom;
        H = H0;
        const band = plotW / Math.max(1, n);
        const Y = (v) => topY + plotH - ((v - ay.lo) / (ay.hi - ay.lo)) * plotH;
        const cx = (i) => left + band * i + band / 2;
        for (const t of ay.ticks) {
          svg.append(S("line", { class: t === 0 ? "v2c-base" : "v2c-grid", x1: left, x2: W - right, y1: Y(t), y2: Y(t) }));
          svg.append(txt(left - 6, Y(t) + 4, tickText(t), "end"));
        }
        // x labels: as many as fit without touching
        const widest = Math.max(1, ...labels.map(askV2Len)) + 10;
        const every = Math.max(1, Math.ceil(widest / band));
        labels.forEach((l, i) => {
          if (i % every) return;
          const room = band * every - 6;
          const short = askV2Len(l) > room ? l.slice(0, Math.max(2, Math.floor(room / 6.6) - 1)) + "…" : l;
          svg.append(txt(cx(i), H - 10, short, "middle", "v2c-label"));
        });
        const marks = labels.map(() => []);
        if (type === "column") {
          const thick = Math.max(1, Math.min(24, stack ? band * 0.7 : (band * 0.75) / Math.max(1, series.length)));
          labels.forEach((_, i) => {
            let pos = 0, neg = 0;
            series.forEach((s, k) => {
              const v = s.values[i];
              if (v === null) return;
              let a, b, at;
              if (stack) { const base = v >= 0 ? pos : neg; a = Y(base); b = Y(base + v); if (v >= 0) pos += v; else neg += v; at = cx(i) - thick / 2; }
              else { a = Y(0); b = Y(v); at = cx(i) - (thick * series.length) / 2 + k * thick; }
              const p = S("path", Object.assign({ d: bar(false, at, stack || series.length === 1 ? thick : Math.max(1, thick - 1), a, b) }, fillOf(s.c, s.cd)));
              if (stack) p.classList.add("v2c-gap");
              marks[i].push(p);
              svg.append(p);
            });
          });
        } else {
          // lines (and areas under them), broken where a value is missing; a stacked area sits on the one before
          const base = labels.map(() => 0);
          series.forEach((s) => {
            const tops = s.values.map((v, i) => (v === null ? null : (stack ? base[i] : 0) + v));
            const runs = [];
            let run = [];
            tops.forEach((v, i) => { if (v === null) { if (run.length) runs.push(run); run = []; } else run.push(i); });
            if (run.length) runs.push(run);
            for (const r of runs) {
              if (type === "area") {
                const d = `M${r.map((i) => `${cx(i)} ${Y(tops[i])}`).join("L")}L${r.slice().reverse().map((i) => `${cx(i)} ${Y(stack ? base[i] : 0)}`).join("L")}Z`;
                svg.append(S("path", Object.assign({ d }, fillOf(s.c, s.cd), { class: `v2c-fill v2c-area${stack ? " v2c-gap" : ""}` })));
              }
              if (r.length > 1) svg.append(S("path", { d: `M${r.map((i) => `${cx(i)} ${Y(tops[i])}`).join("L")}`, class: "v2c-line", paint: [s.c, s.cd] }));
            }
            tops.forEach((v, i) => {
              if (v === null) return;
              const dot = S("circle", Object.assign({ cx: cx(i), cy: Y(v), r: n <= 40 ? 3.5 : 2.5 }, fillOf(s.c, s.cd), { class: `v2c-fill v2c-dot${n > 40 ? " v2c-dot-quiet" : ""}` }));
              marks[i].push(dot);
              svg.append(dot);
            });
            if (stack) s.values.forEach((v, i) => { if (v !== null) base[i] += v; });
          });
        }
        labels.forEach((_, i) => {
          const hit = S("rect", { class: "v2c-hit", x: left + band * i, y: topY, width: band, height: plotH });
          svg.append(hit);
          const hiV = Math.max(0, ...series.map((s) => s.values[i] || 0));
          spots.push({ nodes: marks[i], x: cx(i), y: Y(stack ? series.reduce((a, s) => a + Math.max(0, s.values[i] || 0), 0) : hiV) - 6, text: lineFor(i) });
          hit.addEventListener("mouseenter", () => mark(i));
        });
      }
      svg.setAttribute("height", String(Math.ceil(H)));
      svg.setAttribute("viewBox", `0 0 ${W} ${Math.ceil(H)}`);
      plot.replaceChildren(svg);
      const what = { bar: "Bar chart", column: "Column chart", line: "Line chart", area: "Area chart", scatter: "Scatter chart", pie: "Pie chart" }[type];
      const names = series.filter((s) => s.name).map((s) => s.name);
      plot.setAttribute("aria-label", `${what}: ${title}. ${type === "scatter" ? plural(spots.length, "point") : plural(labels.length, (c.x || {}).label ? String(c.x.label).toLowerCase() : "category", null)}` +
        `${names.length > 1 ? `, ${names.length} series: ${names.join(", ")}` : ""}. Use the arrow keys to read each value, or press Table for all of them.`);
    }
    function stackVals() {
      let lo = 0, hi = 0;
      labels.forEach((_, i) => {
        let pos = 0, neg = 0;
        for (const s of series) {
          const v = s.values[i];
          if (v === null) continue;
          if (stack) { if (v >= 0) pos += v; else neg += v; } else { pos = Math.max(pos, v); neg = Math.min(neg, v); }
        }
        hi = Math.max(hi, pos); lo = Math.min(lo, neg);
      });
      return { lo, hi };
    }
    if ("ResizeObserver" in window) new ResizeObserver(() => { if (!box.hidden && box.isConnected) draw(); }).observe(box);
    else setTimeout(draw, 0);
    return { node, restore() { if (box.isConnected && !box.hidden) draw(); } };
  }

  /** A file block: its name, size, what it holds and a Download button. */
  function askV2File(f, href) {
    f = f || {};
    const name = String(f.name || "file");
    const meta = [Number(f.size) > 0 ? size(Number(f.size)) : "", askV2FileKind(name, f.media_type)].filter(Boolean).join(" · ");
    return h("div", { class: "v2-file" },
      h("span", { class: "v2-file-icon", "aria-hidden": "true" }, icon("file")),
      h("div", { class: "v2-file-text" }, h("p", { class: "v2-file-name" }, name), meta ? h("p", { class: "v2-file-meta" }, meta) : null,
        f.summary ? h("p", { class: "v2-file-sum" }, String(f.summary)) : null),
      h("a", { class: "btn small primary v2-file-get", href, download: name, "aria-label": `Download ${name}` }, icon("download"), "Download"));
  }

  const Chat = {
    sid: null, btn: null, host: null, filename: "", el: null, isOpen: false, status: null, off: false, gen: 0,
    timer: null, errors: 0, info: new Map(), sending: false, backFocus: false, forceNew: false, stick: false,

    base() { return `/api/sessions/${this.sid}`; },
    askUrl(aid) { return askUrlOf(this.sid, aid); },

    attach(sid, btn, host, filename) {
      this.detach();
      Object.assign(this, { sid, btn, host, filename: filename || "" });
      window.addEventListener("popstate", this.onPop);
      document.addEventListener("visibilitychange", this.onVisible);
      document.addEventListener("keydown", this.onKey);
      // Reloaded while the chat was open: it opens again.
      if (history.state && history.state.pstvChat === sid) setTimeout(() => { if (this.sid === sid) this.open(true, true); }, 0);
    },

    detach() {
      this.gen++;
      this.stopPolling();
      window.removeEventListener("popstate", this.onPop);
      document.removeEventListener("visibilitychange", this.onVisible);
      document.removeEventListener("keydown", this.onKey);
      if (this.el) this.el.root.remove();
      if (this.host) this.host.classList.remove("chatting");
      Object.assign(this, { sid: null, btn: null, host: null, el: null, isOpen: false, status: null, off: false,
        info: new Map(), sending: false, forceNew: false, stick: false });
    },

    onPop: () => {
      const c = Chat;
      const onChat = !!(history.state && history.state.pstvChat === c.sid);
      if (c.isOpen && !onChat) c.close(c.backFocus, true);
      // Forward onto the chat's step: the chat opens again.
      else if (!c.isOpen && onChat) c.open(true, true);
    },
    onVisible: () => {
      // Coming back from an answer's table tab: changes made there show here too.
      if (Chat.isOpen && document.visibilityState === "visible") Chat.refresh(false);
    },
    /** "/" goes to the box to type in, unless someone is typing somewhere already. */
    onKey: (e) => {
      const c = Chat;
      if (!c.isOpen || !c.el || dlg.open || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.key !== "/") return;
      const t = e.target, tag = (t.tagName || "").toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea" || t.isContentEditable || c.el.form.hidden) return;
      e.preventDefault();
      c.el.input.focus();
    },

    /** Over the whole viewer. It has its own browser history step, so the browser's Back button closes it. */
    open(focus = true, restoring = false) {
      if (!this.sid || this.isOpen) return;
      if (!this.el) this.build();
      this.isOpen = true;
      this.el.root.hidden = false;
      this.host.classList.add("chatting");
      // Already on the chat's own step (Forward, or opened again from it): no second step, so one Back closes it.
      if (!restoring && !(history.state && history.state.pstvChat === this.sid)) history.pushState({ pstvChat: this.sid }, "", location.href);
      if (focus) this.el.input.focus({ preventScroll: true });
      this.refresh(true);
    },

    close(focusBtn = true, fromHistory = false) {
      if (!this.isOpen) return;
      if (!fromHistory && history.state && history.state.pstvChat === this.sid) {
        this.backFocus = focusBtn;
        history.back();             // the popstate that follows closes it
        return;
      }
      this.isOpen = false;
      this.backFocus = false;
      this.stopPolling();
      this.el.root.hidden = true;
      this.host.classList.remove("chatting");
      if (focusBtn && this.btn) this.btn.focus();
    },

    // ---------------------------------------------------------------- questions in this file
    ensure(a) {
      let info = this.info.get(a.id);
      if (!info) {
        info = { aid: a.id, a, st: { state: a.state, label: a.label }, d: null, preview: null, last: 0, loaded: false,
          loading: false, pending: 0, stopping: false, samples: [], outbox: [], asked: new Set(), askErr: {}, busyWait: new Set(), sig: "", fsig: "",
          previewAt: 0, previewDue: false, downloaded: new Set(), help: new Set() };
        this.info.set(a.id, info);
      } else info.a = Object.assign({}, info.a, a);
      return info;
    },
    ordered() { return [...this.info.values()].sort((x, y) => (x.a.created || 0) - (y.a.created || 0)); },
    /** The latest question, once it is understood: a message after it goes to it first. */
    target() {
      const list = this.ordered();
      const last = list[list.length - 1];
      return last && last.d && last.d.route ? last : null;
    },
    /** Messages typed after an answer: those the server keeps, then those still being sent. A message that became
     *  a question of its own shows as that question's turn instead. */
    followList(info) {
      return (((info.d && info.d.chat) || []).filter((e) => e.state !== "asked")).concat(info.outbox);
    },
    chatBusy(info) { return this.followList(info).some((f) => f.state === "working"); },
    /** Messages that are questions of their own, waiting for the question before them to finish. */
    waitingNew(info) { return ((info.d && info.d.chat) || []).filter((e) => e.state === "new" && info.busyWait.has(e.n)); },
    baseV(info) { return (info.d && info.d.current_v) || (info.preview && info.preview.v) || 1; },
    anyActive() {
      if (this.ordered().some((i) => i.loaded && !ASK_FINAL.has(i.st && i.st.state))) return true;
      return ((this.status && this.status.asks) || []).some((a) => !ASK_FINAL.has(a.state) && !(this.info.get(a.id) || {}).loaded);
    },
    indexBusy() {
      const x = this.status;
      // "missing" too: the server is about to start preparing (it reports "building" once asked to)
      return !!(x && x.unlocked && x.index && !["ready", "failed"].includes(x.index.state));
    },

    // ---------------------------------------------------------------- polling
    stopPolling() { clearTimeout(this.timer); this.timer = null; },
    schedule(ms) {
      clearTimeout(this.timer);
      this.timer = this.isOpen ? setTimeout(() => this.tick(), ms) : null;
    },
    watching(info) {
      return info.loaded && (info.pending > 0 || !ASK_FINAL.has(info.st && info.st.state) || this.chatBusy(info) ||
        this.waitingNew(info).length > 0 || info.outbox.some((x) => x.state === "held"));
    },
    /** Every second while something is being read, every 5 s while waiting, not at all when all is finished. */
    delay() {
      let ms = 0;
      for (const i of this.info.values()) {
        if (!i.loaded) continue;
        const s = i.st && i.st.state;
        if (i.pending > 0 || i.previewDue || ASK_RUNNING.has(s) || (this.chatBusy(i) && !ASK_WAITING.has(s))) return 1000;
        if (s === "queued" && !(i.st.ahead > 0)) {
          // starting now, nobody ahead (a lookup answers in a second or two): every second, then 2 s, then 5 s
          const since = Date.now() - (i.queuedAt || Date.now());
          const q = since < 10000 ? 1000 : since < 30000 ? 2000 : 5000;
          ms = ms ? Math.min(ms, q) : q;
          continue;
        }
        if (ASK_WAITING.has(s) || !s || this.chatBusy(i) || this.waitingNew(i).length || i.outbox.some((x) => x.state === "held")) ms = ms ? Math.min(ms, 5000) : 5000;
      }
      return ms || (this.indexBusy() ? 5000 : 0);
    },
    guard(promise) {
      return Promise.resolve(promise).catch((e) => { if (!this.handle(e)) toast(e.message, "error"); });
    },

    async tick() {
      this.timer = null;
      if (!this.isOpen) return;
      const gen = this.gen;
      try {
        let more = false;
        for (const info of [...this.info.values()]) {
          if (this.watching(info) && await this.pollEvents(info, gen)) more = true;
          if (gen !== this.gen) return;
          if (info.previewDue && Date.now() - info.previewAt > 2000) {
            await this.loadPreview(info, gen);
            if (gen !== this.gen) return;
            this.renderInfo(info);
          }
        }
        if (this.indexBusy()) await this.loadStatus();
        if (gen !== this.gen) return;
        // a message that became a question while another was being answered: asked once nothing runs
        const running = this.ordered().some((i) => i.loaded && !ASK_FINAL.has(i.st && i.st.state));
        if (!running) {
          for (const info of [...this.info.values()]) {
            for (const e of this.waitingNew(info)) { info.busyWait.delete(e.n); this.askFrom(info, e); }
          }
        }
        this.errors = 0;
        const ms = more ? 200 : this.delay();
        if (ms) this.schedule(ms);
      } catch (e) {
        if (gen !== this.gen || this.handle(e)) return;
        this.errors++;
        if (this.errors === 1) toast(e.message, "error");
        this.schedule(Math.min(30000, 5000 * this.errors));
      }
    },

    /** New events of one question since the last look; true when more are waiting. */
    async pollEvents(info, gen) {
      const r = await api(`${this.askUrl(info.aid)}/events?after=${info.last}`);
      if (gen !== this.gen) return false;
      const was = info.st && info.st.state;
      const events = r.events || [];
      info.last = r.last;
      let detail = false, rows = false;
      for (const ev of events) {
        if (["understood", "stage", "timeline", "units"].includes(ev.type)) detail = true;
        else if (ev.type === "rows") rows = true;
        else if (ev.type === "refined") { detail = rows = true; this.guard(this.loadStatus()); }   // its reply is in the kept chat; the AI was used
        else if (["done", "partial", "error"].includes(ev.type)) detail = rows = true;
      }
      info.st = r.state || info.st;
      const now = info.st && info.st.state;
      if (now === "queued" && was !== "queued") info.queuedAt = Date.now();
      // After a POST that queued the question, keep looking for a few seconds until the server shows it moving.
      info.pending = ASK_FINAL.has(now) ? Math.max(0, info.pending - 1) : 0;
      if (now !== was) detail = true;
      if (ASK_FINAL.has(now)) info.stopping = false;
      const finished = ASK_FINAL.has(now) && was && !ASK_FINAL.has(was);
      // a message still "Working on it…" on an answer whose work has ended: the server closes it (made, or why
      // not) with no event, so its chat is looked at again every few seconds until it is closed
      if (!detail && ASK_FINAL.has(now) && this.chatBusy(info) && Date.now() - (info.busyAt || 0) >= 3000) detail = true;
      if (detail) info.busyAt = Date.now();
      this.sample(info);
      if (detail) await this.loadDetail(info, gen);
      if (gen !== this.gen) return false;
      if (ASK_FINAL.has(now) && info.d && info.d.answer && info.d.answer.rules) this.keepRules(info.aid, info.d.answer.rules);
      if (rows || detail) {
        // rows arrive often while reading: the preview follows at most every 2 seconds
        if (detail || finished || Date.now() - info.previewAt > 2000) await this.loadPreview(info, gen);
        else info.previewDue = true;
      }
      if (gen !== this.gen) return false;
      this.renderInfo(info);
      if (finished) {
        this.guard(this.loadStatus());
        this.say(this.headline(info).text || "The answer is ready.");
        this.autoFile(info);
      }
      return events.length >= 200;
    },

    /** "… as a PDF", "… as markdown": the one file a question asked for starts downloading by itself once its
     *  answer is there; a list that found nothing has nothing to download. */
    autoFile(info) {
      if (info.d && info.d.answer && info.d.answer.brief) return;      // "Do you want this?": no answer yet
      const c = (info.preview && info.preview.counts) || {};
      const listed = info.d && (ASK_STATIC.has(info.d.route) || ASK_STATIC.has(info.d.kind));
      const found = listed ? Number((info.d.answer || {}).count) > 0 : !!(info.d && info.d.answer);
      const any = (this.hasTable(info) && c.answer) || (found && (listed || this.hasTable(info)));
      // "as excel" typed while the question waited for Start or was read (the server kept it): that file now, in
      // place of the one the question named. Only while nothing but replies ("yes go ahead": Started reading) came
      // after it: a change made since, or another file asked for, is newer than it.
      const chat = (info.d && info.d.chat) || [];
      let later = null;
      for (let k = chat.length - 1; k >= 0; k--) {
        if (chat[k].later) { later = chat[k]; break; }
        if (chat[k].state !== "said") break;
      }
      if (later && ASK_FILE_NAMES[later.later]) {
        if (!info.downloaded.has(later.n) && (any || !!(info.d && info.d.answer)) && askZipHolds(info.d, later.later)) {
          this.download(info, later.later, null, later.n);
        }
        return;
      }
      const want = askWantFor(info);
      if (!want || info.downloaded.has("q")) return;
      if (any) this.download(info, want, null);
    },

    /** Conversations read at this moment, kept for the last 3 minutes, to show how many are read a minute. */
    sample(info) {
      const st = info.st || {};
      if (st.state !== "reading") { info.samples = []; return; }
      const now = Date.now(), s = info.samples, last = s[s.length - 1];
      if (!last || last[1] !== (st.done || 0) || now - last[0] > 5000) s.push([now, st.done || 0]);
      while (s.length > 2 && now - s[0][0] > 180000) s.shift();
    },
    /** Conversations a minute: measured over the last minutes when there is enough, else the server's estimate. */
    rate(info) {
      const st = info.st || {}, s = info.samples || [];
      if (s.length >= 2) {
        const [t0, d0] = s[0], [t1, d1] = s[s.length - 1];
        if (t1 - t0 >= 20000 && d1 > d0) return (d1 - d0) / ((t1 - t0) / 60000);
      }
      const left = (st.total || 0) - (st.done || 0);
      return left > 0 && st.eta_s > 0 ? left / (st.eta_s / 60) : null;
    },
    rateText(info) {
      const r = this.rate(info);
      if (!r) return "";
      if (r < 1) return `about 1 conversation every ${fmtDuration(60 / r)}`;
      return `about ${plural(Math.round(r), "conversation")} a minute`;
    },

    // ---------------------------------------------------------------- loading
    async refresh(first) {
      const gen = this.gen;
      try { await this.loadStatus(); } catch (e) { if (!this.handle(e)) toast(e.message, "error"); return; }
      if (gen !== this.gen || !this.isOpen) return;
      if (first) this.scrollEnd();
      else for (const info of this.info.values()) if (info.loaded && !info.loading) this.guard(this.reload(info, gen));
      this.schedule(0);
    },

    async loadStatus() {
      const x = await api(`${this.base()}/ask/status`);
      if (!this.el) return;
      this.status = x;
      this.off = false;
      const ids = new Set();
      for (const a of x.asks || []) {
        ids.add(a.id);
        const info = this.ensure(a);
        if (!info.loaded && !info.loading) this.load(info);
      }
      for (const id of [...this.info.keys()]) if (!ids.has(id)) this.dropInfo(id);
      this.renderStatus();
      this.renderTurns();
    },

    dropInfo(id) {
      const info = this.info.get(id);
      if (info && info.node) info.node.remove();
      this.info.delete(id);
    },

    /** A question's answer as it is now; events from before are skipped (the answer already shows them). */
    async load(info) {
      const gen = this.gen;
      info.loading = true;
      try {
        for (;;) {
          const r = await api(`${this.askUrl(info.aid)}/events?after=${info.last}`);
          if (gen !== this.gen) return;
          info.last = r.last;
          info.st = r.state || info.st;
          if ((r.events || []).length < 200) break;
        }
        info.loaded = true;
        await this.loadDetail(info, gen);
        if (gen === this.gen) await this.loadPreview(info, gen);
      } catch (e) {
        if (gen === this.gen && !this.handle(e)) { info.loaded = true; info.error = e.message; }
      } finally {
        info.loading = false;
      }
      if (gen !== this.gen) return;
      this.renderInfo(info);
      this.renderDock();
      if (!this.timer) { const ms = this.delay(); if (ms) this.schedule(ms); }
    },

    async reload(info, gen = this.gen) {
      await this.loadDetail(info, gen);
      if (gen === this.gen) await this.loadPreview(info, gen);
      if (gen === this.gen) { this.renderInfo(info); this.renderDock(); }
    },

    async loadDetail(info, gen = this.gen) {
      const d = await api(this.askUrl(info.aid));
      if (gen !== this.gen) return;
      info.d = d;
      info.error = null;
      info.st = Object.assign({}, info.st, d.progress, { state: d.state, why: d.why, label: d.label, note: d.note,
        resume_at: d.resume_at, ahead: (d.queue && d.queue.ahead) || 0 });
      // A message the AI found to be a question of its own: asked once, here (the server refuses a second time).
      for (const e of d.chat || []) {
        if (e.state === "new" && !info.asked.has(e.n) && !info.busyWait.has(e.n) && !info.askErr[e.n] && this.isOpen) {
          setTimeout(() => this.askFrom(info, e), 0);
        }
      }
      if (info.outbox.some((x) => x.state === "held")) setTimeout(() => this.releaseHeld(info), 0);
    },

    async loadPreview(info, gen = this.gen) {
      info.previewDue = false;
      info.previewAt = Date.now();
      const d = info.d;
      if (!d || !d.route || d.route === "unsupported") { info.preview = null; return; }
      // an answer of version 2 loads each of its tables from /results as that table is drawn (askV2Table)
      if (d.answer && d.answer.v === 2) { info.preview = null; info.previewSig = ""; return; }
      // a refresh reads as many rows as are shown (up to the server's 200); rows loaded past that stay
      const old = info.preview, have = old && old.rows ? old.rows.length : 0;
      const r = await api(`${this.askUrl(info.aid)}/table?tab=answer&offset=0&limit=${Math.min(ASK_GRID_STEP, Math.max(ASK_PREVIEW, have))}`);
      if (gen !== this.gen) return;
      if (r && d.answer && d.answer.agent && d.answer.table) {
        // the table the AI wrote: every row, shown in the chat (loaded 200 at a time). A part that does not load
        // leaves the rows loaded so far shown: the grid asks for the rest again (previewNodes, moreRows)
        while (r.rows && r.rows.length < (r.total || 0)) {
          let more;
          try { more = await api(`${this.askUrl(info.aid)}/table?tab=answer&v=${r.v}&offset=${r.rows.length}&limit=${ASK_GRID_STEP}`); } catch (e) { break; }
          if (gen !== this.gen) return;
          if (!more.rows || !more.rows.length) break;
          r.rows = r.rows.concat(more.rows);
        }
      }
      if (r && old && r.v === old.v && r.total === old.total && have > (r.rows || []).length) r.rows = r.rows.concat(old.rows.slice(r.rows.length));
      if (!old || !r || r.v !== old.v) info.tabRows = {};
      info.preview = r;
      info.previewSig = askRowsSig(r);
    },

    /** Errors any Ask call can get; true when handled here. */
    handle(e) {
      if (!this.el) return true;
      if (e.code === "ask_off") { this.off = true; this.renderStatus(); return true; }
      if (e.code === "ask_code") {
        this.status = Object.assign({}, this.status, { unlocked: false, asks: [] });
        for (const id of [...this.info.keys()]) this.dropInfo(id);
        this.renderStatus();
        this.renderTurns();
        return true;
      }
      if (e.code === "ask_gone") {
        toast(e.message, "error");
        this.guard(this.loadStatus());
        return true;
      }
      return false;
    },

    // ---------------------------------------------------------------- sending
    onInput() {
      const el = this.el, t = el.input;
      t.style.height = "auto";
      t.style.height = `${Math.min(t.scrollHeight, 200)}px`;
      el.send.disabled = this.sending || !t.value.trim();
      if (el.newQuestion) el.newQuestion.hidden = this.forceNew || !this.target();
      el.newNote.hidden = !this.forceNew || !this.target();
    },

    /** Sends a ready-made message (a starter, a next step) as if typed. asNew: always a question of its own. */
    sendText(text, asNew = false) {
      if (this.sending || !this.el || this.el.form.hidden) return;
      this.el.input.value = text;
      this.forceNew = asNew;
      this.onInput();
      this.send(false);
    },

    /** Puts a question back in the box, to be asked again in other words as a question of its own. */
    rephrase(text) {
      const t = this.el.input;
      t.value = text;
      this.forceNew = true;
      this.onInput();
      t.focus();
      t.setSelectionRange(t.value.length, t.value.length);
    },

    /** Like any chat: the first message is a question; later ones go to the latest answer, and the server says
     *  what each one was (a change, a file, or another question). */
    async send(useFormat = true) {
      const el = this.el;
      let text = el.input.value.trim();
      if (!text || this.sending) return;
      // what was typed: the chat and the files' titles show it; the answer-format menu's lines go to the AI with it
      const typed = text;
      // Keep the user's choices in the saved question, so replay, retries and downloads agree.
      const choice = useFormat && el.format && el.format.value;
      if (choice) {
        const cols = !el.columns.hidden && el.columns.value.trim();
        if (cols) text += "\nColumns: " + cols;
        text += "\n" + choice;
        if (text.length > 1000) {
          el.error.textContent = "Shorten your message or headings by " + (text.length - 1000) + " characters.";
          return;
        }
        el.format.value = "";
        el.columns.value = "";
        el.columns.hidden = true;
      }
      const target = this.forceNew ? null : this.target();
      const early = target || this.forceNew ? null : this.understanding();
      this.forceNew = false;
      el.input.value = "";
      if (early) { this.hold(early, text, typed); return; }
      await this.sendWith(typed, () => (target ? this.follow(target, text, typed) : this.ask(text, { shown: typed })));
    },

    /** The newest question while it is still being understood (no route yet, not finished): a message typed now
     *  is about it ("as excel", a correction), never a second question the server refuses (one at a time). */
    understanding() {
      const list = this.ordered();
      const last = list[list.length - 1];
      return last && last.loaded && !(last.d && last.d.route) && !ASK_FINAL.has(last.st && last.st.state) ? last : null;
    },
    /** Keeps a message with its question until that question is understood; then it is sent to it (releaseHeld). */
    hold(info, text, typed = text) {
      info.outbox.push({ text: typed, sent: text, state: "held", reply: "" });
      this.stick = true;
      this.onInput();
      this.renderInfo(info);
      this.scrollEnd();
      this.schedule(0);
    },
    /** The messages kept while their question was understood, sent to it now, in order. A question that ended
     *  with no reading of it (stopped, failed) gives the message back to the box. */
    async releaseHeld(info) {
      if (info.releasing || !info.outbox.some((x) => x.state === "held")) return;
      const understood = !!(info.d && info.d.route);
      if (!understood && !ASK_FINAL.has(info.st && info.st.state)) return;
      info.releasing = true;
      try {
        for (const f of info.outbox.filter((x) => x.state === "held")) {
          info.outbox = info.outbox.filter((x) => x !== f);
          if (understood) await this.follow(info, f.sent || f.text, f.text);
          else {
            const box = this.el && this.el.input;
            if (box && !box.value.trim()) { box.value = f.text; this.onInput(); }
            this.renderInfo(info);
          }
        }
      } finally { info.releasing = false; }
    },

    /** One message on its way: the box waits meanwhile; if it fails, the message is back in the box. */
    async sendWith(text, job) {
      const el = this.el;
      el.error.textContent = "";
      this.sending = true;
      this.stick = true;            // the newest turn stays in view while its answer comes
      this.onInput();
      try {
        await job();
      } catch (e) {
        if (!this.handle(e)) {
          el.error.textContent = e.message;
          if (!el.input.value) { el.input.value = text; this.onInput(); }
        }
      } finally {
        this.sending = false;
        this.onInput();
      }
    },

    /** "Read the next ones" under an answer read by conversations (In depth): the next ones, read into it. A button
     *  of the answer, never a message typed to the AI. */
    async readMore(info) {
      const r = await api(`${this.askUrl(info.aid)}/read-more`, { method: "POST", body: { base_v: this.baseV(info), in_chat: true } });
      if (r && (r.kind === "queued" || r.queued)) info.pending = 5;
      await this.reload(info);
      this.schedule(0);
    },

    /** "Try again" under a change that failed: the same message once more, to the same answer. */
    retryFollow(info, f) {
      if (this.sending || !this.el || this.el.form.hidden) return;
      info.outbox = info.outbox.filter((x) => x !== f);
      if (this.el.input.value.trim() === f.text) this.el.input.value = "";
      this.sendWith(f.text, () => this.follow(info, f.sent || f.text, f.text));
    },

    /** What the person told Ask to go by ("Non-active counts as current"), kept in this browser only and sent with
     *  each question, so the next chat knows it too. */
    rules(key = "rules") {
      try {
        const v = (JSON.parse(localStorage.getItem("pstv-ask-rules") || "{}") || {})[key];
        return Array.isArray(v) ? v.filter((x) => typeof x === "string") : [];
      } catch (e) { return []; }
    },
    /** One answer's changes to them, made once however often that answer is loaded again. */
    keepRules(aid, changed) {
      const from = this.rules("from");
      if (from.includes(aid)) return;
      const same = (a) => (b) => a.toLowerCase() === b.toLowerCase();
      const add = changed.add || [], out = [...(changed.drop || []), ...add];
      const rules = this.rules().filter((r) => !out.some(same(r))).concat(add).slice(-20);
      try {
        localStorage.setItem("pstv-ask-rules", JSON.stringify({ rules, from: from.concat(aid).slice(-200) }));
      } catch (e) { /* storage full or blocked */ }
    },

    /** A new question. shown: what the person typed, when the question asked is that message written out whole;
     *  from: the message it came from ({ask, n}), so it is asked once only. */
    async ask(text, { shown = "", from = null } = {}) {
      // The time zone lets email dates show the day the user's calendar shows (an evening email is not tomorrow).
      // There is no depth choice: the AI decides how much to read, and a big step shows its cost first.
      // ask_first: when the AI cannot tell what list is wanted, it asks ("Do you want this?") before reading for it.
      const body = { request: text, kind: "question", tz: -new Date().getTimezoneOffset(), ask_first: true };
      if (shown && shown !== text) body.shown = shown;
      if (from) body.from = from;
      const rules = this.rules();
      if (rules.length) body.rules = rules;
      const r = await api(`${this.base()}/asks`, { method: "POST", body });
      if (!this.info.has(r.id)) {
        const a = { id: r.id, request: text, shown: body.shown || "", kind: "question", state: r.state, label: "",
          created: Date.now() / 1000, rows: 0 };
        this.status = Object.assign({}, this.status, {
          asks: [a].concat(((this.status && this.status.asks) || []).filter((x) => x.id !== r.id)) });
        const info = this.ensure(a);
        info.queuedAt = Date.now();
        this.renderTurns();
        this.scrollEnd();
        await this.load(info);
        // a list built at once is done already: never seen turning done, so its file starts here
        if (ASK_FINAL.has(r.state) && info.d) this.autoFile(info);
      }
      this.guard(this.loadStatus());
      this.schedule(0);
    },

    /** A message after an answer. The server keeps it with its reply; until then it shows as being worked on.
     *  shown: what was typed, when the answer-format menu added its lines to text (the bubble shows what was typed). */
    async follow(info, text, shown = text) {
      const out = { text: shown, sent: text, state: "working", reply: "" };
      info.outbox.push(out);
      this.renderInfo(info);
      this.scrollEnd();
      const lastN = () => Math.max(0, ...((info.d && info.d.chat) || []).map((e) => e.n));
      const before = lastN();
      const drop = () => { info.outbox = info.outbox.filter((x) => x !== out); };
      const body = { text, base_v: this.baseV(info), open: true };
      if (shown && shown !== text) body.shown = shown;
      const post = () => api(`${this.askUrl(info.aid)}/refine`, { method: "POST", body });
      try {
        let r;
        try { r = await post(); } catch (e) {
          if (e.code !== "stale") throw e;
          await this.loadDetail(info);        // changed meanwhile (in the table tab): once more, on the answer as it is now
          r = await post();
        }
        // "yes go ahead" typed under another answer pressed Start on the question still waiting for it (r.ask)
        const other = r.started && r.ask && r.ask !== info.aid ? this.info.get(r.ask) : null;
        if (other) other.pending = 5;
        else if (r.kind === "queued" || r.queued || r.started) info.pending = 5;
        await this.reload(info);
        if (other) await this.reload(other);
        drop();
        if (r.kind === "file" || r.download) this.download(info, (r.download && r.download.format) || r.fmt, r.download && r.download.url, r.n);
        if (r.kind === "new") await this.askFrom(info, { n: r.n, text: shown, reply: r.question });
        this.schedule(0);
      } catch (e) {
        if (e.code === "not_ready") {         // the last question is still being understood: this is a new one
          drop();
          this.renderInfo(info);
          await this.ask(text, { shown });
          return;
        }
        if (this.handle(e)) { drop(); this.renderInfo(info); return; }
        try { await this.reload(info); } catch (_) { /* the error below says enough */ }
        if (lastN() > before) drop();         // the server kept the message with its reply
        else Object.assign(out, { state: "error", reply: e.message });
        // like a failed question: the message is back in the box, to send again or change
        const box = this.el && this.el.input;
        if (box && !box.value.trim()) { box.value = shown; this.onInput(); }
      }
      this.renderInfo(info);
      this.scrollEnd();
    },

    /** Asks a message that turned out to be a question of its own, once. */
    async askFrom(info, e) {
      if (info.asked.has(e.n) || !this.info.has(info.aid)) return;
      info.asked.add(e.n);
      delete info.askErr[e.n];
      try {
        await this.ask(e.reply || e.text, { shown: e.text, from: { ask: info.aid, n: e.n } });
        await this.reload(info);
      } catch (err) {
        if (this.handle(err)) return;
        if (err.code === "busy") {           // one question at a time: this one goes when the other has finished
          info.asked.delete(e.n);
          info.busyWait.add(e.n);
          this.renderInfo(info);
          this.schedule(5000);
          return;
        }
        // "you have used your share of today's allowance": asking again cannot work before it is free again
        info.askErr[e.n] = err.code === "share_used" ? { msg: err.message, final: true } : err.message;
        this.renderInfo(info);
      }
    },

    hasTable(info) { return !!(info.preview && info.preview.columns && info.preview.columns.length); },

    /** Starts the download of the one file a message asked for ("make it a pdf"), at once; the reply says so and
     *  keeps the buttons in case the browser stopped it. n: the message (null: the question itself). */
    download(info, fmt, url, n = null) {
      if (!fmt || !ASK_FILE_NAMES[fmt]) return;
      const c = (info.preview && info.preview.counts) || {};
      if ((c.answer || 0) + (c.review || 0) + (c.outside || 0) > ASK_MAX_ROWS) return;   // the server refuses those
      // the server's address of the file has no time zone: the file is named in this computer's time, as the buttons' are
      const href = url ? (/[?&]tz=/.test(url) ? url : `${url}&tz=${-new Date().getTimezoneOffset()}`)
        : askDownloadHref(this.sid, info.aid, fmt, this.baseV(info));
      const a = h("a", { href, download: "", hidden: true });
      document.body.append(a);
      a.click();
      a.remove();
      info.downloaded.add(n === null ? "q" : n);
      info.fsig = info.sig = "";
      this.renderInfo(info);
      this.say(`Downloading the ${ASK_FILE_NAMES[fmt]}.`);
    },

    async stop(info) {
      info.stopping = true;
      this.renderInfo(info);
      try {
        const r = await api(`${this.askUrl(info.aid)}/stop`, { method: "POST", body: {} });
        if (r.state !== "stopping") info.stopping = false;
        this.schedule(0);
      } catch (e) {
        info.stopping = false;
        this.renderInfo(info);
        if (!this.handle(e)) toast(e.message, "error");
      }
    },

    async resume(info) {
      try {
        await api(`${this.askUrl(info.aid)}/continue`, { method: "POST", body: {} });
        info.pending = 5;
        await this.loadDetail(info);
        this.renderInfo(info);
        this.schedule(0);
      } catch (e) { if (!this.handle(e)) toast(e.message, "error"); }
    },

    async remove(info) {
      const ok = await confirmDialog({ title: "Delete this question?", text: `“${info.a.request}” and its answer will be deleted from this file. This cannot be undone.`,
        okLabel: "Delete", danger: true });
      if (!ok) return;
      try { await api(this.askUrl(info.aid), { method: "DELETE" }); } catch (e) { if (e.status !== 404 && !this.handle(e)) return toast(e.message, "error"); }
      this.dropInfo(info.aid);
      toast("The question was deleted.");
      this.renderDock();
      await this.guard(this.loadStatus());
      if (this.el) this.el.input.focus({ preventScroll: true });
    },

    async unlock() {
      const el = this.el, code = el.code.value;
      if (!code) { el.code.focus(); return; }
      el.codeBtn.disabled = true;
      el.codeMsg.textContent = "";
      try {
        await api("/api/ask-access", { method: "POST", body: { code } });
        el.code.value = "";
        await this.refresh(true);
        el.input.focus({ preventScroll: true });
      } catch (e) {
        el.codeMsg.textContent = e.message;
      } finally {
        el.codeBtn.disabled = false;
      }
    },

    say(text) { if (this.el) { this.el.live.textContent = ""; setTimeout(() => { if (this.el) this.el.live.textContent = text; }, 50); } },

    // ---------------------------------------------------------------- building
    botMsg(kids, cls) {
      return h("div", { class: "msg bot" + (cls ? " " + cls : "") }, croc(), h("div", { class: "msg-body" }, kids));
    },
    userMsg(text) { return h("div", { class: "msg user" }, h("p", { class: "bubble" }, text)); },

    build() {
      const el = this.el = {};
      el.back = h("button", { class: "btn ghost chat-back", type: "button", onclick: () => this.close(true) }, icon("back"), h("span", null, "Back to mailbox"));
      const head = h("header", { class: "chat-head" }, el.back,
        h("div", { class: "chat-title" }, croc("croc-head"),
          h("div", { class: "chat-title-text" }, h("h2", null, "Ask this mailbox"), h("span", { class: "chat-file", title: this.filename }, this.filename))));

      const intro = this.botMsg([h("p", { class: "chat-answer chat-hello" }, "What do you need from this mailbox?")], "chat-intro");

      // what stops questions for now: Ask turned off, a code to enter, the mailbox still being prepared
      el.off = this.botMsg([h("p", { class: "chat-answer" }, "Ask is not available on this server.")]);
      el.code = h("input", { type: "password", autocomplete: "off", maxlength: "200", "aria-label": "Code for Ask" });
      el.codeBtn = h("button", { class: "btn primary", type: "submit" }, "Unlock");
      el.codeMsg = h("p", { class: "small chat-error", role: "alert" });
      el.access = this.botMsg([h("form", { class: "chat-code", onsubmit: (e) => { e.preventDefault(); this.unlock(); } },
        h("p", { class: "chat-answer" }, "Ask needs a code on this site. Ask whoever runs the site for it."),
        h("div", { class: "chat-row" }, el.code, el.codeBtn), el.codeMsg)]);
      el.broken = h("p", { class: "notice warn", role: "status" });
      el.brokenMsg = this.botMsg([el.broken]);
      el.indexText = h("p", { class: "chat-status" });
      el.indexBar = h("div");
      el.indexProg = h("div", { class: "progress chat-bar" }, el.indexBar);
      el.index = this.botMsg([el.indexText, el.indexProg]);
      for (const n of [el.off, el.access, el.brokenMsg, el.index]) n.hidden = true;
      el.turns = h("div", { class: "chat-turns" });
      el.thread = h("div", { class: "chat-thread" }, intro, el.off, el.access, el.brokenMsg, el.index, el.turns);
      el.scroll = h("div", { class: "chat-scroll", tabindex: "-1", onwheel: (e) => { if (e.deltaY < 0) this.stick = false; },
        ontouchmove: () => { this.stick = false; } }, el.thread);

      el.input = h("textarea", { rows: "1", maxlength: "1000", "aria-label": "Your message", "aria-describedby": "chat-hint",
        placeholder: "Ask anything about this mailbox…", oninput: () => this.onInput(),
        onkeydown: (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.send(); } } });
      el.send = h("button", { class: "chat-send", type: "submit", "aria-label": "Send", title: "Send", disabled: true }, icon("arrowUp"));
      el.error = h("p", { class: "small chat-error", role: "alert" });
      el.keepX = h("button", { class: "chat-link", type: "button", onclick: () => { this.keepSeen(true); this.renderDock(); this.el.input.focus(); } }, "Got it");
      el.keep = h("p", { class: "chat-keep small", hidden: true }, icon("info"),
        h("span", null, `${Removal.local() ? "Keep this tab open." : "Keep this tab open and the computer awake."} If it is closed for ${keepMinutes()} minutes, the file and its answers are deleted. `, el.keepX));
      // the day's AI allowance, shared by everyone on the site: a quiet bar, explained on hover or tap
      el.usageFill = h("i");
      el.usageTrack = h("span", { class: "chat-usage-track", "aria-hidden": "true" }, el.usageFill);
      el.usageText = h("span", { class: "chat-usage-text" });
      el.usageWhy = h("span", { class: "chat-usage-why", id: "chat-usage-why" });
      el.usage = h("button", { class: "chat-usage", type: "button", "aria-expanded": "false", "aria-describedby": "chat-usage-why",
        onclick: () => { const open = !el.usageBox.classList.contains("open"); el.usageBox.classList.toggle("open", open); el.usage.setAttribute("aria-expanded", String(open)); } },
      h("span", { class: "chat-usage-label" }, "AI use today:"), el.usageTrack, el.usageText);
      el.usageBox = h("div", { class: "chat-usage-box small", hidden: true }, el.usage, el.usageWhy);
      el.newNote = h("p", { class: "chat-new-note small", hidden: true }, "This will be asked as a new question. ",
        h("button", { class: "chat-link", type: "button", onclick: () => { this.forceNew = false; this.onInput(); this.el.input.focus(); } }, "Send it as a reply instead"));
      const views = [["", "Auto"], ["Answer briefly.", "Brief"], ["Explain in detail.", "Detailed"],
        ["Use a numbered list.", "Numbered list"], ["Use a table.", "Table"], [ASK_MENU_EXCEL, "Excel"]];
      el.columns = h("input", { class: "chat-columns", hidden: true, type: "text", maxlength: "500",
        "aria-label": "Column headings in order, separated by commas", placeholder: "Optional columns, e.g. Date, Vendor, Person, Email, Rate" });
      el.format = h("select", { class: "chat-format", "aria-label": "Answer format", title: "Answer format for this message",
        onchange: () => {
          el.columns.hidden = !["Use a table.", ASK_MENU_EXCEL].includes(el.format.value);
          (el.columns.hidden ? el.input : el.columns).focus();
        } }, views.map(([value, label]) => h("option", { value }, label)));
      el.newQuestion = h("button", { class: "chat-link chat-new", type: "button", hidden: true,
        onclick: () => { this.forceNew = true; el.newNote.hidden = false; el.newQuestion.hidden = true; el.input.focus(); } },
        "New question");
      el.form = h("form", { class: "chat-composer", hidden: true, onsubmit: (e) => { e.preventDefault(); this.send(); } },
        el.input, el.columns, h("div", { class: "chat-tools" }, el.format, el.newQuestion, el.send));
      el.hint = h("p", { class: "sr-only", id: "chat-hint" }, "Enter sends, Shift + Enter starts a new line, slash goes to this box.");
      const dock = h("div", { class: "chat-dock" },
        h("div", { class: "chat-dock-in" }, el.keep, el.usageBox, el.newNote, el.form, el.error, el.hint));
      el.live = h("p", { class: "sr-only", role: "status" });
      el.root = h("section", { class: "chat", "aria-label": "Ask this mailbox", hidden: true }, head, el.scroll, dock, el.live);
      this.host.append(el.root);
    },

    // ---------------------------------------------------------------- rendering
    renderStatus() {
      const el = this.el, x = this.status || {};
      if (!el) return;
      const needsCode = !!(App.cfg.ask && App.cfg.ask.needs_code);
      const locked = !this.off && needsCode && x.unlocked === false;
      const usable = !this.off && !!this.status && !locked;
      el.off.hidden = !this.off;
      el.access.hidden = !locked;
      el.brokenMsg.hidden = !(usable && x.ai_broken);
      setText(el.broken, x.ai_broken || "");
      const ix = x.index || {};
      const preparing = usable && !!ix.state && ix.state !== "ready" && ix.state !== "missing";
      el.index.hidden = !preparing;
      if (preparing) {
        const failed = ix.state === "failed";      // the server says failed only after its second try
        setText(el.indexText, ix.label || (ix.total
          ? `Getting this mailbox ready for questions: ${ix.stage || "working"} (${num(ix.done)} of ${num(ix.total)})`
          : "Getting this mailbox ready for questions…"));
        el.indexText.classList.toggle("chat-error", failed);
        el.indexProg.hidden = failed;
        el.indexProg.classList.toggle("indeterminate", !ix.total);
        el.indexBar.style.width = ix.total ? `${Math.min(100, (ix.done / ix.total) * 100).toFixed(1)}%` : "";
      }
      const wasHidden = el.form.hidden;
      el.form.hidden = !usable || ix.state === "failed";
      el.hint.hidden = el.form.hidden;
      if (wasHidden && !el.form.hidden && this.isOpen && document.activeElement === document.body) el.input.focus({ preventScroll: true });
      this.renderUsage();
      this.renderDock();
    },

    /** The warning to keep the tab open: from the start until "Got it", and always while a question runs. */
    keepSeen(set) {
      try {
        if (set) sessionStorage.setItem(ASK_KEEP_SEEN, "1");
        return sessionStorage.getItem(ASK_KEEP_SEEN) === "1";
      } catch (e) { return !!set; }
    },
    renderDock() {
      const el = this.el;
      if (!el) return;
      const active = this.anyActive();
      el.keep.hidden = el.form.hidden || (!active && this.keepSeen(false));
      el.keepX.hidden = active;
      el.newQuestion.hidden = this.forceNew || !this.target();
      el.newNote.hidden = !this.forceNew || !this.target();
    },

    /** "AI use today: [bar] 36% · frees up from 5:30 PM", amber from 80%. */
    renderUsage() {
      const el = this.el, x = this.status || {};
      const u = !el.form.hidden && askUsage(x.allowance);
      el.usageBox.hidden = !u;
      if (!u) return;
      const pct = Math.round(u.used * 100);
      el.usageFill.style.width = `${Math.max(pct ? 2 : 0, pct)}%`;
      el.usageBox.classList.toggle("warn", u.used >= 0.8);
      const when = u.at ? (u.paused ? ` · back at ${askWhen(u.at)}` : u.used > 0 ? ` · frees up from ${askWhen(u.at)}` : "") : "";
      setText(el.usageText, (u.paused ? "used up" : u.used > 0 && pct < 1 ? "under 1%" : `${pct}%`) + when);
      setText(el.usageWhy, u.used >= 0.8
        ? `The AI reads a set amount each day, shared by everyone on this site. It is ${u.paused || u.used >= 1 ? "used up" : "nearly used up"}: lists straight from the mailbox still work.`
        : "The AI reads a set amount each day, shared by everyone on this site. Lists straight from the mailbox use none of it.");
    },

    /** One turn per question, oldest first: the question, the answer, then the changes typed to it. */
    renderTurns() {
      const el = this.el;
      if (!el) return;
      this.ordered().forEach((info, i) => {
        if (!info.node) {
          info.bot = this.botMsg([]);
          info.body = info.bot.lastChild;
          info.followNode = h("div", { class: "chat-follow" });
          info.node = h("div", { class: "chat-turn" }, this.userMsg(info.a.shown || info.a.request), info.bot, info.followNode);
        }
        if (el.turns.children[i] !== info.node) el.turns.insertBefore(info.node, el.turns.children[i] || null);
        this.renderInfo(info);
      });
      this.renderDock();
    },

    atEnd() { const s = this.el.scroll; return s.scrollHeight - s.scrollTop - s.clientHeight < 120; },
    scrollEnd() { const s = this.el.scroll; s.scrollTop = s.scrollHeight; },
    /** After sending: the newest message and as much of its reply as fits, never under the box to type in. A
     *  long reply keeps the message at the top; scrolling up stops this until the next message. */
    scrollNewest() {
      const s = this.el.scroll;
      const mine = s.querySelectorAll(".msg.user");
      const last = mine[mine.length - 1];
      if (!last) { this.scrollEnd(); return; }
      const top = last.getBoundingClientRect().top - s.getBoundingClientRect().top + s.scrollTop - 16;
      s.scrollTop = Math.min(s.scrollHeight - s.clientHeight, Math.max(0, top));
    },

    renderInfo(info) {
      if (!info.node || !this.el) return;
      const end = this.atEnd();
      const d = info.d;
      const sig = JSON.stringify([info.st, d && [d.route, d.kind, d.row_kind, d.summary, d.answer, d.undo_label, d.current_v, d.stopped, d.empty_label,
        d.not_narrowed, d.found, d.found_v, d.label_words],
        this.followList(info).some((f) => f.state === "done"),
        info.previewSig, info.gridTab, info.gridSig, info.gridBusy, info.gridErr,
        info.stopping, info.pending > 0, info.error, info.loaded, this.rateText(info), [...info.downloaded],
        d && [d.understood, d.ai_changed, d.ai_change, d.ai_changed_at, d.facts, d.usage],
        this.status && this.status.allowance && this.status.allowance.tokens_per_day,
        info.st && info.st.state === "paused" ? Math.floor(Date.now() / 30000) : 0]);
      if (sig !== info.sig) {
        info.sig = sig;
        keepFocus(info.body, () => info.body.replaceChildren(...this.answerNodes(info).filter(Boolean)), () => this.el.input);
      }
      const list = this.followList(info);
      // the table shows under the last change that made it (a reply that changed nothing comes after it)
      let lastDone = list.length - 1;
      for (let i = list.length - 1; i >= 0; i--) {
        if (list[i].state === "done") { lastDone = i; break; }
        if (!["said", "error", "file"].includes(list[i].state)) break;
      }
      // the rows themselves: a new column's cells fill in with no new version of the table
      const fsig = JSON.stringify([list, info.askErr, [...info.busyWait], info.previewSig, d && d.current_v, this.waitNote(info),
        [...info.help], [...info.downloaded], this.status && this.status.allowance && this.status.allowance.tokens_per_day]);
      if (fsig !== info.fsig) {
        info.fsig = fsig;
        keepFocus(info.followNode, () => info.followNode.replaceChildren(...list.flatMap((f, i) =>
          [this.userMsg(f.text), this.botMsg(this.followNodes(info, f, i, i === lastDone))])), () => this.el.input);
      }
      if (this.stick) this.scrollNewest();
      else if (end) this.scrollEnd();
      this.renderDock();
    },

    answerNodes(info) {
      if (!info.loaded) return [h("p", { class: "chat-status" }, crocDots(), "Loading…")];
      if (info.error && !info.d) return [h("p", { class: "chat-error" }, info.error)];
      const st = info.st || {};
      const starting = info.pending > 0 && ASK_FINAL.has(st.state);
      const state = starting ? "queued" : (st.state || "queued");
      return ASK_FINAL.has(state) ? this.finalNodes(info, state) : this.workingNodes(info, state, starting);
    },

    /** While the question is being answered: what is happening, and while reading how far and how fast. */
    workingNodes(info, state, starting) {
      const st = info.st || {}, d = info.d || {}, p = info.preview;
      const out = [this.readAsNode(info)];
      const counts = st.counts && typeof st.counts === "object" ? st.counts : null;
      if (counts && (counts.step || Number(counts.emails_total) > 0 || Number(counts.rows) > 0)) out.push(...this.countNodes(info, counts, state));
      else if (state === "reading" && st.total > 0) {
        const done = Math.min(st.done || 0, st.total);
        out.push(h("p", { class: "chat-status" }, "Reading conversations: ",
          h("strong", null, num(done)), ` of ${num(st.total)}`));
        const bar = h("div");
        bar.style.width = `${Math.min(100, (done / st.total) * 100).toFixed(1)}%`;
        out.push(h("div", { class: "progress chat-bar", role: "progressbar", "aria-label": "Conversations read",
          "aria-valuemin": "0", "aria-valuemax": String(st.total), "aria-valuenow": String(done) }, bar));
        // one quiet line: time left and the allowance used (the count is in the line above)
        const line = [st.eta_s > 0 ? `about ${fmtDuration(st.eta_s)} left` : "",
          st.tokens ? askUsedNode(st.tokens, (this.status || {}).allowance, true) : ""].filter(Boolean);
        if (line.length) out.push(h("p", { class: "chat-stats" }, ...line.flatMap((x, i) => (i ? [" · ", x] : [x]))));
      } else {
        const label = starting ? "Starting…" : askFillTime(askSaid(st, d) || ASK_STATE_WORDS[state] || "", st);
        out.push(h("p", { class: "chat-status" }, state === "paused" ? null : crocDots(), plainDates(label)));
        const ahead = state === "queued" ? (st.ahead || 0) : 0;
        if (ahead && !/ahead of yours/.test(label)) out.push(h("p", { class: "chat-stats" }, `Waiting: ${plural(ahead, "question")} ahead of yours.`));
        // In depth: of every conversation that matched (the Start card's count), not of this round's
        const deep = d.deep_read;
        if (state === "paused" && deep && deep.total > 0) out.push(h("p", { class: "chat-stats" }, `Read ${num(deep.read)} of ${plural(deep.total, "conversation")} so far.`));
        else if (state === "paused" && st.total > 0) out.push(h("p", { class: "chat-stats" }, `Read ${num(st.done)} of ${plural(st.total, "conversation")} so far.`));
      }
      if (st.note) out.push(h("p", { class: "chat-stats" }, plainDates(st.note)));
      if (!askPlan(st, this.status).paid && (st.convs || 0) > ASK_FREE_PLAN_CONVS) {
        out.push(h("p", { class: "notice warn" }, icon("info"), h("span", null, ASK_FREE_PLAN)));
      }
      // an answer in words read so far (In depth, round after round): the AI's words as written up to now, as the
      // finished answer shows them, never a list of the emails it read
      const sofar = d.answer && d.answer.text && !d.answer.failed && !d.answer.agent && d.route === "answer" ? d.answer : null;
      if (sofar) out.push(...askAnswerNodes(sofar, this.base()));
      // "everyone except …" before the AI has narrowed it: everyone is not what was asked, so it is not shown
      else if (p && p.rows && p.rows.length && !st.narrowing && d.route !== "answer") out.push(...this.previewNodes(info, "Found so far"));
      out.push(this.actions(info, false));
      return out;
    },

    /** "I read this as: searched for … · one row is …", from what the server understood. Only for questions the
     *  AI answers; lists straight from the mailbox say what they are. */
    readAsNode(info) {
      const d = info.d || {};
      if (!d.route || d.route === "unsupported" || ASK_STATIC.has(d.route) || ASK_STATIC.has(d.kind)) return null;
      // a question the AI looks up itself: its reply alone, no line of the app's above it
      if (d.agent || (d.answer && d.answer.agent) || d.route === "answer") return null;
      const skip = new Set(["Built from", "Answered from", "Set aside", "Also found", "Also searched"]);
      const parts = (d.understood || []).filter((c) => c && c.k && typeof c.v === "string" && c.v.trim() && !skip.has(c.k) && !/means$/i.test(c.k))
        .slice(0, 3).map((c) => (/(?:for|about|is)$/i.test(c.k) ? `${c.k.toLowerCase()} ${c.v}` : `${c.k.toLowerCase()}: ${c.v}`));
      if (!parts.length) return null;
      return h("p", { class: "chat-readas" }, h("span", { class: "chat-readas-k" }, "I read this as: "),
        plainDates(parts.join(" · ")), ".");
    },

    /** The emails of the rows shown (each once), for a table the AI wrote. */
    rowSources(info) {
      const p = info.preview, seen = new Map();
      const add = (x) => { if (x && x.item_id !== null && x.item_id !== undefined && !seen.has(x.item_id)) seen.set(x.item_id, x); };
      for (const r of (p && p.rows) || []) {
        (r.src || []).forEach(add);
        for (const c of Object.values(r.cells || {})) ((c && c.src) || []).forEach(add);
      }
      return [...seen.values()];
    },

    /** The one-line answer: what was found, and how many rows still need a person's check. */
    headline(info) {
      const st = info.st || {}, d = info.d || {}, p = info.preview;
      const c = (p && p.counts) || {};
      // the first reply keeps what was found; the changes typed after it say how many rows are left
      const rows = d.found !== null && d.found !== undefined ? d.found : c.answer !== undefined ? c.answer : (st.rows || 0);
      const review = c.review !== undefined ? c.review : (st.review || 0);
      if (d.answer && d.answer.text) {
        const first = d.answer.text.split("\n").find((l) => l.trim() && !ASK_V2_MARK.test(l)) || "";
        return { rows, review: 0, text: plainDates(first.replace(/\*\*/g, "").replace(/\s*\[\d{1,3}\]/g, "").replace(/^#{1,4}\s+/, "").replace(ASK_BULLET, "")) };
      }
      if (d.kind === "directory" || d.route === "directory") {
        return { rows, review: 0, text: rows ? `I found ${plural(rows, "contact")} in the mailbox index.` : "No contacts matched in the mailbox index." };
      }
      const toRead = Math.max(0, (st.total || 0) - (st.done || 0));
      if (!rows && toRead && st.state !== "done") {
        // matched, but not read yet (paused, stopped, out of AI allowance): never "nothing matched"
        return { rows, review, text: `Not answered yet: ${num(toRead)} of ${plural(st.total, "matching conversation")} still to read.` };
      }
      // looked up step by step and stopped (or out of time) before its answer was written: it reads no
      // conversations, so "nothing matched" would be untrue; the label under it says why
      if (!rows && d.agent && st.state === "partial") return { rows, review, text: "Not answered yet." };
      if (!rows) return { rows, review, text: plainDates(d.empty_label || "Nothing in the emails matched.") };
      // a table the AI wrote has its own columns: its rows are rows, whatever the question was planned as
      const noun = (d.answer && d.answer.agent ? null : ASK_NOUNS[d.row_kind]) || ["row", "rows"];
      let text = `I found ${num(rows)} ${rows === 1 ? noun[0] : noun[1]}.`;
      if (review) text += ` ${num(review)} more ${review === 1 ? "needs" : "need"} a quick check.`;
      return { rows, review, noun, text };
    },

    /** Waiting for Start: what the read will send to the AI and what it costs, before anything is sent. */
    confirmNodes(info) {
      const d = info.d || {}, e = d.confirm || {}, cost = Number(e.cost || 0);
      const facts = [["Conversations", num(e.convs)], ["Emails", num(e.emails)], ["Attachments", num(e.atts)],
        ["AI tokens", `about ${fmtTokens(e.tokens)}`], ["Cost", cost < 0.01 ? "under $0.01" : `about $${cost.toFixed(2)}`],
        ["Time", `about ${fmtDuration(60 * (e.minutes || 1))}`]];
      // the free plan: what part of today's AI allowance it takes, and this browser's share of the day
      if (e.day_pct) facts.push(["Today's AI allowance", `about ${num(e.day_pct)}%${e.share_pct ? ` (your share is ${num(e.share_pct)}%)` : ""}`]);
      // how much of what this browser can still use today the read needs (over 100%: it would stop part-way)
      if (e.share_left_pct) facts.push(["This read needs", `about ${num(e.share_left_pct)}% of your share left today`]);
      const key = (x) => ({ key: `${x}-${info.aid}` });
      return [this.readAsNode(info), h("section", { class: "chat-confirm", "aria-label": "Check before reading" },
        h("p", { class: "chat-confirm-title" }, e.column ? "Waiting for you: filling the new column is a big read"
          : e.deep ? "Waiting for you: In depth reads the whole mailbox"
          : e.more ? "Waiting for you: reading the rest is a big read"
          : e.widen ? "Waiting for you: your change found more to read" : "Waiting for you: this is a big read"),
        h("dl", { class: "chat-confirm-facts" }, ...facts.map(([k, v]) => h("div", null, h("dt", null, k), h("dd", null, v)))),
        Number(e.share_left_pct) > 100 ? h("p", { class: "chat-answer chat-confirm-over" }, ASK_OVER_SHARE) : null,
        h("p", { class: "chat-stats" }, "Planning may already have sent your question and mailbox statistics. Start sends the matching content for analysis."),
        h("div", { class: "chat-actions" },
          h("button", { class: "btn small primary", type: "button", dataset: key("start"), onclick: () => this.resume(info) }, "Start reading"),
          h("button", { class: "btn small", type: "button", dataset: key("change"),
            onclick: () => this.rephrase(info.a.shown || info.a.request || "") }, "Change question")))];
    },

    finalNodes(info, state) {
      if (info.d && info.d.answer && info.d.answer.v === 2) return this.v2Nodes(info, state);
      const waits = state === "partial" && (info.d || {}).stopped && (info.d || {}).confirm;
      if (waits && !info.d.confirm.widen) return this.confirmNodes(info);
      const st = info.st || {}, d = info.d || {}, p = info.preview;
      const c = (p && p.counts) || {};
      if (d.answer && d.answer.agent) return this.replyNodes(info, state);
      const ans = d.answer && d.answer.text ? d.answer : null;
      const out = [];
      if (!ans && state === "failed" && !(st.rows || st.review || st.outside || st.unread || c.answer || c.review || c.outside)) {
        out.push(h("p", { class: "chat-answer chat-error" }, plainDates(d.empty_label || st.label || "I could not answer this.")));
        out.push(this.actions(info, true));
        return out;
      }
      const head = this.headline(info);
      const leftOut = (ans && ans.left_out) || d.left_out || "";
      const sum = d.summary || [];
      // after a change typed below, the changed table shows under that change, not twice
      const changed = this.followList(info).some((f) => f.state === "done");
      const prose = ans && !ans.table && (ans.agent || d.route === "answer");
      const grid = p && p.rows && p.rows.length && !changed && !prose;
      // the AI's table where it wrote it: under the label it wrote above it, before the words it wrote after it
      const split = ans && ans.agent ? askTableSplit(ans) : null;
      out.push(this.readAsNode(info));
      if (split) {
        out.push(...askAnswerNodes(Object.assign({}, ans, { text: split[0], dropped: 0 }), this.base()));
        if (grid) out.push(...this.previewNodes(info));
        else if (changed) out.push(h("p", { class: "chat-stats" }, "The table is below, with your changes."));
        out.push(...askAnswerNodes(Object.assign({}, ans, { text: split[1] }), this.base()));
      }
      if (ans) {
        if (!split) out.push(...askAnswerNodes(ans, this.base()));
        // how much of what matches the answer read; the rest is one click away
        if (ans.read_note) out.push(h("p", { class: "chat-stats" }, plainDates(ans.read_note)));
        // what the conversations read left out: emails of long ones, files that could not be read
        if (leftOut) out.push(h("p", { class: "chat-stats" }, leftOut));
        const more = Number(ans.read_more || d.read_more || 0);
        if (more > 0 && state === "done") {
          out.push(h("div", { class: "chat-actions" }, h("button", { class: "btn small", type: "button", dataset: { key: `readmore-${info.aid}` },
            onclick: () => { if (!this.sending) this.sendWith("", () => this.readMore(info)); } }, `Read the next ones (${plural(more, "more conversation")})`)));
        }
      } else {
        const noun = head.noun;
        out.push(h("p", { class: "chat-answer" }, noun && head.rows
          ? ["I found ", h("strong", null, `${num(head.rows)} ${head.rows === 1 ? noun[0] : noun[1]}`), ".",
            head.review ? ` ${num(head.review)} more ${head.review === 1 ? "needs" : "need"} a quick check.` : ""]
          : head.text));
        if (leftOut) out.push(h("p", { class: "chat-stats" }, leftOut));
        // "how many placements, by client": the rows counted by that column
        if (d.count_by) out.push(h("p", { class: "chat-answer" }, plainDates(d.count_by)));
      }
      const want = askWantFor(info);
      // a list that found nothing has no file to give: never "ready" under "No attachments … were found"
      const listed = ASK_STATIC.has(d.route) || ASK_STATIC.has(d.kind);
      if (want && (head.rows || (ans && !listed)) && this.hasTable(info)) {
        const what = ASK_FILE_A[want] || "the file";
        out.push(h("p", { class: "chat-answer" }, info.downloaded.has("q")
          ? `Downloading ${what} of “${info.a.shown || info.a.request}”. If it does not start, use the button below.`
          : `${what.charAt(0).toUpperCase()}${what.slice(1)} is ready.`));
      }
      // what the question asked that the list could not do ("everyone except …" left as everyone); kept with
      // the question, so a change typed later does not drop it
      if (d.not_narrowed) out.push(h("p", { class: "chat-answer" }, plainDates(d.not_narrowed)));
      if (state === "partial") {
        const why = askFillTime(st.label || "", st);
        if (why) out.push(h("p", { class: "chat-stats" }, plainDates(why)));
      }
      if (sum.length && !ans) {
        out.push(h("ul", { class: "chat-list" }, sum.map((line) => h("li", null, plainDates(line.text)))));
      }
      if (grid && !split) {
        // an answer in words keeps its emails for the files and Sources, never shown as a table it is not
        out.push(...this.previewNodes(info));
      }
      out.push(...this.factNodes(info, ans));
      // a change typed below found more to read, enough to show its cost first: the answer as it is, then that
      if (waits) out.push(this.confirmNodes(info)[1]);
      else out.push(this.actions(info, true));
      return out;
    },

    /** The reply of the AI that looked the question up itself, exactly as it wrote it and whole: its words (markdown
     *  shown as such), its first table where it stood as a grid with every row, its other tables in its words,
     *  then the emails it cites, the files of it and how much of the allowance it used. No line of the app's. */
    replyNodes(info, state) {
      const st = info.st || {}, d = info.d || {}, p = info.preview, ans = d.answer;
      const out = [];
      const changed = this.followList(info).some((f) => f.state === "done");      // an older chat's typed change
      const grid = ans.table && p && p.rows && p.rows.length && !changed;
      const split = askTableSplit(ans);
      out.push(...askAnswerNodes(split ? Object.assign({}, ans, { text: split[0] }) : ans, this.base()));
      if (grid) out.push(...this.previewNodes(info));
      if (split) out.push(...askAnswerNodes(Object.assign({}, ans, { text: split[1] }), this.base()));
      askOpenable(out, this.sid, info.aid);
      if (state === "partial") {
        const why = askFillTime(st.label || "", st);
        if (why) out.push(h("p", { class: "chat-stats" }, plainDates(why)));
      }
      out.push(...this.factNodes(info, ans));
      out.push(this.actions(info, true));
      return out;
    },

    /** An answer of version 2 (docs/ask-answer-contract.md): the AI's words as it wrote them, each table, chart
     *  and file where its marker line stands (those no marker names after the words), what a next step would
     *  cost with a Continue button, the AI allowance used, then the downloads of the whole answer. */
    v2Nodes(info, state) {
      const st = info.st || {}, d = info.d || {}, ans = d.answer || {};
      const blocks = ans.blocks && typeof ans.blocks === "object" ? ans.blocks : {};
      const used = new Set(), out = [];
      const views = info.v2 || (info.v2 = new Map());
      const kept = new Set();
      const block = (type, id) => {
        const group = blocks[ASK_V2_KINDS[type]];
        if (!group || typeof group !== "object" || !Object.prototype.hasOwnProperty.call(group, id) || used.has(`${type}:${id}`)) return null;
        used.add(`${type}:${id}`);
        const spec = group[id] || {};
        // the same block keeps its drawing (rows loaded, where it was scrolled to, chart or table) across redraws
        const key = `${type}:${id}:${JSON.stringify(spec)}`;
        kept.add(key);
        let view = views.get(key);
        if (!view) {
          const base = this.askUrl(info.aid);
          if (type === "table") view = askV2Table({ url: `${base}/results/${encodeURIComponent(id)}`, block: spec, base: this.base(), key: `${info.aid}-${id}`, root: this.el && this.el.scroll,
            open: askTableHref(this.sid, info.aid, { table: id }) });
          else if (type === "chart") view = askV2Chart(spec, `${info.aid}-${id}`);
          else view = { node: askV2File(spec, `${base}/files/${encodeURIComponent(id)}`) };
          views.set(key, view);
        }
        if (view.restore) requestAnimationFrame(() => view.restore());
        return view.node;
      };
      // a list whose reading ended early says so by itself, before anything the AI wrote of it (askwork._unfinished)
      const short = Object.values(blocks.tables || {}).map((b) => b && b.unfinished).filter(Boolean);
      if (short.length && ASK_FINAL.has(state)) out.push(...[...new Set(short)].map((t) => h("p", { class: "chat-stats chat-check" }, String(t))));
      for (const part of askV2Parts(ans.text)) {
        if (part.text === undefined) out.push(ASK_V2_KINDS[part.type] ? block(part.type, part.id) : null);
        else if (part.text.trim()) out.push(...askAgentNodes(Object.assign({}, ans, { text: part.text, sources: ans.sources || [] }), this.base()));
      }
      for (const type of ["table", "chart", "file"]) {
        const group = blocks[ASK_V2_KINDS[type]];
        if (group && typeof group === "object") for (const id of Object.keys(group)) out.push(block(type, id));
      }
      for (const k of [...views.keys()]) if (!kept.has(k)) views.delete(k);
      const unproved = askNumbersNote(ans);
      if (unproved && ASK_FINAL.has(state)) out.push(unproved);
      if (ASK_FINAL.has(state)) out.push(...askUnsettledNotes(ans));
      if (ans.checks && Array.isArray(ans.checks.contacts_not_in_results) && ans.checks.contacts_not_in_results.length && ASK_FINAL.has(state)) {
        out.push(h("p", { class: "chat-stats chat-check" }, `Nothing Ask read holds ${ans.checks.contacts_not_in_results.join(", ")}: check it before you use it.`));
      }
      if (ans.checks && Array.isArray(ans.checks.signs_not_in_results) && ans.checks.signs_not_in_results.length && ASK_FINAL.has(state)) {
        out.push(h("p", { class: "chat-stats chat-check" }, `Nothing Ask read gives a currency for ${ans.checks.signs_not_in_results.join(", ")}: check the source.`));
      }
      // the AI answered because it had used every lookup this question allows (askagent: out_of_steps)
      if (ans.checks && ans.checks.out_of_steps && ASK_FINAL.has(state)) {
        out.push(h("p", { class: "chat-stats chat-check" }, "Ask used every lookup it has for one question, so this answer may leave something out. "
          + "To see the rest, ask about one part at a time."));
      }
      if (ans.estimate && typeof ans.estimate === "object" && ASK_FINAL.has(state)) out.push(this.estimateNode(info, ans.estimate));
      if (state === "partial" && !ans.estimate) {
        const why = askFillTime(st.label || "", st);
        if (why) out.push(h("p", { class: "chat-stats" }, plainDates(why)));
      }
      out.push(...this.factNodes(info, ans));
      askOpenable(out, this.sid, info.aid);
      const k = (x) => ({ key: `${x}-${info.aid}` });
      const kids = [];
      // a file made for the answer stands in it with its own Download: never the same file a second time under it
      const made = Object.values(blocks.files || {}).some((f) => f && String(f.name || "").toLowerCase().endsWith(`.${askWantFor(info)}`));
      if (!ans.failed && !ans.brief) kids.push(...this.fileButtons(info, made ? null : askWantFor(info), "a", false, state !== "done", null, made).childNodes);
      if (state === "partial" && d.stopped && !ans.estimate) {
        kids.push(h("button", { class: "btn small", type: "button", dataset: k("cont"), onclick: () => this.resume(info) }, "Continue"));
      }
      kids.push(h("button", { class: "btn small ghost icon-only chat-del", type: "button", dataset: k("del"), title: "Delete this question",
        "aria-label": `Delete the question: ${info.a.shown || info.a.request}`, onclick: () => this.remove(info) }, icon("trash")));
      out.push(h("div", { class: "chat-actions" }, kids));
      return out;
    },

    /** A next step that costs more than is spent without asking: what it is, its tokens, cost and time, and
     *  Continue (POST /continue). Nothing more is sent until it is pressed. */
    estimateNode(info, e) {
      const cost = Number(e.cost_usd || 0), facts = [];
      if (Number(e.tokens) > 0) facts.push(["AI tokens", `about ${fmtTokens(e.tokens)}`]);
      if (e.cost_usd !== undefined && e.cost_usd !== null) facts.push(["Cost", cost < 0.01 ? "under $0.01" : `about $${cost.toFixed(2)}`]);
      if (Number(e.seconds) > 0) facts.push(["Time", `about ${fmtDuration(Number(e.seconds))}`]);
      return h("section", { class: "chat-confirm v2-estimate", "aria-label": "Check before going on" },
        h("p", { class: "chat-confirm-title" }, e.what ? String(e.what) : "The next step is a big one"),
        facts.length ? h("dl", { class: "chat-confirm-facts" }, ...facts.map(([a, b]) => h("div", null, h("dt", null, a), h("dd", null, b)))) : null,
        h("p", { class: "chat-stats" }, "Nothing more is sent to the AI until you press Continue."),
        h("div", { class: "chat-actions" },
          h("button", { class: "btn small primary", type: "button", dataset: { key: `v2cont-${info.aid}` }, onclick: () => this.resume(info) }, "Continue")));
    },

    /** While working: the step and the real numbers the job counted ("Emails read: 120 of 185"), never a guess. */
    countNodes(info, c, state) {
      const st = info.st || {}, out = [];
      const step = String(c.step || askFillTime(askSaid(st, info.d || {}) || ASK_STATE_WORDS[state] || "", st));
      out.push(h("p", { class: "chat-status" }, state === "paused" ? null : crocDots(), plainDates(step)));
      const done = Math.max(0, Number(c.emails_done) || 0), all = Math.max(0, Number(c.emails_total) || 0);
      if (all > 0) {
        out.push(h("p", { class: "chat-stats" }, "Emails read: ", h("strong", null, num(Math.min(done, all))), ` of ${num(all)}`));
        const bar = h("div");
        bar.style.width = `${Math.min(100, (Math.min(done, all) / all) * 100).toFixed(1)}%`;
        out.push(h("div", { class: "progress chat-bar", role: "progressbar", "aria-label": "Emails read",
          "aria-valuemin": "0", "aria-valuemax": String(all), "aria-valuenow": String(Math.min(done, all)) }, bar));
      }
      if (Number(c.rows) > 0) out.push(h("p", { class: "chat-stats" }, `Rows read so far: ${num(Number(c.rows))}`));
      return out;
    },

    /** Each email an answer the AI looked up cites, numbered as the chat shows it: the ones its words number
     *  ([1] [2]), then those its table's rows cite, in row order. */
    citeNumbers(info) {
      const d = info.d || {}, nums = new Map();
      ((d.answer && d.answer.sources) || []).forEach((x, i) => { if (x && x.item_id != null && !nums.has(x.item_id)) nums.set(x.item_id, i + 1); });
      let n = ((d.answer && d.answer.sources) || []).length;
      for (const x of this.rowSources(info)) if (!nums.has(x.item_id)) nums.set(x.item_id, ++n);
      return nums;
    },

    /** One quiet line under an answer: how much of today's AI allowance it used, or that the AI gave no
     *  answer. Nothing about how the answer was built (the owner wants the chat clean). */
    factNodes(info, ans) {
      const st = info.st || {}, d = info.d || {};
      const tokens = st.tokens || (d.usage && d.usage.tokens) || 0;
      if (ans && ans.convs && ans.failed) {
        return [h("p", { class: "chat-stats" }, `The AI service gave no answer for ${plural(ans.convs, "conversation")}.`)];
      }
      const words = tokens ? askShareWords(tokens, ((this.status || {}).allowance || {}).tokens_per_day) : "";
      return words ? [h("p", { class: "chat-stats" }, askUsedNode(tokens, (this.status || {}).allowance))] : [];
    },

    /** The whole answer, here in the chat: every column, and the rows loaded as the reader scrolls (200 at a
     *  time), with the header and the first column fixed. Rows that need a look, and rows outside the dates, are
     *  a tab away, never another page. */
    previewNodes(info, title) {
      const counts = (info.preview && info.preview.counts) || {};
      const tabs = [["answer", "Answer"], ["review", "Needs a look"], ["outside", "Outside the dates"]]
        .filter(([t]) => t === "answer" || (counts[t] || 0) > 0);
      const tab = tabs.some(([t]) => t === info.gridTab) ? info.gridTab : "answer";
      const p = tab === "answer" ? info.preview : (info.tabRows || {})[tab];
      const key = `${title || "a"}-${tab}`;
      const g = (info.grids || (info.grids = {}))[key] || (info.grids[key] = { top: 0, left: 0 });
      const bar = tabs.length > 1 ? h("div", { class: "chat-grid-tabs", role: "group", "aria-label": "Which rows to show" },
        tabs.map(([t, label]) => h("button", { type: "button", class: "chat-grid-tab", "aria-pressed": String(t === tab),
          dataset: { key: `tab-${info.aid}-${title || ""}-${t}` }, onclick: () => this.gridTab(info, t) },
        label, h("span", { class: "chat-grid-n" }, num(counts[t] || 0))))) : null;
      if (!p || !p.rows) {
        return [h("div", { class: "chat-grid" }, bar, h("p", { class: "chat-grid-foot chat-status" }, crocDots(), "Loading the rows…"))];
      }
      const cols = (p.columns || []).filter((c) => !c.hidden);
      const rows = p.rows, total = Math.max(p.total || 0, rows.length);
      // the table the AI wrote in its reply: every row in the chat (no paging, no box to scroll), each row with
      // numbered links to the emails it cites
      const d = info.d || {};
      const whole = !title && tab === "answer" && !!(d.answer && d.answer.agent);
      const nums = whole ? this.citeNumbers(info) : null;
      // a cell of the AI's table, read as its words are (askInline): no [n] in a cell is a cite (its row's are)
      const md = (x) => askInline(x, { sources: [] }, this.base());
      const rowCites = (r) => {
        if (!nums) return [];
        const first = Object.values(r.cells || {}).find((c) => c && (c.src || []).length);
        return ((first && first.src) || []).filter((x) => x && nums.has(x.item_id))
          .map((x) => askCite(x, nums.get(x.item_id), this.base()));
      };
      const table = h("table", { class: "chat-table", "aria-rowcount": String(total + 1) },
        h("caption", { class: "sr-only" }, `${title || "The answer"}: ${plural(total, "row")}, ${plural(cols.length, "column")}`),
        h("thead", null, h("tr", null, h("th", { scope: "col", class: "chat-sno" }, "S.No"), cols.map((c) => h("th", { scope: "col" }, whole ? md(c.label) : c.label)))),
        h("tbody", null, rows.map((r, i) => h("tr", askRowOpen(askRowSources(r), this.base()), h("td", { class: "chat-sno" }, num(i + 1)), cols.map((c, k) => {
          const cell = (r.cells || {})[c.key];
          const full = askCellText(cell, c), t = askNameOnly(full);
          const dim = !cell || cell.flag === "missing" || cell.flag === "pending";
          // a file of a list of attachments: its name downloads it; a sender or recipient: the name, the address under it
          const ppl = cell && !Number.isInteger(cell.att) ? askPeople(full) : null;
          const body = cell && Number.isInteger(cell.att)
            ? h("a", { class: "chat-file-link", href: askAttHref(this.sid, cell.att), download: "", title: `Download ${full}` }, icon("download"), t)
            : ppl ? [h("span", { class: "chat-who" }, ppl.map((x) => x[0] || x[1]).join(", ")),
              h("span", { class: "chat-addr" }, ppl.map((x) => x[1]).join(", "))]
            // the AI's own table: its cell as markdown shows it (its **bold**, `code` and links), every character kept
            : whole ? full.split("\n").flatMap((x, j) => (j ? [h("br"), ...md(x)] : md(x)))
            // two values the AI wrote in one cell ("Lucas Ferrante<br>Noor Valencia"): one under the other
            : t.includes("\n") ? t.split("\n").flatMap((x, j) => (j ? [h("br"), x] : [x]))
            : t;
          if (whole) return h("td", { class: dim ? "dim" : null }, body, k === cols.length - 1 ? rowCites(r) : null);
          return h("td", { class: dim ? "dim" : null, title: full.length > 40 || full !== t ? full : null }, body);
        })))));
      const more = Math.max(0, total - rows.length);
      const wrap = h("div", { class: whole ? "chat-table-wrap chat-table-all" : "chat-table-wrap", tabindex: "0", role: "region", "aria-label": `${title || "The answer"}, ${plural(total, "row")}`,
        onscroll: () => {
          g.top = wrap.scrollTop; g.left = wrap.scrollLeft;
          if (more && !info.gridErr && wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 240) this.moreRows(info, tab);
        } }, table);
      // columns past the right edge: say so (nothing else shows it on a phone)
      const side = h("span", { class: "chat-grid-side", hidden: true }, `Scroll sideways for all ${plural(cols.length, "column")}`);
      requestAnimationFrame(() => {
        if (g.top || g.left) { wrap.scrollTop = g.top; wrap.scrollLeft = g.left; }
        side.hidden = info.asList || wrap.scrollWidth <= wrap.clientWidth + 4;
      });
      // Change the presentation of the same verified rows locally. Keep the original
      // cell content (including attachment links), with no new lookup or export.
      const switchView = h("button", { type: "button", class: "chat-link chat-switch",
        dataset: { key: `view-${info.aid}-${key}` }, onclick: () => showRows(!info.asList) });
      const showRows = (list) => {
        info.asList = list;
        switchView.textContent = list ? "Show as table" : "Show as numbered list";
        if (list) {
          const entries = Array.from(table.tBodies[0].rows, (row) => h("li", null, cols.map((c, i) => {
            const cell = row.cells[i + 1];
            return h("div", { class: cell.className }, cols.length > 1 ? h("strong", null, c.label, " · ") : null,
              Array.from(cell.childNodes, (node) => node.cloneNode(true)));
          })));
          wrap.replaceChildren(h("ol", { class: "chat-numbered" }, entries));
        } else wrap.replaceChildren(table);
        side.hidden = list || wrap.scrollWidth <= wrap.clientWidth + 4;
      };
      const question = info.a && (info.a.shown || info.a.request);
      if (whole) {
        // the reply's own table: the rows load in full (loadPreview); only "scroll sideways" when it is wider
        // than the chat, never a count or "Show more" of the app's. Rows that did not load are asked for again by
        // themselves (a few times, a little later each time), then with "Try again" (there is no Show more here)
        if (more && !info.gridBusy && !info.gridErr) setTimeout(() => this.moreRows(info, tab), 0);
        const tries = info.gridTries || 0;
        if (more && !info.gridBusy && info.gridErr && tries < ASK_GRID_RETRIES && !info.gridRetry) {
          info.gridRetry = setTimeout(() => { info.gridRetry = null; info.gridTries = tries + 1; info.gridErr = null; this.moreRows(info, tab); }, 1500 * (tries + 1));
        }
        const again = more && info.gridErr && tries >= ASK_GRID_RETRIES
          ? h("button", { class: "chat-link", type: "button", dataset: { key: `rows-again-${info.aid}-${tab}` },
            onclick: () => { info.gridErr = null; info.gridTries = 0; this.moreRows(info, tab); } }, "Try again") : null;
        return [h("div", { class: "chat-grid" }, askTableTop(null, askTableHref(this.sid, info.aid), ""), bar, wrap, h("div", { class: "chat-grid-foot" }, side,
          info.gridErr ? h("span", { class: "chat-error", role: "alert" }, more ? `${num(rows.length)} of ${num(total)} rows loaded: the rest did not load${again ? "." : ", trying again…"}` : info.gridErr) : null, again))];
      }
      showRows(info.asList ?? /\b(?:as a|use a|give me a) numbered list[.!? ]*$/i.test(question || ""));
      const foot = h("div", { class: "chat-grid-foot" },
        switchView,
        h("span", { class: "chat-grid-count" }, !total ? "No rows" : more ? `Showing ${num(rows.length)} of ${num(total)} rows` : `All ${plural(total, "row")}`),
        more ? h("button", { class: "chat-link", type: "button", disabled: !!info.gridBusy, dataset: { key: `rows-${info.aid}-${title || ""}-${tab}` },
          onclick: () => { info.gridErr = null; this.moreRows(info, tab); } },
        info.gridBusy ? "Loading…" : `Show ${num(Math.min(more, ASK_GRID_STEP))} more`) : null,
        side,
        info.gridErr ? h("span", { class: "chat-error", role: "alert" }, info.gridErr) : null);
      return [h("div", { class: "chat-grid" }, askTableTop(null, askTableHref(this.sid, info.aid), ""), bar, wrap, foot)];
    },

    gridTab(info, t) {
      info.gridTab = t;
      if (t !== "answer" && !(info.tabRows && info.tabRows[t])) this.moreRows(info, t);
      else this.renderInfo(info);
    },

    /** The next rows of one tab of the answer, added under the ones shown. */
    async moreRows(info, tab = "answer") {
      if (info.gridBusy) return;
      const p = tab === "answer" ? info.preview : (info.tabRows || {})[tab];
      if (p && p.rows && p.rows.length >= (p.total || 0)) return;
      const gen = this.gen, base = info.preview;
      info.gridBusy = true;
      info.gridErr = null;
      this.renderInfo(info);
      try {
        const v = base && base.v ? `&v=${base.v}` : "";
        const r = await api(`${this.askUrl(info.aid)}/table?tab=${tab}${v}&offset=${p && p.rows ? p.rows.length : 0}&limit=${ASK_GRID_STEP}`);
        if (gen !== this.gen || info.preview !== base) return;
        if (tab === "answer") {
          p.rows = p.rows.concat(r.rows || []);
          p.total = r.total;
          info.previewSig = askRowsSig(p);
          info.gridTries = 0;
        } else {
          const t = info.tabRows || (info.tabRows = {});
          t[tab] = p && p.rows ? Object.assign(p, { rows: p.rows.concat(r.rows || []), total: r.total }) : r;
        }
      } catch (e) {
        if (!this.handle(e)) info.gridErr = "These rows did not load. Press Show more to try again.";
      } finally {
        info.gridBusy = false;
        info.gridSig = (info.gridSig || 0) + 1;
        this.renderInfo(info);
      }
    },

    /** Download the answer, stop or continue the reading, delete the question. */
    actions(info, final) {
      const d = info.d || {}, p = info.preview, st = info.st || {};
      const k = (x) => ({ key: `${x}-${info.aid}` });
      // an answer in words that is only "nothing was found" (no rows): no file or table of it is worth opening
      const answered = !!(d.answer && d.answer.text) && d.answer.count !== 0 && d.answer.text !== d.empty_label;
      const hasTable = !!(p && p.columns && p.columns.length) && (final ? true : (p.rows || []).length > 0);
      const c = (p && p.counts) || {};
      const tooMany = (c.answer || 0) + (c.review || 0) + (c.outside || 0) > ASK_MAX_ROWS;
      const partial = st.state !== "done";
      const kids = [];
      if (hasTable && (final || !st.narrowing) && (final ? (c.answer || c.review || c.outside || answered || st.rows) : true)) {
        // once changes were typed below, this reply's files are the answer as the question found it (as it says):
        // its own narrowing included ("everyone except …")
        const firstV = d.found !== null && d.found !== undefined ? (d.found_v || 1) : null;
        kids.push(...this.fileButtons(info, final ? askWantFor(info) : null, "a", tooMany, partial, firstV).childNodes);
      }
      if (!final && !ASK_STATIC.has(d.kind) && !ASK_STATIC.has(d.route)) {
        kids.push(h("button", { class: "btn small", type: "button", dataset: k("stop"), disabled: info.stopping,
          onclick: () => this.stop(info) }, info.stopping ? "Stopping…" : "Stop"));
      }
      if (final && st.state === "partial" && d.stopped) {
        // a question the AI looks up step by step goes on from its last step: it reads no conversations
        kids.push(h("button", { class: "btn small", type: "button", dataset: k("cont"), onclick: () => this.resume(info) }, d.agent ? "Continue" : "Continue reading"));
      }
      if (final) {
        kids.push(h("button", { class: "btn small ghost icon-only chat-del", type: "button", dataset: k("del"), title: "Delete this question",
          "aria-label": `Delete the question: ${info.a.shown || info.a.request}`, onclick: () => this.remove(info) }, icon("trash")));
      }
      return h("div", { class: "chat-actions" }, kids);
    },

    /** The answer as a file: one quiet "Download" that opens every type in place. Only a type the user asked for (want), or
     *  the files of a list of attachments, is a button of its own in front of it (owner, 2026-12-25). */
    fileButtons(info, want, key, tooMany = false, partial = false, atV = null, given = false) {
      const v = atV || this.baseV(info);
      const d = info.d || {};
      const isFiles = d.route === "files" || d.kind === "files";
      const btn = ([fmt, name]) => h("a", { class: "btn small", href: askDownloadHref(this.sid, info.aid, fmt, v), download: "",
        dataset: { key: `${key}-${fmt}-${info.aid}`, fmt },
        "aria-label": partial ? `Download what was found so far as ${name}` : `Download as ${name}` }, icon("download"), name);
      // a list of attachments: the files themselves, in one zip, come with the four
      const all = (isFiles ? [["attachments", "All files (.zip)"]] : []).concat(ASK_FILES, ASK_MORE_FILES.filter(([fmt]) => !isFiles || fmt !== "attachments"))
        .filter(([fmt]) => askZipHolds(d, fmt));
      const files = tooMany ? [] : all.map(btn);
      const first = files.find((a) => a.dataset.fmt === want) || (isFiles ? files.find((a) => a.dataset.fmt === "attachments") : null) || null;
      if (first) {
        first.classList.add("primary");
        if (first.dataset.fmt === want) first.lastChild.textContent = `Download ${ASK_FILE_NAMES[want]}`;
      }
      const rest = files.filter((a) => a !== first);
      const menu = rest.length ? h("details", { class: "chat-more-fmt" },
        h("summary", { class: "btn small ghost", dataset: { key: `${key}-more-${info.aid}` }, "aria-label": "Download this answer: choose a file type" },
          icon("download"), first || given ? "Other formats" : "Download"),
        h("div", { class: "chat-actions" }, rest)) : null;
      return h("div", { class: "chat-actions" }, first, menu);
    },

    /** A wait for the AI service while it makes a change typed after a finished answer ("Waiting 11 s for the
     *  per-minute limit"): shown with that change, not as part of the answer. */
    waitNote(info) {
      const st = info.st || {}, d = info.d || {};
      return ASK_FINAL.has(st.state) && st.note && st.note !== d.not_narrowed ? st.note : null;
    },

    /** The reply to one message typed after an answer. */
    followNodes(info, f, i, last) {
      const key = `f${f.n || "o" + i}`;
      if (f.state === "held") return [h("p", { class: "chat-status" }, crocDots(), "Waiting until your question is understood…")];
      if (f.state === "working") {
        const wait = this.waitNote(info);
        return [h("p", { class: "chat-status" }, crocDots(), "Working on it…"), wait ? h("p", { class: "chat-stats" }, plainDates(wait)) : null].filter(Boolean);
      }
      if (f.state === "new") {
        const err = info.askErr[f.n];
        if (info.busyWait.has(f.n)) return [h("p", { class: "chat-status" }, crocDots(), "Waiting for the question before this one to finish…")];
        if (!err) return [h("p", { class: "chat-status" }, crocDots(), "Looking into it…")];
        if (err.final) return [h("p", { class: "chat-error" }, err.msg)];
        return [h("p", { class: "chat-error" }, err), h("div", { class: "chat-actions" },
          h("button", { class: "btn small", type: "button", dataset: { key: `retry-${info.aid}-${f.n}` },
            onclick: () => { info.asked.delete(f.n); this.askFrom(info, f); } }, "Try again"))];
      }
      if (f.state === "error") {
        // the newest message only (an older one was followed by others): sent once more as it was
        const list = this.followList(info);
        const again = list[list.length - 1] === f && f.text;
        return [h("p", { class: "chat-error" }, plainDates(f.reply || "That did not work.")), again ? h("div", { class: "chat-actions" },
          h("button", { class: "btn small", type: "button", dataset: { key: `retry-${info.aid}-${key}` },
            onclick: () => this.retryFollow(info, f) }, "Try again")) : null].filter(Boolean);
      }
      if (f.state === "file") {
        // while the question still narrows its list, the list is everyone: no file of it yet
        if ((info.st || {}).narrowing) return [h("p", { class: "chat-status" }, "The list is still being narrowed as your question asks; its files come when it is done.")];
        const started = info.downloaded.has(f.n);
        // the turn's own version: a later change never turns its buttons into a file of another table
        return [h("p", { class: "chat-answer" }, started
          ? `Downloading the ${ASK_FILE_NAMES[f.fmt] || "file"} of “${info.a.shown || info.a.request}”. If it does not start, use the button below.`
          : `Here it is as ${ASK_FILE_A[f.fmt] || "a file"}.`), this.fileButtons(info, f.fmt, key, false, false, (f.download && f.download.v) || null)];
      }
      const rows = f.rows !== null && f.rows !== undefined && f.state === "done" ? ` Now ${plural(f.rows, "row")}.` : "";
      if (f.later && ASK_FINAL.has((info.st || {}).state) && !(info.d || {}).confirm && ASK_FILE_NAMES[f.later]) {
        // the file it asked for before the answer was read: the answer is here now
        return [h("p", { class: "chat-answer" }, info.downloaded.has(f.n)
          ? `Downloading the ${ASK_FILE_NAMES[f.later]} of “${info.a.shown || info.a.request}”. If it does not start, use the button below.`
          : `The answer is ready. Here it is as ${ASK_FILE_A[f.later] || "a file"}.`), this.fileButtons(info, f.later, key)];
      }
      const out = [h("p", { class: "chat-answer" }, plainDates(f.reply || "Done."), rows)];
      if (f.note) out.push(h("p", { class: "chat-stats" }, plainDates(f.note)));
      // the column it added waits for Start on the card above: its empty cells are not read yet
      const card = (info.d || {}).confirm;
      if (last && f.state === "done" && card && card.column && (info.d || {}).stopped && (info.st || {}).state === "partial") {
        out.push(h("p", { class: "chat-answer" }, ASK_COLUMN_WAITS));
      }
      if (last && f.state === "done" && this.hasTable(info)) {
        const p = info.preview, d = info.d || {}, ans = d.answer;
        // an answer in words (In depth's "Read the next ones"): its words were updated where it stands above; never
        // the list of the emails it read, which the chat does not show as the answer
        const prose = ans && ans.text && !ans.table && (ans.agent || d.route === "answer");
        if (prose) out.push(h("p", { class: "chat-stats" }, "The answer above now includes them."));
        else if (p && p.rows && p.rows.length) out.push(...this.previewNodes(info, "The changed answer"));
        out.push(this.fileButtons(info, null, key));
      }
      return out;
    },
  };

  // ---------------------------------------------------------------- an answer's whole table, in its own tab
  /** One table of an answer in a tab of its own: all its rows over the whole window, the answer's files, and the way back to
   *  the chat, which stays as it was in its own tab. ?table=NAME: a saved table; ?words=K: the Kth table in its words. */
  const TablePage = {
    gen: 0, pingT: null,

    async open(sid, aid, params) {
      const gen = ++this.gen, base = `/api/sessions/${sid}`, url = askUrlOf(sid, aid), was = document.title;
      App.cleanup = () => { this.gen++; clearInterval(this.pingT); document.title = was; };
      clearInterval(this.pingT);
      // the file is kept as long as a page of it is open
      this.pingT = setInterval(() => { api(`${base}/ping`, { method: "POST" }).catch(() => {}); }, 60000);
      setView(h("div", { class: "viewer table-page" }, h("p", { class: "chat-status table-page-wait" }, crocDots(), "Opening the table…")));
      let d;
      try { d = await api(url); } catch (e) { if (gen === this.gen) this.gone(sid, e.status === 404 ? "" : e.message); return; }
      if (gen !== this.gen) return;
      const ans = d.answer || {}, name = params.get("table");
      const block = name !== null ? ((ans.blocks || {}).tables || {})[name] : null;
      let node = null;
      if (block) node = askV2Table({ url: `${url}/results/${encodeURIComponent(name)}`, block: Object.assign({}, block, { title: "" }), base, key: `page-${aid}` }).node;
      else if (name === null) {
        const nodes = askV2Parts(ans.text || "").filter((p) => p.text !== undefined && p.text.trim())
          .flatMap((p) => askAnswerNodes(Object.assign({}, ans, { text: p.text, sources: ans.sources || [] }), base));
        node = askWordTables(nodes)[Number(params.get("words")) || 0] || null;
      }
      if (!node) { this.gone(sid, ""); return; }
      const asked = d.shown || d.request || "", title = (block && block.title) || asked || "Table";
      document.title = `${title} · ${was}`;
      const v = d.current_v || 1;
      // a list whose reading ended early says so here too: without it "172 rows" reads as all there are. Rows typed in the
      // words may come from any list of the answer
      const short = [...new Set((block ? [block] : Object.values((ans.blocks || {}).tables || {})).map((b) => b && b.unfinished).filter(Boolean).map(String))];
      const file = ([fmt, label]) => h("a", { class: "btn small", href: askDownloadHref(sid, aid, fmt, v), download: "", "aria-label": `Download the answer as ${label}` }, icon("download"), label);
      const more = ASK_MORE_FILES.filter(([fmt]) => askZipHolds(d, fmt));
      setView(h("div", { class: "viewer table-page" },
        h("header", { class: "table-page-head" },
          h("a", { class: "btn small ghost", href: `#/f/${sid}`, "aria-label": "Back to chat", onclick: () => { App.openChat = sid; } }, icon("back"), h("span", null, "Back to chat")),
          h("div", { class: "table-page-title" }, h("h1", { tabindex: "-1" }, title), title !== asked && asked ? h("p", null, asked) : null),
          h("div", { class: "chat-actions" }, ASK_FILES.map(file), h("details", { class: "chat-more-fmt ask-more-fmt" },
            h("summary", { class: "btn small" }, "More formats"), h("div", { class: "chat-actions" }, more.map(file))))),
        short.map((t) => h("p", { class: "chat-stats chat-check" }, t)),
        node));
    },

    gone(sid, message) {
      setView(h("div", { class: "gate" }, h("h1", null, "This table is not available"),
        h("p", { class: "muted" }, message || "The file or the question may have been deleted. Files are removed when nobody has looked at them for a while."),
        h("a", { class: "btn primary", href: `#/f/${sid}` }, "Back to the mailbox")));
    },
  };

  const AskPage = {
    sid: null, aid: null, el: null, isOpen: false, gen: 0, d: null, st: null, last: 0, tab: "answer", page: null, shown: 0,
    timer: null, errors: 0, pending: 0, stopping: false, detailSig: "", pop: null, lastAnchor: null, pingT: null, title: "",
    view: "table", chartData: null, chartKey: "",

    base() { return `/api/sessions/${this.sid}`; },
    askUrl() { return askUrlOf(this.sid, this.aid); },

    async open(sid, aid) {
      this.leave();
      Object.assign(this, { sid, aid, isOpen: true, title: document.title });
      App.cleanup = () => this.leave();
      document.addEventListener("pointerdown", this.onOutside, true);
      document.addEventListener("visibilitychange", this.onVisible);
      this.build();
      setView(this.el.root);
      this.pingT = setInterval(() => this.ping(), 60000);
      api(`/api/sessions/${sid}`).then((s) => { if (this.el && this.sid === sid) setText(this.el.file, s.filename || ""); })
        .catch((e) => { if (e.status === 404) this.gone(); });
      await this.show();
    },

    leave() {
      this.gen++;
      this.stopPolling();
      clearInterval(this.pingT);
      document.removeEventListener("pointerdown", this.onOutside, true);
      document.removeEventListener("visibilitychange", this.onVisible);
      if (this.title) document.title = this.title;
      Object.assign(this, { sid: null, aid: null, el: null, isOpen: false, d: null, st: null, page: null, pop: null,
        pingT: null, detailSig: "", title: "", view: "table", chartData: null, chartKey: "" });
    },

    async ping() {
      if (!this.sid) return;
      try { await api(`${this.base()}/ping`, { method: "POST" }); } catch (e) { if (e.status === 404) this.gone(); }
    },

    gone(message) {
      this.leave();
      setView(h("div", { class: "gate" },
        h("h1", null, "This answer is not available"),
        h("p", { class: "muted" }, message || "The file or the question may have been deleted. Files are removed when nobody has looked at them for a while."),
        h("a", { class: "btn primary", href: "#/" }, "Go to your files")));
    },

    onOutside: (e) => {
      const p = AskPage.pop;
      if (p && !p.node.contains(e.target) && !(p.anchor && p.anchor.contains(e.target))) AskPage.closePop(false);
    },
    /** Back to the chat this table was opened from: one step back keeps the chat as it was. Opened some other way
     *  (a link, a reload), the mailbox opens with its chat. */
    backToChat() {
      if (App.chatBack === this.sid) { App.chatBack = null; history.back(); return; }
      App.openChat = this.sid;
      location.hash = `#/f/${this.sid}`;
    },

    onVisible: () => {
      // Back from the chat tab: changes typed there show here too.
      const a = AskPage;
      if (a.isOpen && a.aid && document.visibilityState === "visible" && !a.pop) { a.guard(a.reloadAll()); a.schedule(0); }
    },

    // ---------------------------------------------------------------- polling
    stopPolling() { clearTimeout(this.timer); this.timer = null; },
    schedule(ms) {
      clearTimeout(this.timer);
      this.timer = this.isOpen ? setTimeout(() => this.tick(), ms) : null;
    },
    /** How long until the next look: every second while reading, every 5 s while waiting, not at all when finished. */
    delay() {
      const s = this.st && this.st.state;
      if (this.pending > 0 || !s || ASK_RUNNING.has(s)) return 1000;
      return ASK_WAITING.has(s) ? 5000 : 0;
    },
    guard(promise) {
      return Promise.resolve(promise).catch((e) => { if (!this.handle(e)) toast(e.message, "error"); });
    },

    async tick() {
      this.timer = null;
      if (!this.isOpen) return;
      const gen = this.gen;
      try {
        let more = false;
        if (this.pending > 0 || !this.st || !ASK_FINAL.has(this.st.state)) more = await this.pollEvents(gen);
        if (gen !== this.gen) return;
        this.errors = 0;
        const ms = more ? 200 : this.delay();
        if (ms) this.schedule(ms);
      } catch (e) {
        if (gen !== this.gen || this.handle(e)) return;
        this.errors++;
        if (this.errors === 1) toast(e.message, "error");
        this.schedule(Math.min(30000, 5000 * this.errors));
      }
    },

    /** New events since the last look; returns true when more are waiting. */
    async pollEvents(gen) {
      const r = await api(`${this.askUrl()}/events?after=${this.last}`);
      if (gen !== this.gen) return false;
      const was = this.st && this.st.state;
      const events = r.events || [];
      this.last = r.last;
      let detail = false, rows = false, refined = null;
      for (const ev of events) {
        if (["understood", "stage", "timeline", "units"].includes(ev.type)) detail = true;
        else if (ev.type === "rows") rows = true;
        else if (ev.type === "refined") { detail = rows = true; refined = ev; }     // its words are in the kept chat
        else if (["done", "partial", "error"].includes(ev.type)) detail = rows = true;
      }
      this.st = r.state || this.st;
      const now = this.st && this.st.state;
      // After a POST that queued the question, keep looking for a few seconds until the server shows it moving.
      this.pending = ASK_FINAL.has(now) ? Math.max(0, this.pending - 1) : 0;
      if (now !== was) detail = true;                       // the buttons follow the state
      if (ASK_FINAL.has(now)) this.stopping = false;
      if (ASK_FINAL.has(now) && was && !ASK_FINAL.has(was)) rows = true;
      this.renderProgress();
      if (detail) await this.loadDetail(gen);
      if (gen !== this.gen) return false;
      if (refined) this.sayRefined(refined);
      if (rows) await this.newRows(gen);
      return events.length >= 200;
    },

    /** What a change the AI worked on says. The event holds only its version and flags; the words are the reply
     *  kept with the typed message (n) in the question's chat, so nothing typed or written is in the events. */
    sayRefined(ev) {
      const d = this.d || {};
      const e = ev.n ? (d.chat || []).find((c) => c.n === ev.n) : null;
      if (e && e.state === "new") this.say("That is a new question, not a change to this table: it is asked in the chat.");
      else if (e && e.state !== "working") this.say(e.reply || "Done.", e.state === "error");
      else if (ev.first) { if (d.not_narrowed || d.undo_label) this.say(d.not_narrowed || `Narrowed by the AI: ${d.undo_label}`); }
      else if (ev.failed) this.say("I could not work out that change. Try saying it another way.", true);
      else this.say("Done.");
    },

    /** Rows changed: show them, unless the person is further down the table (then offer a refresh instead). */
    async newRows(gen) {
      if (this.shown > ASK_PAGE) { this.el.fresh.hidden = false; return; }
      await this.loadTable(true, gen);
    },

    /** Errors any Ask call can get; true when handled here. */
    handle(e) {
      if (!this.el) return true;
      if (e.code === "ask_off") { this.gone("Ask is not available on this server."); return true; }
      if (e.code === "ask_code") { this.gone("Ask needs its code first: go back to the mailbox, open Ask and enter the code."); return true; }
      if (e.code === "ask_gone") { this.gone(e.message); return true; }
      return false;
    },

    // ---------------------------------------------------------------- loading
    async show() {
      const gen = ++this.gen;
      Object.assign(this, { d: null, st: null, last: 0, tab: "answer", page: null, shown: 0, stopping: false,
        pending: 0, detailSig: "", errors: 0 });
      try {
        // Events from before are skipped: the answer loaded below already shows what they did.
        for (;;) {
          const r = await api(`${this.askUrl()}/events?after=${this.last}`);
          if (gen !== this.gen) return;
          this.last = r.last;
          this.st = r.state;
          if ((r.events || []).length < 200) break;
        }
        this.renderProgress();
        await Promise.all([this.loadDetail(gen), this.loadTable(true, gen)]);
      } catch (e) {
        if (gen === this.gen && !this.handle(e)) {
          if (e.status === 404) this.gone(); else toast(e.message, "error");
        }
      }
      if (gen === this.gen && this.delay()) this.schedule(this.delay());
    },

    async loadDetail(gen = this.gen) {
      const d = await api(this.askUrl());
      if (gen !== this.gen) return;
      this.d = d;
      this.st = Object.assign({}, d.progress, { state: d.state, why: d.why, label: d.label, note: d.note,
        resume_at: d.resume_at, ahead: (d.queue && d.queue.ahead) || 0 });
      this.renderDetail();
      this.renderProgress();
    },

    async loadTable(reset, gen = this.gen) {
      if (!this.aid) return;
      const tab = this.tab;
      const offset = reset || !this.page ? 0 : this.page.rows.length;
      const r = await api(`${this.askUrl()}/table?tab=${tab}&offset=${offset}&limit=${ASK_PAGE}`);
      if (gen !== this.gen || tab !== this.tab) return;
      if (offset === 0 || !this.page) this.page = r;
      else Object.assign(this.page, { rows: this.page.rows.concat(r.rows || []), total: r.total, counts: r.counts, v: r.v });
      this.shown = this.page.rows.length;
      if (offset === 0) this.el.fresh.hidden = true;
      this.renderTabs();
      this.renderTable();
      this.renderDownloads();
    },

    async reloadAll() {
      const gen = this.gen;
      await Promise.all([this.loadDetail(gen), this.loadTable(true, gen)]);
    },

    /** A POST said the question is queued again: look at it right away, and for a few seconds even if it still looks finished. */
    wake() {
      this.pending = 5;
      this.renderProgress();
      this.schedule(0);
    },

    // ---------------------------------------------------------------- actions
    async stop() {
      const el = this.el;
      this.stopping = true;
      this.renderProgress();
      try {
        const r = await api(`${this.askUrl()}/stop`, { method: "POST", body: {} });
        if (r.state !== "stopping") this.stopping = false;
        this.schedule(0);
      } catch (e) {
        this.stopping = false;
        this.renderProgress();
        if (!this.handle(e)) toast(e.message, "error");
      }
      // Stop may now be hidden: keep the keyboard on the page, not lost
      const next = [el.stop, el.cont].find((b) => !b.hidden);
      (next || el.curQ).focus({ preventScroll: true });
    },

    async resume() {
      try {
        await api(`${this.askUrl()}/continue`, { method: "POST", body: {} });
        this.wake();
        await this.loadDetail();
        this.el.stop.focus();
      } catch (e) { if (!this.handle(e)) toast(e.message, "error"); }
    },

    baseV() { return this.page ? this.page.v : (this.d && this.d.current_v) || 1; },

    /** Table changes from the menus: made at once, or queued when the AI has to read something. */
    async ops(list) {
      this.closePop(true);
      try {
        const r = await api(`${this.askUrl()}/ops`, { method: "POST", body: { base_v: this.baseV(), ops: list } });
        this.say(r.label ? `Done: ${r.label}` : "Done.");
        if (r.queued) this.wake();
        await this.reloadAll();
      } catch (e) { this.changeFailed(e); }
    },

    changeFailed(e) {
      if (this.handle(e)) return;
      this.say(e.message, true);
      if (e.code === "stale") this.guard(this.reloadAll());
    },

    async refine() {
      const el = this.el;
      const text = el.refineIn.value.trim();
      if (!text) { el.refineIn.focus(); return; }
      el.refineBtn.disabled = true;
      try {
        const r = await api(`${this.askUrl()}/refine`, { method: "POST", body: { text, base_v: this.baseV() } });
        el.refineIn.value = "";
        if (r.kind === "queued") { this.say(r.reply || "Working on it…"); this.wake(); return; }
        this.say(r.kind === "undo" ? (r.reply || "Undone.") : r.label ? `Done: ${r.label}` : "Done.");
        if (r.queued) this.wake();
        await this.reloadAll();
      } catch (e) {
        this.changeFailed(e);
      } finally {
        el.refineBtn.disabled = false;
      }
    },

    async undo() {
      try {
        await api(`${this.askUrl()}/undo`, { method: "POST", body: { base_v: this.baseV() } });
        this.say("Undone.");
        await this.reloadAll();
        if (!this.el.undo.disabled) this.el.undo.focus(); else this.el.refineIn.focus();
      } catch (e) { this.changeFailed(e); }
    },

    say(text, error) {
      if (!this.el) return;
      this.el.refineMsg.textContent = plainDates(text);
      this.el.refineMsg.classList.toggle("ask-error", !!error);
    },

    fill(input, text) {
      input.value = text;
      input.focus();
      input.scrollIntoView({ block: "nearest" });
    },

    pickTab(id) {
      if (id === this.tab) return;
      this.tab = id;
      this.shown = 0;
      this.closePop(false);
      this.renderTabs();
      this.guard(this.loadTable(true));
    },

    /** An email from a source opens in its own tab, in the mailbox (where it can also be printed or saved as PDF). */
    openEmail(id) {
      if (!id) return;
      this.closePop(false);
      window.open(askMailHref(this.base(), id), "_blank", "noopener");
    },

    // ---------------------------------------------------------------- popover (sources, menus, small forms)
    openPop(anchor, title, kids) {
      this.closePop(false);
      this.lastAnchor = anchor;
      const close = h("button", { class: "btn ghost small icon-only", type: "button", "aria-label": "Close", title: "Close", onclick: () => this.closePop(true) }, icon("x"));
      const body = h("div", { class: "ask-pop-body" }, kids);
      const node = h("div", { class: "ask-pop", role: "dialog", "aria-labelledby": "ask-pop-title" },
        h("div", { class: "ask-pop-head" }, h("h3", { id: "ask-pop-title" }, title), close), body);
      this.pop = { node, anchor, body };
      const host = this.el.body;
      host.append(node);
      const a = anchor.getBoundingClientRect(), b = host.getBoundingClientRect();
      node.style.top = `${Math.max(0, a.bottom - b.top + host.scrollTop + 4)}px`;
      const w = node.getBoundingClientRect().width;
      node.style.left = `${Math.max(12, Math.min(a.left - b.left + host.scrollLeft, b.width - w - 12))}px`;
      node.scrollIntoView({ block: "nearest" });
      this.focusPop();
    },
    setPop(kids) {
      if (!this.pop) return;
      this.pop.body.replaceChildren(...kids);
      this.focusPop();
    },
    focusPop() {
      const n = this.pop.node;
      (n.querySelector(".ask-pop-body :is(input, select, button)") || n.querySelector("button")).focus({ preventScroll: true });
    },
    closePop(focus) {
      if (!this.pop) return;
      const { node, anchor } = this.pop;
      this.pop = null;
      const inside = node.contains(document.activeElement);
      node.remove();
      if (!focus && !inside) return;
      // The table may have been drawn again while the pop-up was open: find the same control by its key.
      const key = anchor && anchor.dataset && anchor.dataset.key;
      const again = anchor && anchor.isConnected ? anchor
        : key ? this.el.body.querySelector(`[data-key="${CSS.escape(key)}"]`) : null;
      (again || this.el.curQ).focus({ preventScroll: true });
    },
    menuBtn(label, fn) { return h("button", { class: "btn ghost small", type: "button", onclick: fn }, label); },

    sourcesPop(title, cell, anchor) {
      const src = cell.src || [], also = cell.also || [];
      const kids = src.map((s) => this.sourceNode(s, cell.v));
      if (!src.length && cell.flag === "edited") kids.push(h("p", { class: "ask-check" }, "Edited by you"));
      const moreSrc = (cell.src_total || 0) - src.length;
      if (moreSrc > 0) kids.push(h("p", { class: "small muted" }, `…and ${plural(moreSrc, "more email")}.`));
      if (also.length) {
        kids.push(h("h4", { class: "ask-sub" }, "Also seen"));
        for (const s of also) kids.push(this.sourceNode(s, s.value, true));
        const moreAlso = (cell.also_total || 0) - also.length;
        if (moreAlso > 0) kids.push(h("p", { class: "small muted" }, `…and ${plural(moreAlso, "more value")}.`));
      }
      this.openPop(anchor, title, kids);
    },

    sourceNode(s, value, also) {
      if (s.origin === "edited") return h("div", { class: "ask-src" }, h("p", { class: "ask-check" }, s.check || "Edited by you"));
      const meta = [fmtDate(s.date) || s.date, s.sender].filter(Boolean).join(" · ");
      return h("div", { class: "ask-src" },
        also && s.value ? h("p", { class: "ask-also" }, s.value) : null,
        meta ? h("p", { class: "ask-src-meta" }, meta) : null,
        s.subject ? h("p", { class: "ask-src-subj" }, s.subject) : null,
        s.attachment ? h("p", { class: "small muted" }, `In the attachment ${s.attachment}`) : null,
        s.quote ? h("blockquote", { class: "ask-quote" }, this.quoteNodes(s, value)) : null,
        s.check ? h("p", { class: "ask-check" }, s.check) : null,
        s.item_id ? h("button", { class: "btn small", type: "button", onclick: () => this.openEmail(s.item_id) }, icon("open"), "Open email") : null);
    },

    /** The quote as text nodes, with the value inside a <mark>. */
    quoteNodes(s, value) {
      const q = String(s.quote || "");
      const v = String(value || "").trim();
      let a = v ? q.toLowerCase().indexOf(v.toLowerCase()) : -1, b = a + v.length;
      if (a < 0) {
        a = s.q_start | 0; b = s.q_end | 0;
        if (!(b > a && b <= q.length)) return [q];
      }
      return [q.slice(0, a), h("mark", null, q.slice(a, b)), q.slice(b)];
    },

    columnMenu(c, anchor) {
      this.openPop(anchor, c.label, [h("div", { class: "ask-menu" },
        this.menuBtn("Sort A to Z, oldest first", () => this.ops([{ op: "sort", column: c.key, order: "asc" }])),
        this.menuBtn("Sort Z to A, newest first", () => this.ops([{ op: "sort", column: c.key, order: "desc" }])),
        this.menuBtn("Hide this column", () => this.ops([{ op: "hide_column", column: c.key }])),
        this.menuBtn("Rename…", () => this.renameForm(c)),
        this.menuBtn("Filter…", () => this.filterForm(c)))]);
    },

    form(onsubmit, fields, okLabel) {
      return h("form", { class: "ask-mini-form", onsubmit: (e) => { e.preventDefault(); onsubmit(); } }, fields,
        h("div", { class: "ask-row" },
          h("button", { class: "btn small primary", type: "submit" }, okLabel),
          h("button", { class: "btn small", type: "button", onclick: () => this.closePop(true) }, "Cancel")));
    },

    renameForm(c) {
      const input = h("input", { type: "text", value: c.label, maxlength: "60", "aria-label": "New name of the column" });
      this.setPop([this.form(() => {
        const label = input.value.trim();
        if (label && label !== c.label) this.ops([{ op: "rename_column", column: c.key, label }]); else this.closePop(true);
      }, h("label", { class: "ask-field" }, h("span", null, "New name"), input), "Rename")]);
    },

    filterForm(c) {
      const match = h("select", { "aria-label": "Keep rows where the value" }, ASK_MATCHES.map(([v, t]) => h("option", { value: v }, t)));
      const value = h("input", { type: "text", maxlength: "200", "aria-label": "Value" });
      match.addEventListener("change", () => { value.hidden = match.value === "empty" || match.value === "not_empty"; });
      this.setPop([this.form(() => {
        const m = match.value, needs = m !== "empty" && m !== "not_empty";
        if (needs && !value.value.trim()) { value.focus(); return; }
        this.ops([{ op: "filter_rows", column: c.key, match: m, value: needs ? value.value.trim() : "" }]);
      }, h("div", { class: "ask-field" }, h("span", null, `Keep rows where ${c.label}`), match, value), "Filter")]);
    },

    rowName(r, cols) {
      for (const c of cols) {
        const cell = (r.cells || {})[c.key];
        if (cell && cell.v && cell.flag !== "missing" && cell.flag !== "pending") return String(cell.v);
      }
      return `Row ${r.id}`;
    },

    rowMenu(r, cols, anchor) {
      const items = this.tab === "outside"
        ? [this.menuBtn("Move to the answer", () => this.ops([{ op: "include_rows", rows: [r.id] }]))]
        : [this.menuBtn("Not a match", () => this.ops([{ op: "exclude_rows", rows: [r.id] }]))];
      items.push(
        this.menuBtn("Edit value…", () => this.editForm(r, cols)),
        this.menuBtn("Delete row", () => this.ops([{ op: "delete_rows", rows: [r.id] }])),
        this.menuBtn("Merge with…", () => this.mergeForm(r, cols)));
      this.openPop(anchor, this.rowName(r, cols), [h("div", { class: "ask-menu" }, items)]);
    },

    editForm(r, cols) {
      const current = (key) => { const c = (r.cells || {})[key]; return c && c.flag !== "missing" && c.flag !== "pending" ? String(c.v || "") : ""; };
      const col = h("select", { "aria-label": "Column" }, cols.map((c) => h("option", { value: c.key }, c.label)));
      const value = h("input", { type: "text", maxlength: "500", "aria-label": "New value", value: cols.length ? current(cols[0].key) : "" });
      col.addEventListener("change", () => { value.value = current(col.value); });
      this.setPop([this.form(() => this.ops([{ op: "edit_cell", row: r.id, column: col.value, value: value.value.trim() }]),
        h("div", { class: "ask-field" }, h("span", null, "Change"), col, h("span", null, "to"), value), "Save")]);
    },

    mergeForm(r, cols) {
      const others = ((this.page && this.page.rows) || []).filter((x) => x.id !== r.id);
      if (!others.length) { this.setPop([h("p", { class: "small muted" }, "There is no other row on this page to merge with.")]); return; }
      const pick = h("select", { "aria-label": "Row to merge with" }, others.map((x) => h("option", { value: String(x.id) }, this.rowName(x, cols))));
      this.setPop([this.form(() => this.ops([{ op: "merge_rows", rows: [r.id, parseInt(pick.value, 10)] }]),
        h("div", { class: "ask-field" }, h("span", null, "Merge with"), pick,
          h("span", { class: "small muted" }, "Both rows' sources are kept. Differing values are marked.")), "Merge")]);
    },

    // ---------------------------------------------------------------- building
    build() {
      const el = this.el = {};
      el.curQ = h("h1", { class: "askpage-q", tabindex: "-1" }, "Loading…");
      el.file = h("span", { class: "askpage-file" });
      el.dlText = h("span", { class: "small ask-dl-text" });
      el.xlsx = h("a", { class: "btn small", download: "" }, icon("download"), "Excel");
      el.csv = h("a", { class: "btn small", download: "" }, icon("download"), "CSV");
      el.pdf = h("a", { class: "btn small", download: "" }, icon("download"), "PDF");
      el.docx = h("a", { class: "btn small", download: "" }, icon("download"), "Word");
      el.files = h("a", { class: "btn small", download: "", hidden: true }, icon("download"), "All files (.zip)");
      el.fmts = ASK_MORE_FILES.map(([fmt, name]) => [h("a", { class: "btn small", download: "" }, icon("download"), name), fmt, name]);
      el.moreBox = h("details", { class: "chat-more-fmt ask-more-fmt" }, h("summary", { class: "btn small" }, "More formats"),
        h("div", { class: "chat-actions" }, el.fmts.map(([a]) => a)));
      el.dl = h("div", { class: "ask-row ask-dl", hidden: true }, el.dlText, el.files, el.xlsx, el.csv, el.pdf, el.docx, el.moreBox);
      const head = h("header", { class: "vbar askpage-head" },
        h("button", { class: "btn small askpage-back", type: "button", onclick: () => this.backToChat(), title: "Back to the chat, as you left it" },
          icon("back"), h("span", null, "Back to chat")),
        croc("croc-head"),
        h("div", { class: "askpage-title" }, el.curQ, el.file), el.dl);

      el.curKind = h("p", { class: "small muted ask-kind", hidden: true });
      el.line = h("p", { class: "ask-line", "aria-live": "polite" });
      el.bar = h("div");
      el.barWrap = h("div", { class: "progress" }, el.bar);
      el.note = h("p", { class: "small muted ask-note", hidden: true });
      el.ahead = h("p", { class: "small ask-ahead", hidden: true });
      el.freePlan = h("p", { class: "notice warn", hidden: true }, icon("info"), h("span", null, ASK_FREE_PLAN));
      el.stop = h("button", { class: "btn small", type: "button", hidden: true, onclick: () => this.stop() }, "Stop");
      el.cont = h("button", { class: "btn small primary", type: "button", hidden: true, onclick: () => this.resume() }, "Continue");
      el.progress = h("div", { class: "ask-progress" }, el.line, el.barWrap, el.note, el.ahead, el.freePlan,
        h("div", { class: "ask-row ask-actions" }, el.stop, el.cont));

      el.facts = h("ul", { class: "ask-facts" });
      el.searchedList = h("ul", { class: "ask-plain-list small" });
      el.searched = h("div", { class: "ask-searched" }, h("h4", { class: "ask-sub" }, "Searched"), el.searchedList);
      el.assume = h("ul", { class: "ask-plain-list small" });
      el.understood = h("details", { class: "ask-details askpage-how", hidden: true },
        h("summary", null, "How I understood and searched"), el.facts, el.assume, el.searched);

      el.summary = h("ul", { class: "ask-summary" });
      el.timeline = h("ol", { class: "ask-timeline" });
      el.tlMore = h("button", { class: "linkish small", type: "button", hidden: true });
      el.tlBox = h("details", { class: "ask-details" }, h("summary", null, "Every email with this person"), el.timeline, el.tlMore);
      el.person = h("section", { class: "ask-section", hidden: true, "aria-label": "About this person" }, el.summary, el.tlBox);
      el.answer = h("section", { class: "ask-section askpage-answer", hidden: true, "aria-label": "The answer" });

      el.tabs = h("div", { class: "ask-tabs", role: "tablist", "aria-label": "Parts of the answer" });
      el.empty = h("p", { class: "small muted ask-empty", hidden: true });
      el.tableNote = h("p", { class: "small muted", hidden: true });
      el.fresh = h("button", { class: "btn small ask-fresh", type: "button", hidden: true, onclick: () => { this.shown = 0; this.guard(this.loadTable(true)); } }, "New rows: refresh");
      el.readNext = h("button", { class: "btn small", type: "button", hidden: true, onclick: () => this.ops([{ op: "read_more", n: 50 }]) }, "Read these next (50)");
      el.tableWrap = h("div", { class: "ask-table-wrap", hidden: true });
      el.more = h("button", { class: "btn small", type: "button", hidden: true, dataset: { key: "more" }, onclick: () => this.guard(this.loadTable(false)) }, "Show more");
      el.hiddenCols = h("div", { class: "ask-hidden-cols small", hidden: true });
      // "The 17 emails": the table under it is exactly what the answer counted, so the number can be checked.
      el.countHead = h("h2", { class: "ask-count-head", id: "ask-count-head" });
      el.chartBtn = h("button", { class: "btn small", type: "button", hidden: true, "aria-pressed": "false", onclick: () => this.toggleChart() });
      el.countRow = h("div", { class: "ask-count-row", hidden: true }, el.countHead, el.chartBtn);
      el.srcHint = h("p", { class: "small muted ask-src-hint", hidden: true }, "Click or tap a value to see the email it comes from.");
      el.chart = h("div", { class: "ask-chart", hidden: true });
      el.tabPanel = h("div", { class: "ask-tabpanel", role: "tabpanel", id: "ask-tabpanel" },
        el.countRow, el.fresh, el.readNext, el.empty, el.tableNote, el.srcHint, el.chart, el.tableWrap, el.more, el.hiddenCols);

      el.refineIn = h("input", { type: "text", maxlength: "500", "aria-label": "Change the table",
        placeholder: "Type a change to this table" });
      el.refineBtn = h("button", { class: "btn", type: "submit" }, "Change");
      el.refineMsg = h("p", { class: "small ask-msg", role: "status" });
      el.undo = h("button", { class: "btn", type: "button", disabled: true, onclick: () => this.undo() }, "Undo");
      el.results = h("section", { class: "ask-section", "aria-label": "The answer", hidden: true },
        el.tabs, el.tabPanel,
        el.refineForm = h("form", { class: "ask-refine", onsubmit: (e) => { e.preventDefault(); this.refine(); } },
          h("div", { class: "ask-row" }, el.refineIn, el.refineBtn, el.undo), el.refineMsg));

      el.body = h("div", { class: "askpage-body" },
        h("div", { class: "askpage-in" }, el.curKind, el.progress, el.answer, el.person, el.results, el.understood));
      el.root = h("div", { class: "viewer askpage",
        onkeydown: (e) => { if (e.key === "Escape" && this.pop) { e.preventDefault(); this.closePop(true); } } }, head, el.body);
    },

    // ---------------------------------------------------------------- rendering
    renderProgress() {
      const el = this.el, st = this.st || {}, d = this.d || {};
      if (!el || !this.aid) return;
      const starting = this.pending > 0 && ASK_FINAL.has(st.state);
      const state = starting ? "queued" : (st.state || "queued");
      const final = ASK_FINAL.has(state);
      const text = starting ? "Starting…" : askFillTime(askSaid(st, d) || ASK_STATE_WORDS[state] || "", st);
      setText(el.line, plainDates(text));
      // finished with an answer in words ("17 emails we sent to…"): the status line would only say it again
      el.line.hidden = state === "done" && !!(d.answer && d.answer.text);
      // A question Ask does not answer is not an error: the state says so before the details have loaded.
      const unsupported = d.route === "unsupported" || st.error === "unsupported";
      el.line.classList.toggle("ask-error", state === "failed" && !unsupported);
      el.note.textContent = st.note || "";
      el.note.hidden = final || !st.note;
      const known = state === "reading" && st.total > 0;
      el.barWrap.hidden = final || state === "paused";
      el.barWrap.classList.toggle("indeterminate", !known);
      el.bar.style.width = known ? `${Math.min(100, (st.done / st.total) * 100).toFixed(1)}%` : "";
      const ahead = state === "queued" ? (st.ahead || 0) : 0;
      el.ahead.textContent = ahead ? `Waiting: ${plural(ahead, "question")} ahead of yours.` : "";
      el.ahead.hidden = !ahead || /ahead of yours/.test(text);
      el.freePlan.hidden = final || askPlan(st, null).paid || !((st.convs || 0) > ASK_FREE_PLAN_CONVS);
      const hadFocus = document.activeElement === el.stop || document.activeElement === el.cont;
      // a list of people or emails is never stopped as a whole (as in the chat): its narrowing is one AI request
      el.stop.hidden = final || ASK_STATIC.has(d.kind) || ASK_STATIC.has(d.route);
      el.stop.disabled = this.stopping;
      el.stop.textContent = this.stopping ? "Stopping…" : "Stop";
      el.cont.hidden = !(state === "partial" && d.stopped);
      // The button that had the keyboard was hidden (the question stopped or finished): keep focus on the page
      if (hadFocus && (document.activeElement === document.body || document.activeElement.hidden)) {
        ([el.cont, el.stop].find((b) => !b.hidden) || el.curQ).focus({ preventScroll: true });
      }
      this.renderDownloads();
    },

    renderDetail() {
      const d = this.d, el = this.el;
      setText(el.curQ, d.shown || d.request || "");
      document.title = `${d.shown || d.request || "Answer"} · Answer table`;
      el.curKind.hidden = d.kind !== "directory";
      el.curKind.textContent = "A list of everyone in this mailbox. It needs no AI.";
      const pr = d.progress || {};
      const nothing = d.state === "failed" && !(pr.rows || pr.review || pr.outside || pr.unread);
      el.results.hidden = !d.route || d.route === "unsupported" || nothing;
      el.refineIn.placeholder = "Type a change to this table";
      const sig = JSON.stringify([d.understood, d.stages, d.piles, d.assumptions, d.summary, d.answer, d.timeline, d.undo_label, d.current_v]);
      if (sig === this.detailSig) return;
      this.detailSig = sig;
      keepFocus(el.body, () => {
        this.renderUnderstood(d);
        this.renderPerson(d);
        el.undo.disabled = !d.undo_label;
        el.undo.textContent = d.undo_label ? `Undo: ${plainDates(d.undo_label)}` : "Undo";
      }, () => el.refineIn);
    },

    renderUnderstood(d) {
      const el = this.el;
      const chips = d.understood || [], stages = d.stages || [], piles = d.piles || [], assume = d.assumptions || [];
      el.understood.hidden = !chips.length && !stages.length && !assume.length;
      el.facts.replaceChildren(...chips.map((c, i) => h("li", { class: "ask-fact" },
        h("span", null, h("b", null, `${c.k}: `), c.v),
        c.say ? h("button", { class: "linkish small ask-say", type: "button", dataset: { key: `say-${i}` }, title: "Put this in the box above, to change the table",
          onclick: () => this.fill(el.refineIn, c.say) }, `Say: “${c.say}”`) : null)));
      el.assume.hidden = !assume.length;
      el.assume.replaceChildren(...assume.map((a) => h("li", null, a)));
      el.searched.hidden = !stages.length && !piles.length;
      el.searchedList.replaceChildren(
        ...stages.map((s) => h("li", null, `${num(s.count)} ${s.label}`)),
        ...piles.map((p) => h("li", null, `Set aside: ${num(p.count)} ${p.label}`)));
    },

    renderPerson(d) {
      const el = this.el;
      const ans = d.answer && d.answer.text ? d.answer : null;
      el.answer.hidden = !ans;
      el.answer.replaceChildren(...(ans ? askAnswerNodes(ans, this.base()) : []));
      const sum = d.summary || [], tl = d.timeline || [];
      el.person.hidden = !sum.length && !tl.length;
      el.summary.hidden = !sum.length;
      el.summary.replaceChildren(...sum.map((line, i) => h("li", null, plainDates(line.text),
        (line.src || []).map((s, j) => h("sup", null, h("button", { class: "linkish ask-ref", type: "button", dataset: { key: `ref-${i}-${j}` },
          "aria-label": `Source ${j + 1} of this sentence`, onclick: (e) => this.openPop(e.currentTarget, `Source ${j + 1}`, [this.sourceNode(s, "")]) }, String(j + 1)))))));
      el.tlBox.hidden = !tl.length;
      el.tlBox.firstChild.textContent = `Every email with this person (${num(tl.length)})`;
      const draw = (n) => {
        el.timeline.replaceChildren(...tl.slice(0, n).map((t, i) => h("li", null,
          h("button", { class: "ask-tl", type: "button", disabled: !t.item_id, dataset: { key: `tl-${i}` }, onclick: () => this.openEmail(t.item_id) },
            h("span", { class: "ask-tl-date" }, fmtDate(t.date) || t.date || ""),
            h("span", { class: "ask-tl-dir" }, ASK_DIRECTIONS[t.direction] || t.direction || ""),
            h("span", { class: "ask-tl-subj" }, t.subject || "(no subject)"),
            ASK_DOC_TYPES[t.doc_type] ? h("span", { class: "pill" }, ASK_DOC_TYPES[t.doc_type]) : null))));
        el.tlMore.hidden = tl.length <= n;
        el.tlMore.textContent = `Show all ${num(tl.length)}`;
        el.tlMore.onclick = () => { draw(tl.length); const b = el.timeline.querySelector(`[data-key="tl-${n}"]`); if (b) b.focus(); };
      };
      draw(50);
    },

    renderTabs() {
      const el = this.el;
      const counts = (this.page && this.page.counts) || {};
      const st = this.st || {};
      const fallback = { answer: st.rows, review: st.review, outside: st.outside, unread: st.unread };
      const count = (id) => (counts[id] !== undefined ? counts[id] : fallback[id]) || 0;
      // a tab with nothing in it is left out; the answer is always there
      const shown = ASK_TABS.filter(([id]) => id === "answer" || id === this.tab || count(id) > 0);
      const ids = shown.map(([id]) => id);
      el.tabs.hidden = shown.length < 2;
      keepFocus(el.tabs, () => el.tabs.replaceChildren(...shown.map(([id, label]) => {
        const on = id === this.tab;
        const n = count(id);
        return h("button", { class: "ask-tab", type: "button", role: "tab", id: `ask-tab-${id}`, "aria-selected": on ? "true" : "false",
          "aria-controls": "ask-tabpanel", tabindex: on ? "0" : "-1", dataset: { key: `tab-${id}` },
          onclick: () => this.pickTab(id),
          onkeydown: (e) => {
            if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
            e.preventDefault();
            const i = ids.indexOf(id);
            const next = e.key === "Home" ? 0 : e.key === "End" ? ids.length - 1 : (i + (e.key === "ArrowRight" ? 1 : -1) + ids.length) % ids.length;
            this.pickTab(ids[next]);
            const b = el.tabs.querySelector(`#ask-tab-${ids[next]}`);
            if (b) b.focus();
          } },
          label, h("span", { class: "ask-count" }, `(${num(n || 0)})`));
      })));
      el.tabPanel.setAttribute("aria-labelledby", el.tabs.hidden ? "ask-count-head" : `ask-tab-${this.tab}`);
    },

    emptyText() {
      const st = this.st || {};
      const running = !ASK_FINAL.has(st.state);
      switch (this.tab) {
        case "review": return "Nothing needs review.";
        case "outside": return "No rows were set aside by your filter.";
        case "unread": return running ? "Conversations waiting to be read appear here."
          : ["Every matching conversation has been read.", this.d && this.d.left_out].filter(Boolean).join(" ");
        default:
          if (running) return "Nothing yet. Rows appear here as emails are read.";
          if (this.d && this.d.empty_label) return this.d.empty_label;
          return `No rows in the answer.${(this.page && this.page.counts && this.page.counts.outside) ? " Some rows are under “Outside your filter”." : ""}`;
      }
    },

    renderTable() {
      const el = this.el, p = this.page;
      if (!p) return;
      const rows = p.rows || [];
      const cols = p.columns || [];
      let table = null;
      if (rows.length) {
        if (this.tab === "review") table = this.reviewTable(rows, cols);
        else if (this.tab === "unread") table = this.unreadTable(rows);
        else table = this.rowTable(rows, cols.filter((c) => !c.hidden));
      }
      keepFocus(el.tabPanel, () => {
        el.empty.hidden = rows.length > 0;
        el.empty.textContent = this.emptyText();
        // the Not read tab also says what the conversations read left out ("12 emails in long conversations…")
        const leftOut = this.tab === "unread" && rows.length && this.d && this.d.left_out ? this.d.left_out : "";
        const note = [p.note, leftOut].filter(Boolean).join(" ");
        el.tableNote.hidden = !note;
        el.tableNote.textContent = note;
        el.tableWrap.replaceChildren(...(table ? [table] : []));
        // the answer's count, over the rows it counted
        const answerTab = this.tab === "answer";
        const final = ASK_FINAL.has((this.st && this.st.state) || (this.d && this.d.state));
        const noun = this.rowNoun();
        el.countRow.hidden = !answerTab || !rows.length;
        el.countHead.textContent = `The ${plural(p.total || 0, noun[0], noun[1])}${final ? "" : " found so far"}`;
        const col = answerTab && rows.length ? this.chartColumn() : null;
        if (!col && this.view === "chart") this.view = "table";
        const charting = this.view === "chart";
        el.chartBtn.hidden = !col;
        el.chartBtn.setAttribute("aria-pressed", charting ? "true" : "false");
        el.chartBtn.replaceChildren(icon(charting ? "table" : "chart"), charting ? "View as table" : "Chart");
        el.chartBtn.title = charting ? "Show the rows again" : `${capitalise(noun[1])} per month, as a bar chart`;
        el.chart.hidden = !charting;
        el.srcHint.hidden = charting || !table || !table.querySelector(".ask-cell[aria-haspopup]");
        el.tableWrap.hidden = !table || charting;
        if (charting) this.guard(this.showChart());
        const left = (p.total || 0) - rows.length;
        el.more.hidden = left <= 0 || charting;
        el.more.textContent = `Show more (${num(left)} more)`;
        // "read more" reads conversations past the limit, or what a Stop left; not those that failed
        const readable = !!(this.d && ((this.d.progress && this.d.progress.cap_hit) || this.d.stopped));
        el.readNext.hidden = this.tab !== "unread" || !rows.length || !readable;
        const hidden = this.tab === "answer" || this.tab === "outside" ? cols.filter((c) => c.hidden) : [];
        el.hiddenCols.hidden = !hidden.length || !rows.length || this.view === "chart";
        // a finished answer with no rows at all has nothing to change (Undo stays while a change can be undone)
        const c = p.counts || {};
        el.refineForm.hidden = final && !rows.length && !((c.answer || 0) + (c.review || 0) + (c.outside || 0)) && !(this.d && this.d.undo_label);
        el.hiddenCols.replaceChildren(h("span", { class: "muted" }, "Hidden columns:"),
          ...hidden.map((c) => h("button", { class: "ask-chip", type: "button", dataset: { key: `show-${c.key}` }, "aria-label": `Show the ${c.label} column`,
            onclick: () => this.ops([{ op: "show_column", column: c.key }]) }, `+ ${c.label}`)));
      }, () => (el.more.hidden ? null : el.more) || el.tabs.querySelector('[aria-selected="true"]'));
    },

    /** What one row of the answer is: [one, many]. */
    rowNoun() {
      const d = this.d || {};
      if (d.route === "mails") return ["email", "emails"];
      if (d.kind === "directory" || d.route === "directory") return ["person", "people"];
      return ["row", "rows"];
    },

    // ---------------------------------------------------------------- the chart (rows per month)
    /** The date column the chart counts by: the email's date first, else the first date column shown. */
    chartColumn() {
      const cols = (this.page && this.page.columns) || [];
      const dated = cols.filter((c) => ASK_DATE_FIELDS.has(c.field));
      return dated.find((c) => c.field === "email_date") || dated.find((c) => !c.hidden) || null;
    },

    toggleChart() {
      this.view = this.view === "chart" ? "table" : "chart";
      this.renderTable();
      this.el.chartBtn.focus({ preventScroll: true });
    },

    /** Every row of the answer (pages of 200, at most ASK_CHART_MAX), counted from the table the server sends. */
    async chartRows() {
      const p = this.page;
      const key = `${p.v}:${p.rows_rev}:${p.total}`;
      if (this.chartData && this.chartKey === key) return this.chartData;
      let rows = p.rows.slice();
      const want = Math.min(p.total || 0, ASK_CHART_MAX);
      const gen = this.gen;
      while (rows.length < want) {
        const r = await api(`${this.askUrl()}/table?tab=answer&v=${p.v}&offset=${rows.length}&limit=200`);
        if (gen !== this.gen) return null;
        if (!(r.rows || []).length) break;
        rows = rows.concat(r.rows);
      }
      this.chartKey = key;
      this.chartData = { rows: rows.slice(0, want), total: p.total || 0 };
      return this.chartData;
    },

    async showChart() {
      const el = this.el;
      const col = this.chartColumn();
      if (!col) return;
      if (!el.chart.firstChild) el.chart.replaceChildren(h("p", { class: "small muted" }, "Drawing the chart…"));
      const data = await this.chartRows();
      if (!data || !this.el || this.view !== "chart") return;
      const byMonth = new Map();
      let undated = 0;
      for (const r of data.rows) {
        const cell = (r.cells || {})[col.key] || {};
        const m = /^(\d{4})-(\d{2})/.exec(String(cell.norm || cell.v || ""));
        if (!m || cell.flag === "missing" || cell.flag === "pending") { undated++; continue; }
        const k = `${m[1]}-${m[2]}`;
        byMonth.set(k, (byMonth.get(k) || 0) + 1);
      }
      const noun = this.rowNoun();
      const notes = [];
      if (data.rows.length < data.total) notes.push(`Chart of the first ${num(data.rows.length)} of ${plural(data.total, noun[0], noun[1])}.`);
      if (undated) notes.push(`${plural(undated, noun[0], noun[1])} with no ${col.label.toLowerCase()} ${undated === 1 ? "is" : "are"} not in the chart.`);
      const months = [...byMonth.entries()].sort((a, b) => (a[0] < b[0] ? -1 : 1));
      const title = col.field === "email_date" ? `${capitalise(noun[1])} per month` : `${capitalise(noun[1])} per month, by ${col.label.toLowerCase()}`;
      keepFocus(el.chart, () => el.chart.replaceChildren(...(months.length
        ? [askBarChart(months, title, noun), ...notes.map((t) => h("p", { class: "small muted" }, t))]
        : [h("p", { class: "small muted" }, `No ${noun[1]} with a ${col.label.toLowerCase()} to chart.`)])));
    },

    caption(rows) {
      const label = (ASK_TABS.find(([id]) => id === this.tab) || [, ""])[1];
      return h("caption", { class: "sr-only" }, `${label}: ${plural(rows.length, "row")} shown of ${num(this.page.total || 0)}`);
    },

    rowTable(rows, cols) {
      const outside = this.tab === "outside";
      const head = h("tr", null,
        cols.map((c) => h("th", { scope: "col", class: "sortable" },
          h("button", { class: "th-btn", type: "button", "aria-haspopup": "dialog", dataset: { key: `col-${c.key}` },
            title: `${c.label}: sort, hide, rename or filter`, onclick: (e) => this.columnMenu(c, e.currentTarget) }, c.label))),
        outside ? h("th", { scope: "col" }, "Why it is outside") : null,
        h("th", { scope: "col", class: "ask-act" }, askSr("Actions")));
      const body = rows.map((r) => h("tr", null,
        cols.map((c) => h("td", null, this.cellNode(r, c))),
        outside ? h("td", { class: "ask-why" }, h("span", { class: "ask-plain" }, r.reason || "")) : null,
        h("td", { class: "ask-act" }, h("button", { class: "btn ghost small icon-only", type: "button", "aria-haspopup": "dialog",
          dataset: { key: `row-${r.id}` }, title: "Not a match, edit, delete or merge", "aria-label": `Actions for ${this.rowName(r, cols)}`,
          onclick: (e) => this.rowMenu(r, cols, e.currentTarget) }, "⋯"))));
      return h("table", { class: "grid ask-grid" }, this.caption(rows), h("thead", null, head), h("tbody", null, body));
    },

    cellNode(r, c) {
      const cell = (r.cells || {})[c.key] || { v: "", flag: "missing", src: [] };
      const flag = cell.flag || "ok";
      const v = cell.v === null || cell.v === undefined ? "" : String(cell.v);
      const kids = [h("span", { class: "ask-v" }, askCellText(cell, c))];
      if (flag === "changed") kids.push(h("span", { class: "ask-dot", title: "Changed between emails", "aria-hidden": "true" }), askSr(", changed between emails"));
      else if (flag === "from_other") kids.push(h("span", { class: "ask-other", title: "From another email about this candidate", "aria-hidden": "true" }), askSr(", from another email about this candidate"));
      else if (flag === "from_email") kids.push(h("span", { class: "ask-other", title: "The date the email was sent (the email states no date)", "aria-hidden": "true" }), askSr(", the date the email was sent"));
      else if (flag === "start_date") kids.push(h("span", { class: "ask-other", title: "The start date (the email states no date for this event)", "aria-hidden": "true" }), askSr(", the start date"));
      else if (flag === "edited") kids.push(h("span", { class: "ask-tag" }, "edited"));
      else if (flag === "included") kids.push(h("span", { class: "ask-tag" }, "included by you"));
      const dim = flag === "missing" || flag === "pending";
      const has = (cell.src && cell.src.length) || (cell.also && cell.also.length) || flag === "edited";
      const node = !has ? h("span", { class: "ask-plain" + (dim ? " ask-dim" : ""), title: v.length > 24 ? v : null }, kids)
        : h("button", { class: "cell ask-cell" + (dim ? " ask-dim" : ""), type: "button", "aria-haspopup": "dialog",
          dataset: { key: `c-${r.id}-${c.key}` }, title: v.length > 24 ? v : "Where this comes from",
          onclick: (e) => this.sourcesPop(`${c.label}: where it comes from`, cell, e.currentTarget) }, kids);
      if (!Number.isInteger(cell.att)) return node;
      // a file of a list of attachments: downloaded from the mailbox as it is
      return h("span", { class: "ask-file" }, h("a", { class: "btn ghost small icon-only", href: askAttHref(this.sid, cell.att), download: "",
        title: `Download ${v}`, "aria-label": `Download ${v}`, dataset: { key: `dl-${r.id}` } }, icon("download")), node);
    },

    reviewTable(rows, cols) {
      const label = (f) => { const c = cols.find((x) => x.field === f || x.key === f); return c ? c.label : String(f || "").replace(/_/g, " "); };
      const head = h("tr", null, ["About", "Field", "Value", "Why"].map((t) => h("th", { scope: "col" }, t)));
      const body = rows.map((r) => h("tr", null,
        h("td", null, h("span", { class: "ask-plain", title: r.about || null }, r.about || "")),
        h("td", null, h("span", { class: "ask-plain" }, label(r.field))),
        h("td", null, (r.src && r.src.length)
          ? h("button", { class: "cell ask-cell", type: "button", "aria-haspopup": "dialog", dataset: { key: `rv-${r.id}` }, title: "Where this comes from",
            onclick: (e) => this.sourcesPop(`${label(r.field)}: where it comes from`, { v: r.value, src: r.src, src_total: r.src_total }, e.currentTarget) },
          h("span", { class: "ask-v" }, r.value || ""))
          : h("span", { class: "ask-plain" }, r.value || "")),
        h("td", { class: "ask-why" }, h("span", { class: "ask-plain" }, r.why || ""))));
      return h("table", { class: "grid ask-grid" }, this.caption(rows), h("thead", null, head), h("tbody", null, body));
    },

    unreadTable(rows) {
      const head = h("tr", null, ["Conversation", "Dates", "Why"].map((t) => h("th", { scope: "col" }, t)));
      const body = rows.map((r) => h("tr", null,
        h("td", null, r.item_id
          ? h("button", { class: "cell ask-cell", type: "button", dataset: { key: `u-${r.id}` }, title: "Open the first email", onclick: () => this.openEmail(r.item_id) },
            h("span", { class: "ask-v" }, r.title || "(no subject)"))
          : h("span", { class: "ask-plain" }, r.title || "(no subject)")),
        h("td", null, h("span", { class: "ask-plain" }, [fmtDate(r.first_date), fmtDate(r.last_date)].filter(Boolean).filter((x, i, a) => a.indexOf(x) === i).join(" – "))),
        h("td", { class: "ask-why" }, h("span", { class: "ask-plain" }, r.reason || ""))));
      return h("table", { class: "grid ask-grid" }, this.caption(rows), h("thead", null, head), h("tbody", null, body));
    },

    renderDownloads() {
      const el = this.el, d = this.d, p = this.page;
      if (!el) return;
      const state = (this.st && this.st.state) || (d && d.state);
      const c = (p && p.counts) || {};
      // finished with no rows, and words that only say nothing was found: no file of it (as in the chat)
      const ans = d && d.answer;
      const empty = ASK_FINAL.has(state) && !((c.answer || 0) + (c.review || 0) + (c.outside || 0)) &&
        !(ans && ans.text && ans.count !== 0 && ans.text !== d.empty_label);
      const ok = !!(d && d.route && p && p.columns && p.columns.length) && !el.results.hidden && !empty;
      el.dl.hidden = !ok;
      if (!ok) return;
      const partial = state !== "done";
      const tooMany = (c.answer || 0) + (c.review || 0) + (c.outside || 0) > ASK_MAX_ROWS;
      el.dlText.textContent = tooMany ? `More than ${num(ASK_MAX_ROWS)} rows: too many for one file. Narrow the answer first.`
        : partial ? "Found so far:" : "";
      const isFiles = (this.d || {}).route === "files" || (this.d || {}).kind === "files";
      const all = [[el.xlsx, "xlsx", "Excel"], [el.csv, "csv", "CSV"], [el.pdf, "pdf", "PDF"], [el.docx, "docx", "Word"],
        ...el.fmts, [el.files, "attachments", "All files (.zip)"]];
      for (const [a, fmt, name] of all) {
        // a zip that would hold nothing is not offered
        a.hidden = tooMany || (a === el.files && !isFiles) || !askZipHolds(this.d, fmt);
        a.href = askDownloadHref(this.sid, this.aid, fmt, p.v);
        a.setAttribute("aria-label", partial ? `Download what was found so far as ${name} (partial)` : `Download as ${name}`);
      }
      el.moreBox.hidden = tooMany;
      // a list of attachments has its zip as the first button: the same file is not offered twice
      for (const [a, fmt] of el.fmts) if (fmt === "attachments") a.hidden = a.hidden || isFiles;
    },
  };

  // ================================================================ help
  const Help = {
    open() {
      const tips = [
        ["invoice march", "Items with both words (word beginnings also match: invoic finds invoices)"],
        ["\"annual report\"", "These exact words together"],
        ["invoice OR receipt", "Either word"],
        ["-newsletter", "Leave out items with this word"],
        ["from:anna", "Sent by someone called Anna (name or address)"],
        ["to:smith", "Sent to someone called Smith"],
        ["subject:budget", "Word in the subject line only"],
        ["file:contract", "Attachment name contains the word"],
        ["has:attachment", "Only items with attachments"],
        ["after:2009-01-01 before:2010-01-01", "Between two dates"],
        ["year:2008", "Only one year"],
        ["is:unread   is:flagged   is:important", "Unread, flagged or important items"],
        ["type:calendar", "Only calendar items (also: email, contacts, tasks, notes)"],
        ["folder:inbox", "Only folders whose name contains this word"],
      ];
      if (App.cfg.ask && App.cfg.ask.enabled) {
        tips.push(
          ["skill:java", "Emails about a skill (Java never matches JavaScript). Works once Ask has prepared this file"],
          ["in:attachments resume", "Words inside attachments (PDF, Word, Excel). Works once Ask has prepared this file. "
            + "For a folder called “attachments”, use folder:attachments"]);
      }
      const table = h("table", null, tips.map(([c, d]) => h("tr", null, h("td", null, h("code", null, c)), h("td", null, d))));
      openDialog({
        title: "Help", wide: false,
        body: h("div", { class: "help" },
          h("h3", null, "Searching"),
          h("p", { class: "muted" }, "Type in the search box at the top. It looks through subjects, names, addresses, the text of every email and attachment names. You can combine these:"),
          table,
          h("h3", null, "Filters and sorting"),
          h("ul", null,
            h("li", null, "Pick a folder on the left (on a phone, tap “Folders & filters” above the list). Below the folders you can show only email, calendar, contacts or tasks."),
            h("li", null, "Open the “Filters” tab to narrow the list by year, sender, attachment type or topic. Click a filter again to remove it."),
            h("li", null, "Click a column heading to sort by it, or use “Sort” above the list."),
            h("li", null, "With the keyboard: ↑ and ↓ move through the list, Home and End jump to the first and last, and / goes to the search box.")),
          h("h3", null, "Keeping a copy"),
          h("ul", null,
            h("li", null, "“Save a copy” at the top saves everything, or only what the list shows after a search or filter, to your computer: as web pages that open in any browser, as email files for Outlook, or as a list for Excel."),
            h("li", null, "To keep one email, open it and choose “Save email” or “Print / PDF”. Each attachment has its own download button, and “Download all” saves them together in one .zip file.")),
          h("h3", null, "What happens to my file?"),
          h("ul", null,
            h("li", null, `It is kept only while you use it, and deleted automatically ${keepMinutes()} minutes after you close the page${App.cfg.max_hours ? ` (always within ${App.cfg.max_hours} hours)` : ""}.`),
            h("li", null, Removal.local()
              ? "“Close file” clears what the viewer read at once. Your file itself is never changed."
              : "“Remove file” erases your uploaded copy from the server at once. Nothing is ever deleted from your own file."),
            h("li", null, "Only this browser can open it. Password-protected Outlook files open without the password."),
            h("li", null, "Pictures from the internet inside emails are never loaded, so senders cannot tell you opened them.")),
          h("h3", null, "Some items look strange"),
          h("ul", null,
            h("li", null, "Encrypted emails (marked with a lock) cannot be read without the original certificate. The subject and sender are still shown."),
            h("li", null, "“Recovered” items were deleted in Outlook but still found inside the file."),
            h("li", null, "“Duplicate” means the same email is stored more than once in this file."),
            h("li", null, "A yellow “!” next to a folder means some items in it are damaged inside the file and could not be read. Everything else is still shown."))),
        foot: [h("button", { class: "btn primary", type: "button", onclick: () => dlg.close() }, "Close")],
      });
    },
  };

  // ================================================================ start
  // Desktop app: a tab the browser has put to sleep says nothing for hours and is still open, so the app only takes a page as
  // closed when the page says so itself. The name stays with the tab, also when the browser reloads it on waking it up.
  function sayGoodbye() {
    let id = "";
    try { id = sessionStorage.getItem("pstv-page") || ""; } catch (e) { /* storage blocked */ }
    if (!id) id = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("");
    try { sessionStorage.setItem("pstv-page", id); } catch (e) { /* storage blocked */ }
    App.page = id;
    const hello = () => api("/api/config").catch(() => {});
    window.addEventListener("pagehide", () => {
      fetch("/api/bye", { method: "POST", keepalive: true, headers: { "X-PSTV": "1", "X-PSTV-Page": id } }).catch(() => {});
    });
    window.addEventListener("pageshow", (e) => { if (e.persisted) hello(); });
    hello();
  }

  async function start() {
    $("#help-btn").addEventListener("click", () => Help.open());
    try {
      App.cfg = await api("/api/config");
      Resume.sweep(App.cfg.max_hours);
      if (App.cfg.mode === "local") sayGoodbye();
    } catch (e) {
      if (App.stopped) return;
      setView(h("div", { class: "gate" }, h("h1", null, "The viewer is not reachable"), h("p", { class: "muted" }, e.message)));
      return;
    }
    if (App.cfg.mode === "server") {
      document.head.append(h("link", { rel: "manifest", href: "/manifest.webmanifest" }));
      const getApp = $("#get-app-btn");
      getApp.hidden = false;
      getApp.addEventListener("click", () => {
        const go = () => { const el = document.getElementById("get-app"); if (el) el.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" }); };
        if (location.hash && location.hash !== "#/") { location.hash = "#/"; setTimeout(go, 150); } else go();
      });
    }
    window.addEventListener("hashchange", route);
    route();
  }
  start();
})();
