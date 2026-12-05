# Plan: Porting Emissary's Python Code to Go

**Goal:** functional equivalence. Every Python program shipped in or used to build/test Emissary is replaced by Go. Architecture and module layout are free to change; observable behavior (Envoy config, diagnostics, endpoints, CLI, metrics, logs that tests assert on) is not.

**Non-goals:** changing the CRDs, the Envoy version, or user-visible behavior. Any intentional behavior change must be recorded in a "known differences" list and approved separately.

## 1. Inventory of what is being ported

About 55k lines of Python (23.7k lines of non-test source).

| Area | Location | Lines | Role |
|---|---|---|---|
| **Core compiler** | `python/ambassador/src/ambassador` | ~17k | WATT snapshot → `ACResource`s → IR → Envoy v3 JSON |
| `config/` | `config.py`, `acresource.py`, `acmapping.py`, `acpragma.py` | ~0.9k | `Config`: resource ingestion, per-kind/version validation, ordering, errors/notices |
| `fetch/` | `fetcher.py`, `k8sprocessor.py`, `k8sobject.py`, `service.py`, `ingress.py`, `knative.py`, `secret.py`, `dependency.py`, `resource.py`, `location.py`, `ambassador.py` | ~1.9k | `ResourceFetcher`: parses WATT snapshot (k8s objects, Consul, Istio/FS secrets), annotation parsing, Ingress/Knative → Mapping/Host translation, dependency graph |
| `ir/` | 29 files | ~7.5k | `IR` and `IR*` classes: Listener, Host, TLSContext, HTTPMapping(+Group), TCPMapping(+Group), Cluster, ServiceResolver, Auth, RateLimit, LogService, Tracing, CORS, retry, health-checks, etc. Includes `IR.save_*`/`IRResource` cache-aware lifecycle |
| `envoy/` | `v3/*.py`, `common.py` | ~4.5k | `V3Config`: IR → Envoy bootstrap, listeners, routes, clusters, filters, TLS, tracing, ratelimit, runtime, admin |
| `cache.py` | | 261 | Delta-aware IR/V3 cache (`Cache`, `NullCache`) |
| `diagnostics/` | `diagnostics.py`, `envoy_stats.py` | ~1.2k | `Diagnostics` model for UI/JSON; Envoy stats scraping |
| `reconfig_stats.py`, `utils.py`, `resource.py`, `compile.py`, `VERSION.py`, `constants.py` | | ~2.4k | Helpers (secret handlers, `ParsedService`, `SavedSecret`, `dump_json`, `RichStatus`, `Timer`…), reconfig statistics, CLI-ish `compile` |
| **diagd** | `python/ambassador-diag/src/ambassador_diag` | ~2.4k + templates | Flask/gunicorn app: `/_internal/v0/{ping,features,watt,fs}`, `/ambassador/v0/{check_alive,check_ready,diag/,diag/<src>,favicon.ico}`, `/metrics`; background config-loading thread, snapshot rotation, `ambex` signalling (SIGHUP), banner/tracking, jinja templates (`diag.html`, `overview.html`, `system-info.html`, `guidance.html`) |
| **Entrypoint script** | `python/entrypoint.sh`, `start-for-telepresence.sh` | ~120 | Shell glue; already just `exec busyambassador entrypoint` |
| **Test harness** | `python/kat`, `python/tests` | ~28k | `kat` harness (builds manifests, runs `kat-client`), ~45 KAT suites, 40 unit tests, 6 integration tests |
| **Test fixtures** | `docker/test-auth/auth.py`, `docker/test-shadow/shadow.py`, `docker/test-stats/{stats-test,stats-web}.py` | ~450 | Small Python test services used by KAT |
| **Build/release tooling** | `make-gorel.py`, `charts/helmify-crds.py`, `tools/src/py-list-deps.py`, `releng/lib/*.py` | ~1.7k | Release/Helm/dependency-licence generation |

### Existing seams that make this tractable

* **Process boundary.** Go's `cmd/entrypoint` already owns the watcher and talks to diagd *only* over HTTP on a Unix socket (`cmd/entrypoint/diagd_client.go`, `env.go: GetDiagdSocketPath/GetDiagdArgs/GetEventUrl`) and the healthcheck proxy (`healthcheck_server.go: diagdPathAllowed`). A Go diagd can be dropped in behind that socket.
* **Output boundary.** diagd writes `envoy.json`/`envoy-*.json` and signals `ambex` (Go, `pkg/ambex`), which ingests it. Equivalence at this file is a precise, diffable target.
* **Input boundary.** The WATT snapshot (JSON) is Go-produced (`cmd/entrypoint/snapshot.go`, `irtype.go`).
* **Go already has** typed CRDs (`pkg/getambassador.io/v3alpha1`), Envoy protobuf bindings (`pkg/api/envoy`), kates/k8s helpers, and `pkg/diagnostics`, `pkg/emissaryutil`.

