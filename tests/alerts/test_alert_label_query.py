"""Exercise the label expression grammar independently of HTTP and SQL."""

import pytest

from app.modules.alert_label_query import Condition, Junction, LabelQueryError, parse_label_query


def test_precedence_escaping_and_literal_operators():
    result = parse_label_query(r'ключ = OR oR app.k8s.io/name=a=b AnD x="a \"AND\" (b)\\c"')
    assert result == Junction(
        "OR", Condition("ключ", "OR"),
        Junction("AND", Condition("app.k8s.io/name", "a=b"), Condition("x", 'a "AND" (b)\\c')),
    )


@pytest.mark.parametrize(("term", "code"), [
    ("", "expected_condition"),
    ("()", "expected_condition"),
    ("(a=b", "expected_closing_parenthesis"),
    ("a=b)", "unexpected_token"),
    ("a=b OR", "expected_condition"),
    ("a=b ANDROID=x", "unexpected_token"),
    ("a=b c=d", "unexpected_token"),
    ("a!=b", "expected_equals"),
    ("x=", "expected_value"),
    (r"a=b\c", "unexpected_token"),
    (r'x="bad\q"', "invalid_string"),
    (r'x="\ud800"', "invalid_string"),
    (r'x="\u0000"', "invalid_string"),
    ('a="unterminated', "invalid_string"),
    ("(" * 6 + "a=b" + ")" * 6, "too_deep"),
    (" OR ".join(["a=b"] * 21), "too_many_conditions"),
    ("k=" + "a" * 299, "too_long"),
])
def test_invalid_expressions(term, code):
    with pytest.raises(LabelQueryError) as caught:
        parse_label_query(term)
    assert caught.value.code == code
    assert 1 <= caught.value.position <= len(term) + 1


def test_limits_are_inclusive():
    assert parse_label_query("k=" + "a" * 298) == Condition("k", "a" * 298)
    assert parse_label_query("(((((k=v)))))") == Condition("k", "v")
    assert isinstance(parse_label_query(" AND ".join(["k=v"] * 20)), Junction)
