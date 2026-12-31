#!/usr/bin/env python3
"""
Novaire Signal — Daily Brief Generator
Generates index.html with premium dark + gold aesthetic + live data
"""

import requests
import json
import re
import hashlib
import math
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path
from html import escape
from datetime import date, datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote, quote_plus, urlsplit
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from meditation_rotation import select_for_edition
from portfolio_tracker import (
    HISTORY_PATH as PORTFOLIO_HISTORY_PATH,
    SHEET_ID as PORTFOLIO_SHEET_ID,
    TFSA_GID,
    _fetch_sheet_rows,
    fetch_rrsp_totals,
    build_live_tfsa_snapshot,
    build_tracker_model,
    fetch_kraken_totals,
    load_history as load_portfolio_history,
    render_tracker_html,
    save_history as save_portfolio_history,
    upsert_daily_snapshot,
    sheet_net_worth_parity,
    ACTIVE_NET_WORTH_ACCOUNTS,
)
from daily_brief import write_daily
from signal_brand import signal_brand_css, signal_brand_markup, sync_static_brand_page
from fed_signal import get_fed_data, fetch_next_meeting_odds
from social_discovery import CHANNELS as SOCIAL_CHANNELS, discover_all as discover_social
from google_tasks import refresh_daily_tasks
import warnings
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

try:
    from zoneinfo import ZoneInfo
    BKK_TZ = ZoneInfo("Asia/Bangkok")
except Exception:
    BKK_TZ = timezone(timedelta(hours=7))

# ─────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────
OUTPUT = "/tmp/novaire-signal/index.html"

# Header wording/typography is canonical; the homepage footer must match it.
SIGNAL_TAGLINE = "Deciphering through the noise."
SIGNAL_TAGLINE_CSS = '.signal-tagline{font-family:var(--serif);font-size:.9rem;font-style:italic;color:var(--gold);opacity:0.7;letter-spacing:.04em}'

MARKET_FUTURES = {
    "ES=F": {"label": "S&P 500", "short": "S&P FUT"},
    "NQ=F": {"label": "Nasdaq 100", "short": "NASDAQ FUT"},
    "YM=F": {"label": "Dow Jones", "short": "DOW FUT"},
}

# Quick-signal tiles beside the index futures (owner request 2026-10-28).
# Removed by owner 2026-10-28: Wall Street stays a clean single row of
# the three index futures. Add symbols here to bring quick-signal tiles back.
MARKET_SIGNALS = {}

# Every market tile clicks through to a live chart. Investing.com first.
INVESTING = "https://www.investing.com"
MARKET_CHART_LINKS = {
    "ES=F": f"{INVESTING}/indices/us-spx-500-futures",
    "NQ=F": f"{INVESTING}/indices/nq-100-futures",
    "YM=F": f"{INVESTING}/indices/us-30-futures",
    "NKE": f"{INVESTING}/equities/nike",
    "CSI300": f"{INVESTING}/indices/csi300",
}
COMMODITY_CHART_LINKS = {
    "GOLD": f"{INVESTING}/commodities/gold",
    "SILVER": f"{INVESTING}/commodities/silver",
    "COPPER": f"{INVESTING}/commodities/copper",
    "WTI": f"{INVESTING}/commodities/crude-oil",
    "URANIUM_SPOT": f"{INVESTING}/commodities/uranium-futures",
    "DIESEL": f"{INVESTING}/commodities/heating-oil",
}
CRYPTO_CHART_LINKS = {
    "BTC": f"{INVESTING}/crypto/bitcoin",
    "ETH": f"{INVESTING}/crypto/ethereum",
    "SOL": f"{INVESTING}/crypto/solana",
    "ADA": f"{INVESTING}/crypto/cardano",
    "TON": f"{INVESTING}/crypto/toncoin",
    "SUI": f"{INVESTING}/crypto/sui",
    "ZEC": f"{INVESTING}/crypto/zcash",
    "NIGHT": f"{INVESTING}/crypto/midnight-network",
}
FX_CHART_LINKS = {
    ccy: f"{INVESTING}/currencies/usd-{ccy.lower()}"
    for ccy in ("CAD", "THB", "AUD", "COP", "EUR", "RUB", "KRW", "JPY")
}


def chart_link_attrs(url, label):
    """Anchor attributes for a tile that opens its live chart in a new tab."""
    return (f'href="{escape(url, quote=True)}" target="_blank" rel="noopener" '
            f'aria-label="{escape(label, quote=True)} live chart on Investing.com"')


MARKET_INDICES = {
    "^GSPC": {"label": "S&P 500", "short": "S&P CASH"},
    "^IXIC": {"label": "Nasdaq Composite", "short": "NASDAQ CASH"},
    "^DJI": {"label": "Dow Jones", "short": "DOW CASH"},
}

CRYPTO_BINANCE_PAIRS = {
    "BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT", "ADA": "ADAUSDT",
    "TON": "GRAMUSDT", "SUI": "SUIUSDT", "ZEC": "ZECUSDT", "NIGHT": "NIGHTUSDT",
}

# PERMANENT PRODUCT RULE — explicitly rejected by Novaire (2026-08-15):
# The five-lane daily product-voting module is retired. Never restore, rename,
# redesign, or regenerate it.
# These split strings keep the retired UI text out of generated/searchable copy.
RETIRED_HOME_MARKERS = (
    "Daily " + "Updog Vote",
    'id="' + 'updog-card"',
    "render" + "UpdogVotes",
    "UPDOG_" + "SUGGESTIONS",
    "UPDOG_" + "ACTION_STEPS",
    "handle" + "UpdogVote",
    "Daily product " + "senate",
)

# TEMPORARILY DISABLED PRODUCT RULE (2026-10-23): keep the browser's existing
# localStorage untouched so historical Keystone/action data can be restored
# later, but refuse to generate either UI until this explicit rule is changed.
DISABLED_HOME_MARKERS = (
    "Daily " + "Keystone",
    "Daily " + "Actions",
    'id="' + 'keystone-card"',
    'id="' + 'daily-actions-card"',
    "render" + "KeystonePriority",
    "render" + "ActionSteps",
)

CITIES = [
    {"name": "Bangkok",    "flag": "🇹🇭", "lat": 13.7563,  "lon": 100.5018, "tz_offset": 7},
    {"name": "Edmonton",   "flag": "🇨🇦", "lat": 53.5461,  "lon": -113.4938, "tz_offset": -6},
    {"name": "Medellín",   "flag": "🇨🇴", "lat": 6.2442,   "lon": -75.5812, "tz_offset": -5},
    {"name": "Montevideo", "flag": "🇺🇾", "lat": -34.9011, "lon": -56.1645, "tz_offset": -3},
]

# Tickers: use OTC/working variants where TSX.V tickers are unavailable on Yahoo
# FVL.V → hardcoded fallback (not on Yahoo Finance); MAXX.V → hardcoded fallback; VZLA.TO = TSX CAD; MOLY.V → fallback
HOLDINGS = [
    {"ticker": "HG.CN",  "display": "HG",    "name": "Hydrograph",         "shares": 10000, "currency": "CAD", "sector": "Graphene"},
    {"ticker": "GLO.TO", "display": "GLO",   "name": "Global Atomic",       "shares": 23000, "currency": "CAD", "sector": "Uranium"},
    {"ticker": "FVL.TO",  "display": "FVL",   "name": "FreeGold Ventures",   "shares": 10000, "currency": "CAD", "sector": "Gold"},
    {"ticker": "DML.TO", "display": "DML",   "name": "Denison",             "shares": 1000,  "currency": "CAD", "sector": "Uranium"},
    {"ticker": "BNNLF",  "display": "BNNLF", "name": "Bannerman Energy",    "shares": 1300,  "currency": "USD", "sector": "Uranium"},
    {"ticker": "MAXX.CN",  "display": "MAXX",  "name": "Power Mining Corp",   "shares": 2000,  "currency": "CAD", "sector": "Silver"},
    {"ticker": "TOM.V",  "display": "TOM",   "name": "Trinity One Metals",  "shares": 5000,  "currency": "CAD", "sector": "Silver"},
    {"ticker": "LOT.AX", "display": "LOT",   "name": "Lotus Resources",     "shares": 956,   "currency": "AUD", "sector": "Uranium"},
    {"ticker": "NAM.V",  "display": "NAM",   "name": "New Age Metals",      "shares": 3772,  "currency": "CAD", "sector": "Copper"},
    {"ticker": "PNPN.V", "display": "PNPN",  "name": "Power Nickel",        "shares": 1000,  "currency": "CAD", "sector": "Copper"},
    {"ticker": "SVE.V",  "display": "SVE",   "name": "Silver One",          "shares": 2000,  "currency": "CAD", "sector": "Silver"},
    {"ticker": "PEGA.V", "display": "PEGA",  "name": "Pegasus Uranium",     "shares": 20000, "currency": "CAD", "sector": "Uranium"},
    {"ticker": "CAPT.V", "display": "CAPT",  "name": "Capitan Silver",      "shares": 500,   "currency": "CAD", "sector": "Silver"},
    {"ticker": "VZLA.TO", "display": "VZLA",  "name": "Vizsla Silver",       "shares": 200,   "currency": "CAD", "sector": "Silver"},
    {"ticker": "AEU.AX", "display": "AEU",   "name": "Atomic Eagle",        "shares": 2027,  "currency": "AUD", "sector": "Uranium"},
    {"ticker": "AAG.V",  "display": "AAG",   "name": "Aftermath Silver",    "shares": 1000,  "currency": "CAD", "sector": "Copper"},
    {"ticker": "BQSSF",  "display": "BQSSF", "name": "Boss Energy",         "shares": 500,   "currency": "USD", "sector": "Uranium"},
    {"ticker": "EU.V",   "display": "EU",    "name": "Encore Energy",       "shares": 125,   "currency": "CAD", "sector": "Uranium"},
    {"ticker": "MOLY.TO", "display": "MOLY", "name": "GreenLand Resources", "shares": 5000, "currency": "CAD", "sector": "Molybdenum"},
]

# Never substitute an old remembered quote. Off-Yahoo holdings may use the
# current Google Sheet mark (visibly labelled as a fallback); otherwise show
# unavailable. A stale number is worse than no number on a signal dashboard.
FALLBACK_PRICES = {}

WEEKLY_IDEAS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weekly_ideas.json")
WEEKLY_IDEAS_HISTORY_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weekly_ideas_history.json")
WEEKLY_CATALYSTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "weekly_catalysts.json")


def _weekly_idea_aliases(idea):
    """Return normalized identifiers so renamed prior assets still collide."""
    aliases = set()
    values = [
        idea.get("symbol"), idea.get("ticker"), idea.get("name"),
        idea.get("canonical_key"), *(idea.get("aliases") or []),
    ]
    source_url = str(idea.get("source_url") or "")
    host_match = re.match(r"https?://(?:www\.)?([^/]+)", source_url, re.I)
    if host_match:
        values.append(host_match.group(1))
    for value in values:
        normalized = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()
        if normalized:
            aliases.add(normalized)
    return aliases


def _current_bangkok_monday(now=None):
    current = (now or datetime.now(BKK_TZ)).astimezone(BKK_TZ)
    return (current.date() - timedelta(days=current.weekday())).isoformat()


def load_weekly_ideas(now=None, ideas_path=WEEKLY_IDEAS_PATH,
                      history_path=WEEKLY_IDEAS_HISTORY_PATH):
    """Load a weekly slate without manufacturing freshness or scan results."""
    expected_as_of = _current_bangkok_monday(now)
    data = {}

    def rejected(reason, state="unverified"):
        print(f"  ⚠ Weekly asymmetric ideas rejected: {reason}")
        return {
            "schema_version": 1,
            "as_of": data.get("as_of"),
            "scan_status": data.get("scan_status"),
            "scan_state": state,
            "status_message": str(reason),
            "portfolio_note": (
                str(data.get("portfolio_note") or "")
                if data.get("schema_version") == 1 and data.get("scan_status") == "incomplete"
                else ""
            ),
            "ideas": [],
        }

    try:
        with open(ideas_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict) or not isinstance(data.get("ideas"), list):
            raise ValueError("invalid shape: ideas must be a list")
        if data.get("schema_version") != 1:
            raise ValueError("schema_version must be 1")
        if data.get("scan_status") != "completed":
            return rejected(data.get("status_message") or "scan_status is not completed")
        if not isinstance(data.get("scan_completed_at"), str):
            raise ValueError("scan_completed_at is required")
        try:
            edition_date = datetime.strptime(data.get("as_of", ""), "%Y-%m-%d").date()
            completed_at = datetime.fromisoformat(data["scan_completed_at"])
        except (TypeError, ValueError):
            raise ValueError("as_of and scan_completed_at must be ISO dates")
        if completed_at.tzinfo is None:
            raise ValueError("scan_completed_at must include a timezone")
        if not 0 <= (completed_at.astimezone(BKK_TZ).date() - edition_date).days <= 6:
            raise ValueError("scan_completed_at must belong to the edition week")

        evidence = data.get("evidence")
        if not isinstance(evidence, dict):
            raise ValueError("evidence is required")
        if not isinstance(evidence.get("methodology"), str) or not evidence["methodology"].strip():
            raise ValueError("evidence.methodology is required")
        if not isinstance(evidence.get("accounts_checked"), list) or not evidence["accounts_checked"]:
            raise ValueError("evidence.accounts_checked must be non-empty")
        if not isinstance(evidence.get("sources"), list) or not evidence["sources"]:
            raise ValueError("evidence.sources must be non-empty")
        for source in evidence["sources"]:
            if not isinstance(source, dict) or not source.get("url") or not source.get("checked_at"):
                raise ValueError("each evidence source requires url and checked_at")
        reviewed = evidence.get("candidates_reviewed")
        if not isinstance(reviewed, int) or isinstance(reviewed, bool) or reviewed < len(data["ideas"]):
            raise ValueError("evidence.candidates_reviewed must cover the published ideas")
        required_idea_fields = ("symbol", "name", "source_url", "thesis", "risk", "trigger")
        for idea in data["ideas"]:
            if not isinstance(idea, dict) or any(not str(idea.get(field) or "").strip() for field in required_idea_fields):
                raise ValueError(f"each idea requires {', '.join(required_idea_fields)}")

        with open(history_path, "r", encoding="utf-8") as f:
            history = json.load(f)
        historical = history.get("candidates", [])
        if not isinstance(historical, list):
            raise ValueError("invalid weekly idea history")

        if data.get("as_of") != expected_as_of:
            return rejected(
                f"stale completed scan from {data.get('as_of')!r}; expected {expected_as_of}",
                state="stale",
            )

        seen_aliases = set()
        for candidate in historical:
            seen_aliases.update(_weekly_idea_aliases(candidate))

        repeated = []
        edition_aliases = set()
        for idea in data["ideas"]:
            aliases = _weekly_idea_aliases(idea)
            if aliases & (seen_aliases | edition_aliases):
                repeated.append(idea.get("symbol") or idea.get("ticker") or idea.get("name") or "unknown")
            edition_aliases.update(aliases)
        if repeated:
            raise ValueError(f"repeated prior candidate(s): {', '.join(map(str, repeated))}")

        result = dict(data)
        result["scan_state"] = "ideas" if data["ideas"] else "completed_empty"
        result["status_message"] = "Verified completed weekly scan."
        return result
    except Exception as e:
        return rejected(e)


def weekly_scan_presentation(weekly):
    """Return honest status copy for the derived weekly scan state."""
    state = weekly.get("scan_state", "unverified")
    as_of = weekly.get("as_of")
    formatted_date = None
    if isinstance(as_of, str):
        try:
            formatted_date = datetime.strptime(as_of[:10], "%Y-%m-%d").strftime("%b %-d")
        except ValueError:
            pass

    formatted_completed_date = None
    scan_completed_at = weekly.get("scan_completed_at")
    if isinstance(scan_completed_at, str):
        try:
            formatted_completed_date = datetime.fromisoformat(scan_completed_at).astimezone(BKK_TZ).strftime("%b %-d")
        except ValueError:
            pass

    if state == "completed_empty":
        return {
            "label": f"Completed {formatted_completed_date}" if formatted_completed_date else "Completed scan",
            "empty_message": "No new candidate cleared the documented evidence, concentration, and asymmetry hurdles.",
        }
    if state == "ideas":
        return {
            "label": f"Completed {formatted_completed_date}" if formatted_completed_date else "Completed scan",
            "empty_message": "",
        }
    if state == "stale":
        return {
            "label": f"Stale · last completed {formatted_date}" if formatted_date else "Stale scan",
            "empty_message": "The last completed scan is stale. No current-week candidate claim is displayed.",
        }
    if weekly.get("scan_status") == "incomplete" and formatted_date:
        return {
            "label": f"Incomplete · {formatted_date}",
            "empty_message": weekly.get("status_message") or "Research is incomplete; no candidate claim is displayed.",
        }
    return {
        "label": "Scan unverified",
        "empty_message": "Nothing new. No verified scan is completed. No claim has been made.",
    }

HOLDINGS_MAP = {h["ticker"]: {"shares": h["shares"], "name": h["name"], "display": h.get("display", h["ticker"].split(".")[0])} for h in HOLDINGS}
SECTORS      = {h["ticker"]: h["sector"] for h in HOLDINGS}

SECOND_RENAISSANCE = {
    "channel_url": "https://www.youtube.com/channel/UC0-4nIbz6OCjUa08WO0-vFw",
    "episode_title": "How Stress Makes You Stronger (Hormesis Explained)",
    "episode_url": "https://www.youtube.com/watch?v=TUgELHZm6ZU",
    "thumbnail_url": "https://img.youtube.com/vi/TUgELHZm6ZU/hqdefault.jpg",
    "episode_blurb": "DeFleur and Novaire explore hormesis: why controlled stress — from exercise, fasting, sauna, cold exposure, Stoicism, psychedelics, and debate — can make biological, psychological, and civic systems stronger.",
}

INSTAGRAM_PROFILE_URL = "https://www.instagram.com/j.novaire/"
INSTAGRAM_LATEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instagram_latest.json")
SECOND_RENAISSANCE_FEED = (
    "https://www.youtube.com/feeds/videos.xml?"
    "channel_id=UC0-4nIbz6OCjUa08WO0-vFw"
)
YOUTUBE_LATEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "youtube_latest.json")


def _safe_int(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def load_latest_instagram():
    """Load the last publicly verified Instagram post; never invent a URL."""
    fallback = {
        "title": "Latest Instagram post",
        "url": INSTAGRAM_PROFILE_URL,
        "published_at": None,
        "views": None,
        "likes": None,
        "followers": None,
    }
    try:
        with open(INSTAGRAM_LATEST_PATH, "r", encoding="utf-8") as handle:
            cached = json.load(handle)
        if not cached.get("url", "").startswith("https://www.instagram.com/"):
            raise ValueError("unverified Instagram URL")
        return {**fallback, **cached}
    except Exception as exc:
        print(f"  ⚠ Latest Instagram cache unavailable: {exc}")
        return fallback


def fetch_live_instagram_metrics(item):
    """Fetch public Reel plays, likes and comments from Instagram's current GraphQL endpoints."""
    match = re.search(r"/(?:p|reel|reels)/([A-Za-z0-9_-]+)", item.get("url", ""))
    if not match:
        return item
    shortcode = match.group(1)
    try:
        session = requests.Session()
        session.headers.update({
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/138 Safari/537.36",
            "X-IG-App-ID": "936619743392459",
        })
        session.get("https://www.instagram.com/", timeout=20).raise_for_status()
        csrf = session.cookies.get("csrftoken", "")
        headers = {"X-CSRFToken": csrf, "Referer": item["url"]}
        variables = {
            "shortcode": shortcode,
            "__relay_internal__pv__PolarisAIGMMediaWebLabelEnabledrelayprovider": False,
        }
        response = session.post(
            "https://www.instagram.com/graphql/query",
            data={"doc_id": "27128499623469141", "variables": json.dumps(variables, separators=(",", ":"))},
            headers=headers, timeout=20,
        )
        response.raise_for_status()
        items = (((response.json().get("data") or {}).get("xdt_api__v1__media__shortcode__web_info") or {}).get("items") or [])
        if not items:
            return item
        media = items[0]
        owner = media.get("user") or {}
        if str(owner.get("pk") or owner.get("id") or "") != "5776730090" or owner.get("username") != "j.novaire":
            raise ValueError("Instagram media owner mismatch")
        current = {**item, "owner_id": "5776730090", "owner_username": "j.novaire", "likes": _safe_int(media.get("like_count"))}
        current["views"] = _safe_int(media.get("play_count") or media.get("view_count"))
        if current["views"] is None and (media.get("user") or {}).get("pk"):
            clips_vars = {"data": {"include_feed_video": True, "page_size": 12, "target_user_id": str(media["user"]["pk"])}}
            clips = session.post(
                "https://www.instagram.com/graphql/query",
                data={"doc_id": "27234427476213202", "variables": json.dumps(clips_vars, separators=(",", ":"))},
                headers=headers, timeout=20,
            )
            clips.raise_for_status()
            edges = (((clips.json().get("data") or {}).get("xdt_api__v1__clips__user__connection_v2") or {}).get("edges") or [])
            for edge in edges:
                candidate = (edge.get("node") or {}).get("media") or {}
                if candidate.get("code") == shortcode:
                    current["views"] = _safe_int(candidate.get("play_count") or candidate.get("view_count"))
                    current["likes"] = _safe_int(candidate.get("like_count")) or current["likes"]
                    break
        missing = [label for field, label in (("views", "views"), ("likes", "likes")) if current.get(field) is None]
        current["metrics_status"] = (f"Instagram does not expose public {' and '.join(missing)} here" if missing else "public metrics available")
        return current
    except Exception as exc:
        print(f"  ⚠ Live Instagram metrics unavailable; using verified cache: {exc}")
        return item


SOCIAL_VIDEO_MAX_AGE_DAYS = 30


def parse_social_published_at(value):
    """Parse ISO timestamps or YouTube's 'Sep 26, 2026' dates to aware UTC datetimes."""
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        parsed = None
        for fmt in ("%b %d, %Y", "%B %d, %Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def social_video_archived(item, now=None, max_age_days=SOCIAL_VIDEO_MAX_AGE_DAYS):
    """True when a video's publish date is known and older than the display window."""
    if not item:
        return False
    published = parse_social_published_at(item.get("published_at"))
    if published is None:
        return False
    current = now or datetime.now(timezone.utc)
    return current - published > timedelta(days=max_age_days)


def load_latest_youtube(path=YOUTUBE_LATEST_PATH):
    """Load the last fully verified clip and episode; never regress to metricless placeholders."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        for key in ("clip", "episode"):
            item = data.get(key) or {}
            if not str(item.get("url") or "").startswith("https://www.youtube.com/watch?v="):
                raise ValueError(f"invalid cached YouTube {key} URL")
            if not item.get("title") or _safe_int(item.get("views")) is None or _safe_int(item.get("likes")) is None:
                raise ValueError(f"incomplete cached YouTube {key} metrics")
        return data
    except Exception as exc:
        print(f"  ⚠ Verified YouTube cache unavailable: {exc}")
        return {}


def save_latest_youtube(data, path=YOUTUBE_LATEST_PATH):
    """Atomically save only a complete two-card YouTube snapshot."""
    payload = {"verified_at": datetime.now(timezone.utc).isoformat()}
    for key in ("clip", "episode"):
        item = dict(data.get(key) or {})
        if not str(item.get("url") or "").startswith("https://www.youtube.com/watch?v="):
            raise ValueError(f"refusing invalid YouTube {key} URL")
        item["views"] = _safe_int(item.get("views"))
        item["likes"] = _safe_int(item.get("likes"))
        if not item.get("title") or item["views"] is None or item["likes"] is None:
            raise ValueError(f"refusing incomplete YouTube {key} metrics")
        payload[key] = item
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.replace(temp_path, path)


def fetch_youtube_watch_metrics(item):
    """Refresh public views/likes from the watch page when RSS is stale or unavailable."""
    if not item or not str(item.get("url") or "").startswith("https://www.youtube.com/watch?v="):
        return item
    try:
        response = requests.get(
            item["url"],
            headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en-US,en;q=0.9"},
            timeout=15,
        )
        response.raise_for_status()
        page = response.text
        view_match = re.search(
            r'"videoViewCountRenderer"\s*:\s*\{.*?"viewCount"\s*:\s*\{\s*"simpleText"\s*:\s*"([0-9,]+)',
            page,
            re.S,
        )
        like_match = re.search(r'like this video along with ([0-9,]+)', page, re.I)
        if not like_match:
            like_match = re.search(r'"accessibilityText"\s*:\s*"([0-9,]+) likes"', page, re.I)
        refreshed = dict(item)
        if view_match:
            refreshed["views"] = _safe_int(view_match.group(1).replace(",", ""))
        if like_match:
            refreshed["likes"] = _safe_int(like_match.group(1).replace(",", ""))
        return refreshed
    except Exception as exc:
        print(f"  ⚠ YouTube watch metrics unavailable for {item.get('url')}: {exc}")
        return item


def fetch_latest_novaire_content():
    """Fetch both verified YouTube channels and the newest Instagram media."""
    try:
        snapshot = discover_social()
        youtube = snapshot["youtube"]
        return {
            "instagram": snapshot["instagram"],
            "second_renaissance": youtube["second_renaissance"],
            "j_novaire": youtube["j_novaire"],
            "clip": youtube["second_renaissance"].get("short") or youtube["second_renaissance"].get("video"),
            "episode": youtube["second_renaissance"].get("video"),
        }
    except Exception as exc:
        print(f"  ⚠ Automated social discovery unavailable; using legacy verified cache: {exc}")
    instagram = fetch_live_instagram_metrics(load_latest_instagram())
    instagram.update({
        "title": os.getenv("IG_LATEST_TITLE", instagram["title"]),
        "url": os.getenv("IG_LATEST_URL", instagram["url"]),
        "views": _safe_int(os.getenv("IG_LATEST_VIEWS")) if os.getenv("IG_LATEST_VIEWS") else instagram.get("views"),
        "likes": _safe_int(os.getenv("IG_LATEST_LIKES")) if os.getenv("IG_LATEST_LIKES") else instagram.get("likes"),
        "comments": _safe_int(os.getenv("IG_LATEST_COMMENTS")) if os.getenv("IG_LATEST_COMMENTS") else instagram.get("comments"),
        "followers": _safe_int(os.getenv("IG_FOLLOWERS")) if os.getenv("IG_FOLLOWERS") else instagram.get("followers"),
    })
    youtube_cache = load_latest_youtube()
    result = {
        "clip": youtube_cache.get("clip"),
        "episode": youtube_cache.get("episode") or {
            "title": SECOND_RENAISSANCE["episode_title"],
            "url": SECOND_RENAISSANCE["episode_url"],
            "views": None,
            "likes": None,
        },
        "instagram": instagram,
    }
    try:
        response = requests.get(
            SECOND_RENAISSANCE_FEED,
            headers={"User-Agent": "NovaireSignal/1.0"},
            timeout=10,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "xml")
        entries = []
        for entry in soup.find_all("entry"):
            video_id = entry.find("yt:videoId") or entry.find("videoId")
            title = entry.find("title")
            description = entry.find("media:description") or entry.find("description")
            stats = entry.find("media:statistics") or entry.find("statistics")
            rating = entry.find("media:starRating") or entry.find("starRating")
            if not video_id or not title:
                continue
            entries.append({
                "title": title.get_text(strip=True),
                "url": f"https://www.youtube.com/watch?v={video_id.get_text(strip=True)}",
                "views": _safe_int(stats.get("views")) if stats else None,
                "likes": _safe_int(rating.get("count")) if rating else None,
                "description": description.get_text(" ", strip=True) if description else "",
            })

        if entries:
            result["clip"] = next(
                (item for item in entries if "this clip comes from" in item["description"].lower()),
                entries[0],
            )
            result["episode"] = next(
                (item for item in entries if item["url"] == SECOND_RENAISSANCE["episode_url"]),
                result["episode"],
            )
    except Exception as exc:
        print(f"  ⚠ Latest Novaire social feed unavailable: {exc}")

    # RSS discovery and watch-page metrics fail independently. Preserve cached
    # metrics for the same video, then refresh each public watch page directly.
    for key in ("clip", "episode"):
        item = result.get(key)
        cached_item = youtube_cache.get(key) or {}
        if item and item.get("url") == cached_item.get("url"):
            for metric in ("views", "likes"):
                if _safe_int(item.get(metric)) is None:
                    item[metric] = _safe_int(cached_item.get(metric))
        result[key] = fetch_youtube_watch_metrics(item)
    try:
        save_latest_youtube(result)
    except Exception as exc:
        print(f"  ⚠ YouTube cache not updated; preserving prior verified snapshot: {exc}")
    result["second_renaissance"] = {
        "name": "The Second Renaissance", "url": SECOND_RENAISSANCE["channel_url"],
        "video": result.get("episode"), "short": result.get("clip"),
        "verified_at": youtube_cache.get("verified_at"),
    }
    result["j_novaire"] = {
        "name": "J.Novaire", "url": SOCIAL_CHANNELS["j_novaire"]["url"],
        "video": None, "short": None, "verified_at": None,
        "video_status": "Discovery unavailable", "short_status": "Discovery unavailable",
    }
    return result

# Portfolio basis stats (from spreadsheet)
PORT_BASIS_CAD = 99_234.14
PORT_ATH       = 113_522
PORT_ROI_ABS   = 24_660.95

# ── Radar Moonshots — discovery subreddits (max 5 lines, refreshes every build) ──
RADAR_MOONSHOT_SUBS = [
    # Crypto moonshots & new projects
    ("CryptoMoonShots", "crypto"),
    ("altcoins",        "crypto"),
    ("defi",            "crypto"),
    # Micro cap resource plays
    ("uranium",         "resource"),
    ("SilverSqueeze",   "resource"),
    ("MiningStocks",    "resource"),
    ("pennystocks",     "resource"),
]

RADAR_CRYPTO_KEYWORDS  = {"coin","token","crypto","blockchain","gem","defi","layer","launch","project","airdrop","protocol","nft","dao","yield","swap","staking","presale","altcoin","bull","pump"}
RADAR_RESOURCE_KEYWORDS = {"stock","mining","uranium","silver","gold","exploration","drill","cap","copper","lithium","junior","ounce","resource","deposit","mineral","graphene","platinum","vanadium","zinc"}

RADAR_STATIC_FALLBACK = [
    {"title": "New AI crypto infrastructure projects launching weekly — scan r/CryptoMoonShots daily for sub-$50M cap gems.", "source": ""},
    {"title": "Uranium junior with high-grade Athabasca drill results — discovery risk priced in, asymmetric upside.", "source": ""},
    {"title": "Silver micro cap with Nevada exploration license — $500-1K starter position ahead of resource estimate.", "source": ""},
    {"title": "Critical minerals ETF rotation incoming — scout early-stage graphene and lithium plays under $200M cap.", "source": ""},
    {"title": "DeFi protocol with real yield and sub-$10M TVL — early entry before any major exchange listing.", "source": ""},
]

def fetch_fed_signal():
    """Official Fed meeting facts plus separately maintained FedWatch values."""
    today = datetime.now(timezone.utc).date()
    official = get_fed_data(today=today)
    fomc_date = datetime.fromisoformat(official["next_meeting_date"]).date()
    last_date = datetime.fromisoformat(official["last_meeting_date"]).date()
    # Decisions land 14:00 ET = ~03:00 Bangkok the next day, so the decision "day" spans both dates.
    bkk_today = datetime.now(ZoneInfo("Asia/Bangkok")).date()
    meeting_day = (0 <= (bkk_today - last_date).days <= 1) or fomc_date in (today, bkk_today)
    try:
        odds = fetch_next_meeting_odds(fomc_date)
    except Exception as error:
        print(f"    ⚠️ Fed odds unavailable: {error}")
        odds = None
    return official | {
        "days_until": (fomc_date - today).days,
        "meeting_day": meeting_day,
        "odds": odds,
        "hold_pct": 24.2,
        "cut_25bps_pct": 0,
    }


def fetch_top5_economies():
    """Top 5 economies by GDP nominal. Hardcoded — update quarterly."""
    return [
        {"country": "USA",     "flag": "\U0001f1fa\U0001f1f8", "gdp": "$28.8T", "per_capita": "$85,370", "inflation": "2.8%", "gdp_qoq": "+0.7%", "gdp_yoy": "+2.1%"},
        {"country": "China",   "flag": "\U0001f1e8\U0001f1f3", "gdp": "$18.5T", "per_capita": "$13,140", "inflation": "0.7%", "gdp_qoq": "+1.4%", "gdp_yoy": "+4.5%"},
        {"country": "Germany", "flag": "\U0001f1e9\U0001f1ea", "gdp": "$4.6T",  "per_capita": "$54,290", "inflation": "2.3%", "gdp_qoq": "+0.3%", "gdp_yoy": "+0.2%"},
        {"country": "Japan",   "flag": "\U0001f1ef\U0001f1f5", "gdp": "$4.2T",  "per_capita": "$33,950", "inflation": "3.6%", "gdp_qoq": "+0.3%", "gdp_yoy": "+0.1%"},
        {"country": "India",   "flag": "\U0001f1ee\U0001f1f3", "gdp": "$3.9T",  "per_capita": "$2,730",  "inflation": "4.3%", "gdp_qoq": "+1.8%", "gdp_yoy": "+7.8%"},
    ]


def fetch_radar_moonshots():
    """Fetch top 5 moonshot ideas from Reddit — new crypto projects + micro cap resource plays under $1B."""
    now    = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=24)
    posts  = {"crypto": [], "resource": []}

    for sub, category in RADAR_MOONSHOT_SUBS:
        try:
            r = requests.get(
                f"https://www.reddit.com/r/{sub}/hot.json?limit=15",
                headers={"User-Agent": "NovaireSignal/1.0"},
                timeout=8,
            )
            for post in r.json().get("data", {}).get("children", []):
                d       = post.get("data", {})
                created = datetime.fromtimestamp(d.get("created_utc", 0), tz=timezone.utc)
                title   = (d.get("title") or "").strip()
                score   = d.get("score", 0)
                kws     = RADAR_CRYPTO_KEYWORDS if category == "crypto" else RADAR_RESOURCE_KEYWORDS
                relevant = any(kw in title.lower() for kw in kws)
                if (created >= cutoff and not d.get("stickied")
                        and len(title) > 25 and score >= 5 and relevant):
                    posts[category].append({
                        "title":  title[:130] + ("\u2026" if len(title) > 130 else ""),
                        "score":  score,
                        "source": f"r/{sub}",
                    })
        except Exception:
            pass

    # Sort each bucket by score desc, pick top 1 per category
    crypto_top   = sorted(posts["crypto"],   key=lambda x: x["score"], reverse=True)[:1]
    resource_top = sorted(posts["resource"], key=lambda x: x["score"], reverse=True)[:1]

    return {
        "crypto":   crypto_top   if crypto_top   else RADAR_STATIC_FALLBACK[:1],
        "resource": resource_top if resource_top else RADAR_STATIC_FALLBACK[3:4],
    }

WEATHER_CODES = {
    0: "Clear Sky ☀️", 1: "Mainly Clear 🌤", 2: "Partly Cloudy ⛅", 3: "Overcast ☁️",
    45: "Foggy 🌫", 48: "Icy Fog 🌫", 51: "Light Drizzle 🌦", 53: "Drizzle 🌦",
    55: "Heavy Drizzle 🌧", 61: "Slight Rain 🌧", 63: "Rain 🌧", 65: "Heavy Rain 🌧",
    71: "Slight Snow 🌨", 73: "Snow 🌨", 75: "Heavy Snow ❄️", 77: "Snow Grains 🌨",
    80: "Showers 🌦", 81: "Showers 🌦", 82: "Violent Showers ⛈", 85: "Slight Snow ❄️",
    86: "Heavy Snow ❄️", 95: "Thunderstorm ⛈", 96: "Thunderstorm ⛈", 99: "Thunderstorm ⛈",
}

ZODIAC_SIGNS = [
    {"cutoff": (1, 19),  "name": "Capricorn",   "symbol": "♑", "range": "Dec 22 – Jan 19", "desc": "Disciplined, ambitious, and patient — Capricorns build empires one brick at a time."},
    {"cutoff": (2, 18),  "name": "Aquarius",    "symbol": "♒", "range": "Jan 20 – Feb 18", "desc": "Innovative, independent, and humanitarian — forward-thinking visionaries who value freedom."},
    {"cutoff": (3, 20),  "name": "Pisces",      "symbol": "♓", "range": "Feb 19 – Mar 20", "desc": "Intuitive, compassionate, and creative — Pisces feel the currents others cannot see."},
    {"cutoff": (4, 19),  "name": "Aries",       "symbol": "♈", "range": "Mar 21 – Apr 19", "desc": "Bold, energetic, and pioneering — Aries charge headfirst into new territory."},
    {"cutoff": (5, 20),  "name": "Taurus",      "symbol": "♉", "range": "Apr 20 – May 20", "desc": "Steadfast, practical, and patient — Taurus builds lasting value through consistency."},
    {"cutoff": (6, 20),  "name": "Gemini",      "symbol": "♊", "range": "May 21 – Jun 20", "desc": "Curious, adaptable, and communicative — Gemini see every angle of the picture."},
    {"cutoff": (7, 22),  "name": "Cancer",      "symbol": "♋", "range": "Jun 21 – Jul 22", "desc": "Intuitive, nurturing, and protective — Cancer builds fortresses of loyalty."},
    {"cutoff": (8, 22),  "name": "Leo",         "symbol": "♌", "range": "Jul 23 – Aug 22", "desc": "Charismatic, bold, and generous — Leo commands the room and inspires the crowd."},
    {"cutoff": (9, 22),  "name": "Virgo",       "symbol": "♍", "range": "Aug 23 – Sep 22", "desc": "Analytical, precise, and dedicated — Virgo optimizes everything they touch."},
    {"cutoff": (10, 22), "name": "Libra",       "symbol": "♎", "range": "Sep 23 – Oct 22", "desc": "Balanced, diplomatic, and aesthetic — Libra seeks harmony in all things."},
    {"cutoff": (11, 21), "name": "Scorpio",     "symbol": "♏", "range": "Oct 23 – Nov 21", "desc": "Intense, perceptive, and transformative — Scorpio sees what others hide."},
    {"cutoff": (12, 21), "name": "Sagittarius", "symbol": "♐", "range": "Nov 22 – Dec 21", "desc": "Adventurous, optimistic, and philosophical — Sagittarians seek truth beyond the horizon."},
]

# SAT/GRE Word of the Day (rotates daily, not in Novaire's 2011 deck)
SAT_WORDS = [
    {"word": "acrimony", "def": "bitterness or ill feeling", "sentence": "The acrimony between the two factions made any compromise impossible."},
    {"word": "alacrity", "def": "brisk and cheerful readiness", "sentence": "She accepted the challenge with alacrity, eager to prove her worth."},
    {"word": "ameliorate", "def": "to make something bad better", "sentence": "The new policies were designed to ameliorate the housing crisis."},
    {"word": "anachronism", "def": "something out of its proper time", "sentence": "His formal manners seemed an anachronism in the casual startup culture."},
    {"word": "anathema", "def": "something intensely disliked or loathed", "sentence": "Passive investing was anathema to the active fund managers."},
    {"word": "antithesis", "def": "the exact opposite", "sentence": "His reckless spending was the antithesis of prudent financial planning."},
    {"word": "apocryphal", "def": "of doubtful authenticity", "sentence": "The apocryphal story of his early failures became part of corporate legend."},
    {"word": "approbation", "def": "approval or praise", "sentence": "The strategy won the approbation of even the most skeptical board members."},
    {"word": "ascetic", "def": "characterized by severe self-discipline", "sentence": "He lived an ascetic life, reinvesting every dollar into his portfolio."},
    {"word": "bellicose", "def": "demonstrating aggression and willingness to fight", "sentence": "The bellicose rhetoric from both nations rattled global markets."},
    {"word": "bombastic", "def": "high-sounding but with little meaning", "sentence": "His bombastic predictions rarely materialized into actual returns."},
    {"word": "cacophony", "def": "a harsh, discordant mixture of sounds", "sentence": "The cacophony of conflicting analyst opinions left investors confused."},
    {"word": "capricious", "def": "given to sudden changes of mood or behavior", "sentence": "The capricious nature of the market punished those without conviction."},
    {"word": "castigate", "def": "to reprimand severely", "sentence": "The CEO was castigated by shareholders for the failed acquisition."},
    {"word": "circumspect", "def": "wary and unwilling to take risks", "sentence": "A circumspect approach to leverage saved them during the crash."},
    {"word": "clandestine", "def": "kept secret or done secretively", "sentence": "The clandestine meetings between executives raised suspicions."},
    {"word": "cogent", "def": "clear, logical, and convincing", "sentence": "He presented a cogent argument for increasing exposure to uranium."},
    {"word": "commensurate", "def": "corresponding in size or degree", "sentence": "The risk must be commensurate with the potential reward."},
    {"word": "compendium", "def": "a collection of concise but detailed information", "sentence": "The annual report served as a compendium of market insights."},
    {"word": "conflagration", "def": "an extensive fire; a conflict or war", "sentence": "The conflagration in the bond market spread to equities within hours."},
    {"word": "conundrum", "def": "a confusing and difficult problem", "sentence": "The Fed faced a conundrum: raise rates and crash markets, or let inflation run."},
    {"word": "corroborate", "def": "to confirm or give support to", "sentence": "The earnings report corroborated the thesis of accelerating growth."},
    {"word": "deleterious", "def": "causing harm or damage", "sentence": "The deleterious effects of inflation eroded purchasing power silently."},
    {"word": "diatribe", "def": "a forceful and bitter verbal attack", "sentence": "His diatribe against central bank policy went viral on financial Twitter."},
    {"word": "dichotomy", "def": "a division into two contrasting things", "sentence": "The dichotomy between public optimism and private pessimism was striking."},
    {"word": "diffident", "def": "modest or shy because of lack of self-confidence", "sentence": "Despite his success, he remained diffident about his market timing abilities."},
    {"word": "ebullient", "def": "cheerful and full of energy", "sentence": "The ebullient mood on the trading floor suggested a strong close."},
    {"word": "efficacious", "def": "successful in producing a desired result", "sentence": "The stimulus proved efficacious in averting a deeper recession."},
    {"word": "egregious", "def": "outstandingly bad; shocking", "sentence": "The egregious accounting fraud destroyed decades of shareholder value."},
    {"word": "enervate", "def": "to drain of energy or vitality", "sentence": "The prolonged bear market enervated even the most bullish investors."},
    {"word": "ephemeral", "def": "lasting for a very short time", "sentence": "The rally proved ephemeral, fading by the afternoon session."},
    {"word": "equanimity", "def": "mental calmness in difficult situations", "sentence": "He faced the market crash with remarkable equanimity."},
    {"word": "esoteric", "def": "intended for only a small group with specialized knowledge", "sentence": "The esoteric derivatives strategy was understood by few on the desk."},
    {"word": "exacerbate", "def": "to make a problem worse", "sentence": "The tariffs only exacerbated the supply chain disruptions."},
    {"word": "exigent", "def": "pressing; demanding immediate attention", "sentence": "The exigent liquidity crisis required overnight intervention."},
    {"word": "fastidious", "def": "very attentive to detail", "sentence": "His fastidious record-keeping saved him during the audit."},
    {"word": "feckless", "def": "lacking initiative or strength of character", "sentence": "The feckless response to early warning signs proved costly."},
    {"word": "frenetic", "def": "fast and energetic but disorganized", "sentence": "The frenetic trading during expiration week tested everyone's nerves."},
    {"word": "garrulous", "def": "excessively talkative", "sentence": "The garrulous analyst buried the key insight in an hour of rambling."},
    {"word": "gregarious", "def": "fond of company; sociable", "sentence": "His gregarious nature made him a natural at investor conferences."},
    {"word": "harbinger", "def": "a person or thing that signals something to come", "sentence": "The inverted yield curve was a harbinger of the recession ahead."},
    {"word": "hegemony", "def": "leadership or dominance over others", "sentence": "America's economic hegemony faces new challenges from the East."},
    {"word": "hubris", "def": "excessive pride or self-confidence", "sentence": "His hubris blinded him to the risks accumulating in his portfolio."},
    {"word": "iconoclast", "def": "a person who attacks cherished beliefs", "sentence": "The iconoclast fund manager shorted every market darling."},
    {"word": "implacable", "def": "unable to be appeased or placated", "sentence": "The implacable march of inflation demanded a policy response."},
    {"word": "inchoate", "def": "just begun and not fully formed", "sentence": "The inchoate recovery showed signs of fragility."},
    {"word": "inexorable", "def": "impossible to stop or prevent", "sentence": "The inexorable rise of AI would reshape every sector."},
    {"word": "insidious", "def": "proceeding harmfully in a gradual way", "sentence": "The insidious creep of fees compounded into massive losses over time."},
    {"word": "intransigent", "def": "unwilling to change one's views", "sentence": "The intransigent stance of both parties prolonged the debt ceiling crisis."},
    {"word": "invective", "def": "insulting or abusive language", "sentence": "The earnings call devolved into invective between the CEO and analysts."},
    {"word": "laconic", "def": "using very few words", "sentence": "His laconic investment thesis fit on a single index card."},
    {"word": "lassitude", "def": "a state of physical or mental weariness", "sentence": "A strange lassitude settled over markets during the summer doldrums."},
    {"word": "magnanimous", "def": "generous or forgiving", "sentence": "The magnanimous offer to renegotiate terms surprised everyone."},
    {"word": "mendacious", "def": "not telling the truth; lying", "sentence": "The mendacious earnings projections eventually caught up with them."},
    {"word": "mercurial", "def": "subject to sudden changes of mood", "sentence": "The mercurial founder was brilliant but impossible to predict."},
    {"word": "munificent", "def": "larger or more generous than usual", "sentence": "The munificent dividend attracted income-focused investors."},
    {"word": "nascent", "def": "just beginning to develop", "sentence": "The nascent bull market showed increasing signs of strength."},
    {"word": "nebulous", "def": "unclear, vague, or ill-defined", "sentence": "The company's growth strategy remained frustratingly nebulous."},
    {"word": "nefarious", "def": "wicked or criminal", "sentence": "The nefarious scheme to manipulate prices was uncovered by regulators."},
    {"word": "obfuscate", "def": "to make obscure or unclear", "sentence": "The complex footnotes seemed designed to obfuscate the true liabilities."},
    {"word": "obstinate", "def": "stubbornly refusing to change", "sentence": "His obstinate faith in the thesis paid off after three painful years."},
    {"word": "onerous", "def": "involving heavy obligations", "sentence": "The onerous debt covenants restricted the company's flexibility."},
    {"word": "ostentatious", "def": "designed to impress or attract notice", "sentence": "The ostentatious headquarters stood in contrast to their frugal claims."},
    {"word": "panacea", "def": "a solution for all problems", "sentence": "Rate cuts were not a panacea for structural economic issues."},
    {"word": "parsimonious", "def": "excessively unwilling to spend money", "sentence": "The parsimonious allocation to growth stocks hurt returns."},
    {"word": "paucity", "def": "the presence of something in small quantities", "sentence": "The paucity of quality assets drove investors into riskier bets."},
    {"word": "perfidious", "def": "deceitful and untrustworthy", "sentence": "The perfidious partner had been skimming profits for years."},
    {"word": "perspicacious", "def": "having a ready insight into things", "sentence": "The perspicacious analyst spotted the accounting irregularities early."},
    {"word": "petulant", "def": "childishly sulky or bad-tempered", "sentence": "His petulant response to criticism damaged his credibility."},
    {"word": "platitude", "def": "a remark used too often to be interesting", "sentence": "The CEO's letter was full of platitudes about stakeholder value."},
    {"word": "plethora", "def": "an excess or overabundance", "sentence": "The plethora of new ETFs made selection increasingly difficult."},
    {"word": "portentous", "def": "of great importance; ominous", "sentence": "The portentous decline in leading indicators worried strategists."},
    {"word": "precipitous", "def": "dangerously high or steep; sudden", "sentence": "The precipitous drop in oil prices caught everyone off guard."},
    {"word": "prescient", "def": "having knowledge of events before they happen", "sentence": "Her prescient call on the housing bubble made her reputation."},
    {"word": "profligate", "def": "recklessly extravagant or wasteful", "sentence": "The profligate spending eventually bankrupted the enterprise."},
    {"word": "propitious", "def": "favorable; giving a good chance of success", "sentence": "Conditions were propitious for a sector rotation into value."},
    {"word": "prosaic", "def": "lacking imagination; dull", "sentence": "The prosaic quarterly update contained no surprises."},
    {"word": "pugnacious", "def": "eager to fight or argue", "sentence": "The pugnacious hedge fund manager relished confrontation."},
    {"word": "quagmire", "def": "a difficult or precarious situation", "sentence": "The regulatory quagmire delayed the merger by eighteen months."},
    {"word": "quixotic", "def": "extremely idealistic; unrealistic", "sentence": "His quixotic goal of beating the market every year set him up for failure."},
    {"word": "recalcitrant", "def": "having an obstinately uncooperative attitude", "sentence": "The recalcitrant board refused to consider any takeover offer."},
    {"word": "redoubtable", "def": "formidable, especially as an opponent", "sentence": "The redoubtable competitor forced them to innovate or die."},
    {"word": "refractory", "def": "resistant to a process or treatment", "sentence": "Inflation proved refractory to traditional monetary policy tools."},
    {"word": "repudiate", "def": "to refuse to accept or be associated with", "sentence": "The new management repudiated the aggressive accounting of their predecessors."},
    {"word": "sagacious", "def": "having keen mental discernment", "sentence": "The sagacious investor saw opportunity where others saw only risk."},
    {"word": "salient", "def": "most noticeable or important", "sentence": "The salient point was buried on page forty-seven of the prospectus."},
    {"word": "sardonic", "def": "grimly mocking or cynical", "sentence": "His sardonic commentary on market euphoria proved prophetic."},
    {"word": "specious", "def": "superficially plausible but actually wrong", "sentence": "The specious argument for infinite valuations collapsed with rates."},
    {"word": "spurious", "def": "not genuine; false", "sentence": "The spurious correlation led many astray in their analysis."},
    {"word": "strident", "def": "loud and harsh; presenting a point forcefully", "sentence": "The strident warnings from bears were ignored until too late."},
    {"word": "supercilious", "def": "behaving as if one is superior to others", "sentence": "The supercilious dismissal of retail investors backfired spectacularly."},
    {"word": "surreptitious", "def": "kept secret because it would be disapproved of", "sentence": "The surreptitious stock sales by insiders preceded the crash."},
    {"word": "taciturn", "def": "reserved or uncommunicative", "sentence": "The taciturn value investor let his returns speak for him."},
    {"word": "temerity", "def": "excessive confidence or boldness", "sentence": "He had the temerity to short the most crowded trade in decades."},
    {"word": "tenuous", "def": "very weak or slight", "sentence": "The tenuous connection between policy and outcomes frustrated everyone."},
    {"word": "trenchant", "def": "vigorous or incisive in expression", "sentence": "Her trenchant analysis cut through the noise to the core issue."},
    {"word": "truculent", "def": "eager to argue or fight; aggressively defiant", "sentence": "The truculent response to regulators only intensified scrutiny."},
    {"word": "ubiquitous", "def": "present everywhere", "sentence": "The ubiquitous presence of passive funds reshaped market dynamics."},
    {"word": "untenable", "def": "not able to be maintained or defended", "sentence": "The valuation became untenable once growth decelerated."},
    {"word": "vacuous", "def": "having or showing a lack of thought or intelligence", "sentence": "The vacuous commentary offered nothing actionable."},
    {"word": "venal", "def": "susceptible to bribery; corrupt", "sentence": "The venal officials were paid to look the other way."},
    {"word": "vicissitude", "def": "a change of circumstances, typically unwelcome", "sentence": "The vicissitudes of the market humbled even the most confident."},
    {"word": "vitriolic", "def": "filled with bitter criticism", "sentence": "The vitriolic short report wiped out a third of the market cap."},
    {"word": "volatile", "def": "liable to change rapidly and unpredictably", "sentence": "The volatile price action shook out weak hands."},
    {"word": "voracious", "def": "wanting great quantities of something", "sentence": "His voracious appetite for information gave him an edge."},
    {"word": "zealous", "def": "showing great energy or enthusiasm", "sentence": "The zealous pursuit of alpha drove excessive risk-taking."},
]

THAI_WORDS = [
    {"thai": "กำลอม (kam-lom)",           "meaning": "speculate — taking calculated risks for potential gains"},
    {"thai": "สบาย (sa-baai)",            "meaning": "comfortable, easy, relaxed — the Thai ideal of wellbeing"},
    {"thai": "เงิน (ngern)",              "meaning": "money / silver — the same word covers both in Thai"},
    {"thai": "ใจเย็น (jai-yen)",          "meaning": "cool heart — stay calm, don't panic"},
    {"thai": "ไม่เป็นไร (mai-pen-rai)",   "meaning": "never mind, no worries — the Thai spirit of ease"},
    {"thai": "มีโอกาส (mee-o-gard)",      "meaning": "there is an opportunity — seize the moment"},
    {"thai": "ขยัน (kha-yan)",            "meaning": "hardworking, diligent — a virtue deeply respected"},
    {"thai": "อดทน (ot-ton)",             "meaning": "patient, endure — the long-game mindset"},
    {"thai": "กล้าหาญ (gla-harn)",        "meaning": "brave, courageous — bold in the face of uncertainty"},
    {"thai": "ความสำเร็จ (kwaam-sam-ret)","meaning": "success, achievement — the destination"},
    {"thai": "ตลาด (ta-lard)",            "meaning": "market — where opportunity and risk converge"},
    {"thai": "ทอง (tong)",               "meaning": "gold — precious metal and lucky color in Thai culture"},
    {"thai": "ฝัน (fan)",               "meaning": "dream — the vision that drives you forward"},
    {"thai": "ชีวิต (chee-wit)",          "meaning": "life — make it count"},
    {"thai": "พอใจ (por-jai)",            "meaning": "satisfied, content — knowing when enough is enough"},
    {"thai": "เป้าหมาย (pao-mai)",        "meaning": "goal, target — what you're aiming at"},
    {"thai": "ความเสี่ยง (kwaam-siang)",   "meaning": "risk — the price of opportunity"},
    {"thai": "กำไร (gam-rai)",            "meaning": "profit, gain — the reward for good judgment"},
    {"thai": "สำเร็จ (sam-ret)",          "meaning": "to succeed, accomplish — to reach the summit"},
    {"thai": "นักลงทุน (nak-long-tun)",   "meaning": "investor — one who plants seeds for the future"},
    {"thai": "อนาคต (a-na-kot)",          "meaning": "future — the horizon you're always moving toward"},
    {"thai": "เวลา (way-la)",             "meaning": "time — the most precious and non-renewable resource"},
    {"thai": "ทำงาน (tham-ngan)",         "meaning": "to work — the engine of all progress"},
    {"thai": "แข็งแกร่ง (kaeng-graeng)", "meaning": "strong, resilient — built for adversity"},
    {"thai": "เรียนรู้ (rian-roo)",       "meaning": "to learn — the compounding asset of the mind"},
    {"thai": "ความจริง (kwaam-jing)",     "meaning": "truth, reality — what matters in the long run"},
    {"thai": "ปัญญา (pan-ya)",           "meaning": "wisdom — knowledge applied with discernment"},
    {"thai": "สมดุล (som-dun)",           "meaning": "balance — the key to sustainable growth"},
    {"thai": "พัฒนา (pat-ta-na)",         "meaning": "develop, progress — always moving forward"},
    {"thai": "เริ่มต้น (rerm-ton)",       "meaning": "to begin, start — the hardest and most important step"},
]

SPANISH_WORDS = [
    {"spanish": "Negocio", "pron": "neh-GO-see-oh", "meaning": "business — from the Latin 'negotium' (denial of leisure). Hustle never changes."},
    {"spanish": "Riesgo", "pron": "ree-ES-go", "meaning": "risk — no riesgo, no recompensa."},
    {"spanish": "Ganancia", "pron": "gah-NAN-see-ah", "meaning": "profit, gain — the sweet taste of a thesis playing out."},
    {"spanish": "Apalancamiento", "pron": "ah-pah-lan-kah-mee-EN-toh", "meaning": "leverage — a double-edged sword that builds empires or buries them."},
    {"spanish": "Sabiduría", "pron": "sah-bee-doo-REE-ah", "meaning": "wisdom — the ultimate compounding asset."},
    {"spanish": "Confianza", "pron": "con-fee-AN-sah", "meaning": "trust, confidence — the currency that makes everything else work."},
    {"spanish": "Oportunidad", "pron": "oh-por-too-nee-DAHD", "meaning": "opportunity — they're everywhere if you're paying attention."},
    {"spanish": "Voluntad", "pron": "vo-loon-TAHD", "meaning": "willpower — the force multiplier behind every great outcome."},
    {"spanish": "Libertad", "pron": "lee-ber-TAHD", "meaning": "freedom — what all of this is ultimately about."},
    {"spanish": "Patrimonio", "pron": "pah-tree-MO-nee-oh", "meaning": "wealth, heritage — what you build and what you leave behind."},
    {"spanish": "Emprendedor", "pron": "em-pren-deh-DOR", "meaning": "entrepreneur — one who undertakes. The doer, not the talker."},
    {"spanish": "Resiliencia", "pron": "reh-see-lee-EN-see-ah", "meaning": "resilience — antifragility's Spanish cousin."},
    {"spanish": "Audaz", "pron": "ow-DAHZ", "meaning": "bold, audacious — fortune favors the audaz."},
    {"spanish": "Abundancia", "pron": "ah-boon-DAN-see-ah", "meaning": "abundance — the mindset that creates more than it consumes."},
    {"spanish": "Disciplina", "pron": "dees-see-PLEE-nah", "meaning": "discipline — the bridge between goals and accomplishments."},
    {"spanish": "Poder", "pron": "po-DEHR", "meaning": "power — both ability and influence. Use wisely."},
    {"spanish": "Inversión", "pron": "een-ver-see-OHN", "meaning": "investment — planting seeds today for tomorrow's harvest."},
    {"spanish": "Contrario", "pron": "con-TRAH-ree-oh", "meaning": "contrarian — when everyone zigs, the contrario zags."},
    {"spanish": "Evolución", "pron": "eh-vo-loo-see-OHN", "meaning": "evolution — adapt or die. The fund knows."},
    {"spanish": "Tesón", "pron": "teh-SOHN", "meaning": "tenacity, grit — the relentless pursuit that separates dreamers from builders."},
    {"spanish": "Soberanía", "pron": "so-beh-rah-NEE-ah", "meaning": "sovereignty — self-rule. The ultimate goal for individuals and nations."},
    {"spanish": "Verdad", "pron": "ver-DAHD", "meaning": "truth — what survives when narratives collapse."},
    {"spanish": "Coraje", "pron": "co-RAH-heh", "meaning": "courage — not the absence of fear, but action despite it."},
    {"spanish": "Inflación", "pron": "een-flah-see-OHN", "meaning": "inflation — the silent thief. Your money's worst enemy."},
    {"spanish": "Rendimiento", "pron": "ren-dee-mee-EN-toh", "meaning": "yield, performance — what the portfolio delivers."},
    {"spanish": "Ventaja", "pron": "ven-TAH-hah", "meaning": "advantage, edge — the asymmetry you're always hunting for."},
    {"spanish": "Convicción", "pron": "con-vik-see-OHN", "meaning": "conviction — buy with it or don't buy at all."},
    {"spanish": "Despertar", "pron": "des-per-TAR", "meaning": "to awaken — the first step of every revolution."},
    {"spanish": "Legado", "pron": "leh-GAH-doh", "meaning": "legacy — what endures after you're gone."},
    {"spanish": "Imparable", "pron": "eem-pah-RAH-bleh", "meaning": "unstoppable — a man on the rise."},
]

MOTIVATION_QUOTES = [
    {"text": "The man who moves a mountain begins by carrying away small stones.", "author": "Confucius"},
    {"text": "Hard work beats talent when talent doesn't work hard.", "author": "Tim Notke"},
    {"text": "Success is not final, failure is not fatal: it is the courage to continue that counts.", "author": "Winston Churchill"},
    {"text": "Do one thing every day that scares you.", "author": "Eleanor Roosevelt"},
    {"text": "The only way to do great work is to love what you do.", "author": "Steve Jobs"},
    {"text": "Believe you can and you're halfway there.", "author": "Theodore Roosevelt"},
    {"text": "Don't watch the clock; do what it does. Keep going.", "author": "Sam Levenson"},
    {"text": "The future belongs to those who believe in the beauty of their dreams.", "author": "Eleanor Roosevelt"},
    {"text": "Act as if what you do makes a difference. It does.", "author": "William James"},
    {"text": "Start where you are. Use what you have. Do what you can.", "author": "Arthur Ashe"},
    {"text": "It does not matter how slowly you go as long as you do not stop.", "author": "Confucius"},
    {"text": "Everything you've ever wanted is on the other side of fear.", "author": "George Addair"},
    {"text": "You are never too old to set another goal or to dream a new dream.", "author": "C.S. Lewis"},
    {"text": "Energy and persistence conquer all things.", "author": "Benjamin Franklin"},
    {"text": "What you get by achieving your goals is not as important as what you become.", "author": "Thoreau"},
]

# Embedded JS quote arrays (30+ per category) for client-side dedup rotation
# These are baked into the HTML so no server round-trip needed
QUOTES_JS_INVESTING = """[
  {text:"The stock market is a device for transferring money from the impatient to the patient.", author:"Warren Buffett"},
  {text:"In the short run, the market is a voting machine. In the long run, it is a weighing machine.", author:"Benjamin Graham"},
  {text:"It's not whether you're right or wrong, but how much money you make when you're right and how much you lose when you're wrong.", author:"George Soros"},
  {text:"The four most dangerous words in investing are: 'this time it's different.'", author:"Sir John Templeton"},
  {text:"Price is what you pay. Value is what you get.", author:"Warren Buffett"},
  {text:"Know what you own, and know why you own it.", author:"Peter Lynch"},
  {text:"Risk comes from not knowing what you're doing.", author:"Warren Buffett"},
  {text:"An investment in knowledge pays the best interest.", author:"Benjamin Franklin"},
  {text:"The most contrarian thing of all is not to oppose the crowd but to think for yourself.", author:"Peter Thiel"},
  {text:"Compound interest is the eighth wonder of the world. He who understands it, earns it; he who doesn't, pays it.", author:"Albert Einstein"},
  {text:"The individual investor should act consistently as an investor and not as a speculator.", author:"Benjamin Graham"},
  {text:"Wide diversification is only required when investors do not understand what they are doing.", author:"Warren Buffett"},
  {text:"Our favourite holding period is forever.", author:"Warren Buffett"},
  {text:"It takes 20 years to build a reputation and five minutes to ruin it.", author:"Warren Buffett"},
  {text:"The time of maximum pessimism is the best time to buy.", author:"Sir John Templeton"},
  {text:"Markets can remain irrational longer than you can remain solvent.", author:"John Maynard Keynes"},
  {text:"Be fearful when others are greedy, and greedy when others are fearful.", author:"Warren Buffett"},
  {text:"The biggest risk is not taking any risk.", author:"Mark Zuckerberg"},
  {text:"Invest in yourself. Your career is the engine of your wealth.", author:"Paul Clitheroe"},
  {text:"The goal of a successful trader is to make the best trades. Money is secondary.", author:"Alexander Elder"},
  {text:"Do not save what is left after spending; instead spend what is left after saving.", author:"Warren Buffett"},
  {text:"Financial freedom is available to those who learn about it and work for it.", author:"Robert Kiyosaki"},
  {text:"Bottoms in the investment world don't end with four-year lows; they end with ten- or fifteen-year lows.", author:"Jim Rogers"},
  {text:"The secret to investing is to figure out the value of something and then pay a lot less.", author:"Joel Greenblatt"},
  {text:"The stock market is filled with individuals who know the price of everything, but the value of nothing.", author:"Philip Fisher"},
  {text:"If you have trouble imagining a 20% loss in the stock market, you shouldn't be in stocks.", author:"John Bogle"},
  {text:"The key to making money in stocks is not to get scared out of them.", author:"Peter Lynch"},
  {text:"The intelligent investor is a realist who sells to optimists and buys from pessimists.", author:"Benjamin Graham"},
  {text:"In investing, what is comfortable is rarely profitable.", author:"Robert Arnott"},
  {text:"Successful investing is about managing risk, not avoiding it.", author:"Benjamin Graham"},
  {text:"I will tell you how to become rich. Be fearful when others are greedy. Be greedy when others are fearful.", author:"Warren Buffett"},
  {text:"The way to get started is to quit talking and begin doing.", author:"Walt Disney"},
]"""

QUOTES_JS_PSYCHOLOGY = """[
  {text:"The cave you fear to enter holds the treasure you seek.", author:"Joseph Campbell"},
  {text:"Until you make the unconscious conscious, it will direct your life and you will call it fate.", author:"Carl Jung"},
  {text:"Between stimulus and response there is a space. In that space is our power to choose our response.", author:"Viktor Frankl"},
  {text:"The curious paradox is that when I accept myself just as I am, then I can change.", author:"Carl Rogers"},
  {text:"What we resist persists.", author:"Carl Jung"},
  {text:"The first step toward change is awareness. The second step is acceptance.", author:"Nathaniel Branden"},
  {text:"Comparison is the thief of joy.", author:"Theodore Roosevelt"},
  {text:"The greatest discovery of any generation is that a human being can alter their life by altering their attitudes.", author:"William James"},
  {text:"Inaction breeds doubt and fear. Action breeds confidence and courage.", author:"Dale Carnegie"},
  {text:"Your task is not to seek for love, but merely to seek and find all the barriers within yourself that you have built against it.", author:"Rumi"},
  {text:"The measure of intelligence is the ability to change.", author:"Albert Einstein"},
  {text:"We cannot solve our problems with the same thinking we used when we created them.", author:"Albert Einstein"},
  {text:"The mind is everything. What you think you become.", author:"Buddha"},
  {text:"Knowing yourself is the beginning of all wisdom.", author:"Aristotle"},
  {text:"You cannot swim for new horizons until you have courage to lose sight of the shore.", author:"William Faulkner"},
  {text:"It is not death that a man should fear, but he should fear never beginning to live.", author:"Marcus Aurelius"},
  {text:"Absorb what is useful, discard what is not, add what is uniquely your own.", author:"Bruce Lee"},
  {text:"The only journey is the one within.", author:"Rainer Maria Rilke"},
  {text:"He who knows others is wise; he who knows himself is enlightened.", author:"Lao Tzu"},
  {text:"You are not a drop in the ocean. You are the entire ocean in a drop.", author:"Rumi"},
  {text:"Everything can be taken from a man but one thing: the last of the human freedoms — to choose one's attitude.", author:"Viktor Frankl"},
  {text:"The snake which cannot cast its skin has to die.", author:"Friedrich Nietzsche"},
  {text:"The impediment to action advances action. What stands in the way becomes the way.", author:"Marcus Aurelius"},
  {text:"We suffer more in imagination than in reality.", author:"Seneca"},
  {text:"Man is not worried by real problems so much as by his imagined anxieties about real problems.", author:"Epictetus"},
  {text:"The intuitive mind is a sacred gift and the rational mind is a faithful servant.", author:"Albert Einstein"},
  {text:"Hardships often prepare ordinary people for an extraordinary destiny.", author:"C.S. Lewis"},
  {text:"If you change the way you look at things, the things you look at change.", author:"Wayne Dyer"},
  {text:"You don't have to control your thoughts. You just have to stop letting them control you.", author:"Dan Millman"},
  {text:"Resilience is not about bouncing back — it's about bouncing forward.", author:"Sheryl Sandberg"},
  {text:"Act the way you'd like to be and soon you'll be the way you act.", author:"George W. Crane"},
  {text:"Not all those who wander are lost.", author:"J.R.R. Tolkien"},
]"""

MOVIES_JS = """[
  {title:"The Big Short", meta:"Netflix · Ryan Gosling, Christian Bale", summary:"Wall Street insiders bet against the US mortgage market before the 2008 crash. Dark, funny, and uncomfortably accurate."},
  {title:"Margin Call", meta:"Prime · Kevin Spacey, Jeremy Irons", summary:"24 hours inside a bank on the eve of financial collapse. Cold, precise, and brilliantly acted."},
  {title:"Blow", meta:"Prime · Johnny Depp", summary:"Rise and fall of George Jung, the cocaine kingpin. A masterclass in compounding wins and catastrophic risk."},
  {title:"Whiplash", meta:"Netflix · Miles Teller, J.K. Simmons", summary:"A young drummer's obsessive pursuit of greatness under a brutal instructor. The price of mastery laid bare."},
  {title:"The Founder", meta:"Prime · Michael Keaton", summary:"Ray Kroc takes McDonald's from a burger stand to global empire. Raw ambition, ruthless execution."},
  {title:"Moneyball", meta:"Netflix · Brad Pitt", summary:"Data over dogma — Oakland A's GM rebuilds a team on edge of bankruptcy using pure analytics."},
  {title:"Succession (S1)", meta:"HBO · Brian Cox", summary:"Power, family, and the psychology of ultra-wealth. The most honest portrayal of billionaire dynamics on TV."},
  {title:"Limitless", meta:"Prime · Bradley Cooper", summary:"What happens when you operate at 100% capacity. Brilliant meditation on cognitive edge and its cost."},
  {title:"Wall Street", meta:"Prime · Michael Douglas", summary:"Gordon Gekko's 'Greed is Good' speech still resonates. The original anatomy of market manipulation."},
  {title:"The Rip", meta:"Netflix · Matt Damon, Ben Affleck", summary:"Miami cops discover millions in a stash house — trust frays as outside forces close in."},
  {title:"Inside Job", meta:"Documentary (2010)", summary:"Oscar-winning documentary about the 2008 financial crisis. Required viewing for anyone in markets."},
  {title:"Glengarry Glen Ross", meta:"Prime · Al Pacino, Jack Lemmon", summary:"Sales pressure, desperation, ethics. The most quotable business film ever made."},
  {title:"War Dogs", meta:"Prime · Jonah Hill, Miles Teller", summary:"Two Miami guys land a $300M US arms deal. Audacity meets naivety — a cautionary tale about luck."},
  {title:"The Wolf of Wall Street", meta:"Netflix · Leonardo DiCaprio", summary:"Excess, fraud, and the intoxication of market manipulation. Scorsese at his most electric."},
  {title:"Too Big to Fail", meta:"HBO · William Hurt", summary:"Inside the 2008 financial crisis from the perspective of Treasury Secretary Hank Paulson."},
]"""

MEDITATION_CORPUS_PATH = os.path.join(os.path.dirname(__file__), "data", "meditations.json")
with open(MEDITATION_CORPUS_PATH, encoding="utf-8") as _meditation_file:
    MEDITATION_CORPUS = json.load(_meditation_file)
MEDITATIONS_JS = json.dumps(MEDITATION_CORPUS["entries"], ensure_ascii=False, separators=(",", ":"))

TWEET_TEMPLATES_JS = """[
  {project:"Evolution Fund", text:"Value flows to whoever reduces entropy. The market calls it alpha when it works and heresy right before it works. Today’s job: separate signal from expensive theatre."},
  {project:"Novaire Signal", text:"A dashboard should not be a Christmas tree. If a widget does not change a decision, it is just anxiety with CSS."},
  {project:"MOTR", text:"Modern masculinity does not need another slogan. It needs sleep, strength, courage, honest conversation, and fewer linen-pants gurus selling fog."},
  {project:"BOTR", text:"Most businesses do not need 'AI transformation.' They need one bot that replies faster than their hungover receptionist and never forgets the follow-up."},
  {project:"Energy Maxxing", text:"Productivity advice after bad sleep is civilization pretending the battery icon is decorative. Recover first, conquer second."},
  {project:"Retreat", text:"The best retreat is not an escape from real life. It is a pressure chamber where weak habits confess and stronger standards walk out with a passport stamp."},
  {project:"Podcast", text:"The current thing is rarely the point. The point is what it reveals about incentives, status, fear, courage, and the tiny monarchies people run inside their heads."}
]"""

BOOKS_JS = """[
  {title:"Poor Charlie's Almanack", meta:"Charlie Munger · Self-Improvement/Investing", summary:"Mental models from Berkshire's vice-chairman. The most practical philosophy book disguised as a business text."},
  {title:"The Psychology of Money", meta:"Morgan Housel · 2020 · Finance/Psychology", summary:"Timeless lessons on wealth, greed, and happiness. Behaviour — not intelligence — determines financial outcomes."},
  {title:"Thinking, Fast and Slow", meta:"Daniel Kahneman · 2011 · Psychology", summary:"The two-system model of human cognition. Essential reading for understanding your own biases in markets."},
  {title:"The Intelligent Investor", meta:"Benjamin Graham · 1949 · Investing", summary:"The definitive guide to value investing. Buffett calls it 'the best book about investing ever written.'"},
  {title:"Antifragile", meta:"Nassim Taleb · 2012 · Philosophy/Risk", summary:"Some things benefit from disorder. How to build systems — and portfolios — that get stronger under stress."},
  {title:"Zero to One", meta:"Peter Thiel · 2014 · Business/Technology", summary:"Notes on startups and how to build the future. The most contrarian business book of the decade."},
  {title:"The Black Swan", meta:"Nassim Taleb · 2007 · Philosophy/Risk", summary:"Why rare, unpredictable events drive history and markets. The book that should have predicted 2008."},
  {title:"Principles", meta:"Ray Dalio · 2017 · Leadership/Investing", summary:"Dalio's life and work philosophy from the Bridgewater founder. Radical transparency at scale."},
  {title:"Atomic Habits", meta:"James Clear · 2018 · Psychology/Productivity", summary:"Tiny changes, remarkable results. The definitive guide to habit formation and compound behavior."},
  {title:"The Art of Thinking Clearly", meta:"Rolf Dobelli · 2013 · Psychology", summary:"99 cognitive biases and thinking errors. A field guide to cleaner, more rational decision-making."},
  {title:"Shoe Dog", meta:"Phil Knight · 2016 · Memoir/Business", summary:"Nike's founder on building the brand from zero. Raw, honest, and deeply motivating."},
  {title:"Man's Search for Meaning", meta:"Viktor Frankl · 1946 · Philosophy/Psychology", summary:"Survival in Nazi camps and the discovery that meaning — not pleasure — is the deepest human drive."},
  {title:"The Almanack of Naval Ravikant", meta:"Eric Jorgenson · 2020 · Wealth/Philosophy", summary:"Curated wisdom from Naval on wealth, happiness, and clear thinking. Free online and worth every minute."},
  {title:"Reminiscences of a Stock Operator", meta:"Edwin Lefèvre · 1923 · Trading/Biography", summary:"The fictionalized life of Jesse Livermore. Timeless market psychology from 100 years ago."},
  {title:"Sapiens", meta:"Yuval Noah Harari · 2011 · History/Philosophy", summary:"A brief history of humankind. Context-setting for understanding civilizational trends and long-horizon investing."},
  {title:"The Hard Thing About Hard Things", meta:"Ben Horowitz · 2014 · Business/Leadership", summary:"Raw advice for running a startup from the Andreessen Horowitz co-founder. No sugarcoating."},
]"""

# ─────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────

def day_of_year():
    return datetime.now(timezone.utc).timetuple().tm_yday


def daily_signal_edition(value=None):
    """Return the Bangkok operating day, which rolls over at 06:00 ICT."""
    current = value or datetime.now(timezone.utc).astimezone(BKK_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=BKK_TZ)
    else:
        current = current.astimezone(BKK_TZ)
    return (current - timedelta(hours=6)).strftime("%Y-%m-%d")


def position_weighted_daily_gain_loss(positions):
    """Return daily dollar P&L and return from current values plus daily % moves."""
    current_total = 0.0
    previous_total = 0.0
    for position in positions or []:
        value = position.get("value")
        change = position.get("change")
        if value is None or change is None:
            continue
        try:
            value = float(value)
            change = float(change)
        except (TypeError, ValueError):
            continue
        divisor = 1.0 + change / 100.0
        if divisor <= 0:
            continue
        current_total += value
        previous_total += value / divisor
    amount = current_total - previous_total
    percent = (amount / previous_total * 100.0) if previous_total else 0.0
    return amount, percent

def show_biweekly_monday_section():
    """Show low-frequency strategic sections only every two weeks on Monday, Bangkok time."""
    bkk = datetime.now(timezone(timedelta(hours=7)))
    return bkk.weekday() == 0 and (bkk.isocalendar().week % 2 == 0)


def open_early_week(value=None):
    """Keep weekly research expanded on Monday and Tuesday in Bangkok."""
    current = value or datetime.now(timezone.utc).astimezone(BKK_TZ)
    return current.weekday() in (0, 1)

def pick(lst, offset=0):
    return lst[(day_of_year() + offset) % len(lst)]

def fmt_price(p, decimals=None):
    if p is None: return "—"
    if decimals is not None:
        return f"${p:,.{decimals}f}"
    if p >= 1000: return f"${p:,.0f}"
    if p >= 10:   return f"${p:,.2f}"
    if p >= 0.01: return f"${p:.4f}"
    return f"${p:.6f}"

def fmt_pct(p):
    if p is None: return '<span style="color:var(--dim)">—</span>'
    cls = "positive" if p >= 0 else "negative"
    sign = "+" if p >= 0 else ""
    return f'<span class="{cls}">{sign}{p:.2f}%</span>'

def build_suggested_tweet(gs_meta=None, fed_signal=None, zh_news=None):
    """Create one non-cringe X draft: specific, copyable, and thesis-led."""
    drafts = [
        {"project": "Relationships", "text": "A relationship usually does not die when people disagree. It dies when both people learn which truths are too expensive to say."},
        {"project": "Relationships", "text": "The real green flag is not chemistry. It is repair speed: how quickly two people can tell the truth, lower the weapons, and return to the same side."},
        {"project": "Trickster", "text": "The trickster matters because polite society lies with a straight face. The joke gets through the locked door first."},
        {"project": "Trickster", "text": "Every serious man needs a little trickster in him. Not to become unserious — to stop confusing solemnity with truth."},
        {"project": "Podcast", "text": "A strong podcast question: what are smart people pretending not to know because the answer would make their current identity expensive?"},
        {"project": "Podcast", "text": "The best clips do not explain the news. They extract the pattern: incentives, status, fear, desire, courage. The headline is bait; the human machinery is the meal."},
        {"project": "MOTR", "text": "Most men ask for confidence when what they need is evidence. Keep one promise to yourself before noon and watch the personality improve."},
        {"project": "Novaire Signal", "text": "The point of a dashboard is not to display your life. It is to remove the next excuse."},
        {"project": "Evolution Fund", "text": "Energy is not a sector. It is the cost of every possible future."},
        {"project": "Energy Maxxing", "text": "If sleep is broken, productivity advice becomes cosplay. Fix the battery before negotiating with ambition."},
    ]
    item = drafts[day_of_year() % len(drafts)].copy()
    hook_source = "House thesis · relationships/trickster/podcast"
    feed_path = os.path.join(os.path.dirname(__file__), "feed.json")
    try:
        with open(feed_path, "r", encoding="utf-8") as f:
            feed = json.load(f)
        posts = feed.get("posts") or feed.get("items") or []
        if posts:
            post = posts[day_of_year() % min(len(posts), 5)]
            handle = post.get("handle") or post.get("author") or "X"
            hook_source = f"Possible angle from @{handle} · rewritten as house thesis"
    except Exception:
        pass
    if item["project"] == "Evolution Fund" and gs_meta and gs_meta.get("roi_pct_str"):
        item["text"] += f" Portfolio ROI: {gs_meta['roi_pct_str']}."
    if item["project"] == "Novaire Signal" and fed_signal and fed_signal.get("days_until") is not None:
        item["text"] += f" FOMC in {fed_signal['days_until']} days; decision quality > cortisol."
    full = item["text"].strip()
    if len(full) > 280:
        full = full[:277].rstrip(" ,.;:-") + "…"
    return {"project": item["project"], "text": full, "hook_source": hook_source, "chars": len(full)}

def get_zodiac():
    now = datetime.now(timezone.utc)
    m, d = now.month, now.day
    for z in ZODIAC_SIGNS:
        cm, cd = z["cutoff"]
        if (m == cm and d <= cd) or (m < cm):
            return z
    return ZODIAC_SIGNS[0]  # Capricorn wrap-around

def is_fresh_news(pub_str, market_days=2):
    """Returns True if pub_str is within the last N market days from now."""
    if not pub_str:
        return False
    now = datetime.now(timezone.utc)
    try:
        pub = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
    except Exception:
        # Try common formats
        for fmt in ["%b %d, %Y", "%b %d", "%Y-%m-%d"]:
            try:
                pub = datetime.strptime(pub_str, fmt)
                pub = pub.replace(tzinfo=timezone.utc, year=pub.year if pub.year > 2000 else now.year)
                break
            except Exception:
                pass
        else:
            return False
    diff = (now - pub).days
    return diff <= (market_days + 1)  # +1 buffer for weekends

# ─────────────────────────────────────────────────────────────
# DATA FETCHERS
# ─────────────────────────────────────────────────────────────

def fetch_weather():
    results = []
    session = requests.Session()
    headers = {"User-Agent": "NovaireSignal/1.0 (+https://novairesignal.com)"}
    cache_path = os.path.join(os.path.dirname(__file__), "weather_cache.json")
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            weather_cache = json.load(f)
    except Exception:
        weather_cache = {}

    def _get_json(url, timeout=12, attempts=3):
        last_err = None
        for attempt in range(attempts):
            try:
                r = session.get(url, headers=headers, timeout=timeout)
                r.raise_for_status()
                return r.json()
            except Exception as e:
                last_err = e
                if attempt < attempts - 1:
                    time.sleep(0.5 * (attempt + 1))
        raise last_err

    for city in CITIES:
        try:
            url = (f"https://api.open-meteo.com/v1/forecast"
                   f"?latitude={city['lat']}&longitude={city['lon']}"
                   f"&current=temperature_2m,weathercode,weather_code,relative_humidity_2m"
                   f"&daily=temperature_2m_max,temperature_2m_min&forecast_days=1&timezone=auto")
            data = _get_json(url)
            cur = data.get("current", {})
            temp = cur.get("temperature_2m")
            humidity = cur.get("relative_humidity_2m")
            code = cur.get("weathercode", cur.get("weather_code", 0))
            daily = data.get("daily", {})
            high_values = daily.get("temperature_2m_max") or []
            low_values = daily.get("temperature_2m_min") or []
            high = high_values[0] if high_values else None
            low = low_values[0] if low_values else None
            if temp is None:
                raise ValueError(f"missing temperature for {city['name']}: {data}")
            condition = WEATHER_CODES.get(code, "Unknown")
            # Fetch air quality (AQI) from Open-Meteo
            aqi = None
            aqi_label = "—"
            try:
                aqi_url = (f"https://air-quality-api.open-meteo.com/v1/air-quality"
                           f"?latitude={city['lat']}&longitude={city['lon']}"
                           f"&current=us_aqi")
                aq_data = _get_json(aqi_url, timeout=12, attempts=2)
                aqi = aq_data.get("current", {}).get("us_aqi")
                if aqi is not None:
                    if aqi <= 50: aqi_label = "Good"
                    elif aqi <= 100: aqi_label = "Moderate"
                    elif aqi <= 150: aqi_label = "Unhealthy (SG)"
                    elif aqi <= 200: aqi_label = "Unhealthy"
                    elif aqi <= 300: aqi_label = "Very Unhealthy"
                    else: aqi_label = "Hazardous"
            except Exception as e:
                print(f"    ⚠️  AQI unavailable for {city['name']}: {e}")
            result = {**city, "temp": temp, "high": high, "low": low, "humidity": humidity, "condition": condition, "aqi": aqi, "aqi_label": aqi_label, "ok": True}
            results.append(result)
            weather_cache[city["name"]] = {**result, "cached_at": datetime.now(timezone.utc).isoformat()}
        except Exception as e:
            print(f"    ⚠️  Weather unavailable for {city['name']}: {e}")
            cached = weather_cache.get(city["name"])
            if cached:
                try:
                    cached_at = datetime.fromisoformat(cached.get("cached_at", "").replace("Z", "+00:00"))
                    cache_age = datetime.now(timezone.utc) - cached_at
                except Exception:
                    cache_age = timedelta.max
                if cache_age <= timedelta(hours=12) and cached.get("temp") is not None:
                    print(f"    ↳ using cached {city['name']} weather from {cached.get('cached_at')}")
                    results.append({**city, "temp": cached.get("temp"), "high": cached.get("high"), "low": cached.get("low"), "humidity": cached.get("humidity"), "condition": cached.get("condition", "—"), "aqi": cached.get("aqi"), "aqi_label": cached.get("aqi_label", "—"), "ok": True, "cached": True})
                    continue
            results.append({**city, "temp": None, "high": None, "low": None, "humidity": None, "condition": "—", "aqi": None, "aqi_label": "—", "ok": False})
    try:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(weather_cache, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"    ⚠️  Weather cache write failed: {e}")
    return results

THAI_NEWS_FRESH_HOURS = 24
THAI_NEWS_FALLBACK_HOURS = 48


def parse_rss_datetime(item, url=""):
    """Best-effort UTC timestamp from RSS, Atom, or a dated URL path."""
    for tag in ("pubDate", "published", "updated", "dc:date"):
        node = item.find(tag) if item is not None else None
        raw = node.get_text(" ", strip=True) if node else ""
        if not raw:
            continue
        try:
            dt = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError:
                continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    match = re.search(r"/((?:19|20)\d{2})/(\d{2})/(\d{2})/", str(url or ""))
    if match:
        year, month, day = map(int, match.groups())
        try:
            return datetime(year, month, day, tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def apply_thai_news_recency(headlines, now=None):
    """Boost last-day stories and demote yesterday's leftovers."""
    now = now or datetime.now(timezone.utc)
    ranked = []
    for item in headlines:
        published = item.get("published_at")
        age_hours = 999.0
        if published is not None:
            age_hours = max(0.0, (now - published).total_seconds() / 3600)
        score = int(item.get("score") or 0)
        if age_hours <= 12:
            score += 20
        elif age_hours <= 24:
            score += 12
        elif age_hours <= 36:
            score += 4
        elif age_hours > 72:
            score -= 30
        ranked.append({**item, "age_hours": age_hours, "score": score})
    return ranked


def select_thai_news(headlines, now=None):
    """Fill three unique, relevant stories: 24h first, then dated 24–48h.

    Unknown/stale dates never masquerade as current news. A partial pool stays
    visibly partial rather than adding an invented or promotional filler.
    """
    eligible = [item for item in headlines if int(item.get("score") or 0) > 0]
    ranked = sorted(apply_thai_news_recency(eligible, now),
                    key=lambda x: (x["age_hours"] > THAI_NEWS_FRESH_HOURS, -x["score"]))
    selected, seen_urls, seen_titles = [], set(), set()
    for item in ranked:
        url = str(item.get("url") or "").split("#")[0].split("?")[0].rstrip("/")
        title = " ".join(str(item.get("title") or "").lower().split())
        if (item["age_hours"] > THAI_NEWS_FALLBACK_HOURS or not _thai_host_ok(url)
                or url in seen_urls or title in seen_titles):
            continue
        selected.append(item)
        seen_urls.add(url)
        seen_titles.add(title)
        if len(selected) == 3:
            break
    return selected


THAI_NEWS_HOSTS = {
    "thethaiger.com", "www.thethaiger.com", "thaiexaminer.com", "www.thaiexaminer.com",
    "bangkokpost.com", "www.bangkokpost.com", "static.bangkokpost.com",
}


def _thai_host_ok(value):
    try:
        parsed = urlsplit(str(value or "").strip())
        return parsed.scheme == "https" and (parsed.hostname or "") in THAI_NEWS_HOSTS
    except Exception:
        return False


def _clean_thai_summary(text, limit=200):
    """Publisher RSS copy without 'Read More' tails or mid-word truncation."""
    text = " ".join(str(text or "").split())
    text = re.sub(r"\s*(?:\[…\]|\[\.\.\.\]|Read More.*|The post .* appeared first on .*)$", "", text, flags=re.I).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",;:.…") + "…"
    return text


def _thai_image_from_summary_html(raw_html):
    try:
        img = BeautifulSoup(raw_html or "", "html.parser").find("img", src=True)
        src = str(img.get("src") or "") if img else ""
        return src if _thai_host_ok(src) else ""
    except Exception:
        return ""


def fetch_thai_og_image(url):
    """Publisher og:image for the article; same-publisher HTTPS only, else no image."""
    if not _thai_host_ok(url):
        return ""
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        r.raise_for_status()
        meta = BeautifulSoup(r.text[:200000], "html.parser").find("meta", attrs={"property": "og:image"})
        src = str(meta.get("content") or "").strip() if meta else ""
        return src if _thai_host_ok(src) else ""
    except Exception:
        return ""


def render_thai_news_cards(items):
    """Thailand Expat Brief in the ZeroHedge card format: thumb, title, excerpt, source."""
    cards = []
    for item in items:
        url = str(item.get("url") or "")
        if not _thai_host_ok(url):
            continue
        full_title = " ".join(str(item.get("title") or "Untitled article").split())
        title = escape(truncate_word_safe(full_title, ZEROHEDGE_TITLE_CHAR_LIMIT))
        title_attr = escape(full_title, quote=True)
        source = escape(str(item.get("source") or "Thailand Expat Brief"))
        summary = escape(truncate_word_safe(_clean_thai_summary(item.get("summary")), ZEROHEDGE_EXCERPT_CHAR_LIMIT))
        published = item.get("published_at")
        published_iso = published.isoformat() if isinstance(published, datetime) else ""
        date_label = published.astimezone(BKK_TZ).strftime("%b %-d, %H:%M BKK") if isinstance(published, datetime) else "Publication time unavailable"
        score = escape(str(item.get("score", "")))
        href = escape(url, quote=True)
        image = str(item.get("image") or "")
        image_html = ""
        if _thai_host_ok(image):
            image_html = (
                '<div class="feed-card-media"><img class="feed-thumb" '
                f'src="/api/thai-image?u={quote(image, safe="")}" alt="" width="80" height="60" '
                'loading="lazy" decoding="async" '
                'onerror="this.closest(\'.feed-card-media\').remove()"></div>'
            )
        text_only = "" if image_html else " feed-card--text-only"
        excerpt_html = f'<p class="feed-card-excerpt thai-news-summary">{summary}</p>' if summary else ""
        cards.append(
            f'<article class="feed-card zh-feed-card thai-feed-card{text_only}" data-thai-expat-brief="verified" '
            f'data-title-limit="110" data-excerpt-limit="140" data-published-at="{escape(published_iso, quote=True)}" '
            f'data-thai-source="{source}" data-thai-score="{score}" data-thai-url="{href}">'
            f'<div class="feed-card-body">{image_html}<div class="feed-card-copy">'
            f'<a href="{href}" class="feed-card-title" target="_blank" rel="noopener" title="{title_attr}" aria-label="{title_attr}">{title}</a>'
            f'{excerpt_html}</div></div><a class="feed-card-source" href="{href}" target="_blank" rel="noopener" '
            f'title="Published {escape(date_label, quote=True)}">{source} → <time datetime="{escape(published_iso, quote=True)}">{escape(date_label)}</time></a>'
            '</article>'
        )
    if not cards:
        return '<div class="feed-empty">Thailand expat news feed temporarily unavailable.</div>'
    verified_at = datetime.now(BKK_TZ).strftime("%b %-d, %H:%M BKK")
    availability = (f'<p class="feed-status">Only {len(cards)} current sourced stories available in the last 48 hours.</p>'
                    if len(cards) < 3 else "")
    return (
        f'<!-- Live check marker: expat brief has a real source, URL, summary, and score; verified {verified_at} -->'
        + availability + '<div class="feed-card-grid">' + "".join(cards) + '</div>'
    )


def fetch_bangkok_post():
    """Return today's expat-relevant Thailand headlines, not leftover local filler."""
    headlines = []
    seen = set()
    headers = {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"}
    relevant_terms = [
        "visa", "immigration", "expat", "foreigner", "foreign", "tourist", "bangkok",
        "phuket", "pattaya", "chiang mai", "arrest", "scam", "police", "crime",
        "crackdown", "overstay", "tax", "condo", "rent", "baht", "airport", "safety",
        "nightlife", "cannabis", "alcohol", "digital wallet", "health insurance"
    ]
    reject_terms = [
        "lottery", "football", "volleyball", "monk", "temple fair", "rice", "durian",
        "school sports", "village chief"
    ]
    sources = [
        ("The Thaiger", "https://thethaiger.com/feed"),
        ("Thai Examiner", "https://www.thaiexaminer.com/feed/"),
        ("Bangkok Post", "https://www.bangkokpost.com/rss/data/thailand.xml"),
        ("Bangkok Post", "https://www.bangkokpost.com/rss/data/topstories.xml"),
    ]

    def score(title, summary=""):
        text = (title + " " + summary).lower()
        matches = lambda term: bool(re.search(r"\b" + re.escape(term) + r"(?:s|ed|ing)?\b", text))
        points = sum(3 for term in relevant_terms if matches(term))
        points -= sum(4 for term in reject_terms if matches(term))
        if any(term in text for term in ["visa", "immigration", "overstay", "foreigner", "expat"]):
            points += 8
        if any(term in text for term in ["arrest", "scam", "police", "crime", "crackdown"]):
            points += 5
        if any(term in text for term in ["bangkok", "phuket", "pattaya", "chiang mai"]):
            points += 2
        return points

    def add_item(title, url, source, summary="", published_at=None, raw_html=""):
        title = " ".join((title or "").split())
        # Exclude advertorial guides/property funnels and overseas-only news,
        # even when they contain Bangkok or police keywords.
        if (len(title) < 28 or not _thai_host_ok(url)
                or any(part in str(url).lower() for part in ("/guides/", "/sponsored/", "/property/", "/press-release"))
                or any(term in (title + " " + summary).lower() for term in ("sponsored content", "advertorial", "fazwaz", "best tailor"))):
            return
        if "/news/world/" in str(url) and not any(term in title.lower() for term in ("thailand", "thai", "bangkok", "phuket")):
            return
        key = title.lower()
        if key in seen:
            return
        seen.add(key)
        headlines.append({
            "title": title,
            "url": url or "#",
            "source": source,
            "summary": _clean_thai_summary(summary),
            "image": _thai_image_from_summary_html(raw_html),
            "score": score(title, summary),
            "published_at": published_at,
        })

    for source, url in sources:
        try:
            r = requests.get(url, headers=headers, timeout=12)
            r.raise_for_status()
            # RSS is XML: the HTML parser lowercases pubDate to pubdate,
            # losing every non-dated-URL story's actual publication timestamp.
            soup = BeautifulSoup(r.text, "xml")
            items = soup.find_all("item") or soup.find_all("entry")
            for item in items[:40]:
                title_el = item.find("title")
                link_el = item.find("link")
                desc_el = item.find("description") or item.find("summary")
                guid_el = item.find("guid")
                title = title_el.get_text(" ", strip=True) if title_el else ""
                href = ""
                if link_el:
                    href = link_el.get("href") or link_el.get_text(" ", strip=True)
                    # Bangkok Post RSS currently emits a self-closing <link/> tag
                    # followed by the URL as a text sibling, which BeautifulSoup's
                    # HTML parser leaves outside link_el.get_text(). Preserve the
                    # live source URL instead of degrading to '#'.
                    if not href and getattr(link_el, "next_sibling", None):
                        sibling = str(link_el.next_sibling).strip()
                        if sibling.startswith("http"):
                            href = sibling
                if (not href or href == "#") and guid_el:
                    href = guid_el.get_text(" ", strip=True)
                raw_summary = desc_el.get_text(" ", strip=True) if desc_el else ""
                summary = BeautifulSoup(raw_summary, "html.parser").get_text(" ", strip=True)
                add_item(title, href, source, summary, parse_rss_datetime(item, str(href or "")), raw_summary)
        except Exception as e:
            print(f"    ⚠️  {source} expat feed unavailable: {e}")

    # Four independent publisher feeds, bounded to forty entries each. Only
    # dated, relevant candidates are publishable; undated category-page links
    # are not evidence of current coverage.

    ranked = select_thai_news(headlines)
    if ranked:
        for item in ranked:
            if not item.get("image"):
                item["image"] = fetch_thai_og_image(item.get("url"))
        return ranked
    # Never turn an outage into a fabricated article or a fresh timestamp.
    return []

def fetch_trending_recs():
    """
    Fetch daily trending recs:
    - Movie/Show: FlixPatrol #1 Netflix movie + OMDB description
    - Book: Amazon Business bestsellers #1 title + Open Library description
    Show an explicit unavailable card on failure rather than substituting a
    stale recommendation.
    """
    rec_movie = {"label": "📺 Trending Now", "title": "Live recommendation unavailable", "meta": "Source fetch failed", "summary": "No stale pick substituted."}
    rec_book  = {"label": "📖 Trending Book", "title": "Live recommendation unavailable", "meta": "Source fetch failed", "summary": "No stale pick substituted."}

    # ── Movie: FlixPatrol trending → OMDB description ──
    try:
        hdrs = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}
        r = requests.get("https://flixpatrol.com/top10/netflix/world/today/", headers=hdrs, timeout=10)
        soup = BeautifulSoup(r.text, "html.parser")
        tables = soup.find_all("table")
        candidates = []  # (title, platform, table_idx)
        for i, table in enumerate(tables[:2]):
            rows = table.find_all("tr")
            for row in rows[:3]:
                cells = [td.get_text(strip=True) for td in row.find_all("td")]
                if cells and len(cells) >= 2:
                    raw = cells[1] if len(cells) > 1 else cells[0]
                    title = raw.strip()
                    if title and len(title) > 2:
                        label = "Netflix Movies" if i == 0 else "Netflix Shows"
                        candidates.append((title, label))
        # Pick #1 movie (table 0)
        if not candidates:
            raise ValueError("FlixPatrol returned no usable titles")
        movie_title, movie_platform = candidates[0]
        # Fetch OMDB description
        omdb = requests.get(f"http://www.omdbapi.com/?t={requests.utils.quote(movie_title)}&apikey=trilogy", timeout=8).json()
        if omdb.get("Response") == "True":
            genre = omdb.get("Genre", "")
            year  = omdb.get("Year", "")
            plot  = omdb.get("Plot", "")[:130]
            rec_movie = {"label": "📺 Trending Now", "title": movie_title,
                         "meta": f"{movie_platform} · {year} · {genre}",
                         "summary": plot}
        else:
            rec_movie = {"label": "📺 Trending Now", "title": movie_title,
                         "meta": movie_platform, "summary": "Trending #1 on Netflix today."}
    except Exception as e:
        print(f"    ⚠️  Movie rec fallback ({e})")

    # ── Book: Amazon Business Bestsellers → Open Library description ──
    try:
        hdrs2 = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36", "Accept-Language": "en-US,en;q=0.9"}
        rb = requests.get("https://www.amazon.com/gp/bestsellers/books/2581/", headers=hdrs2, timeout=12)
        soup2 = BeautifulSoup(rb.text, "html.parser")
        book_title = None
        seen_b = set()
        for a in soup2.select("a.a-link-normal"):
            href = a.get("href", "")
            if "/dp/" in href or "/product/" in href:
                t = a.get_text(strip=True)
                if t and len(t) > 8 and t not in seen_b and "$" not in t and "out of 5" not in t:
                    seen_b.add(t)
                    book_title = t
                    break
        if book_title:
            # Open Library search for description
            ol = requests.get(f"https://openlibrary.org/search.json?q={requests.utils.quote(book_title)}&limit=1", timeout=8).json()
            docs = ol.get("docs", [])
            if docs:
                doc = docs[0]
                author = ", ".join(doc.get("author_name", [])[:2]) or "Unknown"
                subject = ", ".join(doc.get("subject", [])[:3]) or ""
                rec_book = {"label": "📖 Trending Book", "title": book_title[:60],
                            "meta": f"{author} · Amazon Business #1",
                            "summary": f"Currently topping Amazon Business charts. Subjects: {subject}." if subject else "Amazon Business Bestseller #1."}
            else:
                rec_book = {"label": "📖 Trending Book", "title": book_title[:60],
                            "meta": "Amazon Business #1", "summary": "Currently topping Amazon Business charts."}
    except Exception as e:
        print(f"    ⚠️  Book rec fallback ({e})")

    return rec_movie, rec_book


ZEROHEDGE_IMAGE_HOSTS = {"assets.zerohedge.com", "cms.zerohedge.com"}
ZEROHEDGE_LINK_HOSTS = {"zerohedge.com", "www.zerohedge.com"}
ZEROHEDGE_TITLE_CHAR_LIMIT = 110
ZEROHEDGE_EXCERPT_CHAR_LIMIT = 140


def _safe_https_url(value, allowed_hosts):
    """Return an allowlisted HTTPS URL, never a proxyable arbitrary target."""
    try:
        parsed = urlsplit(str(value or "").strip())
        if parsed.scheme != "https" or parsed.hostname not in allowed_hosts:
            return ""
        return parsed.geturl()
    except Exception:
        return ""


def truncate_word_safe(value, limit):
    """Bound sourced copy by Unicode code points without splitting a word when possible."""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    clipped = text[: max(0, limit - 1)].rstrip()
    boundary = clipped.rfind(" ")
    if boundary > 0:
        clipped = clipped[:boundary].rstrip()
    return clipped + "…"


def _normalize_zh_html(value):
    from html import unescape
    text = str(value or '')
    for _ in range(8):
        decoded = unescape(text)
        if decoded == text:
            break
        text = decoded
    return text


def _zh_plain(value):
    soup = BeautifulSoup(_normalize_zh_html(value), 'html.parser')
    for node in soup(['script', 'style']):
        node.decompose()
    return ' '.join(soup.get_text(' ', strip=True).replace('\u200b', '').split())


def _zh_substantive(text):
    return len(text.split()) >= 5 and bool(re.search(r'[A-Za-z]', text)) and not re.match(
        r'^(authored|submitted) by\b|^(chart|source|image|photo|click to enlarge|advertisement|subscribe)\b', text, re.I)


def _first_sourced_sentence(description_html):
    """Skip encoded NBSP, chart spacers and bylines; never invent an intro."""
    soup = BeautifulSoup(_normalize_zh_html(description_html), 'html.parser')
    paragraphs = soup.find_all('p')
    candidates = [_zh_plain(p.decode_contents()) for p in paragraphs] if paragraphs else [_zh_plain(description_html)]
    for text in candidates:
        if _zh_substantive(text):
            return re.split(r'(?<=[.!?])\s+', text, maxsplit=1)[0][:320]
    return ''


def _zh_public_intro(page):
    soup = BeautifulSoup(page or '', 'html.parser')
    for attrs in ({'property': 'og:description'}, {'name': 'description'}, {'name': 'twitter:description'}):
        node = soup.find('meta', attrs=attrs)
        text = _zh_plain(node.get('content', '')) if node else ''
        if _zh_substantive(text):
            return _first_sourced_sentence(text)
    article = soup.select_one('article')
    return _first_sourced_sentence(str(article)) if article else ''


def complete_zerohedge_intros(items):
    for item in items:
        item['excerpt'] = _first_sourced_sentence(item.get('excerpt', ''))
        if not item['excerpt']:
            try:
                response = requests.get(item['url'], headers={'User-Agent': 'NovaireSignal/1.0'}, timeout=8)
                if response.ok and _safe_https_url(response.url, ZEROHEDGE_LINK_HOSTS):
                    item['excerpt'] = _zh_public_intro(response.text)
                    item['excerptSource'] = 'public_article_metadata_or_article'
            except Exception:
                pass
        else:
            item['excerptSource'] = 'publisher_rss'
    # Do not present a placeholder card as a sourced article introduction.
    return [item for item in items if item['excerpt']]


def parse_zerohedge_feed(xml_text, limit=40, cutoff=None):
    """Parse safe article metadata directly from ZeroHedge's public RSS."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(xml_text)
    articles = []
    seen = set()
    for node in root.findall(".//item"):
        title = " ".join(str(node.findtext("title") or "").split())
        url = _safe_https_url(node.findtext("link"), ZEROHEDGE_LINK_HOSTS)
        published_at = str(node.findtext("pubDate") or "").strip()
        if len(title) <= 20 or not url or url in seen:
            continue
        if cutoff and published_at:
            try:
                if parsedate_to_datetime(published_at) < cutoff:
                    continue
            except Exception:
                pass
        description = node.findtext("description") or ""
        soup = BeautifulSoup(description, "html.parser")
        image_node = soup.find("img", src=True)
        image = _safe_https_url(image_node.get("src") if image_node else "", ZEROHEDGE_IMAGE_HOSTS)
        articles.append({
            "title": title,
            "url": url,
            "publishedAt": published_at,
            "excerpt": _first_sourced_sentence(description),
            "image": image,
            "image_alt": " ".join(str(image_node.get("alt") or "").split()) if image_node else "",
        })
        seen.add(url)
        if len(articles) >= limit:
            break
    return articles


def render_zerohedge_cards(items):
    """Render initial cards with the same schema used by live refresh."""
    cards = []
    for item in items:
        full_title = " ".join(str(item.get("title") or "Untitled article").split())
        title = escape(truncate_word_safe(full_title, ZEROHEDGE_TITLE_CHAR_LIMIT))
        title_attr = escape(full_title, quote=True)
        url = _safe_https_url(item.get("url"), ZEROHEDGE_LINK_HOSTS)
        excerpt_text = truncate_word_safe(_zh_plain(item.get("excerpt")), ZEROHEDGE_EXCERPT_CHAR_LIMIT)
        excerpt_html = f'<p class="feed-card-excerpt">{escape(excerpt_text)}</p>' if excerpt_text else ""
        image = _safe_https_url(item.get("image"), ZEROHEDGE_IMAGE_HOSTS)
        image_html = ""
        if image:
            alt = escape(str(item.get("image_alt") or ""), quote=True)
            image_html = (
                '<div class="feed-card-media"><img class="feed-thumb" '
                f'src="{escape(image, quote=True)}" alt="{alt}" width="80" height="60" '
                'loading="lazy" decoding="async"></div>'
            )
        text_only = "" if image_html else " feed-card--text-only"
        link_html = (
            f'<a href="{escape(url, quote=True)}" class="feed-card-title" target="_blank" rel="noopener" title="{title_attr}" aria-label="{title_attr}">{title}</a>'
            if url else f'<span class="feed-card-title" title="{title_attr}" aria-label="{title_attr}">{title}</span>'
        )
        source_html = (
            f'<a class="feed-card-source" href="{escape(url, quote=True)}" target="_blank" rel="noopener">ZeroHedge →</a>'
            if url else ""
        )
        cards.append(
            f'<article class="feed-card zh-feed-card{text_only}" data-title-limit="{ZEROHEDGE_TITLE_CHAR_LIMIT}" data-excerpt-limit="{ZEROHEDGE_EXCERPT_CHAR_LIMIT}">'
            f'<div class="feed-card-body"><div class="zh-story-header">{image_html}<div class="feed-card-copy">{link_html}</div></div>{excerpt_html}</div>'
            f'{source_html}</article>'
        )
    return '<div class="feed-card-grid">' + "".join(cards) + "</div>"


def fetch_zerohedge():
    """Fetch the latest ZeroHedge pool with RSS-owned excerpt/image metadata."""
    headlines = []
    try:
        headers = {"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"}
        response = requests.get("https://feeds.feedburner.com/zerohedge/feed", headers=headers, timeout=12)
        response.raise_for_status()
        cutoff = datetime.now(timezone.utc) - timedelta(hours=36)
        headlines = parse_zerohedge_feed(response.text, limit=12, cutoff=cutoff)
        # The markets page can add article links that have rolled out of RSS. They
        # stay text-only because no genuine RSS media/excerpt is available here.
        market_page = requests.get("https://www.zerohedge.com/markets", headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        if market_page.ok:
            soup = BeautifulSoup(market_page.text, "html.parser")
            seen = {item["url"] for item in headlines}
            for anchor in soup.select('a[href^="/markets/"]'):
                title = " ".join(anchor.get_text(" ", strip=True).split())
                link = _safe_https_url("https://www.zerohedge.com" + str(anchor.get("href") or ""), ZEROHEDGE_LINK_HOSTS)
                if len(title) > 20 and link and link not in seen:
                    headlines.append({"title": title, "url": link, "excerpt": "", "image": ""})
                    seen.add(link)
                if len(headlines) >= 40:
                    break
    except Exception as exc:
        print(f"    ⚠️ ZeroHedge refresh failed: {exc}")
    return complete_zerohedge_intros(headlines[:12])

GSHEET_CSV_URL = f"https://docs.google.com/spreadsheets/d/{PORTFOLIO_SHEET_ID}/export?format=csv&gid={TFSA_GID}"
SHEET_ALLOCATION_CACHE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "sheet_allocation_cache.json"
)


def load_sheet_allocation_cache(path=SHEET_ALLOCATION_CACHE_PATH):
    """Return the last verified Sheet allocation so transient reads never blank the card."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            cached = json.load(handle)
        allocations = cached.get("sector_allocations_pct") or []
        total = float(cached.get("sector_allocation_total_pct") or 0)
        if not allocations or not 99.5 <= total <= 100.5:
            raise ValueError("cached allocation failed integrity bounds")
        return {
            "sector_allocations_pct": [(str(label), float(percent)) for label, percent in allocations],
            "sector_allocation_total_pct": total,
            "allocation_source": "Google Sheet · % of Fund · last verified",
            "allocation_fetched_at_utc": cached.get("fetched_at_utc"),
            "allocation_is_cached": True,
        }
    except Exception as exc:
        print(f"    ⚠️  Verified allocation cache unavailable: {exc}")
        return {}


def save_sheet_allocation_cache(meta, path=SHEET_ALLOCATION_CACHE_PATH):
    """Atomically persist only integrity-checked live Sheet allocation data."""
    allocations = meta.get("sector_allocations_pct") or []
    total = float(meta.get("sector_allocation_total_pct") or 0)
    if not allocations or not 99.5 <= total <= 100.5:
        raise ValueError("refusing to cache invalid Sheet allocation")
    payload = {
        "sheet_id": PORTFOLIO_SHEET_ID,
        "sheet_gid": TFSA_GID,
        "sheet_name": "TFSA/WS",
        "fetched_at_utc": meta.get("allocation_fetched_at_utc") or datetime.now(timezone.utc).isoformat(),
        "sector_allocation_total_pct": total,
        "sector_allocations_pct": allocations,
    }
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    os.replace(temp_path, path)


# Map sheet exchange/ticker strings → Yahoo Finance tickers
EXCHANGE_TO_TICKER = {
    "CNSX:HG":  "HG.CN",
    "TSE:GLO":  "GLO.TO",
    "FVL":      "FVL.TO",
    "MOLY":     "MOLY.TO",
    "DML":      "DML.TO",
    "BNNLF":    "BNNLF",
    "MAXX":     "MAXX.CN",
    "CVE:TOM":  "TOM.V",
    "ASX:LOT":  "LOT.AX",
    "CVE:NAM":  "NAM.V",
    "CVE:PNPN": "PNPN.V",
    "CVE:SVE":  "SVE.V",
    "CVE:PEGA": "PEGA.V",
    "CVE:CAPT": "CAPT.V",
    "CVE:MANU": "MANU.V",
    "TSE:VZLA": "VZLA.TO",
    "ASX:AEU":  "AEU.AX",
    "CVE:AAG":  "AAG.V",
    "BQSSF":    "BQSSF",
    "CVE:EU":   "EU.V",
    "TSE:YGR":  "YGR.TO",
    "CVE:YEG":  "YEG.V",
}

DISPLAY_OVERRIDES = {
    "_FVL_FALLBACK":  "FVL",
    "_MOLY_FALLBACK": "MOLY",
    "_MAXX_FALLBACK": "MAXX",
}


def fetch_holdings_from_gsheet():
    """Fetch portfolio holdings directly from Google Sheet CSV.
    Returns (holdings_list, meta_dict) or (None, {}) on failure.
    """
    rows = _fetch_sheet_rows(TFSA_GID, "TFSA/WS", timeout=20)
    if not rows:
        print("    ⚠️  Google Sheet fetch failed: no TFSA/WS rows returned; using last verified allocation")
        return None, load_sheet_allocation_cache()

    def parse_price(s):
        if not s: return None
        try: return float(s.replace("$", "").replace(",", "").strip())
        except: return None

    def parse_shares(s):
        if not s: return None
        try: return float(s.replace(",", "").strip())
        except: return None

    def parse_percent(s):
        if not s: return None
        try: return float(s.replace("%", "").replace(",", "").strip())
        except: return None

    holdings = []
    meta     = {"sheet_fetched_at_utc": datetime.now(timezone.utc).isoformat()}
    seen     = set()
    allocation_totals = {}
    covered_call_allocations = {}
    covered_call_tickers = []
    in_covered_call_block = False

    for row in rows:
        while len(row) < 16:
            row.append("")
        note = row[0].strip()
        currency = row[1].strip()

        # Covered calls are a contiguous strategy block in the live Sheet. Only
        # the first row is labelled `CCalls`; following rows carry trade notes
        # such as `1 - 36 CC`. Treat the whole block as separate until the blank
        # row that terminates it, rather than trusting one mutable note cell.
        if currency not in ("CAD", "USD", "AUD"):
            if in_covered_call_block and not any(cell.strip() for cell in row[:10]):
                in_covered_call_block = False
        elif note.casefold() == "ccalls":
            in_covered_call_block = True

        # Portfolio meta: TOTAL row (has "TOTAL" in col 11)
        if row[11].strip() == "TOTAL":
            meta["total_cad"] = parse_price(row[10])
            meta["roi_pct_str"] = row[12].strip()
            meta["roi_abs"] = parse_price(row[13])
        # USD total row (row after TOTAL, col 9 = "USD")
        if row[9].strip() == "USD" and not meta.get("total_usd"):
            v = parse_price(row[10])
            if v is not None and v >= 0:
                meta["total_usd"] = v
        if row[9].strip() == "Cash":
            meta["cash_cad"] = parse_price(row[10])
        # ATH row
        if row[9].strip() == "ATH":
            meta["ath"] = parse_price(row[10])

        # Data rows: currency must be CAD, USD, or AUD
        if currency not in ("CAD", "USD", "AUD"):
            continue

        name        = row[2].strip()
        ex_ticker   = row[3].strip()
        price_str   = row[5].strip()
        buy_str     = row[8].strip()
        shares_str  = row[9].strip()
        allocation_pct = parse_percent(row[12])
        sector      = row[15].strip() if len(row) > 15 else "Other"

        ticker = EXCHANGE_TO_TICKER.get(ex_ticker) or yahoo_symbol(ex_ticker)
        if not ticker or not shares_str or ticker in seen:
            continue
        seen.add(ticker)

        shares    = parse_shares(shares_str)
        cur_price = parse_price(price_str)
        buy_price = parse_price(buy_str)

        if not shares:
            continue

        # The Google Sheet's allocation chart covers the primary book only.
        # Covered-call rows are a separate strategy block and are intentionally
        # excluded from the sheet chart even though they remain in holdings.
        # Covered-call rows sit outside the Sheet's own % of Fund base, but the
        # underlying shares (e.g. URNJ) still drive daily P&L, so Novaire wants
        # them in the sector weighting. Track them separately so the base book
        # keeps its fail-closed ~100% check, then renormalise the union.
        if allocation_pct and sector:
            bucket = covered_call_allocations if in_covered_call_block else allocation_totals
            bucket[sector] = bucket.get(sector, 0.0) + allocation_pct
            if in_covered_call_block:
                covered_call_tickers.append(DISPLAY_OVERRIDES.get(ticker, ticker.split(".")[0]))

        display = DISPLAY_OVERRIDES.get(ticker, ticker.split(".")[0])

        h = {
            "ticker":   ticker,
            "display":  display,
            "name":     name,
            "shares":   shares,
            "currency": currency,
            "sector":   sector or "Other",
        }
        # Sheet-of-record row figures. Column K is the native-currency position
        # value and column L the CAD FX adjustment for USD/AUD rows, so K + L is
        # the row's CAD contribution to the Sheet TOTAL. Column E carries the
        # per-share session change, e.g. "-0.44 (-12.87% )".
        sheet_value_native = parse_price(row[10])
        sheet_fx_adjust = parse_price(row[11]) or 0.0
        change_match = re.match(r"\s*([+-]?[\d.]+)\s*\(\s*([+-]?[\d.]+)%", row[4] or "")
        h["covered_call"] = in_covered_call_block
        if cur_price:
            h["sheet_price"] = cur_price
        if sheet_value_native is not None:
            h["sheet_value_cad"] = sheet_value_native + sheet_fx_adjust
            h["sheet_cad_per_native"] = (
                (sheet_value_native + sheet_fx_adjust) / sheet_value_native
                if sheet_value_native else (1.0 if currency == "CAD" else None)
            )
        if change_match:
            h["sheet_change_abs"] = float(change_match.group(1))
            h["sheet_change_pct"] = float(change_match.group(2))
        # For off-Yahoo tickers, use sheet's current price as fallback
        if ticker.startswith("_") and cur_price:
            h["fallback_price"] = cur_price
        holdings.append(h)

    if allocation_totals:
        allocations = sorted(
            ((sector, round(percent, 2)) for sector, percent in allocation_totals.items()),
            key=lambda item: item[1],
            reverse=True,
        )
        allocation_total = round(sum(percent for _, percent in allocations), 2)
        if 99.5 <= allocation_total <= 100.5:
            if covered_call_allocations:
                combined = dict(allocation_totals)
                for sector, percent in covered_call_allocations.items():
                    combined[sector] = combined.get(sector, 0.0) + percent
                combined_total = sum(combined.values())
                allocations = sorted(
                    ((sector, round(percent * 100.0 / combined_total, 2)) for sector, percent in combined.items()),
                    key=lambda item: item[1],
                    reverse=True,
                )
                allocation_total = round(sum(percent for _, percent in allocations), 2)
            source = "Google Sheet · % of Fund"
            if covered_call_tickers:
                source += " incl. " + ", ".join(covered_call_tickers)
            meta["sector_allocations_pct"] = allocations
            meta["sector_allocation_total_pct"] = allocation_total
            meta["allocation_includes_covered_calls"] = list(covered_call_tickers)
            meta["allocation_source"] = source + " · live"
            meta["allocation_fetched_at_utc"] = datetime.now(timezone.utc).isoformat()
            meta["allocation_is_cached"] = False
            save_sheet_allocation_cache(meta)
        else:
            print(f"    ⚠️  Sheet allocation total is {allocation_total:.2f}%; using last verified allocation")
            meta.update(load_sheet_allocation_cache())
    else:
        print("    ⚠️  Sheet allocation rows missing; using last verified allocation")
        meta.update(load_sheet_allocation_cache())

    return holdings, meta


def fetch_official_cse_hg_quote():
    """Return HydroGraph's official CSE closing auction price.

    Yahoo can stop at the 15:59 continuous-session trade and omit the CSE
    16:10 market-on-close print. The exchange's own consolidated ticker is
    authoritative for the official daily close.
    """
    import json
    import re
    try:
        url = "https://thecse.com/listings/hydrograph-clean-power-inc/"
        response = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"},
            timeout=20,
        )
        response.raise_for_status()
        match = re.search(
            r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
            response.text,
            re.DOTALL,
        )
        if not match:
            return None
        data = json.loads(match.group(1))
        company = data["props"]["pageProps"]["staticCompanyData"]
        ticker = company.get("consolidated", {}).get("ticker") or company.get("ticker", {})
        price = float(ticker["Last Price"])
        previous = float(ticker["Previous Closing Price"])
        if not (0 < price < 1000 and 0 < previous < 1000):
            return None
        return {
            "price": price,
            "change": (price - previous) / previous * 100,
            "day_high": float(ticker["Days High Price"]) if ticker.get("Days High Price") else None,
            "day_low": float(ticker["Days Low Price"]) if ticker.get("Days Low Price") else None,
            "volume": ticker.get("Trading Volume"),
            "time": ticker.get("Time"),
            "source": "Canadian Securities Exchange",
        }
    except Exception as exc:
        print(f"    ⚠️  Official CSE HG quote unavailable: {exc}")
        return None


def yahoo_symbol(ticker):
    """Translate Google Finance exchange prefixes to Yahoo suffixes."""
    exchange_suffixes = {"CVE": ".V", "TSE": ".TO", "CNSX": ".CN"}
    if ":" in ticker:
        exchange, symbol = ticker.split(":", 1)
        suffix = exchange_suffixes.get(exchange.upper())
        if suffix:
            return symbol + suffix
    return ticker


def fetch_portfolio(usdcad=1.365, audusd=0.63):
    """Fetch Sheet holdings/totals first, then enrich prices with yfinance when available."""
    def to_usd(amount, currency):
        if currency == "CAD": return amount / usdcad
        if currency == "AUD": return amount * audusd
        return amount  # USD

    # Load holdings from Google Sheet; fall back to hardcoded list
    gs_holdings, gs_meta = fetch_holdings_from_gsheet()
    if gs_holdings:
        holdings_source = gs_holdings
        # Update module-level SECTORS from sheet data
        for h in gs_holdings:
            SECTORS[h["ticker"]] = h.get("sector") or "Other"
        # Build fallback prices from sheet data
        sheet_fallbacks = {
            h["ticker"]: h["fallback_price"]
            for h in gs_holdings if h.get("fallback_price")
        }
    else:
        holdings_source = HOLDINGS
        sheet_fallbacks = {}
        gs_meta = gs_meta or {}

    try:
        import yfinance as yf
    except ImportError:
        return {}, holdings_source, gs_meta

    results = {}
    official_hg = fetch_official_cse_hg_quote()
    for h in holdings_source:
        ticker   = h["ticker"]
        shares   = h["shares"]
        currency = h.get("currency", "CAD")

        # HydroGraph is MOC-eligible on the CSE. Use the exchange's 16:10
        # closing-auction print rather than Yahoo's 15:59 continuous-session
        # trade, which can differ materially on volatile days.
        if ticker == "HG.CN" and official_hg:
            p = official_hg["price"]
            value_usd = to_usd(p * shares, currency)
            results[ticker] = {
                "price": p,
                "change": official_hg["change"],
                "value": value_usd,
                "currency": currency,
                "fallback": False,
                "source": official_hg["source"],
            }
            continue

        # Off-Yahoo tickers: use sheet's live price
        if ticker.startswith("_"):
            p = sheet_fallbacks.get(ticker) or FALLBACK_PRICES.get(ticker)
            if p:
                value_usd = to_usd(p * shares, currency)
                results[ticker] = {"price": p, "change": None, "value": value_usd, "currency": currency, "fallback": True}
                continue

        try:
            t = yf.Ticker(yahoo_symbol(ticker))
            hist = t.history(period="1mo", auto_adjust=True)
            hist = hist[hist["Close"].notna()]
            if len(hist) >= 2:
                p   = float(hist["Close"].iloc[-1])
                pp  = float(hist["Close"].iloc[-2])
                chg = (p - pp) / pp * 100
            elif len(hist) == 1:
                p   = float(hist["Close"].iloc[-1])
                chg = None
            else:
                # Try fast_info, then fall back to t.info for OTC/delayed tickers (e.g. BNNLF)
                p = None; chg = None
                try:
                    fi = t.fast_info
                    p = getattr(fi, "last_price", None)
                except Exception:
                    pass
                if not p:
                    try:
                        info = t.info
                        p = info.get("regularMarketPrice") or info.get("currentPrice")
                    except Exception:
                        pass

            if p and p > 0:
                value_usd = to_usd(p * shares, currency)
                results[ticker] = {"price": p, "change": chg, "value": value_usd, "currency": currency, "fallback": False}
            else:
                results[ticker] = {"price": None, "change": None, "value": None, "currency": currency, "fallback": False}
        except Exception:
            results[ticker] = {"price": None, "change": None, "value": None, "currency": currency, "fallback": False}
    return results, holdings_source, gs_meta


def apply_completed_close_changes(portfolio_data, tickers):
    """Attach official completed-session close/change fields for the Daily."""
    from zoneinfo import ZoneInfo
    now = datetime.now(timezone.utc)
    official_hg = fetch_official_cse_hg_quote() if "HG.CN" in tickers else None
    for ticker in tickers:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(yahoo_symbol(ticker))}?range=1y&interval=1d&events=div%2Csplits"
            payload = requests.get(url, headers={"User-Agent": "Mozilla/5.0 NovaireSignal/1.0"}, timeout=10).json()
            result = payload["chart"]["result"][0]
            meta = result.get("meta", {})
            tz = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
            market_today = now.astimezone(tz).date()
            session_end = ((meta.get("currentTradingPeriod") or {}).get("regular") or {}).get("end")
            session_closed = bool(session_end and now.timestamp() >= float(session_end))
            closes = []
            completed_rows = []
            quote_rows = result["indicators"]["quote"][0]
            for index, stamp in enumerate(result.get("timestamp", [])):
                value = quote_rows.get("close", [])[index]
                row_date = datetime.fromtimestamp(stamp, timezone.utc).astimezone(tz).date()
                if row_date > market_today or (row_date == market_today and not session_closed):
                    continue
                if not value or value <= 0:
                    # Yahoo occasionally nulls the latest completed small-cap
                    # daily bar overnight while retaining its official close
                    # in meta.previousClose (HG on Aug 17 was C$6.84).
                    official_close = meta.get("previousClose")
                    market_time = meta.get("regularMarketTime")
                    if market_time and datetime.fromtimestamp(float(market_time), timezone.utc).astimezone(tz).date() == row_date:
                        official_close = meta.get("regularMarketPrice") or official_close
                    if index == len(result.get("timestamp", [])) - 1 and official_close:
                        value = official_close
                    else:
                        continue
                closes.append(float(value))
                completed_rows.append({
                    "date": str(row_date),
                    "market_date": row_date.isoformat(),
                    "close": float(value),
                    "high": quote_rows.get("high", [None] * len(result.get("timestamp", [])))[index],
                    "low": quote_rows.get("low", [None] * len(result.get("timestamp", [])))[index],
                })
            if closes:
                data = portfolio_data.setdefault(ticker, {})
                data["close_price"] = closes[-1]
                data["completed_market_date"] = completed_rows[-1]["market_date"]
                data["close_change"] = ((closes[-1] / closes[-2]) - 1) * 100 if len(closes) >= 2 else None
                data["previous_close"] = closes[-2] if len(closes) >= 2 else None
                data["close_session_date"] = completed_rows[-1]["date"]
                data["day_high"] = completed_rows[-1].get("high")
                data["day_low"] = completed_rows[-1].get("low")
                if ticker == "HG.CN" and official_hg:
                    if not data["day_high"] or data["day_high"] <= 0:
                        data["day_high"] = official_hg.get("day_high")
                    if not data["day_low"] or data["day_low"] <= 0:
                        data["day_low"] = official_hg.get("day_low")
        except Exception as exc:
            print(f"    ⚠️  Completed-close enrichment failed for {ticker}: {exc}")
    return portfolio_data


def calculate_sheet_daily_metrics(holdings, total_cad):
    """Daily P&L from the Sheet's own per-share session change, scoped to the
    same book as the Sheet TOTAL (covered-call block excluded).

    Fails closed (None) unless every in-total holding has a parsable change and
    CAD conversion, so the ROI denominator always matches Live CAD.
    """
    try:
        total_cad = float(total_cad)
    except (TypeError, ValueError):
        return None
    if not holdings or not math.isfinite(total_cad) or total_cad <= 0:
        return None
    pnl_cad = 0.0
    counted = 0
    for holding in holdings:
        if holding.get("covered_call"):
            continue
        # Use the percent change: the Sheet rounds the per-share dollar change
        # to cents, which zeroes out sub-dollar names (e.g. "0 (-1.45% )").
        pct = holding.get("sheet_change_pct")
        value_cad = holding.get("sheet_value_cad")
        if pct is None or value_cad is None or pct <= -100:
            return None
        pnl_cad += float(value_cad) * (float(pct) / 100.0) / (1.0 + float(pct) / 100.0)
        counted += 1
    previous = total_cad - pnl_cad
    if not counted or previous <= 0:
        return None
    return {
        "pnl_cad": pnl_cad,
        "roi_pct": pnl_cad / previous * 100.0,
        "previous_value_cad": previous,
        "session_dates": [],
        "source": "Google Sheet TFSA/WS session change · Sheet TOTAL scope",
    }


def calculate_portfolio_daily_metrics(portfolio_data, holdings, fx):
    """Calculate CAD performance from live prices vs adjacent completed closes.

    Fail closed unless every holding has a valid live price and prior completed
    session close. A partial-book return would be materially misleading.
    """
    try:
        usdcad = float(fx["usdcad"])
        audusd = float(fx["audusd"])
        if not all(math.isfinite(value) and value > 0 for value in (usdcad, audusd)):
            return None
    except (KeyError, TypeError, ValueError):
        return None

    rates = {"CAD": 1.0, "USD": usdcad, "AUD": audusd * usdcad}
    live_cad = previous_cad = 0.0
    session_dates = set()
    if not holdings:
        return None
    for holding in holdings:
        data = portfolio_data.get(holding.get("ticker"), {})
        try:
            shares = float(holding["shares"])
            live = float(data["price"])
            previous = float(data["previous_close"])
            rate = rates[holding.get("currency", "CAD")]
            if not all(math.isfinite(value) and value > 0 for value in (shares, live, previous, rate)):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        live_cad += shares * live * rate
        previous_cad += shares * previous * rate
        if data.get("close_session_date"):
            session_dates.add(str(data["close_session_date"]))

    if previous_cad <= 0:
        return None
    pnl_cad = live_cad - previous_cad
    return {
        "pnl_cad": pnl_cad,
        "roi_pct": pnl_cad / previous_cad * 100.0,
        "previous_value_cad": previous_cad,
        "session_dates": sorted(session_dates),
        "source": "adjacent valid completed-session daily bars",
    }


def fetch_catalysts(tickers):
    """Fetch recent verified news for every requested top holding.

    Yahoo often returns no news for Canadian small caps, so each symbol also
    gets an exact-company Google News RSS scan. A 14-day window retains useful
    conference and project catalysts without filling the card with old fluff.
    """
    cats = {}
    now = datetime.now(timezone.utc)
    fresh_cutoff = now - timedelta(days=14)
    curated = {}
    researched_tickers = set()
    try:
        with open(WEEKLY_CATALYSTS_PATH, "r", encoding="utf-8") as handle:
            researched = json.load(handle)
        researched_tickers = set(researched.get("items", {}))
        for ticker, item in researched.get("items", {}).items():
            pub_dt = datetime.fromisoformat(str(item["published"]).replace("Z", "+00:00"))
            if fresh_cutoff <= pub_dt <= now + timedelta(hours=2) and item.get("title") and item.get("url"):
                curated[ticker] = {
                    "title": item["title"], "pub_dt": pub_dt,
                    "source": item.get("source", "Issuer"), "url": item["url"],
                }
    except Exception as exc:
        print(f"  ⚠ Weekly catalyst research unavailable: {exc}")
    try:
        import yfinance as yf
    except ImportError:
        yf = None
    fallback_news_map = {}
    news_queries = {
        "HG.CN": "HydroGraph Clean Power",
        "_FVL_FALLBACK": "Freegold Limited Golden Summit",
        "FVL.TO": "Freegold Limited Golden Summit",
        "GLO.TO": "Global Atomic Dasa",
        "URNJ": "Sprott Junior Uranium Miners ETF",
        "BNNLF": "Bannerman Energy Etango",
        "VZLA.TO": "Vizsla Silver Panuco",
    }
    relevance_terms = {
        "HG.CN": ("hydrograph",),
        "_FVL_FALLBACK": ("freegold", "golden summit"),
        "FVL.TO": ("freegold", "golden summit"),
        "GLO.TO": ("global atomic", "dasa"),
        "URNJ": ("urnj", "sprott junior uranium"),
        "BNNLF": ("bannerman", "etango"),
        "VZLA.TO": ("vizsla silver", "panuco"),
    }

    for ticker in tickers:
        lookup_ticker = fallback_news_map.get(ticker, ticker)
        candidates = [curated[ticker]] if ticker in curated else []
        if ticker not in researched_tickers and yf is not None and not lookup_ticker.startswith("_"):
            try:
                for item in (yf.Ticker(lookup_ticker).news or []):
                    title = item.get("content", {}).get("title") or item.get("title", "")
                    pub_raw = item.get("content", {}).get("pubDate") or item.get("providerPublishTime", "")
                    pub_dt = None
                    try:
                        pub_dt = (datetime.fromtimestamp(pub_raw, tz=timezone.utc) if isinstance(pub_raw, (int, float))
                                  else datetime.fromisoformat(str(pub_raw).replace("Z", "+00:00")))
                    except Exception:
                        pass
                    source = (item.get("content", {}).get("provider", {}).get("displayName")
                              or item.get("publisher", ""))
                    content = item.get("content", {})
                    article_url = ((content.get("canonicalUrl") or {}).get("url")
                                   or (content.get("clickThroughUrl") or {}).get("url")
                                   or item.get("link") or "")
                    if title and pub_dt:
                        candidates.append({"title": title, "pub_dt": pub_dt, "source": source, "url": article_url})
            except Exception:
                pass

        query = None if ticker in researched_tickers else news_queries.get(ticker)
        if query:
            try:
                from urllib.parse import quote_plus
                from email.utils import parsedate_to_datetime
                import xml.etree.ElementTree as ET
                url = ("https://news.google.com/rss/search?q=" + quote_plus(f'"{query}" when:14d')
                       + "&hl=en-US&gl=US&ceid=US:en")
                response = requests.get(url, headers={"User-Agent": "NovaireSignal/1.0"}, timeout=10)
                response.raise_for_status()
                for item in ET.fromstring(response.content).findall("./channel/item"):
                    title = (item.findtext("title") or "").strip()
                    pub_raw = item.findtext("pubDate") or ""
                    if not title or not pub_raw:
                        continue
                    pub_dt = parsedate_to_datetime(pub_raw).astimezone(timezone.utc)
                    source_node = item.find("source")
                    source = ((source_node.text or "Google News").strip()
                              if source_node is not None else "Google News")
                    article_url = (item.findtext("link") or "").strip()
                    candidates.append({"title": title, "pub_dt": pub_dt, "source": source, "url": article_url})
            except Exception:
                pass

        terms = relevance_terms.get(ticker, ())
        candidates = [c for c in candidates
                      if fresh_cutoff <= c["pub_dt"] <= now + timedelta(hours=2)
                      and (not terms or any(term in c["title"].lower() for term in terms))]
        if candidates:
            best = max(candidates, key=lambda c: c["pub_dt"])
            cats[ticker] = {"title": best["title"], "date": best["pub_dt"].strftime("%b %-d"),
                            "source": best["source"], "url": best.get("url", ""), "fresh": True}
        else:
            cats[ticker] = None
    return cats

def parse_yahoo_chart_quote(payload, *, period="futures session"):
    """Parse the latest two valid adjacent Yahoo chart bars."""
    try:
        result = payload["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0].get("close") or []
        valid = [
            (int(ts), float(close))
            for ts, close in zip(timestamps, closes)
            if close is not None and float(close) > 0
        ]
        if len(valid) < 2:
            return None
        previous = valid[-2][1]
        price = valid[-1][1]
        quote_ts = int(result.get("meta", {}).get("regularMarketTime") or valid[-1][0])
        return {
            "price": price,
            "previous": previous,
            "change": (price - previous) / previous * 100,
            "source": "Yahoo Finance",
            "period": period,
            "quote_time": datetime.fromtimestamp(quote_ts, timezone.utc).isoformat().replace("+00:00", "Z"),
        }
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        return None


def build_exchange_futures_quote(yahoo, investing=None):
    """Use the canonical front-month exchange future; keep one exchange fallback."""
    investing = investing or {}
    if yahoo.get("price") is not None and yahoo.get("change") is not None:
        return {**yahoo, "source": "Yahoo Finance · CME/CBOT front month",
                "period": "front-month exchange futures session", "is_fallback": False}
    exchange = investing.get("exchange") or {}
    return {**yahoo, "price": exchange.get("price"), "change": exchange.get("change"),
            "source": "Investing.com · CME/CBOT front month",
            "period": "front-month exchange futures session", "is_fallback": True}


def parse_investing_futures(markdown):
    mappings = {
        "ES=F": {"exchange": "S&P 500", "derived": "US 500"},
        "NQ=F": {"exchange": "Nasdaq 100", "derived": "US Tech 100"},
        "YM=F": {"exchange": "Dow Jones", "derived": "US 30"},
    }
    lines = [line for line in str(markdown).splitlines() if line.strip().startswith("|")]
    parsed = {symbol: {} for symbol in mappings}
    for symbol, names in mappings.items():
        for kind, name in names.items():
            row = next((line for line in lines if f"**{name}**" in line and (("derived" in line) == (kind == "derived"))), None)
            if not row:
                continue
            cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
            try:
                price = float(cells[3].replace(",", ""))
                change = float(cells[7].replace("%", "").replace("−", "-").replace("+", ""))
            except (IndexError, ValueError):
                continue
            parsed[symbol][kind] = {"price": price, "change": change,
                                    "name": "Investing.com Exchange" if kind == "exchange" else "Investing.com Derived"}
    return parsed


def _free_extract_live_page(url: str) -> str:
    """Run the vendored live extractor behind an absolute wall-clock deadline."""
    helper = Path(__file__).resolve().parent / "scripts" / "free_web.py"
    socket_timeout = float(os.environ.get("SIGNAL_FREE_EXTRACT_IO_TIMEOUT_SECONDS", "8"))
    deadline = float(os.environ.get("SIGNAL_FREE_EXTRACT_DEADLINE_SECONDS", "12"))
    command = [
        sys.executable, str(helper), "extract", url, "--live-only",
        "--timeout", str(socket_timeout),
    ]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, _stderr = process.communicate(timeout=deadline)
        except subprocess.TimeoutExpired:
            # Kill the isolated group so future helper implementations cannot
            # leak descendants after the retrieval deadline expires.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            return ""
    except (OSError, ValueError):
        return ""
    if process.returncode != 0:
        return ""
    try:
        hit = json.loads(stdout)
    except (TypeError, json.JSONDecodeError):
        return ""
    return (hit.get("content") or "") if not hit.get("error") else ""


_FIRECRAWL_BLOCKED_HOSTS: set[str] = set()


def scrape_page_text(url: str) -> str:
    """Try finite-timeout local/free extraction; paid Firecrawl is explicit opt-in."""
    key = os.environ.get("FIRECRAWL_API_KEY")
    host = (urlsplit(url).hostname or "").lower()
    endpoints = []
    local = (os.environ.get("FIRECRAWL_API_URL") or "").rstrip("/")
    if not local:
        try:
            with open("/root/clawd/.secrets", encoding="utf-8") as secrets:
                for raw in secrets:
                    if raw.startswith("FIRECRAWL_API_URL="):
                        local = raw.split("=", 1)[1].strip().strip('"').strip("'").rstrip("/")
                        break
        except OSError:
            pass
    if local and host not in _FIRECRAWL_BLOCKED_HOSTS:
        endpoints.append(local + "/v2/scrape")
    if (key and os.environ.get("SIGNAL_ALLOW_PAID_FIRECRAWL") == "1"
            and host not in _FIRECRAWL_BLOCKED_HOSTS):
        endpoints.append("https://api.firecrawl.dev/v2/scrape")
    for endpoint_index, endpoint in enumerate(endpoints):
        headers = {"Content-Type": "application/json"}
        if key and "api.firecrawl.dev" in endpoint:
            headers["Authorization"] = f"Bearer {key}"
        try:
            response = requests.post(
                endpoint,
                headers=headers,
                json={"url": url, "formats": ["markdown"], "onlyMainContent": True,
                      "timeout": 8000},
                timeout=(2, 8),
            )
            if response.status_code == 200:
                markdown = response.json().get("data", {}).get("markdown", "") or ""
                stripped = markdown.strip()
                if len(stripped) >= 40 and stripped not in {"401", "403", "429"}:
                    return markdown
                if stripped in {"401", "403", "429"}:
                    # Do not spend the same run retrying a host known to reject
                    # this server (the commodities page shares the same WAF).
                    if endpoint_index == len(endpoints) - 1:
                        _FIRECRAWL_BLOCKED_HOSTS.add(host)
                    continue
            elif response.status_code in {401, 402, 403, 429, 500, 502, 503, 504}:
                if endpoint_index == len(endpoints) - 1:
                    _FIRECRAWL_BLOCKED_HOSTS.add(host)
                continue
        except Exception:
            pass
    return _free_extract_live_page(url)


def fetch_investing_futures():
    markdown = scrape_page_text("https://www.investing.com/indices/indices-futures")
    if not markdown:
        return {}
    return parse_investing_futures(markdown)


def fetch_market_futures():
    """Fetch canonical front-month US index futures with an exchange-only fallback."""
    investing = {}
    try:
        investing = fetch_investing_futures()
    except Exception:
        pass
    results = {}
    for symbol, meta in MARKET_FUTURES.items():
        try:
            response = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
                params={"range": "1mo", "interval": "1d"},
                headers={"User-Agent": "NovaireSignal/1.0"},
                timeout=10,
            )
            parsed = parse_yahoo_chart_quote(response.json())
        except Exception:
            parsed = None
        yahoo = parsed or {
            "price": None, "previous": None, "change": None,
            "source": "Yahoo Finance", "period": "futures session", "quote_time": None,
        }
        results[symbol] = {**meta, **build_exchange_futures_quote(yahoo, investing.get(symbol))}
    return results


def fetch_market_indices():
    """Fetch the S&P 500, Nasdaq Composite, and Dow cash indexes."""
    results = {}
    for symbol, meta in MARKET_INDICES.items():
        try:
            response = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
                params={"range": "1mo", "interval": "1d"},
                headers={"User-Agent": "NovaireSignal/1.0"},
                timeout=10,
            )
            parsed = parse_yahoo_chart_quote(response.json(), period="cash session")
        except Exception:
            parsed = None
        results[symbol] = {**meta, **(parsed or {
            "price": None, "previous": None, "change": None,
            "source": "Yahoo Finance", "period": "cash session", "quote_time": None,
        })}
    return results


def parse_tencent_index_quote(text):
    """Parse a qt.gtimg.cn quote: price, prior close, % change, Beijing timestamp."""
    try:
        fields = text.split('"', 2)[1].split("~")
        price, previous, change = float(fields[3]), float(fields[4]), float(fields[32])
        stamp = fields[30]
        if price <= 0 or previous <= 0 or len(stamp) != 14:
            return None
        beijing = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone(timedelta(hours=8)))
        return {"price": price, "previous": previous, "change": change,
                "source": "Tencent Finance · SSE/SZSE", "period": "China A-share session",
                "quote_time": beijing.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
    except (IndexError, ValueError):
        return None


def fetch_market_signals():
    """Nike (adjacent NYSE daily bars) and China's CSI 300 benchmark."""
    if not MARKET_SIGNALS:
        return {}
    results = {symbol: {**meta, "price": None, "previous": None, "change": None, "quote_time": None}
               for symbol, meta in MARKET_SIGNALS.items()}
    try:
        response = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/NKE",
                                params={"range": "1mo", "interval": "1d"},
                                headers={"User-Agent": "NovaireSignal/1.0"}, timeout=10)
        parsed = parse_yahoo_chart_quote(response.json(), period="NYSE session")
        if parsed:
            results["NKE"].update({**parsed, "source": "Yahoo Finance · NYSE"})
    except Exception:
        pass
    try:
        response = requests.get("https://qt.gtimg.cn/q=sh000300", timeout=10)
        parsed = parse_tencent_index_quote(response.content.decode("gbk", errors="replace"))
        if parsed:
            results["CSI300"].update(parsed)
    except Exception:
        pass
    return results


def parse_rbob_crack(rbob_payload, wti_payload):
    """Calculate the aligned front-month RBOB-WTI 1:1 crack in USD/bbl."""
    def bars(payload):
        result = payload["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        closes = result["indicators"]["quote"][0].get("close") or []
        return {datetime.fromtimestamp(int(ts), timezone.utc).date().isoformat(): (int(ts), float(close))
                for ts, close in zip(timestamps, closes)
                if close is not None and float(close) > 0}

    rbob_bars, wti_bars = bars(rbob_payload), bars(wti_payload)
    common = sorted(set(rbob_bars) & set(wti_bars))
    if len(common) < 2:
        raise ValueError("Fewer than two aligned RBOB/WTI trading dates")
    previous_day, current_day = common[-2:]
    previous = rbob_bars[previous_day][1] * 42 - wti_bars[previous_day][1]
    price = rbob_bars[current_day][1] * 42 - wti_bars[current_day][1]
    current_ts = max(rbob_bars[current_day][0], wti_bars[current_day][0])
    if previous == 0:
        raise ValueError("Previous crack spread is zero")
    return {"price": price, "previous": previous, "change": (price - previous) / abs(previous) * 100,
            "source": "Yahoo Finance (calculated)", "period": "adjacent futures sessions",
            "quote_time": datetime.fromtimestamp(current_ts, timezone.utc).isoformat().replace("+00:00", "Z"),
            "formula": "RBOB × 42 − WTI"}


def fetch_rbob_crack():
    payloads = []
    for symbol in ("RB=F", "CL=F"):
        response = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
            params={"range": "1mo", "interval": "1d"},
            headers={"User-Agent": "NovaireSignal/1.0"}, timeout=10)
        response.raise_for_status()
        payloads.append(response.json())
    return parse_rbob_crack(*payloads)


def fetch_diesel():
    """Fetch front-month NY Harbor ULSD and quote it in USD per barrel."""
    response = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote('HO=F', safe='')}",
        params={"range": "1mo", "interval": "1d"},
        headers={"User-Agent": "NovaireSignal/1.0"}, timeout=10)
    response.raise_for_status()
    parsed = parse_yahoo_chart_quote(response.json())
    if not parsed or parsed.get("price") is None:
        raise ValueError("Diesel futures quote unavailable")
    parsed["price"] *= 42
    if parsed.get("previous") is not None:
        parsed["previous"] *= 42
    parsed.update({"source": "Yahoo Finance (NYMEX ULSD)", "period": "futures session"})
    return parsed


def fetch_yahoo_commodity_fallback():
    """Return core commodity quotes when the canonical Investing feed is down."""
    mapping = {"GOLD": "GC=F", "SILVER": "SI=F", "COPPER": "HG=F", "WTI": "CL=F"}
    quotes = {}
    for key, symbol in mapping.items():
        response = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
            params={"range": "1mo", "interval": "1d"},
            headers={"User-Agent": "NovaireSignal/1.0"}, timeout=10)
        response.raise_for_status()
        parsed = parse_yahoo_chart_quote(response.json())
        if not parsed or parsed.get("price") is None:
            raise ValueError(f"{symbol} commodity fallback unavailable")
        parsed.update({"source": "Yahoo Finance fallback", "period": "futures session"})
        quotes[key] = parsed
    return quotes


URANIUM_TE_RE = re.compile(
    r'Uranium\s+[a-z ]{2,40}?\b(?:to|at)\s+(\d+(?:\.\d+)?)\s*USD/Lbs\s+on\s+'
    r'([A-Z][a-z]+ \d{1,2}, \d{4})(?:,\s*(up|down)\s+(\d+(?:\.\d+)?)%)?')


def parse_uranium_te(html):
    """Parse Trading Economics' dated uranium print, verb-agnostic.

    Anchored on "USD/Lbs on <Month D, YYYY>" so the page's forecast sentence
    ("expected to trade at 92.50 USD/LBS by the end of this quarter") can never
    be mistaken for the price (it was, until 2026-11-11). Mirrors
    api/commodities.js parseUranium.
    """
    m = URANIUM_TE_RE.search(str(html).replace("&#39;", "'"))
    if not m:
        return None
    price = float(m.group(1))
    if not 10 < price < 1000:
        return None
    change = None
    if m.group(3):
        change = float(m.group(4)) * (-1 if m.group(3) == "down" else 1)
    try:
        as_of = datetime.strptime(m.group(2), "%B %d, %Y").replace(tzinfo=timezone.utc)
        quote_time = as_of.isoformat().replace("+00:00", "Z")
    except ValueError:
        quote_time = None
    return {"price": price, "change": change, "source": "Trading Economics",
            "period": "U3O8 benchmark, daily", "quote_time": quote_time}


def fetch_commodities():
    """Fetch six resource benchmarks, including barrel-equivalent ULSD diesel."""
    symbols = {
        "GOLD": {"name": "Gold",        "unit": "/oz",  "cls": "c-gold"},
        "SILVER": {"name": "Silver",      "unit": "/oz",  "cls": "c-silver"},
        "COPPER": {"name": "Copper",      "unit": "/lb",  "cls": "c-copper"},
        "WTI": {"name": "Crude Oil", "unit": "/bbl", "cls": "c-oil"},
        "URANIUM_SPOT": {"name": "Uranium", "unit": "/lb", "cls": "c-uranium"},
        "DIESEL": {"name": "Diesel", "unit": "/bbl", "cls": "c-gas"},
    }
    results = {key: {**meta, "price": None, "change": None,
                     "source": "Investing.com", "period": "daily",
                     "quote_time": None} for key, meta in symbols.items()}
    try:
        markdown = scrape_page_text("https://www.investing.com/commodities/real-time-futures")
        if not markdown:
            raise RuntimeError("Investing.com scrape empty (Firecrawl + free extract)")
        slugs = {"GOLD": "gold", "SILVER": "silver", "COPPER": "copper",
                 "WTI": "crude-oil"}
        for key, slug in slugs.items():
            marker = f"](https://www.investing.com/commodities/{slug} \""
            row = next((line for line in markdown.splitlines() if marker in line), None)
            if not row:
                continue
            cells = [cell.strip() for cell in row.strip().strip('|').split('|')]
            if len(cells) >= 8:
                results[key]["price"] = float(cells[3].replace(',', ''))
                results[key]["change"] = float(cells[7].rstrip('%').replace('−', '-'))
        results_quote_time = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        for item in results.values():
            if item["price"] is not None:
                item["quote_time"] = results_quote_time
    except Exception:
        pass

    # Investing can return a valid but incomplete table without raising. Fill
    # every missing core quote individually instead of only falling back when
    # the entire scrape throws; otherwise a partial page blanks four tiles and
    # the deploy guard correctly blocks the whole scheduled refresh.
    missing_core = {key for key in ("GOLD", "SILVER", "COPPER", "WTI")
                    if results[key]["price"] is None}
    if missing_core:
        try:
            for key, parsed in fetch_yahoo_commodity_fallback().items():
                if key in missing_core:
                    results[key].update(parsed)
        except Exception:
            pass

    # Front-month NY Harbor ULSD, converted from USD/gallon to USD/barrel.
    try:
        results["DIESEL"].update(fetch_diesel())
    except Exception:
        pass

    # Uranium is absent from Investing.com's futures screen. Preserve the
    # pre-migration Trading Economics U3O8 benchmark rather than silently
    # shrinking the user's approved commodity set to one provider's list.
    try:
        r = requests.get("https://tradingeconomics.com/commodity/uranium",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
        parsed = parse_uranium_te(r.text)
        if parsed:
            results["URANIUM_SPOT"].update(parsed)
    except Exception:
        pass
    return results

def quote_timestamp_is_fresh(close_time_ms, *, now_ms=None, max_age_seconds=300):
    """Return True only for an exchange quote updated within the allowed age."""
    try:
        close_time_ms = int(close_time_ms)
        now_ms = int(now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000)
    except (TypeError, ValueError):
        return False
    age_ms = now_ms - close_time_ms
    return 0 <= age_ms <= max_age_seconds * 1000


def fetch_crypto():
    ids = {"bitcoin":"BTC", "ethereum":"ETH", "solana":"SOL", "cardano":"ADA",
           "the-open-network":"TON", "sui":"SUI", "zcash":"ZEC", "midnight-3":"NIGHT"}
    results = {ticker: {"price": None, "change": None, "market_cap": 0,
                        "source": None, "quote_time": None} for ticker in ids.values()}
    try:
        rows = requests.get("https://api.coingecko.com/api/v3/coins/markets",
            params={"vs_currency":"usd", "ids":",".join(ids), "price_change_percentage":"24h"},
            headers={"User-Agent":"NovaireSignal/1.0"}, timeout=12).json()
        for row in rows:
            ticker = ids.get(row.get("id"))
            if ticker:
                results[ticker] = {"price": row.get("current_price"),
                    "change": row.get("price_change_percentage_24h"),
                    "day_high": row.get("high_24h"), "day_low": row.get("low_24h"),
                    "market_cap": row.get("market_cap") or 0,
                    "source": "CoinGecko", "quote_time": row.get("last_updated")}
    except Exception:
        pass

    # Binance is the faster live-price layer; CoinGecko remains the market-cap
    # source and the fallback quote. TON trades on Binance under its active
    # GRAM successor pair; the retired TONUSDT endpoint is stale. XRP stays excluded.
    for ticker, pair in CRYPTO_BINANCE_PAIRS.items():
        try:
            d = requests.get(f"https://api.binance.com/api/v3/ticker/24hr?symbol={pair}", timeout=8).json()
            if quote_timestamp_is_fresh(d.get("closeTime")):
                results[ticker]["price"] = float(d["lastPrice"])
                results[ticker]["change"] = float(d["priceChangePercent"])
                if d.get("highPrice") is not None:
                    results[ticker]["day_high"] = float(d["highPrice"])
                if d.get("lowPrice") is not None:
                    results[ticker]["day_low"] = float(d["lowPrice"])
                results[ticker]["source"] = "Binance"
                results[ticker]["quote_time"] = datetime.fromtimestamp(
                    int(d["closeTime"]) / 1000, timezone.utc
                ).isoformat().replace("+00:00", "Z")
        except Exception:
            pass
    return results

def fetch_polymarket():
    """Fetch Barron147 live positions from Polymarket with % P&L"""
    INCEPTION_COST = 222.00  # total funds deposited into Polymarket — confirmed by Novaire Mar 15
    INCEPTION_TS = 1772496000  # epoch: 2026-03-03 00:00 UTC — ignore all activity before this
    try:
        import urllib.request, json
        PROXY = "0xC1541b2af765e4d1013337084D889d0DB302Aa0e"
        cache_bust = int(datetime.now(timezone.utc).timestamp())
        url = f"https://data-api.polymarket.com/positions?user={PROXY}&_t={cache_bust}"
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            positions = json.loads(resp.read())

        # Get cash balance. Polymarket trading cash can sit in CLOB collateral
        # rather than plain wallet USDC.e, so check the authenticated CLOB balance
        # first and fall back to on-chain USDC.e on the proxy wallet.
        est_cash = 0
        try:
            import os as _os
            from py_clob_client.client import ClobClient as _ClobClient
            from py_clob_client.clob_types import BalanceAllowanceParams as _BalanceAllowanceParams, AssetType as _AssetType
            _key = _os.getenv("POLYMARKET_PRIVATE_KEY")
            if _key:
                _client = _ClobClient("https://clob.polymarket.com", key=_key, chain_id=137, signature_type=1, funder=PROXY)
                _client.set_api_creds(_client.create_or_derive_api_creds())
                _bal = _client.get_balance_allowance(_BalanceAllowanceParams(asset_type=_AssetType.COLLATERAL))
                est_cash = int(_bal.get("balance", 0)) / 1e6
        except Exception as _e:
            est_cash = 0

        if est_cash <= 0:
            try:
                import requests as _rq
                addr_padded = PROXY[2:].lower().zfill(64)
                call_data = '0x70a08231' + addr_padded
                usdc_e = '0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174'
                rpc_r = _rq.post('https://polygon-bor-rpc.publicnode.com',
                    json={'jsonrpc':'2.0','method':'eth_call','params':[{'to':usdc_e,'data':call_data},'latest'],'id':1},
                    timeout=10)
                est_cash = int(rpc_r.json().get('result', '0x0'), 16) / 1e6
            except:
                est_cash = 0

        live = []
        total_position_val = 0
        for p in positions:
            val = float(p.get("currentValue", p.get("value", 0)))
            if val < 0.01:
                continue
            title = p.get("title", "?")
            outcome = p.get("outcome", "?")
            pct_pnl = float(p.get("percentPnl", 0))
            if len(title) > 50:
                title = title[:47] + "..."
            total_position_val += val
            live.append({"title": title, "outcome": outcome, "pct_pnl": pct_pnl, "value": val})

        # Largest weighted position first (by current position value)
        live.sort(key=lambda x: x.get("value", 0), reverse=True)

        # Inception ROI: cash + positions vs starting capital
        total_account = total_position_val + max(est_cash, 0)
        inception_roi = ((total_account / INCEPTION_COST) - 1) * 100 if INCEPTION_COST > 0 else 0

        return {
            "positions": live[:6],
            "total_account": total_account,
            "cash": max(est_cash, 0),
            "inception_roi": inception_roi,
        }
    except Exception as e:
        print(f"  ⚠ Polymarket fetch failed: {e}")
        return {"positions": [], "total_account": 0, "inception_roi": 0}

def fetch_alpaca():
    """Fetch Alpaca positions: Tier 1 = Volume Scalp (executor.py), Tier 2 = Livermore Darvas Microcap"""
    TIER1_INCEPTION = 250.0  # Tier 1 — Alpaca Volume Scalp (automated momentum)
    TIER2_INCEPTION = 250.0  # Tier 2 — Livermore Darvas Microcap (Darvas box breakout)
    TOTAL_INCEPTION = 500.0
    try:
        import urllib.request, json as _json, os as _os
        KEY = _os.getenv("ALPACA_API_KEY") or _os.getenv("APCA_API_KEY_ID")
        SECRET = _os.getenv("ALPACA_SECRET_KEY") or _os.getenv("APCA_API_SECRET_KEY")
        BASE = (_os.getenv("ALPACA_BASE_URL") or "https://api.alpaca.markets").rstrip("/")
        DATA_BASE = "https://data.alpaca.markets"
        if not KEY or not SECRET:
            raise RuntimeError("Missing Alpaca API credentials in environment")

        def alpaca_get(url, timeout=10):
            req = urllib.request.Request(url, headers={
                "APCA-API-KEY-ID": KEY, "APCA-API-SECRET-KEY": SECRET})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return _json.loads(resp.read())

        def completed_bar_metrics(symbol):
            """Return adjacent completed Alpaca daily bars for the Daily page."""
            try:
                payload = alpaca_get(f"{DATA_BASE}/v2/stocks/{symbol}/bars?timeframe=1Day&limit=3&adjustment=raw", timeout=6)
                bars = [bar for bar in payload.get("bars", []) if all(bar.get(key) for key in ("c", "h", "l", "t"))]
                if len(bars) < 2:
                    return {}
                prior, latest = bars[-2], bars[-1]
                prior_close = float(prior["c"])
                close = float(latest["c"])
                return {
                    "close_change": (close / prior_close - 1) * 100,
                    "day_high": float(latest["h"]),
                    "day_low": float(latest["l"]),
                    "completed_market_date": str(latest["t"])[:10],
                }
            except Exception:
                return {}

        # Account info
        acct = alpaca_get(f"{BASE}/v2/account")

        cash = float(acct.get("cash", 0))

        # Positions
        positions = alpaca_get(f"{BASE}/v2/positions")

        # Load tier tags
        tier1_syms = []
        try:
            import os as _os
            tags_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "../alpaca/tier_tags.json")
            with open(tags_path) as tf:
                tags = _json.load(tf)
            tier1_syms = tags.get("tier1_scalp", {}).get("symbols", [])
        except Exception:
            pass  # No tags yet, default all to tier1

        tier1_positions = []
        tier2_positions = []

        for p in positions:
            symbol = p.get("symbol", "?")
            pct_pnl = float(p.get("unrealized_plpc", 0)) * 100
            side = p.get("side", "long")
            cost = float(p.get("cost_basis", 0))
            # Alpaca is canonical for current holdings, marks and position P&L.
            # The live edge endpoint refreshes these fields again in the browser.
            mval = abs(float(p.get("market_value", 0)))
            pct_pnl = float(p.get("unrealized_plpc", 0)) * 100
            day_change = float(p.get("change_today", 0) or 0) * 100
            entry = {"symbol": symbol, "pct_pnl": pct_pnl, "side": side, "cost": cost, "market_value": mval, "day_change": day_change, "qty": abs(float(p.get("qty", 0) or 0))}
            entry.update(completed_bar_metrics(symbol))
            # Tier 1 = Volume Scalp (executor.py); Tier 2 = Livermore Darvas
            if symbol in tier1_syms or not tier1_syms:
                tier1_positions.append(entry)
            else:
                tier2_positions.append(entry)

        tier2_positions.sort(key=lambda x: -abs(x["pct_pnl"]))
        tier1_positions.sort(key=lambda x: -abs(x["pct_pnl"]))

        # Load realized P&L by tier (tracked in tier_realized_pnl.json)
        t1_realized = 0.0
        t2_realized = 0.0
        t1_trade_count = 0
        t2_trade_count = 0
        try:
            import os as _os
            rpnl_path = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "../alpaca/tier_realized_pnl.json")
            with open(rpnl_path) as rf:
                rpnl = _json.load(rf)
            t1_realized = float(rpnl.get("tier1_scalp", {}).get("realized_pnl", 0))
            t2_realized = float(rpnl.get("tier2_darvas", {}).get("realized_pnl", 0))
            t1_trade_count = int(rpnl.get("tier1_scalp", {}).get("trade_count", 0))
            t2_trade_count = int(rpnl.get("tier2_darvas", {}).get("trade_count", 0))
        except Exception:
            pass

        # Tier equity = inception + realized P&L + open position unrealized P&L
        tier1_cost = sum(p["cost"] for p in tier1_positions)
        tier2_cost = sum(p["cost"] for p in tier2_positions)
        tier1_val = sum(p["market_value"] for p in tier1_positions)
        tier2_val = sum(p["market_value"] for p in tier2_positions)
        tier1_open_pnl = tier1_val - tier1_cost
        tier2_open_pnl = tier2_val - tier2_cost

        tier1_equity = TIER1_INCEPTION + t1_realized + tier1_open_pnl
        tier2_equity = TIER2_INCEPTION + t2_realized + tier2_open_pnl
        tier1_cash = max(0, tier1_equity - tier1_val)
        tier2_cash = max(0, tier2_equity - tier2_val)

        tier1_roi = ((tier1_equity / TIER1_INCEPTION) - 1) * 100 if TIER1_INCEPTION > 0 else 0
        tier2_roi = ((tier2_equity / TIER2_INCEPTION) - 1) * 100 if TIER2_INCEPTION > 0 else 0
        equity = cash + tier1_val + tier2_val
        inception_roi = ((equity / TOTAL_INCEPTION) - 1) * 100 if TOTAL_INCEPTION > 0 and equity > 0 else 0
        invested_value = tier1_val + tier2_val
        for entry in tier1_positions + tier2_positions:
            entry["portfolio_weight"] = (entry["market_value"] / invested_value * 100) if invested_value > 0 else 0

        return {
            "tier2_positions": tier2_positions,
            "tier1_positions": tier1_positions,
            "tier2_roi": tier2_roi,
            "tier1_roi": tier1_roi,
            "tier2_equity": tier2_equity,
            "tier1_equity": tier1_equity,
            "tier2_cash": tier2_cash,
            "tier1_cash": tier1_cash,
            "t1_realized": t1_realized,
            "t2_realized": t2_realized,
            "t1_trade_count": t1_trade_count,
            "t2_trade_count": t2_trade_count,
            "inception_roi": inception_roi,
            "equity": equity,
            "last_equity": float(acct["last_equity"]) if acct.get("last_equity") is not None else None,
            "cash": cash,
            "funded": equity > 0,
            # Legacy compat
            "positions": tier2_positions + tier1_positions,
        }
    except Exception as e:
        print(f"  ⚠ Direct Alpaca fetch failed: {e}; trying Novaire Signal live summary")
        try:
            # Scheduled generation does not always inherit Alpaca credentials, while the
            # Vercel endpoint does. Use that canonical live endpoint instead of silently
            # deleting the Novairecito account from both rendered surfaces.
            summary = requests.get(
                "https://novairesignal.com/api/alpaca-summary",
                headers={"User-Agent": "NovaireSignalGenerator/1.0"},
                timeout=15,
            )
            summary.raise_for_status()
            payload = summary.json()
            positions = []
            for item in payload.get("positions", []):
                positions.append({
                    "symbol": item.get("symbol", "?"),
                    "pct_pnl": float(item.get("pctPnl", 0) or 0),
                    "side": item.get("side", "long"),
                    "cost": float(item.get("costBasis", item.get("marketValue", 0)) or 0),
                    "market_value": float(item.get("marketValue", 0) or 0),
                    "day_change": float(item.get("dayChange", 0) or 0),
                    "portfolio_weight": float(item.get("portfolioWeight", 0) or 0),
                })
            equity = float(payload.get("equity", 0) or 0)
            invested = sum(item["market_value"] for item in positions)
            return {
                "tier2_positions": positions,
                "tier1_positions": [],
                "tier2_roi": float(payload.get("inceptionRoi", 0) or 0),
                "tier1_roi": 0,
                "tier2_equity": equity,
                "tier1_equity": 0,
                "tier2_cash": max(equity - invested, 0),
                "tier1_cash": 0,
                "t1_realized": 0,
                "t2_realized": 0,
                "t1_trade_count": int(payload.get("tradeCount", 0) or 0),
                "t2_trade_count": 0,
                "inception_roi": float(payload.get("inceptionRoi", 0) or 0),
                "equity": equity,
                "last_equity": float(payload["lastEquity"]) if payload.get("lastEquity") is not None else None,
                "cash": max(equity - invested, 0),
                "funded": bool(payload.get("ok")) and equity > 0,
                "positions": positions,
            }
        except Exception as fallback_error:
            print(f"  ⚠ Alpaca live-summary fallback failed: {fallback_error}")
            return {"tier2_positions": [], "tier1_positions": [], "tier2_roi": 0, "tier1_roi": 0,
                    "tier2_equity": 0, "tier1_equity": 0, "tier2_cash": 0, "tier1_cash": 0,
                    "t1_realized": 0, "t2_realized": 0, "t1_trade_count": 0, "t2_trade_count": 0,
                    "inception_roi": 0, "equity": 0, "cash": 0, "funded": False, "positions": []}

def fetch_fx():
    try:
        import yfinance as yf
        r = yf.Ticker("CADUSD=X").history(period="2d")
        usdcad = 1.0 / float(r["Close"].iloc[-1]) if len(r) >= 1 else 1.365
    except Exception:
        usdcad = 1.365
    try:
        import yfinance as yf
        r2 = yf.Ticker("AUDUSD=X").history(period="2d")
        audusd = float(r2["Close"].iloc[-1]) if len(r2) >= 1 else 0.630
    except Exception:
        audusd = 0.630
    return {"usdcad": usdcad, "audusd": audusd}


def fetch_fx_rates():
    """Fetch 1 USD rates and prior-trading-day moves from one consistent daily source."""
    currencies = ("CAD", "THB", "AUD", "COP", "EUR", "RUB", "KRW", "JPY")
    icons = {
        "CAD": "🇨🇦", "THB": "🇹🇭", "AUD": "🇦🇺",
        "COP": "🇨🇴", "EUR": "🇪🇺", "RUB": "🇷🇺", "KRW": "🇰🇷", "JPY": "🇯🇵",
    }
    symbols = {
        "CAD": "$", "THB": "฿", "AUD": "$",
        "COP": "$", "EUR": "€", "RUB": "₽", "KRW": "₩", "JPY": "¥",
    }

    def fetch_snapshot(version):
        if version == "latest":
            urls = (
                "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.min.json",
                "https://latest.currency-api.pages.dev/v1/currencies/usd.min.json",
            )
        else:
            urls = (
                f"https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@{version}/v1/currencies/usd.min.json",
                f"https://{version}.currency-api.pages.dev/v1/currencies/usd.min.json",
            )
        last_error = None
        for url in urls:
            try:
                response = requests.get(url, timeout=12, headers={"User-Agent": "NovaireSignal/1.0"})
                response.raise_for_status()
                payload = response.json()
                if payload.get("date") and isinstance(payload.get("usd"), dict):
                    return payload
                raise ValueError("Malformed FX snapshot")
            except Exception as exc:
                last_error = exc
        raise last_error or RuntimeError("FX source unavailable")

    try:
        latest = fetch_snapshot("latest")
        latest_date = datetime.strptime(latest["date"], "%Y-%m-%d").date()
        weekday = latest_date.weekday()  # Monday=0
        days_back = 3 if weekday == 0 else 2 if weekday == 6 else 1
        previous = fetch_snapshot((latest_date - timedelta(days=days_back)).isoformat())
        results = {}
        for currency in currencies:
            key = currency.lower()
            rate = float(latest["usd"][key])
            previous_rate = float(previous["usd"][key])
            if not math.isfinite(rate) or rate <= 0 or not math.isfinite(previous_rate) or previous_rate <= 0:
                raise ValueError(f"Invalid FX history for {currency}")
            change = ((rate / previous_rate) - 1.0) * 100.0
            if rate >= 1000:
                fmt = f"{rate:,.0f}"
            elif rate >= 10:
                fmt = f"{rate:.2f}"
            else:
                fmt = f"{rate:.4f}".rstrip("0").rstrip(".")
            results[currency] = {
                "rate": rate,
                "fmt": fmt,
                "icon": icons[currency],
                "symbol": symbols[currency],
                "change": change,
                "as_of": latest["date"],
                "comparison_date": previous["date"],
            }
        return results
    except Exception as exc:
        print(f"    ⚠️ FX daily history unavailable: {exc}")
        return {}

# ─────────────────────────────────────────────────────────────
# SVG DONUT CHART
# ─────────────────────────────────────────────────────────────

ALLOCATION_PALETTES = [
    ("#F5FF5A", "#8CFF00"),  # graphene · charged lime
    ("#63FF9B", "#00E86F"),  # uranium · battery green
    ("#FFE66B", "#FFB000"),  # gold · charge amber
    ("#79F7FF", "#3D8BFF"),  # silver · electric cyan
    ("#FF875F", "#FF315D"),  # copper · warning charge
    ("#C57CFF", "#6E52FF"),  # molybdenum · ultraviolet
    ("#33FFF3", "#00B9FF"),  # hydro · ion blue
    ("#FF69F5", "#755CFF"),
    ("#F8FF7A", "#FF6B8C"),
]


def build_donut(allocations):
    """Build a scalable, luminous SVG from Google Sheet allocation percentages."""
    cx = cy = 160
    radius = 108
    stroke_width = 52
    circumference = 2 * math.pi * radius
    total = sum(v for _, v, _ in allocations)
    if total == 0:
        return ""

    gradients = []
    glows = []
    slices = []
    glosses = []
    offset = 0.0
    gap = 3.0
    description = []

    for i, (label, val, _) in enumerate(allocations):
        start, end = ALLOCATION_PALETTES[i % len(ALLOCATION_PALETTES)]
        gradient_id = f"allocation-gradient-{i}"
        gradients.append(
            f'<linearGradient id="{gradient_id}" x1="0%" y1="0%" x2="100%" y2="100%">'
            f'<stop offset="0%" stop-color="{start}"/>'
            f'<stop offset="100%" stop-color="{end}"/>'
            f'</linearGradient>'
        )
        pct = val / total
        dash = pct * circumference
        visible_dash = max(dash - gap, 0)
        geometry = (
            f'r="{radius}" cx="{cx}" cy="{cy}" fill="none" '
            f'stroke="url(#{gradient_id})" stroke-width="{stroke_width}" '
            f'stroke-dasharray="{visible_dash:.2f} {circumference:.2f}" '
            f'stroke-dashoffset="{-offset:.2f}" transform="rotate(-90 {cx} {cy})"'
        )
        glows.append(f'<circle class="allocation-glow" {geometry}/>' )
        slices.append(
            f'<circle class="allocation-slice" data-sector="{escape(label, quote=True)}" '
            f'data-percent="{val:.2f}" data-display-percent="{val:.1f}%" '
            f'tabindex="0" role="button" aria-label="{escape(label, quote=True)} {val:.1f}%" {geometry}/>'
        )
        gloss_geometry = geometry.replace(
            f'stroke="url(#{gradient_id})"',
            'stroke="url(#allocation-gloss)"',
        )
        glosses.append(f'<circle class="allocation-gloss" {gloss_geometry}/>')
        description.append(f"{label} {val:.1f}%")
        offset += dash

    return (
        '<svg class="pie-chart allocation-donut" viewBox="0 0 320 320" role="img" '
        'aria-labelledby="allocation-chart-title allocation-chart-desc" '
        'data-allocation-source="google-sheet">'
        '<title id="allocation-chart-title">Portfolio allocation from Google Sheet</title>'
        f'<desc id="allocation-chart-desc">{escape(", ".join(description))}</desc>'
        '<defs>'
        + "".join(gradients)
        + '<radialGradient id="allocation-gloss" cx="24%" cy="18%" r="84%">'
          '<stop offset="0%" stop-color="#ffffff" stop-opacity=".62"/>'
          '<stop offset="38%" stop-color="#ffffff" stop-opacity=".18"/>'
          '<stop offset="72%" stop-color="#ffffff" stop-opacity="0"/>'
          '</radialGradient>'
        + '<radialGradient id="allocation-core" cx="44%" cy="38%" r="75%">'
          '<stop offset="0%" stop-color="#191921"/>'
          '<stop offset="72%" stop-color="#0b0b10"/>'
          '<stop offset="100%" stop-color="#060608"/>'
          '</radialGradient>'
          '<filter id="allocation-bloom" x="-60%" y="-60%" width="220%" height="220%">'
          '<feGaussianBlur stdDeviation="6"/>'
          '</filter>'
          '</defs>'
        f'<circle class="allocation-aura" cx="{cx}" cy="{cy}" r="126"/>'
        f'<circle class="allocation-track" cx="{cx}" cy="{cy}" r="{radius}"/>'
        f'<g filter="url(#allocation-bloom)">{"".join(glows)}</g>'
        + "".join(slices)
        + f'<g class="allocation-gloss-layer">{"".join(glosses)}</g>'
        + f'<circle class="allocation-core" cx="{cx}" cy="{cy}" r="72"/>'
          '<text class="allocation-core-kicker" data-allocation-default="PORTFOLIO" x="160" y="151" text-anchor="middle">PORTFOLIO</text>'
          '<text class="allocation-core-label" data-allocation-default="LIVE SHEET" x="160" y="177" text-anchor="middle">LIVE SHEET</text>'
          '</svg>'
    )


def build_legend(allocations, total_val=None):
    """Render the percentages exactly as supplied by the Google Sheet."""
    items = []
    for i, (label, val, _) in enumerate(allocations):
        start, end = ALLOCATION_PALETTES[i % len(ALLOCATION_PALETTES)]
        safe_label = escape(label, quote=True)
        items.append(
            f'<div class="legend-item" data-allocation-sector="{safe_label}" data-allocation-pct="{val:.2f}" '
            f'data-display-percent="{val:.1f}%" tabindex="0" role="button" aria-label="Show {safe_label} {val:.1f}%">'
            f'<span class="legend-dot" style="--swatch-start:{start};--swatch-end:{end}"></span>'
            f'<span class="legend-name">{safe_label}</span>'
            f'<span class="legend-pct">{val:.1f}%</span></div>'
        )
    return "\n".join(items)


def build_sheet_allocation_component(gs_meta):
    """Build the allocation component exclusively from the Sheet's % of Fund data."""
    allocations = (gs_meta or {}).get("sector_allocations_pct") or []
    if not allocations:
        return (
            '<div class="allocation-unavailable">Allocation awaiting Google Sheet sync.</div>',
            "",
            '<div class="allocation-source allocation-source--offline">Google Sheet allocation unavailable</div>',
        )

    alloc_list = [(label, float(percent), "") for label, percent in allocations]
    source = escape((gs_meta or {}).get("allocation_source") or "Google Sheet · % of Fund")
    fetched_at = (gs_meta or {}).get("allocation_fetched_at_utc")
    fetched_label = ""
    if fetched_at:
        try:
            fetched_dt = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00")).astimezone(timezone.utc)
            fetched_label = f" · verified {fetched_dt.strftime('%b %-d %H:%M UTC')}"
        except (TypeError, ValueError):
            fetched_label = ""
    return (
        build_donut(alloc_list),
        build_legend(alloc_list),
        f'<div class="allocation-source"><span aria-hidden="true"></span>{source}{escape(fetched_label)}</div>',
    )


def build_kraken_weighting_component(kraken_meta):
    """Render Kraken position weights from the live Sheet % of Fund column."""
    weights = (kraken_meta or {}).get("position_weights_pct") or []
    total = float((kraken_meta or {}).get("position_weight_total_pct") or 0)
    if not weights or not 99.5 <= total <= 100.5:
        return '<div class="allocation-unavailable">Crypto weighting awaiting Kraken Sheet sync.</div>'

    allocations = [(symbol, float(percent), "") for symbol, percent in weights]
    top_symbol, top_weight, _ = allocations[0]
    donut = build_donut(allocations)
    for old, new in (
        ('allocation-gradient-', 'crypto-weight-gradient-'),
        ('allocation-chart-title', 'crypto-weight-chart-title'),
        ('allocation-chart-desc', 'crypto-weight-chart-desc'),
        ('allocation-gloss', 'crypto-weight-gloss'),
        ('allocation-core', 'crypto-weight-core'),
        ('allocation-bloom', 'crypto-weight-bloom'),
    ):
        donut = donut.replace(old, new)
    # Restore shared CSS classes changed by the ID namespacing above.
    donut = donut.replace('class="crypto-weight-gloss-layer"', 'class="allocation-gloss-layer"')
    donut = donut.replace('class="crypto-weight-gloss"', 'class="allocation-gloss"')
    donut = donut.replace('class="crypto-weight-core"', 'class="allocation-core"')
    donut = donut.replace('class="crypto-weight-core-kicker"', 'class="allocation-core-kicker"')
    donut = donut.replace('class="crypto-weight-core-label"', 'class="allocation-core-label"')
    donut = donut.replace('>PORTFOLIO</text>', f'>{escape(top_symbol)}</text>')
    donut = donut.replace('data-allocation-default="PORTFOLIO"', f'data-allocation-default="{escape(top_symbol, quote=True)}"')
    donut = donut.replace('>LIVE SHEET</text>', f'>{top_weight:.1f}% WEIGHT</text>')
    donut = donut.replace('data-allocation-default="LIVE SHEET"', f'data-allocation-default="{top_weight:.1f}% WEIGHT"')
    donut = donut.replace('Portfolio allocation from Google Sheet', 'Kraken crypto position weighting from Google Sheet')

    return (
        '<div class="allocation-section crypto-weighting" id="crypto-position-weighting">'
        + donut
        + '<div class="allocation-copy"><div class="allocation-kicker">Crypto Position Weighting</div>'
          '<div class="allocation-legend">'
        + build_legend(allocations)
        + '</div><div class="allocation-source"><span aria-hidden="true"></span>'
          "What's Kraken 2025 · % of Fund · live source of truth</div></div></div>"
    )

# ─────────────────────────────────────────────────────────────
# HTML GENERATION
# ─────────────────────────────────────────────────────────────

SIGNAL_BOLT_SVG = (
    '<svg class="signal-bolt-icon" viewBox="45 38 200 264" aria-hidden="true" focusable="false">'
    '<path fill="currentColor" d="M219 44Q217 43 215 44L51 180Q49 183 51 185Q53 187 56 187L130 186Q132 186 132 188L72 289Q70 293 73 295Q76 297 83 291L239 155Q241 153 239 149Q238 147 236 147L166 148Q162 148 160 146L219 51Q222 46 219 44Z"/>'
    '</svg>'
)

SIGNAL_MAP_SVG = (
    '<svg class="signal-map-icon" viewBox=".85 .85 22.3 22.3" aria-hidden="true" focusable="false">'
    '<circle class="signal-map-ocean" cx="12" cy="12" r="10.25"/>'
    '<g class="signal-map-land">'
    '<path d="M3.08 8.67 4.2 6.43l1.7-1.67 2.29-1.34 2.03-.68 1.02.42-.43.88-1.61.44-.56.9-1.02.18-.42 1.18-1.12.16-.35 1.2.7 1.14 1.47.49.63.9-.16 1.14-1.02.66-.34 1.14-1.1-.04-.55-1.02-1.28-.5-.7-1.45-1.05-.81-.49-1.07Z"/>'
    '<path d="m9.12 13.04 1.05-.52 1.39.33.91 1.06-.17 1.36-.78 1.15-.22 1.6-.83 1.13-.31 1.7-.67.69-.73-1.43-.54-1.78-.1-1.47-.67-1.18.58-1.08.2-.86Z"/>'
    '<path d="m12.45 2.06 1.29-.23 1.06.38-.24.73-1.23.41-.88-.38Z"/>'
    '<path d="m13.42 5.04 1.08-.83 2.25-.47 2.03.75 1.39 1.23.65 1.17-.63.74-1.46-.27-.83.48-1.18-.53-.93.5-1.05-.31-.86-.98-.98-.17-.43-.65Z"/>'
    '<path d="m14.26 8.23 1.18-.39 1.24.44.82 1.08-.13 1.56-.72 1.14-.36 1.88-.98 1.77-.9.65-.7-1.03-.23-1.66-.78-1.22.25-1.54-.37-1.2.41-1.04Z"/>'
    '<path d="m17.57 16.51 1.24-.55 1.28.28.76.82-.24 1.12-1.12.64-1.3-.17-.75-.83Z"/>'
    '</g>'
    '<circle class="signal-map-rim" cx="12" cy="12" r="10.25"/>'
    '</svg>'
)


def meditation_fallback_values(item):
    """Return escaped build-time card content for no-JS rendering."""
    if item.get("excerptType") == "direct_quote":
        provenance = f'quoted in Will Durant, {item["work"]}'
        if item.get("attributionQualifier"):
            provenance += f' · {item["attributionQualifier"]}'
    elif item.get("excerptType") == "book_excerpt" and item.get("subject"):
        provenance = f'on {item["subject"]} · Book excerpt'
    elif item.get("excerptType") == "quotation":
        provenance = "Sourced quote"
    else:
        provenance = "Original excerpt" if item["kind"] == "excerpt" else "Editorial reflection"
    return (
        escape(item["work"]),
        escape(f'{item["author"]} · {item["section"]} · {provenance}'),
        escape(item["text"]),
    )


def quote_entries_from_js(source):
    """Parse the small legacy quote literal into build-time quote records."""
    entries = re.findall(r'\{text:"(.*?)", author:"(.*?)"\}', source)
    if not entries or any(not text.strip() or not author.strip() for text, author in entries):
        raise ValueError("quote corpus contains an empty or unreadable quote slot")
    return [{"text": text, "author": author} for text, author in entries]


def daily_quote_pool():
    """Short sourced quotations from the reviewed corpus, in a stable shuffled order."""
    pool = [item for item in MEDITATION_CORPUS["entries"] if item.get("curatedQuote") and len(item["text"]) <= 200]
    if len(pool) < 100:
        raise ValueError("quote corpus is unexpectedly small")
    return sorted(pool, key=lambda item: hashlib.sha256(item["id"].encode("utf-8")).hexdigest())


def daily_quotes_for_edition(edition, exclude_id=None, count=2):
    """Pick two distinct quotes per Bangkok edition; walks the whole pool before repeating."""
    pool = [item for item in daily_quote_pool() if item["id"] != exclude_id]
    day_index = (date.fromisoformat(edition) - date(2026, 1, 1)).days
    start = (day_index * (count + 1)) % len(pool)
    picks = []
    offset = 0
    while len(picks) < count and offset < len(pool):
        item = pool[(start + offset) % len(pool)]
        offset += 1
        if any(item["author"] == p["author"] for p in picks):
            continue
        picks.append(item)
    if len(picks) != count or not all(p["text"].strip() and p["author"].strip() for p in picks):
        raise ValueError("daily quote build guard rejected an empty rendered slot")
    return [{"text": p["text"], "author": p["author"], "category": p.get("category") or "Philosophy",
             "work": p.get("work", ""), "id": p["id"]} for p in picks]


def daily_quote_for_edition(edition):
    """Backward-compatible single-quote accessor (first of the day's pair)."""
    first = daily_quotes_for_edition(edition)[0]
    return first["category"], first


def render_html(weather, bangkok_news, zh_news, portfolio_data, catalysts,
                commodities, crypto, fx, zodiac, thai_word, motivation, rec_movie=None, rec_book=None, fx_rates=None, holdings_source=None, gs_meta=None, spanish_word=None, poly_html="", alpaca_html="", fed_signal=None, economies=None, suggested_tweet=None, market_futures=None, market_indices=None, google_tasks=None, market_signals=None):

    now       = datetime.now(timezone.utc).astimezone(BKK_TZ)
    date_str  = now.strftime("%A, %B %-d, %Y")
    gen_time  = now.strftime("%H:%M ICT")
    daily_edition = daily_signal_edition(now)
    _root = Path(__file__).resolve().parent
    daily_meditation = select_for_edition(
        _root / "data" / "meditations.json",
        _root / "data" / "meditation-history.json",
        _root / "data" / "meditation-prior-seen.json",
        daily_edition,
        record=os.environ.get("SIGNAL_RECORD_DAILY_EDITION") == "1",
    )
    daily_meditation_js = json.dumps(daily_meditation, ensure_ascii=False, separators=(",", ":"))
    # Render the selected edition into the document itself. JavaScript enhances
    # this content, but a delayed or failed bundle must never leave the card blank.
    daily_meditation_title, daily_meditation_meta, daily_meditation_text = meditation_fallback_values(daily_meditation)
    daily_quotes = daily_quotes_for_edition(daily_edition, exclude_id=daily_meditation.get("id"))
    daily_quotes_js = json.dumps(daily_quotes, ensure_ascii=False, separators=(",", ":"))
    daily_quote_js = json.dumps(daily_quotes[0], ensure_ascii=False, separators=(",", ":"))
    daily_quote_type = daily_quotes[0]["category"]
    daily_quote_slots = []
    for _n, _q in enumerate(daily_quotes):
        _sfx = "" if _n == 0 else str(_n + 1)
        _type, _text, _auth = escape(_q["category"]), escape(f'“{_q["text"]}”'), escape(f'— {_q["author"]}')
        if not all(v.strip() for v in (_type, _text, _auth)):
            raise ValueError("daily quote build guard rejected an empty rendered slot")
        _trigger_id = "quote-share-trigger" if _n == 0 else f"quote-share-trigger-{_n + 1}"
        daily_quote_slots.append(
            f'<div class="quote daily-quote-item" data-quote-id="{escape(_q["id"])}"><div class="quote-share-row"><div class="quote-share-copy">'
            f'<div class="quote-type" id="qt{_sfx}-type">{_type}</div>'
            f'<div class="quote-text" id="qt{_sfx}-text">{_text}</div><div class="quote-author" id="qt{_sfx}-auth">{_auth}</div></div>'
            f'<button class="quote-share-trigger" id="{_trigger_id}" data-share-kind="quote" type="button" aria-label="Share this quote to X" title="Share this quote to X"><img src="/quote-studio/bolt.svg" alt=""></button></div></div>'
        )
    daily_quotes_html = "\n        ".join(daily_quote_slots)
    week_start = now - timedelta(days=now.weekday())
    weekly_edition = f"{week_start.isocalendar().year}-W{week_start.isocalendar().week:02d}"
    weekly_updated_label = week_start.strftime("%b %-d")

    # ── Next market holidays ──
    from datetime import date as _date
    _today = now.date()

    def countdown_label(target_date, past_label="since"):
        days = (target_date - _today).days
        if days > 1:
            return f"{days} days"
        if days == 1:
            return "1 day"
        if days == 0:
            return "Today"
        return f"{abs(days)} days {past_label}"

    # ── Personal countdowns ──
    trip_date = _date(2026, 9, 29)
    latam_date = _date(2027, 8, 20)
    edc_thailand_date = _date(2027, 12, 17)  # EDC Thailand 2027, Phuket, Dec 17–19 (confirmed)
    wonderfruit_date = _date(2027, 12, 9)  # 2027 edition; dates TBC (2026 ran Dec 3–7)
    mastermind_retreat_date = _date(2027, 1, 19)
    trip_countdown_text = countdown_label(trip_date, "since departure")
    latam_countdown_text = countdown_label(latam_date, "since departure")
    edc_countdown_text = countdown_label(edc_thailand_date, "since EDC")
    wonderfruit_countdown_text = countdown_label(wonderfruit_date, "since Wonderfruit")
    retreat_countdown_text = countdown_label(mastermind_retreat_date, "since kickoff")
    _nyse = [(_date(2026,4,3),"Good Friday"),(_date(2026,5,25),"Memorial Day"),(_date(2026,6,19),"Juneteenth"),(_date(2026,7,3),"Independence Day"),(_date(2026,9,7),"Labor Day"),(_date(2026,11,26),"Thanksgiving"),(_date(2026,12,25),"Christmas")]
    _tsx = [(_date(2026,4,3),"Good Friday"),(_date(2026,5,18),"Victoria Day"),(_date(2026,7,1),"Canada Day"),(_date(2026,8,3),"Civic Holiday"),(_date(2026,9,7),"Labour Day"),(_date(2026,10,12),"Thanksgiving"),(_date(2026,12,25),"Christmas"),(_date(2026,12,28),"Boxing Day")]
    next_nyse_str = next((f"{n} · {d.strftime('%b %d')}" for d, n in _nyse if d > _today), "None scheduled")
    next_tsx_str = next((f"{n} · {d.strftime('%b %d')}" for d, n in _tsx if d > _today), "None scheduled")

    # ── Portfolio calculations ──
    total_usd   = 0
    sector_totals = {}
    port_sorted = []

    for h in (holdings_source or HOLDINGS):
        ticker = h["ticker"]
        pdata  = portfolio_data.get(ticker, {})
        price  = pdata.get("price")
        value  = pdata.get("value")
        change = pdata.get("change")
        is_fallback = pdata.get("fallback", False)
        port_sorted.append((ticker, h, price, value, change, is_fallback))

    port_sorted.sort(key=lambda x: (x[3] or 0), reverse=True)

    for ticker, h, price, value, change, is_fallback in port_sorted:
        if value:
            total_usd += value
            sector = SECTORS.get(ticker, "Other")
            sector_totals[sector] = sector_totals.get(sector, 0) + value

    total_cad  = total_usd * fx["usdcad"]
    roi_pct    = ((total_cad - PORT_BASIS_CAD) / PORT_BASIS_CAD * 100) if PORT_BASIS_CAD else 0

    # Override with sheet totals if available (source of truth)
    _meta = gs_meta or {}
    if _meta.get("total_cad"):
        total_cad = _meta["total_cad"]
    if _meta.get("total_usd"):
        total_usd = _meta["total_usd"]
    # Sheet col M/TOTAL is gross allocation/exposure (sum of
    # position weights), not investment return. Preserve it only as exposure.
    exposure_pct = None
    if _meta.get("roi_pct_str"):
        try:
            exposure_pct = float(_meta["roi_pct_str"].replace("%", "").strip())
        except (TypeError, ValueError):
            pass
    port_ath = _meta.get("ath") or PORT_ATH
    port_roi_abs = _meta.get("roi_abs") or PORT_ROI_ABS
    port_basis_cad = (total_cad - port_roi_abs) if _meta.get("roi_abs") else PORT_BASIS_CAD
    # Current open-position return, not inception or cash-flow-adjusted return.
    roi_pct = (port_roi_abs / port_basis_cad * 100) if port_basis_cad else 0
    off_ath_pct = ((total_cad / port_ath) - 1) * 100 if port_ath else 0
    ath_gap_cad = total_cad - port_ath if port_ath else 0
    # Jan-1 NAV and a complete external-flow ledger do not yet exist.
    ytd_display = "—"

    # Build holdings rows HTML
    rows_html = ""
    for ticker, h, price, value, change, is_fallback in port_sorted:
        display = h.get("display", ticker.split(".")[0])
        name    = h["name"]
        shares  = h["shares"]
        chg_html    = fmt_pct(change)
        fallback_note = '<span class="fallback-badge">est</span>' if is_fallback else ""
        price_str   = (fmt_price(price, 2) + fallback_note) if price and price >= 0.01 else \
                      ((fmt_price(price, 4) + fallback_note) if price else "—")
        value_str   = f"${value:,.0f}" if value else "—"
        rows_html += f"""
          <tr>
            <td class="ticker chart-ticker" data-chart-symbol="{ticker}" data-chart-name="{escape(name, quote=True)}" tabindex="0" role="button" aria-label="Open {escape(display, quote=True)} price chart">{display}</td>
            <td style="color:var(--dim);font-size:.8em">{name}</td>
            <td style="text-align:right">{int(shares):,}</td>
            <td style="text-align:right">{price_str}</td>
            <td style="text-align:right">{chg_html}</td>
            <td style="text-align:right;font-weight:600">{value_str}</td>
          </tr>"""

    # ── Allocation chart: fail closed to the Google Sheet source of truth ──
    donut_svg, legend_html, allocation_source_html = build_sheet_allocation_component(_meta)

    # ── Top 5 by value; covered-call rows are exposure overlays, not holdings ──
    top5 = [t for t, holding, *_ in port_sorted if not holding.get("covered_call")][:5]

    # ── Catalysts HTML (top 5, latest verified item within 14 days) ──
    # If ALL 5 have no news → one collapsed line. Otherwise show per-ticker lines.
    fresh_cats  = [(t, catalysts.get(t)) for t in top5 if catalysts.get(t) and catalysts.get(t, {}).get("fresh")]
    no_news_tks = [t for t in top5 if not (catalysts.get(t) and catalysts.get(t, {}).get("fresh"))]
    catalyst_ids = [hashlib.sha256(f"{ticker}|{cat.get('date','')}|{cat.get('source','')}|{cat.get('title','')}".encode()).hexdigest()[:16] for ticker, cat in fresh_cats]
    catalyst_fingerprint = hashlib.sha256("|".join(catalyst_ids).encode()).hexdigest()[:16]
    catalyst_ids_attr = escape(json.dumps(catalyst_ids, separators=(',', ':')), quote=True)

    cats_html = ""
    for ticker, cat in fresh_cats:
        display    = HOLDINGS_MAP.get(ticker, {}).get("display", ticker.split(".")[0])
        source_str = f' · {cat["source"]}' if cat["source"] else ""
        article_url = cat.get("url") or f"https://news.google.com/search?q={quote_plus(cat['title'])}"
        article_url = escape(article_url, quote=True)
        cats_html += f"""
            <a class="catalyst-item catalyst-link" href="{article_url}" target="_blank" rel="noopener noreferrer" aria-label="Open {escape(display, quote=True)} catalyst article">
              <span class="catalyst-ticker">{display}</span>
              <span class="catalyst-sep"> · </span>
              <span class="catalyst-badge">{cat['date']}{source_str}</span>
              <span class="catalyst-sep"> — </span>
              <span class="catalyst-headline">{cat['title']}</span>
            </a>"""

    if no_news_tks:
        no_news_displays = " · ".join(
            HOLDINGS_MAP.get(t, {}).get("display", t.split(".")[0]) for t in no_news_tks
        )
        cats_html += f"""
            <div class="catalyst-item">
              <span class="catalyst-ticker">{no_news_displays}</span>
              <span class="catalyst-sep"> — </span>
              <span class="catalyst-headline" style="color:var(--dim);font-style:italic">No verified news within 14 days.</span>
            </div>"""

    # ── Radar Moonshots HTML (3 crypto + 3 resource, live Reddit) ──
    print("  🎯 Fetching Radar Moonshots (Reddit)...")
    moonshots = fetch_radar_moonshots()

    def _radar_rows(items):
        html = ""
        for item in items:
            src      = item.get("source", "")
            src_html = f'<span class="radar-source">[{src}]</span> ' if src else ""
            html    += f'<div class="radar-item">{src_html}<span class="radar-idea">{item["title"]}</span></div>'
        return html

    radar_crypto_html   = _radar_rows(moonshots.get("crypto", []))
    radar_resource_html = _radar_rows(moonshots.get("resource", []))

    weekly = load_weekly_ideas()
    weekly_rows = ""
    for idea in weekly.get("ideas", [])[:6]:
        action = escape(str(idea.get("action", "WATCH")).upper())
        asset_type = escape(str(idea.get("type", "idea")).upper())
        symbol = escape(str(idea.get("symbol", "—")))
        name = escape(str(idea.get("name", symbol)))
        snapshot = escape(str(idea.get("snapshot", "Data unavailable")))
        thesis = escape(str(idea.get("thesis", "")))
        risk = escape(str(idea.get("risk", "")))
        trigger = escape(str(idea.get("trigger", "")))
        source_url = escape(str(idea.get("source_url", "#")), quote=True)
        weekly_rows += f"""
        <div class="weekly-idea">
          <div class="weekly-idea-top"><span class="weekly-action">{action}</span><span class="weekly-type">{asset_type}</span><a href="{source_url}" target="_blank" rel="noopener">{symbol} · {name}</a></div>
          <div class="weekly-snapshot">{snapshot}</div>
          <div class="weekly-points">
            <div class="weekly-thesis"><b>Edge</b><span>{thesis}</span></div>
            <div class="weekly-risk"><b>Risk</b><span>{risk}</span></div>
            <div class="weekly-trigger"><b>Go</b><span>{trigger}</span></div>
          </div>
        </div>"""
    weekly_presentation = weekly_scan_presentation(weekly)
    if not weekly_rows:
        weekly_rows = f'<div class="weekly-empty">{escape(weekly_presentation["empty_message"])}</div>'
    weekly_as_of_raw = str(weekly.get("as_of") or weekly.get("scan_state") or "unverified")
    weekly_as_of = escape(weekly_as_of_raw)
    weekly_updated = escape(weekly_presentation["label"])
    weekly_note = escape(str(weekly.get("portfolio_note") or "Screened against current holdings and trading accounts."))
    if weekly.get("scan_state") in {"unverified", "stale"}:
        weekly_note = ""

    # ── FX Rates HTML ──
    FX_ORDER = ["THB", "CAD", "AUD", "COP", "EUR", "RUB", "KRW", "JPY"]
    fx_rates_html = ""
    if fx_rates:
        for ccy in FX_ORDER:
            d = fx_rates.get(ccy)
            if not d:
                continue
            # Shorten large numbers for compact strip
            val = d['fmt']
            change = d.get("change")
            change_html = fmt_pct(change) if change is not None else '<span style="color:var(--dim)">—</span>'
            fx_rates_html += f"""
      <a class="fx-chip market-link" {chart_link_attrs(FX_CHART_LINKS[ccy], 'USD/' + ccy)}><div class="fx-ccy"><span class="fx-flag">{d['icon']}</span> {ccy}</div><span class="fx-rate" data-fx-rate="{ccy}">{val}</span><span class="fx-change" data-fx-chg="{ccy}">{change_html}</span></a>"""

    # ── Weather HTML ──
    import datetime as _dt
    month = _dt.datetime.utcnow().month
    def get_season(city_name, lat, month):
        if city_name == "Medellín": return "Eternal Spring"
        if city_name == "Bangkok":
            if month in (11, 12, 1, 2): return "Cool Season"
            if month in (3, 4, 5): return "Hot Season"
            return "Rainy Season"
        if lat < 0:  # Southern hemisphere
            if month in (12, 1, 2): return "Summer"
            if month in (3, 4, 5): return "Autumn"
            if month in (6, 7, 8): return "Winter"
            return "Spring"
        else:  # Northern hemisphere
            if month in (12, 1, 2): return "Winter"
            if month in (3, 4, 5): return "Spring"
            if month in (6, 7, 8): return "Summer"
            return "Autumn"

    weather_html = ""
    for w in weather:
        temp_str = f"{w['temp']:.0f}°C" if w["temp"] is not None else "—"
        high_str = f"{w['high']:.0f}°" if w.get("high") is not None else "—"
        low_str = f"{w['low']:.0f}°" if w.get("low") is not None else "—"
        season = get_season(w['name'], w.get('lat', 0), month)
        # Local time in 24h format
        import datetime as _dtmod
        local_time = _dtmod.datetime.now(_dtmod.timezone.utc) + _dtmod.timedelta(hours=w.get('tz_offset', 0))
        local_time_str = local_time.strftime("%H:%M")
        weather_html += f"""
        <div class="weather-item">
          <div class="condition live-clock" data-tz-offset="{w.get('tz_offset', 0)}" style="font-size:.7rem;margin-bottom:3px;letter-spacing:.08em;font-weight:600">{local_time_str}</div>
          <div class="city">{w['flag']} {w['name']}</div>
          <div class="temp">{temp_str}</div>
          <div class="weather-range"><span>H {high_str}</span><span>L {low_str}</span></div>
          <div class="condition">{w['condition']}</div>
          <div class="condition" style="margin-top:2px;font-style:italic">{season}</div>
          <div class="condition" style="margin-top:3px;font-size:.58rem;opacity:.7">💧 {w.get('humidity', '—') or '—'}% · AQI {w.get('aqi', '—') or '—'} ({w.get('aqi_label', '—')})</div>
        </div>"""

    # ── Wall Street futures + Fed Signal HTML ──
    fed = fed_signal or fetch_fed_signal()
    days_label = f"{fed['days_until']} day{'s' if fed['days_until'] != 1 else ''}"
    futures_data = market_futures or fetch_market_futures()
    futures_html = ""
    for symbol, meta in MARKET_FUTURES.items():
        item = futures_data.get(symbol, {})
        price = item.get("price")
        change = item.get("change")
        price_text = f"{price:,.2f}" if price is not None else "—"
        change_text = f"{change:+.2f}%" if change is not None else "—"
        change_class = "positive" if change is not None and change >= 0 else ("negative" if change is not None else "")
        quote_time = escape(str(item.get("quote_time") or ""), quote=True)
        future_label = escape(meta['label'].upper())
        quote_source = escape(str(item.get("source") or "CME/CBOT front-month future"), quote=True)
        futures_html += f"""
        <a class="market-future market-link" data-future-symbol="{symbol}" data-quote-time="{quote_time}" title="CME/CBOT front-month future · {quote_source}" {chart_link_attrs(MARKET_CHART_LINKS[symbol], meta['label'])}>
          <span>{future_label}</span>
          <b data-future-price>{price_text}</b>
          <em data-future-change class="{change_class}">{change_text}</em>
        </a>"""
    signals_data = market_signals if market_signals is not None else fetch_market_signals()
    for symbol, meta in MARKET_SIGNALS.items():
        item = signals_data.get(symbol, {})
        price = item.get("price")
        change = item.get("change")
        price_text = f"{price:,.2f}" if price is not None else "—"
        change_text = f"{change:+.2f}%" if change is not None else "—"
        change_class = "positive" if change is not None and change >= 0 else ("negative" if change is not None else "")
        quote_time = escape(str(item.get("quote_time") or ""), quote=True)
        quote_source = escape(str(item.get("source") or meta["source"]), quote=True)
        futures_html += f"""
        <a class="market-future market-signal market-link" data-signal-symbol="{symbol}" data-quote-time="{quote_time}" title="{escape(meta['label'])} · {quote_source}" {chart_link_attrs(MARKET_CHART_LINKS[symbol], meta['label'])}>
          <span>{escape(meta.get('flag', ''))}{escape(meta['label'].upper())}</span>
          <b data-market-price>{price_text}</b>
          <em data-market-change class="{change_class}">{change_text}</em>
        </a>"""
    market_html = f"""
  <div class="card market-card">
    <div class="card-title market-title"><span class="market-title-label">🗽 Wall Street</span><b class="wall-time live-clock" data-tz="America/New_York" data-tz-offset="-4" title="New York time"></b></div>
    <div class="market-futures" aria-label="Live US index futures">{futures_html}</div>
    <div class="market-calendar">NYSE {next_nyse_str} <span>·</span> TSX {next_tsx_str}</div>
  </div>"""
    star = '<sup class="fed-star" title="FOMC decision day">*</sup>' if fed.get("meeting_day") else ""
    prev = fed.get("previous_rate")
    action = fed.get("last_action", "")
    move_cls = "up" if action.startswith("Raised") else "down" if action.startswith("Lowered") else "flat"
    arrow = {"up": "▲", "down": "▼", "flat": "■"}[move_cls]
    bps = re.search(r"([\d.]+) percentage", action)
    bps_txt = f"{'+' if move_cls == 'up' else '−'}{round(float(bps.group(1)) * 100)}bp" if bps else "Held"
    rate_em = (f'<em class="fed-move fed-move-{move_cls}">{arrow} {bps_txt}<br>from {prev}</em>' if prev and move_cls != "flat"
               else f'<em class="fed-move fed-move-flat">{arrow} unchanged</em>' if prev else "")
    if fed.get("stale"):
        rate_em += '<em class="fed-stale">⚠ stale: latest decision unread</em>'
    odds = fed.get("odds") or {}
    next_month = datetime.fromisoformat(fed["next_meeting_date"]).strftime("%b")
    if odds:
        ranked = sorted((("Hike", odds.get("hike", 0)), ("Hold", odds.get("hold", 0)), ("Cut", odds.get("cut", 0))), key=lambda x: -x[1])
        top_label, top_pct = ranked[0]
        odds_cells = "".join(f'<i class="fed-odds-{k.lower()}">{k} {v}%</i>' for k, v in ranked[:2])
        odds_html = f'<div class="fed-stat fed-prob"><span>Market odds · {next_month}</span><b>{odds_cells}</b><em><a href="{escape(odds["source"], quote=True)}" target="_blank" rel="noopener">Polymarket ↗</a></em></div>'
        summary_odds = f'<span class="fed-summary-sentiment fed-odds-{top_label.lower()}">{top_label} {top_pct}%</span>'
    else:
        odds_html = f'<div class="fed-stat fed-prob"><span>Market odds · {next_month}</span><b><i>—</i></b><em>unavailable</em></div>'
        summary_odds = ""
    summary_move = f'<span class="fed-summary-move fed-move-{move_cls}" title="from {prev}">{arrow} {bps_txt}</span>' if fed.get("meeting_day") and prev and move_cls != "flat" else ""
    commentary = fed.get("commentary") or {}
    voice_html = ""
    if commentary.get("meeting_date") == fed.get("last_meeting_date") and (commentary.get("quotes") or commentary.get("dots")):
        quotes = "".join(f"<li>“{escape(q)}”</li>" for q in commentary.get("quotes", []))
        dots = commentary.get("dots")
        dots_html = (f'<p class="fed-dots">Dot plot: median {escape(dots["year"])} year-end rate <b>{escape(dots["median"])}%</b>'
                     f' vs {escape(dots["prior"])}% in the {escape(dots["prior_label"].replace(" projection", ""))} projection'
                     f' · <a href="{escape(dots["source"], quote=True)}" target="_blank" rel="noopener">SEP ↗</a></p>') if dots else ""
        src = f' · <a href="{escape(commentary["source"], quote=True)}" target="_blank" rel="noopener">transcript ↗</a>' if commentary.get("source") else ""
        tag = "* Decision day" if fed.get("meeting_day") else "Latest FOMC"
        voice_html = f"""
      <div class="fed-voice">
        <div class="fed-voice-head"><span>{tag} · {escape(fed['last_decision'])}</span><span>{escape(commentary.get('speaker', 'Fed Chair'))} on the rate cycle{src}</span></div>
        <ul>{quotes}</ul>{dots_html}
      </div>"""
    fed_html = f"""
  <details class="card fed-card signal-accordion compact-market-accordion{' fed-meeting-day' if fed.get('meeting_day') else ''}" id="fed-signal-card">
    <summary>
      <div class="fed-title card-title"><span class="compact-peer-icon">🏛️</span> <span class="compact-peer-label">Fed Signal</span></div>
      <span class="fed-summary-rate">{fed['fed_funds_rate']}{star}</span>
      {summary_move}{summary_odds}
    </summary>
    <div class="signal-accordion-body fed-compact">
      <div class="fed-stats">
        <div class="fed-stat"><span>Rate</span><b class="fed-rate">{fed['fed_funds_rate']}{star}</b>{rate_em}</div>
        <div class="fed-stat fed-last"><span>Last meeting</span><b>{fed['last_decision']}{star}</b><em>{fed['last_action']}</em></div>
        <div class="fed-stat fed-fomc"><span>Next FOMC</span><b>{fed['next_decision']}</b><em>{days_label}</em></div>
        {odds_html}
      </div>{voice_html}
    </div>
  </details>"""
    # ── Top 5 Economies HTML: show only every two weeks on Monday ──
    eco_html = ""
    if show_biweekly_monday_section():
        eco_data = economies or fetch_top5_economies()
        iso = now.isocalendar()
        eco_edition = f"{iso.year}-W{iso.week:02d}"
        eco_rows = ""
        for e in eco_data:
            yoy = e.get('gdp_yoy', '—')
            yoy_color = "var(--green)" if yoy.startswith("+") and yoy != "+0.0%" else ("var(--red)" if yoy.startswith("-") else "var(--dim)")
            eco_rows += f"""
      <tr>
        <td><span class="eco-flag">{e['flag']}</span></td>
        <td class="eco-country">{e['country']}</td>
        <td class="eco-gdp">{e['gdp']}</td>
        <td style="text-align:right;font-size:.72rem;color:{yoy_color}">{yoy}</td>
        <td style="text-align:right;font-size:.72rem;color:var(--dim)">{e['per_capita']}</td>
        <td class="eco-infl" style="text-align:right;color:var(--dim)">{e['inflation']}</td>
      </tr>"""
        eco_html = f"""
  <details class="card signal-accordion" id="economies-card" data-edition="{eco_edition}" open>
    <summary><span class="card-title"><span class="compact-peer-icon">🌍</span> <span class="compact-peer-label">Top 5 Economies · Biweekly Monday</span></span><span class="accordion-score">New edition</span></summary>
    <div class="signal-accordion-body"><table class="eco-table">
      <thead>
        <tr>
          <th colspan="2">Country</th>
          <th>GDP Nom.</th>
          <th style="text-align:right">YoY</th>
          <th style="text-align:right">Per Capita</th>
          <th style="text-align:right">Inflation</th>
        </tr>
      </thead>
      <tbody>{eco_rows}</tbody>
    </table>
    <div style="font-size:.58rem;color:var(--mute);margin-top:8px;text-align:right">IMF 2024 nom. · GDP YoY: Q4 2025 · Shows every two weeks on Monday</div>
    </div>
  </details>"""

    # ── Thailand expat news HTML (ZeroHedge card format) ──
    bkk_html = render_thai_news_cards(bangkok_news[:3])

    # ── ZeroHedge HTML ──
    zh_html = render_zerohedge_cards(zh_news[:3])

    # ── Commodities HTML ──
    comm_html = ""
    for sym, c in commodities.items():
        price_str = fmt_price(c["price"]) if c["price"] else "—"
        chg_html  = fmt_pct(c["change"]) if c["change"] is not None else '<span style="color:var(--dim)">—</span>'
        title_attr = ' title="Front-month NY Harbor ULSD futures × 42 gallons"' if sym == "DIESEL" else ""
        comm_html += f"""
        <a class="commodity-item market-link" data-commodity="{sym}"{title_attr} {chart_link_attrs(COMMODITY_CHART_LINKS[sym], c['name'])}>
          <div class="commodity-name {c['cls']}">{c['name']}</div>
          <div class="commodity-price"><span class="commodity-price-value" data-comm-price="{sym}">{price_str}</span><span class="commodity-unit">{c['unit']}</span></div>
          <div class="commodity-change" data-comm-chg="{sym}">{chg_html}</div>
        </a>"""

    # ── Crypto HTML ──
    crypto_colors = {"BTC": "#f7931a","ETH": "#627eea","SOL": "#9945ff","SUI": "#6fd7ff",
                     "ADA": "#2a6df4","TON": "#0098ea","NIGHT": "#7868ff","ZEC": "#f4b728"}
    crypto_html = ""
    crypto_order = sorted(crypto, key=lambda coin: crypto.get(coin, {}).get("market_cap") or 0, reverse=True)
    for coin in crypto_order:
        c     = crypto.get(coin, {})
        price = c.get("price")
        chg   = c.get("change")
        price_str = fmt_price(price) if price else "—"
        chg_html  = fmt_pct(chg) if chg is not None else '<span style="color:var(--dim)">—</span>'
        color     = crypto_colors.get(coin, "#e0dde8")
        crypto_html += f"""
        <a class="crypto-item market-link" data-coin="{coin}" {chart_link_attrs(CRYPTO_CHART_LINKS[coin], coin)}>
          <div class="crypto-symbol" style="color:{color}">{coin}</div>
          <div class="crypto-price" data-crypto-price="{coin}">{price_str}</div>
          <div class="crypto-change" data-crypto-chg="{coin}">{chg_html}</div>
        </a>"""

    latest_content = fetch_latest_novaire_content()
    instagram = latest_content["instagram"]
    tsr = latest_content["second_renaissance"]
    personal = latest_content["j_novaire"]
    def compact_count(value):
        if value is None:
            return "—"
        if value >= 1_000_000:
            return f"{value / 1_000_000:.1f}M"
        if value >= 1_000:
            return f"{value / 1_000:.1f}K"
        return f"{value:,}"

    def social_item(kicker, item, action, extra_metric="", status="", verified_at="", hide_positive_metrics_status=False):
        if not item:
            item = {"title": status or "No public upload", "url": "#", "views": None, "likes": None}
        views = item.get("views")
        likes = item.get("likes")
        is_top = likes is not None and likes == top_likes and len(measurable) > 1
        top_badge = '<span class="metric-winner">Top engagement</span>' if is_top else ""
        visible_metrics = []
        if extra_metric:
            visible_metrics.append(extra_metric)
        if views is not None:
            visible_metrics.append(f'<span><b>{compact_count(views)}</b> views</span>')
        if likes is not None:
            visible_metrics.append(f'<span><b>{compact_count(likes)}</b> likes</span>')
        verified = item.get("metrics_checked_at") or item.get("metrics_verified_at") or item.get("verified_at") or verified_at or ""
        metrics_status = status or item.get("metrics_status") or ""
        discovery_status = item.get("discovery_status") or ""
        if hide_positive_metrics_status and metrics_status == "public metrics available":
            metrics_status = ""
        verified_label = f"verified on {verified[:10]}" if hide_positive_metrics_status and verified else (f"metrics checked {verified[:10]}" if verified else "")
        provenance = " · ".join(part for part in (
            metrics_status, discovery_status, verified_label
        ) if part)
        if provenance:
            visible_metrics.append(f'<span>{escape(provenance)}</span>')
        link = (f'<a href="{escape(item["url"], quote=True)}" target="_blank" rel="noopener">{action} →</a>'
                if item.get("url") != "#" else '<span class="latest-novaire-unavailable">Unavailable</span>')
        return f'''<details class="latest-novaire-item">
          <summary>
            <span class="latest-novaire-copy">
              <span class="latest-novaire-kicker">{kicker}</span>
              <strong>{escape(item["title"])}</strong>
            </span>
            <span class="latest-novaire-chevron" aria-hidden="true"></span>
          </summary>
          <div class="latest-novaire-detail">
            <div class="latest-novaire-metrics">{"".join(visible_metrics)}{top_badge}</div>
            {link}
          </div>
        </details>'''

    # Video cards archive 30 days after publication so newer uploads surface;
    # the Novaire Ink essay is exempt (infrequent posting).
    social_slots = [
        ("INSTAGRAM · PERSONAL LATEST VIDEO", instagram, "Open Instagram", {"hide_positive_metrics_status": True}),
        ("SECOND RENAISSANCE · LATEST VIDEO", tsr.get("video"), "Watch video", {"verified_at": tsr.get("verified_at", "")}),
        ("SECOND RENAISSANCE · LATEST SHORT", tsr.get("short"), "Watch Short", {"status": tsr.get("short_status", ""), "verified_at": tsr.get("verified_at", "")}),
        ("J.NOVAIRE · LATEST VIDEO", personal.get("video"), "Watch video", {"verified_at": personal.get("verified_at", "")}),
        ("J.NOVAIRE · LATEST SHORT", personal.get("short"), "Watch Short", {"status": personal.get("short_status", ""), "verified_at": personal.get("verified_at", "")}),
    ]
    active_slots = [slot for slot in social_slots if not social_video_archived(slot[1])]
    measurable = [slot[1].get("likes") for slot in active_slots if slot[1] and slot[1].get("likes") is not None]
    top_likes = max(measurable) if measurable else None
    latest_social_items = "".join(
        social_item(kicker, item, action, **kwargs) for kicker, item, action, kwargs in active_slots
    )

    latest_novaire_html = f"""
  <!-- LATEST FROM NOVAIRE -->
  <details class="card signal-accordion latest-novaire-card" id="latest-novaire-card">
    <summary><span class="card-title"><span class="compact-peer-icon">✦</span> <span class="compact-peer-label">Latest from Novaire</span></span></summary>
    <div class="signal-accordion-body latest-novaire-stack">
      {latest_social_items}
      <details class="latest-novaire-item">
        <summary>
          <span class="latest-novaire-copy">
            <span class="latest-novaire-kicker">READ · NOVAIRE INK</span>
            <strong>When You Don't Write, You Are Wrong</strong>
          </span>
          <span class="latest-novaire-chevron" aria-hidden="true"></span>
        </summary>
        <div class="latest-novaire-detail latest-novaire-ink-detail">
          <span>Latest essay · <b id="ink-unique-views">—</b> unique readers</span>
          <a href="https://novaireink.com/#when-you-dont-write" target="_blank" rel="noopener">Read essay →</a>
        </div>
      </details>
    </div>
  </details>"""

    # ── Google Tasks: explicit Daily list, preserving Google list order ──
    google_tasks = google_tasks or {
        "list_title": "Daily", "tasks": [], "fetched_at": None,
        "refresh_state": "unavailable",
    }
    task_titles = list(google_tasks.get("tasks") or [])[:5]
    task_rows = "".join(
        f'<li><span class="google-task-number">{index:02d}</span><span class="google-task-title">{escape(title)}</span></li>'
        for index, title in enumerate(task_titles, 1)
    )
    if not task_rows:
        empty_copy = "No incomplete tasks in Daily." if google_tasks.get("refresh_state") == "synced" else "Daily tasks unavailable."
        task_rows = f'<li class="google-task-empty">{empty_copy}</li>'
    fetched_label = "No successful sync yet"
    if google_tasks.get("fetched_at"):
        try:
            fetched_at = datetime.fromisoformat(str(google_tasks["fetched_at"]).replace("Z", "+00:00")).astimezone(BKK_TZ)
            fetched_label = f'Last synced {fetched_at.strftime("%b %-d, %H:%M BKK")}'
        except (TypeError, ValueError):
            fetched_label = "Last sync time unavailable"
    if google_tasks.get("refresh_state") == "cached":
        fetched_label = f"Refresh unavailable · {fetched_label.lower()}"
    elif google_tasks.get("refresh_state") == "unavailable":
        fetched_label = "Refresh unavailable · no successful sync"
    google_tasks_html = f"""
  <!-- GOOGLE TASKS · EXPLICIT DAILY LIST ONLY -->
  <details class="card signal-accordion google-tasks-card" id="google-daily-tasks-card" data-task-list="Daily" data-task-refresh="{escape(str(google_tasks.get('refresh_state') or 'unavailable'), quote=True)}" data-live-endpoint="/api/google-tasks" open>
    <summary><span class="card-title"><span class="compact-peer-icon">☑</span> <span class="compact-peer-label">Daily Tasks</span></span><span class="accordion-score">{len(task_titles)} incomplete</span></summary>
    <div class="signal-accordion-body" aria-live="polite">
      <ol class="google-task-list">{task_rows}</ol>
      <div class="google-task-meta"><span class="google-task-mode"><i aria-hidden="true"></i>Live on every load</span><span class="google-task-sync">Google Tasks · {escape(fetched_label)}</span></div>
    </div>
  </details>"""

    # Full HTML template
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Novaire Signal — Daily Brief</title>
  <link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>⚡</text></svg>">
  <link rel="apple-touch-icon" href="/apple-touch-icon.png">
  <link rel="manifest" href="/manifest.json">
  <meta name="theme-color" content="#0a0a0c">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
  <meta name="apple-mobile-web-app-title" content="Signal ⚡">
  <link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,300;0,400;0,500;0,600;1,300;1,400;1,500&family=Inter:wght@300;400;500;600&display=swap" rel="stylesheet">
  <link rel="stylesheet" href="/quote-studio/integrated.css">
  <link rel="stylesheet" href="/signal-customize.css?v=1">
  <style>
    :root{{
      --bg:#0a0a0c;--surface:#111116;--border:#1e1e26;--text:#f0eef8;--dim:#a8a4ba;--mute:#6e6a85;
      --gold:#b59662;--gold-dim:rgba(181,150,98,.12);--gold-mid:rgba(181,150,98,.25);
      --green:#2a9d8f;--red:#e63946;--blue:#5a7bc4;--violet:#9470c8;
      --market-label-size:.58rem;--market-label-weight:600;--market-label-line-height:1.5;
      --market-quote-size:.95rem;--market-quote-line-height:1.5;--market-change-size:.68rem;--market-change-line-height:1.5;--market-number-weight:500;
      --sans:'Inter',sans-serif;--serif:'Cormorant Garamond',serif;--r:6px;
    }}
    html{{scroll-behavior:smooth;font-size:110%}}
    body{{margin:0;font-family:var(--sans);background:var(--bg);color:var(--text);-webkit-font-smoothing:antialiased;padding:0 16px 32px;font-size:18.15px;line-height:1.5}}
    @media(min-width:900px){{body{{zoom:1.1}}}}
    .container{{max-width:720px;margin:0 auto}}

    .header-brand{{display:flex;flex-direction:column;align-items:center;text-align:center;padding:32px 0 20px}}
    {signal_brand_css()}
    @media(min-width:900px){{.header-brand .signal-brand-row,.footer .signal-brand-row{{transform:scale(.9090909);transform-origin:center top}}}}
    .section-bolt{{display:inline-block;color:var(--gold);font-family:'Segoe UI Symbol','Noto Sans Symbols 2',sans-serif;font-size:1em;line-height:1;vertical-align:-.04em}}
    @keyframes neon-flicker{{0%,100%{{opacity:1}}92%{{opacity:1}}93%{{opacity:.8}}94%{{opacity:1}}96%{{opacity:.9}}97%{{opacity:1}}}}

    .dateline{{text-align:center;padding:0 0 28px;margin-bottom:28px;border-bottom:1px solid var(--border)}}
    .dateline .date{{font-size:.7rem;letter-spacing:.2em;text-transform:uppercase;color:var(--text)}}
    .dateline .gen{{font-size:.6rem;color:var(--mute);margin-top:3px}}

    .card{{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:20px;margin-bottom:14px}}
    .card-title{{font-size:.6rem;font-weight:600;letter-spacing:.24em;text-transform:uppercase;color:var(--gold);margin-bottom:16px;display:flex;align-items:center;gap:8px}}
    .card-title::after{{content:'';flex:1;height:1px;background:linear-gradient(90deg,var(--gold-mid),transparent)}}
    .signal-accordion{{padding:0;overflow:hidden}}
    .signal-accordion>summary{{list-style:none;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:18px 20px;cursor:pointer}}
    .signal-accordion>summary::-webkit-details-marker{{display:none}}
    .signal-accordion>summary .card-title{{margin:0;flex:1}}
    .signal-accordion>summary::after{{content:'';width:10px;height:6px;flex:none;align-self:center;background:var(--gold);clip-path:polygon(0 0,50% 70%,100% 0,100% 30%,50% 100%,0 30%);transition:transform .15s;transform-origin:center}}
    .signal-accordion[open]>summary::after{{transform:rotate(180deg)}}
    .signal-accordion-body{{padding:0 20px 20px}}
    .compact-market-accordion{{padding:0}}
    .compact-market-accordion>summary{{padding:10px 16px}}
    .compact-market-accordion>.signal-accordion-body{{padding:0 16px 8px}}
    .accordion-score,.accordion-score b,.fed-summary-rate,.fed-summary-sentiment{{font-size:.68rem;line-height:1.2}}
    .accordion-score{{color:var(--dim);white-space:nowrap}}
    .accordion-score b{{color:var(--text)}}
    .catalyst-unread{{font-size:.56rem;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:#ffd06b;border:1px solid rgba(255,208,107,.42);border-radius:999px;padding:4px 8px;white-space:nowrap}}
    #catalysts-card:not([open]).has-unread .catalyst-unread{{animation:catalyst-mail 1.35s ease-in-out infinite;box-shadow:0 0 14px rgba(255,208,107,.28)}}
    @keyframes catalyst-mail{{0%,100%{{opacity:.62;transform:scale(.98)}}50%{{opacity:1;transform:scale(1.04)}}}}
    @media(prefers-reduced-motion:reduce){{
  #catalysts-card:not([open]).has-unread .catalyst-unread,
  .positive,.negative,.total-value.cad,.total-value.usd{{animation:none}}
}}
    .trading-accordion>summary{{padding-top:15px;padding-bottom:15px}}

    .trip-countdown{{padding:14px 16px}}
    .trip-row{{display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap}}
    .trip-days{{font-family:var(--serif);font-size:1.35rem;color:var(--text);line-height:1.2}}
    .trip-sub{{font-size:.65rem;color:var(--gold);letter-spacing:.08em;text-transform:uppercase}}
    .countdown-strip{{padding:13px 16px}}
    .card.daily-signal-card{{padding:0;overflow:hidden}}
    .daily-signal-card>summary{{min-height:62px;box-sizing:border-box;padding:18px 20px}}
    .daily-signal-card:not([open]){{height:62px;min-height:62px}}
    .daily-signal-card:not([open])>summary{{height:62px;min-height:62px}}

    .card.anki-quick-row{{position:relative;display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:10px 8px;box-sizing:border-box;min-height:63.8px;padding:10px 20px;border-color:rgba(181,150,98,.32);background:linear-gradient(105deg,rgba(181,150,98,.065),rgba(17,17,22,.98) 44%)}}
    .anki-identity{{display:block;color:var(--gold);font-size:.6rem;font-weight:600;letter-spacing:.24em;text-transform:uppercase;white-space:nowrap}}
    .anki-state{{min-width:0;justify-self:end;text-align:right;line-height:1.22}}
    .anki-identity strong{{font-weight:inherit}}
    .anki-identity>span{{display:inline-block;min-width:1.985em}}
    .anki-streak-status{{display:block;width:max-content;max-width:100%;margin-left:auto;font-size:.62rem;font-weight:650;letter-spacing:.035em;color:var(--gold)}}
    .anki-streak-status[data-tone="positive"]{{color:#56f2b1;animation:anki-positive-pulse 3.8s ease-in-out infinite}}
    .anki-streak-status[data-tone="warn"]{{color:#e4a24a;animation:anki-warn-pulse 3.4s ease-in-out infinite}}
    .anki-streak-status[data-tone="urgent"]{{color:#ef6b72;animation:anki-urgent-pulse 3.4s ease-in-out infinite}}
    .anki-streak-status[data-tone="neutral"]{{color:var(--dim)}}
    @keyframes anki-positive-pulse{{0%,100%{{text-shadow:0 0 4px rgba(86,242,177,.45),0 0 11px rgba(86,242,177,.20);filter:brightness(1)}}50%{{text-shadow:0 0 7px rgba(86,242,177,.92),0 0 19px rgba(86,242,177,.48),0 0 30px rgba(86,242,177,.18);filter:brightness(1.18)}}}}
    @keyframes anki-warn-pulse{{0%,100%{{opacity:.68;text-shadow:0 0 0 rgba(228,162,74,0)}}50%{{opacity:1;text-shadow:0 0 9px rgba(228,162,74,.32)}}}}
    @keyframes anki-urgent-pulse{{0%,100%{{opacity:.68;text-shadow:0 0 0 rgba(239,107,114,0)}}50%{{opacity:1;text-shadow:0 0 10px rgba(239,107,114,.38)}}}}
    .anki-meta{{display:flex;align-items:center;justify-content:flex-end;gap:5px;margin-top:3px;font-size:.45rem;letter-spacing:.045em;color:var(--mute);white-space:nowrap}}
    .anki-meta[hidden]{{display:none!important}}
    .anki-meta-sep{{opacity:.45}}
    .anki-sync-control{{display:inline;position:relative}}
    .anki-sync-control[hidden]{{display:none!important}}
    .anki-sync-control>summary{{display:inline;list-style:none;cursor:pointer;color:var(--dim);text-decoration:underline;text-decoration-color:rgba(181,150,98,.3);text-underline-offset:2px}}
    .anki-sync-control>summary::-webkit-details-marker{{display:none}}
    .anki-sync-control[open]>.anki-sync-form{{display:flex}}
    .anki-sync-form{{display:none;position:absolute;z-index:20;right:0;top:calc(100% + 8px);width:210px;box-sizing:border-box;gap:6px;padding:8px;border:1px solid var(--gold-mid);border-radius:8px;background:#0b0b0f;box-shadow:0 12px 28px rgba(0,0,0,.5)}}
    .anki-sync-form label{{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}}
    .anki-sync-form input{{min-width:0;width:100%;border:1px solid var(--border);border-radius:6px;background:var(--bg);color:var(--text);padding:6px 7px;font:inherit;font-size:.58rem}}
    .anki-sync-form button{{flex:none;border:1px solid var(--gold-mid);border-radius:6px;background:var(--gold-dim);color:var(--gold);padding:6px 8px;font:650 .46rem var(--sans);letter-spacing:.07em;text-transform:uppercase;cursor:pointer}}
    .anki-panel-link{{position:relative;display:grid;place-items:center;box-sizing:border-box;flex:none;width:60.6171875px;height:16.15767045px;border:1px solid var(--gold);border-radius:4px;padding:0;background:var(--gold);color:#0a0a0c;font-size:.39rem;line-height:1;font-weight:700;letter-spacing:.04em;text-transform:uppercase;text-decoration:none;white-space:nowrap}}
    .anki-panel-link::after{{content:"";position:absolute;left:0;top:50%;width:100%;height:44.1px;transform:translateY(-50%)}}
    .anki-panel-link:hover,.anki-panel-link:focus-visible{{background:#cfb27c;outline:1px solid #f0eef8;outline-offset:2px}}
    @media(prefers-reduced-motion:reduce){{.anki-streak-status[data-tone="positive"],.anki-streak-status[data-tone="warn"],.anki-streak-status[data-tone="urgent"]{{animation:none;opacity:1}}}}
    @media(max-width:520px){{.card.anki-quick-row{{grid-template-columns:auto minmax(0,1fr) auto;gap:7px 6px;min-height:64px;padding:9px 20px}}.anki-identity{{font-size:.6rem}}.anki-streak-status{{font-size:.54rem}}.anki-meta{{font-size:.4rem;gap:1px 4px;flex-wrap:wrap;white-space:normal}}.anki-meta>*{{white-space:nowrap}}.anki-panel-link{{width:49.0078125px;height:14.8125px;font-size:.36rem}}.anki-sync-form{{left:auto;right:-70px;width:198px}}}}

    #world-tour-card{{padding:0}}
    #world-tour-card .signal-accordion-body{{padding:0 16px 16px}}
    .countdown-strip-grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;align-items:stretch}}
    .countdown-item{{display:block;min-width:0;box-sizing:border-box;text-align:center;padding:4px 10px;border-right:1px solid var(--border);color:inherit;text-decoration:none;transition:background .18s ease,border-color .18s ease}}
    .countdown-item:hover,.countdown-item:focus-visible{{background:rgba(181,150,98,.06);outline:none}}
    .countdown-item:last-child{{border-right:none}}
    .countdown-label{{font-size:.56rem;font-weight:600;letter-spacing:.18em;text-transform:uppercase;color:var(--gold);margin-bottom:5px;white-space:nowrap}}
    .countdown-days{{font-family:var(--serif);font-size:1.18rem;color:var(--text);line-height:1.15}}
    .countdown-date{{font-size:.58rem;color:var(--dim);letter-spacing:.08em;text-transform:uppercase;margin-top:4px}}
    @media(max-width:620px){{#world-tour-card .signal-accordion-body{{padding:0 8px 12px}}.countdown-strip-grid{{grid-template-columns:repeat(2,minmax(0,1fr));gap:0}}.countdown-item{{display:flex;flex-direction:column;align-items:center;justify-content:flex-start;border-right:1px solid var(--border);border-bottom:none;padding:4px 5px 6px}}.countdown-item:last-child{{border-right:none;border-bottom:none;padding-bottom:6px}}.countdown-item:nth-child(2n){{border-right:none}}.countdown-item:nth-child(-n+2){{border-bottom:1px solid var(--border);padding-bottom:8px;margin-bottom:6px}}.countdown-label{{display:flex;align-items:center;justify-content:center;min-height:1.35em;margin-bottom:4px;font-size:clamp(.46rem,2.25vw,.56rem);line-height:1.35;letter-spacing:.02em;white-space:nowrap}}}}

    .quote{{margin-bottom:8px;padding-left:10px;border-left:1px solid var(--gold-mid)}}
    .quote:last-child{{margin-bottom:0}}
    .daily-quotes .quote+.quote{{margin-top:14px}}
    .quote-controls{{margin-bottom:10px}}
    .quote-type{{font-size:.6rem;color:var(--gold);text-transform:uppercase;letter-spacing:.14em;margin-bottom:2px;font-weight:600}}
    .quote-text{{font-family:var(--serif);font-size:1.1rem;font-style:italic;color:var(--text);line-height:1.55}}
    .quote-author{{font-size:.68rem;color:var(--dim);margin-top:3px}}
    .meditation{{margin-bottom:14px;padding:0;border:1px solid rgba(181,150,98,.22);border-radius:14px;background:linear-gradient(135deg,rgba(181,150,98,.08),rgba(255,255,255,.02));overflow:hidden}}
    .meditation>summary{{list-style:none;cursor:pointer;padding:12px 14px;position:relative;display:flex;align-items:center;justify-content:space-between;gap:12px}}
    .meditation-summary-copy{{min-width:0}}
    .meditation>summary::-webkit-details-marker{{display:none}}
    .meditation-title{{font-family:var(--serif);font-size:1rem;color:var(--gold);margin-bottom:3px}}
    .meditation-meta{{font-size:.62rem;color:var(--dim);text-transform:uppercase;letter-spacing:.12em;margin-bottom:6px}}
    .meditation-brief{{font-size:.72rem;line-height:1.48;color:var(--dim)}}
    .meditation-body{{padding:0 42px 13px 14px;position:relative}}
    .meditation-excerpt{{font-size:.86rem;line-height:1.62;color:var(--muted)}}

    #quotes-card{{padding:0}}
    #quotes-card>.signal-accordion-body{{padding:0 16px 16px}}
    #quotes-card .meditation{{margin-top:0}}
    .tweet-card{{border-color:rgba(181,150,98,.22);background:linear-gradient(145deg,rgba(181,150,98,.07),rgba(255,255,255,.025))}}
    .tweet-top{{display:flex;justify-content:space-between;gap:10px;align-items:center;margin-bottom:10px;flex-wrap:wrap}}
    .tweet-chip{{font-size:.52rem;color:var(--gold);border:1px solid var(--gold-mid);border-radius:999px;padding:4px 8px;text-transform:uppercase;letter-spacing:.12em;background:rgba(181,150,98,.08)}}
    .tweet-source{{font-size:.58rem;color:var(--dim);letter-spacing:.06em;text-transform:uppercase}}
    .tweet-text{{font-family:var(--serif);font-size:1.02rem;line-height:1.48;color:var(--text);margin:0 0 12px}}
    .tweet-actions{{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}}
    .tweet-count{{font-size:.58rem;color:var(--mute)}}


    .weather-grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;box-sizing:border-box}}
    .weather-item{{text-align:center;padding:12px 8px;background:var(--bg);border:1px solid var(--border);border-radius:var(--r);box-sizing:border-box;display:flex;flex-direction:column;align-items:center;justify-content:center}}
    .weather-item .city{{font-size:.845rem;color:var(--dim);margin-bottom:5px;letter-spacing:.04em}}
    .weather-item .temp{{font-size:1.25rem;font-weight:500;color:var(--gold);font-family:var(--serif)}}
    .weather-range{{display:flex;align-items:center;justify-content:center;gap:8px;margin:1px 0 2px;font-size:.58rem;line-height:1;color:var(--dim);letter-spacing:.04em}}
    .weather-range span:first-child{{color:var(--gold);opacity:.9}}
    .weather-item .condition{{font-size:.62rem;color:var(--dim);margin-top:3px;line-height:1.3}}

    .thai-news-compact{{margin-top:14px;padding:12px;background:var(--bg);border:1px solid var(--border);border-radius:var(--r)}}
    .thai-news-header{{font-size:.58rem;color:var(--gold);text-transform:uppercase;letter-spacing:.16em;margin-bottom:8px;font-weight:600}}
    .thai-news-item{{font-size:.86rem;color:var(--text);padding:8px 0;border-bottom:1px solid var(--border);line-height:1.45}}
    .thai-news-feature{{padding:10px 0}}
    .thai-news-source{{font-size:.55rem;color:var(--gold);letter-spacing:.12em;text-transform:uppercase;margin-bottom:5px;opacity:.85}}
    .thai-news-summary{{font-size:.72rem;color:var(--dim);line-height:1.45;margin-top:5px}}
    .thai-news-verify{{font-size:.56rem;color:var(--mute);line-height:1.35;margin-top:6px;opacity:.7}}
    .thai-news-item:last-child{{border-bottom:none}}
    /* Thailand owns only its expanded body; the nine closed peers stay untouched. */
    #thailand-news-card[open]>.signal-accordion-body{{padding:0 22px 14px}}
    #thai-news-feed{{padding:0;margin-top:8px;overflow:hidden}}
    #thailand-news-card .thai-news-header{{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}}
    .thai-feed-card time{{color:var(--dim);text-transform:none;letter-spacing:0;margin-left:4px}}
    @media(max-width:620px){{#thailand-news-card[open]>.signal-accordion-body{{padding:0 16px 14px}}}}

    .star-sign{{padding:2px 0}}
    .star-sign-symbol{{display:none}}
    .star-sign-main{{font-family:var(--serif);font-size:.95rem;color:var(--gold);display:flex;align-items:center;gap:6px;margin-bottom:4px}}
    .star-sign-main::before{{content:attr(data-symbol);font-size:.85rem}}
    .star-sign-range{{display:inline;font-size:.65rem;color:var(--dim);letter-spacing:.08em;text-transform:uppercase;margin-left:4px;vertical-align:middle}}

    .headline{{padding:8px 0;border-bottom:1px solid var(--border)}}
    .headline:last-child{{border-bottom:none}}
    .headline-num{{display:inline-block;width:18px;height:18px;background:var(--gold-dim);color:var(--gold);border-radius:2px;text-align:center;line-height:18px;font-size:.62rem;font-weight:600;margin-right:8px}}
    .headline-text{{font-size:.86rem;color:var(--text)}}

    .portfolio-summary{{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-bottom:10px}}
    .psum-item{{background:var(--bg);border:1px solid var(--border);border-radius:var(--r);padding:12px;text-align:center}}
    .psum-label{{font-size:.58rem;color:var(--dim);text-transform:uppercase;letter-spacing:.12em;margin-bottom:4px}}
    .psum-value{{font-family:var(--serif);font-size:1.35rem;font-weight:400}}

    .expand-btn{{width:100%;background:none;border:1px solid var(--border);color:var(--dim);font-size:.65rem;letter-spacing:.12em;text-transform:uppercase;padding:8px;cursor:pointer;border-radius:var(--r);transition:all .15s;font-family:var(--sans);margin-bottom:10px}}
    .expand-btn:hover{{border-color:var(--gold);color:var(--gold)}}
    .holdings-table-wrap{{display:none}}
    .holdings-table-wrap.open{{display:block}}

    .portfolio-table{{width:100%;border-collapse:collapse;font-size:.78rem}}
    .portfolio-table th{{text-align:left;padding:7px 5px;font-size:.58rem;font-weight:600;color:var(--dim);text-transform:uppercase;letter-spacing:.1em;border-bottom:1px solid var(--border)}}
    .portfolio-table td{{padding:7px 5px;border-bottom:1px solid rgba(255,255,255,.025)}}
    .portfolio-table tr:hover{{background:rgba(255,255,255,.015)}}
    .ticker{{font-weight:600;color:var(--gold);font-size:.82rem}}
    .positive{{color:#56f2b1;animation:finance-green-pulse 2.8s ease-in-out infinite}}
    .negative{{color:#ff465b;animation:finance-red-pulse 2.8s ease-in-out infinite}}
    .fallback-badge{{font-size:.55rem;color:var(--mute);vertical-align:middle;margin-left:3px}}

    .totals-row{{display:flex;justify-content:space-between;margin-top:16px;padding-top:14px;border-top:1px solid var(--border)}}
    .total-item{{text-align:center}}
    .total-label{{font-size:.58rem;color:var(--dim);text-transform:uppercase;letter-spacing:.1em}}
    .total-value{{font-family:var(--serif);font-size:1.4rem;font-weight:400;margin-top:3px}}
    .total-value.cad,.total-value.usd{{color:#56f2b1!important;animation:finance-green-pulse 2.8s ease-in-out infinite}}
    @keyframes finance-green-pulse{{0%,100%{{text-shadow:0 0 4px rgba(86,242,177,.45),0 0 11px rgba(86,242,177,.20);filter:brightness(1)}}50%{{text-shadow:0 0 7px rgba(86,242,177,.92),0 0 19px rgba(86,242,177,.48),0 0 30px rgba(86,242,177,.18);filter:brightness(1.18)}}}}
    @keyframes finance-red-pulse{{0%,100%{{text-shadow:0 0 4px rgba(255,70,91,.45),0 0 11px rgba(255,70,91,.20);filter:brightness(1)}}50%{{text-shadow:0 0 7px rgba(255,70,91,.92),0 0 19px rgba(255,70,91,.48),0 0 30px rgba(255,70,91,.18);filter:brightness(1.18)}}}}

    .allocation-section{{position:relative;isolation:isolate;display:grid;grid-template-columns:minmax(220px,280px) minmax(0,1fr);align-items:center;gap:clamp(20px,4vw,42px);margin-top:22px;padding:24px;border:1px solid rgba(140,255,0,.15);border-radius:16px;overflow:hidden;-webkit-tap-highlight-color:transparent;background:radial-gradient(circle at 18% 35%,rgba(140,255,0,.09),transparent 38%),radial-gradient(circle at 82% 72%,rgba(0,232,111,.065),transparent 42%),linear-gradient(145deg,rgba(121,247,255,.025),rgba(0,0,0,.2))}}
    .allocation-section::before{{content:'';position:absolute;inset:0;z-index:-1;background:linear-gradient(115deg,transparent 12%,rgba(245,255,90,.055) 42%,transparent 68%);pointer-events:none}}
    .pie-chart{{display:block;width:min(100%,280px);height:auto;aspect-ratio:1;justify-self:center;overflow:visible;flex-shrink:0;filter:drop-shadow(0 18px 28px rgba(0,0,0,.46))}}
    .allocation-aura{{fill:rgba(9,10,14,.76);stroke:rgba(140,255,0,.14);stroke-width:1}}
    .allocation-track{{fill:none;stroke:rgba(255,255,255,.045);stroke-width:52}}
    .allocation-glow{{opacity:.86}}
    .allocation-slice{{stroke-linecap:butt;cursor:pointer;outline:none;-webkit-tap-highlight-color:transparent;touch-action:manipulation;filter:saturate(1.42) contrast(1.07) brightness(1.1);transition:opacity .2s ease,filter .2s ease,stroke-width .2s ease}}
    .allocation-slice:hover,.allocation-slice:focus-visible,.allocation-slice.is-active{{opacity:1;stroke-width:56;filter:saturate(1.62) contrast(1.1) brightness(1.22)}}
    .allocation-gloss-layer{{pointer-events:none;mix-blend-mode:screen}}
    .allocation-gloss{{opacity:.34}}
    .allocation-core{{fill:url(#allocation-core);stroke:rgba(121,247,255,.17);stroke-width:1.25}}
    .allocation-core-kicker,.allocation-core-label{{font-family:var(--sans);fill:#bdff94;font-size:9px;font-weight:600;letter-spacing:3px;filter:drop-shadow(0 0 5px rgba(140,255,0,.25))}}
    .allocation-copy{{min-width:0}}
    .allocation-kicker{{margin-bottom:12px;color:var(--gold);font-size:.58rem;font-weight:600;letter-spacing:.2em;text-transform:uppercase}}
    .allocation-legend{{display:grid;grid-template-columns:1fr;gap:8px}}
    .legend-item{{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:8px;min-width:0;padding:9px 10px;border:1px solid rgba(140,255,0,.075);border-radius:9px;background:rgba(4,4,7,.34);font-size:.7rem;cursor:pointer;outline:none;-webkit-tap-highlight-color:transparent;touch-action:manipulation;transition:border-color .18s ease,background .18s ease,box-shadow .18s ease}}
    .legend-item:hover,.legend-item:focus-visible,.legend-item.is-active{{border-color:rgba(140,255,0,.32);background:rgba(140,255,0,.065);box-shadow:inset 0 0 18px rgba(140,255,0,.035)}}
    .legend-dot{{width:11px;height:11px;border-radius:50%;flex-shrink:0;background:linear-gradient(135deg,var(--swatch-start),var(--swatch-end));box-shadow:inset 0 0 4px rgba(255,255,255,.8),0 0 8px var(--swatch-start),0 0 18px color-mix(in srgb,var(--swatch-end) 72%,transparent)}}
    .legend-name{{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text)}}
    .legend-pct{{color:#d8d3e2;margin-left:auto;font-variant-numeric:tabular-nums;font-weight:500}}
    .allocation-source{{display:flex;align-items:center;gap:7px;margin-top:13px;color:var(--mute);font-size:.55rem;letter-spacing:.06em}}
    .allocation-source span{{width:6px;height:6px;border-radius:50%;background:#5ff1b8;box-shadow:0 0 10px rgba(95,241,184,.78)}}
    .allocation-source--offline{{color:var(--red)}}
    .allocation-unavailable{{grid-column:1/-1;padding:34px 18px;text-align:center;color:var(--dim);font-size:.72rem}}

    .catalyst-item{{padding:8px 0;border-bottom:1px solid var(--border);display:flex;align-items:baseline;flex-wrap:wrap;gap:2px;line-height:1.4}}
    .catalyst-item:last-child{{border-bottom:none}}
    .catalyst-link{{color:inherit;text-decoration:none;cursor:pointer;border-radius:4px;transition:background .15s ease,transform .15s ease}}
    .catalyst-link:hover{{background:rgba(181,150,98,.07);transform:translateX(2px)}}
    .catalyst-link:focus-visible{{outline:1px solid var(--gold);outline-offset:3px}}
    .catalyst-ticker{{font-weight:600;color:var(--gold);font-size:.85rem;white-space:nowrap}}
    .catalyst-sep{{color:var(--dim);font-size:.8rem}}
    .catalyst-badge{{color:var(--gold);font-size:.75rem;opacity:.8;white-space:nowrap}}
    .catalyst-headline{{font-size:.8rem;color:var(--text);line-height:1.4}}
    .radar-label{{font-size:.65rem;letter-spacing:.1em;text-transform:uppercase;color:var(--gold);opacity:.7;margin-bottom:6px;margin-top:2px}}
    .radar-item{{display:flex;align-items:baseline;flex-wrap:wrap;gap:2px;padding:5px 0;border-bottom:1px solid var(--border);line-height:1.4}}
    .radar-item:last-child{{border-bottom:none}}
    .radar-ticker{{font-weight:600;color:var(--gold);font-size:.8rem;white-space:nowrap;min-width:42px}}
    .radar-sep{{color:var(--dim);font-size:.75rem;white-space:nowrap}}
    .radar-idea{{font-size:.78rem;color:var(--text);line-height:1.4}}
    .radar-source{{font-size:.68rem;color:var(--gold);opacity:.65;font-style:italic;white-space:nowrap}}
    .weekly-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,520px),1fr));gap:10px;margin-top:8px}}
    .weekly-idea{{border:1px solid rgba(181,150,98,.2);border-radius:12px;padding:12px 14px;background:linear-gradient(135deg,rgba(181,150,98,.055),rgba(255,255,255,.018))}}
    .weekly-idea-top{{display:flex;align-items:center;gap:7px;flex-wrap:wrap;margin-bottom:5px}}
    .weekly-idea-top a{{color:var(--gold);font-weight:700;text-decoration:none}}
    .weekly-action{{font-size:.58rem;font-weight:800;letter-spacing:.1em;color:#07110b;background:var(--green);padding:3px 6px;border-radius:5px}}
    .weekly-type{{font-size:.58rem;letter-spacing:.1em;color:var(--dim)}}
    .weekly-snapshot{{font-size:.68rem;color:var(--blue);margin-bottom:8px}}
    .weekly-points{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px}}
    .weekly-thesis,.weekly-risk,.weekly-trigger{{font-size:.7rem;line-height:1.35;padding:8px 9px;border-radius:8px;background:rgba(0,0,0,.18);min-width:0}}
    .weekly-points b{{display:block;font-size:.5rem;letter-spacing:.13em;text-transform:uppercase;margin-bottom:3px;color:var(--gold)}}
    .weekly-points span{{display:block;color:var(--text)}}
    .weekly-risk span{{color:#f3b0b0}} .weekly-trigger span{{color:var(--dim)}}
    .weekly-meta,.weekly-empty{{font-size:.68rem;color:var(--mute);line-height:1.5}}
    .catalyst-source{{font-size:.62rem;color:var(--dim);margin-top:2px}}
    .no-news{{color:var(--dim);font-style:italic;font-size:.78rem;margin-left:6px}}

    .commodities-grid{{display:grid;grid-template-columns:repeat(6,1fr);gap:6px}}
    .commodity-item{{background:var(--bg);padding:9px;border:1px solid var(--border);border-radius:var(--r);text-align:center}}
    .commodity-name{{text-transform:uppercase;letter-spacing:.1em;margin-bottom:4px}}
    .commodity-price{{display:flex;align-items:baseline;justify-content:center;gap:3px;white-space:nowrap;font-family:var(--serif);font-size:var(--market-quote-size);font-weight:var(--market-number-weight);color:var(--text);margin-bottom:1.5px}}
    .commodity-price-value,.commodity-unit{{color:var(--text)}}
    .commodity-unit{{font-family:var(--sans);font-size:.42rem;font-weight:400;letter-spacing:.01em}}
    .commodity-change{{margin-top:2.25px}}
    .c-gold{{color:#b59662}}.c-silver{{color:#b8b8b8}}.c-copper{{color:#b87333}}
    .c-oil{{color:#8b7355}}.c-gas{{color:#72a8c7}}.c-uranium{{color:#7fc87f}}

    .crypto-grid{{display:grid;grid-template-columns:repeat(8,1fr);gap:7px}}
    .crypto-item{{background:var(--bg);padding:9px 6px;border:1px solid var(--border);border-radius:var(--r);text-align:center}}
    .crypto-symbol{{text-transform:uppercase;letter-spacing:.1em;margin-bottom:3px}}
    .crypto-price{{color:var(--text);margin-bottom:2px}}
    .crypto-change{{margin-top:2px}}

    .radar-item{{display:flex;align-items:flex-start;gap:10px;padding:9px 0;border-bottom:1px solid var(--border)}}
    .radar-item:last-child{{border-bottom:none}}
    .radar-ticker{{font-size:.7rem;color:var(--gold);margin-left:5px}}
    .fresh{{background:rgba(61,158,106,.12);color:#3d9e6a;border:1px solid rgba(61,158,106,.2)}}
    .stale{{background:rgba(106,103,122,.1);color:var(--dim);border:1px solid var(--border)}}

    .currently-mini{{display:flex;align-items:baseline;justify-content:space-between;gap:12px;padding:2px 0}}
    .currently-title{{font-family:var(--serif);font-size:1rem;color:var(--text)}}
    .currently-author{{font-size:.68rem;color:var(--blue);white-space:nowrap}}

    .podcast-card{{padding:14px 16px}}
    .podcast-mini{{display:flex;align-items:stretch;gap:12px;text-decoration:none;background:var(--bg);border:1px solid var(--border);border-radius:var(--r);padding:8px;transition:border-color .15s}}
    .podcast-mini:hover{{border-color:var(--gold)}}
    .podcast-mini img{{width:20%;min-width:128px;aspect-ratio:16/9;object-fit:cover;border-radius:4px;filter:saturate(.85) brightness(.9);flex-shrink:0}}
    .podcast-mini span{{display:flex;flex-direction:column;justify-content:center;gap:4px;min-width:0}}
    .podcast-mini strong{{font-family:var(--serif);font-size:1.18rem;font-weight:500;color:var(--text);line-height:1.12}}
    .podcast-mini em{{font-style:normal;font-size:.64rem;color:var(--gold);letter-spacing:.12em;text-transform:uppercase}}
    .podcast-mini-copy{{font-size:.72rem;color:var(--dim);line-height:1.45;margin:8px 2px 0}}
    .latest-novaire-card{{padding:15px 16px}}
    .latest-novaire-stack{{display:grid;gap:7px}}
    .latest-novaire-item{{border:1px solid var(--border);border-radius:9px;background:linear-gradient(135deg,rgba(181,150,98,.05),rgba(255,255,255,.015));overflow:hidden}}
    .latest-novaire-item summary{{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:62px;padding:10px 13px;cursor:pointer;list-style:none}}
    .latest-novaire-item summary::-webkit-details-marker{{display:none}}
    .latest-novaire-item[open] summary{{border-bottom:1px solid var(--border)}}
    .latest-novaire-copy{{display:flex;min-width:0;flex-direction:column}}
    .latest-novaire-kicker{{font-size:.49rem;color:var(--gold);letter-spacing:.14em;margin-bottom:3px}}
    .latest-novaire-copy strong{{font-family:var(--serif);font-size:.94rem;font-weight:500;color:var(--text);line-height:1.14;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
    .latest-novaire-chevron{{width:10px;height:6px;flex:none;align-self:center;background:var(--gold);clip-path:polygon(0 0,50% 70%,100% 0,100% 30%,50% 100%,0 30%);transition:transform .15s;transform-origin:center}}
    .latest-novaire-item[open] .latest-novaire-chevron{{transform:rotate(180deg)}}
    .latest-novaire-detail{{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 13px 11px;font-size:.57rem;color:var(--dim)}}
    .latest-novaire-detail>a{{flex:none;color:var(--gold);text-decoration:none;letter-spacing:.07em;text-transform:uppercase}}
    .latest-novaire-metrics{{display:flex;align-items:center;gap:10px;flex-wrap:wrap}}
    .latest-novaire-metrics b{{color:var(--text);font-weight:600}}
    .metric-winner{{padding:2px 6px;border:1px solid rgba(42,157,143,.36);border-radius:999px;color:var(--green);text-transform:uppercase;letter-spacing:.08em;font-size:.49rem}}
    .latest-novaire-ink-detail{{color:var(--dim)}}

    .card.google-tasks-card{{position:relative;overflow:hidden;padding:0;background:linear-gradient(145deg,rgba(181,150,98,.035),transparent 42%),var(--surface)}}
    .google-tasks-card>summary{{padding:9px 16px}}
    .google-tasks-card .signal-accordion-body{{padding:0}}
    .google-task-list{{list-style:none;margin:0;padding:0}}
    .google-task-list li{{display:grid;grid-template-columns:42px minmax(0,1fr);align-items:center;column-gap:13px;min-height:0;padding:7px 14px;border-bottom:1px solid var(--border);font-size:.78rem;line-height:1.42;color:var(--text)}}
    .google-task-list li:first-child{{background:linear-gradient(90deg,rgba(181,150,98,.09),transparent 72%);border-left:2px solid var(--gold);padding-left:12px}}
    .google-task-list li:last-child{{border-bottom:0}}
    .google-task-number{{font-variant-numeric:tabular-nums;font-family:'Courier New',monospace;font-size:.62rem;font-weight:600;letter-spacing:.16em;color:var(--gold);opacity:.78}}
    .google-task-list li:first-child .google-task-number{{opacity:1;text-shadow:0 0 12px rgba(181,150,98,.35)}}
    .google-task-title{{min-width:0;overflow-wrap:anywhere}}
    .google-task-list .google-task-empty{{display:block;min-height:0;color:var(--dim);padding:18px 14px}}
    .google-task-meta{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin:6px 14px 1px;padding-top:5px;border-top:1px solid rgba(181,150,98,.13);font-size:.52rem;letter-spacing:.055em;color:var(--mute)}}
    .google-task-mode{{display:inline-flex;align-items:center;gap:6px;text-transform:uppercase;color:var(--dim);white-space:nowrap}}
    .google-task-mode i{{width:5px;height:5px;border-radius:50%;background:var(--green);box-shadow:0 0 8px rgba(42,157,143,.62)}}
    .google-task-sync{{text-align:right}}
    .google-tasks-card[data-task-refresh="stale"] .google-task-mode i,.google-tasks-card[data-task-refresh="unavailable"] .google-task-mode i{{background:var(--gold);box-shadow:none}}
    @media(max-width:560px){{.google-tasks-card>summary{{padding:8px 10px}}.google-task-list li{{grid-template-columns:34px minmax(0,1fr);column-gap:9px;min-height:0;padding:5px 9px}}.google-task-list li:first-child{{padding-left:7px}}.google-task-meta{{align-items:flex-start;flex-direction:column;gap:2px;margin:6px 9px 1px;padding-top:5px}}.google-task-sync{{text-align:left}}}}

    .sat-word-box{{padding:14px;background:var(--bg);border:1px solid var(--border);border-radius:var(--r)}}
    .sat-word{{font-family:var(--serif);font-size:1.2rem;color:var(--gold);font-weight:500;margin-bottom:6px}}
    .sat-def{{font-size:.82rem;color:var(--text);margin-bottom:10px;font-style:italic}}
    .sat-sentence{{font-size:.78rem;color:var(--dim);line-height:1.5;border-left:2px solid var(--gold-mid);padding-left:10px}}
    .sat-source{{font-size:.68rem;color:var(--mute);margin-top:8px;text-align:right}}

    .fx-row{{display:flex;flex-wrap:wrap;justify-content:center;gap:6px;margin-top:4px}}
    .fx-chip{{text-align:center;min-width:0;flex:1 1 0;background:var(--bg);border:1px solid var(--border);border-radius:var(--r);padding:6px 4px}}
    .fx-chip .fx-ccy{{font-size:.54rem;text-transform:uppercase;letter-spacing:.06em;color:var(--dim);white-space:nowrap}}
    .fx-chip .fx-flag{{display:inline-block;font-size:1.25em;line-height:1;vertical-align:-.08em}}
    .fx-chip .fx-rate{{display:block;font-family:'Courier New',monospace;font-size:.78rem;font-weight:600;color:var(--text);margin-top:1px}}
    .fx-chip .fx-change{{display:block;font-size:var(--market-change-size);font-weight:var(--market-number-weight);margin-top:2px}}

    .compact-feed-card{{--feed-card-height:195px;padding:14px 16px;min-width:0;overflow:hidden}}
    .compact-feed-card .card-title{{margin-bottom:8px}}
    details.compact-feed-card[data-feed-disclosure]{{padding:0}}
    details.compact-feed-card[data-feed-disclosure]>summary{{padding:14px 16px}}
    details.compact-feed-card[data-feed-disclosure]>summary .card-title{{margin:0}}
    details.compact-feed-card[data-feed-disclosure]>.signal-accordion-body{{padding:0 16px 14px}}
    details.compact-feed-card[data-feed-disclosure]>summary:focus-visible{{outline:2px solid var(--gold);outline-offset:-3px}}
    .feed-controls{{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:8px}}
    .feed-refresh{{font-size:.55rem;letter-spacing:.08em;cursor:pointer;background:none;border:1px solid var(--border);color:var(--dim);padding:3px 7px;border-radius:var(--r);font-family:var(--sans)}}
    .feed-refresh:hover{{border-color:var(--gold);color:var(--gold)}}
    .feed-refresh[disabled]{{opacity:.45;cursor:wait}}
    .feed-status{{font-size:.58rem;color:var(--dim);font-style:italic}}
    .feed-card-grid{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;min-width:0;max-width:100%}}
    .feed-card{{display:flex;align-items:flex-start;gap:7px;min-width:0;padding:8px;background:var(--bg);border:1px solid var(--border);border-radius:var(--r);overflow:hidden}}
    .zh-feed-card,.signal-feed-card{{box-sizing:border-box;height:var(--feed-card-height)}}
    .feed-card-media{{flex:0 0 80px;width:80px;height:60px;border-radius:4px;overflow:hidden;background:#09090b}}
    .feed-thumb{{display:block;width:80px;height:60px;object-fit:cover;background:#09090b}}
    .feed-thumb[hidden]{{display:none}}
    .feed-card-copy{{display:flex;flex:1 1 auto;min-width:0;flex-direction:column;align-self:stretch}}
    .feed-card-title{{font-size:.66rem;line-height:1.24;font-weight:600;color:var(--text);text-decoration:none;overflow-wrap:anywhere}}
    .feed-card-title:visited{{color:var(--dim)}}
    .feed-card-excerpt{{margin:4px 0 0;font-size:.57rem;line-height:1.3;color:var(--dim);overflow-wrap:anywhere}}
    .feed-card-source{{display:inline-block;align-self:flex-start;margin-top:auto;padding-top:6px;font-size:.5rem;color:var(--gold);text-decoration:none;text-transform:uppercase;letter-spacing:.05em}}
    .zh-feed-card{{flex-direction:column;gap:6px}}
    .zh-feed-card .feed-card-body{{flex:1 1 auto;min-height:0;overflow:hidden;display:flex;align-items:flex-start;gap:7px;width:100%}}
    .zh-feed-card .feed-card-copy{{min-height:0;overflow:hidden}}
    .zh-feed-card .feed-card-title,.zh-feed-card .feed-card-excerpt{{display:-webkit-box;-webkit-box-orient:vertical;overflow:hidden}}
    .zh-feed-card .feed-card-title{{-webkit-line-clamp:4}}
    .zh-feed-card .feed-card-excerpt{{-webkit-line-clamp:5}}
    .zh-feed-card .feed-card-source{{flex:none;margin-top:0;padding-top:0}}
    /* zh-density-v2: sourced excerpt below the image/title, no fixed-height shell. */
    #zerohedge-feed .feed-card-grid{{align-items:stretch}}
    #zerohedge-feed .zh-feed-card{{height:auto;min-height:0;gap:6px}}
    #zerohedge-feed .feed-card-body{{flex:none;display:flex;flex-direction:column;gap:6px;overflow:visible}}
    #zerohedge-feed .feed-card-source{{margin-top:auto}}
    #zerohedge-feed .zh-story-header{{display:flex;align-items:flex-start;gap:7px;width:100%;min-width:0}}
    #zerohedge-feed .feed-card-excerpt{{margin:0;width:100%;-webkit-line-clamp:3;color:var(--dim)}}
    #zerohedge-feed .feed-card-title{{-webkit-line-clamp:4}}
    .signal-feed-card{{flex-direction:column;gap:6px}}
    .signal-feed-card .feed-card-body{{flex:1 1 auto;min-height:0;overflow:hidden;display:flex;align-items:flex-start;gap:7px;width:100%}}
    .signal-feed-card .feed-card-copy{{min-height:0;overflow:hidden}}
    .signal-feed-card .feed-card-media{{flex-basis:64px;width:64px;height:48px}}
    .signal-feed-card .feed-thumb{{width:64px;height:48px}}
    .feed-handle{{font-size:.58rem;font-weight:600;color:var(--gold);text-decoration:none;overflow-wrap:anywhere}}
    .feed-text{{font-size:.62rem;color:var(--dim);line-height:1.32;white-space:pre-wrap;overflow-wrap:anywhere;min-width:0;display:-webkit-box;-webkit-box-orient:vertical;-webkit-line-clamp:9;overflow:hidden}}
    .feed-metrics{{flex:none;display:flex;flex-wrap:wrap;gap:7px;margin-top:auto;padding-top:6px;font-size:.5rem;color:var(--dim)}}
    .feed-link{{font-size:.5rem;color:var(--gold);text-decoration:none;white-space:nowrap;text-transform:uppercase;letter-spacing:.05em;margin-left:auto}}
    .feed-link:hover,.feed-card-source:hover{{color:var(--text)}}
    .feed-empty{{text-align:center;padding:12px;color:var(--dim);font-size:.75rem}}
    .feed-loading{{text-align:center;padding:12px;color:var(--dim);font-size:.75rem}}
    .feed-loading::after{{content:'...';animation:dots 1.2s steps(3,end) infinite}}
    @keyframes dots{{0%,100%{{content:'.'}}33%{{content:'..'}}66%{{content:'...'}}}}
    @media(max-width:620px){{
      .compact-feed-card{{--feed-card-height:105px;overflow:hidden}}
      .feed-card-grid{{display:grid;grid-auto-flow:column;grid-auto-columns:min(82vw,320px);grid-template-columns:none;overflow-x:auto;overscroll-behavior-inline:contain;scroll-snap-type:x mandatory;padding-bottom:6px;scrollbar-width:thin}}
      .feed-card{{scroll-snap-align:start}}
      .feed-card-media{{flex-basis:56px;width:56px;height:48px}}
      .feed-thumb{{width:56px;height:48px}}
      .signal-feed-card .feed-card-media{{flex-basis:48px;width:48px;height:48px}}
      .signal-feed-card .feed-thumb{{width:48px;height:48px}}
      .feed-card-title{{font-size:.7rem}}
      .zh-feed-card .feed-card-title{{-webkit-line-clamp:2}}
      .zh-feed-card .feed-card-excerpt{{-webkit-line-clamp:1}}
      .feed-text{{font-size:.66rem;-webkit-line-clamp:3}}
    }}

    .fed-card{{display:block;text-align:left;padding:0;overflow:hidden}}
    .market-card{{display:block;text-align:left}}
    .market-title .market-title-label{{display:inline-flex;align-items:center;gap:8px;white-space:nowrap}}
    .market-title::after{{order:1}}
    .market-title .wall-time{{order:2;font-family:var(--serif);font-size:.98rem;line-height:1;font-weight:400;letter-spacing:.04em;color:var(--text);text-transform:none;font-variant-numeric:tabular-nums;white-space:nowrap;margin-right:14px}}
    .market-futures{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;min-width:0}}
    .market-future{{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;min-width:0;background:var(--bg);padding:9px;border:1px solid var(--border);border-radius:var(--r);text-align:center}}
    .market-future span{{color:var(--gold);letter-spacing:.1em;white-space:nowrap;margin-bottom:2px}}
    .market-signal span{{color:#d8c9a6}}
    .market-future b{{color:var(--text);white-space:nowrap}}
    .market-future em{{font-style:normal;text-align:center;white-space:nowrap}}
    .market-future span,.commodity-name,.crypto-symbol{{font-size:var(--market-label-size);font-weight:var(--market-label-weight);line-height:var(--market-label-line-height)}}
    .market-future b,.commodity-price-value,.crypto-price{{font-family:var(--serif);font-size:var(--market-quote-size);font-weight:var(--market-number-weight);line-height:var(--market-quote-line-height)}}
    .market-future em,.commodity-change,.crypto-change{{font-size:var(--market-change-size);font-weight:var(--market-number-weight);line-height:var(--market-change-line-height)}}
    .market-calendar{{font-size:.48rem;line-height:1.3;color:var(--mute);white-space:nowrap;text-align:center;padding-top:10px}}
    .market-calendar span{{padding:0 5px;color:var(--border)}}
    /* chart-click-through-v1: every market tile opens its live chart. */
    a.market-link{{position:relative;color:inherit;text-decoration:none;cursor:pointer;-webkit-tap-highlight-color:transparent;touch-action:manipulation;transition:border-color .18s ease,box-shadow .18s ease,transform .18s ease}}
    a.market-link::after{{content:'';position:absolute;top:6px;right:7px;width:7px;height:7px;background-color:var(--gold);-webkit-mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10' fill='none' stroke='%23000' stroke-width='1.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M2.2 7.8L7.8 2.2M3.6 2.2H7.8V6.4'/%3E%3C/svg%3E") center/contain no-repeat;mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 10 10' fill='none' stroke='%23000' stroke-width='1.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M2.2 7.8L7.8 2.2M3.6 2.2H7.8V6.4'/%3E%3C/svg%3E") center/contain no-repeat;pointer-events:none;opacity:0;transition:opacity .18s ease}}
    a.market-link:hover,a.market-link:focus-visible{{border-color:var(--gold-mid);box-shadow:0 0 0 1px var(--gold-dim),0 6px 18px rgba(0,0,0,.35);transform:translateY(-1px)}}
    a.market-link:hover::after,a.market-link:focus-visible::after{{opacity:.85}}
    a.market-link:focus-visible{{outline:1px solid var(--gold);outline-offset:1px}}
    a.market-link:active{{transform:translateY(0);border-color:var(--gold)}}
    @media(hover:none){{a.market-link::after{{opacity:.38}}}}
    @media(prefers-reduced-motion:reduce){{a.market-link{{transition:none}}a.market-link:hover{{transform:none}}}}
    .fed-compact{{min-width:0;display:grid;grid-template-rows:auto 1fr;align-content:center;padding:17px 0 20px;container-type:inline-size}}
    .fed-title{{font-size:.62rem;letter-spacing:.14em;text-transform:uppercase;color:var(--gold);font-weight:600;margin:0 24px 12px}}
    #fed-signal-card>summary .fed-title{{margin:0;flex:1}}
    #fed-signal-card>summary:focus-visible{{outline:1px solid var(--gold);outline-offset:-3px;border-radius:var(--r)}}
    .fed-summary-rate{{font-weight:650;color:var(--text);white-space:nowrap}}
    .fed-summary-sentiment{{font-weight:600;color:var(--green);white-space:nowrap}}
    .fed-stats{{display:grid;grid-template-columns:.9fr 1.2fr 1.2fr 1fr;gap:0;align-items:stretch}}
    .fed-stat{{min-width:0;padding:0 24px;border-left:1px solid var(--border);display:flex;flex-direction:column;justify-content:center}}
    .fed-stat:first-child{{border-left:0}}
    .fed-stat span{{display:block;font-size:.53rem;color:var(--dim);text-transform:uppercase;letter-spacing:.1em;margin-bottom:7px}}
    .fed-stat b{{display:block;font-family:var(--serif);font-size:1rem;line-height:1.2;font-weight:400;color:var(--text);white-space:nowrap}}
    .fed-stat .fed-rate{{color:var(--gold)}}
    .fed-stat em{{display:block;font-style:normal;font-size:.53rem;color:var(--mute);margin-top:5px}}
    .fed-fomc{{padding-left:28px}}
    .fed-prob b{{display:flex;gap:18px}}
    .fed-prob i{{font-style:normal}}
    .fed-prob i:first-child{{color:var(--green)}}
    .fed-prob i:last-child{{color:var(--blue)}}
    .fed-prob i.fed-odds-hike,.fed-summary-sentiment.fed-odds-hike{{color:var(--red)}}.fed-prob i.fed-odds-hold{{color:var(--green)}}.fed-prob i.fed-odds-cut{{color:var(--blue)}}
    .fed-prob em a,.fed-voice a{{color:var(--mute);text-decoration:none}}.fed-prob em a:hover,.fed-voice a:hover{{color:var(--gold)}}
    .fed-star{{color:var(--gold);font-family:var(--sans,inherit);font-size:.7em;margin-left:2px;vertical-align:super;line-height:0}}
    .fed-move{{font-weight:600}}.fed-move-up{{color:var(--red)!important}}.fed-move-down{{color:var(--green)!important}}.fed-stale{{color:var(--red)!important}}
    .fed-summary-move{{font-size:.68rem;line-height:1.2;font-weight:600;white-space:nowrap}}
    .fed-voice{{margin:18px 24px 0;padding-top:14px;border-top:1px solid var(--border)}}
    .fed-voice-head{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;font-size:.53rem;text-transform:uppercase;letter-spacing:.1em;color:var(--dim);margin-bottom:8px}}
    .fed-meeting-day .fed-voice-head span:first-child{{color:var(--gold)}}
    .fed-voice ul{{margin:0;padding:0;list-style:none;display:grid;gap:6px}}
    .fed-voice li{{font-family:var(--serif);font-size:.86rem;line-height:1.4;color:var(--text);padding-left:10px;border-left:2px solid var(--gold-dim,var(--border))}}
    .fed-dots{{margin:10px 0 0;font-size:.62rem;color:var(--mute)}}.fed-dots b{{color:var(--gold);font-weight:600}}
    @media(max-width:620px){{.fed-voice{{margin:14px 14px 0}}}}
    @media(max-width:620px){{.market-future{{padding:9px 8px}}.market-calendar{{white-space:normal;text-align:center;line-height:1.45;width:100%}}.fed-title{{margin-left:14px}}.fed-stat{{padding:0 14px}}}}
    @media(max-width:400px){{.market-futures{{gap:7px}}.market-future{{padding:10px 6px}}.market-title .wall-time{{font-size:.92rem}}}}

    .eco-table{{width:100%;border-collapse:collapse;font-size:.76rem}}
    .eco-table th{{text-align:left;padding:5px 6px;font-size:.58rem;font-weight:600;color:var(--dim);text-transform:uppercase;letter-spacing:.1em;border-bottom:1px solid var(--border)}}
    .eco-table td{{padding:5px 6px;border-bottom:1px solid rgba(255,255,255,.025)}}
    .eco-table tr:last-child td{{border-bottom:none}}
    .eco-table tr:hover{{background:rgba(255,255,255,.015)}}
    .eco-flag{{font-size:.9rem}}
    .eco-country{{font-weight:600;color:var(--text)}}
    .eco-gdp{{color:var(--gold);font-family:var(--serif);font-size:.88rem}}
    .eco-infl{{font-size:.72rem}}

    .footer{{text-align:center;padding:40px 0 24px;border-top:1px solid var(--border);margin-top:28px}}
    .footer-logo{{font-family:var(--serif);font-size:1.6363636rem;font-weight:300;letter-spacing:.18em;text-transform:uppercase;color:var(--text);margin-bottom:4px}}
    .footer-logo span{{color:var(--gold);font-style:italic}}
    {SIGNAL_TAGLINE_CSS}
    .footer-sub{{font-size:.58rem;color:var(--mute);margin-top:6px}}
    .footer-powered{{font-size:.62rem;color:var(--dim);margin-top:14px;letter-spacing:.05em}}
    .footer-powered a{{color:var(--gold);text-decoration:none;opacity:.82;transition:opacity .15s}}
    .footer-powered a:hover,.footer-powered a:focus-visible{{opacity:1;text-decoration:underline;text-underline-offset:3px}}
    .footer-wizphil{{margin-top:8px;font-family:var(--serif);font-size:.72rem;font-style:italic;letter-spacing:.12em}}
    .footer-wizphil a{{color:var(--gold);text-decoration:none;opacity:.78;transition:opacity .15s}}
    .footer-wizphil a:hover,.footer-wizphil a:focus-visible{{opacity:1;text-decoration:underline;text-underline-offset:3px}}
    .footer-wizphil span{{font-style:normal;font-size:.68rem}}
    .eco-links{{display:flex;justify-content:center;gap:20px;margin-top:12px;flex-wrap:wrap}}
    .eco-link{{font-size:.7rem;color:var(--gold);text-decoration:none;opacity:.7;transition:opacity .15s;letter-spacing:.06em}}
    .eco-link:hover{{opacity:1}}

    @media(min-width:761px){{
      html{{font-size:121%}}
      body{{font-size:19.965px;padding:0 18px 35px}}
      .container{{max-width:792px}}
      .card{{padding:22px;margin-bottom:15px}}
      .card.compact-market-accordion{{padding:0}}
      .podcast-mini img{{min-width:141px}}
      .feed-avatar{{width:29px;height:29px}}
      .commodity-item,.weather-item,.rec-item,.psum-item{{padding:9px}}
      .crypto-item{{padding:10px 7px}}
    }}

    @media(max-width:600px){{
      .weather-grid{{grid-template-columns:repeat(2,1fr)}}
      .commodities-grid{{grid-template-columns:repeat(3,minmax(0,1fr))}}
      .commodity-item[data-commodity="GOLD"]{{order:1}}
      .commodity-item[data-commodity="SILVER"]{{order:2}}
      .commodity-item[data-commodity="WTI"]{{order:3}}
      .commodity-item[data-commodity="COPPER"]{{order:4}}
      .commodity-item[data-commodity="URANIUM_SPOT"]{{order:5}}
      .commodity-item[data-commodity="DIESEL"]{{order:6}}
      .crypto-grid{{grid-template-columns:repeat(4,1fr)}}
      .fx-row{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:8px}}
      .fx-chip{{padding:9px 4px}}
      .fx-chip .fx-ccy{{font-size:.5rem}}
      .fx-chip .fx-rate{{font-size:.7rem;margin-top:3px}}
      .allocation-section{{grid-template-columns:1fr;gap:14px;padding:18px}}
      .pie-chart{{width:min(100%,250px)}}
      .allocation-kicker{{text-align:center}}
      .allocation-legend{{grid-template-columns:1fr}}
      .rec-grid{{grid-template-columns:1fr}}
      .portfolio-summary{{grid-template-columns:repeat(3,1fr)}}
      .totals-row{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 10px}}
      .totals-row .total-item{{text-align:left;min-width:0}}
      .totals-row .total-value{{font-size:1.05rem;white-space:nowrap}}
      .weekly-grid{{grid-template-columns:1fr}}
      .weekly-points{{grid-template-columns:1fr}}
    }}

    /* Android/Chromium "Desktop site" keeps a ~980px layout viewport on a
       phone. Reconstruct the historical ~490px mobile canvas instead of
       shrinking the desktop dashboard into the handset. This is deliberately
       touch-only and leaves ordinary desktop plus true <=600px mobile alone. */
    @media (hover:none) and (min-width:601px) and (max-width:1100px){{
      body{{zoom:2;font-size:18.15px;padding:0 16px 32px}}
      .container{{max-width:none}}
      .card{{padding:20px;margin-bottom:14px}}
      .card.compact-market-accordion,.card.google-tasks-card{{padding:0}}
      #world-tour-card .signal-accordion-body{{padding:0 8px 12px}}
      .countdown-strip-grid{{grid-template-columns:repeat(2,minmax(0,1fr));gap:0}}
      .countdown-item{{display:flex;flex-direction:column;align-items:center;justify-content:flex-start;border-right:1px solid var(--border);border-bottom:none;padding:4px 5px 6px}}
      .countdown-item:last-child{{border-right:none;border-bottom:none;padding-bottom:6px}}
      .countdown-item:nth-child(2n){{border-right:none}}.countdown-item:nth-child(-n+2){{border-bottom:1px solid var(--border);padding-bottom:8px;margin-bottom:6px}}
      .countdown-label{{display:flex;align-items:center;justify-content:center;min-height:1.35em;margin-bottom:4px;font-size:clamp(.46rem,2.25vw,.56rem);line-height:1.35;letter-spacing:.02em;white-space:nowrap}}
      .compact-feed-card{{--feed-card-height:105px;overflow:hidden}}
      .feed-card-grid{{display:grid;grid-auto-flow:column;grid-auto-columns:min(82vw,320px);grid-template-columns:none;overflow-x:auto;overscroll-behavior-inline:contain;scroll-snap-type:x mandatory;padding-bottom:6px;scrollbar-width:thin}}
      .feed-card{{scroll-snap-align:start}}
      .feed-card-media{{flex-basis:56px;width:56px;height:48px}}
      .feed-thumb{{width:56px;height:48px}}
      .signal-feed-card .feed-card-media{{flex-basis:48px;width:48px;height:48px}}
      .signal-feed-card .feed-thumb{{width:48px;height:48px}}
      .feed-card-title{{font-size:.7rem}}
      .zh-feed-card .feed-card-title{{-webkit-line-clamp:2}}
      .zh-feed-card .feed-card-excerpt{{-webkit-line-clamp:1}}
      .feed-text{{font-size:.66rem;-webkit-line-clamp:3}}
      .market-future{{padding:9px 8px}}
      .market-calendar{{white-space:normal;text-align:center;line-height:1.45;width:100%}}
      .fed-title{{margin-left:14px}}
      .fed-stat{{padding:0 14px}}
      .weather-grid{{grid-template-columns:repeat(2,1fr)}}
      .commodities-grid{{grid-template-columns:repeat(3,minmax(0,1fr))}}
      .commodity-item[data-commodity="GOLD"]{{order:1}}
      .commodity-item[data-commodity="SILVER"]{{order:2}}
      .commodity-item[data-commodity="WTI"]{{order:3}}
      .commodity-item[data-commodity="COPPER"]{{order:4}}
      .commodity-item[data-commodity="URANIUM_SPOT"]{{order:5}}
      .commodity-item[data-commodity="DIESEL"]{{order:6}}
      .crypto-grid{{grid-template-columns:repeat(4,1fr)}}
      .fx-row{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px;margin-top:8px}}
      .fx-chip{{padding:9px 4px}}
      .fx-chip .fx-ccy{{font-size:.5rem}}
      .fx-chip .fx-rate{{font-size:.7rem;margin-top:3px}}
      .allocation-section{{grid-template-columns:1fr;gap:14px;padding:18px}}
      .pie-chart{{width:min(100%,250px)}}
      .allocation-kicker{{text-align:center}}
      .allocation-legend,.rec-grid,.weekly-grid,.weekly-points{{grid-template-columns:1fr}}
      .portfolio-summary{{grid-template-columns:repeat(3,1fr)}}
      .totals-row{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 10px}}
      .totals-row .total-item{{text-align:left;min-width:0}}
      .totals-row .total-value{{font-size:1.05rem;white-space:nowrap}}
    }}
    /* fed-mobile-touch-reflow-v2: include zoomed phone desktop-site canvas. */
    @media(max-width:520px),(hover:none) and (max-width:1100px){{#fed-signal-card>summary{{box-sizing:border-box;min-height:44px;flex-wrap:wrap;align-content:center;gap:8px 10px}}#fed-signal-card>summary .fed-title{{flex:1 1 110px}}.fed-stats{{grid-template-columns:repeat(2,minmax(0,1fr))}}.fed-stat{{box-sizing:border-box;padding:12px 14px;justify-content:flex-start}}.fed-stat span,.fed-stat em{{overflow-wrap:anywhere}}.fed-stat b{{white-space:normal;overflow-wrap:anywhere}}.fed-last b,.fed-fomc b{{text-wrap:balance}}.fed-fomc{{padding:12px 14px 12px 18px;margin:0;border-left:0;border-top:1px solid var(--border)}}.fed-prob{{padding:12px 14px;margin:0;border-top:1px solid var(--border)}}.fed-prob b{{display:grid;grid-template-columns:minmax(0,1fr);gap:4px}}.fed-prob i{{white-space:normal;overflow-wrap:anywhere}}}}
    @media(max-width:520px),(hover:none) and (max-width:1100px){{@container(max-width:12rem){{.fed-stats{{grid-template-columns:1fr}}.fed-stat{{border-left:0}}.fed-stat+.fed-stat{{border-top:1px solid var(--border)}}.fed-fomc{{padding-left:18px}}}}}}
    {Path(__file__).with_name('compact-closed.css').read_text()}
  </style>
</head>
<body>
<div class="container">

  <!-- HEADER BRANDING -->
  <div class="header-brand">
    {signal_brand_markup()}
    <div class="signal-tagline" style="margin-top:2px;">{SIGNAL_TAGLINE}</div>
  </div>

  <!-- DATE / GENERATION LINE -->
  <div class="dateline">
    <div class="date">{date_str}</div>
    <!-- removed generated timestamp -->
  </div>

  <!-- ANKI · LOCAL-FIRST CLICK-DAY STREAK -->
  <section class="card anki-quick-row" id="daily-study" aria-label="Anki click-day streak">
    <div class="anki-identity"><span aria-hidden="true">🗂</span><strong>Anki</strong></div>
    <div class="anki-state" aria-live="polite">
      <span class="anki-streak-status" id="anki-streak-status" data-tone="neutral">Start today</span>
      <div class="anki-meta" id="anki-meta"><span id="anki-sync-status">Not synced</span><span class="anki-meta-sep" aria-hidden="true">·</span><details class="anki-sync-control" id="anki-sync-control"><summary id="anki-sync-toggle">connect sync</summary><form class="anki-sync-form" id="anki-sync-form"><label for="anki-sync-pin">Signal PIN</label><input id="anki-sync-pin" name="pin" type="password" inputmode="numeric" autocomplete="current-password" pattern="\\d{{5}}" maxlength="5" placeholder="Signal PIN" required><button type="submit">Connect</button></form></details></div>
    </div>
    <a class="anki-panel-link" id="anki-study-link" href="https://ankiweb.net/decks/" target="_blank" rel="noopener noreferrer" aria-label="Open AnkiWeb">Anki ↗</a>
  </section>

  <!-- PERSONAL COUNTDOWNS -->
  <details class="card signal-accordion countdown-strip daily-signal-card" id="world-tour-card" data-edition="{daily_edition}" data-daily-edition open>
    <summary><span class="card-title">🧭 Flâneur Life</span></summary>
    <div class="signal-accordion-body"><div class="countdown-strip-grid">
      <a class="countdown-item" data-date="2027-01-19" href="https://manontherise.com/retreat" target="_blank" rel="noopener noreferrer" aria-label="Open the Man On The Rise Retreat landing page">
        <div class="countdown-label">MAN ON THE RISE 🏝️</div>
        <div class="countdown-days">{retreat_countdown_text}</div>
        <div class="countdown-date">Jan 19</div>
      </a>
      <div class="countdown-item" data-date="2027-08-20" aria-label="LATAM Adventure countdown">
        <div class="countdown-label">LATAM ADVENTURE 🌎</div>
        <div class="countdown-days">{latam_countdown_text}</div>
        <div class="countdown-date">Aug 20</div>
      </div>
      <a class="countdown-item" data-date="2027-12-09" href="https://wonderfruit.co" target="_blank" rel="noopener noreferrer" aria-label="Open the Wonderfruit website">
        <div class="countdown-label">WONDERFRUIT 2027 🔮</div>
        <div class="countdown-days">{wonderfruit_countdown_text}</div>
        <div class="countdown-date">Dec 9–13 · TBC</div>
      </a>
      <a class="countdown-item" data-date="2027-12-17" href="https://thailand.edc.com/en/" target="_blank" rel="noopener noreferrer" aria-label="Open the EDC Thailand website">
        <div class="countdown-label">EDC 2027 🎡</div>
        <div class="countdown-days">{edc_countdown_text}</div>
        <div class="countdown-date">Dec 17–19</div>
      </a>
    </div></div>
  </details>

  <!-- DAILY MEDITATION + QUOTES (client-side localStorage dedup) -->
  <details class="card signal-accordion daily-signal-card" id="quotes-card" data-edition="{daily_edition}" data-daily-edition open>
    <summary><span class="card-title">📜 Daily Meditation</span></summary>
    <div class="signal-accordion-body">
    <details id="meditation-daily" class="meditation" data-edition="{daily_edition}" data-daily-edition open>
      <summary>
        <div class="meditation-summary-copy"><div class="meditation-title" id="med-title">{daily_meditation_title}</div><div class="meditation-meta" id="med-meta">{daily_meditation_meta}</div></div>

      </summary>
      <div class="meditation-body">
        <div class="meditation-excerpt" id="med-excerpt">{daily_meditation_text}</div>
        <button class="quote-share-trigger" id="med-share-trigger" data-share-kind="meditation" type="button" aria-label="Share this meditation to X" title="Share this meditation to X"><img src="/quote-studio/bolt.svg" alt=""></button>
      </div>
    </details>
    <details class="signal-accordion daily-signal-block" id="quotes-daily" data-edition="{daily_edition}" data-daily-edition open>
      <summary><span class="card-title">Quotes</span></summary>
      <div class="signal-accordion-body daily-signal-body">
      <div class="feed-controls quote-controls">
        <div class="feed-status" id="quote-status">Today's two</div>
        <button class="feed-refresh" id="quote-refresh" type="button" title="Show three new quotes">↻ Refresh</button>
      </div>
      <div id="quote-daily" class="daily-quotes">
        {daily_quotes_html}
      </div></div>
    </details>
    </div>
  </details>
  <dialog class="quote-share-dialog" id="quote-share-dialog" aria-labelledby="quote-share-title"><div class="quote-share-shell">
    <div class="quote-share-head"><div><h2 id="quote-share-title">Share to X?</h2><p>Margin composition · image only</p></div><button class="quote-share-close" id="quote-share-close" type="button" aria-label="Close share dialog">×</button></div>
    <div class="quote-share-layout"><div class="quote-share-preview"><canvas id="quote-share-canvas" width="1600" height="900" aria-label="Share image preview"></canvas><img id="quote-share-bolt-source" src="/quote-studio/bolt.svg" alt="" hidden></div><div class="quote-share-controls"><div class="quote-post-preview" id="quote-post-preview">Image only · opens X</div><button class="quote-share-confirm" id="quote-post-confirm" type="button" disabled>Yes — post to X</button><div class="quote-share-auth" id="quote-post-auth" hidden><label for="quote-post-pin">NOS PIN</label><input id="quote-post-pin" type="password" inputmode="numeric" autocomplete="current-password"><button id="quote-post-auth-button" type="button">Authenticate</button></div><div class="quote-share-status" id="quote-post-status" role="status" aria-live="polite"></div><div class="quote-share-format" role="group" aria-label="Optional image format"><button type="button" data-quote-format="x" aria-pressed="true">X · 1600 × 900</button><button type="button" data-quote-format="story" aria-pressed="false">Story · 1080 × 1920</button></div><button id="quote-share-native" type="button" disabled>Share image…</button><button id="quote-share-download" type="button" disabled>Download PNG</button><button id="quote-share-copy" type="button">Copy text</button><div class="quote-share-status" id="quote-share-status" role="status" aria-live="polite"></div><small class="quote-share-privacy">Yes opens X with this image. You press Post there.</small></div></div>
  </div></dialog>

  <!-- WEATHER + THAILAND NEWS -->
  <details class="card signal-accordion daily-signal-card" id="weather-card" data-edition="{daily_edition}" data-daily-edition open>
    <summary><span class="card-title">🌤 Weather</span></summary>
    <div class="signal-accordion-body"><div class="weather-grid">{weather_html}</div></div>
  </details>

  <!-- WALL STREET TIME + LIVE MARKET PULSE -->
{market_html}

  <!-- COMMODITIES -->
  <div class="card">
    <div class="card-title">🪙 Commodities</div>
    <div class="commodities-grid">
      {comm_html}
    </div>
  </div>

  <!-- CRYPTO — 30% smaller -->
  <div class="card">
    <div class="card-title">🌐 Crypto</div>
    <div class="crypto-grid">
      {crypto_html}
    </div>
  </div>

  <!-- FX RATES — below crypto -->
  <div class="card">
    <div class="card-title">💱 FX Rates — 1 USD =</div>
    <div class="fx-row">
      {fx_rates_html}
    </div>
  </div>

<!-- ZEROHEDGE -->
  <details class="card compact-feed-card signal-accordion" id="zerohedge-card" data-feed-disclosure="v1" open>
    <summary><span class="card-title">📰 ZeroHedge — Top Headlines</span></summary>
    <div class="signal-accordion-body">
    <div class="feed-controls">
      <div class="feed-status" id="news-status">Live pool · latest three</div>
      <button class="feed-refresh" id="news-refresh" onclick="refreshZeroHedge(true)" title="Show the next three live ZeroHedge articles">↻ Refresh</button>
    </div>
    <div id="zerohedge-feed">{zh_html}</div>
    </div>
  </details>

  <!-- SIGNAL FEED -->
  <details class="card compact-feed-card signal-accordion" id="signal-feed-card" data-feed-disclosure="v1" open>
    <summary><span class="card-title">📡 Signal Feed — Top 3 by Engagement</span></summary>
    <div class="signal-accordion-body">
    <div class="feed-controls">
      <div class="feed-status" id="feed-status">Loading…</div>
      <button class="feed-refresh" id="signal-refresh" onclick="refreshSignals(true)" title="Show the next three ranked signals matching your criteria">↻ Refresh</button>
    </div>
    <div id="signal-feed">
      <div class="feed-loading">Fetching signals</div>
    </div>
    </div>
  </details>

  <script>
  (function() {{
    let signalPool = [];
    let zhPool = {json.dumps(zh_news)};
    let signalCursor = 0;
    let zhCursor = 0;

    function timeAgo(iso) {{
      const d = new Date(iso);
      const diff = (Date.now() - d.getTime()) / 1000;
      if (diff < 60) return Math.floor(diff) + 's ago';
      if (diff < 3600) return Math.floor(diff/60) + 'm ago';
      if (diff < 86400) return Math.floor(diff/3600) + 'h ago';
      return Math.floor(diff/86400) + 'd ago';
    }}

    function fmtNum(n) {{
      if (!n) return '0';
      if (n >= 1000) return (n/1000).toFixed(1) + 'k';
      return String(n);
    }}

    function escHtml(s) {{
      return String(s ?? '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');
    }}

    const ZEROHEDGE_TITLE_CHAR_LIMIT = {ZEROHEDGE_TITLE_CHAR_LIMIT};
    const ZEROHEDGE_EXCERPT_CHAR_LIMIT = {ZEROHEDGE_EXCERPT_CHAR_LIMIT};
    function normalizeArticleText(value) {{
      let text = String(value || '');
      for (let i = 0; i < 8; i++) {{
        const doc = new DOMParser().parseFromString(text, 'text/html');
        doc.querySelectorAll('script,style').forEach(el => el.remove());
        const next = doc.body.textContent;
        if (next === text) break;
        text = next;
      }}
      return text.replace(/\\s+/g, ' ').trim();
    }}
    function truncateWordSafe(value, limit) {{
      const text = String(value ?? '').replace(/\\s+/g, ' ').trim();
      const points = Array.from(text);
      if (points.length <= limit) return text;
      let clipped = points.slice(0, Math.max(0, limit - 1)).join('').trimEnd();
      const boundary = clipped.search(/\\s+\\S*$/u);
      if (boundary > 0) clipped = clipped.slice(0, boundary).trimEnd();
      return clipped + '…';
    }}

    function safeExternalUrl(value, allowedHosts) {{
      try {{
        const url = new URL(String(value || ''));
        return url.protocol === 'https:' && allowedHosts.includes(url.hostname) ? url.href : '';
      }} catch (_) {{
        return '';
      }}
    }}

    function safeImageUrl(value, source) {{
      const hosts = source === 'x' ? ['pbs.twimg.com'] : ['assets.zerohedge.com', 'cms.zerohedge.com'];
      return safeExternalUrl(value, hosts);
    }}

    function imageMarkup(item, source) {{
      const image = safeImageUrl(source === 'x' ? item.media_url : item.image, source);
      if (!image) return '';
      const alt = source === 'x' ? (item.media_alt || 'Attached post media') : (item.image_alt || '');
      return `<div class="feed-card-media"><img class="feed-thumb" src="${{escHtml(image)}}" alt="${{escHtml(alt)}}" width="${{source === 'x' ? 64 : 80}}" height="${{source === 'x' ? 48 : 60}}" loading="lazy" decoding="async"></div>`;
    }}

    function wireImageFallbacks(container) {{
      container.querySelectorAll('img.feed-thumb').forEach(img => {{
        const removeBrokenMedia = () => {{
          const media = img.closest('.feed-card-media');
          if (media) media.remove();
        }};
        if (img.complete && !img.naturalWidth) removeBrokenMedia();
        else img.addEventListener('error', removeBrokenMedia, {{ once: true }});
      }});
    }}

    function sortBySlot(posts) {{
      return [...posts].sort((a, b) => (a.slot_order || 99) - (b.slot_order || 99));
    }}

    function nextBatch(pool, cursor, size) {{
      if (!pool.length) return {{ items: [], cursor: 0 }};
      const items = [];
      for (let i = 0; i < Math.min(size, pool.length); i++) items.push(pool[(cursor + i) % pool.length]);
      return {{ items, cursor: (cursor + items.length) % pool.length }};
    }}

    function renderFeed(posts) {{
      const container = document.getElementById('signal-feed');
      if (!posts.length) {{
        container.innerHTML = '<div class="feed-empty">No recent posts found. Try refreshing.</div>';
        return;
      }}
      container.innerHTML = '<div class="feed-card-grid">' + posts.map(p => {{
        const postUrl = safeExternalUrl(p.url, ['x.com', 'www.x.com', 'twitter.com', 'www.twitter.com']);
        const profileUrl = safeExternalUrl('https://x.com/' + String(p.handle || '').replace(/^@/, ''), ['x.com']);
        const media = imageMarkup(p, 'x');
        const metrics = [];
        if (Number.isFinite(Number(p.views)) && Number(p.views) > 0) metrics.push('◉ ' + fmtNum(Number(p.views)) + ' views');
        if (Number.isFinite(Number(p.likes)) && Number(p.likes) > 0) metrics.push('♡ ' + fmtNum(Number(p.likes)));
        if (Number.isFinite(Number(p.retweets)) && Number(p.retweets) > 0) metrics.push('↻ ' + fmtNum(Number(p.retweets)));
        return `
        <article class="feed-card signal-feed-card${{media ? '' : ' feed-card--text-only'}}">
          <a class="feed-handle" href="${{escHtml(profileUrl)}}" target="_blank" rel="noopener">@${{escHtml(p.handle)}}</a>
          <div class="feed-card-body">${{media}}<div class="feed-card-copy"><div class="feed-text">${{escHtml(p.text)}}</div></div></div>
          <div class="feed-metrics"><time datetime="${{escHtml(p.createdAt)}}" title="${{escHtml(p.createdAt)}}">${{escHtml(timeAgo(p.createdAt))}}</time><span>${{metrics.length ? metrics.map(escHtml).join(' · ') : 'Public metrics unavailable'}}</span>${{postUrl ? `<a class="feed-link" href="${{escHtml(postUrl)}}" target="_blank" rel="noopener">View on X →</a>` : ''}}</div>
        </article>`;
      }}).join('') + '</div>';
      wireImageFallbacks(container);
    }}

    function renderZeroHedge(items) {{
      const container = document.getElementById('zerohedge-feed');
      container.innerHTML = '<div class="feed-card-grid">' + items.map(item => {{
        const articleUrl = safeExternalUrl(item.url, ['zerohedge.com', 'www.zerohedge.com']);
        const media = imageMarkup(item, 'zerohedge');
        const fullTitle = String(item.title || 'Untitled article').replace(/\\s+/g, ' ').trim();
        const title = truncateWordSafe(item.title, ZEROHEDGE_TITLE_CHAR_LIMIT);
        const excerpt = truncateWordSafe(normalizeArticleText(item.excerpt), ZEROHEDGE_EXCERPT_CHAR_LIMIT);
        return `
        <article class="feed-card zh-feed-card${{media ? '' : ' feed-card--text-only'}}" data-title-limit="${{ZEROHEDGE_TITLE_CHAR_LIMIT}}" data-excerpt-limit="${{ZEROHEDGE_EXCERPT_CHAR_LIMIT}}">
          <div class="feed-card-body"><div class="zh-story-header">${{media}}<div class="feed-card-copy">
            ${{articleUrl ? `<a href="${{escHtml(articleUrl)}}" class="feed-card-title" target="_blank" rel="noopener" title="${{escHtml(fullTitle)}}" aria-label="${{escHtml(fullTitle)}}">${{escHtml(title)}}</a>` : `<span class="feed-card-title" title="${{escHtml(fullTitle)}}" aria-label="${{escHtml(fullTitle)}}">${{escHtml(title)}}</span>`}}
          </div></div>
            ${{excerpt ? `<p class="feed-card-excerpt">${{escHtml(excerpt)}}</p>` : ''}}
          </div>
          ${{articleUrl ? `<a class="feed-card-source" href="${{escHtml(articleUrl)}}" target="_blank" rel="noopener">ZeroHedge →</a>` : ''}}
        </article>`;
      }}).join('') + '</div>';
      wireImageFallbacks(container);
    }}

    async function refreshSignals(force) {{
      const status = document.getElementById('feed-status');
      const button = document.getElementById('signal-refresh');
      button.disabled = true;
      status.textContent = force ? 'Finding next three signals…' : 'Loading ranked signal pool…';
      try {{
        const signalResponse = await fetch('/feed.json?_=' + Date.now(), {{ cache: 'no-store' }});
        if (!signalResponse.ok) throw new Error('Signal HTTP ' + signalResponse.status);
        const signalJson = await signalResponse.json();
        if (!signalJson.ok || !Array.isArray(signalJson.posts) || signalJson.posts.length < 3) throw new Error(signalJson.error || 'Signal pool must contain at least 3 posts');
        if (!signalJson.fetchedAt || Date.now() - Date.parse(signalJson.fetchedAt) > 86400000) throw new Error('last successful retrieval is older than 24h');
        signalJson.posts = signalJson.posts.filter(p => Date.now() - Date.parse(p.createdAt) <= 86400000 && Date.parse(p.createdAt) <= Date.now());
        if (signalJson.posts.length < 3) throw new Error('fewer than three posts remain in the 24h window');
        signalPool = sortBySlot(signalJson.posts);

        const signalBatch = nextBatch(signalPool, signalCursor, 3);
        signalCursor = signalBatch.cursor;
        renderFeed(signalBatch.items);

        const fetchedAt = new Date(signalJson.fetchedAt || 0);
        const ageMin = Math.floor((Date.now() - fetchedAt.getTime()) / 60000);
        const ageStr = ageMin < 2 ? 'just now' : ageMin < 60 ? ageMin + 'm ago' : Math.floor(ageMin/60) + 'h ago';
        status.textContent = '3 of ' + signalPool.length + ' ranked signals · retrieved ' + ageStr + (signalJson.status === 'partial' ? ' · PARTIAL ' + signalJson.diagnostics.accountsSucceeded + '/16 accounts' : ' · 16/16 accounts');
      }} catch(err) {{
        signalPool = [];
        document.getElementById('signal-feed').innerHTML = '<div class="feed-empty">No current ranked posts available. Older cached posts are not shown.</div>';
        status.textContent = 'X unavailable · ' + err.message;
      }} finally {{
        button.disabled = false;
      }}
    }}

    async function refreshZeroHedge(force) {{
      const newsStatus = document.getElementById('news-status');
      const button = document.getElementById('news-refresh');
      button.disabled = true;
      newsStatus.textContent = force ? 'Finding next three articles…' : 'Loading live article pool…';
      try {{
        const response = await fetch('/api/zerohedge?_=' + Date.now(), {{ cache: 'no-store' }});
        if (!response.ok) throw new Error('ZeroHedge HTTP ' + response.status);
        const json = await response.json();
        if (json.ok && json.articles?.length) zhPool = json.articles;
        const batch = nextBatch(zhPool, zhCursor, 3);
        zhCursor = batch.cursor;
        renderZeroHedge(batch.items);
        newsStatus.textContent = batch.items.length + ' of ' + zhPool.length + ' live articles' + (json.status === 'partial' ? ' · some intros unavailable' : '');
      }} catch(err) {{
        newsStatus.textContent = 'Keeping current headlines';
      }} finally {{
        button.disabled = false;
      }}
    }}
    window.refreshSignals = refreshSignals;
    window.refreshZeroHedge = refreshZeroHedge;
    const initializeFeeds = () => {{
      wireImageFallbacks(document.getElementById('zerohedge-feed'));
      return Promise.all([refreshSignals(false), refreshZeroHedge(false)]);
    }};
    document.readyState === 'loading'
      ? document.addEventListener('DOMContentLoaded', initializeFeeds)
      : initializeFeeds();
  }})();
  </script>

  <!-- PORTFOLIO removed — now at /portfolio -->

  <!-- WEEKLY ASYMMETRIC IDEAS -->
  <details class="card signal-accordion compact-market-accordion" id="weekly-asymmetric-ideas" data-edition="{weekly_as_of}" {'open' if open_early_week(now) else ''}>
    <summary><span class="card-title"><span class="section-bolt compact-peer-icon" aria-hidden="true">&#x26A1;&#xFE0E;</span> <span class="compact-peer-label">Weekly Asymmetry</span></span><span class="accordion-score">{weekly_updated}</span></summary>
    <div class="signal-accordion-body">{f'<div class="weekly-meta">{weekly_note}</div>' if weekly_note else ''}<div class="weekly-grid">{weekly_rows}</div></div>
  </details>

  <!-- CATALYSTS — Top 5 only, fresh news highlighted -->
  <details class="card signal-accordion compact-market-accordion" id="catalysts-card" data-edition="{weekly_edition}" data-fingerprint="{catalyst_fingerprint}" data-items="{catalyst_ids_attr}" {'open' if open_early_week(now) else ''}>
    <summary><span class="card-title"><span class="compact-peer-icon">🔍</span> <span class="compact-peer-label">Catalysts · Top 5 Holdings</span></span><span class="catalyst-unread" id="catalyst-unread" hidden>✉ New</span><span class="accordion-score">Updated on {weekly_updated_label}</span></summary>
    <div class="signal-accordion-body">{cats_html}</div>
  </details>

  <!-- FED SIGNAL — intentionally lower because it updates less often -->
{fed_html}

  <!-- TRADING BOOKS — placed above slower-changing Currently section -->
  {poly_html}

{alpaca_html}


  <!-- THAILAND NEWS -->
  <details class="card signal-accordion daily-signal-card" id="thailand-news-card" data-edition="{daily_edition}" data-daily-edition open>
    <summary><span class="card-title"><span class="compact-peer-icon">🇹🇭</span> <span class="compact-peer-label">Thailand</span></span></summary>
    <div class="signal-accordion-body">
      <h3 class="thai-news-header">Thailand Expat Brief · Visa, Safety, Scandals</h3>
      <div id="thai-news-feed" class="compact-feed-card thai-news-feed">{bkk_html}</div>
    </div>
  </details>

  <!-- Daily Motivation merged into single Quote of the Day -->

  <!-- TOP 5 ECONOMIES -->
  {eco_html}

{latest_novaire_html}

{google_tasks_html}

  <!-- FOOTER BRANDING -->
  <div class="footer">
    {signal_brand_markup()}
    <div class="footer-tagline signal-tagline">{SIGNAL_TAGLINE}</div>
    <div class="eco-links">
      <a href="https://novaireink.com" class="eco-link">Novaire Ink</a>
      <a href="https://evolution-fund.vercel.app" class="eco-link">Evolution Fund</a>
    </div>
    <div class="footer-powered">Powered by <a href="https://novairecito.com" aria-label="Open Novairecito OS">Novairecito OS</a></div>
    <div class="footer-wizphil"><a href="https://share.wizard001.com/the-wisdom-of-peirce-cd5a8041d065c9cbfd9c4bd4e9f51137c5e1/" target="_blank" rel="noopener" aria-label="Open Wizard Philosophy"><span aria-hidden="true">📖</span> Wizard Philosophy</a></div>
    <div class="footer-sub">Live data · Updated every 2 hours · 24/7</div>
  </div>

</div>

<!-- CLIENT-SIDE JS: Quote dedup + Holdings toggle + Recs rotation -->
<script>
// ── Quote arrays (30+ per category) ──
const QUOTES_INVESTING = {QUOTES_JS_INVESTING};
const QUOTES_PSYCHOLOGY = {QUOTES_JS_PSYCHOLOGY};
const DAILY_MEDITATION = {daily_meditation_js};
const DAILY_QUOTE = {daily_quote_js};
const DAILY_QUOTES = {daily_quotes_js};
const DAILY_QUOTE_TYPE = {json.dumps(daily_quote_type)};
const TWEET_TEMPLATES = {TWEET_TEMPLATES_JS};

function rememberEditionAccordion(cardId, storageKey) {{
  const card = document.getElementById(cardId);
  if (!card) return;
  const edition = card.dataset.edition;
  card.dataset.editionStateKey = storageKey;
  try {{
    let saved = null;
    try {{ saved = JSON.parse(localStorage.getItem(storageKey) || 'null'); }} catch (e) {{}}
    if (saved && saved.edition === edition && typeof saved.open === 'boolean') card.open = saved.open;
    else card.open = true;
    card.addEventListener('toggle', function() {{
      localStorage.setItem(storageKey, JSON.stringify({{
        edition: card.dataset.edition,
        open: card.open
      }}));
    }});
  }} catch (e) {{ card.open = true; }}
}}

rememberEditionAccordion('economies-card', 'nv_economies_state');
rememberEditionAccordion('weekly-asymmetric-ideas', 'nv_weekly_ideas_state');
rememberEditionAccordion('world-tour-card', 'nv_world_tour_state');
rememberEditionAccordion('quotes-card', 'nv_meditation_card_state');
rememberEditionAccordion('meditation-daily', 'nv_meditation_state');
rememberEditionAccordion('quotes-daily', 'nv_quotes_state');
rememberEditionAccordion('weather-card', 'nv_weather_state');
rememberEditionAccordion('thailand-news-card', 'nv_thailand_news_state');

function rememberFixedAccordion(cardId, storageKey) {{
  const card = document.getElementById(cardId);
  if (!card) return;
  try {{
    const saved = localStorage.getItem(storageKey);
    if (saved === 'open' || saved === 'closed') card.open = saved === 'open';
    card.addEventListener('toggle', function() {{
      localStorage.setItem(storageKey, card.open ? 'open' : 'closed');
    }});
  }} catch (e) {{}}
}}

rememberFixedAccordion('catalysts-card', 'nv_catalysts_state');
rememberFixedAccordion('fed-signal-card', 'nv_fed_signal_state');
rememberFixedAccordion('polymarket-card', 'nv_polymarket_state');
rememberFixedAccordion('darvas-card', 'nv_alpaca_state');
rememberFixedAccordion('zerohedge-card', 'nv_zerohedge_state');
rememberFixedAccordion('signal-feed-card', 'nv_signal_feed_state');

function scheduleBangkokDailyReset() {{
  const now = new Date();
  const nextBoundary = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate() + 1);
  window.setTimeout(function() {{
    const edition = new Date().toISOString().slice(0, 10);
    document.querySelectorAll('details[data-daily-edition]').forEach(function(card) {{
      card.dataset.edition = edition;
      card.open = true;
      const storageKey = card.dataset.editionStateKey;
      if (storageKey) {{
        try {{ localStorage.setItem(storageKey, JSON.stringify({{edition: edition, open: true}})); }} catch (e) {{}}
      }}
    }});
    scheduleBangkokDailyReset();
  }}, Math.max(1000, nextBoundary - Date.now() + 100));
}}
scheduleBangkokDailyReset();

(function initDailyStudy() {{
  const STUDY_API='/api/study-streak',AUTH_API='/api/study-auth',LOCAL_KEY='nv_anki_click_dates_v1',META_KEY='nv_anki_click_coverage_v1',START='2026-10-21';
  const ankiLink=document.getElementById('anki-study-link'),form=document.getElementById('anki-sync-form');
  if(!ankiLink||!form)return;
  const streakStatus=document.getElementById('anki-streak-status'),syncStatus=document.getElementById('anki-sync-status'),syncControl=document.getElementById('anki-sync-control'),pin=document.getElementById('anki-sync-pin'),connect=form.querySelector('button');
  let memoryDates=[],coverage={{firstObserved:null,canonical:false}},storageOk=true;
  function bangkokDate(now=new Date()){{const parts=new Intl.DateTimeFormat('en-US',{{timeZone:'Asia/Bangkok',year:'numeric',month:'2-digit',day:'2-digit'}}).formatToParts(now),out={{}};parts.forEach(part=>{{if(part.type!=='literal')out[part.type]=part.value}});return out.year+'-'+out.month+'-'+out.day}}
  function shift(date,amount){{const value=new Date(date+'T00:00:00Z');value.setUTCDate(value.getUTCDate()+amount);return value.toISOString().slice(0,10)}}
  function validDate(date,today){{if(typeof date!=='string'||!/^\d{{4}}-\d{{2}}-\d{{2}}$/.test(date)||date<START||date>today)return false;try{{return new Date(date+'T00:00:00Z').toISOString().slice(0,10)===date}}catch(error){{return false}}}}
  function writeCoverage(){{try{{localStorage.setItem(META_KEY,JSON.stringify(coverage));storageOk=true}}catch(error){{storageOk=false}}}}
  function readLocal(){{const today=bangkokDate();let raw,metaRaw;try{{raw=localStorage.getItem(LOCAL_KEY);metaRaw=localStorage.getItem(META_KEY);storageOk=true}}catch(error){{storageOk=false;coverage.firstObserved=coverage.firstObserved||memoryDates[0]||today;return memoryDates.slice()}}try{{const parsed=JSON.parse(raw||'[]');memoryDates=[...new Set((Array.isArray(parsed)?parsed:[]).filter(date=>validDate(date,today)))].sort()}}catch(error){{memoryDates=[]}}try{{const parsedMeta=JSON.parse(metaRaw||'null');if(parsedMeta&&validDate(parsedMeta.firstObserved,today))coverage={{firstObserved:parsedMeta.firstObserved,canonical:parsedMeta.canonical===true}};else coverage={{firstObserved:memoryDates[0]||today,canonical:false}}}}catch(error){{coverage={{firstObserved:memoryDates[0]||today,canonical:false}}}}writeCoverage();return memoryDates.slice()}}
  function writeLocal(dates){{memoryDates=[...new Set(dates)].sort();try{{localStorage.setItem(LOCAL_KEY,JSON.stringify(memoryDates));storageOk=true}}catch(error){{storageOk=false}}}}
  function summary(dates,today=bangkokDate()){{const clicks=new Set(dates.filter(date=>validDate(date,today))),todayClicked=clicks.has(today),firstKnown=validDate(coverage.firstObserved,today)?coverage.firstObserved:today;let cursor=todayClicked?today:shift(today,-1),streak=0;while(clicks.has(cursor)){{streak+=1;cursor=shift(cursor,-1)}}let missedDays=0;if(!todayClicked){{cursor=shift(today,-1);while(cursor>=firstKnown&&!clicks.has(cursor)){{missedDays+=1;cursor=shift(cursor,-1)}}}}return{{todayClicked,streak,missedDays}}}}
  function render(data,source){{
    const days=Number(data.streak)||0,missed=Number(data.missedDays)||0;
    if(data.todayClicked){{streakStatus.textContent=days+' day'+(days===1?'':'s')+' streak';streakStatus.dataset.tone='positive'}}
    else if(missed>0){{streakStatus.textContent=missed+' day'+(missed===1?'':'s')+' missed · restart today';streakStatus.dataset.tone=missed>=3?'urgent':missed===2?'positive':'warn'}}
    else if(days>0){{streakStatus.textContent=days+' day'+(days===1?'':'s')+' streak';streakStatus.dataset.tone='positive'}}
    else{{streakStatus.textContent='Start today';streakStatus.dataset.tone='neutral'}}
    syncStatus.textContent=source==='synced'?'Private · synced':source==='public'?'Clicks count · history private':source==='offline'?(memoryDates.length?'Saved locally · sync offline':'Not synced · sync offline'):!storageOk?'This tab only · storage blocked':memoryDates.length?'Saved locally · not synced':'Not synced';
    syncControl.hidden=source==='synced';const metaLine=document.getElementById('anki-meta');if(metaLine)metaLine.hidden=source==='synced';
  }}
  function localRender(source='local'){{render(summary(memoryDates),source)}}
  let publicSummary=null;
  function adoptPublic(data){{if(data.today!==bangkokDate())return localRender();publicSummary={{todayClicked:data.todayClicked===true,streak:Number(data.streak)||0,missedDays:Number(data.missedDays)||0}};publicRender()}}
  function publicRender(){{const today=bangkokDate(),s=publicSummary;if(memoryDates.includes(today)&&!s.todayClicked)render({{todayClicked:true,streak:s.missedDays>0?1:s.streak+1,missedDays:0}},'public');else render(s,'public')}}
  function adoptCanonical(data){{const today=bangkokDate(),dates=Array.isArray(data.clickDates)?data.clickDates:memoryDates;writeLocal(dates);coverage={{firstObserved:validDate(data.startedAt,today)?data.startedAt:(dates[0]||today),canonical:true}};writeCoverage();render(data,'synced')}}
  async function post(action){{const response=await fetch(STUDY_API,{{method:'POST',credentials:'same-origin',cache:'no-store',keepalive:action==='click',headers:{{'Content-Type':'application/json',Accept:'application/json'}},body:JSON.stringify({{action,localDates:memoryDates}})}}),data=await response.json().catch(()=>({{}}));if(!response.ok)throw Object.assign(new Error(data.error||'Private sync unavailable.'),{{status:response.status}});if(data.access==='public-read')adoptPublic(data);else adoptCanonical(data);return data}}
  async function loadSync(){{
    try{{const response=await fetch(STUDY_API,{{credentials:'same-origin',cache:'no-store',headers:{{Accept:'application/json'}}}});if(response.status===401){{localRender();return}}const data=await response.json().catch(()=>({{}}));if(!response.ok)throw new Error(data.error||'Private sync unavailable.');if(data.access==='public-read'){{adoptPublic(data);if(memoryDates.includes(bangkokDate())&&!data.todayClicked)await post('click');return}}const remote=Array.isArray(data.clickDates)?data.clickDates:[],missing=memoryDates.some(date=>!remote.includes(date));if(missing){{writeLocal([...remote,...memoryDates]);await post('merge')}}else adoptCanonical(data)}}catch(error){{localRender('offline')}}
  }}
  async function recordClick(){{const today=bangkokDate();if(!memoryDates.includes(today))writeLocal([...memoryDates,today]);if(publicSummary)publicRender();else localRender();try{{await post('click')}}catch(error){{if(error.status===401&&publicSummary)publicRender();else localRender(error.status===401?'local':'offline')}}}}
  readLocal();localRender();
  ankiLink.addEventListener('click',function(){{void recordClick()}});
  form.addEventListener('submit',async function(event){{
    event.preventDefault();connect.disabled=true;syncStatus.textContent='Connecting…';
    try{{const response=await fetch(AUTH_API,{{method:'POST',credentials:'same-origin',cache:'no-store',headers:{{'Content-Type':'application/json',Accept:'application/json'}},body:JSON.stringify({{pin:pin.value}})}});pin.value='';const data=await response.json().catch(()=>({{}}));if(!response.ok)throw new Error(data.error||'Unable to connect.');syncControl.open=false;await loadSync()}}catch(error){{localRender();syncStatus.textContent=error.message||'Unable to connect'}}finally{{connect.disabled=false}}
  }});
  void loadSync();
}})();

function meditationSchedule(quotes) {{
  const hash = value => [...value].reduce((a, c) => Math.imul(a ^ c.charCodeAt(0), 16777619) >>> 0, 2166136261);
  const groups = new Map();
  quotes.forEach(item => {{ if (!groups.has(item.author)) groups.set(item.author, []); groups.get(item.author).push(item); }});
  groups.forEach(items => items.sort((a, b) => hash(a.id) - hash(b.id)));
  const ordered = [];
  while ([...groups.values()].some(items => items.length)) {{
    const previous = ordered[ordered.length - 1];
    let authors = [...groups.entries()].filter(([author, items]) => items.length && (!previous || author !== previous.author));
    authors.sort((a, b) => b[1].length - a[1].length || hash(a[0] + ':' + ordered.length) - hash(b[0] + ':' + ordered.length));
    let chosen = null;
    for (const [, items] of authors) {{
      chosen = items.find(item => !previous || item.theme !== previous.theme);
      if (chosen) break;
    }}
    if (!chosen) chosen = authors[0][1][0];
    ordered.push(chosen);
    groups.get(chosen.author).splice(groups.get(chosen.author).indexOf(chosen), 1);
  }}
  return ordered;
}}

function getQuoteForToday(storageKey, quotes, edition) {{
  const schedule = meditationSchedule(quotes);
  const epochDay = Math.floor(Date.parse(edition + 'T00:00:00Z') / 86400000);
  const selected = schedule[((epochDay % schedule.length) + schedule.length) % schedule.length];
  try {{
    const historyKey = 'nv_' + storageKey + '_history_v2';
    let history = JSON.parse(localStorage.getItem(historyKey) || '[]').filter(item => item && item.edition !== edition);
    history.push({{edition: edition, id: selected.id, author: selected.author, theme: selected.theme}});
    localStorage.setItem(historyKey, JSON.stringify(history.slice(-Math.min(90, schedule.length))));
  }} catch (e) {{}}
  return selected;
}}

(function renderDailyMeditation() {{
  const meditation = document.getElementById('meditation-daily');
  const meditationCard = document.getElementById('quotes-card');
  const today = meditationCard.dataset.edition;
  const m = DAILY_MEDITATION;
  document.getElementById('med-title').textContent = m.work;
  let provenance = m.kind === 'excerpt' ? 'Original excerpt' : 'Editorial reflection';
  if (m.excerptType === 'quotation') provenance = 'Sourced quote';
  if (m.excerptType === 'direct_quote') provenance = 'quoted in Will Durant, ' + m.work + (m.attributionQualifier ? ' · ' + m.attributionQualifier : '');
  else if (m.excerptType === 'book_excerpt' && m.subject) provenance = 'on ' + m.subject + ' · Book excerpt';
  document.getElementById('med-meta').textContent = m.author + ' · ' + m.section + ' · ' + provenance;
  document.getElementById('med-excerpt').textContent = m.text;
  const medExcerpt = document.getElementById('med-excerpt');
  medExcerpt.dataset.shareAuthor = m.author || '';
  medExcerpt.dataset.shareSource = m.excerptType === 'direct_quote'
    ? 'quoted in Will Durant, ' + m.work
    : [m.work, (m.section || '').replace(/\\b[ivxlc]+\\b/gi, r => r.toUpperCase())].filter(Boolean).join(' · ');

}})();



(function rememberAccordionPreferences() {{
  document.querySelectorAll('details.signal-accordion[id]:not([data-edition])').forEach(function(card) {{
    const key = 'nv_accordion_state_' + card.id;
    try {{
      const saved = localStorage.getItem(key);
      if (saved === 'open' || saved === 'closed') card.open = saved === 'open';
      card.addEventListener('toggle', function() {{
        localStorage.setItem(key, card.open ? 'open' : 'closed');
      }});
    }} catch (e) {{}}
  }});
}})();

(function renderQuotes() {{
  DAILY_QUOTES.forEach(function(q, i) {{
    const sfx = i === 0 ? '' : String(i + 1);
    const type = document.getElementById('qt' + sfx + '-type'), text = document.getElementById('qt' + sfx + '-text'), auth = document.getElementById('qt' + sfx + '-auth');
    if (!type || !text || !auth) return;
    type.textContent = q.category;
    text.textContent = '\\u201c' + q.text + '\\u201d';
    auth.textContent = '\\u2014 ' + q.author;
  }});
}})();

(function quoteRefresh() {{
  const btn = document.getElementById('quote-refresh'), box = document.getElementById('quote-daily'), status = document.getElementById('quote-status');
  if (!btn || !box) return;
  const edition = (document.getElementById('quotes-daily') || {{dataset: {{}}}}).dataset.edition || '';
  const KEY = 'nv_quote_refresh_v1';
  let pool = null, used = new Set(DAILY_QUOTES.map(q => q.id));
  function render(list) {{
    box.replaceChildren();
    list.forEach(q => {{
      const item = document.createElement('div'); item.className = 'quote daily-quote-item'; item.dataset.quoteId = q.id;
      const row = document.createElement('div'); row.className = 'quote-share-row';
      const copy = document.createElement('div'); copy.className = 'quote-share-copy';
      const type = document.createElement('div'); type.className = 'quote-type'; type.textContent = q.category;
      const text = document.createElement('div'); text.className = 'quote-text'; text.textContent = '\u201c' + q.text + '\u201d';
      const auth = document.createElement('div'); auth.className = 'quote-author'; auth.textContent = '\u2014 ' + q.author;
      copy.append(type, text, auth);
      const share = document.createElement('button'); share.className = 'quote-share-trigger'; share.type = 'button'; share.dataset.shareKind = 'quote';
      share.setAttribute('aria-label', 'Share this quote to X'); share.title = 'Share this quote to X';
      const img = document.createElement('img'); img.src = '/quote-studio/bolt.svg'; img.alt = ''; share.append(img);
      row.append(copy, share); item.append(row); box.append(item);
    }});
  }}
  async function load() {{
    if (pool) return pool;
    const r = await fetch('/data/quote-pool.json', {{cache: 'force-cache'}});
    if (!r.ok) throw new Error('pool');
    pool = (await r.json()).quotes.filter(q => q && q.text && q.author);
    return pool;
  }}
  function pick(list, n) {{
    let fresh = list.filter(q => !used.has(q.id));
    if (fresh.length < n) {{ used = new Set(); fresh = list.slice(); }}
    const out = [], authors = new Set();
    while (out.length < n && fresh.length) {{
      const i = Math.floor(Math.random() * fresh.length), q = fresh.splice(i, 1)[0];
      if (authors.has(q.author) && fresh.length > n) continue;
      authors.add(q.author); used.add(q.id); out.push(q);
    }}
    return out;
  }}
  try {{
    const saved = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (saved && saved.edition === edition && Array.isArray(saved.quotes) && saved.quotes.length) {{
      render(saved.quotes); (saved.used || []).forEach(id => used.add(id));
      status.textContent = 'Refreshed · ' + saved.quotes.length + ' new';
    }}
  }} catch (e) {{}}
  btn.addEventListener('click', async function() {{
    btn.disabled = true; status.textContent = 'Loading…';
    try {{
      const list = pick(await load(), 3);
      render(list);
      status.textContent = 'Refreshed · ' + list.length + ' new';
      try {{ localStorage.setItem(KEY, JSON.stringify({{edition, quotes: list, used: [...used].slice(-600)}})); }} catch (e) {{}}
    }} catch (e) {{ status.textContent = 'Refresh unavailable'; }}
    finally {{ btn.disabled = false; }}
  }});
}})();

(function loadInkReaders() {{
  fetch('https://novaireink.com/api/article-views?slug=when-you-dont-write')
    .then(function(r) {{ return r.ok ? r.json() : Promise.reject(); }})
    .then(function(data) {{
      const el = document.getElementById('ink-unique-views');
      if (el) el.textContent = Number(data.uniqueViews || 0).toLocaleString();
    }}).catch(function() {{}});
}})();

// Fresh Google Tasks on every page load. The scheduled snapshot remains visible
// if Google is unavailable; no client-side completion mutates the real task list.
!function(){{
  const card=document.getElementById('google-daily-tasks-card');
  if(!card)return;
  const endpoint=card.dataset.liveEndpoint,list=card.querySelector('.google-task-list'),score=card.querySelector('.accordion-score'),sync=card.querySelector('.google-task-sync'),mode=card.querySelector('.google-task-mode');
  if(!endpoint||!list||!score||!sync)return;
  const scheduledSync=sync.textContent;
  const render=tasks=>{{
    list.replaceChildren();
    if(!tasks.length){{const empty=document.createElement('li');empty.className='google-task-empty';empty.textContent='No incomplete tasks in Daily.';list.append(empty);}}
    tasks.forEach((title,index)=>{{const row=document.createElement('li'),rank=document.createElement('span'),copy=document.createElement('span');rank.className='google-task-number';rank.textContent=String(index+1).padStart(2,'0');copy.className='google-task-title';copy.textContent=title;row.append(rank,copy);list.append(row);}});
    score.textContent=tasks.length+' incomplete';
  }};
  fetch(endpoint+'?refresh='+Date.now(),{{cache:'no-store',headers:{{Accept:'application/json'}}}}).then(async response=>{{
    const data=await response.json();
    if(!response.ok||!data.ok||data.listTitle!=='Daily'||!Array.isArray(data.tasks)||!data.fetchedAt)throw new Error('live tasks unavailable');
    const tasks=data.tasks.filter(title=>typeof title==='string'&&title.trim()).slice(0,5);
    render(tasks);
    const stamp=new Intl.DateTimeFormat('en-US',{{timeZone:'Asia/Bangkok',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false}}).format(new Date(data.fetchedAt));
    sync.textContent='Google Tasks · Live '+stamp+' BKK';card.dataset.taskRefresh='live';
    if(mode)mode.lastChild.textContent='Live on every load';
  }}).catch(()=>{{card.dataset.taskRefresh='stale';sync.textContent='Live refresh unavailable · showing scheduled snapshot · '+scheduledSync.toLowerCase();if(mode)mode.lastChild.textContent='Scheduled snapshot';}});
}}();

// Recommendations are now server-side rendered (live trending data)
</script>
<script>
// Live world clocks
!function(){{var u=function(){{document.querySelectorAll(".live-clock").forEach(function(e){{var z=e.getAttribute("data-tz");if(z){{try{{e.textContent=new Intl.DateTimeFormat("en-GB",{{timeZone:z,hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"}}).format(new Date());return}}catch(_){{}}}}var o=parseInt(e.getAttribute("data-tz-offset"))||0,n=new Date,t=n.getTime()+n.getTimezoneOffset()*6e4,l=new Date(t+o*36e5);e.textContent=String(l.getHours()).padStart(2,"0")+":"+String(l.getMinutes()).padStart(2,"0")+":"+String(l.getSeconds()).padStart(2,"0")}})}}; u(); setInterval(u,1e3)}}();

// Live crypto: fresh Binance prices every 15s; CoinGecko quotes/ranks every 60s.
!function(){{
  var coins={{"BTC":"BTCUSDT","ETH":"ETHUSDT","SOL":"SOLUSDT","ADA":"ADAUSDT","TON":"GRAMUSDT","SUI":"SUIUSDT","ZEC":"ZECUSDT","NIGHT":"NIGHTUSDT"}};
  var ids={{"bitcoin":"BTC","ethereum":"ETH","solana":"SOL","cardano":"ADA","the-open-network":"TON","sui":"SUI","zcash":"ZEC","midnight-3":"NIGHT"}};
  function fmt(p){{return p>=1000?"$"+p.toFixed(0).replace(/\\B(?=(\\d{{3}})+(?!\\d))/g,","):p>=1?"$"+p.toFixed(2):"$"+p.toFixed(4)}}
  function updCrypto(){{
    Object.keys(coins).forEach(function(c){{
      fetch("https://api.binance.com/api/v3/ticker/24hr?symbol="+coins[c],{{cache:"no-store"}})
        .then(function(r){{if(!r.ok)throw new Error("HTTP "+r.status);return r.json()}})
        .then(function(d){{
          if(!d.closeTime || Date.now()-Number(d.closeTime)>300000)return;
          var el=document.querySelector('[data-crypto-price="'+c+'"]');
          var ce=document.querySelector('[data-crypto-chg="'+c+'"]');
          if(el)el.textContent=fmt(parseFloat(d.lastPrice));
          if(ce){{var ch=parseFloat(d.priceChangePercent);ce.innerHTML='<span class="'+(ch>=0?"positive":"negative")+'">'+(ch>=0?"+":"")+ch.toFixed(2)+"%</span>"}}
        }}).catch(function(){{}})
    }})
  }}
  function reorderCrypto(){{
    fetch("https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids="+Object.keys(ids).join(","))
      .then(function(r){{return r.json()}})
      .then(function(rows){{
        var grid=document.querySelector('.crypto-grid');if(!grid||grid.dataset.custom)return;
        rows.sort(function(a,b){{return (b.market_cap||0)-(a.market_cap||0)}}).forEach(function(row){{
          var ticker=ids[row.id],el=ticker&&grid.querySelector('[data-coin="'+ticker+'"]');if(!el)return;
          var pe=el.querySelector('[data-crypto-price]'),ce=el.querySelector('[data-crypto-chg]');
          if(pe&&Number.isFinite(Number(row.current_price)))pe.textContent=fmt(Number(row.current_price));
          if(ce&&Number.isFinite(Number(row.price_change_percentage_24h))){{var ch=Number(row.price_change_percentage_24h);ce.innerHTML='<span class="'+(ch>=0?"positive":"negative")+'">'+(ch>=0?"+":"")+ch.toFixed(2)+"%</span>"}}
          grid.appendChild(el)
        }})
      }}).catch(function(){{}})
  }}
  updCrypto();reorderCrypto();setInterval(updCrypto,15000);setInterval(reorderCrypto,60000);
}}();

// Live Investing.com commodities: refresh on open and every minute.
!function(){{
  function fmtCommodity(p){{return p>=1000?'$'+p.toLocaleString('en-US',{{maximumFractionDigits:2}}):p>=10?'$'+p.toFixed(2):'$'+p.toFixed(4)}}
  function refreshCommodities(){{
    fetch('/api/commodities?_='+Date.now(),{{cache:'no-store'}}).then(function(r){{if(!r.ok)throw new Error('HTTP '+r.status);return r.json()}}).then(function(data){{
      (data.quotes||[]).forEach(function(q){{
        var pe=document.querySelector('[data-comm-price="'+q.symbol+'"]'),ce=document.querySelector('[data-comm-chg="'+q.symbol+'"]');
        if(pe&&Number.isFinite(Number(q.price)))pe.textContent=fmtCommodity(Number(q.price));
        if(ce&&Number.isFinite(Number(q.change))){{var ch=Number(q.change);ce.innerHTML='<span class="'+(ch>=0?'positive':'negative')+'">'+(ch>=0?'+':'')+ch.toFixed(2)+'%</span>'}}
      }})
    }}).catch(function(){{}})
  }}
  refreshCommodities();setInterval(refreshCommodities,60000);
}}();

// Live USD FX rates: refresh on page load and every minute.
!function(){{
  function refreshFx(){{
    fetch('/api/fx-rates?_='+Date.now(),{{cache:'no-store'}}).then(function(r){{if(!r.ok)throw new Error('HTTP '+r.status);return r.json()}}).then(function(data){{
      Object.keys(data.rates||{{}}).forEach(function(ccy){{
        var el=document.querySelector('[data-fx-rate="'+ccy+'"]'),ce=document.querySelector('[data-fx-chg="'+ccy+'"]'),rate=Number(data.rates[ccy]),change=Number((data.changes||{{}})[ccy]);
        if(el&&Number.isFinite(rate))el.textContent=rate>=1000?Math.round(rate).toLocaleString('en-US'):rate>=10?rate.toFixed(2):rate.toFixed(4).replace(/0+$/,'').replace(/\.$/,'');
        if(ce&&Number.isFinite(change))ce.innerHTML='<span class="'+(change>=0?'positive':'negative')+'">'+(change>=0?'+':'')+change.toFixed(2)+'%</span>';
      }});
    }}).catch(function(){{}})
  }}
  refreshFx();setInterval(refreshFx,60000);
}}();

// Alpaca is the canonical source: refresh ROI, holdings, P&L and weights on load and hourly.
!function(){{
  function refreshDarvas(){{
    fetch('/api/alpaca-summary?_='+Date.now(),{{cache:'no-store'}}).then(function(r){{if(!r.ok)throw new Error('HTTP '+r.status);return r.json()}}).then(function(data){{
      var el=document.querySelector('[data-darvas-roi]'),roi=Number(data.inceptionRoi);
      if(el&&Number.isFinite(roi)){{el.textContent=(roi>=0?'+':'')+roi.toFixed(1)+'%';el.style.color=roi>=0?'var(--green)':'var(--red)'}}
      var book=document.querySelector('[data-alpaca-positions]');
      if(book&&Array.isArray(data.positions)){{
        book.replaceChildren.apply(book,data.positions.map(function(p){{
          var row=document.createElement('div'),left=document.createElement('span'),weight=document.createElement('span'),pnl=document.createElement('span');
          row.dataset.alpacaSymbol=p.symbol;row.style.cssText='display:flex;justify-content:space-between;padding:3px 0;font-size:.75rem';
          left.style.color='var(--text)';left.append(document.createTextNode('🟢 '+p.symbol+' '));
          weight.className='alpaca-weight';weight.style.color='var(--mute)';weight.textContent='· '+Number(p.portfolioWeight).toFixed(1)+'% weight';left.append(weight);
          var change=Number(p.pctPnl);pnl.style.cssText='font-weight:600;color:'+(change>=0?'var(--green)':'var(--red)');pnl.textContent=(change>=0?'+':'')+change.toFixed(1)+'%';
          row.append(left,pnl);return row;
        }}));
      }}
    }}).catch(function(){{}})
  }}
  refreshDarvas();setInterval(refreshDarvas,3600000);
}}();

// Live index futures: refresh through the same-origin Vercel edge proxy every minute.
!function(){{
  function refreshFutures(){{
    fetch('/api/market-futures?_='+Date.now(),{{cache:'no-store'}})
      .then(function(r){{return r.json()}})
      .then(function(data){{
        (data.quotes||[]).forEach(function(q){{
          var el=document.querySelector('[data-future-symbol="'+q.symbol+'"]');if(!el)return;
          var pe=el.querySelector('[data-future-price]'),ce=el.querySelector('[data-future-change]');
          if(pe&&Number.isFinite(Number(q.price)))pe.textContent=Number(q.price).toLocaleString('en-US',{{minimumFractionDigits:2,maximumFractionDigits:2}});
          if(ce&&Number.isFinite(Number(q.change))){{var ch=Number(q.change);ce.textContent=(ch>=0?'+':'')+ch.toFixed(2)+'%';ce.className=ch>=0?'positive':'negative'}}
          if(q.quoteTime)el.setAttribute('data-quote-time',q.quoteTime);
          if(q.source)el.title='CME/CBOT front-month future · '+q.source;
        }});
        (data.signals||[]).forEach(function(q){{
          var el=document.querySelector('[data-signal-symbol="'+q.symbol+'"]');if(!el)return;
          var pe=el.querySelector('[data-market-price]'),ce=el.querySelector('[data-market-change]');
          if(pe&&Number.isFinite(Number(q.price)))pe.textContent=Number(q.price).toLocaleString('en-US',{{minimumFractionDigits:2,maximumFractionDigits:2}});
          if(ce&&Number.isFinite(Number(q.change))){{var ch=Number(q.change);ce.textContent=(ch>=0?'+':'')+ch.toFixed(2)+'%';ce.className=ch>=0?'positive':'negative'}}
          if(q.quoteTime)el.setAttribute('data-quote-time',q.quoteTime);
        }});
      }}).catch(function(){{}})
  }}
  refreshFutures();setInterval(refreshFutures,60000);
}}();
</script>
<script src="/quote-studio/integrated.js"></script>
<script src="/signal-customize.js?v=1" defer></script>
</body>
</html>"""
    return html

# ─────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────

def render_portfolio_html(portfolio_data, catalysts, fx, holdings_source=None, gs_meta=None, bot_accounts_html="", evo_fund_html="", net_worth_tracker_html="", crypto_weighting_html=""):
    """Render standalone portfolio page at /portfolio"""
    now       = datetime.now(timezone.utc).astimezone(BKK_TZ)
    date_str  = now.strftime("%A, %B %-d, %Y")
    gen_time  = now.strftime("%H:%M ICT")

    # ── Portfolio calculations (same as main) ──
    total_usd   = 0
    sector_totals = {}
    port_sorted = []

    for h in (holdings_source or HOLDINGS):
        ticker = h["ticker"]
        pdata  = portfolio_data.get(ticker, {})
        price  = pdata.get("price")
        value  = pdata.get("value")
        change = pdata.get("change")
        is_fallback = pdata.get("fallback", False)
        port_sorted.append((ticker, h, price, value, change, is_fallback))

    port_sorted.sort(key=lambda x: (x[3] or 0), reverse=True)
    # Display rows from the Sheet of record so every row reconciles to Live CAD.
    display_rows = []
    for ticker, h, price, value, change, is_fallback in port_sorted:
        d_price = h.get("sheet_price") or price
        d_change = h.get("sheet_change_pct") if h.get("sheet_change_pct") is not None else change
        if h.get("sheet_value_cad") is not None:
            d_value_cad = h["sheet_value_cad"]
        else:
            d_value_cad = value * fx["usdcad"] if value else None
        display_rows.append((ticker, h, d_price, d_value_cad, d_change, is_fallback and not h.get("sheet_price")))
    display_rows.sort(key=lambda x: (x[3] or 0), reverse=True)

    for ticker, h, price, value, change, is_fallback in port_sorted:
        if value:
            total_usd += value
            sector = SECTORS.get(ticker, "Other")
            sector_totals[sector] = sector_totals.get(sector, 0) + value

    total_cad  = total_usd * fx["usdcad"]
    roi_pct    = ((total_cad - PORT_BASIS_CAD) / PORT_BASIS_CAD * 100) if PORT_BASIS_CAD else 0

    # Override with sheet totals if available (source of truth)
    _meta = gs_meta or {}
    if _meta.get("total_cad"):
        total_cad = _meta["total_cad"]
    if _meta.get("total_usd"):
        total_usd = _meta["total_usd"]
    # Sheet col M/TOTAL is gross allocation/exposure (sum of
    # position weights), not investment return. Preserve it only as exposure.
    exposure_pct = None
    if _meta.get("roi_pct_str"):
        try:
            exposure_pct = float(_meta["roi_pct_str"].replace("%", "").strip())
        except (TypeError, ValueError):
            pass
    port_ath = _meta.get("ath") or PORT_ATH
    port_roi_abs = _meta.get("roi_abs") or PORT_ROI_ABS
    port_basis_cad = (total_cad - port_roi_abs) if _meta.get("roi_abs") else PORT_BASIS_CAD
    # Current open-position return, not inception or cash-flow-adjusted return.
    roi_pct = (port_roi_abs / port_basis_cad * 100) if port_basis_cad else 0
    off_ath_pct = ((total_cad / port_ath) - 1) * 100 if port_ath else 0
    ath_gap_cad = total_cad - port_ath if port_ath else 0
    # Jan-1 NAV and a complete external-flow ledger do not yet exist.
    ytd_display = "—"

    # The Sheet-backed view must never silently fall back to mixed vendor rows.
    sheet_backed = bool(_meta.get("sheet_fetched_at_utc"))
    if sheet_backed:
        for h in holdings_source or []:
            if any(h.get(key) is None for key in ("sheet_price", "sheet_value_cad", "sheet_change_pct")):
                raise ValueError(f"Incomplete Sheet row: {h['ticker']}; refusing mixed-source portfolio")
        row_total = sum(h["sheet_value_cad"] for h in holdings_source if not h.get("covered_call"))
        row_total += float(_meta.get("cash_cad") or 0)
        if abs(row_total - total_cad) > 1:
            raise ValueError(f"Sheet TOTAL reconciliation failed: rows={row_total:.2f}, total={total_cad:.2f}")
    in_total_holdings = [h for h in (holdings_source or HOLDINGS) if not h.get("covered_call")]
    daily_metrics = calculate_sheet_daily_metrics(holdings_source or [], total_cad) if sheet_backed else \
        calculate_portfolio_daily_metrics(portfolio_data, in_total_holdings, fx)
    sheet_stamp = _meta.get("sheet_fetched_at_utc")
    sheet_note = (
        'TFSA/WS · Google Sheet snapshot · ' +
        datetime.fromisoformat(sheet_stamp).astimezone(BKK_TZ).strftime('%d %b %Y %H:%M BKK') +
        ' · Prices in native currency; values in CAD. Covered calls excluded from total. '
        'Daily figures estimated from rounded Sheet session changes; not cash-flow-adjusted.'
    ) if sheet_stamp else 'Sheet snapshot unavailable.'
    if daily_metrics:
        daily_roi_html = (
            f'<div class="psum-value {"positive" if daily_metrics["roi_pct"] >= 0 else "negative"}">'
            f'{daily_metrics["roi_pct"]:+.1f}%</div>'
        )
        daily_pnl_html = (
            f'<div class="psum-value {"positive" if daily_metrics["pnl_cad"] >= 0 else "negative"}">'
            f'{"+" if daily_metrics["pnl_cad"] >= 0 else "−"}${abs(daily_metrics["pnl_cad"]):,.0f}</div>'
        )
    else:
        daily_roi_html = '<div class="psum-value unavailable">—</div>'
        daily_pnl_html = '<div class="psum-value unavailable">—</div>'

    # Build holdings rows HTML
    rows_html = ""
    for ticker, h, price, value, change, is_fallback in display_rows:
        display = h.get("display", ticker.split(".")[0])
        name    = h["name"]
        shares  = h["shares"]
        chg_html    = fmt_pct(change)
        fallback_note = '<span class="fallback-badge">est</span>' if is_fallback else ""
        cur_prefix = {"USD": "US", "AUD": "A"}.get(h.get("currency", "CAD"), "")
        price_str   = (cur_prefix + fmt_price(price, 2) + fallback_note) if price and price >= 0.01 else \
                      ((cur_prefix + fmt_price(price, 4) + fallback_note) if price else "—")
        value_str   = f"${value:,.0f}" if value else "—"
        holding_note = '<span class="holding-note">covered calls · not in total</span>' if h.get("covered_call") else ""
        rows_html += f"""
          <tr>
            <td class="ticker chart-ticker" data-chart-symbol="{ticker}" data-chart-name="{escape(name, quote=True)}" tabindex="0" role="button" aria-label="Open {escape(display, quote=True)} price chart">{display}</td>
            <td style="color:var(--dim);font-size:.8em">{name}{holding_note}</td>
            <td style="text-align:right">{int(shares):,}</td>
            <td style="text-align:right">{price_str}</td>
            <td style="text-align:right">{chg_html}</td>
            <td style="text-align:right;font-weight:600">{value_str}</td>
          </tr>"""

    # ── Allocation chart: fail closed to the Google Sheet source of truth ──
    donut_svg, legend_html, allocation_source_html = build_sheet_allocation_component(_meta)

    # ── Top 5 catalysts; covered-call rows are exposure overlays, not holdings ──
    top5 = [t for t, holding, *_ in port_sorted if not holding.get("covered_call")][:5]
    fresh_cats  = [(t, catalysts.get(t)) for t in top5 if catalysts.get(t) and catalysts.get(t, {}).get("fresh")]
    no_news_tks = [t for t in top5 if not (catalysts.get(t) and catalysts.get(t, {}).get("fresh"))]

    cats_html = ""
    for ticker, cat in fresh_cats:
        display    = HOLDINGS_MAP.get(ticker, {}).get("display", ticker.split(".")[0])
        source_str = f' · {cat["source"]}' if cat["source"] else ""
        article_url = cat.get("url") or f"https://news.google.com/search?q={quote_plus(cat['title'])}"
        article_url = escape(article_url, quote=True)
        cats_html += f"""
            <a class="catalyst-item catalyst-link" href="{article_url}" target="_blank" rel="noopener noreferrer" aria-label="Open {escape(display, quote=True)} catalyst article">
              <span class="catalyst-ticker">{display}</span>
              <span class="catalyst-sep"> · </span>
              <span class="catalyst-badge">{cat['date']}{source_str}</span>
              <span class="catalyst-sep"> — </span>
              <span class="catalyst-headline">{cat['title']}</span>
            </a>"""
    if no_news_tks:
        no_news_displays = " · ".join(
            HOLDINGS_MAP.get(t, {}).get("display", t.split(".")[0]) for t in no_news_tks
        )
        cats_html += f"""
            <div class="catalyst-item">
              <span class="catalyst-ticker">{no_news_displays}</span>
              <span class="catalyst-sep"> — </span>
              <span class="catalyst-headline" style="color:var(--dim);font-style:italic">No verified news within 14 days.</span>
            </div>"""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Novaire Signal — Portfolio</title>
  <link rel="icon" type="image/svg+xml" href="/portfolio/favicon.svg?v=3">
  <link rel="apple-touch-icon" href="/portfolio/apple-touch-icon.png?v=3">
  <meta name="theme-color" content="#0a0a0c">
  <link href="https://fonts.googleapis.com/css2?family=Cormorant+Garamond:ital,wght@0,300;0,400;0,500;0,600;1,300;1,400;1,500&family=Inter:wght@300;400;500;600&display=swap" rel="stylesheet">
  <style>
    :root{{
      --bg:#0a0a0c;--surface:#111116;--border:#1e1e26;--text:#f0eef8;--dim:#a8a4ba;--mute:#6e6a85;
      --gold:#b59662;--gold-dim:rgba(181,150,98,.12);--gold-mid:rgba(181,150,98,.25);
      --green:#2a9d8f;--red:#e63946;--blue:#5a7bc4;--violet:#9470c8;
      --market-label-size:.58rem;--market-label-weight:600;--market-label-line-height:1.5;
      --market-quote-size:.95rem;--market-quote-line-height:1.5;--market-change-size:.68rem;--market-change-line-height:1.5;--market-number-weight:500;
      --sans:'Inter',sans-serif;--serif:'Cormorant Garamond',serif;--r:6px;
    }}
    html{{scroll-behavior:smooth;font-size:110%}}
    body{{margin:0;font-family:var(--sans);background:var(--bg);color:var(--text);-webkit-font-smoothing:antialiased;padding:0 16px 32px;font-size:18.15px;line-height:1.5}}
    @media(min-width:900px){{body{{zoom:1.1}}}}
    .container{{max-width:980px;margin:0 auto}}
    .header-brand{{text-align:center;padding-bottom:20px}}
    .dateline{{text-align:center;padding:0 0 28px;margin-bottom:28px;border-bottom:1px solid var(--border)}}
    .dateline .date{{font-size:.7rem;letter-spacing:.2em;text-transform:uppercase;color:var(--dim)}}
    .card{{background:var(--surface);border:1px solid var(--border);border-radius:var(--r);padding:20px;margin-bottom:14px}}
    .card-title{{font-size:.6rem;font-weight:600;letter-spacing:.24em;text-transform:uppercase;color:var(--gold);margin-bottom:16px;display:flex;align-items:center;gap:8px}}
    .card-title::after{{content:'';flex:1;height:1px;background:linear-gradient(90deg,var(--gold-mid),transparent)}}
    .portfolio-summary{{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:7px;margin-bottom:12px}}
    .psum-item{{min-width:0;background:var(--bg);border:1px solid var(--border);border-radius:var(--r);padding:9px 5px;text-align:center}}
    .psum-label{{font-size:.47rem;color:var(--dim);text-transform:uppercase;letter-spacing:.075em;margin-bottom:3px;white-space:nowrap}}
    .psum-value{{font-family:var(--serif);font-size:1.05rem;font-weight:400;white-space:nowrap}}
    .psum-value.unavailable{{color:var(--mute)}}
    .portfolio-table{{width:100%;border-collapse:collapse;font-size:.78rem}}
    .chart-ticker{{cursor:pointer;text-decoration:underline;text-decoration-color:rgba(181,150,98,.38);text-underline-offset:3px}}
    .chart-ticker:hover,.chart-ticker:focus-visible{{color:#dfc48f;outline:none;text-decoration-color:currentColor}}
    .holding-chart-dialog{{width:min(900px,calc(100vw - 24px));max-height:calc(100vh - 24px);padding:0;border:1px solid rgba(181,150,98,.34);border-radius:18px;color:var(--text);background:linear-gradient(145deg,#111117,#09090d);box-shadow:0 30px 110px rgba(0,0,0,.84),0 0 0 1px rgba(255,255,255,.025) inset}}
    .holding-chart-dialog::backdrop{{background:rgba(2,2,6,.84);backdrop-filter:blur(7px)}}
    .chart-shell{{padding:22px}}.chart-head{{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:15px;padding:0 2px}}
    .chart-symbol{{font-family:var(--serif);font-size:1.5rem;color:#e2c98f;letter-spacing:.02em}}.chart-meta,.chart-status{{font-size:.62rem;color:var(--dim);margin-top:4px;letter-spacing:.035em}}
    .chart-close{{border:1px solid rgba(181,150,98,.28);border-radius:50%;width:38px;height:38px;color:#cfc8db;background:rgba(255,255,255,.025);cursor:pointer;font-size:1rem;transition:.18s ease}}.chart-close:hover{{border-color:var(--gold);color:#fff;transform:rotate(6deg)}}
    .chart-stage{{min-height:280px;display:grid;place-items:center;border:1px solid rgba(255,255,255,.07);border-radius:14px;background:radial-gradient(circle at 72% 8%,rgba(181,150,98,.07),transparent 34%),#08080c;overflow:hidden;box-shadow:0 16px 45px rgba(0,0,0,.34) inset}}.chart-stage svg{{display:block;width:100%;height:auto}}
    .portfolio-table th{{text-align:left;padding:7px 5px;font-size:.58rem;font-weight:600;color:var(--dim);text-transform:uppercase;letter-spacing:.1em;border-bottom:1px solid var(--border)}}
    .portfolio-table td{{padding:7px 5px;border-bottom:1px solid rgba(255,255,255,.025)}}
    .portfolio-table tr:hover{{background:rgba(255,255,255,.015)}}
    .ticker{{font-weight:600;color:var(--gold);font-size:.82rem}}
    @keyframes finance-green-pulse{{0%,100%{{text-shadow:0 0 4px rgba(86,242,177,.45),0 0 11px rgba(86,242,177,.20);filter:brightness(1)}}50%{{text-shadow:0 0 7px rgba(86,242,177,.92),0 0 19px rgba(86,242,177,.48),0 0 30px rgba(86,242,177,.18);filter:brightness(1.18)}}}}
    @keyframes finance-red-pulse{{0%,100%{{text-shadow:0 0 4px rgba(255,70,91,.48),0 0 11px rgba(255,70,91,.22);filter:brightness(1)}}50%{{text-shadow:0 0 7px rgba(255,70,91,.96),0 0 19px rgba(255,70,91,.52),0 0 30px rgba(255,70,91,.20);filter:brightness(1.2)}}}}
    @keyframes chart-green-pulse{{0%,100%{{filter:drop-shadow(0 0 2px rgba(86,242,177,.65)) drop-shadow(0 0 7px rgba(86,242,177,.30))}}50%{{filter:drop-shadow(0 0 4px rgba(86,242,177,1)) drop-shadow(0 0 12px rgba(86,242,177,.68))}}}}
    @keyframes chart-green-flash{{0%,100%{{opacity:.78;filter:drop-shadow(0 0 2px rgba(86,242,177,.55)) drop-shadow(0 0 6px rgba(86,242,177,.25))}}50%{{opacity:1;filter:drop-shadow(0 0 6px rgba(86,242,177,1)) drop-shadow(0 0 18px rgba(86,242,177,.85))}}}}
    @keyframes chart-red-flash{{0%,100%{{opacity:.78;filter:drop-shadow(0 0 2px rgba(255,70,91,.55)) drop-shadow(0 0 6px rgba(255,70,91,.25))}}50%{{opacity:1;filter:drop-shadow(0 0 6px rgba(255,70,91,1)) drop-shadow(0 0 18px rgba(255,70,91,.85))}}}}
    @keyframes chart-red-pulse{{0%,100%{{filter:drop-shadow(0 0 2px rgba(255,70,91,.68)) drop-shadow(0 0 7px rgba(255,70,91,.32))}}50%{{filter:drop-shadow(0 0 4px rgba(255,70,91,1)) drop-shadow(0 0 12px rgba(255,70,91,.72))}}}}
    .positive{{color:#56f2b1;animation:finance-green-pulse 2.8s ease-in-out infinite}}.negative{{color:#ff465b;animation:finance-red-pulse 2.8s ease-in-out infinite}}
    .total-value.cad,.total-value.usd{{color:#56f2b1!important;animation:finance-green-pulse 2.8s ease-in-out infinite}}
    .fallback-badge{{font-size:.55rem;color:var(--mute);vertical-align:middle;margin-left:3px}}
    .holding-note{{display:block;font-size:.62rem;color:var(--mute);letter-spacing:.02em}}
    .totals-row{{display:flex;justify-content:space-between;margin-top:16px;padding-top:14px;border-top:1px solid var(--border)}}
    .total-item{{text-align:center}}
    .total-label{{font-size:.58rem;color:var(--dim);text-transform:uppercase;letter-spacing:.1em}}
    .total-value{{font-family:var(--serif);font-size:1.4rem;font-weight:400;margin-top:3px}}
    .total-value.cad,.total-value.usd{{color:var(--green)}}
    .allocation-section{{position:relative;isolation:isolate;display:grid;grid-template-columns:minmax(220px,280px) minmax(0,1fr);align-items:center;gap:clamp(20px,4vw,42px);margin-top:22px;padding:24px;border:1px solid rgba(140,255,0,.15);border-radius:16px;overflow:hidden;-webkit-tap-highlight-color:transparent;background:radial-gradient(circle at 18% 35%,rgba(140,255,0,.09),transparent 38%),radial-gradient(circle at 82% 72%,rgba(0,232,111,.065),transparent 42%),linear-gradient(145deg,rgba(121,247,255,.025),rgba(0,0,0,.2))}}
    .allocation-section::before{{content:'';position:absolute;inset:0;z-index:-1;background:linear-gradient(115deg,transparent 12%,rgba(245,255,90,.055) 42%,transparent 68%);pointer-events:none}}
    .pie-chart{{display:block;width:min(100%,280px);height:auto;aspect-ratio:1;justify-self:center;overflow:visible;flex-shrink:0;filter:drop-shadow(0 18px 28px rgba(0,0,0,.46))}}
    .allocation-aura{{fill:rgba(9,10,14,.76);stroke:rgba(140,255,0,.14);stroke-width:1}}
    .allocation-track{{fill:none;stroke:rgba(255,255,255,.045);stroke-width:52}}
    .allocation-glow{{opacity:.86}}
    .allocation-slice{{stroke-linecap:butt;cursor:pointer;outline:none;-webkit-tap-highlight-color:transparent;touch-action:manipulation;filter:saturate(1.42) contrast(1.07) brightness(1.1);transition:opacity .2s ease,filter .2s ease,stroke-width .2s ease}}
    .allocation-slice:hover,.allocation-slice:focus-visible,.allocation-slice.is-active{{opacity:1;stroke-width:56;filter:saturate(1.62) contrast(1.1) brightness(1.22)}}
    .allocation-gloss-layer{{pointer-events:none;mix-blend-mode:screen}}
    .allocation-gloss{{opacity:.34}}
    .allocation-core{{fill:url(#allocation-core);stroke:rgba(121,247,255,.17);stroke-width:1.25}}
    .allocation-core-kicker,.allocation-core-label{{font-family:var(--sans);fill:#bdff94;font-size:9px;font-weight:600;letter-spacing:3px;filter:drop-shadow(0 0 5px rgba(140,255,0,.25))}}
    .allocation-copy{{min-width:0}}
    .allocation-kicker{{margin-bottom:12px;color:var(--gold);font-size:.58rem;font-weight:600;letter-spacing:.2em;text-transform:uppercase}}
    .allocation-legend{{display:grid;grid-template-columns:1fr;gap:8px}}
    .legend-item{{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:8px;min-width:0;padding:9px 10px;border:1px solid rgba(140,255,0,.075);border-radius:9px;background:rgba(4,4,7,.34);font-size:.7rem;cursor:pointer;outline:none;-webkit-tap-highlight-color:transparent;touch-action:manipulation;transition:border-color .18s ease,background .18s ease,box-shadow .18s ease}}
    .legend-item:hover,.legend-item:focus-visible,.legend-item.is-active{{border-color:rgba(140,255,0,.32);background:rgba(140,255,0,.065);box-shadow:inset 0 0 18px rgba(140,255,0,.035)}}
    .legend-dot{{width:11px;height:11px;border-radius:50%;flex-shrink:0;background:linear-gradient(135deg,var(--swatch-start),var(--swatch-end));box-shadow:inset 0 0 4px rgba(255,255,255,.8),0 0 8px var(--swatch-start),0 0 18px color-mix(in srgb,var(--swatch-end) 72%,transparent)}}
    .legend-name{{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text)}}
    .legend-pct{{color:#d8d3e2;margin-left:auto;font-variant-numeric:tabular-nums;font-weight:500}}
    .allocation-source{{display:flex;align-items:center;gap:7px;margin-top:13px;color:var(--mute);font-size:.55rem;letter-spacing:.06em}}
    .allocation-source span{{width:6px;height:6px;border-radius:50%;background:#5ff1b8;box-shadow:0 0 10px rgba(95,241,184,.78)}}
    .allocation-source--offline{{color:var(--red)}}
    .allocation-unavailable{{grid-column:1/-1;padding:34px 18px;text-align:center;color:var(--dim);font-size:.72rem}}
    .net-worth-tracker{{position:relative;overflow:hidden;padding:20px;background:radial-gradient(circle at 92% 8%,rgba(61,228,255,.09),transparent 33%),radial-gradient(circle at 9% 88%,rgba(255,184,0,.08),transparent 38%),var(--surface)}}
    .net-worth-tracker::before{{content:'';position:absolute;inset:0;pointer-events:none;background:linear-gradient(110deg,transparent 14%,rgba(255,255,255,.025) 46%,transparent 72%)}}
    .tracker-head{{position:relative;display:flex;align-items:flex-start;justify-content:space-between;gap:12px;margin-bottom:11px}}
    .tracker-head .card-title{{margin-bottom:4px}}
    .tracker-subtitle{{color:var(--mute);font-size:.58rem;letter-spacing:.055em}}
    .tracker-asof{{display:flex;align-items:center;gap:7px;color:#73efc5;font-size:.55rem;letter-spacing:.08em;white-space:nowrap}}
    .tracker-asof span{{width:7px;height:7px;border-radius:50%;background:#5ff1b8;box-shadow:0 0 13px rgba(95,241,184,.9)}}
    .tracker-total-label{{position:relative;color:var(--dim);font-size:.57rem;letter-spacing:.17em;text-transform:uppercase}}
    .tracker-total{{position:relative;margin-top:3px;font-family:var(--serif);font-size:2.35rem;font-weight:400;line-height:1;color:#f7f1e6;text-shadow:0 0 24px rgba(255,211,38,.09);font-variant-numeric:tabular-nums}}
    .tracker-hero{{position:relative;margin:10px 0 12px;padding:16px 16px 10px;border:1px solid rgba(255,255,255,.06);border-radius:16px;background:#030407;box-shadow:inset 0 1px rgba(255,255,255,.025),0 18px 50px rgba(0,0,0,.18)}}
    .tracker-hero-metric{{position:relative;z-index:2;margin:0 2px 10px;pointer-events:none}}
    .tracker-hero-value{{font-family:var(--serif);font-size:1.62rem;color:#f8f8f5;font-variant-numeric:tabular-nums}}
    .tracker-hero-change{{margin-top:3px;font-size:.68rem;font-weight:650;font-variant-numeric:tabular-nums}}
    .tracker-hero-note{{margin-top:3px;max-width:570px;color:var(--mute);font-size:.48rem;line-height:1.35}}
    .tracker-hero-svg{{display:block;width:100%;height:220px;overflow:hidden;touch-action:pan-y}}
    .tracker-hero-line.is-positive{{stroke:#56f2b1}}.tracker-hero-line.is-negative{{stroke:#ff465b}}.tracker-hero-area{{stroke:none}}
    .tracker-hero-line.is-positive{{animation:chart-green-pulse 2.8s ease-in-out infinite}}.tracker-hero-line.is-live-bull{{animation:chart-green-flash 1.25s ease-in-out infinite}}.tracker-hero-line.is-negative.is-live-bear{{animation:chart-red-flash 1.25s ease-in-out infinite}}.tracker-hero-line.is-negative{{animation:chart-red-pulse 2.8s ease-in-out infinite}}
    .tracker-crosshair{{stroke:rgba(255,255,255,.18);stroke-width:1;stroke-dasharray:3 5;opacity:0;pointer-events:none}}
    .tracker-dot{{fill:#030407;stroke:#56f2b1;stroke-width:3;opacity:0;pointer-events:none}}
    .tracker-ranges{{display:grid;grid-template-columns:repeat(8,1fr);gap:4px;margin-top:3px}}
    .tracker-range{{position:relative;display:grid;place-items:center;min-width:0;height:36px;padding:0;border:0;background:transparent;color:var(--mute);font:600 .56rem/1 Inter,system-ui,sans-serif;cursor:pointer;isolation:isolate;transition:color .15s ease}}
    .tracker-range::before{{content:"";position:absolute;z-index:-1;width:32px;height:32px;border-radius:50%;background:transparent;box-shadow:none;transition:.15s ease}}
    .tracker-range:hover{{color:var(--text)}}.tracker-range:hover::before{{background:rgba(255,255,255,.05)}}
    .tracker-range:focus{{outline:none}}.tracker-range:focus-visible::before{{box-shadow:0 0 0 2px #030407,0 0 0 4px #4c8dff}}
    .tracker-range.is-active{{color:#050706}}.tracker-range.is-active::before{{background:#f4f7f5;box-shadow:0 5px 20px rgba(0,0,0,.35)}}.tracker-range.is-active:focus-visible::before{{box-shadow:0 0 0 2px #030407,0 0 0 4px #4c8dff,0 5px 20px rgba(0,0,0,.35)}}
    .tracker-accounts{{position:relative;display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;margin:12px 0 10px}}
    .tracker-account{{padding:10px 12px;border:1px solid rgba(255,255,255,.06);border-radius:10px;background:rgba(4,4,7,.34)}}
    .tracker-account-name{{display:flex;align-items:center;gap:7px;color:var(--dim);font-size:.56rem;letter-spacing:.12em;text-transform:uppercase}}
    .tracker-account-name span{{width:7px;height:7px;border-radius:50%;background:#ffd21f;box-shadow:0 0 10px rgba(255,210,31,.7)}}
    .tracker-account--kraken .tracker-account-name span{{background:#42d8ff;box-shadow:0 0 10px rgba(66,216,255,.75)}}
    .tracker-account--rrsp .tracker-account-name span{{background:#b59662;box-shadow:0 0 10px rgba(181,150,98,.7)}}
    .tracker-missing{{position:relative;margin:0 0 6px;color:#ff9aa5;font-size:.55rem;letter-spacing:.04em}}
    .tracker-account-value{{margin-top:3px;font-family:var(--serif);font-size:1.28rem;font-variant-numeric:tabular-nums}}
    .tracker-account-secondary{{color:var(--mute);font-size:.54rem}}
    .tracker-charts{{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:2px 0 11px}}
    .tracker-chart{{position:relative;min-width:0;padding:8px;border:1px solid rgba(255,255,255,.045);border-radius:12px;background:rgba(3,3,6,.34)}}
    .tracker-chart-head{{display:flex;align-items:flex-start;justify-content:space-between;gap:8px;margin:0 2px 5px}}
    .tracker-chart-head strong{{display:block;color:var(--text);font-family:var(--serif);font-size:.85rem;font-weight:500}}
    .tracker-chart-head span{{display:block;margin-top:1px;color:var(--mute);font-size:.46rem;letter-spacing:.04em}}
    .tracker-chart-head b{{font-size:.66rem;font-variant-numeric:tabular-nums}}
    .tracker-chart svg{{display:block;width:100%;height:auto;border:1px solid rgba(255,255,255,.045);border-radius:10px;background:rgba(3,3,6,.34)}}
    .tracker-chart-axis{{display:flex;justify-content:space-between;gap:8px;margin:4px 2px 0;color:var(--mute);font-size:.46rem;font-variant-numeric:tabular-nums}}
    .tracker-chart-empty{{position:relative;padding:28px 16px;margin:4px 0 16px;border:1px solid rgba(255,255,255,.05);border-radius:12px;text-align:center;color:var(--mute);font-size:.62rem}}

    @media(prefers-reduced-motion:reduce){{.positive,.negative,.total-value.cad,.total-value.usd,.tracker-hero-line.is-positive,.tracker-hero-line.is-negative,.tracker-hero-line.is-live-bull,.tracker-hero-line.is-live-bear{{animation:none}}}}
    .debt-hub{{position:relative;overflow:hidden;display:grid;grid-template-columns:minmax(0,1fr) 190px;align-items:center;gap:24px;padding:24px;border-color:rgba(255,126,54,.22);background:radial-gradient(circle at 88% 15%,rgba(255,92,39,.12),transparent 36%),linear-gradient(135deg,rgba(255,184,0,.045),rgba(4,4,7,.4)),var(--surface)}}
    .debt-hub::before{{content:'';position:absolute;inset:0;pointer-events:none;background:linear-gradient(110deg,transparent 18%,rgba(255,255,255,.025) 48%,transparent 76%)}}
    .debt-hub-copy,.debt-hub-action{{position:relative}}
    .debt-hub-action{{display:flex;align-items:stretch}}
    .debt-hub-kicker{{color:#ffad69;font-size:.56rem;font-weight:650;letter-spacing:.18em;text-transform:uppercase}}
    .debt-hub h2{{margin:6px 0 7px;font-family:var(--serif);font-size:1.48rem;font-weight:400;color:#f7f1e6}}
    .debt-hub p{{max-width:620px;margin:0;color:var(--mute);font-size:.67rem;line-height:1.55}}
    .debt-hub-link{{display:inline-flex;align-items:center;justify-content:center;width:100%;min-height:44px;padding:0 16px;border:1px solid rgba(255,173,105,.35);border-radius:9px;color:#ffd0aa;background:rgba(255,116,45,.08);font-size:.64rem;font-weight:650;letter-spacing:.06em;text-align:center;text-decoration:none;white-space:nowrap;transition:.18s ease}}
    .debt-hub-link:hover{{border-color:rgba(255,173,105,.65);background:rgba(255,116,45,.14);transform:translateY(-1px)}}
    .catalyst-item{{padding:8px 0;border-bottom:1px solid var(--border);display:flex;align-items:baseline;flex-wrap:wrap;gap:2px;line-height:1.4}}
    .catalyst-item:last-child{{border-bottom:none}}
    .catalyst-link{{color:inherit;text-decoration:none;cursor:pointer;border-radius:4px;transition:background .15s ease,transform .15s ease}}
    .catalyst-link:hover{{background:rgba(181,150,98,.07);transform:translateX(2px)}}
    .catalyst-link:focus-visible{{outline:1px solid var(--gold);outline-offset:3px}}
    .catalyst-ticker{{font-weight:600;color:var(--gold);font-size:.85rem;white-space:nowrap}}
    .catalyst-sep{{color:var(--dim);font-size:.8rem}}
    .catalyst-badge{{color:var(--gold);font-size:.75rem;opacity:.8;white-space:nowrap}}
    .catalyst-headline{{font-size:.8rem;color:var(--text);line-height:1.4}}
    .header-brand{{display:flex;flex-direction:column;align-items:center;text-align:center;padding:32px 0 20px}}
    {signal_brand_css()}
    @media(min-width:900px){{.header-brand .signal-brand-row,.footer .signal-brand-row{{transform:scale(.9090909);transform-origin:center top}}}}
    .footer{{text-align:center;padding:40px 0 24px;border-top:1px solid var(--border);margin-top:28px}}
    .footer-logo{{font-family:var(--serif);font-size:1.6363636rem;font-weight:300;letter-spacing:.18em;text-transform:uppercase;color:var(--text);margin-bottom:4px}}
    .footer-logo span{{color:var(--gold);font-style:italic}}
    .footer-tagline{{font-size:.62rem;color:var(--dim);letter-spacing:.14em;text-transform:uppercase}}
    .footer-sub{{font-size:.58rem;color:var(--mute);margin-top:6px}}
    .eco-links{{display:flex;justify-content:center;gap:20px;margin-top:12px;flex-wrap:wrap}}
    .eco-link{{font-size:.7rem;color:var(--gold);text-decoration:none;opacity:.7;transition:opacity .15s;letter-spacing:.06em}}
    .eco-link:hover{{opacity:1}}
    .back-link{{display:inline-block;margin-bottom:20px;font-size:.7rem;color:var(--dim);text-decoration:none;letter-spacing:.08em}}
    .back-link:hover{{color:var(--gold)}}
    .daily-nav-link{{display:inline-flex;align-items:center;gap:4px}}
    .daily-nav-icon{{width:12px;height:12px;display:block;flex:none;color:var(--gold)}}
    @media(max-width:600px){{
      .portfolio-summary{{grid-template-columns:repeat(2,minmax(0,1fr));gap:7px}}
      .psum-item:last-child{{grid-column:1/-1}}
      .totals-row{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 10px}}
      .totals-row .total-item{{text-align:left;min-width:0}}
      .totals-row .total-value{{font-size:1.05rem;white-space:nowrap}}
      .allocation-section{{grid-template-columns:1fr;gap:14px;padding:18px}}
      .pie-chart{{width:min(100%,250px)}}
      .allocation-kicker{{text-align:center}}
      .allocation-legend{{grid-template-columns:1fr}}
      .net-worth-tracker{{padding:14px}}
      .tracker-head{{align-items:flex-start}}
      .tracker-total{{font-size:1.9rem}}
      .tracker-hero{{padding:12px 8px 8px}}
      .tracker-hero-metric{{margin:0 4px 8px}}
      .tracker-hero-value{{font-size:1.35rem}}
      .tracker-hero-note{{max-width:none}}
      .tracker-hero-svg{{height:168px}}
      .tracker-range{{font-size:.49rem}}
      .tracker-accounts{{grid-template-columns:repeat(2,minmax(0,1fr));gap:7px;margin:10px 0 8px}}
      .tracker-account{{padding:8px 9px}}
      .tracker-account-value{{font-size:1.08rem}}
      .tracker-charts{{grid-template-columns:1fr}}

      .debt-hub{{grid-template-columns:1fr;padding:20px}}
      .debt-hub-link{{width:100%}}
    }}
    .collapse-toggle{{cursor:pointer;user-select:none;transition:opacity .15s;display:block;padding:10px 0 6px;margin:-2px 0}}
    .collapse-toggle:hover{{opacity:.7;background:rgba(181,150,98,0.05);border-radius:4px}}
    .collapse-toggle::after{{content:' ▾';font-size:.65rem;color:var(--mute);margin-left:4px}}
    .holdings-toggle{{display:flex;align-items:center;gap:8px;width:100%;box-sizing:border-box;border:0;background:none;font-family:var(--sans);font-size:.6rem;font-weight:600;color:var(--gold);letter-spacing:.24em;text-transform:uppercase;text-align:left;padding:0;margin:0 0 22px;line-height:1.5}}
    .holdings-toggle::before{{content:'';order:2;flex:1;height:1px;background:linear-gradient(90deg,var(--gold-mid),transparent)}}
    .holdings-toggle::after{{content:none}}
    .holdings-chevron{{width:10px;height:10px;flex:none;align-self:center;transition:transform .15s}}
    .holdings-toggle[aria-expanded="true"] .holdings-chevron{{transform:rotate(180deg)}}
    .holdings-toggle:focus-visible{{outline:1px solid var(--gold);outline-offset:5px}}
    /* account-accordion-containment-v1: every account table scrolls locally. */
    .collapse-toggle + div{{max-width:100%;overflow-x:auto}}
    .holdings-content:not([style*="display: none"]){{margin-bottom:22px}}
  </style>
</head>
<body>
<div class="container">

  <div class="header-brand">
    {signal_brand_markup()}
    <div style="font-family:var(--serif);font-size:.9rem;font-style:italic;color:var(--gold);opacity:0.7;letter-spacing:.04em;margin-top:2px;">Portfolio</div>
  </div>

  <div style="display:flex;align-items:center;justify-content:flex-end;gap:12px;flex-wrap:wrap">
    <div style="display:flex;gap:7px"><a href="/portfolio/daily/" class="back-link daily-nav-link"><svg class="daily-nav-icon" viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M2.25 2.5h8.5v10.25H3.5c-.69 0-1.25-.56-1.25-1.25v-9Zm8.5 2h3v7c0 .69-.56 1.25-1.25 1.25h-1.75V4.5ZM4.25 4.25h4.5v2h-4.5v-2Zm0 3.5h4.5m-4.5 2h4.5" fill="none" stroke="currentColor" stroke-width="1.15" stroke-linecap="round" stroke-linejoin="round"/></svg><span>Daily</span></a></div>
  </div>

  <div class="dateline">
    <div class="date">{date_str}</div>
  </div>

  <div class="card">
    <button type="button" class="collapse-toggle holdings-toggle" aria-expanded="false" aria-controls="holdings-table"><span>📦 Portfolio Holdings</span><svg class="holdings-chevron" viewBox="0 0 12 12" aria-hidden="true"><path d="M2 4 L6 8 L10 4" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
    <div id="holdings-table" class="holdings-content"><table class="portfolio-table">
      <thead><tr><th>Ticker</th><th>Name</th><th style="text-align:right">Shares</th><th style="text-align:right">Price</th><th style="text-align:right">24h</th><th style="text-align:right">Value CAD</th></tr></thead>
      <tbody>{rows_html}</tbody>
    </table></div>
    <div class="portfolio-summary" data-summary-tiles="7" data-daily-basis="previous-completed-session-close">
      <div class="psum-item">
        <div class="psum-label">Live CAD</div>
        <div class="psum-value positive">${total_cad:,.0f}</div>
      </div>
      <div class="psum-item">
        <div class="psum-label">Live USD</div>
        <div class="psum-value positive">${total_usd:,.0f}</div>
      </div>
      <div class="psum-item">
        <div class="psum-label">Daily ROI</div>
        {daily_roi_html}
      </div>
      <div class="psum-item">
        <div class="psum-label">Daily P&amp;L CAD</div>
        {daily_pnl_html}
      </div>
      <div class="psum-item">
        <div class="psum-label">ATH CAD</div>
        <div class="psum-value positive">${port_ath:,.0f}</div>
      </div>
      <div class="psum-item">
        <div class="psum-label">Off ATH (%)</div>
        <div class="psum-value {'positive' if off_ath_pct >= 0 else 'negative'}">{off_ath_pct:+.1f}%</div>
      </div>
      <div class="psum-item">
        <div class="psum-label">$ off ATH CAD</div>
        <div class="psum-value {'positive' if ath_gap_cad >= 0 else 'negative'}">{'+' if ath_gap_cad >= 0 else '−'}${abs(ath_gap_cad):,.0f}</div>
      </div>
    </div>
    <div class="sheet-snapshot-note" style="font-size:.62rem;color:var(--dim);margin:10px 0 14px">{escape(sheet_note)}</div>
    <div class="allocation-section">
      {donut_svg}
      <div class="allocation-copy">
        <div class="allocation-kicker">Sector Allocation</div>
        <div class="allocation-legend">
{legend_html}
        </div>
        {allocation_source_html}
      </div>
    </div>
    <div style="font-size:.6rem;color:var(--mute);margin-top:10px;text-align:center">
      <span class="fallback-badge">est</span> = estimated / last known price · Updated every 2 hours
    </div>
  </div>

  <!-- NET WORTH TRACKER — recorded closes with Sheet ATH reference -->
  {net_worth_tracker_html}

  <!-- KRAKEN CRYPTO POSITION WEIGHTING — live Google Sheet percentages -->
  <section class="card crypto-weighting-card">
    <div class="card-title">₿ Kraken Portfolio</div>
    <div class="tracker-subtitle">Live leveraged-position mix · separate from TFSA sector allocation</div>
    {crypto_weighting_html}
  </section>

  <!-- ON THE RISE FINANCES — debt progress -->
  <section class="card debt-hub" id="debt-progress">
    <div class="debt-hub-copy">
      <div class="debt-hub-kicker">On The Rise Finances · live debt progress</div>
      <h2>Put out the interest fire. Recharge the balance sheet.</h2>
      <p>Open the spreadsheet-linked fire and battery visuals, payoff milestones, monthly interest load and debt history.</p>
    </div>
    <div class="debt-hub-action"><a class="debt-hub-link" href="/portfolio/finances/">Open debt dashboard →</a></div>
  </section>

  <!-- EVOLUTION FUND -->
  {evo_fund_html}

  <!-- BOT TRADING ACCOUNTS -->
  {bot_accounts_html}

  <!-- ECOSYSTEM LINKS -->
  <div class="footer">
    {signal_brand_markup()}
    <div class="footer-tagline">Deciphering through the noise.</div>
    <div class="eco-links">
      <a href="https://novairesignal.com" class="eco-link">Novaire Signal</a>
      <a href="https://novaireink.com" class="eco-link">Novaire Ink</a>
      <a href="https://evolution-fund.vercel.app" class="eco-link">Evolution Fund</a>
    </div>
    <div class="footer-sub">Live data · Updated every 2 hours · 24/7</div>
  </div>

</div>
<dialog id="holding-chart-dialog" class="holding-chart-dialog">
  <div class="chart-shell">
    <div class="chart-head"><div><div id="holding-chart-title" class="chart-symbol">Price chart</div><div class="chart-meta">9 months · 39 weekly candles + volume · Current week through prior close</div></div><button class="chart-close" type="button" aria-label="Close chart">×</button></div>
    <div id="holding-chart-stage" class="chart-stage" aria-live="polite"><div class="chart-status">Select a ticker</div></div>
  </div>
</dialog>
<script>
!function(){{
  document.querySelectorAll('.allocation-section').forEach(section=>{{
    const chart=section.querySelector('.allocation-donut'),slices=[...section.querySelectorAll('.allocation-slice')],items=[...section.querySelectorAll('.legend-item')];
    if(!chart||!slices.length)return;
    const kicker=chart.querySelector('.allocation-core-kicker'),label=chart.querySelector('.allocation-core-label');
    const defaults=[kicker?.dataset.allocationDefault||kicker?.textContent||'',label?.dataset.allocationDefault||label?.textContent||''];
    let pinned=false;
    const show=node=>{{const sector=node.dataset.sector||node.dataset.allocationSector,pct=node.dataset.displayPercent;slices.forEach(x=>x.classList.toggle('is-active',x.dataset.sector===sector));items.forEach(x=>x.classList.toggle('is-active',x.dataset.allocationSector===sector));if(kicker){{kicker.textContent=sector;kicker.style.fontSize=sector.length>15?'7px':'9px';}}if(label)label.textContent=pct;}};
    const reset=()=>{{if(pinned)return;slices.forEach(x=>x.classList.remove('is-active'));items.forEach(x=>x.classList.remove('is-active'));if(kicker){{kicker.textContent=defaults[0];kicker.style.fontSize='';}}if(label)label.textContent=defaults[1];}};
    [...slices,...items].forEach(node=>{{node.addEventListener('pointerenter',()=>show(node));node.addEventListener('focus',()=>show(node));node.addEventListener('click',event=>{{pinned=event.pointerType==='touch'||matchMedia('(hover:none)').matches;show(node);}});node.addEventListener('keydown',event=>{{if(event.key==='Enter'||event.key===' '){{event.preventDefault();pinned=true;show(node);}}if(event.key==='Escape'){{pinned=false;reset();node.blur();}}}});}});
    chart.addEventListener('pointerleave',()=>{{if(!pinned)reset();}});section.querySelector('.allocation-legend')?.addEventListener('pointerleave',()=>{{if(!pinned)reset();}});document.addEventListener('pointerdown',event=>{{if(pinned&&!section.contains(event.target)){{pinned=false;reset();}}}});
  }});
}}();
document.querySelectorAll('.collapse-toggle').forEach(t => {{
  const content = t.nextElementSibling;
  if(content) content.style.display = 'none';
  t.addEventListener('click', () => {{
    if(!content) return;
    const hidden = content.style.display === 'none';
    content.style.display = hidden ? 'block' : 'none';
    if(t.classList.contains('holdings-toggle')) t.setAttribute('aria-expanded', String(hidden));
    t.style.opacity = hidden ? '0.7' : '1';
  }});
}});

!function(){{
  const dialog=document.getElementById('holding-chart-dialog'),stage=document.getElementById('holding-chart-stage'),title=document.getElementById('holding-chart-title');
  if(!dialog||!stage||!title)return;
  dialog.querySelector('.chart-close').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('click',event=>{{if(event.target===dialog)dialog.close()}});
  function candleSvg(data){{
    const candles=data.candles||[],W=800,H=460,p={{l:68,r:94,t:44,b:44}},priceH=270,volumeTop=340,volumeH=72,innerW=W-p.l-p.r;
    const values=candles.flatMap(c=>[c.low,c.high]),lo=Math.min(...values),hi=Math.max(...values),span=Math.max(hi-lo,.0001),maxVolume=Math.max(...candles.map(c=>c.volume||0),1);
    const y=value=>p.t+(hi-value)/span*priceH,x=index=>p.l+(index+.5)/candles.length*innerW,body=Math.max(3,Math.min(10,innerW/candles.length*.58));
    const fmt=value=>value<1?value.toFixed(3):value.toFixed(2),dateLabel=time=>new Date(time*1000).toLocaleDateString('en-US',{{month:'short',day:'numeric'}});
    const grid=[0,.25,.5,.75,1].map(q=>{{const yy=p.t+q*priceH,val=hi-q*span;return `<line x1="${{p.l}}" y1="${{yy}}" x2="${{W-p.r}}" y2="${{yy}}" stroke="#24242d" stroke-dasharray="2 5"/><text x="${{p.l-9}}" y="${{yy+3}}" text-anchor="end" fill="#777388" font-size="9">${{fmt(val)}}</text>`}}).join('');
    const bars=candles.map((c,i)=>{{const xx=x(i),up=c.close>=c.open,color=up?'#45d7b2':'#ff5868',top=y(Math.max(c.open,c.close)),height=Math.max(1,Math.abs(y(c.open)-y(c.close))),volHeight=(c.volume||0)/maxVolume*volumeH,active=i===candles.length-1;return `<line x1="${{xx}}" y1="${{y(c.high)}}" x2="${{xx}}" y2="${{y(c.low)}}" stroke="${{color}}" stroke-width="${{active?1.8:1.25}}"/><rect x="${{xx-body/2}}" y="${{top}}" width="${{body}}" height="${{height}}" rx="1" fill="${{up?'#102b27':color}}" fill-opacity="${{up?.82:.9}}" stroke="${{color}}" stroke-width="${{active?1.8:1.2}}" ${{active?'filter="url(#active-glow)"':''}}/><rect x="${{xx-body/2}}" y="${{volumeTop+volumeH-volHeight}}" width="${{body}}" height="${{volHeight}}" rx="1" fill="${{color}}" opacity="${{active?.62:.28}}"/>`}}).join('');
    const point=(item,label,color,above)=>{{if(!item||!Number.isFinite(item.price))return '';const xx=x(item.index),yy=y(item.price),ty=above?Math.max(12,yy-10):Math.min(volumeTop-5,yy+15);return `<circle cx="${{xx}}" cy="${{yy}}" r="3" fill="${{color}}"/><text x="${{xx}}" y="${{ty}}" text-anchor="middle" fill="${{color}}" font-size="10" font-weight="600">${{label}} ${{fmt(item.price)}}</text>`}};
    const highLow=point(data.highest,'HIGH','#d7b56d',true)+point(data.lowest,'LOW','#75c4df',false);
    const first=candles[0],last=candles[candles.length-1];
    const lastX=x(candles.length-1),lastY=y(last.close),weekMove=(last.close/last.open-1)*100,moveColor=weekMove>=0?'#45d7b2':'#ff5868',lastClose=`<line x1="${{lastX+6}}" y1="${{lastY}}" x2="${{W-p.r+8}}" y2="${{lastY}}" stroke="#d4b873" stroke-dasharray="3 3"/><rect x="${{W-p.r+7}}" y="${{lastY-10}}" width="82" height="20" rx="6" fill="#1b1813" stroke="#7d6841"/><text x="${{W-p.r+48}}" y="${{lastY+3}}" text-anchor="middle" fill="#f0d99f" font-size="10" font-weight="700">${{fmt(last.close)}}</text>`;
    const summary=`<text x="${{p.l}}" y="22" fill="#777388" font-size="9" letter-spacing="1.2">ACTIVE WEEK</text><text x="${{p.l+78}}" y="22" fill="#e7e3ef" font-size="11" font-weight="700">O ${{fmt(last.open)}}  H ${{fmt(last.high)}}  L ${{fmt(last.low)}}  C ${{fmt(last.close)}}</text><text x="${{W-p.r}}" y="22" text-anchor="end" fill="${{moveColor}}" font-size="11" font-weight="700">${{weekMove>=0?'+':''}}${{weekMove.toFixed(2)}}%</text>`;
    return `<svg viewBox="0 0 ${{W}} ${{H}}" role="img" aria-label="${{data.symbol}} 9-month chart with exactly 39 weekly candlesticks; last close ${{fmt(last.close)}}"><defs><filter id="active-glow" x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="2.3" result="blur"/><feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge></filter><linearGradient id="chart-bg" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#0d0d13"/><stop offset="1" stop-color="#07070a"/></linearGradient></defs><rect width="${{W}}" height="${{H}}" fill="url(#chart-bg)"/>${{summary}}${{grid}}<line x1="${{p.l}}" y1="${{volumeTop-10}}" x2="${{W-p.r}}" y2="${{volumeTop-10}}" stroke="#292932"/><text x="${{p.l}}" y="${{volumeTop+5}}" fill="#777388" font-size="8" letter-spacing="1.2">VOLUME</text>${{bars}}${{highLow}}${{lastClose}}<text x="${{x(0)}}" y="${{H-19}}" text-anchor="middle" fill="#b59662" font-size="9" font-weight="600">FIRST</text><text x="${{x(0)}}" y="${{H-7}}" text-anchor="middle" fill="#a8a4ba" font-size="9">${{dateLabel(first.time)}}</text><text x="${{lastX}}" y="${{H-19}}" text-anchor="middle" fill="#b59662" font-size="9" font-weight="600">LAST</text><text x="${{lastX}}" y="${{H-7}}" text-anchor="middle" fill="#a8a4ba" font-size="9">${{dateLabel(last.time)}}</text></svg>`;
  }}
  async function openChart(cell){{
    const symbol=cell.dataset.chartSymbol,name=cell.dataset.chartName||symbol;title.textContent=`${{cell.textContent.trim()}} · ${{name}}`;stage.innerHTML='<div class="chart-status">Loading weekly candles…</div>';dialog.showModal();
    try{{const response=await fetch('/api/stock-chart?symbol='+encodeURIComponent(symbol),{{cache:'no-store'}});if(!response.ok)throw new Error();const data=await response.json();stage.innerHTML=candleSvg(data)}}catch(error){{stage.innerHTML='<div class="chart-status">Chart temporarily unavailable. Try again shortly.</div>'}}
  }}
  document.querySelectorAll('.chart-ticker').forEach(cell=>{{cell.addEventListener('click',()=>openChart(cell));cell.addEventListener('keydown',event=>{{if(event.key==='Enter'||event.key===' '){{event.preventDefault();openChart(cell)}}}})}});
}}();
</script>
</body>
</html>"""


def fetch_polymarket_win_rate():
    """Calculate win rate from all Polymarket trades — buy avg vs sell avg per position."""
    try:
        import requests
        wallet = "0xC1541b2af765e4d1013337084D889d0DB302Aa0e"
        offset = 0
        all_activity = []
        while True:
            r = requests.get(f"https://data-api.polymarket.com/activity?user={wallet.lower()}&limit=100&offset={offset}", timeout=15)
            batch = r.json()
            if not batch:
                break
            all_activity.extend(batch)
            if len(batch) < 100:
                break
            offset += 100

        from collections import defaultdict
        positions = defaultdict(lambda: {"buys": [], "sells": []})
        for a in all_activity:
            token = a.get("asset", "?")
            side = a.get("side", "")
            price = float(a.get("price", 0))
            size = float(a.get("size", 0))
            usdc = float(a.get("usdcSize", 0))
            if side == "BUY" and price > 0:
                positions[token]["buys"].append({"price": price, "size": size, "usdc": usdc})
            elif side == "SELL" and price > 0:
                positions[token]["sells"].append({"price": price, "size": size, "usdc": usdc})

        wins = 0
        losses = 0
        for token, data in positions.items():
            if not data["buys"] or not data["sells"]:
                continue
            buy_total = sum(b["usdc"] for b in data["buys"])
            buy_qty = sum(b["size"] for b in data["buys"])
            avg_buy = buy_total / buy_qty if buy_qty > 0 else 0
            sell_total = sum(s["usdc"] for s in data["sells"])
            sell_qty = sum(s["size"] for s in data["sells"])
            avg_sell = sell_total / sell_qty if sell_qty > 0 else 0
            if avg_sell > avg_buy:
                wins += 1
            else:
                losses += 1

        total = wins + losses
        win_rate = (wins / total * 100) if total > 0 else 0
        return {"win_rate": win_rate, "wins": wins, "losses": losses, "total": total}
    except Exception as e:
        print(f"  ⚠ Win rate calc failed: {e}")
        return {"win_rate": 0, "wins": 0, "losses": 0, "total": 0}
def main():
    try:
        import scripts.build_quote_pool as _qp
        _qp.main()
    except Exception as _exc:
        print(f"  ⚠ quote pool rebuild skipped: {_exc}")

    print("🚀 Novaire Signal — generating daily brief...")

    print("  📡 Fetching weather...")
    weather = fetch_weather()

    print("  📰 Scraping Bangkok Post...")
    try:
        bangkok_news = fetch_bangkok_post()
        print(f"    ✅ {len(bangkok_news)} headlines")
    except Exception as e:
        print(f"    ❌ {e}")
        bangkok_news = []

    print("  📰 Scraping ZeroHedge...")
    try:
        zh_news = fetch_zerohedge()
        print(f"    ✅ {len(zh_news)} headlines")
    except Exception as e:
        print(f"    ❌ {e}")
        zh_news = [{"title": "ZeroHedge unavailable", "url": "#"}]

    print("  💱 Fetching FX rates (needed for portfolio conversion)...")
    try:
        fx = fetch_fx()
        print(f"    ✅ USD/CAD={fx['usdcad']:.4f}  AUD/USD={fx['audusd']:.4f}")
    except Exception as e:
        print(f"    ❌ {e}")
        fx = {"usdcad": 1.365, "audusd": 0.630}

    print("  💱 Fetching extended FX rates for display...")
    try:
        fx_rates = fetch_fx_rates()
        loaded_fx = sum(1 for v in fx_rates.values() if v.get("rate"))
        print(f"    ✅ {loaded_fx} FX pairs loaded")
    except Exception as e:
        print(f"    ❌ {e}")
        fx_rates = {}

    print("  📈 Fetching portfolio data (yfinance)...")
    holdings_source = HOLDINGS
    try:
        portfolio_data, holdings_source, gs_meta = fetch_portfolio(usdcad=fx["usdcad"], audusd=fx["audusd"])
        apply_completed_close_changes(portfolio_data, [h["ticker"] for h in holdings_source])
        loaded = sum(1 for v in portfolio_data.values() if v.get("price") is not None)
        print(f"    ✅ {loaded}/{len(holdings_source)} tickers loaded")
        if gs_meta:
            def _fmt_sheet_value(value):
                return f"{value:,}" if isinstance(value, (int, float)) else "?"
            print(f"    📊 Sheet: CAD=${_fmt_sheet_value(gs_meta.get('total_cad'))}  USD=${_fmt_sheet_value(gs_meta.get('total_usd'))}  ROI={gs_meta.get('roi_pct_str') or '?'}  ATH=${_fmt_sheet_value(gs_meta.get('ath'))}")
    except Exception as e:
        print(f"    ❌ {e}")
        portfolio_data = {}
        gs_meta = {}

    print("  🏦 Fetching RRSP total from its Google Sheet tab...")
    rrsp_meta = fetch_rrsp_totals(usdcad=fx["usdcad"])
    print("  ⚡ Updating net-worth close history (active accounts: TFSA/WS + RRSP)...")
    kraken_meta = fetch_kraken_totals()
    portfolio_history = load_portfolio_history(PORTFOLIO_HISTORY_PATH)
    if gs_meta.get("total_cad"):
        portfolio_history = upsert_daily_snapshot(portfolio_history, gs_meta, kraken_meta, rrsp_meta=rrsp_meta)
        save_portfolio_history(portfolio_history, PORTFOLIO_HISTORY_PATH)
        print(
            f"    ✅ TFSA C${gs_meta['total_cad']:,.2f} · "
            f"RRSP C${float(rrsp_meta.get('total_cad') or 0):,.2f} ({rrsp_meta.get('total_source', 'unavailable')}) · "
            "Kraken inactive (historical records preserved) · "
            f"{len(portfolio_history.get('snapshots', []))} daily closes"
        )
    else:
        print("    ⚠️  Incomplete Sheet totals; preserving the last verified close")
    tracker_model = build_tracker_model(portfolio_history)
    parity_problems = sheet_net_worth_parity(tracker_model, {
        "tfsa_ws": gs_meta.get("total_cad"),
        "rrsp": rrsp_meta.get("total_cad"),
        "kraken": kraken_meta.get("total_cad") if float(kraken_meta.get("total_usd") or 0) > 0 and "kraken" in ACTIVE_NET_WORTH_ACCOUNTS else None,
    }) if gs_meta.get("total_cad") else []
    for problem in parity_problems:
        print(f"    ⚠️  Net-worth parity: {problem}")
    net_worth_tracker_html = render_tracker_html(
        tracker_model,
        live_snapshot=build_live_tfsa_snapshot(gs_meta),
    )
    crypto_weighting_html = build_kraken_weighting_component(kraken_meta)

    print("  🏦 Pricing RRSP holdings from its Google Sheet tab...")
    rrsp_quotes = {}
    if rrsp_meta.get("positions"):
        yahoo_to_symbol = {}
        for position in rrsp_meta["positions"]:
            yahoo_ticker = EXCHANGE_TO_TICKER.get(position.get("sheet_symbol")) or yahoo_symbol(position.get("sheet_symbol") or position["symbol"])
            yahoo_to_symbol[yahoo_ticker] = position["symbol"]
        yahoo_quotes = {}
        apply_completed_close_changes(yahoo_quotes, list(yahoo_to_symbol))
        rrsp_quotes = {yahoo_to_symbol[ticker]: quote_data for ticker, quote_data in yahoo_quotes.items()}
        print(f"    ✅ {len(rrsp_meta['positions'])} RRSP positions · C${rrsp_meta['total_cad']:,.0f} · largest {rrsp_meta['positions'][0]['symbol']}")
    else:
        print("    ⚠️  RRSP tab returned no positions")

    print("  🔍 Fetching catalysts (yfinance news)...")
    sorted_holdings = sorted(
        [h["ticker"] for h in (holdings_source or HOLDINGS) if not h.get("covered_call")],
        key=lambda t: (portfolio_data.get(t, {}).get("value") or 0),
        reverse=True
    )
    top5 = sorted_holdings[:5]
    mover_tickers = [ticker for ticker in sorted_holdings if abs(portfolio_data.get(ticker, {}).get("close_change") or 0) >= 5]
    catalyst_tickers = list(dict.fromkeys(top5 + mover_tickers))
    try:
        catalysts = fetch_catalysts(catalyst_tickers)
        found = sum(1 for value in catalysts.values() if value)
        print(f"    ✅ Catalysts for {', '.join(catalyst_tickers)} ({found}/{len(catalyst_tickers)} with verified news ≤14d)")
    except Exception as e:
        print(f"    ❌ {e}")
        catalysts = {}

    print("  🪙 Fetching commodities (Investing.com)...")
    try:
        commodities = fetch_commodities()
        loaded_c = sum(1 for v in commodities.values() if v.get("price"))
        print(f"    ✅ {loaded_c}/{len(commodities)} commodities loaded")
        # Edge fallback: Vercel's IPs get a page from Trading Economics that
        # doesn't parse, so /api/commodities reads this daily print instead.
        u = commodities.get("URANIUM_SPOT") or {}
        if u.get("price") and u.get("source") == "Trading Economics":
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "uranium_cache.json"), "w") as f:
                json.dump({"symbol": "URANIUM_SPOT", "name": "Uranium", "price": u["price"],
                           "change": u.get("change"), "source": "Trading Economics (daily snapshot)",
                           "period": u.get("period"), "quoteTime": u.get("quote_time")}, f)
    except Exception as e:
        print(f"    ❌ {e}")
        commodities = {}

    print("  🌐 Fetching crypto (Binance)...")
    try:
        crypto = fetch_crypto()
        loaded_cr = sum(1 for v in crypto.values() if v.get("price"))
        print(f"    ✅ {loaded_cr} crypto prices loaded")
    except Exception as e:
        print(f"    ❌ {e}")
        crypto = {}

    print("  📊 Fetching Wall Street index futures...")
    try:
        market_futures = fetch_market_futures()
        loaded_f = sum(1 for v in market_futures.values() if v.get("price") is not None)
        print(f"    ✅ {loaded_f}/{len(MARKET_FUTURES)} futures loaded")
    except Exception as e:
        print(f"    ❌ {e}")
        market_futures = {}

    print("  👟 Fetching Nike + CSI 300...")
    try:
        market_signals = fetch_market_signals()
        loaded_s = sum(1 for v in market_signals.values() if v.get("price") is not None)
        print(f"    ✅ {loaded_s}/{len(MARKET_SIGNALS)} market signals loaded")
    except Exception as e:
        print(f"    ❌ {e}")
        market_signals = {}

    print("  📉 Fetching major cash indexes...")
    try:
        market_indices = fetch_market_indices()
        loaded_i = sum(1 for v in market_indices.values() if v.get("price") is not None)
        print(f"    ✅ {loaded_i}/{len(MARKET_INDICES)} cash indexes loaded")
    except Exception as e:
        print(f"    ❌ {e}")
        market_indices = {}

    # FX already fetched before portfolio; ensure fallback exists
    if not fx:
        fx = {"usdcad": 1.365, "audusd": 0.630}

    # ── Polymarket (Novairecito) — top open bets + wins/losses only ──
    print("  🎰 Fetching Polymarket positions...")
    poly = fetch_polymarket()
    poly_html = ""
    if poly["positions"]:
        pm_wr_summary = fetch_polymarket_win_rate()
        bets_html = ""
        for p in poly["positions"][:4]:  # Show top 4 open bets by weight
            pnl = p["pct_pnl"]
            pnl_color = "var(--green)" if pnl >= 0 else "var(--red)"
            pnl_str = f"+{pnl:.1f}%" if pnl >= 0 else f"{pnl:.1f}%"
            bets_html += f'<div style="display:flex;justify-content:space-between;padding:3px 0;font-size:.75rem"><span style="color:var(--text)">{p["outcome"]} · {p["title"][:40]}...</span><span style="font-weight:600;color:{pnl_color}">{pnl_str}</span></div>'
        settled = pm_wr_summary['wins'] + pm_wr_summary['losses']
        win_rate = (pm_wr_summary['wins'] / settled * 100) if settled else 0
        poly_html = f'''<details class="card signal-accordion trading-accordion compact-market-accordion" id="polymarket-card">
  <summary><span class="card-title"><span class="compact-peer-icon">🎰</span> <span class="compact-peer-label">Polymarket · Novairecito</span></span><span class="accordion-score"><b>{pm_wr_summary['wins']}W / {pm_wr_summary['losses']}L</b> · {win_rate:.0f}% win</span></summary>
  <div class="signal-accordion-body">
    <div style="font-size:.7rem;color:var(--mute);padding-bottom:4px">Geopolitics & Event Contracts</div>
    {bets_html}
  </div>
</details>'''

    # ── Alpaca (Novaire's bot) ──
    print("  📈 Fetching Alpaca positions...")
    alpaca = fetch_alpaca()
    alpaca_html = ""
    if alpaca["funded"]:
        def _alp_rows(positions, label):
            rows = ""
            for p in positions:
                pnl = p["pct_pnl"]
                pnl_color = "var(--green)" if pnl >= 0 else "var(--red)"
                pnl_str = f"+{pnl:.1f}%" if pnl >= 0 else f"{pnl:.1f}%"
                weight = float(p.get("portfolio_weight", 0))
                rows += f'<div data-alpaca-symbol="{p["symbol"]}" style="display:flex;justify-content:space-between;padding:3px 0;font-size:.75rem"><span style="color:var(--text)">🟢 {p["symbol"]} <span class="alpaca-weight" style="color:var(--mute)">· {weight:.1f}% weight</span></span><span style="font-weight:600;color:{pnl_color}">{pnl_str}</span></div>'
            if not positions:
                rows = f'<div style="font-size:.75rem;color:var(--mute);padding:3px 0">No open positions</div>'
            return rows

        all_positions = alpaca.get("tier2_positions", []) + alpaca.get("tier1_positions", [])
        all_positions.sort(key=lambda x: float(x.get("market_value", 0)), reverse=True)
        total_trades = int(alpaca.get("t1_trade_count", 0)) + int(alpaca.get("t2_trade_count", 0))
        total_equity = float(alpaca.get("equity", 0))
        total_roi = float(alpaca.get("inception_roi", 0))
        total_color = "var(--green)" if total_roi >= 0 else "var(--red)"
        total_str = f"+{total_roi:.1f}%" if total_roi >= 0 else f"{total_roi:.1f}%"
        all_rows = _alp_rows(all_positions, "All")

        alpaca_html = f"""<details class="card signal-accordion trading-accordion compact-market-accordion" id="darvas-card">
    <summary><span class="card-title"><span class="compact-peer-icon">🦙</span> <span class="compact-peer-label">Alpaca · Novairecito</span></span><span class="accordion-score">Inception ROI <b data-darvas-roi style="color:{total_color}">{total_str}</b></span></summary>
    <div class="signal-accordion-body">
      <div style="font-size:.65rem;color:var(--mute);margin-bottom:6px">Live Alpaca holdings · {total_trades} trades · Since Feb 24, 2026</div>
      <div data-alpaca-positions>
      {all_rows}
      </div>
    </div>
  </details><script>document.getElementById("darvas-card")?.removeAttribute("open");</script>"""

    # ── Crypto Strategy / Kraken Margin ──
    # Removed May 29, 2026: Novaire is not holding crypto for now, so the
    # portfolio page should not show Kraken margin or crypto strategy blocks.
    kraken_html = ""

    zodiac    = get_zodiac()
    doy       = day_of_year()
    thai_word = pick(THAI_WORDS, 5)
    spanish_word = pick(SPANISH_WORDS, 7)
    motivation = pick(MOTIVATION_QUOTES, 11)

    print("  📡 Refreshing Signal Feed (xurl → feed.json)...")
    try:
        import subprocess, os as _os
        result = subprocess.run(
            ["python3", "scripts/fetch_feed.py"],
            capture_output=True, text=True, timeout=420,
            cwd=_os.path.dirname(_os.path.abspath(__file__))
        )
        if result.returncode == 0:
            feed_health = json.loads(Path('feed.json').read_text())
            print('    FEED_HEALTH ' + json.dumps(feed_health.get('diagnostics', {})))
            print('    ✅ Signal retrieval verified' if feed_health.get('ok') else '    ⚠️ Signal retrieval unavailable; failure status published')
        else:
            print(f"    ⚠️  fetch_feed.py: {result.stderr[-150:]}")
    except Exception as e:
        print(f"    ⚠️  Signal feed refresh failed: {e}")

    print("  🎬 Fetching trending recs...")
    try:
        rec_movie, rec_book = fetch_trending_recs()
        print(f"    ✅ Movie: {rec_movie['title'][:40]} | Book: {rec_book['title'][:40]}")
    except Exception as e:
        print(f"    ❌ {e}")
        rec_movie, rec_book = None, None

    print("  🏛️ Building Fed Signal...")
    fed_signal = fetch_fed_signal()
    print(f"    ✅ Next FOMC: {fed_signal['next_decision']} ({fed_signal['days_until']} days)")

    if show_biweekly_monday_section():
        print("  🌍 Building Top 5 Economies...")
        economies = fetch_top5_economies()
        print(f"    ✅ {len(economies)} economies loaded")
    else:
        print("  🌍 Top 5 Economies hidden until next biweekly Monday")
        economies = []

    suggested_tweet = build_suggested_tweet(gs_meta=gs_meta, fed_signal=fed_signal, zh_news=zh_news)

    print("  ☑ Refreshing Google Tasks · Daily...")
    google_tasks = refresh_daily_tasks()
    task_state = google_tasks.get("refresh_state", "unavailable")
    task_icon = "✅" if task_state == "synced" else "⚠️"
    print(f"    {task_icon} {len(google_tasks.get('tasks') or [])} tasks · {task_state}")

    print("  🎨 Generating HTML...")
    html = render_html(
        weather, bangkok_news, zh_news, portfolio_data, catalysts,
        commodities, crypto, fx, zodiac, thai_word, motivation,
        rec_movie=rec_movie, rec_book=rec_book, fx_rates=fx_rates,
        holdings_source=holdings_source, gs_meta=gs_meta,
        spanish_word=spanish_word,
        poly_html=poly_html,
        alpaca_html=alpaca_html,
        fed_signal=fed_signal,
        economies=economies,
        suggested_tweet=suggested_tweet,
        market_futures=market_futures,
        market_indices=market_indices,
        google_tasks=google_tasks,
        market_signals=market_signals,
    )

    print("  📦 Generating portfolio page...")

    # ── Bot Accounts for Portfolio page (full $ detail) ──
    bot_accounts_html = ""

    # Polymarket · Novairecito
    print("  🎰 Calculating Polymarket win rate...")
    pm_wr = fetch_polymarket_win_rate()
    poly_full = fetch_polymarket()
    if poly_full["positions"] or poly_full.get("total_account", 0) > 0:
        pm_inception = 222.00  # confirmed by Novaire Mar 15  # reset 2026-03-03
        pm_rows = ""
        # Re-fetch with full data for portfolio page
        try:
            import urllib.request as _ur
            _proxy = "0xC1541b2af765e4d1013337084D889d0DB302Aa0e"
            _req = _ur.Request(f"https://data-api.polymarket.com/positions?user={_proxy}", headers={"User-Agent": "Mozilla/5.0"})
            with _ur.urlopen(_req, timeout=10) as _resp:
                _positions = json.loads(_resp.read())
            pm_pos_val = 0
            open_positions = []
            for _p in _positions:
                _val = float(_p.get("currentValue", 0))
                if _val < 0.01:
                    continue
                _title = _p.get("title", "?")
                if len(_title) > 55:
                    _title = _title[:52] + "..."
                _pnl = float(_p.get("percentPnl", 0))
                _init = float(_p.get("initialValue", 0))
                pm_pos_val += _val
                open_positions.append({
                    "title": _title,
                    "outcome": _p.get("outcome", ""),
                    "value": _val,
                    "init": _init,
                    "pnl": _pnl,
                })
            open_positions.sort(key=lambda x: x["value"], reverse=True)
            for _p in open_positions[:4]:
                _pnl = _p["pnl"]
                _pnl_color = "var(--green)" if _pnl >= 0 else "var(--red)"
                _pnl_str = f"+{_pnl:.1f}%" if _pnl >= 0 else f"{_pnl:.1f}%"
                pm_rows += f'<tr><td style="font-size:.75rem">{_p["outcome"]} · {_p["title"]}</td><td style="text-align:right;font-size:.75rem;color:{_pnl_color};font-weight:600">{_pnl_str}</td></tr>'
            pm_total = poly_full.get("total_account", pm_pos_val)
            pm_cash = pm_total - pm_pos_val
        except:
            pm_rows = ""
            pm_total = 0
            pm_cash = 0
            pm_inception = 222.00  # confirmed by Novaire Mar 15  # reset 2026-03-03

        bot_accounts_html += f"""<div class="card">
    <div class="card-title">🎰 Polymarket · Novairecito</div>
    <div style="display:flex;justify-content:space-between;padding:4px 0;font-size:.7rem;color:var(--mute)"><span>Account: Barron147</span><span>Total: ${pm_total:.2f}</span></div>
    <div style="display:flex;justify-content:space-between;padding:4px 0 8px;font-size:.75rem;border-bottom:1px solid var(--border)"><span>Wins vs Losses</span><span>{pm_wr['wins']}W / {pm_wr['losses']}L · {pm_wr['total']} trades</span></div>
    <div class="collapse-toggle" style="font-size:.65rem;font-weight:600;color:var(--gold);letter-spacing:.1em;text-transform:uppercase;margin-top:6px">Top 4 Open Bets</div>
    <div><table style="width:100%;border-collapse:collapse">
      <tr style="font-size:.65rem;color:var(--mute);border-bottom:1px solid var(--border)"><th style="text-align:left;padding:4px 0">Contract</th><th style="text-align:right">Open ROI</th></tr>
      {pm_rows}
      <tr style="border-top:1px solid var(--border)"><td style="font-size:.75rem;padding-top:6px">💵 Cash</td><td style="text-align:right;font-size:.75rem;padding-top:6px">${pm_cash:.2f}</td></tr>
    </table></div>
  </div>"""

    # Alpaca — unified Livermore Darvis view
    alpaca_full = fetch_alpaca()
    alpaca_positions = (alpaca_full.get("tier1_positions", []) + alpaca_full.get("tier2_positions", [])) if alpaca_full else []
    missing_alpaca_bars = [position["symbol"] for position in alpaca_positions if not position.get("completed_market_date")]
    if missing_alpaca_bars:
        alpaca_daily_quotes = {}
        apply_completed_close_changes(alpaca_daily_quotes, missing_alpaca_bars)
        for position in alpaca_positions:
            quote_data = alpaca_daily_quotes.get(position["symbol"], {})
            if quote_data:
                position.update({key: quote_data.get(key) for key in ("close_change", "day_high", "day_low", "completed_market_date")})
                position["daily_quote_source"] = "Yahoo completed daily bar"
    if alpaca_full.get("funded"):
        all_positions = (alpaca_full.get("tier2_positions", []) + alpaca_full.get("tier1_positions", []))
        all_positions.sort(key=lambda p: float(p.get("market_value", 0)), reverse=True)

        rows = ""
        for _ap in all_positions:
            _sym = _ap.get("symbol", "?")
            _side = "Long" if _ap.get("side") == "long" else "Short"
            _mval = float(_ap.get("market_value", 0))
            _cost = float(_ap.get("cost", _ap.get("cost_basis", 0)))
            _pnl = float(_ap.get("pct_pnl", 0))
            _pnl_color = "var(--green)" if _pnl >= 0 else "var(--red)"
            _pnl_str = f"+{_pnl:.1f}%" if _pnl >= 0 else f"{_pnl:.1f}%"
            rows += f'<tr><td style="font-size:.75rem">{_side} · {_sym}</td><td style="text-align:right;font-size:.75rem">${_cost:.2f}</td><td style="text-align:right;font-size:.75rem">${_mval:.2f}</td><td style="text-align:right;font-size:.75rem;color:{_pnl_color};font-weight:600">{_pnl_str}</td></tr>'
        if not rows:
            rows = '<tr><td colspan="4" style="font-size:.75rem;color:var(--mute);padding:4px 0">No open positions</td></tr>'

        cash_total = float(alpaca_full.get("cash", 0))
        total_equity = float(alpaca_full.get("equity", 0))
        total_roi = float(alpaca_full.get("inception_roi", 0))
        total_roi_color = "var(--green)" if total_roi >= 0 else "var(--red)"
        total_roi_str = f"+{total_roi:.1f}%" if total_roi >= 0 else f"{total_roi:.1f}%"
        total_realized = float(alpaca_full.get("t1_realized", 0)) + float(alpaca_full.get("t2_realized", 0))
        total_trades = int(alpaca_full.get("t1_trade_count", 0)) + int(alpaca_full.get("t2_trade_count", 0))
        total_realized_color = "var(--green)" if total_realized >= 0 else "var(--red)"
        total_realized_str = f"+${total_realized:.2f}" if total_realized >= 0 else f"-${abs(total_realized):.2f}"

        bot_accounts_html += f"""<div class="card">
    <div class="card-title">🦙 Alpaca · Novairecito</div>
    <div style="display:flex;justify-content:space-between;padding:4px 0;font-size:.7rem;color:var(--mute)"><span>Inception: $500.00 · {total_trades} trades</span><span>Unified Alpaca book</span></div>
    <div class="collapse-toggle" style="font-size:.65rem;font-weight:600;color:var(--gold);letter-spacing:.1em;text-transform:uppercase">Positions ({len(all_positions)})</div>
    <div>
    <table style="width:100%;border-collapse:collapse">
      <tr style="font-size:.65rem;color:var(--mute);border-bottom:1px solid var(--border)"><th style="text-align:left;padding:4px 0">Position</th><th style="text-align:right">Cost</th><th style="text-align:right">Value</th><th style="text-align:right">P&L</th></tr>
      {rows}
      <tr style="border-top:1px solid var(--border)"><td style="font-size:.75rem;padding-top:6px">💵 Cash</td><td></td><td style="text-align:right;font-size:.75rem;padding-top:6px">${cash_total:.2f}</td><td></td></tr>
    </table>
    <div style="display:flex;justify-content:space-between;padding:5px 0 0;border-top:1px solid var(--border);font-size:.75rem"><span style="color:var(--mute)">Realized P&amp;L</span><span style="color:{total_realized_color};font-weight:600">{total_realized_str}</span></div>
    <div style="display:flex;justify-content:space-between;padding:4px 0 0;font-size:.85rem;font-weight:700"><span>Total: ${total_equity:.2f}</span><span style="color:{total_roi_color}">Inception ROI: {total_roi_str}</span></div>
    </div>
  </div>"""

    # ── Evolution Fund ──
    print("  🏛️ Fetching Evolution Fund positions...")
    evo_fund_html = ""
    evo_snapshot = {}
    evo_daily_positions = []
    try:
        EVO_HOLDINGS = [
            {"ticker": "PHYS",  "name": "Gold (Sprott)",         "shares": 16827, "avg_entry": 36.95},
            {"ticker": "URNM",  "name": "Uranium",               "shares": 6000,  "avg_entry": 67.72},
            {"ticker": "GRID",  "name": "Grid Infrastructure",   "shares": 2177,  "avg_entry": 176.81},
            {"ticker": "PSLV",  "name": "Silver (Sprott)",       "shares": 8545,  "avg_entry": 29.02},
            {"ticker": "COPX",  "name": "Copper Miners",         "shares": 2000,  "avg_entry": 83.96},
            {"ticker": "COPP",  "name": "Copper",                "shares": 5047,  "avg_entry": 43.60},
            {"ticker": "URNJ",  "name": "Jr Uranium",            "shares": 3151,  "avg_entry": 34.91},
            {"ticker": "SGDJ",  "name": "Gold Miners",           "shares": 1002,  "avg_entry": 109.73},
            {"ticker": "AAPL",  "name": "Apple",                 "shares": 31,    "avg_entry": 261.55},
            {"ticker": "CEG",   "name": "Constellation Energy",  "shares": 177,   "avg_entry": 312.30},
            {"ticker": "VST",   "name": "Vistra Energy",         "shares": 322,   "avg_entry": 170.54},
        ]
        EVO_BTC = {"shares": 6.72, "avg_entry": 65500.00, "name": "Bitcoin (8% alloc)"}

        # Fetch live prices
        evo_tickers = [h["ticker"] for h in EVO_HOLDINGS]
        _evo_daily = {ticker: {} for ticker in evo_tickers}
        apply_completed_close_changes(_evo_daily, evo_tickers)
        import yfinance as _yf
        _evo_data = _yf.download(evo_tickers, period="2d", progress=False)
        _evo_close = _evo_data.get("Close", _evo_data.get(("Close",), None))

        # Bitcoin is an Evolution Fund position, not the removed Kraken margin book.
        btc_price = None
        try:
            _btc = _yf.Ticker("BTC-USD")
            btc_price = float(_btc.history(period="1d")["Close"].iloc[-1])
        except:
            btc_price = EVO_BTC["avg_entry"]

        evo_rows = ""
        evo_total_value = 0
        evo_total_cost = 0

        for h in EVO_HOLDINGS:
            sym = h["ticker"]
            shares = h["shares"]
            avg = h["avg_entry"]
            cost = shares * avg
            try:
                if _evo_daily.get(sym, {}).get("close_price") is not None:
                    price = float(_evo_daily[sym]["close_price"])
                elif hasattr(_evo_close, "columns") and sym in _evo_close.columns:
                    price = float(_evo_close[sym].dropna().iloc[-1])
                else:
                    price = float(_evo_close[sym].dropna().iloc[-1]) if sym in str(_evo_close) else avg
            except:
                price = avg
            value = shares * price
            daily_change = _evo_daily.get(sym, {}).get("close_change")
            gl = value - cost
            gl_pct = (gl / cost * 100) if cost > 0 else 0
            evo_total_value += value
            evo_total_cost += cost
            evo_snapshot[sym] = {"price": round(price, 2), "gl": round(gl_pct, 1)}
            evo_daily_positions.append({"symbol": sym, "value": value, "change": daily_change})
            gl_color = "var(--green)" if gl >= 0 else "var(--red)"
            gl_str = f"+${gl:,.0f}" if gl >= 0 else f"-${abs(gl):,.0f}"
            pct_str = f"+{gl_pct:.1f}%" if gl_pct >= 0 else f"{gl_pct:.1f}%"
            evo_rows += f'<tr><td class="ticker">{sym}</td><td style="font-size:.78rem">{h["name"]}</td><td style="text-align:right;font-size:.78rem">{shares:,}</td><td style="text-align:right;font-size:.78rem">${price:,.2f}</td><td style="text-align:right;font-size:.78rem">${value:,.0f}</td><td style="text-align:right;font-size:.78rem;color:{gl_color}">{gl_str}</td><td style="text-align:right;font-size:.78rem;color:{gl_color};font-weight:600">{pct_str}</td></tr>'

        btc_cost = EVO_BTC["shares"] * EVO_BTC["avg_entry"]
        btc_value = EVO_BTC["shares"] * btc_price
        btc_gl = btc_value - btc_cost
        btc_pct = (btc_gl / btc_cost * 100) if btc_cost > 0 else 0
        evo_total_value += btc_value
        evo_total_cost += btc_cost
        evo_snapshot["BTC"] = {"price": round(btc_price, 2), "gl": round(btc_pct, 1)}
        evo_daily_positions.append({"symbol": "BTC", "value": btc_value, "change": crypto.get("BTC", {}).get("change")})
        btc_color = "var(--green)" if btc_gl >= 0 else "var(--red)"
        btc_gl_str = f"+${btc_gl:,.0f}" if btc_gl >= 0 else f"-${abs(btc_gl):,.0f}"
        btc_pct_str = f"+{btc_pct:.1f}%" if btc_pct >= 0 else f"{btc_pct:.1f}%"
        evo_rows += f'<tr><td class="ticker">BTC</td><td style="font-size:.78rem">{EVO_BTC["name"]}</td><td style="text-align:right;font-size:.78rem">{EVO_BTC["shares"]}</td><td style="text-align:right;font-size:.78rem">${btc_price:,.2f}</td><td style="text-align:right;font-size:.78rem">${btc_value:,.0f}</td><td style="text-align:right;font-size:.78rem;color:{btc_color}">{btc_gl_str}</td><td style="text-align:right;font-size:.78rem;color:{btc_color};font-weight:600">{btc_pct_str}</td></tr>'

        evo_gl_total = evo_total_value - evo_total_cost
        evo_roi = (evo_gl_total / evo_total_cost * 100) if evo_total_cost > 0 else 0
        evo_roi_color = "var(--green)" if evo_roi >= 0 else "var(--red)"
        evo_roi_str = f"+{evo_roi:.2f}%" if evo_roi >= 0 else f"{evo_roi:.2f}%"
        evo_gl_str = f"+${evo_gl_total:,.0f}" if evo_gl_total >= 0 else f"-${abs(evo_gl_total):,.0f}"
        evo_daily_gl, evo_daily_pct = position_weighted_daily_gain_loss(evo_daily_positions)
        evo_daily_class = "positive" if evo_daily_gl >= 0 else "negative"
        evo_all_time_class = "positive" if evo_gl_total >= 0 else "negative"
        evo_daily_gl_str = f"+${evo_daily_gl:,.0f}" if evo_daily_gl >= 0 else f"-${abs(evo_daily_gl):,.0f}"
        evo_daily_pct_str = f"+{evo_daily_pct:.2f}%" if evo_daily_pct >= 0 else f"{evo_daily_pct:.2f}%"

        evo_fund_html = f"""<div class="card">
    <div class="card-title">🏛️ Evolution Fund <a href="/portfolio/evolutionfund" style="margin-left:8px;font-size:.5rem;font-weight:600;letter-spacing:.1em;color:#22d3ee;background:rgba(34,211,238,.1);border:1px solid rgba(34,211,238,.25);padding:2px 8px;border-radius:10px;text-decoration:none;vertical-align:middle">⚡ CC Strategy</a></div>
    <div style="display:flex;justify-content:space-between;padding:4px 0 8px;font-size:.68rem;color:var(--mute)"><span>Negentropy Evolution Fund · Live Positions</span><span><a href="https://evolution.fund" style="color:var(--gold);text-decoration:none">evolution.fund</a></span></div>
    <div class="collapse-toggle" style="font-size:.65rem;font-weight:600;color:var(--gold);letter-spacing:.1em;text-transform:uppercase">Holdings ({len(EVO_HOLDINGS)+1} positions)</div>
    <div><table class="portfolio-table">
      <thead><tr>
        <th>Ticker</th><th>Position</th>
        <th style="text-align:right">Shares</th>
        <th style="text-align:right">Price</th>
        <th style="text-align:right">Value</th>
        <th style="text-align:right">G/L $</th>
        <th style="text-align:right">G/L %</th>
      </tr></thead>
      <tbody>{evo_rows}</tbody>
    </table></div>
    <div class="totals-row">
      <div class="total-item">
        <div class="total-label">Total Value</div>
        <div class="total-value usd">${evo_total_value:,.0f}</div>
      </div>
      <div class="total-item">
        <div class="total-label">Total Cost</div>
        <div class="total-value" style="color:var(--dim)">${evo_total_cost:,.0f}</div>
      </div>
      <div class="total-item">
        <div class="total-label">Daily Gain/Loss</div>
        <div class="total-value {evo_daily_class}">{evo_daily_gl_str}</div>
        <div class="{evo_daily_class}" style="font-size:.62rem;margin-top:2px">{evo_daily_pct_str} today</div>
      </div>
      <div class="total-item">
        <div class="total-label">All-Time Gain/Loss</div>
        <div class="total-value {evo_all_time_class}">{evo_gl_str} <span style="font-size:.72em;white-space:nowrap">· {evo_roi_str} ROI</span></div>
      </div>
    </div>
  </div>"""
        print(f"    ✅ Evolution Fund: {len(EVO_HOLDINGS)+1} positions, ${evo_total_value:,.0f} total value")
    except Exception as e:
        print(f"    ❌ Evolution Fund error: {e}")
        evo_fund_html = ""

    # Keep /portfolio/evolutionfund hardcoded strategy page in sync with daily prices/G-L
    try:
        static_brand_pages = (
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "portfolio", "evolutionfund", "index.html"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "portfolio", "evolutionfund", "philosophy.html"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "health", "index.html"),
        )
        for static_brand_page in static_brand_pages:
            sync_static_brand_page(static_brand_page)
        evo_strategy_path = static_brand_pages[0]
        if evo_snapshot and os.path.exists(evo_strategy_path):
            import re
            with open(evo_strategy_path, "r", encoding="utf-8") as f:
                evo_html = f.read()

            updated_count = 0
            for ticker, vals in evo_snapshot.items():
                pattern = rf'(\{{\s*ticker:\s*"{re.escape(ticker)}"[^\}}]*?price:\s*)([-0-9.]+)(,\s*gl:\s*)([-0-9.]+)'
                repl = lambda m, p=vals["price"], g=vals["gl"]: f'{m.group(1)}{p:.2f}{m.group(3)}{g:.1f}'
                evo_html, n = re.subn(pattern, repl, evo_html, count=1)
                updated_count += n

            if updated_count:
                with open(evo_strategy_path, "w", encoding="utf-8") as f:
                    f.write(evo_html)
                print(f"    ✅ Evolution CC strategy page refreshed ({updated_count} tickers)")
            else:
                print("    ⚠️  Evolution CC strategy page: no ticker matches found")
        else:
            print("    ⚠️  Evolution CC strategy page: skipped (no snapshot or file missing)")
    except Exception as e:
        print(f"    ⚠️  Evolution CC strategy page update failed: {e}")

    # Do not publish guessed holdings or fallback totals if the Sheet is down.
    # The last verified deployment remains available with its original timestamp.
    if not gs_meta.get("sheet_fetched_at_utc") or not holdings_source:
        raise RuntimeError("Portfolio Sheet unavailable; preserving last verified deployment")
    for key in ("total_cad", "total_usd", "ath"):
        value = gs_meta.get(key)
        if value is None or not math.isfinite(float(value)) or float(value) <= 0:
            raise RuntimeError(f"Portfolio Sheet {key} unavailable; refusing fallback totals")
    portfolio_html = render_portfolio_html(
        portfolio_data, catalysts, fx, holdings_source=holdings_source, gs_meta=gs_meta,
        bot_accounts_html=bot_accounts_html, evo_fund_html=evo_fund_html,
        net_worth_tracker_html=net_worth_tracker_html,
        crypto_weighting_html=crypto_weighting_html,
    )

    required_thai_markers = [
        'data-thai-expat-brief="verified"',
        'data-thai-url="http',
        'thai-news-summary',
        'Live check marker: expat brief has a real source',
    ]
    if not bangkok_news:
        required_thai_markers = ['Thailand expat news feed temporarily unavailable.']
    missing_thai_markers = [m for m in required_thai_markers if m not in html]
    if missing_thai_markers:
        raise RuntimeError(f"Thailand expat brief failed verification markers: {missing_thai_markers}")

    required_task_markers = [
        'id="google-daily-tasks-card"',
        'data-task-list="Daily"',
        'data-live-endpoint="/api/google-tasks"',
        "Google Tasks · ",
    ]
    missing_task_markers = [marker for marker in required_task_markers if marker not in html]
    if missing_task_markers:
        raise RuntimeError(f"Google Daily Tasks card failed verification markers: {missing_task_markers}")

    retired_hits = [marker for marker in RETIRED_HOME_MARKERS if marker in html]
    if retired_hits:
        raise RuntimeError(
            "Retired Novaire Signal product-voting UI detected; refusing to generate/deploy: "
            + repr(retired_hits)
        )

    disabled_hits = [marker for marker in DISABLED_HOME_MARKERS if marker in html]
    if disabled_hits:
        raise RuntimeError(
            "Disabled home UI detected; refusing to generate/deploy: "
            + repr(disabled_hits)
        )

    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(html)
    # Also copy to repo root for git push deploy
    import shutil
    repo_dir = os.path.dirname(os.path.abspath(__file__))
    repo_index = os.path.join(repo_dir, "index.html")
    shutil.copy2(OUTPUT, repo_index)

    # Portfolio page → portfolio/index.html
    portfolio_dir = os.path.join(repo_dir, "portfolio")
    os.makedirs(portfolio_dir, exist_ok=True)
    portfolio_path = os.path.join(portfolio_dir, "index.html")
    with open(portfolio_path, "w", encoding="utf-8") as f:
        f.write(portfolio_html)
    daily_path = os.path.join(portfolio_dir, "daily", "index.html")
    write_daily(
        daily_path,
        portfolio_data=portfolio_data,
        holdings=holdings_source,
        tracker_model=tracker_model,
        kraken_meta=kraken_meta,
        crypto=crypto,
        rrsp_meta=rrsp_meta,
        rrsp_quotes=rrsp_quotes,
        alpaca=alpaca_full,
        gs_meta=gs_meta,
        fx=fx,
        zh_news=zh_news,
        catalysts=catalysts,
    )
    print(f"  ✅ HTML saved to {OUTPUT} + {repo_index} ({len(html):,} bytes)")
    print(f"  ✅ Portfolio page saved to {portfolio_path} ({len(portfolio_html):,} bytes)")
    print(f"  ✅ Portfolio Daily saved to {daily_path}")

    # ── Write stats.json for cron Telegram summary ──
    try:
        stats_total_usd = (gs_meta.get("total_usd") if gs_meta else None)
        stats_total_cad = (gs_meta.get("total_cad") if gs_meta else None)
        stats_roi_pct_str = (gs_meta.get("roi_pct_str") if gs_meta else None)

        # Google Sheet layout occasionally shifts and drops summary cells while
        # holdings still load. Keep heartbeat/cron summaries useful by falling
        # back to the computed portfolio values already used to render the page.
        if not stats_total_usd:
            computed_usd = sum((v.get("value") or 0) for v in (portfolio_data or {}).values())
            stats_total_usd = round(computed_usd, 2) if computed_usd else None
        if not stats_total_cad and stats_total_usd:
            stats_total_cad = round(stats_total_usd * fx.get("usdcad", 1), 2)
        if stats_roi_pct_str:
            try:
                float(str(stats_roi_pct_str).replace("%", "").strip())
            except Exception:
                stats_roi_pct_str = None
        if not stats_roi_pct_str and stats_total_cad and PORT_BASIS_CAD:
            stats_roi_pct_str = f"{((stats_total_cad - PORT_BASIS_CAD) / PORT_BASIS_CAD * 100):.2f}%"

        stats = {
            "generated_utc": datetime.now(timezone.utc).isoformat(),
            "portfolio": {
                "total_cad": stats_total_cad,
                "total_usd": stats_total_usd,
                "roi_pct_str": stats_roi_pct_str,
                # Persist the same Sheet-derived source set used to render the
                # table so post-generation validation can detect dropped rows
                # without freezing a mutable user-owned portfolio size.
                "holdings_count": len(holdings_source),
            },
            "polymarket": {
                "total_account": poly.get("total_account", 0) if poly else 0,
            }
        }
        stats_path = os.path.join(repo_dir, "stats.json")
        with open(stats_path, "w", encoding="utf-8") as f:
            json.dump(stats, f)
        print(f"  ✅ stats.json written")
    except Exception as e:
        print(f"  ⚠️  stats.json failed: {e}")

    # Fail closed: every scheduled regeneration restores the canonical shell.
    from scripts.sync_signal_shell import sync as sync_signal_shell
    sync_signal_shell()

if __name__ == "__main__":
    main()
