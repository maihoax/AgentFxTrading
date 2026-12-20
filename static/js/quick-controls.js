/* Quick navigation and explicit, persistent operator control of Hub AI gates. */
(() => {
    'use strict';
    const nav = document.getElementById('quick-nav');
    const gateDialog = document.getElementById('ai-gates-dialog');
    const search = document.getElementById('quick-nav-search');
    const results = document.getElementById('quick-nav-results');
    const entries = [
        ['Tổng Quan', 'overview', 'view-dashboard', 'bar-chart-2', 'tong quan dashboard'],
        ['Vị Thế Mở', 'positions', 'view-dashboard', 'activity', 'vi the lenh mo', 'positions-table'],
        ['Đội Hình cBot', 'bots', 'view-docker', 'bot', 'doi hinh docker'],
        ['Backtest & Grid Lab', 'backtest', 'view-backtest', 'flask-conical', 'kiem thu'],
        ['Xếp Hạng Quant', 'leaderboard', 'view-leaderboard', 'trophy', 'xep hang'],
        ['AI Thinking & Gate', 'ai', 'view-decisions', 'sparkles', 'ai hub'],
        ['AI Review & Tối Ưu Tham Số', 'ai-review', 'view-decisions', 'calendar-clock', 'lich review log toi uu tham so approve', 'ai-review-panel'],
        ['Tin Đỏ & Shield', 'news', 'view-news', 'newspaper', 'tin do tin tuc lich kinh te'],
        ['Lịch Sử Lệnh', 'history', 'view-dashboard', 'history', 'lich su lenh', 'history-table'],
        ['Giới Hạn Rủi Ro', 'risk', 'view-risk', 'shield-alert', 'gioi han rui ro'],
        ['Agent Logs', 'logs', 'view-logs', 'terminal', 'tich hop nhat ky'],
        ['Biểu Đồ Trực Tiếp', 'charts', 'view-charts', 'line-chart', 'bieu do tradingview'],
        ['OFF / ON AI Gate', 'action', null, 'power', 'tat bat ai gate'],
    ];
    const normalize = value => value.normalize('NFD').replace(/[\u0300-\u036f]/g, '').replace(/đ/g, 'd').replace(/Đ/g, 'D').toLowerCase();
    let selected = 0;
    let previousFocus;
    function open(dialog) {
        previousFocus = document.activeElement;
        dialog.showModal();
    }
    [nav, gateDialog].forEach(dialog => {
        dialog.querySelector('.quick-close').addEventListener('click', () => dialog.close());
        dialog.addEventListener('click', event => { if (event.target === dialog) {
            const r = dialog.getBoundingClientRect();
            if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) dialog.close();
        } });
        dialog.addEventListener('close', () => { if (!nav.open && !gateDialog.open) previousFocus?.focus(); });
    });
    function highlight(index) {
        const buttons = [...results.querySelectorAll('button')];
        selected = buttons.length ? (index + buttons.length) % buttons.length : 0;
        buttons.forEach((button, i) => button.classList.toggle('selected', i === selected));
        buttons[selected]?.scrollIntoView({block: 'nearest'});
    }
    function renderNav() {
        const terms = normalize(search.value).trim().split(/\s+/);
        results.replaceChildren();
        entries.filter(entry => terms.every(term => normalize(entry.join(' ')).includes(term))).forEach(entry => {
            const [label, hash, target, icon, , anchor] = entry;
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'quick-row';
            const glyph = document.createElement('i');
            glyph.dataset.lucide = icon;
            const name = document.createElement('strong');
            name.textContent = label;
            const tag = document.createElement('code');
            tag.textContent = '#' + hash;
            button.append(glyph, name, tag);
            button.addEventListener('click', () => {
                nav.close();
                if (!target) { openGates(); return; }
                switchView(target);
                if (anchor) document.getElementById(anchor)?.closest('section')?.scrollIntoView({behavior: 'smooth', block: 'start'});
            });
            results.append(button);
        });
        if (!results.children.length) results.textContent = 'Không tìm thấy phân hệ.';
        window.lucide?.createIcons();
        highlight(0);
    }
    function openNav() {
        if (gateDialog.open) gateDialog.close();
        if (!nav.open) open(nav);
        search.value = '';
        renderNav();
        search.focus();
    }
    document.getElementById('quick-nav-open').addEventListener('click', openNav);
    document.addEventListener('keydown', event => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
            event.preventDefault();
            if (nav.open) nav.close(); else openNav();
        }
    });
    search.addEventListener('input', renderNav);
    nav.addEventListener('keydown', event => {
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
            event.preventDefault(); highlight(selected + (event.key === 'ArrowDown' ? 1 : -1));
            results.querySelectorAll('button')[selected]?.focus();
        } else if (event.key === 'Enter' && document.activeElement === search) {
            event.preventDefault(); results.querySelectorAll('button')[selected]?.click();
        }
    });

    let gates = [];
    let busy = false;
    let loaded = false;
    const list = document.getElementById('ai-gates-list');
    const status = document.getElementById('ai-gates-status');
    const offAll = document.getElementById('ai-gates-off-all');
    const off = document.getElementById('ai-gates-off');
    const on = document.getElementById('ai-gates-on');
    const selectActive = document.getElementById('ai-gates-select-active');
    const gateButton = document.getElementById('ai-gates-open');
    function showGateCount(items) {
        const count = items.filter(gate => !gate.enabled).length;
        gateButton.textContent = count ? `AI Gate: ${count} OFF` : 'OFF AI Gate';
        gateButton.classList.toggle('gate-off', count > 0);
    }
    const checkedIds = () => [...list.querySelectorAll('input:checked')].map(input => input.value);
    function updateButtons() {
        const ids = checkedIds();
        offAll.disabled = busy || !loaded || !gates.some(g => g.enabled);
        off.disabled = busy || !loaded || !ids.some(id => gates.some(g => g.bot_id === id && g.enabled));
        on.disabled = busy || !loaded || !ids.some(id => gates.some(g => g.bot_id === id && !g.enabled));
        selectActive.disabled = busy || !loaded;
        list.querySelectorAll('input').forEach(input => { input.disabled = busy || !loaded; });
    }
    function renderGates() {
        if (loaded) showGateCount(gates);
        list.replaceChildren();
        gates.forEach(gate => {
            const row = document.createElement('label');
            row.className = 'quick-row';
            const input = document.createElement('input');
            input.type = 'checkbox'; input.value = gate.bot_id;
            input.addEventListener('change', updateButtons);
            const name = document.createElement('strong'); name.textContent = gate.name;
            const badge = document.createElement('code'); badge.textContent = gate.enabled ? 'ON' : 'OFF';
            badge.className = gate.enabled ? 'gate-enabled' : 'gate-disabled';
            row.append(input, name, badge); list.append(row);
        });
        if (!gates.length) list.textContent = 'Chưa có bot AI Hub được cấu hình.';
        updateButtons();
    }
    async function request(options) {
        const response = await fetch('/api/ai-gates', {cache: 'no-store', ...options});
        if (!response.ok) throw new Error('Không cập nhật được AI Gate (' + response.status + '). Đóng và mở lại để tải trạng thái.');
        return response.json();
    }
    async function openGates() {
        if (gateDialog.open) return;
        open(gateDialog);
        if (busy) return;
        busy = true; loaded = false; gates = []; list.replaceChildren(); updateButtons();
        status.textContent = 'Đang tải trạng thái AI Gate…';
        try {
            const data = await request(); gates = data.gates; loaded = true;
            status.textContent = `${gates.filter(g => g.enabled).length}/${gates.length} AI Gate đang ON`;
        } catch (error) { status.textContent = error.message; }
        finally { busy = false; renderGates(); }
    }
    async function save(enabled, all) {
        if (busy || !loaded) return;
        const bot_ids = all ? gates.filter(g => g.enabled).map(g => g.bot_id) : checkedIds();
        if (!bot_ids.length) return;
        busy = true; updateButtons(); status.textContent = 'Đang lưu…';
        try {
            const data = await request({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled, bot_ids})});
            gates = data.gates;
            status.textContent = `Đã ${enabled ? 'ON' : 'OFF'} ${bot_ids.length} AI Gate. ${gates.filter(g => g.enabled).length}/${gates.length} đang ON.`;
        } catch (error) { loaded = false; status.textContent = error.message; }
        finally { busy = false; renderGates(); }
    }
    gateButton.addEventListener('click', openGates);
    request().then(data => { if (!gateDialog.open) showGateCount(data.gates); }).catch(() => {});
    selectActive.addEventListener('click', () => {
        list.querySelectorAll('input').forEach(input => { input.checked = gates.some(g => g.bot_id === input.value && g.enabled); });
        updateButtons();
    });
    offAll.addEventListener('click', () => save(false, true));
    off.addEventListener('click', () => save(false, false));
    on.addEventListener('click', () => save(true, false));
})();
