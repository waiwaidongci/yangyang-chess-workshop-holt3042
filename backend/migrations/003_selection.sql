-- Qualification workflow: sealed forecast comparison, worst-case scoring,
-- qualification grant/suspend, and idempotent prediction issuance.

CREATE TABLE selection_cycles (
    id uuid PRIMARY KEY,
    title text NOT NULL CHECK (char_length(title) BETWEEN 3 AND 120),
    lead_weeks integer NOT NULL CHECK (lead_weeks BETWEEN 1 AND 10000),
    threshold numeric NOT NULL CHECK (threshold > 0),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','sealed')),
    sealed_at timestamptz,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((status = 'sealed') = (sealed_at IS NOT NULL))
);

CREATE TABLE sealed_forecasts (
    id uuid PRIMARY KEY,
    cycle_id uuid NOT NULL REFERENCES selection_cycles(id),
    model text NOT NULL CHECK (char_length(model) BETWEEN 1 AND 80),
    predictions jsonb NOT NULL CHECK (jsonb_typeof(predictions) = 'object'),
    sealed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cycle_id, model)
);

CREATE TABLE week_actuals (
    cycle_id uuid NOT NULL REFERENCES selection_cycles(id),
    week integer NOT NULL CHECK (week BETWEEN 1 AND 10000),
    kind text NOT NULL CHECK (kind IN ('exact','bounded')),
    low integer NOT NULL CHECK (low BETWEEN 0 AND 150),
    high integer NOT NULL CHECK (high BETWEEN 0 AND 150),
    late boolean NOT NULL DEFAULT false,
    recorded_by uuid NOT NULL REFERENCES users(id),
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, week),
    CHECK (low <= high),
    CHECK (kind <> 'exact' OR low = high)
);

CREATE TABLE scoring_snapshots (
    id uuid PRIMARY KEY,
    cycle_id uuid NOT NULL REFERENCES selection_cycles(id),
    fingerprint char(64) NOT NULL,
    basis jsonb NOT NULL,
    qualified jsonb NOT NULL CHECK (jsonb_typeof(qualified) = 'array'),
    computed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (cycle_id, fingerprint)
);

CREATE TABLE qualifications (
    cycle_id uuid NOT NULL REFERENCES selection_cycles(id),
    model text NOT NULL,
    state text NOT NULL CHECK (state IN ('active','suspended')),
    generation integer NOT NULL DEFAULT 1 CHECK (generation >= 1),
    basis_id uuid NOT NULL REFERENCES scoring_snapshots(id),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (cycle_id, model)
);

CREATE TABLE predictions (
    id uuid PRIMARY KEY,
    cycle_id uuid NOT NULL REFERENCES selection_cycles(id),
    model text NOT NULL,
    qualification_generation integer NOT NULL CHECK (qualification_generation >= 1),
    state text NOT NULL CHECK (state IN ('claimed','issued','void')),
    payload jsonb NOT NULL,
    basis_id uuid NOT NULL REFERENCES scoring_snapshots(id),
    claim_key text,
    claimed_by uuid NOT NULL REFERENCES users(id),
    claimed_at timestamptz NOT NULL DEFAULT now(),
    issued_at timestamptz,
    voided_at timestamptz,
    UNIQUE (cycle_id, claim_key),
    CHECK ((state = 'issued') = (issued_at IS NOT NULL)),
    CHECK ((state = 'void') = (voided_at IS NOT NULL)),
    CHECK (state <> 'void' OR issued_at IS NULL)
);

-- An issued prediction was checked against the qualification at confirmation
-- time; it stays valid even if that model is later suspended.
CREATE FUNCTION selection_reject_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'sealed selection records are immutable';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER sealed_forecasts_immutable
    BEFORE UPDATE OR DELETE ON sealed_forecasts
    FOR EACH ROW EXECUTE FUNCTION selection_reject_change();

CREATE TRIGGER scoring_snapshots_immutable
    BEFORE UPDATE OR DELETE ON scoring_snapshots
    FOR EACH ROW EXECUTE FUNCTION selection_reject_change();

CREATE FUNCTION selection_protect_issued() RETURNS trigger AS $$
BEGIN
    IF OLD.state = 'issued' THEN
        RAISE EXCEPTION 'issued predictions are immutable';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER predictions_issued_immutable
    BEFORE UPDATE OR DELETE ON predictions
    FOR EACH ROW EXECUTE FUNCTION selection_protect_issued();
