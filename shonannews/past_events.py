# Reports of a local gathering already held, which are not news (owner, 2026-11-12). The patterns are
# as measured in docs/past-event-skip-criteria.md: change one only with a new measurement.
# See the backend spec, "Past-event skip".
import re

HELD = re.compile(r"\b(was|were) held\b|\btook place\b|\bheld (its|their|a|an|the|his|her)\b|\bhosted\b|\bwas staged\b", re.I)
AWARD = re.compile(r"\b(awards?|prize|wins?|won|champions?|championships?|titles?|medals?|gold|silver|bronze|runner-up|place|qualif\w*|grand prix|commend\w*|citation|appreciation|honou?rs?|honou?red|tournament|finals?|victory|record|contest|competition)\b", re.I)
OPENING = re.compile(r"\b(open(s|ed|ing)?|launch(es|ed|ing)?|press conference|sets? off|departure|candidates?)\b", re.I)
APPOINTED = re.compile(r"\b(named|appointed|elected|new (chair\w*|president|head|director)|donat\w*|donors?|unveil\w*)\b", re.I)
# "lights" alone would lose a report of a past event.
LIT = re.compile(r"\b(illuminat\w*|light-up|lighting)\b", re.I)


def is_report(title: str, lede: str | None, summary: str, label: str | None,
              event_date: str | None, source_date: str) -> bool:
    # Dates are ISO strings.
    headline = f"{title} {lede or ''}"
    if not HELD.search(lede or summary[:300]) or label in ("sport", "politics"):
        return False
    if event_date and event_date >= source_date:
        return False
    return not any(kept.search(headline) for kept in (AWARD, OPENING, APPOINTED, LIT))
