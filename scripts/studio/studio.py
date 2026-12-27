#!/usr/bin/env python3
"""Production toolkit for the JARVIS video team.

Keeps one folder per video under storage/studio/<id>/ (git-ignored: this
repository may be public) and does the work that must be repeatable: budgets,
narration, rendering, technical checks, quality sign-off and release records.

Needs only the standard library and ffmpeg. Narration also needs edge-tts:
    uv run --no-project --with edge-tts==7.3.1 python scripts/studio/studio.py voice <id>
"""

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: agents run one at a time there.
    fcntl = None

ROOT = Path(__file__).resolve().parents[2]
STUDIO = Path(os.environ.get("STUDIO_DIR", ROOT / "storage" / "studio"))
FONTS = ROOT / "resource" / "fonts"
# These songs were taken from YouTube videos (see README), so they are not
# cleared for publication.
UNLICENSED_MUSIC = ROOT / "resource" / "songs"

STAGES = [
    "research", "script", "direction", "visuals", "voiceover",
    "sound", "edit", "packaging", "quality", "owner_review", "publish",
]
STATES = ["pending", "in_progress", "done", "blocked", "needs_rework"]
SERVICES = ["higgsfield", "vidiq", "invideo"]
SIZES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}
FPS = 30
SCENE_GAP = 0.35
IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
PACKED = ["*.json", "*.md", "voice/*.json", "final/*", "review/*"]


class StudioError(Exception):
    """A problem the caller can fix; shown without a traceback."""


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def folder(pid):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,60}", pid):
        raise StudioError("Use a lowercase id with letters, digits and hyphens.")
    return STUDIO / pid


def load(pid):
    path = folder(pid) / "production.json"
    if not path.is_file():
        raise StudioError(f"No production '{pid}'. Run: studio.py status")
    return json.loads(path.read_text(encoding="utf-8"))


def save(prod):
    path = folder(prod["id"]) / "production.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    prod["updated"] = now()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(prod, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


@contextmanager
def editing(pid):
    """Load, change and save one record while other agents wait their turn."""
    load(pid)
    with open(folder(pid) / ".lock", "w") as handle:
        if fcntl:
            fcntl.flock(handle, fcntl.LOCK_EX)
        prod = load(pid)
        yield prod
        save(prod)


def sha256(path):
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def run(cmd):
    result = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, check=False)
    if result.returncode:
        raise StudioError(f"{cmd[0]} failed:\n{result.stderr[-1500:]}")
    return result


def probe(path):
    out = run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path])
    return json.loads(out.stdout)


def duration_of(path):
    return float(probe(path)["format"]["duration"])


def master_path(pid):
    return folder(pid) / "final" / "master.mp4"


# --- records ---------------------------------------------------------------

def cmd_new(a):
    if (folder(a.id) / "production.json").exists():
        raise StudioError(f"Production '{a.id}' already exists.")
    for sub in ("assets", "voice", "final", "review"):
        (folder(a.id) / sub).mkdir(parents=True, exist_ok=True)
    save({
        "id": a.id, "title": a.title, "format": a.format, "created": now(),
        "status": "in_production",
        "budget": dict.fromkeys(SERVICES, 0), "spent": dict.fromkeys(SERVICES, 0),
        "spending": [], "stages": {s: {"state": "pending"} for s in STAGES},
    })
    print(f"Created {folder(a.id)}")


def cmd_status(a):
    if a.id:
        print(json.dumps(load(a.id), indent=2, ensure_ascii=False))
        return
    found = sorted(STUDIO.glob("*/production.json"))
    if not found:
        print("No productions on this machine. Restore one with: studio.py restore <zip>")
    for path in found:
        p = json.loads(path.read_text(encoding="utf-8"))
        done = sum(s["state"] == "done" for s in p["stages"].values())
        stuck = [n for n, s in p["stages"].items() if s["state"] in ("blocked", "needs_rework")]
        money = ", ".join(f"{k} {p['spent'][k]:g}/{v:g}" for k, v in p["budget"].items() if v)
        print(f"{p['id']}: {p['status']}, {done}/{len(STAGES)} stages, "
              f"credits {money or 'none approved'}"
              + (f", attention: {', '.join(stuck)}" if stuck else ""))


