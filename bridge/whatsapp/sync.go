package main

import (
	"bytes"
	"compress/zlib"
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"sort"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/proto/waHistorySync"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	"google.golang.org/protobuf/proto"
)

type query struct {
	Kind, Account, Chat, Cursor, Ref string
	ChatType                         string `json:"chat_type"`
	History                          bool
	Offset                           int
}

// Limit queued payloads to 8 MiB even at the 128 KiB message limit.
const liveCapacity = 64

type stream struct {
	mu          sync.Mutex
	held        []*events.Message
	notice      string
	fresh       *atomic.Bool
	receipts    evidence
	client      *whatsmeow.Client
	ctx         context.Context
	cancel      context.CancelFunc
	handler     uint32
	live, pages chan json.RawMessage
	history     chan *waE2E.HistorySyncNotification
	gap         atomic.Bool
	file        *transfer
	upload      *ownerUpload
	filter      *bridge
	selfFiles   []selfFile
}

func (b *bridge) closeStream() {
	if s := b.stream; s != nil {
		s.cancel()
		s.client.RemoveEventHandler(s.handler)
		b.stream = nil
	}
}

// Register once before connecting so switching to the verified filter cannot
// leave a gap or deliver the same event to two different handlers.
func (b *bridge) listenBeforeConnect() {
	b.client.AddEventHandler(b.connectionEvent)
	// Personal permission zero means the first access review is still pending.
	b.early = b.listen(b.mode == "dedicated" || *b.current.Permission > 0)
}

func (b *bridge) listen(holdLive bool) *stream {
	ctx, cancel := context.WithCancel(context.Background())
	s := &stream{
		client: b.client, ctx: ctx, cancel: cancel, fresh: &b.fresh,
		live:    make(chan json.RawMessage, liveCapacity),
		pages:   make(chan json.RawMessage, 1),
		history: make(chan *waE2E.HistorySyncNotification, 1),
	}
	if holdLive {
		s.held = make([]*events.Message, 0, liveCapacity)
	}
	s.handler = b.client.AddEventHandlerWithSuccessStatus(s.receive)
	return s
}

func (b *bridge) openStream() {
	b.closeStream()
	s := b.early
	b.early = nil
	if s == nil {
		s = b.listen(true)
	}
	b.stream = s
	s.mu.Lock()
	s.filter = &bridge{
		client: b.client, session: b.session, scope: b.scope,
		current: b.current, account: b.account, mode: b.mode,
	}
	for _, m := range s.held {
		s.enqueue(m, "live")
	}
	s.held = nil
	s.mu.Unlock()
	go s.importHistory()
}

func (s *stream) receive(event any) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e, ok := event.(*events.UndecryptableMessage); ok {
		if s.filter != nil && s.fresh.Load() && !e.IsUnavailable && s.filter.selfChat(e.Info) {
			s.notice = "unreadable"
		}
		return true
	}
	if r, ok := event.(*events.Receipt); ok {
		if s.filter != nil {
			s.recordReceipt(r)
		}
		return true
	}
	m, ok := event.(*events.Message)
	if !ok || s.ctx.Err() != nil || s.queueHistory(m) {
		return true
	}
	origin := "unknown"
	if s.fresh.Load() && m.SourceWebMsg == nil && m.RetryCount == 0 && m.UnavailableRequestID == "" {
		origin = "live"
	}
	if s.filter == nil {
		// Never promote offline messages to commands when the scope arrives.
		if origin != "live" || s.held == nil {
			return true
		}
		if len(s.held) >= liveCapacity || proto.Size(m.RawMessage) > 128<<10 || proto.Size(m.Message) > 128<<10 {
			s.gap.Store(true)
			return false
		}
		s.held = append(s.held, m)
		return true
	}
	return s.enqueue(m, origin)
}

func (b *bridge) selfChat(i types.MessageInfo) bool {
	if b.mode != "personal" || !i.IsFromMe || i.IsGroup || i.Multicast {
		return false
	}
	chat := i.Chat.ToNonAD()
	return chat.String() == b.account || (!chat.IsEmpty() && b.client != nil && b.client.Store != nil && chat == b.client.Store.GetLID().ToNonAD())
}

