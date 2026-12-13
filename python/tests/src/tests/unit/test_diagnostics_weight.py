from types import SimpleNamespace

import pytest

from ambassador.diagnostics import Diagnostics, EnvoyStats
from tests.utils import compile_with_cachecheck

# Regression test for https://github.com/emissary-ingress/emissary/issues/5811:
# a Mapping with an explicit `weight: 0` was shown in the diagnostics route
# table with a weight of 100, because a weight of 0 was treated as "missing"
# and replaced with the default.

MAPPINGS = """
---
apiVersion: getambassador.io/v3alpha1
kind: Mapping
metadata:
  name: weight-primary
  namespace: default
spec:
  hostname: "*"
  prefix: /weight/
  service: weight-primary
---
apiVersion: getambassador.io/v3alpha1
kind: Mapping
metadata:
  name: weight-canary
  namespace: default
spec:
  hostname: "*"
  prefix: /weight/
  service: weight-canary
  weight: {canary_weight}
"""


def _route_weights(canary_weight: int) -> dict:
    r = compile_with_cachecheck(MAPPINGS.format(canary_weight=canary_weight))

    diag = Diagnostics(r["ir"], r["xds"])
    request = SimpleNamespace(headers={})
    overview = diag.overview(request, EnvoyStats())

    routes = [route for route in overview["route_info"] if route["prefix"] == "/weight/"]
    assert len(routes) == 1

    return {cluster["service"]: cluster["weight"] for cluster in routes[0]["clusters"]}


@pytest.mark.compilertest
def test_diagnostics_zero_weight():
    assert _route_weights(0)["weight-canary"] == 0


@pytest.mark.compilertest
def test_diagnostics_nonzero_weight():
    assert _route_weights(30)["weight-canary"] == 30
