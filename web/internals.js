/* Internals v1 — vanilla JS, no dependencies, hand-built SVG.
   Mount:  TOFCInternals.mount(element, { url: "https://.../internals_latest.json" })
   Licence guard: charts render only when meta.license_tier === "display",
   or when the page URL carries ?internals_dev=1 (owner preview). */
(function (root) {
  "use strict";

  var RED = "#EF4444", YELLOW = "#FACC15", GREEN = "#8DE61E", BLUE = "#4C8DFF";
  var ROWS = ["Nasdaq-100", "Technology", "Comm. Services", "Cons. Discretionary", "Industrials", "Materials",
    "Energy", "Financials", "Real Estate", "Health Care", "Cons. Staples", "Utilities"];
  var SHORT = { "Nasdaq-100": "NDX", "Technology": "Tech", "Comm. Services": "Comm", "Cons. Discretionary": "Discr.", "Industrials": "Indus.",
    "Materials": "Mater.", "Energy": "Energy", "Financials": "Fin.", "Real Estate": "Real Est.", "Health Care": "Health", "Cons. Staples": "Staples", "Utilities": "Utilities" };
  var ETFS = [["XLK", "Technology"], ["XLC", "Comm. Services"], ["XLY", "Cons. Discretionary"], ["XLI", "Industrials"],
    ["XLB", "Materials"], ["XLE", "Energy"], ["XLF", "Financials"], ["XLRE", "Real Estate"], ["XLV", "Health Care"],
    ["XLP", "Cons. Staples"], ["XLU", "Utilities"]];
  var ETF_NAME = {}; ETFS.forEach(function (e) { ETF_NAME[e[0]] = e[1] });
  var DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var SVGNS = "http://www.w3.org/2000/svg";
  var MSG = {
    loading: "Loading internals…",
    empty: "Today's internals are not in yet. This page updates after the US cash close (ET).",
    preview: "Internals is in preview and not enabled for members yet.",
    error: "Internals could not be read right now. Please try again later.",
    disclaimer: "Internals are descriptive context, not trade calls."
  };

  /* ---------- colour scale: 0 red -> 50 yellow -> 100 green ---------- */
  function hex(c) { return [parseInt(c.slice(1, 3), 16), parseInt(c.slice(3, 5), 16), parseInt(c.slice(5, 7), 16)] }
  function toHex(a) { return "#" + a.map(function (v) { return ("0" + Math.round(v).toString(16)).slice(-2) }).join("").toUpperCase() }
  var R0 = hex(RED), Y0 = hex(YELLOW), G0 = hex(GREEN);
  /* 0 red -> 50 yellow -> 100 the member's accent (TOFC green by default) */
  function colorFor(pct, high) {
    if (pct == null || isNaN(pct)) return null;
    var p = Math.max(0, Math.min(100, +pct)), a, b, t, H = high ? hex(high) : G0;
    if (p <= 50) { a = R0; b = Y0; t = p / 50 } else { a = Y0; b = H; t = (p - 50) / 50 }
    return toHex([0, 1, 2].map(function (i) { return a[i] + (b[i] - a[i]) * t }));
  }

  /* ---------- theme: follow the dashboard's chosen accent and light/dark mode ---------- */
  function parseColor(v) {
    v = String(v || "").trim();
    var m = v.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (m) { var h = m[1].length === 3 ? m[1].replace(/./g, "$&$&") : m[1]; return "#" + h.toUpperCase() }
    m = v.match(/^rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/i);
    return m ? toHex([+m[1], +m[2], +m[3]]) : null;
  }
  function hsl(c) {
    var r = hex(c).map(function (v) { return v / 255 }), mx = Math.max.apply(null, r), mn = Math.min.apply(null, r), d = mx - mn, h = 0;
    if (d) h = mx === r[0] ? ((r[1] - r[2]) / d) % 6 : mx === r[1] ? (r[2] - r[0]) / d + 2 : (r[0] - r[1]) / d + 4;
    var l = (mx + mn) / 2; return [(h * 60 + 360) % 360, d ? d / (1 - Math.abs(2 * l - 1)) : 0, l];
  }
  function hslRgb(h, s, l) {
    h = ((h % 360) + 360) % 360; var c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs((h / 60) % 2 - 1)), m = l - c / 2, r;
    r = h < 60 ? [c, x, 0] : h < 120 ? [x, c, 0] : h < 180 ? [0, c, x] : h < 240 ? [0, x, c] : h < 300 ? [x, 0, c] : [c, 0, x];
    return r.map(function (v) { return (v + m) * 255 });
  }
  function mix(a, b, t) { var A = hex(a), B = hex(b); return toHex([0, 1, 2].map(function (i) { return A[i] + (B[i] - A[i]) * t })) }
  function palette(el) {
    var cs = getComputedStyle(el), acc = parseColor(cs.getPropertyValue("--acc")) || GREEN;
    var light = (cs.getPropertyValue("--ti-mode") || "").trim() === "light";
    var h = hsl(acc);
    // a warm accent (hue under 75 or over 330 degrees) or a grey one would read as weak breadth, so "strong" keeps TOFC green then
    // the breadth scale runs red -> yellow -> accent; only green-to-blue accents keep that readable
    // (warm, pink/violet or grey accents would make strong breadth look weak), so those keep TOFC green
    var clash = h[1] < 0.25 || h[0] < 75 || h[0] > 250;
    var high = clash ? GREEN : acc;
    // "Leading" must also stay apart from the blue "Improving" quadrant
    var leadClash = h[1] < 0.25 || h[0] < 75 || h[0] > 330 || (h[0] >= 185 && h[0] <= 255);
    var lead = leadClash ? GREEN : acc;
    var ink = parseColor(cs.getPropertyValue("--acc-ink")) || mix(high, "#000000", 0.45);
    var lum = hex(acc).map(function (v) { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) });
    lum = 0.2126 * lum[0] + 0.7152 * lum[1] + 0.0722 * lum[2];
    return {
      acc: acc, high: high, light: light, onAcc: lum > 0.18 ? "#0A0A0A" : "#FFFFFF",
      q: { Leading: lead, Weakening: light ? "#EAB308" : YELLOW, Lagging: RED, Improving: BLUE },
      qText: light ? { Leading: leadClash ? "#3F7A0A" : ink, Weakening: "#A16207", Lagging: "#DC2626", Improving: "#2563EB" }
                   : { Leading: lead, Weakening: YELLOW, Lagging: RED, Improving: BLUE },
      frame: light ? "rgba(0,0,0,.12)" : "rgba(255,255,255,.1)",
      none: light ? "rgba(0,0,0,.25)" : "rgba(255,255,255,.3)",
      key: [cs.getPropertyValue("--acc"), cs.getPropertyValue("--ti-mode"), cs.getPropertyValue("--bg")].join("|")
    };
  }

  /* ---------- NYSE calendar (same rules as the Python job) ---------- */
  function ymd(y, m, d) { return new Date(Date.UTC(y, m, d)) }
  function iso(dt) { return dt.toISOString().slice(0, 10) }
  function parseISO(s) { var p = s.split("-"); return ymd(+p[0], +p[1] - 1, +p[2]) }
  function nth(y, m, wd, n) { var f = ymd(y, m, 1); return ymd(y, m, 1 + ((wd - f.getUTCDay() + 7) % 7) + 7 * (n - 1)) }
  function lastWd(y, m, wd) { var l = ymd(y, m + 1, 0); return ymd(y, m, l.getUTCDate() - ((l.getUTCDay() - wd + 7) % 7)) }
  function observed(dt, newYear) {
    var w = dt.getUTCDay();
    if (w === 6) return newYear ? null : ymd(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate() - 1);
    if (w === 0) return ymd(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate() + 1);
    return dt;
  }
  function easter(y) {
    var a = y % 19, b = Math.floor(y / 100), c = y % 100, d = Math.floor(b / 4), e = b % 4, f = Math.floor((b + 8) / 25),
      g = Math.floor((b - f + 1) / 3), h = (19 * a + b - d - g + 15) % 30, i = Math.floor(c / 4), k = c % 4,
      l = (32 + 2 * e + 2 * i - h - k) % 7, m = Math.floor((a + 11 * h + 22 * l) / 451),
      mo = Math.floor((h + l - 7 * m + 114) / 31), da = ((h + l - 7 * m + 114) % 31) + 1;
    return ymd(y, mo - 1, da);
  }
  var HCACHE = {};
  function holidays(y) {
    if (HCACHE[y]) return HCACHE[y];
    var e = easter(y), list = [observed(ymd(y, 0, 1), true), nth(y, 0, 1, 3), nth(y, 1, 1, 3),
      ymd(y, e.getUTCMonth(), e.getUTCDate() - 2), lastWd(y, 4, 1), observed(ymd(y, 6, 4)), nth(y, 8, 1, 1),
      nth(y, 10, 4, 4), observed(ymd(y, 11, 25))];
    if (y >= 2022) list.push(observed(ymd(y, 5, 19)));
    var set = {}; list.forEach(function (d) { if (d) set[iso(d)] = 1 });
    ["2012-10-29", "2012-10-30", "2018-12-05", "2025-01-09"].forEach(function (s) { if (+s.slice(0, 4) === y) set[s] = 1 });
    return (HCACHE[y] = set);
  }
  function isSession(dt) { var w = dt.getUTCDay(); return w !== 0 && w !== 6 && !holidays(dt.getUTCFullYear())[iso(dt)] }
  function previousSession(dt) {
    var d = ymd(dt.getUTCFullYear(), dt.getUTCMonth(), dt.getUTCDate() - 1);
    while (!isSession(d)) d = ymd(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - 1);
    return d;
  }
  function todayET(now) {
    var parts = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit" })
      .formatToParts(now || new Date()), o = {};
    parts.forEach(function (p) { o[p.type] = p.value });
    return ymd(+o.year, +o.month - 1, +o.day);
  }
  function isStale(asOf, now) { return asOf < iso(previousSession(todayET(now))) }

  /* ---------- formatting (all ET session dates) ---------- */
  function fmtDate(s) { var d = parseISO(s); return DAYS[d.getUTCDay()] + " " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + d.getUTCFullYear() }
  function fmtPct(v) { return v == null ? "No data" : v.toFixed(1) + "%" }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c] }) }

  /* ---------- licence guard ---------- */
  function devFlag(loc) {
    try { return new URLSearchParams((loc || root.location).search).get("internals_dev") === "1" } catch (e) { return false }
  }
  function mayRender(meta, opts) {
    return !!meta && (meta.license_tier === "display" || devFlag(opts && opts.location) || !!(opts && opts.ownerPreview));
  }

  /* ---------- small DOM helpers ---------- */
  function el(tag, attrs, html) {
    var n = document.createElement(tag);
    if (attrs) for (var k in attrs) if (attrs[k] != null) n.setAttribute(k, attrs[k]);
    if (html != null) n.innerHTML = html;
    return n;
  }
  // fill/stroke go through element.style: the dashboard rewrites green in attributes and HTML to the
  // member's accent, but Internals picks its own colours from that accent (and keeps green on purpose)
  function svg(tag, attrs) {
    var n = document.createElementNS(SVGNS, tag);
    for (var k in attrs) {
      if (k === "fill" || k === "stroke") n.style.setProperty(k, attrs[k]);
      else n.setAttribute(k, attrs[k]);
    }
    return n;
  }
  // colours are looked up by quadrant name, never written into HTML (the dashboard rewrites green there)
  var PAL = null;
  function paintMarks(scope) {
    if (!PAL) return;
    scope.querySelectorAll("[data-qc]").forEach(function (e) { var q = e.getAttribute("data-qc"); e.style.background = PAL.q[q] || PAL.none });
    scope.querySelectorAll("[data-qt]").forEach(function (e) { e.style.color = PAL.qText[e.getAttribute("data-qt")] || "" });
  }
  function seg(label, values, current, name) {
    return '<div class="ti-seg" role="group" aria-label="' + esc(label) + '">' + values.map(function (v) {
      return '<button type="button" data-ti-' + name + '="' + esc(v[0]) + '" aria-pressed="' + (v[0] === current) + '">' + esc(v[1]) + "</button>";
    }).join("") + "</div>";
  }
  var TIP;
  function tip() { if (!TIP) { TIP = el("div", { "class": "ti-tip", role: "tooltip", hidden: "" }); document.body.appendChild(TIP) } return TIP }
  function showTip(html, x, y) {
    var t = tip(); t.innerHTML = html; paintMarks(t); t.hidden = false;
    var w = t.offsetWidth, h = t.offsetHeight, vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    var left = x + 14, top = y + 14;
    if (left + w > vw - 8) left = x - w - 14;
    if (top + h > vh - 8) top = y - h - 14;
    t.style.left = Math.max(8, Math.min(left, vw - w - 8)) + "px";
    t.style.top = Math.max(8, Math.min(top, vh - h - 8)) + "px";
  }
  function hideTip() { if (TIP) TIP.hidden = true }

  /* ---------- the view ---------- */
  function Internals(host, opts) {
    this.host = host; this.opts = opts || {};
    this.state = { range: "6M", sma: "20", bench: "SPY", frame: null, playing: false, hidden: {} };
    try { var s = JSON.parse(localStorage.getItem("tofc-internals-ui") || "{}"); if (s.range) this.state.range = s.range; if (s.sma) this.state.sma = s.sma; if (s.bench) this.state.bench = s.bench } catch (e) {}
  }
  Internals.prototype.save = function () {
    try { localStorage.setItem("tofc-internals-ui", JSON.stringify({ range: this.state.range, sma: this.state.sma, bench: this.state.bench })) } catch (e) {}
  };

  Internals.prototype.load = function () {
    var self = this, o = this.opts;
    this.renderLoading();
    if (o.data) return Promise.resolve(this.accept(o.data));
    if (!o.url) { this.renderState("empty"); return Promise.resolve() }
    return fetch(o.url, { cache: "no-cache", credentials: "omit" }).then(function (r) {
      if (r.status === 404 || r.status === 400) return null;
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    }).then(function (doc) { if (!doc) self.renderState("empty"); else self.accept(doc) })
      .catch(function () { self.renderState("error") });
  };

  Internals.prototype.accept = function (doc) {
    if (!doc || !doc.meta || !Array.isArray(doc.sessions) || !doc.sessions.length) return this.renderState("empty");
    if (!mayRender(doc.meta, this.opts)) return this.renderState("preview");
    this.doc = doc; this.raw = !!doc.meta.may_display_raw_prices;
    this.render();
  };

  Internals.prototype.renderLoading = function () {
    var rows = ""; for (var i = 0; i < 12; i++) rows += "<i style=\"width:" + (60 + (i * 37) % 40) + "%\"></i>";
    this.host.innerHTML = '<div class="ti-root" aria-busy="true"><div class="ti-head"><div><h2>Internals</h2><p>' + MSG.loading +
      '</p></div></div><section class="ti-card" aria-hidden="true"><div class="ti-skel">' + rows + "</div></section></div>";
  };

  Internals.prototype.renderState = function (kind) {
    this.host.innerHTML = '<div class="ti-root"><div class="ti-head"><div><h2>Internals</h2><p>Market breadth and sector rotation, updated after the US cash close.</p></div></div>' +
      '<div class="ti-state" role="status"><strong>' + (kind === "preview" ? "Coming soon" : kind === "error" ? "Not available" : "Not in yet") + "</strong>" + MSG[kind] + "</div>" +
      '<p class="ti-disc">' + MSG.disclaimer + "</p></div>";
  };

  Internals.prototype.render = function () {
    var d = this.doc, m = d.meta, st = this.state, self = this;
    var stale = isStale(m.as_of_session, this.opts.now);
    this.host.innerHTML =
      '<div class="ti-root" role="region" aria-label="Internals">' +
      '<div class="ti-head"><div><h2>Internals</h2><p>How many stocks are taking part in the move, and which sectors are leading the market.</p>' +
      '<div class="ti-asof"><span class="ti-asp' + (stale ? " st" : "") + '" title="Scored on the US cash close of this session (New York time)"><i aria-hidden="true"></i><span class="k">As of</span><b>' + fmtDate(m.as_of_session) + '</b><span class="z">ET close</span></span>' +
      (this.opts.onHelp ? '<button type="button" class="ti-help" data-ti-help><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 015 .5c0 1.7-2.5 2-2.5 3.5M12 17h.01"/></svg>How to read this</button>' : "") +
      "</div></div>" +
      '<div class="ti-ctls"><span class="ti-ctl-l" id="ti-rl">Range</span>' + seg("Range", [["3M", "3M"], ["6M", "6M"], ["1Y", "1Y"]], st.range, "range") + "</div></div>" +
      (stale ? '<div class="ti-banner" role="status">Last updated ' + fmtDate(m.as_of_session) + " (ET) — waiting for the latest session</div>" : "") +
      '<section class="ti-card" aria-labelledby="ti-bh"><div class="ti-card-h"><div><h3 id="ti-bh">Breadth</h3>' +
      "<p>Share of each sector trading above its moving average, by session.</p></div>" +
      '<div class="ti-ctls"><span class="ti-ctl-l">Average</span>' + seg("Moving average", [["20", "20-day"], ["50", "50-day"]], st.sma, "sma") + "</div></div>" +
      '<div class="ti-cal"><div class="ti-rows" data-ti-rows></div><div class="ti-scroll" tabindex="0" role="group" aria-label="Breadth calendar. Use the arrow keys to read each session." data-ti-scroll></div></div>' +
      '<div class="ti-legend" aria-hidden="true"><span class="ti-grad">0%<i></i>100%</span><span class="ti-sw"><i></i>No data</span><span class="ti-sw"><i class="ti-ln"></i>QQQ, rebased to 100</span></div>' +
      '<p class="ti-foot">Equal weight: one stock, one vote, strictly above the average. Universes are current constituents applied historically. Days with under 80% of names reporting show as no data.</p>' +
      '<div class="ti-sr" aria-live="polite" data-ti-live></div></section>' +
      '<section class="ti-card" aria-labelledby="ti-rh"><div class="ti-card-h"><div><h3 id="ti-rh">Rotation</h3>' +
      "<p>Sector strength and momentum versus the market, 10-session trail.</p></div>" +
      '<div class="ti-ctls"><span class="ti-ctl-l">Versus</span>' + seg("Benchmark", [["SPY", "SPY"], ["QQQ", "QQQ"]], st.bench, "bench") + "</div></div>" +
      '<div class="ti-rot"><div class="ti-map" data-ti-map></div><div class="ti-side"><h4>Sectors</h4><div class="ti-chips" data-ti-chips></div>' +
      '<div class="ti-qkey" aria-hidden="true" data-ti-qkey></div></div></div>' +
      '<div class="ti-play"><button type="button" class="ti-pbtn" data-ti-play aria-label="Play rotation"></button>' +
      '<input type="range" class="ti-range" data-ti-slider aria-label="Session"><span class="ti-pdate" data-ti-pdate></span></div>' +
      '<p class="ti-foot">' + esc(m.rotation_note || "Open relative-strength approximation, not an official Relative Rotation Graph.") + "</p></section>" +
      '<p class="ti-disc">' + MSG.disclaimer + "</p>" +
      "<!-- v2: Net premium panel (net call minus net put premium by ticker) goes here. Not built in v1. -->" +
      "</div>";

    this.q = function (sel) { return self.host.querySelector(sel) };
    this.host.querySelector(".ti-root").addEventListener("click", function (e) {
      var b = e.target.closest("button"); if (!b) return;
      if (b.dataset.tiRange) { self.stop(); st.range = b.dataset.tiRange; st.frame = null; self.save(); self.sync(); self.drawCalendar(); self.drawRotation() }
      else if (b.dataset.tiSma) { st.sma = b.dataset.tiSma; self.save(); self.sync(); self.drawCalendar() }
      else if (b.dataset.tiBench) { st.bench = b.dataset.tiBench; self.save(); self.sync(); self.drawRotation() }
      else if (b.dataset.tiEtf) { st.hidden[b.dataset.tiEtf] = !st.hidden[b.dataset.tiEtf]; self.drawRotation() }
      else if (b.hasAttribute("data-ti-play")) { st.playing ? self.stop() : self.play() }
      else if (b.hasAttribute("data-ti-help") && self.opts.onHelp) { self.stop(); self.opts.onHelp() }
    });
    this.sync();
    this.applyPalette();
    this.drawCalendar();
    this.drawRotation();
    this.bindCalendar();
    var sl = this.q("[data-ti-slider]");
    sl.addEventListener("input", function () { self.stop(); st.frame = +sl.value; self.drawRotation() });
    if (root.ResizeObserver) {
      var last = this.host.clientWidth;
      // redraw on the next frame, not inside the observer callback: redrawing there changes the
      // layout again and the browser reports "ResizeObserver loop completed with undelivered notifications"
      var queued = 0;
      this.ro = new ResizeObserver(function () {
        if (queued) return;
        queued = requestAnimationFrame(function () {
          queued = 0;
          var w = self.host.clientWidth;
          if (!w || Math.abs(w - last) <= 4) return;
          last = w; self.drawCalendar(); self.drawRotation();
        });
      });
      this.ro.observe(this.host);
    }
    // redraw when the member changes accent, light/dark or background in Settings
    if (root.MutationObserver && !this.mo) {
      var tq = 0;
      this.mo = new MutationObserver(function () {
        if (tq) return;
        tq = requestAnimationFrame(function () {
          tq = 0;
          if (!self.host.isConnected || !self.doc) return;
          var p = palette(self.host.querySelector(".ti-root") || self.host);
          if (p.key === (self.pal && self.pal.key)) return;
          self.pal = p; self.applyPalette(); self.drawCalendar(); self.drawRotation();
        });
      });
      this.mo.observe(document.documentElement, { attributes: true, attributeFilter: ["style", "class", "data-theme", "data-accgrad", "data-bg"] });
      if (document.body) this.mo.observe(document.body, { attributes: true, attributeFilter: ["style", "class", "data-theme"] });
    }
  };

  Internals.prototype.applyPalette = function () {
    var r = this.host.querySelector(".ti-root") || this.host, p = this.pal = PAL = palette(r);
    r.style.setProperty("--ti-hi", p.high);
    r.style.setProperty("--ti-on-acc", p.onAcc);
    var k = this.q && this.q("[data-ti-qkey]");
    if (k) k.innerHTML = [["Improving"], ["Leading"], ["Lagging"], ["Weakening"]].map(function (q) {
      return '<span><i data-qc="' + q[0] + '"></i>' + q[0] + "</span>";
    }).join("");
    if (k) paintMarks(k);
  };

  Internals.prototype.sync = function () {
    var st = this.state;
    this.host.querySelectorAll("[data-ti-range],[data-ti-sma],[data-ti-bench]").forEach(function (b) {
      var on = b.dataset.tiRange ? b.dataset.tiRange === st.range : b.dataset.tiSma ? b.dataset.tiSma === st.sma : b.dataset.tiBench === st.bench;
      b.setAttribute("aria-pressed", String(on));
    });
  };

  Internals.prototype.windowStart = function () {
    var w = this.doc.meta.windows && this.doc.meta.windows[this.state.range];
    return w ? w.start_index : 0;
  };

  /* QQQ rebased to 100 at the left edge of the window. */
  Internals.prototype.qqqSeries = function (start) {
    var pts = (this.doc.benchmarks && this.doc.benchmarks.QQQ) || [], key = "rebased_" + this.state.range.toLowerCase(), out = [], base = null, i;
    var hasRaw = pts.some(function (p) { return typeof p.adj_close === "number" && p.adj_close > 0 });
    for (i = start; i < pts.length; i++) {
      if (hasRaw) {
        var c = pts[i].adj_close; if (base == null && c > 0) base = c;
        out.push(c > 0 && base ? +(100 * c / base).toFixed(2) : null);
      } else out.push(pts[i][key] == null ? null : pts[i][key]);
    }
    return out;
  };

  /* ---------- heat calendar ---------- */
  Internals.prototype.drawCalendar = function () {
    var d = this.doc, st = this.state, start = this.windowStart(), sess = d.sessions.slice(start);
    var vals = d.breadth["sma" + st.sma], cov = d.breadth["coverage" + st.sma], valid = d.breadth["valid" + st.sma] || null, size = d.breadth.size || {};
    var scroll = this.q("[data-ti-scroll]"), rowsEl = this.q("[data-ti-rows]");
    var avail = Math.max(240, scroll.clientWidth || 800), measured = scroll.clientWidth;
    var months = 0, prevM = null; sess.forEach(function (s) { var mm = s.slice(0, 7); if (mm !== prevM) { months++; prevM = mm } });
    var gap = 2, mgap = 7, cols = sess.length;
    var cell = Math.floor((avail - (months - 1) * mgap) / cols) - gap;
    cell = Math.max(11, Math.min(20, cell));
    var pitch = cell + gap, ndxGap = 8, overlayH = 74, monthH = 18, top = overlayH + monthH;
    var colX = [], x = 0; prevM = null;
    sess.forEach(function (s, i) { var mm = s.slice(0, 7); if (prevM && mm !== prevM) x += mgap; prevM = mm; colX.push(x); x += pitch });
    var width = x - gap, height = top + ROWS.length * pitch + ndxGap;
    var rowY = ROWS.map(function (r, i) { return top + i * pitch + (i > 0 ? ndxGap : 0) });
    this.cal = { start: start, sess: sess, colX: colX, rowY: rowY, cell: cell, pitch: pitch, top: top, overlayH: overlayH, vals: vals, cov: cov, valid: valid, size: size, width: width };

    var s = svg("svg", { width: width, height: height, viewBox: "0 0 " + width + " " + height, role: "img",
      "aria-label": "Breadth heat calendar, " + st.sma + "-day average, " + st.range + " window" });
    // QQQ overlay
    var q = this.qqqSeries(start), lo = Infinity, hi = -Infinity;
    q.forEach(function (v) { if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v) } });
    if (lo === Infinity) { lo = 99; hi = 101 }
    lo = Math.min(lo, 100); hi = Math.max(hi, 100); var padv = (hi - lo) * 0.08 || 1; lo -= padv; hi += padv;
    var yq = function (v) { return 8 + (overlayH - 16) * (1 - (v - lo) / (hi - lo)) };
    s.appendChild(svg("line", { "class": "ti-qbase", x1: 0, x2: width, y1: yq(100), y2: yq(100) }));
    var dPath = "", pen = false;
    q.forEach(function (v, i) { if (v == null) { pen = false; return } dPath += (pen ? "L" : "M") + (colX[i] + cell / 2).toFixed(1) + " " + yq(v).toFixed(1); pen = true });
    s.appendChild(svg("path", { "class": "ti-qline", d: dPath }));
    var lastQ = null; for (var k = q.length - 1; k >= 0; k--) if (q[k] != null) { lastQ = q[k]; break }
    // month labels
    prevM = null;
    sess.forEach(function (sd, i) {
      var mm = sd.slice(0, 7); if (mm === prevM) return; prevM = mm;
      var mi = +sd.slice(5, 7) - 1, lab = MONTHS[mi] + (mi === 0 || i === 0 ? " ’" + sd.slice(2, 4) : "");
      var room = width - colX[i], t = svg("text", { "class": "ti-mlab", x: room < 30 ? width : colX[i], y: overlayH + 12, "text-anchor": room < 30 ? "end" : "start" });
      if (room < 14) return;
      t.textContent = lab; s.appendChild(t);
    });
    this.hcol = svg("rect", { "class": "ti-hcol", x: 0, y: 0, width: cell, height: height, visibility: "hidden" });
    s.appendChild(this.hcol);
    // cells
    var g = svg("g", {}), pal = this.pal = PAL = palette(this.host.querySelector(".ti-root") || this.host);
    ROWS.forEach(function (row, r) {
      var arr = vals[row] || [];
      for (var i = 0; i < sess.length; i++) {
        var v = arr[start + i], c = colorFor(v, pal.high), at = { x: colX[i], y: rowY[r], width: cell, height: cell, rx: Math.min(2.5, cell / 4) };
        if (c) at.fill = c; else at.style = "fill:var(--ti-empty)";
        g.appendChild(svg("rect", at));
      }
    });
    s.appendChild(g);
    this.focusRect = svg("rect", { "class": "ti-focus", width: cell + 2, height: cell + 2, rx: 3, visibility: "hidden" });
    s.appendChild(this.focusRect);
    scroll.innerHTML = ""; scroll.appendChild(s);
    scroll.scrollLeft = scroll.scrollWidth;
    scroll.classList.toggle("ti-sl", scroll.scrollLeft > 2);

    rowsEl.innerHTML = '<div class="ti-qhead" style="height:' + overlayH + 'px"><span>QQQ<small>rebased to 100</small></span><span class="ti-v">' + (lastQ == null ? "–" : lastQ.toFixed(1)) + "</span></div>" +
      ROWS.map(function (row, r) {
      var arr = vals[row] || [], v = arr[arr.length - 1];
      var mt = r === 0 ? monthH : (r === 1 ? ndxGap + gap : gap);
      return '<div class="ti-row' + (r === 0 ? " ti-ndx" : "") + '" style="height:' + cell + "px;margin-top:" + mt + 'px" title="' + esc(row) + '"><span><span class="ti-lf">' + esc(row) + '</span><span class="ti-ls" aria-hidden="true">' + esc(SHORT[row] || row) + "</span></span>" +
        '</span><span class="ti-v" title="Latest session">' + (v == null ? "–" : Math.round(v) + "%") + "</span></div>";
    }).join("");
    // the label column only gets its width now; if that changed the grid's room, draw once more
    if (!this._calRedraw && Math.abs(scroll.clientWidth - measured) > 4) { this._calRedraw = true; this.drawCalendar(); this._calRedraw = false; return }
    scroll.scrollLeft = scroll.scrollWidth;
    scroll.classList.toggle("ti-sl", scroll.scrollLeft > 2);
  };

  Internals.prototype.cellHtml = function (r, i) {
    var c = this.cal, row = ROWS[r], idx = c.start + i, v = (c.vals[row] || [])[idx], cov = (c.cov[row] || [])[idx];
    var size = c.size[row], valid = c.valid && c.valid[row] ? c.valid[row][idx] : (cov != null && size ? Math.round(cov * size) : null);
    var q = this.qqqSeries(c.start)[i], raw = null;
    if (this.raw) { var p = this.doc.benchmarks.QQQ[idx]; raw = p && p.adj_close }
    return "<b>" + esc(row) + '</b><div class="ti-tm">' + fmtDate(c.sess[i]) + " (ET)</div>" +
      '<div class="ti-tv">' + fmtPct(v) + '</div><div>above the ' + this.state.sma + "-day SMA</div>" +
      '<div class="ti-tm">Coverage ' + (valid != null && size ? valid + " / " + size + " names" : "n/a") + "</div>" +
      (q != null ? '<div class="ti-tm">QQQ rebased ' + q.toFixed(1) + (raw ? " · $" + raw.toFixed(2) : "") + "</div>" : "");
  };

  Internals.prototype.bindCalendar = function () {
    var self = this, scroll = this.q("[data-ti-scroll]"), live = this.q("[data-ti-live]"), focus = null;
    function locate(e) {
      var c = self.cal, svgEl = scroll.querySelector("svg"); if (!c || !svgEl) return null;
      var b = svgEl.getBoundingClientRect(), x = e.clientX - b.left, y = e.clientY - b.top, i = -1, r = -1;
      for (var k = 0; k < c.colX.length; k++) if (x >= c.colX[k] - 1 && x <= c.colX[k] + c.pitch) { i = k; break }
      if (i < 0) return null;
      for (var j = 0; j < c.rowY.length; j++) if (y >= c.rowY[j] - 1 && y <= c.rowY[j] + c.pitch) { r = j; break }
      return { i: i, r: r };
    }
    function mark(i) { var c = self.cal; self.hcol.setAttribute("x", c.colX[i]); self.hcol.setAttribute("width", c.cell); self.hcol.setAttribute("visibility", "visible") }
    scroll.addEventListener("pointermove", function (e) {
      var hit = locate(e); if (!hit) { hideTip(); self.hcol.setAttribute("visibility", "hidden"); return }
      mark(hit.i);
      if (hit.r >= 0) showTip(self.cellHtml(hit.r, hit.i), e.clientX, e.clientY);
      else { var q = self.qqqSeries(self.cal.start)[hit.i]; showTip('<b>QQQ</b><div class="ti-tm">' + fmtDate(self.cal.sess[hit.i]) + ' (ET)</div><div class="ti-tv">' + (q == null ? "No data" : q.toFixed(1)) + "</div><div>rebased to 100 at the start of the window</div>", e.clientX, e.clientY) }
    });
    scroll.addEventListener("pointerleave", function () { hideTip(); self.hcol.setAttribute("visibility", "hidden") });
    scroll.addEventListener("scroll", function () { hideTip(); scroll.classList.toggle("ti-sl", scroll.scrollLeft > 2) }, { passive: true });
    scroll.addEventListener("keydown", function (e) {
      var c = self.cal, keys = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1], Home: [-1e6, 0], End: [1e6, 0] };
      if (e.key === "Escape") { hideTip(); return }
      if (!keys[e.key]) return;
      e.preventDefault();
      if (!focus || focus.i >= c.sess.length) focus = { i: c.sess.length - 1, r: 0 };
      else { focus.i = Math.max(0, Math.min(c.sess.length - 1, focus.i + keys[e.key][0])); focus.r = Math.max(0, Math.min(ROWS.length - 1, focus.r + keys[e.key][1])) }
      var fx = c.colX[focus.i], fy = c.rowY[focus.r];
      self.focusRect.setAttribute("x", fx - 1); self.focusRect.setAttribute("y", fy - 1); self.focusRect.setAttribute("visibility", "visible");
      mark(focus.i);
      if (fx < scroll.scrollLeft || fx + c.pitch > scroll.scrollLeft + scroll.clientWidth) scroll.scrollLeft = fx - scroll.clientWidth / 2;
      var b = scroll.querySelector("svg").getBoundingClientRect();
      showTip(self.cellHtml(focus.r, focus.i), b.left + fx + c.cell, b.top + fy + c.cell);
      var idx = c.start + focus.i, v = (c.vals[ROWS[focus.r]] || [])[idx];
      live.textContent = ROWS[focus.r] + ", " + fmtDate(c.sess[focus.i]) + ": " + fmtPct(v);
    });
    scroll.addEventListener("blur", function () { hideTip(); self.focusRect && self.focusRect.setAttribute("visibility", "hidden") });
  };

  /* ---------- rotation map ---------- */
  function quadrant(s, m) { return s >= 100 ? (m >= 100 ? "Leading" : "Weakening") : (m >= 100 ? "Improving" : "Lagging") }
  function smoothSegs(p) {
    var out = [];
    for (var i = 0; i < p.length - 1; i++) {
      var p0 = p[i - 1] || p[i], p1 = p[i], p2 = p[i + 1], p3 = p[i + 2] || p2;
      out.push("M" + p1[0].toFixed(1) + " " + p1[1].toFixed(1) + "C" + (p1[0] + (p2[0] - p0[0]) / 6).toFixed(1) + " " + (p1[1] + (p2[1] - p0[1]) / 6).toFixed(1) + " " +
        (p2[0] - (p3[0] - p1[0]) / 6).toFixed(1) + " " + (p2[1] - (p3[1] - p1[1]) / 6).toFixed(1) + " " + p2[0].toFixed(1) + " " + p2[1].toFixed(1));
    }
    return out;
  }
  function trailAt(arr, f, n) {
    var out = [];
    for (var i = f; i >= 0 && out.length < n; i--) {
      var p = arr[i]; if (!p || p.strength == null || p.momentum == null) break; out.unshift(p);
    }
    return out;
  }

  Internals.prototype.rotSeries = function () {
    var r = this.doc.rotation || {};
    if (this.state.bench !== (r.benchmark || "SPY") && r.alt && r.alt[this.state.bench]) return r.alt[this.state.bench];
    return r.series || {};
  };

  Internals.prototype.frames = function () {
    var n = this.doc.sessions.length, last = n - 1, start = Math.min(this.windowStart(), Math.max(0, last - 59));
    return { start: start, last: last };
  };

  Internals.prototype.drawRotation = function () {
    var self = this, st = this.state, series = this.rotSeries(), fr = this.frames(), trailN = this.doc.meta.rotation_trail_sessions || 10;
    if (st.frame == null || st.frame < fr.start || st.frame > fr.last) st.frame = fr.last;
    var mapEl = this.q("[data-ti-map]"), W = Math.max(300, mapEl.clientWidth || 700), H = Math.round(Math.min(600, Math.max(320, W * 0.72)));
    var padL = 44, padR = 16, padT = 16, padB = 36;
    // stable domain across the playable range so the camera does not jump
    var dx = 1.5, dy = 1.5;
    ETFS.forEach(function (e) {
      if (st.hidden[e[0]]) return;
      var arr = series[e[0]] || [];
      for (var i = Math.max(0, fr.start - trailN); i <= fr.last; i++) {
        var p = arr[i]; if (!p || p.strength == null) continue;
        dx = Math.max(dx, Math.abs(p.strength - 100)); dy = Math.max(dy, Math.abs(p.momentum - 100));
      }
    });
    dx *= 1.1; dy *= 1.1;
    var X = function (v) { return padL + (W - padL - padR) * (v - (100 - dx)) / (2 * dx) };
    var Y = function (v) { return padT + (H - padT - padB) * (1 - (v - (100 - dy)) / (2 * dy)) };
    var s = svg("svg", { viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "group",
      "aria-label": "Sector rotation map versus " + st.bench + " on " + fmtDate(this.doc.sessions[st.frame]) });
    var cx = X(100), cy = Y(100), x0 = padL, x1 = W - padR, y0 = padT, y1 = H - padB;
    var pal = this.pal = PAL = palette(this.host.querySelector(".ti-root") || this.host), QC = pal.q, QT = pal.qText;
    [["Improving", x0, y0, cx - x0, cy - y0, QC.Improving], ["Leading", cx, y0, x1 - cx, cy - y0, QC.Leading],
      ["Weakening", cx, cy, x1 - cx, y1 - cy, QC.Weakening], ["Lagging", x0, cy, cx - x0, y1 - cy, QC.Lagging]].forEach(function (q) {
      s.appendChild(svg("rect", { "class": "ti-qbg", x: q[1], y: q[2], width: q[3], height: q[4], fill: q[5] }));
    });
    [["Improving", x0 + 10, y0 + 18, "start", QT.Improving], ["Leading", x1 - 10, y0 + 18, "end", QT.Leading],
      ["Weakening", x1 - 10, y1 - 10, "end", QT.Weakening], ["Lagging", x0 + 10, y1 - 10, "start", QT.Lagging]].forEach(function (q) {
      var t = svg("text", { "class": "ti-qname", x: q[1], y: q[2], "text-anchor": q[3], fill: q[4] }); t.textContent = q[0]; s.appendChild(t);
    });
    s.appendChild(svg("line", { "class": "ti-axis", x1: x0, x2: x1, y1: cy, y2: cy }));
    s.appendChild(svg("line", { "class": "ti-axis", x1: cx, x2: cx, y1: y0, y2: y1 }));
    s.appendChild(svg("rect", { x: x0, y: y0, width: x1 - x0, height: y1 - y0, fill: "none", stroke: pal.frame }));
    var step = function (pxPerUnit) { var c = [0.25, 0.5, 1, 2, 5, 10]; for (var i = 0; i < c.length; i++) if (c[i] * pxPerUnit >= 44) return c[i]; return 10 };
    var sx = step((x1 - x0) / (2 * dx)), sy = step((y1 - y0) / (2 * dy)), v;
    for (v = Math.ceil((100 - dx) / sx) * sx; v <= 100 + dx; v += sx) { var t1 = svg("text", { "class": "ti-tick", x: X(v), y: y1 + 14, "text-anchor": "middle" }); t1.textContent = (+v.toFixed(1)).toString(); s.appendChild(t1) }
    for (v = Math.ceil((100 - dy) / sy) * sy; v <= 100 + dy; v += sy) { var t2 = svg("text", { "class": "ti-tick", x: x0 - 6, y: Y(v) + 3.5, "text-anchor": "end" }); t2.textContent = (+v.toFixed(1)).toString(); s.appendChild(t2) }
    var ax = svg("text", { "class": "ti-axl", x: x1, y: H - 4, "text-anchor": "end" }); ax.textContent = "Relative strength →"; s.appendChild(ax);
    var ym = (y0 + y1) / 2, ay = svg("text", { "class": "ti-axl", x: 10, y: ym, transform: "rotate(-90 10 " + ym + ")", "text-anchor": "middle" }); ay.textContent = "Momentum →"; s.appendChild(ay);

    if (!s.querySelector("#ti-laser")) {
      var defs = document.createElementNS(SVGNS, "defs");
      defs.innerHTML = '<filter id="ti-laser" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="2.6"/></filter>';
      s.appendChild(defs);
    }
    var heads = svg("g", {}), lines = svg("g", {}), labels = svg("g", {});
    var chips = [];
    ETFS.forEach(function (e) {
      var tk = e[0], arr = series[tk] || [], tr = trailAt(arr, st.frame, trailN), off = !!st.hidden[tk];
      var cur = tr[tr.length - 1], quad = cur ? quadrant(cur.strength, cur.momentum) : null, col = quad ? QC[quad] : pal.none, tcol = quad ? QT[quad] : pal.none;
      chips.push('<button type="button" class="ti-chip" data-ti-etf="' + esc(tk) + '" aria-pressed="' + !off + '" title="' + esc(e[1]) + (quad ? ": " + quad : "") + '"><i data-qc="' + (quad || "") + '"></i><b>' + esc(tk) + "</b><span>" + esc(e[1]) + "</span></button>");
      if (off || !cur) return;
      var pts = tr.map(function (p) { return [X(p.strength), Y(p.momentum)] });
      var segs = smoothSegs(pts);
      // laser trail: a soft glow underneath, a core that thickens and brightens towards today, and a white-hot centre on the newest part
      segs.forEach(function (d, i) {
        var f = (i + 1) / segs.length;
        lines.appendChild(svg("path", { "class": "ti-beam-glow", d: d, stroke: col, "stroke-width": (2.5 + 6 * f).toFixed(2), "stroke-opacity": (0.05 + 0.3 * f * f).toFixed(2), filter: "url(#ti-laser)" }));
        lines.appendChild(svg("path", { "class": "ti-trail", d: d, stroke: col, "stroke-width": (0.7 + 1.9 * f).toFixed(2), "stroke-opacity": (0.18 + 0.82 * f).toFixed(2) }));
        if (f > 0.55) lines.appendChild(svg("path", { "class": "ti-hot", d: d, stroke: "#ffffff", "stroke-width": (0.5 + 0.9 * f).toFixed(2), "stroke-opacity": ((f - 0.55) * 1.6).toFixed(2) }));
      });
      var P = pts[pts.length - 1], Q = pts.length > 1 ? pts[pts.length - 2] : [P[0] - 1, P[1]];
      var ang = Math.atan2(P[1] - Q[1], P[0] - Q[0]), ux = Math.cos(ang), uy = Math.sin(ang);
      // the tip: a short bright streak in the direction of travel, a glowing halo and a white core
      heads.appendChild(svg("path", { "class": "ti-beam-glow", d: "M" + P.join(" ") + "L" + (P[0] + ux * 9) + " " + (P[1] + uy * 9), stroke: col, "stroke-width": 7, "stroke-opacity": 0.35, filter: "url(#ti-laser)" }));
      heads.appendChild(svg("path", { "class": "ti-trail", d: "M" + P.join(" ") + "L" + (P[0] + ux * 9) + " " + (P[1] + uy * 9), stroke: col, "stroke-width": 2.6, "stroke-opacity": 1 }));
      heads.appendChild(svg("circle", { "class": "ti-halo", cx: P[0], cy: P[1], r: 7, fill: col, "fill-opacity": 0.28, filter: "url(#ti-laser)" }));
      heads.appendChild(svg("circle", { "class": "ti-head-pt", cx: P[0], cy: P[1], r: 3.6, fill: col }));
      heads.appendChild(svg("circle", { "class": "ti-hot", cx: P[0], cy: P[1], r: 1.6, fill: "#ffffff" }));
      var lab = svg("text", { "class": "ti-tk", x: P[0] + (ux >= 0 ? 10 : -10), y: P[1] - 8, "text-anchor": ux >= 0 ? "start" : "end" }); lab.textContent = tk; labels.appendChild(lab);
      var hit = svg("circle", { "class": "ti-hit", cx: P[0], cy: P[1], r: 14, tabindex: 0, role: "button",
        "aria-label": tk + " " + e[1] + ", " + quad + ", strength " + cur.strength.toFixed(2) + ", momentum " + cur.momentum.toFixed(2) });
      var html = "<b>" + esc(tk) + " · " + esc(e[1]) + '</b><div class="ti-tm">' + fmtDate(cur.date) + ' (ET)</div><div data-qt="' + quad + '" style="font-weight:700">' + quad + "</div>" +
        '<div class="ti-tm">Strength ' + cur.strength.toFixed(2) + " · Momentum " + cur.momentum.toFixed(2) + '</div><div class="ti-tm">vs ' + st.bench + "</div>";
      hit.addEventListener("pointerenter", function (ev) { showTip(html, ev.clientX, ev.clientY) });
      hit.addEventListener("pointermove", function (ev) { showTip(html, ev.clientX, ev.clientY) });
      hit.addEventListener("pointerleave", hideTip);
      hit.addEventListener("focus", function () { var b = hit.getBoundingClientRect(); showTip(html, b.right, b.bottom) });
      hit.addEventListener("blur", hideTip);
      labels.appendChild(hit);
    });
    s.appendChild(lines); s.appendChild(heads); s.appendChild(labels);
    mapEl.innerHTML = ""; mapEl.appendChild(s);
    this.q("[data-ti-chips]").innerHTML = chips.join(""); paintMarks(this.q("[data-ti-chips]"));
    var sl = this.q("[data-ti-slider]"); sl.min = fr.start; sl.max = fr.last; sl.value = st.frame;
    sl.setAttribute("aria-valuetext", fmtDate(this.doc.sessions[st.frame]));
    this.q("[data-ti-pdate]").textContent = fmtDate(this.doc.sessions[st.frame]) + " (ET)";
    this.drawPlayBtn();
  };

  Internals.prototype.drawPlayBtn = function () {
    var b = this.q("[data-ti-play]"); if (!b) return;
    b.innerHTML = this.state.playing
      ? '<svg viewBox="0 0 14 14" aria-hidden="true"><rect x="2.5" y="2" width="3" height="10" rx="1" fill="currentColor"/><rect x="8.5" y="2" width="3" height="10" rx="1" fill="currentColor"/></svg>Pause'
      : '<svg viewBox="0 0 14 14" aria-hidden="true"><path d="M3.5 2.2v9.6a.6.6 0 00.9.5l7.6-4.8a.6.6 0 000-1L4.4 1.7a.6.6 0 00-.9.5z" fill="currentColor"/></svg>Play';
    b.setAttribute("aria-label", this.state.playing ? "Pause rotation" : "Play rotation");
  };
  Internals.prototype.play = function () {
    var self = this, st = this.state, fr = this.frames();
    if (st.frame >= fr.last) st.frame = fr.start;
    st.playing = true; this.drawRotation();
    var reduce = root.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    this.timer = setInterval(function () {
      if (!self.host.isConnected) return self.stop();
      if (st.frame >= fr.last) return self.stop();
      st.frame += 1; self.drawRotation();
    }, reduce ? 400 : 140);
  };
  Internals.prototype.stop = function () { clearInterval(this.timer); this.timer = null; if (this.state.playing) { this.state.playing = false; this.drawPlayBtn() } };

  var API = {
    version: "1.0.0",
    mount: function (host, opts) { var v = new Internals(host, opts); v.load(); return v },
    colorFor: colorFor, quadrant: quadrant, mayRender: mayRender, isStale: isStale, isSession: function (s) { return isSession(parseISO(s)) },
    previousSession: function (s) { return iso(previousSession(parseISO(s))) }, fmtDate: fmtDate, messages: MSG,
    colors: { red: RED, yellow: YELLOW, green: GREEN, blue: BLUE }, palette: palette
  };
  if (typeof module === "object" && module.exports) module.exports = API;
  root.TOFCInternals = API;
})(typeof window !== "undefined" ? window : globalThis);
