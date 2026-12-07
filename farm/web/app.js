'use strict';
const $ = selector => document.querySelector(selector);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;'
} [char]));
const date = value => value ? new Date(value * 1000).toLocaleString('ru-RU') : '';
const ago = value => value ? `<time data-seconds-since="${value}" title="${escapeHTML(date(value))}">${Math.max(0, Math.floor(Date.now() / 1000 - value))} с назад</time>` : 'Еще не запускался';
const badge = value => `<span class="badge ${escapeHTML(value)}">${escapeHTML(value)}</span>`;
let services = [],
    scripts = [],
    statistics = {},
    runOffset = 0,
    flagOffset = 0,
    currentTab = 'scripts';
let refreshing = false;
const customExample = `import requests

def submit_flags(flags, config):
    response = requests.post(config['url'], json=[f.flag for f in flags], timeout=5)
    response.raise_for_status()
    results = response.json()
    for item in results:
        status = FlagStatus[item['status']]
        yield SubmitResult(item['flag'], status, item.get('message', ''))
`;
const examples = {
    disabled: {},
    ructf_tcp: {
        SYSTEM_HOST: '127.0.0.1',
        SYSTEM_PORT: 31337
    },
    ructf_http: {
        SYSTEM_URL: 'http://127.0.0.1:31337/flags',
        SYSTEM_TOKEN: 'team-token'
    },
    forcad_tcp: {
        SYSTEM_HOST: '127.0.0.1',
        SYSTEM_PORT: 31337,
        TEAM_TOKEN: 'team-token'
    },
    volgactf: {
        SYSTEM_HOST: '127.0.0.1'
    },
    custom: {
        url: 'http://127.0.0.1:48765/submit'
    }
};
async function api(path, method = 'GET', body) {
    const apiPath = path.startsWith('/api/') ? path : '/api/v1/' + path;
    for (let attempt = 0; attempt < 3; attempt++) {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 30000);
        try {
            const response = await fetch(new URL(apiPath, window.location.origin), {
                method, signal: controller.signal,
                headers: body === undefined ? {} : {'Content-Type': 'application/json'},
                body: body === undefined ? undefined : JSON.stringify(body)
            });
            if (response.status === 401) window.location.assign('/login');
            if (method === 'GET' && [502, 503, 504].includes(response.status) && attempt < 2) continue;
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || response.statusText);
            return data;
        } catch (error) {
            if (method !== 'GET' || attempt === 2) throw error;
            await new Promise(resolve => setTimeout(resolve, 300));
        } finally {
            clearTimeout(timeout);
        }
    }
}

function notice(error) {
    $('#notice').textContent = error.message || error;
    $('#notice').hidden = false;
}

