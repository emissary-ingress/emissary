from pathlib import Path

import pytest
import yaml

from ambassador import IR, Config, EnvoyConfig
from ambassador.fetch import ResourceFetcher
from ambassador.utils import NullSecretHandler
from tests.selfsigned import TLSCerts
from tests.utils import compile_with_cachecheck, default_listener_manifests, logger

pytestmark = pytest.mark.compilertest

SYSTEM_CA = "/etc/ssl/certs/ca-certificates.crt"


def resource(kind, name, **spec):
    return {
        "apiVersion": "getambassador.io/v3alpha1",
        "kind": kind,
        "metadata": {"name": name, "namespace": "default"},
        "spec": spec,
    }


def mapping(name, service="https://backend.example:8443", **kwargs):
    return resource("Mapping", name, hostname="*", prefix=f"/{name}/", service=service, **kwargs)


def compile_resources(*resources, errors_ok=False):
    manifests = default_listener_manifests() + yaml.safe_dump_all(resources, explicit_start=True)
    compiled = compile_with_cachecheck(manifests, errors_ok=errors_ok)
    return compiled["xds"].as_dict()["static_resources"]


def route_clusters(*resources, errors_ok=False):
    """Follow actual route references, independent of how cluster names are generated."""
    return clusters_by_prefix(compile_resources(*resources, errors_ok=errors_ok))


def clusters_by_prefix(envoy):
    clusters = {cluster["name"]: cluster for cluster in envoy["clusters"]}
    routes = {}
    for listener in envoy["listeners"]:
        for chain in listener["filter_chains"]:
            for envoy_filter in chain["filters"]:
                route_config = envoy_filter["typed_config"].get("route_config", {})
                for vhost in route_config.get("virtual_hosts", []):
                    for route in vhost["routes"]:
                        prefix = route["match"].get("prefix")
                        cluster = route.get("route", {}).get("cluster")
                        if prefix and cluster:
                            routes[prefix] = clusters[cluster]
    return routes


def tls_context(cluster):
    return cluster["transport_socket"]["typed_config"]


def assert_peer_validation(context, san_type, expected_name, ca_filename):
    validation = context["common_tls_context"]["validation_context"]
    assert validation["trusted_ca"] == {"filename": ca_filename}
    assert validation["match_typed_subject_alt_names"] == [
        {"san_type": san_type, "matcher": {"exact": expected_name}}
    ]


@pytest.mark.parametrize(
    "service,options",
    [
        ("https://backend.example:8443", {}),
        ("backend.example:8443", {"tls": True}),
    ],
)
def test_verify_mapping_peer_by_service_hostname(service, options):
    routes = route_clusters(mapping("secure", service, host_rewrite="http.example", **options))
    context = tls_context(routes["/secure/"])
    assert context["sni"] == "backend.example"
    assert_peer_validation(context, "DNS", "backend.example", SYSTEM_CA)
    assert "tls_certificates" not in context["common_tls_context"]


@pytest.mark.parametrize(
    "service,expected_ip",
    [
        ("https://192.0.2.1:8443", "192.0.2.1"),
        ("https://[2001:db8::1]:8443", "2001:db8::1"),
    ],
)
def test_verify_mapping_peer_by_ip(service, expected_ip):
    context = tls_context(route_clusters(mapping("ip", service))["/ip/"])
    assert "sni" not in context
    assert_peer_validation(context, "IP_ADDRESS", expected_ip, SYSTEM_CA)


def test_plain_http_and_legacy_https():
    routes = route_clusters(
        resource("Module", "ambassador", config={"verify_upstream_tls": False}),
        mapping("legacy"),
        mapping("legacy-flag", "backend.example:8443", tls=True),
        mapping("http", "http://backend.example:8080"),
    )
    for prefix in ("/legacy/", "/legacy-flag/"):
        assert tls_context(routes[prefix])["common_tls_context"] == {}
    assert "transport_socket" not in routes["/http/"]


