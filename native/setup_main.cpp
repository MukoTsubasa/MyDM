#include "setup_engine.h"
#include <thread>
#include <memory>
#include <vector>
#include <algorithm>

namespace setup {
constexpr UINT progressMessage = WM_APP + 1, doneMessage = WM_APP + 2;

int dpiOf(HWND window) {
    using Fn = UINT (WINAPI*)(HWND);
    static Fn fn = [] {
        HMODULE user = GetModuleHandleW(L"user32.dll");
        return user ? reinterpret_cast<Fn>(GetProcAddress(user, "GetDpiForWindow")) : nullptr;
    }();
    UINT dpi = fn && window ? fn(window) : 96;
    return dpi ? int(dpi) : 96;
}
int px(int logical, int dpi) { return MulDiv(logical, dpi, 96); }

struct Wizard {
    Layout layout;
    Options options;
    bool removing = false, busy = false, complete = false, failed = false;
    bool modesShown = true;
    int page = 0; // 0 = install/uninstall form, 1 = progress, 2 = completion
    HFONT regular = nullptr, heading = nullptr;
    std::thread worker;
    ~Wizard() {
        if (worker.joinable()) worker.join();
        if (regular) DeleteObject(regular);
        if (heading) DeleteObject(heading);
    }
};
Text field(HWND window, int id) {
    wchar_t buf[32768]{};
    GetDlgItemTextW(window, id, buf, std::size(buf));
    return buf;
}
void show(HWND window, int id, bool visible) {
    if (HWND child = GetDlgItem(window, id))
        ShowWindow(child, visible ? SW_SHOW : SW_HIDE);
}
void place(HWND window, int id, const RECT& r) {
    if (HWND child = GetDlgItem(window, id))
        SetWindowPos(child, nullptr, r.left, r.top, r.right - r.left, r.bottom - r.top,
                     SWP_NOZORDER | SWP_NOACTIVATE);
}
int textWidth(HWND window, int id) {
    HWND child = GetDlgItem(window, id);
    if (!child) return 0;
    Text text = field(window, id);
    if (text.empty()) return 0;
    HDC dc = GetDC(child);
    HFONT font = reinterpret_cast<HFONT>(SendMessageW(child, WM_GETFONT, 0, 0));
    HGDIOBJ old = SelectObject(dc, font ? font : GetStockObject(DEFAULT_GUI_FONT));
    SIZE size{};
    GetTextExtentPoint32W(dc, text.c_str(), int(text.size()), &size);
    SelectObject(dc, old);
    ReleaseDC(child, dc);
    return size.cx;
}
int textHeight(HWND window, int id, int width) {
    HWND child = GetDlgItem(window, id);
    if (!child || width <= 0) return 0;
    Text text = field(window, id);
    if (text.empty()) return 0;
    HDC dc = GetDC(child);
    HFONT font = reinterpret_cast<HFONT>(SendMessageW(child, WM_GETFONT, 0, 0));
    HGDIOBJ old = SelectObject(dc, font ? font : GetStockObject(DEFAULT_GUI_FONT));
    RECT r{0, 0, width, 0};
    DrawTextW(dc, text.c_str(), -1, &r, DT_CALCRECT | DT_WORDBREAK | DT_NOPREFIX);
    SelectObject(dc, old);
    ReleaseDC(child, dc);
    return r.bottom;
}
HFONT makeFont(int dpi, bool bold) {
    return CreateFontW(-MulDiv(bold ? 11 : 9, dpi, 72), 0, 0, 0, bold ? FW_BOLD : FW_NORMAL,
        FALSE, FALSE, FALSE, DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
        CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE, L"Segoe UI");
}
void applyFonts(HWND window, Wizard& w) {
    int dpi = dpiOf(window);
    HFONT regular = makeFont(dpi, false), heading = makeFont(dpi, true);
    HWND title = GetDlgItem(window, 101);
    for (HWND child = GetWindow(window, GW_CHILD); child; child = GetWindow(child, GW_HWNDNEXT)) {
        HFONT font = child == title && heading ? heading : regular;
        if (font) SendMessageW(child, WM_SETFONT, reinterpret_cast<WPARAM>(font), FALSE);
    }
    if (w.regular) DeleteObject(w.regular);
    if (w.heading) DeleteObject(w.heading);
    w.regular = regular;
    w.heading = heading;
}
void darkCaption(HWND window) {
    HMODULE dwm = GetModuleHandleW(L"dwmapi.dll");
    if (!dwm) dwm = LoadLibraryW(L"dwmapi.dll");
    if (!dwm) return;
    using SetAttribute = HRESULT (WINAPI*)(HWND, DWORD, LPCVOID, DWORD);
    auto set = reinterpret_cast<SetAttribute>(GetProcAddress(dwm, "DwmSetWindowAttribute"));
    if (!set) return;
    BOOL dark = TRUE;
    for (DWORD attribute : {20u, 19u}) set(window, attribute, &dark, sizeof(dark));
    // Explicit caption colors are honoured on Windows 11; the immersive dark
    // attribute above remains the Windows 10 fallback.
    DWORD caption = 0x001d1d1d, text = 0x00eeeeee;
    set(window, 35, &caption, sizeof(caption));
    set(window, 36, &text, sizeof(text));
}
void resizeClient(HWND window, int clientWidth, int clientHeight) {
    int dpi = dpiOf(window);
    RECT frame{0, 0, clientWidth, clientHeight};
    DWORD style = DWORD(GetWindowLongW(window, GWL_STYLE));
    DWORD exstyle = DWORD(GetWindowLongW(window, GWL_EXSTYLE));
    using AdjustFn = BOOL (WINAPI*)(LPRECT, DWORD, BOOL, DWORD, UINT);
    static AdjustFn adjust = [] {
        HMODULE user = GetModuleHandleW(L"user32.dll");
        return user ? reinterpret_cast<AdjustFn>(GetProcAddress(user, "AdjustWindowRectExForDpi")) : nullptr;
    }();
    if (adjust) adjust(&frame, style, FALSE, exstyle, UINT(dpi));
    else AdjustWindowRectEx(&frame, style, FALSE, exstyle);
    POINT cursor{};
    GetCursorPos(&cursor);
    MONITORINFO monitor{sizeof(monitor)};
    GetMonitorInfoW(MonitorFromPoint(cursor, MONITOR_DEFAULTTONEAREST), &monitor);
    const RECT work = monitor.rcWork;
    int width = (std::min)(int(frame.right - frame.left), int(work.right - work.left));
    int height = (std::min)(int(frame.bottom - frame.top), int(work.bottom - work.top));
    int x = work.left + (work.right - work.left - width) / 2;
    int y = work.top + (work.bottom - work.top - height) / 2;
    SetWindowPos(window, nullptr, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE);
}
// Rows are laid out in logical 96-DPI units and scaled when placed. The
// Python reference client sizes are minimums; content measurement can grow
// them so wrapped labels and buttons never clip.
void layoutInstall(HWND window, Wizard& w) {
    int dpi = dpiOf(window);
    int margin = px(12, dpi);
    int browseWidth = px(62, dpi);
    int gap = px(6, dpi);
    bool modes = w.modesShown;
    int width = px(modes ? 480 : 374, dpi);
    int required = margin * 2 + px(220, dpi) + gap + browseWidth;
    for (int id : {101, 102, 105, 108, 109, 110, 111, 112})
        required = (std::max)(required, margin * 2 + textWidth(window, id));
    if (modes)
        required = (std::max)(required, margin * 2 + textWidth(window, 106) +
                             px(14, dpi) + textWidth(window, 107));
    width = (std::max)(width, required);

    struct Row { int id; int height; int gap; };
    std::vector<Row> rows;
    auto line = [&](int id, int gapAfter) {
        rows.push_back({id, (std::max)(px(14, dpi),
                         textHeight(window, id, width - 2 * margin)), gapAfter});
    };
    line(101, px(8, dpi));
    line(102, px(2, dpi));
    rows.push_back({103, px(23, dpi), px(8, dpi)});
    line(105, px(5, dpi));
    if (modes) rows.push_back({106, px(18, dpi), px(5, dpi)});
    for (int id : {108, 109, 110, 111, 112}) line(id, px(2, dpi));
    rows.push_back({IDOK, px(23, dpi), 0});

    int content = margin * 2;
    for (const auto& row : rows) content += row.height + row.gap;
    int target = (std::max)(px(modes ? 338 : 267, dpi), content);
    int extra = target - content, gaps = int(rows.size());
    if (gaps && extra > 0)
        for (auto& row : rows) row.gap += extra / gaps;

    for (int id = 101; id <= 114; ++id) if (id != 103 && id != 104) show(window, id, false);
    show(window, IDOK, false);
    show(window, IDCANCEL, false);
    int y = margin;
    for (const auto& row : rows) {
        if (row.id == 103) {
            RECT entry{margin, y, width - margin - browseWidth - gap, y + row.height};
            RECT browse{width - margin - browseWidth, y, width - margin, y + row.height};
            place(window, 103, entry);
            place(window, 104, browse);
            show(window, 103, true);
            show(window, 104, true);
        } else if (row.id == 106) {
            int radioWidth = (width - 2 * margin - px(14, dpi)) / 2;
            RECT first{margin, y, margin + radioWidth, y + row.height};
            RECT second{margin + radioWidth + px(14, dpi), y, width - margin, y + row.height};
            place(window, 106, first);
            place(window, 107, second);
            show(window, 106, true);
            show(window, 107, true);
        } else if (row.id == IDOK) {
            int buttonWidth = px(64, dpi);
            RECT ok{width - margin - buttonWidth, y, width - margin, y + row.height};
            RECT cancel{ok.left - gap - buttonWidth, y, ok.left - gap, y + row.height};
            place(window, IDOK, ok);
            place(window, IDCANCEL, cancel);
            show(window, IDOK, true);
            show(window, IDCANCEL, true);
        } else {
            RECT box{margin, y, width - margin, y + row.height};
            place(window, row.id, box);
            show(window, row.id, true);
        }
        y += row.height + row.gap;
    }
    resizeClient(window, width, target);
}
void layoutUninstall(HWND window, Wizard& w) {
    int dpi = dpiOf(window);
    int margin = px(14, dpi);
    int gap = px(8, dpi);
    int width = px(442, dpi);
    for (int id : {101, 108})
        width = (std::max)(width, margin * 2 + textWidth(window, id));

    struct Row { int id; int height; int gap; };
    std::vector<Row> rows;
    auto line = [&](int id, int gapAfter, int minimum) {
        rows.push_back({id, (std::max)(px(minimum, dpi),
                         textHeight(window, id, width - 2 * margin)), gapAfter});
    };
    line(101, px(8, dpi), 18);
    line(102, px(8, dpi), 28);
    line(108, px(8, dpi), 16);
    line(105, px(12, dpi), 28);
    rows.push_back({IDOK, px(23, dpi), 0});

    int content = margin * 2;
    for (const auto& row : rows) content += row.height + row.gap;
    int target = (std::max)(px(258, dpi), content);
    int extra = target - content, gaps = int(rows.size());
    if (gaps && extra > 0)
        for (auto& row : rows) row.gap += extra / gaps;

    for (int id = 101; id <= 114; ++id) show(window, id, false);
    show(window, IDOK, false);
    show(window, IDCANCEL, false);
    int y = margin;
    for (const auto& row : rows) {
        if (row.id == IDOK) {
            int buttonWidth = px(64, dpi);
            RECT cancel{width - margin - buttonWidth, y, width - margin, y + row.height};
            RECT ok{cancel.left - gap - buttonWidth, y, cancel.left - gap, y + row.height};
            place(window, IDOK, ok);
            place(window, IDCANCEL, cancel);
            show(window, IDOK, true);
            show(window, IDCANCEL, true);
        } else {
            RECT box{margin, y, width - margin, y + row.height};
            place(window, row.id, box);
            show(window, row.id, true);
        }
        y += row.height + row.gap;
    }
    resizeClient(window, width, target);
}
void layoutProgress(HWND window, Wizard& w, bool done, bool failed) {
    (void)failed;
    int dpi = dpiOf(window);
    int margin = px(10, dpi);
    int width = (std::max)(px(374, dpi), margin * 2 + textWidth(window, 101));
    for (int id = 101; id <= 114; ++id) show(window, id, false);
    show(window, IDOK, false);
    show(window, IDCANCEL, false);

    int y = margin;
    int headingHeight = (std::max)(px(18, dpi), textHeight(window, 101, width - 2 * margin));
    RECT heading{margin, y, width - margin, y + headingHeight};
    place(window, 101, heading);
    show(window, 101, true);
    y += headingHeight + px(10, dpi);

    int destinationHeight = (std::max)(px(16, dpi), textHeight(window, 102, width - 2 * margin));
    RECT destination{margin, y, width - margin, y + destinationHeight};
    place(window, 102, destination);
    show(window, 102, true);
    y += destinationHeight + px(8, dpi);

    int barHeight = px(12, dpi);
    RECT bar{margin, y, width - margin, y + barHeight};
    place(window, 113, bar);
    show(window, 113, true);
    y += barHeight + px(8, dpi);

    int detailWidth = width - 2 * margin;
    int detailHeight = (std::max)(px(18, dpi), textHeight(window, 114, detailWidth) + px(4, dpi));
    int buttonWidth = px(64, dpi), buttonHeight = px(23, dpi);
    int target = px(done ? 194 : 152, dpi);
    int needed = y + detailHeight + px(8, dpi) + (done ? buttonHeight : 0) + margin;
    target = (std::max)(target, needed);
    if (done) {
        RECT ok{width - margin - buttonWidth, target - margin - buttonHeight,
                width - margin, target - margin};
        place(window, IDOK, ok);
        show(window, IDOK, true);
        detailHeight = (std::max)(detailHeight, int(ok.top) - px(8, dpi) - y);
    } else {
        detailHeight = (std::max)(detailHeight, target - margin - y);
    }
    RECT detail{margin, y, width - margin, y + detailHeight};
    place(window, 114, detail);
    show(window, 114, true);
    resizeClient(window, width, target);
}
void layoutPage(HWND window, Wizard& w) {
    if (w.removing) layoutUninstall(window, w);
    else if (w.page == 0) layoutInstall(window, w);
    else layoutProgress(window, w, w.page == 2, w.failed);
}
void detect(HWND window, Wizard& w) {
    Text old;
    bool native = false;
    try {
        auto dir = destination(field(window, 103));
        old = w.layout.effectiveVersion(dir);
        if (old.empty() && fs::is_regular_file(dir / app)) old = L"unknown";
        auto identity = install_identity::read(dir / app);
        native = install_identity::native(identity);
        if (native) old = identity.version;
    } catch (...) {}
    SetDlgItemTextW(window, 105, old.empty() ? L"New installation" :
        (L"Existing MyDM installation: " + old).c_str());
    // Only an embedded native identity can preselect Update. Legacy Python or
    // old loose-marker installs require an explicit Overwrite choice, which
    // the worker enforces as well.
    bool newer = native && versionParts(old) != std::array<int,3>{} &&
                 versionParts(old) < versionParts(w.options.version);
    EnableWindow(GetDlgItem(window, 106), newer);
    CheckDlgButton(window, 106, newer ? BST_CHECKED : BST_UNCHECKED);
    CheckDlgButton(window, 107, BST_UNCHECKED);
    bool modes = !old.empty();
    bool changed = modes != w.modesShown;
    w.modesShown = modes;
    if (changed) layoutInstall(window, w);
}
void browse(HWND window) {
    IFileDialog* dialog = nullptr;
    if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER,
                                IID_IFileDialog, reinterpret_cast<void**>(&dialog)))) return;
    dialog->SetOptions(FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST);
    // The Python wizard starts browsing at the user's home folder.
    Text home = env(L"USERPROFILE");
    IShellItem* start = nullptr;
    if (!home.empty() && SUCCEEDED(SHCreateItemFromParsingName(home.c_str(), nullptr,
            IID_IShellItem, reinterpret_cast<void**>(&start)))) {
        dialog->SetFolder(start);
        start->Release();
    }
    IShellItem* item = nullptr;
    if (SUCCEEDED(dialog->Show(window)) && SUCCEEDED(dialog->GetResult(&item))) {
        PWSTR name = nullptr;
        if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &name))) {
            SetDlgItemTextW(window, 103, name);
            CoTaskMemFree(name);
        }
        item->Release();
    }
    dialog->Release();
}
void launch(const Options& o) {
    Path dir = destination(o.dir);
    Text cmd = L"\"" + (dir/app).wstring() + L"\"";
    PROCESS_INFORMATION process{};
    STARTUPINFOW start{sizeof(start)};
    require(CreateProcessW((dir/app).c_str(), cmd.data(), nullptr, nullptr, FALSE,
                           0, nullptr, dir.c_str(), &start, &process), "Could not launch MyDM.");
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
}
void start(HWND window, Wizard& w) {
    auto& o = w.options;
    auto checked = [&](int id) { return IsDlgButtonChecked(window, id) == BST_CHECKED; };
    w.failed = false;
    if (w.removing) {
        o.full = !checked(108);
        if (o.full && MessageBoxW(window, L"Delete MyDM settings and download history?",
                                  L"Full uninstall", MB_YESNO|MB_ICONQUESTION) != IDYES) return;
    } else {
        o.dir = field(window, 103);
        if (o.dir.empty()) {
            MessageBoxW(window, L"Choose an installation folder.", L"MyDM installer", MB_OK|MB_ICONERROR);
            return;
        }
        auto dir = destination(o.dir);
        verifyTarget(w.layout, dir, false);
        auto found = w.layout.effectiveVersion(dir);
        bool existing = fs::is_regular_file(dir / app) || !w.layout.registered().empty();
        require(!existing || checked(107) ||
                (checked(106) && versionParts(found) != std::array<int,3>{} &&
                 versionParts(found) < versionParts(o.version)),
                "Select Overwrite to replace this installed version.");
        o.replace = checked(107);
        o.shortcut = checked(108);
        o.menu = checked(109);
        o.registerHost = checked(110);
        o.startup = checked(111);
        o.launch = checked(112);
        SetDlgItemTextW(window, 101, (L"Installing MyDM " + o.version + L" Beta").c_str());
        SetDlgItemTextW(window, 102, (L"Destination: " + o.dir).c_str());
        SetDlgItemTextW(window, 114, L"Preparing installation...");
        w.page = 1;
        layoutProgress(window, w, false, false);
    }
    show(window, IDCANCEL, false);
    show(window, IDOK, false);
    if (w.removing) {
        EnableWindow(GetDlgItem(window, IDOK), FALSE);
        EnableWindow(GetDlgItem(window, IDCANCEL), FALSE);
    }
    w.busy = true;
    w.worker = std::thread([window,&w] {
        HRESULT init = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
        auto error = std::make_unique<Text>();
        try {
            if (w.removing) removeInstalled(w.layout, w.options);
            else install(w.layout, w.options, [window](int percent, const Text& message) {
                SendMessageW(window, progressMessage, percent, reinterpret_cast<LPARAM>(message.c_str()));
            });
        } catch (const std::exception& ex) {
            *error = utf8_to_wide_lenient(ex.what());
        }
        if (SUCCEEDED(init)) CoUninitialize();
        PostMessageW(window, doneMessage, 0, reinterpret_cast<LPARAM>(error.release()));
    });
}
INT_PTR CALLBACK dialogProc(HWND window, UINT msg, WPARAM wp, LPARAM lp) {
    auto* w = reinterpret_cast<Wizard*>(GetWindowLongPtrW(window,DWLP_USER));
    if (msg == WM_INITDIALOG) {
        w = reinterpret_cast<Wizard*>(lp);
        SetWindowLongPtrW(window, DWLP_USER, lp);
        SendMessageW(window, WM_SETICON, ICON_BIG, reinterpret_cast<LPARAM>(
            LoadIconW(GetModuleHandleW(nullptr), MAKEINTRESOURCEW(1))));
        darkCaption(window);
        applyFonts(window, *w);
        if (w->removing) {
            SetWindowTextW(window, L"Uninstall MyDM Beta");
            SetDlgItemTextW(window,101,L"Uninstall MyDM Beta");
            SetDlgItemTextW(window,102,(L"Installed at: " + w->options.dir).c_str());
            SetDlgItemTextW(window,105,L"Downloaded files outside the app folder will not be deleted.");
            SetDlgItemTextW(window,108,L"Keep settings and download history");
            SetDlgItemTextW(window,IDOK,L"Uninstall");
            SetDlgItemTextW(window,IDCANCEL,L"Cancel");
            CheckDlgButton(window,108,w->options.full ? BST_UNCHECKED : BST_CHECKED);
            layoutUninstall(window,*w);
        } else {
            Text title = L"Install MyDM " + w->options.version + L" Beta";
            SetWindowTextW(window,title.c_str());
            SetDlgItemTextW(window,101,title.c_str());
            SetDlgItemTextW(window,102,L"Destination folder:");
            SetDlgItemTextW(window,104,L"Browse\u2026");
            SetDlgItemTextW(window,106,L"Update existing installation");
            SetDlgItemTextW(window,107,L"Overwrite / repair installation");
            SetDlgItemTextW(window,108,L"Create Desktop shortcut");
            SetDlgItemTextW(window,109,L"Create Start Menu folder");
            SetDlgItemTextW(window,110,L"Register browser native host");
            SetDlgItemTextW(window,111,L"Launch on Windows startup");
            SetDlgItemTextW(window,112,L"Open MyDM after install");
            SetDlgItemTextW(window,IDOK,L"Install");
            SetDlgItemTextW(window,IDCANCEL,L"Cancel");
            SetDlgItemTextW(window,103,w->options.dir.c_str());
            int id = 108;
            for (bool value : {w->options.shortcut, w->options.menu, w->options.registerHost,
                               w->options.startup, w->options.launch})
                CheckDlgButton(window,id++,value ? BST_CHECKED : BST_UNCHECKED);
            detect(window,*w);
            layoutInstall(window,*w);
        }
        return TRUE;
    }
    if (!w) return FALSE;
    if (msg == WM_DPICHANGED) {
        // Rebuild fonts and rows at the new scale; checked states live on the
        // controls and are preserved because they are only repositioned.
        applyFonts(window, *w);
        layoutPage(window, *w);
        return TRUE;
    }
    if (msg == progressMessage) {
        SendDlgItemMessageW(window,113,PBM_SETPOS,wp,0);
        SetDlgItemTextW(window,114,reinterpret_cast<const wchar_t*>(lp));
        return TRUE;
    }
    if (msg == doneMessage) {
        std::unique_ptr<Text> error(reinterpret_cast<Text*>(lp));
        w->worker.join();
        w->failed = !error->empty();
        if (w->removing) {
            if (!w->failed) {
                MessageBoxW(window, L"MyDM has been uninstalled.", L"MyDM uninstall",
                            MB_OK|MB_ICONINFORMATION);
                EndDialog(window,0);
            } else {
                // Keep the original install path and dialog so Uninstall can
                // be retried after the error is dismissed.
                MessageBoxW(window, error->c_str(), L"MyDM uninstall", MB_OK|MB_ICONERROR);
                show(window,IDOK,true);
                show(window,IDCANCEL,true);
                EnableWindow(GetDlgItem(window,IDOK),TRUE);
                EnableWindow(GetDlgItem(window,IDCANCEL),TRUE);
                w->busy = false;
                w->complete = false;
                layoutUninstall(window,*w);
            }
            return TRUE;
        }
        if (w->failed) SetDlgItemTextW(window,114,(L"Installation failed: " + *error).c_str());
        else SetDlgItemTextW(window,114,L"Installation complete.");
        Text message = w->failed ? *error :
            L"MyDM " + w->options.version + L" Beta was installed successfully.";
        // Python shows the completion prompt before adding Finish/Close.
        MessageBoxW(window,message.c_str(),L"MyDM installer",
                    MB_OK|(w->failed ? MB_ICONERROR : MB_ICONINFORMATION));
        SetDlgItemTextW(window,IDOK,w->failed ? L"Close" : L"Finish");
        w->page = 2;
        layoutProgress(window,*w,true,w->failed);
        SetFocus(GetDlgItem(window,IDOK));
        w->busy = false;
        w->complete = true;
        return TRUE;
    }
    if (msg == WM_CLOSE || (msg == WM_COMMAND && LOWORD(wp) == IDCANCEL)) {
        if (!w->busy) EndDialog(window,w->failed ? 1 : 0);
        return TRUE;
    }
    if (msg != WM_COMMAND || w->busy) return FALSE;
    try {
        if (LOWORD(wp) == 103 && HIWORD(wp) == EN_CHANGE) detect(window,*w);
        else if (LOWORD(wp) == 104) browse(window);
        else if (LOWORD(wp) == IDOK) {
            if (!w->complete) start(window,*w);
            else {
                if (!w->failed && w->options.launch) {
                    try { launch(w->options); }
                    catch (const std::exception& error) {
                        MessageBoxW(window,utf8_to_wide_lenient(error.what()).c_str(),
                                    L"MyDM installer",MB_ICONERROR);
                        return TRUE;
                    }
                }
                EndDialog(window,w->failed ? 1 : 0);
            }
        } else return FALSE;
    } catch (const std::exception& error) {
        MessageBoxW(window,utf8_to_wide_lenient(error.what()).c_str(),L"MyDM installer",MB_ICONERROR);
    }
    return TRUE;
}

