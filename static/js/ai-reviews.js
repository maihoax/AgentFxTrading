/* Scheduled analysis produces proposals; only a human click calls /approve. */
(() => {
    'use strict';
    const panel = document.getElementById('ai-review-panel');
    if (!panel) return;
    const el = id => document.getElementById('ai-review-' + id);
    const labels = {queued: 'Đang chờ review', running: 'AI đang review', pending: 'Chờ duyệt thủ công',
        no_changes: 'Không đề xuất thay đổi', failed: 'Review thất bại', rejected: 'Đã từ chối',
        applying: 'Đang nạp tham số', applied: 'Đã áp dụng', apply_failed: 'Đã lưu, nạp container lỗi', dismissed: 'Đã đóng, giữ cấu hình đã lưu'};
    let data = {bots: [], schedules: [], reviews: []};
    let fetching = false;
    let saving = false;
    let dirty = false;
    let loaded = false;
    const when = value => value ? new Date(value * 1000).toLocaleString('vi-VN') : '—';
    function node(tag, text, className) {
        const element = document.createElement(tag);
        if (text !== undefined) element.textContent = text;
        if (className) element.className = className;
        return element;
    }
    async function request(path = '', method = 'GET', body) {
        const response = await fetch('/api/ai-reviews' + path, {method, cache: 'no-store',
            headers: {'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined});
        const result = await response.json();
        if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Dữ liệu chưa hợp lệ hoặc không thể xử lý.');
        return result;
    }
    function buttons() {
        ['save', 'run'].forEach(id => { el(id).disabled = saving || !loaded || !el('bot').value; });
    }
    function scheduleForm() {
        const schedule = data.schedules.find(item => item.bot_name === el('bot').value);
        el('interval').value = schedule?.interval_hours ?? 24;
        el('lookback').value = schedule?.lookback_hours ?? 168;
        el('enabled').checked = !!schedule?.enabled;
        dirty = false;
        nextRun();
    }
    function nextRun() {
        const schedule = data.schedules.find(item => item.bot_name === el('bot').value);
        el('next').textContent = schedule?.enabled ? 'Lần review tiếp theo: ' + when(schedule.next_run) + ' · Khi có đề xuất chờ duyệt, lịch sẽ bỏ qua lượt đó.' : 'Lịch tự động đang tắt cho bot này.';
        buttons();
    }
    function renderReviews() {
        const list = el('list');
        list.replaceChildren();
        const reviews = data.reviews.filter(item => item.bot_name === el('bot').value);
        if (!reviews.length) { list.append(node('p', 'Chưa có review cho bot này.', 'td-dim')); return; }
        reviews.forEach(review => {
            const card = node('article', undefined, 'ai-review-card');
            const heading = node('div', undefined, 'ai-review-heading');
            heading.append(node('strong', labels[review.status] || review.status), node('span', when(review.created_at), 'td-dim'));
            card.append(heading);
            const evidence = review.evidence || {};
            if (evidence.window_start) {
                card.append(node('div', `${evidence.trades} lệnh đóng · ${evidence.wins} thắng · P&L ${evidence.net_pnl} · ${evidence.log_lines} dòng log lấy mẫu`, 'td-dim'));
                card.append(node('div', `${new Date(evidence.window_start).toLocaleString('vi-VN')} → ${new Date(evidence.window_end).toLocaleString('vi-VN')}`, 'td-dim'));
            }
            card.append(node('p', review.summary || (review.status === 'running' ? 'Đang phân tích…' : ''), 'ai-review-summary'));
            if (review.error) card.append(node('p', review.error, 'ai-review-summary text-red'));
            const changes = Object.entries(review.changes || {});
            if (changes.length) {
                const table = node('table');
                const header = node('tr');
                ['Tham số', 'Hiện tại lúc review', 'Đề xuất'].forEach(title => header.append(node('th', title)));
                const thead = node('thead'); thead.append(header); table.append(thead);
                const body = node('tbody');
                changes.forEach(([key, change]) => {
                    const row = node('tr');
                    [key, change.from, change.to].forEach(value => row.append(node('td', value)));
                    body.append(row);
                });
                table.append(body); card.append(table);
            }
            if (evidence.logs?.length || evidence.apply_logs) {
                const details = node('details');
                details.append(node('summary', 'Dữ liệu log đã ẩn thông tin nhạy cảm'));
                details.append(node('p', evidence.sampling || '', 'td-dim'));
                details.append(node('pre', (evidence.logs || []).join('\n') + (evidence.apply_logs ? '\nContainer reload:\n' + evidence.apply_logs : '')));
                card.append(details);
            }
            if (review.approved_at) card.append(node('p', 'Duyệt thủ công lúc ' + when(review.approved_at), 'td-dim'));
            if (review.status === 'applied') card.append(node('p', 'Đã lưu cấu hình và nạp lại container nếu bot đang chạy. Kiểm tra trạng thái đăng nhập tại Bots.', 'td-dim'));
            if (['pending', 'apply_failed'].includes(review.status)) {
                const actions = node('div', undefined, 'ai-review-actions');
                const approve = node('button', review.status === 'apply_failed' ? 'Thử nạp lại tham số đã duyệt' : 'Duyệt & áp dụng · nạp lại bot', 'log-btn ai-review-approve');
                approve.type = 'button'; approve.disabled = saving;
                approve.addEventListener('click', () => act(review, 'approve'));
                const reject = node('button', review.status === 'apply_failed' ? 'Đóng lỗi · giữ cấu hình đã lưu' : 'Từ chối', 'log-btn');
                reject.type = 'button'; reject.disabled = saving;
                reject.addEventListener('click', () => act(review, 'reject'));
                actions.append(approve, reject); card.append(actions);
            }
            list.append(card);
        });
    }
    async function refresh() {
        if (fetching || saving) return;
        fetching = true;
        try {
            const selected = el('bot').value;
            data = await request(selected ? '?bot_name=' + encodeURIComponent(selected) : '');
            el('bot').replaceChildren();
            data.bots.forEach(bot => {
                const option = node('option', `${bot.name} · ${bot.symbol} ${bot.period}`);
                option.value = bot.name; el('bot').append(option);
            });
            if (data.bots.some(bot => bot.name === selected)) el('bot').value = selected;
            if (!data.bots.length) {
                const empty = node('option', 'Không có bot hỗ trợ');
                empty.value = ''; el('bot').append(empty);
            }
            if (!loaded || !dirty) scheduleForm(); else nextRun();
            loaded = true;
            buttons(); renderReviews();
        } catch (error) { el('status').textContent = error.message; }
        finally { fetching = false; }
    }
    async function act(review, action) {
        if (saving) return;
        saving = true; buttons(); renderReviews();
        el('status').textContent = action === 'approve' ? 'Đang áp dụng, vui lòng chờ…' : 'Đang lưu quyết định…';
        try {
            const result = await request(`/${review.id}/${action}`, 'POST', action === 'approve' ? {confirm: true} : {});
            el('status').textContent = labels[result.status] || 'Đã xử lý.';
        } catch (error) { el('status').textContent = error.message; }
        finally { saving = false; await refresh(); }
    }
    function formValues() {
        const interval_hours = Number(el('interval').value);
        const lookback_hours = Number(el('lookback').value);
        if (!Number.isInteger(interval_hours) || interval_hours < 1 || interval_hours > 168 || !Number.isInteger(lookback_hours) || lookback_hours < 1 || lookback_hours > 720) throw new Error('Chu kỳ phải là số nguyên 1–168 giờ; khoảng dữ liệu 1–720 giờ.');
        return {bot_name: el('bot').value, enabled: el('enabled').checked, interval_hours, lookback_hours};
    }
    async function submit(run) {
        if (saving || !loaded || !el('bot').value) return;
        try {
            const values = formValues(); saving = true; buttons();
            if (run) await request('/run', 'POST', {bot_name: values.bot_name, lookback_hours: values.lookback_hours});
            else { await request('/schedule', 'PUT', values); dirty = false; }
            el('status').textContent = run ? 'Đã xếp hàng review. Kết quả sẽ tự cập nhật.' : 'Đã lưu lịch review.';
        } catch (error) { el('status').textContent = error.message; }
        finally { saving = false; await refresh(); }
    }
    el('bot').addEventListener('change', () => { scheduleForm(); renderReviews(); refresh(); });
    ['interval', 'lookback', 'enabled'].forEach(id => el(id).addEventListener('input', () => { dirty = true; }));
    el('refresh').addEventListener('click', refresh);
    el('save').addEventListener('click', () => submit(false));
    el('run').addEventListener('click', () => submit(true));
    buttons();
    // Fetch on entering the AI view; polling never writes a schedule or approves a proposal.
    new MutationObserver(() => { if (document.getElementById('view-decisions').classList.contains('active')) refresh(); })
        .observe(document.getElementById('view-decisions'), {attributes: true, attributeFilter: ['class']});
    setInterval(() => { if (!document.hidden && document.getElementById('view-decisions').classList.contains('active')) refresh(); }, 10000);
})();
