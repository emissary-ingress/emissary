**Breaking change**: The snapshot server on port 8005 is now disabled by
default to improve security. No users should be affected; this was
originally present for Ambassador Labs tooling. If necessary, you can set
`AMBASSADOR_DISABLE_SNAPSHOT_SERVER=false` in Emissary's environment to
reenable it.
