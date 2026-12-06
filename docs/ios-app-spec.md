# Music discovery: iOS app and platform spec

**Status:** Draft 0.3, 2026-12-06. First research pass plus the owner's decisions of the same day (section 9). Nothing here is built.
**Scope:** Move the product from a single-process Telegram bot to an iOS app on a backend that can serve orders of magnitude more users, with an MCP server so AI agents can use it too.

Everything in "Proposed" sections is a design proposal, not a decision. Section 9 lists what needs your call. Claims taken from outside sources are marked *verified* (read in the primary source), *secondary* (reported by third parties, primary not yet read), or *unverified*.

---

## 1. Summary

1. **The data layer has to change before the client does.** The bot calls third-party APIs live on every request. That cannot scale, and two of those APIs do not permit it commercially (section 3). The platform should run on a similarity graph we build ourselves from openly licensed data dumps.
2. **The app is a record store, not a chatbot.** The home screen is a crate of cover-art cards. Conversation is a tool for steering the crate, not the main surface.
3. **One service layer, three front doors.** The iOS app, the Telegram bot and an MCP server all call the same backend functions (discover, feedback, profile, saved picks).
4. **The language model writes copy; it does not choose artists.** Selection, ranking and the popularity mix stay in code, as they are now. This keeps cost per request low and predictable.

### North star (owner, 2026-12-06)

Build the ultimate music curation app: the place a serious listener ends up and has no reason to leave. Proposed reading of what that requires, to be confirmed:

- **Curation, not recommendation.** Streaming services already answer "more like this". The gap is a trusted pick with a reason, the way a good record-store clerk works. Every pick names why it is for this person and where to start.
- **The asset is the taste record.** Every love / know-it / not-for-me, kept per user and owned by us, is what no competitor can copy. The catalogue data is open; the judgement data is ours.
- **Editorial signal on top of listening data.** Co-listening data pulls toward the famous. Critics, label rosters, scenes and credits (who produced, who played on it) are what surface the record nobody else would have shown you.
- **One measure of success:** the share of picks a user marks "love it" for an artist they did not already know.

### Scope correction (owner, later on 2026-12-06)

The record store is one use case, not the product. The product is curation people trust, wherever they listen or buy. Streaming listeners are the larger audience: they have every song available and do not trust what the service's algorithm suggests; they trust people with taste. Evidence: the album-review channel theneedledrop has about 3 million subscribers and about 1.2 billion total views (*verified against Social Blade and vidIQ, 2026-12-06*).

Proposed consequences, to be confirmed:

- **Two moments, one taste record.** "What should I play next?" (daily, on the streaming service the user already has; the app links out) and "should I buy this?" (in the shop). The same feedback history serves both.
- **The pick must sound like a person with taste, and be right.** A reason, a place to start, a willingness to say "skip this one". Trust is earned by being right about records the user did not know; that is the number in the north star.
- **Daily use comes from streaming, not shopping.** Most people visit a record store rarely. The app screens in section 5 should lead with the daily pick, with the in-store check one tap away.
- **Open question: named curators.** People trust a specific voice. Whether the app has its own single voice, or lets users follow human curators whose taste shapes their picks, is undecided. The bot currently uses two critics' published ratings as a quality signal; *whether that use is permitted in a commercial product is unverified.*

### Later idea: a critic-aware model (owner, 2026-12-06; not for the first version)

Train an open-weight model (the owner named Qwen) on published music criticism (Fantano, Scaruffi, Pitchfork and similar) so the app can tell a user what critics said about a record. Until then the app shows no critic scores (owner decision, same day).

Notes to settle before any work starts, all *unverified*:
- **Attribution needs lookup, not memory.** A model trained on reviews will produce confident "critic X said" lines that are sometimes wrong, as the first API test showed with an invented date. Statements attributed to a named critic should be looked up from stored reviews and quoted or linked; a trained model is better suited to learning how critics write and reason about records.
- **Rights.** Whether reviews may be collected, used for training, and summarised or quoted in a product depends on each site's terms and on copyright law. Needs a proper check per source.
- **Alternative with less risk:** license or partner with critics directly, which also fits the open question about named curators.

### In-store use case (owner, 2026-12-06)

A person walks into their local record store with the app in hand and shops with confidence instead of guessing. Proposed consequences, to be confirmed:

