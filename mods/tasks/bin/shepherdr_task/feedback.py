"""Problems in Shepherdr itself (SHEP-78): an agent that hits one (a Shepherdr, shepherdr-task, web or window
feature that doesn't work as meant, a command failing like our bug, the person's frustration with
Shepherdr) offers, once, to fix it in the person's fork of Shepherdr, and starts that only with their yes.

- Any agent that isn't an Assistant (a task worker, its reviewer, an automation's run, an agent
  tab) runs `shepherdr-task feedback "<one line>" --details "…"`: it returns at once and its Assistant
  gets one <shepherdr-news event="feedback"> line (held while the person writes to it, as other news),
  so the agent carries on. A reviewer usually puts it in its findings for its worker instead.
- The Assistant runs the same command for a problem it noticed itself or was told: it says whether
  to offer (never twice for one problem, never after the person's No, never while its fix is under
  way), then asks with its question tool. On yes: `--yes` writes the fix's brief, redacted (it can end
  up in a public pull request), and prints the exact `shepherdr-task add` and `start` that make it one
  task in the fork's own checkout here. On no: `--no`, remembered.
- The fork is found, never guessed: feedback_repo() says which repo, checkout_of() its folder.
- An issue only when the person asks for one in so many words, which nothing here proposes: `--file`
  searches the repo's open issues for a duplicate first, then files a redacted issue with gh (or
  `--comment <n>` adds to the duplicate). It goes to the fork; the original project only by its
  name (`--repo`).
- Settings: the offers (agents.feedback, on unless turned off, per space or Everywhere) and the fork
  (agents.feedback_repo, Everywhere's; empty: the repo the installed copy came from).

One problem is the words of its one line (key_of); what happened to it is kept in STATE."""

import fcntl
import hashlib
import json
import os
import platform
import pwd
import re
import shlex
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager

from .base import APP_HOME, ENTRY, Fail, GH, git, HOME, hc_json, now, own_core_check, run, SHARE, STORE
from .settings import DEFAULTS, bare, read_settings

STATE = os.path.join(STORE, ".feedback.json")
REPO = "eliasstravik/shepherdr"    # the original project: nothing goes there unless the person names it
AGAIN_MS = 12 * 3600000            # told or offered: not again within this (about a working session)
FILING_MS = 10 * 60000             # a filing under way (another --file waits this long), or a yes whose task isn't added yet
KEEP_MS = 90 * 24 * 3600000        # what's remembered of a problem, the person's No too
LINE_MAX = 160
FIELD_MAX = 1500                   # a body section's length: never a log pasted whole
FIELD_LINES = 25
FIELDS = [("goal", "Goal"), ("happened", "What happened"), ("tried", "What was tried"), ("expected", "Expected"),
          ("fix", "Suggested fix"), ("repro", "Steps to reproduce")]
STOP = set("a an and are as at be but by can could did do does doesnt dont for from had has have i in is isnt it its "
           "me my no not of on or our so that the their them then there these this to too was wasnt we were what when "
           "where which while who why will with wont would you your".split())


# What every agent that isn't an Assistant is told at its session's start (reactions.agent_note), with offers on.
AGENT_NOTE = ("Problems in Shepherdr (offers to fix them are on in Settings): when Shepherdr itself misbehaves, not the project's own code (a Shepherdr, "
              "shepherdr-task, web app or window feature that doesn't work as meant, a Shepherdr command failing like a bug, the person "
              "frustrated with Shepherdr), run shepherdr-task feedback \"<one line>\" --details \"<goal, what was tried, what went wrong, "
              "expected, suggested fix>\" once per problem and carry on: it returns at once and the space's Assistant asks the "
              "person whether to fix it in their fork of Shepherdr. Never file an issue or start that fix yourself; no secrets, "
              "private paths or whole logs.")


# ---- the settings ---------------------------------------------------------------------------

def feedback_on(space=None, d=None):
    """Whether agents offer to fix Shepherdr (agents.feedback) in a space: its own, else Everywhere's, else on."""
    d = read_settings() if d is None else d
    own = (d.get("spaces") or {}).get(bare(space)) if space else None
    for layer in (own, d.get("everywhere")):
        a = layer.get("agents") if isinstance(layer, dict) else None
        if isinstance(a, dict) and isinstance(a.get("feedback"), bool):
            return a["feedback"]
    return DEFAULTS["agents"]["feedback"]


