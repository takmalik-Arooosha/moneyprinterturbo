"""Offline tests for the JARVIS studio: approval gate, budgets and rendering."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "studio"
sys.path.insert(0, str(SCRIPTS))

import gate  # noqa: E402
import studio  # noqa: E402

POST = {"tool_name": "mcp__Buffer__create_post", "tool_input": {}}
IMAGE = {"tool_name": "mcp__Higgsfield__generate_image", "tool_input": {"params": {}}}


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(studio, "STUDIO", tmp_path)
    studio.main(["new", "demo", "--title", "Demo", "--format", "9:16"])
    return tmp_path / "demo"


def finish(folder, name="demo"):
    """Put a production in the state it has after a passed technical check."""
    master = folder / "final" / "master.mp4"
    master.write_bytes(b"video")
    record = studio.load(name)
    record["check"] = {"sha256": studio.sha256(master), "passed": True, "problems": []}
    studio.save(record)


def approve(folder, name="demo"):
    finish(folder, name)
    studio.main(["qc", name, "--verdict", "pass", "--notes", "ok"])
    studio.main(["release", name, "--to", "youtube", "--owner-words", "approve"])


def test_posting_needs_an_approved_video_and_still_asks_the_owner(folder):
    assert gate.decide(POST)[0] == "deny"
    finish(folder)
    assert gate.decide(POST)[0] == "deny"
    studio.main(["qc", "demo", "--verdict", "pass", "--notes", "ok"])
    assert gate.decide(POST)[0] == "deny"
    studio.main(["release", "demo", "--to", "youtube", "--owner-words", "approve"])
    decision, reason = gate.decide(POST)
    assert decision == "ask" and "Demo" in reason and "youtube" in reason


def test_changing_the_video_withdraws_the_approval(folder):
    approve(folder)
    (folder / "final" / "master.mp4").write_bytes(b"another cut")
    assert gate.decide(POST)[0] == "deny"


def test_release_requires_quality_control_on_the_same_file(folder):
    finish(folder)
    with pytest.raises(SystemExit):
        studio.main(["release", "demo", "--to", "x", "--owner-words", "yes"])
    studio.main(["qc", "demo", "--verdict", "pass", "--notes", "ok"])
    (folder / "final" / "master.mp4").write_bytes(b"another cut")
    with pytest.raises(SystemExit):
        studio.main(["release", "demo", "--to", "x", "--owner-words", "yes"])


def test_only_one_approved_video_at_a_time_and_none_after_publishing(folder):
    approve(folder)
    studio.main(["new", "second", "--title", "Second"])
    approve(folder.parent / "second", "second")
    assert gate.decide(POST)[0] == "deny"
    studio.main(["published", "second", "--url", "https://example.com"])
    assert gate.decide(POST)[0] == "ask"
    studio.main(["published", "demo", "--url", "https://example.com"])
    assert gate.decide(POST)[0] == "deny"


@pytest.mark.parametrize("agent,expected", [("video-editing-agent", "deny"), (gate.PUBLISHER, "ask")])
def test_only_the_publisher_may_post(folder, agent, expected):
    approve(folder)
    assert gate.decide({**POST, "agent_type": agent})[0] == expected


@pytest.mark.parametrize("tool", [
    "mcp__vidIQ__vidiq_update_video", "mcp__vidIQ__vidiq_reply_to_comment",
    "mcp__Buffer__delete_post", "mcp__Higgsfield__publish_project",
    "mcp__Higgsfield__confirm_project_publication_review", "mcp__invideo__share_export_page",
])
def test_other_public_actions_always_ask(tool):
    assert gate.decide({"tool_name": tool, "tool_input": {}})[0] == "ask"


@pytest.mark.parametrize("tool", [
    "mcp__Buffer__list_channels", "mcp__vidIQ__vidiq_outliers", "mcp__vidIQ__vidiq_balance",
    "mcp__Higgsfield__tiktok_publish_status", "mcp__Higgsfield__estimate_video_cost",
    "mcp__claude-artifacts__publish_files", "Read",
])
def test_harmless_calls_are_left_to_normal_permissions(tool):
    assert gate.decide({"tool_name": tool, "tool_input": {}}) is None


def test_paid_calls_need_a_budget_for_that_service(folder):
    assert gate.decide(IMAGE)[0] == "deny"
    studio.main(["budget", "demo", "vidiq", "5"])
    assert gate.decide(IMAGE)[0] == "deny"
    studio.main(["budget", "demo", "higgsfield", "5"])
    assert gate.decide(IMAGE) is None


def test_price_checks_are_free():
    quote = {"tool_name": "mcp__vidIQ__vidiq_generate_video", "tool_input": {"quoteOnly": True}}
    assert gate.decide(quote) is None
    quote["tool_input"] = {}
    assert gate.decide(quote)[0] == "deny"


def test_setting_a_budget_asks_the_owner():
    call = {"tool_name": "Bash",
            "tool_input": {"command": "python3 scripts/studio/studio.py budget demo higgsfield 20"}}
    decision, reason = gate.decide(call)
    assert decision == "ask" and "20 higgsfield" in reason
    call["tool_input"]["command"] = "ls"
    assert gate.decide(call) is None


def test_spending_stops_at_the_budget():
    studio.main(["budget", "demo", "higgsfield", "10"])
    studio.main(["spend", "demo", "higgsfield", "8", "pictures"])
    with pytest.raises(SystemExit):
        studio.main(["spend", "demo", "higgsfield", "3", "clip"])
    assert studio.load("demo")["spent"]["higgsfield"] == 8


def test_parallel_agents_do_not_lose_spending(folder):
    studio.main(["budget", "demo", "higgsfield", "100"])
    env = {"STUDIO_DIR": str(folder.parent), "PATH": "/usr/bin:/bin"}
    jobs = [subprocess.Popen([sys.executable, str(SCRIPTS / "studio.py"), "spend", "demo",
                              "higgsfield", "1", "x"], env=env) for _ in range(8)]
    assert all(job.wait() == 0 for job in jobs)
    assert studio.load("demo")["spent"]["higgsfield"] == 8


def test_a_broken_gate_blocks_connectors_but_not_the_shell(folder):
    (folder / "production.json").write_text("{", encoding="utf-8")
    env = {"STUDIO_DIR": str(folder.parent), "PATH": "/usr/bin:/bin"}

    def code(call):
        return subprocess.run([sys.executable, str(SCRIPTS / "gate.py")], input=json.dumps(call),
                              text=True, env=env, capture_output=True, check=False).returncode
    assert code(POST) == 2
    assert code({"tool_name": "Bash", "tool_input": {"command": "ls"}}) == 0


def test_bundle_restores_approval_and_refuses_unsafe_paths(folder, tmp_path):
    approve(folder)
    studio.main(["pack", "demo"])
    shutil.rmtree(folder)
    assert gate.decide(POST)[0] == "deny"
    studio.main(["restore", str(tmp_path / "demo.zip")])
    assert gate.decide(POST)[0] == "ask"

    import zipfile
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as bundle:
        bundle.writestr("evil/../../escape.txt", "x")
    with pytest.raises(SystemExit):
        studio.main(["restore", str(tmp_path / "bad.zip")])


def test_unlicensed_songs_are_refused(folder):
    song = next(studio.UNLICENSED_MUSIC.glob("*.mp3"))
    with pytest.raises(studio.StudioError, match="not licensed"):
        studio.asset(folder, str(song))


def test_captions_leave_no_single_trailing_word():
    words = [{"text": str(n), "start": n, "end": n + 0.9} for n in range(7)]
    groups = studio.caption_groups(words, 10, 20)
    assert [len(g[2].split()) for g in groups] == [2, 3, 2]
    assert groups[0][0] == 10 and groups[-1][1] <= 20


def test_silence_after_the_last_word_is_ignored(folder, monkeypatch):
    (folder / "voice" / "01.mp3").write_bytes(b"x")
    (folder / "voice" / "01.json").write_text('[{"text": "a", "start": 0, "end": 1.5}]')
    monkeypatch.setattr(studio, "duration_of", lambda _: 2.4)
    assert studio.speech_length(folder, {"voice": "voice/01.mp3"}) == pytest.approx(1.6)


def test_team_files_match_the_stages():
    root = SCRIPTS.parents[1] / ".claude"
    agents = {p.stem for p in (root / "agents").glob("*.md")}
    playbook = (root / "skills" / "jarvis" / "SKILL.md").read_text(encoding="utf-8")
    assert len(agents) == 10 and gate.PUBLISHER in agents
    assert all(f"`{name}`" in playbook for name in agents)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_render_and_check_a_real_video(folder):
    def make(*args):
        subprocess.run(["ffmpeg", "-y", "-v", "error", *args], check=True)
    assets = folder / "assets"
    make("-f", "lavfi", "-i", "testsrc2=s=720x1280", "-frames:v", "1", str(assets / "1.png"))
    make("-f", "lavfi", "-i", "testsrc2=s=640x360:d=2", "-pix_fmt", "yuv420p", str(assets / "2.mp4"))
    make("-f", "lavfi", "-i", "sine=300:d=1", str(folder / "voice" / "01.mp3"))
    make("-f", "lavfi", "-i", "sine=200:d=1", str(assets / "music.wav"))
    edit = {"music": {"src": "assets/music.wav"}, "scenes": [
        {"src": "assets/1.png", "motion": "left", "text": "It's: a, {test}", "voice": "voice/01.mp3",
         "sfx": [{"src": "assets/music.wav", "at": 0.2}]},
        {"src": "assets/2.mp4", "duration": 1.5}]}
    (folder / "edit.json").write_text(json.dumps(edit), encoding="utf-8")
    studio.main(["render", "demo"])
    studio.main(["check", "demo"])
    check = studio.load("demo")["check"]
    assert check["passed"] and check["seconds"] == pytest.approx(2.9, abs=0.15)

    edit["scenes"][1]["duration"] = 3
    (folder / "edit.json").write_text(json.dumps(edit), encoding="utf-8")
    with pytest.raises(SystemExit):
        studio.main(["render", "demo"])
