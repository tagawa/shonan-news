import calendar
import logging
import re
import unicodedata
from datetime import date, datetime, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from . import (clean, event_town, fetch, identity, llm, names, official_sites, past_events, places, relative_days,
               state as state_mod, tense, title_labels, validate, weekdays, writer)

logger = logging.getLogger("shonannews")

JST = ZoneInfo("Asia/Tokyo")
DESCRIPTION_MAX_CHARS = 600
IMAGE_MIN_WIDTH = 240
MAX_ITEMS_PER_RUN = 15
# Town News category terms skipped at intake, with the reason logged. Exact match after
# strip. Paid placements (advertorials, political opinion ads): no other spelling seen in
# any edition on 2026-09-17. Columns, serials and the weekly profile are features, not news
# or events (owner, 2026-10-16); あっとほーむデスク is the editor's column and 人物風土記 the
# profile. See the backend spec, "Tag skip".
SKIP_TAGS = {
    "ピックアップ（PR）": "an advertisement",
    "意見広告": "an advertisement",
    "コラム": "a column",
    "あっとほーむデスク": "a column",
    "人物風土記": "a profile",
}
# Election coverage is for voters, which most readers are not (owner, 2026-10-27). Town News
# also put this tag on a library poster exhibition, so the title must contain 選 as well.
# See the backend spec, "Tag skip".
ELECTION_TAG = "選挙"
# Town News leaves the tag off some, so an office followed by 選 is enough by itself (owner, 2026-12-25).
# Not 選出, 選任 or 選抜, which are other kinds of choosing.
ELECTION_TITLE = re.compile(r"(?:市長|町長|市議|町議|県議|知事|衆院|参院)選(?![出任抜])")
# A volume number in a Town News title marks a serial, whatever its tags; the event blog
# numbers real concerts the same way, so only Town News is matched. Matched after NFKC.
# See the backend spec, "Serial skip".
SERIAL_TITLE = re.compile(r"(?<![a-z])vol\.?\s*\d", re.I)
TOWN_NEWS_HOST = "townnews.co.jp"
# An article that is itself an interview (owner, 2027-01-01). Matched after NFKC, on the source. As
# measured in docs/interview-skip-criteria.md; see the backend spec, "Interview skip".
_ASKED = r"(?:長|会頭|代表|氏|さん)"
INTERVIEW_TITLE = re.compile(rf"インタビュー(?!など)|{_ASKED}に聞く")
# A dash pair at the very start is the first question.
INTERVIEW_DESCRIPTION = re.compile(rf"\A\s*[―─\u2014]{{2}}|インタビューを行った|{_ASKED}(?:\([^)]*\))?に[^。]*聞いた")
# Matched after NFKC. 3日間 is a duration, not a date.
FULL_DATE = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日(?!間)")
DAY_WITH_WEEKDAY = re.compile(r"(?<!\d)(\d{1,2})\s*日\s*\(([月火水木金土日])(?:・祝)?\)")


def _default_now():
    return datetime.now(JST)


def _corroborated_day(title, description, day):
    # The model's whole input is the title plus the description, so a day that does
    # not appear there was invented rather than read, and the key is dropped. This is
    # the only thing standing between a dateless source and a confident
    # "Coming up 1 October (Thu)". See the backend spec, "Fabrication guard".
    #
    # Lookbehind: day 9 must not match inside 19日. Lookahead: 3日間 is a duration,
    # not a date. NFKC first, because the sources mix full-width digits with ASCII
    # (35 of 230 live markers depend on that alone) and a few titles use the Kangxi
    # radicals U+2F49 and U+2F47, which render identically to 月 and 日.
    source = unicodedata.normalize("NFKC", f"{title}\n{description}")
    return bool(re.search(rf"(?<!\d){day}\s*\u65e5(?!\u9593)", source))