def repo_of(value):
    """owner/name from a repo setting ("owner/name", a github.com URL), else None."""
    v = str(value or "").strip()
    v = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", v).rstrip("/")
    v = re.sub(r"\.git$", "", v)
    return v if re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", v) else None


def origin_of(folder):
    """The GitHub repo (owner/name) a checkout's origin is, else None."""
    ok, out, _ = git(folder, "remote", "get-url", "origin")
    m = re.search(r"(?:^|[@/])github\.com[:/](.+)$", out) if ok else None
    return repo_of(m[1]) if m else None


def feedback_repo(d=None):
    """The person's fork of Shepherdr, where a problem in it is fixed: Everywhere's agents.feedback_repo, else the repo
    the installed copy came from (its source checkout's origin). None when neither names one, or it is the original project."""
    d = read_settings() if d is None else d
    a = (d.get("everywhere") or {}).get("agents") if isinstance(d.get("everywhere"), dict) else None
    repo = repo_of((a or {}).get("feedback_repo") if isinstance(a, dict) else None)
    if not repo:
        src = installed().get("source")
        # its own .git: a copy without one would answer for whatever repo its folder sits in
        repo = origin_of(src) if src and os.path.exists(os.path.join(src, ".git")) else None
    return repo if repo and repo.lower() != REPO.lower() else None


def checkout_of(repo):
    """The fork's checkout on this machine: a folder Shepherdr already knows (a task list's or a space's) whose origin is
    `repo`, else None, never a guess. Never the one the installed copy came from: updates read that."""
    from .launch import core_spaces
    from .store import locate, read_list, store_files
    src = installed().get("source")
    for folder in dict.fromkeys([read_list(p)["folder"] for p in store_files()] + [x["folder"] for x in core_spaces()]) if repo else ():
        try:
            main = locate(folder)["folder"]
        except Fail:
            continue  # gone
        if not (src and os.path.realpath(src) == os.path.realpath(main)) and (origin_of(main) or "").lower() == repo.lower():
            return main
    return None


def no_place(repo):
    """Why a fix can't start on this machine, in plain words."""
    return (f"There is no checkout of {repo} in the folders Shepherdr knows on this machine (the one Shepherdr was installed "
            "from doesn't count: updates read it).") if repo else \
        "No fork of Shepherdr is known here: the agents.feedback_repo setting names none, nor does the installed copy's source."


# ---- one problem ----------------------------------------------------------------------------

def one_line(text, n=LINE_MAX):
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def words_of(line):
    return [w for w in re.findall(r"[a-z0-9]+", str(line).lower().replace("'", "")) if w not in STOP]


def key_of(line):
    """A problem's key: the words of its one line that say something, in order."""
    return hashlib.sha1(" ".join(words_of(line)).encode()).hexdigest()[:10]


@contextmanager
def problems():
    """STATE's {key: {line, state, at, space, ...}} under its lock (an agent and the Assistant may
    write it at once). state: told (sent to the Assistant), offered, declined, fixing (the person said yes: its
    fix's folder, title and brief), filed (later: an older version's, noted to offer once the person is back)."""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(STATE) as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        ps = d.get("problems") if isinstance(d.get("problems"), dict) else {}
        for k in [k for k, p in ps.items() if now() - (p.get("at") or 0) > KEEP_MS and p.get("state") != "filed"]:
            ps.pop(k)
        yield ps
        tmp = f"{STATE}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump({"problems": ps}, f)
        os.replace(tmp, STATE)


def recent(p):
    return now() - (p.get("at") or 0) < AGAIN_MS


def sha(text):
    return hashlib.sha1(str(text or "").strip().encode()).hexdigest()


def fix_task(p):
    """The task a problem's yes became, while the checkout's list has it; None: never added, or removed since."""
    from .store import read_list, store_path
    if not p or p.get("state") != "fixing" or not os.path.isdir(p.get("folder") or ""):
        return None
    return next((t for t in (read_list(store_path(p["folder"])[1]) or {}).get("tasks") or []
                 if (t.get("created") or 0) >= p["at"] and (t.get("title") == p.get("title") or sha(t.get("prompt")) == p.get("brief"))), None)


