Emissary now uses the Python standard library to read and write JSON, and
no longer ships the third-party `orjson` package, which is affected by
CVE-2026-111182, CVE-2026-111186, CVE-2026-111189, and CVE-2026-120506
and has no fixed release.
