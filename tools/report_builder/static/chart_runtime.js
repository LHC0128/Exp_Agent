/* 契约二：统一交互图挂载、工具栏动作与尺寸观察。 */
(function () {
  "use strict";

  const states = new WeakMap();
  const clone = (value) => JSON.parse(JSON.stringify(value));

  function cardsIn(root) {
    const scope = root || document;
    const cards = Array.from(scope.querySelectorAll(".chart-card"));
    if (scope.matches && scope.matches(".chart-card") && !cards.includes(scope)) {
      cards.unshift(scope);
    }
    return cards;
  }

  function stagesIn(container) {
    const scope = container || document;
    const stages = Array.from(scope.querySelectorAll(".chart-stage"));
    if (scope.matches && scope.matches(".chart-stage") && !stages.includes(scope)) {
      stages.unshift(scope);
    }
    return stages;
  }

  function setButtons(card, disabled) {
    card.querySelectorAll(".chart-actions button").forEach((button) => {
      if (button.dataset.action === "toggle-static" && card.dataset.hasStatic === "false") {
        button.hidden = true;
        button.disabled = true;
        return;
      }
      button.disabled = disabled;
    });
  }

  function showError(card, stage, error) {
    card.dataset.chartStatus = "error";
    setButtons(card, true);
    const staticView = card.querySelector(".chart-static-view");
    if (staticView && card.dataset.hasStatic === "true") {
      stage.hidden = true;
      staticView.hidden = false;
      console.warn("[ReportCharts] 交互渲染失败，已回退静态图：", error);
      return;
    }
    const message = document.createElement("div");
    message.className = "chart-error";
    message.setAttribute("role", "alert");
    message.textContent = "图表加载失败：" + (error && error.message ? error.message : String(error));
    stage.replaceChildren(message);
    console.error("[ReportCharts]", error);
  }

  function scheduleResize(state) {
    if (state.resizeFrame !== null) {
      return;
    }
    state.resizeFrame = requestAnimationFrame(() => {
      state.resizeFrame = null;
      resizeState(state);
    });
  }

  function resizeState(state) {
    if (!state.ready || !state.stage.clientWidth || !state.stage.clientHeight) {
      return;
    }
    if (state.engine === "plotly" && window.Plotly) {
      const explicitHeight =
        state.plotlySpec &&
        state.plotlySpec.layout &&
        Number.isFinite(state.plotlySpec.layout.height)
          ? Number(state.plotlySpec.layout.height)
          : null;
      const isSlide = Boolean(state.card.closest(".slide"));
      const isFullscreen =
        document.fullscreenElement === state.card || state.card.classList.contains("is-fullscreen");
      if (explicitHeight && !isSlide && !isFullscreen) {
        state.stage.style.minHeight = explicitHeight + "px";
        window.Plotly.relayout(state.stage, {
          width: state.stage.clientWidth,
          height: explicitHeight,
        });
      } else {
        window.Plotly.Plots.resize(state.stage);
      }
    } else if (state.engine === "echarts" && state.chart) {
      state.chart.resize();
    }
  }

  function observeState(state) {
    state.observer = new ResizeObserver(() => scheduleResize(state));
    state.observer.observe(state.stage);
  }

  function syncStaticUI(state) {
    const staticView = state.card.querySelector(".chart-static-view");
    if (staticView) {
      staticView.hidden = !state.staticMode;
    }
    state.stage.hidden = state.staticMode;
    const button = state.card.querySelector('[data-action="toggle-static"]');
    if (button) {
      button.setAttribute("aria-pressed", String(state.staticMode));
      button.textContent = state.staticMode ? "查看交互图" : "切换静态图";
    }
  }

  function setStatic(state, enabled) {
    state.staticMode = Boolean(enabled);
    syncStaticUI(state);
    if (!state.staticMode) {
      scheduleResize(state);
    }
  }

  function syncFullscreenUI(state) {
    const active = document.fullscreenElement === state.card || state.card.classList.contains("is-fullscreen");
    const button = state.card.querySelector('[data-action="fullscreen"]');
    if (button) {
      button.textContent = active ? "退出全屏" : "全屏";
      button.setAttribute("aria-pressed", String(active));
    }
    document.body.classList.toggle("chart-lightbox-open", active);
    if (active) {
      scheduleResize(state);
    }
  }

  async function toggleFullscreen(state) {
    const card = state.card;
    if (document.fullscreenElement === card) {
      await document.exitFullscreen();
      return;
    }
    if (card.classList.contains("is-fullscreen")) {
      card.classList.remove("is-fullscreen");
      syncFullscreenUI(state);
      scheduleResize(state);
      return;
    }
    if (card.requestFullscreen) {
      try {
        await card.requestFullscreen();
        return;
      } catch (error) {
        if (error && error.name === "AbortError") {
          return;
        }
      }
    }
    card.classList.add("is-fullscreen");
    syncFullscreenUI(state);
  }

  function safeFilename(card) {
    const id = card.dataset.chartId || "report-chart";
    return id.replace(/[^a-zA-Z0-9._-]+/g, "-").replace(/^-+|-+$/g, "") || "report-chart";
  }

  function downloadUri(uri, filename) {
    const link = document.createElement("a");
    link.href = uri;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  async function downloadSvg(state) {
    const filename = safeFilename(state.card);
    if (state.engine === "plotly") {
      if (state.staticMode) {
        setStatic(state, false);
        scheduleResize(state);
      }
      await window.Plotly.downloadImage(state.stage, {
        format: "svg",
        filename,
        width: Math.max(state.stage.clientWidth, 320),
        height: Math.max(state.stage.clientHeight, 240),
      });
      return;
    }
    if (state.chart && typeof state.chart.getDataURL === "function") {
      const uri = state.chart.getDataURL({ type: "svg", pixelRatio: 2, backgroundColor: "#ffffff" });
      downloadUri(uri, filename + ".svg");
    }
  }

  async function resetChart(state) {
    if (state.engine === "plotly") {
      const spec = clone(state.plotlySpec);
      await window.Plotly.purge(state.stage);
      await window.Plotly.newPlot(state.stage, spec.data, spec.layout, spec.config);
    } else if (state.chart) {
      state.chart.setOption(clone(state.echartsOption), true);
    }
    setStatic(state, false);
    scheduleResize(state);
  }

  function bindToolbar(state) {
    const toolbar = state.card.querySelector(".chart-toolbar");
    if (!toolbar) {
      return;
    }
    toolbar.addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-action]");
      if (!button || button.disabled || !toolbar.contains(button)) {
        return;
      }
      const action = button.dataset.action;
      try {
        if (action === "reset") {
          await resetChart(state);
        } else if (action === "toggle-static") {
          setStatic(state, !state.staticMode);
        } else if (action === "fullscreen") {
          await toggleFullscreen(state);
        } else if (action === "download-svg") {
          await downloadSvg(state);
        }
      } catch (error) {
        showError(state.card, state.stage, error);
      }
    });
  }

  function parsePayload(card) {
    const script = card.querySelector('script.chart-payload[type="application/json"]');
    if (!script) {
      throw new Error("缺少 chart-payload JSON 脚本");
    }
    const payload = JSON.parse(script.textContent);
    const engine = payload.engine || card.dataset.chartEngine || (payload.echarts ? "echarts" : "plotly");
    if (engine === "plotly") {
      const spec = payload.plotly || (Array.isArray(payload.data) && payload.layout ? payload : null);
      if (!spec || !Array.isArray(spec.data) || !spec.layout || typeof spec.layout !== "object") {
        throw new Error("Plotly 载荷缺少 data 列表或 layout 对象");
      }
      return { engine, spec };
    }
    if (engine === "echarts") {
      const option = payload.echarts && payload.echarts.option;
      if (!option || typeof option !== "object") {
        throw new Error("ECharts 载荷缺少 echarts.option 对象");
      }
      return { engine, option };
    }
    throw new Error("不支持的图表引擎：" + engine);
  }

  async function initCard(card) {
    const existing = states.get(card);
    if (existing) {
      return existing.promise;
    }
    const stage = card.querySelector(".chart-stage");
    if (!stage) {
      throw new Error("图表卡片缺少 .chart-stage");
    }
    const state = {
      card,
      stage,
      engine: "plotly",
      ready: false,
      staticMode: false,
      observer: null,
      resizeFrame: null,
      chart: null,
      plotlySpec: null,
      echartsOption: null,
      promise: null,
    };
    states.set(card, state);
    card.dataset.chartStatus = "loading";
    setButtons(card, true);
    bindToolbar(state);

    state.promise = (async () => {
      try {
        const payload = parsePayload(card);
        state.engine = payload.engine;
        card.dataset.chartEngine = payload.engine;
        if (payload.engine === "plotly") {
          if (!window.Plotly || typeof window.Plotly.newPlot !== "function") {
            throw new Error("未找到 Plotly 运行时");
          }
          const defaultConfig = {
            responsive: true,
            displaylogo: false,
            displayModeBar: "hover",
            modeBarButtonsToRemove: [
              "select2d",
              "lasso2d",
              "autoScale2d",
              "toggleSpikelines",
              "zoomIn2d",
              "zoomOut2d",
            ],
          };
          const config = Object.assign(defaultConfig, payload.spec.config || {});
          state.plotlySpec = {
            data: clone(payload.spec.data),
            layout: clone(payload.spec.layout),
            config: clone(config),
          };
          if (
            !state.card.closest(".slide") &&
            Number.isFinite(state.plotlySpec.layout.height)
          ) {
            state.stage.style.minHeight = Number(state.plotlySpec.layout.height) + "px";
          }
          await window.Plotly.newPlot(
            state.stage,
            clone(state.plotlySpec.data),
            clone(state.plotlySpec.layout),
            clone(state.plotlySpec.config),
          );
        } else {
          if (!window.echarts || typeof window.echarts.init !== "function") {
            throw new Error("未找到 ECharts 运行时");
          }
          state.echartsOption = clone(payload.option);
          state.chart = window.echarts.init(state.stage, null, { renderer: "svg" });
          state.chart.setOption(state.echartsOption);
        }
        state.ready = true;
        card.dataset.chartStatus = "ready";
        setButtons(card, false);
        syncStaticUI(state);
        syncFullscreenUI(state);
        observeState(state);
        resizeState(state);
      } catch (error) {
        showError(card, stage, error);
        throw error;
      }
    })();
    return state.promise;
  }

  function initAll(root = document) {
    const pending = cardsIn(root).map((card) => {
      try {
        return initCard(card);
      } catch (error) {
        showError(card, card.querySelector(".chart-stage") || card, error);
        return Promise.reject(error);
      }
    });
    return Promise.all(pending);
  }

  function resizeIn(container) {
    const statesToResize = stagesIn(container)
      .map((stage) => stage.closest(".chart-card"))
      .filter(Boolean)
      .map((card) => states.get(card))
      .filter(Boolean);
    statesToResize.forEach(scheduleResize);
  }

  document.addEventListener("fullscreenchange", () => {
    cardsIn(document).forEach((card) => {
      const state = states.get(card);
      if (state) {
        syncFullscreenUI(state);
      }
    });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    cardsIn(document).forEach((card) => {
      const state = states.get(card);
      if (state && card.classList.contains("is-fullscreen")) {
        card.classList.remove("is-fullscreen");
        syncFullscreenUI(state);
        scheduleResize(state);
      }
    });
  });

  window.ReportCharts = { initAll, resizeIn };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => initAll(document), { once: true });
  } else {
    initAll(document);
  }
})();
