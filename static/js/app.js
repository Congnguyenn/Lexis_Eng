/* Lexis — single-page UI. Vanilla JS, no build step. */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/* Line icons, drawn for Lexis: same stroke on every OS, unlike emoji. */
const svg = (paths) => `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
const ICON = {
  speaker: svg('<path d="M4 9h3l5-4v14l-5-4H4z"/><path d="M16 9a3.5 3.5 0 0 1 0 6"/><path d="M18.5 6.5a7 7 0 0 1 0 11"/>'),
  example: svg('<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>'),
  edit: svg('<path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M13.5 6.5l4 4"/>'),
  reset: svg('<path d="M4 12a8 8 0 1 0 2.3-5.7"/><path d="M4 4v5h5"/>'),
  remove: svg('<path d="M4 7h16"/><path d="M9 7V4h6v3"/><path d="M6 7l1 13h10l1-13"/>'),
  send: svg('<path d="M21 3L10 14"/><path d="M21 3l-7 18-4-7-7-4z"/>'),
};
let OTHER_PROFILES = [];      // profiles a word can be sent to

const WORDS = new Map();      // id -> saved word, the client-side cache
const PREVIEWS = new Map();   // temp key -> looked-up word not yet saved
let previewSeq = 0;

/* ------------------------------ shell ------------------------------ */
function toast(message, kind = '') {
  const node = document.createElement('div');
  node.className = `toast ${kind}`;
  node.textContent = message;
  $('#toasts').appendChild(node);
  setTimeout(() => node.remove(), 3800);
}

/* All tabs share the profile cookie: if another tab switched, reload rather
   than write into the other learner's collection. */
const profileCookie = () => (document.cookie.match(/(?:^|; )lexis_profile=([^;]*)/) || [])[1] || '';
const LOADED_PROFILE = profileCookie();

async function api(url, options = {}) {
  if (profileCookie() !== LOADED_PROFILE) {
    location.reload();
    throw new Error('Profile changed in another tab — reloading.');
  }
  const res = await fetch(url, { headers: { 'Content-Type': 'application/json' }, ...options });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    throw new Error(detail.detail || `Request failed (${res.status})`);
  }
  return res.json();
}

const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
document.documentElement.dataset.theme =
  localStorage.getItem('lexis-theme') || (prefersDark ? 'dark' : 'light');
$('#theme-toggle').onclick = () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('lexis-theme', next);
  if ($('#view-progress').classList.contains('is-active')) loadProgress();
};

/* Profile menu: switching sets the cookie and reloads. */
(async () => {
  const select = $('#profile-switch');
  try {
    const { profiles, current } = await api('/api/profiles');
    if (profiles.length < 2) return;
    OTHER_PROFILES = profiles.filter((name) => name !== current);
    select.innerHTML = profiles.map((name) =>
      `<option value="${esc(name)}"${name === current ? ' selected' : ''}>${esc(name)}</option>`).join('');
    select.hidden = false;
    select.onchange = () => {
      const secure = location.protocol === 'https:' ? '; secure' : '';
      document.cookie = `lexis_profile=${encodeURIComponent(select.value)}; path=/; max-age=31536000; samesite=strict${secure}`;
      location.reload();
    };
  } catch { /* single-profile behaviour is the safe fallback */ }
})();

$$('.tab').forEach((tab) => {
  tab.onclick = () => {
    $$('.tab').forEach((t) => t.classList.toggle('is-active', t === tab));
    $$('.view').forEach((v) => v.classList.toggle('is-active', v.id === `view-${tab.dataset.view}`));
    const view = tab.dataset.view;
    if (view === 'db') loadDatabase();
    if (view === 'quiz' || view === 'study') refreshStats();
    if (view === 'write') loadWritingHistory();
    if (view === 'progress') loadProgress();
    if (view === 'settings') { loadSettings(); loadSync(); }
  };
});
const goto = (view) => $(`.tab[data-view="${view}"]`).click();

/* ------------------------------ audio ------------------------------ */
function speaker(text) {
  return `<span class="speak" data-text="${esc(text)}">
    <button class="sp-main" title="Play (US)" aria-label="Play">${ICON.speaker}</button>
    <span class="accents"><button data-accent="us">US</button><button data-accent="uk">UK</button></span>
  </span>`;
}

function play(text, accent = 'us') {
  const audio = new Audio(`/api/tts?text=${encodeURIComponent(text)}&accent=${accent}`);
  audio.onerror = () => toast('Could not generate audio — check your connection.', 'err');
  audio.play().catch(() => toast('Playback blocked by the browser, click again.', 'err'));
  return audio;
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('.speak button');
  if (!button) return;
  play(button.closest('.speak').dataset.text, button.dataset.accent || 'us');
  document.dispatchEvent(new CustomEvent('lexis:audio-used'));
});

/* ------------------------------ word card ------------------------------ */
function tagList(label, en, vn, ref, field) {
  if (!en.length) return '';
  const tags = en.map((item, i) => `<span class="tag">${esc(item)} ${speaker(item)}
      ${vn[i] ? `<span class="vn">· ${esc(vn[i])}</span>` : ''}</span>`).join('');
  const action = vn.length
    ? ''
    : `<button class="btn tiny ghost" data-translate="${field}" ${ref}>Translate</button>`;
  return `<div class="tag-row"><span class="label">${label}</span>${tags}${action}</div>`;
}

/* One renderer for both states: `saved` cards act on a database row, `preview`
   cards act on an in-memory lookup the user has not committed yet. */
function wordCard(word, mode = 'saved', key = null) {
  const preview = mode === 'preview';
  const cardKey = preview ? key : word.id;
  const ref = preview
    ? `data-mode="preview" data-key="${key}"`
    : `data-mode="saved" data-id="${word.id}"`;

  const examples = (word.examples_en || []).map((sentence, i) => `
    <div class="example">
      <span class="en">${esc(sentence)} ${speaker(sentence)}</span>
      ${word.examples_vn?.[i] ? `<span class="vn">${esc(word.examples_vn[i])}</span>` : ''}
    </div>`).join('');

  const translateExamples = (word.examples_en || []).length && !(word.examples_vn || []).length
    ? `<button class="btn tiny ghost" data-translate="examples" ${ref}>Translate examples</button>`
    : '';

  const others = (word.other_forms || []).map((form) => `
    <div class="other-form">
      <span class="badge alt">Also used as ${esc(form.pos)}</span>
      <div class="def-vn" style="margin-top:8px">${esc(form.vn_meaning || form.en_meaning)}</div>
      ${form.example_en ? `<div class="example"><span class="en">${esc(form.example_en)} ${speaker(form.example_en)}</span>
        ${form.example_vn ? `<span class="vn">${esc(form.example_vn)}</span>` : ''}</div>` : ''}
    </div>`).join('');

  const notices = [];
  if (word.typed_as) notices.push(`You typed “${esc(word.typed_as)}” — showing “${esc(word.word)}”.`);
  if (word.missing?.length) notices.push(`Not found: ${esc(word.missing.join(', '))}. Save it, then use Edit.`);

  const actions = preview
    ? `<div class="row">${translateExamples}
         <button class="btn tiny ghost" data-edit data-key="${key}">Edit</button>
       </div>
       <div class="card-footer">
         <button class="btn primary" data-save="${key}">Save</button>
         <button class="btn ghost" data-discard="${key}">Discard</button>
       </div>`
    : `<div class="row">${translateExamples}
         <button class="btn tiny ghost" data-new-example="${word.id}">New example</button>
         <button class="btn tiny ghost" data-edit="${word.id}">Edit</button>
       </div>`;

  return `<article class="word-card${preview ? ' is-preview' : ''}" data-card="${cardKey}">
    <div class="word-head">
      <span class="headword">${esc(word.word)}</span>
      ${speaker(word.word)}
      ${word.phonetic ? `<span class="phonetic">${esc(word.phonetic)}</span>` : ''}
      ${word.part_of_speech ? `<span class="badge">${esc(word.part_of_speech)}</span>` : ''}
      ${word.source ? `<span class="chip">${esc(word.source)}</span>` : ''}
    </div>

    ${word.vn_word ? `<div class="vn-word">${esc(word.vn_word)}</div>` : ''}
    ${notices.map((text) => `<div class="notice">${text}</div>`).join('')}

    <div class="def-block">
      <div class="def-vn">${esc(word.vn_definition) || '<i class="muted">No Vietnamese meaning yet.</i>'}</div>
      <div class="def-en">${esc(word.en_definition)}</div>
      ${examples || '<div class="muted small" style="margin-top:8px">No example sentence found.</div>'}
      ${actions}
    </div>

    ${tagList('Synonyms', word.synonyms_en || [], word.synonyms_vn || [], ref, 'synonyms')}
    ${tagList('Antonyms', word.antonyms_en || [], word.antonyms_vn || [], ref, 'antonyms')}
    ${others}
  </article>`;
}

function repaint(word) {
  WORDS.set(word.id, word);
  $$(`[data-card="${word.id}"]`).forEach((node) => { node.outerHTML = wordCard(word); });
}

function repaintPreview(key) {
  const item = PREVIEWS.get(key);
  $$(`[data-card="${key}"]`).forEach((node) => { node.outerHTML = wordCard(item, 'preview', key); });
}

/* ------------------------------ card actions ------------------------------ */
async function savePreview(key) {
  const saved = await api('/api/words', { method: 'POST', body: JSON.stringify(PREVIEWS.get(key)) });
  PREVIEWS.delete(key);
  WORDS.set(saved.id, saved);
  $$(`[data-card="${key}"]`).forEach((node) => { node.outerHTML = wordCard(saved); });
  updateSaveAll();
  return saved;
}

function updateSaveAll() {
  $('#add-save-all').classList.toggle('hidden', PREVIEWS.size === 0);
  $('#add-save-all').textContent = `Save all (${PREVIEWS.size})`;
}

document.addEventListener('click', async (event) => {
  const translate = event.target.closest('[data-translate]');
  const fresh = event.target.closest('[data-new-example]');
  const edit = event.target.closest('[data-edit]');
  const save = event.target.closest('[data-save]');
  const discard = event.target.closest('[data-discard]');
  if (!translate && !fresh && !edit && !save && !discard) return;

  if (edit) {
    const key = edit.dataset.key;
    openEditor(key ? PREVIEWS.get(key) : WORDS.get(Number(edit.dataset.edit)), key);
    return;
  }

  if (discard) {
    const key = discard.dataset.discard;
    PREVIEWS.delete(key);
    $$(`[data-card="${key}"]`).forEach((node) => node.remove());
    updateSaveAll();
    return;
  }

  const button = translate || fresh || save;
  const label = button.textContent;
  const inTable = Boolean(button.closest('#db-table'));
  button.disabled = true;
  button.textContent = '…';

  try {
    if (save) {
      const saved = await savePreview(save.dataset.save);
      toast(`Saved “${saved.word}”.`);
      refreshStats();
    } else if (translate && translate.dataset.mode === 'preview') {
      const key = translate.dataset.key;
      const item = PREVIEWS.get(key);
      const field = translate.dataset.translate;
      const { translations } = await api('/api/translate', {
        method: 'POST', body: JSON.stringify({ texts: item[`${field}_en`] || [] }),
      });
      item[`${field}_vn`] = translations;
      repaintPreview(key);
    } else if (translate) {
      repaint(await api(`/api/words/${translate.dataset.id}/translate?field=${translate.dataset.translate}`,
        { method: 'POST' }));
    } else {
      const result = await api(`/api/words/${fresh.dataset.newExample}/examples`, { method: 'POST' });
      if (result.status === 'empty') toast('No further example sentence found.', 'err');
      else { repaint(result.word); toast('New example loaded.'); }
      if (inTable) loadDatabase();
    }
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
});

$('#add-save-all').onclick = async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  const keys = [...PREVIEWS.keys()];
  let saved = 0;
  for (const key of keys) {
    try { await savePreview(key); saved += 1; } catch (err) { toast(err.message, 'err'); }
  }
  button.disabled = false;
  toast(`Saved ${saved} of ${keys.length}.`);
  refreshStats();
};

/* ------------------------------ manual editor ------------------------------ */
/* `key` set: an unsaved preview, edited in memory until its Save is pressed. */
function openEditor(word, key = null) {
  if (!word) return;
  $('#modal-body').innerHTML = `
    <h2>Edit “${esc(word.word)}”</h2>
    <label class="label">Part of speech</label>
    <input type="text" id="ed-pos" value="${esc(word.part_of_speech)}" />
    <label class="label">Vietnamese equivalent</label>
    <input type="text" id="ed-vnword" value="${esc(word.vn_word)}" />
    <label class="label">Vietnamese meaning</label>
    <textarea id="ed-vn" rows="2">${esc(word.vn_definition)}</textarea>
    <label class="label">English meaning</label>
    <textarea id="ed-en" rows="2">${esc(word.en_definition)}</textarea>
    <label class="label">Examples, one per line</label>
    <textarea id="ed-ex" rows="3">${esc((word.examples_en || []).join('\n'))}</textarea>
    <div class="row"><button class="btn primary" id="ed-save">Save</button></div>`;
  $('#modal').classList.remove('hidden');

  $('#ed-save').onclick = async () => {
    const examples = $('#ed-ex').value.split('\n').map((s) => s.trim()).filter(Boolean);
    const fields = {
      part_of_speech: $('#ed-pos').value.trim(),
      vn_word: $('#ed-vnword').value.trim(),
      vn_definition: $('#ed-vn').value.trim(),
      en_definition: $('#ed-en').value.trim(),
      examples_en: examples,
      // Keep the translations unless the sentences they belong to changed.
      examples_vn: examples.join('\n') === (word.examples_en || []).join('\n') ? (word.examples_vn || []) : [],
    };
    try {
      if (key) {
        Object.assign(word, fields);
        repaintPreview(key);
      } else {
        repaint(await api(`/api/words/${word.id}`, { method: 'PATCH', body: JSON.stringify(fields) }));
        if ($('#view-db').classList.contains('is-active')) loadDatabase();
      }
      $('#modal').classList.add('hidden');
      toast(key ? 'Updated. Press Save to keep the word.' : 'Saved.');
    } catch (err) { toast(err.message, 'err'); }
  };
}
$('#modal-close').onclick = () => $('#modal').classList.add('hidden');
$('#modal').onclick = (e) => { if (e.target.id === 'modal') $('#modal').classList.add('hidden'); };

/* ------------------------------ stats ------------------------------ */
async function refreshStats() {
  try {
    const s = await api('/api/stats');
    $('#header-stats').innerHTML = `
      <span class="chip"><b>${s.total}</b> words</span>
      <span class="chip">avg <b>${s.average_score}</b></span>
      <span class="chip">due <b>${s.due_for_review}</b></span>`;
    $('#db-stats').innerHTML = `
      <div class="stat"><span class="n">${s.total}</span><span class="k">Words</span></div>
      <div class="stat"><span class="n">${s.average_score}</span><span class="k">Average score</span></div>
      <div class="stat"><span class="n">${s.added_this_week}</span><span class="k">Added this week</span></div>
      <div class="stat"><span class="n">${s.due_for_review}</span><span class="k">Due for review</span></div>`;
    paintPicked(s.starred || 0);
    $('#quiz-due-count').textContent = s.due_for_review;
    return s;
  } catch { return null; }
}

/* ============================== ADD ============================== */
$('#add-btn').onclick = () => {
  const raw = $('#add-input').value.trim();
  if (!raw) { toast('Enter at least one word.', 'err'); return; }

  const button = $('#add-btn');
  button.disabled = true;
  PREVIEWS.clear();
  updateSaveAll();
  $('#add-results').innerHTML = '';

  const source = new EventSource(`/api/words/stream?words=${encodeURIComponent(raw)}`);
  let done = 0;
  let total = 0;

  source.onmessage = (event) => {
    const message = JSON.parse(event.data);

    if (message.status === 'begin') {
      total = message.words.length;
      $('#add-results').innerHTML = message.words.map((term) => `
        <div class="skeleton" data-slot="${esc(term)}">
          <div class="row between"><b>${esc(term)}</b><span class="muted small">looking up…</span></div>
          <div class="sk-line" style="width:70%"></div>
          <div class="sk-line" style="width:90%"></div>
          <div class="sk-line" style="width:45%"></div>
        </div>`).join('');
      $('#add-status').textContent = `0/${total}`;
      return;
    }

    if (message.status === 'done') {
      source.close();
      button.disabled = false;
      $('#add-status').textContent = `${done}/${total} looked up.`;
      return;
    }

    done += 1;
    $('#add-status').textContent = `${done}/${total}`;
    const slot = $(`[data-slot="${CSS.escape(message.typed)}"]`);

    if (message.status === 'error') {
      if (slot) slot.outerHTML = `<div class="panel"><b>${esc(message.typed)}</b>
        <div class="muted small">${esc(message.error)}</div></div>`;
      toast(message.error || `Lookup failed for “${message.typed}”.`, 'err');
      return;
    }

    if (message.status === 'duplicate') {
      WORDS.set(message.data.id, message.data);
      if (slot) slot.outerHTML = wordCard(message.data);
      toast(`“${message.data.word}” is already saved.`);
      return;
    }

    const key = `p${previewSeq += 1}`;
    PREVIEWS.set(key, message.data);
    if (slot) slot.outerHTML = wordCard(message.data, 'preview', key);
    else $('#add-results').insertAdjacentHTML('beforeend', wordCard(message.data, 'preview', key));
    updateSaveAll();
  };

  source.onerror = () => {
    source.close();
    button.disabled = false;
    toast('Lost connection to the server.', 'err');
  };
};

/* ============================== STUDY ============================== */
let study = null;

$('#study-start').onclick = async () => {
  try {
    const data = await api('/api/study/start', {
      method: 'POST',
      body: JSON.stringify({
        mode: $('#study-mode .is-active').dataset.mode,
        value: Number($('#study-value').value),
        starred: $('#study-starred').checked,
      }),
    });
    if (data.notice) toast(data.notice);
    data.words.forEach((word) => WORDS.set(word.id, word));
    study = { ...data, index: 0, learned: [], skipped: [] };
    $('#study-setup').classList.add('hidden');
    $('#study-summary').classList.add('hidden');
    $('#study-play').classList.remove('hidden');
    renderStudyCard();
  } catch (err) { toast(err.message, 'err'); }
};

/* What the card reads out: the word, its English meaning, then both examples. */
function studyNarration(word) {
  const parts = [word.word];
  if (word.en_definition) parts.push(word.en_definition);
  parts.push(...(word.examples_en || []).slice(0, 2));
  return parts.join('. ').replace(/\.\./g, '.');
}

let studyAudio = null;

function playStudyCard(word) {
  if (studyAudio) { studyAudio.pause(); studyAudio = null; }
  studyAudio = play(studyNarration(word), 'us');
}

function renderStudyCard() {
  const word = study.words[study.index];
  $('#study-progress').style.width = `${(study.index / study.total) * 100}%`;
  $('#study-counter').textContent = `Card ${study.index + 1} of ${study.total}`;
  $('#study-score').innerHTML = scoreCell(word.score);
  $('#study-card').innerHTML = wordCard(word);
  $('#study-feedback').className = 'small muted';
  $('#study-feedback').textContent = '';
  $('#study-back').classList.toggle('hidden', study.index === 0);
  const field = $('#study-typed');
  field.value = '';
  field.focus();
  if ($('#study-autoplay').checked) playStudyCard(word);
}

$('#study-replay').onclick = () => playStudyCard(study.words[study.index]);

$('#study-back').onclick = () => {
  if (study.index === 0) return;
  study.index -= 1;
  const word = study.words[study.index];
  // Stepping back un-skips the card you just skipped.
  study.skipped = study.skipped.filter((w) => w.id !== word.id);
  renderStudyCard();
};

function advanceStudy() {
  study.index += 1;
  if (study.index < study.total) renderStudyCard();
  else showStudySummary();
}

$('#study-typed').onkeydown = (event) => { if (event.key === 'Enter') $('#study-done').click(); };

$('#study-done').onclick = async () => {
  const word = study.words[study.index];
  const typed = $('#study-typed').value;
  if (!typed.trim()) { toast('Retype the word to confirm.', 'err'); return; }

  const button = $('#study-done');
  button.disabled = true;
  try {
    const result = await api('/api/study/learned', {
      method: 'POST', body: JSON.stringify({ word_id: word.id, typed }),
    });
    if (!result.matched) {
      $('#study-feedback').className = 'small tone-bad';
      $('#study-feedback').textContent = `Not a match — the word is “${word.word}”.`;
      $('#study-typed').select();
      return;
    }
    study.learned.push(result);
    WORDS.set(word.id, { ...word, score: result.new_score });
    advanceStudy();
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
  }
};

$('#study-skip').onclick = () => {
  const word = study.words[study.index];
  if (!study.skipped.some((w) => w.id === word.id)) study.skipped.push(word);
  advanceStudy();
};

$('#study-end').onclick = () => {
  if (studyAudio) { studyAudio.pause(); studyAudio = null; }
  if (study.learned.length || study.skipped.length) { showStudySummary(); return; }
  $('#study-play').classList.add('hidden');
  $('#study-setup').classList.remove('hidden');
};

function showStudySummary() {
  $('#study-play').classList.add('hidden');
  $('#study-summary').classList.remove('hidden');
  $('#study-summary').innerHTML = `
    <h2>${study.index < study.total ? `Ended after ${study.index} of ${study.total} cards` : 'Session complete'}</h2>
    <div class="stat-grid">
      <div class="stat"><span class="n">${study.learned.length}</span><span class="k">Studied</span></div>
      <div class="stat"><span class="n">${study.skipped.length}</span><span class="k">Skipped</span></div>
      <div class="stat"><span class="n">${study.total}</span><span class="k">Cards</span></div>
      <div class="stat"><span class="n">+${study.learned.reduce((sum, r) => sum + r.delta, 0)}</span><span class="k">Points gained</span></div>
    </div>
    ${study.learned.length ? `<div class="table-wrap"><table>
      <thead><tr><th>Word</th><th>Score</th></tr></thead>
      <tbody>${study.learned.map((r) => `<tr><td><b>${esc(r.word)}</b> ${speaker(r.word)}</td>
        <td>${r.old_score} → ${r.new_score}</td></tr>`).join('')}</tbody></table></div>` : ''}
    <div class="row wrap">
      ${study.skipped.length ? `<button class="btn primary" id="study-review-skipped">
        Review the ${study.skipped.length} you skipped</button>` : ''}
      <button class="btn ghost" id="study-again">New session</button>
      <button class="btn ghost" id="study-to-quiz">Go to quiz</button>
    </div>`;
  if (study.skipped.length) {
    $('#study-review-skipped').onclick = () => {
      study = { words: study.skipped, total: study.skipped.length, index: 0, learned: [], skipped: [] };
      $('#study-summary').classList.add('hidden');
      $('#study-play').classList.remove('hidden');
      renderStudyCard();
    };
  }
  $('#study-again').onclick = () => {
    $('#study-summary').classList.add('hidden');
    $('#study-setup').classList.remove('hidden');
  };
  $('#study-to-quiz').onclick = () => goto('quiz');
  refreshStats();
}

/* ============================== QUIZ ============================== */
const TYPE_LABEL = {
  mc_definition: 'Pick the meaning',
  fill_blank: 'Fill the blank',
  translate: 'Translate',
  mc_synonym: 'Pick the synonym',
  reverse_lookup: 'Vietnamese → English',
  listening: 'Listening',
  spelling: 'Spelling',
};
const AUDIO_IS_QUESTION = new Set(['listening', 'spelling']);

let quiz = null;

function bindSizeChooser(prefix, hints) {
  $$(`#${prefix}-mode .seg-item`).forEach((item) => {
    item.onclick = () => {
      $$(`#${prefix}-mode .seg-item`).forEach((other) => other.classList.toggle('is-active', other === item));
      const byCount = item.dataset.mode === 'count';
      $(`#${prefix}-value`).value = byCount ? 20 : 10;
      $(`#${prefix}-hint`).textContent = byCount ? hints.count : hints.percent;
    };
  });
}
bindSizeChooser('quiz', { count: 'Minimum 20 words.',
  percent: 'Percent of the words in play, minimum 10% (25% of 80 words = 20 questions).' });
