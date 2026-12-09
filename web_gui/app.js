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
  let activeVariant = "primary";
  let sortCol = "rank";
  let sortAsc = true;
  let mobileRound = null;
  let mobileFilter = "ALL";
  let desktopScope = "ACTIVE";
  let dragMoved = false;
  let ws = null;
  let pollTimer = null;

  const $ = (id) => document.getElementById(id);

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function stripEmojis(str) {
    return String(str || "")
      .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE0F}]/gu, "")
      .replace(/\s+/g, " ")
      .trim();
  }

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
    skull: `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="12" r="1"/><circle cx="15" cy="12" r="1"/><path d="M8 20v2h8v-2"/><path d="M12.5 17l-.5-1-.5 1h1z"/><path d="M16 20a2 2 0 0 0 1.56-3.25 8 8 0 1 0-11.12 0A2 2 0 0 0 8 20"/></svg>`,
    crown: `<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M2 4l3 12h14l3-12-6 7-4-7-4 7-6-7zm3 16h14"/></svg>`,
    trophy: `<svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>`,
    scissors: `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/><line x1="8.12" y1="8.12" x2="12" y2="12"/></svg>`,
  };

  function fmtInr(usd, fx) {
    return "₹" + Math.round(Number(usd || 0) * Number(fx || 93.02)).toLocaleString("en-IN");
  }

  function fmtDual(usd, fx) {
    const val = Number(usd || 0);
    return `${fmtInr(val, fx)} ($${val.toFixed(2)})`;
  }

  function fmtPx(px) {
    const v = Number(px || 0);
    if (v >= 1) return "$" + v.toFixed(4);
    if (v >= 0.01) return "$" + v.toFixed(5);
    return "$" + v.toFixed(6);
  }

  function fmtDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec || 0)));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ${s % 60}s`;
    const h = Math.floor(m / 60);
    return `${h}h ${m % 60}m`;
  }

  function fmtTimeShort(ts) {
    if (!ts) return "--";
    return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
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
    const stroke = values[values.length - 1] >= values[0] ? "#2dd4bf" : "#f45b69";
    return `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><polyline fill="none" stroke="${stroke}" stroke-width="1.8" points="${pts}"/></svg>`;
  }

  function buildDualEquityChart(primaryHist, shadowHist, baselineUsd, width = 880, height = 165) {
    const pVals = (primaryHist || []).map((h) => Number(h.equity_usd));
    const sVals = (shadowHist || []).map((h) => Number(h.equity_usd));
    const allVals = [...pVals, ...sVals, baselineUsd];
    if (pVals.length < 2 && sVals.length < 2) {
      return `<div class="muted" style="padding:3rem 1rem;text-align:center">Live equity history is accumulating (baseline $${baselineUsd.toFixed(2)} USDC). Curves render automatically once multiple ticks are logged.</div>`;
    }
    const min = Math.min(...allVals) * 0.996;
    const max = Math.max(...allVals) * 1.004;
    const span = max - min || 0.25;
    const padX = 6;
    const padY = 12;
    const innerW = width - padX * 2;
    const innerH = height - padY * 2;

    const toPts = (vals) => {
      if (!vals.length) return "";
      if (vals.length === 1) {
        const y = padY + innerH - ((vals[0] - min) / span) * innerH;
        return `${padX},${y.toFixed(1)} ${padX + innerW},${y.toFixed(1)}`;
      }
      return vals
        .map((v, i) => {
          const x = padX + (i / (vals.length - 1)) * innerW;
          const y = padY + innerH - ((v - min) / span) * innerH;
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        })
        .join(" ");
    };

    const baseY = padY + innerH - ((baselineUsd - min) / span) * innerH;
    const pPts = toPts(pVals);
    const sPts = toPts(sVals);
    const pArea = pVals.length >= 2
      ? `${pPts} ${padX + innerW},${height - padY} ${padX},${height - padY}`
      : "";
    const latestP = pVals.length ? pVals[pVals.length - 1] : baselineUsd;
    const latestS = sVals.length ? sVals[sVals.length - 1] : baselineUsd;

    return `<div class="chart-canvas-wrap">
      <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">
        <defs>
          <linearGradient id="flagshipAreaGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#2dd4bf" stop-opacity="0.24"/>
            <stop offset="100%" stop-color="#2dd4bf" stop-opacity="0.0"/>
          </linearGradient>
        </defs>
        <line x1="${padX}" y1="${baseY.toFixed(1)}" x2="${width - padX}" y2="${baseY.toFixed(1)}" stroke="#2c384e" stroke-dasharray="5 4" stroke-width="1.2"/>
        ${pArea ? `<polygon fill="url(#flagshipAreaGrad)" points="${pArea}"/>` : ""}
        ${sPts ? `<polyline fill="none" stroke="#e5a93b" stroke-width="2.1" opacity="0.88" points="${sPts}"/>` : ""}
        ${pPts ? `<polyline fill="none" stroke="#2dd4bf" stroke-width="2.5" points="${pPts}"/>` : ""}
      </svg>
      <span class="chart-axis-tag top-left">$${max.toFixed(2)}</span>
      <span class="chart-axis-tag bot-left">$${min.toFixed(2)}</span>
      <span class="chart-axis-tag top-right">Start $${baselineUsd.toFixed(2)} · Flagship $${latestP.toFixed(2)} · Shadow $${latestS.toFixed(2)}</span>
    </div>`;
  }

  function buildEquityChart(values, baselineUsd, width = 780, height = 96) {
    if (!values || values.length < 2) {
      return `<div class="muted" style="padding:1.8rem;text-align:center">Baseline $${baselineUsd.toFixed(2)}</div>`;
    }
    const min = Math.min(...values, baselineUsd);
    const max = Math.max(...values, baselineUsd);
    const span = max - min || 0.1;
    const padY = 8;
    const innerH = height - padY * 2;
    const baseY = padY + innerH - ((baselineUsd - min) / span) * innerH;
    const pts = values
      .map((v, i) => {
        const x = (i / (values.length - 1)) * width;
        const y = padY + innerH - ((v - min) / span) * innerH;
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      })
      .join(" ");
    const latest = values[values.length - 1];
    const stroke = latest >= baselineUsd ? "#2dd4bf" : "#f45b69";
    return `<div class="chart-canvas-wrap">
      <svg viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">
        <line x1="0" y1="${baseY.toFixed(1)}" x2="${width}" y2="${baseY.toFixed(1)}" stroke="#2c384e" stroke-dasharray="4 4" stroke-width="1"/>
        <polyline fill="none" stroke="${stroke}" stroke-width="2.2" points="${pts}"/>
      </svg>
      <span class="chart-axis-tag top-left">$${max.toFixed(2)}</span>
      <span class="chart-axis-tag bot-left">$${min.toFixed(2)}</span>
      <span class="chart-axis-tag top-right">Start $${baselineUsd.toFixed(2)} · End $${latest.toFixed(2)}</span>
    </div>`;
  }

  function statusBadgeInner(status) {
    if (status === "LIQUIDATED") return `${ICONS.skull}<span>Liquidated</span>`;
    if (status === "CHAMPION") return `${ICONS.crown}<span>Champion</span>`;
    return status === "ALIVE" ? "Alive" : "Eliminated";
  }

  function statusBadgeHtml(status) {
    return `<span class="status-badge status-${escHtml(status)}">${statusBadgeInner(status)}</span>`;
  }

  function formatTradeAmount(tr) {
    if (tr.action === "OPEN") {
      return `<span class="muted">Fee $${Number(tr.fee_usd || 0).toFixed(3)}</span>`;
    }
    const pnl = Number(tr.net_pnl_usd ?? tr.pnl_usd ?? 0);
    const cls = pnl >= 0 ? "pos-text" : "neg-text";
    return `<span class="${cls}">${pnl >= 0 ? "+" : ""}$${pnl.toFixed(2)}</span>`;
  }

  function setConnection(status, text) {
    const badge = $("conn-badge");
    const label = $("conn-text");
    if (badge) badge.className = `conn-pill ${status}`;
    if (label) label.textContent = text;
  }

  /* =========================================================
     PAPER TRADING RENDERER
     ========================================================= */
  function renderPaperTrading(state) {
    const paper = state.paper;
    if (!paper || !paper.variants) return;

    const primary = paper.variants.primary;
    const shadow = paper.variants.shadow;
    const fx = primary?.usd_inr_rate || state.tournament?.usd_inr_rate || 93.02;

    const alphaEl = $("hero-alpha-delta");
    if (alphaEl && primary && shadow) {
      const delta = Number(primary.total_return_pct || 0) - Number(shadow.total_return_pct || 0);
      alphaEl.textContent = `${delta >= 0 ? "+" : ""}${delta.toFixed(2)}%`;
      alphaEl.className = `mono ${delta >= 0 ? "pos-text" : "neg-text"}`;
    }

    // Update top variant comparison cards
    for (const [key, v] of [["primary", primary], ["shadow", shadow]]) {
      if (!v) continue;
      const nameEl = $(`vc-${key}-name`);
      const subEl = $(`vc-${key}-sub`);
      const statusEl = $(`vc-${key}-status`);
      const eqEl = $(`vc-${key}-eq`);
      const retEl = $(`vc-${key}-ret`);
      const wrEl = $(`vc-${key}-wr`);
      const pfEl = $(`vc-${key}-pf`);
      if (nameEl) nameEl.textContent = v.label;
      if (subEl) subEl.textContent = v.subtitle;
      if (statusEl) {
        statusEl.textContent = v.status === "PAUSED_DRAWDOWN" ? "COOLDOWN" : v.status;
        statusEl.className = `vc-status${v.status === "PAUSED_DRAWDOWN" ? " paused" : ""}`;
      }
      if (eqEl) eqEl.textContent = fmtDual(v.equity_usd, fx);
      if (retEl) {
        retEl.textContent = `${v.total_return_pct >= 0 ? "+" : ""}${v.total_return_pct.toFixed(2)}%`;
        retEl.className = `vc-v mono ${v.total_return_pct >= 0 ? "pos-text" : "neg-text"}`;
      }
      if (wrEl) wrEl.textContent = `${v.win_rate_pct.toFixed(1)}% (${v.wins}W/${v.losses}L)`;
      if (pfEl) pfEl.textContent = v.total_closed_trades ? v.profit_factor.toFixed(2) : "--";
    }

    document.querySelectorAll(".variant-card").forEach((c) => {
      c.classList.toggle("active", c.dataset.variant === activeVariant);
    });

    const cur = paper.variants[activeVariant] || primary || shadow;
    if (!cur) return;

    // Dual Equity Chart
    const chartBox = $("paper-equity-chart");
    if (chartBox) {
      patchHtmlPreserveScroll(
        chartBox,
        buildDualEquityChart(primary?.equity_history, shadow?.equity_history, cur.initial_capital_usd)
      );
    }

    // Selected track heading & exit chips
    const titleEl = $("stats-panel-title");
    const subEl = $("stats-panel-sub");
    if (titleEl) titleEl.textContent = `Quantitative Telemetry — ${cur.label}`;
    if (subEl) subEl.textContent = `${cur.total_closed_trades} closed trades · ${cur.signals_evaluated} signals evaluated · ${cur.guard_blocks} risk guard blocks`;

    const exitMap = cur.exit_reason_counts || {};
    const exitHtml = Object.entries(exitMap)
      .map(([k, n]) => `<span class="exit-chip mono">${escHtml(k)}: ${n}</span>`)
      .join("") || `<span class="exit-chip muted">No exits yet</span>`;
    patchHtmlPreserveScroll($("paper-exit-chips"), exitHtml);

    // 4-Card Headline KPI Strip + 12-Cell Quant Telemetry Matrix
    const netCls = cur.net_pnl_usd >= 0 ? "pos-text" : "neg-text";
    const realCls = cur.realized_pnl_usd >= 0 ? "pos-text" : "neg-text";
    const unrlCls = cur.unrealized_pnl_usd >= 0 ? "pos-text" : "neg-text";
    const dailyCls = cur.daily_pnl_usd >= 0 ? "pos-text" : "neg-text";
    const expCls = cur.expectancy_usd >= 0 ? "pos-text" : "neg-text";
    const realInrSign = cur.realized_pnl_usd >= 0 ? "+" : "";
    const curStreak = Number(cur.current_streak || 0);
    const streakText = curStreak > 0 ? `${curStreak}W` : (curStreak < 0 ? `${Math.abs(curStreak)}L` : "0");
    const coins = cur.per_coin_stats || [];
    const topCoin = coins.length ? coins[0] : null;
    const calmar = Number(cur.calmar_ratio || 0);
    const feeDrag = Number(cur.fee_drag_pct || 0);
    const avgLev = Number(cur.avg_leverage || 0);
    const totalEntries = cur.long_trades + cur.short_trades;
    const sigPassRate = cur.signals_evaluated > 0 ? ((totalEntries / cur.signals_evaluated) * 100.0) : 0.0;

    const kpiCards = [
      { k: "Account Equity", v: fmtDual(cur.equity_usd, fx), s: `Start ${fmtDual(cur.initial_capital_usd, fx)} · Peak $${cur.peak_equity_usd.toFixed(2)}`, cls: "" },
      { k: "Total Return", v: `${cur.total_return_pct >= 0 ? "+" : ""}${cur.total_return_pct.toFixed(2)}%`, s: `Net ${cur.net_pnl_usd >= 0 ? "+" : ""}$${cur.net_pnl_usd.toFixed(2)} after fees`, cls: netCls },
      { k: "Profit Factor", v: cur.total_closed_trades ? cur.profit_factor.toFixed(2) : "--", s: `Expectancy ${cur.expectancy_usd >= 0 ? "+" : ""}$${cur.expectancy_usd.toFixed(3)} / trade`, cls: expCls },
      { k: "Max Drawdown", v: `${cur.max_drawdown_pct.toFixed(2)}%`, s: `Calmar ${calmar.toFixed(2)} · Current ${cur.current_drawdown_pct.toFixed(2)}%`, cls: cur.max_drawdown_pct > 10 ? "neg-text" : "" },
    ];
    const kpiHtml = kpiCards
      .map(
        (c) => `<div class="kpi-card">
          <span class="q-label">${escHtml(c.k)}</span>
          <span class="q-val mono ${c.cls}">${escHtml(c.v)}</span>
          <span class="q-sub">${escHtml(c.s)}</span>
        </div>`
      )
      .join("");
    patchHtmlPreserveScroll($("paper-kpi-strip"), kpiHtml);

    const cells = [
      { k: "Realized PnL", v: `${cur.realized_pnl_usd >= 0 ? "+" : ""}$${cur.realized_pnl_usd.toFixed(2)}`, s: `${realInrSign}${fmtInr(cur.realized_pnl_usd, fx)}`, cls: realCls },
      { k: "Unrealized PnL", v: `${cur.unrealized_pnl_usd >= 0 ? "+" : ""}$${cur.unrealized_pnl_usd.toFixed(2)}`, s: `${cur.open_positions_count} open position(s)`, cls: unrlCls },
      { k: "Win Rate & Streak", v: `${cur.win_rate_pct.toFixed(1)}% (${cur.wins}W/${cur.losses}L)`, s: `Streak ${streakText} · Best ${cur.max_win_streak || 0}W / Worst ${cur.max_loss_streak || 0}L`, cls: "" },
      { k: "Avg Win / Avg Loss", v: `+$${cur.avg_win_usd.toFixed(2)} / $${cur.avg_loss_usd.toFixed(2)}`, s: `Best +$${cur.best_trade_usd.toFixed(2)} · Worst $${cur.worst_trade_usd.toFixed(2)}`, cls: "" },
      { k: "Directional Splits", v: `${cur.long_trades}L / ${cur.short_trades}S`, s: `L-WR ${cur.long_win_rate_pct.toFixed(0)}% ($${Number(cur.long_pnl_usd || 0).toFixed(2)}) · S-WR ${cur.short_win_rate_pct.toFixed(0)}% ($${Number(cur.short_pnl_usd || 0).toFixed(2)})`, cls: "" },
      { k: "Daily PnL & Breaker", v: `${cur.daily_pnl_pct >= 0 ? "+" : ""}${cur.daily_pnl_pct.toFixed(2)}%`, s: `Limit -${cur.daily_limit_pct.toFixed(0)}% · ${cur.status}`, cls: dailyCls },
      { k: "Notional Volume", v: `$${cur.total_volume_usd.toLocaleString("en-US", { maximumFractionDigits: 0 })}`, s: `${totalEntries} entries · Avg ${avgLev.toFixed(1)}x lev`, cls: "" },
      { k: "Taker Fees (0.045%)", v: `$${cur.total_fees_usd.toFixed(3)}`, s: `${feeDrag.toFixed(2)}% of start capital`, cls: "" },
      { k: "Orderbook Slippage", v: `$${cur.total_slippage_usd.toFixed(3)}`, s: `Avg ${cur.avg_slippage_bps.toFixed(1)} bps across fills`, cls: "" },
      { k: "Avg Hold Duration", v: fmtDuration(cur.avg_hold_seconds), s: `${cur.total_closed_trades} completed round-trips`, cls: "" },
      { k: "Signal Selectivity", v: `${sigPassRate.toFixed(1)}%`, s: `${cur.signals_evaluated} scans · ${cur.guard_blocks} risk blocks`, cls: "" },
      { k: "Top Performing Asset", v: topCoin ? `${topCoin.coin}` : "--", s: topCoin ? `${topCoin.net_pnl_usd >= 0 ? "+" : ""}$${topCoin.net_pnl_usd.toFixed(2)} (${topCoin.wins}W/${topCoin.losses}L)` : "Awaiting closed trades", cls: topCoin && topCoin.net_pnl_usd >= 0 ? "pos-text" : "" },
    ];

    const quantHtml = cells
      .map(
        (c) => `<div class="q-cell">
          <span class="q-label">${escHtml(c.k)}</span>
          <span class="q-val mono ${c.cls}">${escHtml(c.v)}</span>
          <span class="q-sub">${escHtml(c.s)}</span>
        </div>`
      )
      .join("");
    patchHtmlPreserveScroll($("paper-quant-grid"), quantHtml);

    // Open Positions (public-safe: no raw SL/TP prices)
    const openPos = cur.open_positions || [];
    $("paper-open-count").textContent = String(openPos.length);
    const posHtml = openPos.length
      ? openPos
          .map((p) => {
            const upnl = Number(p.unrealized_pnl_usd || 0);
            const roe = p.margin_usd > 0 ? (upnl / p.margin_usd) * 100 : 0;
            const uCls = upnl >= 0 ? "pos-text" : "neg-text";
            return `<tr>
              <td><strong>${escHtml(p.coin)}</strong></td>
              <td class="${p.side === "LONG" ? "pos-text" : "neg-text"}">${p.leverage}x ${escHtml(p.side)}</td>
              <td class="mono">${fmtPx(p.entry_price)}</td>
              <td class="mono">${fmtPx(p.mark_price)}</td>
              <td><span class="prot-pill">SL / TP / Trail Active</span></td>
              <td class="mono ${uCls}">${upnl >= 0 ? "+" : ""}$${upnl.toFixed(2)} (${roe >= 0 ? "+" : ""}${roe.toFixed(1)}%)</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="6" class="muted empty-cell">No open paper positions right now. Monitoring live candles &amp; orderbooks.</td></tr>`;
    patchHtmlPreserveScroll($("paper-positions-body"), posHtml, ".table-wrap");

    // Asset Attribution
    const coinHtml = coins.length
      ? coins
          .map((c) => {
            const pCls = c.net_pnl_usd >= 0 ? "pos-text" : "neg-text";
            return `<tr>
              <td><strong>${escHtml(c.coin)}</strong></td>
              <td class="mono">${c.trades} (${c.wins}W/${c.losses}L)</td>
              <td class="mono">${c.win_rate_pct.toFixed(0)}%</td>
              <td class="mono">$${Number(c.volume_usd).toFixed(0)}</td>
              <td class="mono ${pCls}">${c.net_pnl_usd >= 0 ? "+" : ""}$${c.net_pnl_usd.toFixed(2)}</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="5" class="muted empty-cell">Per-asset attribution populates after the first closed trade.</td></tr>`;
    patchHtmlPreserveScroll($("paper-coin-body"), coinHtml, ".table-wrap");

    // Trade Ledger
    const trades = cur.recent_trades || [];
    const tradesHtml = trades.length
      ? trades
          .map((tr) => {
            const pxText = tr.exit_price
              ? `${fmtPx(tr.entry_price)} &rarr; ${fmtPx(tr.exit_price)}`
              : `${fmtPx(tr.entry_price)}`;
            const slipTxt = tr.action === "LIQUIDATED" ? "--" : `${Number(tr.slippage_bps || 0).toFixed(1)} bps`;
            const holdTxt = tr.action === "OPEN" ? "--" : fmtDuration(tr.hold_seconds);
            return `<tr>
              <td class="mono muted">${fmtTimeShort(tr.timestamp)}</td>
              <td class="mono">${escHtml(tr.action)}</td>
              <td><strong>${escHtml(tr.coin)}</strong></td>
              <td class="${tr.side === "LONG" ? "pos-text" : "neg-text"}">${tr.leverage}x ${escHtml(tr.side)}</td>
              <td class="mono">${pxText}</td>
              <td class="mono">${slipTxt}</td>
              <td class="mono">$${Number(tr.fee_usd || 0).toFixed(3)}</td>
              <td class="mono">${holdTxt}</td>
              <td class="mono">${formatTradeAmount(tr)}</td>
              <td class="muted">${escHtml(tr.reason)}</td>
            </tr>`;
          })
          .join("")
      : `<tr><td colspan="10" class="muted empty-cell">No simulated fills recorded yet.</td></tr>`;
    patchHtmlPreserveScroll($("paper-trades-body"), tradesHtml, ".table-wrap");

    // Market Watch Rail
    const markets = state.markets || [];
    const marketHtml = markets.length
      ? markets
          .map((m) => {
            const chg = Number(m.change_15m_pct || 0);
            const cCls = chg >= 0 ? "pos-text" : "neg-text";
            return `<div class="market-row">
              <div>
                <strong>${escHtml(m.coin)}</strong>
                <div class="muted" style="font-size:0.7rem">Max ${m.max_leverage}x · Vol $${(Number(m.day_volume_usd || 0) / 1e6).toFixed(1)}M</div>
              </div>
              <div style="text-align:right" class="mono">
                <div>${fmtPx(m.mark_px)}</div>
                <div class="${cCls}" style="font-size:0.71rem">${chg >= 0 ? "+" : ""}${chg.toFixed(2)}% (15m)</div>
              </div>
            </div>`;
          })
          .join("")
      : `<div class="muted">Connecting to Hyperliquid market feed...</div>`;
    patchHtmlPreserveScroll($("paper-market-list"), marketHtml);

    // Events Rail
    const evs = cur.recent_events || [];
    const evHtml = evs.length
      ? evs
          .map(
            (e) => `<div class="event-item ${escHtml(e.event_type)}">
              <div>${escHtml(e.message)}</div>
              <div class="muted" style="font-size:0.68rem;margin-top:2px">${fmtTimeShort(e.timestamp)}</div>
            </div>`
          )
          .join("")
      : `<div class="muted">Awaiting execution &amp; guard events...</div>`;
    patchHtmlPreserveScroll($("paper-events-list"), evHtml);
  }

  /* =========================================================
     TOURNAMENT ARCHIVE RENDERER (SEPARATE HISTORICAL LOG)
     ========================================================= */
  function renderArchiveBanner(state) {
    const t = state.tournament;
    if (!t) return;
    const fx = t.usd_inr_rate || 93.02;
    const champ = t.champion_bot_id ? state.bots.find((b) => b.id === t.champion_bot_id) : null;
    if (champ) {
      $("champ-name").textContent = `#${champ.seed || 1} ${champ.name}`;
      $("champ-meta").textContent = `Sole Survivor · Final Round ${fmtDual(champ.equity_usd, fx)} (${champ.pnl_pct >= 0 ? "+" : ""}${champ.pnl_pct.toFixed(2)}%) · Total Cumul. ${champ.cumulative_pnl_pct >= 0 ? "+" : ""}${Number(champ.cumulative_pnl_pct || 0).toFixed(2)}%`;
      $("champ-inspect-btn").onclick = () => openBotModal(champ.id);
      const totT = (champ.wins || 0) + (champ.losses || 0);
      const wrEl = $("arch-champ-wr");
      if (wrEl) wrEl.textContent = totT > 0 ? `${((champ.wins / totT) * 100).toFixed(1)}% (${champ.wins}W/${champ.losses}L)` : "--";
    }
    $("arch-total-bots").textContent = String(state.bots?.length || 100);
    $("arch-total-rounds").textContent = String(state.round_history?.length || 7);
    const totalLiqs = (state.round_history || []).reduce((acc, r) => acc + Number(r.liquidations_count || 0), 0);
    const totalUpsets = (state.round_history || []).reduce((acc, r) => acc + Number(r.upsets_count || 0), 0);
    const liqsEl = $("arch-total-liqs");
    const upsEl = $("arch-total-upsets");
    if (liqsEl) liqsEl.textContent = String(totalLiqs);
    if (upsEl) upsEl.textContent = String(totalUpsets);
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

    if (mobileRound === null) {
      mobileRound = t.phase === "COMPLETED" || t.current_round === "CHAMPION" ? "FINALE" : (roundsOrder.includes(t.current_round) ? t.current_round : "R64");
      document.querySelectorAll(".round-pill").forEach((p) => {
        p.classList.toggle("active", p.dataset.round === mobileRound);
      });
    }

    if (desktopScope.startsWith("Q")) {
      const qLabels = { Q1: "Q1 (#1 Seed Region)", Q2: "Q2 (#4 Seed Region)", Q3: "Q3 (#2 Seed Region)", Q4: "Q4 (#3 Seed Region)" };
      $("bracket-title").textContent = `Region View · ${qLabels[desktopScope] || desktopScope}`;
    } else {
      $("bracket-title").textContent = desktopScope === "ALL" ? "64-Bot Single-Elimination Bracket" : "Season 1 Finals Path & Champion";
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
        <div class="${cls}" data-bot-id="${botId}" title="${escHtml(name)} | ${fmtDual(eqUsd, fx)}">
          <span class="slot-left">
            <span class="seed-tag">#${seed}</span>
            <span class="bot-label">${escHtml(name)}${liqIcon}</span>
          </span>
          <span class="slot-right">
            <div class="${pCls}">${pnl >= 0 ? "+" : ""}${Number(pnl).toFixed(1)}%</div>
            <div class="muted" style="font-size:0.62rem">${fmtInr(eqUsd, fx)}</div>
          </span>
        </div>
      `;
    }

    function cardHtml(m) {
      const upsetCls = m.is_upset ? " upset" : "";
      return `<div class="match-card${upsetCls}">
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
            bot_a_id: null, bot_b_id: null, bot_a_seed: "-", bot_b_seed: "-",
            bot_a_pnl_pct: 0, bot_b_pnl_pct: 0,
            bot_a_equity_usd: t.initial_capital_usd, bot_b_equity_usd: t.initial_capital_usd, winner_id: null,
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
      bot_a_id: null, bot_b_id: null, bot_a_seed: "-", bot_b_seed: "-",
      bot_a_pnl_pct: 0, bot_b_pnl_pct: 0,
      bot_a_equity_usd: t.initial_capital_usd, bot_b_equity_usd: t.initial_capital_usd, winner_id: null,
    };
    const champ = t.champion_bot_id ? botById.get(t.champion_bot_id) : null;
    const centerHtml = `
      <div class="bracket-col center-finale">
        <div class="bracket-col-title">Grand Finale</div>
        ${cardHtml(fin)}
        <div class="trophy-box">
          <div class="trophy-icon">${ICONS.trophy}</div>
          <div class="muted" style="font-size:0.7rem">Season 1 Champion</div>
          <div class="trophy-name">${champ ? escHtml(champ.name) : "TBD"}</div>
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
        startIdx = 3;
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
          .map((c) => `<button class="filter-pill${mobileFilter === c.id ? " active" : ""}" data-filter="${c.id}">${c.label}</button>`)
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
    patchHtmlPreserveScroll(mobileList, visibleMobile.map(cardHtml).join("") || `<div class="muted">No matches recorded.</div>`);
  }

  function renderLeaderboard(state) {
    const t = state.tournament;
    const fx = t ? t.usd_inr_rate : 93.02;
    const search = $("search-bot").value.trim().toLowerCase();
    const statusFilter = $("filter-status").value;

    const roundCounts = new Map();
    for (const rs of state.bot_round_stats || []) {
      roundCounts.set(rs.bot_id, (roundCounts.get(rs.bot_id) || 0) + 1);
    }

    const finishSorted = [...state.bots].sort((a, b) => {
      if (a.status === "CHAMPION" && b.status !== "CHAMPION") return -1;
      if (b.status === "CHAMPION" && a.status !== "CHAMPION") return 1;
      const ra = roundCounts.get(a.id) || (a.seed && a.seed <= 64 ? 2 : 1);
      const rb = roundCounts.get(b.id) || (b.seed && b.seed <= 64 ? 2 : 1);
      if (ra !== rb) return rb - ra;
      if (a.status !== b.status) {
        if (a.status === "LIQUIDATED") return 1;
        if (b.status === "LIQUIDATED") return -1;
      }
      if (b.pnl_pct !== a.pnl_pct) return b.pnl_pct - a.pnl_pct;
      return (a.seed || 999) - (b.seed || 999);
    });
    const placeMap = new Map(finishSorted.map((b, i) => [b.id, i + 1]));

    let rows = state.bots.map((b) => {
      const totalTrades = b.wins + b.losses;
      const winrate = totalTrades > 0 ? (b.wins / totalTrades) * 100 : 0;
      return { ...b, rank: placeMap.get(b.id) || b.id, seedNum: b.seed || 999, winrate };
    });

    if (search) rows = rows.filter((b) => b.name.toLowerCase().includes(search));
    if (statusFilter !== "ALL") rows = rows.filter((b) => b.status === statusFilter);

    rows.sort((a, b) => {
      let va, vb;
      if (sortCol === "rank") { va = a.rank; vb = b.rank; }
      else if (sortCol === "seed") { va = a.seedNum; vb = b.seedNum; }
      else if (sortCol === "name") { va = a.name; vb = b.name; }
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

    const html = [];
    rows.forEach((b, i) => {
      if ((sortCol === "rank" || sortCol === "seed") && sortAsc && i === 64 && rows.length > 64) {
        html.push(`<tr class="cutoff-row"><td colspan="11">${ICONS.scissors} Top 64 Bracket Qualification Cutoff — Seeds #65–#100 Eliminated in Preliminary</td></tr>`);
      }
      const pCls = b.pnl_pct >= 0 ? "pos-text" : "neg-text";
      const cumPct = Number(b.cumulative_pnl_pct ?? b.pnl_pct);
      const cumUsd = Number(b.cumulative_pnl_usd ?? (b.realized_pnl_usd + b.unrealized_pnl_usd));
      const cCls = cumPct >= 0 ? "pos-text" : "neg-text";
      html.push(`
        <tr data-bot-id="${b.id}">
          <td class="mono"><strong>#${b.rank}</strong></td>
          <td class="mono muted">${b.seed ? `#${b.seed}` : "--"}</td>
          <td><strong>${escHtml(b.name)}</strong></td>
          <td class="mono">${b.winrate.toFixed(0)}% (${b.wins}W/${b.losses}L)</td>
          <td class="mono">${b.long_trades}L / ${b.short_trades}S</td>
          <td class="mono">${b.max_leverage_used || "--"}x</td>
          <td class="mono">${fmtDual(b.equity_usd, fx)}</td>
          <td class="mono ${pCls}">${b.pnl_pct >= 0 ? "+" : ""}${b.pnl_pct.toFixed(2)}%</td>
          <td class="mono ${cCls}">${cumPct >= 0 ? "+" : ""}${cumPct.toFixed(2)}% (${cumUsd >= 0 ? "+" : ""}$${cumUsd.toFixed(2)})</td>
          <td>${buildSparkline(b.equity_history)}</td>
          <td>${statusBadgeHtml(b.status)}</td>
        </tr>
      `);
    });
    patchHtmlPreserveScroll($("leaderboard-body"), html.join(""), ".table-wrap");
  }

  function renderRounds(state) {
    const fx = state.tournament ? state.tournament.usd_inr_rate : 93.02;
    const rounds = state.round_history || [];
    const container = $("round-history-grid");
    if (!rounds.length) {
      patchHtmlPreserveScroll(container, `<div class="muted">No round history recorded.</div>`);
      return;
    }

    const html = rounds.map((rh) => {
      const podium = (rh.top3 || []).map((b, idx) => {
        const pCls = b.pnl_pct >= 0 ? "pos-text" : "neg-text";
        return `
          <div class="podium-row" data-bot-id="${b.bot_id}">
            <div>
              <span class="podium-rank r${idx + 1}">#${idx + 1}</span>
              <strong>${escHtml(b.name)}</strong>
              ${b.seed ? `<span class="seed-tag"> (Seed #${b.seed})</span>` : ""}
              <div class="muted" style="font-size:0.71rem;margin-left:28px">${b.wins}W/${b.losses}L</div>
            </div>
            <div style="text-align:right" class="mono">
              <div class="${pCls}">${b.pnl_pct >= 0 ? "+" : ""}${Number(b.pnl_pct).toFixed(2)}%</div>
              <div class="muted" style="font-size:0.69rem">${fmtDual(b.ending_usd, fx)}</div>
            </div>
          </div>
        `;
      }).join("");

      const ended = new Date(rh.ended_at * 1000).toLocaleDateString();
      return `
        <div class="round-card">
          <div class="round-card-head">
            <span class="round-badge">${escHtml(rh.round_code)}</span>
            <span class="muted" style="font-size:0.73rem">${ended}</span>
          </div>
          <div class="muted">
            ${rh.participants_count} competed &rarr; <strong>${rh.survivors_count}</strong> advanced · ${rh.liquidations_count} liquidated · ${rh.upsets_count} upsets
          </div>
          ${rh.biggest_upset ? `<div class="muted" style="color:var(--accent-amber);font-size:0.76rem">Biggest upset: ${escHtml(rh.biggest_upset)}</div>` : ""}
          <div class="podium-list">${podium}</div>
        </div>
      `;
    }).join("");
    patchHtmlPreserveScroll(container, html);
  }

  function renderArchiveTradesAndFeed(state) {
    const tradesHtml = (state.recent_trades || []).slice(0, 60).map((tr) => `
      <tr data-bot-id="${tr.bot_id}">
        <td>${escHtml(tr.bot_name)}</td>
        <td class="mono">${escHtml(tr.action)}</td>
        <td><strong>${escHtml(tr.coin)}</strong></td>
        <td class="${tr.side === "LONG" ? "pos-text" : "neg-text"}">${tr.leverage}x ${escHtml(tr.side)}</td>
        <td class="mono">${formatTradeAmount(tr)}</td>
        <td class="muted">${escHtml(tr.reason)}</td>
      </tr>
    `).join("") || `<tr><td colspan="6" class="muted">No archived trades.</td></tr>`;
    patchHtmlPreserveScroll($("trades-body"), tradesHtml, ".table-wrap");

    const feedHtml = (state.kill_feed || []).map((k) => {
      const ts = new Date(k.timestamp * 1000).toLocaleString();
      return `
        <div class="kill-item ${escHtml(k.event_type)}">
          <div>${escHtml(stripEmojis(k.message))}</div>
          <div class="muted" style="font-size:0.68rem;margin-top:2px">${ts}</div>
        </div>
      `;
    }).join("") || `<div class="muted">No events logged.</div>`;
    patchHtmlPreserveScroll($("kill-feed"), feedHtml);
  }

  function renderAll(state) {
    latestState = state;
    if (isUserScrolling) {
      pendingState = state;
      return;
    }
    renderPaperTrading(state);
    renderArchiveBanner(state);
    renderBracket(state);
    renderLeaderboard(state);
    renderRounds(state);
    renderArchiveTradesAndFeed(state);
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

    $("modal-bot-name").textContent = `${detail.seed ? `#${detail.seed} ` : ""}${detail.name}`;
    const statusEl = $("modal-bot-status");
    statusEl.className = `status-badge status-${detail.status}`;
    statusEl.innerHTML = statusBadgeInner(detail.status);
    $("modal-bot-sub").textContent = "Season 1 Participant · Proprietary strategy parameters sealed";
    $("modal-start-eq").textContent = `$${startUsd.toFixed(2)}`;
    $("modal-equity").textContent = fmtDual(detail.equity_usd, fx);
    $("modal-pnl").textContent = `${detail.pnl_pct >= 0 ? "+" : ""}${detail.pnl_pct.toFixed(2)}%`;
    $("modal-pnl").className = `value mono ${detail.pnl_pct >= 0 ? "pos-text" : "neg-text"}`;
    $("modal-pnl-sub").textContent = `Realized ${realPnl >= 0 ? "+" : ""}$${realPnl.toFixed(2)} | Open ${unrlPnl >= 0 ? "+" : ""}$${unrlPnl.toFixed(2)}`;
    $("modal-cum-pnl").textContent = `${cumPct >= 0 ? "+" : ""}${cumPct.toFixed(2)}%`;
    $("modal-cum-pnl").className = `value mono ${cumPct >= 0 ? "pos-text" : "neg-text"}`;
    $("modal-cum-sub").textContent = `${cumUsd >= 0 ? "+" : ""}${fmtDual(cumUsd, fx)}`;
    $("modal-wl").textContent = `${detail.wins}W / ${detail.losses}L`;
    $("modal-lev").textContent = `${detail.long_trades}L / ${detail.short_trades}S · Peak ${detail.max_leverage_used || "--"}x`;

    const rStats = detail.round_stats || [];
    let chartVals = detail.equity_history || [];
    const chartTitleEl = $("modal-chart-title");
    if (chartVals.length < 2 && rStats.length >= 2) {
      let running = startUsd;
      chartVals = [running];
      for (const r of rStats) {
        running += Number(r.pnl_usd || 0);
        chartVals.push(running);
      }
      if (chartTitleEl) chartTitleEl.textContent = "Cumulative Tournament Progression (USDC)";
    } else if (chartTitleEl) {
      chartTitleEl.textContent = "Final Round Equity Curve (USDC)";
    }
    $("modal-sparkline").innerHTML = buildEquityChart(chartVals, startUsd, 780, 92);
    $("modal-rounds").innerHTML = rStats.length
      ? `<table class="data-table compact"><thead><tr><th>Round</th><th>Start</th><th>End</th><th>Round PnL</th><th>W / L</th><th>Outcome</th></tr></thead><tbody>${rStats.map((r) => {
          const rCls = r.pnl_pct >= 0 ? "pos-text" : "neg-text";
          return `<tr><td class="mono"><strong>${escHtml(r.round_code)}</strong></td><td class="mono">${fmtInr(r.starting_usd, fx)}</td><td class="mono">${fmtDual(r.ending_usd, fx)}</td><td class="mono ${rCls}">${r.pnl_pct >= 0 ? "+" : ""}${Number(r.pnl_pct).toFixed(2)}% (${r.pnl_usd >= 0 ? "+" : ""}$${Number(r.pnl_usd).toFixed(2)})</td><td class="mono">${r.wins}W/${r.losses}L</td><td class="mono">${escHtml(r.outcome)}</td></tr>`;
        }).join("")}</tbody></table>`
      : `<div class="muted">No round history recorded.</div>`;

    const trs = detail.trade_history || [];
    $("modal-trades").innerHTML = trs.length
      ? trs.slice(0, 30).map((t) => `<div><span class="mono">${escHtml(t.action)}</span> <strong>${escHtml(t.coin)}</strong> ${t.leverage}x ${escHtml(t.side)} · <span class="mono">${formatTradeAmount(t)}</span> <span class="muted">(${escHtml(t.reason)})</span></div>`).join("")
      : `<div class="muted">No trades recorded.</div>`;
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

  // Top-level Workspace Switch (Paper Trading vs Tournament Archive)
  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".workspace").forEach((w) => w.classList.remove("active"));
      btn.classList.add("active");
      $(`mode-${btn.dataset.mode}`).classList.add("active");
    });
  });

  // Paper Variant Selector
  document.querySelectorAll(".variant-card").forEach((card) => {
    card.addEventListener("click", () => {
      activeVariant = card.dataset.variant || "primary";
      if (latestState) renderPaperTrading(latestState);
    });
  });

  // Archive Sub-tabs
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
      else { sortCol = col; sortAsc = col === "rank" || col === "seed" || col === "name"; }
      if (latestState) renderLeaderboard(latestState);
    });
  });

  ["search-bot", "filter-status"].forEach((id) => {
    $(id)?.addEventListener("input", () => latestState && renderLeaderboard(latestState));
  });

  $("zoom-fit-btn")?.addEventListener("click", () => {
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

  document.addEventListener("click", (ev) => {
    if (dragMoved) return;
    const target = ev.target.closest("[data-bot-id]");
    if (target) openBotModal(Number(target.dataset.botId));
  });

  document.addEventListener("scroll", markScrolling, { capture: true, passive: true });
  document.addEventListener("touchmove", markScrolling, { capture: true, passive: true });

  connectTransport();
})();
