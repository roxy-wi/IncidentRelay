"""Parse bounded, case-sensitive alert label expressions without database access."""

import json
import re
from dataclasses import dataclass
from typing import Literal

MAX_LENGTH = 300
MAX_CONDITIONS = 20
MAX_DEPTH = 5
KEY = re.compile(r"[\w][\w./:-]*")
BARE = re.compile(r'[^\s()"\\]+')
INVALID_VALUE = re.compile(r"[\x00\ud800-\udfff]")
AND = re.compile(r"AND\b", re.IGNORECASE)
OR = re.compile(r"OR\b", re.IGNORECASE)


@dataclass(frozen=True)
class Condition:
    key: str
    value: str


@dataclass(frozen=True)
class Junction:
    operator: Literal["AND", "OR"]
    left: "Expression"
    right: "Expression"


Expression = Condition | Junction


class LabelQueryError(ValueError):
    """Report a one-based character offset without retaining the query in the message."""

    def __init__(self, code: str, offset: int):
        self.code = code
        self.position = offset + 1
        super().__init__(code)


def parse_label_query(text: str) -> Expression:
    """Parse the entire expression, counting positions after trimming whitespace."""
    text = text.strip()
    if len(text) > MAX_LENGTH:
        raise LabelQueryError("too_long", MAX_LENGTH)
    parser = _Parser(text)
    result = parser.expression(0)
    if parser.pos != len(text):
        raise LabelQueryError("unexpected_token", parser.pos)
    return result


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self.conditions = 0

    def advance(self, end: int) -> None:
        self.pos = end
        while self.pos < len(self.text) and self.text[self.pos].isspace():
            self.pos += 1

    def expression(self, depth: int) -> Expression:
        result = self.conjunction(depth)
        while match := OR.match(self.text, self.pos):
            self.advance(match.end())
            result = Junction("OR", result, self.conjunction(depth))
        return result

    def conjunction(self, depth: int) -> Expression:
        result = self.atom(depth)
        while match := AND.match(self.text, self.pos):
            self.advance(match.end())
            result = Junction("AND", result, self.atom(depth))
        return result

    def atom(self, depth: int) -> Expression:
        if self.text.startswith("(", self.pos):
            if depth >= MAX_DEPTH:
                raise LabelQueryError("too_deep", self.pos)
            self.advance(self.pos + 1)
            result = self.expression(depth + 1)
            if not self.text.startswith(")", self.pos):
                raise LabelQueryError("expected_closing_parenthesis", self.pos)
            self.advance(self.pos + 1)
            return result

        key = KEY.match(self.text, self.pos)
        if not key:
            raise LabelQueryError("expected_condition", self.pos)
        self.conditions += 1
        if self.conditions > MAX_CONDITIONS:
            raise LabelQueryError("too_many_conditions", self.pos)
        self.advance(key.end())
        if not self.text.startswith("=", self.pos):
            raise LabelQueryError("expected_equals", self.pos)
        self.advance(self.pos + 1)
        return Condition(key.group(), self.value())

    def value(self) -> str:
        if self.text.startswith('"', self.pos):
            try:
                value, end = json.JSONDecoder().raw_decode(self.text, self.pos)
            except json.JSONDecodeError as error:
                raise LabelQueryError("invalid_string", error.pos) from error
        else:
            match = BARE.match(self.text, self.pos)
            if not match:
                raise LabelQueryError("expected_value", self.pos)
            value, end = match.group(), match.end()
        # PostgreSQL text and UTF-8 database drivers cannot bind these characters.
        if INVALID_VALUE.search(value):
            raise LabelQueryError("invalid_string", self.pos)
        self.advance(end)
        return value
