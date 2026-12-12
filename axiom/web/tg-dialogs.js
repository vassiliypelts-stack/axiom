/* Личные переписки Telegram своего аккаунта → галочки → аудитория кампании.
   openTgDialogs({campaignId, onApplied}) — из окна «Кто в рассылке».
   Сервер: web/tg_dialogs.py. Рассылку окно не запускает. */
(function () {
  const SHOW = 600;
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const low = s => String(s || '').toLowerCase().replace(/ё/g, 'е');
  const req = async (url, body) => {
    const r = await fetch(url, body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    let d = {}; try { d = await r.json(); } catch (e) { /* пусто */ }
    if (!r.ok || d.error) throw new Error(d.error || 'Не удалось выполнить запрос.');
    return d;
  };
  const ago = iso => {
    if (!iso) return '';
    const days = Math.floor((Date.now() - new Date(iso).getTime()) / 864e5);
    return days < 1 ? 'сегодня' : days < 31 ? `${days} дн.` : days < 365 ? `${Math.floor(days / 30)} мес.` : `${Math.floor(days / 365)} г.`;
  };

  window.openTgDialogs = async function (opts = {}) {
    const modal = document.createElement('div');
    modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.5);display:flex;align-items:center;justify-content:center;z-index:9999';
    modal.innerHTML = `<div style="background:var(--bg);border-radius:12px;box-shadow:0 10px 40px rgba(0,0,0,0.3);width:min(1200px,96vw);height:90vh;display:flex;flex-direction:column">
      <div style="padding:12px 18px;border-bottom:1px solid var(--border);display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <b style="font-size:16px">Личные переписки Telegram</b>
        <label>аккаунт <select data-acc></select></label>
        <span class="hint" data-state></span><span style="flex:1"></span>
        <button data-reload title="перечитать диалоги из Telegram">↻ Обновить</button><button data-close>✕</button></div>
      <div class="ttoolbar" style="padding:8px 14px;gap:10px;flex-wrap:wrap;border-bottom:1px solid var(--border)">
        <input data-q placeholder="поиск: имя, фамилия, @ник" style="flex:1;min-width:220px">
        <label class="hint" style="display:inline-flex;gap:4px;align-items:center"><input type="checkbox" data-contacts> только из записной книжки</label>
        <label class="hint" style="display:inline-flex;gap:4px;align-items:center"><input type="checkbox" data-noarch checked> без архива</label>
        <label class="hint" style="display:inline-flex;gap:4px;align-items:center"><input type="checkbox" data-picked> только выбранные</label>
        <b data-count>выбрано: 0</b><button data-none>Снять выбор</button></div>
      <div data-list style="flex:1;overflow-y:auto"></div>
      <div style="padding:12px 18px;border-top:1px solid var(--border);display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        <span data-dest class="hint"></span>
        <button class="primary" data-import>Добавить выбранных</button>
        <span data-msg class="hint" role="status" style="flex:1;min-width:200px"></span></div></div>`;
    document.body.appendChild(modal);
    const q = s => modal.querySelector(s);
    const onKey = e => { if (e.key === 'Escape') close(); };
    const close = () => { modal.remove(); document.removeEventListener('keydown', onKey); };
    document.addEventListener('keydown', onKey);
    q('[data-close]').onclick = close;
    modal.onclick = e => { if (e.target === modal) close(); };
    const msg = (t, bad) => { const m = q('[data-msg]'); m.textContent = t; m.style.color = bad ? '#c0392b' : ''; };

    let items = [], camp = null, busy = false;
    const picked = new Map();     // tg_user_id → обращение
    const counter = () => {
      q('[data-count]').textContent = `выбрано: ${picked.size}`;
      q('[data-import]').textContent = picked.size ? `Добавить выбранных (${picked.size})` : 'Добавить выбранных';
    };
    const filtered = () => {
      const t = low(q('[data-q]').value).trim();
      return items.filter(it => {
        if (q('[data-picked]').checked && !picked.has(it.tg_user_id)) return false;
        if (q('[data-contacts]').checked && !it.contact) return false;
        if (q('[data-noarch]').checked && it.archived) return false;
        return !t || low(`${it.name} ${it.username}`).includes(t);
      });
    };
    const draw = () => {
      const rows = filtered();
      q('[data-list]').innerHTML = rows.length ? `<table style="width:100%;border-collapse:collapse">
        <thead><tr style="position:sticky;top:0;background:var(--bg);z-index:1">
          <th style="width:34px"></th><th style="text-align:left">Имя и фамилия</th><th style="text-align:left">Ник</th>
          <th style="text-align:left">Последнее сообщение</th><th style="text-align:left">Обращение</th><th style="text-align:left">AXIOM</th></tr></thead><tbody>
        ${rows.slice(0, SHOW).map(it => { const on = picked.has(it.tg_user_id); return `
          <tr data-id="${it.tg_user_id}" style="border-top:1px solid var(--border);${on ? 'background:var(--accent-soft)' : ''}">
            <td style="text-align:center"><input type="checkbox" data-pick ${on ? 'checked' : ''} ${it.block ? 'disabled' : ''}></td>
            <td style="padding:6px 8px"><b>${esc(it.name) || '<span class="hint">без имени</span>'}</b>${it.contact ? ' <span class="badge" style="font-size:10px">в книжке</span>' : ''}${it.archived ? ' <span class="badge" style="font-size:10px">архив</span>' : ''}</td>
            <td class="mono">${it.username ? '@' + esc(it.username) : '<span class="hint">—</span>'}</td>
            <td class="hint" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(it.last_text)}">${esc(ago(it.last_at))} · ${it.last_out ? 'вы: ' : ''}${esc(it.last_text)}</td>
            <td><input data-person value="${esc(picked.get(it.tg_user_id) ?? it.first_name)}" maxlength="100" style="width:130px" placeholder="как обратиться"></td>
            <td class="hint" style="${it.block ? 'color:#c0392b' : ''}">${esc(it.block || (it.crm_status ? 'есть в CRM' : 'новый'))}</td></tr>`; }).join('')}
        </tbody></table>${rows.length > SHOW ? `<div class="hint" style="padding:10px 14px">показаны первые ${SHOW} из ${rows.length} — уточните поиск</div>` : ''}`
        : `<div class="empty" style="padding:30px">${items.length ? 'ничего не найдено' : 'загружаю…'}</div>`;
      q('[data-list]').querySelectorAll('[data-id]').forEach(tr => {
        const id = +tr.dataset.id, box = tr.querySelector('[data-pick]'), inp = tr.querySelector('[data-person]');
        box.onchange = () => {
          if (box.checked) picked.set(id, inp.value.trim()); else picked.delete(id);
          tr.style.background = box.checked ? 'var(--accent-soft)' : ''; counter();
        };
        inp.oninput = () => { if (picked.has(id)) picked.set(id, inp.value.trim()); inp.style.outline = ''; };
      });
      counter();
    };
    ['[data-q]'].forEach(s => q(s).oninput = draw);
    ['[data-contacts]', '[data-noarch]', '[data-picked]'].forEach(s => q(s).onchange = draw);
    q('[data-none]').onclick = () => { picked.clear(); draw(); };

    const load = async refresh => {
      const acc = +q('[data-acc]').value; if (!acc || busy) return;
      busy = true; msg('Читаю переписки из Telegram — до минуты…'); items = []; draw();
      try {
        const d = await req('/api/tg-dialogs/list', {account_id: acc, campaign_id: opts.campaignId || null, refresh: !!refresh});
        items = d.items; picked.clear();
        q('[data-state]').textContent = `${items.length} личных диалогов`;
        msg('Отметьте галочками, кого пригласить. Обращение — как назвать человека в сообщении.');
      } catch (e) { msg(e.message, true); }
      finally { busy = false; draw(); }
    };
    q('[data-reload]').onclick = () => load(true);

    q('[data-import]').onclick = async () => {
      if (busy) return;
      if (!picked.size) { msg('Отметьте людей галочками.', true); return; }
      const selected = [...picked].map(([tg_user_id, person_name]) => ({tg_user_id, person_name}));
      const body = {account_id: +q('[data-acc]').value, campaign_id: +opts.campaignId, selected};
      if (camp && camp.status === 'running') {
        if (!confirm(`Кампания «${camp.name}» сейчас рассылает. ${selected.length} выбранным начнут уходить сообщения по её лимитам. Добавить?`)) return;
        body.allow_running = true;
      }
      busy = true; msg('Добавляю…');
      try {
        const r = await req('/api/tg-dialogs/import', body);
        const sk = r.skipped.length ? ` Пропущено ${r.skipped.length}: ${r.skipped.slice(0, 3).map(x => `${x.name} — ${x.reason}`).join('; ')}${r.skipped.length > 3 ? '…' : ''}.` : '';
        msg(`Готово: новых ${r.added}, уже были в CRM ${r.existing}.${sk}`);
        if (opts.onApplied) opts.onApplied(r);
        picked.clear(); await (async () => { busy = false; await load(false); })();
      } catch (e) { msg(e.message, true); }
      finally { busy = false; }
    };

    // ---- старт ----
    try {
      const [accs, c] = await Promise.all([req('/api/tg-dialogs/accounts'),
        opts.campaignId ? req(`/api/campaign/${+opts.campaignId}`).catch(() => null) : null]);
      camp = c;
      q('[data-dest]').innerHTML = camp ? `В кампанию <b>${esc(camp.name)}</b>${camp.status === 'running' ? ' <span style="color:#c0392b">· идёт рассылка</span>' : ''}` : '';
      const sel = q('[data-acc]');
      sel.innerHTML = accs.map(a => `<option value="${a.id}" ${a.connected ? '' : 'disabled'}>${esc(a.label)}${a.connected ? '' : ' (не подключён)'}</option>`).join('');
      const pref = accs.find(a => a.connected && /988/.test(a.phone || '')) || accs.find(a => a.connected);
      if (!pref) { msg('Ни один свой аккаунт не подключён слушателем.', true); draw(); return; }
      sel.value = pref.id;
      sel.onchange = () => load(false);
      await load(false);
    } catch (e) { msg(e.message, true); }
  };
})();
