## Backend changes policy

Any backend code change must be covered by tests.

When changing backend logic:
- add new tests for new behavior;
- update existing tests for changed behavior;
- do not remove failing tests unless the tested behavior was intentionally removed;
- if a backend change does not need tests, explain why in the pull request.

## Interface translations

Run `python tools/check_i18n.py` before submitting translation changes. CI runs
the same check. Define each key once per language, in the same file as in
English, and preserve its format placeholders.

The check looks for complete keys in calls and lookup tables. It also recognizes
concatenated prefixes, Jinja expressions, JavaScript template literals and Python
f-strings. A dynamic match means the key may be used. Check the values supplied
at runtime before removing a translation. When introducing a new pattern, add
a focused example in `tests/i18n/test_catalog_usage.py`.

`tools/i18n_pending.json` lists individual legacy keys whose use is still
unconfirmed. Remove an entry when you verify its use or retire the key. Resolve
new warnings by fixing the reference, extending detection or removing a
confirmed obsolete key. Keep this list limited to the original review.

## Contributor License Agreement

IncidentRelay uses a Contributor License Agreement so that contributions can be distributed under the project's public source license and, where applicable, under separate commercial terms.

Before a pull request can be merged, each contributor must read [CLA.md](CLA.md) and include the following statement in the pull request description:

`I have read and agree to the IncidentRelay Contributor License Agreement (CLA.md).`

Do not merge a contribution until the contributor has expressly accepted the CLA.