def _single_source_month_day(title, description):
    # A fallback for a null event_date, which gpt-6-luna returns on some future events
    # where gpt-5-mini never did. Only one stated date is safe to take: with two, which
    # one is the event is a judgement for the model. See the backend spec, "Event date fallback".
    source = unicodedata.normalize("NFKC", f"{title}\n{description}")
    found = {(int(m), int(d)) for m, d in FULL_DATE.findall(source)}
    if len(found) != 1:
        return None
    month_day = found.pop()
    # A different day-only date before it is the event, and this one a rain date or a
    # range's end (31日（土）… 荒天の場合は11月１日（日）に延期).
    first = FULL_DATE.search(source).start()
    if any(int(d) != month_day[1] for d, _ in DAY_WITH_WEEKDAY.findall(source[:first])):
        return None
    return month_day


def _weekday_fits(day, weekday, source_date, offsets):
    # (month, day) for each month, offset from the source date's, in which this day falls on this weekday.
    fits = []
    for offset in offsets:
        year, month = divmod(source_date.year * 12 + source_date.month - 1 + offset, 12)
        try:
            candidate = date(year, month + 1, day)
        except ValueError:
            continue
        if candidate.weekday() == weekday:
            fits.append((candidate.month, candidate.day))
    return fits


def _weekday_month_day(title, description, source_date):
    # The fallback after _single_source_month_day, for 12日（月） with no month: the weekday
    # fixes the month within a month either side of the source date. Any full date makes the
    # day-only one a range's end (10月24日（土）・25日（日）), so it is never used then.
    # See the backend spec, "Event date fallback".
    source = unicodedata.normalize("NFKC", f"{title}\n{description}")
    if FULL_DATE.search(source):
        return None
    found = {(int(d), weekdays.WEEKDAYS.index(w)) for d, w in DAY_WITH_WEEKDAY.findall(source)}
    if len(found) != 1:
        return None
    day, weekday = found.pop()
    fits = _weekday_fits(day, weekday, source_date, (-1, 0, 1))
    return fits[0] if len(fits) == 1 else None


APPLICATION_WORDS = ("募集", "申込", "申し込", "受付", "締切", "締め切", "〆切")
DEADLINE_TAIL = re.compile(r"\s*(?:\([^)]*\))?\s*(?:まで|締|〆|告示)")
MAX_DAYS_AHEAD = 200
# まで after a date, with a weekday in brackets and a time allowed between ("11月30日（月）17時まで").
# は and 正午 take in the last day's shorter hours (25日は正午まで), which still close the show.
CLOSING_TAIL = re.compile(r"\s*(?:\([^)]*\))?\s*は?\s*(?:正午|(?:午前|午後)?\d{1,2}(?:時(?:\d{1,2}分)?|:\d{2}))?\s*まで")
# An entry deadline closes like まで ("10月31日（土）応募締め切り"); a bare 締 or 〆 is too short to trust.
DEADLINE_CLOSE = re.compile(r"\s*(?:\([^)]*\))?\s*(?:応募|申込|申し込み)?\s*(?:締め切り|締切|〆切)")
# An opening tilde with no date before it ("【～2027年1月17日（日）】") gives only an end, like まで;
# "6日（木）～31日" is a range, whose end is not a closing date. Matched against the text before the day.
OPENING_TILDE = re.compile(r"(?:^|[^\d日)\s])\s*[~〜]\s*(?:(?:\d{4}|令和(?:\d{1,2}|元))\s*年\s*)?(?:\d{1,2}\s*月\s*)?$")
# An announcement of something ahead says so in its lede; a cancellation or a past meeting does not.
# The list is the one measured in docs/event-date-criteria.md: change it only with a new measurement.
FUTURE_VERB = re.compile(r"\b(will|is being|are being|is to|are to|to be held|is scheduled|are scheduled|opens|runs"
                         r"|is under way|is underway|is on|seeks|is seeking|are seeking|is recruiting|invites"
                         r"|is inviting|takes place)\b", re.I)