func selfCommand(text string) bool {
	fields := strings.Fields(text)
	return len(fields) > 0 && fields[0] == "/a" && strings.HasPrefix(text, "/a")
}

// Report only a fixed reason for a missed self-chat command, never its content.
func (s *stream) enqueue(m *events.Message, origin string) bool {
	msg := s.filter.normalize(m, origin)
	s.linkSelfFile(m, origin, msg)
	if s.filter.selfChat(m.Info) {
		text, _, file, _, _ := messageParts(m.Message)
		if selfCommand(text) {
			switch {
			case origin != "live":
				s.notice = "delayed"
			case file != nil && msg != nil && len(msg["attachments"].([]any)) == 1 && len(msg["flags"].([]string)) == 1:
				s.notice = ""
			case msg == nil || msg["chat_type"] != "self":
				s.notice = "unverified"
			case len(msg["flags"].([]string)) != 0:
				s.notice = "unsupported"
			default:
				s.notice = ""
			}
		}
	}
	if msg == nil {
		return true
	}
	raw, err := json.Marshal(msg)
	if err != nil || len(raw) > 128<<10 {
		s.gap.Store(true)
		return true
	}
	// Synchronous acknowledgments let the parent drain a burst. Never hold
	// the event dispatcher indefinitely if the parent stops polling.
	select {
	case s.live <- raw:
		return true
	case <-s.ctx.Done():
		return false
	case <-time.After(500 * time.Millisecond):
		s.gap.Store(true)
		return false
	}
}

func (s *stream) queueHistory(m *events.Message) bool {
	if n := m.Message.GetProtocolMessage().GetHistorySyncNotification(); n != nil {
		if !m.Info.IsFromMe || m.Info.Sender.Device != 0 || len(n.GetInitialHistBootstrapInlinePayload()) > 2<<20 || n.GetFileLength() > 2<<20 {
			s.gap.Store(true)
			return true
		}
		select {
		case s.history <- n:
		default:
			s.gap.Store(true)
		}
		return true
	}
	return false
}

func (b *bridge) contactAddress(jid types.JID, alternate string) string {
	id := jid.ToNonAD().String()
	if b.mode != "personal" || b.session == nil || !lidJID.MatchString(id) {
		return id
	}
	pn, _ := b.session.GetPNForLID(context.Background(), jid)
	if !pn.IsEmpty() {
		if alternate != "" && alternate != pn.ToNonAD().String() {
			return ""
		}
		alternate = pn.ToNonAD().String()
	}
	if phoneJID.MatchString(alternate) && alternate != b.account {
		if b.allows(b.current, b.account, "direct", id) && !b.allows(b.current, b.account, "direct", alternate) {
			return id
		}
		return alternate
	}
	return id
}

func (b *bridge) matchesDestination(e *events.Message, origin, chat, ownLID string) bool {
	if meta := e.Info.DeviceSentMeta; meta != nil {
		return meta.DestinationJID == chat || chat == b.account && ownLID != "" && meta.DestinationJID == ownLID
	}
	if origin != "live" || b.mode != "personal" || e.Info.IsGroup || chat != b.account || e.RawMessage == nil || e.RawMessage != e.Message {
		return false
	}
	alt := e.Info.RecipientAlt.ToNonAD().String()
	return alt == "" || alt == b.account || alt == ownLID
}

// Other linked devices can issue requests, but never this bridge.
func (b *bridge) otherLinkedDevice(sender types.JID) bool {
	if b.client == nil || b.client.Store == nil || sender.Device == 0 {
		return false
	}
	local := b.client.Store.GetJID().Device
	return local != 0 && sender.Device != local && sender.Device != b.client.Store.GetLID().Device
}

