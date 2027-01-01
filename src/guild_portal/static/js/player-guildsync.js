// GuildSync upload keys inside Player Manager.
'use strict';

window.playerGuildSync = (() => {
    const playerFilter = document.getElementById('guildsync-player-filter');
    const scopeFilter = document.getElementById('guildsync-scope-filter');
    let data = null;
    let openPlayer = null;
    let pairing = null;
    let requestNumber = 0;

    function status(device) {
        if (device.revoked_at) return 'Revoked';
        if (device.paired_at) return 'Active';
        if (device.pairing_expired) return 'Expired';
        return 'Pending';
    }

    function live(device) {
        return ['Active', 'Pending'].includes(status(device));
    }

    function guild(row) {
        if (!row.guild_name) return 'All assigned guilds';
        const game = row.game === 'retail' ? 'Retail' : 'Forever';
        const location = row.realm_slug || row.ruleset.toUpperCase();
        return row.guild_name + ' (' + game + ' / ' + row.region.toUpperCase() + ' / ' + location + ')';
    }

    function when(value) {
        return value ? new Date(value).toLocaleString() : '—';
    }

    function badge(state) {
        const tone = state === 'Active' ? 'pm-badge--ok' : state === 'Pending' ? 'pm-badge--warn' : 'pm-guildsync-muted';
        return `<span class="pm-badge ${tone}">${state}</span>`;
    }

    function button(player) {
        const devices = data?.installations.filter(d => d.assigned_player_id === player.id) || [];
        const state = devices.some(d => status(d) === 'Active') ? 'Active' :
            devices.some(d => status(d) === 'Pending') ? 'Pending' : 'No key';
        const tone = state === 'Active' ? 'pm-badge--ok' : state === 'Pending' ? 'pm-badge--warn' : 'pm-guildsync-muted';
        return `<button type="button" class="pm-badge ${tone} pm-guildsync-toggle"
            data-guildsync-action="toggle" data-player="${player.id}" aria-expanded="${openPlayer === player.id}"
            aria-controls="pm-guildsync-panel-${player.id}">Upload Key ${openPlayer === player.id ? '▴' : '▾'}</button>
            <span class="pm-guildsync-state">${state}</span>`;
    }

    function keyRow(device, unassigned = false) {
        const names = device.scope_keys?.length
            ? data.scopes.filter(s => device.scope_keys.includes(s.scope_key)).map(guild).join(', ')
            : guild(device);
        return `<div class="pm-guildsync-device">
            <div class="pm-guildsync-device-heading">
                <strong>${escHtml(names)}</strong> ${badge(status(device))}
                <button class="btn btn-danger btn-sm" type="button"
                    data-guildsync-action="revoke" data-device="${escAttr(device.id)}">Revoke Key</button>
            </div>
            ${unassigned ? `<div class="pm-reg-panel__row"><span class="pm-reg-panel__label">Issued</span><span>${escHtml(when(device.created_at))} · ${escHtml(device.id.slice(-8))}</span></div>` : ''}
            <div class="pm-reg-panel__row"><span class="pm-reg-panel__label">Last upload</span><span>${escHtml(when(device.last_upload_at))}</span></div>
            ${status(device) === 'Pending' ? `<div class="pm-reg-panel__row"><span class="pm-reg-panel__label">Code expires</span><span>${escHtml(when(device.pairing_expires_at))}</span></div>` : ''}
        </div>`;
    }

    function pendingCode(playerId) {
        if (!pairing || pairing.playerId !== playerId) return null;
        const key = data?.installations.find(d => d.assigned_player_id === playerId &&
            pairing.code.startsWith(d.id.replaceAll('-', '') + '.'));
        return key && status(key) === 'Pending' && Date.parse(key.pairing_expires_at) > Date.now()
            ? pairing.code : null;
    }

    function panel(player) {
        const id = player.id;
        if (openPlayer !== id) return '';
        if (!data) return `<div id="pm-guildsync-panel-${id}" class="pm-reg-panel">GuildSync data is unavailable. Use Refresh below.</div>`;
        const keys = data.installations.filter(d => d.assigned_player_id === id && live(d));
        const scopes = data.scopes;
        const available = data.installations.filter(d =>
            d.assigned_player_id == null && live(d));
        const code = pendingCode(id);

        return `<div id="pm-guildsync-panel-${id}" class="pm-reg-panel pm-guildsync-player">
            ${keys.length ? keys.map(d => keyRow(d)).join('') : '<p class="pm-reg-panel__none">No upload key assigned.</p>'}
            ${code ? `<div class="pm-guildsync-code">
                <label for="guildsync-code-${id}">Pairing code</label>
                <input class="form-control" id="guildsync-code-${id}" value="${escAttr(code)}" readonly autocomplete="off" spellcheck="false">
                <div class="pm-guildsync-form-row">
                    <button class="btn btn-secondary btn-sm" type="button" data-guildsync-action="copy" data-player="${id}">Copy code</button>
                </div>
            </div>` : ''}
            ${data.enabled && scopes.length && !keys.length ? `<form class="pm-guildsync-form" data-guildsync-form="issue" data-player="${id}">
                <fieldset>
                    <legend>Guilds included in this pairing</legend>
                    ${scopes.map(s => `<label class="pm-guildsync-form-row">
                        <input type="checkbox" name="scope_keys" value="${escAttr(s.scope_key)}"${scopes.length === 1 ? ' checked' : ''}>
                        ${escHtml(guild(s))}
                    </label>`).join('')}
                </fieldset>
                <button class="btn btn-primary btn-sm" type="submit">Generate Key</button>
            </form>` : (!data.enabled || !data.scopes.length)
                ? `<p class="pm-reg-panel__none">${data.enabled ? 'Configure a guild before issuing keys.' : 'Upload endpoint is disabled.'}</p>` : ''}
            ${available.length && !keys.length ? `<form class="pm-guildsync-form" data-guildsync-form="assign" data-player="${id}">
                <label for="guildsync-assign-${id}">Assign existing key</label>
                <select class="form-control" id="guildsync-assign-${id}" name="installation_id" required>
                    <option value="">Select unassigned key</option>
                    ${available.map(d => `<option value="${escAttr(d.id)}">${escHtml(guild(d))} — ${escHtml(when(d.created_at))} · ${escHtml(d.id.slice(-8))}</option>`).join('')}
                </select>
                <button class="btn btn-secondary btn-sm" type="submit">Assign Key</button>
            </form>` : ''}
        </div>`;
    }

    function renderSummary() {
        const active = data.installations.filter(d => status(d) === 'Active').length;
        const pending = data.installations.filter(d => status(d) === 'Pending').length;
        document.getElementById('guildsync-summary').innerHTML =
            `<div><span class="pm-count">Active keys</span><strong>${active}</strong></div>
            <div><span class="pm-count">Awaiting pairing</span><strong>${pending}</strong></div>` +
            data.scopes.map(s => `<div><span class="pm-count">${escHtml(guild(s))}</span>
                <strong>${s.latest_received ?? '—'}</strong> notes in latest upload
                <span class="pm-count">${escHtml(when(s.latest_completed))}</span></div>`).join('');

        const unassigned = data.installations.filter(d => d.assigned_player_id == null && live(d));
        document.getElementById('guildsync-unassigned').innerHTML = unassigned.length ?
            `<details class="pm-match-panel"><summary class="pm-match-summary">
                <span class="pm-match-summary__title">Unassigned keys (${unassigned.length})</span>
                <span class="pm-match-summary__hint">Assign a key from a player card</span>
            </summary><div class="pm-guildsync-unassigned">${unassigned.map(d => keyRow(d, true)).join('')}</div></details>` : '';
    }

    function renderRosters() {
        const root = document.getElementById('guildsync-rosters');
        root.innerHTML = (data.rosters || []).map(roster => {
            const label = roster.status === 'held' ? 'Held · ' + roster.reason.replaceAll('_', ' ')
                : roster.observed_at ? 'Imported ' + when(roster.observed_at) : 'Awaiting first import';
            return `<div class="pm-guildsync-device">
                <div class="pm-guildsync-device-heading">
                    <strong>${escHtml(guild(roster))}</strong>
                    <span class="pm-count">${escHtml(label)}</span>
                    <button class="btn btn-secondary btn-sm" type="button" data-guildsync-action="roster-refresh"
                        data-scope="${escAttr(roster.scope_key)}">Refresh API roster</button>
                    <button class="btn btn-secondary btn-sm" type="button" data-guildsync-action="roster-view"
                        data-scope="${escAttr(roster.scope_key)}">View roster</button>
                </div>
                <span>${roster.members} roster members · ${roster.verified} verified · ${roster.members - roster.verified} unresolved</span>
                <div class="pm-guildsync-table" data-roster-members aria-live="polite"></div>
            </div>`;
        }).join('');
    }

    async function viewRoster(scope, control) {
        const panel = control.closest('.pm-guildsync-device').querySelector('[data-roster-members]');
        control.disabled = true;
        try {
            const path = '/admin/players/guildsync/rosters/' + encodeURIComponent(scope);
            const response = await fetch(path, {cache: 'no-store'});
            if (!response.ok) throw new Error('API roster is unavailable.');
            const body = await response.json();
            const rows = body.data.map(row => `<tr><td>${escHtml(row.character_name)}</td>
                <td>${escHtml(row.realm_slug || '—')}</td><td>${row.roster_rank}</td>
                <td>${escHtml(row.player_name || row.ownership)}</td>
                <td>${escHtml(when(row.ownership_verified_at))}</td></tr>`).join('');
            panel.innerHTML = rows ? `<table class="table"><thead><tr><th>Character</th><th>Realm</th>
                <th>Guild rank</th><th>Ownership</th><th>Verified at</th></tr></thead><tbody>${rows}</tbody></table>`
                : '<p class="pm-reg-panel__none">No Blizzard roster imported for this guild.</p>';
        } catch {
            panel.textContent = 'API roster is unavailable.';
        } finally {
            control.disabled = false;
        }
    }

    function renderActivity() {
        const labels = {issued: 'Key generated', assigned: 'Key assigned', paired: 'Paired', revoked: 'Revoked', upload: 'Upload', failed: 'Upload failed'};
        const rows = data.activity.map(e => {
            const result = e.event_type === 'upload'
                ? `${e.received} received · ${e.unmatched} unmatched${e.detail === 'replay' ? ' · Replay' : ''}`
                : e.detail || (e.actor_name ? 'By ' + e.actor_name : '—');
            return `<tr><td>${escHtml(when(e.occurred_at))}</td>
                <td>${escHtml(e.player_name || (e.player_id ? 'Player ' + e.player_id : 'Unassigned'))}</td>
                <td>${escHtml(guild(e))}</td><td>${escHtml(labels[e.event_type] || e.event_type)}</td>
                <td class="${e.event_type === 'failed' ? 'pm-guildsync-error' : ''}">${escHtml(result)}
                    ${e.receipt_id ? `<div class="pm-count">Receipt ${e.receipt_id}</div>` : ''}</td></tr>`;
        }).join('');
        document.getElementById('guildsync-log').innerHTML = rows ?
            `<table class="table"><thead><tr><th>Time</th><th>Player</th><th>Guild</th><th>Activity</th><th>Result</th></tr></thead><tbody>${rows}</tbody></table>` :
            '<p class="pm-reg-panel__none">No activity for these filters.</p>';
    }

    function renderNotes() {
        document.getElementById('guildsync-notes').innerHTML = data.scopes.map(s => {
            const notes = data.observations.filter(n => n.scope_key === s.scope_key);
            const rows = notes.map(n => `<tr><td>${escHtml(n.display_name || n.character_key)}</td><td class="pm-guildsync-note">${escHtml(n.public_note)}</td>
                <td>${escHtml(when(n.exported_at))}</td></tr>`).join('');
            return `<details class="pm-match-panel"><summary class="pm-match-summary">
                <span class="pm-match-summary__title">${escHtml(guild(s))} — ${notes.length} captured notes</span>
            </summary><div class="pm-guildsync-table">${rows ?
                `<table class="table"><thead><tr><th>Character</th><th>Public note</th><th>Captured</th></tr></thead><tbody>${rows}</tbody></table>` :
                '<p class="pm-reg-panel__none">No captured notes.</p>'}</div></details>`;
        }).join('');
    }

    function updateFilters() {
        const selectedPlayer = playerFilter.value;
        const selectedScope = scopeFilter.value;
        playerFilter.innerHTML = '<option value="">All players</option><option value="0">Unassigned</option>' +
            players.map(p => `<option value="${p.id}">${escHtml(p.display_name || p.discord_username || 'Player ' + p.id)}</option>`).join('');
        scopeFilter.innerHTML = '<option value="">All guilds</option>' +
            data.scopes.map(s => `<option value="${escAttr(s.scope_key)}">${escHtml(guild(s))}</option>`).join('');
        playerFilter.value = selectedPlayer;
        scopeFilter.value = selectedScope;
    }

    async function refresh() {
        const request = ++requestNumber;
        const params = new URLSearchParams();
        if (playerFilter.value) params.set('player_id', playerFilter.value);
        if (scopeFilter.value) params.set('scope_key', scopeFilter.value);
        try {
            const response = await fetch('/admin/players/guildsync?' + params, {cache: 'no-store'});
            const body = await response.json();
            if (request !== requestNumber) return;
            if (!response.ok || !body.ok) throw new Error(body.error || body.detail || 'GuildSync activity unavailable.');
            data = body.data;
            updateFilters();
            renderSummary();
            renderRosters();
            renderActivity();
            renderNotes();
            renderPlayers();
        } catch (error) {
            if (request === requestNumber) {
                document.getElementById('guildsync-summary').textContent = 'GuildSync activity could not be loaded. Use Refresh.';
            }
        }
    }

    async function submit(path, fields, control) {
        control.disabled = true;
        try {
            const response = await fetch(path, {method: 'POST', body: fields, cache: 'no-store'});
            const body = await response.json();
            if (!response.ok || !body.ok) throw new Error(body.error || body.detail || 'GuildSync action failed.');
            return body.data;
        } catch (error) {
            showStatus(error.message, 'error');
            return null;
        } finally {
            control.disabled = false;
        }
    }

    document.addEventListener('click', async event => {
        const action = event.target.closest('[data-guildsync-action]');
        if (!action) return;
        event.stopPropagation();
        const {guildsyncAction: kind, player, device} = action.dataset;
        if (kind === 'toggle') {
            const next = Number(player);
            openPlayer = openPlayer === next ? null : next;
            pairing = null;
            renderPlayers();
        } else if (kind === 'copy') {
            const code = pendingCode(Number(player));
            if (!code) {
                pairing = null;
                renderPlayers();
                showStatus('This pairing code is no longer available.', 'error');
                return;
            }
            try {
                await navigator.clipboard.writeText(code);
                showStatus('Pairing code copied.', 'success');
            } catch {
                document.getElementById('guildsync-code-' + player)?.select();
                showStatus('Select and copy the pairing code.', 'success');
            }
        } else if (kind === 'roster-refresh') {
            const path = '/admin/players/guildsync/rosters/' + encodeURIComponent(action.dataset.scope);
            const result = await submit(path, new URLSearchParams(), action);
            if (result) {
                if (result.status === 'accepted') {
                    showStatus(`Imported ${result.members} roster members.`, 'success');
                } else {
                    showStatus('Roster held · ' + result.reason.replaceAll('_', ' '), 'error');
                }
                await refresh();
            }
        } else if (kind === 'roster-view') {
            await viewRoster(action.dataset.scope, action);
        } else if (kind === 'revoke') {
            if (!window.confirm('Revoke this upload key?')) return;
            if (await submit('/admin/players/guildsync/' + encodeURIComponent(device) + '/revoke', new URLSearchParams(), action)) {
                pairing = null;
                showStatus('Upload key revoked.', 'success');
                await refresh();
            }
        }
    });

    document.addEventListener('submit', async event => {
        const form = event.target.closest('[data-guildsync-form]');
        if (!form) return;
        event.preventDefault();
        const id = Number(form.dataset.player);
        const kind = form.dataset.guildsyncForm;
        const fields = new FormData(form);
        if (kind === 'issue' && !fields.has('scope_keys')) {
            showStatus('Select at least one guild for this pairing.', 'error');
            return;
        }
        const result = await submit('/admin/players/' + id + '/guildsync/' + kind,
            new URLSearchParams(fields), form.querySelector('button[type="submit"]'));
        if (!result) return;
        if (kind === 'issue') {
            pairing = {playerId: id, code: result.pairing_code};
            showStatus('Pairing code generated.', 'success');
        } else {
            showStatus('Upload key assigned.', 'success');
        }
        await refresh();
    });

    document.getElementById('guildsync-refresh').addEventListener('click', refresh);
    playerFilter.addEventListener('change', refresh);
    scopeFilter.addEventListener('change', refresh);
    return {button, panel, refresh};
})();
