"""The agent on your other machines. Its newest version comes with this app.

From version 1.3 on the agent updates itself when you press Update: its next
report is answered with the version and checksum of the new file, it downloads
the file from this app, tries it and then runs it. Older agents need the
one-line command once more (Nodes > Update agent).
"""
import asyncio
import time

from app.services import engine_updates as eu, updates
from app.services.engine_install import InstallError

SELF_UPDATE = "1.3"
WAIT = 180


class Nodes(updates.Source):
    def items(self):
        from app.monitoring import nodes
        return [{"key": f"node:{n['id']}", "name": f"Agent on {n['name']}", "node": n["id"],
                 "installed": n["info"].get("agent_version"), "where": "Nodes", "by_hand": True,
                 "blocked": None if can_update_itself(n["info"].get("agent_version")) else
                 "This agent is too old to update itself. Run the command from Update agent once on that machine."}
                for n in nodes.list_nodes() if n["info"].get("agent_version")]

    async def latest(self, item):
        from app.monitoring import nodes
        found = await asyncio.to_thread(nodes.agent_version)
        if not found:
            raise InstallError("The agent file of this app was not found")
        return {"latest": found}

    async def update(self, item, job):
        from app.monitoring import nodes
        job["step"] = "Waiting for the node to pick up the new agent"
        nodes.request_agent_update(item["node"], True)
        end = time.monotonic() + WAIT
        try:
            while time.monotonic() < end:
                info = next((n["info"] for n in nodes.list_nodes() if n["id"] == item["node"]), None)
                if info is None:
                    raise InstallError("The node was removed")
                if not eu.newer(item["latest"], info.get("agent_version")):
                    job["note"] = f"The agent is version {info['agent_version']} now."
                    return
                if info.get("update_error"):
                    raise InstallError("The node kept its old agent: " + info["update_error"])
                await asyncio.sleep(eu.POLL)
        finally:
            nodes.request_agent_update(item["node"], False)
        raise InstallError("The node did not report the new version. Is it online?")


def can_update_itself(version):
    return bool(version) and not eu.newer(SELF_UPDATE, version)


NODES = Nodes()
