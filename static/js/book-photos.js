/*
 * 連絡帳の写真（3 枚まで）：選ぶ → 切り取り・スタンプで編集 → 送信の欄（<input type="file" name="photos">）に入れる。
 * 編集はすべてブラウザの中（canvas）で行い、できあがった JPEG だけを送る。スタンプは写真に焼き付く（名札などを隠すため、あとから外せない）。
 * 画面の部品は templates/family/staff_book_edit.html の #bk-ph（data-max・保存済みの写真は .bk-ph-item[data-id][data-url]）
 */
(function () {
  'use strict';
  var root = document.getElementById('bk-ph');
  if (!root) return;
  var MAX = parseInt(root.dataset.max, 10) || 3, SIDE = 1600, QUALITY = 0.85;
  var form = document.getElementById('bk-form'), list = document.getElementById('bk-ph-list');
  var pick = document.getElementById('bk-ph-pick'), files = document.getElementById('bk-ph-files');
  var addBtn = document.getElementById('bk-ph-add'), note = document.getElementById('bk-ph-note');
  var canDT = (function () { try { new DataTransfer(); return true; } catch (e) { return false; } })();
  // 写真の並び：{id, url}（保存済み）か {blob, url}（これから送る）
  var items = [].map.call(list.querySelectorAll('.bk-ph-item'), function (el) { return {id: el.dataset.id, url: el.dataset.url}; });
  var dirty = false;

  function say(text) { note.textContent = text || ''; }
  function sync() {
    if (canDT) {
      var dt = new DataTransfer();
      items.forEach(function (it, i) { if (it.blob) dt.items.add(new File([it.blob], 'photo' + (i + 1) + '.jpg', {type: 'image/jpeg'})); });
      files.files = dt.files;
    }
    addBtn.hidden = items.length >= MAX;
    document.getElementById('bk-ph-count').textContent = items.length + ' / ' + MAX + ' 枚';
  }
  function markDeleted(id) {
    var h = document.createElement('input'); h.type = 'hidden'; h.name = 'photo_delete'; h.value = id; form.appendChild(h);
  }
  function draw() {
    list.innerHTML = '';
    items.forEach(function (it, i) {
      var box = document.createElement('div'); box.className = 'bk-ph-item';
      var img = document.createElement('img'); img.src = it.url; img.alt = '写真 ' + (i + 1); box.appendChild(img);
      var row = document.createElement('div'); row.className = 'bk-ph-btns';
      var ed = document.createElement('button'); ed.type = 'button'; ed.className = 'bk-ph-edit'; ed.innerHTML = '<i class="bi bi-crop"></i> 編集';
      ed.addEventListener('click', function () { edit(i); });
      var rm = document.createElement('button'); rm.type = 'button'; rm.className = 'bk-ph-del'; rm.innerHTML = '<i class="bi bi-trash"></i> はずす';
      rm.addEventListener('click', function () {
        if (!confirm('この写真をはずしますか？')) return;
        if (it.id) markDeleted(it.id);
        items.splice(i, 1); dirty = true; draw();
      });
      row.appendChild(ed); row.appendChild(rm); box.appendChild(row); list.appendChild(box);
    });
    sync();
  }
  function loadImage(src) {
    return new Promise(function (resolve, reject) {
      var img = new Image(); img.onload = function () { resolve(img); }; img.onerror = reject; img.src = src;
    });
  }
  function toCanvas(img) {
    var k = Math.min(1, SIDE / Math.max(img.naturalWidth, img.naturalHeight));
    var c = document.createElement('canvas'); c.width = Math.max(1, Math.round(img.naturalWidth * k)); c.height = Math.max(1, Math.round(img.naturalHeight * k));
    var x = c.getContext('2d'); x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height); x.drawImage(img, 0, 0, c.width, c.height);
    return c;
  }
  function toBlob(canvas) { return new Promise(function (resolve) { canvas.toBlob(resolve, 'image/jpeg', QUALITY); }); }

  addBtn.addEventListener('click', function () { pick.value = ''; pick.click(); });
  pick.addEventListener('change', function () {
    var chosen = [].slice.call(pick.files || []), room = MAX - items.length;
    say(chosen.length > room ? '写真は ' + MAX + ' 枚までです。先の ' + room + ' 枚だけ入れました。' : '');
    var chain = Promise.resolve();
    chosen.slice(0, room).forEach(function (f) {
      chain = chain.then(function () {
        var url = URL.createObjectURL(f);
        return loadImage(url).then(function (img) { return toBlob(toCanvas(img)); }).then(function (blob) {
          URL.revokeObjectURL(url);
          items.push({blob: blob, url: URL.createObjectURL(blob)}); dirty = true; draw();
        }, function () { URL.revokeObjectURL(url); say('「' + f.name + '」を開けませんでした。JPEG か PNG の写真を選んでください。'); });
      });
    });
  });

  // ---------- 編集の画面 ----------
  var ed = document.getElementById('bk-ed'), view = document.getElementById('bk-ed-canvas'), vx = view.getContext('2d');
  var st = null;      // {index, orig, base, stamps:[{type,x,y,size}], sel, mode, crop:{x,y,w,h}, pick, drag}
  var STAMPS = {
    smile: function (x, s) {
      x.beginPath(); x.arc(0, 0, s / 2, 0, 7); x.fillStyle = '#ffd84a'; x.fill(); x.lineWidth = s * .05; x.strokeStyle = '#b8860b'; x.stroke();
      x.fillStyle = '#5a3d00'; x.beginPath(); x.arc(-s * .17, -s * .1, s * .06, 0, 7); x.arc(s * .17, -s * .1, s * .06, 0, 7); x.fill();
      x.beginPath(); x.arc(0, s * .04, s * .26, .15 * Math.PI, .85 * Math.PI); x.lineWidth = s * .06; x.lineCap = 'round'; x.strokeStyle = '#5a3d00'; x.stroke();
    },
    star: function (x, s) {
      x.beginPath();
      for (var i = 0; i < 10; i++) { var r = (i % 2 ? s * .24 : s / 2), a = -Math.PI / 2 + i * Math.PI / 5; x[i ? 'lineTo' : 'moveTo'](Math.cos(a) * r, Math.sin(a) * r); }
      x.closePath(); x.fillStyle = '#ffc928'; x.fill(); x.lineWidth = s * .05; x.lineJoin = 'round'; x.strokeStyle = '#c98a00'; x.stroke();
    },
    heart: function (x, s) {
      var r = s / 2; x.beginPath(); x.moveTo(0, r * .85);
      x.bezierCurveTo(-r * 1.5, -r * .1, -r * .75, -r * 1.15, 0, -r * .4); x.bezierCurveTo(r * .75, -r * 1.15, r * 1.5, -r * .1, 0, r * .85);
      x.closePath(); x.fillStyle = '#ff7fa8'; x.fill(); x.lineWidth = s * .05; x.lineJoin = 'round'; x.strokeStyle = '#d6497a'; x.stroke();
    },
    box: function (x, s) {
      var w = s * 1.8, h = s, r = s * .15; x.beginPath();
      x.moveTo(-w / 2 + r, -h / 2); x.arcTo(w / 2, -h / 2, w / 2, h / 2, r); x.arcTo(w / 2, h / 2, -w / 2, h / 2, r);
      x.arcTo(-w / 2, h / 2, -w / 2, -h / 2, r); x.arcTo(-w / 2, -h / 2, w / 2, -h / 2, r); x.closePath();
      x.fillStyle = '#fff'; x.fill(); x.lineWidth = s * .05; x.strokeStyle = '#9aa7b8'; x.stroke();
    }
  };
  function half(sp) { return sp.type === 'box' ? {w: sp.size * .9, h: sp.size / 2} : {w: sp.size / 2, h: sp.size / 2}; }
  function paintStamps(x, stamps, k) {
    stamps.forEach(function (sp) { x.save(); x.translate(sp.x * k, sp.y * k); STAMPS[sp.type](x, sp.size * k); x.restore(); });
  }
  function scale() { return view.width / st.base.width; }
  function fit() {
    var box = document.getElementById('bk-ed-stage'), dpr = Math.min(2, window.devicePixelRatio || 1);
    var k = Math.min(box.clientWidth / st.base.width, box.clientHeight / st.base.height);
    var w = Math.max(1, Math.floor(st.base.width * k)), h = Math.max(1, Math.floor(st.base.height * k));
    view.style.width = w + 'px'; view.style.height = h + 'px'; view.width = Math.round(w * dpr); view.height = Math.round(h * dpr);
    render();
  }
  function render() {
    var k = scale();
    vx.clearRect(0, 0, view.width, view.height); vx.drawImage(st.base, 0, 0, view.width, view.height);
    paintStamps(vx, st.stamps, k);
    if (st.mode === 'stamp' && st.sel != null && st.stamps[st.sel]) {
      var sp = st.stamps[st.sel], hf = half(sp);
      vx.save(); vx.setLineDash([8, 6]); vx.lineWidth = 3; vx.strokeStyle = '#1a73e8';
      vx.strokeRect((sp.x - hf.w) * k - 4, (sp.y - hf.h) * k - 4, hf.w * 2 * k + 8, hf.h * 2 * k + 8); vx.restore();
    }
    if (st.mode === 'crop') {
      var c = st.crop;
      vx.save(); vx.fillStyle = 'rgba(0,0,0,.55)'; vx.beginPath(); vx.rect(0, 0, view.width, view.height);
      vx.rect(c.x * k, c.y * k, c.w * k, c.h * k); vx.fill('evenodd');
      vx.lineWidth = 3; vx.strokeStyle = '#fff'; vx.strokeRect(c.x * k, c.y * k, c.w * k, c.h * k);
      vx.fillStyle = '#fff'; var r = 11 * (view.width / parseFloat(view.style.width));
      [[c.x, c.y], [c.x + c.w, c.y], [c.x, c.y + c.h], [c.x + c.w, c.y + c.h]].forEach(function (p) {
        vx.beginPath(); vx.arc(p[0] * k, p[1] * k, r, 0, 7); vx.fill(); vx.strokeStyle = '#1a73e8'; vx.stroke();
      });
      vx.restore();
    }
  }
  function setMode(mode) {
    st.mode = mode;
    ed.querySelectorAll('[data-mode]').forEach(function (b) { b.classList.toggle('on', b.dataset.mode === mode); });
    ed.querySelectorAll('[data-tools]').forEach(function (p) { p.hidden = p.dataset.tools !== mode; });
    if (mode === 'crop') { var w = st.base.width, h = st.base.height; st.crop = {x: w * .1, y: h * .1, w: w * .8, h: h * .8}; }
    tools(); render();
  }
  function tools() {
    var has = st.sel != null && !!st.stamps[st.sel];
    document.getElementById('bk-ed-size').disabled = !has; document.getElementById('bk-ed-rm').disabled = !has;
    if (has) document.getElementById('bk-ed-size').value = Math.round(st.stamps[st.sel].size / Math.min(st.base.width, st.base.height) * 100);
    ed.querySelectorAll('[data-stamp]').forEach(function (b) { b.classList.toggle('on', b.dataset.stamp === st.pick); });
    document.getElementById('bk-ed-hint').textContent = st.mode === 'crop'
      ? '白い枠の角を動かして、残したいところを囲みます。「この範囲で切り取る」で、囲んだところが大きくなります。'
      : (st.pick ? '隠したいところを押すと、スタンプが付きます。付けたスタンプは、指で動かせます。' : 'スタンプを選んでから、写真の隠したいところを押します。');
  }
  function pos(e) {
    var r = view.getBoundingClientRect(), k = st.base.width / r.width;
    return {x: (e.clientX - r.left) * k, y: (e.clientY - r.top) * k, k: k};
  }
  view.addEventListener('pointerdown', function (e) {
    if (!st) return; e.preventDefault(); view.setPointerCapture(e.pointerId);
    var p = pos(e);
    if (st.mode === 'crop') {
      var c = st.crop, grab = 28 * p.k, corners = [['nw', c.x, c.y], ['ne', c.x + c.w, c.y], ['sw', c.x, c.y + c.h], ['se', c.x + c.w, c.y + c.h]], hit = null;
      corners.forEach(function (q) { if (Math.abs(p.x - q[1]) < grab && Math.abs(p.y - q[2]) < grab) hit = q[0]; });
      if (!hit && p.x > c.x && p.x < c.x + c.w && p.y > c.y && p.y < c.y + c.h) hit = 'move';
      st.drag = hit ? {kind: hit, px: p.x, py: p.y, c: {x: c.x, y: c.y, w: c.w, h: c.h}} : null;
      return;
    }
    var found = null;
    for (var i = st.stamps.length - 1; i >= 0; i--) {
      var sp = st.stamps[i], hf = half(sp), pad = 10 * p.k;
      if (Math.abs(p.x - sp.x) <= hf.w + pad && Math.abs(p.y - sp.y) <= hf.h + pad) { found = i; break; }
    }
    if (found == null && st.pick) {
      st.stamps.push({type: st.pick, x: p.x, y: p.y, size: Math.min(st.base.width, st.base.height) * .2}); found = st.stamps.length - 1;
    }
    st.sel = found;
    st.drag = found != null ? {kind: 'stamp', dx: st.stamps[found].x - p.x, dy: st.stamps[found].y - p.y} : null;
    tools(); render();
  });
  view.addEventListener('pointermove', function (e) {
    if (!st || !st.drag) return; e.preventDefault();
    var p = pos(e), d = st.drag, W = st.base.width, H = st.base.height;
    if (d.kind === 'stamp') {
      var sp = st.stamps[st.sel]; sp.x = Math.max(0, Math.min(W, p.x + d.dx)); sp.y = Math.max(0, Math.min(H, p.y + d.dy));
    } else {
      var c = st.crop, o = d.c, dx = p.x - d.px, dy = p.y - d.py, min = Math.min(W, H) * .08;
      if (d.kind === 'move') { c.x = Math.max(0, Math.min(W - o.w, o.x + dx)); c.y = Math.max(0, Math.min(H - o.h, o.y + dy)); }
      else {
        var x1 = o.x, y1 = o.y, x2 = o.x + o.w, y2 = o.y + o.h;
        if (d.kind.indexOf('w') >= 0) x1 = Math.max(0, Math.min(x2 - min, o.x + dx)); else x2 = Math.min(W, Math.max(x1 + min, o.x + o.w + dx));
        if (d.kind.indexOf('n') >= 0) y1 = Math.max(0, Math.min(y2 - min, o.y + dy)); else y2 = Math.min(H, Math.max(y1 + min, o.y + o.h + dy));
        c.x = x1; c.y = y1; c.w = x2 - x1; c.h = y2 - y1;
      }
    }
    render();
  });
  ['pointerup', 'pointercancel'].forEach(function (n) { view.addEventListener(n, function () { if (st) st.drag = null; }); });

  ed.querySelectorAll('[data-mode]').forEach(function (b) { b.addEventListener('click', function () { setMode(b.dataset.mode); }); });
  ed.querySelectorAll('[data-stamp]').forEach(function (b) {
    b.addEventListener('click', function () { st.pick = st.pick === b.dataset.stamp ? null : b.dataset.stamp; tools(); });
    var c = b.querySelector('canvas'), x = c.getContext('2d'); x.translate(c.width / 2, c.height / 2);
    STAMPS[b.dataset.stamp](x, b.dataset.stamp === 'box' ? c.height * .5 : c.height * .8);
  });
  document.getElementById('bk-ed-size').addEventListener('input', function () {
    if (st.sel == null) return; st.stamps[st.sel].size = Math.min(st.base.width, st.base.height) * this.value / 100; render();
  });
  document.getElementById('bk-ed-rm').addEventListener('click', function () {
    if (st.sel == null) return; st.stamps.splice(st.sel, 1); st.sel = null; tools(); render();
  });
  document.getElementById('bk-ed-cut').addEventListener('click', function () {
    var c = st.crop, x0 = Math.round(c.x), y0 = Math.round(c.y), w = Math.max(1, Math.round(c.w)), h = Math.max(1, Math.round(c.h));
    var n = document.createElement('canvas'); n.width = w; n.height = h; n.getContext('2d').drawImage(st.base, x0, y0, w, h, 0, 0, w, h);
    st.base = n; st.stamps.forEach(function (sp) { sp.x -= x0; sp.y -= y0; });
    st.stamps = st.stamps.filter(function (sp) { return sp.x > -sp.size && sp.y > -sp.size && sp.x < w + sp.size && sp.y < h + sp.size; });
    st.sel = null; st.changed = true; setMode('stamp'); fit();
  });
  document.getElementById('bk-ed-reset').addEventListener('click', function () {
    if (!confirm('この編集をやり直して、開いたときの写真に戻しますか？')) return;
    st.base = st.orig; st.stamps = []; st.sel = null; st.changed = false; setMode('stamp'); fit();
  });
  function close() { ed.hidden = true; document.body.classList.remove('bk-ed-open'); st = null; }
  document.getElementById('bk-ed-cancel').addEventListener('click', function () {
    if ((st.changed || st.stamps.length) && !confirm('編集をやめますか？（この画面で変えたところは残りません）')) return;
    close();
  });
  document.getElementById('bk-ed-ok').addEventListener('click', function () {
    if (!st.changed && !st.stamps.length) { close(); return; }
    var out = document.createElement('canvas'); out.width = st.base.width; out.height = st.base.height;
    var x = out.getContext('2d'); x.drawImage(st.base, 0, 0); paintStamps(x, st.stamps, 1);
    var i = st.index;
    toBlob(out).then(function (blob) {
      var it = items[i];
      if (it.id) markDeleted(it.id); else URL.revokeObjectURL(it.url);
      items[i] = {blob: blob, url: URL.createObjectURL(blob)}; dirty = true; close(); draw();
    });
  });
  window.addEventListener('resize', function () { if (st) fit(); });
  function edit(i) {
    loadImage(items[i].url).then(function (img) {
      var c = toCanvas(img);
      st = {index: i, orig: c, base: c, stamps: [], sel: null, mode: 'stamp', crop: null, pick: null, drag: null, changed: false};
      ed.hidden = false; document.body.classList.add('bk-ed-open'); setMode('stamp'); fit();
    }, function () { say('写真を開けませんでした。'); });
  }

  // 送信：ファイルの欄に入れられない古いブラウザでは、ここで写真を付けて送る
  form.addEventListener('submit', function (e) {
    dirty = false;
    if (canDT || !items.some(function (it) { return it.blob; })) return;
    e.preventDefault();
    var fd = new FormData(form);
    if (e.submitter && e.submitter.name) fd.set(e.submitter.name, e.submitter.value);
    fd.delete('photos');
    items.forEach(function (it, i) { if (it.blob) fd.append('photos', it.blob, 'photo' + (i + 1) + '.jpg'); });
    fetch(form.action || location.href, {method: 'POST', body: fd, credentials: 'same-origin'}).then(function (r) {
      if (r.redirected) { location.href = r.url; return; }
      return r.text().then(function (html) { document.open(); document.write(html); document.close(); });
    }).catch(function () { say('つながりませんでした。もう一度お試しください。'); });
  });
  window.addEventListener('beforeunload', function (e) { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
  window.bkPhotos = {count: function () { return items.length; }};
  draw();
})();
