# Changelog

Notable changes to Aether are grouped by release. This project follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Upgrade notes

- Telegram and WhatsApp are now the only chat apps. Remove Discord from saved
  setup answers and local messaging and contacts settings. Revoke the old bot
  token and remove `DISCORD_BOT_TOKEN` from the deployment. To switch to WhatsApp
  on an existing instance, open Apps & Permissions and choose Connect. No data
  migration is required.

- Restart Aether to apply migration `047_discussion_topics`. It adds encrypted
  per-chat topics and source links. With history allowed, eligible earlier
  exchanges are indexed incrementally. No new provider, switch or key is
  needed. Existing privacy choices still apply. Work saved from a reviewed
  excerpt is independent: forget it separately from the chat.

- Restart to enable discussion recall. With history allowed, the configured
  reasoning model can receive bounded excerpts from older delivered exchanges
  in the same chat. New annotations share their source's encryption and
  deletion controls. No migration, new key or provider setting is needed.

- Restart to enable WhatsApp file continuity for new conversations. With
  history allowed, recent encrypted file references and questions can be
  reused on the same link after reconnecting. No migration is needed. Quota
  cleanup no longer evicts saved WhatsApp originals. Use **Forget** for owner
  uploads or **Manage saved history** for imported chats to free space.

- The configured reasoning model can now receive bounded questions and delivered
  replies from this chat to resolve follow-ups, including recent saved text after
  WhatsApp reconnects when history is allowed. This can add a model call and
  an original-file check. No new setting or migration is required.
- Restart after upgrading. Automatic summaries, reranking close search results
  and the proactive worker now default to on. Existing explicit settings win.
  To avoid extra provider calls, mail preparation or notices, set
  `memory.summaries`, `memory.query_rerank` and `proactive.enabled` to `false`
  before starting. Review overrides and enabled private chats. Custom skill
  lists need `draft_review` for reviewed checks. No new migration is required.
- New databases start ongoing work at `continuity_ceiling`, **Delegation**
  by default. Set a lower level or `"off"` before first startup if preferred.
  Upgrades do not raise existing choices. Review them in **Memory & Context**.
  Lowering the ceiling withdraws higher permissions; raising it again does not
  restore them. Draft checks and handoffs still require separate approval.
- Search may ask the scoring model to check even a single uncertain match.
  Set `memory.query_rerank` to `false` to skip this review. The default
  `memory.relevance_vector_floor` for paraphrases rises from 0.5 to 0.7.

- Rebuild the WhatsApp bridge and restart Aether for the new quoted file handling.

- With memory on, Aether now saves new WhatsApp owner conversations encrypted
  by default. Your configured models may process questions and matching excerpts.
  Review **Memory & Context** before upgrading. No migration is required and
  earlier conversations are not imported.

- Reinstall and restart Aether to update the WhatsApp bridge for direct owner
  uploads. With memory on, files explicitly shared with Aether on WhatsApp,
  including files quoted in requests, now persist in encrypted PostgreSQL
  storage, not just for a single turn. No schema migration is required.

- Startup indexes existing chat times and exchange links. No setup, transcript
  rewrite or new service is needed. Check `memory.default_timezone` for local
  week boundaries. With history enabled, older eligible messages and linked
  replies in the same private chat can now reach your configured model on demand.

- Reinstall Aether and restart it to update the bundled WhatsApp bridge for
  linked-device requests and quoted messages and files. All devices linked
  to your personal WhatsApp account can now issue requests and approve actions.
  Review **Linked devices** in WhatsApp and remove any you no longer trust.
  No database migration or new setting is needed.

- Existing installations with unfinished workspace setup get a one-time
  introduction in the next eligible private Telegram conversation.
  Finished workspaces stay finished. No migration or new setting is needed.
  Your reasoning model interprets setup replies; direct answers become profile
  defaults immediately. Review or remove them in **Memory & Context**.