# Someone going to compete elsewhere: the lede says "will", but there is nothing to attend here.
# Measured in docs/attendable-criteria.md (9 of 19 such dates caught, 0 of 519 events lost): change it
# only with a new measurement.
AWAY = re.compile(r"\b(compete|competes|competing|head to|heads to|take on the world)\b", re.I)


def _earliest_month_day(title, description, source_date):
    # The last fallback, for a source stating several dates (a day-only range, a rain date):
    # the earliest still ahead. Sources about applications are left alone, since their dates
    # are entry windows, not the event. See the backend spec, "Event date fallback", "Several dates".
    source = unicodedata.normalize("NFKC", f"{title}\n{description}")
    if any(word in source for word in APPLICATION_WORDS):
        return None
    full = list(FULL_DATE.finditer(source))
    stated = [((int(m.group(1)), int(m.group(2))), m.end()) for m in full]  # (month_day, end)
    for match in DAY_WITH_WEEKDAY.finditer(source):
        if any(m.start() <= match.start() < m.end() for m in full):
            continue  # the day of a full date, already counted
        day, weekday = int(match.group(1)), weekdays.WEEKDAYS.index(match.group(2))
        fits = _weekday_fits(day, weekday, source_date, (0, 1))
        if len(fits) == 1:
            stated.append((fits[0], match.end()))
    if len({month_day for month_day, _ in stated}) < 2:
        return None
    source_day = source_date.date()
    left = []
    for month_day, end in stated:
        if DEADLINE_TAIL.match(source, end):
            continue
        year = _stated_year(title, description, month_day, source_date)
        derived = _derive_event_date(month_day, source_date, year=year)
        if derived and 0 <= (derived - source_day).days <= MAX_DAYS_AHEAD:
            left.append((derived, month_day))
    return min(left)[1] if left else None


def _stated_year(title, description, month_day, source_date):
    # The year the source writes directly before this date, or None. Nearest-year cannot
    # see 来年: a date more than about six months ahead is nearer last year's copy
    # (来年４月17日 from 29 September came out 2026-04-17, live 2026-09-29). Nor a
    # numbered year (２０２７年10月１日 came out 2026-10-01, live 2026-10-09), and a past
    # one would show a false "Coming up". A year elsewhere in the text says nothing about
    # this date, 再来年 is two years on, and 年度 is a fiscal year, never matched because
    # 度 sits between 年 and the month. See the backend spec, "Year derivation".
    month, day = month_day
    source = unicodedata.normalize("NFKC", f"{title}\n{description}")
    date_part = rf"年\s*の?\s*0?{month}\s*月\s*0?{day}\s*日"
    if re.search(rf"(?<!再)来{date_part}", source):
        return source_date.year + 1
    found = re.search(rf"(?<!\d)(\d{{4}})\s*{date_part}", source)
    if found:
        return int(found.group(1))
    found = re.search(rf"令和\s*(\d{{1,2}}|元)\s*{date_part}", source)
    if found:
        return 2018 + (1 if found.group(1) == "元" else int(found.group(1)))
    return None


def _derive_event_date(month_day, source_date, year=None):
    # The model's own year is discarded upstream: it was wrong in almost every
    # measured miss. The nearest year to the source date is right instead, and it
    # handles the December-to-January rollover without a special case.
    month, day = month_day
    if year:
        try:
            return date(year, month, day)
        except ValueError:
            return None
    candidates = []
    for year in (source_date.year - 1, source_date.year, source_date.year + 1):
        try:
            candidates.append(date(year, month, day))
        except ValueError:
            continue  # 29 February in a non-leap year, or an impossible day like 02-30
    if not candidates:
        return None
    source_day = source_date.date()
    # On an exact tie the later date, since a notice is far more often about
    # something ahead than something behind.
    return min(candidates, key=lambda c: (abs((c - source_day).days), -c.toordinal()))


