const $ = (id) => document.getElementById(id);

function showToast(message) {
  const toast = $("toast");
  toast.textContent = message;
  toast.classList.remove("hidden");
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => toast.classList.add("hidden"), 2400);
}

function renderIcons() {
  if (window.lucide) window.lucide.createIcons();
}

function token() {
  return $("adminToken").value.trim();
}

async function fetchJSON(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.message || "请求失败");
  return data;
}

async function loadAdmin() {
  if (!token()) {
    showToast("请输入管理码");
    return;
  }
  try {
    const data = await fetchJSON(`/api/admin/summary?token=${encodeURIComponent(token())}`);
    renderOrders(data.orders || []);
    renderUsers(data.users || [], data.plans || []);
    renderCustomMatches(data.matches || []);
  } catch (error) {
    showToast(error.message);
  }
}

function renderCustomMatches(matches) {
  const list = $("customMatchesList");
  if (!matches.length) {
    list.innerHTML = `<div class="empty-state small-empty"><span>暂无后台录入比赛</span></div>`;
    return;
  }
  list.innerHTML = matches
    .map((match) => `
      <article class="admin-item">
        <div>
          <strong>${escapeHTML(match.home_team)} vs ${escapeHTML(match.away_team)}</strong>
          <span>${escapeHTML(match.match_num || `自录${match.id}`)} · ${escapeHTML(match.league)} · ${formatDateTime(match.kickoff)}</span>
          <span>胜 ${Number(match.home_odds).toFixed(2)} / 平 ${Number(match.draw_odds).toFixed(2)} / 负 ${Number(match.away_odds).toFixed(2)}</span>
        </div>
        <button class="secondary text-secondary" data-delete-match="${match.id}">删除</button>
      </article>`)
    .join("");
  list.querySelectorAll("[data-delete-match]").forEach((button) => {
    button.addEventListener("click", () => deleteCustomMatch(button.dataset.deleteMatch));
  });
}

function renderOrders(orders) {
  const list = $("ordersList");
  const pending = orders.filter((order) => order.status !== "paid");
  if (!pending.length) {
    list.innerHTML = `<div class="empty-state small-empty"><span>暂无待处理订单</span></div>`;
    return;
  }
  list.innerHTML = pending
    .map((order) => `
      <article class="admin-item">
        <div>
          <strong>#${order.id} ${escapeHTML(order.plan_name)} · ￥${Number(order.amount || 0)}</strong>
          <span>${escapeHTML(order.nickname)} · ${escapeHTML(order.phone)} · ${formatDateTime(order.created_at)}</span>
          <span>联系：${escapeHTML(order.contact || order.phone || "")}</span>
        </div>
        <button class="primary" data-approve="${order.id}">
          <i data-lucide="check-circle"></i>
          <span>确认开通</span>
        </button>
      </article>`)
    .join("");
  list.querySelectorAll("[data-approve]").forEach((button) => {
    button.addEventListener("click", () => approveOrder(button.dataset.approve));
  });
  renderIcons();
}

function renderUsers(users, plans) {
  const list = $("usersList");
  if (!users.length) {
    list.innerHTML = `<div class="empty-state small-empty"><span>暂无用户</span></div>`;
    return;
  }
  list.innerHTML = users
    .map((user) => `
      <article class="admin-item">
        <div>
          <strong>${escapeHTML(user.nickname)} · ${escapeHTML(user.phone)}</strong>
          <span>会员：${escapeHTML(user.membership_plan || "未开通")} · 到期 ${formatDate(user.membership_until)}</span>
          <span>注册：${formatDateTime(user.created_at)}</span>
        </div>
        <div class="admin-actions">
          <select data-plan-for="${user.id}">
            ${plans.map((plan) => `<option value="${escapeHTML(plan.id)}">${escapeHTML(plan.name)}</option>`).join("")}
          </select>
          <button class="secondary text-secondary" data-extend="${user.id}">延期</button>
        </div>
      </article>`)
    .join("");
  list.querySelectorAll("[data-extend]").forEach((button) => {
    button.addEventListener("click", () => extendUser(button.dataset.extend));
  });
}

