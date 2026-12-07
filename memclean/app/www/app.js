(function () {
  "use strict";

  /* 面板可能挂在 /app/memclean 或带结尾斜杠，统一算出接口前缀 */
  var base = (function () {
    var path = window.location.pathname || "/";
    path = path.replace(/\/index\.html$/i, "");
    return path.replace(/\/+$/, "");
  })();

  var R = 52;
  var CIRC = 2 * Math.PI * R;

  var state = {
    data: null,
    dirty: false,
    busy: false,
    logLoaded: false
  };

  var TRIGGER_TEXT = { schedule: "定时", manual: "手动", startup: "启动" };
  var STATUS_TEXT = { ok: "成功", skipped: "跳过", error: "失败" };

  function $(id) { return document.getElementById(id); }

  function pad2(n) { return n < 10 ? "0" + n : String(n); }

  function fmtKB(kb, digits) {
    if (kb === null || kb === undefined || isNaN(kb)) { return "—"; }
    var value = Number(kb);
    if (value <= 0) { return "0"; }
    if (value >= 1024 * 1024) { return (value / 1024 / 1024).toFixed(digits === undefined ? 2 : digits) + " GB"; }
    if (value >= 1024) { return (value / 1024).toFixed(0) + " MB"; }
    return Math.round(value) + " KB";
  }

  function fmtTime(ms, withDate) {
    if (!ms) { return "—"; }
    var d = new Date(ms);
    var time = pad2(d.getHours()) + ":" + pad2(d.getMinutes()) + ":" + pad2(d.getSeconds());
    if (!withDate) { return time; }
    return (d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " + time;
  }

  /* 计划类时间只显示到分钟 */
  function fmtMinute(ms) {
    if (!ms) { return "—"; }
    var d = new Date(ms);
    return (d.getMonth() + 1) + "-" + pad2(d.getDate()) + " " + pad2(d.getHours()) + ":" + pad2(d.getMinutes());
  }

  function fmtInterval(minutes) {
    if (minutes % 1440 === 0) { return (minutes / 1440) + " 天"; }
    if (minutes % 60 === 0) { return (minutes / 60) + " 小时"; }
    return minutes + " 分钟";
  }

  function humanDuration(seconds) {
    if (seconds <= 0) { return "即将执行"; }
    var days = Math.floor(seconds / 86400);
    var hours = Math.floor((seconds % 86400) / 3600);
    var minutes = Math.floor((seconds % 3600) / 60);
    var parts = [];
    if (days > 0) { parts.push(days + " 天"); }
    if (hours > 0) { parts.push(hours + " 小时"); }
    if (days === 0 && minutes > 0) { parts.push(minutes + " 分钟"); }
    if (!parts.length) { return "不到 1 分钟"; }
    return parts.join(" ");
  }

  function toast(message, kind) {
    var box = $("toasts");
    var el = document.createElement("div");
    el.className = "toast" + (kind ? " " + kind : "");
    el.textContent = message;
    box.appendChild(el);
    setTimeout(function () {
      el.style.opacity = "0";
      el.style.transition = "opacity .2s ease";
      setTimeout(function () { el.remove(); }, 220);
    }, 4200);
  }

  function api(path, options) {
    var opts = options || {};
    var headers = { "Accept": "application/json" };
    if (opts.body) { headers["Content-Type"] = "application/json"; }
    return fetch(base + path, {
      method: opts.method || "GET",
      headers: headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (res) {
      return res.text().then(function (text) {
        var data = {};
        try { data = text ? JSON.parse(text) : {}; } catch (e) { data = {}; }
        if (!res.ok) {
          var err = new Error(data.message || ("请求失败（HTTP " + res.status + "）"));
          err.status = res.status;
          throw err;
        }
        return data;
      });
    });
  }

  /* ----------------------------- 渲染 ----------------------------- */

  function render(data) {
    var app = data.app || {};
    var cfg = data.config || {};
    var mem = data.mem;

    $("version").textContent = "v" + (app.version || "1.0.0");

    var runState = $("runState");
    runState.className = "pill";
    runState.innerHTML = '<i class="dot"></i><span>运行中</span>';

    $("planState").textContent = cfg.enabled ? "已开启" : "已暂停";

    if (app.dryRun) {
      var banner = $("banner");
      banner.hidden = false;
      banner.textContent = "当前为模拟模式（MC_DRY_RUN=1）：只记录过程，不会真正写入内核参数。";
    }

    renderMem(mem, data.memError);
    renderPlan(data);
    renderReboot(data);
    renderHistory(data.history || []);
    fillConfig(cfg);
    renderPermission(data.user || {});

    $("footMeta").textContent = "服务 PID " + (app.pid || "—") +
      " · Python " + (app.python || "—") +
      " · 网关前缀 " + (app.prefix || "/app/memclean") +
      " · 已运行 " + Math.floor((app.uptimeSec || 0) / 60) + " 分钟";
  }

  function renderMem(mem, error) {
    if (!mem || error) {
      $("usedPct").textContent = "—";
      $("memTotal").textContent = error ? "读取失败" : "总内存 —";
      $("appUsed").textContent = "—";
      $("cacheUsed").textContent = "—";
      $("freeMem").textContent = "—";
      return;
    }

    var total = mem.totalKB || 1;
    var usedPct = mem.usedPct || 0;
    var appPct = mem.realUsedPct || 0;
    var cachePct = Math.max(0, usedPct - appPct);

    $("usedPct").textContent = usedPct.toFixed(1) + "%";
    $("memTotal").textContent = "总内存 " + fmtKB(mem.totalKB, 1);
    $("appUsed").textContent = fmtKB(mem.realUsedKB, 2);
    $("cacheUsed").textContent = fmtKB(mem.cacheKB, 2);
    $("freeMem").textContent = fmtKB(mem.freeKB, 2);

    setArc($("arcApp"), 0, appPct / 100);
    setArc($("arcCache"), appPct / 100, cachePct / 100);

    var swapRow = $("swapRow");
    if (mem.swapUsedKB > 0) {
      swapRow.hidden = false;
      $("swapUsed").textContent = fmtKB(mem.swapUsedKB, 2) + " / " + fmtKB(mem.swapTotalKB, 1);
    } else {
      swapRow.hidden = true;
    }
  }

  function setArc(el, startFrac, lenFrac) {
    var start = Math.max(0, Math.min(1, startFrac)) * CIRC;
    var len = Math.max(0, Math.min(1, lenFrac)) * CIRC;
    el.setAttribute("stroke-dasharray", len.toFixed(2) + " " + (CIRC - len).toFixed(2));
    el.setAttribute("stroke-dashoffset", (-start).toFixed(2));
  }

  function renderPlan(data) {
    var sched = data.schedule || {};
    var cfg = data.config || {};
    state.nextRunTs = sched.enabled ? sched.nextRunTs : null;
    $("nextAt").textContent = sched.enabled
      ? (sched.nextRunTs ? "预计 " + fmtMinute(sched.nextRunTs) + " · 间隔 " + fmtInterval(cfg.intervalMinutes || 60) : "等待计划")
      : "自动清理已暂停";

    var last = sched.lastEntry;
    var lastText = $("lastText");
    if (!last) {
      lastText.textContent = "暂无清理记录";
    } else {
      var status = last.status === "ok" ? "成功" : (last.status === "skipped" ? "跳过" : "失败");
      lastText.textContent = fmtTime(last.ts * 1000, true) + " · " + status + " · " + (last.message || "");
    }
    tickCountdown();
  }

  function tickCountdown() {
    var el = $("countdown");
    if (!state.data) { return; }
    var cfg = state.data.config || {};
    if (!cfg.enabled) {
      el.textContent = "—";
    } else if (!state.nextRunTs) {
      el.textContent = "—";
    } else {
      var diff = Math.round((state.nextRunTs - Date.now()) / 1000);
      if (diff <= 0) {
        el.textContent = "即将执行";
      } else {
        var h = Math.floor(diff / 3600);
        var m = Math.floor((diff % 3600) / 60);
        var s = diff % 60;
        el.textContent = pad2(h) + ":" + pad2(m) + ":" + pad2(s);
      }
    }
    updateRebootCountdown();
  }

  function renderReboot(data) {
    var rb = data.reboot || {};
    var cfg = data.config || {};
    var enabled = !!cfg.rebootEnabled;

    var stateEl = $("rebootState");
    stateEl.textContent = enabled ? "已开启" : "已关闭";
    stateEl.className = "pill " + (enabled ? "soft" : "off");
    $("rebootHint").textContent = enabled
      ? "每天 " + (cfg.rebootStart || "03:00") + " ~ " + (cfg.rebootEnd || "05:00")
      : "当前关闭";

    var last = rb.last;
    $("rebootLast").textContent = last
      ? fmtTime(last.ts * 1000, true) + " · " +
        (last.status === "ok" ? "已重启" : last.status === "skipped" ? "已跳过" : "失败") +
        (last.message ? " · " + last.message : "")
      : "暂无重启记录";

    $("rebootNext").textContent = (enabled && rb.nextTs) ? fmtMinute(rb.nextTs) : "—";
    updateRebootCountdown();
  }

  function updateRebootCountdown() {
    var el = $("rebootCountdown");
    if (!el) { return; }
    var rb = (state.data && state.data.reboot) || {};
    if (!rb.enabled || !rb.nextTs) {
      el.textContent = "";
      return;
    }
    var diff = Math.round((rb.nextTs - Date.now()) / 1000);
    var text = humanDuration(diff);
    el.textContent = (text === "即将执行" || text === "不到 1 分钟") ? text : "约 " + text + "后";
  }

  function statusTag(status) {
    var span = document.createElement("span");
    span.className = "tag " + (status === "ok" ? "ok" : status === "skipped" ? "skip" : "err");
    span.textContent = STATUS_TEXT[status] || status || "—";
    return span;
  }

  function cell(text, className) {
    var td = document.createElement("td");
    if (className) { td.className = className; }
    td.textContent = text;
    return td;
  }

  /* 表格里已经有“占用”列，说明列去掉重复的占比描述 */
  function shortMessage(message) {
    if (!message) { return ""; }
    return message.replace(/（占用[^）]*）/, "");
  }

  function renderHistory(list) {
    var body = $("historyBody");
    body.textContent = "";

    if (!list.length) {
      var tr = document.createElement("tr");
      tr.className = "empty";
      var td = document.createElement("td");
      td.colSpan = 6;
      td.textContent = "暂无记录，等待第一次清理";
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }

    list.forEach(function (entry) {
      var row = document.createElement("tr");
      row.appendChild(cell(fmtTime(entry.ts * 1000, true)));

      var trigger = document.createElement("td");
      var tag = document.createElement("span");
      tag.className = "tag";
      tag.textContent = TRIGGER_TEXT[entry.trigger] || entry.trigger || "—";
      trigger.appendChild(tag);
      row.appendChild(trigger);

      var status = document.createElement("td");
      status.appendChild(statusTag(entry.status));
      row.appendChild(status);

      var usage = "—";
      if (entry.before) {
        usage = entry.before.usedPct.toFixed(1) + "%";
        if (entry.after) { usage += " → " + entry.after.usedPct.toFixed(1) + "%"; }
      }
      row.appendChild(cell(usage, "num-col"));
      row.appendChild(cell(entry.freedKB ? fmtKB(entry.freedKB, 1) : "—", "num-col"));
      row.appendChild(cell(shortMessage(entry.message), "cell-note"));

      body.appendChild(row);
    });
  }

  function fillConfig(cfg) {
    if (state.dirty) { return; }
    $("cfgEnabled").checked = !!cfg.enabled;
    $("cfgInterval").value = cfg.intervalMinutes;
    $("cfgThreshold").value = cfg.threshold;
    $("cfgMode").value = cfg.mode;
    $("cfgLevel").value = String(cfg.level);
    $("cfgCompact").checked = !!cfg.compact;
    $("cfgSwap").checked = !!cfg.cleanSwap;
    $("cfgRunOnStart").checked = !!cfg.runOnStart;
    $("cfgReboot").checked = !!cfg.rebootEnabled;
    $("cfgRebootStart").value = cfg.rebootStart || "03:00";
    $("cfgRebootEnd").value = cfg.rebootEnd || "05:00";
    $("thresholdText").textContent = cfg.threshold + "%";
  }

  function renderPermission(user) {
    var admin = user.isAdmin !== false;
    var controls = $("settings").querySelectorAll("input, select, button");
    Array.prototype.forEach.call(controls, function (el) {
      el.disabled = !admin;
    });
    ["cfgReboot", "cfgRebootStart", "cfgRebootEnd", "btnSaveReboot"].forEach(function (id) {
      if ($(id)) { $(id).disabled = !admin; }
    });
    $("btnClean").disabled = !admin;
    $("adminHint").textContent = admin ? "" : "当前账号不是管理员，仅可查看";
  }

  /* ----------------------------- 交互 ----------------------------- */

  function markDirty() {
    state.dirty = true;
    $("saveHint").textContent = "有未保存的修改";
  }

  function cleanNow() {
    if (state.busy) { return; }
    var btn = $("btnClean");
    state.busy = true;
    btn.disabled = true;
    btn.innerHTML = '<span class="spin"></span> 清理中…';

    api("/api/clean", { method: "POST", body: {} })
      .then(function (res) {
        var entry = res.entry || {};
        if (entry.status === "ok") {
          toast(res.message || "清理完成", "ok");
        } else if (entry.status === "skipped") {
          toast(res.message || "本次跳过", "");
        } else {
          toast(res.message || "清理失败", "err");
        }
      })
      .catch(function (err) {
        toast(err.message || "清理失败", "err");
      })
      .then(function () {
        state.busy = false;
        btn.disabled = false;
        btn.textContent = "立即清理";
        loadStatus({ quiet: true });
      });
  }

  function saveSettings(event) {
    if (event) { event.preventDefault(); }

    var interval = parseInt($("cfgInterval").value, 10);
    if (isNaN(interval) || interval < 5 || interval > 10080) {
      toast("清理间隔需要填写 5 ~ 10080 之间的整数", "err");
      return;
    }

    var payload = {
      config: {
        enabled: $("cfgEnabled").checked,
        intervalMinutes: interval,
        mode: $("cfgMode").value,
        threshold: parseInt($("cfgThreshold").value, 10),
        level: parseInt($("cfgLevel").value, 10),
        compact: $("cfgCompact").checked,
        cleanSwap: $("cfgSwap").checked,
        runOnStart: $("cfgRunOnStart").checked,
        rebootEnabled: $("cfgReboot").checked,
        rebootStart: $("cfgRebootStart").value || "03:00",
        rebootEnd: $("cfgRebootEnd").value || "05:00"
      }
    };

    var btn = $("btnSave");
    btn.disabled = true;
    api("/api/config", { method: "POST", body: payload })
      .then(function (res) {
        state.dirty = false;
        $("saveHint").textContent = "已保存";
        fillConfig(res.config || payload.config);
        if (res.warnings && res.warnings.length) {
          toast(res.warnings.join("；"), "");
        } else {
          toast("设置已保存", "ok");
        }
        loadStatus({ quiet: true });
      })
      .catch(function (err) {
        toast(err.message || "保存失败", "err");
      })
      .then(function () {
        btn.disabled = false;
      });
  }

  function loadLog() {
    var box = $("logText");
    box.textContent = "加载中…";
    fetch(base + "/api/log?lines=300", { cache: "no-store", credentials: "same-origin" })
      .then(function (res) { return res.text(); })
      .then(function (text) {
        box.textContent = text || "（暂无日志）";
        box.scrollTop = box.scrollHeight;
        state.logLoaded = true;
      })
      .catch(function (err) {
        box.textContent = "日志加载失败：" + err.message;
      });
  }

  function openLog() {
    var card = $("logCard");
    card.hidden = false;
    loadLog();
    card.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function loadStatus(opts) {
    return api("/api/status")
      .then(function (res) {
        state.data = res.data;
        render(res.data);
        var now = new Date();
        $("updatedAt").textContent = "更新于 " + pad2(now.getHours()) + ":" + pad2(now.getMinutes()) + ":" + pad2(now.getSeconds());
        if ($("logCard") && !$("logCard").hidden && state.logLoaded) {
          /* 日志面板打开时保持内容更新，但不打断滚动 */
          fetch(base + "/api/log?lines=300", { cache: "no-store" })
            .then(function (r) { return r.text(); })
            .then(function (text) {
              var box = $("logText");
              var atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
              box.textContent = text || "（暂无日志）";
              if (atBottom) { box.scrollTop = box.scrollHeight; }
            })
            .catch(function () { });
        }
      })
      .catch(function (err) {
        var runState = $("runState");
        runState.className = "pill off";
        runState.innerHTML = '<i class="dot"></i><span>服务未响应</span>';
        if (!opts || !opts.quiet) {
          $("lastText").textContent = "无法连接后台服务：" + (err.message || "未知错误");
        }
      });
  }

  function bind() {
    $("btnClean").addEventListener("click", cleanNow);
    $("btnLog").addEventListener("click", openLog);
    $("btnLogRefresh").addEventListener("click", loadLog);
    $("btnLogClose").addEventListener("click", function () { $("logCard").hidden = true; });

    $("settings").addEventListener("submit", saveSettings);
    $("settings").addEventListener("input", markDirty);
    $("settings").addEventListener("change", markDirty);

    $("btnSaveReboot").addEventListener("click", function () { saveSettings(null); });
    ["cfgReboot", "cfgRebootStart", "cfgRebootEnd"].forEach(function (id) {
      $(id).addEventListener("input", markDirty);
      $(id).addEventListener("change", markDirty);
    });

    $("cfgThreshold").addEventListener("input", function () {
      $("thresholdText").textContent = this.value + "%";
    });

    $("cfgSwap").addEventListener("change", function () {
      if (this.checked) {
        toast("回收交换分区会把已换出的内存拉回物理内存，可用内存不足时会自动跳过。", "");
      }
    });

    $("cfgInterval").addEventListener("blur", function () {
      var value = parseInt(this.value, 10);
      if (isNaN(value)) { return; }
      value = Math.max(5, Math.min(10080, value));
      this.value = value;
    });

    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) { loadStatus({ quiet: true }); }
    });
  }

  function start() {
    bind();
    loadStatus();
    setInterval(tickCountdown, 1000);
    setInterval(function () {
      if (!document.hidden) { loadStatus({ quiet: true }); }
    }, 5000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start);
  } else {
    start();
  }
})();
