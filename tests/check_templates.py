#!/usr/bin/env python3
"""Parse the Jinja2 templates under roles/*/templates and report syntax errors.

ansible-lint and ansible-playbook --syntax-check do not inspect the contents of
template files, so make lint calls this script to fill the gap.
It does not check whether variables are defined (i.e. whether templates render).

Usage: python3 tests/check_templates.py  (run from the repository root)
"""
import glob
import sys

import jinja2

# Match the extensions Ansible enables ({% do %}, {% break %} / {% continue %})
env = jinja2.Environment(extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"])

files = sorted(glob.glob("roles/*/templates/**/*.j2", recursive=True))
errors = 0
for path in files:
    try:
        with open(path, encoding="utf-8") as f:
            env.parse(f.read(), filename=path)
    except jinja2.TemplateSyntaxError as e:
        errors += 1
        print(f"{path}:{e.lineno}: {e.message}", file=sys.stderr)

print(f"{len(files)} template(s) checked, {errors} error(s)")
sys.exit(1 if errors else 0)
