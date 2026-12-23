import json
import logging

import pytest

from ambassador import IR, Config, EnvoyConfig
from ambassador.fetch import ResourceFetcher
from ambassador.utils import NullSecretHandler, dump_json, parse_json

logger = logging.getLogger("ambassador")


def test_dump_compact():
    obj = {"b": [1, 2.5, True, None], "a": {"name": "équipe ☃"}}

    assert dump_json(obj) == '{"b":[1,2.5,true,null],"a":{"name":"équipe ☃"}}'


def test_dump_pretty():
    obj = {"b": [1, {}], "a": "équipe ☃"}

    assert (
        dump_json(obj, pretty=True)
        == """{
  "a": "équipe ☃",
  "b": [
    1,
    {}
  ]
}"""
    )


@pytest.mark.parametrize("pretty", [False, True])
def test_dump_mixed_key_types(pretty):
    obj = {"b": 1, 404: 2, True: 3, None: 4, 1.5: 5}
    expected = {"b": 1, "404": 2, "true": 3, "null": 4, "1.5": 5}

    dumped = json.loads(dump_json(obj, pretty=pretty))

    assert dumped == expected
    assert list(dumped) == (sorted(expected) if pretty else list(expected))


@pytest.mark.parametrize("pretty", [False, True])
def test_dump_non_finite_floats_as_null(pretty):
    obj = {"a": [float("nan"), float("inf"), float("-inf"), 1.5], "é": "NaN"}

    dumped = dump_json(obj, pretty=pretty)

    assert "é" in dumped
    assert json.loads(dumped) == {"a": [None, None, None, 1.5], "é": "NaN"}


@pytest.mark.parametrize("pretty", [False, True])
def test_dump_rejects_unsupported_types(pretty):
    with pytest.raises(TypeError):
        dump_json({"a": object()}, pretty=pretty)


def test_parse():
    assert parse_json('{"a": [1, "équipe", "\\u2603", null]}') == {"a": [1, "équipe", "☃", None]}


@pytest.mark.parametrize("text", ["", "{", '{"a": 1,}', "not json"])
def test_parse_watt_reports_invalid_json(text):
    aconf = Config()

    ResourceFetcher(logger, aconf).parse_watt(text)

    assert "could not parse WATT" in str(aconf.errors)


def test_filesystem_config_with_yaml_native_types(tmp_path):
    """
    YAML files on disk reach the generated configuration without passing through
    the Kubernetes API, so their keys and values can be any type YAML supports.
    """
    (tmp_path / "config.yaml").write_text("""
---
apiVersion: getambassador.io/v3alpha1
kind: Listener
metadata:
  name: listener
  namespace: default
spec:
  port: 8080
  protocol: HTTP
  securityModel: XFP
  hostBinding:
    namespace:
      from: ALL
---
apiVersion: getambassador.io/v3alpha1
kind: Mapping
metadata:
  name: mapping
  namespace: default
  labels:
    version: 2026-01-02T03:04:05Z
    404: numeric
spec:
  hostname: "*"
  prefix: /test/
  service: test
  add_request_headers:
    x-date: 2026-01-02
    404: numeric
""")

    aconf = Config()
    fetcher = ResourceFetcher(logger, aconf)
    fetcher.load_from_filesystem(str(tmp_path), k8s=True)
    aconf.load_all(fetcher.sorted())
    ir = IR(
        aconf,
        file_checker=lambda path: True,
        secret_handler=NullSecretHandler(logger, None, None, "0"),
    )
    _, ads_config, _ = EnvoyConfig.generate(ir).split_config()

    mapping = json.loads(aconf.as_json())["mappings"]["mapping"]
    assert mapping["metadata_labels"]["version"] == "2026-01-02T03:04:05+00:00"
    assert mapping["add_request_headers"] == {"x-date": "2026-01-02", "404": "numeric"}

    assert json.loads(ir.as_json())
    assert '{"key":"x-date","value":"2026-01-02"}' in dump_json(ads_config)