- **Background work now includes mail preparation and waiting-reply checks.**
  If already enabled, eligible mail can reach your configured model even
  without ongoing responsibilities. Review connected accounts and private chats
  or turn Background work off before upgrading. Existing skill filters and
  memory permissions still apply. Remove obsolete `proactive.auto_prepare`,
  `proactive.waiting_review` and `agent.max_searches_per_day` settings.
  Search provider fees and quotas still apply.
- Startup adds encrypted ongoing responsibilities without a backfill. New reports
  and requests for decisions go to **all** connected private owner chats.
  See [setup and limits](docs/reference/configuration.md#ongoing-responsibilities-and-private-drafts).

- Private promise suggestions now require newly enriched sent mail with a
  recognized owner address and sent status. Older messages are not rescanned.
  Review existing open promises in Memory & Context; use **Mark done** to
  stop a reminder without deleting its source, or **Forget** to remove it.

- Older memory choices without an ongoing work level remain off.
  Keep the matching encryption keys and use a compatible reader. After a
  restore, reapply later deletions and access restrictions before reconnecting
  services. See [memory recovery](docs/reference/configuration.md#memory-choices-and-recovery).

- Startup adds optional encrypted review settings and an event lookup index.
  Existing installations do not start monitoring work or sending briefs.
  Check your configured time zone: quiet hours for background notes now
  follow the owner's time zone rather than the server's clock.

- Startup adds an indexed readiness flag to saved work. Existing objectives
  stay inactive for background checks. No configuration change is needed.

- Startup adds a private lookup index for reviewed methods and a daily
  counter for optional model summaries. Summaries remain off
  by default. When enabled, up to 24 calls can be attempted per local day,
  independently of scheduled work. No configuration change is required.

- Older extracted claims need owner review before they can guide your profile.
  Review old workspace exports before restoring: a retired profile entry can
  prevent a restore. No database migration or new setting is required.

- Startup adds encrypted storage for ongoing work. No backfill or setup is
  needed. Saving objectives and new reply references are not enabled in this
  release. Existing schedules and approvals remain independent.

- Startup prepares encrypted space for temporary sources without enabling
  collection. Requests waiting for approval may need a fresh review if the
  tool's behavior changed. Existing receipts remain in place.

- Startup adds encrypted owner memory choices. Existing settings still apply;
  no new collection is enabled. Keep the encryption keys and use a compatible
  reader when restoring a backup. Older versions cannot enforce these choices.

- Older chat history remains available for owner inspection, but Aether no
  longer uses it automatically when the original private chat cannot be
  verified. Restate any context you need after upgrading or changing bot
  credentials. Review undelivered requests in the panel rather than relying
  on an old reply being forwarded to a new account.

- Aether creates encrypted storage for WhatsApp sessions and private approval
  prompts on startup. The automatic database upgrade also preserves queued
  WhatsApp messages across restarts. Saved attachments stay linked to their conversations.
  Standard builds include the WhatsApp bridge and may download Go and
  dependencies during installation. Rebuild older installations to get it.
  No new environment variables are required.

### Added

- Interactive Render deployments now offer a rotating WhatsApp QR code in the
  terminal. Confirm the account there or skip and link later in the panel.
  Existing links are detected automatically. Setup installs `segno` with pip
  to draw the code locally without sending it to another service.

- Conversation memory now keeps source-linked recaps, relationship notes,
  decisions and corrections beyond the recent window. Local word vectors
  help find earlier discussions. Aether can read the underlying exchanges
  and explain which kinds of context contributed to a reply.
- With handoffs permitted, **Tasks → Ongoing work → Start from a discussion**
  opens editable excerpts from connected private chats. Only confirmed work
  can be shared through a separate handoff. With work review active, a later
  change can appear in the queue without disclosing the new message.

- Owner chats can recover earlier discussions outside the live window. Aether
  can keep a displayed shortlist, exclusions, decisions, corrections and open
  questions with the exchange that introduced them.

- Saved objectives, versioned drafts, reviewed methods, temporary handoffs and
  separately approved draft checks are available through the owner controls.
  WhatsApp work follows the verified account link; temporary reviews expire
  on reconnect.

- Search files from allowed WhatsApp chats and explicitly listed Telegram
  and Gmail contacts by sender, message and contents. Ask about the
  file with its caption and replies, or request the saved original in your
  private owner chat. New downloads share the encrypted storage quota and
  analysis uses configured model providers.

- [WhatsApp conversation search](docs/channels/index.md#whatsapp-owner-chat)
  recalls saved owner exchanges by topic or date on the same link. Search
  works with or without embeddings. Delete the encrypted archive separately
  from imported chats in **Manage saved history**.

- File follow-ups in WhatsApp and Telegram can use saved filenames,
  message references and matching text from the same owner chat after restart,
  even with embeddings off. In personal WhatsApp use `/a` as a file caption or
  reply to the file with `/a` and a question. Existing storage limits apply.

- [Conversation search](docs/quickstart.md#finding-a-past-conversation) finds
  past messages and replies by topic, date or time in your private Telegram
  chat. Monday starts a new week without interrupting follow-ups.
  Ordinary turns use a small rolling window rather than an entire session.

- Reply to a message or file in a private Telegram or WhatsApp chat to ask
  about it or say “follow this”. Aether identifies who sent the quote when
  possible. If it can't read the quote, it asks you to resend it. Normal
  approvals still apply. See [quoting a message or file](docs/channels/index.md#quoting-a-message-or-file).

- [Personal introductions](docs/quickstart.md#your-first-conversation) let you
  tell Aether what to call you, what you need help with and how you prefer
  replies. Start with a task, skip questions, pause, stop or resume with
  `/setup`. Aether keeps your progress across restarts without reminders.

- Connected web searches run without a daily Aether limit. Ongoing public
  research can refine topics with public terms. Weekly findings are searchable
  separately from trusted personal facts.
- Direct owner requests can create Gmail drafts and private primary calendar
  events without guests, set ongoing responsibilities, manage objectives
  and working methods, revise drafts with five previous versions, promote
  daily notes, complete setup, generate or reopen images and return stored
  files to the requesting chat. Sending to others, invitations and deleting
  drafts still require review by default.
- An optional per-server `trusted_reads` list of exact tool revisions lets
  verified read-only actions run in owner chat. Changed definitions need review.

- In **Tasks**, save ongoing responsibilities to have Aether check permitted
  Google apps and optional approved public searches, compare changing sources
  and deliver a draft or report with excerpts in private chats. Ask there to
  retrieve, revise, delete or use the shared draft. Review and delivery use
  existing authorization controls; feedback alone never sends anything.

- Ask for a morning brief and review open promises in **Memory & Context**.
  Waiting-reply checks run with background work; see
  [background work](docs/reference/configuration.md#proactive). Direct text
  requests now use an additional reasoning-model call to select relevant
  context and restrict tools for the turn, adding latency and token use.

- Review possible changes to undated promises in **Memory & Context**.
  A matching later sent message can pause an optional suggestion. Choose
  **Still open** to reject the match. Dated reminders are unchanged.

- **Mark done** in Memory & Context closes an open promise locally. It
  does not send a reply, change the original message or finish linked work.

- Prepared private work review in Tasks, with optional daily briefs and
  notices for blocked or time-sensitive draft checks. Owner controls include
  snoozing, dismissal, muting by category and stopping review. This remains
  disabled. Requested alerts and reminders keep their own controls.

- Prepared owner-reviewed draft checks in Tasks. In offline trials the worker
  checks one draft version against text and length requirements, saves progress
  across restarts, and stops for review or at the agreed limits. This remains
  disabled. It cannot send messages, run external tools or accept the work.

- Prepared private, time-limited handoffs from Tasks to a verified owner
  chat. Offline checks cover reviewing an objective and one optional draft,
  asking for suggestions and revoking access without moving chat history.
  This remains disabled; no migration or configuration change is needed.

- Prepared versioned outputs for saved objectives. In offline trials the owner
  can compare drafts, request changes, restore a version and approve a download
  to the current browser. Changing the work requires another review. This stays
  disabled with saved objectives; no new setting or migration is needed.

- Review recent thread summaries and their original items in Memory & Context.
  Refreshing a thread no longer discards earlier source links and repeatedly
  treats the same messages as new. Learning methods from saved work remains off.

- Review preferences, suggestions and the sources of disputed claims together
  in Memory & Context. Correct a standing entry there or use `/profile Label: value`
  in a verified owner chat. Changing the profile stops pending replies that may
  use the old value. One-off requests do not replace standing preferences.

- In Memory & Context, choose private text chat before sending a Telegram
  message, pause optional context, and preview what forgetting
  affects. A change stops old retries and clears temporary context. Forgetting
  an event also removes its summaries and blocks reimport of that item.

- Connect WhatsApp beside Telegram in Apps & Permissions. Scan the QR code
  and confirm your account. Only a separate number needs a verification message.
  For a personal account, review chat access in Contacts and start requests
  in Message yourself on your phone or a linked device with `/a` followed by
  a space. You can switch devices for follow-ups and approval replies.
  Send `/a /status` to check that Aether replies. Search for people and
  joined groups together by name in Contacts, even when WhatsApp hides a
  phone number. Refresh contacts if groups appear first.
  Ask about saved WhatsApp messages by name or number and reply directly
  to a recent Aether answer to continue the conversation.
- Ask Aether to send a WhatsApp message or file to an eligible contact or
  group. Review the recipient and content when Aether asks for approval.
  Your requests skip the initial wait used for proactive replies. Routine
  send confirmations stay out of your WhatsApp chat.
- In Apps & Permissions, you can delete saved WhatsApp history for one chat
  after disconnecting. Disconnecting alone keeps saved history encrypted.
  The panel distinguishes queued, canceled, expired, refused and unconfirmed
  WhatsApp messages from confirmed delivery.

### Changed

- Local and Render setup can prepare WhatsApp alone or alongside Telegram.
  Choose a personal account or a separate number, then scan the QR code in
  Apps & Permissions after startup. No WhatsApp token is needed.

- WhatsApp and Telegram now follow recent subjects before searching
  other apps. You can correct a detail, switch topics and return to an earlier
  discussion. Follow-ups can refer to items in a delivered list, keep exclusions
  and supply the missing reference after a clarification. This does not change
  saved profile entries or grant permission to act.

- The panel opens on **Live Activity** instead of **Home**. Manage ongoing
  responsibilities in **Tasks** and mark promises done in **Memory & Context**.
  The **Saved priorities** card has been removed.

### Fixed

- A successful alert delivery to WhatsApp now counts even without Telegram.
- New Telegram attachments can be reopened by source message
  beyond the recent file window, including multiple files from one message.
- A weak reference in a new request is less likely to carry over a previous
  attachment if topic selection times out. An unread saved quote can receive
  one authorized original check before Aether answers.

- A failed original-file check no longer looks successful in Decision Traces
  or implies eviction. Local detail checks use the selected owner upload and
  do not offer a second inspection after an automatic check.

- WhatsApp caption edits keep saved attachments and pending downloads. Edits
  in other chats no longer erase the owner's live discussion. Requoting a
  text-only upload can restore its original after space is freed. Forgetting
  an upload also removes linked reminders and releases unused originals.

- File follow-ups use the meaning of the question rather than fixed phrases.
  For a closer look or spoken evidence, Aether can check the selected original
  before answering rather than relying on a summary or an older caption.
  For these questions Aether can inspect only the selected files, not search
  other chats or recordings. It is asked not to assume ownership or an
  occasion just because someone shared a video.
- Gemini retries a temporary service outage once and accepts extra spaces
  around action names without changing message text.

- Search checks the subject and requested file, page, date or mail source
  before ranking. Unrelated urgent events and daily digests no longer qualify
  just because they are recent. The scoring model can reject every result.
- Newly indexed owner media keep the filename and original caption instead of
  treating a question about a quoted file as the file's caption. Vector search
  uses extracted text, descriptions and transcripts, not raw pixels or sound.

- Media follow-ups can reopen originals for visual, spoken or document details
  without substituting unrelated app results. Audio checks can use the media
  sandbox budget. WhatsApp can find and return owner uploads after reconnect.
- Summary generation can start after being enabled on a running instance.
  Search reranking now reaches the configured scoring model and survives final
  selection, with a fallback for unavailable or invalid rankings.

- Short follow-ups about a shared image or video now use its actual file type
  and available analysis instead of picking an unrelated email about a video
  interview. If the selected file is missing, Aether can ask for it again.

- WhatsApp replies can read quoted video notes and media up to 20 MiB,
  reuse recent self-chat references, and distinguish a thumbnail or caption
  from the complete file when the original is unavailable.

- WhatsApp gives topic words more weight than phrases like “any discussion”
  when selecting earlier exchanges and distinguishes missing context from
  evidence that a conversation never happened.

- WhatsApp and Telegram keep the selected file across consecutive follow-ups, including
  short questions about the latest rows in a table. File lookup covers matches
  in different sections, and answer verification no longer drops supported
  numbers just because the evidence came from a file instead of app history.

- Replies, notifications and panel text now use plain words for internal
  source references and avoid leaving empty citation brackets behind.

- Forgetting a message with a verified exchange link now removes its linked
  reply from the transcript too, so it cannot repeat the forgotten message.

- WhatsApp and Telegram can use the current conversation to find
  related activity across connected apps without naming each app. Aether keeps
  the source of each match and distinguishes previous activity from a live
  check. Keyword and relationship matching work without Gemini embeddings.
- WhatsApp now keeps recent questions with their quoted text and answers.
  Direct replies follow the selected exchange, and naming an earlier topic can
  bring it back into the conversation. Aether separates relevant app activity
  from the conversation and no longer mixes saved WhatsApp messages into a
  general memory search just because the request came from WhatsApp.

- Background feed messages now get the same relevance check across chats,
  including explicit sends and questions. Aether removes internal source tags,
  keeps “no message needed” notes private and suppresses recent repeats per
  destination, even without saved chat history. Requested alerts and reminders
  keep their own delivery rules.

- Decision Traces now show WhatsApp requests, tool calls, rulings and replies
  like other chat channels. Turns that read saved WhatsApp history still keep
  recalled messages and the derived reply out of the trace, and turns
  interrupted by an access change stay redacted.

- When a tool loop stalls, Aether asks for a plain reply without executing
  additional proposals. Tool discovery now distinguishes searches from exact
  names, and the reasoning panel explains invalid inputs across apps separately
  from permission denials.

- WhatsApp now shows **On** only after live delivery starts. If that stalls,
  Aether retries automatically. The connection card explains why a
  request was skipped when WhatsApp provides enough information. After an
  abrupt shutdown, new sessions hold the connection for at most three minutes
  instead of twenty. Aether renews that hold once a minute while running.
- WhatsApp reconnects when the network connection closes or repeatedly stops
  responding, even if the account still appears signed in. Aether saves pending
  session updates before retrying and checks fresh messages received during
  reconnection against the restored chat permissions.
- WhatsApp now waits at most 30 seconds between reconnect attempts. After a
  successful connection check, the next interruption starts with a one-second
  retry delay instead of inheriting delays from earlier outages.
- WhatsApp no longer misses the end of offline sync when opening a chat
  stream. The bridge buffers larger message bursts and waits briefly for
  room before reporting an overflow without acknowledging the message.

- Background preparation now notices a newly connected search key without
  waiting for a chat and no longer rejects an allowed search or page read
  because the request includes a description for the activity log.

- Daily questions now include open promises even when no events were flagged.
  Explicit saved-only requests no longer offer app tools. Answer checks can use
  visible Google document text, message content and meeting descriptions
  without treating tool metadata or filtered mail as evidence. Canonical
  thousands separators no longer cause a verified amount to disappear.

- Queued research and file descriptions now recheck their sources before
  running, including after restart. Removing a topic or replacing, captioning
  or forgetting a document stops the outdated job.

- Incoming mail, drafts and quoted history no longer qualify as your promises
  just because someone wrote in the first person. Private follow-ups recheck
  the open promise and connected source before notifying you. Dated promises
  stay on the reminder schedule instead of generating a second suggestion.

- Commitment reminders now use only the due tasks, without searching unrelated
  records or acting on task descriptions. Aether rechecks them before sending
  and leaves overflow for later instead of dismissing unseen reminders.

- An empty-answer retry can recover a valid reply without executing an
  action or exposing private notes. Placeholder replies remain blocked.
- In offline checks, a follow-up lookup stays within the projects named or
  quoted in the conversation. Empty searches no longer suggest that details
  already supplied are missing.

- Aether no longer keeps asking for a different reply when only an approval
  card or an unresolved action notice can be shown. A delivered message or
  approval card counts as a response even without follow-up text.

- In offline checks, naming a saved project can switch away from the last
  selection. Comparing projects keeps recent corrections with their own
  project and does not select a target for changes. Ongoing work remains off.

- Replies no longer leave empty parentheses around removed source references.
  With ongoing work available and enabled, follow-ups can use recent context
  even without repeating a topic, and calculations can use reported figures
  without treating them as a fresh check. Short answers can retain calculated
  counts when the arithmetic checks out against the conversation. Follow-up
  drafts can retain a reported time without combining unrelated hours and
  minutes. Aether checks AM and PM as part of the time, not as a count,
  and can keep a deadline in the original wording when a conversion is not
  supported. Calculations can continue across lines under the same sources.
  Longer sums and subtractions are checked in full, not just the last two terms.
  A repeated total in a separate closing line no longer has to block
  delivery of the checked calculation. When itemized amounts are only
  reported figures, Aether can show the arithmetic without claiming a live check.

- Asking for a draft with “don’t send it” no longer triggers a question about
  what to send. With ongoing work available and enabled, recent messages
  are read in order so corrections can follow the details they change.

- Repeated background notes can no longer fill the same quiet-hours digest.
  A commitment reminder waiting for quiet hours or a failed send no longer
  competes with a second queue retrying the same message.

- A late failure or repeated delivery confirmation can no longer replace the
  first recorded answer to a message. No new collection is enabled.

- Memory citation checks no longer treat text omitted from the answer context
  as evidence, join separate passages into one quote or accept a number just
  because it appears inside a larger value. Automatic recall of saved objectives
  and temporary sources remains disabled.

- Aether no longer treats the earliest open promise as the subject of an
  unrelated conversation. Ambiguous matches leave the promise unselected.
  Related English words can supply a local search hint, but not a target
  for an action.

- Repeating an allowed lookup during one answer no longer depends on the
  name used to call it. Aether checks access again, refreshes live or
  incomplete results, and checks current policy before asking whether to
  repeat a change. Approving a lookup does not approve a later request.

- Replies, follow-ups, attachments and approval prompts stay in the verified
  owner chat that requested them. If the account changes while Aether works,
  it stops instead of sending the answer to a replacement chat.

- Aether no longer asks whether to repeat an action when it reads the same
  web page or repeats a web search while answering a question.

## [0.2.1] - 2026-12-20

### Upgrade notes

- If you registered a callback URL using a guessed Render hostname, replace
  it with the URL shown in Apps and reconnect the affected apps. Custom
  domains need no changes.

### Fixed

- Apps now shows the sign-in callback URL for the hostname Render assigned,
  including any suffix. Aether corrects older guessed hostnames at startup.
- Disconnecting one Google app keeps the others connected. Their actions,
  polling, and pending approvals stay available. You can reconnect without
  signing in again if the account still has the required permissions.
  Disconnecting the last app revokes the shared sign-in.

## [0.2.0] - 2026-12-19

You can now install and update Aether with one command, manage scheduled work
from chat, and see which actions still need your attention after a restart.

### Upgrade notes

- **Update all workers together.** Stop the old workers, start one upgraded
  instance to run database migrations, then start the remaining workers.
  If you roll back, keep a version that understands pending approvals and
  partially completed actions. An older worker could repeat a send.
- **Confirm your chat identity.** Enroll your numeric Telegram or Discord user ID
  in setup or under **Settings → Chat surfaces**. Saving an ID restarts Aether.
  Send a private message from that account to start chatting.
- **Review pending work.** Open **Tasks** and renew older approvals. If a send
  is unconfirmed, check `/status` and the destination before trying again.
- **If you rotate encryption keys**, [rebuild lookup tokens](docs/concepts/sealed-storage.md#key-rotation)
  before restarting workers.
- **Check your web access rules.** Aether can now send searches to Tavily and
  read public pages without asking first. Set an approval or deny rule to
  restrict either action. Private addresses remain blocked.

### Added

- [Install or update](README.md#installupdate) the latest stable release on
  Linux, macOS, or Windows. Run `aether` to start a local installation. Both
  installers also support `--dev` for contributor setup.
- List and cancel alerts, reminders, and scheduled actions in chat or on the
  **Alerts** page. Cancellation preserves the record and cannot undo work
  already in progress.
- Ask for the local time or use relative dates such as “tomorrow”. Set
  `memory.default_timezone` to change the default from `Asia/Kolkata`.
- Review suggested preferences and personal details with `/profile` before
  Aether uses them.
- Decision traces distinguish actions awaiting approval, partially completed
  actions, and outcomes Aether could not confirm.
- Aether can read long documents and lists a page at a time within a request.

### Changed

- Use the panel to change settings, pause background work, or resume it. Chat
  still supports settings lookups and guided app connections. Send messages
  and attachments through a connected chat app.
- New reminders and scheduled actions require a date, time, and UTC offset.
  After a restart, you can review missed reminders and decide whether to run
  each missed action once.
- Older scheduled actions without verified permission require approval when
  due. Older alert actions require approval for each match.
- Aether offers only actions currently available to the conversation.
  `tools.max_loaded` controls how many additional tools it can load per turn
  and defaults to eight.
- Gemini chat uses the stable v1 API. Supported Anthropic and OpenAI models
  enforce stricter tool inputs. Aether checks arguments locally for every model.
- Telegram on Render uses an authenticated webhook. New approval and feedback
  buttons keep working after a restart.
- Render setup selects the official repository. Rerun the installer to update
  services it manages. On Windows, use `scripts/install.ps1` in place of the
  old batch scripts.

### Fixed

- Reminders can share a time and arrive independently of background scans
  without creating duplicate follow-ups.
- Aether waits for action results before replying and rejects incomplete or
  malformed requests before they run.
- Repeated proposals for the same action share one approval and one send
  attempt across workers. Aether can recover a pending audit entry after an
  interruption without repeating the action.
- Database upgrades preserve routine labels when converting routines to alerts.
- Uptime monitors can send `HEAD` requests to `/healthz` and `/health`.

### Security

- Approvals cover the connected account, destination, and full message.
  Aether rechecks Gmail drafts before sending and stops if it detects an edit.
  Calendar changes and Google Docs appends require the reviewed version.
- Custom MCP actions require approval for each model request, including reads.
  Screen captures and changes to trusted workspace files require review unless
  a rule covers the exact action.
- Request files from the owner chat that should receive them and approve each
  upload. Allowlisted contacts can contribute text without gaining owner access.
- Decision traces keep internal notes, provider reasoning, and raw tool results
  private. Replies without a recorded chat receipt stay hidden.

## [0.1.0] - 2026-11-21

First tagged release. Aether is a self-hosted personal agent that checks every
tool call against a policy you wrote, parks anything that changes the world for
one tap, and records the decision in a hash-chained audit log.

### Added

**Trust and control**

- Deterministic authorization: first-match regex rules over tool names and call
  parameters, evaluated in code with no model in the path. Unknown tools fail
  safe and park for approval.
- One-tap approvals on Telegram and Discord with the exact call, plus the same
  pending request and audit record in the web panel. Approvals expire after 24
  hours by default.
- Hash-chained audit log: every record commits to the one before it with
  SHA-256, and `/verify` re-walks the chain and reports the first break.
  Parameter values are never stored, only their digests.
- Contact allowlists, cross-app and per-app for Gmail, Telegram and Discord,
  with non-allowlisted senders dropped at ingestion.
- Changes to contacts, authorization, messaging and MCP always park for
  approval.
- Storage guard: a plaintext allowlist for every column, checked at boot and in
  CI, plus a manifest per native tool declaring its risk, decision and
  provenance before the tool may boot.
- Typed tool outcomes recorded in traces, so each call's status is part of the
  decision record.

**Memory and understanding**

- Deduplicated event memory with cross-platform entity resolution.
- Sealed storage at rest with AAD binding per table, column and row, and key
  rotation that keeps old rows readable.
- Salience scoring on its own model slot, and semantic recall with a
  configurable embedding model.
- A resident vector matrix behind recall: ranking happens in memory, and only
  the cited text and metadata are read by id.
- A Markdown workspace whose inferred profile entries wait for confirmation.
- Attachments (images, PDFs, documents, audio and video frames) become
  encrypted events, with summaries and facts built on top.
- Explicit controls to inspect, search and forget memory.

**Reach**

- Native Gmail, Calendar, Drive, Docs, GitHub and LinkedIn tools, with OAuth,
  scope auditing, and a reauth path when a grant is missing a scope.
- Anthropic, OpenAI, Gemini, Groq, NVIDIA NIM and local Ollama models, with
  prompt cache breakpoints and token-usage accounting where the provider
  supports them.
- At-least-once provider polling with persisted cursors and a Gmail reconcile
  sweep for missed messages.
- Any stdio or HTTP MCP server, including scheduled poll tools.
- Telegram and Discord chat surfaces that carry approvals, a React web panel,
  and WebSocket chat.
- A Wayland screen-vision companion that captures the screen on request.
- Background follow-ups, research and media jobs in a workbench that runs on
  Modal, Vercel, GitHub Actions, or a local fake.
- Image generation, a fixed video-editing operation set (trim, concat, speed,
  mute, extract audio, resize, convert), and voice transcription.
- Alerts and reminders from natural language, with immediate or digest
  delivery, a daily cap, retries and optional model phrasing.

**Operations and setup**

- One asyncio process and Postgres. Forward-only migrations from `001` to `027`
  apply at boot.
- Idle discipline: an idle tick reads nothing, non-urgent work runs in one
  background burst every 15 minutes, provider and scheduler state live in
  memory, and the panel pulls its lists with ETags instead of polling.
- An optional-work budget: the vector backfill pauses when the day's query or
  response allowance is spent, and interactive work never consults it.
- A database outage circuit: after three connection failures the breaker opens,
  calls fail immediately, one notice is sent when it opens and one when it
  closes, incoming messages stay queued, and actions fail closed.
- Three ways to configure: `config.yaml`, the Settings panel, and `/config` in
  chat, with chat changes persisted and resettable to the YAML baseline.
- A setup wizard with an answers file, a deploy engine, a Render blueprint and
  Neon support.
- A model per role: reasoning, salience, embeddings, images, audio and video.

### Changed

- The package version is derived from the git tag through `hatch-vcs`, with a
  `0.0.0` fallback for source trees without `.git`. `pip show aether-agent`
  reports the release that was installed.

### Fixed

- Quiet-hours notes survive a restart in `held_notes` and ship as one batch when
  the window ends; rows are released only after the send.
- A reminder turn that fails no longer consumes the lead. Settlement happens
  after the turn and retries up to three times before giving up.
- Groq sends no token cap, so its per-minute admission works as intended.

[Unreleased]: https://github.com/Vedant-Git-dev/Aether/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/Vedant-Git-dev/Aether/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Vedant-Git-dev/Aether/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Vedant-Git-dev/Aether/releases/tag/v0.1.0