def cmd_stage(a):
    with editing(a.id) as prod:
        if a.stage == "quality" and a.state == "done":
            raise StudioError("Quality is only completed by: studio.py qc <id> --verdict pass")
        if a.stage == "publish" and a.state == "done":
            raise StudioError("Publishing is only completed by: studio.py published <id> --url ...")
        prod["stages"][a.stage] = {"state": a.state, "note": a.note, "at": now()}
    print(f"{a.stage}: {a.state}")


def cmd_budget(a):
    """Reached only after the owner confirms the prompt raised by the gate."""
    if a.credits < 0:
        raise StudioError("Credits cannot be negative.")
    with editing(a.id) as prod:
        prod["budget"][a.service] = a.credits
    print(f"{a.service} budget: {a.credits:g} credits")


def cmd_spend(a):
    """Reserve credits before a paid call, so parallel agents cannot overspend."""
    if a.credits <= 0:
        raise StudioError("Credits must be more than zero.")
    with editing(a.id) as prod:
        left = prod["budget"][a.service] - prod["spent"][a.service]
        if a.credits > left:
            raise StudioError(f"Over budget: {a.credits:g} needed, {left:g} left on {a.service}. "
                              "Ask JARVIS; do not make the call.")
        prod["spent"][a.service] += a.credits
        prod["spending"].append({"service": a.service, "credits": a.credits, "for": a.what, "at": now()})
    print(f"Reserved {a.credits:g}. Left on {a.service}: {left - a.credits:g}")


# --- narration -------------------------------------------------------------

async def _speak(text, voice, rate, out):
    import edge_tts

    error = None
    for attempt in range(6):  # Some voices of the free service fail now and then.
        audio, words = bytearray(), []
        try:
            stream = edge_tts.Communicate(
                text, voice, rate=rate, boundary="WordBoundary",
                proxy=os.environ.get("HTTPS_PROXY"),
            ).stream()
            async for part in stream:
                if part["type"] == "audio":
                    audio.extend(part["data"])
                else:
                    words.append({"text": part["text"], "start": part["offset"] / 1e7,
                                  "end": (part["offset"] + part["duration"]) / 1e7})
            out.write_bytes(bytes(audio))
            out.with_suffix(".json").write_text(
                json.dumps(words, ensure_ascii=False), encoding="utf-8")
            return
        except Exception as exc:  # noqa: BLE001 - any failure of the service is retried
            error = exc
            await asyncio.sleep(1 + attempt)
    raise StudioError(f"Voice {voice} failed 6 times ({type(error).__name__}). Try another voice.")


def cmd_voice(a):
    """Narrate every scene of edit.json that has text and no voice file yet."""
    try:
        import edge_tts  # noqa: F401
    except ImportError:
        raise StudioError("Run with: uv run --no-project --with edge-tts==7.3.1 python "
                          "scripts/studio/studio.py voice <id>") from None
    base = folder(a.id)
    path = base / "edit.json"
    edit = read_edit(a.id)
    todo = [(i, s) for i, s in enumerate(edit["scenes"], 1)
            if s.get("text") and (a.redo or not s.get("voice"))]

    async def everything():
        turns = asyncio.Semaphore(2)

        async def one(i, scene):
            async with turns:
                await _speak(scene["text"], a.voice, a.rate, base / "voice" / f"{i:02d}.mp3")
        await asyncio.gather(*(one(i, s) for i, s in todo))

    (base / "voice").mkdir(exist_ok=True)
    asyncio.run(everything())
    for i, scene in todo:
        scene["voice"] = f"voice/{i:02d}.mp3"
    path.write_text(json.dumps(edit, indent=2, ensure_ascii=False), encoding="utf-8")
    total = sum(duration_of(base / s["voice"]) for s in edit["scenes"] if s.get("voice"))
    print(f"Narrated {len(todo)} scenes, {total:.1f}s of speech in total")


# --- editing ---------------------------------------------------------------

def read_edit(pid):
    path = folder(pid) / "edit.json"
    if not path.is_file():
        raise StudioError(f"Missing {path}")
    edit = json.loads(path.read_text(encoding="utf-8"))
    if not edit.get("scenes"):
        raise StudioError("edit.json needs at least one scene.")
    return edit


