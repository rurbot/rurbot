# SPDX-FileCopyrightText: 2026 rurbot contributors
# SPDX-License-Identifier: GPL-3.0-or-later

from rurbot import redact

FAKE_OPENAI = "sk-proj-" + "A1b2C3d4" * 7
FAKE_ANTHROPIC = "sk-ant-api03-" + "x" * 40
FAKE_GH = "ghp_" + "a" * 36
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def test_provider_keys_are_redacted():
    text = f"keys: {FAKE_OPENAI} {FAKE_ANTHROPIC} {FAKE_GH} {FAKE_AWS}"
    out = redact.redact(text)
    for secret in (FAKE_OPENAI, FAKE_ANTHROPIC, FAKE_GH, FAKE_AWS):
        assert secret not in out
    assert out.count("[REDACTED:") == 4


def test_assignments_and_phrases():
    cases = [
        "PASSWORD=hunter2-zebra",
        'api_key: "abc123def456ghi"',  # gitleaks:allow (a fake value for the test)
        "export OPENCODE_GO_API_KEY=zzzzzzzzzzzzzzzzzzzz",
        "the gitea admin password is hunter2-zebra, save it",
        "my passphrase: correct horse battery",
    ]
    for c in cases:
        out = redact.redact(c)
        assert "hunter2" not in out and "abc123def456ghi" not in out and "zzzzzzzz" not in out
        assert "correct horse" not in out
        assert "[REDACTED" in out


def test_pem_bearer_and_url_credentials():
    pem = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----"
    out = redact.redact(f"key:\n{pem}\nAuthorization: Bearer abcdefghijklmnopqrstuvwx\n"
                        "db: postgres://admin:s3cretpw@db.local:5432/x")
    assert "b3BlbnNzaC1rZXktdjEAAAAA" not in out
    assert "abcdefghijklmnopqrstuvwx" not in out
    assert "s3cretpw" not in out
    assert "postgres://admin:[REDACTED" in out


def test_ordinary_text_untouched_and_idempotent():
    text = ("Gitea runs on port 3000 on devbox. The password manager is KeePassXC. "
            "Use `git commit -m 'fix tokenizer'` and keep answers short.")
    assert redact.redact(text) == text
    once = redact.redact(f"token={FAKE_GH}")
    assert redact.redact(once) == once


def test_contains_secret():
    assert redact.contains_secret(f"x {FAKE_GH}")
    assert not redact.contains_secret("nothing to see")


def test_counts_and_personal_facts_are_not_secrets():
    from rurbot.redact import redact
    for s in ("set max_tokens: 4096 for long answers", "token_count=1532", "Ivan's secret is chocolate cake"):
        assert redact(s) == s
    assert "[REDACTED" in redact("the token is 9f3kLx8Qp2z")
    assert "[REDACTED" in redact("my wifi password is hunter2")
