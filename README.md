# Lexis — a local English vocabulary trainer

Collect words and phrases, study them as cards, drill them with spaced repetition,
and practise writing against them. Everything runs on your own machine.

Vietnamese appears only where it is the content: word meanings, example translations,
and the writing prompts. The interface itself is in English.

---

## Setup

Python 3.11 or newer.

```bash
python3.12 -m venv .venv        # or: uv venv --python 3.12 .venv
source .venv/bin/activate
pip install -r requirements.txt

python main.py                  # or: uvicorn main:app --reload
```

Open **http://127.0.0.1:8000**. Auto-generated API docs live at `/docs`.
The first run creates `vocab.db` and `audio_cache/`.

---

## Using it on several machines

`vocab.db` is in `.gitignore` and must stay there. It is a binary file, so Git
cannot merge two versions of it: studying on a laptop and on a desktop would
produce a conflict whose only resolutions are "keep mine" and "keep theirs",
each of which throws away a day of work. `audio_cache/` is ignored for a
different reason - it is regenerated on demand and costs nothing to lose.

The fix is to stop keeping copies. `VOCAB_DATABASE_URL` points the app at a
database every machine reaches; unset, the app is unchanged, a self-contained
local file.

```bash
export VOCAB_DATABASE_URL="libsql://<db>-<org>.turso.io"   # Turso
export VOCAB_AUTH_TOKEN="<token>"

export VOCAB_DATABASE_URL="postgresql+psycopg://user:pass@host/db"   # or Postgres
```

An exported variable lives only in the terminal that exported it, so starting
the app from a fresh tab quietly falls back to the local file and every word
added there stays on that one machine. Put the settings in a **`.env` file next
to `main.py`** instead — the app reads it at startup, it is gitignored, and it
cannot be forgotten. `.env.example` is the template:

```bash
cp .env.example .env      # then fill in the URL and token
```

Anything already exported still wins, so `VOCAB_DATABASE_URL=... python main.py`
remains a valid one-off override. `/api/sync/status`, shown on the Settings
screen, always names the database actually in use — check it there if in doubt.

### Setting up Turso

Turso runs libSQL, which is SQLite, so the app keeps an **embedded replica**: a
real SQLite file on this machine that libSQL syncs with the server. Reads never
wait on the network, and the collection survives losing it.

```bash
brew install tursodatabase/tap/turso
turso auth signup                    # or: turso auth login
turso db create lexis

turso db show lexis --url            # -> libsql://lexis-<org>.turso.io
turso db tokens create lexis         # -> the auth token
```

Put both in your shell profile (`~/.zshrc`), on every machine:

```bash
export VOCAB_DATABASE_URL="libsql://lexis-<org>.turso.io"
export VOCAB_AUTH_TOKEN="<token>"
```

Then, **once**, from the machine holding the good copy - with the app stopped,
so that the last minutes of studying are included:

```bash
python migrate.py                    # vocab.db -> Turso
```

Every other machine needs the two variables and nothing else: no `vocab.db`, no
migration. `migrate.py` only reads its source and replaces its target, so it is
safe to re-run, and it moves a collection back out again just as well:

```bash
python migrate.py <source-url> <target-url>
```

Each machine still needs the `claude` CLI installed and logged in, or the
writing screen reports the model as unavailable. That is unrelated to where the
data lives.

### What syncing does and does not do

Settings -> **Sync** shows which database this machine talks to, whether the
server is reachable, and how fresh the local copy is.

* **Writes are already continuous.** libSQL sends every insert, edit and score
  to the primary as it happens. Only the other direction has to be asked for,
  which is what the rest of this list is about.
* **On startup** the app pulls the other machines' work down, then writes a JSON
  snapshot. Opening the app on a second machine is enough; nothing to press.
* **Then every 60 seconds**, for as long as the app runs, it pulls again. A word
  added on the desktop shows up on the laptop within the minute without either
  being restarted. `VOCAB_SYNC_SECONDS` changes the interval; the Sync panel
  states the one in force.