@pytest.mark.parametrize("private_route,public_route", [("a", "z"), ("z", "a")])
def test_separate_upstream_pools_for_different_trust(private_route, public_route):
    ca_file = "/certs/private-ca.pem"
    routes = route_clusters(
        resource(
            "TLSContext",
            "private-trust",
            cacert_chain_file=ca_file,
            sni="origin.example",
        ),
        mapping(private_route, tls="private-trust"),
        mapping(public_route),
        mapping("another-private", tls="private-trust"),
    )
    private = routes[f"/{private_route}/"]
    public = routes[f"/{public_route}/"]
    assert private["name"] != public["name"]
    assert private["name"] == routes["/another-private/"]["name"]
    private_tls = tls_context(private)
    assert private_tls["sni"] == "origin.example"
    assert "tls_certificates" not in private_tls["common_tls_context"]
    assert_peer_validation(private_tls, "DNS", "origin.example", ca_file)
    assert_peer_validation(tls_context(public), "DNS", "backend.example", SYSTEM_CA)


def test_verify_named_context_preserves_client_authentication():
    ca_file = "/certs/root.pem"
    routes = route_clusters(
        resource(
            "TLSContext",
            "mtls",
            cert_chain_file="/certs/client.pem",
            private_key_file="/certs/client.key",
            cacert_chain_file=ca_file,
            min_tls_version="v1.3",
        ),
        mapping("mtls", "backend.example:8443", tls="mtls"),
    )
    context = tls_context(routes["/mtls/"])
    common = context["common_tls_context"]
    assert common["tls_certificates"] == [
        {
            "certificate_chain": {"filename": "/certs/client.pem"},
            "private_key": {"filename": "/certs/client.key"},
        }
    ]
    assert common["tls_params"]["tls_minimum_protocol_version"] == "TLSv1_3"
    assert_peer_validation(context, "DNS", "backend.example", ca_file)


@pytest.mark.parametrize(
    "service,context_options",
    [
        ("backend.example:8443", None),
        ("https://backend.example:8443", None),
        (
            "https://backend.example:8443",
            {"ca_secret": "unknown-ca", "alpn_protocols": "h2"},
        ),
        (
            "https://backend.example:8443",
            {"ca_secret": "unknown-ca", "redirect_cleartext_from": 8081},
        ),
        ("https://backend.example:8443", {"cacert_chain_file": ""}),
    ],
)
def test_missing_upstream_trust_keeps_protected_route_closed(monkeypatch, service, context_options):
    contexts = []
    if context_options is not None:
        # The default test handler otherwise supplies credentials for every Secret.
        monkeypatch.setattr(NullSecretHandler, "load_secret", lambda *args: None)
        contexts.append(resource("TLSContext", "private", **context_options))
    routes = route_clusters(
        *contexts,
        mapping("protected", service, tls="private"),
        mapping("other"),
        errors_ok=True,
    )
    protected = routes["/protected/"]
    assert protected["type"] == "STATIC"
    assert not protected["load_assignment"].get("endpoints")
    assert_peer_validation(tls_context(routes["/other/"]), "DNS", "backend.example", SYSTEM_CA)


def test_ca_secret_authenticates_server_without_client_certificate():
    routes = route_clusters(
        resource("TLSContext", "private", ca_secret="upstream-ca"),
        mapping("private", tls="private"),
    )
    common = tls_context(routes["/private/"])["common_tls_context"]
    filename = common["validation_context"]["trusted_ca"]["filename"]
    assert "/upstream-ca/" in filename
    assert "tls_certificates" not in common


def test_downstream_client_auth_has_no_backend_name_restriction():
    resources = compile_resources(
        resource(
            "Host",
            "public",
            hostname="gateway.example",
            tlsSecret={"name": "listener-cert"},
            tls={"ca_secret": "client-roots", "cert_required": True},
        ),
        mapping("secure"),
    )
    contexts = [
        chain["transport_socket"]["typed_config"]
        for listener in resources["listeners"]
        for chain in listener["filter_chains"]
        if "gateway.example" in chain.get("filter_chain_match", {}).get("server_names", [])
    ]
    assert contexts
    for context in contexts:
        assert context["require_client_certificate"]
        validation = context["common_tls_context"]["validation_context"]
        assert "/client-roots/" in validation["trusted_ca"]["filename"]
        assert "match_typed_subject_alt_names" not in validation


