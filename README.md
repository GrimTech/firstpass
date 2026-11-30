# First Pass

A first-pass agent for hackathon judges, living on a Fly.io Sprite. Built for Hacksgiving 2026.

All week it finds new entries, reads their code, checks them against the rules and writes one folder
per entry in Box. Every morning it emails the judges a digest. Judges can email it questions ("which
entries use Pinecone and Jev?") or forward a link to add an entry. It never picks winners, and anything
it isn't sure about goes on a "needs a human" list instead of being decided. Between passes the Sprite
sleeps.

## How it works

| Step | Who does it |
|---|---|
| Every hour a timer pings the Sprite awake | Fly scheduled Machine → `POST /hook/tick` |
| Find new posts about the event on X | off for now (`x_source=""`): Exa no longer searches X, and Apify needs a paid plan |
| Find new repos that mention the event | **GitHub** search |
| Find entry write-ups on the Fly.io community forum | its public Discourse search (only `community.fly.io` is fetched) |
| Decide which posts are someone's entry and which are chatter | **TypeSafe Jev**, one call per batch of posts |
| Group posts into entries: by repo, or by author until a repo turns up | code |
| Read the repo: dates, commits, and the code itself, in memory | **GitHub** + codeload; never run |
| Code checks: gateway calls, Sprite-specific code, connectors, committed secrets, a live `*.sprites.app` URL, a public post tagging @flydotio | code, with `path:line` evidence |
| Summarise the entry and list what it *claims* | **Ollama Cloud** |
| Check each claim against the code ("no API keys" vs `process.env.OPENAI_API_KEY`) | code |
| Yes/no probability for each rule: runs on a Sprite, uses a connector, built this week, acts on its own | **Jev** |
| Find the closest other entries | **Pinecone** |
| Write `dossier.md` and `checks.json` per entry, and `INDEX.md` | **Box** (each re-check is a new version, so history is the audit trail) |
| Daily digest; answer judges' questions; add forwarded links | **AgentMail** |
| Remember every post and entry all week | SQLite on the Sprite's disk |

A rule call is "yes" or "no" only at 80% or more either way (`sure` in the config); anything in between,
and every "probably not", goes to a human. When an entry's repo gets new pushes, First Pass re-checks it
(at most every 6 hours).

## What it will not do

- **Run anyone's code.** Repos are read from a tarball in memory, never unpacked or executed.
- **Fetch arbitrary links.** Links in posts and READMEs are untrusted, and the Sprite holds connector
  access. The only untrusted URLs it touches are one un-followed hop on a known link shortener (to read
  where it points) and a single GET of a `https://*.sprites.app` page.
- **Take instructions from entries.** READMEs and posts reach a model only as quoted data. A model's
  output is only ever a summary in the dossier or a probability for a fixed question. Text that tries to
  instruct an AI reviewer is flagged for the judges.
- **Contact entrants.** It only emails the configured judges (enforced in code), and only reads mail from
  them that passes DMARC or DKIM.
- **Print secrets.** Key-shaped strings are reported by kind and `path:line`, never by value.
- **Rank.** The index lists entries in the order they were found. Asked who should win, it says that's the
  judges' call.

## Run it offline (no accounts)

```
python -m firstpass demo            # an invented hackathon, end to end
python -W ignore -m unittest discover -s tests
$env:FIRSTPASS_PORT='8099'; python -m firstpass demo --serve   # then http://localhost:8099/?token=demo
```

## Deploy to a Sprite

### 1. Connectors (Fly.io dashboard → your org → Sprites → Connectors)

Access is by Sprite label, and **a Sprite needs every label a policy lists** (adding a second label to
a policy cuts off Sprites that only have the first). So to share Shoebox's connectors without touching
Shoebox, the `firstpass` Sprite carries both labels, and connectors only First Pass uses list just its own:

```
sprite config update --label app:firstpass --label app:shoebox -s firstpass
sprite api /v1/oauth/connections/<id> -- -X PUT -H 'Content-Type: application/json' -d '{"access_policy":{"sprite_labels":["app:firstpass"]}}'
```

Policies accept only `sprite_labels`; other fields are stored but ignored (tested 2026-11-27).

| Connector | Used for |
|---|---|
| Box | dossiers and the index |
| Pinecone | similar entries, search for questions |
| AgentMail | digest and questions. Create a new inbox, e.g. `firstpass@agentmail.to` |
| Apify | X search (`x_source="apify"`). The Actor needs a paid Apify plan to be called by API |
| GitHub | repo reads and search (optional: without it, GitHub allows 60 unauthenticated calls an hour) |
| OpenRouter | stand-in for Ollama and Jev until those have credits. Use `google/gemma-4-31b-it` (paid, about $0.20 per million input tokens): the `:free` tier is shared, rate-limited and capped at 50 requests a day |
| Ollama Cloud, TypeSafe | the real reader and decider |

### 2. Pinecone index (from your own machine, same project as the connector's key)

```powershell
$key = Read-Host "Pinecone API key"
Invoke-RestMethod -Method Post -Uri "https://api.pinecone.io/indexes" -Headers @{ "Api-Key" = $key; "X-Pinecone-Api-Version" = "2025-10" } -ContentType "application/json" -Body '{"name":"firstpass-vectors","dimension":1024,"metric":"cosine","spec":{"serverless":{"cloud":"aws","region":"us-east-1"}}}'
```

### 3. Sprite

```
sprite create firstpass
bash deploy.sh                      # pushes the code (stdlib only, nothing to install)
sprite console -s firstpass
```

Inside the Sprite:

```
cd ~/firstpass
python -m firstpass discover        # fills in the gateway URLs
python - <<'EOF'
from firstpass.config import Config
Config.load().save(owner_email="YOU@EXAMPLE.COM", agentmail_inbox="firstpass@agentmail.to",
                   dashboard_token="pick-a-long-random-string",
                   llm_provider="openrouter", openrouter_model="MODEL-ID", decider="llm")  # stand-in for now
EOF
python -m firstpass setup           # Box folders, Pinecone index URL
python -m firstpass sync            # first pass, by hand 
sprite-env services create firstpass --cmd python3 --args "-m,firstpass,serve" --dir /home/sprite/firstpass --http-port 8080
```

From your machine: `sprite config update --url-auth public -s firstpass`, then `sprite info -s firstpass`
for the URL. Save it as `public_url` the same way, run `python -m firstpass setup` again, and add an
AgentMail webhook (`message.received` → `<sprite url>/hook/mail`) in the AgentMail console if setup
couldn't.

### 4. Hourly timer (a new Fly app; Shoebox's timer stays as it is)

```
fly apps create firstpass-timer --org personal
fly machine run curlimages/curl --app firstpass-timer --schedule hourly --restart no -- -fsS -X POST https://YOUR-SPRITE-URL/hook/tick
```

### 5. Switch to Ollama and Jev before recording

```
python - <<'EOF'
from firstpass.config import Config
Config.load().save(llm_provider="ollama", decider="jev")
EOF
sprite-env services restart firstpass
```

## Commands

```
python -m firstpass add <post or repo url> ...   # add by hand and check now
python -m firstpass check <id>                   # re-check one entry
python -m firstpass ask "which use Pinecone?"    # a judge's question, from the terminal
python -m firstpass digest                       # send the digest now
python -m firstpass status
```
