/* Client-office attendance: the page.
   Plain DOM, no libraries. Text from the files is always set as text, never as HTML. */
(() => {
  'use strict';

  const NOT_ANSWERING = 'The app is not answering. Check that its window is still open, then try again.';
  const NOT_SENT = 'The files could not be sent. Choose them again, and check that the app window is still open.';
  const WEEKDAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
    'October', 'November', 'December'];
  const STATUSES = [['candidate', 'Not confirmed'], ['verified', 'Confirmed'], ['retired', 'Not used']];
  const FILES = [
    { input: '#file-clockins', error: '#error-clockins', missing: 'Choose the remote clock-ins export, an .xlsx file.' },
    { input: '#file-details', error: '#error-details', missing: 'Choose the Details file, an .xlsx file.' },
  ];
  const OFFICE_TABLES = [
    { kind: 'client_sites', title: 'Client offices', add: 'Add a client office', hasClient: true },
    { kind: 'ganit_sites', title: 'Ganit offices', add: 'Add a Ganit office', hasClient: false },
  ];
  const EDITED = ['client', 'name', 'position', 'radius', 'status'];
  const STATE_WORDS = { in: 'At the client office', out: 'Outside the client office', unchecked: 'Not checked', none: 'No clock-in' };

  const state = {
    status: null,       // the rules in force and how many offices are confirmed
    result: null,       // the last check
    drawn: null,        // the result the filters were made for
    error: null,        // why the last check failed
    flash: null,        // a line about the last check, such as that it used offices just saved
    formNote: '',       // how many files are missing
    busy: false,
    showForm: true,     // the file fields; folded into one line while a dashboard is showing
    open: new Set(),    // employee numbers whose days are showing
    view: { client: '', find: '', menu: false, sort: 'rate', dir: 1 },   // what the dashboard shows
    recheck: false,     // offices were saved since the last check
    offices: null,      // the office tables being edited
  };
  const cells = new Map();  // "number|date" -> the person and the day, for the tooltip

  const $ = (selector) => document.querySelector(selector);

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [name, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (name === 'class') el.className = value;
      else if (name === 'text') el.textContent = value;
      else if (name === 'style') el.style.cssText = value;
      else if (name.startsWith('on')) el.addEventListener(name.slice(2), value);
      else el.setAttribute(name, value === true ? '' : value);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false || kid === '') continue;
      el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  /* The arrow on an action that leads somewhere and the cross that removes an office: copies of the ones
     drawn in index.html. */
  const arrow = () => $('#arrow').content.firstElementChild.cloneNode(true);
  const cross = () => $('#cross').content.firstElementChild.cloneNode(true);
  const chevron = () => h('span', { class: 'chev', 'aria-hidden': 'true' });

  /* Draw again, and give the focus back to the control that had it. */
  function keepFocus(draw) {
    const key = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.focus : null;
    draw();
    if (key) {
      const again = document.querySelector(`[data-focus="${CSS.escape(key)}"]`);
      if (again) again.focus({ preventScroll: true });
    }
  }

  // ------------------------------------------------------------------ words

  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const norm = (text) => String(text || '').trim().replace(/\s+/g, ' ').toLowerCase();

  function monthTitle(month) {
    const [year, number] = month.split('-').map(Number);
    return `${MONTHS[number - 1]} ${year}`;
  }

  function dayTitle(iso) {
    const [year, month, day] = iso.split('-').map(Number);
    return `${WEEKDAYS[new Date(year, month - 1, day).getDay()]} ${day} ${MONTHS[month - 1].slice(0, 3)}`;
  }

  function distance(metres) {
    if (metres === null || metres === undefined) return '';
    if (metres < 1000) return `${Math.round(metres)} m`;
    const km = metres / 1000;
    return `${km < 100 ? km.toFixed(1) : Math.round(km)} km`;
  }

  const percent = (share) => `${Math.round(share * 100)}%`;

  function listed(names) {
    if (names.length > 3) return `${names.slice(0, 2).join(', ')} and ${names.length - 2} more`;
    if (names.length < 2) return names.join('');
    return `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  }

  function notice(kind, lead, text, ...actions) {
    const shown = actions.filter(Boolean);
    return h('div', { class: `notice${kind === 'error' ? ' notice--error' : ''}`, role: kind === 'error' ? 'alert' : 'status' },
      h('p', { class: 'notice__text' }, h('strong', { text: lead }), text ? ` ${text}` : ''),
      shown.length ? h('div', { class: 'btn-row' }, shown) : null);
  }

  async function api(path, options, sendProblem) {
    let response;
    try {
      response = await fetch(path, options);
    } catch (error) {
      throw new Error(sendProblem || NOT_ANSWERING);
    }
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok || data === null) {
      throw new Error((data && data.error) || `The app answered with an error (${response.status}).`);
    }
    return data;
  }

  // ----------------------------------------------------------------- a check

  function chosenFiles() {
    return { clockins: $('#file-clockins').files[0], details: $('#file-details').files[0] };
  }

  /* Each missing file gets its reason under its own field. Returns the fields that failed. */
  function markMissingFiles() {
    const failed = [];
    for (const file of FILES) {
      const input = $(file.input);
      const reason = $(file.error);
      const missing = !input.files[0];
      if (missing) input.setAttribute('aria-invalid', 'true');
      else input.removeAttribute('aria-invalid');
      reason.textContent = missing ? file.missing : '';
      reason.hidden = !missing;
      if (missing) failed.push(input);
    }
    return failed;
  }

  async function check({ preview = false, month = '', note = null } = {}) {
    if (state.busy) return;
    const failed = markMissingFiles();
    if (failed.length) {
      state.formNote = failed.length === 1 ? '1 file is missing.' : `${failed.length} files are missing.`;
      drawAttendance();
      failed[0].focus();
      return;
    }
    const { clockins, details } = chosenFiles();
    const form = new FormData();
    form.append('clockins', clockins);
    form.append('details', details);
    form.append('month', month);
    form.append('preview', preview ? '1' : '0');
    state.busy = true;
    state.error = null;
    state.flash = null;
    state.formNote = '';
    drawAttendance();
    try {
      const answer = await api('/api/run', { method: 'POST', body: form, headers: { 'X-Geofence': '1' } }, NOT_SENT);
      if (answer.up_to_date !== true) {         // an older copy of the app is still running
        throw new Error('The app was updated while it was running. Close its window, start run_app.bat again, '
          + 'then reload this page.');
      }
      state.result = answer;
      state.drawn = null;
      state.showForm = false;
      state.view.menu = false;
      state.flash = note;
      if (!answer.people.some((person) => person.client === state.view.client)) state.view.client = '';
    } catch (error) {
      state.result = null;
      state.error = error.message;
    }
    state.busy = false;
    drawAttendance();
  }

  // ------------------------------------------------------------- the numbers

  /* Share of the days a person clocked in that were at the client office; null when it cannot be told. */
  const rate = (person) => (person.checked && person.days ? person.inside / person.days : null);

  /* Everyone the client filter leaves. The employee figure, the list and its count all start from this. */
  function scoped() {
    const people = state.result.people;
    return state.view.client ? people.filter((person) => person.client === state.view.client) : people;
  }

  /* Every day of the period the export covers: a week, a few weeks or a month, across a month's end too.
     Counted in UTC, so no clock change can skip or repeat a day. */
  function periodDays({ start, end }) {
    const utc = (iso) => { const [y, m, d] = iso.split('-').map(Number); return Date.UTC(y, m - 1, d); };
    const days = [];
    for (let time = utc(start); time <= utc(end); time += 86400000) {
      const date = new Date(time);
      const weekday = date.getUTCDay();
      days.push({ day: date.getUTCDate(), month: date.getUTCMonth(), iso: date.toISOString().slice(0, 10),
        weekend: weekday === 0 || weekday === 6 });
    }
    return days;
  }

  /* Where each month starts among the days, when the period has more than one: [{ name, from, to }]. */
  function periodMonths(days) {
    const months = [];
    days.forEach((day, index) => {
      if (index === 0 || day.day === 1) months.push({ name: MONTHS[day.month].slice(0, 3), from: index + 1, to: index + 2 });
      else months[months.length - 1].to = index + 2;
    });
    return months.length > 1 ? months : [];
  }

  // ---------------------------------------------------------------- drawing

  function drawNotices() {
    const problems = (state.status && state.status.problems) || [];
    const nodes = [
      ...problems.map((problem) => notice('error', 'Something needs fixing first.', problem)),
      ...(state.error ? [notice('error', 'Not checked.', state.error)] : []),
      ...(state.flash ? [notice('status', state.flash, '')] : []),
    ];
    const result = state.result;
    if (result) {
      const confirm = () => h('a', { class: 'btn btn--secondary', href: '#offices' }, 'Confirm offices', arrow());
      const unchecked = result.people.filter((person) => !person.checked);
      if (result.preview) {
        nodes.push(notice('caution', 'Unconfirmed offices are included.', 'Do not share this as attendance.', confirm()));
      } else if (unchecked.length) {
        const clients = [...new Set(unchecked.map((person) => person.client))];
        const offices = (state.status && state.status.offices.client_sites) || {};
        nodes.push(notice('caution', `${plural(unchecked.length, 'employee', 'employees')} not checked:`,
          `${listed(clients)} ${clients.length === 1 ? 'has' : 'have'} no confirmed office.`,
          confirm(),
          offices.candidate > 0 && h('button', { class: 'btn btn--secondary', type: 'button',
            onclick: () => check({ preview: true, month: result.month }) }, 'Use unconfirmed offices', arrow())));
      }
    }
    $('#notices').replaceChildren(...nodes);
  }

  function drawAttendance() {
    const button = $('#check-button');
    button.disabled = state.busy;
    button.querySelector('[data-label]').textContent = state.busy ? 'Checking…' : 'Show attendance';
    $('#check-status').textContent = state.formNote;
    // A word joiner keeps "1–21" together, so a narrow screen breaks the title between words, not inside the dates.
    $('#title').textContent = state.result
      ? `Attendance, ${state.result.period.label.replace(/(\d)–(\d)/g, '$1–\u2060$2')}` : 'Attendance';
    const folded = Boolean(state.result) && !state.showForm;
    $('#check-form').hidden = folded;
    $('#files-line').hidden = !folded;
    if (folded) {
      const { clockins, details } = chosenFiles();
      $('#files-names').textContent = clockins && details ? `${clockins.name} and ${details.name}` : '';
    }
    drawNotices();
    const box = $('#dashboard');
    const kpis = $('#kpis');           // the two figures sit beside the title, once there is a result
    box.setAttribute('aria-busy', String(state.busy));
    kpis.setAttribute('aria-busy', String(state.busy));
    kpis.hidden = !state.result;
    if (!state.result) {
      box.replaceChildren();
      kpis.replaceChildren();
      state.drawn = null;
      return;
    }
    if (state.drawn !== state.result) {
      state.drawn = state.result;
      box.replaceChildren(filtersView(state.result),
        h('section', { id: 'by-client', class: 'block', 'aria-labelledby': 'by-client-title' }),
        h('section', { id: 'people', class: 'block', 'aria-labelledby': 'people-title' }));
    }
    drawBody();
  }

  function filtersView(result) {
    const clients = [...new Set(result.people.map((person) => person.client))].sort((a, b) => a.localeCompare(b));
    const row = h('div', { class: 'filters' });
    if (result.months.length > 1) {
      row.append(h('label', { class: 'field' }, 'Month',
        h('select', { onchange: (event) => check({ preview: result.preview, month: event.target.value }) },
          result.months.map((month) => h('option', { value: month, selected: month === result.month, text: monthTitle(month) })))));
    }
    row.append(
      h('label', { class: 'field' }, 'Client',
        h('select', { id: 'client-filter', onchange: (event) => { state.view.client = event.target.value; keepFocus(drawBody); } },
          h('option', { value: '', text: 'All clients' }),
          clients.map((client) => h('option', { value: client, selected: client === state.view.client, text: client })))),
      h('label', { class: 'field field--find' }, 'Find an employee',
        h('input', { type: 'search', value: state.view.find, autocomplete: 'off', spellcheck: 'false',
          oninput: (event) => { state.view.find = event.target.value; drawPeople(); } })),
      h('button', { class: 'btn btn--secondary filters__end', type: 'button', onclick: downloadReport }, 'Download Excel report'));
    return row;
  }

  function drawBody() {
    $('#client-filter').value = state.view.client;
    drawKpis();
    drawClients();
    drawPeople();
  }

  /* Two figures: the employees, and the client offices with a list of them that also picks one. */
  function drawKpis() {
    const result = state.result;
    const clients = new Map();
    for (const person of result.people) {
      const entry = clients.get(person.client) || { client: person.client, people: 0, offices: [] };
      entry.people += 1;
      clients.set(person.client, entry);
    }
    for (const office of result.offices) {
      const entry = clients.get(office.client)
        || [...clients.values()].find((found) => norm(found.client) === norm(office.client));
      if (entry) entry.offices.push(office.name);
    }
    const rows = [...clients.values()].sort((a, b) => a.client.localeCompare(b.client));
    const open = state.view.menu;
    const choose = (client) => {
      state.view.client = client;
      state.view.menu = false;
      keepFocus(drawBody);
    };

    const menu = open && h('ul', { class: 'menu', id: 'client-menu' },
      state.view.client && h('li', {}, h('button', { class: 'menu__item', type: 'button', 'data-focus': 'menu-all',
        onclick: () => choose('') }, h('strong', { text: 'All client offices' }))),
      rows.map((entry) => h('li', {}, h('button', { class: 'menu__item', type: 'button',
        'aria-current': entry.client === state.view.client ? 'true' : null, onclick: () => choose(entry.client) },
      h('strong', { text: entry.client }),
      h('span', { class: 'sub', text: entry.offices.length ? entry.offices.join(' · ') : 'No confirmed office' }),
      h('span', { class: 'sub menu__count', text: plural(entry.people, 'employee', 'employees') })))));

    $('#kpis').replaceChildren(
      h('div', { class: 'kpi' }, h('span', { class: 'kpi__label', text: 'Employees' }),
        h('span', { class: 'kpi__value', text: String(scoped().length) }),
        state.view.client && h('span', { class: 'kpi__foot', text: `at ${state.view.client}` })),
      h('div', { class: 'kpi kpi--menu' },
        h('button', { class: 'kpi__open', type: 'button', 'aria-expanded': String(Boolean(open)), 'aria-controls': 'client-menu',
          'data-focus': 'kpi-clients', onclick: () => { state.view.menu = !open; keepFocus(drawKpis); } },
        h('span', { class: 'kpi__label', text: 'Client offices' }),
        h('span', { class: 'kpi__value', text: String(rows.length) }),
        h('span', { class: 'kpi__foot' }, state.view.client || 'Show the list', chevron())),
        menu));
  }

  function drawClients() {
    const groups = new Map();
    for (const person of state.result.people) {
      const group = groups.get(person.client) || { client: person.client, people: 0, inside: 0, days: 0, checked: person.checked };
      group.people += 1;
      if (person.checked) {
        group.inside += person.inside;
        group.days += person.days;
      }
      groups.set(person.client, group);
    }
    const share = (group) => (group.checked && group.days ? group.inside / group.days : null);
    const rows = [...groups.values()].sort((a, b) => order(share(a), share(b), 1) || a.client.localeCompare(b.client));

    const list = h('div', { class: 'clients', 'data-chosen': state.view.client ? 'true' : null });
    for (const group of rows) {
      const value = share(group);
      const chosen = state.view.client === group.client;
      list.append(h('button', { class: 'client', type: 'button', 'aria-pressed': String(chosen), 'data-focus': `client-${group.client}`,
        onclick: () => { state.view.client = chosen ? '' : group.client; keepFocus(drawBody); } },
      h('span', { class: 'client__name' }, h('strong', { text: group.client }),
        h('span', { class: 'sub', text: plural(group.people, 'employee', 'employees') })),
      value === null ? h('span', { class: 'sub', text: group.checked ? 'No clock-ins' : 'No confirmed office' }) : meter(value),
      h('span', { class: 'client__pct', text: value === null ? '' : percent(value) }),
      h('span', { class: 'client__days', text: group.checked ? `${group.inside} of ${plural(group.days, 'day', 'days')}` : '' })));
    }
    $('#by-client').replaceChildren(
      h('div', { class: 'block__head' }, h('h2', { id: 'by-client-title', text: 'By client' })), list);
  }

  function meter(share) {
    return h('div', { class: 'meter', 'aria-hidden': 'true' }, h('span', { style: `width: ${(share * 100).toFixed(1)}%` }));
  }

  /* Sort order: nulls last whichever way, then the direction asked for. */
  function order(a, b, dir) {
    if (a === b) return 0;
    if (a === null) return 1;
    if (b === null) return -1;
    return (a < b ? -1 : 1) * dir;
  }

  const SORTS = {
    name: (person) => (person.name || '').toLowerCase(),
    client: (person) => (person.client || '').toLowerCase(),
    rate,
  };

  function drawPeople() {
    const all = scoped();
    let list = all;
    const wanted = norm(state.view.find);
    if (wanted) list = list.filter((person) => norm(`${person.name} ${person.number} ${person.client}`).includes(wanted));
    const { sort, dir } = state.view;
    list = list.slice().sort((a, b) => order(SORTS[sort](a), SORTS[sort](b), dir)
      || (a.name || '').localeCompare(b.name || ''));

    const days = periodDays(state.result.period);
    const months = periodMonths(days);
    const hasUnchecked = state.result.people.some((person) => person.unchecked > 0);
    const legend = h('div', { class: 'legend', 'aria-hidden': 'true' },
      h('span', {}, h('i', { class: 'is-in' }), `At the client office (within ${distance(state.result.radius_m)})`),
      h('span', {}, h('i', { class: 'is-out' }), 'Outside'),
      hasUnchecked && h('span', {}, h('i', { class: 'is-unchecked' }), 'Not checked'),
      h('span', {}, h('i', { class: 'is-none' }), 'No clock-in'));

    const heading = h('h2', { id: 'people-title' }, 'Employees',
      list.length !== all.length ? h('span', { class: 'muted', text: `${list.length} of ${all.length}` }) : null);
    const nodes = [h('div', { class: 'block__head' }, heading, legend)];

    if (!list.length) {
      nodes.push(h('p', { class: 'empty', text: 'No employee matches.' }));
      $('#people').replaceChildren(...nodes);
      return;
    }

    cells.clear();
    const sortHead = (key, label, cls) => h('th', { scope: 'col', class: cls,
      'aria-sort': sort === key ? (dir === 1 ? 'ascending' : 'descending') : null },
    h('button', { class: 'sort', type: 'button', 'data-focus': `sort-${key}`,
      onclick: () => {
        state.view.dir = state.view.sort === key ? -state.view.dir : 1;
        state.view.sort = key;
        keepFocus(drawPeople);
      } }, label));
    const table = h('table', { class: 'people' },
      h('thead', {}, h('tr', {},
        sortHead('name', 'Employee', 'c-name'),
        sortHead('client', 'Client', 'c-client'),
        sortHead('rate', 'At the client office', 'c-rate'),
        h('th', { scope: 'col', class: 'c-days' },
          h('span', { class: 'visually-hidden', text: 'Day by day' }),
          months.length > 0 && h('div', { class: 'strip strip--months', style: `--n: ${days.length}`, 'aria-hidden': 'true' },
            months.map((month) => h('span', { text: month.name, style: `grid-column: ${month.from} / ${month.to}` }))),
          h('div', { class: 'strip strip--head', style: `--n: ${days.length}`, 'aria-hidden': 'true' },
            days.map((day, index) => h('span', { text: String(day.day), 'data-weekend': day.weekend || null,
              'data-tick': days.length <= 10 || index === 0 || day.day === 1 || day.day % 5 === 0 || null })))))),
      h('tbody', {}, list.flatMap((person) => personRows(person, days))));
    table.addEventListener('pointerover', (event) => {
      const cell = event.target.closest('.cell');
      if (cell) showTip(cell);
      else hideTip();
    });
    table.addEventListener('pointerleave', hideTip);
    nodes.push(table);
    $('#people').replaceChildren(...nodes);
    fitDetailRows();
  }

  /* A person's days span the columns that show: a narrow screen hides some, and a span over a hidden column
     would add an empty one. */
  function fitDetailRows() {
    const table = $('#people .people');
    if (!table) return;
    const shown = [...table.tHead.rows[0].cells].filter((th) => getComputedStyle(th).display !== 'none').length;
    for (const row of table.tBodies[0].rows) {
      if (row.classList.contains('detail-row')) row.cells[0].colSpan = shown;
    }
  }

  function personRows(person, days) {
    const open = state.open.has(person.number);
    const id = `days-${person.number}`;
    const toggle = () => {
      if (state.open.has(person.number)) state.open.delete(person.number);
      else state.open.add(person.number);
      keepFocus(drawPeople);
    };
    const byDate = new Map(person.day_list.map((day) => [day.date, day]));

    const strip = h('div', { class: 'strip', style: `--n: ${days.length}`, role: 'img',
      'aria-label': person.days ? `${person.inside} of ${plural(person.days, 'day', 'days')} at the client office`
        : 'No clock-ins' });
    for (const day of days) {
      const found = byDate.get(day.iso);
      const key = `${person.number}|${day.iso}`;
      cells.set(key, { person, iso: day.iso, day: found });
      strip.append(h('span', { class: `cell${found ? ` is-${found.state}` : ''}`, 'data-key': key,
        'data-weekend': !found && day.weekend ? 'true' : null }));
    }

    const row = h('tr', { class: `person${open ? ' is-open' : ''}`,
      onclick: (event) => { if (!event.target.closest('button')) toggle(); } },
    h('td', { class: 'c-name' }, h('button', { class: 'toggle', type: 'button', 'aria-expanded': String(open),
      'aria-controls': open ? id : null, 'data-focus': `open-${person.number}`, onclick: toggle },
    chevron(),
    h('span', {}, h('strong', { text: person.name }), h('span', { class: 'sub', text: person.number }),
      h('span', { class: 'sub sub--client', text: person.client })))),
    h('td', { class: 'c-client', text: person.client }),
    h('td', { class: 'c-rate' }, rateView(person)),
    h('td', { class: 'c-days' }, strip));
    if (!open) return [row];
    return [row, h('tr', { class: 'detail-row', id }, h('td', { colspan: '4' }, h('div', { class: 'detail' }, daysTable(person))))];
  }

  function rateView(person) {
    if (!person.days) return h('span', { class: 'sub', text: 'No clock-ins' });
    if (!person.checked) return h('span', { class: 'sub', text: 'Not checked: no confirmed office' });
    const share = rate(person);
    return h('div', { class: 'rate' }, meter(share), h('span', { class: 'rate__pct', text: percent(share) }),
      h('span', { class: 'sub rate__days', text: `${person.inside} of ${person.days}` }));
  }

  function place(day) {
    if (day.state === 'in') {
      return [day.ganit_office ? 'Ganit office' : 'Client office', h('span', { class: 'aside', text: day.ganit_office || day.office || '' })];
    }
    if (day.state === 'unchecked') {
      return [day.no_location ? 'No location in the export' : 'Client has no confirmed office',
        !day.no_location && day.address && h('span', { class: 'aside', text: day.address })];
    }
    return [day.ganit_office ? `Ganit office, ${day.ganit_office}` : (day.address || 'No address in the export'),
      day.client_office_at && h('span', { class: 'aside', text: `At the client office at ${day.client_office_at}` })];
  }

  function daysTable(person) {
    if (!person.day_list.length) return h('p', { text: 'No clock-ins in this export.' });
    return h('table', { class: 'days' },
      h('thead', {}, h('tr', {}, ['Date', 'Clock-in', 'Clock-out', 'Where', 'From the client office']
        .map((title) => h('th', { scope: 'col', text: title })))),
      h('tbody', {}, person.day_list.map((day) => h('tr', {},
        h('td', { class: 'tight' }, h('span', { class: `swatch cell is-${day.state}`, 'aria-hidden': 'true' }), dayTitle(day.date),
          h('span', { class: 'visually-hidden', text: `, ${STATE_WORDS[day.state]}` })),
        h('td', { class: 'tight', text: day.in || '–' }),
        h('td', { class: 'tight', text: day.out || '–' }),
        h('td', { class: 'where' }, place(day)),
        h('td', { class: 'tight', text: distance(day.distance_m) || '–' })))));
  }

  // ---------------------------------------------------------------- tooltip

  function showTip(cell) {
    const found = cells.get(cell.dataset.key);
    if (!found) return;
    const { day, iso } = found;
    const tip = $('#tip');
    const lines = [h('strong', { text: STATE_WORDS[day ? day.state : 'none'] }), h('span', { text: dayTitle(iso) })];
    if (day) {
      const times = [day.in && `In ${day.in}`, day.out && `Out ${day.out}`].filter(Boolean).join(' · ');
      if (times) lines.push(h('span', { text: times }));
      if (day.state === 'out') {
        const where = day.ganit_office ? 'Ganit office' : distance(day.distance_m) && `${distance(day.distance_m)} from the client office`;
        if (where) lines.push(h('span', { text: where }));
        if (day.client_office_at) lines.push(h('span', { text: `At the client office at ${day.client_office_at}` }));
      } else if (day.state === 'in' && (day.office || day.ganit_office)) {
        lines.push(h('span', { text: day.ganit_office || day.office }));
      }
    }
    tip.replaceChildren(...lines);
    tip.hidden = false;
    const box = cell.getBoundingClientRect();
    const width = tip.offsetWidth;
    const height = tip.offsetHeight;
    const left = Math.min(Math.max(8, box.left + box.width / 2 - width / 2), window.innerWidth - width - 8);
    const top = box.top - height - 8 < 8 ? box.bottom + 8 : box.top - height - 8;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  }

  function hideTip() {
    $('#tip').hidden = true;
  }

  function downloadReport() {
    const result = state.result;
    const bytes = Uint8Array.from(atob(result.report_b64), (character) => character.charCodeAt(0));
    const url = URL.createObjectURL(new Blob([bytes],
      { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }));
    const link = h('a', { href: url, download: result.report_name });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  // ---------------------------------------------------------------- offices

  /* A position as Google Maps gives it: "18.5204, 73.8567", or a link to the place.
     Blank is allowed; null means it cannot be read. */
  function parsePosition(text) {
    const value = text.trim();
    if (!value) return { lat: null, lon: null };
    const fromLink = value.match(/!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)/)          // the pin of a place
      || value.match(/[?&](?:q|query|ll|destination)=(-?\d+(?:\.\d+)?)(?:,|%2C)\s*(-?\d+(?:\.\d+)?)/i)
      || value.match(/@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)/);                       // the middle of the map
    const parts = fromLink ? [fromLink[1], fromLink[2]] : value.replace(/[()]/g, ' ').split(/[\s,;]+/).filter(Boolean);
    const [lat, lon] = parts.map(Number);
    if (parts.length !== 2 || !Number.isFinite(lat) || !Number.isFinite(lon) || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
      return null;
    }
    return { lat: parts[0], lon: parts[1] };
  }

  function officeRow(cells, columns, isNew) {
    const at = (name) => cells[columns.indexOf(name)];
    const status = String(at('status') || 'candidate').trim().toLowerCase();
    const shown = {
      client: at('client') || '',
      name: at('site_name') || '',
      position: at('lat') && at('lon') ? `${at('lat')}, ${at('lon')}` : '',
      radius: at('radius_m') ? String(Number(at('radius_m'))) : '',
      status: STATUSES.some(([value]) => value === status) ? status : 'candidate',
    };
    return { cells, isNew, was: { ...shown }, ...shown, problems: [] };
  }

  const blankNew = (row) => row.isNew && !`${row.client}${row.name}${row.position}${row.radius}`.trim();
  const edited = (row) => !blankNew(row) && (row.isNew || EDITED.some((key) => row[key] !== row.was[key]));
  const tableChanged = (table) => table.removed || table.rows.some(edited);
  const officesDirty = () => Boolean(state.offices) && state.offices.tables.some(tableChanged);

  function problemsOf(row, table) {
    const problems = [];
    if (table.hasClient && !row.client.trim()) problems.push({ field: 'client', text: 'Enter the client.' });
    const position = parsePosition(row.position);
    if (position === null) {
      problems.push({ field: 'position', text: 'Write the position as 18.5204, 73.8567 (latitude, then longitude), or paste a Google Maps link.' });
    } else if (row.status === 'verified' && position.lat === null) {
      problems.push({ field: 'position', text: 'Enter a position before you confirm this office.' });
    }
    const radius = row.radius.trim();
    if (radius && !(Number(radius) > 0)) problems.push({ field: 'radius', text: 'Metres above 0, or blank.' });
    return problems;
  }

  /* Clients the Details file names, once a check has run: an office for any other name is never used. */
  function detailsClients() {
    return state.result ? new Set(state.result.people.map((person) => norm(person.client))) : null;
  }

  function clientHint(row) {
    const known = detailsClients();
    if (!known || !row.client.trim() || known.has(norm(row.client))) return '';
    return 'No one in Details works for this client.';
  }

  function today() {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  }

  /* The whole table as the app expects it. Columns the page does not show are passed through untouched. */
  function tableRows(table) {
    const col = (name) => table.columns.indexOf(name);
    const taken = new Set(table.rows.map((row) => String(row.cells[col('site_id')] || '').toLowerCase()));
    return table.rows.filter((row) => !blankNew(row)).map((row) => {
      const cells = row.cells.slice();
      if (!edited(row)) return cells;
      if (table.hasClient) cells[col('client')] = row.client.trim().replace(/\s+/g, ' ');
      cells[col('site_name')] = row.name.trim() || null;
      cells[col('status')] = row.status;
      cells[col('radius_m')] = row.radius.trim() || null;
      if (row.position !== row.was.position) {
        const position = parsePosition(row.position);
        cells[col('lat')] = position.lat;
        cells[col('lon')] = position.lon;
      }
      if (row.status === 'verified' && (row.isNew || row.was.status !== 'verified') && !cells[col('verified_on')]) {
        cells[col('verified_on')] = today();
      }
      if (!cells[col('site_id')]) {
        const stem = table.hasClient ? row.client.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 10) || 'OFFICE' : 'GANIT';
        let number = 1;
        while (taken.has(`${stem}-${String(number).padStart(2, '0')}`.toLowerCase())) number += 1;
        cells[col('site_id')] = `${stem}-${String(number).padStart(2, '0')}`;
        taken.add(cells[col('site_id')].toLowerCase());
      }
      return cells;
    });
  }

  async function loadOffices(saved) {
    try {
      const data = await api('/api/master');
      state.offices = {
        saved: Boolean(saved), saving: false, note: null, clients: data.clients || [],
        tables: OFFICE_TABLES.map((info) => {
          const table = data.tables[info.kind];
          return { ...info, file: table.file, columns: table.columns, error: table.error, removed: false,
            rows: table.rows.map((cells) => officeRow(cells, table.columns, false)) };
        }),
      };
    } catch (error) {
      state.offices = { saved: false, saving: false, tables: [], clients: [],
        note: ['error', 'The offices could not be loaded.', error.message] };
    }
    drawOffices();
  }

  /* Check and save every changed table. Returns true when nothing is left unsaved. */
  async function saveOffices() {
    const offices = state.offices;
    let stopped = 0;
    for (const table of offices.tables) {
      for (const row of table.rows) {
        row.problems = edited(row) ? problemsOf(row, table) : [];
        stopped += row.problems.length > 0 ? 1 : 0;
      }
    }
    if (stopped) {
      offices.note = ['error', 'Not saved.', stopped === 1 ? '1 office needs fixing: its reason is under it.'
        : `${stopped} offices need fixing: each reason is under its office.`];
      drawOffices();
      const first = $('#offices [aria-invalid="true"]');
      if (first) first.focus();
      return false;
    }
    offices.saving = true;
    offices.note = null;
    drawOffices();
    try {
      for (const table of offices.tables) {
        if (!tableChanged(table)) continue;
        await api(`/api/master/${table.kind}`, { method: 'POST', body: JSON.stringify({ rows: tableRows(table) }),
          headers: { 'X-Geofence': '1', 'Content-Type': 'application/json' } });
        state.recheck = true;
      }
      await loadOffices(true);
      return true;
    } catch (error) {
      offices.saving = false;
      offices.note = ['error', 'Not saved.', error.message];
      drawOffices();
      return false;
    }
  }

  function touched() {
    state.offices.saved = false;
    const line = $('#save-state');
    if (!line) return;
    line.removeAttribute('data-saved');
    line.textContent = officesDirty() ? 'Unsaved changes' : '';
    const back = $('#back-to-dashboard');
    if (back) back.remove();
  }

  /* One office: its fields on one line. The column heads name them; each keeps its own label for a screen
     reader, and shows it again on a narrower screen. A reason is written under its own field. */
  function officeEntry(table, row, index) {
    const reasonId = (key) => `${table.kind}-${index}-${key}-reason`;
    const text = (key, label, extra = {}) => {
      const problem = row.problems.find((found) => found.field === key);
      const hint = key === 'client' ? clientHint(row) : '';
      return h('label', { class: 'field', 'data-area': key },
        h('span', { class: 'field__label', text: label }),
        h('input', { type: 'text', value: row[key], autocomplete: 'off', spellcheck: 'false', ...extra,
          'aria-invalid': problem && 'true', 'aria-describedby': problem || hint ? reasonId(key) : null,
          oninput: (event) => {
            row[key] = event.target.value;
            touched();
            if (key === 'client') {
              const line = document.getElementById(reasonId(key));
              const now = clientHint(row);
              if (line && line.classList.contains('field__hint')) line.textContent = now;
              else if (!line && now) event.target.after(h('span', { class: 'field__hint', id: reasonId(key), text: now }));
            }
            if (!event.target.hasAttribute('aria-invalid')) return;
            event.target.removeAttribute('aria-invalid');       // being fixed: the reason goes until the next save
            row.problems = row.problems.filter((found) => found.field !== key);
            const reason = document.getElementById(reasonId(key));
            if (reason && reason.classList.contains('field__error')) reason.remove();
          },
          onchange: key === 'position' ? (event) => {
            const position = parsePosition(event.target.value);       // a pasted link becomes the two numbers
            if (position && position.lat !== null && /[a-z]/i.test(event.target.value)) {
              event.target.value = `${position.lat}, ${position.lon}`;
              row.position = event.target.value;
            }
          } : null }),
        problem ? h('span', { class: 'field__error', id: reasonId(key), text: problem.text })
          : hint && h('span', { class: 'field__hint', id: reasonId(key), text: hint }));
    };
    const shownName = row.name || row.client || 'this office';
    return h('div', { class: `office${table.hasClient ? '' : ' office--ganit'}` },
      table.hasClient && text('client', 'Client', { list: 'office-clients' }),
      text('name', 'Office name'),
      text('position', 'Latitude, longitude', { placeholder: 'Paste from Google Maps' }),
      text('radius', 'Radius (m)', { inputmode: 'numeric', placeholder: String(radiusDefault()) }),
      h('label', { class: 'field', 'data-area': 'status' }, h('span', { class: 'field__label', text: 'Status' }),
        h('select', { onchange: (event) => { row.status = event.target.value; touched(); } },
          STATUSES.map(([value, label]) => h('option', { value, selected: value === row.status, text: label })))),
      h('button', { class: 'icon-btn', type: 'button', 'aria-label': `Remove ${shownName}`, title: 'Remove',
        onclick: () => {
          table.rows.splice(table.rows.indexOf(row), 1);
          if (!row.isNew) table.removed = true;
          drawOffices();
          touched();
        } }, cross()));
  }

  const radiusDefault = () => (state.status && state.status.rules ? state.status.rules.radius_m : 500);

  function officeSection(table) {
    const count = table.rows.filter((row) => row.status === 'verified').length;
    const section = h('section', { class: 'block', 'data-kind': table.kind },
      h('div', { class: 'block__head' }, h('h2', {}, table.title,
        h('span', { class: 'muted', text: `${count} confirmed of ${table.rows.length}` }))));
    if (table.error) {
      section.append(notice('error', `${table.file} could not be read.`, table.error));
      return section;
    }
    const heads = [table.hasClient && 'Client', 'Office name', 'Latitude, longitude', 'Radius (m)', 'Status', ''].filter((x) => x !== false);
    section.append(
      h('div', { class: `office-head${table.hasClient ? '' : ' office-head--ganit'}`, 'aria-hidden': 'true' },
        heads.map((head) => h('span', { text: head }))),
      h('div', { class: 'office-list' }, table.rows.map((row, index) => officeEntry(table, row, index))),
      h('button', { class: 'btn btn--secondary add-office', type: 'button', onclick: () => {
        table.rows.push(officeRow(new Array(table.columns.length).fill(null), table.columns, true));
        drawOffices();
        $(`[data-kind="${table.kind}"] .office:last-child input`).focus();
      } }, table.add));
    return section;
  }

  function drawOffices() {
    const offices = state.offices;
    const known = new Map();
    for (const client of [...offices.clients, ...(state.result ? state.result.people.map((person) => person.client) : [])]) {
      if (!known.has(norm(client))) known.set(norm(client), client);
    }
    const nodes = [h('h1', { text: 'Offices' })];
    if (offices.note) nodes.push(notice(...offices.note));
    nodes.push(...offices.tables.map(officeSection));
    if (offices.tables.some((table) => !table.error)) {
      nodes.push(h('div', { class: 'savebar' },
        h('button', { class: 'btn btn--primary', type: 'button', disabled: offices.saving, onclick: saveOffices },
          offices.saving ? 'Saving…' : 'Save offices'),
        h('span', { class: 'savebar__state', id: 'save-state', role: 'status', 'data-saved': String(offices.saved),
          text: offices.saved ? 'Saved. A dated copy of the old table is in master/archive.' : (officesDirty() ? 'Unsaved changes' : '') }),
        offices.saved && state.result && h('a', { class: 'btn btn--secondary', id: 'back-to-dashboard', href: '#attendance' },
          'Back to the dashboard', arrow())));
    }
    nodes.push(h('datalist', { id: 'office-clients' },
      [...known.values()].sort((a, b) => a.localeCompare(b)).map((client) => h('option', { value: client }))));
    $('#offices').replaceChildren(h('div', { class: 'offices-page' }, nodes));
  }

  // ------------------------------------------------------------------ start

  async function refreshStatus() {
    try {
      state.status = await api('/api/status');
    } catch (error) {
      state.status = { problems: [error.message], offices: {}, rules: null };
    }
  }

  /* Check the same files again, after the offices changed. */
  function recheck(note) {
    state.recheck = false;
    const { clockins, details } = chosenFiles();
    if (!state.result || !clockins || !details) return;
    const { month, preview } = state.result;
    refreshStatus().then(() => check({ month, preview, note }));
  }

  async function route() {
    hideTip();
    let view = location.hash === '#offices' ? 'offices' : 'attendance';
    // Leaving the offices with changes not saved yet: save them, so the dashboard uses them at once. A change
    // that cannot be saved keeps the offices on screen, with its reason under it.
    if (view === 'attendance' && !$('#offices').hidden && officesDirty() && !state.offices.saving) {
      if (!(await saveOffices())) {
        history.replaceState(null, '', '#offices');
        view = 'offices';
      }
    }
    const changed = $(`#${view}`).hidden;
    $('#attendance').hidden = view !== 'attendance';
    $('#offices').hidden = view !== 'offices';
    if (changed) window.scrollTo(0, 0);       // a page opens at its top, not where the last one was left
    for (const link of document.querySelectorAll('[data-view]')) {
      if (link.dataset.view === view) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    if (view === 'offices') {
      if (!officesDirty()) loadOffices();
    } else if (state.recheck) {
      // The offices changed, so the dashboard is out of date: make it again from the same files.
      recheck('Offices saved. The dashboard now uses them.');
    }
  }

  async function start() {
    if (location.protocol === 'file:') return;      // opened as a file: the note in index.html says what to do
    $('#boot').remove();
    $('#check-form').addEventListener('submit', (event) => {
      event.preventDefault();
      check();
    });
    $('#change-files').addEventListener('click', () => {
      state.showForm = true;
      drawAttendance();
      $('#file-clockins').focus();
    });
    for (const file of FILES) {
      // a reason leaves once its file is chosen
      $(file.input).addEventListener('change', () => {
        if (!$(file.error).hidden) {
          const left = markMissingFiles().length;
          state.formNote = left ? '1 file is missing.' : '';
          $('#check-status').textContent = state.formNote;
        }
      });
    }
    // the pages are told apart by the address's hash, so the skip link moves the focus without touching it
    $('.skip-link').addEventListener('click', (event) => {
      event.preventDefault();
      $('main').focus();
    });
    window.addEventListener('hashchange', route);
    window.addEventListener('scroll', hideTip, { passive: true });
    for (const width of ['(max-width: 1023px)', '(max-width: 639px)']) {
      window.matchMedia(width).addEventListener('change', fitDetailRows);
    }
    window.addEventListener('focus', async () => {
      await refreshStatus();
      drawNotices();
      // the office tables were changed somewhere else, in Excel or in another tab: check again with them
      const stamp = state.status && state.status.stamp;
      if (state.result && stamp && stamp !== state.result.stamp && !state.busy && $('#offices').hidden) {
        recheck('The office tables changed. The dashboard now uses them.');
      }
    });
    document.addEventListener('click', (event) => {
      if (state.view.menu && !event.target.closest('.kpi--menu')) {
        state.view.menu = false;
        drawKpis();
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape' || !state.view.menu) return;
      state.view.menu = false;
      drawKpis();
      $('[data-focus="kpi-clients"]').focus();
    });
    window.addEventListener('beforeunload', (event) => {
      if (!officesDirty()) return;
      event.preventDefault();
      event.returnValue = '';
    });
    await refreshStatus();
    drawAttendance();
    route();
  }

  start();
})();