def _is_closing_date(title: str, description: str, day: int) -> bool:
    # Every mention of the day is followed by まで (or a deadline word, or opened by a tilde), so the
    # source gives it only as an end.
    # One mention without (a talk on the last day) keeps it an event date.
    source = unicodedata.normalize("NFKC", f"{title}\n{description}")
    mentions = list(re.finditer(rf"(?<!\d){day}\s*\u65e5(?!\u9593)", source))
    return bool(mentions) and all(CLOSING_TAIL.match(source, m.end()) or DEADLINE_CLOSE.match(source, m.end())
                                  or OPENING_TILDE.search(source, 0, m.start()) for m in mentions)


def _unannounced(event_date: str | None, lede: str, source_date) -> bool:
    # A future date the lede announces nothing for: a cancelled event's day, a different event the
    # source mentions, a term end. The fallbacks would re-add a date the model left out, so this
    # runs after them. See the backend spec, "Dates that are not events".
    return bool(event_date) and event_date > source_date.date().isoformat() and not FUTURE_VERB.search(lede)


def _competing_elsewhere(event_date: str | None, lede: str, source_date) -> bool:
    # See the backend spec, "Competing elsewhere".
    return bool(event_date) and event_date > source_date.date().isoformat() and bool(AWAY.search(lede))


# New Year's Day in words. 元日 needs a following word that fits, since 元 also means "former"
# (元日本代表, 元日産社員). A closure on the day (元日を除く, 元日は休館) and last year's are not events.
NEW_YEARS_DAY = re.compile(r"(?<!昨年)(?<!去年)(?<!昨年の)(?<!去年の)"
                           r"(?:元旦|元日(?=[のにはがかもとや、。・,.()「」\s~〜\d]|まで|より|限定|午前|午後|早朝|$))"
                           r"(?!を除|以外|は(?:休|定休|除)|のみ休|の?休)")


def _with_new_years_day(title: str, description: str, model_month_day) -> tuple[str, str]:
    # Writes 元日 as 1月1日, so every date rule below reads it. A source with a date in numerals is
    # left alone unless the model chose 1 January, so a passing 元日 cannot compete with the event's
    # own date. See the backend spec, "New Year's Day in words".
    title, description = (unicodedata.normalize("NFKC", text) for text in (title, description))
    source = f"{title}\n{description}"
    if model_month_day != (1, 1) and (FULL_DATE.search(source) or DAY_WITH_WEEKDAY.search(source)):
        return title, description
    return NEW_YEARS_DAY.sub("1月1日", title), NEW_YEARS_DAY.sub("1月1日", description)


def _event_date(result, title, description, source_date) -> tuple[str | None, str | None]:
    # Returns (event_date, on_until), never both. Only keep a date the source itself
    # states: the model's input is exactly this title and description, so an
    # uncorroborated day was invented, not read. A closing date (12月16日まで) ends the
    # chain rather than letting a later fallback take a closed day or a gallery talk as
    # the event. See the backend spec, "Closing date".
    title, description = _with_new_years_day(title, description, result.event_month_day)
    month_day = (result.event_month_day or _single_source_month_day(title, description)
                 or _weekday_month_day(title, description, source_date)
                 or _earliest_month_day(title, description, source_date))
    if not (month_day and _corroborated_day(title, description, month_day[1])):
        return None, None
    derived = _derive_event_date(month_day, source_date, year=_stated_year(title, description, month_day, source_date))
    if not derived:
        return None, None
    if _is_closing_date(title, description, month_day[1]):
        return None, derived.isoformat()
    return derived.isoformat(), None


def _name_title_month(title: str, event_date: str | None) -> str:
    # "Illuminations on 19 and 20" (live 2026-12-18) names no month. The event date supplies it when
    # it is the first of the two days. See the backend spec, "Month in a title".
    days = re.search(r"\bon (\d{1,2}) and (\d{1,2})$", title)
    if not days or not event_date:
        return title
    start = date.fromisoformat(event_date)
    first, last = int(days.group(1)), int(days.group(2))
    return f"{title} {start:%B}" if first == start.day and first < last else title


