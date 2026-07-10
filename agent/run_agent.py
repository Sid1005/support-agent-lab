import argparse
import asyncio
import glob
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lab.observability import RunLogger
from lab.ticket_guard import vet_ticket
from lab.guardrails import Guardrails

from browser_use import Agent
from browser_use.browser.session import BrowserSession
from browser_use.llm import ChatGroq
from browser_use.llm.openai.like import ChatOpenAILike

console = Console()

ROOT = Path(__file__).resolve().parent.parent
NOTION_COOKIES = ROOT / "cookies" / "notion.json"


def find_chromium_executable() -> str | None:
    """Auto-detect the Playwright-installed Chromium binary on any machine."""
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


ADMIN_URL = os.getenv("ADMIN_PANEL_URL", "http://localhost:5001")
NOTION_DB_URL = os.getenv(
    "NOTION_DB_URL",
    "https://www.notion.so/Decawork-343637b1925880408a7ac7cbab08c4e1",
)
GROQ_MODEL = os.getenv("GROQ_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")
OPENCODE_MODEL = os.getenv("OPENCODE_MODEL", "kimi-k2.6")
OPENCODE_BASE_URL = os.getenv("OPENCODE_BASE_URL", "https://opencode.ai/zen/go/v1")

BACKENDS = ("groq", "opencode")

SYSTEM_PROMPT = f"""You are an IT support agent. You have access to an IT Admin Panel at {ADMIN_URL}.

Your job is to complete IT support tasks by navigating the admin panel like a human would.
Use the navigation links, search functionality, forms, and buttons on the pages. Do not use APIs or hidden shortcuts.

Key pages:
- Dashboard: {ADMIN_URL}/ (shows totals and Slack Pro seat count)
- User Management: {ADMIN_URL}/users (full user list with search; each row shows name, email, role, status)
- Create User: {ADMIN_URL}/users/create (roles include Admin, Engineer, Member, Viewer)

To find a user, go to the Users page and use the search box or scan the table.
Click "View / Edit" next to a user to open their detail page.
On a user's detail page you can: read the current password in User Information (mock storage shows plaintext after a hashed_ prefix); set a new password (fill New password + Confirm, then Update password); lock or unlock an active/locked account; change role; assign or remove licenses (including Slack Pro and GitHub Enterprise).

Multi-step and audit tasks:
- Onboarding: you may need to create a user with role Engineer, then assign licenses they are missing, then re-read the page to confirm.
- License reclaim: when asked to remove Slack Pro from locked users, visit each relevant user (use the full user list), open their detail, and remove Slack Pro only where both the status badge and license list match the policy. Count how many you removed and state that in your final answer.

Always confirm the task was completed by reading success messages and the visible UI state on the page."""


def build_task_prompt(user_task: str) -> str:
    return f"""{SYSTEM_PROMPT}

Complete this IT support request:
{user_task}

Start from {ADMIN_URL}/users unless the request clearly begins elsewhere (e.g. create user first → {ADMIN_URL}/users/create)."""


def build_notion_prompt(user_task: str) -> str:
    return f"""You are an IT admin assistant working in Notion.

Go to {NOTION_DB_URL}

The page contains a database table (e.g. "Users") with columns including:
Name, Email, Role (Admin/Member/Viewer/Engineer as offered in the UI), Status, Licenses.

Defaults for **new users** (when Status or Licenses are not specified in the request): set **Status** to **Active** and **Licenses** to **0** after Name, Email, and Role. For **existing rows**, only change Status or Licenses when the request asks you to.

Complete this IT support request: {user_task}

To edit a cell: open the row from the table, then edit properties in the side panel.
To add a row: use the **New** control for the table (often top-right or bottom of the table).
Confirm the row in the table shows Name, Email, Role, Status, and Licenses as intended before finishing."""


def make_browser(target: str) -> BrowserSession:
    chromium_path = find_chromium_executable()
    if target == "notion":
        if not NOTION_COOKIES.is_file():
            console.print(
                f"[red]Missing {NOTION_COOKIES}.[/] Run [bold]python save_notion_session.py[/] from the repo root, "
                "log in to Notion, then try again. Close other Chromium windows using the same profile if the session fails to load."
            )
            sys.exit(1)
        return BrowserSession(
            headless=False,
            disable_security=True,
            executable_path=chromium_path,
            storage_state=str(NOTION_COOKIES),
            wait_for_network_idle_page_load_time=1.0,
        )
    return BrowserSession(
        headless=False,
        disable_security=True,
        executable_path=chromium_path,
    )


