# Plan: Porting Emissary's Python Code to Go

**Goal:** functional equivalence. Every Python program that the active CI pipeline builds, runs or depends on is replaced by Go. Architecture and module layout are free to change; observable behavior (Envoy config, diagnostics endpoints, CLI, metrics, and the logs/messages that tests assert on) is not.

**Scope rule (revision 2):** only code and tests that **active GitHub workflows actually use** are ported or verified against. Everything else is *moved aside* (Milestone 0) and deleted later, never ported. Where the active E2E suite is weaker than the legacy KAT suite it replaced, the plan **closes those gaps first** (Milestone 1), against the *Python* implementation, so that the safety net exists before porting starts.

**Non-goals:** changing CRDs, the Envoy version, or user-visible behavior. Intentional differences go on a "known differences" list and need separate approval.

---

## 1. What the active workflows actually use

Active workflows: `ci.yaml` (orchestrator) → `lint.yaml`, `gotest.yaml`, `pytest.yaml`, `build-charts.yaml`, `build-images.yaml`, `test-images.yaml`, `release.yaml`; plus `changelog.yaml`. (`.github/workflows/deprecated/*` is inactive and ignored.)

| Workflow | What it runs | Python involvement |
|---|---|---|
| `lint.yaml` | `make lint` → golangci-lint, **mypy + ruff on `python/`**, `ct lint` charts | Python lint only exists for the code being ported; disappears with it |
| `gotest.yaml` | `make gotest` → `uv run go test -race ./...` | **Go tests spawn the real Python `diagd`** (`cmd/entrypoint/testutil_fake_test.go` does `LookPath("diagd")`; `pkg/acp/diagd_test.go`, `ambassador_test.go`; `cmd/entrypoint/{notify,healthcheck_server,unrelated_mappings}_test.go`). `uv run` exists to put diagd on PATH. These are the best *existing* end-to-end oracle for the compiler |
| `pytest.yaml` | `make pytest-unit-tests` → **only `python/tests/src/tests/unit/` (40 files)** | The unit tests are the *only* Python tests in CI |
| `build-charts.yaml` | `make charts` → `helmify-crds` → **`charts/helmify-crds.py`** | Build-time Python script |
| `build-images.yaml` | goreleaser; `make .goreleaser.yaml` → **`make-gorel.py`**; components `apiext emissary kat-client kat-server test-auth test-shadow test-stats`; reads version from `python/ambassador.version` | Python in the emissary image (`docker/emissary/Dockerfile` builds `ambassador` + `ambassador-diag` wheels); `make-gorel.py`; `docker/test-auth/auth.py`, `docker/test-shadow/shadow.py`, `docker/test-stats/*.py` |
| `test-images.yaml` | k3d + helm install + slots + **Chainsaw** running `test/e2e/fixtures/*` (146 fixtures) with Go `cmd/kat-client` and `cmd/kat-server` | Exercises diagd/ambassador end-to-end; uses `test-auth` and `test-stats` images (not `test-shadow`; no fixture uses it) |
| `release.yaml` | pushes artifacts built above | none directly |
| `changelog.yaml` | `towncrier` (third-party PyPI tool) and **`releng/changelog-consume`** (stdlib-only Python script) | one script to port; towncrier is an external tool (see §9) |

### 1.1 Python that is **active** (to be ported)

| # | Item | Used by |
|---|---|---|
| A | `python/ambassador` (compiler: config → fetch → IR → Envoy v3, cache, diagnostics, stats; ~17k LoC) | image, gotest fakes, unit tests, e2e |
| B | `python/ambassador-diag` (`diagd`: Flask/gunicorn server, templates; ~2.4k LoC) | image, gotest fakes, e2e |
| C | `python/tests/src/tests/unit/*` (40 files + `testdata/`) | `pytest.yaml` |
| D | `docker/test-auth/auth.py`, `docker/test-stats/{stats-test,stats-web}.py` | e2e fixtures (extauth, no-ui, header-routing-auth, circuitbreaker, statsd, dogstatsd) |
| E | `docker/test-shadow/shadow.py` | built in CI; **no e2e fixture uses it today** → ported only when the shadow gap (G1) is closed |
| F | `charts/helmify-crds.py` | `make charts` |
| G | `make-gorel.py` (+ `gorel.prologue`) | `make .goreleaser.yaml` |
| H | `releng/changelog-consume` | `changelog.yaml` |
| I | `python/entrypoint.sh` Python-ish glue / `python/ambassador.version` file | image, workflows (the *file* moves; it is data, not code) |
| J | Python lint/venv plumbing (`pyproject.toml`, `uv`, `lint/mypy`, `lint/black`, `python-virtual-environment`, `uv run` in `gotest`) | `lint.yaml`, `gotest.yaml`, `pytest.yaml` |

