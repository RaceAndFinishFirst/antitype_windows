(() => {
  const $ = id => document.getElementById(id), token = document.querySelector('meta[name="local-token"]').content;
  const FIELDS = ['name', 'about', 'style', 'phrases'], panel = $('personal'), eraseLabel = $('memory-clear').textContent;
  const REMAINS = ' Past conversations may still mention it, and the current chat does until you press Clear.';
  let eraseTimer = 0, loaded = false, newestNote = 0, unseen = [];

  function status(text, error) {
    $('personal-status').textContent = text;
    $('personal-status').classList.toggle('error', !!error);
  }

  async function api(route, body) {
    const options = {headers: {'X-Local-Token': token}};
    if (body) Object.assign(options, {method: 'POST', body: JSON.stringify(body), headers: {...options.headers, 'Content-Type': 'application/json'}});
    const response = await fetch(route, options), data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Local request failed.');
    return data;
  }

  // Run a change, then show the result or the reason it failed.
  async function change(task, done) {
    try { await task(); status(done); return true; }
    catch (err) { status(err.message, true); return false; }
  }

  function list(element, items, describe, empty) {
    element.replaceChildren(...items.map(item => {
      const row = document.createElement('li'), text = document.createElement('span'), remove = document.createElement('button');
      text.textContent = describe(item);
      remove.type = 'button'; remove.className = 'quiet'; remove.textContent = 'Remove';
      remove.setAttribute('aria-label', 'Remove: ' + describe(item).slice(0, 80));
      remove.addEventListener('click', () => change(async () => showMemory((await api('/api/memory/forget', {id: item.id})).memory), 'Removed.' + REMAINS));
      row.append(text, remove);
      return row;
    }));
    if (!items.length) {
      const row = document.createElement('li');
      row.className = 'empty'; row.textContent = empty; element.append(row);
    }
  }

  // Hands-free mode can hear anyone, so a note saved by voice is always announced.
  function announce(notes) {
    const ids = notes.map(note => note.id), fresh = notes.filter(note => note.id > newestNote);
    if (loaded) unseen = [...unseen.filter(note => ids.includes(note.id)), ...fresh];
    newestNote = Math.max(newestNote, ...ids);
    $('note-notice').hidden = !unseen.length;
    $('note-notice-text').textContent = 'Saved to memory: ' + unseen.map(note => note.text).join(' / ');
  }

  function showMemory(memory) {
    announce(memory.notes);
    $('memory-enabled').checked = memory.enabled;
    $('memory-notice').textContent = memory.enabled ?
      'Conversation text is saved on this computer; see Personality and memory below.' : 'Saved memory is off; conversation text is not saved.';
    list($('memory-notes'), memory.notes, note => note.text, 'No notes yet.');
    list($('memory-exchanges'), [...memory.exchanges].reverse(), e => `${e.date}\nYou: ${e.user}\nClone: ${e.reply}`, 'Nothing saved yet.');
    $('exchange-count').textContent = `Past conversations (${memory.exchanges.length} saved)`;
  }

  function showPersona(persona) { for (const field of FIELDS) $('persona-' + field).value = persona[field]; }

  // Memory changes during a chat, but refreshing must not overwrite unsaved personality edits.
  async function refresh() {
    try {
      const data = await api('/api/personal');
      showMemory(data.memory);
      if (!loaded) {
        loaded = true; showPersona(data.persona); $('personal-folder').textContent = data.folder;
        for (const field of FIELDS) Object.assign($('persona-' + field), {maxLength: data.limits[field], disabled: false});
        $('persona-samples').maxLength = data.limits.samples; $('note-text').maxLength = data.limits.note;
      }
    } catch (err) { status(err.message, true); }
  }

  $('persona-form').addEventListener('submit', event => {
    event.preventDefault();
    const body = Object.fromEntries(FIELDS.map(field => [field, $('persona-' + field).value]));
    return change(async () => showPersona((await api('/api/persona', body)).persona), 'Personality saved. It applies from the next message.');
  });

  $('persona-draft').addEventListener('click', async () => {
    const button = $('persona-draft');
    button.disabled = true; status('Reading your samples...');
    const ok = await change(async () => {
      $('persona-style').value = (await api('/api/persona/draft', {samples: $('persona-samples').value})).style;
    }, 'Style drafted in "How I talk". Edit it, then save.');
    if (ok) $('persona-samples').value = '';
    button.disabled = false;
  });

  $('memory-enabled').addEventListener('change', async () => {
    const enabled = $('memory-enabled').checked;
    const ok = await change(async () => showMemory((await api('/api/memory/enabled', {enabled})).memory),
      enabled ? 'Memory is on.' : 'Memory is off. Nothing new is saved or used; what was saved stays until you erase it.');
    if (!ok) $('memory-enabled').checked = !enabled;
  });

  $('note-form').addEventListener('submit', event => {
    event.preventDefault();
    return change(async () => { showMemory((await api('/api/memory/add', {text: $('note-text').value})).memory); $('note-text').value = ''; $('note-keep').click(); }, 'Note saved.');
  });

  $('note-keep').addEventListener('click', () => { unseen = []; $('note-notice').hidden = true; });
  $('note-undo').addEventListener('click', () => change(async () => {
    for (const note of [...unseen]) showMemory((await api('/api/memory/forget', {id: note.id})).memory);
  }, 'Removed.' + REMAINS));

  function resetErase() { clearTimeout(eraseTimer); eraseTimer = 0; $('memory-clear').textContent = eraseLabel; }
  $('memory-clear').addEventListener('click', () => {
    if (!eraseTimer) {
      $('memory-clear').textContent = 'Click again to erase all';
      eraseTimer = setTimeout(resetErase, 5000);
      return;
    }
    resetErase();
    return change(async () => showMemory((await api('/api/memory/clear', {})).memory), 'All saved memory erased. The current chat stays in use until you press Clear.');
  });

  panel.addEventListener('toggle', () => { if (panel.open) refresh(); });
  // The timing line changes when a turn ends; its memory is saved just after that.
  let refreshTimer = 0;
  new MutationObserver(() => {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(refresh, 500);
  }).observe($('timing'), {childList: true});
  window.addEventListener('focus', refresh);  // The phone may have added something.
  // Typing before the saved personality arrives would be overwritten.
  for (const field of FIELDS) $('persona-' + field).disabled = true;
  refresh();
})();
