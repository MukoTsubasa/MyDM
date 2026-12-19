# Stage AS runtime security matrix

> **Status update (18 December 2026):** Retained as historical evidence.
> For current packaged Edge/Chromium extension and native-host claims
> (native-only `com.mydm.host`, observed-GET evidence, signed-URL storage
> privacy, durable-ack semantics, cold-start sync and extension-only
> staging), [`BROWSER_EXTENSION.md`](BROWSER_EXTENSION.md) is
> authoritative; earlier extension statements below are superseded where
> they conflict. Nothing here clears the parity gate or claims a native
> rebuild.

Concise inventory of the download-pinning evidence in this tree. A row is
"runtime" only when an executable test drove the behaviour against a real
loopback server (or a compiled harness with real WinHTTP/pinned sockets).
Policy-only fixture rows are marked as such. **Nothing here clears the
`download_dns_pinning` parity gate**: pinned proxy CONNECT and installed-switch
proof are still missing.

## Transport matrix

| Surface | Evidence (runtime unless noted) | Status |
|---|---|---|
| Direct HTTP, IPv4 | `test_native_pinned_probe.http_probe/chunked/close`; `test_native_download_fetch.pinned_direct` | proven on loopback |
| Direct HTTPS, IPv4 | `test_native_pinned_probe.https_trusted` (memory-store trust, SNI + Host asserted) | proven on loopback |
| Direct HTTP, IPv6 `::1` | `test_native_pinned_probe.test_ipv6_http_probe_uses_sockaddr_in6_and_preserves_host` (peer `::1`, Host `[::1]:port`) | proven on loopback |
| Direct HTTPS, IPv6 `::1`, DNS name | `test_ipv6_https_keeps_dns_sni_and_host_while_dialing_loopback` (peer `::1`, SNI `pinning.test`, Host `pinning.test:port`) | proven on loopback |
| Direct HTTPS, IPv6 `::1`, IP literal | `test_ipv6_https_ip_literal_certificate` (IP SAN `::1`; no SNI sent for an IP literal, Host `[::1]:port`) | proven on loopback |
| IPv6 public-address policy | `test_native_capture_parity` asserts public `2606:4700:4700::1111` accepted, different spelling of the same address matches binary-equivalently, `::1`/`::`/`fe80::1` rejected as non-public, mismatched answer rejected. `test_native_download_fetch.test_ipv6_manual_loopback_policy` proves manual provenance accepts `::1` while capture provenance rejects it | policy fixture |
| Redirects, ranged resume | `test_native_download_fetch.preserve/chain2/cross_port/validator_change/loop/bad_redirect`; `test_native_pinned_hop_fetch` same- and cross-origin hops | proven in harness |
| Resume / Range / If-Range | `test_native_download_fetch.ignore_range/wrong_range`; `test_native_download_redirects` policy | proven in harness + policy |
| Parallel segments | `test_native_download_transfer.multiworker_reset...` (shared `ResetBarrier`, no old bytes after truncate) | proven in harness |
| Media | `test_native_media_pinned` (needs an isolated preview exe); `test_native_download_pinned_hop` HTTPS identity | isolated preview + helper |
| Link preview | `test_native.NativePreviewTests.test_add_link_dialog_resolves_name_type_size_and_allows_override`: two loopback ports, Host and Range checked on both requests, Referer dropped on the port change, redirected filename and size displayed | isolated Win32 HTTP + helper TLS tests |
| Grabber | `test_native.NativePreviewTests.test_grabber_scans_pages_and_queues_selected_files`: loopback redirect and child page, request sequence and Host checked, four selected manual jobs persisted | isolated Win32 HTTP + helper TLS tests |
| Proxy refusal | `test_native_pinned_probe.test_use_proxy_refused` (`refused_proxy`); `test_native_download_fetch.pinned_proxy` (no origin request); `test_native_download_pinned_hop.test_proxy_and_mixed_answer_refuse_before_connect` | proven fail-closed |
| Manual HTTP proxy | `test_native_download_proxy_transport`: HTTP forward request, HTTPS CONNECT, redirects, origin TLS identity, wrong-name/refused/unreachable proxy with no direct retry | isolated HTTP proxy; origin DNS delegated |
| Public-only capture policy | `test_native_download_proxy_transport.test_captures_never_delegate_origin_dns_to_a_proxy` (HTTP and HTTPS, literal and hostname); `test_native_job_origin` (real CLI and private targets) | named proxy refused for non-manual jobs |
| Browser URL replacement | `test_native_job_origin.test_browser_replacement_cannot_inherit_manual_lan_access`: browser refresh of a manual job, restart, no loopback contact | isolated native host + CLI |
| Stale proxy decisions | `test_native_download_proxy_transport.test_proxy_redirect_requires_fresh_route_and_unambiguous_host`: a changed path cannot reuse a previous URL's route; alternate numeric target rejected | no second proxy request |
| Reprobe identity | `test_native_segment_identity.test_reprobe_cannot_authorize_another_representation`: redirect probe says A, range response says B at the same size; resume refuses, and with a stable server the final bytes contain no B | isolated Win32 HTTP |
| Resume checkpoint | `test_native_resume_checkpoint`: interrupted body flushes identity and resumes with exact Range/If-Range; unknown total, mismatched length, weak or missing validator never spliced; refused URL keeps the old partial; a failed SQLite reset keeps old file and cursors | isolated Win32 HTTP + SQLite |
| Migration isolation | `test_native_migration_live`: current `StateStore` schema, dry run and mid-apply failure change nothing, repeated apply is idempotent, source hashes unchanged, no checkpoint imported, Python partials untouched even after a native resume attempt | isolated CLI |
| Extension handoff | `test_native_extension_bridge`: the real `extension/background.js` worker runs with an emulated Chromium Port and talks to the real standalone host; explicit enqueue persists as captured and a duplicate capture ID is idempotent; no HTTP fallback | real worker JS + host, emulated browser API |
| DNS rebinding | `test_native_download_fetch.pinned_rebind` (fresh full answer per attempt; second bad answer rejects); `test_native_download_pinned_hop.test_rebind_simulation_checks_fresh_full_set_each_attempt` | proven in harness |
| Wrong TLS name | `https_wrongname_trusted`, `https_stream_wrong_name`, `test_ipv6_https_wrong_name_fails_closed`; `test_native_pinned_hop_fetch.test_https_sni_and_wrong_name_before_http` | proven fail-closed |
| Untrusted / expired certificate | `https_untrusted`, `https_expired_trusted`, wrongname-untrusted | proven fail-closed |
| Cancellation / timeout | `cancel_preset`, `cancel_mid_recv`, `recv_timeout`; transfer stop paths | proven on loopback |
| Unpinned-transport quarantine | `test_native_download_fetch.test_unpinned_transport_is_compile_time_quarantined`: production-shaped build (no macro) rejects `pinned_transport=false` as `unpinned_transport_not_permitted` | proven |