def asset(base, name):
    path = (base / name).resolve()
    if path.is_relative_to(UNLICENSED_MUSIC.resolve()):
        raise StudioError("resource/songs is not licensed for publication. "
                          "Use generated or licensed music.")
    if not path.is_file():
        raise StudioError(f"Missing file: {name}")
    return path


def caption_font(text, chosen):
    if chosen:
        return chosen
    if re.search(r"[\u0900-\u097f]", text):
        return "Noto Sans Devanagari"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "Microsoft YaHei"
    if re.search(r"[\u0590-\u08ff\u0a00-\u0eff\u3040-\u30ff\uac00-\ud7af]", text):
        raise StudioError("No bundled caption font covers this script. Add a font to "
                          "resource/fonts and set caption_font, or set captions to false.")
    return "Be Vietnam Pro"


def speech_length(base, scene):
    """Length of the spoken words, without the silence some voices add at the end."""
    path = asset(base, scene["voice"])
    length, timing = duration_of(path), path.with_suffix(".json")
    words = json.loads(timing.read_text(encoding="utf-8")) if timing.is_file() else []
    return min(length, words[-1]["end"] + 0.1) if words else length


def scene_words(base, scene, length):
    """Word timings: from the narration when known, otherwise spread by length."""
    timing = (base / scene["voice"]).with_suffix(".json")
    if timing.is_file():
        words = json.loads(timing.read_text(encoding="utf-8"))
        if words:
            return words
    tokens = scene["text"].split()
    total, at, words = sum(len(t) + 1 for t in tokens), 0.0, []
    for token in tokens:
        span = length * (len(token) + 1) / total
        words.append({"text": token, "start": at, "end": at + span})
        at += span
    return words


