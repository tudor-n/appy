// One-shot (apps.py): ask these windows to close, as clicking their X does, so an app with
// unsaved work still shows its own "save changes?" prompt. Never kills anything.
var IDS = __IDS__;
var found = 0;
var list = workspace.windowList();
for (var i = 0; i < list.length; i++) {
    if (IDS.indexOf(String(list[i].internalId)) >= 0 && list[i].closeable) {
        list[i].closeWindow();
        found++;
    }
}
callDBus("org.appy.Activity", "/Activity", "org.appy.Activity", "Event",
         JSON.stringify({kind: "done", action: "close", found: found}));