def under_way(p):
    """What to say when a problem's fix is a task already (or about to be one: the person just said yes), else None."""
    t = fix_task(p)
    if t:
        return (f"Fixed in the person's fork already (\"{t.get('title')}\" is done): it comes here with the next update."
                if t.get("state") == "done" else f"Its fix is under way already (\"{t.get('title')}\", a task in the person's fork).")
    if (p or {}).get("state") == "fixing" and now() - (p.get("at") or 0) < FILING_MS:
        return "The person said yes to its fix just now: its task is being added."
    return None


# ---- redaction ------------------------------------------------------------------------------

SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),  # a JWT
    # a long run of letters and digits mixed (a key, a token): 32 or more
    re.compile(r"(?<![\w/.-])(?=[A-Za-z0-9+/_-]*\d)(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{32,}={0,2}(?![\w/.-])"),
]
NAMED_SECRET = re.compile(r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|CREDENTIALS?)[A-Z0-9_]*)"
                          r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)")
BEARER = re.compile(r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{12,}")
URL_AUTH = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+(?::[^/\s@]*)?@")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
HOME_PATH = re.compile(r"(?:/home|/Users)/[^/\s'\"`]+")
TAILNET = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.ts\.net\b")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def private_words():
    """Words that name this machine and its people: the account, its full name, git's user name,
    the host's name. Longest first, so a full name goes before its parts."""
    out = set()
    try:
        pw = pwd.getpwuid(os.getuid())
        out.add(pw.pw_name)
        out.update(x.strip() for x in (pw.pw_gecos or "").split(",")[:1])
    except KeyError:
        pass
    out.add(os.path.basename(HOME.rstrip("/")))
    try:
        r = subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True, timeout=3)
        out.add(r.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    host = socket.gethostname()
    out.update([host, host.split(".")[0]])
    words = {w for x in out for w in [x, *x.split()] if w and len(w) >= 3 and w.lower() not in ("root", "user", "admin", "localhost")}
    return sorted(words, key=len, reverse=True)


def redact(text, private=None):
    """Text fit for a public issue or pull request: secrets, tokens, credentials in URLs, e-mail addresses, home
    paths (made ~), tailnet names and IP addresses, and the names of this machine and its people
    gone. private: the words to hide (private_words() when None)."""
    s = str(text or "")
    s = HOME_PATH.sub("~", s.replace(HOME.rstrip("/") + "/", "~/")) if HOME.rstrip("/") else HOME_PATH.sub("~", s)
    for rx in SECRETS:
        s = rx.sub("<redacted>", s)
    s = NAMED_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", s)
    s = BEARER.sub(lambda m: f"{m.group(1)} <redacted>", s)
    s = URL_AUTH.sub(r"\1<redacted>@", s)
    s = EMAIL.sub("<email>", s)
    s = TAILNET.sub("<host>", s)
    s = IPV4.sub("<ip>", s)
    for w in private_words() if private is None else private:
        s = re.sub(rf"(?i)(?<![\w-]){re.escape(w)}(?![\w-])", "<name>", s)
    return s


def trim(text):
    """A section's words, never a log whole: at most FIELD_LINES lines and FIELD_MAX characters."""
    s = str(text or "").strip()
    lines = s.split("\n")
    if len(lines) > FIELD_LINES:
        s = "\n".join(lines[:FIELD_LINES]) + "\n… (cut)"
    return s if len(s) <= FIELD_MAX else s[:FIELD_MAX].rstrip() + " … (cut)"


# ---- the report, the fix's brief and the issue ----------------------------------------------

def installed():
    """The install's record: its version, and the checkout it came from (<SHARE>/installed.json; a machine not
    switched to 3.2 yet keeps it in Herdr's app folder). {} when there is none."""
    for p in (os.path.join(SHARE, "installed.json"), os.path.join(HOME, ".local", "share", "shepherdr", "installed.json"),
              os.path.join(APP_HOME, "data", "shepherdr", "installed.json")):
        try:
            with open(p) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("version"):
            return d
    return {}


def shepherdr_version():
    return str(installed().get("version") or "unknown")


def os_words():
    if platform.system() == "Darwin":
        return f"macOS {platform.mac_ver()[0] or ''} ({platform.machine()})".replace("  ", " ")
    try:
        with open("/etc/os-release") as f:
            name = next((l.split("=", 1)[1].strip().strip('"') for l in f if l.startswith("PRETTY_NAME=")), None)
    except OSError:
        name = None
    return f"{name or platform.system()} ({platform.machine()})"


def cli_version(agent):
    """`<cli> --version`'s first line, for claude or codex; else ''."""
    if agent not in ("claude", "codex"):
        return ""
    try:
        r = subprocess.run([agent, "--version"], capture_output=True, text=True, timeout=5)
        return one_line(r.stdout.split("\n")[0], 60) if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def environment(agent=None, surface=None):
    agent = agent if agent in ("claude", "codex") else None
    names = {"claude": "Claude Code", "codex": "Codex"}
    v = cli_version(agent) if agent else ""
    return {"shepherdr": shepherdr_version(), "os": os_words(),
            "agent": (f"{names[agent]} {v}".strip() if agent else "not known"),
            "surface": {"web": "the web app", "window": "the Herdr window", "both": "the web app and the Herdr window"}.get(surface or "", "not stated")}


def sections(fields, env):
    """What is known of the problem: each section (Not known when empty), then Environment."""
    parts = []
    for key, head in FIELDS:
        words = trim(fields.get(key))
        parts.append(f"## {head}\n\n{words or '_Not known._'}")
    parts.append("## Environment\n\n" + "\n".join([
        f"- Shepherdr: {env.get('shepherdr') or 'unknown'}",
        f"- Machine: {env.get('os') or 'unknown'}",
        f"- Agent CLI: {env.get('agent') or 'not known'}",
        f"- Used from: {env.get('surface') or 'not stated'}",
    ]))
    return parts


def issue_body(line, fields, env, private=None):
    """The issue's body, redacted."""
    return redact("\n\n".join([*sections(fields, env), "_Filed by a Shepherdr agent because the person asked for it._"]), private)


def fix_brief(line, fields, env, repo, base, private=None):
    """The brief of the fix's task: the problem in the person's words, redacted as an issue is, then what done means."""
    return "\n\n".join([
        "Shepherdr itself has a problem. Fix it here, in the person's own fork of it.",
        redact("\n\n".join([f"## The problem\n\n{line}", *sections(fields, env)]), private),
        "## Done when\n\n" + "\n".join([
            "- You reproduced it first, and a test that fails before the fix passes after it: show both.",
            f"- The work starts from the newest {base or 'main branch'} of {repo}, and its pull request goes to {repo} only.",
            "- Nothing goes to the project it was forked from: no issue, no pull request, no comment.",
            "- The code, tests, commits and pull request may be public: no secret, private path, project's or person's name in them.",
        ])]) + "\n"


def search_terms(line):
    """The words a duplicate search uses: the line's telling words once redacted (it leaves this
    machine too), at most six."""
    marks = {"redacted", "name", "email", "host", "ip"}
    return [w for w in words_of(redact(line)) if len(w) > 2 and w not in marks][:6]


def duplicates(repo, line):
    """Open issues in the repo that may be this one: [{number, title, url}] (gh issue list's search;
    all six words first, then the first three)."""
    words = search_terms(line)
    for ws in (words, words[:3]) if len(words) > 3 else (words,):
        if not ws:
            return []
        r = run([GH, "issue", "list", "--repo", repo, "--state", "open", "--search", " ".join(ws),
                 "--json", "number,title,url", "--limit", "5"])
        if r.returncode != 0:
            raise Fail("Couldn't search the repo's issues: " + one_line((r.stderr or r.stdout).strip() or "gh failed", 200)
                       + ". Is gh signed in (gh auth status)?")
        try:
            found = [x for x in json.loads(r.stdout or "[]") if isinstance(x, dict) and x.get("number")]
        except ValueError:
            found = []
        if found:
            return [{"number": x["number"], "title": x.get("title") or "", "url": x.get("url") or ""} for x in found]
    return []


def gh_with_body(args, body):
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
        f.write(body)
    try:
        r = run([*args, "--body-file", f.name])
    finally:
        os.unlink(f.name)
    if r.returncode != 0:
        raise Fail(one_line((r.stderr or r.stdout).strip() or "gh failed", 300))
    urls = re.findall(r"https://\S+", r.stdout or "")
    return urls[-1] if urls else (r.stdout or "").strip()


# ---- the command ----------------------------------------------------------------------------

def me():
    addr = os.environ.get("HC_TERMINAL_ID")
    k = hc_json("get", addr) if addr else None
    return addr, k or {}


def agent_of(k):
    """The CLI an agent runs (claude, codex), from its label or its program, else None."""
    from .settings import agent_key
    labels = k.get("labels") or {}
    argv = (k.get("foreground") or {}).get("argv") or k.get("argv") or []
    return labels.get("shepherdr.agent") or (agent_key([str(x) for x in argv]) if argv else None)


def task_ref(labels):
    """The caller's task as people name it (SHEP-7), from its shepherdr.task label, else None."""
    slug, _, n = str(labels.get("shepherdr.task") or "").rpartition("#")
    if not slug or not n:
        return None
    try:
        with open(os.path.join(STORE, f"{slug}.json")) as f:
            d = json.load(f)
        pre = d.get("prefix")
        t = next((t for t in d.get("tasks") or [] if str(t.get("id")) == n), None)
        return (f"{pre}-{n}" if pre else f"#{n}"), (t or {}).get("title")
    except (OSError, ValueError, AttributeError):
        return None


def queue_news(to, text):
    """Hands the news line to a background shepherdr-task that holds it for the Assistant (news.hold,
    sent by the scheduler's next pass): the held messages' lock may be busy for seconds while a
    send goes out, and a report never waits on it."""
    subprocess.Popen([sys.executable, ENTRY, "_hold-news", to, text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def news_line(ref, title, line, details, key):
    attr = lambda x: str(x).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    more = one_line(details, 900)
    # SHEP-322: named by its task's title; the key rides only in the tag.
    text = (f"\"{one_line(title, 80)}\" feedback: " if title else "Feedback: ") + line + (f" · {more}" if more else "")
    return f'<shepherdr-news task="{attr(ref)}" event="feedback" key="{key}">{text.replace("<", "‹").replace(">", "›")}</shepherdr-news>'


def offer_words(line, key, repo, folder):
    once = "when you're between things (never mid-work, never while the person is in the middle of something urgent)"
    if not folder:
        return (f"It can't be fixed from here yet. {no_place(repo)} Say both to the person once, {once}, in plain words: what is "
                f"wrong ({line}), and why you can't fix it here. Never guess a folder, and offer nothing else instead.")
    return (f"Offer it once, {once}: say in one line what is wrong ({line}), then ask with your question tool \"Can I fix this in "
            f"your fork?\" with Yes and No. Yes: shepherdr-task feedback --key {key} --yes --title \"<the fix, at most 30 "
            f"characters>\" --happened … --expected … --repro … --tried … --fix … --surface web|window: it writes the task's brief "
            f"and prints the exact shepherdr-task add and start to run, in {folder} ({repo}). "
            f"No: shepherdr-task feedback --key {key} --no.")


def cmd_feedback(args):
    own_core_check()
    from .launch import caller_space, is_coordinator
    from .output import say
    from . import reactions
    line = one_line(args.line)
    addr, k = me()
    labels = k.get("labels") or {}
    assistant = bool(k) and is_coordinator(k)
    d = read_settings()
    space = caller_space() or reactions.space_of(k, d)
    if args.list:
        with problems() as ps:
            rows = [{"key": key, **p} for key, p in ps.items() if p.get("state") in ("told", "later")
                    and (not space or not p.get("space") or bare(p["space"]) == bare(space))]
        return say(args, rows, "\n".join(f"{r['key']}  {r['state']}  {r['line']}" for r in rows) or "Nothing waits to be offered.")
    if not line and not args.key:
        raise Fail("Say the problem in one line: shepherdr-task feedback \"Ready refused a reviewed commit\" --details \"…\"")
    if (args.yes or args.file or args.no) and not assistant:
        raise Fail("Only an Assistant asks the person and acts on their answer: run shepherdr-task feedback \"<one line>\" "
                   "--details \"…\" and your Assistant offers to fix it. Carry on with your work.")
    key = args.key or key_of(line)
    on = feedback_on(space, d)
    with problems() as ps:
        p = ps.get(key)
        line = line or (p or {}).get("line") or ""
        if args.no:
            ps[key] = {**(p or {}), "line": line, "state": "declined", "at": now(), "space": space}
            return say(args, {"key": key, "state": "declined"}, "Remembered: the person said no. Never offer this one again.")
        if not on and not args.dry_run:
            return say(args, {"key": key, "sent": False, "why": "off"},
                       "Offers to fix Shepherdr are off in Settings: " + ("nothing filed." if args.file else "nothing to add." if args.yes
                                                                         else "nothing sent, nothing to offer. Carry on."))
        if not args.file and not args.yes:
            return offer_or_tell(args, ps, key, p, line, k, addr, labels, assistant, space, d)
        if not line:
            raise Fail(f"No problem is known here by the key {key}: say it in one line too.")
        known = dict(p or {})
        if args.file and not args.dry_run:
            if known.get("state") == "filed":
                return say(args, {"key": key, "filed": True, "url": known.get("url")}, f"Already filed: {known.get('url')}. Nothing filed again.")
            if known.get("state") == "filing" and now() - (known.get("at") or 0) < FILING_MS:
                return say(args, {"key": key, "filed": False, "why": "filing"}, "It's being filed right now: nothing filed again.")
            ps[key] = {**known, "line": line, "state": "filing", "at": now()}
    if args.yes:
        return fix_it(args, key, known, line, d, agent_of(k))
    # Filing talks to GitHub: outside the lock, so an agent's report never waits on it. Marked
    # "filing" meanwhile, so a second --file of the same problem can't file it twice.
    try:
        return file_it(args, key, known, line, d, agent_of(k))
    finally:
        if not args.dry_run:
            with problems() as ps:
                if (ps.get(key) or {}).get("state") == "filing":  # not filed (duplicates found, or gh failed): as it was
                    if known:
                        ps[key] = known
                    else:
                        ps.pop(key, None)


def offer_or_tell(args, ps, key, p, line, k, addr, labels, assistant, space, d):
    """No answer yet, under STATE's lock: an Assistant is told whether to offer; any other agent's
    report goes to its Assistant as news, once per problem."""
    from .launch import coordinator_in
    from .output import say
    state = (p or {}).get("state")
    if state == "filing" and now() - (p.get("at") or 0) < FILING_MS:
        return say(args, {"key": key, "sent": False, "why": "filing"}, "Your Assistant is filing this one right now: nothing to do. Carry on.")
    if state == "declined":
        return say(args, {"key": key, "sent": False, "why": "declined"}, "The person said no to this before: nothing to do. Carry on.")
    if state == "filed":
        return say(args, {"key": key, "sent": False, "why": "filed", "url": p.get("url")},
                   f"Already filed: {p.get('url')}. Nothing to do. Carry on.")
    fixing = under_way(p)
    if fixing:
        return say(args, {"key": key, "sent": False, "why": "fixing"}, f"{fixing} Nothing to do. Carry on.")
    entry = {**(p or {}), "line": line, "at": now(), "space": space,
             **({"details": trim(args.details)} if args.details else {}),
             **({"agent": agent_of(k)} if agent_of(k) and not assistant else {})}
    if assistant:
        if state == "offered" and recent(p):
            return say(args, {"key": key, "offer": False, "why": "offered"}, "Already offered: don't offer it again.")
        ps[key] = {**entry, "state": "offered"}
        repo = feedback_repo(d)
        folder = checkout_of(repo)
        return say(args, {"key": key, "offer": bool(folder), "repo": repo, "folder": folder}, offer_words(line, key, repo, folder))
    if state in ("told", "offered", "later") and recent(p):
        return say(args, {"key": key, "sent": False, "why": "told"}, "Your Assistant already has this one: nothing sent. Carry on.")
    to = coordinator_in(space)
    if not to:
        return say(args, {"key": key, "sent": False, "why": "no-assistant"},
                   "No Assistant runs here to offer it: nothing sent. Say it in one line in your final message. Carry on.")
    ref, title = task_ref(labels) or (k.get("name") or addr or "Agent", None)
    queue_news(to, news_line(ref, title, line, args.details, key))
    ps[key] = {**entry, "state": "told", "by": ref}
    return say(args, {"key": key, "sent": True, "to": to},
               "Sent to your Assistant: it asks the person whether to fix it in their fork. Carry on with your work.")


def known_of(args, p, agent):
    """(fields, environment) of a problem: what the command was given, and what its first report said."""
    fields = {f: getattr(args, f, None) for f, _ in FIELDS}
    if not fields.get("happened") and p.get("details"):
        fields["happened"] = p["details"]
    return fields, environment(p.get("agent") or agent, args.surface)


def fix_it(args, key, p, line, d, agent):
    """The person said yes to the fix: its brief, redacted, in a file, and the exact commands that make it one task in the
    fork's own checkout here. Adds and starts nothing itself; notes the fix as under way."""
    from .github import gh
    from .launch import default_branch
    from .output import say
    from .settings import space_base, worktrees_on
    from .store import Store, locate
    t = fix_task(p)
    if t and not args.dry_run:
        return say(args, {"key": key, "fix": False, "why": "fixing"}, f"{under_way(p)} Add nothing again.")
    repo = feedback_repo(d)
    folder = checkout_of(repo)
    if not folder:
        raise Fail(f"{no_place(repo)} Tell the person so in plain words; never guess a folder.")
    s = Store(locate(folder), write=False)
    # said with --base, so it never starts from whatever branch the folder happens to be on (without worktrees a task has none)
    base = (space_base(s) or default_branch(folder) or "") if worktrees_on(s) else ""
    title = redact(one_line(args.title or line, 120)).lstrip("- ")
    fields, env = known_of(args, p, agent)
    brief = fix_brief(line, fields, env, repo, base)
    if args.dry_run:
        return say(args, {"repo": repo, "folder": folder, "title": title, "brief": brief},
                   f"Draft for {folder} ({repo}; nothing noted, nothing to add yet):\n\nTitle: {title}\n\n{brief}")
    with tempfile.NamedTemporaryFile("w", prefix="shepherdr-fix-", suffix=".md", delete=False) as f:
        f.write(brief)
    q = shlex.quote
    steps = [f"shepherdr-task add {q(title)} --folder {q(folder)}" + (f" --base {q(base)}" if base else "") + f" --prompt-file {q(f.name)}",
             f"shepherdr-task start {q(title)} --folder {q(folder)}"]
    # Its pull request goes where gh takes this folder to be: the original project, in a fork gh cloned itself
    ok, seen, _ = gh("repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner", cwd=folder)
    if ok and seen and seen.lower() != repo.lower():
        steps.insert(0, f"(cd {q(folder)} && gh repo set-default {q(repo)})")
    with problems() as ps:
        ps[key] = {**ps.get(key, p), "line": line, "state": "fixing", "at": now(), "folder": folder, "title": title, "brief": sha(brief)}
    return say(args, {"key": key, "fix": True, "repo": repo, "folder": folder, "title": title, "brief": f.name, "run": steps},
               f"The brief is written, for {repo} only. Run these, one after the other, as they are:\n" + "\n".join(steps) +
               "\nThen tell the person in one line that its fix has started.")


def file_it(args, key, p, line, d, agent):
    """The person asked for an issue: a duplicate search first, then the issue (or a comment on one). Runs
    outside STATE's lock (gh may be slow); notes it as filed after."""
    from .output import say
    repo = repo_of(args.repo) or feedback_repo(d)
    if not repo:
        raise Fail(f"No fork of Shepherdr is known here to file it on. Only when the person asked for an issue on the original "
                   f"project, in so many words: --repo {REPO}.")
    p = p or {}
    fields, env = known_of(args, p, agent)
    title = redact(one_line(args.title or line, 120))
    body = issue_body(line, fields, env)
    dups = [] if args.new else duplicates(repo, line) if not args.comment else []
    if args.dry_run:
        out = {"repo": repo, "title": title, "body": body, "duplicates": dups}
        return say(args, out, f"Draft for {repo} (nothing filed):\n\nTitle: {title}\n\n{body}" +
                   ("\n\nPossible duplicates: " + "; ".join(f"#{x['number']} {x['title']}" for x in dups) if dups else ""))
    if dups:
        return say(args, {"key": key, "filed": False, "duplicates": dups},
                   "Possible duplicates are open:\n" + "\n".join(f"- #{x['number']} {x['title']} {x['url']}" for x in dups) +
                   f"\nAsk the person: add a comment there instead (--comment <number>), or file a new one anyway (--new).")
    if args.comment:
        url = gh_with_body([GH, "issue", "comment", str(args.comment), "--repo", repo], body)
    else:
        url = gh_with_body([GH, "issue", "create", "--repo", repo, "--title", title], body)
    with problems() as ps:
        ps[key] = {**ps.get(key, p), "line": line, "state": "filed", "at": now(), "url": url}
    return say(args, {"key": key, "filed": True, "url": url}, f"{'Commented' if args.comment else 'Filed'}: {url} — tell the person this link in one line.")