## 2. Guiding strategy

1. **Differential testing is the primary correctness tool.** Keep the Python implementation alive and runnable until the very last milestone. Build a *golden corpus* from the Python implementation and require the Go implementation to reproduce it byte-for-byte (after canonicalisation) at each layer: ACResources, IR dump, Envoy JSON, `/diag` JSON.
2. **Port bottom-up along the pipeline, verify at each stage's output,** then swap in the Go implementation behind a feature switch (`AMBASSADOR_COMPILER=python|go`) and finally delete Python.
3. **Typed, not dict-based.** Python passes `dict`-like `Resource`s everywhere. In Go, use typed structs for the IR and the Envoy config where feasible (using the existing `pkg/api/envoy` protobufs, marshalled with `protojson`), but keep an escape hatch (`map[string]any`) for pass-through fields (`envoy_override`, `typed_config`, `ambassador_id` matching). Resolve JSON key-ordering with a canonicaliser used only in tests.
4. **No milestone is "done" until its verification gate passes in CI** and the previous gates still pass.
5. **Layout.** New packages under `pkg/`, deliberately not mirroring Python:
   * `pkg/aconf` – config ingestion/validation (`config/`)
   * `pkg/fetch` – snapshot → resources (`fetch/`)
   * `pkg/ir` – IR (`ir/`, `cache.py`, `utils.py` parts)
   * `pkg/envoycfg` – IR → Envoy (`envoy/`)
   * `pkg/diagd` (+ `cmd/diagd` registered in `busyambassador`) – server, diagnostics, stats, templates (`go:embed`)
   * `pkg/katharness` – port of `python/kat` (tests only)

## 3. Milestone 0 – Baseline, golden corpus, and test infrastructure

**Purpose:** Make "equivalent" measurable before any porting.

**Work**
1. Record the current baseline: run `make pytest-unit` (`uv run pytest python/tests/src/tests/unit`) and `make pytest` (KAT+integration); store pass/fail/skip lists as `DevDocumentation`-adjacent CI artefacts. Any test skipped/failing today is explicitly listed as "pre-existing".
2. **Corpus collection.** Create `test/portcorpus/` containing inputs and Python-produced outputs. Sources of inputs:
   * `python/tests/src/tests/unit/testdata/**` (cache_*, canary_groups `*_in/_out`, listeners `*_in`)
   * All YAML embedded in unit tests (`test_ir.py`, `test_mapping.py`, `test_listener*.py`, `test_route.py`, `test_hcm.py`, `test_tls`, …)
   * All manifests generated by KAT: instrument `python/kat` (`Node.manifests()`/`config()`) to dump every `Ambassador` module/Mapping/Host/etc. each `t_*.py` suite emits, one corpus entry per suite variant (hundreds of cases).
   * `cmd/entrypoint/testdata` and `cmd/entrypoint/testutil_fake_*` snapshots (real WATT snapshots).
   * `docs/` and `manifests/` YAML examples (Mappings, Hosts, Listeners, TLS, Ingress).
3. A Python **dump tool** (`python/ambassador/.../compile.py` already has `Compile`) extended in a *throw-away* script to emit, per corpus input, in stages: `aconf.json` (resources + errors/notices), `ir.json` (`IR.as_dict()`), `envoy.json` (`V3Config.as_dict()`), `diag.json` (`Diagnostics.as_dict()`), plus `features.json`. Check outputs into `test/portcorpus/golden/` (or fetch from an artifact if too large).
4. **Canonicaliser + differ** in Go (`pkg/portdiff`): sorts object keys, normalises numbers/durations, strips known-volatile fields (timestamps, `rkey` ordering, uuids, versions), and prints readable JSON diffs. Documented list of ignorable fields is itself reviewed.
5. A `make go-port-check` target that, for each stage, runs the Go implementation over the corpus and diffs with golden. Initially all stages are "skipped".
6. Establish **coverage** of Python (`coverage.py`) over unit + KAT-driven corpus runs to find Python code paths that no corpus entry reaches; add corpus entries until the compiler packages are ≥ 90% line covered. Each uncovered branch is either covered by a new input or justified as dead code.

**Verification gate:** corpus builds reproducibly (running the dump tool twice gives identical output after canonicalisation); differ unit tests pass; Python-vs-Python self-diff is empty; baseline test report is committed.

## 4. Milestone 1 – Foundations: utilities, resources, errors

**Ports:** `utils.py` (non-HTTP parts: `RichStatus`, `SavedSecret`, `SecretInfo`, `SecretHandler`/`NullSecretHandler`/`FSSecretHandler`/`KubeSecretHandler`, `ParsedService`/`parse_service`/`parse_bool`/`dump_json`/`parse_json`/`dict_to_yaml`/`kube_service_name`/`ambassador_id matching`/`hostglob_matches`/`Timer` etc.), `resource.py` (`Resource`, `Resource.from_dict`), `config/acresource.py`, `constants.py`, `VERSION.py`, `envoy/common.py` (`EnvoyRoute`, `EnvoyCluster` helpers) and `envoy/v3/v3cidrrange.py`, `reconfig_stats.py`.