bindSizeChooser('study', { count: 'Suggested: 20 words. Lower is fine.',
  percent: 'Percent of the words in play (25% of 80 words = 20 cards).' });

// A picked list is usually not all due: picking it means "quiz these", so stop filtering by due.
$('#quiz-starred').onchange = (event) => { if (event.target.checked) $('#quiz-due').checked = false; };

$('#quiz-start').onclick = async () => {
  try {
    const data = await api('/api/quiz/start', {
      method: 'POST',
      body: JSON.stringify({
        mode: $('#quiz-mode .is-active').dataset.mode,
        value: Number($('#quiz-value').value),
        due: $('#quiz-due').checked,
        starred: $('#quiz-starred').checked,
      }),
    });
    if (data.notice) toast(data.notice);
    quiz = { ...data, index: 0, log: [] };
    $('#quiz-setup').classList.add('hidden');
    $('#quiz-summary').classList.add('hidden');
    $('#quiz-play').classList.remove('hidden');
    renderQuestion();
  } catch (err) { toast(err.message, 'err'); }
};

document.addEventListener('lexis:audio-used', () => {
  if (quiz && quiz.current && !AUDIO_IS_QUESTION.has(quiz.current.type)) quiz.hintUsed = true;
});

function renderQuestion() {
  const question = quiz.questions[quiz.index];
  quiz.current = question;
  quiz.hintUsed = false;
  quiz.picked = null;
  quiz.answered = false;
  quiz.startedAt = Date.now();

  $('#quiz-progress').style.width = `${(quiz.index / quiz.total) * 100}%`;
  $('#quiz-counter').textContent = `Question ${quiz.index + 1} of ${quiz.total}`;
  $('#quiz-type').textContent = TYPE_LABEL[question.type];
  $('#quiz-prompt').textContent = question.prompt;
  $('#quiz-hint-text').textContent = question.hint_text || '';
  $('#quiz-feedback').innerHTML = '';
  $('#quiz-submit').disabled = false;
  $('#quiz-skip').disabled = false;

  const isQuestionAudio = AUDIO_IS_QUESTION.has(question.type);
  $('#quiz-audio').innerHTML = `${speaker(question.audio_text)}
    <span class="muted small">${isQuestionAudio ? 'Replay' : 'Play as a hint — counts as a hint'}</span>`;

  if (question.input === 'choice') {
    $('#quiz-answer-area').innerHTML = `<div class="choices">${question.options
      .map((option) => `<button class="choice" data-choice="${esc(option)}">${esc(option)}</button>`)
      .join('')}</div>`;
    $$('#quiz-answer-area .choice').forEach((button) => {
      button.onclick = () => {
        quiz.picked = button.dataset.choice;
        $$('#quiz-answer-area .choice').forEach((b) => b.classList.toggle('picked', b === button));
      };
    });
  } else {
    $('#quiz-answer-area').innerHTML = question.input === 'long'
      ? `<textarea id="quiz-text" rows="3" placeholder="Write the English sentence…"
           autocomplete="off" spellcheck="false"></textarea>`
      : `<div class="row"><input type="text" id="quiz-text"
           placeholder="Type your answer…" autocomplete="off" spellcheck="false" /></div>`;
    const field = $('#quiz-text');
    field.focus();
    field.onkeydown = (e) => {
      if (e.key !== 'Enter' || e.shiftKey) return;
      e.preventDefault();
      (quiz.answered ? $('#quiz-recheck') : $('#quiz-submit'))?.click();
    };
  }

  if (isQuestionAudio) play(question.audio_text, 'us');
}