function table(headings, rows) {
    if (!rows.length) return '<div class="empty">Записей пока нет</div>';
    return `<div class="table-wrap"><table><thead><tr>${headings.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}

function fillForm(form, data) {
    form.reset();
    for (const [key, value] of Object.entries(data)) {
        if (form.elements.namedItem(key)) form.elements.namedItem(key).value = value ?? '';
    }
    const error = form.querySelector('.form-error');
    if (error) error.textContent = '';
}

const flagColumnDefinitions = {
    flag: {label: 'Флаг', render: row => escapeHTML(row.flag)},
    team: {label: 'Команда', render: row => escapeHTML(row.team_name || row.target)},
    service: {label: 'Сервис', render: row => escapeHTML(row.service_name)},
    script: {label: 'Скрипт', render: row => escapeHTML(row.script_name)},
    target: {label: 'IP:порт', render: row => escapeHTML(row.target)},
    status: {label: 'Статус', render: row => badge(row.status)},
    response: {label: 'Ответ жюри', render: row => escapeHTML(row.response)},
    attempts: {label: 'Попытки', render: row => String(row.attempts)},
    time: {label: 'Получен', render: row => ago(row.created)}
};
let flagColumns = ['flag', 'team', 'service', 'script', 'status', 'response'];
try {
    const saved = JSON.parse(localStorage.getItem('farm.flagColumns'));
    if (Array.isArray(saved)) flagColumns = ['flag', ...saved.filter(key => key !== 'flag' && flagColumnDefinitions[key])];
} catch (error) { /* Default columns also work with browser storage disabled. */ }
$('#flag-columns').innerHTML = Object.entries(flagColumnDefinitions).map(([key, column]) =>
    `<label class="inline"><input type="checkbox" data-flag-column="${key}" ${flagColumns.includes(key) ? 'checked' : ''} ${key === 'flag' ? 'disabled' : ''}>${column.label}</label>`).join('');
$('#flag-columns').onchange = () => {
    flagColumns = [...document.querySelectorAll('[data-flag-column]:checked')].map(input => input.dataset.flagColumn);
    try { localStorage.setItem('farm.flagColumns', JSON.stringify(flagColumns)); } catch (error) { /* Optional preference storage. */ }
    refreshFlags().catch(notice);
};

function choices(select, items, all) {
    const value = select.value;
    const labels = items.map(item => item.service_name ? item.service_name + ' / ' + item.name : item.name);
    const counts = new Map();
    for (const label of labels) counts.set(label, (counts.get(label) || 0) + 1);
    const options = `<option value="">${all}</option>` + items.map((item, index) => {
        const label = labels[index];
        const display = counts.get(label) > 1 ? label + ' (#' + item.id + ')' : label;
        return `<option value="${item.id}">${escapeHTML(display)}</option>`;
    }).join('');
    if (select.innerHTML !== options) {
        select.innerHTML = options;
        select.value = value;
    }
}

function sumFor(scriptId, serviceId) {
    return (statistics.groups || []).filter(row => scriptId ? row.script_id === scriptId : row.service_id === serviceId)
        .reduce((acc, row) => ({
            found: acc.found + row.found,
            fresh: acc.fresh + row.fresh,
            duplicates: acc.duplicates + row.duplicates
        }), {
            found: 0,
            fresh: 0,
            duplicates: 0
        });
}

function lifetimeFor(kind, id) {
    const key = kind === 'scripts' ? 'script_id' : 'service_id';
    return (statistics[kind] || []).find(row => row[key] === id) || {
        found: 0, fresh: 0, submitted: 0, accepted: 0, duplicates: 0,
        rejected: 0, queued: 0, skipped: 0, attempts: 0
    };
}

function acceptedCounter(counter, attribute, id) {
    return `<button class="accepted-count" ${attribute}="${id}" title="Подробная статистика"><strong>${counter.accepted}</strong><span>принято</span></button>`;
}

function toggleButton(script) {
    const stopping = script.running && !script.enabled;
    const stop = script.enabled || stopping;
    return `<button class="toggle ${stop ? 'stop' : 'start'}" data-${stop ? 'stop' : 'start'}="${script.id}" title="${stop ? 'Остановить' : 'Запустить'}" ${stopping ? 'disabled' : ''}>${stop ? '■' : '▶'}</button>`;
}

function lastRun(script) {
    const last = (statistics.last_runs || []).find(row => row.script_id === script.id);
    if (!last) return 'Еще не запускался';
    const statuses = last.statuses.split(',');
    let status = statuses.length === 1 ? statuses[0] : 'PARTIAL';
    if (script.running) status = 'RUNNING';
    return `${ago(last.started)} · ${last.found} флаг. <button class="result-badge" data-run="${last.id}" title="Открыть результат и вывод">${badge(status)}</button>`;
}

function renderServices() {
    const expandedServices = new Set([...document.querySelectorAll('#services details[open]')].map(item => item.dataset.service));
    const existingScriptLists = new Set([...document.querySelectorAll('#services details[data-scripts]')].map(item => item.dataset.service));
    choices($('#history-service'), services, 'Все сервисы');
    choices($('#flag-service'), services, 'Все сервисы');
    choices($('#history-script'), scripts, 'Все скрипты');
    choices($('#flag-script'), scripts, 'Все скрипты');
    $('#services').innerHTML = services.length ? services.map(service => {
        const lifetime = lifetimeFor('services', service.id);
        const members = scripts.filter(script => script.service_id === service.id);
        const listKey = 'scripts-' + service.id;
        const listOpen = expandedServices.has(listKey) || (!existingScriptLists.has(listKey) && service.id === services[0].id);
        const groupStop = members.some(script => script.enabled || script.running);
        return `<article class="service"><header><div><h3>${escapeHTML(service.name)}</h3>${acceptedCounter(lifetime, 'data-service-stats', service.id)}</div><div class="actions"><button data-service-edit="${service.id}">Настройки</button><button data-service-history="${service.id}">История</button><button data-service-${groupStop ? 'stop' : 'start'}="${service.id}" class="toggle ${groupStop ? 'stop' : 'start'}" title="${groupStop ? 'Остановить все скрипты сервиса' : 'Запустить все скрипты сервиса'}">${groupStop ? '■' : '▶'}</button><button data-add-script="${service.id}" class="primary">+ Скрипт</button></div></header>
        <details data-scripts data-service="${listKey}" ${listOpen ? 'open' : ''}><summary>Скрипты (${members.length})</summary>
        ${members.length ? members.map(script=>{
            const lifetime = lifetimeFor('scripts', script.id);
            return `<div class="script"><div><div class="script-title">${escapeHTML(script.name)}</div><div class="script-meta">${lastRun(script)}</div></div>${acceptedCounter(lifetime, 'data-script-stats', script.id)}<div class="actions">${toggleButton(script)}<button data-history="${script.id}">История</button><button data-edit-script="${script.id}">Настройки</button></div></div>`;
        }).join('') : '<p class="muted">Добавь Python-файл или вставь код для этого сервиса.</p>'}</details></article>`;
    }).join('') : '<div class="panel empty">Добавь сервис, укажи его цели и формат флага, затем загрузи скрипт.</div>';
}
async function refreshRuns() {
    const query = new URLSearchParams({
        offset: runOffset,
        limit: 30,
        service_id: $('#history-service').value,
        script_id: $('#history-script').value,
        only_flags: $('#only-flags').checked ? '1' : '0'
    });
    const data = await api('runs?' + query);
    $('#runs').innerHTML = table(['Запуск', 'Скрипт', 'Источник', 'Результат', 'Флаги', ''], data.items.map(row => `<tr><td>${ago(row.started)}</td><td>${escapeHTML(row.script_name)}</td><td title="${escapeHTML(row.target)}">${escapeHTML(row.team_name || row.target)}<br><span class="muted">${escapeHTML(row.service_name)}</span></td><td>${badge(row.status)}</td><td title="${row.fresh} новых для фермы">${row.found}</td><td><button data-run="${row.id}">Детали</button></td></tr>`));
    $('#runs-page').textContent = `${Math.min(runOffset+1,data.total)}-${Math.min(runOffset+30,data.total)} из ${data.total}`;
    $('#runs-prev').disabled = runOffset === 0;
    $('#runs-next').disabled = runOffset + 30 >= data.total;
}
async function refreshFlags() {
    const query = new URLSearchParams({
        offset: flagOffset,
        limit: 30,
        status: $('#flag-status').value,
        service_id: $('#flag-service').value,
        script_id: $('#flag-script').value,
        q: $('#flag-search').value
    });
    const data = await api('flags?' + query);
    $('#flag-list').innerHTML = table([...flagColumns.map(key => flagColumnDefinitions[key].label), ''], data.items.map(row =>
        `<tr>${flagColumns.map(key => `<td class="${key === 'flag' ? 'code' : ''}">${flagColumnDefinitions[key].render(row)}</td>`).join('')}<td><button data-flag="${escapeHTML(row.flag)}">История</button></td></tr>`));
    $('#flags-page').textContent = `${Math.min(flagOffset+1,data.total)}-${Math.min(flagOffset+30,data.total)} из ${data.total}`;
    $('#flags-prev').disabled = flagOffset === 0;
    $('#flags-next').disabled = flagOffset + 30 >= data.total;
}
async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
        [services, scripts, statistics] = await Promise.all([api('services'), api('scripts?include_code=0'), api('stats?window=' + $('#window').value)]);
        const total = (statistics.groups || []).reduce((a, r) => ({
            fresh: a.fresh + r.fresh,
            duplicates: a.duplicates + r.duplicates
        }), {
            fresh: 0,
            duplicates: 0
        });
        const lifetime = statistics.lifetime;
        $('#totals').innerHTML = [
            ['Новых флагов всего', lifetime.unique_flags],
            ['Передано на сдачу', lifetime.submitted],
            ['Принято жюри', lifetime.accepted],
            ['Ожидают сдачи', lifetime.queued]
        ].map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`).join('');
        $('#counter-since').textContent = '';
        $('#totals').title = lifetime.since ? 'Учет с ' + date(lifetime.since) : 'Ожидание первой находки';
        $('#counter-details').innerHTML = table(['Показатель', 'Значение'], [
            ['Обнаружений с учетом повторов', lifetime.found],
            ['Локальных повторов', lifetime.duplicates],
            ['Отклонено жюри', lifetime.rejected],
            ['Исключено по сроку ожидания', lifetime.skipped],
            ['Попыток сдачи с учетом повторов', lifetime.attempts],
            ['Новых за выбранное время', total.fresh],
            ['Повторов за выбранное время', total.duplicates]
        ].map(([label, value]) => `<tr><td>${label}</td><td>${value}</td></tr>`)) +
        '<p class="muted">Передано на сдачу означает уникальные флаги с записанной попыткой адаптера. Принято жюри считается по подтвержденному вердикту ACCEPTED. Новые флаги и их вердикты относятся к первому источнику, повторы сохраняются у каждого обнаружившего скрипта.</p>' +
        '<h3>Внешние источники за все время</h3>' + table(['Источник', 'Новых', 'На сдачу', 'Принято', 'Отклонено'],
            (statistics.external || []).map(row => `<tr><td>${escapeHTML(row.script_name)}</td><td>${row.unique_flags}</td><td>${row.submitted}</td><td>${row.accepted}</td><td>${row.rejected}</td></tr>`));
        $('#heartbeat').textContent = 'Планировщик · ' + (Date.now() / 1000 - statistics.heartbeat < 10 ? 'работает' : 'нет сигнала');
        renderServices();
        await updateEditor();
        if (currentTab === 'scripts') await refreshRuns();
        if (currentTab === 'flags') await refreshFlags();
        $('#events').innerHTML = statistics.events.map(event => `<p>${date(event.created)} · ${escapeHTML(event.message)}</p>`).join('') || '<p>Ошибок фоновых задач пока нет.</p>';
        $('#notice').hidden = true;
    } catch (error) {
        notice(error);
    } finally {
        refreshing = false;
    }
}
async function loadSettings() {
    const config = await api('settings');
    config.config = JSON.stringify(config.config, null, 2);
    config.custom_code ||= customExample;
    if (config.protocol === 'disabled') config.protocol = 'ructf_tcp';
    fillForm($('#settings-form'), config);
    $('#settings-form').elements.submission_enabled.checked = config.submission_enabled;
    $('#settings-form').elements.expire_queued.checked = config.expire_queued;
}

