-- Dedicated research database only. The object owner installs this in one
-- transaction after the journal, scope and quote writer have been provisioned.
-- No normal migration, permissions, login, policy or activation is supplied.
DO $$
BEGIN
    IF (SELECT count(*) FROM research_nav.scope n JOIN research_quote.binding q
        ON n.policy=q.policy AND n.writer<>q.writer
        WHERE n.singleton AND q.singleton AND session_user NOT IN (n.writer,q.writer,q.reader))<>1 THEN
        RAISE EXCEPTION 'missing provisioned research scope and quote binding';
    END IF;
END;
$$;

CREATE SCHEMA research_tables;
REVOKE ALL ON SCHEMA research_tables FROM PUBLIC;
CREATE TABLE research_tables.binding (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    policy text NOT NULL CHECK (policy ~ '^[0-9a-f]{64}$'),
    writer name NOT NULL,
    reader name NOT NULL CHECK (reader<>writer),
    issuer name NOT NULL CHECK (issuer<>reader AND issuer<>writer)
);

CREATE TABLE research_tables.approval (
    operation_id uuid PRIMARY KEY,
    writer name NOT NULL,
    backend_pid integer NOT NULL,
    xid text NOT NULL,
    payload text NOT NULL,
    digest text NOT NULL UNIQUE CHECK (digest=encode(sha256(convert_to(payload,'UTF8')),'hex')),
    manifest text NOT NULL CHECK (payload::jsonb #>> '{entry,audit_hash}' IS NOT DISTINCT FROM
        encode(sha256(convert_to(manifest,'UTF8')),'hex')),
    issuer name NOT NULL,
    approved_at timestamptz NOT NULL,
    UNIQUE (backend_pid,xid)
);
CREATE FUNCTION research_tables.pin_issuer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM research_tables.binding
        WHERE issuer=session_user AND writer=NEW.writer AND NEW.backend_pid<>pg_backend_pid();
    IF NOT FOUND THEN RAISE EXCEPTION 'independent table approval required'; END IF;
    NEW.issuer:=session_user;
    NEW.approved_at:=clock_timestamp();
    RETURN NEW;
END;
$$;
CREATE TRIGGER table_issuer BEFORE INSERT ON research_tables.approval
    FOR EACH ROW EXECUTE FUNCTION research_tables.pin_issuer();

CREATE TABLE research_tables.staged (
    backend_pid integer NOT NULL,
    xid text NOT NULL,
    ingested_run_id uuid UNIQUE NOT NULL,
    slot smallint NOT NULL CHECK (slot IN (0,1,2)),
    row_ids bigint[] NOT NULL CHECK (cardinality(row_ids)=CASE WHEN slot=1 THEN 10 ELSE 14 END),
    PRIMARY KEY (backend_pid,xid,slot)
);

CREATE FUNCTION research_tables.lock_scope() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE s research_nav.scope%ROWTYPE;
BEGIN
    SELECT n.* INTO STRICT s FROM research_nav.scope n
        JOIN research_quote.binding q ON q.policy=n.policy
        JOIN research_tables.binding b ON b.policy=n.policy
        WHERE b.writer=session_user
          AND b.writer NOT IN (q.writer,q.reader,n.writer)
          AND b.reader NOT IN (q.writer,q.reader,n.writer)
          AND b.issuer NOT IN (q.writer,q.reader,n.writer)
        FOR UPDATE OF n,q,b;
    LOCK TABLE research_nav.journal,research_nav.audit,research_nav.outbox
        IN SHARE ROW EXCLUSIVE MODE;
    PERFORM 1 FROM ONLY public.data_center_canonical_publication_pointer
        WHERE dataset_key='fund.nav' AND publication_key=s.publication_key
          AND pointer_id=s.pointer_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'missing original NAV pointer'; END IF;
    LOCK TABLE public.data_center_quote_snapshot IN SHARE MODE;
    LOCK TABLE public.data_center_price_bar,public.data_center_valuation_fact IN SHARE ROW EXCLUSIVE MODE;
    RETURN s.policy;
END;
$$;

