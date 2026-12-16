/* Раздел «Игра»: план месяца → норма дня с очками → вечерняя рефлексия.
   Сервер — web/game.py. Подключается отдельным <script> после основного: регистрирует
   пункт меню (первым в «Главной») и view, затем перерисовывает меню/открывает #game. */
(function () {
  const STYLE = `
  .gm{display:flex;flex-direction:column;gap:14px;max-width:1640px;
    --c-day:#3b82f6;--c-money:#10b981;--c-deal:#8b5cf6;--c-disc:#f59e0b;
    --c-delivery:#f59e0b;--c-leadgen:#3b82f6;--c-sales:#10b981}
  .gm-top{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
  .gm-tile{--c:var(--accent);background:linear-gradient(180deg,color-mix(in srgb,var(--c) 9%,var(--panel)),var(--panel) 70%);border:1px solid var(--border);border-top:3px solid var(--c);border-radius:12px;padding:14px 16px}
  .gm-tile .v{color:color-mix(in srgb,var(--c) 70%,var(--text))}
  .gm-tile .gm-bar>i{background:var(--c)}
  .gm-tile.c-day{--c:var(--c-day)}.gm-tile.c-money{--c:var(--c-money)}.gm-tile.c-deal{--c:var(--c-deal)}.gm-tile.c-disc{--c:var(--c-disc)}
  .gm-tile .v{font-size:26px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1.1}
  .gm-tile .k{color:var(--muted);font-size:12px;margin-top:4px}
  .gm-bar{height:8px;border-radius:6px;background:var(--panel2);overflow:hidden;margin-top:10px;position:relative}
  .gm-bar>i{position:absolute;left:0;top:0;bottom:0;background:var(--accent);border-radius:6px}
  .gm-bar>b{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--text);opacity:.5}
  .gm-card{--c:var(--accent);background:var(--panel);border:1px solid var(--border);border-radius:12px;padding:14px 16px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
  .gm-card h3{margin:0 0 10px;font-size:15px;display:flex;align-items:center;gap:8px;cursor:pointer;user-select:none}
  .gm-card h3::before{content:'';width:4px;height:16px;border-radius:2px;background:var(--c);flex:none}
  .gm-card h3::after{content:'';width:7px;height:7px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(45deg);margin:-3px 2px 0 4px;transition:transform .15s;flex:none;order:99}
  .gm-card.collapsed h3{margin-bottom:0}
  .gm-card.collapsed h3::after{transform:rotate(-45deg);margin-top:0}
  .gm-card.collapsed>:not(h3){display:none!important}
  .gm-card[data-card=tasks]{--c:var(--c-day);border-color:color-mix(in srgb,var(--c-day) 35%,var(--border))}
  .gm-card[data-card=day]{--c:var(--c-day)}.gm-card[data-card=month]{--c:var(--c-money)}
  .gm-card[data-card=funnel]{--c:var(--c-deal)}.gm-card[data-card=pipes]{--c:var(--c-deal)}
  .gm-pipe+.gm-pipe{margin-top:12px;padding-top:10px;border-top:1px solid var(--border)}
  .gm-pipehd{display:flex;align-items:baseline;gap:8px;justify-content:space-between;cursor:pointer;margin-bottom:2px}
  .gm-pipehd:hover b{text-decoration:underline}
  .gm-pipe .gm-tbl td{padding:5px 8px}
  .gm-pw td:first-child{color:var(--red,#c0392b)}.gm-pw .gm-bar>i{background:var(--red,#c0392b)!important}.gm-card[data-card=cal]{--c:var(--c-disc)}.gm-card[data-card=refl]{--c:var(--c-deal)}
  .gm-card h3 .sp{flex:1}
  .gm-cols{display:grid;grid-template-columns:minmax(380px,1.3fr) minmax(0,1.8fr) minmax(250px,.9fr);grid-template-areas:"l c r";gap:14px;align-items:start}
  .gm-col{display:flex;flex-direction:column;gap:14px;min-width:0}
  .gm-col.c{grid-area:c}.gm-col.l{grid-area:l}.gm-col.r{grid-area:r}
  @media (max-width:1250px){.gm-cols{grid-template-columns:minmax(0,1.7fr) minmax(260px,1fr);grid-template-areas:"c l" "c r"}}
  @media (max-width:900px){.gm-cols{grid-template-columns:1fr;grid-template-areas:"c" "l" "r"}}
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
  .gm-banner{border-left:3px solid var(--c-disc);background:color-mix(in srgb,var(--c-disc) 8%,var(--panel));padding:10px 14px;border-radius:8px}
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
  .gm-tbl tr.gm-grp td{font-size:11px;font-weight:700;color:var(--gc,var(--muted));text-transform:uppercase;letter-spacing:.8px;padding-top:14px;background:transparent}
  .gm-tbl tr.gm-grp td::before{content:'';display:inline-block;width:8px;height:8px;border-radius:2px;background:var(--gc,var(--muted));margin-right:7px;vertical-align:0}
  .gm-tbl tr.g-delivery td{--gc:var(--c-delivery)}.gm-tbl tr.g-leadgen td{--gc:var(--c-leadgen)}.gm-tbl tr.g-sales td{--gc:var(--c-sales)}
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
  .gm-task .n{width:22px;flex:none;text-align:right;color:var(--muted);font-variant-numeric:tabular-nums;font-size:12px}
  .gm-task .ak{width:112px;flex:none;font-size:11.5px;font-weight:600;padding:3px 8px;border-radius:6px;text-align:center;box-sizing:border-box;
    --k:var(--muted);color:color-mix(in srgb,var(--k) 80%,var(--text));background:color-mix(in srgb,var(--k) 13%,transparent)}
  .gm-task .ak.b-delivery{--k:var(--c-delivery)}.gm-task .ak.b-leadgen{--k:var(--c-leadgen)}.gm-task .ak.b-sales{--k:var(--c-sales)}
  .gm-task input[type=checkbox]{accent-color:var(--c-money)}
  .gm-task.done .ak{opacity:.6}
  .gm-task .pt{font-size:11px;color:var(--muted);white-space:nowrap;min-width:44px;text-align:right}
  .gm-task.slot .mi{flex:1;position:relative;min-width:0}
  .gm-task.slot .mi input{width:100%;box-sizing:border-box;border-style:dashed}
  .gm-task.slot .gm-ac{left:0}
  .gm-task.slot .box{width:18px;height:18px;flex:none;border:1.5px dashed var(--border);border-radius:4px}
  .gm-sub{font-size:11px;text-transform:uppercase;letter-spacing:.8px;color:var(--muted);font-weight:700;margin:12px 0 2px;display:flex;gap:8px}
  .gm-sub span{flex:1}
  .gm-tadd .gm-ac{left:198px}
  .gm-log{margin-top:14px;border-top:1px solid var(--border);padding-top:10px}
  .gm-loghd{display:flex;align-items:center;gap:8px;cursor:pointer;user-select:none;font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.8px;color:var(--muted)}
  .gm-loghd span{flex:1}
  .gm-loghd::after{content:'';width:7px;height:7px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(45deg);margin-top:-3px;transition:transform .15s}
  .gm-log.closed .gm-loghd::after{transform:rotate(-45deg);margin-top:0}
  .gm-log.closed .gm-logls{display:none}
  .gm-logls{display:flex;flex-direction:column;gap:8px;margin-top:8px;max-height:560px;overflow-y:auto;padding-right:2px}
  .gm-le{border:1px solid var(--border);border-left:3px solid var(--c-deal);border-radius:8px;padding:8px 10px;font-size:13px;background:color-mix(in srgb,var(--c-deal) 4%,var(--panel))}
  .gm-le.cur{border-left-color:var(--c-day)}
  .gm-le .hd{display:flex;align-items:center;gap:8px;margin-bottom:4px}
  .gm-le .hd a{font-weight:700;cursor:pointer;color:var(--text);flex:1}
  .gm-le .money{font-weight:700;color:var(--c-money);font-variant-numeric:tabular-nums}
  .gm-le .ln{display:flex;gap:6px;line-height:1.4;margin-top:2px}
  .gm-le .ln b{flex:none;width:58px;font-size:11px;color:var(--muted);font-weight:600;padding-top:1px}
  .gm-le .ok{font-size:10px;padding:1px 6px;border-radius:8px;background:color-mix(in srgb,var(--c-money) 15%,transparent);color:var(--c-money);font-weight:700}
  .gm-task .go.busy{animation:gm-busy 1.4s ease-in-out infinite;font-weight:700}
  @keyframes gm-busy{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--c-money) 55%,transparent)}50%{box-shadow:0 0 0 5px transparent;opacity:.75}}
  .gm-task .go{border:1px solid var(--c-money);background:color-mix(in srgb,var(--c-money) 12%,var(--panel));color:color-mix(in srgb,var(--c-money) 75%,var(--text));border-radius:6px;font-size:11px;padding:2px 8px;cursor:pointer;white-space:nowrap;flex:none}
  .gm-prog{display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;font-size:11px;align-items:center}
  .gm-prog .s{padding:1px 7px;border-radius:8px;background:var(--panel2);color:var(--muted)}
  .gm-prog .s.on{background:color-mix(in srgb,var(--c-money) 16%,transparent);color:color-mix(in srgb,var(--c-money) 80%,var(--text));font-weight:600}
  .gm-prog .s.err{background:color-mix(in srgb,#ef4444 14%,transparent);color:#ef4444}
  .gm-prog .last{color:var(--muted);font-style:italic;flex-basis:100%}
  .gm-modal{position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:1000;display:flex;align-items:center;justify-content:center;padding:16px}
  .gm-modal .box{background:var(--panel);border:1px solid var(--border);border-radius:14px;padding:18px 20px;width:560px;max-width:100%;max-height:90vh;overflow:auto;display:flex;flex-direction:column;gap:10px}
  .gm-modal textarea{width:100%;box-sizing:border-box;min-height:70px;font:inherit}
  .gm-modal .row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
  .gm-modal .hist{font-size:12px;color:var(--muted);background:var(--panel2);border-radius:8px;padding:6px 10px;max-height:130px;overflow:auto}
  .gm-tag.plan{background:color-mix(in srgb,var(--c-deal) 12%,transparent);color:color-mix(in srgb,var(--c-deal) 80%,var(--text))}
  .gm-fsum{display:grid;grid-template-columns:repeat(2,1fr);gap:6px;margin-bottom:6px}
  .gm-fsum div{background:var(--panel2);border-radius:8px;padding:6px 10px}
  .gm-fsum small{display:block;font-size:11px;color:var(--muted)}
  .gm-fsum b{font-size:15px;font-variant-numeric:tabular-nums}
  .gm-fsum b.pos{color:var(--c-money)}.gm-fsum b.neg{color:var(--red)}
  .gm-fs{margin-top:10px;--k:var(--muted)}
  .gm-fs.k-need{--k:var(--c-day)}.gm-fs.k-oblig{--k:var(--c-disc)}.gm-fs.k-debt{--k:var(--red)}.gm-fs.k-owed{--k:var(--c-money)}
  .gm-fh{display:flex;align-items:baseline;gap:6px;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.8px;color:var(--k);border-bottom:2px solid color-mix(in srgb,var(--k) 30%,transparent);padding-bottom:3px}
  .gm-fh span{flex:1}.gm-fh b{font-size:12px;font-variant-numeric:tabular-nums}.gm-fh small{font-weight:400;text-transform:none;letter-spacing:0;color:var(--muted)}
  .gm-fr{display:flex;align-items:center;gap:4px;padding:2px 0;border-bottom:1px solid var(--border)}
  .gm-fr input[type=checkbox]{width:15px;height:15px;flex:none;accent-color:var(--c-money)}
  .gm-fr .star{border:0;background:none;cursor:pointer;color:var(--muted);font-size:14px;padding:0 2px;width:20px}
  .gm-fr.top .star{color:var(--c-disc)}
  .gm-fr.top .ti{font-weight:700}
  .gm-fr input.ti,.gm-fr input.am{border:1px solid transparent;background:transparent;padding:3px 4px;font-size:13px;border-radius:5px;min-width:0}
  .gm-fr input.ti{flex:1 1 0;width:0;max-width:none}.gm-fr input.am{width:82px;text-align:right;font-variant-numeric:tabular-nums}
  .gm-fr input.ti:hover,.gm-fr input.am:hover,.gm-fr input:focus{border-color:var(--border);background:var(--panel)}
  .gm-fr.paid input.ti,.gm-fr.paid input.am{text-decoration:line-through;color:var(--muted)}
  .gm-fr.add{border-bottom:0}.gm-fr.add span{width:57px;flex:none}
  .gm-fr .grip{cursor:grab;color:var(--muted);font-size:11px;letter-spacing:-2px;width:12px;flex:none;opacity:.45;user-select:none}
  .gm-fr:hover .grip{opacity:1}
  .gm-fr.gm-fdrag{opacity:.4;background:var(--accent-soft)}
  .gm-fs.gm-fover .gm-fh{border-bottom-color:var(--k)}
  .gm-fr .del{border:0;background:none;color:var(--muted);cursor:pointer;font-size:12px;opacity:0}
  .gm-fr:hover .del{opacity:1}
  .gm-card h3{cursor:grab}
  .gm-card.gm-dragging{opacity:.35;outline:2px dashed var(--accent);outline-offset:2px}
  .gm-col{min-height:80px;border-radius:12px;transition:background .15s}
  .gm-col.gm-dropzone{background:color-mix(in srgb,var(--accent) 6%,transparent)}
  @media (max-width:700px){.gm-tadd{flex-wrap:wrap}.gm-tadd select{width:100%}.gm-ac{left:0}}
  .gm-next{background:var(--panel);border:1px solid color-mix(in srgb,var(--c-day) 40%,var(--border));border-left:4px solid var(--c-day);border-radius:12px;padding:12px 16px 10px;box-shadow:0 2px 10px color-mix(in srgb,var(--c-day) 12%,transparent)}
  .gm-next.ok{border-color:color-mix(in srgb,var(--c-money) 40%,var(--border));border-left-color:var(--c-money)}
  .gm-next .hd{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
  .gm-next .hd>b{font-size:17px}
  .gm-next .hd .sp{flex:1}
  .gm-next .hd .left{font-size:13px;color:var(--muted)}
  .gm-next .hd .left b{color:var(--text);font-variant-numeric:tabular-nums}
  .gm-next .gm-task{padding:9px 0}
  .gm-next .gm-task .tx{font-size:14px;line-height:1.4}
  .gm-next .ft{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:6px;font-size:12px;color:var(--muted)}
  .gm-next .ft .sp{flex:1}
  .gm-next .empty{padding:10px 0;font-size:14px}
  /* Читаемость: экран на всю ширину, мелочь не меньше 12px, серый темнее (было 10–11px светло-серым). */
  main:has(.gm){max-width:1900px}
  .gm{max-width:none;--gm-mut:color-mix(in srgb,var(--muted) 62%,var(--text))}
  .gm .gm-hint,.gm .gm-tile .k,.gm .gm-tile .s,.gm .gm-tbl th,.gm .gm-sub,.gm .gm-blk,.gm .gm-task .pt,.gm .gm-task .n,
  .gm .gm-tag:not(.plan),.gm .gm-row .t small,.gm .gm-fsum small,.gm .gm-loghd,.gm .gm-le .ln b,.gm .gm-next .hd .left,.gm .gm-next .ft,
  .gm .gm-of,.gm .gm-prog .s:not(.on):not(.err),.gm .gm-prog .last{color:var(--gm-mut)}
  .gm .gm-tile .k,.gm .gm-tbl th,.gm .gm-sub,.gm .gm-blk,.gm .gm-tbl tr.gm-grp td,.gm .gm-fh,.gm .gm-cal div,.gm .gm-chip,
  .gm .gm-row .t small,.gm .gm-fsum small,.gm .gm-le .ln b,.gm .gm-prog,.gm .gm-task .pt,.gm .gm-task .ak,.gm .gm-task .go{font-size:12px}
  .gm .gm-tag,.gm .gm-crm,.gm .gm-le .ok{font-size:11px}
  .gm .gm-task .tx{font-size:14px;line-height:1.4}
  .gm .gm-tbl{font-size:13.5px}
  .gm .gm-bar.thin{height:6px}
  .gm-tag.old{background:color-mix(in srgb,var(--c-disc) 16%,transparent);color:color-mix(in srgb,var(--c-disc) 70%,var(--text));font-weight:600}
  .gm-tag.old2{background:color-mix(in srgb,var(--red,#c0392b) 14%,transparent);color:var(--red,#c0392b);font-weight:600}
  .gm-task .ak.k-present{--k:#8b5cf6}.gm-task .ak.k-push{--k:#0d9488}.gm-task .ak.k-won{--k:#16a34a}
  .gm-task .del{opacity:0;transition:opacity .12s;margin-left:6px}
  .gm-task:hover .del,.gm-task .del:focus-visible{opacity:1}
  .gm-task .del:hover{color:var(--red,#c0392b)}
  @media (hover:none){.gm-task .del{opacity:1}}
  .gm-prog .last{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}
  .gm-st.warn{color:color-mix(in srgb,var(--c-disc) 72%,var(--text));border-color:color-mix(in srgb,var(--c-disc) 50%,transparent);background:color-mix(in srgb,var(--c-disc) 10%,transparent);font-weight:600}
  .gm-tile .s.bad{color:var(--red,#c0392b);font-weight:600}
  /* Сегодня: слева «Следующий шаг» с кольцом дня, справа три компактные цифры месяца */
  .gm-hero{display:grid;grid-template-columns:minmax(0,2.2fr) minmax(250px,1fr);gap:14px;align-items:stretch}
  .gm-hero .gm-top{grid-template-columns:1fr;gap:8px}
  .gm-hero .gm-next{display:flex;flex-direction:column}
  .gm-hero .gm-next .ft{margin-top:auto;padding-top:8px}
  .gm-hero .gm-tile{padding:10px 14px}
  .gm-hero .gm-tile .v{font-size:20px}
  .gm-hero .gm-tile .gm-bar{margin-top:6px}
  @media (max-width:900px){.gm-hero{grid-template-columns:1fr}.gm-hero .gm-top{grid-template-columns:repeat(auto-fit,minmax(160px,1fr))}}
  .gm-next .hd{align-items:center;gap:14px;margin-bottom:4px}
  .gm-next .ttl{display:flex;flex-direction:column;gap:2px}
  .gm-next .hd{flex-wrap:nowrap}.gm-next .ttl{min-width:0}
  @media (max-width:600px){.gm-task .ak{width:auto;padding:2px 6px;font-size:11px}.gm-task{gap:7px}.gm-task .n{display:none}
    .gm-ring,.gm-ring svg{width:52px;height:52px}.gm-ring b{font-size:13px}.gm-next .ft>span:last-child{display:none}}
  .gm-ring{position:relative;width:64px;height:64px;flex:none}
  .gm-ring svg{width:64px;height:64px;transform:rotate(-90deg)}
  .gm-ring circle{fill:none;stroke-width:7}
  .gm-ring .bg{stroke:var(--panel2)}
  .gm-ring .fg{stroke:var(--c-day);stroke-linecap:round;transition:stroke-dashoffset .5s ease-out}
  .gm-ring.ok .fg{stroke:var(--c-money)}
  .gm-ring>div{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;line-height:1.05}
  .gm-ring b{font-size:15px;font-variant-numeric:tabular-nums}
  .gm-ring small{font-size:10.5px;color:var(--gm-mut);font-variant-numeric:tabular-nums}
  /* Меньше крика: подписи обычным регистром, карточки цифр без градиентов и цветных рамок */
  .gm .gm-tile .k,.gm .gm-tbl th,.gm .gm-sub,.gm .gm-blk,.gm .gm-tbl tr.gm-grp td,.gm .gm-fh,.gm .gm-loghd,.gm-banner b{text-transform:none;letter-spacing:0;font-weight:600}
  .gm .gm-tile{background:var(--panel);border-top:1px solid var(--border);box-shadow:0 1px 2px rgba(0,0,0,.04)}
  .gm .gm-tile .k{display:flex;align-items:center;gap:6px}
  .gm .gm-tile .k::before{content:'';width:8px;height:8px;border-radius:50%;background:var(--c);flex:none}
  .gm-banner{border-left-color:var(--accent);background:color-mix(in srgb,var(--accent) 5%,var(--panel))}
  /* Строка задачи под клавиатурой (J/K) и плавное зачёркивание по галочке */
  .gm-task.kf{outline:2px solid color-mix(in srgb,var(--c-day) 60%,transparent);outline-offset:2px;border-radius:6px}
  .gm-task .tx{transition:color .2s,opacity .2s}
  .gm-task.ticking .tx{text-decoration:line-through;color:var(--gm-mut)}
  .gm-toast{position:fixed;left:50%;bottom:24px;transform:translate(-50%,20px);opacity:0;background:#1f2937;color:#fff;border-radius:10px;padding:11px 14px 11px 18px;display:flex;gap:16px;align-items:center;box-shadow:0 10px 30px rgba(0,0,0,.3);z-index:10001;font-size:14px;transition:transform .2s ease-out,opacity .2s ease-out;pointer-events:none}
  .gm-toast.on{transform:translate(-50%,0);opacity:1;pointer-events:auto}
  .gm-toast button{background:none;border:0;color:#93c5fd;font-weight:700;font-size:14px;cursor:pointer;padding:4px 6px}
  @media (prefers-reduced-motion:reduce){.gm-toast,.gm-ring .fg,.gm-task .tx{transition:none}}
  /* Воронки проектов — одной таблицей: строки — проекты, столбцы — этапы, цвет — сколько дошло, красное — узкое место */
  .gm-pm-wrap{overflow-x:auto}
  .gm-pm-wrap+.gm-pm-wrap{margin-top:12px;padding-top:10px;border-top:1px solid var(--border)}
  .gm-pm{width:100%;border-collapse:separate;border-spacing:2px;font-size:13px;table-layout:fixed}
  .gm-pm th{text-transform:none;letter-spacing:0;font-size:11.5px;font-weight:600;color:var(--gm-mut);text-align:center;padding:4px 1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .gm-pm th:first-child{text-align:left;width:31%}
  .gm-pm td{text-align:center;padding:5px 1px;border-radius:6px;font-variant-numeric:tabular-nums}
  .gm-pm td b{display:block;font-size:14px}
  .gm-pm td small{display:block;font-size:11px;color:var(--gm-mut)}
  .gm-pm td.nm{text-align:left;cursor:pointer;padding-left:3px;overflow:hidden}
  .gm-pm td.nm b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .gm-pm td.nm small{line-height:1.25}
  .gm-pm td.nm:hover b{text-decoration:underline}
  .gm-pm td.bad{background:color-mix(in srgb,var(--red,#c0392b) 16%,transparent)!important;color:var(--red,#c0392b)}
  .gm-pm td.bad small{color:inherit}
  `;
  const esc2 = s => (s == null ? '' : String(s)).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  const rub = n => (Math.round(n || 0)).toLocaleString('ru-RU') + ' ₽';
  const BLOCKS = {delivery:'Внедрение · обязательно', leadgen:'Лидогенерация', sales:'Продажи'};
  const post = (u, b) => fetch(u, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(b)})
    .then(r => r.json()).then(d => { if (d.error) throw new Error(d.error); return d; });
  let DAY = null;
  const onGame = () => (location.hash || '#game').startsWith('#game');

  // «… · Отменить» внизу экрана, как в Gmail: действие сразу, ошибку можно откатить 5 секунд.
  // Новый тост досрочно подтверждает предыдущий.
  let TOAST = null;
  function toast(text, onUndo, onCommit, ms = 5000) {
    if (TOAST) { clearTimeout(TOAST.t); const c = TOAST.commit; TOAST = null; if (c) c(); }
    let el = document.getElementById('gm-toast');
    if (!el) { el = document.createElement('div'); el.id = 'gm-toast'; el.className = 'gm-toast';
      el.setAttribute('role', 'status'); el.setAttribute('aria-live', 'polite'); document.body.appendChild(el); }
    el.innerHTML = `<span>${esc2(text)}</span>${onUndo ? '<button>Отменить</button>' : ''}`;
    requestAnimationFrame(() => el.classList.add('on'));
    const cur = TOAST = {commit: onCommit, t: setTimeout(() => {
      if (TOAST !== cur) return; TOAST = null; el.classList.remove('on'); if (onCommit) onCommit(); }, ms)};
    const u = el.querySelector('button');
    if (u) u.onclick = () => { if (TOAST !== cur) return; clearTimeout(cur.t); TOAST = null; el.classList.remove('on'); onUndo(); };
  }
  // Галочка: строка зачёркивается сразу, сервер сохраняет в фоне, внизу — «Засчитано +5 · Отменить».
  function tickTask(x, b, reload, fail) {
    const id = +x.dataset.tdone, on = x.checked;
    document.querySelectorAll(`[data-tdone="${id}"]`).forEach(c => { c.checked = on; const r = c.closest('.gm-task'); if (r) r.classList.toggle('ticking', on); });
    post('/api/game/task', {day: b.day, id, done: on}).then(d => {
      if (onGame()) reload(d);
      if (!on) return;
      const t = (d.tasks || []).find(q => q.id === id), a = t && (d.actions || []).find(q => q.key === t.key);
      toast(a ? `Засчитано: ${SHORT[a.key] || a.title} +${(Math.round(a.points * 10) / 10).toLocaleString('ru-RU')}` : 'Задача выполнена',
        () => post('/api/game/task', {day: b.day, id, done: false}).then(r => { if (onGame()) reload(r); }).catch(fail));
    }).catch(e => { document.querySelectorAll(`[data-tdone="${id}"]`).forEach(c => { c.checked = !on; const r = c.closest('.gm-task'); if (r) r.classList.remove('ticking'); }); fail(e); });
  }
  // Удаление без «Вы уверены?»: строка пропадает сразу, на сервер уходит через 5 секунд, если не нажали «Отменить».
  function deleteTask(id, b, reload, fail) {
    const rows = [...document.querySelectorAll(`[data-tdone="${id}"], [data-tdel="${id}"]`)].map(q => q.closest('.gm-task')).filter(Boolean);
    rows.forEach(r => r.style.display = 'none');
    toast('Задача удалена', () => rows.forEach(r => r.style.display = ''),
      () => post('/api/game/task', {day: b.day, id, delete: true}).then(d => { if (onGame()) reload(d); }).catch(fail));
  }
  // Клавиатура, как в Gmail: J/K — по задачам, X — выполнено, Enter — «▶ Старт».
  function bindKeys() {
    if (window.__gmKeys) return; window.__gmKeys = true;
    document.addEventListener('keydown', e => {
      if (!onGame() || e.ctrlKey || e.metaKey || e.altKey || !['KeyJ', 'KeyK', 'KeyX', 'Enter'].includes(e.code)) return;
      const tg = e.target;
      if (tg && tg.closest && tg.closest('input:not([type=checkbox]),textarea,select,[contenteditable],.gm-modal,.gm-pick,#navsearch')) return;
      if (document.querySelector('.gm-modal,.gm-pick,#navsearch')) return;
      const rows = [...document.querySelectorAll('#view [data-next] .gm-task, #view .gm-card[data-card=tasks]:not(.collapsed) .gm-task')]
        .filter(r => r.querySelector('[data-tdone]') && r.offsetParent);
      if (!rows.length) return;
      let i = rows.findIndex(r => r.classList.contains('kf'));
      if (e.code === 'KeyJ' || e.code === 'KeyK') {
        e.preventDefault(); rows.forEach(r => r.classList.remove('kf'));
        i = i < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, i + (e.code === 'KeyJ' ? 1 : -1)));
        rows[i].classList.add('kf'); rows[i].scrollIntoView({block: 'nearest', behavior: 'smooth'}); return;
      }
      if (i < 0) return;
      e.preventDefault();
      if (e.code === 'KeyX') { const c = rows[i].querySelector('[data-tdone]'); c.checked = !c.checked; c.dispatchEvent(new Event('change')); }
      else { const g = rows[i].querySelector('[data-tstart]'); if (g) g.click(); }
    });
  }

  function addDays(d, n) { const x = new Date(d + 'T12:00:00'); x.setDate(x.getDate() + n); return x.toISOString().slice(0, 10); }
  function dayLabel(d) { return new Date(d + 'T12:00:00').toLocaleDateString('ru-RU', {weekday:'short', day:'numeric', month:'long'}); }

  async function viewGame(v) {
    if (!document.getElementById('gm-style')) {
      const st = document.createElement('style'); st.id = 'gm-style'; st.textContent = STYLE; document.head.appendChild(st);
    }
    bindKeys();
    const b = await fetch('/api/game/board' + (DAY ? '?day=' + DAY : '')).then(r => r.json());
    if (b.error) throw new Error(b.error);
    render(v, b);
  }

  // Воронки проектов (сделки CRM по этапам + конверсия) — отдельным запросом, чтобы
  // медленная выборка сделок не тормозила сам рабочий стол.
  function fillPipes(v) {
    const box = v.querySelector('[data-pipes]');
    if (!box) return;
    fetch('/api/crm/funnels').then(r => r.json()).then(d => {
      if (d.error) throw new Error(d.error);
      const all = (d.funnels || []).filter(f => f.total || f.name !== 'Общая');
      const fs = all.filter(f => f.total && f.steps.length), empty = all.filter(f => !f.total || !f.steps.length);
      if (!fs.length) { box.innerHTML = '<div class="gm-hint">Сделок пока нет.</div>'; return; }
      // Одна таблица на набор одинаковых этапов: проекты строками — сравниваются одним взглядом.
      const groups = [];
      fs.forEach(f => { const sig = f.steps.map(s => s.label).join('|');
        const g = groups.find(x => x.sig === sig); if (g) g.fs.push(f); else groups.push({sig, labels: f.steps.map(s => s.label), fs: [f]}); });
      const PSHORT = {'Новые':'Нов.', 'Написано':'Напис.', 'В диалоге':'Диалог', 'Встреча назначена':'Назн.', 'Встреча прошла':'Прошла', 'Обсуждаем':'Обсужд.'};
      const row = f => {
        const top = f.steps[0].reached || 0;
        // узкое место — самый низкий переход среди шагов, где вообще было с чего переходить
        let worst = -1, wv = 101;
        f.steps.forEach((s, i) => { if (i && s.conv !== null && f.steps[i - 1].reached >= 3 && s.conv < wv) { wv = s.conv; worst = i; } });
        return `<tr><td class="nm" data-pipe="${f.id}" title="открыть воронку в CRM"><b>${esc2(f.name)}</b><small>${f.total} сделок${f.out ? ` · выбыло ${f.out}` : ''}</small></td>` +
          f.steps.map((s, i) => { const h = top ? s.reached / top : 0;
            return `<td class="${i === worst ? 'bad' : ''}" style="background:color-mix(in srgb,var(--c-deal) ${Math.round(h * 22)}%,transparent)"
              title="${esc2(s.label)}: дошли ${s.reached}, сейчас на этапе ${s.now}${s.conv === null ? '' : ', переход ' + s.conv + '%'}${i === worst ? ' — узкое место' : ''}">
              <b>${s.reached}</b><small>${i && s.conv !== null ? s.conv + '%' : '&nbsp;'}</small></td>`; }).join('') + '</tr>';
      };
      box.innerHTML = groups.map(g => `<div class="gm-pm-wrap"><table class="gm-pm"><thead><tr><th>Проект</th>${g.labels.map(l => `<th title="${esc2(l)}">${esc2(PSHORT[l] || l)}</th>`).join('')}</tr></thead>
          <tbody>${g.fs.map(row).join('')}</tbody></table></div>`).join('') +
        (empty.length ? `<div class="gm-hint" style="margin-top:8px">Без сделок: ${empty.map(f => `<a data-pipe="${f.id}" style="cursor:pointer;text-decoration:underline">${esc2(f.name)}</a>`).join(', ')}</div>` : '') +
        '<div class="gm-hint" style="margin-top:6px">Число — сколько сделок дошли до этапа · % — переход с предыдущего · чем темнее, тем больше дошло · красным — узкое место</div>';
      box.querySelectorAll('[data-pipe]').forEach(x => x.onclick = () => {
        try { PIPELINE_SEL = +x.dataset.pipe; } catch (e) { /* пульт без доски сделок */ }
        location.hash = 'deals';
      });
    }).catch(e => { box.innerHTML = `<div class="gm-hint">Воронки не загрузились: ${esc2(e.message)}</div>`; });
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
    const rows = Object.keys(BLOCKS).filter(k => byBlock[k]).map(k => `<tr class="gm-grp g-${k}"><td colspan="6">${BLOCKS[k]}</td></tr>` +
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
      : (b.delivery_ok ? `<span class="gm-st">Внедрение сделано · осталось ${fmtPts(Math.max(0, b.norm - b.points))} баллов</span>`
        : (() => { const dl = b.actions.filter(a => a.block === 'delivery' && a.daily_target > 0);
            const dn = dl.reduce((s, a) => s + Math.min(a.total, a.daily_target), 0), dt = dl.reduce((s, a) => s + a.daily_target, 0);
            return `<span class="gm-st warn" title="Пока внедрение не сделано, день не закроется, даже если баллы набраны">Сначала внедрение${dt ? ` · ${dn} из ${dt}` : ''}</span>`; })());
    const r = b.reflection || {};
    const calBy = Object.fromEntries((b.calendar || []).map(c => [c.day, c]));
    const logLine = (k, t) => t ? `<div class="ln"><b>${k}</b><div>${esc2(t)}</div></div>` : '';
    const logHtml = (b.reflection_log || []).map(e => { const c = calBy[e.day];
      return `<div class="gm-le ${e.day === b.day ? 'cur' : ''}"><div class="hd"><a data-goday="${e.day}">${dayLabel(e.day)}</a>
        ${c && c.closed ? '<span class="ok">день закрыт</span>' : ''}${c ? `<span class="gm-hint">${fmtPts(c.points)} б.</span>` : ''}
        ${e.money_in ? `<span class="money">${rub(e.money_in)}</span>` : ''}</div>
        ${logLine('Сделал', e.income)}${logLine('Лучше', e.better)}${logLine('Завтра', e.tomorrow)}</div>`; }).join('');
    const actOpts = sel => '<option value="">— без баллов —</option>' + b.actions.map(a => `<option value="${a.key}" ${a.key === sel ? 'selected' : ''}>${esc2(a.title)}</option>`).join('');
    const tasks = b.tasks || [];
    const taskText = t => {
      // Задача читается как результат («Договорился о созвоне с …»); исходный текст плана — в подсказке.
      let h = esc2(t.result_text || t.text);
      if (t.name) {
        const nm = esc2(t.name), who = t.contact_id ? `<a data-open="${t.contact_id}">${nm}</a>` : `<b class="who" title="${esc2(t.phone || '')}">${nm}</b>`;
        h = h.includes(nm) ? h.replace(nm, who) : h + ' — ' + who;
      }
      return h;
    };
    const hhmm = ts => ts ? new Date(ts.replace(' ', 'T') + 'Z').toLocaleTimeString('ru-RU', {hour:'2-digit', minute:'2-digit'}) : '';
    const progHtml = t => {
      const p = t.progress; if (!p) return '';
      const ch = p.channel === 'whatsapp' ? 'WhatsApp' : 'Telegram';
      const wa = p.wa && !p.wrote ? (p.wa.status === 'pending' || p.wa.status === 'sending' ? `<span class="s">⏳ в очереди WhatsApp</span>` : `<span class="s err" title="${esc2(p.wa.error || '')}">⚠️ WhatsApp: ${esc2(p.wa.status)}</span>`) : '';
      return `<div class="gm-prog"><span class="s on">▶ ${ch}</span>${wa}
        <span class="s ${p.wrote ? 'on' : ''}">✉️ написал${p.wrote ? ' ' + hhmm(p.wrote) : ''}</span>
        <span class="s ${p.answered ? 'on' : ''}">💬 ответил${p.answered ? ' ' + hhmm(p.answered) + (p.answers > 1 ? ' · ' + p.answers : '') : ''}</span>
        <span class="s ${p.ready ? 'on' : ''}" title="агент передал вам: согласуйте время в «Диалогах»">🤝 готов к встрече</span>
        <span class="s ${t.done ? 'on' : ''}">✅ выполнено</span>
        ${p.error ? `<span class="s err">${esc2(p.error)}</span>` : ''}
        ${p.last ? `<span class="last" title="${esc2(p.last.text)}">${p.last.dir === 'in' ? '← ' : '→ '}${esc2(p.last.text)}</span>` : ''}</div>`;
    };
    const canStart = t => !t.done && (t.contact_id || t.phone);
    // «перенос» у каждой второй задачи ничего не говорит; дата постановки и цвет по возрасту — говорят.
    const ageTag = t => {
      if (!t.carried) return '';
      const days = Math.round((new Date(b.day + 'T12:00:00') - new Date(t.day + 'T12:00:00')) / 864e5);
      const lbl = new Date(t.day + 'T12:00:00').toLocaleDateString('ru-RU', {day:'numeric', month:'short'});
      return `<span class="gm-tag ${days >= 7 ? 'old2' : days >= 3 ? 'old' : ''}" title="поставлена ${lbl}, висит ${days} дн.">с ${lbl}</span>`;
    };
    const akCls = a => `ak b-${a.block} k-${a.key}`;
    const taskRow = (t, n, a) => `<div class="gm-task ${t.done ? 'done' : ''}">
        ${n ? `<span class="n">${n}.</span>` : ''}<input type="checkbox" data-tdone="${t.id}" ${t.done ? 'checked' : ''} title="сделано — засчитается в «План дня»">
        ${a ? `<span class="${akCls(a)}">${esc2(SHORT[a.key] || a.title)}</span>` : ''}
        <div class="tx" title="${esc2(t.result_text ? 'Исходная задача: ' + t.text : '')}">${taskText(t)}${ageTag(t)}${t.src === 'plan' ? `<span class="gm-tag plan" title="из плана недели">${esc2(t.section || 'план')}</span>` : ''}${t.contact_id ? '' : (t.name ? '<span class="gm-tag">Google</span>' : '')}${progHtml(t)}</div>
        ${canStart(t) ? `<button class="go ${t.progress ? 'busy' : ''}" data-tstart="${t.id}" title="${t.progress ? 'агент ведёт диалог · нажмите, чтобы написать ещё раз' : 'агент напишет человеку и поведёт диалог'}">${t.progress ? '● в работе' : '▶ Старт'}</button>` : ''}
        ${a ? `<span class="pt">+${fmtPts(a.points)}</span>` : `<select data-tkeyset="${t.id}" title="какое действие засчитать">${actOpts(t.key)}</select>`}
        <button class="del" data-tdel="${t.id}" title="удалить">✕</button></div>`;
    // Обязательные: на каждое действие нормы — столько строк, сколько норма дня.
    // Действие, засчитанное без задачи (из CRM или кнопкой «+»), закрывает пустую строку.
    let num = 0, reqHtml = '', reqPts = 0, reqLeft = 0, emptySlots = 0;
    const used = new Set(), openNext = [];   // «Следующий шаг»: открытые задачи в порядке обязательных
    b.actions.filter(a => a.daily_target > 0).forEach(a => {
      const mine = tasks.filter(t => t.key === a.key);
      mine.forEach(t => used.add(t.id));
      mine.filter(t => !t.done).forEach(t => openNext.push([t, a]));
      const doneMine = mine.filter(t => t.done).length;
      const outside = Math.max(0, a.total - doneMine);
      const slots = Math.max(0, a.daily_target - mine.length - outside);
      emptySlots += slots;
      reqPts += a.daily_target * a.points;
      reqLeft += Math.max(0, a.daily_target - doneMine - outside);
      reqHtml += mine.map(t => taskRow(t, ++num, a)).join('');
      for (let i = 0; i < slots; i++) reqHtml += `<div class="gm-task slot"><span class="n">${++num}.</span><span class="box"></span>
        <span class="${akCls(a)}">${esc2(SHORT[a.key] || a.title)}</span>
        <div class="mi"><input data-slot="${a.key}" placeholder="${esc2(HINT[a.key] || 'Что и с кем — @фамилия')}" autocomplete="off"><div class="gm-ac" hidden></div></div>
        <span class="pt">+${fmtPts(a.points)}</span></div>`;
      if (outside && a.total >= a.daily_target && !mine.length) reqHtml += `<div class="gm-task done"><span class="n"></span><span class="${akCls(a)}">${esc2(SHORT[a.key] || a.title)}</span><div class="tx">засчитано: ${a.total} (CRM / вручную)</div></div>`;
    });
    const extra = tasks.filter(t => !used.has(t.id));
    const planHtml = extra.filter(t => t.src === 'plan').map(t => taskRow(t, 0, null)).join('');
    const extraHtml = extra.filter(t => t.src !== 'plan').map(t => taskRow(t, 0, null)).join('');
    // «Следующий шаг» — закреплён над окнами (не перетаскивается): первые 3 открытые задачи
    // в порядке «обязательные → план недели → дополнительные». Галочка та же, что в «Задачах».
    const keyOf = Object.fromEntries(b.actions.map(a => [a.key, a]));
    extra.filter(t => !t.done).sort((x, y) => (x.src === 'plan' ? 0 : 1) - (y.src === 'plan' ? 0 : 1))
      .forEach(t => openNext.push([t, keyOf[t.key] || null]));
    const nextRow = ([t, a]) => `<div class="gm-task">
        <input type="checkbox" data-tdone="${t.id}" title="сделано — засчитается в «План дня»">
        ${a ? `<span class="${akCls(a)}">${esc2(SHORT[a.key] || a.title)}</span>` : ''}
        <div class="tx">${taskText(t)}${ageTag(t)}</div>
        ${canStart(t) ? `<button class="go ${t.progress ? 'busy' : ''}" data-tstart="${t.id}">${t.progress ? '● в работе' : '▶ Старт'}</button>` : ''}
        ${a ? `<span class="pt">+${fmtPts(a.points)}</span>` : ''}</div>`;
    const ptsLeft = Math.max(0, b.norm - b.points);
    // Кольцо дня — главный показатель экрана: сколько баллов из нормы уже есть.
    const C = 2 * Math.PI * 26, ring = `<div class="gm-ring ${b.closed ? 'ok' : ''}" title="${fmtPts(b.points)} из ${fmtPts(b.norm)} баллов${b.closed ? ' · день закрыт' : ''}">
        <svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="26" class="bg"/><circle cx="32" cy="32" r="26" class="fg" stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - pct / 100)}"/></svg>
        <div><b>${pct}%</b><small>${fmtPts(b.points)}/${fmtPts(b.norm)}</small></div></div>`;
    const nextHtml = !isToday ? '' : `<div class="gm-next ${!reqLeft && !openNext.length ? 'ok' : ''}" data-next>
      <div class="hd">${ring}<div class="ttl"><b>Следующий шаг</b>
        <span class="left">${reqLeft ? `обязательных осталось <b>${reqLeft}</b> · ` : ''}до нормы <b>${fmtPts(ptsLeft)}</b> ${ptsLeft ? 'баллов' : '— норма набрана'}</span></div></div>
      ${openNext.length ? openNext.slice(0, 3).map(nextRow).join('')
        : `<div class="empty">${reqLeft ? 'Открытых задач нет — впишите, с кем сделать обязательное.' : '✅ Обязательные выполнены. Закройте день итогами.'}</div>`}
      <div class="ft">${openNext.length > 3 ? `<span>ещё ${openNext.length - 3} в «Задачах на сегодня»</span>` : ''}
        ${emptySlots ? `<button data-goto="tasks">Вписать пустые строки · ${emptySlots}</button>` : ''}
        ${!reqLeft && !openNext.length ? '<button data-goto="refl">Итоги дня</button>' : ''}
        <span class="sp"></span><span title="J / K — вверх-вниз по задачам · X — выполнено · Enter — «Старт»">Галочка сама засчитывает действие в «План дня» · клавиши J K X</span></div></div>`;
    // финансовый баланс
    const fin = b.finance || {items: [], totals: {}};
    const FK = [['need', 'Потребности'], ['oblig', 'Обязательства'], ['debt', 'Долги'], ['owed', 'Мне должны']];
    const ft = k => (fin.totals[k] || {all: 0, left: 0});
    const mustLeft = ft('need').left + ft('oblig').left + ft('debt').left;
    const balance = m.in + ft('owed').left - mustLeft;
    const finRow = it => `<div class="gm-fr ${it.paid ? 'paid' : ''} ${it.top ? 'top' : ''}" data-fid="${it.id}">
        <span class="grip" title="перетащите в другой список или выше/ниже">⋮⋮</span><input type="checkbox" data-fpaid ${it.paid ? 'checked' : ''} title="${it.kind === 'owed' ? 'получено' : 'оплачено'}">
        <button class="star" data-ftop title="топ-приоритет">${it.top ? '★' : '☆'}</button>
        <input class="ti" data-fe="title" value="${esc2(it.title)}">
        <input class="am" data-fe="amount" value="${it.amount ? Number(it.amount).toLocaleString('ru-RU') : ''}" inputmode="numeric" placeholder="₽">
        <button class="del" data-fdel title="удалить">✕</button></div>`;
    const finHtml = FK.map(([k, title]) => `<div class="gm-fs k-${k}" data-fkind="${k}"><div class="gm-fh"><span>${title}</span><b>${rub(ft(k).left)}</b>${ft(k).all !== ft(k).left ? `<small>из ${rub(ft(k).all)}</small>` : ''}</div>
        ${fin.items.filter(i => i.kind === k).map(finRow).join('')}
        <div class="gm-fr add"><span></span><input class="ti" data-fnew="${k}" placeholder="+ ${k === 'owed' ? 'кто должен' : 'добавить'}"><input class="am" data-fnewam="${k}" placeholder="₽" inputmode="numeric"></div></div>`).join('');

    v.innerHTML = `<div class="gm">
      <div class="gm-nav"><button data-nav="-1">‹</button><b style="min-width:170px;text-align:center">${dayLabel(b.day)}</b><button data-nav="1" ${isToday ? 'disabled' : ''}>›</button>
        ${isToday ? '' : '<button data-nav="0">Сегодня</button>'}<span style="flex:1"></span>${localStorage.getItem('gm-layout') ? '<button data-relayout title="вернуть окна на места по умолчанию">Вернуть расстановку</button>' : ''}${status}</div>

      <div class="${isToday ? 'gm-hero' : ''}">${nextHtml}
      <div class="gm-top">
        ${isToday ? '' : `<div class="gm-tile c-day"><div class="k">Выполнение дня</div><div class="v">${pct}%</div><div class="s">${fmtPts(b.points)} из ${fmtPts(b.norm)} баллов</div>
          <div class="gm-bar"><i style="width:${pct}%;${b.closed ? 'background:var(--green)' : ''}"></i></div></div>`}
        <div class="gm-tile c-money"><div class="k">Деньги месяца</div><div class="v">${rub(m.in)}</div><div class="s">из ${rub(plan.money_goal)}${plan.money_goal ? (m.gap > 0 ? ` · отставание ${rub(m.gap)}` : ' · по графику') : ''}</div>
          ${balance < 0 ? `<div class="s bad" title="Обязательные платежи месяца минус «пришло» и «мне должны» — подробно в окне «Финансовый баланс»">не хватает ${rub(-balance)} на обязательное</div>` : ''}
          <div class="gm-bar"><i style="width:${mPct}%;background:var(--green)"></i><b style="left:${pacePct}%" title="где нужно быть сегодня по графику"></b></div></div>
        <div class="gm-tile c-deal"><div class="k">Сделки месяца</div><div class="v">${dealsGot} <span class="gm-of">из ${dealsPlan}</span></div><div class="s">нужно ${rub(m.per_day_needed)} в день до конца месяца</div></div>
        <div class="gm-tile c-disc"><div class="k">Дисциплина</div><div class="v">${b.closed_days} <span class="gm-of">из ${b.work_days} дн.</span></div><div class="s">серия ${b.streak} дн. подряд · баллов за месяц ${fmtPts(b.month_points)}</div></div>
      </div></div>

      ${p && (p.better || p.tomorrow) && isToday ? `<div class="gm-banner"><b>Решение вчерашнего дня</b>${p.tomorrow ? `<div>${esc2(p.tomorrow)}</div>` : ''}${p.better ? `<div class="gm-hint">Что улучшить: ${esc2(p.better)}</div>` : ''}</div>` : ''}

      <div class="gm-cols">
        <div class="gm-col c">
        <div class="gm-card" data-tasks data-card="tasks"><h3>Задачи на сегодня<span class="sp"></span><span class="gm-hint" style="font-weight:400">${reqLeft ? 'обязательных осталось ' + reqLeft : 'обязательные выполнены'}</span></h3>
          <div class="gm-sub"><span>Обязательные · минимум ${fmtPts(reqPts)} баллов</span></div>
          <div class="gm-hint" style="margin-bottom:4px">Этот минимум каждый день ведёт к плану месяца. Впишите, что и с кем: после @ выпадут люди из CRM и Google Контактов.</div>
          ${reqHtml}
          ${planHtml ? `<div class="gm-sub"><span>По плану недели</span><small style="font-weight:400;text-transform:none;letter-spacing:0">${esc2(b.plan_source || '')}</small></div>${planHtml}` : ''}
          <div class="gm-sub"><span>Дополнительно</span></div>
          ${extraHtml}
          <div class="gm-tadd" style="margin-top:6px"><select data-tkey>${actOpts('')}</select>
            <input data-ttext placeholder="Ещё задача: что и с кем — @фамилия" autocomplete="off">
            <button class="primary" data-tadd>Добавить</button><div class="gm-ac" data-ac hidden></div></div></div>
        <div class="gm-card" data-card="day"><h3>План дня<span class="sp"></span><button data-edit-actions>Настроить норму</button></h3>
          <table class="gm-tbl gm-day"><thead><tr><th>Действие</th><th class="num">Норма</th><th class="num">Факт</th><th></th><th class="num">Баллы</th><th></th></tr></thead><tbody>${rows}</tbody></table>
          <div class="gm-hint" style="margin-top:6px">Галочки в «Задачах на сегодня» и сделки из CRM засчитываются сюда сами. «+» — только для того, что сделано без задачи.</div>
          <div data-actions-ed></div></div>
        </div>
        <div class="gm-col l">
          <div class="gm-card" data-card="month"><h3>План месяца <span class="gm-hint" style="font-weight:400">${new Date(b.month + '-01T12:00:00').toLocaleDateString('ru-RU', {month:'long'})}</span><span class="sp"></span><button data-edit-plan>Изменить</button></h3>
            ${goals}${plan.note ? `<div class="gm-hint" style="margin-top:8px">${esc2(plan.note)}</div>` : ''}<div data-plan-ed></div></div>
          <div class="gm-card" data-card="fin" data-fin><h3>Финансовый баланс<span class="sp"></span><span class="gm-hint" style="font-weight:400">${balance < 0 ? 'не хватает ' + rub(-balance) : 'закрыто'}</span></h3>
            <div class="gm-fsum">
              <div><small>Нужно закрыть</small><b>${rub(mustLeft)}</b></div>
              <div><small>Пришло</small><b class="pos">${rub(m.in)}</b></div>
              <div><small>Мне должны</small><b>${rub(ft('owed').left)}</b></div>
              <div><small>Баланс</small><b class="${balance < 0 ? 'neg' : 'pos'}">${balance < 0 ? '−' : ''}${rub(Math.abs(balance))}</b></div>
            </div>
            ${finHtml}
            <div class="gm-hint" style="margin-top:6px">★ — топ-приоритет, идёт первым. Галочка — оплачено. Незакрытое переходит в следующий месяц.</div></div>
          <div class="gm-card" data-card="funnel"><h3>Воронка месяца</h3>${funnel}<div class="gm-hint" style="margin-top:6px">% — переход с предыдущего шага</div></div>
          <div class="gm-card" data-card="pipes"><h3>Воронки проектов</h3><div data-pipes><div class="gm-hint">загружаю…</div></div></div>
        </div>
        <div class="gm-col r">
          <div class="gm-card" data-card="cal"><h3>Дни месяца</h3>${cal}
            <div class="gm-hint" style="margin-top:8px">Зелёный — день закрыт: внедрение сделано и норма набрана.</div></div>
      <div class="gm-card gm-f" data-refl data-card="refl"><h3>Итоги дня${r.ts ? ' <span class="gm-hint" style="font-weight:400">сохранено</span>' : ''}</h3>
        <div class="gm-f2">
          <div><label>Деньги на руки сегодня, ₽</label><input data-f="money_in" inputmode="numeric" value="${r.money_in || ''}" placeholder="0"></div>
          <div><label>Главное действие на завтра</label><input data-f="tomorrow" value="${esc2(r.tomorrow)}"></div>
        </div>
        <label>Что сделал для роста дохода</label><textarea data-f="income">${esc2(r.income)}</textarea>
        <label>Что можно было сделать лучше</label><textarea data-f="better">${esc2(r.better)}</textarea>
        <div style="margin-top:10px;display:flex;gap:10px;align-items:center"><button class="primary" data-save-refl>Сохранить</button>
          <span class="gm-hint">Решение на завтра выйдет первым на рабочем столе и в утреннем сообщении Telegram.</span></div>
        <div class="gm-log" data-log><div class="gm-loghd" data-logtoggle><span>Журнал итогов · ${(b.reflection_log || []).length}</span></div>
          <div class="gm-logls">${logHtml || '<div class="gm-hint">Здесь появятся итоги по дням.</div>'}</div></div></div>
        </div>
      </div>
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
    const nx = v.querySelector('[data-next]');
    if (nx) {
      nx.querySelectorAll('[data-tdone]').forEach(x => x.onchange = () => tickTask(x, b, reload, fail));
      nx.querySelectorAll('[data-tstart]').forEach(x => x.onclick = () => startDialog(+x.dataset.tstart, reload));
      nx.querySelectorAll('[data-goto]').forEach(x => x.onclick = () => {
        const card = v.querySelector(`.gm-card[data-card="${x.dataset.goto}"]`); if (!card) return;
        card.classList.remove('collapsed');
        card.scrollIntoView({behavior: 'smooth', block: 'start'});
        const f = card.querySelector('[data-slot], [data-f]'); if (f) setTimeout(() => f.focus({preventScroll: true}), 400);
      });
    }
    wireFinance(v, b, reload, fail);
    fillPipes(v);
    arrangeCards(v);
    const rl = v.querySelector('[data-relayout]');
    if (rl) rl.onclick = () => { localStorage.removeItem('gm-layout'); render(v, b); };
    const fold = JSON.parse(localStorage.getItem('gm-fold') || '{}');
    const log = v.querySelector('[data-log]');
    if (fold.log) log.classList.add('closed');
    log.querySelector('[data-logtoggle]').onclick = () => {
      log.classList.toggle('closed'); fold.log = log.classList.contains('closed');
      localStorage.setItem('gm-fold', JSON.stringify(fold)); };
    v.querySelectorAll('[data-goday]').forEach(x => x.onclick = () => { DAY = x.dataset.goday; viewGame(v).catch(fail); });
    v.querySelectorAll('.gm-card[data-card]').forEach(c => {
      if (fold[c.dataset.card]) c.classList.add('collapsed');
      c.querySelector('h3').addEventListener('click', e => {
        if (e.target.closest('button,input,select,a')) return;
        c.classList.toggle('collapsed');
        fold[c.dataset.card] = c.classList.contains('collapsed');
        localStorage.setItem('gm-fold', JSON.stringify(fold));
      });
    });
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

  const SHORT = {impl:'Внедрение', lead:'Новый лид', meet_set:'Встреча', present:'Диагностика', push:'КП / дожим', won:'Оплата'};
  const HINT = {impl:'Какая задача по проекту и для кого — @клиент', lead:'Кому написать / с кем начать диалог — @фамилия',
    meet_set:'С кем договориться о встрече — @фамилия', present:'Кому провести диагностику / презентацию — @фамилия',
    push:'Кому КП, счёт, дату оплаты — @фамилия', won:'Кто оплачивает — @фамилия'};

  // «@фамилия» в поле → список людей CRM + Google под полем. Возвращает текущего выбранного человека.
  function attachMention(inp, ac, onEnter) {
    let person = null, items = [], cur = 0, seq = 0, timer = null, at = null;
    const hide = () => { ac.hidden = true; items = []; at = null; };
    const mention = () => {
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
    inp.addEventListener('input', () => {
      if (person && !inp.value.includes(person.name)) person = null;   // имя стёрли — отвязываем
      at = mention();
      if (!at) return hide();
      clearTimeout(timer);
      timer = setTimeout(() => { const my = ++seq, q = at ? at.q.trim() : '';
        fetch('/api/game/people?q=' + encodeURIComponent(q)).then(r => r.json()).then(d => {
          if (my !== seq || !at) return; items = d.items || []; cur = 0; draw(d.google_error); }); }, 200);
    });
    inp.addEventListener('keydown', e => {
      if (!ac.hidden && items.length) {
        if (e.key === 'ArrowDown') { cur = Math.min(items.length - 1, cur + 1); draw(); e.preventDefault(); return; }
        if (e.key === 'ArrowUp') { cur = Math.max(0, cur - 1); draw(); e.preventDefault(); return; }
        if (e.key === 'Enter' || e.key === 'Tab') { choose(cur); e.preventDefault(); return; }
      }
      if (e.key === 'Escape') hide();
      else if (e.key === 'Enter') { e.preventDefault(); onEnter(); }
    });
    inp.addEventListener('blur', () => setTimeout(hide, 150));
    return () => person;
  }

  function wireTasks(v, b, reload, fail) {
    const box = v.querySelector('[data-tasks]');
    const save = (inp, key, getPerson) => {
      const text = inp.value.trim(); if (!text || inp.dataset.busy) return;
      inp.dataset.busy = '1';
      post('/api/game/task', {day: b.day, text, key, ...(getPerson() || {})}).then(reload)
        .catch(e => { delete inp.dataset.busy; fail(e); });
    };
    // обязательные строки: Enter или уход из поля — сохранить
    box.querySelectorAll('[data-slot]').forEach(inp => {
      const ac = inp.parentElement.querySelector('.gm-ac');
      const getP = attachMention(inp, ac, () => save(inp, inp.dataset.slot, getP));
      inp.addEventListener('blur', () => setTimeout(() => { if (ac.hidden && document.activeElement !== inp) save(inp, inp.dataset.slot, getP); }, 250));
    });
    // дополнительная задача
    const inp = box.querySelector('[data-ttext]'), sel = box.querySelector('[data-tkey]');
    let keyTouched = false;
    sel.onchange = () => keyTouched = true;
    inp.addEventListener('input', () => { if (!keyTouched) sel.value = guessKey(inp.value, b.actions); });
    const getP = attachMention(inp, box.querySelector('[data-ac]'), () => save(inp, sel.value, getP));
    box.querySelector('[data-tadd]').onclick = () => save(inp, sel.value, getP);
    box.querySelectorAll('[data-tdone]').forEach(x => x.onchange = () => tickTask(x, b, reload, fail));
    box.querySelectorAll('[data-tkeyset]').forEach(x => x.onchange = () =>
      post('/api/game/task', {day: b.day, id: +x.dataset.tkeyset, key: x.value}).then(reload).catch(fail));
    box.querySelectorAll('[data-tdel]').forEach(x => x.onclick = () => deleteTask(+x.dataset.tdel, b, reload, fail));
    box.querySelectorAll('[data-tstart]').forEach(x => x.onclick = () => startDialog(+x.dataset.tstart, reload));
  }

  // «▶ Старт»: комментарий → мессенджер и номер → черновик агента → отправить.
  async function startDialog(taskId, reload) {
    const info = await fetch('/api/desk/start_info?task_id=' + taskId).then(r => r.json());
    if (info.error) { alert(info.error); return; }
    const m = document.createElement('div'); m.className = 'gm-modal';
    const c = info.contact, team = info.team;
    const accOpts = ch => team.filter(a => ch === 'whatsapp' ? a.wa : a.tg)
      .map(a => `<option value="${a.id}" ${a.id === info.default[ch] ? 'selected' : ''}>${esc2(a.label)}${a.id === info.default[ch] ? ' — уже переписывались' : ''}</option>`).join('');
    const hist = (info.recent || []).map(r => `<div>${r.direction === 'out' ? '→' : '←'} ${esc2((r.text || '').slice(0, 160))}</div>`).join('') || 'переписки ещё не было';
    m.innerHTML = `<div class="box">
      <div style="font-weight:700;font-size:15px">▶ ${esc2(c.name || '')} <span class="gm-hint" style="font-weight:400">${esc2([c.phone, c.username && '@' + c.username].filter(Boolean).join(' · '))}</span></div>
      <div class="gm-hint">${esc2(info.task.text)} · кампания «${esc2(info.campaign.name)}»</div>
      <label>Что нужно от человека (агент держит эту цель весь диалог)</label>
      <textarea data-cm placeholder="например: договориться о созвоне по ИИ100, напомнить, что обсуждали в ноябре">${esc2(info.task.comment)}</textarea>
      <div class="row"><b>Где писать:</b>
        <label><input type="radio" name="gm-ch" value="telegram" ${info.default.channel !== 'whatsapp' ? 'checked' : ''} ${c.tg_ok ? '' : 'disabled'}> Telegram</label>
        <label><input type="radio" name="gm-ch" value="whatsapp" ${info.default.channel === 'whatsapp' ? 'checked' : ''} ${c.wa_ok ? '' : 'disabled'}> WhatsApp</label>
        <select data-acc></select>
        <select data-addr title="как обращаться к человеку"><option value="">ты/вы — как в переписке</option><option value="ty">на «ты»</option><option value="vy">на «вы»</option></select></div>
      <div class="hist">${hist}</div>
      <div class="row"><button data-draft>✍️ Черновик от агента</button><span class="gm-hint" data-st></span></div>
      <label data-insl style="display:none">Что агент понял из переписки (стиль и контекст — агент держит это весь диалог, можно поправить)</label>
      <textarea data-ins style="display:none;min-height:90px"></textarea>
      <div class="row" data-vars style="display:none"></div>
      <textarea data-tx style="min-height:110px" placeholder="Первое сообщение. Каждая строка уйдёт отдельным сообщением."></textarea>
      <div class="row" style="justify-content:flex-end"><button data-x>Отмена</button><button data-send style="font-weight:700">Отправить и передать агенту</button></div></div>`;
    document.body.appendChild(m);
    const $m = s => m.querySelector(s), ch = () => m.querySelector('[name=gm-ch]:checked')?.value || 'telegram';
    const fillAcc = () => { const o = accOpts(ch()); $m('[data-acc]').innerHTML = o || '<option value="">нет номера с этим мессенджером в команде кампании</option>'; };
    fillAcc(); m.querySelectorAll('[name=gm-ch]').forEach(r => r.onchange = fillAcc);
    // Автосохранение: окно закрылось (клик мимо, «Отмена», перезагрузка) — набранное
    // вернётся при следующем «▶ Старт» по этой задаче. Чистится после отправки.
    const KEY = 'gm-start-' + taskId, FIELDS = ['cm', 'tx', 'ins'];
    const saved = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (saved) FIELDS.forEach(f => { if (saved[f]) $m(`[data-${f}]`).value = saved[f]; });
    if (saved && saved.ins) $m('[data-ins]').style.display = $m('[data-insl]').style.display = '';
    const autosave = () => localStorage.setItem(KEY, JSON.stringify(Object.fromEntries(FIELDS.map(f => [f, $m(`[data-${f}]`).value]))));
    FIELDS.forEach(f => $m(`[data-${f}]`).addEventListener('input', autosave));
    $m('[data-x]').onclick = () => { autosave(); m.remove(); };
    // Клик мимо окна больше НЕ закрывает его: так терялся набранный комментарий.
    $m('[data-draft]').onclick = async () => {
      $m('[data-st]').textContent = 'агент читает переписку и слушает голосовые… до 1–2 минут';
      $m('[data-draft]').disabled = true;
      try { const d = await Promise.race([
              post('/api/desk/draft', {task_id: taskId, comment: $m('[data-cm]').value, channel: ch(),
                                       account_id: +$m('[data-acc]').value || 0, address: $m('[data-addr]').value}),
              new Promise((_, no) => setTimeout(() => no(new Error('агент не ответил за 4 минуты, нажмите ещё раз')), 240000))]);
        $m('[data-tx]').value = d.text;
        // Три варианта тона — кнопками над текстом; правки в поле не трогаем, пока не нажали другой.
        const V = d.variants || {}, box = $m('[data-vars]');
        const LBL = [['humor', '😄 С юмором'], ['irony', '😏 С иронией'], ['serious', '🙂 Серьёзно']].filter(([k]) => V[k]);
        box.innerHTML = LBL.map(([k, l]) => `<button data-v="${k}">${l}</button>`).join('');
        box.style.display = LBL.length ? '' : 'none';
        const pick = k => { $m('[data-tx]').value = V[k];
          box.querySelectorAll('[data-v]').forEach(b => b.style.fontWeight = b.dataset.v === k ? '700' : '400'); autosave(); };
        box.querySelectorAll('[data-v]').forEach(b => b.onclick = () => pick(b.dataset.v));
        if (V.humor) pick('humor');
        setTimeout(autosave);
        $m('[data-ins]').value = d.insight || ''; $m('[data-ins]').style.display = $m('[data-insl]').style.display = '';
        $m('[data-st]').textContent = `прочитал ${d.messages} сообщ. (${d.source})` +
          (d.voices ? `, голосовых ${d.voices_heard} из ${d.voices}` : '') + (d.cached ? ' · разбор стиля из кэша' : '') + ' — поправьте, если нужно'; }
      catch (e) { $m('[data-st]').textContent = 'Ошибка: ' + e.message; }
      $m('[data-draft]').disabled = false;
    };
    $m('[data-send]').onclick = async () => {
      const text = $m('[data-tx]').value.trim(), acc = +$m('[data-acc]').value;
      if (!text) { $m('[data-st]').textContent = 'сначала текст сообщения'; return; }
      if (!acc) { $m('[data-st]').textContent = 'выберите номер'; return; }
      $m('[data-send]').disabled = true; $m('[data-st]').textContent = 'отправляю…';
      try { const r = await post('/api/desk/start', {task_id: taskId, channel: ch(), account_id: acc, comment: $m('[data-cm]').value, text,
                                                       insight: $m('[data-ins]').value});
        localStorage.removeItem(KEY); m.remove(); reload(); if (r.queued) setTimeout(reload, 20000); }
      catch (e) { $m('[data-send]').disabled = false; $m('[data-st]').textContent = 'Ошибка: ' + e.message; }
    };
  }

  // Окна можно перетаскивать за заголовок между колонками и внутри колонки.
  // Расстановка запоминается в браузере: {c:[...], l:[...], r:[...]}.
  function arrangeCards(v) {
    const cols = {};
    v.querySelectorAll('.gm-col').forEach(c => { const k = ['c', 'l', 'r'].find(x => c.classList.contains(x)); if (k) cols[k] = c; });
    const saved = JSON.parse(localStorage.getItem('gm-layout') || 'null');
    if (saved) Object.entries(saved).forEach(([k, ids]) => (ids || []).forEach(id => {
      const card = v.querySelector(`.gm-card[data-card="${id}"]`);
      if (card && cols[k]) cols[k].appendChild(card);
    }));
    const save = () => {
      const lay = {};
      Object.entries(cols).forEach(([k, c]) => lay[k] = [...c.querySelectorAll(':scope > .gm-card[data-card]')].map(x => x.dataset.card));
      localStorage.setItem('gm-layout', JSON.stringify(lay));
    };
    let drag = null;
    v.querySelectorAll('.gm-card[data-card]').forEach(card => {
      const h = card.querySelector('h3');
      h.title = 'Перетащите, чтобы переставить окно; клик — свернуть';
      h.addEventListener('mousedown', e => { if (!e.target.closest('button,input,select,a')) card.draggable = true; });
      card.addEventListener('dragstart', e => {
        if (!card.draggable) return;
        drag = card; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', card.dataset.card);
        setTimeout(() => card.classList.add('gm-dragging'), 0);
      });
      card.addEventListener('dragend', () => {
        card.draggable = false; card.classList.remove('gm-dragging'); drag = null;
        v.querySelectorAll('.gm-col').forEach(c => c.classList.remove('gm-dropzone')); save();
      });
    });
    if (!window.__gmUp) {   // отпустили мышь без перетаскивания — снимаем режим, чтобы работало выделение текста
      window.__gmUp = true;
      document.addEventListener('mouseup', () => setTimeout(() => document.querySelectorAll('.gm-card[draggable=true]:not(.gm-dragging)').forEach(c => c.draggable = false), 0));
    }
    Object.values(cols).forEach(col => {
      col.addEventListener('dragover', e => {
        if (!drag) return;
        e.preventDefault();
        v.querySelectorAll('.gm-col').forEach(c => c.classList.toggle('gm-dropzone', c === col));
        const after = [...col.querySelectorAll(':scope > .gm-card:not(.gm-dragging)')]
          .find(c => { const r = c.getBoundingClientRect(); return e.clientY < r.top + r.height / 2; });
        if (after) { if (after.previousElementSibling !== drag) col.insertBefore(drag, after); }
        else if (col.lastElementChild !== drag) col.appendChild(drag);
      });
      col.addEventListener('drop', e => e.preventDefault());
    });
  }

  function wireFinance(v, b, reload, fail) {
    const box = v.querySelector('[data-fin]'); if (!box) return;
    const num = x => +String(x).replace(/[^\d]/g, '') || 0;
    const send = d => post('/api/game/finance', {day: b.day, month: b.month, ...d}).then(reload).catch(fail);
    box.querySelectorAll('[data-fid]').forEach(r => {
      const id = +r.dataset.fid;
      r.querySelector('[data-fpaid]').onchange = e => send({id, paid: e.target.checked ? 1 : 0});
      r.querySelector('[data-ftop]').onclick = () => send({id, top: r.classList.contains('top') ? 0 : 1});
      r.querySelector('[data-fdel]').onclick = () => send({id, delete: true});
      r.querySelectorAll('[data-fe]').forEach(i => {
        const orig = i.value;
        i.onkeydown = e => { if (e.key === 'Enter') i.blur(); if (e.key === 'Escape') { i.value = orig; i.blur(); } };
        i.onchange = () => send({id, [i.dataset.fe]: i.dataset.fe === 'amount' ? num(i.value) : i.value.trim()});
      });
    });
    // перетаскивание строк между списками и внутри списка
    let fd = null;
    box.querySelectorAll('[data-fid]').forEach(r => {
      r.querySelector('.grip').addEventListener('mousedown', () => r.draggable = true);
      r.addEventListener('mouseup', () => { if (fd !== r) r.draggable = false; });
      r.addEventListener('dragstart', e => { if (!r.draggable) return; e.stopPropagation(); fd = r;
        e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', r.dataset.fid);
        setTimeout(() => r.classList.add('gm-fdrag'), 0); });
      r.addEventListener('dragend', e => {
        e.stopPropagation(); r.draggable = false; r.classList.remove('gm-fdrag');
        box.querySelectorAll('.gm-fover').forEach(x => x.classList.remove('gm-fover'));
        if (fd !== r) return; fd = null;
        const sec = r.closest('[data-fkind]');
        send({id: +r.dataset.fid, kind: sec.dataset.fkind,
          order: [...sec.querySelectorAll('[data-fid]')].map(x => +x.dataset.fid)});
      });
    });
    box.querySelectorAll('[data-fkind]').forEach(sec => {
      sec.addEventListener('dragover', e => {
        if (!fd) return;
        e.preventDefault(); e.stopPropagation();
        box.querySelectorAll('[data-fkind]').forEach(x => x.classList.toggle('gm-fover', x === sec));
        const rows = [...sec.querySelectorAll('[data-fid]:not(.gm-fdrag)')];
        const before = rows.find(x => { const q = x.getBoundingClientRect(); return e.clientY < q.top + q.height / 2; })
          || sec.querySelector('.gm-fr.add');
        if (before && before.previousElementSibling !== fd) sec.insertBefore(fd, before);
      });
      sec.addEventListener('drop', e => { e.preventDefault(); e.stopPropagation(); });
    });
    box.querySelectorAll('[data-fnew]').forEach(i => {
      const k = i.dataset.fnew, am = box.querySelector(`[data-fnewam="${k}"]`);
      const add = () => { if (i.value.trim()) send({kind: k, title: i.value.trim(), amount: num(am.value)}); };
      i.onkeydown = am.onkeydown = e => { if (e.key === 'Enter') add(); };
    });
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
