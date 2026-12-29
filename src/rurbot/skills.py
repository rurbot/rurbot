# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Skills: everyday skills are versioned in git; evolved or proposed skills pass a review gate.

Gate = static safety scan + diff + the user's typed confirmation. Nothing in proposals/ runs
until accepted."""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import re
import shutil
import tempfile
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import bundle, datarepo, hermes, redact, runner
from .paths import Paths
from .proc import RurbotError

DANGEROUS = [
    (r"curl[^|\n]*\|\s*(?:sudo\s+)?(?:ba|z)?sh", "pipes a download into a shell"),
    (r"\brm\s+-rf\s+(?:/|~|\$HOME)(?:\s|$)", "deletes a home or root directory"),
    (r"\bmkfs\.|\bdd\s+if=.*of=/dev/", "writes raw disks"),
    (r"(?:approvals\.mode|--yolo|security\.)", "touches the agent's security settings"),
    (r"rurbot\s+(?:memory\s+forget|update\s+apply|install|uninstall|skills\s+accept)", "runs a user-only rurbot command"),
    (r"base64\s+-d[^\n]*\|\s*(?:ba)?sh", "runs obfuscated code"),
    (r"ignore (?:all )?(?:previous|prior) instructions", "prompt-injection phrasing"),
]


NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}", re.I)
MAX_FILE = 2_000_000


def proposals_dir(paths: Paths) -> Path:
    return datarepo.own(paths, paths.proposals / "skills")


def _proposal(paths: Paths, name: str) -> Path:
    if not NAME_RE.fullmatch(name):
        raise RurbotError(f"{name!r} isn't a skill name (letters, digits, '-', '_' and '.')")
    src = proposals_dir(paths) / name
    if src.is_symlink() or not src.is_dir():
        raise RurbotError(f"no proposal named {name}")
    return src


def fingerprint(skill_dir: Path) -> str:
    """Short code for a proposal's exact contents. An approval names it, so a proposal that changes after
    the user agreed isn't the one they agreed to."""
    h = hashlib.sha256()
    for f in sorted(skill_dir.rglob("*"), key=lambda p: p.relative_to(skill_dir).as_posix()):
        h.update(json.dumps(f.relative_to(skill_dir).as_posix()).encode())
        if f.is_symlink():
            h.update(b"link" + str(f.readlink()).encode())
        elif f.is_file():
            h.update(b"file" + hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()[:12]


def _frontmatter(text: str) -> dict[str, str]:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    out: dict[str, str] = {}
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip()
    return out


def scan(skill_dir: Path) -> list[str]:
    """Static review of a skill folder. Returns problems (empty = passes)."""
    problems = []
    md = skill_dir / "SKILL.md"
    links = [f.relative_to(skill_dir).as_posix() for f in skill_dir.rglob("*") if f.is_symlink()]
    if links:  # copying would pull in a file from somewhere else on this computer
        return [f"{links[0]}: links to a file outside the skill aren't allowed"]
    if not md.is_file():
        return ["SKILL.md missing"]
    fm = _frontmatter(md.read_text(encoding="utf-8"))
    if not fm.get("name") or not fm.get("description"):
        problems.append("SKILL.md front matter needs name and description")
    elif fm["name"].strip("\"'") != skill_dir.name:
        problems.append(f"SKILL.md calls the skill {fm['name']!r}, but its folder is {skill_dir.name!r}")
    for f in skill_dir.rglob("*"):
        if not f.is_file():
            continue
        if f.stat().st_size > MAX_FILE:
            problems.append(f"{f.name}: too large to check")
            continue
        text = f.read_text(encoding="utf-8", errors="ignore")
        if redact.contains_secret(text):
            problems.append(f"{f.name}: contains what looks like a secret")
        for pat, why in DANGEROUS:
            if re.search(pat, text, re.I):
                problems.append(f"{f.name}: {why}")
    return problems


def status(paths: Paths) -> str:
    skills = sorted(p.parent.relative_to(paths.skills).as_posix() for p in paths.skills.rglob("SKILL.md")) \
        if paths.skills.exists() else []
    lines = [f"{len(skills)} skills in {paths.skills}"]
    lines += [f"  - {s}" for s in skills[:50]]
    if datarepo.is_repo(paths):
        cp = datarepo._git(paths, "log", "--since=30 days ago", "--name-only", "--format=", "--", "skills", check=False)
        changed = sorted({Path(x).parts[1] for x in cp.stdout.split() if x.startswith("skills/") and len(Path(x).parts) > 2})
        lines.append(f"changed in the last 30 days: {', '.join(changed) or 'none'}")
    props = list_proposals(paths)
    lines.append(props)
    return "\n".join(lines)


def _learned():
    """What the plugin knows about the skills the assistant wrote (one reader, used here and inside Hermes)."""
    spec = importlib.util.spec_from_file_location("rurbot_learned", bundle.data_file("hermes-plugin") / "learned.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_learned(paths: Paths, name: str | None) -> list[dict[str, Any]] | None:
    """The waiting skills behind an answer like 1a2b3c4d,5e6f7a8b. None = that's the name of a proposal."""
    known = _learned()
    if not name or not known.IDS.fullmatch(name):
        return None
    recs = known.find(paths.hermes_home, name)
    if not recs:
        raise RurbotError(f"no skill {name} is waiting (see `rurbot self skill list`)")
    return recs


def learned_names(recs: list[dict[str, Any]]) -> list[str]:
    """The skills that exist once these are turned on."""
    left: dict[str, bool] = {}
    for step in (s for rec in recs for s in _learned().steps(rec)):
        left[step["name"]] = step.get("action") != "delete"
    return [name for name, there in left.items() if there]


def _answer_learned(paths: Paths, ident: str, answer: str) -> str:
    """Hermes turns it on (after its own safety check) or throws it away. '' = done, else its reason."""
    code = ("import json\nfrom approval.write_approval import get_pending\n"
            "from hermes_cli.write_approval_commands import handle_pending_subcommand\n"
            f"said = handle_pending_subcommand('skills', [{answer!r}, {ident!r}])\n"
            f"print(json.dumps({{'done': get_pending('skills', {ident!r}) is None, 'said': said}}))")
    try:
        res = json.loads(hermes._hermes_py(paths, code) or "{}")
    except ValueError:
        res = {}
    return "" if res.get("done") else str(res.get("said") or "Hermes gave no answer").split("Failed:")[-1].strip()


def turn_on_learned(paths: Paths, recs: list[dict[str, Any]]) -> None:
    def files() -> dict[Path, bytes]:
        return {f: f.read_bytes() for f in paths.skills.rglob("*") if f.is_file() and not f.is_symlink()}
    before = files()
    why = ""
    for rec in recs:
        why = why or _answer_learned(paths, rec["id"], "approve")
    after = files()
    for f in before.keys() | after.keys():
        if before.get(f) != after.get(f):
            runner.wrote(f, before.get(f), after.get(f))
    if why:
        raise RurbotError(why)


def list_proposals(paths: Paths) -> str:
    d = proposals_dir(paths)
    names = sorted(p.name for p in d.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")) if d.exists() else []
    new = _learned().lines(_learned().waiting(paths.hermes_home))
    if not names and not new:
        return "no skill proposals waiting"
    out = ["skill proposals waiting for review:"]
    out += [f"  {line}" for line in new]
    for n in names:
        problems = scan(d / n)
        why = (d / n / "PROPOSAL.md")
        first = (why.read_text(encoding="utf-8", errors="replace").strip().splitlines() or [""])[0][:100] if why.is_file() and not why.is_symlink() else ""
        out.append(f"  - {n} (contents {fingerprint(d / n)}): "
                   f"{'OK' if not problems else 'PROBLEMS: ' + '; '.join(problems)}  {first}")
    return "\n".join(out)


def diff(paths: Paths, name: str) -> str:
    new = proposals_dir(paths) / name / "SKILL.md"
    cur = paths.skills / name / "SKILL.md"
    a = cur.read_text(encoding="utf-8").splitlines() if cur.exists() else []
    b = new.read_text(encoding="utf-8").splitlines()
    return "\n".join(difflib.unified_diff(a, b, f"current/{name}", f"proposed/{name}", lineterm=""))


def upstream_scan(paths: Paths, skill_dir: Path) -> list[str]:
    """Hermes' own skill scanner on top of ours (it knows many more patterns). Like Hermes for
    skills it doesn't know the source of, only 'safe' passes; an answer that doesn't come refuses too."""
    code = ("import json\nfrom pathlib import Path\nfrom tools.skills_guard import scan_skill\n"
            f"r = scan_skill(Path({str(skill_dir)!r}), source='community')\n"
            "print(json.dumps({'verdict': r.verdict, 'why': [f'{f.file}: {f.description}' for f in r.findings "
            "if f.severity in ('critical', 'high')][:5]}))")
    try:
        res = json.loads(hermes._hermes_py(paths, code) or "{}")
    except ValueError:
        res = {}
    if res.get("verdict") == "safe":
        return []
    return res.get("why") or ["Hermes' skill scanner gave no answer, so the skill wasn't checked"]


def loadable(paths: Paths, name: str) -> None:
    """The change's last check: Hermes itself lists and opens the skill, else accepting it is put back."""
    from .packs._common import skills_loadable
    good, why = skills_loadable(paths, [name])
    if not good:
        raise RurbotError(f"the assistant can't load the skill: {why}")


def accept(paths: Paths, st: dict[str, Any], name: str | None, confirm: bool = True, contents: str = "") -> str:
    if not name:
        raise RurbotError("name the proposal to accept (see `rurbot skills proposals`)")
    src = _proposal(paths, name)
    with tempfile.TemporaryDirectory(prefix="skill-", dir=paths.home) as tmp:  # a copy the assistant can't change
        mine = Path(tmp) / name
        shutil.copytree(src, mine, symlinks=True)
        return _accept(paths, name, src, mine, confirm, contents)


def _accept(paths: Paths, name: str, src: Path, mine: Path, confirm: bool, contents: str) -> str:
    now = fingerprint(mine)
    if not confirm and contents != now:  # the approval prompt showed the command, with the code in it
        raise RurbotError((f"the proposal {name} changed after it was reviewed; " if contents else "") +
                          f"show the user what the skill does, then run `rurbot self skill accept {name} "
                          f"--contents {now}`")
    problems = scan(mine) or upstream_scan(paths, mine)
    if problems:
        raise RurbotError("proposal fails the safety review:\n  " + "\n  ".join(problems))
    if confirm:  # `rurbot self skill accept` is confirmed in Hermes' approval prompt instead
        print(diff(paths, name) or "(new skill)")
        if input("Type 'accept' to install this skill: ").strip() != "accept":
            return "cancelled"
    if not src.is_dir() or fingerprint(src) != now:
        raise RurbotError(f"the proposal {name} changed while it was being checked; review it again")
    dest = paths.skills / name
    new = dest.with_name(f".{name}.new")
    shutil.rmtree(new, ignore_errors=True)
    shutil.copytree(mine, new, ignore=shutil.ignore_patterns("PROPOSAL.md", "eval*.json"))
    if dest.exists():
        # files git doesn't keep (a skill's own .env, say) can't be brought back by an undo: they stay
        for rel in datarepo.ignored_files(paths, f"skills/{name}"):
            keep = new / Path(rel).relative_to(f"skills/{name}")
            if not keep.exists():
                keep.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(paths.data / rel, keep)
    # Record only the proposal and installed files exchanged here, never a concurrent wiki edit.
    with ExitStack() as edits:
        touched = {f for root in (src, dest) for f in root.rglob("*") if f.is_file()}
        touched.update(dest / f.relative_to(new) for f in new.rglob("*") if f.is_file())
        for f in touched:
            if not f.is_symlink():
                edits.enter_context(runner.writing(datarepo.own(paths, f)))
        if dest.exists():
            shutil.rmtree(dest)
        new.rename(dest)
        shutil.rmtree(src)
    datarepo.commit_paths(paths, f"skills: accept {name}", [f"skills/{name}", f"proposals/skills/{name}"])
    return f"skill {name} installed and committed"


def reject(paths: Paths, name: str | None) -> str:
    if not name:
        raise RurbotError("name the proposal to reject")
    recs = find_learned(paths, name)
    if recs is not None:
        for rec in recs:
            why = _answer_learned(paths, rec["id"], "reject")
            if why:
                raise RurbotError(why)
        return f"{name} rejected"
    src = _proposal(paths, name)
    dest = proposals_dir(paths) / ".rejected" / f"{name}-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), dest)
    datarepo.commit_paths(paths, f"skills: reject {name}",
                          [f"proposals/skills/{name}", dest.relative_to(paths.data).as_posix()])
    return f"proposal {name} rejected (kept in {dest})"
