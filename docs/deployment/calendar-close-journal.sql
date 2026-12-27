-- External controller only. Apply independently to two managed PostgreSQL clusters.
-- The original authority provisions identities, grants and one live lease separately.
CREATE SCHEMA calendar_control;
REVOKE ALL ON SCHEMA calendar_control FROM PUBLIC;
CREATE TABLE calendar_control.lease (
    approval text PRIMARY KEY CHECK (approval ~ '^[0-9a-f]{64}$'),
    guard boolean NOT NULL DEFAULT true CHECK (guard)
);
CREATE UNIQUE INDEX calendar_one_lease ON calendar_control.lease (guard);
CREATE TABLE calendar_control.history (
    position bigint PRIMARY KEY CHECK (position > 0),
    day date NOT NULL,
    step smallint NOT NULL CHECK (step BETWEEN 0 AND 5),
    approval text NOT NULL CHECK (approval ~ '^[0-9a-f]{64}$'),
    observed timestamptz NOT NULL,
    request_id uuid UNIQUE,
    intent text UNIQUE CHECK (intent ~ '^[0-9a-f]{64}$'),
    writer_pid integer CHECK (writer_pid > 0),
    payload text NOT NULL,
    UNIQUE (day, step),
    CHECK ((request_id IS NOT NULL) = (step IN (0, 2))),
    CHECK ((intent IS NOT NULL) = (step IN (0, 2))),
    CHECK ((writer_pid IS NOT NULL) = (step IN (0, 2)))
);
REVOKE ALL ON ALL TABLES IN SCHEMA calendar_control FROM PUBLIC;
