#!/usr/bin/env python3
"""Run other coding agents as helpers in Herdr Core (hc) terminals.

  crew.py detect                      which agents are installed, signed in, enabled
  crew.py enable|disable <agent>      the user's allowlist
  crew.py trust|untrust <folder>      folders whose projects the user trusts, subfolders included
  crew.py models <agent> [--fast M@E] live models; set a tier to model M at effort E
  crew.py run --role R --tier T ...   delegate one task, get a report file back
  crew.py media <file>                transcript + digest of audio or video
  crew.py image "<brief>" --out F     generate or edit an image

Every command prints one JSON object. Standard library only.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"),
                      "herdr-crew", "config.json")
# One fixed folder, so an agent's "do you trust this folder?" is asked once.
WORKSPACE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "herdr-crew")
AGY_BRAIN = os.path.join(HOME, ".gemini", "antigravity-cli", "brain")
ALSO_KNOWN = ["gemini", "cursor-agent", "kimi", "hermes"]
TIERS = ["fast", "mid", "strong", "max"]
EFFORTS = ["low", "medium", "high", "xhigh", "max"]
LOW_QUOTA = 5  # percent
PERSON = ("show the user the question; they answer it with `hc attach {0}` (ctrl+\\ leaves). "
          "Then `hc kill {0}`, `hc rm {0}` and run this command again")
VIDEO = {"mp4", "mov", "webm"}
AUDIO = {"wav", "mp3", "flac", "ogg", "opus", "m4a"}
CONVERT = {"aiff", "aif", "aac", "caf", "wma", "amr"}
ASPECTS = ["1:1", "2:3", "3:2", "3:4", "4:3", "9:16", "16:9"]

with open(os.path.join(HERE, "agents.json"), encoding="utf-8") as fh:
    AGENTS = json.load(fh)


def emit(code=0, **data):
    print(json.dumps(data, ensure_ascii=False, indent=2))
    sys.exit(code)


def fail(kind, message, **extra):
    emit(1, status="needs_person" if kind == "needs_person" else "error", kind=kind, message=message, **extra)


def capture(cmd, timeout=25, cwd=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd,
                           stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)


# --- which agents can be used ------------------------------------------------

def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"enabled": []}
    except ValueError as e:
        fail("bad_config", f"{CONFIG}: {e}")


def save_config(cfg):
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
        f.write("\n")


AGENTS.update(load_config().get("agents", {}))  # the user's own adapters


def parse_models(text, fmt):
    if fmt == "codex":
        try:
            return [m["slug"] for m in json.loads(text)["models"] if m.get("visibility") == "list"]
        except (ValueError, KeyError, TypeError):
            return []
    if fmt == "tsv":
        return [l.split("\t")[0].strip() for l in text.splitlines() if "\t" in l]
    if fmt == "columns":  # provider  model  ...
        rows = [l.split() for l in text.splitlines()]
        return ["/".join(w[:2]) for w in rows if len(w) > 1 and w[0] != "provider"]
    return [l.strip() for l in text.splitlines() if re.fullmatch(r"[\w.-]+/\S+", l.strip())]


def parse_quota(text):
    """Lines like: Gemini Models<TAB>Weekly Limit Remaining<TAB>97%<TAB>date"""
    groups = {}
    for line in text.splitlines():
        m = re.match(r"([^\t]+)\t[^\t]+\t(\d+)%", line)
        if m:
            name, left = m.group(1).strip(), int(m.group(2))
            groups[name] = min(left, groups.get(name, 100))
    return groups


def probe(name):
    spec = AGENTS[name]
    info = {"agent": name, "label": spec["label"], "vendor": spec["vendor"], "can": spec["can"],
            "installed": bool(shutil.which(spec["bin"])), "signed_in": False}
    if not info["installed"]:
        return info
    jobs = {k: spec[k] for k in ("models_cmd", "quota_cmd", "login_cmd") if k in spec}
    with ThreadPoolExecutor(len(jobs)) as ex:
        out = dict(zip(jobs, ex.map(capture, jobs.values())))
    if "models_cmd" in out:
        code, text, _ = out["models_cmd"]
        info["models"] = parse_models(text, spec.get("models_format")) if code == 0 else []
    else:
        info["models"] = spec["models"]  # aliases the CLI itself keeps on the newest version
    info["signed_in"] = out["login_cmd"][0] == 0 if "login_cmd" in out else bool(info["models"])
    if "quota_cmd" in out:
        info["quota_left_percent"] = parse_quota(out["quota_cmd"][1])
    return info


def family(model):
    """gemini-4-neon-high, gemini-5-neon-low -> gemini-neon: a new version is not a new family."""
    base = re.sub(r"-(none|low|medium|high|xhigh|max)$", "", model)
    return re.sub(r"-\d+(\.\d+)*(?=-|$)", "", base)


def new_families(name, models):
    """Model families nobody has assigned to a tier or dismissed yet."""
    seen = set(AGENTS[name].get("families", [])) | set(load_config().get("seen", {}).get(name, []))
    if not seen:
        return []  # no tiers shipped for this agent; the user picks them once
    return sorted({family(m) for m in models} - seen)


def pick_model(name, tier, models, need="code"):
    """(model, effort) for a tier, from what the CLI offers now. Effort is None when the id carries it."""
    hearing = need == "media" and "media_tiers" in AGENTS[name]  # not every model hears tone of voice
    if not hearing:
        chosen = load_config().get("tiers", {}).get(name, {}).get(tier)
        if chosen and chosen["model"] in models:
            return chosen["model"], chosen.get("effort")
        # a retired choice falls through to the shipped patterns
    for pattern, effort in AGENTS[name]["media_tiers" if hearing else "tiers"].get(tier, []):
        hits = [m for m in models if re.search(pattern, m)]
        if hits:  # newest version within the family
            return max(hits, key=lambda m: [int(n) for n in re.findall(r"\d+", m)]), effort
    return None


def nudge_effort(name, choice, step, models):
    """The same model one effort level up or down, or None when there is no such level."""
    model, effort = choice
    if effort:
        at = EFFORTS.index(effort) + step if effort in EFFORTS else -1
        return (model, EFFORTS[at]) if 0 <= at < len(EFFORTS) else None
    base, _, level = model.rpartition("-")  # the id carries the effort: gemini-4-neon-high
    if level not in EFFORTS:
        return None
    offered = [e for e in EFFORTS if f"{base}-{e}" in models]
    at = offered.index(level) + step
    return (f"{base}-{offered[at]}", None) if 0 <= at < len(offered) else None


def split_choice(text):
    model, _, effort = text.partition("@")
    return model, effort or None


def lead_agent():
    """The agent that runs this script, so that others are preferred and its quota is saved."""
    me = os.environ.get("HC_TERMINAL_ID")
    app = None
    if me:
        try:
            app = (json.loads(capture([hc_bin(), "get", me])[1]).get("status") or {}).get("app")
        except (ValueError, AttributeError):
            pass
    if not app and os.environ.get("CLAUDECODE"):
        app = "claude-code"
    return next((n for n, a in AGENTS.items() if app and a.get("app") == app), None)


def quota_for(info, model):
    for group, left in info.get("quota_left_percent", {}).items():
        if model.split("-")[0].lower() in group.lower():
            return left
    return None


def choose(agent, tier, need, model=None, effort=None):
    if model and effort:
        fail("two_efforts", "with --model, write the effort as MODEL@EFFORT instead of --effort")
    enabled = load_config().get("enabled", [])
    if agent and agent not in AGENTS:
        fail("unknown_agent", f"no adapter for {agent}", known=list(AGENTS))
    if agent and agent not in enabled:
        fail("not_enabled", f"{agent} is not on the user's allowlist; ask them before enabling it")
    if not agent and not enabled:
        fail("none_enabled", "no agent is enabled; run detect and ask the user which to enable")
    skipped = {}
    lead = lead_agent()
    vendor = AGENTS[lead]["vendor"] if lead else None
    # Stable sort: the user's order, with the lead's own vendor last.
    order = [agent] if agent else sorted(enabled, key=lambda n: AGENTS.get(n, {}).get("vendor") == vendor)
    for name in order:
        if name not in AGENTS or need not in AGENTS[name]["can"]:
            skipped[name] = f"cannot do {need}"
            continue
        info = probe(name)
        if not info["signed_in"]:
            skipped[name] = "not signed in" if info["installed"] else "not installed"
            continue
        if model:
            found = split_choice(model)
            if found[0] not in info["models"] and "models_cmd" in AGENTS[name]:
                skipped[name] = f"has no model {found[0]}"
                continue
        else:
            found = pick_model(name, tier, info["models"], need)
        if not found:
            skipped[name] = f"no model set for {tier}; see `crew.py models {name}`"
            continue
        left = quota_for(info, found[0])
        if left is not None and left < LOW_QUOTA:
            skipped[name] = f"only {left}% quota left"
            continue
        stuck = None
        if effort:
            moved = nudge_effort(name, found, 1 if effort == "up" else -1, info["models"])
            stuck = None if moved else f"{name} has no level {effort} from here; ran at the tier's own effort"
            found = moved or found
        return name, found, {k: v for k, v in (("effort_note", stuck), ("new_models", new_families(name, info["models"])),
                                               ("passed_over", skipped)) if v}
    fail("no_agent", "no enabled agent can take this task", skipped=skipped)


# --- terminals ---------------------------------------------------------------

def hc_bin():
    for c in (shutil.which("hc"), shutil.which("herdr-core"), os.path.join(HOME, ".local", "bin", "hc")):
        if c and os.path.exists(c):
            return c
    fail("no_hc", "Herdr Core (hc) is not installed: https://herdr.dev/core/")


class Terminal:
    def __init__(self, agent, argv, cwd):
        self.trust = AGENTS[agent].get("trust", {})  # question -> the answer that means yes
        self.hc = hc_bin()
        self.name = "crew-" + secrets.token_hex(3)
        code, _, err = capture([self.hc, "run", "--bg", "--no-notify", "--name", self.name,
                                "--cwd", cwd, "--", *argv])
        if code != 0:
            fail("launch_failed", err.strip()[-600:])

    def call(self, *args, timeout=30):
        return capture([self.hc, *args], timeout)

    def status(self):
        code, out, _ = self.call("get", self.name)
        try:
            d = json.loads(out)
        except ValueError:
            return "gone"
        if code != 0 or d.get("state") != "live":
            return "gone"
        return (d.get("status") or {}).get("state")

    def screen(self, lines=30):
        rows = [l.rstrip() for l in self.call("read", self.name)[1].splitlines() if l.strip()]
        text = "\n".join(rows[-lines:])
        return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", text)  # agents show the account in their header

    def trust_question(self):
        screen = self.screen()
        return next((yes for ask, yes in self.trust.items() if ask in screen), None)

    def accept_trust(self, folders):
        """Answer the folder trust question with Yes, only if it names one of exactly these folders."""
        for _ in range(4):
            rows = [l.strip() for l in self.screen().splitlines()]
            yes = self.trust_question()
            if not yes or not any(f in rows for f in folders):
                return False
            marked = [re.sub(r"^[>❯›]\s*(\d+\.\s*)?", "", l) for l in rows if re.match(r"[>❯›]\s", l)]
            if marked == [yes]:
                self.call("keys", self.name, "enter")
                return True
            self.call("keys", self.name, "down")
            time.sleep(0.5)
        return False

    def ready(self, seconds=45, trusted=None):
        """idle, or what it is stuck on. Startup can flash 'blocked', so it must last."""
        end, stuck = time.time() + seconds, 0
        while time.time() < end:
            s = self.status()
            if s in ("idle", "gone"):
                return s
            # Some agents report no status until the trust question is answered.
            stuck = stuck + 1 if s == "blocked" or self.trust_question() else 0
            if stuck >= 2 and trusted and self.accept_trust(trusted):
                trusted, stuck = None, 0
            if stuck >= 5:
                return "blocked"
            time.sleep(1)
        return "timeout"

    def ask(self, text, seconds):
        """Send one message and wait for its turn to end."""
        end = time.time() + seconds
        step = max(1, min(120, int(seconds)))
        code, out, err = self.call("send", "--wait", "--timeout", str(step), self.name, text, timeout=step + 90)
        if code not in (0, 124) and not out.strip():
            return "send_failed: " + err.strip()[-300:]
        while True:
            s = self.status()
            if s != "working":
                return s
            left = end - time.time()
            if left <= 0:
                return "timeout"
            step = max(1, int(min(120, left)))
            self.call("wait", "--timeout", str(step), self.name, timeout=step + 15)

    def close(self):
        self.call("kill", self.name)
        self.call("rm", self.name)


def new_run():
    run_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)
    path = os.path.join(WORKSPACE, "runs", run_id)
    os.makedirs(path)
    return run_id, path


def user_trusts(folder):
    real = os.path.realpath(folder)
    for root in load_config().get("trusted", []):
        root = os.path.realpath(os.path.expanduser(root))
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def launch_argv(name, choice, run_dir):
    model, effort = choice
    argv = [a.replace("{model}", model).replace("{effort}", effort or "") for a in AGENTS[name]["launch"]]
    # Session-only rule: it may write its report folder without asking. Nothing else is granted.
    if name == "agy":
        rule = {"permissions": {"allow": [f"write_file({run_dir})"]}}
        argv += ["--add-dir", run_dir, "--settings", json.dumps(rule)]
    elif name == "claude":
        rule = {"permissions": {"allow": [f"Edit(/{run_dir}/**)"]}}
        argv += ["--settings", json.dumps(rule)]
    elif name == "codex":
        argv += ["--add-dir", run_dir]
    return argv


def role_text(role):
    path = os.path.join(HERE, "..", "roles", role + ".md")
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def tree_state(cwd):
    """Fingerprint of a git work tree, including untracked file contents."""
    code, top, _ = capture(["git", "rev-parse", "--show-toplevel"], cwd=cwd)
    if code != 0:
        return None
    top = top.strip()
    status = capture(["git", "status", "--porcelain", "-uall"], cwd=top)[1]
    h = hashlib.sha256(status.encode())
    h.update(capture(["git", "rev-parse", "HEAD"], cwd=top)[1].encode())
    h.update(capture(["git", "diff", "HEAD"], cwd=top, timeout=60)[1].encode())
    extra = capture(["git", "ls-files", "-o", "--exclude-standard", "-z"], cwd=top)[1]
    for rel in filter(None, extra.split("\0")):
        try:
            st = os.stat(os.path.join(top, rel))
            h.update(f"{rel}{st.st_size}{st.st_mtime_ns}".encode())
        except OSError:
            pass
    return h.hexdigest()


def make_worktree(cwd, run_id):
    code, top, _ = capture(["git", "rev-parse", "--show-toplevel"], cwd=cwd)
    if code != 0:
        fail("not_git", "write tasks need a git repository, so the work stays in its own worktree")
    top = top.strip()
    branch = "crew/" + run_id
    path = os.path.join(HOME, ".herdr", "worktrees", os.path.basename(top), "crew-" + run_id)
    code, _, err = capture(["git", "worktree", "add", "-b", branch, path], cwd=top, timeout=60)
    if code != 0:
        fail("worktree_failed", err.strip()[-400:])
    dirty = bool(capture(["git", "status", "--porcelain"], cwd=top)[1].strip())
    return path, branch, dirty


def delegate(name, choice, cwd, run_dir, prompt, seconds, keep=False, trusted=None):
    """Returns the common part of the result. A blocked terminal stays open for the person."""
    t0 = time.time()
    report = os.path.join(run_dir, "report.md")
    with open(os.path.join(run_dir, "task.md"), "w", encoding="utf-8") as f:
        f.write(prompt)
    term = Terminal(name, launch_argv(name, choice, run_dir), cwd)
    res = {"agent": name, "model": choice[0], "effort": choice[1], "terminal": term.name, "terminal_open": True}
    keep_open = keep
    try:
        state = term.ready(trusted=trusted)
        started = state == "idle"
        if state == "idle":
            state = term.ask(prompt, seconds)
        has_report = os.path.isfile(report) and os.path.getsize(report) > 0
        if state in ("idle", "done") and has_report:
            res["status"] = "ok"
        elif state in ("idle", "done"):
            res.update(status="no_report", screen=term.screen(40))
        elif state == "blocked" or (state == "timeout" and not started):  # some questions report no status
            keep_open = True
            res.update(status="needs_person", screen=term.screen(),
                       next=PERSON.format(term.name))
        else:
            keep_open = keep_open or state == "timeout"
            res.update(status="timeout" if state == "timeout" else "error", state=state, screen=term.screen())
        if has_report:
            res["report"] = report
    finally:
        if not keep_open:
            term.close()
            res["terminal_open"] = False
    res["seconds"] = round(time.time() - t0)
    return res


# --- commands ----------------------------------------------------------------

def cmd_detect(_):
    enabled = load_config().get("enabled", [])
    with ThreadPoolExecutor(len(AGENTS)) as ex:
        found = list(ex.map(probe, AGENTS))
    for i in found:
        i["enabled"] = i["agent"] in enabled
        i["usable"] = i["enabled"] and i["signed_in"]
        models = i.pop("models", [])
        if i["signed_in"]:
            picks = {t: pick_model(i["agent"], t, models) for t in TIERS}
            i["tiers"] = {t: "@".join(filter(None, c)) for t, c in picks.items() if c}
        fresh = new_families(i["agent"], models)
        if fresh:
            i["new_models"] = fresh
        if AGENTS[i["agent"]].get("note"):
            i["note"] = AGENTS[i["agent"]]["note"]
    emit(status="ok", trusted=load_config().get("trusted", []), hc=bool(shutil.which("hc") or shutil.which("herdr-core")), agents=found,
         installed_without_adapter=[b for b in ALSO_KNOWN if shutil.which(b)], config=CONFIG)


def cmd_allow(a):
    if a.agent not in AGENTS:
        fail("unknown_agent", f"no adapter for {a.agent}", known=list(AGENTS))
    cfg = load_config()
    names = [n for n in cfg.get("enabled", []) if n != a.agent]
    cfg["enabled"] = names + [a.agent] if a.cmd == "enable" else names
    save_config(cfg)
    emit(status="ok", enabled=cfg["enabled"], config=CONFIG)


def cmd_trust(a):
    path = os.path.realpath(os.path.expanduser(a.folder))
    if a.cmd == "trust" and not os.path.isdir(path):
        fail("no_folder", path)
    if a.cmd == "trust" and path in (os.path.realpath(HOME), os.path.abspath(os.sep)):
        fail("too_wide", "trust a projects folder, not the whole home folder or disk")
    cfg = load_config()
    roots = [t for t in cfg.get("trusted", []) if t != path]
    cfg["trusted"] = roots + [path] if a.cmd == "trust" else roots
    save_config(cfg)
    emit(status="ok", trusted=cfg["trusted"], config=CONFIG)


def cmd_models(a):
    if a.agent not in AGENTS:
        fail("unknown_agent", f"no adapter for {a.agent}", known=list(AGENTS))
    live = probe(a.agent).get("models", [])
    if not live:
        fail("no_models", f"{a.agent} listed no models; is it signed in?")
    fresh = new_families(a.agent, live)
    cfg = load_config()
    picks = {t: split_choice(getattr(a, t)) for t in TIERS if getattr(a, t)}
    for model, effort in picks.values():
        if model not in live:
            fail("unknown_model", f"{model} is not offered right now", models=live)
        if not effort and any("{effort}" in part for part in AGENTS[a.agent]["launch"]):
            fail("no_effort", f"{a.agent} needs an effort too, such as {model}@medium")
    if picks or a.seen:
        cfg.setdefault("tiers", {}).setdefault(a.agent, {}).update(
            {t: {"model": m, "effort": e} for t, (m, e) in picks.items()})
        seen = cfg.setdefault("seen", {})
        seen[a.agent] = sorted(set(seen.get(a.agent, [])) | {family(m) for m in live})
        save_config(cfg)
    chosen = {t: pick_model(a.agent, t, live) for t in TIERS}
    emit(status="ok", tiers={t: "@".join(filter(None, c)) for t, c in chosen.items() if c},
         new_models=[] if picks or a.seen else fresh, models=live)


def cmd_run(a):
    if a.task_file:
        with open(a.task_file, encoding="utf-8") as f:
            task = f.read().strip()
    else:
        task = (a.task or "").strip()
    if not task:
        fail("no_task", "give a task or --task-file")
    cwd = os.path.abspath(os.path.expanduser(a.cwd))
    if not os.path.isdir(cwd):
        fail("no_folder", cwd)
    name, choice, notes = choose(a.agent, a.tier, "code", a.model, a.effort)
    # A worktree holds the same project, so it inherits the user's answer. Some agents ask about the whole
    # repository, which must then be inside the trusted folder too.
    repo = capture(["git", "rev-parse", "--show-toplevel"], cwd=cwd)[1].strip()
    trusted = [f for f in {cwd, repo} if f and user_trusts(f)]
    run_id, run_dir = new_run()
    extra = {}
    if a.role == "worker":
        cwd, branch, dirty = make_worktree(cwd, run_id)
        trusted = trusted + [cwd] if trusted else []
        extra = {"worktree": cwd, "branch": branch}
        if dirty:
            extra["warning"] = "the original folder has uncommitted changes; the worktree does not contain them"
    before = tree_state(cwd)
    prompt = (f"{role_text(a.role)}\n\nWork folder: {cwd}\n"
              f"Write your report to: {os.path.join(run_dir, 'report.md')}\n\n# Task\n\n{task}")
    res = delegate(name, choice, cwd, run_dir, prompt, a.timeout, a.keep, trusted)
    if a.role == "worker":
        extra["changed"] = capture(["git", "status", "--porcelain", "-uall"], cwd=cwd)[1].splitlines()
    elif before is None:
        extra["tree_unchanged"] = None
    else:
        extra["tree_unchanged"] = tree_state(cwd) == before
    emit(0 if res["status"] == "ok" else 1, **res, tier=a.tier, role=a.role, **extra, **notes)


def cmd_media(a):
    src = os.path.abspath(os.path.expanduser(a.file))
    ext = os.path.splitext(src)[1].lower().lstrip(".")
    if not os.path.isfile(src):
        fail("no_file", src)
    if ext not in VIDEO | AUDIO | CONVERT:
        fail("bad_format", f".{ext} is not supported", supported=sorted(VIDEO | AUDIO | CONVERT))
    name, choice, notes = choose(a.agent, a.tier, "media", a.model, a.effort)
    _, run_dir = new_run()
    # Only this file is copied in, so the helper does not see its neighbours.
    copy = os.path.join(run_dir, "input." + ("wav" if ext in CONVERT else ext))
    if ext not in CONVERT:
        shutil.copyfile(src, copy)
    else:
        if shutil.which("afconvert"):
            cmd = ["afconvert", "-f", "WAVE", "-d", "LEI16", src, copy]
        elif shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-loglevel", "error", "-i", src, copy]
        else:
            fail("no_converter", f".{ext} must be converted to wav first; install ffmpeg")
        code, _, err = capture(cmd, 300)
        if code != 0:
            fail("convert_failed", err.strip()[-300:])
    transcript = os.path.join(run_dir, "transcript.md")
    prompt = (f"{role_text('listener')}\n\nFile: {copy}\nTranscript file: {transcript}\n"
              f"Write your report to: {os.path.join(run_dir, 'report.md')}\n"
              f"Focus: {a.focus or 'none given; cover what matters'}")
    try:
        res = delegate(name, choice, WORKSPACE, run_dir, prompt, a.timeout, a.keep)
    finally:
        if os.path.exists(copy):
            os.remove(copy)  # do not leave copies of recordings in the cache
    if os.path.isfile(transcript):
        res["transcript"] = transcript
    emit(0 if res["status"] == "ok" else 1, **res, tier=a.tier, **notes)


def image_size(path):
    if shutil.which("sips"):
        out = capture(["sips", "-g", "pixelWidth", "-g", "pixelHeight", path])[1]
        m = re.findall(r"pixel(?:Width|Height):\s*(\d+)", out)
    else:
        out = capture(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                       "stream=width,height", "-of", "csv=p=0", path])[1]
        m = re.findall(r"\d+", out)
    return (int(m[0]), int(m[1])) if len(m) >= 2 else None


def fit_image(src, out, size):
    """Convert to out's format; with size, scale to cover it and crop the centre."""
    fmt = "png" if out.lower().endswith(".png") else "jpeg"
    if shutil.which("sips"):
        steps = [["sips", "-s", "format", fmt, src, "--out", out]]
        if size:
            w, h = size
            nw, nh = image_size(src)
            k = max(w / nw, h / nh)
            steps += [["sips", "-z", str(max(h, round(nh * k))), str(max(w, round(nw * k))), out],
                      ["sips", "-c", str(h), str(w), out]]
    elif shutil.which("ffmpeg"):
        vf = []
        if size:
            w, h = size
            vf = ["-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"]
        steps = [["ffmpeg", "-loglevel", "error", "-y", "-i", src, *vf, out]]
    elif fmt == "jpeg" and not size:
        shutil.copyfile(src, out)
        return
    else:
        fail("no_converter", "png output and resizing need sips (macOS) or ffmpeg", source=src)
    for s in steps:
        code, _, err = capture(s, 60)
        if code != 0:
            fail("convert_failed", err.strip()[-300:], source=src)