async function submitAnswer(skipped = false) {
  const question = quiz.current;
  const answer = skipped ? '' : (quiz.picked ?? ($('#quiz-text')?.value || ''));
  if (!skipped && !answer.trim()) { toast('Pick or type an answer.', 'err'); return; }
  const retry = quiz.answered;  // a corrected translation: re-marked, not re-scored

  $('#quiz-submit').disabled = true;
  $('#quiz-skip').disabled = true;
  if (!retry) $('#quiz-submit').textContent = 'Checking…';
  const recheck = $('#quiz-recheck');
  if (recheck) { recheck.disabled = true; recheck.textContent = 'Checking…'; }
  try {
    const result = await api('/api/quiz/answer', {
      method: 'POST',
      body: JSON.stringify({
        word_id: question.word_id,
        type: question.type,
        answer,
        sentence: question.type === 'translate' ? question.hint_text : undefined,
        retry,
        example_index: question.example_index,
        hint_used: quiz.hintUsed || skipped,
        elapsed_ms: Date.now() - quiz.startedAt,
      }),
    });
    if (retry) { paintFix(result); return; }
    quiz.answered = true;
    quiz.log.push(result);
    showFeedback(result);
  } catch (err) {
    toast(err.message, 'err');
    if (recheck) { recheck.disabled = false; recheck.textContent = 'Check again'; }
    if (!retry) { $('#quiz-submit').disabled = false; $('#quiz-skip').disabled = false; }
  } finally {
    $('#quiz-submit').textContent = 'Answer';
  }
}

