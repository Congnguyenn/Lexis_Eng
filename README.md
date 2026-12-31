# Lexis — an English vocabulary trainer

Collect words and phrases, study them as cards, drill them with spaced repetition,
and practise writing with them. Runs on your own machine or as a small website.

---

## Setup

Python 3.11 or newer.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then fill it in, see below
python main.py
```

Open **http://127.0.0.1:8000** (API docs at `/docs`).

---

## Sharing one collection across machines

Left unset, `VOCAB_DATABASE_URL` means a local `vocab.db`. Never commit it: Git
can't merge two copies of a binary file. Point every machine at one shared database
instead, in `.env` (environment variables you export yourself take priority):

```bash
VOCAB_DATABASE_URL="libsql://<db>-<org>.turso.io"            # Turso
VOCAB_AUTH_TOKEN="<token>"
# or: VOCAB_DATABASE_URL="postgresql+psycopg://user:pass@host/db"
```

The Settings screen shows which database is actually in use.

### Setting up Turso

```bash
brew install tursodatabase/tap/turso
turso auth signup                    # or: turso auth login
turso db create lexis
turso db show lexis --url            # -> VOCAB_DATABASE_URL
turso db tokens create lexis         # -> VOCAB_AUTH_TOKEN
```

Then, **once**, on the machine that has the good `vocab.db`, stop the app and run
`python migrate.py` to copy it to Turso. The other machines only need `.env`.
`python migrate.py <source-url> <target-url>` copies between any two databases.

### Syncing

Turso keeps a local copy (`vocab-replica.db`), so reading never waits on the network.

* Changes go to the server straight away.
* Other machines' changes are pulled when the app starts, then every 60 seconds
  (`VOCAB_SYNC_SECONDS`), or right away with **Sync now** on the Settings screen.
* **Offline, the app opens read-only**, so no score can be stranded on one
  machine. It starts saving again by itself once the server is back.

### Backups

Every startup and every sync writes a JSON snapshot to `backups/` and keeps the
ten newest. **Back up only** on the Settings screen writes one on demand.

```bash
curl -OJ http://127.0.0.1:8000/api/backup      # download one

# restore (replaces everything, for both profiles)
python -c "import json,sys;d=json.load(open(sys.argv[1]));d['confirm']='replace';print(json.dumps(d))" \
  backups/lexis-20260824-081200.json \
  | curl -X POST http://127.0.0.1:8000/api/restore -H 'Content-Type: application/json' --data-binary @-
```

---

## Hosting it

`render.yaml` runs the same app on [Render](https://render.com)'s free tier, which
goes to sleep after 15 minutes without visits and takes about a minute to wake up.

1. **Gemini key** for the Write screen: <https://aistudio.google.com/apikey>. Free,
   with a small daily limit. Google may use free-tier prompts, so keep exercises
   free of private details.
2. **Password**: `python -c "import secrets; print(secrets.token_urlsafe(18))"`.
3. **Update every machine first**: stop the app, `git pull`, add `VOCAB_PROFILES`
   to `.env`, start it again. The first start changes the shared database, and
   older code would then mix the two learners' words.
4. Render → **New → Blueprint** → this repository, then fill in:

| Variable | Value |
|---|---|
| `VOCAB_DATABASE_URL`, `VOCAB_AUTH_TOKEN` | the same Turso values as in `.env` |
| `VOCAB_PASSWORD` | the password from step 2 (12+ characters, or the app won't start) |
| `VOCAB_PROFILES` | e.g. `Alice,Bob`, the same on every machine |
| `GEMINI_API_KEY` | the key from step 1 |

The first profile owns the words that existed before profiles. The Settings
numbers are shared. Render erases `backups/` on every restart, so keep the
snapshots your own machine writes.

### Opening the website

1. **Open the address** you were given (like `https://lexis-xxxx.onrender.com`) and
   bookmark it. After 15 minutes without visits, the first load can take up to a
   minute. Wait for it instead of reloading.
2. **Sign in** in the browser's sign-in box: any username, plus the shared password.
   You stay signed in on that browser for 30 days. If you press *Cancel*, reload
   the page to get the box back.
3. **Choose your profile** in the menu at the top right. Each profile has its own
   words, quizzes and writing. Switching needs no password.
4. **Install it as an app (optional)**: Chrome or Edge → menu (⋮) → *Cast, save and
   share* → *Install page as app*. iPhone: Safari → Share → *Add to Home Screen*.
   Android: Chrome → menu → *Add to Home screen*.

**On a work or shared computer**, use a private (incognito) window and don't let the
browser save the password. There is no *Log out* button.

