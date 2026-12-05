# Part sourcing

Every part provider the server can query, what each one returns, and
which credentials it needs. No provider is enabled by default and there
is no fallback order.

Back to the [README](../README.md).

`part_search` queries **every** enabled part provider and merges the results,
each hit attributed to the source that found it. `part_fetch` then pulls one
part's detail from a provider you name.

Sources come in **two kinds**, merged into one result but never conflated. A
**library** provider yields geometry you can place. A **catalogue** provider
yields part identity, a datasheet and stock, and no geometry at all. Every hit
carries its `kind`, because discovering that a distributor hit has no symbol
after picking the part is the expensive way to learn it. They are not tiers and
neither is a fallback for the other: a catalogue tells you *which* part to use
and hands you the datasheet every check here measures against, and a library
tells you whether you can draw it.

| Provider | Kind | What it is | Network | Credential |
|---|---|---|---|---|
| `altium_local` | library | The `.SchLib` libraries already on this machine. The only source that answers whether you **already own** a part, which is what stops an import creating a second symbol with a slightly different name. Altium reads the libraries through its own library reader, so it needs Altium running; the files are never opened directly. Nothing to download: a hit is already an Altium symbol. Point it with `EDA_AGENT_ALTIUM_LIBRARIES` | no | no |
| `digikey` | catalogue | Digi-Key's catalogue: MPN, datasheet, lifecycle and live stock. Needs an OAuth client from their developer portal via `DIGIKEY_CLIENT_ID` and `DIGIKEY_CLIENT_SECRET` | yes | yes |
| `easyeda` | library | EasyEDA / LCSC component data. Fetch by LCSC part number works; **search is unavailable** because the upstream endpoint was withdrawn | yes | no |
| `element14` | catalogue | element14 (Farnell, Newark): MPN, datasheet and stock. Needs `ELEMENT14_API_KEY`; `ELEMENT14_STORE` picks the regional storefront, which changes the catalogue you see | yes | yes |
| `mouser` | catalogue | Mouser's catalogue: MPN, datasheet and stock. Needs `MOUSER_API_KEY` | yes | yes |
| `nexar` | catalogue | Nexar, the API behind Octopart: part number, manufacturer, description and datasheet link, no prices or stock. Needs `NEXAR_CLIENT_ID` and `NEXAR_CLIENT_SECRET` | yes | yes |
| `tme` | catalogue | TME: MPN, datasheet and stock, strongest on European availability. Requests are HMAC signed; needs `TME_TOKEN` and `TME_SECRET`, and `TME_COUNTRY` selects the market | yes | yes |

**No provider is a default and none is preferred.** All are searched equally,
and the merged order is alphabetical by provider then part, which is not a
relevance ranking: do not read the first hit as the best one. `part_fetch`
requires the provider name rather than supplying one, so a fetch always states
which source it trusts. Tests enforce this rather than leaving it to
convention, because a default parameter or a preference sort would quietly make
one source the answer to every query.

A provider that cannot answer reports **why** instead of returning nothing.
"The endpoint is gone" and "no such part exists" are different answers, and
only one of them is a reason to stop looking.

Select a subset with `EDA_AGENT_PART_PROVIDERS=altium_local,easyeda` (the
variable selects, it never ranks). Call `part_search` with an empty query to list the providers
and who operates them.

**Two of the seven answer on a fresh install**, neither needing a
credential: `altium_local` reads the libraries already on disk (through
Altium), and `easyeda` fetches a part by its LCSC number (its search endpoint
was withdrawn upstream). The five catalogues each need their own credential and
none ships with one. Every source that cannot answer reports itself
unavailable, names the environment variable it wants, and says so per provider
in the search result
rather than folding into an empty list.

A client pointing at its own service is not a preference: the Digi-Key client
points at Digi-Key. What neutrality means
here is the absence of RANKING, and that is enforced by tests rather than left
to intent. No source is consulted as a fallback when another returns thin
results, none can reach the front of a merged list, and there is deliberately
no "default provider" setting to point anywhere.

**What was verified, and what was not.** Every catalogue endpoint above was
probed live before it was written into the code: a 401 or 403 proves the host
and path exist and refused only for lack of a credential. Three further
candidates were probed and **dropped** for answering 404 on the recalled URL
rather than being shipped as plausible guesses. What that probing could *not*
establish, without a paid credential, is the request and response shapes. So
every catalogue publishes `verified_live: false`, and the parsers are written
to degrade a single hit on a renamed field rather than assume a shape and lose
the whole search. The flag flips only when a client has actually run against
the live API.

**Access policy of the hosts, checked rather than assumed.** Every host these
providers reach was checked for a `robots.txt` before anything was built
against it. The catalogue APIs are used as documented, with a User-Agent naming this
project rather than impersonating a browser. TrustedParts was evaluated and **dropped**:
it returns 403 to non-browser clients, so access is by arrangement rather than
open, and nothing here works around that.

One measured behaviour is worth naming, because it is the failure this layer
exists to prevent: **Mouser answers an invalid API key with HTTP 200** and an
`Errors` array. A client that judged success by status code would report a
rejected credential as a search that ran and found nothing. Payload-level error
detection is in the shared base class, not in five copies, and a mutation test
confirms removing it breaks the guard.

Each hit carries `formats`, `usable_in` and `import_with`: the tool that turns
that hit into a real part on the active backend. Those live on the provider,
not on the part, so without them a result gives no way to tell a lead from a
dead end. `import_with` is derived from the same map that gates a provider's
Altium claim, so it can only ever name an importer that exists, and it comes
back empty (never a guess) for a format nothing reads.

A hit is a lead, not a verified part. The `provenance` and `license` fields
report what the provider claims about where its geometry came from, and a blank
means unknown rather than permissive. Audit any imported footprint against the
manufacturer land pattern with `lib_audit_footprint_vs_datasheet` before
trusting it.
