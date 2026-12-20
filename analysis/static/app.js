/* PyRepoInsight F07 操作台前端：本地 SVG 图表与任务状态轮询（无外链、无第三方依赖）。 */
(function (global) {
  "use strict";

  var PALETTE = ["#006951", "#3a8d75", "#7fb8a6", "#8e4911", "#526467", "#9b2c2c"];

  function el(tag, attrs, children) {
    var node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    (children || []).forEach(function (c) { node.appendChild(c); });
    return node;
  }

  function textNode(value, attrs) {
    var t = document.createElementNS("http://www.w3.org/2000/svg", "text");
    Object.keys(attrs || {}).forEach(function (k) { t.setAttribute(k, attrs[k]); });
    t.textContent = value;
    return t;
  }

  /** 单序列柱状图：items = [{label, value, note?}]；value 为 null 显示断线/缺失。 */
  function drawBarChart(container, items, opts) {
    opts = opts || {};
    var width = opts.width || 640;
    var rowH = opts.rowH || 26;
    var padL = opts.padL || 120;
    var padR = opts.padR || 56;
    var padT = 10;
    var height = padT + Math.max(items.length, 1) * rowH + 10;
    var svg = el("svg", { class: "chart", viewBox: "0 0 " + width + " " + height, role: "img" });

    var max = 0;
    items.forEach(function (it) {
      if (typeof it.value === "number" && it.value > max) max = it.value;
    });
    if (max === 0) max = 1;
    var plotW = width - padL - padR;

    items.forEach(function (it, i) {
      var y = padT + i * rowH;
      svg.appendChild(textNode(it.label, { x: padL - 8, y: y + rowH / 2 + 4, "text-anchor": "end", "font-size": 12, fill: "#526467" }));
      if (it.value === null || it.value === undefined) {
        svg.appendChild(textNode("— 未就绪", { x: padL, y: y + rowH / 2 + 4, "font-size": 12, fill: "#8e4911" }));
        return;
      }
      var barW = Math.round(plotW * (it.value / max));
      svg.appendChild(el("rect", { x: padL, y: y + 5, width: Math.max(barW, 1), height: rowH - 10, rx: 4, fill: PALETTE[i % PALETTE.length] }));
      svg.appendChild(textNode(String(it.value), { x: padL + barW + 6, y: y + rowH / 2 + 4, "font-size": 12, fill: "#193335" }));
    });

    container.innerHTML = "";
    container.appendChild(svg);
  }

  /** 月度趋势：data = [{month, commits, added, deleted, coverage}]。 */
  function drawMonthTrend(container, data) {
    if (!data || !data.length) { container.innerHTML = '<div class="empty">暂无历史月份数据</div>'; return; }
    var width = 640, height = 220;
    var padL = 34, padR = 12, padT = 16, padB = 28;
    var svg = el("svg", { class: "chart", viewBox: "0 0 " + width + " " + height, role: "img" });
    var plotW = width - padL - padR;
    var plotH = height - padT - padB;
    var max = 1;
    data.forEach(function (d) {
      ["commits", "added", "deleted"].forEach(function (k) {
        if (typeof d[k] === "number" && d[k] > max) max = d[k];
      });
    });
    var band = plotW / data.length;
    var barW = Math.max(6, band / 4 - 4);

    // 基线
    svg.appendChild(el("line", { x1: padL, y1: padT + plotH, x2: width - padR, y2: padT + plotH, stroke: "#dae1dc" }));

    data.forEach(function (d, i) {
      var x = padL + i * band + band / 2;
      var commits = d.commits === null ? 0 : d.commits;
      var h = function (v) { return Math.round(plotH * (v / max)); };
      svg.appendChild(el("rect", { x: x - barW - 2, y: padT + plotH - h(commits), width: barW, height: h(commits), rx: 3, fill: PALETTE[0] }));
      svg.appendChild(el("rect", { x: x - 2, y: padT + plotH - h(d.added || 0), width: barW, height: h(d.added || 0), rx: 3, fill: PALETTE[1] }));
      svg.appendChild(el("rect", { x: x + barW + 2, y: padT + plotH - h(d.deleted || 0), width: barW, height: h(d.deleted || 0), rx: 3, fill: PALETTE[5] }));
      svg.appendChild(textNode(d.month, { x: x, y: height - 8, "text-anchor": "middle", "font-size": 11, fill: "#526467" }));
      if (d.coverage && d.coverage !== "COMPLETE") {
        svg.appendChild(textNode("△", { x: x + band / 2 - 6, y: padT + 8, "font-size": 12, fill: "#8e4911" }));
      }
    });

    var legend = document.createElement("div");
    legend.className = "legend";
    legend.innerHTML =
      '<span><i class="dot" style="background:' + PALETTE[0] + '"></i>提交</span>' +
      '<span><i class="dot" style="background:' + PALETTE[1] + '"></i>新增行</span>' +
      '<span><i class="dot" style="background:' + PALETTE[5] + '"></i>删除行</span>';
    container.innerHTML = "";
    container.appendChild(svg);
    container.appendChild(legend);
  }

  var TERMINAL = { SUCCESS: 1, FAILED: 1, PARTIAL: 1, INTERRUPTED: 1 };

  // 阶段中文标签；未知阶段（含 F08 后续新增）回退显示原名，不报错。
  var STAGE_LABELS = {
    QUEUED: "排队中", PREPARE: "准备", COLLECT: "采集", EVIDENCE: "证据提取",
    FREEZE: "冻结结果", TRACE: "追踪关联", CHANGES: "变更分析", REPORT: "研究报告",
    STAGE_SNAPSHOT: "暂存快照", HISTORY: "历史生成", VALIDATE: "一致性校验",
    PUBLISH: "发布回执", EXPORT: "产物导出", DONE: "完成"
  };
  function stageLabel(stage) { return STAGE_LABELS[stage] || stage || "—"; }

  /** 任务状态轮询：data-job-status-url 指向只读 JSON 端点；终态停止。 */
  function pollStatus(root) {
    var url = root.getAttribute("data-job-status-url");
    if (!url) return;
    var stateEl = root.querySelector("[data-field=state]");
    var stageEl = root.querySelector("[data-field=stage]");
    var progressEl = root.querySelector("[data-field=progress]");
    var errorEl = root.querySelector("[data-field=error]");
    var timer = null;
    var stopped = false;

    function render(job) {
      if (stateEl) stateEl.textContent = job.state || "—";
      if (stageEl) stageEl.textContent = stageLabel(job.stage);
      if (progressEl) {
        var p = job.progress;
        if (p && p.total) {
          progressEl.innerHTML = '<div class="progress"><span style="width:' + Math.min(100, p.percent || 0) + '%"></span></div>' +
            '<span class="form-hint">' + p.done + ' / ' + p.total + '（' + (p.percent || 0) + '%）</span>';
        } else {
          progressEl.innerHTML = '<span class="form-hint">进度未知：仅显示阶段与已处理数</span>';
        }
      }
      if (errorEl) {
        if (job.error && job.error.message) {
          errorEl.innerHTML = '<div class="form-error">' + (job.error.code ? "[" + job.error.code + "] " : "") + job.error.message + "</div>";
        } else {
          errorEl.innerHTML = "";
        }
      }
      if (TERMINAL[job.state]) { stopped = true; if (timer) clearInterval(timer); }
    }

    function tick() {
      if (stopped) return;
      fetch(url, { headers: { "Accept": "application/json" } })
        .then(function (r) { return r.json(); })
        .then(function (env) {
          if (env.error) {
            if (errorEl) errorEl.innerHTML = '<div class="form-error">[' + env.error.code + "] " + env.error.message + "</div>";
            return;
          }
          render(env.data);
        })
        .catch(function () {
          if (errorEl) errorEl.innerHTML = '<div class="form-error">网络故障，正在后台重试连接…</div>';
        });
    }

    tick();
    timer = setInterval(tick, 3000);
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-job-status-url]").forEach(pollStatus);
    document.querySelectorAll("[data-field=stage]").forEach(function (el) {
      el.textContent = stageLabel(el.textContent.trim());
    });
    document.querySelectorAll("[data-field=stage-step]").forEach(function (el) {
      el.textContent = stageLabel(el.textContent.trim());
    });
  });

  global.App = { drawBarChart: drawBarChart, drawMonthTrend: drawMonthTrend };
})(window);
