"""A fake `claude` that speaks `-p --output-format stream-json`.

Responses come from $FAKE_CLAUDE_STATE, keyed by the PR URL found in the
prompt, consumed in order. Every call is recorded with its argv, cwd, the
checked-out HEAD and whether node_modules was linked, so tests can assert
what the bot really handed Claude."""

import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _state import locked_state


def emit(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(argv):
    if "--version" in argv:
        print("9.9.9 (Fake Claude Code)")
        return 0
    prompt = argv[argv.index("-p") + 1]
    url = re.search(r"pull request (https://\S+)", prompt).group(1)
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    # Python-orchestrated reviews start one session per agent ("You are the `x`
    # agent"): those read the review's response without consuming it.
    agent = re.search(r"You are the `([^`]+)` agent", prompt)
    with locked_state(os.environ["FAKE_CLAUDE_STATE"]) as st:
        queue = st["responses"].get(url, [])
        if agent:
            resp = queue[0] if queue else st.setdefault("last", {}).get(url, {})
        else:
            resp = queue.pop(0) if queue else {"no_result": True}
            st.setdefault("last", {})[url] = resp
        st.setdefault("calls", []).append(
            {
                "url": url,
                "argv": argv,
                "cwd": os.getcwd(),
                "head": head,
                "node_modules_linked": os.path.islink("node_modules")
                or (os.name == "nt" and os.path.isdir("node_modules")),
            }
        )
    emit({"type": "system", "subtype": "init", "session_id": "fake-session"})
    if agent:
        return agent_session(agent.group(1), resp)
    skills = re.findall(r'skill="([^"]+)" args="([^"]*)"', prompt)
    # Launch every agent in one message, as the orchestrator is told to.
    emit(
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "content": [
                    {"type": "tool_use", "id": f"s{i}", "name": "Skill", "input": {"skill": n, "args": a}}
                    for i, (n, a) in enumerate(skills)
                ]
            },
        }
    )
    for i, (name, _args) in enumerate(skills):
        emit({"type": "system", "subtype": "task_started", "description": "/" + name})
        emit(
            {
                "type": "assistant",
                "parent_tool_use_id": f"s{i}",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Read", "input": {"file_path": os.path.join(os.getcwd(), "a.ts")}}
                    ]
                },
            }
        )
    time.sleep(resp.get("agent_sleep", 0))
    # Agents can finish at different times (agent_delays: name -> seconds).
    delays = resp.get("agent_delays", {})
    order = sorted(range(len(skills)), key=lambda i: delays.get(skills[i][0], 0))
    elapsed = 0.0
    for i in order:
        name = skills[i][0]
        wait = delays.get(name, 0) - elapsed
        if wait > 0:
            time.sleep(wait)
            elapsed += wait
        result = resp.get("agent_results", {}).get(name, "(none)")
        emit(
            {
                "type": "user",
                "parent_tool_use_id": None,
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": f"s{i}",
                            "content": f'Skill "{name}" completed (forked execution).\n\nResult:\n{result}',
                        }
                    ]
                },
            }
        )
    emit(
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {"command": f"cd {os.getcwd()} && npx jest a.test.ts"},
                    }
                ]
            },
        }
    )
    time.sleep(resp.get("sleep", 0))
    if resp.get("no_result"):
        print("fake claude: crashed", file=sys.stderr)
        return resp.get("exit_code", 1)
    emit(
        {
            "type": "result",
            "subtype": "error" if resp.get("is_error") else "success",
            "is_error": bool(resp.get("is_error")),
            "total_cost_usd": resp.get("cost", 0.25),
            "session_id": resp.get("session_id", "sess-" + url.rsplit("/", 1)[-1]),
            "result": resp.get("result", ""),
            "structured_output": resp.get("output"),
        }
    )
    return 0


def agent_session(name, resp):
    """One agent run directly by Python: its result text, or (verifier,
    follow-up) its structured output."""
    emit(
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "git diff"}}]},
        }
    )
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "total_cost_usd": resp.get("agent_cost", 0.05),
            "session_id": f"sess-{name}",
            "result": resp.get("agent_results", {}).get(name, "(none)"),
            "structured_output": resp.get("structured", {}).get(name),
            "modelUsage": {"fake-sonnet": {"costUSD": resp.get("agent_cost", 0.05)}},
        }
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
