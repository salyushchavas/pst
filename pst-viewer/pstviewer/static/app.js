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
    phone: "M8 2.5h8a1.5 1.5 0 0 1 1.5 1.5v16a1.5 1.5 0 0 1-1.5 1.5H8A1.5 1.5 0 0 1 6.5 20V4A1.5 1.5 0 0 1 8 2.5zM11 18.5h2",
    check: "M5 12.5l4.5 4.5L19 7.5",
    plus: "M12 5v14M5 12h14",
    download: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3",
    upload: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12",
    print: "M6 9V2h12v7M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2M6 14h12v8H6z",
    chart: "M18 20V10M12 20V4M6 20v-6",
    chev: "M9 18l6-6-6-6",
    file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6",
    image: "M3 3h18v18H3zM8.5 10a1.5 1.5 0 1 0 0-3a1.5 1.5 0 0 0 0 3zM21 15l-5-5L5 21",
    back: "M19 12H5M12 19l-7-7 7-7",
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
  const dLong = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  const dTime = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
  const dTable = new Intl.DateTimeFormat(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  function fmtDateTime(iso) { const d = parseDate(iso); return d ? dTable.format(d) : ""; }
  const dMonth = new Intl.DateTimeFormat(undefined, { month: "short", year: "numeric", timeZone: "UTC" });
  function parseDate(iso) { if (!iso) return null; const d = new Date(iso); return isNaN(d) ? null : d; }
  function fmtDate(iso) { const d = parseDate(iso); return d ? dShort.format(d) : ""; }
  function fmtDateLong(iso) { const d = parseDate(iso); return d ? dLong.format(d) : ""; }
  function fmtMonth(ym) { const d = parseDate(ym + "-01T00:00:00Z"); return d ? dMonth.format(d) : ym; }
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
    constructor(message, status) { super(message); this.status = status; }
  }
  async function api(path, { method = "GET", body } = {}) {
    const opts = { method, headers: {}, credentials: "same-origin", cache: "no-store" };
    if (method !== "GET" && method !== "HEAD") opts.headers["X-PSTV"] = "1";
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
      if (msg === "access_code_required") { App.cfg.access_ok = false; route(); }
      throw new ApiError(msg, r.status);
    }
    return data;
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
    ios: () => /iPhone|iPad|iPod/i.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1),
  };

  // "Add to home screen": browsers that support it hand us a prompt; Safari needs the Share menu instead.
  const Install = {
    prompt: null,
    slots: new Set(),
    installed: () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true,
    mount(slot, mine) {
      slot._mine = mine;
      this.slots.add(slot);
      this.fill(slot);
    },
    fill(slot) {
      if (!slot.isConnected && slot._filled) { this.slots.delete(slot); return; }
      slot._filled = true;
      if (this.installed()) {
        slot.replaceChildren(h("span", { class: "app-done" }, icon("check"), "Installed"));
      } else if (Device.kind() !== "phone") {
        slot.replaceChildren(h("span", { class: "app-missing" }, "On your phone, open ", h("b", { class: "addr" }, location.host)));
      } else if (this.prompt) {
        slot.replaceChildren(h("button", { class: slot._mine ? "btn primary" : "btn", type: "button", onclick: () => this.run() }, icon("plus"), "Add to home screen"));
      } else {
        slot.replaceChildren(h("span", { class: "app-missing" }, Device.ios() ? "In Safari: Share, then “Add to Home Screen”." : "Use your browser menu: “Add to Home screen”."));
      }
    },
    refresh() { for (const s of [...this.slots]) this.fill(s); },
    async run() {
      const p = this.prompt;
      if (!p) return;
      this.prompt = null;
      p.prompt();
      try { await p.userChoice; } catch (e) { /* dismissed */ }
      this.refresh();
    },
  };
  window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); Install.prompt = e; Install.refresh(); });
  window.addEventListener("appinstalled", () => { Install.prompt = null; Install.refresh(); toast("Added. Open it from your home screen or apps list."); });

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
      openDialog({
        title, body: h("p", null, text),
        foot: [h("button", { class: "btn", type: "button", onclick: () => dlg.close() }, "Cancel"), okBtn],
        onClose: () => resolve(ok),
      });
      okBtn.focus();
    });
  }

  // ================================================================ app state & routing
  const App = { cfg: null, cleanup: null };

  function parseHash() {
    const raw = location.hash.slice(1) || "/";
    const i = raw.indexOf("?");
    return { path: i < 0 ? raw : raw.slice(0, i), params: new URLSearchParams(i < 0 ? "" : raw.slice(i + 1)) };
  }

  async function route() {
    if (App.cleanup) { try { App.cleanup(); } catch (e) { /* ignore */ } App.cleanup = null; }
    if (dlg.open) dlg.close();
    if (!App.cfg.access_ok) return renderGate();
    const { path, params } = parseHash();
    const m = path.match(/^\/f\/([A-Za-z0-9_-]{20,64})$/);
    document.body.classList.toggle("in-viewer", !!m);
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
  const Uploads = {
    list: [],          // {key, file, sid, state: waiting|uploading|error|done, sent, error, rate}
    running: false,
    seq: 0,
    add(files) {
      for (const f of files) {
        if (!/\.(pst|ost)$/i.test(f.name)) {
          toast(`"${f.name}" is not an Outlook data file. Please choose a file ending in .pst or .ost.`, "error");
          continue;
        }
        if (f.size === 0) { toast(`"${f.name}" is empty.`, "error"); continue; }
        const max = App.cfg.max_file_bytes;
        if (max && f.size > max) { toast(`"${f.name}" is larger than the ${size(max)} limit for this page.`, "error"); continue; }
        this.list.push({ key: ++this.seq, file: f, sid: null, state: "waiting", sent: 0, error: "", rate: 0 });
      }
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
      localStorage.removeItem(this.fingerprint(u.file));
      if (u.sid) await fetch(`/api/uploads/${u.sid}`, { method: "DELETE", headers: { "X-PSTV": "1", "Tus-Resumable": "1.0.0" } }).catch(() => {});
      Home.refresh();
    },
    fingerprint(f) { return `pstv-upload:${f.name}:${f.size}:${f.lastModified}`; },
    async head(sid) {
      const r = await fetch(`/api/uploads/${sid}`, { method: "HEAD", headers: { "Tus-Resumable": "1.0.0" }, cache: "no-store" }).catch(() => null);
      if (!r) return { status: 0 };
      return { status: r.status, offset: parseInt(r.headers.get("Upload-Offset") || "0", 10) };
    },
    async run(u) {
      const f = u.file;
      const fp = this.fingerprint(f);
      const chunk = App.cfg.chunk_bytes || 16 * 1024 * 1024;
      u.state = "uploading";
      u.ctrl = new AbortController();
      Home.refresh();
      try {
        let sid = localStorage.getItem(fp);
        let offset = 0;
        if (sid) {
          const hd = await this.head(sid);
          if (hd.status === 200) offset = hd.offset;
          else { sid = null; localStorage.removeItem(fp); }
        }
        if (!sid) {
          const r = await fetch("/api/uploads", {
            method: "POST",
            headers: { "X-PSTV": "1", "Tus-Resumable": "1.0.0", "Upload-Length": String(f.size), "Upload-Metadata": "filename " + b64utf8(f.name) },
          });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(d.error || `The upload could not start (error ${r.status}).`);
          sid = d.id;
          localStorage.setItem(fp, sid);
        }
        u.sid = sid;
        u.sent = offset;
        let failures = 0;
        let t0 = performance.now(), b0 = offset;
        while (offset < f.size) {
          if (u.cancelled) return;
          const end = Math.min(offset + chunk, f.size);
          let r = null;
          try {
            r = await fetch(`/api/uploads/${sid}`, {
              method: "PATCH", signal: u.ctrl.signal,
              headers: { "X-PSTV": "1", "Tus-Resumable": "1.0.0", "Upload-Offset": String(offset), "Content-Type": "application/offset+octet-stream" },
              body: f.slice(offset, end),
            });
          } catch (e) { if (u.cancelled) return; }
          if (r && r.status === 204) {
            offset = parseInt(r.headers.get("Upload-Offset") || String(end), 10);
            failures = 0;
            u.sent = offset;
            const dt = (performance.now() - t0) / 1000;
            if (dt > 2) { u.rate = (offset - b0) / dt; }
            Home.updateUpload(u);
            continue;
          }
          if (r && r.status >= 400 && r.status < 500 && r.status !== 409 && r.status !== 408 && r.status !== 429) {
            const d = await r.json().catch(() => ({}));
            localStorage.removeItem(fp);
            throw new Error(d.error || `The upload was refused (error ${r.status}).`);
          }
          failures += 1;
          if (failures > 25) throw new Error("The connection to the server was lost. Choose the same file again to continue where it stopped.");
          u.error = "Connection problem. Retrying…";
          Home.updateUpload(u);
          await sleep(Math.min(30000, 1000 * 2 ** Math.min(failures, 5)));
          const hd = await this.head(sid);
          if (hd.status === 200) { offset = hd.offset; t0 = performance.now(); b0 = offset; u.error = ""; }
          else if (hd.status === 404) { localStorage.removeItem(fp); throw new Error("This upload is no longer on the server. Please start again."); }
        }
        localStorage.removeItem(fp);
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
        ondrop: (e) => { e.preventDefault(); drop.classList.remove("over"); Uploads.add([...e.dataTransfer.files]); },
      },
      icon("inbox", "hero"),
      h("div", { class: "big" }, App.cfg.local_files ? "Open an Outlook file from this computer" : "Drag your Outlook file here"),
      h("div", { class: "muted" }, "Any .pst or .ost file, of any size. Password-protected files open too."),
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
      } else {
        note = h("p", { class: "drop-note" }, cfg.max_now_bytes
          ? `This server can take a file of up to about ${size(cfg.max_now_bytes)} right now.`
          : "The server is low on free space right now. Ask IT if your file does not upload.");
      }
      this.listEl = h("div", { class: "files" });
      this.importEl = h("div");
      this.cards = new Map();
      const keepText = cfg.local_files
        ? (cfg.exit_minutes > 0 && cfg.exit_minutes < cfg.idle_minutes
          ? `What the viewer reads is kept only while you use it. About ${cfg.exit_minutes} minutes after you close this page the viewer stops by itself and deletes it. Your file itself is never changed.`
          : `What the viewer reads is kept only while you use it, and deleted ${cfg.idle_minutes} minutes after you close this page, or when the viewer stops. Your file itself is never changed.`)
        : `Your file is deleted automatically ${cfg.idle_minutes} minutes after you close this page, and always within ${cfg.max_hours} hours. You can remove it yourself at any time.`;
      setView(h("div", { class: "home" },
        h("h1", null, "Open an old Outlook file"),
        h("p", { class: "lead" }, "Read emails, calendar, contacts and attachments from a .pst or .ost file, without Outlook. Search, filter and sort everything, or download a readable copy."),
        drop,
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
        this.desktopSection()));
      if (cfg.import_enabled) this.loadImports();
      document.addEventListener("dragover", this.pageDrag);
      document.addEventListener("drop", this.pageDrop);
      App.cleanup = () => {
        clearTimeout(this.timer);
        this.importEl = null;
        document.removeEventListener("dragover", this.pageDrag);
        document.removeEventListener("drop", this.pageDrop);
        this.listEl = null;
      };
      this.refresh();
    },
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
        { key: "phone", name: "Phone or tablet", note: "iPhone, iPad and Android" },
      ].sort((a, b) => (b.key === device) - (a.key === device));

      const list = h("div", { class: "apps", role: "list" });
      for (const r of rows) {
        const mine = r.key === device;
        let action;
        let detail = r.note;
        if (r.key === "phone") {
          detail = "Phones cannot read Outlook files themselves, so this website reads the file for them. Add it to your home screen to open it like an app.";
          action = h("div", { class: "app-act" });
          Install.mount(action, mine);
        } else if (by[r.key]) {
          const d = by[r.key];
          action = h("a", { class: mine ? "btn primary" : "btn", href: d.url, download: "",
            "aria-label": `Download for ${r.name}, ${size(d.size)}` }, icon("download"), "Download", h("span", { class: "dl-size" }, size(d.size)));
        } else {
          action = h("span", { class: "app-missing" }, "Not on this server yet. Ask IT to add it.");
        }
        list.append(h("div", { class: "app-row" + (mine ? " mine" : ""), role: "listitem" },
          icon(r.key === "phone" ? "phone" : "laptop"),
          h("div", { class: "app-txt" },
            h("div", { class: "app-name" }, r.name, mine ? h("span", { class: "this-device" }, "This device") : null),
            h("div", { class: "app-note" }, detail)),
          action));
      }
      const steps = (title, ...items) => h("div", { class: "how" }, h("h3", null, title), h("ol", null, items.map((t) => h("li", null, t))));
      return h("section", { class: "get-app", id: "get-app", "aria-labelledby": "get-app-title" },
        h("h2", { class: "section-title gap", id: "get-app-title" }, "Get the app"),
        h("p", { class: "muted app-lead" }, "Install the viewer on your computer for the fastest results. It opens the file where it already is, so nothing is uploaded and there is no waiting. It works without the internet, and it looks and works the same as this page."),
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
              "The first time, macOS says it cannot check the app. Open System Settings, choose Privacy & Security, scroll down and click “Open Anyway”."),
            steps("Phone or tablet",
              "iPhone or iPad: in Safari, tap the Share button, then “Add to Home Screen”.",
              "Android: in Chrome, tap the ⋮ menu, then “Add to Home screen” or “Install app”."))),
        h("p", { class: "small muted app-foot" }, "Your browser opens the viewer by itself. It stops a few minutes after you close the browser tab and deletes what it read; the Outlook file itself is never changed."));
    },
    pageDrag(e) { e.preventDefault(); },
    pageDrop(e) { e.preventDefault(); if (e.dataTransfer && e.dataTransfer.files.length) Uploads.add([...e.dataTransfer.files]); },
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
        this.listEl.replaceChildren(...nodes);
        for (const k of [...this.cards.keys()]) if (!keep.has(k)) this.cards.delete(k);
      }
      const busy = Uploads.active() || sessions.some((s) => ["uploading", "queued", "processing"].includes(s.state));
      this.timer = setTimeout(() => this.refresh(), busy ? 1500 : 20000);
    },
    updateUpload(u) {
      const c = this.cards.get("u" + u.key);
      if (c) this.fillUpload(c, u);
    },
    fillUpload(c, u) {
      const f = u.file;
      const pct = f.size ? (u.sent / f.size) * 100 : 0;
      c.bar.style.width = pct.toFixed(1) + "%";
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
      const progress = h("div", { class: "progress" }, bar);
      const actions = h("div", { class: "actions" });
      const card = h("div", { class: "file-card" }, h("span", { class: "fic" }, icon("file")), h("div", { class: "name" }, name), status, progress, actions);
      const c = { status, bar };
      this.cards.set(key, c);
      const del = () => h("button", { class: Removal.local() ? "btn" : "btn danger", type: "button", title: Removal.hint(),
        onclick: () => this.remove(s, u) }, icon(Removal.icon()), Removal.short());

      if (u && u.state === "error") {
        status.textContent = (s && s.state === "failed" && s.message) || u.error;
        status.classList.add("error");
        progress.hidden = true;
        actions.append(h("button", { class: "btn", type: "button", onclick: () => this.remove(s, u) }, "Remove"));
        return card;
      }
      if (u && (u.state === "uploading" || u.state === "waiting")) {
        this.fillUpload(c, u);
        actions.append(h("button", { class: "btn", type: "button", onclick: () => Uploads.cancel(u) }, "Cancel"));
        return card;
      }
      const st = s.state;
      if (st === "uploading") {
        const pct = s.size ? (s.uploaded / s.size) * 100 : 0;
        bar.style.width = pct.toFixed(1) + "%";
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
          bar.style.width = Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%";
          status.textContent = `Reading… ${num(p.done)} of ${num(p.total)} items` + (p.folder ? ` (folder “${p.folder}”)` : "");
        } else if (p.phase === "finishing" || p.phase === "done") {
          progress.classList.add("indeterminate");
          status.textContent = "Almost done: building the search index…";
        } else {
          progress.classList.add("indeterminate");
          status.textContent = "Opening the file…";
        }
        if (p.done > 0) actions.append(h("a", { class: "btn", href: `#/f/${s.id}` }, "Start looking"));
        actions.append(del());
      } else if (st === "ready") {
        progress.hidden = true;
        const st2 = s.stats || {};
        const bits = [`Ready · ${plural(st2.items || 0, "item")}`];
        if (s.size) bits.push(size(s.size));
        if (st2.file && st2.file.password_protected) bits.push("password not needed");
        if (s.in_place) bits.push("read where it is, no copy made");
        status.textContent = bits.join(" · ");
        status.append(h("br"), h("span", { class: "small" },
          `${Removal.local() ? "Cleared" : "Erased from the server"} automatically at ${clockTime(s.expires_at)} unless you keep looking at it.`));
        actions.append(h("a", { class: "btn primary", href: `#/f/${s.id}` }, "Open"), del());
      } else if (st === "failed") {
        progress.hidden = true;
        status.textContent = s.message || "This file could not be read.";
        status.classList.add("error");
        actions.append(h("button", { class: "btn", type: "button", onclick: () => this.remove(s, u) }, "Remove"));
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
  const FOLDER_ICONS = { root: "layers", inbox: "inbox", sent: "send", deleted: "trash", calendar: "calendar", contacts: "person", tasks: "task", notes: "note", journal: "note", recovered: "layers", outbox: "send", drafts: "note" };
  const ITEM_ICONS = { appointment: "calendar", meeting: "calendar", contact: "person", distlist: "person", task: "task", note: "note", journal: "note" };
  const FILTER_KEYS = ["sender", "domain", "year", "month", "after", "before", "has_att", "att_kind", "unread", "flagged",
    "important", "recovered", "direction", "tag", "topic", "category", "hide_dups"];
  const PARAM_KEYS = ["q", "folder", "type", "sender", "domain", "year", "month", "after", "before", "has_att", "att_kind",
    "unread", "flagged", "important", "recovered", "direction", "tag", "topic", "category", "hide_dups", "thread", "sort"];
  const DETAIL_LABELS = {
    company: "Company", job_title: "Job title", department: "Department", emails: "Email", business_phone: "Work phone",
    mobile_phone: "Mobile", home_phone: "Home phone", business_address: "Work address", home_address: "Home address",
    birthday: "Birthday", web: "Website", notes: "Notes", organizer: "Organiser", attendees: "Attendees",
    due: "Due", status: "Status", percent_complete: "Done", owner: "Owner", members: "Members", color: "Colour",
    nickname: "Nickname", display_name: "Name", given_name: "First name", surname: "Last name",
  };

  // ================================================================ viewer
  const Viewer = {
    sid: null, s: null, params: {}, folders: [], fmap: new Map(), types: {}, collapsed: new Set(),
    items: [], total: 0, loadingMore: false, seq: 0, selected: null, detail: null, el: {}, timers: [],
    partial: false, showAllFacets: new Set(),
    // "columns": folders | table | message on the right (default). "stacked": the message below the table.
    layout: localStorage.getItem("pstv-layout") === "stacked" ? "stacked" : "columns",
    narrow: () => window.matchMedia("(max-width: 860px)").matches,
    tableMode() { return !this.narrow(); },

    async open(sid, hashParams) {
      this.sid = sid;
      this.params = {};
      for (const k of PARAM_KEYS) { const v = hashParams.get(k); if (v) this.params[k] = v; }
      this.selected = parseInt(hashParams.get("item") || "", 10) || null;
      this.items = []; this.total = 0; this.detail = null; this.folders = []; this.fmap = new Map();
      this.showAllFacets = new Set();
      App.cleanup = () => this.close();
      setView(h("div", { class: "boot" }, "Opening…"));
      let s;
      try { s = await api(`/api/sessions/${sid}`); } catch (e) { return this.gone(e.message); }
      this.s = s;
      if (s.state === "ready" || (s.state === "processing" && s.progress && s.progress.done > 0)) {
        this.partial = s.state !== "ready";
        this.build();
        await Promise.all([this.loadFolders(), this.reload(true)]);
        if (this.selected) this.select(this.selected, { keepHash: true });
      } else {
        this.waitScreen(s);
      }
      this.timers.push(setInterval(() => this.ping(), 60000));
      if (this.partial) this.timers.push(setInterval(() => this.pollProcessing(), 2500));
    },

    close() {
      this.timers.forEach(clearInterval);
      this.timers = [];
      document.removeEventListener("keydown", this.onKey);
      if (this.mql) this.mql.removeEventListener("change", this.onWidth);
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
        if (this.el.expiry) this.el.expiry.textContent = `Auto-delete: ${App.cfg.idle_minutes} min after you close this page`;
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
        if (x.state === "uploading") { status.textContent = "This file has not finished uploading. Go back to your files and choose it again to continue."; progress.hidden = true; return true; }
        const p = x.progress || {};
        if (x.state === "queued") status.textContent = "Waiting for its turn to be read…";
        else if (p.phase === "reading" && p.total) {
          progress.classList.remove("indeterminate");
          bar.style.width = Math.min(100, (p.done / p.total) * 100).toFixed(1) + "%";
          status.textContent = `Reading… ${num(p.done)} of ${num(p.total)} items`;
        } else status.textContent = "Opening the file…";
        if (x.state === "ready" || (x.state === "processing" && p.done > 0)) { route(); return true; }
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
        this.el.banner.hidden = true;
        toast("The whole file has been read.");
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
      el.title = h("div", { class: "title" }, h("b", { title: this.s.filename }, this.s.filename),
        h("span", { title: `Temporary: deleted automatically ${App.cfg.idle_minutes} minutes after you close this page` }, this.subtitle()));
      const act = (ic, label, onclick, cls, hint) => h("button", { class: "btn" + (cls ? " " + cls : ""), type: "button", onclick, title: hint || label },
        icon(ic), h("span", { class: "lbl" }, label));
      const vbar = h("header", { class: "vbar" },
        h("a", { class: "vbar-home", href: "#/", title: "Back to your files", "aria-label": "Back to your files" },
          h("img", { src: "/static/icon.svg", alt: "", width: "26", height: "26" })),
        el.title,
        h("div", { class: "searchbox", role: "search" }, icon("search"), el.search,
          h("button", { class: "tips", type: "button", onclick: () => Help.open(), title: "How to search" }, "Tips")),
        h("div", { class: "vbar-actions" },
          act("chart", "Overview", () => Overview.open()),
          act("download", "Download", () => Exports.open()),
          act(Removal.icon(), Removal.button(), () => this.deleteNow(), Removal.local() ? "" : "danger", Removal.hint()),
          h("button", { class: "btn ghost icon-only", type: "button", title: "Help", "aria-label": "Help", onclick: () => Help.open() }, icon("help"))));
      el.banner = h("div", { class: "banner info", hidden: !this.partial });
      if (this.partial) this.fillBanner();

      el.sideTabs = h("div", { class: "side-tabs", role: "tablist", "aria-label": "Folders or filters" });
      el.sideBody = h("div", { class: "side-body", role: "tabpanel" });
      el.side = h("nav", { class: "pane side", "aria-label": "Folders and filters" }, el.sideTabs, el.sideBody);
      this.sideTab = "folders";
      el.crumb = h("div", { class: "crumb" });
      el.total = h("div", { class: "total", role: "status" }, "Loading…");
      el.layoutBtn = h("button", { class: "btn small ghost icon-only layout-btn", type: "button", onclick: () => this.toggleLayout() });
      el.sort = h("select", { "aria-label": "Sort by", onchange: () => { this.params.sort = el.sort.value; this.changed({ keepFacets: true }); } });
      el.chips = h("div", { class: "chips", hidden: true });
      el.rows = h("div", { class: "rows", role: "listbox", "aria-label": "Items", tabindex: "-1" });
      el.rows.addEventListener("scroll", () => {
        if (el.rows.scrollTop + el.rows.clientHeight > el.rows.scrollHeight - 400) this.loadMore();
      });
      const listPane = h("section", { class: "pane list-pane", "aria-label": "Item list" },
        h("div", { class: "list-head" },
          h("button", { class: "btn small only-narrow", type: "button", onclick: () => this.showSide("filters") }, icon("filter"), "Filters"),
          el.crumb, el.total, h("label", { class: "sort-label" }, h("span", { class: "sort-word" }, "Sort"), el.sort), el.layoutBtn),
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
      el.root = h("div", { class: "viewer" }, vbar, el.banner, el.panes);
      this.applyLayout();
      setView(el.root);
      document.addEventListener("keydown", this.onKey);
      this.mql = window.matchMedia("(max-width: 860px)");
      this.onWidth = () => this.renderRows(true);
      this.mql.addEventListener("change", this.onWidth);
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

    onKey: (e) => {
      const v = Viewer;
      if (!v.sid || dlg.open) return;
      const tag = (e.target.tagName || "").toLowerCase();
      if (tag === "input" || tag === "select" || tag === "textarea") return;
      if (e.key === "/") { e.preventDefault(); v.el.search.focus(); v.el.search.select(); return; }
      if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); v.step(1); }
      if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); v.step(-1); }
    },

    step(delta) {
      if (!this.items.length) return;
      let i = this.items.findIndex((x) => x.id === this.selected);
      i = i < 0 ? 0 : Math.max(0, Math.min(this.items.length - 1, i + delta));
      this.select(this.items[i].id);
      const row = this.el.rows.querySelector(`[data-id="${this.items[i].id}"]`);
      if (row) { row.scrollIntoView({ block: "nearest" }); row.focus({ preventScroll: true }); }
      if (i > this.items.length - 10) this.loadMore();
    },

    writeHash() {
      const qs = new URLSearchParams();
      for (const k of PARAM_KEYS) if (this.params[k]) qs.set(k, this.params[k]);
      if (this.selected) qs.set("item", this.selected);
      const s = qs.toString();
      history.replaceState(null, "", `#/f/${this.sid}${s ? "?" + s : ""}`);
    },

    changed(opts = {}) {
      this.writeHash();
      this.reload(!opts.keepFacets);
    },

    setParam(k, v, extra) {
      if (v === null || v === undefined || v === "") delete this.params[k]; else this.params[k] = String(v);
      if (extra) for (const [ek, ev] of Object.entries(extra)) { if (ev === null) delete this.params[ek]; else this.params[ek] = ev; }
      this.el.side.classList.remove("show");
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

    sideItem({ label, count, active, iconName, onclick, depth = 0, twist, unread, title, root }) {
      const b = h("button", { class: "tree-item" + (active ? " active" : "") + (root ? " root-item" : ""), type: "button", onclick, title: title || label, "aria-current": active ? "true" : null },
        twist || (depth ? h("span", { class: "twist" }) : null),
        iconName ? icon(iconName) : null,
        h("span", { class: "label" }, label),
        unread ? h("span", { class: "unread", title: `${num(unread)} unread` }, num(unread)) : null,
        count !== undefined && count !== null ? h("span", { class: "count" }, num(count)) : null);
      if (depth) b.style.paddingLeft = `${8 + depth * 14}px`;
      return b;
    },

    showSide(tab) {
      this.sideTab = tab;
      this.renderSide(this.lastFacets);
      this.el.side.classList.add("show");
    },

    renderSide(facets) {
      const p = this.params;
      const nActive = FILTER_KEYS.filter((k) => p[k]).length;
      const tab = (id, label, badge) => h("button", { class: "side-tab", type: "button", role: "tab", "aria-selected": this.sideTab === id ? "true" : "false",
        onclick: () => { this.sideTab = id; this.renderSide(this.lastFacets); } },
      label, badge ? h("span", { class: "badge", title: `${badge} active` }, String(badge)) : null);
      this.el.sideTabs.replaceChildren(tab("folders", "Folders"), tab("filters", "Filters", nActive));
      const out = [h("button", { class: "btn small only-narrow", type: "button", onclick: () => this.el.side.classList.remove("show") },
        icon("back"), "Back to the list")];
      if (this.sideTab === "filters") this.renderFilters(out, facets);
      else this.renderFolders(out);
      this.el.sideBody.replaceChildren(...out);
    },

    renderFolders(out) {
      const p = this.params;
      const allCount = Object.values(this.types).reduce((a, b) => a + b, 0);
      out.push(this.sideItem({ label: this.s.filename, count: allCount, iconName: "file", title: `${this.s.filename}: everything`, root: true,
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
        const visible = (f) => this.showEmpty || (f.total || f.count || 0) > 0 || String(p.folder || "") === String(f.id);
        const hiddenCount = this.folders.filter((f) => f !== root && !(f.total || f.count)).length;
        const walk = (f, depth) => {
          if (!visible(f)) return;
          const children = (kids.get(f.id) || []).filter(visible);
          if (WRAPPER.test(f.name || "") && !f.count && !this.showEmpty) { for (const c of children) walk(c, depth); return; }
          const open = !this.collapsed.has(f.id);
          let twist = null;
          if (children.length) {
            twist = h("span", { class: "twist" + (open ? " open" : ""), role: "button", tabindex: "-1", "aria-label": open ? "Collapse" : "Expand",
              onclick: (e) => { e.stopPropagation(); if (open) this.collapsed.add(f.id); else this.collapsed.delete(f.id); this.renderSide(this.lastFacets); } }, icon("chev"));
          } else twist = h("span", { class: "twist" });
          let count = f.total !== undefined && f.total !== null && children.length && !open ? f.total : f.count;
          if (!count && children.length) count = null; // a folder that only holds other folders
          out.push(this.sideItem({ label: f.name || "(no name)", count, unread: f.unread, depth, twist, title: f.path || f.name,
            iconName: FOLDER_ICONS[f.kind] || "folder", active: String(p.folder || "") === String(f.id),
            onclick: () => this.setParam("folder", f.id, { type: null, thread: null }) }));
          if (open) for (const c of children) walk(c, depth + 1);
        };
        if (root) {
          if (root.count) walk(root, 1);
          else for (const c of kids.get(root.id) || []) walk(c, 1);
        } else for (const c of kids.get(0) || []) walk(c, 1);
        for (const f of this.folders) if (!this.fmap.has(f.parent_id) && f !== root && f.parent_id && !root) walk(f, 1);
        if (hiddenCount) {
          out.push(h("button", { class: "linkish facet-more", type: "button",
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
          out.push(this.sideItem({ label, count, iconName: ic, active: p.type === key && !p.folder,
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
          const cb = h("input", { type: "checkbox", checked: !!p[key], onchange: () => this.setParam(key, cb.checked ? "1" : null) });
          toggles.append(h("label", { class: "toggle" }, cb, h("span", { class: "label" }, label), h("span", { class: "count" }, num(count))));
        };
        tog("has_att", "Has attachments", fl.has_att);
        tog("unread", "Unread", fl.unread);
        tog("flagged", "Flagged", fl.flagged);
        tog("important", "Marked important", fl.important);
        tog("hide_dups", "Hide duplicate copies", fl.duplicates);
        tog("recovered", "Recovered (deleted) items", fl.recovered);
        out.push(toggles);
        const after = h("input", { type: "date", value: p.after || "", "aria-label": "From date", onchange: () => this.setParam("after", after.value) });
        const beforeVal = p.before ? addDays(p.before, -1) : "";
        const before = h("input", { type: "date", value: beforeVal, "aria-label": "To date", onchange: () => this.setParam("before", before.value ? addDays(before.value, 1) : "") });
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
          out.push(h("button", { class: "btn small clear-filters", type: "button", onclick: () => {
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
          onclick: () => this.setParam(key, active ? null : value) },
        h("span", { class: "label" }, label), count !== null ? h("span", { class: "count" }, num(count)) : null));
      }
      if (rows.length > 6) {
        out.push(h("button", { class: "linkish facet-more", type: "button",
          onclick: () => { if (all) this.showAllFacets.delete(key); else this.showAllFacets.add(key); this.renderSide(this.lastFacets); } },
        all ? "Show fewer" : `Show all ${rows.length}`));
      }
    },

    // ---------------------------------------------------------------- list
    query(extra) {
      const qs = new URLSearchParams();
      for (const k of PARAM_KEYS) if (this.params[k]) qs.set(k, this.params[k]);
      if (extra) for (const [k, v] of Object.entries(extra)) qs.set(k, v);
      return qs.toString();
    },

    async reload(withFacets) {
      const seq = ++this.seq;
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
      this.el.total.textContent = plural(n, what);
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

    renderChips() {
      const p = this.params;
      const chips = [];
      const chip = (label, keys) => chips.push(h("span", { class: "chip" }, h("span", { title: label }, label),
        h("button", { type: "button", "aria-label": `Remove filter: ${label}`, onclick: () => {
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
      if (p.hide_dups) chip("Duplicates hidden", ["hide_dups"]);
      if (p.direction) chip(DIRECTION_LABELS[p.direction] || p.direction, ["direction"]);
      if (p.tag) chip(TAG_LABELS[p.tag] || p.tag, ["tag"]);
      if (p.topic) chip(`Topic: ${p.topic}`, ["topic"]);
      if (p.category) chip(`Category: ${p.category}`, ["category"]);
      if (chips.length > 1) {
        chips.push(h("button", { class: "linkish small", type: "button", onclick: () => {
          const sort = p.sort;
          this.params = sort && sort !== "relevance" ? { sort } : {};
          this.el.search.value = "";
          this.changed();
        } }, "Clear all"));
      }
      this.el.chips.hidden = !chips.length;
      this.el.chips.replaceChildren(...chips);
    },

    renderRows(reset, added) {
      const rows = this.el.rows;
      if (reset && !this.items.length) {
        this.tbody = null;
        rows.scrollTop = 0;
        const filtered = Object.keys(this.params).some((k) => k !== "sort");
        rows.replaceChildren(h("div", { class: "list-empty" },
          h("b", null, filtered ? "Nothing matches" : "This folder is empty"),
          filtered ? "Try fewer words, or remove a filter above." : ""));
        return;
      }
      if (this.tableMode()) return this.renderTable(reset, added);
      this.tbody = null;
      if (reset) {
        rows.scrollTop = 0;
        rows.replaceChildren(...this.items.map((it) => this.row(it)));
      } else {
        const foot = rows.querySelector(".list-foot");
        if (foot) foot.remove();
        rows.append(...added.map((it) => this.row(it)));
      }
      if (this.items.length < this.total) rows.append(h("div", { class: "list-foot" }, "Loading more…"));
      else if (this.total > 100) rows.append(h("div", { class: "list-foot" }, `End of the list · ${plural(this.total, "item")}`));
    },

    tableColumns() {
      const n = { key: "n", label: "#", cls: "c-n" };
      const ic = { key: "icons", label: "", cls: "c-ic", sort: "attachments", title: "Sort by number of attachments" };
      const t = this.params.type;
      if (t === "calendar") return [n, ic, { key: "subject", label: "Subject", sort: "subject", cls: "c-subj" },
        { key: "start", label: "Starts", sort: "date", cls: "c-date" }, { key: "end", label: "Ends", cls: "c-date" },
        { key: "location", label: "Where", cls: "c-loc" }, { key: "organizer", label: "Organiser", cls: "c-from" }];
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
          if (c.sort === "date") { active = sort === "newest" || sort === "oldest"; arrow = sort === "oldest" ? "▲" : "▼"; }
          else if (c.sort) { active = sort === c.sort; arrow = "▼"; }
          const th = h("th", { class: `${c.cls}${c.sort ? " sortable" : ""}${active ? " sorted" : ""}`, scope: "col", title: c.title || (c.sort ? `Sort by ${c.label.toLowerCase()}` : null),
            "aria-sort": active ? (arrow === "▲" ? "ascending" : "descending") : null },
          c.key === "icons" ? icon("clip") : c.label, active ? h("span", { class: "arrow" }, arrow) : null);
          if (c.sort) {
            th.tabIndex = 0;
            const go = () => {
              let next = c.sort;
              if (c.sort === "date") next = sort === "newest" ? "oldest" : "newest";
              this.params.sort = next;
              this.changed({ keepFacets: true });
            };
            th.addEventListener("click", go);
            th.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
          }
          return th;
        }));
        this.tbody = h("tbody");
        this.tbody.append(...this.items.map((it, i) => this.trow(it, i)));
        rows.replaceChildren(h("table", { class: "grid", role: "grid" }, h("thead", null, head), this.tbody));
      } else {
        const start = this.items.length - added.length;
        this.tbody.append(...added.map((it, i) => this.trow(it, start + i)));
      }
      const foot = rows.querySelector(".list-foot");
      if (foot) foot.remove();
      if (this.items.length < this.total) rows.append(h("div", { class: "list-foot" }, "Loading more…"));
    },

    trow(it, index) {
      const t = it.item_type;
      const unread = !it.is_read && (t === "mail" || t === "post" || t === "report");
      const det = it.contact || {};
      const td = (cls, ...kids) => h("td", { class: cls }, ...kids);
      const tr = h("tr", { class: "trow" + (unread ? " unread" : "") + (it.id === this.selected ? " active" : ""), tabindex: "0",
        "aria-selected": it.id === this.selected ? "true" : "false", dataset: { id: it.id },
        onclick: () => this.select(it.id), onkeydown: (e) => { if (e.key === "Enter") this.select(it.id); } });
      for (const c of this.cols) {
        switch (c.key) {
          case "n": tr.append(td(c.cls, num(index + 1))); break;
          case "icons": {
            const cell = td(c.cls);
            const base = ITEM_ICONS[t] || (unread ? "mail" : "mailOpen");
            const i0 = icon(base); i0.setAttribute("aria-label", unread ? "Unread" : "Read");
            cell.append(i0);
            if (it.att_count) { const a = icon("clip"); a.setAttribute("aria-label", plural(it.att_count, "attachment")); cell.append(a); }
            if (it.is_flagged) cell.append(icon("flag", "flag"));
            if (it.crypto) cell.append(icon("lock"));
            if (it.importance === 2) cell.append(h("span", { class: "imp", title: "Important" }, "!"));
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
          case "start": tr.append(td(c.cls, it.all_day ? fmtDate(it.start_at) : fmtDateTime(it.start_at || it.date))); break;
          case "end": tr.append(td(c.cls, it.all_day ? "all day" : fmtDateTime(it.end_at))); break;
          case "location": tr.append(td(c.cls, it.location || "")); break;
          case "organizer": tr.append(td(c.cls, it.sender_name || it.sender_email || "")); break;
          case "name": tr.append(td(c.cls, it.subject || it.sender_name || "(no name)")); break;
          case "company": tr.append(td(c.cls, det.company || "")); break;
          case "job": tr.append(td(c.cls, det.job_title || "")); break;
          case "email": tr.append(td(c.cls, det.emails ? [].concat(det.emails).join("; ") : "")); break;
          case "due": tr.append(td(c.cls, it.task && it.task.due ? fmtDate(it.task.due) : "")); break;
          case "status": tr.append(td(c.cls, (it.task && it.task.status) || "")); break;
          default: tr.append(td(c.cls, ""));
        }
      }
      return tr;
    },

    row(it) {
      const t = it.item_type;
      let who, when, subj, prev;
      if (t === "appointment" || t === "meeting") {
        who = it.subject || "(no title)";
        when = fmtDate(it.start_at || it.date);
        subj = [fmtDateLong(it.start_at), it.location ? `· ${it.location}` : ""].join(" ").trim() || "";
      } else if (t === "contact" || t === "distlist") {
        who = it.subject || it.sender_name || "(no name)";
        when = "";
        const c = it.contact || {};
        subj = [c.job_title, c.company].filter(Boolean).join(", ") || (c.emails ? [].concat(c.emails).join(", ") : "");
      } else if (t === "task") {
        who = it.subject || "(no title)";
        const tk = it.task || {};
        when = tk.due ? `Due ${fmtDate(tk.due)}` : fmtDate(it.date);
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
      if (it.importance === 2) icons.append(h("span", { class: "imp", title: "Important" }, "!"));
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
      const row = h("div", {
        class: "row" + (unread ? " unread" : "") + (it.id === this.selected ? " active" : ""), role: "option", tabindex: "0",
        "aria-selected": it.id === this.selected ? "true" : "false", dataset: { id: it.id },
        onclick: () => this.select(it.id),
        onkeydown: (e) => { if (e.key === "Enter") this.select(it.id); },
      },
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
      for (const r of this.el.rows.querySelectorAll("[data-id].active")) { r.classList.remove("active"); r.setAttribute("aria-selected", "false"); }
      const row = this.el.rows.querySelector(`[data-id="${id}"]`);
      if (row) {
        row.classList.add("active"); row.setAttribute("aria-selected", "true");
        if (row.classList.contains("unread")) row.classList.remove("unread");
      }
      if (!keepHash) this.writeHash();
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
    },

    renderReader(d) {
      const base = `/api/sessions/${this.sid}`;
      const t = d.item_type;
      const ext = t === "appointment" ? ".ics" : t === "contact" ? ".vcf" : ".eml";
      const tools = h("div", { class: "read-tools" },
        h("button", { class: "btn small only-narrow", type: "button", onclick: () => this.el.root.classList.remove("reading") }, icon("back"), "List"),
        d.thread && d.thread.length > 1 && d.thread_key ? h("button", { class: "btn small", type: "button", title: "Show every message of this conversation in the list",
          onclick: () => this.setParam("thread", d.thread_key, { q: null, folder: null, type: null }) }, icon("thread"), "Conversation") : null,
        h("a", { class: "btn small", href: `${base}/items/${d.id}/print`, target: "_blank", rel: "noopener", title: "Open a printable page. Choose “Save as PDF” in the print window to keep a PDF." },
          icon("print"), "Print / PDF"),
        h("a", { class: "btn small", href: `${base}/items/${d.id}/download`, download: "", title: `Save this item as a ${ext} file` }, icon("download"), `Save ${ext}`));

      const hdr = h("dl", { class: "hdr" });
      const row = (label, ...value) => { if (value.some((v) => v && (typeof v !== "string" || v.trim()))) hdr.append(h("dt", null, label), h("dd", null, value)); };
      const person = (name, email) => {
        const real = email && email.includes("@") ? email : "";
        return name && real && name.toLowerCase() !== real.toLowerCase() && !name.includes("@")
          ? [name, " ", h("span", { class: "addr" }, `<${real}>`)] : [name || real || ""];
      };

      if (t === "contact" || t === "distlist") {
        // contact header is shown in the details table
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
        const when = d.all_day ? `${fmtDate(d.start_at)} (all day)` : `${fmtDateLong(d.start_at)}${d.end_at ? " – " + fmtDateLong(d.end_at) : ""}`;
        row("When", d.start_at ? when : "");
        row("Where", d.location || "");
        row("Repeats", d.recurrence || "");
      }
      if (t !== "contact" && t !== "distlist") row("Date", fmtDateLong(d.sent_at || d.received_at || d.date));
      row("Folder", readablePath(d.folder));

      const notices = [];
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
      const detRows = Object.entries(det).filter(([k, v]) => v !== null && v !== "" && !(Array.isArray(v) && !v.length)
        && !/x500|legacy_dn|entry_id/i.test(k) && !/^\/o=/i.test(String(v)));
      if (detRows.length) {
        table = h("table", { class: "details-table" });
        for (const [k, v] of detRows) {
          let val = v;
          if (Array.isArray(v)) val = v.map((x) => (typeof x === "object" && x ? [x.name, x.email].filter(Boolean).join(" ") : x)).join("; ");
          else if (typeof v === "object") val = Object.entries(v).map(([a, b]) => `${a}: ${b}`).join("; ");
          else if (typeof v === "boolean") val = v ? "Yes" : "No";
          else if (/^\d{4}-\d{2}-\d{2}T/.test(String(v))) val = fmtDateLong(v);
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
        tools, h("h2", { class: "read-subject" }, d.subject || (t === "contact" ? "(no name)" : "(no subject)")),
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
      try { o = await api(`/api/sessions/${v.sid}/overview`); } catch (e) { body.replaceChildren(h("p", null, e.message)); return; }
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
      add("Format", fi.format);
      add("Scrambling", { none: "None", compressible: "Outlook \u201ccompressible\u201d scrambling, undone automatically",
        high: "Outlook \u201chigh\u201d scrambling, undone automatically" }[fi.encryption] || fi.encryption);
      if (fi.password_protected) add("Password", "Set in Outlook, not needed here");
      add("Mailbox owner", st.owner_email);
      add("Items read", st.items !== undefined ? num(st.items) : "");
      if (st.outlook_reported_items) add("Items Outlook listed", num(st.outlook_reported_items));
      if (st.recovered_items) add("Recovered deleted items", num(st.recovered_items));
      if (st.errors) add("Items that could not be read", num(st.errors));
      add("Read with", st.parser);
      grid.append(h("section", null, h("h3", null, "About this file"), kv));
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
          onclick: () => filter(p.param[0], p.param[1], { month: p.param[0] === "year" ? null : undefined, year: p.param[0] === "month" ? null : undefined }),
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
      if (v.partial) { toast("Please wait until the whole file has been read, then download.", "error"); return; }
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
      const go = h("button", { class: "btn primary", type: "button" }, "Prepare download");
      const body = h("div", null, formats, h("h3", { class: "dlg-sub" }, "What to include"), scope, h("div", { class: "export-progress" }, progress, status),
        h("p", { class: "small muted" }, "The download is prepared on the server and deleted together with this file."));
      let poll = null;
      openDialog({ title: "Download a copy", body, foot: [h("button", { class: "btn", type: "button", onclick: () => dlg.close() }, "Close"), go],
        onClose: () => clearInterval(poll) });
      go.onclick = async () => {
        const f = body.querySelector("input[name=fmt]:checked").value;
        const sc = body.querySelector("input[name=scope]:checked").value;
        const params = {};
        if (sc === "shown") for (const k of PARAM_KEYS) if (k !== "sort" && v.params[k]) params[k] = v.params[k];
        go.disabled = true;
        progress.hidden = false;
        progress.classList.add("indeterminate");
        status.textContent = "Preparing…";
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
              status.textContent = `Preparing… ${num(x.done)} of ${num(x.total)} items`;
            }
          } else if (x.status === "ready") {
            clearInterval(poll);
            progress.classList.remove("indeterminate");
            bar.style.width = "100%";
            status.replaceChildren(`Ready: ${plural(x.items || 0, "item")}, ${size(x.size || 0)}. `);
            const link = h("a", { class: "btn primary", href: `/api/sessions/${v.sid}/exports/${eid}/download`, download: "" }, icon("download"), "Save the download");
            go.replaceWith(link);
            link.focus();
            const tip = { html: "Unzip it, then open index.html.", eml: "Unzip it, then double-click any .eml file.", csv: "Unzip it, then open items.csv in Excel." }[f];
            status.append(tip);
          } else {
            clearInterval(poll);
            status.textContent = x.message || "The download could not be prepared.";
            progress.hidden = true;
            go.disabled = false;
          }
        }, 1000);
      };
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
      const table = h("table", null, tips.map(([c, d]) => h("tr", null, h("td", null, h("code", null, c)), h("td", null, d))));
      openDialog({
        title: "Help", wide: false,
        body: h("div", { class: "help" },
          h("h3", null, "Searching"),
          h("p", { class: "muted" }, "Type in the search box at the top. It looks through subjects, names, addresses, the text of every email and attachment names. You can combine these:"),
          table,
          h("h3", null, "Filters and sorting"),
          h("ul", null,
            h("li", null, "Pick a folder on the left. Below the folders you can show only email, calendar, contacts or tasks."),
            h("li", null, "Open the “Filters” tab to narrow the list by year, sender, attachment type or topic. Click a filter again to remove it."),
            h("li", null, "Click a column heading to sort by it, or use “Sort” above the list.")),
          h("h3", null, "What happens to my file?"),
          h("ul", null,
            h("li", null, `It is kept only while you use it, and deleted automatically ${App.cfg.idle_minutes} minutes after you close the page (always within ${App.cfg.max_hours} hours).`),
            h("li", null, Removal.local()
              ? "“Close file” clears what the viewer read at once. Your file itself is never changed."
              : "“Remove file” erases your uploaded copy from the server at once. Nothing is ever deleted from your own file."),
            h("li", null, "Only this browser can open it. Password-protected Outlook files open without the password."),
            h("li", null, "Pictures from the internet inside emails are never loaded, so senders cannot tell you opened them.")),
          h("h3", null, "Some items look strange"),
          h("ul", null,
            h("li", null, "Encrypted emails (marked with a lock) cannot be read without the original certificate. The subject and sender are still shown."),
            h("li", null, "“Recovered” items were deleted in Outlook but still found inside the file."),
            h("li", null, "“Duplicate” means the same email is stored more than once in this file."))),
        foot: [h("button", { class: "btn primary", type: "button", onclick: () => dlg.close() }, "Close")],
      });
    },
  };

  // ================================================================ start
  async function start() {
    $("#help-btn").addEventListener("click", () => Help.open());
    try {
      App.cfg = await api("/api/config");
    } catch (e) {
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
