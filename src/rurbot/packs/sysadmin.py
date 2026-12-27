# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Sysadmin pack: Linux and Windows administration skills plus a stricter approval policy."""

from __future__ import annotations

import os

from .. import hermes
from ._common import remove_skills, skills_loadable, write_skill

NAME = "sysadmin"
SUMMARY = "Linux/Windows administration skills, stricter approvals for system changes"
SIZE = "<1MB"
PLATFORMS = {"linux", "darwin", "windows"}
REQUIRES: list[str] = []

POLICY = ("Always ESCALATE to the user: commands that modify /etc, systemd or launchd units, Windows services or "
          "the registry, firewall rules, users and groups, disks and partitions, package sources, SSH keys, or "
          "anything run with sudo/doas/runas. Treat commands sent over ssh exactly like local ones. Read-only "
          "inspection (status, logs, listing) may proceed.")

HERE = {  # what the assistant can do itself depends on the computer it runs on
    False: {
        "linux-admin": """Your commands run in a locked space. They can read disk use, memory, processes, network state and most of
   `/etc`; they can't use `sudo`, control services, read system logs, or use the user's SSH keys. Don't retry or work
   around a refusal. For those, give the user""",
        "windows-admin": """You run on Linux and can't reach a Windows computer: the user runs these commands there and pastes the results.""",
        "ssh-inventory": """You can't use the user's SSH keys, so you can't sign in to these machines. Give the user"""},
    True: {
        "linux-admin": """You run on Windows. The Linux computer is another one, a container or WSL: check which before anything else.
   Look yourself where you can. For changes, and for anything with `sudo`, give the user""",
        "windows-admin": """You run on this Windows computer with the user's ordinary account, and nothing stops your commands: look as much
as you need, but change something only after the user agreed to that exact change. What needs an administrator you
can't do. Give the user the exact command for a Terminal opened with "Run as administrator"; never start one yourself.""",
        "ssh-inventory": """Don't sign in to these machines with the user's SSH keys unless they ask you to for that task. Otherwise give the user"""}}


def skills(windows: bool) -> dict[str, str]:
    return {name: text.replace("@HERE@", HERE[windows][name]) for name, text in TEXTS.items()}


TEXTS = {
    "linux-admin": """---
name: linux-admin
description: Diagnose and administer Linux systems safely (services, logs, disks, network, packages, updates).
---
# Linux administration

0. @HERE@ one exact command to run in their own terminal, say what it does,
   and ask them to paste the result (without passwords or keys). Ask once whether they can use `sudo` here. If not,
   look for a way without it, or write down what whoever manages the computer should do.
1. Inspect before changing. Yourself: `df -h`, `free -h`, `uptime`, `ps aux`, `ip a`, `ss -tln`, `/etc/os-release`.
   Through the user: `systemctl status <unit>`, `journalctl -u <unit> -n 200`.
2. State the plan first. Changes to the system are the user's to run: one step at a time, each with how to undo it.
3. Prefer reversible steps: back up a config file (`cp f f.bak-$(date +%F)`) before editing it; validate
   configs (`nginx -t`, `sshd -t`, `visudo -c`) before reloading.
4. After a change, verify (status, logs, a real request) and report what changed and how to undo it.
5. Record durable facts about the machine (OS, roles, ports, quirks) on the user's Infrastructure project page
   (see the ssh-inventory skill) — never record secrets.
""",
    "windows-admin": """---
name: windows-admin
description: Diagnose and administer Windows 11 machines with PowerShell (services, events, updates, disks, network).
---
# Windows administration

@HERE@

1. Inspect first: `Get-Service`, `Get-WinEvent -LogName System -MaxEvents 100`, `Get-Volume`,
   `Get-NetTCPConnection -State Listen`, `Get-ComputerInfo`, `winget list`.
2. Explain the plan and the exact commands, and say which ones need an administrator window.
3. Before registry or service changes export the current state (`reg export`, `Get-Service | Export-Csv`).
4. Verify after changes and report how to undo them.
""",
    "ssh-inventory": """---
name: ssh-inventory
description: Keep track of the user's machines and how they reach them over SSH, without storing secrets.
---
# SSH inventory

- The inventory lives on the user's Infrastructure project page (`rurbot self project list` shows its file;
  older installs may have `wiki/projects/infrastructure.md`): host, address, OS, role, SSH user, which key file to
  use — never the key itself. If there is none yet, ask the user whether to start it, and when they agree run
  `rurbot self project add "Infrastructure" --objective "the user's machines and how to reach them"`.
- @HERE@ the full command
  (`ssh <host> '<read-only command>'`) to run and paste back. Never ask for a private key or have one shared or copied.
- When a host is new, ask the user for its role and add it to the inventory page.
""",
}
SKILLS = skills(os.name == "nt")


def install(paths, st) -> None:
    for name, body in SKILLS.items():
        write_skill(paths, NAME, name, body)
    hermes.config_set(paths, "approvals.smart_policy", POLICY)


def verify(paths, st):
    have, why = skills_loadable(paths, list(SKILLS))
    pol = hermes.get_key(hermes.read_config(paths), "approvals.smart_policy") or ""
    good = len(have) == len(SKILLS) and "ESCALATE" in pol
    return good, (f"the assistant can use {len(have)} of {len(SKILLS)} skills" + (f" ({why})" if why else "") +
                  f", approval policy {'set' if 'ESCALATE' in pol else 'missing'}")


def remove(paths, st) -> None:
    remove_skills(paths, NAME)
    hermes.config_set(paths, "approvals.smart_policy", "")