function showService(id) {
    const service = services.find(item => item.id === id);
    fillForm($('#service-form'), service ? {
        ...service,
        targets: service.targets.map(target => service.target_names[target] ? service.target_names[target] + ' | ' + target : target).join('\n')
    } : {
        period: 120,
        timeout: 15,
        flag_regex: '[A-Z0-9]{31}='
    });
    $('#service-dialog').showModal();
    $('#service-metadata').textContent = service ? `${service.targets.length} целей · создан ${date(service.created)} · изменен ${date(service.updated)}` : '';
}

async function showScript(serviceId, id) {
    const script = id ? await api('scripts/' + id) : null;
    fillForm($('#script-form'), script || {
        service_id: serviceId,
        code: 'import os\nimport sys\n\nhost = sys.argv[1]\nport = int(sys.argv[2])\nflag_regex = os.environ["FARM_FLAG_REGEX"]\n\n# Получи ответ CTF-сервиса и напечатай флаги\n'
    });
    $('#script-dialog').showModal();
    $('#editor-status').textContent = '';
    $('#editor-result').hidden = true;
    delete $('#editor-result').dataset.run;
    updateCodeLines();
    await updateEditor();
    $('#script-metadata').textContent = script ? `Создан ${date(script.created)} · изменен ${date(script.updated)} · период сервиса ${script.group_period} с · таймаут сервиса ${script.group_timeout} с` : '';
}

