// Прогон узлов Code из estimate_n8n.json с подставными данными. Запуск: node validate_workflow.mjs
import { readFileSync } from 'node:fs';

const wf = JSON.parse(readFileSync(new URL('./estimate_n8n.json', import.meta.url), 'utf8'));
const results = [];
const ok = (name, cond, extra = '') => { results.push(Boolean(cond)); console.log((cond ? 'PASS ' : 'FAIL ') + name + (cond ? '' : '  ' + JSON.stringify(extra))); };
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;
const node = (name) => wf.nodes.find((n) => n.name === name);
const run = async (name, json, refs = {}, helpers = {}) => {
  const wrap = (j) => ({ first: () => ({ json: j }), item: { json: j } });
  const fn = new AsyncFunction('$json', '$', node(name).parameters.jsCode);
  return fn.call({ helpers }, json, (n) => wrap(refs[n]));
};

const names = wf.nodes.map((n) => n.name);
ok('все связи ведут на существующие узлы', Object.entries(wf.connections).every(([from, c]) => names.includes(from) && c.main.flat().every((l) => names.includes(l.node))));
ok('все узлы, кроме триггера, достижимы', names.slice(1).every((n) => Object.values(wf.connections).some((c) => c.main.flat().some((l) => l.node === n))));
ok('идентификаторы подключений пустые', wf.nodes.every((n) => Object.values(n.credentials || {}).every((c) => c.id === '' && c.name === '')));
ok('нет webhookId и instanceId', !JSON.stringify(wf).match(/webhookId|instanceId/));
ok('данные выполнений не сохраняются', wf.settings.saveDataSuccessExecution === 'none' && wf.settings.saveDataErrorExecution === 'none');
ok('ссылки $(...) указывают на существующие узлы', [...JSON.stringify(wf).matchAll(/\$\('([^']+)'\)/g)].every((m) => names.includes(m[1])));

const msg = (extra, type = 'private') => ({ update_id: 5, message: { chat: { id: 7, type }, ...extra } });
const route = async (u) => (await run('Route', u))[0]?.json;
let r = await route(msg({ photo: [{ file_id: 'S', file_size: 10 }, { file_id: 'L', file_size: 1000 }] }));
ok('фото: берется самый крупный размер', r.kind === 'photo' && r.fileId === 'L', r);
r = await route(msg({ voice: { file_id: 'V', file_size: 1000, duration: 48 } }));
ok('голосовое', r.kind === 'voice' && r.fileId === 'V', r);
r = await route(msg({ voice: { file_id: 'V', file_size: 1000, duration: 900 } }));
ok('слишком длинное голосовое не берется', r.kind === 'help', r);
r = await route(msg({ photo: [{ file_id: 'B', file_size: 25000000 }] }));
ok('файл больше 20 МБ не берется', r.kind === 'help', r);
r = await route(msg({ text: 'ротбанд 30 мешков' }));
ok('текстовая заявка', r.kind === 'text' && r.text === 'ротбанд 30 мешков', r);
r = await route(msg({ text: '/fix 12  3 31550  20' }));
ok('команда /fix', r.kind === 'fix' && r.text === '12 3 31550 20', r);
r = await route(msg({ text: '/start' }));
ok('прочие команды это подсказка', r.kind === 'help', r);
r = await route(msg({ document: { file_id: 'D' } }));
ok('документ не принимается', r.kind === 'help', r);
ok('групповой чат игнорируется', (await run('Route', msg({ text: 'x' }, 'group'))).length === 0);
const cb = (data, from = 7) => ({ update_id: 6, callback_query: { id: 'q', data, from: { id: from }, message: { chat: { id: 7, type: 'private' } } } });
r = await route(cb('m:ok:12:3'));
ok('кнопка строки', r.type === 'callback' && r.action === 'ok' && r.requestId === 12 && r.lineNo === 3, r);
ok('чужая кнопка и мусор игнорируются', (await run('Route', cb('m:ok:12:3', 8))).length === 0 && (await run('Route', cb('m:pay:1:1'))).length === 0);

const refs = { 'Route': { kind: 'voice', text: '' }, 'Handle Message': { state: { request_id: 44 } } };
r = (await run('Build Intake', {}, refs, { getBinaryDataBuffer: async () => Buffer.from('abc') }))[0].json;
ok('файл уходит в base64', r.requestId === 44 && r.body.b64 === 'YWJj' && r.body.kind === 'voice', r);
r = (await run('Build Intake', {}, refs, { getBinaryDataBuffer: async () => { throw new Error('x'); } }))[0].json;
ok('нескачанный файл не оставляет заявку без ответа', r.body.kind === 'broken' && r.requestId === 44, r);
r = (await run('Build Intake', {}, { ...refs, 'Route': { kind: 'text', text: 'клопы 1000' } }))[0].json;
ok('текст уходит без файла', r.body.text === 'клопы 1000' && !r.body.b64, r);
r = await run('Split Messages', { messages: [{ chat_id: 1, text: 'a' }, { chat_id: 2, text: 'b' }] });
ok('сообщения разложены по элементам', r.length === 2 && r[1].json.body.chat_id === 2, r);
ok('нет сообщений: ничего не отправляется', (await run('Split Messages', { messages: [] })).length === 0);

console.log('\n' + results.filter(Boolean).length + '/' + results.length);
process.exit(results.every(Boolean) ? 0 : 1);
