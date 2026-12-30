-- DocMind's first set of tables.
--
-- Two ideas run through this file:
--
-- 1. Every row belongs to a user. Links between tables include user_id, so the
--    database itself refuses to attach one user's chunk, passage or answer to
--    another user's document, even if the Python code has a bug.
--
-- 2. Chunks and passages are different things.
--    A chunk is a piece of text we search. Chunks can be thrown away and rebuilt.
--    A passage is a permanent pointer to an exact place in a PDF. Citations use
--    passages, so they still work after the chunks are rebuilt.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE users (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- ── Documents ────────────────────────────────────────────────────────────────

CREATE TABLE documents (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    filename    text NOT NULL CHECK (filename <> ''),
    -- Fingerprint of the whole file, so different files are never mixed up.
    sha256      text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    status      text NOT NULL DEFAULT 'processing'
                CHECK (status IN ('processing', 'ready', 'failed')),
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, user_id),
    UNIQUE (user_id, sha256)
);

-- The PDF itself. Kept apart so listing documents never loads whole files.
CREATE TABLE document_files (
    document_id uuid PRIMARY KEY,
    user_id     uuid NOT NULL,
    data        bytea NOT NULL,
    FOREIGN KEY (document_id, user_id)
        REFERENCES documents (id, user_id) ON DELETE CASCADE
);

CREATE TABLE pages (
    document_id uuid NOT NULL,
    user_id     uuid NOT NULL,
    page_number integer NOT NULL CHECK (page_number >= 1),  -- first page is 1
    width       real NOT NULL CHECK (width > 0),            -- PDF points
    height      real NOT NULL CHECK (height > 0),
    text        text NOT NULL,
    PRIMARY KEY (document_id, page_number),
    UNIQUE (document_id, page_number, user_id),
    FOREIGN KEY (document_id, user_id)
        REFERENCES documents (id, user_id) ON DELETE CASCADE
);

-- Position, used by both chunks and passages:
--   char_start, char_end  where the text sits in pages.text (end not included)
--   rects                 boxes to highlight: [[x0, y0, x1, y1], ...] in PDF
--                         points, measured from the top left of the page

CREATE TABLE chunks (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         uuid NOT NULL,
    document_id     uuid NOT NULL,
    chunk_index     integer NOT NULL CHECK (chunk_index >= 0),
    page_number     integer NOT NULL,
    char_start      integer NOT NULL CHECK (char_start >= 0),
    char_end        integer NOT NULL,
    text            text NOT NULL CHECK (text <> ''),
    rects           jsonb NOT NULL CHECK (jsonb_typeof(rects) = 'array' AND rects <> '[]'),
    -- 1536 numbers is the size OpenAI's text-embedding-3-small returns.
    embedding       vector(1536),
    embedding_model text,
    CHECK (char_end > char_start),
    CHECK ((embedding IS NULL) = (embedding_model IS NULL)),
    UNIQUE (document_id, chunk_index),
    FOREIGN KEY (document_id, page_number, user_id)
        REFERENCES pages (document_id, page_number, user_id) ON DELETE CASCADE
);
CREATE INDEX chunks_user_document ON chunks (user_id, document_id);

CREATE TABLE passages (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL,
    document_id uuid NOT NULL,
    page_number integer NOT NULL,
    char_start  integer NOT NULL CHECK (char_start >= 0),
    char_end    integer NOT NULL,
    text        text NOT NULL CHECK (text <> ''),
    rects       jsonb NOT NULL CHECK (jsonb_typeof(rects) = 'array' AND rects <> '[]'),
    created_at  timestamptz NOT NULL DEFAULT now(),
    CHECK (char_end > char_start),
    UNIQUE (id, user_id),
    UNIQUE (document_id, page_number, char_start, char_end),
    FOREIGN KEY (document_id, page_number, user_id)
        REFERENCES pages (document_id, page_number, user_id) ON DELETE CASCADE
);

-- ── Questions and answers ────────────────────────────────────────────────────

CREATE TABLE questions (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    text        text NOT NULL CHECK (text <> ''),
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, user_id)
);
CREATE INDEX questions_user_created ON questions (user_id, created_at);

-- Which documents a question was asked about. One question can have several.
CREATE TABLE question_documents (
    question_id uuid NOT NULL,
    document_id uuid NOT NULL,
    user_id     uuid NOT NULL,
    PRIMARY KEY (question_id, document_id),
    FOREIGN KEY (question_id, user_id)
        REFERENCES questions (id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (document_id, user_id)
        REFERENCES documents (id, user_id) ON DELETE CASCADE
);
CREATE INDEX question_documents_document ON question_documents (document_id);

CREATE TABLE answers (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          uuid NOT NULL,
    question_id      uuid NOT NULL,
    text             text NOT NULL,
    model            text NOT NULL,
    retrieval_method text NOT NULL
                     CHECK (retrieval_method IN ('tfidf', 'embedding', 'hybrid')),
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, user_id),
    FOREIGN KEY (question_id, user_id)
        REFERENCES questions (id, user_id) ON DELETE CASCADE
);
CREATE INDEX answers_question ON answers (question_id);

-- The [1], [2] markers in an answer, each pointing at an exact passage.
CREATE TABLE citations (
    answer_id   uuid NOT NULL,
    marker      integer NOT NULL CHECK (marker >= 1),
    user_id     uuid NOT NULL,
    passage_id  uuid NOT NULL,
    PRIMARY KEY (answer_id, marker),
    FOREIGN KEY (answer_id, user_id)
        REFERENCES answers (id, user_id) ON DELETE CASCADE,
    FOREIGN KEY (passage_id, user_id)
        REFERENCES passages (id, user_id) ON DELETE CASCADE
);
CREATE INDEX citations_passage ON citations (passage_id);
