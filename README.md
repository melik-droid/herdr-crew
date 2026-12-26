# herdr-crew

An agent skill that lets Claude Code hand work to other coding agents in [Herdr Core](https://github.com/herdrdev/herdr-core) terminals: reviews, research, separable coding, listening to audio, watching video and making images. You can watch every helper, and answer its permission questions yourself.

## Install

Copy this folder to `~/.claude/skills/herdr-crew`, then:

```sh
python3 ~/.claude/skills/herdr-crew/scripts/crew.py detect
python3 ~/.claude/skills/herdr-crew/scripts/crew.py enable agy
```

No agent is used until you enable it. Files in a task go to that agent's vendor.

Needs Python 3.9+, Herdr Core, and a signed-in agent CLI. PNG output and resizing use `sips` on macOS or `ffmpeg` elsewhere.

## Agents

| Agent | Code | Audio and video | Images | State |
|---|---|---|---|---|
| Antigravity (`agy`) | yes | yes | yes | tested, 1.6.4 on macOS |
| Claude Code | yes | no | no | tested, 2.1.358 on macOS |
| Codex | yes | no | no | model list tested, no task run yet |
| OpenCode, Pi | yes | no | no | model list tested, no task run yet; you choose the models |

The lead agent sizes each job as `fast`, `mid`, `strong` or `max`, and the script turns that into a model and effort for whichever agent takes it. `--effort up` or `down` shifts the effort one level without changing the model.

Add your own agent, or change one, under `agents` in `~/.config/herdr-crew/config.json`, in the format of `scripts/agents.json`. Tiers are patterns matched against the CLI's live model list, so new versions of a family are picked up without an edit. A new family shows up as `new_models`; the lead agent reads what it is for and sets it with `crew.py models`.

## What it approves by itself

- During `image` only: Antigravity's question to call its image subagent, and the one to generate the image. Both for that conversation only.
- For `run` and `media`, Antigravity and Claude Code get a session-only rule to write their own report folder.

- Folder trust, only for folders you named with `crew.py trust ~/projects`, their subfolders and worktrees of them. The list starts empty. Trusting a project lets its own hooks and settings run, so leave out folders where you keep downloaded code you have not read.

Everything else stops and waits for you.

## Credits

Ideas, not code, from [antigravity-for-claude-code](https://github.com/yuting0624/antigravity-for-claude-code) (MIT, model tiers and the transcript and digest split), [cli-delegate](https://github.com/ATGFAIL/cli-delegate) (MIT, verification steps), [herdr-app-mods](https://github.com/rnijhara/herdr-app-mods) (Apache-2.0, the RESULT and BLOCKED report lines) and [agy-image-creation](https://github.com/dethrandir/agy-image-creation) (MIT, the one-shot image instruction).
