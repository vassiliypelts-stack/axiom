/* Раздел «Игра»: план месяца → норма дня с очками → вечерняя рефлексия.
   Сервер — web/game.py. Подключается отдельным <script> после основного: регистрирует
   пункт меню (первым в «Главной») и view, затем перерисовывает меню/открывает #game. */
(function () {
  const STYLE = `
  .gm{display:flex;flex-direction:column;gap:14px;max-width:1200px}
  .gm-top{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
  .gm-tile{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:14px 16px}
  .gm-tile .v{font-size:28px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.1}
  .gm-tile .k{color:var(--muted);font-size:12px;margin-top:4px}
  .gm-bar{height:8px;border-radius:6px;background:var(--panel2);overflow:hidden;margin-top:10px;position:relative}
  .gm-bar>i{position:absolute;left:0;top:0;bottom:0;background:var(--accent);border-radius:6px}
  .gm-bar>b{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--text);opacity:.5}
  .gm-card{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:14px 16px}
  .gm-card h3{margin:0 0 10px;font-size:15px;display:flex;align-items:center;gap:8px}
  .gm-card h3 .sp{flex:1}
  .gm-cols{display:grid;grid-template-columns:3fr 2fr;gap:14px}
  @media (max-width:900px){.gm-cols{grid-template-columns:1fr}}
  .gm-blk{font-size:11px;text-transform:uppercase;letter-spacing:1px;color:var(--muted);font-weight:700;margin:12px 0 4px}
  .gm-row{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--border)}
  .gm-row:last-child{border-bottom:0}
  .gm-row .t{flex:1;min-width:0}
  .gm-row .t small{color:var(--muted);display:block;font-size:11px}
  .gm-row.done .t{color:var(--green)}
  .gm-pips{display:flex;gap:3px}
  .gm-pips i{width:12px;height:12px;border-radius:3px;background:var(--panel2);border:1px solid var(--border)}
  .gm-pips i.on{background:var(--green);border-color:var(--green)}
  .gm-pips i.over{background:var(--accent2);border-color:var(--accent2)}
  .gm-cnt{font-variant-numeric:tabular-nums;font-weight:700;min-width:44px;text-align:center}
  .gm-btn{width:30px;height:30px;border-radius:8px;font-size:16px;padding:0}
  .gm-crm{font-size:10px;padding:1px 6px;border-radius:10px;background:var(--accent-soft);color:var(--accent-ink)}
  .gm-banner{border-left:3px solid var(--accent2);background:var(--panel2);padding:10px 14px;border-radius:8px}
  .gm-banner b{display:block;font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:1px;margin-bottom:2px}
  .gm-f label{display:block;font-size:12px;color:var(--muted);margin:10px 0 4px}
  .gm-f textarea,.gm-f input{width:100%;box-sizing:border-box}
  .gm-f textarea{min-height:58px;resize:vertical}
  .gm-goal{display:flex;align-items:center;gap:10px;padding:7px 0;border-bottom:1px solid var(--border)}
  .gm-goal:last-child{border-bottom:0}
  .gm-goal .t{flex:1}
  .gm-cal{display:grid;grid-template-columns:repeat(7,1fr);gap:4px}
  .gm-cal div{aspect-ratio:1.6;border-radius:6px;background:var(--panel2);font-size:11px;display:flex;align-items:center;justify-content:center;color:var(--muted);cursor:pointer;border:1px solid transparent}
  .gm-cal div.closed{background:var(--green-soft);color:var(--green);font-weight:700}
  .gm-cal div.part{background:var(--accent-soft);color:var(--accent-ink)}
  .gm-cal div.sun{opacity:.45}
  .gm-cal div.cur{border-color:var(--accent)}
  .gm-cal div.fut{opacity:.35;cursor:default}
  .gm-nav{display:flex;align-items:center;gap:8px}
  .gm-ed{width:100%;border-collapse:collapse;font-size:13px}
  .gm-ed td{padding:4px}
  .gm-ed input,.gm-ed select{width:100%;box-sizing:border-box}
  .gm-hint{color:var(--muted);font-size:12px}
  `;
  const esc2 = s => (s == null ? '' : String(s)).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const rub = n => (Math.round(n || 0)).toLocaleString('ru-RU') + ' ₽';
  const BLOCKS = {delivery:'🛠 Внедрение — сначала это', leadgen:'🎣 Лидген', sales:'🤝 Продажи'};
  const post = (u, b) => fetch(u, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(b)})
    .then(r => r.json()).then(d => { if (d.error) throw new Error(d.error); return d; });
  let DAY = null;

  function addDays(d, n) { const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() + n); return x.toISOString().slice(0, 10); }
  function dayLabel(d) { return new Date(d + 'T12:00:00').toLocaleDateString('ru-RU', {weekday:'short', day:'numeric', month:'long'}); }

  async function viewGame(v) {
    if (!document.getElementById('gm-style')) {
      const st = document.createElement('style'); st.id = 'gm-style'; st.textContent = STYLE; document.head.appendChild(st);
    }
    const b = await fetch('/api/game/board' + (DAY ? '?day=' + DAY : '')).then(r => r.json());
    if (b.error) throw new Error(b.error);
    render(v, b);
  }

  function render(v, b) {
    DAY = b.day;
    const isToday = b.day === b.today;
    const pct = b.norm ? Math.min(100, Math.round(b.points / b.norm * 100)) : 0;
    const m = b.money, plan = b.plan;
    const mPct = plan.money_goal ? Math.min(100, m.in / plan.money_goal * 100) : 0;
    const pacePct = plan.money_goal ? Math.min(100, m.pace / plan.money_goal * 100) : 0;
    const lv = b.level;
    const lvPct = lv.next ? Math.round((b.month_points - lv.from) / (lv.next - lv.from) * 100) : 100;
    const p = b.prev_reflection;

    const byBlock = {};
    b.actions.forEach(a => (byBlock[a.block] = byBlock[a.block] || []).push(a));
    const rows = Object.keys(BLOCKS).filter(k => byBlock[k]).map(k => `<div class="gm-blk">${BLOCKS[k]}</div>` +
      byBlock[k].map(a => {
        const tgt = a.daily_target || 0, n = a.total;
        const pips = Array.from({length: Math.max(tgt, n)}, (_, i) => `<i class="${i < Math.min(n, tgt) ? 'on' : (i >= tgt ? 'over' : '')}"></i>`).join('');
        return `<div class="gm-row ${tgt && n >= tgt ? 'done' : ''}">
          <div class="t">${esc2(a.title)} ${a.auto ? `<span class="gm-crm" title="засчитано из CRM: переходы сделок в этап">CRM +${a.auto}</span>` : ''}
            <small>${a.points} очк. за шт.${tgt ? ` · норма ${tgt}` : ''}</small></div>
          <div class="gm-pips">${pips}</div>
          <button class="gm-btn" data-tick="${a.key}" data-d="-1" title="убрать">−</button>
          <div class="gm-cnt">${n}${tgt ? '/' + tgt : ''}</div>
          <button class="gm-btn primary" data-tick="${a.key}" data-d="1" title="сделал">+</button></div>`;
      }).join('')).join('');

    const goals = plan.goals.length ? plan.goals.map(g => {
      const c = g.count || 1, ok = g.got >= c;
      return `<div class="gm-goal"><span>${ok ? '✅' : '⬜'}</span><div class="t">${esc2(g.title)}
        <div class="gm-hint">${g.amount ? rub(g.amount) : ''}${g.crm_won ? ` · из CRM: ${g.crm_won}` : ''}</div></div>
        <b>${g.got}/${c}</b></div>`;
    }).join('') : `<div class="gm-hint">План месяца не задан — нажми «Изменить» и внеси цели из «Лучшего месяца».</div>`;

    const first = new Date(b.month + '-01T12:00:00').getDay(); // 0=вс
    const pad = (first + 6) % 7;
    const cal = '<div class="gm-cal">' + ['пн','вт','ср','чт','пт','сб','вс'].map(x => `<span class="gm-hint" style="text-align:center">${x}</span>`).join('') +
      '<span></span>'.repeat(pad) + b.calendar.map(c => `<div data-day="${c.day}" class="${c.closed ? 'closed' : (c.points ? 'part' : '')} ${c.sunday ? 'sun' : ''} ${c.day === b.day ? 'cur' : ''} ${c.future ? 'fut' : ''}" title="${c.points} очков">${+c.day.slice(8)}</div>`).join('') + '</div>';

    const r = b.reflection || {};
    v.innerHTML = `<div class="gm">
      <div class="gm-nav"><button data-nav="-1">‹</button><b>${dayLabel(b.day)}</b><button data-nav="1" ${isToday ? 'disabled' : ''}>›</button>
        ${isToday ? '' : '<button data-nav="0">сегодня</button>'}<span style="flex:1"></span>
        <span class="gm-hint">${b.closed ? '✅ день закрыт' : (b.delivery_ok ? 'внедрение сделано — добирай очки продаж' : 'сначала внедрение')}</span></div>

      ${p && (p.better || p.tomorrow) && isToday ? `<div class="gm-banner"><b>Вчера (${dayLabel(p.day)}) решил</b>
        ${p.better ? `📌 ${esc2(p.better)}<br>` : ''}${p.tomorrow ? `🎯 ${esc2(p.tomorrow)}` : ''}</div>` : ''}

      <div class="gm-top">
        <div class="gm-tile"><div class="v">${b.points}<span class="gm-hint" style="font-size:16px"> / ${b.norm}</span></div><div class="k">очки дня (норма)</div>
          <div class="gm-bar"><i style="width:${pct}%;background:${b.closed ? 'var(--green)' : 'var(--accent)'}"></i></div></div>
        <div class="gm-tile"><div class="v">🔥 ${b.streak}</div><div class="k">серия закрытых дней · вс не считается</div>
          <div class="k">в этом месяце закрыто: ${b.closed_days}</div></div>
        <div class="gm-tile"><div class="v">${lv.num} · ${esc2(lv.name)}</div><div class="k">${b.month_points} очков за месяц${lv.next ? ` · до «${esc2(lv.next_name)}» ${lv.next - b.month_points}` : ''}</div>
          <div class="gm-bar"><i style="width:${lvPct}%;background:var(--purple)"></i></div></div>
        <div class="gm-tile"><div class="v">${rub(m.in)}</div><div class="k">в карман за месяц из ${rub(plan.money_goal)}
          ${plan.money_goal ? `<br>${m.gap > 0 ? `отстаю от графика на ${rub(m.gap)}` : 'иду по графику или впереди'} · нужно ${rub(m.per_day_needed)}/день` : ''}</div>
          <div class="gm-bar"><i style="width:${mPct}%;background:var(--green)"></i><b style="left:${pacePct}%" title="где должен быть сегодня"></b></div></div>
      </div>

      <div class="gm-cols">
        <div class="gm-card"><h3>Ключевые действия дня<span class="sp"></span><button data-edit-actions>Норма ✎</button></h3>
          ${rows}<div data-actions-ed></div></div>
        <div style="display:flex;flex-direction:column;gap:14px">
          <div class="gm-card"><h3>План месяца · ${new Date(b.month + '-01T12:00:00').toLocaleDateString('ru-RU', {month:'long', year:'numeric'})}<span class="sp"></span><button data-edit-plan>Изменить</button></h3>
            ${goals}${plan.note ? `<div class="gm-hint" style="margin-top:8px">${esc2(plan.note)}</div>` : ''}<div data-plan-ed></div></div>
          <div class="gm-card"><h3>Месяц по дням</h3>${cal}
            <div class="gm-hint" style="margin-top:8px">зелёный — день закрыт (внедрение + норма очков)</div></div>
        </div>
      </div>

      <div class="gm-card gm-f" data-refl><h3>🌙 Рефлексия дня${r.ts ? ' <span class="gm-hint">сохранено</span>' : ''}</h3>
        <label>Сколько денег положил в карман сегодня, ₽</label><input data-f="money_in" inputmode="numeric" value="${r.money_in || ''}" placeholder="0">
        <label>Что сделал для роста дохода?</label><textarea data-f="income">${esc2(r.income)}</textarea>
        <label>Что мог сделать лучше?</label><textarea data-f="better">${esc2(r.better)}</textarea>
        <label>Главное на завтра (одно действие)</label><input data-f="tomorrow" value="${esc2(r.tomorrow)}">
        <div style="margin-top:10px;display:flex;gap:10px;align-items:center"><button class="primary" data-save-refl>Сохранить</button>
          <span class="gm-hint">завтра утром ответы «что лучше» и «главное» выйдут первыми — здесь и в Telegram</span></div></div>
    </div>`;

    const reload = d => render(v, d);
    const fail = e => alertBox(v, e.message);
    v.querySelectorAll('[data-tick]').forEach(x => x.onclick = () =>
      post('/api/game/tick', {key: x.dataset.tick, delta: +x.dataset.d, day: b.day}).then(reload).catch(fail));
    v.querySelectorAll('[data-nav]').forEach(x => x.onclick = () => {
      DAY = +x.dataset.nav === 0 ? null : addDays(b.day, +x.dataset.nav); viewGame(v).catch(fail); });
    v.querySelectorAll('.gm-cal [data-day]').forEach(x => x.onclick = () => {
      if (x.classList.contains('fut')) return; DAY = x.dataset.day; viewGame(v).catch(fail); });
    v.querySelector('[data-save-refl]').onclick = () => {
      const f = {}; v.querySelectorAll('[data-refl] [data-f]').forEach(i => f[i.dataset.f] = i.value);
      post('/api/game/reflection', {...f, day: b.day}).then(reload).catch(fail);
    };
    v.querySelector('[data-edit-plan]').onclick = () => planEditor(v, b, reload, fail);
    v.querySelector('[data-edit-actions]').onclick = () => actionsEditor(v, b, reload, fail);
  }

  function alertBox(v, msg) {
    const d = document.createElement('div'); d.className = 'gm-banner'; d.style.borderColor = 'var(--red)';
    d.textContent = 'Ошибка: ' + msg; v.querySelector('.gm')?.prepend(d);
  }

  function planEditor(v, b, reload, fail) {
    const box = v.querySelector('[data-plan-ed]');
    const goals = b.plan.goals.length ? b.plan.goals : [{title:'', amount:0, count:1}];
    const pipeOpts = sel => '<option value="">— без воронки —</option>' + b.pipelines.map(p => `<option value="${p.id}" ${+sel === p.id ? 'selected' : ''}>${esc2(p.name)}</option>`).join('');
    const row = g => `<tr><td><input data-g="title" value="${esc2(g.title)}" placeholder="Цель"></td>
      <td style="width:95px"><input data-g="amount" value="${g.amount || ''}" placeholder="₽" inputmode="numeric"></td>
      <td style="width:50px"><input data-g="count" value="${g.count || 1}" inputmode="numeric" title="сколько штук"></td>
      <td style="width:150px"><select data-g="pipeline_id" title="сделки этой воронки на этапе «Сделка» засчитываются сами">${pipeOpts(g.pipeline_id)}</select></td>
      <td style="width:50px"><input data-g="done" value="${g.done || 0}" inputmode="numeric" title="сделано вручную (без CRM)"></td>
      <td style="width:30px"><button data-del>✕</button></td></tr>`;
    box.innerHTML = `<div style="margin-top:12px;border-top:1px solid var(--border);padding-top:10px">
      <table class="gm-ed"><tr class="gm-hint"><td>цель</td><td>сумма</td><td>шт.</td><td>воронка CRM</td><td>вручную</td><td></td></tr>${goals.map(row).join('')}</table>
      <button data-add>+ цель</button>
      <div class="gm-f"><label>Деньги месяца, ₽ (пусто — сумма целей)</label><input data-money value="${b.plan.set ? b.plan.money_goal : ''}" inputmode="numeric">
      <label>Заметка / фокус месяца</label><input data-note value="${esc2(b.plan.note)}"></div>
      <div style="margin-top:8px"><button class="primary" data-save>Сохранить план</button> <button data-cancel>Отмена</button></div></div>`;
    const tbl = box.querySelector('table');
    const wireDel = () => tbl.querySelectorAll('[data-del]').forEach(x => x.onclick = () => x.closest('tr').remove());
    wireDel();
    box.querySelector('[data-add]').onclick = () => { tbl.insertAdjacentHTML('beforeend', row({count:1})); wireDel(); };
    box.querySelector('[data-cancel]').onclick = () => box.innerHTML = '';
    box.querySelector('[data-save]').onclick = () => {
      const gs = [...tbl.querySelectorAll('tr')].slice(1).map(tr => {
        const g = {}; tr.querySelectorAll('[data-g]').forEach(i => g[i.dataset.g] = i.value.trim()); return g;
      }).filter(g => g.title).map(g => ({title: g.title, amount: +String(g.amount).replace(/\D/g, '') || 0,
        count: +g.count || 1, pipeline_id: g.pipeline_id ? +g.pipeline_id : null, done: +g.done || 0}));
      post('/api/game/month', {month: b.month, day: b.day, goals: gs,
        money_goal: +String(box.querySelector('[data-money]').value).replace(/\D/g, '') || 0,
        note: box.querySelector('[data-note]').value}).then(reload).catch(fail);
    };
  }

  function actionsEditor(v, b, reload, fail) {
    const box = v.querySelector('[data-actions-ed]');
    const blk = s => Object.keys(BLOCKS).map(k => `<option value="${k}" ${k === s ? 'selected' : ''}>${k}</option>`).join('');
    const row = a => `<tr data-key="${esc2(a.key || '')}"><td><input data-a="title" value="${esc2(a.title)}"></td>
      <td style="width:95px"><select data-a="block">${blk(a.block)}</select></td>
      <td style="width:55px"><input data-a="daily_target" value="${a.daily_target ?? 1}" title="норма в день"></td>
      <td style="width:55px"><input data-a="points" value="${a.points ?? 1}" title="очков за штуку"></td>
      <td style="width:150px"><input data-a="crm_stages" value="${esc2(a.crm_stages || '')}" placeholder="этапы CRM" title="ключи этапов через запятую: in_dialog, meeting_set, met, won…"></td>
      <td style="width:30px"><button data-del>✕</button></td></tr>`;
    box.innerHTML = `<div style="margin-top:12px;border-top:1px solid var(--border);padding-top:10px">
      <table class="gm-ed"><tr class="gm-hint"><td>действие</td><td>блок</td><td>норма</td><td>очки</td><td>авто из CRM</td><td></td></tr>${b.actions.map(row).join('')}</table>
      <button data-add>+ действие</button>
      <div class="gm-hint" style="margin-top:6px">День закрыт, когда сделан весь блок delivery и набрана норма очков. Этапы CRM: new, messaged, in_dialog, meeting_set, met, won — переход сделки в этап засчитывается сам.</div>
      <div style="margin-top:8px"><button class="primary" data-save>Сохранить норму</button> <button data-cancel>Отмена</button></div></div>`;
    const tbl = box.querySelector('table');
    const removed = [];
    const wireDel = () => tbl.querySelectorAll('[data-del]').forEach(x => x.onclick = () => {
      const tr = x.closest('tr'); if (tr.dataset.key) removed.push(tr.dataset.key); tr.remove(); });
    wireDel();
    box.querySelector('[data-add]').onclick = () => { tbl.insertAdjacentHTML('beforeend', row({title:'', block:'sales', daily_target:1, points:5})); wireDel(); };
    box.querySelector('[data-cancel]').onclick = () => box.innerHTML = '';
    box.querySelector('[data-save]').onclick = () => {
      const acts = [...tbl.querySelectorAll('tr[data-key]')].map(tr => {
        const a = {key: tr.dataset.key || null, active: 1}; tr.querySelectorAll('[data-a]').forEach(i => a[i.dataset.a] = i.value.trim());
        a.daily_target = +a.daily_target || 0; a.points = +a.points || 0; return a;
      }).filter(a => a.title);
      removed.forEach(k => { const old = b.actions.find(a => a.key === k); if (old) acts.push({...old, active: 0}); });
      post('/api/game/actions', {actions: acts, day: b.day}).then(reload).catch(fail);
    };
  }

  // регистрация в пульте
  const ICON = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3h8v4a4 4 0 01-8 0V3z"/><path d="M6 5H3v1a3 3 0 003 3M14 5h3v1a3 3 0 01-3 3"/><path d="M10 11v3M7 17h6M8 14h4"/></svg>';
  try {
    VIEWS.game = viewGame;
    const item = {id: 'game', ic: ICON, label: 'Рабочий стол'};
    (NAV_GROUPS.find(g => g.title === 'Главная') || NAV_GROUPS[0]).items.unshift(item);
    NAV.unshift(item);
    // Рабочий стол — стартовый экран: пульт без адреса раздела открывается здесь
    if (!location.hash || location.hash === '#') history.replaceState(null, '', '#game');
    const sec = (location.hash || '').slice(1).split('?')[0].split('/')[0];
    if (sec === 'game') route(); else renderNav(NAV.find(n => n.id === sec) ? sec : 'dashboard');
  } catch (e) { console.error('[game] не удалось встроиться в меню', e); }
})();
