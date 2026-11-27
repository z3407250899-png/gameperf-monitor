/* GamePerf Monitor 分析面板：原生 JS，无框架、无外部资源、单文件离线可开。
   唯一数据源是分析器注入的 window.GP_REPORT（即 report.json）。 */
(function () {
  'use strict';

  var R = (window.GP_REPORT && typeof window.GP_REPORT === 'object') ? window.GP_REPORT : {};

  var VERDICT_TONE = { good: 'good', fair: 'fair', poor: 'warn', bad: 'bad', no_data: 'muted' };
  var CAT_LABEL = {
    rendering: '渲染', cpu: 'CPU/逻辑', memory: '内存/GC', ui: 'UI', loading: '加载',
    pacing: '帧节奏', network: '网络', summary: '总览', unknown: '未归因', other: '其它'
  };
  var METRIC_LABEL = {
    cpu_main: '主线程 CPU', gpu: 'GPU', gc: 'GC 分配', gc_ms: 'GC 耗时', dc: 'DrawCall',
    tris: '三角形', setpass: 'SetPass', phys: '物理', ui: 'UI', script: '脚本',
    anim: '动画', mem: '内存占用'
  };
  var PRIORITY_ORDER = ['P0', 'P1', 'P2', 'P3'];
  var ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  /* ---------------- 基础工具 ---------------- */
  function isNum(v) { return typeof v === 'number' && isFinite(v); }
  function arr(v) { return Array.isArray(v) ? v : []; }
  function obj(v) { return (v && typeof v === 'object' && !Array.isArray(v)) ? v : {}; }
  function str(v) { return (v === null || v === undefined) ? '' : String(v); }
  function el(id) { return document.getElementById(id); }
  function esc(v) { return str(v).replace(/[&<>"']/g, function (c) { return ESC_MAP[c]; }); }
  function r1(v) { return Math.round(v * 10) / 10; }
  function lg(v) { return Math.log(v) / Math.LN10; }

  function fixed(v, d) { return isNum(v) ? v.toFixed(d) : '—'; }
  function f1(v) { return isNum(v) ? String(Math.round(v * 10) / 10) : '—'; }

  function fmtBytes(v, unit) {
    if (!isNum(v)) return '—';
    if (unit === 'B') {
      var a = Math.abs(v);
      if (a < 1024) return Math.round(v) + ' B';
      if (a < 1048576) return (v / 1024).toFixed(1) + ' KB';
      return (v / 1048576).toFixed(2) + ' MB';
    }
    return f1(v) + (unit ? ' ' + unit : '');
  }

  function fmtAny(v) {
    if (isNum(v)) {
      var a = Math.abs(v);
      if (a >= 1000) return String(Math.round(v));
      if (a >= 10) return String(Math.round(v * 10) / 10);
      return String(Math.round(v * 100) / 100);
    }
    if (v === null || v === undefined) return '—';
    if (typeof v === 'boolean') return v ? '是' : '否';
    if (typeof v === 'object') { try { return JSON.stringify(v); } catch (e) { return '[对象]'; } }
    return String(v);
  }

  function fmtTime(v) {
    if (!isNum(v)) return '';
    if (Math.abs(v) >= 100) return v.toFixed(0) + 's';
    if (Math.abs(v) >= 10) return v.toFixed(1) + 's';
    return v.toFixed(2) + 's';
  }

  function unitOf(name) {
    var u = obj(obj(R.timeline).metric_units)[name];
    return typeof u === 'string' ? u : '';
  }

  function toneForFps(v, target) {
    if (!isNum(v) || !isNum(target) || target <= 0) return '';
    var ratio = v / target;
    if (ratio >= 0.95) return 'good';
    if (ratio >= 0.85) return 'fair';
    if (ratio >= 0.7) return 'warn';
    return 'bad';
  }

  function closest(node, sel) {
    while (node && node.nodeType === 1) {
      if (typeof node.matches === 'function' && node.matches(sel)) return node;
      node = node.parentNode;
    }
    return null;
  }

  /* ---------------- 顶栏 ---------------- */
  function renderTop() {
    var src = obj(R.source), ses = obj(R.session), sum = obj(R.summary);
    var app = obj(ses.app), dev = obj(ses.device), uni = obj(ses.unity);
    var fileEl = el('topFile');
    if (fileEl) fileEl.textContent = str(src.file) || '未命名采集文件';

    var chips = [];
    function add(label, value) {
      var s = str(value).trim();
      if (s) chips.push([label, s]);
    }
    add('应用', [str(app.name), str(app.version)].filter(function (x) { return x; }).join(' '));
    add('构建', app.build);
    add('设备', dev.model);
    add('平台', [str(dev.platform), str(dev.os)].filter(function (x) { return x; }).join(' '));
    add('SoC', dev.cpu);
    add('GPU', dev.gpu);
    add('内存', isNum(dev.ram_mb) ? dev.ram_mb + ' MB' : '');
    add('Unity', uni.version);
    add('脚本后端', uni.scripting_backend);
    add('时长', isNum(sum.duration_s) ? f1(sum.duration_s) + ' s' : '');
    add('帧数', isNum(sum.frames) ? sum.frames + ' 帧' : '');
    add('采集时间', ses.started_at);
    add('生成时间', R.generated_at);
    add('输入行数', isNum(src.lines) ? src.lines : '');

    var host = el('topChips');
    if (!host) return;
    host.innerHTML = chips.length
      ? chips.map(function (c) {
        return '<span class="chip"><i>' + esc(c[0]) + '</i>' + esc(c[1]) + '</span>';
      }).join('')
      : '<span class="chip"><i>元信息</i>采集文件未记录设备/应用信息</span>';
  }

  /* ---------------- 总览（评分 + 结论 + KPI） ---------------- */
  function renderHero() {
    var sum = obj(R.summary);
    var tone = VERDICT_TONE[str(sum.verdict)] || 'muted';
    var score = isNum(sum.score) ? Math.max(0, Math.min(100, sum.score)) : null;
    var wrap = el('scoreWrap');
    if (wrap) {
      var C = 2 * Math.PI * 52;
      var off = (score === null) ? C : C * (1 - score / 100);
      wrap.innerHTML = '<svg class="ring" viewBox="0 0 120 120" width="120" height="120" role="img">' +
        '<circle class="ring-bg" cx="60" cy="60" r="52"></circle>' +
        '<circle class="ring-fg tone-' + tone + '" cx="60" cy="60" r="52" stroke-dasharray="' + C.toFixed(1) +
        '" stroke-dashoffset="' + off.toFixed(1) + '" transform="rotate(-90 60 60)"></circle>' +
        '<text class="ring-num" x="60" y="63">' + (score === null ? '—' : String(Math.round(score))) + '</text>' +
        '<text class="ring-cap" x="60" y="83">/ 100</text>' +
        '</svg>';
    }
    var vw = el('verdictWrap');
    if (!vw) return;
    var meta = [];
    if (isNum(sum.frames)) meta.push(sum.frames + ' 帧');
    if (isNum(sum.duration_s)) meta.push(f1(sum.duration_s) + ' s');
    if (isNum(sum.target_fps)) meta.push('目标 ' + f1(sum.target_fps) + ' FPS');
    if (isNum(sum.budget_ms)) meta.push('预算 ' + fixed(sum.budget_ms, 2) + ' ms/帧');
    if (isNum(sum.avg_frame_ms)) meta.push('平均 ' + fixed(sum.avg_frame_ms, 2) + ' ms/帧');
    vw.innerHTML = '<div class="vrow"><span class="vbadge tone-' + tone + '">' +
      esc(str(sum.verdict_label) || '无数据') + '</span>' +
      '<span class="muted">综合评分 ' + (score === null ? '—' : String(Math.round(score))) + ' / 100</span></div>' +
      '<h1 class="vnote">' + esc(str(sum.verdict_note) || '采集数据不足，无法给出结论。') + '</h1>' +
      '<div class="vmeta">' + meta.map(function (m) { return '<span>' + esc(m) + '</span>'; }).join('') + '</div>';
  }

  function kpiCard(o) {
    return '<div class="kpi' + (o.tone ? ' tone-' + o.tone : '') + '">' +
      '<div class="kpi-k">' + esc(o.k) + '</div>' +
      '<div class="kpi-v">' + o.v + '</div>' +
      '<div class="kpi-s">' + esc(o.s || '') + '</div></div>';
  }

  function renderKpis() {
    var host = el('kpis');
    if (!host) return;
    var sum = obj(R.summary);
    var cards = [];
    cards.push({
      k: '平均 FPS', v: f1(sum.avg_fps), s: '目标 ' + f1(sum.target_fps) + ' FPS',
      tone: toneForFps(sum.avg_fps, sum.target_fps)
    });
    cards.push({ k: 'p1 FPS（最差 1%）', v: f1(sum.p1_fps), s: 'p5 ' + f1(sum.p5_fps) + ' FPS' });
    cards.push({ k: 'p95 帧耗时', v: fixed(sum.p95_frame_ms, 2), s: 'p50 ' + fixed(sum.p50_frame_ms, 2) + ' ms' });
    cards.push({ k: 'p99 / 最大帧耗时', v: fixed(sum.p99_frame_ms, 2), s: 'max ' + fixed(sum.max_frame_ms, 2) + ' ms' });
    cards.push({ k: '超预算帧占比', v: isNum(sum.over_budget_pct) ? f1(sum.over_budget_pct) + '%' : '—', s: '预算 ' + fixed(sum.budget_ms, 2) + ' ms' });
    cards.push({
      k: '卡顿次数', v: isNum(sum.hitch_count) ? String(sum.hitch_count) : '—',
      s: f1(sum.hitch_rate_per_min) + ' 次/分 · 累计 ' + f1(sum.hitch_time_s) + ' s',
      tone: isNum(sum.hitch_count) && sum.hitch_count > 5 ? 'warn' : ''
    });
    cards.push({ k: '持续低帧', v: isNum(sum.stutter_count) ? sum.stutter_count + ' 段' : '—', s: '累计 ' + f1(sum.stutter_time_s) + ' s' });
    cards.push({ k: '帧耗时波动 CV', v: fixed(sum.frame_ms_cv, 3), s: '越低越稳' });
    if (isNum(sum.gc_alloc_mb)) cards.push({ k: 'GC 分配总量', v: f1(sum.gc_alloc_mb) + ' MB', s: '尖峰 ' + str(sum.gc_spikes || 0) + ' 次' });
    if (isNum(sum.drawcall_p95)) cards.push({ k: 'DrawCall p95', v: String(sum.drawcall_p95), s: '每帧提交次数' });
    var net = obj(sum.net);
    if (isNum(net.avg_rtt)) cards.push({ k: '网络 RTT', v: f1(net.avg_rtt) + ' ms', s: 'p95 ' + f1(net.p95_rtt) + ' · 抖动 ' + f1(net.avg_jitter) + ' ms' });
    if (isNum(net.loss_pct)) cards.push({ k: '丢包率', v: fixed(net.loss_pct, 2) + '%', s: '采样 ' + str(net.samples || 0) + ' · 异常 ' + str(net.anomalies || 0) + ' 段' });
    host.innerHTML = cards.map(kpiCard).join('');
  }

  /* ---------------- 通用折线图引擎（SVG + 悬停） ---------------- */
  function drawSeriesChart(host, cfg) {
    if (!host) return;
    var xs = arr(cfg.xs), n = xs.length;
    if (!n) { host.innerHTML = '<div class="chart-empty">该视图无数据</div>'; return; }
    if (!isNum(xs[0]) && !isNum(xs[n - 1])) { host.innerHTML = '<div class="chart-empty">时间轴数据无效</div>'; return; }

    var W = Math.max(300, host.clientWidth || 960);
    var H = Math.max(70, isNum(cfg.height) ? cfg.height : 300);
    var padL = isNum(cfg.padL) ? cfg.padL : 54;
    var padR = isNum(cfg.padR) ? cfg.padR : 16;
    var padT = isNum(cfg.padT) ? cfg.padT : 18;
    var padB = isNum(cfg.padB) ? cfg.padB : 28;
    var plotW = Math.max(30, W - padL - padR);
    var plotH = Math.max(30, H - padT - padB);

    var x0 = isNum(xs[0]) ? xs[0] : 0;
    var x1 = isNum(xs[n - 1]) ? xs[n - 1] : x0 + 1;
    if (!(x1 > x0)) x1 = x0 + 1;

    var series = [], list = arr(cfg.series), i, k;
    for (i = 0; i < list.length; i++) {
      var s0 = obj(list[i]), vals = arr(s0.values);
      if (!vals.length) continue;
      series.push({ name: str(s0.name), vals: vals, cls: str(s0.cls) || 's-main' });
    }

    var lo = Infinity, hi = -Infinity, allPos = true;
    for (i = 0; i < series.length; i++) {
      var vv = series[i].vals;
      for (k = 0; k < vv.length; k++) {
        var v = vv[k];
        if (!isNum(v)) continue;
        if (v < lo) lo = v;
        if (v > hi) hi = v;
        if (v <= 0) allPos = false;
      }
    }
    if (!isFinite(lo)) { lo = 0; hi = 1; }
    if (hi <= lo) hi = lo + (Math.abs(lo) > 1e-9 ? Math.abs(lo) : 1);

    var useLog = (cfg.log !== false) && allPos && lo > 0 && (hi / lo) >= 6;
    var d0, d1;
    if (useLog) {
      d0 = lg(lo) - 0.03;
      d1 = lg(hi) + 0.06;
      if (d1 - d0 < 0.15) { var mid = (d0 + d1) / 2; d0 = mid - 0.08; d1 = mid + 0.08; }
    } else {
      var pad = (hi - lo) * 0.09;
      d0 = lo - pad * 1.5;
      d1 = hi + pad;
      if (lo >= 0 && d0 < 0) d0 = 0;
      if (d1 <= d0) d1 = d0 + 1;
    }

    function Y(v) {
      var f = useLog ? (lg(v > 0 ? v : 1e-9) - d0) / (d1 - d0) : (v - d0) / (d1 - d0);
      if (!isFinite(f)) f = 0;
      f = f < 0 ? 0 : (f > 1 ? 1 : f);
      return padT + (1 - f) * plotH;
    }
    function X(t) {
      var f = ((isNum(t) ? t : x0) - x0) / (x1 - x0);
      f = f < 0 ? 0 : (f > 1 ? 1 : f);
      return padL + f * plotW;
    }

    var axisFmt = typeof cfg.axisFmt === 'function' ? cfg.axisFmt : function (v) {
      if (!isNum(v)) return '';
      return Math.abs(v) >= 100 ? v.toFixed(0) : (Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2));
    };

    var out = [];
    out.push('<svg class="ch" viewBox="0 0 ' + W + ' ' + H + '" width="' + W + '" height="' + H + '" role="img">');

    for (k = 0; k <= 4; k++) {
      var fy = k / 4;
      var ty = padT + (1 - fy) * plotH;
      var tv = useLog ? Math.pow(10, d0 + fy * (d1 - d0)) : d0 + fy * (d1 - d0);
      out.push('<line class="grid-line" x1="' + padL + '" x2="' + (padL + plotW) + '" y1="' + r1(ty) + '" y2="' + r1(ty) + '"/>');
      out.push('<text class="tick" x="' + (padL - 8) + '" y="' + r1(ty + 3.5) + '" text-anchor="end">' + esc(axisFmt(tv)) + '</text>');
    }
    var nx = cfg.compact ? 3 : 6;
    for (k = 0; k <= nx; k++) {
      var fx = k / nx;
      var px = padL + fx * plotW;
      out.push('<line class="grid-line v" x1="' + r1(px) + '" x2="' + r1(px) + '" y1="' + padT + '" y2="' + (padT + plotH) + '"/>');
      out.push('<text class="tick" x="' + r1(px) + '" y="' + (padT + plotH + 16) + '" text-anchor="middle">' +
        esc(fmtTime(x0 + fx * (x1 - x0))) + '</text>');
    }

    var bands = arr(cfg.bands);
    for (i = 0; i < bands.length; i++) {
      var b = obj(bands[i]);
      if (!isNum(b.x0) || !isNum(b.x1)) continue;
      var bx0 = X(b.x0), bw = Math.max(1.5, X(b.x1) - bx0);
      out.push('<rect class="' + esc(str(b.cls) || 'b-hitch') + '" x="' + r1(bx0) + '" y="' + padT +
        '" width="' + r1(bw) + '" height="' + plotH + '"/>');
    }

    var hl = obj(cfg.hline);
    if (isNum(hl.v)) {
      var hy = Y(hl.v);
      out.push('<line class="' + esc(str(hl.cls) || 'hline') + '" x1="' + padL + '" x2="' + (padL + plotW) +
        '" y1="' + r1(hy) + '" y2="' + r1(hy) + '"/>');
      if (str(hl.label)) {
        out.push('<text class="hlabel" x="' + r1(padL + plotW - 2) + '" y="' + r1(Math.max(padT + 10, hy - 5)) +
          '" text-anchor="end">' + esc(hl.label) + '</text>');
      }
    }

    var vlines = arr(cfg.vlines);
    for (i = 0; i < vlines.length; i++) {
      var vl = obj(vlines[i]);
      if (!isNum(vl.x)) continue;
      var vx = X(vl.x);
      out.push('<line class="' + esc(str(vl.cls) || 'vline') + '" x1="' + r1(vx) + '" x2="' + r1(vx) +
        '" y1="' + padT + '" y2="' + (padT + plotH) + '"/>');
      if (str(vl.label)) {
        out.push('<text class="scene-lb" x="' + r1(Math.min(vx + 4, padL + plotW - 4)) + '" y="' + (padT + 12) +
          '" text-anchor="start">' + esc(vl.label) + '</text>');
      }
    }

    var marks = arr(cfg.marks);
    for (i = 0; i < marks.length; i++) {
      var mk = obj(marks[i]);
      if (!isNum(mk.x)) continue;
      var mx = X(mk.x);
      out.push('<line class="' + esc(str(mk.cls) || 'vline-mark') + '" x1="' + r1(mx) + '" x2="' + r1(mx) +
        '" y1="' + padT + '" y2="' + (padT + plotH) + '"/>');
      out.push('<path class="mark-dot" d="M' + r1(mx) + ',' + (padT - 10) + 'l4,4l-4,4l-4,-4z" fill="#4ea1ff"/>');
      if (str(mk.label)) {
        var lx = Math.max(padL + 12, Math.min(mx, padL + plotW - 12));
        out.push('<text class="mark-lb" x="' + r1(lx) + '" y="' + (padT - 14) + '" text-anchor="middle">' +
          esc(mk.label) + '</text>');
      }
    }

    for (i = 0; i < series.length; i++) {
      var sv = series[i], d = '', started = false, cnt = 0, lastX = 0, lastY = 0;
      for (k = 0; k < sv.vals.length && k < n; k++) {
        var pv = sv.vals[k];
        if (!isNum(pv)) { started = false; continue; }
        var cx = X(xs[k]), cy = Y(pv);
        d += (started ? 'L' : 'M') + r1(cx) + ',' + r1(cy);
        lastX = cx; lastY = cy; cnt++; started = true;
      }
      if (!cnt) continue;
      if (cnt === 1) {
        out.push('<circle class="' + esc(sv.cls) + '-dot" cx="' + r1(lastX) + '" cy="' + r1(lastY) + '" r="3" fill="#4ea1ff"/>');
      } else {
        out.push('<path class="' + esc(sv.cls) + '" d="' + d + '"/>');
      }
    }

    out.push('<line class="cross" x1="0" x2="0" y1="' + padT + '" y2="' + (padT + plotH) + '" style="display:none"/>');
    out.push('<circle class="hdot" cx="0" cy="0" r="3.5" style="display:none"/>');
    out.push('<rect class="hover-rect" x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + plotH + '"/>');
    out.push('</svg>');
    host.innerHTML = out.join('') + '<div class="tt"></div>';

    var svg = host.querySelector('svg');
    var tt = host.querySelector('.tt');
    if (!svg || !tt) return;
    var cross = svg.querySelector('.cross');
    var dot = svg.querySelector('.hdot');
    var rect = svg.querySelector('.hover-rect');
    if (!rect) return;
    var firstVals = series.length ? series[0].vals : null;

    function nearestIdx(px) {
      var wanted = x0 + (px - padL) / plotW * (x1 - x0);
      var a = 0, b2 = n - 1;
      while (a < b2) {
        var mid = (a + b2) >> 1;
        if ((isNum(xs[mid]) ? xs[mid] : x0) < wanted) a = mid + 1; else b2 = mid;
      }
      if (a > 0) {
        var cur = isNum(xs[a]) ? xs[a] : x0, prv = isNum(xs[a - 1]) ? xs[a - 1] : x0;
        if (Math.abs(prv - wanted) <= Math.abs(cur - wanted)) a -= 1;
      }
      return a;
    }

    function onMove(ev) {
      var box = svg.getBoundingClientRect();
      if (!box.width) return;
      var px = (ev.clientX - box.left) * (W / box.width);
      var idx = nearestIdx(px);
      var cx = X(xs[idx]);
      if (cross) {
        cross.style.display = '';
        cross.setAttribute('x1', r1(cx));
        cross.setAttribute('x2', r1(cx));
      }
      if (dot && firstVals) {
        var mv = firstVals[idx];
        if (isNum(mv)) {
          dot.style.display = '';
          dot.setAttribute('cx', r1(cx));
          dot.setAttribute('cy', r1(Y(mv)));
        } else { dot.style.display = 'none'; }
      }
      var html = '';
      if (typeof cfg.tip === 'function') { try { html = cfg.tip(idx); } catch (e) { html = ''; } }
      if (!html) { tt.style.display = 'none'; return; }
      tt.innerHTML = html;
      tt.style.display = 'block';
      var hostW = host.clientWidth || W;
      var ratio = hostW / W;
      var cxPx = cx * ratio;
      var tw = tt.offsetWidth || 200;
      var left = cxPx + 14;
      if (left + tw > hostW - 6) left = Math.max(6, cxPx - tw - 14);
      tt.style.left = Math.round(left) + 'px';
      tt.style.top = Math.round((padT + 4) * ratio) + 'px';
    }

    function onLeave() {
      tt.style.display = 'none';
      if (cross) cross.style.display = 'none';
      if (dot) dot.style.display = 'none';
    }

    rect.addEventListener('mousemove', onMove);
    rect.addEventListener('mouseleave', onLeave);
  }

  /* ---------------- 时间轴 ---------------- */
  var state = { metric: 'ft', focus: null, cat: 'all' };

  function metricOptions() {
    var tl = obj(R.timeline);
    var opts = [{ key: 'ft', label: '帧耗时 (ms)' }, { key: 'fps', label: 'FPS' }];
    var metrics = obj(tl.metrics);
    var keys = Object.keys(metrics);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      var u = unitOf(k);
      opts.push({ key: k, label: (METRIC_LABEL[k] || k) + (u ? ' (' + u + ')' : '') });
    }
    return opts;
  }

  function seriesForMetric(key) {
    var tl = obj(R.timeline);
    if (key === 'ft') return { label: '帧耗时', unit: 'ms', values: arr(tl.ft) };
    if (key === 'fps') return { label: 'FPS', unit: 'FPS', values: arr(tl.fps) };
    return { label: METRIC_LABEL[key] || key, unit: unitOf(key), values: arr(obj(tl.metrics)[key]) };
  }

  function fmtVal(key, v) {
    if (!isNum(v)) return '—';
    var u = key === 'ft' ? 'ms' : (key === 'fps' ? 'FPS' : unitOf(key));
    if (u === 'B') return fmtBytes(v, 'B');
    if (u === 'ms' || u === 'FPS') return (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2)) + ' ' + u;
    return (Math.abs(v) >= 1000 ? v.toFixed(0) : (Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2))) + (u ? ' ' + u : '');
  }

  function sceneAt(tl, t) {
    if (!isNum(t)) return '';
    var scenes = arr(tl.scenes), name = '';
    for (var i = 0; i < scenes.length; i++) {
      var s = obj(scenes[i]);
      if (isNum(s.t) && s.t <= t) name = str(s.name);
    }
    if (!name && scenes.length) name = str(obj(scenes[0]).name);
    return name;
  }

  function inSpan(spans, t) {
    if (!isNum(t)) return false;
    var list = arr(spans);
    for (var i = 0; i < list.length; i++) {
      var sp = arr(list[i]);
      if (sp.length >= 2 && t >= sp[0] && t <= sp[1]) return true;
    }
    return false;
  }

  function timelineTip(idx) {
    var tl = obj(R.timeline);
    var t = arr(tl.t)[idx], ft = arr(tl.ft)[idx], fps = arr(tl.fps)[idx];
    var rows = [];
    rows.push('<div class="tt-h">t = ' + (isNum(t) ? t.toFixed(2) : '—') + ' s</div>');
    rows.push('<div class="tt-r"><b>' + fmtVal('ft', ft) + '</b> · ' + (isNum(fps) ? fps.toFixed(1) + ' FPS' : '— FPS') + '</div>');
    var base = arr(tl.baseline_ft)[idx], thr = arr(tl.threshold_ft)[idx];
    if (isNum(base) || isNum(thr)) rows.push('<div class="tt-m">基线 ' + fmtVal('ft', base) + ' · 阈值 ' + fmtVal('ft', thr) + '</div>');
    if (state.metric !== 'ft' && state.metric !== 'fps') {
      rows.push('<div class="tt-m">' + esc(seriesForMetric(state.metric).label) + '：<b>' +
        fmtVal(state.metric, arr(obj(tl.metrics)[state.metric])[idx]) + '</b></div>');
    }
    var flags = [];
    if (inSpan(tl.hitch_spans, t)) flags.push('<span class="tag-bad">卡顿区间</span>');
    if (inSpan(tl.stutter_spans, t)) flags.push('<span class="tag-bad">持续低帧</span>');
    rows.push('<div class="tt-m">场景 ' + esc(sceneAt(tl, t) || '—') + (flags.length ? ' · ' + flags.join(' ') : '') + '</div>');
    return rows.join('');
  }

  function renderLegend() {
    var host = el('tlLegend');
    if (!host) return;
    var items = [
      ['s-main', '当前指标'],
      ['s-base', '局部基线'],
      ['s-thr', '卡顿阈值'],
      ['b-hitch', '卡顿区间'],
      ['b-stutter', '持续低帧'],
      ['hline', '帧预算线'],
      ['vline-mark', '埋点 / 场景切换']
    ];
    host.innerHTML = items.map(function (it) {
      return '<span class="lg"><i class="sw ' + it[0] + '"></i>' + esc(it[1]) + '</span>';
    }).join('');
  }

  function drawTimeline() {
    var host = el('tlChart');
    if (!host) return;
    var tl = obj(R.timeline);
    var xs = arr(tl.t);
    var foot = el('tlFoot');
    var s = seriesForMetric(state.metric);
    var unit = s.unit;

    if (!xs.length) {
      host.innerHTML = '<div class="chart-empty">采集文件里没有时间轴数据，无法绘图。</div>';
      if (foot) foot.innerHTML = '';
      return;
    }

    var axisFmt = function (v) {
      if (!isNum(v)) return '';
      if (unit === 'B') return fmtBytes(v, 'B');
      if (Math.abs(v) >= 1000) return v.toFixed(0);
      if (Math.abs(v) >= 100) return v.toFixed(0);
      if (Math.abs(v) >= 10) return v.toFixed(1);
      return v.toFixed(2);
    };

    var series = [{ name: s.label, values: s.values, cls: 's-main' }];
    var bands = [], vlines = [], marks = [], hline = null;

    arr(tl.hitch_spans).forEach(function (sp) {
      var p = arr(sp);
      if (p.length >= 2) bands.push({ x0: p[0], x1: p[1], cls: 'b-hitch' });
    });
    arr(tl.stutter_spans).forEach(function (sp) {
      var p = arr(sp);
      if (p.length >= 2) bands.push({ x0: p[0], x1: p[1], cls: 'b-stutter' });
    });
    if (state.focus && state.focus.length >= 2) bands.push({ x0: state.focus[0], x1: state.focus[1], cls: 'b-focus' });

    if (state.metric === 'ft') {
      var base = arr(tl.baseline_ft);
      if (base.length) series.push({ name: '局部基线', values: base, cls: 's-base' });
      var thr = arr(tl.threshold_ft);
      if (thr.length) series.push({ name: '卡顿阈值', values: thr, cls: 's-thr' });
      if (isNum(tl.budget_ms)) {
        hline = { v: tl.budget_ms, label: '帧预算 ' + fixed(tl.budget_ms, 1) + ' ms', cls: 'hline' };
      }
    }

    arr(tl.scenes).forEach(function (sc) {
      var o = obj(sc);
      if (isNum(o.t)) vlines.push({ x: o.t, label: str(o.name) + ' ' + fmtTime(o.t), cls: 'vline' });
    });
    arr(tl.marks).forEach(function (m) {
      var o = obj(m);
      if (isNum(o.t)) marks.push({ x: o.t, label: str(o.name) || str(o.kind), cls: 'vline-mark' });
    });

    drawSeriesChart(host, {
      xs: xs,
      series: series,
      bands: bands,
      vlines: vlines,
      marks: marks,
      hline: hline,
      height: 340,
      padT: 26,
      padB: 30,
      log: true,
      axisFmt: axisFmt,
      compact: false,
      tip: timelineTip
    });

    if (foot) {
      var pts = isNum(tl.points) ? tl.points : xs.length;
      var from = isNum(tl.decimated_from) ? tl.decimated_from : xs.length;
      var note = (from > pts)
        ? ('共 ' + pts + ' 点 / 原 ' + from + ' 点（已降采样，每桶保留极值以保住尖峰）')
        : ('共 ' + pts + ' 点 / 原 ' + from + ' 点（全量，未降采样）');
      var mode = (state.metric === 'fps') ? '当前纵轴：FPS' : ('当前纵轴：' + (unit || '—'));
      foot.innerHTML = '<span>' + esc(note) + '</span><span class="muted">' + esc(mode) +
        ' · 悬停读取 t / 帧耗时 / FPS / 场景</span>';
    }
  }

  function initMetricSelect() {
    var sel = el('metricSel');
    if (!sel) return;
    var opts = metricOptions();
    var has = false;
    for (var i = 0; i < opts.length; i++) if (opts[i].key === state.metric) has = true;
    if (!has) state.metric = opts[0].key;
    sel.innerHTML = opts.map(function (o) {
      return '<option value="' + esc(o.key) + '"' + (o.key === state.metric ? ' selected' : '') + '>' + esc(o.label) + '</option>';
    }).join('');
    sel.addEventListener('change', function () {
      state.metric = sel.value;
      drawTimeline();
    });
  }

  /* ---------------- 网络 ---------------- */
  function netTip(idx) {
    var net = obj(obj(R.timeline).net);
    var t = arr(net.t)[idx], rtt = arr(net.rtt)[idx], jit = arr(net.jitter)[idx], loss = arr(net.loss_pct)[idx];
    var rows = [];
    rows.push('<div class="tt-h">t = ' + (isNum(t) ? t.toFixed(2) : '—') + ' s</div>');
    rows.push('<div class="tt-r">RTT <b>' + (isNum(rtt) ? rtt.toFixed(1) + ' ms' : '—') + '</b></div>');
    rows.push('<div class="tt-m">抖动 ' + (isNum(jit) ? jit.toFixed(1) + ' ms' : '—') + ' · 丢包 ' + (isNum(loss) ? loss.toFixed(2) + '%' : '—') + '</div>');
    var anoms = arr(obj(R.detections).net_anomalies), hit = null;
    for (var i = 0; i < anoms.length; i++) {
      var a = obj(anoms[i]);
      if (isNum(a.start) && isNum(a.end) && isNum(t) && t >= a.start && t <= a.end) hit = a;
    }
    if (hit) rows.push('<div class="tt-m"><span class="tag-bad">网络异常</span> ' + esc(str(hit.kind)) + '</div>');
    return rows.join('');
  }

  function renderNet() {
    var card = el('netCard');
    if (!card) return;
    var tl = obj(R.timeline), net = obj(tl.net);
    var xs = arr(net.t), rtt = arr(net.rtt), jit = arr(net.jitter), loss = arr(net.loss_pct);
    var hasRtt = rtt.some(isNum);
    if (!xs.length || !hasRtt) { card.style.display = 'none'; return; }
    card.style.display = '';

    var stats = el('netStats');
    if (stats) {
      var sumNet = obj(obj(R.summary).net), bits = [];
      if (isNum(sumNet.avg_rtt)) bits.push('平均 ' + f1(sumNet.avg_rtt) + ' ms');
      if (isNum(sumNet.p95_rtt)) bits.push('p95 ' + f1(sumNet.p95_rtt) + ' ms');
      if (isNum(sumNet.avg_jitter)) bits.push('抖动 ' + f1(sumNet.avg_jitter) + ' ms');
      if (isNum(sumNet.loss_pct)) bits.push('丢包 ' + fixed(sumNet.loss_pct, 2) + '%');
      if (isNum(sumNet.anomalies)) bits.push('异常 ' + sumNet.anomalies + ' 段');
      stats.innerHTML = bits.map(function (b) {
        return '<span class="chip"><i>网络</i>' + esc(b) + '</span>';
      }).join('');
    }

    var bands = [];
    arr(obj(R.detections).net_anomalies).forEach(function (a0) {
      var a = obj(a0);
      if (isNum(a.start) && isNum(a.end)) bands.push({ x0: a.start, x1: a.end, cls: 'b-anom' });
    });

    var netSeries = [{ name: 'RTT', values: rtt, cls: 's-net' }];
    if (jit.some(isNum)) netSeries.push({ name: '抖动', values: jit, cls: 's-jit' });

    drawSeriesChart(el('netChart'), {
      xs: xs, series: netSeries, bands: bands, height: 230, padT: 20, padB: 26,
      log: true, compact: false,
      axisFmt: function (v) { return isNum(v) ? (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(1)) : ''; },
      tip: netTip
    });

    drawSeriesChart(el('netLossChart'), {
      xs: xs, series: [{ name: '丢包', values: loss, cls: 's-loss' }], bands: bands,
      height: 96, padT: 12, padB: 20, log: false, compact: true,
      axisFmt: function (v) { return isNum(v) ? (Math.abs(v) >= 10 ? v.toFixed(0) : v.toFixed(2)) + '%' : ''; },
      tip: netTip
    });

    var foot = el('netFoot');
    if (foot) {
      var n = xs.length;
      foot.innerHTML = '<span>' + esc('网络采样 ' + n + ' 点 · 上图为 RTT/抖动，下图为丢包率') +
        '</span><span class="muted">红色色块为检测到的网络异常区间（' + bands.length + ' 段）</span>';
    }
  }

  /* ---------------- 问题列表 ---------------- */
  function meter(label, text, width, cls) {
    var w = isNum(width) ? Math.max(0, Math.min(100, width)) : 0;
    return '<div class="meter"><span class="ml"><span>' + esc(label) + '</span><b>' + esc(text) +
      '</b></span><span class="bar"><i class="' + cls + '" style="width:' + w.toFixed(1) + '%"></i></span></div>';
  }

  function filterChip(key, label, count) {
    return '<button type="button" class="chip-btn' + (state.cat === key ? ' on' : '') +
      '" data-cat="' + esc(key) + '">' + esc(label) + '<b>' + count + '</b></button>';
  }

  function renderFilters() {
    var host = el('catFilters');
    if (!host) return;
    var findings = arr(R.findings);
    var counts = {}, keys = [];
    findings.forEach(function (f) {
      var c = str(obj(f).category) || 'unknown';
      if (!counts[c]) { counts[c] = 0; keys.push(c); }
      counts[c] += 1;
    });
    keys.sort(function (a, b) { return counts[b] - counts[a]; });
    var html = filterChip('all', '全部', findings.length);
    keys.forEach(function (k) { html += filterChip(k, CAT_LABEL[k] || k, counts[k]); });
    host.innerHTML = html;
  }

  function findingCard(f0) {
    var f = obj(f0);
    var p = str(f.priority) || 'P2';
    var sev = isNum(f.severity) ? Math.max(0, Math.min(100, f.severity)) : null;
    var conf = isNum(f.confidence) ? Math.max(0, Math.min(1, f.confidence)) : null;
    var catLabel = CAT_LABEL[str(f.category)] || str(f.category) || '未分类';

    var html = '<article class="find p-' + esc(p) + '">';
    html += '<div class="find-hd"><span class="pbadge p-' + esc(p) + '">' + esc(p) + '</span>' +
      '<h3>' + esc(str(f.title) || '未命名问题') + '</h3>' +
      '<span class="cat-tag">' + esc(catLabel) + '</span></div>';

    html += '<div class="meters">' +
      meter('严重度', sev === null ? '—' : String(Math.round(sev)) + ' / 100', sev, 'sev') +
      meter('置信度', conf === null ? '—' : Math.round(conf * 100) + '%', conf === null ? null : conf * 100, 'conf') +
      '</div>';

    if (str(f.summary)) html += '<p class="find-sum">' + esc(f.summary) + '</p>';

    var meta = [];
    var win = arr(f.window);
    if (win.length >= 2 && isNum(win[0]) && isNum(win[1])) {
      meta.push('<span>时间窗 ' + fixed(win[0], 1) + 's – ' + fixed(win[1], 1) + 's</span>');
      meta.push('<button type="button" class="mini" data-win="' + esc(str(win[0]) + ',' + str(win[1])) + '">定位到时间轴</button>');
    } else {
      meta.push('<span>时间窗 未记录</span>');
    }
    var frames = arr(f.frames);
    if (frames.length >= 2) meta.push('<span>帧 ' + esc(frames[0]) + ' – ' + esc(frames[1]) + '</span>');
    if (str(f.rule)) meta.push('<span class="mono">' + esc(f.rule) + '</span>');
    if (arr(f.related_hitches).length) meta.push('<span>相关卡顿 ' + arr(f.related_hitches).length + ' 处</span>');
    if (f0 && f0.window === null) meta.push('<span>无时间窗</span>');
    html += '<div class="find-meta">' + meta.join('') + '</div>';

    var ev = arr(f.evidence).filter(function (x) { return str(x).trim() !== ''; });
    if (ev.length) {
      html += '<details class="blk"><summary>证据（' + ev.length + '）</summary><ul class="ev">' +
        ev.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul></details>';
    }

    var metrics = obj(f.metrics), mkeys = Object.keys(metrics);
    if (mkeys.length) {
      html += '<div class="fmetrics">' + mkeys.map(function (k) {
        return '<span class="fm"><i>' + esc(k) + '</i>' + esc(fmtAny(metrics[k])) + '</span>';
      }).join('') + '</div>';
    }

    var advice = arr(f.advice);
    if (advice.length) {
      html += '<div class="advice-wrap"><div class="advice-hd">调试建议（' + advice.length + '）</div>';
      advice.forEach(function (a0) {
        var a = obj(a0);
        var tags = '';
        if (str(a.impact)) tags += '<span class="tag">收益 ' + esc(a.impact) + '</span>';
        if (str(a.effort)) tags += '<span class="tag">成本 ' + esc(a.effort) + '</span>';
        html += '<details class="advice"><summary><b>' + esc(str(a.title) || '建议') + '</b>' + tags + '</summary>';
        html += '<div class="advice-bd">';
        if (str(a.why)) html += '<p class="why">' + esc(a.why) + '</p>';
        var actions = arr(a.actions).filter(function (x) { return str(x).trim() !== ''; });
        if (actions.length) {
          html += '<ul class="acts">' + actions.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul>';
        }
        if (str(a.code)) html += '<pre class="code">' + esc(a.code) + '</pre>';
        html += '</div></details>';
      });
      html += '</div>';
    }
    return html + '</article>';
  }

  function renderFindings() {
    var host = el('findings');
    if (!host) return;
    var all = arr(R.findings);
    var findings = all.filter(function (f) {
      if (state.cat === 'all') return true;
      return (str(obj(f).category) || 'unknown') === state.cat;
    });
    var count = el('findCount');
    if (count) count.textContent = findings.length ? '· ' + findings.length + ' 项' : '';

    if (!findings.length) {
      host.innerHTML = '<div class="empty">' + (all.length ? '当前分类筛选下没有问题。' : '本次采集未检出可归因的问题。') + '</div>';
      return;
    }

    var groups = {}, extra = [];
    findings.forEach(function (f) {
      var p = str(obj(f).priority) || 'P2';
      if (!groups[p]) { groups[p] = []; if (PRIORITY_ORDER.indexOf(p) < 0) extra.push(p); }
      groups[p].push(f);
    });
    var order = PRIORITY_ORDER.filter(function (p) { return !!groups[p]; }).concat(extra);

    var html = '';
    order.forEach(function (p) {
      var list = groups[p].slice().sort(function (a, b) {
        return (isNum(obj(b).severity) ? obj(b).severity : 0) - (isNum(obj(a).severity) ? obj(a).severity : 0);
      });
      html += '<div class="pgroup"><div class="pgroup-hd"><span class="pbadge p-' + esc(p) + '">' + esc(p) +
        '</span><span class="muted">' + list.length + ' 项</span></div>' +
        list.map(findingCard).join('') + '</div>';
    });
    host.innerHTML = html;
  }

  /* ---------------- 归因 / 复现 / 局限 ---------------- */
  function renderAttribution() {
    var host = el('attribution');
    if (!host) return;
    var rows = arr(R.attribution).map(obj).filter(function (r) { return isNum(r.share_pct); });
    if (!rows.length) { host.innerHTML = '<div class="empty">没有可用的归因数据。</div>'; return; }
    var max = 0;
    rows.forEach(function (r) { if (r.share_pct > max) max = r.share_pct; });
    if (!(max > 0)) max = 100;
    host.innerHTML = rows.map(function (r) {
      var pct = Math.max(0, Math.min(100, r.share_pct));
      var w = Math.max(1, (pct / max) * 100);
      return '<div class="attr-row"><span class="attr-lb">' + esc(str(r.label) || str(r.category)) +
        '</span><span class="attr-bar"><i style="width:' + w.toFixed(1) + '%"></i></span>' +
        '<span class="attr-v">' + pct.toFixed(1) + '%</span></div>';
    }).join('');
  }

  function renderRepro() {
    var host = el('repro');
    if (!host) return;
    var steps = arr(obj(R.repro).steps).filter(function (s) { return str(s).trim() !== ''; });
    if (!steps.length) { host.innerHTML = '<li class="empty">未提供复现步骤。</li>'; return; }
    host.innerHTML = steps.map(function (s) { return '<li>' + esc(s) + '</li>'; }).join('');
  }

  function renderLimits() {
    var host = el('limits');
    if (!host) return;
    var lim = arr(R.limitations).filter(function (x) { return str(x).trim() !== ''; });
    var warn = arr(obj(R.source).warnings).filter(function (x) { return str(x).trim() !== ''; });
    var html = '';
    if (lim.length) {
      html += '<div class="lim-block"><div class="lim-hd">数据局限</div><ul class="lim">' +
        lim.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul></div>';
    }
    if (warn.length) {
      html += '<div class="lim-block"><div class="lim-hd">输入告警</div><ul class="lim warn">' +
        warn.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') + '</ul></div>';
    }
    host.innerHTML = html || '<div class="empty">本次采集没有记录数据局限或输入告警。</div>';
  }

  function renderFoot() {
    var host = el('foot');
    if (!host) return;
    var src = obj(R.source), tl = obj(R.timeline), bits = [];
    if (str(R.schema)) bits.push('schema ' + str(R.schema));
    if (str(src.file)) bits.push('采集文件 ' + str(src.file));
    if (str(src.path)) bits.push(str(src.path));
    if (isNum(src.lines)) bits.push('输入 ' + src.lines + ' 行');
    if (isNum(tl.decimated_from)) {
      bits.push('帧序列 原 ' + tl.decimated_from + ' 点 → 图上 ' + (isNum(tl.points) ? tl.points : '—') + ' 点');
    }
    if (str(R.generated_at)) bits.push('生成于 ' + str(R.generated_at));
    bits.push('GamePerf Monitor · 单文件离线面板');
    host.innerHTML = bits.map(function (b) { return '<span>' + esc(b) + '</span>'; }).join('');
  }

  /* ---------------- 交互 ---------------- */
  function bindGlobalClicks() {
    document.addEventListener('click', function (ev) {
      var catBtn = closest(ev.target, '[data-cat]');
      if (catBtn) {
        state.cat = catBtn.getAttribute('data-cat') || 'all';
        renderFilters();
        renderFindings();
        return;
      }
      var winBtn = closest(ev.target, '[data-win]');
      if (winBtn) {
        var parts = str(winBtn.getAttribute('data-win')).split(',');
        var a = parseFloat(parts[0]), b = parseFloat(parts[1]);
        if (isFinite(a) && isFinite(b) && b > a) {
          state.focus = [a, b];
          drawTimeline();
          var host = el('tlChart');
          if (host && host.scrollIntoView) {
            try { host.scrollIntoView({ behavior: 'smooth', block: 'center' }); }
            catch (e) { host.scrollIntoView(); }
          }
        }
      }
    });
  }

  function bindResize() {
    var timer = null;
    window.addEventListener('resize', function () {
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () {
        timer = null;
        try { drawTimeline(); } catch (e) { report('时间轴重绘失败', e); }
        try { renderNet(); } catch (e) { report('网络图重绘失败', e); }
      }, 180);
    });
  }

  function report(what, e) {
    if (window.console && window.console.error) window.console.error('[gameperf] ' + what, e);
  }

  function step(what, fn) {
    try { fn(); } catch (e) { report(what, e); }
  }

  function boot() {
    step('顶栏', renderTop);
    step('总览', renderHero);
    step('KPI', renderKpis);
    step('图例', renderLegend);
    step('指标下拉', initMetricSelect);
    step('时间轴', drawTimeline);
    step('网络', renderNet);
    step('筛选', renderFilters);
    step('问题列表', renderFindings);
    step('归因', renderAttribution);
    step('复现', renderRepro);
    step('局限', renderLimits);
    step('页脚', renderFoot);
    bindGlobalClicks();
    bindResize();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
