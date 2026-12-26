"""Read the minimum years of experience a job description asks for."""

import html
import re

WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10,
    "שלוש": 3, "ארבע": 4, "חמש": 5, "שש": 6, "שבע": 7, "שמונה": 8, "עשר": 10,
}  # fmt: skip
_NUM = r"(?:\d{1,2}|" + "|".join(WORDS) + r")"
_YEARS_RE = re.compile(
    rf"(?<![\w.,$])({_NUM})(?:\s*\(\d+\))?\s*\+?\s*(?:(?:-|–|—|to|עד)\s*{_NUM}\s*\+?\s*)?"
    r"(?:or more |plus |full |פלוס )?(?:years?|yrs?|שנות|שנים|שנה)\b",
    re.IGNORECASE,
)
_HE_TWO_YEARS_RE = re.compile(r"שנתיים")
# "5+ years in partnerships" and "3+ years designing products" never say "experience", so
# accept a number of years followed by what the years were spent on.
_SPENT_ON_RE = re.compile(r"\W*(?:of|in|as|at|with|\w+ing)\b", re.IGNORECASE)
_EXPERIENCE_RE = re.compile(r"experience|track record|ניסיון|נסיון", re.IGNORECASE)
_OPTIONAL_RE = re.compile(
    r"advantage|nice to have|bonus|preferred|a plus|יתרון", re.IGNORECASE
)
_ABOUT_US_RE = re.compile(
    r"\b(?:we|our|founded|company|years ago|last|past|for over|for more than)\b",
    re.IGNORECASE,
)


def to_text(markup):
    """HTML (possibly escaped) to text, one requirement per line."""
    text = html.unescape(html.unescape(markup or ""))
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text)
    text = re.sub(r"(?i)<(?:br|/?p|/?li|/?div|/?h\d|/?ul|/?tr)\b[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"[^\S\n]+", " ", text)


def mentions(text):
    """Return [(minimum_years, sentence)] for every real requirement in the text."""
    found = []
    for line in re.split(r"\n|(?<=[.;!?])\s+(?=[A-Zא-ת•])", text):
        line = line.strip()
        experience = _EXPERIENCE_RE.search(line)
        for m in _YEARS_RE.finditer(line):
            after = line[m.end() :]
            if not experience and not _SPENT_ON_RE.match(after):
                continue
            # Only an "advantage" right next to the number makes the years optional.
            nearby = line[max(0, m.start() - 40) : m.start()] + after[:60]
            if _OPTIONAL_RE.search(nearby) or _ABOUT_US_RE.search(line[: m.start()]):
                continue
            raw = m.group(1).lower()
            found.append((WORDS.get(raw) or int(raw), line))
        if (
            experience
            and _HE_TWO_YEARS_RE.search(line)
            and not _OPTIONAL_RE.search(line)
        ):
            found.append((2, line))
    return found


def minimum_years(text):
    """The most years any requirement asks for (low end of a range), or None."""
    years = [n for n, _ in mentions(text)]
    return max(years) if years else None
