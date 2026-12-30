-- Dedicated research cluster only. Install once, in one transaction after
-- data02-research-nav-postgres.sql and scope provisioning. No grants, role
-- creation, seeds, ordinary migrations, signed approvals or activation here.
DO $$
BEGIN
    IF (SELECT count(*) FROM research_nav.scope
          WHERE singleton AND writer <> session_user) <> 1 THEN
        RAISE EXCEPTION 'missing independently provisioned research book';
    END IF;
END;
$$;

CREATE SCHEMA research_quote;
REVOKE ALL ON SCHEMA research_quote FROM PUBLIC;

CREATE TABLE research_quote.binding (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    policy text NOT NULL CHECK (policy ~ '^[0-9a-f]{64}$'),
    writer name NOT NULL,
    reader name NOT NULL CHECK (reader <> writer)
);

-- Only an independent service can insert an approval. A reservation lives
-- outside this database. One lost response cannot make a grant reusable.
CREATE TABLE research_quote.approval (
    operation_id uuid PRIMARY KEY,
    writer name NOT NULL,
    backend_pid integer NOT NULL,
    xid text NOT NULL,
    payload text NOT NULL,
    digest text NOT NULL UNIQUE CHECK (digest = encode(sha256(convert_to(payload,'UTF8')),'hex')),
    manifest text NOT NULL CHECK (payload::jsonb #>> '{entry,audit_hash}' IS NOT DISTINCT FROM
        encode(sha256(convert_to(manifest,'UTF8')),'hex')),
    approved_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (backend_pid, xid)
);

-- The IDs must come from the actual bulk insert, not the authority or caller.
CREATE TABLE research_quote.staged (
    backend_pid integer NOT NULL,
    xid text NOT NULL,
    ingested_run_id uuid UNIQUE NOT NULL,
    quote_id bigint UNIQUE NOT NULL,
    ordinal integer NOT NULL CHECK (ordinal BETWEEN 1 AND 24),
    PRIMARY KEY (backend_pid,xid,ordinal)
);

CREATE FUNCTION research_quote.lock_scope() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    s research_nav.scope%ROWTYPE;
BEGIN
    SELECT n.* INTO STRICT s FROM research_nav.scope n JOIN research_quote.binding q
        ON q.policy=n.policy AND q.reader<>n.writer AND q.writer<>n.writer
        WHERE q.writer=session_user FOR UPDATE OF n,q;
    LOCK TABLE research_nav.journal,research_nav.audit,research_nav.outbox
        IN SHARE ROW EXCLUSIVE MODE;
    PERFORM 1 FROM ONLY public.data_center_canonical_publication_pointer
        WHERE dataset_key='fund.nav' AND publication_key=s.publication_key
          AND pointer_id=s.pointer_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'missing isolated NAV pointer'; END IF;
    LOCK TABLE public.data_center_quote_snapshot IN SHARE ROW EXCLUSIVE MODE;
    RETURN s.policy;
END;
$$;

CREATE FUNCTION research_quote.pin_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM research_quote.lock_scope();
    IF (SELECT count(*)=24 AND count(DISTINCT asset_code)=24
               AND count(DISTINCT ingested_run_id)=24 FROM new_quotes) IS NOT TRUE THEN
        RAISE EXCEPTION 'invalid quote group';
    END IF;
    INSERT INTO research_quote.staged(backend_pid,xid,ingested_run_id,quote_id,ordinal)
        SELECT pg_backend_pid(),pg_current_xact_id()::text,ingested_run_id,id,
               row_number() OVER (ORDER BY asset_code COLLATE "C")
        FROM new_quotes;
    RETURN NULL;
END;
$$;
CREATE TRIGGER research_quote_pin AFTER INSERT ON public.data_center_quote_snapshot
    REFERENCING NEW TABLE AS new_quotes FOR EACH STATEMENT EXECUTE FUNCTION research_quote.pin_batch();

-- SELECT FOR UPDATE needs a column privilege. Keep the rows append-only.
CREATE FUNCTION research_quote.immutable() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    RAISE EXCEPTION 'immutable dedicated quote evidence';
END;
$$;
CREATE TRIGGER research_quote_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
    ON public.data_center_quote_snapshot FOR EACH STATEMENT EXECUTE FUNCTION research_quote.immutable();

