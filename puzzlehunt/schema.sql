-- schema.sql
CREATE TABLE IF NOT EXISTS players (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    current_level INTEGER NOT NULL DEFAULT 1,
    level_reached_at REAL,              -- server time of last level-up (leaderboard tie-break)
    finish_time REAL,                   -- set when the last level is solved
    last_attempt_at REAL NOT NULL DEFAULT 0,
    hints_used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS levels (
    id INTEGER PRIMARY KEY,
    track_id INTEGER NOT NULL DEFAULT 1,
    title TEXT,
    clue_text TEXT,
    answer_hash TEXT NOT NULL,          -- never the plain answer
    hint_text TEXT,
    template TEXT,
    asset TEXT
);

CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE
);

INSERT OR IGNORE INTO tracks (id, name) VALUES
    (1, 'Level 1'),
    (2, 'Level 2'),
    (3, 'Level 3');

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY,
    player_id INTEGER,
    level_id INTEGER,
    attempt_number INTEGER,
    submitted_at REAL,
    is_correct INTEGER
);

CREATE TABLE IF NOT EXISTS player_questions (
    player_id INTEGER NOT NULL,
    question_order INTEGER NOT NULL,
    level_id INTEGER NOT NULL,
    PRIMARY KEY (player_id, question_order),
    UNIQUE (player_id, level_id)
);

CREATE TABLE IF NOT EXISTS game_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    status TEXT NOT NULL DEFAULT 'lobby',   -- lobby | running | finished
    started_at REAL,
    selected_track INTEGER NOT NULL DEFAULT 1,
    hints_enabled INTEGER NOT NULL DEFAULT 1,
    submissions_enabled INTEGER NOT NULL DEFAULT 1
);

INSERT OR IGNORE INTO game_state (id) VALUES (1);