def _derive_source_date(entry, run_time):
    parsed = entry.get("published_parsed")
    if parsed is None:
        parsed = entry.get("updated_parsed")
    if parsed is None:
        return run_time
    epoch = calendar.timegm(parsed)
    return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone(JST)


def _prefer_https(url):
    if url.startswith("http://"):
        return "https://" + url[len("http://"):]
    return url


def _parse_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def feed_description(entry):
    # The description exactly as the model sees it; offline scripts reuse this to join posts to it.
    raw = entry.get("summary") or entry.get("description") or ""
    return clean.truncate(clean.strip_feed_boilerplate(clean.strip_html(raw)), DESCRIPTION_MAX_CHARS)


def _skip_tag(entry):
    for tag in entry.get("tags", []):
        # term can be None: feedparser keeps a tag that has only a scheme or label.
        term = (tag.get("term") or "").strip()
        reason = SKIP_TAGS.get(term)
        if reason:
            return reason
        if term == ELECTION_TAG and "選" in entry.get("title", ""):
            return "an election item"
    if ELECTION_TITLE.search(entry.get("title", "")):
        return "an election item"
    return None


def _is_town_news(feed_url: str) -> bool:
    host = urlsplit(feed_url).hostname or ""
    return host == TOWN_NEWS_HOST or host.endswith("." + TOWN_NEWS_HOST)


def _is_serial(entry, feed_url):
    return _is_town_news(feed_url) and bool(SERIAL_TITLE.search(unicodedata.normalize("NFKC", entry.get("title", ""))))


def is_interview(title: str, description: str) -> bool:
    return bool(INTERVIEW_TITLE.search(unicodedata.normalize("NFKC", title))
                or INTERVIEW_DESCRIPTION.search(unicodedata.normalize("NFKC", description)))


def _extract_image(entry):
    thumbnails = entry.get("media_thumbnail")
    if thumbnails:
        thumb = thumbnails[0]
        url = thumb.get("url")
        width = _parse_int(thumb.get("width"))
        if url and url.startswith("https://") and (width is None or width >= IMAGE_MIN_WIDTH):
            return url
    for link in entry.get("links", []):
        if link.get("rel") == "enclosure" and (link.get("type") or "").startswith("image/"):
            href = link.get("href")
            if href and href.startswith("https://"):
                return href
    return None


def _extract_thumb(entry):
    # The feed's own small thumbnail (blogspot's 72px crop), for the index only:
    # too small for the permalink image or a link preview, so it never becomes image_url.
    thumbnails = entry.get("media_thumbnail")
    if thumbnails:
        url = thumbnails[0].get("url")
        if url and url.startswith("https://"):
            return url
    return None