CREATE FUNCTION research_quote.require_settled() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM research_quote.approval a
        JOIN research_nav.journal j ON j.operation_id=a.operation_id AND j.digest=a.digest
        JOIN research_nav.audit t ON t.operation_id=j.operation_id AND t.digest=j.digest
        JOIN research_nav.outbox o ON o.audit_id=t.audit_id AND o.digest=t.digest
        WHERE a.backend_pid=NEW.backend_pid AND a.xid=NEW.xid AND a.writer=session_user
          AND a.payload=j.payload AND a.approved_at<=t.recorded_at
          AND t.recorded_at<=clock_timestamp()
          AND clock_timestamp() < (a.manifest::jsonb->>'valid_until')::timestamptz
          AND (a.manifest::jsonb->>'generation')::bigint =
            (SELECT generation FROM public.account_authority_generation WHERE singleton=1);
    IF NOT FOUND THEN RAISE EXCEPTION 'unsettled or expired research quotes'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER research_quote_commit AFTER INSERT ON research_quote.staged
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_quote.require_settled();

-- The audited repositories use SELECT FOR UPDATE. The quote login can
-- lock an identity column but must not rewrite any identity or event.
CREATE FUNCTION research_quote.protect_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF EXISTS(SELECT FROM research_quote.binding WHERE writer=session_user) THEN
        RAISE EXCEPTION 'immutable quote audit identity';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER research_quote_protect BEFORE UPDATE ON public.audit_system_event
    FOR EACH STATEMENT EXECUTE FUNCTION research_quote.protect_event();
CREATE TRIGGER research_quote_protect BEFORE UPDATE ON public.audit_system_outbox
    FOR EACH STATEMENT EXECUTE FUNCTION research_quote.protect_event();

-- Unmetered direct INSERTs of raw evidence must not survive as independent
-- successful operations. Other approved writers have their own ACL and gate.
CREATE FUNCTION research_quote.require_origin() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    m jsonb;
    found_item boolean;
BEGIN
    IF NOT EXISTS(SELECT FROM research_quote.binding WHERE writer=session_user) THEN
        RETURN NULL;
    END IF;
    SELECT a.manifest::jsonb INTO m FROM research_quote.approval a
      JOIN research_nav.journal j ON j.operation_id=a.operation_id AND j.digest=a.digest
      WHERE a.backend_pid=pg_backend_pid() AND a.xid=pg_current_xact_id()::text AND a.writer=session_user;
    IF m IS NULL THEN RAISE EXCEPTION 'unsettled quote origin'; END IF;
    CASE TG_TABLE_NAME
    WHEN 'data_center_sync_execution_identity' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'rows') AS x
                     WHERE x #>> '{identity,identity_hash}'=NEW.identity_hash
                       AND x #>> '{identity,ingested_run_id}'=NEW.ingested_run_id::text)
        INTO found_item;
    WHEN 'data_center_raw_payload' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'rows') AS x
                     WHERE x->>'payload'=NEW.payload_id::text) INTO found_item;
    WHEN 'data_center_raw_audit' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'rows') AS x
                     WHERE x->>'audit'=NEW.id::text) INTO found_item;
    WHEN 'audit_system_event' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'rows') AS x
                     WHERE x->>'event'=NEW.event_id AND x->>'event_hash'=NEW.content_hash) INTO found_item;
    WHEN 'audit_system_outbox' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'rows') AS x
                     WHERE x->>'outbox'=NEW.outbox_id::text) INTO found_item;
    END CASE;
    IF found_item IS NOT TRUE THEN RAISE EXCEPTION 'unsettled quote origin'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER research_quote_origin AFTER INSERT ON public.data_center_sync_execution_identity
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_quote.require_origin();
CREATE CONSTRAINT TRIGGER research_quote_origin AFTER INSERT ON public.data_center_raw_payload
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_quote.require_origin();
CREATE CONSTRAINT TRIGGER research_quote_origin AFTER INSERT ON public.data_center_raw_audit
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_quote.require_origin();
CREATE CONSTRAINT TRIGGER research_quote_origin AFTER INSERT ON public.audit_system_event
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_quote.require_origin();
CREATE CONSTRAINT TRIGGER research_quote_origin AFTER INSERT ON public.audit_system_outbox
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_quote.require_origin();

