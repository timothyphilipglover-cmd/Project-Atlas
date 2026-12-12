// Atlas — native macOS window for the local research dashboard.
//
// The app starts `bin/atlas ui serve --port 0` from the project checkout, waits for the
// loopback URL it prints, and shows it in a WKWebView. Quitting the app stops only that
// dashboard process; background monitoring is the separate LaunchAgent
// (`bin/atlas service install --approve`) and keeps running. Research / simulation only:
// the app has no trading, order or credential code.

import Cocoa
@preconcurrency import WebKit

let backgroundColor = NSColor(srgbRed: 0x0e / 255.0, green: 0x10 / 255.0, blue: 0x13 / 255.0, alpha: 1)

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, NSWindowDelegate {
    private var window: NSWindow!
    private var web: WKWebView!
    private var server: Process?
    private var baseURL: URL?
    private var serverLog = ""
    private var titleObservation: NSKeyValueObservation?
    private var startTimer: Timer?
    private var termSource: DispatchSourceSignal?

    // MARK: - Project location

    /// The Project-Atlas checkout: `ATLAS_ROOT`, then the `projectRoot` default
    /// (`defaults write com.projectatlas.app projectRoot /path`), then the path recorded at build time.
    private func projectRoot() -> URL? {
        let fm = FileManager.default
        var candidates: [String] = []
        if let env = ProcessInfo.processInfo.environment["ATLAS_ROOT"] { candidates.append(env) }
        if let saved = UserDefaults.standard.string(forKey: "projectRoot") { candidates.append(saved) }
        if let built = Bundle.main.object(forInfoDictionaryKey: "AtlasProjectRoot") as? String { candidates.append(built) }
        for path in candidates {
            let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
            if fm.isExecutableFile(atPath: url.appendingPathComponent("bin/atlas").path) { return url }
        }
        return nil
    }

    // MARK: - Lifecycle

    func applicationDidFinishLaunching(_ notification: Notification) {
        buildMenu()
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.allowsBackForwardNavigationGestures = true
        if #available(macOS 12.0, *) { web.underPageBackgroundColor = backgroundColor }
        web.setValue(false, forKey: "drawsBackground")

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1360, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Atlas"
        window.minSize = NSSize(width: 900, height: 560)
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = backgroundColor
        window.contentView = web
        window.delegate = self
        window.setFrameAutosaveName("AtlasMain")
        if !window.setFrameUsingName("AtlasMain") { window.center() }
        window.makeKeyAndOrderFront(nil)
        titleObservation = web.observe(\.title) { [weak self] view, _ in
            self?.window.title = (view.title?.isEmpty == false) ? view.title! : "Atlas"
        }
        showMessage("Starting Atlas…", detail: "Opening the local research dashboard.")
        // `kill` / logout send SIGTERM: quit normally so the dashboard process is stopped too.
        signal(SIGTERM, SIG_IGN)
        let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        term.setEventHandler { NSApp.terminate(nil) }
        term.resume()
        termSource = term
        startServer()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) { stopServer() }

    // MARK: - Dashboard process

    private func startServer() {
        guard let root = projectRoot() else {
            showMessage("Project not found",
                        detail: "Atlas could not find bin/atlas. Set the checkout location with:\n"
                            + "defaults write com.projectatlas.app projectRoot /path/to/Project-Atlas\n"
                            + "and open Atlas again.")
            return
        }
        let proc = Process()
        proc.executableURL = root.appendingPathComponent("bin/atlas")
        proc.arguments = ["ui", "serve", "--port", "0"]
        proc.currentDirectoryURL = root
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        env["ATLAS_APP_PARENT"] = "1"  // the dashboard exits by itself if this app goes away
        proc.environment = env
        let out = Pipe()
        proc.standardOutput = out
        proc.standardError = out
        out.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let text = String(data: data, encoding: .utf8) else { return }
            DispatchQueue.main.async { self?.consume(text) }
        }
        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self = self, self.server === p else { return }
                self.server = nil
                self.showMessage("The dashboard stopped",
                                 detail: "Exit status \(p.terminationStatus). Use View › Restart Dashboard.\n\n"
                                     + String(self.serverLog.suffix(2000)))
            }
        }
        do {
            try proc.run()
            server = proc
        } catch {
            showMessage("Could not start the dashboard", detail: "\(error.localizedDescription)")
            return
        }
        startTimer?.invalidate()
        startTimer = Timer.scheduledTimer(withTimeInterval: 30, repeats: false) { [weak self] _ in
            guard let self = self, self.baseURL == nil else { return }
            self.showMessage("The dashboard did not start",
                             detail: "No address after 30 seconds.\n\n" + String(self.serverLog.suffix(2000)))
        }
    }

    private func consume(_ text: String) {
        serverLog += text
        if serverLog.count > 20000 { serverLog = String(serverLog.suffix(10000)) }
        guard baseURL == nil else { return }
        // "Atlas dashboard: http://127.0.0.1:PORT/  (loopback only; …)"
        for line in serverLog.split(separator: "\n") where line.hasPrefix("Atlas dashboard: ") {
            let parts = line.dropFirst("Atlas dashboard: ".count).split(separator: " ")
            if let first = parts.first, let url = URL(string: String(first)), isLoopback(url) {
                baseURL = url
                startTimer?.invalidate()
                web.load(URLRequest(url: url))
                return
            }
        }
    }

    private func stopServer() {
        guard let proc = server else { return }
        server = nil
        proc.terminationHandler = nil
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(3)
            while proc.isRunning && Date() < deadline { usleep(50_000) }
            if proc.isRunning { kill(proc.processIdentifier, SIGKILL) }
        }
    }

    @objc private func restartServer(_ sender: Any?) {
        stopServer()
        baseURL = nil
        serverLog = ""
        showMessage("Restarting…", detail: "")
        startServer()
    }

    // MARK: - Navigation

    private func isLoopback(_ url: URL) -> Bool {
        guard url.scheme == "http", let host = url.host else { return false }
        return host == "127.0.0.1" || host == "localhost" || host == "::1"
    }

    private func go(_ path: String) {
        guard let base = baseURL, let url = URL(string: path, relativeTo: base) else { return }
        web.load(URLRequest(url: url))
    }

    @objc private func goOverview(_ s: Any?) { go("/") }
    @objc private func goMarkets(_ s: Any?) { go("/markets") }
    @objc private func goIntelligence(_ s: Any?) { go("/intelligence") }
    @objc private func goPerformance(_ s: Any?) { go("/performance") }
    @objc private func goSettings(_ s: Any?) { go("/settings") }
    @objc private func goNotifications(_ s: Any?) { go("/notifications") }
    @objc private func reload(_ s: Any?) { web.reload() }
    @objc private func back(_ s: Any?) { web.goBack() }
    @objc private func forward(_ s: Any?) { web.goForward() }
    @objc private func find(_ s: Any?) { go("/markets") ; focusSearchSoon() }
    @objc private func openInBrowser(_ s: Any?) {
        if let url = web.url ?? baseURL { NSWorkspace.shared.open(url) }
    }

    private func focusSearchSoon() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            self?.web.evaluateJavaScript("var q=document.querySelector('input[type=search]'); if(q){q.focus();}")
        }
    }

    // Links that leave the loopback dashboard open in the default browser, never in the app.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if url.scheme == "about" || url.scheme == "data" || isLoopback(url) { return decisionHandler(.allow) }
        if url.scheme == "https" || url.scheme == "http" { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }

    // target=_blank links
    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url {
            if isLoopback(url) { webView.load(URLRequest(url: url)) } else { NSWorkspace.shared.open(url) }
        }
        return nil
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showMessage("Page failed to load", detail: error.localizedDescription)
    }

    // MARK: - Messages (before the dashboard is up, or when it stops)

    private func showMessage(_ title: String, detail: String) {
        let esc: (String) -> String = {
            $0.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
                .replacingOccurrences(of: ">", with: "&gt;")
        }
        let html = """
        <!doctype html><meta charset="utf-8"><style>
        body{background:#0e1013;color:#e6e8eb;font:15px -apple-system,system-ui;display:flex;align-items:center;
        justify-content:center;height:100vh;margin:0}main{max-width:640px;padding:32px}
        h1{font-size:20px;font-weight:600;margin:0 0 12px}pre{white-space:pre-wrap;color:#9aa3ad;font:12px ui-monospace,Menlo}
        </style><main><h1>\(esc(title))</h1><pre>\(esc(detail))</pre></main>
        """
        web.loadHTMLString(html, baseURL: nil)
    }

    // MARK: - Menu

    private func buildMenu() {
        let main = NSMenu()
        func add(_ menu: NSMenu, _ title: String, _ action: Selector?, _ key: String,
                 _ mods: NSEvent.ModifierFlags = .command, target: AnyObject? = nil) {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
            item.keyEquivalentModifierMask = mods
            if let t = target { item.target = t }
            menu.addItem(item)
        }
        let appItem = NSMenuItem()
        let appMenu = NSMenu()
        add(appMenu, "About Atlas", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), "")
        appMenu.addItem(.separator())
        add(appMenu, "Settings…", #selector(goSettings(_:)), ",", target: self)
        appMenu.addItem(.separator())
        add(appMenu, "Hide Atlas", #selector(NSApplication.hide(_:)), "h")
        add(appMenu, "Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option])
        add(appMenu, "Show All", #selector(NSApplication.unhideAllApplications(_:)), "")
        appMenu.addItem(.separator())
        add(appMenu, "Quit Atlas", #selector(NSApplication.terminate(_:)), "q")
        appItem.submenu = appMenu
        main.addItem(appItem)

        let editItem = NSMenuItem()
        let edit = NSMenu(title: "Edit")
        add(edit, "Undo", Selector(("undo:")), "z")
        add(edit, "Redo", Selector(("redo:")), "Z")
        edit.addItem(.separator())
        add(edit, "Cut", #selector(NSText.cut(_:)), "x")
        add(edit, "Copy", #selector(NSText.copy(_:)), "c")
        add(edit, "Paste", #selector(NSText.paste(_:)), "v")
        add(edit, "Select All", #selector(NSText.selectAll(_:)), "a")
        edit.addItem(.separator())
        add(edit, "Find Instrument…", #selector(find(_:)), "f", target: self)
        editItem.submenu = edit
        main.addItem(editItem)

        let viewItem = NSMenuItem()
        let view = NSMenu(title: "View")
        add(view, "Overview", #selector(goOverview(_:)), "1", target: self)
        add(view, "Markets", #selector(goMarkets(_:)), "2", target: self)
        add(view, "Intelligence", #selector(goIntelligence(_:)), "3", target: self)
        add(view, "Performance", #selector(goPerformance(_:)), "4", target: self)
        add(view, "Settings", #selector(goSettings(_:)), "5", target: self)
        add(view, "Notifications", #selector(goNotifications(_:)), "6", target: self)
        view.addItem(.separator())
        add(view, "Back", #selector(back(_:)), "[", target: self)
        add(view, "Forward", #selector(forward(_:)), "]", target: self)
        add(view, "Reload", #selector(reload(_:)), "r", target: self)
        add(view, "Open in Browser", #selector(openInBrowser(_:)), "o", [.command, .shift], target: self)
        view.addItem(.separator())
        add(view, "Restart Dashboard", #selector(restartServer(_:)), "r", [.command, .shift], target: self)
        viewItem.submenu = view
        main.addItem(viewItem)

        let winItem = NSMenuItem()
        let win = NSMenu(title: "Window")
        add(win, "Minimize", #selector(NSWindow.performMiniaturize(_:)), "m")
        add(win, "Zoom", #selector(NSWindow.performZoom(_:)), "")
        add(win, "Close", #selector(NSWindow.performClose(_:)), "w")
        winItem.submenu = win
        main.addItem(winItem)
        NSApp.windowsMenu = win
        NSApp.mainMenu = main
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.activate(ignoringOtherApps: true)
app.run()
