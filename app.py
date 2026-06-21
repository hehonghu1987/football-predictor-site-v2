from __future__ import annotations

import json
import math
import hashlib
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from flask import Flask, jsonify, render_template, request, session


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
CACHE_FILE = DATA_DIR / "matches_cache.json"
HISTORY_FILE = DATA_DIR / "prediction_history.json"
DB_FILE = DATA_DIR / "members.db"
SECRET_FILE = DATA_DIR / "secret_key.txt"
ADMIN_TOKEN_FILE = DATA_DIR / "admin_token.txt"
SHANGHAI = ZoneInfo("Asia/Shanghai")

SPORTTERY_URL = "https://webapi.sporttery.cn/gateway/uniform/football/getMatchCalculatorV1.qry"
SPORTTERY_NOTICE_LIST_URL = "https://www.sporttery.cn/ctzc/zcgg/"
FREE_DAILY_LIMIT = 3
GUEST_DAILY_LIMIT = 1
OWNER_DAILY_LIMIT = 9999
OWNER_MEMBERSHIP_UNTIL = "2099-12-31T23:59:59+08:00"

PLANS = {
    "monthly": {
        "id": "monthly",
        "name": "月度会员",
        "price": 49,
        "days": 31,
        "daily_limit": 50,
        "badge": "适合试运营",
        "features": ["每天 50 篇分析文案", "复制完整研报", "保存预测历史"],
    },
    "pro": {
        "id": "pro",
        "name": "专业会员",
        "price": 99,
        "days": 31,
        "daily_limit": 200,
        "badge": "推荐",
        "features": ["每天 200 篇分析文案", "适合自媒体批量选题", "优先解锁后续高级模型"],
    },
    "yearly": {
        "id": "yearly",
        "name": "年度会员",
        "price": 399,
        "days": 366,
        "daily_limit": 200,
        "badge": "性价比",
        "features": ["年度权限", "每天 200 篇分析文案", "后续 App 会员权益继承"],
    },
}

TEAM_STATS_CACHE = DATA_DIR / "team_stats_cache.json"
MODEL_CONFIG_FILE = DATA_DIR / "model_config.json"
TEAM_STATS_CACHE_TTL = 6 * 3600  # 6 小时
DEFAULT_MODEL_CONFIG = {
    "weights": {
        "poisson_base": 0.42,       # 基础泊松模型权重
        "poisson_form": 0.28,       # 战绩加权泊松权重
        "strength_diff": 0.30,      # 实力差回归权重
    },
    "lambda_calibration": {
        "form_matches": 5,          # 战绩参考近 N 场
        "form_weight_decay": 0.85,  # 战绩衰减系数
        "h2h_matches": 3,           # 交锋参考近 N 场
    },
    "quality_bonus": {
        "has_form": 0.15,
        "has_h2h": 0.08,
        "has_standings": 0.10,
        "has_handicap": 0.04,
    },
}

FOOTBALL_API_BASE = "https://api.football-data.org/v4"
FOOTBALL_API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY", "")


app = Flask(__name__)


class NoticeLinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.current_href = ""
        self.current_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href") or ""
        self.current_href = href
        self.current_text = []

    def handle_data(self, data: str) -> None:
        if self.current_href:
            self.current_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() != "a" or not self.current_href:
            return
        text = normalize_text("".join(self.current_text))
        if text:
            self.links.append((self.current_href, text))
        self.current_href = ""
        self.current_text = []


class NoticeTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self.current_table: list[list[str]] | None = None
        self.current_row: list[str] | None = None
        self.current_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_name = tag.lower()
        if tag_name == "table":
            self.current_table = []
        elif tag_name == "tr" and self.current_table is not None:
            self.current_row = []
        elif tag_name in {"td", "th"} and self.current_row is not None:
            self.current_cell = []

    def handle_data(self, data: str) -> None:
        if self.current_cell is not None:
            self.current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_name = tag.lower()
        if tag_name in {"td", "th"} and self.current_cell is not None and self.current_row is not None:
            self.current_row.append(normalize_text("".join(self.current_cell)))
            self.current_cell = None
        elif tag_name == "tr" and self.current_row is not None and self.current_table is not None:
            if any(cell for cell in self.current_row):
                self.current_table.append(self.current_row)
            self.current_row = None
        elif tag_name == "table" and self.current_table is not None:
            if self.current_table:
                self.tables.append(self.current_table)
            self.current_table = None


def load_or_create_text(path: Path, value_factory: Any) -> str:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    value = value_factory()
    path.write_text(value, encoding="utf-8")
    return value


app.secret_key = os.environ.get(
    "FOOTBALL_APP_SECRET",
    load_or_create_text(SECRET_FILE, lambda: secrets.token_urlsafe(48)),
)


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI)


def ensure_data_dir() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default
    return default


