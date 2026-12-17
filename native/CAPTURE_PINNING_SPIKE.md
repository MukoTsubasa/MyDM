# Capture DNS pinning — WinHTTP vs sockets spike / decision record

Status (Stage AQ): **direct connections use validated literals; manual
forward-proxy and CONNECT-by-name requests delegate origin DNS.** Captured
and unknown-origin jobs cannot use that proxy transport. The legacy
hostname branch is compiled out of normal builds. `download_dns_pinning`
stays BLOCKED; see `RUNTIME_SECURITY_MATRIX.md`. This document starts with the
historical transport spike and records the later Stage-K probe integration
and Stage-AP download work at the end. `capture_parity.h` supplies
connect-plan logic; `pinned_probe.h` dials validated IPs.

## The load-bearing problem

WinHTTP derives the TLS server name (SNI and certificate name
verification) from the host passed to `WinHttpConnect`. Microsoft's
`WinHttpConnect` documentation says the server-name string is the host
name "or … the IP address of the site as a string" — there is one
string, used for both dialing/resolution and, for HTTPS, TLS identity.
So:

- connect by hostname → TLS is correct for virtual hosts, but WinHTTP
  **re-resolves** after our check (TOCTOU / DNS-rebinding window);
- connect by validated IP → address is pinned, but SNI/cert name become
  the IP, which breaks virtual-host certificates.

There is no documented per-request SNI override in WinHTTP (see
"Verified API facts"). The `ConnectPlan` honesty rule encodes this:
`pinned=true` only when the dialed address is a validated IP **and**
(either plain http, or an IP-literal https host whose cert name equals
that IP). `https` by hostname is `custom_transport_required` with
`pinned=false`.

## Current connect sites (`native/main.cpp`)

Stage-AP refresh (2026-12-17, re-grepped): **no `WinHttpConnect` call
remains in `native/main.cpp`.** The segmented/single-stream download,
segment-eligibility probe, media fetch and capture-probe connects moved into
`download_redirect.h` / `pinned_probe.h` / `download_pinned_hop.h`; the last
two hostname sites, `inspect_link` (link preview) and `grab_fetch` (site
grabber), now use `pinned_hop_fetch.h` (a bounded manual-redirect loop over
`download_pinned_hop::fetch`) behind the same effective proxy-route gate.
For direct routes each path re-resolves and validates the complete address
set per hop and dials only a validated literal. Stage AQ restricts the
separate proxy transport to explicitly manual origins, including on redirect
reprobes. Missing route callbacks are not evidence that a pinned download
may connect directly. Capture probes check a fresh static system route per
hop as well as refusing a configured application proxy. The private-host
environment override exists only in a separately compiled test fixture.

Historically (before this migration) both remaining sites dialled by
hostname and followed WinHTTP automatic redirects with no pre-connect DNS
check:

| Former site | Function | Session / proxy | Redirects | DNS check before connect |
|---|---|---|---|---|
| `main.cpp:6241` (former) | `inspect_link` (link preview/probe) | `DEFAULT_PROXY` + `apply_proxy` (`main.cpp:3894`) | auto | none |
| `main.cpp:8188` (former) | `grab_fetch` (page grabber) | `DEFAULT_PROXY`, no `apply_proxy` | auto | none |

`apply_proxy` (`main.cpp:3894`) only fires when the app setting
`proxy_url` is non-empty; it sets a named proxy (with bypass list) on
the already-`DEFAULT_PROXY` session. Two consequences:

1. Sites without `apply_proxy` can still silently use the **system**
   proxy via `DEFAULT_PROXY`. For the capture probe path
   (`http_fetch_text`, used by `probe_size` at `main.cpp:4465`) that
   makes the local DNS answer inapplicable: a proxy resolves remotely.
   This is exactly the existing `ProxyDnsDecision` fail-closed rule —
   the probe session must prove direct/bypassed (e.g. a `NO_PROXY`
   session for probes, or an explicit default-proxy query) or stop.
2. Production download, segment-probe and media paths now use the
   direct-only pinned transport and refuse any route the gate cannot prove
   direct; a pinning claim for a proxied route would require a
   CONNECT-by-validated-IP transport (`use_proxy=true`, `pinned=false`
   otherwise).

`capture_parity.h` comments already warn about this (`:262-265`,
`:429-437`, `:796-799`, `:1067-1076`); `main.cpp:4271-4274` and
`:4365-4368` say the same at the call sites.

## Verified API facts (checked, not invented)

Sources fetched for this spike: Microsoft Learn `WinHttpConnect`,
WinHTTP "Option flags" (`WinHttpSetOption`/`WinHttpQueryOption`
reference), and `InitializeSecurityContextW`; plus the SDK headers
installed on this machine (`winhttp.h`, `sspi.h`, `schannel.h`,
`wincrypt.h` — bundled with the zig toolchain; re-verify against the
MSVC SDK during implementation).

- **`WinHttpConnect`** takes one server-name string (hostname or IP
  literal) per connection. No separate "connect to X, authenticate as
  Y" parameter exists.
- **No WinHTTP SNI/server-name option.** The Option Flags page lists
  no `WINHTTP_OPTION_*` that sets the TLS server name for a request.
  The nearest entries are get-only or unrelated:
  `WINHTTP_OPTION_SERVER_SPN_USED` ("the SPN WinHTTP supplied to
  SSPI" — query), `WINHTTP_OPTION_SERVER_CERT_CONTEXT` /
  `_CHAIN_CONTEXT` (query the negotiated cert), and the
  `SECURITY_FLAG_IGNORE_CERT_CN_INVALID` /
  `SECURITY_FLAG_IGNORE_UNKNOWN_CA` family under
  `WINHTTP_OPTION_SECURITY_FLAGS`. Those last ones *disable*
  verification; using them to make IP-connect "work" would accept a
  mismatched cert and defeat TLS authentication. **Never use them for
  pinning.**
- **`WINHTTP_OPTION_RESOLUTION_HOSTNAME`** (value 165,
  `winhttp.h:196`) really exists. The Option Flags page entry says,
  in full substance: settable on a request handle before sending;
  "WinHttp will use the caller-provided string as the hostname for
  DNS resolution." It does **not** document (a) whether the
  WinHttpConnect name still drives Host/SNI/cert verification when
  this differs, (b) whether an IP-literal string is accepted as the
  resolution hostname, or (c) behaviour under proxies/connection
  pooling. That gap is the whole of Option 4 below.
- **Feature disabling is narrower than folklore.** The documented
  `WINHTTP_OPTION_DISABLE_FEATURE` (63) flags are only
  `WINHTTP_DISABLE_AUTHENTICATION`, `WINHTTP_DISABLE_COOKIES`,
  `WINHTTP_DISABLE_KEEP_ALIVE`, `WINHTTP_DISABLE_REDIRECTS` (0x2,
  `winhttp.h:264`; used at `main.cpp:4403`). There is no
  `WINHTTP_DISABLE_HTTP2` in that mask. HTTP/2 and HTTP/3 are
  controlled by **`WINHTTP_OPTION_ENABLE_HTTP_PROTOCOL`** (133,
  `winhttp.h:170`) — a bitmask of `WINHTTP_PROTOCOL_FLAG_HTTP2`
  (0x1) / `WINHTTP_PROTOCOL_FLAG_HTTP3` (0x2), **default 0x0**, i.e.
  HTTP/1.1-only unless the app opts in (`WINHTTP_OPTION_HTTP_PROTOCOL_REQUIRED`
  can further forbid fallback to unenabled versions). Current
  `main.cpp` never sets it, so WinHTTP paths default to HTTP/1.1.
- **Schannel takes an explicit target name.**
  `InitializeSecurityContextW`'s `pTargetName` for Schannel/SSL is
  "used to verify the server certificate" and as the session-cache
  key (Learn). Credentials come from `AcquireCredentialsHandle` with
  a `SCHANNEL_CRED` (`schannel.h:311`); stream framing is
  `ISC_REQ_STREAM` + `EncryptMessage`/`DecryptMessage` with sizes
  from `QueryContextAttributes(SECPKG_ATTR_STREAM_SIZES)`. Chain
  verification against an arbitrary name is available via
  `CertGetCertificateChain` with policy `CERT_CHAIN_POLICY_SSL`
  (4, `wincrypt.h:5540`) and `pwszServerName` set to the desired
  name. `SEC_E_WRONG_PRINCIPAL` is returned when the cert does not
  match the target name. This is the mechanism a custom transport
  uses for explicit SNI: dial the IP with Winsock, handshake with
  target name = validated hostname, present `Host: authority`.
- **No WinHTTP DNS-insertion or resolver-callback API** appears in
  the Option Flags list. `WINHTTP_OPTION_RESOLVER_CACHE_CONFIG`
  (170) exists but configures the resolver cache; nothing documents
  inserting a validated answer into it. `WINHTTP_OPTION_CONNECTION_INFO`
  can *report* the negotiated source/destination IP after the fact
  (useful auditing, Option 1 hardening — not pinning).

## Options

### 1. Status quo: check, then connect by hostname (TOCTOU window)

Resolve with `getaddrinfo`, validate every answer
(`validate_public_target`), then `WinHttpConnect(hostname)`. This is
today's probe behaviour (`main.cpp:4255` → `:4578`, per-hop at
`:4435-4439`).

