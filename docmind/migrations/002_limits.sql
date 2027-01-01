-- What each OpenAI call cost, so spending can be capped.
-- A call is written here at its highest possible cost before it's made, then
-- corrected to the real cost afterwards.
CREATE TABLE api_usage (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at    timestamptz NOT NULL DEFAULT now(),
    model         text NOT NULL,
    input_tokens  integer,  -- empty until the call finishes
    output_tokens integer,
    cost_usd      numeric(12, 8) NOT NULL CHECK (cost_usd >= 0)
);
CREATE INDEX api_usage_created ON api_usage (created_at);

-- Recent uploads, questions and wrong passcodes, so they can be limited.
-- Old rows are deleted as new ones arrive.
CREATE TABLE rate_events (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind       text NOT NULL,
    user_id    uuid REFERENCES users (id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX rate_events_lookup ON rate_events (kind, user_id, created_at);