**Existing tests to reuse (port 1:1 to Go table tests, same inputs):**
`test_qualify_service.py`, `test_hostglob_matches.py`, `test_cidrrange.py`, `test_timer.py`, `test_envvar_expansion.py`, `test_reconfig_stats.py`, `test_lookup.py`, `test_acme_privatekey_secrets.py`, parts of `test_statsd.py`. Existing Go tests in `pkg/emissaryutil` / `cmd/entrypoint/parse_service_test.go` serve as cross-checks.

**New tests:**
* Property/fuzz tests (`testing/quick` or `go-fuzz`) generating random service strings, host globs, CIDRs and comparing against the **Python implementation called as a subprocess oracle** (a tiny `python -m` helper that reads JSON cases on stdin). Fuzz for ≥ 100k cases each for `parse_service`, `hostglob_matches`, `CIDRRange`, `qualify_service_name`.
* `parse_bool`/duration parsing edge cases (`durationpy` semantics: "1.5s", "3d" etc.) – explicit table from Python behavior.
* Secret handlers: temp-dir tests for `FSSecretHandler` (PEM/tls.crt/key naming, `ca.crt`, `user.key`, `cert-chain`) comparing the files written with Python's.

**Gate:** all above pass; fuzz oracle shows 0 divergences; Python tests for these files can be deleted *only* once their Go twins pass.

## 5. Milestone 2 – Config ingestion (`config/`) and the fetch layer (`fetch/`)

**Ports:** `config/config.py` (`Config`: `load_all`, `safe_store`, `ambassador_module_config`, per-kind processing order, schema/CRD-version tolerance, errors/notices/`diag` bookkeeping, `ambassador_id` filtering), `acmapping.py`, `acpragma.py`; `fetch/*` (everything: `ResourceFetcher.parse_watt`, `parse_yaml`, `parse_k8s`, `K8sProcessor` variants incl. `AggregateKubernetesProcessor`, `DeduplicatingKubernetesProcessor`, `CountingKubernetesProcessor`, `ServiceProcessor`, `IngressProcessor` (+ `IngressClass`), `KnativeIngressProcessor`, `SecretProcessor`, `DependencyManager`, `ResourceManager`, `Location`, `AmbassadorProcessor` (annotation parsing)).

Note: the Go entrypoint already pre-validates/normalises many types (`resource_validator.go`, `interesting_types.go`). Port the Python semantics faithfully first; consolidating with the Go entrypoint is a later optional clean-up.

**Existing tests:** `test_fetch.py`, `test_ambassador_module_validation.py`, `test_irmapping.py` (ingestion parts), `test_host_redirect_errors.py`, `test_error_response_unsupported.py`, `test_envvar_expansion.py`, and the Ingress/Knative flows from `t_ingress.py` and `integration/test_knative.py` (as corpus inputs only at this stage). Go tests in `cmd/entrypoint` (`host_semantic_test.go`, `unrelated_mappings_test.go`) remain unchanged.

**New tests:**
* **Stage-1 golden diff:** for every corpus input, Go `aconf.json` (all resources in order, with `rkey`, `location`, `kind`, `apiVersion`, `name`, `namespace`, errors, notices) must equal golden.
* Negative corpus: malformed YAML, unknown kinds, wrong apiVersions, missing required fields, duplicate resources, annotation-in-service cases, multi-document annotations, invalid UTF-8, `ambassador_id` mismatches. Expect identical error messages (these are user-visible in diag) – compare text exactly.
* Ingress / IngressClass / Knative → Mapping/Host translation tables, including TLS secret references and default backend handling.
* Dependency-manager ordering tests (secrets before IR consumers; cycles).

**Gate:** Stage-1 diff empty on 100% of corpus; unit tests above pass.

## 6. Milestone 3 – IR: leaf resources

**Ports** (those without heavy cross-resource logic): `irresource.py`, `irfilter.py`, `irbuffer.py`, `irgzip.py`, `ircors.py`, `irretrypolicy.py`, `iripallowdeny.py`, `irhealthchecks.py`, `irlogservice.py`, `irratelimit.py`, `irtracing.py`, `irauth.py`, `irutils.py`, `ircluster.py`, `irserviceresolver.py` (Kubernetes/Consul/endpoint resolvers), `irambassador.py` (the `Ambassador` module → `IRAmbassador`, incl. defaults, `envoy_log_*`, `lua_scripts`, `error_response_overrides`, `max_request_headers_kb`, HTTP/2 protocol options, header case overrides, `x-forwarded-proto` handling, `ip_allow/deny`, `diagnostics`, `server_name`, etc.), and the `IR` shell in `ir.py` (constructor, `save_resource`, `save_filter`, `save_host`, `get_cluster`, `add_cluster`, `ir_resolvers`, `IR.features()`, `IR.as_dict()`, `IR.agent_*`, `diag_*`/`dump`).