func (b *bridge) normalize(e *events.Message, origin string) map[string]any {
	i, m := e.Info, e.Message
	chat, author := i.Chat.ToNonAD().String(), i.Sender.ToNonAD().String()
	kind, direction, device := "direct", "incoming", "external"
	if i.IsGroup {
		kind = "group"
	}
	ownLID := ""
	if b.client != nil && b.client.Store != nil {
		ownLID = b.client.Store.GetLID().ToNonAD().String()
	}
	if i.IsFromMe {
		direction, device = "outgoing", "unknown"
		if ownLID != "" && chat == ownLID {
			chat = b.account
		}
		if ownLID != "" && author == ownLID {
			author = b.account
		}
		if b.matchesDestination(e, origin, chat, ownLID) {
			switch {
			case i.Sender.Device == 0:
				device = "primary"
			case origin == "live" && b.selfChat(i) && b.otherLinkedDevice(i.Sender):
				device = "linked"
			}
		}
	}
	if !i.IsGroup && chat != ownLID && lidJID.MatchString(chat) {
		if !i.IsFromMe && author != chat {
			return nil
		}
		alt := i.SenderAlt
		if i.IsFromMe {
			alt = i.RecipientAlt
		}
		chat = b.contactAddress(i.Chat, alt.ToNonAD().String())
		if !i.IsFromMe {
			author = chat
		}
	}
	if b.selfChat(i) && (device == "primary" || device == "linked") {
		kind = "self"
	} else if !b.allows(b.current, b.account, kind, chat) {
		return nil
	}
	if m == nil || i.Multicast || i.ID == "" || i.Timestamp.Unix() <= 0 || !phoneJID.MatchString(author) && !lidJID.MatchString(author) || i.IsFromMe != (author == b.account) || kind == "direct" && !i.IsFromMe && author != chat {
		return nil
	}
	flags := []string{}
	var edited int64
	p := m.GetProtocolMessage()
	if p == nil && e.SourceWebMsg != nil {
		p = e.RawMessage.GetProtocolMessage()
	}
	if p != nil {
		key := p.GetKey()
		if key.GetID() == "" || key.GetRemoteJID() != "" && key.GetRemoteJID() != chat && key.GetRemoteJID() != i.Chat.ToNonAD().String() {
			return nil
		}
		i.ID = key.GetID()
		switch p.GetType() {
		case waE2E.ProtocolMessage_REVOKE:
			flags = append(flags, "revoked")
			m = nil
		case waE2E.ProtocolMessage_MESSAGE_EDIT:
			flags = append(flags, "edited")
			edited = p.GetTimestampMS()
			m = p.GetEditedMessage()
		default:
			return nil
		}
	} else if e.IsEdit || i.Edit != "" {
		return nil
	}
	text, ctx, file, name, once := messageParts(m)
	once = once || e.IsViewOnce || e.IsViewOnceV2 || e.IsViewOnceV2Extension
	if ctx.GetQuotedMessage() != nil && ctx.GetStanzaID() == "" {
		return nil
	}
	if ctx.GetIsForwarded() || ctx.GetForwardingScore() > 0 || e.IsBotForwarded {
		flags = append(flags, "forwarded")
	}
	decision := false
	switch strings.ToLower(strings.TrimSpace(text)) {
	case "approve", "deny", "details", "revise", "discard":
		decision = ctx.GetStanzaID() != ""
	}
	if kind == "self" {
		if !selfCommand(text) && !decision && !ownerID.MatchString(ctx.GetStanzaID()) {
			return nil
		}
	}
	if kind == "self" && file != nil && (origin != "live" || !selfCommand(text) || len(flags) != 0 || ctx.GetStanzaID() != "") {
		return nil
	}
	files := []any{}
	if once || e.IsEphemeral || ctx.GetExpiration() != 0 || e.SourceWebMsg.GetEphemeralDuration() != 0 || e.SourceWebMsg.GetEphemeralExpirationTimestamp() != 0 {
		flags = append(flags, "disappearing")
		text = ""
	} else if file != nil {
		flags = append(flags, "caption")
		if desc := describe(b.account, chat, name, file); desc != nil {
			files = append(files, desc)
		} else if text == "" {
			text = "Attachment unavailable"
		}
	} else if text == "" && len(flags) == 0 {
		return nil
	}
	if b.mode == "personal" && b.session != nil && kind == "direct" && !i.IsFromMe && len(flags) == 0 {
		b.session.rememberContact(chat, i.PushName, "", false)
	}
	msg := map[string]any{
		"kind": "message", "account": b.account, "chat_type": kind, "chat": chat,
		"author": author, "device": device, "origin": origin, "direction": direction,
		"message_id": i.ID, "timestamp": i.Timestamp.Unix(), "body": text, "flags": flags,
		"attachments": files, "reply_id": nil, "reply_author": nil, "edited_at": edited,
	}
	if ctx.GetStanzaID() == "" {
		return msg
	}
	msg["reply_id"] = ctx.GetStanzaID()
	sameChat := ctx.GetRemoteJID() == "" || ctx.GetRemoteJID() == chat || ctx.GetRemoteJID() == i.Chat.ToNonAD().String()
	own := ctx.GetParticipant() == b.account || ownLID != "" && ctx.GetParticipant() == ownLID
	quoted := ctx.GetQuotedMessage()
	if !sameChat || quoted == nil {
		return msg
	}
	if own {
		msg["reply_author"] = b.account
	}
	// Only a live, private owner request may bring the quoted content across.
	// Decisions still use the original sealed prompt and its ID, never this copy.
	ownerChat := chat == b.scope.Owner || lidJID.MatchString(chat) && i.SenderAlt.ToNonAD().String() == b.scope.Owner
	private := kind == "self" || b.mode == "dedicated" && kind == "direct" && !i.IsFromMe && ownerChat
	if !private || decision || origin != "live" || len(flags) != 0 {
		return msg
	}
	if !own && kind == "self" && ctx.GetParticipant() == "" {
		// The verified self chat has only one possible participant.
		msg["reply_author"] = b.account
	} else if !own {
		if ctx.GetParticipant() != chat && ctx.GetParticipant() != i.Chat.ToNonAD().String() && ctx.GetParticipant() != b.scope.Owner {
			return msg
		}
		msg["reply_author"] = chat
	}
	wrapped := (&events.Message{RawMessage: quoted}).UnwrapRaw()
	if wrapped.IsEphemeral || wrapped.IsViewOnce || wrapped.IsViewOnceV2 || wrapped.IsViewOnceV2Extension || wrapped.IsEdit {
		return msg
	}
	quoted = wrapped.Message
	body, inner, media, filename, viewOnce := messageParts(quoted)
	if viewOnce || inner.GetExpiration() != 0 || len(body) > 32<<10 {
		return msg
	}
	quote := map[string]any{"text": body}
	if media != nil {
		if desc := describe(b.account, b.scope.Owner, filename, media); desc != nil && media.GetFileLength() <= maxMedia {
			quote["file"] = desc
		} else {
			quote["missing_file"] = true
		}
		thumb := quoted.GetImageMessage().GetJPEGThumbnail()
		if len(thumb) == 0 {
			thumb = quoted.GetVideoMessage().GetJPEGThumbnail()
		}
		if len(thumb) == 0 {
			thumb = quoted.GetPtvMessage().GetJPEGThumbnail()
		}
		if len(thumb) > 0 && len(thumb) <= 32<<10 {
			quote["preview"] = thumb
		}
	}
	if body == "" && media == nil {
		// Structured quotes are context, never commands.
		switch {
		case quoted.GetContactMessage() != nil:
			a := quoted.GetContactMessage()
			body = a.GetDisplayName() + "\n" + a.GetVcard()
		case quoted.GetContactsArrayMessage() != nil:
			for _, a := range quoted.GetContactsArrayMessage().GetContacts() {
				body += a.GetDisplayName() + "\n" + a.GetVcard() + "\n"
				if len(body) > 32<<10 {
					return msg
				}
			}
		case quoted.GetLocationMessage() != nil:
			a := quoted.GetLocationMessage()
			body = fmt.Sprintf("%s %s (%f, %f)", a.GetName(), a.GetAddress(), a.GetDegreesLatitude(), a.GetDegreesLongitude())
		case quoted.GetPollCreationMessage() != nil:
			a := quoted.GetPollCreationMessage()
			body = a.GetName()
			for _, item := range a.GetOptions() {
				body += "\n" + item.GetOptionName()
			}
		case quoted.GetEventMessage() != nil:
			a := quoted.GetEventMessage()
			body = a.GetName() + "\n" + a.GetDescription()
		}
		if len(body) > 32<<10 {
			return msg
		}
		quote["text"] = body
	}
	msg["quote"] = quote
	return msg
}

