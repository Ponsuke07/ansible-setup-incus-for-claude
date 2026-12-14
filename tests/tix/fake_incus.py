#!/usr/bin/env python3
"""Stand-in for the incus client as tix_host.py uses it (tests only).

An instance is a directory $FAKE_INCUS_DIR/<name> that stands for its root file system;
"exec" runs the command on the host with the paths under /home/dev and /usr/local/bin moved
into that directory (and HOME too). Every call is logged to $FAKE_INCUS_DIR/calls.log.

A custom storage volume is $FAKE_INCUS_DIR/volumes/<pool>/<name> (data/ and config.json). A disk
device at /cache links the volume into the instance (a copy when readonly: writes do not reach
the volume). chown in exec does nothing.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ["FAKE_INCUS_DIR"])
VM_PREFIXES = ("/home/dev", "/usr/local/bin", "/cache")


def name_of(ref):
    return ref.split(":", 1)[1] if ":" in ref else ref


def inst(name):
    return ROOT / "instances" / name


def vol(pool, name):
    return ROOT / "volumes" / name_of(pool) / name


def vol_config(v):
    f = v / "config.json"
    return json.loads(f.read_text()) if f.exists() else {}


def storage(args):
    if args[:2] == ["volume", "list"]:
        d = ROOT / "volumes" / name_of(args[2])
        out = [{"name": v.name, "type": "custom", "config": vol_config(v)}
               for v in sorted(d.iterdir())] if d.exists() else []
        print(json.dumps(out))
        return 0
    if args[:2] == ["volume", "copy"]:
        (sp, _, sn), (dp, _, dn) = args[2].rpartition("/"), args[3].rpartition("/")
        src, dst = vol(sp, sn), vol(dp, dn)
        if dst.exists() or not src.exists():
            print("Error: volume copy", file=sys.stderr)
            return 1
        shutil.copytree(src, dst, symlinks=True)
        (dst / "config.json").write_text(json.dumps({}))
        return 0
    op, pool, name, rest = args[1], args[2], args[3], args[4:]
    v = vol(pool, name.split("/", 1)[-1])
    if op == "create":
        if v.exists():
            print("Error: volume exists", file=sys.stderr)
            return 1
        (v / "data").mkdir(parents=True)
        (v / "config.json").write_text(json.dumps({k: x for k, _, x in (r.partition("=") for r in rest)}))
        return 0
    if not v.exists():
        print("Error: volume not found", file=sys.stderr)
        return 1
    if op == "delete":
        shutil.rmtree(v)
        return 0
    if op == "set":
        c = vol_config(v)
        c.update({k: x for k, _, x in (r.partition("=") for r in rest)})
        (v / "config.json").write_text(json.dumps(c))
        return 0
    print(f"fake incus: unknown storage command {args}", file=sys.stderr)
    return 2


def kill(d):
    for p in (d / ".pids").glob("*") if (d / ".pids").exists() else []:
        try:
            os.killpg(int(p.name), signal.SIGKILL)
        except (ProcessLookupError, ValueError):
            pass


def vm_path(d, p):
    return str(d) + p if p.startswith(VM_PREFIXES) else p


def main(argv):
    with open(ROOT / "calls.log", "a") as f:
        f.write(json.dumps(argv) + "\n")
    if argv[:1] == ["--project"]:
        argv = argv[2:]
    cmd, args = argv[0], argv[1:]
    if cmd == "storage":
        return storage(args)
    if cmd == "config" and args[:2] == ["device", "add"]:
        d = inst(name_of(args[2]))
        props = dict(a.partition("=")[::2] for a in args[5:])
        assert args[4] == "disk" and props["path"] == "/cache", args
        src = vol(props["pool"], props["source"]) / "data"
        if not src.exists() or (d / "cache").exists():
            print("Error: device add", file=sys.stderr)
            return 1
        if props.get("readonly") == "true":
            shutil.copytree(src, d / "cache", symlinks=True)
        else:
            (d / "cache").symlink_to(src)
        return 0
    if cmd == "config" and (args[0] == "set" or args[:2] == ["device", "override"]):
        d = inst(name_of(args[1] if args[0] == "set" else args[2]))
        if not d.exists():
            print("Error: not found", file=sys.stderr)
            return 1
        return 0   # the size of the VM: only logged
    if cmd == "list":
        out = [{"name": d.name, "status": "Running" if (d / ".running").exists() else "Stopped"}
               for d in sorted((ROOT / "instances").iterdir()) if d.is_dir()]
        print(json.dumps(out))
        return 0
    if cmd == "copy":
        src, dst = inst(name_of(args[0])), inst(name_of(args[1]))
        if dst.exists():
            print(f"Error: instance {dst.name} already exists", file=sys.stderr)
            return 1
        shutil.copytree(src, dst, symlinks=True)
        (dst / ".running").unlink(missing_ok=True)
        return 0
    if cmd in ("start", "stop", "delete"):
        d = inst(name_of([a for a in args if not a.startswith("-")][0]))
        if not d.exists():
            print("Error: not found", file=sys.stderr)
            return 1
        if cmd == "start":
            (d / ".running").touch()
        else:
            kill(d)
            (d / ".running").unlink(missing_ok=True)
            if cmd == "delete":
                shutil.rmtree(d)
        return 0
    if cmd == "file" and args[0] == "push":
        a = args[1:]
        opts = {}
        while a[0].startswith("--"):
            opts[a[0]] = a[1]
            a = a[2:]
        src, target = a
        ref, _, path = target.partition("/")
        d = inst(name_of(ref))
        dest = Path(str(d) + "/" + path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        os.chmod(dest, int(opts.get("--mode", "0644"), 8))
        return 0
    if cmd == "exec":
        d = inst(name_of(args[0]))
        if not (d / ".running").exists():
            print("Error: instance is not running", file=sys.stderr)
            return 1
        a, env, cwd = args[1:], {}, "/"
        while a[0] != "--":
            if a[0] == "--cwd":
                cwd = a[1]
            elif a[0] == "--env":
                k, _, v = a[1].partition("=")
                env[k] = v
            a = a[2:]
        argv = [vm_path(d, x) for x in a[1:]]
        if a[1] == "chown":
            return 0
        e = dict(os.environ)
        e.update({k: vm_path(d, v) for k, v in env.items()})
        e["PATH"] = f"{d}/usr/local/bin:{os.environ['FAKE_VM_PATH']}:/usr/bin:/bin"   # never the host's own claude
        Path(vm_path(d, cwd)).mkdir(parents=True, exist_ok=True)
        p = subprocess.Popen(argv, cwd=vm_path(d, cwd), env=e, start_new_session=True)
        (d / ".pids").mkdir(exist_ok=True)
        (d / ".pids" / str(p.pid)).touch()
        rc = p.wait()
        (d / ".pids" / str(p.pid)).unlink(missing_ok=True)
        return 137 if rc < 0 else rc
    print(f"fake incus: unknown command {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
