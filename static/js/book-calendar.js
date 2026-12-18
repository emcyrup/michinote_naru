// 上の日付でカレンダーを開き、右下の年月（2026/12）で表示月を選ぶ（2026-12-18 入れ替え）。日を押すまでは連絡帳を移動しない。
(function () {
  const byId = id => document.getElementById(id);
  const panel = byId('bk-cal-panel');
  const toggle = byId('bk-cal-toggle');
  const current = panel.dataset.day;
  const today = panel.dataset.today;
  const marked = new Set(JSON.parse(byId('bk-marked-days').textContent));
  const unread = new Set(JSON.parse(byId('bk-unread-days').textContent));
  const view = new Date(+current.slice(0, 4), +current.slice(5, 7) - 1, 1);
  const pad = n => String(n).padStart(2, '0');
  const monthTitle = (year, month) => year + '年' + month + '月';

  function draw() {
    const y = view.getFullYear(), m = view.getMonth();
    const first = view.getDay(), days = new Date(y, m + 1, 0).getDate();
    byId('bk-month').textContent = monthTitle(y, m + 1);
    const ymBtn = byId('bk-pick-ym');
    if (ymBtn) ymBtn.textContent = y + '/' + pad(m + 1);
    const grid = byId('bk-grid');
    grid.replaceChildren();
    let row = grid.insertRow();
    for (let i = 0; i < first; i++) row.insertCell();
    for (let d = 1; d <= days; d++) {
      const iso = [y, pad(m + 1), pad(d)].join('-');
      const w = (first + d - 1) % 7;
      if (w === 0 && d > 1) row = grid.insertRow();
      const a = document.createElement('a');
      a.href = '?date=' + iso;
      a.textContent = d;
      if (w === 0 || w === 6) a.classList.add(w === 0 ? 'sun' : 'sat');
      if (iso === today) a.classList.add('is-today');
      if (iso === current) {
        a.classList.add('is-cur');
        a.setAttribute('aria-current', 'date');
      }
      if (marked.has(iso) || unread.has(iso)) {
        const dot = document.createElement('i');
        dot.className = unread.has(iso) ? 'bk-dot is-unread' : 'bk-dot';
        dot.setAttribute('aria-label', unread.has(iso) ? '未確認' : '来所・連絡帳あり');
        a.append(dot);
      }
      row.insertCell().append(a);
    }
  }
  function showCalendar(open) {
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open) draw();
  }
  toggle.addEventListener('click', () => showCalendar(panel.hidden));
  byId('bk-prev').addEventListener('click', () => { view.setMonth(view.getMonth() - 1); draw(); });
  byId('bk-next').addEventListener('click', () => { view.setMonth(view.getMonth() + 1); draw(); });

  // 中央の行に吸着する年・月のホイール。タップと矢印キーでも変更できる。
  const dialog = byId('bk-picker');
  function wheel(id, min, max, unit, loop = false) {
    const el = byId(id);
    // 月は12月の下にも1月を並べ、スクロール後に中央の同じ月へ戻す。
    const count = max - min + 1;
    const offset = loop ? count : 0;
    const length = count + 2 * offset;
    el.setAttribute('aria-valuemin', min);
    el.setAttribute('aria-valuemax', max);
    for (let i = 0; i < length; i++) {
      const item = document.createElement('div');
      item.textContent = (min + i % count) + unit;
      item.setAttribute('aria-hidden', 'true');
      item.addEventListener('click', () => move(i));
      el.append(item);
    }
    const height = () => el.firstElementChild.offsetHeight;
    const index = () => Math.min(length - 1, Math.max(0, Math.round(el.scrollTop / height())));
    const value = () => min + index() % count;
    const set = n => move(offset + n - min);
    function move(i) {
      el.scrollTop = i * height();
      update();
    }
    function sync() {
      const n = value();
      el.setAttribute('aria-valuenow', n);
      el.querySelector('.active')?.classList.remove('active');
      el.children[index()].classList.add('active');
      return n;
    }
    el.addEventListener('scroll', update);
    if (loop) el.addEventListener('scrollend', () => {
      if (dialog.open && (index() < offset || index() >= offset + count)) set(value());
    });
    el.addEventListener('keydown', event => {
      const step = {ArrowUp: -1, ArrowDown: 1, PageUp: -5, PageDown: 5}[event.key];
      if (step) { event.preventDefault(); move(index() + step); }
    });
    return { set, sync, value };
  }
  const year = wheel('bk-year', 2000, 2100, '年');
  const month = wheel('bk-month-number', 1, 12, '月', true);
  function update() {
    if (dialog.open) byId('bk-selection').textContent = monthTitle(year.sync(), month.sync());
  }
  byId('bk-pick-month').addEventListener('click', () => {
    dialog.showModal();
    year.set(view.getFullYear());
    month.set(view.getMonth() + 1);
    byId('bk-year').focus({preventScroll: true});
  });
  byId('bk-reset').addEventListener('click', () => {
    year.set(+today.slice(0, 4));
    month.set(+today.slice(5, 7));
  });
  byId('bk-cancel').addEventListener('click', () => dialog.close());
  byId('bk-confirm').addEventListener('click', () => {
    view.setFullYear(year.value(), month.value() - 1, 1);
    dialog.close();
    showCalendar(true);
  });
})();