func messageParts(m *waE2E.Message) (text string, ctx *waE2E.ContextInfo, file attachment, name string, once bool) {
	text = m.GetConversation()
	switch {
	case m.GetExtendedTextMessage() != nil:
		a := m.GetExtendedTextMessage()
		text, ctx, once = a.GetText(), a.GetContextInfo(), a.GetViewOnce()
	case m.GetImageMessage() != nil:
		a := m.GetImageMessage()
		file, text, ctx, once = a, a.GetCaption(), a.GetContextInfo(), a.GetViewOnce()
	case m.GetVideoMessage() != nil || m.GetPtvMessage() != nil:
		a := m.GetVideoMessage()
		if a == nil {
			a = m.GetPtvMessage()
		}
		file, text, ctx, once = a, a.GetCaption(), a.GetContextInfo(), a.GetViewOnce()
	case m.GetAudioMessage() != nil:
		a := m.GetAudioMessage()
		file, ctx, once = a, a.GetContextInfo(), a.GetViewOnce()
	case m.GetStickerMessage() != nil:
		a := m.GetStickerMessage()
		file, ctx = a, a.GetContextInfo()
	case m.GetDocumentMessage() != nil:
		a := m.GetDocumentMessage()
		file, text, ctx, name = a, a.GetCaption(), a.GetContextInfo(), a.GetFileName()
	}
	return
}

