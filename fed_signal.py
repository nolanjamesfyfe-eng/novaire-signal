#!/usr/bin/env python3
"""Authoritative Federal Reserve decision/calendar retrieval with last-good cache."""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timezone
from fractions import Fraction
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

FED_BASE = "https://www.federalreserve.gov"
CALENDAR_URL = f"{FED_BASE}/monetarypolicy/fomccalendars.htm"
CACHE_PATH = Path(__file__).with_name("fed_signal_cache.json")
USER_AGENT = "NovaireSignal/1.0 (+https://novairesignal.com/)"
REQUIRED = {
    "last_decision", "last_action", "last_action_source", "fed_funds_rate",
    "next_decision", "next_meeting_date", "calendar_source", "verified_at",
}


def _number(value: str) -> float:
    value = value.strip().replace("−", "-")
    mixed = re.fullmatch(r"(-?\d+)-(\d+)/(\d+)", value)
    if mixed:
        return float(int(mixed.group(1)) + Fraction(int(mixed.group(2)), int(mixed.group(3))))
    fraction = re.fullmatch(r"(-?\d+)/(\d+)", value)
    if fraction:
        return float(Fraction(int(fraction.group(1)), int(fraction.group(2))))
    return float(value)


def _fmt_rate(value: float) -> str:
    return f"{value:.2f}"


def validate_fed_cache(data: dict, *, today: date | None = None) -> dict:
    if not isinstance(data, dict) or REQUIRED - data.keys():
        raise ValueError(f"Fed cache missing fields: {sorted(REQUIRED - set(data or {}))}")
    if not re.fullmatch(r"https://www\.federalreserve\.gov/newsevents/pressreleases/monetary\d{8}a\.htm", data["last_action_source"]):
        raise ValueError("Fed decision source is not an official statement URL")
    if data["calendar_source"] != CALENDAR_URL:
        raise ValueError("Fed calendar source is not the official calendar")
    last = date.fromisoformat(data["last_meeting_date"])
    nxt = date.fromisoformat(data["next_meeting_date"])
    now = today or datetime.now(timezone.utc).date()
    if last > now or nxt <= last:
        raise ValueError("Fed meeting dates are inconsistent")
    if data["last_decision"] != last.strftime("%B %-d, %Y") or data["next_decision"] != nxt.strftime("%B %-d, %Y"):
        raise ValueError("Fed display dates do not match canonical dates")
    rate = re.fullmatch(r"(\d+\.\d{2})–(\d+\.\d{2})%", data["fed_funds_rate"])
    if not rate or float(rate.group(1)) >= float(rate.group(2)):
        raise ValueError("Fed target range is invalid")
    if not re.fullmatch(r"(?:Raised|Lowered) \d+(?:\.\d+)? percentage points|Held steady", data["last_action"]):
        raise ValueError("Fed action is invalid")
    previous = data.get("previous_rate")
    if previous is not None and not re.fullmatch(r"\d+\.\d{2}–\d+\.\d{2}%", previous):
        raise ValueError("Fed previous target range is invalid")
    if previous and (previous == data["fed_funds_rate"]) != (data["last_action"] == "Held steady"):
        raise ValueError("Fed previous range disagrees with the action")
    datetime.fromisoformat(data["verified_at"].replace("Z", "+00:00"))
    return data


