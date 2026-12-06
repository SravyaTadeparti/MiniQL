"""Tokenizer: turns SQL text into a flat list of tokens.

A hand-written scanner that walks the string one character at a time.
It recognises:

* keywords          SELECT, FROM, WHERE, ...    (case-insensitive)
* identifiers       region, "Unit Price"        (double quotes allow any text)
* numbers           42, 3.14, .5, 1e6
* strings           'North', 'it''s'            ('' is an escaped quote)
* operators         = == != <> < <= > >= + - * / % ||
* punctuation       ( ) , ;
* comments          -- until end of line
"""

from dataclasses import dataclass

from .errors import SQLSyntaxError

KEYWORD = "KEYWORD"
IDENT = "IDENT"
NUMBER = "NUMBER"
STRING = "STRING"
OP = "OP"
PUNCT = "PUNCT"
EOF = "EOF"

KEYWORDS = frozenset(
    {
        "SELECT", "DISTINCT", "ALL", "FROM", "WHERE", "GROUP", "BY", "HAVING",
        "ORDER", "ASC", "DESC", "LIMIT", "OFFSET", "AS", "AND", "OR", "NOT",
        "IS", "NULL", "IN", "BETWEEN", "LIKE", "TRUE", "FALSE", "EXPLAIN",
    }
)

DIGITS = frozenset("0123456789")
TWO_CHAR_OPS = frozenset({"<=", ">=", "<>", "!=", "==", "||"})
ONE_CHAR_OPS = frozenset("=<>+-*/%")
PUNCTUATION = frozenset("(),;")


@dataclass(frozen=True)
class Token:
    kind: str
    value: object
    pos: int  # character offset of the token's first character

    def describe(self):
        """Human-readable description used in error messages."""
        if self.kind == EOF:
            return "end of input"
        if self.kind == KEYWORD:
            return f"keyword {self.value}"
        if self.kind == IDENT:
            return f"identifier {self.value!r}"
        if self.kind == STRING:
            return f"string {self.value!r}"
        if self.kind == NUMBER:
            return f"number {self.value}"
        return repr(self.value)


def _is_ident_start(ch):
    return ch == "_" or ch.isalpha()


def _is_ident_char(ch):
    return ch == "_" or ch.isalnum()


def tokenize(sql):
    """Split ``sql`` into a list of Tokens, always ending with an EOF token."""
    tokens = []
    i = 0
    n = len(sql)

    while i < n:
        ch = sql[i]

        if ch.isspace():
            i += 1
            continue

        if sql.startswith("--", i):
            newline = sql.find("\n", i)
            i = n if newline == -1 else newline + 1
            continue

        start = i

        if ch in DIGITS or (ch == "." and i + 1 < n and sql[i + 1] in DIGITS):
            i, value = _read_number(sql, i)
            tokens.append(Token(NUMBER, value, start))

        elif _is_ident_start(ch):
            while i < n and _is_ident_char(sql[i]):
                i += 1
            word = sql[start:i]
            upper = word.upper()
            if upper in KEYWORDS:
                tokens.append(Token(KEYWORD, upper, start))
            else:
                tokens.append(Token(IDENT, word, start))

        elif ch == "'":
            i, value = _read_quoted(sql, i, "'", "string literal")
            tokens.append(Token(STRING, value, start))

        elif ch == '"':
            i, value = _read_quoted(sql, i, '"', "quoted identifier")
            if not value:
                raise SQLSyntaxError("empty quoted identifier", sql, start)
            tokens.append(Token(IDENT, value, start))

        elif sql[i : i + 2] in TWO_CHAR_OPS:
            tokens.append(Token(OP, sql[i : i + 2], start))
            i += 2

        elif ch in ONE_CHAR_OPS:
            tokens.append(Token(OP, ch, start))
            i += 1

        elif ch in PUNCTUATION:
            tokens.append(Token(PUNCT, ch, start))
            i += 1

        else:
            raise SQLSyntaxError(f"unexpected character {ch!r}", sql, start)

    tokens.append(Token(EOF, None, n))
    return tokens


def _read_number(sql, i):
    """Read an integer or decimal literal starting at ``i``."""
    n = len(sql)
    j = i
    is_float = False

    while j < n and sql[j] in DIGITS:
        j += 1
    if j < n and sql[j] == ".":
        is_float = True
        j += 1
        while j < n and sql[j] in DIGITS:
            j += 1
    if j < n and sql[j] in "eE":
        k = j + 1
        if k < n and sql[k] in "+-":
            k += 1
        if k < n and sql[k] in DIGITS:
            is_float = True
            j = k
            while j < n and sql[j] in DIGITS:
                j += 1

    if j < n and _is_ident_char(sql[j]):
        raise SQLSyntaxError(f"malformed number {sql[i:j + 1]!r}", sql, i)

    text = sql[i:j]
    return j, (float(text) if is_float else int(text))


def _read_quoted(sql, i, quote, what):
    """Read text between ``quote`` characters; a doubled quote is an escape."""
    parts = []
    j = i + 1
    while True:
        k = sql.find(quote, j)
        if k == -1:
            raise SQLSyntaxError(f"unterminated {what}", sql, i)
        parts.append(sql[j:k])
        if k + 1 < len(sql) and sql[k + 1] == quote:
            parts.append(quote)
            j = k + 2
            continue
        return k + 1, "".join(parts)