* **Sync now** pulls immediately, for when a minute is too long to wait.
* **Offline the app still opens, read-only.** Studying writes scores, and a
  score written into the local replica while the server is unreachable would
  never reach it - libSQL forwards writes over the network and its Python SDK
  has no offline queue. That work would sit on one machine forever while every
  other machine drifted away from it. Refusing the write is worse than useless;
  losing it silently is worse than refusing.

  It clears itself: the same timer retries the primary, and the first attempt
  that succeeds rebuilds the engine and rebinds the session factory, so writes
  start reaching the server again mid-session. No restart, no button.

On Postgres, or on a plain local file, **Sync now** is disabled: there is one
database and nothing to pull.

### Backups

The collection is the one thing here that cannot be regenerated. Every startup
and every sync writes it to `backups/` as JSON - readable, diffable, tied to no
provider - keeping the ten most recent. **Back up only** writes one on demand,
and works offline.

```bash
curl -OJ http://127.0.0.1:8000/api/backup      # -> lexis-backup-<date>.json
```

Restoring replaces every table the file carries, which is why it insists on
being told so:

```bash
python -c "import json,sys;d=json.load(open(sys.argv[1]));d['confirm']='replace';print(json.dumps(d))" \
  backups/lexis-20260824-081200.json \
  | curl -X POST http://127.0.0.1:8000/api/restore -H 'Content-Type: application/json' --data-binary @-
```

Word ids are preserved, because `writing_sessions.target_words` refers to them.

---

## Hosting it

