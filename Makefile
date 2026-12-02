# ------------------------------------------------------------------------------
# Makefile for testing the Ansible playbook inside a VM of the sandbox
#
# Run it in work-vm (make <target...>; the steps that need root use sudo, which Claude Code
# asks the user to approve), or, in the former layout, from claude-dev through
# `ssh builder ansible-setup-incus-for-claude <target...>` on build-vm (only the targets
# listed in .builder-targets, with claude_incus_sandbox_build_sudo: true).
#
#   make help         : list targets
#   make build        : lint + syntax check
#   make lint         : yamllint + ansible-lint + template syntax check
#   make syntax       : ansible-playbook --syntax-check
#   make integration  : install Incus in the VM, build one environment with the playbook
#                       (two with IT_ENVS=2), run again, verify idempotency (changed=0)
#                       and check the isolation (tests/check_sandbox.sh)
#   make integration-teardown : delete the integration test environment with teardown
#   make restore-baseline     : [run on the host] restore work-vm to the clean-baseline snapshot
#   make clean        : delete the work directory (/var/tmp/ansible-test)
#
# Choose the targets to run by passing them to ssh builder:
#   ssh builder ansible-setup-incus-for-claude lint integration
#     -> make lint integration (as builder)
#
# Notes:
#   - Accesses external networks such as pip, Ansible Galaxy, apt, and the Incus image
#     server: these domains must be in the allowlist of the outer environment (see README.md).
#   - The integration test changes the state of the VM itself (Incus, tinyproxy, sshd,
#     firewall, etc.). Afterwards, run make restore-baseline on the host to revert it.
#   - Integration test targets can only run inside a VM of the sandbox (work-vm, or build-vm
#     of the former layout). The integration test changes the settings of the machine it
#     runs on, so never run it on the host.
#   - The integration test overrides the Incus project, storage pool, and workspace with
#     dedicated values in tests/integration_vars.yml (production values in group_vars/all.yml are not used).
#   - To avoid leaving root-owned files in /workspace, the source is copied to
#     $(WORK_DIR) and the work is done there.
# ------------------------------------------------------------------------------

SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
# Debian / Ubuntu bash reads /etc/bash.bashrc when SSH_CLIENT is set (we are run through
# ssh builder), which fails under "set -u"; hide the SSH variables from recipe shells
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
# Second environment on the same host (overrides the environment-specific values)
IT2_VARS_FILE := tests/integration_env2.yml
IT2_PROJECT := $(shell sed -n 's/^claude_incus_sandbox_incus_project: *"\(.*\)"/\1/p' $(IT2_VARS_FILE))
IT2_EXTRA_ARGS := $(IT_EXTRA_ARGS) -e @$(IT2_VARS_FILE)

# Run the playbook for the integration test: $(call it_playbook,<extra args>,<log name>)
it_playbook = cd $(SRC_DIR) && $(ROOT) ansible-playbook -i inventory.yml site.yml $(1) \
	2>&1 | tee $(LOG_DIR)/$(2).log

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
# Root uses its own ANSIBLE_HOME so that no root-owned files end up in the one used by builder.
SUDO ?= sudo -n
ROOT  = $(SUDO) -E env "PATH=$(PATH)" "ANSIBLE_HOME=$(WORK_DIR)/ansible-home-root"

.PHONY: help build deps sync lint yamllint ansible-lint templates syntax \
        integration incus-ready integration-status integration-teardown \
        ensure-sandbox-vm restore-baseline clean

help:
	@echo "Targets:"
	@echo "  help                  show this list"
	@echo "  build                 lint + syntax"
	@echo "  lint                  yamllint + ansible-lint + templates"
	@echo "  templates             Jinja2 syntax check of roles/*/templates/*.j2"
	@echo "  syntax                ansible-playbook --syntax-check"
	@echo "  integration           build one environment (IT_ENVS=2: two) inside the VM, check idempotency and isolation"
	@echo "  integration-status    show the state of the integration test environment (for debugging)"
	@echo "  integration-teardown  delete the integration test environment"
	@echo "  restore-baseline      [run on the host] restore work-vm to the clean-baseline snapshot"
	@echo "  clean                 delete the work directory $(WORK_DIR)"

build: lint syntax
	@echo "=== make build: all targets passed (lint syntax) ==="

