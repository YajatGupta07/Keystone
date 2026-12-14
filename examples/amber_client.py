"""How another agent (Amber, say) hands Keystone a job. This file is the whole integration.

    uv run python examples/amber_client.py --fake       # no key: scripted test model
    uv run python examples/amber_client.py my_log.csv "Chase every late submittal."

It starts Keystone as an MCP server, sends it a submittal log and a goal, polls the job as an MCP
Task, shows a person each action that needs a yes, and prints the report and the receipt.
Keystone's channels are simulated here: nothing reaches a real person.
"""

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters, stdio_client
from mcp.client.extension import advertise
from mcp_types import CallToolRequestParams, Request, RequestParams
from pydantic import ConfigDict, TypeAdapter

ANY = TypeAdapter(dict[str, Any])


class Params(RequestParams):
    model_config = ConfigDict(extra="allow")


async def tool(c: Client, name: str, **args) -> dict:
    r = await c.call_tool(name, args)
    if r.is_error:
        sys.exit(r.content[0].text)
    return r.structured_content


async def send(c: Client, method: str, params: RequestParams) -> dict:
    return await c.session.send_request(Request[Any, Any](method=method, params=params), ANY)


def ask(requests: dict) -> dict:
    """Show a person each open question. Put your own approval screen here."""
    answers = {}
    for key, form in requests.items():
        print("\n" + form["params"]["message"])
        if "decision" in form["params"]["requestedSchema"]["properties"]:
            said = input("Approve? [y/n] ").strip().lower()
            content = {"decision": "approve"} if said == "y" else {"decision": "reject", "note": "not now"}
        else:
            content = {"answer": input("Your answer: ")}
        answers[key] = {"action": "accept", "content": {**content, "approver": "example user"}}
    return answers


async def main(log: Path, goal: str, start: str | None, fake: bool) -> None:
    server = StdioServerParameters(
        command="keystone", args=["serve", *(["--fake"] if fake else [])], env=dict(os.environ))
    async with Client(stdio_client(server), extensions=[advertise("io.modelcontextprotocol/tasks")]) as c:
        loaded = await tool(c, "load_project", project=log.read_text(encoding="utf-8-sig"), goal=goal, start=start,
                            force=True)  # an earlier run that was stopped halfway is kept in the archive
        print("Read", loaded["records"], "using columns", loaded["columns"], "ignoring", loaded["ignored"] or "nothing")
        task = await send(c, "tools/call", CallToolRequestParams(name="start_job", arguments={}))
        while True:
            t = await send(c, "tasks/get", Params(taskId=task["taskId"]))
            if t["status"] == "input_required":
                await send(c, "tasks/update", Params(taskId=task["taskId"], inputResponses=ask(t["inputRequests"])))
            elif t["status"] != "working":
                break
            else:
                await asyncio.sleep(t["pollIntervalMs"] / 1000)
        print(f"\nThe job is {t['status']}.")
        done = json.loads(t["result"]["content"][0]["text"]) if t.get("result") else {}
        for line in (done.get("report") or {}).get("lines", []):
            print("-", line["text"])
        receipt = await tool(c, "get_receipt")
        print("\nReceipt:", "every check passed" if receipt["ok"] else "A CHECK FAILED", receipt["seal"]["sha256"])


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--fake"]
    sample = Path(__file__).with_name("submittal_log.csv")
    asyncio.run(main(Path(args[0]) if args else sample, args[1] if len(args) > 1 else "Chase every late submittal.",
                     None if args else "2027-01-11T09:00:00", "--fake" in sys.argv))
