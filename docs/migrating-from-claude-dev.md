# Migrating from the claude-dev / build-vm layout

> **Most users do not need this document.** It applies only to a host that still runs an environment created with commit `8655355` ("Restrict the outbound traffic of build-vm to an allowlist") or older, i.e. the claude-dev / build-vm layout. If you set up the sandbox with a later version (work-vm / test-vm), skip it.

The former layout (claude-dev container + build-vm with `ssh builder`) is replaced; the playbook stops if variables of the former layout are set.

1. Copy Claude's memory out of claude-dev (on the host):

   ```bash
   sudo WORKSPACE=/srv/claude-workspace scripts/migrate-claude-memory.sh /var/lib/claude-incus-sandbox/claude-sandbox
   ```

2. Tear the former environment down **with the previous version of the playbook** (and the previous `group_vars/all.yml`), e.g. in a separate worktree. Use `8655355`, the last commit of the former layout; later commits stop at the check for variables of the former layout:

   ```bash
   git worktree add /tmp/sandbox-old 8655355
   cp group_vars/all.yml /tmp/sandbox-old/group_vars/all.yml
   cd /tmp/sandbox-old && ansible-playbook -i inventory.yml site.yml --tags teardown -e claude_incus_sandbox_state=absent -K
   ```

3. Rename the variables in `group_vars/all.yml`:

   | Former | New |
   | --- | --- |
   | `claude_incus_sandbox_build_cpu` / `_memory` / `_disk_size` | `claude_incus_sandbox_work_cpu` / `_memory` / `_disk_size` |
   | `claude_incus_sandbox_build_data_*` | `claude_incus_sandbox_work_data_*` |
   | `claude_incus_sandbox_build_allowed_domains` and `claude_incus_sandbox_allowed_domains` | `claude_incus_sandbox_allowed_domains` (one list for work-vm) |
   | `claude_incus_sandbox_build_connect_ports` / `_ssh_via_proxy_hosts` | `claude_incus_sandbox_connect_ports` / `claude_incus_sandbox_ssh_via_proxy_hosts` |
   | `claude_incus_sandbox_build_extra_config` (e.g. `security.secureboot`) | test-vm has secure boot off; `claude_incus_sandbox_work_extra_config` / `claude_incus_sandbox_test_extra_config` |
   | `claude_incus_sandbox_build_image_alias` | per-OS build containers inside work-vm (no variable) |
   | `claude_incus_sandbox_build_sudo`, `_build_tool`, `_build_targets_file` | removed (dev has sudo with approval; no `ssh builder`) |
   | `claude_incus_sandbox_build_snapshot` / `_build_refresh_snapshot` | `claude_incus_sandbox_work_snapshot` / `claude_incus_sandbox_work_refresh_snapshot` |
   | `claude_incus_sandbox_claude_cpu` / `_memory`, bridges, `_dns_local_only`, `_allow_host_mounts` | removed (see "Variables" for the new bridges) |

4. Run the new playbook, then `./scripts/claude.sh` and log in.
