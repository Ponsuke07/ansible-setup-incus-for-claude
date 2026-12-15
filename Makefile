# ------------------------------------------------------------------------------
# Makefile for testing the Ansible playbook inside a VM of the sandbox
#
# Run it in work-vm (make <target...>). make integration-vm needs no sudo.
#
# Checks without Incus:
#   make help         : list the targets
#   make build        : lint + syntax
#   make lint         : yamllint + ansible-lint + templates
#   make templates    : Jinja2 syntax check of roles/*/templates/*.j2
#   make syntax       : ansible-playbook --syntax-check
#   make test-tix     : offline tests (python3 and git only; no network, no sudo): the ticket
#                       runners against fakes of Forgejo, Incus and Claude, the mirror, the
#                       relay, and the setup script of the tickets Forgejo
#
# Integration test, in disposable build VMs:
#   make integration-vm : one build VM per Ubuntu release in IT_VM_RELEASES (default:
#                       24.04 26.04; make -j2 runs them side by side). tests/integration_vm.sh
#                       creates the VM, runs make integration in it, copies the logs and
#                       deletes the VM
#   make integration-upgrade-vm : the same, but upgrading from the latest tag
#                       (IT_UPGRADE_FROM) to the working tree
#   make integration  : (only inside such a build VM) with Molecule (molecule/): prepare the
#                       VM (Incus), build one environment with the playbook (two with
#                       IT_ENVS=2), and check idempotence and isolation (tests/check_sandbox.sh)
#   make integration-status   : (inside the build VM) show the state of the test environment
#   make integration-teardown : (inside the build VM) delete the test environment
#   make clean        : delete the work directory (/var/tmp/ansible-test)
#
# Notes:
#   - Accesses external networks such as pip, Ansible Galaxy, apt, and the Incus image
#     server: these domains must be in the allowlist of the outer environment (see README.md).
#   - The integration test changes the settings of the machine it runs on (Incus, tinyproxy,
#     sshd, firewall, etc.), so make integration runs only in a build VM made for it
#     (marker /etc/claude-sandbox-integration-vm, set by tests/integration_vm.sh), never in
#     work-vm or on the host.
#   - The root steps need the environment kept with "sudo -E". On Ubuntu 26.04, sudo is
#     sudo-rs, which ignores -E: run with SUDO="sudo.ws -n" (the classic sudo;
#     tests/integration_vm.sh does this by itself).
#   - The integration test overrides the Incus project, storage pool, and workspace with
#     dedicated values in tests/integration_vars.yml (production values in group_vars/all.yml
#     are not used). molecule/*/molecule.yml selects the variable files of each scenario.
#   - To avoid leaving root-owned files in /workspace, the source is copied to
#     $(WORK_DIR) and the work is done there.
# ------------------------------------------------------------------------------

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
# Debian / Ubuntu bash reads /etc/bash.bashrc when SSH_CLIENT is set (make run over SSH),
# which fails under "set -u"; hide the SSH variables from recipe shells
unexport SSH_CLIENT SSH2_CLIENT
.DEFAULT_GOAL := build

WORK_DIR    ?= /var/tmp/ansible-test
SRC_DIR     := $(WORK_DIR)/src
VENV        := $(WORK_DIR)/venv
COLLECTIONS := $(WORK_DIR)/collections
LOG_DIR     := $(WORK_DIR)/logs
STAMP_APT   := $(WORK_DIR)/.stamp-apt
STAMP_PIP   := $(WORK_DIR)/.stamp-pip
STAMP_COLL  := $(WORK_DIR)/.stamp-collections

# Python package versions (latest if empty)
ANSIBLE_CORE_SPEC ?= ansible-core
ANSIBLE_LINT_SPEC ?= ansible-lint
YAMLLINT_SPEC     ?= yamllint
MOLECULE_SPEC     ?= molecule