**Existing tests:** `test_irauth.py`, `test_irlogservice.py`, `test_irratelimit.py`, `test_healthchecks.py`, `test_cluster_options.py`, `test_cluster_resolver_sharing.py`, `test_buffer_limit_bytes.py`, `test_common_http_protocol_options.py`, `test_max_request_header.py`, `test_ambassador_module_validation.py`, `test_ir.py` (relevant parts), `test_cache.py` (basic, see M6).

**New tests:**
* **Stage-2 golden diff (partial):** IR sections for `ambassador`, `filters`, `clusters`, `resolvers`, `log_services`, `tracing`, `ratelimit`, `tls_contexts` (from `Ambassador`-module-only corpus entries first).
* Cluster naming/hash stability: cluster names (`cluster_<svc>_<ns>_<hash>`) must be identical; unit tests with property checks against the Python oracle (`fuzz` on service/ns/ports/TLS ctx).
* Resolver tests with fake endpoint/Consul data from `cmd/entrypoint/testdata` and `consul_test.go` fixtures.

**Gate:** IR diff empty for the "leaf" subset of corpus; unit tests pass.

## 7. Milestone 4 – IR: TLS, Hosts, Listeners, Mappings

The most intricate part. It is split into three sub-steps, each with its own gate.

**4a. TLS and Hosts:** `irtlscontext.py`, `irtls.py`, `irhost.py` (`IRHost`, `HostFactory`, ACME handling, redirect/`requestPolicy`, `tlsSecret`/`tlsContext`, `selector`, `mappingSelector`, `hostname` wildcard rules, `insecure.action`, `tls` min/max/cipher/alpn/sigalgs/`sni`/`cert_required`), plus `IR.finalize` secret-resolution paths.
Tests: `test_host_tls_signature_algorithms.py`, `test_hostglob_matches.py`, `test_host_redirect_errors.py`, `test_acme_privatekey_secrets.py`, `t_tls.py` & `t_hosts.py` configs via corpus, `listeners/host_missing_tls_in.yaml`. New: diff of `tls_contexts`, `hosts`, and per-host errors.

**4b. Mappings:** `irbasemapping.py`, `irbasemappinggroup.py`, `irhttpmapping.py`, `irhttpmappinggroup.py` (canary weights, `add_mapping`, `finalize`, header/query/regex matching, `precedence`, `host_redirect`, `regex_rewrite`, `rewrite`, `shadow`, `timeout_ms`/`idle_timeout`, `circuit_breakers`, `load_balancer` policies/hash-policies, `auth`/`ratelimit` bypass, `cors`, `retry_policy`, `keepalive`, `labels`, `add_request_headers` etc.), `irtcpmapping.py`, `irtcpmappinggroup.py`, `irmappingfactory.py`.
Tests: `test_mapping.py`, `test_mapping_canary_group.py` (+ `canary_groups/*_in/_out.yaml`), `test_irmapping.py`, `test_tcpmapping_weight.py`, `test_tcpmapping_hostbinding.py`, `test_route.py` (IR half), plus all `t_mapping*`, `t_headerrouting`, `t_queryparameter_routing`, `t_retrypolicy`, `t_circuitbreaker`, `t_regexrewrite_forwarding`, `t_redirect`, `t_shadow`, `t_tcpmapping`, `t_loadbalancer`, `t_cors`, `t_optiontests`, `t_request_header`, `t_ratelimit`, `t_ip_allow_deny` configs as corpus. New: mapping-group sort order, weight normalisation (`weight` = 0 / unset / sum > 100), duplicate-mapping and conflict diagnostics, `ambassador_id`/`mappingSelector` binding.

**4c. Listeners & final IR:** `irlistener.py` (`IRListener`, `ListenerFactory`: protocol stacks, security models, Host↔Listener matching, `statsPrefix`, HTTP/1/2/3 options), remainder of `ir.py` (`IR.__init__` pipeline ordering, `finalize` ordering, `walk_saved_resources`, `route_cache` hooks, agent/`mapping_ir` helpers). Tests: `test_listener.py`, `test_listener_common_http_protocol_options.py`, `test_listener_http_protocol_options.py`, `test_listener_statsprefix.py`, `test_ir.py`, `test_hostglob_matches.py`, `t_basics`, `t_plain`, `t_hosts`, `t_tls`, `t_no_ui*` configs.

**Gate (M4):** *full* Stage-2 IR diff empty over the entire corpus; all IR-oriented unit tests ported and passing; unreached-branch report from M0 coverage run shows no unported branches.

## 8. Milestone 5 – IR → Envoy v3 (`envoy/`)

