/*
 * 日ごとの画面の日付（templates/includes/day_nav.html）。保護者アプリの連絡帳と同じ見え方（2026-12 成の要望）
 *  - 真ん中の日付（12月18日（金））を押すと、月のカレンダーを開く／閉じる。日を押すとその日へ
 *  - 右下の年月（2026/12）を押すと、年・月を回して選ぶ（決定すると、その月のカレンダーを開く）
 * 印：#dn-marks（緑）・#dn-alerts（赤）・#dn-holidays（祝日の色）に日付の並び
 */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var root = $('dn');
  if (!root) return;
  var panel = $('dn-cal'), toggle = $('dn-toggle');
  var current = root.dataset.day, today = root.dataset.today, query = root.dataset.query || '';
  function list(id) { try { var v = JSON.parse($(id).textContent); return new Set(Array.isArray(v) ? v : []); } catch (e) { return new Set(); } }
  var marks = list('dn-marks'), alerts = list('dn-alerts'), holidays = list('dn-holidays');
  var view = new Date(+current.slice(0, 4), +current.slice(5, 7) - 1, 1);
  function pad(n) { return String(n).padStart(2, '0'); }
  function title(y, m) { return y + '年' + m + '月'; }

  function draw() {
    var y = view.getFullYear(), m = view.getMonth();
    var first = view.getDay(), days = new Date(y, m + 1, 0).getDate();
    $('dn-ym').textContent = title(y, m + 1);
    var ymBtn = $('dn-pick-ym'); if (ymBtn) ymBtn.textContent = y + '/' + pad(m + 1);
    var grid = $('dn-grid');
    grid.innerHTML = '';
    var row = grid.insertRow();
    for (var i = 0; i < first; i++) row.insertCell();
    for (var d = 1; d <= days; d++) {
      var iso = [y, pad(m + 1), pad(d)].join('-'), w = (first + d - 1) % 7;
      if (w === 0 && d > 1) row = grid.insertRow();
      var a = document.createElement('a');
      a.href = '?date=' + iso + query;
      a.textContent = d;
      if (w === 0) a.classList.add('sun'); else if (w === 6) a.classList.add('sat');
      if (holidays.has(iso)) a.classList.add('hol');
      if (iso === today) a.classList.add('is-today');
      if (iso === current) { a.classList.add('is-cur'); a.setAttribute('aria-current', 'date'); }
      if (marks.has(iso) || alerts.has(iso)) {
        var dot = document.createElement('i');
        dot.className = alerts.has(iso) ? 'dn-dot is-alert' : 'dn-dot';
        a.appendChild(dot);
      }
      row.insertCell().appendChild(a);
    }
    while (row.cells.length < 7) row.insertCell();
  }
  function show(open) {
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open) draw();
  }
  toggle.addEventListener('click', function () { show(panel.hidden); });
  $('dn-prev').addEventListener('click', function () { view.setMonth(view.getMonth() - 1); draw(); });
  $('dn-next').addEventListener('click', function () { view.setMonth(view.getMonth() + 1); draw(); });

  // 年・月のホイール（真ん中の行に吸着。押す・矢印キーでも変えられる）
  var dialog = $('dn-picker');
  var picker = window.YmWheel && window.YmWheel(dialog, $('dn-year'), $('dn-month'), $('dn-sel'));
  $('dn-pick').addEventListener('click', function () {
    if (!picker || !dialog.showModal) { show(true); return; }
    dialog.showModal();
    picker.set(view.getFullYear(), view.getMonth() + 1);
  });
  $('dn-reset').addEventListener('click', function () { picker.set(+today.slice(0, 4), +today.slice(5, 7)); });
  $('dn-cancel').addEventListener('click', function () { dialog.close(); });
  $('dn-ok').addEventListener('click', function () {
    var v = picker.value();
    view = new Date(v[0], v[1] - 1, 1);
    dialog.close();
    show(true);
  });
})();