# Extra variables for the integration test (values that do not overlap with the outer networks)
IT_VARS_FILE := tests/integration_vars.yml
# Incus project and storage pool names dedicated to the integration test (read from IT_VARS_FILE)
IT_PROJECT := $(shell sed -n 's/^claude_incus_sandbox_incus_project: *"\(.*\)"/\1/p' $(IT_VARS_FILE))
IT_STORAGE_POOL := $(shell sed -n 's/^claude_incus_sandbox_storage_pool: *"\(.*\)"/\1/p' $(IT_VARS_FILE))
# The upstream proxy is inherited from the proxy variables of the VM
IT_UPSTREAM_PROXY ?= $(or $(HTTPS_PROXY),$(https_proxy))
IT_CUSTOM_CA      ?= $(wildcard /usr/local/share/ca-certificates/custom-proxy-ca.crt)
IT_EXTRA_ARGS := -e @$(IT_VARS_FILE) -e claude_incus_sandbox_upstream_proxy=$(IT_UPSTREAM_PROXY)
ifneq ($(IT_CUSTOM_CA),)
IT_EXTRA_ARGS += -e claude_incus_sandbox_custom_ca_cert_src=$(IT_CUSTOM_CA)
endif
# Forgejo of the tickets in environment 1 (IT_TICKETS=1, scenario molecule/tickets)
IT_TICKETS_VARS_FILE := tests/integration_tickets.yml
# Second environment on the same host (overrides the environment-specific values)
IT2_VARS_FILE := tests/integration_env2.yml
IT2_PROJECT := $(shell sed -n 's/^claude_incus_sandbox_incus_project: *"\(.*\)"/\1/p' $(IT2_VARS_FILE))
IT2_EXTRA_ARGS := $(IT_EXTRA_ARGS) -e @$(IT2_VARS_FILE)

# Run a Molecule step of the integration test as root:
#   $(call it_molecule,<step>,<scenario>,<log name>)
# molecule/shared/converge.yml reads the upstream proxy and CA from these variables
it_molecule = cd $(SRC_DIR) && $(ROOT) "IT_UPSTREAM_PROXY=$(IT_UPSTREAM_PROXY)" "IT_CUSTOM_CA=$(IT_CUSTOM_CA)" \
	molecule $(1) -s $(2) 2>&1 | tee $(LOG_DIR)/$(3).log

export PATH := $(VENV)/bin:$(PATH)
export ANSIBLE_HOME := $(WORK_DIR)/ansible-home
export ANSIBLE_COLLECTIONS_PATH := $(COLLECTIONS)
export ANSIBLE_FORCE_COLOR := 0
export ANSIBLE_NOCOLOR := 1
export ANSIBLE_RETRY_FILES_ENABLED := 0
# Show the duration of each task, and the slowest tasks after PLAY RECAP
export ANSIBLE_CALLBACKS_ENABLED := ansible.posix.profile_tasks
export PROFILE_TASKS_TASK_OUTPUT_LIMIT := 30
export PY_COLORS := 0
# Let pip / requests use the corporate CA if it is in the OS certificate store
export PIP_CERT := /etc/ssl/certs/ca-certificates.crt
export REQUESTS_CA_BUNDLE := /etc/ssl/certs/ca-certificates.crt
export DEBIAN_FRONTEND := noninteractive

# Run a command as root, keeping the environment above (proxy, venv PATH, etc.).
# Root uses its own HOME, ANSIBLE_HOME and cache (Molecule's state): no root-owned files end
# up in the user's, and the incus command does not read the user's client configuration,
# whose current project is the user's restricted one (incus-user).
SUDO ?= sudo -n
ROOT  = $(SUDO) -E env "PATH=$(PATH)" "HOME=/root" "ANSIBLE_HOME=$(WORK_DIR)/ansible-home-root" \
	"XDG_CACHE_HOME=$(WORK_DIR)/cache-root"

.PHONY: help build deps sync lint yamllint ansible-lint templates syntax \
        integration integration-vm integration-upgrade-vm integration-status integration-teardown \
        ensure-work-vm ensure-integration-vm clean

