import pytest

from tests.utils import econf_compile, econf_foreach_hcm, module_and_mapping_manifests


@pytest.mark.compilertest
def test_gzip_precedes_grpc_web_and_response_filters():
    yaml = module_and_mapping_manifests(
        [
            "enable_grpc_http11_bridge: true",
            "enable_grpc_web: true",
            "grpc_stats:",
            "  all_methods: true",
            "lua_scripts: |",
            "  function envoy_on_response(response_handle) end",
            "gzip:",
            "  content_type:",
            "    - application/grpc-web",
            "    - application/grpc-web+proto",
        ],
        [],
    )
    econf = econf_compile(yaml)

    def check(typed_config):
        names = [f["name"] for f in typed_config["http_filters"]]
        gzip_idx = names.index("envoy.filters.http.gzip")
        for downstream_filter in (
            "envoy.filters.http.grpc_http1_bridge",
            "envoy.filters.http.grpc_web",
            "envoy.filters.http.grpc_stats",
            "envoy.filters.http.lua",
        ):
            assert gzip_idx < names.index(downstream_filter), (
                f"expected envoy.filters.http.gzip before {downstream_filter} "
                f"(Envoy runs response filters in reverse), got {names}"
            )
        return True

    econf_foreach_hcm(econf, check)
