import pytest

from tests.utils import compile_with_cachecheck, default_listener_manifests


def _yaml(per_try_timeout: str, where: str) -> str:
    module_config = "{}"
    mapping_retry = ""

    if where == "module":
        module_config = f"""
    retry_policy:
      retry_on: "5xx"
      per_try_timeout: "{per_try_timeout}"
"""
    else:
        mapping_retry = f"""
  retry_policy:
    retry_on: "5xx"
    per_try_timeout: "{per_try_timeout}"
"""

    return (
        default_listener_manifests()
        + f"""
---
apiVersion: getambassador.io/v3alpha1
kind: Module
metadata:
  name: ambassador
  namespace: default
spec:
  config: {module_config}
---
apiVersion: getambassador.io/v3alpha1
kind: Mapping
metadata:
  name: httpbin
  namespace: default
spec:
  hostname: "*"
  prefix: /httpbin/
  service: httpbin
{mapping_retry}
"""
    )


def _errors_string(result) -> str:
    ir = result["ir"]
    return " ".join(str(e) for errors in ir.aconf.errors.values() for e in errors)


def _route_retry_policies(result) -> list:
    """Collect every route.retry_policy in the generated Envoy config."""
    policies = []

    def walk(obj):
        if isinstance(obj, dict):
            route = obj.get("route")

            if isinstance(route, dict) and ("retry_policy" in route):
                policies.append(route["retry_policy"])

            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    walk(result["xds"].as_dict())
    return policies


@pytest.mark.compilertest
@pytest.mark.parametrize("where", ["mapping", "module"])
@pytest.mark.parametrize("value", ["5s", "0.5s", "0.025s", "10s"])
def test_valid_per_try_timeout(where, value):
    result = compile_with_cachecheck(_yaml(value, where))

    policies = _route_retry_policies(result)
    assert policies, "expected at least one route with a retry_policy"

    for policy in policies:
        assert policy["per_try_timeout"] == value


@pytest.mark.compilertest
@pytest.mark.parametrize("where", ["mapping", "module"])
@pytest.mark.parametrize("value", ["5000", "5", "5ms", "1m", "-1s", "abc", "0.0000000001s"])
def test_invalid_per_try_timeout(where, value):
    """
    Envoy only accepts protobuf JSON durations (e.g. "5s") for per_try_timeout. Anything
    else used to be passed straight through, and Envoy then rejected the whole
    configuration (#5048).
    """
    result = compile_with_cachecheck(_yaml(value, where), errors_ok=True)

    all_errors = _errors_string(result)
    assert "per_try_timeout" in all_errors, f"expected error not found; errors: {all_errors!r}"

    for policy in _route_retry_policies(result):
        assert policy.get("per_try_timeout") != value
