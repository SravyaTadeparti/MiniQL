"""Recursive-descent parser: tokens -> syntax tree.

Grammar (lowest to highest precedence for expressions)::

    statement   := [EXPLAIN] select [';'] EOF
    select      := SELECT [DISTINCT | ALL] item (',' item)*
                   FROM table
                   [WHERE expr]
                   [GROUP BY expr (',' expr)*]
                   [HAVING expr]
                   [ORDER BY expr [ASC|DESC] (',' expr [ASC|DESC])*]
                   [LIMIT int [OFFSET int]]
    item        := '*' | expr [[AS] alias]

    expr        := or
    or          := and (OR and)*
    and         := not (AND not)*
    not         := NOT not | comparison
    comparison  := additive [ (= | != | <> | < | <= | > | >=) additive
                            | IS [NOT] NULL
                            | [NOT] IN '(' expr (',' expr)* ')'
                            | [NOT] BETWEEN additive AND additive
                            | [NOT] LIKE additive ]
    additive    := multiplicative ((+ | - | ||) multiplicative)*
    multiplicative := unary ((* | / | %) unary)*
    unary       := (- | +) unary | primary
    primary     := number | string | NULL | TRUE | FALSE
                 | '(' expr ')'
                 | AGG '(' ( '*' | [DISTINCT] expr ) ')'
                 | identifier

Each grammar rule is one method below.
"""

from .errors import SQLSyntaxError
from .nodes import (
    AGGREGATE_FUNCTIONS,
    Between,
    BinaryOp,
    Column,
    Explain,
    FuncCall,
    InList,
    IsNull,
    Like,
    Literal,
    OrderItem,
    Select,
    SelectItem,
    Star,
    UnaryOp,
)
from .tokenizer import EOF, IDENT, KEYWORD, NUMBER, OP, PUNCT, STRING, tokenize

# Accepted comparison spellings -> canonical operator.
_COMPARISONS = {"=": "=", "==": "=", "!=": "!=", "<>": "!=", "<": "<", "<=": "<=", ">": ">", ">=": ">="}


def parse(sql):
    """Parse one SQL statement. Returns a ``Select`` or ``Explain`` node."""
    return Parser(sql).parse_statement()