# ---- Dependencies -------------------------------------------------------------

$(STAMP_APT):
	mkdir -p $(WORK_DIR)
	$(ROOT) apt-get update
	$(ROOT) apt-get install -y --no-install-recommends python3-venv python3-pip rsync git
	touch $@

$(STAMP_PIP): $(STAMP_APT)
	python3 -m venv $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install --upgrade $(ANSIBLE_CORE_SPEC) $(ANSIBLE_LINT_SPEC) $(YAMLLINT_SPEC)
	touch $@

$(STAMP_COLL): $(STAMP_PIP) requirements.yml
	ansible-galaxy collection install --upgrade -r requirements.yml -p $(COLLECTIONS)
	touch $@

deps: $(STAMP_COLL)
	@ansible --version | head -n 1
	@ansible-lint --version | head -n 1
	@yamllint --version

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

syntax: sync
	@echo "=== ansible-playbook --syntax-check ==="
	cd $(SRC_DIR) && ansible-playbook -i inventory.yml site.yml --syntax-check

# ---- Integration test (actually runs the playbook inside a VM of the sandbox) ----

# Markers deployed by the playbook only into the sandbox VMs: work-vm, and build-vm of the
# former layout
SANDBOX_VM_MARKERS := /etc/claude-sandbox-work-vm /usr/local/bin/run-build.sh

# Integration test targets run only inside a VM of the sandbox
ensure-sandbox-vm:
	@for m in $(SANDBOX_VM_MARKERS); do [ -e "$$m" ] && exit 0; done; \
	echo "ERROR: this target can only run inside work-vm (or build-vm of the former layout)." >&2; \
	echo "       The integration test changes the settings of the machine it runs on (tinyproxy, sshd, firewall, etc.), so it must not run on the host." >&2; \
	exit 1

incus-ready: ensure-sandbox-vm deps
	@echo "=== Prepare Incus inside the VM ($$(date +%T)) ==="
	@if [ ! -e /dev/kvm ]; then \
	  echo "ERROR: /dev/kvm not found. The integration test creates a VM with the playbook," >&2; \
	  echo "       so nested virtualization must be enabled on this VM." >&2; \
	  echo "       (enable nested=1 for kvm_intel/kvm_amd on the host and restart the VM)" >&2; \
	  exit 1; \
	fi
	command -v incus >/dev/null 2>&1 || $(ROOT) apt-get install -y incus
	dpkg -s qemu-system-x86 ovmf >/dev/null 2>&1 || $(ROOT) apt-get install -y qemu-system-x86 ovmf
	@if ! $(SUDO) incus storage show default >/dev/null 2>&1; then \
	  echo "Initializing Incus (minimal)"; \
	  $(SUDO) incus admin init --minimal; \
	fi
	@# A dummy skill for the read-only skills mount (claude_incus_sandbox_skills_src)
	$(SUDO) mkdir -p $(WORK_DIR)/skills/dummy
	echo "---" | $(SUDO) tee $(WORK_DIR)/skills/dummy/SKILL.md >/dev/null
	@test -n "$(IT_STORAGE_POOL)" || { echo "ERROR: no storage pool name in $(IT_VARS_FILE)" >&2; exit 1; }
	@if ! $(SUDO) incus storage show $(IT_STORAGE_POOL) >/dev/null 2>&1; then \
	  echo "Creating dedicated storage pool for integration test: $(IT_STORAGE_POOL)"; \
	  $(SUDO) incus storage create $(IT_STORAGE_POOL) dir; \
	fi

# Build environment 1 and verify that the second run is idempotent.
# With IT_ENVS=2, also build environment 2 on the same host and verify that each run is
# idempotent and that building the second environment does not change the first one.
# The default is 1 (one nested build VM) to keep the test light.
IT_ENVS ?= 1

integration: syntax incus-ready
	@case "$(IT_ENVS)" in 1|2) ;; *) echo "ERROR: IT_ENVS must be 1 or 2" >&2; exit 1 ;; esac
	@echo "=== Integration test: 1st run (converge, environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_playbook,$(IT_EXTRA_ARGS),integration-1st)
ifeq ($(IT_ENVS),2)
	@echo "=== Integration test: 1st run (converge, environment 2: $(IT2_PROJECT)) ($$(date +%T)) ==="
	$(call it_playbook,$(IT2_EXTRA_ARGS),integration-env2-1st)
