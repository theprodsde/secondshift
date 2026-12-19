import json
import unittest

from secondshift.meko import MekoClient
from secondshift.memory import MekoStore
from secondshift.models import MemoryRecord
from secondshift.simulator import scenario_a, scenario_b


class FakeMekoServer:
    """In-process stand-in speaking Meko's MCP shapes."""

    def __init__(self):
        self.memories = []
        self.calls = []
        self.conversations = {}  # session_id -> conversation id, like live Meko

    def transport(self, url, headers, body):
        payload = json.loads(body)
        method = payload.get("method")
        if "id" not in payload:  # notification
            return b""
        if method == "initialize":
            result = {"protocolVersion": "2025-03-26", "serverInfo": {"name": "Meko"}}
        elif method == "tools/call":
            name = payload["params"]["name"]
            args = payload["params"]["arguments"]
            self.calls.append((name, args))
            if name == "conversation_create":
                cid = self.conversations.setdefault(
                    args["session_id"], f"conv-{len(self.conversations) + 1}"
                )
                reply = {"id": cid, "agent_id": args["agent_id"]}
            elif args.get("conversation_id") not in self.conversations.values():
                # Live Meko rejects calls without an issued conversation_id.
                reply = {"error": "conversation_id_required"}
            elif name == "datapack_list":
                reply = [{"datapack_id": "dp-1", "datapack_name": "secondshift"}]
            elif name == "memory_add":
                self.memories.append(args)
                reply = {"results": [{"id": "m-1", "memory": args["text"], "event": "ADD"}]}
            elif name == "memory_search":
                reply = {
                    "results": [
                        {
                            "id": "m-1",
                            "memory": m["text"],
                            "score": 0.95,
                            "agent_id": m["agent_id"],
                            "metadata": json.loads(m["metadata"]),
                        }
                        for m in self.memories
                    ]
                }
            else:
                reply = {"error": "unknown_tool"}
            result = {"content": [{"type": "text", "text": json.dumps(reply)}]}
        else:
            result = {}
        return json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result}).encode()


class MekoSpikeTests(unittest.TestCase):
    def test_write_by_one_agent_recall_by_another(self):
        server = FakeMekoServer()
        client = MekoClient(
            endpoint="http://meko.test/mcp", datapack_id="dp-1", transport=server.transport
        )
        store = MekoStore(client=client)
        incident = scenario_a()
        store.with_agent("secondshift-investigator").save(
            MemoryRecord(
                incident_id=incident.id,
                service=incident.service,
                symptoms=incident.symptoms,
                root_cause=incident.root_cause,
                verified_fix=incident.verified_fix,
                environment=incident.environment,
            )
        )

        hits = store.with_agent("secondshift-triage").search(scenario_b())
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].root_cause, incident.root_cause)
        self.assertEqual(
            hits[0].environment.fingerprint, incident.environment.fingerprint
        )

        agents = {args["agent_id"] for _, args in server.calls}
        self.assertEqual(agents, {"secondshift-investigator", "secondshift-triage"})
        # Each agent got its own conversation before touching memory.
        self.assertEqual(len(server.conversations), 2)


if __name__ == "__main__":
    unittest.main()
