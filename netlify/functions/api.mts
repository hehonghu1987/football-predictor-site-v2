const SPORTTERY_URL = "https://webapi.sporttery.cn/gateway/uniform/football/getMatchCalculatorV1.qry";
const SHANGHAI_ZONE = "Asia/Shanghai";
const DAY_MS = 24 * 60 * 60 * 1000;

type LooseObject = Record<string, any>;

type MatchCache = {
  success: boolean;
  source: string;
  from_cache: boolean;
  fetched_at: string;
  fetched_at_epoch: number;
  matches: LooseObject[];
  count: number;
  warning?: string;
};

let matchCache: MatchCache | null = null;

function json(data: LooseObject, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
    },
  });
}

function parseFloatValue(value: any, fallback: number | null = null) {
  if (value === null || value === undefined || value === "") return fallback;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function shanghaiParts(date = new Date()) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: SHANGHAI_ZONE,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const map = Object.fromEntries(parts.map((part) => [part.type, part.value]));
  return {
    year: map.year,
    month: map.month,
    day: map.day,
    hour: map.hour,
    minute: map.minute,
    second: map.second,
  };
}

function nowShanghaiIso() {
  const part = shanghaiParts();
  return `${part.year}-${part.month}-${part.day}T${part.hour}:${part.minute}:${part.second}+08:00`;
}

function todayShanghaiStart() {
  const part = shanghaiParts();
  return new Date(`${part.year}-${part.month}-${part.day}T00:00:00+08:00`);
}

function parseMatchDate(dateValue: string, timeValue: string) {
  if (!dateValue) return null;
  const time = timeValue || "00:00:00";
  const normalizedTime = time.length === 5 ? `${time}:00` : time;
  const parsed = new Date(`${dateValue}T${normalizedTime}+08:00`);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

async function fetchWithTimeout(url: string, options: RequestInit, timeoutMs = 15000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timeout);
  }
}

async function fetchSportteryPool(poolCode: "had" | "hhad") {
  const url = new URL(SPORTTERY_URL);
  url.searchParams.set("poolCode", poolCode);
  url.searchParams.set("channel", "c");

  const response = await fetchWithTimeout(url.toString(), {
    headers: {
      "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
      Accept: "application/json, text/plain, */*",
      Referer: "https://www.lottery.gov.cn/",
      Origin: "https://www.lottery.gov.cn",
    },
  });

  if (!response.ok) {
    throw new Error(`Sporttery API ${response.status}`);
  }

  const payload = await response.json();
  if (!payload.success) {
    throw new Error(payload.errorMessage || "Sporttery API returned an error");
  }
  return payload;
}

function extractPoolOdds(row: LooseObject, poolKey: "had" | "hhad") {
  const direct = row[poolKey] || {};
  if (["h", "d", "a"].every((key) => direct[key])) {
    return {
      home: parseFloatValue(direct.h),
      draw: parseFloatValue(direct.d),
      away: parseFloatValue(direct.a),
      goal_line: direct.goalLine || direct.goalLineValue || "",
      updated_at: `${direct.updateDate || ""} ${direct.updateTime || ""}`.trim(),
    };
  }

  const wanted = poolKey === "had" ? "HAD" : "HHAD";
  for (const item of row.oddsList || []) {
    if (item.poolCode === wanted && ["h", "d", "a"].every((key) => item[key])) {
      return {
        home: parseFloatValue(item.h),
        draw: parseFloatValue(item.d),
        away: parseFloatValue(item.a),
        goal_line: item.goalLine || item.goalLineValue || "",
        updated_at: `${item.updateDate || ""} ${item.updateTime || ""}`.trim(),
      };
    }
  }
  return null;
}