endif
	@echo "=== Integration test: 2nd run (idempotency, environment 1: $(IT_PROJECT)) ($$(date +%T)) ==="
	$(call it_playbook,$(IT_EXTRA_ARGS),integration-2nd)
ifeq ($(IT_ENVS),2)
	@echo "=== Integration test: 2nd run (idempotency, environment 2: $(IT2_PROJECT)) ($$(date +%T)) ==="
	$(call it_playbook,$(IT2_EXTRA_ARGS),integration-env2-2nd)
endif
	@echo "=== Idempotency check ($$(date +%T)) ==="
	@# Run through bash: files on the shared /workspace folder cannot be executed on build-vm
	@bash tests/check_idempotent.sh $(LOG_DIR)/integration-2nd.log
ifeq ($(IT_ENVS),2)
	@bash tests/check_idempotent.sh $(LOG_DIR)/integration-env2-2nd.log
endif
	@echo "=== Isolation checks ($$(date +%T)) ==="
	@SUDO="$(SUDO)" bash tests/check_sandbox.sh $(IT_VARS_FILE)

# Show the state of the integration test environment (for debugging; changes nothing)
integration-status:
	@echo "=== Integration status ==="
	@echo "--- running ansible-playbook / make processes"
	-@pgrep -af 'ansible-playbook|make' || echo "(none)"
	-$(SUDO) incus --project $(IT_PROJECT) list
	-$(SUDO) incus --project $(IT2_PROJECT) list
	-$(SUDO) systemctl --no-pager status 'claude-sandbox-*' 2>&1 | head -n 40
	-$(SUDO) incus --project $(IT_PROJECT) exec work-vm -- su - dev -c 'command -v claude; claude --version; incus list' 2>&1

integration-teardown: ensure-sandbox-vm sync
	@echo "=== Integration teardown (environment 2: $(IT2_PROJECT)) ==="
	cd $(SRC_DIR) && $(ROOT) ansible-playbook -i inventory.yml site.yml $(IT2_EXTRA_ARGS) \
	  --tags teardown -e claude_incus_sandbox_state=absent
	@echo "=== Integration teardown (environment 1: $(IT_PROJECT)) ==="
	cd $(SRC_DIR) && $(ROOT) ansible-playbook -i inventory.yml site.yml $(IT_EXTRA_ARGS) \
	  --tags teardown -e claude_incus_sandbox_state=absent

# ---- Restore work-vm to its initial state (run on the host) ---------------------
# Snapshots of work-vm can only be managed by Incus on the host, so run
#   make restore-baseline
# on the host (BASELINE_VM=build-vm for the former layout). Inside a sandbox VM it would
# restore the nested VM created by the integration test, so it refuses to run there.
BASELINE_PROJECT  ?= claude-sandbox
BASELINE_VM       ?= work-vm
BASELINE_SNAPSHOT ?= clean-baseline

restore-baseline:
	@for m in $(SANDBOX_VM_MARKERS); do \
	  if [ -e "$$m" ]; then \
	    echo "ERROR: run restore-baseline on the host (it cannot run inside a sandbox VM)." >&2; \
	    exit 1; \
	  fi; \
	done
	@echo "=== Restore $(BASELINE_VM) to snapshot '$(BASELINE_SNAPSHOT)' (project: $(BASELINE_PROJECT)) ==="
	incus --project $(BASELINE_PROJECT) snapshot restore $(BASELINE_VM) $(BASELINE_SNAPSHOT)
	incus --project $(BASELINE_PROJECT) start $(BASELINE_VM) 2>/dev/null || true
	@echo "Waiting for $(BASELINE_VM) to start ..."
	@for i in $$(seq 1 90); do \
	  if incus --project $(BASELINE_PROJECT) exec $(BASELINE_VM) -- systemctl is-system-running --wait >/dev/null 2>&1 \
	     || incus --project $(BASELINE_PROJECT) exec $(BASELINE_VM) -- true 2>/dev/null; then \
	    echo "$(BASELINE_VM) is ready."; exit 0; \
	  fi; \
	  sleep 2; \
	done; \
	echo "ERROR: $(BASELINE_VM) did not start. Check its state with incus info --show-log." >&2; \
	exit 1

clean:
	$(SUDO) rm -rf $(WORK_DIR)