/* Translation marking: what is wrong, never the corrected sentence. */
const cleanSentence = (r) => r.word_ok && !(r.mistakes || []).length;

function paintFix(result) {
  const lines = [
    ...(result.word_ok ? [] : [`<li><b>${esc(result.expected)}</b> — ${esc(result.word_hint)}</li>`]),
    ...(result.mistakes || []).map((m) => `<li><b>“${esc(m.quote)}”</b> — ${esc(m.hint)}</li>`),
  ];
  const note = result.checked_by_ai === false
    ? '<div class="small muted">Gemini đang không chấm được — chỉ kiểm tra bạn có dùng từ này.</div>' : '';
  const done = cleanSentence(result);
  $('#quiz-fix').innerHTML = (done
    ? '<div class="fix"><b>Câu của bạn đã đúng.</b></div>'
    : `<div class="fix"><b>Sửa lại câu ở trên rồi bấm “Check again”:</b><ul>${lines.join('')}</ul></div>`) + note;
  const recheck = $('#quiz-recheck');
  recheck.classList.toggle('hidden', done);
  recheck.disabled = false;
  recheck.textContent = 'Check again';
  $('#quiz-next').textContent = done ? (quiz.index + 1 < quiz.total ? 'Next' : 'See summary') : 'Skip fixing';
  (done ? $('#quiz-next') : $('#quiz-text')).focus();
}

$('#quiz-submit').onclick = () => submitAnswer(false);
$('#quiz-skip').onclick = () => submitAnswer(true);

function showFeedback(result) {
  const sign = result.delta > 0 ? '+' : '';
  $('#quiz-feedback').innerHTML = `
    <div class="feedback ${result.correct ? 'ok' : 'no'}">
      <div><b>${result.correct ? 'Correct' : 'Not quite'}</b> — ${esc(result.message)}</div>
      <div class="small">Answer: <b>${esc(result.expected)}</b> ${speaker(result.word)}
        ${result.vn_definition ? `· ${esc(result.vn_definition)}` : ''}</div>
      <div class="small delta">Score ${result.old_score} → ${result.new_score} (${sign}${result.delta})
        · next review ${result.next_review_days === 1 ? 'tomorrow' : `in ${result.next_review_days} days`}</div>
      <div id="quiz-fix"></div>
      <div class="row">
        <button class="btn hidden" id="quiz-recheck">Check again</button>
        <button class="btn primary" id="quiz-next">
        ${quiz.index + 1 < quiz.total ? 'Next' : 'See summary'}</button></div>
    </div>`;
  $('#quiz-submit').disabled = true;
  $('#quiz-skip').disabled = true;
  $('#quiz-next').focus();
  $('#quiz-recheck').onclick = () => submitAnswer(false);
  if (quiz.current.type === 'translate' && $('#quiz-text').value.trim()) paintFix(result);
  $('#quiz-next').onclick = () => {
    quiz.index += 1;
    if (quiz.index < quiz.total) renderQuestion();
    else showSummary();
  };
}

/* Ending early keeps every answer already given: each one was saved when it was marked. */
$('#quiz-end').onclick = () => {
  if (quiz.log.length) { showSummary(); return; }
  $('#quiz-play').classList.add('hidden');
  $('#quiz-setup').classList.remove('hidden');
};