**Ports:** `v3config.py`, `v3bootstrap.py`, `v3admin.py`, `v3_static_resources.py`, `v3runtime.py`, `v3ready.py`, `v3listener.py` (HCM, filter chains, TLS/SNI match, TCP proxy, proxy-protocol, `v3_listener` ordering, access logs, `use_remote_address`, `xff_num_trusted_hops`, `strip_matching_host_port`, `merge_slashes`, `reject_requests_with_escaped_slashes`, HTTP/3/QUIC where present), `v3route.py` (`V3Route`, `V3RouteVariants`, header/query/regex matchers, rewrite, redirect, shadow, retry, cors, timeouts, hash policy, per-route filters, `typed_per_filter_config`, ratelimit actions via `v3ratelimitaction.py`), `v3httpfilter.py` (auth, cors, gzip, buffer, lua, grpc_web/grpc_stats/bridge, ip allow/deny RBAC, router, ratelimit, tracing), `v3cluster.py`, `v3tls.py`, `v3tracing.py`, `v3ratelimit.py`.

Implementation notes: build with `pkg/api/envoy` protobufs and `protojson`; where Python emitted raw dicts (including `envoy_override` merges and `typed_config` `@type`), port the dict logic but validate the output via `proto.Unmarshal` of the marshaled JSON to catch typos the Python version silently allowed. Output ordering (listeners/routes/clusters sort) must match Python.

**Existing tests:** `test_route.py`, `test_router.py`, `test_hcm.py`, `test_ready.py`, `test_listener*.py`, `test_cluster_options.py`, `test_common_http_protocol_options.py`, `test_max_request_header.py`, `test_buffer_limit_bytes.py`, `test_irauth.py`, `test_irlogservice.py`, `test_irratelimit.py`, `test_healthchecks.py`, `integration/test_bootstrap.py`, `integration/test_tracing.py`, `integration/test_header_case_overrides.py`; Go `pkg/ambex` & `pkg/envoytest` tests.

**New tests:**
* **Stage-3 golden diff:** `envoy.json` (+ `ready`/`bootstrap` fragments) identical for all corpus entries.
* **Envoy validation:** run the real Envoy binary (`envoy --mode validate -c`) over every Go-produced bootstrap/xDS dump in CI (`pkg/envoytest`), proving the config loads. Also load in ambex (`pkg/ambex`) via its existing tests.
* Route-ordering and header/regex matcher tests extracted from `test_route.py`.
* Snapshot tests for each HTTP filter's `typed_config` with all option combinations.

**Gate:** Stage-3 diff empty on 100% of corpus; Envoy `validate` passes on all outputs; all unit tests above are ported and passing.

## 9. Milestone 6 – Cache, compile pipeline, and CLI

**Ports:** `cache.py` (`Cache`, `NullCache`, delta handling, invalidation graph, `dump`, cache stats), `compile.py`, `IR` cache hooks (`IRResource.cache_key`, `is_cached`, `reuse`), `V3Config` cache hooks, `Timer`-driven reconfig stats; a `cmd/` subcommand `ambassador-compile` (replacing `python -m ambassador.compile`) used by tests and the dump tool.

**Existing tests:** `test_cache.py` (random + delta datasets `cache_*.yaml`) — **the most important equivalence test for this milestone**; `test_reconfig_stats.py`, `test_timer.py`.

**New tests:**
* **Cache transparency:** for every corpus input, compile with cache on vs. `NullCache`; outputs must be identical. For sequences of snapshots (delta corpus built by mutating inputs: add/remove/modify one Mapping/Host/Service/Secret), the incremental output after each step must equal a from-scratch compile of that step (`go test -race`).
* Invalidation tests: modifying a TLS secret invalidates dependent hosts/clusters; removing a Mapping removes its routes.
* Benchmarks vs Python on large synthetic snapshots (`test_watt_scaling.py` inputs) to confirm no regression; set a budget (Go must be ≥ as fast).

**Gate:** Stage-1…3 diffs still empty; cache transparency tests pass; Go compile CLI reproduces `python -m ambassador.compile` output across corpus.

## 10. Milestone 7 – Diagnostics model and Envoy stats

**Ports:** `diagnostics/diagnostics.py` (`Diagnostics`, `DiagResult`, `DiagCluster`, `DiagRouteGroup`, `DiagSource`, overview/`as_dict`/`include_ssl_stuff`/error aggregation), `diagnostics/envoy_stats.py` (`EnvoyStats`, `EnvoyStatsMgr`: scrape `/stats`, parse, cluster health/request-rate calculations, update cadence), `IR` diag hooks (`IR.diag_*`).

**Existing tests:** `test_envoy_stats.py`, `test_cluster_options.py` (diag cases), `t_stats.py`, `t_no_ui*.py`, parts of `test_ambassador.py`; Go `pkg/diagnostics` tests.