type cursor struct {
	ID  string
	At  int64
	Own bool
}

func (s *stream) importHistory() {
	for {
		select {
		case <-s.ctx.Done():
			return
		case n := <-s.history:
			data := n.GetInitialHistBootstrapInlinePayload()
			if len(data) == 0 {
				f := &sink{limit: (2 << 20) + 26}
				ctx, cancel := context.WithTimeout(s.ctx, 45*time.Second)
				ok := validMedia(n) && s.client.DownloadToFile(ctx, n, f) == nil
				cancel()
				if !ok {
					s.gap.Store(true)
					continue
				}
				data = f.data
			}
			if s.decodeHistory(data) != nil {
				s.gap.Store(true)
			}
		}
	}
}
func (s *stream) decodeHistory(data []byte) error {
	r, err := zlib.NewReader(bytes.NewReader(data))
	if err != nil {
		return invalid
	}
	defer r.Close()
	raw, err := io.ReadAll(io.LimitReader(r, (2<<20)+1))
	var history waHistorySync.HistorySync
	if err != nil || len(raw) > 2<<20 || (proto.UnmarshalOptions{RecursionLimit: 32, DiscardUnknown: true}).Unmarshal(raw, &history) != nil {
		return invalid
	}
	phones := map[string]string{}
	if s.filter.mode == "personal" && s.filter.session != nil {
		for _, m := range history.GetPhoneNumberToLidMappings() {
			lid, pn := m.GetLidJID(), m.GetPnJID()
			if !lidJID.MatchString(lid) || !phoneJID.MatchString(pn) || len(phones) >= 2048 {
				continue
			}
			if prior, ok := phones[lid]; ok && prior != pn {
				phones[lid] = "invalid"
			} else {
				phones[lid] = pn
			}
		}
		for _, p := range history.GetPushnames() {
			if jid, err := types.ParseJID(p.GetID()); err == nil {
				s.filter.session.rememberContact(s.filter.contactAddress(jid, phones[p.GetID()]), p.GetPushname(), "", false)
			}
		}
		for _, c := range history.GetInlineContacts() {
			id := c.GetPnJID()
			if !phoneJID.MatchString(id) {
				id = c.GetLidJID()
			}
			s.filter.session.rememberContact(id, c.GetFullName(), c.GetFirstName(), true)
		}
	}
	for _, c := range history.GetConversations() {
		jid, err := types.ParseJID(c.GetID())
		if err != nil || c.GetEphemeralExpiration() != 0 {
			continue
		}
		kind := "direct"
		if jid.Server == types.GroupServer {
			kind = "group"
		}
		pn := c.GetPnJID()
		if mapped := phones[c.GetID()]; mapped != "" {
			if mapped == "invalid" || pn != "" && pn != mapped {
				continue
			}
			pn = mapped
		}
		chat := s.filter.contactAddress(jid, pn)
		if chat != c.GetID() {
			if !phoneJID.MatchString(chat) {
				continue
			}
			jid, _ = types.ParseJID(chat)
		}
		if !s.filter.allows(s.filter.current, s.filter.account, kind, chat) {
			continue
		}
		if kind == "direct" && s.filter.mode == "personal" && s.filter.session != nil {
			s.filter.session.rememberContact(chat, c.GetName(), c.GetDisplayName(), false)
		}
		entries := c.GetMessages()
		sort.SliceStable(entries, func(i, j int) bool {
			return entries[i].GetMessage().GetMessageTimestamp() > entries[j].GetMessage().GetMessageTimestamp()
		})
		var batch []json.RawMessage
		var size int
		var boundary cursor
		flush := func(final bool) error {
			if len(batch) == 0 {
				return nil
			}
			ref, _ := json.Marshal(boundary)
			older := history.GetSyncType() != waHistorySync.HistorySync_ON_DEMAND || len(entries) >= 50
			page, err := json.Marshal(map[string]any{
				"kind": "page", "account": s.filter.account, "chat": chat, "chat_type": kind,
				"messages": batch, "cursor": base64.RawStdEncoding.EncodeToString(ref),
				"more": !final || older, "request": final && older,
			})
			if err != nil || len(page) > maxFrame-256 {
				return invalid
			}
			select {
			case s.pages <- page:
			case <-s.ctx.Done():
				return invalid
			}
			batch = nil
			size = 0
			return nil
		}
		for _, item := range entries {
			w := item.GetMessage()
			if w == nil || w.GetKey().GetRemoteJID() != "" && w.GetKey().GetRemoteJID() != c.GetID() {
				continue
			}
			event, err := s.client.ParseWebMessage(jid, w)
			if err != nil {
				s.gap.Store(true)
				continue
			}
			msg := s.filter.normalize(event, "history")
			if msg == nil {
				continue
			}
			encoded, err := json.Marshal(msg)
			if err != nil || len(encoded) > 128<<10 || len(event.Info.ID) > 256 {
				s.gap.Store(true)
				continue
			}
			if len(batch) >= 16 || size+len(encoded) > 256<<10 {
				if err = flush(false); err != nil {
					return err
				}
			}
			batch = append(batch, encoded)
			size += len(encoded)
			boundary = cursor{event.Info.ID, event.Info.Timestamp.Unix(), event.Info.IsFromMe}
		}
		if err = flush(true); err != nil {
			return err
		}
	}
	return nil
}

