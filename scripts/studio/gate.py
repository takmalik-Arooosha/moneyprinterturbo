#!/usr/bin/env python3
"""Claude Code PreToolUse hook that enforces the owner's two controls.

1. Nothing reaches the public without the owner tapping "allow" on that exact
   action, and a video must have passed quality control and been approved first.
2. No credits are spent without a budget the owner approved.

Prints nothing when a call is none of its business, so normal permission rules
still apply. Never prints "allow". If it breaks, publishing and paid calls are
blocked instead of let through.
"""

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PUBLISHER = "social-publishing-agent"

# Puts a new video or post in front of people.
POSTS = {"create_post", "vidiq_social_post_publish", "tiktok_prepare_publish"}
# Changes something public, shares it, connects an account or buys ads.
PUBLIC = {
    "edit_post", "delete_post", "vidiq_update_video", "vidiq_update_video_thumbnail",
    "vidiq_reply_to_comment", "vidiq_youtube_comment_remove", "vidiq_comment_reply_permission",
    "vidiq_link_create", "vidiq_link_update", "vidiq_social_account_connect",
    "vidiq_social_account_remove", "share_export_page", "share_project",
    "confirm_project_publication_review", "update_project_publication",
    "update_project_sharing", "website_sharing", "deploy_website", "meta_ads_write",
    "meta_ads_connect", "participate_in_contest", "tiktok_connect", "tiktok_reconnect",
}
READ_ONLY = re.compile(r"^(get|list|show|find|search|estimate)_|_(status|get|list|quote)$")
PAID = {
    "higgsfield": re.compile(
        r"^(generate_|upscale_|scene_builder_3d_generate|outpaint_image|reframe$|remove_background|"
        r"motion_control|voice_change|separate_stems|execute_preset|video_analysis_create|"
        r"virality_predictor|ai_influencer_generate|ads_studio_generate|gpu_generate|gpu_rent$|"
        r"gpu_job_start|canvas_run|moodboard_train|soul_train|editing_room_render)"),
    "vidiq": re.compile(
        r"^vidiq_(generate_(video$|music|thumbnail|clips)|voiceover_generate|compose|image_generate|"
        r"audio_generate|sound_effect_generate|motion_graphics|media_upscale|refine_thumbnail|"
        r"video_lip_sync|video_motion_control|script_film_start|edit_media)"),
    "invideo": re.compile(r"^generate$"),
}
INVIDEO_PAID_MEDIA = re.compile(r"^(audio\.(transcript|separate|clean)|describe|ask)$|\.(upscale|removeBackground)$")
PRICE_ONLY = ("dry_run", "quoteOnly", "get_cost")


def productions():
    from studio import STUDIO

    for path in sorted(STUDIO.glob("*/production.json")):
        yield json.loads(path.read_text(encoding="utf-8"))


def ready_to_post():
    from studio import master_path, sha256

    return [p for p in productions()
            if p["status"] == "approved" and p.get("qc", {}).get("verdict") == "pass"
            and master_path(p["id"]).is_file()
            and p["release"]["sha256"] == p["qc"]["sha256"] == sha256(master_path(p["id"]))]


def paid_service(server, tool, args):
    for service, pattern in PAID.items():
        if service in server.lower():
            hit = pattern.search(tool) or (
                service == "invideo" and tool == "media"
                and INVIDEO_PAID_MEDIA.search(str(args.get("op", ""))))
            params = args.get("params")
            quoting = any(args.get(k) is True for k in PRICE_ONLY) or (
                isinstance(params, dict) and params.get("get_cost") is True)
            return service if hit and not quoting else None
    return None


def decide(call):
    """Return (decision, reason), or None when the gate has no opinion."""
    name, args = call.get("tool_name", ""), call.get("tool_input") or {}
    if name == "Bash":
        found = re.search(r"studio\.py['\"]?\s+budget\s+(\S+)\s+(\S+)\s+(\S+)", args.get("command", ""))
        if found:
            return "ask", f"Let JARVIS spend up to {found[3]} {found[2]} credits on '{found[1]}'?"
        return None
    if not name.startswith("mcp__"):
        return None
    _, server, tool = name.split("__", 2)
    if server == "claude-artifacts":  # Private pages; sharing them is the owner's own step.
        return None
    posts = tool in POSTS
    if posts or tool in PUBLIC or ("publish" in tool and not READ_ONLY.search(tool)):
        agent = call.get("agent_type")
        if agent and agent != PUBLISHER:
            return "deny", f"Only {PUBLISHER} may act in public. Report back to JARVIS."
        if not posts:
            return "ask", f"JARVIS wants to change something public or shared ({tool}). Allow it?"
        ready = ready_to_post()
        if not ready:
            return "deny", ("No video is approved for publishing. It needs a passed quality check and "
                            "the owner's approval, recorded with 'studio.py release'.")
        if len(ready) > 1:
            return "deny", "More than one video is approved. Publish and record them one at a time."
        video = ready[0]
        return "ask", (f"Publish '{video['title']}'? Approved for: "
                       f"{', '.join(video['release']['destinations'])}. This goes public.")
    service = paid_service(server, tool, args)
    if service and not any(p["budget"][service] > 0 for p in productions()
                           if p["status"] != "published"):
        return "deny", (f"No {service} budget is approved. JARVIS must quote the video and get the "
                        "owner's approval with 'studio.py budget' first.")
    return None


def main():
    raw = sys.stdin.read()
    try:
        verdict = decide(json.loads(raw))
    except Exception as exc:  # noqa: BLE001 - a broken gate must stay shut
        if '"tool_name":"Bash"' in raw.replace(" ", ""):
            return
        print(f"Studio gate failed ({type(exc).__name__}: {exc}); call blocked.", file=sys.stderr)
        sys.exit(2)
    if verdict:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": verdict[0], "permissionDecisionReason": verdict[1]}}))


if __name__ == "__main__":
    main()
