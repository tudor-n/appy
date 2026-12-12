// Appy on the workbench tablet (4.5 piece 1), ported from ATLAS's tablet page: pairing, HOME with
// DUMMY (the arm UI) and APPY, and APPY's SHOWN (what Appy sent) and NOTES (typed here, copyable
// on the laptop; measurement requests at the top), with an in-page keyboard for all typing.
// Plain ES5 for the SM-T110's Android 4.2 WebKit: no modules, no fetch, no WebSocket (Appy is
// long-polled), and text only ever enters the page as text nodes (ATLAS rule 6).
(function () {
  'use strict';
  var L = window.AppyLogic, K = window.AppyKeyboard;
  var ls = null;
  try { ls = window.localStorage || null; } catch (e) { ls = null; }
  var store = new L.Store(ls);
  // What is being typed lives here first; storage is only its backup (it may be off or full).
  var drafts = {};
  function draft(key) { return drafts.hasOwnProperty(key) ? drafts[key] : store.get('appy.draft.' + key, ''); }
  function setDraft(key, text) { drafts[key] = text; store.set('appy.draft.' + key, text); }
  function dropDraft(key) { drafts[key] = ''; store.remove('appy.draft.' + key); }
  // One id per send, so a resend after a lost response is never written twice by Appy.
  function uid() { return new Date().getTime().toString(36) + Math.random().toString(36).slice(2, 10); }
  var queue = new L.SendQueue(store, 'appy.queue');
  var backoff = new L.Backoff();
  var DEVICE_NAME = 'Workbench tablet';
  // newest: the newest SHOWN id in the last state (undefined until the first one after a load)
  var S = { screen: 'boot', tab: store.get('appy.tab', 'shown'), state: null, version: 0, loop: 0,
            flushing: false, lastTouch: 0, keys: {}, reachable: true, newest: undefined,
            seen: store.get('appy.seen', null), idx: 0, pending: false };

  // -- DOM helpers: text nodes only, class swaps, writes skipped when unchanged -------------------
  function h(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.appendChild(document.createTextNode(String(text)));
    return e;
  }
  function at(e, x, y, w, hgt) {
    e.style.left = x + 'px'; e.style.top = y + 'px';
    if (w !== undefined) e.style.width = w + 'px';
    if (hgt !== undefined) e.style.height = hgt + 'px';
    return e;
  }
  function logo(name, x, y, size) {
    var m = document.getElementById('mk-' + name).cloneNode(true);
    m.removeAttribute('id');
    m.setAttribute('width', String(size)); m.setAttribute('height', String(size));
    var box = at(h('div', 'abs logo'), x, y, size, size);
    box.appendChild(m);
    return box;
  }
  function txt(e, s) { s = s === undefined || s === null ? '' : String(s); if (e._t !== s) { e._t = s; e.textContent = s; } }
  function hasCls(e, c) { return (' ' + e.className + ' ').indexOf(' ' + c + ' ') >= 0; }
  function cls(e, c, on) {
    if (on && !hasCls(e, c)) e.className = (e.className + ' ' + c).replace(/^\s+/, '');
    if (!on && hasCls(e, c)) e.className = (' ' + e.className + ' ').replace(' ' + c + ' ', ' ').replace(/^\s+|\s+$/g, '');
  }
  function clear(e) { while (e.firstChild) e.removeChild(e.firstChild); }
  function now() { return new Date().getTime(); }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function localClock() { var d = new Date(); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()); }

  // A tap: fires on a touch-up that didn't move, with no 300 ms click delay and no ghost click.
  // Mouse clicks work too, for testing on a PC.
  function onTap(e, fn) {
    var sx = 0, sy = 0, moved = false;
    e.addEventListener('touchstart', function (ev) {
      var t = ev.touches[0]; sx = t.clientX; sy = t.clientY; moved = false; S.lastTouch = now(); cls(e, 'down', true);
    }, false);
    e.addEventListener('touchmove', function (ev) {
      var t = ev.touches[0];
      if (Math.abs(t.clientX - sx) > 10 || Math.abs(t.clientY - sy) > 10) { moved = true; cls(e, 'down', false); }
    }, false);
    e.addEventListener('touchend', function (ev) {
      cls(e, 'down', false); S.lastTouch = now();
      if (!moved) { ev.preventDefault(); fn(ev); }
    }, false);
    e.addEventListener('touchcancel', function () { cls(e, 'down', false); }, false);
    e.addEventListener('click', function (ev) { if (now() - S.lastTouch > 800) fn(ev); }, false);
  }

  // A pane that scrolls by dragging (touchmove with preventDefault), never the page.
  function Scroller(view) {
    var self = this;
    this.view = view; this.inner = h('div', 'scroll'); view.appendChild(this.inner); this.y = 0;
    var y0 = 0, start = 0;
    view.addEventListener('touchstart', function (ev) { y0 = ev.touches[0].clientY; start = self.y; }, false);
    view.addEventListener('touchmove', function (ev) {
      ev.preventDefault();
      self.to(start + ev.touches[0].clientY - y0);
    }, false);
    view.addEventListener('mousewheel', function (ev) { self.to(self.y + (ev.wheelDelta > 0 ? 60 : -60)); }, false);
  }
  Scroller.prototype.to = function (y) {
    var min = Math.min(0, this.view.offsetHeight - this.inner.offsetHeight - 16);
    this.y = Math.max(min, Math.min(0, y));
    var v = 'translate3d(0,' + this.y + 'px,0)';
    this.inner.style.webkitTransform = v; this.inner.style.transform = v;
  };

  // -- talking to Appy (XHR; JSON both ways) ----------------------------------------------------
  function api(method, path, body, cb, timeoutMs) {
    var x = new XMLHttpRequest(), done = false;
    var timer = setTimeout(function () { if (!done) { done = true; try { x.abort(); } catch (e) {} cb(0, null); } },
                           timeoutMs || 15000);
    x.open(method, path, true);
    if (body !== null && body !== undefined) x.setRequestHeader('Content-Type', 'application/json');
    x.onreadystatechange = function () {
      if (x.readyState !== 4 || done) return;
      done = true; clearTimeout(timer);
      var data = null;
      try { data = x.responseText ? JSON.parse(x.responseText) : null; } catch (e) { data = null; }
      cb(x.status, data);
    };
    x.send(body !== null && body !== undefined ? JSON.stringify(body) : null);
    return x;
  }

  // -- the screens ------------------------------------------------------------------------------
  var root = document.getElementById('root');
  var scr = {};
  function screen(name) {
    var e = h('div', 'screen'); root.appendChild(e); scr[name] = e; return e;
  }
  function go(name) {
    S.screen = name;
    for (var k in scr) if (scr.hasOwnProperty(k)) cls(scr[k], 'on', k === name);
    if (name !== 'appy') kbClose();
    render();
  }
  function lockup(e, y) {
    e.appendChild(logo('appy', 40, y, 26));
    e.appendChild(at(h('div', 'abs wordmark mono', 'APPY'), 76, y));
  }

  // pairing
  var pair = { code: '' };
  (function () {
    var e = screen('pair');
    e.appendChild(at(h('div', 'abs label', 'Pair this tablet'), 40, 40));
    e.appendChild(at(h('div', 'abs', 'Type the code Appy gives you'), 40, 72)).style.fontSize = '26px';
    e.appendChild(at(h('div', 'abs dim', 'Say “pair the tablet” to Appy.'), 40, 118)).style.fontSize = '17px';
    pair.boxes = [];
    for (var i = 0; i < 6; i++) { var b = at(h('div', 'codebox mono'), 40 + i * 76, 210); e.appendChild(b); pair.boxes.push(b); }
    pair.msg = at(h('div', 'abs amber'), 40, 320, 500); pair.msg.style.fontSize = '17px'; e.appendChild(pair.msg);
    var back = at(h('div', 'btn', '‹ HOME'), 40, 512, 150); e.appendChild(back);
    onTap(back, function () { go('home'); });
    var keys = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'bksp', '0', 'pair'];
    for (var j = 0; j < keys.length; j++) {
      var k = keys[j], label = k === 'bksp' ? '⌫' : (k === 'pair' ? 'PAIR' : k);
      var key = at(h('div', 'key' + (k === 'pair' ? ' act sp' : (k === 'bksp' ? ' glyph' : '')), label),
                   600 + (j % 3) * 128, 120 + Math.floor(j / 3) * 92, 116);
      key.setAttribute('data-k', k); e.appendChild(key);
    }
    keyPad(e, function (k) {
      txt(pair.msg, '');
      if (k === 'bksp') pair.code = pair.code.slice(0, -1);
      else if (k === 'pair') doPair();
      else if (pair.code.length < 6) pair.code += k;
      render();
    });
  })();
  function doPair() {
    if (pair.code.length !== 6) { txt(pair.msg, 'The code has 6 digits.'); return; }
    txt(pair.msg, 'Pairing…');
    api('POST', '/api/tablet/pair', { code: pair.code, name: DEVICE_NAME }, function (st, data) {
      if (st === 200) { pair.code = ''; txt(pair.msg, ''); startLoop(); return; }
      pair.code = '';
      txt(pair.msg, st === 0 ? 'Can’t reach Appy.' : (data && data.error) || ('Pairing failed (' + st + ')'));
      render();
    });
  }

  // connecting (the first state hasn't come yet)
  var boot = {};
  (function () {
    var e = screen('boot');
    lockup(e, 30);
    boot.msg = at(h('div', 'abs dim'), 40, 72, 900); boot.msg.style.fontSize = '26px'; e.appendChild(boot.msg);
    txt(boot.msg, 'Connecting…');
  })();

  // HOME: DUMMY (the arm UI) and APPY. Each tile: the mark, the wordmark and its ribbon or rule,
  // the tagline, and a status line at the bottom. It works without Appy: the page may come from
  // the browser's cache while he's down, and the arm must never be locked out.
  var home = {};
  (function () {
    var e = screen('home');
    home.clock = at(h('div', 'abs mono'), 880, 28, 104); home.clock.style.textAlign = 'right'; home.clock.style.fontSize = '16px';
    e.appendChild(home.clock);
    function block(x, name, word, tag) {
      var b = at(h('div', 'mode'), x, 90);
      b.appendChild(logo(name, 32, 92, 104));
      var col = h('div', 'hero');
      col.appendChild(h('div', 'word mono', word));
      if (name === 'dummy') {
        var ribbon = h('div', 'ribbon');
        ribbon.appendChild(h('i', 'gnd')); ribbon.appendChild(h('i', 'vp')); ribbon.appendChild(h('i', 'sig'));
        col.appendChild(ribbon);
      } else {
        col.appendChild(h('div', 'rule'));
      }
      col.appendChild(h('div', 'tag mono', tag));
      b.appendChild(col);
      b.appendChild(h('div', 'sep'));
      var dot = h('div', 'dot'); b.appendChild(dot);
      var s = h('div', 'sub dim ellip'); b.appendChild(s); e.appendChild(b);
      return { el: b, dot: dot, sub: s };
    }
    home.dummy = block(40, 'dummy', 'DUMMY', '6-DOF ARM · MG996R');
    home.appy = block(532, 'appy', 'APPY', 'SHOWN · NOTES');
    home.badges = [];
    for (var i = 0; i < 2; i++) {
      var bl = at(h('div', 'badge ellip'), 32, 244 + i * 24);
      home.appy.el.appendChild(bl); home.badges.push(bl);
    }
    home.msg = at(h('div', 'abs amber'), 40, 492, 900); home.msg.style.fontSize = '17px'; e.appendChild(home.msg);
    home.who = at(h('div', 'abs faint'), 40, 548, 900); home.who.style.fontSize = '15px'; e.appendChild(home.who);
    onTap(home.dummy.el, function () {
      var st = S.state;
      window.location.href = L.dummyUrl(window.location, st && S.reachable ? st.dummy.url : null);
    });
    onTap(home.appy.el, function () {
      if (!S.state) {
        say(home.msg, S.reachable ? 'Connecting to Appy…' : 'Can’t reach Appy. Is he running on the laptop?');
        return;
      }
      if (L.newCount(S.state.shown, S.seen) > 0) { S.tab = 'shown'; S.idx = 0; }
      go('appy');
    });
  })();

  // SHOWN's view: the item on screen and its zoom (built by shownPane below)
  var SH = { zoom: new L.Zoom(1024, 488), img: null, key: null };

  // APPY: the bar (HOME, the tabs, the clock), the panes, the foot lines
  var A = {};
  (function () {
    var e = screen('appy');
    var bar = h('div', 'bar'); e.appendChild(bar);
    A.home = h('div', 'brand', '‹ HOME'); bar.appendChild(A.home);
    onTap(A.home, function () { go('home'); });
    var tabs = h('div', 'tabs'); bar.appendChild(tabs);
    A.tabs = {};
    var names = [['shown', 'SHOWN'], ['notes', 'NOTES']];
    for (var i = 0; i < names.length; i++) (function (n) {
      var t = h('div', 'tab', n[1]);
      t.appendChild(h('div', 'under')); tabs.appendChild(t); A.tabs[n[0]] = t;
      onTap(t, function () { S.tab = n[0]; store.set('appy.tab', S.tab); kbClose(); render(); });
    })(names[i]);
    var stat = h('div', 'stat'); bar.appendChild(stat);
    A.warn = h('span', 'wchip'); A.warn.appendChild(h('span', 'sq')); A.warnText = h('span'); A.warn.appendChild(A.warnText);
    stat.appendChild(A.warn);
    var link = h('span', 'link'); stat.appendChild(link);
    A.link = h('span', 'dot'); link.appendChild(A.link);
    A.clock = h('span', 'mono'); link.appendChild(A.clock);
    A.panes = {};
    for (var p = 0; p < names.length; p++) {
      var pane = h('div', 'pane'); e.appendChild(pane); A.panes[names[p][0]] = pane;
    }
    A.notes = new Scroller(A.panes.notes);
    shownPane(A.panes.shown);
    A.foot = h('div', 'foot'); e.appendChild(A.foot);
    A.msg = h('div', 'msg ellip'); A.foot.appendChild(A.msg);
    A.sfoot = h('div', 'foot shownfoot'); e.appendChild(A.sfoot);
    A.older = at(h('div', 'btn', '◂ OLDER'), 16, 4); A.sfoot.appendChild(A.older);
    A.cap = h('div', 'cap ellip'); A.sfoot.appendChild(A.cap);
    A.newer = at(h('div', 'btn', 'NEWER ▸'), 858, 4); A.sfoot.appendChild(A.newer);
    onTap(A.older, function () { step(1); });
    onTap(A.newer, function () { step(-1); });
  })();

  function say(e, text, quiet) {
    txt(e, text); cls(e, 'amber', !quiet); cls(e, 'dim', !!quiet);
    if (e._timer) clearTimeout(e._timer);
    e._timer = setTimeout(function () { txt(e, ''); }, 4000);
  }

  // -- SHOWN: one item, full pane; images pinch and double-tap zoom, texts scroll -----------------
  // A touch's point in the SHOWN view (the root may be scaled on a PC preview).
  function local(cx, cy) {
    var k = root._scale || 1, left = parseFloat(root.style.left) || 0;
    return { x: (cx - left) / k, y: cy / k - 56 };
  }
  function shownPane(pane) {
    SH.view = h('div', 'view'); pane.appendChild(SH.view);
    SH.text = h('div', 'view'); pane.appendChild(SH.text);
    SH.scroll = new Scroller(SH.text);
    var t0 = null, d0 = 0, s0 = 1, x0 = 0, y0 = 0, lastTap = 0, moved = false, startX = 0;
    function dist(ev) {
      var a = ev.touches[0], b = ev.touches[1];
      return Math.sqrt(Math.pow(a.clientX - b.clientX, 2) + Math.pow(a.clientY - b.clientY, 2));
    }
    SH.view.addEventListener('touchstart', function (ev) {
      S.lastTouch = now(); ev.preventDefault();
      if (ev.touches.length === 2) { d0 = dist(ev); s0 = SH.zoom.scale; t0 = null; moved = true; return; }
      t0 = { x: ev.touches[0].clientX, y: ev.touches[0].clientY }; x0 = t0.x; y0 = t0.y; startX = t0.x; moved = false;
    }, false);
    SH.view.addEventListener('touchmove', function (ev) {
      ev.preventDefault();
      var k = root._scale || 1;
      if (ev.touches.length === 2 && d0) {
        var a = ev.touches[0], b = ev.touches[1], c = local((a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2);
        SH.zoom.zoomAt(s0 * dist(ev) / d0, c.x, c.y);
        placeImage(); return;
      }
      if (!t0) return;
      var x = ev.touches[0].clientX, y = ev.touches[0].clientY;
      if (Math.abs(x - startX) > 10 || Math.abs(y - t0.y) > 10) moved = true;
      if (SH.zoom.zoomed()) { SH.zoom.pan((x - x0) / k, (y - y0) / k); placeImage(); }
      x0 = x; y0 = y;
    }, false);
    SH.view.addEventListener('touchend', function (ev) {
      if (ev.touches.length) return;
      if (t0 && !moved) {  // a tap: a second within 350 ms toggles the zoom
        var t = now(), c = local(t0.x, t0.y);
        if (t - lastTap < 350) { SH.zoom.toggle(c.x, c.y); placeImage(); lastTap = 0; } else lastTap = t;
      } else if (t0 && !SH.zoom.zoomed() && Math.abs(x0 - startX) > 80) {
        step(x0 < startX ? 1 : -1);  // a swipe left: older; right: newer
      }
      t0 = null; d0 = 0;
    }, false);
    SH.view.addEventListener('dblclick', function (ev) { var c = local(ev.clientX, ev.clientY); SH.zoom.toggle(c.x, c.y); placeImage(); }, false);
  }
  function placeImage() {
    var z = SH.zoom, img = SH.img;
    if (!img) return;
    img.style.width = Math.round(z.fw * z.scale) + 'px'; img.style.height = Math.round(z.fh * z.scale) + 'px';
    img.style.left = Math.round(z.x) + 'px'; img.style.top = Math.round(z.y) + 'px';
  }
  function step(d) {
    var shown = S.state ? S.state.shown : [];
    var i = Math.max(0, Math.min(shown.length - 1, S.idx + d));
    if (i !== S.idx) { S.idx = i; render(); }
  }
  function markSeen(id) {
    if (id && S.seen !== id) { S.seen = id; store.set('appy.seen', id); }
  }
  function renderShown(st) {
    var shown = st.shown, empty = !shown.length;
    if (S.idx >= shown.length) S.idx = Math.max(0, shown.length - 1);
    var item = empty ? null : shown[S.idx];
    if (S.idx === 0 && item) markSeen(item.id);
    cls(A.older, 'off', S.idx >= shown.length - 1); cls(A.newer, 'off', S.idx === 0);
    txt(A.cap, item ? (item.caption ? item.caption + ' · ' : '') + item.label + ' · ' + item.when +
        ' \u00b7 ' + (S.idx + 1) + ' / ' + shown.length : '');
    var key = item ? item.id + '@' + item.when : 'empty';
    if (SH.key === key) return;
    SH.key = key; SH.img = null; clear(SH.view); clear(SH.scroll.inner);
    var isImage = item && item.type === 'image';
    SH.view.style.display = isImage || empty ? 'block' : 'none';
    SH.text.style.display = isImage || empty ? 'none' : 'block';
    if (empty) {
      var e = h('div', 'empty'); e.appendChild(h('div', 'big', 'Nothing yet. Ask Appy to put something on the tablet.'));
      SH.view.appendChild(e); return;
    }
    if (isImage) {
      SH.img = h('img', 'zoomimg'); SH.img.src = item.url; SH.img.alt = '';
      SH.zoom.setImage(item.w || 1024, item.h || 488);
      SH.view.appendChild(SH.img); placeImage();
      return;
    }
    var doc = h('div', 'doc');
    for (var i = 0; i < item.blocks.length; i++) doc.appendChild(blockEl(item.blocks[i]));
    SH.scroll.inner.appendChild(doc);
    SH.scroll.to(0);
  }
  function runsEl(e, runs) {
    for (var i = 0; i < (runs || []).length; i++) {
      var r = runs[i], c = (r.b ? 'b ' : '') + (r.i ? 'i ' : '') + (r.code ? 'c' : '');
      e.appendChild(c ? h('span', c.replace(/\s+$/, ''), r.text) : document.createTextNode(r.text));
    }
    return e;
  }
  function blockEl(b) {
    if (b.t === 'h') return runsEl(h('div', 'h' + b.level), b.runs);
    if (b.t === 'li') {
      var li = h('div', 'li'); li.appendChild(h('span', 'mark', b.n ? b.n + '.' : '•'));
      return runsEl(li, b.runs);
    }
    if (b.t === 'quote') return runsEl(h('div', 'quote'), b.runs);
    if (b.t === 'code') return h('div', 'code', b.text);
    if (b.t === 'note') return h('div', 'note', b.text);
    if (b.t === 'img') {
      var box = h('div', 'img'), img = h('img'), w = b.w || 944, hh = b.h || 300;
      var f = Math.min(1, 944 / w);
      img.src = b.url; img.alt = ''; img.style.width = Math.round(w * f) + 'px'; img.style.height = Math.round(hh * f) + 'px';
      box.style.width = Math.round(w * f) + 'px';
      box.appendChild(img); return box;
    }
    return runsEl(h('div', 'p'), b.runs);
  }

  // -- DELETE (and a request's SKIP): tap twice to confirm --------------------------------------
  function confirmButton(x, y, label, fire) {
    var b = at(h('div', 'btn', label), x, y, 140), c = new L.ConfirmTap(2000), timer = null;
    onTap(b, function () {
      if (c.tap(now()) === 'armed') {
        cls(b, 'armed', true); txt(b, 'TAP AGAIN');
        timer = setTimeout(function () { c.reset(); cls(b, 'armed', false); txt(b, label); }, 2000);
        return;
      }
      if (timer) clearTimeout(timer);
      txt(b, '…');
      fire(function (ok, why) {
        if (ok) { refresh(); return; }
        cls(b, 'armed', false); txt(b, label);
        say(A.msg, why);
      });
    });
    return b;
  }
  function post(path, cb) {
    api('POST', path, {}, function (st, data) {
      if (st === 200) cb(true);
      else if (st === 401) go('pair');
      else cb(false, st === 0 ? 'Can’t reach Appy.' : 'Didn’t work: ' + ((data && data.error) || st));
    });
  }

  // -- the keyboard (ATLAS's) ---------------------------------------------------------------------
  var kb = new K.Keyboard([]), KB = { field: null };
  var ABC = [['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p'], ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l'],
             ['z', 'x', 'c', 'v', 'b', 'n', 'm', ',', '.']];
  var SYM = [['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'], ['-', '/', ':', ';', '(', ')', '&', '@', '"'],
             ['.', ',', '?', '!', '%', '+', '=', '*', '#']];
  var ROW_Y = [10, 100, 190, 280];
  (function () {
    var top = h('div'); top.id = 'kbtop'; root.appendChild(top);
    KB.label = h('div', 'label'); top.appendChild(KB.label);
    KB.text = h('div', 'txt'); top.appendChild(KB.text);
    onTap(top, function () { kbClose(); });
    KB.top = top;
    var sheet = h('div'); sheet.id = 'kb'; root.appendChild(sheet); KB.sheet = sheet;
    KB.sets = {};
    KB.sets.abc = letters(ABC, 'abc'); KB.sets.sym = letters(SYM, 'sym'); KB.sets.num = numeric();
    for (var s in KB.sets) if (KB.sets.hasOwnProperty(s)) sheet.appendChild(KB.sets[s]);
    keyPad(sheet, function (k) {
      var r = kb.press(k, now());
      if (r === 'done') kbDone(); else if (r === 'hide') kbClose(); else kbShow();
    });
    document.addEventListener('keydown', function (ev) {  // a physical keyboard, for testing on a PC
      if (!KB.field || ev.ctrlKey || ev.altKey || ev.metaKey) return;
      var k = ev.keyCode, ch = ev.key;
      var map = { 8: 'bksp', 13: 'enter', 32: 'space', 27: 'hide' };
      var key = map[k] || (ch && ch.length === 1 ? ch : null);
      if (!key) return;
      ev.preventDefault();
      var r = kb.press(key, now());
      if (r === 'done') kbDone(); else if (r === 'hide') kbClose(); else kbShow();
    }, false);
  })();
  function key(set, k, label, x, y, w, extra, hgt) {
    var e = at(h('div', 'key' + (extra ? ' ' + extra : ''), label), x, y, w, hgt);
    e.setAttribute('data-k', k);
    if (hgt) e.style.lineHeight = (hgt - 2) + 'px';
    set.appendChild(e);
    return e;
  }
  function letters(rows, mode) {
    var set = h('div', 'keys'), i;
    for (i = 0; i < rows[0].length; i++) key(set, rows[0][i], rows[0][i], 16 + i * 92, ROW_Y[0], 84);
    key(set, 'bksp', '⌫', 936, ROW_Y[0], 72, 'glyph');
    for (i = 0; i < rows[1].length; i++) key(set, rows[1][i], rows[1][i], 62 + i * 92, ROW_Y[1], 84);
    key(set, 'enter', '↵', 890, ROW_Y[1], 118, 'glyph');
    if (mode === 'abc') KB.shift = key(set, 'shift', '⇧ SHIFT', 16, ROW_Y[2], 130, 'sp');
    else key(set, '\'', '\'', 16, ROW_Y[2], 130);
    for (i = 0; i < rows[2].length; i++) key(set, rows[2][i], rows[2][i], 154 + i * 92, ROW_Y[2], 84);
    key(set, 'hide', 'HIDE ⌄', 16, ROW_Y[3], 132, 'sp');
    key(set, mode === 'abc' ? 'mode:sym' : 'mode:abc', mode === 'abc' ? '123' : 'ABC', 156, ROW_Y[3], 100, 'sp');
    key(set, 'space', 'SPACE', 264, ROW_Y[3], 544, 'sp');
    KB['act_' + mode] = key(set, 'done', 'SEND', 816, ROW_Y[3], 192, 'act sp');
    return set;
  }
  function numeric() {
    var set = h('div', 'keys'), pad = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '-', '0', '.'];
    for (var i = 0; i < pad.length; i++) {
      key(set, pad[i], pad[i] === '-' ? '−' : pad[i], 16 + (i % 3) * 124, ROW_Y[Math.floor(i / 3)], 116);
    }
    KB.units = h('div'); set.appendChild(KB.units);
    key(set, 'space', 'SPACE', 400, ROW_Y[3], 392, 'sp');
    key(set, 'bksp', '⌫', 816, ROW_Y[0], 192, 'glyph');
    key(set, 'mode:abc', 'ABC', 816, ROW_Y[1], 192, 'sp');
    KB.act_num = key(set, 'done', 'SET', 816, ROW_Y[2], 192, 'act sp', 170);
    return set;
  }
  function setUnits(units) {
    units = units || [];
    var k = units.join('|');
    if (KB.unitsKey === k) return;
    KB.unitsKey = k; clear(KB.units);
    kb.setUnits(units);
    for (var i = 0; i < units.length && i < 12; i++) {
      key(KB.units, 'unit:' + units[i], units[i], 400 + (i % 4) * 100, ROW_Y[Math.floor(i / 4)], 92, 'unit');
    }
  }
  // Keys fire on touch-down (no click delay); backspace repeats while held (380 ms, then 70 ms).
  function keyPad(container, fn) {
    var rep = null, repT = null;
    function stopRep() { if (repT) clearTimeout(repT); if (rep) clearInterval(rep); rep = repT = null; }
    function find(t) { while (t && t !== container) { if (t.getAttribute && t.getAttribute('data-k')) return t; t = t.parentNode; } return null; }
    function press(ev) {
      var k = find(ev.target);
      if (!k) return;
      stopRep();
      ev.preventDefault();
      cls(k, 'down', true);
      var code = k.getAttribute('data-k');
      fn(code);
      if (code === 'bksp') repT = setTimeout(function () { rep = setInterval(function () { fn('bksp'); }, 70); }, 380);
    }
    function release() {
      stopRep();
      var downs = container.querySelectorAll('.down');
      for (var i = 0; i < downs.length; i++) cls(downs[i], 'down', false);
    }
    container.addEventListener('touchstart', function (ev) { S.lastTouch = now(); press(ev); }, false);
    container.addEventListener('touchend', release, false);
    container.addEventListener('touchcancel', release, false);
    container.addEventListener('mousedown', function (ev) { if (now() - S.lastTouch > 800) press(ev); }, false);
    container.addEventListener('mouseup', release, false);
    container.addEventListener('mouseleave', release, false);
  }
  // field: {key, label, kind: 'text'|'number', multiline, max, el, action, onDone(text)}
  function kbOpen(field) {
    if (KB.field && KB.field.el) cls(KB.field.el, 'cur', false);
    KB.field = field;
    kb.reset(draft(field.key), field.kind, field.multiline, field.max);
    txt(KB.label, field.label);
    txt(KB.act_abc, field.action || 'SEND'); txt(KB.act_sym, field.action || 'SEND'); txt(KB.act_num, field.action || 'SET');
    if (field.el) cls(field.el, 'cur', true);
    cls(KB.top, 'on', true); cls(KB.sheet, 'on', true);
    kbShow();
  }
  function kbShow() {
    if (!KB.field) return;
    setDraft(KB.field.key, kb.text);  // a reload loses nothing
    for (var m in KB.sets) if (KB.sets.hasOwnProperty(m)) cls(KB.sets[m], 'on', m === kb.mode);
    if (KB.shift) { cls(KB.shift, 'lit', kb.shift !== 'off'); txt(KB.shift, kb.shift === 'lock' ? '⇪ CAPS' : '⇧ SHIFT'); }
    clear(KB.text);
    KB.text.appendChild(document.createTextNode(kb.text));
    KB.text.appendChild(h('span', 'caret'));
    KB.text.scrollTop = KB.text.scrollHeight;
    if (KB.field.el) fieldText(KB.field.el, kb.text, KB.field.placeholder);
  }
  function kbClose(keepPending) {
    if (!KB.field) return;
    if (KB.field.el) { cls(KB.field.el, 'cur', false); fieldText(KB.field.el, kb.text, KB.field.placeholder); }
    KB.field = null;
    cls(KB.top, 'on', false); cls(KB.sheet, 'on', false);
    if (S.pending && !keepPending) { S.pending = false; render(); }  // held back while typing
  }
  function kbDone() {
    var f = KB.field, text = kb.text;
    kbClose(true);
    if (f && f.onDone) f.onDone(text);
    if (!KB.field && S.pending) { S.pending = false; render(); }
  }
  function fieldText(el, text, placeholder) {
    var k = (text ? 'v:' : 'p:') + (text || placeholder || '');
    if (el._v === k) return;
    el._v = k; clear(el);
    el.appendChild(text ? document.createTextNode(text) : h('span', 'ph', placeholder || ''));
  }

  // -- sending: in order, kept on disk until Appy has it -------------------------------------------
  function flush() {
    var item = queue.peek();
    if (S.flushing || !item) { renderQueue(); return; }
    S.flushing = true;
    var path = item.kind === 'note' ? '/api/tablet/notes'
      : '/api/tablet/requests/' + encodeURIComponent(item.id) + '/answer';
    var body = item.kind === 'note' ? { text: item.text } : { answers: item.answers };
    if (item.cid) body.client_id = item.cid;
    api('POST', path, body, function (st, data) {
      S.flushing = false;
      if (st === 200 || st === 201) {
        queue.shift();
        say(A.msg, 'Sent to the laptop', true);
        flush(); refresh(); return;
      }
      if (st === 401) { go('pair'); return; }
      if (st === 400 || st === 404 || st === 409) {
        queue.shift();
        if (item.kind === 'note') {  // refused: back into the note box, never dropped
          restoreNote(item.text);
          say(A.msg, 'Not sent (' + ((data && data.error) || st) + '): it is back in the note box.');
        } else {  // the request is gone or answered elsewhere: keep the values as a plain note
          queue.unshift({ kind: 'note', text: item.fallback, cid: uid() });
          say(A.msg, 'That request was closed; your values were kept as a note.');
        }
        flush(); render(); return;
      }
      renderQueue();  // Appy is out of reach: the next good poll sends it
    });
  }
  function restoreNote(text) {
    if (KB.field && KB.field.key === 'note') { kb.text = kb.text ? kb.text + '\n\n' + text : text; kbShow(); return; }
    var cur = draft('note');
    setDraft('note', cur ? cur + '\n\n' + text : text);
    S.keys.notes = null;
    render();
  }
  function renderQueue() {
    var n = queue.size();
    if (A.queue) txt(A.queue, n ? 'Waiting to send (' + n + ')' : '');
  }

  // -- state: fetched, then long-polled -----------------------------------------------------------
  function startLoop() {
    S.loop += 1;
    if (S.waitXhr) { try { S.waitXhr.abort(); } catch (e) {} S.waitXhr = null; }  // the old browser has few connections
    fetchState(S.loop);
  }
  function later(id, ms) { setTimeout(function () { if (id === S.loop) fetchState(id); }, ms); }
  function linkUp(ok) {
    if (ok) backoff.ok();
    var failing = !ok && (backoff.failing() || !S.state);
    S.reachable = !failing;
    cls(A.link, 'ok', !failing); cls(A.link, 'warn', failing);
    for (var p in A.panes) if (A.panes.hasOwnProperty(p)) cls(A.panes[p], 'stale', failing);
    var gone = 'Can’t reach Appy. Retrying…';
    if (failing) {
      if (A.msg._timer) { clearTimeout(A.msg._timer); A.msg._timer = null; }
      txt(A.msg, gone); cls(A.msg, 'amber', true); cls(A.msg, 'dim', false);
      if (S.screen === 'boot') { go('home'); return; }  // the DUMMY tile still works
    } else if (A.msg._t === gone) {
      txt(A.msg, '');
    }
    render();
  }
  function fetchState(id) {
    api('GET', '/api/tablet/state', null, function (st, data) {
      if (id !== S.loop) return;
      if (st === 200 && data) {
        var newest = data.shown.length ? data.shown[0].id + '@' + data.shown[0].when : null;
        var jump = L.shouldJump(S.newest, newest, S.screen);
        S.newest = newest; S.state = data; S.version = data.version;
        // something new while typing: not pulled from under the keyboard (it waits on SHOWN)
        if (jump && !KB.field) { S.tab = 'shown'; S.idx = 0; store.set('appy.tab', S.tab); S.screen = 'appy'; }
        linkUp(true);
        var hash = (window.location.hash || '').slice(1);  // #shown, #notes: open there (a PC preview)
        if (S.screen === 'boot' && (hash === 'shown' || hash === 'notes')) { S.tab = hash; go('appy'); }
        else if (S.screen === 'boot' || S.screen === 'pair') go('home'); else go(S.screen);
        flush(); wait(id); return;
      }
      if (st === 401) { go('pair'); return; }
      var d = backoff.fail(); linkUp(false); later(id, d);
    });
  }
  function wait(id) {
    S.waitXhr = api('GET', '/api/tablet/wait?since=' + S.version, null, function (st, data) {
      if (id !== S.loop) return;
      if (st === 200 && data) {
        linkUp(true);
        if (data.version !== S.version) fetchState(id); else { flush(); wait(id); }
        return;
      }
      if (st === 401) { go('pair'); return; }
      var d = backoff.fail(); linkUp(false); later(id, d);
    }, 35000);
  }
  function refresh() { startLoop(); }
  setInterval(function () { if (S.screen === 'home' || S.screen === 'appy') refresh(); }, 60000);  // the clock

  // -- rendering ------------------------------------------------------------------------------------
  function render() {
    if (S.screen === 'pair') {
      for (var i = 0; i < 6; i++) { txt(pair.boxes[i], pair.code.charAt(i)); cls(pair.boxes[i], 'cur', i === pair.code.length); }
      return;
    }
    var st = S.state, live = !!(st && S.reachable);
    if (S.screen === 'home') {
      txt(home.clock, live ? st.clock : localClock());
      txt(home.dummy.sub, live ? st.dummy.label : 'tap to open the arm');
      cls(home.dummy.dot, 'ok', live && st.dummy.ok);
      var n = live ? L.newCount(st.shown, S.seen) : 0;
      txt(home.appy.sub, L.appyLine(st, S.reachable, n));
      cls(home.appy.dot, 'ok', live); cls(home.appy.dot, 'warn', !S.reachable);
      var badges = live ? st.badges : [];
      for (var b = 0; b < home.badges.length; b++) {
        txt(home.badges[b], badges[b] ? badges[b].text : '');
        cls(home.badges[b], 'amber', !!(badges[b] && badges[b].attention));
      }
      txt(home.who, live ? (st.device ? 'paired as ' + st.device : 'on the laptop (no pairing needed)') : '');
      return;
    }
    if (S.screen !== 'appy' || !st) return;
    setUnits(st.units);
    txt(A.clock, live ? st.clock : localClock());
    for (var t in A.tabs) if (A.tabs.hasOwnProperty(t)) { cls(A.tabs[t], 'sel', t === S.tab); cls(A.panes[t], 'on', t === S.tab); }
    var reqs = st.requests.length;
    txt(A.warnText, reqs ? reqs + (reqs === 1 ? ' REQUEST' : ' REQUESTS') : ''); cls(A.warn, 'on', reqs > 0);
    A.foot.style.display = S.tab === 'notes' ? 'block' : 'none';
    A.sfoot.style.display = S.tab === 'shown' ? 'block' : 'none';
    if (S.tab === 'shown') renderShown(st); else renderNotes(st);
  }
  function renderNotes(st) {
    var k = JSON.stringify([st.requests, st.notes]);
    if (S.keys.notes === k) { renderQueue(); return; }
    if (KB.field) { S.pending = true; return; }  // never pull the list from under the keyboard
    S.keys.notes = k;
    var box = A.notes.inner, keep = A.notes.y; clear(box);
    for (var i = 0; i < st.requests.length; i++) box.appendChild(requestCard(st.requests[i]));
    var gh = h('div', 'gh'); gh.appendChild(h('div', 'label', 'New note · goes to the laptop')); box.appendChild(gh);
    var nf = h('div', 'notefield'), f = h('div', 'field');
    nf.appendChild(f); fieldText(f, draft('note'), 'Write a note…');
    var send = at(h('div', 'btn primary', 'SEND'), 836, 0, 140); nf.appendChild(send);
    A.queue = at(h('div', 'abs amber'), 836, 60, 160); A.queue.style.fontSize = '12px'; nf.appendChild(A.queue);
    var noteField = { key: 'note', label: 'NOTE', kind: 'text', multiline: true, max: 20000, el: f,
                      placeholder: 'Write a note…', action: 'SEND', onDone: sendNote };
    onTap(f, function () { kbOpen(noteField); });
    onTap(send, function () { sendNote(draft('note')); });
    box.appendChild(nf);
    if (st.notes.length) { var rg = h('div', 'gh'); rg.appendChild(h('div', 'label', 'Recent')); box.appendChild(rg); }
    for (var n = 0; n < st.notes.length; n++) (function (note) {
      var row = h('div', 'note');
      row.appendChild(h('div', 'w mono dim', note.when));
      if (note.answer_to) row.appendChild(h('div', 'ans faint ellip', 'measurements'));
      row.appendChild(h('div', 't', note.text));
      row.appendChild(confirmButton(860, 12, 'DELETE', function (done) {
        post('/api/tablet/notes/' + encodeURIComponent(note.id) + '/delete', done);
      }));
      box.appendChild(row);
    })(st.notes[n]);
    renderQueue();
    A.notes.to(keep);
  }
  function sendNote(text) {
    if (!text || !text.replace(/\s+/g, '')) { say(A.msg, 'The note is empty.'); return; }
    queue.push({ kind: 'note', text: text, cid: uid() });
    dropDraft('note');
    S.keys.notes = null;
    render(); flush();
  }
  function requestCard(req) {
    var card = h('div', 'card'), head = h('div', 'head');
    head.appendChild(h('div', 't ellip', req.title));
    head.appendChild(h('div', 'm dim ellip', (req.project ? req.project + ' · ' : '') + req.when));
    card.appendChild(head);
    var fields = [];
    for (var i = 0; i < req.items.length; i++) (function (i) {
      var row = h('div', 'item'), f = h('div', 'field mono');
      row.appendChild(h('div', 't ellip', req.items[i]));
      row.appendChild(f); card.appendChild(row);
      var spec = { key: 'req:' + req.id + ':' + i, label: req.items[i], kind: 'number', multiline: false, max: 200,
                   el: f, placeholder: 'tap to enter', action: 'SET' };
      spec.onDone = function () { nextEmpty(fields, i); };
      fieldText(f, draft(spec.key), spec.placeholder);
      fields.push(spec);
      onTap(f, function () { kbOpen(spec); });
    })(i);
    var act = h('div', 'act');
    var send = at(h('div', 'btn primary', 'SEND'), 16, 12, 140); act.appendChild(send);
    act.appendChild(confirmButton(172, 12, 'SKIP', function (done) {
      post('/api/tablet/requests/' + encodeURIComponent(req.id) + '/dismiss', done);
    }));
    onTap(send, function () { sendAnswers(req, fields); });
    card.appendChild(act);
    return card;
  }
  function nextEmpty(fields, from) {  // SET moves on to the next empty item of the checklist
    for (var j = from + 1; j < fields.length; j++) if (!draft(fields[j].key)) { kbOpen(fields[j]); return; }
  }
  function sendAnswers(req, fields) {
    var answers = {}, any = false, lines = ['Measurements: ' + req.title + (req.project ? ' (' + req.project + ')' : '')];
    for (var i = 0; i < fields.length; i++) {
      var v = draft(fields[i].key);
      if (v && v.replace(/\s+/g, '')) { answers[i] = v.replace(/^\s+|\s+$/g, ''); any = true; lines.push('- ' + req.items[i] + ': ' + answers[i]); }
    }
    if (!any) { say(A.msg, 'Fill in at least one value.'); return; }
    queue.push({ kind: 'answer', id: req.id, answers: answers, fallback: lines.join('\n'), cid: uid() });
    for (var k = 0; k < fields.length; k++) dropDraft(fields[k].key);
    S.keys.notes = null;
    render(); flush();
  }

  // -- start --------------------------------------------------------------------------------------
  function fit() {  // 1024x600 on the device; scaled to fit anywhere else (a PC preview)
    var w = window.innerWidth || 1024, hgt = window.innerHeight || 600;
    var s = Math.min(w / 1024, hgt / 600);
    root._scale = s;
    var v = s === 1 ? '' : 'scale(' + s + ')';
    root.style.webkitTransform = v; root.style.transform = v;
    root.style.left = Math.max(0, (w - 1024 * s) / 2) + 'px';
  }
  fit();
  window.addEventListener('resize', fit, false);
  document.addEventListener('touchmove', function (ev) { ev.preventDefault(); }, false);  // the page never scrolls
  // AppCache: a newer page was fetched in the background; it's used from the next load on
  try {
    var ac = window.applicationCache;
    if (ac) ac.addEventListener('updateready', function () { try { ac.swapCache(); } catch (e) {} }, false);
  } catch (e) { /* no AppCache */ }
  go('boot');
  startLoop();
})();
