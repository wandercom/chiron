"""What may leave the run's own logs, and in what shape.

A transcript can hold whatever an agent's commands printed. The judge is another program and
the verdict goes to other people, so each is given as little as a claim needs: every text of a
verdict is one line of bounded length (``shown``), and what the logs hold beyond it stays where
the run left it. Credentials and addresses of known shapes are taken out as well (``clean``).
That is a net under the first rule and no promise: a secret without such a shape, or a
company's own words, can't be told from any other text. Paths, commits and plain numbers stay,
because they are what proves a claim.
"""

from __future__ import annotations

import re
from typing import Any

#: The longest line of evidence or explanation a verdict carries.
LONGEST = 220
HIDDEN = "[removed]"
_WHOLE = re.compile(
    r"-----BEGIN [^\n]*?-----.*?(?:-----END [^\n]*?-----|\Z)"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?"  # a signed token
    r"|\b(?:sk|pk|rk|gh[opusr]|github_pat|xox[a-z]|xapp|npm|lin_api|glpat|dop_v1|dp)[-_.]"
    r"(?=[\w.-]*\d)[\w.-]{16,}"
    r"|\b(?:AKIA|ASIA|AIza)[\w-]{12,}"
    r"|(?<=://)[^\s/@]+@"  # a name and password in an address
    r"|(?<![\w.+%-])[\w.+%-]+@[\w-]+\.[\w.-]+",
    re.S)
_HEADER = re.compile(
    r"(?i)((?:proxy-)?authorization|(?:set-)?cookie)(\\?[\"']?\s*[:=]\s*)[^\n]+")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/-]{12,}=*")
_FIELD = re.compile(
    r"(?i)([\w.-]*(?:token|secret|password|passwd|api[_-]?key|credential|private[_-]?key)"
    r"[\w.-]*\\?[\"']?\s*[:=]\s*)(?![\d.,]+(?:\W|$))(\\?\"[^\"\n]*\"|'[^'\n]*'|[^\s,;]+)")


def clean(text: str) -> str:
    text = _HEADER.sub(rf"\1\2{HIDDEN}", _WHOLE.sub(HIDDEN, text))
    return _FIELD.sub(rf"\1{HIDDEN}", _BEARER.sub(rf"\1 {HIDDEN}", text))


def shown(value: Any) -> Any:
    """A verdict's fields as others get them: each text cleaned, on one line, and cut short."""
    if isinstance(value, dict):
        return {shown(str(key)): shown(part) for key, part in value.items()}
    if isinstance(value, list):
        return [shown(part) for part in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    text = " ".join(clean(str(value)).split())
    return text if len(text) <= LONGEST else text[: LONGEST - 1] + "…"