CREATE FUNCTION research_quote.apply_quotes(op uuid,approved_digest text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    s research_quote.binding%ROWTYPE;
    a research_quote.approval%ROWTYPE;
    body jsonb;
    entry jsonb;
    evidence jsonb;
    next_seq bigint;
    previous text;
    moment timestamptz;
    matched boolean;
BEGIN
    PERFORM research_quote.lock_scope();
    SELECT * INTO STRICT s FROM research_quote.binding WHERE writer=session_user;
    SELECT * INTO STRICT a FROM research_quote.approval
        WHERE operation_id=op AND digest=approved_digest AND writer=session_user
        AND backend_pid=pg_backend_pid() AND xid=pg_current_xact_id()::text FOR UPDATE;
    PERFORM 1 FROM research_quote.staged
        WHERE backend_pid=a.backend_pid AND xid=a.xid FOR UPDATE;
    body := a.payload::jsonb;
    entry := body->'entry';
    evidence := a.manifest::jsonb;
    SELECT count(*)+1,coalesce((SELECT digest FROM research_nav.journal ORDER BY seq DESC LIMIT 1),'')
        INTO next_seq,previous FROM research_nav.journal;
    moment := clock_timestamp();
    IF (body->>'schema'='research-ledger.v1' AND body->>'policy'=s.policy
        AND (body->>'sequence')::bigint=next_seq AND body->>'previous'=previous
        AND entry->>'operation_id'=op::text AND NOT (entry ? 'request')
        AND (entry->>'day')::date=(moment AT TIME ZONE 'Asia/Shanghai')::date
        AND jsonb_array_length(entry->'charges')=24 AND jsonb_array_length(evidence->'rows')=24
        AND evidence->>'schema'='research-quotes.v2' AND evidence->>'policy'=s.policy
        AND evidence->>'operation'=op::text AND evidence->>'authorization'=entry->>'authorization_hash'
        AND evidence->>'writer'=s.writer::text AND evidence->>'reader'=s.reader::text
        AND (evidence->>'pid')::integer=a.backend_pid AND evidence->>'xid'=a.xid
        AND (evidence->>'generation')::bigint =
            (SELECT generation FROM public.account_authority_generation WHERE singleton=1)
        AND (evidence->>'valid_from')::timestamptz<=a.approved_at
        AND a.approved_at<=moment AND moment<(evidence->>'valid_until')::timestamptz
        AND NOT (evidence ? 'identity')) IS NOT TRUE THEN
        RAISE EXCEPTION 'quote binding, time or head differs';
    END IF;

    IF EXISTS(SELECT FROM research_nav.journal j WHERE j.payload::jsonb #>> '{entry,day}'=entry->>'day'
        AND j.payload::jsonb #> '{entry,charges}' @> '[{"category":"quote"}]'::jsonb) THEN
        RAISE EXCEPTION 'quote allowance already charged';
    END IF;

    SELECT count(*)=24 AND count(DISTINCT q.id)=24 AND count(DISTINCT x.v->>'item')=24
        AND count(DISTINCT q.source_record_id)=24 AND count(DISTINCT e.event_id)=24
        AND count(DISTINCT i.run_id)=24 AND count(DISTINCT i.ingested_run_id)=24
        AND count(DISTINCT i.batch_id)=24 AND count(DISTINCT i.identity_hash)=24
        AND count(DISTINCT q.asset_code)=24 AND count(DISTINCT o.outbox_id)=24
        AND count(DISTINCT p.payload_id)=24 AND count(DISTINCT r.id)=24 INTO matched
    FROM jsonb_array_elements(evidence->'rows') WITH ORDINALITY AS x(v,n)
    JOIN jsonb_array_elements(entry->'charges') WITH ORDINALITY AS f(v,n) ON f.n=x.n
    JOIN research_quote.staged staged
        ON staged.backend_pid=a.backend_pid AND staged.xid=a.xid AND staged.ordinal=x.n
    JOIN ONLY public.data_center_quote_snapshot q ON q.id=staged.quote_id
    JOIN ONLY public.data_center_sync_execution_identity i ON i.ingested_run_id=q.ingested_run_id
    JOIN ONLY public.data_center_raw_payload p ON p.payload_id=(x.v->>'payload')::uuid
    JOIN ONLY public.data_center_raw_audit r ON r.id=(x.v->>'audit')::bigint
    JOIN ONLY public.audit_system_event e ON e.event_id=x.v->>'event'
    JOIN ONLY public.audit_system_outbox o ON o.outbox_id=(x.v->>'outbox')::uuid
    WHERE f.v->>'category'='quote' AND f.v->>'item_hash'=x.v->>'item'
        AND f.v->'period'='null'::jsonb AND f.v->'unit'='null'::jsonb
        AND i.identity_hash=x.v #>> '{identity,identity_hash}'
        AND i.run_id::text=x.v #>> '{identity,run_id}'
        AND i.batch_id::text=x.v #>> '{identity,batch_id}'
        AND i.provider_name=x.v #>> '{identity,provider_name}'
        AND i.dataset_key=x.v #>> '{identity,dataset_key}' AND i.dataset_key='equity.quote.snapshot'
        AND i.ingested_run_id::text=x.v #>> '{identity,ingested_run_id}'
        AND i.ingested_run_id=staged.ingested_run_id
        AND q.asset_code=x.v->>'code' AND q.source=x.v->>'source'
        AND q.current_price=(x.v->>'price')::numeric AND q.snapshot_at=(x.v->>'observed')::timestamptz
        AND q.fetched_at=(x.v->>'fetched')::timestamptz AND q.fetched_at<=a.approved_at
        AND q.revision_number=1 AND q.quality_status='accepted'
        AND q.source_record_id=x.v->>'request' AND q.raw_payload_hash=x.v->>'body'
        AND q.extra->>'source_record_id'=q.source_record_id AND q.extra->>'raw_payload_hash'=q.raw_payload_hash
        AND p.run_id=i.run_id AND p.provider_name=i.provider_name AND p.dataset_key=i.dataset_key
        AND p.fetched_at=q.fetched_at AND p.payload_hash=x.v->>'payload_hash'
        AND p.payload->>'response_body_sha256'=q.raw_payload_hash
        AND p.payload->'original_body_retained'='true'::jsonb
        AND encode(sha256(convert_to(p.payload->>'retained_response_json','UTF8')),'hex')=q.raw_payload_hash
        AND r.run_id=i.run_id AND r.ingested_run_id=q.ingested_run_id
        AND r.status='ok' AND r.row_count=1 AND r.provider_name=i.provider_name
        AND r.extra->>'request_id'=q.source_record_id AND r.content_hash=x.v->>'audit_hash'
        AND r.extra->>'source_type'=q.source
        AND r.response_payload_hash=p.payload_hash AND r.capability='realtime_quote'
        AND e.content_hash=x.v->>'event_hash' AND e.scope_tenant_id=evidence #>> '{actor,tenant_id}'
        AND e.scope_owner_id=evidence #>> '{actor,owner_id}'
        AND e.resource_type='raw_audit' AND e.resource_id=r.id::text
        AND e.resource_version=x.v->>'audit_version' AND e.event_type='data.fetch.completed'
        AND e.occurred_at=q.fetched_at AND e.observed_at=q.snapshot_at AND e.recorded_at=r.fetched_at
        AND e.dataset_key=i.dataset_key AND e.provider_key=i.provider_name
        AND o.event_id=e.event_id AND o.payload_hash=e.content_hash
        AND o.idempotency_key=e.idempotency_key;
    IF matched IS NOT TRUE THEN RAISE EXCEPTION 'quote evidence differs'; END IF;

    INSERT INTO research_nav.journal(seq,operation_id,receipt_id,audit_id,previous_hash,payload,digest)
        VALUES (next_seq,op,entry->>'receipt_id',entry->>'audit_id',previous,a.payload,a.digest);
    INSERT INTO research_nav.audit(operation_id,audit_id,digest) VALUES (op,entry->>'audit_id',a.digest);
    INSERT INTO research_nav.outbox(audit_id,digest) VALUES (entry->>'audit_id',a.digest);
    RETURN a.digest;
END;
$$;

REVOKE ALL ON ALL FUNCTIONS IN SCHEMA research_quote FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA research_quote FROM PUBLIC;
