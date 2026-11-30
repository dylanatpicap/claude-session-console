// Markdown rendering must not let transcript / file text create HTML attributes; raw URLs carry no token.
// Runs the page's real script against a do-nothing DOM. Run: node test_ui.js   (prints "ok")
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const html = fs.readFileSync(__dirname + '/session_console/static/index.html', 'utf8');
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join('\n');

// a value that is every DOM object at once: any property, call or `new` returns itself
const P = new Proxy(function () {}, {
  get: (t, k) => k === Symbol.toPrimitive ? () => '' : k === 'then' ? undefined : k === 'length' ? 0 : P,
  apply: () => P, construct: () => P, set: () => true,
});
const ctx = {document: P, location: {search: '', hash: '', hostname: 'h', href: ''}, navigator: P, history: P,
  localStorage: {getItem: () => null, setItem() {}, removeItem() {}}, matchMedia: () => ({matches: false, addEventListener() {}}),
  EventSource: function () { return P; }, Notification: P, fetch: () => new Promise(() => {}), setTimeout: () => 0,
  setInterval: () => 0, clearTimeout() {}, clearInterval() {}, requestAnimationFrame: () => 0, console, URL, URLSearchParams,
  addEventListener() {}, getComputedStyle: () => P, innerWidth: 1400};
ctx.window = ctx; ctx.self = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
vm.runInContext(js + '\n;globalThis.__t={esc,md,rawUrl,expandHome,state,taskSid,dropEcho};', ctx);
const {esc, md, rawUrl, expandHome, state, taskSid, dropEcho} = ctx.__t;

assert.strictEqual(esc(`"'<>&`), '&quot;&#39;&lt;&gt;&amp;');
// attribute names of every tag, read the way a browser does: name="value" pairs, values may contain anything but "
const attrNames = h => [...h.matchAll(/<[a-z][\w-]*((?:\s+[^\s=>"]+(?:="[^"]*")?)*)\s*\/?>/gi)]
  .flatMap(m => [...m[1].matchAll(/\s+([^\s=>"]+)(?:="[^"]*")?/g)].map(a => a[1].toLowerCase()));
const attrInjected = h => attrNames(h).some(n => /^on|^style$/.test(n));
for (const evil of [
  '![" onerror="alert(1)](https://x)',
  '[x](https://a.b"style="position:fixed"onmouseover="alert(1))',
  "![a' onerror='alert(1)](zz)",
  'see https://e.com/"onmouseover="alert(1) here',
]) assert(!attrInjected(md(evil)), 'attribute injected by: ' + evil + '\n -> ' + md(evil));
// a quoted URL still links to the URL itself, without the closing quote
assert(md('see "https://example.com/x" now').includes('href="https://example.com/x"'), md('see "https://example.com/x" now'));
assert(!rawUrl('/r', 'a.html').includes('token'));
// "~/" is the server's home, never /home/<hostname>
state.sessions = Object.assign(state.sessions || {}, {home: '/home/u'});
assert.strictEqual(expandHome('~/.claude/x.md'), '/home/u/.claude/x.md');
assert.strictEqual(expandHome('/abs/x'), '/abs/x');
// a task's session field: full id, session:// link, or a prefix naming exactly one listed session; else null (refused)
const A = '4ca2d5ca-b932-4ef0-8a99-e55c595629f0', B = '4cb00000-0000-0000-0000-000000000000';
Object.assign(state.sessions, {running: [{sessionId: A}], recent: [{sessionId: A}, {sessionId: B}]});
for (const [inp, out] of [['4ca2d5ca', A], ['4cb000', B], ['4ca2', null], ['4c0000', null], ['rm -rf', null], ['', ''],
                          ['session://' + B + '?ts=x', B], [A.toUpperCase(), A]])
  assert.strictEqual(taskSid(inp), out, inp);
// "sending…" copies: the CLI stores the text trimmed; slash commands come back as <command-name>
const pend = t => ({dataset: {echo: t}, gone: false, remove() { this.gone = true; }});
const fakeLog = ps => ({querySelectorAll: () => ps.filter(p => !p.gone)});
let ps = [pend('/rename X'), pend('xin chào  \n'), pend('b')];
dropEcho(fakeLog(ps), {role: 'user', text: 'xin chào'});
assert.deepStrictEqual(ps.map(p => p.gone), [false, true, false]);
dropEcho(fakeLog(ps), {role: 'user', meta: true, text: '<command-name>/rename</command-name>\n<command-args>X</command-args>'});
dropEcho(fakeLog(ps), {role: 'user', meta: true, text: '<system-reminder>hook</system-reminder>'});
assert.deepStrictEqual(ps.map(p => p.gone), [true, true, false]);
dropEcho(fakeLog(ps), {role: 'user', text: 'something the CLI rewrote'});  // no match: the oldest copy goes
assert.deepStrictEqual(ps.map(p => p.gone), [true, true, true]);
console.log('ok');
