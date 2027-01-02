# Puts a coming event the model wrote as already held into the future. See the backend spec,
# "Coming events in the past tense".
import re

from .weekdays import MONTHS

FUTURE = {"took place": "will take place", "was held": "will be held", "were held": "will be held",
          "was staged": "will be staged", "were staged": "will be staged"}
# Only a place may stand between the verb and the date: in "was held to promote the forum on
# 11 February" the date is the forum's, not that of the event already held.
PLACE = r"(?: (?:in|at) (?:(?!\b(?:to|for|before|after|ahead|about|by|with|on|from)\b)[^.;:,\d])+?)?"


def future_tense(text: str | None, event_date: str | None, today: str) -> str | None:
    # Dates are ISO strings.
    if not text or not event_date or event_date <= today:
        return text
    year, month, day = event_date.split("-")
    name = MONTHS[int(month) - 1]
    shape = re.compile(rf"\b({'|'.join(FUTURE)})(?={PLACE} (?:on|from) (?:{int(day)} {name}|{name} {int(day)})\b(?!,? (?!{year})\d{{4}}))")
    return shape.sub(lambda match: FUTURE[match.group(1)], text)
