/*
 * Save a Claude Code cloud session as Markdown, from the browser.
 *
 * Open the session at claude.ai/code/session_... in Chrome, paste this whole
 * file into the DevTools console and press Enter. It only reads: it repeats the
 * page's own request for this session's history, with your own sign-in, and
 * builds the file in your browser. Nothing is sent anywhere else.
 *
 * The file has every message, and one line for each tool call.
 */
(async () => {
  const PAGE_SIZE = 100;
  const PAUSE_MS = 250;
  const CURSOR_PARAMS = ['cursor', 'page', 'before_id', 'after_id', 'page_token', 'starting_after', 'ending_before'];

  const sid = (location.pathname.match(/(?:session|cse)_([A-Za-z0-9]+)/) || [])[1];
  if (!sid) {
    alert('Open one of your own sessions first. Its address looks like claude.ai/code/session_...');
    return;
  }
  if (window.__exportChat?.running) {
    alert('The export is already running: see the box at the bottom right.');
    return;
  }

  // ---- The status box -----------------------------------------------------
  document.getElementById('export-chat-box')?.remove();
  const box = document.createElement('div');
  box.id = 'export-chat-box';
  box.style.cssText =
    'position:fixed;right:16px;bottom:16px;z-index:2147483647;width:340px;padding:14px;' +
    'background:#1f1e1d;color:#f5f4ef;border-radius:10px;font:14px/1.45 system-ui;' +
    'box-shadow:0 4px 24px #0008;white-space:pre-wrap;overflow-wrap:anywhere';
  const status = document.createElement('div');
  const buttons = document.createElement('div');
  buttons.style.cssText = 'margin-top:10px;display:flex;gap:8px';
  box.append(status, buttons);
  document.body.append(box);
  const say = (text) => { status.textContent = text; };
  const button = (label, onclick) => {
    const b = document.createElement('button');
    b.textContent = label;
    b.style.cssText = 'padding:5px 10px;border:0;border-radius:6px;background:#d97757;color:#fff;cursor:pointer';
    b.onclick = onclick;
    buttons.append(b);
    return b;
  };
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // Kept on the page, so pasting the script again continues where it stopped.
  let state = window.__exportChat;
  if (!state || state.sid !== sid) {
    state = window.__exportChat = { sid, entries: new Map(), seen: new Set(), next: null, method: null, pages: 0, done: false, log: [] };
  }
  state.running = true;
  state.stop = false;

  // ---- Turning events into text -------------------------------------------
  const unwrap = (e) => {
    for (const type of ['user', 'assistant', 'system']) {
      if (e?.[type] && typeof e[type] === 'object') {
        return { ...e[type], ...(e[type].internal_anthropic_catchall || {}), type, created_at: e.created_at };
      }
    }
    for (const key of ['payload', 'event', 'data']) {
      if (e?.[key] && typeof e[key] === 'object' && !Array.isArray(e[key])) {
        return { created_at: e.created_at, uuid: e.uuid || e.id, ...e[key] };
      }
    }
    return e || {};
  };
  const eventId = (e) => { const r = unwrap(e); return r.uuid || e.uuid || e.id || JSON.stringify(e).slice(0, 500); };
  const eventTime = (e) => { const r = unwrap(e); return r.created_at || r.timestamp || e.timestamp || ''; };

  const short = (text, max = 100) => {
    const line = String(text ?? '').trim().split('\n')[0];
    return line.length > max ? line.slice(0, max) + '…' : line;
  };
  const code = (text) => '`' + short(text).replace(/`/g, "'") + '`';
  const toolLine = (block, meta) => {
    const i = block.input || {};
    const name = block.name || 'Tool';
    const known = {
      // Skip a leading "cd somewhere &&", which says nothing about the action.
      Bash: () => 'Ran ' + code(String(i.command ?? '').trim().replace(/^cd\s+\S+\s*(?:&&|;)\s*/, '')),
      Read: () => 'Read ' + code(i.file_path),
      Write: () => 'Wrote ' + code(i.file_path),
      Edit: () => 'Edited ' + code(i.file_path),
      NotebookEdit: () => 'Edited ' + code(i.notebook_path),
      Grep: () => 'Searched for ' + code(i.pattern),
      Glob: () => 'Looked for files ' + code(i.pattern),
      WebSearch: () => 'Searched the web for ' + code(i.query),
      WebFetch: () => 'Opened ' + code(i.url),
      Skill: () => 'Used skill ' + code(i.skill),
      SendUserFile: () => 'Sent ' + (i.files || []).map((f) => code(String(f).split('/').pop())).join(', '),
      AskUserQuestion: () => 'Asked: ' + (i.questions || []).map((q) => q.question).join(' / '),
    }[name];
    if (i.description && !['AskUserQuestion', 'SendUserFile'].includes(name)) return `${short(i.description)} (${name})`;
    if (known) return known();
    if (meta?.display_name) return [meta.server_display_name, meta.display_name].filter(Boolean).join(': ');
    const mcp = name.match(/^mcp__(.+?)__(.+)$/);
    return mcp ? `${mcp[1].replace(/_/g, ' ')}: ${mcp[2].replace(/_/g, ' ')}` : name;
  };

  const userText = (text) => {
    if (/^\s*<(task-notification|agent-message|local-command-|bash-stdout|bash-stderr)/.test(text)) return '';
    const command = text.match(/<command-name>([\s\S]*?)<\/command-name>/);
    if (command) {
      const args = text.match(/<command-args>([\s\S]*?)<\/command-args>/);
      return `${command[1].trim()} ${args ? args[1].trim() : ''}`.trim();
    }
    return text.replace(/<(system-reminder|ide_opened_file)>[\s\S]*?<\/\1>/g, '').trim();
  };

  // Keep only the finished text, so months of history fit in memory.
  const addEvent = (raw) => {
    const id = eventId(raw);
    if (state.seen.has(id)) return false;
    state.seen.add(id);
    const e = unwrap(raw);
    if (!['user', 'assistant'].includes(e.type) || e.parent_tool_use_id || e.isSidechain) return true;
    let blocks = e.message?.content ?? [];
    if (typeof blocks === 'string') blocks = [{ type: 'text', text: blocks }];
    if (!Array.isArray(blocks)) return true;
    const parts = [];
    for (const b of blocks) {
      if (b.type === 'text' && e.type === 'assistant') {
        if (b.text?.trim()) parts.push({ text: b.text.trim() });
      } else if (b.type === 'text') {
        if (e.isCompactSummary || b.text?.startsWith('This session is being continued from a previous conversation')) {
          parts.push({ text: '*Context compacted here*', note: true });
        } else if (!e.isSynthetic && !e.isMeta) {
          const text = userText(b.text || '');
          if (text) parts.push({ text });
        }
      } else if (b.type === 'image' || b.type === 'document') {
        parts.push({ text: `*[${b.type}]*` });
      } else if (b.type === 'tool_use') {
        parts.push({ text: '▸ ' + toolLine(b, (e.tool_use_meta || []).find((m) => m.id === b.id)), tool: true });
      } else if (b.type === 'tool_result') {
        // Answers to Claude's questions are the user's own words.
        const answers = (e.tool_use_result || e.toolUseResult)?.answers;
        if (answers && typeof answers === 'object') {
          for (const [q, a] of Object.entries(answers)) parts.push({ text: `**${q}**\n${a}` });
        }
      }
    }
    if (parts.length) state.entries.set(id, { who: e.type, time: eventTime(raw), order: state.entries.size, parts });
    return true;
  };

  const stamp = (iso) => {
    const d = new Date(iso);
    if (isNaN(d)) return '';
    const p = Object.fromEntries(new Intl.DateTimeFormat('en-GB', {
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZoneName: 'short',
    }).formatToParts(d).map((x) => [x.type, x.value]));
    return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute} ${p.timeZoneName}`;
  };
  const title = () => document.title.replace(/\s*[|–—-]\s*Claude( Code)?\s*$/, '').trim() || 'Claude Code session';

  const markdown = () => {
    const list = [...state.entries.values()].sort((a, b) =>
      (Date.parse(a.time) || 0) - (Date.parse(b.time) || 0) || a.order - b.order);
    const out = [`# ${title()}`, `**Session:** \`session_${sid}\`  \n**From:** ${stamp(list[0]?.time)}  \n**To:** ${stamp(list.at(-1)?.time)}  `];
    if (!state.done) out.push('> **Incomplete:** the export was stopped before it reached the beginning or end of the conversation.');
    out.push('---');
    let speaker = null;
    let inTools = false;
    for (const { who, time, parts } of list) {
      parts.forEach((part, n) => {
        if (part.note) {
          out.push('---\n\n' + part.text);
          speaker = null;
          inTools = false;
          return;
        }
        if (who !== speaker || (who === 'user' && n === 0)) {
          const at = stamp(time);
          out.push(`## ${who === 'user' ? 'User' : 'Claude'}${at ? ' · ' + at : ''}`);
          speaker = who;
          inTools = false;
        }
        // Consecutive tool calls form one compact list.
        if (part.tool && inTools) out[out.length - 1] += '\n- ' + part.text;
        else out.push(part.tool ? '- ' + part.text : part.text);
        inTools = !!part.tool;
      });
    }
    return out.join('\n\n') + '\n';
  };

  const save = () => {
    const name = title().replace(/[^\p{L}\p{N}.]+/gu, '-').replace(/^-+|-+$/g, '').slice(0, 50);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([markdown()], { type: 'text/markdown' }));
    a.download = `${name}-messages${state.done ? '' : '-INCOMPLETE'}.md`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  };

  // ---- Finding out how the page loads history -----------------------------
  const isHistory = (url) => {
    try {
      const u = new URL(url, location.href);
      return u.pathname.includes(sid) && /events|messages|transcript|history/.test(u.pathname) && !/stream|watch|subscribe/.test(u.pathname);
    } catch { return false; }
  };
  const pageOf = (json) => {
    const body = json?.ccr || json;
    const events = [body?.data, body?.events, body?.messages, body].find(Array.isArray);
    return events ? { body, events } : null;
  };
  // For a problem report: names and types only, never what was written.
  const shape = (v, depth = 0) => {
    if (Array.isArray(v)) return v.length ? [shape(v[0], depth + 1), `x${v.length}`] : [];
    if (v && typeof v === 'object') return depth > 4 ? '{}' : Object.fromEntries(Object.keys(v).slice(0, 30).map((k) => [k, shape(v[k], depth + 1)]));
    return typeof v;
  };
  const hideIds = (url) => {
    const u = new URL(url, location.href);
    const path = u.pathname.replace(/[A-Za-z0-9-]{16,}/g, 'ID');
    return u.host + path + '?' + [...u.searchParams.keys()].join('&');
  };

  const cookie = (name) => decodeURIComponent((document.cookie.match(new RegExp('(?:^|; )' + name + '=([^;]*)')) || [])[1] || '');
  const defaults = () => {
    const h = { 'anthropic-version': '2023-06-01', 'anthropic-beta': 'ccr-byoc-2025-07-29' };
    const org = cookie('lastActiveOrg');
    if (org) h['x-organization-uuid'] = org;
    return h;
  };

  const realFetch = (window.fetch.__exportChatReal || window.fetch).bind(window);
  const get = async (url, headers) => {
    for (let attempt = 0; ; attempt++) {
      let res;
      try {
        res = await realFetch(url, { headers, credentials: 'include' });
      } catch (err) {
        if (attempt >= 5) throw err;
      }
      if (res && res.status !== 429 && res.status < 500) {
        if (!res.ok) { state.log.push(`${res.status} ${hideIds(url)}`); return null; }
        const json = await res.json().catch(() => null);
        if (!pageOf(json)) state.log.push(`unexpected ${hideIds(url)} ${JSON.stringify(shape(json))}`);
        return pageOf(json);
      }
      if (attempt >= 5) { state.log.push(`${res?.status} ${hideIds(url)}`); throw new Error('claude.ai kept answering with an error'); }
      const wait = Number(res?.headers.get('retry-after')) || 2 ** (attempt + 1);
      say(`claude.ai asked to slow down. Waiting ${wait} s…`);
      await sleep(wait * 1000);
    }
  };

  // The address without any position in the history: the first page.
  const startUrl = (url, limit) => {
    const u = new URL(url, location.href);
    CURSOR_PARAMS.forEach((p) => u.searchParams.delete(p));
    if (limit) u.searchParams.set('limit', limit);
    return u.href;
  };
  const works = async (url, headers) => {
    for (const limit of [PAGE_SIZE, null]) {
      const page = await get(startUrl(url, limit), headers);
      if (page?.events.length && page.events.some((e) => ['user', 'assistant', 'system'].includes(unwrap(e).type))) {
        return { url: startUrl(url, limit), headers, page };
      }
    }
    return null;
  };

  const findSource = async () => {
    say('Looking for the conversation history…');
    const urls = performance.getEntriesByType('resource').map((r) => r.name).filter(isHistory);
    for (const kind of ['code/sessions', 'sessions']) {
      for (const prefix of ['cse', 'session']) urls.push(`${location.origin}/v1/${kind}/${prefix}_${sid}/events`);
    }
    for (const url of new Set(urls.map((u) => startUrl(u)))) {
      const found = await works(url, defaults()).catch(() => null);
      if (found) return found;
    }
    // Otherwise watch for the page's own request and copy it exactly.
    say('Please scroll up in the conversation, so the page loads some older messages.\n\nI\'ll carry on by myself as soon as it does.');
    return new Promise((resolve) => {
      const watch = async (input, init) => {
        const url = input instanceof Request ? input.url : String(input);
        if (!isHistory(url)) return;
        const headers = Object.fromEntries(new Headers(init?.headers || (input instanceof Request ? input.headers : {})));
        const found = await works(url, headers).catch(() => null);
        if (found) { window.fetch = realFetch; resolve(found); }
      };
      window.fetch = (input, init) => { watch(input, init); return realFetch(input, init); };
      window.fetch.__exportChatReal = realFetch;
      const report = button('Copy a problem report', async () => {
        const seen = performance.getEntriesByType('resource').map((r) => r.name).filter((u) => u.includes(sid)).map(hideIds);
        await navigator.clipboard.writeText(['export-chat report (no message text)', ...new Set([...state.log, ...seen])].join('\n'));
        report.textContent = 'Copied';
      });
      const giveUp = setInterval(() => { if (state.stop) { clearInterval(giveUp); window.fetch = realFetch; resolve(null); } }, 300);
    });
  };

  // ---- Reading it all -----------------------------------------------------
  // Ways to ask for the next page; the first that brings something new is kept.
  const nextOptions = ({ body, events }) => {
    const ids = [body.first_id, body.last_id, events[0] && eventId(events[0]), events.at(-1) && eventId(events.at(-1))].filter(Boolean);
    const options = [];
    for (const key of ['next_cursor', 'next_page', 'next_page_token']) {
      if (body[key]) for (const p of ['cursor', 'page', 'page_token']) options.push([`${key}>${p}`, p, body[key]]);
    }
    const newestFirst = eventTime(events[0]) > eventTime(events.at(-1));
    const oldest = body.first_id && !newestFirst ? body.first_id : newestFirst ? ids.at(-1) : ids[0];
    const newest = newestFirst ? ids[0] : body.last_id || ids.at(-1);
    options.push(['before', 'before_id', oldest], ['before-last', 'before_id', body.last_id], ['after', 'after_id', newest]);
    return options.filter((o) => o[2]);
  };
  const atEnd = ({ body, events }) => {
    if (typeof body.has_more === 'boolean') return !body.has_more;
    if ('next_cursor' in body || 'next_page' in body) return !(body.next_cursor || body.next_page);
    return events.length === 0 || (state.method && !nextOptions({ body, events }).some((o) => o[0] === state.method));
  };
  const absorb = (page) => {
    const newestFirst = eventTime(page.events[0]) > eventTime(page.events.at(-1));
    const fresh = (newestFirst ? [...page.events].reverse() : page.events).filter(addEvent).length;
    state.pages++;
    return fresh;
  };
  const progress = () => {
    const times = [...state.entries.values()].map((e) => e.time).filter(Boolean).sort();
    say(`Reading the conversation…\n${state.entries.size} messages and actions so far\n${stamp(times[0])} – ${stamp(times.at(-1))}`);
  };

  const stopButton = button('Stop and save', () => { state.stop = true; });
  try {
    if (!state.source) {
      const found = await findSource();
      if (!found) { say('Stopped. Nothing was saved.'); return; }
      state.source = { url: found.url, headers: found.headers };
      state.last = found.page;
      absorb(found.page);
    }
    progress();
    while (!state.stop && !state.done) {
      if (atEnd(state.last)) { state.done = true; break; }
      let options = nextOptions(state.last);
      if (state.method) options = options.filter((o) => o[0] === state.method);
      let advanced = false;
      for (const [method, param, value] of options) {
        const u = new URL(state.source.url);
        u.searchParams.set(param, value);
        const page = await get(u.href, state.source.headers);
        if (!page) continue;
        // An empty last page is a proper end, if this way is known to work.
        if (!page.events.length && state.method && atEnd(page)) { state.done = true; advanced = true; break; }
        if (!page.events.length || !absorb(page)) continue;
        state.method = method;
        state.last = page;
        advanced = true;
        break;
      }
      if (!advanced) {
        state.log.push(`stuck after ${state.pages} pages; method ${state.method}; page ${JSON.stringify(shape(state.last.body))}`);
        break;
      }
      progress();
      await sleep(PAUSE_MS);
    }
    save();
    const first = [...state.entries.values()].map((e) => e.time).filter(Boolean).sort()[0];
    say(state.done
      ? `Done: saved to your downloads.\n${state.entries.size} messages and actions, starting ${stamp(first)}.\n\nPlease check that this is where the conversation began.`
      : `Saved what was read so far, back to ${stamp(first)}. It is NOT complete.\n\nPaste the script again to continue.`);
  } catch (err) {
    state.log.push(String(err));
    say(`Something went wrong: ${err.message}\n\nPaste the script again to continue, or save what was read so far.`);
    button('Save what there is', save);
  } finally {
    state.running = false;
    stopButton.remove();
    if (!state.done && state.log.length && ![...buttons.children].some((b) => b.textContent.includes('report'))) {
      const report = button('Copy a problem report', async () => {
        await navigator.clipboard.writeText(['export-chat report (no message text)', ...new Set(state.log)].join('\n'));
        report.textContent = 'Copied';
      });
    }
    button('Close', () => box.remove());
  }
})();