CREATE FUNCTION research_tables.pin_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    pos smallint;
BEGIN
    PERFORM research_tables.lock_scope();
    IF TG_TABLE_NAME='data_center_price_bar' THEN
        SELECT CASE count(*) WHEN 14 THEN 0 WHEN 10 THEN 1 END INTO pos FROM new_members;
    ELSE
        pos:=2;
    END IF;
    IF pos IS NULL OR (SELECT count(*) FROM new_members)<>(CASE WHEN pos=1 THEN 10 ELSE 14 END) THEN
        RAISE EXCEPTION 'incomplete original table group';
    END IF;
    INSERT INTO research_tables.staged(backend_pid,xid,ingested_run_id,slot,row_ids)
        SELECT pg_backend_pid(),pg_current_xact_id()::text,ingested_run_id,pos,
               array_agg(id::bigint ORDER BY asset_code COLLATE "C")
        FROM new_members GROUP BY ingested_run_id
        HAVING count(DISTINCT asset_code)=(CASE WHEN pos=1 THEN 10 ELSE 14 END);
    IF NOT FOUND THEN RAISE EXCEPTION 'table run or member ambiguity'; END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER table_pin AFTER INSERT ON public.data_center_price_bar
    REFERENCING NEW TABLE AS new_members FOR EACH STATEMENT EXECUTE FUNCTION research_tables.pin_insert();
CREATE TRIGGER table_pin AFTER INSERT ON public.data_center_valuation_fact
    REFERENCING NEW TABLE AS new_members FOR EACH STATEMENT EXECUTE FUNCTION research_tables.pin_insert();
CREATE TRIGGER table_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON public.data_center_price_bar
    FOR EACH STATEMENT EXECUTE FUNCTION research_quote.immutable();
CREATE TRIGGER table_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON public.data_center_valuation_fact
    FOR EACH STATEMENT EXECUTE FUNCTION research_quote.immutable();

-- The only column update permissions support a SELECT FOR UPDATE in Audit.
CREATE FUNCTION research_tables.protect_events() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF EXISTS(SELECT FROM research_tables.binding WHERE writer=session_user) THEN
        RAISE EXCEPTION 'table writer cannot modify an audit event';
    END IF;
    RETURN NULL;
END;
$$;
CREATE TRIGGER table_protect BEFORE UPDATE ON public.audit_system_event
    FOR EACH STATEMENT EXECUTE FUNCTION research_tables.protect_events();
CREATE TRIGGER table_protect BEFORE UPDATE ON public.audit_system_outbox
    FOR EACH STATEMENT EXECUTE FUNCTION research_tables.protect_events();

CREATE FUNCTION research_tables.require_settled() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    m jsonb;
    exact_match boolean;
