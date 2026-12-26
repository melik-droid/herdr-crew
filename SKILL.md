---
name: herdr-crew
description: Use when a task could go to another coding agent or model (Antigravity/agy/Gemini, Codex, another Claude model) running in Herdr, such as a second opinion, independent code review, wide code reading, research, or separable implementation work; when the user wants to save Claude tokens; when audio or video must be heard or watched (transcript, tone of voice, emotion, meeting recording, screen recording); or when an image must be generated or edited. Turkish triggers include "agy'ye ver", "Antigravity'ye sor", "ikinci görüş", "ses kaydını dinle", "görsel üret".
license: MIT
compatibility: Needs Herdr Core (hc), Python 3.9+ and at least one supported agent CLI.
---

# Herdr crew

You lead. Helpers run in Herdr terminals the user can watch, and hand back a report file. You decide, verify and answer the user.

Every command is `python3 <this skill's folder>/scripts/crew.py ...` and prints one JSON object. Runs take minutes: start them with your shell tool's background option and keep working.

## 1. Check who is available

`crew.py detect` shows which agents are installed, signed in and enabled, with quota where the CLI reports it.

Being installed or signed in is not permission. If nothing is enabled, or the user names an agent that is not, show them what was found, say that the task's files go to that vendor, and ask. Then `crew.py enable agy`.

Agents ask before they work in a new folder. If the user says they trust a projects folder and everything in it, run `crew.py trust <folder>`: the script then accepts that one question for projects below it, and for their worktrees. Only the user can decide this, because trusting a project also lets its own hooks and settings run.

## 2. Decide who does it

| Work | Who |
|---|---|
| Plan, architecture, hard bugs, anything that needs this conversation, the final answer | You |
| A change you could make in less effort than writing the brief | You |
| Reading many files, research | helper, `researcher` |
| Independent review of finished work | helper, `reviewer`, from a different vendor than the author |
| Separable work with a check that proves it | helper, `worker` |
| Audio or video | `crew.py media` |
| Still images: looking at them | You |
| Still images: making or editing them | `crew.py image` |

Ask the user before sending a recording of other people, or files they marked private. Leave secrets out of every brief.

## 3. Size the job, then let the script pick

Size every job before you send it. Take the first row that fits, reading from the top:

| Tier | The job | Claude | Antigravity |
|---|---|---|---|
| `max` | `strong` already failed your check, or the user asked for the best | Fable | Neon, xhigh |
| `strong` | Cause unknown, or a mistake is costly: security, data loss, concurrency, migrations, a review before merge | Opus | Neon |
| `mid` | Several files, clear goal, and a check that proves it: a feature, tests, an ordinary bug | Sonnet | Helium, high |
| `fast` | One known place or one plain question: lookup, summary, rename, mechanical edit | Haiku | Helium, medium |

The names are today's; the script reads each CLI's live list and picks the newest. A big job made of separate small parts is several `fast` or `mid` jobs, not one `strong` job.

Each tier comes with an effort level. Shift it one step when the job fits its row but not quite:

- `--effort up`: the right size, but with a catch, such as an odd edge case, unclear existing code, or a first result that was nearly right.
- `--effort down`: the right size, but routine, such as the same change repeated or a pattern to copy.

One step only. If you want two, the tier is wrong. `effort_note` in the output means that model had no such level.

Leave `--agent` out normally. The script takes the first enabled agent that is signed in and has quota, trying other vendors before your own so your quota lasts, and says in `passed_over` why it skipped one. Name an agent when:

- the user named one,
- it is a review: pick a different vendor than the one that wrote the code,
- the job needs something only that agent has, such as a skill or MCP server.

**`new_models` in any output** means the CLI offers a model family no one has placed yet. Finish the current job first. Then read what the vendor's own docs or announcement say it is for, and run `crew.py models <agent> --fast <model>@<effort>` (or `--mid`, `--strong`, `--max`; leave out `@<effort>` when the model id already ends in one) if it is a better fit, or `--seen` if not. Tell the user what changed and why, with the source. Retired models need nothing: the tier falls back by itself.

`crew.py media` has its own model list. Gemini Helium returned only the words when tested and could not hear the voice; Carbon and Neon heard pace, pitch and loudness. Keep Helium out of jobs about tone.

If a result fails your check, send it back once with the exact defect, or run it again with `--effort up` if it was close and one tier higher if it was not. If that fails too, do it yourself.

`opencode` and `pi` have no tiers until the user picks them, because they reach several vendors and some of those bill per token. Show the user `crew.py models opencode`, ask which to use, and set them.

## 4. Run it

The helper sees none of this conversation. A brief holds: the goal, exact paths, what not to touch, and the check that proves it is done.

```sh
crew.py run --role reviewer --tier strong --cwd /path/to/repo \
  "Review the change in src/auth.ts against main. Expired tokens must be rejected. Look for ways one still passes."
crew.py run --role worker --cwd /path/to/repo --task-file /path/to/brief.md
crew.py media /path/to/meeting.m4a --focus "decisions, and how the customer sounded"
crew.py image "paper boat icon, flat vector, cobalt blue on white, no text" --size 1200x630 --out /path/to/boat.png
```

- `worker` gets its own git worktree and branch, made from the last commit. It does not see uncommitted changes.
- Run independent jobs at the same time, one command each.
- `--keep` leaves the terminal open. Continue with `hc send --wait <terminal> "..."`, then `hc kill` and `hc rm` it. `hc --skill` is the full manual.

## 5. Read the result

| `status` | Do this |
|---|---|
| `ok` | Read `report`. |
| `needs_person` | The helper is waiting on a permission or trust question in `terminal`. Show the user the question and `next`. The answer is theirs: do not press keys for them. |
| `no_report`, `timeout` | Read `screen`, then `hc read <terminal> --lines 100` if it is still open. |
| `error` | Read `kind`, `message` and `skipped`. `service_failed` is on the vendor's side: try once more, then tell the user. |

A report is a claim, not evidence. Before you use it:

- **Review:** open each cited line and confirm the defect. Drop what you cannot confirm.
- **Research:** open the sources behind the claims that matter.
- **Worker:** read the diff in `worktree` and run the check yourself. Then bring the change over and remove the worktree and branch.
- **`tree_unchanged: false`** after a read-only role: something edited the folder during the run, perhaps the user. Look at `git status` before going on. Do not revert it blindly.
- **Media:** treat emotion as an impression, and give the user its confidence and timestamp. Counts, names and numbers may be wrong. Read parts of `transcript`, not all of it.
- **Image:** open the file and look. `upscale` above 1 means it was enlarged, which adds no detail.

Tell the user which agent and model did what, and what you checked yourself.

## Limits

- Agents remember each trusted folder in their own settings, so finished worktrees leave an unused entry there.
- Read-only roles are instructions, not a sandbox. `tree_unchanged` tells you afterwards.
- Generated images are JPEGs of about one megapixel. No transparency. No video, speech or music generation.
