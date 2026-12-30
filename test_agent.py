"""Loopback integration tests. No credentials or public network required."""

import base64
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import agent
import dock


def wav():
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", ""))
        w.writeframes(bytes(3200))
    return b.getvalue()


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, data):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())

    def do_GET(self):
        self.send(dict(data=[dict(id="demo")]))

    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/speech":
            self.server.calls.append(d)
            if d.get("hold"):
                self.server.started.set()
                self.server.release.wait(15)
                return
            return self.send(wav())
        if "id" not in d:
            return self.send({})
        if d["method"] == "initialize":
            result = dict(protocolVersion="2025-03-26")
        elif d["method"] == "tools/list":
            result = dict(tools=[dict(name="speak")])
        else:
            self.server.calls.append(d["params"])
            result = dict(
                content=[dict(type="audio", data=base64.b64encode(wav()).decode())]
            )
        self.send(dict(jsonrpc="2.0", id=d["id"], result=result))


class Worker(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        patcher = patch.object(Path, "home", return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        srv = self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        srv.calls = []
        srv.started = threading.Event()
        srv.release = threading.Event()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.release.set)
        url = "http://127.0.0.1:" + str(srv.server_port)
        self.p = self.home / "plan.json"
        self.project = self.home / "film.json"
        self.project.write_text("{}")
        self.job = dict(
            id="a",
            kind="remote",
            cents=8,
            role="voice",
            payload={},
            endpoint=url + "/speech",
        )
        self.jobs = [self.job]
        for k, r, t in [("api", "voice", "demo"), ("mcp", "sfx", "speak")]:
            dock.main("add", k, k, url + "/" + k, "-")
            dock.main("bind", k, self.project, r, t)

    def tick(self, action="run", *args):
        self.p.write_text(json.dumps(dict(project="film.json", jobs=self.jobs)))
        return agent.tick(self.p, action, list(args))

    def test_chain(self):
        self.jobs.insert(
            0, dict(id="b", kind="remote", cents=2, role="sfx", payload={}, needs=["a"])
        )
        token = self.tick()["jobs"]["a"]["token"]
        self.tick("approve", token)
        self.assertEqual(self.tick()["jobs"]["a"]["status"], "budget_hold")
        self.tick("budget", "10")
        self.tick("pause")
        self.tick()
        self.assertEqual(self.srv.calls, [])
        self.tick("resume")
        b = self.tick()["jobs"]["b"]
        self.tick("approve", b["token"])
        self.assertEqual(self.tick()["committed"], 10)
        self.assertEqual(self.tick()["jobs"]["b"]["status"], "done")
        self.assertEqual(
            self.srv.calls, [{"model": "demo"}, {"name": "speak", "arguments": {}}]
        )
        self.job["payload"] = {"input": "change"}
        self.assertEqual(self.tick()["jobs"]["a"]["status"], "approval")
        with self.assertRaises(ValueError):
            self.tick("approve", token)
        self.job["needs"] = ["b"]
        with self.assertRaises(ValueError):
            self.tick()

    def test_kill_after_post(self):
        import os

        self.job["payload"] = {"hold": True}
        token = self.tick("budget", "8")["jobs"]["a"]["token"]
        self.tick("approve", token)
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        child = subprocess.Popen(
            [sys.executable, "-B", agent.__file__, "run", str(self.p)], env=env
        )
        try:
            self.assertTrue(self.srv.started.wait(10))
            with self.assertRaises(agent.sqlite3.OperationalError):
                self.tick()
        finally:
            child.kill()
            child.wait()
            self.srv.release.set()
        self.assertIn(token, self.tick()["uncertain"])
        self.assertEqual(self.tick()["committed"], 8)
        self.tick("resolve", token, "3", "test receipt")
        self.assertEqual(self.tick()["committed"], 3)
        self.assertEqual(len(self.srv.calls), 1)

    def test_local_retry(self):
        self.jobs = [dict(id="speech", kind="speech", text="demo")]
        with patch.object(agent, "run_media", side_effect=RuntimeError):
            result = self.tick()["jobs"]["speech"]
        self.assertEqual(result["status"], "failed")
        self.tick("retry", result["token"])

        def fake(job, inputs, tmp, *args):
            tmp.write_bytes(wav())

        with patch.object(agent, "run_media", side_effect=fake) as fn:
            out = self.tick()["jobs"]["speech"]["output"]
            self.tick()
            Path(out).write_bytes(b"bad")
            self.tick()
            self.assertEqual(fn.call_count, 2)


if __name__ == "__main__":
    unittest.main()
