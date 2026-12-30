package main

import (
	"bytes"
	"encoding/json"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

func TestOwnerSelfChat(t *testing.T) {
	b := sampleStream().filter
	jid, _ := types.ParseJID(b.account)
	local := jid
	local.Device = 1
	b.client = &whatsmeow.Client{Store: &store.Device{ID: &local}}
	ctx := &waE2E.ContextInfo{StanzaID: new("prompt"), Participant: &b.account, QuotedMessage: &waE2E.Message{Conversation: new("untrusted")}}
	text := &waE2E.ExtendedTextMessage{Text: new(" Details "), ContextInfo: ctx}
	e := &events.Message{Info: types.MessageInfo{ID: "one", Timestamp: time.Now(), MessageSource: types.MessageSource{IsFromMe: true, Chat: jid, Sender: jid}}, Message: &waE2E.Message{ExtendedTextMessage: text}}
	if b.normalize(e, "live") != nil {
		t.Fatal("missing device evidence")
	}
	e.Info.DeviceSentMeta = &types.DeviceSentMeta{DestinationJID: b.account}
	e.Info.Sender.Device = 2
	if b.normalize(e, "history") != nil {
		t.Fatal("linked device history")
	}
	for id, device := range map[uint16]string{0: "primary", 2: "linked"} {
		e.Info.Sender.Device = id
		msg := b.normalize(e, "live")
		raw, _ := json.Marshal(msg)
		if msg["device"] != device || msg["reply_author"] != b.account || msg["reply_id"] != "prompt" || bytes.Contains(raw, []byte("untrusted")) {
			t.Fatal("wrong quote", device)
		}
	}
	e.Info.Sender.Device = 2
	ctx.StanzaID = new("3EB0012345678901234567")
	text.Text = new("the earlier one")
	if b.normalize(e, "live")["reply_author"] != b.account {
		t.Fatal("lost follow-up")
	}
	ctx.Participant = new("12025550101@s.whatsapp.net")
	if b.normalize(e, "live")["reply_author"] != nil {
		t.Fatal("wrong participant")
	}
	text.ContextInfo = nil
	for _, body := range []string{"Approve", "/aether request", "/ask", " /a test", "note"} {
		text.Text = &body
		if b.normalize(e, "live") != nil {
			t.Fatal("private self note")
		}
	}
	text.Text = new("/a question")
	if b.normalize(e, "live")["device"] != "linked" {
		t.Fatal("command lost")
	}
}

func TestLiveSelfCommand(t *testing.T) {
	s := sampleStream()
	phone, _ := types.ParseJID(s.filter.account)
	lid := types.NewJID("123456789", types.HiddenUserServer)
	local := phone
	local.Device = 1
	s.filter.client = &whatsmeow.Client{Store: &store.Device{ID: &local, LID: lid}}
	e := (&events.Message{
		Info: types.MessageInfo{
			ID: "command", Timestamp: time.Now(),
			MessageSource: types.MessageSource{IsFromMe: true, Chat: lid, Sender: lid, RecipientAlt: phone},
		},
		RawMessage: &waE2E.Message{Conversation: new("/a /status")},
	}).UnwrapRaw()
	s.receive(e)
	s.fresh.Store(true)
	e.Info.Sender.Device = local.Device
	s.receive(e)
	e.Info.Sender.Device = 2
	e.RetryCount = 1
	s.receive(e)
	e.RetryCount = 0
	e.Info.DeviceSentMeta = &types.DeviceSentMeta{DestinationJID: "12025550101@s.whatsapp.net"}
	s.receive(e)
	e.Info.DeviceSentMeta = nil
	e.Info.RecipientAlt = types.NewJID("12025550101", types.DefaultUserServer)
	s.receive(e)
	if len(s.live) != 0 {
		t.Fatal("accepted an unverified command")
	}
	e.Info.RecipientAlt = types.EmptyJID
	for _, jid := range []types.JID{lid, phone} {
		e.Info.Chat, e.Info.Sender = jid, jid
		for id, device := range map[uint16]string{0: "primary", 2: "linked", 4: "linked"} {
			e.Info.Sender.Device = id
			s.receive(e)
			var msg map[string]any
			if len(s.live) != 1 || s.notice != "" || json.Unmarshal(<-s.live, &msg) != nil ||
				msg["chat_type"] != "self" || msg["device"] != device || msg["origin"] != "live" ||
				msg["body"] != "/a /status" || msg["author"] != s.filter.account || msg["chat"] != s.filter.account {
				t.Fatal("lost live command", jid.Server, device)
			}
		}
	}
}

func TestOwnerUpload(t *testing.T) {
	s := sampleStream()
	q := ownerRequest{Operation: "3EB0012345678901234567", Size: maxMedia, Chunk: bytes.Repeat([]byte{3}, 256<<10)}
	for q.Offset < maxMedia {
		if s.stage(q) != nil {
			t.Fatal("bounded chunk refused")
		}
		q.Offset += len(q.Chunk)
	}
	if len(s.upload.file.data) != maxMedia || s.stage(q) == nil {
		t.Fatal("excess bytes")
	}
	q.Size++
	q.Offset = 0
	if s.stage(q) == nil {
		t.Fatal("oversized file")
	}
	b := s.filter
	b.stream = s
	raw := json.RawMessage(`{"kind":"owner_reply","operation":"3EB0012345678901234567","text":"sample","chat":"other"}`)
	h := b.current
	h.ID++
	if b.ownerReply(frame{h, raw}) == nil {
		t.Fatal("recipient override")
	}
	h.Generation++
	if b.ownerReply(frame{h, raw}) == nil {
		t.Fatal("superseded generation")
	}
}

func TestOwnerQuoteScopeAndFiles(t *testing.T) {
	b := sampleStream().filter
	b.mode = "dedicated"
	b.scope.Owner = b.scope.Direct[0]
	jid, _ := types.ParseJID(b.scope.Owner)
	quoted := &waE2E.Message{Conversation: new("write a brief note")}
	ctx := &waE2E.ContextInfo{StanzaID: new("prior"), Participant: &b.scope.Owner, QuotedMessage: quoted}
	request := &waE2E.ExtendedTextMessage{Text: new("follow this"), ContextInfo: ctx}
	e := &events.Message{Info: types.MessageInfo{ID: "request", Timestamp: time.Now(), MessageSource: types.MessageSource{Chat: jid, Sender: jid}}, Message: &waE2E.Message{ExtendedTextMessage: request}}
	live := func() map[string]any { return b.normalize(e, "live") }
	if live()["quote"].(map[string]any)["text"] != "write a brief note" || b.normalize(e, "history")["quote"] != nil {
		t.Fatal("quoted text must only travel with a live request")
	}
	ctx.RemoteJID = new("other@g.us")
	if live()["quote"] != nil || live()["reply_id"] != "prior" {
		t.Fatal("external reply must be unavailable")
	}
	ctx.RemoteJID = nil
	img := &waE2E.ImageMessage{Caption: new("caption"), ViewOnce: new(true)}
	ctx.QuotedMessage = &waE2E.Message{ImageMessage: img}
	if live()["quote"] != nil {
		t.Fatal("view once quote")
	}
	img.ViewOnce = nil
	if live()["quote"].(map[string]any)["missing_file"] != true {
		t.Fatal("missing file was treated as text alone")
	}
	img.DirectPath, img.FileLength = new("/media"), new(uint64(10))
	img.MediaKey, img.FileSHA256, img.FileEncSHA256 = make([]byte, 32), bytes.Repeat([]byte{1}, 32), make([]byte, 32)
	q := live()["quote"].(map[string]any)
	if q["text"] != "caption" || q["file"] == nil {
		t.Fatal("missing caption or file")
	}
	ctx.QuotedMessage = nil
	if live()["reply_id"] != "prior" || live()["quote"] != nil {
		t.Fatal("lost reference to unavailable message")
	}
}

func TestSelfUploadRequiresExplicitLiveCaption(t *testing.T) {
	b := sampleStream().filter
	phone, _ := types.ParseJID(b.account)
	image := &waE2E.ImageMessage{DirectPath: new("/file"), FileLength: new(uint64(12)), MediaKey: make([]byte, 32), FileSHA256: bytes.Repeat([]byte{1}, 32), FileEncSHA256: make([]byte, 32)}
	e := (&events.Message{Info: types.MessageInfo{ID: "upload", Timestamp: time.Now(), MessageSource: types.MessageSource{IsFromMe: true, Chat: phone, Sender: phone}}, RawMessage: &waE2E.Message{ImageMessage: image}}).UnwrapRaw()
	if b.normalize(e, "live") != nil {
		t.Fatal("ordinary self upload")
	}
	image.Caption = new("/a")
	if b.normalize(e, "history") != nil {
		t.Fatal("offline upload")
	}
	msg := b.normalize(e, "live")
	if msg == nil || len(msg["attachments"].([]any)) != 1 || msg["flags"].([]string)[0] != "caption" {
		t.Fatal("missing explicit upload")
	}
	image.ViewOnce = new(true)
	if msg = b.normalize(e, "live"); msg != nil && len(msg["attachments"].([]any)) != 0 {
		t.Fatal("view once file")
	}
}

func TestSelfQuoteFileReference(t *testing.T) {
	s := sampleStream()
	b := s.filter
	jid, _ := types.ParseJID(b.account)
	e := &events.Message{Info: types.MessageInfo{ID: "photo", Timestamp: time.Now(), MessageSource: types.MessageSource{IsFromMe: true, Chat: jid, Sender: jid}}}
	e.Info.DeviceSentMeta = &types.DeviceSentMeta{DestinationJID: b.account}
	key := bytes.Repeat([]byte{1}, 32)
	image := &waE2E.ImageMessage{MediaKey: key, FileSHA256: key, FileEncSHA256: bytes.Repeat([]byte{3}, 32), DirectPath: new("/file"), FileLength: new(uint64(321))}
	e.Message = &waE2E.Message{ImageMessage: image}
	if !s.enqueue(e, "live") || len(s.live) != 0 || len(s.selfFiles) != 1 {
		t.Fatal("exposed ordinary self-chat media or lost reference")
	}
	ctx := &waE2E.ContextInfo{StanzaID: new("photo"), QuotedMessage: &waE2E.Message{ImageMessage: &waE2E.ImageMessage{Caption: new("receipt"), JPEGThumbnail: []byte{255, 216, 255}}}}
	e.Info.ID = "reply"
	e.Message = &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{Text: new("/a price?"), ContextInfo: ctx}}
	m := b.normalize(e, "live")
	q := m["quote"].(map[string]any)
	if q["preview"] == nil || q["missing_file"] != true {
		t.Fatal(q)
	}
	s.linkSelfFile(e, "live", m)
	if q["file"] == nil || q["text"] != "receipt" || q["missing_file"] != nil {
		t.Fatal(q)
	}
	ctx.QuotedMessage.ImageMessage.FileSHA256 = bytes.Repeat([]byte{4}, 32)
	m = b.normalize(e, "live")
	s.linkSelfFile(e, "live", m)
	if m["quote"].(map[string]any)["file"] != nil {
		t.Fatal("conflicting digest")
	}
	ctx.QuotedMessage = &waE2E.Message{ViewOnceMessage: &waE2E.FutureProofMessage{Message: &waE2E.Message{ImageMessage: image}}}
	if b.normalize(e, "live")["quote"] != nil {
		t.Fatal("private media")
	}
	ctx.QuotedMessage = &waE2E.Message{PtvMessage: &waE2E.VideoMessage{MediaKey: key, FileSHA256: key, FileEncSHA256: bytes.Repeat([]byte{3}, 32), DirectPath: new("/clip")}}
	if b.normalize(e, "live")["quote"].(map[string]any)["file"] == nil {
		t.Fatal("quoted video note")
	}
}
