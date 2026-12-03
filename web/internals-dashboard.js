/* TOFC Internals: glue for the vanilla SPA dashboard.
   - Hides the nav item unless TOFC_INTERNALS.enabled is true or the URL has ?internals_dev=1.
   - Mounts the view the first time #view-internals is shown (the dashboard toggles [hidden]).
   Needs internals.js loaded first. */
(function () {
  "use strict";
  var C = window.TOFC_INTERNALS || {};
  var dev = false;
  try { dev = new URLSearchParams(location.search).get("internals_dev") === "1" } catch (e) {}
  var view = document.getElementById("view-internals");
  var navs = document.querySelectorAll('[data-view="internals"]');
  if (!view || !window.TOFCInternals) return;
  if (!C.enabled && !dev) {
    // the dashboard re-shows nav buttons when a group expands, so hide with a CSS hook instead of [hidden]
    navs.forEach(function (b) { b.setAttribute("data-ti-off", ""); b.setAttribute("aria-hidden", "true"); b.tabIndex = -1 });
    // hide the Market group header too when Internals is its only item
    var grp = document.querySelector('.sb-nav .cap[data-grp="market"]');
    if (grp && !document.querySelector('.sb-nav .nl[data-grp="market"]:not([data-view="internals"])')) grp.setAttribute("data-ti-off", "");
    return;
  }
  var host = view.querySelector("[data-internals-host]") || view, mounted = null;
  function show() {
    if (view.hidden) return;
    if (mounted) return;
    if (C.sampleNote && !view.querySelector(".ti-pvnote")) {
      var note = document.createElement("p"); note.className = "ti-pvnote"; note.textContent = C.sampleNote;
      view.insertBefore(note, host);
    }
    // data / ownerPreview are only set in the owner preview build, never in the live config
    mounted = TOFCInternals.mount(host, { url: C.url, data: C.data || null, ownerPreview: !!C.ownerPreview,
      onHelp: window.TOFCBlog ? function () { TOFCBlog.open("tofc-internals") } : null });
  }
  new MutationObserver(function () {
    if (view.hidden) { if (mounted && mounted.stop) mounted.stop(); document.querySelectorAll(".ti-tip").forEach(function (t) { t.hidden = true }) }
    else show();
  }).observe(view, { attributes: true, attributeFilter: ["hidden"] });
  show();
})();