async function mergeSportteryMatches(days: number) {
  const merged = new Map<string, LooseObject>();
  const today = todayShanghaiStart();
  const end = new Date(today.getTime() + (days + 1) * DAY_MS);

  for (const [poolCode, poolKey] of [
    ["had", "had"],
    ["hhad", "hhad"],
  ] as const) {
    const payload = await fetchSportteryPool(poolCode);
    for (const day of payload.value?.matchInfoList || []) {
      for (const row of day.subMatchList || []) {
        const matchId = String(row.matchId || "");
        if (!matchId) continue;

        const matchDate = row.matchDate || "";
        const matchTime = row.matchTime || "";
        const matchDt = parseMatchDate(matchDate, matchTime);
        if (matchDt && (matchDt < today || matchDt >= end)) continue;

        const existing =
          merged.get(matchId) ||
          {
            id: matchId,
            match_num: row.matchNumStr || "",
            league: row.leagueAbbName || row.leagueAllName || "足球",
            league_code: row.leagueCode || "",
            home_team: row.homeTeamAllName || row.homeTeamAbbName || "",
            away_team: row.awayTeamAllName || row.awayTeamAbbName || "",
            match_date: matchDate,
            match_time: matchTime,
            kickoff: matchDt ? matchDt.toISOString() : "",
            status: row.matchStatus || "",
            is_hot: Boolean(row.isHot),
            odds: {},
            source: "sporttery",
          };

        const odds = extractPoolOdds(row, poolKey);
        if (odds) {
          existing.odds[poolKey] = odds;
        }
        merged.set(matchId, existing);
      }
    }
  }

  return [...merged.values()].sort((a, b) => {
    const left = `${a.kickoff || ""}${a.match_num || ""}`;
    const right = `${b.kickoff || ""}${b.match_num || ""}`;
    return left.localeCompare(right);
  });
}

function fallbackMatches() {
  const kickoff = new Date(Date.now() + 8 * 60 * 60 * 1000);
  const later = (hours: number) => new Date(kickoff.getTime() + hours * 60 * 60 * 1000);
  return [
    {
      id: "demo-1",
      match_num: "示例001",
      league: "示例联赛",
      home_team: "上海海港",
      away_team: "成都蓉城",
      match_date: "",
      match_time: "",
      kickoff: kickoff.toISOString(),
      status: "Demo",
      odds: {
        had: { home: 2.08, draw: 3.25, away: 3.05, goal_line: "", updated_at: "" },
      },
      source: "demo",
    },
    {
      id: "demo-2",
      match_num: "示例002",
      league: "示例联赛",
      home_team: "阿森纳",
      away_team: "热刺",
      match_date: "",
      match_time: "",
      kickoff: later(2).toISOString(),
      status: "Demo",
      odds: {
        had: { home: 1.86, draw: 3.45, away: 3.62, goal_line: "", updated_at: "" },
        hhad: { home: 3.65, draw: 3.75, away: 1.72, goal_line: "-1", updated_at: "" },
      },
      source: "demo",
    },
    {
      id: "demo-3",
      match_num: "示例003",
      league: "示例联赛",
      home_team: "巴塞罗那",
      away_team: "塞维利亚",
      match_date: "",
      match_time: "",
      kickoff: later(4).toISOString(),
      status: "Demo",
      odds: {
        had: { home: 1.58, draw: 3.95, away: 4.85, goal_line: "", updated_at: "" },
        hhad: { home: 2.72, draw: 3.55, away: 2.12, goal_line: "-1", updated_at: "" },
      },
      source: "demo",
    },
  ];
}

async function getMatches(days = 7, refresh = false): Promise<MatchCache> {
  const fetchedAt = matchCache?.fetched_at_epoch || 0;
  const cacheFresh = Date.now() / 1000 - fetchedAt < 30 * 60;
  const cacheHasUpcoming = hasUpcomingMatches(matchCache?.matches || []);
  if (matchCache && cacheFresh && matchCache.matches?.length && cacheHasUpcoming && !refresh) {
    return { ...matchCache, from_cache: true };
  }

  try {
    const matches = await mergeSportteryMatches(days);
    if (!matches.length) {
      if (matchCache?.matches?.length && cacheHasUpcoming) {
        return { ...matchCache, from_cache: true, warning: "实时接口当前暂无可售比赛，已显示最近一次缓存。" };
      }
      const fallback = fallbackMatches();
      const payload = {
        success: true,
        source: "demo",
        from_cache: false,
        fetched_at: nowShanghaiIso(),
        fetched_at_epoch: Date.now() / 1000,
        matches: fallback,
        count: fallback.length,
        warning: "实时接口当前暂无可售比赛，已显示示例比赛用于演示。",
      };
      matchCache = payload;
      return payload;
    }
    const payload = {
      success: true,
      source: "sporttery",
      from_cache: false,
      fetched_at: nowShanghaiIso(),
      fetched_at_epoch: Date.now() / 1000,
      matches,
      count: matches.length,
    };
    matchCache = payload;
    return payload;
  } catch (error: any) {
    if (matchCache) {
      return { ...matchCache, from_cache: true, warning: `实时同步失败，已返回缓存：${error.message}` };
    }

    const matches = fallbackMatches();
    return {
      success: true,
      source: "fallback",
      from_cache: false,
      fetched_at: nowShanghaiIso(),
      fetched_at_epoch: Date.now() / 1000,
      matches,
      count: matches.length,
      warning: `实时同步失败，已返回示例：${error.message}`,
    };
  }
}

