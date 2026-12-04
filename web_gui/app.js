(() => {
  const params = new URLSearchParams(window.location.search);
  const savedApi = params.get("api") || localStorage.getItem("hg_api_base") || "";
  let apiBase = savedApi ? savedApi.replace(/\/+$/, "") : "";
  if (!apiBase && window.location.protocol.startsWith("http")) {
    apiBase = window.location.origin;
  }

  let latestState = null;
  let sortCol = "rank";
  let sortAsc = true;
  let ws = null;
  let pollTimer = null;

  const $ = (id) => document.getElementById(id);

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
    const stroke = values[values.length - 1] >= values[0] ? "#10b981" : "#ef4444";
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
    const stroke = values[values.length - 1] >= baselineUsd ? "#10b981" : "#ef4444";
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

  function buildStandardOrder64() {
    let seeds = [1, 2];
    while (seeds.length < 64) {
      const nextSum = seeds.length * 2 + 1;
      const expanded = [];
      for (const s of seeds) {
        expanded.push(s, nextSum - s);
      }
      seeds = expanded;
    }
    return seeds;
  }

  function setConnection(status, text) {
    const badge = $("conn-badge");
    badge.className = `hud-pill conn-pill ${status}`;
    $("conn-text").textContent = text;
  }

  function renderHud(state) {
    const t = state.tournament;
    if (!t) return;
    $("hud-round").textContent = `${t.phase} · ${t.current_round}`;
    $("hud-timer").textContent = t.phase === "COMPLETED" ? "FINISHED" : fmtCountdown(t.round_ends_at);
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
    const t = state.tournament;
    if (!t) return;
    const fx = t.usd_inr_rate || 93.02;
    const botById = new Map(state.bots.map((b) => [b.id, b]));
    const roundsOrder = ["R64", "R32", "S16", "E8", "F4", "FINALE"];

    // Group actual matchups by round
    const byRound = {};
    for (const r of roundsOrder) byRound[r] = [];
    for (const m of state.matchups || []) {
      if (byRound[m.round_code]) byRound[m.round_code].push(m);
    }

    // If still in PRELIM, render a projected R64 preview from live rankings
    let isProjected = false;
    if (t.current_round === "PRELIM" && byRound.R64.length === 0) {
      isProjected = true;
      $("bracket-title").textContent = "Projected 64-Bot Single-Elimination Bracket (Live Seeding)";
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
    } else {
      $("bracket-title").textContent = "64-Bot Single-Elimination Bracket";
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
      const skull = status === "LIQUIDATED" ? " 💀" : "";
      return `
        <div class="${cls}" data-bot-id="${botId}" title="${name} | ${fmtDual(eqUsd, fx)}">
          <span class="slot-left">
            <span class="seed-tag">#${seed}</span>
            <span class="bot-label">${name}${skull}</span>
          </span>
          <span class="slot-right">
            <div class="${pCls}">${pnl >= 0 ? "+" : ""}${pnl.toFixed(1)}%</div>
            <div class="muted" style="font-size:0.62rem">${fmtInr(eqUsd, fx)}</div>
          </span>
        </div>
      `;
    }

    function colHtml(title, matches) {
      const cards = matches
        .map((m) => {
          const upsetCls = m.is_upset ? " upset" : "";
          return `<div class="match-card${upsetCls}">
            ${slotHtml(m.bot_a_id, m.bot_a_seed, m.bot_a_pnl_pct, m.bot_a_equity_usd, m)}
            ${slotHtml(m.bot_b_id, m.bot_b_seed, m.bot_b_pnl_pct, m.bot_b_equity_usd, m)}
          </div>`;
        })
        .join("");
      return `<div class="bracket-col"><div class="bracket-col-title">${title}</div>${cards}</div>`;
    }

    function sliceHalf(roundCode, totalCount, isRight) {
      const arr = byRound[roundCode] || [];
      const half = totalCount / 2;
      const out = [];
      const start = isRight ? half : 0;
      for (let i = start; i < start + half; i++) {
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
        <div class="bracket-col-title">GRAND FINALE</div>
        <div class="match-card${fin.is_upset ? " upset" : ""}">
          ${slotHtml(fin.bot_a_id, fin.bot_a_seed, fin.bot_a_pnl_pct, fin.bot_a_equity_usd, fin)}
          ${slotHtml(fin.bot_b_id, fin.bot_b_seed, fin.bot_b_pnl_pct, fin.bot_b_equity_usd, fin)}
        </div>
        <div class="trophy-box">
          <div class="trophy-emoji">🏆</div>
          <div class="muted" style="font-size:0.68rem">CHAMPION (REAL ₹2,000)</div>
          <div class="trophy-name">${champ ? champ.name : isProjected ? "SEEDING LIVE" : "TBD"}</div>
        </div>
      </div>
    `;

    container.innerHTML = [
      colHtml("R64 (L)", sliceHalf("R64", 32, false)),
      colHtml("R32 (L)", sliceHalf("R32", 16, false)),
      colHtml("Sweet 16 (L)", sliceHalf("S16", 8, false)),
      colHtml("Elite 8 (L)", sliceHalf("E8", 4, false)),
      colHtml("Final 4 (L)", sliceHalf("F4", 2, false)),
      centerHtml,
      colHtml("Final 4 (R)", sliceHalf("F4", 2, true)),
      colHtml("Elite 8 (R)", sliceHalf("E8", 4, true)),
      colHtml("Sweet 16 (R)", sliceHalf("S16", 8, true)),
      colHtml("R32 (R)", sliceHalf("R32", 16, true)),
      colHtml("R64 (R)", sliceHalf("R64", 32, true)),
    ].join("");

    container.querySelectorAll("[data-bot-id]").forEach((el) => {
      el.addEventListener("click", () => openBotModal(Number(el.dataset.botId)));
    });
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
      else if (sortCol === "archetype") { va = a.archetype; vb = b.archetype; }
      else if (sortCol === "winrate") { va = a.winrate; vb = b.winrate; }
      else if (sortCol === "ls") { va = a.long_trades + a.short_trades; vb = b.long_trades + b.short_trades; }
      else if (sortCol === "lev") { va = a.max_leverage_used; vb = b.max_leverage_used; }
      else if (sortCol === "equity") { va = a.equity_usd; vb = b.equity_usd; }
      else { va = a.pnl_pct; vb = b.pnl_pct; }
      if (va < vb) return sortAsc ? -1 : 1;
      if (va > vb) return sortAsc ? 1 : -1;
      return 0;
    });

    const body = $("leaderboard-body");
    const html = [];
    rows.forEach((b, i) => {
      if (sortCol === "rank" && sortAsc && i === 64 && rows.length > 64) {
        html.push(`<tr class="cutoff-row"><td colspan="10">✂️ TOP 64 QUALIFICATION CUTOFF — SEEDS #65–#100 ELIMINATED ✂️</td></tr>`);
      }
      const pCls = b.pnl_pct >= 0 ? "pos-text" : "neg-text";
      const statusText = b.status === "LIQUIDATED" ? "LIQUIDATED 💀" : b.status === "CHAMPION" ? "CHAMPION 👑" : b.status;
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
          <td>${buildSparkline(b.equity_history)}</td>
          <td><span class="status-badge status-${b.status}">${statusText}</span></td>
        </tr>
      `);
    });
    body.innerHTML = html.join("");
    body.querySelectorAll("tr[data-bot-id]").forEach((tr) => {
      tr.addEventListener("click", () => openBotModal(Number(tr.dataset.botId)));
    });
  }

  function renderPositionsAndTrades(state) {
    const t = state.tournament;
    const fx = t ? t.usd_inr_rate : 93.02;
    const botById = new Map(state.bots.map((b) => [b.id, b]));
    const positions = state.positions || [];
    $("open-pos-count").textContent = String(positions.length);

    $("positions-body").innerHTML = positions.slice(0, 60).map((p) => {
      const bot = botById.get(p.bot_id);
      const uCls = p.unrealized_pnl_usd >= 0 ? "pos-text" : "neg-text";
      const badge = p.is_new_token ? `<span class="new-token-badge">⚠️ NEW</span>` : "";
      return `
        <tr data-bot-id="${p.bot_id}">
          <td>${bot ? bot.name : p.bot_id}</td>
          <td><strong>${p.coin}</strong>${badge}</td>
          <td class="${p.side === "LONG" ? "pos-text" : "neg-text"}">${p.side}</td>
          <td class="mono">${p.leverage}x</td>
          <td class="mono">${fmtPx(p.entry_price)}</td>
          <td class="mono">${fmtPx(p.liquidation_price)}</td>
          <td class="mono ${uCls}">${p.unrealized_pnl_usd >= 0 ? "+" : ""}${fmtDual(p.unrealized_pnl_usd, fx)}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="7" class="muted">No open positions right now.</td></tr>`;

    $("trades-body").innerHTML = (state.recent_trades || []).slice(0, 60).map((tr) => {
      const badge = tr.is_new_token ? `<span class="new-token-badge">⚠️</span>` : "";
      return `
        <tr data-bot-id="${tr.bot_id}">
          <td>${tr.bot_name}</td>
          <td class="mono">${tr.action}</td>
          <td><strong>${tr.coin}</strong>${badge}</td>
          <td class="${tr.side === "LONG" ? "pos-text" : "neg-text"}">${tr.leverage}x ${tr.side}</td>
          <td class="mono">${formatTradeAmount(tr)}</td>
          <td class="muted">${tr.reason}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="6" class="muted">No trades recorded yet.</td></tr>`;

    document.querySelectorAll("#positions-body tr[data-bot-id], #trades-body tr[data-bot-id]").forEach((tr) => {
      tr.addEventListener("click", () => openBotModal(Number(tr.dataset.botId)));
    });
  }

  function renderSidebar(state) {
    const markets = state.markets || [];
    $("market-ticker").innerHTML = markets.map((m) => {
      const chg = m.change_15m_pct || 0;
      const cCls = chg >= 0 ? "pos-text" : "neg-text";
      const badge = m.is_new_token ? `<span class="new-token-badge">⚠️ NEW TOKEN</span>` : "";
      return `
        <div class="market-row">
          <div>
            <strong>${m.coin}</strong>${badge}
            <div class="muted" style="font-size:0.68rem">Max ${m.max_leverage}x · Vol $${(m.day_volume_usd / 1e6).toFixed(1)}M</div>
          </div>
          <div style="text-align:right" class="mono">
            <div>${fmtPx(m.mark_px)}</div>
            <div class="${cCls}" style="font-size:0.7rem">${chg >= 0 ? "+" : ""}${chg.toFixed(2)}% (15m)</div>
          </div>
        </div>
      `;
    }).join("") || `<div class="muted">Loading Hyperliquid markets...</div>`;

    const feed = state.kill_feed || [];
    $("kill-feed").innerHTML = feed.map((k) => {
      const ts = new Date(k.timestamp * 1000).toLocaleTimeString();
      return `<div class="kill-item ${k.event_type}"><div>${k.message}</div><div class="muted" style="font-size:0.66rem;margin-top:2px">${ts}</div></div>`;
    }).join("") || `<div class="muted">Awaiting first Arena event...</div>`;
  }

  function renderAll(state) {
    latestState = state;
    renderHud(state);
    renderBracket(state);
    renderLeaderboard(state);
    renderPositionsAndTrades(state);
    renderSidebar(state);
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
        };
      }
    }
    if (!detail) return;
    const fx = latestState?.tournament?.usd_inr_rate || 93.02;
    const startUsd = latestState?.tournament?.initial_capital_usd || 21.50;
    const realPnl = Number(detail.realized_pnl_usd || 0);
    const unrlPnl = Number(detail.unrealized_pnl_usd || 0);

    $("modal-bot-name").textContent = `${detail.seed ? `#${detail.seed} ` : ""}${detail.name}`;
    $("modal-bot-status").textContent = detail.status;
    $("modal-bot-status").className = `status-badge status-${detail.status}`;
    $("modal-bot-sub").textContent = `${detail.archetype} · ${detail.timeframe} · ${detail.direction_bias} · ${detail.config?.thesis || ""}`;
    $("modal-start-eq").textContent = `$${startUsd.toFixed(2)}`;
    $("modal-equity").textContent = fmtDual(detail.equity_usd, fx);
    $("modal-pnl").textContent = `${detail.pnl_pct >= 0 ? "+" : ""}${detail.pnl_pct.toFixed(2)}%`;
    $("modal-pnl").className = `value ${detail.pnl_pct >= 0 ? "pos-text" : "neg-text"}`;
    $("modal-pnl-sub").textContent = `Realized ${realPnl >= 0 ? "+" : ""}$${realPnl.toFixed(2)} | Open ${unrlPnl >= 0 ? "+" : ""}$${unrlPnl.toFixed(2)}`;
    $("modal-wl").textContent = `${detail.wins}W / ${detail.losses}L`;
    $("modal-ls").textContent = `${detail.long_trades}L / ${detail.short_trades}S`;
    $("modal-sparkline").innerHTML = buildEquityChart(detail.equity_history, startUsd, 780, 92);
    $("modal-json").textContent = JSON.stringify(detail.config, null, 2);

    const ops = detail.open_positions || [];
    $("modal-positions").innerHTML = ops.length
      ? ops.map((p) => {
          const roePct = p.margin_usd > 0 ? (p.unrealized_pnl_usd / p.margin_usd) * 100 : 0;
          return `<div class="market-row"><span><strong>${p.coin}</strong> ${p.is_new_token ? "⚠️ NEW TOKEN" : ""} · ${p.leverage}x ${p.side} ($${p.margin_usd.toFixed(2)} margin) @ ${fmtPx(p.entry_price)} → Mark ${fmtPx(p.mark_price)} (Liq ${fmtPx(p.liquidation_price)})</span><span class="mono ${p.unrealized_pnl_usd >= 0 ? "pos-text" : "neg-text"}">${p.unrealized_pnl_usd >= 0 ? "+" : ""}${fmtDual(p.unrealized_pnl_usd, fx)} (${roePct >= 0 ? "+" : ""}${roePct.toFixed(1)}% ROE)</span></div>`;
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
        const data = await res.json();
        renderAll(data);
        setConnection("live", "POLL LIVE");
      }
    } catch (_) {
      setConnection("offline", "OFFLINE");
    }
  }

  function connectTransport() {
    if (ws) {
      try { ws.close(); } catch (_) {}
      ws = null;
    }
    if (pollTimer) clearInterval(pollTimer);
    if (!apiBase) {
      setConnection("offline", "SET API URL");
      return;
    }
    $("api-url-input").value = apiBase;
    fetchSnapshot();

    const wsUrl = apiBase.replace(/^http/, "ws") + "/ws";
    try {
      ws = new WebSocket(wsUrl);
      ws.onopen = () => setConnection("live", "LIVE WS");
      ws.onmessage = (ev) => {
        try {
          renderAll(JSON.parse(ev.data));
          setConnection("live", "LIVE WS");
        } catch (_) {}
      };
      ws.onerror = () => setConnection("offline", "RECONNECTING");
      ws.onclose = () => {
        setConnection("offline", "POLL FALLBACK");
        pollTimer = setInterval(fetchSnapshot, 5000);
      };
    } catch (_) {
      pollTimer = setInterval(fetchSnapshot, 5000);
    }
  }

  // Event listeners
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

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

  $("api-save-btn").addEventListener("click", () => {
    const val = $("api-url-input").value.trim().replace(/\/+$/, "");
    if (val) {
      apiBase = val;
      localStorage.setItem("hg_api_base", val);
      connectTransport();
    }
  });

  $("modal-close").addEventListener("click", closeModal);
  $("modal-backdrop").addEventListener("click", closeModal);
  setInterval(() => {
    if (latestState?.tournament && latestState.tournament.phase !== "COMPLETED") {
      $("hud-timer").textContent = fmtCountdown(latestState.tournament.round_ends_at);
    }
  }, 1000);

  connectTransport();
})();
