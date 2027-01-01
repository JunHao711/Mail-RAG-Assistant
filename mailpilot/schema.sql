CREATE TABLE IF NOT EXISTS emails (
    gmail_id          text PRIMARY KEY,
    thread_id         text NOT NULL,
    sender            text NOT NULL,
    recipients        text NOT NULL,
    subject           text NOT NULL,
    date              timestamptz NOT NULL,
    body_text         text NOT NULL,
    labels            text[] NOT NULL,
    is_read           boolean NOT NULL,
    is_sent           boolean NOT NULL,
    is_sensitive      boolean NOT NULL,
    auto_submitted    text,
    precedence        text,
    in_reply_to       text,
    references_header text,
    list_unsubscribe  text
);

-- 只有一行。last_sync_at 是 NULL 代表首次同步还没完成。
CREATE TABLE IF NOT EXISTS sync_state (
    id              boolean PRIMARY KEY DEFAULT true CHECK (id),
    sync_start_date timestamptz NOT NULL,
    last_history_id text NOT NULL,
    last_sync_at    timestamptz
);

-- 只记 ID、错误类型和次数，不记内容。
CREATE TABLE IF NOT EXISTS sync_failures (
    gmail_id       text PRIMARY KEY,
    error_type     text NOT NULL,
    attempts       integer NOT NULL DEFAULT 1,
    last_failed_at timestamptz NOT NULL DEFAULT now()
);

-- v2：清理后的正文。NULL 代表还没清理；改了清理规则就全部设回 NULL。
ALTER TABLE emails ADD COLUMN IF NOT EXISTS body_clean text;

-- 附在 reply 下面、inbox 其他信里没有的旧对话，只给搜索用，不影响 label。NULL 代表还没看过。
ALTER TABLE emails ADD COLUMN IF NOT EXISTS body_quoted text;

-- v2：使用者手动标的答案。gmail_id 是标记时看到的那封信。
CREATE TABLE IF NOT EXISTS labeled_threads (
    thread_id  text PRIMARY KEY,
    gmail_id   text NOT NULL,
    split      text NOT NULL CHECK (split IN ('train', 'test')),
    position   integer NOT NULL,
    label      text,
    labeled_at timestamptz
);

-- v2：分类用的向量，信删掉时一起删。改了 body_clean 就清空重算。
-- ponytail: 不搜索，所以用 real[]；v3 的 chunks 才需要 pgvector
CREATE TABLE IF NOT EXISTS mail_vectors (
    gmail_id  text PRIMARY KEY REFERENCES emails ON DELETE CASCADE,
    model     text NOT NULL,
    title     real[] NOT NULL,
    full_text real[] NOT NULL
);

-- v2：使用者给常见寄件人选的类别。「混合」代表交给 AI，NULL 代表还没选。
CREATE TABLE IF NOT EXISTS sender_labels (
    address    text PRIMARY KEY,
    position   integer NOT NULL,
    label      text,
    labeled_at timestamptz
);

-- v2：从使用者的更正学到的寄件人（不是使用者亲自选的）。
ALTER TABLE sender_labels ADD COLUMN IF NOT EXISTS learned boolean NOT NULL DEFAULT false;

-- v2：每个 thread 一个类别。confidence 只有 AI 判断时才有。stopped：使用者拿掉了 label，不再自动加。
CREATE TABLE IF NOT EXISTS classifications (
    thread_id       text PRIMARY KEY,
    predicted_label text,
    label           text NOT NULL,
    confidence      real,
    user_corrected  boolean NOT NULL DEFAULT false,
    stopped         boolean NOT NULL DEFAULT false
);

-- v2：label = 系统加的，user = 使用者改的，undo = 系统拿掉的。labels 是动作之后的 AI/ 类别。
CREATE TABLE IF NOT EXISTS action_log (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at       timestamptz NOT NULL DEFAULT now(),
    gmail_id text NOT NULL,
    action   text NOT NULL CHECK (action IN ('label', 'user', 'undo')),
    labels   text[] NOT NULL
);
CREATE INDEX IF NOT EXISTS action_log_mail ON action_log (gmail_id, id DESC);

-- labeling_since：从这时候起收到的才算新信，NULL 代表还没启用。notified_error：已经通知过的错误。
ALTER TABLE sync_state ADD COLUMN IF NOT EXISTS labeling_since timestamptz;
ALTER TABLE sync_state ADD COLUMN IF NOT EXISTS notified_error text;

-- v3：看过的附件。没有附件档案的信也留一行（part_id = ''），下次就不用再查。原始档案不保存。
CREATE TABLE IF NOT EXISTS attachments (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    gmail_id    text NOT NULL REFERENCES emails ON DELETE CASCADE,
    part_id     text NOT NULL,
    filename    text NOT NULL,
    status      text NOT NULL CHECK (status IN ('read', 'skipped')),
    skip_reason text,
    UNIQUE (gmail_id, part_id)
);

-- v3：搜索用的小段。embedding 是 NULL 代表还没算。改了清理或切块规则就清空整张表重建。
-- ponytail: 没有 vector 索引，逐段比对；段数到几十万、搜索变慢时再加 HNSW
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS chunks (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    gmail_id        text NOT NULL REFERENCES emails ON DELETE CASCADE,
    attachment_id   bigint REFERENCES attachments ON DELETE CASCADE,
    position        integer NOT NULL,
    content         text NOT NULL,
    search_text     text NOT NULL,
    embedding       vector(384),
    embedding_model text
);
CREATE INDEX IF NOT EXISTS chunks_mail ON chunks (gmail_id);

-- 恶意信检查（trust.scan）：true = 对 AI 下命令，false = 查过没问题，NULL = 还没查。改了 GUARD 就全部设回 NULL。
ALTER TABLE emails ADD COLUMN IF NOT EXISTS ai_orders boolean;

-- v3：题库。tune = 调参，accept = 验收，absent = 答案不存在。confirmed 是 NULL 代表使用者还没看，false 代表不要。
CREATE TABLE IF NOT EXISTS eval_questions (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    split     text NOT NULL CHECK (split IN ('tune', 'accept', 'absent')),
    gmail_id  text NOT NULL,
    is_pdf    boolean NOT NULL,
    question  text NOT NULL,
    answer    text NOT NULL,
    confirmed boolean
);
-- 使用者判断过的其他信：{gmail_id: 里面有没有答案}
ALTER TABLE eval_questions ADD COLUMN IF NOT EXISTS judged jsonb NOT NULL DEFAULT '{}';
-- exam = 比较 reranking 的新考题。runs：两种做法各自的前 5 封 {"plain": [...], "rerank": [...]}
ALTER TABLE eval_questions ADD COLUMN IF NOT EXISTS runs jsonb;
ALTER TABLE eval_questions DROP CONSTRAINT IF EXISTS eval_questions_split_check;
ALTER TABLE eval_questions ADD CONSTRAINT eval_questions_split_check
    CHECK (split IN ('tune', 'accept', 'absent', 'exam'));
