(function () {
  var root = document.documentElement, saved = null;
  try { saved = localStorage.getItem("lang"); } catch (e) {}
  if (root.hasAttribute("data-fixed-lang")) {
    // Public pages have one address per language: the EN/FR links go to the other one.
    var here = root.lang;
    document.querySelectorAll(".lang a[data-lang]").forEach(function (a) {
      a.addEventListener("click", function () { try { localStorage.setItem("lang", a.dataset.lang); } catch (e) {} });
    });
    var other = document.querySelector('link[rel="alternate"][hreflang="' + (here === "fr" ? "en-CA" : "fr-CA") + '"]');
    var fromHere = document.referrer.indexOf(location.origin) === 0;
    if (saved && saved !== here && other && !fromHere) location.replace(other.href);  // the language they chose before
    var y0 = document.getElementById("year");
    if (y0) y0.textContent = new Date().getFullYear();
    return;
  }
  function set(lang) {
    root.lang = lang;
    document.querySelectorAll(".lang button").forEach(function (b) { b.setAttribute("aria-pressed", String(b.dataset.lang === lang)); });
    var t = root.dataset[lang === "fr" ? "titleFr" : "titleEn"];
    if (t) document.title = t;
    document.dispatchEvent(new Event("langchange"));
  }
  set(saved || ((navigator.language || "").toLowerCase().indexOf("fr") === 0 ? "fr" : "en"));
  document.querySelectorAll(".lang button").forEach(function (b) {
    b.addEventListener("click", function () { set(b.dataset.lang); try { localStorage.setItem("lang", b.dataset.lang); } catch (e) {} });
  });
  var y = document.getElementById("year");
  if (y) y.textContent = new Date().getFullYear();
})();