- **The core action is "check this record".** Hold up a record, scan the barcode or photograph the cover, and get an answer in a couple of seconds: is this for me, why, and how it relates to what I already love. Barcodes are missing on many older and second-hand records, so cover and text recognition, plus typing the artist, must work too.
- **Every physical format, not just vinyl.** CDs are in scope from the start (owner, 2026-12-06), and cassettes should not be excluded by design. The verdict is about the album; the format and pressing are details of the copy in hand. The user can say which formats they buy so the shopping list and any format-specific notes match.
- **A shopping list to walk in with.** Picks the user loved or saved become a "look for these" list, ordered by how strongly they fit.
- **Record-level data, not just artist-level.** The graph must go down to the album and the specific release (which album to buy first, which pressing this is). The Discogs data dump is the candidate source for barcodes and pressings. *Unverified: that the dump includes barcodes and that its licence permits this use.*
- **Works in a shop.** Poor signal, one hand, a few seconds of attention. The user's own profile and shopping list must work offline; the verdict screen must be readable at a glance.
- **Open question: price guidance** ("is this a fair price?"). It would need marketplace sales data, which is not in any open dump we have checked.
- The record store is who we send the sale to. This fits the existing rule that the app links out to buy and takes no cut for now.

### Sharing and collection (owner, 2026-12-06)

Users can post a purchase to their social accounts and invite friends to view their curated collection and taste. Proposed consequences, to be confirmed:

- **A collection, separate from picks.** "I bought this" is a new action on the verdict screen and on any pick. It records the album, the format and, optionally, the shop. Purchases are the strongest taste signal we get and feed the next verdicts.
- **A share card per purchase.** An image sized for stories and feeds (cover, title, a one-line reason it fits the buyer, the shop if given) sent through the standard iOS share sheet, so it works with any social app without integrating each one.
- **A public collection page on the web.** Friends who do not have the app must be able to open the link. It shows the collection and a short taste summary, with a prompt to get the app and compare taste. This is the growth loop: purchase, post, friend opens page, friend installs.
- **Private by default.** Nothing is public until the user turns sharing on; each purchase can be kept off the public page.
- **Tagging the shop** gives record stores a reason to recommend the app to customers.
- *Unverified: whether cover images from our sources may be used in shared images and on public pages. Needs a rights check before design is final.*

## 2. Goals and non-goals

**Goals**
- A native iOS app whose first screen delivers picks within a few seconds for a returning user.
- A backend with no per-user state in process memory, so it scales by adding instances.
- Taste that compounds: every love / know-it / not-for-me changes the next crate.
- Agent access through MCP with per-user authorisation.
- Bandcamp stays the place we send people to buy.

**Non-goals for the first release**
- Android, web app, in-app music streaming, in-app purchase of music, social features.

**Scale target (decided):** launch sized for 10,000 daily active users, with a design that can grow to 1 million and then 10 million daily users without a rewrite. Section 4.6 says what changes at each stage.

**Markets (decided):** United States first. The design must allow a fast move into South America, Asia, Africa and Europe.

## 3. Constraints found in research