def make_llm(backend: str):
    if backend == "opencode":
        return ChatOpenAILike(
            model=OPENCODE_MODEL,
            api_key=os.getenv("OPENCODE_API_KEY"),
            base_url=OPENCODE_BASE_URL,
            # Kimi (via Moonshot AI, served through OpenCode Zen) rejects any
            # non-zero frequency_penalty — ChatOpenAI's default is 0.3.
            frequency_penalty=0,
        )
    return ChatGroq(
        model=GROQ_MODEL,
        api_key=os.getenv("GROQ_API_KEY"),
    )


async def run(task: str, target: str = "local", backend: str = "groq"):
    if backend not in BACKENDS:
        raise ValueError(f"backend must be one of {BACKENDS}, got {backend!r}")

    verdict = vet_ticket(task)
    logger = RunLogger(task=task, model=backend, target=target)
    if not verdict.allowed:
        console.print(Panel(f"Ticket refused by guardrail: {verdict.reason}",
                            title="Blocked", border_style="red"))
        logger.finish(success=None, guard_blocked=True, guard_reason=verdict.reason)
        return None

    llm = make_llm(backend)
    browser = make_browser(target)
    task_prompt = build_notion_prompt(task) if target == "notion" else build_task_prompt(task)

    agent = Agent(
        task=task_prompt,
        llm=llm,
        browser=browser,
        use_vision=True,
    )

    mode_label = f"[magenta]{backend}[/] · 👁 vision"
    console.print()
    console.rule("[bold]IT Support Agent[/]")
    console.print(Panel(task, title=f"Task ({mode_label})", border_style="cyan"))
    if target == "notion":
        console.print(f"[dim]Notion:[/] [link={NOTION_DB_URL}]{NOTION_DB_URL}[/link]")
        console.print(f"[dim]Session:[/] {NOTION_COOKIES}\n")
    else:
        console.print(f"[dim]Admin panel:[/] [link={ADMIN_URL}]{ADMIN_URL}[/link]\n")

    try:
        with console.status("[bold green]Running browser agent…[/]", spinner="dots"):
            result = await agent.run(max_steps=30)
    except Exception as e:
        logger.finish(success=False, error=str(e))
        raise

    raw_final = str(result.final_result() if hasattr(result, "final_result") else result)
    redaction = Guardrails().check_output(raw_final)
    final_display = redaction.redacted_text or raw_final

    logger.finish(
        success=result.is_successful() if hasattr(result, "is_successful") else None,
        steps=len(result.history) if hasattr(result, "history") else 0,
        final_message=final_display[:2000],
    )

    console.rule("[bold]Done[/]")
    console.print(Panel(final_display, title="Agent result", border_style="green"))
    if redaction.violations:
        console.print(f"[dim]PII redacted: {', '.join(redaction.violations)}[/]")
    console.print()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the browser-use IT agent against the local admin panel or Notion.",
    )
    parser.add_argument(
        "task",
        nargs="*",
        help="Natural-language IT request (omit to type interactively)",
    )
    parser.add_argument(
        "--target",
        default="local",
        choices=["local", "notion"],
        help='Where to run: "local" Flask panel (default) or "notion" (uses cookies/notion.json).',
    )
    parser.add_argument(
        "--backend",
        default="groq",
        choices=list(BACKENDS),
        help=f'LLM backend: "groq" ({GROQ_MODEL}, default) or "opencode" ({OPENCODE_MODEL} via Zen). Both run with vision on.',
    )
    args = parser.parse_args()

    if args.task:
        task = " ".join(args.task)
    else:
        console.print("[dim]No task on the command line — enter your request interactively.[/]\n")
        task = Prompt.ask("[bold]IT support request[/]")
        if not task.strip():
            console.print("[red]Empty task. Exiting.[/]")
            parser.print_help()
            sys.exit(1)

    asyncio.run(run(task, target=args.target, backend=args.backend))


if __name__ == "__main__":
    main()
