#pragma once
#include "native_theme_controls.h"

// Win32 dialog implementations for the P0 UI-parity gaps (duplicate prompt
// and capture File Info prompt). Header-only and self-contained: each dialog
// registers its own custom window class once, runs a modal message loop in
// the style of main.cpp's prompt_proc/prompt_number (the modal loop owns
// WM_QUIT via WM_DESTROY -> PostQuitMessage, the parent window is disabled
// for the duration and re-enabled/refocused afterwards), and treats
// WM_CLOSE / Esc / Cancel identically. No Store, SQLite, network or registry
// access happens here: callers pass pure display strings (built from the
// ui_parity.h decision models) and receive a ui_parity choice plus the
// edited prompt fields. Remaining integration work is tracked in
// native/UI_PARITY.md.
//
// Python behaviours mirrored (live code wins):
//  * DuplicateDialog (app/main.py:518-553), fed by _check_duplicate
//    (app/main.py:2848-2882) after classify_duplicate has decided a prompt
//    is required: headline differs for same-URL vs same-name, existing-file
//    rows come from the first match (Name/Size/Source), buttons are
//    Overwrite / Use numbered name / Cancel. This header widens the row
//    display to every match (filename/path/date/size/source) because the
//    native caller needs to show what Overwrite would remove; the choice
//    semantics are unchanged and are applied by apply_duplicate_choice.
//  * FileInfoDialog (app/main.py:332-515), fed by decide_capture_prompt
//    (app/main.py:2884-2936): URL shown but its result value is always the
//    original, category combobox, queue combobox only when the queue panel
//    is shown, Save As path with browse, size line, "Remember this path
//    for this category" checkbox, editable description, buttons
//    Download Later / Start Download / Cancel. Python probes the size
//    asynchronously inside the dialog (app/main.py:464-499); here the
//    caller supplies size_display (and may probe before showing), so this
//    header never touches the network. The dedicated Cookie value from
//    _finish (app/main.py:512) is caller-side only: inputs here carry a
//    bool has_dedicated_cookies and nothing else credential-shaped, and
//    outgoing safe_headers are re-sanitized on collect.

#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <commdlg.h>

#include "dpi_scale.h"
#include "dialog_layout.h"
#include "ui_parity.h"

#include <cstdint>
#include <functional>
#include <cstdio>
#include <string>
#include <utility>
#include <vector>

