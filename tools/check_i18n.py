"""Check translation catalogs and their static and dynamic references in app/."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PENDING = ROOT / "tools" / "i18n_pending.json"
SOURCE_TYPES = {".py", ".js", ".ts", ".html", ".jinja", ".jinja2", ".json", ".webmanifest"}
PLACEHOLDER = re.compile(r"\{[A-Za-z0-9_]+\}")
LOOKUP = r"(?:\bi18n\.t|\b_|\btranslate)\(\s*"
QUOTED_KEY = r"""(?P<quote>['"\x60])(?P<key>[\w.-]+)(?P=quote)"""
LITERAL = re.compile(QUOTED_KEY)
CALL = re.compile(LOOKUP + QUOTED_KEY + r"\s*(?P<op>[,)+~])")
FIXED_END = re.compile(r"""\s*[+~]\s*[\w.]+\s*[+~]\s*['"]([\w.-]+)['"]""")
PYTHON_COMMENT = re.compile(r"^[ \t]*#.*$", re.MULTILINE)
JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.DOTALL)
# Protect strings and escaped slashes in JavaScript regular expressions.
JS_TOKEN = re.compile(
    r"""
    (?P<literal>
        "(?:\\.|[^"\\\n])*"
      | '(?:\\.|[^'\\\n])*'
      | `(?:\\.|[^`\\])*`
      | \\/
    )
    | //[^\n]*
    | /\*.*?\*/
    """,
    re.VERBOSE | re.DOTALL,
)
TEMPLATE = re.compile(
    r"(?P<lookup>" + LOOKUP + r")?"
    r"""(?:[fF]['"]|\x60)(?P<text>[\w.-]+(?:\$?\{[^{}'"\x60\n]+\}[\w.-]*)+)['"\x60]"""
)
INTERPOLATION = re.compile(r"\$?\{[^{}]+\}")
# These concatenations span multiple segments. Other variables fill one segment.
DOTTED_SUFFIXES = {
    "pages.": r"[\w-]+\.(?:title|subtitle)",
    "sso.roles.": r"(?:group|team)\.[\w-]+",
    "audit.action_labels.": r"[\w-]+\.[\w-]+",
}


class MessagePairs(list):
    """Distinguish JSON objects from arrays while preserving duplicate keys."""


def read_catalog(directory: Path) -> dict[str, tuple[str, list[str]]]:
    """Record each key's owner and formatting parameters before any fallback."""
    entries = {}
    for path in sorted(directory.glob("*.json")):
        try:
            pairs = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=MessagePairs)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        if not isinstance(pairs, MessagePairs):
            raise ValueError(f"{path}: expected a JSON object")
        for key, text in pairs:
            if key in entries:
                raise ValueError(f"{path}: duplicate {key} (first in {entries[key][0]})")
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"{path}: expected a non-empty translation for {key}")
            entries[key] = (path.name, sorted(PLACEHOLDER.findall(text)))
    if not entries:
        raise ValueError(f"{directory}: empty or missing catalog")
    return entries


def _mask_comment(match: re.Match[str]) -> str:
    """Preserve literals and line numbers without joining adjacent tokens."""
    if match.lastgroup == "literal":
        return match[0]
    return " " + "\n" * match[0].count("\n")


def sources(app: Path) -> Iterator[tuple[Path, str]]:
    """Scan application sources, including uncommitted changes and lookup tables."""
    for path in sorted(app.rglob("*")):
        if path.suffix not in SOURCE_TYPES or path.name.endswith(".min.js"):
            continue
        if "vendor" in path.relative_to(app).parts or app / "static" / "i18n" in path.parents:
            continue
        source = path.read_text(encoding="utf-8")
        if path.suffix in {".js", ".ts"}:
            source = JS_TOKEN.sub(_mask_comment, source)
        elif path.suffix in {".html", ".jinja", ".jinja2"}:
            # Jinja evaluates expressions inside HTML comments before sending HTML.
            source = JINJA_COMMENT.sub(_mask_comment, source)
        elif path.suffix == ".py":
            source = PYTHON_COMMENT.sub("", source)
        yield path, source


def check_usage(app: Path, keys: set[str], pending: set[str]) -> list[str]:
    """Report unknown literal calls and keys with no plausible producer."""
    errors = []
    literals = set()
    patterns = set()
    for path, source in sources(app):
        for call in CALL.finditer(source):
            key = call["key"]
            if call["op"] in ("+", "~"):
                if any(name.startswith(key) for name in keys):
                    continue
                key += "*"
            elif key in keys:
                continue
            line = source.count("\n", 0, call.start()) + 1
            errors.append(f"{path}:{line}: missing translation {key}")

        # Complete names also occur in JS maps and Jinja assignments.
        for match in LITERAL.finditer(source):
            key = match["key"]
            if key in keys:
                literals.add(key)
            elif "." in key and key.endswith((".", "_")):
                # Includes prefixes stored in variables before i18n.t(prefix + value).
                suffix = DOTTED_SUFFIXES.get(key, r"[\w-]+")
                if end := FIXED_END.match(source, match.end()):
                    suffix = r"[\w-]+" + re.escape(end[1])
                patterns.add(re.escape(key) + suffix)

        # Keep the fixed suffixes of JS template literals and Python f-strings.
        for template in TEMPLATE.finditer(source):
            parts = INTERPOLATION.split(template["text"])
            pattern = r"[\w-]+".join(map(re.escape, parts))
            patterns.add(pattern)
            if template["lookup"] and not any(re.fullmatch(pattern, k) for k in keys):
                line = source.count("\n", 0, template.start()) + 1
                errors.append(f"{path}:{line}: missing translation {'*'.join(parts)}")

    dynamic = [re.compile(pattern) for pattern in patterns]
    unused = {
        key for key in keys - literals if not any(pattern.fullmatch(key) for pattern in dynamic)
    }
    for key in sorted(unused - pending):
        errors.append(f"No translation reference found for {key}")
    for key in sorted(pending - unused):
        errors.append(f"Remove {key} from {PENDING.name} (now referenced or deleted)")
    return errors


def check(app: Path, pending: set[str]) -> list[str]:
    """Check all locales against English, without merging catalogs."""
    root = app / "static" / "i18n"
    english = read_catalog(root / "en")
    errors = []
    for directory in sorted(root.iterdir()):
        if not directory.is_dir() or directory.name == "en":
            continue
        translated = read_catalog(directory)
        for key in sorted(english.keys() - translated.keys()):
            errors.append(f"{directory}: missing {key}")
        for key in sorted(translated.keys() - english.keys()):
            errors.append(f"{directory}: unexpected {key}")
        for key in sorted(english.keys() & translated.keys()):
            if english[key] != translated[key]:
                errors.append(f"{directory}: file or placeholders differ for {key}")
    return errors + check_usage(app, set(english), pending)


def main() -> int:
    """Fail CI on catalog errors, new unused keys or stale review entries."""
    try:
        pending = json.loads(PENDING.read_text(encoding="utf-8"))
        if not isinstance(pending, list) or not all(isinstance(k, str) for k in pending):
            raise ValueError(f"{PENDING}: expected a list of keys")
        if len(set(pending)) != len(pending):
            raise ValueError(f"{PENDING}: duplicate keys")
        errors = check(ROOT / "app", set(pending))
    except (OSError, ValueError) as exc:
        errors = [str(exc)]
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Translation checks passed ({len(pending)} keys pending review)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
