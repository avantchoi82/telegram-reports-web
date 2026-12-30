(function () {
  var btn = document.getElementById("menuBtn");
  var sidebar = document.getElementById("sidebar");
  if (btn && sidebar) {
    btn.addEventListener("click", function () { sidebar.classList.toggle("open"); });
    sidebar.addEventListener("click", function (e) {
      if (e.target.closest("a") && window.innerWidth <= 900) sidebar.classList.remove("open");
    });
    document.addEventListener("click", function (e) {
      if (window.innerWidth <= 900 && sidebar.classList.contains("open") &&
          !sidebar.contains(e.target) && !btn.contains(e.target)) {
        sidebar.classList.remove("open");
      }
    });
  }
  // active nav: current page file (+hash section when present)
  var page = location.pathname.split("/").pop() || "index.html";
  var hash = location.hash || "";
  document.querySelectorAll(".sidebar nav a").forEach(function (a) {
    var href = a.getAttribute("href") || "";
    var file = href.split("#")[0];
    var aHash = href.includes("#") ? "#" + href.split("#")[1] : "";
    if (file === page && (aHash === "" || aHash === hash)) a.classList.add("active");
  });
  window.addEventListener("hashchange", function () {
    var h = location.hash || "";
    document.querySelectorAll(".sidebar nav a").forEach(function (a) {
      var href = a.getAttribute("href") || "";
      if (href.split("#")[0] === page && href.includes("#")) {
        a.classList.toggle("active", ("#" + href.split("#")[1]) === h);
      }
    });
  });
})();
