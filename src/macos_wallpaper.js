// Run on osascript's main thread. NSWorkspace changes the visible Space on each screen.
ObjC.import("AppKit")
ObjC.import("CoreGraphics")
ObjC.bindFunction("CGSMainConnectionID", ["uint32", []])
ObjC.bindFunction("CGSGetActiveSpace", ["uint64", ["uint32"]])
ObjC.bindFunction("CGSSpaceGetType", ["int32", ["uint32", "uint64"]])

const connection = $.CGSMainConnectionID()

function desktopSpace() {
    const space = $.CGSGetActiveSpace(connection)
    if (!Number(connection) || !Number(space)) throw Error("Cannot identify the active macOS Space")
    // WindowServer reports type 0 for ordinary desktops and 4 for full-screen apps.
    return $.CGSSpaceGetType(connection, space) === 0 ? space : null
}

function filePath(url) {
    return url && !url.isNil() ? ObjC.unwrap(url.URLByResolvingSymlinksInPath.URLByStandardizingPath.path) : null
}

function applyWallpaper(space, target) {
    const workspace = $.NSWorkspace.sharedWorkspace
    const screens = $.NSScreen.screens
    const count = Number(screens.count)
    const path = filePath(target)
    if (!count) return "unverified"

    for (let i = 0; i < count; i++) {
        if (desktopSpace() !== space) return "fullscreen"
        const error = Ref()
        if (!workspace.setDesktopImageURLForScreenOptionsError(target, screens.objectAtIndex(i), $({}), error)) {
            return "unverified"
        }
    }

    // The wallpaper agent can publish the new URL slightly after the setter returns.
    for (let attempt = 0; attempt < 20; attempt++) {
        if (desktopSpace() !== space) return "unverified"
        let matches = true
        for (let i = 0; i < count; i++) {
            const url = workspace.desktopImageURLForScreen(screens.objectAtIndex(i))
            if (filePath(url) !== path) matches = false
        }
        if (matches) return "applied"
        delay(0.1)
    }
    return "unverified"
}

function switchAndApply(target) {
    // Asking AppKit to focus a normal window lets Mission Control leave full screen
    // without closing the other app, sending keystrokes or opening a Finder window.
    const app = $.NSApplication.sharedApplication
    app.setActivationPolicy($.NSApplicationActivationPolicyAccessory)
    const win = $.NSWindow.alloc.initWithContentRectStyleMaskBackingDefer(
        $.NSMakeRect(80, 80, 100, 80), $.NSWindowStyleMaskTitled, $.NSBackingStoreBuffered, false
    )
    win.releasedWhenClosed = false
    try {
        win.alphaValue = 0
        win.ignoresMouseEvents = true
        win.collectionBehavior = $.NSWindowCollectionBehaviorFullScreenNone
        win.makeKeyAndOrderFront(null)
        app.activateIgnoringOtherApps(true)

        // A successful activation request does not guarantee a Space change.
        // Allow up to 3 seconds for the transition, including a stable desktop.
        let previous = null
        let stable = 0
        for (let i = 0; i < 30; i++) {
            $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(0.1))
            const space = desktopSpace()
            stable = space && space === previous ? stable + 1 : 0
            if (stable >= 3) return applyWallpaper(space, target)
            previous = space
        }
        return "fullscreen"
    } finally {
        win.orderOut(null)
        win.close
    }
}

function run(argv) {
    const target = $.NSURL.fileURLWithPath(argv[1])
    const path = filePath(target)
    if (!path || !$.NSFileManager.defaultManager.fileExistsAtPath(path)) return "unverified"
    const space = desktopSpace()
    if (space) return applyWallpaper(space, target)
    return argv[0] === "interactive" ? switchAndApply(target) : "fullscreen"
}