function updateCodeLines() {
    const editor = $('#script-code');
    $('#code-lines').textContent = Array.from({length: editor.value.split('\n').length}, (_, index) => index + 1).join('\n');
    $('#code-lines').scrollTop = editor.scrollTop;
}

async function updateEditor() {
    if (!$('#script-dialog').open) return;
    const id = Number($('#script-form').elements.id.value);
    const script = scripts.find(item => item.id === id);
    const busy = script && (script.enabled || script.running);
    $('#script-code').readOnly = Boolean(busy);
    $('#script-file').disabled = Boolean(busy);
    $('#editor-save').disabled = Boolean(busy);
    $('#editor-toggle').textContent = busy ? '■' : '▶';
    $('#editor-toggle').className = 'toggle ' + (busy ? 'stop' : 'start');
    const last = (statistics.last_runs || []).find(row => row.script_id === id);
    const version = last ? `${last.id}:${last.finished}:${last.statuses}` : '';
    if (last && $('#editor-result').dataset.run !== version) {
        const run = await api('runs/' + last.id);
        $('#editor-result').dataset.run = version;
        $('#editor-result').hidden = false;
        $('#editor-result-title').textContent = `${run.status} · ${run.found} флаг. · ${run.team_name || run.target}`;
        $('#editor-output').textContent = run.output || 'Вывода пока нет';
        $('#editor-result').open = !['OK', 'RUNNING', 'STOPPED'].includes(run.status);
    }
}