def ass_time(seconds):
    cs = max(0, round(seconds * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def write_captions(path, groups, size, font):
    width, height = size
    scale = min(width, height) / 1080
    vertical = height > width
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV",
        f"Style: Cap,{font},{round((124 if vertical else 76) * scale)},&H00FFFFFF,&H00000000,"
        f"&H80000000,-1,1,{5 * scale:.1f},{2 * scale:.1f},2,{round(width * .1)},"
        f"{round(width * .1)},{round(height * (.27 if vertical else .08))}",
        "", "[Events]", "Format: Layer, Start, End, Style, Text",
    ]
    for start, end, text in groups:
        text = re.sub(r"[{}\\]", "", text)
        lines.append(f"Dialogue: 0,{ass_time(start)},{ass_time(end)},Cap,{text}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def caption_groups(words, offset, scene_end, most=3):
    groups = []
    count = math.ceil(len(words) / most)
    # Spread words evenly so no caption is left with a single trailing word.
    edges = [round(n * len(words) / count) for n in range(count + 1)]
    for i, j in zip(edges, edges[1:], strict=False):
        chunk = words[i:j]
        after = words[j]["start"] if j < len(words) else chunk[-1]["end"] + 0.2
        groups.append((offset + chunk[0]["start"], min(offset + after, scene_end),
                       " ".join(w["text"] for w in chunk)))
    return groups


def picture_filter(src, scene, length, size):
    width, height = size
    frames = math.ceil(length * FPS)
    if src.suffix.lower() not in IMAGES:
        return (f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={width}:{height},fps={FPS},setsar=1,format=yuv420p")
    # Zooming a 2x picture keeps slow moves from jittering.
    move = scene.get("motion", "in")
    x, y, zoom = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)", f"1+0.14*on/{frames}"
    if move == "out":
        zoom = f"1.14-0.14*on/{frames}"
    elif move in ("left", "right"):
        zoom = "1.14"
        progress = f"on/{frames}" if move == "right" else f"(1-on/{frames})"
        x = f"(iw-iw/zoom)*{progress}"
    elif move == "none":
        zoom = "1"
    elif move != "in":
        raise StudioError(f"Unknown motion '{move}': use in, out, left, right or none.")
    return (f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={width * 2}:{height * 2},zoompan=z='{zoom}':x='{x}':y='{y}':d={frames}:"
            f"s={width}x{height}:fps={FPS},setsar=1,format=yuv420p")


def cmd_render(a):
    prod, base, edit = load(a.id), folder(a.id), read_edit(a.id)
    size = SIZES[prod["format"]]
    work = base / "work"
    work.mkdir(exist_ok=True)
    (base / "final").mkdir(exist_ok=True)

    at, timeline, groups = 0.0, [], []
    for n, scene in enumerate(edit["scenes"], 1):
        src = asset(base, scene["src"])
        speech = speech_length(base, scene) if scene.get("voice") else 0
        length = scene.get("duration") or (speech + SCENE_GAP if speech else 0)
        if not length:
            raise StudioError(f"Scene {n} needs a duration or a voice file.")
        if speech > length:
            raise StudioError(f"Scene {n}: narration is {speech:.2f}s but the scene is {length:.2f}s.")
        length = math.ceil(length * FPS) / FPS
        if src.suffix.lower() not in IMAGES:
            have = duration_of(src) - scene.get("trim", 0)
            if have + 0.05 < length:
                raise StudioError(f"Scene {n}: clip has {have:.2f}s but the scene needs {length:.2f}s.")
        if speech and scene.get("text") and edit.get("captions", True):
            groups += caption_groups(scene_words(base, scene, speech), at, at + length)
        timeline.append((n, scene, src, at, length))
        at += length
    total = at

    # Scenes are independent, so encode a few at a time.
    def encode(item):
        n, scene, src, _, length = item
        out = work / f"{n:02d}.mp4"
        source = (["-i", src] if src.suffix.lower() in IMAGES
                  else ["-ss", scene.get("trim", 0), "-i", src])
        run(["ffmpeg", "-y", "-v", "error", *source, "-an", "-vf",
             picture_filter(src, scene, length, size), "-frames:v", round(length * FPS),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "14", out])
        return out

    with ThreadPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) // 2)) as pool:
        clips = list(pool.map(encode, timeline))
    listing = work / "clips.txt"
    listing.write_text("".join(f"file '{c.name}'\n" for c in clips), encoding="utf-8")

    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", listing]
    graph, voices, others, index = [], [], [], 1

    def add(path, start, volume, bucket, extra=""):
        nonlocal index
        cmd.extend(["-i", path])
        graph.append(f"[{index}:a]aformat=sample_rates=48000:channel_layouts=stereo,{extra}"
                     f"volume={volume},adelay={round(start * 1000)}:all=1[a{index}]")
        bucket.append(f"[a{index}]")
        index += 1

    for _, scene, _, start, _ in timeline:
        if scene.get("voice"):
            add(asset(base, scene["voice"]), start, 1, voices)
        for fx in scene.get("sfx", []):
            add(asset(base, fx["src"]), start + fx.get("at", 0), fx.get("volume", 0.4), others)
    cmd.extend(["-f", "lavfi", "-t", total, "-i", "anullsrc=r=48000:cl=stereo"])
    others.append(f"[{index}:a]")
    index += 1
    if voices:
        graph.append(f"{''.join(voices)}amix=inputs={len(voices)}:normalize=0,"
                     f"apad=whole_dur={total},asplit=2[voice][key]")
        others.append("[voice]")
    if edit.get("music"):
        music = edit["music"]
        fade = min(1.5, total / 4)
        cmd.extend(["-stream_loop", "-1", "-i", asset(base, music["src"])])
        graph.append(f"[{index}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                     f"atrim=0:{total},asetpts=N/SR/TB,volume={music.get('volume', 0.35)},"
                     f"afade=t=out:st={total - fade}:d={fade}[bed]")
        if voices:
            graph.append("[bed][key]sidechaincompress=threshold=0.03:ratio=6:attack=20:"
                         "release=350[music]")
            others.append("[music]")
        else:
            others.append("[bed]")
    elif voices:
        graph.append("[key]anullsink")
    graph.append(f"{''.join(others)}amix=inputs={len(others)}:normalize=0,atrim=0:{total},"
                 "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[audio]")

    video = "0:v"
    if groups:
        captions = work / "captions.ass"
        font = caption_font(" ".join(g[2] for g in groups), edit.get("caption_font"))
        write_captions(captions, groups, size, font)

        def quote(path):
            return str(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
        graph.append(f"[0:v]ass='{quote(captions)}':fontsdir='{quote(FONTS)}'[video]")
        video = "[video]"
    out = master_path(a.id)
    cmd.extend(["-filter_complex", ";".join(graph), "-map", video, "-map", "[audio]",
                "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-t", total, "-movflags", "+faststart", out])
    run(cmd)
    # A new cut always needs a new review and a new approval.
    with editing(a.id) as prod:
        for key in ("check", "qc", "release"):
            prod.pop(key, None)
        prod["status"] = "in_production"
        for stage in ("quality", "owner_review", "publish"):
            prod["stages"][stage] = {"state": "pending"}
    print(f"{out} ({total:.1f}s)")


# --- quality ---------------------------------------------------------------

def cmd_check(a):
    prod, master = load(a.id), master_path(a.id)
    if not master.is_file():
        raise StudioError("Nothing rendered yet.")
    info = probe(master)
    streams = {s["codec_type"]: s for s in info["streams"]}
    length = float(info["format"]["duration"])
    problems = []
    if "video" not in streams or "audio" not in streams:
        raise StudioError("The master needs both picture and sound.")
    got = (streams["video"]["width"], streams["video"]["height"])
    if got != SIZES[prod["format"]]:
        problems.append(f"Size is {got[0]}x{got[1]}, expected {prod['format']}.")
    if abs(float(streams["audio"].get("duration", length)) - length) > 0.5:
        problems.append("Picture and sound have different lengths.")
    log = run(["ffmpeg", "-hide_banner", "-nostats", "-i", master, "-vf",
               "scale=360:-2,blackdetect=d=0.4:pix_th=0.06,freezedetect=n=0.0003:d=2.5", "-af",
               "silencedetect=n=-45dB:d=1.5,ebur128=peak=true", "-f", "null", "-"]).stderr
    for pattern, label in ((r"black_start:([\d.]+)", "Black picture"),
                           (r"freeze_start: ([\d.]+)", "Frozen picture"),
                           (r"silence_start: (-?[\d.]+)", "Silence")):
        problems += [f"{label} at {float(t):.1f}s." for t in re.findall(pattern, log)]
    summary = log[log.rfind("Summary:"):]
    loud = re.search(r"I:\s+(-?[\d.]+) LUFS", summary)
    peak = re.search(r"Peak:\s+(-?[\d.]+|-?inf) dBFS", summary)
    loudness = float(loud.group(1)) if loud else -99.0
    true_peak = float(peak.group(1)) if peak else -99.0
    if not -16 <= loudness <= -12:
        problems.append(f"Loudness is {loudness} LUFS, expected about -14.")
    if true_peak > -0.5:
        problems.append(f"Sound peaks at {true_peak} dB and may distort.")
    review = folder(a.id) / "review"
    review.mkdir(exist_ok=True)
    sheet = review / "contact-sheet.jpg"
    run(["ffmpeg", "-y", "-v", "error", "-i", master, "-vf",
         f"fps={12 / length:.5f},scale=300:-2,tile=6x2:padding=6", "-frames:v", "1", sheet])
    result = {"sha256": sha256(master), "passed": not problems, "problems": problems,
              "seconds": round(length, 2), "loudness": loudness, "peak": true_peak, "at": now()}
    with editing(a.id) as prod:
        prod["check"] = result
    print(json.dumps(result, indent=2))
    print(f"Contact sheet: {sheet}")
    if problems:
        sys.exit(1)


def cmd_qc(a):
    with editing(a.id) as prod:
        digest = sha256(master_path(a.id)) if master_path(a.id).is_file() else None
        check = prod.get("check", {})
        if a.verdict == "pass":
            if not digest or check.get("sha256") != digest:
                raise StudioError("Run studio.py check on the current master first.")
            if not check["passed"] and not a.accept:
                raise StudioError("Technical check failed. Fix it, or explain with --accept: "
                                  + " ".join(check["problems"]))
        prod["qc"] = {"verdict": a.verdict, "sha256": digest, "notes": a.notes,
                      "accepted": a.accept, "at": now()}
        prod["stages"]["quality"] = {"state": "done" if a.verdict == "pass" else "needs_rework",
                                     "note": a.notes, "at": now()}
        prod["status"] = "awaiting_owner" if a.verdict == "pass" else "in_production"
        prod.pop("release", None)
    print(f"Quality verdict: {a.verdict}")


# --- approval and publishing -----------------------------------------------

def cmd_release(a):
    """Record what the owner approved. The gate still asks before each post."""
    with editing(a.id) as prod:
        qc = prod.get("qc", {})
        if qc.get("verdict") != "pass" or qc.get("sha256") != sha256(master_path(a.id)):
            raise StudioError("Quality control has not passed this exact video.")
        prod["release"] = {"sha256": qc["sha256"], "destinations": a.to, "owner_words": a.owner_words,
                           "at": now()}
        prod["status"] = "approved"
        prod["stages"]["owner_review"] = {"state": "done", "at": now()}
    print(f"Approved for: {', '.join(a.to)}")


def cmd_published(a):
    with editing(a.id) as prod:
        if prod["status"] != "approved":
            raise StudioError("This video is not approved.")
        prod["status"] = "published"
        prod["published"] = {"urls": a.url, "at": now()}
        prod["stages"]["publish"] = {"state": "done", "at": now()}
    print("Recorded as published")


# --- moving between cloud sessions -----------------------------------------

def cmd_pack(a):
    load(a.id)
    base = folder(a.id)
    out = STUDIO / f"{a.id}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted({p for pattern in PACKED for p in base.glob(pattern) if p.is_file()}):
            bundle.write(path, f"{a.id}/{path.relative_to(base).as_posix()}")
    print(out)


def cmd_restore(a):
    with zipfile.ZipFile(a.zip) as bundle:
        ids = {name.split("/")[0] for name in bundle.namelist()}
        if len(ids) != 1:
            raise StudioError("Not a production bundle.")
        pid = ids.pop()
        target = folder(pid).resolve()
        if target.exists():
            raise StudioError(f"Production '{pid}' is already here.")
        for name in bundle.namelist():
            if not (STUDIO / name).resolve().is_relative_to(target):
                raise StudioError("Bundle contains an unsafe path.")
        STUDIO.mkdir(parents=True, exist_ok=True)
        bundle.extractall(STUDIO)
    print(f"Restored {pid}")


def parser():
    p = argparse.ArgumentParser(description="JARVIS production toolkit")
    sub = p.add_subparsers(required=True, metavar="command")

    def add(name, func, text, with_id=True):
        s = sub.add_parser(name, help=text)
        if with_id:
            s.add_argument("id")
        s.set_defaults(func=func)
        return s

    s = add("new", cmd_new, "start a production")
    s.add_argument("--title", required=True)
    s.add_argument("--format", choices=SIZES, default="9:16")
    s = add("status", cmd_status, "show one or all productions", with_id=False)
    s.add_argument("id", nargs="?")
    s = add("stage", cmd_stage, "update a stage")
    s.add_argument("stage", choices=STAGES)
    s.add_argument("state", choices=STATES)
    s.add_argument("--note", default="")
    s = add("budget", cmd_budget, "set the credits the owner approved")
    s.add_argument("service", choices=SERVICES)
    s.add_argument("credits", type=float)
    s = add("spend", cmd_spend, "reserve credits before a paid call")
    s.add_argument("service", choices=SERVICES)
    s.add_argument("credits", type=float)
    s.add_argument("what")
    s = add("voice", cmd_voice, "narrate edit.json for free")
    s.add_argument("--voice", default="en-US-GuyNeural")
    s.add_argument("--rate", default="+6%")
    s.add_argument("--redo", action="store_true")
    add("render", cmd_render, "build final/master.mp4 from edit.json")
    add("check", cmd_check, "run technical checks on the master")
    s = add("qc", cmd_qc, "record the quality verdict")
    s.add_argument("--verdict", choices=["pass", "fail"], required=True)
    s.add_argument("--notes", required=True)
    s.add_argument("--accept", default="", help="why a failed technical check is intended")
    s = add("release", cmd_release, "record the owner's approval")
    s.add_argument("--to", nargs="+", required=True)
    s.add_argument("--owner-words", required=True)
    s = add("published", cmd_published, "record the live links")
    s.add_argument("--url", nargs="+", required=True)
    add("pack", cmd_pack, "bundle a production for another session")
    s = add("restore", cmd_restore, "unpack a bundle", with_id=False)
    s.add_argument("zip")
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        a.func(a)
    except StudioError as exc:
        sys.exit(f"studio: {exc}")


if __name__ == "__main__":
    main()
