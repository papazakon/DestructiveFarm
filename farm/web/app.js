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
    const response = await fetch(new URL(apiPath, window.location.origin), {
        method,
        headers: body === undefined ? {} : {
            'Content-Type': 'application/json'
        },
        body: body === undefined ? undefined : JSON.stringify(body)
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || response.statusText);
    return data;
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

function renderServices() {
    const expandedServices = new Set([...document.querySelectorAll('#services details[open]')].map(item => item.dataset.service));
    const existingScriptLists = new Set([...document.querySelectorAll('#services details[data-scripts]')].map(item => item.dataset.service));
    choices($('#history-service'), services, 'Все сервисы');
    choices($('#flag-service'), services, 'Все сервисы');
    choices($('#history-script'), scripts, 'Все скрипты');
    $('#services').innerHTML = services.length ? services.map(service => {
        const stats = sumFor(null, service.id);
        const members = scripts.filter(script => script.service_id === service.id);
        const listKey = 'scripts-' + service.id;
        const listOpen = expandedServices.has(listKey) || (!existingScriptLists.has(listKey) && service.id === services[0].id);
        return `<article class="service"><header><div><h3>${escapeHTML(service.name)}</h3><div class="script-meta">${service.targets.length} целей · период ${service.period} с · таймаут ${service.timeout} с · ${stats.fresh} новых / ${stats.duplicates} повторных</div></div><div class="actions"><button data-service-edit="${service.id}">Настройки</button><button data-service-history="${service.id}">История</button><button data-service-start="${service.id}" class="start" title="Запустить все скрипты сервиса">▶ Все</button><button data-service-stop="${service.id}" class="stop" title="Остановить все скрипты сервиса">■ Все</button><button data-add-script="${service.id}" class="primary">+ Скрипт</button></div></header>
        <details data-service="${service.id}" ${expandedServices.has(String(service.id)) ? 'open' : ''}><summary>Цели и формат флага</summary><pre>${escapeHTML(service.targets.join('\n'))}</pre><pre>${escapeHTML(service.flag_regex)}</pre></details>
        <details data-scripts data-service="${listKey}" ${listOpen ? 'open' : ''}><summary>Скрипты (${members.length}) · включено ${members.filter(script => script.enabled).length}</summary>
        ${members.length ? members.map(script=>{
            const stat = sumFor(script.id);
            return `<div class="script"><div><div class="script-title">${escapeHTML(script.name)} ${badge(script.running ? 'RUNNING' : script.enabled ? 'SCHEDULED' : 'STOPPED')}</div><div class="script-meta">За выбранное время ${stat.fresh} новых · ${stat.duplicates} повторных · период ${script.period || service.period} с · таймаут ${script.timeout || service.timeout} с<br>Создан ${date(script.created)} · изменен ${date(script.updated)}${script.enabled ? ' · следующий обход ' + date(script.next_run) : ''}</div></div><div class="actions"><button class="start" data-start="${script.id}" title="Включить периодические запуски">▶</button><button class="stop" data-stop="${script.id}" title="Остановить процессы и расписание">■</button><button data-history="${script.id}">История</button><button data-edit-script="${script.id}">Код и настройки</button></div></div>`;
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
    $('#runs').innerHTML = table(['Начало', 'Скрипт', 'Цель', 'Результат', 'Флаги', ''], data.items.map(row => `<tr><td>${date(row.started)}</td><td>${escapeHTML(row.script_name)}</td><td class="code">${escapeHTML(row.target)}</td><td>${badge(row.status)}<br>${row.finished ? (row.finished-row.started).toFixed(2)+' с' : 'выполняется'}</td><td>${row.found} найдено<br><span class="muted">${row.fresh} новых</span></td><td><button data-run="${row.id}">Детали</button></td></tr>`));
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
        q: $('#flag-search').value
    });
    const data = await api('flags?' + query);
    $('#flag-list').innerHTML = table(['Флаг', 'Первый источник', 'Статус', 'Ответ жюри', ''], data.items.map(row => `<tr><td class="code">${escapeHTML(row.flag)}<br><span class="muted">${date(row.created)}</span></td><td>${escapeHTML(row.script_name)}<br><span class="muted">${escapeHTML(row.target)}</span></td><td>${badge(row.status)}<br>${row.attempts} попыток</td><td>${escapeHTML(row.response)}</td><td><button data-flag="${escapeHTML(row.flag)}">История</button></td></tr>`));
    $('#flags-page').textContent = `${Math.min(flagOffset+1,data.total)}-${Math.min(flagOffset+30,data.total)} из ${data.total}`;
    $('#flags-prev').disabled = flagOffset === 0;
    $('#flags-next').disabled = flagOffset + 30 >= data.total;
}
async function refresh() {
    if (refreshing) return;
    refreshing = true;
    try {
        [services, scripts, statistics] = await Promise.all([api('services'), api('scripts'), api('stats?window=' + $('#window').value)]);
        const total = (statistics.groups || []).reduce((a, r) => ({
            fresh: a.fresh + r.fresh,
            duplicates: a.duplicates + r.duplicates
        }), {
            fresh: 0,
            duplicates: 0
        });
        const queue = Object.fromEntries(statistics.queue.map(row => [row.status, row.count]));
        $('#totals').innerHTML = [
            ['Новых за период', total.fresh],
            ['Повторов за период', total.duplicates],
            ['Ожидают сдачи', queue.QUEUED || 0],
            ['Принято жюри всего', queue.ACCEPTED || 0]
        ].map(([label, value]) => `<div class="metric"><span>${label}</span><strong>${value}</strong></div>`).join('');
        $('#heartbeat').textContent = 'Планировщик · ' + (Date.now() / 1000 - statistics.heartbeat < 10 ? 'работает' : 'нет сигнала');
        renderServices();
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
    fillForm($('#settings-form'), config);
}

function showService(id) {
    const service = services.find(item => item.id === id);
    fillForm($('#service-form'), service ? {
        ...service,
        targets: service.targets.join('\n')
    } : {
        period: 120,
        timeout: 15,
        flag_regex: '[A-Z0-9]{31}='
    });
    $('#service-dialog').showModal();
}

function showScript(serviceId, id) {
    fillForm($('#script-form'), scripts.find(item => item.id === id) || {
        service_id: serviceId,
        code: 'import os\nimport sys\n\nhost = sys.argv[1]\nport = int(sys.argv[2])\nflag_regex = os.environ["FARM_FLAG_REGEX"]\n\n# Получи ответ CTF-сервиса и напечатай флаги\n'
    });
    $('#script-dialog').showModal();
}
async function runDetails(id) {
    const row = await api('runs/' + id);
    $('#detail-title').textContent = `${row.script_name} · ${row.target}`;
    $('#detail-content').innerHTML = `<p>${date(row.started)} · ${badge(row.status)} · exit ${escapeHTML(row.exit_code)}</p><h3>Найденные флаги</h3>${table(['Флаг','Находка','Сдача'],row.flags.map(flag=>`<tr><td class="code"><button class="link" data-flag="${escapeHTML(flag.flag)}">${escapeHTML(flag.flag)}</button></td><td>${flag.duplicate?'Повторная':'Новая'}</td><td>${badge(flag.status)} ${escapeHTML(flag.response)}</td></tr>`))}<details open><summary>Вывод stdout и stderr</summary><pre>${escapeHTML(row.output || 'Вывода пока нет')}</pre></details>`;
    if (!$('#detail-dialog').open) $('#detail-dialog').showModal();
}
async function flagDetails(flag) {
    const row = await api('flag?' + new URLSearchParams({
        flag
    }));
    $('#detail-title').textContent = flag;
    $('#detail-content').innerHTML = `<h3>Находки и локальные дубли</h3>${table(['Время','Скрипт','Цель','Результат'],row.discoveries.map(item=>`<tr><td>${date(item.created)}</td><td>${escapeHTML(item.script_name)}</td><td>${escapeHTML(item.target)}</td><td>${item.duplicate?'Дубль, повторно в очередь не добавлен':'Новый'}</td></tr>`))}<h3>Попытки сдачи жюри</h3>${table(['Время','Вердикт','Ответ'],row.attempts.map(item=>`<tr><td>${date(item.created)}</td><td>${badge(item.status)}</td><td>${escapeHTML(item.response)}</td></tr>`))}`;
    if (!$('#detail-dialog').open) $('#detail-dialog').showModal();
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
        if (data.addScript) showScript(+data.addScript);
        if (data.editScript) showScript(null, +data.editScript);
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
    } catch (error) {
        notice(error);
    }
});
$('#add-service').onclick = () => showService();
$('#script-file').onchange = async event => {
    const file = event.target.files[0];
    if (!file) return;
    $('#script-form').elements.code.value = await file.text();
    if (!$('#script-form').elements.name.value) $('#script-form').elements.name.value = file.name;
};
for (const kind of ['service', 'script']) {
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
$('#settings-form').onsubmit = async event => {
    event.preventDefault();
    try {
        const data = Object.fromEntries(new FormData(event.target));
        data.config = JSON.parse(data.config);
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
for (const id of ['flag-status', 'flag-service']) $('#' + id).onchange = () => {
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
