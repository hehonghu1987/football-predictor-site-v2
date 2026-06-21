const state = {
  matches: [],
  filtered: [],
  selected: null,
  prediction: null,
  report: null,
  mode: "auto",
  autoPreviewDone: false,
  membership: null,
  plans: [],
  orders: [],
  authMode: "login",
};

const labels = {
  home: "主胜",
  draw: "平局",
  away: "客胜",
};

const $ = (id) => document.getElementById(id);

function percent(value) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`;
}

function oddsValue(value) {
  return Number(value || 0).toFixed(2);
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
  const days = $("daysSelect").value;
  try {
    const data = await fetchJSON(`/api/matches?days=${days}&refresh=${refresh ? "1" : "0"}`);
    state.matches = data.matches || [];
    $("matchCount").textContent = state.matches.length;
    $("syncState").textContent = data.source === "demo" ? "示例" : data.from_cache ? "缓存" : "实时";
    if (data.warning) showToast(data.warning);
    buildLeagueFilter();
    applyFilters();
    if (state.filtered.length) {
      const selectedStillExists = state.selected && state.matches.some((match) => String(match.id) === String(state.selected.id));
      if (!selectedStillExists) {
        selectMatch(state.filtered[0].id, false);
      }
      if (state.selected && (!state.autoPreviewDone || refresh)) {
        state.autoPreviewDone = true;
        await runReport();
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
      return `
        <button class="match-card${active}" data-id="${escapeHTML(match.id)}">
          <div class="match-top">
            <span class="match-code">${escapeHTML(match.match_num || match.id)}</span>
            <span class="league-pill">${escapeHTML(match.league || "足球")}</span>
          </div>
          <div class="teams">${escapeHTML(match.home_team)}<span>vs</span>${escapeHTML(match.away_team)}</div>
          <div class="match-bottom">
            <div class="odds-row">
              <span class="odd-chip">胜<strong>${oddsValue(had.home)}</strong></span>
              <span class="odd-chip">平<strong>${oddsValue(had.draw)}</strong></span>
              <span class="odd-chip">负<strong>${oddsValue(had.away)}</strong></span>
            </div>
          </div>
        </button>`;
    })
    .join("");

  list.querySelectorAll(".match-card").forEach((button) => {
    button.addEventListener("click", () => selectMatch(button.dataset.id, true));
  });
}

function selectMatch(matchId, autoReport = true) {
  const match = state.matches.find((item) => String(item.id) === String(matchId));
  if (!match) return;
  state.selected = match;
  state.prediction = null;
  state.report = null;
  renderMatchList();
  renderSelected();
  renderEmptyResult();
  if (autoReport) {
    window.setTimeout(() => runReport(), 0);
  }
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
      <p>打开后会自动同步比赛，并生成第一场分析文案。</p>`;
    return;
  }

  const match = state.selected;
  const had = match.odds?.had || {};
  const hhad = match.odds?.hhad;
  predictButton.disabled = false;
  $("reportButton").disabled = false;
  $("copyButton").disabled = true;
  box.innerHTML = `
    <span class="eyebrow">${escapeHTML(match.league)} · ${escapeHTML(match.match_num || "")}</span>
    <h1>${escapeHTML(match.home_team)} vs ${escapeHTML(match.away_team)}</h1>
    <p>${formatKickoff(match.kickoff)} · 胜 ${oddsValue(had.home)} / 平 ${oddsValue(had.draw)} / 负 ${oddsValue(had.away)}
      ${hhad ? ` · 让球 ${escapeHTML(hhad.goal_line || "0")}` : ""}
    </p>`;
}

function renderEmptyResult(message = "正在准备分析") {
  $("resultArea").innerHTML = `<div class="empty-state"><i data-lucide="activity"></i><span>${escapeHTML(message)}</span></div>`;
  renderIcons();
}

async function runPrediction(payload = null) {
  const body = payload || { match_id: state.selected?.id };
  if (!body.match_id && !payload) return;

  $("resultArea").innerHTML = `<div class="empty-state"><i data-lucide="loader-2"></i><span>计算中</span></div>`;
  $("predictButton").disabled = true;
  $("reportButton").disabled = true;
  renderIcons();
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
  } catch (error) {
    renderEmptyResult();
    showToast(error.message);
  } finally {
    $("predictButton").disabled = !state.selected;
    $("reportButton").disabled = !state.selected;
  }
}

