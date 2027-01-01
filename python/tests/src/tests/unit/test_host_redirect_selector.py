from tests.utils import econf_compile, econf_foreach_hcm


def test_host_redirect_honors_mapping_selector():
    config = econf_compile(
        """
apiVersion: getambassador.io/v3alpha1
kind: Listener
metadata:
  name: http
  namespace: default
spec:
  port: 8080
  protocol: HTTP
  securityModel: INSECURE
  hostBinding:
    namespace:
      from: ALL
---
apiVersion: getambassador.io/v3alpha1
kind: Host
metadata:
  name: frontend
  namespace: default
spec:
  hostname: frontend.example.com
  mappingSelector:
    matchLabels:
      type: frontend
  requestPolicy:
    insecure:
      action: Route
---
apiVersion: getambassador.io/v3alpha1
kind: Host
metadata:
  name: api
  namespace: default
spec:
  hostname: api.example.com
  mappingSelector:
    matchLabels:
      type: api
  requestPolicy:
    insecure:
      action: Route
---
apiVersion: getambassador.io/v3alpha1
kind: Host
metadata:
  name: unfiltered
  namespace: default
spec:
  hostname: unfiltered.example.com
  requestPolicy:
    insecure:
      action: Route
---
apiVersion: getambassador.io/v3alpha1
kind: Mapping
metadata:
  name: frontend-redirect
  namespace: default
  labels:
    type: frontend
spec:
  hostname: "*"
  prefix: /redirect/test
  service: target.example.com
  host_redirect: true
  prefix_redirect: /new
"""
    )

    redirects = {}

    def collect_redirects(hcm):
        for host in hcm["route_config"]["virtual_hosts"]:
            for route in host["routes"]:
                if route["match"].get("prefix") == "/redirect/test":
                    for domain in host["domains"]:
                        redirects[domain] = route["redirect"]

    econf_foreach_hcm(config, collect_redirects, chain_count=1)

    expected_redirect = {
        "host_redirect": "target.example.com",
        "prefix_rewrite": "/new",
    }
    assert redirects == {
        "frontend.example.com": expected_redirect,
        "unfiltered.example.com": expected_redirect,
    }