func (b *bridge) readChat(f frame) error {
	var q query
	if b.stream == nil || !b.matches(f.header) || f.ID <= b.current.ID || decode(f.Payload, &q) != nil || q.Account != b.account {
		return invalid
	}
	b.current = f.header
	s := b.stream
	switch q.Kind {
	case "poll":
		select {
		case msg := <-s.live:
			return b.write(msg)
		default:
		}
		if b.needsReconnect() {
			return b.status("reconnecting", "temporary")
		}
		if q.History {
			select {
			case page := <-s.pages:
				return b.write(page)
			default:
			}
		}
		s.mu.Lock()
		notice := s.notice
		s.notice = ""
		s.mu.Unlock()
		return b.write(map[string]any{
			"kind": "idle", "live": b.fresh.Load(), "notice": notice,
			"gap": s.gap.Swap(false), "receipts": s.receipts.takeChange(),
		})
	case "fetch":
		return b.fetch(q)
	case "older":
		if !b.allows(f.header, q.Account, q.ChatType, q.Chat) {
			return invalid
		}
		if q.Cursor == "" {
			return b.write(map[string]any{"kind": "idle", "gap": true})
		}
		data, err := base64.RawStdEncoding.DecodeString(q.Cursor)
		var c cursor
		if err != nil || decode(data, &c) != nil || c.At <= 0 || c.ID == "" {
			return invalid
		}
		jid, err := types.ParseJID(q.Chat)
		if err != nil {
			return invalid
		}
		info := &types.MessageInfo{ID: c.ID, Timestamp: time.Unix(c.At, 0), MessageSource: types.MessageSource{Chat: jid, IsFromMe: c.Own}}
		ctx, cancel := context.WithTimeout(s.ctx, 5*time.Second)
		defer cancel()
		_, err = b.client.SendPeerMessage(ctx, b.client.BuildHistorySyncRequest(info, 50))
		return b.write(map[string]any{"kind": "idle", "gap": err != nil})
	}
	return invalid
}

