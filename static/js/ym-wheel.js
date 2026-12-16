/*
 * 年・月を回して選ぶ部品（保護者アプリの連絡帳と同じ）。日ごとの画面（day-calendar.js）と予定（月の画面）で使う。
 * YmWheel(dialog, 年の要素, 月の要素, 選んだ年月を出す要素) → {set(年, 月), value() → [年, 月]}
 */
(function () {
  'use strict';
  function wheel(dialog, el, min, max, unit, loop, onChange) {
    var count = max - min + 1, offset = loop ? count : 0, length = count + 2 * offset;
    el.setAttribute('aria-valuemin', min); el.setAttribute('aria-valuemax', max);
    el.innerHTML = '';
    for (var i = 0; i < length; i++) {
      var item = document.createElement('div');
      item.textContent = (min + i % count) + unit;
      item.setAttribute('aria-hidden', 'true');
      item.addEventListener('click', (function (k) { return function () { move(k); }; })(i));
      el.appendChild(item);
    }
    function h() { return el.firstElementChild.offsetHeight || 44; }
    function index() { return Math.min(length - 1, Math.max(0, Math.round(el.scrollTop / h()))); }
    function value() { return min + index() % count; }
    function move(i) { el.scrollTop = i * h(); onChange(); }
    function set(n) { move(offset + n - min); }
    function sync() {
      var n = value();
      el.setAttribute('aria-valuenow', n);
      var on = el.querySelector('.active'); if (on) on.classList.remove('active');
      el.children[index()].classList.add('active');
      return n;
    }
    var timer = null;
    el.addEventListener('scroll', function () {
      onChange();
      if (!loop) return;
      clearTimeout(timer);
      timer = setTimeout(function () {         // 月は 12 月の下にも 1 月を並べてあるので、止まったら真ん中の同じ月へ戻す
        if (dialog.open && (index() < offset || index() >= offset + count)) set(value());
      }, 160);
    });
    el.addEventListener('keydown', function (e) {
      var step = { ArrowUp: -1, ArrowDown: 1, PageUp: -5, PageDown: 5 }[e.key];
      if (step) { e.preventDefault(); move(index() + step); }
    });
    return { set: set, sync: sync, value: value };
  }
  window.YmWheel = function (dialog, yearEl, monthEl, selEl) {
    var y, m;
    function update() { if (dialog.open && y && m) selEl.textContent = y.sync() + '年' + m.sync() + '月'; }
    y = wheel(dialog, yearEl, 2000, 2100, '年', false, update);
    m = wheel(dialog, monthEl, 1, 12, '月', true, update);
    return {
      set: function (year, month) { y.set(year); m.set(month); update(); yearEl.focus({ preventScroll: true }); },
      value: function () { return [y.value(), m.value()]; }
    };
  };
})();
