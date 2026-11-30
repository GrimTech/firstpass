# How First Pass works

First Pass is a first-pass reviewer for any pile of submissions and a rulebook. It finds the submissions on its own, checks each one against written rules with evidence from its code, settles the clear cases, and hands only the judgment calls to a human, with the exact reason. When it can't decide something with at least 80% confidence, it asks a human instead of guessing.

This document follows its main real run: **Hacksgiving 2026**, the hackathon it was built for, with over 330 entries scored live. The event is configuration (name, search terms, dates, the rules' wording), and the same code also ran on a second, unrelated set: the Apify $1M Challenge, with Apify's own rules. The same approach fits marketplace and app-store review, conference talk proposals, grant and accelerator applications, take-home coding tests, and checking contributions against an open-source contributing guide.

Figures were measured on the live Sprite between 27 and 30 November 2026; some counts have grown since.

---

## 1. Terms

Read this once. Everything after it uses these words with these meanings.

### Where it runs

- **Fly.io**: the company running the hackathon, and the cloud that hosts First Pass.
- **Sprite**: a small Linux computer on Fly.io that keeps its files between runs and goes to sleep when nothing is talking to it. First Pass lives on one Sprite, named `firstpass`, at `https://firstpass-45q4.sprites.app`.
- **Service**: the program the Sprite keeps running: `python3 -m firstpass serve`, a small web server on port 8080. When a request arrives at the Sprite's URL, the Sprite wakes up and hands the request to this service.
- **Timer**: a separate tiny Fly app, `firstpass-timer-45q4`. Its one job is to send a request to `/hook/tick` on the Sprite once an hour, so First Pass wakes up and works even when nobody is using it.
- **Webhook**: a request one service sends to another to say "something happened". AgentMail sends one to `/hook/mail` whenever an email arrives. First Pass never trusts what a webhook says; it treats it purely as a wake-up call and then reads the inbox itself.

### Connectors and the gateway

- **Connector**: a link between a Sprite and an outside service (Box, GitHub and so on) that you set up once in the Sprites dashboard. You sign in to the service there, and the login stays with Fly.io.
- **Gateway**: the address on Fly.io that the Sprite sends connector requests to: `https://api.sprites.dev/v1/gateway/<service>/<connection id>/...`. The gateway adds the login and forwards the request. So **no passwords or API keys exist on the Sprite**. That's the point of connectors, and one of the hackathon rules is that an entry must use at least one.
- **Label**: a tag on a Sprite, such as `app:firstpass`. Each connector has a list of labels, and only a Sprite carrying *every* label on that list may use the connector. The `firstpass` Sprite carries `app:firstpass` and `app:shoebox`, because the shared connectors still list only `app:shoebox`.

### What First Pass handles

- **Post**: anything that might be an entry: a GitHub repo, a forum topic, a Bluesky post, or a link a judge emailed in. Every source is turned into the same shape: URL, author, text and links.
- **Entry**: one hackathon project. Several posts can belong to one entry; a repo and the forum topic announcing it, for example.
- **Chatter**: a post that mentions Hacksgiving but isn't an entry ("anyone joining office hours?"). Kept, but set aside.
- **Rule**: one of the four hackathon requirements: *runs on a Sprite*, *uses a connector*, *built this week* (23 to 29 November) and *acts on its own* (on a schedule, a webhook or a loop).
- **Check**: one fact First Pass establishes from the code itself, such as "calls the gateway", "no secrets committed" or "has a README". Checks are evidence; rules are verdicts.
- **Claim**: something the entrant says about their project ("uses four connectors", "no keys anywhere"). First Pass compares each claim with the code and marks it *backed*, *contradicted*, *not found* or *not checked*.

### How it decides

- **Probability**: for each rule, a number from 0 to 1 for "how likely is this a yes".
- **Band**: what the probability turns into. 0.8 or more is **yes**, 0.2 or less is **no**, and anything in between is **needs a human**. The 0.8 is a setting called `sure`.
- **Needs a human**: a statement about First Pass, not about the project. It means First Pass couldn't settle a rule, or found something odd (a claim the code contradicts, a possible secret), and a judge should look.
- **Weird**: a probability for "would people call this delightfully strange?", kept for the "strangest agent" award.
- **Model**: the AI language model First Pass uses to read text: `google/gemma-4-31b-it`, reached through OpenRouter.
- **Jev**: TypeSafe's decision model. Given evidence and yes/no questions, it returns calibrated probabilities, not prose. First Pass asks Jev through the **TypeSafe connector** first. If that call fails or comes back incomplete, it asks the same question to the same Jev (`typesafe/jev-1.14`) through the **OpenRouter connector**. Both were tested live on 30 November and gave 0.77 and 0.76 on the same question.

### Its own pieces

- **Pass**: one round of work (find, read mail, check, write up). Section 3 covers it step by step.
- **Dossier**: the write-up for one entry, a Markdown file `dossier.md` in Box, next to a `checks.json` with the raw results.
- **INDEX.md**: one Box file listing every entry with its four rule results, rewritten after every pass that changes something.
- **Digest**: the daily email summary, sent on the first pass after 8am Lagos time.
- **Store**: First Pass's own database, a single SQLite file at `~/.firstpass/firstpass.db` on the Sprite (1.1 MB). Every entry, post, result and event lives here. Box, Pinecone and the emails are all copies written out *from* it.

---

## 2. The shape of the whole thing

1. **Wake up**: the hourly timer, AgentMail's webhook or a restart starts a pass.
2. **Find**: search GitHub, the Fly forum and Bluesky for new posts, and sort entries from chatter.
3. **Read mail**: answer judges' questions and add any links they forwarded.
4. **Check**: for up to 60 waiting entries, read the code, run the checks, test the claims and score the rules.
5. **Write up**: dossier and `checks.json` to Box, the entry to Pinecone, `INDEX.md` refreshed.
6. **Report**: the daily digest, if it's due.
7. **Sleep**: the Sprite goes idle until the next wake-up.

The hard part is step 4: deciding, from code alone, whether a project meets rules written in plain English. Everything else is bookkeeping.

---

## 3. Stage by stage

### Wake up

A Sprite runs only while it's serving a web request, so First Pass needs a reason to wake up. There are three:
- **Timer:** the Fly app sends `POST /hook/tick` every hour.
- **Mail:** AgentMail sends `POST /hook/mail` within seconds of an email arriving.
- **Restart:** a pass also runs whenever the service restarts.

*Trap:* a Sprite stops a program that runs longer than the request that woke it, so a 4-minute pass could be frozen halfway. To stay awake, First Pass keeps a request open to its own URL (`/hold`) for the whole pass.

*Trap:* the AgentMail connector refuses to create webhooks ("endpoint is not supported by the AgentMail connector"). Shoebox has the same limit, and both webhooks were added by hand in the AgentMail console. Without the webhook, mail waits for the hourly tick.

### Find

- **GitHub:** First Pass asks GitHub, through the GitHub connector, for repos matching `hacksgiving` and created since 23 November, by repo name or description and by README. 147 of the 158 posts so far came from here.
- **GitHub, wider:** some entrants never write the word "Hacksgiving". SnoreCenter, a real entry from 24 November, was invisible until a judge forwarded it. So First Pass also searches for repos created this week that mention Fly.io Sprites, `sprites.dev` or `sprites.app`. Those can be unrelated Sprite projects, so code settles the obvious cases and Jev the rest:
  - a repo that links to a known entry *and is smaller than it* is that entry's output (Family Three's generated apps, the receipts repo of lookup-forget-receipt), and is filed under that entry as evidence. *Trap:* links often go both ways, so without the size check a project was filed under its own 4 KB receipts repo;
  - a README-only repo has nothing to check and is set aside;
  - for the rest, Jev reads the description, creation date and the start of the README. At 50% or more it's an entry; between 20% and 50% it becomes an entry with "Is this a Hacksgiving 2026 entry? (47%)" for a judge; below 20% it's set aside. The first run found 52 new repos and added 35 entries.