help:
	@echo "Targets:"
	@echo "  help                  show this list"
	@echo "  build                 lint + syntax"
	@echo "  lint                  yamllint + ansible-lint + templates"
	@echo "  templates             Jinja2 syntax check of roles/*/templates/*.j2"
	@echo "  syntax                ansible-playbook --syntax-check"
	@echo "  test-tix              offline tests: ticket runners, mirror, relay, Forgejo setup (no network, no sudo)"
	@echo "  integration-vm        run the integration test in a disposable build VM per release ($(IT_VM_RELEASES))"
	@echo "  integration-upgrade-vm  test the upgrade from the latest tag (IT_UPGRADE_FROM) to the working tree"
	@echo "  integration           (in that build VM) build one environment (IT_ENVS=2: two), check idempotency and isolation"
	@echo "  integration-status    show the state of the integration test environment (for debugging)"
	@echo "  integration-teardown  delete the integration test environment"
	@echo "  clean                 delete the work directory $(WORK_DIR)"

build: lint syntax
	@echo "=== make build: all targets passed (lint syntax) ==="

# ---- Tests of the ticket runner (offline) -------------------------------------
TIX_TEST_TMP ?= $(WORK_DIR)/tix-test
export TIX_TEST_TMP

.PHONY: test-tix
test-tix:
	python3 tests/tix/test_e2e.py
	python3 tests/tix/test_mirror.py
	python3 -I tests/test_forgejo_setup.py
	python3 tests/tix/test_host_runner.py
	python3 tests/tix/test_relay.py

# ---- Dependencies -------------------------------------------------------------

$(STAMP_APT):
	mkdir -p $(WORK_DIR)
	$(ROOT) apt-get update
	$(ROOT) apt-get install -y --no-install-recommends python3-venv python3-pip rsync git
	touch $@

$(STAMP_PIP): $(STAMP_APT)
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install --upgrade $(ANSIBLE_CORE_SPEC) $(ANSIBLE_LINT_SPEC) $(YAMLLINT_SPEC) \
	  $(MOLECULE_SPEC)
	touch $@

$(STAMP_COLL): $(STAMP_PIP) requirements.yml
	ansible-galaxy collection install --upgrade -r requirements.yml -p $(COLLECTIONS)
	touch $@

deps: $(STAMP_COLL)
	@ansible --version | head -n 1
	@ansible-lint --version | head -n 1
	@yamllint --version
	@molecule --version | head -n 1

# Copy the source to the work directory before testing so that no root-owned
# files (.ansible cache etc.) are created in /workspace. group_vars/ (the production values
# of the environment) is left out: the integration test uses tests/integration_vars.yml only.
sync: deps
	mkdir -p $(SRC_DIR) $(LOG_DIR)
	rsync -a --delete --delete-excluded \
	  --include='.ansible-lint' --include='.yamllint' \
	  --exclude='.*' --exclude='/group_vars/' \
	  ./ $(SRC_DIR)/

# ---- Static checks ------------------------------------------------------------

lint: yamllint ansible-lint templates

yamllint: sync
	@echo "=== yamllint ==="
	cd $(SRC_DIR) && yamllint --strict .

ansible-lint: sync
	@echo "=== ansible-lint ==="
	cd $(SRC_DIR) && ansible-lint --offline site.yml

# ansible-lint / --syntax-check do not inspect template files, so parse them separately
templates: sync
	@echo "=== Jinja2 template syntax check ==="
	cd $(SRC_DIR) && python3 tests/check_templates.py
	@echo "=== Templates of the tickets (claude_tickets) rendered with Ansible's filters ==="
	cd $(SRC_DIR) && python3 tests/check_tickets_templates.py

syntax: sync
	@echo "=== ansible-playbook --syntax-check ==="
	cd $(SRC_DIR) && ansible-playbook -i inventory.yml site.yml --syntax-check

# Offline tests: the initial setup script of Forgejo against a fake of its API
# ---- Integration test (actually runs the playbook inside a build VM) ----

# Marker deployed by the playbook only into work-vm
WORK_VM_MARKER := /etc/claude-sandbox-work-vm
# Marker set by tests/integration_vm.sh only in the build VM of the integration test
IT_VM_MARKER := /etc/claude-sandbox-integration-vm

# Ubuntu releases of the build VMs of make integration-vm
IT_VM_RELEASES ?= 24.04 26.04

