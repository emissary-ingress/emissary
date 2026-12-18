Moved `envoy.filters.http.gzip` ahead of protocol-translation and
response-transforming filters (`grpc_http1_bridge`, `grpc_web`, `grpc_stats`,
and `lua`) in Envoy's `http_filters` chain. Because Envoy executes response
filters in reverse order, gzip now runs last on the response path so responses
translated by `grpc_web` can be compressed when gRPC-Web MIME types are listed
in `gzip.content_type`.