class Parser:
    def __init__(self, sql):
        self.sql = sql
        self.tokens = tokenize(sql)
        self.pos = 0

    # ------------------------------------------------------------ token helpers

    @property
    def current(self):
        return self.tokens[self.pos]

    def peek(self, offset=1):
        return self.tokens[min(self.pos + offset, len(self.tokens) - 1)]

    def advance(self):
        token = self.tokens[self.pos]
        if token.kind != EOF:
            self.pos += 1
        return token

    def check_keyword(self, *words):
        tok = self.current
        return tok.kind == KEYWORD and tok.value in words

    def accept_keyword(self, *words):
        return self.advance() if self.check_keyword(*words) else None

    def expect_keyword(self, word):
        if not self.check_keyword(word):
            self.error(f"expected {word}")
        return self.advance()

    def check_op(self, *ops):
        tok = self.current
        return tok.kind == OP and tok.value in ops

    def accept_op(self, *ops):
        return self.advance() if self.check_op(*ops) else None

    def check_punct(self, ch):
        tok = self.current
        return tok.kind == PUNCT and tok.value == ch

    def accept_punct(self, ch):
        return self.advance() if self.check_punct(ch) else None

    def expect_punct(self, ch):
        if not self.check_punct(ch):
            self.error(f"expected {ch!r}")
        return self.advance()

    def error(self, message, token=None):
        token = token or self.current
        raise SQLSyntaxError(f"{message}, found {token.describe()}", self.sql, token.pos)

    # --------------------------------------------------------------- statements

    def parse_statement(self):
        if self.accept_keyword("EXPLAIN"):
            statement = Explain(self.parse_select())
        else:
            statement = self.parse_select()
        self.accept_punct(";")
        if self.current.kind != EOF:
            self.error("unexpected input after end of statement")
        return statement

    def parse_select(self):
        self.expect_keyword("SELECT")
        distinct = bool(self.accept_keyword("DISTINCT"))
        if not distinct:
            self.accept_keyword("ALL")

        items = [self.parse_select_item()]
        while self.accept_punct(","):
            items.append(self.parse_select_item())

        self.expect_keyword("FROM")
        table = self.parse_table_name()

        where = self.parse_expr() if self.accept_keyword("WHERE") else None

        group_by = ()
        if self.accept_keyword("GROUP"):
            self.expect_keyword("BY")
            group_by = tuple(self.parse_expr_list())

        having = self.parse_expr() if self.accept_keyword("HAVING") else None

        order_by = ()
        if self.accept_keyword("ORDER"):
            self.expect_keyword("BY")
            order = [self.parse_order_item()]
            while self.accept_punct(","):
                order.append(self.parse_order_item())
            order_by = tuple(order)

        limit = offset = None
        if self.accept_keyword("LIMIT"):
            limit = self.parse_count("LIMIT")
            if self.accept_keyword("OFFSET"):
                offset = self.parse_count("OFFSET")

        return Select(
            items=tuple(items),
            table=table,
            distinct=distinct,
            where=where,
            group_by=group_by,
            having=having,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )

    def parse_select_item(self):
        if self.accept_op("*"):
            return SelectItem(Star())
        expr = self.parse_expr()
        alias = None
        if self.accept_keyword("AS"):
            tok = self.current
            if tok.kind not in (IDENT, STRING):
                self.error("expected an alias after AS")
            alias = self.advance().value
        elif self.current.kind == IDENT:
            alias = self.advance().value
        return SelectItem(expr, alias)

    def parse_table_name(self):
        tok = self.current
        if tok.kind not in (IDENT, STRING):
            self.error("expected a table name")
        return self.advance().value

    def parse_order_item(self):
        expr = self.parse_expr()
        if self.accept_keyword("DESC"):
            return OrderItem(expr, descending=True)
        self.accept_keyword("ASC")
        return OrderItem(expr)

    def parse_count(self, clause):
        tok = self.current
        if tok.kind != NUMBER or not isinstance(tok.value, int):
            self.error(f"{clause} expects a non-negative integer")
        return self.advance().value

    def parse_expr_list(self):
        exprs = [self.parse_expr()]
        while self.accept_punct(","):
            exprs.append(self.parse_expr())
        return exprs

    # -------------------------------------------------------------- expressions

    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.accept_keyword("OR"):
            left = BinaryOp("OR", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_keyword("AND"):
            left = BinaryOp("AND", left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_keyword("NOT"):
            return UnaryOp("NOT", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        left = self.parse_additive()

        tok = self.current
        if tok.kind == OP and tok.value in _COMPARISONS:
            self.advance()
            return BinaryOp(_COMPARISONS[tok.value], left, self.parse_additive())

        if self.accept_keyword("IS"):
            negated = bool(self.accept_keyword("NOT"))
            self.expect_keyword("NULL")
            return IsNull(left, negated)

        negated = False
        if self.check_keyword("NOT"):
            nxt = self.peek()
            if nxt.kind == KEYWORD and nxt.value in ("IN", "BETWEEN", "LIKE"):
                self.advance()
                negated = True

        if self.accept_keyword("IN"):
            self.expect_punct("(")
            items = self.parse_expr_list()
            self.expect_punct(")")
            return InList(left, tuple(items), negated)

        if self.accept_keyword("BETWEEN"):
            low = self.parse_additive()
            self.expect_keyword("AND")
            high = self.parse_additive()
            return Between(left, low, high, negated)

        if self.accept_keyword("LIKE"):
            return Like(left, self.parse_additive(), negated)

        return left

    def parse_additive(self):
        left = self.parse_multiplicative()
        while self.check_op("+", "-", "||"):
            op = self.advance().value
            left = BinaryOp(op, left, self.parse_multiplicative())
        return left

    def parse_multiplicative(self):
        left = self.parse_unary()
        while self.check_op("*", "/", "%"):
            op = self.advance().value
            left = BinaryOp(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.accept_op("-"):
            operand = self.parse_unary()
            if isinstance(operand, Literal) and isinstance(operand.value, (int, float)):
                return Literal(-operand.value)  # fold "-5" into a literal
            return UnaryOp("-", operand)
        if self.accept_op("+"):
            return self.parse_unary()
        return self.parse_primary()

    def parse_primary(self):
        tok = self.current

        if tok.kind in (NUMBER, STRING):
            self.advance()
            return Literal(tok.value)

        if tok.kind == KEYWORD:
            if tok.value == "NULL":
                self.advance()
                return Literal(None)
            if tok.value in ("TRUE", "FALSE"):
                self.advance()
                return Literal(1 if tok.value == "TRUE" else 0)

        if self.accept_punct("("):
            expr = self.parse_expr()
            self.expect_punct(")")
            return expr

        if tok.kind == IDENT:
            self.advance()
            if self.check_punct("("):
                return self.parse_function_call(tok)
            return Column(tok.value)

        if tok.kind == OP and tok.value == "*":
            self.error("'*' is only allowed as a select item or inside COUNT(*)")
        self.error("expected an expression")

    def parse_function_call(self, name_token):
        name = name_token.value.upper()
        if name not in AGGREGATE_FUNCTIONS:
            raise SQLSyntaxError(
                f"unknown function {name_token.value!r} "
                f"(supported: {', '.join(sorted(AGGREGATE_FUNCTIONS))})",
                self.sql,
                name_token.pos,
            )
        self.expect_punct("(")
        if self.accept_op("*"):
            if name != "COUNT":
                self.error(f"{name}(*) is not supported; only COUNT(*) is")
            self.expect_punct(")")
            return FuncCall("COUNT", star=True)
        distinct = bool(self.accept_keyword("DISTINCT"))
        arg = self.parse_expr()
        self.expect_punct(")")
        return FuncCall(name, (arg,), distinct=distinct)