namespace ui_dialogs {

// ---------------------------------------------------------------------------
// Pure helpers (also exercised by the compile harness without opening
// windows; the show_* functions below are the only Win32 entry points).
// ---------------------------------------------------------------------------

// core/utils.py format_size: "0 B" for empty/negative, whole bytes below
// 1 KiB, two decimals above. (Printf rounding differs from Python's
// round-half-even only on exact .5 cases; display-only.)
inline std::string format_size_display(std::int64_t bytes) {
    if (bytes <= 0) return "0 B";
    static const char* units[] = {"B", "KB", "MB", "GB", "TB"};
    double value = static_cast<double>(bytes);
    int i = 0;
    while (value >= 1024.0 && i < 4) {
        value /= 1024.0;
        ++i;
    }
    char buf[32];
    if (i == 0)
        std::snprintf(buf, sizeof(buf), "%.0f %s", value, units[i]);
    else
        std::snprintf(buf, sizeof(buf), "%.2f %s", value, units[i]);
    return buf;
}

// Strip anything credential-shaped from a prompt field set. decide_
// capture_prompt already sanitizes, but a caller hand-building PromptFields
// must not be able to smuggle a Cookie/Authorization value through a
// dialog. Safe headers are re-filtered with the ui_parity allowlist.
inline ui_parity::PromptFields sanitized_edited_fields(
        ui_parity::PromptFields fields) {
    fields.safe_headers =
        ui_parity::sanitized_prompt_headers(fields.safe_headers);
    return fields;
}

// ---------------------------------------------------------------------------
// Duplicate dialog
// ---------------------------------------------------------------------------

// One existing-file row as display strings. date_display is caller-formatted
// (the native Row has no date column today; empty renders as unknown).
struct DuplicateExistingRow {
    std::string filename;
    std::string path;
    std::string date_display;
    std::string size_display;
    std::string source_url;
    std::string status;
};

struct DuplicateDialogInput {
    bool same_url = false;  // headline: exact link vs same name
    std::vector<DuplicateExistingRow> existing;
    std::string candidate_filename;
    std::string candidate_path;  // dest_dir + filename, when known
    std::string candidate_url;
    std::string suggested_numbered_filename;  // shown in the body text
};

// Build display input from a classify_duplicate decision. Rows come from
// decision.matches in order (Python shows matches[0]; showing all matches
// is the native widening noted above). date_display stays empty here
// because ExistingDownload carries no date; pass rows of your own when a
// date is available.
inline DuplicateDialogInput make_duplicate_dialog_input(
        const ui_parity::DuplicateDecision& decision) {
    DuplicateDialogInput in;
    in.same_url = decision.same_url;
    in.candidate_filename = decision.candidate_filename;
    in.candidate_path = decision.target_path;
    in.candidate_url = decision.matches.empty() ? std::string()
                                                : decision.matches.front().url;
    in.suggested_numbered_filename = decision.suggested_numbered_filename;
    for (const ui_parity::ExistingDownload& row : decision.matches) {
        DuplicateExistingRow r;
        r.filename = row.filename;
        r.path = !row.path.empty()
                     ? row.path
                     : ui_parity::join_path(decision.dest_dir, row.filename);
        r.size_display = format_size_display(row.total_size);
        r.source_url = !row.source_url.empty() ? row.source_url : row.url;
        r.status = row.status;
        in.existing.push_back(std::move(r));
    }
    return in;
}

// ---------------------------------------------------------------------------
// File Info dialog
// ---------------------------------------------------------------------------

// PromptFields-like input. `fields` is the ui_parity field set produced by
// decide_capture_prompt (already credential-free); the dialog edits only
// filename/dest_path/category/queue/description/remember and carries the
// rest through untouched. There is deliberately no cookie-string field:
// has_dedicated_cookies below (mirrored in fields) is boolean-only.
using FolderForCategory = std::function<std::string(const std::string&)>;
using AskForString = std::function<bool(HWND parent, std::wstring& out)>;

struct FileInfoDialogInput {
    ui_parity::PromptFields fields;
    std::vector<std::string> category_choices;  // empty -> just fields.category
    std::vector<std::string> queue_choices;     // empty -> just fields.queue
    bool queue_visible = false;    // legacy derivations kept for harness compat
    bool queue_editable = false;
    bool remember_visible = false; // legacy derivation kept for harness compat
    bool remember_checked = false;
    std::string size_display;      // caller-probed; "" -> em dash in dialog
    // Optional nonblocking size probe polled by the dialog's timer. Return
    // true once the worker finished and fill bytes (0 = unknown). Python
    // probes inside the dialog (app/main.py:464-499); the caller owns the
    // worker so this header never touches the network or blocks.
    std::function<bool(std::int64_t& bytes)> poll_probed_size;
    bool has_dedicated_cookies = false;  // boolean only, by design
    // Python-faithful seams (app/main.py:369-374,383-390,421-448):
    // show_queue_panel is the config gate for the queue row (the legacy
    // overload derives it from fields.queue_editable); the resolver maps
    // a category name to its folder without touching the store here.
    bool show_queue_panel = false;
    FolderForCategory folder_for_category;
    AskForString prompt_for_string;
    // Optional one-shot prompt shown above this dialog right after it appears.
    // Returning true means the caller handled the row externally: the dialog
    // closes without applying a normal File Info choice. Returning false
    // re-enables the dialog so the user can finish it normally.
    std::function<bool(HWND)> prompt_over_self;
};

struct FileInfoDialogResult {
    ui_parity::CapturePromptChoice choice =
        ui_parity::CapturePromptChoice::cancel;
    ui_parity::PromptFields edited;  // sanitized on collect
    bool remember_checked = false;
    bool overlay_handled = false;
};

// Build dialog input from a decide_capture_prompt decision. Queue
// visibility/editability and remember visibility mirror the PromptFields
// flags the model already computed (queue panel / prompt path only).
inline FileInfoDialogInput make_file_info_dialog_input(
        const ui_parity::CapturePromptDecision& decision,
        std::vector<std::string> category_choices = {},
        std::vector<std::string> queue_choices = {},
        bool show_queue_panel = false,
        FolderForCategory folder_for_category = {},
        AskForString prompt_for_string = {}) {
    FileInfoDialogInput in;
    in.fields = sanitized_edited_fields(decision.fields);
    in.category_choices = std::move(category_choices);
    in.queue_choices = std::move(queue_choices);
    in.queue_visible = in.fields.queue_editable;
    in.queue_editable = in.fields.queue_editable;
    in.remember_visible = in.fields.remember_editable;
    in.show_queue_panel = show_queue_panel;
    in.folder_for_category = std::move(folder_for_category);
    in.prompt_for_string = std::move(prompt_for_string);
    in.has_dedicated_cookies = in.fields.has_dedicated_cookies;
    if (in.fields.size_known &&
        in.fields.supplied_file_size > 0)
        in.size_display = format_size_display(in.fields.supplied_file_size);
    return in;
}

inline std::string remember_caption_for(const std::string& category) {
    return "Remember this path for \xE2\x80\x9C" + category +
           "\xE2\x80\x9D category";
}
inline std::string file_info_folder_for(const FileInfoDialogInput& in,
                                        const std::string& category) {
    if (in.folder_for_category) {
        std::string folder = in.folder_for_category(category);
        if (!folder.empty()) return folder;
    }
    return ui_parity::dirname_of(in.fields.dest_path);
}
inline std::string file_info_save_as_for(const std::string& folder,
                                         const std::string& filename) {
    std::string name = ui_parity::basename_of(filename);
    return ui_parity::join_path(folder,
                                name.empty() ? "download.mp4" : name);
}

// Convenience over apply_capture_prompt_choice for a finished dialog.
inline ui_parity::CaptureAcceptance file_info_acceptance(
        const ui_parity::CapturePromptDecision& decision,
        const FileInfoDialogResult& result) {
    return ui_parity::apply_capture_prompt_choice(
        decision, result.choice, result.edited, result.remember_checked);
}

// ---------------------------------------------------------------------------
// Win32 implementation
// ---------------------------------------------------------------------------

ui_parity::DuplicateChoice show_duplicate_dialog(
    HWND parent, const DuplicateDialogInput& input);
ui_parity::DuplicateChoice show_duplicate_dialog(
    HWND parent, const ui_parity::DuplicateDecision& decision);

FileInfoDialogResult show_file_info_dialog(
    HWND parent, const FileInfoDialogInput& input);
FileInfoDialogResult show_file_info_dialog(
    HWND parent, const ui_parity::CapturePromptDecision& decision,
    const std::vector<std::string>& category_choices = {},
    const std::vector<std::string>& queue_choices = {});

namespace detail {

inline std::wstring to_wide(const std::string& value) {
    if (value.empty()) return L"";
    int n = MultiByteToWideChar(CP_UTF8, 0, value.data(),
                                static_cast<int>(value.size()), nullptr, 0);
    if (!n) return L"";
    std::wstring out(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, value.data(),
                        static_cast<int>(value.size()), out.data(), n);
    return out;
}

inline std::string to_utf8(const std::wstring& value) {
    if (value.empty()) return {};
    int n = WideCharToMultiByte(CP_UTF8, 0, value.data(),
                                static_cast<int>(value.size()), nullptr, 0,
                                nullptr, nullptr);
    if (!n) return {};
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, value.data(),
                        static_cast<int>(value.size()), out.data(), n,
                        nullptr, nullptr);
    return out;
}

inline std::wstring edit_text(HWND control) {
    if (!control) return L"";
    int count = GetWindowTextLengthW(control);
    if (count < 0) return L"";
    std::wstring out(static_cast<size_t>(count) + 1, L'\0');
    GetWindowTextW(control, out.data(), count + 1);
    out.resize(static_cast<size_t>(count));
    return out;
}

inline HMENU menu_id(int id) {
    return reinterpret_cast<HMENU>(static_cast<INT_PTR>(id));
}

// Center a fixed-size popup on the parent window (or the screen when the
// parent is null), mirroring prompt_number's placement.
inline void centered_position(HWND parent, int width, int height,
                              int& x, int& y) {
    RECT area{};
    // A minimized window reports an off-screen rect (~-32000); centering on it
    // would place the dialog invisibly. Use the monitor work area instead.
    if (parent && !IsIconic(parent) && GetWindowRect(parent, &area) &&
        area.left > -10000 && area.top > -10000) {
        x = area.left + ((area.right - area.left) - width) / 2;
        y = area.top + ((area.bottom - area.top) - height) / 3;
        return;
    }
    RECT work{0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)};
    MONITORINFO monitor{};
    monitor.cbSize = sizeof(monitor);
    HMONITOR nearest = parent
        ? MonitorFromWindow(parent, MONITOR_DEFAULTTONEAREST)
        : MonitorFromPoint(POINT{0, 0}, MONITOR_DEFAULTTOPRIMARY);
    if (nearest && GetMonitorInfoW(nearest, &monitor)) work = monitor.rcWork;
    x = work.left + ((work.right - work.left) - width) / 2;
    y = work.top + ((work.bottom - work.top) - height) / 3;
}