async function runReport() {
  const payload = state.prediction
    ? { prediction: state.prediction }
    : { match_id: state.selected?.id };
  if (!payload.prediction && !payload.match_id) return;

  $("resultArea").innerHTML = `<div class="empty-state"><i data-lucide="file-search"></i><span>生成文案中</span></div>`;
  $("predictButton").disabled = true;
  $("reportButton").disabled = true;
  renderIcons();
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
      renderEmptyResult("免费次数已用完");
      openPricing(error.message);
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
  $("resultArea").innerHTML = `
    <article class="report">
      <header class="report-head">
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

  $("resultArea").innerHTML = `
    <div class="result-grid">
      <section class="result-block full">
        <h3>推荐倾向</h3>
        <div class="pick">
          <strong>${escapeHTML(recommendation.label)}</strong>
          <span>EV ${(recommendation.ev * 100).toFixed(1)}% · 信心 ${percent(prediction.confidence)}</span>
        </div>
      </section>

      <section class="result-block">
        <h3>胜平负概率</h3>
        ${probabilityBar("主胜", p.home)}
        ${probabilityBar("平局", p.draw)}
        ${probabilityBar("客胜", p.away)}
      </section>

      <section class="result-block">
        <h3>预期进球</h3>
        <div class="pick">
          <strong>${prediction.xg.home} - ${prediction.xg.away}</strong>
          <span>总值 ${prediction.xg.total}</span>
        </div>
        ${probabilityBar("大2.5", prediction.goals.over25)}
        ${probabilityBar("双方进球", prediction.goals.btts)}
      </section>

      <section class="result-block">
        <h3>比分前五</h3>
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
        <h3>比赛摘要</h3>
        <p>${escapeHTML(match.league)}｜${escapeHTML(match.home_team)} vs ${escapeHTML(match.away_team)}｜${formatKickoff(match.kickoff)}｜推荐 ${escapeHTML(recommendation.label)}｜最可能比分 ${escapeHTML(prediction.scores[0]?.score || "-")}</p>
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
            <span>${escapeHTML(item.match.league)} · ${escapeHTML(item.recommendation.label)} · ${percent(item.confidence)}</span>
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
  runReportWithPayload(payload);
}

async function runReportWithPayload(payload) {
  $("resultArea").innerHTML = `<div class="empty-state"><i data-lucide="file-search"></i><span>生成文案中</span></div>`;
  renderIcons();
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
      renderEmptyResult("免费次数已用完");
      openPricing(error.message);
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
  const text = `${p.match.league} ${p.match.home_team} vs ${p.match.away_team}：推荐${p.recommendation.label}，概率 主胜${percent(p.probabilities.home)} / 平${percent(p.probabilities.draw)} / 客胜${percent(p.probabilities.away)}，比分倾向${p.scores[0]?.score || "-"}。`;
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

function openPricing(message = "") {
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
    box.innerHTML = `
      <div class="account-summary">
        <strong>${escapeHTML(user.nickname || user.phone)}</strong>
        <span>${escapeHTML(user.phone)}</span>
        <span>${user.membership_active ? `${escapeHTML(user.membership_name)} · 到期 ${formatDate(user.membership_until)}` : "免费用户"}</span>
        <span>今日已用 ${usage?.used || 0}/${usage?.limit || 0}</span>
        <button class="primary" id="accountUpgradeButton" type="button">
          <i data-lucide="badge-dollar-sign"></i>
          <span>开通 / 续费会员</span>
        </button>
        <button class="secondary text-secondary" id="logoutButton" type="button">退出登录</button>
      </div>`;
    $("accountUpgradeButton").addEventListener("click", () => {
      closeAccount();
      openPricing();
    });
    $("logoutButton").addEventListener("click", logout);
    renderIcons();
    return;
  }

  const isRegister = state.authMode === "register";
  box.innerHTML = `
    <form class="auth-form" id="authForm">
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
    </form>`;
  box.querySelectorAll("[data-auth-mode]").forEach((button) => {
    button.addEventListener("click", () => setAuthMode(button.dataset.authMode));
  });
  $("authForm").addEventListener("submit", submitAuth);
  renderIcons();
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

function bindEvents() {
  $("accountButton").addEventListener("click", openAccount);
  $("pricingButton").addEventListener("click", () => openPricing());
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
  $("reportButton").addEventListener("click", () => runReport());
  $("copyButton").addEventListener("click", copySummary);
  $("manualPanel").addEventListener("submit", submitManual);
  document.querySelectorAll(".segmented button").forEach((button) => {
    button.addEventListener("click", () => switchMode(button.dataset.mode));
  });
}

document.addEventListener("DOMContentLoaded", () => {
  bindEvents();
  renderIcons();
  loadAccount();
  loadMatches(false);
});