| You see | What to do |
|---|---|
| `Too many wrong passwords; wait a minute.` | Wait a minute, then type it carefully |
| *Đã hết lượt Gemini miễn phí hôm nay* on Write | Today's free Gemini limit is used up. Try tomorrow; everything else still works |
| The page never loads on a work computer | The company network may block it; try your phone |

---

## Security

These checks run on every request (`guard` in `app/api.py`, settings in `app/access.py`):

| Risk | Defence |
|---|---|
| **DNS rebinding**: another site points its own domain at your server | Only `localhost`, `127.0.0.1`, `::1` or the one public hostname are accepted as `Host` |
| **Strangers on the internet** | `VOCAB_PASSWORD` (HTTP Basic, compared in constant time) on every path except the app icons; at most 20 wrong guesses a minute; a 30-day `HttpOnly` login cookie derived from the password, so changing the password signs everyone out; HSTS; a public host without a 12+ character password refuses to start |
| **Cross-site requests**: a hostile page using your saved login | A foreign `Origin` or a cross-site `Sec-Fetch-Site` is rejected, except a plain GET of the home page, so links still open the app |
| **Clickjacking, MIME sniffing, referrer leaks** | `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: no-referrer` |

Profiles are not a security boundary, since both learners share the password. Even
so, every query is filtered by profile, and another profile's ids answer 404.

Also: `python main.py` binds only to `127.0.0.1`; no CORS; all text put into the page goes
through `esc()`; all queries use bound parameters; mp3 filenames are server-made hashes.
Lookups send the word to dictionaryapi.dev, Wiktionary, Datamuse, Tatoeba, LanguageTool
and Google Translate/TTS.

---

## The screens

### Add
Type one term, or several separated by commas or new lines. **Look up** saves nothing.
Each result is a card with **Save**, **Discard** and **Edit** (fix anything before saving),
plus **Save all**.

