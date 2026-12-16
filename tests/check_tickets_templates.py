#!/usr/bin/env python3
"""Render the templates that the tickets (role claude_tickets) change, without Incus.

It evaluates the asserts and the set_fact of roles/claude_tickets/tasks/check.yml with
Ansible's own filters and tests, renders the templates of both roles for a few settings,
and checks the result: valid JSON / TOML, the deny of the token, the allowlist, the
CONNECT port, the CLAUDE.md section, and nothing of it while the tickets are off. It also
loads the generated config.toml with tix.py.

It needs jinja2, PyYAML and ansible-core (the venv of make lint), but not a working
ansible-playbook. Usage (from the repository root): python3 tests/check_tickets_templates.py
"""
import importlib.machinery
import importlib.util
import ipaddress
import json
import os
import sys
import tempfile
import tomllib
from pathlib import Path

sys.dont_write_bytecode = True   # no __pycache__ next to tix.py in the role
os.environ.setdefault("ANSIBLE_LOCAL_TEMP", tempfile.mkdtemp(prefix="ansible-local-"))
os.environ.setdefault("ANSIBLE_HOME", tempfile.mkdtemp(prefix="ansible-home-"))

import jinja2  # noqa: E402
import jinja2.meta  # noqa: E402
import jinja2.nativetypes  # noqa: E402
import yaml  # noqa: E402
from ansible.plugins.filter.core import FilterModule as CoreFilters  # noqa: E402
from ansible.plugins.filter.urlsplit import FilterModule as UrlFilters  # noqa: E402
from ansible.plugins.filter.mathstuff import FilterModule as MathFilters  # noqa: E402
from ansible.plugins.test.core import TestModule as CoreTests  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
fails = 0


def check(cond, msg):
    global fails
    print(("ok   " if cond else "FAIL ") + msg)
    fails += 0 if cond else 1


def env(cls):
    e = cls(trim_blocks=True, extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"],
            undefined=jinja2.StrictUndefined)
    for m in (CoreFilters(), UrlFilters(), MathFilters()):
        # Ansible's default expects its own undefined type; jinja's does the same here
        e.filters.update({k: f for k, f in m.filters().items() if k != "default"})
    e.tests.update(CoreTests().tests())
    return e


TEXT, NATIVE = env(jinja2.Environment), env(jinja2.nativetypes.NativeEnvironment)


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x)
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)


def _render(v, ctx):
    if isinstance(v, str) and "{{" in v:
        return NATIVE.from_string(v).render(ctx)
    if isinstance(v, list):
        return [_render(x, ctx) for x in v]
    if isinstance(v, dict):
        return {k: _render(x, ctx) for k, x in v.items()}
    return v


def resolve_all(ctx):
    """The variables as Ansible sees them: templates in strings are rendered (a default may
    refer to another variable; a single expression keeps its type). Each variable is
    rendered once the variables it refers to are rendered."""
    done = {k: v for k, v in ctx.items() if not any("{{" in x for x in _strings(v))}
    todo = {k: v for k, v in ctx.items() if k not in done}
    while todo:
        ready = [k for k, v in todo.items()
                 if all(jinja2.meta.find_undeclared_variables(NATIVE.parse(x)) - set(NATIVE.globals) <= done.keys()
                        for x in _strings(v) if "{{" in x)]
        if not ready:
            raise SystemExit(f"cannot resolve (undefined or circular): {sorted(todo)}")
        for k in ready:
            done[k] = _render(todo.pop(k), done)
    return done


def resolve(v, ctx):
    return _render(v, resolve_all(ctx))


def load(path):
    return yaml.safe_load((ROOT / path).read_text()) or {}


def run_checks(path, ctx, only=None):
    """Evaluate the asserts and the set_fact of a task file (or of its tasks named in only) into
    ctx. False if an assert fails."""
    ok = True
    for task in load(path):
        if only and task.get("name") not in only:
            continue
        local = {**ctx, **task.get("vars", {})}
        when = task.get("when", [])
        if not all(resolve("{{ " + w + " }}", local) for w in ([when] if isinstance(when, str) else when)):
            continue
        if "ansible.builtin.assert" in task:
            for expr in task["ansible.builtin.assert"]["that"]:
                if not resolve("{{ " + expr + " }}", local):
                    ok = False
                    print(f"     assert failed: {expr}")
        elif "ansible.builtin.set_fact" in task:
            ctx.update({k: resolve(v, local) for k, v in task["ansible.builtin.set_fact"].items()})
    return ok