ensure-work-vm:
	@[ -e "$(WORK_VM_MARKER)" ] || { \
	echo "ERROR: this target can only run inside work-vm." >&2; exit 1; }

# The integration test changes the settings of the machine it runs on: only in its build VM
ensure-integration-vm:
	@[ -e "$(IT_VM_MARKER)" ] || { \
	echo "ERROR: this target can only run inside the build VM of the integration test." >&2; \
	echo "       It changes the settings of the machine it runs on (tinyproxy, sshd, firewall, etc.)." >&2; \
	echo "       Run \"make integration-vm\" in work-vm instead." >&2; exit 1; }

# One disposable build VM per release (make -j2 integration-vm runs them side by side).
# IT_VM_SAVE_BASE=1 keeps the VM of a passed run as the base VM; IT_VM_FROM_BASE=1 starts
# from a copy of it (see tests/integration_vm.sh). Both are passed on in the environment.
integration-vm: $(addprefix integration-vm-,$(IT_VM_RELEASES))

integration-vm-%: ensure-work-vm
	tests/integration_vm.sh $* IT_ENVS=$(IT_ENVS)

# The upgrade from a released version (default: the latest tag) to the working tree, per
# release: a full run of IT_UPGRADE_FROM kept as a base VM, then a run of the working tree
# from a copy of it. Run it before tagging a release (see CHANGELOG.md). The base VM is
# deleted afterwards. Extra make arguments for both runs: IT_UPGRADE_ARGS.
IT_UPGRADE_FROM ?= $(shell git describe --tags --abbrev=0 2>/dev/null)
IT_UPGRADE_ARGS ?=
integration-upgrade-vm: $(addprefix integration-upgrade-vm-,$(IT_VM_RELEASES))

integration-upgrade-vm-%: ensure-work-vm
	@[ -n "$(IT_UPGRADE_FROM)" ] || { echo "ERROR: no tag to upgrade from; set IT_UPGRADE_FROM" >&2; exit 1; }
	@echo "=== Upgrade test on $*: $(IT_UPGRADE_FROM) -> working tree ==="
	IT_VM_NAME=build-ansible-it-upg-$(subst .,,$*) IT_VM_BASE=build-ansible-it-upgbase-$(subst .,,$*) \
	  IT_VM_SAVE_BASE=1 IT_VM_SRC_REF=$(IT_UPGRADE_FROM) \
	  IT_VM_LOG_DIR=/var/tmp/ansible-test/vm-logs/upgrade-$*-from \
	  tests/integration_vm.sh $* $(IT_UPGRADE_ARGS)
	IT_VM_NAME=build-ansible-it-upg-$(subst .,,$*) IT_VM_BASE=build-ansible-it-upgbase-$(subst .,,$*) \
	  IT_VM_FROM_BASE=1 IT_VM_LOG_DIR=/var/tmp/ansible-test/vm-logs/upgrade-$*-to \
	  tests/integration_vm.sh $* $(IT_UPGRADE_ARGS); \
	  rc=$$?; incus delete --force build-ansible-it-upgbase-$(subst .,,$*); exit $$rc

# Build environment 1 and verify that the second run is idempotent.
# With IT_ENVS=2, also build environment 2 on the same host and verify that each run is
# idempotent and that building the second environment does not change the first one.
# The default is 1 (one nested work-vm) to keep the test light.
IT_ENVS ?= 1
# IT_TICKETS=1 also builds the Forgejo of the tickets in environment 1 (claude_tickets_forgejo_mode
# host; scenario molecule/tickets, variables tests/integration_tickets.yml: set the version and
# sha256 of the Forgejo binary there first) and checks it (tests/check_tickets.sh)
IT_TICKETS ?= 0
# IT_TICKETS_SERVER=1 also installs the Forgejo of the tickets on a server (claude_tickets_forgejo_mode
# server; scenario molecule/tickets_server: a container of the build VM plays the server,
# variables tests/integration_tickets_server.yml on top of tests/integration_tickets.yml) and
# checks it (tests/check_tickets_server.sh). After IT_TICKETS=1 when both are set.
IT_TICKETS_SERVER ?= 0
# IT_TICKETS_HOST=1 also sets up the ticket runner on the host in environment 1
# (claude_tickets_runner host; scenario molecule/tickets_host, variables
# tests/integration_tickets_host.yml on top of tests/integration_vars.yml: the Forgejo there
# does not exist and no token is given) and checks it (tests/check_tickets_host.sh: Incus
# project, bridge, ACL, template VM, a VM driven with the restricted certificate of the
# runner). Before IT_TICKETS=1 when both are set, which moves the runner back to work-vm.
IT_TICKETS_HOST ?= 0