def _meeting_dates(calendar_html: str) -> list[date]:
    soup = BeautifulSoup(calendar_html, "html.parser")
    meetings = []
    months = {name: number for number, name in enumerate(
        ("", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
    )}
    for row in soup.select(".fomc-meeting"):
        panel = row.find_parent("div", class_="panel")
        heading = panel.find(["h2", "h3", "h4"]) if panel else None
        year_match = re.search(r"20\d{2}", heading.get_text(" ", strip=True) if heading else "")
        month_node = row.select_one(".fomc-meeting__month")
        date_node = row.select_one(".fomc-meeting__date")
        if not (year_match and month_node and date_node):
            continue
        month_text = month_node.get_text(" ", strip=True).replace("Apr/May", "May").replace("Jan/Feb", "February").replace("Oct/Nov", "November")
        month = next((months[name] for name in months if name and name in month_text), None)
        days = [int(x) for x in re.findall(r"\d+", date_node.get_text(" ", strip=True))]
        if month and days:
            meetings.append(date(int(year_match.group()), month, days[-1]))
    if not meetings:
        raise ValueError("No FOMC meeting dates found")
    return sorted(set(meetings))


def _statement_url(calendar_html: str, today: date) -> str:
    soup = BeautifulSoup(calendar_html, "html.parser")
    candidates = []
    for anchor in soup.find_all("a", href=True):
        match = re.fullmatch(r"/newsevents/pressreleases/monetary(\d{8})a\.htm", anchor["href"])
        if match:
            statement_date = datetime.strptime(match.group(1), "%Y%m%d").date()
            if statement_date <= today:
                candidates.append((statement_date, urljoin(FED_BASE, anchor["href"])))
    if not candidates:
        raise ValueError("No released official FOMC statement found")
    return max(candidates)[1]


_VULGAR = {"¼": "1/4", "½": "1/2", "¾": "3/4", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8"}


def _normalize(text: str) -> str:
    """Fed pages use narrow no-break spaces and vulgar fractions (4¼); flatten them."""
    text = re.sub(r"[\u00a0\u2007\u202f\u2009]", " ", text)
    for glyph, plain in _VULGAR.items():
        text = re.sub(rf"(\d){glyph}", rf"\1-{plain}", text).replace(glyph, plain)
    return re.sub(r"\s+", " ", text)


def _parse_statement(statement_html: str, source_url: str) -> dict:
    source_match = re.search(r"monetary(\d{8})a\.htm$", source_url)
    if not source_match:
        raise ValueError("Unexpected FOMC statement URL")
    meeting_date = datetime.strptime(source_match.group(1), "%Y%m%d").date()
    text = _normalize(" ".join(BeautifulSoup(statement_html, "html.parser").stripped_strings))
    target = re.search(
        r"decided to (raise|lower|maintain) the target range for the federal funds rate(?: by ([\d./-]+) percentage point)?(?:s)?(?: at| to) ([\d./-]+) to ([\d./-]+) percent",
        text, re.IGNORECASE,
    )
    if not target:
        raise ValueError("Official statement target-range sentence was not recognized")
    verb, amount, low, high = target.groups()
    low_value, high_value = _number(low), _number(high)
    if not (0 <= low_value < high_value <= 25):
        raise ValueError("Official statement target range is out of bounds")
    if verb.lower() == "maintain":
        action = "Held steady"
        previous_low, previous_high = low_value, high_value
    else:
        if not amount:
            raise ValueError("Official statement rate change has no magnitude")
        magnitude = _number(amount)
        if not (0 < magnitude <= 2):
            raise ValueError("Official statement rate change is out of bounds")
        action = f"{'Raised' if verb.lower() == 'raise' else 'Lowered'} {magnitude:g} percentage points"
        sign = -1 if verb.lower() == "raise" else 1
        previous_low, previous_high = low_value + sign * magnitude, high_value + sign * magnitude
    return {
        "last_meeting_date": meeting_date.isoformat(),
        "last_decision": meeting_date.strftime("%B %-d, %Y"),
        "last_action": action,
        "last_action_source": source_url,
        "fed_funds_rate": f"{_fmt_rate(low_value)}–{_fmt_rate(high_value)}%",
        "previous_rate": f"{_fmt_rate(previous_low)}–{_fmt_rate(previous_high)}%",
    }


# ── Meeting-day commentary: Chair's opening statement + dot plot ──
_CYCLE_TERMS = {
    "inflation": 2, "price stability": 3, "further": 2, "accommodation": 4, "action was needed": 4, "tighten": 3,
    "rate": 1, "policy": 1, "dose": 2, "confident": 1, "objective": 1, "resolve": 2,
    "projects": 1, "too high": 4, "cut": 3, "pause": 3, "hike": 3, "restrictive": 3,
    "neutral": 3, "patient": 2, "well positioned": 3, "additional": 2,
}
_SKIP = ("good day", "welcome", "worth repeating", "you heard", "dot of my own", "holiday", "questions you might",
         "textbook", "for another day", "task forces", "this morning, by unanimous vote")


def _sentences(text: str) -> list[str]:
    text = re.sub(r"Page \d+ of \d+", " ", text)
    text = re.sub(r"[A-Z][a-z]+ \d{1,2}, 20\d\d Chair(?:man|woman)?\s+\S+ Press Conference (?:PRELIMINARY|FINAL)", " ", text)
    text = re.sub(r"\s+", " ", text.replace("-\n", "").replace("\n", " ")).strip()
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z“\"])", text) if 40 <= len(s.strip()) <= 230]


