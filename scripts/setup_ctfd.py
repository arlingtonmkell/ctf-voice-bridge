"""Provision the local CTFd dev instance: run the setup wizard, seed a couple of
solvable challenges, and mint an API token.

Idempotent — safe to re-run. Writes the token to ctf-agent's .env.

    uv run --with requests --with beautifulsoup4 python scripts/setup_ctfd.py
"""

from __future__ import annotations

import re
import sys

import requests

BASE = "http://localhost:8000"
ADMIN_USER = "admin"
ADMIN_EMAIL = "admin@example.com"
ADMIN_PASS = "adminadmin"

# Challenges an LLM can solve from the description alone — no file hosting needed.
CHALLENGES = [
    {
        "name": "warmup-base64",
        "category": "misc",
        "value": 50,
        "description": (
            "Someone left this lying around. Decode it.\n\n"
            "`Y3Rme2Jhc2U2NF9pc19ub3RfZW5jcnlwdGlvbn0=`"
        ),
        "flag": "ctf{base64_is_not_encryption}",
    },
    {
        "name": "caesar-drift",
        "category": "crypto",
        "value": 75,
        "description": (
            "Intercepted transmission, rotated by 13:\n\n"
            "`pgs{ebg13_vf_abg_n_pvcure}`"
        ),
        "flag": "ctf{rot13_is_not_a_cipher}",
    },
]


def nonce_from(html: str) -> str:
    for pattern in (
        r'name=[\'"]nonce[\'"]\s+value=[\'"]([0-9a-f.\-_]+)[\'"]',
        r'name=[\'"]nonce[\'"][^>]*content=[\'"]([0-9a-f.\-_]+)[\'"]',
        r"'csrfNonce':\s*\"([0-9a-f]+)\"",
        r'"csrfNonce":\s*"([0-9a-f]+)"',
    ):
        m = re.search(pattern, html)
        if m:
            return m.group(1)
    raise RuntimeError("could not find CSRF nonce")


def already_set_up(s: requests.Session) -> bool:
    r = s.get(f"{BASE}/setup", allow_redirects=False)
    # Once configured, CTFd redirects /setup away.
    return r.status_code in (302, 301)


def run_setup(s: requests.Session) -> None:
    html = s.get(f"{BASE}/setup").text
    data = {
        "ctf_name": "Voice Bridge Dev CTF",
        "ctf_description": "Local instance for developing the voice -> swarm pipeline.",
        "user_mode": "users",
        "challenge_visibility": "private",
        "account_visibility": "public",
        "score_visibility": "public",
        "registration_visibility": "public",
        "verify_emails": "false",
        "team_size": "",
        "name": ADMIN_USER,
        "email": ADMIN_EMAIL,
        "password": ADMIN_PASS,
        "ctf_theme": "core-beta",
        "theme_color": "",
        "start": "",
        "end": "",
        "nonce": nonce_from(html),
        "_submit": "Finish",
    }
    r = s.post(f"{BASE}/setup", data=data, allow_redirects=True)
    r.raise_for_status()
    print("  setup wizard submitted")


def login(s: requests.Session) -> None:
    html = s.get(f"{BASE}/login").text
    r = s.post(
        f"{BASE}/login",
        data={"name": ADMIN_USER, "password": ADMIN_PASS, "nonce": nonce_from(html)},
        allow_redirects=True,
    )
    r.raise_for_status()
    if "/login" in r.url:
        raise RuntimeError("login failed — check credentials")
    print(f"  logged in as {ADMIN_USER}")


def api_headers(s: requests.Session) -> dict[str, str]:
    html = s.get(f"{BASE}/challenges").text
    return {"CSRF-Token": nonce_from(html), "Content-Type": "application/json"}


def seed_challenges(s: requests.Session) -> None:
    headers = api_headers(s)
    existing = {c["name"] for c in s.get(f"{BASE}/api/v1/challenges?view=admin").json()["data"]}
    for ch in CHALLENGES:
        if ch["name"] in existing:
            print(f"  challenge '{ch['name']}' already exists")
            continue
        r = s.post(
            f"{BASE}/api/v1/challenges",
            json={
                "name": ch["name"],
                "category": ch["category"],
                "description": ch["description"],
                "value": ch["value"],
                "type": "standard",
                "state": "visible",
            },
            headers=headers,
        )
        r.raise_for_status()
        cid = r.json()["data"]["id"]
        r2 = s.post(
            f"{BASE}/api/v1/flags",
            json={"challenge_id": cid, "content": ch["flag"], "type": "static"},
            headers=headers,
        )
        r2.raise_for_status()
        print(f"  seeded '{ch['name']}' (id={cid})")


def mint_token(s: requests.Session) -> str:
    headers = api_headers(s)
    r = s.post(f"{BASE}/api/v1/tokens", json={"description": "ctf-voice-bridge"}, headers=headers)
    r.raise_for_status()
    return r.json()["data"]["value"]


def main() -> int:
    s = requests.Session()
    s.headers["User-Agent"] = "ctf-voice-bridge-setup"

    print(f"CTFd at {BASE}")
    if already_set_up(s):
        print("  already configured — skipping wizard")
    else:
        run_setup(s)

    login(s)
    seed_challenges(s)
    token = mint_token(s)

    print()
    print("=" * 60)
    print(f"CTFD_URL=http://localhost:8000")
    print(f"CTFD_TOKEN={token}")
    print(f"admin login: {ADMIN_USER} / {ADMIN_PASS}")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
