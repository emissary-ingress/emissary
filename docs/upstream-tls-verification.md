# Verifying an HTTPS upstream

When an HTTP `Mapping` originates TLS, Emissary authenticates the upstream
server before sending the HTTP request. For example, this route accepts
requests for `gateway.example.com` and verifies the certificate for
`api.example.net` using the CA bundle shipped in the Emissary image.

```yaml
apiVersion: getambassador.io/v3alpha1
kind: Mapping
metadata:
  name: api
spec:
  hostname: gateway.example.com
  prefix: /api/
  service: https://api.example.net
  host_rewrite: api.example.net
```

By default the expected identity comes from the configured service hostname,
including any namespace qualification Emissary adds. A DNS destination uses
that name for TLS SNI and DNS subject alternative name (SAN) verification.
An IP literal requires a matching IP SAN. Address resolution, the incoming
HTTP Host header and
HTTP host rewrites do not determine the certificate identity.

## Private CAs and service aliases

Set `tls` on the Mapping to the name of a `TLSContext` if the server uses a
private CA or the certificate covers a different name. For example, a
Mapping with `service: https://orders.default.svc.cluster.local` and
`tls: orders-upstream` can verify a certificate for `orders.example.net`
using this context.

```yaml
apiVersion: getambassador.io/v3alpha1
kind: TLSContext
metadata:
  name: orders-upstream
spec:
  ca_secret: orders-ca
  sni: orders.example.net
```

Use a unique TLSContext name across the namespaces watched by this Emissary
instance. Put the PEM-encoded CA certificate or CA bundle in the `tls.crt` key of
the `orders-ca` Secret. Emissary watches changes to the referenced Secret.
You can also use `cacert_chain_file` to reference a CA bundle mounted in the
gateway. Restart the gateway pods to load a replacement file at the same
path. The CA authenticates the server. Add a client certificate and
private key with `secret` only if the server also
requires Emissary to authenticate itself (mutual TLS).

## Upgrading existing routes

Inventory HTTP Mappings that use `https://` or select TLS through `tls`.
Check each server's issuing CA and SANs. In particular, a certificate for
a fully qualified Kubernetes service name may require an explicit `sni`
when the Mapping uses a short service name. Test your routes with the
new image before rolling it out to all gateway replicas.

Mappings with different TLS policies use separate upstream connection pools.
Generated cluster names can change on upgrade. Update tooling that refers
to these names directly.

A TLS verification failure causes the gateway to reject the request,
typically with HTTP 503. Check the backend's certificate chain, the
expected name and the CA configured on the TLSContext. A missing named
TLSContext also makes the affected upstream unavailable.

If you need to keep existing routes working while you migrate their
certificates, set the following option on your existing Ambassador Module
**before upgrading** the gateway. It restores legacy verification behavior
across the instance's HTTP Mappings. Existing CA settings still apply.
Enable verification again after configuring the upstream certificates and
trust bundles.

```yaml
apiVersion: getambassador.io/v3alpha1
kind: Module
metadata:
  name: ambassador
spec:
  config:
    verify_upstream_tls: false
```
