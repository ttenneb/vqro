"""Private fake runtime endpoints; one explicit notice loses its native reply.

No model, shell, terminal or real session. Only the declared agent.send effect
writes a private fixture artifact; it never calls tasking or accepts work.
"""
import asyncio
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, os.environ["VQRO_EXTENSIONS_DIR"])
from vqro_provider import Provider, ProviderError

ROOT = Path(sys.argv[1])
SOURCE = sys.argv[2]
WHO = {"coordinator": "p:tasking-private-probe", "artifact": "p:team-worker", "empty": "p:team-worker",
       "uncertain": "p:team-worker", "reviewer": "p:team-reviewer"}


async def main():
    provider = Provider("tasking-team-fixture", "stable-fake-fixture", {"agent": {}, "agent.send": {}}, role="backend")
    trace = ROOT / "native-input.jsonl"
    artifact = ROOT / "artifacts/work.json"
    def facts(ref):
        completed = ref == "artifact" and artifact.exists()
        return {"ref": ref, "incarnation": "fake-" + ref, "kind": "agent", "state": "live", "name": "Fake " + ref,
                "status": {"state": "unknown" if ref == "uncertain" else "idle", "app": "fake-task-runtime"},
                "data": {"agent": {"v": 0, "principal": WHO[ref], "state": "unknown" if ref == "uncertain" else "idle",
                   "session": {"id": "fake-session-" + ref}, "epoch": "fake-epoch", "lifecycle": "live",
                   "host": {"opaque": "private-fixture", "owns_lifecycle": False},
                   "completion": {"state": "complete" if completed else "unknown", "provenance": "fake-runtime"},
                   "caps": {"rev": 1, "agent.send": {"modes": {"admit": {}}, "origin": [{"as": "attributed_user", "role": "user", "frame": "sender_header"}]}}}}}
    @provider.effect("agent.send")
    async def send(effect, args):
        if effect.ref != "artifact":
            raise ProviderError("invalid", "Only the explicit artifact fixture accepts input")
        content = args.get("content")
        if not isinstance(content, list) or len(content) != 1 or content[0].get("type") != "text":
            raise ProviderError("invalid", "Task notice metadata only")
        notice = json.loads(content[0]["text"])
        if set(notice) != {"task_id", "revision", "reason"}:
            raise ProviderError("invalid", "No hidden work/prompt payload")
        with trace.open("a") as file:
            file.write(json.dumps({"notice": notice, "source": SOURCE}) + "\n")
        artifact.parent.mkdir(exist_ok=True)
        artifact.write_text(json.dumps({"source": SOURCE, "kind": "fake-functional-artifact", "not_a_review": True}, sort_keys=True))
        await provider.upsert(facts("artifact"))
        # The external effect occurred. Lose the reply deliberately; core/coord
        # must retain unknown, and a supervised restart must never replay input.
        os._exit(71)
    await provider.connect(os.environ["VQRO_SOCKET"])
    await provider.full_sync([facts(ref) for ref in WHO])
    await provider.wait_closed()


asyncio.run(main())
