import asyncio
import os
import sys

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))

from slack_bolt.async_app import AsyncApp
from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

sys.path.insert(0, os.path.dirname(__file__))
from run_agent import run  # reuses the existing async run() function

SLACK_BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
SLACK_SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]
SLACK_APP_TOKEN = os.environ["SLACK_APP_TOKEN"]

app = AsyncApp(token=SLACK_BOT_TOKEN, signing_secret=SLACK_SIGNING_SECRET)


@app.command("/dw")
async def handle_agent(ack, respond, command):
    text = command["text"].strip()
    if not text:
        await ack("Please provide a task, e.g.\n• `/dw reset john's password` — Groq backend\n• `/dw opencode reset john's password` — opencode backend\n• `/dw notion add a new user Sid Ceri...` — Notion target")
        return

    opencode = text.lower().startswith("opencode ")
    text = text[9:].strip() if opencode else text
    backend = "opencode" if opencode else "groq"

    notion = text.lower().startswith("notion ")
    task = text[7:].strip() if notion else text

    target = "notion" if notion else "local"

    await ack()
    mode = ":crystal_ball: *opencode*" if opencode else ":robot_face: *groq*"
    dest = " → *Notion*" if notion else ""
    await respond(f"{mode} Running task{dest}: *{task}*…")

    try:
        result = await run(task, backend=backend, target=target)
        final = result.final_result() if hasattr(result, "final_result") else str(result)
        await respond(f":white_check_mark: Done!\n```{final}```")
    except Exception as e:
        await respond(f":x: Agent failed: {e}")


async def main():
    handler = AsyncSocketModeHandler(app, SLACK_APP_TOKEN)
    await handler.start_async()


if __name__ == "__main__":
    asyncio.run(main())