function hasUpcomingMatches(matches: LooseObject[]) {
  const now = Date.now();
  for (const match of matches) {
    if (!match.kickoff) return true;
    const timestamp = new Date(match.kickoff).getTime();
    if (Number.isNaN(timestamp) || timestamp > now) return true;
  }
  return false;
}

function impliedProbabilities(homeOdds: number, drawOdds: number, awayOdds: number) {
  const raw = {
    home: 1 / homeOdds,
    draw: 1 / drawOdds,
    away: 1 / awayOdds,
  };
  return normalize(raw);
}

function factorial(value: number) {
  let result = 1;
  for (let index = 2; index <= value; index += 1) result *= index;
  return result;
}

function poisson(k: number, lambda: number) {
  return (Math.exp(-lambda) * lambda ** k) / factorial(k);
}

function normalize(values: Record<string, number>) {
  const total = Object.values(values).reduce((sum, value) => sum + value, 0) || 1;
  return Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value / total]));
}

function clamp(value: number, low: number, high: number) {
  return Math.max(low, Math.min(high, value));
}

async function findMatch(matchId: string) {
  if (matchCache?.matches) {
    const cached = matchCache.matches.find((match) => String(match.id) === String(matchId));
    if (cached) return cached;
  }
  const data = await getMatches(14, false);
  return data.matches.find((match) => String(match.id) === String(matchId)) || null;
}

async function buildPredictionInput(payload: LooseObject) {
  const matchId = String(payload.match_id || "");
  if (matchId) {
    const match = await findMatch(matchId);
    if (match) {
      const had = match.odds?.had || {};
      return {
        home_team: match.home_team || "主队",
        away_team: match.away_team || "客队",
        league: match.league || "足球",
        match_id: String(match.id || matchId),
        match_num: match.match_num || "",
        kickoff: match.kickoff || "",
        home_odds: Number(had.home || payload.home_odds || 2),
        draw_odds: Number(had.draw || payload.draw_odds || 3.2),
        away_odds: Number(had.away || payload.away_odds || 2.8),
        handicap: match.odds?.hhad || null,
        source: match.source || "sporttery",
      };
    }
  }

  return {
    home_team: payload.home_team || "主队",
    away_team: payload.away_team || "客队",
    league: payload.league || "手动录入",
    match_id: matchId || `manual-${Date.now()}`,
    match_num: payload.match_num || "手动",
    kickoff: payload.kickoff || "",
    home_odds: Number(payload.home_odds || 2),
    draw_odds: Number(payload.draw_odds || 3.2),
    away_odds: Number(payload.away_odds || 2.8),
    handicap: null,
    source: "manual",
  };
}