## Explicit non-claims

- **CONNECT by name does not pin origin DNS.** Only manual requests can use
  the supported static HTTP proxy. Effective PAC, ambiguous and matched bypass
  routes fail closed. Real machine proxy configuration has not been changed
  to test live policy transitions.
- The `MYDM_NATIVE_ALLOW_PRIVATE_HOSTS` environment hook is compiled only
  into a separate `MYDM_PRIVATE_HOST_FIXTURES` test executable. Normal
  manual LAN requests use persisted provenance without this hook.
- **Installed-switch proof is absent.** The preview registers as
  `com.mydm.preview.host` only; the installed Beta, extension, Python DB,
  downloads and partials are untouched and not validated by these tests.
- **Updater network access is separate.** The normal Stage AQ translation
  unit still contains `WinHttpConnect` in `updater_service.h::open_get_request`
  for feeds and packages. This is why the normal executable imports it.
  The preview's `build_update_config` does not require signatures. A
  production signing policy and a signed update/rollback rehearsal are
  outstanding; the updater wiring gate is not evidence of either.
- **Migration cannot reconstruct missing provenance.** Upgrading a pre-origin
  table or importing Python rows marks nonempty capture IDs as captured and
  other rows as unknown (public-only). An existing explicit origin is preserved;
  earlier experimental previews may already have assigned an ambiguous row
  `manual`. Use a clean isolated profile for migration rehearsals.
- Link preview and Grabber have isolated app-level HTTP evidence. This does
  not establish real public IPv6, system-proxy transitions, or application-level
  TLS identity on every surface.
- `download_dns_pinning` stays BLOCKED in `native/parity_gate.py`; the gate's
  documented requirement is end-to-end pinned transport evidence across the
  whole download surface.

## Legacy branch quarantine

`native/download_redirect.h` still contains the old hostname WinHTTP
(`WinHttpConnect`/`WinHttpOpenRequest`/`WinHttpReadData`) harness path. It is
now compiled only when `MYDM_DOWNLOAD_REDIRECT_ALLOW_UNPINNED_LEGACY` is
defined (the two harness tests pass `-D...`). Production callers
(`native/main.cpp` segment and single-stream adapters) always set
`pinned_transport = true`; without the macro the header rejects any unpinned
request before touching the network, and the legacy code is not in the
production binary.
