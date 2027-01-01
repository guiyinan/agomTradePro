-- Install once only by the object owner in the dedicated research database.
-- Requires the existing NAV ledger, financial publication lock and native tables.
-- No grants, registrations, role creation, fabricated approvals or pointer writes.
-- Register exactly one approved binding externally. Only issuer inserts approval.
-- The writer needs the existing audited native fact UOW, never ledger DML.
-- For table access the independent reader has SELECT only. Only writer, publisher and
-- reader may EXECUTE lock_calendar. Owner installation must be atomic.
CREATE SCHEMA research_financial;
REVOKE ALL ON SCHEMA research_financial FROM PUBLIC;

CREATE TABLE research_financial.binding (
    singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
    policy text NOT NULL CHECK(policy ~ '^[0-9a-f]{64}$'),
    writer name NOT NULL, reader name NOT NULL, issuer name NOT NULL, publisher name NOT NULL,
    CHECK(writer NOT IN (reader,issuer,publisher) AND reader NOT IN (issuer,publisher) AND issuer<>publisher)
);
CREATE TABLE research_financial.approval (
    operation_id uuid PRIMARY KEY, writer name NOT NULL, issuer name NOT NULL,
    backend_pid integer NOT NULL, xid text NOT NULL, approved_at timestamptz NOT NULL,
    payload text NOT NULL, manifest text NOT NULL,
    digest text UNIQUE NOT NULL CHECK(digest=encode(sha256(convert_to(payload,'UTF8')),'hex')),
    CHECK(payload::jsonb #>> '{entry,audit_hash}' IS NOT DISTINCT FROM
        encode(sha256(convert_to(manifest,'UTF8')),'hex')),
    UNIQUE(backend_pid,xid)
);
CREATE FUNCTION research_financial.pin_issuer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM research_financial.binding b
        WHERE b.issuer=session_user AND b.writer=NEW.writer AND NEW.backend_pid<>pg_backend_pid()
        AND b.policy=NEW.manifest::jsonb->>'policy') THEN
        RAISE EXCEPTION 'separate Q3 approval required';
    END IF;
    NEW.issuer:=session_user;
    NEW.approved_at:=clock_timestamp();
    RETURN NEW;
END;
$$;
CREATE TRIGGER pin_issuer BEFORE INSERT ON research_financial.approval
FOR EACH ROW EXECUTE FUNCTION research_financial.pin_issuer();

