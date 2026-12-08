# legacy/

Code that no active GitHub workflow uses as of 2026-12-07. It is kept only to be
mined for coverage gaps (port-plan Milestone 1) and then deleted.

- `python-kat/` – KAT harness (`kat/`), KAT tests (`tests/kat/`), `py-split-tests`.
- `releng/` – release scripts and `lib/` (everything except `releng/changelog-consume` and `releng/changelog-update`, which unit tests load).
- `tools/py-list-deps.py`

Existing E2E fixtures carry "Port of KAT's ..." comments; they are the existing
KAT-to-fixture mapping (the paths in them are now stale, the class names are not).

`python/tests/src/tests/integration/test_knative.py` imports `kat.harness` and is
un-importable until it is split in Milestone 1 step 3.

Nothing outside `legacy/` may depend on it; `make lint/legacy` enforces this.
