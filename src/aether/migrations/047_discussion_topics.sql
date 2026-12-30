-- A scoped, disposable projection. Never keep a topic after losing a source.
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS topic_token bytea;
CREATE INDEX IF NOT EXISTS chat_topic_rows ON chat_messages(scope_token, topic_token, id)
    WHERE topic_token IS NOT NULL;
CREATE TABLE IF NOT EXISTS discussion_topics (
    scope_token bytea NOT NULL,
    topic_token bytea NOT NULL,
    last_id bigint NOT NULL,
    state_enc bytea NOT NULL,
    key_version text NOT NULL,
    PRIMARY KEY (scope_token, topic_token)
);
CREATE INDEX IF NOT EXISTS discussion_topic_order ON discussion_topics(scope_token,last_id DESC);

CREATE OR REPLACE FUNCTION invalidate_discussion_topic() RETURNS trigger AS $$
BEGIN
    IF OLD.topic_token IS NOT NULL THEN
        DELETE FROM discussion_topics WHERE scope_token=OLD.scope_token AND topic_token=OLD.topic_token;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS discussion_source_changed ON chat_messages;
CREATE TRIGGER discussion_source_changed AFTER DELETE OR UPDATE
    ON chat_messages FOR EACH ROW EXECUTE FUNCTION invalidate_discussion_topic();
CREATE INDEX IF NOT EXISTS unindexed_discussion_rows ON chat_messages(scope_token,id)
    WHERE direction='out' AND exchange_token IS NOT NULL AND topic_token IS NULL;

-- A message can carry multiple attachments; this is not a deduplication key.
ALTER TABLE events ADD COLUMN IF NOT EXISTS upload_token bytea;
CREATE INDEX IF NOT EXISTS upload_message_lookup ON events(upload_token)
    WHERE upload_token IS NOT NULL;