The same code runs as a small website, for using Lexis from a computer where
nothing can be installed. `render.yaml` describes it for [Render](https://render.com)'s
free tier, which sleeps after 15 idle minutes and takes about a minute to wake.

1. **Gemini key** (for the Write screen): <https://aistudio.google.com/apikey>.
   Free, with a small daily cap; on the free tier Google may use the prompts to
   improve its products, so write nothing private in an exercise.
2. **Password**: `python -c "import secrets; print(secrets.token_urlsafe(18))"`.
3. **Update every machine first.** The first start of this version changes the
   shared Turso database (each word gains an owner). A machine still on older
   code would then show both learners' words mixed, and refuse to add a word
   the other learner already has. So on each machine: stop the app, `git pull`,
   add the `VOCAB_PROFILES` line to `.env`, start it again.
4. Render → **New → Blueprint** → this repository, then fill in:

| Variable | Value |
|---|---|
| `VOCAB_DATABASE_URL`, `VOCAB_AUTH_TOKEN` | the same Turso values as in `.env` |
| `VOCAB_PASSWORD` | the password from step 2 (12+ characters, or startup refuses) |
| `VOCAB_PROFILES` | e.g. `Alice,Bob` — also put this line in `.env` on every machine |
| `GEMINI_API_KEY` | the key from step 1 |

The browser asks for the password once (any username), then stays logged in for 30 days. The header
then shows a profile menu; switching needs no password, it only chooses whose
words you see. The first profile owns the collection that existed before
profiles, so leaving `VOCAB_PROFILES` unset anywhere still shows that one.

**Install it as an app**: in Chrome or Edge, menu (⋮) → *Cast, save and share* →
*Install page as app* (the menu entry; Lexis has no service worker, so Chrome may not
offer an install icon in the address bar); on an iPhone, Safari → Share → *Add to Home Screen*;
on Android, Chrome → menu → *Add to Home screen*. It opens full-screen with its
own icon. The icons are the only files served without the password.

On the website, `backups/` lives on a disk Render wipes at every restart. Turso
holds the data; your own machine keeps writing the JSON snapshots. Backup and
restore cover **both** profiles: a restore replaces everyone's words.

Settings (the scoring numbers) are shared by both profiles.

---

## Security

Locally the app is localhost-only; hosted, it adds a password. Both are enforced
in code. These checks run on every request (`guard` in `app/api.py`, settings in
`app/access.py`):

| Risk | Why it is real | Defence |
|---|---|---|
| **DNS rebinding** | Any website can point its own domain at your server and then talk to it as same-origin. | Reject any request whose `Host` is not `localhost` / `127.0.0.1` / `::1` or the one public hostname. |
| **Strangers on the internet** | The hosted URL is reachable by anyone. | `VOCAB_PASSWORD` via HTTP Basic auth, compared in constant time, on every path including static files and `/docs`. At most 20 wrong guesses a minute across all clients; past that every password attempt gets 429 until the minute passes. A browser that already logged in carries a 30-day `HttpOnly` cookie (derived from the password, so changing the password logs everyone out) and is never caught by that limit. A public host without a 12+ character password refuses to start. HSTS, sent from the first 401 on, keeps the password off plain HTTP. |
| **Cross-site requests** | An `<img src=…>` or a form on a hostile page would reach the API with the browser's saved password. | Reject a foreign `Origin`, or a `Sec-Fetch-Site` of `cross-site` / `same-site` — except a GET page navigation, so links to the app from email or chat still open it. |
| **Clickjacking, MIME sniffing, referrer leakage** | Framing the app inside another page; browsers guessing content types; the page URL travelling with outbound requests. | `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`. |

Profiles are not a security boundary: both learners share the password. A row
of one profile can still not be read or changed through the other — every query
filters by profile and a foreign id answers 404.

Also checked and clean: `python main.py` binds `127.0.0.1`; only the Render start
command binds `0.0.0.0`, and on Render the app will not start without a password
(never bind `0.0.0.0` anywhere else without setting one); no CORS middleware; everything injected into the DOM goes
through `esc()`, which matters because content arrives from external APIs and not only
from you; all queries use bound ORM parameters; mp3 filenames are server-generated hashes;
malformed numeric input returns 400/404 rather than 500.

One privacy trade-off, not a vulnerability: what you look up is sent to
dictionaryapi.dev, Wiktionary, Datamuse, Tatoeba, LanguageTool, Google Translate and
Google TTS. That is the cost of key-free services.

---

## The screens

### Add
Type one term, or several separated by commas or newlines. **Look up** only looks up —
nothing is saved. Each result appears as a dashed card with **Save** and **Discard**,
plus a **Save all** button for batches.

Lookup chain, first source with an answer wins:

| Order | Source | Covers |
|---|---|---|
| 1 | dictionaryapi.dev | common single words, with phonetics |
| 2 | Wiktionary REST | idioms, collocations, rare words |
| 3 | shortened variants of the phrase | free-form phrases that are not headwords |

Step 2 is why `in lieu of` and `take a stab` resolve at all — dictionaryapi.dev returns
404 for every phrase. Step 3 handles phrases you type loosely: `take a real stab` is in no
dictionary, so the app drops interior words until `take a stab` matches, and says so on
the card. The canonical form is what gets saved.

Each card leads with the **Vietnamese equivalent** (`disprove` → *bác bỏ*), then the full
definition. Phrases show the definition only: translating them word-for-word teaches the
wrong thing (`take a stab` → *đâm một phát*).

Examples come from Wiktionary/dictionaryapi topped up from the [Tatoeba](https://tatoeba.org)
corpus. Synonyms and antonyms come from Datamuse (`rel_syn`/`rel_ant` for words, `ml` for
phrases). Translation of examples and synonyms happens on demand and is cached.
Every English string has a 🔊 button with **US** / **UK** options.

### Study
Pick a count or a share of the collection. 20 is the suggested count, not a floor —
a shorter focused set is a valid choice.

**Only the words I picked** runs the session on the words starred in the Words screen
instead of the whole collection, for when you already know what you need next — an exam
list, the words you met at work this morning. The sizing still applies, so a picked list
shorter than the requested count simply becomes the whole session. The checkbox stays
disabled while nothing is starred.

Each card shows the whole word: phonetics, part of speech, meanings, examples, synonyms,
antonyms, other forms, audio. New cards are **read aloud automatically** — the word, its
English definition, then both examples — with a Replay button and a toggle to turn it off.
Retype the word to confirm and move on; Enter works. **Back** returns to the previous card
and un-skips it, and the summary offers to run through everything you skipped.

A study pass is worth the `study_pass` setting and does **not** raise `times_correct`.
The word is on screen while you retype it, so this is exposure, not recall.

### Quiz
Six question types, chosen at random per word: pick the meaning, fill the blank, pick the
synonym, Vietnamese → English, listening (audio only), spelling (audio plus definition).

**Review dates.** Every answer sets when the word is due again, because reviewing just
before you would forget is what makes words stick (the spacing effect). A correct answer
without a hint on a due word pushes the next review further out — 1, 3, 7, 16, 37 days —
a correct answer with a hint, or before the word was due, keeps the gap, and a miss brings
the word back tomorrow. A word never
quizzed is due now. **Only words due for review** (on by default) runs the quiz on exactly
those; the header's *due* count is the same number.

**Selection.** The collection splits around the mastery threshold. Each session is about
90% words that need work and 10% already-known words, so the known ones still get checked.
Inside each group the weight is `(100 − score) + 5`, plus 40 for a word never seen and
×1.6 for anything under 30.

**Scoring.** All four amounts are editable in Settings.

| Outcome | Default |
|---|---|
| Correct, no hint | +5 |
| Correct, hint used | +2 |
| Wrong, no hint | −30 |
| Wrong, hint used | −50 |
| Wrong on a word above the reset threshold (70) | straight to 0 |

A wrong answer costs more when a hint was used: help was on the table and the recall still
failed. Missing a word you had mastered means the mastery was not real, so it goes to zero
rather than losing a fixed amount.

Answers are never sent to the browser. The server checks them against the database,
normalising case, punctuation and spacing.

### Write
Generates a Vietnamese paragraph of the length you ask for (100 words or more, 150 by
default), built from **5** words you have studied, containing an affirmative, a negative,
a question and a passive sentence. Five new English words have their meanings woven into
the same paragraph.

The screen is split: Vietnamese on the left, your English on the right, so you can compare
without scrolling. Required words are listed **without glosses** — recalling the meaning is
the exercise. The five new words reveal their meaning on click, and each has **+ Add** to
drop it straight into your collection.

Write within the requested length (about 70% of the Vietnamese word count, ±10%).

**Scoring, out of 100 — a clean, complete text scores exactly 100.** Every deduction is a
setting.

| Deduction | Default |
|---|---|
| per grammar mistake | −5 |
| per spelling mistake | −3 |
| per wording mistake | −1 |
| per required word **misspelled** (its own score also drops to 0) | −8 |
| per required word left unused | −4 |
| length outside the allowed range | −10 |

"Misspelled" and "unused" are told apart carefully, because the harsh branch also zeroes the
word's own score. A **derived form counts as using the word** — *meticulousness* is correct
English and is never punished. A target is only called misspelled when a near-miss token
exists **and** the spellchecker independently rejected that token; otherwise the typo is
already being charged for once and this check would double-charge it. A word that never
appears was simply avoided, which costs essay points only.

**Saving the score requires fixing the mistakes yourself.** The app lists every mistake
with its context and a suggestion, but never applies it. Retype the corrections, then press
**Save score**; it re-checks and refuses to save while anything remains.

**Every finding can be dismissed.** An automated checker is sometimes wrong, so each mistake
and each misspelled-word claim carries a **Dismiss** button. Dismissing re-marks the essay
without that finding: the points come straight back and it stops blocking the save. Purely
cosmetic complaints never appear in the first place — the text is whitespace-normalised
before checking, so "too many consecutive spaces" cannot fire.

The recorded score is the one from your **first** submission and does not change when you
correct the text. Fixing is the condition for the score being kept, not a way to raise it —
otherwise the exercise would just be a retry loop.

### Words
Second in the tab bar, next to Add: both screens are about building the collection, while
Study, Quiz and Write are about practising it, and Progress and Settings close the row.

Sortable table, search by word or part of speech, and per-row icon actions: new example,
edit (fill in anything the lookup missed), **send to** the other profile (copies the word,
not its progress), **reset** the score to 0 (and makes it due again), delete. Score shows as
a number and a colour bar; **Next review** says when the quiz will ask for it again.

The **★** in the first column adds a word to the picked study list, which Study can then
run on its own. **Picked only** filters the table down to that list; **Study these →**
starts the session; **Clear list** empties it without touching the words. The star is a
column on the word, not a browser-side list, so it survives a restart and reaches your
other machines through the same sync as everything else.

### Progress
Average word score, answer accuracy, and how the collection is distributed across score
bands, plus the share at 50+, 80+ and 100. The writing trend charts every saved essay.
Effort is tracked separately: day streak, words added and reviewed this week, active days.

### Settings
Every number that moves a score, in one place, with its default beside it. Changes take
effect on the next answer. **Restore defaults** puts everything back.

---

## Layout

```
main.py                    # entry point: python main.py | uvicorn main:app
migrate.py                 # copy the collection between two databases
render.yaml                # hosted deployment (see "Hosting it")
app/
  access.py                # allowed hosts, password, profiles
  api.py                   # REST endpoints, request guard, static hosting
  db.py                    # engine, session, schema creation and additive migrations
  models.py                # words, writing_sessions
  services/
    http.py                # shared JSON GET, retries once, never raises
    dictionary.py          # source chain, Datamuse, phrase shortening
    wiktionary.py          # fallback lexicon for idioms and phrases
    examples.py            # Tatoeba corpus, sentence filtering and ranking
    translate.py           # EN->VI, two providers, cached
    tts.py                 # gTTS with an on-disk mp3 cache
    enrich.py              # the lookup pipeline
    quiz.py                # selection, question generation, scoring
    llm.py                 # `claude` CLI wrapper for writing prompts
    grammar.py             # LanguageTool checking
    review.py              # model review: word choice, usage, meaning
    writing.py             # exercise construction and marking
    config.py              # the settings table and its defaults
    backup.py              # whole-collection export/import as one JSON file
    sync.py                # replica pull, startup snapshot, status for the panel
static/                    # index.html + css + js, no build step
audio_cache/               # generated mp3s
vocab.db                   # SQLite, created on first run
vocab-replica.db           # embedded replica, only when using Turso
backups/                   # rotating JSON snapshots
```

---

## What writing practice needs

A language model is needed twice here: to compose the Vietnamese paragraph, and to read
the translation back against it. No dictionary API can do either.

- **Generating the prompt** shells out to the `claude` CLI already installed here, running
  headless with your existing login — **no extra API key**. One to two minutes per
  exercise, and it uses your Claude quota. If the paragraph comes back under 150 words the
  app asks once more rather than shipping a thin exercise. If the CLI is missing, the app
  says so plainly.
- **Marking** runs two checkers, because one is not enough:
  - the public [LanguageTool](https://languagetool.org) API — free, no key — for spelling,
    agreement and punctuation. When it refuses a request the app repeats **the service's
    own message** instead of guessing at the cause.
  - a second reading by the model, against the Vietnamese source, for the mistakes
    LanguageTool cannot see: a real word used with the wrong meaning (*invest* the blood
    pressure, sufficient *patient*), invented collocations and malformed clauses, and
    English that says something the Vietnamese did not. LanguageTool passes all of these,
    because they parse.

  Your draft is saved before marking starts, so an outage never costs you the essay.

Every finding, from either checker, carries a span, a Vietnamese explanation and a fix, is
priced by its kind in **Settings**, and can be dismissed if you think it is wrong — which
gives its points back. A model detects mistakes; it never decides the mark. Each group of
deductions is capped, so a weak translation lands on a score that still means something
instead of bottoming out at zero.

Marking runs against `en-US` but **does not penalise British spelling or usage**
(`colour`, `afterwards`), since the app teaches both accents.

---

## Known limits

**Free-form phrases do not always resolve.** Dictionaries only hold the canonical form of
an idiom. `take a real stab` is folded into `take a stab`, but an invented phrase exists
nowhere. The card is still created with empty fields — save it and fill them in with Edit.

**"Also used as" is an estimate.** No free API exposes real per-part-of-speech frequency.
Datamuse's tag order is used as a proxy, cross-checked against the dictionary's ordering.

**Single-word translation is imperfect.** Sentences translate well; an isolated synonym
often does not (`spate` → *cái xẻng*). Read the synonym list in English.

**Phrase synonyms are "means like", not strict synonyms.** Datamuse has no thesaurus
relation for phrases, so the query is looser and can include stray results. Phrase antonyms
are left empty because no free source provides them.

**Writing exercises depend on the collection.** They want 10–20 studied words that have a
Vietnamese meaning. While the collection is small the app tops the set up with unstudied
words and says so on screen rather than quietly shipping a three-word exercise.

**LanguageTool is rate-limited** to roughly 20 requests a minute on the free tier — ample
for one person.

**Offline behaviour.** Every outbound call is wrapped and retried once. A failed lookup
produces a card with empty fields and a message; the app never dies because a service was
unreachable. Marking is the exception: if either checker cannot be reached the submission
is refused rather than scored high by accident.

---

## Out of scope
Separate user accounts, a mobile app, .exe packaging.
