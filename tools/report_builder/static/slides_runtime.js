/* 16:9 组会演示键盘导航、总览模式、备注面板与交互图表重绘控制 */

(function () {
  "use strict";

  function initSlideDeck() {
    var shell = document.getElementById("deck-shell");
    if (!shell) return;

    var slides = Array.prototype.slice.call(shell.querySelectorAll(".slide"));
    if (!slides.length) return;

    var counterEl = document.getElementById("deck-counter");
    var progressEl = document.getElementById("deck-progress-bar");
    var notesDrawer = document.getElementById("notes-drawer");
    var notesBody = document.getElementById("notes-drawer-body");

    var btnPrev = document.getElementById("btn-prev");
    var btnNext = document.getElementById("btn-next");
    var btnOverview = document.getElementById("btn-overview");
    var btnNotes = document.getElementById("btn-notes");
    var btnFullscreen = document.getElementById("btn-fullscreen");
    var btnPrint = document.getElementById("btn-print");

    var currentIndex = 0;

    function parseHashIndex() {
      var m = /^#slide-(\d+)$/.exec(window.location.hash || "");
      if (!m) return 0;
      var idx = parseInt(m[1], 10) - 1;
      if (isNaN(idx)) return 0;
      return Math.max(0, Math.min(slides.length - 1, idx));
    }

    function updateNotesFor(slide) {
      if (!notesBody) return;
      var aside = slide.querySelector(".slide-notes");
      notesBody.innerHTML = aside && aside.innerHTML.trim()
        ? aside.innerHTML
        : "<em>本页无演讲者备注。</em>";
    }

    function resizeChartsIn(slide) {
      if (window.ReportCharts && typeof window.ReportCharts.resizeIn === "function") {
        window.requestAnimationFrame(function () {
          window.ReportCharts.resizeIn(slide);
          window.setTimeout(function () {
            window.ReportCharts.resizeIn(slide);
          }, 60);
        });
      }
    }

    function showSlide(nextIndex, skipHash) {
      var clamped = Math.max(0, Math.min(slides.length - 1, nextIndex));
      currentIndex = clamped;

      slides.forEach(function (slide, idx) {
        if (idx === clamped) {
          slide.classList.add("is-active");
        } else {
          slide.classList.remove("is-active");
        }
      });

      var pageNo = clamped + 1;
      if (counterEl) {
        counterEl.textContent = pageNo + " / " + slides.length;
      }
      if (progressEl) {
        progressEl.style.width = ((pageNo / slides.length) * 100).toFixed(2) + "%";
      }
      updateNotesFor(slides[clamped]);

      if (!skipHash && window.history && window.history.replaceState) {
        window.history.replaceState(null, "", "#slide-" + pageNo);
      }

      resizeChartsIn(slides[clamped]);
    }

    function toggleOverview(forceState) {
      var next = typeof forceState === "boolean"
        ? forceState
        : !shell.classList.contains("is-overview");
      shell.classList.toggle("is-overview", next);
      if (next && window.ReportCharts && typeof window.ReportCharts.resizeIn === "function") {
        window.requestAnimationFrame(function () {
          window.ReportCharts.resizeIn(shell);
        });
      } else {
        resizeChartsIn(slides[currentIndex]);
      }
    }

    function toggleNotes() {
      if (!notesDrawer) return;
      notesDrawer.hidden = !notesDrawer.hidden;
      resizeChartsIn(slides[currentIndex]);
    }

    function toggleFullscreen() {
      if (!document.fullscreenElement) {
        if (shell.requestFullscreen) {
          shell.requestFullscreen().catch(function () {});
        }
      } else if (document.exitFullscreen) {
        document.exitFullscreen().catch(function () {});
      }
    }

    if (btnPrev) btnPrev.addEventListener("click", function () { showSlide(currentIndex - 1); });
    if (btnNext) btnNext.addEventListener("click", function () { showSlide(currentIndex + 1); });
    if (btnOverview) btnOverview.addEventListener("click", function () { toggleOverview(); });
    if (btnNotes) btnNotes.addEventListener("click", function () { toggleNotes(); });
    if (btnFullscreen) btnFullscreen.addEventListener("click", toggleFullscreen);
    if (btnPrint) btnPrint.addEventListener("click", function () { window.print(); });

    slides.forEach(function (slide, idx) {
      slide.addEventListener("click", function () {
        if (shell.classList.contains("is-overview")) {
          toggleOverview(false);
          showSlide(idx);
        }
      });
    });

    document.addEventListener("keydown", function (ev) {
      var tag = ev.target && ev.target.tagName ? ev.target.tagName.toUpperCase() : "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
        return;
      }
      if (document.querySelector(".chart-card.is-fullscreen")) {
        return;
      }

      if (ev.key === "ArrowRight" || ev.key === "PageDown" || ev.key === " ") {
        ev.preventDefault();
        showSlide(currentIndex + 1);
      } else if (ev.key === "ArrowLeft" || ev.key === "PageUp") {
        ev.preventDefault();
        showSlide(currentIndex - 1);
      } else if (ev.key === "Home") {
        ev.preventDefault();
        showSlide(0);
      } else if (ev.key === "End") {
        ev.preventDefault();
        showSlide(slides.length - 1);
      } else if (ev.key === "o" || ev.key === "O") {
        ev.preventDefault();
        toggleOverview();
      } else if (ev.key === "n" || ev.key === "N") {
        ev.preventDefault();
        toggleNotes();
      } else if (ev.key === "f" || ev.key === "F") {
        ev.preventDefault();
        toggleFullscreen();
      } else if (ev.key === "Escape" && shell.classList.contains("is-overview")) {
        ev.preventDefault();
        toggleOverview(false);
      }
    });

    window.addEventListener("hashchange", function () {
      showSlide(parseHashIndex(), true);
    });

    showSlide(parseHashIndex(), true);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSlideDeck);
  } else {
    initSlideDeck();
  }
})();