function showSummary() {
  const answered = quiz.log.length;
  const correct = quiz.log.filter((r) => r.correct).length;
  const weak = quiz.log.filter((r) => r.new_score < 30);
  $('#quiz-play').classList.add('hidden');
  $('#quiz-summary').classList.remove('hidden');
  $('#quiz-summary').innerHTML = `
    <h2>${answered < quiz.total ? `Ended after ${answered} of ${quiz.total} questions` : 'Session summary'}</h2>
    <div class="stat-grid">
      <div class="stat"><span class="n">${correct}/${answered}</span><span class="k">Correct</span></div>
      <div class="stat"><span class="n">${Math.round((correct / answered) * 100)}%</span><span class="k">Accuracy</span></div>
      <div class="stat"><span class="n">${quiz.log.length - correct}</span><span class="k">Missed</span></div>
      <div class="stat"><span class="n">${weak.length}</span><span class="k">Review soon</span></div>
    </div>
    <div class="table-wrap"><table><thead><tr><th>Word</th><th>Result</th><th>Score</th></tr></thead>
      <tbody>${quiz.log.map((r) => `<tr>
        <td><b>${esc(r.word)}</b> ${speaker(r.word)}</td>
        <td class="${r.correct ? 'tone-ok' : 'tone-bad'}"><b>${r.correct ? 'correct' : 'missed'}</b></td>
        <td>${r.old_score} → ${r.new_score}</td></tr>`).join('')}</tbody></table></div>
    ${weak.length ? `<p style="margin-top:14px"><b>Review soon:</b> ${weak.map((r) => esc(r.word)).join(', ')}</p>` : ''}
    <div class="row">
      <button class="btn primary" id="quiz-again">New session</button>
      <button class="btn ghost" id="quiz-to-db">Open words</button>
    </div>`;
  $('#quiz-again').onclick = () => {
    $('#quiz-summary').classList.add('hidden');
    $('#quiz-setup').classList.remove('hidden');
  };
  $('#quiz-to-db').onclick = () => goto('db');
  refreshStats();
}

/* ============================== WORDS ============================== */
let dbSort = { key: 'date_added', order: 'desc' };

function scoreCell(score) {
  const bucket = score < 30 ? 'low' : score <= 70 ? 'mid' : 'high';
  return `<div class="score-cell"><span class="bar ${bucket}"><span style="width:${score}%"></span></span><b>${score}</b></div>`;
}

const fmtDate = (iso) => (iso ? new Date(iso).toLocaleDateString('en-GB') : '—');

/* When the word is next due: "now" for anything never quizzed or overdue. */
function fmtDue(iso) {
  const days = iso ? Math.ceil((new Date(iso) - Date.now()) / 86400000) : 0;
  if (days <= 0) return '<span class="due-now">now</span>';
  return days === 1 ? 'tomorrow' : `in ${days} d`;
}

const actButton = (icon, title, attrs, extra = '') =>
  `<button class="icon-act${extra}" title="${esc(title)}" aria-label="${esc(title)}" ${attrs}>${ICON[icon]}</button>`;

/* ------------------------------ the picked study list ------------------------------ */
/* Study normally chooses for the learner, weakest-first across the whole
   collection. Starring a word is the learner saying "these, next" - an exam
   list, the words they met at work this morning - and the Study screen offers
   to run on exactly that set instead. */
let dbPickedOnly = false;

const starButton = (word) => `<button class="star${word.starred ? ' on' : ''}"
  data-star="${word.id}" aria-pressed="${Boolean(word.starred)}"
  title="${word.starred ? 'Remove from the study list' : 'Add to the study list'}"
  >${word.starred ? '★' : '☆'}</button>`;

/* Called from refreshStats, so the count on the Study screen and the one on
   the Words screen can never disagree: both are drawn from the same reply. */
function paintPicked(count) {
  ['study', 'quiz'].forEach((screen) => {
    const box = $(`#${screen}-starred`);
    $(`#${screen}-starred-count`).textContent = count;
    box.disabled = count === 0;
    if (!count) box.checked = false;
  });
  $('#db-picked-bar').classList.toggle('hidden', count === 0);
  $('#db-picked-count').textContent = `${count} word${count === 1 ? '' : 's'} picked for study`;
}

$('#db-picked-only').onclick = (event) => {
  dbPickedOnly = !dbPickedOnly;
  event.currentTarget.classList.toggle('is-active', dbPickedOnly);
  event.currentTarget.setAttribute('aria-pressed', String(dbPickedOnly));
  loadDatabase();
};

$('#db-picked-study').onclick = () => {
  $('#study-starred').checked = true;
  goto('study');
  $('#study-start').click();
};

$('#db-picked-clear').onclick = async () => {
  if (!confirm('Empty the picked study list? The words themselves stay in the collection.')) return;
  try {
    const { cleared } = await api('/api/words/star/clear', { method: 'POST' });
    toast(`Removed ${cleared} word${cleared === 1 ? '' : 's'} from the study list.`);
    loadDatabase();
  } catch (err) { toast(err.message, 'err'); }
};

async function loadDatabase() {
  refreshStats();
  const q = $('#db-search').value.trim();
  let rows = [];
  try {
    rows = await api(`/api/words?q=${encodeURIComponent(q)}&sort=${dbSort.key}&order=${dbSort.order}`);
  } catch (err) { toast(err.message, 'err'); return; }

  rows.forEach((w) => WORDS.set(w.id, w));
  if (dbPickedOnly) rows = rows.filter((w) => w.starred);

  $('#db-body').innerHTML = rows.length ? rows.map((w) => `
    <tr>
      <td>${starButton(w)}</td>
      <td><button class="link" data-detail="${w.id}">${esc(w.word)}</button> ${speaker(w.word)}
        ${w.vn_word ? `<div class="muted small">${esc(w.vn_word)}</div>` : ''}</td>
      <td class="muted">${esc(w.part_of_speech) || '—'}</td>
      <td>${scoreCell(w.score)}</td>
      <td>${w.times_seen} <span class="muted small">(${w.times_correct} ok)</span></td>
      <td class="muted">${fmtDue(w.due_at)}</td>
      <td class="muted">${fmtDate(w.date_added)}</td>
      <td><div class="acts">
        ${actButton('example', 'New example', `data-new-example="${w.id}"`)}
        ${actButton('edit', 'Edit', `data-edit="${w.id}"`)}
        ${OTHER_PROFILES.map((name) => actButton('send', `Send to ${name}`,
          `data-send="${w.id}" data-to="${esc(name)}" data-word="${esc(w.word)}"`)).join('')}
        ${actButton('reset', 'Reset score to 0', `data-reset="${w.id}" data-word="${esc(w.word)}"`)}
        ${actButton('remove', 'Delete', `data-remove="${w.id}" data-word="${esc(w.word)}"`, ' danger')}
      </div></td>
    </tr>`).join('') : `<tr><td colspan="8" class="muted">${
      dbPickedOnly ? 'No words picked yet — clear the filter and star the ones you want.'
                   : 'No words match.'}</td></tr>`;
}

$('#db-search').oninput = () => { clearTimeout(window._dbTimer); window._dbTimer = setTimeout(loadDatabase, 250); };
$('#db-add-jump').onclick = () => goto('add');
$$('#db-table th[data-sort]').forEach((th) => {
  th.onclick = () => {
    const key = th.dataset.sort;
    dbSort = { key, order: dbSort.key === key && dbSort.order === 'asc' ? 'desc' : 'asc' };
    loadDatabase();
  };
});

document.addEventListener('click', async (event) => {
  const remove = event.target.closest('[data-remove]');
  const detail = event.target.closest('[data-detail]');
  const reset = event.target.closest('[data-reset]');
  const star = event.target.closest('[data-star]');
  const send = event.target.closest('[data-send]');

  if (send) {
    try {
      const { status, to } = await api(`/api/words/${send.dataset.send}/send`, {
        method: 'POST', body: JSON.stringify({ to: send.dataset.to }),
      });
      toast(status === 'sent' ? `“${send.dataset.word}” sent to ${to}.`
                              : `${to} already has “${send.dataset.word}”.`);
    } catch (err) { toast(err.message, 'err'); }
    return;
  }

  if (star) {
    const id = Number(star.dataset.star);
    const word = WORDS.get(id);
    if (!word) return;
    const starred = !word.starred;
    word.starred = starred;
    if (dbPickedOnly && !starred) star.closest('tr').remove();
    else star.outerHTML = starButton(word);
    paintPicked(Math.max(0, Number($('#study-starred-count').textContent) + (starred ? 1 : -1)));
    queueWrite(id, () => api(`/api/words/${id}/star`, {
      method: 'POST', body: JSON.stringify({ starred }),
    })).catch((err) => { toast(err.message, 'err'); loadDatabase(); });
    return;
  }

  if (reset) {
    if (!confirm(`Reset the score of “${reset.dataset.word}” to 0?`)) return;
    try {
      await api(`/api/words/${reset.dataset.reset}/reset`, { method: 'POST' });
      toast(`“${reset.dataset.word}” reset to 0.`);
      loadDatabase();
    } catch (err) { toast(err.message, 'err'); }
    return;
  }

  if (detail) {
    $('#modal-body').innerHTML = wordCard(WORDS.get(Number(detail.dataset.detail)));
    $('#modal').classList.remove('hidden');
    return;
  }

  if (remove) {
    if (!confirm(`Delete “${remove.dataset.word}”?`)) return;
    const id = Number(remove.dataset.remove);
    remove.closest('tr').remove();
    WORDS.delete(id);
    queueWrite(id, () => api(`/api/words/${id}`, { method: 'DELETE' }))
      .then(() => { toast(`Deleted “${remove.dataset.word}”.`); refreshStats(); })
      .catch((err) => { toast(err.message, 'err'); loadDatabase(); });
  }
});

