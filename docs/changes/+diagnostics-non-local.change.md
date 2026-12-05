**Breaking change**: `diagnostics.allow_non_local` now defaults to
`false` in the Helm chart, instead of `true`. When set to `true`, this
allows access to the diagnostics UI on port 8877 from anywhere in the
cluster even if diagnostics are disabled; changing the default to `true`
improves security and affects only users relying on access from inside
the cluster while diagnostics were disabled. `--set
module.diagnostics.allow_non_local=true` to restore the old behavior if
needed.
