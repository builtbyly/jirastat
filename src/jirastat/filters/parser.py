import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from jirastat.filters.fields import FilterError

COMPARISONS = ("=", "!=", "<", "<=", ">", ">=")
KEYWORDS = ("and", "or", "not", "in", "has", "is", "empty")


@dataclass(frozen=True)
class Compare:
    field: str
    op: str
    value: str


@dataclass(frozen=True)
class In:
    field: str
    values: tuple[str, ...]


@dataclass(frozen=True)
class Empty:
    """`field is empty`: the field holds no value (no labels, for a multi-valued field)."""

    field: str


@dataclass(frozen=True)
class Not:
    expr: "Expr"


@dataclass(frozen=True)
class And:
    items: tuple["Expr", ...]


@dataclass(frozen=True)
class Or:
    items: tuple["Expr", ...]


Expr = Compare | In | Empty | Not | And | Or

TOKEN = re.compile(
    r"""\s*(?:
        (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
      | (?P<op>!=|<=|>=|=|<|>)
      | (?P<punct>[(),])
      | (?P<word>[^\s(),=<>!"']+)
    )""",
    re.VERBOSE,
)


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    pos: int

    def is_keyword(self, word: str) -> bool:
        return self.kind == "word" and self.text.lower() == word


def _tokens(text: str) -> list[Token]:
    tokens, pos = [], 0
    while pos < len(text):
        match = TOKEN.match(text, pos)
        if not match or match.end() == pos:
            if text[pos:].strip():
                raise FilterError(f"unexpected character {text[pos]!r} at position {pos}")
            break
        kind = match.lastgroup
        value = match.group(kind)
        if kind == "string":
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        tokens.append(Token(kind, value, match.start(kind)))
        pos = match.end()
    return tokens


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.tokens = _tokens(text)
        self.i = 0

    def peek(self) -> Token | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self) -> Token:
        token = self.peek()
        if token is None:
            raise FilterError(f"unexpected end of filter: {self.text!r}")
        self.i += 1
        return token

    def expect(self, kind: str, text: str | None = None) -> Token:
        token = self.take()
        if token.kind != kind or (text is not None and token.text != text):
            wanted = text or kind
            raise FilterError(f"expected {wanted} at position {token.pos}, got {token.text!r}")
        return token

    def at_keyword(self, word: str) -> bool:
        token = self.peek()
        return token is not None and token.is_keyword(word)

    def at_keyword_after(self, word: str) -> bool:
        """The token after the next one is `word`."""
        nxt = self.i + 1
        return nxt < len(self.tokens) and self.tokens[nxt].is_keyword(word)

    def parse(self) -> Expr:
        expr = self.or_expr()
        if self.peek() is not None:
            token = self.peek()
            raise FilterError(f"unexpected {token.text!r} at position {token.pos}")
        return expr

    def or_expr(self) -> Expr:
        items = [self.and_expr()]
        while self.at_keyword("or"):
            self.take()
            items.append(self.and_expr())
        return items[0] if len(items) == 1 else Or(tuple(items))

    def and_expr(self) -> Expr:
        items = [self.unary()]
        while self.at_keyword("and"):
            self.take()
            items.append(self.unary())
        return items[0] if len(items) == 1 else And(tuple(items))

    def unary(self) -> Expr:
        if self.at_keyword("not"):
            self.take()
            return Not(self.unary())
        token = self.peek()
        if token is not None and token.kind == "punct" and token.text == "(":
            self.take()
            expr = self.or_expr()
            self.expect("punct", ")")
            return expr
        return self.comparison()

    def value(self) -> str:
        token = self.take()
        if token.kind == "string" or (token.kind == "word" and token.text.lower() not in KEYWORDS):
            return token.text
        raise FilterError(f"expected a value at position {token.pos}, got {token.text!r}")

    def membership(self, field: Token) -> Expr:
        """`in (a, b)`, with `field` already taken."""
        self.take()
        self.expect("punct", "(")
        values = [self.value()]
        while (token := self.take()).text == ",":
            values.append(self.value())
        if token.text != ")":
            raise FilterError(f"expected ',' or ')' at position {token.pos}")
        return In(field.text, tuple(values))

    def comparison(self) -> Expr:
        field = self.take()
        if field.kind != "word" or field.text.lower() in KEYWORDS:
            raise FilterError(f"expected a field name at position {field.pos}, got {field.text!r}")
        if self.at_keyword("not") and self.at_keyword_after("in"):
            # `x not in (...)`, as SQL spells it, reads better than `not x in (...)`.
            self.take()
            return Not(self.membership(field))
        if self.at_keyword("in"):
            return self.membership(field)
        if self.at_keyword("has"):
            self.take()
            return Compare(field.text, "has", self.value())
        if self.at_keyword("is"):
            return self.emptiness(field)
        op = self.take()
        if op.kind != "op":
            raise FilterError(
                f"expected an operator ({' '.join(COMPARISONS)} in has) after {field.text!r} "
                f"at position {op.pos}"
            )
        return Compare(field.text, op.text, self.value())

    def emptiness(self, field: Token) -> Expr:
        self.take()  # is
        negated = self.at_keyword("not")
        if negated:
            self.take()
        if not self.at_keyword("empty"):
            raise _emptiness_error(field, self.peek())
        self.take()
        return Not(Empty(field.text)) if negated else Empty(field.text)


def _emptiness_error(field: Token, after: Token | None) -> FilterError:
    where = f"at position {after.pos}" if after else "at the end"
    return FilterError(f"expected `{field.text} is empty` or `{field.text} is not empty`, {where}")


def parse(text: str) -> Expr:
    return _Parser(text).parse()


def all_of(exprs: Iterable[Expr]) -> Expr | None:
    items: list[Expr] = []
    for expr in exprs:
        items.extend(expr.items if isinstance(expr, And) else [expr])
    if not items:
        return None
    return items[0] if len(items) == 1 else And(tuple(items))


def fields_used(expr: Expr) -> Iterator[str]:
    match expr:
        case Compare(field=field) | In(field=field) | Empty(field=field):
            yield field
        case Not(expr=inner):
            yield from fields_used(inner)
        case And(items=items) | Or(items=items):
            for item in items:
                yield from fields_used(item)


def _quote(value: str) -> str:
    if re.fullmatch(r"[^\s(),=<>!\"']+", value) and value.lower() not in KEYWORDS:
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def format_expr(expr: Expr | None) -> str:
    match expr:
        case None:
            return ""
        case Compare(field, op, value):
            return f"{field} {op} {_quote(value)}"
        case In(field, values):
            return f"{field} in ({', '.join(_quote(v) for v in values)})"
        case Not(In(field, values)):
            return f"{field} not in ({', '.join(_quote(v) for v in values)})"
        case Not(Empty(field)):
            return f"{field} is not empty"
        case Empty(field):
            return f"{field} is empty"
        case Not(inner):
            text = format_expr(inner)
            return f"not ({text})" if isinstance(inner, And | Or) else f"not {text}"
        case And(items):
            return " and ".join(
                f"({format_expr(i)})" if isinstance(i, Or) else format_expr(i) for i in items
            )
        case Or(items):
            return " or ".join(format_expr(i) for i in items)
