import {readFileSync} from 'node:fs';
import {tr as t, origin, identify} from './state.mjs';

const css = readFileSync(new URL('./views.css', import.meta.url), 'utf8');
const esc = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const local = new Intl.DateTimeFormat('zh-CN', {
  timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hourCycle:'h23'
});
const time = v => `<time datetime="${new Date(v*1000).toISOString()}">${local.format(v*1000)}</time>`;
const nonceField = n => `<input type="hidden" name="nonce" value="${esc(n)}">`;
const paths = {
  laptop:'M4 16V5h16v11M2 19h20M10 16h4',
  lock:'M6 10h12v10H6zM8 10V7a4 4 0 0 1 8 0v3M12 14v2',
  arrow:'M4 12h16m-6-6 6 6-6 6',
  plus:'M5 12h14M12 5v14',
  user:'M4 20a8 7 0 0 1 16 0M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  external:'M6 18 18 6M7 6h11v11'
};
function icon(kind) {
  return `<svg class="icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[kind]}"/></svg>`;
}

// A small cable runs from the terminal to Xiaobei. No assets, scripts or external requests.
const pairing = `<svg class="pairing" aria-hidden="true" viewBox="0 0 174 86" fill="none" stroke="#172d3a" stroke-linecap="round" stroke-linejoin="round" stroke-width="2.6">
  <ellipse cx="43" cy="72" rx="36" ry="3" fill="#e1e9e9" stroke="none"/>
  <ellipse cx="135" cy="72" rx="29" ry="3" fill="#e1e9e9" stroke="none"/>
  <path d="M66 54C110 75 110 30 88 36C72 40 95 65 117 45" stroke="#00806e" stroke-dasharray="3 5"/>
  <g transform="rotate(-6 40 48)">
    <rect x="11" y="23" width="56" height="39" rx="5" fill="#fff"/>
    <rect x="16" y="28" width="46" height="29" rx="2" fill="#203849" stroke="none"/>
    <path d="m27 36 7 6-7 6m12-1h10" stroke="#77f3cd" stroke-width="3"/>
    <path d="M5 61H73l-4 5H9z" fill="#d0e0e4"/><path d="M35 61h9" stroke="#fff"/>
  </g>
  <g transform="rotate(7 136 42)">
    <path d="M134 25V14"/><circle cx="134" cy="11" r="4" fill="#56e6b1"/>
    <rect x="104" y="35" width="62" height="18" rx="7" fill="#42d4a9"/>
    <rect x="110" y="22" width="50" height="41" rx="16" fill="#fafefd"/>
    <rect x="116" y="30" width="37" height="23" rx="10" fill="#1c3240"/>
    <path d="M128 39v5m11-5v5" stroke="#83fbd8" stroke-width="4"/>
    <path d="m100 15 5 5m5-12 2 6" stroke="#00806e"/>
  </g>
</svg>`;

function page(title, content, wide=false) {
  return `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta name="referrer" content="same-origin"><title>${esc(title)} · ${t.brand}</title>
    <style>${css}</style></head><body><main class="${wide?'wide':'sheet'}">${content}</main></body></html>`;
}

function heading(title, u) {
  return `<header><div><h1>${title}</h1>
    ${u?`<div class="identity">${icon('user')}<strong>${esc(u.name)}</strong><span>${t.roles[u.role]}</span></div>`:''}
    </div>${pairing}</header>`;
}

export const notice = msg => page(t.title, `${heading(t.noticeTitle)}
  <p role="alert">${esc(msg)}</p><a href="/codex/devices">${t.return} ${icon('arrow')}</a>`);

export function consent(u, nonce, url) {
  const options = t.levels.slice(0,u.role==='admin'?3:2).map(([title,details],i) =>
    `<label class="scope"><input type="radio" name="operations" value="${i}" ${i===0?'checked':''}>
      <span><strong>${title}</strong><small>${(i===0 && u.role!=='member'?t.tasks:details).split('\n').map(esc).join('<br>')}</small></span></label>`
  ).join('');
  return page(t.connect, `${heading(t.connect,u)}
    <form method="post" action="/codex/consent">
      ${nonceField(nonce)}
      <label for="label">${t.label}</label>
      <div class="name">${icon('laptop')}<input id="label" name="label" required maxlength="40"
        pattern=".*\\S.*" autocomplete="off" placeholder="${t.placeholder}"></div>
      <fieldset><legend>${t.grant}</legend><div class="scopes">${options}</div></fieldset>
      <div class="terms">${icon('lock')}<div>${t.hint}${t.billing}<br>${t.limit} · <a href="/codex/devices" target="_blank" rel="noopener noreferrer">${t.back}${icon('external')}</a></div></div>
      <div class="actions">
        <button formnovalidate name="decision" value="deny">${t.cancel}</button>
        <button class="primary" name="decision" value="allow">${t.allow} ${icon('arrow')}</button>
      </div>
    </form>
    <footer>${t.callback} <code>${esc(new URL(url).host)}</code></footer>`);
}

function deviceRow(d, nonce) {
  const user = identify(d);
  const scope = user?t.levels[user.media?2:user.personal?1:0][0]:t.stale;
  return `<article>
    <div class="machine">${icon('laptop')}<div><strong>${esc(d.label)}</strong><small>${esc(d.name)}</small></div></div>
    <span class="access${user?'':' expired'}">${scope}</span>
    <div class="seen"><small>${t.last}</small>${time(d.seen)}</div>
    <div class="end"><small>${t.end}</small>${time(d.expires)}</div>
    <details class="revoke"><summary>${t.revoke}</summary>
      <form method="post" action="/codex/remove">${nonceField(nonce)}
        <div><strong>${t.deviceQuestion}</strong><small>${esc(d.label)} · ${esc(d.name)} — ${t.tip}</small></div>
        <button name="id" value="${esc(d.id)}">${t.confirm}</button></form>
    </details>
  </article>`;
}

export function devices(u, rows, nonce, removed) {
  return page(t.title, `<nav><b>${t.brand} &nbsp;/&nbsp; Codex</b><a href="/work/">${t.work} ${icon('external')}</a></nav>
    <section>${heading(t.title,u)}
    ${removed?`<p role="status">${t.removed}</p>`:''}
    <div class="caption"><span>${u.role==='admin'?t.all:t.mine} · ${rows.length} ${t.unit}</span>${t.zone}</div>
    ${rows.length?`<div class="columns"><span>${t.deviceOwner}</span><span>${t.access}</span><span>${t.last}</span><span>${t.end}</span></div>
      ${rows.map(row=>deviceRow(row,nonce)).join('')}`:`<div class="empty"><strong>${t.none}</strong><small>${t.noneHelp}</small></div>`}
    <details class="add" ${rows.length?'':'open'}><summary>${icon('plus')}${t.devices}</summary>
      <p>${t.add}</p><code>codex mcp add xiaobei --url ${esc(origin)}/mcp</code><code>codex mcp login xiaobei</code>
    </details></section>`, true);
}
