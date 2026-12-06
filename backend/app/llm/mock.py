"""Deterministic mock LLM (``LLM_MOCK=true``), PLAN.md §9 "LLM Mock Mode".

A small command parser, not substring matching:

* The message is split into whitespace chunks. Each chunk's leading/trailing
  punctuation is peeled off; a trailing ``.``, ``!``, ``?`` or ``;`` (or an
  internal ``;``/``!``/``?``) ends the clause after that token. Periods inside a
  chunk (``0.5``, ``BRK.B``) never split it.
* The first command word (``add``, ``remove``, ``buy``, ``sell``, whole words,
  case-insensitive) by textual position is the only one considered. If its
  arguments are missing or invalid, the reply is guidance and later commands are
  never tried.
* Negation (``not``, ``don't``, ``do not``, ``never``) anywhere in the command's
  clause cancels it.
* Argument tokens: a ticker must match the canonical grammar after trimming,
  uppercasing and hyphen→dot normalization. Common English words written in
  lower/mixed case (``to``, ``or``, ``my``...) are not accepted as tickers, so
  "add to my watchlist" and "should I buy or sell?" are not commands; write the
  word in capitals to force it. An argument with ``!``/``?`` glued to it that is
  not at the end of the message (``buy abc! AAPL``) is malformed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.llm.schema import LLMResponse, TradeAction, WatchlistAddAction, WatchlistRemoveAction

DEFAULT_MESSAGE = "This is a mock response from FinAlly."
NEGATED_MESSAGE = "Understood. I won't do anything."

GUIDANCE = {
    "add": "To add a ticker, say: add <TICKER>",
    "remove": "To remove a ticker, say: remove <TICKER>",
    "buy": "To buy shares, say: buy [quantity] <TICKER>",
    "sell": "To sell shares, say: sell [quantity] <TICKER>",
}

COMMANDS = frozenset(GUIDANCE)
NEGATIONS = frozenset({"not", "don't", "dont", "never"})
CLAUSE_DELIMS = ".!?;"

TICKER_RE = re.compile(r"^[A-Z][A-Z0-9.]{0,9}$")
NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")

# Lower/mixed-case words that read as English, never as tickers.
STOPWORDS = frozenset(
    """
    a an the to or and of for in on at it is my me i you your some any more
    shares share stock stocks this that these those them all now please what
    which with from into up down out off from as be if so then than just also
    too very much many few one two three ticker tickers watchlist position
    positions portfolio another other again back
    """.split()
)


@dataclass(frozen=True)
class _Token:
    raw: str  # chunk core with surrounding punctuation removed
    glued: str  # punctuation directly attached after the core
    ends_clause: bool
    last: bool  # final token of the message


def _tokenize(message: str) -> list[_Token]:
    text = message.replace("’", "'").replace("‘", "'")
    pieces: list[tuple[str, str, bool]] = []
    for chunk in text.split():
        # Internal ; ! ? split a chunk ("AAPL;add").
        parts = re.split(r"([;!?]+)", chunk)
        for i in range(0, len(parts), 2):
            body = parts[i]
            sep = parts[i + 1] if i + 1 < len(parts) else ""
            m = re.match(r"^[\"'(\[{]*(.*?)([^A-Za-z0-9]*)$", body)
            core, tail = (m.group(1), m.group(2)) if m else (body, "")
            # Keep an apostrophe-contraction intact ("don't").
            glued = tail + sep
            ends = any(c in CLAUSE_DELIMS for c in glued)
            if core:
                pieces.append((core, glued, ends))
            elif ends and pieces:
                prev = pieces[-1]
                pieces[-1] = (prev[0], prev[1] + glued, True)
    return [
        _Token(raw=c, glued=g, ends_clause=e, last=(i == len(pieces) - 1))
        for i, (c, g, e) in enumerate(pieces)
    ]


def _clause_bounds(tokens: list[_Token], idx: int) -> tuple[int, int]:
    start = idx
    while start > 0 and not tokens[start - 1].ends_clause:
        start -= 1
    end = idx
    while end < len(tokens) - 1 and not tokens[end].ends_clause:
        end += 1
    return start, end  # inclusive


def normalize_ticker(raw: str) -> str | None:
    """Canonicalize a ticker token; ``None`` if it fails the §6 grammar."""
    t = raw.strip().upper().replace("-", ".")
    return t if TICKER_RE.match(t) else None


def _arg_ok(tok: _Token) -> bool:
    return not (("!" in tok.glued or "?" in tok.glued) and not tok.last)


def _as_ticker(tok: _Token) -> str | None:
    if not _arg_ok(tok):
        return None
    if tok.raw.lower() in STOPWORDS and not tok.raw.isupper():
        return None
    return normalize_ticker(tok.raw)


def _as_quantity(tok: _Token) -> Decimal | None:
    """A finite positive number, or ``None`` if the token is not numeric at all.

    Raises ``ValueError`` for a numeric token that is not a valid quantity.
    """
    if not NUMBER_RE.match(tok.raw):
        return None
    try:
        q = Decimal(tok.raw)
    except InvalidOperation as exc:  # pragma: no cover - regex guards this
        raise ValueError from exc
    if not q.is_finite() or q <= 0 or not math.isfinite(float(q)) or not _arg_ok(tok):
        raise ValueError
    return q


def _fmt_qty(q: Decimal) -> str:
    s = format(q.normalize(), "f")
    return s


def mock_response(message: str) -> LLMResponse:
    tokens = _tokenize(message)
    idx = next((i for i, t in enumerate(tokens) if t.raw.lower() in COMMANDS), None)
    if idx is None:
        return LLMResponse(message=DEFAULT_MESSAGE, actions=[])

    cmd = tokens[idx].raw.lower()
    start, end = _clause_bounds(tokens, idx)
    clause = tokens[start : end + 1]
    words = [t.raw.lower() for t in clause]
    if any(w in NEGATIONS for w in words):
        return LLMResponse(message=NEGATED_MESSAGE, actions=[])

    # Arguments must sit in the same clause, right after the command word.
    args = tokens[idx + 1 : end + 1] if not tokens[idx].ends_clause else []
    guidance = LLMResponse(message=GUIDANCE[cmd], actions=[])
    if not args:
        return guidance

    if cmd in ("add", "remove"):
        ticker = _as_ticker(args[0])
        if ticker is None:
            return guidance
        if cmd == "add":
            return LLMResponse(
                message=f"Added {ticker} to your watchlist.",
                actions=[WatchlistAddAction(type="watchlist_add", ticker=ticker)],
            )
        return LLMResponse(
            message=f"Removed {ticker} from your watchlist.",
            actions=[WatchlistRemoveAction(type="watchlist_remove", ticker=ticker)],
        )

    # buy / sell [quantity] TICKER
    try:
        qty = _as_quantity(args[0])
    except ValueError:
        return guidance
    if qty is not None:
        if len(args) < 2 or args[0].ends_clause:
            return guidance
        ticker = _as_ticker(args[1])
    else:
        qty = Decimal(1)
        ticker = _as_ticker(args[0])
    if ticker is None:
        return guidance

    verb = "Buying" if cmd == "buy" else "Selling"
    return LLMResponse(
        message=f"{verb} {_fmt_qty(qty)} {ticker}.",
        actions=[TradeAction(type="trade", ticker=ticker, side=cmd, quantity=float(qty))],
    )
