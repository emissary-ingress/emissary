IMAGE_REPO ?= ghcr.io/emissary-ingress/emissary
CHART_DIR ?= $(OSS_HOME)/charts
BUILD_CHART ?= $(OSS_HOME)/tools/src/build-chart

# Strip leading 'v' from VERSION for Helm charts
CHART_VERSION = $(patsubst v%,%,$(VERSION))

CRDS_CHART = $(CHART_DIR)/emissary-crds-chart-$(CHART_VERSION).tgz
EMISSARY_CHART = $(CHART_DIR)/emissary-ingress-$(CHART_VERSION).tgz

charts: emissary-crds-chart emissary-ingress

# These are just aliases
emissary-crds-chart: $(CRDS_CHART)
emissary-ingress: $(EMISSARY_CHART)

version-check:
	@if [ -z "$(VERSION)" ]; then \
		echo "VERSION must be set (e.g. VERSION=v1.0.0-alpha.3)" >&2 ;\
		exit 1; \
	fi
.PHONY: version-check

# These are the CRDs that we want to package into Helm templates. Perhaps, later,
# this should be auto-generated -- but not now, when we want to be sure we have
# control over exactly what goes in.
CRD_FILES= \
	authservices.yaml \
	consulresolvers.yaml \
	devportals.yaml \
	hosts.yaml \
	kubernetesendpointresolvers.yaml \
	kubernetesserviceresolvers.yaml \
	listeners.yaml \
	logservices.yaml \
	mappings.yaml \
	modules.yaml \
	ratelimitservices.yaml \
	tcpmappings.yaml \
	tlscontexts.yaml \
	tracingservices.yaml

helmify-crds: $(OSS_HOME)/.venv $(OSS_HOME)/_generate.tmp/crds
	rm -f $(patsubst %,$(CHART_DIR)/emissary-crds/templates/%,$(CRD_FILES))
	uv run python $(CHART_DIR)/helmify-crds.py \
		--output $(CHART_DIR)/emissary-crds/templates \
		$(patsubst %,$(OSS_HOME)/_generate.tmp/crds/getambassador.io_%,$(CRD_FILES))

$(CRDS_CHART): version-check $(CHART_DIR)/emissary-crds helmify-crds
	( cd $(CHART_DIR) && bash $(BUILD_CHART) emissary-crds $(CHART_VERSION) $(IMAGE_REPO) $(CHART_DIR) )
	ls -l $(CRDS_CHART)

$(EMISSARY_CHART): version-check $(CHART_DIR)/emissary-ingress
	( cd $(CHART_DIR) && bash $(BUILD_CHART) emissary-ingress $(CHART_VERSION) $(IMAGE_REPO) $(CHART_DIR) )
	ls -l $(EMISSARY_CHART)

clean:
	rm -rf $(CHART_DIR)/*.tgz