def pick_cycle_quotes(transcript: str, limit: int = 3) -> list[str]:
    """Rank opening-statement sentences by how much they say about the rate cycle."""
    scored = []
    for index, sentence in enumerate(_sentences(_normalize(transcript))):
        low = sentence.lower()
        if any(skip in low for skip in _SKIP):
            continue
        score = sum(weight for term, weight in _CYCLE_TERMS.items() if term in low)
        if score >= 3:
            scored.append((score, index, sentence))
    best = sorted(scored, key=lambda item: (-item[0], item[1]))[:limit]
    return [sentence for _, _, sentence in sorted(best, key=lambda item: item[1])]


def _pdf_text(raw: bytes) -> str:
    from io import BytesIO
    from pypdf import PdfReader
    return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(raw)).pages)


def _dots(sep_html: str) -> dict | None:
    """Median fed funds projection for next year-end vs the prior SEP."""
    soup = BeautifulSoup(sep_html, "html.parser")
    table = soup.find("table")
    if not table:
        return None
    rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])] for tr in table.find_all("tr")]
    years = next((r for r in rows if sum(bool(re.fullmatch(r"20\d\d", c)) for c in r) >= 3), None)
    for index, row in enumerate(rows):
        if row and row[0].lower().startswith("federal funds rate") and index + 1 < len(rows):
            prior = rows[index + 1]
            if not years or not prior or "projection" not in prior[0].lower():
                return None
            labels = [c for c in years if re.fullmatch(r"20\d\d", c)]
            year = labels[1] if len(labels) > 1 else labels[0]
            return {"year": year, "median": row[2], "prior": prior[2], "prior_label": prior[0]}
    return None


def fetch_meeting_commentary(meeting_date: date, *, session=requests) -> dict:
    stamp = meeting_date.strftime("%Y%m%d")
    headers = {"User-Agent": USER_AGENT}
    result: dict = {"meeting_date": meeting_date.isoformat()}
    transcript_url = f"{FED_BASE}/mediacenter/files/FOMCpresconf{stamp}.pdf"
    response = session.get(transcript_url, headers=headers, timeout=20)
    if response.status_code == 200 and response.content[:4] == b"%PDF":
        text = _pdf_text(response.content)
        speaker = re.search(r"CHAIR(?:MAN|WOMAN)?\s+([A-Z][A-Z'-]+)\.", text)
        quotes = pick_cycle_quotes(text)
        if quotes:
            result.update({"speaker": f"Chair {speaker.group(1).title()}" if speaker else "Fed Chair",
                           "quotes": quotes, "source": transcript_url})
    sep_url = f"{FED_BASE}/monetarypolicy/fomcprojtabl{stamp}.htm"
    sep = session.get(sep_url, headers=headers, timeout=20)
    if sep.status_code == 200:
        dots = _dots(_text(sep))
        if dots:
            result["dots"] = dots | {"source": sep_url}
    return result


def _text(response) -> str:
    """federalreserve.gov omits a charset, so requests guesses Latin-1 and mangles U+202F; decode as UTF-8."""
    content = getattr(response, "content", None)
    if isinstance(content, (bytes, bytearray)):
        return bytes(content).decode("utf-8-sig", errors="replace")
    return response.text


