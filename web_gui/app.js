(() => {
  const params = new URLSearchParams(window.location.search);
  const savedApi = params.get("api") || localStorage.getItem("hg_api_base") || "";
  let apiBase = savedApi ? savedApi.replace(/\/+$/, "") : "";
  if (!apiBase && window.location.protocol.startsWith("http")) {
    apiBase = window.location.origin;
  }

  let latestState = null;
  let pendingState = null;
  let scrollDeferTimer = null;
  let isUserScrolling = false;
  let sortCol = "rank";
  let sortAsc = true;
  let mobileRound = null;
  let mobileFilter = "ALL";
  let desktopScope = "ACTIVE";
  let dragMoved = false;
  let ws = null;
  let pollTimer = null;

  const $ = (id) => document.getElementById(id);

  function patchHtmlPreserveScroll(el, html, scrollAncestorSelector) {
    if (!el || el.dataset.lastHtml === html) return;
    const scroller = scrollAncestorSelector ? el.closest(scrollAncestorSelector) : el;
    const prevTop = scroller ? scroller.scrollTop : 0;
    const prevLeft = scroller ? scroller.scrollLeft : 0;
    el.innerHTML = html;
    el.dataset.lastHtml = html;
    if (scroller) {
      scroller.scrollTop = prevTop;
      scroller.scrollLeft = prevLeft;
    }
  }

  function markScrolling() {
    isUserScrolling = true;
    if (scrollDeferTimer) clearTimeout(scrollDeferTimer);
    scrollDeferTimer = setTimeout(() => {
      isUserScrolling = false;
      if (pendingState) {
        const next = pendingState;
        pendingState = null;
        renderAll(next);
      }
    }, 450);
  }

  const ICONS = {
    alert: `<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>`,
    skull: `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/><path d="M8 20v2h8v-2"/><path d="M12.5 17l-.5-1-.5 1h1z"/><path d="M16 20a2 2 0 0 0 1.56-3.25 8 8 0 1 0-11.12 0A2 2 0 0 0 8 20"/></svg>`,
    crown: `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 4l3 12h14l3-12-6 7-4-7-4 7-6-7zm3 16h14"/></svg>`,
    flame: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg>`,
    trophy: `<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>`,
    scissors: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/><line x1="8.12" y1="8.12" x2="12" y2="12"/></svg>`,
    info: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>`,
  };

  function stripEmojis(str) {
    return String(str || "")
      .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function fmtInr(usd, fx) {
    return "₹" + Math.round(usd * fx).toLocaleString("en-IN");
  }

  function fmtDual(usd, fx) {
    return `${fmtInr(usd, fx)} ($${usd.toFixed(2)})`;
  }

  function fmtPx(px) {
    if (px >= 1) return "$" + px.toFixed(4);
    if (px >= 0.01) return "$" + px.toFixed(5);
    return "$" + px.toFixed(6);
  }

  function fmtCountdown(endsAt) {
    const rem = Math.max(0, Math.floor(endsAt - Date.now() / 1000));
    const h = Math.floor(rem / 3600);
    const m = Math.floor((rem % 3600) / 60);
    const s = rem % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
  }

  function buildSparkline(values, width = 90, height = 24) {
    if (!values || values.length < 2) {
      return `<svg width="${width}" height="${height}"></svg>`;
    }
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;
    const pts = values
      .map((v, i) => {
        const x = (i / (values.length - 1)) * width;
        const y = height - 2 - ((v - min) / span) * (height - 4);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    const stroke = values[values.length - 1] >= values[0] ? "#22c55e" : "#f43f5e";
    return `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><polyline fill="none" stroke="${stroke}" stroke-width="1.8" points="${pts}"/></svg>`;
  }

  function buildEquityChart(values, baselineUsd, width = 780, height = 96) {
    if (!values || values.length < 2) {
      return `<div class="muted" style="padding:1.8rem;text-align:center">Awaiting equity ticks (baseline $${baselineUsd.toFixed(2)})</div>`;
    }
    const min = Math.min(...values, baselineUsd);
    const max = Math.max(...values, baselineUsd);
    const span = max - min || 0.1;
    const padY = 10;
    const innerH = height - padY * 2;
    const baseY = padY + innerH - ((baselineUsd - min) / span) * innerH;
    const pts = values
      .map((v, i) => {
        const x = (i / (values.length - 1)) * width;
        const y = padY + innerH - ((v - min) / span) * innerH;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    const stroke = values[values.length - 1] >= baselineUsd ? "#22c55e" : "#f43f5e";
    return `<svg width="100%" height="${height}" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">
      <line x1="0" y1="${baseY.toFixed(1)}" x2="${width}" y2="${baseY.toFixed(1)}" stroke="#475569" stroke-dasharray="4 4" stroke-width="1"/>
      <polyline fill="none" stroke="${stroke}" stroke-width="2.2" points="${pts}"/>
      <text x="6" y="13" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">$${max.toFixed(2)}</text>
      <text x="6" y="${height - 4}" fill="#94a3b8" font-size="11" font-family="JetBrains Mono">$${min.toFixed(2)}</text>
      <text x="${width - 96}" y="${Math.max(12, baseY - 4).toFixed(1)}" fill="#94a3b8" font-size="10" font-family="JetBrains Mono">Start $${baselineUsd.toFixed(2)}</text>
    </svg>`;
  }

  function formatTradeAmount(tr) {
    if (tr.action === "OPEN") {
      return `<span class="muted">Fee $${tr.fee_usd.toFixed(2)}</span>`;
    }
    const cls = tr.pnl_usd >= 0 ? "pos-text" : "neg-text";
    return `<span class="${cls}">${tr.pnl_usd >= 0 ? "+" : ""}$${tr.pnl_usd.toFixed(2)}</span>`;
  }

  function statusBadgeInner(status) {
    if (status === "LIQUIDATED") return `${ICONS.skull}<span>Liquidated</span>`;
    if (status === "CHAMPION") return `${ICONS.crown}<span>Champion</span>`;
    return status === "ALIVE" ? "Alive" : "Eliminated";
  }

  function statusBadgeHtml(status) {
    return `<span class="status-badge status-${status}">${statusBadgeInner(status)}</span>`;
  }

  function buildStandardOrder64() {
    let seeds = [1, 2];
    while (seeds.length < 64) {
      const nextSum = seeds.length * 2 + 1;
      const expanded = [];
      for (const s of seeds) expanded.push(s, nextSum - s);
      seeds = expanded;
    }
    return seeds;
  }

  function setConnection(status, text) {
    $("conn-badge").className = `conn-pill ${status}`;
    $("conn-text").textContent = text;
  }

  function renderHud(state) {
    const t = state.tournament;
    if (!t) return;
    $("hud-round").textContent = `${t.phase} · ${t.current_round}`;
    $("hud-timer").textContent = t.phase === "COMPLETED" ? "Finished" : fmtCountdown(t.round_ends_at);
    const alive = state.bots.filter((b) => b.status === "ALIVE" || b.status === "CHAMPION").length;
    const dead = state.bots.filter((b) => b.status === "ELIMINATED" || b.status === "LIQUIDATED").length;
    $("hud-alive").textContent = `${alive} / ${state.bots.length}`;
    $("hud-dead").textContent = String(dead);

    const banner = $("champion-banner");
    if (t.champion_bot_id) {
      const champ = state.bots.find((b) => b.id === t.champion_bot_id);
      if (champ) {
        banner.classList.remove("hidden");
        $("champ-name").textContent = `#${champ.seed || 1} ${champ.name}`;
        $("champ-meta").textContent = `${champ.archetype} · ${fmtDual(champ.equity_usd, t.usd_inr_rate)} (${champ.pnl_pct >= 0 ? "+" : ""}${champ.pnl_pct.toFixed(2)}%)`;
        $("champ-inspect-btn").onclick = () => openBotModal(champ.id);
      }
    } else {
      banner.classList.add("hidden");
    }
  }

  function renderBracket(state) {
    const container = $("bracket-tree");
    const mobileList = $("mobile-bracket-list");
    const t = state.tournament;
    if (!t) return;
    const fx = t.usd_inr_rate || 93.02;
    const botById = new Map(state.bots.map((b) => [b.id, b]));
    const roundsOrder = ["R64", "R32", "S16", "E8", "F4", "FINALE"];

    const byRound = {};
    for (const r of roundsOrder) byRound[r] = [];
    for (const m of state.matchups || []) {
      if (byRound[m.round_code]) byRound[m.round_code].push(m);
    }

    const roundNames = {
      PRELIM: "Projected 64-Bot Bracket (Live Seeding)",
      R64: "64-Bot Single-Elimination Bracket",
      R32: "Round of 32 → Grand Finale",
      S16: "Sweet 16 → Grand Finale",
      E8: "Elite 8 → Grand Finale",
      F4: "Final 4 → Grand Finale",
      FINALE: "Grand Finale",
      CHAMPION: "Tournament Complete",
    };

    if (mobileRound === null) {
      if (roundsOrder.includes(t.current_round)) mobileRound = t.current_round;
      else if (t.phase === "COMPLETED" || t.current_round === "CHAMPION") mobileRound = "FINALE";
      else mobileRound = "R64";
      document.querySelectorAll(".round-pill").forEach((p) => {
        p.classList.toggle("active", p.dataset.round === mobileRound);
      });
    }
    let isProjected = false;
    if (t.current_round === "PRELIM" && byRound.R64.length === 0) {
      isProjected = true;
      $("bracket-title").textContent = roundNames.PRELIM;
      const sorted = [...state.bots].sort((a, b) => b.pnl_pct - a.pnl_pct || a.id - b.id);
      const order = buildStandardOrder64();
      for (let i = 0; i < 32; i++) {
        const ba = sorted[order[2 * i] - 1];
        const bb = sorted[order[2 * i + 1] - 1];
        if (ba && bb) {
          byRound.R64.push({
            round_code: "R64",
            match_index: i,
            bot_a_id: ba.id,
            bot_b_id: bb.id,
            bot_a_seed: order[2 * i],
            bot_b_seed: order[2 * i + 1],
            bot_a_pnl_pct: ba.pnl_pct,
            bot_b_pnl_pct: bb.pnl_pct,
            bot_a_equity_usd: ba.equity_usd,
            bot_b_equity_usd: bb.equity_usd,
            winner_id: null,
            is_upset: 0,
            status: "PROJECTED",
          });
        }
      }
    } else if (desktopScope.startsWith("Q")) {
      const qLabels = { Q1: "Q1 (#1 Seed Region)", Q2: "Q2 (#4 Seed Region)", Q3: "Q3 (#2 Seed Region)", Q4: "Q4 (#3 Seed Region)" };
      $("bracket-title").textContent = `Region View · ${qLabels[desktopScope] || desktopScope}`;
    } else {
      $("bracket-title").textContent = desktopScope === "ALL" ? roundNames.R64 : (roundNames[t.current_round] || roundNames.R64);
    }

    function slotHtml(botId, seed, pnl, eqUsd, match) {
      if (!botId) {
        return `<div class="match-slot"><span class="slot-left"><span class="seed-tag">--</span><span class="bot-label muted">TBD</span></span><span class="slot-right">--</span></div>`;
      }
      const bot = botById.get(botId);
      const name = bot ? bot.name : `Bot#${botId}`;
      const status = bot ? bot.status : "ALIVE";
      const isWinner = match && match.winner_id === botId;
      const isLoser = match && match.winner_id && match.winner_id !== botId;
      let cls = "match-slot";
      if (isWinner) cls += " winner";
      else if (status === "LIQUIDATED") cls += " liquidated";
      else if (isLoser || status === "ELIMINATED") cls += " eliminated";

      const pCls = pnl >= 0 ? "pos-text" : "neg-text";
      const liqIcon = status === "LIQUIDATED" ? `<span class="neg-text" title="Liquidated">${ICONS.skull}</span>` : "";
      return `
        <div class="${cls}" data-bot-id="${botId}" title="${name} | ${fmtDual(eqUsd, fx)}">
          <span class="slot-left">
            <span class="seed-tag">#${seed}</span>
            <span class="bot-label">${name}${liqIcon}</span>
          </span>
          <span class="slot-right">
            <div class="${pCls}">${pnl >= 0 ? "+" : ""}${pnl.toFixed(1)}%</div>
            <div class="muted" style="font-size:0.62rem">${fmtInr(eqUsd, fx)}</div>
          </span>
        </div>
      `;
    }

    function cardHtml(m) {
      const upsetCls = m.is_upset ? " upset" : "";
      const cardTitle = m.is_upset ? ' title="Upset: lower seed eliminated higher seed"' : "";
      return `<div class="match-card${upsetCls}"${cardTitle}>
        ${slotHtml(m.bot_a_id, m.bot_a_seed, m.bot_a_pnl_pct, m.bot_a_equity_usd, m)}
        ${slotHtml(m.bot_b_id, m.bot_b_seed, m.bot_b_pnl_pct, m.bot_b_equity_usd, m)}
      </div>`;
    }

    function colHtml(title, matches) {
      return `<div class="bracket-col"><div class="bracket-col-title">${title}</div>${matches.map(cardHtml).join("")}</div>`;
    }

    function getSlice(roundCode, totalCount, start, count) {
      const arr = byRound[roundCode] || [];
      const out = [];
      for (let i = start; i < start + count; i++) {
        out.push(
          arr[i] || {
            bot_a_id: null,
            bot_b_id: null,
            bot_a_seed: "-",
            bot_b_seed: "-",
            bot_a_pnl_pct: 0,
            bot_b_pnl_pct: 0,
            bot_a_equity_usd: t.initial_capital_usd,
            bot_b_equity_usd: t.initial_capital_usd,
            winner_id: null,
          }
        );
      }
      return out;
    }

    function sliceHalf(roundCode, totalCount, isRight) {
      const half = totalCount / 2;
      return getSlice(roundCode, totalCount, isRight ? half : 0, half);
    }

    const fin = (byRound.FINALE && byRound.FINALE[0]) || {
      bot_a_id: null,
      bot_b_id: null,
      bot_a_seed: "-",
      bot_b_seed: "-",
      bot_a_pnl_pct: 0,
      bot_b_pnl_pct: 0,
      bot_a_equity_usd: t.initial_capital_usd,
      bot_b_equity_usd: t.initial_capital_usd,
      winner_id: null,
    };

    const champ = t.champion_bot_id ? botById.get(t.champion_bot_id) : null;
    const centerHtml = `
      <div class="bracket-col center-finale">
        <div class="bracket-col-title">Grand Finale</div>
        ${cardHtml(fin)}
        <div class="trophy-box">
          <div class="trophy-icon">${ICONS.trophy}</div>
          <div class="muted" style="font-size:0.69rem">Champion (Real ₹2,000)</div>
          <div class="trophy-name">${champ ? champ.name : isProjected ? "Seeding Live" : "TBD"}</div>
        </div>
      </div>
    `;

    const colsMeta = [
      { code: "R64", label: "R64", total: 32 },
      { code: "R32", label: "R32", total: 16 },
      { code: "S16", label: "Sweet 16", total: 8 },
      { code: "E8", label: "Elite 8", total: 4 },
      { code: "F4", label: "Final 4", total: 2 },
    ];

    let desktopCols = [];
    let isFocusedTree = false;
    if (desktopScope.startsWith("Q")) {
      const qIdx = { Q1: 0, Q2: 1, Q3: 2, Q4: 3 }[desktopScope] || 0;
      isFocusedTree = true;
      desktopCols = [
        colHtml("Round of 64", getSlice("R64", 32, qIdx * 8, 8)),
        colHtml("Round of 32", getSlice("R32", 16, qIdx * 4, 4)),
        colHtml("Sweet 16", getSlice("S16", 8, qIdx * 2, 2)),
        colHtml("Elite 8", getSlice("E8", 4, qIdx, 1)),
      ];
    } else {
      let startIdx = 0;
      if (desktopScope === "ACTIVE") {
        const curIdx = roundsOrder.indexOf(t.current_round);
        if (curIdx >= 2) startIdx = Math.min(3, curIdx - 1);
        else if (t.phase === "COMPLETED" || t.current_round === "CHAMPION") startIdx = 3;
      }
      const vis = colsMeta.slice(startIdx);
      isFocusedTree = vis.length <= 3;
      desktopCols = [
        ...vis.map((c) => colHtml(`${c.label} (L)`, sliceHalf(c.code, c.total, false))),
        centerHtml,
        ...[...vis].reverse().map((c) => colHtml(`${c.label} (R)`, sliceHalf(c.code, c.total, true))),
      ];
    }

    container.classList.toggle("focused", isFocusedTree);
    const panControls = $("pan-controls");
    if (panControls) panControls.classList.toggle("hidden", isFocusedTree);

    patchHtmlPreserveScroll(container, desktopCols.join(""), ".bracket-scroll");

    const allRoundMatches = byRound[mobileRound] || [];
    const upsetCount = allRoundMatches.filter((m) => m.is_upset).length;
    const hasQuarters = ["R64", "R32", "S16"].includes(mobileRound) && allRoundMatches.length > 0;
    const filterContainer = $("mobile-filter-pills");
    if (filterContainer) {
      if (!allRoundMatches.length) {
        filterContainer.innerHTML = "";
      } else {
        const chips = [
          { id: "ALL", label: `All (${allRoundMatches.length})` },
          ...(upsetCount > 0 ? [{ id: "UPSETS", label: `Upsets (${upsetCount})` }] : []),
          ...(hasQuarters
            ? [
                { id: "Q1", label: "Q1 (#1)" },
                { id: "Q2", label: "Q2 (#4)" },
                { id: "Q3", label: "Q3 (#2)" },
                { id: "Q4", label: "Q4 (#3)" },
              ]
            : []),
        ];
        if (!chips.some((c) => c.id === mobileFilter)) mobileFilter = "ALL";
        filterContainer.innerHTML = chips
          .map(
            (c) =>
              `<button class="filter-pill${mobileFilter === c.id ? " active" : ""}" data-filter="${c.id}">${c.label}</button>`
          )
          .join("");
      }
    }

    let visibleMobile = allRoundMatches;
    if (mobileFilter === "UPSETS") {
      visibleMobile = allRoundMatches.filter((m) => m.is_upset);
    } else if (mobileFilter.startsWith("Q") && hasQuarters) {
      const qIdx = { Q1: 0, Q2: 1, Q3: 2, Q4: 3 }[mobileFilter] || 0;
      const totalM = { R64: 32, R32: 16, S16: 8 }[mobileRound] || allRoundMatches.length;
      const qSize = Math.max(1, totalM / 4);
      visibleMobile = allRoundMatches.slice(qIdx * qSize, (qIdx + 1) * qSize);
    }

    const mobileHtml = visibleMobile.length
      ? visibleMobile.map(cardHtml).join("")
      : `<div class="muted" style="padding:1rem 0">${
          allRoundMatches.length
            ? "No matches match this filter."
            : `Matchups for ${mobileRound} will unlock when the prior round finishes.`
        }</div>`;
    patchHtmlPreserveScroll(mobileList, mobileHtml);
  }

  function renderLeaderboard(state) {
    const t = state.tournament;
    const fx = t ? t.usd_inr_rate : 93.02;
    const search = $("search-bot").value.trim().toLowerCase();
    const archFilter = $("filter-archetype").value;
    const statusFilter = $("filter-status").value;

    const rankedList = [...state.bots].sort(
      (a, b) => (a.seed || 999) - (b.seed || 999) || b.pnl_pct - a.pnl_pct || a.id - b.id
    );
    const rankMap = new Map(rankedList.map((b, i) => [b.id, b.seed || i + 1]));

    let rows = state.bots.map((b) => {
      const totalTrades = b.wins + b.losses;
      const winrate = totalTrades > 0 ? (b.wins / totalTrades) * 100 : 0;
      return { ...b, rank: rankMap.get(b.id) || b.id, winrate };
    });

    if (search) rows = rows.filter((b) => b.name.toLowerCase().includes(search));
    if (archFilter !== "ALL") rows = rows.filter((b) => b.archetype === archFilter);
    if (statusFilter !== "ALL") rows = rows.filter((b) => b.status === statusFilter);

    rows.sort((a, b) => {
      let va, vb;
      if (sortCol === "rank") { va = a.rank; vb = b.rank; }
      else if (sortCol === "name") { va = a.name; vb = b.name; }
      else if (sortCol === "odds") { va = Number(a.champion_prob_pct || 0); vb = Number(b.champion_prob_pct || 0); }
      else if (sortCol === "archetype") { va = a.archetype; vb = b.archetype; }
      else if (sortCol === "winrate") { va = a.winrate; vb = b.winrate; }
      else if (sortCol === "ls") { va = a.long_trades + a.short_trades; vb = b.long_trades + b.short_trades; }
      else if (sortCol === "lev") { va = a.max_leverage_used; vb = b.max_leverage_used; }
      else if (sortCol === "equity") { va = a.equity_usd; vb = b.equity_usd; }
      else if (sortCol === "cum_pnl") { va = Number(a.cumulative_pnl_pct || 0); vb = Number(b.cumulative_pnl_pct || 0); }
      else { va = a.pnl_pct; vb = b.pnl_pct; }
      if (va < vb) return sortAsc ? -1 : 1;
      if (va > vb) return sortAsc ? 1 : -1;
      return 0;
    });

    const body = $("leaderboard-body");
    const html = [];
    rows.forEach((b, i) => {
      if (sortCol === "rank" && sortAsc && i === 64 && rows.length > 64) {
        html.push(`<tr class="cutoff-row"><td colspan="11"><span class="cutoff-inner">${ICONS.scissors}<span>Top 64 Qualification Cutoff — Seeds #65–#100 Eliminated</span></span></td></tr>`);
      }
      const pCls = b.pnl_pct >= 0 ? "pos-text" : "neg-text";
      const cumPct = Number(b.cumulative_pnl_pct ?? b.pnl_pct);
      const cumUsd = Number(b.cumulative_pnl_usd ?? (b.realized_pnl_usd + b.unrealized_pnl_usd));
      const cCls = cumPct >= 0 ? "pos-text" : "neg-text";
      html.push(`
        <tr data-bot-id="${b.id}">
          <td class="mono">#${b.rank}</td>
          <td><strong>${b.name}</strong></td>
          <td class="muted">${b.archetype}</td>
          <td class="mono">${b.winrate.toFixed(0)}% (${b.wins}W/${b.losses}L)</td>
          <td class="mono">${b.long_trades}L / ${b.short_trades}S</td>
          <td class="mono">${b.max_leverage_used || b.preferred_leverage}x</td>
          <td class="mono">${fmtDual(b.equity_usd, fx)}</td>
          <td class="mono ${pCls}">${b.pnl_pct >= 0 ? "+" : ""}${b.pnl_pct.toFixed(2)}%</td>
          <td class="mono ${cCls}">${cumPct >= 0 ? "+" : ""}${cumPct.toFixed(2)}% (${cumUsd >= 0 ? "+" : ""}$${cumUsd.toFixed(2)})</td>
          <td>${buildSparkline(b.equity_history)}</td>
          <td>${statusBadgeHtml(b.status)}</td>
        </tr>
      `);
    });
    patchHtmlPreserveScroll(body, html.join(""), ".table-wrap");
  }

  function renderRounds(state) {
    const t = state.tournament;
    const fx = t ? t.usd_inr_rate : 93.02;
    const rounds = state.round_history || [];
    const container = $("round-history-grid");
    if (!rounds.length) {
      patchHtmlPreserveScroll(
        container,
        `<div class="muted" style="padding:1rem 0">Completed rounds and their Top 3 podiums will appear here as each round finishes.</div>`
      );
      return;
    }

    const html = rounds.map((rh) => {
      const podium = (rh.top3 || []).map((b, idx) => {
        const pCls = b.pnl_pct >= 0 ? "pos-text" : "neg-text";
        return `
          <div class="podium-row" data-bot-id="${b.bot_id}">
            <div>
              <span class="podium-rank r${idx + 1}">#${idx + 1}</span>
              <strong>${b.name}</strong>
              ${b.seed ? `<span class="seed-tag"> (Seed #${b.seed})</span>` : ""}
              <div class="muted" style="font-size:0.7rem;margin-left:28px">${b.archetype} · ${b.wins}W/${b.losses}L</div>
            </div>
            <div style="text-align:right" class="mono">
              <div class="${pCls}">${b.pnl_pct >= 0 ? "+" : ""}${b.pnl_pct.toFixed(2)}%</div>
              <div class="muted" style="font-size:0.68rem">${fmtDual(b.ending_usd, fx)}</div>
            </div>
          </div>
        `;
      }).join("");

      const ended = new Date(rh.ended_at * 1000).toLocaleString();
      return `
        <div class="round-card">
          <div class="round-card-head">
            <span class="round-badge">${rh.round_code}</span>
            <span class="muted" style="font-size:0.72rem">${ended}</span>
          </div>
          <div class="muted">
            ${rh.participants_count} competed &rarr; <strong>${rh.survivors_count}</strong> advanced &middot; ${rh.liquidations_count} liquidated &middot; ${rh.upsets_count} upsets
          </div>
          ${rh.biggest_upset ? `<div class="muted" style="color:var(--gold);font-size:0.76rem">Biggest upset: ${rh.biggest_upset}</div>` : ""}
          <div class="podium-list">${podium}</div>
        </div>
      `;
    }).join("");
    patchHtmlPreserveScroll(container, html);
  }

  function renderPositionsAndTrades(state) {
    const t = state.tournament;
    const fx = t ? t.usd_inr_rate : 93.02;
    const botById = new Map(state.bots.map((b) => [b.id, b]));
    const positions = state.positions || [];
    $("open-pos-count").textContent = String(positions.length);

    const posHtml = positions.slice(0, 60).map((p) => {
      const bot = botById.get(p.bot_id);
      const uCls = p.unrealized_pnl_usd >= 0 ? "pos-text" : "neg-text";
      const badge = p.is_new_token ? `<span class="new-token-badge">${ICONS.alert}<span>NEW</span></span>` : "";
      return `
        <tr data-bot-id="${p.bot_id}">
          <td>${bot ? bot.name : p.bot_id}</td>
          <td><strong>${p.coin}</strong>${badge}</td>
          <td class="${p.side === "LONG" ? "pos-text" : "neg-text"}">${p.leverage}x ${p.side}</td>
          <td class="mono hide-sm">${fmtPx(p.entry_price)}</td>
          <td class="mono hide-sm">${fmtPx(p.liquidation_price)}</td>
          <td class="mono ${uCls}">${p.unrealized_pnl_usd >= 0 ? "+" : ""}${fmtDual(p.unrealized_pnl_usd, fx)}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="6" class="muted">No open positions right now.</td></tr>`;
    patchHtmlPreserveScroll($("positions-body"), posHtml, ".table-wrap");

    const tradesHtml = (state.recent_trades || []).slice(0, 60).map((tr) => {
      const badge = tr.is_new_token ? `<span class="new-token-badge">${ICONS.alert}<span>NEW</span></span>` : "";
      return `
        <tr data-bot-id="${tr.bot_id}">
          <td>${tr.bot_name}</td>
          <td class="mono">${tr.action}</td>
          <td><strong>${tr.coin}</strong>${badge}</td>
          <td class="${tr.side === "LONG" ? "pos-text" : "neg-text"}">${tr.leverage}x ${tr.side}</td>
          <td class="mono">${formatTradeAmount(tr)}</td>
          <td class="muted hide-sm">${tr.reason}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="6" class="muted">No trades recorded yet.</td></tr>`;
    patchHtmlPreserveScroll($("trades-body"), tradesHtml, ".table-wrap");
  }

  function renderFeeds(state) {
    const markets = state.markets || [];
    const marketHtml = markets.map((m) => {
      const chg = m.change_15m_pct || 0;
      const cCls = chg >= 0 ? "pos-text" : "neg-text";
      const badge = m.is_new_token ? `<span class="new-token-badge">${ICONS.alert}<span>NEW TOKEN</span></span>` : "";
      return `
        <div class="market-row">
          <div>
            <strong>${m.coin}</strong>${badge}
            <div class="muted" style="font-size:0.69rem">Max ${m.max_leverage}x · Vol $${(m.day_volume_usd / 1e6).toFixed(1)}M</div>
          </div>
          <div style="text-align:right" class="mono">
            <div>${fmtPx(m.mark_px)}</div>
            <div class="${cCls}" style="font-size:0.7rem">${chg >= 0 ? "+" : ""}${chg.toFixed(2)}% (15m)</div>
          </div>
        </div>
      `;
    }).join("") || `<div class="muted">Loading Hyperliquid markets...</div>`;

    const feed = state.kill_feed || [];
    const feedHtml = feed.map((k) => {
      const ts = new Date(k.timestamp * 1000).toLocaleTimeString();
      const icon = k.event_type === "LIQUIDATION" ? ICONS.skull
        : k.event_type === "UPSET" ? ICONS.flame
        : k.event_type === "CHAMPION" ? ICONS.crown
        : ICONS.info;
      return `
        <div class="kill-item ${k.event_type}">
          <span class="kill-icon">${icon}</span>
          <div>
            <div>${stripEmojis(k.message)}</div>
            <div class="muted" style="font-size:0.67rem;margin-top:2px">${ts}</div>
          </div>
        </div>
      `;
    }).join("") || `<div class="muted">Awaiting first Arena event...</div>`;

    patchHtmlPreserveScroll($("market-ticker"), marketHtml);
    patchHtmlPreserveScroll($("mobile-market-ticker"), marketHtml);
    patchHtmlPreserveScroll($("kill-feed"), feedHtml);
    patchHtmlPreserveScroll($("mobile-kill-feed"), feedHtml);
  }

  function renderAll(state) {
    latestState = state;
    renderHud(state);
    if (isUserScrolling) {
      pendingState = state;
      return;
    }
    renderBracket(state);
    renderLeaderboard(state);
    renderRounds(state);
    renderPositionsAndTrades(state);
    renderFeeds(state);
  }

  async function openBotModal(botId) {
    const modal = $("bot-modal");
    modal.classList.remove("hidden");
    let detail = null;
    if (apiBase) {
      try {
        const res = await fetch(`${apiBase}/api/bot/${botId}`);
        if (res.ok) detail = await res.json();
      } catch (_) {}
    }
    if (!detail && latestState) {
      const found = latestState.bots.find((b) => b.id === botId);
      if (found) {
        detail = {
          ...found,
          open_positions: (latestState.positions || []).filter((p) => p.bot_id === botId),
          trade_history: (latestState.recent_trades || []).filter((t) => t.bot_id === botId),
          round_stats: (latestState.bot_round_stats || []).filter((r) => r.bot_id === botId),
        };
      }
    }
    if (!detail) return;
    const fx = latestState?.tournament?.usd_inr_rate || 93.02;
    const startUsd = latestState?.tournament?.initial_capital_usd || 21.50;
    const realPnl = Number(detail.realized_pnl_usd || 0);
    const unrlPnl = Number(detail.unrealized_pnl_usd || 0);
    const cumUsd = Number(detail.cumulative_pnl_usd ?? (realPnl + unrlPnl));
    const cumPct = Number(detail.cumulative_pnl_pct ?? detail.pnl_pct);
    const odds = Number(detail.champion_prob_pct || 0);

    $("modal-bot-name").textContent = `${detail.seed ? `#${detail.seed} ` : ""}${detail.name}`;
    const statusEl = $("modal-bot-status");
    statusEl.className = `status-badge status-${detail.status}`;
    statusEl.innerHTML = statusBadgeInner(detail.status);
    $("modal-bot-sub").textContent = `${detail.archetype} · ${detail.timeframe} · ${detail.direction_bias} · ${detail.config?.thesis || ""}`;
    $("modal-start-eq").textContent = `$${startUsd.toFixed(2)}`;
    $("modal-equity").textContent = fmtDual(detail.equity_usd, fx);
    $("modal-pnl").textContent = `${detail.pnl_pct >= 0 ? "+" : ""}${detail.pnl_pct.toFixed(2)}%`;
    $("modal-pnl").className = `value ${detail.pnl_pct >= 0 ? "pos-text" : "neg-text"}`;
    $("modal-pnl-sub").textContent = `Realized ${realPnl >= 0 ? "+" : ""}$${realPnl.toFixed(2)} | Open ${unrlPnl >= 0 ? "+" : ""}$${unrlPnl.toFixed(2)}`;
    $("modal-cum-pnl").textContent = `${cumPct >= 0 ? "+" : ""}${cumPct.toFixed(2)}%`;
    $("modal-cum-pnl").className = `value ${cumPct >= 0 ? "pos-text" : "neg-text"}`;
    $("modal-cum-sub").textContent = `${cumUsd >= 0 ? "+" : ""}${fmtDual(cumUsd, fx)}`;
    $("modal-odds").textContent = `${odds.toFixed(1)}%`;
    $("modal-wl").textContent = `${detail.wins}W/${detail.losses}L · ${detail.long_trades}L/${detail.short_trades}S`;
    $("modal-sparkline").innerHTML = buildEquityChart(detail.equity_history, startUsd, 780, 92);
    $("modal-json").textContent = JSON.stringify(detail.config, null, 2);

    const rStats = detail.round_stats || [];
    $("modal-rounds").innerHTML = rStats.length
      ? `<table class="arena-table compact" style="min-width:520px"><thead><tr><th>Round</th><th>Start</th><th>End</th><th>Round PnL</th><th>W / L</th><th>Outcome</th></tr></thead><tbody>${rStats.map((r) => {
          const rCls = r.pnl_pct >= 0 ? "pos-text" : "neg-text";
          return `<tr><td class="mono"><strong>${r.round_code}</strong></td><td class="mono">${fmtInr(r.starting_usd, fx)}</td><td class="mono">${fmtDual(r.ending_usd, fx)}</td><td class="mono ${rCls}">${r.pnl_pct >= 0 ? "+" : ""}${r.pnl_pct.toFixed(2)}% (${r.pnl_usd >= 0 ? "+" : ""}$${r.pnl_usd.toFixed(2)})</td><td class="mono">${r.wins}W/${r.losses}L</td><td class="mono">${r.outcome}</td></tr>`;
        }).join("")}</tbody></table>`
      : `<div class="muted">No round history recorded yet.</div>`;

    const ops = detail.open_positions || [];
    $("modal-positions").innerHTML = ops.length
      ? ops.map((p) => {
          const roePct = p.margin_usd > 0 ? (p.unrealized_pnl_usd / p.margin_usd) * 100 : 0;
          const badge = p.is_new_token ? `<span class="new-token-badge">${ICONS.alert}<span>NEW</span></span>` : "";
          return `<div class="market-row"><span><strong>${p.coin}</strong>${badge} · ${p.leverage}x ${p.side} ($${p.margin_usd.toFixed(2)} margin) @ ${fmtPx(p.entry_price)} → Mark ${fmtPx(p.mark_price)} (Liq ${fmtPx(p.liquidation_price)})</span><span class="mono ${p.unrealized_pnl_usd >= 0 ? "pos-text" : "neg-text"}">${p.unrealized_pnl_usd >= 0 ? "+" : ""}${fmtDual(p.unrealized_pnl_usd, fx)} (${roePct >= 0 ? "+" : ""}${roePct.toFixed(1)}% ROE)</span></div>`;
        }).join("")
      : `<div class="muted">No open positions.</div>`;

    const trs = detail.trade_history || [];
    $("modal-trades").innerHTML = trs.length
      ? trs.slice(0, 30).map((t) => `<div><span class="mono">${t.action}</span> <strong>${t.coin}</strong> ${t.leverage}x ${t.side} · <span class="mono">${formatTradeAmount(t)}</span> <span class="muted">(${t.reason})</span></div>`).join("")
      : `<div class="muted">No trades executed yet.</div>`;
  }

  function closeModal() {
    $("bot-modal").classList.add("hidden");
  }

  async function fetchSnapshot() {
    if (!apiBase) return;
    try {
      const res = await fetch(`${apiBase}/api/state`);
      if (res.ok) {
        renderAll(await res.json());
        setConnection("live", "Live");
      }
    } catch (_) {
      setConnection("offline", "Offline");
    }
  }

  function connectTransport() {
    if (ws) { try { ws.close(); } catch (_) {} ws = null; }
    if (pollTimer) clearInterval(pollTimer);
    if (!apiBase) {
      setConnection("offline", "Set API");
      return;
    }
    $("api-url-input").value = apiBase;
    fetchSnapshot();

    const wsUrl = apiBase.replace(/^http/, "ws") + "/ws";
    try {
      ws = new WebSocket(wsUrl);
      ws.onopen = () => setConnection("live", "Live WS");
      ws.onmessage = (ev) => {
        try {
          renderAll(JSON.parse(ev.data));
          setConnection("live", "Live WS");
        } catch (_) {}
      };
      ws.onerror = () => setConnection("offline", "Reconnecting");
      ws.onclose = () => {
        setConnection("offline", "Polling");
        pollTimer = setInterval(fetchSnapshot, 5000);
      };
    } catch (_) {
      pollTimer = setInterval(fetchSnapshot, 5000);
    }
  }

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  document.querySelectorAll(".round-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll(".round-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      mobileRound = pill.dataset.round;
      mobileFilter = "ALL";
      if (latestState) renderBracket(latestState);
    });
  });

  $("mobile-filter-pills")?.addEventListener("click", (ev) => {
    const pill = ev.target.closest(".filter-pill");
    if (!pill) return;
    mobileFilter = pill.dataset.filter || "ALL";
    if (latestState) renderBracket(latestState);
  });

  document.querySelectorAll(".scope-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll(".scope-pill").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      desktopScope = pill.dataset.scope || "ACTIVE";
      if (latestState) renderBracket(latestState);
    });
  });

  $("pan-left-btn")?.addEventListener("click", () => {
    $("bracket-scroll")?.scrollBy({ left: -340, behavior: "smooth" });
  });

  $("pan-right-btn")?.addEventListener("click", () => {
    $("bracket-scroll")?.scrollBy({ left: 340, behavior: "smooth" });
  });

  // Grab-and-drag horizontal pan inside desktop bracket without blocking vertical page wheel scroll
  const bracketScroller = $("bracket-scroll");
  if (bracketScroller) {
    let isDown = false;
    let startX = 0;
    let startLeft = 0;
    bracketScroller.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || e.target.closest("button, a, input, select")) return;
      isDown = true;
      dragMoved = false;
      startX = e.pageX;
      startLeft = bracketScroller.scrollLeft;
    });
    window.addEventListener("mousemove", (e) => {
      if (!isDown) return;
      const dx = e.pageX - startX;
      if (Math.abs(dx) > 5) {
        dragMoved = true;
        bracketScroller.classList.add("dragging");
        bracketScroller.scrollLeft = startLeft - dx;
      }
    });
    const endDrag = () => {
      if (!isDown) return;
      isDown = false;
      bracketScroller.classList.remove("dragging");
      if (dragMoved) setTimeout(() => { dragMoved = false; }, 50);
    };
    window.addEventListener("mouseup", endDrag);
  }

  document.querySelectorAll("th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const col = th.dataset.sort;
      if (sortCol === col) sortAsc = !sortAsc;
      else { sortCol = col; sortAsc = col === "rank" || col === "name"; }
      if (latestState) renderLeaderboard(latestState);
    });
  });

  ["search-bot", "filter-archetype", "filter-status"].forEach((id) => {
    $(id).addEventListener("input", () => latestState && renderLeaderboard(latestState));
  });

  $("zoom-fit-btn").addEventListener("click", () => {
    const tree = $("bracket-tree");
    tree.classList.toggle("compact");
    $("zoom-fit-btn").textContent = tree.classList.contains("compact") ? "Full Width" : "Compact View";
  });

  $("api-toggle-btn").addEventListener("click", () => {
    $("api-drawer").classList.toggle("hidden");
  });

  $("api-save-btn").addEventListener("click", () => {
    const val = $("api-url-input").value.trim().replace(/\/+$/, "");
    if (val) {
      apiBase = val;
      localStorage.setItem("hg_api_base", val);
      $("api-drawer").classList.add("hidden");
      connectTransport();
    }
  });

  $("modal-close").addEventListener("click", closeModal);
  $("modal-backdrop").addEventListener("click", closeModal);

  // Single delegated click handler for all bot rows/cards across views
  document.addEventListener("click", (ev) => {
    if (dragMoved) return;
    const target = ev.target.closest("[data-bot-id]");
    if (target) openBotModal(Number(target.dataset.botId));
  });

  // Pause list re-renders while user is actively scrolling/touching any box or page
  document.addEventListener("scroll", markScrolling, { capture: true, passive: true });
  document.addEventListener("touchmove", markScrolling, { capture: true, passive: true });

  setInterval(() => {
    if (latestState?.tournament && latestState.tournament.phase !== "COMPLETED") {
      $("hud-timer").textContent = fmtCountdown(latestState.tournament.round_ends_at);
    }
  }, 1000);

  connectTransport();
})();