With `GEMINI_API_KEY` set, one Gemini request per word fills the whole card: the Vietnamese
meaning, definition, IPA, two examples with translations, synonyms and antonyms. You can type
**Vietnamese** (`giảm thiểu` → *mitigate*), a **typo** (`recieve` → *receive*) or an
**inflected form** (`mitigations` → *mitigation*, `went` → *go*); the card says what you typed
and what it shows. Something Gemini cannot recognise is an error, not an empty card.
Lookups and translations use the fast `gemini-3.5-flash-lite` (`VOCAB_GEMINI_FAST_MODEL`);
writing exercises use `gemini-flash-latest` (`VOCAB_GEMINI_MODEL`). After a Gemini failure,
lookups skip Gemini for a minute instead of waiting on it again for every word. The prompt
is `LOOKUP_PROMPT` in `app/services/enrich.py`. Without a key, or when Gemini fails or the
free daily limit runs out, the free sources take over: dictionaryapi.dev, then Wiktionary,
then shorter versions of the phrase (Wiktionary's "plural of …" / "past of …" entries lead
to the base word), with examples from [Tatoeba](https://tatoeba.org), synonyms from Datamuse,
and Google Translate, then MyMemory, then Gemini for the Vietnamese. The backup can't read
Vietnamese or fix typos. Until it is saved, the card's chip
shows which source answered.

### Study
Pick a number of words, or a percent of them (25% of 80 words = 20). **Only the words I picked** uses
the words starred on the Words screen. Each card is read aloud (it can be turned off);
retype the word to move on. **Back** goes to the previous card, and the summary offers
the skipped ones. A study pass gives `study_pass` points but doesn't count as a correct
answer.

### Quiz
Six question types, picked at random for each word: meaning, **translate**, synonym,
Vietnamese → English, listening, spelling.

**Translate** (needs `GEMINI_API_KEY`; otherwise it is the old *fill the blank* on a stored
example). Gemini writes a 10–20-word Vietnamese sentence for the word, one call for the whole
session, and you translate it using that word. Gemini then marks it: the first submission
scores the word (used correctly or not); every other grammar or spelling mistake comes back
as a hint naming the kind of error ("Động từ chưa chia ở thì quá khứ."), never as the
corrected sentence. Fix it and press **Check again**, which re-marks without changing the
score, or **Skip fixing**. The prompts are in `app/services/sentence.py`. If Gemini can't
mark, only the word's presence is checked, and the screen says so. Because the sentence is
written for the word, the marker never rejects the word for fitting the sentence badly.

**Review dates.** A correct answer without a hint, on a word that is due, pushes the next
review out (1 → 3 → 7 → 16 → 37 days). A hint, or an answer before the due date, keeps the
gap; a miss brings the word back tomorrow. Words never quizzed are due now. **Only words
due for review** (on by default) quizzes just those. **Only the words I picked** quizzes the
★ list; ticking it clears *due*, since a picked list is rarely all due (tick both to combine).

**Selection.** About 90% of the words are ones that need work and 10% are already known.
Lower scores and never-seen words come up more often.

**Scoring** (editable in Settings):

| Outcome | Default |
|---|---|
| Correct, no hint | +5 |
| Correct, hint used | +2 |
| Wrong, no hint | −30 |
| Wrong, hint used | −50 |
| Wrong on a word above 70 | straight to 0 |

**Skip** counts as wrong with a hint. Scores stay between 0 and 100, so a word already at 0
loses nothing, and the screen shows the real change and says why.

Answers are checked on the server and never sent to the browser. The score is saved just
after the reply, so the result shows without waiting on the database. **End quiz** and
**End session** (Study) stop early; what you already answered stays saved.

### Write
Translate a Vietnamese paragraph (150 words by default) that uses 5 of your studied words
and introduces 5 new words (each with **+ Add**). Aim for about 70% of the Vietnamese
word count, ±10%.

Scored out of 100 (each deduction is a setting):

| Deduction | Default |
|---|---|
| per grammar mistake | −5 |
| per spelling mistake | −3 |
| per wording mistake | −1 |
| per required word misspelled (its own score drops to 0) | −8 |
| per required word not used | −4 |
| length outside the allowed range | −10 |

Other forms of a word count as using it (*meticulousness* for *meticulous*). To save the
score you must fix every mistake yourself; any finding you think is wrong can be
**dismissed**, which gives its points back. The saved score is the first submission's.

### Words
A sortable, searchable table. Each row has buttons for a new example, edit, **send to** the
other profile (copies the word, not its progress), reset the score, and delete. **Next
review** shows when the word is due. **★** adds a word to the picked study list;
**Picked only**, **Study these →** and **Clear list** work on that list.

### Progress
Average score, accuracy, score bands, the writing trend, streak, and weekly activity.

### Settings
Every scoring number, with its default beside it, plus the Sync and backup panel. Its
**Running** row names the branch and commit this copy runs (on Render, from
`RENDER_GIT_BRANCH` / `RENDER_GIT_COMMIT`).

---

## Layout

```
main.py                    # entry point
migrate.py                 # copy the collection between two databases
render.yaml                # hosted deployment
app/
  access.py                # allowed hosts, password, profiles
  api.py                   # REST endpoints, request guard, static files
  db.py                    # engine, sessions, schema and migrations
  models.py                # words, writing_sessions
  services/
    http.py                # shared JSON GET, retries once
    dictionary.py          # lookup chain, Datamuse, phrase shortening
    wiktionary.py          # idioms and phrases
    examples.py            # Tatoeba examples
    translate.py           # EN -> VI, cached
    tts.py                 # gTTS with an mp3 cache
    enrich.py              # the lookup: Gemini first, free sources as backup
    quiz.py                # selection, questions, scoring, review dates
    llm.py                 # `claude` CLI, or Gemini when there is no CLI
    grammar.py             # LanguageTool
    review.py              # model review of word choice and meaning
    writing.py             # exercise building and marking
    config.py              # settings and defaults
    backup.py              # JSON export/import
    sync.py                # replica pull, snapshots, sync status
static/                    # index.html, css, js; no build step
```

---

## Writing practice needs a language model

To write the Vietnamese paragraph and review your translation, the app uses the
`claude` CLI if it is installed and logged in (no key, uses your Claude quota).
Otherwise it uses Gemini through `GEMINI_API_KEY`. Spelling and grammar go to the free
[LanguageTool](https://languagetool.org) API. The model catches what LanguageTool can't,
such as a real word used with the wrong meaning. British spelling is never penalised.
Your draft is saved before marking starts.

---

## Known limits

- An invented phrase that no dictionary has gets an empty card; fill it in with Edit.
- Gemini can get a very rare word wrong; check the card and use **Edit** before saving.
- Without Gemini, translations of single words can be wrong (`spate` → *cái xẻng*).
- Phrase synonyms are loose matches, and phrases get no antonyms.
- Writing exercises need 10–20 studied words with a Vietnamese meaning; with fewer, the app
  adds unstudied words and tells you.
- LanguageTool allows about 20 requests a minute.
- A failed lookup gives an empty card. Marking refuses to score while a checker is
  unreachable.
