-- Dedicated research database only. After the NAV schema, inside the owner's
-- installation transaction. No grants, approvals, rows or pointers are issued.
-- Only the independently approved financial publisher may receive EXECUTE.
-- The owner and scope must already belong to this one approved research pool.
-- Q3 staging creates its empty pointer within the Account transaction only
-- after confirming the settled shared batch. Never seed a financial pointer.
-- Readers must have neither this lock nor direct write privileges. A separate
-- reader reopens the bound Q3 group once at the requested knowledge cutoff.
CREATE FUNCTION research_nav.lock_financial_scope() RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    pinned text;
BEGIN
    SELECT policy INTO STRICT pinned FROM research_nav.scope
        WHERE writer <> session_user FOR UPDATE;
    LOCK TABLE research_nav.journal, research_nav.audit, research_nav.outbox IN SHARE MODE;
    RETURN pinned;
END;
$$;
REVOKE ALL ON FUNCTION research_nav.lock_financial_scope() FROM PUBLIC;
