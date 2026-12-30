"""Personal model discovery and synchronous dispatch."""

import json
import os
import re
import sqlite3
import sys
import urllib.request as http
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit


class Direct(http.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def check_url(url):
    u = urlsplit(url)
    if (
        not u.hostname
        or u.username is not None
        or u.query
        or u.fragment
        or (
            u.scheme != "https"
            and not (
                u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")
            )
        )
    ):
        raise ValueError("HTTPS or local HTTP, no embedded credentials or query")


def discover(cfg, call=None):
    url, kind, env = cfg
    check_url(url)
    headers = {"Accept": "application/json, text/event-stream"}
    if env != "-":
        if not os.environ.get(env):
            raise ValueError("missing credential")
        headers["Authorization"] = "Bearer " + os.environ[env]
    session = None

    def request(method=None, params=None, num=1):
        nonlocal session
        body = None
        if method:
            msg = dict(jsonrpc="2.0", method=method, params=params or {})
            if num:
                msg["id"] = num
            body = json.dumps(msg).encode()
            headers["Content-Type"] = "application/json"
        req = http.Request(url, body, headers)
        with http.build_opener(http.ProxyHandler({}), Direct()).open(
            req, timeout=10
        ) as r:
            if not num:
                return
            session = r.headers.get("Mcp-Session-Id", session)
            if r.headers.get_content_type() == "text/event-stream":
                for _ in range(200):
                    line = r.readline(65537)
                    if not line:
                        break
                    if line.startswith(b"data:"):
                        event = json.loads(line[5:])
                        if event.get("id") == num:
                            return event["result"]
                raise ValueError("missing result")
            data = json.loads(r.read(2097152))
            if not method:
                return data["data"]
            if data.get("id") != num:
                raise ValueError("response id")
            return data["result"]

    if call and kind == "api":
        endpoint, tool, payload = call
        check_url(endpoint)
        if (
            urlsplit(endpoint).netloc != urlsplit(url).netloc
            or urlsplit(endpoint).scheme != urlsplit(url).scheme
        ):
            raise ValueError("different origin")
        headers.update(
            {
                "Content-Type": "application/json",
                "Accept": "audio/*, video/*, application/octet-stream",
            }
        )
        req = http.Request(
            endpoint,
            json.dumps(dict(payload, model=tool), allow_nan=False).encode(),
            headers,
        )
        with http.build_opener(http.ProxyHandler({}), Direct()).open(
            req, timeout=120
        ) as r:
            if r.status != 200:
                raise ValueError("not synchronous")
            data = r.read(67108865)
            if not 0 < len(data) <= 67108864:
                raise ValueError("size")
            return data
    if kind == "api":
        return [x["id"] for x in request()]
    version = "2025-03-26"
    init = request(
        "initialize",
        dict(
            protocolVersion=version,
            capabilities={},
            clientInfo=dict(name="studio", version="1.0"),
        ),
    )
    if session:
        headers["Mcp-Session-Id"] = session
    headers["MCP-Protocol-Version"] = init["protocolVersion"]
    request("notifications/initialized", num=None)
    if call:
        import base64

        _, tool, payload = call
        result = request("tools/call", dict(name=tool, arguments=payload), num=2)
        if result.get("isError"):
            raise ValueError("tool failure")
        item = result["content"][0]
        blob = item["resource"]["blob"] if item["type"] == "resource" else item["data"]
        return base64.b64decode(blob, validate=True)
    return [x["name"] for x in request("tools/list", num=2)["tools"]]


def binding(project, role):
    with (
        closing(sqlite3.connect(Path.home() / ".ai-film-studio" / "dock.db")) as db,
        db,
    ):
        row = db.execute(
            "select r.name,tool,r.cfg from routes r join profiles p on r.name=p.name and r.cfg=p.cfg where project=? and role=?",
            (str(project), role),
        ).fetchone()
        if not row:
            raise ValueError("bind role first")
        return [row[0], row[1], json.loads(row[2])]


def main(cmd, *a):
    home = Path.home() / ".ai-film-studio"
    home.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(home / "dock.db")) as db, db:
        db.execute(
            "create table if not exists profiles(name text primary key,cfg text)"
        )
        db.execute(
            "create table if not exists routes(project,role,name,tool,cfg,primary key(project,role))"
        )
        if cmd == "list":
            return db.execute("select name from profiles").fetchall()
        if cmd == "routes":
            return db.execute(
                "select role,r.name,tool from routes r join profiles p on r.name=p.name and r.cfg=p.cfg where project=?",
                (str(Path(a[0]).resolve()),),
            ).fetchall()
        name, *args = a
        if cmd == "add":
            kind, url, env = args
            check_url(url)
            if kind not in ("api", "mcp") or not re.fullmatch(r"-|[A-Za-z_]\w*", env):
                raise ValueError("profile")
            db.execute(
                "insert or replace into profiles values(?,?)",
                (name, json.dumps([url, kind, env])),
            )
            return name
        cfg = db.execute("select cfg from profiles where name=?", (name,)).fetchone()[0]
        if cmd not in ("test", "bind"):
            raise ValueError(cmd)
        tools = discover(json.loads(cfg))
        if cmd == "test":
            return tools
        project, role, tool = args
        if role not in ("video", "voice", "sfx", "music") or tool not in tools:
            raise ValueError("role/tool")
        db.execute(
            "insert or replace into routes values(?,?,?,?,?)",
            (str(Path(project).resolve()), role, name, tool, cfg),
        )
        return [role, name, tool]


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:]), ensure_ascii=False))
