const state = {
  matches: [],
  filtered: [],
  selected: null,
  prediction: null,
  report: null,
  mode: "auto",
  membership: null,
  plans: [],
  orders: [],
  authMode: "login",
  pricingAllowedUntil: 0,
  batchMode: false,
  selectedBatch: new Set(),
  chartInstances: {},
};

window.__pricingGuardVersion = "20260603-model-v2";

const labels = {
  home: "主胜",
  draw: "平局",
  away: "客胜",
};

const $ = (id) => document.getElementById(id);

function percent(value) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`;
}

function modelBasisText(model) {
  const basis = Array.isArray(model?.basis) ? model.basis : [];
  return basis.length ? basis.join("、") : "胜平负赔率隐含概率、泊松进球分布";
}

function modelLimitationText(model) {
  const limitations = Array.isArray(model?.limitations) ? model.limitations : [];
  return limitations.length ? limitations.join("、") : "未接入球队近期战绩、伤停和首发";
}

function oddsValue(value) {
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric <= 0) return "待开售";
  return numeric.toFixed(2);
}

function syncLabel(data) {
  if (data.source === "demo") return "示例";
  if (data.source === "manual_admin") return "后台";
  if (data.source === "sporttery_notice") return "公告";
  if (data.from_cache) return "缓存";
  return "实时";
}

function sourceInfo(sourceOrMatch) {
  const source = typeof sourceOrMatch === "string" ? sourceOrMatch : sourceOrMatch?.source;
  if (source === "sporttery") return { label: "实时赔率", className: "live" };
  if (source === "sporttery_notice") return { label: "官方公告", className: "notice" };
  if (source === "manual_admin") return { label: "后台录入", className: "manual" };
  if (source === "demo") return { label: "示例", className: "demo" };
  return { label: "数据", className: "neutral" };
}

function hasValidOdds(value) {
  const numeric = Number(value);
  return Number.isFinite(numeric) && numeric > 0;
}

function oddsChip(label, value) {
  const pending = hasValidOdds(value) ? "" : " pending";
  return `<span class="odd-chip${pending}">${label}<strong>${oddsValue(value)}</strong></span>`;
}

function marketHint(match) {
  const had = match.odds?.had || {};
  const odds = [Number(had.home), Number(had.draw), Number(had.away)].filter((value) => Number.isFinite(value) && value > 0);
  if (odds.length < 3) return "赔率待开售";
  const min = Math.min(...odds);
  const max = Math.max(...odds);
  if (min <= 1.45) return "热门方向明显";
  if (max - min <= 0.7) return "三项接近";
  return "可生成分析";
}

function showToast(message) {
  const toast = $("toast");
  toast.textContent = message;
  toast.classList.remove("hidden");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.add("hidden"), 2600);
}

function renderIcons() {
  if (window.lucide) {
    window.lucide.createIcons();
  }
}

async function fetchJSON(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.message || data.warning || "请求失败");
    error.payload = data;
    error.status = response.status;
    throw error;
  }
  return data;
}

async function loadAccount() {
  try {
    const data = await fetchJSON("/api/me");
    state.membership = data.membership;
    state.plans = data.membership?.plans || [];
    renderMemberStatus();
    renderAccountPanel();
    renderPlans();
  } catch (error) {
    showToast(error.message);
  }
}

function renderMemberStatus() {
  const membership = state.membership;
  const user = membership?.user;
  const usage = membership?.usage || {};
  if (!membership) {
    $("memberStatus").textContent = "读取中";
    return;
  }
  if (user?.is_owner) {
    $("memberStatus").textContent = "站长模式 · 不限";
    $("accountButton").querySelector("span").textContent = "站长";
    return;
  }
  if (user?.membership_active) {
    $("memberStatus").textContent = `${user.membership_name} · 剩 ${usage.remaining}`;
    $("accountButton").querySelector("span").textContent = user.nickname || "账号";
    return;
  }
  const name = user ? user.nickname || "免费用户" : "游客";
  $("memberStatus").textContent = `${name} · 免费 ${usage.remaining}/${usage.limit}`;
  $("accountButton").querySelector("span").textContent = user ? "账号" : "登录";
}

async function loadMatches(refresh = false) {
  $("syncState").textContent = refresh ? "同步中" : "读取中";
  $("matchList").innerHTML = renderMatchSkeletons();
  const days = $("daysSelect").value;
  try {
    const data = await fetchJSON(`/api/matches?days=${days}&refresh=${refresh ? "1" : "0"}`);
    state.matches = data.matches || [];
    $("matchCount").textContent = state.matches.length;
    $("syncState").textContent = syncLabel(data);
    if (data.warning) showToast(data.warning);
    buildLeagueFilter();
    applyFilters();
    if (state.filtered.length) {
      const selectedStillExists = state.selected && state.matches.some((match) => String(match.id) === String(state.selected.id));
      if (!selectedStillExists) {
        selectMatch(state.filtered[0].id, false);
      }
    }
  } catch (error) {
    $("syncState").textContent = "失败";
    showToast(error.message);
  }
}

function buildLeagueFilter() {
  const select = $("leagueFilter");
  const current = select.value;
  const leagues = [...new Set(state.matches.map((match) => match.league).filter(Boolean))].sort();
  select.innerHTML = `<option value="">全部联赛</option>${leagues
    .map((league) => `<option value="${escapeHTML(league)}">${escapeHTML(league)}</option>`)
    .join("")}`;
  if (leagues.includes(current)) select.value = current;
}

function applyFilters() {
  const query = $("searchInput").value.trim().toLowerCase();
  const league = $("leagueFilter").value;
  state.filtered = state.matches.filter((match) => {
    const haystack = `${match.match_num} ${match.league} ${match.home_team} ${match.away_team}`.toLowerCase();
    return (!query || haystack.includes(query)) && (!league || match.league === league);
  });
  renderMatchList();
}

function renderMatchList() {
  const list = $("matchList");
  if (!state.filtered.length) {
    list.innerHTML = `<div class="empty-state"><i data-lucide="calendar-x"></i><span>暂无比赛</span></div>`;
    renderIcons();
    return;
  }

  list.innerHTML = state.filtered
    .map((match) => {
      const had = match.odds?.had || {};
      const active = state.selected?.id === match.id ? " active" : "";
      const dateLabel = matchDateLabel(match);
      const source = sourceInfo(match);
      const checked = state.selectedBatch.has(match.id) ? " checked" : "";
      const checkbox = state.batchMode
        ? `<input type="checkbox" class="match-checkbox" data-batch-id="${escapeHTML(match.id)}"${checked}>`
        : "";
      return `
        <div class="match-card${active}" data-id="${escapeHTML(match.id)}" role="button" tabindex="0">
          ${checkbox}
          <div class="match-top">
            <span class="match-code">${escapeHTML(match.match_num || match.id)}</span>
            <span class="source-pill ${source.className}">${source.label}</span>
          </div>
          <div class="match-meta">
            <span>${escapeHTML(match.league || "足球")}</span>
            <span>${escapeHTML(dateLabel || "时间待定")}</span>
          </div>
          <div class="teams">
            <strong>${escapeHTML(match.home_team)}</strong>
            <span>vs</span>
            <strong>${escapeHTML(match.away_team)}</strong>
          </div>
          <div class="match-bottom">
            <div class="odds-row">
              ${oddsChip("胜", had.home)}
              ${oddsChip("平", had.draw)}
              ${oddsChip("负", had.away)}
            </div>
            <span class="card-action">${escapeHTML(marketHint(match))}<i data-lucide="chevron-right"></i></span>
          </div>
        </div>`;
    })
    .join("");

  list.querySelectorAll(".match-card").forEach((card) => {
    card.addEventListener("click", (event) => {
      if (event.target.type === "checkbox") return;
      selectMatch(card.dataset.id, false);
    });
  });
  list.querySelectorAll(".match-checkbox").forEach((cb) => {
    cb.addEventListener("change", (event) => {
      event.stopPropagation();
      toggleBatchSelect(cb.dataset.batchId, cb.checked);
    });
  });
  renderIcons();
  renderBatchBar();
}

function selectMatch(matchId) {
  const match = state.matches.find((item) => String(item.id) === String(matchId));
  if (!match) return;
  state.selected = match;
  state.prediction = null;
  state.report = null;
  renderMatchList();
  renderSelected();
  renderEmptyResult();
}

function renderSelected() {
  const box = $("selectedMatch");
  const predictButton = $("predictButton");
  if (!state.selected) {
    predictButton.disabled = true;
    $("reportButton").disabled = true;
    $("copyButton").disabled = true;
    box.innerHTML = `
      <span class="eyebrow">当前比赛</span>
      <h1>正在读取比赛</h1>
      <p>打开后会自动同步比赛，点击“生成文案”开始分析。</p>`;
    return;
  }

  const match = state.selected;
  const had = match.odds?.had || {};
  const hhad = match.odds?.hhad;
  const source = sourceInfo(match);
  predictButton.disabled = false;
  $("reportButton").disabled = false;
  $("copyButton").disabled = true;
  box.innerHTML = `
    <div class="selected-head">
      <span class="eyebrow">${escapeHTML(match.league)} · ${escapeHTML(match.match_num || "")}</span>
      <span class="source-pill ${source.className}">${source.label}</span>
    </div>
    <h1>${escapeHTML(match.home_team)} vs ${escapeHTML(match.away_team)}</h1>
    <div class="selected-meta">
      <span><i data-lucide="calendar-clock"></i>${escapeHTML(matchDateLabel(match) || "时间待定")}</span>
      <span><i data-lucide="activity"></i>${escapeHTML(marketHint(match))}</span>
      ${hhad ? `<span><i data-lucide="move-horizontal"></i>让球 ${escapeHTML(hhad.goal_line || "0")}</span>` : ""}
    </div>
    <div class="selected-odds">
      ${oddsChip("主胜", had.home)}
      ${oddsChip("平局", had.draw)}
      ${oddsChip("客胜", had.away)}
    </div>`;
  renderIcons();
}

function renderEmptyResult(message = "点击生成文案开始分析") {
  $("resultArea").innerHTML = `<div class="empty-state"><i data-lucide="activity"></i><span>${escapeHTML(message)}</span></div>`;
  renderIcons();
}

function renderLimitState(message = "免费次数已用完") {
  const user = state.membership?.user;
  const usage = state.membership?.usage || {};
  $("resultArea").innerHTML = `
    <div class="limit-card">
      <div class="limit-icon"><i data-lucide="lock-keyhole"></i></div>
      <span class="eyebrow">生成受限</span>
      <h2>${escapeHTML(message)}</h2>
      <p>今天已用 ${Number(usage.used || 0)}/${Number(usage.limit || 0)} 次。客户继续生成需要开通会员；开发者请从账号窗口使用站长入口。</p>
      <div class="limit-actions">
        ${user ? "" : `
          <button class="secondary text-secondary" id="limitLoginButton" type="button">
            <i data-lucide="log-in"></i>
            <span>登录账号</span>
          </button>`}
        <button class="primary" id="limitPricingButton" type="button">
          <i data-lucide="badge-dollar-sign"></i>
          <span>查看会员</span>
        </button>
      </div>
    </div>`;
  $("limitLoginButton")?.addEventListener("click", () => {
    openAccount();
  });
  $("limitPricingButton")?.addEventListener("click", () => {
    openPricing("", "manual");
  });
  renderIcons();
}

function renderWorking(title, subtitle = "正在整理赔率、概率和文案结构") {
  $("resultArea").innerHTML = `
    <div class="work-state">
      <div class="work-icon"><i data-lucide="loader-2"></i></div>
      <strong>${escapeHTML(title)}</strong>
      <span>${escapeHTML(subtitle)}</span>
      <div class="work-progress"><i></i></div>
      <div class="work-steps">
        <span>同步盘口</span>
        <span>计算概率</span>
        <span>生成文案</span>
      </div>
    </div>`;
  renderIcons();
}

function renderMatchSkeletons() {
  return Array.from({ length: 4 })
    .map(() => `
      <div class="match-card skeleton-card">
        <span></span>
        <strong></strong>
        <small></small>
      </div>`)
    .join("");
}

async function runPrediction(payload = null) {
  const body = payload || { match_id: state.selected?.id };
  if (!body.match_id && !payload) return;

  renderWorking("计算中", "正在拆解赔率 implied probability 与进球分布");
  $("predictButton").disabled = true;
  $("reportButton").disabled = true;
  try {
    const data = await fetchJSON("/api/predict", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    state.prediction = data.prediction;
    state.report = null;
    $("copyButton").disabled = false;
    renderPrediction(data.prediction);
    setTimeout(() => {
      renderProbabilityChart();
      renderGoalsChart();
    }, 100);
  } catch (error) {
}

function allowPricingPrompt() {
  state.pricingAllowedUntil = Date.now() + 60000;
}

async function runReport(userInitiated = false) {
  if (!userInitiated) {
    renderEmptyResult();
    return;
  }
  allowPricingPrompt();
  const payload = state.prediction
    ? { prediction: state.prediction }
    : { match_id: state.selected?.id };
  if (!payload.prediction && !payload.match_id) return;

  renderWorking("生成文案中", "正在组合核心结论、比分路径和风险提示");
  $("predictButton").disabled = true;
  $("reportButton").disabled = true;
  try {
    const data = await fetchJSON("/api/report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.prediction = data.prediction;
    state.report = data.report;
    if (data.membership) {
      state.membership = data.membership;
      renderMemberStatus();
    }
    $("copyButton").disabled = false;
    renderReport(data.report);
  } catch (error) {
    if (error.payload?.code === "LIMIT_REACHED") {
      state.membership = error.payload.membership;
      renderMemberStatus();
      renderLimitState(error.message);
      return;
    }
    renderEmptyResult();
    showToast(error.message);
  } finally {
    $("predictButton").disabled = !state.selected;
    $("reportButton").disabled = !state.selected;
  }
}

function renderReport(report) {
  const recommendation = state.prediction?.recommendation;
  const confidence = state.prediction?.confidence;
  const confidenceLabel = state.prediction?.confidence_label;
  $("resultArea").innerHTML = `
    <article class="report">
      <header class="report-head">
        <div class="report-kicker">
          <span>赛前研报</span>
          <span>${recommendation ? `概率推荐 ${escapeHTML(recommendation.label)}` : "已生成"}</span>
          ${confidence ? `<span>倾向强度 ${percent(confidence)}${confidenceLabel ? ` · ${escapeHTML(confidenceLabel)}` : ""}</span>` : ""}
        </div>
        <strong>${escapeHTML(report.title)}</strong>
        <span>${escapeHTML(report.summary)}</span>
      </header>
      ${report.sections
        .map((section) => `
          <section class="report-section">
            <h3>${escapeHTML(section.title)}</h3>
            <p>${escapeHTML(section.body)}</p>
          </section>`)
        .join("")}
    </article>`;
}

function renderPrediction(prediction) {
  const p = prediction.probabilities;
  const match = prediction.match;
  const recommendation = prediction.recommendation;
  const model = prediction.model || {};
  const quality = model.data_quality || {};

  $("resultArea").innerHTML = `
    <div class="result-grid">
      <section class="result-block full">
        <h3>概率推荐</h3>
        <div class="pick">
          <strong>${escapeHTML(recommendation.label)}</strong>
          <span>模型概率 ${percent(recommendation.probability)} · EV ${(recommendation.ev * 100).toFixed(1)}%</span>
        </div>
        <div class="signal-row">
          <span>倾向强度 ${percent(prediction.confidence)}${prediction.confidence_label ? ` · ${escapeHTML(prediction.confidence_label)}` : ""}</span>
          ${quality.label ? `<span>数据完整度 ${escapeHTML(quality.label)} ${percent(quality.score)}</span>` : ""}
          <span>方向比分 ${escapeHTML(prediction.scores[0]?.score || "-")}</span>
          <span>大2.5 ${percent(prediction.goals.over25)}</span>
        </div>
      </section>

      <section class="result-block">
        <h3>胜平负概率</h3>
        ${probabilityBar("主胜", p.home)}
        ${probabilityBar("平局", p.draw)}
        ${probabilityBar("客胜", p.away)}
        <div class="chart-wrap" id="probChartContainer"></div>
      </section>

      <section class="result-block">
        <h3>预期进球</h3>
        <div class="pick">
          <strong>${prediction.xg.home} - ${prediction.xg.away}</strong>
          <span>总值 ${prediction.xg.total}</span>
        </div>
        ${probabilityBar("大2.5", prediction.goals.over25)}
        ${probabilityBar("双方进球", prediction.goals.btts)}
        <div class="chart-wrap" id="goalsChartContainer"></div>
      </section>

      <section class="result-block">
        <h3>推荐方向比分</h3>
        <div class="score-list">
          ${prediction.scores
            .map((item) => `<div class="score-item"><strong>${escapeHTML(item.score)}</strong><span>${percent(item.probability)}</span></div>`)
            .join("")}
        </div>
      </section>

      <section class="result-block">
        <h3>风险提示</h3>
        <ul class="risk-list">
          ${prediction.risks.map((risk) => `<li>${escapeHTML(risk)}</li>`).join("")}
        </ul>
      </section>

      <section class="result-block full">
        <h3>模型依据</h3>
        <div class="model-notes">
          <p>${escapeHTML(model.name || "赔率 + 泊松规则模型")}</p>
          <span>依据：${escapeHTML(modelBasisText(model))}</span>
          <span>缺口：${escapeHTML(modelLimitationText(model))}</span>
        </div>
      </section>

      <section class="result-block full">
        <h3>比赛摘要</h3>
        <p>${escapeHTML(match.league)}｜${escapeHTML(match.home_team)} vs ${escapeHTML(match.away_team)}｜${formatKickoff(match.kickoff)}｜概率推荐 ${escapeHTML(recommendation.label)}｜方向比分 ${escapeHTML(prediction.scores[0]?.score || "-")}</p>
      </section>
    </div>`;
}

function probabilityBar(label, value) {
  return `
    <div class="bar-row">
      <span>${label}</span>
      <div class="bar"><i style="width:${Math.max(2, Number(value || 0) * 100)}%"></i></div>
      <strong>${percent(value)}</strong>
    </div>`;
}

async function loadHistory() {
  try {
    const data = await fetchJSON("/api/history");
    const list = $("historyList");
    if (!data.history.length) {
      list.innerHTML = `<div class="empty-state"><i data-lucide="archive"></i><span>暂无历史</span></div>`;
    } else {
      list.innerHTML = data.history
        .map((item) => `
          <div class="history-item">
            <strong>${escapeHTML(item.match.home_team)} vs ${escapeHTML(item.match.away_team)}</strong>
            <span>${escapeHTML(item.match.league)} · ${escapeHTML(item.recommendation.label)} · 倾向强度 ${percent(item.confidence)}</span>
          </div>`)
        .join("");
    }
    renderIcons();
  } catch (error) {
    showToast(error.message);
  }
}

function switchMode(mode) {
  state.mode = mode;
  document.querySelectorAll(".segmented button").forEach((button) => {
    button.classList.toggle("active", button.dataset.mode === mode);
  });
  $("autoPanel").classList.toggle("hidden", mode !== "auto");
  $("manualPanel").classList.toggle("hidden", mode !== "manual");
}

function submitManual(event) {
  event.preventDefault();
  const payload = {
    league: $("manualLeague").value,
    home_team: $("manualHome").value,
    away_team: $("manualAway").value,
    home_odds: Number($("manualHomeOdds").value),
    draw_odds: Number($("manualDrawOdds").value),
    away_odds: Number($("manualAwayOdds").value),
  };
  if (!payload.home_team || !payload.away_team) {
    showToast("请填写主队和客队");
    return;
  }
  state.selected = {
    id: "",
    league: payload.league,
    match_num: "手动",
    home_team: payload.home_team,
    away_team: payload.away_team,
    odds: { had: { home: payload.home_odds, draw: payload.draw_odds, away: payload.away_odds } },
  };
  renderSelected();
  runReportWithPayload(payload, true);
}

async function runReportWithPayload(payload, userInitiated = false) {
  if (!userInitiated) {
    renderEmptyResult();
    return;
  }
  allowPricingPrompt();
  renderWorking("生成手动文案中", "正在根据你录入的赔率生成赛前研报");
  try {
    const data = await fetchJSON("/api/report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.prediction = data.prediction;
    state.report = data.report;
    if (data.membership) {
      state.membership = data.membership;
      renderMemberStatus();
    }
    $("copyButton").disabled = false;
    renderReport(data.report);
  } catch (error) {
    if (error.payload?.code === "LIMIT_REACHED") {
      state.membership = error.payload.membership;
      renderMemberStatus();
      renderLimitState(error.message);
      return;
    }
    renderEmptyResult();
    showToast(error.message);
  }
}

function copySummary() {
  if (state.report) {
    const text = `${state.report.title}\n${state.report.summary}\n\n${state.report.sections.map((section) => `${section.title}：${section.body}`).join("\n")}`;
    navigator.clipboard?.writeText(text);
    showToast("文案已复制");
    return;
  }
  if (!state.prediction) return;
  const p = state.prediction;
  const text = `${p.match.league} ${p.match.home_team} vs ${p.match.away_team}：概率推荐${p.recommendation.label}，概率 主胜${percent(p.probabilities.home)} / 平${percent(p.probabilities.draw)} / 客胜${percent(p.probabilities.away)}，倾向强度${percent(p.confidence)}，方向比分${p.scores[0]?.score || "-"}。`;
  navigator.clipboard?.writeText(text);
  showToast("摘要已复制");
}

function formatKickoff(value) {
  if (!value) return "时间待定";
  try {
    return new Date(value).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour12: false,
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return value;
  }
}

function matchDateLabel(match) {
  if (match?.kickoff) return formatKickoff(match.kickoff);
  return match?.match_date || "";
}

function escapeHTML(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function openAccount() {
  renderAccountPanel();
  $("accountModal").classList.remove("hidden");
  renderIcons();
}

function closeAccount() {
  $("accountModal").classList.add("hidden");
}

function openPricing(message = "", reason = "manual") {
  const allowedByLimit = reason === "limit" && Date.now() <= state.pricingAllowedUntil;
  if (reason !== "manual" && !allowedByLimit) {
    if (message) showToast(message);
    return;
  }
  renderPlans();
  $("pricingModal").classList.remove("hidden");
  if (message) showToast(message);
  renderIcons();
}

function closePricing() {
  $("pricingModal").classList.add("hidden");
}

function setAuthMode(mode) {
  state.authMode = mode;
  renderAccountPanel();
}

function renderAccountPanel() {
  const box = $("accountPanel");
  if (!box) return;
  const user = state.membership?.user;
  const usage = state.membership?.usage;
  if (user) {
    $("accountModalTitle").textContent = user.is_owner ? "开发者站长模式" : "账号状态";
    box.innerHTML = `
      <div class="account-summary">
        <strong>${escapeHTML(user.nickname || user.phone)}</strong>
        <span>${escapeHTML(user.phone)}</span>
        <span>${user.is_owner ? "站长永久会员" : user.membership_active ? `${escapeHTML(user.membership_name)} · 到期 ${formatDate(user.membership_until)}` : "免费用户"}</span>
        <span>${user.is_owner ? "今日不限次数" : `今日已用 ${usage?.used || 0}/${usage?.limit || 0}`}</span>
        ${user.is_owner ? "" : `
          <button class="primary" id="accountUpgradeButton" type="button">
            <i data-lucide="badge-dollar-sign"></i>
            <span>开通 / 续费会员</span>
          </button>`}
        <button class="secondary text-secondary" id="logoutButton" type="button">${user.is_owner ? "退出站长模式" : "退出登录"}</button>
      </div>`;
    $("accountUpgradeButton")?.addEventListener("click", () => {
      closeAccount();
      openPricing("", "manual");
    });
    $("logoutButton").addEventListener("click", logout);
    renderIcons();
    return;
  }

  const isRegister = state.authMode === "register";
  $("accountModalTitle").textContent = isRegister ? "客户账号注册" : "客户账号登录";
  box.innerHTML = `
    <form class="auth-form" id="authForm">
      <div class="auth-note">
        <i data-lucide="${isRegister ? "user-plus" : "log-in"}"></i>
        <div>
          <strong>${isRegister ? "注册客户账号" : "登录客户账号"}</strong>
          <span>${isRegister ? "客户注册后可提交订单，开通会员后获得更多生成额度。" : "客户登录后按会员状态使用；未开通时只保留少量试用次数。"}</span>
        </div>
      </div>
      <div class="auth-switch">
        <button class="secondary text-secondary ${!isRegister ? "active-auth" : ""}" data-auth-mode="login" type="button">登录</button>
        <button class="secondary text-secondary ${isRegister ? "active-auth" : ""}" data-auth-mode="register" type="button">注册</button>
      </div>
      ${isRegister ? `<label>昵称<input id="authNickname" autocomplete="nickname" placeholder="你的昵称"></label>` : ""}
      <label>手机号 / 账号<input id="authPhone" autocomplete="username" placeholder="输入手机号"></label>
      <label>密码<input id="authPassword" type="password" autocomplete="${isRegister ? "new-password" : "current-password"}" placeholder="至少 6 位"></label>
      <button class="primary wide" type="submit">
        <i data-lucide="${isRegister ? "user-plus" : "log-in"}"></i>
        <span>${isRegister ? "注册并登录" : "登录"}</span>
      </button>
    </form>
    <div class="developer-entry">
      <div>
        <strong>开发者入口</strong>
        <span>你作为网站开发人员，输入管理码后进入站长模式，不占会员额度。</span>
      </div>
      <div class="developer-row">
        <input id="ownerTokenInput" type="password" placeholder="输入管理码">
        <button class="secondary text-secondary" id="ownerLoginButton" type="button">
          <i data-lucide="key-round"></i>
          <span>进入站长模式</span>
        </button>
      </div>
    </div>`;
  box.querySelectorAll("[data-auth-mode]").forEach((button) => {
    button.addEventListener("click", () => setAuthMode(button.dataset.authMode));
  });
  $("authForm").addEventListener("submit", submitAuth);
  $("ownerTokenInput").value = localStorage.getItem("adminToken") || "";
  $("ownerLoginButton").addEventListener("click", submitOwnerLogin);
  renderIcons();
}

async function submitOwnerLogin() {
  const tokenValue = $("ownerTokenInput").value.trim();
  if (!tokenValue) {
    showToast("请输入管理码");
    return;
  }
  try {
    const data = await fetchJSON("/api/owner/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: tokenValue }),
    });
    localStorage.setItem("adminToken", tokenValue);
    state.membership = data.membership;
    renderMemberStatus();
    renderAccountPanel();
    showToast("已进入站长模式");
  } catch (error) {
    showToast(error.message);
  }
}

async function submitAuth(event) {
  event.preventDefault();
  const payload = {
    phone: $("authPhone").value.trim(),
    password: $("authPassword").value,
    nickname: $("authNickname")?.value.trim(),
  };
  const endpoint = state.authMode === "register" ? "/api/auth/register" : "/api/auth/login";
  try {
    const data = await fetchJSON(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.membership = data.membership;
    renderMemberStatus();
    renderAccountPanel();
    showToast(state.authMode === "register" ? "注册成功" : "登录成功");
  } catch (error) {
    showToast(error.message);
  }
}

async function logout() {
  try {
    const data = await fetchJSON("/api/auth/logout", { method: "POST" });
    state.membership = data.membership;
    renderMemberStatus();
    renderAccountPanel();
    showToast("已退出");
  } catch (error) {
    showToast(error.message);
  }
}

function renderPlans() {
  const grid = $("plansGrid");
  if (!grid) return;
  const plans = state.plans || [];
  if (!plans.length) {
    grid.innerHTML = `<div class="empty-state"><span>套餐读取中</span></div>`;
    return;
  }
  grid.innerHTML = plans
    .map((plan) => `
      <article class="plan-card ${plan.id === "pro" ? "recommended" : ""}">
        <span class="badge">${escapeHTML(plan.badge || "")}</span>
        <h3>${escapeHTML(plan.name)}</h3>
        <div class="plan-price">￥${Number(plan.price || 0)}<small>/${plan.days > 90 ? "年" : "月"}</small></div>
        <p>每天 ${Number(plan.daily_limit || 0)} 篇文案</p>
        <ul>
          ${(plan.features || []).map((feature) => `<li>${escapeHTML(feature)}</li>`).join("")}
        </ul>
        <button class="primary wide" data-plan-id="${escapeHTML(plan.id)}" type="button">
          <i data-lucide="shopping-bag"></i>
          <span>申请开通</span>
        </button>
      </article>`)
    .join("");
  grid.querySelectorAll("[data-plan-id]").forEach((button) => {
    button.addEventListener("click", () => createOrder(button.dataset.planId));
  });
  renderIcons();
}

async function createOrder(planId) {
  const user = state.membership?.user;
  if (!user) {
    closePricing();
    openAccount();
    showToast("先登录，再申请开通会员");
    return;
  }
  try {
    const data = await fetchJSON("/api/orders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plan_id: planId, contact: user.phone }),
    });
    $("orderBox").classList.remove("hidden");
    $("orderBox").innerHTML = `
      <strong>开通申请已生成</strong>
      <span>订单号：${data.order.id}</span>
      <span>套餐：${escapeHTML(data.order.plan_name)} · ￥${Number(data.order.amount || 0)}</span>
      <span>当前为人工确认版：客户付款后，在后台点“开通”即可生效。</span>`;
    showToast("申请已提交");
  } catch (error) {
    showToast(error.message);
  }
}

function formatDate(value) {
  if (!value) return "未开通";
  try {
    return new Date(value).toLocaleDateString("zh-CN", {
      timeZone: "Asia/Shanghai",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    });
  } catch {
    return value;
  }
}

function toggleBatchMode() {
  state.batchMode = !state.batchMode;
  if (!state.batchMode) {
    state.selectedBatch.clear();
    $("batchBar").classList.add("hidden");
  }
  renderMatchList();
}

function toggleBatchSelect(matchId, checked) {
  if (checked) {
    state.selectedBatch.add(matchId);
  } else {
    state.selectedBatch.delete(matchId);
  }
  renderBatchBar();
}

function renderBatchBar() {
  if (!state.batchMode) {
    $("batchBar").classList.add("hidden");
    return;
  }
  const count = state.selectedBatch.size;
  $("batchBar").classList.toggle("hidden", count === 0);
  $("batchCount").textContent = `已选 ${count} 场`;
}

async function runBatchGenerate() {
  const ids = Array.from(state.selectedBatch);
  if (!ids.length) {
    showToast("请先勾选比赛");
    return;
  }

  $("batchProgress").classList.remove("hidden");
  $("batchProgressBar").value = 0;
  $("batchProgressText").textContent = `开始生成 0/${ids.length}`;

  const batchSize = 3;
  const allReports = [];
  const allErrors = [];

  for (let i = 0; i < ids.length; i += batchSize) {
    const chunk = ids.slice(i, i + batchSize);
    try {
      const data = await fetchJSON("/api/batch/report", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ match_ids: chunk }),
      });
      if (data.reports) allReports.push(...data.reports);
      if (data.errors) allErrors.push(...data.errors);
      if (data.membership) {
        state.membership = data.membership;
        renderMemberStatus();
      }
    } catch (error) {
      if (error.payload?.code === "LIMIT_REACHED") {
        state.membership = error.payload.membership;
        renderMemberStatus();
        renderLimitState(error.message);
        $("batchProgress").classList.add("hidden");
        return;
      }
      allErrors.push({ error: error.message });
    }

    const progress = Math.round(((i + chunk.length) / ids.length) * 100);
    $("batchProgressBar").value = progress;
    $("batchProgressText").textContent = `已完成 ${Math.min(i + chunk.length, ids.length)}/${ids.length}`;
  }

  $("batchProgress").classList.add("hidden");

  if (allReports.length) {
    state.prediction = allReports[0].prediction;
    state.report = allReports[0].report;
    renderReport(allReports[0].report);
    showToast(`批量完成：${allReports.length} 篇文案`);
    state.selectedBatch.clear();
    renderMatchList();
  }

  if (allErrors.length) {
    showToast(`${allErrors.length} 场生成失败`);
  }
}

function initMobileNav() {
  document.querySelectorAll("[data-mobile-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-mobile-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.mobileTab;
      if (tab === "matches") {
        document.querySelector(".match-column").scrollIntoView({ behavior: "smooth" });
      } else if (tab === "analysis") {
        document.querySelector(".analysis-column").scrollIntoView({ behavior: "smooth" });
      } else if (tab === "history") {
        $("historyDrawer").classList.remove("hidden");
        loadHistory();
      } else if (tab === "account") {
        openAccount();
      }
    });
  });
}

function renderProbabilityChart() {
  if (!state.prediction || !window.Chart) return;
  const probs = state.prediction.probabilities;
  const container = document.getElementById("probChartContainer");
  if (!container) return;

  if (state.chartInstances.prob) {
    state.chartInstances.prob.destroy();
  }

  const canvas = document.createElement("canvas");
  container.innerHTML = "";
  container.appendChild(canvas);

  state.chartInstances.prob = new Chart(canvas, {
    type: "doughnut",
    data: {
      labels: ["主胜", "平局", "客胜"],
      datasets: [{
        data: [probs.home * 100, probs.draw * 100, probs.away * 100],
        backgroundColor: ["rgba(87,212,139,0.7)", "rgba(243,182,83,0.7)", "rgba(101,167,255,0.7)"],
        borderColor: ["#57d48b", "#f3b653", "#65a7ff"],
        borderWidth: 1,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: true,
      plugins: {
        legend: { position: "bottom", labels: { color: "#9eabb0", font: { size: 11 } } },
      },
    },
  });
}

function renderGoalsChart() {
  if (!state.prediction || !window.Chart) return;
  const goals = state.prediction.goals;
  const container = document.getElementById("goalsChartContainer");
  if (!container) return;

  if (state.chartInstances.goals) {
    state.chartInstances.goals.destroy();
  }

  const canvas = document.createElement("canvas");
  container.innerHTML = "";
  container.appendChild(canvas);

  state.chartInstances.goals = new Chart(canvas, {
    type: "bar",
    data: {
      labels: ["0-1球", "2-3球", "4+球", "大2.5", "双方进球"],
      datasets: [{
        data: [
          goals.buckets["0-1"] * 100, goals.buckets["2-3"] * 100,
          goals.buckets["4+"] * 100, goals.over25 * 100, goals.btts * 100,
        ],
        backgroundColor: [
          "rgba(101,167,255,0.6)", "rgba(101,167,255,0.6)", "rgba(101,167,255,0.6)",
          "rgba(87,212,139,0.7)", "rgba(243,182,83,0.7)",
        ],
        borderColor: "#65a7ff",
        borderWidth: 1,
        borderRadius: 4,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: true,
      plugins: {
        legend: { display: false },
      },
      scales: {
        y: { beginAtZero: true, max: 100, ticks: { color: "#9eabb0", callback: (v) => v + "%" }, grid: { color: "rgba(255,255,255,0.05)" } },
        x: { ticks: { color: "#9eabb0", font: { size: 10 } }, grid: { display: false } },
      },
    },
  });
}

function bindEvents() {
  $("accountButton").addEventListener("click", openAccount);
  $("pricingButton").addEventListener("click", () => openPricing("", "manual"));
  $("closeAccount").addEventListener("click", closeAccount);
  $("closePricing").addEventListener("click", closePricing);
  $("accountModal").addEventListener("click", (event) => {
    if (event.target === $("accountModal")) closeAccount();
  });
  $("pricingModal").addEventListener("click", (event) => {
    if (event.target === $("pricingModal")) closePricing();
  });
  $("refreshButton").addEventListener("click", () => loadMatches(true));
  $("historyButton").addEventListener("click", async () => {
    $("historyDrawer").classList.remove("hidden");
    await loadHistory();
  });
  $("closeHistory").addEventListener("click", () => $("historyDrawer").classList.add("hidden"));
  $("daysSelect").addEventListener("change", () => loadMatches(true));
  $("searchInput").addEventListener("input", applyFilters);
  $("leagueFilter").addEventListener("change", applyFilters);
  $("predictButton").addEventListener("click", () => runPrediction());
  $("reportButton").addEventListener("click", () => runReport(true));
  $("copyButton").addEventListener("click", copySummary);
  $("manualPanel").addEventListener("submit", submitManual);

  // 批量操作
  $("batchClear").addEventListener("click", toggleBatchMode);
  $("batchGenerate").addEventListener("click", runBatchGenerate);

  document.querySelectorAll(".segmented button").forEach((button) => {
    button.addEventListener("click", () => switchMode(button.dataset.mode));
  });

  // 长按触发批量模式（移动端）
  let longPressTimer;
  $("matchList").addEventListener("touchstart", (event) => {
    const card = event.target.closest(".match-card");
    if (!card || state.batchMode) return;
    longPressTimer = setTimeout(() => {
      toggleBatchMode();
      toggleBatchSelect(card.dataset.id, true);
    }, 800);
  }, { passive: true });
  $("matchList").addEventListener("touchend", () => clearTimeout(longPressTimer));
  $("matchList").addEventListener("touchmove", () => clearTimeout(longPressTimer));

  // 移动端导航
  initMobileNav();

  // PWA Service Worker
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/static/sw.js").catch(() => {});
  }
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  closePricing();
  renderIcons();
  loadAccount();
  loadMatches(false);
});

window.addEventListener("pageshow", () => {
  state.pricingAllowedUntil = 0;
  closePricing();
});
