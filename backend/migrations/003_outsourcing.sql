-- Outsourcing scan-start gate, reel split delivery and handover sheets.
-- All statements are idempotent where the migration runner may re-run a file.

CREATE TABLE IF NOT EXISTS reels (
    id uuid PRIMARY KEY,
    code text NOT NULL UNIQUE,
    label text,
    dataset_id uuid REFERENCES datasets(id),
    assembly_state text NOT NULL DEFAULT 'whole'
        CHECK (assembly_state IN ('whole','split','reassembled')),
    extra_reassembly integer NOT NULL DEFAULT 0 CHECK (extra_reassembly >= 0),
    reassembly_pending boolean NOT NULL DEFAULT false,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS films (
    id uuid PRIMARY KEY,
    code text NOT NULL UNIQUE,
    reel_id uuid NOT NULL REFERENCES reels(id),
    dataset_id uuid REFERENCES datasets(id),
    seq integer NOT NULL DEFAULT 0,
    urgent boolean NOT NULL DEFAULT false,
    in_house_reading jsonb NOT NULL,
    vendor_reading jsonb,
    in_house_route text NOT NULL CHECK (in_house_route IN ('slow','standard')),
    vendor_route text CHECK (vendor_route IN ('slow','standard')),
    parity text NOT NULL CHECK (parity IN ('match','mismatch','missing')),
    scan_allowed boolean NOT NULL DEFAULT false,
    reasons jsonb NOT NULL DEFAULT '[]',
    crossed_thresholds jsonb NOT NULL DEFAULT '[]',
    location text NOT NULL DEFAULT 'in_house'
        CHECK (location IN ('in_house','handed_out','returned')),
    current_handover_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS films_reel_idx ON films (reel_id, seq, code);
CREATE INDEX IF NOT EXISTS films_location_idx ON films (location);
CREATE INDEX IF NOT EXISTS films_parity_idx ON films (parity);
CREATE INDEX IF NOT EXISTS films_allowed_idx ON films (reel_id, scan_allowed) WHERE scan_allowed = true;

CREATE TABLE IF NOT EXISTS scan_audits (
    id uuid PRIMARY KEY,
    run_id uuid REFERENCES runs(id),
    dataset_id uuid REFERENCES datasets(id),
    reel_id uuid REFERENCES reels(id),
    actor_id uuid REFERENCES users(id),
    mode text NOT NULL DEFAULT 'ledger' CHECK (mode IN ('ledger','dataset','run','reel')),
    total integer NOT NULL CHECK (total >= 0),
    allowed integer NOT NULL DEFAULT 0,
    blocked integer NOT NULL DEFAULT 0,
    matched integer NOT NULL DEFAULT 0,
    mismatched integer NOT NULL DEFAULT 0,
    missing integer NOT NULL DEFAULT 0,
    elapsed_ms numeric(12,3) NOT NULL DEFAULT 0,
    within_limit boolean NOT NULL DEFAULT true,
    results jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS scan_audits_recent_idx ON scan_audits (created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS scan_audits_run_idx ON scan_audits (run_id);

CREATE TABLE IF NOT EXISTS handovers (
    id uuid PRIMARY KEY,
    trip_no text NOT NULL UNIQUE,
    reel_id uuid NOT NULL REFERENCES reels(id),
    issued_by uuid NOT NULL REFERENCES users(id),
    status text NOT NULL DEFAULT 'issued'
        CHECK (status IN ('issued','read_back','cancelled')),
    idempotency_key text,
    note text NOT NULL DEFAULT '',
    film_count integer NOT NULL DEFAULT 0 CHECK (film_count >= 0),
    split_reel boolean NOT NULL DEFAULT false,
    extra_reassembly integer NOT NULL DEFAULT 0 CHECK (extra_reassembly >= 0),
    issued_at timestamptz NOT NULL DEFAULT now(),
    read_back_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (issued_by, idempotency_key)
);
CREATE INDEX IF NOT EXISTS handovers_reel_idx ON handovers (reel_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS handovers_status_idx ON handovers (status);

CREATE TABLE IF NOT EXISTS handover_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    handover_id uuid NOT NULL REFERENCES handovers(id) ON DELETE CASCADE,
    film_id uuid NOT NULL REFERENCES films(id),
    reel_id uuid NOT NULL REFERENCES reels(id),
    seq integer NOT NULL DEFAULT 0,
    released_at timestamptz,
    release_by uuid REFERENCES users(id),
    voided_at timestamptz,
    read_back jsonb,
    UNIQUE (handover_id, film_id)
);

-- A film can be on at most one live (not released, not voided) trip line.
-- This is the database-level guarantee that concurrent shifts and retries can
-- never deliver the same film twice.
CREATE UNIQUE INDEX IF NOT EXISTS handover_items_film_active_uidx
    ON handover_items (film_id)
    WHERE released_at IS NULL AND voided_at IS NULL;
CREATE INDEX IF NOT EXISTS handover_items_handover_idx ON handover_items (handover_id, seq);

CREATE TABLE IF NOT EXISTS reassembly_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reel_id uuid NOT NULL REFERENCES reels(id),
    handover_id uuid REFERENCES handovers(id),
    kind text NOT NULL CHECK (kind IN ('split_incurred','reassembled')),
    detail jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS reassembly_events_reel_idx ON reassembly_events (reel_id, id DESC);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'films_current_handover_fk'
    ) THEN
        ALTER TABLE films
            ADD CONSTRAINT films_current_handover_fk
            FOREIGN KEY (current_handover_id) REFERENCES handovers(id) ON DELETE SET NULL;
    END IF;
END $$;