- *Security:* the checked answer is not the dialed answer. A rebinding
  resolver (TTL 0, rotating A/AAAA) can pass the check with a public
  address and answer private on WinHTTP's lookup; WinHTTP may also
  prefer a different family/address than the checker assumed. Per-hop
  redirect validation (already done for probes) does not close the
  per-connection race. Any proxied session voids the check entirely.
- *Hardening available without pinning:* after `WinHttpReceiveResponse`,
  query `WINHTTP_OPTION_CONNECTION_INFO` and discard/error if the
  destination IP is not in the validated set. This **detects** a lost
  race after the request was sent — acceptable triage for the anonymous
  `Range: bytes=0-0` probe (no credentials, no body trusted), not a
  pinning guarantee, and useless for downloads whose bytes are
  committed incrementally.
- *Compatibility:* perfect (virtual hosts, HTTP semantics, proxy auth
  all remain WinHTTP's problem).
- *Must disable:* auto-redirects on validated paths (done for probes
  at `:4403`; **not** done on download sites — a redirect there is
  followed by WinHTTP with no `validate_redirect_target` at all).
  HTTP/2/3 already off by default (above); keep `ENABLE_HTTP_PROTOCOL=0`
  explicit if a future SDK/code change enables it.
- *Effort/risk:* zero effort; risk is a false security claim. Keep
  `capture_dns_pinning` BLOCKED under this option.

### 2. `WinHttpConnect` to the validated IP + explicit `Host` header

`WinHttpConnect(session, connect_address, port)` plus
`WinHttpAddRequestHeaders(Host: <endpoint_authority>)` (and
`WINHTTP_FLAG_SECURE` + `WINHTTP_FLAG_SECURE`-only semantics for https).

- *http:* sound in principle — no TLS name exists to break. Open
  questions to test on the target OS: whether WinHTTP honours a
  caller `Host` header over the one it would synthesize from the IP,
  and connection-pool keying (current code opens a fresh session per
  request/hop at `:4392`, which avoids cross-vhost pool reuse; a
  future pinner must keep per-host sessions or disable pooling).
- *https by hostname:* **breaks**, by construction. SNI either absent
  (IP literal) or set to the IP; the server selects its default
  certificate, SNI-based routing (CDN/virtual hosts) picks the wrong
  tenant or refuses, and name verification compares the cert against
  the IP. Expect `ERROR_WINHTTP_SECURE_FAILURE`/CN-invalid on any
  modern multi-tenant host. Testable risks: (i) vhost with
  name-only cert → hard failure; (ii) server returns default-vhost
  content with a cert for the IP → silent wrong-content; (iii) origin
  requires SNI → 421/handshake failure. Masking any of these with
  `SECURITY_FLAG_IGNORE_CERT_CN_INVALID` is disqualifying (above).
- *https IP-literal:* works exactly when the cert carries an IP SAN
  for the dialed address — i.e. `connect_address == host` and the
  cert name equals that IP. This is the `pinned=true` corner the
  header already allows. Note the sorted-first trap it creates: for
  `https://8.8.8.8/` with a multi-address answer, the deterministic
  first address may not be `8.8.8.8`; the plan then correctly refuses
  `pinned` (a caller wanting this case must resolve the literal
  itself, not a set containing other addresses).
- *Proxy:* with a proxy in the session, WinHttpConnect's name is what
  the proxy is asked to reach (CONNECT/absolute-form); connecting
  "to the IP" via proxy just asks the proxy to dial the IP — pinning
  then depends on proxy honesty and the TLS name is still the IP.
  Treat all proxied plans as unpinned.
- *Effort/risk:* ~1–2 days of wiring + tests; low risk for http and
  IP-literal https, **unacceptable for https-by-hostname**.
  This is the transport behind the header's
  `ip_connect_with_host_header` strategy.

### 3. Raw sockets + Schannel with explicit SNI (custom transport)

Winsock `connect()` to the `sockaddr` built from the validated IP
(`inet_pton`; no second resolution), then for https a Schannel
handshake via `AcquireCredentialsHandle`/`InitializeSecurityContext`
with target name = `ConnectPlan.server_name`, `ISC_REQ_STREAM`
framing via `EncryptMessage`/`DecryptMessage`, ALPN restricted to
`http/1.1` (offer at most `http/1.1`; reject if anything else is
negotiated — confirm the exact ALPN-buffer mechanism against the
target MSVC SDK/OS during implementation; do not ship an unverified
variant), and server-chain verification against `server_name`
(Schannel's automatic check against the target name, plus an explicit
`CertGetCertificateChain(…, CERT_CHAIN_POLICY_SSL, pwszServerName =
server_name)` belt-and-braces check; reject `SEC_E_WRONG_PRINCIPAL`
and any chain error). The HTTP layer is manual HTTP/1.1: request line
+ `Host: <authority>` + the existing safe/replayed headers, response
parser for status/headers/`Content-Length`/chunked, manual redirects
through `HopLoop` + a fresh `plan_connect` per hop, one request per
socket (no cross-origin reuse), socket shutdown for cancellation.

- *Security:* the only option that makes https-by-hostname genuinely
  pinned with correct SNI and cert verification, and the only one
  where "dialed address" and "authenticated name" are independently
  chosen by us. Sets `custom_transport_required` plans to
  `pinned=true` *when executed by this transport* — a future
  `ConnectPlan` revision should only re-mark them once the transport
  exists and passes the tests below.
- *Proxy CONNECT complexity (the expensive part):* direct is easy;
  proxied capture probes stay fail-closed (existing rule) until this
  exists. For downloads via proxy: TCP to the proxy (resolving the
  *proxy's* name is a separate, non-target lookup), send
  `CONNECT <authority-or-validated-IP>` in HTTP/1.1, parse the
  response, handle 407 proxy authentication (WinHTTP does this for
  free today; a custom transport must implement at least the schemes
  `apply_proxy` users rely on, or explicitly refuse authenticated
  proxies), then run Schannel over the tunnel with SNI =
  `server_name`. `CONNECT` by validated IP pins the far address as
  far as the proxy honours its argument; `CONNECT` by hostname makes
  the proxy the resolver — honest `use_proxy` plans must say so.
  SOCKS would need its own explicit-IP path; there is no SOCKS
  support in the current WinHTTP sites to lose.
- *Must disable:* HTTP/2 and HTTP/3 (never offered; no QUIC/UDP at
  all), automatic redirects (manual HopLoop only), keep-alive reuse
  across hops/origins (close per hop; reuse only within one
  validated endpoint if ever), and any `Accept-Encoding` the manual
  parser cannot decode (probes already send `identity`,
  `probe_request_headers`; replayed download headers must be filtered
  accordingly or a decoder added). TLS fallbacks:
  `SCHANNEL_CRED` protocol selection should be TLS 1.2+ only.
- *Effort/risk:* the honest fix and the most work. Probe-only
  transport (single bounded `GET` with `Range: bytes=0-0`, status/
  header parsing, manual hops, direct-only) is ~3–5 dev-days
  including a local test server. Replacing download paths
  (streaming bodies, resume/`If-Range`, segmented parallel transfers
  at `:2391`, media fetches at `:2678`, limiter/cancel plumbing) is
  weeks and the highest regression risk; do it last, behind the
  probe-proven transport. Handshake/IO bugs fail in the dangerous
  direction only if cert verification is short-circuited — the
  `SEC_E_WRONG_PRINCIPAL`/chain checks must be unconditional and
  unit-tested with mismatched-cert fixtures.

### 4. WinHTTP resolver/hosts tricks

Exists-but-unproven candidate, plus dead ends:

- **`WINHTTP_OPTION_RESOLUTION_HOSTNAME`** (the only real candidate).
  Two wirings are conceivable:
  - **A1:** `WinHttpConnect(hostname)` +
    `WinHttpSetOption(req, WINHTTP_OPTION_RESOLUTION_HOSTNAME, <validated IP literal>)`
    before send — *if* resolution of an IP-literal string returns
    that literal without a DNS query while the connect hostname
    continues to drive Host/SNI/cert, this gives genuine pinning
    with WinHTTP's full HTTP engine retained.
  - **A2:** `WinHttpConnect(<validated IP>)` + resolution hostname =
    original hostname — the reverse split; likely re-resolves the
    hostname (pointless) or is ignored for an IP connect.
  The documented sentence supports neither split explicitly: it says
  only that the provided string is used "as the hostname for DNS
  resolution". Whether SNI/Host/cert verification key off the
  connect name or the resolution name, whether pooling/cache key on
  either, and whether proxies ignore the option are all **empirical
  questions**. They are cheap to answer (below) and must be answered
  before relying on A1 in production, because an undocumented split
  can silently change with OS/SDK updates.
- **Hosts-file / NRPT / resolver-cache injection:** editing
  `…\drivers\etc\hosts` needs admin, is machine-global, races
  concurrent captures, and fights the resolver cache; no documented
  per-answer insertion API exists in the Option Flags list
  (`WINHTTP_OPTION_RESOLVER_CACHE_CONFIG` configures, not inserts).
  A local DNS proxy on loopback is a large new attack surface.
  **Rejected.**
- **Post-hoc `WINHTTP_OPTION_CONNECTION_INFO` audit** (Option 1
  hardening): report-only, after the request was sent. Detection,
  not pinning.

- *Must disable if A1 is used:* auto-redirects as today (manual hops,
  fresh resolution-hostname per hop), HTTP/2/3 explicitly
  (`ENABLE_HTTP_PROTOCOL=0`), and connection pooling across endpoints
  (fresh session per hop as at `:4392`, or prove pool keys include
  the resolution hostname) — a pooled socket from a previous hop
  would bypass the new resolution entirely. Proxied sessions: assume
  the option is inapplicable (proxy resolves remotely) and keep
  probes fail-closed.
- *Effort/risk:* spike ~1–2 days; if A1 proves out, wiring is days
  and risk is medium (undocumented behaviour). If it does not prove
  out cleanly on the OS matrix we ship for, discard — do not ship on
  a "worked on my machine" basis.

## Recommendation

1. **Now (no transport change):** keep Option 1 as the interim,
   labelled unpinned reality. `https`-by-hostname plans stay
   `custom_transport_required`/`pinned=false`
   (`capture_parity.h:1345-1395`); `capture_dns_pinning` stays
   BLOCKED. Two cheap correctness fixes belong with the wiring job
   (not this spike): probe sessions must be provably direct
   (`NO_PROXY` session or a real default-proxy query feeding
   `proxy_dns_decision`), and download sites must disable WinHTTP
   auto-redirects or adopt manual hops — today `:2323`, `:2391`,
   `:2678`, `:3419`, `:3972`, `:5397` follow redirects unchecked.
2. **Next (days): run the Option-4 A1 experiment** with a local
   two-vhost TLS server and packet/socket observation. Decision
   criteria, all must hold on every supported OS: (a) TCP dials
   exactly the validated IP while DNS is poisoned to return a
   private answer for the name; (b) SNI and Host carry the original
   hostname; (c) a cert for a *different* name is rejected; (d)
   behaviour is identical with connection pooling warm, with
   redirects disabled/manual hops, and for IPv6 literals; (e) a
   proxied session either fails closed or is proven to still dial
   the validated IP (expected: it does not — probes stay
   fail-closed under proxy regardless). If A1 passes, adopt it for
   direct transports (probes first), and only then extend
   `ConnectPlan` with a strategy that may claim `pinned` for
   https-by-hostname — the current enum deliberately has no such
   claim.
3. **If A1 fails or is flaky: Option 3 for the probe path** (smallest
   surface, highest value — capture probes are anonymous bounded
   GETs), then http/IP-literal sites via Option 2, downloads last.
   Downloads are the long tail: they stream large bodies, resume
   with `Range`/`If-Range`, run segmented parallel transfers, and
   legitimately use system/user proxies; migrating them to a custom
   transport is a separate project with its own parity tests. Until
   then downloads remain honestly unpinned (`hostname_connect` or
   proxied `use_proxy` plans), never silently "pinned".
4. **Never:** `SECURITY_FLAG_IGNORE_CERT_CN_INVALID` / ignore-CA
   escapes, hosts-file edits, or claiming `pinned=true` for
   https-by-hostname through WinHttpConnect alone.

### Probe vs download paths, summarised

| | Capture probes (`http_fetch_text` `:4578`, `probe_size` `:4465`) | Downloads (`:2391`, `:2678`, `:3419`, segments `:2323`) |
|---|---|---|
| Request shape | one bounded GET, `Range: bytes=0-0`, anonymous headers | streamed body, resume ranges, replayed captured headers, parallel segments |
| Redirects | manual + validated (already) | WinHTTP auto today — must manualise or disable before any pinning claim |
| Proxy | **fail-closed** unless proven direct/bypassed (`ProxyDnsDecision`) | may use `apply_proxy`; plans `use_proxy=true`, unpinned |
| Pinning path | A1 spike → else Option 3 probe transport | A1 if proven, else Option 3 later; Option 2 for http/IP-literal |
| HTTP version | 1.1 only (explicit) | 1.1 only for pinned/custom; WinHTTP default is already 1.1 |

## ConnectPlan mapping (implemented in `capture_parity.h:1269-1426`)

| Case | `sni_strategy` | `pinned` |
|---|---|---|
| http, direct, any host | `ip_connect_with_host_header` | true |
| https IP-literal, dialed IP == literal == cert name | `ip_connect_with_host_header` | true |
| https IP-literal, sorted-first address ≠ literal | `custom_transport_required` | false |
| https hostname, direct | `custom_transport_required` | false |
| any, proxied (non-probe caller) | `hostname_connect` (http/IP) or `custom_transport_required` (https name), `use_proxy=true` | false |
| any, proxied/unknown capture probe | rejected: `proxy_resolution_inapplicable` | — |
| empty/mixed/non-public DNS, blocked/alternate host, literal mismatch | rejected with the `validate_public_target` reason | — |

`connect_address` is always the first address in sorted binding
order (`endpoint_binding`), so plans are deterministic regardless of
resolver answer order. `is_genuinely_pinned` re-derives the rule from
the endpoint (validated-set membership, strategy, proxy flag,
authority/server-name equality, IP-literal cert-name equality) rather
than trusting the stored `pinned` bit.

## Remaining gaps / spike experiments before wiring

1. Option-4 A1 experiment (criteria above) — packet-level proof of
   dialed IP, SNI, Host, and cert rejection under poisoned DNS.
2. WinHTTP `Host:`-header override honoured? (Option 2, http) and
   pool-key behaviour with/without fresh sessions.
3. Probe session proxy proof: `NO_PROXY` session vs querying the
   default proxy configuration into `proxy_dns_decision`; pick one
   and remove the silent `DEFAULT_PROXY` at `main.cpp:4392`.
4. Download-site redirect policy: disable auto-redirects everywhere
   or route through `HopLoop` (`capture_parity.h:1149-1267`) +
   `plan_connect` per hop; includes final-URL trust (`:2571`, `:3836`).
5. Option-3 prototype (probe-only, direct): Schannel handshake with
   explicit target name, ALPN=`http/1.1`-only mechanism confirmed on
   the target SDK, chunked parsing, mismatched-cert and
   private-answer fixtures, cancellation/timeout behaviour.
6. `WINHTTP_OPTION_CONNECTION_INFO` post-hoc audit as defence in
   depth for any interim hostname-connect path; decide probe-only.
7. IPv6: Happy-Eyeballs/fallback options (`WINHTTP_OPTION_IPV6_FAST_FALLBACK`)
   must not override the single planned address on pinned paths.

## References

- Microsoft Learn: `WinHttpConnect` function; WinHTTP Option flags
  (`WINHTTP_OPTION_RESOLUTION_HOSTNAME`,
  `WINHTTP_OPTION_ENABLE_HTTP_PROTOCOL`,
  `WINHTTP_OPTION_CONNECTION_INFO`, security-flag family);
  `InitializeSecurityContextW` (Schannel target-name semantics).
- Local SDK headers (re-verify vs MSVC SDK): `winhttp.h:170,196,264`;
  `schannel.h:311`; `wincrypt.h:5540` (`CERT_CHAIN_POLICY_SSL`).
- In-repo: `native/capture_parity.h:262-265, 429-437, 553-664,
  1067-1267, 1282-1427`; `native/main.cpp:1942-1952, 2176-2185,
  2243-2253, 2531-2540, 3251-3260, 3804-3813, 4235-4275, 4319-4462,
  5209-5220`; `native/PARITY_GATE.md` (`capture_dns_pinning` BLOCKED).

## A1 experiment outcome (2026-12-15)

Empirically tested with the standalone program `native/pinning_experiment.cpp`
(not part of the app build; `main.cpp` untouched) driven by
`tests/test_native_pinning_experiment.py`. The program uses a
`WINHTTP_ACCESS_TYPE_NO_PROXY` session, bounded 5 s timeouts, redirects
disabled, and **never** sets any ignore-certificate security flag (a test
asserts the token is absent). Servers are ephemeral loopback Python
servers recording peer IP, TLS SNI (via `ssl` `sni_callback`), request
line and `Host` header.

### Environment facts

- Windows 10 Pro 22H2, build 19045; zig 0.17.1 (`x86_64-windows`).
  `winhttp.h` defines `WINHTTP_OPTION_RESOLUTION_HOSTNAME` as 165.
- `openssl` is **not** on `PATH` on this machine; the Git-for-Windows
  copy `C:\Program Files\Git\usr\bin\openssl.exe` (OpenSSL 3.5.9) was
  found and used. Python 3.14.6; the `cryptography` package is **not**
  installed here (the test's cryptography fallback path is coded but
  untested on this host).
- Fixture cert: self-signed RSA-2048, `CN=pinning.test`, SAN
  `DNS:pinning.test` only (deliberately no IP SAN, so the IP-connect
  control stays distinguishable), 2-day validity, minted in a temp dir
  and deleted afterwards. **No system trust store was touched** — the
  cert is therefore untrusted on every TLS run, which is expected and
  is itself part of the measurement (see c_tls/localhost_tls below).
- `pinning.test` is unresolvable here (`getaddrinfo` → gaierror 11001),
  i.e. the poisoned-DNS premise holds: any connection reaching the
  server was dialed from an explicit IP argument, not from DNS.

### Results per mode

| Mode | Wiring | Client outcome | Server (127.0.0.1) saw | SNI seen | Host seen |
|---|---|---|---|---|---|
| `a2_tls` | connect `127.0.0.1`, resolution `pinning.test`, secure | **failed before send: `WinHttpSetOption(165)` → 12009 `INVALID_OPTION`** | no connection | — | — |
| `a1_tls` | connect `pinning.test`, resolution `127.0.0.1`, secure | same 12009 before send | no connection | — | — |
| `b_tls` | connect `pinning.test`, no option, secure (control) | 12007 `NAME_NOT_RESOLVED` | no connection | — | — |
| `c_tls` | connect `127.0.0.1`, no option, secure | 12175 `SECURE_FAILURE` (TLS verify: name mismatch + untrusted CA collapsed into one code on this build) | connection from 127.0.0.1 | `None` (no SNI for IP-literal connect) | HTTP never reached |
| `localhost_tls` | connect `localhost`, no option, secure (extra control) | 12175 `SECURE_FAILURE` | connection from 127.0.0.1 | `localhost` | HTTP never reached |
| `a2_http` / `a1_http` | as above, plain http | same 12009 before send | no connection | — | — |
| `b_http` | connect `pinning.test`, no option, plain (control) | 12007 `NAME_NOT_RESOLVED` | no connection | — | — |
| `c_http` | connect `127.0.0.1`, no option, plain | 200, body marker seen; `WINHTTP_OPTION_CONNECTION_INFO` remote `127.0.0.1:<port>` | connection | — | `127.0.0.1:<port>` (synthesized) |
| `ip_explicit_host_http` | connect `127.0.0.1`, explicit `Host: pinning.test:<port>`, plain (Option-2 wiring) | 200, marker seen; connection-info remote `127.0.0.1:<port>` | connection | — | `pinning.test:<port>` — caller Host **is** honoured over plain http |

Isolation controls (same binary, same request handle): setting
`WINHTTP_OPTION_DISABLE_FEATURE` succeeded (`disable_redirects_ok=1`) in
every run, and a manual variant setting the LPWSTR option
`WINHTTP_OPTION_USERNAME` with the wide byte-length form also succeeded —
so zig's `WinHttpSetOption`, the handle, and the wide-buffer convention
are all fine. The rejection is specific to option 165 on this build:
all 21 probed combinations (request/connect/session handle × wide
bytes / wide chars / wide bytes+null / wide chars+null / ANSI / ANSI+null
/ pointer-pointer buffers) returned 12009, for values `pinning.test`,
`127.0.0.1`, `localhost` and `example.com`. The Microsoft Learn
Option Flags table (fetched for this experiment) lists 165 as
request-handle/LPWSTR/settable with minimum "Windows 10 Version 21H1",
and its remarks state that setting an option on a Windows version where
it is not supported returns `ERROR_WINHTTP_INVALID_OPTION`; build 19045
(22H2) is newer than 21H1, so the gate on this build is unexplained
(one `WINHTTP_OPTION_FEATURE_SUPPORTED` query attempt returned 87
`INVALID_PARAMETER`, indicating a wrong calling convention on our side;
that probe is inconclusive and nothing below relies on it). The
experiment program refuses to send after a failed set, so the A1/A2
dial/SNI/Host split itself remains **untested on this build** — the
option cannot even be set here, which is the finding.

### Conclusion

**A1 (and the reverse A2) is not viable for the MVP probe path.**
The spike's adoption criteria required the behaviour to hold on every
supported OS; here the option is unavailable on a current Windows 10
build, and even where it sets, the split semantics are undocumented.
Do not adopt `WINHTTP_OPTION_RESOLUTION_HOSTNAME` in production, and do
not extend `ConnectPlan` with a WinHTTP-pinned https-by-hostname
strategy. `capture_dns_pinning` stays BLOCKED and https-by-hostname
stays `custom_transport_required`/`pinned=false`.

Next step, per the recommendation above: **Option 3 (raw sockets +
Schannel with explicit SNI) for the direct probe path**, and Option 2
(IP connect + explicit `Host:`) for plain http / IP-literal https —
the `ip_explicit_host_http` run above confirms WinHTTP honours a caller
`Host:` over plain http when dialing the validated IP. Remaining gaps
untested by this experiment: IPv6 literals, warm connection pooling,
proxied sessions (expected inapplicable; probes stay fail-closed), and
whether 165 sets on Windows 11 (irrelevant unless a future spike
re-opens this with an OS-matrix guarantee).

## Option 3 prototype outcome (2026-12-15)

Implemented as a header-only prototype in `native/pinned_probe.h`
(not included by `main.cpp`; nothing in the app build changed), driven
by `tests/test_native_pinned_probe.py` (zig c++ harness + loopback
Python servers recording peer IP, TLS SNI via `sni_callback`, and the
`Host` header; fixture certs minted with Git openssl into a temp dir;
no system/user trust store touched anywhere). Same environment as the
A1 experiment above (Windows 10 22H2 build 19045, zig 0.17.1).

### API

`pinned_probe::pinned_https_get(connect_ip, server_name,
authority_host_header, port, path, headers, timeouts, stop_flag,
options)` and `pinned_probe::pinned_http_get(connect_ip,
authority_host_header, port, path, headers, timeouts, stop_flag,
options)`, plus `pinned_get_plan(const capture_parity::ConnectPlan&,
path, headers, options)`. `Options` carries timeouts, header/body
caps (64 KiB / 1 MiB defaults), an atomic-or-bool cancel flag,
`use_proxy` (always refused when true), `direct_only_attested`
(required by the plan form), `request_alpn_http11`, and a test-only
`extra_root_store`. `Result` reports a distinct `Outcome`
(`ok`, `cert_expired`, `cert_wrong_name`, `cert_untrusted`,
`cert_revoked`, `cert_invalid`, `tls_handshake_failed`, `cancelled`,
`timeout`, `response_too_large`, `malformed_response`, refusals…),
status/headers/decoded body, Win32/Schannel/WSA errors, a
certificate class (`expired`/`wrong_name`/`untrusted`/`revoked`/
`invalid`), and ALPN offered/negotiated fields. The dial target must
be an IP literal (`inet_pton` only — hostnames are refused before any
socket opens, and there is no resolver call in the header at all).
HTTP/1.1 only, `Connection: close`, one request per socket; bodies
framed by Content-Length, chunked (incremental decoder), or EOF.
Connect uses a deadline-bounded non-blocking connect; recv polls in
50 ms slices so cancellation lands promptly between recv calls.
TLS is **1.2 only** in this prototype (`SP_PROT_TLS1_2_CLIENT`;
TLS 1.3 is not offered — on this build Schannel did not negotiate it
from a `SCHANNEL_CRED` even when enabled).

### Per-case results (all against 127.0.0.1 servers)

| Case | Result | Server saw |
|---|---|---|
| http /probe (Content-Length) | `ok` 200, marker body | peer 127.0.0.1, `Host: pinning.test:<port>` |
| http /chunked (extensions + trailer) | `ok` 200, chunked decoded | same |
| http /close (close-delimited) | `ok` 200 | same |
| http body cap 8 B | `response_too_large`, truncated, status 200 kept | same |
| https trusted via memory-store root | `ok` 200, marker | **SNI `pinning.test`, Host `pinning.test:<port>` while dialed 127.0.0.1** |
| https trusted, chunked | `ok` 200 | same |
| https self-signed, no extra root (automatic) | `cert_untrusted` (`SEC_E_UNTRUSTED_ROOT` 0x80090325, stage `handshake`) | SNI `pinning.test`, no HTTP request received |
| https wrong-name cert, its root in memory store | `cert_wrong_name` (`CERT_E_CN_NO_MATCH`, stage `manual_cert_validation`) | SNI `pinning.test`, no HTTP |
| https wrong-name cert, untrusted | `cert_untrusted` (fail-closed) | SNI `pinning.test`, no HTTP |
| https expired cert (backdated fixture), root in memory store | `cert_expired` (`CERT_E_EXPIRED`) | SNI `pinning.test`, no HTTP |
| https ALPN opt-in (`SCH_CREDENTIALS` offering only `http/1.1`) | `ok` 200; credential acquired on this build, `alpn_offered=http/1.1`. The fixture server sets no ALPN protocols, so it ignores the extension — `alpn_negotiated` therefore means "offered and handshake completed", not a queried negotiated id (Schannel exposes no portable negotiated-id query here) | SNI/Host as trusted case |
| https empty `server_name` | `invalid_argument`, refused pre-connect | no connection |
| connect_ip = hostname (`localhost`) | `invalid_argument`, no DNS, refused pre-connect | no connection |
| `use_proxy=true` | `refused_proxy`, refused pre-connect | no connection |
| cancel pre-set / mid-recv (300 ms into a 3 s handler) | `cancelled` (stage `validate` / `recv`) | mid-recv case: connection + Host seen, no body trusted |
| recv timeout 700 ms vs 3 s handler | `timeout` | connection + Host seen |

### Trust-injection investigation (what actually worked)

The fixture certs are self-signed, so an HTTPS *success* case needs
trust injected without touching any user/system store. Three
mechanisms were tried empirically on this build:

1. **`SCH_CRED_RESTRICTED_ROOTS` + `SCHANNEL_CRED.hRootStore`** (client
   credential, memory store holding the fixture root): **ignored** —
   handshake still failed `SEC_E_UNTRUSTED_ROOT`. `hRootStore`/
   restricted-roots is server-credential machinery (client-cert
   issuer selection), not a client root restriction.
2. **`SCH_CRED_MANUAL_CRED_VALIDATION`** (+ `ISC_REQ_MANUAL_CRED_VALIDATION`)
   with `CertGetCertificateChain(hAdditionalStore = memory store)` +
   `CertVerifyCertificateChainPolicy(CERT_CHAIN_POLICY_SSL,
   pwszServerName = server_name)`, with and without
   `CERT_CHAIN_ENABLE_PEER_TRUST`,
   `CERT_CHAIN_ONLY_ADDITIONAL_AND_AUTH_ROOT`, and
   `CERT_CHAIN_POLICY_ALLOW_TESTROOT_FLAG`: handshake completes under
   manual validation (server sees SNI), but the chain policy reports
   `CERT_E_UNTRUSTEDROOT` (0x800B0109) in **every** case, trusted root
   included — the engine will not anchor at a memory-store-only root.
3. **Manual validation + explicit extra-store check** (implemented):
   when the policy pass fails specifically as untrusted-root, the
   header checks the leaf itself — SAN dNSName/iPAddress match for
   the server name (CN only when no SAN present), validity window,
   server-auth EKU when an EKU extension exists — and walks a
   `CryptVerifyCertificateSignature` chain from the leaf to a
   byte-identical anchor in the caller's store. This yields the
   distinct wrong-name/expired outcomes above and the trusted
   success. It is test-root machinery: production probes must leave
   `extra_root_store` null and use automatic Schannel validation
   (case "https self-signed, no extra root" shows that path failing
   closed with a distinct class). No revocation check is done on the
   explicit path.

One framing discovery worth recording: `DecryptMessage` with the
textbook `[DATA, EMPTY, TOKEN, MISSING]` arrangement returns
`SEC_E_INVALID_TOKEN` (0x80090308) for every record on this build
(verified against both a Python server and `openssl s_server`, and
against a curl/Schannel control that decrypts the same server fine).
The arrangement libcurl's schannel backend uses —
`[DATA, EMPTY, EMPTY, EMPTY]` input, plaintext returned in buffer[1]
(re-typed `SECBUFFER_DATA`), extra ciphertext reported as
`SECBUFFER_EXTRA` — works. The prototype uses the libcurl
arrangement; `EncryptMessage` uses the separate token/data/trailer
buffers from `SECPKG_ATTR_STREAM_SIZES`.

### Conclusion

**Viable for the direct probe path.** Dialing the validated IP,
presenting SNI + certificate verification against the
caller-chosen name, and sending the authority as `Host` all work
together for https-by-hostname — the split WinHTTP cannot express —
with fail-closed, distinctly-classified certificate errors and no
ignore-certificate flag anywhere (a test asserts the tokens are
absent). Plain http over IP+Host (the Option-2 shape, but on raw
sockets) works identically. `capture_dns_pinning` can honestly move
off BLOCKED for direct probes **once the transport is wired and the
plan honesty rule is revised to credit this transport** (see below);
until then `ConnectPlan.pinned` for https-by-hostname correctly
stays false in `capture_parity.h`, because the static header alone
does not connect anything.

### Integration steps for `main.cpp` (not done by this task)

1. Native build: link `secur32` and `crypt32` in `native/build.ps1`
   (today: ws2_32 only of the needed set); include `pinned_probe.h`
   before any other header that pulls in `schannel.h`
   (`SCHANNEL_USE_BLACKLISTS` is defined by the header for
   `SCH_CREDENTIALS`/ALPN).
2. In the capture-probe path that today calls `http_fetch_text`
   (`main.cpp:4578`-area, caller-owned by another task):
   - per hop, build `capture_parity::plan_connect(...)` with a
     `direct_proxy_dns_decision()`-equivalent decision; if the plan
     is proxied/unknown, **keep failing closed** (this transport has
     no proxy at all — `use_proxy=true` plans must never reach it);
   - call `pinned_probe::pinned_get_plan(plan, path_and_query,
     probe_headers, options)` with `direct_only_attested=true`,
     the existing stop/cancel atomic wired to the probe's flag, and
     probe timeouts/caps; `path_and_query` is derived from the
     validated hop URL (fragment already stripped by `HopLoop`);
   - map `Result` back onto the existing probe outcome shape:
     `outcome==ok` → status/headers/body (caller keeps its
     `probe_response_size` logic); `cert_*` → a distinct
     certificate-failure probe result (never retry-with-ignore);
     `cancelled`/`timeout` → the existing cancel/timeout results;
     refusals → the existing policy-stop result;
   - redirects stay manual: a 3xx `Result` is fed through the
     existing `HopLoop::plan_redirect` + fresh `plan_connect` +
     fresh pinned GET per hop, exactly as today.
3. Leave every download path on WinHTTP for now (see gaps); only the
   direct capture-probe GETs switch transports. Keep a fallback? No:
   if the pinned transport refuses (proxied/unknown attestation),
   the probe stops fail-closed as it does today under the proxy
   rule — silently falling back to hostname-connect WinHTTP would
   re-open the TOCTOU window the pinning work exists to close.
4. Only after (2) passes the native suite on the target OS matrix
   should `capture_parity.h` gain a transport-credited honesty rule
   (e.g. a `custom_transport_executed` marker set by this header's
   caller) and `PARITY_GATE.md`'s `capture_dns_pinning` move off
   BLOCKED — for direct https-by-hostname probes only.

### Remaining gaps

- **HTTP/2 and HTTP/3**: none — HTTP/1.1 only, by design. Servers
  that require h2 (rare for probes) will fail; ALPN is opt-in and
  offers only `http/1.1`.
- **TLS 1.3**: not offered (1.2 only, above). Revisit when the OS
  matrix reaches builds where Schannel negotiates it from
  `SCH_CREDENTIALS` by default.
- **Renegotiation**: `SEC_I_RENEGOTIATE` from `DecryptMessage` is
  treated as a fail-closed recv error, not pumped through ISC.
  A server demanding renegotiation mid-probe will fail the probe.
- **IPv6 connect**: the socket code accepts AF_INET6 literals
  (`inet_pton` branch), but no IPv6 server case was run; the test
  servers are IPv4-only. Needs a live IPv6 loopback case before
  claiming it.
- **Timeouts/cancellation granularity**: recv polls every 50 ms;
  connect polls every 50 ms. A cancel during a single `send()` of a
  large body is bounded by `SO_SNDTIMEO`, not the flag.
- **Connection pooling**: none (one request per socket, `Connection:
  close`). Correct for probes; downloads would need pooling policy
  design, streaming bodies, `Range`/`If-Range` resume, segmented
  parallel transfers, and the rate-limiter/cancel plumbing.
- **Downloads and proxy CONNECT**: unchanged and still WinHTTP.
  A pinned download transport additionally needs proxy CONNECT
  (by validated IP, with 407 handling or an explicit refuse for
  authenticated proxies), SOCKS if ever supported, and redirect
  manualisation on the download sites — a separate project, as the
  spike recommended. Proxied capture probes stay fail-closed in
  the meantime.
- **Explicit extra-root path**: no revocation checking, wire
  intermediates must also be in the caller's store (or the leaf
  self-signed), path length/basic-constraints not enforced. Test
  machinery only; production relies on automatic validation.
- **MSVC SDK re-verification**: header written against the zig
  mingw-w64 SDK (SecBuffer `pvBuffer`, `cbMaximumMessage`,
  `SECBUFFER_STREAM_TRAILER`, ANSI SSPI entry points for ASCII
  names). Re-verify against the MSVC SDK during integration —
  field names above are the portable spellings, but the
  `W`-variant SSPI signatures differ between SDKs.

## Stage-K wiring outcome (2026-12-15, `native/main.cpp`)

Option 3 is now wired for the direct capture-probe path, exactly as
stepped out above: `http_fetch_text` (probe_size / streamSizes /
probe action) resolves once per hop, validates every answer with
`capture_parity::plan_connect`, and dials the validated IP via
`pinned_probe::pinned_get_plan` with the original hostname as SNI/Host;
redirect hops are re-validated and re-pinned, certificate failures fail
closed, and a configured proxy refuses the pinned path. Downloads moved
to manual redirects (`download_redirect.h`, WinHTTP sessions inside that
header) but still connect by hostname and are honestly unpinned.

`WinHttpConnect` sites remaining in `native/main.cpp` at stage N:
`main.cpp:3381` (`probe_segment_source`), `main.cpp:3873`
(`fetch_bytes_app`, media fetch), `main.cpp:5287` (`inspect_link`, link
preview), `main.cpp:6959` (`grab_fetch`, site grabber). No other
hostname-connect site remains in `main.cpp`; the former
`transfer_segment` / single-stream / `http_fetch_text` sites are now in
`download_redirect.h` / `pinned_probe.h` respectively.

Stage-O–AO preview changes shifted the four remaining
`WinHttpConnect` call sites in `main.cpp` to `main.cpp:4100`
(`probe_segment_source`), `main.cpp:4592` (`fetch_bytes_app`),
`main.cpp:6084` (`inspect_link`), and `main.cpp:8031` (`grab_fetch`).
The transport and DNS-pinning gate are unchanged by that shift.

## Stage AP: actual download transport acceptance

The capture-probe transport is **not** the download transport. The current
download byte sink in `download_redirect::fetch_download` uses WinHTTP by
hostname after DNS-policy validation (initial-URL validation was added in
the Stage AP groundwork below). The segment eligibility/reprobe path
(`probe_segment_source`) and media fetches (`fetch_bytes_app`, including
manifests, keys and segments) have separate hostname-based WinHTTP requests.
The read-only replacement audit now reports `download_dns_pinning` as
**BLOCKED**, independently of capture-probe pinning and UI parity.

Do not clear the gate just because an initial URL is validated: WinHTTP
re-resolves the hostname, so the address actually dialed is still unbound.
Likewise, substituting an IP for the WinHTTP connection without retaining
the original HTTPS SNI and certificate name is not acceptable.

Safe rollout order:

1. Validate the initial URL as well as redirect targets according to
   persisted job origin: manual UI/CLI jobs may use private addresses;
   browser-captured jobs require public addresses. Keep the existing
   test-only private-host exception separate and do not silently discard
   configured/system proxy behavior. This is defense in depth, **not pinning**.
2. Build a streaming successor to `pinned_probe.h`: resolve and validate
   every address on each initial URL, retry, reprobe, redirect and media
   request; dial only the selected validated IP; retain original authority
   for `Host`, SNI and certificate verification; and expose response status
   and headers before writing any bytes. Preserve range/validator assessment,
   chunk framing, limiter, cancellation, reset barriers and flushed
   checkpoints. No fallback to hostname-connect WinHTTP on refusal.
3. Determine the effective proxy per hop, including system proxies and
   bypass rules. An explicit IP-target `CONNECT` needs separate tested
   authentication and trust semantics; when it is unsupported, refuse with
   a clear outcome rather than silently connecting directly or claiming
   that a proxy's remote DNS is pinned.
4. Exercise DNS-rebinding, mixed/private/empty answers, original-host SNI,
   wrong-name/untrusted TLS with zero HTTP bytes, IPv4/IPv6, redirects and
   cross-origin credential isolation, single/ranged/segmented/paused/resumed
   transfers, media reloads, cancellation and reset races, and proxy
   selection. A runtime security matrix, not text markers, is required to
   clear `download_dns_pinning`.

Stage AP groundwork completed so far: `fetch_download` now checks the
initial URL's full DNS answer set against its job-origin policy before
opening WinHTTP, subject to the separate explicit preview-test exception.
The segment-eligibility probe and media fetch entry point also check their
initial URLs. The segment probe now disables WinHTTP automatic redirects and
follows only origin-checked, downgrade-rejecting manual hops with a bounded
budget and same-origin header replay. Media fetches now do the same for each
initial, redirect and reload URL, and every one of these connections remains
hostname-based. The
direct-only pinned probe
supports optional body-chunk and pre-body header callbacks, without retaining
streamed bytes in its result. Focused tests verify large HTTP/HTTPS bodies,
chunked and close-delimited framing, body limits, header/body refusal,
original-host SNI/Host, and wrong-name certificate refusal before HTTP
bytes. **These checks and manual hops do not switch actual byte transfers,
segment probes, or media requests to the pinned transport; download DNS
pinning remains blocked.**
The WinHTTP streaming path still owns all existing byte-range, validator,
reset-barrier, limiter and checkpoint logic; it must not be replaced by a
whole-body probe call or a new writer that skips those checks.
The preview's `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS=1` fixture override must
also be disabled or otherwise proven unavailable in a production build
before release; it is not a security feature for ordinary users.
User decision: preserve Python's ability to download explicitly entered
private-network URLs, while restricting browser-captured URLs to public
addresses. This requires trusted persisted job provenance, source-aware
initial and redirect checks, and per-hop pinning even for allowed LAN
requests. The fixture override is not an end-user substitute.
`native_jobs.origin` is set from the trusted creation path, including
ID-less File Info handoffs, and survives restart/redownload. Pre-origin-schema
native jobs with no `capture_id` cannot distinguish manual from ID-less
handoffs; the migration treats them as manual for compatibility. Review
that legacy ambiguity explicitly before enabling an installed switch.

After the link-preview and grabber migration, no `WinHttpConnect` call
remains in `main.cpp`; re-grep to confirm before any transport change. The
legacy hostname branch in `download_redirect.h` is retained only for
non-production test callers.

The pure `download_proxy_policy.h` gate models a URL-bound effective
route. It rejects named proxies, mixed PAC fallback, lookup failures, and
unconfirmed bypasses; only an independently confirmed direct route for that
exact URL may use a future direct-only pinned socket. It deliberately does
**not** query WinHTTP or replace `apply_proxy`. The adapter below does not
evaluate bypass/PAC rules: it refuses them when applicable to the WinHTTP
session (not when merely configured in unused IE settings).

Stage AP preview route adapter (`download_proxy_route.h`) now queries the
fresh WinHTTP transfer session, WinHTTP machine default and current-user IE
proxy configuration after `apply_proxy`, then checks each full URL before
`WinHttpConnect` in `fetch_download` (initial, retry and redirect). The
production single-stream and segmented transfer adapters install the gate.
Ranged redirect targets are additionally checked before calling the separate
reprobe callback, then checked again on the transfer's next fresh session.
The segment-eligibility/restart probe now applies the same app proxy setting
and route gate on every hop before a validated-literal pinned connection.
Only a DEFAULT_PROXY session reporting NO_PROXY with matching NO_PROXY
WinHTTP machine default, empty app proxy and no WinHTTP/app bypass is
permitted. Per Microsoft's `WinHttpOpen` documentation, DEFAULT_PROXY reads
the static WinHTTP registry setting and **does not inherit** browser/IE
settings; IE WPAD/PAC/named settings are diagnostic only and do not veto a
consistent static direct session. By contrast, AUTOMATIC_PROXY sessions can
consume per-user settings, PAC and WPAD; they are not accepted. Named proxies,
any effective bypass (even one that might match), automatic routes, query
failures, inconsistent WinHTTP settings and non-ASCII URLs are refused as
`unsupported_proxy_route` before the transfer connection. This is deliberately
more restrictive than existing WinHTTP behavior: proxied downloads, including
system proxies and bypasses, do not work in this preview until their effective
per-URL route and pinned proxy transport are implemented. It does **not**
infer that a named proxy with a bypass is direct, execute PAC, change a system
setting, or fall back to a hostname connection after refusal.
On this test machine, the live DEFAULT_PROXY session and machine setting both
report NO_PROXY, while current-user IE settings enable WPAD auto-detection.
The route adapter now permits this static direct configuration: IE WPAD is
configured but unused by these DEFAULT_PROXY sessions.

This adapter's direct verdict is a conservative pre-connect policy decision,
not an atomic binding of mutable proxy configuration. Production single/
segmented transfers, their eligibility/reprobe GETs and media requests now
use pinned sockets behind this gate, and link preview and the grabber do too
via `pinned_hop_fetch.h`. `download_dns_pinning` remains BLOCKED (see the
final section).

Stage AP isolated transport slice: `download_pinned_hop.h` offers a single
direct-only streaming GET using `pinned_probe.h`. It requires a configured
session and a per-URL route attestation, resolves and validates the *complete*
fresh address set according to trusted-manual versus captured provenance, and
dials only a validated IP while keeping URL Host/SNI/certificate identity.
`tests/test_native_download_pinned_hop.py` exercises actual HTTP/HTTPS loopback
peers, proxy refusal before resolution, invalid/mixed DNS, fresh-answer
rebinding simulation, wrong TLS name, callback refusal and cancellation.
This boundary does **not** implement download redirects, assess Range/If-Range,
limit bandwidth, enforce the ResetBarrier or flush checkpoints. It is called
by the segment-eligibility/reprobe path, whose caller handles redirects and
range assessment; `fetch_download` uses `pinned_probe` directly and retains
the reset/checkpoint machinery. Media manifests, keys, segments and reloads
now use the same pinned hop with manual redirects and origin-aware DNS
policy. Link preview and the grabber use `pinned_hop_fetch.h`, the same
per-hop policy wrapped in a bounded manual-redirect loop; `download_dns_pinning`
stays BLOCKED on the unproven runtime matrix (final section).

This is not proof of a per-request observed socket destination. Querying
`WINHTTP_OPTION_PROXY` on a request *before send* reports configured proxy
data, not an independently resolved PAC or bypass route; those routes still
fail closed. Reading the registry and session cannot atomically prevent a
later settings change or a WinHTTP internal refresh; a discrepancy already
visible at inspection fails closed, but changes after inspection cannot be
proved absent. No global Windows proxy configuration is modified.
References: [WinHttpOpen](https://learn.microsoft.com/en-us/windows/win32/api/winhttp/nf-winhttp-winhttpopen),
[WinHttpGetDefaultProxyConfiguration](https://learn.microsoft.com/en-us/windows/win32/api/winhttp/nf-winhttp-winhttpgetdefaultproxyconfiguration),
[WinHttpGetIEProxyConfigForCurrentUser](https://learn.microsoft.com/en-us/windows/win32/api/winhttp/nf-winhttp-winhttpgetieproxyconfigforcurrentuser),
[WinHTTP option flags](https://learn.microsoft.com/en-us/windows/win32/winhttp/option-flags).

## Stage AP pinned production/segment-probe update (2026-12-17)

Historical hostname inventories and "not yet wired" statements above describe
earlier stages, not the current preview. Production single-stream and segmented
transfers now set `pinned_transport` in `download_redirect::fetch_download`.
`probe_segment_source` now uses `download_pinned_hop::fetch` through the shared
range-0-0 reprobe logic: each redirect hop checks the effective direct route,
re-resolves and validates the complete DNS set against the persisted job
origin, dials the validated literal, and retains the URL authority for Host,
TLS SNI and certificate-name verification. The eligibility probe only replays
safe stored headers on same-origin hops; it does not send If-Range. A 200 or
invalid 206 cannot establish segmented eligibility. Rejected routes have no
hostname fallback. The separate `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS` fixture
override does not grant captured-private access in this pinned probe.

After the link-preview/grabber migration, `native/main.cpp` contains no
`WinHttpConnect` call. The legacy hostname branch in
`native/download_redirect.h:1013` is retained for non-production test
callers; production single/segmented requests use the pinned branch.
`download_dns_pinning` is still BLOCKED: this migration has not proven the
IPv6/live production matrix, a pinned proxy-CONNECT transport for proxied
routes, or the installed-switch runtime security matrix, and the parity
gate's static inventory still finds the retained legacy branch.

## Stage AP link-preview/grabber pinned update (2026-12-17)

`native/pinned_hop_fetch.h` is a bounded manual-redirect GET over
`download_pinned_hop::fetch`. Both remaining `main.cpp` hostname sites now use
it:

- `inspect_link` (`main.cpp:6225`) is a ranged probe (`Range: bytes=0-15`)
  with strict header assessment (only 200/206; identity encoding; a parseable
  `Content-Range` for 206), a 64 KiB body cap, and at most the 16-byte
  signature sample retained. Its only caller is the Add URL dialog, whose URL
  and source fields are user-entered, so it passes `trusted_manual=true`; the
  function defaults to public-only if a future caller cannot attest that.
  Referer is sent initially and preserved only on same-origin hops.
- `grab_fetch` (`main.cpp:8191`) is the user-started site grabber: 2 MiB cap,
  cancellation via the existing atomic, no Range, strict 2xx (not 206)
  acceptance, and manual provenance as specified.

Each hop opens a `DEFAULT_PROXY` session, applies `apply_proxy`, attests the
effective per-URL direct route with `download_proxy_route`/`download_proxy_policy`,
re-resolves and validates the complete fresh DNS answer (manual provenance
may reach private/LAN addresses; captured provenance is public-only), and
dials only the validated IP with the URL authority kept for Host, SNI and
certificate verification. Redirects are manual with a 10-hop default budget,
https->http downgrade rejection, and full DNS revalidation per hop. Refusals
have no hostname fallback and write no body bytes. `tests/test_native_pinned_hop_fetch.py`
drives loopback HTTP/HTTPS fixtures for peer-IP visibility, captured-private
refusal before connect, manual-LAN allowance, same-origin Referer retention,
cross-origin Referer drop with revalidation, TLS SNI plus wrong-name refusal
before any HTTP byte, https->http downgrade refusal, and the body cap.
