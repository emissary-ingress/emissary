
########################################################################
# Manual commands
# These are the commands that are currently run manually in the normal
# release process
########################################################################

# `make release/changelog-update CHANGELOG_VERSION=X.Y.Z[-rc.N]` is meant
# to be run by the human maintainer when preparing a release branch for
# tagging. It rebuilds the CHANGELOG.md section for that version from the
# snippets in `docs/changes/`, replacing any earlier RC (or GA) sections for
# the same X.Y.Z. It never deletes snippets, so it can be re-run freely.
release/changelog-update: $(OSS_HOME)/.venv
	uv run --dev -- python $(OSS_HOME)/releng/changelog-update "$(CHANGELOG_VERSION)"
.PHONY: release/changelog-update

# `make release/changelog-consume` is run by the human maintainer *after*
# tagging a GA or patch release (and again on `main`). It deletes the
# snippets that have been released, as identified by the non-RC release
# tags, so they don't appear in the next release's notes.
release/changelog-consume:
	$(OSS_HOME)/releng/changelog-consume
.PHONY: release/changelog-consume