// Bring an owned top-level window to the foreground. SetForegroundWindow
// is refused while another thread/process owns the foreground, so attach to
// that input queue, retry, detach, and finally flash the taskbar as a last
// resort. The window stays an owned WS_POPUP (never WS_CHILD).
inline void activate_owned_window(HWND window) {
    if (!window || !IsWindow(window)) return;
    ShowWindow(window, SW_SHOW);
    SetWindowPos(window, HWND_TOP, 0, 0, 0, 0,
                 SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
    BringWindowToTop(window);
    if (SetForegroundWindow(window)) return;
    const HWND foreground = GetForegroundWindow();
    const DWORD foreground_thread =
        foreground ? GetWindowThreadProcessId(foreground, nullptr) : 0;
    const DWORD current_thread = GetCurrentThreadId();
    bool attached = false;
    if (foreground_thread && foreground_thread != current_thread)
        attached =
            AttachThreadInput(current_thread, foreground_thread, TRUE) != FALSE;
    if (attached) {
        BringWindowToTop(window);
        SetForegroundWindow(window);
        AttachThreadInput(current_thread, foreground_thread, FALSE);
    }
    if (GetForegroundWindow() != window) {
        FLASHWINFO flash{};
        flash.cbSize = sizeof(flash);
        flash.hwnd = window;
        flash.dwFlags = FLASHW_ALL | FLASHW_TIMERNOFG;
        flash.uCount = 3;
        FlashWindowEx(&flash);
    }
}

// Modal loop shared by both dialogs, following prompt_number: disable the
// parent, show the dialog, pump until WM_QUIT (posted by the dialog's
// WM_DESTROY handler, so the outer app loop never sees it), then restore
// the parent and foreground/focus.
// own_parent=false keeps the main window enabled and never brings it forward
// (used by the File Info window, which is independent of the main GUI).
inline void run_modal(HWND parent, HWND dialog, bool own_parent = true) {
    if (own_parent && parent && IsWindow(parent)) EnableWindow(parent, FALSE);
    activate_owned_window(dialog);
    MSG message{};
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        if (!IsDialogMessageW(dialog, &message)) {
            TranslateMessage(&message);
            DispatchMessageW(&message);
        }
    }
    if (own_parent && parent && IsWindow(parent)) {
        EnableWindow(parent, TRUE);
        SetForegroundWindow(parent);
        SetFocus(parent);
    }
}