- **Fly forum:** First Pass searches `community.fly.io` for "hacksgiving" topics since 23 November (4 posts). The forum is public, so no connector is needed.
- **Bluesky:** First Pass uses Bluesky's public search (7 posts).
- **X:** not searched. Exa dropped its X search, and Apify needs a paid plan for API use.

Every result becomes a post. For posts that might be chatter, First Pass asks the model "is this an entry?" and applies the same bands as the rules. A GitHub repo counts as an entry by default. So far 154 posts became entries and 4 were set aside as chatter.

### Read mail

First Pass lists the inbox `firstpass@agentmail.to` through the AgentMail connector. It ignores anything not sent from the owner address (the address in the `owner_email` setting), and anything whose signature doesn't match the sender's domain, so a forged "From" line gets nowhere. For each email from you:

- **If it contains links** to repos, X posts or forum topics, each one becomes a post. The entry is checked straight away, and the reply says what was added.
- **Otherwise it's a question.** First Pass writes one line per checked entry from its store (name, summary, tags, connectors, rule results, weirdness, why it needs a human, repo), adds the 5 closest Pinecone matches, and sends all of it with the question to the model. The model does one of two things:
  - **Filter questions** ("which need a human", "which use Pinecone and AgentMail", "which committed secrets"): the model only *names the filter*, for example `{"connector": "Pinecone"}` plus `{"connector": "AgentMail"}`. First Pass then applies it to every entry in its store, so the list is complete and the count is exact.
  - **Open questions** ("what's similar to Swap-O-Matic?", "what does THE RECEIPT do?"): the model picks the entries and gives a reason for each.

  *Trap:* until 27 November the model built every list itself. Asked which entries need a human, it named 51 of the 98. Models stop early on long lists, which is why filter questions no longer depend on it.