def fetch_official_fed_data(*, session=requests, today: date | None = None) -> dict:
    now = today or datetime.now(timezone.utc).date()
    headers = {"User-Agent": USER_AGENT}
    calendar_response = session.get(CALENDAR_URL, headers=headers, timeout=15)
    calendar_response.raise_for_status()
    calendar_html = _text(calendar_response)
    meetings = _meeting_dates(calendar_html)
    statement_url = _statement_url(calendar_html, now)
    statement_response = session.get(statement_url, headers=headers, timeout=15)
    statement_response.raise_for_status()
    data = _parse_statement(_text(statement_response), statement_url)
    last_meeting = date.fromisoformat(data["last_meeting_date"])
    future = [meeting for meeting in meetings if meeting > last_meeting]
    if not future:
        raise ValueError("Official calendar has no meeting after the latest statement")
    next_meeting = min(future)
    try:
        commentary = fetch_meeting_commentary(last_meeting, session=session)
        if commentary.get("quotes") or commentary.get("dots"):
            data["commentary"] = commentary
    except Exception as error:  # commentary is additive; never block the official facts
        print(f"    ⚠️ Fed commentary unavailable: {error}")
    data.update({
        "next_meeting_date": next_meeting.isoformat(),
        "next_decision": next_meeting.strftime("%B %-d, %Y"),
        "calendar_source": CALENDAR_URL,
        "verified_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    })
    return validate_fed_cache(data, today=now)


def _write_cache(data: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
        temporary = Path(handle.name)
    os.replace(temporary, path)


def fetch_next_meeting_odds(next_meeting: date, *, session=requests) -> dict | None:
    """Live market-implied odds for the next FOMC decision (Polymarket; CME FedWatch blocks bots)."""
    month = next_meeting.strftime("%B").lower()
    response = session.get("https://gamma-api.polymarket.com/public-search",
                           params={"q": f"fed decision in {month}", "limit_per_type": 10},
                           headers={"User-Agent": USER_AGENT}, timeout=12)
    response.raise_for_status()
    for event in response.json().get("events", []):
        end = (event.get("endDate") or "")[:10]
        if not event.get("slug", "").startswith(f"fed-decision-in-{month}") or not end:
            continue
        if abs((date.fromisoformat(end) - next_meeting).days) > 3:
            continue
        detail = session.get("https://gamma-api.polymarket.com/events", params={"slug": event["slug"]},
                             headers={"User-Agent": USER_AGENT}, timeout=12).json()
        odds = {"hike": 0.0, "hold": 0.0, "cut": 0.0}
        for market in detail[0]["markets"]:
            question = market["question"].lower()
            yes = float(json.loads(market["outcomePrices"])[0])
            key = "hold" if "no change" in question else "hike" if "increase" in question else "cut" if "decrease" in question else None
            if key:
                odds[key] += yes
        if 0.9 <= sum(odds.values()) <= 1.1:
            return {k: round(v * 100) for k, v in odds.items()} | {
                "source": f"https://polymarket.com/event/{event['slug']}"}
    return None


def _alert(message: str) -> None:
    print(f"    🚨 {message}")
    if os.environ.get("FED_SIGNAL_NO_ALERT"):
        return
    try:
        env = Path("/root/.hermes/.env").read_text(encoding="utf-8")
        token = re.search(r"^TELEGRAM_BOT_TOKEN=(.+)$", env, re.M).group(1).strip().strip('"')
        requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": "758354629", "text": message}, timeout=10)
    except Exception as error:
        print(f"    alert delivery failed: {error}")


def get_fed_data(*, cache_path: Path = CACHE_PATH, session=requests, today: date | None = None) -> dict:
    """Refresh from official sources, or retain a validated last-good cache."""
    now = today or datetime.now(timezone.utc).date()
    try:
        fresh = fetch_official_fed_data(session=session, today=now)
        _write_cache(fresh, cache_path)
        return fresh
    except Exception as fetch_error:
        try:
            cached = validate_fed_cache(json.loads(cache_path.read_text(encoding="utf-8")), today=now)
            if date.fromisoformat(cached["next_meeting_date"]) < now:
                # A meeting has happened but we could not read it: never stay quietly stale.
                _alert(f"⚠️ Novaire Signal Fed Signal is STALE: the {cached['next_decision']} FOMC decision "
                       f"could not be parsed ({fetch_error}). Showing the cached {cached['last_decision']} facts.")
                cached = cached | {"stale": True}
            return cached
        except Exception as cache_error:
            raise RuntimeError(f"Fed refresh failed and no valid last-good cache exists: fetch={fetch_error}; cache={cache_error}") from fetch_error
