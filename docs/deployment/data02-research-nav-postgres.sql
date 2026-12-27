-- Provision ONCE in an approved, dedicated research database as its isolated
-- object owner, in a single transaction. Never install via Django migrations.
-- No role grants, scope seed, approval issuer, or operational data are included.
CREATE SCHEMA research_nav;
REVOKE ALL ON SCHEMA research_nav FROM PUBLIC;

CREATE TABLE research_nav.scope (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    policy text NOT NULL CHECK (policy ~ '^[0-9a-f]{64}$'),
    pointer_id uuid NOT NULL,
    publication_key text NOT NULL CHECK (
        publication_key = btrim(publication_key) AND length(publication_key) BETWEEN 1 AND 300
        AND lower(publication_key) NOT IN ('current', 'execution')
    ),
    writer name NOT NULL
);

-- Only the independent approval service can issue one bounded command per ID.
-- A failed or ambiguous execution does not erase the approval or permit reuse.
CREATE TABLE research_nav.approval (
    operation_id uuid PRIMARY KEY,
    backend_pid integer NOT NULL,
    payload text NOT NULL,
    digest text NOT NULL UNIQUE CHECK (digest = encode(sha256(convert_to(payload, 'UTF8')), 'hex'))
);
CREATE UNIQUE INDEX one_nav_per_transaction ON research_nav.approval
    (backend_pid, ((payload::jsonb #>> '{entry,lease,transaction_id}')));

CREATE TABLE research_nav.journal (
    seq bigint PRIMARY KEY CHECK (seq > 0),
    operation_id uuid NOT NULL UNIQUE,
    receipt_id text NOT NULL UNIQUE,
    audit_id text NOT NULL UNIQUE,
    previous_hash text NOT NULL,
    payload text NOT NULL,
    digest text NOT NULL UNIQUE CHECK (digest = encode(sha256(convert_to(payload, 'UTF8')), 'hex')),
    UNIQUE (operation_id, audit_id, digest)
);
CREATE TABLE research_nav.audit (
    operation_id uuid PRIMARY KEY,
    audit_id text NOT NULL UNIQUE,
    digest text NOT NULL UNIQUE,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (operation_id,audit_id,digest)
        REFERENCES research_nav.journal (operation_id,audit_id,digest)
);
CREATE TABLE research_nav.outbox (
    audit_id text PRIMARY KEY REFERENCES research_nav.audit (audit_id),
    digest text NOT NULL UNIQUE REFERENCES research_nav.audit (digest)
);

CREATE FUNCTION research_nav.lock_scope() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    s research_nav.scope%ROWTYPE;
BEGIN
    SELECT * INTO STRICT s FROM research_nav.scope WHERE writer = session_user FOR UPDATE;
    -- External writers serialize on this same singleton before appending receipts.
    LOCK TABLE research_nav.journal, research_nav.audit, research_nav.outbox
        IN SHARE ROW EXCLUSIVE MODE;
    PERFORM 1 FROM ONLY public.data_center_canonical_publication_pointer
        WHERE dataset_key = 'fund.nav' AND publication_key = s.publication_key
          AND pointer_id = s.pointer_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'missing isolated NAV pointer'; END IF;
    -- Only the dedicated pool database may bear these locks. Prevent unsealed
    -- inserts and evidence changes without granting the login UPDATE privileges.
    LOCK TABLE public.data_center_canonical_publication, public.data_center_publication_member,
        public.data_center_fund_nav_fact, public.data_center_raw_audit,
        public.data_center_dataset_publication_policy, public.data_center_dataset_contract
        IN SHARE MODE;
    RETURN s.policy;
END;
$$;

CREATE FUNCTION research_nav.apply_change(op uuid, approved_digest text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    s research_nav.scope%ROWTYPE;
    a research_nav.approval%ROWTYPE;
    body jsonb;
    item jsonb;
    lease jsonb;
    command jsonb;
    prior jsonb;
    target jsonb;
    prior_id uuid;
    next_id uuid;
    last_nav jsonb;
    last_activation text;
    restore_activation text;
    next_seq bigint;
    previous text;
    moment timestamptz;
    activated boolean;
BEGIN
    PERFORM research_nav.lock_scope();
    SELECT * INTO STRICT s FROM research_nav.scope WHERE writer = session_user;
    SELECT * INTO STRICT a FROM research_nav.approval
        WHERE operation_id = op AND backend_pid = pg_backend_pid()
          AND digest = approved_digest FOR UPDATE;
    body := a.payload::jsonb;
    item := body->'entry';
    command := item->'request';
    lease := item->'lease';
    prior := command #> '{expected,publication}';
    target := command->'target';
    prior_id := (prior->>'publication_id')::uuid;
    next_id := (target->>'publication_id')::uuid;
    moment := clock_timestamp();
    activated := command->>'action' = 'activate';

    SELECT count(*) + 1, coalesce((SELECT digest FROM research_nav.journal
        ORDER BY seq DESC LIMIT 1),'') INTO next_seq, previous FROM research_nav.journal;
    SELECT payload::jsonb->'entry' INTO last_nav FROM research_nav.journal
        WHERE payload::jsonb->'entry' ? 'request' ORDER BY seq DESC LIMIT 1;
    last_activation := coalesce(last_nav->>'activation_id','');
    IF (body->>'schema' = 'research-ledger.v1' AND body->>'policy' = s.policy
        AND (body->>'sequence')::bigint = next_seq AND body->>'previous' = previous
        AND command->>'operation_id' = op::text AND lease->>'operation_id' = op::text
        AND item #>> '{meter,operation_id}' = op::text
        AND lease->>'action' = command->>'action' AND lease->>'role' = session_user
        AND lease->>'transaction_id' = pg_current_xact_id()::text
        AND (lease->>'account_generation')::bigint =
            (SELECT generation FROM public.account_authority_generation WHERE singleton = 1)
        AND (lease->>'acquired_at')::timestamptz <= (item->>'at')::timestamptz
        AND (item->>'at')::timestamptz <= moment AND moment < (lease->>'valid_until')::timestamptz
        AND command #>> '{expected,epoch}' IS NOT DISTINCT FROM last_nav #>> '{request,operation_id}'
        AND coalesce(prior,'null'::jsonb) = coalesce(last_nav #> '{request,target}','null'::jsonb)
        AND next_id IS DISTINCT FROM prior_id) IS NOT TRUE THEN
        RAISE EXCEPTION 'isolated NAV approval or head changed';
    END IF;

    IF activated THEN
        IF (next_id IS NOT NULL AND length(item->>'activation_id') > 0
            AND (moment AT TIME ZONE 'Asia/Shanghai')::date = (target->>'nav_date')::date
            AND NOT EXISTS (SELECT 1 FROM research_nav.journal
                WHERE payload::jsonb #>> '{entry,activation_id}' = item->>'activation_id')) IS NOT TRUE THEN
            RAISE EXCEPTION 'invalid NAV activation';
        END IF;
    ELSIF command->>'action' = 'rollback' THEN
        SELECT payload::jsonb #>> '{entry,activation_id}' INTO restore_activation
            FROM research_nav.journal
            WHERE operation_id = (last_nav #>> '{request,expected,epoch}')::uuid;
        IF (last_nav #>> '{request,action}' = 'activate' AND prior_id IS NOT NULL
            AND target = last_nav #> '{request,expected,publication}'
            AND item->>'activation_id' IS NOT DISTINCT FROM restore_activation) IS NOT TRUE THEN
            RAISE EXCEPTION 'invalid NAV rollback';
        END IF;
    ELSE
        RAISE EXCEPTION 'unknown NAV operation';
    END IF;

    IF prior_id IS NOT NULL THEN
        UPDATE ONLY public.data_center_canonical_publication
            SET state='superseded', superseded_at=moment, updated_at=moment
            WHERE publication_id=prior_id AND state='published'
              AND dataset_key='fund.nav' AND publication_key=s.publication_key
              AND publication_hash=prior->>'publication_hash';
        IF NOT FOUND THEN RAISE EXCEPTION 'previous NAV publication differs'; END IF;
    END IF;
    IF next_id IS NOT NULL THEN
        IF (jsonb_array_length(target->'members') = 10
            AND (SELECT count(*) FROM ONLY public.data_center_publication_member
                    WHERE publication_id=next_id) = 10
            AND (SELECT count(DISTINCT m.fact_pk)
                FROM ONLY public.data_center_publication_member m
                JOIN jsonb_array_elements(target->'members') elem
                    ON m.fact_pk=elem->>'fact_id'
                   AND m.source=elem->>'source'
                   AND m.fact_content_hash=elem->>'fact_content_hash'
                   AND m.raw_payload_hash=elem->>'raw_payload_hash'
                WHERE m.publication_id=next_id AND m.dataset_key='fund.nav'
                  AND m.fact_table='data_center_fund_nav_fact') = 10) IS NOT TRUE THEN
            RAISE EXCEPTION 'invalid NAV group';
        END IF;
        UPDATE ONLY public.data_center_canonical_publication
            SET state='published', updated_at=moment, superseded_at=NULL,
                published_at=CASE WHEN activated THEN moment ELSE published_at END,
                reinstated_at=CASE WHEN activated THEN NULL ELSE moment END
            WHERE publication_id=next_id AND dataset_key='fund.nav'
              AND publication_key=s.publication_key AND member_count=10
              AND NOT must_not_use_for_decision AND members_sealed_at IS NOT NULL
              AND publication_hash=target->>'publication_hash'
              AND ((activated AND state='candidate' AND published_at IS NULL)
                OR (NOT activated AND state='superseded' AND published_at IS NOT NULL));
        IF NOT FOUND THEN RAISE EXCEPTION 'target NAV publication differs'; END IF;
    END IF;
    UPDATE ONLY public.data_center_canonical_publication_pointer
        SET publication_id=next_id, publication_hash=coalesce(target->>'publication_hash',''),
            activation_id=coalesce(item->>'activation_id',''), updated_at=moment
        WHERE pointer_id=s.pointer_id AND dataset_key='fund.nav'
          AND publication_key=s.publication_key AND publication_id IS NOT DISTINCT FROM prior_id
          AND publication_hash=coalesce(prior->>'publication_hash','')
          AND activation_id=last_activation;
    IF NOT FOUND THEN RAISE EXCEPTION 'NAV CAS failed'; END IF;
    INSERT INTO research_nav.journal
        VALUES (next_seq, op, item #>> '{meter,receipt_id}', item->>'audit_id', previous, a.payload, a.digest);
    INSERT INTO research_nav.audit (operation_id,audit_id,digest)
        VALUES (op,item->>'audit_id',a.digest);
    INSERT INTO research_nav.outbox VALUES (item->>'audit_id',a.digest);
    RETURN a.digest;
END;
$$;

-- Recheck actual transaction identity, epoch and time at deferred trigger time.
CREATE FUNCTION research_nav.commit_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    item jsonb := NEW.payload::jsonb->'entry';
    moment timestamptz := clock_timestamp();
BEGIN
    IF item ? 'request' AND (
        item #>> '{lease,transaction_id}' = pg_current_xact_id()::text
        AND (item #>> '{lease,account_generation}')::bigint =
            (SELECT generation FROM public.account_authority_generation WHERE singleton=1)
        AND (item->>'at')::timestamptz <= moment
        AND moment < (item #>> '{lease,valid_until}')::timestamptz
        AND (item #>> '{request,action}' = 'rollback'
             OR (moment AT TIME ZONE 'Asia/Shanghai')::date = (item #>> '{scope,nav_date}')::date)
    ) IS NOT TRUE THEN
        RAISE EXCEPTION 'NAV authority expired';
    END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER nav_commit_guard AFTER INSERT ON research_nav.journal
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_nav.commit_guard();

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA research_nav FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA research_nav FROM PUBLIC;
