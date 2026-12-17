#pragma once

// Direct-only gate for production WinHttpOpen(DEFAULT_PROXY) sessions after
// apply_proxy. DEFAULT_PROXY reads the static WinHTTP registry configuration;
// it does NOT inherit IE/user WPAD or PAC (unlike AUTOMATIC_PROXY). Query the
// actual session, and cross-check the machine default to reject inconsistent
// snapshots. No bypass/PAC interpretation or implicit NO_PROXY override.
// This pre-connect check is NOT DNS pinning or an atomic settings snapshot.

#include "download_proxy_policy.h"
#include <windows.h>
#include <winhttp.h>
#include <string>
#include <string_view>

namespace download_proxy_route {

struct ProxySetting {
    bool queried = false;
    DWORD access_type = 0;
    std::wstring proxy;
    std::wstring bypass;
};

struct Snapshot {
    ProxySetting session;
    ProxySetting machine;
    // Diagnostic only: IE settings are not used by DEFAULT_PROXY sessions.
    bool user_queried = false;
    bool auto_detect = false;
    std::wstring auto_config_url;
    std::wstring user_proxy;
    std::wstring user_bypass;
};

inline ProxySetting copy_setting(const WINHTTP_PROXY_INFO& info) {
    ProxySetting setting;
    setting.queried = true;
    setting.access_type = info.dwAccessType;
    if (info.lpszProxy) setting.proxy = info.lpszProxy;
    if (info.lpszProxyBypass) setting.bypass = info.lpszProxyBypass;
    return setting;
}

inline Snapshot inspect(HINTERNET session) {
    Snapshot snapshot;
    if (!session) return snapshot;
    WINHTTP_PROXY_INFO info{};
    DWORD size = sizeof(info);
    if (WinHttpQueryOption(session, WINHTTP_OPTION_PROXY, &info, &size) &&
        size == sizeof(info))
        snapshot.session = copy_setting(info);
    if (info.lpszProxy) GlobalFree(info.lpszProxy);
    if (info.lpszProxyBypass) GlobalFree(info.lpszProxyBypass);

    info = {};
    if (WinHttpGetDefaultProxyConfiguration(&info))
        snapshot.machine = copy_setting(info);
    if (info.lpszProxy) GlobalFree(info.lpszProxy);
    if (info.lpszProxyBypass) GlobalFree(info.lpszProxyBypass);

    WINHTTP_CURRENT_USER_IE_PROXY_CONFIG user{};
    if (WinHttpGetIEProxyConfigForCurrentUser(&user)) {
        snapshot.user_queried = true;
        snapshot.auto_detect = user.fAutoDetect != FALSE;
        if (user.lpszAutoConfigUrl) snapshot.auto_config_url = user.lpszAutoConfigUrl;
        if (user.lpszProxy) snapshot.user_proxy = user.lpszProxy;
        if (user.lpszProxyBypass) snapshot.user_bypass = user.lpszProxyBypass;
    }
    if (user.lpszAutoConfigUrl) GlobalFree(user.lpszAutoConfigUrl);
    if (user.lpszProxy) GlobalFree(user.lpszProxy);
    if (user.lpszProxyBypass) GlobalFree(user.lpszProxyBypass);
    return snapshot;
}

inline std::string ascii_narrow(std::wstring_view text) {
    std::string out;
    out.reserve(text.size());
    for (wchar_t ch : text) {
        if (ch < 33 || ch > 126) return {};
        out.push_back(static_cast<char>(ch));
    }
    return out;
}

inline download_proxy_policy::EffectiveDecision decide(
        std::string_view url, const Snapshot& snapshot,
        DWORD opened_access_type, std::wstring_view app_proxy = {},
        std::wstring_view app_bypass = {}) {
    using namespace download_proxy_policy;
    EffectiveDecision decision;
    decision.url = std::string(url);
    if (!supported_url(url) ||
        opened_access_type != WINHTTP_ACCESS_TYPE_DEFAULT_PROXY ||
        !snapshot.session.queried || !snapshot.machine.queried)
        return decision;
    // An AUTOMATIC_PROXY session, or an unexpected access type, is not a
    // static direct configuration. A request-level WINHTTP_OPTION_PROXY
    // query before send cannot attest PAC selection or a bypass match either.
    const auto& session = snapshot.session;
    const auto& machine = snapshot.machine;
    if (session.access_type != WINHTTP_ACCESS_TYPE_NO_PROXY &&
        session.access_type != WINHTTP_ACCESS_TYPE_NAMED_PROXY) return decision;
    if (machine.access_type != WINHTTP_ACCESS_TYPE_NO_PROXY &&
        machine.access_type != WINHTTP_ACCESS_TYPE_NAMED_PROXY) return decision;
    const bool https = url.substr(0, 8) == "https://";
    decision.app_proxy_url = ascii_narrow(app_proxy);
    // Bypass lists are only understood for a small, documented subset. A
    // definite match or anything ambiguous is refused (never claimed direct
    // and never silently proxied); a definite no-match leaves the route
    // governed by the proxy configuration below.
    const std::string host = url_host(url);
    const std::wstring_view bypasses[] = {
        app_bypass, std::wstring_view(session.bypass),
        std::wstring_view(machine.bypass)};
    for (std::wstring_view bypass : bypasses) {
        if (bypass.empty()) continue;
        if (decision.bypass_list.empty())
            decision.bypass_list = ascii_narrow(bypass);
        const std::string text = ascii_narrow(bypass);
        if (text.empty() || host.empty() ||
            bypass_state(host, text) != BypassState::no_match) {
            decision.route = Route::unsupported_bypass;
            return decision;
        }
    }
    // An app override is named even if the machine is direct. Never mistake
    // an inconsistent or empty named-proxy configuration for direct.
    if (!app_proxy.empty() || !machine.proxy.empty() || !session.proxy.empty() ||
        machine.access_type == WINHTTP_ACCESS_TYPE_NAMED_PROXY ||
        session.access_type == WINHTTP_ACCESS_TYPE_NAMED_PROXY) {
        if (session.access_type == WINHTTP_ACCESS_TYPE_NAMED_PROXY &&
            !session.proxy.empty() &&
            ((!app_proxy.empty() && session.proxy == app_proxy) ||
             (app_proxy.empty() && machine.access_type ==
                  WINHTTP_ACCESS_TYPE_NAMED_PROXY &&
              machine.proxy == session.proxy))) {
            decision.effective_per_url = true;
            decision.route = Route::named_proxy;
            decision.proxy_list = ascii_narrow(session.proxy);
            ProxyEndpoint endpoint;
            const std::wstring_view configured =
                app_proxy.empty() ? std::wstring_view(session.proxy) : app_proxy;
            if (parse_proxy_list(ascii_narrow(configured), https, endpoint))
                decision.proxy_endpoint = endpoint;
        }
        return decision;
    }
    // In the absence of any proxy or bypass, the static WinHTTP route is
    // identical for every URL. IE settings are irrelevant to DEFAULT_PROXY.
    // This still cannot freeze settings between this query and WinHttpSendRequest.
    decision.effective_per_url = true;
    decision.route = Route::direct;
    decision.direct_confirmed = true;
    return decision;
}

inline download_proxy_policy::EffectiveDecision select(
        HINTERNET session, std::wstring_view url, DWORD opened_access_type,
        std::wstring_view app_proxy = {}, std::wstring_view app_bypass = {}) {
    std::string ascii;
    ascii.reserve(url.size());
    for (wchar_t ch : url) {
        if (ch < 33 || ch > 126) return {};
        ascii.push_back(static_cast<char>(ch));
    }
    return decide(ascii, inspect(session), opened_access_type,
                  app_proxy, app_bypass);
}

} // namespace download_proxy_route
