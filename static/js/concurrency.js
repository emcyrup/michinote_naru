/*
 * 複数の職員が同じ画面を同時に編集したときの競合対策（画面側）
 *  - form[data-concurrency="種類:ID"] を開いている間、サーバーに「編集中」を知らせ、
 *    同じものを開いている他の職員がいればフォームの先頭に表示する
 *  - 保存の直前にサーバーの版を確かめ、開いたあとに他の職員が保存していれば確認する
 *  - data-concurrency-lazy を付けたフォームは、入力を始めたときから「編集中」を知らせる
 *  - data-concurrency-ask を付けたフォームは、開いたときにほかの職員が編集中なら
 *    「○○さんが編集中です。続けて編集しますか？」と聞く（いいえ → data-concurrency-back の画面へ戻る）
 */
(function () {
  var URL = document.body.getAttribute('data-editing-url');
  if (!URL) return;
  var TOUCH_INTERVAL = 45000;

  function csrf() {
    var m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var i = document.querySelector('input[name=csrfmiddlewaretoken]');
    return i ? i.value : '';
  }
  function target(form) {
    var v = form.getAttribute('data-concurrency');
    if (!v) return null;
    var p = v.split(':');
    if (!p[1] || p[1] === '0' || p[1] === 'None') return null;
    return { kind: p[0], id: p[1] };
  }
  function post(data, beacon) {
    if (beacon && navigator.sendBeacon) {
      var fd = new FormData();
      Object.keys(data).forEach(function (k) { fd.append(k, data[k]); });
      fd.append('csrfmiddlewaretoken', csrf());
      navigator.sendBeacon(URL, fd);
      return Promise.resolve(null);
    }
    return fetch(URL, { method: 'POST', body: new URLSearchParams(data), credentials: 'same-origin',
      headers: { 'X-CSRFToken': csrf(), 'Content-Type': 'application/x-www-form-urlencoded' } })
      .then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
  }
  function banner(form, others) {
    var el = form.querySelector('.editing-banner');
    if (!others || !others.length) { if (el) el.remove(); return; }
    if (!el) {
      el = document.createElement('div');
      el.className = 'editing-banner';
      var host = form.querySelector('.modal-body') || form;
      host.insertBefore(el, host.firstChild);
    }
    var names = others.map(function (o) { return o.name + '（' + o.since + ' から）'; }).join('、');
    // 名前は文字として入れる（職員の表示名に記号が入っていても、画面の部品として解釈させない）
    el.textContent = '';
    var icon = document.createElement('i');
    icon.className = 'bi bi-people-fill me-1';
    el.appendChild(icon);
    el.appendChild(document.createTextNode(names + ' も同じ画面を編集中です。同時に保存すると、あとから保存するときに確認が出ます。'));
  }
  function watch(form) {
    var t = target(form);
    if (!t || form._editingTimer) return;
    var tick = function () {
      post({ action: 'touch', kind: t.kind, id: t.id }).then(function (d) { if (d) banner(form, d.others); });
    };
    tick();
    form._editingTimer = setInterval(tick, TOUCH_INTERVAL);
  }
  function unwatch(form, beacon) {
    var t = target(form);
    if (!t || !form._editingTimer) return;
    clearInterval(form._editingTimer);
    form._editingTimer = null;
    post({ action: 'release', kind: t.kind, id: t.id }, beacon);
  }
  function check(form) {
    var t = target(form);
    var mine = form.querySelector('input[name=version]');
    if (!t || !mine) return Promise.resolve(true);
    return fetch(URL + '?kind=' + encodeURIComponent(t.kind) + '&id=' + encodeURIComponent(t.id), { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || d.version === mine.value) return true;
        var ok = window.confirm('この画面を開いたあとに、他の職員が ' + (d.updated_at || '') + ' に保存しています。\n' +
          'そのまま保存すると、その職員の内容を上書きします。\n\n' +
          'OK：上書きして保存する　／　キャンセル：保存をやめる（画面を開き直して最新の内容を確認してください）');
        if (!ok) return false;
        var f = form.querySelector('input[name=force_save]');
        if (!f) { f = document.createElement('input'); f.type = 'hidden'; f.name = 'force_save'; form.appendChild(f); }
        f.value = '1';
        return true;
      }).catch(function () { return true; });
  }
  function init() {
    document.querySelectorAll('form[data-concurrency]').forEach(function (form) {
      var modal = form.closest('.modal');
      if (form.hasAttribute('data-concurrency-ask')) {
        askThenWatch(form);
      } else if (form.hasAttribute('data-concurrency-lazy')) {
        // 一覧に並んだ編集フォームなど：開いただけでは「編集中」にせず、入力を始めたときから知らせる
        var start = function () { watch(form); form.removeEventListener('focusin', start); form.removeEventListener('input', start); };
        form.addEventListener('focusin', start);
        form.addEventListener('input', start);
      } else if (modal) {
        modal.addEventListener('shown.bs.modal', function () { watch(form); });
        modal.addEventListener('hidden.bs.modal', function () { unwatch(form); });
      } else {
        watch(form);
      }
      form.addEventListener('submit', function (e) {
        if (form.dataset.concurrencyOk || form.hasAttribute('x-data')) return;   // Alpine のフォームは submitForm 側で確認する
        e.preventDefault();
        var submitter = e.submitter;
        check(form).then(function (ok) {
          if (!ok) return;
          form.dataset.concurrencyOk = '1';
          if (form.requestSubmit) form.requestSubmit(submitter || undefined); else form.submit();
        });
      });
    });
    window.addEventListener('pagehide', function () {
      document.querySelectorAll('form[data-concurrency]').forEach(function (f) { unwatch(f, true); });
    });
  }
  // 開いたときの確認（はい／いいえ）。画面の部品は文字として入れる（職員の表示名に記号が入っていても解釈させない）
  function askOpen(form, others) {
    return new Promise(function (resolve) {
      var back = document.createElement('div');
      back.className = 'editing-ask';
      back.setAttribute('role', 'dialog'); back.setAttribute('aria-modal', 'true');
      var box = document.createElement('div'); box.className = 'editing-ask-box';
      var icon = document.createElement('div'); icon.className = 'editing-ask-icon';
      icon.innerHTML = '<i class="bi bi-people-fill"></i>';
      var msg = document.createElement('div'); msg.className = 'editing-ask-msg';
      var names = others.map(function (o) { return o.name + ' さん（' + o.since + ' から）'; }).join('、');
      msg.appendChild(document.createTextNode('ほかのユーザーが編集中です。'));
      var who = document.createElement('div'); who.className = 'editing-ask-who'; who.textContent = names;
      var q = document.createElement('div'); q.className = 'editing-ask-q'; q.textContent = '続けて編集しますか？';
      var note = document.createElement('div'); note.className = 'editing-ask-note';
      note.textContent = '続けると、同じ連絡帳を 2 人で書くことになります。あとから保存する人には、上書きしてよいかの確認が出ます。';
      if (!form.hasAttribute('data-concurrency-back')) note.textContent = '続けると、同じ画面を 2 人で編集することになります。あとから保存する人には、上書きしてよいかの確認が出ます。';
      var btns = document.createElement('div'); btns.className = 'editing-ask-btns';
      var no = document.createElement('button'); no.type = 'button'; no.className = 'btn btn-outline-secondary'; no.textContent = 'いいえ';
      var yes = document.createElement('button'); yes.type = 'button'; yes.className = 'btn btn-primary'; yes.textContent = 'はい';
      btns.appendChild(no); btns.appendChild(yes);
      [icon, msg, who, q, note, btns].forEach(function (el) { box.appendChild(el); });
      back.appendChild(box); document.body.appendChild(back);
      document.body.classList.add('editing-ask-open');
      yes.focus();
      function done(v) { back.remove(); document.body.classList.remove('editing-ask-open'); resolve(v); }
      yes.addEventListener('click', function () { done(true); });
      no.addEventListener('click', function () { done(false); });
    });
  }
  function askThenWatch(form) {
    var t = target(form);
    if (!t) return;
    fetch(URL + '?kind=' + encodeURIComponent(t.kind) + '&id=' + encodeURIComponent(t.id), { credentials: 'same-origin' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) {
        if (!d || !d.others || !d.others.length) { watch(form); return; }
        askOpen(form, d.others).then(function (go) {
          if (go) { watch(form); return; }
          var to = form.getAttribute('data-concurrency-back');
          if (to) location.href = to; else history.back();
        });
      })
      .catch(function () { watch(form); });
  }
  window.Concurrency = { check: check, watch: watch, unwatch: unwatch };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