**New tests:**
* **Stage-4 golden diff:** `Diagnostics.as_dict()` for each corpus entry (`diag.json`), including `?loglevel`, `?mode`, `?filter` variants.
* Envoy-stats parser: feed recorded `/stats` payloads (capture from real Envoy in KAT) into Go and Python and compare computed health/rates.

**Gate:** Stage-4 diff empty; stats unit tests pass.

## 11. Milestone 8 – diagd service

**Ports:** `ambassador_diag/diagd.py` entirely:
* HTTP server on the Unix socket (`net/http`; no gunicorn) with identical routes, methods, status codes and payloads: `/_internal/v0/{ping,features,watt,fs}`, `/ambassador/v0/{check_alive,check_ready,diag/,diag/<source>,favicon.ico}`, `/metrics` (Prometheus via `client_golang`, same metric names/labels/help text as `prometheus_client` registry).
* Config-loading worker (single-writer queue replacing Python threads), `AmbassadorEventWatcher` semantics: event coalescing, `load_config_watt/fs`, `_load_ir` snapshot rotation (`snapshot-N.yaml`, `diff-*.txt`, `aconf-*.json`, `ir-*.json`, `econf-*.json`, retention `AMBASSADOR_SNAPSHOT_COUNT`), `ambex` notification (SIGHUP/PID file), `check_ready` gating on first config, `features` reporting, `tracking`/`banner`, `AMBASSADOR_*` env var parsing and CLI flags (`--no-debugging`, `--workers`, `--k8s`, `--no-watch`, `--kick`, `--notices`, `--banner-endpoint`, `--snapshot-path` etc., preserving `GetDiagdArgs`).
* Templates: port Jinja2 (`diag.html`, `overview.html`, `system-info.html`, `guidance.html`, favicon) to `html/template` via `go:embed`; keep markup/CSS/JS identical.
* `jsonpatch` (RFC 6902 diff used for `diff-*.txt` / `?patch`), `expiringdict` (→ small TTL cache), JSON logger (`python-json-logger` format → `slog`/`zap` JSON with the same field names, since KAT scrapes some log lines).
* Admin-local-only enforcement (`AMBASSADOR_ALLOW_NON_LOCAL`/`t_no_ui_allow_non_local`), debug/`loglevel` endpoints.
* A new `cmd/diagd` registered in `pkg/busy` / `cmd/busyambassador`; keep binary name `diagd` so `cmd/entrypoint/entrypoint.go` is unmodified.

**Existing tests:** `test_ready.py`, `test_statsd.py`, `test_envvar_expansion.py`, `test_changelog_update.py` (not diagd-specific; see M11), `integration/test_bootstrap.py`, `test_header_case_overrides.py`, `test_tracing.py`, `test_shadow.py`, `test_watt_scaling.py`, `t_stats.py`, `t_no_ui.py`, `t_no_ui_allow_non_local.py`, `t_basics.py`, `t_envoy_logs.py`, Go tests `cmd/entrypoint/*_test.go` (`snapshot_server_test.go`, `healthcheck_server_test.go`, `diagd`-related fakes) — these already have a fake diagd contract.

**New tests:**
* **HTTP contract tests (`pkg/diagd`):** replay recorded request/response pairs from Python diagd (record via a proxy during KAT runs): status code, headers (`Content-Type`, cache headers), body (JSON canonicalised, HTML normalised for whitespace/timestamps). Cover every route, `Host`-header/`X-Forwarded-For` access control cases, 404/405/500 behaviors, large (multi-MB) `/watt` bodies, malformed bodies, concurrent posts, keep-alive reuse (the `IdleConnTimeout` workaround in `diagd_client.go` should be re-evaluated).
* **Metrics test:** scrape Go `/metrics` and Python `/metrics` after the same snapshot sequence and compare metric names/types/labels (values for volatile gauges excluded).
* **Snapshot-history tests:** post N snapshots, verify files on disk (names, rotation, counts).
* **Ambex handshake test:** run real `ambex` + Go diagd; verify Envoy receives updates (`pkg/envoytest`).
* **Crash/shutdown/signal tests:** SIGTERM drains, bad snapshot does not kill the server and leaves the last good config.
* **Feature switch:** `AMBASSADOR_COMPILER`/`AMBASSADOR_DIAGD=go|python` allows running both in CI for A/B runs.

**Gate:** HTTP contract suite passes; an end-to-end run of Emissary with Go diagd (Python still installed) passes the **whole KAT suite and integration suite** (see §12); no new flaky tests across 3 consecutive CI runs.

## 12. Verification via full-system tests (applies from M8 onward, and repeated at M9/M10)

KAT (`python/tests/src/tests/kat/*`, ~45 files) is the end-to-end oracle: it deploys Emissary in a cluster, sends queries via `kat-client` and checks responses. While `python/kat` is still Python (it is only a *test* harness), run the entire suite against the Go-diagd image:

* `make pytest-unit` (until its tests are ported, run the Python tests against the Go compiler through the `ambassador-compile` shim/pytest adapter — optional but valuable) and `make pytest` (KAT + integration: `test_bootstrap`, `test_header_case_overrides`, `test_knative`, `test_shadow`, `test_tracing`, `test_watt_scaling`).
* Go tests: `make gotest` (includes `cmd/entrypoint`, `pkg/ambex`, `pkg/diagnostics`, etc.).
* Chart tests (`make test-chart`) and e2e (`build-aux/e2e.mk`).

The pass/fail set must be identical to the M0 baseline.

## 13. Milestone 9 – Flip the default; run both in shadow mode

1. Make Go the default compiler/diagd in the image; leave the Python implementation selectable via env var for one release (rollback path).
2. **Shadow-compare in CI/soak:** a debug mode where Go diagd also invokes the Python compiler on the same snapshot and logs any `envoy.json` diff (canonicalised). Run in the KAT suite and a long soak (replaying real-world snapshots contributed by maintainers/users, scrubbed of secrets) — zero diffs required.
3. Performance and memory comparison under `test_watt_scaling.py` load (Go must be ≤ Python in RSS and reconfig latency).
4. Update `DevDocumentation/ARCHITECTURE.md`, `BUILDING.md`, `docs/`, CHANGELOG.

**Gate:** default-Go release candidate passes full CI (unit, KAT, integration, chart, e2e) three times consecutively; shadow mode shows zero diffs on the entire corpus and soak set.

## 14. Milestone 10 – Port the test harness and test fixtures to Go

Now that product code is Go, retire Python from the test side.

1. **Test services:** port `docker/test-auth/auth.py`, `docker/test-shadow/shadow.py`, `docker/test-stats/stats-test.py` and `stats-web.py` to Go (some may fold into `cmd/kat-server`, which already exists). Update their Dockerfiles; verify with `t_extauth.py`, `t_shadow.py`, `t_stats.py` *before* porting those suites.
2. **KAT harness (`python/kat`: `harness.py`, `parser.py`, `utils.py`)** → `pkg/katharness`: Node/Test/Query/Result model, manifest generation (YAML), name uniqueness, `abstract_test`, variants, `kat-client` invocation, `expected` & `results` checks, `skip`/`xfail` semantics, kube version-compat helpers, TLS/selfsigned helpers (`tests/selfsigned.py`), `kubeutils`, `manifests.py`, `runutils`, `_forward.py` (port-forward), `utils.py`.
   * Verification: **manifest-equivalence test** — for every KAT suite, the Go harness generates the same manifest YAML (canonicalised) and `kat-client` query JSON as the Python harness (compare dumps). Then run each ported suite against a cluster.
3. **KAT suites** (`python/tests/src/tests/kat/t_*.py`, 45 files, ~14k lines): port in batches of related suites, in this order, with each batch verified against a live cluster before the next: (a) `t_basics`, `t_plain`, `t_no_ui*`, `t_hosts`, `t_tls`; (b) mapping/routing suites; (c) auth/ratelimit/logservice/tracing/stats; (d) gRPC/web/bridge/stats, tcpmapping, consul, ingress; (e) remainder. A suite is "ported" only when (i) the Go suite passes, (ii) its generated manifests equal the Python ones, and (iii) a deliberate regression injected into the Go compiler (mutation check, e.g. flip a route match) makes it fail.
4. **Unit tests (`python/tests/src/tests/unit`)**: any not yet ported in M1–M8 are converted to Go tests next to the code. `test_changelog_update.py` → a Go test or CI script validating `docs/releaseNotes.yml`/CHANGELOG conventions.
5. **Integration tests** (`python/tests/src/tests/integration`) → Go tests (`test/` or `//go:build integration`), using `pkg/dtest`/`pkg/kates`/`pkg/k8s`; reuse the YAMLs in `integration/manifests/`.
6. Update `make pytest*`, `make test` targets to run the Go equivalents (keep `make pytest*` aliases temporarily).

**Gate:** Go KAT + integration suites pass with the same set of test names/coverage as baseline (a checklist mapping every Python test function → Go test, maintained in the PR and checked off; no Python test left unmapped or explicitly waived with justification).

## 15. Milestone 11 – Port build/release tooling

| Script | Go replacement | Verification |
|---|---|---|
| `charts/helmify-crds.py` | `tools/src/helmify-crds` (Go, YAML via `sigs.k8s.io/yaml`/`yaml.v3` preserving comments/ordering) | Run on current `crds.yaml`; resulting `charts/emissary-ingress/crds/*.yaml` byte-identical to checked-in; `make test-chart` + `helm template` diff |
| `make-gorel.py` + `gorel.prologue` | Go generator | Generated `.goreleaser.yml` byte-identical |
| `tools/src/py-list-deps.py` | Go (`go-licenses`/module graph or direct port) for Python deps — becomes obsolete once no Python deps remain; delete along with `DEPENDENCIES.md` Python sections | `make generate` leaves `DEPENDENCIES.md`/`DEPENDENCY_LICENSES.md` consistent |
| `releng/lib/*.py` (`gitutil`, `uiutil`, `ansiterm`, `check_artifacts`, `mirror_artifacts`, `start_release_updates`) | Go `tools/src/releng` or shell | Dry-run against a test tag/registry in a sandbox; compare outputs |