def cmd_image(a):
    out = os.path.abspath(os.path.expanduser(a.out))
    if not out.lower().endswith((".png", ".jpg", ".jpeg")):
        fail("bad_format", "--out must end in .png or .jpg")
    if os.path.exists(out) and not a.overwrite:
        fail("exists", f"{out} exists; pass --overwrite to replace it")
    size = None
    if a.size:
        m = re.fullmatch(r"(\d+)x(\d+)", a.size)
        if not m or not int(m.group(1)) or not int(m.group(2)):
            fail("bad_size", "--size must look like 1920x1080")
        size = (int(m.group(1)), int(m.group(2)))
    aspect = a.aspect
    if not aspect:
        want = size[0] / size[1] if size else 1
        aspect = min(ASPECTS, key=lambda r: abs(int(r.split(":")[0]) / int(r.split(":")[1]) - want))
    refs = [os.path.abspath(os.path.expanduser(r)) for r in a.ref]
    for r in refs:
        if not os.path.isfile(r):
            fail("no_file", r)
    _, (model, _), _ = choose("agy", "fast", "image")
    os.makedirs(WORKSPACE, exist_ok=True)
    token = "img" + secrets.token_hex(3)
    t0 = time.time()
    # A terminal, not `agy -p`: print mode cannot answer the subagent prompt and is refused.
    term = Terminal("agy", ["agy", "--model", model], WORKSPACE)
    found, problem, keep_open = None, None, False
    try:
        if term.ready() != "idle":
            problem = "not_ready"
        else:
            brief = " ".join(a.brief.split())
            term.call("send", term.name, (
                "Call your image-generator subagent once and pass it exactly this: call generate_image exactly "
                f"once. ImageName: '{token}'. AspectRatio: '{aspect}'. "
                f"ImagePaths: {json.dumps(refs) if refs else 'omit'}. Prompt: {json.dumps(brief, ensure_ascii=False)}. "
                "Do not polish, regenerate, verify, convert or copy anything, and run no commands. "
                "Then reply with only the image path."), timeout=90)
            answered = {"subagent": 0, "image": 0}
            while time.time() - t0 < a.timeout and not found:
                hits = [p for e in ("jpg", "jpeg", "png", "webp")
                        for p in glob.glob(os.path.join(AGY_BRAIN, "*", token + "*." + e))]
                if hits:
                    path = max(hits, key=os.path.getmtime)
                    before = os.path.getsize(path)
                    time.sleep(1)
                    if before and os.path.getsize(path) == before:
                        found = path
                    continue
                screen = term.screen(16)
                broke = re.search(r"generate_image failed.*|HTTP 5\d\d.*|No capacity available.*", screen)
                if broke:
                    problem = "service_failed"
                    break
                other = re.search(r"needs approval for (\w+)", screen)
                # Exactly two questions are answered, for this conversation only. Any other stops the run.
                if "Grant requested permission?" in screen:
                    if "tool:invoke_subagent" not in screen or answered["subagent"] >= 3:
                        problem = "needs_person"
                        break
                    term.call("keys", term.name, "down", "enter")
                    answered["subagent"] += 1
                elif other and other.group(1) == "GenerateImage" and answered["image"] < 3:
                    term.call("keys", term.name, "ctrl+k")
                    answered["image"] += 1
                elif other and other.group(1) != "SendMessage":
                    problem = "needs_person"
                    break
                time.sleep(2)
        if not found:
            asked = term.status() == "blocked"
            keep_open = asked or problem == "needs_person"
            fail("needs_person" if keep_open else problem or "timeout", "no image was made", screen=term.screen(30),
                 **({"terminal": term.name, "next": PERSON.format(term.name)} if keep_open else {}))
    finally:
        if not keep_open:
            term.close()
    os.makedirs(os.path.dirname(out), exist_ok=True)
    fit_image(found, out, size)
    native, final = image_size(found), image_size(out)
    scale = round(max(final[0] / native[0], final[1] / native[1]), 2) if native and final else None
    emit(status="ok", out=out, model=model, aspect=aspect, native=native, final=final, upscale=scale,
         source=found, seconds=round(time.time() - t0))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("detect").set_defaults(fn=cmd_detect)
    for c in ("enable", "disable"):
        s = sub.add_parser(c)
        s.add_argument("agent")
        s.set_defaults(fn=cmd_allow)

    for c in ("trust", "untrust"):
        s = sub.add_parser(c)
        s.add_argument("folder")
        s.set_defaults(fn=cmd_trust)
    s = sub.add_parser("models")
    s.add_argument("agent")
    for t in TIERS:
        s.add_argument("--" + t, metavar="MODEL[@EFFORT]")
    s.add_argument("--seen", action="store_true", help="keep the tiers, stop reporting the new models")
    s.set_defaults(fn=cmd_models)

    def common(s, tier, timeout):
        s.add_argument("--agent", help="default: first enabled agent that can do it")
        s.add_argument("--tier", choices=TIERS, default=tier)
        s.add_argument("--effort", choices=["up", "down"], help="same model, one effort level more or less")
        s.add_argument("--model", help="exact MODEL[@EFFORT]; overrides --tier")
        s.add_argument("--timeout", type=int, default=timeout, help="seconds")
        s.add_argument("--keep", action="store_true", help="leave the terminal open for follow-ups")

    s = sub.add_parser("run")
    s.add_argument("task", nargs="?")
    s.add_argument("--task-file")
    s.add_argument("--role", choices=["reviewer", "researcher", "worker"], required=True)
    s.add_argument("--cwd", default=".")
    common(s, "mid", 900)
    s.set_defaults(fn=cmd_run)
    s = sub.add_parser("media")
    s.add_argument("file")
    s.add_argument("--focus")
    common(s, "mid", 900)
    s.set_defaults(fn=cmd_media)
    s = sub.add_parser("image")
    s.add_argument("brief")
    s.add_argument("--out", required=True)
    s.add_argument("--aspect", choices=ASPECTS)
    s.add_argument("--size", help="WxH; scaled to cover, centre-cropped")
    s.add_argument("--ref", action="append", default=[], help="image to edit or follow (repeatable)")
    s.add_argument("--timeout", type=int, default=300)
    s.add_argument("--overwrite", action="store_true")
    s.set_defaults(fn=cmd_image)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