function predictMatch(data: LooseObject) {
  const implied = impliedProbabilities(data.home_odds, data.draw_odds, data.away_odds);
  const drawPressure = implied.draw;
  const totalGoals = clamp(3.65 - drawPressure * 4.3, 1.8, 3.45);
  const balance = implied.home - implied.away;
  const homeShare = clamp(0.52 + balance * 0.42, 0.35, 0.72);
  const homeXg = clamp(totalGoals * homeShare, 0.35, 3.1);
  const awayXg = clamp(totalGoals * (1 - homeShare), 0.25, 2.8);

  const scores: LooseObject[] = [];
  let poissonResult = { home: 0, draw: 0, away: 0 };
  const goalBuckets = { "0-1": 0, "2-3": 0, "4+": 0 };
  let over25 = 0;
  let btts = 0;

  for (let home = 0; home < 9; home += 1) {
    for (let away = 0; away < 9; away += 1) {
      const probability = poisson(home, homeXg) * poisson(away, awayXg);
      scores.push({ score: `${home}-${away}`, probability });

      if (home > away) poissonResult.home += probability;
      else if (home === away) poissonResult.draw += probability;
      else poissonResult.away += probability;

      const goals = home + away;
      if (goals <= 1) goalBuckets["0-1"] += probability;
      else if (goals <= 3) goalBuckets["2-3"] += probability;
      else goalBuckets["4+"] += probability;

      if (goals >= 3) over25 += probability;
      if (home > 0 && away > 0) btts += probability;
    }
  }

  poissonResult = normalize(poissonResult) as typeof poissonResult;
  const finalProbs = normalize({
    home: poissonResult.home * 0.62 + implied.home * 0.38,
    draw: poissonResult.draw * 0.62 + implied.draw * 0.38,
    away: poissonResult.away * 0.62 + implied.away * 0.38,
  });

  const options = [
    { key: "home", label: "主胜", odds: data.home_odds, probability: finalProbs.home },
    { key: "draw", label: "平局", odds: data.draw_odds, probability: finalProbs.draw },
    { key: "away", label: "客胜", odds: data.away_odds, probability: finalProbs.away },
  ].map((item) => ({ ...item, ev: item.probability * item.odds - 1 }));
  options.sort((a, b) => b.ev - a.ev || b.probability - a.probability);

  const sortedProbs = Object.values(finalProbs).sort((a, b) => b - a);
  const confidence = clamp((sortedProbs[0] - sortedProbs[1]) * 1.6 + 0.42, 0.38, 0.92);
  scores.sort((a, b) => b.probability - a.probability);

  const risks = [];
  if (confidence < 0.52) risks.push("三项概率接近，分歧较大");
  if (finalProbs.draw > 0.29) risks.push("平局权重偏高");
  if (Math.abs(homeXg - awayXg) < 0.22) risks.push("预期进球差较小");
  if (!risks.length) risks.push("赔率倾向较清晰，但仍需赛前阵容确认");

  return {
    created_at: nowShanghaiIso(),
    match: {
      id: data.match_id,
      match_num: data.match_num,
      league: data.league,
      home_team: data.home_team,
      away_team: data.away_team,
      kickoff: data.kickoff,
      source: data.source,
      handicap: data.handicap,
    },
    odds: { home: data.home_odds, draw: data.draw_odds, away: data.away_odds },
    xg: { home: Number(homeXg.toFixed(2)), away: Number(awayXg.toFixed(2)), total: Number(totalGoals.toFixed(2)) },
    probabilities: Object.fromEntries(Object.entries(finalProbs).map(([key, value]) => [key, Number(value.toFixed(4))])),
    poisson_probabilities: Object.fromEntries(Object.entries(poissonResult).map(([key, value]) => [key, Number(value.toFixed(4))])),
    implied_probabilities: Object.fromEntries(Object.entries(implied).map(([key, value]) => [key, Number(value.toFixed(4))])),
    recommendation: options[0],
    options,
    scores: scores.slice(0, 5),
    goals: {
      buckets: Object.fromEntries(Object.entries(goalBuckets).map(([key, value]) => [key, Number(value.toFixed(4))])),
      over25: Number(over25.toFixed(4)),
      under25: Number((1 - over25).toFixed(4)),
      btts: Number(btts.toFixed(4)),
    },
    confidence: Number(confidence.toFixed(4)),
    risks,
  };
}

