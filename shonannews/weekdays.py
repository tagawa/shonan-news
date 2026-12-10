# Puts back a weekday the source states but the English dropped: the place readings prompt drops
# them more often than the prompt without readings did, and both drop some. See the backend
# spec, "Weekday restoration".

import re
import unicodedata

WEEKDAYS = "月火水木金土日"
ENGLISH = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")
# Every 「M月D日」 or bare 「D日」, so a range's second date (「～9日(金)」) inherits the month
# even when the first date carries no weekday. Digits before 日 keep 「(日)」 from counting.
SOURCE_DATE = re.compile(r"(?:(\d{1,2})\s*月\s*)?(\d{1,2})\s*日(?:\s*\(([月火水木金土日])(・祝)?\))?")
# A weekday the model wrote in front of the date itself: "Saturday, 31 October", "Sat. 31 October".
WEEKDAY_BEFORE = re.compile(r"\b(?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?\.?,?\s+$")


def source_weekdays(source, reference):
    from .pipeline import _derive_event_date  # here, not at the top: pipeline imports this module

    stated, month = {}, None
    for match in SOURCE_DATE.finditer(unicodedata.normalize("NFKC", source)):
        month = int(match.group(1)) if match.group(1) else month
        if month is None or not match.group(3):
            continue
        day = int(match.group(2))
        when = _derive_event_date((month, day), reference)
        weekday = WEEKDAYS.index(match.group(3))
        # A source weekday the calendar contradicts is a typo or a different year; a wrong
        # weekday is worse than a missing one, so it is never copied.
        if when is None or when.weekday() != weekday:
            continue
        stated[(month, day)] = ENGLISH[weekday] + (", public holiday" if match.group(4) else "")
    return stated


# The rest of a range whose end carries one parenthesis for both days: "and 6 December (Sat and Sun)".
RANGE_END = re.compile(r"\s+(?:and|to)\s+\d{1,2}(?:\s+[A-Z][a-z]+)?\s*\(([^)]*)\)")


# 20xx only, so a count after a date ("on 7 October 1500 visitors") is not read as a year.
YEAR_AFTER = re.compile(r",?\s20\d\d\b")


def _has_weekday(text, start, end):
    # A parenthesis after the date, a weekday's name directly before it, or a range end naming both.
    range_end = RANGE_END.match(text, end)
    shared = range_end and len(re.findall(rf"\b(?:{'|'.join(ENGLISH)})", range_end.group(1))) > 1
    return bool(re.match(r"\s*\(", text[end:]) or WEEKDAY_BEFORE.search(text[:start]) or shared)


def restore_weekdays(text, source, reference):
    for (month, day), weekday in source_weekdays(source, reference).items():
        name = MONTHS[month - 1]
        matches = list(re.finditer(rf"(?<!\d)(?:{day} {name}|{name} {day})(?!\d)", text))
        if not matches:
            # The first day of a compressed range, "28 and 29 November", "from 3 to 25 December".
            matches = list(re.finditer(rf"(?<![\d(]){day}(?= (?:and|to) \d{{1,2}} {name}\b)", text))
        if not matches:
            # The second day of a pair whose first carries the month, "December 5 (Sat) and 19".
            matches = list(re.finditer(
                rf"(?:\b{name} \d{{1,2}}|(?<!\d)\d{{1,2}} {name})(?: \([^)]*\))? (?:and|to) ({day})(?!\d)", text))
        # Twice in one field is left alone, as is a date that already has a weekday.
        group = 1 if matches and matches[0].re.groups else 0
        if len(matches) != 1:
            continue
        end = matches[0].end(group)
        # A year after the date ("17 January 2027", "January 17, 2027") keeps the weekday after it,
        # where the model puts it; before this, the year hid it and a second one went in front.
        year = YEAR_AFTER.match(text, end)
        end = year.end() if year else end
        if _has_weekday(text, matches[0].start(group), end):
            continue
        text = f"{text[:end]} ({weekday}){text[end:]}"
    return text
