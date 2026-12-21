/* fleet web 全局脚本（/static/app.js，所有页面 <script src> 引入；CSP: script-src 'self'）
   1) 未保存保护：POST 表单有改动 → 底部“有未保存的修改”条 + 离开页面前浏览器确认 + Ctrl/Cmd+S 保存
   2) 设备行内编辑自动保存（/devices/group 表单）：输入停顿 0.9s / 失焦 / 改下拉即保存
   3) 草稿：未提交的文本写 localStorage，下次打开页面提示 恢复 / 丢弃
   4) 设备页筛选 AJAX（?frag=1 只换结果区，不整页刷新；搜索框 300ms 防抖） */
(function () {
  'use strict';

  var dirtyForms = [];
  var baseSnap = new WeakMap();
  var boundSet = new WeakSet();
  var suppressUnload = false;

  /* ---------------- 小工具 ---------------- */

  function toast(text, kind) {
    var t = document.getElementById('fleet-toast');
    if (!t) {
      t = document.createElement('div');
      t.id = 'fleet-toast';
      document.body.appendChild(t);
    }
    t.textContent = text;
    t.className = 'fleet-toast show' + (kind ? ' ' + kind : '');
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () {
      t.className = 'fleet-toast' + (kind ? ' ' + kind : '');
    }, 2600);
  }

  function isEditable(el) {
    if (!el || !el.name) return false;
    var tag = (el.tagName || '').toLowerCase();
    if (tag === 'select' || tag === 'textarea') return true;
    if (tag !== 'input') return false;
    var t = (el.type || 'text').toLowerCase();
    return !(t === 'hidden' || t === 'submit' || t === 'button' || t === 'reset' ||
             t === 'checkbox' || t === 'radio' || t === 'file' || t === 'image');
  }

  function editableFields(f) {
    var out = [], es = f.elements || [];
    for (var i = 0; i < es.length; i++) if (isEditable(es[i])) out.push(es[i]);
    return out;
  }

  function snapOf(f) {
    var es = editableFields(f), p = [];
    for (var i = 0; i < es.length; i++) p.push(es[i].name + '\u0001' + String(es[i].value));
    return p.join('\u0002');
  }

  function isPostForm(f) {
    return !!f && (f.tagName || '').toUpperCase() === 'FORM' &&
      (f.getAttribute('method') || 'get').toLowerCase() === 'post' &&
      !!f.getAttribute('action');
  }

  function isDirty(f) {
    return baseSnap.has(f) && snapOf(f) !== baseSnap.get(f);
  }

  /* ---------------- 未保存提示条 ---------------- */

  function renderDirtyBar() {
    var bar = document.getElementById('fleet-dirtybar');
    if (!dirtyForms.length) {
      if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
      return;
    }
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'fleet-dirtybar';
      bar.className = 'fleet-bar';
      bar.innerHTML = '<span class="fleet-bar-txt"></span>' +
        '<button type="button" class="fleet-btn primary" data-act="save">保存</button>' +
        '<button type="button" class="fleet-btn" data-act="drop">丢弃</button>';
      bar.addEventListener('click', function (e) {
        var b = e.target && e.target.closest ? e.target.closest('button[data-act]') : null;
        if (!b) return;
        if (b.getAttribute('data-act') === 'save') {
          var f = dirtyForms[dirtyForms.length - 1];
          if (!f) return;
          if (f.requestSubmit) f.requestSubmit(); else f.submit();
        } else {
          location.reload();
        }
      });
      document.body.appendChild(bar);
    }
    bar.querySelector('.fleet-bar-txt').textContent = '● 有 ' + dirtyForms.length + ' 处未保存的修改';
  }

  function refreshDirty(f) {
    var d = isDirty(f), i = dirtyForms.indexOf(f);
    if (d) {
      if (i >= 0) dirtyForms.splice(i, 1);
      dirtyForms.push(f);
      f.classList.add('fleet-dirty');
    } else if (i >= 0) {
      dirtyForms.splice(i, 1);
      f.classList.remove('fleet-dirty');
    }
    renderDirtyBar();
  }

  /* ---------------- 草稿（localStorage） ---------------- */

  var DRAFT_PREFIX = 'fleet:draft:';
  var DRAFT_TTL = 7 * 86400 * 1000;
  var draftTimers = new WeakMap();
  var pendingDrafts = [];

  function draftKey(f) {
    var el = (f.elements && (f.elements['device_id'] || f.elements['id'])) || null;
    var idv = el && el.value != null ? String(el.value) : '';
    return DRAFT_PREFIX + location.pathname + '|' + (f.getAttribute('action') || '') + '|' + idv + '|' + (f.id || '');
  }

  function writeDraft(f) {
    try {
      if (!isDirty(f)) { localStorage.removeItem(draftKey(f)); return; }
      var es = editableFields(f), vals = [];
      for (var i = 0; i < es.length; i++) vals.push([es[i].name, es[i].value]);
      localStorage.setItem(draftKey(f), JSON.stringify({ t: Date.now(), v: vals }));
    } catch (e) {}
  }

  function queueDraft(f) {
    clearTimeout(draftTimers.get(f));
    draftTimers.set(f, setTimeout(function () { writeDraft(f); }, 350));
  }

  function clearDraft(f) {
    try { localStorage.removeItem(draftKey(f)); } catch (e) {}
  }

  function renderDraftBar() {
    var bar = document.getElementById('fleet-draftbar');
    if (!pendingDrafts.length) {
      if (bar && bar.parentNode) bar.parentNode.removeChild(bar);
      return;
    }
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'fleet-draftbar';
      bar.className = 'fleet-bar fleet-draft';
      bar.innerHTML = '<span class="fleet-bar-txt"></span>' +
        '<button type="button" class="fleet-btn primary" data-act="restore">恢复</button>' +
        '<button type="button" class="fleet-btn" data-act="discard">丢弃</button>';
      bar.addEventListener('click', function (e) {
        var b = e.target && e.target.closest ? e.target.closest('button[data-act]') : null;
        if (!b) return;
        if (b.getAttribute('data-act') === 'restore') {
          pendingDrafts.forEach(function (it) {
            it.d.v.forEach(function (kv) {
              var el = it.f.elements[kv[0]];
              if (el && isEditable(el)) el.value = kv[1];
            });
            refreshDirty(it.f);
          });
          pendingDrafts = [];
          renderDraftBar();
          toast('已恢复草稿，请保存', 'ok');
        } else {
          pendingDrafts.forEach(function (it) { clearDraft(it.f); });
          pendingDrafts = [];
          renderDraftBar();
        }
      });
      document.body.appendChild(bar);
    }
    bar.querySelector('.fleet-bar-txt').textContent = '✎ 有 ' + pendingDrafts.length + ' 处未保存的草稿';
  }

  function initDrafts() {
    var fs = document.querySelectorAll('form');
    for (var i = 0; i < fs.length; i++) {
      var f = fs[i];
      if (!isPostForm(f)) continue;
      var k = draftKey(f), d = null;
      try { d = JSON.parse(localStorage.getItem(k) || 'null'); } catch (e) { d = null; }
      if (!d || !d.v || !d.t) continue;
      if (Date.now() - d.t > DRAFT_TTL) { try { localStorage.removeItem(k); } catch (e) {} continue; }
      var diff = false;
      for (var j = 0; j < d.v.length; j++) {
        var el = f.elements[d.v[j][0]];
        if (el && isEditable(el) && String(el.value) !== String(d.v[j][1])) diff = true;
      }
      if (!diff) { try { localStorage.removeItem(k); } catch (e) {} continue; }
      pendingDrafts.push({ f: f, d: d });
    }
    renderDraftBar();
  }

  /* ---------------- 设备行内编辑自动保存 ---------------- */

  function setupAutosave(f) {
    if ((f.getAttribute('action') || '') !== '/devices/group') return;
    var isRow = !!(f.closest && f.closest('#devres'));
    var timer = null, inflight = null, again = false;

    function doSave() {
      if (inflight) { again = true; return inflight; }
      if (!isDirty(f)) return Promise.resolve();
      if (!isRow) {
        suppressUnload = true;
        if (f.requestSubmit) f.requestSubmit(); else f.submit();
        return Promise.resolve();
      }
      var body = new URLSearchParams();
      new FormData(f).forEach(function (v, k) { body.append(k, String(v)); });
      inflight = fetch(f.getAttribute('action'), {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
        body: body.toString()
      }).then(function (r) {
        var u = r.url || '';
        if (r.ok && /[?&]info=/.test(u)) {
          var hn = f.elements['old_name'], ho = f.elements['old_note'];
          var nn = f.elements['name'], no = f.elements['note'];
          if (hn && nn) hn.value = String(nn.value || '').trim();
          if (ho && no) ho.value = String(no.value || '').trim();
          baseSnap.set(f, snapOf(f));
          refreshDirty(f);
          clearDraft(f);
          toast('已保存 ✓', 'ok');
        } else {
          var m = /[?&]err=([^&]*)/.exec(u);
          var msg = m ? decodeURIComponent(m[1].replace(/\+/g, ' ')) : '保存失败';
          toast('未保存：' + msg, 'err');
        }
      }).catch(function () {
        toast('保存失败：网络错误', 'err');
      }).then(function () {
        inflight = null;
        if (again) { again = false; doSave(); }
      });
      return inflight;
    }

    // 注意：设备行输入用 form="fid" 关联但不在 <form> DOM 子树内，事件不会冒泡到 form → 逐字段挂
    editableFields(f).forEach(function (el) {
      el.addEventListener('input', function () { clearTimeout(timer); timer = setTimeout(doSave, 900); });
      el.addEventListener('change', function () { clearTimeout(timer); doSave(); });
      el.addEventListener('blur', function () { clearTimeout(timer); doSave(); });
    });
    f._flush = doSave;
  }

  /* ---------------- 设备页筛选 AJAX ---------------- */

  function initDevicesFilter() {
    var f = document.querySelector('form.filters');
    var res = document.getElementById('devres');
    if (!f || !res) return;
    var timer = null, seq = 0;

    function buildUrl() {
      var qs = new URLSearchParams();
      var els = f.elements;
      for (var i = 0; i < els.length; i++) {
        var el = els[i];
        if (!el.name || el.type === 'submit' || el.type === 'button') continue;
        var v = (el.value || '').trim();
        if (v !== '') qs.append(el.name, v);
      }
      var s = qs.toString();
      return '/devices' + (s ? '?' + s : '');
    }

    function applyOpts(opts) {
      if (!opts) return;
      for (var k in opts) {
        if (!Object.prototype.hasOwnProperty.call(opts, k)) continue;
        var s = f.querySelector('select[name="' + k + '"]');
        if (s) s.innerHTML = opts[k];
      }
    }

    function syncForm(url) {
      try {
        var sp = new URL(url, location.href).searchParams;
        var names = ['q', 'fgroup', 'st', 'fver', 'alert', 'fcfg', 'sort', 'dir', 'auto'];
        for (var i = 0; i < names.length; i++) {
          var el = f.elements[names[i]];
          if (!el) continue;
          var v = sp.get(names[i]) || '';
          if (names[i] === 'fgroup' && v === '') v = '0';
          if (el.value !== v) el.value = v;
        }
      } catch (e) {}
    }

    function doLoad(url) {
      var my = ++seq;
      var sep = url.indexOf('?') >= 0 ? '&' : '?';
      fetch(url + sep + 'frag=1', { credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (j) {
          if (!j || my !== seq) return;
          res.innerHTML = j.html;
          applyOpts(j.opts);
          bindForms(res);
          try { history.replaceState(null, '', url); } catch (e) {}
        })
        .catch(function () {});
    }

    function load(url) {
      var ps = [], rest = false;
      var fs = res.querySelectorAll('form[action="/devices/group"]');
      for (var i = 0; i < fs.length; i++) {
        if (typeof fs[i]._flush === 'function') ps.push(fs[i]._flush());
      }
      for (var j = 0; j < dirtyForms.length; j++) {
        if (res.contains(dirtyForms[j]) && !dirtyForms[j]._flush) rest = true;
      }
      if (rest && !window.confirm('该区域还有未保存的修改，继续筛选会丢弃它们。继续？')) return;
      if (ps.length) Promise.all(ps).then(function () { doLoad(url); });
      else doLoad(url);
    }

    f.addEventListener('submit', function (e) { e.preventDefault(); load(buildUrl()); });

    var q = f.elements['q'];
    if (q) q.addEventListener('input', function () {
      clearTimeout(timer);
      timer = setTimeout(function () { load(buildUrl()); }, 300);
    });

    var sels = f.querySelectorAll('select');
    for (var i = 0; i < sels.length; i++) {
      sels[i].addEventListener('change', function () { clearTimeout(timer); load(buildUrl()); });
    }

    res.addEventListener('click', function (e) {
      var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
      if (!a) return;
      var href = a.getAttribute('href') || '';
      if (href.indexOf('/devices') !== 0 || href.indexOf('/devices.csv') === 0) return;
      e.preventDefault();
      syncForm(href);
      load(href);
    });

    var rst = f.querySelector('a[href="/devices"]');
    if (rst) rst.addEventListener('click', function (e) {
      e.preventDefault();
      syncForm('/devices');
      load('/devices');
    });
  }

  /* ---------------- 全局事件 ---------------- */

  function onEdit(e) {
    var el = e.target;
    if (!isEditable(el)) return;
    var f = el.form;
    if (!f || !isPostForm(f)) return;
    if (!baseSnap.has(f)) baseSnap.set(f, snapOf(f));
    refreshDirty(f);
    queueDraft(f);
  }

  function onSubmit(e) {
    var f = e.target;
    if (f && f.tagName === 'FORM') {
      suppressUnload = true;
      clearDraft(f);
    }
  }

  function onKey(e) {
    if (!(e.ctrlKey || e.metaKey) || String(e.key || '').toLowerCase() !== 's') return;
    if (!dirtyForms.length) return;
    e.preventDefault();
    var f = dirtyForms[dirtyForms.length - 1];
    if (f.requestSubmit) f.requestSubmit(); else f.submit();
  }

  function onUnload(e) {
    if (suppressUnload || !dirtyForms.length) return;
    e.preventDefault();
    e.returnValue = '';
    return '';
  }

  function bindForms(root) {
    var fs = root.querySelectorAll('form');
    for (var i = 0; i < fs.length; i++) {
      var f = fs[i];
      if (!isPostForm(f)) continue;
      if (!baseSnap.has(f)) baseSnap.set(f, snapOf(f));
      if (!boundSet.has(f)) {
        boundSet.add(f);
        setupAutosave(f);
      }
    }
  }


  /* ---------------- 负载总览：数值滚动 / 仪表盘环 / 趋势线（动画） ---------------- */

  function initDashboardFx() {
    if (!document.querySelector(".dash")) return;
    var reduce = !!(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    if (reduce) return;

    // 1) 状态环：stroke-dasharray 从 0 扫到数值（值原本写在 inline stroke-dasharray="234.0 251.3"）
    var rings = document.querySelectorAll(".gauge .g-fg");
    for (var i = 0; i < rings.length; i++) {
      (function (el, idx) {
        var da = el.getAttribute("stroke-dasharray") || "";
        var parts = da.split(/[\s,]+/);
        var val = parseFloat(parts[0]), gap = parseFloat(parts[1] || "251.3");
        if (!(val > 0)) return;
        el.style.transition = "stroke-dasharray .9s cubic-bezier(.22,1,.36,1)";
        el.style.transitionDelay = (idx * 90) + "ms";
        el.style.strokeDasharray = "0 " + gap;
        requestAnimationFrame(function () {
          requestAnimationFrame(function () { el.style.strokeDasharray = val + " " + gap; });
        });
      })(rings[i], i);
    }

    // 2) 仪表盘数字：0 → 当前值
    var nums = document.querySelectorAll(".g-num b");
    for (var j = 0; j < nums.length; j++) {
      (function (el, idx) {
        var txt = (el.textContent || "").trim();
        if (!/^\d+$/.test(txt)) return;
        var target = parseInt(txt, 10);
        if (!(target > 0)) return;
        var t0 = null, dur = 720;
        el.textContent = "0";
        function step(ts) {
          if (t0 === null) t0 = ts;
          var p = Math.min(1, (ts - t0) / dur);
          var e = 1 - Math.pow(1 - p, 3);
          el.textContent = String(Math.round(target * e));
          if (p < 1) requestAnimationFrame(step);
        }
        requestAnimationFrame(step);
      })(nums[j], j);
    }

    // 3) 02 趋势 sparkline：线条从左画出来
    var lines = document.querySelectorAll("svg.tsp .tsp-line");
    for (var k = 0; k < lines.length; k++) {
      (function (el, idx) {
        try {
          var len = el.getTotalLength ? el.getTotalLength() : 0;
          if (!len) return;
          el.style.strokeDasharray = len + " " + len;
          el.style.strokeDashoffset = String(len);
          el.style.transition = "stroke-dashoffset 1.1s cubic-bezier(.22,1,.36,1)";
          el.style.transitionDelay = (140 + idx * 90) + "ms";
          requestAnimationFrame(function () {
            requestAnimationFrame(function () { el.style.strokeDashoffset = "0"; });
          });
        } catch (e) {}
      })(lines[k], k);
    }
  }


  /* ---------------- 负载总览：AJAX 局部刷新（自动刷新 / 分组切换 / 告警确认 / 撤销条） ---------------- */

  function swapDashMain(html) {
    var cur = document.querySelector("main.dash");
    if (!cur) return false;
    var doc = new DOMParser().parseFromString(html, "text/html");
    var nw = doc.querySelector("main.dash");
    if (!nw) return false;
    var openIdx = [], ds = cur.querySelectorAll("details"), i;
    for (i = 0; i < ds.length; i++) if (ds[i].open) openIdx.push(i);
    var y = window.scrollY || window.pageYOffset || 0;
    cur.parentNode.replaceChild(document.importNode(nw, true), cur);
    var ds2 = document.querySelectorAll("main.dash details");
    for (i = 0; i < openIdx.length; i++) if (ds2[openIdx[i]]) ds2[openIdx[i]].open = true;
    window.scrollTo(0, y);
    try { initDashboardFx(); } catch (e) {}
    armUndo();
    return true;
  }

  function dashFragUrl(u) {
    return u + (u.indexOf("?") >= 0 ? "&" : "?") + "frag=1";
  }

  function dashFetch(url) {
    return fetch(dashFragUrl(url), { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.json(); })
      .then(function (j) { if (!j || !j.main) throw new Error("bad frag"); swapDashMain(j.main); });
  }

  var _undoTimer = 0;
  function armUndo() {
    var bar = document.getElementById("undobar");
    if (!bar || !document.querySelector("main.dash")) return;
    if (_undoTimer) clearTimeout(_undoTimer);
    _undoTimer = setTimeout(function () {
      bar.classList.add("out");
      setTimeout(function () { if (bar.parentNode) bar.parentNode.removeChild(bar); }, 650);
    }, 7000);
  }

  function initDashLive() {
    if (!document.querySelector("main.dash")) return;
    var timer = 0;
    function schedule() {
      if (timer) { clearInterval(timer); timer = 0; }
      var auto = parseInt((new URLSearchParams(location.search)).get("auto") || "0", 10);
      if (auto > 0) timer = setInterval(function () {
        if (document.hidden) return;
        dashFetch(location.pathname + location.search).catch(function () {});
      }, auto * 1000);
    }
    schedule();
    armUndo();

    // 1) 看板内 "/?..." 链接（分组 chips / 分组卡片 / 自动刷新链接）→ 只换 main
    document.addEventListener("click", function (ev) {
      if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
      var a = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
      if (!a || a.target === "_blank" || a.hasAttribute("download")) return;
      var href = a.getAttribute("href") || "";
      if (href.indexOf("/?") !== 0) return;
      if (a.closest("form")) return;
      ev.preventDefault();
      history.pushState({ dash: 1 }, "", href);
      dashFetch(href).then(schedule, function () { location.href = href; });
    });

    // 2) 告警 确认 / 静默 / 解除 / 撤销 → POST 后按返回页面只换 main
    document.addEventListener("submit", function (ev) {
      var f = ev.target;
      if (!f || !f.matches || f.tagName !== "FORM") return;
      if (!(f.matches("form.wt-ackf") || f.closest(".undo-bar") || f.closest(".wt-ackrow"))) return;
      ev.preventDefault();
      var fd = new FormData(f);
      var sub = ev.submitter || null;
      if (sub && sub.name) fd.append(sub.name, sub.value);
      // 服务端只解析 application/x-www-form-urlencoded（不支持 multipart）
      var body = new URLSearchParams();
      fd.forEach(function (v, k) { body.append(k, v); });
      var btns = f.querySelectorAll("button");
      for (var i = 0; i < btns.length; i++) btns[i].disabled = true;
      fetch(f.getAttribute("action") || location.pathname, {
        method: "POST", body: body.toString(), credentials: "same-origin",
        headers: { "Content-Type": "application/x-www-form-urlencoded" }
      })
        .then(function (r) { if (!r.ok) throw new Error("http " + r.status); return r.text().then(function (t) { return { url: r.url, html: t }; }); })
        .then(function (res) {
          if (swapDashMain(res.html)) {
            if (res.url) history.replaceState({ dash: 1 }, "", res.url);
            schedule();
          } else { location.href = res.url || location.href; }
        })
        .catch(function () {
          for (var j = 0; j < btns.length; j++) btns[j].disabled = false;
          if (sub) sub.click(); else f.submit();
        });
    });

    window.addEventListener("popstate", function () {
      dashFetch(location.pathname + location.search).catch(function () { location.reload(); });
    });
  }

  function init() {
    bindForms(document);
    initDrafts();
    initDevicesFilter();
    initDashboardFx();
    initDashLive();
    document.addEventListener('input', onEdit, true);
    document.addEventListener('change', onEdit, true);
    document.addEventListener('submit', onSubmit, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('beforeunload', onUnload);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
