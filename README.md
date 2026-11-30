# First Pass

**A first-pass reviewer for any pile of submissions and a rulebook.** It lives on a Fly.io Sprite, finds
submissions on its own, checks each one against written rules with evidence from its code, settles the
clear cases, and hands only the judgment calls to a human, with the exact reason.

Anything it can't decide with **80% confidence either way goes to a human**. It never runs submitted code,
never contacts the people who submitted, and never ranks.

**The proof: Hacksgiving 2026.** First Pass ran all week against the hackathon it was built for: over 330
real entries found on GitHub, the Fly forum and Bluesky, each scored live against the four rules. Judges get
a dossier per entry in Box, a daily digest, and answers to emailed questions ("which entries need a human?"
comes back in about 30 seconds with the complete list).

**Not hard-wired to one event.** The event is configuration: its name, search terms, date window and the
rules' wording. To show it, the same code ran once on a different public set with a different rulebook: the
[Apify $1M Challenge](https://docs.apify.com/legal/challenge-terms-and-conditions) (new Actors for the Apify
Store, Nov 2025 to Jan 2026), checked for "is an Actor", "new for the challenge", "pay per event or usage",
"README and schemas" and "no banned sites". Each event has its own database, Box folder and `INDEX.md`.

**Where it fits next**, same machinery, different rulebook:
- marketplace and app-store review (Apify Store Actors, Box's integration directory);
- conference talk proposals (a CFP with written criteria);
- grant and accelerator applications;
- take-home coding tests;
- checking contributions against an open-source project's contributing guide.

- Live: https://firstpass-45q4.sprites.app. The public page shows only counts; entries need the judges' token.
- How it works, end to end, with one real entry traced through every step: [HOW-IT-WORKS.md](HOW-IT-WORKS.md)

## Running it on another event

Give the event its own data folder and config. Leave `event_rules` empty for Hacksgiving's rules, or write
your own; each rule is then asked of Jev as written:

```
FIRSTPASS_DATA_DIR=~/.firstpass-myevent python -m firstpass setup   # own Box folder: First Pass/<event_name>/
```

```json
{
  "event_name": "My Challenge", "event_start": "2025-11-03", "event_end": "2026-01-31T23:59:59Z",
  "event_about": "One sentence on what the event is and what counts.",
  "github_query": "\"my challenge\" in:readme created:2025-11-01..2026-01-31",
  "forum_query": "", "bluesky_query": "", "x_source": "",
  "event_rules": {"is_actor": {"label": "Is an Apify Actor", "question": "Is this repository an Apify Actor ...?"}},
  "event_hint_regex": "Actor\\.charge|pay_per_event", "event_file_regex": "(^|/)\\.actor/|input_schema",
  "platform_checks": false, "pinecone_namespace": "my-challenge", "agentmail_inbox": ""
}
```

## What it does, and with which connector

| Step | Who does it |
|---|---|
| Wake up every hour, and within seconds of a judge's email | a Fly timer Machine → `POST /hook/tick`; **AgentMail** webhook → `POST /hook/mail` |
| Find repos that mention the event | **GitHub** search |
| Find repos built on Sprites this week that never name the event; decide which are entries | **GitHub** search, then **Jev** reads each repo's description, dates and README start. A repo that's another entry's output is filed under that entry; 20–50% goes to a judge as "is this an entry?" |
| Find entry write-ups on the Fly.io forum and Bluesky | their public search (only those hosts are fetched) |
| Sort posts into entries and chatter | **Jev** (TypeSafe), one call per batch of posts |
| Read each repo's code, in memory, never run | **GitHub** + codeload |
| Code checks with `path:line` evidence: gateway calls and the HTTP requests behind them, services named in gateway paths (from the gateway's own list of connectors), Sprite-specific code, schedules / webhooks / loops, committed secrets, text aimed at AI judges, a live `*.sprites.app` URL | code |
| Summarise the entry and list what it *claims* | **OpenRouter** (`google/gemma-4-31b-it`) |
| Test each claim against the code ("no API keys" vs `process.env.OPENAI_API_KEY`) | code |
| Score the rules | **Jev** (TypeSafe), with Jev through **OpenRouter** as automatic backup |
| Find the closest other entries | **Pinecone** |
| Write `dossier.md` + `checks.json` per entry, and `INDEX.md` | **Box** (each re-check is a new version, so history is the audit trail) |
| Daily digest, answers to judges' questions, forwarded links | **AgentMail** |
| Remember every post, entry and event | SQLite on the Sprite's disk |

### How the rules are decided

TypeSafe's advice for Jev is "Jev makes judgments, code makes decisions". So Jev isn't asked "does this
entry act on its own?". It answers ten small factual questions about the evidence ("does it run on a timer?",
"does it start work on a webhook?", "does it loop and poll?", "does the code call the connector gateway?"...),
and code combines them: OR is the highest answer, AND the lowest, and two judgement questions ("is the
gateway call core to the agent?", "does it do real work when triggered?") only count against an entry when Jev
leans "no". On 25 real entries this cut the rule calls left for a human by about a third, and every
"needs a human" now says which part was unclear, e.g. *"Acts on its own? (61%: schedule 60%, webhook 82%,
loop 70%, does real work 61%)"*.

Entries are checked six at a time (`check_workers`): a full re-score of about 300 entries takes under 10 minutes.

A rule call is "yes" at 0.8 or more and "no" at 0.2 or less (`sure` in the config). Anything in between goes
to a human. When an entry's repo gets new pushes, First Pass re-checks it (at most every 6 hours).

### Asking it questions

Email a question to the inbox. If it's really a filter ("which need a human?", "which committed secrets?",
"which use two or more connectors?"), the model only picks the filter, and First Pass builds the **complete**
list from its own records, so the count is exact. Open questions ("what's similar to X?") are answered by
the model from a table of every entry, each listed with its reason.

