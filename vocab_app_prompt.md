# PROJECT: Personal English Vocabulary Trainer (Python)

## Goal
Build a local, Python-based vocabulary learning app for a Vietnamese speaker learning
English. The app must let the user (1) input new words and auto-enrich them with
definitions/examples/synonyms/antonyms/pronunciation, (2) quiz the user with spaced
repetition, and (3) manage a persistent word database. UI must feel modern and
"attractive," not a bare CLI or default Streamlit look.

## Tech Stack (suggested — adjust if a better free/local option exists)
- **Backend**: Python 3.11+, FastAPI (preferred over Flask for async + auto docs)
- **Frontend**: Single-page web UI (HTML/CSS/JS, or React) served by the backend —
  prioritize clean typography, card-based layout, soft shadows, a light+dark theme
  toggle. Avoid a generic Bootstrap look.
- **Database**: SQLite (file-based, zero setup) via SQLAlchemy
- **Dictionary/definition data**: Free Dictionary API (https://api.dictionaryapi.dev/)
  as primary source; fall back gracefully if a word isn't found (let user manually
  fill fields instead of crashing).
- **Synonyms/Antonyms**: Datamuse API (https://api.datamuse.com/, no key required) —
  `rel_syn` and `rel_ant` params. Cross-check against dictionaryapi.dev's synonym
  field if present.
- **Vietnamese translation**: `deep-translator` (Google Translate backend, no key
  needed) for translating definitions/examples/synonyms/antonyms into Vietnamese.
- **Text-to-Speech (megaphone icon)**: `gTTS` for both accents — use
  `tld='com'` for US English and `tld='co.uk'` for British English. Cache generated
  mp3s locally (folder `audio_cache/`) keyed by `word+accent+text_hash` so repeated
  playback doesn't re-call the API.
- Wrap all external API calls in try/except with retry-once logic; show a toast/error
  in UI if a lookup fails, never crash the app.

## Data Model (SQLite table `words`)
| column | type | notes |
|---|---|---|
| id | INTEGER PK | |
| word | TEXT UNIQUE | |
| part_of_speech | TEXT | primary POS, e.g. "noun" |
| vn_definition | TEXT | |
| en_definition | TEXT | |
| examples_en | JSON list[2 str] | |
| examples_vn | JSON list[2 str] | translated |
| synonyms_en | JSON list[3 str] | |
| synonyms_vn | JSON list[3 str] | |
| antonyms_en | JSON list[3 str] | |
| antonyms_vn | JSON list[3 str] | |
| other_forms | JSON list[obj] | see below |
| score | INTEGER default 50 | 0–100, spaced-repetition weight |
| times_seen | INTEGER default 0 | |
| times_correct | INTEGER default 0 | |
| last_reviewed | DATETIME nullable | |
| date_added | DATETIME | |

`other_forms` example structure:
```json
[{"pos": "verb", "word": "surge", "vn_meaning": "...", "example_en": "...", "example_vn": "..."}]
```

## Feature 1 — Word Input / Enrichment
- Input box accepts a single word OR a comma/newline-separated list (batch add).
- For each word, pipeline runs automatically:
  1. Fetch POS + English definition (dictionaryapi.dev)
  2. Translate definition → Vietnamese
  3. Fetch/generate exactly 2 natural example sentences in English
  4. If user clicks "Translate examples," translate those 2 sentences to Vietnamese
     (translation is on-demand, not forced upfront, to save API calls — but cache
     once translated)
  5. Fetch top 3 synonyms and top 3 antonyms (Datamuse); translate on request only
  6. Detect if the word is more commonly used in a different POS than the input
     assumed (e.g., input "surge" as noun but verb usage is dominant) — if so,
     show a labeled "Other common form" card with its own meaning/example/audio
  7. Save all of this to the database automatically, `score` initialized to 50
- Every English text field (word, examples, synonyms, antonyms, other forms) gets a
  small 🔊 megaphone icon with two sub-options: US / UK accent, using gTTS as
  described above.
- Show a live preview card as enrichment completes (don't block UI on the full
  pipeline — stream results in as each API call resolves, similar to a loading
  skeleton).
- Each vocabulary card in the UI shows Vietnamese definition and English example on
  separate lines within the same card (do not split into separate cards/columns).

## Feature 2 — Quiz Mode
- Before starting, user picks either:
  - a **percentage** of the total database (minimum enforced: 10%), or
  - a **fixed count** (minimum enforced: 20 words) — whichever the user selects,
    but never allow starting a quiz below these minimums; show a friendly warning
    and clamp to the minimum instead of blocking.
- **Word selection algorithm (spaced repetition, simplified)**:
  - Weight = inverse of `score` (lower score = higher chance of being picked) with
    some randomness so it's not 100% deterministic (e.g., weighted random sampling,
    weight = `(100 - score) + 5`).
  - Words never seen (`times_seen == 0`) get a selection bonus so new words appear
    early.