-- Dedicated Q3 callers only. No table DML or role membership is delegated.
-- The same installation owner as lock_import must hold the fixed table locks.
-- Q3 evidence only. In the same transaction, at the original lock site.
-- Grant EXECUTE like lock_calendar below. The PIT reader only needs the
-- statutory SHARE pair. Fixed relations and modes; no dynamic SQL.
CREATE FUNCTION research_financial.lock_source(relation_name text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE pinned text; pit boolean;
BEGIN
    SELECT n.policy,b.reader=session_user INTO STRICT pinned,pit FROM research_nav.scope n
        JOIN research_financial.binding b ON n.policy=b.policy
        WHERE session_user IN (b.writer,b.reader,b.publisher)
          AND n.writer NOT IN (b.writer,b.reader,b.publisher,b.issuer);
    CASE
        WHEN relation_name='dc_statutory_source_revision' THEN
            LOCK TABLE public.dc_statutory_source_revision IN SHARE MODE;
        WHEN relation_name='dc_statutory_source_capture' THEN
            LOCK TABLE public.dc_statutory_source_capture IN SHARE MODE;
        WHEN pit THEN RAISE insufficient_privilege;
        WHEN relation_name='data_center_financial_availability_governance_record' THEN
            LOCK TABLE public.data_center_financial_availability_governance_record IN EXCLUSIVE MODE;
        WHEN relation_name='data_center_financial_availability_owner_event' THEN
            LOCK TABLE public.data_center_financial_availability_owner_event IN EXCLUSIVE MODE;
        WHEN relation_name='data_center_fin_numeric_doc_capture' THEN
            LOCK TABLE public.data_center_fin_numeric_doc_capture IN EXCLUSIVE MODE;
        WHEN relation_name='data_center_provider_config' THEN
            LOCK TABLE public.data_center_provider_config IN EXCLUSIVE MODE;
        WHEN relation_name='data_center_egress_request_audit' THEN
            LOCK TABLE public.data_center_egress_request_audit IN EXCLUSIVE MODE;
        WHEN relation_name='data_center_publisher_catalog' THEN
            LOCK TABLE public.data_center_publisher_catalog IN EXCLUSIVE MODE;
        WHEN relation_name='data_center_fin_metric_source_entry' THEN
            LOCK TABLE public.data_center_fin_metric_source_entry IN EXCLUSIVE MODE;
        ELSE RAISE insufficient_privilege;
    END CASE;
    RETURN pinned;
END;
$$;
REVOKE ALL ON FUNCTION research_financial.lock_source(text) FROM PUBLIC;

CREATE FUNCTION research_financial.lock_calendar() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE pinned text;
BEGIN
    SELECT n.policy INTO STRICT pinned FROM research_nav.scope n
        JOIN research_financial.binding b ON n.policy=b.policy
        WHERE session_user IN (b.writer,b.reader,b.publisher);
    LOCK TABLE public.data_center_dataset_contract,public.data_center_dataset_publication_policy
        IN SHARE MODE;
    -- Block row lockers and DML, while allowing ordinary SELECT. Never use in a shared catalog.
    LOCK TABLE public.data_center_raw_payload,public.data_center_exchange_calendar_snapshot_fact,
        public.data_center_canonical_publication_pointer,public.data_center_canonical_publication,
        public.data_center_publication_member,public.data_center_coverage_snapshot IN EXCLUSIVE MODE;
    RETURN pinned;
END;
$$;
REVOKE ALL ON FUNCTION research_financial.lock_calendar() FROM PUBLIC;

CREATE FUNCTION research_financial.lock_import() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE s research_nav.scope%ROWTYPE;
BEGIN
    SELECT n.* INTO STRICT s FROM research_nav.scope n
        JOIN research_financial.binding b ON n.policy=b.policy
        WHERE b.writer=session_user AND n.writer NOT IN (b.writer,b.issuer,b.reader,b.publisher)
        FOR UPDATE OF n,b;
    LOCK TABLE research_nav.journal,research_nav.audit,research_nav.outbox IN SHARE ROW EXCLUSIVE MODE;
    IF EXISTS(SELECT FROM research_nav.journal j
        CROSS JOIN LATERAL jsonb_array_elements(j.payload::jsonb #> '{entry,charges}') x
        WHERE x->>'category'='q3') THEN RAISE EXCEPTION 'Q3 already occupied'; END IF;
    PERFORM 1 FROM ONLY public.data_center_canonical_publication_pointer
        WHERE pointer_id=s.pointer_id AND publication_key=s.publication_key AND dataset_key='fund.nav' FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'unknown NAV pointer'; END IF;
    LOCK TABLE public.data_center_dataset_publication_policy IN SHARE MODE;
    RETURN s.policy;
END;
$$;

-- Django inserts through savepoints. Bind the top-level XID in an insert
-- trigger; a tuple's xmin may instead be the XID of a released savepoint.
CREATE TABLE research_financial.staged (
    fact_id bigint PRIMARY KEY, backend_pid integer NOT NULL, xid text NOT NULL, run_id uuid NOT NULL
);
CREATE FUNCTION research_financial.stage_fact() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF TG_OP<>'INSERT' OR NOT EXISTS(SELECT FROM research_financial.binding WHERE writer=session_user)
        THEN RAISE EXCEPTION 'dedicated Q3 insert only'; END IF;
    INSERT INTO research_financial.staged(fact_id,backend_pid,xid,run_id)
        VALUES(NEW.id,pg_backend_pid(),pg_current_xact_id()::text,NEW.ingested_run_id);
    RETURN NEW;
END;
$$;
CREATE TRIGGER research_financial_stage AFTER INSERT OR DELETE OR UPDATE ON public.data_center_financial_fact
    FOR EACH ROW EXECUTE FUNCTION research_financial.stage_fact();

CREATE FUNCTION research_financial.apply_import(op uuid, approved_digest text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    s text;
    a research_financial.approval%ROWTYPE;
    m jsonb;
    e jsonb;
    b jsonb;
    seq_no integer;
    prev text;
    ok boolean;
BEGIN
    s:=research_financial.lock_import();
    SELECT p.* INTO STRICT a FROM research_financial.approval p JOIN research_financial.binding k
        ON k.writer=p.writer AND k.issuer=p.issuer AND k.policy=s
        WHERE p.operation_id=op AND p.writer=session_user AND p.digest=approved_digest
        AND p.backend_pid=pg_backend_pid() AND p.xid=pg_current_xact_id()::text FOR UPDATE OF p;
    m:=a.manifest::jsonb;
    b:=a.payload::jsonb;
    e:=b->'entry';
    SELECT count(*)+1,coalesce((SELECT digest FROM research_nav.journal ORDER BY seq DESC LIMIT 1),'')
        INTO seq_no,prev FROM research_nav.journal;
    IF (b->>'schema'='research-ledger.v1' AND b->>'policy'=s AND m->>'policy'=s
        AND (b->>'sequence')::integer=seq_no AND b->>'previous'=prev
        AND e->>'operation_id'=op::text AND m->>'operation'=op::text
        AND e->>'authorization_hash'=m->>'authorization'
        AND (m->>'generation')::bigint=(SELECT generation FROM public.account_authority_generation WHERE singleton=1)
        AND (m->>'start')::timestamptz<=(m->>'at')::timestamptz AND (m->>'at')::timestamptz<=a.approved_at
        AND a.approved_at<=clock_timestamp() AND clock_timestamp()<(m->>'until')::timestamptz
        AND (e->>'day')::date=(clock_timestamp() AT TIME ZONE 'Asia/Shanghai')::date
        AND jsonb_array_length(e->'charges')=140 AND jsonb_array_length(m->'rows')=140
        AND jsonb_array_length(m->'sources')=14 AND jsonb_array_length(m->'audits')=14
        AND NOT (e ? 'request')) IS NOT TRUE THEN RAISE EXCEPTION 'Q3 head or authority changed'; END IF;
    SELECT count(*)=140 AND count(DISTINCT f.id)=140 AND count(DISTINCT f.asset_code)=14
        AND count(DISTINCT f.metric_code)=10 AND count(DISTINCT (f.asset_code,f.metric_code))=140
        AND count(DISTINCT r.id)=28 AND count(DISTINCT c.v->>'item_hash')=140 INTO ok
    FROM jsonb_array_elements(m->'rows') WITH ORDINALITY x(v,n)
    JOIN jsonb_array_elements(e->'charges') WITH ORDINALITY c(v,n) ON c.n=x.n AND c.v=x.v->'charge'
    JOIN ONLY public.data_center_financial_fact f ON f.id=(x.v->>'fact_pk')::bigint
    JOIN research_financial.staged z ON z.fact_id=f.id AND z.xid=a.xid AND z.backend_pid=a.backend_pid
    JOIN ONLY public.data_center_raw_audit r ON r.id=(x.v->>'raw_audit_id')::bigint
    WHERE c.v->>'category'='q3' AND c.v->>'period'=m->>'period' AND c.v->>'unit'=m->>'unit'
      AND f.ingested_run_id=(m->>'run')::uuid AND z.run_id=f.ingested_run_id
      AND f.asset_code=x.v->>'code' AND f.metric_code=x.v->>'metric' AND f.period_end=(m->>'end')::date
      AND f.numeric_schema='native-decimal-v2' AND f.revision_number=1 AND f.quality_status='accepted'
      AND f.announced_at IS NULL AND f.source=m#>>'{capacity,provider_name}'
      AND r.run_id=f.ingested_run_id AND r.ingested_run_id=f.ingested_run_id AND r.status='ok'
      AND r.provider_name=f.source AND r.capability='financial'
      AND r.extra#>>'{financial_response_artifact,body_sha256}'=f.raw_payload_hash;
    IF ok IS NOT TRUE OR (SELECT count(*) FROM ONLY public.data_center_financial_fact
            WHERE ingested_run_id=(m->>'run')::uuid)<>140 THEN RAISE EXCEPTION 'Q3 row mismatch'; END IF;
    SELECT count(*)=14 AND count(DISTINCT t.event_id)=14 AND count(DISTINCT o.outbox_id)=14 INTO ok
        FROM jsonb_array_elements(m->'audits') WITH ORDINALITY x(v,n)
        JOIN ONLY public.audit_system_event t ON t.event_id=x.v->>0
        JOIN ONLY public.audit_system_outbox o ON o.outbox_id=(x.v->>1)::uuid
        WHERE t.content_hash=x.v->>2 AND t.scope_tenant_id=m->>'tenant' AND t.scope_owner_id=m->>'owner'
          AND t.dataset_key='equity.financial.fact' AND t.event_type='data.fetch.completed'
          AND t.resource_id=(m->'sources'->(x.n::integer-1))#>>'{main,raw_audit_id}'
          AND t.recorded_at<=a.approved_at AND o.event_id=t.event_id AND o.payload_hash=t.content_hash;
    IF ok IS NOT TRUE THEN RAISE EXCEPTION 'Q3 audit mismatch'; END IF;
    INSERT INTO research_nav.journal(seq,operation_id,receipt_id,audit_id,previous_hash,payload,digest)
        VALUES(seq_no,op,e->>'receipt_id',e->>'audit_id',prev,a.payload,a.digest);
    INSERT INTO research_nav.audit(operation_id,audit_id,digest) VALUES(op,e->>'audit_id',a.digest);
    INSERT INTO research_nav.outbox(audit_id,digest) VALUES(e->>'audit_id',a.digest);
    RETURN a.digest;
END;
$$;

CREATE FUNCTION research_financial.require_settled() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT EXISTS(SELECT FROM research_financial.approval a
        JOIN research_nav.journal j ON j.operation_id=a.operation_id AND j.payload=a.payload AND j.digest=a.digest
        JOIN research_nav.audit t ON t.operation_id=j.operation_id AND t.digest=j.digest
        JOIN research_nav.outbox o ON o.audit_id=t.audit_id AND o.digest=t.digest
        WHERE a.xid=NEW.xid AND a.backend_pid=NEW.backend_pid
          AND a.xid=pg_current_xact_id()::text AND a.writer=session_user
          AND a.manifest::jsonb->>'run'=NEW.run_id::text
          AND (a.manifest::jsonb->>'generation')::bigint=
              (SELECT generation FROM public.account_authority_generation WHERE singleton=1)
          AND clock_timestamp()<(a.manifest::jsonb->>'until')::timestamptz
          AND EXISTS(SELECT FROM jsonb_array_elements(a.manifest::jsonb->'rows') x
              WHERE x->>'fact_pk'=NEW.fact_id::text))
    THEN RAISE EXCEPTION 'unsettled financial insert'; END IF;
    RETURN NULL;
END;
$$;
CREATE CONSTRAINT TRIGGER financial_commit_guard AFTER INSERT ON research_financial.staged
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION research_financial.require_settled();
REVOKE ALL ON ALL TABLES IN SCHEMA research_financial FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA research_financial FROM PUBLIC;