def write_json(path: Path, data: Any) -> None:
    ensure_data_dir()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def db() -> sqlite3.Connection:
    ensure_data_dir()
    connection = sqlite3.connect(DB_FILE)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with db() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone TEXT NOT NULL UNIQUE,
                nickname TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                membership_plan TEXT,
                membership_until TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS usage_daily (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                guest_id TEXT,
                usage_date TEXT NOT NULL,
                kind TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                UNIQUE(user_id, usage_date, kind),
                UNIQUE(guest_id, usage_date, kind)
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan_id TEXT NOT NULL,
                plan_name TEXT NOT NULL,
                amount INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                contact TEXT,
                note TEXT,
                created_at TEXT NOT NULL,
                paid_at TEXT,
                approved_at TEXT
            );

            CREATE TABLE IF NOT EXISTS custom_matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_num TEXT,
                league TEXT NOT NULL,
                home_team TEXT NOT NULL,
                away_team TEXT NOT NULL,
                match_date TEXT,
                match_time TEXT,
                kickoff TEXT,
                home_odds REAL NOT NULL,
                draw_odds REAL NOT NULL,
                away_odds REAL NOT NULL,
                handicap_line TEXT,
                handicap_home REAL,
                handicap_draw REAL,
                handicap_away REAL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS match_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                match_id TEXT NOT NULL UNIQUE,
                match_num TEXT,
                home_team TEXT,
                away_team TEXT,
                home_score INTEGER NOT NULL,
                away_score INTEGER NOT NULL,
                result TEXT NOT NULL,
                league TEXT,
                recorded_at TEXT NOT NULL
            );
            """
        )


def admin_token() -> str:
    return load_or_create_text(ADMIN_TOKEN_FILE, lambda: secrets.token_urlsafe(18))


def today_key() -> str:
    return now_shanghai().strftime("%Y-%m-%d")


def hash_password(password: str, salt: str | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120000)
    return digest.hex(), salt


def verify_password(password: str, stored_hash: str, salt: str) -> bool:
    candidate, _ = hash_password(password, salt)
    return secrets.compare_digest(candidate, stored_hash)


def current_guest_id() -> str:
    guest_id = session.get("guest_id")
    if not guest_id:
        guest_id = secrets.token_urlsafe(18)
        session["guest_id"] = guest_id
    return str(guest_id)


def is_owner_session() -> bool:
    return bool(session.get("owner_mode"))


def current_user() -> sqlite3.Row | None:
    user_id = session.get("user_id")
    if not user_id:
        return None
    with db() as connection:
        return connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def is_membership_active(user: sqlite3.Row | None) -> bool:
    if not user or not user["membership_until"]:
        return False
    try:
        return datetime.fromisoformat(user["membership_until"]) > now_shanghai()
    except ValueError:
        return False


def plan_for_user(user: sqlite3.Row | None) -> dict[str, Any] | None:
    if not user or not user["membership_plan"]:
        return None
    return PLANS.get(user["membership_plan"])


def user_daily_limit(user: sqlite3.Row | None) -> int:
    if is_owner_session():
        return OWNER_DAILY_LIMIT
    if not user:
        return GUEST_DAILY_LIMIT
    if is_membership_active(user):
        plan = plan_for_user(user)
        return int((plan or {}).get("daily_limit") or 50)
    return FREE_DAILY_LIMIT


def usage_count(user: sqlite3.Row | None, kind: str = "report") -> int:
    if is_owner_session():
        return 0
    usage_date = today_key()
    with db() as connection:
        if user:
            row = connection.execute(
                "SELECT count FROM usage_daily WHERE user_id = ? AND usage_date = ? AND kind = ?",
                (user["id"], usage_date, kind),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT count FROM usage_daily WHERE guest_id = ? AND usage_date = ? AND kind = ?",
                (current_guest_id(), usage_date, kind),
            ).fetchone()
    return int(row["count"]) if row else 0


def increment_usage(user: sqlite3.Row | None, kind: str = "report") -> None:
    if is_owner_session():
        return
    usage_date = today_key()
    with db() as connection:
        if user:
            connection.execute(
                """
                INSERT INTO usage_daily (user_id, usage_date, kind, count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(user_id, usage_date, kind)
                DO UPDATE SET count = count + 1
                """,
                (user["id"], usage_date, kind),
            )
        else:
            connection.execute(
                """
                INSERT INTO usage_daily (guest_id, usage_date, kind, count)
                VALUES (?, ?, ?, 1)
                ON CONFLICT(guest_id, usage_date, kind)
                DO UPDATE SET count = count + 1
                """,
                (current_guest_id(), usage_date, kind),
            )


def serialize_user(user: sqlite3.Row | None) -> dict[str, Any] | None:
    if not user:
        return None
    active = is_membership_active(user)
    plan = plan_for_user(user)
    return {
        "id": user["id"],
        "phone": user["phone"],
        "nickname": user["nickname"],
        "membership_plan": user["membership_plan"],
        "membership_name": plan["name"] if plan else "",
        "membership_until": user["membership_until"],
        "membership_active": active,
    }


def membership_snapshot() -> dict[str, Any]:
    if is_owner_session():
        return {
            "user": {
                "id": "owner",
                "phone": "",
                "nickname": "站长",
                "membership_plan": "owner",
                "membership_name": "站长永久会员",
                "membership_until": OWNER_MEMBERSHIP_UNTIL,
                "membership_active": True,
                "is_owner": True,
            },
            "usage": {
                "used": 0,
                "limit": OWNER_DAILY_LIMIT,
                "remaining": OWNER_DAILY_LIMIT,
                "date": today_key(),
            },
            "guest": False,
            "plans": list(PLANS.values()),
        }
    user = current_user()
    used = usage_count(user)
    limit = user_daily_limit(user)
    return {
        "user": serialize_user(user),
        "usage": {
            "used": used,
            "limit": limit,
            "remaining": max(0, limit - used),
            "date": today_key(),
        },
        "guest": user is None,
        "plans": list(PLANS.values()),
    }


def require_report_quota() -> tuple[bool, dict[str, Any] | None]:
    if is_owner_session():
        return True, None
    user = current_user()
    if is_membership_active(user):
        return True, None
    used = usage_count(user)
    limit = user_daily_limit(user)
    if used >= limit:
        return False, {
            "success": False,
            "code": "LIMIT_REACHED",
            "message": "免费次数已用完，开通会员后继续生成。",
            "membership": membership_snapshot(),
        }
    return True, None


def parse_float(value: Any, fallback: float | None = None) -> float | None:
    try:
        if value in (None, ""):
            return fallback
        return float(value)
    except (TypeError, ValueError):
        return fallback


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def parse_match_dt(date_value: str, time_value: str) -> datetime | None:
    if not date_value:
        return None
    try:
        raw = f"{date_value} {time_value or '00:00:00'}"
        return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=SHANGHAI)
    except ValueError:
        try:
            raw = f"{date_value} {time_value or '00:00'}"
            return datetime.strptime(raw, "%Y-%m-%d %H:%M").replace(tzinfo=SHANGHAI)
        except ValueError:
            return None


# ── 球队战绩数据模块 ────────────────────────────────────────────

def load_model_config() -> dict[str, Any]:
    return read_json(MODEL_CONFIG_FILE, DEFAULT_MODEL_CONFIG)


def save_model_config(config: dict[str, Any]) -> None:
    write_json(MODEL_CONFIG_FILE, config)


def load_team_stats_cache() -> dict[str, Any]:
    return read_json(TEAM_STATS_CACHE, {})


def save_team_stats_cache(cache: dict[str, Any]) -> None:
    write_json(TEAM_STATS_CACHE, cache)


def team_cache_key(team_name: str, league: str) -> str:
    return f"{league}::{team_name}"


def cached_team_stats(team_name: str, league: str) -> dict[str, Any] | None:
    cache = load_team_stats_cache()
    key = team_cache_key(team_name, league)
    entry = cache.get(key)
    if not entry:
        return None
    if time.time() - float(entry.get("fetched_at", 0)) > TEAM_STATS_CACHE_TTL:
        return None
    return entry.get("data")


def set_cached_team_stats(team_name: str, league: str, data: dict[str, Any]) -> None:
    cache = load_team_stats_cache()
    key = team_cache_key(team_name, league)
    cache[key] = {"data": data, "fetched_at": time.time()}
    save_team_stats_cache(cache)


def _football_api_headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if FOOTBALL_API_KEY:
        headers["X-Auth-Token"] = FOOTBALL_API_KEY
    return headers


def fetch_team_form(team_name: str, league: str = "") -> dict[str, Any]:
    """获取球队近期战绩。先用缓存，缓存未命中时尝试 football-data.org API，
    失败则基于球队名称做本地估算，返回场均进球/失球等统计。"""
    cached = cached_team_stats(team_name, league or "general")
    if cached and cached.get("form"):
        return cached

    # 尝试远程 API
    stats = _try_fetch_team_stats_api(team_name, league)

    # 回退到估算模式
    if not stats:
        stats = _estimate_team_stats(team_name)

    set_cached_team_stats(team_name, league or "general", stats)
    return stats


def _try_fetch_team_stats_api(team_name: str, league: str) -> dict[str, Any] | None:
    """尝试从 football-data.org 获取球队数据"""
    if not FOOTBALL_API_KEY:
        return None
    try:
        # 搜索球队
        search_url = f"{FOOTBALL_API_BASE}/teams"
        resp = requests.get(search_url, headers=_football_api_headers(), timeout=10)
        resp.raise_for_status()
        teams_data = resp.json()
        team_id = None
        for team in teams_data.get("teams", []):
            if team_name.lower() in team.get("name", "").lower():
                team_id = team.get("id")
                break
        if not team_id:
            return None

        # 获取近期比赛
        matches_url = f"{FOOTBALL_API_BASE}/teams/{team_id}/matches"
        params = {"limit": 10, "status": "FINISHED"}
        resp = requests.get(matches_url, headers=_football_api_headers(), params=params, timeout=10)
        resp.raise_for_status()
        matches_data = resp.json()

        return _parse_team_matches(matches_data.get("matches", []), team_name, team_id)
    except Exception:
        return None


def _parse_team_matches(matches: list[dict[str, Any]], team_name: str, team_id: int) -> dict[str, Any]:
    """解析比赛列表为战绩统计"""
    recent: list[dict[str, Any]] = []
    goals_for = []
    goals_against = []
    results = {"home_wins": 0, "home_draws": 0, "home_losses": 0,
               "away_wins": 0, "away_draws": 0, "away_losses": 0,
               "wins": 0, "draws": 0, "losses": 0}
    home_matches = 0
    away_matches = 0

    for match in matches:
        home = match.get("homeTeam", {}).get("name", "")
        away = match.get("awayTeam", {}).get("name", "")
        score = match.get("score", {}).get("fullTime", {})
        home_goals = score.get("home")
        away_goals = score.get("away")
        if home_goals is None or away_goals is None:
            continue

        is_home = team_name.lower() in home.lower()
        is_away = team_name.lower() in away.lower()
        if not is_home and not is_away:
            continue

        gf = home_goals if is_home else away_goals
        ga = away_goals if is_home else home_goals
        goals_for.append(gf)
        goals_against.append(ga)
        recent.append({"opponent": away if is_home else home, "gf": gf, "ga": ga,
                       "is_home": is_home, "date": match.get("utcDate", "")})

        if gf > ga:
            results["wins"] += 1
        elif gf == ga:
            results["draws"] += 1
        else:
            results["losses"] += 1

        if is_home:
            home_matches += 1
            if gf > ga: results["home_wins"] += 1
            elif gf == ga: results["home_draws"] += 1
            else: results["home_losses"] += 1
        else:
            away_matches += 1
            if gf > ga: results["away_wins"] += 1
            elif gf == ga: results["away_draws"] += 1
            else: results["away_losses"] += 1

    total = len(goals_for) or 1
    home_total = home_matches or 1
    away_total = away_matches or 1

    return {
        "team": team_name,
        "team_id": team_id,
        "form": {
            "matches_played": total,
            "goals_for_avg": round(sum(goals_for) / total, 2),
            "goals_against_avg": round(sum(goals_against) / total, 2),
            "goals_for_home_avg": round(sum(
                g for i, g in enumerate(goals_for) if recent[i]["is_home"]
            ) / home_total, 2) if home_matches else round(sum(goals_for) / total, 2),
            "goals_against_home_avg": round(sum(
                g for i, g in enumerate(goals_against) if recent[i]["is_home"]
            ) / home_total, 2) if home_matches else round(sum(goals_against) / total, 2),
            "goals_for_away_avg": round(sum(
                g for i, g in enumerate(goals_for) if not recent[i]["is_home"]
            ) / away_total, 2) if away_matches else round(sum(goals_for) / total, 2),
            "goals_against_away_avg": round(sum(
                g for i, g in enumerate(goals_against) if not recent[i]["is_home"]
            ) / away_total, 2) if away_matches else round(sum(goals_against) / total, 2),
        },
        "results": results,
        "recent": recent[:8],
        "source": "api",
    }


def _estimate_team_stats(team_name: str) -> dict[str, Any]:
    """基于球队名称的保守估算。知名球队使用预设数据，其他使用联赛均值。"""
    known_teams: dict[str, dict[str, Any]] = {
        # 俱乐部
        "曼城": {"gf": 2.4, "ga": 0.9, "strength": 92},
        "阿森纳": {"gf": 2.1, "ga": 0.9, "strength": 87},
        "利物浦": {"gf": 2.2, "ga": 1.0, "strength": 88},
        "切尔西": {"gf": 1.8, "ga": 1.3, "strength": 80},
        "热刺": {"gf": 1.9, "ga": 1.4, "strength": 78},
        "曼联": {"gf": 1.6, "ga": 1.3, "strength": 75},
        "纽卡斯尔": {"gf": 1.7, "ga": 1.2, "strength": 77},
        "巴塞罗那": {"gf": 2.2, "ga": 1.0, "strength": 86},
        "皇家马德里": {"gf": 2.3, "ga": 0.9, "strength": 90},
        "马德里竞技": {"gf": 1.9, "ga": 0.9, "strength": 83},
        "塞维利亚": {"gf": 1.3, "ga": 1.5, "strength": 68},
        "拜仁慕尼黑": {"gf": 2.5, "ga": 1.0, "strength": 88},
        "多特蒙德": {"gf": 2.0, "ga": 1.3, "strength": 80},
        "巴黎圣日耳曼": {"gf": 2.3, "ga": 1.0, "strength": 85},
        "国际米兰": {"gf": 2.0, "ga": 0.8, "strength": 84},
        "AC米兰": {"gf": 1.8, "ga": 1.2, "strength": 79},
        "尤文图斯": {"gf": 1.6, "ga": 0.9, "strength": 78},
        "上海海港": {"gf": 2.1, "ga": 1.1, "strength": 72},
        "成都蓉城": {"gf": 1.6, "ga": 1.2, "strength": 65},
        "北京国安": {"gf": 1.7, "ga": 1.2, "strength": 68},
        "山东泰山": {"gf": 1.8, "ga": 1.1, "strength": 70},
        # 国家队
        "阿根廷": {"gf": 2.0, "ga": 0.8, "strength": 91},
        "法国": {"gf": 2.2, "ga": 0.9, "strength": 90},
        "巴西": {"gf": 2.1, "ga": 0.8, "strength": 89},
        "英格兰": {"gf": 2.0, "ga": 0.9, "strength": 87},
        "西班牙": {"gf": 2.1, "ga": 0.8, "strength": 88},
        "德国": {"gf": 2.0, "ga": 1.0, "strength": 86},
        "葡萄牙": {"gf": 2.0, "ga": 0.9, "strength": 85},
        "荷兰": {"gf": 1.9, "ga": 1.0, "strength": 84},
        "意大利": {"gf": 1.7, "ga": 0.8, "strength": 83},
        "比利时": {"gf": 1.8, "ga": 1.0, "strength": 81},
        "克罗地亚": {"gf": 1.6, "ga": 1.0, "strength": 78},
        "乌拉圭": {"gf": 1.5, "ga": 1.0, "strength": 76},
        "日本": {"gf": 1.6, "ga": 1.1, "strength": 75},
        "韩国": {"gf": 1.4, "ga": 1.1, "strength": 72},
        "伊朗": {"gf": 1.3, "ga": 1.2, "strength": 70},
        "沙特": {"gf": 1.2, "ga": 1.5, "strength": 62},
        "澳大利亚": {"gf": 1.4, "ga": 1.3, "strength": 69},
        "塞内加尔": {"gf": 1.4, "ga": 1.2, "strength": 73},
        "摩洛哥": {"gf": 1.3, "ga": 1.1, "strength": 71},
        "突尼斯": {"gf": 1.1, "ga": 1.3, "strength": 64},
        "埃及": {"gf": 1.3, "ga": 1.2, "strength": 67},
        "尼日利亚": {"gf": 1.3, "ga": 1.3, "strength": 66},
        "科特迪瓦": {"gf": 1.3, "ga": 1.4, "strength": 65},
        "瑞典": {"gf": 1.5, "ga": 1.2, "strength": 68},
        "丹麦": {"gf": 1.5, "ga": 1.1, "strength": 72},
        "瑞士": {"gf": 1.4, "ga": 1.1, "strength": 70},
        "墨西哥": {"gf": 1.4, "ga": 1.2, "strength": 71},
        "美国": {"gf": 1.4, "ga": 1.3, "strength": 69},
        "加拿大": {"gf": 1.2, "ga": 1.4, "strength": 62},
        "波兰": {"gf": 1.4, "ga": 1.3, "strength": 68},
        "奥地利": {"gf": 1.5, "ga": 1.2, "strength": 70},
        "挪威": {"gf": 1.6, "ga": 1.3, "strength": 67},
        "苏格兰": {"gf": 1.3, "ga": 1.4, "strength": 65},
        "希腊": {"gf": 1.2, "ga": 1.3, "strength": 63},
        "哥伦比亚": {"gf": 1.4, "ga": 1.1, "strength": 73},
        "智利": {"gf": 1.3, "ga": 1.3, "strength": 68},
        "秘鲁": {"gf": 1.2, "ga": 1.4, "strength": 64},
        "厄瓜多尔": {"gf": 1.3, "ga": 1.3, "strength": 66},
        "哥斯达黎加": {"gf": 1.1, "ga": 1.5, "strength": 60},
        "新西兰": {"gf": 1.0, "ga": 1.6, "strength": 55},
        "中国": {"gf": 1.2, "ga": 1.5, "strength": 58},
        "卡塔尔": {"gf": 1.1, "ga": 1.6, "strength": 54},
    }

    best_match = None
    best_score = 0
    for name, data in known_teams.items():
        # 精确包含匹配
        if name in team_name or team_name in name:
            score = 0.9
        else:
            # 模糊匹配：计算字符重叠度
            common = len(set(name) & set(team_name))
            total = len(set(name) | set(team_name))
            score = common / max(total, 1) if total > 0 else 0
        if score > best_score:
            best_score = score
            best_match = data

    if best_match and best_score > 0.25:
        base = best_match
    else:
        base = {"gf": 1.4, "ga": 1.4, "strength": 65}

    return {
        "team": team_name,
        "form": {
            "matches_played": 5,
            "goals_for_avg": base["gf"],
            "goals_against_avg": base["ga"],
            "goals_for_home_avg": base["gf"] * 1.12,
            "goals_against_home_avg": base["ga"] * 0.88,
            "goals_for_away_avg": base["gf"] * 0.85,
            "goals_against_away_avg": base["ga"] * 1.15,
        },
        "strength": base["strength"],
        "results": {"wins": 2, "draws": 2, "losses": 1,
                     "home_wins": 1, "home_draws": 1, "home_losses": 0,
                     "away_wins": 1, "away_draws": 1, "away_losses": 1},
        "recent": [],
        "source": "estimated",
    }


def fetch_h2h(home_team: str, away_team: str) -> dict[str, Any] | None:
    """获取两队历史交锋记录。"""
    try:
        if not FOOTBALL_API_KEY:
            return _estimate_h2h(home_team, away_team)

        resp = requests.get(
            f"{FOOTBALL_API_BASE}/matches",
            headers=_football_api_headers(),
            params={"status": "FINISHED", "limit": 5},
            timeout=10,
        )
        resp.raise_for_status()
        # 由于 API 限制，先回退到估算
        return _estimate_h2h(home_team, away_team)
    except Exception:
        return _estimate_h2h(home_team, away_team)


def _estimate_h2h(home_team: str, away_team: str) -> dict[str, Any] | None:
    """基于球队实力估算交锋预期"""
    home_stats = _estimate_team_stats(home_team)
    away_stats = _estimate_team_stats(away_team)

    h_strength = home_stats.get("strength", 65)
    a_strength = away_stats.get("strength", 65)
    diff = (h_strength - a_strength) / 100

    home_avg = home_stats["form"]["goals_for_avg"]
    away_avg = away_stats["form"]["goals_for_avg"]
    expected_home = round(home_avg * (1 + diff * 0.4), 2)
    expected_away = round(away_avg * (1 - diff * 0.3), 2)

    return {
        "home_team": home_team,
        "away_team": away_team,
        "matches_count": 0,
        "source": "estimated",
        "expected_home_goals": expected_home,
        "expected_away_goals": expected_away,
        "strength_diff": diff,
    }


def fetch_standings(league: str) -> dict[str, Any] | None:
    """获取联赛积分榜。"""
    try:
        if not FOOTBALL_API_KEY:
            return None
        resp = requests.get(
            f"{FOOTBALL_API_BASE}/competitions",
            headers=_football_api_headers(),
            timeout=10,
        )
        resp.raise_for_status()
        return None  # 实际需要先搜索 competition id，暂回退
    except Exception:
        return None


def get_team_context(home_team: str, away_team: str, league: str) -> dict[str, Any]:
    """一站式获取两队的所有可用数据上下文"""
    home_form = fetch_team_form(home_team, league)
    away_form = fetch_team_form(away_team, league)
    h2h = fetch_h2h(home_team, away_team)
    standings = fetch_standings(league)

    has_form = home_form.get("source") == "api" and away_form.get("source") == "api"
    has_h2h = h2h is not None
    has_standings = standings is not None

    return {
        "home_form": home_form,
        "away_form": away_form,
        "h2h": h2h,
        "standings": standings,
        "has_form": has_form,
        "has_h2h": has_h2h,
        "has_standings": has_standings,
    }


def sporttery_headers() -> dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.sporttery.cn/",
        "Origin": "https://www.sporttery.cn",
    }


def fetch_sporttery_pool(pool_code: str) -> dict[str, Any]:
    response = requests.get(
        SPORTTERY_URL,
        params={"poolCode": pool_code, "channel": "c"},
        headers=sporttery_headers(),
        timeout=15,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("success"):
        raise RuntimeError(payload.get("errorMessage") or "Sporttery API returned an error")
    return payload


def latest_sporttery_notice_url() -> str | None:
    response = requests.get(SPORTTERY_NOTICE_LIST_URL, headers=sporttery_headers(), timeout=15)
    response.raise_for_status()
    parser = NoticeLinkParser()
    parser.feed(response.text)
    for href, title in parser.links:
        if "关于下发足球彩票" in title and "奖期竞猜场次安排" in title:
            return urljoin(SPORTTERY_NOTICE_LIST_URL, href)
    return None


def parse_notice_date(value: str) -> datetime | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=SHANGHAI)
    except ValueError:
        return None


def notice_row_to_match(
    row: list[str],
    period: str,
    league: str,
    notice_url: str,
    today: datetime,
    end: datetime,
) -> dict[str, Any] | None:
    if len(row) >= 6:
        period, league, seq, home_team, away_team, match_date = row[:6]
    elif len(row) >= 4:
        seq, home_team, away_team, match_date = row[:4]
    else:
        return None

    if not period or not league or not seq.isdigit():
        return None
    match_day = parse_notice_date(match_date)
    if not match_day or match_day < today or match_day >= end:
        return None
    if not home_team or not away_team or home_team == "待定" or away_team == "待定":
        return None

    period_code = re.sub(r"\D+", "", period) or "notice"
    return {
        "id": f"notice-{period_code}-{int(seq):02d}",
        "match_num": f"{period}-{int(seq):02d}",
        "league": league,
        "league_code": "NOTICE",
        "home_team": home_team,
        "away_team": away_team,
        "match_date": match_date,
        "match_time": "",
        "kickoff": "",
        "status": "Notice",
        "is_hot": False,
        "odds": {},
        "source": "sporttery_notice",
        "notice_url": notice_url,
    }


def parse_sporttery_notice_matches(html: str, notice_url: str, days: int) -> list[dict[str, Any]]:
    parser = NoticeTableParser()
    parser.feed(html)
    today = now_shanghai().replace(hour=0, minute=0, second=0, microsecond=0)
    end = today + timedelta(days=days + 1)
    matches: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    for table in parser.tables:
        if not table:
            continue
        header = "".join(table[0])
        if not all(key in header for key in ("期号", "赛制", "序号", "主队", "客队", "比赛日期")):
            continue
        period = ""
        league = ""
        for row in table[1:]:
            if len(row) >= 6:
                period, league = row[0], row[1]
            match = notice_row_to_match(row, period, league, notice_url, today, end)
            if not match:
                continue
            key = (match["match_date"], match["home_team"], match["away_team"])
            if key in seen:
                continue
            seen.add(key)
            matches.append(match)

    matches.sort(key=lambda item: (item.get("match_date") or "", item.get("match_num") or ""))
    return matches


def fetch_sporttery_notice_matches(days: int) -> tuple[list[dict[str, Any]], str | None]:
    notice_url = latest_sporttery_notice_url()
    if not notice_url:
        return [], None
    response = requests.get(notice_url, headers=sporttery_headers(), timeout=20)
    response.raise_for_status()
    return parse_sporttery_notice_matches(response.text, notice_url, days), notice_url


def extract_pool_odds(row: dict[str, Any], pool_key: str) -> dict[str, Any] | None:
    direct = row.get(pool_key) or {}
    if all(direct.get(k) for k in ("h", "d", "a")):
        return {
            "home": parse_float(direct.get("h")),
            "draw": parse_float(direct.get("d")),
            "away": parse_float(direct.get("a")),
            "goal_line": direct.get("goalLine") or direct.get("goalLineValue") or "",
            "updated_at": f"{direct.get('updateDate', '')} {direct.get('updateTime', '')}".strip(),
        }

    wanted = "HAD" if pool_key == "had" else "HHAD"
    for item in row.get("oddsList") or []:
        if item.get("poolCode") == wanted and all(item.get(k) for k in ("h", "d", "a")):
            return {
                "home": parse_float(item.get("h")),
                "draw": parse_float(item.get("d")),
                "away": parse_float(item.get("a")),
                "goal_line": item.get("goalLine") or item.get("goalLineValue") or "",
                "updated_at": f"{item.get('updateDate', '')} {item.get('updateTime', '')}".strip(),
            }
    return None


def merge_sporttery_matches(days: int) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for pool_code, pool_key in (("had", "had"), ("hhad", "hhad")):
        payload = fetch_sporttery_pool(pool_code)
        for day in payload.get("value", {}).get("matchInfoList", []):
            for row in day.get("subMatchList", []):
                match_id = str(row.get("matchId") or "")
                if not match_id:
                    continue

                match_dt = parse_match_dt(row.get("matchDate", ""), row.get("matchTime", ""))
                if match_dt:
                    today = now_shanghai().replace(hour=0, minute=0, second=0, microsecond=0)
                    end = today + timedelta(days=days + 1)
                    if match_dt < today or match_dt >= end:
                        continue

                existing = merged.setdefault(
                    match_id,
                    {
                        "id": match_id,
                        "match_num": row.get("matchNumStr") or "",
                        "league": row.get("leagueAbbName") or row.get("leagueAllName") or "足球",
                        "league_code": row.get("leagueCode") or "",
                        "home_team": row.get("homeTeamAllName") or row.get("homeTeamAbbName") or "",
                        "away_team": row.get("awayTeamAllName") or row.get("awayTeamAbbName") or "",
                        "match_date": row.get("matchDate") or "",
                        "match_time": row.get("matchTime") or "",
                        "kickoff": match_dt.isoformat() if match_dt else "",
                        "status": row.get("matchStatus") or "",
                        "is_hot": bool(row.get("isHot")),
                        "odds": {},
                        "source": "sporttery",
                    },
                )
                odds = extract_pool_odds(row, pool_key)
                if odds:
                    existing["odds"][pool_key] = odds

    matches = list(merged.values())
    matches.sort(key=lambda item: (item.get("kickoff") or "", item.get("match_num") or ""))
    return matches


def custom_matches(days: int = 14) -> list[dict[str, Any]]:
    now = now_shanghai()
    end = now + timedelta(days=days + 1)
    rows: list[sqlite3.Row]
    with db() as connection:
        rows = connection.execute(
            """
            SELECT * FROM custom_matches
            WHERE status = 'active'
            ORDER BY COALESCE(kickoff, created_at), id
            """
        ).fetchall()

    matches: list[dict[str, Any]] = []
    for row in rows:
        kickoff = row["kickoff"] or ""
        if kickoff:
            try:
                kickoff_dt = datetime.fromisoformat(kickoff)
                if kickoff_dt < now - timedelta(hours=4) or kickoff_dt > end:
                    continue
            except ValueError:
                pass
        hhad = None
        if row["handicap_home"] and row["handicap_draw"] and row["handicap_away"]:
            hhad = {
                "home": row["handicap_home"],
                "draw": row["handicap_draw"],
                "away": row["handicap_away"],
                "goal_line": row["handicap_line"] or "",
                "updated_at": row["created_at"],
            }

        odds = {
            "had": {
                "home": row["home_odds"],
                "draw": row["draw_odds"],
                "away": row["away_odds"],
                "goal_line": "",
                "updated_at": row["created_at"],
            }
        }
        if hhad:
            odds["hhad"] = hhad

        matches.append(
            {
                "id": f"custom-{row['id']}",
                "match_num": row["match_num"] or f"自录{row['id']:03d}",
                "league": row["league"],
                "league_code": "CUSTOM",
                "home_team": row["home_team"],
                "away_team": row["away_team"],
                "match_date": row["match_date"] or "",
                "match_time": row["match_time"] or "",
                "kickoff": kickoff,
                "status": "Manual",
                "is_hot": False,
                "odds": odds,
                "source": "manual_admin",
            }
        )
    return matches


def merge_unique_matches(primary: list[dict[str, Any]], extras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen = {str(item.get("id")) for item in primary}
    merged = [*primary]
    for item in extras:
        if str(item.get("id")) not in seen:
            merged.append(item)
    merged.sort(key=lambda item: (item.get("kickoff") or "", item.get("match_num") or ""))
    return merged


def fixture_key(match: dict[str, Any]) -> tuple[str, str, str]:
    match_date = match.get("match_date") or str(match.get("kickoff") or "")[:10]
    return (match_date, str(match.get("home_team") or ""), str(match.get("away_team") or ""))


def merge_notice_matches(primary: list[dict[str, Any]], notice_matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen_ids = {str(item.get("id")) for item in primary}
    seen_fixtures = {fixture_key(item) for item in primary}
    merged = [*primary]
    for item in notice_matches:
        if str(item.get("id")) in seen_ids or fixture_key(item) in seen_fixtures:
            continue
        merged.append(item)
        seen_ids.add(str(item.get("id")))
        seen_fixtures.add(fixture_key(item))
    merged.sort(key=lambda item: (item.get("kickoff") or item.get("match_date") or "", item.get("match_num") or ""))
    return merged


def get_matches(days: int = 7, refresh: bool = False) -> dict[str, Any]:
    cache = read_json(CACHE_FILE, {})
    fetched_at = parse_float(cache.get("fetched_at_epoch"), 0) or 0
    cache_fresh = time.time() - fetched_at < 30 * 60
    cached_matches = cache.get("matches") or []
    cache_has_upcoming = has_upcoming_matches(cached_matches)

    if cache and cache_fresh and cached_matches and cache_has_upcoming and not refresh:
        return {**cache, "from_cache": True}

    try:
        matches = merge_sporttery_matches(days)
        manual_matches = custom_matches(days)
        notice_matches: list[dict[str, Any]] = []
        notice_url: str | None = None
        try:
            notice_matches, notice_url = fetch_sporttery_notice_matches(days)
        except Exception:
            notice_matches, notice_url = [], None
        if matches and manual_matches:
            matches = merge_unique_matches(matches, manual_matches)
        if matches and notice_matches:
            notice_matches = _add_estimated_odds(notice_matches)
            matches = merge_notice_matches(matches, notice_matches)
        if not matches:
            if manual_matches:
                payload = {
                    "success": True,
                    "source": "manual_admin",
                    "from_cache": False,
                    "fetched_at": now_shanghai().isoformat(),
                    "fetched_at_epoch": time.time(),
                    "matches": manual_matches,
                    "count": len(manual_matches),
                    "warning": "实时接口当前暂无可售比赛，已显示后台录入比赛。",
                }
                write_json(CACHE_FILE, payload)
                return payload
            if notice_matches:
                notice_matches = _add_estimated_odds(notice_matches)
                payload = {
                    "success": True,
                    "source": "sporttery_notice",
                    "from_cache": False,
                    "fetched_at": now_shanghai().isoformat(),
                    "fetched_at_epoch": time.time(),
                    "matches": notice_matches,
                    "count": len(notice_matches),
                    "notice_url": notice_url,
                    "warning": "竞彩赔率尚未开售，已根据球队实力估算赔率供参考；赔率开售后会自动切换为实时数据。",
                }
                write_json(CACHE_FILE, payload)
                return payload
            if cached_matches and cache_has_upcoming and not refresh:
                return {
                    **cache,
                    "from_cache": True,
                    "warning": (
                        "实时接口当前暂无可售比赛，已显示示例比赛用于演示。"
                        if cache.get("source") == "demo"
                        else "实时接口当前暂无可售比赛，已显示最近一次缓存。"
                    ),
                }
            matches = fallback_matches()
            payload = {
                "success": True,
                "source": "demo",
                "from_cache": False,
                "fetched_at": now_shanghai().isoformat(),
                "fetched_at_epoch": time.time(),
                "matches": matches,
                "count": len(matches),
                "warning": "实时接口当前暂无可售比赛，已显示示例比赛用于演示。",
            }
            write_json(CACHE_FILE, payload)
            return payload

        # 给所有缺少赔率的比赛补上估算赔率
        matches = _add_estimated_odds(matches)
        payload = {
            "success": True,
            "source": "sporttery",
            "from_cache": False,
            "fetched_at": now_shanghai().isoformat(),
            "fetched_at_epoch": time.time(),
            "matches": matches,
            "count": len(matches),
            "notice_url": notice_url,
        }
        write_json(CACHE_FILE, payload)
        return payload
    except Exception as exc:
        if cache:
            return {**cache, "from_cache": True, "warning": f"实时同步失败，已返回缓存：{exc}"}
        return {
            "success": False,
            "source": "fallback",
            "from_cache": False,
            "fetched_at": now_shanghai().isoformat(),
            "matches": fallback_matches(),
            "count": 0,
            "warning": f"实时同步失败：{exc}",
        }


def _add_estimated_odds(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给没有赔率的比赛（如公告赛程）添加基于球队实力的估算赔率"""
    for match in matches:
        odds = match.get("odds") or {}
        had = odds.get("had") if isinstance(odds, dict) else None
        # 只有当三个赔率都存在且大于 0 时才跳过
        has_valid = (
            had is not None
            and isinstance(had, dict)
            and all((had.get(k) is not None and float(had.get(k, 0) or 0) > 0) for k in ("home", "draw", "away"))
        )
        if has_valid:
            continue

        home = match.get("home_team", "")
        away = match.get("away_team", "")
        home_stats = _estimate_team_stats(home)
        away_stats = _estimate_team_stats(away)

        h_strength = home_stats.get("strength", 65)
        a_strength = away_stats.get("strength", 65)
        diff = (h_strength - a_strength) / 100

        # 根据实力差估算赔率
        home_odds = round(clamp(2.90 - diff * 3.5, 1.40, 5.50), 2)
        draw_odds = round(clamp(3.40 - abs(diff) * 1.2, 2.80, 4.20), 2)
        away_odds = round(clamp(2.80 + diff * 3.2, 1.45, 6.00), 2)

        # 微调使 margin 合理（约 6-8%）
        total_implied = 1/home_odds + 1/draw_odds + 1/away_odds
        if total_implied > 1.12:
            home_odds = round(home_odds * 0.95, 2)
            draw_odds = round(draw_odds * 0.95, 2)
            away_odds = round(away_odds * 0.95, 2)

        match["odds"] = {
            "had": {
                "home": home_odds,
                "draw": draw_odds,
                "away": away_odds,
                "goal_line": "",
                "updated_at": "估算赔率",
            }
        }
    return matches


def fallback_matches() -> list[dict[str, Any]]:
    base = now_shanghai().replace(minute=0, second=0, microsecond=0) + timedelta(hours=8)
    matches = [
        {
            "id": "demo-1",
            "match_num": "示例001",
            "league": "英超",
            "home_team": "曼城",
            "away_team": "阿森纳",
            "match_date": base.strftime("%Y-%m-%d"),
            "match_time": base.strftime("%H:%M:%S"),
            "kickoff": base.isoformat(),
            "status": "Demo",
            "odds": {"had": {"home": 1.72, "draw": 3.80, "away": 4.20, "goal_line": "", "updated_at": ""},
                     "hhad": {"home": 3.10, "draw": 3.60, "away": 1.95, "goal_line": "-1", "updated_at": ""}},
            "source": "demo",
            "is_hot": True,
        },
        {
            "id": "demo-2",
            "match_num": "示例002",
            "league": "西甲",
            "home_team": "皇家马德里",
            "away_team": "巴塞罗那",
            "match_date": (base + timedelta(hours=2)).strftime("%Y-%m-%d"),
            "match_time": (base + timedelta(hours=2)).strftime("%H:%M:%S"),
            "kickoff": (base + timedelta(hours=2)).isoformat(),
            "status": "Demo",
            "odds": {"had": {"home": 2.15, "draw": 3.40, "away": 3.10, "goal_line": "", "updated_at": ""},
                     "hhad": {"home": 4.30, "draw": 4.00, "away": 1.58, "goal_line": "-1", "updated_at": ""}},
            "source": "demo",
            "is_hot": True,
        },
        {
            "id": "demo-3",
            "match_num": "示例003",
            "league": "德甲",
            "home_team": "拜仁慕尼黑",
            "away_team": "多特蒙德",
            "match_date": (base + timedelta(hours=4)).strftime("%Y-%m-%d"),
            "match_time": (base + timedelta(hours=4)).strftime("%H:%M:%S"),
            "kickoff": (base + timedelta(hours=4)).isoformat(),
            "status": "Demo",
            "odds": {"had": {"home": 1.55, "draw": 4.20, "away": 5.00, "goal_line": "", "updated_at": ""},
                     "hhad": {"home": 2.60, "draw": 3.50, "away": 2.25, "goal_line": "-1", "updated_at": ""}},
            "source": "demo",
            "is_hot": True,
        },
        {
            "id": "demo-4",
            "match_num": "示例004",
            "league": "意甲",
            "home_team": "国际米兰",
            "away_team": "尤文图斯",
            "match_date": (base + timedelta(hours=6)).strftime("%Y-%m-%d"),
            "match_time": (base + timedelta(hours=6)).strftime("%H:%M:%S"),
            "kickoff": (base + timedelta(hours=6)).isoformat(),
            "status": "Demo",
            "odds": {"had": {"home": 2.05, "draw": 3.10, "away": 3.75, "goal_line": "", "updated_at": ""}},
            "source": "demo",
        },
        {
            "id": "demo-5",
            "match_num": "示例005",
            "league": "中超",
            "home_team": "上海海港",
            "away_team": "北京国安",
            "match_date": (base + timedelta(hours=10)).strftime("%Y-%m-%d"),
            "match_time": (base + timedelta(hours=10)).strftime("%H:%M:%S"),
            "kickoff": (base + timedelta(hours=10)).isoformat(),
            "status": "Demo",
            "odds": {"had": {"home": 2.30, "draw": 3.25, "away": 2.85, "goal_line": "", "updated_at": ""}},
            "source": "demo",
        },
        {
            "id": "demo-6",
            "match_num": "示例006",
            "league": "英超",
            "home_team": "利物浦",
            "away_team": "切尔西",
            "match_date": (base + timedelta(hours=12)).strftime("%Y-%m-%d"),
            "match_time": (base + timedelta(hours=12)).strftime("%H:%M:%S"),
            "kickoff": (base + timedelta(hours=12)).isoformat(),
            "status": "Demo",
            "odds": {"had": {"home": 1.90, "draw": 3.60, "away": 3.50, "goal_line": "", "updated_at": ""},
                     "hhad": {"home": 3.80, "draw": 3.80, "away": 1.72, "goal_line": "-1", "updated_at": ""}},
            "source": "demo",
        },
    ]
    return matches


def has_upcoming_matches(matches: list[dict[str, Any]]) -> bool:
    now = now_shanghai()
    for match in matches:
        kickoff = match.get("kickoff")
        if not kickoff:
            return True
        try:
            if datetime.fromisoformat(kickoff) > now:
                return True
        except ValueError:
            return True
    return False


def find_cached_match(match_id: str) -> dict[str, Any] | None:
    cache = read_json(CACHE_FILE, {})
    for match in cache.get("matches", []):
        if str(match.get("id")) == str(match_id):
            return match
    return None


def implied_probabilities(home_odds: float, draw_odds: float, away_odds: float) -> dict[str, float]:
    raw = {"home": 1 / home_odds, "draw": 1 / draw_odds, "away": 1 / away_odds}
    total = sum(raw.values())
    return {key: value / total for key, value in raw.items()}


def poisson(k: int, lam: float) -> float:
    return math.exp(-lam) * (lam**k) / math.factorial(k)


def normalize(values: dict[str, float]) -> dict[str, float]:
    total = sum(values.values()) or 1
    return {key: value / total for key, value in values.items()}


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def result_key(home_goals: int, away_goals: int) -> str:
    if home_goals > away_goals:
        return "home"
    if home_goals < away_goals:
        return "away"
    return "draw"


def quality_label(score: float) -> str:
    if score >= 0.7:
        return "较完整"
    if score >= 0.55:
        return "中等"
    if score >= 0.4:
        return "基础"
    return "不足"


def confidence_label(value: float) -> str:
    if value >= 0.68:
        return "较强"
    if value >= 0.56:
        return "中等"
    if value >= 0.46:
        return "偏弱"
    return "观察"


def model_context(data: "PredictionInput") -> dict[str, Any]:
    basis = ["胜平负赔率隐含概率", "泊松进球分布"]
    limitations = ["未接入球队近期战绩、积分排名、伤停、首发和天气"]
    config = load_model_config()
    quality_bonus = config.get("quality_bonus", DEFAULT_MODEL_CONFIG["quality_bonus"])
    score = 0.42

    if data.source == "sporttery":
        score += 0.2
        basis.append("体彩实时赔率")
    elif data.source == "manual_admin":
        score += 0.16
        basis.append("后台人工录入赔率")
    elif data.source == "manual":
        score += 0.12
        basis.append("手动输入赔率")
    elif data.source == "sporttery_notice":
        score -= 0.12
        basis.append("体彩官方赛程公告")
        limitations.append("本场胜平负赔率尚未开售，当前赔率为占位估算")
    else:
        limitations.append("数据源类型不稳定")

    # 动态评分：根据实际可用数据维度加分
    if data.team_context_loaded:
        home_source = (data.home_form or {}).get("source", "")
        away_source = (data.away_form or {}).get("source", "")

        if home_source == "api" and away_source == "api":
            score += quality_bonus.get("has_form", 0.15)
            basis.append("球队近期战绩(API)")
            limitations.remove("未接入球队近期战绩、积分排名、伤停、首发和天气")
            if "伤停" in (limitations[0] if limitations else ""):
                limitations[0] = limitations[0].replace("球队近期战绩、", "")
        elif home_source == "estimated" or away_source == "estimated":
            score += quality_bonus.get("has_form", 0.15) * 0.5
            basis.append("球队实力估算")
            if limitations:
                limitations[0] = limitations[0].replace("球队近期战绩、", "")

        if data.h2h:
            score += quality_bonus.get("has_h2h", 0.08)
            basis.append("历史交锋参考")

        if data.standings:
            score += quality_bonus.get("has_standings", 0.10)
            basis.append("联赛积分榜")
            if "积分排名" in (limitations[0] if limitations else ""):
                limitations[0] = limitations[0].replace("积分排名、", "")

    handicap = data.handicap or {}
    if all(parse_float(handicap.get(key)) for key in ("home", "draw", "away")):
        score += quality_bonus.get("has_handicap", 0.04)
        basis.append("让球盘辅助校验")
    else:
        limitations.append("暂无让球盘校验")

    score = clamp(score, 0.25, 0.90)
    return {
        "name": "多模型融合 v3",
        "basis": basis,
        "limitations": limitations,
        "data_quality": {"score": round(score, 2), "label": quality_label(score)},
    }


@dataclass
class PredictionInput:
    home_team: str
    away_team: str
    league: str
    match_id: str
    match_num: str
    kickoff: str
    home_odds: float
    draw_odds: float
    away_odds: float
    handicap: dict[str, Any] | None
    source: str
    # 新增：球队战绩上下文
    home_form: dict[str, Any] | None = None
    away_form: dict[str, Any] | None = None
    h2h: dict[str, Any] | None = None
    standings: dict[str, Any] | None = None
    team_context_loaded: bool = False


def build_prediction_input(payload: dict[str, Any], load_context: bool = True) -> PredictionInput:
    match: dict[str, Any] | None = None
    match_id = str(payload.get("match_id") or "")
    if match_id:
        match = find_cached_match(match_id)

    home_team = ""
    away_team = ""
    league = ""

    if match:
        had = (match.get("odds") or {}).get("had") or {}
        hhad = (match.get("odds") or {}).get("hhad")
        home_team = match.get("home_team") or "主队"
        away_team = match.get("away_team") or "客队"
        league = match.get("league") or "足球"
        data = PredictionInput(
            home_team=home_team,
            away_team=away_team,
            league=league,
            match_id=str(match.get("id") or match_id),
            match_num=match.get("match_num") or "",
            kickoff=match.get("kickoff") or "",
            home_odds=float(had.get("home") or payload.get("home_odds") or 2.0),
            draw_odds=float(had.get("draw") or payload.get("draw_odds") or 3.2),
            away_odds=float(had.get("away") or payload.get("away_odds") or 2.8),
            handicap=hhad,
            source=match.get("source") or "sporttery",
        )
    else:
        home_team = payload.get("home_team") or "主队"
        away_team = payload.get("away_team") or "客队"
        league = payload.get("league") or "手动录入"
        data = PredictionInput(
            home_team=home_team,
            away_team=away_team,
            league=league,
            match_id=match_id or f"manual-{int(time.time())}",
            match_num=payload.get("match_num") or "手动",
            kickoff=payload.get("kickoff") or "",
            home_odds=float(payload.get("home_odds") or 2.0),
            draw_odds=float(payload.get("draw_odds") or 3.2),
            away_odds=float(payload.get("away_odds") or 2.8),
            handicap=None,
            source="manual",
        )

    # 加载球队战绩上下文
    if load_context:
        try:
            ctx = get_team_context(home_team, away_team, league)
            data.home_form = ctx["home_form"]
            data.away_form = ctx["away_form"]
            data.h2h = ctx["h2h"]
            data.standings = ctx["standings"]
            data.team_context_loaded = any([ctx["has_form"], ctx["has_h2h"], ctx["has_standings"]])
        except Exception:
            data.team_context_loaded = False

    return data


def _run_poisson_model(
    home_xg: float, away_xg: float
) -> tuple[dict[str, float], list[dict[str, Any]], dict[str, float], float, float]:
    """执行泊松模型计算，返回 (结果概率, 比分列表, 进球区间, 大2.5概率, BTTS概率)"""
    scores: list[dict[str, Any]] = []
    poisson_result = {"home": 0.0, "draw": 0.0, "away": 0.0}
    goal_buckets = {"0-1": 0.0, "2-3": 0.0, "4+": 0.0}
    over25 = 0.0
    btts = 0.0

    for home in range(9):
        for away in range(9):
            probability = poisson(home, home_xg) * poisson(away, away_xg)
            outcome = result_key(home, away)
            scores.append({"score": f"{home}-{away}", "probability": probability, "outcome": outcome})
            if outcome == "home":
                poisson_result["home"] += probability
            elif outcome == "draw":
                poisson_result["draw"] += probability
            else:
                poisson_result["away"] += probability

            goals = home + away
            if goals <= 1:
                goal_buckets["0-1"] += probability
            elif goals <= 3:
                goal_buckets["2-3"] += probability
            else:
                goal_buckets["4+"] += probability
            if goals >= 3:
                over25 += probability
            if home > 0 and away > 0:
                btts += probability

    poisson_result = normalize(poisson_result)
    scores.sort(key=lambda item: item["probability"], reverse=True)
    return poisson_result, scores, goal_buckets, over25, btts


def _compute_form_xg(data: PredictionInput) -> tuple[float, float]:
    """基于球队战绩校准预期进球 (战绩加权泊松)"""
    config = load_model_config()
    calib = config.get("lambda_calibration", DEFAULT_MODEL_CONFIG["lambda_calibration"])

    implied = implied_probabilities(data.home_odds, data.draw_odds, data.away_odds)
    draw_pressure = implied["draw"]
    total_goals = clamp(3.65 - draw_pressure * 4.3, 1.8, 3.45)
    balance = implied["home"] - implied["away"]
    home_share = clamp(0.52 + balance * 0.42, 0.35, 0.72)

    base_home_xg = total_goals * home_share
    base_away_xg = total_goals * (1 - home_share)

    if not data.team_context_loaded:
        return base_home_xg, base_away_xg

    # 用近期实际进球校准
    home_form = data.home_form or {}
    away_form = data.away_form or {}
    home_form_data = home_form.get("form", {})
    away_form_data = away_form.get("form", {})

    home_gf_avg = float(home_form_data.get("goals_for_home_avg", home_form_data.get("goals_for_avg", base_home_xg)))
    away_ga_avg = float(away_form_data.get("goals_against_away_avg", away_form_data.get("goals_against_avg", base_away_xg)))
    away_gf_avg = float(away_form_data.get("goals_for_away_avg", away_form_data.get("goals_for_avg", base_away_xg)))
    home_ga_avg = float(home_form_data.get("goals_against_home_avg", home_form_data.get("goals_against_avg", base_home_xg)))

    # 主队预期进球 = (主队主场进攻力 + 客队客场防守漏洞) / 2
    form_home_xg = (home_gf_avg + away_ga_avg) / 2
    # 客队预期进球 = (客队客场进攻力 + 主队主场防守漏洞) / 2
    form_away_xg = (away_gf_avg + home_ga_avg) / 2

    # 和基础泊松做加权平均，战绩校准占 45%
    form_weight = 0.45
    home_xg = base_home_xg * (1 - form_weight) + form_home_xg * form_weight
    away_xg = base_away_xg * (1 - form_weight) + form_away_xg * form_weight

    # H2H 微调
    h2h = data.h2h or {}
    if h2h and h2h.get("expected_home_goals"):
        h2h_home = float(h2h["expected_home_goals"])
        h2h_away = float(h2h["expected_away_goals"])
        h2h_weight = 0.12
        home_xg = home_xg * (1 - h2h_weight) + h2h_home * h2h_weight
        away_xg = away_xg * (1 - h2h_weight) + h2h_away * h2h_weight

    return clamp(home_xg, 0.4, 3.2), clamp(away_xg, 0.3, 2.9)


def _compute_strength_probs(data: PredictionInput) -> dict[str, float]:
    """基于实力差的回归模型预测胜平负概率"""
    implied = implied_probabilities(data.home_odds, data.draw_odds, data.away_odds)

    home_strength = float((data.home_form or {}).get("strength", 65))
    away_strength = float((data.away_form or {}).get("strength", 65))
    strength_diff = (home_strength - away_strength) / 100  # 归一化到约 -0.4 ~ +0.4

    # 实力差转换为胜平负概率偏移
    home_boost = clamp(strength_diff * 0.35, -0.18, 0.18)
    away_boost = clamp(-strength_diff * 0.30, -0.16, 0.16)

    raw = {
        "home": clamp(implied["home"] + home_boost, 0.15, 0.72),
        "draw": clamp(implied["draw"] - abs(strength_diff) * 0.12, 0.18, 0.38),
        "away": clamp(implied["away"] + away_boost, 0.12, 0.65),
    }
    return normalize(raw)


def predict_match(data: PredictionInput, save: bool = True) -> dict[str, Any]:
    config = load_model_config()
    weights = config.get("weights", DEFAULT_MODEL_CONFIG["weights"])
    implied = implied_probabilities(data.home_odds, data.draw_odds, data.away_odds)
    model = model_context(data)

    # ── 模型 1: 基础泊松（赔率驱动）──────────────────────
    draw_pressure = implied["draw"]
    total_goals_base = clamp(3.65 - draw_pressure * 4.3, 1.8, 3.45)
    balance = implied["home"] - implied["away"]
    home_share = clamp(0.52 + balance * 0.42, 0.35, 0.72)
    base_home_xg = clamp(total_goals_base * home_share, 0.35, 3.1)
    base_away_xg = clamp(total_goals_base * (1 - home_share), 0.25, 2.8)
    poisson_base, scores_base, buckets_base, over25_base, btts_base = _run_poisson_model(base_home_xg, base_away_xg)

    # ── 模型 2: 战绩加权泊松 ──────────────────────────
    form_home_xg, form_away_xg = _compute_form_xg(data)
    poisson_form, scores_form, buckets_form, over25_form, btts_form = _run_poisson_model(form_home_xg, form_away_xg)

    # ── 模型 3: 实力差回归 ────────────────────────────
    strength_probs = _compute_strength_probs(data)

    # ── 三模型加权融合 ────────────────────────────────
    w_base = float(weights.get("poisson_base", 0.42))
    w_form = float(weights.get("poisson_form", 0.28))
    w_strength = float(weights.get("strength_diff", 0.30))

    # 如果没有战绩上下文，自动调整权重
    if not data.team_context_loaded:
        w_form *= 0.15
        w_strength *= 0.2
        w_base = 1.0 - w_form - w_strength

    total_w = w_base + w_form + w_strength
    if total_w == 0:
        w_base, w_form, w_strength = 1.0, 0, 0
        total_w = 1.0

    final_probs = normalize({
        "home": (poisson_base["home"] * w_base + poisson_form["home"] * w_form + strength_probs["home"] * w_strength) / total_w,
        "draw": (poisson_base["draw"] * w_base + poisson_form["draw"] * w_form + strength_probs["draw"] * w_strength) / total_w,
        "away": (poisson_base["away"] * w_base + poisson_form["away"] * w_form + strength_probs["away"] * w_strength) / total_w,
    })

    # ── 融合预期进球 ──────────────────────────────────
    home_xg = round((base_home_xg * w_base + form_home_xg * (w_form + w_strength) / 2) / (w_base + (w_form + w_strength) / 2), 2)
    away_xg = round((base_away_xg * w_base + form_away_xg * (w_form + w_strength) / 2) / (w_base + (w_form + w_strength) / 2), 2)
    total_goals = round(home_xg + away_xg, 2)

    # 比分和进球指标：取各模型加权平均后的综合
    all_score_items: dict[str, dict[str, Any]] = {}
    for idx, (scores, w) in enumerate([(scores_base, w_base), (scores_form, w_form)]):
        for item in scores[:15]:
            s = item["score"]
            if s not in all_score_items:
                all_score_items[s] = {"score": s, "probability": 0.0, "outcome": item["outcome"],
                                       "base_p": 0.0, "form_p": 0.0}
            if idx == 0:
                all_score_items[s]["base_p"] = item["probability"]
            else:
                all_score_items[s]["form_p"] = item["probability"]

    for s, item in all_score_items.items():
        item["probability"] = (item["base_p"] * w_base + item["form_p"] * w_form) / (w_base + w_form)

    scores = sorted(all_score_items.values(), key=lambda x: x["probability"], reverse=True)

    over25 = over25_base * w_base / total_w + over25_form * w_form / total_w
    btts = btts_base * w_base / total_w + btts_form * w_form / total_w

    goal_buckets = {
        "0-1": buckets_base["0-1"] * w_base / total_w + buckets_form["0-1"] * w_form / total_w,
        "2-3": buckets_base["2-3"] * w_base / total_w + buckets_form["2-3"] * w_form / total_w,
        "4+": buckets_base["4+"] * w_base / total_w + buckets_form["4+"] * w_form / total_w,
    }
    goal_total = sum(goal_buckets.values()) or 1
    goal_buckets = {k: v / goal_total for k, v in goal_buckets.items()}

    # ── 推荐和置信度 ──────────────────────────────────
    options = [
        {"key": "home", "label": "主胜", "odds": data.home_odds, "probability": final_probs["home"]},
        {"key": "draw", "label": "平局", "odds": data.draw_odds, "probability": final_probs["draw"]},
        {"key": "away", "label": "客胜", "odds": data.away_odds, "probability": final_probs["away"]},
    ]
    for item in options:
        item["ev"] = item["probability"] * item["odds"] - 1
    probability_options = sorted(options, key=lambda item: (item["probability"], item["ev"]), reverse=True)
    value_options = sorted(options, key=lambda item: (item["ev"], item["probability"]), reverse=True)
    recommendation = probability_options[0]
    value_pick = value_options[0]

    sorted_probs = sorted(final_probs.values(), reverse=True)
    leader_gap = sorted_probs[0] - sorted_probs[1]
    market_spread = max(implied.values()) - min(implied.values())

    source_caps = {
        "sporttery": 0.78,
        "manual_admin": 0.72,
        "manual": 0.62,
        "sporttery_notice": 0.42,
        "demo": 0.55,
    }
    source_cap = source_caps.get(data.source, 0.58)
    if all(parse_float((data.handicap or {}).get(key)) for key in ("home", "draw", "away")):
        source_cap = min(source_cap + 0.04, 0.82)
    if data.team_context_loaded:
        source_cap = min(source_cap + 0.06, 0.86)

    confidence = clamp(0.38 + leader_gap * 0.9 + market_spread * 0.08, 0.34, source_cap)
    recommendation_scores = [item for item in scores if item["outcome"] == recommendation["key"]]
    if not recommendation_scores:
        recommendation_scores = scores

    # ── 风险提示 ──────────────────────────────────────
    risks = []
    if data.source == "sporttery_notice":
        risks.append("赔率尚未开售，当前只是赛程占位预览")
    if confidence < 0.52:
        risks.append("三项概率接近，分歧较大")
    if final_probs["draw"] > 0.29:
        risks.append("平局权重偏高")
    if abs(home_xg - away_xg) < 0.22:
        risks.append("预期进球差较小")
    if model["data_quality"]["score"] < 0.6:
        risks.append("数据维度偏少，不能把倾向强度等同于命中率")
    if data.team_context_loaded:
        home_source = (data.home_form or {}).get("source", "")
        if home_source == "estimated":
            risks.append("球队战绩为估算值，非实时数据")
    if not risks:
        risks.append("赔率倾向较清晰，但仍需赛前阵容和伤停确认")

    # ── 模型细节 ──────────────────────────────────────
    model_detail = {
        "fusion_weights": {"poisson_base": w_base, "poisson_form": w_form, "strength_diff": w_strength},
        "sub_models": {
            "poisson_base": {"home_xg": round(base_home_xg, 2), "away_xg": round(base_away_xg, 2),
                             "probs": {k: round(v, 4) for k, v in poisson_base.items()}},
            "poisson_form": {"home_xg": round(form_home_xg, 2), "away_xg": round(form_away_xg, 2),
                             "probs": {k: round(v, 4) for k, v in poisson_form.items()}},
            "strength_diff": {"probs": {k: round(v, 4) for k, v in strength_probs.items()},
                              "home_strength": (data.home_form or {}).get("strength", 65),
                              "away_strength": (data.away_form or {}).get("strength", 65)},
        },
    }

    result = {
        "created_at": now_shanghai().isoformat(),
        "match": {
            "id": data.match_id,
            "match_num": data.match_num,
            "league": data.league,
            "home_team": data.home_team,
            "away_team": data.away_team,
            "kickoff": data.kickoff,
            "source": data.source,
            "handicap": data.handicap,
        },
        "odds": {"home": data.home_odds, "draw": data.draw_odds, "away": data.away_odds},
        "xg": {"home": round(home_xg, 2), "away": round(away_xg, 2), "total": round(total_goals, 2)},
        "probabilities": {key: round(value, 4) for key, value in final_probs.items()},
        "poisson_probabilities": {key: round(value, 4) for key, value in
                                   normalize({k: poisson_base[k] * w_base + poisson_form[k] * w_form
                                              for k in ("home", "draw", "away")}).items()},
        "implied_probabilities": {key: round(value, 4) for key, value in implied.items()},
        "recommendation": recommendation,
        "value_pick": value_pick,
        "options": probability_options,
        "scores": recommendation_scores[:5],
        "overall_scores": scores[:5],
        "goals": {
            "buckets": {key: round(value, 4) for key, value in goal_buckets.items()},
            "over25": round(over25, 4),
            "under25": round(1 - over25, 4),
            "btts": round(btts, 4),
        },
        "confidence": round(confidence, 4),
        "confidence_label": confidence_label(confidence),
        "model": model,
        "model_detail": model_detail,
        "risks": risks,
        "team_context": {
            "loaded": data.team_context_loaded,
            "home_form_available": data.home_form is not None,
            "away_form_available": data.away_form is not None,
            "h2h_available": data.h2h is not None,
        } if data.team_context_loaded else None,
    }
    if save:
        save_history(result)
    return result


def build_match_report(prediction: dict[str, Any]) -> dict[str, Any]:
    match = prediction["match"]
    probs = prediction["probabilities"]
    implied = prediction["implied_probabilities"]
    poisson_probs = prediction["poisson_probabilities"]
    rec = prediction["recommendation"]
    value_pick = prediction.get("value_pick") or rec
    scores = prediction["scores"]
    overall_scores = prediction.get("overall_scores") or scores
    goals = prediction["goals"]
    xg = prediction["xg"]
    model = prediction.get("model") or {}
    data_quality = model.get("data_quality") or {"label": "基础", "score": 0.4}
    basis_text = "、".join(model.get("basis") or ["胜平负赔率隐含概率", "泊松进球分布"])
    limitation_text = "、".join(model.get("limitations") or ["未接入球队近期战绩、伤停和首发"])

    leader_gap = rec["probability"] - sorted(probs.values(), reverse=True)[1]
    model_gap = poisson_probs[rec["key"]] - implied[rec["key"]]
    score_text = "、".join(f"{item['score']}({item['probability'] * 100:.1f}%)" for item in scores[:3])
    goal_bucket = max(goals["buckets"].items(), key=lambda item: item[1])

    if rec["ev"] > 0.04:
        value_note = "模型认为该方向存在正期望空间。"
    elif rec["ev"] > -0.04:
        value_note = "期望值接近盘口均衡区，适合继续观察临场赔率。"
    else:
        value_note = "期望值为负，方向更像概率倾向而非价值投注。"

    if leader_gap >= 0.14:
        confidence_note = "三项分布有明显领先项，倾向相对清晰。"
    elif leader_gap >= 0.07:
        confidence_note = "领先项存在但优势不大，属于中等倾向。"
    else:
        confidence_note = "三项概率咬得较紧，不宜把单一方向看得过重。"

    if model_gap > 0.035:
        market_note = "泊松模型对该方向的支持高于赔率隐含概率，说明历史进球结构偏向该结果。"
    elif model_gap < -0.035:
        market_note = "赔率隐含概率比泊松模型更支持该方向，可能更多来自市场定价。"
    else:
        market_note = "泊松模型和赔率隐含概率分歧不大。"

    if value_pick["key"] == rec["key"]:
        value_note_extra = f"价值观察与概率推荐一致，{value_pick['label']} 的 EV 为 {value_pick['ev'] * 100:.1f}%。"
    else:
        value_note_extra = (
            f"单看赔率价值，{value_pick['label']} 的 EV 为 {value_pick['ev'] * 100:.1f}%，"
            f"但它不是本场概率最高方向；主推荐仍以模型概率最高的 {rec['label']} 为准。"
        )

    handicap = match.get("handicap") or {}
    handicap_note = ""
    if handicap:
        handicap_note = (
            f"让球盘为 {handicap.get('goal_line') or '0'}，让胜/让平/让负赔率分别为 "
            f"{handicap.get('home')}/{handicap.get('draw')}/{handicap.get('away')}。"
        )
    else:
        handicap_note = "当前缓存中暂无让球赔率，可在临场补充盘口后重新分析。"

    source_note = ""
    if match.get("source") == "sporttery_notice":
        source_note = "本场来自竞彩网官方场次安排公告，当前胜平负赔率尚未开售，模型先按基准赔率估算；赔率开售后请刷新并重新生成。"

    sections = [
        {
            "title": "核心结论",
            "body": (
                f"{match['home_team']} vs {match['away_team']} 的概率推荐为「{rec['label']}」，"
                f"模型概率 {rec['probability'] * 100:.1f}%，倾向强度 {prediction['confidence'] * 100:.1f}%"
                f"（{prediction.get('confidence_label', '观察')}）。"
                f"{confidence_note}{value_note}{source_note}"
            ),
        },
        {
            "title": "模型依据",
            "body": (
                f"当前使用 {model.get('name', '赔率 + 泊松规则模型')}，主要依据：{basis_text}。"
                f"数据完整度为「{data_quality['label']}」({data_quality['score'] * 100:.0f}%)。"
                f"暂未覆盖：{limitation_text}，所以倾向强度不是实际命中率。"
            ),
        },
        {
            "title": "赔率与模型关系",
            "body": (
                f"胜平负赔率对应的隐含概率为：主胜 {implied['home'] * 100:.1f}%、"
                f"平局 {implied['draw'] * 100:.1f}%、客胜 {implied['away'] * 100:.1f}%。"
                f"泊松模型给出的结果分布为：主胜 {poisson_probs['home'] * 100:.1f}%、"
                f"平局 {poisson_probs['draw'] * 100:.1f}%、客胜 {poisson_probs['away'] * 100:.1f}%。"
                f"{market_note}{value_note_extra}"
            ),
        },
        {
            "title": "比分路径",
            "body": (
                f"预期进球为 {xg['home']} - {xg['away']}，总进球均值 {xg['total']}。"
                f"围绕「{rec['label']}」方向的比分前三倾向：{score_text}。"
                f"全局单比分最高为 {overall_scores[0]['score']}({overall_scores[0]['probability'] * 100:.1f}%)。"
                f"总进球区间更偏向 {goal_bucket[0]} 球，"
                f"大 2.5 概率 {goals['over25'] * 100:.1f}%，双方进球概率 {goals['btts'] * 100:.1f}%。"
            ),
        },
        {
            "title": "盘口补充",
            "body": handicap_note,
        },
        {
            "title": "风险提示",
            "body": "；".join(prediction["risks"]) + "。赛前应重点确认首发、轮换、天气和临场赔率变化。",
        },
    ]

    return {
        "created_at": now_shanghai().isoformat(),
        "match_id": match["id"],
        "title": f"{match['home_team']} vs {match['away_team']} 赛前研报",
        "summary": (
            f"概率推荐：{rec['label']}｜方向比分：{scores[0]['score']}｜"
            f"倾向强度：{prediction['confidence'] * 100:.1f}%｜大2.5：{goals['over25'] * 100:.1f}%"
        ),
        "sections": sections,
    }


def save_history(prediction: dict[str, Any]) -> None:
    history = read_json(HISTORY_FILE, [])
    history.insert(0, prediction)
    write_json(HISTORY_FILE, history[:120])


@app.get("/")
def index() -> str:
    return render_template("index.html")


@app.get("/admin")
def admin_page() -> str:
    return render_template("admin.html")


@app.get("/api/health")
def health() -> Any:
    return jsonify({"ok": True, "time": now_shanghai().isoformat()})


@app.get("/api/me")
def api_me() -> Any:
    current_guest_id()
    return jsonify({"success": True, "membership": membership_snapshot()})


@app.get("/api/plans")
def api_plans() -> Any:
    return jsonify({"success": True, "plans": list(PLANS.values())})


@app.post("/api/auth/register")
def api_register() -> Any:
    payload = request.get_json(silent=True) or {}
    phone = str(payload.get("phone") or "").strip()
    password = str(payload.get("password") or "")
    nickname = str(payload.get("nickname") or phone or "会员").strip()
    if len(phone) < 5 or len(password) < 6:
        return jsonify({"success": False, "message": "请填写手机号/账号，密码至少 6 位。"}), 400

    password_hash, salt = hash_password(password)
    try:
        with db() as connection:
            cursor = connection.execute(
                """
                INSERT INTO users (phone, nickname, password_hash, salt, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (phone, nickname, password_hash, salt, now_shanghai().isoformat()),
            )
            session["user_id"] = cursor.lastrowid
            session.pop("owner_mode", None)
    except sqlite3.IntegrityError:
        return jsonify({"success": False, "message": "这个账号已经注册，直接登录即可。"}), 409
    return jsonify({"success": True, "membership": membership_snapshot()})


@app.post("/api/auth/login")
def api_login() -> Any:
    payload = request.get_json(silent=True) or {}
    phone = str(payload.get("phone") or "").strip()
    password = str(payload.get("password") or "")
    with db() as connection:
        user = connection.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
    if not user or not verify_password(password, user["password_hash"], user["salt"]):
        return jsonify({"success": False, "message": "账号或密码不正确。"}), 401
    session["user_id"] = user["id"]
    session.pop("owner_mode", None)
    current_guest_id()
    return jsonify({"success": True, "membership": membership_snapshot()})


@app.post("/api/auth/logout")
def api_logout() -> Any:
    session.pop("user_id", None)
    session.pop("owner_mode", None)
    current_guest_id()
    return jsonify({"success": True, "membership": membership_snapshot()})


@app.post("/api/owner/login")
def api_owner_login() -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401
    session.clear()
    session["owner_mode"] = True
    return jsonify({"success": True, "message": "已启用站长模式。", "membership": membership_snapshot()})


@app.get("/api/matches")
def api_matches() -> Any:
    days = int(request.args.get("days", 7))
    days = max(1, min(days, 14))
    refresh = request.args.get("refresh") in {"1", "true", "yes"}
    return jsonify(get_matches(days=days, refresh=refresh))


@app.post("/api/sync")
def api_sync() -> Any:
    data = request.get_json(silent=True) or {}
    days = max(1, min(int(data.get("days", 7)), 14))
    return jsonify(get_matches(days=days, refresh=True))


@app.post("/api/predict")
def api_predict() -> Any:
    payload = request.get_json(silent=True) or {}
    try:
        prediction_input = build_prediction_input(payload)
        return jsonify({"success": True, "prediction": predict_match(prediction_input)})
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 400


@app.post("/api/report")
def api_report() -> Any:
    payload = request.get_json(silent=True) or {}
    try:
        allowed, error_payload = require_report_quota()
        if not allowed:
            return jsonify(error_payload), 402

        if payload.get("prediction"):
            prediction = payload["prediction"]
        else:
            prediction_input = build_prediction_input(payload)
            prediction = predict_match(prediction_input, save=False)
        increment_usage(current_user())
        return jsonify(
            {
                "success": True,
                "report": build_match_report(prediction),
                "prediction": prediction,
                "membership": membership_snapshot(),
            }
        )
    except Exception as exc:
        return jsonify({"success": False, "message": str(exc)}), 400


@app.post("/api/batch/predict")
def api_batch_predict() -> Any:
    """批量预测：传入 match_id 数组，返回所有预测结果"""
    payload = request.get_json(silent=True) or {}
    match_ids = list(payload.get("match_ids") or [])
    if not match_ids:
        return jsonify({"success": False, "message": "请提供 match_ids 列表。"}), 400

    results = []
    errors = []
    for match_id in match_ids:
        try:
            pred_input = build_prediction_input({"match_id": str(match_id)}, load_context=True)
            prediction = predict_match(pred_input, save=True)
            results.append({"match_id": str(match_id), "prediction": prediction})
        except Exception as exc:
            errors.append({"match_id": str(match_id), "error": str(exc)})

    return jsonify({
        "success": True,
        "predictions": results,
        "errors": errors,
        "total": len(match_ids),
        "succeeded": len(results),
        "failed": len(errors),
    })


@app.post("/api/batch/report")
def api_batch_report() -> Any:
    """批量生成文案"""
    payload = request.get_json(silent=True) or {}
    match_ids = list(payload.get("match_ids") or [])

    if not match_ids:
        return jsonify({"success": False, "message": "请提供 match_ids 列表。"}), 400

    allowed, error_payload = require_report_quota()
    if not allowed:
        return jsonify(error_payload), 402

    reports = []
    errors = []
    for match_id in match_ids:
        try:
            pred_input = build_prediction_input({"match_id": str(match_id)}, load_context=True)
            prediction = predict_match(pred_input, save=False)
            report = build_match_report(prediction)
            reports.append({"match_id": str(match_id), "report": report, "prediction": prediction})
            increment_usage(current_user())
        except Exception as exc:
            errors.append({"match_id": str(match_id), "error": str(exc)})

    return jsonify({
        "success": True,
        "reports": reports,
        "errors": errors,
        "total": len(match_ids),
        "succeeded": len(reports),
        "failed": len(errors),
        "membership": membership_snapshot(),
    })


@app.get("/api/history")
def api_history() -> Any:
    return jsonify({"success": True, "history": read_json(HISTORY_FILE, [])[:80]})


@app.post("/api/orders")
def api_create_order() -> Any:
    user = current_user()
    if not user:
        return jsonify({"success": False, "message": "请先登录，再申请开通会员。"}), 401
    payload = request.get_json(silent=True) or {}
    plan_id = str(payload.get("plan_id") or "")
    plan = PLANS.get(plan_id)
    if not plan:
        return jsonify({"success": False, "message": "套餐不存在。"}), 400
    contact = str(payload.get("contact") or user["phone"]).strip()
    note = str(payload.get("note") or "").strip()
    with db() as connection:
        cursor = connection.execute(
            """
            INSERT INTO orders (user_id, plan_id, plan_name, amount, contact, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user["id"], plan_id, plan["name"], plan["price"], contact, note, now_shanghai().isoformat()),
        )
        order_id = cursor.lastrowid
    return jsonify(
        {
            "success": True,
            "order": {
                "id": order_id,
                "plan_id": plan_id,
                "plan_name": plan["name"],
                "amount": plan["price"],
                "status": "pending",
                "contact": contact,
            },
            "message": "开通申请已提交，收款确认后可在后台一键开通。",
        }
    )


@app.get("/api/orders")
def api_my_orders() -> Any:
    user = current_user()
    if not user:
        return jsonify({"success": True, "orders": []})
    with db() as connection:
        rows = connection.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 20",
            (user["id"],),
        ).fetchall()
    return jsonify({"success": True, "orders": [dict(row) for row in rows]})