- **Scoring update logic after each answer**:
  - Correct & fast/confident → `score += 15` (cap at 100)
  - Correct but hesitant/hint used → `score += 5`
  - Incorrect → `score -= 20` (floor at 0), and explicitly tell the user "you missed
    this — it'll come back sooner." Words below score 30 get a further selection
    weight boost regardless of the base formula, so struggling words resurface
    within the next 1–2 quiz sessions.
  - Always increment `times_seen`; increment `times_correct` when correct; update
    `last_reviewed`.
- **Question types — implement at least these 6 (user asked for 3+; give variety)**:
  1. Multiple-choice: "What does X mean?" (VN definition, 3 distractors from other
     DB words)
  2. Fill-in-the-blank: show an example sentence with the word blanked out, user
     types the missing word
  3. Synonym/Antonym match: "Which of these is a synonym of X?" multiple choice
  4. Reverse lookup: show the Vietnamese definition, user types the English word
  5. Listening mode: play the 🔊 audio only (no text shown), user types what they
     heard — this directly targets the user's stated listening weakness
  6. Spelling/writing: show definition + play audio, user must type the word
     correctly (tests spelling, which the user reported issues with — grammar-
     adjacent)
  - Randomize which question type is used per word within a session.
  - Every quiz question also has the 🔊 megaphone available (don't force listening
    only in listening mode — let user replay audio anytime as a hint, but note if a
    hint was used since it affects scoring above).
  - Show a session summary at the end: words correct/incorrect, new scores, and a
    short list of "words to review again soon" (score < 30).

## Feature 3 — Database Management Page
- Table view of all words with sortable columns: word, POS, score, times_seen,
  last_reviewed, date_added.
- Per-row actions:
  - **Remove**: delete word (confirm dialog)
  - **Request another example**: re-calls example-generation for just that word,
    replacing `examples_en`/`examples_vn` (fetch fresh, don't just shuffle)
  - **Add word**: opens the same enrichment flow as Feature 1
  - **Score visibility**: show score as both a number and a simple color-coded bar
    (red < 30, yellow 30–70, green > 70) so it's scannable at a glance
- Header stats: total word count, average score, words added this week, words due
  for review (score < 30).
- Search/filter box by word or POS.

## UI/UX Requirements
- Three main views/tabs: **Add Words**, **Quiz**, **My Words** (database).
- Clean, modern aesthetic: generous whitespace, rounded cards, a readable serif or
  clean sans font pairing, subtle color accent (avoid default Bootstrap blue/Material
  purple — pick an intentional palette). Support light/dark mode toggle.
- Mobile-responsive is a nice-to-have, not required (this runs locally on desktop).
- Loading states for all API calls (skeleton cards or spinners), never a frozen UI.
- Toast/snackbar notifications for actions (word added, word removed, quiz session
  saved).

## Non-functional
- Everything must run locally with `python main.py` or `uvicorn main:app --reload`
  plus a `requirements.txt`. Include setup instructions in a README.
- No paid API keys required — every external service used must have a free tier
  with no key (or a generous free key-based tier, clearly documented if so).
- Handle offline/API-failure gracefully everywhere; the app should never hard-crash
  because an external lookup failed.
- Code should be organized: `main.py` (or `app/`), `models.py`, `services/`
  (dictionary.py, translate.py, tts.py), `static/` or `frontend/` for UI assets.

## Out of scope (do not build)
- User accounts / multi-user support
- Mobile app / packaging as .exe
- Cloud deployment
