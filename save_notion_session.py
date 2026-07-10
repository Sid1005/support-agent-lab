"""One-time helper: opens a real Chromium window, waits for you to log in to
Notion manually, then saves the authenticated session (cookies + localStorage)
to cookies/notion.json — the file agent/run_agent.py's --target notion path
loads via BrowserSession(storage_state=...).

Usage:
    python save_notion_session.py
"""

import glob
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent
COOKIES_DIR = ROOT / "cookies"
COOKIES_PATH = COOKIES_DIR / "notion.json"


def find_chromium_executable() -> str | None:
    if path := os.getenv("CHROMIUM_PATH"):
        return path
    home = os.path.expanduser("~")
    candidates = [
        f"{home}/Library/Caches/ms-playwright/chromium-*/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        f"{home}/Library/Caches/ms-playwright/chromium-*/chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        f"{home}/.cache/ms-playwright/chromium-*/chrome-linux/chrome",
        f"{home}/AppData/Local/ms-playwright/chromium-*/chrome-win/chrome.exe",
    ]
    for pattern in candidates:
        matches = glob.glob(pattern)
        if matches:
            return matches[0]
    return None


def main() -> None:
    COOKIES_DIR.mkdir(exist_ok=True)
    chromium_path = find_chromium_executable()

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, executable_path=chromium_path)
        context = browser.new_context()
        page = context.new_page()
        page.goto("https://www.notion.so/login")

        print("A browser window opened at notion.so/login.")
        print("Log in to the workspace the agent should operate on, navigate to the")
        print("Users database if you like, then come back here and press Enter.")
        input("Press Enter once you're logged in... ")

        context.storage_state(path=str(COOKIES_PATH))
        browser.close()

    print(f"Session saved to {COOKIES_PATH}")
    print('Run the agent with --target notion to use it, e.g.:')
    print('  python agent/run_agent.py --target notion "Create a new user Sid..."')


if __name__ == "__main__":
    if not sys.stdin.isatty():
        print("This script needs an interactive terminal to prompt for login confirmation.")
        sys.exit(1)
    main()