async function saveEditor() {
    const form = $('#script-form');
    if (!form.reportValidity()) throw new Error('Заполни название и код');
    const data = Object.fromEntries(new FormData(form));
    const id = data.id;
    delete data.id;
    const result = await api('scripts' + (id ? '/' + id : ''), id ? 'PUT' : 'POST', data);
    form.querySelector('.form-error').textContent = '';
    form.elements.id.value = result.id;
    $('#editor-status').textContent = result.warnings.length ? result.warnings.join(' ') : 'Сохранено';
    return result.id;
}

$('#editor-toggle').onclick = async () => {
    try {
        const id = Number($('#script-form').elements.id.value);
        const script = scripts.find(item => item.id === id);
        if (script && (script.enabled || script.running)) {
            await api(`scripts/${id}/stop`, 'POST');
        } else {
            const saved = await saveEditor();
            await api(`scripts/${saved}/start`, 'POST');
        }
        await refresh();
    } catch (error) { $('#script-form .form-error').textContent = error.message; }
};
$('#editor-validate').onclick = async () => {
    try {
        const result = await api('scripts/validate', 'POST', {code: $('#script-code').value});
        $('#script-form .form-error').textContent = '';
        $('#editor-status').textContent = result.warnings.join(' ') || 'Синтаксис и формат аргументов проверены. Выполнение проверяется при запуске.';
    } catch (error) { $('#script-form .form-error').textContent = error.message; }
};
$('#script-code').oninput = updateCodeLines;
$('#script-code').onscroll = () => { $('#code-lines').scrollTop = $('#script-code').scrollTop; };
$('#script-code').onkeydown = event => {
    const editor = event.target;
    if (editor.readOnly) return;
    if (event.key === 'Tab') {
        event.preventDefault();
        editor.setRangeText('    ', editor.selectionStart, editor.selectionEnd, 'end');
        updateCodeLines();
    }
    if (event.key === 'Enter') {
        event.preventDefault();
        const prefix = editor.value.slice(0, editor.selectionStart).split('\n').pop();
        const indent = prefix.match(/^[ \t]*/)[0] + (prefix.trimEnd().endsWith(':') ? '    ' : '');
        editor.setRangeText('\n' + indent, editor.selectionStart, editor.selectionEnd, 'end');
        updateCodeLines();
    }
};
async function runDetails(id) {
    const row = await api('runs/' + id);
    $('#detail-title').textContent = `${row.script_name} · ${row.team_name || row.target}${row.service_name ? ' · ' + row.service_name : ''}`;
    $('#detail-content').innerHTML = `<p>${ago(row.started)} · ${badge(row.status)} · exit ${escapeHTML(row.exit_code)}</p><h3>Найденные флаги</h3>${table(['Флаг','Находка','Сдача'],row.flags.map(flag=>`<tr><td class="code"><button class="link" data-flag="${escapeHTML(flag.flag)}">${escapeHTML(flag.flag)}</button></td><td>${flag.duplicate?'Повторная':'Новая'}</td><td>${badge(flag.status)} ${escapeHTML(flag.response)}</td></tr>`))}<details open><summary>Вывод stdout и stderr</summary><pre>${escapeHTML(row.output || 'Вывода пока нет')}</pre></details>`;
    if (!$('#detail-dialog').open) $('#detail-dialog').showModal();
}
async function flagDetails(flag) {
    const row = await api('flag?' + new URLSearchParams({
        flag
    }));
    $('#detail-title').textContent = flag;
    $('#detail-content').innerHTML = `<h3>Находки и локальные дубли</h3>${table(['Время','Скрипт','Источник','Результат'],row.discoveries.map(item=>`<tr><td>${ago(item.created)}</td><td>${escapeHTML(item.script_name)}</td><td title="${escapeHTML(item.target)}">${escapeHTML(item.team_name || item.target)}<br><span class="muted">${escapeHTML(item.service_name)}</span></td><td>${item.duplicate?'Дубль, повторно в очередь не добавлен':'Новый'}</td></tr>`))}<h3>Попытки сдачи жюри</h3>${table(['Время','Вердикт','Ответ'],row.attempts.map(item=>`<tr><td>${ago(item.created)}</td><td>${badge(item.status)}</td><td>${escapeHTML(item.response)}</td></tr>`))}`;
    if (!$('#detail-dialog').open) $('#detail-dialog').showModal();
}

