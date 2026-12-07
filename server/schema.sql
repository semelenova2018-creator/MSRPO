CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS users (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 username text UNIQUE NOT NULL, password_hash text NOT NULL,
 display_name text NOT NULL, bio text NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sessions (
 token_hash text PRIMARY KEY, user_id bigint NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days'
);
CREATE TABLE IF NOT EXISTS channels (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL, slug text UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 channel_id bigint NOT NULL REFERENCES channels(id), user_id bigint NOT NULL REFERENCES users(id),
 body text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 embedding vector(384), indexed boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS messages_channel_id_idx ON messages(channel_id, id DESC);
CREATE INDEX IF NOT EXISTS messages_pending_index ON messages(id) WHERE NOT indexed;
INSERT INTO channels(name,slug) VALUES ('Общий','general'),('Учёба','study'),('Разработка','development')
ON CONFLICT DO NOTHING;
