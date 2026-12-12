// The tablet page's logic without the DOM: what to show and when (ATLAS's ConfirmTap, Backoff,
// Store and SendQueue, ported), plus Appy's: the DUMMY link, "N new", when to jump to SHOWN,
// the APPY tile's line and pinch zoom. Plain ES5: the page uses window.AppyLogic, node's tests
// module.exports.
(function (root) {
  'use strict';

  // DELETE (and a request's SKIP): the first tap arms it, a second within `ms` confirms.
  function ConfirmTap(ms) {
    this.ms = ms || 2000;
    this.armedAt = null;
  }
  ConfirmTap.prototype.tap = function (now) {
    if (this.armedAt !== null && now - this.armedAt <= this.ms) {
      this.armedAt = null;
      return 'confirmed';
    }
    this.armedAt = now;
    return 'armed';
  };
  ConfirmTap.prototype.expired = function (now) {
    return this.armedAt !== null && now - this.armedAt > this.ms;
  };
  ConfirmTap.prototype.reset = function () { this.armedAt = null; };

  // The poll's retry delays: 2, 4, 8, 16, then 30 s; failing() after 3 in a row.
  function Backoff() {
    this.steps = [2000, 4000, 8000, 16000, 30000];
    this.fails = 0;
  }
  Backoff.prototype.fail = function () {
    var d = this.steps[Math.min(this.fails, this.steps.length - 1)];
    this.fails += 1;
    return d;
  };
  Backoff.prototype.ok = function () { this.fails = 0; };
  Backoff.prototype.failing = function () { return this.fails >= 3; };

  // localStorage that may be missing or throw (private mode, a full disk): reads fall back.
  function Store(storage) { this.s = storage || null; }
  Store.prototype.get = function (key, fallback) {
    try {
      var raw = this.s ? this.s.getItem(key) : null;
      return raw === null ? fallback : JSON.parse(raw);
    } catch (e) { return fallback; }
  };
  Store.prototype.set = function (key, value) {
    try { if (this.s) this.s.setItem(key, JSON.stringify(value)); return true; } catch (e) { return false; }
  };
  Store.prototype.remove = function (key) {
    try { if (this.s) this.s.removeItem(key); } catch (e) { /* nothing to keep */ }
  };

  // What Tudor sent while Appy was out of reach: kept in order, on disk, sent first-in
  // first-out once he answers. Nothing typed is lost.
  function SendQueue(store, key) {
    this.store = store;
    this.key = key || 'appy.queue';
    var items = store.get(this.key, []);
    this.items = items && items.length !== undefined && typeof items !== 'string' ? items : [];
  }
  SendQueue.prototype._save = function () { this.store.set(this.key, this.items); };
  SendQueue.prototype.push = function (item) { this.items.push(item); this._save(); };
  SendQueue.prototype.peek = function () { return this.items.length ? this.items[0] : null; };
  SendQueue.prototype.shift = function () { var x = this.items.shift(); this._save(); return x; };
  SendQueue.prototype.unshift = function (item) { this.items.unshift(item); this._save(); };
  SendQueue.prototype.size = function () { return this.items.length; };

  // Dummy's arm UI with ?home= back to this page. From Appy's state when there is one;
  // otherwise (Appy is down and the page came from the cache) made from this page's own
  // address, so the arm is never locked out.
  function dummyUrl(loc, fromState) {
    if (fromState) return fromState;
    var home = loc.protocol + '//' + loc.host + '/tablet';
    return 'http://' + loc.hostname + ':8080/?home=' + encodeURIComponent(home);
  }

  // How many SHOWN items (newest first) came after the one last seen.
  function newCount(shown, seenId) {
    if (!shown || !shown.length) return 0;
    for (var i = 0; i < shown.length; i++) if (shown[i].id === seenId) return i;
    return shown.length;
  }

  // A SHOWN item's key for "something new": its id and when it was put on top (shown_seq, which
  // changes when it's shown again; "when" can't be used: it changes format at midnight).
  function shownKey(item) {
    return item ? item.id + '#' + item.shown_seq : null;
  }

  // Something new arrived while the page is open on HOME or APPY: go to SHOWN. Not on the first
  // state after a load (Tudor coming back from Dummy's UI sees "N new" on the tile instead).
  function shouldJump(prevNewestId, newestId, screen) {
    if (prevNewestId === undefined || !newestId || newestId === prevNewestId) return false;
    return screen === 'home' || screen === 'appy';
  }

  // The APPY tile's status line.
  function appyLine(state, reachable, n) {
    if (!reachable) return 'can’t reach Appy';
    var label = state && state.appy ? state.appy.label : 'connecting';
    return label + (n > 0 ? ' · ' + n + ' new' : '');
  }

  // Pinch and pan of one image in a vw x vh view. The image is fitted (fw x fh) at scale 1 and
  // centred; zoomed in, it is panned but never pulled off an edge.
  function Zoom(vw, vh) { this.vw = vw; this.vh = vh; this.setImage(vw, vh); }
  Zoom.MAX = 4;
  Zoom.prototype.setImage = function (iw, ih) {
    var f = Math.min(this.vw / iw, this.vh / ih);
    this.fw = Math.max(1, Math.round(iw * f));
    this.fh = Math.max(1, Math.round(ih * f));
    this.reset();
  };
  Zoom.prototype.reset = function () { this.scale = 1; this.x = 0; this.y = 0; this._clamp(); };
  Zoom.prototype._clamp = function () {
    var w = this.fw * this.scale, h = this.fh * this.scale;
    this.x = w <= this.vw ? (this.vw - w) / 2 : Math.min(0, Math.max(this.vw - w, this.x));
    this.y = h <= this.vh ? (this.vh - h) / 2 : Math.min(0, Math.max(this.vh - h, this.y));
  };
  // Zoom to scale s keeping the point (cx, cy) of the view where it is.
  Zoom.prototype.zoomAt = function (s, cx, cy) {
    s = Math.max(1, Math.min(Zoom.MAX, s));
    var k = s / this.scale;
    this.x = cx - (cx - this.x) * k;
    this.y = cy - (cy - this.y) * k;
    this.scale = s;
    this._clamp();
  };
  Zoom.prototype.pan = function (dx, dy) { this.x += dx; this.y += dy; this._clamp(); };
  Zoom.prototype.toggle = function (cx, cy) { this.zoomAt(this.scale > 1 ? 1 : 2.5, cx, cy); };
  Zoom.prototype.zoomed = function () { return this.scale > 1.01; };

  var api = { ConfirmTap: ConfirmTap, Backoff: Backoff, Store: Store, SendQueue: SendQueue,
              dummyUrl: dummyUrl, newCount: newCount, shouldJump: shouldJump, shownKey: shownKey,
              appyLine: appyLine, Zoom: Zoom };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.AppyLogic = api;
})(this);