function showCounters(kind, id) {
    const counter = lifetimeFor(kind, id);
    const rolling = kind === 'scripts' ? sumFor(id) : sumFor(null, id);
    const source = (kind === 'scripts' ? scripts : services).find(item => item.id === id);
    $('#detail-title').textContent = source.name + ' · за все время';
    $('#detail-content').innerHTML = table(['Показатель', 'Количество'], [
        ['Обнаружений', counter.found], ['Новых флагов', counter.fresh],
        ['Передано на сдачу', counter.submitted], ['Принято жюри', counter.accepted],
        ['Отклонено', counter.rejected], ['В очереди', counter.queued],
        ['Исключено по сроку ожидания', counter.skipped],
        ['Локальных повторов', counter.duplicates], ['Попыток сдачи', counter.attempts],
        ['Новых за выбранное время', rolling.fresh], ['Повторов за выбранное время', rolling.duplicates]
    ].map(([label, value]) => `<tr><td>${label}</td><td>${value}</td></tr>`)) +
    '<p class="muted">Флаги и вердикты относятся к первому источнику. Другие обнаружения учитываются как повторы. Счетчики сохраняются после остановки, переименования и перезапуска.</p>';
    $('#detail-dialog').showModal();
}
document.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button) return;
    try {
        if (button.classList.contains('close')) {
            button.closest('dialog').close();
            return;
        }
        const data = button.dataset;
        if (data.tab) {
            currentTab = data.tab;
            document.querySelectorAll('.tab').forEach(tab => tab.hidden = tab.id !== currentTab);
            document.querySelectorAll('[data-tab]').forEach(item => item.classList.toggle('selected', item === button));
            $('#title').textContent = button.textContent;
            if (currentTab === 'settings') await loadSettings();
            await refresh();
        }
        if (data.serviceEdit) showService(+data.serviceEdit);
        if (data.addScript) await showScript(+data.addScript);
        if (data.editScript) await showScript(null, +data.editScript);
        if (data.start || data.stop) {
            await api(`scripts/${data.start || data.stop}/${data.start?'start':'stop'}`, 'POST');
            await refresh();
        }
        if (data.serviceStart || data.serviceStop) {
            const sid = +(data.serviceStart || data.serviceStop);
            for (const script of scripts.filter(row => row.service_id === sid)) await api(`scripts/${script.id}/${data.serviceStart?'start':'stop'}`, 'POST');
            await refresh();
        }
        if (data.history || data.serviceHistory) {
            $('#history-script').value = data.history || '';
            $('#history-service').value = data.serviceHistory || '';
            runOffset = 0;
            await refreshRuns();
            $('#runs').scrollIntoView({
                behavior: 'smooth'
            });
        }
        if (data.run) await runDetails(data.run);
        if (data.flag) await flagDetails(data.flag);
        if (data.scriptStats) showCounters('scripts', +data.scriptStats);
        if (data.serviceStats) showCounters('services', +data.serviceStats);
    } catch (error) {
        notice(error);
    }
});
$('#add-service').onclick = () => showService();
$('#script-file').onchange = async event => {
    const file = event.target.files[0];
    if (!file) return;
    $('#script-form').elements.code.value = await file.text();
    updateCodeLines();
    if (!$('#script-form').elements.name.value) $('#script-form').elements.name.value = file.name;
};
for (const kind of ['service']) {
    $(`#${kind}-form`).onsubmit = async event => {
        event.preventDefault();
        const form = event.target,
            data = Object.fromEntries(new FormData(form)),
            id = data.id;
        delete data.id;
        try {
            await api(`${kind}s${id?'/'+id:''}`, id ? 'PUT' : 'POST', data);
            form.closest('dialog').close();
            await refresh();
        } catch (error) {
            form.querySelector('.form-error').textContent = error.message;
        }
    };
}
$('#script-form').onsubmit = async event => {
    event.preventDefault();
    try { await saveEditor(); await refresh(); }
    catch (error) { event.target.querySelector('.form-error').textContent = error.message; }
};
$('#settings-form').onsubmit = async event => {
    event.preventDefault();
    try {
        const data = Object.fromEntries(new FormData(event.target));
        data.config = JSON.parse(data.config);
        data.submission_enabled = event.target.elements.submission_enabled.checked;
        data.expire_queued = event.target.elements.expire_queued.checked;
        await api('settings', 'PUT', data);
        $('#settings-result').textContent = 'Настройки сохранены';
    } catch (error) {
        $('#settings-result').textContent = error.message;
    }
};
$('#protocol').onchange = () => {
    $('#protocol-config').value = JSON.stringify(examples[$('#protocol').value], null, 2);
    $('#custom-details').open = $('#protocol').value === 'custom';
    $('#protocol-hint').textContent = 'Поля заполнены примером. Укажи адрес и токен своей системы жюри перед сохранением.';
};
$('#manual').onclick = () => $('#manual-dialog').showModal();
$('#manual-form').onsubmit = async event => {
    event.preventDefault();
    try {
        await api('flags', 'POST', event.target.elements.flags.value.split('\n').map(s => s.trim()).filter(Boolean).map(flag => ({
            flag,
            sploit: 'Manual',
            team: '*'
        })));
        $('#manual-dialog').close();
        await refresh();
    } catch (error) {
        event.target.querySelector('.form-error').textContent = error.message;
    }
};
for (const id of ['history-service', 'history-script', 'only-flags']) $('#' + id).onchange = () => {
    runOffset = 0;
    refreshRuns().catch(notice);
};
for (const id of ['flag-status', 'flag-service', 'flag-script']) $('#' + id).onchange = () => {
    flagOffset = 0;
    refreshFlags().catch(notice);
};
$('#flag-find').onclick = () => {
    flagOffset = 0;
    refreshFlags().catch(notice);
};
$('#runs-prev').onclick = () => {
    runOffset = Math.max(0, runOffset - 30);
    refreshRuns().catch(notice);
};
$('#runs-next').onclick = () => {
    runOffset += 30;
    refreshRuns().catch(notice);
};
$('#flags-prev').onclick = () => {
    flagOffset = Math.max(0, flagOffset - 30);
    refreshFlags().catch(notice);
};
$('#flags-next').onclick = () => {
    flagOffset += 30;
    refreshFlags().catch(notice);
};
$('#window').onchange = refresh;
refresh();
setInterval(refresh, 5000);
setInterval(() => {
    for (const element of document.querySelectorAll('time[data-seconds-since]')) {
        element.textContent = Math.max(0, Math.floor(Date.now() / 1000 - Number(element.dataset.secondsSince))) + ' с назад';
    }
}, 1000);