def require_admin_token(payload: dict[str, Any] | None = None) -> bool:
    supplied = request.args.get("token") or (payload or {}).get("token") or request.headers.get("X-Admin-Token")
    return bool(supplied and secrets.compare_digest(str(supplied), admin_token()))


@app.get("/api/admin/summary")
def api_admin_summary() -> Any:
    if not require_admin_token():
        return jsonify({"success": False, "message": "管理码不正确。"}), 401
    with db() as connection:
        orders = connection.execute(
            """
            SELECT orders.*, users.phone, users.nickname, users.membership_until
            FROM orders
            JOIN users ON users.id = orders.user_id
            ORDER BY orders.id DESC
            LIMIT 80
            """
        ).fetchall()
        users = connection.execute(
            """
            SELECT id, phone, nickname, membership_plan, membership_until, created_at
            FROM users
            ORDER BY id DESC
            LIMIT 80
            """
        ).fetchall()
        matches = connection.execute(
            """
            SELECT * FROM custom_matches
            WHERE status = 'active'
            ORDER BY id DESC
            LIMIT 80
            """
        ).fetchall()
    return jsonify(
        {
            "success": True,
            "orders": [dict(row) for row in orders],
            "users": [dict(row) for row in users],
            "matches": [dict(row) for row in matches],
            "plans": list(PLANS.values()),
        }
    )


