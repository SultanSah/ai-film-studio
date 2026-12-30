"""Local production controller. Run with python -B."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path

sys.dont_write_bytecode = True
import dock
from review import digest, inspect, probe


def key(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def run(db, home, cmd, *a):
    db.execute("begin immediate")
    db.execute("create table if not exists state(id primary key,data)")
    row = db.execute("select data from state").fetchone()
    state = (
        json.loads(row[0])
        if row
        else dict(skills={}, learning=False, history=[], projects={})
    )
    skills = state["skills"]
    hist = state["history"]
    if cmd == "add":
        role, path = a
        p = Path(path).resolve(strict=True)
        if p.name != "SKILL.md" or not role.strip():
            raise ValueError("role SKILL.md")
        skills.setdefault(role, {})[str(p)] = digest(p)
        result = str(p)
    elif cmd == "remove":
        del skills[a[0]][str(Path(a[1]).resolve())]
        result = True
    elif cmd == "learn":
        state["learning"] = {"on": True, "off": False}[a[0]]
        result = state["learning"]
    elif cmd == "undo":
        result = hist.pop()
    elif cmd == "rank":
        role = a[0]

        def score(h):
            return (
                sum(v for r, k, v in hist if k == h and r == role)
                if state["learning"]
                else 0
            )

        result = sorted(
            [
                (score(h), p)
                for p, h in skills.get(role, {}).items()
                if Path(p).is_file() and digest(p) == h
            ],
            reverse=True,
        )
    else:
        src = Path(a[0]).resolve(strict=True)
        project = state["projects"].setdefault(str(src), dict(done={}, events=[]))
        done = project["done"]
        manifest = json.loads(src.read_text("utf-8-sig"))
        report = project.get("timeline")
        if (
            not report
            or manifest != project.get("manifest")
            or any(
                str((src.parent / s["spec"]["file"]).resolve()) != s["file"]
                or digest(s["file"]) != s["sha"]
                or any(not Path(s[k]).is_file() for k in ("first", "last"))
                for s in report["shots"]
            )
        ):
            report = inspect(src, home / "evidence" / key(str(src)))
            project["manifest"] = manifest
        shots = report["shots"]
        routes = {r: [name, t] for r, name, t in dock.main("routes", src)}
        tasks = {}

        def task(name, deps, data, flags=None):
            sig = key([data, [tasks[x]["revision"] for x in deps]])
            if done.get(name, {}).get("revision") != sig:
                done.pop(name, None)
            tasks[name] = dict(revision=sig, needs=deps, flags=flags or {})

        task(
            "brief",
            [],
            [report[x] for x in ("fps", "width", "height")] + [manifest["brief"]],
        )
        ids = []
        for shot in shots:
            name = "shot" + str(shot["id"])
            task(name, ["brief"], shot)
            ids.append(name)
        cuts = []
        for i, c in enumerate(report["cuts"]):
            name = "cut" + str(i + 1)
            task(name, ids[i : i + 2], c, c["flags"])
            cuts.append(name)
        task("edit", ids + cuts, report["frames"])
        for role in ("voice", "sfx", "music", "subtitles"):
            task(role, ["edit"], routes.get(role))
        task("qc", ["voice", "sfx", "music", "subtitles"], None)
        for x in list(done):
            if x not in tasks:
                del done[x]

        def ready(x):
            return x not in done and all(y in done for y in tasks[x]["needs"])

        if cmd in ("accept", "return", "rework"):
            x, rev, note, *used = a[1:]
            if (
                not note.strip()
                or rev != tasks[x]["revision"]
                or (not ready(x) and x not in done)
            ):
                raise ValueError("blocked or stale")
            event = dict(task=x, revision=rev, decision=cmd, note=note)
            if used:
                role = "shot" if x in ids else "cut" if x in cuts else x
                p = str(Path(used[0]).resolve())
                h = skills[role][p]
                if digest(p) != h:
                    raise ValueError("review modified skill")
                event["skill"] = p
                if state["learning"]:
                    hist.append(
                        [role, h, {"accept": 1, "return": -2, "rework": -1}[cmd]]
                    )
            if cmd == "accept":
                if x in done:
                    raise ValueError("already approved")
                done[x] = event
            else:
                invalid = {x}
                for t, v in tasks.items():
                    if invalid.intersection(v["needs"]):
                        invalid.add(t)
                for t in invalid:
                    done.pop(t, None)
            project["events"].append(event)
        elif cmd == "render":
            if len(a) > 2 and a[2] != tasks["qc"]["revision"]:
                raise ValueError("revision changed")
            if "qc" not in done:
                raise ValueError("pending review")
            dest = Path(a[1]).resolve()
            if dest.exists() or dest.suffix.lower() != ".mp4":
                raise ValueError("new mp4 required")
            tmp = dest.with_name(uuid.uuid4().hex + ".mp4")
            args = ["ffmpeg", "-v", "error", "-nostdin"]
            for shot in shots:
                args += ["-i", shot["file"]]
            chain = "".join(
                f"[{i}:v]setpts=PTS-STARTPTS[v{i}];" for i in range(len(ids))
            )
            chain += (
                "".join(f"[v{i}]" for i in range(len(ids)))
                + f"concat=n={len(ids)}:v=1:a=0[out]"
            )
            try:
                subprocess.run(
                    args
                    + [
                        "-filter_complex",
                        chain,
                        "-map",
                        "[out]",
                        "-r",
                        report["fps"],
                        "-c:v",
                        "libx264",
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        str(tmp),
                    ],
                    check=True,
                )
                if probe(tmp) != [
                    report[k] for k in ("width", "height", "fps", "frames", "fps")
                ] or any(digest(s["file"]) != s["sha"] for s in shots):
                    raise ValueError("render verification failed")
                os.link(tmp, dest)
                project["events"].append(dict(preview=str(dest), sha=digest(dest)))
            finally:
                tmp.unlink(missing_ok=True)
        elif cmd != "status":
            raise ValueError(cmd)
        project["timeline"] = report
        result = dict(
            tasks=tasks,
            ready=[x for x in tasks if ready(x)],
            approved=list(done),
            routes=routes,
            timeline=report,
            events=project["events"],
        )
    db.execute("insert or replace into state values(1,?)", (json.dumps(state),))
    return result


def main(*args):
    home = Path.home() / ".ai-film-studio"
    home.mkdir(mode=0o700, exist_ok=True)
    with closing(sqlite3.connect(home / "producer.db", timeout=60)) as db, db:
        return run(db, home, *args)


if __name__ == "__main__":
    print(json.dumps(main(*sys.argv[1:]), ensure_ascii=False, indent=2))