### 1.2 Python that is **NOT used** by any active workflow (move aside, delete later, never port)

| Item | Evidence |
|---|---|
| **KAT**: `python/kat/*` (harness, parser, utils) and `python/tests/src/tests/kat/*` (≈45 suites, ~14k LoC) | Only run via `make pytest` / `pytest-run-tests`, which no workflow invokes; superseded by `test/e2e` (Chainsaw) |
| **Cluster-dependent** integration tests: `test_watt_scaling.py`, the `install_ambassador` cases of `test_header_case_overrides.py` and `test_knative.py`, plus `integration/{utils,manifests}.py` and `integration/manifests/` | Only via `make pytest-integration`; not in CI |
| `python/tests/src/tests/integration/*` **offline compiler tests** (`test_bootstrap.py`, `test_tracing.py`, `test_shadow.py`, and the `@compilertest` cases in `test_header_case_overrides.py` / `test_knative.py`) | Not run by CI (`pytest.yaml` covers only `unit/`) but they need no cluster; they are **not** quarantined blindly: Milestone 1 step 3 promotes them into the active compiler test set |
| Python test support: `tests/{kubeutils,manifests,runutils,selfsigned,utils,_forward}.py` | Used only by KAT/integration |
| `releng/lib/*.py` (`ansiterm`, `check_artifacts`, `gitutil`, `mirror_artifacts`, `start_release_updates`, `uiutil`) and every `releng/*` script except `changelog-consume` (`00-release-start`, `release-ga-check`, `release-mirror-images`, `release-rc-check`, …, `release.mk`) | Manual release-manager tooling, referenced only by `build-aux/builder.mk` release targets; no workflow calls them |
| `tools/src/py-list-deps.py` | Declared in `build-aux/tools.mk`, not invoked by any workflow/target |
| `python/start-for-telepresence.sh`, `python/README.md` | developer convenience |
| `make pytest*` targets, `python-integration-test-environment`, `push-pytest-images`, `lint-pytest` helpers | no workflow calls them |
| `.github/workflows/deprecated/*` | inactive |

(Unused ≠ valueless: Milestone 1 mines KAT for *behaviors* the active suite lacks, then KAT is quarantined.)

---

## 2. Existing seams that make the port tractable

* **Process boundary.** Go `cmd/entrypoint` already talks to diagd only via HTTP on a Unix socket (`diagd_client.go`, `env.go: GetDiagdSocketPath/GetDiagdArgs/GetEventUrl`; `healthcheck_server.go: diagdPathAllowed`). A Go `diagd` can drop in behind it with no entrypoint change.
* **Output boundary.** diagd writes `envoy.json` (+ snapshots) and signals `ambex` (`pkg/ambex`). Equivalence at this file is exact and diffable.
* **Input boundary.** The WATT snapshot is Go-produced (`cmd/entrypoint/snapshot.go`).
* **Existing Go test fakes** (`testutil_fake_test.go` etc.) already run snapshot → diagd → `envoy.json` → ambex, making them a ready harness for swapping implementations.
* **E2E.** 146 Chainsaw fixtures + `cmd/kat-client`/`cmd/kat-server` (already Go) verify real traffic behavior through real Envoy.
* **Go libraries:** typed CRDs (`pkg/getambassador.io`), Envoy protobufs (`pkg/api/envoy`), `pkg/kates`, `pkg/diagnostics`, `pkg/emissaryutil`.

## 3. Strategy

1. **Differential testing is the primary tool.** Python stays runnable until the last milestone. A golden corpus produced by Python must be reproduced by Go at each pipeline stage (resources → IR → Envoy JSON → diag JSON).
2. **Port bottom-up, verify each stage, then swap** behind a switch (`AMBASSADOR_DIAGD=python|go`), flip the default, delete Python.
3. **Typed where practical** (existing protobufs + `protojson`), with `map[string]any` escape hatches for pass-through fields (`envoy_override`, `typed_config`).
4. **E2E is necessary but not sufficient.** Chainsaw tests assert traffic behavior; they cannot catch subtle Envoy-config differences, diag-UI regressions, or error-message changes. Golden diffs cover that; E2E covers "it still really works".
5. **No milestone is done until its gate passes in CI and earlier gates still pass.** `main` stays releasable; Python stays default until Milestone 10.
6. **Layout (new, deliberately not mirroring Python):** `pkg/aconf`, `pkg/fetch`, `pkg/ir`, `pkg/envoycfg`, `pkg/diagd` (+ `cmd/diagd` wired into `busyambassador`; templates via `go:embed`), `pkg/portdiff` (test-only differ).

---

## 4. Milestone 0 — Scope cut: quarantine unused code, record the CI baseline