@app.post("/api/admin/orders/<int:order_id>/approve")
def api_admin_approve_order(order_id: int) -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401

    with db() as connection:
        order = connection.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not order:
            return jsonify({"success": False, "message": "订单不存在。"}), 404
        plan = PLANS.get(order["plan_id"])
        if not plan:
            return jsonify({"success": False, "message": "套餐不存在。"}), 400
        user = connection.execute("SELECT * FROM users WHERE id = ?", (order["user_id"],)).fetchone()
        base = now_shanghai()
        if user and user["membership_until"]:
            try:
                existing_until = datetime.fromisoformat(user["membership_until"])
                if existing_until > base:
                    base = existing_until
            except ValueError:
                pass
        until = base + timedelta(days=int(plan["days"]))
        now_text = now_shanghai().isoformat()
        connection.execute(
            """
            UPDATE users
            SET membership_plan = ?, membership_until = ?
            WHERE id = ?
            """,
            (plan["id"], until.isoformat(), order["user_id"]),
        )
        connection.execute(
            """
            UPDATE orders
            SET status = 'paid', paid_at = ?, approved_at = ?
            WHERE id = ?
            """,
            (now_text, now_text, order_id),
        )
    return jsonify({"success": True, "message": "会员已开通。", "membership_until": until.isoformat()})