/* Star and Delete repaint at once and write in the background: each write
   crosses the network to the database, and waiting for it made every click
   lag. Writes for one word run in order, so a quick star-unstar-star ends
   as the screen shows. */
const pendingWrites = new Map();
function queueWrite(id, request) {
  const next = (pendingWrites.get(id) || Promise.resolve()).catch(() => {}).then(request);
  pendingWrites.set(id, next);
  const done = () => { if (pendingWrites.get(id) === next) pendingWrites.delete(id); };
  next.then(done, done);
  return next;
}

/* ============================== WRITE ============================== */
let writing = null;

const countWords = (text) => text.trim().split(/\s+/).filter(Boolean).length;

function updateWriteCounter() {
  if (!writing) return;
  const written = countWords($('#write-text').value);
  const [low, high] = writing.range;
  const ok = written >= low && written <= high;
  const counter = $('#write-counter');
  counter.textContent = `${written} / ${writing.word_limit} words (${low}–${high} allowed)`;
  counter.className = written === 0 ? 'small muted' : `small ${ok ? 'tone-ok' : 'tone-bad'}`;
}

$('#write-text').oninput = updateWriteCounter;

$('#write-start').onclick = async () => {
  const button = $('#write-start');
  button.disabled = true;
  $('#write-start-note').textContent = 'Writing your exercise — this takes a minute…';
  try {
    const data = await api('/api/writing/start', {
      method: 'POST', body: JSON.stringify({ length: Number($('#write-length').value) }),
    });
    if (data.notice) toast(data.notice);
    writing = { ...data, range: [Math.round(data.word_limit * 0.9), Math.round(data.word_limit * 1.1)] };
    renderExercise();
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
    $('#write-start-note').textContent = 'Takes up to a minute or two.';
  }
};

function renderExercise() {
  $('#write-setup').classList.add('hidden');
  $('#write-play').classList.remove('hidden');
  $('#write-result').innerHTML = '';
  $('#write-confirm').classList.add('hidden');
  $('#write-grade').classList.remove('hidden');
  $('#write-text').value = '';

  $('#write-paragraph').textContent = writing.vn_paragraph;
  $('#write-limit').textContent = `Target: ${writing.word_limit} words`;

  const kindLabel = { affirmative: 'affirmative', negative: 'negative', question: 'question', passive: 'passive' };
  $('#write-kinds').innerHTML = Object.keys(writing.sentence_kinds || {})
    .map((kind) => `<span class="tag">${esc(kindLabel[kind] || kind)}</span>`).join('');

  // Required words carry no gloss: recalling the meaning is the exercise.
  const targets = writing.target_words || [];
  $('#write-target-list').previousElementSibling.textContent = `Required words (${targets.length})`;
  $('#write-target-list').innerHTML = targets
    .map((target) => `<span class="tag">${esc(target.word)}</span>`).join('');

  $('#write-new-words').innerHTML = (writing.new_words || []).map((item, index) => `
    <div class="new-word is-hidden" data-reveal="${index}">
      <div class="row between">
        <b>${esc(item.word)}</b>
        <span class="row" style="margin:0;gap:6px">
          ${speaker(item.word)}
          <button class="btn tiny ghost" data-add-word="${esc(item.word)}">+ Add</button>
        </span>
      </div>
      <div class="reveal">
        ${item.part_of_speech ? `<span class="badge">${esc(item.part_of_speech)}</span>` : ''}
        <div class="def-vn">${esc(item.vn_meaning || '')}</div>
        <div class="def-en">${esc(item.en_definition || '')}</div>
      </div>
      <div class="reveal-hint muted small">click to reveal</div>
    </div>`).join('');

  updateWriteCounter();
  $('#write-text').focus();
}

/* Reveal a new word's meaning, and let it join the collection. */
document.addEventListener('click', async (event) => {
  const add = event.target.closest('[data-add-word]');
  if (add) {
    event.stopPropagation();
    add.disabled = true;
    add.textContent = '…';
    try {
      const result = await api('/api/words/quick-add', {
        method: 'POST', body: JSON.stringify({ word: add.dataset.addWord }),
      });
      add.textContent = result.status === 'duplicate' ? 'saved' : '✓ added';
      toast(result.status === 'duplicate'
        ? `“${result.word.word}” is already saved.`
        : `Added “${result.word.word}”.`);
      refreshStats();
    } catch (err) {
      toast(err.message, 'err');
      add.disabled = false;
      add.textContent = '+ Add';
    }
    return;
  }

  const card = event.target.closest('[data-reveal]');
  if (card && !event.target.closest('.speak')) card.classList.toggle('is-hidden');
});

function errorList(errors) {
  const kindLabel = { grammar: 'grammar', spelling: 'spelling', other: 'wording',
    wordchoice: 'wrong word', usage: 'unnatural English', meaning: 'meaning changed' };
  return errors.map((error) => `
    <div class="err-item err-${error.kind}">
      <div class="row between" style="margin:0;gap:12px;align-items:flex-start">
        <div>
          <div><span class="badge alt">${kindLabel[error.kind] || error.kind}</span>
            <b>${esc(error.fragment) || '<i class="muted">(spacing)</i>'}</b>
            ${error.suggestions.length ? `→ ${error.suggestions.map(esc).join(' / ')}` : ''}</div>
          <div class="muted small">${esc(error.message)}</div>
          <div class="muted small ctx">…${esc(error.context)}…</div>
        </div>
        <button class="btn tiny ghost" data-dismiss="${esc(error.id)}"
          title="Reject this finding and give the points back">Dismiss</button>
      </div>
    </div>`).join('');
}

/* Rejecting a finding re-marks the essay without it. */
document.addEventListener('click', async (event) => {
  const button = event.target.closest('[data-dismiss]');
  if (!button || !writing) return;
  button.disabled = true;
  button.textContent = '…';
  try {
    const result = await api(`/api/writing/${writing.id}/dismiss`, {
      method: 'POST', body: JSON.stringify({ id: button.dataset.dismiss }),
    });
    renderResult(result);
    toast(`Finding dismissed — score is now ${result.recorded_score}.`);
  } catch (err) {
    toast(err.message, 'err');
    button.disabled = false;
    button.textContent = 'Dismiss';
  }
});

$('#write-grade').onclick = async () => {
  const text = $('#write-text').value.trim();
  if (!text) { toast('Nothing written yet.', 'err'); return; }

  const button = $('#write-grade');
  button.disabled = true;
  button.textContent = 'Marking…';
  try {
    const result = await api(`/api/writing/${writing.id}/grade`, {
      method: 'POST', body: JSON.stringify({ text }),
    });
    renderResult(result);
    $('#write-grade').classList.add('hidden');
    $('#write-confirm').classList.remove('hidden');
    if (result.misspelled_targets.length) {
      toast(`${result.misspelled_targets.length} required word(s) misspelled — their score is now 0.`, 'err');
    }
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
    button.textContent = 'Submit';
  }
};

