// One-shot (apps.py): "open X" when X is already open brings its window to the front.
var ID = __ID__;
var found = 0;
var list = workspace.windowList();
for (var i = 0; i < list.length; i++) {
    if (String(list[i].internalId) === ID) {
        if (list[i].minimized) {
            list[i].minimized = false;
        }
        workspace.activeWindow = list[i];
        found++;
    }
}
callDBus("org.appy.Activity", "/Activity", "org.appy.Activity", "Event",
         JSON.stringify({kind: "done", action: "raise", found: found}));
