// Run with: node --test tablet/web/tablet.test.mjs (the tablet's pure ES5 logic, no DOM).
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { Keyboard, withUnit } = require('./kb.js');
const { ConfirmTap, Backoff, Store, SendQueue, dummyUrl, newCount, shouldJump, shownKey, appyLine,
  Zoom } = require('./logic.js');

const UNITS = ['mm', 'cm', 'm', '°', 'mA', 'A', 'Ω'];

test('typing, shift once and caps lock (ATLAS keyboard)', () => {
  const k = new Keyboard(UNITS);
  k.reset('', 'text', true, 100);
  k.press('shift', 0); k.press('h', 10); k.press('i', 20);
  assert.equal(k.text, 'Hi');
  k.press('shift', 1000); k.press('shift', 1200);
  k.press('o', 1300); k.press('k', 1400);
  assert.equal(k.text, 'HiOK');
  k.press('shift', 3000); k.press('x', 3100);
  assert.equal(k.text, 'HiOKx');
});

test('space, enter, backspace and the length cap', () => {
  const k = new Keyboard(UNITS);
  k.reset('', 'text', true, 5);
  k.press('space', 0);
  assert.equal(k.text, '');
  k.press('a', 0); k.press('space', 0); k.press('space', 0);
  assert.equal(k.text, 'a ');
  k.press('enter', 0); k.press('b', 0); k.press('c', 0); k.press('d', 0);
  assert.equal(k.text, 'a \nbc');
  k.press('bksp', 0);
  assert.equal(k.text, 'a \nb');
  const one = new Keyboard(UNITS);
  one.reset('412', 'number', false, 200);
  assert.equal(one.press('enter', 0), 'done');
  assert.equal(one.press('hide', 0), 'hide');
});

test('unit chips replace the unit, never stack', () => {
  assert.equal(withUnit('412', 'mm', UNITS), '412 mm');
  assert.equal(withUnit('412 mm', 'cm', UNITS), '412 cm');
  assert.equal(withUnit('', 'mm', UNITS), '');
});

test('DELETE needs a second tap within 2 s', () => {
  const c = new ConfirmTap(2000);
  assert.equal(c.tap(0), 'armed');
  assert.equal(c.expired(2001), true);
  assert.equal(c.tap(2500), 'armed');
  assert.equal(c.tap(3000), 'confirmed');
});

test('backoff', () => {
  const b = new Backoff();
  assert.deepEqual([b.fail(), b.fail(), b.fail(), b.fail(), b.fail(), b.fail()],
                   [2000, 4000, 8000, 16000, 30000, 30000]);
  assert.equal(b.failing(), true);
  b.ok();
  assert.equal(b.failing(), false);
});

function memory() {
  const m = new Map();
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)),
           removeItem: (k) => m.delete(k) };
}

test('the send queue survives a reload, in order; broken storage falls back', () => {
  const s = new Store(memory());
  const q = new SendQueue(s, 'q');
  q.push({ kind: 'note', text: 'a' });
  q.push({ kind: 'answer', id: 'r-1' });
  const again = new SendQueue(s, 'q');
  assert.equal(again.size(), 2);
  assert.equal(again.peek().text, 'a');
  const broken = new Store({ getItem() { throw new Error('x'); }, setItem() { throw new Error('y'); } });
  assert.equal(broken.get('k', 7), 7);
  assert.equal(broken.set('k', 1), false);
  assert.deepEqual(new SendQueue(new Store(null), 'q').items, []);
  const junk = memory(); junk.setItem('q', '"text"');
  assert.deepEqual(new SendQueue(new Store(junk), 'q').items, []);
});

test('the DUMMY link works without Appy (made from the page address)', () => {
  const loc = { protocol: 'http:', hostname: '192.168.0.200', host: '192.168.0.200:8003' };
  assert.equal(dummyUrl(loc, null),
               'http://192.168.0.200:8080/?home=http%3A%2F%2F192.168.0.200%3A8003%2Ftablet');
  assert.equal(dummyUrl(loc, 'http://x:8080/?home=y'), 'http://x:8080/?home=y');
});

test('N new counts what came after the item last seen', () => {
  const shown = [{ id: 'c' }, { id: 'b' }, { id: 'a' }];
  assert.equal(newCount(shown, 'c'), 0);
  assert.equal(newCount(shown, 'a'), 2);
  assert.equal(newCount(shown, null), 3);
  assert.equal(newCount(shown, 'gone'), 3);
  assert.equal(newCount([], 'x'), 0);
});

test('jump to SHOWN only for something new seen live on HOME or APPY', () => {
  assert.equal(shouldJump(undefined, 'b', 'home'), false);   // first state after a load
  assert.equal(shouldJump('a', 'b', 'home'), true);
  assert.equal(shouldJump('a', 'b', 'appy'), true);
  assert.equal(shouldJump(null, 'b', 'appy'), true);         // the very first item
  assert.equal(shouldJump('a', 'a', 'home'), false);
  assert.equal(shouldJump('a', 'b', 'pair'), false);
  assert.equal(shouldJump('a', null, 'home'), false);
});

test('the newest key survives midnight and changes when an item is shown again', () => {
  const before = { id: 's-1', when: '23:59', shown_seq: 7 };
  const after = { id: 's-1', when: '12-12 23:59', shown_seq: 7 };   // the same, past midnight
  assert.equal(shownKey(before), shownKey(after));
  assert.equal(shouldJump(shownKey(before), shownKey(after), 'home'), false);
  const again = { id: 's-1', when: '00:05', shown_seq: 9 };          // shown again
  assert.notEqual(shownKey(again), shownKey(before));
  assert.equal(shouldJump(shownKey(before), shownKey(again), 'home'), true);
  assert.equal(shownKey(null), null);
  assert.equal(shownKey(undefined), null);
});

test("the APPY tile's line", () => {
  assert.equal(appyLine(null, false, 3), 'can’t reach Appy');
  assert.equal(appyLine({ appy: { label: 'idle' } }, true, 0), 'idle');
  assert.equal(appyLine({ appy: { label: 'thinking' } }, true, 2), 'thinking · 2 new');
  assert.equal(appyLine(null, true, 0), 'connecting');
});

test('zoom: fitted and centred, pinch keeps the point, pan stays on the image', () => {
  const z = new Zoom(1000, 500);
  z.setImage(2000, 500);               // fits as 1000 x 250, centred vertically
  assert.deepEqual([z.fw, z.fh, z.x, z.y], [1000, 250, 0, 125]);
  z.zoomAt(2, 500, 250);               // the centre stays the centre
  assert.deepEqual([z.scale, z.x, z.y], [2, -500, 0]);
  z.pan(10000, 0);
  assert.equal(z.x, 0);                // never past the left edge
  z.pan(-10000, 0);
  assert.equal(z.x, -1000);            // nor the right
  z.zoomAt(10, 0, 0);
  assert.equal(z.scale, Zoom.MAX);
  z.toggle(0, 0);
  assert.equal(z.scale, 1);
  assert.equal(z.zoomed(), false);
  z.toggle(500, 250);
  assert.equal(z.scale, 2.5);
  z.zoomAt(0.2, 0, 0);
  assert.equal(z.scale, 1);
  assert.deepEqual([z.x, z.y], [0, 125]);
});
