/* 双向实时编辑：双击块原位编辑 + 全文 Markdown 抽屉 + 外部更改自动热刷新 */
(function () {
  "use strict";

  var SCROLL_STORAGE_KEY = "rb_live_scroll_" + window.location.pathname;
  var currentVersion = null;
  var activeEditor = null;
  var externalStale = false;
  var dockEl = null;
  var statusEl = null;
  var drawerEl = null;
  var drawerTextarea = null;
  var drawerSha = null;
  var drawerErrorEl = null;

  function restoreScrollPosition() {
    try {
      var saved = sessionStorage.getItem(SCROLL_STORAGE_KEY);
      if (saved !== null) {
        sessionStorage.removeItem(SCROLL_STORAGE_KEY);
        var y = parseInt(saved, 10);
        if (!isNaN(y) && y > 0) {
          window.scrollTo(0, y);
        }
      }
    } catch (_e) {}
  }

  function saveScrollAndReload() {
    try {
      sessionStorage.setItem(SCROLL_STORAGE_KEY, String(window.scrollY || 0));
    } catch (_e) {}
    window.location.reload();
  }

  function setDockStatus(text, kind) {
    if (!dockEl || !statusEl) return;
    statusEl.textContent = text;
    dockEl.classList.remove("is-stale", "is-error");
    if (kind === "stale") dockEl.classList.add("is-stale");
    if (kind === "error") dockEl.classList.add("is-error");
  }

  function autoResizeTextarea(ta) {
    ta.style.height = "auto";
    ta.style.height = Math.max(76, Math.min(460, ta.scrollHeight + 8)) + "px";
  }

  async function apiJson(url, options) {
    var resp = await fetch(url, Object.assign({ cache: "no-store" }, options || {}));
    var data = await resp.json().catch(function () { return {}; });
    if (!resp.ok) {
      var err = new Error(data.error || ("HTTP " + resp.status));
      err.status = resp.status;
      throw err;
    }
    return data;
  }

  function closeInlineEditor() {
    if (!activeEditor) return;
    var block = activeEditor.block;
    block.classList.remove("is-editing");
    block.innerHTML = activeEditor.originalHtml;
    activeEditor = null;
    if (externalStale) {
      setDockStatus("源文件已在外部更新，请点击刷新", "stale");
    } else {
      setDockStatus("双向同步 · 双击文字编辑", "ok");
    }
  }

  async function openInlineEditor(block) {
    if (activeEditor) {
      if (activeEditor.block === block) return;
      closeInlineEditor();
    }
    var startLine = parseInt(block.getAttribute("data-src-start") || "0", 10);
    var endLine = parseInt(block.getAttribute("data-src-end") || "0", 10);
    if (!startLine || !endLine) return;

    var originalHtml = block.innerHTML;
    setDockStatus("加载第 " + startLine + "–" + endLine + " 行...", "ok");

    var data;
    try {
      data = await apiJson("/__api/block?start=" + startLine + "&end=" + endLine);
    } catch (err) {
      setDockStatus("读取失败：" + err.message, "error");
      return;
    }

    var wrap = document.createElement("div");
    wrap.className = "live-inline-editor";

    var ta = document.createElement("textarea");
    ta.className = "live-inline-textarea";
    ta.value = data.markdown || "";

    var errLine = document.createElement("div");
    errLine.className = "live-inline-error";
    errLine.hidden = true;

    var bar = document.createElement("div");
    bar.className = "live-inline-bar";
    bar.innerHTML =
      "<span>L" + startLine + (endLine > startLine ? "–L" + endLine : "") +
      " · Ctrl+Enter 保存回写 Markdown · Esc 取消</span>";

    var actions = document.createElement("div");
    actions.className = "live-inline-actions";

    var btnCancel = document.createElement("button");
    btnCancel.type = "button";
    btnCancel.className = "live-btn";
    btnCancel.textContent = "取消";

    var btnSave = document.createElement("button");
    btnSave.type = "button";
    btnSave.className = "live-btn live-btn-primary";
    btnSave.textContent = "保存回写";

    actions.appendChild(btnCancel);
    actions.appendChild(btnSave);
    bar.appendChild(actions);
    wrap.appendChild(ta);
    wrap.appendChild(errLine);
    wrap.appendChild(bar);

    block.classList.add("is-editing");
    block.replaceChildren(wrap);
    activeEditor = {
      block: block,
      originalHtml: originalHtml,
      startLine: startLine,
      endLine: endLine,
      sha256: data.sha256,
    };

    autoResizeTextarea(ta);
    ta.focus();
    ta.setSelectionRange(ta.value.length, ta.value.length);
    setDockStatus("正在编辑 L" + startLine + "–L" + endLine + "（外部自动刷新已暂停）", "ok");

    async function doSave() {
      btnSave.disabled = true;
      errLine.hidden = true;
      try {
        await apiJson("/__api/patch_block", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            expected_sha256: activeEditor.sha256,
            start_line: startLine,
            end_line: endLine,
            markdown: ta.value,
          }),
        });
        activeEditor = null;
        saveScrollAndReload();
      } catch (err) {
        btnSave.disabled = false;
        errLine.textContent = err.message;
        errLine.hidden = false;
        setDockStatus("保存冲突或失败", "error");
      }
    }

    ta.addEventListener("input", function () { autoResizeTextarea(ta); });
    ta.addEventListener("keydown", function (ev) {
      if ((ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        ev.preventDefault();
        doSave();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        closeInlineEditor();
      }
    });
    btnCancel.addEventListener("click", closeInlineEditor);
    btnSave.addEventListener("click", doSave);
  }

  async function openSourceDrawer() {
    if (!drawerEl || !drawerTextarea) return;
    drawerErrorEl.hidden = true;
    try {
      var data = await apiJson("/__api/source");
      drawerSha = data.sha256;
      drawerTextarea.value = data.content || "";
      drawerEl.hidden = false;
      drawerTextarea.focus();
      setDockStatus("源码编辑中（Ctrl+S 保存）", "ok");
    } catch (err) {
      setDockStatus("打开源码失败：" + err.message, "error");
    }
  }

  async function saveSourceDrawer() {
    if (!drawerEl || !drawerTextarea || !drawerSha) return;
    drawerErrorEl.hidden = true;
    try {
      await apiJson("/__api/save_source", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          expected_sha256: drawerSha,
          content: drawerTextarea.value,
        }),
      });
      drawerEl.hidden = true;
      saveScrollAndReload();
    } catch (err) {
      drawerErrorEl.textContent = err.message;
      drawerErrorEl.hidden = false;
    }
  }

  async function exportOfflineBundle() {
    setDockStatus("正在导出离线 HTML...", "ok");
    try {
      var res = await apiJson("/__api/export_bundle", { method: "POST" });
      setDockStatus("已导出离线文件：" + (res.filename || "HTML"), "ok");
      window.setTimeout(function () {
        setDockStatus("双向同步 · 双击文字编辑", "ok");
      }, 3000);
    } catch (err) {
      setDockStatus("导出失败：" + err.message, "error");
    }
  }

  function buildDockAndDrawer() {
    dockEl = document.createElement("div");
    dockEl.className = "live-dock";
    dockEl.innerHTML =
      '<span class="live-dot" aria-hidden="true"></span>' +
      '<span class="live-status-text">双向同步 · 双击文字编辑</span>' +
      '<button type="button" class="live-btn" id="live-btn-source">源码</button>' +
      '<button type="button" class="live-btn" id="live-btn-export">导出离线 HTML</button>';
    document.body.appendChild(dockEl);
    statusEl = dockEl.querySelector(".live-status-text");

    drawerEl = document.createElement("aside");
    drawerEl.className = "live-drawer";
    drawerEl.hidden = true;
    drawerEl.innerHTML =
      '<div class="live-drawer-header">' +
      '  <span class="live-drawer-title">编辑 Markdown 源文件</span>' +
      '  <div class="live-inline-actions">' +
      '    <button type="button" class="live-btn live-btn-primary" id="live-drawer-save">保存 (Ctrl+S)</button>' +
      '    <button type="button" class="live-btn" id="live-drawer-close">关闭</button>' +
      '  </div>' +
      '</div>' +
      '<textarea class="live-drawer-textarea" id="live-drawer-textarea" spellcheck="false"></textarea>' +
      '<div class="live-drawer-footer">' +
      '  <span>唯一源文件回写；保存后自动重新构建 HTML</span>' +
      '  <span class="live-inline-error" id="live-drawer-error" hidden></span>' +
      '</div>';
    document.body.appendChild(drawerEl);

    drawerTextarea = drawerEl.querySelector("#live-drawer-textarea");
    drawerErrorEl = drawerEl.querySelector("#live-drawer-error");

    dockEl.querySelector("#live-btn-source").addEventListener("click", openSourceDrawer);
    dockEl.querySelector("#live-btn-export").addEventListener("click", exportOfflineBundle);
    drawerEl.querySelector("#live-drawer-save").addEventListener("click", saveSourceDrawer);
    drawerEl.querySelector("#live-drawer-close").addEventListener("click", function () {
      drawerEl.hidden = true;
      setDockStatus("双向同步 · 双击文字编辑", "ok");
    });
    drawerTextarea.addEventListener("keydown", function (ev) {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        saveSourceDrawer();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        drawerEl.hidden = true;
        setDockStatus("双向同步 · 双击文字编辑", "ok");
      }
    });

    statusEl.addEventListener("click", function () {
      if (externalStale) {
        saveScrollAndReload();
      }
    });
  }

  function bindDoubleClickEditing() {
    document.addEventListener("dblclick", function (ev) {
      if (ev.target && ev.target.closest(".live-inline-editor, .live-dock, .live-drawer, .chart-stage")) {
        return;
      }
      var block = ev.target && ev.target.closest ? ev.target.closest(".editable-block") : null;
      if (!block) return;
      ev.preventDefault();
      openInlineEditor(block);
    });
  }

  function startWatchPolling() {
    window.setInterval(function () {
      fetch("/__reload_version", { cache: "no-store" })
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (currentVersion === null) {
            currentVersion = data.version;
            return;
          }
          if (data.version !== currentVersion) {
            if (activeEditor || (drawerEl && !drawerEl.hidden)) {
              externalStale = true;
              setDockStatus("源文件已在外部更新（点此刷新）", "stale");
            } else {
              saveScrollAndReload();
            }
          }
        })
        .catch(function () {});
    }, 900);
  }

  function boot() {
    restoreScrollPosition();
    buildDockAndDrawer();
    bindDoubleClickEditing();
    startWatchPolling();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
