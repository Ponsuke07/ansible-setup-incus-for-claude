"""In-memory stand-in for the parts of the Forgejo API that tix.py uses (tests only)."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

TOKENS = {"admin-token": "admin", "bot-token": "claude-bot", "human-token": "alice",
          "other-token": "mallory"}


class State:
    def __init__(self, org):
        self.org = org
        self.labels = []          # org labels
        self.teams = []
        self.issues = {}          # (repo, n) -> issue
        self.comments = {}        # (repo, n) -> [comment]
        self.timeline = {}        # (repo, n) -> [event] (label changes and comments, as Forgejo)
        self.pulls = {}           # (repo, n) -> pull request (made by the test; GET and PATCH)
        self.next_id = 1
        self.lock = threading.Lock()
        self.faults = []          # [method, path regex, calls to let through, calls to fail]

    def nid(self):
        self.next_id += 1
        return self.next_id


def make_handler(st):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, obj=None):
            raw = json.dumps(obj).encode() if obj is not None else b""
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def handle_any(self, method):
            user = TOKENS.get(self.headers.get("Authorization", "").removeprefix("token "))
            if not user:
                return self.reply(401, {"message": "unauthorized"})
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            p = u.path.removeprefix("/api/v1")
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            with st.lock:
                for f in st.faults:
                    if f[0] == method and re.fullmatch(f[1], p) and f[3] > 0:
                        if f[2] > 0:
                            f[2] -= 1
                        else:
                            f[3] -= 1
                            return self.reply(500, {"message": "injected fault"})
                return self.route(method, p, q, body, user)

        def label_event(self, label, added, user):
            # as Forgejo: a label change is a timeline entry of type "label", body "1" when added
            return {"id": st.nid(), "type": "label", "label": label, "body": "1" if added else "",
                    "user": {"login": user}}

        @staticmethod
        def page(items, q):
            if "page" not in q:
                return items
            lim, page = int(q.get("limit", 50)), int(q["page"])
            return items[(page - 1) * lim:page * lim]

        def label_objs(self, ids):
            return [l for l in st.labels if l["id"] in ids]

        def route(self, m, p, q, body, user):
            org = re.escape(st.org)
            if m == "GET" and p == "/user":
                return self.reply(200, {"login": user})
            if re.fullmatch(f"/orgs/{org}/labels", p):
                if m == "GET":
                    return self.reply(200, st.labels)
                if user != "admin":
                    return self.reply(403)
                # as Forgejo 17: is_archived is ignored on create (only PATCH sets it)
                lab = dict(body, id=st.nid(), is_archived=False)
                st.labels.append(lab)
                return self.reply(201, lab)
            ml = re.fullmatch(f"/orgs/{org}/labels/(\\d+)", p)
            if ml and m == "PATCH":
                if user != "admin":
                    return self.reply(403)
                lab = next(l for l in st.labels if l["id"] == int(ml.group(1)))
                lab.update(body)
                return self.reply(200, lab)
            if re.fullmatch(f"/orgs/{org}/teams", p):
                if user != "admin":
                    return self.reply(403)
                if m == "GET":
                    return self.reply(200, st.teams)
                t = dict(body, id=st.nid(), members=[])
                st.teams.append(t)
                return self.reply(201, t)
            mt = re.fullmatch(r"/teams/(\d+)", p)
            if mt and m == "PATCH":
                t = next(t for t in st.teams if t["id"] == int(mt[1]))
                t.update(body)
                return self.reply(200, t)
            mt = re.fullmatch(r"/teams/(\d+)/members/([\w-]+)", p)
            if mt and m == "PUT":
                next(t for t in st.teams if t["id"] == int(mt[1]))["members"].append(mt[2])
                return self.reply(204)
            mp = re.fullmatch(f"/repos/{org}/([\\w.-]+)/pulls/(\\d+)", p)
            if mp:
                pr = st.pulls.get((mp[1], int(mp[2])))
                if pr is None:
                    return self.reply(404, {"message": "no pull request"})
                if m == "PATCH":
                    pr.update(body)
                return self.reply(200, pr)
            mr = re.fullmatch(f"/repos/{org}/([\\w.-]+)/issues(?:/(\\d+))?(/labels|/comments|/timeline)?", p)
            if not mr:
                return self.reply(404, {"message": p})
            repo, num, sub = mr[1], mr[2] and int(mr[2]), mr[3]
            if num is None:
                if m == "GET":
                    out = [i for (r, _), i in st.issues.items() if r == repo and i["state"] == q.get("state", "open")]
                    lim, page = int(q.get("limit", 50)), int(q.get("page", 1))
                    out = out[(page - 1) * lim:page * lim]
                    # like Forgejo 11: the labels filter has no effect for org labels
                    return self.reply(200, out)
                n = 1 + max([k[1] for k in st.issues if k[0] == repo] or [0])
                iss = {"number": n, "title": body["title"], "body": body.get("body", ""), "state": "open",
                       "labels": self.label_objs(body.get("labels", [])), "user": {"login": user},
                       "html_url": f"http://forgejo/{st.org}/{repo}/issues/{n}"}
                st.issues[(repo, n)] = iss
                st.comments[(repo, n)] = []
                st.timeline[(repo, n)] = [self.label_event(l, True, user) for l in iss["labels"]]
                return self.reply(201, iss)
            iss = st.issues.get((repo, num))
            if not iss:
                return self.reply(404)
            if sub is None and m == "GET":
                return self.reply(200, iss)
            if sub is None and m == "PATCH":
                iss.update({k: v for k, v in body.items() if k in ("state", "title", "body")})
                return self.reply(201, iss)
            if sub == "/labels" and m == "PUT":
                ids = body["labels"]
                # exclusive scoped labels: keep only the last one of a scope
                seen, keep = {}, []
                for l in self.label_objs(ids):
                    sc = l["name"].rsplit("/", 1)[0] if l.get("exclusive") and "/" in l["name"] else None
                    if sc:
                        seen[sc] = l
                    else:
                        keep.append(l)
                old = {l["name"] for l in iss["labels"]}
                iss["labels"] = keep + list(seen.values())
                new = {l["name"] for l in iss["labels"]}
                for l in st.labels:
                    if (l["name"] in new) != (l["name"] in old):
                        st.timeline[(repo, num)].append(self.label_event(l, l["name"] in new, user))
                return self.reply(200, iss["labels"])
            if sub == "/timeline" and m == "GET":
                return self.reply(200, self.page(st.timeline[(repo, num)], q))
            if sub == "/comments":
                if m == "GET":
                    return self.reply(200, self.page(st.comments[(repo, num)], q))
                c = {"id": st.nid(), "body": body["body"], "user": {"login": user}}
                st.comments[(repo, num)].append(c)
                st.timeline[(repo, num)].append(dict(c, type="comment"))
                return self.reply(201, c)
            return self.reply(405)

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

        def do_PUT(self):
            self.handle_any("PUT")

        def do_PATCH(self):
            self.handle_any("PATCH")

    return H


def serve(org):
    st = State(org)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(st))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, st
