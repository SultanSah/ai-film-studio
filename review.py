"""Frame-accurate cut evidence and declared continuity checks."""

import hashlib
import json
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

FIELDS = "subject costume prop direction light action".split()


def probe(path):
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,avg_frame_rate,nb_read_frames",
            "-of",
            "json",
            str(path),
        ]
    )
    v = json.loads(raw)["streams"][0]
    return [
        v["width"],
        v["height"],
        str(Fraction(v["avg_frame_rate"])),
        int(v["nb_read_frames"]),
        str(Fraction(v["r_frame_rate"])),
    ]


def digest(p):
    with open(p, "rb") as f:
        h = hashlib.sha256()
        for block in iter(lambda: f.read(1048576), b""):
            h.update(block)
        return h.hexdigest()


def inspect(src, folder):
    src = Path(src).resolve()
    d = json.loads(src.read_text("utf-8-sig"))
    shots = d["shots"]
    fps = str(Fraction(str(d["fps"])))
    if not shots or Fraction(fps) <= 0:
        raise ValueError("empty timeline")
    out = Path(folder).resolve()
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    start = 0
    for i, s in enumerate(shots):
        for edge in ("head", "tail"):
            if any(
                not isinstance(s[edge].get(k), str) or not s[edge][k].strip()
                for k in FIELDS
            ):
                raise ValueError((i, edge, FIELDS))
        p = (src.parent / s["file"]).resolve(strict=True)
        if not p.is_file():
            raise ValueError(p)
        h = digest(p)
        n = s["frames"]
        if (
            type(n) != int
            or n < 1
            or probe(p) != [d["width"], d["height"], fps, n, fps]
        ):
            raise ValueError(("spec", i, probe(p)))
        stem = out / h
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(p),
                "-vf",
                f"select=eq(n\\,0)+eq(n\\,{n - 1})",
                "-fps_mode",
                "vfr",
                str(stem) + "-%d.png",
            ],
            check=True,
        )
        if digest(p) != h:
            raise ValueError("media changed")
        rows.append(
            dict(
                id=i + 1,
                start=start,
                end=start + n,
                sha=h,
                file=str(p),
                spec=s,
                first=str(stem) + "-1.png",
                last=str(stem) + ("-2.png" if n > 1 else "-1.png"),
            )
        )
        start += n
    cuts = []
    for a, b in zip(rows, rows[1:]):
        x, y = a["spec"]["tail"], b["spec"]["head"]
        cuts.append(
            dict(
                after=a["id"],
                frame=b["start"],
                images=[a["last"], b["first"]],
                flags={k: [x[k], y[k]] for k in FIELDS if x[k] != y[k]},
            )
        )
    return dict(
        fps=fps,
        width=d["width"],
        height=d["height"],
        frames=start,
        shots=rows,
        cuts=cuts,
    )


if __name__ == "__main__":
    print(json.dumps(inspect(*sys.argv[1:]), ensure_ascii=False, indent=2))
