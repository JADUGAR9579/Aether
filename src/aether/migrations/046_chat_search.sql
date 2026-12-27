-- Calendar windows and exact exchange lookups, without indexing message text.
CREATE INDEX IF NOT EXISTS chat_messages_scope_time
    ON chat_messages (scope_token, created_at DESC, id DESC) WHERE scope_token IS NOT NULL;
CREATE INDEX IF NOT EXISTS chat_messages_scope_exchange
    ON chat_messages (scope_token, exchange_token) WHERE exchange_token IS NOT NULL;
