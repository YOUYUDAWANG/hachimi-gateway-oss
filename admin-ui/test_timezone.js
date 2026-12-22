// Displayed times follow the viewer's timezone.
process.env.TZ = 'Asia/Shanghai';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(`${__dirname}/app.js`, 'utf8');

test('clock helpers use the local timezone', () => {
  const lines = source.split('\n').filter(l => /^const (clock|clockSec|date) = /.test(l));
  assert.equal(lines.length, 3);
  const { clock, clockSec, date } = Function(lines.join('\n') + '; return { clock, clockSec, date };')();
  const at = Date.UTC(2026, 11, 20, 15, 30, 5);
  assert.equal(clock(at), '23:30');
  assert.equal(clockSec(at), '23:30:05');
  assert.match(date(at), /12\/20 23:30/);
});
