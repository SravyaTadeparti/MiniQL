import pytest

from miniql import SQLSyntaxError, tokenize


def kinds_values(sql):
    return [(t.kind, t.value) for t in tokenize(sql)][:-1]  # drop EOF


def test_keywords_are_case_insensitive_and_identifiers_keep_case():
    assert kinds_values("select Region from Sales") == [
        ("KEYWORD", "SELECT"),
        ("IDENT", "Region"),
        ("KEYWORD", "FROM"),
        ("IDENT", "Sales"),
    ]


def test_numbers():
    assert kinds_values("42 3.14 .5 1e3 2.5E-2") == [
        ("NUMBER", 42),
        ("NUMBER", 3.14),
        ("NUMBER", 0.5),
        ("NUMBER", 1000.0),
        ("NUMBER", 0.025),
    ]


def test_strings_with_escaped_quote():
    assert kinds_values("'it''s' ''") == [("STRING", "it's"), ("STRING", "")]


def test_quoted_identifier_can_contain_spaces_and_keywords():
    assert kinds_values('"Unit Price" "select"') == [("IDENT", "Unit Price"), ("IDENT", "select")]


def test_operators_longest_match_first():
    ops = [v for k, v in kinds_values("a<=b<>c!=d>=e||f==g<h") if k == "OP"]
    assert ops == ["<=", "<>", "!=", ">=", "||", "==", "<"]


def test_comments_and_whitespace_are_skipped():
    assert kinds_values("SELECT -- a comment\n  x\t,\ny") == [
        ("KEYWORD", "SELECT"),
        ("IDENT", "x"),
        ("PUNCT", ","),
        ("IDENT", "y"),
    ]


def test_token_positions():
    tokens = tokenize("SELECT  abc")
    assert [t.pos for t in tokens] == [0, 8, 11]


def test_unterminated_string_reports_position():
    with pytest.raises(SQLSyntaxError) as info:
        tokenize("SELECT 'oops")
    assert info.value.pos == 7
    assert "unterminated string" in str(info.value)


def test_unexpected_character():
    with pytest.raises(SQLSyntaxError, match="unexpected character '@'"):
        tokenize("SELECT @x FROM t")


def test_malformed_number():
    with pytest.raises(SQLSyntaxError, match="malformed number"):
        tokenize("SELECT 12abc FROM t")