function buildMatchReport(prediction: LooseObject) {
  const match = prediction.match;
  const probs = prediction.probabilities;
  const implied = prediction.implied_probabilities;
  const poissonProbs = prediction.poisson_probabilities;
  const rec = prediction.recommendation;
  const scores = prediction.scores;
  const goals = prediction.goals;
  const xg = prediction.xg;

  const leaderGap = rec.probability - Object.values(probs).sort((a: any, b: any) => b - a)[1];
  const modelGap = poissonProbs[rec.key] - implied[rec.key];
  const scoreText = scores.slice(0, 3).map((item: LooseObject) => `${item.score}(${(item.probability * 100).toFixed(1)}%)`).join("、");
  const goalBucket = Object.entries(goals.buckets).sort((a: any, b: any) => b[1] - a[1])[0][0];

  const valueNote =
    rec.ev > 0.04
      ? "模型认为该方向存在正期望空间。"
      : rec.ev > -0.04
        ? "期望值接近盘口均衡区，适合继续观察临场赔率。"
        : "期望值为负，方向更像概率倾向而非价值投注。";

  const confidenceNote =
    leaderGap >= 0.14
      ? "三项分布有明显领先项，倾向相对清晰。"
      : leaderGap >= 0.07
        ? "领先项存在但优势不大，属于中等信心。"
        : "三项概率咬得较紧，不宜把单一方向看得过重。";

  const marketNote =
    modelGap > 0.035
      ? "泊松模型对该方向的支持高于赔率隐含概率，说明历史进球结构偏向该结果。"
      : modelGap < -0.035
        ? "赔率隐含概率比泊松模型更支持该方向，可能更多来自市场定价。"
        : "泊松模型和赔率隐含概率分歧不大。";

  const handicap = match.handicap || null;
  const hasHandicap = Boolean(handicap && handicap.home !== undefined && handicap.draw !== undefined && handicap.away !== undefined);
  const handicapNote = hasHandicap
    ? `让球盘为 ${handicap.goal_line || "0"}，让胜/让平/让负赔率分别为 ${handicap.home}/${handicap.draw}/${handicap.away}。`
    : "当前缓存中暂无让球赔率，可在临场补充盘口后重新分析。";

  return {
    created_at: nowShanghaiIso(),
    match_id: match.id,
    title: `${match.home_team} vs ${match.away_team} 赛前研报`,
    summary: `推荐：${rec.label}｜比分倾向：${scores[0]?.score || "-"}｜大2.5：${(goals.over25 * 100).toFixed(1)}%`,
    sections: [
      {
        title: "核心结论",
        body: `${match.home_team} vs ${match.away_team} 的主模型推荐为「${rec.label}」，模型概率 ${(rec.probability * 100).toFixed(1)}%，信心 ${(prediction.confidence * 100).toFixed(1)}%。${confidenceNote}${valueNote}`,
      },
      {
        title: "赔率与模型关系",
        body: `胜平负赔率对应的隐含概率为：主胜 ${(implied.home * 100).toFixed(1)}%、平局 ${(implied.draw * 100).toFixed(1)}%、客胜 ${(implied.away * 100).toFixed(1)}%。泊松模型给出的结果分布为：主胜 ${(poissonProbs.home * 100).toFixed(1)}%、平局 ${(poissonProbs.draw * 100).toFixed(1)}%、客胜 ${(poissonProbs.away * 100).toFixed(1)}%。${marketNote}`,
      },
      {
        title: "比分路径",
        body: `预期进球为 ${xg.home} - ${xg.away}，总进球均值 ${xg.total}。比分前三倾向：${scoreText}。总进球区间更偏向 ${goalBucket} 球，大 2.5 概率 ${(goals.over25 * 100).toFixed(1)}%，双方进球概率 ${(goals.btts * 100).toFixed(1)}%。`,
      },
      { title: "盘口补充", body: handicapNote },
      {
        title: "风险提示",
        body: `${prediction.risks.join("；")}。赛前应重点确认首发、轮换、天气和临场赔率变化。`,
      },
    ],
  };
}

async function readPayload(req: Request) {
  try {
    return await req.json();
  } catch {
    return {};
  }
}

export default async (req: Request, context: any) => {
  const endpoint = context.params?.endpoint;
  const url = new URL(req.url);

  try {
    if (endpoint === "health" && req.method === "GET") {
      return json({ ok: true, time: nowShanghaiIso() });
    }

    if (endpoint === "matches" && req.method === "GET") {
      const days = clamp(Number(url.searchParams.get("days") || 7), 1, 14);
      const refresh = ["1", "true", "yes"].includes(url.searchParams.get("refresh") || "");
      return json(await getMatches(days, refresh));
    }

    if (endpoint === "sync" && req.method === "POST") {
      const payload = await readPayload(req);
      const days = clamp(Number(payload.days || 7), 1, 14);
      return json(await getMatches(days, true));
    }

    if (endpoint === "predict" && req.method === "POST") {
      const payload = await readPayload(req);
      const predictionInput = await buildPredictionInput(payload);
      return json({ success: true, prediction: predictMatch(predictionInput) });
    }

    if (endpoint === "report" && req.method === "POST") {
      const payload = await readPayload(req);
      const prediction = payload.prediction || predictMatch(await buildPredictionInput(payload));
      return json({ success: true, report: buildMatchReport(prediction), prediction });
    }

    if (endpoint === "history" && req.method === "GET") {
      return json({ success: true, history: [] });
    }

    return json({ success: false, message: "Not found" }, 404);
  } catch (error: any) {
    return json({ success: false, message: error.message || "请求失败" }, 400);
  }
};

export const config = {
  path: "/api/:endpoint",
};