@app.post("/api/admin/users/<int:user_id>/extend")
def api_admin_extend_user(user_id: int) -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401
    plan_id = str(payload.get("plan_id") or "monthly")
    plan = PLANS.get(plan_id)
    days = int(payload.get("days") or (plan or {}).get("days") or 31)
    if not plan:
        return jsonify({"success": False, "message": "套餐不存在。"}), 400
    with db() as connection:
        user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            return jsonify({"success": False, "message": "用户不存在。"}), 404
        base = now_shanghai()
        if user["membership_until"]:
            try:
                existing_until = datetime.fromisoformat(user["membership_until"])
                if existing_until > base:
                    base = existing_until
            except ValueError:
                pass
        until = base + timedelta(days=days)
        connection.execute(
            "UPDATE users SET membership_plan = ?, membership_until = ? WHERE id = ?",
            (plan_id, until.isoformat(), user_id),
        )
    return jsonify({"success": True, "message": "用户会员已延期。", "membership_until": until.isoformat()})


@app.post("/api/admin/matches")
def api_admin_create_match() -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401

    league = str(payload.get("league") or "足球").strip()
    home_team = str(payload.get("home_team") or "").strip()
    away_team = str(payload.get("away_team") or "").strip()
    home_odds = parse_float(payload.get("home_odds"))
    draw_odds = parse_float(payload.get("draw_odds"))
    away_odds = parse_float(payload.get("away_odds"))
    if not home_team or not away_team or not home_odds or not draw_odds or not away_odds:
        return jsonify({"success": False, "message": "请填写主队、客队和胜平负赔率。"}), 400

    kickoff = str(payload.get("kickoff") or "").strip()
    match_date = ""
    match_time = ""
    if kickoff:
        try:
            kickoff_dt = datetime.fromisoformat(kickoff)
            if kickoff_dt.tzinfo is None:
                kickoff_dt = kickoff_dt.replace(tzinfo=SHANGHAI)
            kickoff = kickoff_dt.isoformat()
            match_date = kickoff_dt.strftime("%Y-%m-%d")
            match_time = kickoff_dt.strftime("%H:%M:%S")
        except ValueError:
            return jsonify({"success": False, "message": "开赛时间格式不正确。"}), 400

    with db() as connection:
        cursor = connection.execute(
            """
            INSERT INTO custom_matches (
                match_num, league, home_team, away_team, match_date, match_time, kickoff,
                home_odds, draw_odds, away_odds, handicap_line, handicap_home,
                handicap_draw, handicap_away, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(payload.get("match_num") or "").strip(),
                league,
                home_team,
                away_team,
                match_date,
                match_time,
                kickoff,
                home_odds,
                draw_odds,
                away_odds,
                str(payload.get("handicap_line") or "").strip(),
                parse_float(payload.get("handicap_home")),
                parse_float(payload.get("handicap_draw")),
                parse_float(payload.get("handicap_away")),
                now_shanghai().isoformat(),
            ),
        )
    get_matches(days=14, refresh=True)
    return jsonify({"success": True, "message": "比赛已录入。", "id": cursor.lastrowid})


@app.delete("/api/admin/matches/<int:match_id>")
def api_admin_delete_match(match_id: int) -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401
    with db() as connection:
        connection.execute("UPDATE custom_matches SET status = 'deleted' WHERE id = ?", (match_id,))
    get_matches(days=14, refresh=True)
    return jsonify({"success": True, "message": "比赛已删除。"})


# ── 比赛结果管理 ──────────────────────────────────────────

@app.post("/api/admin/results")
def api_admin_record_result() -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401

    match_id = str(payload.get("match_id") or "").strip()
    home_score = int(payload.get("home_score") or -1)
    away_score = int(payload.get("away_score") or -1)
    match_num = str(payload.get("match_num") or "")
    home_team = str(payload.get("home_team") or "")
    away_team = str(payload.get("away_team") or "")
    league = str(payload.get("league") or "")

    if not match_id or home_score < 0 or away_score < 0:
        return jsonify({"success": False, "message": "请填写 match_id、主队进球和客队进球。"}), 400

    if home_score > away_score:
        result = "home"
    elif home_score < away_score:
        result = "away"
    else:
        result = "draw"

    with db() as connection:
        connection.execute(
            """
            INSERT INTO match_results (match_id, match_num, home_team, away_team,
                                       home_score, away_score, result, league, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_id) DO UPDATE SET
                home_score = excluded.home_score,
                away_score = excluded.away_score,
                result = excluded.result,
                recorded_at = excluded.recorded_at
            """,
            (match_id, match_num, home_team, away_team, home_score, away_score,
             result, league, now_shanghai().isoformat()),
        )

    return jsonify({"success": True, "message": "比赛结果已记录。"})


@app.get("/api/results")
def api_get_results() -> Any:
    with db() as connection:
        rows = connection.execute(
            "SELECT * FROM match_results ORDER BY recorded_at DESC LIMIT 200"
        ).fetchall()
    return jsonify({"success": True, "results": [dict(row) for row in rows]})


@app.delete("/api/admin/results/<int:result_id>")
def api_admin_delete_result(result_id: int) -> Any:
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401
    with db() as connection:
        connection.execute("DELETE FROM match_results WHERE id = ?", (result_id,))
    return jsonify({"success": True, "message": "结果已删除。"})


# ── 回测引擎 ───────────────────────────────────────────────

def backtest_single(prediction: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    """单场回测：比对预测和实际结果"""
    probs = prediction.get("probabilities", {})
    rec = prediction.get("recommendation", {})
    scores = prediction.get("scores", [])
    actual_result = actual.get("result", "")

    # 胜平负是否正确
    wdl_correct = rec.get("key") == actual_result

    # 实际结果对应的概率
    actual_prob = probs.get(actual_result, 0)

    # 比分是否正确
    actual_score = f"{actual.get('home_score', 0)}-{actual.get('away_score', 0)}"
    score_correct = any(s.get("score") == actual_score for s in scores[:5])

    # Brier 分数（概率校准）
    brier = sum((probs.get(k, 0) - (1 if k == actual_result else 0)) ** 2 for k in ("home", "draw", "away"))

    return {
        "match_id": prediction.get("match", {}).get("id", ""),
        "home_team": prediction.get("match", {}).get("home_team", ""),
        "away_team": prediction.get("match", {}).get("away_team", ""),
        "league": prediction.get("match", {}).get("league", ""),
        "predicted_result": rec.get("key"),
        "predicted_label": rec.get("label"),
        "predicted_prob": rec.get("probability", 0),
        "actual_result": actual_result,
        "actual_score": actual_score,
        "wdl_correct": wdl_correct,
        "score_correct": score_correct,
        "actual_prob": round(actual_prob, 4),
        "brier_score": round(brier, 4),
        "confidence": prediction.get("confidence", 0),
    }


@app.get("/api/backtest")
def api_backtest_summary() -> Any:
    """整体回测统计"""
    history = read_json(HISTORY_FILE, [])
    if not history:
        return jsonify({"success": False, "message": "暂无预测历史。"}), 404

    with db() as connection:
        result_rows = connection.execute(
            "SELECT match_id, home_score, away_score, result, league FROM match_results"
        ).fetchall()
    results_map = {row["match_id"]: dict(row) for row in result_rows}

    details: list[dict[str, Any]] = []
    wdl_correct = 0
    score_correct = 0
    total_brier = 0.0
    by_league: dict[str, dict[str, Any]] = {}
    by_confidence_bucket: dict[str, dict[str, Any]] = {"高(≥0.6)": {"correct": 0, "total": 0},
                                                         "中(0.5-0.6)": {"correct": 0, "total": 0},
                                                         "低(<0.5)": {"correct": 0, "total": 0}}
    matched = 0

    for pred in history:
        match_id = str(pred.get("match", {}).get("id", ""))
        actual = results_map.get(match_id)
        if not actual:
            continue

        detail = backtest_single(pred, actual)
        details.append(detail)
        matched += 1

        if detail["wdl_correct"]:
            wdl_correct += 1
        if detail["score_correct"]:
            score_correct += 1
        total_brier += detail["brier_score"]

        # 按联赛统计
        league = detail.get("league", "未知")
        if league not in by_league:
            by_league[league] = {"correct": 0, "total": 0, "matches": []}
        by_league[league]["correct"] += 1 if detail["wdl_correct"] else 0
        by_league[league]["total"] += 1

        # 按置信度区间统计
        conf = detail.get("confidence", 0)
        if conf >= 0.6:
            bucket = "高(≥0.6)"
        elif conf >= 0.5:
            bucket = "中(0.5-0.6)"
        else:
            bucket = "低(<0.5)"
        by_confidence_bucket[bucket]["correct"] += 1 if detail["wdl_correct"] else 0
        by_confidence_bucket[bucket]["total"] += 1

    if matched == 0:
        return jsonify({"success": False, "message": "预测历史中没有匹配到已记录结果的比赛。请先在管理后台录入比赛结果。"}), 404

    summary = {
        "matched_count": matched,
        "wdl_accuracy": round(wdl_correct / matched, 4) if matched else 0,
        "score_accuracy": round(score_correct / matched, 4) if matched else 0,
        "avg_brier_score": round(total_brier / matched, 4) if matched else 0,
        "by_league": {
            league: {
                "accuracy": round(data["correct"] / data["total"], 4) if data["total"] else 0,
                "total": data["total"],
            }
            for league, data in by_league.items()
        },
        "by_confidence": {
            bucket: {
                "accuracy": round(data["correct"] / data["total"], 4) if data["total"] else 0,
                "total": data["total"],
            }
            for bucket, data in by_confidence_bucket.items()
        },
    }

    return jsonify({"success": True, "summary": summary, "details": details[:50]})


@app.post("/api/backtest/match")
def api_backtest_single_match() -> Any:
    """单场回测"""
    payload = request.get_json(silent=True) or {}
    match_id = str(payload.get("match_id") or "")

    history = read_json(HISTORY_FILE, [])
    prediction = None
    for item in history:
        if str(item.get("match", {}).get("id")) == match_id:
            prediction = item
            break

    if not prediction:
        return jsonify({"success": False, "message": "未找到该比赛的预测记录。"}), 404

    with db() as connection:
        actual = connection.execute(
            "SELECT * FROM match_results WHERE match_id = ?", (match_id,)
        ).fetchone()

    if not actual:
        return jsonify({"success": False, "message": "该比赛尚未录入实际结果。"}), 404

    detail = backtest_single(prediction, dict(actual))
    return jsonify({"success": True, "backtest": detail})


# ── 模型参数优化 ──────────────────────────────────────────

@app.post("/api/admin/optimize")
def api_admin_optimize() -> Any:
    """基于回测数据网格搜索最优模型权重"""
    payload = request.get_json(silent=True) or {}
    if not require_admin_token(payload):
        return jsonify({"success": False, "message": "管理码不正确。"}), 401

    history = read_json(HISTORY_FILE, [])
    if not history:
        return jsonify({"success": False, "message": "暂无预测历史。"}), 404

    with db() as connection:
        result_rows = connection.execute(
            "SELECT match_id, result FROM match_results"
        ).fetchall()
    results_map = {row["match_id"]: row["result"] for row in result_rows}

    # 过滤有实际结果的预测
    valid_pairs = []
    for pred in history:
        match_id = str(pred.get("match", {}).get("id", ""))
        actual = results_map.get(match_id)
        if actual:
            valid_pairs.append((pred, actual))

    if len(valid_pairs) < 5:
        return jsonify({"success": False, "message": f"至少需要 5 场有结果的比赛来优化，当前只有 {len(valid_pairs)} 场。"}), 400

    # 网格搜索
    best_accuracy = 0.0
    best_weights = dict(DEFAULT_MODEL_CONFIG["weights"])
    search_grid = [round(x * 0.05, 2) for x in range(0, 21)]  # 0.00 ~ 1.00

    for wb in [0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60]:
        for wf in [0.15, 0.20, 0.25, 0.30, 0.35, 0.40]:
            ws = round(1.0 - wb - wf, 2)
            if ws < 0.05 or ws > 0.50:
                continue

            correct = 0
            for pred, actual in valid_pairs:
                probs = pred.get("probabilities", {})
                # 使用融合公式估算（用历史预测中的子模型概率回推）
                poisson_probs = pred.get("poisson_probabilities", {})
                implied = pred.get("implied_probabilities", {})
                model_detail = pred.get("model_detail", {}).get("sub_models", {})
                strength = model_detail.get("strength_diff", {}).get("probs", {})

                # 近似融合
                if strength:
                    fused = {
                        k: poisson_probs.get(k, 0) * wb + poisson_probs.get(k, 0) * wf + strength.get(k, 0) * ws
                        for k in ("home", "draw", "away")
                    }
                else:
                    fused = {
                        k: poisson_probs.get(k, 0) * (wb + wf) + implied.get(k, 0) * ws
                        for k in ("home", "draw", "away")
                    }
                total = sum(fused.values()) or 1
                fused = {k: v / total for k, v in fused.items()}
                predicted_result = max(fused, key=fused.get)
                if predicted_result == actual:
                    correct += 1

            accuracy = correct / len(valid_pairs)
            if accuracy > best_accuracy:
                best_accuracy = accuracy
                best_weights = {"poisson_base": wb, "poisson_form": wf, "strength_diff": ws}

    # 保存最优权重
    config = load_model_config()
    config["weights"] = best_weights
    config["optimization"] = {
        "accuracy": round(best_accuracy, 4),
        "sample_size": len(valid_pairs),
        "optimized_at": now_shanghai().isoformat(),
    }
    save_model_config(config)

    return jsonify({
        "success": True,
        "optimization": config["optimization"],
        "weights": best_weights,
        "message": f"优化完成。基于 {len(valid_pairs)} 场比赛，最优胜平负准确率 {best_accuracy * 100:.1f}%。",
    })


@app.get("/api/model-config")
def api_get_model_config() -> Any:
    return jsonify({"success": True, "config": load_model_config()})


init_db()
admin_token()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5055"))
    debug = os.environ.get("FLASK_DEBUG", "").lower() in {"1", "true", "yes"}
    app.run(host="0.0.0.0", port=port, debug=debug)