int run(HINSTANCE instance, int argc, wchar_t** argv) {
#ifdef MYDM_SETUP_TEST_BUILD
    // Test-only build (asInvoker, separate executable name): refuse to run
    // outside an isolated registry/profile namespace.
    require(!env(L"MYDM_SETUP_TEST_ID").empty(),
            "This test build requires MYDM_SETUP_TEST_ID.");
#endif
    Wizard w;
    auto& o = w.options;
#ifdef MYDM_SETUP_TEST_BUILD
    if (argc == 4 && Text(argv[1]) == L"--test-owned-process")
        return ownedProcessPath(Path(argv[3]), Path(argv[2])) ? 0 : 1;
#endif
    w.removing = !FindResourceW(instance,MAKEINTRESOURCEW(200),MAKEINTRESOURCEW(10));
    require(!w.removing || !_wcsicmp(module().filename().c_str(), uninstall),
            "The installer is missing its embedded package.");
    wchar_t version[64]{};
    require(LoadStringW(instance,300,version,64) > 0, "Missing setup version.");
    o.version = version;
    Path registered = w.layout.registered();
    o.dir = registered.empty() ? (w.layout.defaultDir()).wstring()
                               : registered.wstring();
    for (int i=1; i<argc; ++i) {
        Text arg = argv[i];
        if (arg == L"--install-dir" && i+1 < argc) { o.dir = argv[++i]; if (!w.removing) o.silent = true; }
        else if (w.removing && arg == L"--yes") o.silent = true;
        else if (w.removing && arg == L"--full") o.full = true;
        else if (arg == L"--no-shortcut") o.shortcut = false;
        else if (arg == L"--no-start-menu") o.menu = false;
        else if (arg == L"--no-launch") o.launch = false;
        else if (arg == L"--no-host") o.registerHost = false;
        else if (arg == L"--startup") o.startup = true;
        else if (arg == L"--replace") o.replace = true;
        else if (arg == L"--extension-id" && i+1 < argc) o.extensionId = argv[++i];
        else return 2;
    }
    if (w.removing) {
        require(!registered.empty(), "No native installation was found.");
        require(same(registered, Path(o.dir)), "The specified folder is not the registered installation.");
        if (same(module(),registered / uninstall)) {
            auto helper = w.layout.uninstallerDir / uninstall;
            Path local = registered / uninstall;
            require(fs::is_regular_file(helper) && fs::is_regular_file(local),
                    "The uninstall helper is missing.");
            checkPath(helper);
            checkPath(local);
            require(sameContents(helper, local),
                    "The external uninstall helper does not match this installation.");
            Text cmd = L"\"" + helper.wstring() + L"\"";
            if (o.silent) cmd += L" --yes";
            if (o.full) cmd += L" --full";
            STARTUPINFOW si{sizeof(si)};
            PROCESS_INFORMATION pi{};
            require(CreateProcessW(helper.c_str(),cmd.data(),nullptr,nullptr,FALSE,0,nullptr,
                                   helper.parent_path().c_str(),&si,&pi), "Cannot open the uninstall helper.");
            CloseHandle(pi.hProcess); CloseHandle(pi.hThread);
            return 0;
        }
    }
    if (!o.silent)
        return int(DialogBoxParamW(instance, MAKEINTRESOURCEW(w.removing ? 120 : 100),
                                   nullptr, dialogProc, reinterpret_cast<LPARAM>(&w)));
    if (w.removing) removeInstalled(w.layout,o);
    else {
        install(w.layout,o,[](int,const Text&){});
        if (o.launch) launch(o);
    }
    return 0;
}
} // namespace setup

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE, wchar_t*, int) {
    INITCOMMONCONTROLSEX controls{sizeof(controls), ICC_PROGRESS_CLASS};
    InitCommonControlsEx(&controls);
    CoInitializeEx(nullptr,COINIT_APARTMENTTHREADED);
    int argc = 0;
    auto argv = CommandLineToArgvW(GetCommandLineW(),&argc);
    int result = 1;
    try { result = setup::run(instance, argc, argv); }
    catch (const std::exception& ex) {
        if (argc <= 1) MessageBoxW(nullptr,zip_extract::utf8_to_wide_lenient(ex.what()).c_str(),
                                   setup::label,MB_ICONERROR);
        else fprintf(stderr, "MyDM setup: %s\n", ex.what());
    }
    LocalFree(argv);
    CoUninitialize();
    return result;
}