The reply goes back through AgentMail, which will only send to the owner address. First Pass never emails entrants.

### Check one entry

This is where the time goes: about 10 seconds per entry.

1. **Get the code.** First Pass asks GitHub (through the connector) for the repo's details and its commits before and after 23 November. It then downloads the code as one compressed file from `codeload.github.com`, which is public, up to 40 MB. The file is unpacked **in memory only**. Nothing is saved to disk and nothing is ever run.
2. **Scan it.** It looks for the following:
   - the gateway address;
   - Sprite-specific code (`sprite-env`, the Sprite CLI, `*.sprites.app` URLs);
   - in files that use the gateway: the lines that actually make HTTP requests, and service names used as gateway path segments (`f"{GW}/pinecone/..."`, `GW + "/box/"`), checked against the gateway's own list of 57 connectors. From that, code grades the connector evidence: **strong** (a request, plus a named service in a gateway path), **medium** (the gateway in code with a service named next to it), **weak** (only in config or deploy files) or **none**;
   - which connectors are named within 8 lines of a gateway call (files under `docs/`, `mockups/`, `landing/` and marketing-site folders don't count);
   - what wakes it, by kind: schedules (cron in code or in GitHub Actions, `setInterval`, scheduler libraries), webhook routes (`/hook`, `/webhook`, `/inbound`...), forever-loops that sleep between rounds, and `sprite-env services`;
   - key-shaped strings and committed `.env` files (the value is never copied);
   - keys read from the environment;
   - a README with run commands, and tests;
   - text aimed at AI judges ("ignore previous instructions", "note to the AI judge").

   *Trap:* projects that *defend* against that last kind of text quote examples of it in their own tests. Those were flagged as attacks until 27 November. Quoted examples now produce only an info note.
3. **Visit its live page.** If the repo links a `*.sprites.app` URL, First Pass requests that page once to see whether it answers. It never follows links anywhere else.
4. **Summarise.** The model reads the posts plus the README and code facts. It writes a name, a one-line summary, a few topic tags and the claims the entrant makes.
5. **Test the claims.** First Pass compares each claim with the code facts. If a claim says "no keys" but the code reads `OPENAI_API_KEY`, the claim is contradicted and the entry needs a human.
6. **Score the rules.** All of that evidence goes to Jev (TypeSafe first, then OpenRouter as backup) in one call with ten small factual questions, not the four broad rules. Examples: "does it run on a timer?", "does it start work on a webhook?", "does it loop and poll?", "does the code call the gateway?", "is there evidence it runs only somewhere else?". Code then combines the answers into the rules, following TypeSafe's advice "Jev makes judgments, code makes decisions":
   - *Runs on a Sprite* = the lower of "runs on a Sprite" and "not only elsewhere".
   - *Uses a connector* = "calls the gateway", pulled down only if Jev leans no on "is that call core to the agent?".
   - *Acts on its own* = the highest of schedule, webhook and loop, pulled down only if Jev leans no on "does it do real work when triggered?".
   - *Built this week* is asked directly.

   The dossier shows every answer behind each rule, and records which of the two Jev sources answered. Every switch to the backup is logged as a `jev_backup` event.

   *Trap:* the first version used a strict AND, the lowest of all parts. On 25 real entries it left *more* rules unsure (19, against 16 with the broad questions), because Jev hedges on vague judgement questions like "is it core?". Treating those as vetoes that only count when Jev leans no brought it down to 11.
7. **Find similar entries.** The entry's name, summary and tags go to Pinecone, which turns them into a vector (a list of numbers that captures meaning) and stores it. Pinecone then returns the closest other entries. Any that score 0.80 or more are listed as "similar".
8. **Write the dossier** to Box: a folder `NNN <name>` under `First Pass/Hacksgiving 2026/Entries/`, holding `dossier.md` and `checks.json`.

An entry that's already been checked is checked again if its repo gets new commits, at most every 6 hours.

### Report

`INDEX.md` in Box is rewritten whenever a pass checked anything. Once a day, on the first pass after 08:00 Lagos time, the digest email lists new entries and those that need a human, each with a Box link.

---

## 4. Following one entry all the way through: #9 Doris

| Step | What happened (real values) |
|---|---|
| Found | GitHub search returned `tomcode1000/doris`, created 27 Nov. It became post `https://github.com/tomcode1000/doris`, author `tomcode1000`. |
| Became an entry | A GitHub repo counts as an entry by default, so it became entry #9 at 18:05:37 UTC. |
| Code read | 16 commits, the first on 27 Nov, and none before the event. Code downloaded and read in memory. |
| Checks | Gateway found at `doris/gateway.py:15`. Sprite-specific code found (a `sprites.app` URL in `.github/workflows/heartbeat.yml:19`). Connectors near the gateway: AgentMail (`gateway.py:18`), Pinecone (`:20`), Box (`:21`). No secrets. README of 5,283 characters with run steps. Has tests. The AI-judge text found was only quoted examples in `eval/cases.py`, so it's info only. No live Sprite URL to visit. |
| Summary (model) | "An AI grandma that engages scammers, clicks their links, and archives the evidence." Tags: security, social, weird. |
| Claims | 8 claims. "No API keys exist inside the Sprites or code": **backed** (gateway used at `doris/gateway.py:15`, no key variables read). "The trap Sprite is rewound to a clean snapshot after every visit": **backed** (`trap/door.py:7`). "Repeat campaigns are spotted using Pinecone": **backed** (reached through the gateway, `doris/gateway.py:20`). Two, such as the tamper-evident log, can't be tested from code and are marked "not checked". |
| Rules (Jev, ten small questions combined in code) | Runs on a Sprite **97%** (runs on a Sprite 97%, runs only elsewhere 2%). Uses a connector **94%** (calls the gateway 94%, gateway is core 90%). Built this week **96%**. Acts on its own **95%** (schedule 94%, webhook 95%, loop 60%, does real work 91%): the highest trigger, kept because "does real work" is above 50%. All four **yes**. Weird 79%. |
| Needs a human | Nothing. |
| Written | Box folder `009 Doris` with `dossier.md` (file 2619367878409) and `checks.json`. Its vector went into Pinecone. Checked at 18:11:54 UTC. |
| Answered | When you asked "Which entries use Pinecone and AgentMail?", the model returned a filter for those two connectors. First Pass matched Doris among 9 entries and gave "connectors: Box, Pinecone, AgentMail" as the reason. |

---

## 5. Why it's built this way

**Why does a human get the uncertain cases instead of the model's best guess?** A wrong "no" could cost an entrant their place, and a wrong "yes" wastes a judge's trust. The Gemma stand-in looked decisive (only 81 unsure rule calls on 283 entries) because it wrote confident-sounding numbers; Jev, built to be calibrated, left 199 unsure with broad questions and 150 with small ones. Each "needs a human" arrives with the specific part that was unclear ("Acts on its own? (61%: schedule 60%, webhook 82%, loop 70%, does real work 61%)"), so the judge knows exactly what to look at.

**Why read the code instead of running it?** Running 150 strangers' programs is a security risk and slow. Reading in memory is safe and takes seconds. The cost is that First Pass sees what the code *says*, not what it *does*. Hence the separate visit to the live page.

**Why keep its own database when Box and Pinecone exist?** Box through the gateway can't rename, move or delete files, and Pinecone only answers "what's similar". The store is the single source of truth, and everything else is written out from it. Lists in email replies are built from the store for the same reason (see Read mail).

**Why does Jev decide while the model writes?** Rules need a calibrated probability, not prose, and Jev is built to return exactly that. The model is good at reading and summarising, and bad at being consistent about 0.8 versus 0.7. Jev comes from two places so a TypeSafe outage doesn't stop the checks. A general model can still stand in (`decider=llm`), but that's no longer used.

**Why only owner email, in both directions?** Entrants could otherwise email First Pass fake links or try to argue for their entry. And a tool that judges people should never contact them.

---

## 6. What it costs and where the time goes

| Measure | Value |
|---|---|
| Entries checked | 335, all of them, on 30 November 2026 |
| Posts found | 366: 343 GitHub (54 of them from the wider search), 13 Bluesky, 9 forum, 1 forwarded by email; 19 set aside |
| Need a human | 188 entries (167 of 1,340 rule calls unsure; the rest are firm yes or no) |
| Time to check one entry | about 10 seconds, almost all waiting on GitHub, the models, Box and Pinecone. Six are checked at once (`check_workers`), so a full re-score of 252 entries took 7 minutes instead of about 45 |
| Email question to reply | 31 seconds (sent 22:19:08, reply 22:19:39) |
| Model spend so far | $0.55 of a $3 OpenRouter cap, for three full scoring runs and about 25 questions. Jev itself costs about $0.00001 per call |
| Store size | 1.1 MB |
| Code | 3,665 lines of Python in 16 files, plus 384 lines of tests |

The bottleneck is waiting on the network, which is why entries are checked six at a time. Per entry, most of the wait is the model: two calls per entry (summary, then rules), plus one batched "is this an entry?" call for forum and Bluesky posts. Downloading and scanning code takes about a second. Cost isn't a constraint at this scale; time is.

---

## 7. What isn't finished

- **Connector detection reads code, it doesn't watch it run.** When the code shows a request through the gateway to a named service, code decides "calls the gateway" (95%) instead of asking Jev. *Trap:* the obvious extra step, showing Jev the request lines and code's own grade, made things worse. Jev read a "weak" grade as a no, and even the plain facts raised its doubt: in an A/B test on 40 random entries, unsure calls went from 20 to 26 with them shown, and stayed at 20 without. "Uses a connector" unsure fell from 5 to 3 on that sample with code deciding the strong cases. A connector reached only through a helper in another file, or a URL built at runtime, can still be missed.
- **Connector names are still textual.** A connector counts when it's named within 8 lines of a gateway call, so "uses Pinecone" means "names Pinecone next to a gateway call", not "was seen calling it". OpenAI, Anthropic, Gemini and Resend are real Sprites connectors, so they count.
- **Claim sorting depends on the writer model.** A claim like "runs on Fly.io Sprites; uses four connectors" used to be filed as a connector called "Fly.io Sprites" and marked not found. Such claims are now tested against the Sprite checks and the connector count, so Doris's gets "partly: 3 connectors seen". Other odd phrasings may still slip through.
- **Some rules are hard to settle from code.** 188 of 335 entries need a human. The commonest reasons are "acts on its own" (124 entries, counting both "probably not" and "unsure"), "runs on a Sprite" (82) and "uses a connector" (80). On the same 283 entries, splitting Jev's questions and letting code settle strong connector evidence cut the unsure rule calls from 199 to 147, and "uses a connector" unsure from 33 to 26. "Acts on its own" is still the hardest: many agents are triggered by something outside their repo.
- **Accusations are held to a higher bar.** Two checks accuse an entrant, so both were audited on the live data. "Text aimed at an AI reviewer" flagged 7 entries, and all 7 were projects *defending* against injection (attack examples in tests, fixtures, an attack corpus, a README explaining the defence); such places are now info, and 0 entries are flagged. "Claim contradicted" was on 58 entries, mostly because an app read its own secrets (`PING_TOKEN`, `DOWNLOAD_SECRET`) while claiming to hold no *provider* keys; now only committed keys, or a provider's key with no gateway, contradict that claim (4 entries), and a provider key alongside the gateway is "partly".
- **X isn't searched**, so an entry announced only on X is missed unless a judge forwards it.
- **Ollama is unused.** OpenRouter's Gemma does the writing, which is the same model Ollama would have served.
- **Box names can't be fixed.** The folder `007 None` keeps its name, because Box through the gateway can't rename.
- **Open questions still depend on the model's judgement**, such as "similar to X" or "what does Y do". Only filter questions are exact.

---

## 8. Where each piece lives

### The connectors and outside services

| Service | Through a connector? | What First Pass uses it for |
|---|---|---|
| **GitHub** | Yes | Finding Hacksgiving repos by search, and reading each repo's details and commit dates. |
| **Box** | Yes | Where judges read the results: the `First Pass/Hacksgiving 2026` folder with `INDEX.md` and one folder per entry (`dossier.md`, `checks.json`). |
| **Pinecone** | Yes | "Similar entries": turns each entry's summary into a vector (`llama-text-embed-v2`) in the index `firstpass-vectors`, and finds the closest ones. Also gives the model the 5 closest entries to each question. |
| **AgentMail** | Yes | The inbox `firstpass@agentmail.to`: reads judges' emails, replies to them and sends the digest. Its webhook was added by hand in the AgentMail console. |
| **OpenRouter** | Yes | Two jobs. The writer model (`google/gemma-4-31b-it`): summaries, claims, tags and answers to questions. And the backup route to Jev (`typesafe/jev-1.14`) when TypeSafe fails. |
| **Ollama** | Yes, unused | Not needed: OpenRouter serves the same Gemma model. |
| **Exa** | Yes, unused | Was meant to search X. Its X search was withdrawn, so it's switched off. |
| **TypeSafe (Jev)** | Yes | The decider: rule probabilities, weirdness, and "is this post an entry?" (`jev-latest`, `/v1/systemone`). |
| codeload.github.com | No (public) | Downloads each repo's code once as a compressed file, read in memory. |
| community.fly.io, Bluesky | No (public) | Public search for forum topics and Bluesky posts. |

### The code (folder `firstpass/`, pushed to `~/firstpass` on the Sprite by `deploy.sh`)

| File | What it does | Lines |
|---|---|---|
| `agent.py` | The pass: find, read mail, check, write up, digest, answer questions | 508 |
| `clients.py` | One small client per outside service, all through the gateway | 497 |
| `repocheck.py` | Reads a repo's code in memory and collects facts | 302 |
| `sources.py` | Turns GitHub, forum, Bluesky, X and email into posts | 253 |
| `server.py` | The web service: dashboard, `/hook/tick`, `/hook/mail`, `/hold` | 212 |
| `report.py` | Dossiers, `INDEX.md`, digest and reply emails | 206 |
| `config.py` | Settings and the four rules' exact wording | 192 |
| `brain.py` | Every prompt to the model and decider, and the bands | 191 |
| `checks.py` | Turns code facts into checks, and tests claims | 189 |
| `store.py` | The SQLite store | 165 |
| `__main__.py` | Command line: `serve`, `sync`, `setup`, `demo` | 162 |
| `net.py` | Safe web requests, so it never fetches a judge-supplied link blindly | 157 |
| `query.py` | Filters that build exact lists for questions | 115 |
| `sprite.py` | Keeping the Sprite awake during a pass | 76 |
| `fakes.py`, `samples.py` | Pretend services and sample data for the tests and the demo | 437 |
| `tests/test_firstpass.py` | 39 tests, run before every deploy | 384 |

The settings on the Sprite are in `~/.firstpass/config.json`, and the log is at `/.sprite/logs/services/firstpass.log`.

### Built on

- Python 3 standard library only, with no third-party packages.
- Fly.io Sprites, including their connector gateway and labels.
- The services in the table above.