@pytest.mark.parametrize("valid", [True, False], ids=["certificate", "malformed-pem"])
def test_verify_named_context_loads_ca_file(tmp_path, valid):
    ca_file = tmp_path / "roots.pem"
    ca_file.write_text(TLSCerts["master.datawire.io"].pubcert if valid else "not a certificate")
    manifests = [
        resource("TLSContext", "private", cacert_chain_file=str(ca_file)),
        mapping("private", tls="private"),
    ]
    # The standard compiler fixture supplies a virtual file_checker. Use the
    # production IR file check here so an existing but unreadable PEM is exercised.
    aconf = Config()
    fetcher = ResourceFetcher(logger, aconf)
    fetcher.parse_yaml(
        default_listener_manifests() + yaml.safe_dump_all(manifests, explicit_start=True),
        k8s=True,
    )
    aconf.load_all(fetcher.sorted())
    ir = IR(aconf, secret_handler=NullSecretHandler(logger, None, None, "test"))
    resources = EnvoyConfig.generate(ir).as_dict()["static_resources"]
    cluster = clusters_by_prefix(resources)["/private/"]
    if valid:
        assert_peer_validation(tls_context(cluster), "DNS", "backend.example", str(ca_file))
    else:
        assert cluster["type"] == "STATIC"
        assert not cluster["load_assignment"].get("endpoints")


def test_invalid_module_setting_does_not_disable_verification():
    routes = route_clusters(
        resource("Module", "ambassador", config={"verify_upstream_tls": "false"}),
        mapping("secure"),
        errors_ok=True,
    )
    assert_peer_validation(tls_context(routes["/secure/"]), "DNS", "backend.example", SYSTEM_CA)


@pytest.mark.parametrize("invalid", ["*.example", "fe80::1%eth0", 8])
def test_invalid_peer_identity_keeps_protected_route_closed(invalid):
    routes = route_clusters(
        resource(
            "TLSContext",
            "invalid-peer",
            sni=invalid,
            cacert_chain_file="/private-ca.pem",
        ),
        mapping("protected", tls="invalid-peer"),
        errors_ok=True,
    )
    cluster = routes["/protected/"]
    assert cluster["type"] == "STATIC"
    assert not cluster["load_assignment"].get("endpoints")


def test_host_binding_does_not_add_client_identity_to_ca_only_context():
    resources = compile_resources(
        resource("TLSContext", "shared", cacert_chain_file="/certs/roots.pem"),
        resource(
            "Host",
            "public",
            hostname="gateway.example",
            tlsSecret={"name": "server-cert"},
            tlsContext={"name": "shared"},
        ),
        mapping("upstream", tls="shared"),
    )
    context = tls_context(clusters_by_prefix(resources)["/upstream/"])
    assert "tls_certificates" not in context["common_tls_context"]
    assert_peer_validation(context, "DNS", "backend.example", "/certs/roots.pem")


def test_rotating_only_the_root_updates_the_trusted_ca_filename(tmp_path):
    handler = NullSecretHandler(logger, None, str(tmp_path), "test")
    old_root = TLSCerts["master.datawire.io"].pubcert
    new_root = TLSCerts["localhost"].pubcert
    client = TLSCerts["localhost"]
    before = handler.cache_internal(
        "upstream", "default", client.pubcert, client.privkey, None, old_root
    )
    after = handler.cache_internal(
        "upstream", "default", client.pubcert, client.privkey, None, new_root
    )
    assert before.root_cert_path != after.root_cert_path
    assert Path(before.root_cert_path).read_text() == old_root
    assert Path(after.root_cert_path).read_text() == new_root