BEGIN
    IF NOT EXISTS(SELECT FROM research_tables.binding WHERE writer=session_user) THEN
        IF TG_TABLE_SCHEMA='research_tables' THEN RAISE EXCEPTION 'unbound table writer'; END IF;
        RETURN NULL;
    END IF;
    SELECT a.manifest::jsonb INTO m FROM research_tables.approval a
      JOIN research_nav.journal j ON j.operation_id=a.operation_id AND j.digest=a.digest
      JOIN research_nav.audit t ON t.operation_id=j.operation_id AND t.digest=j.digest
      JOIN research_nav.outbox o ON o.audit_id=t.audit_id AND o.digest=t.digest
      WHERE a.backend_pid=pg_backend_pid() AND a.xid=pg_current_xact_id()::text AND a.writer=session_user
          AND a.payload=j.payload AND a.approved_at<=t.recorded_at AND t.recorded_at<=clock_timestamp()
          AND clock_timestamp()<(a.manifest::jsonb->>'valid_until')::timestamptz
          AND (a.manifest::jsonb->>'generation')::bigint =
              (SELECT generation FROM public.account_authority_generation WHERE singleton=1);
    IF m IS NULL THEN RAISE EXCEPTION 'unsettled or expired research table import'; END IF;
    CASE TG_TABLE_NAME
    WHEN 'staged' THEN
        exact_match:=NEW.backend_pid=pg_backend_pid() AND NEW.xid=pg_current_xact_id()::text
          AND NEW.ingested_run_id::text=m->'originals'->(NEW.slot::integer)#>>'{identity,ingested_run_id}';
    WHEN 'data_center_sync_execution_identity' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'originals') x
            WHERE x#>>'{identity,identity_hash}'=NEW.identity_hash) INTO exact_match;
    WHEN 'data_center_raw_payload' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'originals') x
            WHERE x->>'payload'=NEW.payload_id::text) INTO exact_match;
    WHEN 'data_center_raw_audit' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'originals') x
            WHERE x->>'audit'=NEW.id::text) INTO exact_match;
    WHEN 'audit_system_event' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'originals') x
            WHERE x->>'event'=NEW.event_id AND x->>'event_hash'=NEW.content_hash) INTO exact_match;
    WHEN 'audit_system_outbox' THEN
        SELECT EXISTS(SELECT FROM jsonb_array_elements(m->'originals') x
            WHERE x->>'outbox'=NEW.outbox_id::text AND x->>'event'=NEW.event_id) INTO exact_match;
    END CASE;
    IF exact_match IS NOT TRUE THEN RAISE EXCEPTION 'unbound table evidence'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER table_commit AFTER INSERT ON research_tables.staged
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_tables.require_settled();
CREATE CONSTRAINT TRIGGER table_origin AFTER INSERT ON public.data_center_sync_execution_identity
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_tables.require_settled();
CREATE CONSTRAINT TRIGGER table_origin AFTER INSERT ON public.data_center_raw_payload
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_tables.require_settled();
CREATE CONSTRAINT TRIGGER table_origin AFTER INSERT ON public.data_center_raw_audit
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_tables.require_settled();
CREATE CONSTRAINT TRIGGER table_origin AFTER INSERT ON public.audit_system_event
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_tables.require_settled();
CREATE CONSTRAINT TRIGGER table_origin AFTER INSERT ON public.audit_system_outbox
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_tables.require_settled();