def scenario(name, overrides, host_runner=False):
    print(f"--- {name}")
    ctx = {**load("roles/claude_incus_sandbox/defaults/main.yml"), **load("roles/claude_tickets/defaults/main.yml"),
           **load("roles/claude_tickets/vars/main.yml"),
           **(load("roles/claude_tickets_host/defaults/main.yml") if host_runner else {}),
           "claude_incus_sandbox_work_cpu": "4", "claude_incus_sandbox_work_memory": "8GiB",
           "claude_incus_sandbox_work_disk_size": "40GiB", "_claude_incus_sandbox_uid": 1000,
           # facts the claude_incus_sandbox role derives before the templates
           "_claude_incus_sandbox_work_gw": "10.10.130.1", "_claude_incus_sandbox_work_subnet": "10.10.130.0/24",
           "_claude_incus_sandbox_proxy_url": "http://10.10.130.1:8888",
           "ansible_managed": "Ansible managed", "groups": {"all": ["localhost"]}, **overrides}
    # the token file block (stat) of check.yml is checked by the playbook only
    if not run_checks("roles/claude_tickets/tasks/check.yml", ctx):
        return None
    if host_runner:
        if not ctx["claude_tickets_host_enabled"]:
            print("     the host runner is not enabled")
            return None
        # the command task of main.yml that computes the gateway and the subnet
        i = ipaddress.ip_interface(resolve(ctx["claude_tickets_host_cidr"], ctx))
        ctx["_claude_tickets_host_net"] = {"stdout": json.dumps({"gw": str(i.ip), "subnet": str(i.network)})}
        if not run_checks("roles/claude_tickets_host/tasks/main.yml", ctx,
                          only=("Check the settings of the host runner", "Set the derived values of the host runner",
                                "Check that the ticket VMs cannot reach the Forgejo through their proxy")):
            return None
    out = {}
    for role, t in [("claude_incus_sandbox", "claude_settings.json.j2"), ("claude_incus_sandbox", "CLAUDE.md.j2"),
                    ("claude_incus_sandbox", "allowed_domains.j2"), ("claude_incus_sandbox", "tinyproxy.conf.j2"),
                    ("claude_incus_sandbox", "sshd_config.j2"),
                    ("claude_tickets", "config.toml.j2"), ("claude_tickets", "claude-tix.service.j2")]:
        src = (ROOT / "roles" / role / "templates" / t).read_text()
        out[t[:-3]] = TEXT.from_string(src).render(resolve_all(ctx))
    if host_runner:
        for t in ("config.toml.j2", "allowed_domains-run.j2", "tinyproxy-run.conf.j2", "relay.service.j2",
                  "runner.service.j2", "provision-template.sh.j2"):
            src = (ROOT / "roles/claude_tickets_host/templates" / t).read_text()
            out["host/" + t[:-3]] = TEXT.from_string(src).render(resolve_all(ctx))
    return out


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(ROOT / path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


def tix_load_config(text):
    """config.toml as tix.py reads it."""
    tix = load_module("tix", "roles/claude_tickets/files/tix/tix.py")
    with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
        f.write(text)
    try:
        return tix.load_config(f.name)
    finally:
        os.unlink(f.name)


# --- off (default): nothing of the tickets
off = scenario("tickets off (default)", {})
check(off is not None, "off: the checks pass with the defaults")
s = json.loads(off["claude_settings.json"])
check("claude-tix" not in off["claude_settings.json"] and s["permissions"]["deny"][-1] == "Read(./secrets/**)"
      and s["permissions"]["allow"][-1] == "Bash(incus *)", "off: managed settings as before")
check("Tickets" not in off["CLAUDE.md"], "off: no tickets section in CLAUDE.md")
check(off["allowed_domains"].splitlines()[-1] == r"^(.*\.)?images\.linuxcontainers\.org$", "off: allowlist as before")
check([x for x in off["tinyproxy.conf"].splitlines() if x.startswith("ConnectPort")] == ["ConnectPort 443"],
      "off: CONNECT ports as before")

# --- external, plain HTTP on a LAN address, with the build data disk
on = scenario("external over http", {
    "claude_tickets_forgejo_mode": "external", "claude_tickets_forgejo_url": "http://192.0.2.10:3000/",
    "claude_tickets_bot_token_file": "/etc/claude-tix-host/bot-token",
    "claude_tickets_projects": [{"name": "demo", "path": "/workspace/demo", "base": "next"},
                                {"name": "demo-manifest", "kind": "repo", "path": "/workspace/demo-repo"},
                                {"name": "plain", "path": "/workspace/plain"}],
    "claude_tickets_commit_author": "Test User <test@example.invalid>", "claude_tickets_board_repo": "demo",
    "claude_tickets_model_names": {"haiku": "Claude Haiku 5.5"}, "claude_tickets_language": "Japanese",
    "claude_incus_sandbox_work_data_size": "100GiB"})
check(on is not None, "external: the checks pass")
s = json.loads(on["claude_settings.json"])
check("Read(//etc/claude-tix/bot-token)" in s["permissions"]["deny"]
      and "Edit(//opt/claude-tix/**)" in s["permissions"]["deny"], "external: managed settings deny the token and the runner")
check("Edit(//run/user/1000/claude-tix/ops/**)" in s["permissions"]["allow"], "external: the ops directory is writable")
check(on["allowed_domains"].splitlines()[-1] == r"^192\.0\.2\.10$", "external: the Forgejo host is in the allowlist")
check([x for x in on["tinyproxy.conf"].splitlines() if x.startswith("ConnectPort")] == ["ConnectPort 443"],
      "external over http: no extra CONNECT port")
md = on["CLAUDE.md"]
check("## Tickets on Forgejo" in md and "`http://192.0.2.10:3000`" in md and "`claude-bot`" in md
      and "/opt/claude-tix/tix/tix-op" in md and "tix-note --label interactive" in md and "do not use `tix-op`" in md
      and "`/etc/claude-tix/bot-token`" in md and "user service `claude-tix`" in md, "external: CLAUDE.md section")
check(md.endswith("not from this VM.\n"), "external: CLAUDE.md ends with the section")
c = tix_load_config(on["config.toml"])
check(c["forgejo"] == {"url": "http://192.0.2.10:3000", "org": "claude", "token_file": "/etc/claude-tix/bot-token"},
      "config: forgejo")
r = c["runner"]
check(r["git_author"] == 'git -c user.name="Test User" -c user.email=test@example.invalid commit'
      and r["state_dir"] == "/build/claude-tix/state" and r["ops_dir"] == "/run/user/1000/claude-tix/ops"
      and r["board_repo"] == "demo" and r["language"] == "Japanese" and r["model_names"] == {"haiku": "Claude Haiku 5.5"}
      and r["commit_trailer"] == "Co-Authored-By: {model_name} <noreply@anthropic.com>"
      and r["ops_reject_own_cgroup"] is True and r["host_workspace"] == "/tmp/claude-workspace",
      "config: runner")
check(c["projects"] == {"demo": {"path": "/workspace/demo", "base": "next"},
                        "demo-manifest": {"path": "/workspace/demo-repo", "kind": "repo"},
                        "plain": {"path": "/workspace/plain", "base": "main"}}, "config: projects")
unit = on["claude-tix.service"]
check("ConditionUser=dev" in unit and "/opt/claude-tix/tix/tix.py -c /etc/claude-tix/config.toml run" in unit
      and "KillMode=process" in unit, "unit: runs the installed runner with the generated config")

# --- external over https on another port, no build data disk, no author, no board
on2 = scenario("external over https:3443", {
    "claude_tickets_forgejo_mode": "external", "claude_tickets_forgejo_url": "https://forgejo.lan:3443",
    "claude_tickets_bot_token_file": "/x/token", "claude_tickets_projects": [{"name": "p", "path": "/workspace/p"}]})
check(on2 is not None, "https: the checks pass")
check([x for x in on2["tinyproxy.conf"].splitlines() if x.startswith("ConnectPort")] == ["ConnectPort 443", "ConnectPort 3443"],
      "https: the port is added to the CONNECT ports")
check(on2["allowed_domains"].splitlines()[-1] == r"^forgejo\.lan$", "https: the host name in the allowlist")
c = tix_load_config(on2["config.toml"])
check("git_author" not in c["runner"] and "board_repo" not in c["runner"]
      and c["runner"]["state_dir"] == "/home/dev/.local/state/claude-tix" and c["runner"]["model_names"] == {},
      "https: optional settings left out; state in the home without the build data disk")

# --- host: Forgejo in a container; work-vm reaches it through the ACL, the playbook makes the token
h = scenario("host", {"claude_tickets_forgejo_mode": "host",
                      "claude_tickets_projects": [{"name": "p", "path": "/workspace/p"}]})
check(h is not None, "host: the checks pass without URL and token file")
check(h["allowed_domains"] == off["allowed_domains"] and h["tinyproxy.conf"] == off["tinyproxy.conf"],
      "host: allowlist and CONNECT ports unchanged (the ACL lets work-vm in)")
check(tix_load_config(h["config.toml"])["forgejo"]["url"] == "http://10.10.150.10:3000"
      and "`http://10.10.150.10:3000`" in h["CLAUDE.md"], "host: the runner and CLAUDE.md use the container URL")
check("Read(//etc/claude-tix/bot-token)" in json.loads(h["claude_settings.json"])["permissions"]["deny"],
      "host: managed settings deny the token")

# --- server: Forgejo on the server of the inventory group; work-vm reaches it through tinyproxy
srv = {"claude_tickets_forgejo_mode": "server", "claude_tickets_forgejo_url": "http://git.example.lan:3000",
       "claude_tickets_projects": [{"name": "p", "path": "/workspace/p"}],
       "groups": {"all": ["localhost", "git"], "claude_tickets_forgejo": ["git"]}}
sv = scenario("server", srv)
check(sv is not None, "server: the checks pass without a token file")
check(sv["allowed_domains"].splitlines()[-1] == r"^git\.example\.lan$" and sv["tinyproxy.conf"] == off["tinyproxy.conf"],
      "server: the host of the URL in the allowlist, CONNECT ports unchanged (http)")
svp = scenario("server with an upstream proxy", {**srv, "claude_incus_sandbox_upstream_proxy": "http://proxy.corp:8080"})
check('Upstream none "git.example.lan"' in svp["tinyproxy.conf"], "server: tinyproxy reaches the server without the upstream proxy")
ep = scenario("external with an upstream proxy", {"claude_tickets_forgejo_mode": "external",
              "claude_tickets_forgejo_url": "http://f.lan:3000", "claude_tickets_bot_token_file": "/x/token",
              "claude_tickets_projects": [{"name": "p", "path": "/workspace/p"}],
              "claude_incus_sandbox_upstream_proxy": "http://proxy.corp:8080"})
check("Upstream none" not in ep["tinyproxy.conf"], "external: no bypass of the upstream proxy is added")
check(tix_load_config(sv["config.toml"])["forgejo"]["url"] == "http://git.example.lan:3000"
      and "`http://git.example.lan:3000`" in sv["CLAUDE.md"], "server: the runner and CLAUDE.md use the URL")
check(scenario("refused: server without the inventory group", {**srv, "groups": {"all": ["localhost"]}}) is None,
      "refused: server without the inventory group")
check(scenario("refused: server with two hosts in the group",
               {**srv, "groups": {"claude_tickets_forgejo": ["a", "b"]}}) is None,
      "refused: server with two hosts in the group")
check(scenario("refused: server without URL", {**srv, "claude_tickets_forgejo_url": ""}) is None,
      "refused: server without URL")

# --- app.ini of Forgejo (role claude_tickets_forgejo), with the facts of host.yml / server.yml
def app_ini(mode, overrides, facts):
    ctx = {**load("roles/claude_incus_sandbox/defaults/main.yml"), **load("roles/claude_tickets/defaults/main.yml"),
           **load("roles/claude_tickets_forgejo/defaults/main.yml"), "claude_tickets_forgejo_mode": mode,
           "_claude_tickets_forgejo_secret_key": "SK", "_claude_tickets_forgejo_internal_token": "IT",
           "_claude_tickets_forgejo_jwt_secret": "JS", **overrides}
    ctx = resolve_all(ctx)
    ctx.update({k: _render(v, ctx) for k, v in facts.items()})
    return TEXT.from_string((ROOT / "roles/claude_tickets_forgejo/templates/app.ini.j2").read_text()).render(ctx)


def ini_has(text, *lines):
    have = text.splitlines()
    return all(l in have for l in lines)


hi = app_ini("host", {}, {"_claude_tickets_forgejo_domain": "{{ claude_tickets_forgejo_ip }}",
                          "_claude_tickets_forgejo_http_addr": "0.0.0.0"})
check(ini_has(hi, "HTTP_ADDR = 0.0.0.0", "HTTP_PORT = 3000", "DOMAIN = 10.10.150.10",
              "ROOT_URL = http://127.0.0.1:3000/", "JWT_SECRET = JS", "DISABLE_REGISTRATION = true"),
      "app.ini (host): container address, URL of the proxy device")
si = app_ini("server", {"claude_tickets_forgejo_url": "http://git.example.lan:3000"},
             {"_claude_tickets_forgejo_domain": "{{ claude_tickets_forgejo_root_url | urlsplit('hostname') }}",
              "_claude_tickets_forgejo_http_addr": "{{ claude_tickets_forgejo_server_http_addr }}"})
check(ini_has(si, "HTTP_ADDR = 0.0.0.0", "HTTP_PORT = 3000", "DOMAIN = git.example.lan",
              "ROOT_URL = http://git.example.lan:3000/", "SECRET_KEY = SK", "DISABLE_REGISTRATION = true"),
      "app.ini (server): the URL of claude_tickets_forgejo_url")

# --- settings the checks refuse
for name, bad in [
        ("unknown mode", {"claude_tickets_forgejo_mode": "cloud"}),
        ("URL with a path", {"claude_tickets_forgejo_url": "http://f.lan:3000/sub"}),
        ("no projects", {"claude_tickets_projects": []}),
        ("project outside /workspace", {"claude_tickets_projects": [{"name": "p", "path": "/home/dev/p"}]}),
        ("unknown kind", {"claude_tickets_projects": [{"name": "p", "path": "/workspace/p", "kind": "svn"}]}),
        ("duplicate names", {"claude_tickets_projects": [{"name": "p", "path": "/workspace/p"},
                                                         {"name": "p", "path": "/workspace/q"}]}),
        ("board not a project", {"claude_tickets_board_repo": "other"}),
        ("author without email", {"claude_tickets_commit_author": "Test User"}),
        ("relative token file", {"claude_tickets_bot_token_file": "token"}),
        ("state in /workspace", {"claude_tickets_state_dir": "/workspace/state"})]:
    base = {"claude_tickets_forgejo_mode": "external", "claude_tickets_forgejo_url": "http://f.lan:3000",
            "claude_tickets_bot_token_file": "/x/token", "claude_tickets_projects": [{"name": "p", "path": "/workspace/p"}]}
    check(scenario(f"refused: {name}", {**base, **bad}) is None, f"refused: {name}")

# --- the runner on the host (role claude_tickets_host): one disposable VM per ticket
def host_runner(text, creds, sessions=True):
    """config.toml as tix_host.py reads it: a Runner, with Forgejo answered here."""
    tix_host = load_module("tix_host", "roles/claude_tickets_host/files/tix_host.py")
    answers = {"/user": {"login": "claude-bot"},
               "/orgs/claude/labels": [{"name": l, "id": i} for i, l in enumerate(tix_host.REQUIRED_LABELS)]}
    tix_host.Forgejo.call = lambda self, method, path, **kw: answers[path]
    d = Path(tempfile.mkdtemp(prefix="tix-host-config-"))
    for k, v in creds.items():
        (d / k).write_text(v)
    cfg = tomllib.loads(text.replace('"/var/lib/claude-incus-sandbox/', f'"{d}/'))
    cfg["_dir"] = d
    os.environ["CREDENTIALS_DIRECTORY"] = str(d)
    return tix_host.Runner(cfg, sessions=sessions)


hr = {"claude_tickets_forgejo_mode": "external", "claude_tickets_forgejo_url": "http://192.0.2.10:3000/",
      "claude_tickets_bot_token_file": "/x/token", "claude_tickets_runner": "host",
      "claude_tickets_mirror_enabled": True, "claude_tickets_host_humans": ["alice"],
      "claude_tickets_projects": [{"name": "demo", "path": "/workspace/demo", "base": "next"},
                                  {"name": "plain", "path": "/workspace/plain"}],
      "claude_tickets_host_prepare": {"demo": "#!/bin/sh\nmake deps\n"},
      "claude_tickets_host_field_names": {"goal": ["Aim"]}}
hs = scenario("host runner", hr, host_runner=True)
check(hs is not None, "host runner: the checks of both roles pass")
gw, sub = "10.10.160.1", "10.10.160.0/24"
off_domains = off["allowed_domains"].splitlines()
check(hs["host/allowed_domains-run"].splitlines() == off["allowed_domains"].splitlines()
      and "192" not in hs["host/allowed_domains-run"],
      "host runner: the ticket VMs' allowlist is work-vm's without the Forgejo host")
# the Forgejo host is in work-vm's list (e.g. for SSH to that machine): refused, until excluded
lan = [r"^192\.0\.2\.10$"]
check(scenario("host runner, Forgejo host in work-vm's list",
               {**hr, "claude_incus_sandbox_allowed_domains": off_domains + lan}, host_runner=True) is None,
      "host runner: a pattern of the ticket VMs' list that matches the Forgejo host is refused")
hx = scenario("host runner, Forgejo host excluded", {
    **hr, "claude_incus_sandbox_allowed_domains": off_domains + lan,
    "claude_incus_sandbox_connect_ports": [443, 4022],
    "claude_tickets_host_allowed_domains_exclude": lan, "claude_tickets_host_connect_ports": [443]}, host_runner=True)
check(hx is not None and hx["allowed_domains"].splitlines()[-1] == lan[0]
      and hx["host/allowed_domains-run"].splitlines() == off_domains,
      "host runner: the excluded pattern stays in work-vm's list only")
check(hx is not None and "ConnectPort 4022" in hx["tinyproxy.conf"]
      and [x for x in hx["host/tinyproxy-run.conf"].splitlines() if x.startswith("ConnectPort")] == ["ConnectPort 443"],
      "host runner: the ticket VMs have their own CONNECT ports")
hy = scenario("host runner, own list", {**hr, "claude_tickets_host_allowed_domains": [r"^pypi\.org$"]},
              host_runner=True)
check(hy is not None and hy["host/allowed_domains-run"].splitlines() == [r"^pypi\.org$"]
      and hy["allowed_domains"].splitlines() == off["allowed_domains"].splitlines(),
      "host runner: claude_tickets_host_allowed_domains replaces the ticket VMs' list only")

tp = hs["host/tinyproxy-run.conf"].splitlines()
check(f"Listen {gw}" in tp and f"Allow {sub}" in tp and "Port 8888" in tp and "FilterDefaultDeny Yes" in tp
      and [x for x in tp if x.startswith("ConnectPort")] == ["ConnectPort 443"],
      "host runner: tinyproxy on the gateway, for the bridge's subnet, deny by default")
rl = hs["host/relay.service"]
check(f"--listen {gw}:8889" in rl and f"--allow {sub}" in rl and "--token-credential anthropic-token" in rl
      and "RELAY_PROXY" not in rl, "host runner: the relay listens on the gateway for the subnet only")
check("anthropic-token" not in hs["host/runner.service"] and "LoadCredential=bot-token:" in hs["host/runner.service"],
      "host runner (relay): the runner gets the bot token, not the Anthropic token")
check(f'PROXY="http://{gw}:8888"' in hs["host/provision-template.sh"], "host runner: the template VM uses the proxy")
r = host_runner(hs["host/config.toml"], {"bot-token": "BOT"})
check(r.fj.base == "http://192.0.2.10:3000/api/v1" and r.fj.token == "BOT" and r.bot == "claude-bot"
      and r.humans == {"alice"}, "host runner config: Forgejo URL, the bot token from the credential, humans")
check(r.session_env.get("ANTHROPIC_BASE_URL") == f"http://{gw}:8889"
      and r.session_env.get("ANTHROPIC_AUTH_TOKEN") == "via-relay" and "CLAUDE_CODE_OAUTH_TOKEN" not in r.session_env
      and r.session_env.get("https_proxy") == f"http://{gw}:8888" and r.session_env.get("no_proxy").endswith(gw),
      "host runner config: the sessions reach Anthropic through the relay, the rest through the proxy")
check(r.projects == {"demo": {"base": "next"}, "plain": {"base": "main"}}
      and r.prepare_scripts == {"demo": "#!/bin/sh\nmake deps\n"}, "host runner config: projects and prepare scripts")
check(r.ix.cmd == ["incus", "--project", "claude-sandbox-tix"] and r.ix.env["INCUS_CONF"].endswith("/tix/incus")
      and r.template == "tix-template" and r.cache_pool == "default", "host runner config: Incus")
check(r.max_sessions == 3 and r.max_heavy == 1 and r.timeout == 240 * 60 and r.grow_disk
      and r.heavy_cpu == "8" and r.heavy_memory == "16GiB" and r.review_on and r.redo_max == 1 and not r.open_pr,
      "host runner config: sizes, limits and review from the defaults")
check(r.required == ["goal", "done"] and "Aim" in r.fields["goal"] and "Goal" in r.fields["goal"],
      "host runner config: the entry check's fields")

he = scenario("host runner, token in the VMs", {**hr, "claude_tickets_host_anthropic_auth": "env",
                                                "claude_incus_sandbox_upstream_proxy": "http://proxy.corp:8080"},
              host_runner=True)
check(he is not None and "LoadCredential=anthropic-token:" in he["host/runner.service"]
      and "Upstream http proxy.corp:8080" in he["host/tinyproxy-run.conf"]
      and 'RELAY_PROXY=http://proxy.corp:8080' in he["host/relay.service"],
      "host runner (env): the runner gets the Anthropic token; the upstream proxy is used")
r = host_runner(he["host/config.toml"], {"bot-token": "BOT", "anthropic-token": "ANT"})
check(r.session_env.get("CLAUDE_CODE_OAUTH_TOKEN") == "ANT" and "ANTHROPIC_BASE_URL" not in r.session_env,
      "host runner config (env): the token from the credential, no relay")

check(r.board_repo is None, "host runner config: no board by default")
hb = scenario("host runner with a board", {**hr, "claude_tickets_board_repo": "plain"}, host_runner=True)
check(host_runner(hb["host/config.toml"], {"bot-token": "BOT"}).board_repo == "plain", "host runner config: the board")
r = host_runner(he["host/config.toml"], {"bot-token": "BOT"}, sessions=False)
check("CLAUDE_CODE_OAUTH_TOKEN" not in r.session_env, "tixctl (env): ctl runs without the Anthropic token")

# ssh tixctl: off by default, on with claude_tickets_tixctl and the host runner only
check(all("tixctl" not in hs[k] for k in ("claude_settings.json", "CLAUDE.md"))
      and "AllowUsers claude-testctl claude-hostdiag\n" in hs["sshd_config"], "tixctl: off by default")
ht = scenario("host runner with ssh tixctl", {**hr, "claude_tickets_tixctl": True}, host_runner=True)
st = json.loads(ht["claude_settings.json"])
check("Bash(ssh tixctl *)" in st["permissions"]["allow"] and "Bash(ssh tixctl close *)" in st["permissions"]["ask"]
      and "ssh tixctl *" in st["sandbox"]["excludedCommands"], "tixctl: allowed, close asks, out of the sandbox")
check("AllowUsers claude-testctl claude-hostdiag claude-tixctl\n" in ht["sshd_config"], "tixctl: the sshd lets claude-tixctl in")
md = ht["CLAUDE.md"]
check("## Tickets on Forgejo (ssh tixctl)" in md and "`http://192.0.2.10:3000`" in md and "tix-op" not in md
      and md.count("## Tickets on Forgejo") == 1, "tixctl: its CLAUDE.md section, not the work-vm runner's")
ew = scenario("work-vm runner with claude_tickets_tixctl", {**hr, "claude_tickets_runner": "work-vm",
                                                             "claude_tickets_tixctl": True})
check(ew is not None and "tixctl" not in ew["claude_settings.json"]
      and "AllowUsers claude-testctl claude-hostdiag\n" in ew["sshd_config"]
      and "(ssh tixctl)" not in ew["CLAUDE.md"], "tixctl: nothing with the runner in work-vm")

for name, bad in [
        ("without the mirror", {"claude_tickets_mirror_enabled": False}),
        ("without humans", {"claude_tickets_host_humans": []}),
        ("the bot among the humans", {"claude_tickets_host_humans": ["alice", "claude-bot"]}),
        ("a human name with a space", {"claude_tickets_host_humans": ["a b"]}),
        ("unknown anthropic_auth", {"claude_tickets_host_anthropic_auth": "key"}),
        ("relative token file", {"claude_tickets_host_anthropic_token_file": "token"}),
        ("a repo project", {"claude_tickets_projects": [{"name": "m", "kind": "repo", "path": "/workspace/m"}]}),
        ("a bridge name over 15 characters", {"claude_tickets_host_bridge": "incusbr-sbx-run-x"}),
        ("an upper-case Incus project", {"claude_tickets_host_incus_project": "Tix"}),
        ("no sessions", {"claude_tickets_host_max_sessions": 0})]:
    check(scenario(f"refused: host runner {name}", {**hr, **bad}, host_runner=True) is None,
          f"refused: host runner {name}")

print("all passed" if not fails else f"{fails} check(s) failed")
sys.exit(1 if fails else 0)
