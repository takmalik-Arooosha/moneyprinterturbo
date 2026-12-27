# JARVIS video studio

An AI video team that runs in Claude Code cloud sessions. You are the owner. You
talk to JARVIS, JARVIS runs ten specialist agents, and nothing is published
without your approval.

```
You (owner)
└── JARVIS, CEO: plans, assigns, checks, fixes, reports
    ├── Viral Video Research      ├── Music and Sound Effects
    ├── Scriptwriting             ├── Video Editing
    ├── Creative Director         ├── Thumbnail and SEO
    ├── Video Generation          ├── Quality Control
    └── Voiceover                 └── Social Media Publishing
```

## Use it from your phone

1. Open the Claude app and go to **Code**.
2. Start a session with this repository and the `moneyprinterturbo` environment.
3. Write to JARVIS as you would to a person:

| You write | What happens |
|---|---|
| "JARVIS, make a 30-second Short about black holes for my YouTube channel" | Research, plan and a price for you to accept |
| "Find me three viral ideas for this week" | Ideas with evidence, nothing produced |
| "Status?" | Where each video stands |
| "Make the start faster and use a female voice" | Rework, new check, new version |
| "Approve. Post it to YouTube, public, tomorrow at 6 pm" | Publishing, with one last prompt |

Come back to the same session to continue a video. The cloud machine is erased when
idle, so JARVIS saves a backup link in the chat each time it waits for you.

## The two controls

**Publishing.** Posting is blocked until the exact video file has passed quality
control and your approval is recorded. Even then the app asks you to allow each post.
Changing the video withdraws the approval. Only the publishing agent and JARVIS can
post. Edits to live videos, replies to comments, deletions, sharing and ads also ask
you every time.

**Spending.** Generation tools stay blocked until you accept a budget for a video.
JARVIS quotes first, and agents reserve credits from that budget before each paid
call. The app asks you to confirm the budget itself.

These rules are enforced by `scripts/studio/gate.py`, a hook that Claude Code runs
before every connector call. Limits to know about:

- The hook sees that a budget exists, not the price of each call. Staying inside it
  relies on the agents reserving credits, so check your provider balance now and then.
- Research on vidIQ also uses vidIQ credits and is not blocked by the budget.
- The hook applies when a session starts from this repository. Do not approve a
  publishing prompt that you did not expect.

## What it needs

| Connector | Used for |
|---|---|
| Higgsfield | Pictures, video clips, music, effects, premium voices |
| vidIQ | Trend research, YouTube publishing |
| Buffer | Instagram publishing |
| Invideo | Optional alternative for generation and editing |

Narration is free by default (Edge voices). Editing, captions, sound mixing and checks
run on the cloud machine with ffmpeg and cost nothing.

The environment must allow the hosts that deliver Higgsfield media, plus
`upload.higgsfield.ai`, `uploads.buffer.com` and `speech.platform.bing.com`.

## Files

| Path | Purpose |
|---|---|
| `.claude/rules/jarvis.md` | Makes the main conversation JARVIS |
| `.claude/skills/jarvis/SKILL.md` | How JARVIS runs a video from idea to post |
| `.claude/agents/` | The ten specialists |
| `.claude/settings.json` | Turns on the gate |
| `scripts/studio/studio.py` | Records, narration, rendering, checks, backup |
| `storage/studio/<id>/` | One folder per video, never committed |

To change how someone works, edit their file or ask JARVIS to. Tests:
`uv run --no-project --with pytest python -m pytest test/test_studio.py`.