CREATE FUNCTION research_tables.apply_tables(op uuid, approved_digest text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    s research_tables.binding%ROWTYPE;
    a research_tables.approval%ROWTYPE;
    b jsonb;
    m jsonb;
    e jsonb;
    q jsonb;
    next_seq bigint;
    prev text;
    moment timestamptz;
    day date;
    ok boolean;
BEGIN
    PERFORM research_tables.lock_scope();
    SELECT * INTO STRICT s FROM research_tables.binding WHERE writer=session_user;
    SELECT * INTO STRICT a FROM research_tables.approval
        WHERE operation_id=op AND digest=approved_digest AND writer=session_user AND issuer=s.issuer
          AND backend_pid=pg_backend_pid() AND xid=pg_current_xact_id()::text FOR UPDATE;
    b:=a.payload::jsonb;
    m:=a.manifest::jsonb;
    e:=b->'entry';
    SELECT count(*)+1,coalesce((SELECT digest FROM research_nav.journal ORDER BY seq DESC LIMIT 1),'')
        INTO next_seq,prev FROM research_nav.journal;
    moment:=clock_timestamp();
    day:=(moment AT TIME ZONE 'Asia/Shanghai')::date;
    IF (b->>'schema'='research-ledger.v1' AND b->>'policy'=s.policy
        AND (b->>'sequence')::bigint=next_seq AND b->>'previous'=prev
        AND e->>'operation_id'=op::text AND NOT (e ? 'request') AND (e->>'day')::date=day
        AND jsonb_array_length(e->'charges')=38 AND jsonb_array_length(m->'rows')=38
        AND jsonb_array_length(m->'originals')=3
        AND m->>'schema'='research-tables.v1' AND m->>'policy'=s.policy
        AND m->>'operation'=op::text AND m->>'authorization'=e->>'authorization_hash'
        AND m->>'writer'=s.writer::text AND m->>'reader'=s.reader::text AND m->>'issuer'=s.issuer::text
        AND (m->>'pid')::integer=a.backend_pid AND m->>'xid'=a.xid
        AND (m->>'generation')::bigint=(SELECT generation FROM public.account_authority_generation WHERE singleton=1)
        AND (m->>'valid_from')::timestamptz<=a.approved_at
        AND a.approved_at<=moment AND moment<(m->>'valid_until')::timestamptz
        AND (m->>'observed')::timestamptz=(day+time '15:00') AT TIME ZONE 'Asia/Shanghai'
        AND m#>>'{price,value}'='equity.price.bar' AND m#>>'{valuation,value}'='equity.valuation.fact') IS NOT TRUE THEN
        RAISE EXCEPTION 'table authority, time, scope or previous head differs';
    END IF;
    IF EXISTS(SELECT FROM research_nav.journal j
         CROSS JOIN LATERAL jsonb_array_elements(j.payload::jsonb #> '{entry,charges}') x
         WHERE j.payload::jsonb #>> '{entry,day}'=e->>'day' AND x->>'category' IN ('daily_bar','valuation')) THEN
        RAISE EXCEPTION 'daily tables already charged';
    END IF;
    SELECT old.manifest::jsonb INTO STRICT q FROM research_quote.approval old
        JOIN research_nav.journal j ON j.operation_id=old.operation_id AND j.digest=old.digest AND j.payload=old.payload
        WHERE old.operation_id::text=m->>'quote_operation' AND old.digest=m->>'quote_digest'
          AND old.payload::jsonb#>>'{entry,audit_hash}'=m->>'quote_manifest'
          AND old.payload::jsonb#>>'{entry,day}'=e->>'day' AND old.manifest::jsonb->>'policy'=s.policy
          AND old.manifest::jsonb->>'schema'='research-quotes.v2'
          AND old.approved_at<=a.approved_at;

    -- One origin per run, three disjoint fetches. Every economic member
    -- shares that origin with its cohort, never another run's request.
    SELECT count(*)=3 AND count(DISTINCT v->>'request')=3
        AND count(DISTINCT v->>'transport_audit')=3 AND count(DISTINCT v->>'body')=3
        AND count(DISTINCT i.run_id)=3 AND count(DISTINCT p.payload_id)=3
        AND count(DISTINCT r.id)=3 AND count(DISTINCT t.event_id)=3
      INTO ok
    FROM jsonb_array_elements(m->'originals') WITH ORDINALITY x(v,n)
    JOIN research_tables.staged f ON f.slot=x.n-1 AND f.backend_pid=a.backend_pid AND f.xid=a.xid
    JOIN ONLY public.data_center_sync_execution_identity i ON i.ingested_run_id=f.ingested_run_id
    JOIN ONLY public.data_center_raw_payload p ON p.payload_id=(x.v->>'payload')::uuid
    JOIN ONLY public.data_center_raw_audit r ON r.id=(x.v->>'audit')::bigint
    JOIN ONLY public.audit_system_event t ON t.event_id=x.v->>'event'
    JOIN ONLY public.audit_system_outbox o ON o.outbox_id=(x.v->>'outbox')::uuid
    WHERE x.v->>'api'=(ARRAY['daily','fund_daily','daily_basic'])[x.n]
      AND i.dataset_key=CASE WHEN x.n=3 THEN 'equity.valuation.fact' ELSE 'equity.price.bar' END
      AND i.identity_hash=x.v#>>'{identity,identity_hash}' AND i.run_id::text=x.v#>>'{identity,run_id}'
      AND i.ingested_run_id::text=x.v#>>'{identity,ingested_run_id}'
      AND i.batch_id::text=x.v#>>'{identity,batch_id}' AND i.provider_name=x.v#>>'{identity,provider_name}'
      AND i.dataset_key=x.v#>>'{identity,dataset_key}'
      AND p.run_id=i.run_id AND p.provider_name=i.provider_name AND p.dataset_key=i.dataset_key
      AND p.request_params=jsonb_build_object('trade_date',to_char(day,'YYYYMMDD'))
      AND p.payload_hash=x.v->>'payload_hash' AND p.payload->>'api_name'=x.v->>'api'
      AND p.payload->>'response_body_sha256'=x.v->>'body'
      AND p.payload->'original_body_retained'='true'::jsonb
      AND encode(sha256(convert_to(p.payload->>'retained_response_json','UTF8')),'hex')=x.v->>'body'
      AND (m->>'observed')::timestamptz<=(x.v->>'requested')::timestamptz
      AND (x.v->>'requested')::timestamptz<=p.fetched_at
      AND p.fetched_at=(x.v->>'completed')::timestamptz AND p.fetched_at<=(x.v->>'audited')::timestamptz
      AND (x.v->>'audited')::timestamptz<=r.fetched_at AND r.fetched_at<=a.approved_at
      AND r.run_id=i.run_id AND r.ingested_run_id=i.ingested_run_id AND r.status='ok'
      AND r.row_count=cardinality(f.row_ids) AND r.row_count=(x.v->>'count')::integer
      AND r.extra->>'request_id'=x.v->>'request' AND r.extra->>'egress_audit_id'=x.v->>'transport_audit'
      AND r.extra->>'verified_request'=x.v->>'request_digest' AND r.content_hash=x.v->>'audit_hash'
      AND r.provider_name=i.provider_name AND r.response_payload_hash=p.payload_hash
      AND r.capability=x.v->>'capability' AND r.request_params->>'api_name'=x.v->>'api'
      AND r.capability=CASE WHEN x.n=3 THEN 'valuation' ELSE 'historical_price' END
      AND t.content_hash=x.v->>'event_hash' AND t.scope_tenant_id=m#>>'{actor,tenant_id}'
      AND t.scope_owner_id=m#>>'{actor,owner_id}'
      AND t.resource_type='raw_audit' AND t.resource_id=r.id::text AND t.resource_version=x.v->>'audit_version'
      AND t.event_type='data.fetch.completed' AND t.occurred_at=p.fetched_at
      AND t.observed_at=(m->>'observed')::timestamptz AND t.recorded_at=r.fetched_at
      AND t.recorded_at=(x.v->>'recorded')::timestamptz AND t.dataset_key=i.dataset_key
      AND t.provider_key=i.provider_name AND o.event_id=t.event_id AND o.payload_hash=t.content_hash
      AND o.idempotency_key=t.idempotency_key;
    IF ok IS NOT TRUE THEN RAISE EXCEPTION 'physical close evidence differs'; END IF;

    WITH items AS (
        SELECT x.n,x.v,x.v->'values' AS vals,(x.v->>'slot')::integer AS slot,
               m->'originals'->((x.v->>'slot')::integer) AS src,charge.v AS debit,prior.v AS quote
        FROM jsonb_array_elements(m->'rows') WITH ORDINALITY x(v,n)
        JOIN jsonb_array_elements(e->'charges') WITH ORDINALITY charge(v,n) ON charge.n=x.n
        JOIN jsonb_array_elements(q->'rows') prior(v) ON prior.v->>'code'=x.v->>'code'
    )
    SELECT count(*)=38 AND count(DISTINCT x.n)=38 AND count(DISTINCT x.v->>'item')=38
           AND count(DISTINCT bar.id)=24 AND count(DISTINCT val.id)=14
           AND count(DISTINCT qt.asset_code)=24 INTO ok
      FROM items x
      JOIN research_tables.staged f ON f.slot=x.slot AND f.backend_pid=a.backend_pid AND f.xid=a.xid
      JOIN ONLY public.data_center_quote_snapshot qt
        ON qt.asset_code=x.v->>'code' AND qt.source_record_id=x.quote->>'request'
        AND qt.ingested_run_id::text=x.quote#>>'{identity,ingested_run_id}'
      LEFT JOIN ONLY public.data_center_price_bar bar
        ON x.slot IN (0,1) AND bar.id=(x.v->>'pk')::bigint AND bar.id=ANY(f.row_ids)
      LEFT JOIN ONLY public.data_center_valuation_fact val
        ON x.slot=2 AND val.id=(x.v->>'pk')::bigint AND val.id=ANY(f.row_ids)
      WHERE x.debit->>'item_hash'=x.v->>'item' AND x.debit->'period'='null'::jsonb
        AND x.debit->'unit'='null'::jsonb AND qt.current_price=(x.quote->>'price')::numeric
        AND (x.src->>'completed')::timestamptz<=(x.v->>'fetched')::timestamptz
        AND (x.v->>'fetched')::timestamptz<=(x.src->>'recorded')::timestamptz
        AND x.v->>'source_id'=concat('tushare:',x.src->>'api',':',to_char(day,'YYYYMMDD'),':',
                                      qt.asset_code,':',left(x.src->>'body',16))
        AND ((x.n<=24 AND x.debit->>'category'='daily_bar'
          AND bar.asset_code=qt.asset_code AND bar.source='tushare' AND bar.bar_date=day
          AND bar.ingested_run_id=f.ingested_run_id AND bar.source_record_id=x.v->>'source_id'
          AND bar.raw_payload_hash=x.src->>'body' AND bar.fetched_at=(x.v->>'fetched')::timestamptz
          AND bar.contract_version=m#>>'{price,contract_version}' AND bar.schema_version=m#>>'{price,schema_version}'
          AND bar.freq='1d' AND bar.adjustment='none' AND bar.quality_status='accepted' AND bar.revision_number=1
          AND bar.open=(x.vals->>'open')::numeric AND bar.high=(x.vals->>'high')::numeric
          AND bar.low=(x.vals->>'low')::numeric AND bar.close=(x.vals->>'close')::numeric AND bar.close=qt.current_price
          AND bar.volume=(x.vals->>'volume')::numeric AND bar.amount=(x.vals->>'amount')::numeric)
        OR (x.n>24 AND x.debit->>'category'='valuation' AND val.asset_code=qt.asset_code
          AND val.val_date=day AND val.source='tushare' AND val.ingested_run_id=f.ingested_run_id
          AND val.source_record_id=x.v->>'source_id' AND val.raw_payload_hash=x.src->>'body'
          AND val.observed_at=(m->>'observed')::timestamptz AND val.fetched_at=(x.v->>'fetched')::timestamptz
          AND val.available_at=val.fetched_at AND val.fetched_at=(x.src->>'completed')::timestamptz
          AND val.contract_version=m#>>'{valuation,contract_version}' AND val.schema_version=m#>>'{valuation,schema_version}'
          AND val.quality_status='accepted' AND val.revision_number=1 AND val.pe_static IS NULL
          AND val.pe_ttm=(x.vals->>'pe_ttm')::numeric AND val.pb=(x.vals->>'pb')::numeric
          AND val.market_cap=(x.vals->>'market_cap')::numeric
          AND val.ps_ttm IS NOT DISTINCT FROM (x.vals->>'ps_ttm')::numeric
          AND val.float_market_cap IS NOT DISTINCT FROM (x.vals->>'float_market_cap')::numeric
          AND val.dv_ratio IS NOT DISTINCT FROM (x.vals->>'dv_ratio')::numeric
          AND val.extra->>'valuation_session_payload_id'=x.src->>'payload'
          AND (val.extra->>'market_cap_multiplier_to_storage')::numeric=(m->>'scale')::numeric
          AND val.extra->>'availability_basis'='response_completed_utc'
          AND val.extra->>'raw_payload_scope'='batch_response_body'
          AND EXISTS(SELECT FROM items z WHERE z.slot=0 AND z.v->>'code'=qt.asset_code)));
    IF ok IS NOT TRUE THEN RAISE EXCEPTION 'closing values, quotes or member charges differ'; END IF;

    INSERT INTO research_nav.journal(seq,operation_id,receipt_id,audit_id,previous_hash,payload,digest)
        VALUES(next_seq,op,e->>'receipt_id',e->>'audit_id',prev,a.payload,a.digest);
    INSERT INTO research_nav.audit(operation_id,audit_id,digest) VALUES(op,e->>'audit_id',a.digest);
    INSERT INTO research_nav.outbox(audit_id,digest) VALUES(e->>'audit_id',a.digest);
    RETURN a.digest;
END;
$$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA research_tables FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA research_tables FROM PUBLIC;