| Topic | Finding | Status | Consequence |
|---|---|---|---|
| Deezer API | Developer terms limit use to private, personal, non-commercial purposes unless Deezer approves otherwise in writing | Secondary (search summary of Deezer's terms page; full terms not yet read) | Cannot be the production data source for a commercial app without an agreement. **This also applies to the bot as deployed today if it earns revenue.** |
| Deezer API (access) | Every call from the production server (AWS address) is refused with HTTP 403; the same calls work from a home connection | Verified (probed from inside the production container, 2026-12-06) | Deezer was removed from the bot on 2026-12-06. Similarity and popularity now come from ListenBrainz, albums from MusicBrainz, covers from Cover Art Archive. |
| Last.fm API | Non-commercial only without a commercial agreement | Secondary | Same as above |
| Bandcamp | Scripted access gets a bot-check page; public API is for labels and merch partners only | Verified (observed directly; developer page) | Link out only. No Bandcamp data in the pipeline. |
| MusicBrainz | Core data CC0. Tags, genres, ratings and annotations are CC BY-NC-SA | Secondary | Core data is usable commercially; do not use MusicBrainz tags or genres in a commercial product |
| ListenBrainz | Data dumps described as CC0; MetaBrainz asks commercial users for financial support | Secondary | Candidate source for our own similarity graph. No ready-made similar-artist file was found; we would compute it from listening data or negotiate access. |
| Discogs | Monthly data dumps are CC0. API has restricted-data terms and a per-minute cap (60/min authenticated, per a third-party listing) | Secondary | Use the dumps for label and style relationships; stop calling the API per request |
| Apple MusicKit | Catalog search, artwork and preview objects exist; needs a developer token. Rules for using previews and artwork in a non-subscriber app were not found | Verified for capability, unverified for usage rules | Likely the right licensed source for artwork, previews and library import on iOS. Terms must be read before design depends on it. |
| App Store: external purchase links | US-storefront apps can link to outside purchases without a special entitlement; other storefronts still restrict this for music apps. Litigation is ongoing. | Secondary, conflicting dates | "Buy on Bandcamp" buttons look viable in the US. Other countries need a check per storefront. |
| App Store: AI data sharing (5.1.2(i)) | Apps must disclose and get explicit permission before sharing personal data with third-party AI | Verified (Apple developer news) | A consent screen before any taste data reaches the model provider |
| App Store: sign-in (4.8) | If a third-party login is offered, an equivalent privacy-preserving option is required | Secondary | Offer Sign in with Apple |
| MCP | Latest spec reported as 2026-07-28: stateless, Streamable HTTP transport, OAuth with the MCP server as resource server | Secondary | Build the MCP server stateless over HTTP from the start; read the spec itself before implementation |

## 4. Proposed architecture

### 4.1 Data pipeline (the part that makes scale possible)

- **Artist graph in our own database.** Nodes are artists (keyed by MusicBrainz ID). Edges carry a similarity score and a source.
  - Similarity from ListenBrainz listening data.
  - Label-mate and style edges from Discogs dumps.
  - Critical signals already in the product (Scaruffi index, Fantano dataset) attached as node attributes.
- **Popularity per artist** for the established / mid / deep-cut tiers. Source to be chosen: listen counts from ListenBrainz, or a licensed catalog source. The Deezer fan count used today is not available under its terms.
- **Scheduled rebuild** (for example monthly, matching dump cadence), not per-request calls. A request becomes a few indexed database reads.
- **Licensed enrichment at the edge**: artwork, previews and album lists from MusicKit, fetched by the app or cached by the backend as the terms allow.

### 4.2 Backend

- **API service**: stateless HTTP service. Python fits, since the engine, profile logic and prompts are already Python and the repo already has a FastAPI server folder.
- **Database**: PostgreSQL for users, profiles, feedback events, saved picks, conversations and the artist graph.
- **Cache**: a shared cache for hot graph lookups and rendered crates.
- **Workers and a job queue** for anything slow: crate generation with model-written copy, weekly picks, playlist imports, graph rebuilds.
- **Model calls**: server-side only, never from the device. Copy generation streams to the app over server-sent events. Prompt caching on the shared system prompt.
- **Conversation state in the database**, replacing the in-memory sessions the bot uses today.
- **Auth**: Sign in with Apple, exchanged for our own short-lived tokens.
- **Observability from day one**: request latency, source failures, empty-crate rate, model cost per crate. The December outage went unnoticed until a user reported it.

### 4.3 iOS client

- SwiftUI on Swift 6, with the Observation framework for state and SwiftData for an offline cache of crates and saved picks.
- MusicKit for artwork, 30-second previews and optional import of the user's Apple Music library as the first taste signal (subject to the terms check in section 3).
- Push notifications for weekly picks.
- The app holds no secrets and makes no direct calls to data providers other than MusicKit.

### 4.4 MCP server

- A remote, stateless MCP server over Streamable HTTP, sitting on the same service layer as the app API.
- OAuth so an agent acts for one signed-in user, with separate read and write scopes.
- Proposed tools:
  - `discover_artists`: seeds, mix (balanced / deep / familiar), count. Returns structured picks with tier, why-it-matches signals and links.
  - `get_taste_profile`
  - `record_feedback`: love / known / dislike
  - `list_saved_picks`, `save_pick`
  - `get_artist`: discography and neighbours
- Results are structured data. The agent writes its own prose, so MCP calls need no model spend on our side.

### 4.5 Telegram bot

Kept for now as a thin client of the same backend: free, for friends, and useful as a test surface. Its long-term future is undecided. As of 2026-12-06 it already runs on open sources only (ListenBrainz, MusicBrainz, Cover Art Archive, plus the Discogs API), called live per request. The platform replaces those live calls with the in-house graph; MusicBrainz's one-request-per-second limit is the bot's current bottleneck.

### 4.6 Scaling stages

The same design at three sizes. Each stage adds capacity to a part that already exists rather than replacing it.

| | 10,000 daily users | 1 million | 10 million |
|---|---|---|---|
| API | A few stateless instances in one US region | Autoscaled instances | Several regions, users routed to the nearest |
| Database | One PostgreSQL primary with a standby | Read replicas for graph and profile reads; feedback events moved to an append-only store | User data partitioned by user; the artist graph replicated read-only to every region |
| Crates | Built on request, cached briefly | Pre-built for active users on a schedule, so opening the app is a single read | Same, with pre-building spread across regional workers |
| Model copy | Written per crate on request | Per-artist blurbs cached and reused across users; the model personalises only the one-line reason | Most cards served from cached copy; model calls reserved for steering and new artists |
| Artwork and previews | Loaded by the app from the licensed source | Same | Same, with our own image caching only if the licence allows |
| Graph rebuild | One scheduled job | Same job, larger machine | Same job; output shipped to each region |

**Model cost, measured.** On today's build, the first recommendation round for a user cost about 2,700 uncached input tokens, about 10,300 cached-read tokens and about 1,700 output tokens (three requests measured on 2026-12-06, Claude Haiku 5.5). At the published prices that is roughly $0.0012 per round. Assuming one round per daily user, which is my assumption: about $12 a day at 10,000 users, $1,200 a day at 1 million and $12,000 a day at 10 million. Later turns in a conversation cost more because history grows. This is why the 1-million stage moves to cached copy.

### 4.7 Building for other regions from day one

Decided: US first, with the ability to expand quickly. To keep that cheap:
- All user-facing text in string catalogues from the first commit; no hard-coded English.
- "Buy" and link-out behaviour switched per App Store storefront by server-side configuration, since the rules differ by country (section 3).
- Region as a first-class field on users and deployments, so a second region is a configuration change.
- Privacy and data-residency rules researched per region before entering it. Not yet researched.
- Catalogue coverage measured per region before entering it (see Risks).

## 5. Product design (first pass)

**Principles**
- Cover art first, text second.
- Every pick says why it is here, in one line, naming the user's own artists.
- Deep cuts are labelled as such; that is a feature.
- One tap from a pick to Bandcamp.

**Screens**
1. **Welcome and sign-in**: Sign in with Apple, then the AI data-sharing consent.
2. **Taste setup**: three routes: import Apple Music library, paste a playlist link, or pick a handful of artists from a search field.
3. **Crate (home)**: today's eight picks as large cover-art cards. Each card: artist, album to start with, tier badge, one-line reason, preview play, and three actions (love, know it, not for me). A mix control (familiar ↔ deep cuts) at the top.
4. **Steer**: a text field over the crate ("more like billy woods", "something quieter"). Replies reshape the crate rather than opening a chat transcript.
5. **Artist page**: albums, neighbours in the graph, links out.
6. **Saved**: the user's kept picks.
7. **Taste**: the fingerprint that `/taste` produces today, designed to be shareable.
8. **Settings**: weekly picks notification, mix default, data and consent controls, delete account.

**Next design step:** a clickable prototype of screens 2 to 4 as a standalone HTML file, to settle the card layout and the steer interaction before any Swift is written.

## 6. Migration path (proposed order)

1. **Decisions and licensing**: scale target, data sources, MusicKit and Deezer terms read in full, App Store storefront plan.
2. **Service extraction**: move discovery, profile and feedback behind an HTTP API with PostgreSQL; point the Telegram bot at it. No user-visible change.
3. **Own the graph**: build the artist graph from dumps; switch discovery to it; remove live Deezer and Discogs calls.
4. **MCP server** on the service layer.
5. **iOS app**: prototype, then build against the same API.
6. **Launch hardening**: load test against the scale target, cost per user measured, App Review submission.

Steps 2 and 3 deliver the scale and the licensing fix whether or not the iOS app ships, and step 4 is small once step 2 exists.

### 6.1 Revised order: app and users before the pre-seed (owner, 2026-12-06)

The app is built and has real users before any money is raised. That makes the order above too slow: it puts the app fifth, behind infrastructure sized for 10k daily users. Proposed bootstrap order, to be confirmed:

1. **API in front of today's engine.** The bot's discovery, profile and feedback functions behind a small HTTP API, with the JSON profile files moved to a hosted PostgreSQL database. The Telegram bot becomes a client of it. Small, and everything after depends on it.
2. **First app version, three screens.** Onboarding (name a few artists you love), daily picks as cover cards with love / know it / not for me and a link out to play, and saved picks. Sign in with Apple. Nothing else.
3. **TestFlight with friends**, then the App Store.
4. **Second version: check a record** (search by typing first, scanning after), "I bought this", the collection, the share card and the public page. This is the growth loop, so it follows as soon as version one is stable.
5. **Measure from the first build:** weekly users, picks served, share of picks loved for artists the user did not know, purchases logged, installs per shared post.

Deferred until there are users or money: the in-house artist graph, the MCP server, load testing at scale, other regions. The exception is the one bottleneck already known: MusicBrainz allows one request per second for the whole service, so a local copy of the MusicBrainz data is the first infrastructure job once usage grows.

Costs and prerequisites before step 3 (*unverified, to check at the time*): an Apple Developer Program membership, and Apple's review rules for apps that send user data to a third-party AI model (section 3).

## 7. What carries over from today's bot

- The discovery engine's merge, tiering and slate logic.
- Taste profile model, including liked / disliked artists and mix preference (being added in the current build).
- The system prompt's voice and recommendation format.
- Scaruffi and Fantano validation layers.

## 8. Risks

- **Similarity quality from open data.** ListenBrainz's own team describes its similarity data as limited, and in testing it skewed toward big names for small artists. If the open graph is not good enough, a licensed source becomes necessary.
- **Popularity signal.** Without Deezer, the tier split needs a new source.
- **MusicKit terms** could rule out previews or artwork for non-subscribers.
- **App Review.** External-purchase rules differ by storefront and are still in court.
- **Coverage outside the US and Europe.** The open datasets come from volunteer communities, and how well they cover music from South America, Asia and Africa has not been measured. Each region needs a coverage test before launch there, and may need a regional data source.
- **Model cost at scale** is measured only for the first turn (section 4.6). Multi-turn conversations and the cached-copy design need their own measurements.

## 9. Decisions

**Made by the owner on 2026-12-06**
1. **Scale:** 10,000 daily active users at launch; able to scale to 1 million, then 10 million.
2. **Data:** commit to the open-data graph built in-house. No Deezer agreement.
3. **Revenue:** the product earns nothing until the data sources have changed. The Telegram bot stays free, for friends.
4. **Markets:** US only at first, with the ability to move quickly into South America, Asia, Africa and Europe.
5. **Telegram bot:** stays for now; long-term plan undecided.

**Still open**
1. Popularity source for the tier split once Deezer is gone (ListenBrainz listen counts are the first candidate to test).
2. Whether MusicKit's terms allow artwork and previews for users without an Apple Music subscription.
3. Whether similarity built from open data is good enough; needs a side-by-side test against today's results before the switch.
4. Hosting provider and regions.
5. App name and visual identity.

## 10. Sources

- Deezer developer terms: https://developers.deezer.com/termsofuse
- Deezer developer FAQ: https://support.deezer.com/hc/en-gb/articles/360011538897-Deezer-FAQs-For-Developers
- Last.fm API terms: https://www.last.fm/api/tos
- Bandcamp developer API: https://bandcamp.com/developer
- MetaBrainz derived dumps: https://metabrainz.org/datasets/derived-dumps
- MusicBrainz JSON data dumps (licences): https://wiki.musicbrainz.org/Development/JSON_Data_Dumps
- ListenBrainz data dumps: https://listenbrainz.readthedocs.io/en/latest/users/listenbrainz-dumps.html
- Discogs API terms of use: https://support.discogs.com/hc/en-us/articles/360009334593
- Discogs rate limits (third-party listing): https://apis.io/rate-limits/discogs/discogs-rate-limits/
- Apple MusicKit documentation: https://developer.apple.com/documentation/musickit.md
- Apple Music API documentation: https://developer.apple.com/documentation/applemusicapi.md
- App Review Guidelines: https://developer.apple.com/app-store/review/guidelines/
- Apple developer news, updated guidelines (AI data sharing): https://developer.apple.com/news/?id=ey6d8onl
- TechCrunch on guideline 5.1.2(i): https://techcrunch.com/2025/11/13/apples-new-app-review-guidelines-clamp-down-on-apps-sharing-personal-data-with-third-party-ai
- External purchase links in the US (iClarified): https://www.iclarified.com/97192/apple-updates-app-store-rules-to-allow-external-purchase-links-in-us
- MCP Streamable HTTP transport, 2026-07-28 spec: https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2026-07-28/basic/transports/streamable-http.mdx
- MCP authorisation overview (Stack Overflow blog): https://stackoverflow.blog/2026/01/21/is-that-allowed-authentication-and-authorization-in-model-context-protocol/
- Claude Haiku 5.5 overview and pricing: https://platform.claude.com/docs/en/models/haiku-5-5/overview