async function approveOrder(orderId) {
  try {
    await fetchJSON(`/api/admin/orders/${orderId}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token() }),
    });
    showToast("已开通");
    await loadAdmin();
  } catch (error) {
    showToast(error.message);
  }
}

async function extendUser(userId) {
  const select = document.querySelector(`[data-plan-for="${userId}"]`);
  try {
    await fetchJSON(`/api/admin/users/${userId}/extend`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token(), plan_id: select.value }),
    });
    showToast("已延期");
    await loadAdmin();
  } catch (error) {
    showToast(error.message);
  }
}

async function submitCustomMatch(event) {
  event.preventDefault();
  if (!token()) {
    showToast("请输入管理码");
    return;
  }
  const payload = {
    token: token(),
    match_num: $("matchNum").value.trim(),
    league: $("matchLeague").value.trim() || "足球",
    home_team: $("homeTeam").value.trim(),
    away_team: $("awayTeam").value.trim(),
    kickoff: $("kickoff").value,
    home_odds: Number($("homeOdds").value),
    draw_odds: Number($("drawOdds").value),
    away_odds: Number($("awayOdds").value),
    handicap_line: $("handicapLine").value.trim(),
    handicap_home: $("handicapHome").value ? Number($("handicapHome").value) : null,
    handicap_draw: $("handicapDraw").value ? Number($("handicapDraw").value) : null,
    handicap_away: $("handicapAway").value ? Number($("handicapAway").value) : null,
  };
  try {
    await fetchJSON("/api/admin/matches", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    $("customMatchForm").reset();
    $("matchLeague").value = "足球";
    showToast("比赛已保存");
    await loadAdmin();
  } catch (error) {
    showToast(error.message);
  }
}

async function deleteCustomMatch(matchId) {
  try {
    await fetchJSON(`/api/admin/matches/${matchId}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token() }),
    });
    showToast("比赛已删除");
    await loadAdmin();
  } catch (error) {
    showToast(error.message);
  }
}

async function submitResult(event) {
  event.preventDefault();
  if (!token()) {
    showToast("请输入管理码");
    return;
  }
  const payload = {
    token: token(),
    match_id: $("resultMatchId").value.trim(),
    home_score: Number($("homeScore").value),
    away_score: Number($("awayScore").value),
    match_num: $("resultMatchNum").value.trim(),
    home_team: $("resultHomeTeam").value.trim(),
    away_team: $("resultAwayTeam").value.trim(),
    league: $("resultLeague").value.trim(),
  };
  if (!payload.match_id || payload.home_score < 0 || payload.away_score < 0) {
    showToast("请填写比赛ID和比分");
    return;
  }
  try {
    await fetchJSON("/api/admin/results", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    $("resultForm").reset();
    showToast("结果已记录");
    await loadResults();
  } catch (error) {
    showToast(error.message);
  }
}

async function loadResults() {
  try {
    const data = await fetchJSON("/api/results");
    const results = data.results || [];
    const list = $("resultsList");
    if (!results.length) {
      list.innerHTML = `<div class="empty-state small-empty"><span>暂无已记录的比赛结果</span></div>`;
      return;
    }
    list.innerHTML = results.slice(0, 20).map((r) => `
      <article class="admin-item">
        <div>
          <strong>${escapeHTML(r.home_team)} ${r.home_score} - ${r.away_score} ${escapeHTML(r.away_team)}</strong>
          <span>${escapeHTML(r.match_id)} · ${escapeHTML(r.league || "")} · ${escapeHTML(r.result)}</span>
          <span>${formatDateTime(r.recorded_at)}</span>
        </div>
        <button class="secondary text-secondary" data-delete-result="${r.id}">删除</button>
      </article>`).join("");
    list.querySelectorAll("[data-delete-result]").forEach((btn) => {
      btn.addEventListener("click", () => deleteResult(btn.dataset.deleteResult));
    });
  } catch (error) {
    showToast(error.message);
  }
}

async function deleteResult(resultId) {
  try {
    await fetchJSON(`/api/admin/results/${resultId}`, {
      method: "DELETE",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token() }),
    });
    showToast("结果已删除");
    await loadResults();
  } catch (error) {
    showToast(error.message);
  }
}