inline HWND add_control(const wchar_t* klass, const wchar_t* text,
                        DWORD style, int x, int y, int width, int height,
                        HWND parent, int id, HFONT font) {
    HWND control = CreateWindowExW(
        0, klass, text, WS_CHILD | WS_VISIBLE | style,
        px_for(parent, x), px_for(parent, y), px_for(parent, width),
        px_for(parent, height),
        parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (control && font)
        SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                     TRUE);
    return control;
}

inline HWND add_edit(HWND parent, const std::wstring& text, DWORD extra,
                     int x, int y, int width, int height, int id,
                     HFONT font) {
    HWND control = CreateWindowExW(
        WS_EX_CLIENTEDGE, L"EDIT", text.c_str(),
        WS_CHILD | WS_VISIBLE | WS_TABSTOP | extra, px_for(parent, x),
        px_for(parent, y), px_for(parent, width), px_for(parent, height),
        parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (control && font)
        SendMessageW(control, WM_SETFONT, reinterpret_cast<WPARAM>(font),
                     TRUE);
    return control;
}

inline HWND add_combo(HWND parent, const std::vector<std::string>& choices,
                      const std::string& current, bool dropdown_list,
                      int x, int y, int width, int id, HFONT font) {
    DWORD style = CBS_DROPDOWN | WS_TABSTOP | WS_VSCROLL;
    if (dropdown_list) style |= CBS_DROPDOWNLIST;
    HWND combo = CreateWindowExW(
        0, L"COMBOBOX", L"", WS_CHILD | WS_VISIBLE | style, px_for(parent, x), px_for(parent, y),
        px_for(parent, width), px_for(parent, 120), parent, menu_id(id), GetModuleHandleW(nullptr), nullptr);
    if (!combo) return nullptr;
    if (font)
        SendMessageW(combo, WM_SETFONT, reinterpret_cast<WPARAM>(font), TRUE);
    for (const std::string& choice : choices)
        SendMessageW(combo, CB_ADDSTRING, 0,
                     reinterpret_cast<LPARAM>(
                         to_wide(choice).c_str()));
    std::wstring text = to_wide(current);
    int found = CB_ERR;
    if (!text.empty())
        found = static_cast<int>(SendMessageW(combo, CB_FINDSTRINGEXACT, 0,
                                              reinterpret_cast<LPARAM>(
                                                  text.c_str())));
    if (found != CB_ERR)
        SendMessageW(combo, CB_SETCURSEL, static_cast<WPARAM>(found), 0);
    else
        SetWindowTextW(combo, text.c_str());
    return combo;
}

inline std::string combo_text(HWND combo) {
    if (!combo) return {};
    return to_utf8(edit_text(combo));
}

// --- Duplicate dialog -------------------------------------------------------

constexpr int kDupOverwrite = 4101;
constexpr int kDupNumbered = 4102;
constexpr int kDupCancel = 4103;
constexpr int kDupBody = 4104;
constexpr int kDupWidth = 600, kDupHeight = 170;

struct DuplicateState {
    DuplicateDialogInput input;
    ui_parity::DuplicateChoice choice = ui_parity::DuplicateChoice::cancel;
};

// Python's DuplicateDialog shows only matches[0] as Name/Size/Source
// label rows, values truncated to 80 chars (app/main.py:534-538). The
// input still carries every match for the decision logic.
inline std::wstring duplicate_first_value(const DuplicateDialogInput& in,
                                          int field) {
    if (in.existing.empty()) return L"";
    const DuplicateExistingRow& r = in.existing.front();
    std::wstring value = field == 0 ? to_wide(r.filename)
                         : field == 1 ? to_wide(r.size_display)
                                      : to_wide(r.source_url);
    if (value.size() > 80) value.resize(80);
    return value;
}

inline LRESULT CALLBACK duplicate_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                       LPARAM lparam) {
    auto* state = reinterpret_cast<DuplicateState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<DuplicateState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        std::wstring headline =
            state->input.same_url
                ? L"This exact link is already in the list."
                : L"A download with the same name already exists.";
        add_control(L"STATIC", headline.c_str(), SS_LEFT, 14, 12,
                    kDupWidth - 28, 20, hwnd, 0, font);
        {
            const wchar_t* labels[3] = {L"Name:", L"Size:", L"Source:"};
            for (int i = 0; i < 3; ++i) {
                int y = 42 + i * 26;
                add_control(L"STATIC", labels[i], SS_LEFT, 14, y, 58, 20,
                            hwnd, 0, font);
                std::wstring value = duplicate_first_value(state->input, i);
                add_control(L"STATIC", value.c_str(), SS_NOPREFIX | SS_ENDELLIPSIS,
                            78, y, kDupWidth - 92, 22, hwnd, 0, font);
            }
        }
        int cancel_w = 110, numbered_w = 190, overwrite_w = 110, gap = 8;
        int buttons_y = kDupHeight - 14 - 26;
        int x = kDupWidth - 14 - cancel_w;
        add_control(L"BUTTON", L"Cancel", WS_TABSTOP, x, buttons_y, cancel_w,
                    26, hwnd, kDupCancel, font);
        x -= gap + numbered_w;
        add_control(L"BUTTON", L"Use numbered name", WS_TABSTOP, x,
                    buttons_y, numbered_w, 26, hwnd, kDupNumbered, font);
        x -= gap + overwrite_w;
        add_control(L"BUTTON", L"Overwrite", WS_TABSTOP | BS_DEFPUSHBUTTON, x,
                    buttons_y, overwrite_w, 26, hwnd, kDupOverwrite, font);
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kDupOverwrite) {
            state->choice = ui_parity::DuplicateChoice::overwrite;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kDupNumbered) {
            state->choice = ui_parity::DuplicateChoice::numbered;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kDupCancel || id == IDCANCEL) {
            state->choice = ui_parity::DuplicateChoice::cancel;
            DestroyWindow(hwnd);
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->choice = ui_parity::DuplicateChoice::cancel;
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        PostQuitMessage(0);  // consumed by run_modal, like prompt_proc
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_duplicate_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = duplicate_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeDuplicateDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

// --- File Info dialog -------------------------------------------------------

constexpr int kInfoUrl = 4201;
constexpr int kInfoCategory = 4202;
constexpr int kInfoQueue = 4203;
constexpr int kInfoFilename = 4204;
constexpr int kInfoDest = 4205;
constexpr int kInfoBrowse = 4206;
constexpr int kInfoDescription = 4207;
constexpr int kInfoRemember = 4208;
constexpr int kInfoStart = 4209;
constexpr int kInfoLater = 4210;
constexpr int kInfoCancelBtn = 4211;
constexpr int kInfoAddCategory = 4212;
constexpr int kInfoPathHint = 4213;
constexpr int kInfoSize = 4214;
constexpr UINT_PTR kInfoProbeTimer = 2;
constexpr UINT kInfoOverlayMessage = WM_APP + 51;

struct FileInfoState {
    FileInfoDialogInput input;
    FileInfoDialogResult result;
    bool overlay_pending = false;
    HWND category = nullptr;
    HWND queue = nullptr;
    HWND save_as = nullptr;
    HWND path_hint = nullptr;
    HWND description = nullptr;
    HWND remember = nullptr;
    HWND size_label = nullptr;
};

inline void collect_file_info(FileInfoState* state,
                              ui_parity::CapturePromptChoice choice) {
    FileInfoDialogResult& r = state->result;
    r.choice = choice;
    r.edited = sanitized_edited_fields(state->input.fields);
    // Python _finish: dest_path is the Save As text; filename follows its
    // basename (app/main.py:506-507).
    std::string save_as =
        ui_parity::trim(to_utf8(edit_text(state->save_as)));
    r.edited.dest_path = save_as;
    std::string base = ui_parity::basename_of(save_as);
    r.edited.filename = !base.empty() ? base : state->input.fields.filename;
    std::string category = combo_text(state->category);
    if (!category.empty()) r.edited.category = category;
    if (state->input.show_queue_panel) {
        std::string queue = combo_text(state->queue);
        r.edited.queue = queue.empty() ? std::string("Default") : queue;
    } else {
        r.edited.queue = "Default";
    }
    r.edited.description = to_utf8(edit_text(state->description));
    r.edited.has_dedicated_cookies = state->input.has_dedicated_cookies;
    r.remember_checked =
        state->remember &&
        SendMessageW(state->remember, BM_GETCHECK, 0, 0) == BST_CHECKED;
}

// Mirrors _update_path (app/main.py:440-448): remember caption, Save As
// (category folder + the dialog's original filename) and folder hint.
inline void update_file_info_path(FileInfoState* state) {
    if (!state) return;
    std::string category = combo_text(state->category);
    if (state->remember)
        SetWindowTextW(state->remember,
                       to_wide(remember_caption_for(category)).c_str());
    std::string folder = file_info_folder_for(state->input, category);
    std::string name = ui_parity::basename_of(state->input.fields.filename);
    if (name.empty())
        name = ui_parity::basename_of(state->input.fields.dest_path);
    if (state->save_as)
        SetWindowTextW(state->save_as,
                       to_wide(file_info_save_as_for(folder, name)).c_str());
    if (state->path_hint)
        SetWindowTextW(state->path_hint, to_wide(folder).c_str());
}

inline LRESULT CALLBACK file_info_proc(HWND hwnd, UINT msg, WPARAM wparam,
                                       LPARAM lparam) {
    auto* state = reinterpret_cast<FileInfoState*>(
        GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        state = static_cast<FileInfoState*>(
            reinterpret_cast<CREATESTRUCTW*>(lparam)->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA,
                          reinterpret_cast<LONG_PTR>(state));
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
    if (!state) return DefWindowProcW(hwnd, msg, wparam, lparam);
    if (msg == WM_CREATE) {
        const FileInfoDialogInput& in = state->input;
        HFONT font = static_cast<HFONT>(GetStockObject(DEFAULT_GUI_FONT));
        auto label = [&](const wchar_t* text, int y) {
            add_control(L"STATIC", text, SS_LEFT, 14, y, 110, 20, hwnd, 0,
                        font);
        };
        label(L"URL", 16);
        HWND url = add_edit(hwnd, to_wide(in.fields.url),
                            in.fields.url_editable
                         ? ES_AUTOHSCROLL
                         : (ES_READONLY | ES_AUTOHSCROLL), 130,
                            12, 536, 24, kInfoUrl, font);
        (void)url;
        label(L"Category", 50);
        std::vector<std::string> categories = in.category_choices;
        if (categories.empty()) categories.push_back(in.fields.category);
        state->category =
            add_combo(hwnd, categories, in.fields.category, false, 130, 46,
                      300, kInfoCategory, font);
        HWND add_category = add_control(L"BUTTON", L"+", WS_TABSTOP, 438, 46,
                                        36, 24, hwnd, kInfoAddCategory, font);
        if (add_category && !in.prompt_for_string)
            EnableWindow(add_category, FALSE);
        const int y_save = in.show_queue_panel ? 114 : 80;
        if (in.show_queue_panel) {
            label(L"Queue", 84);
            std::vector<std::string> queues = in.queue_choices;
            if (queues.empty()) queues.push_back(in.fields.queue);
            state->queue = add_combo(hwnd, queues, in.fields.queue, true,
                                     130, 80, 300, kInfoQueue, font);
        } else {
            state->queue = nullptr;
        }
        label(L"Save As", y_save + 4);
        state->save_as = add_edit(hwnd, to_wide(in.fields.dest_path), 0, 130,
                                  y_save, 392, 24, kInfoDest, font);
        add_control(L"BUTTON", L"...", WS_TABSTOP, 530, y_save, 40, 24,
                    hwnd, kInfoBrowse, font);
        std::wstring size_text = to_wide(in.size_display.empty()
                                             ? std::string("\xE2\x80\x94")
                                             : in.size_display);
        state->size_label =
            add_control(L"STATIC", size_text.c_str(), SS_CENTER, 578,
                        y_save + 2, 88, 20, hwnd, kInfoSize, font);
        if (in.poll_probed_size) SetTimer(hwnd, kInfoProbeTimer, 100, nullptr);
        const int y_rem = y_save + 34;
        state->remember = add_control(
            L"BUTTON",
            to_wide(remember_caption_for(in.fields.category)).c_str(),
            WS_TABSTOP | BS_AUTOCHECKBOX, 14, y_rem, 536, 20, hwnd,
            kInfoRemember, font);
        if (state->remember && in.remember_checked)
            SendMessageW(state->remember, BM_SETCHECK, BST_CHECKED, 0);
        const int y_hint = y_rem + 24;
        state->path_hint = add_edit(hwnd, L"", ES_READONLY | ES_AUTOHSCROLL, 130, y_hint, 432,
                                    24, kInfoPathHint, font);
        const int y_desc = y_hint + 34;
        label(L"Description", y_desc + 4);
        state->description = add_edit(hwnd, to_wide(in.fields.description), 0,
                                      130, y_desc, 536, 24, kInfoDescription,
                                      font);
        int buttons_y = y_desc + 36;
        add_control(L"BUTTON", L"Download Later", WS_TABSTOP, 14, buttons_y,
                    130, 28, hwnd, kInfoLater, font);
        add_control(L"BUTTON", L"Start Download",
                    WS_TABSTOP | BS_DEFPUSHBUTTON, 152, buttons_y, 140, 28,
                    hwnd, kInfoStart, font);
        add_control(L"BUTTON", L"Cancel", WS_TABSTOP, 300, buttons_y, 110,
                    28, hwnd, kInfoCancelBtn, font);
        update_file_info_path(state);
        if (state->save_as) SetFocus(state->save_as);
        if (state->input.prompt_over_self) {
            state->overlay_pending = true;
            PostMessageW(hwnd, kInfoOverlayMessage, 0, 0);
        }
        return 0;
    }
    if (msg == kInfoOverlayMessage && state->overlay_pending) {
        state->overlay_pending = false;
        EnableWindow(hwnd, FALSE);
        const bool close =
            state->input.prompt_over_self &&
            state->input.prompt_over_self(hwnd);
        if (close) {
            state->result.choice = ui_parity::CapturePromptChoice::cancel;
            state->result.overlay_handled = true;
            DestroyWindow(hwnd);
        } else {
            EnableWindow(hwnd, TRUE);
            if (state->save_as) SetFocus(state->save_as);
        }
        return 0;
    }
    if (msg == WM_TIMER && wparam == kInfoProbeTimer) {
        std::int64_t bytes = 0;
        if (!state->input.poll_probed_size ||
            !state->input.poll_probed_size(bytes))
            return 0;
        KillTimer(hwnd, kInfoProbeTimer);
        if (state->size_label)
            SetWindowTextW(state->size_label,
                           bytes > 0
                               ? to_wide(format_size_display(bytes)).c_str()
                               : L"\u2014");
        return 0;
    }
    if (msg == WM_COMMAND) {
        int id = LOWORD(wparam);
        if (id == kInfoStart || id == IDOK) {
            collect_file_info(state, ui_parity::CapturePromptChoice::start);
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kInfoLater) {
            collect_file_info(state, ui_parity::CapturePromptChoice::later);
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kInfoCancelBtn || id == IDCANCEL) {
            state->result.choice = ui_parity::CapturePromptChoice::cancel;
            DestroyWindow(hwnd);
            return 0;
        }
        if (id == kInfoCategory && HIWORD(wparam) == CBN_SELCHANGE) {
            update_file_info_path(state);
            return 0;
        }
        if (id == kInfoAddCategory && state->input.prompt_for_string) {
            std::wstring value;
            if (state->input.prompt_for_string(hwnd, value)) {
                std::string name = ui_parity::trim(to_utf8(value));
                bool usable = !name.empty() && name != "." && name != ".." &&
                    name.find_first_of("/\\") == std::string::npos &&
                    name.find_first_of("\r\n") == std::string::npos;
                if (usable && state->category) {
                    int found = static_cast<int>(SendMessageW(
                        state->category, CB_FINDSTRINGEXACT, 0,
                        reinterpret_cast<LPARAM>(to_wide(name).c_str())));
                    if (found == CB_ERR)
                        found = static_cast<int>(SendMessageW(
                            state->category, CB_ADDSTRING, 0,
                            reinterpret_cast<LPARAM>(
                                to_wide(name).c_str())));
                    if (found != CB_ERR)
                        SendMessageW(state->category, CB_SETCURSEL,
                                     static_cast<WPARAM>(found), 0);
                    update_file_info_path(state);
                }
            }
            return 0;
        }
        if (id == kInfoBrowse) {
            std::wstring path = edit_text(state->save_as);
            if (path.empty())
                path = to_wide(file_info_save_as_for(
                    file_info_folder_for(state->input,
                                         combo_text(state->category)),
                    state->input.fields.filename));
            std::vector<wchar_t> buffer(4096, L'\0');
            wcscpy_s(buffer.data(), buffer.size(), path.c_str());
            OPENFILENAMEW chooser{};
            chooser.lStructSize = sizeof(chooser);
            chooser.hwndOwner = hwnd;
            chooser.lpstrFilter = L"All files\0*.*\0";
            chooser.lpstrFile = buffer.data();
            chooser.nMaxFile = static_cast<DWORD>(buffer.size());
            std::wstring initial_dir = to_wide(ui_parity::dirname_of(
                to_utf8(edit_text(state->save_as))));
            if (initial_dir.empty())
                initial_dir = to_wide(file_info_folder_for(
                    state->input, combo_text(state->category)));
            chooser.lpstrInitialDir = initial_dir.c_str();
            chooser.Flags = OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
            if (GetSaveFileNameW(&chooser))
                SetWindowTextW(state->save_as, buffer.data());
            return 0;
        }
    }
    if (msg == WM_CLOSE) {
        state->result.choice = ui_parity::CapturePromptChoice::cancel;
        DestroyWindow(hwnd);
        return 0;
    }
    if (msg == WM_DESTROY) {
        KillTimer(hwnd, kInfoProbeTimer);
        PostQuitMessage(0);  // consumed by run_modal, like prompt_proc
        return 0;
    }
    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

inline bool ensure_file_info_class() {
    static bool registered = [] {
        WNDCLASSW klass{};
        klass.lpfnWndProc = file_info_proc;
        klass.hInstance = GetModuleHandleW(nullptr);
        klass.hCursor = LoadCursorW(nullptr, MAKEINTRESOURCEW(32512));
        klass.hbrBackground = reinterpret_cast<HBRUSH>(COLOR_WINDOW + 1);
        klass.lpszClassName = L"MyDMNativeFileInfoDialog";
        if (RegisterClassW(&klass)) return true;
        return GetLastError() == ERROR_CLASS_ALREADY_EXISTS;
    }();
    return registered;
}

}  // namespace detail

inline ui_parity::DuplicateChoice show_duplicate_dialog(
        HWND parent, const DuplicateDialogInput& input) {
    if (!detail::ensure_duplicate_class())
        return ui_parity::DuplicateChoice::cancel;
    detail::DuplicateState state;
    state.input = input;
    const int width = px_for(parent, detail::kDupWidth);
    const int height = px_for(parent, detail::kDupHeight);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        WS_EX_DLGMODALFRAME, L"MyDMNativeDuplicateDialog",
        L"Download already exists",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, parent, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return ui_parity::DuplicateChoice::cancel;
    dialog_layout::fit(dialog, parent, detail::kDupWidth, detail::kDupHeight);
    native_theme_controls::apply(dialog,
        parent ? native_theme_controls::current_dark(parent) : true);
    detail::run_modal(parent, dialog);
    return state.choice;
}

inline ui_parity::DuplicateChoice show_duplicate_dialog(
        HWND parent, const ui_parity::DuplicateDecision& decision) {
    return show_duplicate_dialog(parent,
                                 make_duplicate_dialog_input(decision));
}

inline FileInfoDialogResult show_file_info_dialog(
        HWND parent, const FileInfoDialogInput& input) {
    FileInfoDialogResult fallback;
    fallback.choice = ui_parity::CapturePromptChoice::cancel;
    fallback.edited = sanitized_edited_fields(input.fields);
    if (!detail::ensure_file_info_class()) return fallback;
    detail::FileInfoState state;
    state.input = input;
    state.result = fallback;
    const int client_height = input.show_queue_panel ? 284 : 250;
    const int width = px_for(parent, 680), height = px_for(parent, client_height);
    int x = 0, y = 0;
    detail::centered_position(parent, width, height, x, y);
    HWND dialog = CreateWindowExW(
        // File Info is an independent taskbar window like Download status:
        // WS_EX_APPWINDOW gives it its own button and no owner means the main
        // GUI can never keep it permanently on top (or bury it).
        WS_EX_APPWINDOW, L"MyDMNativeFileInfoDialog", L"Download File Info",
        WS_POPUPWINDOW | WS_DLGFRAME | WS_CLIPSIBLINGS | WS_SYSMENU, x, y,
        width, height, nullptr, nullptr, GetModuleHandleW(nullptr), &state);
    if (!dialog) return fallback;
    dialog_layout::fit(dialog, parent, 680, client_height);
    native_theme_controls::apply(dialog,
        parent ? native_theme_controls::current_dark(parent) : true);
    // File Info is its own window: do not disable or re-foreground the main GUI.
    detail::run_modal(parent, dialog, false);
    return state.result;
}

inline FileInfoDialogResult show_file_info_dialog(
        HWND parent, const ui_parity::CapturePromptDecision& decision,
        const std::vector<std::string>& category_choices,
        const std::vector<std::string>& queue_choices) {
    // Legacy shim: the decision-era overload derives panel visibility
    // from queue_editable; the primary path passes the config value.
    return show_file_info_dialog(
        parent, make_file_info_dialog_input(decision, category_choices,
                                            queue_choices,
                                            decision.fields.queue_editable));
}

}  // namespace ui_dialogs