# Molecule scenarios: default (environment 1) and env2 (environment 2). prepare
# (molecule/shared/prepare.yml: Incus, storage pool, dummy skill) runs on every run.
integration: ensure-integration-vm syntax
	@case "$(IT_ENVS)" in 1|2) ;; *) echo "ERROR: IT_ENVS must be 1 or 2" >&2; exit 1 ;; esac
	@echo "=== Integration test: prepare ($$(date +%T)) ==="
	$(call it_molecule,prepare --force,default,integration-prepare)
	@echo "=== Integration test: converge (environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,converge,default,integration-converge)
ifeq ($(IT_ENVS),2)
	@echo "=== Integration test: converge (environment 2: $(IT2_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,converge,env2,integration-env2-converge)
endif
	@echo "=== Integration test: idempotence (environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,idempotence,default,integration-idempotence)
ifeq ($(IT_ENVS),2)
	@echo "=== Integration test: idempotence (environment 2: $(IT2_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,idempotence,env2,integration-env2-idempotence)
endif
	@echo "=== Integration test: isolation checks (environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,verify,default,integration-verify)
ifeq ($(IT_TICKETS_HOST),1)
	@echo "=== Integration test: ticket runner on the host (environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,converge,tickets_host,integration-tickets-host-converge)
	$(call it_molecule,idempotence,tickets_host,integration-tickets-host-idempotence)
	$(call it_molecule,verify,tickets_host,integration-tickets-host-verify)
endif
ifeq ($(IT_TICKETS),1)
	@echo "=== Integration test: Forgejo of the tickets (environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,converge,tickets,integration-tickets-converge)
	$(call it_molecule,idempotence,tickets,integration-tickets-idempotence)
	$(call it_molecule,verify,tickets,integration-tickets-verify)
endif
ifeq ($(IT_TICKETS_SERVER),1)
	@echo "=== Integration test: Forgejo of the tickets on a server (environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_molecule,converge,tickets_server,integration-tickets-server-converge)
	$(call it_molecule,idempotence,tickets_server,integration-tickets-server-idempotence)
	$(call it_molecule,verify,tickets_server,integration-tickets-server-verify)
endif

# Show the state of the integration test environment (for debugging; changes nothing)
integration-status:
	@echo "=== Integration status ==="
	@echo "--- running ansible-playbook / make processes"
	-@pgrep -af 'ansible-playbook|make' || echo "(none)"
	-$(SUDO) incus --project $(IT_PROJECT) list
	-$(SUDO) incus --project $(IT2_PROJECT) list
	-$(SUDO) systemctl --no-pager status 'claude-sandbox-*' 2>&1 | head -n 40
	-$(SUDO) incus --project $(IT_PROJECT) exec work-vm -- su - dev -c 'command -v claude; claude --version; incus list' 2>&1

integration-teardown: ensure-integration-vm sync
	@echo "=== Integration teardown (environment 2: $(IT2_PROJECT)) ==="
	cd $(SRC_DIR) && $(ROOT) ansible-playbook -i inventory.yml site.yml $(IT2_EXTRA_ARGS) \
	  --tags teardown -e claude_incus_sandbox_state=absent
	@echo "=== Integration teardown (environment 1: $(IT_PROJECT)) ==="
	cd $(SRC_DIR) && $(ROOT) ansible-playbook -i inventory.yml site.yml $(IT_EXTRA_ARGS) -e @$(IT_TICKETS_VARS_FILE) \
	  --tags teardown -e claude_incus_sandbox_state=absent

clean:
	$(SUDO) rm -rf $(WORK_DIR)