async function runBacktest() {
  try {
    $("backtestResult").innerHTML = `<div class="empty-state small-empty"><span>回测计算中...</span></div>`;
    const data = await fetchJSON("/api/backtest");
    if (!data.success) {
      $("backtestResult").innerHTML = `<div class="empty-state small-empty"><span>${escapeHTML(data.message)}</span></div>`;
      return;
    }
    const s = data.summary;
    const leagueRows = Object.entries(s.by_league || {}).map(([league, info]) =>
      `<tr><td>${escapeHTML(league)}</td><td>${(info.accuracy * 100).toFixed(1)}%</td><td>${info.total}</td></tr>`
    ).join("");

    const confRows = Object.entries(s.by_confidence || {}).map(([bucket, info]) =>
      `<tr><td>${escapeHTML(bucket)}</td><td>${(info.accuracy * 100).toFixed(1)}%</td><td>${info.total}</td></tr>`
    ).join("");

    const details = (data.details || []).map((d) => `
      <tr class="${d.wdl_correct ? 'backtest-correct' : 'backtest-wrong'}">
        <td>${escapeHTML(d.home_team)} vs ${escapeHTML(d.away_team)}</td>
        <td>${escapeHTML(d.predicted_label)} ${(d.predicted_prob * 100).toFixed(1)}%</td>
        <td>${escapeHTML(d.actual_score)}</td>
        <td>${d.wdl_correct ? '✓' : '✗'}</td>
      </tr>`).join("");

    $("backtestResult").innerHTML = `
      <div class="backtest-metrics">
        <div class="metric-card"><strong>${(s.wdl_accuracy * 100).toFixed(1)}%</strong><span>胜平负准确率</span></div>
        <div class="metric-card"><strong>${(s.score_accuracy * 100).toFixed(1)}%</strong><span>方向比分命中率</span></div>
        <div class="metric-card"><strong>${s.avg_brier_score.toFixed(3)}</strong><span>平均 Brier 分数</span></div>
        <div class="metric-card"><strong>${s.matched_count}</strong><span>回测比赛数</span></div>
      </div>
      <h4>按联赛</h4>
      <table class="backtest-table"><tr><th>联赛</th><th>准确率</th><th>场次</th></tr>${leagueRows || '<tr><td colspan="3">暂无数据</td></tr>'}</table>
      <h4>按置信度区间</h4>
      <table class="backtest-table"><tr><th>置信区间</th><th>准确率</th><th>场次</th></tr>${confRows || '<tr><td colspan="3">暂无数据</td></tr>'}</table>
      <h4>逐场明细</h4>
      <table class="backtest-table"><tr><th>比赛</th><th>预测</th><th>实际比分</th><th>结果</th></tr>${details || '<tr><td colspan="4">暂无数据</td></tr>'}</table>`;
  } catch (error) {
    $("backtestResult").innerHTML = `<div class="empty-state small-empty"><span>${escapeHTML(error.message)}</span></div>`;
  }
}

async function runOptimize() {
  try {
    $("backtestResult").innerHTML = `<div class="empty-state small-empty"><span>网格搜索最优权重中...</span></div>`;
    const data = await fetchJSON("/api/admin/optimize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token() }),
    });
    if (data.success) {
      $("backtestResult").innerHTML = `
        <div class="backtest-metrics">
          <div class="metric-card"><strong>${(data.optimization.accuracy * 100).toFixed(1)}%</strong><span>最优准确率</span></div>
          <div class="metric-card"><strong>${data.optimization.sample_size}</strong><span>样本数</span></div>
          <div class="metric-card"><strong>${(data.weights.poisson_base * 100).toFixed(0)}%</strong><span>基础泊松权重</span></div>
          <div class="metric-card"><strong>${(data.weights.poisson_form * 100).toFixed(0)}%</strong><span>战绩泊松权重</span></div>
          <div class="metric-card"><strong>${(data.weights.strength_diff * 100).toFixed(0)}%</strong><span>实力差权重</span></div>
        </div>
        <p>${escapeHTML(data.message)}</p>`;
    } else {
      $("backtestResult").innerHTML = `<div class="empty-state small-empty"><span>${escapeHTML(data.message)}</span></div>`;
    }
  } catch (error) {
    showToast(error.message);
  }
}

async function enableOwnerMode() {
  if (!token()) {
    showToast("请输入管理码");
    return;
  }
  try {
    await fetchJSON("/api/owner/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token() }),
    });
    localStorage.setItem("adminToken", token());
    showToast("已启用站长模式");
    window.setTimeout(() => {
      window.location.href = "/";
    }, 450);
  } catch (error) {
    showToast(error.message);
  }
}

function formatDate(value) {
  if (!value) return "未开通";
  try {
    return new Date(value).toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai" });
  } catch {
    return value;
  }
}

function formatDateTime(value) {
  if (!value) return "-";
  try {
    return new Date(value).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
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

document.addEventListener("DOMContentLoaded", () => {
  const params = new URLSearchParams(location.search);
  $("adminToken").value = params.get("token") || localStorage.getItem("adminToken") || "";
  $("loadAdmin").addEventListener("click", () => {
    localStorage.setItem("adminToken", token());
    loadAdmin();
  });
  $("ownerLogin").addEventListener("click", enableOwnerMode);
  $("customMatchForm").addEventListener("submit", submitCustomMatch);
  $("resultForm").addEventListener("submit", submitResult);
  $("runBacktest").addEventListener("click", runBacktest);
  $("runOptimize").addEventListener("click", runOptimize);
  if ($("adminToken").value) {
    loadAdmin();
    loadResults();
  }
  renderIcons();
});