function renderResult(result) {
  const grade = result.recorded_score ?? result.score;
  const tone = grade >= 80 ? 'high' : grade >= 50 ? 'mid' : 'low';

  $('#write-result').innerHTML = `
    <div class="panel">
      <div class="score-row">
        <div class="score-big tone-${tone}">${grade}<span>/100</span></div>
        <div class="muted small">Recorded from your first submission. Fixing the mistakes is what
          lets the score be saved, not a way to raise it.</div>
      </div>
      ${result.deductions.length ? `<div class="table-wrap"><table>
        <thead><tr><th>Deduction</th><th>Points</th></tr></thead>
        <tbody>${result.deductions.map((d) => `<tr><td>${esc(d.reason)}</td>
          <td class="tone-bad">−${d.points}</td></tr>`).join('')}</tbody></table></div>`
        : '<p class="tone-ok">No mistakes — full marks.</p>'}
      <p class="muted small" style="margin-top:14px">Length ${result.word_count}/${result.word_limit}
        (${result.allowed_range[0]}–${result.allowed_range[1]} allowed).</p>
    </div>

    ${result.misspelled_targets.length ? `<div class="panel">
      <span class="label">Required words misspelled — score reset to 0</span>
      <div class="tag-row">${result.misspelled_targets.map((t) => `
        <span class="tag tone-bad">“${esc(t.typed)}” → <b>${esc(t.word)}</b>
          <button class="btn tiny ghost" data-dismiss="${esc(t.id)}">Dismiss</button></span>`).join('')}</div>
    </div>` : ''}

    ${result.unused_targets.length ? `<div class="panel">
      <span class="label">Required words not used</span>
      <div class="tag-row">${result.unused_targets.map((t) => `
        <span class="tag">${esc(t.word)}</span>`).join('')}</div>
    </div>` : ''}

    ${result.errors.length ? `<div class="panel">
      <span class="label">${result.errors.length} mistake(s) to fix yourself</span>
      <p class="muted small">Fix them in your text, or press Dismiss on anything you think is
        wrong — a dismissed finding gives its points back and stops blocking the save.</p>
      ${errorList(result.errors)}
    </div>` : ''}

    ${result.clean ? '<div class="panel tone-ok">Nothing left blocking the save.</div>' : ''}`;
}

$('#write-confirm').onclick = async () => {
  const button = $('#write-confirm');
  button.disabled = true;
  button.textContent = 'Checking…';
  try {
    const result = await api(`/api/writing/${writing.id}/confirm`, {
      method: 'POST', body: JSON.stringify({ text: $('#write-text').value.trim() }),
    });
    if (!result.saved) {
      toast('Still some mistakes — score not saved yet.', 'err');
      $('#write-result').insertAdjacentHTML('beforeend', `<div class="panel">
        <span class="label">${result.remaining.length} left to fix</span>
        ${errorList(result.remaining)}</div>`);
      return;
    }
    toast(`Saved ${result.session.score}/100.`);
    writing = null;
    $('#write-play').classList.add('hidden');
    $('#write-setup').classList.remove('hidden');
    loadWritingHistory();
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
    button.textContent = 'Save score';
  }
};

$('#write-abandon').onclick = () => {
  if (!confirm('Discard this exercise?')) return;
  writing = null;
  $('#write-play').classList.add('hidden');
  $('#write-setup').classList.remove('hidden');
};

async function loadWritingHistory() {
  let data;
  try { data = await api('/api/writing/history'); } catch { return; }

  if (!data.count) {
    $('#write-history').innerHTML = `<h2>History</h2>
      <p class="muted">No saved attempts yet.</p>`;
    return;
  }

  const arrow = (delta) => delta === null ? '<span class="muted">first</span>'
    : delta > 0 ? `<span class="tone-ok">▲ +${delta}</span>`
    : delta < 0 ? `<span class="tone-bad">▼ ${delta}</span>`
    : '<span class="muted">—</span>';

  $('#write-history').innerHTML = `
    <h2>History</h2>
    <div class="stat-grid">
      <div class="stat"><span class="n">${data.count}</span><span class="k">Saved</span></div>
      <div class="stat"><span class="n">${data.average}</span><span class="k">Average</span></div>
      <div class="stat"><span class="n">${data.best}</span><span class="k">Best</span></div>
      <div class="stat"><span class="n">${data.history[0].score}</span><span class="k">Latest</span></div>
    </div>
    <div class="table-wrap"><table>
      <thead><tr><th>Date</th><th>Score</th><th>Change</th><th>Mistakes</th><th>Misspelled</th></tr></thead>
      <tbody>${data.history.map((item) => `<tr>
        <td class="muted">${fmtDate(item.corrected_at || item.created_at)}</td>
        <td>${scoreCell(item.score)}</td>
        <td>${arrow(item.delta)}</td>
        <td>${item.error_count}</td>
        <td class="muted">${item.misspelled_targets.map((t) => esc(t.word)).join(', ') || '—'}</td>
      </tr>`).join('')}</tbody></table></div>`;
}

/* ============================== PROGRESS ============================== */
/* Score bands wear the same red / amber / green as the score bars in the
   Words table, so one colour means one thing everywhere. The writing trend is
   a single series and wears the accent colour. */
const RAMP = ['var(--bad)', 'var(--warn)', 'var(--good)'];

function bandChart(bands, total) {
  if (!total) return '<p class="muted">Add some words to see the distribution.</p>';
  return `<div class="bands">${bands.map((band, i) => `
    <div class="band-row" title="${band.count} of ${total} words scored ${band.range}">
      <span class="band-name">${esc(band.label)} <span class="muted">${esc(band.range)}</span></span>
      <span class="band-track">
        <span class="band-fill" style="width:${Math.max(band.percent, band.count ? 1.5 : 0)}%;
          background:${RAMP[i]}"></span>
      </span>
      <span class="band-value"><b>${band.count}</b> <span class="muted">${band.percent}%</span></span>
    </div>`).join('')}</div>`;
}

function trendChart(points) {
  if (!points.length) {
    return `<p class="muted">No writing scores yet. Finish one exercise and the curve starts here.</p>`;
  }

  const W = 720, H = 220, PAD = { top: 18, right: 42, bottom: 28, left: 34 };
  const plotW = W - PAD.left - PAD.right;
  const plotH = H - PAD.top - PAD.bottom;
  const x = (i) => PAD.left + (points.length === 1 ? plotW / 2 : (i * plotW) / (points.length - 1));
  const y = (score) => PAD.top + plotH - (score / 100) * plotH;

  const grid = [0, 25, 50, 75, 100].map((value) => `
    <line x1="${PAD.left}" y1="${y(value)}" x2="${W - PAD.right}" y2="${y(value)}" class="grid" />
    <text x="${PAD.left - 8}" y="${y(value) + 4}" class="axis" text-anchor="end">${value}</text>`).join('');

  const path = points.map((p, i) => `${x(i)},${y(p.score)}`).join(' ');
  const best = points.reduce((a, b) => (b.score >= a.score ? b : a));
  const labelled = new Set([0, points.length - 1, points.indexOf(best)]);

  const marks = points.map((p, i) => `
    <circle cx="${x(i)}" cy="${y(p.score)}" r="4.5" class="dot" />
    ${labelled.has(i) ? `<text x="${x(i)}" y="${y(p.score) - 12}" class="point-label"
      text-anchor="${i === points.length - 1 ? 'end' : 'middle'}">${p.score}</text>` : ''}`).join('');

  return `<div class="chart" id="trend-chart">
    <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Writing score by session">
      ${grid}
      ${points.length > 1 ? `<polyline points="${path}" class="trend-line" />` : ''}
      ${marks}
      <line class="crosshair hidden" y1="${PAD.top}" y2="${PAD.top + plotH}" />
    </svg>
    <div class="chart-tip hidden"></div>
  </div>
  <script type="application/json" class="chart-data">${JSON.stringify(
      points.map((p, i) => ({ ...p, cx: x(i), cy: y(p.score) })))}</script>`;
}

function wireTrendHover() {
  const host = $('#trend-chart');
  if (!host) return;
  const data = JSON.parse($('.chart-data').textContent);
  const svg = $('svg', host);
  const tip = $('.chart-tip', host);
  const cross = $('.crosshair', host);

  svg.onmousemove = (event) => {
    const box = svg.getBoundingClientRect();
    const scale = 720 / box.width;
    const localX = (event.clientX - box.left) * scale;
    const nearest = data.reduce((a, b) => (Math.abs(b.cx - localX) < Math.abs(a.cx - localX) ? b : a));

    cross.classList.remove('hidden');
    cross.setAttribute('x1', nearest.cx);
    cross.setAttribute('x2', nearest.cx);
    tip.classList.remove('hidden');
    tip.innerHTML = `<b>${nearest.score}/100</b><br><span class="muted">${fmtDate(nearest.date)}</span>`;
    tip.style.left = `${nearest.cx / scale}px`;
    tip.style.top = `${nearest.cy / scale}px`;
  };
  svg.onmouseleave = () => {
    cross.classList.add('hidden');
    tip.classList.add('hidden');
  };
}