// A reply may contain only a thumbnail. Keep a bounded set of live, verified
// self-chat download references in this stream, never the note or file bytes.
type selfFile struct {
	id  string
	at  time.Time
	ref map[string]any
}

func (s *stream) linkSelfFile(e *events.Message, origin string, msg map[string]any) {
	b := s.filter
	lid := ""
	if b.client != nil && b.client.Store != nil {
		lid = b.client.Store.GetLID().ToNonAD().String()
	}
	sender := e.Info.Sender.ToNonAD().String()
	if origin != "live" || !b.selfChat(e.Info) || e.Info.Sender.IsEmpty() || (sender != b.account && sender != lid) {
		return
	}
	now := time.Now()
	id := e.Info.ID
	if p := e.Message.GetProtocolMessage(); p != nil {
		id = p.GetKey().GetID()
	}
	kept := s.selfFiles[:0]
	for _, f := range s.selfFiles {
		if now.Sub(f.at) < 30*time.Minute && f.id != id {
			kept = append(kept, f)
		}
	}
	clear(s.selfFiles[len(kept):])
	s.selfFiles = kept
	if q, ok := msg["quote"].(map[string]any); ok && q["missing_file"] == true && msg["chat_type"] == "self" && msg["reply_author"] == b.account {
		for _, f := range kept {
			if f.id == msg["reply_id"] {
				_, ctx, _, _, _ := messageParts(e.Message)
				_, _, a, _, _ := messageParts((&events.Message{RawMessage: ctx.GetQuotedMessage()}).UnwrapRaw().Message)
				if a == nil || len(a.GetFileSHA256()) != 0 && fmt.Sprintf("%x", a.GetFileSHA256()) != f.ref["digest"] {
					return
				}
				delete(q, "missing_file")
				q["file"] = f.ref
				return
			}
		}
	}
	_, ctx, file, name, once := messageParts(e.Message)
	if file == nil || e.SourceWebMsg.GetEphemeralDuration() != 0 || e.SourceWebMsg.GetEphemeralExpirationTimestamp() != 0 || once || e.IsViewOnce || e.IsViewOnceV2 || e.IsViewOnceV2Extension || e.IsEphemeral || ctx.GetExpiration() != 0 || e.IsEdit || e.Info.Edit != "" || id == "" || len(id) > 256 || file.GetFileLength() > maxMedia {
		return
	}
	if e.Info.Sender.Device != 0 && !b.otherLinkedDevice(e.Info.Sender) {
		return
	}
	if !b.matchesDestination(e, origin, e.Info.Chat.ToNonAD().String(), lid) {
		return
	}
	if ref := describe(b.account, b.account, name, file); ref != nil {
		if len(kept) == liveCapacity {
			copy(kept, kept[1:])
			kept = kept[:len(kept)-1]
		}
		s.selfFiles = append(kept, selfFile{id, now, ref})
	}
}
