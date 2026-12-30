"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const context = vm.createContext({});
vm.runInContext(fs.readFileSync("app/static/js/components/alerts/label_suggestions.js", "utf8"), context);

function completion(marked) {
    const caret = marked.indexOf("|");
    const text = marked.replace("|", "");
    const token = context.alertLabelCompletion(text, caret);
    if (!token) return null;
    const {kind, prefix, key, start, end} = token;
    return [kind, prefix, key, text.slice(start, end)];
}

test("complete one key or value without consuming adjacent conditions", () => {
    assert.deepEqual(completion("|"), ["key", "", undefined, ""]);
    assert.deepEqual(completion('env=prod AND (сеть.io/уз|ел =x)'), ["key", "сеть.io/уз", undefined, "сеть.io/узел ="]);
    assert.deepEqual(completion('a=1 or (b=🔥|bar AND c=x)'), ["value", "🔥", "b", "🔥bar"]);
    assert.deepEqual(completion('a=|"two words" OR b=x'), ["value", "", "a", '"two words"']);
    assert.deepEqual(completion('a="x AND y" OR b=1|2'), ["value", "1", "b", "12"]);
});

test("decode JSON prefixes and preserve spaces, quotes and parentheses", () => {
    assert.deepEqual(completion('k=" (a) \\"x| y"'), ["value", ' (a) "x', "k", '" (a) \\"x y"']);
    assert.deepEqual(completion('k="\\u0410 |'), ["value", "А ", "k", '"\\u0410 ']);
    assert.equal(completion('k="\\u0|'), null);
});

test("complete operators after conditions and groups", () => {
    assert.deepEqual(completion('(a=1 OR b="")|'), ["operator", "", undefined, ""]);
    assert.deepEqual(completion('a=1 a|nd b=2'), ["operator", "A", undefined, "and"]);
    assert.equal(completion('a="x"| AND b=2'), null);
    assert.equal(completion('bad!key=|'), null);
    assert.equal(completion("x".repeat(301) + "|"), null);
});

context.i18n = {t: key => key};
vm.runInContext(fs.readFileSync("app/static/js/components/alerts/label_actions.js", "utf8"), context);

test("only searchable scalar labels become expressions", () => {
    const condition = context.alertLabelCondition;
    assert.equal(condition("key", false), "key=false");
    assert.equal(condition("key", 0), "key=0");
    assert.equal(condition("key", ""), 'key=""');
    assert.equal(condition("а.b-2:/", "🔥"), "а.b-2:/=🔥");
    for (const text of [' (A) "x" \\', "x\n", "a OR b", "\t"]) {
        assert.equal(condition("key", text), "key=" + JSON.stringify(text));
    }
    for (const value of [null, {}, [], NaN, Infinity, "\0", "\uD800", "🔥".repeat(297)]) {
        assert.equal(condition("key", value), null);
    }
    assert.equal(condition("bad key", "value"), null);
    assert.equal(condition("key", "🔥".repeat(296)), "key=" + "🔥".repeat(296));
});

test("combine only top-level expressions and respect all three parser limits", () => {
    const combine = previous => context.combineAlertLabelCondition(previous, "AND", "region=eu");
    assert.equal(combine("env=prod OR env=stage").expression, "(env=prod OR env=stage) AND region=eu");
    assert.equal(combine("(a=b OR b=c)").expression, "(a=b OR b=c) AND region=eu");
    assert.equal(combine('note="a \\"OR\\" (x=y)"').expression, 'note="a \\"OR\\" (x=y)" AND region=eu');
    assert.equal(combine("a=b or(c=d)").expression, "(a=b or(c=d)) AND region=eu");
    assert.equal(combine("AND = OR").expression, "AND = OR AND region=eu");
    assert.equal(combine("(((((a=b))))) OR x=y").error, "alerts.search.depth");
    assert.equal(combine(Array(20).fill("a=b").join(" OR ")).error, "alerts.search.limit");
    assert.equal(combine("a=" + "x".repeat(290)).error, "alerts.search.length");
});