function encouragement(data) {
  const { words, effort, writing: w } = data;
  if (!words.total) return 'Add your first words and the numbers start moving.';
  if (effort.streak_days >= 3) return `${effort.streak_days} days in a row — that streak is doing the work.`;
  if (effort.reviewed_this_week >= 10) return `${effort.reviewed_this_week} words revisited this week. Keep the pace.`;
  if (words.at_least_80.count) return `${words.at_least_80.count} word(s) already strong. Push the next band up.`;
  if (w.count >= 2 && w.latest >= w.average) return 'Your last essay was at or above your average. Momentum.';
  return 'Every review moves a score. Small sessions beat long gaps.';
}

async function loadProgress() {
  let data;
  try { data = await api('/api/dashboard'); }
  catch (err) { toast(err.message, 'err'); return; }

  const { words, effort, writing: w } = data;
  $('#progress-body').innerHTML = `
    <div class="panel hero">
      <div>
        <h2>Progress</h2>
        <p class="muted" style="margin:0">${esc(encouragement(data))}</p>
      </div>
      <div class="hero-streak">
        <span class="n">${effort.streak_days}</span>
        <span class="k">day streak</span>
      </div>
    </div>

    <div class="stat-grid">
      <div class="stat"><span class="n">${words.total}</span><span class="k">Words collected</span></div>
      <div class="stat"><span class="n">${words.average}</span><span class="k">Average word score</span></div>
      <div class="stat"><span class="n">${effort.accuracy}%</span><span class="k">Answer accuracy</span></div>
      <div class="stat"><span class="n">${effort.total_answers}</span><span class="k">Answers given</span></div>
    </div>

    <div class="panel">
      <h2>Where your words stand</h2>
      ${bandChart(words.bands, words.total)}
      <div class="stat-grid" style="margin-top:18px">
        <div class="stat"><span class="n">${words.at_least_50.percent}%</span>
          <span class="k">at 50 or above (${words.at_least_50.count})</span></div>
        <div class="stat"><span class="n">${words.at_least_80.percent}%</span>
          <span class="k">at 80 or above (${words.at_least_80.count})</span></div>
        <div class="stat"><span class="n">${words.perfect.percent}%</span>
          <span class="k">at 100 (${words.perfect.count})</span></div>
        <div class="stat"><span class="n">${words.never_practised}</span>
          <span class="k">never practised</span></div>
      </div>
    </div>

    <div class="panel">
      <h2>Writing score by session</h2>
      ${trendChart(w.timeline)}
      ${w.count ? `<div class="stat-grid" style="margin-top:16px">
        <div class="stat"><span class="n">${w.count}</span><span class="k">Essays saved</span></div>
        <div class="stat"><span class="n">${w.average}</span><span class="k">Average</span></div>
        <div class="stat"><span class="n">${w.best}</span><span class="k">Best</span></div>
        <div class="stat"><span class="n">${w.latest}</span><span class="k">Latest</span></div>
      </div>` : ''}
    </div>

    <div class="panel">
      <h2>Effort this week</h2>
      <div class="stat-grid">
        <div class="stat"><span class="n">${effort.added_this_week}</span><span class="k">Words added</span></div>
        <div class="stat"><span class="n">${effort.reviewed_this_week}</span><span class="k">Words reviewed</span></div>
        <div class="stat"><span class="n">${effort.active_days_this_week}</span><span class="k">Active days</span></div>
        <div class="stat"><span class="n">${effort.streak_days}</span><span class="k">Current streak</span></div>
      </div>
    </div>`;
  wireTrendHover();
}

/* ============================== SYNC ============================== */
const BACKEND_LABEL = {
  local: 'This machine only',
  server: 'Shared server',
  turso: 'Turso (local replica + server)',
};

function ago(iso) {
  if (!iso) return 'never';
  const seconds = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
  return `${Math.floor(seconds / 86400)} d ago`;
}

function renderSync(status) {
  // Two independent truths: can I study right now, and is the server there.
  // An embedded replica can answer yes to the first and no to the second.
  const local = status.local_ok
    ? (status.read_only
        ? ['warn', `Read-only — started while offline, retrying${
            status.auto_sync_seconds ? ` every ${status.auto_sync_seconds}s` : ''}`]
        : ['ok', `Ready${status.latency_ms === null ? '' : ` (${status.latency_ms} ms)`}`])
    : ['bad', 'Cannot read the collection'];

  const remote = !status.syncable
    ? null
    : status.remote_ok === true ? ['ok', 'Reachable']
    : status.remote_ok === false ? ['bad', 'Unreachable']
    : ['warn', 'Not contacted yet'];

  const rows = [
    ['Source', `${esc(BACKEND_LABEL[status.backend] || status.backend)}<br><span class="muted small">${esc(status.target)}</span>`],
    ['This machine', `<span class="sync-dot ${local[0]}"></span>${esc(local[1])}`],
  ];
  if (remote) rows.push(['Server', `<span class="sync-dot ${remote[0]}"></span>${esc(remote[1])}`]);
  if (status.counts) rows.push(['Holding', `${status.counts.words} words · ${status.counts.writing_sessions} writing sessions`]);
  if (status.syncable) rows.push(['Last sync', `${esc(ago(status.last_sync))}${
    status.auto_sync_seconds ? ` <span class="muted small">· automatic every ${status.auto_sync_seconds}s</span>` : ''}`]);
  rows.push(['Last backup', status.last_snapshot
    ? `${esc(ago(status.last_snapshot.at))} <span class="muted small">· ${esc(status.last_snapshot.file)} (${status.snapshot_count} kept)</span>`
    : 'never']);
  if (status.version) rows.push(['Running', `<code>${esc(status.version)}</code>`]);
  if (status.error) rows.push(['Last error', `<span class="muted small">${esc(status.error)}</span>`]);

  $('#sync-body').innerHTML = rows
    .map(([k, v]) => `<div class="sync-row"><span class="k">${esc(k)}</span><span class="v">${v}</span></div>`)
    .join('');

  $('#sync-now').disabled = !status.syncable;
  $('#sync-now').title = status.syncable ? '' : 'This source has nothing to pull.';
}

async function loadSync() {
  try { renderSync(await api('/api/sync/status')); }
  catch (err) { $('#sync-body').innerHTML = `<p class="muted small">${esc(err.message)}</p>`; }
}

async function runSync(body, okMessage) {
  const button = $('#sync-now'), previous = button.textContent;
  button.disabled = true; button.textContent = 'Working…';
  try {
    const result = await api('/api/sync', { method: 'POST', body: JSON.stringify(body) });
    if (result.pull && !result.pull.synced) toast(result.pull.reason, 'err');
    else toast(okMessage);
    renderSync(result.status);
    if (result.pull && result.pull.synced) refreshStats();
  } catch (err) { toast(err.message, 'err'); }
  finally { button.disabled = false; button.textContent = previous; }
}

$('#sync-now').onclick = () => runSync({}, 'Synced and backed up.');
$('#sync-snapshot').onclick = () => runSync({ snapshot_only: true }, 'Backup written.');
$('#sync-refresh').onclick = loadSync;

/* ============================== SETTINGS ============================== */
async function loadSettings() {
  let data;
  try { data = await api('/api/settings'); }
  catch (err) { toast(err.message, 'err'); return; }

  $('#settings-body').innerHTML = data.groups.map((group) => `
    <div class="settings-group">
      <span class="label">${esc(group.title)}</span>
      ${group.items.map((item) => `
        <div class="setting-row">
          <label for="set-${item.key}">${esc(item.label)}</label>
          <input type="number" id="set-${item.key}" data-key="${item.key}" value="${item.value}" />
          <span class="muted small">default ${item.default}</span>
        </div>`).join('')}
    </div>`).join('');
}

$('#settings-save').onclick = async () => {
  const values = {};
  $$('#settings-body input[data-key]').forEach((input) => { values[input.dataset.key] = input.value; });
  try {
    await api('/api/settings', { method: 'PUT', body: JSON.stringify({ values }) });
    toast('Settings saved.');
    loadSettings();
  } catch (err) { toast(err.message, 'err'); }
};

$('#settings-reset').onclick = async () => {
  if (!confirm('Restore all scoring settings to their defaults?')) return;
  try {
    await api('/api/settings/reset', { method: 'POST' });
    toast('Defaults restored.');
    loadSettings();
  } catch (err) { toast(err.message, 'err'); }
};

/* ------------------------------ boot ------------------------------ */
refreshStats();
