// Appy's activity watcher (activity.py): loaded by Appy at startup through
// org.kde.kwin.Scripting and unloaded when he exits. It tells Appy's D-Bus service which
// window is active, which windows are open and where the screens are. One JSON string per
// event; it never reads pixels.
var SERVICE = "org.appy.Activity";
var PATH = "/Activity";

function info(w) {
    if (!w) {
        return null;
    }
    return {
        id: String(w.internalId),
        cls: String(w.resourceClass || ""),
        df: String(w.desktopFileName || ""),
        caption: String(w.caption || ""),
        pid: w.pid || 0,
        output: w.output ? String(w.output.name) : "",
        normal: !!w.normalWindow && !w.skipTaskbar,
        desktop: !!w.desktopWindow,
        closeable: !!w.closeable
    };
}

function send(kind, extra) {
    var e = extra || {};
    e.kind = kind;
    callDBus(SERVICE, PATH, SERVICE, "Event", JSON.stringify(e));
}

function screens() {
    var out = [];
    var all = workspace.screens;
    for (var i = 0; i < all.length; i++) {
        var s = all[i];
        out.push({name: String(s.name), x: s.geometry.x, y: s.geometry.y,
                  w: s.geometry.width, h: s.geometry.height, scale: s.devicePixelRatio});
    }
    return out;
}

function watch(w) {
    w.captionChanged.connect(function () {
        if (workspace.activeWindow === w) {
            send("caption", {window: info(w)});
        }
    });
    if (w.outputChanged) {
        w.outputChanged.connect(function () {
            send("output", {window: info(w)});
        });
    }
}

var list = workspace.windowList();
var windows = [];
for (var i = 0; i < list.length; i++) {
    watch(list[i]);
    windows.push(info(list[i]));
}
send("hello", {windows: windows, active: info(workspace.activeWindow), screens: screens()});

workspace.windowActivated.connect(function (w) {
    send("activated", {window: info(w)});
});
workspace.windowAdded.connect(function (w) {
    watch(w);
    send("added", {window: info(w)});
});
workspace.windowRemoved.connect(function (w) {
    send("removed", {window: info(w)});
});
if (workspace.screensChanged) {
    workspace.screensChanged.connect(function () {
        send("screens", {screens: screens()});
    });
}