def run(feed_url, source_name, state_path, posts_dir, parse_fn, create_fn, now_fn=_default_now, towns=()):
    try:
        current_state = state_mod.load_state(state_path)
    except state_mod.StateCorruptError as exc:
        logger.error(str(exc))
        return 1

    feed_state = state_mod.get_feed_state(current_state, feed_url)

    try:
        parsed = fetch.fetch_feed(parse_fn, feed_url, etag=feed_state.get("etag"), modified=feed_state.get("modified"))
    except Exception as exc:
        logger.error("Fetch failed: %s", exc)
        return 1

    if parsed is None:
        logger.info("Feed not modified since last run; zero new items.")
        return 0

    if parsed.get("bozo"):
        logger.warning("Feed parsed with warnings: %s", parsed.get("bozo_exception"))

    gazetteer = places.load_places()
    sites = official_sites.load_sites()
    # A feed's own towns scope its place readings; an empty list (no fixed area) keeps them all.
    edition = {places.MUNICIPALITIES[town] for town in towns}

    new_count = 0
    capped = False
    # Feeds list newest-first; process oldest-first so the newest item gets the latest timestamp.
    for entry in reversed(parsed.get("entries", [])):
        if new_count >= MAX_ITEMS_PER_RUN:
            capped = True
            break

        key = identity.identity_key(entry)
        if state_mod.is_processed(current_state, feed_url, key):
            continue

        skip_reason = _skip_tag(entry)
        if skip_reason:
            logger.info("Skipping %s: tagged as %s", key, skip_reason)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        if _is_serial(entry, feed_url):
            logger.info("Skipping %s: a numbered serial", key)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        if is_interview(entry.get("title", ""), feed_description(entry)):
            logger.info("Skipping %s: an interview", key)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        title = entry.get("title", "")
        normalized_title = identity.normalize_title(title)
        if state_mod.is_source_title_posted(current_state, normalized_title):
            logger.info("Skipping %s: source title already posted via another feed", key)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        description = feed_description(entry)
        # Catches a retitled copy that title dedup misses. See the backend spec, "Description dedup".
        description_key = identity.description_key(description)
        if state_mod.is_source_description_posted(current_state, description_key):
            logger.info("Skipping %s: source description already posted", key)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        run_time = now_fn()
        date_str = run_time.strftime("%Y-%m-%d")
        source_date = _derive_source_date(entry, run_time)
        # What the model and every check against the source read; source_title and the dedup
        # keys stay raw. See the backend spec, "Relative days".
        model_title = relative_days.resolve(title, source_date)
        model_description = relative_days.resolve(description, source_date)

        # The model's whole input, so a canonical name is only enforced where the source has it.
        source = f"{model_title} {model_description}"

        # Official readings of the districts the source names. See the backend spec, "Place readings".
        readings = places.scoped_hints(source, gazetteer, edition)

        # One retry on a bad response: the observed failure (a string closed early) is
        # intermittent per item, so a second identical call often succeeds. Japanese left
        # in the English and source narration get the same retry. See the backend spec,
        # "Japanese left in" and "Narration retry".
        try:
            result = validate.validate_response(
                llm.call_llm(create_fn, model_title, model_description, date_str, readings=readings), source)
            if not result.ok or result.japanese or result.narration:
                reason = result.error or ("japanese_left_in" if result.japanese else "source_narration")
                logger.warning("Validation failed for %s: %s; retrying once", key, reason)
                retry = validate.validate_response(
                    llm.call_llm(create_fn, model_title, model_description, date_str, readings=readings), source)
                # A usable first response is only given up for another usable one.
                if retry.ok or not result.ok:
                    result = retry
        except llm.LLMCallError as exc:
            logger.warning("LLM call failed for %s: %s", key, exc)
            continue

        if not result.ok:
            logger.error("Validation failed for %s: %s", key, result.error)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        # Published anyway: a stray Japanese word is a smaller defect than a lost story.
        if result.japanese:
            logger.warning("Publishing %s with Japanese left in: %s", key, " ".join(result.japanese))

        # Narration the retry did not fix: keep each fact where code can, drop the rest.
        if result.narration:
            logger.warning("Rewriting source narration in %s: %s", key, " | ".join(result.narration))
            result = validate.rewrite_narration(result)

        # A hinted reading the model still misspelt. See the backend spec, "Place reading fix".
        result.title, result.lede, result.summary = places.fix_readings(
            [result.title, result.lede, result.summary], readings, gazetteer)

        # Puts back a weekday the source states and the model dropped. See the backend spec,
        # "Weekday restoration".
        result.lede = weekdays.restore_weekdays(result.lede, source, source_date)
        result.summary = weekdays.restore_weekdays(result.summary, source, source_date)

        event_date, on_until = _event_date(result, model_title, model_description, source_date)
        result.title = _name_title_month(result.title, event_date)
        # Before _unannounced, which drops a date whose lede puts the event in the past.
        result.lede = tense.future_tense(result.lede, event_date, date_str)
        result.summary = tense.future_tense(result.summary, event_date, date_str)
        dropped_event_date = None
        if _unannounced(event_date, result.lede, source_date):
            logger.warning("Dropping %s's event date %s: the lede announces nothing ahead", key, event_date)
            dropped_event_date, event_date = event_date, None
        elif _competing_elsewhere(event_date, result.lede, source_date):
            logger.warning("Dropping %s's event date %s: someone competes elsewhere", key, event_date)
            dropped_event_date, event_date = event_date, None
        label = title_labels.label(result.label, title, result.title)

        # Town News only, the one source it was measured on. The title and description are recorded so
        # another edition's copy is not published instead. See the backend spec, "Past-event skip".
        # A dropped date still counts: it is ahead, whatever tense the lede uses (2027-01-01).
        if _is_town_news(feed_url) and past_events.is_report(
                result.title, result.lede, result.summary, label, event_date or dropped_event_date,
                source_date.date().isoformat()):
            logger.info("Skipping %s: a past event, '%s'", key, result.title)
            state_mod.mark_past_event_skip(current_state, key)
            state_mod.mark_source_title_posted(current_state, normalized_title)
            state_mod.mark_source_description_posted(current_state, description_key)
            state_mod.mark_processed(current_state, feed_url, key)
            continue

        # Only What's on shows a town, and it lists only posts with an event or closing date.
        town = (event_town.find(result.title, result.lede, result.summary, title, towns, description)
                if event_date or on_until else None)

        source_url = _prefer_https(entry.get("link", ""))
        image_url = _extract_image(entry)
        thumb_url = None if image_url else _extract_thumb(entry)
        body_text = names.add_local_name(result.summary, source)
        # The publisher's image shows the event itself, so a stock photo of the place only fills a gap.
        # Title and lede count too: unlike a link, a photo needs no body mention to sit on.
        place_text = "\n".join([result.title, result.lede, body_text])
        place_source = official_sites.with_short_names(source, edition, sites)
        place_photo = None if image_url or thumb_url else official_sites.place_photo(place_text, place_source, sites)
        slug = writer.slugify(result.title, key)
        path = writer.build_filename(date_str, slug, posts_dir, key)
        front_matter = writer.build_front_matter(
            title=result.title,
            date=run_time.strftime("%Y-%m-%d %H:%M:%S %z"),
            source_date=source_date.strftime("%Y-%m-%d %H:%M:%S %z"),
            source_url=source_url,
            source_title=title,
            source_name=source_name,
            lede=result.lede,
            guid=key,
            image_url=image_url,
            thumb_url=thumb_url,
            place_photo=place_photo,
            event_date=event_date,
            on_until=on_until,
            dropped_event_date=dropped_event_date,
            label=label,
            town=town,
        )
        # See the backend spec, "Official site links".
        linked = official_sites.link_first_mention(body_text, place_source, sites)
        body = writer.build_body(official_sites.add_site_line(linked, f"{result.title}\n{result.lede}", place_source, sites))
        writer.write_post(path, front_matter, body)

        state_mod.mark_source_title_posted(current_state, normalized_title)
        state_mod.mark_source_description_posted(current_state, description_key)
        state_mod.mark_processed(current_state, feed_url, key)
        new_count += 1

    # A capped run keeps the old validators: new ones would get a 304 next run, stranding
    # the items left over until the feed changes. See the backend spec, "Pipeline stages", step 3.
    if not capped:
        feed_state["etag"] = parsed.get("etag") or feed_state.get("etag")
        feed_state["modified"] = parsed.get("modified") or feed_state.get("modified")

    state_mod.save_state(state_path, current_state)
    logger.info("Run complete: %d new posts.", new_count)
    return 0