**Purpose:** make the port's surface exactly what CI exercises, and make that measurable.

**Work**
1. Produce a one-page CI-usage inventory (this document's §1) and have maintainers sign off on §1.2 before anything moves.
2. **Move aside, don't delete** (one mechanical PR; `git mv`): create `legacy/` (or `attic/`) containing `legacy/python-kat/` (`python/kat`, `python/tests/.../kat`, `.../integration`, test support modules), `legacy/releng/` (all `releng/*` except `changelog-consume`, plus `releng/lib`), `legacy/tools/py-list-deps.py`, `legacy/python-misc/` (telepresence script). Remove the corresponding dead `make` targets (`pytest`, `pytest-integration`, `python-integration-test-environment`, `push-pytest-images`) or point them at `legacy/` with a deprecation notice. Add `legacy/README.md`: *"Unused by CI as of <date>; mined for coverage gaps in Milestone 1; delete after Milestone 10."*
3. Keep `python/ambassador.version` working; later relocated (Milestone 9).
4. Record the baseline: pass/skip lists from `make pytest-unit-tests`, `make gotest`, and a full `test-images` Chainsaw run (per-fixture result and duration). Pre-existing failures/flakes are listed explicitly.
5. Add a CI job (or script) asserting nothing outside `legacy/` imports from it.

**As executed (branch `flynn/portplan-m0`):**
- `legacy/` contains `python-kat/` (`kat/`, `tests/kat/`, `tests/_forward.py`, and the Go tool `py-split-tests`), `releng/` (all scripts except `changelog-consume` and `changelog-update` (loaded by `unit/test_changelog_update.py`), plus `lib/`), and `tools/py-list-deps.py`. `legacy/README.md` is added.
- **Deferred to Milestone 1 step 3:** `python/tests/src/tests/integration/` stays in place because it mixes offline and cluster cases; `test_knative.py` imports `kat.harness` and is un-importable until then. The `pytest`, `pytest-integration*`, `python-integration-test-environment` and `push-pytest-images` make targets stay for the same reason, as do `tests/{utils,kubeutils,manifests,runutils,selfsigned}.py`.
- Make changes: KAT targets removed from `build-aux/builder.mk`; `release.mk`/`builder.mk` repointed to `legacy/releng/`; `py-list-deps`/`py-split-tests` removed from `tools.mk`; `kat` dependency and workspace member removed from `pyproject.toml`.
- Isolation check: `make lint/legacy` (in `build-aux/lint.mk`, part of `make lint`).
- Baseline: `DevDocumentation/port-baseline.md` and `baseline-e2e-amd64.tsv` (199 unit tests; CI run 47397515202; 146/146 fixtures).

**Verification gate:** CI is green with *identical* results to the baseline after the move (unit, gotest, lint, charts, images, e2e). Nothing in the diff changes behavior.

## 5. Milestone 1 — Close E2E coverage gaps (before any porting)

**Why:** KAT was the broad regression net; Chainsaw fixtures replaced most of it, but not all. Since KAT will be deleted and the port replaces the compiler under E2E, gaps must be filled **while the Python implementation is still the reference**, so each new fixture is proven correct on Python first.

**Method**
1. Mechanically map every KAT test class and every cluster-dependent `integration/test_*.py` case → Chainsaw fixture (script over `legacy/python-kat/` and `test/e2e/fixtures/`; maintained as `DevDocumentation/port-plan-coverage.csv` or a PR checklist). Anything unmapped is a gap; each gap is either (a) new fixture, (b) new Go unit/golden test, or (c) explicitly waived with justification.
2. Do the mapping by *behavior*, not name: for each KAT class extract the Ambassador config, the queries and the expected results, and check an equivalent fixture asserts the same observable facts.
3. **Promote offline integration tests.** `test_bootstrap`, `test_tracing`, `test_shadow` and the `@compilertest` cases of `test_header_case_overrides`/`test_knative` (`test_knative_counters`, `test_testsanity`, `test_headercaseoverrides_*`) only run the compiler on YAML. Before the quarantine move in Milestone 0 is finalized, move them into `python/tests/src/tests/unit/` (so `pytest.yaml` runs them and they join the "ported to Go" list in Milestones 4–5: bootstrap/tracing/shadow/header-case → Milestone 5; Knative counters → Milestone 3), and add their YAML to the golden corpus. Only the cluster-dependent cases are mapped to fixtures.

**Gaps identified in a first pass (confirm with the mechanical mapping):**

| ID | Gap | Legacy source | Remedy |
|---|---|---|---|
| G1 | **Shadow/mirroring** has no fixture; `test-shadow` image is built but unused | `t_shadow.py` (live); `integration/test_shadow.py` is an offline compiler test, promoted per step 3 | new fixture `mapping-shadow` using `test-shadow` (also validates its Go port) |
| G2 | **TLS matrix** only partially covered (Host-oriented fixtures + istio secret + signature algorithms exist) | `t_tls.py`: `TLSContextsTest` (SNI/multiple contexts), `TLSContextProtocolMin/MaxVersion`, `TLSContextCipherSuites`, `TLSOriginationSecret`, `TLSInvalidSecret`, `TLSCoalescing`, `TLSInheritFromModule`, `TLSIngressTest`, non-Host `ClientCertificateAuthentication*` | new fixtures: `tls-min-version`, `tls-max-version`, `tls-cipher-suites`, `tls-sni-multiple-contexts`, `tls-invalid-secret`, `tls-coalescing`, `tls-inherit-from-module`, `tls-origination-secret`, `tls-ingress`, `tlscontext-client-cert` |
| G3 | **Envoy access-log / log-format** options | `t_envoy_logs.py` | new fixtures (`envoy-logs-text`, `-json`, `-path`) asserting log content via pod logs |
| G4 | **Rate limit** REST/v0/v1 variants (only gRPC, TLS, invalid-protocol present) | `t_ratelimit.py` | new `ratelimit-v1`, `ratelimit-v0` fixtures |
| G5 | **Ingress**: TLS ingress, Knative | `t_ingress.py` (`TLSIngressTest`), `integration/test_knative.py` (cluster case) | fixture `ingress-tls`; `knative-ingress` (if Knative support remains supported; else document removal) |
| G6 | **`header_case_overrides` (REQUIRED, non-waivable).** Live Module feature (`crd_module.go:161`; `v3listener.py`, `v3cluster.py`); no fixture today. Case is applied on the wire by Envoy, so only a real-traffic test proves the generated config works | `test_header_case_overrides.py` (cluster case `test_ambassador_headercaseoverrides`; offline `@compilertest` cases promoted per step 3); `test_bootstrap.py` is offline (promoted per step 3) | New fixtures **`header-case-overrides`** and **`header-case-overrides-proper-case`** — see "Header-case fixture design" below. Bootstrap needs no fixture |
| G7 | Remaining mapping/option tests (`t_mappingtests_default`, `t_mappingtests_plain`, `t_optiontests`, per-mapping CORS, `HostCRDNo8080`, listener/`t_basics` variants) | respective KAT files | mapped in step 1; add fixtures for any unmapped behavior |
| G8 | **diagd surface has no E2E at all**: `/ambassador/v0/diag/` (+ `?json`, `?loglevel`, `?mode`), `/ambassador/v0/check_alive`/`check_ready`, `/metrics`, `/ambassador/v0/diag/<source>`, features, snapshot files, ready-after-first-config, bad-config handling (previous config retained, errors surfaced) | `t_basics`/`t_stats`/diag queries in KAT; only `no-ui*` fixtures exist | new `diagd-*` fixtures plus Go **contract tests** (see Milestone 8), recorded against Python |
| G9 | **Reconfiguration behavior**: incremental updates (add/remove/modify Mapping, Host, Secret, Service) produce correct live traffic changes; large snapshots | `integration/test_watt_scaling.py` | new fixture `reconfig-churn` (apply/modify/delete in sequence with probes) + Go cache-transparency tests (Milestone 6) |
| G10 | **Tracing integration** variants beyond present fixtures | `integration/test_tracing.py` is offline (promoted per step 3); live tracing covered by existing `tracing-*` fixtures | mapped in step 1 |

**Header-case fixture design (G6).** The old test used a third-party image (`johnesmet/simple-header-echo`); do not depend on it. Go `net/http` canonicalizes header names on both read and write, so neither `kat-server` nor `kat-client` can observe wire casing. The fixture therefore needs:
* A small in-repo backend (new `cmd/test-headerecho`, built and shipped like `test-auth`) that reads the request with a raw `bufio` reader and returns the *exact bytes* of the request header names in its body, and sends response headers with fixed lowercase and mixed-case names via a raw writer.
* A raw-socket probe step (`curl -i --http1.1`/`nc` in `probe.sh`, since `kat-client` canonicalizes) that sends `x-hello-there: 1` and `X-COOL: 1` and inspects raw response headers.
* An exclusive slot (a `Module` is instance-global).
Assertions, with `header_case_overrides: [X-HELLO-There, X-COOL]`: (1) **upstream** — the backend's report shows `X-HELLO-There`/`X-COOL` casing for those headers and lowercase for others; (2) **downstream** — the raw response headers the client sees have `X-HELLO-There`/`X-COOL` casing for matching response headers and lowercase for others; (3) matching is case-insensitive on input; (4) a gRPC mapping in the same instance still works (gRPC clusters are exempt). Second fixture: `proper_case: true` together with the list → the diag/error surfaces the "Only one of 'proper_case' or 'header_case_overrides'" error, `proper_case_words` behavior wins (`X-Hello-There`-style Title-Case on the wire), and overrides are ignored. Mutation check: removing the cluster-side rule must fail assertion (1), removing the listener-side rule must fail (2).
* Also verified at the golden level: both `http_protocol_options.header_key_format.custom.rules` locations (HCM and each non-gRPC cluster), empty list, non-list, non-string entries and the error text.

For non-traffic-observable behavior (config validation messages, ordering, defaults) E2E is the wrong tool; those gaps are filled by the golden corpus (Milestone 2) and the ported unit tests (Milestones 3–7).

**Verification gate:** every new/changed fixture passes on the **Python** implementation in `test-images` (3 consecutive runs, to catch flakes); each new fixture is *mutation-checked* once (deliberately break the relevant behavior, e.g. alter the TLS min version, and confirm the fixture fails); coverage CSV shows zero unmapped, un-waived KAT behaviors; then KAT is considered fully superseded and `legacy/python-kat` is eligible for deletion at any time.

## 6. Milestone 2 — Golden corpus, differ, test infrastructure

**Purpose:** make "equivalent" measurable at every pipeline stage.

**Work**
1. **Corpus inputs** (`test/portcorpus/`): `unit/testdata/**`; every YAML in the 40 unit tests; **all manifests under `test/e2e/fixtures/*/manifests.yaml`** (146 real, CI-relevant configs) plus the new Milestone 1 fixtures; WATT snapshots from `cmd/entrypoint/testdata` and the `testutil_fake_*` fakes; `manifests/`/`docs/` examples. (Legacy KAT configs are mined only for gap analysis, not as a corpus source.)
2. **Dump tool** (throw-away Python script using `ambassador.compile`): per input emit `aconf.json`, `ir.json`, `econf.json` (Envoy), `diag.json`, `features.json`. Commit under `test/portcorpus/golden/`.
3. **Canonicaliser + differ** `pkg/portdiff`: sorts keys, normalizes numbers/durations, strips documented volatile fields, readable diffs.
4. `make go-port-check`: runs the Go implementation across the corpus per stage and diffs against golden; stages start "skipped".
5. **Python coverage** (`coverage.py`) of unit tests + corpus run to find un-exercised branches; add corpus entries until the compiler packages reach ≥ 90% line coverage; every remaining uncovered branch is justified (dead code) or covered by a ported unit test.
6. **Go-test-fake matrix:** parametrize the existing `cmd/entrypoint` fakes so they can run against `AMBASSADOR_DIAGD=python|go` (default python); removes the `uv run` dependency later.

**Gate:** corpus regenerates reproducibly; Python-vs-Python diff empty; differ unit tests pass; fakes still green with python.

## 7. Milestones 3–7 — Port the compiler (library work, offline verification)

Each milestone ports Python modules into Go packages, ports the listed **active** unit tests (`python/tests/src/tests/unit/*`, run by `pytest.yaml`) to Go next to the new code (same inputs and expected outputs), and adds the new tests listed. Once a milestone's Go tests pass in CI, the corresponding Python unit test files are deleted in that same PR (so `pytest.yaml` shrinks monotonically and CI keeps proving the remainder).

### Milestone 3 — Foundations, config ingestion, fetch
**Ports:** `utils.py` (non-HTTP: `RichStatus`, secret handlers `SecretHandler/NullSecretHandler/FSSecretHandler/KubeSecretHandler`, `SavedSecret`, `ParsedService`, `parse_bool`, `dump_json`, host-glob matching, `Timer`, …), `resource.py`, `config/*` (`Config`, `ACResource`, `ACMapping`, `ACPragma`), `fetch/*` (`ResourceFetcher`, K8s/Service/Ingress/IngressClass/Knative/Secret processors, `DependencyManager`, annotations), `constants.py`, `reconfig_stats.py`, `envoy/common.py`, `v3cidrrange.py`.
**Active unit tests ported:** `test_qualify_service`, `test_hostglob_matches`, `test_cidrrange`, `test_timer`, `test_envvar_expansion`, `test_reconfig_stats`, `test_lookup`, `test_acme_privatekey_secrets`, `test_fetch`, `test_ambassador_module_validation`, `test_host_redirect_errors`, `test_error_response_unsupported`.
**New tests:** Python-subprocess **oracle fuzzing** for `parse_service`, host globs, CIDRs, durations (≥100k cases, 0 divergences); `FSSecretHandler` file-layout comparison; **Stage-1 golden diff** (resources, order, errors, notices, verbatim messages) over the full corpus; negative corpus (malformed YAML, unknown kinds/versions, duplicates, bad `ambassador_id`, multi-doc annotations); Ingress/IngressClass/Knative → Mapping/Host translation tables.
**Gate:** Stage-1 diff empty on 100% of corpus; ported tests pass; fuzz clean.

### Milestone 4 — IR
Split into gated sub-steps.
* **4a – leaf resources:** `irresource`, `irfilter`, `irbuffer`, `irgzip`, `ircors`, `irretrypolicy`, `iripallowdeny`, `irhealthchecks`, `irlogservice`, `irratelimit`, `irtracing`, `irauth`, `irutils`, `ircluster`, `irserviceresolver`, `irambassador` (the `Module`), IR shell in `ir.py`. Tests ported: `test_irauth`, `test_irlogservice`, `test_irratelimit`, `test_healthchecks`, `test_cluster_options`, `test_cluster_resolver_sharing`, `test_buffer_limit_bytes`, `test_common_http_protocol_options`, `test_max_request_header`. New: cluster-name/hash stability fuzz vs Python oracle; resolver tests with Go Consul/endpoint fixtures.
* **4b – TLS & Hosts:** `irtlscontext`, `irtls`, `irhost` (+ ACME, redirect, selectors). Tests ported: `test_host_tls_signature_algorithms`, `test_acme_privatekey_secrets` (remaining), `test_hostglob_matches`. New: IR diff of `tls_contexts`/`hosts` incl. per-host errors, using all `host-*`/`tls*` fixtures and the G2 fixtures.
* **4c – Mappings:** `irbasemapping(group)`, `irhttpmapping(group)`, `irtcpmapping(group)`, `irmappingfactory`. Tests ported: `test_mapping`, `test_mapping_canary_group` (+ `canary_groups/*_in/_out.yaml`), `test_irmapping`, `test_tcpmapping_weight`, `test_tcpmapping_hostbinding`. New: group ordering, weight normalization (0/unset/>100), conflicts/duplicates diagnostics, `mappingSelector` binding.
* **4d – Listeners & finalize:** `irlistener`, full `ir.py` pipeline ordering. Tests ported: `test_listener`, `test_listener_common_http_protocol_options`, `test_listener_http_protocol_options`, `test_listener_statsprefix`, `test_ir`, `test_tcpmapping_hostbinding`.
**Gate:** full **Stage-2 IR diff** empty over the corpus; unreached-branch report shows no unported branch.

### Milestone 5 — IR → Envoy v3
**Ports:** `v3config`, `v3bootstrap`, `v3admin`, `v3_static_resources`, `v3runtime`, `v3ready`, `v3listener`, `v3route`, `v3httpfilter`, `v3cluster`, `v3tls`, `v3tracing`, `v3ratelimit(action)`.
**Active unit tests ported:** `test_route`, `test_router`, `test_hcm`, `test_ready`, `test_error_response_unsupported`, `test_statsd`, plus the Envoy-facing cases in the Milestone 4 tests.
**New tests:** **Stage-3 diff** of `econf.json` over the corpus; **Envoy validation** (`envoy --mode validate`) of every Go-produced config in CI (`pkg/envoytest`); proto round-trip of each output (`protojson` → proto) to catch typos Python tolerated; per-filter `typed_config` snapshot tests; route-ordering/matcher tests.
**Gate:** Stage-3 diff empty on 100%; Envoy validate passes on all.

### Milestone 6 — Cache and compile pipeline
**Ports:** `cache.py`, `compile.py`, IR/V3 cache hooks, cache statistics; `cmd/` compile CLI.
**Active unit tests ported:** `test_cache` (+ `cache_*.yaml` data), `test_reconfig_stats`, `test_timer`.
**New tests:** **cache transparency** — for each corpus input and each *sequence* of mutated snapshots (add/remove/modify Mapping/Host/Service/Secret), incremental output equals from-scratch output, under `-race`; invalidation tests; benchmark on large synthetic snapshot (replacing `test_watt_scaling` intent; Go must be no slower than Python).
**Gate:** Stages 1–3 still empty; transparency tests pass.

### Milestone 7 — Diagnostics model and Envoy stats
**Ports:** `diagnostics/diagnostics.py`, `diagnostics/envoy_stats.py`, IR diag hooks.
**Active unit tests ported:** `test_envoy_stats`.
**New tests:** **Stage-4 diff** of `diag.json` per corpus entry (incl. `loglevel`/`mode`/`filter` variants); recorded real `/stats` payloads fed to both implementations, comparing computed health and rates.
**Gate:** Stage-4 diff empty.

At the end of Milestone 7 **all 40 files under `python/tests/.../unit` are ported or explicitly waived**; `pytest.yaml` is then removed from `ci.yaml` (and from the `release` needs list) in the same PR that confirms the ported Go tests run in `gotest.yaml`.

## 8. Milestone 8 — `diagd` service

**Ports:** all of `ambassador_diag/diagd.py`:
* HTTP server on the Unix socket (`net/http`, no gunicorn) with identical routes/methods/status/headers/payloads: `/_internal/v0/{ping,features,watt,fs}`, `/ambassador/v0/{check_alive,check_ready,diag/,diag/<source>,favicon.ico}`, `/metrics` (Prometheus `client_golang` with the same names/labels/help).
* Config-load worker with the same event-coalescing semantics, snapshot rotation (`snapshot-N.yaml`, `diff*.txt`, `aconf/ir/econf-*.json`; count from `AMBASSADOR_SNAPSHOT_COUNT`), ambex signalling, ready-after-first-config, features, banner/tracking, all `AMBASSADOR_*` env vars and CLI flags per `GetDiagdArgs`.
* Templates (`diag.html`, `overview.html`, `system-info.html`, `guidance.html`, favicon) → `html/template` + `go:embed`, markup unchanged.
* `jsonpatch` diffs, `expiringdict` (small TTL cache), JSON logging with the same field names.
* New `cmd/diagd` registered in `busyambassador`; binary name `diagd` stays so `cmd/entrypoint` is untouched.

**Active tests that verify it:** the whole **`gotest`** suite running through the fakes with `AMBASSADOR_DIAGD=go` (`cmd/entrypoint/*_test.go`, `pkg/acp/diagd_test.go`, `ambassador_test.go`, `pkg/emissaryutil`), then the full **Chainsaw E2E suite** (146 + Milestone 1 fixtures) against an image built with Go diagd.

**New tests:**
* **HTTP contract tests** (`pkg/diagd`): request/response pairs recorded from Python diagd — every route, access control (`Host`/`X-Forwarded-For`/non-local), 404/405/500, multi-MB `/watt` bodies, malformed bodies, concurrent posts, keep-alive behavior (re-evaluate the `IdleConnTimeout` workaround in `diagd_client.go`). JSON canonicalised; HTML whitespace/timestamps normalized.
* `/metrics` comparison (names/types/labels; volatile values excluded).
* Snapshot-history on-disk tests (names, rotation, retention).
* Real `ambex` + Go diagd + real Envoy handshake (`pkg/envoytest`).
* Failure semantics: bad snapshot keeps last good config; SIGTERM drains.
* The G8/G9 E2E fixtures from Milestone 1 (now guarding the new server).

**Gate:** contract suite passes; `gotest` with `AMBASSADOR_DIAGD=go` passes (3 consecutive runs, no new flakes); full Chainsaw suite on a Go-diagd image has results identical to the Milestone 0 baseline plus the new fixtures all green.

## 9. Milestone 9 — Port the remaining active tools and test services

| Item | Go replacement | Verification |
|---|---|---|
| `docker/test-auth/auth.py` | Go (new `cmd/test-auth`, or fold into `cmd/kat-server` modes); Dockerfile + `generate.mk` certs unchanged | `extauth-*`, `no-ui*`, `header-routing-auth` Chainsaw fixtures pass with the Go image, and request/response behavior is diffed against Python on a recorded request set |
| `docker/test-stats/*.py` | Go (`stats-test`, `stats-web`) | `statsd`, `dogstatsd`, `circuitbreaker-basic` fixtures pass |
| new `cmd/test-headerecho` (G6) | written in Go from the start (never Python) | `header-case-overrides*` fixtures pass; mutation-checked |
| `docker/test-shadow/shadow.py` | Go | new G1 `mapping-shadow` fixture passes |
| `charts/helmify-crds.py` | Go program under `tools/` or `cmd/` | `make charts` output (`charts/emissary-crds`, templated CRDs) **byte-identical**; `ct lint` and `test-images` helm install pass |
| `make-gorel.py` + `gorel.prologue` | Go generator (or static template if the output has become trivial) | generated `.goreleaser.yaml` byte-identical for amd64/arm64/both; `build-images` still produces the same components |
| `releng/changelog-consume` | Go (small program in `tools/`) | run over repo history: identical deletions/idempotency; `changelog.yaml` stays green |
| `python/ambassador.version` | rename to a non-Python path (e.g. `build-output/version` or a `make version` target); update `builder.mk`, `e2e.mk`, `build-images.yaml`, `tools/src/docker-promote.sh` | workflows produce the same image tags/versions |
| towncrier (external PyPI tool in `changelog.yaml`) | **Decision needed:** keep running it via `uvx`/`pipx` in that single workflow (no Python in repo, no venv), or replace with a Go tool. Default: keep as external tool | `changelog.yaml` green |

**Gate:** `make generate`, `make charts`, `make .goreleaser.yaml`, `build-images`, `test-images` all green with Python tool scripts removed from the active path.

## 10. Milestone 10 — Flip the default; shadow-compare

1. Make Go diagd the default; keep `AMBASSADOR_DIAGD=python` for **one release** as rollback.
2. **Shadow compare:** a debug mode where Go diagd also runs the Python compiler on each snapshot and logs any canonical `econf` diff. Enable it across the full Chainsaw run and a soak with scrubbed real-world snapshots contributed by maintainers; zero diffs required.
3. Performance/memory comparison on the churn fixture and synthetic large snapshots (RSS and reconfig latency ≤ Python).
4. Update `ARCHITECTURE.md`, `BUILDING.md`, `CONTRIBUTING.md`, release notes (changelog snippet: image size reduction, no behavior change).

**Gate:** three consecutive green full CI runs (lint, gotest, build-charts, build-images, test-images) on the default-Go release candidate; zero shadow diffs.

## 11. Milestone 11 — Remove Python

1. Delete `python/` (compiler, diagd, remaining tests), `legacy/` (KAT, integration, old releng, py-list-deps), `pyproject.toml`, `.venv`/`uv` targets, `lint/mypy`, `lint/black`, Python stages of `docker/emissary/Dockerfile` and `docker/test-*`, the `uv run` in `gotest`, Python parts of `setup-deps`/`collect-logs` actions, and Python sections of `DEPENDENCIES.md`/`DEPENDENCY_LICENSES.md`; remove `AMBASSADOR_DIAGD` switch and shadow-compare code.
2. Final image check: no Python interpreter present (`which python3` fails); record image size and startup time.

**Gate:** clean checkout on a runner **without Python/uv** passes `make lint`, `make gotest`, `make charts`, `build-images`, `test-images`, `changelog` workflows; `git grep -nE '\.py\b|pytest|mypy|ruff'` leaves only intentional references.

---

## 12. Risk register

| Risk | Mitigation |
|---|---|
| E2E fixtures pass but Envoy config subtly differs | Golden Stage-3 diff + `envoy --mode validate`; E2E is a complement, not the oracle |
| Gap fixtures written against Python encode Python bugs | Review each against Envoy/Emissary docs; mutation-check; known-differences list |
| JSON ordering/number formatting (`orjson` vs Go) | Canonicaliser in tests; deterministic ordering in Go where observable (diag JSON, ambex input) |
| Python duck-typing accepts inputs typed Go rejects | Permissive decode with raw fallback; structural-mutation fuzz of corpus comparing error/no-error outcomes |
| Error/notice text is user-visible | Included verbatim in Stage-1/2 diffs |
| Python-specific semantics (`re` vs RE2, `fnmatch`, YAML 1.1 booleans, truthiness) | Explicit conformance tests; regexes passed to Envoy left untouched |
| Concurrency model change (threads → goroutines) | Single-writer config worker, immutable IR snapshots, `-race` everywhere |
| Corpus coverage gaps | Python coverage ≥ 90% target; mine legacy KAT only for gap analysis |
| Quarantined tests later turn out to matter | Items stay in `legacy/` until Milestone 11; Milestone 1 coverage CSV is the record of what was deliberately waived |
| Rollback | Python path kept behind a switch through Milestone 10 and one release after |

## 13. Milestone summary

| # | Milestone | Primary verification |
|---|---|---|
| 0 | Quarantine unused code; CI baseline | CI results identical after `git mv` |
| 1 | Close E2E gaps vs KAT (against Python) | New fixtures green ×3 on Python; mutation-checked; coverage map complete |
| 2 | Golden corpus, differ, fake matrix | Reproducible golden; Python self-diff empty |
| 3 | Foundations, config, fetch | Stage-1 diff; ported unit tests; oracle fuzz |
| 4 | IR (4a–4d) | Stage-2 diff; ported unit tests |
| 5 | Envoy v3 | Stage-3 diff; Envoy validate |
| 6 | Cache/compile | Cache transparency; benchmarks |
| 7 | Diagnostics/stats | Stage-4 diff; `pytest.yaml` retired |
| 8 | diagd | Contract tests; `gotest` with Go diagd; full Chainsaw suite |
| 9 | Tools & test services | Byte-identical generated artifacts; fixtures green |
| 10 | Go default; shadow mode | 3 green CI runs; zero diffs |
| 11 | Delete Python | CI green on Python-free runner |

Milestones 0 and 1 are prerequisites for everything. After Milestone 2, Milestones 3–7 form a pipeline that can overlap (e.g., Milestone 5 can start against golden IR JSON before Milestone 4 lands). Milestone 9's test-service ports can start any time after Milestone 1.
