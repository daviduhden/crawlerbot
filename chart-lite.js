/* chart-lite.js — minimal self-hosted canvas chart renderer.
 *
 * Provides the small subset of the Chart.js API used by the dashboard:
 *   new Chart(ctx, {type, data, options})
 *   chart.data.labels / chart.data.datasets / chart.update()
 *
 * Supported types: line, bar (including indexAxis: 'y' horizontal bars) and
 * doughnut (pie is treated as an alias). It intentionally ignores advanced
 * Chart.js options such as tooltips, legends, cutout, borderRadius, tension
 * and animation; callers configure colors/scales directly on datasets and
 * options. No external dependencies, no network requests, no tracking.
 */
(function () {
  'use strict';
  if (window.Chart) return;

  function cssVar(name, fallback) {
    try {
      var v = getComputedStyle(document.documentElement).getPropertyValue(name);
      return (v && v.trim()) || fallback;
    } catch (e) { return fallback; }
  }

  // Accepts either a canvas or a Chart.js-like 2d context (ctx.canvas) and
  // installs a resize hook once per canvas instance.
  function Chart(target, config) {
    var canvas = target && target.canvas ? target.canvas : target;
    if (!canvas || !canvas.getContext) return;
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.config = config || {};
    this.type = this.config.type || 'line';
    this.data = this.config.data || { labels: [], datasets: [] };
    this.options = this.config.options || {};
    var self = this;
    if (!canvas.__chartLiteResize) {
      canvas.__chartLiteResize = function () { self._schedule(); };
      window.addEventListener('resize', canvas.__chartLiteResize);
    }
    this.render();
  }

  // Coalesce resize events into one animation-frame render; charts are never
  // destroyed/removed, so the listener lives for the page lifetime.
  Chart.prototype._schedule = function () {
    var self = this;
    if (self._raf) return;
    self._raf = requestAnimationFrame(function () {
      self._raf = null;
      self.render();
    });
  };

  Chart.prototype.update = function () { this.render(); };

  // Size the backing store to CSS pixels * devicePixelRatio (capped at 2) and
  // draw in CSS-pixel coordinates so charts stay sharp on HiDPI screens.
  Chart.prototype.render = function () {
    var canvas = this.canvas, ctx = this.ctx;
    var parent = canvas.parentElement;
    var cssW = canvas.clientWidth || (parent && parent.clientWidth) || 520;
    var cssH = canvas.clientHeight || (parent && parent.clientHeight) || 240;
    if (cssW < 10) cssW = 520;
    if (cssH < 10) cssH = 240;
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(cssW * dpr) || canvas.height !== Math.round(cssH * dpr)) {
      canvas.width = Math.round(cssW * dpr);
      canvas.height = Math.round(cssH * dpr);
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    var data = this.data || {};
    var labels = Array.isArray(data.labels) ? data.labels : [];
    var datasets = Array.isArray(data.datasets) ? data.datasets : [];
    if (this.type === 'doughnut' || this.type === 'pie') {
      this._renderDoughnut(ctx, cssW, cssH, labels, datasets);
    } else {
      this._renderCartesian(ctx, cssW, cssH, labels, datasets);
    }
  };

  // Uses only the first dataset. Empty/zero totals draw a neutral ring
  // instead of an empty pie; the center hole is filled with the theme --bg.
  Chart.prototype._renderDoughnut = function (ctx, w, h, labels, datasets) {
    var ds = datasets[0] || {};
    var vals = Array.isArray(ds.data) ? ds.data.map(function (v) { return Number(v) || 0; }) : [];
    var colors = Array.isArray(ds.backgroundColor) ? ds.backgroundColor : [];
    var total = vals.reduce(function (a, b) { return a + b; }, 0);
    var cx = w / 2, cy = h / 2;
    var r = Math.max(20, Math.min(w, h) / 2 - 16);
    var inner = r * 0.55;
    if (!total) {
      ctx.strokeStyle = 'rgba(255,255,255,0.12)';
      ctx.lineWidth = r - inner;
      ctx.beginPath();
      ctx.arc(cx, cy, (r + inner) / 2, 0, Math.PI * 2);
      ctx.stroke();
      return;
    }
    var start = -Math.PI / 2;
    for (var i = 0; i < vals.length; i++) {
      var frac = vals[i] / total;
      if (frac <= 0) continue;
      var end = start + frac * Math.PI * 2;
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.arc(cx, cy, r, start, end);
      ctx.closePath();
      ctx.fillStyle = colors[i % Math.max(1, colors.length)] || ('hsl(' + ((i * 67) % 360) + ',65%,55%)');
      ctx.fill();
      start = end;
    }
    ctx.beginPath();
    ctx.arc(cx, cy, inner, 0, Math.PI * 2);
    ctx.fillStyle = cssVar('--bg', '#051829');
    ctx.fill();
  };

  // Shared line/bar renderer. Handles vertical and horizontal bars, filled
  // lines, a 5-tick Y scale (domain always includes 0 for non-negative data),
  // sparse X labels and fixed-width truncation for long names.
  Chart.prototype._renderCartesian = function (ctx, w, h, labels, datasets) {
    var self = this;
    var padL = 42, padR = 12, padT = 12, padB = 44;
    var plotW = Math.max(10, w - padL - padR);
    var plotH = Math.max(10, h - padT - padB);
    var allVals = [];
    datasets.forEach(function (ds) {
      (ds.data || []).forEach(function (v) { allVals.push(Number(v) || 0); });
    });
    var maxV = Math.max.apply(null, allVals.concat([1]));
    var minV = Math.min.apply(null, allVals.concat([0]));
    if (minV > 0) minV = 0;
    var span = (maxV - minV) || 1;

    ctx.font = '11px system-ui, sans-serif';
    ctx.fillStyle = 'rgba(156,163,175,0.9)';
    ctx.strokeStyle = 'rgba(255,255,255,0.08)';
    ctx.lineWidth = 1;
    for (var g = 0; g <= 4; g++) {
      var gy = padT + (plotH * g) / 4;
      ctx.beginPath();
      ctx.moveTo(padL, gy);
      ctx.lineTo(padL + plotW, gy);
      ctx.stroke();
      var tickVal = maxV - (span * g) / 4;
      ctx.fillText(String(Math.round(tickVal)), 4, gy + 4);
    }

    var n = Math.max(1, labels.length);
    var step = plotW / n;
    var labelEvery = Math.max(1, Math.ceil(n / 8));

    var horizontal = self.options && self.options.indexAxis === 'y';
    datasets.forEach(function (ds, di) {
      var vals = Array.isArray(ds.data) ? ds.data.map(function (v) { return Number(v) || 0; }) : [];
      var color = ds.borderColor || ds.backgroundColor || '#38bdf8';
      if (self.type === 'bar' && horizontal) {
        // Horizontal bars: one row per value, scaled against the dataset's
        // own maximum, with category labels drawn on the left. This path
        // finishes the current dataset and skips the shared X-axis labels.
        var maxVal = Math.max.apply(null, vals.concat([1]));
        for (var i = 0; i < vals.length; i++) {
          var barH = Math.max(2, (plotH / Math.max(1, vals.length)) * 0.65);
          var y = padT + (i * plotH) / Math.max(1, vals.length);
          var bw = (vals[i] / maxVal) * plotW;
          ctx.fillStyle = ds.backgroundColor || color;
          ctx.fillRect(padL, y, Math.max(1, bw), barH);
          ctx.fillStyle = 'rgba(156,163,175,0.9)';
          var name = String(labels[i] == null ? '' : labels[i]);
          if (name.length > 18) name = name.slice(0, 17) + '…';
          ctx.fillText(name, 4, y + barH);
        }
        return;
      }
      if (self.type === 'bar') {
        var barW = Math.max(1, (step * 0.7) / Math.max(1, datasets.length));
        for (var bi = 0; bi < vals.length; bi++) {
          var bh = ((vals[bi] - minV) / span) * plotH;
          var bx = padL + bi * step + (step - barW * datasets.length) / 2 + di * barW;
          ctx.fillStyle = ds.backgroundColor || color;
          ctx.fillRect(bx, padT + plotH - bh, barW, bh);
        }
      } else {
        ctx.beginPath();
        ctx.strokeStyle = color;
        ctx.lineWidth = ds.borderWidth || 2;
        ctx.fillStyle = ds.backgroundColor || 'transparent';
        for (var li = 0; li < vals.length; li++) {
          var x = padL + step * (li + 0.5);
          var y2 = padT + plotH - ((vals[li] - minV) / span) * plotH;
          if (li === 0) ctx.moveTo(x, y2); else ctx.lineTo(x, y2);
        }
        ctx.stroke();
        if (ds.fill) {
          ctx.lineTo(padL + step * (vals.length - 0.5), padT + plotH);
          ctx.lineTo(padL + step * 0.5, padT + plotH);
          ctx.closePath();
          ctx.fill();
        }
      }
    });

    ctx.fillStyle = 'rgba(156,163,175,0.9)';
    for (var lx = 0; lx < labels.length; lx += labelEvery) {
      var txt = String(labels[lx] == null ? '' : labels[lx]);
      if (txt.length > 10) txt = txt.slice(0, 9) + '…';
      var x2 = padL + step * (lx + 0.5) - 16;
      ctx.fillText(txt, Math.max(padL, x2), h - 16);
    }
  };

  window.Chart = Chart;
})();
