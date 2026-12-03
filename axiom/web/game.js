/* Раздел «Игра»: план месяца → норма дня с очками → вечерняя рефлексия.
   Сервер — web/game.py. Подключается отдельным <script> после основного: регистрирует
   пункт меню (первым в «Главной») и view, затем перерисовывает меню/открывает #game. */
(function () {
  const STYLE = `
  .gm{display:flex;flex-direction:column;gap:14px;max-width:1200px}
  .gm-top{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
  .gm-tile{background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:14px 16px}
  .gm-tile .v{font-size:26px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.1}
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
  .gm-banner{border-left:3px solid var(--accent);background:var(--panel2);padding:10px 14px;border-radius:8px}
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
  .gm-tile .k{margin:0 0 6px;font-size:11px;text-transform:uppercase;letter-spacing:.8px;font-weight:600}
  .gm-tile .s{color:var(--muted);font-size:12px;margin-top:4px}
  .gm-of{font-size:15px;color:var(--muted);font-weight:600}
  .gm-tbl{width:100%;border-collapse:collapse;font-size:13px}
  .gm-tbl th{text-align:left;font-size:11px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.6px;padding:6px 8px;border-bottom:1px solid var(--border)}
  .gm-tbl td{padding:8px;border-bottom:1px solid var(--border);vertical-align:middle}
  .gm-tbl .num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
  .gm-tbl tr.done td.gm-act,.gm-tbl tr.done td:first-child{color:var(--green)}
  .gm-tbl tr.gm-grp td{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;letter-spacing:.8px;padding-top:14px;background:transparent}
  .gm-ctl{white-space:nowrap;text-align:right;width:72px}
  .gm-ctl .gm-btn{width:28px;height:28px;margin-left:4px}
  .gm-bar.thin{height:5px;margin:0}
  .gm-st{font-size:12px;padding:4px 10px;border-radius:6px;border:1px solid var(--border);color:var(--muted)}
  .gm-st.ok{color:var(--green);border-color:var(--green)}
  .gm-st.warn{color:var(--red);border-color:color-mix(in srgb,var(--red) 50%,transparent)}
  .gm-f2{display:grid;grid-template-columns:1fr 2fr;gap:12px}
  @media (max-width:700px){.gm-f2{grid-template-columns:1fr}}
  .gm-people{display:flex;flex-wrap:wrap;gap:4px;padding-top:5px}
  .gm-chip{font-size:11px;padding:1px 3px 1px 8px;border-radius:5px;background:var(--panel2);border:1px solid var(--border);display:inline-flex;align-items:center;gap:4px}
  .gm-chip a{cursor:pointer;color:var(--text)}
  .gm-chip.crm{border-color:var(--accent);padding-right:9px}
  .gm-chip button{border:0;background:none;color:var(--muted);cursor:pointer;padding:0 4px;font-size:12px}
  .gm-pick{position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:9999;display:flex;align-items:flex-start;justify-content:center;padding-top:10vh}
  .gm-pick>div{background:var(--panel);border:1px solid var(--border);border-radius:12px;width:min(520px,94vw);max-height:75vh;display:flex;flex-direction:column;box-shadow:0 10px 40px rgba(0,0,0,.35)}
  .gm-pick .hd{padding:12px 14px;border-bottom:1px solid var(--border)}
  .gm-pick .ls{overflow-y:auto;flex:1}
  .gm-pick .it{padding:9px 14px;cursor:pointer;border-bottom:1px solid var(--border)}
  .gm-pick .it:hover,.gm-pick .it.sel{background:var(--accent-soft)}
  .gm-pick .it small{display:block;color:var(--muted);font-size:11px}
  .gm-pick .src{font-size:10px;padding:1px 6px;border-radius:8px;margin-left:6px;background:var(--panel2);color:var(--muted)}
  .gm-pick .ft{padding:10px 14px;display:flex;gap:8px;justify-content:space-between}
  .gm-tadd{display:flex;gap:8px;align-items:center;position:relative}
  .gm-tadd select{width:190px;flex:none}
  .gm-tadd input{flex:1;min-width:0}
  .gm-ac{position:absolute;left:198px;right:0;top:100%;margin-top:4px;background:var(--panel);border:1px solid var(--border);border-radius:10px;box-shadow:0 10px 30px rgba(0,0,0,.25);z-index:50;max-height:320px;overflow-y:auto}
  .gm-ac .it{padding:8px 12px;cursor:pointer;border-bottom:1px solid var(--border)}
  .gm-ac .it:last-child{border-bottom:0}
  .gm-ac .it.sel,.gm-ac .it:hover{background:var(--accent-soft)}
  .gm-ac .it small{display:block;color:var(--muted);font-size:11px}
  .gm-ac .src{font-size:10px;padding:1px 6px;border-radius:8px;margin-left:6px;background:var(--panel2);color:var(--muted)}
  .gm-task{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--border)}
  .gm-task:last-child{border-bottom:0}
  .gm-task input[type=checkbox]{width:18px;height:18px;flex:none;cursor:pointer}
  .gm-task .tx{flex:1;min-width:0}
  .gm-task .tx a{color:var(--accent-ink);cursor:pointer;font-weight:600}
  .gm-task .tx b.who{font-weight:600}
  .gm-task.done .tx{color:var(--muted);text-decoration:line-through}
  .gm-task select{width:150px;font-size:12px;padding:3px 6px}
  .gm-task .del{border:0;background:none;color:var(--muted);cursor:pointer;font-size:14px;padding:0 4px}
  .gm-tag{font-size:10px;padding:1px 6px;border-radius:8px;background:var(--panel2);color:var(--muted);margin-left:6px;white-space:nowrap}
  @media (max-width:700px){.gm-tadd{flex-wrap:wrap}.gm-tadd select{width:100%}.gm-ac{left:0}}
  `;
  const esc2 = s => (s == null ? '' : String(s)).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const rub = n => (Math.round(n || 0)).toLocaleString('ru-RU') + ' ₽';
  const BLOCKS = {delivery:'Внедрение · обязательно', leadgen:'Лидогенерация', sales:'Продажи'};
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
    const p = b.prev_reflection;
    const dealsPlan = plan.goals.reduce((s, g) => s + (g.count || 1), 0);
    const dealsGot = plan.goals.reduce((s, g) => s + Math.min(g.got || 0, g.count || 1), 0);
    const fmtPts = x => (Math.round(x * 10) / 10).toLocaleString('ru-RU');

    const byBlock = {};
    b.actions.forEach(a => (byBlock[a.block] = byBlock[a.block] || []).push(a));
    const rows = Object.keys(BLOCKS).filter(k => byBlock[k]).map(k => `<tr class="gm-grp"><td colspan="6">${BLOCKS[k]}</td></tr>` +
      byBlock[k].map(a => {
        const tgt = a.daily_target || 0, n = a.total;
        const w = tgt ? Math.min(100, Math.round(n / tgt * 100)) : (n ? 100 : 0);
        const people = (a.people || []).map(p => `<span class="gm-chip ${p.src}" title="${p.src === 'crm' ? 'из CRM: сделка перешла в этап' : esc2(p.phone || '')}">${p.contact_id ? `<a data-open="${p.contact_id}">${esc2(p.name)}</a>` : esc2(p.name)}${p.event_id ? `<button data-unev="${p.event_id}" data-k="${a.key}" title="убрать">×</button>` : ''}</span>`).join('');
        return `<tr class="${tgt && n >= tgt ? 'done' : ''}">
          <td class="gm-act">${esc2(a.title)}${a.auto ? ` <span class="gm-crm" title="засчитано из CRM">CRM ${a.auto}</span>` : ''}${people ? `<div class="gm-people">${people}</div>` : ''}</td>
          <td class="num">${tgt || '—'}</td>
          <td class="num"><b>${n}</b></td>
          <td style="width:90px"><div class="gm-bar thin"><i style="width:${w}%;${tgt && n >= tgt ? 'background:var(--green)' : ''}"></i></div></td>
          <td class="num gm-hint">${fmtPts(n * a.points)}</td>
          <td class="gm-ctl"><button class="gm-btn" data-tick="${a.key}" data-d="-1" title="убрать">−</button><button class="gm-btn primary" data-pick="${a.key}" title="отметить и выбрать, с кем">+</button></td></tr>`;
      }).join('')).join('');

    const goals = plan.goals.length ? `<table class="gm-tbl"><thead><tr><th>Цель</th><th class="num">Сумма</th><th class="num">Факт</th></tr></thead><tbody>` +
      plan.goals.map(g => { const c = g.count || 1, ok = g.got >= c;
        return `<tr class="${ok ? 'done' : ''}"><td>${esc2(g.title)}${g.crm_won ? ' <span class="gm-crm">CRM</span>' : ''}</td><td class="num">${g.amount ? rub(g.amount) : '—'}</td><td class="num"><b>${g.got}</b> из ${c}</td></tr>`; }).join('') +
      `</tbody></table>` : `<div class="gm-hint">План месяца не задан. Нажмите «Изменить» и внесите цели из «Лучшего месяца».</div>`;

    const mt = b.month_totals || {};
    const fun = b.actions.filter(a => a.block !== 'delivery');
    const funnel = `<table class="gm-tbl"><tbody>${fun.map((a, i) => {
      const prev = i ? (mt[fun[i - 1].key] || 0) : 0, cur = mt[a.key] || 0;
      return `<tr><td>${esc2(a.title)}</td><td class="num"><b>${cur}</b></td><td class="num gm-hint">${i && prev ? Math.round(cur / prev * 100) + '%' : ''}</td></tr>`; }).join('')}</tbody></table>`;

    const first = new Date(b.month + '-01T12:00:00').getDay();
    const pad = (first + 6) % 7;
    const cal = '<div class="gm-cal">' + ['пн','вт','ср','чт','пт','сб','вс'].map(x => `<span class="gm-hint" style="text-align:center">${x}</span>`).join('') +
      '<span></span>'.repeat(pad) + b.calendar.map(c => `<div data-day="${c.day}" class="${c.closed ? 'closed' : (c.points ? 'part' : '')} ${c.sunday ? 'sun' : ''} ${c.day === b.day ? 'cur' : ''} ${c.future ? 'fut' : ''}" title="${fmtPts(c.points)} баллов">${+c.day.slice(8)}</div>`).join('') + '</div>';

    const status = b.closed ? '<span class="gm-st ok">День закрыт</span>'
      : (b.delivery_ok ? `<span class="gm-st">Внедрение сделано · осталось ${fmtPts(Math.max(0, b.norm - b.points))} баллов</span>` : '<span class="gm-st warn">Сначала внедрение</span>');
    const r = b.reflection || {};
    const actOpts = sel => '<option value="">— без баллов —</option>' + b.actions.map(a => `<option value="${a.key}" ${a.key === sel ? 'selected' : ''}>${esc2(a.title)}</option>`).join('');
    const tasks = b.tasks || [];
    const tasksLeft = tasks.filter(t => !t.done).length;
    const taskText = t => {
      let h = esc2(t.text);
      if (t.name) {
        const nm = esc2(t.name), who = t.contact_id ? `<a data-open="${t.contact_id}">${nm}</a>` : `<b class="who" title="${esc2(t.phone || '')}">${nm}</b>`;
        h = h.includes(nm) ? h.replace(nm, who) : h + ' — ' + who;
      }
      return h;
    };
    const tasksHtml = tasks.map(t => `<div class="gm-task ${t.done ? 'done' : ''}">
        <input type="checkbox" data-tdone="${t.id}" ${t.done ? 'checked' : ''} title="сделано">
        <div class="tx">${taskText(t)}${t.carried ? `<span class="gm-tag" title="поставлена ${t.day}">перенос</span>` : ''}${t.contact_id ? '' : (t.name ? '<span class="gm-tag">Google</span>' : '')}</div>
        <select data-tkeyset="${t.id}" title="какое действие засчитать">${actOpts(t.key)}</select>
        <button class="del" data-tdel="${t.id}" title="удалить">✕</button></div>`).join('');
    v.innerHTML = `<div class="gm">
      <div class="gm-nav"><button data-nav="-1">‹</button><b style="min-width:170px;text-align:center">${dayLabel(b.day)}</b><button data-nav="1" ${isToday ? 'disabled' : ''}>›</button>
        ${isToday ? '' : '<button data-nav="0">Сегодня</button>'}<span style="flex:1"></span>${status}</div>

      <div class="gm-top">
        <div class="gm-tile"><div class="k">Выполнение дня</div><div class="v">${pct}%</div><div class="s">${fmtPts(b.points)} из ${fmtPts(b.norm)} баллов</div>
          <div class="gm-bar"><i style="width:${pct}%;${b.closed ? 'background:var(--green)' : ''}"></i></div></div>
        <div class="gm-tile"><div class="k">Деньги месяца</div><div class="v">${rub(m.in)}</div><div class="s">из ${rub(plan.money_goal)}${plan.money_goal ? (m.gap > 0 ? ` · отставание ${rub(m.gap)}` : ' · по графику') : ''}</div>
          <div class="gm-bar"><i style="width:${mPct}%;background:var(--green)"></i><b style="left:${pacePct}%" title="где нужно быть сегодня по графику"></b></div></div>
        <div class="gm-tile"><div class="k">Сделки месяца</div><div class="v">${dealsGot} <span class="gm-of">из ${dealsPlan}</span></div><div class="s">нужно ${rub(m.per_day_needed)} в день до конца месяца</div></div>
        <div class="gm-tile"><div class="k">Дисциплина</div><div class="v">${b.closed_days} <span class="gm-of">из ${b.work_days} дн.</span></div><div class="s">серия ${b.streak} дн. подряд · баллов за месяц ${fmtPts(b.month_points)}</div></div>
      </div>

      ${p && (p.better || p.tomorrow) && isToday ? `<div class="gm-banner"><b>Решение вчерашнего дня</b>${p.tomorrow ? `<div>${esc2(p.tomorrow)}</div>` : ''}${p.better ? `<div class="gm-hint">Что улучшить: ${esc2(p.better)}</div>` : ''}</div>` : ''}

      <div class="gm-cols">
        <div style="display:flex;flex-direction:column;gap:14px">
        <div class="gm-card" data-tasks><h3>Задачи на сегодня<span class="sp"></span><span class="gm-hint" style="font-weight:400">${tasksLeft ? 'осталось ' + tasksLeft : ''}</span></h3>
          <div class="gm-tadd"><select data-tkey>${actOpts('')}</select>
            <input data-ttext placeholder="Договориться о встрече с @фамилия… — @ ищет в CRM и Google Контактах" autocomplete="off">
            <button class="primary" data-tadd>Добавить</button><div class="gm-ac" data-ac hidden></div></div>
          <div data-tlist style="margin-top:6px">${tasksHtml || '<div class="gm-hint" style="padding:8px 0">Запишите конкретные шаги с людьми. Галочка «сделано» сама засчитает баллы действию.</div>'}</div></div>
        <div class="gm-card"><h3>План дня<span class="sp"></span><button data-edit-actions>Настроить норму</button></h3>
          <table class="gm-tbl gm-day"><thead><tr><th>Действие</th><th class="num">Норма</th><th class="num">Факт</th><th></th><th class="num">Баллы</th><th></th></tr></thead><tbody>${rows}</tbody></table>
          <div data-actions-ed></div></div>
        </div>
        <div style="display:flex;flex-direction:column;gap:14px">
          <div class="gm-card"><h3>План месяца · ${new Date(b.month + '-01T12:00:00').toLocaleDateString('ru-RU', {month:'long', year:'numeric'})}<span class="sp"></span><button data-edit-plan>Изменить</button></h3>
            ${goals}${plan.note ? `<div class="gm-hint" style="margin-top:8px">${esc2(plan.note)}</div>` : ''}<div data-plan-ed></div></div>
          <div class="gm-card"><h3>Воронка месяца</h3>${funnel}<div class="gm-hint" style="margin-top:6px">% — переход с предыдущего шага</div></div>
          <div class="gm-card"><h3>Дни месяца</h3>${cal}
            <div class="gm-hint" style="margin-top:8px">Зелёный — день закрыт: внедрение сделано и норма набрана.</div></div>
        </div>
      </div>

      <div class="gm-card gm-f" data-refl><h3>Итоги дня${r.ts ? ' <span class="gm-hint" style="font-weight:400">сохранено</span>' : ''}</h3>
        <div class="gm-f2">
          <div><label>Деньги на руки сегодня, ₽</label><input data-f="money_in" inputmode="numeric" value="${r.money_in || ''}" placeholder="0"></div>
          <div><label>Главное действие на завтра</label><input data-f="tomorrow" value="${esc2(r.tomorrow)}"></div>
        </div>
        <label>Что сделал для роста дохода</label><textarea data-f="income">${esc2(r.income)}</textarea>
        <label>Что можно было сделать лучше</label><textarea data-f="better">${esc2(r.better)}</textarea>
        <div style="margin-top:10px;display:flex;gap:10px;align-items:center"><button class="primary" data-save-refl>Сохранить</button>
          <span class="gm-hint">Решение на завтра выйдет первым на рабочем столе и в утреннем сообщении Telegram.</span></div></div>
    </div>`;

    const reload = d => render(v, d);
    const fail = e => alertBox(v, e.message);
    v.querySelectorAll('[data-tick]').forEach(x => x.onclick = () =>
      post('/api/game/tick', {key: x.dataset.tick, delta: +x.dataset.d, day: b.day}).then(reload).catch(fail));
    v.querySelectorAll('[data-pick]').forEach(x => x.onclick = () => {
      const a = b.actions.find(q => q.key === x.dataset.pick);
      pickPerson(a, person => post('/api/game/tick', {key: a.key, delta: 1, day: b.day, ...person}).then(reload).catch(fail));
    });
    v.querySelectorAll('[data-unev]').forEach(x => x.onclick = () =>
      post('/api/game/tick', {key: x.dataset.k, delta: -1, event_id: +x.dataset.unev, day: b.day}).then(reload).catch(fail));
    v.querySelectorAll('[data-open]').forEach(x => x.onclick = () => {
      if (typeof openDossier === 'function') openDossier(+x.dataset.open); else location.hash = 'contacts/' + x.dataset.open; });
    v.querySelectorAll('[data-nav]').forEach(x => x.onclick = () => {
      DAY = +x.dataset.nav === 0 ? null : addDays(b.day, +x.dataset.nav); viewGame(v).catch(fail); });
    v.querySelectorAll('.gm-cal [data-day]').forEach(x => x.onclick = () => {
      if (x.classList.contains('fut')) return; DAY = x.dataset.day; viewGame(v).catch(fail); });
    v.querySelector('[data-save-refl]').onclick = () => {
      const f = {}; v.querySelectorAll('[data-refl] [data-f]').forEach(i => f[i.dataset.f] = i.value);
      post('/api/game/reflection', {...f, day: b.day}).then(reload).catch(fail);
    };
    wireTasks(v, b, reload, fail);
    v.querySelector('[data-edit-plan]').onclick = () => planEditor(v, b, reload, fail);
    v.querySelector('[data-edit-actions]').onclick = () => actionsEditor(v, b, reload, fail);
  }

  // Выбор человека: CRM (недавние диалоги / поиск) + Google Контакты (поиск).
  function pickPerson(action, done) {
    const m = document.createElement('div'); m.className = 'gm-pick';
    m.innerHTML = `<div><div class="hd"><b>${esc2(action.title)}</b> — с кем?
        <input data-q placeholder="имя, телефон или @ник — ищу в CRM и Google Контактах" style="width:100%;box-sizing:border-box;margin-top:8px"></div>
      <div class="ls" data-ls><div class="it gm-hint">загружаю…</div></div>
      <div class="ft"><button data-anon>+1 без человека</button><button data-close>Отмена</button></div></div>`;
    document.body.appendChild(m);
    const close = () => m.remove();
    m.onclick = e => { if (e.target === m) close(); };
    m.querySelector('[data-close]').onclick = close;
    m.querySelector('[data-anon]').onclick = () => { close(); done({}); };
    const q = m.querySelector('[data-q]'), ls = m.querySelector('[data-ls]');
    let items = [], sel = 0, timer = null, seq = 0;
    const draw = (gerr) => {
      ls.innerHTML = items.length ? items.map((p, i) => `<div class="it ${i === sel ? 'sel' : ''}" data-i="${i}">${esc2(p.name)}
          <span class="src">${p.src === 'crm' ? 'CRM' : 'Google'}</span><small>${esc2(p.sub || '')}</small></div>`).join('')
        : `<div class="it gm-hint">${q.value.trim() ? 'никого не нашёл' : 'нет недавних диалогов'}</div>`;
      if (gerr) ls.insertAdjacentHTML('beforeend', `<div class="it gm-hint">Google Контакты: ${esc2(gerr)}</div>`);
      ls.querySelectorAll('[data-i]').forEach(x => x.onclick = () => choose(+x.dataset.i));
    };
    const choose = i => { const p = items[i]; if (!p) return; close();
      done(p.src === 'crm' ? {contact_id: p.contact_id} : {name: p.name, phone: p.phone}); };
    const load = () => { const my = ++seq;
      fetch('/api/game/people?q=' + encodeURIComponent(q.value.trim())).then(r => r.json()).then(d => {
        if (my !== seq) return; items = d.items || []; sel = 0; draw(d.google_error); }); };
    q.oninput = () => { clearTimeout(timer); timer = setTimeout(load, 250); };
    q.onkeydown = e => {
      if (e.key === 'ArrowDown') { sel = Math.min(items.length - 1, sel + 1); draw(); e.preventDefault(); }
      else if (e.key === 'ArrowUp') { sel = Math.max(0, sel - 1); draw(); e.preventDefault(); }
      else if (e.key === 'Enter') choose(sel);
      else if (e.key === 'Escape') close();
    };
    load(); q.focus();
  }

  // Угадываем действие по словам задачи — можно поменять в списке.
  const GUESS = [[/встреч|созвон|зум|zoom/i, 'meet_set'], [/презент|диагност|разбор|демо/i, 'present'],
    [/кп\b|коммерческ|сч[её]т|оплат|дожим|договор|предоплат/i, 'push'], [/внедр|сдать|этап|настро|проект/i, 'impl'],
    [/заявк|лид|написать|связаться|познаком/i, 'lead']];
  function guessKey(text, actions) {
    for (const [re, k] of GUESS) if (re.test(text) && actions.some(a => a.key === k)) return k;
    return '';
  }

  function wireTasks(v, b, reload, fail) {
    const box = v.querySelector('[data-tasks]');
    const inp = box.querySelector('[data-ttext]'), sel = box.querySelector('[data-tkey]'), ac = box.querySelector('[data-ac]');
    let person = null, items = [], cur = 0, seq = 0, timer = null, keyTouched = false, at = null;
    sel.onchange = () => keyTouched = true;
    const hide = () => { ac.hidden = true; items = []; at = null; };
    const mention = () => {   // «@текст» перед курсором
      const pos = inp.selectionStart, m = inp.value.slice(0, pos).match(/(^|\s)@([^@\n]*)$/);
      return m ? {start: pos - m[2].length - 1, end: pos, q: m[2]} : null;
    };
    const draw = gerr => {
      ac.innerHTML = items.map((p, i) => `<div class="it ${i === cur ? 'sel' : ''}" data-i="${i}">${esc2(p.name)}<span class="src">${p.src === 'crm' ? 'CRM' : 'Google'}</span><small>${esc2(p.sub || '')}</small></div>`).join('')
        || `<div class="it gm-hint">${at && at.q.trim().length >= 2 ? 'никого не нашёл' : 'начните вводить фамилию'}</div>`;
      if (gerr) ac.insertAdjacentHTML('beforeend', `<div class="it gm-hint">Google Контакты: ${esc2(gerr)}</div>`);
      ac.hidden = false;
      ac.querySelectorAll('[data-i]').forEach(x => x.onmousedown = e => { e.preventDefault(); choose(+x.dataset.i); });
    };
    const choose = i => {
      const p = items[i]; if (!p || !at) return;
      inp.value = inp.value.slice(0, at.start) + p.name + ' ' + inp.value.slice(at.end);
      const caret = at.start + p.name.length + 1;
      person = p.src === 'crm' ? {contact_id: p.contact_id, name: p.name} : {name: p.name, phone: p.phone};
      hide(); inp.focus(); inp.setSelectionRange(caret, caret);
    };
    const search = () => {
      at = mention();
      if (!at) return hide();
      clearTimeout(timer);
      timer = setTimeout(() => { const my = ++seq, q = at ? at.q.trim() : '';
        fetch('/api/game/people?q=' + encodeURIComponent(q)).then(r => r.json()).then(d => {
          if (my !== seq || !at) return; items = d.items || []; cur = 0; draw(d.google_error); }); }, 200);
    };
    inp.oninput = () => {
      if (person && !inp.value.includes(person.name)) person = null;   // имя стёрли — отвязываем
      if (!keyTouched) sel.value = guessKey(inp.value, b.actions);
      search();
    };
    inp.onkeydown = e => {
      if (!ac.hidden && items.length) {
        if (e.key === 'ArrowDown') { cur = Math.min(items.length - 1, cur + 1); draw(); e.preventDefault(); return; }
        if (e.key === 'ArrowUp') { cur = Math.max(0, cur - 1); draw(); e.preventDefault(); return; }
        if (e.key === 'Enter' || e.key === 'Tab') { choose(cur); e.preventDefault(); return; }
      }
      if (e.key === 'Escape') hide();
      else if (e.key === 'Enter') add();
    };
    inp.onblur = () => setTimeout(hide, 150);
    const add = () => {
      const text = inp.value.trim(); if (!text) return;
      post('/api/game/task', {day: b.day, text, key: sel.value, ...(person || {})}).then(reload).catch(fail);
    };
    box.querySelector('[data-tadd]').onclick = add;
    box.querySelectorAll('[data-tdone]').forEach(x => x.onchange = () =>
      post('/api/game/task', {day: b.day, id: +x.dataset.tdone, done: x.checked}).then(reload).catch(fail));
    box.querySelectorAll('[data-tkeyset]').forEach(x => x.onchange = () =>
      post('/api/game/task', {day: b.day, id: +x.dataset.tkeyset, key: x.value}).then(reload).catch(fail));
    box.querySelectorAll('[data-tdel]').forEach(x => x.onclick = () =>
      post('/api/game/task', {day: b.day, id: +x.dataset.tdel, delete: true}).then(reload).catch(fail));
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
