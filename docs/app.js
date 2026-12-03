/* SC_CCUWatch GitHub Pages Dashboard & Settings Controller */

(() => {
  "use strict";

  const STORAGE_DRAFT_KEY = "sc_ccuwatch_settings_draft_v1";
  const STORAGE_GH_KEY = "sc_ccuwatch_gh_sync_v1";
  const DATA_URL = "data/latest.json";

  const state = {
    payload: null,
    serverSettings: null,
    settings: null,
    isDirty: false,
    computed: null,
  };

  // ---------- Helpers ----------
  const $ = (id) => document.getElementById(id);

  function norm(name) {
    return String(name || "").trim().toLowerCase().replace(/\s+/g, " ");
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtUsd(val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
    const n = Number(val);
    return Number.isInteger(n) ? `$${n}` : `$${n.toFixed(2)}`;
  }

  function fmtKst(iso) {
    if (!iso) return "-";
    try {
      const d = new Date(iso);
      return new Intl.DateTimeFormat("ko-KR", {
        timeZone: "Asia/Seoul",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false,
      }).format(d) + " KST";
    } catch {
      return iso;
    }
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj));
  }

  function showToast(msg, type = "info") {
    const area = $("toastArea");
    const el = document.createElement("div");
    el.className = `toast ${type === "error" ? "toast-error" : type === "ok" ? "toast-ok" : ""}`;
    el.textContent = msg;
    area.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  function base64EncodeUtf8(str) {
    const bytes = new TextEncoder().encode(str);
    let binary = "";
    for (const b of bytes) binary += String.fromCharCode(b);
    return btoa(binary);
  }

  // ---------- Client-side Analyzer (mirrors src/analyzer.py) ----------
  function findBestSources(fromShips, wbPriceCents, minFromCents, alwaysSet, availToSet, onlyAlways) {
    const candidates = [];
    for (const ship of fromShips) {
      if (ship.msrp_cents >= wbPriceCents) continue;
      if (ship.msrp_cents < minFromCents) continue;
      const isAlways = alwaysSet.has(norm(ship.name));
      if (onlyAlways && !isAlways) continue;
      candidates.push({
        ship_id: ship.id,
        name: ship.name,
        msrp_cents: ship.msrp_cents,
        msrp_usd: ship.msrp_cents / 100,
        cash_cost_cents: wbPriceCents - ship.msrp_cents,
        cash_cost_usd: (wbPriceCents - ship.msrp_cents) / 100,
        is_always_available: isAlways,
        is_currently_in_store: availToSet.has(ship.id),
      });
    }
    if (!candidates.length) return [];
    const maxMsrp = Math.max(...candidates.map((c) => c.msrp_cents));
    return candidates
      .filter((c) => c.msrp_cents === maxMsrp)
      .sort((a, b) => {
        if (a.is_currently_in_store !== b.is_currently_in_store) {
          return a.is_currently_in_store ? -1 : 1;
        }
        return a.name.toLowerCase().localeCompare(b.name.toLowerCase());
      });
  }

  function recomputeWithSettings(payload, settings) {
    const catalog = payload.catalog || {};
    const fromShips = catalog.from_ships || [];
    const availToSet = new Set(catalog.available_to_ship_ids || []);
    const alwaysSet = new Set((settings.always_available_ships || []).map(norm));

    const filters = settings.filters || {};
    const minTargetCents = Math.round(Number(filters.min_target_msrp_usd ?? 45) * 100);
    const minExclusive = Boolean(filters.min_target_exclusive ?? true);
    const maxTargetCents = Math.round(Number(filters.max_target_msrp_usd ?? 200) * 100);
    const maxInclusive = Boolean(filters.max_target_inclusive ?? true);
    const minDiscountCents = Math.round(Number(filters.min_discount_usd ?? 5) * 100);
    const requireAlways = Boolean(filters.require_always_available_from ?? true);
    const maxCashCents =
      filters.max_cash_outlay_usd !== null &&
      filters.max_cash_outlay_usd !== undefined &&
      filters.max_cash_outlay_usd !== ""
        ? Math.round(Number(filters.max_cash_outlay_usd) * 100)
        : null;
    const skipOwned = Boolean(filters.skip_owned_targets ?? true);

    const account = settings.account || {};
    const baseMsrpCents = Math.round(Number(account.base_ship_msrp_usd ?? 45) * 100);
    const ownedTargets = new Set(
      (account.owned_ccus || []).map((c) => norm(c.to)).filter(Boolean)
    );

    const allWarbonds = (payload.all_warbonds || []).map((raw) => {
      const bestAlways = findBestSources(
        fromShips,
        raw.warbond_price_cents,
        baseMsrpCents,
        alwaysSet,
        availToSet,
        true
      );
      const bestAny = findBestSources(
        fromShips,
        raw.warbond_price_cents,
        baseMsrpCents,
        alwaysSet,
        availToSet,
        false
      );

      const reasons = [];
      if (minExclusive) {
        if (!(raw.target_msrp_cents > minTargetCents)) {
          reasons.push(`정가 ${fmtUsd(raw.target_msrp_usd)} <= 최소 ${fmtUsd(minTargetCents / 100)}`);
        }
      } else if (!(raw.target_msrp_cents >= minTargetCents)) {
        reasons.push(`정가 ${fmtUsd(raw.target_msrp_usd)} < 최소 ${fmtUsd(minTargetCents / 100)}`);
      }

      if (maxInclusive) {
        if (!(raw.target_msrp_cents <= maxTargetCents)) {
          reasons.push(`정가 ${fmtUsd(raw.target_msrp_usd)} > 최대 ${fmtUsd(maxTargetCents / 100)}`);
        }
      } else if (!(raw.target_msrp_cents < maxTargetCents)) {
        reasons.push(`정가 ${fmtUsd(raw.target_msrp_usd)} >= 최대 ${fmtUsd(maxTargetCents / 100)}`);
      }

      if (raw.discount_cents < minDiscountCents) {
        reasons.push(`할인 ${fmtUsd(raw.discount_usd)} < 최소 ${fmtUsd(minDiscountCents / 100)}`);
      }

      if (skipOwned && ownedTargets.has(norm(raw.target_name))) {
        reasons.push("이미 보유 중인 목표 CCU");
      }

      if (requireAlways) {
        if (!bestAlways.length) {
          reasons.push("상시 판매 출발 함선 없음");
        } else if (maxCashCents !== null && bestAlways[0].cash_cost_cents > maxCashCents) {
          reasons.push(`최소 실결제 ${fmtUsd(bestAlways[0].cash_cost_usd)} > 상한 ${fmtUsd(maxCashCents / 100)}`);
        }
      } else if (maxCashCents !== null && bestAny.length && bestAny[0].cash_cost_cents > maxCashCents) {
        reasons.push(`최소 실결제 ${fmtUsd(bestAny[0].cash_cost_usd)} > 상한 ${fmtUsd(maxCashCents / 100)}`);
      }

      const primary = bestAlways[0] || bestAny[0] || null;
      const roiPct =
        primary && primary.cash_cost_cents > 0
          ? Math.round((raw.discount_cents / primary.cash_cost_cents) * 1000) / 10
          : null;

      return {
        ...raw,
        best_always_available_sources: bestAlways,
        best_any_sources: bestAny,
        primary_source: primary,
        roi_pct: roiPct,
        matches_filter: reasons.length === 0,
        filter_reasons: reasons,
      };
    });

    allWarbonds.sort(
      (a, b) =>
        a.target_msrp_cents - b.target_msrp_cents ||
        b.discount_cents - a.discount_cents ||
        a.target_name.localeCompare(b.target_name)
    );

    // Recompute target ship summary
    const tCfg = settings.target_ship || {};
    const serverTs = payload.target_status;
    let targetStatus = serverTs ? deepClone(serverTs) : null;
    const tName = (tCfg.name || "").trim();
    if (tName) {
      const sameTarget = serverTs && norm(serverTs.name) === norm(tName);
      const fromShipMatch = fromShips.find((s) => norm(s.name) === norm(tName));
      const shipId = sameTarget ? serverTs.ship_id : fromShipMatch ? fromShipMatch.id : null;
      const currentMsrpCents = sameTarget
        ? serverTs.current_msrp_cents
        : fromShipMatch
        ? fromShipMatch.msrp_cents
        : Math.round(Number(tCfg.expected_msrp_usd ?? 200) * 100);
      const available = sameTarget
        ? serverTs.available
        : shipId !== null && availToSet.has(shipId);

      let daysLeft = null;
      if (tCfg.deadline_date) {
        const today = new Date();
        const todayUtc = Date.UTC(today.getFullYear(), today.getMonth(), today.getDate());
        const [y, m, d] = tCfg.deadline_date.split("-").map(Number);
        if (y && m && d) {
          daysLeft = Math.round((Date.UTC(y, m - 1, d) - todayUtc) / 86400000);
        }
      }

      const finalSources =
        currentMsrpCents != null
          ? findBestSources(fromShips, currentMsrpCents, 0, alwaysSet, availToSet, true)
          : [];

      targetStatus = {
        name: tName,
        expected_msrp_usd: Number(tCfg.expected_msrp_usd ?? 200),
        found_in_store: available,
        ship_id: shipId,
        current_msrp_cents: currentMsrpCents,
        current_msrp_usd: currentMsrpCents != null ? currentMsrpCents / 100 : null,
        available,
        has_warbond: sameTarget ? serverTs.has_warbond : false,
        warbond_price_usd: sameTarget ? serverTs.warbond_price_usd : null,
        deadline_date: tCfg.deadline_date || null,
        days_until_deadline: daysLeft,
        target_kit_secured: Boolean(tCfg.final_kit_secured),
        recommended_final_from_ships: finalSources,
      };
    }

    return {
      all_warbonds: allWarbonds,
      matching_warbonds: allWarbonds.filter((d) => d.matches_filter),
      target_status: targetStatus,
    };
  }

  // ---------- Owned CCU Chain Math ----------
  function computeChainMetrics(settings, fromShips) {
    const shipMap = new Map(fromShips.map((s) => [norm(s.name), s.msrp_cents / 100]));
    const account = settings.account || {};
    const baseMsrp = Number(account.base_ship_msrp_usd ?? 45);
    const targetMsrp = Number((settings.target_ship || {}).expected_msrp_usd ?? 200);
    const ccus = account.owned_ccus || [];

    let totalPaid = 0;
    let totalSaved = 0;
    const rows = ccus.map((ccu, idx) => {
      const fromMsrp = shipMap.get(norm(ccu.from)) ?? null;
      const toMsrp = shipMap.get(norm(ccu.to)) ?? null;
      const paid = Number(ccu.paid_usd ?? 0);
      const msrpDiff = fromMsrp !== null && toMsrp !== null ? toMsrp - fromMsrp : null;
      const saved = msrpDiff !== null ? msrpDiff - paid : null;
      totalPaid += paid;
      if (saved !== null) totalSaved += saved;
      return { idx, ...ccu, fromMsrp, toMsrp, paid, msrpDiff, saved };
    });

    const projectedFinalCost = Math.max(0, targetMsrp - totalSaved);
    return {
      baseName: account.base_ship_name || "Skylark",
      baseMsrp,
      targetMsrp,
      count: ccus.length,
      totalPaid,
      totalSaved,
      projectedFinalCost,
      rows,
    };
  }

  // ---------- Rendering ----------
  function updateDirtyState() {
    state.isDirty =
      JSON.stringify(state.settings) !== JSON.stringify(state.serverSettings);
    $("dirtyBadge").classList.toggle("hidden", !state.isDirty);
    if (state.isDirty) {
      localStorage.setItem(STORAGE_DRAFT_KEY, JSON.stringify(state.settings));
    } else {
      localStorage.removeItem(STORAGE_DRAFT_KEY);
    }
  }

  function renderAll() {
    if (!state.payload || !state.settings) return;
    state.computed = recomputeWithSettings(state.payload, state.settings);
    updateDirtyState();
    renderHeader();
    renderDashboard();
    renderChainTab();
    renderSettingsPreview();
  }

  function renderHeader() {
    const syncBadge = $("syncBadge");
    syncBadge.textContent = `동기화: ${fmtKst(state.payload.generated_at_utc)}`;
    syncBadge.className = "badge badge-info";
  }

  function renderDashboard() {
    const { all_warbonds, matching_warbonds, target_status } = state.computed;
    const fromShips = (state.payload.catalog || {}).from_ships || [];
    const chain = computeChainMetrics(state.settings, fromShips);
    const f = state.settings.filters || {};

    // KPIs
    $("kpiMatching").textContent = `${matching_warbonds.length}건`;
    $("kpiAllWarbonds").textContent = `스토어 전체 워본드 ${all_warbonds.length}건`;

    if (target_status) {
      $("kpiTargetName").textContent = target_status.name;
      $("kpiTargetStatus").textContent = `${target_status.available ? "판매 중" : "판매 중단/품절"} • 정가 ${fmtUsd(target_status.current_msrp_usd)}`;
      $("kpiTargetName").className = `kpi-value ${target_status.available ? "" : "accent-red"}`;

      if (target_status.deadline_date && target_status.days_until_deadline !== null) {
        const d = target_status.days_until_deadline;
        $("kpiDeadline").textContent = d >= 0 ? `D-${d}` : `D+${Math.abs(d)}`;
        $("kpiDeadline").className = `kpi-value ${
          target_status.target_kit_secured ? "accent-green" : d <= 14 ? "accent-red" : "accent-amber"
        }`;
        $("kpiDeadlineSub").textContent = `단종 예정 ${target_status.deadline_date}`;
      } else {
        $("kpiDeadline").textContent = "미설정";
        $("kpiDeadlineSub").textContent = "마감일 없음";
      }

      // Target Banner
      const kitBadge = $("targetKitBadge");
      if (target_status.target_kit_secured) {
        kitBadge.textContent = "최종 킷 확보 완료";
        kitBadge.className = "badge badge-ok";
      } else if (!target_status.available) {
        kitBadge.textContent = "긴급: 스토어 판매 중단";
        kitBadge.className = "badge badge-danger";
      } else {
        kitBadge.textContent = "최종 킷 미확보";
        kitBadge.className = "badge badge-warn";
      }

      $("targetBannerDesc").textContent =
        `${target_status.name} (${fmtUsd(target_status.current_msrp_usd)})` +
        (target_status.deadline_date
          ? ` — ${target_status.deadline_date} 단종 예정 전까지 최종 업그레이드 킷 확보 권장`
          : "");

      const finalBox = $("finalKitOptions");
      if (target_status.recommended_final_from_ships.length) {
        finalBox.innerHTML = target_status.recommended_final_from_ships
          .map(
            (s) =>
              `<div class="chip"><strong>${escapeHtml(s.name)}</strong> (${fmtUsd(s.msrp_usd)}) → ${escapeHtml(target_status.name)} <span class="accent-cyan">차액 ${fmtUsd(s.cash_cost_usd)}</span></div>`
          )
          .join("");
      } else {
        finalBox.innerHTML = `<span class="muted small">추천 상시 출발 함선이 없습니다.</span>`;
      }
    }

    $("kpiSavings").textContent = fmtUsd(chain.totalSaved);
    $("kpiChainSummary").textContent = `${chain.baseName} (${fmtUsd(chain.baseMsrp)}) • 보유 CCU ${chain.count}개 (예상 최종가 ${fmtUsd(chain.projectedFinalCost)})`;

    // Filter Summary
    $("activeFilterSummary").textContent =
      `정가 ${fmtUsd(f.min_target_msrp_usd)} ${f.min_target_exclusive ? "초과" : "이상"} ~ ` +
      `${fmtUsd(f.max_target_msrp_usd)} ${f.max_target_inclusive ? "이하" : "미만"} • ` +
      `할인 >= ${fmtUsd(f.min_discount_usd)} • ` +
      `${f.require_always_available_from ? "상시 출발 필수" : "모든 출발 허용"}` +
      (f.max_cash_outlay_usd ? ` • 실결제 <= ${fmtUsd(f.max_cash_outlay_usd)}` : "");

    // Matching Deals Cards
    const matchBox = $("matchingDealsContainer");
    if (!matching_warbonds.length) {
      matchBox.innerHTML = `<div class="empty-state">현재 필터 조건에 맞는 워본드 CCU가 없습니다.</div>`;
    } else {
      matchBox.innerHTML = matching_warbonds
        .map((deal) => {
          const src = deal.primary_source;
          const alts =
            deal.best_always_available_sources.length > 1
              ? `<div class="muted small">동일 가격 상시 후보: ${deal.best_always_available_sources.map((s) => escapeHtml(s.name)).join(", ")}</div>`
              : "";
          const routeHtml = src
            ? `<div class="deal-route">
                 <div class="deal-route-main">${escapeHtml(src.name)} (${fmtUsd(src.msrp_usd)}, ${src.is_always_available ? "상시" : "한정"}) → ${escapeHtml(deal.target_name)}</div>
                 <div>실결제 <strong>${fmtUsd(src.cash_cost_usd)}</strong> • 할인 <strong class="accent-green">${fmtUsd(deal.discount_usd)}</strong>${deal.roi_pct !== null ? ` • 효율 <strong class="accent-cyan">${deal.roi_pct}%</strong>` : ""}</div>
                 ${alts}
               </div>`
            : `<div class="deal-route muted">추천 출발 함선 없음</div>`;

          return `
            <article class="deal-card">
              <div class="deal-head">
                <h3 class="deal-title">${escapeHtml(deal.target_name)}</h3>
                <span class="badge badge-ok">-${fmtUsd(deal.discount_usd)}</span>
              </div>
              <div class="deal-prices">
                <span class="price-wb">${fmtUsd(deal.warbond_price_usd)}</span>
                <span class="price-msrp">${fmtUsd(deal.target_msrp_usd)}</span>
                <span class="muted small">${escapeHtml(deal.sku_title)}</span>
              </div>
              ${routeHtml}
              <div class="deal-actions">
                <a class="btn btn-primary btn-sm" href="https://robertsspaceindustries.com/pledge" target="_blank" rel="noopener noreferrer">업그레이드 열기 ↗</a>
                ${
                  src
                    ? `<button class="btn btn-ghost btn-sm" type="button" data-quick-add-from="${escapeHtml(src.name)}" data-quick-add-to="${escapeHtml(deal.target_name)}" data-quick-add-paid="${src.cash_cost_usd}">+ 보유 CCU에 기록</button>`
                    : ""
                }
              </div>
            </article>
          `;
        })
        .join("");
    }

    renderAllWarbondsTable();
    renderRecentEvents();
  }

  function renderAllWarbondsTable() {
    const query = norm($("warbondSearch").value);
    const onlyMatch = $("onlyMatchingToggle").checked;
    const rows = state.computed.all_warbonds.filter((d) => {
      if (onlyMatch && !d.matches_filter) return false;
      if (query && !norm(d.target_name).includes(query)) return false;
      return true;
    });

    const tbody = $("allWarbondsBody");
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="9" class="muted" style="text-align:center;padding:1.4rem;">표시할 워본드 CCU가 없습니다.</td></tr>`;
      return;
    }

    tbody.innerHTML = rows
      .map((d) => {
        const src = d.primary_source;
        const badge = d.matches_filter
          ? `<span class="badge badge-ok">일치</span>`
          : `<span class="badge badge-muted">제외</span>`;
        const srcText = src
          ? `${escapeHtml(src.name)} (${fmtUsd(src.msrp_usd)}, ${src.is_always_available ? "상시" : "한정"})`
          : "-";
        const note = d.matches_filter
          ? `<a class="btn btn-ghost btn-sm" href="https://robertsspaceindustries.com/pledge" target="_blank" rel="noopener noreferrer">스토어 ↗</a>`
          : `<span class="muted small">${escapeHtml(d.filter_reasons.join(" · "))}</span>`;

        return `
          <tr>
            <td>${badge}</td>
            <td><strong>${escapeHtml(d.target_name)}</strong></td>
            <td class="num">${fmtUsd(d.target_msrp_usd)}</td>
            <td class="num accent-green"><strong>${fmtUsd(d.warbond_price_usd)}</strong></td>
            <td class="num">-${fmtUsd(d.discount_usd)}</td>
            <td>${srcText}</td>
            <td class="num">${src ? fmtUsd(src.cash_cost_usd) : "-"}</td>
            <td class="num">${d.roi_pct !== null ? `${d.roi_pct}%` : "-"}</td>
            <td>${note}</td>
          </tr>
        `;
      })
      .join("");
  }

  function renderRecentEvents() {
    const list = $("recentEventsList");
    const events = state.payload.recent_events || [];
    if (!events.length) {
      list.innerHTML = `<div class="empty-state">아직 기록된 알림 이벤트가 없습니다. GitHub Actions 또는 크론잡이 실행되면 여기에 표시됩니다.</div>`;
      return;
    }
    list.innerHTML = events
      .map((ev) => {
        const cls =
          ev.severity === "deal"
            ? "badge-ok"
            : ev.severity === "critical"
            ? "badge-danger"
            : ev.severity === "warning"
            ? "badge-warn"
            : "badge-info";
        return `
          <div class="timeline-item">
            <div>
              <div class="timeline-title">
                <span class="badge ${cls}" style="margin-right:0.4rem;">${escapeHtml(ev.kind)}</span>
                ${escapeHtml(ev.title)}
              </div>
              <div class="muted small">${escapeHtml(ev.summary)}</div>
            </div>
            <div class="timeline-time">${escapeHtml(fmtKst(ev.timestamp_utc))}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderChainTab() {
    const fromShips = (state.payload.catalog || {}).from_ships || [];
    const chain = computeChainMetrics(state.settings, fromShips);
    const targetName = (state.settings.target_ship || {}).name || "목표 함선";

    $("chainSummaryBox").innerHTML = `
      <div class="summary-row"><span>출발 베이스 함선</span><strong>${escapeHtml(chain.baseName)} (${fmtUsd(chain.baseMsrp)})</strong></div>
      <div class="summary-row"><span>목표 함선 정가</span><strong>${escapeHtml(targetName)} (${fmtUsd(chain.targetMsrp)})</strong></div>
      <div class="summary-row"><span>보유 CCU 개수</span><strong>${chain.count}개</strong></div>
      <div class="summary-row"><span>보유 CCU 누적 실결제액</span><strong>${fmtUsd(chain.totalPaid)}</strong></div>
      <div class="summary-row"><span>누적 절감액 (워본드 할인 합계)</span><strong class="accent-green">-${fmtUsd(chain.totalSaved)}</strong></div>
      <div class="summary-row"><span>예상 최종 함선 취득가 (베이스 포함)</span><strong class="accent-cyan">${fmtUsd(chain.projectedFinalCost)}</strong></div>
    `;

    const tbody = $("ownedCcusBody");
    if (!chain.rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center;padding:1.4rem;">등록된 보유 CCU가 없습니다. 대시보드나 왼쪽 폼에서 추가해 보세요.</td></tr>`;
      return;
    }

    tbody.innerHTML = chain.rows
      .map(
        (r) => `
        <tr>
          <td><strong>${escapeHtml(r.from)}</strong> <span class="muted small">(${fmtUsd(r.fromMsrp)})</span></td>
          <td><strong>${escapeHtml(r.to)}</strong> <span class="muted small">(${fmtUsd(r.toMsrp)})</span></td>
          <td class="num">${fmtUsd(r.msrpDiff)}</td>
          <td class="num">${fmtUsd(r.paid)}</td>
          <td class="num accent-green"><strong>${r.saved !== null ? `-${fmtUsd(r.saved)}` : "-"}</strong></td>
          <td class="muted small">${escapeHtml(r.note || "")}</td>
          <td><button class="btn btn-danger-ghost btn-sm" type="button" data-remove-ccu="${r.idx}">삭제</button></td>
        </tr>
      `
      )
      .join("");
  }

  function populateSettingsForm() {
    const s = state.settings;
    const f = s.filters || {};
    const a = s.account || {};
    const t = s.target_ship || {};
    const n = s.notifications || {};

    $("setMinMsrp").value = f.min_target_msrp_usd ?? 45;
    $("setMinExclusive").value = String(Boolean(f.min_target_exclusive ?? true));
    $("setMaxMsrp").value = f.max_target_msrp_usd ?? 200;
    $("setMaxInclusive").value = String(Boolean(f.max_target_inclusive ?? true));
    $("setMinDiscount").value = f.min_discount_usd ?? 5;
    $("setMaxCash").value = f.max_cash_outlay_usd ?? "";
    $("setRequireAlways").checked = Boolean(f.require_always_available_from ?? true);
    $("setSkipOwned").checked = Boolean(f.skip_owned_targets ?? true);

    $("setBaseName").value = a.base_ship_name ?? "Skylark";
    $("setBaseMsrp").value = a.base_ship_msrp_usd ?? 45;
    $("setTargetName").value = t.name ?? "Constellation Mk IV Taurus";
    $("setTargetMsrp").value = t.expected_msrp_usd ?? 200;
    $("setDeadlineDate").value = t.deadline_date ?? "";
    $("setDeadlineDays").value = (t.deadline_alert_days || [45, 30, 14, 7, 3, 1, 0]).join(", ");
    $("setFinalKitSecured").checked = Boolean(t.final_kit_secured ?? false);

    $("setDiscordEnabled").checked = Boolean((n.discord || {}).enabled);
    $("setTelegramEnabled").checked = Boolean((n.telegram || {}).enabled);
    $("setNotifyEnded").checked = Boolean(n.notify_on_ended);

    renderAlwaysShipTags();
    renderSettingsPreview();
  }

  function renderAlwaysShipTags() {
    const ships = state.settings.always_available_ships || [];
    $("alwaysCount").textContent = String(ships.length);
    $("alwaysShipsTags").innerHTML = ships
      .map(
        (name, idx) =>
          `<span class="ship-tag">${escapeHtml(name)}<button type="button" data-remove-always="${idx}" title="제거">×</button></span>`
      )
      .join("");
  }

  function renderSettingsPreview() {
    $("settingsJsonPreview").textContent = JSON.stringify(state.settings, null, 2);
  }

  function readSettingsFormIntoState() {
    const s = state.settings;
    s.filters = s.filters || {};
    s.account = s.account || {};
    s.target_ship = s.target_ship || {};
    s.notifications = s.notifications || { discord: {}, telegram: {} };

    s.filters.min_target_msrp_usd = Number($("setMinMsrp").value || 0);
    s.filters.min_target_exclusive = $("setMinExclusive").value === "true";
    s.filters.max_target_msrp_usd = Number($("setMaxMsrp").value || 0);
    s.filters.max_target_inclusive = $("setMaxInclusive").value === "true";
    s.filters.min_discount_usd = Number($("setMinDiscount").value || 0);
    const maxCashRaw = $("setMaxCash").value.trim();
    s.filters.max_cash_outlay_usd = maxCashRaw === "" ? null : Number(maxCashRaw);
    s.filters.require_always_available_from = $("setRequireAlways").checked;
    s.filters.skip_owned_targets = $("setSkipOwned").checked;

    s.account.base_ship_name = $("setBaseName").value.trim();
    s.account.base_ship_msrp_usd = Number($("setBaseMsrp").value || 0);

    s.target_ship.name = $("setTargetName").value.trim();
    s.target_ship.expected_msrp_usd = Number($("setTargetMsrp").value || 0);
    s.target_ship.deadline_date = $("setDeadlineDate").value.trim() || null;
    s.target_ship.deadline_alert_days = $("setDeadlineDays")
      .value.split(",")
      .map((x) => Number(x.trim()))
      .filter((n) => !Number.isNaN(n) && n >= 0);
    s.target_ship.final_kit_secured = $("setFinalKitSecured").checked;

    s.notifications.notify_on_ended = $("setNotifyEnded").checked;
    s.notifications.discord = { enabled: $("setDiscordEnabled").checked };
    s.notifications.telegram = { enabled: $("setTelegramEnabled").checked };

    renderAll();
  }

  function populateShipDatalist() {
    const ships = ((state.payload || {}).catalog || {}).from_ships || [];
    $("shipCatalogList").innerHTML = ships
      .map((s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)} (${fmtUsd(s.msrp_cents / 100)})</option>`)
      .join("");
  }

  // ---------- GitHub Sync (Contents API + Workflow Dispatch) ----------
  function detectGithubRepoFromUrl() {
    const host = window.location.hostname;
    const pathParts = window.location.pathname.split("/").filter(Boolean);
    if (host.endsWith(".github.io") && pathParts.length >= 1) {
      const owner = host.replace(/\.github\.io$/, "");
      return `${owner}/${pathParts[0]}`;
    }
    return "";
  }

  function loadGhConfig() {
    let saved = {};
    try {
      saved = JSON.parse(localStorage.getItem(STORAGE_GH_KEY) || "{}");
    } catch {
      saved = {};
    }
    const repo = saved.repo || detectGithubRepoFromUrl();
    const branch = saved.branch || "main";
    const token = saved.token || "";

    $("ghRepoInput").value = repo;
    $("ghBranchInput").value = branch;
    $("ghTokenInput").value = token;
    updateGhUiBadges();
  }

  function saveGhConfig() {
    const cfg = {
      repo: $("ghRepoInput").value.trim(),
      branch: $("ghBranchInput").value.trim() || "main",
      token: $("ghTokenInput").value.trim(),
    };
    localStorage.setItem(STORAGE_GH_KEY, JSON.stringify(cfg));
    updateGhUiBadges();
    return cfg;
  }

  function updateGhUiBadges() {
    const repo = $("ghRepoInput").value.trim();
    const branch = $("ghBranchInput").value.trim() || "main";
    const token = $("ghTokenInput").value.trim();

    const badge = $("ghConnectionBadge");
    if (repo && token) {
      badge.textContent = `연동 준비됨 (${repo})`;
      badge.className = "badge badge-ok";
    } else if (repo) {
      badge.textContent = `저장소 감지됨 (${repo})`;
      badge.className = "badge badge-info";
    } else {
      badge.textContent = "토큰 미입력";
      badge.className = "badge badge-muted";
    }

    const editLink = $("btnOpenGithubEditor");
    if (repo && repo.includes("/")) {
      editLink.href = `https://github.com/${repo}/edit/${encodeURIComponent(branch)}/settings.json`;
      editLink.classList.remove("hidden");
    } else {
      editLink.classList.add("hidden");
    }
  }

  async function saveSettingsToGithub() {
    const { repo, branch, token } = saveGhConfig();
    if (!repo || !repo.includes("/")) {
      showToast("GitHub 저장소를 'owner/repo' 형식으로 입력해 주세요.", "error");
      return;
    }
    if (!token) {
      showToast("직접 저장하려면 GitHub Personal Access Token이 필요합니다. (토큰 없이 쓰려면 JSON 복사/다운로드를 이용하세요)", "error");
      return;
    }

    const btn = $("btnSaveToGithub");
    const statusEl = $("ghStatusMsg");
    btn.disabled = true;
    statusEl.textContent = "GitHub에 settings.json 저장 중...";

    try {
      const apiBase = `https://api.github.com/repos/${repo}/contents/settings.json`;
      const headers = {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
      };

      // Fetch current SHA if file exists
      let sha = null;
      const getResp = await fetch(`${apiBase}?ref=${encodeURIComponent(branch)}`, { headers });
      if (getResp.ok) {
        const meta = await getResp.json();
        sha = meta.sha;
      } else if (getResp.status !== 404) {
        const err = await getResp.json().catch(() => ({}));
        throw new Error(err.message || `조회 실패 (HTTP ${getResp.status})`);
      }

      const contentText = JSON.stringify(state.settings, null, 2) + "\n";
      const body = {
        message: "chore: update settings.json via SC_CCUWatch dashboard",
        content: base64EncodeUtf8(contentText),
        branch,
      };
      if (sha) body.sha = sha;

      const putResp = await fetch(apiBase, {
        method: "PUT",
        headers: { ...headers, "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

      if (!putResp.ok) {
        const err = await putResp.json().catch(() => ({}));
        throw new Error(err.message || `커밋 실패 (HTTP ${putResp.status})`);
      }

      state.serverSettings = deepClone(state.settings);
      updateDirtyState();
      statusEl.textContent = "저장 완료! GitHub Actions가 자동으로 새 설정을 반영해 데이터를 갱신합니다 (약 30~60초 소요).";
      showToast("settings.json이 GitHub에 커밋되었습니다!", "ok");
    } catch (err) {
      statusEl.textContent = `오류: ${err.message}`;
      showToast(`GitHub 저장 실패: ${err.message}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function triggerGithubWorkflow() {
    const { repo, branch, token } = saveGhConfig();
    if (!repo || !repo.includes("/") || !token) {
      showToast("Actions를 실행하려면 저장소(owner/repo)와 PAT(Actions: Read & write)가 필요합니다.", "error");
      return;
    }

    const btn = $("btnTriggerWorkflow");
    const statusEl = $("ghStatusMsg");
    btn.disabled = true;
    statusEl.textContent = "GitHub Actions 워크플로우 실행 요청 중...";

    try {
      const url = `https://api.github.com/repos/${repo}/actions/workflows/ccu-watch.yml/dispatches`;
      const resp = await fetch(url, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${token}`,
          Accept: "application/vnd.github+json",
          "Content-Type": "application/json",
          "X-GitHub-Api-Version": "2022-11-28",
        },
        body: JSON.stringify({ ref: branch }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.message || `실행 요청 실패 (HTTP ${resp.status})`);
      }
      statusEl.textContent = "실행 요청 완료! 약 30~60초 후 상단 '새로고침' 버튼을 눌러 최신 결과를 확인하세요.";
      showToast("GitHub Actions 즉시 실행을 트리거했습니다!", "ok");
    } catch (err) {
      statusEl.textContent = `오류: ${err.message}`;
      showToast(`Actions 실행 실패: ${err.message}`, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // ---------- Data Loading ----------
  async function loadDashboardData(showFeedback = false) {
    try {
      const resp = await fetch(`${DATA_URL}?t=${Date.now()}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const payload = await resp.json();
      state.payload = payload;
      state.serverSettings = deepClone(payload.settings);

      const savedDraft = localStorage.getItem(STORAGE_DRAFT_KEY);
      if (savedDraft) {
        try {
          state.settings = JSON.parse(savedDraft);
        } catch {
          state.settings = deepClone(payload.settings);
        }
      } else {
        state.settings = deepClone(payload.settings);
      }

      populateShipDatalist();
      populateSettingsForm();
      renderAll();
      if (showFeedback) showToast("최신 CCU 데이터를 불러왔습니다.", "ok");
    } catch (err) {
      $("syncBadge").textContent = "데이터 로드 실패";
      $("syncBadge").className = "badge badge-danger";
      showToast(`data/latest.json 로드 실패: ${err.message}`, "error");
    }
  }

  // ---------- Event Wiring ----------
  function switchTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tabName}`);
    });
  }

  function wireEvents() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    document.querySelectorAll("[data-jump-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.jumpTab));
    });

    $("btnReloadData").addEventListener("click", () => loadDashboardData(true));
    $("warbondSearch").addEventListener("input", renderAllWarbondsTable);
    $("onlyMatchingToggle").addEventListener("change", renderAllWarbondsTable);

    // Quick add owned CCU from deal cards
    $("matchingDealsContainer").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-quick-add-to]");
      if (!btn) return;
      const from = btn.dataset.quickAddFrom;
      const to = btn.dataset.quickAddTo;
      const paid = Number(btn.dataset.quickAddPaid || 0);
      state.settings.account = state.settings.account || {};
      state.settings.account.owned_ccus = state.settings.account.owned_ccus || [];
      state.settings.account.owned_ccus.push({
        from,
        to,
        paid_usd: paid,
        note: "대시보드에서 추가",
      });
      renderAll();
      showToast(`${from} → ${to} ($${paid})를 보유 CCU에 추가했습니다. 설정 탭에서 GitHub에 저장할 수 있습니다.`, "ok");
    });

    // Owned CCU form
    $("addCcuForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const from = $("ccuFromInput").value.trim();
      const to = $("ccuToInput").value.trim();
      const paid = Number($("ccuPaidInput").value);
      const note = $("ccuNoteInput").value.trim();
      if (!from || !to || Number.isNaN(paid)) return;

      state.settings.account = state.settings.account || {};
      state.settings.account.owned_ccus = state.settings.account.owned_ccus || [];
      state.settings.account.owned_ccus.push({ from, to, paid_usd: paid, ...(note ? { note } : {}) });
      e.target.reset();
      renderAll();
      showToast("보유 CCU가 추가되었습니다.", "ok");
    });

    $("ownedCcusBody").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-remove-ccu]");
      if (!btn) return;
      const idx = Number(btn.dataset.removeCcu);
      state.settings.account.owned_ccus.splice(idx, 1);
      renderAll();
      showToast("보유 CCU 항목을 삭제했습니다.");
    });

    // Settings live bindings
    [
      "setMinMsrp",
      "setMinExclusive",
      "setMaxMsrp",
      "setMaxInclusive",
      "setMinDiscount",
      "setMaxCash",
      "setRequireAlways",
      "setSkipOwned",
      "setBaseName",
      "setBaseMsrp",
      "setTargetName",
      "setTargetMsrp",
      "setDeadlineDate",
      "setDeadlineDays",
      "setFinalKitSecured",
      "setDiscordEnabled",
      "setTelegramEnabled",
      "setNotifyEnded",
    ].forEach((id) => {
      const el = $(id);
      el.addEventListener("input", readSettingsFormIntoState);
      el.addEventListener("change", readSettingsFormIntoState);
    });

    // Always-available ships editor
    $("btnAddAlwaysShip").addEventListener("click", () => {
      const name = $("addAlwaysShipInput").value.trim();
      if (!name) return;
      const list = state.settings.always_available_ships || [];
      if (list.some((x) => norm(x) === norm(name))) {
        showToast("이미 목록에 있는 함선입니다.", "error");
        return;
      }
      list.push(name);
      state.settings.always_available_ships = list;
      $("addAlwaysShipInput").value = "";
      renderAlwaysShipTags();
      renderAll();
    });

    $("alwaysShipsTags").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-remove-always]");
      if (!btn) return;
      const idx = Number(btn.dataset.removeAlways);
      state.settings.always_available_ships.splice(idx, 1);
      renderAlwaysShipTags();
      renderAll();
    });

    // GitHub sync controls
    ["ghRepoInput", "ghBranchInput", "ghTokenInput"].forEach((id) => {
      $(id).addEventListener("input", saveGhConfig);
    });

    $("btnToggleToken").addEventListener("click", () => {
      const input = $("ghTokenInput");
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      $("btnToggleToken").textContent = show ? "숨기기" : "보기";
    });

    $("btnSaveToGithub").addEventListener("click", saveSettingsToGithub);
    $("btnTriggerWorkflow").addEventListener("click", triggerGithubWorkflow);

    $("btnCopySettings").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(JSON.stringify(state.settings, null, 2) + "\n");
        showToast("settings.json 내용을 클립보드에 복사했습니다.", "ok");
      } catch {
        showToast("클립보드 복사에 실패했습니다. 하단 미리보기에서 직접 복사해 주세요.", "error");
      }
    });

    $("btnDownloadSettings").addEventListener("click", () => {
      const blob = new Blob([JSON.stringify(state.settings, null, 2) + "\n"], {
        type: "application/json",
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "settings.json";
      a.click();
      URL.revokeObjectURL(url);
    });

    $("btnResetDraft").addEventListener("click", () => {
      if (!state.serverSettings) return;
      state.settings = deepClone(state.serverSettings);
      localStorage.removeItem(STORAGE_DRAFT_KEY);
      populateSettingsForm();
      renderAll();
      showToast("서버의 settings.json 상태로 복원했습니다.");
    });
  }

  // ---------- Init ----------
  document.addEventListener("DOMContentLoaded", () => {
    loadGhConfig();
    wireEvents();
    loadDashboardData(false);
  });
})();
