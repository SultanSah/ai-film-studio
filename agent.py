"""Local film worker. Only explicit approval commands enable network jobs."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

import dock
import studio
from review import digest, probe


def require(ok, message):
    if not ok:
        raise ValueError(message)


def run_media(job, inputs, tmp, route, project, revision):
    kind = job["kind"]
    if kind == "preview":
        studio.main("render", project, str(tmp), revision)
    elif kind == "speech":
        # Text is read as data, never interpolated into PowerShell.
        script = """
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Speech
$v=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
 if ($env:FILM_VOICE) {$v.SelectVoice($env:FILM_VOICE)}
 $v.SetOutputToWaveFile($env:FILM_WAV)
 $v.Speak($env:FILM_TEXT)
} finally {$v.Dispose()}
"""
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env=dict(
                os.environ,
                FILM_TEXT=job["text"],
                FILM_WAV=str(tmp),
                FILM_VOICE=job.get("voice", ""),
            ),
            check=True,
            timeout=180,
        )
    elif kind == "mix":
        video, audio = inputs
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-i",
                str(video),
                "-i",
                str(audio),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-af",
                "apad",
                "-shortest",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-movflags",
                "+faststart",
                str(tmp),
            ],
            check=True,
            timeout=600,
        )
        require(probe(video) == probe(tmp), "mixed timeline changed")
    else:
        _, tool, cfg = route
        tmp.write_bytes(dock.discover(cfg, (job.get("endpoint"), tool, job["payload"])))
    stream = (
        "v:0" if kind in ("preview", "mix") or job.get("role") == "video" else "a:0"
    )
    for track in [stream, "a:0"] if kind == "mix" else [stream]:
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-protocol_whitelist",
                "file,pipe",
                "-format_whitelist",
                "wav,mp3,mov,matroska,webm,aac,flac,ogg",
                "-i",
                str(tmp),
                "-map",
                track,
                "-frames",
                "1",
                "-f",
                "null",
                "-",
            ],
            check=True,
            timeout=60,
        )


def load(plan):
    doc = json.loads(plan.read_text("utf-8-sig"))
    project = (plan.parent / doc["project"]).resolve(strict=True)
    jobs = {}
    for j in doc["jobs"]:
        name = j["id"]
        require(
            re.fullmatch("[a-z][a-z0-9_-]{0,47}", name) and name not in jobs,
            "invalid job id",
        )
        kind = j["kind"]
        require(kind in ("mix", "preview", "speech", "remote"), "unknown job")
        deps = j.get("needs", [])
        require(
            isinstance(deps, list) and len(set(deps)) == len(deps),
            "invalid dependencies",
        )
        if kind == "mix":
            require(len(deps) == 2, "mix needs video and audio")
        if kind == "speech":
            require(isinstance(j["text"], str) and j["text"].strip(), "missing text")
        if kind == "remote":
            require(
                j["role"] in ("voice", "video", "music", "sfx")
                and isinstance(j["payload"], dict),
                "invalid role/payload",
            )
            require(
                type(j["cents"]) is int and j["cents"] > 0,
                "positive maximum cents required",
            )
        jobs[name] = j
    order = []
    while len(order) < len(jobs):
        ready = [
            n
            for n, j in jobs.items()
            if n not in order and set(j.get("needs", [])) <= set(order)
        ]
        require(ready, "cycle or missing dependency")
        order.extend(ready)
    return project, [(n, jobs[n]) for n in order]


def tick(plan, action, args):
    project, jobs = load(plan)
    home = Path.home() / ".ai-film-studio" / "runs" / studio.key(str(project))
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    # A separate SQLite write lock survives across journal commits and is
    # automatically released by the OS if the worker is killed.
    lock = sqlite3.connect(home / "lock.db", timeout=1)
    try:
        lock.execute("begin immediate")
        return process(home, project, jobs, action, args)
    finally:
        lock.close()


def process(home, project, jobs, action, args):
    journal = home / "state.json"
    state = (
        json.loads(journal.read_text())
        if journal.exists()
        else dict(limit=0, paid={}, records={}, paused=False)
    )
    records = state["records"]
    paid = state["paid"]

    def save():
        temp = home / "state.tmp"
        with temp.open("w") as f:
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, journal)

    for rec in records.values():
        if rec["status"] == "running":
            rec["status"] = "uncertain" if rec["remote"] else "pending"
    save()
    if action == "budget":
        limit = int(args[0])
        require(limit >= sum(paid.values()), "below committed amount")
        state["limit"] = limit
    if action in ("pause", "resume"):
        state["paused"] = action == "pause"
    if action == "resolve":
        token, cost, note = args
        r = records[token]
        require(
            r["status"] == "uncertain" and int(cost) >= 0 and note.strip(),
            "check provider receipt",
        )
        paid[token] = int(cost)
        r.update(status="closed", receipt=note)
    save()
    results = {}
    outputs = {}
    matched = False
    pending = [k for k, v in records.items() if v["status"] == "uncertain"]
    for name, j in jobs:
        kind = j["kind"]
        remote = kind == "remote"
        deps = j.get("needs", [])
        if not all(d in outputs for d in deps):
            results[name] = dict(status="blocked")
            continue
        route = None
        revision = None
        if kind == "preview":
            try:
                info = studio.main("status", project)
            except Exception as error:
                results[name] = dict(status="source_error", error=type(error).__name__)
                continue
            if "qc" not in info["approved"]:
                results[name] = dict(status="review", ready=info["ready"])
                continue
            revision = info["tasks"]["qc"]["revision"]
        if remote:
            try:
                route = dock.binding(project, j["role"])
                url, protocol, _ = route[2]
                if protocol == "api":
                    dock.check_url(j["endpoint"])
                    require(
                        dock.urlsplit(url)[:2] == dock.urlsplit(j["endpoint"])[:2],
                        "origin",
                    )
            except Exception:
                results[name] = dict(status="check_binding")
                continue
        token = studio.key(
            [str(project), j, route, revision, [outputs[d][:2] for d in deps]]
        )
        r = records.setdefault(
            token,
            dict(status="approval" if remote else "pending", remote=remote, name=name),
        )
        if remote:
            r["target"] = [
                route[0],
                route[1],
                route[2][0],
                j.get("endpoint"),
                j["cents"],
            ]
        if action in ("approve", "retry", "revoke") and args == [token]:
            matched = True
            if action == "revoke":
                require(remote and r["status"] == "pending", "only queued remote jobs")
                r["status"] = "approval"
            elif action == "approve":
                require(r["status"] == "approval" and remote, "not awaiting approval")
                r["status"] = "pending"
            else:
                require(
                    not remote and r["status"] == "failed", "only failed local jobs"
                )
                r["status"] = "pending"
        if r["status"] == "done":
            out = home / r["file"]
            if not out.is_file() or digest(out) != r["sha"]:
                r["status"] = "lost" if remote else "pending"
        status = r["status"]
        if (
            status == "pending"
            and remote
            and (pending or sum(paid.values()) + j["cents"] > state["limit"])
        ):
            status = "uncertain_hold" if pending else "budget_hold"
        if action == "run" and not state["paused"] and status == "pending":
            suffix = {
                "preview": ".mp4",
                "mix": ".mp4",
                "speech": ".wav",
                "remote": ".media",
            }[kind]
            out = home / (uuid.uuid4().hex + suffix)
            r.update(status="running", file=out.name)
            if remote:
                paid[token] = j["cents"]
            save()
            try:
                run_media(
                    j, [outputs[d][2] for d in deps], out, route, str(project), revision
                )
                r.update(status="done", sha=digest(out))
                r.pop("error", None)
            except Exception as e:
                r.update(
                    status="uncertain" if remote else "failed", error=type(e).__name__
                )
                if remote:
                    pending.append(token)
                elif out.exists():
                    out.unlink()
            save()
            status = r["status"]
        results[name] = dict(r, token=token, status=status)
        if status == "done":
            outputs[name] = (token, r["sha"], home / r["file"])
            results[name]["output"] = str(outputs[name][2])
    require(action not in ("approve", "retry", "revoke") or matched, "stale job")
    save()
    return dict(
        jobs=results,
        paused=state["paused"],
        limit=state["limit"],
        committed=sum(paid.values()),
        uncertain={k: records[k] for k in pending},
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices="status run watch pause resume budget approve revoke retry resolve".split(),
    )
    p.add_argument("plan", type=Path)
    p.add_argument("args", nargs="*")
    a = p.parse_args()
    previous = None
    while True:
        result = tick(
            a.plan.resolve(), "run" if a.action == "watch" else a.action, a.args
        )
        if result != previous:
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
        if (
            a.action != "watch"
            or result["paused"]
            or all(x["status"] == "done" for x in result["jobs"].values())
        ):
            break
        previous = result
        time.sleep(5)


if __name__ == "__main__":
    main()