**Gate:** `make generate` + `make check-generate` (or the repo's equivalent "generated files up to date" CI job) produce no diff.

## 16. Milestone 12 – Remove Python

1. Delete `python/` (`ambassador`, `ambassador-diag`, `kat`, `tests`), `entrypoint.sh` Python bits, `pyproject.toml`, `uv.lock`, `.venv` targets (`python-virtual-environment`), `build-aux` Python stages (`builder.mk`, `check.mk`, `generate.mk`, `tools.mk`), Dockerfile Python stages (`docker/emissary/Dockerfile`, `docker/test-*`), `towncrier.toml` if Python-only, Python linters (ruff/mypy) from CI.
2. Remove the `AMBASSADOR_COMPILER`/`AMBASSADOR_DIAGD` switch and shadow-compare code.
3. Update docs (`ARCHITECTURE.md` "Diagd" section, `BUILDING.md`, `CONTRIBUTING.md`, `DEPENDENCIES.md`, python README) and `CHANGELOG`/release notes (image size reduction, no behavior change).
4. Final image check: image contains no Python interpreter (`docker run … which python3` fails); size and startup time recorded.

**Gate:** clean checkout with Python tooling absent: `make generate`, `make test`, image build, KAT, chart tests, and e2e all pass in CI; `git grep -n '\.py\b\|pytest\|python'` leaves only intentional references.

## 17. Cross-cutting risk register

| Risk | Mitigation |
|---|---|
| Hidden dict-order / float / int formatting differences in JSON (Python `orjson` vs Go) | Canonicaliser in tests; for runtime output, keep Go ordering deterministic and match Python where Envoy/ambex or users could observe (`diag` JSON order); verify ambex ingestion is order-insensitive or sort identically |
| Python duck-typing quietly accepts values Go's typed structs reject | Decode into typed structs with a permissive "raw" fallback; negative corpus from real-world configs; fuzz structural mutations of corpus inputs and compare error/no-error outcomes |
| Error/notice message text is user-visible and asserted by KAT | Treated as part of the API; Stage-1/2 diffs include messages verbatim |
| Behaviour dependent on Python-specific semantics (regex dialect—`re` vs RE2, `fnmatch`, `str.format`, truthiness, YAML 1.1 booleans via PyYAML vs `yaml.v3`) | Explicit conformance tests for each: regex strings passed through to Envoy are untouched; host-glob/`fnmatch` ported by hand and fuzzed; YAML parsing choice (e.g. `yaml.v2`-style bool/octal handling) validated on corpus |
| Concurrency (Python GIL + threads in diagd) | Single-writer config worker, immutable IR snapshots, `go test -race` across all packages |
| Coverage gaps in the corpus | M0 coverage measurement; add inputs until compiler coverage target met; mutation checks on KAT suites in M10 |
| Large effort in M4/M5 | Split into sub-milestones with independent gates; each can be merged behind the feature switch (not default) so `main` stays releasable |
| Rollback | Python path remains behind a switch through M9 and one release afterward |

## 18. Milestone summary

| # | Milestone | Primary verification |
|---|---|---|
| 0 | Baseline, corpus, differ | Reproducible golden outputs; baseline report |
| 1 | Utilities / resources | Ported unit tests + Python-oracle fuzzing |
| 2 | Config + fetch | Stage-1 (`aconf`) diff, negative corpus |
| 3 | IR leaf resources | Partial Stage-2 (IR) diff + unit tests |
| 4 | IR TLS/Host/Mapping/Listener | Full Stage-2 diff |
| 5 | Envoy v3 generation | Stage-3 (`envoy.json`) diff + Envoy `--mode validate` |
| 6 | Cache + compile CLI | Cache transparency / delta equivalence |
| 7 | Diagnostics + stats | Stage-4 (`diag`) diff |
| 8 | diagd service | HTTP contract tests + full KAT/integration with Go diagd |
| 9 | Go by default; shadow mode | Three green CI runs; zero shadow diffs |
| 10 | Test harness, fixtures, KAT/unit/integration to Go | Manifest equivalence; test-mapping checklist; mutation checks |
| 11 | Build/release tooling | Byte-identical generated artifacts |
| 12 | Delete Python | Clean-room CI without Python |

Milestones 0–7 are mostly library work with offline, deterministic verification; they can proceed in parallel after M0 (e.g. M5 can begin against golden IR JSON before M4 lands, and M7 against golden IR before M5). M8 depends on M1–M7; M10 can start (test services, harness) once M8 is stable. Each merge to `main` must leave the Python path as the default until M9.
