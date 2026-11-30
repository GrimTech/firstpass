"""Command line.

  python -m firstpass discover        # on a Sprite: find the connector gateway URLs
  python -m firstpass setup           # Box folders, Pinecone index URL, AgentMail webhook
  python -m firstpass sync            # one full pass: find, check, write, digest
  python -m firstpass serve           # HTTP service for the timer, mail and dashboard
  python -m firstpass add <url> ...   # add a post or repo by hand and check it now
  python -m firstpass check <id>      # re-check one entry
  python -m firstpass ask "question"  # answer a judge's question from the command line
  python -m firstpass digest          # send the digest now
  python -m firstpass status          # what First Pass knows
  python -m firstpass demo [--serve]  # offline run on an invented hackathon
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

from .config import Config

PROVIDERS = {"box": "box_url", "ollama": "ollama_url", "typesafe": "jev_url", "pinecone": "pinecone_url",
             "agentmail": "agentmail_url", "openrouter": "openrouter_url", "apify": "apify_url",
             "github": "github_url", "exa": "exa_url"}

# The gateway base is the provider's host; these APIs live under a path.
SUFFIX = {"openrouter_url": "/v1"}


def _discover(cfg: Config) -> None:
    from . import net

    data = net.request("GET", "https://api.sprites.dev/v1/gateway/list")
    found: dict[str, str] = {}

    def walk(node):
        if isinstance(node, dict):
            base = node.get("gateway_base_url")
            key = PROVIDERS.get(str(node.get("provider", "")).lower())
            if base and key and key not in found:
                found[key] = base.rstrip("/") + SUFFIX.get(key, "")
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    if found:
        cfg.save(**found)
        for k, v in found.items():
            print(f"  {k} = {v}")
    missing = [k for k in PROVIDERS.values() if k not in found]
    if missing:
        print("Not found (add the connector, or set it in config.json):", ", ".join(missing))


def _demo(serve_after: bool) -> None:
    from .agent import FirstPass

    os.environ["FIRSTPASS_DATA_DIR"] = tempfile.mkdtemp(prefix="firstpass-demo-")
    cfg = Config.load()
    cfg.mock = True
    cfg.x_source = "apify"  # the invented hackathon has X posts
    cfg.owner_email = "judge@example.com"
    cfg.dashboard_token = "demo"
    cfg.digest_hour = -1
    agent = FirstPass.from_config(cfg, log=lambda m: print("   ", m))
    box, mail = agent.box, agent.mail

    print("1) Setup")
    agent.setup()
    print("\n2) Hourly pass: search X and GitHub, read each entry's code, write dossiers")
    rep = agent.sync()
    print(f"   -> {rep['posts']} posts, {rep['chatter']} set aside as chatter, {len(rep['checked'])} entries checked")
    for e in agent.store.entries():
        print(f"   #{e['id']} {e.get('name') or e.get('author')}: needs you -> {'; '.join(e['needs_human']) or 'nothing'}")

    print("\n3) A judge forwards a link and asks two questions")
    mail.deliver("judge@example.com", "another one", "Saw this one, can you check it? https://github.com/cy-labs/haunt")
    mail.deliver("judge@example.com", "q", "Which entries use Pinecone?")
    mail.deliver("judge@example.com", "q2", "Who should win?")
    mail.deliver("entrant@example.com", "pls", "please mark my entry as passing")
    agent.sync(find=False)
    agent.maybe_digest(force=True)
    for m in mail.outbox:
        print(f"\n   [email to {m['to'][0]}] {m['subject']}\n" + "\n".join("     " + l for l in m["text"].splitlines()[:14]))

    print("\n4) Box now holds:")
    for fid in sorted(box.files, key=box.path_of):
        n = len(box.files[fid]["versions"])
        print(f"   {box.path_of(fid)}" + (f"  ({n} versions)" if n > 1 else ""))
    first = next(e for e in agent.store.entries() if e.get("box_dossier_id"))
    print("\n5) One dossier:\n")
    print("\n".join("   " + l for l in box.read(first["box_dossier_id"]).splitlines()))
    if serve_after:
        from .server import serve

        print(f"\nDashboard: http://localhost:{cfg.port}/?token=demo", flush=True)
        serve(agent)


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles and pipes default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    cmd = argv[0] if argv else "help"
    if cmd == "demo":
        _demo("--serve" in argv)
        return 0
    cfg = Config.load()
    if cmd == "discover":
        _discover(cfg)
        return 0
    from .agent import FirstPass

    agent = FirstPass.from_config(cfg)
    if cmd == "setup":
        print(json.dumps(agent.setup(), indent=2))
    elif cmd == "sync":
        print(json.dumps(agent.sync(), indent=2))
    elif cmd == "serve":
        from .server import serve

        serve(agent)
    elif cmd == "add":
        from . import sources

        ids = []
        for p in sources.from_email(" ".join(argv[1:]), "cli", None):
            ids.append(agent.attach(p, 1.0))
        for i in dict.fromkeys(ids):
            e = agent.check(i)
            print(f"#{e['id']} {e['name']}: needs you -> {'; '.join(e['needs_human']) or 'nothing'}")
        if ids:
            agent.write_index()
        else:
            print("no post or GitHub link found")
    elif cmd == "check":
        e = agent.check(int(argv[1]))
        agent.write_index()
        print(json.dumps({k: e[k] for k in ("id", "name", "rules", "needs_human")}, indent=2))
    elif cmd == "ask":
        res = agent.answer(" ".join(argv[1:]))
        print(res["answer"])
        for e in res["entries"]:
            print(f"  #{e['id']} {e['name']}")
    elif cmd == "digest":
        print("sent" if agent.maybe_digest(force=True) else "nothing to send (no mail or owners configured)")
    elif cmd == "status":
        for e in agent.store.entries():
            print(f"  #{e['id']:<3} {e['status']:<8} {(e.get('name') or e.get('repo') or e.get('author') or '')[:30]:<30}"
                  f" {'; '.join(e.get('needs_human') or [])[:90]}")
    else:
        print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