## What it will not do

- **Run anyone's code.** Repos are read from a tarball in memory, never unpacked or executed.
- **Fetch arbitrary links.** Links in posts and READMEs are untrusted, and the Sprite holds connector
  access. The only untrusted URLs it touches are one un-followed hop on a known link shortener (to read
  where it points) and a single GET of a `https://*.sprites.app` page.
- **Take instructions from entries.** READMEs and posts reach a model only as quoted data. A model's
  output is only ever a summary in the dossier or a probability for a fixed question. Text that tries to
  instruct an AI reviewer is flagged for the judges. Quoted examples (a project's own injection tests) are not.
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

Python 3 standard library only: nothing to install.

## Deploy to a Sprite

### 1. Connectors (Fly.io dashboard → your org → Sprites → Connectors)

Access is by Sprite label, and **a Sprite needs every label a policy lists**: adding a second label to a
policy cuts off Sprites that carry only the first. Give each connector First Pass uses a label the Sprite carries:

```
sprite config update --label app:firstpass -s firstpass
sprite api /v1/oauth/connections/<id> -- -X PUT -H 'Content-Type: application/json' -d '{"access_policy":{"sprite_labels":["app:firstpass"]}}'
```

Policies accept only `sprite_labels`; other fields are stored but ignored (tested 2026-11-27). A new
connector starts with an empty policy, which means no Sprite can use it.

| Connector | Used for |
|---|---|
| TypeSafe | Jev: rule scores and sorting posts |
| OpenRouter | the writer model (`google/gemma-4-31b-it`), and the backup route to Jev (`typesafe/jev-1.14` at `/v1/systemone`) |
| GitHub | repo search and repo reads (without it, GitHub allows 60 unauthenticated calls an hour) |
| Box | dossiers and the index |
| Pinecone | similar entries, and context for questions |
| AgentMail | digest, questions and forwarded links. Create a new inbox, e.g. `firstpass@agentmail.to` |

### 2. Pinecone index (from your own machine, same project as the connector's key)

```powershell
$key = Read-Host "Pinecone API key"
Invoke-RestMethod -Method Post -Uri "https://api.pinecone.io/indexes" -Headers @{ "Api-Key" = $key; "X-Pinecone-Api-Version" = "2025-10" } -ContentType "application/json" -Body '{"name":"firstpass-vectors","dimension":1024,"metric":"cosine","spec":{"serverless":{"cloud":"aws","region":"us-east-1"}}}'
```

### 3. Sprite

```
sprite create firstpass
bash deploy.sh                      # runs the tests, then pushes the code
sprite console -s firstpass
```

Inside the Sprite:

```
cd ~/firstpass
python -m firstpass discover        # fills in the gateway URLs
python - <<'EOF'
from firstpass.config import Config
Config.load().save(owner_email="JUDGE@EXAMPLE.COM", agentmail_inbox="firstpass@agentmail.to",
                   dashboard_token="pick-a-long-random-string",
                   llm_provider="openrouter", openrouter_model="google/gemma-4-31b-it",
                   decider="jev", jev_backup="openrouter")
EOF
python -m firstpass setup           # Box folders, Pinecone index URL
python -m firstpass sync            # first pass, by hand
sprite-env services create firstpass --cmd python3 --args "-m,firstpass,serve" --dir /home/sprite/firstpass --http-port 8080
```

From your machine: `sprite config update --url-auth public -s firstpass`, then `sprite info -s firstpass`
for the URL. Save it as `public_url` the same way and run `python -m firstpass setup` again. The AgentMail
connector can't create webhooks, so add one in the AgentMail console: `message.received`, inbox
`firstpass@agentmail.to`, URL `<sprite url>/hook/mail`.

### 4. Hourly timer (a separate tiny Fly app)

```
fly apps create firstpass-timer --org personal
fly machine run curlimages/curl --app firstpass-timer --schedule hourly --restart no -- -fsS -X POST https://YOUR-SPRITE-URL/hook/tick
```

## Commands

```
python -m firstpass add <post or repo url> ...   # add by hand and check now
python -m firstpass check <id>                   # re-check one entry
python -m firstpass ask "which use Pinecone?"    # a judge's question, from the terminal
python -m firstpass digest                       # send the digest now
python -m firstpass status
```
